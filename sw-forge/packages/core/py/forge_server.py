# -*- coding: utf-8 -*-
"""
forge_server —— sw-forge 系列唯一的 Python 半边。

一行 JSON 进，一行 JSON 出。stdout 只许出现 JSON，调试信息一律走 stderr
（这条规矩破一次，Node 那边就解析崩一次）。

拆包之后这个文件退成三件事：
  1. 起进程、读行、派发、把结果写成一行 JSON
  2. 提供所有 op 共用的辅助（_sw / _target_doc / _need / _abs_path / _extension_save_as）
  3. 自动发现各包丢进来的 ops_*.py，合并成一张操作表

操作表怎么来的：
  - 本文件旁边的 ops_*.py（核心包自己的 ops_document.py / ops_props.py / ops_view.py / ops_sketch_datum.py）
  - 环境变量 SW_FORGE_OP_PATH 里各目录的 ops_*.py（功能包，分号分隔）

功能包要加操作，只需要往自己的 py/ 里丢一个 ops_<域>.py，导出 OPS 字典，
然后在自己包的 index.js 里 addOpsDir(__dirname/py)。主循环不用改。

为什么只有一个进程：SolidWorks 单实例，"当前选中的面/边"是全局状态。
多个进程各连一次，一个包刚选好的面会被另一个包覆盖，圆角就加到错的边上。
"""

import glob
import importlib.util
import json
import os
import platform
import re
import sys
import time
import traceback
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import paths  # noqa: E402

# SW_EXE 优先级：环境变量 > 配置文件 sw_exe > 留空交给 sw_com 走注册表/常见路径探测。
# 旧版在这里写死过某个安装路径，对外分发会把别机器的探测链整个盖掉。
_sw_exe_override = paths.sw_exe()
if _sw_exe_override:
    os.environ.setdefault("SW_EXE", _sw_exe_override)

import sw_com  # noqa: E402
import recorder  # noqa: E402
import doc_guard  # noqa: E402
import geom_assert  # noqa: E402
import work_card  # noqa: E402
import plan_gate  # noqa: E402
import request_journal  # noqa: E402
import vision_gate  # noqa: E402
import capabilities  # noqa: E402
import support_levels  # noqa: E402

VERSION = "0.2.5"


def log(text):
    """诊断信息一律走 stderr。"""
    print(text, file=sys.stderr, flush=True)


def record_event(op, args, reply, started_perf):
    """给 ops_*.py 用的录制入口（它们不该自己碰文件格式）。

    录制挂在派发点上，不在某个工具里——agent 忘记开录也照样有流水账。
    这里只是转发，出错全部吞掉：记录不该把正事搞挂。
    """
    try:
        recorder.record_op(op, args, reply, started_perf)
    except Exception as exc:  # noqa: BLE001
        log("录制失败（%s）：%s" % (op, exc))


# ------------------------------------------------------------ 共用辅助
# 这些被各包的 ops_*.py 通过 `from sw_forge_runtime import ...` 拿到，
# 功能包不必各自复制一份，行为也不会漂。

def _sw(args):
    """连上正在运行的 SolidWorks。launch=True 时由调用方明确要求才启动它。

    M6 门禁：连接后先按 RevisionNumber 主版本判定；未列入已验收白名单时
    抛 SW_HOST_VERSION_UNVERIFIED，run_op 会补 blocked=true / retryable=false。
    """
    sw = sw_com.connect(launch=bool(args.get("launch", False)))
    capabilities.ensure(sw)
    return sw


def _target_doc(sw, args):
    """取目标文档。给了 doc 参数就切过去，否则用当前活动的。

    切换结果直接用 focus_doc 的返回值：它已经回读 sw.ActiveDoc 校验过，
    这里再调一次 active_doc 只是把同一个对象重读一遍，还会掩盖"没切过去"
    的情况（拿到的是抢了活动位的别的文档）。
    """
    name = str(args.get("doc") or "").strip()
    if name:
        return sw_com.focus_doc(sw, name)
    return sw_com.active_doc(sw)


def _need(args, key):
    value = args.get(key)
    if value in (None, ""):
        raise sw_com.SwError("BAD_REQUEST：缺少参数 %s" % key)
    return value


def _abs_path(path):
    return os.path.abspath(os.path.expanduser(str(path)))


def _extension_save_as(doc, target):
    """桥内另存：**委托**给 `sw_com.save_as`（2026-12-13 B2 收口）。

    历史上这段逻辑只活在这里（私有函数），于是直连 COM 的脚本只能各自重写，
    而它们往往先试 `SaveAs3`（本机恒返回 0）再撞上 `save_in_place` 的模态框。
    现在实现下沉到 `sw_com.save_as`，这里只做委托，避免两份代码漂移。

    ModelDocExtension.SaveAs(Name, Version=0, Options=1(Silent), ExportData,
    Errors, Warnings)：Errors/Warnings 必须是 byref I4，ExportData 传空
    DISPATCH，让 SW 按扩展名自己挑导出器。
    """
    return sw_com.save_as(doc, target, backup=True)



# 让 ops_*.py 能 `from sw_forge_runtime import log, _sw, ...`
# 必须在 load_ops 之前完成。
sys.modules.setdefault("sw_forge_runtime", sys.modules[__name__])


