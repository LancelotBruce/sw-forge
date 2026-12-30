# -*- coding: utf-8 -*-
"""forge_mcp —— 把 sw-forge 的全部 op 包成 MCP 工具，给豆包电脑版
「技能 / 连接器 → 新增自订连接器」直接吃。

为什么有这个文件（2026-12-13）
    传统插件桥依赖外部进程，豆包每开一个会话都得先找到
    脚本、静默把宿主拉起来。豆包电脑版支持本地自定义连接器（MCP），
    于是把同一张 op 表直接暴露成 MCP 工具：连接器进程由客户端托管，
    不需要端口、不需要开机自启、不需要额外运行框架。

两种传输（同一份派发，行为一致）
    stdio（首选）  python forge_mcp.py
    HTTP           python forge_mcp.py --http 47910 [--token XXX]
                   POST http://127.0.0.1:47910/mcp

铁律
    1. stdio 模式的 stdout **只许出现 JSON-RPC**，一行一个；日志一律 stderr
       并落 $SW_FORGE_WORK/logs/forge_mcp.log。stdout 混一行字，整条连接就废。
    2. 派发只有一个实现：forge_server.run_op。守卫、录制、归属簿都在那里，
       这个文件只做"工具名 → op 名"的翻译。
    3. 绝不自己启动 SolidWorks（除非 args.launch=true 由调用方明确要求）。
    4. 单实例护栏：同时只许一个进程碰 SolidWorks 的全局选择集，第二个实例
       照常应答 tools/list，但工具调用直接报"已有实例在用"。
"""

import argparse
import ctypes
import inspect
import itertools
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import paths  # noqa: E402

# SW_EXE 优先级：环境变量 > 配置文件 sw_exe > 留空交给 sw_com 自动探测。
_sw_exe_override = paths.sw_exe()
if _sw_exe_override:
    os.environ.setdefault("SW_EXE", _sw_exe_override)

PACKAGES = ("feature", "surface", "mesh", "param", "drawing", "sheetmetal", "analysis")


def _ensure_op_path():
    """没给 SW_FORGE_OP_PATH 时自己找功能包的 py/，两种目录布局都认。

    仓库布局  <repo>/packages/{core,feature,...}/py
    装机布局  node_modules/sw-forge{,-feature,...}/py
    """
    if os.environ.get("SW_FORGE_OP_PATH"):
        return os.environ["SW_FORGE_OP_PATH"]
    found = []
    for name in PACKAGES:
        for cand in (HERE.parent.parent / name / "py",                     # 仓库布局
                     HERE.parent.parent / ("sw-forge-%s" % name) / "py",  # 装机布局
                     HERE.parent.parent):
            if (cand / ("ops_%s.py" % name)).exists() and str(cand) not in found:
                found.append(str(cand))
                break
        else:
            # ops_*.py 名字未必等于包名（feature 包里是 ops_feature/ops_mirror…）
            for cand in (HERE.parent.parent / name / "py",
                         HERE.parent.parent / ("sw-forge-%s" % name) / "py",
                         HERE.parent.parent):
                if cand.is_dir() and any(cand.glob("ops_*.py")) and str(cand) not in found:
                    found.append(str(cand))
                    break
    if found:
        os.environ["SW_FORGE_OP_PATH"] = os.pathsep.join(found)
    return os.environ.get("SW_FORGE_OP_PATH", "")


_ensure_op_path()

import forge_server as fs  # noqa: E402
import doc_guard  # noqa: E402
import support_levels  # noqa: E402

SERVER_NAME = "sw-forge"
SERVER_VERSION = fs.VERSION
PROTOCOL_DEFAULT = "2024-11-05"
PROTOCOL_SUPPORTED = ("2024-11-05", "2025-03-26", "2025-06-18")

# 日志：客户端可能把 stderr 吞掉，所以再落一份文件，排障只看这个就够。
# 默认 $SW_FORGE_WORK\logs\forge_mcp.log（SW_FORGE_MCP_LOG / 配置文件可覆盖）。
LOG_PATH = Path(paths.mcp_log())


def log(text):
    line = "%s %s" % (time.strftime("%m-%d %H:%M:%S"), text)
    if not os.environ.get("SW_FORGE_LOG_QUIET"):
        print(line, file=sys.stderr, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 8 * 1024 * 1024:
            LOG_PATH.replace(LOG_PATH.with_suffix(".1.log"))
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------ 单实例护栏 + Agent 探针

LOCK_PATH = Path(os.environ.get("SW_FORGE_MCP_LOCK")
                 or os.path.join(os.environ.get("TEMP") or "/tmp", "sw_forge_mcp.lock"))
SECONDARY = {"on": False, "pid": None}
_AGENT = {"id": "unknown", "label": "Unknown Agent"}
_STARTED_AT = time.time()
_PRESENCE_LOCK = threading.Lock()
_WATCH_STARTED = False
_PRESENCE_WARNED = False

if os.name == "nt":
    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]


def _pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _normalize_agent(raw):
    text = str(raw or "").strip().lower()
    if not text:
        return None
    if "codex" in text:
        return "codex", "Codex"
    if "doubao" in text or "豆包" in text:
        return "doubao", "豆包"
    if "cursor" in text:
        return "cursor", "Cursor"
    if "claude" in text:
        return "claude", "Claude"
    if "workbuddy" in text:
        return "workbuddy", "WorkBuddy"
    if text not in ("python", "pythonw", "python.exe", "pythonw.exe", "powershell.exe", "pwsh.exe"):
        return text, text
    return None


def _proc_image_name(pid):
    if os.name != "nt" or pid <= 0:
        return ""
    try:
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(1024)
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        pass
    return ""


def _parent_pid(pid):
    if os.name != "nt" or pid <= 0:
        return 0
    try:
        snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return 0
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = ctypes.windll.kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if int(entry.th32ProcessID) == int(pid):
                    return int(entry.th32ParentProcessID)
                ok = ctypes.windll.kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            ctypes.windll.kernel32.CloseHandle(snap)
    except Exception:  # noqa: BLE001
        pass
    return 0


def _detect_agent():
    raw = os.environ.get("SW_FORGE_AGENT", "").strip()
    if raw:
        found = _normalize_agent(raw)
        if found:
            return found
    if os.name == "nt":
        pid = os.getpid()
        seen = set()
        for _ in range(6):
            if pid in seen:
                break
            seen.add(pid)
            found = _normalize_agent(_proc_image_name(pid))
            if found:
                return found
            parent = _parent_pid(pid)
            if parent <= 0 or parent == pid:
                break
            pid = parent
    return "unknown", "Unknown Agent"


def _agent_dir():
    raw = os.environ.get("SW_FORGE_AGENT_DIR", "").strip()
    if raw:
        return Path(raw)
    try:
        return Path(paths.work_dir()) / "agents"
    except Exception:  # noqa: BLE001
        return Path(os.environ.get("TEMP") or ".") / "sw-forge-agents"


def _presence_path():
    return _agent_dir() / ("pid-%d.json" % os.getpid())


def _switch_request_path():
    return _agent_dir() / "switch-request.json"


def _configured_path(agent_id):
    return _agent_dir() / ("configured-%s.json" % agent_id)


