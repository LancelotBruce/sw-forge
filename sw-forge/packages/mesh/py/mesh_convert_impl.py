# -*- coding: utf-8 -*-
"""mesh_convert 编排实现（从 ops_reverse.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _abs_path, _all_triangles, _bbox_summary, _need, _raise, _sha256_file, mio, np,
        os, ra, sw_com,
    ):
    """mesh_convert 主体；依赖由 ops_reverse.py 入口注入以保持测试接缝。"""
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    ext = os.path.splitext(dst)[1].lower()
    if ext not in mio.WRITE_FORMATS:
        raise sw_com.SwError("BAD_REQUEST：mesh_convert 只支持写出 .stl / .3mf，收到 %s" % ext)
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    unit_scale = args.get("unitScale")
    if unit_scale is not None:
        try:
            unit_scale = float(unit_scale)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：unitScale 必须是正数")
        if unit_scale <= 0:
            raise sw_com.SwError("BAD_REQUEST：unitScale 必须大于 0")
    glb_unit = str(args.get("glbUnit") or "m").strip().lower()
    src_ext = os.path.splitext(src)[1].lower()
    try:
        if src_ext in mio.EXTRA_MESH_EXTENSIONS:
            loaded = mio.load_any_components(src, unit_scale=unit_scale, glb_unit=glb_unit)
        else:
            loaded = ra.load_mesh_components(src)
            if unit_scale is not None and unit_scale != 1.0:
                for c in loaded["components"]:
                    c["triangles"] = np.asarray(c["triangles"], dtype=np.float64) * unit_scale
    except Exception as exc:  # noqa: BLE001
        _raise(exc)

    comps = loaded["components"]
    all_tris = _all_triangles(comps)
    if not len(all_tris):
        raise sw_com.SwError("BAD_REQUEST：源文件没有可转换的三角面")
    expected_tris = int(len(all_tris))
    exp_min, exp_max = _bbox_summary(all_tris)

    try:
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        if ext == ".stl":
            written = mio.write_stl(comps, dst)
        else:
            written = mio.write_3mf(comps, dst)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)

    # 写后回读校验（同行 export check 思路）：文件存在、面数一致、包围盒一致
    try:
        rb = ra.load_mesh_components(dst)
        rb_tris = _all_triangles(rb["components"])
        rb_min, rb_max = _bbox_summary(rb_tris)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    bbox_ok = (
        exp_min is not None and rb_min is not None
        and all(abs(exp_min[i] - rb_min[i]) <= 1e-3 for i in range(3))
        and all(abs(exp_max[i] - rb_max[i]) <= 1e-3 for i in range(3))
    )
    readback_ok = int(len(rb_tris)) == expected_tris and bbox_ok
    readback = {
        "ok": readback_ok,
        "format": rb.get("format"),
        "components": len(rb["components"]),
        "triangles": int(len(rb_tris)),
        "bboxMinMm": rb_min,
        "bboxMaxMm": rb_max,
        "sizeMm": [round(rb_max[i] - rb_min[i], 6) for i in range(3)] if rb_min else None,
    }
    if not readback_ok:
        raise sw_com.SwError(
            "EXPORT_VERIFY_FAILED：写出后回读不一致（期望 %d 面 / bbox %s~%s，回读 %d 面 / %s~%s）" %
            (expected_tris, exp_min, exp_max, len(rb_tris), rb_min, rb_max))

    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": loaded.get("format"),
        "outFormat": ext.lstrip("."),
        "unit": loaded.get("unit"),
        "unitScale": loaded.get("unit_scale", unit_scale if unit_scale is not None else 1.0),
        "components": [
            {"index": c.get("index", i), "name": c.get("name"), "triangles": int(len(c["triangles"]))}
            for i, c in enumerate(comps)
        ],
        "triangleTotal": expected_tris,
        "bboxMinMm": [round(v, 6) for v in exp_min],
        "bboxMaxMm": [round(v, 6) for v in exp_max],
        "sizeMm": [round(exp_max[i] - exp_min[i], 6) for i in range(3)],
        "warnings": list(loaded.get("warnings") or []),
        "receipt": {
            "path": os.path.abspath(dst),
            "bytes": os.path.getsize(dst),
            "sha256": _sha256_file(dst),
        },
        "readback": readback,
    }
