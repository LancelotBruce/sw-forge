# -*- coding: utf-8 -*-
"""
forge_server —— dsh-sw-forge 系列唯一的 Python 半边。

一行 JSON 进，一行 JSON 出。stdout 只许出现 JSON，调试信息一律走 stderr
（这条规矩破一次，Node 那边就解析崩一次）。

拆包之后这个文件退成三件事：
  1. 起进程、读行、派发、把结果写成一行 JSON
  2. 提供所有 op 共用的辅助（_sw / _target_doc / _need / _abs_path / _extension_save_as）
  3. 自动发现各包丢进来的 ops_*.py，合并成一张操作表

操作表怎么来的：
  - 本文件旁边的 ops_*.py（核心包自己的 ops_doc.py）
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

# 必须在 import sw_com 之前设：那边读的是模块级常量。
# 这个安装路径不是标准位置（不在 Program Files），猜不出来就写死。
os.environ.setdefault("SW_EXE", r"D:\solidworks2024\SOLIDWORKS\SLDWORKS.exe")

import sw_com  # noqa: E402
import recorder  # noqa: E402

VERSION = "0.1.5"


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
    """连上正在运行的 SolidWorks。launch=True 时由调用方明确要求才启动它。"""
    return sw_com.connect(launch=bool(args.get("launch", False)))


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
    """
    ModelDocExtension.SaveAs(Name, Version=0, Options=1(Silent), ExportData, Errors, Warnings)

    Errors/Warnings 必须是 byref 的 I4，传普通 int 会 DISP_E_TYPEMISMATCH；
    ExportData 传空 DISPATCH，让 SW 按扩展名自己挑导出器。
    """
    try:
        import pythoncom
        from win32com.client import VARIANT
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：缺 pywin32（%s）" % exc)

    # 如果目标就是当前文档自己的文件，让 SW 自己做同名覆盖（它占着句柄）。
    # 非同文件覆盖时，绝不先 os.remove：删成功但 SaveAs 失败会永久丢件。
    # 改为同名目录内的原子重命名备份：SaveAs 成功后删备份，失败则回滚。
    try:
        current = sw_com.doc_path(doc)
    except Exception:  # noqa: BLE001
        current = ""
    same_file = bool(current) and os.path.normcase(os.path.abspath(current)) == os.path.normcase(target)

    backup = None
    if os.path.exists(target) and not same_file:
        # 先探测目标是否可写（被占用时 os.rename 会失败，早于 SaveAs 报 FILE_LOCKED）
        backup = target + ".saveas-backup-" + uuid.uuid4().hex[:12]
        try:
            os.rename(target, backup)
        except OSError as exc:
            raise sw_com.SwError("FILE_LOCKED：目标文件不可替换 %s（%s）" % (target, exc))

    errs = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warns = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    null = VARIANT(pythoncom.VT_DISPATCH, None)

    try:
        ok = doc.Extension.SaveAs(target, 0, 1, null, errs, warns)
    except Exception as exc:  # noqa: BLE001
        if backup is not None and os.path.exists(backup):
            try:
                if os.path.exists(target):
                    os.remove(target)
                os.rename(backup, target)
            except OSError:  # noqa: BLE001
                pass  # 回滚失败时保留 .saveas-backup-* 供人工恢复，绝不静默吞掉
        return {"ok": False, "error": str(exc), "errors": None, "warnings": None, "bytes": 0}

    ok = bool(ok) and os.path.exists(target)
    if backup is not None:
        if ok:
            try:
                os.remove(backup)
            except OSError:  # noqa: BLE001
                pass  # 新文件已落盘，旧备份滞留只是垃圾，不阻断成功
        elif os.path.exists(backup):
            try:
                if os.path.exists(target):
                    os.remove(target)
                os.rename(backup, target)
            except OSError:  # noqa: BLE001
                pass

    return {
        "ok": ok,
        "path": target,
        "bytes": os.path.getsize(target) if os.path.exists(target) else 0,
        "errors": int(errs.value) if hasattr(errs, "value") else None,
        "warnings": int(warns.value) if hasattr(warns, "value") else None,
    }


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
    目录取 $SW_FORGE_RECLAIM_DIR，默认 D:\\DSH-MODELING\\work\\out。
    文件名用标题 + 时间戳，避开已有文件（绝不覆盖）。
    """
    out = {"ok": False, "path": "", "error": ""}
    try:
        title = sw_com.doc_title(doc) or "未命名"
    except Exception:  # noqa: BLE001
        title = "未命名"
    bad = '<>:"/\\|?*'
    stem = "".join("_" if c in bad else c for c in title).strip(" .") or "未命名"
    folder = _abs_path(os.environ.get("SW_FORGE_RECLAIM_DIR") or r"D:\DSH-MODELING\work\out")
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
# 只记本桥 new / open 过、且现在还开着的文档。标题会随 SaveAs 变，所以每次
# 对账都用路径优先、标题兜底。桥重启即清空（内存态），保守方向是对的：
# 认不出来的不关。
OWNED = {}
_OWN_SEQ = {"n": 0}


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
        }
    except Exception:  # noqa: BLE001
        entry = {"title": "", "path": "", "op": op, "seq": _OWN_SEQ["n"]}
    OWNED[key] = entry
    return entry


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
    for key in list(OWNED):
        if key not in alive:
            OWNED.pop(key, None)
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

        req_id = req.get("id")
        op = req.get("op")
        args = req.get("args") or {}
        handler = ops.get(op)

        if handler is None:
            reply = {"id": req_id, "ok": False, "code": "UNKNOWN_OP",
                     "message": "没有这个操作：%s（可用：%s）" % (op, ", ".join(sorted(ops)))}
        else:
            # 文档预算守卫：放在派发之前，无条件执行。循环中的 agent 不会
            # 主动调检查工具，所以不能做成"等人来调"的 op。force=true 单次豁免。
            # 必须在 try 里：守卫的 SwError 也要转成结构化错误回包，
            # 否则进程直接被炸穿（真机实测过）。
            started = time.perf_counter()
            try:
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
                reply = {"id": req_id, "ok": True, "data": handler(args)}
            except sw_com.SwError as exc:
                # SwError 的消息自带 "CODE：说明" 前缀，拆开透传
                text = str(exc)
                code, _, message = text.partition("：")
                reply = {"id": req_id, "ok": False, "code": code or "SW_ERROR", "message": message or text}
            except Exception as exc:  # noqa: BLE001
                log(traceback.format_exc())
                reply = {"id": req_id, "ok": False, "code": "PY_ERROR",
                         "message": "%s: %s" % (type(exc).__name__, exc)}
            LAST_OP["op"] = op
            LAST_OP["duration_ms"] = int((time.perf_counter() - started) * 1000)

            # 录制：一个 op 一条（build 另外展开成 N 条 step），在派发点无条件记。
            # 放在守卫之后：被预算拦下的请求也要留痕——"为什么被拦"本身就是复盘材料。
            record_event(op, args, reply, started)

            # 连续新建计数：new 成功 +1；open / save 成功复位（打开原模型改
            # 正是要引导的路径，open 一次不该罚下一次 new）。被拒的 new
            # 不计数——拒绝本身就是拦截在工作。
            if reply.get("ok"):
                if op == "new":
                    REPEAT_NEW_SEQ["count"] += 1
                elif op in ("open", "save"):
                    REPEAT_NEW_SEQ["count"] = 0
                # 归属簿：本桥弄出来的文档才允许后续自动关闭。
                # save 之后路径变了，重新登记一次（键从 untitled: 迁到路径）。
                if op in ("new", "open", "save", "build", "mesh_import"):
                    try:
                        doc = sw_com.active_doc(sw_com.connect())
                        if doc is not None:
                            _own_add(doc, op)
                    except Exception:  # noqa: BLE001
                        pass

        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()