def _write_configured():
    """记录该 Agent 曾成功占用过 SW Forge MCP，供 Dock 区分「未配置」与「已配置·未连接」。"""
    try:
        folder = _agent_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = _configured_path(_AGENT["id"])
        prev = {}
        if path.is_file():
            try:
                prev = json.loads(path.read_text(encoding="utf-8", errors="ignore")) or {}
            except Exception:  # noqa: BLE001
                prev = {}
        now = time.time()
        payload = {
            "version": 1,
            "agent": _AGENT["id"],
            "agentLabel": _AGENT["label"],
            "pid": os.getpid(),
            "firstConnectedAt": prev.get("firstConnectedAt") or now,
            "lastConnectedAt": now,
        }
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        pass


def _read_switch_hold():
    """Dock 断开当前占用后写入的冻结标记：置位期间 secondary 不自动抢锁。"""
    try:
        path = _switch_request_path()
        if not path.is_file():
            return False
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        if not isinstance(data, dict) or not data.get("hold"):
            return False
        held_at = float(data.get("heldAt") or data.get("requestedAt") or 0)
        if held_at and time.time() - held_at > 180:
            return False
        return True
    except Exception:  # noqa: BLE001
        return False


def _read_lock_pid():
    try:
        if not LOCK_PATH.exists():
            return 0
        raw = LOCK_PATH.read_text(encoding="utf-8", errors="ignore").strip()
        return int(raw.split()[0]) if raw else 0
    except Exception:  # noqa: BLE001
        return 0


def _write_presence():
    global _PRESENCE_WARNED
    with _PRESENCE_LOCK:
        try:
            folder = _agent_dir()
            folder.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "pid": os.getpid(),
                "parentPid": os.getppid(),
                "agent": _AGENT["id"],
                "agentLabel": _AGENT["label"],
                "role": "secondary" if SECONDARY["on"] else "primary",
                "primaryPid": SECONDARY["pid"] if SECONDARY["on"] else os.getpid(),
                "startedAt": _STARTED_AT,
                "updatedAt": time.time(),
            }
            path = _presence_path()
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            # Windows 上 os.replace 偶发被安全软件/索引器短暂占用（WinError 5/32），
            # 短暂退避重试即可，不必直接丢掉这一轮探针更新。
            last_exc = None
            for delay in (0.0, 0.05, 0.15):
                if delay:
                    time.sleep(delay)
                try:
                    os.replace(tmp, path)
                    last_exc = None
                    break
                except PermissionError as exc:
                    last_exc = exc
            if last_exc is not None:
                raise last_exc
        except Exception as exc:  # noqa: BLE001
            if not _PRESENCE_WARNED:
                _PRESENCE_WARNED = True
                log("写 Agent 探针文件失败：%s" % exc)


def _drop_presence():
    try:
        path = _presence_path()
        if path.exists():
            path.unlink()
    except Exception:  # noqa: BLE001
        pass


def _read_switch_request():
    try:
        path = _switch_request_path()
        if not path.is_file():
            return ""
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        if not isinstance(data, dict):
            return ""
        desired = str(data.get("desiredAgent") or "").strip().lower()
        requested_at = float(data.get("requestedAt") or 0)
        if desired and (not requested_at or time.time() - requested_at < 180):
            return desired
    except Exception:  # noqa: BLE001
        pass
    return ""


def _clear_switch_request_if_self():
    try:
        if _read_switch_request() == _AGENT["id"]:
            path = _switch_request_path()
            if path.exists():
                path.unlink()
    except Exception:  # noqa: BLE001
        pass


def _claim_lock_atomic():
    try:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, str(os.getpid()).encode("utf-8"))
        finally:
            os.close(fd)
        return True
    except FileExistsError:
        return False
    except Exception:  # noqa: BLE001
        return False


def take_lock():
    """已有活实例就把自己标成 SECONDARY（照常应答，等待 Dock 切换或主实例退出）。"""
    global _AGENT
    detected = _detect_agent()
    _AGENT = {"id": detected[0], "label": detected[1]}
    try:
        desired = _read_switch_request()
        if _read_switch_hold() or (desired and desired != _AGENT["id"]):
            # Dock 断开后等待选择、或正在把占用交给别的 Agent：新进程也不得抢锁。
            SECONDARY["on"] = True
            SECONDARY["pid"] = _read_lock_pid() or 0
            log("切换进行中（%s），本进程按 secondary 待命：agent=%s"
                % ("hold" if _read_switch_hold() else "desired=%s" % desired, _AGENT["id"]))
            _write_presence()
            return
        for _ in range(3):
            if _claim_lock_atomic():
                SECONDARY["on"] = False
                SECONDARY["pid"] = None
                log("取得 primary 锁：agent=%s pid=%d" % (_AGENT["id"], os.getpid()))
                _write_configured()
                _write_presence()
                return
            pid = _read_lock_pid()
            if not pid:
                time.sleep(0.05)
                pid = _read_lock_pid()
            if pid and pid != os.getpid() and _pid_alive(pid):
                SECONDARY["on"] = True
                SECONDARY["pid"] = pid
                log("另一个实例正在用：pid=%d（本进程只应答 tools/list，不碰 SolidWorks；agent=%s）"
                    % (pid, _AGENT["id"]))
                _write_presence()
                return
            try:
                if LOCK_PATH.exists():
                    LOCK_PATH.unlink()
            except Exception:  # noqa: BLE001
                time.sleep(0.08)
        SECONDARY["on"] = True
        SECONDARY["pid"] = 0
        log("取锁失败，按 secondary 待命（agent=%s）" % _AGENT["id"])
        _write_presence()
    except Exception as exc:  # noqa: BLE001
        log("取锁失败（%s），按单实例继续" % exc)


def drop_lock():
    if SECONDARY["on"]:
        return
    try:
        if LOCK_PATH.exists():
            raw = LOCK_PATH.read_text(encoding="utf-8", errors="ignore").strip()
            if raw and int(raw.split()[0]) == os.getpid():
                LOCK_PATH.unlink()
    except Exception:  # noqa: BLE001
        pass


def _watch_primary():
    """secondary 定时探针：primary 退出且轮到本 Agent 时自动接管 primary 锁。"""
    last_hb = 0.0
    while True:
        time.sleep(0.5)
        try:
            if SECONDARY["on"]:
                pid = _read_lock_pid()
                if not pid or not _pid_alive(pid):
                    if _read_switch_hold():
                        # Dock 已断开占用、正在等待用户选择目标：其他 secondary 冻结不抢锁。
                        pass
                    else:
                        desired = _read_switch_request()
                        if desired and desired != _AGENT["id"]:
                            pass
                        else:
                            if LOCK_PATH.exists():
                                stale = _read_lock_pid()
                                if not stale or not _pid_alive(stale):
                                    try:
                                        LOCK_PATH.unlink()
                                    except Exception:  # noqa: BLE001
                                        pass
                            if _claim_lock_atomic():
                                SECONDARY["on"] = False
                                SECONDARY["pid"] = None
                                log("原 primary 已释放，本进程接管为 primary：pid=%d agent=%s"
                                    % (os.getpid(), _AGENT["id"]))
                                _write_configured()
                                _clear_switch_request_if_self()
                                _write_presence()
                elif pid != SECONDARY["pid"]:
                    SECONDARY["pid"] = pid
                    _write_presence()
            now = time.monotonic()
            if now - last_hb >= 2.0:
                last_hb = now
                _write_presence()
        except Exception:  # noqa: BLE001
            pass