# ------------------------------------------------------------ 文档预算守卫
# 现象：agent 循环里反复调 new，SW 里堆出一排"零件N"空壳（实测 9→41）；
# open 装配又连带载入全部子件（OpenDoc6 的正常语义）。两件事都会把
# 文档数顶上去，而循环中的 agent 不会主动自查——所以守卫放在 op 派发
# 之前，无条件执行，只拦 new / open 两个会加文档的 op。
#
# 口径（详见 docs 里的设计方案）：
#   total   当前打开的全部文档数（含装配连带子件）
#   blanks  未保存且零实体的空壳数——最关键的指标，≥3 基本断定在空转
#   unsaved 有实体但未保存
#
# 判定两档，不做"警告放行"：blanks / total 任一越线即拒绝，返回结构化
# 错误（当前实际数、上限、怎么办）。逃生口只有 args.force 单次豁免。
#
# 0.3.0 起守卫**会动手**：识别出"本桥自己弄出来的、且已经不该留着的"文档，
# 用 sw_forge_close 收掉（见 OWNED 归属簿）。原先"不自动关"的理由是
# "空壳的 GetSaveFlag 是 True，CloseDoc 会弹保存框把进程挂住"——**这条已被
# 2026-12-07 实机推翻**：空壳 GetSaveFlag 是 False；`SetSaveFlag()` 之后
# `ISldWorks.CloseDoc(title)` 在空壳/有实体未保存/已保存后又改三种状态下
# 全部不弹框（292~356 ms），每次回收 230~300 MB。而 `IModelDoc2.Close()`
# 会把 SLDWORKS 整个打死（RPC 不可用），所以关闭只能走 CloseDoc。
#
# 连续新建拦截（REPEAT_NEW_SEQ）：两档口径都拦不住"new+build 交替"的
# 模式——每轮都 build 出实体，空壳档永远不触发，总数又凑不到 25。
# 真机事故（2026-12-07）：10 分钟堆出 12 个文档，全是"新建后马上建模"
# 的实体件。补一条会话级计数：连续 new 成功 ≥2 次（第一个是起点，后面
# 每个都拒绝）就拦。open / save 成功复位——"打开原模型改"正是要引导的
# 路径，open 一次不该罚下一次 new。计数存内存，桥重启即复位，
# SW 侧未保存文档不受影响（总数档继续兜底）。

REPEAT_NEW_SEQ = {"count": 0}

_REPEAT_NEW_LIMIT = 2

LAST_OP = {"op": None, "duration_ms": None}

DOC_BUDGET_ENV = {"total": "SW_FORGE_DOC_BUDGET", "blank": "SW_FORGE_BLANK_BUDGET"}
DOC_BUDGET_DEFAULTS = {"total": 25, "blank": 3}


def _env_budget(key):
    """阈值走环境变量，不写死。读失败或 ≤0 时退回默认值。"""
    raw = os.environ.get(DOC_BUDGET_ENV[key], "")
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return DOC_BUDGET_DEFAULTS[key]
    return value if value > 0 else DOC_BUDGET_DEFAULTS[key]


def _doc_solid_count(doc):
    """实体数。拿不到时返回 -1，调用方按"不是空壳"处理（保守口径）。"""
    for call in (lambda: doc.GetBodies2(0, False),
                 lambda: doc.Extension.GetBodies2(0, False)):
        try:
            r = call()
            return 0 if r is None else len(list(r))
        except Exception:  # noqa: BLE001
            continue
    return -1


def _creation_index(title):
    """从标题尾巴取创建序号（"零件 3" → 3）。取不到返回 None。"""
    m = re.search(r"(\d+)\s*$", title or "")
    return int(m.group(1)) if m else None


def _doc_census(sw):
    """只读清点：三个口径 + 空壳清单 + 类型分布 + 活动文档标题 + 文档明细。

    0.3.0 加 `documents`（每个文档的标题/路径/是否本桥建的/实体数/有无改动）
    和 `memoryMb`。明细是给 status 和 close 用的：光知道"有 12 个文档"没用，
    得知道哪些是本桥弄出来、可以安全收掉的。
    """
    docs = sw_com.open_documents(sw)
    alive = _own_refresh(sw)
    blanks, unsaved, by_type, detail = [], [], {}, []
    for doc in docs:
        title = sw_com.doc_title(doc)
        path = sw_com.doc_path(doc)
        dtype = sw_com.DOC_TYPE_NAMES.get(sw_com._doc_type(doc), "未知")
        by_type[dtype] = by_type.get(dtype, 0) + 1
        solids = _doc_solid_count(doc)
        key = _own_key(doc)
        entry = alive.get(key) or {}
        detail.append({
            "title": title,
            "path": path,
            "type": dtype,
            "solids": solids,
            "dirty": sw_com.is_dirty(doc),
            "mine": bool(entry),
            "op": entry.get("op", ""),
        })
        if not path:
            if solids == 0:
                blanks.append({"title": title, "index": _creation_index(title), "type": dtype})
            elif solids > 0:
                unsaved.append({"title": title, "type": dtype})
    try:
        active = sw_com.doc_title(sw_com.active_doc(sw))
    except Exception:  # noqa: BLE001
        active = ""
    return {
        "total": len(docs),
        "blanks": len(blanks),
        "unsaved": len(unsaved),
        "byType": by_type,
        "blankDocs": blanks,
        "unsavedDocs": unsaved,
        "active": active,
        "mine": sum(1 for d in detail if d["mine"]),
        "documents": detail,
        "memoryMb": sw_com.sw_memory_mb(),
    }


def _repeat_new_limit(args):
    """连续新建上限：args.maxNewDocs 覆盖默认 2，非法或 ≤0 退回默认。"""
    raw = sw_com.arg(args, "maxNewDocs")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _REPEAT_NEW_LIMIT
    return value if value > 0 else _REPEAT_NEW_LIMIT


