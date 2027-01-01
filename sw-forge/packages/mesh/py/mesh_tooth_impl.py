# -*- coding: utf-8 -*-
"""mesh_tooth_profile 编排实现（从 ops_reverse.py 拆出，保持入口与行为不变）。"""


def _parse_unit_scale(args, sw_com, math):
    raw = args.get("unitScale")
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：unitScale 必须是正数")
    if not math.isfinite(value) or value <= 0:
        raise sw_com.SwError("BAD_REQUEST：unitScale 必须大于 0")
    return value


def _load_tooth_mesh(path, ext, unit_scale, glb_unit, mio, ra, np, _raise):
    try:
        if ext in mio.EXTRA_MESH_EXTENSIONS:
            return mio.load_any_components(path, unit_scale=unit_scale, glb_unit=glb_unit)
        loaded = ra.load_mesh_components(path)
        if unit_scale is not None and unit_scale != 1.0:
            for c in loaded["components"]:
                c["triangles"] = np.asarray(c["triangles"], dtype=np.float64) * unit_scale
        return loaded
    except Exception as exc:  # noqa: BLE001
        _raise(exc)


def _pick_triangles(loaded, args, sw_com, _component_or_combine, _raise):
    try:
        return _component_or_combine(loaded, args.get("component"))
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, sw_com.SwError):
            raise
        _raise(exc)


def _resolve_axis(args, sw_com):
    axis = str(args.get("axis") or "z").strip().lower()
    if axis not in ("x", "y", "z"):
        raise sw_com.SwError("BAD_REQUEST：axis 只支持 x / y / z（收到 %r）" % (args.get("axis"),))
    return axis


def _resolve_slice_value(args, axis, a_min, a_max, span, sw_com, math):
    """解析 sliceZMm / zRatio / value(z)，返回 (value, ratio, source)。"""
    raw_slice = args.get("sliceZMm")
    raw_ratio = args.get("zRatio")
    raw_value = args.get("value")
    if raw_value in (None, ""):
        raw_value = args.get("z")
    given = [name for name, val in (("sliceZMm", raw_slice), ("zRatio", raw_ratio), ("value/z", raw_value))
             if val not in (None, "")]
    if len(given) > 1:
        raise sw_com.SwError("BAD_REQUEST：sliceZMm / zRatio / value(z) 只能给一个（收到 %s）" % ", ".join(given))
    ratio_resolved = None
    slice_source = "midpoint"
    if raw_slice not in (None, ""):
        try:
            value = float(raw_slice)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：sliceZMm 必须是数字（轴向坐标 mm）")
        slice_source = "sliceZMm"
        if not math.isfinite(value):
            raise sw_com.SwError("BAD_REQUEST：sliceZMm 必须是有限数字")
        if span > 1e-9:
            ratio_resolved = (value - a_min) / span
    elif raw_ratio not in (None, ""):
        try:
            ratio_resolved = float(raw_ratio)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：zRatio 必须是 0~1 的数字")
        if not math.isfinite(ratio_resolved) or ratio_resolved < 0.0 or ratio_resolved > 1.0:
            raise sw_com.SwError("BAD_REQUEST：zRatio 必须在 [0, 1] 内（收到 %r）" % (raw_ratio,))
        value = a_min + span * ratio_resolved
        slice_source = "zRatio"
    elif raw_value not in (None, ""):
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：value/z 必须是数字（截面坐标 mm）")
        if not math.isfinite(value):
            raise sw_com.SwError("BAD_REQUEST：value/z 必须是有限数字")
        slice_source = "value"
        if span > 1e-9:
            ratio_resolved = (value - a_min) / span
    else:
        ratio_resolved = 0.5
        value = a_min + span * 0.5
    if value < a_min - 1e-4 or value > a_max + 1e-4:
        raise sw_com.SwError(
            "BAD_REQUEST：截面 %s=%.3f mm 超出所选零件%s轴向范围 [%.3f, %.3f] mm" % (
                axis, value, {"x": "X", "y": "Y", "z": "Z"}[axis], a_min, a_max))
    value = float(min(max(value, a_min), a_max)) if span > 1e-9 else a_min
    return value, ratio_resolved, slice_source