def start_primary_watch():
    global _WATCH_STARTED
    if _WATCH_STARTED:
        return
    _WATCH_STARTED = True
    thread = threading.Thread(target=_watch_primary, name="sw-forge-primary-watch", daemon=True)
    thread.start()


# ------------------------------------------------------------ 工具表
# M1（2026-12-21）：默认 tools/list 只暴露 3 个发现网关入口（search / describe / call），
# 覆盖下面 8 个旧入口 + 全部 ops，压缩工具清单长度；SW_FORGE_MCP_DISCOVERY=full
# 可回退旧 8 工具直出。旧 8 工具的名字仍然可以直接 tools/call（以及经 sw_call_tool 调），
# 未知名字会得到结构化 UNKNOWN_TOOL + 候选建议。

_OBJ = {"type": "object", "additionalProperties": True}

LEGACY_TOOLS = [
    {
        "name": "sw_status",
        "description": "开工第一调：SolidWorks 是否在跑、连接的是哪个 pid、当前打开哪些文档、"
                       "文档预算还剩多少。返回 bridge/python/SW 版本与文档面板。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": True},
    },
    {
        "name": "sw_doc",
        "description": "文档与文件：action=list/new/open/close/save/export/inspect。"
                       "new 只会新建空白零件，不会自己建模；save 走 Extension.SaveAs（本机 SaveAs3 恒失败）；"
                       "close 对未保存件默认不关（is_dirty 唯一护栏）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["list", "new", "open", "close", "save", "export", "inspect"]},
                "doc": {"type": "string", "description": "目标文档标题或全路径；省略=当前活动文档"},
                "path": {"type": "string", "description": "open/save/export 的文件路径（绝对路径，mm 与文件路径都用本机路径）"},
                "force": {"type": "boolean", "description": "单次豁免文档预算（new/open）"},
                "args": dict(_OBJ, description="其它透传给 op 的参数"),
            },
            "required": ["action"],
        },
    },
    {
        "name": "sw_build",
        "description": "建模主入口：按顺序跑 steps。每步 op 只认 sketch / plane / extrude / cut / "
                       "revolve / loft / sweep。尺寸一律 mm。atomic=true 时某步失败会回滚本次已建特征。"
                       "两步提交：先 plan=true 只预检拿 plan_digest（不改模型/不保存），再原样带 plan_digest 提交。"
                       "坐标用 [x, y, z] mm 数组；圆用 {\"type\":\"circle\",\"center\":[..],\"radius\":3}。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {"type": "array", "items": _OBJ,
                          "description": "步骤数组，例：[{\"op\":\"sketch\",\"on\":\"front\",\"entities\":[...]},"
                                         "{\"op\":\"extrude\",\"sketch\":\"草图1\",\"depth\":10}]"},
                "doc": {"type": "string"},
                "atomic": {"type": "boolean", "default": True},
                "plan": {"type": "boolean", "default": False,
                         "description": "true=只预检不改模型，返回 plan_digest"},
                "plan_digest": {"type": "string",
                                "description": "预检拿到的摘要；带它提交时必须与预检参数/目标完全一致"},
                "launch": {"type": "boolean", "default": False,
                           "description": "true 才允许自动启动 SolidWorks"},
            },
            "required": ["steps"],
        },
    },
    {
        "name": "sw_feat",
        "description": "特征：fillet/chamfer/shell/mirror/pattern/helix/hole/hole_wizard/draft/edit/"
                       "project_curve/pick/split_line/sweep_cut/axis/suppress/unsuppress。"
                       "edit=统一编辑已有特征（按类型分派）：圆角 radius、倒角 width、拉伸/切除 depth、"
                       "抽壳 thickness（mm，也接受 *_mm 别名）、旋转 angle/angle_deg（度，范围 (0,360]）、"
                       "拔模 angle/angle_deg（度，范围 (0,90)，仅改拔模角，方向/中性面需重建）、"
                       "圆顶 height/height_mm（mm，仅改圆顶高度，反向/椭圆/目标面需重建）、"
                       "钣金基体法兰 SMBaseFlange thickness/thickness_mm（mm，走 IBaseFlangeFeatureData，仅 scope=current）、"
                       "旋转曲面 RevolvRefSurf angle/angle_deg（度，(0,360]，走 ISurfRevolveFeatureData，仅 scope=current）、"
                       "螺旋线 height/height_mm（mm）、pitch/pitch_mm（mm）、"
                       "revolutions/revolution/rev/turns（圈，>0；涡状线无高度，只改 pitch/revolutions；"
                       "仅 scope=current，单改派生量按规则切换定义方式，走 HelixFeatureData+ModifyDefinition）、"
                       "异型孔向导 HoleWzd size（规格字符串如 M6/M8/3/8，走 ChangeStandard，未显式指定的标准派生尺寸按新规格默认值重算）、"
                       "diameter/diameter_mm（主孔/底孔 mm）、depth/depth_mm（盲孔深 mm）、"
                       "thread_depth/thread_depth_mm（螺纹深 mm）、counterbore_diameter/counterbore_depth（柱沉孔 mm）、"
                       "countersink_diameter（mm）/countersink_angle/countersink_angle_deg（度，(0,180)）；"
                       "HoleWzd 走 IWizardHoleFeatureData2+ModifyDefinition，仅 scope=current，通孔不支持 depth，"
                       "非螺纹不支持 thread_depth，非对应沉孔不支持沉头字段；"
                       "线性阵列 count/instances（整数>=2）与 spacing_mm/spacing（mm）、"
                       "圆周阵列 count/instances（整数>=2）与 total_angle_deg/angle_deg/angle（度，(0,360]）；"
                       "阵列方向/轴/翻转/等分/几何图案需重建；"
                       "scope=current/all/配置名，dry_run 可预演；"
                       "写后回读+重建校验，失败自动恢复旧值；未接入类型会明确报错。"
                       "suppress/unsuppress=压缩/解除压缩特征或草图（args.names 一个或多个、"
                       "scope=current/all/配置名、dry_run 可先看；成功以回读状态为准，失败自动回滚）。"
                       "hole_wizard=Toolbox 真异形孔向导（HoleWizard5，带自校验/回落；"
                       "普通几何孔用 hole，完整孔型参数见 sw_op 的 hole_wizard 说明）。"
                       "sweep_cut=扫掠切除，照「切除-扫描」面板：profile（草图名）或 "
                       "profile_type=circular + circular_diameter_mm，path 给草图或「螺旋线/涡状线N」，"
                       "另可 thin/thickness_mm、merge_smooth、start_matching/end_matching、guides、twist。"
                       "axis=建基准轴（默认用 top+right 两张面，出「基准轴1」，配合 plane 角度模式用）。"
                       "注意本机 InsertMirrorFeature2 恒返回 None（镜像是死路，用草图镜像或重扫一次）；"
                       "端面圆角半径必须小于管半径。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string",
                       "enum": ["fillet", "chamfer", "shell", "mirror", "pattern", "helix", "hole",
                                "hole_wizard", "draft", "edit", "project_curve", "pick", "split_line",
                                "sweep_cut", "axis", "flex", "suppress", "unsuppress"]},
                "doc": {"type": "string"},
                "args": dict(_OBJ, description="该特征的参数，见 sw_op 同名的 op 说明"),
            },
            "required": ["op"],
        },
    },
    {
        "name": "sw_param",
        "description": "参数与尺寸：action=dimension（标基准尺寸并拿到真名）/list/set/equation/config/check。"
                       "草图是坐标直画的就没有驱动尺寸，先用 dimension 标出来再 set。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["dimension", "list", "set", "equation", "config", "check"]},
                "doc": {"type": "string"},
                "args": _OBJ,
            },
            "required": ["action"],
        },
    },
    {
        "name": "sw_view",
        "description": "出图/剖切：action=view（默认）把当前模型渲成图（视角/尺寸/输出路径透传）；"
                       "action=capture 单视角抓拍，args 支持 view/path/width/height/out_width/out_height/"
                       "zoom_features（特写取景，一个或多个特征名；放大护手等局部细节）、"
                       "bg（dark/mid/light/#RRGGBB 检查背景）、inspection（临时低 emission 检查银材质，拍完还原）；"
                       "view/capture 都支持可选 section 参数（true / \"auto\" / 基准面名 / 对象，字段同 section op）："
                       "section:\"auto\" 按包围盒最短轴过中点自动剖切，适合先看内腔/壁厚；"
                       "自动开剖面→拍照→关闭剖面→恢复调用前视角/平移/缩放，回包 section.applied/cleaned/viewRestored；"
                       "也支持可选 tint 参数（true / \"faces\" / \"bodies\" / {targets:[...]}，字段同 diag_tint）："
                       "拍前临时特征着色、拍完自动恢复调用前正式外观/诊断状态，回包 tint.applied/restored；"
                       "带 tint 的图只作内部对照（diagnosticColor=true），不得当干净成品图交付；"
                       "做内部对照时把 section 与 tint 一起用，别只看默认外观猜。"
                       "诊断着色门禁：诊断来源覆盖（sidecar active 或命中 diag_tint 调色板）默认拒拍（DIAG_TINT_ACTIVE/DIAG_COLOR_RESIDUE），"
                       "非诊断调色板正式外观（如 Hole Wizard 白色孔壁、模型正式配色）自动告警放行（colorGate=bypass_formal）；"
                       "内部校验图传 allow_diag_color:true、临时色可 auto_clear_diag:true 先清再拍、调色板同色但确属正式配色传 allow_color_override:true；"
                       "action=section 单独给模型加一个剖面视图（任意基准面或任意实体的平面 + 偏移 + "
                       "绕面内双轴旋转），看完要自己 section {remove:true}；只想出一张带剖面的图，"
                       "直接用 view/capture 的 section 参数，工具会自动开、拍、关并恢复视角。"
                       "剖面是显示状态不是特征，体积/面数不会变，只有图能当证据。"
                       "视角名只是候选——本机实测 *Top 可能上下颠倒、*Isometric 可能与 bbox 不自洽，"
                       "拿到图后用 bbox 主轴核对朝向，别把标签当结论。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["view", "capture", "section"],
                           "description": "view=四视图看板（默认）；capture=单视角抓拍（可带 zoom_features 特写）；section=单独设剖面（on/face_point_mm/offset_mm/rot_x_deg/rot_y_deg/reverse/cap，需自己 remove）；view/capture 可在 args 里加 section（true/\"auto\"/基准面名/对象）和 tint（true/\"faces\"/\"bodies\"/对象）自动开-拍-关-恢复视角并恢复临时特征着色"},
                "doc": {"type": "string"},
                "args": _OBJ,
            },
        },
    },
    {
        "name": "sw_measure",
        "description": "量：action=props（体积/面积/质心）/inspect（实体数+bbox+特征树+异型孔巡检+几何自检）/census（文档面板）。"
                       "验证顺序照这个来：实体数、体积、bbox 先过，再谈画面。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["props", "inspect", "census"]},
                "doc": {"type": "string"},
                "args": _OBJ,
            },
            "required": ["action"],
        },
    },
    {
        "name": "sw_op",
        "description": "兜底通道：直接调任意一个 op（全部 op 都在）。用于上面 8 个覆盖不到的场景，"
                       "如 drawing / dwg_* / mesh_* / surface / bom / journal / interference / os_* 等。"
                       "先确认 op 名与参数，拼错会返回 UNKNOWN_OP 并列出可用 op。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "description": "op 名，如 caveat: feat_fillet / dwg_sheet / mesh_info"},
                "args": _OBJ,
            },
            "required": ["op"],
        },
    },
]

