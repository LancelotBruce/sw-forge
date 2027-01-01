# -*- coding: utf-8 -*-
"""
sw_forge 本地常驻桥（豆包侧用）

为什么要有这一层：
  forge_server.py 是 stdio 子进程，一行 JSON 进、一行 JSON 出、EOF 退出。
  豆包那边每调一次就新起一个 python + 连一次 COM，实测 1.2 秒。
  这个 daemon 把那个子进程养在内存里，HTTP 只做转发，单次 10ms 级。

接口（只绑 127.0.0.1）：
  GET  /health          -> 子进程状态、pid、最近 stderr，以及 op 进展块
                           （op.name / elapsedSec / progress_age_sec /
                             progress_stalled / hint；只读，不干预）
                           顶层 pendingCount / busyCount 为累计计数（同 jobs.counters）；
                           CHILD_DEAD 回包带 retryable:true（子进程退出→下次请求自动重启）
  GET  /ops             -> 扫 ops_*.py 得到的 op 名单（不依赖子进程）
  POST /op   {"op":..,"args":{},"timeout":900,"window":25}
                        -> 窗口内跑完原样返回；超窗口回 {"pending":true,"jobId":..}
                        -> 已有 op 在跑立刻回 {"busy":true,"jobId":..}，不排队不阻塞
  GET  /job?jobId=&wait=秒 -> 单个 job 状态；wait>0 先等最多 N 秒，done 时带 result
  GET  /jobs            -> 最近 job 列表
  POST /reload          -> 杀掉子进程，下次请求自动重启（改 py 后必用）；
                           有 op 在跑时拒绝，除非 {"force":true}
  GET  /log?n=100       -> 子进程 stderr 尾巴

设计取舍：
  - 全局一把锁：SolidWorks 是单实例，"当前选中的面/边"是全局状态，
    并发派发会让两个 op 抢同一个 selection，圆角加错边。
  - 超时直接 kill 子进程而不是放它继续堵：forge_server 卡在 COM 调用里时
    不会再读 stdin，后续请求全滞在管道里，比杀掉更糟。
"""

import collections
import json
import math
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# ---------------------------------------------------------------- 可移植性
# 本机能用 ≠ 别人能用。桥要装到第三方电脑上，所以路径、端口这两样不能写死本机值。
# 优先级固定为：环境变量 > 按脚本位置推算 > 平台默认。本机不设环境变量时行为与以前一致。
HERE = Path(__file__).resolve().parent
PORT_FILE = HERE / ".bridge-port"


def _config_data() -> dict:
    """读可选的配置文件（%APPDATA%\\sw-forge\\config.json 或 SW_FORGE_CONFIG）。
    坏文件/不存在一律当空配置——桥不能因为配置读不了就起不来。"""
    raw = os.environ.get("SW_FORGE_CONFIG", "").strip()
    if raw:
        cfg_path = Path(os.path.expanduser(os.path.expandvars(raw)))
    else:
        if os.name == "nt":
            base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        else:
            base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        cfg_path = Path(base) / "sw-forge" / "config.json"
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _work_dir() -> Path:
    """数据根：SW_FORGE_WORK > 配置 work > 平台默认（%LOCALAPPDATA%\\sw-forge / ~/.local/share/sw-forge）。"""
    env_val = os.environ.get("SW_FORGE_WORK", "").strip()
    if env_val:
        return Path(os.path.expanduser(os.path.expandvars(env_val)))
    cfg = str(_config_data().get("work") or "").strip()
    if cfg:
        return Path(os.path.expanduser(os.path.expandvars(cfg)))
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "sw-forge"


def _find_py_dir() -> Path:
    """定位 packages/core/py（forge_server.py 所在目录）。

    第三方机器上没有 D 盘这种绝对路径，唯一可靠的信息是"swd.py 自己在哪里"。
    走法是往上找包里那层 packages/core/py；找不到再退回去，让 main() 报明确的错。
    """
    env_val = os.environ.get("SW_FORGE_PY_DIR", "").strip()
    if env_val:
        return Path(env_val)
    home = os.environ.get("SW_FORGE_HOME", "").strip() or str(_config_data().get("home") or "").strip()
    if home:
        h = Path(os.path.expanduser(os.path.expandvars(home)))
        for c in (h / "packages" / "core" / "py", h / "py"):
            if (c / "forge_server.py").exists():
                return c
    up1, up2 = HERE.parent, HERE.parent.parent
    cands = [
        up2 / "packages" / "core" / "py",                        # 桥在 <包>/tools/sw-forge-bridge
        up1 / "packages" / "core" / "py",
        up2 / "repo" / "sw-forge" / "packages" / "core" / "py",   # 源码仓常见布局
        up2 / "sw-forge" / "packages" / "core" / "py",
        up2 / "packages" / "py",
    ]
    for c in cands:
        if (c / "forge_server.py").exists():
            return c
    for base in [HERE] + list(HERE.parents)[:4]:
        for hit in sorted(base.glob("*/packages/core/py/forge_server.py")):
            return hit.parent
    return cands[0]


def _find_log_file() -> Path:
    env_val = os.environ.get("SW_BRIDGE_LOG", "").strip()
    if env_val:
        return Path(env_val)
    cfg_logs = str(_config_data().get("logs") or "").strip()
    if cfg_logs:
        return Path(os.path.expanduser(os.path.expandvars(cfg_logs))) / "sw-bridge-stderr.log"
    return _work_dir() / "logs" / "sw-bridge-stderr.log"


PY_DIR = _find_py_dir()
LOG_FILE = _find_log_file()
DEFAULT_TIMEOUT = float(os.environ.get("SW_BRIDGE_TIMEOUT", "900"))

# ---------------------------------------------------------------- 按 op 的超时预算（K3）
# 来源：303 份 run-*.jsonl / 10748 行录制（2026-12-08 → 12-20）按 op 统计的
#   p50/p90/p95/max，见 docs/K3-op-budget-baseline-20261220.md。改表先改那份文档。
#
# 为什么不能只有一个 900：实测 op 之间差两个数量级 —— `census` p95 0.5 秒，
#   `feat_chamfer` p95 149.7 秒（千面件上倒角）。统一 900 的后果是**两头都错**：
#   快 op 卡住要白等 15 分钟才报错（还占着 SW 的单实例锁），
#   慢 op 一旦真过 900 就被杀进程（最贵的错误：SW 侧动作可能做了一半）。
#
# 档位只有 60/120/180/300/600/900 六档，取值口径 = max(实测 max, 2×p95) 向上取档，
#   且不低于 60。900 只留给"表里没有的 op"和装配类。
OP_BUDGET_SEC_BY_OP = {
    # 文档/查询类：快，卡住要立刻知道
    "status": 60, "census": 60, "new": 60, "close": 60, "list_docs": 60,
    "get_props": 60, "set_props": 60, "materials": 60, "material": 60,
    "export": 120, "save": 600,            # save max 420.7（大件另存）——误杀在这里代价最高
    "open": 180, "view": 120,
    # 检查/看图
    "inspect": 300, "capture": 300,        # inspect max 265.9，与 O3 的 300 同源
    # 建模
    "build": 180, "plane": 60, "axis": 60, "section": 60, "dimension": 60,
    "sketch_lengths": 60, "sketch_face": 60, "sketch_convert": 60,
    "sketch_offset": 60, "sketch_mirror": 60, "sketch": 60,
    "feat_chamfer": 300, "feat_pick": 180, "feat_fillet": 120,
    "feat_pattern": 120, "feat_mirror": 120, "feat_sweep_cut": 120,
    "feat_project_curve": 60, "feat_split_line": 60, "feat_helix": 60,
    "feat_dome": 60, "feat_shell": 60, "feat_draft": 60, "feat_flex": 60,
    "feat_edit": 60, "feat_hole": 60, "cosmetic_thread": 60,
    "surf_loft": 60, "surf_thicken": 60, "surf_sweep": 60,
    "surf_revolve": 60, "surf_stitch": 60, "surf_net_blend": 60,
    # 工程图/装配/DFM（drawing_review 全阶段实机 ~130s；drawing_dimension 批量可达数分钟）
    # 壳体_v5.1 实测复杂壳体一次性 drawing 出多视图 >120s 超时但图已生成，默认给 180s。
    "drawing": 180, "drawing_export": 120, "drawing_annotate": 60,
    "drawing_title": 60, "drawing_dimension": 300, "drawing_dimensions": 60,
    "drawing_pick": 60, "drawing_review": 300, "assembly": 600, "interference": 300,
    "dfm_review": 300, "gb_lookup": 60, "study": 300, "bom": 60,
    # 开发用（dev_* 会建件、跑回归，比普通 op 慢）
    "dev_new": 120, "dev_list": 60, "dev_close": 60, "dev_gate": 60,
}
# 表里没列到的按前缀兜底，别让一个新 op 悄悄吃掉 900 秒
OP_BUDGET_SEC_BY_PREFIX = (
    ("feat_", 180), ("hole_", 180), ("thread", 180), ("surf_", 180),
    ("sketch", 60), ("drawing", 120), ("param_", 60), ("dev_", 120),
    ("sheet", 180), ("assembly", 600), ("dfm", 300), ("gb_", 300),
)
# 超时提示里报实测基线用（只收表里有的 op 的代表值：p95 / max，秒）
OP_STATS_SEC = {
    "status": (4.6, 60.0), "census": (0.5, 0.7), "new": (7.7, 38.3),
    "open": (38.0, 121.3), "save": (3.8, 420.7), "build": (36.6, 135.2),
    "inspect": (30.4, 265.9), "capture": (37.8, 132.9), "view": (17.8, 69.4),
    "feat_fillet": (42.7, 67.9), "feat_chamfer": (149.7, 243.4),
    "feat_pattern": (28.6, 61.4), "feat_mirror": (27.8, 71.6),
    "feat_pick": (67.2, 129.6), "plane": (4.4, 15.0),
    "drawing": (41.0, 54.2), "assembly": (2.8, 3.7),
    "dev_new": (28.3, 73.9), "dev_list": (7.9, 19.7),
}


