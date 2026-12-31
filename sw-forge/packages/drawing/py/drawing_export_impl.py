# -*- coding: utf-8 -*-
"""drawing_export 编排实现（从 ops_drawing.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _abs_path, _count_dxf_entities, _extension_save_as, _finalize_export_dirty,
        _pdf_export_failure_scan, _sw, _target_doc, dxf_svg, os, sw_com, tempfile,):
    """drawing_export 主体；依赖由 ops_drawing.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    drw = _target_doc(sw, args)

    path = str(args.get("path") or "").strip()
    if not path:
        raise sw_com.SwError("BAD_REQUEST：导出必须给 path（.dxf/.dwg/.pdf/.svg）")
    path = _abs_path(path)

    fmt = str(args.get("format") or "").strip().lower()
    if not fmt:
        ext = os.path.splitext(path)[1].lstrip(".").lower()
        fmt = {"dxf": "dxf", "dwg": "dwg", "pdf": "pdf", "svg": "svg"}.get(ext, ext)
    if fmt not in ("dxf", "dwg", "pdf", "svg"):
        raise sw_com.SwError(
            "BAD_REQUEST：format 只支持 dxf/dwg/pdf/svg，收到 %r" % fmt)

    want_ext = "." + fmt
    if os.path.splitext(path)[1].lower() != want_ext:
        path = os.path.splitext(path)[0] + want_ext

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.exists(path) and not bool(args.get("overwrite", True)):
        raise sw_com.SwError(
            "FILE_EXISTS：目标已存在 %s（overwrite=true 可覆盖）" % path)

    if fmt == "svg":
        fd, dxf_tmp = tempfile.mkstemp(prefix="sw_forge_svg_", suffix=".dxf",
                                       dir=parent or None)
        os.close(fd)
        try:
            result = _extension_save_as(drw, dxf_tmp)
            if not result.get("ok"):
                raise sw_com.SwError(
                    "EXPORT_FAILED：SVG 前置导出 DXF 失败（错误 %s / 警告 %s）"
                    % (result.get("errors"), result.get("warnings")))
            entities = _count_dxf_entities(dxf_tmp)
            conv = dxf_svg.dxf_to_svg(dxf_tmp, path)
            if not conv.get("ok"):
                raise sw_com.SwError(conv.get("error") or "EXPORT_FAILED：DXF 转 SVG 失败")
            out = {
                "ok": True,
                "drawing": sw_com.doc_title(drw),
                "path": path,
                "format": "svg",
                "bytes": conv.get("bytes") or (
                    os.path.getsize(path) if os.path.exists(path) else 0),
                "entities": entities,
                "svg": {
                    "primitives": conv.get("primitives", 0),
                    "texts": conv.get("texts", 0),
                    "sourceTotal": conv.get("sourceTotal", 0),
                    "skipped": conv.get("skipped", {}),
                    "bbox": conv.get("bbox"),
                    "sizeMm": conv.get("sizeMm"),
                },
            }
            return _finalize_export_dirty(drw, out, args)
        finally:
            try:
                if os.path.exists(dxf_tmp):
                    os.remove(dxf_tmp)
            except OSError:
                pass

    result = _extension_save_as(drw, path)
    if not result.get("ok"):
        extra, risks = ("", [])
        if fmt == "pdf":
            extra, risks = _pdf_export_failure_scan(drw)
        err = sw_com.SwError(
            "EXPORT_FAILED：导出 %s 失败（错误 %s / 警告 %s）%s"
            % (path, result.get("errors"), result.get("warnings"), extra))
        dirty = True
        try:
            dirty = bool(drw.GetSaveFlag())
        except Exception:  # noqa: BLE001
            pass
        err.data = {
            "format": fmt,
            "path": path,
            "errors": result.get("errors"),
            "warnings": result.get("warnings"),
            "dirty": dirty,
            "needsSave": True,
            "hint": "导出失败后图纸可能为 dirty=true；修复文字或重出成功后请再执行 save，确认磁盘源文件与导出件一致。",
            "suspectedText": risks[:8] if fmt == "pdf" else [],
        }
        raise err

    out = {
        "ok": True,
        "drawing": sw_com.doc_title(drw),
        "path": path,
        "format": fmt,
        "bytes": result.get("bytes") or (
            os.path.getsize(path) if os.path.exists(path) else 0),
    }
    if fmt == "dxf":
        out["entities"] = _count_dxf_entities(path)
    return _finalize_export_dirty(drw, out, args)
