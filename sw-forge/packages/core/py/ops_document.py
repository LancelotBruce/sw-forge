# -*- coding: utf-8 -*-
"""文档生命周期、检查、保存导出与工程图四视图 op。

从 ops_doc.py 按职责拆出；对外 op 名与参数保持不变。
"""

import hashlib
import math
import os
import platform
import time

import capabilities
import body_probe
import drawing_layout_fit
import drawing_params
import export_pack
import ops_save_guard
import sketch_gate
import sw_com
import sw_forge_runtime
from sw_forge_runtime import (
    OWNED, _abs_path, _doc_census, _extension_save_as, _need, _own_mine,
    _own_refresh, _sw, _target_doc, log,
)
from doc_helpers import (
    _attach_name, _backup_target_path, _check_args, _doc_name, _doc_target_path, _file_locked, _out_dir, _receipt,
    _save_before_close, _solid_count, _tests_dir, _want_hash, make_op_registry,
)

OPS, op = make_op_registry()


def _forget_binding(path):
    """关闭/同名新建后清掉 M3 身份绑定，避免覆盖重建被旧账误拦。

    doc_guard 的绑定按路径持久化在 doc-bindings.json；旧件关闭或同名新件
    落盘后，旧 updateStamp 已失效，不清账会让新文档首次写报
    SW_INSTANCE_MISMATCH。与 ops_dev._forget_binding 同语义。
    """
    if not path:
        return
    try:
        import doc_guard
        doc_guard.forget(path)
    except Exception:  # noqa: BLE001
        pass


_NEW_ARGS = {
    "type", "template", "force", "name", "title", "dir", "launch", "maxNewDocs",
    "overwrite", "backupPath", "backup_path",
}

@op
def status(args):
    """链路 + SolidWorks 状态 + 文档面板。

    0.3.0 起这里直接报文档数和明细：分析稿指出的核心问题是"agent 不知道
    现在堆了几个文档"，而 census 要人主动去调。status 是每次开工第一个调的
    工具，把账挂在这儿才有可能被看见。
    """
    st = sw_com.get_status()
    data = {
        "bridge": "ok",
        "python": platform.python_version(),
        "sw": "运行中" if st.running else "未连接",
    }
    if st.document:
        data["document"] = st.document
    if st.extra:
        data["instance"] = st.extra
    if st.error:
        data["notes"] = st.error

    # SW 在跑就把文档账一起报上来；连不上时这一节不该让 status 整个失败
    if st.running:
        try:
            sw = sw_com.connect()
            # S5/G3：给 doctor --live / 健康诊断用的主机版本门禁快照；只读
            try:
                data["hostVersion"] = capabilities.evaluate(capabilities._read_revision(sw))
            except Exception as exc:  # noqa: BLE001
                data["hostVersionError"] = "%s: %s" % (type(exc).__name__, exc)
            census = _doc_census(sw, with_meta=True)
            data["documents"] = census["documents"]
            data["docCount"] = census["total"]
            data["mine"] = census["mine"]
            data["memoryMb"] = census["memoryMb"]
            # T60：status 顺带回活动文档的 Body 清单/重叠提示，只读且失败不阻断 status
            try:
                active_doc = sw_com.active_doc_or_none(sw)
                if active_doc is not None:
                    manifest = body_probe.body_manifest(active_doc)
                    data["activeDoc"] = sw_com.doc_title(active_doc)
                    data["bodies"] = manifest["bodies"]
                    data["bodyCount"] = manifest["bodyCount"]
                    data["overlapPairs"] = manifest["overlapPairs"]
                    data["bodySummaryHint"] = manifest["summaryHint"]
            except Exception as exc:  # noqa: BLE001
                data["bodyManifestError"] = "%s: %s" % (type(exc).__name__, exc)
        except Exception as exc:  # noqa: BLE001
            data["censusError"] = "%s: %s" % (type(exc).__name__, exc)
    return data

_UNITS_ARGS = {
    "doc", "linear", "linearUnit", "linear_unit", "angular", "angularUnit", "angular_unit",
    "decimals", "decimalPlaces", "decimal_places", "angularDecimals", "angular_decimals",
    "linearFormat", "linear_format", "linearDisplay", "linear_display",
    "fractionDenominator", "fraction_denominator", "roundToFraction", "round_to_fraction",
}


@op
def units(args):
    """读取或设置文档单位：线性单位 + 角度单位（GetUnits/SetUnits/GetAngularUnits/SetAngularUnits），可选小数位与分数显示。"""
    _check_args(args, _UNITS_ARGS, "units")
    spec = sw_com.parse_units_args(args or {})
    sw = _sw(args)
    doc = _target_doc(sw, args)
    before = sw_com.read_units(doc)
    out = {
        "ok": True,
        "op": "units",
        "doc": sw_com.doc_title(doc),
        "path": sw_com.doc_path(doc),
        "configuration": sw_com.doc_config(doc),
        "readOnly": spec is None,
        "changed": False,
        "before": before,
        "after": before,
        "units": before,
        "dirty": sw_com.is_dirty(doc),
    }
    if spec is None:
        return out
    res = sw_com.set_units(doc, spec)
    out.update({
        "changed": res["changed"],
        "before": res["before"],
        "after": res["after"],
        "units": res["after"],
        "dirty": res["dirty"],
        "requested": spec,
        "needsSave": bool(res["changed"]),
        "note": ("单位设置已修改并置脏；调用 save 落盘后持久化（SW 的单位接口本身不会自动置脏）。"
                 if res["changed"] else "请求的单位设置与当前一致，未改动。"),
    })
    return out


def _active_doc_brief(sw):
    doc = None
    try:
        doc = sw_com.active_doc_or_none(sw)
    except Exception:  # noqa: BLE001
        try:
            doc = getattr(sw, "ActiveDoc", None)
        except Exception:  # noqa: BLE001
            doc = None
    if doc is None:
        return {"title": None, "path": None}
    title = path = None
    try:
        title = sw_com.doc_title(doc)
    except Exception:  # noqa: BLE001
        pass
    try:
        path = sw_com.doc_path(doc)
    except Exception:  # noqa: BLE001
        pass
    return {"title": title, "path": path}


def _new_file_exists_error(sw, target, kind):
    cur = _active_doc_brief(sw)
    size = mtime = None
    try:
        st = os.stat(target)
        size = st.st_size
        mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))
    except Exception:  # noqa: BLE001
        pass
    err = sw_com.SwError(
        "FILE_EXISTS：%s 已存在；ACTIVE_DOC_UNCHANGED：未新建文档、未切换活动文档"
        "（当前活动文档：%s）。命名要唯一（版本件加 _v2，测试件换编号）；"
        "确要覆盖请显式传 overwrite=true（会先把旧文件备份到 backupPath 或同目录 .bak-时间戳），"
        "或先 close 并移走旧文件。脚本收到 new.ok=false 必须硬停，核对活动文档后再继续。"
        % (target, cur.get("title") or "<无>"))
    err.data = {
        "code": "ACTIVE_DOC_UNCHANGED",
        "precheck": "FILE_EXISTS",
        "target": target,
        "kind": kind,
        "exists": True,
        "existingSize": size,
        "existingMtime": mtime,
        "activeDocUnchanged": True,
        "activeDoc": cur.get("title"),
        "activeDocPath": cur.get("path"),
        "overwriteSupported": True,
        "suggestedActions": [
            "换唯一名字重试（版本件加 _v2，测试件换编号）",
            "确要覆盖旧文件：显式传 overwrite=true（默认自动备份到同目录 .bak-时间戳；也可传 backupPath 指定备份路径）",
            "或先关闭旧文档并移走/重命名旧文件，再 new",
            "脚本侧收到 new.ok=false 必须硬停，不得继续 build；先核对活动文档标题/路径",
        ],
    }
    return err


@op
def new(args):
    """新建文档。给了 name 就当场命名落盘，不留"零件N"这种没名字的壳。

    2026-12-16 起：**建件即命名**。文档列表里全是「零件N」时，关错一次就
    找不回来（当天一次 close 误关三个文档，就是这么撞上的）。
      new {name:"滚花螺母_v5"}                  → 存到 out 目录
      new {name:"滚花螺母_v5", dir:"C:\\Temp\\x"}      → 存到指定目录
    2026-12-31：目标文件已存在时先做路径预检，直接报 FILE_EXISTS +
    ACTIVE_DOC_UNCHANGED，不新建空壳、不切换活动文档；确要覆盖传 overwrite=true
    （旧文件先备份到 backupPath / 同目录 .bak-时间戳）。
    """
    _check_args(args, _NEW_ARGS, "new")
    sw = _sw(args)
    kind = str(args.get("type") or "part").strip().lower()
    name = _doc_name(args)

    if name:
        folder = _out_dir(args)
        target = _doc_target_path(name, folder, kind)
        overwrite = bool(args.get("overwrite", False))
        backup_arg = args.get("backupPath")
        if backup_arg is None:
            backup_arg = args.get("backup_path")
        if os.path.exists(target):
            if os.path.isdir(target):
                raise sw_com.SwError("FILE_EXISTS：目标路径是目录，不是可写的零件文件：%s；未新建文档。" % target)
            if not overwrite:
                raise _new_file_exists_error(sw, target, kind)
            backup_path = _backup_target_path(target, backup_arg)
            if os.path.abspath(backup_path) == os.path.abspath(target):
                raise sw_com.SwError("BAD_REQUEST：backupPath 不能与目标文件路径相同：%s；原文件未动、未新建文档。" % target)
            if os.path.exists(backup_path):
                raise sw_com.SwError(
                    "FILE_EXISTS：备份路径已存在 %s；原文件未动、未新建文档，请换 backupPath 或先移走备份。" % backup_path)
            try:
                import shutil
                os.makedirs(os.path.dirname(backup_path) or ".", exist_ok=True)
                shutil.move(target, backup_path)
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError(
                    "BACKUP_FAILED：无法把已存在文件移到备份路径 %s（%s: %s）；"
                    "原文件未动、未新建文档、活动文档未变。"
                    % (backup_path, type(exc).__name__, exc))
        else:
            backup_path = None
        try:
            res = sw_com.new_document(sw, kind=kind, template=str(args.get("template") or ""))
            out = _attach_name(sw, res, name, folder, kind=kind)
        except Exception:
            # 覆盖前已把旧文件移走：本次新建/落盘失败时尽力把旧文件还原回原位
            if backup_path and os.path.exists(backup_path) and not os.path.exists(target):
                try:
                    import shutil
                    shutil.move(backup_path, target)
                except Exception:  # noqa: BLE001
                    pass
            raise
        if backup_path:
            out["backupPath"] = backup_path
            out["overwritten"] = True
        _forget_binding(out.get("path") or "")
        return out

    # 护栏：agent 循环里反复调 new 会在 SW 里堆出一排"零件N"空壳，关都关不完。
    # 当前文档若正是同类型、未保存、无实体的空壳，直接复用；要强制新建传 force=true。
    if not bool(args.get("force", False)):
        want = {"part": sw_com.SW_DOC_PART,
                "assembly": sw_com.SW_DOC_ASSEMBLY,
                "drawing": sw_com.SW_DOC_DRAWING}.get(kind)
        cur = getattr(sw, "ActiveDoc", None)
        if (want is not None and cur is not None
                and not sw_com.doc_path(cur)
                and sw_com._doc_type(cur) == want
                and _solid_count(cur) == 0):
            sw_com._clear_selection(cur)
            return {
                "ok": True,
                "reused": True,
                "kind": kind,
                "title": sw_com.doc_title(cur),
                "path": "",
                "type": sw_com.DOC_TYPE_NAMES.get(want, "未知"),
                "untitled": True,
                "note": "复用当前空白文档；要强制再建一个传 force=true",
            }

    return sw_com.new_document(sw, kind=kind, template=str(args.get("template") or ""))