def _budget_table_off():
    """全局拉平：SW_BRIDGE_BUDGET=off 时所有 op 都回到 DEFAULT_TIMEOUT。排障用。"""
    return os.environ.get("SW_BRIDGE_BUDGET", "").strip().lower() in ("off", "0", "false", "no")


def _op_budget(op):
    """按表取该 op 的默认预算，返回 (秒, 来源)。来源进回包，便于判断是哪一层定的。"""
    if not op:
        return DEFAULT_TIMEOUT, "default"
    if _budget_table_off():
        return DEFAULT_TIMEOUT, "table_off"
    key = str(op).strip().lower()
    if key in OP_BUDGET_SEC_BY_OP:
        return float(OP_BUDGET_SEC_BY_OP[key]), "table"
    for prefix, sec in OP_BUDGET_SEC_BY_PREFIX:
        if key.startswith(prefix):
            return float(sec), "table_prefix"
    return DEFAULT_TIMEOUT, "default"


def _resolve_budget(op, args, explicit=None):
    """定这次请求的预算。优先级：显式 timeout > args.budget_s > op 表 > 默认。

    args.budget_s 是**桥层参数**，解析后从 args 里摘掉，不下发给子进程——
    子进程的 handler 不认识它，留着只会让 args 回执里多一条看不懂的键。
    """
    arg_value = None
    if isinstance(args, dict) and "budget_s" in args:
        raw = args.pop("budget_s")
        try:
            arg_value = float(raw)
        except (TypeError, ValueError):
            arg_value = None
        if not (arg_value and 5.0 <= arg_value <= 86400.0):
            arg_value = None
    if explicit is not None:
        try:
            value = float(explicit)
        except (TypeError, ValueError):
            value = None
        if value and 5.0 <= value <= 86400.0:
            return value, "explicit"
    if arg_value is not None:
        return arg_value, "args"
    return _op_budget(op)

# ---------------------------------------------------------------- 桥层事件流水（持久化）
# 子进程里的 recorder 记的是"op 干了什么"；这里记的是"桥自己对请求做了什么"：
# 提交/结束/BUSY 拒绝/pending 回执、看门狗 stalled、reload、子进程启停与死活。
# 这些以前只在内存（/health、/jobs，重启即清零），出问题时"当时到底收没收到 BUSY/
# 子进程为什么死"永远说不清。落盘到 logs/bridge-events-YYYYMMDD.jsonl，按天分文件，
# 只保留 EVENT_KEEP_DAYS 天。写入失败静默吞掉——记账绝不能影响转发。
EVENTS_DIR = Path(os.environ.get("SW_BRIDGE_EVENT_DIR", "").strip() or LOG_FILE.parent)
EVENT_KEEP_DAYS = 30
_EVENT_LOCK = threading.Lock()
_EVENT_LAST_DAY = [None]


def _event_path(day=None) -> Path:
    return EVENTS_DIR / ("bridge-events-%s.jsonl" % (day or time.strftime("%Y%m%d")))