# 默认对外暴露的发现网关（3 个入口）。旧 8 工具保留在 LEGACY_TOOLS 供 full 模式与直呼。
TOOLS = [
    {
        "name": "sw_search_tools",
        "description": "工具发现：用中英文关键词搜索可用的 MCP 工具与全部 op（含离线工具）。"
                       "返回 name / kind(tool|op) / package / risk(read|write) / support_level / description 与调用方式；"
                       "可按 pack（所属包）和 risk（any/read/write）过滤，先过滤再截断；deprecated 默认隐藏（精确按名查可找到）。"
                       "搜到后用 sw_describe_tool 看参数，再用 sw_call_tool 调用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词，如 圆角 / fillet / 导出 STL / 交付审计"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 8,
                          "description": "返回条数上限，默认 8，最多 30"},
                "kind": {"type": "string", "enum": ["all", "tool", "op"], "default": "all",
                         "description": "限定搜旧 MCP 工具、op 或全部"},
                "pack": {"type": "string", "default": "any",
                         "description": "所属包过滤：any（默认）或 core/feature/surface/mesh/param/drawing/sheetmetal/analysis"},
                "risk": {"type": "string", "enum": ["any", "read", "write"], "default": "any",
                         "description": "读写风险过滤：any（默认）/ read 只读 / write 写入"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "sw_describe_tool",
        "description": "查看一个工具或 op 的用途、参数 schema 与调用示例（支持旧 MCP 工具名与 op 名）。"
                       "未知名字返回 UNKNOWN_TOOL 与候选建议。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "工具名或 op 名，如 sw_feat / feat_fillet / file_index"},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "sw_call_tool",
        "description": "统一调用入口：name 可以是旧 MCP 工具（sw_status/sw_doc/sw_build/sw_feat/sw_param/sw_view/sw_measure/sw_op）"
                       "或任意 op 名（如 feat_fillet / file_index / delivery_audit），arguments 传对应参数。"
                       "旧工具名也可直接 tools/call 直呼；未知名字返回 UNKNOWN_TOOL + 候选。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "要调用的工具名或 op 名"},
                "arguments": {"type": "object", "additionalProperties": True,
                              "description": "目标工具/op 的参数对象；省略为空对象"},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
]

_DOC_ACTION = {"list": "census", "new": "new", "open": "open", "close": "close",
               "save": "save", "export": "export", "inspect": "inspect"}
_FEAT_OP = {k: "feat_" + k for k in
            ("fillet", "chamfer", "shell", "mirror", "pattern", "helix", "hole",
             "draft", "edit", "project_curve", "pick", "split_line", "sweep_cut", "flex",
             "suppress", "unsuppress")}
# axis / hole_wizard 不是 feat_ 前缀（op 名照旧）
_FEAT_OP["axis"] = "axis"
_FEAT_OP["hole_wizard"] = "hole_wizard"
_PARAM_ACTION = {"dimension": "dimension", "list": "param_list", "set": "param_set",
                 "equation": "param_equation", "config": "param_config", "check": "param_check"}
_MEASURE_ACTION = {"props": "get_props", "inspect": "inspect", "census": "census"}


class ToolError(Exception):
    pass


def _merge(base, extra):
    out = dict(base or {})
    out.update(extra or {})
    return out


def _map_tool(name, args):
    """工具调用 → (op 名, op 参数)。翻译逻辑只在这里。"""
    args = args or {}
    extra = args.get("args") or {}
    common = {}
    for key in ("doc", "launch"):
        if key in args:
            common[key] = args[key]

    if name == "sw_status":
        return "status", _merge(common, extra)
    if name == "sw_doc":
        action = str(args.get("action") or "").strip().lower()
        op = _DOC_ACTION.get(action)
        if not op:
            raise ToolError("action 只认 %s" % "/".join(_DOC_ACTION))
        payload = _merge(common, extra)
        if args.get("path"):
            payload["path"] = args["path"]
        if "force" in args:
            payload["force"] = bool(args["force"])
        return op, payload
    if name == "sw_build":
        payload = _merge(common, extra)
        steps = args.get("steps")
        if not steps:
            raise ToolError("steps 不能为空（每步 op 只认 sketch/plane/extrude/cut/revolve/loft/sweep）")
        payload["steps"] = steps
        if "atomic" in args:
            payload["atomic"] = bool(args["atomic"])
        for key in ("plan", "plan_digest"):
            if key in args:
                payload[key] = args[key]
        return "build", payload
    if name == "sw_feat":
        key = str(args.get("op") or "").strip().lower()
        op = _FEAT_OP.get(key)
        if not op:
            raise ToolError("op 只认 %s" % "/".join(_FEAT_OP))
        return op, _merge(common, extra)
    if name == "sw_param":
        action = str(args.get("action") or "").strip().lower()
        op = _PARAM_ACTION.get(action)
        if not op:
            raise ToolError("action 只认 %s" % "/".join(_PARAM_ACTION))
        return op, _merge(common, extra)
    if name == "sw_view":
        action = str(args.get("action") or "view").strip().lower()
        if action == "section":
            return "section", _merge(common, extra)
        if action == "capture":
            return "capture", _merge(common, extra)
        return "view", _merge(common, extra)
    if name == "sw_measure":
        action = str(args.get("action") or "").strip().lower()
        op = _MEASURE_ACTION.get(action)
        if not op:
            raise ToolError("action 只认 %s" % "/".join(_MEASURE_ACTION))
        return op, _merge(common, extra)
    if name == "sw_op":
        op = str(args.get("op") or "").strip()
        if not op:
            raise ToolError("sw_op 必须给 op 名（不知道就先用 sw_status 看可用列表）")
        return op, _merge(common, extra)
    raise ToolError("没有这个工具：%s" % name)


OPS = {}
TEXT_LIMIT = 60000
# HTTP 模式是多线程的（ThreadingHTTPServer），但 SolidWorks 的"当前选中面/边"
# 是全局状态，两个请求同时跑必然互相踩。所有 op 调用一律串行。
CALL_LOCK = threading.Lock()

GATEWAY_NAMES = tuple(tool["name"] for tool in TOOLS)
_LEGACY_NAMES = {tool["name"]: tool for tool in LEGACY_TOOLS}
# 提示用：这些 op 不连 SolidWorks（搜到/查到时可放心离线调）。
_OFFLINE_OPS = {
    "file_index", "file_rename", "file_folder", "delivery_audit", "library_part", "lookup_api",
    "journal", "journal_mark", "measure", "ref_trace", "ref_overlay", "bug_report",
}

# S6：旧 MCP 工具的所属包与保守风险档（工具内混合读写时按 write 计，避免 risk=read 漏写）。
_PACKAGES = ("core", "feature", "surface", "mesh", "param", "drawing", "sheetmetal", "analysis")
_TOOL_PACKAGE = {
    "sw_status": "core", "sw_doc": "core", "sw_build": "core", "sw_feat": "feature",
    "sw_param": "param", "sw_view": "core", "sw_measure": "core", "sw_op": "core",
}
_TOOL_RISK = {
    "sw_status": "read", "sw_doc": "write", "sw_build": "write", "sw_feat": "write",
    "sw_param": "write", "sw_view": "write", "sw_measure": "read", "sw_op": "write",
}


def _package_from_path(path):
    """把已加载 ops 函数的源文件路径归回包名（仓库布局与装机布局都认）。"""
    if not path:
        return "core"
    try:
        p = Path(path).resolve()
    except Exception:  # noqa: BLE001
        return "core"
    parts = list(p.parts)
    for i in range(len(parts) - 2):
        if parts[i].lower() == "packages" and parts[i + 1].lower() in _PACKAGES:
            return parts[i + 1].lower()
    for name in (p.parent.parent.name, p.parent.name):
        low = str(name).lower()
        if low in _PACKAGES:
            return low
        if low == "sw-forge":
            return "core"
        if low.startswith("sw-forge-"):
            cand = low[len("sw-forge-"):]
            if cand in _PACKAGES:
                return cand
    return "core"


def _op_package(name):
    fn = OPS.get(name)
    path = None
    if fn is not None:
        try:
            path = inspect.getsourcefile(fn)
        except Exception:  # noqa: BLE001
            path = None
    return _package_from_path(path)


# 2026-12-28 日志审计后的休眠/实验性标记：这些包在真实建模件里调用为 0。
# 只在发现/描述结果里做软标注，不阻断调用；明确需要网格/钣金/DFM/参数方程时再启用。
_DORMANT_PACKAGES = {
    "mesh": "2026-12-28 日志审计：真实建模调用 0 次，整包休眠/实验性，非必要不优先调用",
    "sheetmetal": "2026-12-28 日志审计：真实建模调用 0 次，休眠，等钣金任务再启用",
    "analysis": "2026-12-28 日志审计：真实建模调用 0 次，休眠，等 DFM/参考核验任务再启用",
}
_DORMANT_OPS = {
    "param_check": "param 包除 param_list 外真实建模调用为 0，当前休眠/实验性",
    "param_config": "param 包除 param_list 外真实建模调用为 0，当前休眠/实验性",
    "param_equation": "param 包除 param_list 外真实建模调用为 0，当前休眠/实验性",
    "param_set": "param 包除 param_list 外真实建模调用为 0，当前休眠/实验性",
}


def _dormant_note(pkg, name):
    if pkg in _DORMANT_PACKAGES:
        return _DORMANT_PACKAGES[pkg]
    return _DORMANT_OPS.get(name)


def _entry_meta(name, kind):
    if kind == "tool":
        pkg = _TOOL_PACKAGE.get(name, "core")
        risk = _TOOL_RISK.get(name, "write")
    else:
        pkg = _op_package(name)
        risk = doc_guard.risk(name)
    meta = {
        "package": pkg,
        "risk": risk,
        "support_level": support_levels.level(name) or "stable",
    }
    dormant = _dormant_note(pkg, name)
    if dormant:
        meta["dormant"] = True
        meta["dormantNote"] = dormant
    return meta


def _support_fields(name):
    detail = support_levels.details(name) or {"level": "stable"}
    return {
        "support_level": detail.get("level", "stable"),
        "support": detail,
    }


def _discovery_mode():
    raw = str(os.environ.get("SW_FORGE_MCP_DISCOVERY", "")).strip().lower()
    if raw in ("full", "legacy", "8"):
        return "full"
    return "search"


def _effective_tools():
    return LEGACY_TOOLS if _discovery_mode() == "full" else TOOLS


def _json_content(body, is_error=False):
    try:
        text = json.dumps(body, ensure_ascii=False, indent=1, default=str)
    except Exception:  # noqa: BLE001
        text = str(body)
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT] + "\n…（已截断，完整结果看 $SW_FORGE_WORK/logs/forge_mcp.log）"
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def _op_description(name, limit=360):
    fn = OPS.get(name)
    doc = inspect.getdoc(fn) if fn is not None else ""
    text = " ".join((doc or "").split())
    if not text:
        return "op %s" % name
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _catalog():
    rows = []
    for tool in LEGACY_TOOLS:
        meta = _entry_meta(tool["name"], "tool")
        row = {
            "name": tool["name"],
            "kind": "tool",
            "description": tool.get("description", ""),
            "inputSchema": tool.get("inputSchema"),
            "offline": False,
            "package": meta["package"],
            "risk": meta["risk"],
            "support_level": meta["support_level"],
        }
        if meta.get("dormant"):
            row["dormant"] = True
            row["dormantNote"] = meta.get("dormantNote", "")
        rows.append(row)
    for name in sorted(OPS):
        meta = _entry_meta(name, "op")
        row = {
            "name": name,
            "kind": "op",
            "description": _op_description(name),
            "offline": name in _OFFLINE_OPS,
            "package": meta["package"],
            "risk": meta["risk"],
            "support_level": meta["support_level"],
        }
        if meta.get("dormant"):
            row["dormant"] = True
            row["dormantNote"] = meta.get("dormantNote", "")
        rows.append(row)
    return rows


