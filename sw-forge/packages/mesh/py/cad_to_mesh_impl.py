# -*- coding: utf-8 -*-
"""cad_to_mesh 编排实现（从 ops_reverse.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _CAD_IMPORT_EXTENSIONS, _abs_path, _all_triangles, _need, _sha256_file, _sw,
        log, os, ra, sw_com,
    ):
    """cad_to_mesh 主体；依赖由 ops_reverse.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    s_ext = os.path.splitext(src)[1].lower()
    o_ext = os.path.splitext(dst)[1].lower()
    if s_ext not in _CAD_IMPORT_EXTENSIONS:
        raise sw_com.SwError(
            "BAD_REQUEST：cad_to_mesh 目前只支持外来 CAD 导入格式 %s，收到 %s"
            "（.sldprt/.sldasm 原生文档请走 doc_open + doc_export；"
            ".x_t/.x_b/.sat 可先另存 STEP 或用原生 SW 打开）" %
            ("/".join(sorted(_CAD_IMPORT_EXTENSIONS)), s_ext))
    if o_ext != ".stl":
        raise sw_com.SwError("BAD_REQUEST：cad_to_mesh 目前只输出 .stl（需要 3MF 请再走 mesh_convert），收到 %s" % o_ext)
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)

    doc = None
    err_val = None
    snapshot = {}
    try:
        doc, err_val = sw_com.import_foreign_document(sw, src)
        try:
            snap = sw_com.geometry_snapshot(doc) or {}
            for key in ("volume_mm3", "surface_area_mm2", "bbox"):
                if key in snap:
                    snapshot[key] = snap[key]
        except Exception as exc:  # noqa: BLE001
            log("cad_to_mesh snapshot skipped: %s" % exc)
        res = sw_com.save_as(doc, dst)
        if not res.get("ok"):
            raise sw_com.SwError(
                "EXPORT_FAILED：STEP/IGES 导入成功但导出 STL 失败（错误 %s / 警告 %s）"
                % (res.get("errors"), res.get("warnings")))
    finally:
        if doc is not None:
            try:
                sw_com.close_document(sw, doc, discard=True)
            except Exception as exc:  # noqa: BLE001
                log("cad_to_mesh close skipped: %s" % exc)

    try:
        rb = ra.load_mesh_components(dst)
        rb_tris = _all_triangles(rb.get("components") or [])
        rb_stats = ra.mesh_stats(rb_tris)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EXPORT_VERIFY_FAILED：CAD 已导入并导出，但 STL 离线回读失败：%s" % exc)
    if not len(rb_tris):
        raise sw_com.SwError("EXPORT_VERIFY_FAILED：导出的 STL 没有三角面：%s" % dst)

    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": s_ext.lstrip("."),
        "outFormat": "stl",
        "unit": "mm",
        "importErrors": err_val,
        "snapshot": snapshot,
        "triangleTotal": int(len(rb_tris)),
        "bboxMinMm": rb_stats["bboxMin"],
        "bboxMaxMm": rb_stats["bboxMax"],
        "sizeMm": rb_stats["bboxSize"],
        "receipt": {
            "path": os.path.abspath(dst),
            "bytes": os.path.getsize(dst),
            "sha256": _sha256_file(dst),
        },
        "readback": {
            "ok": True,
            "format": rb.get("format"),
            "components": len(rb.get("components") or []),
            "triangles": int(len(rb_tris)),
            "bboxMinMm": rb_stats["bboxMin"],
            "bboxMaxMm": rb_stats["bboxMax"],
            "sizeMm": rb_stats["bboxSize"],
        },
    }