@op
def open(args):
    path = _abs_path(_need(args, "path"))
    if not os.path.isfile(path):
        raise sw_com.SwError("FILE_NOT_FOUND：文件不存在 %s" % path)

    ext = os.path.splitext(path)[1].lower()
    doc_type = {".sldprt": sw_com.SW_DOC_PART,
                ".sldasm": sw_com.SW_DOC_ASSEMBLY,
                ".slddrw": sw_com.SW_DOC_DRAWING}.get(ext)
    if doc_type is None:
        raise sw_com.SwError("BAD_REQUEST：只支持 .sldprt / .sldasm / .slddrw，收到 %s" % ext)

    sw = _sw(args)
    limit_raw = args.get("minFreeMemoryMb", 768)
    try:
        min_free = max(0, int(float(limit_raw)))
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：minFreeMemoryMb 必须是数字（单位 MB）")
    avail_mb = sw_com.system_available_mb()
    sw_mb = sw_com.sw_memory_mb()
    try:
        opened_n = len(sw_com.open_documents(sw) or [])
    except Exception:  # noqa: BLE001
        opened_n = None
    low_memory = avail_mb is not None and avail_mb < min_free
    memory_preflight = {
        "availableMb": avail_mb,
        "thresholdMb": min_free,
        "sldworksMb": sw_mb,
        "openDocuments": opened_n,
        "lowMemory": low_memory,
        "blocked": False,
    }
    if low_memory and not (_bool_arg(args, "force", False)
                           or _bool_arg(args, "ignoreMemoryCheck", False)):
        memory_preflight["blocked"] = True
        raise sw_com.SwError(
            "MEMORY_PRESSURE：系统可用物理内存仅 %d MB（低于阈值 %d MB），"
            "SolidWorks 当前占用 %s MB、已打开 %s 个文档；打开 %s 前请先 close "
            "不需要的文档释放内存再重试，或确认可继续后传 force=true 跳过预检"
            % (avail_mb, min_free, sw_mb if sw_mb is not None else "?",
               opened_n if opened_n is not None else "?", os.path.basename(path)))
    # 2026-12-13 改默认：原来是 readOnly=True，导致"另存完 → close → open"拿回
    # 只读文档，后续 build/save 全静默失败（三通管那次就撞上了）。改默认可写，
    # 真要只读请显式传 readOnly=true。
    readonly = bool(sw_com.arg(args, "readOnly", False))
    lightweight = bool(args.get("lightweight", False))
    # swOpenDocOptions_Silent=1, _ReadOnly=2, _LoadLightweight=32
    options = 1 | (2 if readonly else 0)
    if lightweight:
        options |= 32
    # OpenDoc6 的签名是 6 个参数：FileName, Type, Options, Configuration, Errors, Warnings。
    # 漏掉 Configuration 会让 pywin32 报 "非选择性的参数"(-2147352561)；Errors/Warnings
    # 在 gen_py 早期绑定下必须传普通 int 而不是 VARIANT（2026-12-13 修，同 focus_doc 根因）。
    memory_modal = []
    _mem_watch = None
    try:
        import sw_modal_watch
        _mem_watch = sw_modal_watch.MemoryWarningWatch(auto_click=True)
        _mem_watch.start()
    except Exception as exc:  # noqa: BLE001
        log("open 内存弹窗看门狗启动失败（不阻断打开）：%s" % exc)
        _mem_watch = None
    try:
        doc, err_code, warn_code = sw_com.open_document_by_path(sw, path, doc_type, options)
    finally:
        if _mem_watch is not None:
            try:
                _mem_watch.stop()
                memory_modal = list(_mem_watch.events)
            except Exception:  # noqa: BLE001
                pass

    if doc is None:
        raise sw_com.SwError(
            "OPEN_FAILED：SW 打不开 %s（错误码 %s，警告码 %s）"
            % (path, err_code, warn_code)
        )

    # OpenDoc6 对已打开的文档只返回、不激活——活动文档留在原地，
    # 后续 build/export 会静默打到别的文档上（调用方"open 就是切过去"的直觉）。
    # 2026-12-09 修：原来这里 `ActivateDoc3(doc, 0)` 参数形状不对（要 String Name
    # + byref Errors），静默失败，等于从没激活过。改走 sw_com._activate_doc。
    activated = sw_com._activate_doc(doc)

    out = {
        "ok": True,
        "op": "open",
        "path": path,
        "title": sw_com.doc_title(doc),
        "type": sw_com.DOC_TYPE_NAMES.get(doc_type, "未知"),
        "readOnly": readonly,
        "lightweight": lightweight,
        "activated": activated,
    }
    out["memoryPreflight"] = memory_preflight
    if memory_modal:
        out["memoryModal"] = memory_modal
    return out

@op
def close(args):
    """先保存、再关闭。关掉文档把内存还回去——唯一会减文档数的 op。

    默认姿势（2026-12-29 起）：**脏文档必须显式传 save**。save=true 先存盘再关；
    save=false 丢弃改动直接关；未传 save 的脏文档拒绝关闭并报 SAVE_REQUIRED，
    不再静默把未验证状态落盘。

    三步，任何一步失败就放弃关闭并报错（绝不"存不上也照关"）：
      1. dirty 判定（GetSaveFlag）
      2. 有路径 → Save2(0) 原地存；没路径（新建未命名）→ 需要路径另存
      3. 回读确认 GetSaveFlag 已转 False，再 CloseDoc

    参数：
      doc      关哪一个（标题或路径）。**要么点名，要么显式 all=true**，不接受
               "什么都不给就等于关全部"——那种默认动作太危险（见下）。
      all      true 才允许关掉归属簿里全部文档（已保存的也关）。
      untitled true 只关没落盘的（path 为空）——保守姿势。
      save     必须显式指定：true=有改动先保存再关；false=不存直接关（丢弃改动）。
               脏文档未传 save 时拒绝关闭并报 SAVE_REQUIRED，绝不静默落盘。
      saveAs   未命名文档的落盘路径。不传则自动存到 outDir。
      outDir   自动落盘目录，默认 $SW_FORGE_OUT_DIR 或 $SW_FORGE_WORK/out（可用环境变量/配置文件改）。
      force    关不是本桥建的文档时必须显式传 true。

    2026-12-16 硬化的两条（都是实撞出来的）：
      1. 参数名写错直接报错：`close {title:"零件6"}` 曾把 title 静默忽略，
         于是"没点名"→关掉全部 3 个文档（含不归它的活件）。
      2. 不点名且没 all=true → 报 NEED_TARGET 并列出当前文档，不再默默全关。
    """
    # 2026-12-24：title 是有意废弃的字段（曾被静默忽略，未点名时误关过全部文档），
    # 不做别名兼容；但要直接告诉调用方正确写法，避免 MCP/Agent 反复试错。
    if "title" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：close 用 doc 定位文档，不接受 title（历史上 title 被忽略并"
            "导致误关全部文档，已刻意拒绝）。请改传 doc=「文档标题或完整路径」。")
    if "delete" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：close 只关闭文档、不删除磁盘文件。清理测试件请用 "
            "dev_close {doc=「标题」, delete=true}（仅允许删测试目录内文件）；"
            "保留改动后关闭用 close {doc, save:true}，丢弃改动用 close {doc, save:false}。")
    if "discard" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：close 不接受 discard（discard 是内部关闭参数名，dev_close 也固定丢弃不保存、没有 save 参数）。"
            "丢弃改动请传 save:false，例如 close {doc:\"标题\", save:false}；保存后关闭请传 save:true。")
    _check_args(args, {"doc", "all", "untitled", "save", "saveAs", "outDir",
                       "force", "launch", "ignoreMissing", "ignore_missing"}, "close")
    ignore_missing = _bool_arg(args, "ignoreMissing", False) or _bool_arg(args, "ignore_missing", False)
    sw = _sw(args)
    _own_refresh(sw)

    before_mb = sw_com.sw_memory_mb()
    explicit_save = "save" in args
    want_save = bool(args.get("save")) if explicit_save else False
    targets = []

    if args.get("doc"):
        want = str(args["doc"]).strip().lower()
        for doc in sw_com.open_documents(sw):
            title = sw_com.doc_title(doc)
            path = sw_com.doc_path(doc)
            if want in (title.lower(), path.lower()) or os.path.basename(path).lower() == want:
                targets.append(doc)
        if not targets:
            if ignore_missing:
                return {
                    "ok": True,
                    "closed": [],
                    "skipped": 1,
                    "missing": str(args["doc"]),
                    "ignoredMissing": True,
                    "note": "文档 %r 未打开，按 ignoreMissing=true 跳过（不算失败）" % str(args["doc"]),
                    "memoryMb": {"before": before_mb, "after": sw_com.sw_memory_mb()},
                }
            raise sw_com.SwError("DOC_NOT_OPEN：没有打开名为 %r 的文档" % str(args["doc"]))
        # 显式点名才允许关不是本桥建的（仍然 require force，避免手滑）
        for doc in targets:
            if not _own_mine(sw, doc) and not bool(args.get("force", False)):
                raise sw_com.SwError(
                    "NOT_MINE：%r 不是本桥新建/打开的文档，不能自动关。"
                    "要关用户自己开的件，请让他手动关，或传 force=true 明确表示知道。"
                    % sw_com.doc_title(doc)
                )
    else:
        # 不点名就必须明说"关全部/只关未落盘"，否则报错并列出当前文档。
        only_untitled = bool(args.get("untitled", False))
        if not only_untitled and not bool(args.get("all", False)):
            opened = []
            for doc in sw_com.open_documents(sw):
                try:
                    opened.append(sw_com.doc_title(doc) or "(无标题)")
                except Exception:  # noqa: BLE001
                    continue
            raise sw_com.SwError(
                "NEED_TARGET：close 要指明关哪个——doc=<标题或路径>；"
                "真要关掉全部请显式 all=true。当前打开：%s"
                % ("、".join(opened) if opened else "（无）")
            )
        for doc in sw_com.open_documents(sw):
            if not _own_mine(sw, doc):
                continue
            if only_untitled and sw_com.doc_path(doc):
                continue
            targets.append(doc)

    if not targets:
        return {
            "ok": True,
            "closed": [],
            "skipped": 0,
            "note": "没有需要关的文档（本桥当前没有%s文档）"
                    % ("未命名的" if not args.get("all") else ""),
            "memoryMb": {"before": before_mb, "after": sw_com.sw_memory_mb()},
        }

    if not explicit_save:
        dirty_titles = []
        for doc in targets:
            try:
                if sw_com.is_dirty(doc):
                    dirty_titles.append(sw_com.doc_title(doc) or "(无标题)")
            except Exception:  # noqa: BLE001
                continue
        if dirty_titles:
            _hint_title = dirty_titles[0]
            raise sw_com.SwError(
                "SAVE_REQUIRED：close 不会对脏文档静默落盘（%s 有未保存改动）。"
                "要保存后关闭请显式传 save:true：close {doc:\"%s\", save:true}；"
                "要丢弃改动请传 save:false：close {doc:\"%s\", save:false}；"
                "非本桥创建的文档再加 force:true；仅清理测试目录测试件可用 dev_close {doc:\"%s\", delete:true}"
                "（dev_close 固定丢弃不保存，也没有 save 参数）。"
                % ("、".join(dirty_titles), _hint_title, _hint_title, _hint_title)
            )

    closed, failed = [], []
    for doc in targets:
        try:
            title_hint = sw_com.doc_title(doc)
        except Exception:  # noqa: BLE001
            title_hint = ""

        saved_info = {"saved": False, "savedPath": "", "error": ""}
        if want_save:
            saved_info = _save_before_close(sw, doc, args)
            if not saved_info["saved"]:
                # 存不上就不关：这是用户明确要的语义（保存了再关）。
                failed.append({
                    "title": title_hint,
                    "error": "没保存，所以没关：%s" % (saved_info["error"] or "未知原因"),
                })
                continue

        # 已经存过（脏标记为 False），关的时候不要再 SetSaveFlag 覆盖语义；
        # 只有显式 save=false 才走丢弃路径。
        discard = not want_save
        result = sw_com.close_document(sw, doc, discard=discard)
        if result["closed"]:
            # 用关闭那一刻现读的标题核对，不能用缓存的
            closed.append({
                "title": result["title"],
                "path": result["path"],
                "dirty": result["dirty"],
                "saved": saved_info["saved"],
                "savedPath": saved_info["savedPath"],
            })
            key = "untitled:" + result["title"]
            OWNED.pop(key, None)
            if result["path"]:
                OWNED.pop(os.path.normcase(os.path.abspath(result["path"])), None)
                _forget_binding(result["path"])
        else:
            failed.append({
                "title": title_hint,
                "error": result.get("error") or "未知原因",
            })

    # 核对：回读还开着的标题。SW 释放内存有 1~2 秒延迟，稍等再测。
    time.sleep(1.5)
    remaining = sw_com.open_titles(sw)
    # 关完立刻对账回写盘：`untitled:<标题>` 这种键留在账本里，下次 SW 复用同名
    # 新件就会被误认成"本桥建的"（标题键没路径兜底，会串）。
    try:
        _own_refresh(sw)
    except Exception:  # noqa: BLE001
        pass
    after_mb = sw_com.sw_memory_mb()
    freed = None
    if before_mb is not None and after_mb is not None:
        freed = before_mb - after_mb

    data = {
        "ok": not failed,
        "closed": closed,
        "failed": failed,
        "remaining": remaining,
        "memoryMb": {"before": before_mb, "after": after_mb, "freed": freed},
    }
    if failed:
        data["error"] = "有 %d 个文档没关掉（见 failed）" % len(failed)
    return data