def _search_catalog(query, limit=8, kind="all", pack="any", risk="any"):
    q_low = str(query or "").strip().lower()
    tokens = [tok for tok in q_low.split() if tok]
    if not tokens:
        return [], 0
    kind = str(kind or "all").strip().lower()
    if kind not in ("all", "tool", "op"):
        kind = "all"
    pack = str(pack or "any").strip().lower()
    if pack in ("", "all", "*"):
        pack = "any"
    risk = str(risk or "any").strip().lower()
    if risk not in ("any", "read", "write"):
        risk = "any"
    scored = []
    for entry in _catalog():
        if kind != "all" and entry["kind"] != kind:
            continue
        # S6：先按包/风险过滤，再打分截断；deprecated 默认隐藏，只有精确按名才放行。
        if pack != "any" and entry.get("package") != pack:
            continue
        if risk != "any" and entry.get("risk") != risk:
            continue
        name_l = str(entry["name"]).lower()
        if entry.get("support_level") == "deprecated" and q_low != name_l:
            continue
        desc_l = str(entry.get("description") or "").lower()
        hay = name_l + " " + desc_l
        if q_low == name_l:
            score = 1000
        elif q_low in name_l:
            score = 500
        elif all(tok in hay for tok in tokens):
            score = 200
        elif len(tokens) > 1 and any(tok in name_l for tok in tokens):
            score = 120
        elif q_low in desc_l:
            score = 80
        elif any(tok in hay for tok in tokens):
            score = 30
        else:
            continue
        score += sum(25 for tok in tokens if tok in name_l)
        score += sum(5 for tok in tokens if tok in desc_l)
        scored.append((score, entry))
    scored.sort(key=lambda item: (-item[0], 0 if item[1]["kind"] == "tool" else 1,
                                  item[1]["name"]))
    total = len(scored)
    results = []
    for score, entry in scored[:limit]:
        row = {
            "name": entry["name"],
            "kind": entry["kind"],
            "description": entry.get("description", ""),
            "score": score,
            "package": entry.get("package"),
            "risk": entry.get("risk"),
            "support_level": entry.get("support_level", "stable"),
        }
        if entry.get("offline"):
            row["offline"] = True
        if entry.get("dormant"):
            row["dormant"] = True
            row["dormantNote"] = entry.get("dormantNote", "")
        row["callHint"] = (
            "sw_call_tool(name=%r, arguments={...})" % entry["name"]
        )
        results.append(row)
    return results, total