def _parse_tooth_params(args, sw_com, math):
    """解析齿廓识别参数与采样配置。"""
    profile_arg = str(args.get("profile") or "auto").strip().lower()
    if profile_arg not in ("auto", "external", "internal"):
        raise sw_com.SwError("BAD_REQUEST：profile 只支持 auto / external / internal（收到 %r）" % (args.get("profile"),))
    try:
        min_teeth = int(args.get("minTeeth") if args.get("minTeeth") not in (None, "") else 3)
        max_teeth = int(args.get("maxTeeth") if args.get("maxTeeth") not in (None, "") else 300)
        min_fit = float(args.get("minFitR2") if args.get("minFitR2") not in (None, "") else 0.60)
        min_height = float(args.get("minHeightRatio") if args.get("minHeightRatio") not in (None, "") else 0.02)
        max_height = float(args.get("maxHeightRatio") if args.get("maxHeightRatio") not in (None, "") else 0.90)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：minTeeth/maxTeeth/minFitR2/minHeightRatio/maxHeightRatio 参数类型不对")
    if min_teeth < 3 or max_teeth <= min_teeth:
        raise sw_com.SwError("BAD_REQUEST：齿数范围无效（要求 3 ≤ minTeeth < maxTeeth）")
    max_teeth = min(max_teeth, 500)
    if not (0.0 < min_height < max_height <= 1.0):
        raise sw_com.SwError("BAD_REQUEST：minHeightRatio/maxHeightRatio 范围无效")
    tooth_hint = args.get("toothCountHint")
    if tooth_hint not in (None, ""):
        try:
            tooth_hint = int(tooth_hint)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：toothCountHint 必须是整数")
        if tooth_hint < 3 or tooth_hint > 1000:
            raise sw_com.SwError("BAD_REQUEST：toothCountHint 需在 3~1000（收到 %r）" % (tooth_hint,))
    else:
        tooth_hint = None
    module_hint = args.get("moduleHint")
    if module_hint not in (None, ""):
        try:
            module_hint = float(module_hint)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：moduleHint 必须是正数")
        if not math.isfinite(module_hint) or module_hint <= 0:
            raise sw_com.SwError("BAD_REQUEST：moduleHint 必须是正数")
    else:
        module_hint = None
    try:
        samples = int(args.get("samples") if args.get("samples") not in (None, "") else 4096)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：samples 必须是整数")
    samples = int(min(16384, max(1024, samples)))
    return {
        "profile_arg": profile_arg,
        "min_teeth": min_teeth,
        "max_teeth": max_teeth,
        "min_fit": min_fit,
        "min_height": min_height,
        "max_height": max_height,
        "tooth_hint": tooth_hint,
        "module_hint": module_hint,
        "samples": samples,
    }


def _section_loops(path, tris, axis, value, plane_normal,
                   _tooth_plane_point, mg, sw_com):
    mesh = mg.Mesh(tris, path)
    try:
        section = mg.section_mesh(
            mesh, _tooth_plane_point(axis, value), plane_normal, include_svg=False)
    except mg.MeshError as exc:
        raise sw_com.SwError("BAD_REQUEST：截面计算失败：%s" % exc)
    warnings = list(section.get("warnings") or [])
    closed_loops = [lp for lp in (section.get("loops") or [])
                    if lp.get("closed") and lp.get("pointsMm") and len(lp["pointsMm"]) >= 6]
    return mesh, section, warnings, closed_loops