def _guard_new(args):
    """new 派发前的预算检查：连续新建 + 空壳上限（总数硬顶已在 main 无条件查过）。"""
    sw = _sw(args)
    census = _doc_census(sw)

    # 连续新建拦截：会话里已经连续 new 成功 _REPEAT_NEW_LIMIT 次以上，
    # 第 N+1 次直接拒。计数由主循环在 new/open/save 成功后维护（见 main）。
    limit = _repeat_new_limit(args)
    if REPEAT_NEW_SEQ["count"] >= limit:
        # 拒绝之前先看看能不能自己把垃圾收了——0.3.0 之前这里只能干拒，
        # agent 被拒后没有出路（它手里没有 close 工具）。
        reclaimed = _reclaim(sw, why="连续新建超限")
        census = _doc_census(sw)
        if reclaimed["closed"]:
            # 收完还是连续新建超限的话，仍然要拒（计数不因关闭而复位），
            # 但错误里带上实际腾出来的东西，让模型知道下一步能做什么。
            pass
        raise sw_com.SwError(
            "DOC_BUDGET_REPEAT_NEW：本次会话已经连续新建 %d 次了，上一步新建的文档"
            "（%s）还开着。%s"
            "要接着它改就直接在上面 sw_forge_build（不用再 new）；"
            "或先 sw_forge_save 落盘再 sw_forge_close 收掉。"
            "确实要再建一个全新零件，传 force=true。"
            % (
                REPEAT_NEW_SEQ["count"],
                census["active"] or "（无标题）",
                ("已自动收回 %d 个本桥建的未保存文档；" % len(reclaimed["closed"]))
                if reclaimed["closed"] else "",
            )
        )

    blank_limit = _env_budget("blank")
    if census["blanks"] >= blank_limit:
        reclaimed = _reclaim(sw, why="空壳超限")
        census = _doc_census(sw)
        if census["blanks"] < blank_limit:
            return  # 收干净了，放行
        raise sw_com.SwError(
            "DOC_BUDGET_BLANK：未保存空壳已 %d 个（上限 %d），当前共打开 %d 个文档。"
            "%s先 build 或 save 当前件，或 sw_forge_close 关掉不用的；"
            "确实要再建一个，传 force=true。"
            % (
                census["blanks"], blank_limit, census["total"],
                ("已自动收回 %d 个本桥建的未保存文档；" % len(reclaimed["closed"]))
                if reclaimed["closed"] else "",
            )
        )


def _auto_save_untitled(doc):
    """把未命名的文档自动落盘到回收目录。返回 {ok, path, error}。

    守卫回收前必须走这一步：回收是为了腾名额，不是为了丢模型。
    目录取 $SW_FORGE_RECLAIM_DIR，默认 $SW_FORGE_WORK\\out。
    文件名用标题 + 时间戳，避开已有文件（绝不覆盖）。
    """
    out = {"ok": False, "path": "", "error": ""}
    try:
        title = sw_com.doc_title(doc) or "未命名"
    except Exception:  # noqa: BLE001
        title = "未命名"
    bad = '<>:"/\\|?*'
    stem = "".join("_" if c in bad else c for c in title).strip(" .") or "未命名"
    folder = _abs_path(paths.reclaim_dir())
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        out["error"] = "无法创建目录 %s（%s）" % (folder, exc)
        return out
    target = os.path.join(folder, "%s-%s.SLDPRT" % (stem, time.strftime("%Y%m%d-%H%M%S")))
    if os.path.exists(target):
        out["error"] = "目标已存在 %s" % target
        return out
    result = _extension_save_as(doc, target)
    if not result["ok"]:
        out["error"] = "另存失败 %s（错误 %s / 警告 %s）" % (
            target, result.get("errors"), result.get("warnings"))
        return out
    out["ok"] = True
    out["path"] = target
    return out


def _reclaim(sw, why=""):
    """守卫的后手：收掉**本桥自己弄出来的、没落盘的**文档，腾出内存和名额。

    0.3.1 起**先存后关**：有实体的文档先自动落盘到回收目录再关，绝不为了
    腾名额把刚建好的模型丢掉（用户的建模思路就是"改完存、存了关"）。
    真正的空壳（零实体、无改动）只清内存，不产文件。

    只收 `untitled`（path 为空）且归属簿里认得出来的。用户手开的件、
    以及已经落盘的件一律不碰——落盘的关了再 open 也回得来，但那是调用方
    的决定，不该由守卫代劳。
    """
    out = {"closed": [], "saved": [], "failed": [], "why": why}
    try:
        _own_refresh(sw)
    except Exception:  # noqa: BLE001
        return out
    for doc in sw_com.open_documents(sw):
        try:
            if not _own_mine(sw, doc):
                continue
            if sw_com.doc_path(doc):
                continue  # 已落盘的不动
            # 有实体或 dirty 的，先存盘；存不上就不关（宁可占着名额也不丢东西）
            solids = _doc_solid_count(doc)
            needs_save = bool(sw_com.is_dirty(doc)) or (solids is not None and solids > 0)
            if needs_save:
                saved = _auto_save_untitled(doc)
                if not saved.get("ok"):
                    out["failed"].append({
                        "title": sw_com.doc_title(doc),
                        "error": "有内容但保存失败，未关闭：%s" % saved.get("error"),
                    })
                    continue
                out["saved"].append(saved.get("path"))
            result = sw_com.close_document(sw, doc, discard=True)
        except Exception as exc:  # noqa: BLE001
            out["failed"].append({"error": "%s: %s" % (type(exc).__name__, exc)})
            continue
        if result["closed"]:
            out["closed"].append(result["title"])
        else:
            out["failed"].append({"title": result.get("title"), "error": result.get("error")})
    if out["closed"]:
        log("守卫回收（%s）：关掉了 %s%s" % (
            why, ", ".join(out["closed"]),
            ("；先存了 %d 个" % len(out["saved"])) if out["saved"] else "",
        ))
    return out


def _guard_open(args):
    """open 的预算检查已全部上移到 main（总数硬顶无条件生效），此函数保留为
    显式占位：open 无其他预算口径（子件数不可控，lightweight 由调用方显式传）。"""
    _sw(args)


