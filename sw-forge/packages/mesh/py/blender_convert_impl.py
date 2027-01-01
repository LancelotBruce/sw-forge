# -*- coding: utf-8 -*-
"""blender_convert 编排实现（从 ops_reverse.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _abs_path, _all_triangles, _bbox_summary, _need, _sha256_file, bmio, os, ra,
        sw_com,
    ):
    """blender_convert 主体；依赖由 ops_reverse.py 入口注入以保持测试接缝。"""
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    s_ext = os.path.splitext(src)[1].lower()
    o_ext = os.path.splitext(dst)[1].lower()
    if s_ext not in bmio.BLENDER_IMPORT_FORMATS:
        raise sw_com.SwError(
            "BAD_REQUEST：blender_convert 不支持导入 %s（支持：%s）" %
            (s_ext, ", ".join(sorted(bmio.BLENDER_IMPORT_FORMATS))))
    if o_ext not in bmio.BLENDER_EXPORT_FORMATS:
        raise sw_com.SwError(
            "BAD_REQUEST：blender_convert 不支持导出 %s（支持：%s）" %
            (o_ext, ", ".join(sorted(bmio.BLENDER_EXPORT_FORMATS))))
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    timeout = args.get("timeoutSec", 300)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：timeoutSec 必须是正数")
    if timeout <= 0:
        raise sw_com.SwError("BAD_REQUEST：timeoutSec 必须大于 0")
    unit_scale = args.get("unitScale", 1.0)
    try:
        unit_scale = float(unit_scale)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：unitScale 必须是正数")
    if unit_scale <= 0:
        raise sw_com.SwError("BAD_REQUEST：unitScale 必须大于 0")
    try:
        rep = bmio.convert_with_blender(src, dst, timeout_s=timeout, unit_scale=unit_scale)
    except bmio.BlenderNotFoundError as exc:
        raise sw_com.SwError("BLENDER_NOT_FOUND：%s" % exc)
    except bmio.BlenderAdapterError as exc:
        raise sw_com.SwError("BLENDER_FAILED：%s" % exc)

    readback = None
    note = None
    if o_ext in bmio.OFFLINE_READBACK_FORMATS:
        try:
            rb_loaded = ra.load_mesh_components(dst)
            rb_comps = rb_loaded.get("components") or []
            rb_tris = _all_triangles(rb_comps)
            rb_min, rb_max = _bbox_summary(rb_tris)
            readback = {
                "ok": len(rb_tris) > 0,
                "format": rb_loaded.get("format"),
                "components": len(rb_comps),
                "triangles": int(len(rb_tris)),
                "bboxMinMm": rb_min,
                "bboxMaxMm": rb_max,
                "sizeMm": [round(rb_max[i] - rb_min[i], 6) for i in range(3)] if rb_min else None,
            }
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EXPORT_VERIFY_FAILED：Blender 已导出但离线回读失败：%s" % exc)
        if not readback["ok"]:
            raise sw_com.SwError("EXPORT_VERIFY_FAILED：Blender 导出文件回读没有三角面")
    else:
        note = ("%s 不是离线网格格式，未做离线回读；需要比对时请再用 blender_convert "
                "转到 .glb/.obj/.stl/.ply 或走 reference_check 的 Blender 路由" % o_ext)

    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": s_ext.lstrip("."),
        "outFormat": o_ext.lstrip("."),
        "blenderVersion": rep.get("blenderVersion"),
        "blenderExe": rep.get("blenderExe"),
        "unitScale": rep.get("unitScale", unit_scale),
        "objectCount": rep.get("objectCount"),
        "objectNames": rep.get("objectNames") or [],
        "vertices": rep.get("vertices"),
        "polygons": rep.get("polygons"),
        "receipt": {
            "path": os.path.abspath(dst),
            "bytes": os.path.getsize(dst),
            "sha256": _sha256_file(dst),
        },
        "readback": readback,
        "note": note,
    }
