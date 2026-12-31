# -*- coding: utf-8 -*-
"""open 编排实现（从 ops_document.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _abs_path, _bool_arg, _need, _sw, log, os, sw_com,):
    """open 主体；依赖由 ops_document.py 入口注入以保持测试接缝。"""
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