def _suggestions(text, limit=5):
    results, _total = _search_catalog(text, limit=limit, kind="all")
    if results:
        return [{"name": r["name"], "kind": r["kind"],
                 "description": r["description"][:120]} for r in results]
    return [{"name": t["name"], "kind": "tool",
             "description": t.get("description", "")[:120]} for t in LEGACY_TOOLS[:limit]]


def _gateway_search(args):
    args = args or {}
    query = str(args.get("query") or "").strip()
    if not query:
        return _json_content({"ok": False, "code": "BAD_REQUEST",
                              "message": "query 不能为空（可搜中英文关键词，如 圆角 / fillet / 导出 STL）"}, True)
    try:
        limit = int(args.get("limit") or 8)
    except (TypeError, ValueError):
        limit = 8
    limit = max(1, min(30, limit))
    kind = str(args.get("kind") or "all").strip().lower()
    if kind not in ("all", "tool", "op"):
        return _json_content({"ok": False, "code": "BAD_REQUEST",
                              "message": "kind 只认 all / tool / op"}, True)
    pack = str(args.get("pack") or "any").strip().lower()
    if pack in ("", "all", "*"):
        pack = "any"
    if pack != "any" and pack not in _PACKAGES:
        return _json_content({"ok": False, "code": "BAD_REQUEST",
                              "message": "pack 只认 any / %s" % " / ".join(_PACKAGES)}, True)
    risk = str(args.get("risk") or "any").strip().lower()
    if risk not in ("any", "read", "write"):
        return _json_content({"ok": False, "code": "BAD_REQUEST",
                              "message": "risk 只认 any / read / write"}, True)
    results, total = _search_catalog(query, limit=limit, kind=kind, pack=pack, risk=risk)
    log("discovery search %r kind=%s pack=%s risk=%s -> %d/%d" % (
        query, kind, pack, risk, len(results), total))
    return _json_content({
        "ok": True,
        "query": query,
        "kind": kind,
        "pack": pack,
        "risk": risk,
        "total": total,
        "shown": len(results),
        "results": results,
        "next": "用 sw_describe_tool(name) 看参数，再用 sw_call_tool(name, arguments) 调用。",
    })


