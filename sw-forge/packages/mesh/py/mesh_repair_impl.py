# -*- coding: utf-8 -*-
"""mesh_repair 编排实现（从 ops_reverse.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _abs_path, _all_triangles, _need, _raise, _sha256_file, mio, mrp, np, os, ra, sw_com,):
    """mesh_repair 主体；依赖由 ops_reverse.py 入口注入以保持测试接缝。"""
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    out_ext = os.path.splitext(dst)[1].lower()
    if out_ext not in mio.WRITE_FORMATS:
        raise sw_com.SwError("BAD_REQUEST：mesh_repair 只支持写出 .stl / .3mf，收到 %s" % out_ext)
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)

    def _bool_opt(primary, *aliases, default=True):
        for key in (primary,) + aliases:
            if key in args and args.get(key) is not None:
                val = args.get(key)
                if isinstance(val, str):
                    return val.strip().lower() not in ("false", "0", "no", "off")
                return bool(val)
        return default

    dedupe = _bool_opt("dedupe", default=True)
    fix_normals = _bool_opt("fixNormals", "fix_normals", default=True)

    weld_raw = args.get("weldTolMm", args.get("weld_tol_mm", mrp.DEFAULT_WELD_TOL_MM))
    try:
        weld_tol = float(weld_raw)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：weldTolMm 必须是正数")
    if not np.isfinite(weld_tol) or weld_tol <= 0:
        raise sw_com.SwError("BAD_REQUEST：weldTolMm 必须是正数")

    fill_raw = args.get("fillHoles", args.get("fill_holes", 0))
    if fill_raw is None:
        fill_raw = 0
    if isinstance(fill_raw, bool):
        raise sw_com.SwError("BAD_REQUEST：fillHoles 是整数（可补洞的最大边界边数，0=跳过），不是布尔值")
    try:
        fill_holes = int(fill_raw)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：fillHoles 必须是整数")
    if fill_holes < 0:
        raise sw_com.SwError("BAD_REQUEST：fillHoles 不能为负")

    target_raw = args.get("targetFacets", args.get("targetSize", args.get("target_facets")))
    target_facets = 0
    if target_raw is not None:
        if isinstance(target_raw, bool):
            raise sw_com.SwError("BAD_REQUEST：targetFacets 必须是整数")
        try:
            target_facets = int(target_raw)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：targetFacets 必须是整数")
        if target_facets < 0:
            raise sw_com.SwError("BAD_REQUEST：targetFacets 不能为负")
        if 0 < target_facets < 4:
            raise sw_com.SwError("BAD_REQUEST：targetFacets 至少为 4（闭合三角网格最小面数）")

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

    comps = loaded.get("components") or []
    if not comps:
        raise sw_com.SwError("BAD_REQUEST：源文件没有可修复的组件")
    all_before = _all_triangles(comps)
    if not len(all_before):
        raise sw_com.SwError("BAD_REQUEST：源文件没有可修复的三角面")

    repaired_components = []
    comp_reports = []
    warnings = []
    agg_changes = {
        "inputFacets": 0,
        "degenerateFacetsRemoved": 0,
        "duplicateFacetsRemoved": 0,
        "normalsFlipped": 0,
        "orientationConflicts": 0,
        "nestedShellsReversed": 0,
        "holesFound": 0,
        "holesFilled": 0,
        "holesSkipped": 0,
        "trianglesAddedByFill": 0,
        "verticesAddedByFill": 0,
        "collapsedEdges": 0,
        "facetsRemovedByDecimate": 0,
        "verticesRemovedByDecimate": 0,
        "duplicateVertexRefsMerged": 0,
        "inputVertexRefs": 0,
        "weldedPoints": 0,
    }
    for i, c in enumerate(comps):
        name = c.get("name") or ("component_%d" % i)
        before = mrp.summarize_mesh(c["triangles"], weld_tol=weld_tol)
        try:
            rep = mrp.repair_triangles(
                c["triangles"], weld_tol_mm=weld_tol, dedupe=dedupe,
                fix_normals=fix_normals, fill_holes=fill_holes,
                target_facets=target_facets)
        except mrp.MeshRepairError as exc:
            raise sw_com.SwError("BAD_REQUEST：%s（组件 %s）" % (exc, name))
        after = mrp.summarize_mesh(rep["triangles"], weld_tol=weld_tol)
        repaired_components.append({
            "index": c.get("index", i),
            "name": name,
            "triangles": rep["triangles"],
        })
        for key in agg_changes:
            if key in rep["changes"]:
                try:
                    agg_changes[key] += int(rep["changes"][key])
                except (TypeError, ValueError):
                    pass
        comp_warnings = list(rep.get("warnings") or [])
        for w in comp_warnings:
            warnings.append("[%s] %s" % (name, w))
        comp_reports.append({
            "index": c.get("index", i),
            "name": name,
            "before": before,
            "after": after,
            "changes": rep["changes"],
            "warnings": comp_warnings,
        })

    all_after = _all_triangles(repaired_components)
    before_total = mrp.summarize_mesh(all_before, weld_tol=weld_tol)
    after_total = mrp.summarize_mesh(all_after, weld_tol=weld_tol)
    agg_changes["componentsRepaired"] = len(comps)
    agg_changes["decimateTargetFacets"] = int(target_facets)
    agg_changes["decimateTargetReached"] = all(
        bool(r["changes"].get("decimateTargetReached", True)) for r in comp_reports)

    try:
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        if out_ext == ".stl":
            written = mio.write_stl(repaired_components, dst)
        else:
            written = mio.write_3mf(repaired_components, dst)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)

    expected_tris = int(len(all_after))
    try:
        rb = ra.load_mesh_components(dst)
        rb_tris = _all_triangles(rb.get("components") or [])
        rb_stats = ra.mesh_stats(rb_tris)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EXPORT_VERIFY_FAILED：修复结果已写出，但离线回读失败：%s" % exc)
    rb_bbox_ok = True
    if after_total.get("bboxMinMm") and after_total.get("bboxMaxMm"):
        rmin = rb_stats.get("bboxMin")
        rmax = rb_stats.get("bboxMax")
        if rmin is None or rmax is None:
            rb_bbox_ok = False
        else:
            for axis in range(3):
                if abs(rmin[axis] - after_total["bboxMinMm"][axis]) > 1e-2:
                    rb_bbox_ok = False
                if abs(rmax[axis] - after_total["bboxMaxMm"][axis]) > 1e-2:
                    rb_bbox_ok = False
    readback_ok = bool(int(len(rb_tris)) == expected_tris and rb_bbox_ok)
    readback = {
        "ok": readback_ok,
        "format": rb.get("format"),
        "components": len(rb.get("components") or []),
        "facets": int(len(rb_tris)),
        "bboxMinMm": rb_stats.get("bboxMin"),
        "bboxMaxMm": rb_stats.get("bboxMax"),
        "sizeMm": rb_stats.get("bboxSize"),
        "watertight": rb_stats.get("watertight"),
    }
    if not readback_ok:
        raise sw_com.SwError(
            "EXPORT_VERIFY_FAILED：修复结果写出后回读不一致（期望 %d 面 / bbox %s~%s，回读 %d 面 / %s~%s）" %
            (expected_tris, after_total.get("bboxMinMm"), after_total.get("bboxMaxMm"),
             len(rb_tris), rb_stats.get("bboxMin"), rb_stats.get("bboxMax")))

    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": loaded.get("format"),
        "outFormat": out_ext.lstrip("."),
        "unit": loaded.get("unit"),
        "unitScale": loaded.get("unit_scale", unit_scale if unit_scale is not None else 1.0),
        "options": {
            "weldTolMm": weld_tol,
            "dedupe": dedupe,
            "fixNormals": fix_normals,
            "fillHoles": fill_holes,
            "targetFacets": target_facets,
        },
        "before": before_total,
        "after": after_total,
        "changes": agg_changes,
        "components": comp_reports,
        "written": written,
        "receipt": {
            "path": os.path.abspath(dst),
            "bytes": os.path.getsize(dst),
            "sha256": _sha256_file(dst),
        },
        "readback": readback,
        "warnings": warnings,
    }