# ------------------------------------------------------------ 归属簿
# 自动关文档的前提是"这个文档确实是本桥弄出来的"。没有归属簿，任何自动关闭
# 都可能踩到用户自己开着的件——参考实现 sw_drawing.py 的注释原话就是
# "绝不因为「看起来是我们开的」就关用户的东西"。
#
# 只记本桥 new / open / drawing / build / save 过、且现在还开着的文档。标题会随
# SaveAs 变，所以每次对账都用路径优先、标题兜底。
#
# 2026-12-16 起账本**落盘**（$SW_FORGE_LOG_DIR\owned-docs.json）：
# 桥每个 job 都新起一个子进程，内存态一死，上一轮建的文档就变成"不是本桥的"，
# close / dev_close 全被 NOT_MINE 拦住，垃圾文档只能让用户手动关——生产流水里
# 11 次 NOT_MINE 全是 `drawing` 建的工程图（工程图3/4/6 关不掉，越堆越多）。
# 落盘后跨进程认人；条目带 last（最后一次看到的时刻），超过 _OWN_TTL_DAYS 天
# 没再出现的自动丢，条数上限 _OWN_LIMIT。认不出来的仍然不关（方向没变）。
OWNED = {}
_OWN_SEQ = {"n": 0}
_OWN_LIMIT = 400
_OWN_TTL_DAYS = 14
_OWN_SAVED = {"sig": None}
# 会弄出文档的 op：派发前后对比"新出现的文档"，谁新出现就认领谁。
_OWN_OPS = ("new", "open", "save", "build", "mesh_import", "drawing", "dev_new")


def _owned_file():
    """账本路径：SW_FORGE_OWNED_FILE 可改，默认落到日志目录旁边。"""
    raw = str(os.environ.get("SW_FORGE_OWNED_FILE", "")).strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    try:
        folder = recorder.log_dir()
    except Exception:  # noqa: BLE001
        folder = str(HERE)
    return os.path.join(folder, "owned-docs.json")


def _own_load():
    """把盘上的账本读回来。坏文件/读不了只记一笔——归属簿不该挡住启动。"""
    path = _owned_file()
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        log("归属簿读取失败（%s）：%s" % (path, exc))
        return
    docs, seq = {}, 0
    if isinstance(data, dict):
        seq = data.get("seq") or 0
        docs = data.get("docs") if isinstance(data.get("docs"), dict) else data
    if not isinstance(docs, dict):
        log("归属簿格式不认识（%s），当空账本处理" % path)
        return
    cutoff = time.time() - _OWN_TTL_DAYS * 86400
    kept = 0
    for key, entry in docs.items():
        if not isinstance(entry, dict):
            continue
        try:
            last = float(entry.get("last") or 0)
        except Exception:  # noqa: BLE001
            last = 0.0
        if last and last < cutoff:
            continue
        OWNED[key] = entry
        kept += 1
        try:
            seq = max(seq, int(entry.get("seq") or 0))
        except Exception:  # noqa: BLE001
            pass
    _OWN_SEQ["n"] = max(_OWN_SEQ["n"], seq)
    if kept:
        log("归属簿：从 %s 认回 %d 个文档" % (path, kept))


def _own_save(force=False):
    """写盘（临时文件 + 原子替换）。失败静默：账本写不上不该把 op 搞挂。

    按 (条数, seq) 做指纹挡重复写——status / census 这类高频 op 每次对账都会
    走到这里，不该每次都落一次盘。
    """
    sig = (len(OWNED), _OWN_SEQ["n"])
    if not force and sig == _OWN_SAVED["sig"]:
        return
    path = _owned_file()
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "seq": _OWN_SEQ["n"], "docs": OWNED},
                      fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        _OWN_SAVED["sig"] = sig
    except Exception as exc:  # noqa: BLE001
        log("归属簿写入失败（%s）：%s" % (path, exc))
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:  # noqa: BLE001
            pass


def _own_trim():
    """账本别无限长：按 seq 留最新 _OWN_LIMIT 条。"""
    if len(OWNED) <= _OWN_LIMIT:
        return
    rows = sorted(OWNED.items(), key=lambda kv: float(kv[1].get("seq") or 0))
    for key, _entry in rows[: len(rows) - _OWN_LIMIT]:
        OWNED.pop(key, None)


def _own_key(doc):
    """归属键：有路径用路径（稳定），没路径用标题（新建未命名时唯一可变标识）。"""
    try:
        path = sw_com.doc_path(doc)
    except Exception:  # noqa: BLE001
        path = ""
    if path:
        return os.path.normcase(os.path.abspath(path))
    try:
        return "untitled:" + sw_com.doc_title(doc)
    except Exception:  # noqa: BLE001
        return ""


def _own_add(doc, op):
    """登记一个本桥弄出来的文档。失败静默——归属簿不该挡住正常流程。"""
    key = _own_key(doc)
    if not key:
        return None
    _OWN_SEQ["n"] += 1
    try:
        entry = {
            "title": sw_com.doc_title(doc),
            "path": sw_com.doc_path(doc),
            "op": op,
            "seq": _OWN_SEQ["n"],
            "last": time.time(),
        }
    except Exception:  # noqa: BLE001
        entry = {"title": "", "path": "", "op": op, "seq": _OWN_SEQ["n"],
                 "last": time.time()}
    OWNED[key] = entry
    _own_trim()
    _own_save()
    return entry


def _own_snapshot(args):
    """当前打开文档的快照：key -> doc。拿不到就回 None（不做增量认领）。"""
    try:
        sw = _sw(args)
        out = {}
        for doc in sw_com.open_documents(sw):
            key = _own_key(doc)
            if key:
                out[key] = doc
        return out
    except Exception:  # noqa: BLE001
        return None


def _own_claim(args, before, op):
    """认领这个 op 弄出来的文档。

    先认"派发前后新出现的"（drawing 建完工程图会把焦点切走，只认活动文档
    就会漏掉工程图），没有新文档时再兜底登记活动文档（save 改路径 / build
    落在已有文档上属于这种）。
    """
    try:
        sw = _sw(args)
        after = {}
        for doc in sw_com.open_documents(sw):
            key = _own_key(doc)
            if key:
                after[key] = doc
        fresh = [k for k in after if before is None or k not in before]
        if fresh:
            for key in fresh:
                _own_add(after[key], op)
            return
        doc = sw_com.active_doc(sw)
        if doc is not None:
            _own_add(doc, op)
    except Exception as exc:  # noqa: BLE001
        log("归属簿登记失败（%s）：%s" % (op, exc))