def _gateway_describe(args):
    name = str((args or {}).get("name") or "").strip()
    if not name:
        return _json_content({"ok": False, "code": "BAD_REQUEST",
                              "message": "name 不能为空（工具名或 op 名）"}, True)
    for tool in TOOLS:
        if tool["name"] == name:
            return _json_content({
                "ok": True, "name": name, "kind": "gateway",
                "pack": "core", "package": "core", "risk": "read",
                "support_level": "stable", "support": {"level": "stable"},
                "description": tool.get("description", ""),
                "inputSchema": tool.get("inputSchema"),
                "input_limit": "默认 search 模式 3 入口；SW_FORGE_MCP_DISCOVERY=full 可回退 8 工具直出。",
            })
    if name in _LEGACY_NAMES:
        tool = _LEGACY_NAMES[name]
        meta = _entry_meta(name, "tool")
        body = {
            "ok": True, "name": name, "kind": "tool",
            "pack": meta["package"], "package": meta["package"], "risk": meta["risk"],
            "description": tool.get("description", ""),
            "inputSchema": tool.get("inputSchema"),
            "callExample": {"tool": "sw_call_tool",
                            "arguments": {"name": name, "arguments": {}}},
        }
        if meta.get("dormant"):
            body["dormant"] = True
            body["dormantNote"] = meta.get("dormantNote", "")
        body.update(_support_fields(name))
        return _json_content(body)
    if name in OPS:
        meta = _entry_meta(name, "op")
        body = {
            "ok": True, "name": name, "kind": "op",
            "pack": meta["package"], "package": meta["package"], "risk": meta["risk"],
            "description": _op_description(name, limit=1600),
            "offline": name in _OFFLINE_OPS,
            "inputSchema": {
                "type": "object",
                "additionalProperties": True,
                "properties": {},
                "description": "op 参数对象；具体键见 op 说明，或直呼时按报错提示补参数。",
            },
            "callExample": {"tool": "sw_call_tool",
                            "arguments": {"name": name, "arguments": {}}},
        }
        if meta.get("dormant"):
            body["dormant"] = True
            body["dormantNote"] = meta.get("dormantNote", "")
        body.update(_support_fields(name))
        return _json_content(body)
    return _json_content({
        "ok": False,
        "code": "UNKNOWN_TOOL",
        "name": name,
        "message": "没有这个工具或 op：%s" % name,
        "suggestions": _suggestions(name, 5),
    }, True)


def _gateway_call(args):
    args = args or {}
    name = str(args.get("name") or "").strip()
    if not name:
        return _json_content({"ok": False, "code": "BAD_REQUEST",
                              "message": "name 不能为空（要调用的工具名或 op 名）"}, True)
    payload = args.get("arguments")
    if payload is None:
        payload = args.get("args")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return _json_content({"ok": False, "code": "BAD_REQUEST",
                              "message": "arguments 必须是对象（JSON object）"}, True)
    if name in GATEWAY_NAMES:
        return _json_content({"ok": False, "code": "BAD_REQUEST",
                              "message": "网关入口不能通过 sw_call_tool 递归调用，请直接调用 %s" % name}, True)
    if name in _LEGACY_NAMES:
        try:
            op, op_payload = _map_tool(name, payload)
        except ToolError as exc:
            return _json_content({"ok": False, "code": "BAD_REQUEST",
                                  "tool": name, "message": str(exc)}, True)
        return _run_op_payload(name, op, op_payload)
    if name in OPS:
        return _run_op_payload(name, name, payload)
    return _json_content({
        "ok": False,
        "code": "UNKNOWN_TOOL",
        "name": name,
        "message": "没有这个工具或 op：%s（先用 sw_search_tools 搜一下）" % name,
        "suggestions": _suggestions(name, 5),
    }, True)


def _run_op_payload(display_name, op, payload):
    started = time.perf_counter()
    with CALL_LOCK:
        reply = fs.run_op(OPS, op, payload)
    elapsed = int((time.perf_counter() - started) * 1000)
    ok = bool(reply.get("ok"))
    if ok:
        body = reply.get("data")
        # S2/S6：forge_server.run_op 已在 data(dict) 里合并 support warning；这里再兜底一次，
        # 保证直呼旧工具/网关调用路径都能看到 warning，且不改 ok/data 主结构。
        if isinstance(body, dict):
            support_levels.merge_warning(body, op)
            extra = str(reply.get("warning") or "").strip()
            if extra:
                body["warning"] = support_levels._append_text(body.get("warning"), extra)
    else:
        body = {"ok": False, "code": reply.get("code"),
                "message": reply.get("message"), "op": op}
        # M6/R5：把结构化门禁/重试字段一并透传，调用方不用猜。
        # T34：`recovery`（恢复建议）同样透传，MCP 侧不用二次推导。
        for key in ("retryable", "retry_hint", "blocked", "reason", "recovery"):
            if key in reply:
                body[key] = reply[key]
    try:
        text = json.dumps(body, ensure_ascii=False, indent=1, default=str)
    except Exception:  # noqa: BLE001
        text = str(body)
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT] + "\n…（已截断，完整结果看 $SW_FORGE_WORK/logs/forge_mcp.log）"
    log("tools/call %s -> op=%s ok=%s %dms" % (display_name, op, ok, elapsed))
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


_TOOL_CALL_SEQ = itertools.count(1)
_TOOL_CALL_SEQ_LOCK = threading.Lock()


def _next_tool_call_id():
    with _TOOL_CALL_SEQ_LOCK:
        return next(_TOOL_CALL_SEQ)


def _token(value, limit=80):
    """日志字段只留单行不带空格的一小段，方便 monitor 用正则稳定解析。"""
    text = "".join(str(value or "").split())
    if not text:
        return "-"
    return text[:limit]


def _summarize_call_args(args, limit=500):
    try:
        text = json.dumps(args if isinstance(args, (dict, list)) else {},
                          ensure_ascii=False, default=str, separators=(",", ":"))
    except Exception:  # noqa: BLE001
        text = str(args)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    return text or "{}"


def _call_target(name, args):
    if name == "sw_call_tool" and isinstance(args, dict):
        return str(args.get("name") or "").strip() or "-"
    return str(name or "").strip() or "-"