def _build_config(params, samples):
    return {
        "samples": samples,
        "quickSamples": min(samples, 1024),
        "minTeeth": params["min_teeth"],
        "maxTeeth": min(params["max_teeth"], samples // 8),
        "minFitR2": params["min_fit"],
        "minHeightRatio": params["min_height"],
        "maxHeightRatio": params["max_height"],
        "toothCountHint": params["tooth_hint"],
    }


def _build_base_payload(path, picked, axis, value, ratio_resolved, slice_source,
                        plane_normal, section, warnings, _tooth_plane_point, os):
    return {
        "ok": True,
        "recognized": False,
        "path": os.path.abspath(path),
        "component": picked[0]["name"],
        "componentIndex": picked[0]["index"],
        "axis": axis,
        "sliceZMm": float(round(value, 4)),
        "valueMm": float(round(value, 4)),
        "zRatio": float(round(ratio_resolved, 6)) if ratio_resolved is not None else None,
        "sliceSource": slice_source,
        "planePointMm": [float(round(v, 4)) for v in _tooth_plane_point(axis, value)],
        "planeNormal": plane_normal,
        "profile": None,
        "toothType": None,
        "teethCount": None,
        "teeth": None,
        "tipRadiusMm": None,
        "rootRadiusMm": None,
        "pitchRadiusMm": None,
        "tipDiameterMm": None,
        "rootDiameterMm": None,
        "pitchDiameterMm": None,
        "toothHeightMm": None,
        "meanRadiusMm": None,
        "moduleMm": None,
        "moduleCandidatesMm": [],
        "moduleStandardMm": None,
        "circularPitchMm": None,
        "pressureAngleDeg": None,
        "pressureAngleCandidates": [],
        "helixAngleDeg": None,
        "helixMeta": None,
        "helixMeasured": False,
        "fitError": None,
        "fitErrorRelDepth": None,
        "fitR2": None,
        "heightRatio": None,
        "peakPurity": None,
        "hintUsed": False,
        "confidence": 0.0,
        "centerMm": None,
        "loopId": None,
        "loopKind": None,
        "loopsScanned": int(section.get("closedLoopCount") or 0),
        "warnings": warnings,
        "rejections": [],
        "artifacts": [],
    }


def _append_slice_artifact(args, base, path, tris, axis, value, warnings,
                           _abs_path, ra, os, _draw_contour_sheet):
    if not args.get("outPng"):
        return
    try:
        out_png = _abs_path(args.get("outPng"))
        sl = ra.slice_triangles(tris, axis, value)
        _draw_contour_sheet([sl], out_png, title="%s tooth profile (%s=%s)" %
                            (os.path.basename(path), axis, round(value, 3)))
        base["artifacts"].append(out_png)
    except Exception as exc:  # noqa: BLE001
        warnings.append("切片图输出失败：%s" % exc)


def _build_candidates(profile_arg, closed_loops):
    candidates = []
    if profile_arg in ("auto", "external"):
        outer = sorted([lp for lp in closed_loops if lp.get("kind") == "outer"],
                       key=lambda lp: float(lp.get("areaMm2") or 0.0), reverse=True)[:3]
        candidates.extend(("external", lp) for lp in outer)
    if profile_arg in ("auto", "internal"):
        holes = sorted([lp for lp in closed_loops if lp.get("kind") == "hole"],
                       key=lambda lp: float(lp.get("areaMm2") or 0.0), reverse=True)[:3]
        candidates.extend(("internal", lp) for lp in holes)
    return candidates


def _evaluate_tooth_candidates(candidates, project2d, _analyze_tooth_loop, cfg, np):
    accepted = []
    rejections = []
    for tooth_type, loop in candidates:
        pts2 = project2d(np.asarray(loop["pointsMm"], dtype=float))
        res = _analyze_tooth_loop(pts2, tooth_type == "internal", cfg, quick=False)
        res["loopId"] = loop.get("id")
        res["loopKind"] = loop.get("kind")
        res["loopAreaMm2"] = loop.get("areaMm2")
        if res.get("recognized"):
            accepted.append(res)
        else:
            reject_row = {
                "loopId": loop.get("id"),
                "loopKind": loop.get("kind"),
                "profile": tooth_type,
                "areaMm2": float(round(float(loop.get("areaMm2") or 0.0), 4)),
                "reason": res.get("reason"),
            }
            if res.get("teethCount") is not None:
                reject_row.update({
                    "teethCount": res.get("teethCount"),
                    "fitR2": round(float(res["fitR2"]), 4) if res.get("fitR2") is not None else None,
                    "heightRatio": round(float(res["heightRatio"]), 4) if res.get("heightRatio") is not None else None,
                })
            rejections.append(reject_row)
    return accepted, rejections


def _no_accepted_reason(axis, value, closed_loops, rejections):
    best_rej = rejections[0] if rejections else None
    detail = ""
    if best_rej:
        detail = "；最近候选 loop#%s(%s/%s)：%s" % (
            best_rej.get("loopId"), best_rej.get("loopKind"), best_rej.get("profile"), best_rej.get("reason"))
    return "截面 %s=%.3f mm 未识别为渐开线齿轮/齿圈（扫描闭合环 %d 条%s）" % (
        axis, value, len(closed_loops), detail)


def _measure_and_warn(best, module_mm, module_hint, warnings, tris, mesh, axis,
                      a_min, a_max, frame, internal, teeth, r_pitch, value, cfg,
                      _measure_helix_angle):
    if module_hint is not None:
        rel_m = abs(module_mm - module_hint) / max(module_hint, 1e-9)
        if rel_m > 0.10:
            warnings.append("moduleHint=%.4f 与实测模数 %.4f 相差 %.1f%%（>10%%），实测分度圆/模数仍按轮廓输出，请核对齿数或变位" % (
                module_hint, module_mm, rel_m * 100.0))
    warnings.extend(best.get("warnings") or [])
    project2d, center3d, plane_normal = frame
    return _measure_helix_angle(
        tris, mesh, axis, a_min, a_max, (project2d, center3d, plane_normal), internal,
        {"teethCount": teeth, "rPitch": r_pitch, "valueMm": value}, cfg, warnings)


def _apply_recognized_result(base, best, module_mm, module_candidates, module_standard,
                             helix_deg, helix_meta, center_mm, internal,
                             teeth, r_tip, r_root, r_pitch, tip_d, root_d, pitch_d,
                             warnings, math):
    base.update({
        "recognized": True,
        "reason": None,
        "profile": best["profile"],
        "toothType": best["profile"],
        "teethCount": teeth,
        "teeth": teeth,
        "centerMm": [float(round(v, 4)) for v in center_mm],
        "center2Mm": [float(round(best["center2"][0], 4)), float(round(best["center2"][1], 4))],
        "loopId": best["loopId"],
        "loopKind": best["loopKind"],
        "tipRadiusMm": float(round(r_tip, 4)),
        "rootRadiusMm": float(round(r_root, 4)),
        "pitchRadiusMm": float(round(r_pitch, 4)),
        "tipDiameterMm": float(round(tip_d, 4)),
        "rootDiameterMm": float(round(root_d, 4)),
        "pitchDiameterMm": float(round(pitch_d, 4)),
        "toothHeightMm": float(round(r_tip - r_root if not internal else r_root - r_tip, 4)),
        "meanRadiusMm": float(round(best["meanRadiusMm"], 4)),
        "angularPeriodDeg": float(round(best["angularPeriodDeg"], 4)),
        "moduleMm": float(round(module_mm, 4)),
        "moduleCandidatesMm": [float(round(m, 4)) for m in module_candidates],
        "moduleStandardMm": float(round(module_standard, 4)) if module_standard is not None else None,
        "pitchDiameterBasis": "节圆半径取 r(θ) 中位数（齿厚角宽=齿槽角宽），m=2·r_pitch/N；未按标准齿高硬套",
        "moduleBasis": "pitch-thickness equality: m = 2*r_pitch/N",
        "circularPitchMm": float(round(math.pi * module_mm, 4)),
        "pressureAngleDeg": float(round(best["pressureAngleDeg"], 4)),
        "pressureAngleCandidates": [
            {
                "angleDeg": float(c["angleDeg"]),
                "fitError": float(round(c["fitError"], 5)) if c.get("fitError") is not None else None,
                "sampleCount": int(c.get("sampleCount") or 0),
                "status": c.get("status"),
            }
            for c in best.get("pressureAngleCandidates") or []
        ],
        "fitError": float(round(best["fitError"], 5)),
        "fitErrorRelDepth": float(round(best.get("fitErrorRelDepth") or 0.0, 5)),
        "fitR2": float(round(best["fitR2"], 4)),
        "heightRatio": float(round(best["heightRatio"], 4)),
        "peakPurity": float(round(best.get("peakPurity") or 0.0, 4)),
        "confidence": float(round(best["confidence"], 3)),
        "helixAngleDeg": float(round(helix_deg, 3)) if helix_deg is not None else None,
        "helixMeasured": bool(helix_deg is not None),
        "helixMeta": helix_meta,
        "hintUsed": bool(best.get("hintUsed")),
        "warnings": warnings,
    })


def run(args, *,
        _abs_path, _analyze_tooth_loop, _component_or_combine, _draw_contour_sheet,
        _measure_helix_angle, _need, _raise, _standard_module_candidates, _tooth_axis_frame,
        _tooth_plane_point, math, mg, mio, np, os, ra, sw_com,):
    """mesh_tooth_profile 主体；依赖由 ops_reverse.py 入口注入以保持测试接缝。"""
    path = _abs_path(_need(args, "path"))
    ext = os.path.splitext(path)[1].lower()
    unit_scale = _parse_unit_scale(args, sw_com, math)
    glb_unit = str(args.get("glbUnit") or "m").strip().lower()
    loaded = _load_tooth_mesh(path, ext, unit_scale, glb_unit, mio, ra, np, _raise)
    tris, picked = _pick_triangles(loaded, args, sw_com, _component_or_combine, _raise)

    flat = np.asarray(tris, dtype=np.float64).reshape(-1, 3)
    axis = _resolve_axis(args, sw_com)
    axis_index = {"x": 0, "y": 1, "z": 2}[axis]
    a_min = float(np.min(flat[:, axis_index]))
    a_max = float(np.max(flat[:, axis_index]))
    span = a_max - a_min
    project2d, center3d, plane_normal = _tooth_axis_frame(axis)

    value, ratio_resolved, slice_source = _resolve_slice_value(
        args, axis, a_min, a_max, span, sw_com, math)
    params = _parse_tooth_params(args, sw_com, math)
    samples = params["samples"]

    mesh, section, warnings, closed_loops = _section_loops(
        path, tris, axis, value, plane_normal, _tooth_plane_point, mg, sw_com)
    cfg = _build_config(params, samples)
    base = _build_base_payload(
        path, picked, axis, value, ratio_resolved, slice_source,
        plane_normal, section, warnings, _tooth_plane_point, os)

    if not closed_loops:
        base["reason"] = "截面 %s=%.3f mm 没有闭合轮廓（可能落在空段/零件外）" % (axis, value)
        _append_slice_artifact(
            args, base, path, tris, axis, value, warnings,
            _abs_path, ra, os, _draw_contour_sheet)
        return base

    candidates = _build_candidates(params["profile_arg"], closed_loops)
    accepted, rejections = _evaluate_tooth_candidates(
        candidates, project2d, _analyze_tooth_loop, cfg, np)
    base["rejections"] = rejections
    if not accepted:
        base["reason"] = _no_accepted_reason(axis, value, closed_loops, rejections)
        _append_slice_artifact(
            args, base, path, tris, axis, value, warnings,
            _abs_path, ra, os, _draw_contour_sheet)
        return base

    accepted.sort(key=lambda r: float(r.get("confidence") or 0.0), reverse=True)
    best = accepted[0]
    internal = best["profile"] == "internal"
    teeth = int(best["teethCount"])
    r_tip = float(best["rTip"])
    r_root = float(best["rRoot"])
    r_pitch = float(best["rPitch"])
    tip_d, root_d, pitch_d = 2.0 * r_tip, 2.0 * r_root, 2.0 * r_pitch
    module_mm = 2.0 * r_pitch / teeth
    module_candidates, module_standard = _standard_module_candidates(module_mm, 3)

    helix_deg, helix_meta = _measure_and_warn(
        best, module_mm, params["module_hint"], warnings, tris, mesh, axis,
        a_min, a_max, (project2d, center3d, plane_normal), internal,
        teeth, r_pitch, value, cfg, _measure_helix_angle)

    center_mm = center3d(best["center2"][0], best["center2"][1], value)
    _apply_recognized_result(
        base, best, module_mm, module_candidates, module_standard,
        helix_deg, helix_meta, center_mm, internal,
        teeth, r_tip, r_root, r_pitch, tip_d, root_d, pitch_d,
        warnings, math)
    _append_slice_artifact(
        args, base, path, tris, axis, value, warnings,
        _abs_path, ra, os, _draw_contour_sheet)
    return base