def _own_refresh(sw):
    """对账：把已经不在 SW 里的、以及被 SaveAs 改了标题的，同步成现状。

    返回 {key: entry}，只含当前确实开着的文档。
    """
    alive = {}
    try:
        docs = sw_com.open_documents(sw)
    except Exception:  # noqa: BLE001
        return {}
    for doc in docs:
        key = _own_key(doc)
        if key in OWNED:
            entry = OWNED[key]
            try:
                entry["title"] = sw_com.doc_title(doc)
                entry["path"] = sw_com.doc_path(doc)
                # SaveAs 之后键会从 untitled: 变成路径，迁过去
                new_key = _own_key(doc)
                if new_key and new_key != key:
                    OWNED.pop(key, None)
                    OWNED[new_key] = entry
                    key = new_key
            except Exception:  # noqa: BLE001
                pass
            alive[key] = entry
    # 已经不在了的，从簿里划掉
    pruned = False
    for key in list(OWNED):
        if key not in alive:
            OWNED.pop(key, None)
            pruned = True
    if pruned:
        _own_save()
    return alive


def _own_mine(sw, doc):
    """这个文档是不是本桥弄出来的。"""
    key = _own_key(doc)
    if not key:
        return False
    if key in OWNED:
        return True
    _own_refresh(sw)
    return key in OWNED


_own_load()


# ------------------------------------------------------------ 操作表发现

def op_search_paths():
    """本目录 + SW_FORGE_OP_PATH 里的每个目录，去重保序。"""
    paths = [str(HERE)]
    raw = os.environ.get("SW_FORGE_OP_PATH", "")
    for piece in raw.split(os.pathsep):
        piece = piece.strip()
        if piece and piece not in paths:
            paths.append(piece)
    return paths


def load_ops():
    """扫目录、加载 ops_*.py、合并 OPS。返回 (合并表, 来源清单)。"""
    ops = {}
    sources = []
    for directory in op_search_paths():
        for filename in sorted(glob.glob(os.path.join(directory, "ops_*.py"))):
            stem = os.path.splitext(os.path.basename(filename))[0]
            mod_name = "swforge_%s" % stem
            try:
                spec = importlib.util.spec_from_file_location(mod_name, filename)
                module = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = module
                spec.loader.exec_module(module)
            except Exception as exc:  # noqa: BLE001
                # 一个包坏了不该拖垮整个桥，但必须吼出来。
                log("加载 %s 失败：%s" % (filename, exc))
                log(traceback.format_exc())
                continue

            table = getattr(module, "OPS", None)
            if not isinstance(table, dict) or not table:
                log("跳过 %s：没有导出 OPS 字典" % filename)
                continue

            clash = set(table) & set(ops)
            if clash:
                log("注意 %s 覆盖了已有 op：%s" % (filename, ", ".join(sorted(clash))))
            ops.update(table)
            sources.append((filename, len(table)))
    return ops, sources


# ------------------------------------------------------------ 派发（唯一实现）

# R5（2026-12-21）：掉线类基础设施错误带 retryable —— 让调用方/模型凭字段区分
# "环境临时不可用，环境恢复后原样重发即可" 与 "参数/几何/文档错，重发也白搭"。
# 只收这两种已实测会瞬时出现的：SW 退出/掉线（SW_NOT_RUNNING）、执行子进程退出
# （CHILD_DEAD，下一次请求自动重启子进程，SW 里文档和实体不丢）。
# TIMEOUT 不在此列：它有 K3 的 progress_age_sec/budget_s 证据链，先看证据再决定重发。
_RETRYABLE_HINTS = {
    "SW_NOT_RUNNING": "SolidWorks 已退出或掉线。桥每个 op 都重新 GetActiveObject，"
                      "把 SW 重新打开后原样重发本条即可（不用重启桥、不用换参数）。",
    "CHILD_DEAD": "执行子进程退了（不是 op 本身报错）。下一次请求会自动重启它，"
                  "SW 里的文档和实体不丢；原样重发本条即可。",
}

# M6：版本门禁是确定性拦截，不是临时环境故障——重发不会变好，必须换已验收
# 版本或显式设置 SW_FORGE_ALLOW_UNVERIFIED_SW=1。
_NON_RETRYABLE_HINTS = {
    "SW_HOST_VERSION_UNVERIFIED": "当前 SolidWorks 主版本不在已验收白名单（默认 32/33 = SW2024/2025）。"
                                  "换用已验证版本；确认兼容可显式设 SW_FORGE_ALLOW_UNVERIFIED_SW=1 后重试。",
    "SW_INSTANCE_MISMATCH": "目标文档的 PID / configuration / update_stamp 与绑定不一致，"
                            "目标可能被切了实例/配置或被外部改动。确认要写当前目标时加 "
                            "rebind_doc:true 重发；本桥不会自动改连前台或其他实例。",
    "SW_DOCUMENT_STATE_UNAVAILABLE": "读不到当前文档的 PID / configuration / update_stamp，"
                                     "无法验证写操作目标；先 status 确认 SW 与文档状态。",
    "SW_COM_RESTORE_FAILED": "CommandInProgress 批量标志或图形刷新恢复失败（已回读校验）。"
                              "先 status 确认 SW 是否还正常，必要时重开 SW；不要带病重试写操作。",
    "SW_COM_BATCH_FAILED": "无法开启 CommandInProgress 批量标志；确认 SW 没有挂着对话框/命令后重试。",
    "NEEDS_VISION": "当前运行时声明 capabilities.vision=no，不能直接看图；"
                    "请向用户索要尺寸表/特征清单、委托能看图的 reviewer，或先用 ref_trace "
                    "产出 plan/尺寸账本后再建模，不要猜图。",
    "REQUEST_NOT_RETRYABLE": "这个 request_id 的上次请求失败或结果未知（可能是 RUNNING/UNKNOWN）。"
                             "先查 status（带 request_id）确认结果；不要换参数或换新 request_id 原样重发。",
    "REQUEST_CONFLICT": "同一个 request_id 已绑定了另一操作/参数/目标文档。"
                        "先查旧请求结果；确认是新操作时换一个新 request_id。",
    "OPERATION_TIMEOUT": "写操作超时只表示结果未知或仍在运行（COM 可能已执行）。"
                         "先查 status（带 request_id）确认结果；不要换新 request_id 重发。",
}