def _result_code(result):
    """从 MCP 工具回包里取业务 code（取不到就留空），只用于日志摘要。"""
    try:
        content = result.get("content") if isinstance(result, dict) else None
        if not content:
            return ""
        first = content[0] if isinstance(content, list) and content else None
        text = first.get("text") if isinstance(first, dict) else ""
        data = json.loads(text) if isinstance(text, str) and text.lstrip().startswith("{") else None
        if isinstance(data, dict):
            return str(data.get("code") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def call_tool(name, args):
    """所有 MCP 工具调用的唯一入口：进函数先记 START，结束/异常必记 END。

    之前只在 fs.run_op 返回后才写日志，遇到调用被取消、卡住、进程退出或
    桥没回包时整条调用完全消失；现在 START 先落盘，失败也能定位到具体工具。
    """
    call_id = _next_tool_call_id()
    tool = _token(name or "?")
    target = _token(_call_target(name, args))
    args_text = _summarize_call_args(args)
    started = time.perf_counter()
    log("tool_call START id=%d tool=%s target=%s args=%s" % (call_id, tool, target, args_text))
    try:
        result = _call_tool_inner(name, args)
    except Exception as exc:  # noqa: BLE001
        elapsed = int((time.perf_counter() - started) * 1000)
        log("tool_call END id=%d tool=%s target=%s ok=false code=EXCEPTION elapsed_ms=%d error=%s: %s"
            % (call_id, tool, target, elapsed, type(exc).__name__, str(exc)[:240]))
        raise
    elapsed = int((time.perf_counter() - started) * 1000)
    ok = not bool(result.get("isError")) if isinstance(result, dict) else True
    code = _token(_result_code(result) or ("OK" if ok else "ERROR"), 60)
    log("tool_call END id=%d tool=%s target=%s ok=%s code=%s elapsed_ms=%d"
        % (call_id, tool, target, "true" if ok else "false", code, elapsed))
    return result


def _instance_busy_body():
    """INSTANCE_BUSY 回包：带持锁 PID、锁文件路径与可直接照做的清理提示。"""
    pid = int(SECONDARY["pid"] or 0)
    lock = str(LOCK_PATH)
    alive = bool(pid and pid != os.getpid() and _pid_alive(pid))
    if alive:
        state = "已有另一个连接器实例（pid=%d）在占用 SolidWorks" % pid
        hint = "可在 Forge Dock → Agent 切换 中切换占用者，或重启当前连接器。"
    elif pid == 0:
        state = "连接器正在等待 Agent 切换，暂不占用 SolidWorks"
        hint = ("在 Forge Dock → Agent 切换 里选定占用者后会自动接管；"
                "若一直不恢复，删除锁文件后重启连接器。")
    else:
        state = "锁文件记录的进程（pid=%d）已不存在，属遗留锁" % pid
        hint = "删除锁文件后重启连接器即可（不要保留第二个常驻进程）。"
    return {
        "ok": False, "code": "INSTANCE_BUSY",
        "message": "%s。%s锁文件：%s" % (state, hint, lock),
        "holderPid": pid, "holderAlive": alive, "selfPid": os.getpid(), "lockPath": lock,
    }


def _call_tool_inner(name, args):
    if SECONDARY["on"]:
        return {"content": [{"type": "text", "text": json.dumps(
            _instance_busy_body(), ensure_ascii=False, indent=1)}],
            "isError": True}
    if name == "sw_search_tools":
        return _gateway_search(args)
    if name == "sw_describe_tool":
        return _gateway_describe(args)
    if name == "sw_call_tool":
        return _gateway_call(args)
    if name in _LEGACY_NAMES:
        try:
            op, payload = _map_tool(name, args)
        except ToolError as exc:
            return _json_content({"ok": False, "code": "BAD_REQUEST",
                                  "tool": name, "message": str(exc)}, True)
        return _run_op_payload(name, op, payload)
    if name in OPS:
        return _run_op_payload(name, name, args or {})
    return _json_content({
        "ok": False,
        "code": "UNKNOWN_TOOL",
        "name": name,
        "message": "没有这个工具或 op：%s（先用 sw_search_tools 搜一下）" % name,
        "suggestions": _suggestions(name, 5),
    }, True)


# ------------------------------------------------------------ JSON-RPC

def handle(req):
    """一条 JSON-RPC 请求 → 一条响应（通知返回 None）。"""
    method = str(req.get("method") or "")
    req_id = req.get("id")
    params = req.get("params") or {}

    if req_id is None and method.startswith("notifications/"):
        if method == "notifications/initialized":
            log("客户端完成初始化握手")
        return None

    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        version = asked if asked in PROTOCOL_SUPPORTED else PROTOCOL_DEFAULT
        return {"jsonrpc": "2.0", "id": req_id, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _effective_tools()}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        return {"jsonrpc": "2.0", "id": req_id, "result": call_tool(name, args)}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
    if method in ("shutdown", "exit"):
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    return {"jsonrpc": "2.0", "id": req_id,
            "error": {"code": -32601, "message": "未实现的方法：%s" % method}}


def serve_stdio():
    proto = sys.stdout.buffer            # 认下来，之后 sys.stdout 只剩 stderr
    sys.stdout = sys.stderr
    log("stdio 模式启动 pid=%d python=%s op=%d 个 路径=%r"
        % (os.getpid(), sys.version.split()[0], len(OPS), os.environ.get("SW_FORGE_OP_PATH", "")))
    stdin = sys.stdin.buffer
    while True:
        raw = stdin.readline()
        if not raw:
            break
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:  # noqa: BLE001
            log("收到的不是 JSON：%s" % exc)
            continue
        try:
            resp = handle(req)
        except Exception as exc:  # noqa: BLE001
            log("处理异常：%s\n%s" % (exc, traceback.format_exc()))
            resp = {"jsonrpc": "2.0", "id": req.get("id"),
                    "error": {"code": -32603, "message": "%s: %s" % (type(exc).__name__, exc)}}
        if resp is None:
            continue
        proto.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
        proto.flush()
    log("stdin 关闭，退出")


def serve_http(port, token):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _reply(self, code, obj):
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.path.rstrip("/") not in ("/mcp", ""):
                return self._reply(404, {"error": "只有 /mcp"})
            if token:
                got = self.headers.get("Authorization", "") or self.headers.get("x-token", "")
                if got.replace("Bearer ", "").strip() != token:
                    return self._reply(401, {"error": "token 不对"})
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            try:
                req = json.loads(body.decode("utf-8", errors="replace") or "{}")
            except Exception as exc:  # noqa: BLE001
                return self._reply(400, {"error": "不是 JSON：%s" % exc})
            resp = handle(req)
            if resp is None:
                return self._reply(202, {"ok": True})
            return self._reply(200, resp)

        def do_GET(self):
            return self._reply(405, {"error": "用 POST /mcp"})

        def log_message(self, fmt, *a):
            log("http " + (fmt % a))

    srv = ThreadingHTTPServer(("127.0.0.1", int(port)), Handler)
    log("HTTP 模式监听 127.0.0.1:%d/mcp（token=%s）op=%d 个"
        % (int(port), "有" if token else "无", len(OPS)))
    try:
        srv.serve_forever()
    finally:
        srv.server_close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="sw-forge 的 MCP 半边")
    ap.add_argument("--http", type=int, default=0, help="HTTP 模式端口（0=stdio）")
    ap.add_argument("--token", default=os.environ.get("SW_FORGE_MCP_TOKEN", ""),
                    help="HTTP 模式的 Bearer token（stdio 不需要）")
    ap.add_argument("--list-tools", action="store_true", help="打印工具表后退出")
    opts = ap.parse_args(argv)

    global OPS
    OPS, sources = fs.load_ops()
    log("加载 %d 个 op：%s" % (len(OPS), "; ".join(Path(f).name for f, _ in sources)))

    if opts.list_tools:
        log("discovery 模式：%s（%d 个入口）" % (_discovery_mode(), len(_effective_tools())))
        for tool in _effective_tools():
            print(tool["name"], "-", tool["description"][:60])
        return 0

    take_lock()
    start_primary_watch()
    try:
        # 录制：MCP 进程也走同一套流水账，启动即开 run + session 头行
        # （此前只靠 record_op 懒开文件，MCP 侧的 run 缺 session 第一行）。
        # 放在抢到单实例锁之后：--list-tools 或被拒的重复进程不该开一个空 run。
        try:
            import recorder
            path = recorder.start_session(fs.VERSION, len(OPS),
                                          ";".join(str(Path(f).parent) for f, _ in sources))
            log("录制：%s" % path if path else "录制：已关闭（SW_FORGE_LOG=0）")
        except Exception as exc:  # noqa: BLE001
            log("录制：开 run 失败（%s）" % exc)
        if opts.http:
            serve_http(opts.http, opts.token)
        else:
            serve_stdio()
    finally:
        drop_lock()
        _drop_presence()
    return 0


if __name__ == "__main__":
    sys.exit(main())
