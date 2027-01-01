# -*- coding: utf-8 -*-
"""
录制 —— 把桥上的每一件事按发生顺序落成 JSONL，一个 run 一个文件。

为什么要有它：
  · 复盘只能靠回放。出了问题（体积不对、内存爆、文档堆成山）时，光看最后一个
    错误码没用；要知道"从新建第一个零件到保存退出，中间每一步怎么来的"。
  · 用户要的是**不用主动开录**。所以录制不挂在某个工具上，而是钉在 op 派发
    点上：只要桥在干活，就一定在记。env `SW_FORGE_LOG=0` 才关。
  · 粒度到特征：`build` 是一个 op，但它的 steps 里藏着草图/拉伸/切除，模型
    真正"做了几步"是按 step 算的。所以 build 会被展开成一条 op + N 条 step，
    step 上带 SW 回读到的特征名（草图1 / 拉伸1 …）。

字段口径（一行一个 JSON）：
  t     本地时间，精确到毫秒（人看）
  run   run 标识（文件名里那串）
  seq   本 run 内自增，跨文件不复用
  kind  session / op / step / mark
  op    op 名；step 行里是父 op
  args  裁剪过的入参（大数组只留形状，不留坐标）
  ok    true/false；只有 op 行有意义
  ms    耗时
  code  失败码（DOC_BUDGET_BLANK / SW_BUSY …）
  doc   {title, path, dirty, solids}（成功 op 的操作后快照）
  targetDocKey  目标文档归属键（优先 args.doc 归一为 name:<文件名小写>；失败行也保留）
  targetDocRef  原始 args.doc（截断 260 字符）
  targetDoc     失败且无 args.doc 时尽力回读的活动文档快照（兜底归属）
  mem   SolidWorks 进程内存 MB（只在里程碑 op 上读，别把每个 op 都拖慢）
  res   回读摘要（体积/包围盒/新特征/落盘路径…）
  note  mark 行的说明

文件落哪：`$SW_FORGE_LOG_DIR`，默认 `$SW_FORGE_WORK\\logs`（未设数据根时 %LOCALAPPDATA%\\sw-forge\\logs）。
写盘策略：append + flush，每行一次；任何异常都吞掉——录制不该影响正事。
"""

import json
import os
import re
import sys
import threading
import time

import paths

# 录制写入锁：MCP 的 HTTP 模式是 ThreadingHTTPServer，并发请求可能同时走到 record_op；
# 同一进程里的 seq 递增、换分片、写行必须串行（一行一个 JSON 才不会被插花）。
_LOCK = threading.RLock()

# 一个 run 的状态。桥重启 = 新 run；一个 run 就是一个 forge_server 进程的这辈子。
# base 是 run 的稳定标识（换文件后续记也用它），path 是当前正在写的文件。
RUN = {"id": "", "base": "", "part": 0, "path": "", "seq": 0, "dir": "", "started": "",
       "session": False, "lastError": ""}

# 只把「录制自己写出来的文件」当 run：同目录里还有 o1-live 采样、旧的 .oldlogs 备份等
# 别的 jsonl，之前 runs() 把所有 *.jsonl 都算进去，journal 可能把采样文件当最近 run。
# 组 1 = run 标识（分片共用），组 2 = 分片序号（主文件没有）。
_RUN_FILE_RE = re.compile(r"^run-(\d{8}-\d{6}-\d+)(?:-b(\d+))?\.jsonl$")

# 读内存是跨进程查询，每个 op 都做会把 1 ms 的 op 拖成 20 ms。只在这些 op 上读。
_MILESTONE = {"new", "open", "save", "close", "build", "inspect", "export", "view", "verify_delivery"}

# 单文件上限，超了就换新文件（一个 run 太长时至少不会写到几百 MB）
_MAX_BYTES = 6 * 1024 * 1024


def _log_keep_days() -> int:
    try:
        return max(1, int(os.environ.get("SW_FORGE_LOG_KEEP_DAYS", "30") or 30))
    except (TypeError, ValueError):
        return 30


