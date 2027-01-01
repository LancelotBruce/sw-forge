# -*- coding: utf-8 -*-
"""import_step 编排实现（从 ops_reverse.py 拆出，保持入口与行为不变）。"""


def _import_paths(args, *, _abs_path, _need, _CAD_IMPORT_EXTENSIONS, os, sw_com):
    """校验源/目标路径、扩展名、覆盖开关并确保目标目录存在。"""
    src = _abs_path(_need(args, "path"))
    out_raw = args.get("out") if args.get("out") not in (None, "") else args.get("output")
    if out_raw in (None, ""):
        raise sw_com.SwError("BAD_REQUEST：import_step 需要 out（输出 .sldprt 绝对路径）")
    dst = _abs_path(out_raw)
    src_ext = os.path.splitext(src)[1].lower()
    if src_ext not in _CAD_IMPORT_EXTENSIONS:
        raise sw_com.SwError(
            "BAD_REQUEST：import_step 只支持 %s，收到 %s" %
            ("/".join(sorted(_CAD_IMPORT_EXTENSIONS)), src_ext))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    if os.path.splitext(dst)[1].lower() != ".sldprt":
        raise sw_com.SwError("BAD_REQUEST：import_step 的 out 必须是 .sldprt，收到 %s" % os.path.splitext(dst)[1])
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    parent = os.path.dirname(dst) or "."
    if not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    return src, dst, src_ext


def _expected_solids(args, sw_com):
    """读取可选的 expectSolids 正整数校验值。"""
    expected_solids = args.get("expectSolids", args.get("expect_solids"))
    if expected_solids is None:
        return None
    if isinstance(expected_solids, bool):
        raise sw_com.SwError("BAD_REQUEST：expectSolids 必须是正整数")
    try:
        expected_solids = int(expected_solids)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：expectSolids 必须是正整数")
    if expected_solids <= 0:
        raise sw_com.SwError("BAD_REQUEST：expectSolids 必须是正整数")
    return expected_solids


def _validate_imported_doc(doc, src, expected_solids, sw_com, _import_body_info):
    """确认导入结果是带实体的零件，并校验实体数量。"""
    doc_type = sw_com._doc_type(doc)
    if doc_type != sw_com.SW_DOC_PART:
        raise sw_com.SwError(
            "CAD_IMPORT_FAILED：导入结果不是零件（docType=%s）：%s" % (doc_type, src))
    body_info = _import_body_info(doc)
    if body_info["solidBodies"] <= 0:
        raise sw_com.SwError(
            "CAD_IMPORT_FAILED：导入后没有可编辑实体（solidBodies=0，bodyCount=%d）：%s" %
            (body_info["bodyCount"], src))
    if expected_solids is not None and body_info["solidBodies"] != expected_solids:
        raise sw_com.SwError(
            "CAD_IMPORT_COUNT_MISMATCH：期望实体数 %d，实际 solidBodies=%d（%s）" %
            (expected_solids, body_info["solidBodies"], src))
    return body_info


def _inspect_imported_doc(doc, sw_com, log):
    """读几何快照和特征树；辅助读取失败只记 warning，不影响导入结果。"""
    snapshot = {}
    try:
        snap = sw_com.geometry_snapshot(doc) or {}
        for key in ("volume_mm3", "surface_area_mm2", "bbox", "mass_kg"):
            if key in snap:
                snapshot[key] = snap[key]
    except Exception as exc:  # noqa: BLE001
        log("import_step snapshot skipped: %s" % exc)
    features, warnings = [], []
    try:
        features = sw_com.list_features(doc) or []
    except Exception as exc:  # noqa: BLE001
        log("import_step list_features skipped: %s" % exc)
        warnings.append("导入成功但特征树读取失败：%s" % exc)
    return snapshot, features, warnings