@op
def census(args):
    """只读清点：文档预算守卫的现状面板。不出判定、不阻断。

    返回三个口径（total / blanks / unsaved）、空壳清单（标题加创建序号）、
    有实体未保存的清单、按类型分布，以及最近一次 op 的耗时——
    看 agent 是在空转还是在正常批量生产，比看错误码直观。
    """
    sw = _sw(args)
    data = _doc_census(sw, with_meta=True)
    data["lastOp"] = {
        "op": sw_forge_runtime.LAST_OP["op"],
        "durationMs": sw_forge_runtime.LAST_OP["duration_ms"],
    }
    return data

@op
def build(args):
    sw = _sw(args)
    doc = _target_doc(sw, args)
    steps = args.get("steps") or []
    result = sw_com.build(doc, steps, atomic=bool(args.get("atomic", True)))
    # sw_feature.build 用 {ok:false, error, failedStep, rolled_back, ...} 报告失败；
    # 不能把它当成功 data 交回桥层包装成外层 ok:true——调用方/日志/几何断言
    # 会误判建模成功，真实失败原因也被吞。转成 SwError 让外层透传 code/message，
    # 同时把完整失败报告留在 data 里供排查与回滚核对。
    if isinstance(result, dict) and result.get("ok") is False:
        text = str(result.get("error") or "BUILD_FAILED：建模步骤失败").strip()
        code, sep, message = text.partition("：")
        if not sep or not code.strip():
            text = "BUILD_FAILED：%s" % (message or text)
        err = sw_com.SwError(text)
        err.data = result
        raise err
    return result