def _log_max_bytes() -> int:
    try:
        mb = float(os.environ.get("SW_FORGE_LOG_MAX_MB", "100") or 100)
    except (TypeError, ValueError):
        mb = 100.0
    return max(1, int(mb * 1024 * 1024))


def _prune_runs(folder: str, current_path: str = "") -> dict:
    """Q8 日志清理：只清自己写的 run-*.jsonl，不动 bridge-events/stderr/mcp 日志。

    策略：超过 SW_FORGE_LOG_KEEP_DAYS（默认 30 天）的删；剩下的总量超过
    SW_FORGE_LOG_MAX_MB（默认 100 MB）时从最旧的开始删到上限内；当前 run 永不删。
    任何异常吞掉，清理失败不影响录制。
    """
    out = {"removed": 0, "freedBytes": 0, "keptBytes": 0}
    try:
        cutoff = time.time() - _log_keep_days() * 86400
        max_bytes = _log_max_bytes()
        cur = os.path.abspath(current_path) if current_path else ""
        files = []
        for name in os.listdir(folder):
            if not _RUN_FILE_RE.match(name):
                continue
            path = os.path.join(folder, name)
            if cur and os.path.abspath(path) == cur:
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            files.append((st.st_mtime, st.st_size, path))
        files.sort(key=lambda item: item[0])
        kept = []
        for mtime, size, path in files:
            if mtime < cutoff:
                try:
                    os.remove(path)
                    out["removed"] += 1
                    out["freedBytes"] += size
                except OSError:
                    kept.append((mtime, size, path))
            else:
                kept.append((mtime, size, path))
        total = sum(size for _mtime, size, _path in kept)
        while total > max_bytes and kept:
            _mtime, size, path = kept.pop(0)
            try:
                os.remove(path)
                out["removed"] += 1
                out["freedBytes"] += size
                total -= size
            except OSError:
                pass
        out["keptBytes"] = total
    except Exception:  # noqa: BLE001
        pass
    return out

_OFF_VALUES = {"0", "off", "false", "no", "none"}


