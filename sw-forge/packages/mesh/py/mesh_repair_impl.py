# -*- coding: utf-8 -*-
"""mesh_repair 编排实现（从 ops_reverse.py 拆出，保持入口与行为不变）。"""


def _validate_repair_paths(args, _abs_path, _need, os, mio, sw_com):
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    out_ext = os.path.splitext(dst)[1].lower()
    if out_ext not in mio.WRITE_FORMATS:
        raise sw_com.SwError("BAD_REQUEST：mesh_repair 只支持写出 .stl / .3mf，收到 %s" % out_ext)
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    return src, dst, out_ext


def _bool_opt(args, primary, *aliases, default=True):
    for key in (primary,) + aliases:
        if key in args and args.get(key) is not None:
            val = args.get(key)
            if isinstance(val, str):
                return val.strip().lower() not in ("false", "0", "no", "off")
            return bool(val)
    return default


def _parse_repair_options(args, np, mrp, sw_com):
    """解析布尔/焊接/补洞/减面/单位缩放参数。"""
    dedupe = _bool_opt(args, "dedupe", default=True)
    fix_normals = _bool_opt(args, "fixNormals", "fix_normals", default=True)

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
    return {
        "dedupe": dedupe,
        "fix_normals": fix_normals,
        "weld_tol": weld_tol,
        "fill_holes": fill_holes,
        "target_facets": target_facets,
        "unit_scale": unit_scale,
        "glb_unit": glb_unit,
    }


def _load_repair_mesh(src, src_ext, opts, mio, ra, np, _raise):
    try:
        if src_ext in mio.EXTRA_MESH_EXTENSIONS:
            return mio.load_any_components(
                src, unit_scale=opts["unit_scale"], glb_unit=opts["glb_unit"])
        loaded = ra.load_mesh_components(src)
        if opts["unit_scale"] is not None and opts["unit_scale"] != 1.0:
            for c in loaded["components"]:
                c["triangles"] = np.asarray(c["triangles"], dtype=np.float64) * opts["unit_scale"]
        return loaded
    except Exception as exc:  # noqa: BLE001
        _raise(exc)


def _new_change_totals():
    return {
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


def _repair_components(comps, opts, mrp, sw_com):
    """逐组件修复并汇总 before/after 与变更计数。"""
    repaired_components = []
    comp_reports = []
    warnings = []
    agg_changes = _new_change_totals()
    for i, c in enumerate(comps):
        name = c.get("name") or ("component_%d" % i)
        before = mrp.summarize_mesh(c["triangles"], weld_tol=opts["weld_tol"])
        try:
            rep = mrp.repair_triangles(
                c["triangles"], weld_tol_mm=opts["weld_tol"], dedupe=opts["dedupe"],
                fix_normals=opts["fix_normals"], fill_holes=opts["fill_holes"],
                target_facets=opts["target_facets"])
        except mrp.MeshRepairError as exc:
            raise sw_com.SwError("BAD_REQUEST：%s（组件 %s）" % (exc, name))
        after = mrp.summarize_mesh(rep["triangles"], weld_tol=opts["weld_tol"])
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
    return repaired_components, comp_reports, warnings, agg_changes


def _write_repaired_mesh(repaired_components, dst, out_ext, os, mio, _raise):
    try:
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        if out_ext == ".stl":
            return mio.write_stl(repaired_components, dst)
        return mio.write_3mf(repaired_components, dst)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)


def _bbox_readback_ok(after_total, rb_stats):
    if not (after_total.get("bboxMinMm") and after_total.get("bboxMaxMm")):
        return True
    rmin = rb_stats.get("bboxMin")
    rmax = rb_stats.get("bboxMax")
    if rmin is None or rmax is None:
        return False
    for axis in range(3):
        if abs(rmin[axis] - after_total["bboxMinMm"][axis]) > 1e-2:
            return False
        if abs(rmax[axis] - after_total["bboxMaxMm"][axis]) > 1e-2:
            return False
    return True


def _verify_repair_readback(dst, expected_tris, after_total, ra, _all_triangles,
                            os, _sha256_file, sw_com):
    try:
        rb = ra.load_mesh_components(dst)
        rb_tris = _all_triangles(rb.get("components") or [])
        rb_stats = ra.mesh_stats(rb_tris)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "EXPORT_VERIFY_FAILED：修复结果已写出，但离线回读失败：%s" % exc)
    rb_bbox_ok = _bbox_readback_ok(after_total, rb_stats)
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
    receipt = {
        "path": os.path.abspath(dst),
        "bytes": os.path.getsize(dst),
        "sha256": _sha256_file(dst),
    }
    return readback, receipt


def _build_repair_result(src, dst, out_ext, loaded, unit_scale, opts,
                         before_total, after_total, agg_changes, comp_reports,
                         written, receipt, readback, warnings, os):
    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": loaded.get("format"),
        "outFormat": out_ext.lstrip("."),
        "unit": loaded.get("unit"),
        "unitScale": loaded.get("unit_scale", unit_scale if unit_scale is not None else 1.0),
        "options": {
            "weldTolMm": opts["weld_tol"],
            "dedupe": opts["dedupe"],
            "fixNormals": opts["fix_normals"],
            "fillHoles": opts["fill_holes"],
            "targetFacets": opts["target_facets"],
        },
        "before": before_total,
        "after": after_total,
        "changes": agg_changes,
        "components": comp_reports,
        "written": written,
        "receipt": receipt,
        "readback": readback,
        "warnings": warnings,
    }


def run(args, *,
        _abs_path, _all_triangles, _need, _raise, _sha256_file, mio, mrp, np, os, ra, sw_com,):
    """mesh_repair 主体；依赖由 ops_reverse.py 入口注入以保持测试接缝。"""
    src, dst, out_ext = _validate_repair_paths(args, _abs_path, _need, os, mio, sw_com)
    opts = _parse_repair_options(args, np, mrp, sw_com)

    src_ext = os.path.splitext(src)[1].lower()
    loaded = _load_repair_mesh(src, src_ext, opts, mio, ra, np, _raise)

    comps = loaded.get("components") or []
    if not comps:
        raise sw_com.SwError("BAD_REQUEST：源文件没有可修复的组件")
    all_before = _all_triangles(comps)
    if not len(all_before):
        raise sw_com.SwError("BAD_REQUEST：源文件没有可修复的三角面")

    repaired_components, comp_reports, warnings, agg_changes = _repair_components(
        comps, opts, mrp, sw_com)

    all_after = _all_triangles(repaired_components)
    before_total = mrp.summarize_mesh(all_before, weld_tol=opts["weld_tol"])
    after_total = mrp.summarize_mesh(all_after, weld_tol=opts["weld_tol"])
    agg_changes["componentsRepaired"] = len(comps)
    agg_changes["decimateTargetFacets"] = int(opts["target_facets"])
    agg_changes["decimateTargetReached"] = all(
        bool(r["changes"].get("decimateTargetReached", True)) for r in comp_reports)

    written = _write_repaired_mesh(
        repaired_components, dst, out_ext, os, mio, _raise)

    expected_tris = int(len(all_after))
    readback, receipt = _verify_repair_readback(
        dst, expected_tris, after_total, ra, _all_triangles, os, _sha256_file, sw_com)
    return _build_repair_result(
        src, dst, out_ext, loaded, opts["unit_scale"], opts,
        before_total, after_total, agg_changes, comp_reports,
        written, receipt, readback, warnings, os)