@op
def doc_tree(args):
    """轻量读取当前文档的真实特征树（只走特征链，不做几何/拓扑诊断）。

    ForgeDock 的左侧特征树用它；和 inspect 分开是为了避免 inspect 的几何快照
    与拓扑自检拖慢界面刷新。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_DOC：没有活动文档")
    doc_type = sw_com._doc_type(doc)
    active = sw_com.active_doc_or_none(sw)
    title = sw_com.doc_title(doc)
    active_title = sw_com.doc_title(active) if active is not None else ""
    state = {"visited": 0, "visible": 0, "truncated": False}
    budget = 4000
    max_depth = 64

    def _value(obj, name, *call_args):
        return sw_com._value(obj, name, *call_args)

    def _suppressed(feat):
        try:
            return bool(_value(feat, "IsSuppressed"))
        except Exception:  # noqa: BLE001
            try:
                raw = _value(feat, "IsSuppressed2", 1, None)
                if isinstance(raw, (tuple, list)):
                    return bool(raw[0]) if raw else None
                return bool(raw)
            except Exception:  # noqa: BLE001
                return None

    def _node_key(feat, name, type_name):
        try:
            fid = int(_value(feat, "GetID"))
            return "id:%s" % fid, fid
        except Exception:  # noqa: BLE001
            return "nm:%s|%s" % (name, type_name), None

    skip_types = getattr(sw_com, "TREE_SKIP_TYPES", set())
    skip_types = set(skip_types) | {
        "ReferenceCoordinateSystem", "OriginProfileFeature", "Origin",
        "NotesAreaFtrFolder", "AnnotationViewFeat", "FtrFolder",
        "AmbientLight", "DirectionLight", "DirectionalLight",
        "SpotLight", "PointLight", "NativeConfigurationTableFeature",
    }

    def _feature_info(feat):
        try:
            name = str(_value(feat, "Name"))
        except Exception:  # noqa: BLE001
            name = "?"
        try:
            type_name = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            type_name = "?"
        key, fid = _node_key(feat, name, type_name)
        return key, name, type_name, fid

    def _sub_features(feat, limit: int = 120):
        """沿 GetNextSubFeature 读子特征链（不能用 GetNextFeature，会串到顶层）。"""
        try:
            sub = _value(feat, "GetFirstSubFeature")
        except Exception:  # noqa: BLE001
            sub = None
        seen_sub: set = set()
        count = 0
        while sub is not None and count < limit:
            count += 1
            try:
                skey, _, _, _ = _feature_info(sub)
            except Exception:  # noqa: BLE001
                break
            if skey in seen_sub:
                break
            seen_sub.add(skey)
            yield sub
            try:
                sub = _value(sub, "GetNextSubFeature")
            except Exception:  # noqa: BLE001
                break

    # 顶层链里同时会列出被吸收到特征底下的草图（例如“曲面-扫描1”的子特征“草图1”
    # 仍会出现在 FirstFeature/GetNextFeature 链里）。先收集所有被别的特征挂成
    # 子特征的 key，避免它们既作为顶层露出、又丢掉子层级。
    top_feats = []
    seen_top: set = set()
    try:
        feat = _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        feat = None
    while feat is not None and len(top_feats) < budget:
        key, _, _, _ = _feature_info(feat)
        if key in seen_top:
            break
        seen_top.add(key)
        top_feats.append(feat)
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break

    claimed: set = set()
    claim_seen: set = set()

    def collect_claimed(feat, depth: int = 0):
        if feat is None or depth > max_depth:
            return
        key, _, _, _ = _feature_info(feat)
        if key in claim_seen:
            return
        claim_seen.add(key)
        for sub in _sub_features(feat):
            skey, _, _, _ = _feature_info(sub)
            claimed.add(skey)
            collect_claimed(sub, depth + 1)

    for feat in top_feats:
        collect_claimed(feat)

    placed: set = set()

    def build_feature(feat, depth: int):
        if feat is None:
            return []
        if state["visited"] >= budget or depth > max_depth:
            state["truncated"] = True
            return []
        key, name, type_name, fid = _feature_info(feat)
        if key in placed:
            return []
        placed.add(key)
        state["visited"] += 1

        if type_name in skip_types:
            # 文件夹节点不展示，但里面的真实特征提上来
            out = []
            for sub in _sub_features(feat):
                out.extend(build_feature(sub, depth))
            return out

        children = []
        for sub in _sub_features(feat):
            children.extend(build_feature(sub, depth + 1))

        kind = "sketch" if "Profile" in type_name else "feature"
        node = {
            "key": key,
            "name": name,
            "type": type_name,
            "kind": kind,
            "suppressed": _suppressed(feat),
            "children": children,
        }
        if fid is not None:
            node["id"] = fid
        state["visible"] += 1
        return [node]

    nodes = []
    for feat in top_feats:
        key, _, _, _ = _feature_info(feat)
        if key in claimed:
            continue
        nodes.extend(build_feature(feat, 0))

    return {
        "ok": True,
        "title": title,
        "path": sw_com.doc_path(doc),
        "docType": sw_com.DOC_TYPE_NAMES.get(doc_type, "未知"),
        "active": bool(active_title and active_title == title),
        "nodes": nodes,
        "count": state["visible"],
        "truncated": bool(state["truncated"]),
        "readAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

_TREE_HYGIENE_LIMITS = {
    "customPlanes": 5,
    "sketches": 40,
    "orphanSketches": 0,
    "unusedReferenceGeometry": 0,
}


def _ref_child_count(doc, name):
    """查某个参考几何特征的下游子特征数；读不到返回 None（不拿 0 冒充未引用）。"""
    try:
        feat = doc.FeatureByName(name)
    except Exception:  # noqa: BLE001
        feat = None
    if feat is None:
        return None
    try:
        raw = sw_com._value(feat, "GetChildren")
    except Exception:  # noqa: BLE001
        return None
    if raw is None:
        return 0
    if isinstance(raw, (list, tuple)):
        return sum(1 for x in raw if x is not None)
    try:
        return len(list(raw))
    except TypeError:
        return 1


def _tree_hygiene(doc, feats, sketch_bounds=None, limits=None):
    """特征树/参考几何整洁度统计（只读，不删任何特征）。

    口径：前三个未压缩 RefPlane 视为 SW 默认基准面，其余算自定义；
    "被引用"= 该参考几何 GetChildren 非空（有下游草图/特征依赖）；
    孤草图直接取 sketchBounds.orphanSketches。
    """
    lim = dict(_TREE_HYGIENE_LIMITS)
    if isinstance(limits, dict):
        for k, v in limits.items():
            if k in lim and isinstance(v, (int, float)):
                lim[k] = int(v)
    planes, axes, other_refs = [], [], []
    sketch_count = 0
    for f in feats or []:
        if not isinstance(f, dict) or f.get("suppressed") is True:
            continue
        tp = f.get("type")
        nm = str(f.get("name") or "")
        if not nm:
            continue
        if tp == "RefPlane":
            planes.append(nm)
        elif tp == "RefAxis":
            axes.append(nm)
        elif tp in ("RefPoint", "RefCurve", "RefSurface"):
            other_refs.append(nm)
        elif tp == "ProfileFeature":
            sketch_count += 1
    defaults = planes[:3]
    custom = planes[3:]
    usage = {}
    for nm in custom + axes + other_refs:
        usage[nm] = _ref_child_count(doc, nm)
    unused = [n for n, c in usage.items() if c == 0]
    checked_custom = [n for n in custom if usage.get(n) is not None]
    referenced_custom = [n for n in checked_custom if (usage.get(n) or 0) > 0]
    reuse_rate = (round(len(referenced_custom) / len(checked_custom), 4)
                  if checked_custom else None)
    orphan_known = (isinstance(sketch_bounds, dict)
                    and sketch_bounds.get("readable") is not False
                    and "orphanSketches" in sketch_bounds)
    orphan_names = ([str(x) for x in (sketch_bounds.get("orphanSketches") or [])]
                    if orphan_known else [])
    orphan_count = len(orphan_names) if orphan_known else None
    warnings = []
    if len(custom) > lim["customPlanes"]:
        warnings.append(
            f"自定义基准面 {len(custom)} 个，超过阈值 {lim['customPlanes']}；"
            "优先 sketch_face 用实体面，其次复用已有基准面，确实无面可用时才新建并命名可读")
    if sketch_count > lim["sketches"]:
        warnings.append(f"草图 {sketch_count} 个，超过阈值 {lim['sketches']}；交付前清理未消耗草图")
    if orphan_count is not None and orphan_count > lim["orphanSketches"]:
        shown = ", ".join(orphan_names[:5])
        more = f" 等 {orphan_count} 个" if orphan_count > 5 else ""
        warnings.append(f"孤儿草图 {orphan_count} 个（未被子特征或孔表消耗）：{shown}{more}；"
                        "交付前用 sketch_cleanup 或 feat_delete 清理")
    if len(unused) > lim["unusedReferenceGeometry"]:
        shown = ", ".join(unused[:5])
        more = f" 等 {len(unused)} 个" if len(unused) > 5 else ""
        warnings.append(f"未被下游引用的参考几何 {len(unused)} 个：{shown}{more}；"
                        "建模时优先复用已有面，交付前可清理")
    # 2026-12-29 交付前树整洁门禁：除计数/告警外，给出结构化的“可立即清理 / 只能重建收敛”清单。
    # 已引用基准面挂在特征链上，禁止盲删（V4 这类留给整洁重建），未引用项才走清理。
    unreferenced_custom = [n for n in custom if usage.get(n) == 0]
    blocking_issues = []
    structural_issues = []
    cleanup_list = []
    if orphan_count is not None and orphan_count > lim["orphanSketches"]:
        blocking_issues.append({
            "code": "ORPHAN_SKETCHES",
            "severity": "blocking",
            "count": orphan_count,
            "limit": lim["orphanSketches"],
            "items": orphan_names,
            "action": "sketch_cleanup",
        })
        cleanup_list.append({
            "kind": "orphan_sketches",
            "op": "sketch_cleanup",
            "items": orphan_names,
            "suggestedParams": {"batchSize": 1},
            "note": "只删未被任何特征/孔表消耗的草图；分批执行并回读 orphanCount=0",
        })
    if len(unused) > lim["unusedReferenceGeometry"]:
        blocking_issues.append({
            "code": "UNUSED_REFERENCE_GEOMETRY",
            "severity": "blocking",
            "count": len(unused),
            "limit": lim["unusedReferenceGeometry"],
            "items": unused,
            "action": "feat_delete",
        })
        cleanup_list.append({
            "kind": "unused_reference_geometry",
            "op": "feat_delete",
            "items": unused,
            "note": "仅删确认无下游引用的基准面/轴/点/曲线；已引用项不在此列表，禁止盲删",
        })
    if len(custom) > lim["customPlanes"]:
        structural_issues.append({
            "code": "CUSTOM_PLANE_EXCESS",
            "severity": "structural",
            "count": len(custom),
            "limit": lim["customPlanes"],
            "items": custom,
            "referencedItems": referenced_custom,
            "unreferencedItems": unreferenced_custom,
            "action": "rebuild_reduce_planes",
        })
    if sketch_count > lim["sketches"]:
        structural_issues.append({
            "code": "SKETCH_EXCESS",
            "severity": "structural",
            "count": sketch_count,
            "limit": lim["sketches"],
            "excess": sketch_count - lim["sketches"],
            "action": "cleanup_or_rebuild_reduce_sketches",
        })
    issues = blocking_issues + structural_issues
    rebuild_required = bool(len(custom) > lim["customPlanes"] or sketch_count > lim["sketches"])
    return {
        "status": "warn" if warnings else "ok",
        "planeCount": len(planes),
        "defaultPlaneCount": len(defaults),
        "defaultPlanes": defaults,
        "customPlaneCount": len(custom),
        "customPlanes": custom,
        "customPlaneUsage": {n: usage.get(n) for n in custom},
        "axisCount": len(axes),
        "axes": axes,
        "otherReferenceGeometry": other_refs,
        "referenceGeometryCount": len(planes) + len(axes) + len(other_refs),
        "sketchCount": sketch_count,
        "orphanSketchCount": orphan_count,
        "orphanSketches": orphan_names,
        "unusedReferenceGeometry": unused,
        "unusedReferenceGeometryCount": len(unused),
        "referencedCustomPlanes": referenced_custom,
        "unreferencedCustomPlanes": unreferenced_custom,
        "customPlaneReferencedCount": len(referenced_custom),
        "customPlaneUsageCheckedCount": len(checked_custom),
        "customPlaneReuseRate": reuse_rate,
        "thresholds": lim,
        "warnings": warnings,
        "issues": issues,
        "blockingIssueCount": len(blocking_issues),
        "structuralIssueCount": len(structural_issues),
        "cleanupList": cleanup_list,
        "rebuildList": {
            "required": rebuild_required,
            "customPlaneExcess": max(0, len(custom) - lim["customPlanes"]),
            "sketchExcess": max(0, sketch_count - lim["sketches"]),
            "referencedCustomPlanes": referenced_custom,
            "unreferencedCustomPlanes": unreferenced_custom,
            "note": (
                "已引用基准面禁止盲删（会破坏下游草图/特征）；"
                "V4 这类全部已引用且仅面数/草图数超阈值的存量模型，保留现状并列入下一版整洁重建清单："
                "先草图后置/合并、优先 sketch_face 实体面与复用已有面，再重建收敛"
                if rebuild_required else ""
            ),
        },
    }


@op
def inspect(args):
    sw = _sw(args)
    doc = _target_doc(sw, args)
    doc_type = sw_com._doc_type(doc)
    data = {
        "ok": True,
        "doc": sw_com.doc_title(doc),
        "path": sw_com.doc_path(doc),
        "type": sw_com.DOC_TYPE_NAMES.get(doc_type, "未知"),
        # 同时报 activeDoc：doc 与 activeDoc 不一致就说明读的不是调用方以为的那件
        "activeDoc": sw_com.doc_title(sw_com.active_doc_or_none(sw)),
        # 只有零件能数实体；工程图/装配体给 None，别拿 -1 冒充
        "solidCount": _solid_count(doc) if doc_type == sw_com.SW_DOC_PART else None,
    }
    if doc_type == sw_com.SW_DOC_PART:
        try:
            import body_probe
            manifest = body_probe.body_manifest(doc)
            data["bodies"] = manifest.get("bodies") or []
            data["bodyCount"] = manifest.get("bodyCount")
            data["bodyOverlapPairs"] = manifest.get("overlapPairs") or []
        except Exception as exc:  # noqa: BLE001
            data["bodies"] = []
            data["bodyCount"] = None
            data["bodiesError"] = "%s: %s" % (type(exc).__name__, exc)
    # P1 摘要：单位/材质/配置/路径/更新信息（单项失败降级成 *Error）
    try:
        meta = sw_com.doc_summary(doc)
        for key in ("configuration", "configurations", "updateStamp", "dirty", "readOnly",
                    "fileMtime", "fileSize", "units", "material"):
            if key in meta:
                data[key] = meta[key]
        for key in ("titleError", "pathError", "configurationError", "configurationsError",
                    "updateStampError", "dirtyError", "readOnlyError", "fileInfoError",
                    "unitsError", "materialError"):
            if key in meta:
                data[key] = meta[key]
    except Exception as exc:  # noqa: BLE001
        data["metadataError"] = "%s: %s" % (type(exc).__name__, exc)
    timing: dict = {}
    try:
        t_snap = time.perf_counter()
        data.update(sw_com.geometry_snapshot(doc, include_inertia=True))
        timing["snapshotMs"] = round((time.perf_counter() - t_snap) * 1000, 1)
    except Exception as exc:  # noqa: BLE001
        log("geometry_snapshot 失败: %s" % exc)
        data["geometryError"] = str(exc)
    if doc_type == sw_com.SW_DOC_PART:
        # 2026-12-28：bbox 来源标注（solid_bodies 优先，GetPartBox 兜底）；旧口径单独留档。
        # 旧口径 GetPartBox 会把草图/基准面算进来（壳体_v4 被 16 张孤草图撑到 z=-87.5），
        # 只作诊断留档并显式标废弃，禁止参与交付验收尺寸。
        try:
            legacy_box = sw_com.part_box_mm(doc)
            if legacy_box is not None:
                legacy_box["deprecated"] = True
                legacy_box["useForAcceptance"] = False
                legacy_box["reason"] = "GetPartBox 含草图/基准面，仅诊断留档，不参与交付验收尺寸"
                data["partBoxLegacyMm"] = legacy_box
        except Exception as exc:  # noqa: BLE001
            data["partBoxLegacyError"] = str(exc)
        if _bool_arg(args, "sketches", True):
            try:
                t_sk = time.perf_counter()
                data["sketchBounds"] = sw_com.sketch_bounds(doc)
                timing["sketchBoundsMs"] = round((time.perf_counter() - t_sk) * 1000, 1)
            except Exception as exc:  # noqa: BLE001
                data["sketchBounds"] = {"readable": False, "count": 0, "sketches": [],
                                        "orphanSketches": [], "orphanSketchBounds": [],
                                        "error": "%s: %s" % (type(exc).__name__, exc)}
    if args.get("features", True):
        try:
            t_feat = time.perf_counter()
            feats = sw_com.list_features(doc)
            data["features"] = feats
            # 2026-12-21：`features` 是**顶层链**，文件夹/Origin/实体文件夹都在里面，
            # 拿 len() 当"特征数"会对不上账（前端盖 v1 报 68，其中 8 个是文件夹节点）。
            # 三个口径分开给，别再靠数数组长度下结论。
            data["treeNodeCount"] = len(feats)
            data["sketchCount"] = sum(1 for f in feats if f.get("type") == "ProfileFeature")
            # 文件夹的 TypeName2 是 FavoriteFolder / SolidBodyFolder / MaterialFolder…，
            # 没有统一的 "FtrFolder"，只能按后缀认。
            data["folderCount"] = sum(1 for f in feats
                                      if str(f.get("type") or "").endswith("Folder"))
            data["originCount"] = sum(1 for f in feats
                                      if f.get("type") in ("OriginProfileFeature", "Origin")
                                      or f.get("name") == "原点")
            data["suppressedCount"] = sum(1 for f in feats if f.get("suppressed") is True)
            data["modelingFeatureCount"] = (len(feats) - data["sketchCount"]
                                            - data["folderCount"] - data["originCount"])
            timing["featuresMs"] = round((time.perf_counter() - t_feat) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            data["featuresError"] = str(exc)
    if doc_type == sw_com.SW_DOC_PART and isinstance(data.get("features"), list):
        try:
            t_hyg = time.perf_counter()
            data["treeHygiene"] = _tree_hygiene(doc, data["features"],
                                                data.get("sketchBounds"))
            timing["treeHygieneMs"] = round((time.perf_counter() - t_hyg) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            data["treeHygiene"] = {"status": "error", "warnings": [],
                                   "error": "%s: %s" % (type(exc).__name__, exc)}
    # P6：异型孔巡检只读 HoleWzd 定义与孔位草图点；单项失败降级成 holesError。
    if doc_type == sw_com.SW_DOC_PART and _bool_arg(args, "holes", True):
        try:
            t_holes = time.perf_counter()
            holes = sw_com.hole_features(doc)
            data["holes"] = holes
            data["holeCount"] = len(holes)
            data["holePositionCount"] = sum(len(h.get("positions") or []) for h in holes)
            timing["holesMs"] = round((time.perf_counter() - t_holes) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            log("hole_features 失败: %s" % exc)
            data["holesError"] = str(exc)
    # T54：显式给期望孔清单时做孔位/相贯验收（只读；不给则保持旧回包不变）
    hole_expect_raw = None
    hole_expect_key = None
    for _k in ("holeExpectations", "hole_expectations", "expectedHoles", "expected_holes"):
        if _k in args and args.get(_k) not in (None, False, ""):
            hole_expect_raw = args.get(_k)
            hole_expect_key = _k
            break
    if doc_type == sw_com.SW_DOC_PART and hole_expect_raw is not None:
        try:
            import hole_acceptance
            t_ha = time.perf_counter()
            specs = hole_acceptance.normalize_specs(hole_expect_raw)
            obs = sw_com.hole_observations(doc, specs=specs)
            data["holeAcceptance"] = hole_acceptance.evaluate(specs, obs)
            timing["holeAcceptanceMs"] = round((time.perf_counter() - t_ha) * 1000.0, 1)
        except ValueError as exc:
            raise sw_com.SwError("BAD_REQUEST：%s 非法：%s" % (hole_expect_key, exc))
        except sw_com.SwError:
            raise
        except Exception as exc:  # noqa: BLE001
            log("hole_acceptance 失败: %s" % exc)
            data["holeAcceptance"] = {
                "schema": "sw-forge.hole-acceptance.v1",
                "ok": False, "pass": False, "total": 0, "accepted": 0,
                "holes": [], "warnings": [],
                "error": "%s: %s" % (type(exc).__name__, exc),
            }
    # 拓扑/回转体自检（R1，2026-12-16）：由最耗时的逐面遍历改为
    #   diag: "auto"(默认，面数 ≤ 150 且带 15s 时间预算；超时返回 partial)
    #         | "counts"/"count"/"topology"（只统计体/面/边/顶点数量，verify 快照默认）
    #         | "fast"/"quick"（5s 快查）
    #         | true/1/on/force（强制全量，不设默认时间预算）
    #         | false/0/off（跳过）
    # geometry_diag 自己还按「标题+路径+落盘指纹+特征树+体积」缓存完整结果。
    diag_arg = args.get("diag", "auto")
    diag_on = False
    diag_off = False
    diag_fast = False
    diag_counts = False
    if isinstance(diag_arg, bool):
        diag_on, diag_off = diag_arg, not diag_arg
    else:
        s = str(diag_arg or "auto").strip().lower()
        diag_on = s in ("1", "true", "yes", "on", "force")
        diag_off = s in ("0", "false", "no", "off", "none", "skip")
        diag_fast = s in ("fast", "quick", "budget")
        diag_counts = s in ("counts", "count", "topology", "topology_counts", "topocount")
    diag_budget = args.get("diagBudgetMs", args.get("diag_budget_ms"))
    if doc_type == sw_com.SW_DOC_PART and not diag_off:
        try:
            t_diag = time.perf_counter()
            data["geometry_diag"] = sw_com.geometry_diag(
                doc,
                force=diag_on,
                volume_mm3=data.get("volume_mm3"),
                features=data.get("features"),
                time_budget_ms=diag_budget,
                fast=diag_fast,
                count_only=diag_counts,
            )
            timing["diagMs"] = round((time.perf_counter() - t_diag) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            log("geometry_diag 失败: %s" % exc)
            data["geometryDiagError"] = str(exc)
    elif diag_off:
        data["geometry_diag"] = {"ok": False, "skipped": True, "reason": "diag=false（调用方跳过拓扑自检）"}
    # T19 切片 A（2026-12-29）：草图门禁三判据（完全定义 / 无 Fix / 有驱动尺寸）。
    # 与 T54 孔验收同口径——**不给 sketchGate/sketchGateMode 就不加字段、不改旧回包**。
    if doc_type == sw_com.SW_DOC_PART:
        raw_gate = args.get("sketchGate", args.get("sketch_gate"))
        if raw_gate is None:
            raw_gate = args.get("sketchGateMode", args.get("sketch_gate_mode"))
        try:
            gate_mode = sketch_gate.normalize_mode(raw_gate, default="off")
        except ValueError as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：%s" % exc)
        if gate_mode != "off":
            try:
                t_gate = time.perf_counter()
                health = sw_com.sketch_health(doc)
                data["sketchHealth"] = health
                data["sketchGate"] = sketch_gate.evaluate(health.get("sketches"), gate_mode)
                timing["sketchGateMs"] = round((time.perf_counter() - t_gate) * 1000, 1)
            except Exception as exc:  # noqa: BLE001
                log("sketch_gate 失败: %s" % exc)
                data["sketchGate"] = {"mode": gate_mode, "status": "error", "fail": False,
                                      "error": "%s: %s" % (type(exc).__name__, exc)}
    if timing:
        # 分阶段耗时：慢的时候先看这一段，别靠猜（2026-12-16 加）
        data["timing"] = timing
    return data

def _bool_arg(args, key, default=False):
    if not isinstance(args, dict) or key not in args or args.get(key) is None:
        return default
    value = args.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    raise sw_com.SwError("BAD_REQUEST：%s 必须是布尔值（true/false）" % key)


def _save_precheck(sw, doc, doc_ref):
    """保存前验证：复用 ops_delivery._take_snapshot（内部走 inspect），不另造检查链。

    只在显式 precheck=true 时运行；先重建一次，随后保存路径通过 rebuilt=True
    复用本次重建结果，避免同一次保存连跑两次 EditRebuild3。
    """
    result = {
        "ok": False,
        "docType": "",
        "surfaceOnly": False,
        "needsRebuild": None,
        "solidCount": None,
        "surfaceBodyCount": None,
        "volume_mm3": None,
        "featureErrorScan": None,
        "blockers": [],
        "warnings": [],
    }
    blockers = result["blockers"]

    rebuild_error = sw_com._ensure_rebuilt_before_save(doc)
    if rebuild_error:
        blockers.append(rebuild_error)
        return result
    try:
        import ops_delivery
        dom_type = sw_com._doc_type(doc)
        result["docType"] = sw_com.DOC_TYPE_NAMES.get(dom_type, "未知")
        snap = ops_delivery._take_snapshot(sw, doc_ref, doc, diag="skip")
    except Exception as exc:  # noqa: BLE001
        blockers.append("VERIFICATION_UNAVAILABLE：保存前检查失败（%s: %s）"
                        % (type(exc).__name__, exc))
        return result

    result["needsRebuild"] = snap.get("needsRebuild")
    if result["needsRebuild"] is True:
        blockers.append("REBUILD_PENDING：保存前重建后文档仍处于待重建状态")

    scan = snap.get("featureErrorScan") or {}
    result["featureErrorScan"] = scan
    if not scan.get("ok"):
        blockers.append("VERIFICATION_UNAVAILABLE：特征错误码扫描失败（%s）"
                        % (scan.get("error") or "未知原因"))
    elif scan.get("errors"):
        names = ", ".join("%s(%s)" % (r.get("name"), r.get("code"))
                          for r in scan["errors"][:6])
        blockers.append("FEATURE_ERRORS：%d 个特征有错误（%s）"
                        % (len(scan["errors"]), names))
    if scan.get("warnings"):
        result["warnings"].append("特征警告：%d 个（不阻断保存）" % len(scan["warnings"]))

    result["solidCount"] = snap.get("solidCount")
    result["surfaceBodyCount"] = snap.get("surfaceBodyCount")
    result["volume_mm3"] = snap.get("volume_mm3")
    if dom_type == sw_com.SW_DOC_PART:
        result["surfaceOnly"] = ops_delivery._surface_only(snap)
        solid = result["solidCount"]
        if not result["surfaceOnly"]:
            if not isinstance(solid, int) or isinstance(solid, bool) or solid <= 0:
                blockers.append("NO_VALID_SOLID：零件没有有效实体体，也没有曲面体"
                                if result["surfaceBodyCount"] in (0, None) else
                                "NO_VALID_SOLID：零件没有有效实体体")
            else:
                try:
                    vol = float(result["volume_mm3"])
                except (TypeError, ValueError):
                    vol = None
                if vol is None or not math.isfinite(vol) or vol <= 0:
                    blockers.append("NO_VALID_SOLID：零件体积不是有限正数（volume_mm3=%r）"
                                    % (result["volume_mm3"],))
    result["ok"] = not blockers
    return result


@op
def save(args):
    """没给 path：原地保存（Save2）。给了 path：另存（Extension.SaveAs）。

    precheck=true（或 strict=true）：保存前先重建并检查特征错误/实体/曲面/体积，
    不通过报 SAVE_PRECHECK_FAILED 且不写盘；默认关闭，保持高频迭代保存速度。

    rebuild=false：受控免重建，跳过 EditRebuild3，原地用 Save2(1) 静默保存；
    用于保存前重建会让齿轮配合/限位角度跳支路的稳定装配体，与 precheck 不兼容。

    verify=true（默认）：装配体保存前后做状态对账（配合数/名称/类型/引用、
    角度配合 D1、组件位姿）；重建或写盘导致任何一项变化即报 SAVE_STATE_CHANGED，
    未写盘则直接中止并恢复内存状态，已写盘则回滚原文件并恢复内存状态。
    verify_interference=true 时额外对比干涉基线（默认关闭，较慢）。

    saveReferenced=true（默认）：保存前先把当前打开且已修改的引用文档
    （工程图引用的零件/装配等）用 Save2(1) 静默保存，避免 Save2 弹
    「Component documents must be saved」模态框卡住；结果为脏掉的引用件清单
    或弹框处理记录（modalDialog）时，在回包 referencedSaved/modalDialog 返回。
    传 saveReferenced=false 可关闭预保存（仍由保存期间看门狗点 Save All 兜底）。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    path = str(args.get("path") or "").strip()
    precheck_on = _bool_arg(args, "precheck", False)
    if "strict" in args and "precheck" not in args:
        precheck_on = _bool_arg(args, "strict", False)
    rebuild_on = _bool_arg(args, "rebuild", True)
    verify_on = _bool_arg(args, "verify", True)
    verify_interference_on = _bool_arg(args, "verify_interference", False)
    if precheck_on and not rebuild_on:
        raise sw_com.SwError(
            "BAD_REQUEST：rebuild=false 与 precheck=true 不兼容（precheck 本身需要重建）")
    if verify_interference_on and not verify_on:
        raise sw_com.SwError("BAD_REQUEST：verify_interference=true 需要 verify=true")
    tol_raw = args.get("interference_tol_mm3")
    if tol_raw is None or tol_raw == "":
        interference_tol = ops_save_guard.INTERFERENCE_TOL_MM3
    else:
        try:
            interference_tol = float(tol_raw)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：interference_tol_mm3 必须是数字")
        if not math.isfinite(interference_tol) or interference_tol < 0:
            raise sw_com.SwError("BAD_REQUEST：interference_tol_mm3 必须是非负有限数值")

    motion_reset = None
    if _bool_arg(args, "resetMotionTime", True):
        try:
            if int(sw_com._doc_type(doc)) == sw_com.SW_DOC_ASSEMBLY:
                import ops_motion
                motion_reset = ops_motion.reset_active_motion_to_start(doc)
        except Exception as exc:  # noqa: BLE001
            log("save 前运动算例复位跳过（不阻断保存）：%s" % exc)

    referenced_result = None
    if _bool_arg(args, "saveReferenced", True):
        referenced_result = sw_com.save_dirty_referenced(sw, doc)
        if referenced_result.get("saved"):
            # 先落盘的脏引用件（与 SW 的 Save All 同语义），避免随后 Save2 弹模态框
            pass

    guard_before = None
    guard_active = False
    if verify_on:
        guard_before = ops_save_guard.capture(doc, with_interference=verify_interference_on)
        if guard_before.get("degraded"):
            raise sw_com.SwError(
                "SAVE_GUARD_UNAVAILABLE：装配体保存前状态对账抓取失败（%s）；"
                "可显式传 verify=false 跳过对账后再保存" % guard_before.get("error"))
        if guard_before.get("interferenceWanted") and \
                (guard_before.get("interference") or {}).get("error"):
            raise sw_com.SwError(
                "SAVE_GUARD_UNAVAILABLE：干涉基线检查失败（%s）；"
                "可传 verify_interference=false 或 verify=false 跳过"
                % guard_before["interference"]["error"])
        guard_active = bool(guard_before.get("active"))

    def begin_recovery(target_path):
        if not guard_active:
            return None
        info = ops_save_guard.backup_target(target_path)
        if not info.get("ok"):
            raise sw_com.SwError(
                "SAVE_GUARD_BACKUP_FAILED：%s；可显式传 verify=false 跳过保存状态对账"
                % info.get("error"))
        return info

    def fail_saved(recovery, message):
        if recovery:
            # 复用写盘后回滚路径：SW 仍占着原文件（WinError 32）时先关文档、
            # 轮询释放句柄、回滚备份，再重开恢复后的文件。
            rb = rollback_written_target(recovery)
            release = rb.get("release") or {}
            reopen_info = rb.get("reopen") or {}
            if not rb.get("ok"):
                message += "；原文件回滚失败：%s" % (rb.get("error") or rb.get("action"))
                if release.get("closed"):
                    message += "（SolidWorks 文档已关闭，需重新 open）"
            elif release.get("closed"):
                message += "；SolidWorks 占用原文件，已关闭文档并回滚恢复保存前文件"
                if reopen_info.get("opened"):
                    message += "，重开成功（%s）" % (reopen_info.get("title") or "")
                elif reopen_info:
                    message += "，但重开失败（%s），请手动 open" % (
                        reopen_info.get("error") or reopen_info.get("errCode") or "OPEN_FAILED")
            elif rb.get("action") != "nothing_to_rollback":
                message += "；已恢复保存前文件"
        raise sw_com.SwError(message)

    def cleanup_unused_backup(recovery):
        if recovery:
            ops_save_guard.commit_target(recovery)

    def rollback_written_target(recovery):
        """写盘后校验失败时回滚磁盘；SW 占着原文件时先关闭再回滚并重开。"""
        res = ops_save_guard.rollback_target(recovery)
        if res.get("ok"):
            return res
        target = str((recovery or {}).get("path") or sw_com.doc_path(doc) or "")
        if not target:
            return res
        first_err = res.get("error") or res.get("action") or "回滚失败"
        try:
            doc_type = int(sw_com._doc_type(doc))
        except Exception:  # noqa: BLE001
            doc_type = 0
        if doc_type not in (sw_com.SW_DOC_PART, sw_com.SW_DOC_ASSEMBLY,
                            sw_com.SW_DOC_DRAWING):
            doc_type = {".sldprt": sw_com.SW_DOC_PART,
                        ".sldasm": sw_com.SW_DOC_ASSEMBLY,
                        ".slddrw": sw_com.SW_DOC_DRAWING}.get(
                            os.path.splitext(target)[1].lower(), 0)
        closed = sw_com.close_document(sw, doc, discard=True)
        release = {"closed": bool(closed.get("closed")),
                   "title": closed.get("title") or "",
                   "dirty": closed.get("dirty"),
                   "error": closed.get("error") or ""}
        res["release"] = release
        if not release["closed"]:
            res["error"] = ("%s；尝试释放 SolidWorks 文件占用失败（%s）"
                            % (first_err, release.get("error") or "CloseDoc 未确认关闭"))
            return res
        # CloseDoc 返回后 Windows 句柄释放可能滞后，短轮询重试 os.replace/copy2。
        last = res
        for attempt in range(20):
            if attempt:
                time.sleep(0.25)
            last = ops_save_guard.rollback_target(recovery)
            if last.get("ok"):
                break
        last["release"] = release
        if not last.get("ok"):
            last["error"] = ("%s；已关闭文档但文件仍无法回滚（%s）"
                             % (first_err, last.get("error") or last.get("action")))
            return last
        if recovery.get("existed") and os.path.isfile(target):
            try:
                reopened, err_code, warn_code = sw_com.open_document_by_path(
                    sw, target, doc_type, 1)  # Silent，可写
                if reopened is not None:
                    activated = bool(sw_com._activate_doc(reopened))
                    last["reopen"] = {
                        "opened": True,
                        "title": sw_com.doc_title(reopened),
                        "errCode": err_code,
                        "warnCode": warn_code,
                        "activated": activated,
                    }
                    try:
                        _own_refresh(sw)
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    last["reopen"] = {
                        "opened": False,
                        "errCode": err_code,
                        "warnCode": warn_code,
                        "error": "OPEN_FAILED",
                    }
            except Exception as exc:  # noqa: BLE001
                last["reopen"] = {
                    "opened": False,
                    "error": "%s: %s" % (type(exc).__name__, exc),
                }
        return last

    def check_guard(stage, recovery, file_written):
        if not guard_active:
            return
        after_state = ops_save_guard.capture(doc, with_interference=verify_interference_on)
        if after_state.get("degraded"):
            cmp = {"ok": False,
                   "changes": {"guardError": after_state.get("error")},
                   "summary": "状态抓取失败：%s" % after_state.get("error")}
        else:
            cmp = ops_save_guard.compare(guard_before, after_state, interference_tol)
        if cmp["ok"]:
            return
        restore_res = ops_save_guard.restore(doc, guard_before)
        restored_state = ops_save_guard.capture(doc, with_interference=False)
        if restored_state.get("degraded"):
            recheck = {"ok": False,
                       "changes": {"guardError": restored_state.get("error")},
                       "summary": "恢复后状态抓取失败：%s" % restored_state.get("error")}
        else:
            recheck = ops_save_guard.compare(guard_before, restored_state, interference_tol,
                                         check_interference=False)
        restore_ok = bool(restore_res.get("ok")) and bool(recheck.get("ok"))
        if file_written and recovery:
            file_res = rollback_written_target(recovery)
        else:
            if recovery:
                cleanup = ops_save_guard.commit_target(recovery)
                file_res = {"ok": bool(cleanup.get("ok")), "action": "untouched"}
                if not cleanup.get("ok"):
                    file_res["backupCleanupError"] = cleanup.get("error")
            else:
                file_res = {"ok": True, "action": "untouched"}
        file_ok = bool(file_res.get("ok"))
        released = bool(file_res.get("release"))
        reopen_info = file_res.get("reopen") or {}
        reopen_failed = bool(reopen_info) and not reopen_info.get("opened")
        stage_label = "保存前重建" if stage == "rebuild" else "写盘"
        if stage == "rebuild":
            if restore_ok:
                tail = "已中止保存（未写盘），内存状态已恢复"
            else:
                tail = "已中止保存（未写盘），但内存状态恢复不完整；建议关闭不保存后重开磁盘文件"
        elif file_ok and restore_ok and not reopen_failed:
            tail = "已回滚磁盘文件并恢复内存状态"
            if released:
                tail += ("（原文件被 SolidWorks 占用，已关闭并重开恢复前文件；"
                         "后续写入若报 SW_INSTANCE_MISMATCH 请带 rebind_doc:true）")
        elif file_ok and not restore_ok and not reopen_failed:
            tail = "已回滚磁盘文件，但内存状态恢复不完整；建议关闭不保存后重开"
        elif file_ok and reopen_failed:
            tail = ("已回滚磁盘文件，但关闭后重开失败（%s）；请手动 open %s"
                    % (reopen_info.get("error") or "未知原因",
                       file_res.get("backup") or "该文件"))
        elif not file_ok and released:
            tail = ("已关闭当前文档，但磁盘回滚仍失败（%s）；请保留备份并人工恢复后再重开"
                    % (file_res.get("error") or file_res.get("action")))
        elif not file_ok and restore_ok:
            tail = "内存状态已恢复，但磁盘文件回滚失败（%s）" % (
                file_res.get("error") or file_res.get("action"))
        else:
            tail = "磁盘回滚和内存恢复均未完成，请人工检查（%s）" % (
                file_res.get("error") or file_res.get("action"))
        detail = cmp.get("summary") or "装配状态不一致"
        err = sw_com.SwError("SAVE_STATE_CHANGED：%s后%s；%s" % (stage_label, detail, tail))
        err.data = {
            "stage": stage,
            "changes": cmp.get("changes"),
            "summary": detail,
            "stateBefore": ops_save_guard.public_state(guard_before),
            "stateAfter": ops_save_guard.public_state(after_state),
            "restore": restore_res,
            "restoreVerified": restore_ok,
            "restoreDiff": recheck.get("changes"),
            "fileRollback": file_res,
            "saved": False,
        }
        raise err

    def run_precheck():
        if not precheck_on:
            return None
        doc_ref = str(args.get("doc") or "").strip() or sw_com.doc_title(doc)
        pre = _save_precheck(sw, doc, doc_ref)
        if not pre["ok"]:
            err = sw_com.SwError(
                "SAVE_PRECHECK_FAILED：保存前验证未通过：%s" % "；".join(pre["blockers"]))
            err.data = pre
            raise err
        return pre

    if not path:
        current = sw_com.doc_path(doc)
        if not current:
            raise sw_com.SwError(
                "BAD_REQUEST：这是新建还没命名过的文档，必须给 path 才能保存"
            )
        recovery = begin_recovery(current)
        precheck_result = None
        if precheck_on:
            try:
                precheck_result = run_precheck()
            except Exception:
                if guard_active:
                    ops_save_guard.restore(doc, guard_before)
                cleanup_unused_backup(recovery)
                raise
            check_guard("rebuild", recovery, file_written=False)
            # Save2 返回的是错误码不是布尔：0 才是成功。用 bool() 判断会把成功
            # 当成失败（0.3.0 的老 bug），这里走带回读的封装。
            result = sw_com.save_in_place(doc, rebuilt=True)
        elif not rebuild_on:
            result = sw_com.save_in_place_no_rebuild(doc)
        elif guard_active:
            rebuild_error = sw_com._ensure_rebuilt_before_save(doc)
            if rebuild_error:
                cleanup_unused_backup(recovery)
                raise sw_com.SwError(
                    "SAVE_FAILED：SW 拒绝保存 %s（%s）" % (current, rebuild_error))
            check_guard("rebuild", recovery, file_written=False)
            result = sw_com.save_in_place(doc, rebuilt=True)
        else:
            result = sw_com.save_in_place(doc, rebuilt=False)
        if not result["ok"]:
            fail_saved(recovery, "SAVE_FAILED：SW 拒绝保存 %s（%s）" % (current, result["error"]))
        check_guard("save", recovery, file_written=True)
        cleanup_warning = ""
        if recovery:
            cleanup = ops_save_guard.commit_target(recovery)
            if not cleanup.get("ok"):
                cleanup_warning = "保存状态校验备份清理失败：%s" % cleanup.get("error")
        out = {"ok": True, "path": current, "bytes": os.path.getsize(current),
               "ms": result.get("ms")}
        out["receipt"] = _receipt(current, _want_hash(args))
        if precheck_result is not None:
            out["precheck"] = precheck_result
        if not rebuild_on:
            out["rebuildSkipped"] = True
        if guard_active:
            out["guard"] = ops_save_guard.summary(guard_before)
        if cleanup_warning:
            out["warning"] = cleanup_warning
        if result.get("slow"):
            out["slow"] = True
            out["hint"] = result.get("hint")
        if result.get("modalDialog"):
            out["modalDialog"] = result.get("modalDialog")
        if referenced_result and (referenced_result.get("saved") or referenced_result.get("errors")):
            out["referencedSaved"] = referenced_result
        if motion_reset is not None:
            out["motionReset"] = motion_reset
        return out

    target = _abs_path(path)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    if os.path.exists(target) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % target)
    # R6：覆盖一个"被别的进程占着"的旧文件，SaveAs 会静默失败并把调用方挂到长尾。
    # 提前探一次锁；目标就是本文档自己的路径时跳过（SW 自己持有句柄属正常）。
    if os.path.exists(target):
        mine = os.path.normcase(os.path.abspath(sw_com.doc_path(doc) or "x"))
        if os.path.normcase(target) != mine and _file_locked(target):
            raise sw_com.SwError(
                "FILE_LOCKED：目标 %s 正被别的进程占用（常见是 SW 打开过同名文件、"
                "句柄没释放）。换一个文件名，或先关掉占用它的程序；"
                "别用 overwrite 反复试——SaveAs 在这种状态下只回「错误 None」" % target
            )
    recovery = begin_recovery(target)
    precheck_result = None
    if precheck_on:
        try:
            precheck_result = run_precheck()
        except Exception:
            if guard_active:
                ops_save_guard.restore(doc, guard_before)
            cleanup_unused_backup(recovery)
            raise
        check_guard("rebuild", recovery, file_written=False)
        result = _extension_save_as(doc, target, rebuilt=True)
    elif not rebuild_on:
        # rebuilt=True 只表示“调用方已确认不再重建”，这里等价于受控免重建另存。
        result = _extension_save_as(doc, target, rebuilt=True)
    elif guard_active:
        rebuild_error = sw_com._ensure_rebuilt_before_save(doc)
        if rebuild_error:
            cleanup_unused_backup(recovery)
            raise sw_com.SwError(
                "SAVE_FAILED：另存失败 %s（%s）" % (target, rebuild_error))
        check_guard("rebuild", recovery, file_written=False)
        result = _extension_save_as(doc, target, rebuilt=True)
    else:
        result = _extension_save_as(doc, target, rebuilt=False)
    if not result["ok"]:
        hint = ""
        # 2026-12-14 实测：目标文件曾被 SW 打开过、关闭后句柄仍被 SLDWORKS.exe 占着，
        # SaveAs 只回「错误 None / 警告 None」，看不出是文件锁。这里补一句。
        if os.path.exists(target):
            hint = ("；目标已存在且可能仍被 SW 占用（关闭过的文档句柄不会立刻释放），"
                    "重启 SW 或换新文件名再存")
        fail_saved(recovery,
                   "SAVE_FAILED：另存失败 %s（错误 %s / 警告 %s）%s"
                   % (target, result.get("errors"), result.get("warnings"), hint))
    check_guard("save", recovery, file_written=True)
    cleanup_warning = ""
    if recovery:
        cleanup = ops_save_guard.commit_target(recovery)
        if not cleanup.get("ok"):
            cleanup_warning = "保存状态校验备份清理失败：%s" % cleanup.get("error")
    out = {"ok": True, "path": target, "bytes": result["bytes"],
           "receipt": _receipt(target, _want_hash(args))}
    if precheck_result is not None:
        out["precheck"] = precheck_result
    if not rebuild_on:
        out["rebuildSkipped"] = True
    if guard_active:
        out["guard"] = ops_save_guard.summary(guard_before)
    if cleanup_warning:
        out["warning"] = cleanup_warning
    if result.get("modalDialog"):
        out["modalDialog"] = result.get("modalDialog")
    if referenced_result and (referenced_result.get("saved") or referenced_result.get("errors")):
        out["referencedSaved"] = referenced_result
    if motion_reset is not None:
        out["motionReset"] = motion_reset
    return out