def _close_import_doc(sw, doc, result, saved_ok, keep_open, sw_com, log):
    """按 keepOpen/保存状态关闭临时文档；强制关闭和失败信息写回 result。"""
    if doc is None or keep_open:
        return
    try:
        close_res = sw_com.close_document(sw, doc, discard=not saved_ok)
        if not close_res.get("closed") and saved_ok:
            # 文件已成功落盘；常规关闭被脏标记/状态挡住时强制关临时文档，避免遗留窗口
            close2 = sw_com.close_document(sw, doc, discard=True)
            if close2.get("closed"):
                close_res = dict(close2)
                if result is not None:
                    result["warnings"].append("临时文档常规关闭失败，已按已保存文件强制关闭")
        if result is not None:
            result["documentClosed"] = bool(close_res.get("closed"))
            if not close_res.get("closed"):
                result["warnings"].append("导入保存成功但关闭临时文档失败：%s" % close_res.get("error"))
    except Exception as exc:  # noqa: BLE001
        log("import_step close skipped: %s" % exc)
        if result is not None:
            result["warnings"].append("导入保存成功但关闭临时文档异常：%s" % exc)


def run(args, *,
        _CAD_IMPORT_EXTENSIONS, _abs_path, _import_body_info, _need, _sha256_file, _sw,
        log, os, sw_com,
    ):
    """import_step 主体；依赖由 ops_reverse.py 入口注入以保持测试接缝。"""
    src, dst, src_ext = _import_paths(
        args,
        _abs_path=_abs_path,
        _need=_need,
        _CAD_IMPORT_EXTENSIONS=_CAD_IMPORT_EXTENSIONS,
        os=os,
        sw_com=sw_com,
    )
    expected_solids = _expected_solids(args, sw_com)
    keep_open = bool(args.get("keepOpen", args.get("keep_open", False)))
    sw = _sw(args)
    doc, result, saved_ok = None, None, False
    try:
        doc, err_val = sw_com.import_foreign_document(sw, src, editable=True)
        if err_val not in (0, None):
            raise sw_com.SwError("CAD_IMPORT_FAILED：LoadFile4 返回错误码 %s：%s" % (err_val, src))
        body_info = _validate_imported_doc(doc, src, expected_solids, sw_com, _import_body_info)
        snapshot, features, warnings = _inspect_imported_doc(doc, sw_com, log)

        imported_title = sw_com.doc_title(doc)
        save_res = sw_com.save_as(doc, dst)
        if not save_res.get("ok"):
            raise sw_com.SwError(
                "EXPORT_FAILED：STEP/IGES 已导入但保存 SLDPRT 失败（%s）" %
                (save_res.get("error") or "unknown"))
        saved_ok = True
        saved_path = sw_com.doc_path(doc)
        if not saved_path or os.path.normcase(os.path.abspath(saved_path)) != os.path.normcase(os.path.abspath(dst)):
            raise sw_com.SwError(
                "EXPORT_VERIFY_FAILED：保存后文档路径不符（期望 %s，实际 %s）" % (dst, saved_path))
        result = {
            "ok": True,
            "path": os.path.abspath(src),
            "outPath": os.path.abspath(dst),
            "format": src_ext.lstrip("."),
            "outputFormat": "sldprt",
            "importMode": "editable",
            "editable": True,
            "keepOpen": keep_open,
            "importedTitle": imported_title,
            "documentPath": os.path.abspath(dst),
            "importErrors": err_val,
            "bodyCount": body_info["bodyCount"],
            "solidBodies": body_info["solidBodies"],
            "surfaceBodies": body_info["surfaceBodies"],
            "bodyNames": body_info["bodyNames"],
            "featureCount": len(features),
            "features": features,
            "expectedSolids": expected_solids,
            "solidCountMatched": None if expected_solids is None else (body_info["solidBodies"] == expected_solids),
            "snapshot": snapshot,
            "receipt": {
                "path": os.path.abspath(dst),
                "bytes": os.path.getsize(dst),
                "sha256": _sha256_file(dst),
            },
            "warnings": warnings,
            "documentClosed": False,
        }
    finally:
        _close_import_doc(sw, doc, result, saved_ok, keep_open, sw_com, log)
    return result