def _stderr(text):
    try:
        print(text, file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001
        pass


def enabled() -> bool:
    return str(os.environ.get("SW_FORGE_LOG", "")).strip().lower() not in _OFF_VALUES


def log_dir() -> str:
    return paths.logs_dir()


def _open_run():
    """开一个新的 run 文件。名字带时间戳和 pid：同一秒重启两次也不会撞。"""
    folder = log_dir()
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        _stderr("录制：建不了目录 %s（%s），本轮不记" % (folder, exc))
        RUN["dir"] = ""
        return False
    stamp = time.strftime("%Y%m%d-%H%M%S")
    run_id = "%s-%d" % (stamp, os.getpid())
    path = os.path.join(folder, "run-%s.jsonl" % run_id)
    RUN.update({"id": run_id, "base": run_id, "part": 0, "path": path, "seq": 0,
                "dir": folder, "started": _now(), "session": False, "lastError": ""})
    _prune_runs(folder, path)
    return True


def ensure_run() -> bool:
    if not enabled():
        return False
    if not RUN["path"]:
        return _open_run()
    try:
        size = os.path.getsize(RUN["path"])
    except OSError:
        # 记录说开过、盘上没有（第一次写之前就是这样）：把它建出来就是了，
        # 别误判成"超限换文件"——那会给一个刚出生的 run 加上 -b 后缀。
        try:
            os.makedirs(RUN["dir"] or log_dir(), exist_ok=True)
        except OSError as exc:
            _stderr("录制：建不了目录（%s）" % exc)
            return False
        return True
    if size <= _MAX_BYTES:
        return True
    # 超限了，换分片接着记：run 标识（base）不变，只换文件 part-1/2/…，
    # read()/runs() 会把同一 base 的分片按序拼起来。旧实现用时间秒数起名，
    # 同一秒连换两次会撞名，且后续 id 会跟着文件名漂走。
    folder = RUN["dir"] or log_dir()
    base = RUN.get("base") or RUN["id"]
    RUN["part"] = int(RUN.get("part") or 0) + 1
    RUN["path"] = os.path.join(folder, "run-%s-b%d.jsonl" % (base, RUN["part"]))
    return True


def _now() -> str:
    now = time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + (".%03d" % int((now % 1) * 1000))


def _write(obj: dict) -> bool:
    """追加一行。成功返回 True；任何失败吞掉并记 lastError，由调用方决定怎么回。

    加可重入锁：同一进程内可能有多线程（MCP HTTP 模式）同时记 op。
    """
    with _LOCK:
        if not ensure_run():
            RUN["lastError"] = "录制文件打不开（%s）" % (RUN["dir"] or log_dir())
            return False
        next_seq = RUN["seq"] + 1
        obj.setdefault("run", RUN["id"])
        obj.setdefault("seq", next_seq)
        obj.setdefault("t", _now())
        try:
            with open(RUN["path"], "a", encoding="utf-8") as handle:
                handle.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
                handle.flush()
            RUN["seq"] = next_seq
            RUN["lastError"] = ""
            return True
        except Exception as exc:  # noqa: BLE001
            RUN["lastError"] = str(exc)
            _stderr("录制：写 %s 失败（%s）" % (RUN["path"], exc))
            return False


# ------------------------------------------------------------ 入参裁剪
_SCALARS = (bool, int, float, str)
# 这些键里常是坐标数组，记下来会撑爆文件，也没人回放时看坐标
_HEAVY = {"entities", "points", "contour", "loops", "positions", "matrix"}
# 这些键是路径/文件名，截短了就没法复现
_PATHY = {"path", "saveAs", "savedPath", "saved", "outDir", "doc", "template", "run"}


def _clip(value, depth=0, key=""):
    if isinstance(value, _SCALARS) or value is None:
        if isinstance(value, str):
            # 路径是回放时最要紧的线索，宽松一点；其余长文本截 120。
            limit = 300 if key in _PATHY else 120
            if len(value) > limit:
                return value[:limit - 3] + "..."
        return value
    if depth >= 3:
        return "…"
    if isinstance(value, (list, tuple)):
        if len(value) <= 6 and all(isinstance(v, _SCALARS) for v in value):
            return list(value)
        return {"n": len(value), "kinds": sorted({
            str(v.get("type") or v.get("op") or type(v).__name__)
            for v in value if isinstance(v, dict)
        }) or None}
    if isinstance(value, dict):
        out = {}
        for child_key, val in value.items():
            if child_key in _HEAVY and isinstance(val, (list, tuple)):
                out[child_key] = {"n": len(val)}
                continue
            out[child_key] = _clip(val, depth + 1, child_key)
        return out
    return str(value)


def _brief_step(step: dict) -> dict:
    """一步建模的关键信息：哪张草图、多深、什么形状。"""
    if not isinstance(step, dict):
        return {"raw": str(step)[:80]}
    op = str(step.get("op", "")).strip().lower()
    if op == "sketch":
        ents = step.get("entities") or []
        cons = step.get("constraints") or []
        dims = step.get("dimensions") or []
        return {
            "op": "sketch",
            "on": str(step.get("on", "")),
            "n": len(ents),
            "shapes": sorted({str(e.get("type", "")) for e in ents if isinstance(e, dict)}),
            "n_constraints": len(cons) if isinstance(cons, list) else 0,
            "n_dimensions": len(dims) if isinstance(dims, list) else 0,
        }
    return {
        "op": op,
        "sketch": str(step.get("sketch", "") or ""),
        "depth": step.get("depth"),
        "end": step.get("end"),
        "reverse": bool(step.get("reverse", False)),
        "draft": step.get("draft", step.get("draft_deg")),
    }


# ------------------------------------------------------------ 现场信息
def _doc_facts():
    """当前活动文档的三件事：叫啥、存没存、几个实体。取不到就空着。"""
    try:
        import sw_com
        sw = sw_com.connect()
        doc = sw_com.active_doc(sw)
        if doc is None:
            return {}
        return {
            "title": sw_com.doc_title(doc),
            "path": sw_com.doc_path(doc),
            "dirty": bool(sw_com.is_dirty(doc)),
            "solids": _solids(doc),
        }
    except Exception:  # noqa: BLE001
        return {}


def _solids(doc):
    for call in (lambda: doc.GetBodies2(0, False),
                 lambda: doc.Extension.GetBodies2(0, False)):
        try:
            result = call()
            return 0 if result is None else len(list(result))
        except Exception:  # noqa: BLE001
            continue
    return None


def _open_docs():
    """还剩几个文档开着。关完那一刻 ActiveDoc 可能还指着刚关掉的那个，
    所以 close 只记这个数，不记标题（标题会张冠李戴）。"""
    try:
        import sw_com
        return len(list(sw_com.open_documents(sw_com.connect())))
    except Exception:  # noqa: BLE001
        return None


def _mem_mb():
    try:
        import sw_com
        value = sw_com.sw_memory_mb()
        return int(value) if value else None
    except Exception:  # noqa: BLE001
        return None


def _brief_result(op, reply):
    """回读摘要：把"这一步到底做成了什么"留下证据。"""
    if not isinstance(reply, dict):
        return None
    data = reply.get("data") if isinstance(reply.get("data"), dict) else {}
    out = {}
    if data.get("plan"):
        # 计划预检不是执行：只留 digest，不记体积/特征。
        out["plan"] = True
        if data.get("plan_digest"):
            out["planDigest"] = str(data["plan_digest"])[:16]
        return out
    if op == "build":
        vol = data.get("volumeMm3", data.get("volume_mm3"))
        if vol is not None:
            out["volume"] = round(float(vol), 1)
        box = (data.get("bbox") or {})
        size = box.get("size_mm") or box.get("size")
        if size:
            out["bbox"] = [round(float(v), 2) for v in size]
        feats = data.get("newFeatures") or []
        if feats:
            out["features"] = list(feats)[:8]
        if data.get("rolled_back"):
            out["rolledBack"] = data.get("rolled_back")
    elif op == "new":
        out["title"] = data.get("doc") or data.get("title")
    elif op in ("open", "save", "export"):
        out["path"] = data.get("path")
        if data.get("bytes"):
            out["bytes"] = data.get("bytes")
        receipt = data.get("receipt") if isinstance(data.get("receipt"), dict) else None
        if receipt:
            keep_receipt = {}
            for key in ("local_copy", "size", "mtime", "sha256",
                        "sha256_skipped", "sha256_error"):
                if key in receipt:
                    keep_receipt[key] = receipt[key]
            if keep_receipt:
                out["receipt"] = keep_receipt
    elif op == "verify_delivery":
        for key in ("path", "sha256", "size", "mtime", "reopened", "verdict",
                    "receiptFile", "receiptFileError", "code", "rel_tol", "bbox_tol_mm",
                    "reopenSkipped", "reopenReuse", "drawingVerify"):
            if data.get(key) is not None:
                out[key] = data[key]
        checks = data.get("checks")
        if isinstance(checks, list):
            out["checks"] = [
                {k: row.get(k) for k in ("id", "ok", "status", "detail")
                 if isinstance(row, dict) and row.get(k) is not None}
                for row in checks[:24] if isinstance(row, dict)
            ]
    elif op == "close":
        rows = data.get("closed")
        if isinstance(rows, list) and rows:
            titles = [str(r.get("title") or "") for r in rows if isinstance(r, dict)]
            out["closed"] = [t for t in titles if t] or len(rows)
            saved = [r.get("savedPath") for r in rows if isinstance(r, dict) and r.get("savedPath")]
            if saved:
                out["saved"] = saved[0] if len(saved) == 1 else saved
        if data.get("note"):
            out["note"] = data["note"]
    elif op == "dimension":
        # 标注是"能真打出尺寸"的唯一证据，必须进结构化回包：
        # created 有值 = AutoDimension2 真生成了尺寸；mark.ok/rv 是 API 自己的裁决。
        created = data.get("created") or []
        if created:
            out["created"] = [str(v) for v in created][:6]
        measured = data.get("measured") if isinstance(data.get("measured"), dict) else {}
        keep = {}
        for key in ("a_len_mm", "b_len_mm", "x_gap_mm", "y_gap_mm"):
            if measured.get(key) is not None:
                keep[key] = round(float(measured[key]), 3)
        if keep:
            out["measured"] = keep
        if data.get("expect_mm") is not None:
            out["expect"] = round(float(data["expect_mm"]), 3)
        if data.get("pass") is not None:
            out["pass"] = bool(data["pass"])
        if data.get("matched"):
            out["matched"] = data["matched"]
        mark = data.get("mark") if isinstance(data.get("mark"), dict) else {}
        if mark:
            out["mark"] = {"ok": bool(mark.get("ok")), "rv": mark.get("rv")}
        if data.get("sketch"):
            out["sketch"] = str(data["sketch"])
    elif op == "sketch_face":
        if data.get("sketch") or data.get("feature"):
            out["sketch"] = str(data.get("sketch") or data.get("feature"))
        if data.get("plane") or data.get("on"):
            out["on"] = str(data.get("plane") or data.get("on"))
    elif op == "diag_tint":
        for key in ("path", "active", "applied", "verifiedCount", "mode", "scope"):
            if data.get(key) is not None:
                out[key] = data[key]
    elif op == "diag_clear":
        for key in ("path", "clean", "cleared", "facesWithOverrideBefore",
                    "bodiesWithOverrideBefore", "remainingOverrideCount",
                    "stateCleared", "active"):
            if data.get(key) is not None:
                out[key] = data[key]
    elif op in ("inspect", "view", "capture"):
        vol = data.get("volumeMm3", data.get("volume_mm3"))
        if vol is not None:
            out["volume"] = round(float(vol), 1)
        if data.get("path"):
            out["path"] = data.get("path")
        # 诊断着色门禁留痕（建模规范条 13）：区分干净成图 / 内部带色校验图 / 正式配色。
        if data.get("colorGate") is not None:
            out["colorGate"] = data.get("colorGate")
        if data.get("diagnosticColor") is not None:
            out["diagnosticColor"] = bool(data.get("diagnosticColor"))
        if data.get("formalColors") is not None:
            out["formalColors"] = bool(data.get("formalColors"))
        # 拓扑自检状态（2026-12-16）：跳过 / 命中缓存 / 实算，回看耗时分布时一眼可辨。
        diag = data.get("geometry_diag")
        if isinstance(diag, dict):
            if diag.get("skipped"):
                out["diag"] = "skipped"
            elif diag.get("ok"):
                out["diag"] = "cached" if diag.get("cached") else "ran"
            if diag.get("face_count") is not None:
                out["faces"] = diag.get("face_count")
    return out or None


# ------------------------------------------------------------ 对外
def record_session(version: str, op_count: int, ops_dir: str):
    """run 的头一行：谁、什么时候、加载了多少 op。"""
    _write({
        "kind": "session",
        "python": sys.version.split()[0],
        "version": version,
        "ops": op_count,
        "opsDir": ops_dir,
        "pid": os.getpid(),
        "cwd": os.getcwd(),
    })
    RUN["session"] = True


def start_session(version: str, op_count: int, ops_dir: str):
    """进程启动时调一次：开 run 并写 session 头行。失败返回 None（调用方只记日志）。"""
    if not enabled():
        return None
    if not ensure_run():
        return None
    if not RUN.get("session"):
        record_session(version, op_count, ops_dir)
    return RUN["path"]


def _doc_key_from_ref(ref):
    """文档引用归一成审计归属键（文件名小写；裸文件名与全路径同键）。"""
    text = str(ref or "").strip()
    if not text:
        return ""
    if os.path.isabs(text) or os.path.sep in text or "/" in text:
        try:
            return "name:" + os.path.basename(os.path.normpath(os.path.expandvars(os.path.expanduser(text)))).lower()
        except Exception:  # noqa: BLE001
            pass
    name = text.replace("\\", "/").rstrip("/").split("/")[-1].strip()
    return ("name:" + name.lower()) if name else ""


def _doc_key_from_facts(facts):
    if not isinstance(facts, dict):
        return ""
    path = str(facts.get("path") or "").strip()
    if path:
        key = _doc_key_from_ref(path)
        if key:
            return key
    title = str(facts.get("title") or "").strip()
    return ("title:" + title.lower()) if title else ""


def record_op(op: str, args: dict, reply: dict, started_perf: float):
    """一次 op 派发结束就记一条；build 额外展开成 N 条 step。

    时间由 started_perf 算，跟 op 自己的耗时口径一致（不含排队）。

    例外：读流水账的两个 op 不记自己。journal 记一条会让自己越读越长，
    README 就会变成"我读了 40 次"；journal_mark 的正文已经由 record_mark
    写成 mark 行，再记一条 op 行等于同一件事占两行。
    """
    if op in ("journal", "journal_mark", "doc_tree"):
        return
    try:
        ms = int((time.perf_counter() - started_perf) * 1000)
    except Exception:  # noqa: BLE001
        ms = None

    ok = bool(reply.get("ok"))
    data = reply.get("data") if isinstance(reply.get("data"), dict) else {}
    doc_ref = str((args or {}).get("doc") or "").strip() if isinstance(args, dict) else ""
    is_plan = bool(data.get("plan"))
    plan_rejected = (not ok) and isinstance(args, dict) and (
        "plan" in args or "plan_digest" in args)
    entry = {
        "kind": "op",
        "op": op,
        "args": _clip(args or {}),
        "ok": ok,
        "ms": ms,
        "code": reply.get("code") or "",
        "res": _brief_result(op, reply),
    }
    if ok:
        if op in ("health_check", "recover", "selftest"):
            # G3/D7：自检/健康恢复 op 自己报告诊断快照；这里不 connect，避免
            # 收尾 _doc_facts 触发 M4 自动恢复，破坏 health_check 的“只读不修”承诺。
            facts = {}
        else:
            facts = _doc_facts()
        if op == "close" and (entry["res"] or {}).get("closed"):
            facts = {"open": _open_docs()}
        entry["doc"] = facts
        if op in _MILESTONE:
            mem = _mem_mb()
            if mem:
                entry["mem"] = mem
    else:
        message = str(reply.get("message") or "")
        entry["msg"] = message[:200]
        facts = {}
    # 归属键（T32 误报隔离）：派发前目标优先（args.doc），失败记录也保留；
    # 没有显式目标时退回文档快照（失败时尽力取一次当前活动文档）。
    target_key = _doc_key_from_ref(doc_ref) if doc_ref else ""
    if not target_key and facts:
        target_key = _doc_key_from_facts(facts)
    if not target_key and not ok and op not in ("health_check", "recover", "selftest"):
        fallback = _doc_facts()
        if fallback:
            entry["targetDoc"] = fallback
            target_key = _doc_key_from_facts(fallback)
    if target_key:
        entry["targetDocKey"] = target_key
    if doc_ref:
        entry["targetDocRef"] = doc_ref[:260]
    _write(entry)

    # build 展开：一步一行，带上 SW 回读到的特征名；
    # 计划预检/计划闸门拒绝没有真的执行，不展开成 step 行。
    if op == "build" and not is_plan and not plan_rejected:
        steps = (args or {}).get("steps") or []
        created = []
        if isinstance(data.get("created"), list):
            created = data["created"]
        rolled_back = set()
        if isinstance(data.get("rolled_back"), list):
            rolled_back = {str(x) for x in data["rolled_back"] if x}
        failed_idx = None
        failed_step = data.get("failedStep")
        if isinstance(failed_step, dict):
            try:
                failed_idx = int(failed_step.get("index"))
            except (TypeError, ValueError):
                failed_idx = None
        completed_indexes = set()
        if isinstance(data.get("completedSteps"), list):
            for item in data["completedSteps"]:
                if isinstance(item, dict) and item.get("index") is not None:
                    try:
                        completed_indexes.add(int(item["index"]))
                    except (TypeError, ValueError):
                        pass
        for index, step in enumerate(steps, start=1):
            brief = _brief_step(step)
            name = ""
            for item in created:
                if isinstance(item, dict) and item.get("step") == index:
                    name = str(item.get("name") or item.get("feature") or "")
                    break
            line = {
                "kind": "step",
                "op": "build",
                "i": index,
                "step": brief,
                "feature": name,
                # 只看"这一步有没有真的落到特征树"：整体 ok 但被原子回滚时，
                # data.created 仍带着建过又被删掉的名字，必须按 rolled_back 扣掉。
                "ok": bool(name) and name not in rolled_back,
                # 崩溃/失败复盘：区分"这一步执行成功过但被回滚"与"根本没跑到"，
                # 以及明确标出 failedStep；不再让整批失败把所有 step 都写成 ok:false。
                "completed": bool(name) or index in completed_indexes,
                "rolledBack": bool(name) and name in rolled_back,
                "failed": failed_idx == index,
            }
            _write(line)


def record_mark(note: str, extra: dict | None = None):
    """人工标记。回放时能一眼看到"从这里开始做杯子"。"""
    entry = {"kind": "mark", "note": str(note)[:200]}
    facts = _doc_facts()
    if facts:
        entry["doc"] = facts
    if extra:
        entry["extra"] = _clip(extra)
    landed = _write(entry)
    out = {"ok": bool(landed), "run": RUN["id"], "seq": RUN["seq"], "path": RUN["path"]}
    if not landed:
        out["error"] = RUN.get("lastError") or "写入失败"
        out["notes"] = ["标记没写上：%s" % out["error"]]
    return out


def _read_lines(paths) -> list:
    """读一个或多个分片文件；坏行跳过（录制中途被杀可能留半行），读不了抛 IOException。"""
    if isinstance(paths, str):
        paths = [paths]
    records = []
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise IOException("读不了 %s（%s）" % (path, exc))
    return records


class IOException(Exception):
    """录制文件的读取错误，和 SW 的错误区分开。"""


def _scan_runs() -> list:
    """扫日志目录，只认录制自己的 run-*.jsonl；同一 run 的 -b 分片并成一项。"""
    folder = log_dir()
    if not os.path.isdir(folder):
        return []
    grouped = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for name in names:
        match = _RUN_FILE_RE.match(name)
        if not match:
            continue
        base = match.group(1)
        part = int(match.group(2) or 0)
        path = os.path.join(folder, name)
        try:
            stat = os.stat(path)
        except OSError:
            continue
        slot = grouped.setdefault(base, {"base": base, "parts": [], "bytes": 0,
                                         "mtimeRaw": 0.0})
        slot["parts"].append((part, path))
        slot["bytes"] += stat.st_size
        slot["mtimeRaw"] = max(slot["mtimeRaw"], stat.st_mtime)
    items = []
    for slot in grouped.values():
        slot["parts"].sort(key=lambda pair: pair[0])
        first = os.path.join(folder, "run-%s.jsonl" % slot["base"])
        slot["path"] = first if os.path.exists(first) else slot["parts"][0][1]
        slot.pop("parts", None)
        items.append(slot)
    items.sort(key=lambda item: item["mtimeRaw"], reverse=True)
    return items


def _parts_of(base: str) -> list:
    """一个 run 的全部分片路径（主文件 + -b1/-b2…，按序号排）。续记中途新开的分片也能读到。"""
    folder = log_dir()
    found = []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for name in names:
        match = _RUN_FILE_RE.match(name)
        if match and match.group(1) == base:
            found.append((int(match.group(2) or 0), os.path.join(folder, name)))
    found.sort(key=lambda pair: pair[0])
    return [path for _, path in found]


def runs(limit: int = 10) -> list:
    """列出最近的 run（按修改时间倒序）。只认 run-*.jsonl，别的 jsonl 不混进来。"""
    items = []
    for slot in _scan_runs():
        items.append({
            "run": slot["base"],
            "path": slot["path"],
            "bytes": slot["bytes"],
            "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(slot["mtimeRaw"])),
        })
        if len(items) >= max(1, int(limit or 10)):
            break
    return items


def pick_run(run: str = "") -> dict:
    """按 run 标识（支持子串）挑一个文件；空则取最近的那个。"""
    items = runs(50)
    if not items:
        raise IOException("还没有录制文件（%s 下面没有 run-*.jsonl）" % log_dir())
    token = str(run or "").strip()
    if not token:
        return items[0]
    for item in items:
        if token in item["run"] or token in item["path"]:
            return item
    raise IOException("没有这个 run：%s（最近的是 %s）" % (token, items[0]["run"]))


def read(run: str = "", tail: int = 0, since: int = 0, only: str = "") -> dict:
    """读一个 run：默认全给，tail 只给最后 N 条，since 只给 seq > N 的。

    同一个 run 的分片（超 6MB 后续记的 -b 文件）按序拼起来读；summary 始终基于整 run。
    """
    item = pick_run(run)
    paths = _parts_of(item["run"]) or [item["path"]]
    all_records = _read_lines(paths)
    records = all_records
    if since:
        records = [r for r in records if int(r.get("seq") or 0) > int(since)]
    if only:
        records = [r for r in records if str(r.get("op") or "") == only
                   or str(r.get("kind") or "") == only]
    if tail and tail > 0:
        records = records[-int(tail):]
    return {
        "ok": True,
        "run": item["run"],
        "path": item["path"],
        "parts": len(paths),
        "bytes": sum(os.path.getsize(p) for p in paths if os.path.exists(p)),
        "total": len(all_records),
        "matched": len(records),
        "records": records,
        "summary": summarize(all_records),
        "runs": [{"run": r["run"], "mtime": r["mtime"], "bytes": r["bytes"]}
                 for r in runs(5)],
    }


def summarize(records: list) -> dict:
    """把流水账收成"段落"：每段从一个 new/open 起，到 close 或本 run 结束。

    复盘最常问的就是"这一轮建了几个件、每个件做了几步、存哪了、关了没"。

    段头只认 new/open。桥刚起来读 status、或者 agent 先 inspect 一下现有文档，
    那些是"还没开始动手"，不该单独成一段（否则汇总里会冒出"体积 0 mm³、
    仍开着"的假件）。真要在用户已打开的件上直接建模（没走 open），
    由第一次 build/save/close 起段，段头会标成那个 op。
    """
    segments = []
    current = None
    # 没有 new/open 时，允许这些 op 起段（直接对着已开文档动工的路径）
    _START_WITHOUT_NEW = {"build", "save", "close", "export", "mesh_import", "view"}

    def _new_segment(start):
        return {
            "started": start.get("t"),
            "startOp": start.get("op"),
            "title": (start.get("doc") or {}).get("title", ""),
            "ops": 0,
            "steps": 0,
            "errors": [],
            "saved": None,
            "closed": None,
            "volume": None,
            "memFirst": start.get("mem"),
            "memLast": start.get("mem"),
            "seqFirst": start.get("seq"),
        }

    for record in records:
        kind = record.get("kind")
        op = record.get("op")
        if kind == "op" and op in ("new", "open"):
            if current:
                segments.append(current)
            current = _new_segment(record)
        if current is None:
            if kind in ("op", "step") and (kind == "step" or op in _START_WITHOUT_NEW):
                current = _new_segment(record)
            else:
                continue
        if kind == "op":
            current["ops"] += 1
            if not record.get("ok"):
                current["errors"].append("%s：%s" % (op, record.get("code") or "失败"))
            res = record.get("res") or {}
            if res.get("volume") is not None:
                current["volume"] = res["volume"]
            if res.get("path") and op == "save":
                current["saved"] = res["path"]
            if res.get("saved") and isinstance(res["saved"], str):
                current["saved"] = res["saved"]
            if op == "close" and record.get("ok"):
                # closed 是关成功的标题列表；空列表表示"没东西可关"，不算关闭。
                if res.get("closed"):
                    current["closed"] = res["closed"]
            if record.get("mem"):
                current["memLast"] = record["mem"]
            if record.get("doc") and record["doc"].get("title"):
                current["title"] = record["doc"]["title"]
        elif kind == "step":
            current["steps"] += 1
        current["seqLast"] = record.get("seq")
    if current:
        segments.append(current)
    return {"segments": segments, "records": len(records)}