@op
def export(args):
    """导出单个/批量文件与 Pack&Go：STL/STEP/IGES/Parasolid/ACIS/PDF/DXF/DWG/eDrawings/图片/原生副本。"""
    mode = export_pack.detect_mode(args or {})
    if mode == "batch":
        return export_pack.batch_export(args or {}, _sw)
    if mode == "pack_and_go":
        return export_pack.pack_and_go_op(args or {}, _sw, _target_doc)
    path = _abs_path(_need(args, "path"))
    ext = export_pack.normalize_export_extension(os.path.splitext(path)[1])
    quality = export_pack.parse_stl_quality(args)
    sheets = export_pack.parse_pdf_sheets(args.get("sheets"))
    export_pack.validate_single_options(ext, quality, sheets)
    sw = _sw(args)
    doc = _target_doc(sw, args)
    return export_pack.export_single_doc(
        sw, doc, path, ext,
        overwrite=bool(args.get("overwrite", False)),
        quality=quality, sheets=sheets, want_hash=_want_hash(args))

def _drawing_search_dirs(args, save_path):
    """出图找模型的搜索目录：save 目录 → 显式 modelDirs → 工作区 out/tests → cwd。"""
    dirs = []
    if save_path:
        dirs.append(os.path.dirname(save_path))
    extra = args.get("modelDirs", args.get("model_dirs"))
    if isinstance(extra, str):
        extra = [x for x in extra.replace("，", ",").split(",") if x.strip()]
    if isinstance(extra, (list, tuple)):
        dirs.extend(str(x).strip() for x in extra if str(x).strip())
    for fn in (_out_dir, _tests_dir):
        try:
            dirs.append(fn(args))
        except Exception:  # noqa: BLE001 —— 配置缺失时退回 cwd，不影响出图
            continue
    dirs.append(os.getcwd())
    seen, out = set(), []
    for d in dirs:
        try:
            key = os.path.normcase(os.path.abspath(d))
        except Exception:  # noqa: BLE001
            continue
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def _find_open_doc_by_name(sw, name):
    """按文件名/文档标题在已打开文档里找模型（不区分大小写，忽略扩展名）。"""
    want = os.path.normcase(os.path.basename(str(name).strip().strip("\"'")))
    stem = os.path.splitext(want)[0]
    for doc in sw_com.open_documents(sw) or []:
        try:
            path = str(sw_com.doc_path(doc) or "").strip()
            title = str(sw_com.doc_title(doc) or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if path and os.path.normcase(os.path.basename(path)) == want:
            return os.path.abspath(path)
        if title and os.path.normcase(title) in (want, stem) and path:
            return os.path.abspath(path)
    return None


def _resolve_drawing_model(sw, args, save_path):
    """T45：model 先按"已打开文档 → 绝对路径 → 候选路径"解析。

    现场 ``model`` 传文档名 ``3D18-H04_v1`` 时，旧实现直接当相对路径拼在桥进程
    cwd（=packages/core/py）下，报 ``NO_FILE`` 还把这个包目录路径显示给用户，
    看起来像"工具跑去包目录找模型"。现在改为：
      1. 已打开文档里同名 / 同标题的（用户常常刚建完就在内存里没存盘）；
      2. 原样绝对路径 / 补 .SLDPRT|.SLDASM；
      3. save 目录、modelDirs、工作区 out/tests、cwd 下按同名找；
    都找不到时报 ``NO_FILE`` 并回列**实际尝试过的候选**，提示直接给全路径。
    """
    raw = str(args.get("model") or "").strip()
    if not raw:
        doc = _target_doc(sw, args)
        path = str(sw_com._value(doc, "GetPathName") or "").strip()
        if not path:
            raise sw_com.SwError(
                "MODEL_NOT_SAVED：当前文档还没存盘，工程图要从磁盘读模型。"
                "先 save（给 path 另存）再出图。")
        return os.path.abspath(path)

    opened = _find_open_doc_by_name(sw, raw)
    if opened:
        return opened

    dirs = _drawing_search_dirs(args, save_path)
    candidates = drawing_params.model_candidates(raw, dirs)
    found = drawing_params.pick_existing(candidates)
    if found:
        return found
    tried = candidates[:8]
    raise sw_com.SwError(
        "NO_FILE：找不到模型 %r；已尝试 %s%s。请传模型全路径（如 "
        "C:/Temp/sw-forge/work/out/xxx.SLDPRT），或用 modelDirs 指定搜索目录。"
        % (raw, "、".join(tried), " 等" if len(candidates) > len(tried) else ""))


def _parse_drawing_scale(value):
    """解析工程图比例：支持数值（0.5）或图纸比例字符串（"1:2" / "2:1"）。

    实现在 ``drawing_params.parse_scale``（与 drawing_title 共用），这里只把
    纯规则的异常转成 BAD_REQUEST 回包码。
    """
    try:
        return drawing_params.parse_scale(value)
    except drawing_params.DrawingParamError as exc:
        raise sw_com.SwError("BAD_REQUEST：%s" % exc)


def _close_blocked_drawing(sw, title):
    """丢掉一张"被布局守卫拦下、没存盘"的脏图纸（T41 自动切幅前清理）。

    按标题在已打开文档里找，只认路径为空的未存盘文档，走
    ``close_document(discard=True)``（SetSaveFlag + CloseDoc，实测无确认框）。
    """
    want = str(title or "").strip()
    if not want:
        return {"closed": False, "error": "拿不到图纸标题"}
    for doc in sw_com.open_documents(sw) or []:
        try:
            cur = str(sw_com.doc_title(doc) or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if cur != want:
            continue
        info = sw_com.close_document(sw, doc, discard=True)
        return {"closed": bool(info.get("closed")), "title": info.get("title"),
                "path": info.get("path"), "error": info.get("error") or ""}
    return {"closed": False, "error": "没在已打开文档里找到 %r" % want}


def _auto_switch_target(blocked, paper, scale):
    """T41：算自动切幅目标（纯规则在 ``drawing_params.auto_switch_target``）。"""
    return drawing_params.auto_switch_target(blocked, paper, scale)


@op
def drawing(args):
    """出工程图：把磁盘上的零件/装配投影成标准视图，放进一张新图纸。

    args:
      model: 模型文件全路径 / 已打开文档名 / 相对文件名（T45 起按"已打开文档 →
             绝对路径 → save 目录/modelDirs/工作区 out|tests/cwd"依次解析）；
             完全不给就取目标文档自己的磁盘路径（没存盘直接报 MODEL_NOT_SAVED）
      modelDirs: 可选，额外的模型搜索目录（字符串或数组），只在 model 不是绝对路径时用
      views: 视图列表，默认 ["front","top","right","iso"]；
             可选 front/back/left/right/top/bottom/iso/dimetric/trimetric/current，
             也认中文别名 前视/后视/左视/右视/上视(俯视)/下视(仰视)/等轴测/二等轴测/
             三等轴测/当前模型视图（大小写、前导 "*" 都不敏感）
      paper: a4（默认）/a4p/a3/a2/a1/a0，或 .drwdot 全路径
      layout: {"front":[x_mm,y_mm], ...} 覆盖自动落位；也可以 {"spots":{...}} 形式。
              不传时默认自动布局（按真实轮廓对齐并避开右下标题栏）；显式传 layout 则
              按传入坐标落位，仍保留越界推回兜底。
      autoLayout: 默认 true（仅 layout 未传时）；传 false 可退回旧默认落位+越界推回。
      layoutPolicy: 写盘策略，默认 block —— 自动布局超限或压标题栏时**不落盘**，
              回 DRAWING_LAYOUT_OVERFLOW + 换幅面/降比例建议（需给 save 才生效）；
              suggest=照旧写盘只回建议；allow=不判定（2026-12 之前的行为）。
      allowLayoutOverflow: 等价 layoutPolicy="allow" 的简写开关。
      autoSwitchPaper: 默认 false；true 时若被 layoutPolicy=block 拦下，丢掉这张没
              存盘的脏图纸，按建议幅面（如 A3→A2）和/或建议比例重出一次（最多一次），
              回包带 `autoSwitchPaper` 记录；显式传 layout 坐标时不生效。
      layoutMarginMm / gapMm: 自动布局安全边（默认 10 mm）/ 视图间距（默认 12 mm）
      autoAnnotate: 默认 false；true 出图后直接导入模型尺寸（模型项目）。
      annotateTypes: 自动标注类型位掩码，默认 32768=仅已标记尺寸；8=全部尺寸。
      markModel: autoAnnotate=true 时是否先补 MarkedForDrawing，默认 true。
      eliminateDuplicates: 自动标注去重，默认 true。
      save: 图纸另存路径（可选；不给我就只留在内存里，由调用方决定存或关）
      scale: 视图比例，默认 1.0（1:1）；支持数值（0.5）或图纸比例字符串
             （"1:2"、"2:1"，图面:实物）。模板默认会给 2:1，六十字的件直接顶到图框边
      name/title、code、material: 可选，出图时直接写标题栏（gb 模板真实字段名），
              并回读验证图面标题栏注释是否已从占位文字变成真实内容。

    视图候选链在 sw_com.DRAWING_VIEW_NAMES（中文 `*前视` 优先）；op 层已把英文键/
    中文别名统一归一成英文键再下传，`attempts` 会把每次尝试和耗时都吐出来，便于排查。
    出完图仍是**脏文档**：要么 save，要么 close({"doc":...,"save":false})。

    T41：自动布局超限或与标题栏重叠时，`autoLayout` 会带 `requiredContentMm`、
    `paperSuggestion`（如 A3→A2）、`scaleSuggestion`（如 1:1→1:2）与 `messages`，
    顶层另有 `layoutAdvice` 汇总；layoutPolicy=block（默认）时这一判定发生在**存盘
    之前**，直接回 DRAWING_LAYOUT_OVERFLOW（data 里带同一套建议），不写出废图。
    """
    sw = _sw(args)
    save_path = args.get("save")
    if save_path:
        save_path = _abs_path(save_path)
    try:
        layout_policy = drawing_params.parse_layout_policy(
            args.get("layoutPolicy", args.get("layout_policy")))
        views = drawing_params.normalize_views(args.get("views"))
    except drawing_params.DrawingParamError as exc:
        raise sw_com.SwError("BAD_REQUEST：%s" % exc)
    if args.get("allowLayoutOverflow") or args.get("allow_layout_overflow"):
        layout_policy = "allow"
    # T41：自动切幅/降比例只在"纯自动布局"下有意义——用户显式给了 layout 坐标时，
    # 换幅面后那些坐标就不再成立，索性不自动换，按原策略阻断并回建议。
    _auto_paper_raw = args.get("autoSwitchPaper", args.get("auto_switch_paper"))
    if _auto_paper_raw is None:
        # 2026-12-29 版式预检默认：多视图纯自动布局时，若 A4 等幅面放不下/压
        # 标题栏，直接按建议自动升幅或降比例重出一次（原来必须显式开）。
        auto_paper = bool(len(views) > 1 and not args.get("layout"))
    else:
        auto_paper = bool(_auto_paper_raw)
    if args.get("layout"):
        auto_paper = False
    model = _resolve_drawing_model(sw, args, save_path)
    paper = str(args.get("paper") or "a4")
    auto_layout = args.get("autoLayout")
    if auto_layout is None:
        auto_layout = args.get("auto_layout")
    auto_annotate = bool(args.get("autoAnnotate", args.get("auto_annotate", False)))

    def _guard(report, paper_mm, sheet_scale):
        # 存盘前的最后一道判定：只有真给 save 才有"写前"意义，纯内存出图不拦。
        if not save_path or layout_policy != "block":
            return None
        return drawing_params.guard_verdict(
            {"paperMm": list(paper_mm) if paper_mm else None,
             "sheetScale": sheet_scale,
             "autoLayout": report},
            policy=layout_policy)

    current_scale = _parse_drawing_scale(args.get("scale"))

    def _build(paper_key, sheet_scale):
        return sw_com.drawing_from_model(
            sw, model, views=views, paper=paper_key,
            layout=args.get("layout"), save_path=save_path,
            saver=_extension_save_as,
            # 不传 scale 时用 1:1（不是 None）——传 None 会让"压回 1:1"那段整段跳过，
            # 视图就会停在模板默认的 2:1 上（踩过一次：出图全是放大的）。
            scale=sheet_scale,
            title=(args.get("title") if args.get("title") not in (None, "")
                   else args.get("name")),
            code=args.get("code"),
            material=args.get("material"),
            auto_layout=auto_layout,
            layout_margin_mm=float(args.get(
                "layoutMarginMm", args.get("layout_margin_mm", 10.0))),
            layout_gap_mm=float(args.get("gapMm", args.get("gap_mm", 12.0))),
            auto_annotate=auto_annotate,
            annotate_types=int(args.get(
                "annotateTypes", args.get("annotate_types", 32768))),
            mark_model=bool(args.get("markModel", args.get("mark_model", True))),
            eliminate_duplicates=bool(args.get(
                "eliminateDuplicates", args.get("eliminate_duplicates", True))),
            layout_guard=_guard,
        )

    result = _build(paper, current_scale)
    # T41：布局超限/标题栏碰撞时给可执行建议，写回 autoLayout 顶层便于直接消费。
    try:
        advice = drawing_layout_fit.advise_drawing_result(result)
    except Exception as exc:  # noqa: BLE001 —— 建议失败不能反过来打断出图回包
        advice = {"status": "error",
                  "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
    if advice is not None:
        layout = result.get("autoLayout")
        if isinstance(layout, dict):
            layout["requiredContentMm"] = advice.get("requiredContentMm")
            layout["paperSuggestion"] = advice.get("paperSuggestion")
            layout["scaleSuggestion"] = advice.get("scaleSuggestion")
            layout["fitAdvice"] = advice
        result["layoutAdvice"] = advice
    # T41 写前阻断：drawing_from_model 在存盘前回调 _guard，命中就把"没存盘"的
    # 出图结果退回来（saved=None、layoutBlocked 带建议），这里改成失败回包，
    # 让模型先改 paper/scale 再出图，避免磁盘上落一张挤成一团的废图。
    blocked = result.get("layoutBlocked")
    switched = None
    if auto_paper:
        # T41 自动切幅/降比例：按建议丢掉这张没存盘的脏图纸，用建议幅面+比例重出一次。
        switched = _auto_switch_target(blocked, paper, current_scale)
    if switched:
        try:
            gone = _close_blocked_drawing(sw, result.get("drawing") or "")
        except Exception as exc:  # noqa: BLE001 —— 关不掉也照着重出，顶多多一张脏文档
            gone = {"closed": False,
                    "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
        switched["discarded"] = gone
        result = _build(switched["to"]["paper"], switched["to"]["scale"])
        try:
            advice2 = drawing_layout_fit.advise_drawing_result(result)
        except Exception as exc:  # noqa: BLE001
            advice2 = {"status": "error",
                       "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
        if advice2 is not None:
            layout = result.get("autoLayout")
            if isinstance(layout, dict):
                layout["requiredContentMm"] = advice2.get("requiredContentMm")
                layout["paperSuggestion"] = advice2.get("paperSuggestion")
                layout["scaleSuggestion"] = advice2.get("scaleSuggestion")
                layout["fitAdvice"] = advice2
            result["layoutAdvice"] = advice2
        result["autoSwitchPaper"] = switched
        blocked = result.get("layoutBlocked")
    if isinstance(blocked, dict) and blocked.get("blocked"):
        err = sw_com.SwError(
            "DRAWING_LAYOUT_OVERFLOW：%s；本次**未写盘**（图纸仍在内存，脏文档）。%s"
            % ("；".join(str(x) for x in (blocked.get("messages") or [])
                        if x) or "自动布局超限",
               blocked.get("hint") or ""))
        err.data = {
            "layoutBlocked": True,
            "paperSuggestion": blocked.get("paperSuggestion"),
            "scaleSuggestion": blocked.get("scaleSuggestion"),
            "requiredContentMm": blocked.get("requiredContentMm"),
            "availableMm": blocked.get("availableMm"),
            "layoutAdvice": blocked.get("advice"),
            "drawing": result.get("drawing"),
            "model": result.get("model"),
            "paperMm": result.get("paperMm"),
            "saved": result.get("saved"),
        }
        if switched:
            # 已经自动切过一次仍不合：把换幅记录一起带回去，别让调用方以为没试过。
            err.data["autoSwitchPaper"] = switched
        raise err
    return result


# ---------------------------------------------------------------- P10 永久删文档

_NATIVE_DOC_EXTS = (".sldprt", ".sldasm", ".slddrw")


def _norm_win_path(path):
    return os.path.normcase(os.path.abspath(path))


@op
def doc_delete(args):
    """永久删除已保存的 SolidWorks 原生文档（P10 清理闭环，不可恢复）。

    args:
      path     : 绝对路径（优先）；也可用 doc 标题/路径
      doc      : 打开的文档标题/路径；SW 在跑时可按标题解析到已保存路径
      confirm  : 必须严格为 true；缺省/false/字符串都拒绝（先向用户确认再调用）
      close    : true 时允许关闭已打开且已保存（非脏）的目标文档后再删；默认 false，
                 目标仍打开就拒绝（提示先 close/save 再删）
      dry_run  : true 只做门控与预检，不删除文件（仍要求 confirm=true）

    安全边界：只删 .sldprt/.sldasm/.slddrw；拒绝脏文档/未保存文档/文件锁/非目标类型；
    关闭后回读确认已关，再删盘并核对文件确实消失。删前把 sha256/size 回执带回。
    """
    args = args or {}
    if args.get("confirm") is not True:
        preview = {
            "required": "confirm=true",
            "note": "永久删除不可恢复：请先向用户确认，再显式传 confirm=true。",
            "path": str(args.get("path") or ""),
            "doc": str(args.get("doc") or ""),
        }
        err = sw_com.SwError(
            "CONFIRM_REQUIRED：永久删除建模文档必须显式传 confirm=true（布尔值），调用前先向用户确认")
        err.data = preview
        raise err

    doc_ref = str(args.get("doc") or "").strip()
    path_ref = str(args.get("path") or "").strip()
    if not doc_ref and not path_ref:
        raise sw_com.SwError("BAD_REQUEST：doc_delete 必须给 path 或 doc")

    running = False
    sw = None
    opened = []
    st = sw_com.get_status()
    running = bool(getattr(st, "running", False))
    if running:
        try:
            sw = sw_com.connect()
            opened = list(sw_com.open_documents(sw) or [])
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "DOC_DELETE_UNAVAILABLE：SolidWorks 在运行但读取打开文档失败（%s）；"
                "无法确认目标未打开，保守拒绝删除" % exc) from exc

    def _info(doc):
        try:
            return str(sw_com.doc_title(doc) or ""), str(sw_com.doc_path(doc) or "")
        except Exception:  # noqa: BLE001
            return "", ""

    path = ""
    if path_ref:
        path = _abs_path(path_ref)
    elif doc_ref:
        if os.path.isabs(doc_ref) or ("/" in doc_ref or "\\" in doc_ref):
            path = _abs_path(doc_ref)
        else:
            low = doc_ref.lower()
            matches = []
            for doc in opened:
                title, p = _info(doc)
                if low in (title.lower(), p.lower(), os.path.basename(p).lower()):
                    matches.append((doc, title, p))
            if len(matches) == 1:
                title, p = matches[0][1], matches[0][2]
                if not p:
                    raise sw_com.SwError(
                        "DOC_UNSAVED：文档 %r 还没有保存路径，不能永久删除；先保存或关闭" % title)
                path = _abs_path(p)
            elif len(matches) > 1:
                raise sw_com.SwError(
                    "DOC_AMBIGUOUS：标题 %r 匹配到多个打开文档（%s）；请改传完整 path"
                    % (doc_ref, "、".join(p or t for _d, t, p in matches)))
            else:
                raise sw_com.SwError(
                    "DOC_NOT_OPEN：SolidWorks 当前没有打开名为 %r 的文档；"
                    "永久删除请直接传已保存文件的完整 path" % doc_ref)

    path = os.path.abspath(path)
    ext = os.path.splitext(path)[1].lower()
    if ext not in _NATIVE_DOC_EXTS:
        raise sw_com.SwError(
            "UNSUPPORTED_FILE_TYPE：doc_delete 只永久删除 SolidWorks 原生文档（.sldprt/.sldasm/.slddrw），"
            "收到 %r" % ext)
    if not os.path.isfile(path):
        raise sw_com.SwError("FILE_NOT_FOUND：文档不存在或不是文件：%s" % path)

    target_doc = None
    target_info = None
    norm_target = _norm_win_path(path)
    for doc in opened:
        title, p = _info(doc)
        if p and _norm_win_path(p) == norm_target:
            target_doc = doc
            target_info = (doc, title, p)
            break

    closed_info = None
    if target_doc is not None:
        try:
            dirty = bool(sw_com.is_dirty(target_doc))
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "DOC_STATE_UNAVAILABLE：读不到目标文档脏状态（%s）；拒绝删除" % exc) from exc
        if dirty:
            raise sw_com.SwError(
                "DOC_DIRTY：文档已修改未保存，拒绝永久删除（%s）；先保存或明确关闭并放弃修改后再删"
                % path)
        if not bool(args.get("close", False)):
            raise sw_com.SwError(
                "DOC_OPEN：目标文档仍打开（%s）；先 close {doc, save:true} 关闭，"
                "或显式传 close=true（仅已保存文档）再删" % path)
        result = sw_com.close_document(sw, target_doc, discard=False)
        if not result.get("closed"):
            raise sw_com.SwError(
                "DOC_CLOSE_FAILED：关闭目标文档失败（%s）；未删除文件" % (result.get("error") or "未知原因"))
        OWNED.pop(os.path.normcase(os.path.abspath(result.get("path") or path)), None)
        closed_info = {
            "title": result.get("title") or target_info[1],
            "path": result.get("path") or path,
            "dirty": result.get("dirty"),
        }
        # 关闭后回读确认目标不再打开（SW 句柄释放有延迟，给一次短等；仍打开则保守拒绝）
        try:
            time.sleep(0.5)
            still = []
            for doc in sw_com.open_documents(sw) or []:
                _t, p = _info(doc)
                if p and _norm_win_path(p) == norm_target:
                    still.append(p)
            if still:
                raise sw_com.SwError(
                    "DOC_STILL_OPEN：已调用关闭但目标仍在打开列表（%s）；未删除文件" % path)
        except sw_com.SwError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "DOC_CLOSE_VERIFY_FAILED：关闭后无法回读打开列表（%s）；未删除文件" % exc) from exc

    if _file_locked(path):
        raise sw_com.SwError(
            "FILE_LOCKED：目标文件仍被占用（%s）；等 SolidWorks/其他进程释放句柄后再删" % path)

    receipt = _receipt(path, True)
    if not receipt.get("sha256"):
        raise sw_com.SwError(
            "DELETE_RECEIPT_FAILED：删除前读不到文件哈希（%s）；未删除文件"
            % (receipt.get("sha256_error") or "未知原因"))
    if bool(args.get("dry_run", False)):
        return {
            "ok": True,
            "op": "doc_delete",
            "dryRun": True,
            "deleted": False,
            "path": path,
            "sha256": receipt.get("sha256"),
            "size": receipt.get("size"),
            "closed": closed_info,
            "message": "预检通过（未删除）：%s（%s bytes，sha256=%s）"
                       % (path, receipt.get("size"), str(receipt.get("sha256"))[:16]),
        }
    try:
        os.remove(path)
    except OSError as exc:
        raise sw_com.SwError("DELETE_FAILED：永久删除失败（%s）：%s" % (path, exc)) from exc
    if os.path.exists(path):
        raise sw_com.SwError("DELETE_FAILED：删除后文件仍存在：%s" % path)

    remaining = []
    if running:
        try:
            remaining = list(sw_com.open_titles(sw) or [])
        except Exception:  # noqa: BLE001
            remaining = []
    return {
        "ok": True,
        "op": "doc_delete",
        "deleted": True,
        "path": path,
        "sha256": receipt.get("sha256"),
        "size": receipt.get("size"),
        "closed": closed_info,
        "remainingOpen": remaining,
        "message": "已永久删除：%s（删前 sha256=%s）"
                   % (path, str(receipt.get("sha256"))[:16]),
    }