def _vision_preflight(op, args, cap_decl, card=None):
    """T14：算预检结果；声明 vision=no 且命中看图任务时立刻 NEEDS_VISION 阻断。"""
    try:
        vp = vision_gate.evaluate(op, args, cap_decl, card)
    except vision_gate.VisionError as exc:
        raise sw_com.SwError("BAD_REQUEST：%s" % exc)
    try:
        vision_gate.enforce(vp)
    except vision_gate.VisionError as exc:
        err = sw_com.SwError("%s：%s" % (exc.code or "NEEDS_VISION", exc))
        err.data = {"visionPreflight": vp}
        raise err
    return vp


def _journal_sw_error(exc):
    """把账本的 JournalError 转成带 code 的 SwError，交给统一错误回包。"""
    err = sw_com.SwError("%s：%s" % (exc.code, exc.message))
    err.data = dict(exc.details or {})
    return err


def _journal_finish(request_id, reply=None, ok=True, error_code="", error_message=""):
    """写账本终态；账本自己出错不影响主业务结果。"""
    if not request_id:
        return
    try:
        request_journal.get_journal().finish(
            request_id, reply=reply, ok=ok,
            error_code=error_code, error_message=error_message)
    except Exception as exc:  # noqa: BLE001
        log("请求账本写终态失败（%s）：%s" % (request_id, exc))


def _journal_begin(request_id_in, op, base_args):
    """在 handler 前原子落 RUNNING；返回 (request_id, replay_reply_or_None, ctx)。"""
    try:
        decision = request_journal.get_journal().begin(request_id_in, op, base_args)
    except request_journal.JournalError as exc:
        raise _journal_sw_error(exc)
    rid = decision.get("request_id") or request_id_in
    if decision.get("action") == "replay":
        replay = dict(decision.get("reply") or {})
        replay["request_id"] = rid
        replay["idempotent_replay"] = True
        return rid, replay, None
    return rid, None, {"request_id": rid}