def _prune_events():
    """只删自己写的 bridge-events-*.jsonl，按 mtime 超过 EVENT_KEEP_DAYS 天的。"""
    try:
        cutoff = time.time() - EVENT_KEEP_DAYS * 86400
        for f in EVENTS_DIR.glob("bridge-events-*.jsonl"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        pass


def event(kind, **fields):
    """写一条桥层事件。线程安全；任何异常吞掉。"""
    try:
        now = time.time()
        day = time.strftime("%Y%m%d", time.localtime(now))
        rec = {"t": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + ".%03d" % int((now % 1) * 1000),
               "ts": round(now, 3), "kind": kind}
        rec.update(fields)
        line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
        with _EVENT_LOCK:
            EVENTS_DIR.mkdir(parents=True, exist_ok=True)
            if _EVENT_LAST_DAY[0] != day:
                _EVENT_LAST_DAY[0] = day
                _prune_events()
            with _event_path(day).open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
    except Exception:  # noqa: BLE001
        pass


def read_events(tail=40, kind="", day="", max_files=7):
    """读最近几天的桥层事件。tail<=0 = 返回全部匹配；kind 逗号分隔精确匹配。"""
    kinds = {k.strip() for k in str(kind or "").split(",") if k.strip()}
    if day:
        files = [_event_path(str(day).strip())]
    else:
        files = sorted(EVENTS_DIR.glob("bridge-events-*.jsonl"))[-max_files:]
    total, matched, records = 0, 0, []
    for f in files:
        if not f.exists():
            continue
        try:
            with f.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    total += 1
                    if kinds and rec.get("kind") not in kinds:
                        continue
                    matched += 1
                    records.append(rec)
        except OSError:
            continue
    for i, r in enumerate(records, 1):
        r["seq"] = i
    if tail and tail > 0:
        records = records[-tail:]
    return {"ok": True, "dir": str(EVENTS_DIR), "files": len(files),
            "available": sum(1 for f in files if f.exists()),
            "total": total, "matched": matched, "records": records}

# 端口：显式 SW_BRIDGE_PORT 就只认它（失败直接报错，不去猜）；否则 47901 起往后让 10 个。
_PORT_ENV = os.environ.get("SW_BRIDGE_PORT", "").strip()
PORT = int(_PORT_ENV) if _PORT_ENV.isdigit() else 47901
PORT_CANDIDATES = [PORT] if _PORT_ENV.isdigit() else list(range(PORT, PORT + 10))
BOUND_PORT = PORT      # main() 绑定成功后改成真实端口；/health 报这个
SW_PY = sys.executable  # 子进程用同一个解释器；/health 报出来方便第三方排障

# ---------------------------------------------------------------- 进展看门狗（O3）
# 进展看门狗设计说明（来自 2026-10-30 四工位复盘）：
#   转台 15h：总装房 06:03 之后 2 小时 03 分零产物，但心跳一直是活的 → 主代理做了
#   8 轮【逐字相同】的轮询，5 小时 40 分烧在"等一个不会动的流程"）。
#   复盘次日（10-31）就补了字段，本桥采用同一原则：**判活 ≠ 判进展**。
#
# 阈值口径（不照搬 1800 秒的旧经验）：
#   分钟级业务动作的阈值实测一次完整建模 5~10 分钟，
#   所以 30 分钟没动静几乎只可能是卡死；
#   本桥管的是 stderr 单行（build 每步一行，秒级），粒度细得多。
#   180 秒是初始值，按执行单 §6.3 观测一周后，用 build 实测最大步间隔回调。
#
# 2026-12-16 生产实测回调（126 分钟 / 720 采样 / 569 job）：
#   `inspect` 在**完全正常**的情况下 progress_age 会一路涨到 260.7 秒 —— 它对每个面/边
#   取属性，几分钟不吐一行是常态。实测两个 stalled 的 inspect（266.6s / 214.8s）最后
#   都是 done + ok。所以 180 秒在 inspect 上不是"偶尔误报"，是**必然误报**：
#   按 op 分级，inspect 单独 300，其余保持 180。
#   同时这也是"看门狗只能告警、不能升级成自动杀"的实测依据。
NO_PROGRESS_SEC_BY_OP = {"inspect": 300}


def _env_sec(name, default):
    """非法值一律回落默认。看门狗坏了不能拖垮桥。"""
    try:
        v = float(os.environ.get(name, "") or default)
        return v if 5.0 <= v <= 86400.0 else float(default)
    except Exception:  # noqa: BLE001
        return float(default)


NO_PROGRESS_SEC = _env_sec("SW_BRIDGE_NO_PROGRESS_SEC", 180)
if NO_PROGRESS_SEC == int(NO_PROGRESS_SEC):
    NO_PROGRESS_SEC = int(NO_PROGRESS_SEC)   # 180 输出成 180，不是 180.0


def _no_progress_sec(op):
    """按 op 取阈值。没登记的 op 一律走 NO_PROGRESS_SEC（含 None）。"""
    if not op:
        return NO_PROGRESS_SEC
    v = NO_PROGRESS_SEC_BY_OP.get(str(op).lower())
    return v if v else NO_PROGRESS_SEC

STATE = {"op": None, "reqId": None, "startedAt": None,
         "lastSignalAt": None, "lastSignal": None, "signalCount": 0,
         "buildCompletedSteps": [], "buildCreatedFeatures": [],
         "buildCurrentStep": None}
_STATE_LOCK = threading.Lock()
_STALL_LOGGED = {"req": None}   # 每个 op 只记一次 stalled 事件，免得 /health 轮询刷屏
_BUILD_STEP_RE = re.compile(r"^sw_forge build step (\d+):\s*(\S+)")
_LAST_SW_OK = {"at": 0.0, "op": ""}
_CRASH_EVENT = {"lastAt": 0.0}
_RPC_LOST_RE = re.compile(
    r"rpc\s*服务器不可用|rpc\s+server\s+is\s+unavailable|-2147023174|0x800706ba",
    re.I,
)


def _sig(text):
    """任何一行子进程输出都算"它还活着"的证据；顺手记 build 的已完成步骤。

    返回可写的桥事件 (kind, fields) 或 None，由调用线程在锁外写盘。
    """
    raw = (text or "").strip()
    evt = None
    with _STATE_LOCK:
        STATE["lastSignalAt"] = time.time()
        STATE["lastSignal"] = raw[:120]
        STATE["signalCount"] += 1
        if raw.startswith("sw_forge build step "):
            m = _BUILD_STEP_RE.match(raw)
            if m:
                STATE["buildCurrentStep"] = {
                    "index": int(m.group(1)),
                    "op": m.group(2).strip(),
                }
                evt = ("build_step_start", {
                    "index": int(m.group(1)),
                    "stepOp": m.group(2).strip(),
                    "line": raw[:260],
                })
        elif raw.startswith("sw_forge build done "):
            try:
                obj = json.loads(raw[len("sw_forge build done "):])
            except Exception:  # noqa: BLE001
                obj = None
            if isinstance(obj, dict):
                step = {
                    "index": obj.get("index"),
                    "op": str(obj.get("op") or ""),
                    "name": str(obj.get("name") or ""),
                }
                steps = STATE.setdefault("buildCompletedSteps", [])
                steps.append(step)
                if len(steps) > 200:
                    del steps[:-200]
                name = step["name"]
                if name:
                    feats = STATE.setdefault("buildCreatedFeatures", [])
                    if name not in feats:
                        feats.append(name)
                        if len(feats) > 200:
                            del feats[:-200]
                STATE["buildCurrentStep"] = None
                evt = ("build_step_done", {
                    "index": step["index"],
                    "stepOp": step["op"],
                    "name": name,
                    "elapsedMs": obj.get("elapsedMs"),
                    "childTs": obj.get("ts"),
                })
    return evt


def _op_begin(op, req_id):
    now = time.time()
    with _STATE_LOCK:
        STATE.update(op=op, reqId=req_id, startedAt=now,
                     lastSignalAt=now, lastSignal="dispatched", signalCount=0,
                     buildCompletedSteps=[], buildCreatedFeatures=[],
                     buildCurrentStep=None)


def _op_end():
    with _STATE_LOCK:
        STATE.update(op=None, reqId=None, startedAt=None)


def _note_reply_sw_state(op, reply, child_pid=None, tail=None):
    """从回包识别 SW 崩溃/掉线，写一条明确的 sw_crash 事件，不靠 sysmon 反推。"""
    if not isinstance(reply, dict):
        return
    now = time.time()
    op_key = str(op or "").strip().lower()
    if reply.get("ok"):
        if op_key not in ("status", "health_check", "selftest", "journal", "journal_mark"):
            _LAST_SW_OK["at"] = now
            _LAST_SW_OK["op"] = op_key
            _CRASH_EVENT["lastAt"] = 0.0
        return
    raw_text = json.dumps(reply, ensure_ascii=False, default=str)
    is_rpc = bool(_RPC_LOST_RE.search(raw_text))
    code = str(reply.get("code") or "")
    is_not_running = code == "SW_NOT_RUNNING" or "SW_NOT_RUNNING" in raw_text
    if not is_rpc and not is_not_running:
        return
    if not is_rpc:
        # 用户手动关闭 SW 也会得到 SW_NOT_RUNNING；只把最近还正常干过活的情况算崩溃。
        if not _LAST_SW_OK["at"] or (now - _LAST_SW_OK["at"]) > 1800.0:
            return
    if now - float(_CRASH_EVENT.get("lastAt") or 0.0) < 60.0:
        return
    data = reply.get("data") if isinstance(reply.get("data"), dict) else {}
    with _STATE_LOCK:
        completed = [dict(x) for x in (STATE.get("buildCompletedSteps") or [])]
        created = list(STATE.get("buildCreatedFeatures") or [])
        current = (dict(STATE["buildCurrentStep"])
                   if isinstance(STATE.get("buildCurrentStep"), dict) else None)
        last_signal = STATE.get("lastSignal")
    if isinstance(data.get("completedSteps"), list) and data.get("completedSteps"):
        completed = [
            {"index": x.get("index"), "op": str(x.get("op") or ""),
             "name": str(x.get("name") or "")}
            for x in data.get("completedSteps") if isinstance(x, dict)
        ]
    failed = data.get("failedStep") if isinstance(data.get("failedStep"), dict) else None
    if isinstance(failed, dict) and failed.get("index") is not None:
        current = {"index": failed.get("index"), "op": str(failed.get("op") or "")}
    elif current:
        # STATE 里当前步字段叫 op；统一成与 build 失败报告一致的 index/op。
        current = {"index": current.get("index"), "op": str(current.get("op") or "")}
    _CRASH_EVENT["lastAt"] = now
    event(
        "sw_crash",
        detectedBy="rpc_unavailable" if is_rpc else "sw_not_running",
        op=str(op or ""),
        code=code,
        message=str(reply.get("message") or "")[:300],
        childPid=child_pid,
        currentStep=current,
        completedSteps=completed,
        createdFeatures=created,
        lastSignal=last_signal,
        lastOkOp=_LAST_SW_OK["op"] or None,
        lastOkAgoSec=(round(now - _LAST_SW_OK["at"], 1) if _LAST_SW_OK["at"] else None),
        tail=[str(x)[:220] for x in (tail or [])[-6:]],
    )


def _op_view():
    """把 STATE 摊成给模型看的字段。只读快照。

    progress_stalled 只表达"活着但没动静"，**绝不参与 kill / 重启 / 拒绝下一请求**
    —— 误杀长装配的代价远大于多等十分钟。
    """
    now = time.time()
    with _STATE_LOCK:
        cur, started, last = STATE["op"], STATE["startedAt"], STATE["lastSignalAt"]
        sig, cnt, req = STATE["lastSignal"], STATE["signalCount"], STATE["reqId"]
    if not cur:
        return {"name": None, "reqId": None, "elapsedSec": None,
                "progress_age_sec": None, "progress_stalled": False,
                "no_progress_sec": NO_PROGRESS_SEC, "signalCount": 0,
                "budgetSec": None, "budgetSource": None,
                "lastSignal": None, "hint": None}
    age = round(now - last, 1) if last else None
    elapsed = round(now - started, 1) if started else None
    limit = _no_progress_sec(cur)
    budget, budget_source = _op_budget(cur)
    stalled = bool(age is not None and age >= limit)
    if stalled:
        first = False
        with _STATE_LOCK:
            if _STALL_LOGGED["req"] != req:
                _STALL_LOGGED["req"] = req
                first = True
        if first:
            event("stalled", op=cur, reqId=req, elapsedSec=elapsed,
                  progressAgeSec=age, limitSec=limit)
        hint = ("已 %.0f 秒无任何输出（本 op 阈值 %.0f 秒）：先 GET /log?n=50 看最后一步，"
                "再决定继续等还是 /reload；子进程未被杀，状态仍是 running" % (age, limit))
    else:
        hint = ("在跑，最近一次输出在 %.0f 秒前（静止阈值 %.0f 秒 / 本 op 预算 %.0f 秒），"
                "按原 timeout 继续等；不要重复发同一条 op" % (age or 0, limit, budget))
    return {"name": cur, "reqId": req, "elapsedSec": elapsed,
            "progress_age_sec": age, "progress_stalled": stalled,
            "no_progress_sec": limit, "signalCount": cnt,
            "budgetSec": budget, "budgetSource": budget_source,
            "lastSignal": sig, "hint": hint}


# ---------------------------------------------------------------- 长等待窗口化（O1）
# 长等待窗口化（源自 2026-11-01 的实测教训）：
#   踩过的坑：工具参数被 deepFreeze 后，包装层改 timeout_ms 会静默失败，
#   "装上看守卫，实际裸奔"；真正能用的做法是参数原样不动、只给等待设一个窗口，
#   窗口到点返回**正常成功结果**（不是抛错——抛错只是换一种方式把对话打断）。
#
# 关键顺序不是 Promise.race，而是：**先有 job（异步），才有"守卫长等待"**。
#   本地桥原来是纯同步的：一次长 COM 任务占住一个 HTTP 请求最长 900 秒，调用方要么干等
#   （外层先超时 → 结果丢了，SW 里还在跑，状态不可知），要么重试（多吃一次 COM 派发）。
#
# 三条语义，不许多：
#   窗口内跑完     -> 原样返回 op 结果（老用法无感，只多 jobId/secs）
#   窗口到点没完   -> 立刻回 {"pending":true,"jobId":..}，op 后台继续，**绝不杀**
#   已有 op 在跑   -> 立刻回 {"busy":true,"jobId":..}，不排队、不阻塞（排队是 O2 的事）
WINDOW_SEC = _env_sec("SW_BRIDGE_WINDOW_SEC", 25)
JOB_TTL_SEC = 1800.0
MAX_JOBS = 40

_JOBS = collections.OrderedDict()      # jobId -> Job，保持插入序便于淘汰
_JOB_LOCK = threading.Lock()
_ACTIVE = {"id": None}                 # 同一时刻只许一个 op 动 COM（SW 是单实例）

# --- 回执计数：补上"窗口化到底有没有生效"的证据缺口 ---
# 2026-12-16 生产实测（126 分钟 / 720 采样 / 569 job）暴露的局限：/jobs 只能证明
# "后台在跑"，证明不了调用方当时收到的是 pending 回执还是直接结果，所以 23 个超窗口
# 的 job 里到底有几个真的走了异步路径，从 job 侧永远说不清。
# 三个计数器只回答这一个问题，不承载别的语义：
#   submit  —— 收到 /op 的次数（含被拒的）
#   pending —— 真的回了 {"pending":true} 的次数（窗口到点、op 还在跑）
#   busy    —— 真的回了 BUSY 的次数（已有 op 在跑，本次被拒）
# 生命周期与 job 注册表一致：daemon 重启清零，since 记清零时刻。
_COUNTS = {"submit": 0, "pending": 0, "busy": 0, "merged": 0, "since": time.time()}

# --- 短时独占预约（lease）：给实机回归一个不被打断的窗口 ---
# 共享同一台 SW 时，golden 这类依赖活动文档的多步脚本会被别的会话中途 build/切换文档打断。
# 约定：POST /lease {holder, ttlSec, waitSec} 在桥空闲时拿一个短时 token；lease 生效期间
# 其他 /op（不带匹配 leaseToken）统一回 BUSY（带 lease:true / leaseHolder），不排队、不落子进程；
# POST /lease/release {token} 释放；桥重启或过期自动失效。
_LEASE = {"holder": None, "token": None, "createdAt": 0.0, "expiresAt": 0.0}
LEASE_DEFAULT_TTL_SEC = 120.0
LEASE_MAX_TTL_SEC = 600.0


def _lease_active_locked(now=None):
    """调用方须持有 _JOB_LOCK。返回有效 lease dict 或 None；顺手清过期 lease。"""
    now = time.time() if now is None else now
    if not _LEASE["token"]:
        return None
    if _LEASE["expiresAt"] <= now:
        _LEASE.update(holder=None, token=None, createdAt=0.0, expiresAt=0.0)
        return None
    return dict(_LEASE)


def lease_view():
    """对外视图：不暴露 token（否则读 /health 即可绕过预约）。"""
    with _JOB_LOCK:
        cur = _lease_active_locked()
    if not cur:
        return {"active": False, "holder": None, "remainingSec": 0.0}
    return {"active": True, "holder": cur["holder"],
            "remainingSec": round(max(0.0, cur["expiresAt"] - time.time()), 1),
            "ttlSec": round(cur["expiresAt"] - cur["createdAt"], 1)}


def lease_acquire(holder, ttl_sec=None, wait_sec=None):
    """桥空闲时拿短时预约；若已有 job/别人 lease，最多等 wait_sec 再给 BUSY。"""
    holder = str(holder or "").strip()[:80]
    if not holder:
        return {"ok": False, "code": "BAD_REQUEST", "message": "holder 必须是非空字符串"}
    try:
        ttl = float(ttl_sec) if ttl_sec is not None else LEASE_DEFAULT_TTL_SEC
    except (TypeError, ValueError):
        ttl = LEASE_DEFAULT_TTL_SEC
    ttl = max(5.0, min(LEASE_MAX_TTL_SEC, ttl))
    try:
        wait = float(wait_sec) if wait_sec is not None else 0.0
    except (TypeError, ValueError):
        wait = 0.0
    wait = max(0.0, min(300.0, wait))
    deadline = time.time() + wait
    while True:
        with _JOB_LOCK:
            now = time.time()
            cur = _lease_active_locked(now)
            if cur is not None:
                if cur["holder"] == holder:
                    # 同一 holder 重入：延长过期时间，返回同一 token（幂等）
                    _LEASE["expiresAt"] = now + ttl
                    return {"ok": True, "data": {
                        "holder": holder, "token": cur["token"], "ttlSec": ttl,
                        "remainingSec": ttl, "reused": True}}
                reply = {"ok": False, "code": "BUSY", "busy": True, "lease": True,
                         "leaseHolder": cur["holder"], "activeOp": "lease:%s" % cur["holder"],
                         "retryAfterSec": max(1, int(math.ceil(cur["expiresAt"] - now))),
                         "hint": "桥已被 %s 预约占用（剩余约 %.0fs）；等预约释放或过期后原样重发，不要强抢。"
                                 % (cur["holder"], cur["expiresAt"] - now)}
            else:
                act = _JOBS.get(_ACTIVE["id"] or "")
                if act is not None and not act.finishedAt:
                    reply = {"ok": False, "code": "BUSY", "busy": True,
                             "activeOp": act.op, "activeJobId": act.id,
                             "elapsedSec": round(now - (act.startedAt or act.createdAt), 1),
                             "retryAfterSec": 2,
                             "hint": "桥正忙（%s 在跑），等当前 op 结束后再预约。" % act.op}
                else:
                    tok = uuid.uuid4().hex
                    _LEASE.update(holder=holder, token=tok, createdAt=now, expiresAt=now + ttl)
                    event("lease_acquire", holder=holder, ttlSec=ttl)
                    return {"ok": True, "data": {
                        "holder": holder, "token": tok, "ttlSec": ttl,
                        "remainingSec": ttl, "reused": False}}
        if time.time() >= deadline:
            return reply
        time.sleep(0.5)


def lease_release(token):
    tok = str(token or "").strip()
    with _JOB_LOCK:
        cur = _lease_active_locked()
        if cur is None:
            return {"ok": True, "data": {"released": False, "reason": "no_active_lease"}}
        if not tok or tok != cur["token"]:
            return {"ok": False, "code": "LEASE_NOT_OWNED",
                    "message": "token 不匹配，只有持有者能释放预约"}
        holder = cur["holder"]
        _LEASE.update(holder=None, token=None, createdAt=0.0, expiresAt=0.0)
    event("lease_release", holder=holder)
    return {"ok": True, "data": {"released": True, "holder": holder}}


class Job:
    def __init__(self, op, args, timeout, source="default"):
        self.id = uuid.uuid4().hex[:8]
        self.op = op
        self.args = args
        self.timeout = timeout
        self.budgetSource = source
        self.createdAt = time.time()
        self.startedAt = None
        self.finishedAt = None
        self.reply = None
        self.done = threading.Event()

    def run(self):
        self.startedAt = time.time()
        try:
            self.reply = CHILD.call(self.op, self.args, self.timeout,
                                    budget_source=self.budgetSource)
        except Exception as exc:  # noqa: BLE001
            self.reply = {"ok": False, "code": "DAEMON_ERROR",
                          "message": "%s: %s" % (type(exc).__name__, exc)}
        finally:
            now = time.time()
            self.finishedAt = now
            reply = self.reply or {}
            ms = int((now - (self.startedAt or self.createdAt)) * 1000)
            fields = {"job": self.id, "op": self.op, "ok": bool(reply.get("ok")), "ms": ms}
            _p = _arg_path(self.args)
            if _p:
                fields["path"] = _p
            if reply.get("code"):
                fields["code"] = reply.get("code")
            if reply.get("ok") is False and reply.get("message"):
                fields["msg"] = str(reply.get("message"))[:240]
            event("job_end", **fields)
            with _JOB_LOCK:            # 先撤活动位，再放闸，避免刚结束就被判"忙"
                if _ACTIVE["id"] == self.id:
                    _ACTIVE["id"] = None
            self.done.set()


def _prune_jobs():
    now = time.time()
    for jid in list(_JOBS):
        j = _JOBS[jid]
        if j.finishedAt and now - j.finishedAt > JOB_TTL_SEC:
            _JOBS.pop(jid, None)
    while len(_JOBS) > MAX_JOBS:
        victim = next((jid for jid, j in _JOBS.items() if j.finishedAt), None)
        if victim is None:
            break
        _JOBS.pop(victim, None)


def _arg_path(args):
    """事件/回包里给文件类 op 补一条可读路径（最多 400 字符）。"""
    if not isinstance(args, dict):
        return ""
    raw = args.get("path") or args.get("file") or ""
    if not raw:
        return ""
    text = str(raw).strip()
    return text[:400] if text else ""


def _same_open_target(args_a, args_b):
    pa, pb = _arg_path(args_a), _arg_path(args_b)
    if not pa or not pb:
        return False
    try:
        ka = os.path.normcase(os.path.abspath(os.path.expandvars(os.path.expanduser(pa))))
        kb = os.path.normcase(os.path.abspath(os.path.expandvars(os.path.expanduser(pb))))
        return ka == kb
    except Exception:  # noqa: BLE001
        return pa.lower() == pb.lower()


def _job_result(job):
    out = dict(job.reply or {})
    out["jobId"] = job.id
    out["secs"] = round((job.finishedAt or time.time()) - (job.startedAt or job.createdAt), 1)
    return out


def job_view(job):
    now = time.time()
    if not job.finishedAt:
        return {"jobId": job.id, "op": job.op, "state": "running",
                "elapsedSec": round(now - (job.startedAt or job.createdAt), 1),
                "progress": _op_view(),
                "hint": "还在跑，没失败也没被杀。继续 /job?jobId=%s&wait=N 等，"
                        "或看 /health 的 op 块判断是不是没进展" % job.id}
    return {"jobId": job.id, "op": job.op, "state": "done",
            "elapsedSec": round(job.finishedAt - (job.startedAt or job.createdAt), 1),
            "result": _job_result(job)}


def job_active_view():
    with _JOB_LOCK:
        j = _JOBS.get(_ACTIVE["id"] or "")
    if j is None or j.finishedAt:
        return None
    return {"jobId": j.id, "op": j.op,
            "elapsedSec": round(time.time() - (j.startedAt or j.createdAt), 1)}


def job_submit(op, args, timeout=None, window=None, lease_token=None):
    """窗口化派发。window<=0 = 回到老的全阻塞行为（CLI 默认走这条，脚本兼容优先）。

    timeout=None 表示"按 op 表定"（K3）。显式给值仍最高优先——老脚本传 900 的行为不变。
    """
    if not op or not isinstance(op, str):
        event("bad_request", method="POST", route="/op",
              op=str(op or "")[:80], message="op 必须是非空字符串")
        return {"ok": False, "code": "BAD_REQUEST", "message": "op 必须是非空字符串"}
    if args is None:
        args = {}
    if not isinstance(args, dict):
        event("bad_request", method="POST", route="/op",
              op=str(op)[:80], message="args 必须是对象")
        return {"ok": False, "code": "BAD_REQUEST", "message": "args 必须是对象"}
    budget, budget_source = _resolve_budget(op, args, timeout)
    try:
        win = WINDOW_SEC if window is None else float(window)
    except (TypeError, ValueError):
        win = WINDOW_SEC

    reuse = None
    with _JOB_LOCK:
        _prune_jobs()
        _COUNTS["submit"] += 1
        lease = _lease_active_locked()
        if lease is not None and str(lease_token or "") != lease["token"]:
            _COUNTS["busy"] += 1
            remain = max(0.0, lease["expiresAt"] - time.time())
            event("busy", op=op, leaseHolder=lease["holder"], remainingSec=round(remain, 1))
            return {"ok": False, "code": "BUSY", "busy": True, "lease": True,
                    "leaseHolder": lease["holder"], "activeOp": "lease:%s" % lease["holder"],
                    "retryAfterSec": max(1, int(math.ceil(remain))),
                    "hint": "桥已被 %s 短时预约（剩余约 %.0fs），不是 SW 故障；等预约释放/过期后原样重发。"
                            % (lease["holder"], remain)}
        cur = _JOBS.get(_ACTIVE["id"] or "")
        if cur is not None and not cur.finishedAt:
            if op == "open" and cur.op == "open" and _same_open_target(args, cur.args):
                reuse = cur
                _COUNTS["merged"] += 1
                event("job_merge", job=cur.id, op=op, path=_arg_path(args),
                      elapsedSec=round(time.time() - (cur.startedAt or cur.createdAt), 1))
            else:
                _COUNTS["busy"] += 1
                cur_elapsed = round(time.time() - (cur.startedAt or cur.createdAt), 1)
                busy_fields = {"op": op, "activeOp": cur.op, "activeJob": cur.id,
                               "elapsedSec": cur_elapsed}
                if _arg_path(args):
                    busy_fields["requestedPath"] = _arg_path(args)
                if _arg_path(cur.args):
                    busy_fields["activePath"] = _arg_path(cur.args)
                event("busy", **busy_fields)
                # 忙是**正常状态**，不是错误：hint 必须把"别重发"写死，否则模型会把 BUSY 当失败去重试。
                # R6（2026-12-21）：这个 jobId 是**别人的**在跑的 job，拿它去 /job 永远取不到本次调用的
                # 结果（实测 GET /job 对别人已结束的 job 回 404 无 JSON 体）。所以显式给 ownJob:false、
                # activeJobId、budgetLeftSec、retryAfterSec：调用方等一会儿原样重发就行，不要追 id。
                # jobId 保留只为兼容老调用方，语义等于 activeJobId。
                budget_total = float(cur.timeout or 0)
                budget_left = max(0.0, budget_total - cur_elapsed) if budget_total else None
                if budget_left is None:
                    retry = 3
                else:
                    retry = int(max(1, min(20, math.ceil(budget_left / 4.0) or 1)))
                busy_reply = {"ok": False, "code": "BUSY", "busy": True,
                        "jobId": cur.id, "activeJobId": cur.id, "ownJob": False,
                        "op": cur.op, "activeOp": cur.op,
                        "elapsedSec": cur_elapsed,
                        "budgetLeftSec": None if budget_left is None else round(budget_left, 1),
                        "retryAfterSec": retry,
                        "hint": "忙：SolidWorks 单实例，一次只跑一个 op。当前在跑的是**另一个请求**"
                                "（job %s，%s，已 %.1fs），这个 jobId 不是你的，拿它取不到本次结果。"
                                "等约 %ds 后把同一条命令原样重发即可；别连发、别改参数。"
                                % (cur.id, cur.op, cur_elapsed, retry)}
                if _arg_path(args):
                    busy_reply["requestedPath"] = _arg_path(args)
                if _arg_path(cur.args):
                    busy_reply["activePath"] = _arg_path(cur.args)
                return busy_reply
        if reuse is None:
            job = Job(op, args, budget, budget_source)
            _JOBS[job.id] = job
            _ACTIVE["id"] = job.id
            submit_fields = {"job": job.id, "op": op, "timeout": budget,
                             "budgetSource": budget_source, "window": win,
                             "argKeys": sorted(args)[:12]}
            if _arg_path(args):
                submit_fields["path"] = _arg_path(args)
            event("job_submit", **submit_fields)

    if reuse is not None:
        # 同路径 open 在跑：并入它的等待队列，不另起子进程、不占用新 job。
        # 若窗口内跑完直接拿到同一份结果；窗口到点给 sharedJob 提示继续查同一个 jobId。
        if win <= 0:
            reuse.done.wait()
            out = _job_result(reuse)
            out["sharedJob"] = True
            return out
        if reuse.done.wait(win):
            out = _job_result(reuse)
            out["sharedJob"] = True
            return out
        with _JOB_LOCK:
            _COUNTS["pending"] += 1
        q_elapsed = round(time.time() - (reuse.startedAt or reuse.createdAt), 1)
        event("pending", job=reuse.id, op=op, shared=True,
              path=_arg_path(args), elapsedSec=q_elapsed, windowSec=win)
        return {"ok": True, "pending": True, "jobId": reuse.id, "ownJob": True,
                "sharedJob": True, "op": op,
                "elapsedSec": q_elapsed, "windowSec": win,
                "hint": "同路径 open 已在执行（job %s，已 %.0f 秒），本次已并入等待、没有重复打开；"
                        "继续用 GET /job?jobId=%s&wait=60 取结果，别重发"
                        % (reuse.id, q_elapsed, reuse.id)}

    threading.Thread(target=job.run, daemon=True).start()

    if win <= 0:
        job.done.wait()
        return _job_result(job)
    if job.done.wait(win):
        return _job_result(job)
    with _JOB_LOCK:
        _COUNTS["pending"] += 1
    event("pending", job=job.id, op=op,
          elapsedSec=round(time.time() - (job.startedAt or job.createdAt), 1), windowSec=win)
    return {"ok": True, "pending": True, "jobId": job.id, "op": op,
            "elapsedSec": round(time.time() - (job.startedAt or job.createdAt), 1),
            "windowSec": win,
            "hint": "op 还在跑（已 %.0f 秒，窗口 %.0f 秒）。这不是失败、子进程没被杀：别重发，"
                    "用 GET /job?jobId=%s&wait=60 或 sw job %s 取结果"
                    % (time.time() - (job.startedAt or job.createdAt), win, job.id, job.id)}


class ChildDied(RuntimeError):
    pass


# R5（2026-12-21）：CHILD_DEAD 是瞬时错误——子进程退了可以重拉，SW 里的文档/实体不丢。
# 回包带 retryable:true + 这句人话，调用方不用翻文档才知道"原样重发就行"。
_CHILD_DEAD_HINT = ("执行子进程退了（不是 op 本身报错）。下一次请求会自动重启它，"
                    "SW 里的文档和实体不丢；原样重发本条即可。")


def op_dirs():
    """功能包的 py 目录（packages 下除 core 外的各包）。forge_server 只会自动扫
    core/py 自己的 ops_*.py，别的包靠 SW_FORGE_OP_PATH 显式挂进来。
    默认按 packages/*/py 实测扫描，避免每加一个包都要改这里。"""
    env_val = os.environ.get("SW_FORGE_OP_PATH", "").strip()
    if env_val:
        return [p for p in env_val.split(";") if p.strip()]
    out = []
    try:
        root = PY_DIR.parent.parent
        for d in sorted(root.glob("*/py")):
            if d.resolve() == PY_DIR.resolve():
                continue
            if list(d.glob("ops_*.py")):
                out.append(str(d))
    except Exception:  # noqa: BLE001
        pass
    return out


class Child:
    """养一个 forge_server 子进程，串行收发。"""

    def __init__(self, script: Path):
        self.script = script
        self.proc = None
        self.q = queue.Queue()
        self.stderr_tail = collections.deque(maxlen=400)
        self.started_at = None
        self.op_count = None
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self._expected = {}        # 子进程 pid -> 主动杀它的原因（reload/timeout/...）

    # ---- 生命周期 ----------------------------------------------------
    def ensure(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self._kill_quiet()
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        # 配置文件里写了 work 时，把解析结果显式传给子进程（forge_server/recorder 按环境变量取）。
        if not env.get("SW_FORGE_WORK", "").strip():
            env["SW_FORGE_WORK"] = str(_work_dir())
        extra = op_dirs()
        if extra:
            env["SW_FORGE_OP_PATH"] = ";".join(extra)
        # 配置文件 card_gate（off/warn/on）→ 子进程开工卡闸门；环境变量已显式设了以环境变量为准。
        if not env.get("SW_FORGE_CARD_GATE", "").strip():
            gate = str(_config_data().get("card_gate") or "").strip()
            if gate:
                env["SW_FORGE_CARD_GATE"] = gate
        self.proc = subprocess.Popen(
            [sys.executable, str(self.script)],
            cwd=str(self.script.parent),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            # swd.py 可能以 DETACHED_PROCESS 方式运行；不加 CREATE_NO_WINDOW 时，
            # 控制台版 python.exe 会为 forge_server.py 新分配一个可见黑框。
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.q = queue.Queue()
        self.started_at = time.time()
        self.op_count = None
        self.ready.clear()
        event("child_spawn", childPid=self.proc.pid, script=str(self.script), opDirs=extra)
        # 子进程换了，旧的 lastSignalAt 就是假证据，重置从现在开始算
        with _STATE_LOCK:
            STATE["lastSignalAt"] = time.time()
        threading.Thread(target=self._pump_stdout, args=(self.proc, self.q), daemon=True).start()
        threading.Thread(target=self._pump_stderr, args=(self.proc,), daemon=True).start()

    def _pump_stdout(self, proc, q):
        try:
            for line in proc.stdout:
                q.put(line)
        except Exception:  # noqa: BLE001
            pass
        q.put(None)

    def _pump_stderr(self, proc):
        try:
            # 逐行 flush：之前只 write 不 flush，日志文件要等缓冲满了/子进程退出才更新，
            # 看 sw-bridge-stderr.log 会以为日志停了（/health 的 stderrTail 却是新的）。
            with LOG_FILE.open("a", encoding="utf-8", buffering=1) as fh:
                fh.write("\n===== %s 子进程启动 =====\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
                fh.flush()
                for line in proc.stderr:
                    line = line.rstrip("\n")
                    self.stderr_tail.append(line)
                    evt = _sig(line)    # O3：子进程还在说话 = 还在活着；顺带产步骤事件
                    if evt:
                        try:
                            event(evt[0], **evt[1])
                        except Exception:  # noqa: BLE001
                            pass
                    if "个 op" in line and not self.ready.is_set():
                        m = re.search(r"共\s*(\d+)\s*个", line)
                        if m:
                            self.op_count = int(m.group(1))
                            self.ready.set()
                            event("child_ready", childPid=proc.pid, opCount=self.op_count,
                                  ms=int((time.time() - self.started_at) * 1000) if self.started_at else None)
                    fh.write(line + "\n")
                    try:
                        fh.flush()
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            # 子进程 stderr 断了 = 子进程退了（或被杀）。主动杀的有 _expected 原因，其余算意外。
            try:
                rc = proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                rc = proc.poll()
            reason = self._expected.pop(proc.pid, "")
            event("child_exit", childPid=proc.pid, returncode=rc, expected=bool(reason),
                  reason=reason or "died",
                  tail=[x[:240] for x in list(self.stderr_tail)[-4:]])

    def _kill_quiet(self, reason="reap"):
        p = self.proc
        self.proc = None
        if p is None:
            return
        try:
            if p.poll() is None:
                self._expected[p.pid] = reason
                p.kill()
                p.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass

    def reload(self, wait_sec: float = 30.0):
        with self.lock:
            self._kill_quiet("reload")
            self.ensure()
            pid = getattr(self.proc, "pid", None)
        # 锁外等就绪：ready 由 stderr 泵在打印"共 N 个 op"时置位。
        # 这样 /reload 返回后再发请求，不会撞上子进程还在 import/连 COM 的冷启动窗口。
        t0 = time.time()
        ready = self.ready.wait(timeout=wait_sec)
        return {"reloaded": True, "pid": pid, "ready": ready,
                "waitedMs": int((time.time() - t0) * 1000),
                "opCount": self.op_count}

    # ---- 派发 --------------------------------------------------------
    def _timeout_reply(self, op, budget, source, started, args=None):
        """预算用尽的回包。带上"它到底还在不在干活"的证据，别让调用方盲猜。"""
        elapsed = time.time() - started
        req_path = _arg_path(args)
        age = _op_view().get("progress_age_sec")
        stats = OP_STATS_SEC.get(str(op or "").strip().lower())
        baseline = ("（该 op 实测 p95 %.1f 秒 / max %.1f 秒）" % stats) if stats else ""
        if age is not None and age <= 30.0:
            hint = ("最后一次输出在 %.0f 秒前，像是还在干活：先 status/inspect 确认结果，"
                    "不要直接换新请求重发；确认确实未执行后，大件再带 args.budget_s=%d 重试。"
                    % (age, int(max(budget * 2, 300))))
        else:
            hint = ("已 %s 秒无任何输出，多半真卡在 COM：先 GET /log?n=50 看最后一步并 "
                    "status/inspect 确认结果，再决定 /reload 还是重试；不要盲目重发。"
                    % ("?" if age is None else "%.0f" % age))
        if str(op or "").strip().lower() in (
                "drawing", "drawing_section", "drawing_export",
                "drawing_dimension", "drawing_review"):
            hint += ("；工程图 op 超时后先查 census/活动文档或目标文件是否已生成"
                     "（看 bytes/mtime）或用 drawing_review 回读，确认图纸确实没建出"
                     "再重试，避免重复追加同名视图")
        timeout_fields = {"op": op, "budgetSec": round(float(budget), 1), "source": source,
                          "elapsedSec": round(elapsed, 1), "progressAgeSec": age}
        if req_path:
            timeout_fields["path"] = req_path
        event("timeout", **timeout_fields)
        with _STATE_LOCK:
            completed = [dict(x) for x in (STATE.get("buildCompletedSteps") or [])]
            created = list(STATE.get("buildCreatedFeatures") or [])
            current_step = (dict(STATE["buildCurrentStep"])
                            if isinstance(STATE.get("buildCurrentStep"), dict) else None)
        reply = {"ok": False, "code": "OPERATION_TIMEOUT", "legacy_code": "TIMEOUT",
                "op": op, "outcome": "UNKNOWN_OR_RUNNING",
                "requires_outcome_check": True, "retryable": False,
                "budget_s": round(float(budget), 1), "budget_source": source,
                "elapsed_s": round(elapsed, 1), "progress_age_sec": age,
                "message": "本 op 预算 %.0f 秒用尽（来源 %s），子进程已杀；"
                           "结果未知或仍在运行，不代表没执行%s"
                           % (float(budget), source, baseline),
                "hint": hint}
        if req_path:
            reply["path"] = req_path
        # T53/T11（2027-01-01）：build 超时回包补已完成步骤与已写入特征树的名字，
        # 让调用方回读后拆批续跑，不再盲猜或整批重发。
        is_build = str(op or "").strip().lower() == "build"
        if is_build or completed or created:
            reply["completedSteps"] = completed
            reply["completedStepCount"] = len(completed)
            reply["createdFeatures"] = created
            reply["inProgressStep"] = current_step
            if completed or created:
                names = "、".join(created[:12]) if created else "（尚未读到特征名）"
                reply["message"] += ("；超时前已完成 %d 步，已写入特征树：%s"
                                     % (len(completed), names))
                reply["hint"] += ("；先回读特征树/体积确认已建部分，再只续跑未完成步骤"
                                  "（复杂看图件单批 ≤8 步），禁止整批重发")
        return reply

    def call(self, op, args, timeout=DEFAULT_TIMEOUT, budget_source="default"):
        if not op or not isinstance(op, str):
            return {"ok": False, "code": "BAD_REQUEST", "message": "op 必须是非空字符串"}
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return {"ok": False, "code": "BAD_REQUEST", "message": "args 必须是对象"}

        with self.lock:
            self.ensure()
            req_id = uuid.uuid4().hex[:8]
            started = time.time()
            payload = json.dumps({"id": req_id, "op": op, "args": args}, ensure_ascii=False) + "\n"
            # O3：从这里开始算"当前 op"，任何一行子进程输出都会刷新 progress_age_sec。
            # 退出路径（成功 / TIMEOUT / CHILD_DEAD）一律走 finally，不留脏状态。
            _op_begin(op, req_id)
            try:
                try:
                    self.proc.stdin.write(payload)
                    self.proc.stdin.flush()
                except Exception as exc:  # noqa: BLE001
                    self._kill_quiet("write_fail")
                    return {"ok": False, "code": "CHILD_DEAD", "retryable": True,
                            "message": "写管道失败：%s" % exc, "retry_hint": _CHILD_DEAD_HINT}

                deadline = time.time() + float(timeout)
                while True:
                    remain = deadline - time.time()
                    if remain <= 0:
                        self._kill_quiet("timeout")
                        return self._timeout_reply(op, timeout, budget_source, started, args=args)
                    try:
                        line = self.q.get(timeout=remain)
                    except queue.Empty:
                        self._kill_quiet("timeout")
                        return self._timeout_reply(op, timeout, budget_source, started, args=args)
                    if line is None:
                        # EOF：子进程自己退了。stdout 里可能有非 JSON 的 print，宽容跳过。
                        self._kill_quiet("eof")
                        return {"ok": False, "code": "CHILD_DEAD", "retryable": True,
                                "message": "子进程退出。stderr 尾巴：%s" % " | ".join(list(self.stderr_tail)[-6:]),
                                "retry_hint": _CHILD_DEAD_HINT}
                    line = line.strip()
                    if not line:
                        continue
                    _sig(line)
                    try:
                        reply = json.loads(line)
                    except json.JSONDecodeError:
                        # 有人往 stdout 打了日志，不是致命错误
                        self.stderr_tail.append("[stdout-noise] " + line)
                        continue
                    if reply.get("id") not in (req_id, None):
                        continue
                    reply.pop("id", None)
                    try:
                        _note_reply_sw_state(
                            op, reply,
                            child_pid=getattr(self.proc, "pid", None),
                            tail=list(self.stderr_tail)[-6:],
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    return reply
            finally:
                _op_end()

    # ---- 状态 --------------------------------------------------------
    def health(self):
        alive = self.proc is not None and self.proc.poll() is None
        return {
            "daemon": "up",
            "child": "running" if alive else "down",
            "pid": getattr(self.proc, "pid", None) if alive else None,
            "uptimeSec": round(time.time() - self.started_at, 1) if alive and self.started_at else None,
            "opCount": self.op_count,
            "ready": self.ready.is_set(),
            "script": str(self.script),
            "port": BOUND_PORT,
            "op": _op_view(),
            "lease": lease_view(),
            "jobs": {"active": job_active_view(), "recent": len(_JOBS),
                     "windowSec": WINDOW_SEC,
                     "counters": dict(_COUNTS)},
            # R5（2026-12-21）：两个高频计数提到顶层，排障时不用再钻 jobs.counters。
            # 口径与 jobs.counters.pending/busy 同一个变量（daemon 启动起累计，重启清零）：
            #   pendingCount —— 真的回过 {"pending":true} 的次数（窗口到点、op 转后台继续跑）
            #   busyCount    —— 真的回过 BUSY 的次数（已有 op 在跑、本次被拒）
            # 当前有没有 op 在跑看 jobs.active（active!=null 即忙）。
            "pendingCount": _COUNTS["pending"],
            "busyCount": _COUNTS["busy"],
            "mergedCount": _COUNTS.get("merged", 0),
            # 第三方机器上"桥起不来/连不上"九成是这五个值不对，一次摊开省得来回问
            "paths": {
                "pyDir": str(PY_DIR),
                "childScript": str(self.script),
                "opDirs": op_dirs(),
                "workDir": str(_work_dir()),
                "configFile": os.environ.get("SW_FORGE_CONFIG", "").strip() or "default",
                "logFile": str(LOG_FILE),
                "eventsDir": str(EVENTS_DIR),
                "eventsFile": str(_event_path()),
                "portFile": str(PORT_FILE),
                "python": SW_PY,
                "pythonVersion": "%d.%d.%d" % sys.version_info[:3],
            },
            "stderrTail": list(self.stderr_tail)[-8:],
        }


CHILD = Child(PY_DIR / "forge_server.py")


def scan_ops():
    """扫 ops_*.py 拿 op 名单。两种写法都认：@op 装饰器、OPS = {..} 字典。
    范围 = core/py 自身 + SW_FORGE_OP_PATH 挂进来的功能包。"""
    out = {}
    dirs = [PY_DIR]
    for p in op_dirs():
        d = Path(p)
        if d.exists() and d.resolve() != PY_DIR.resolve():
            dirs.append(d)
    for d in dirs:
        tag = "" if d.resolve() == PY_DIR.resolve() else "%s/" % d.parent.name
        for f in sorted(d.glob("ops_*.py")):
            txt = f.read_text(encoding="utf-8", errors="replace")
            names = []
            # @op 装饰器：@op / @op("x") 之后（可能还有别的装饰器）def name(
            for m in re.finditer(r"@op(?:\([^)]*\))?\s*\n(?:@[^\n]*\n)*def\s+(\w+)", txt):
                names.append(m.group(1))
            # OPS 字典末尾："key": func
            for m in re.finditer(r"OPS\s*=\s*\{(.*?)\}", txt, re.S):
                for k in re.finditer(r'"(\w+)"\s*:', m.group(1)):
                    if k.group(1) not in names:
                        names.append(k.group(1))
            out[tag + f.name] = names
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "sw-forge-bridge/1.0"

    def log_message(self, fmt, *args):  # 静音，daemon 自己的日志就够了
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(n).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def do_GET(self):
        path = self.path.split("?")[0]
        try:
            if path == "/health":
                return self._send(200, {"ok": True, "data": CHILD.health()})
            if path == "/ops":
                return self._send(200, {"ok": True, "data": {"total": sum(len(v) for v in scan_ops().values()),
                                                              "byFile": scan_ops()}})
            if path == "/budgets":
                # K3：把"每个 op 到底等多久"摊开。模型/人不用翻源码也能判断该不该重发。
                qs = _query(self.path)
                one = str(qs.get("op", "")).strip()
                if one:
                    sec, source = _op_budget(one)
                    return self._send(200, {"ok": True, "data": {
                        "op": one, "budget_s": sec, "source": source,
                        "stats": OP_STATS_SEC.get(one.lower())}})
                return self._send(200, {"ok": True, "data": {
                    "tableOff": _budget_table_off(), "default_s": DEFAULT_TIMEOUT,
                    "byOp": dict(sorted(OP_BUDGET_SEC_BY_OP.items())),
                    "byPrefix": [list(p) for p in OP_BUDGET_SEC_BY_PREFIX],
                    "stats": {k: list(v) for k, v in sorted(OP_STATS_SEC.items())},
                    "note": "budget 优先级：显式 timeout > args.budget_s > op 表 > 默认。"
                            "实测依据 docs/K3-op-budget-baseline-20261220.md"}})
            if path == "/log":
                n = 100
                if "n=" in self.path:
                    try:
                        n = int(self.path.split("n=")[1].split("&")[0])
                    except ValueError:
                        pass
                return self._send(200, {"ok": True, "data": {"lines": list(CHILD.stderr_tail)[-n:]}})
            if path == "/events":
                qs = _query(self.path)
                try:
                    n = int(qs.get("tail", "40") or 40)
                except ValueError:
                    n = 40
                return self._send(200, {"ok": True, "data": read_events(
                    tail=n, kind=qs.get("kind", ""), day=qs.get("day", ""))})
            if path in ("/job", "/jobs"):
                qs = _query(self.path)
                if path == "/jobs":
                    with _JOB_LOCK:
                        _prune_jobs()
                        items = list(_JOBS.values())
                    return self._send(200, {"ok": True, "data": {
                        "active": job_active_view(),
                        "jobs": [job_view(j) if j.finishedAt else
                                 {"jobId": j.id, "op": j.op, "state": "running",
                                  "elapsedSec": round(time.time() - (j.startedAt or j.createdAt), 1)}
                                 for j in items[-20:]]}})
                jid = qs.get("jobId", "")
                with _JOB_LOCK:
                    job = _JOBS.get(jid)
                if job is None:
                    return self._send(404, {"ok": False, "code": "NO_JOB",
                                            "message": "没有这个 jobId：%s（桥重启后 job 全部作废）" % jid})
                try:
                    wait = float(qs.get("wait", "0") or 0)
                except ValueError:
                    wait = 0.0
                if wait > 0 and not job.finishedAt:
                    job.done.wait(min(wait, 900.0))
                return self._send(200, {"ok": True, "data": job_view(job), "jobId": job.id})
            return self._send(404, {"ok": False, "code": "NO_ROUTE", "message": path})
        except Exception as exc:  # noqa: BLE001
            msg = "%s: %s" % (type(exc).__name__, exc)
            event("daemon_error", method="GET", route=path, message=msg)
            return self._send(500, {"ok": False, "code": "DAEMON_ERROR", "message": msg})

    def do_POST(self):
        path = self.path.split("?")[0]
        started = time.perf_counter()
        try:
            body = self._body()
        except Exception as exc:  # noqa: BLE001
            msg = "请求体不是合法 JSON：%s" % exc
            event("bad_request", method="POST", route=path, message=msg[:300])
            return self._send(400, {"ok": False, "code": "BAD_JSON", "message": msg})
        try:
            if path == "/lease":
                return self._send(200, lease_acquire(body.get("holder"), body.get("ttlSec"), body.get("waitSec")))
            if path == "/lease/release":
                return self._send(200, lease_release(body.get("token")))
            if path == "/reload":
                # reload = 杀子进程，等于把在跑的 op 一起杀掉。默认拒绝，要 kill 得显式 force。
                act = job_active_view()
                if act and not body.get("force"):
                    event("reload_denied", job=act["jobId"], op=act["op"], elapsedSec=act["elapsedSec"])
                    return self._send(409, {"ok": False, "code": "JOB_RUNNING", "jobId": act["jobId"],
                                            "op": act["op"], "elapsedSec": act["elapsedSec"],
                                            "hint": "有 op 在跑，reload 会杀掉它。先 GET /job?jobId=%s 等结束，"
                                                    "确实要中断再加 {\"force\":true}" % act["jobId"]})
                res = CHILD.reload()
                event("reload", force=bool(body.get("force")),
                      job=act["jobId"] if act else None, op=act["op"] if act else None,
                      childPid=res.get("pid"), ready=res.get("ready"),
                      waitedMs=res.get("waitedMs"), opCount=res.get("opCount"))
                return self._send(200, {"ok": True, "data": res})
            if path == "/op":
                # 入口先落一条 op_request：哪怕后面 job_submit 校验失败、桥忙或
                # 子进程出错，也能回答“刚才动的是哪个工具”。
                _req_args = body.get("args") if isinstance(body, dict) else None
                _req_op = str((body.get("op") if isinstance(body, dict) else "") or "")
                _req_event = {"op": _req_op,
                              "argKeys": sorted(_req_args)[:12] if isinstance(_req_args, dict) else []}
                if _arg_path(_req_args):
                    _req_event["path"] = _arg_path(_req_args)
                event("op_request", **_req_event)
                reply = job_submit(body.get("op"), body.get("args", {}),
                                   timeout=body.get("timeout"),
                                   window=body.get("window"),
                                   lease_token=body.get("leaseToken"))
                # 2026-12-21：op 回包绝不允许是 null 裸体。历史上 journal_mark 偶发回
                # 一个字面量 null，客户端 json.loads 出 None，驱动脚本被迫写 None→成功
                # 的兼容分支。这里兜底成 {ok, data}，让它永远是对象。
                if not isinstance(reply, dict):
                    reply = {"ok": True, "data": reply}
                reply["ms"] = int((time.perf_counter() - started) * 1000)
                return self._send(200, reply)
            return self._send(404, {"ok": False, "code": "NO_ROUTE", "message": path})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            msg = "%s: %s" % (type(exc).__name__, exc)
            event("daemon_error", method="POST", route=path, message=msg)
            return self._send(500, {"ok": False, "code": "DAEMON_ERROR", "message": msg})


class BridgeServer(ThreadingHTTPServer):
    """独占端口。

    Windows 上 SO_REUSEADDR 会让第二个进程"绑定成功"，但请求全落在先绑的那个身上
    —— 表现是"桥起来了、/health 也通，可它答的是别人的话"（实测两套桥同时起，第二套
    写进 .bridge-port 的端口是对的，却永远收不到请求）。第三方机器上最容易撞这一下。
    """
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


_BRIDGE_LOCK_FH = None


def _acquire_bridge_single_instance_lock():
    """同一台机器只允许一个 sw-bridge 进程持有 COM 串行权。

    SolidWorks 是单实例服务；源码 junction 与运行副本各起一个 daemon 时，两个子进程
    会同时切活动文档/改模型（2027-01-01 实测：motion list 被另一个桥的 sketch_face/build
    切走活动文档，耗时 85s 并回全 0 特征计数）。锁放在共享 EVENTS_DIR，进程退出即释放。
    """
    global _BRIDGE_LOCK_FH
    if _BRIDGE_LOCK_FH is not None:
        return True, ""
    lock_path = EVENTS_DIR / ".sw-bridge.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o666)
    except OSError as exc:
        return False, "无法创建单实例锁 %s：%s" % (lock_path, exc)
    fh = os.fdopen(fd, "r+b", buffering=0)
    try:
        fh.seek(0)
        if fh.read(1) == b"":
            fh.write(b"\n")
            fh.flush()
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        try:
            fh.close()
        except OSError:
            pass
        return False, "已有 sw-bridge 持有单实例锁 %s（%s）" % (lock_path, exc)
    _BRIDGE_LOCK_FH = fh
    return True, ""


def _bridge_on_port(port, timeout=0.35):
    """轻量探测端口上是不是已有本桥；不是桥/超时都返回 None。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % int(port), timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None
    info = data.get("data") if isinstance(data, dict) else None
    if isinstance(data, dict) and data.get("ok") and isinstance(info, dict) and info.get("daemon") == "up":
        return {"port": int(info.get("port") or port), "pid": info.get("pid")}
    return None


def _existing_bridge_info(cands):
    seen = set()
    for port in list(cands) + list(range(47901, 47911)):
        if port in seen:
            continue
        seen.add(port)
        hit = _bridge_on_port(port)
        if hit:
            return hit
    return None


def _bind(cands):
    """按候选端口逐个试绑。显式 SW_BRIDGE_PORT 时只有 1 个候选，失败直接报错（不猜）。"""
    last = None
    for p in cands:
        try:
            return BridgeServer(("127.0.0.1", p), Handler), p
        except OSError as exc:  # 端口被别的程序占了：往后挪一个再试
            last = exc
    raise SystemExit("候选端口全被占用 %s：%s" % (list(cands), last))


def main():
    global BOUND_PORT
    if not (PY_DIR / "forge_server.py").exists():
        print("找不到 %s\n用 SW_FORGE_PY_DIR 指到 sw-forge/packages/core/py" % (PY_DIR / "forge_server.py"),
              file=sys.stderr)
        return 2
    existing = _existing_bridge_info(PORT_CANDIDATES)
    if existing is not None:
        msg = ("拒绝启动第二个 sw-bridge：SolidWorks 单实例只允许一个桥，已有桥在 "
               "127.0.0.1:%s 运行（child pid=%s）。直接使用现有桥；要重启先关闭旧桥（sw.ps1 -Down）。"
               % (existing.get("port"), existing.get("pid")))
        print(msg, file=sys.stderr, flush=True)
        event("daemon_refused", reason="existing_bridge", active=existing,
              portFile=str(PORT_FILE))
        return 3
    locked, lock_msg = _acquire_bridge_single_instance_lock()
    if not locked:
        print("拒绝启动第二个 sw-bridge：%s；SolidWorks 单实例只允许一个桥。" % lock_msg,
              file=sys.stderr, flush=True)
        event("daemon_refused", reason="single_instance_lock",
              lockFile=str(EVENTS_DIR / ".sw-bridge.lock"), portFile=str(PORT_FILE))
        return 3
    srv, BOUND_PORT = _bind(PORT_CANDIDATES)
    try:                       # 让 sw.ps1 / 第三方脚本知道实际端口，不必猜
        PORT_FILE.write_text(str(BOUND_PORT), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    print("sw-bridge 监听 127.0.0.1:%d，脚本 %s" % (BOUND_PORT, PY_DIR / "forge_server.py"), flush=True)
    event("daemon_start", port=BOUND_PORT, daemonPid=os.getpid(), pyDir=str(PY_DIR),
          childScript=str(PY_DIR / "forge_server.py"), logFile=str(LOG_FILE),
          eventsDir=str(EVENTS_DIR), noProgressSec=NO_PROGRESS_SEC, windowSec=WINDOW_SEC,
          python=SW_PY, pythonVersion="%d.%d.%d" % sys.version_info[:3])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        event("daemon_stop", reason="keyboard_interrupt", port=BOUND_PORT)
    finally:
        CHILD._kill_quiet("shutdown")
    return 0


def _query(raw_path):
    """把 URL 里的 ?a=1&b=2 拆成 dict（桥不引第三方库，手拆够用）。"""
    out = {}
    if "?" in raw_path:
        for kv in raw_path.split("?", 1)[1].split("&"):
            if "=" in kv:
                k, v = kv.split("=", 1)
                out[k] = v
    return out


if __name__ == "__main__":
    sys.exit(main())