def run_op(ops, op, args):
    """派发一个 op，返回结构化 reply（不带 id，由调用方补）。

    2026-12-13 从主循环里抽出来：MCP 半边（forge_mcp.py）要复用同一套守卫、
    错误映射、录制与归属簿，否则两边行为一漂，"桥里能跑、MCP 里不能跑"这种
    鬼故事就会重演。**任何守卫/记账逻辑只许改在这里。**
    """
    args = args or {}
    if op in ("--help", "-h", "help"):
        return {
            "ok": True,
            "data": {
                "usage": "sw <op> '<args json>'；用 sw ops / GET /ops 查看全部 op，"
                         "或 sw health 查看桥状态。",
                "hint": "命令行帮助：sw --help；op 名单：sw ops。",
            },
        }
    handler = ops.get(op)

    if handler is None:
        # 未知 op / 子命令误当 op 提交（如 `up`）也要进流水账：'为什么被拦'本身就是复盘材料。
        reply = {"ok": False, "code": "UNKNOWN_OP",
                 "message": "没有这个操作：%s（可用：%s）" % (op, ", ".join(sorted(ops)))}
        record_event(op, args, reply, time.perf_counter())
        return reply

    # 请求幂等控制字段：不进业务参数，不参与指纹里的 request_id 本身。
    # 非法 ID 直接拒，避免同一字符串被不同进程按不同方式解析。
    raw_request_id = args.get("request_id") if isinstance(args, dict) else None
    try:
        request_id_in = request_journal.normalize_request_id(raw_request_id)
    except request_journal.JournalError as exc:
        reply = {"ok": False, "code": exc.code, "message": exc.message}
        record_event(op, args, reply, time.perf_counter())
        return reply
    request_id = request_id_in
    journal_mutating = False
    journal_ctx = None

    # 文档预算守卫：放在派发之前，无条件执行。循环中的 agent 不会
    # 主动调检查工具，所以不能做成"等人来调"的 op。force=true 单次豁免。
    # 必须在 try 里：守卫的 SwError 也要转成结构化错误回包，
    # 否则进程直接被炸穿（真机实测过）。
    started = time.perf_counter()
    # 归属簿快照：文档类 op 派发前先记下"现在开着哪些"，派发后新出现的认领谁。
    own_before = _own_snapshot(args) if op in _OWN_OPS else None
    geom_ctx = None
    card_ctx = None
    clean_args = args
    plan_flag = False
    digest_in = None
    rebind_flag = False
    cap_decl = None
    vision_preflight = None
    try:
        # M2（2026-12-21）：preflight/digest 控制字段只在写 op 上合法；
        # 先拆干净，后续 doc_guard / work_card / handler 都只看业务参数。
        # M3（2026-12-21）：rebind_doc 同样只属于写 op 的控制字段，不进 handler/digest。
        # T14（2026-12-26）：capabilities 只作调用方运行时声明，所有 op 均可带，
        # 剥离后不进 handler/digest；缺省完全兼容老调用。
        base_args = dict(args) if isinstance(args, dict) else {}
        base_args.pop("request_id", None)
        is_write_op = doc_guard.is_write(op, base_args)
        journal_mutating = request_journal.is_mutating(op, base_args)
        if is_write_op:
            clean_args, plan_flag, digest_in = plan_gate.split_args(base_args)
            clean_args, rebind_flag = doc_guard.split_args(clean_args)
            try:
                clean_args, cap_decl = vision_gate.split_capabilities(clean_args)
            except vision_gate.VisionError as exc:
                raise sw_com.SwError("BAD_REQUEST：%s" % exc)
            if plan_flag and not str(clean_args.get("doc") or "").strip():
                raise sw_com.SwError(
                    "BAD_REQUEST：plan 预检要求显式给 doc（写操作必须绑定目标文档）")
        else:
            if "plan" in base_args or "plan_digest" in base_args:
                raise sw_com.SwError("BAD_REQUEST：plan / plan_digest 只适用于写操作")
            if "rebind_doc" in base_args:
                # rebind_doc 只是“确认当前目标”的控制位；对只读 op（如 export）
                # 没有副作用，校验布尔格式后剥离即可，不为难调用方。
                clean_args, _ = doc_guard.split_args(base_args)
            else:
                clean_args = base_args
            try:
                clean_args, cap_decl = vision_gate.split_capabilities(clean_args)
            except vision_gate.VisionError as exc:
                raise sw_com.SwError("BAD_REQUEST：%s" % exc)
            # status 是查请求账本的只读入口；request_id 只在这里保留给 handler。
            if op == "status" and request_id_in:
                clean_args["request_id"] = request_id_in
        # 已存在的 request_id：在进任何守卫/handler 前先判重放/冲突/不可重试，
        # 这样重放不会被文档状态变化或已关闭文档挡住。
        if journal_mutating and not plan_flag:
            try:
                probe = request_journal.get_journal().probe(request_id_in, op, base_args)
            except request_journal.JournalError as exc:
                raise _journal_sw_error(exc)
            if probe and probe.get("action") == "replay":
                reply = dict(probe.get("reply") or {})
                reply["request_id"] = probe.get("request_id") or request_id_in
                reply["idempotent_replay"] = True
                record_event(op, args, reply, started)
                return reply
        if op in ("new", "open", "mesh_import"):
            # 总数硬顶：放在 force 豁免之前，force=true 也不豁免——
            # force 是单次豁免，不是无限配额（失控循环实测：probe 循环
            # 带 force 反复建文档，两档全被绕过）。这条无条件生效。
            census = _doc_census(_sw(args))
            total_limit = _env_budget("total")
            if census["total"] >= total_limit:
                raise sw_com.SwError(
                    "DOC_BUDGET_TOTAL：打开的文档已有 %d 个（上限 %d），"
                    "force=true 也不能越过总数硬顶。先关掉不用的文档。"
                    % (census["total"], total_limit)
                )
            if not bool(args.get("force", False)) and op == "new":
                _guard_new(args)
        # 写操作文档守卫（K1）：没带 doc 不许落活动文档；裸名撞多件不许猜；
        # 数据目录之外的件指纹变了要 own_user_doc 确认。只在写 op 上连 SW。
        if is_write_op:
            _conn = _sw(clean_args)
            if doc_guard.needed(op, clean_args):
                doc_guard.check(_conn, op, clean_args, rebind=rebind_flag)
            _plan_doc = doc_guard.last_doc()
            _plan_ident = doc_guard.last_identity()
            if (plan_flag or digest_in) and _plan_doc is None:
                _plan_doc = _target_doc(_conn, clean_args)
            if plan_flag:
                # 预检先把提交阶段会撞的开工卡闸门也校验掉（只读）；
                # 否则会出现“预检通过、原样提交却 NO_WORK_CARD”。
                plan_card_ctx = work_card.begin(op, clean_args, _plan_doc)
                plan_card = plan_card_ctx.get("card") if isinstance(plan_card_ctx, dict) else None
                vision_preflight = _vision_preflight(op, clean_args, cap_decl, plan_card)
                # 预检：只做文档闸门 + 开工卡 + 静态参数校验，不跑几何断言/handler。
                binder = plan_gate.doc_binder(clean_args, _plan_doc, _plan_ident)
                reply = {"ok": True, "data": plan_gate.preflight(op, clean_args, binder)}
                if vision_gate.is_active(vision_preflight):
                    reply["data"]["visionPreflight"] = vision_preflight
            else:
                if digest_in:
                    binder = plan_gate.doc_binder(clean_args, _plan_doc, _plan_ident)
                    plan_gate.verify(op, clean_args, binder, digest_in)
                # 开工卡闸门（条 1/9）：缺卡或缺项按档位报告或拦；默认 warn 只提醒。
                card_ctx = work_card.begin(op, clean_args, _plan_doc)
                card = card_ctx.get("card") if isinstance(card_ctx, dict) else None
                vision_preflight = _vision_preflight(op, clean_args, cap_decl, card)
                # 请求账本：守卫通过后才落 RUNNING，避免把守卫拒绝、预检失败记成已执行。
                reply = None
                if journal_mutating and not plan_flag:
                    request_id, journal_replay, journal_ctx = _journal_begin(
                        request_id_in, op, base_args)
                    if journal_replay is not None:
                        reply = journal_replay
                if reply is None:
                    # 几何断言（K6）：写 op 前后各取一次特征数/实体数，只报告不抛错。
                    geom_ctx = geom_assert.begin(_conn, op, clean_args, _plan_doc)
                    # M4：写 op 在 handler 首次连 SW 时进入 command_batch，写期间暂停图形刷新，结束恢复并回读。
                    sw_com.begin_op_batch(op, doc=_plan_doc, pause_graphics=True)
                    try:
                        reply = {"ok": True, "data": handler(clean_args)}
                    finally:
                        sw_com.end_op_batch()
                    if vision_gate.is_active(vision_preflight) and isinstance(reply.get("data"), dict):
                        reply["data"]["visionPreflight"] = vision_preflight
        else:
            # M4：多步 COM 读 op（inspect / census / param_list 等）开批量标志；视口/离线 op 已排除。
            # capture/view 会改视角/显示态并让 update_stamp +2（几何未变），
            # 前后记录身份，避免下一次写操作被误判 SW_INSTANCE_MISMATCH。
            reply = None
            if journal_mutating and not plan_flag:
                request_id, journal_replay, journal_ctx = _journal_begin(
                    request_id_in, op, base_args)
                if journal_replay is not None:
                    reply = journal_replay
            if reply is None:
                vision_preflight = _vision_preflight(op, clean_args, cap_decl, None)
                read_display_ctx = doc_guard.begin_read_display(op, clean_args)
                sw_com.begin_op_batch(op, doc=None, pause_graphics=False)
                try:
                    reply = {"ok": True, "data": handler(clean_args)}
                finally:
                    sw_com.end_op_batch()
                    doc_guard.after_read_display(read_display_ctx)
                if vision_gate.is_active(vision_preflight) and isinstance(reply.get("data"), dict):
                    reply["data"]["visionPreflight"] = vision_preflight
    except sw_com.SwError as exc:
        # SwError 的消息自带 "CODE：说明" 前缀，拆开透传
        text = str(exc)
        code, _, message = text.partition("：")
        reply = {"ok": False, "code": code or "SW_ERROR", "message": message or text}
        # 少数验收类 op（如 verify_delivery）失败时仍要回传结构化证据。
        if hasattr(exc, "data") and exc.data is not None:
            reply["data"] = exc.data
        if code in _RETRYABLE_HINTS:
            reply["retryable"] = True
            reply["retry_hint"] = _RETRYABLE_HINTS[code]
        elif code in _NON_RETRYABLE_HINTS:
            reply["blocked"] = True
            reply["retryable"] = False
            reply["retry_hint"] = _NON_RETRYABLE_HINTS[code]
        if journal_ctx:
            _journal_finish(journal_ctx.get("request_id"), ok=False,
                            error_code=code or "SW_ERROR", error_message=message or text)
    except Exception as exc:  # noqa: BLE001
        log(traceback.format_exc())
        reply = {"ok": False, "code": "PY_ERROR",
                 "message": "%s: %s" % (type(exc).__name__, exc)}
        if journal_ctx:
            _journal_finish(journal_ctx.get("request_id"), ok=False,
                            error_code="PY_ERROR", error_message=str(exc))
    # S2：非 stable op 成功回包非破坏性附带 support warning（不改 ok/data 主结构）；
    # 放在 geom_assert 之前，让它把本段 warning 与几何注意事项合并到 data.warning。
    support_levels.apply_warning(reply, op)
    geom_assert.end(geom_ctx, reply)
    # 开工卡状态挂进回包（只报告，不改 op 结果）。闸门自己出错不许影响主流程。
    try:
        work_card.end(card_ctx, reply)
    except Exception:  # noqa: BLE001
        log(traceback.format_exc())

    # K5（2026-12-21）：win_frame hide 是「粘住」的。实测 dev_new（SW NewDocument）
    # 会把隐藏的主框架重新显示成最小化 —— op 收尾时若仍在隐藏档就把它按回去。
    # 没开隐藏时只读一个小 json；这里出任何错都不该影响 op 本身的结果。
    try:
        import ops_frame
        ops_frame.sticky_rehide()
    except Exception:  # noqa: BLE001
        pass

    if journal_mutating and not plan_flag and (request_id or journal_ctx):
        reply["request_id"] = journal_ctx.get("request_id") if journal_ctx else request_id

    # 请求账本：成功结果落盘（放在全部回包后处理之后，重放时能看到完整 warning/几何备注）。
    if journal_ctx and reply.get("ok"):
        _journal_finish(journal_ctx.get("request_id"), reply=reply, ok=True)

    LAST_OP["op"] = op
    LAST_OP["duration_ms"] = int((time.perf_counter() - started) * 1000)

    # 录制：一个 op 一条（build 另外展开成 N 条 step），在派发点无条件记。
    # 放在守卫之后：被预算拦下的请求也要留痕——"为什么被拦"本身就是复盘材料。
    record_event(op, args, reply, started)

    # 连续新建计数：new 成功 +1；open / save 成功复位（打开原模型改
    # 正是要引导的路径，open 一次不该罚下一次 new）。被拒的 new
    # 不计数——拒绝本身就是拦截在工作。
    if reply.get("ok") and not plan_flag:
        if op == "new":
            REPEAT_NEW_SEQ["count"] += 1
        elif op in ("open", "save"):
            REPEAT_NEW_SEQ["count"] = 0
        # 文档守卫：save 成功后刷新盘上指纹，别让自己的存盘触发下次确认。
        doc_guard.after_op(op, clean_args)
        # 归属簿：本桥弄出来的文档才允许后续自动关闭。
        # save 之后路径变了，重新登记一次（键从 untitled: 迁到路径）。
        # 对比派发前后的文档集合认领——只认活动文档会漏掉 drawing 建的工程图。
        if op in _OWN_OPS:
            _own_claim(clean_args, own_before, op)
    return reply


# ------------------------------------------------------------ 主循环

def main():
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    ops, sources = load_ops()
    log("forge_server %s 已启动（Python %s），共 %d 个 op" % (VERSION, platform.python_version(), len(ops)))
    for filename, count in sources:
        log("  + %s（%d 个）" % (filename, count))
    # 开 run：文件先立起来，头一行写"谁、什么时候、加载了多少 op"。
    # 录制本身是可关的（SW_FORGE_LOG=0），关掉时这里什么也不写。
    try:
        if recorder.enabled() and recorder.ensure_run():
            folders = list(dict.fromkeys(os.path.dirname(f) for f, _ in sources))
            recorder.record_session(VERSION, len(ops), ";".join(folders))
            log("录制：%s" % recorder.RUN["path"])
        else:
            log("录制：已关闭（SW_FORGE_LOG=0）")
    except Exception as exc:  # noqa: BLE001
        log("录制：开 run 失败（%s）" % exc)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue

        try:
            req = json.loads(line)
        except Exception as exc:  # noqa: BLE001
            log("收到的不是 JSON: %s" % exc)
            continue

        op = req.get("op")
        args = req.get("args") or {}
        reply = run_op(ops, op, args)
        reply = dict({"id": req.get("id")}, **reply)

        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()