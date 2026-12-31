# -*- coding: utf-8 -*-
"""ref_trace 编排实现（从 ops_ref.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _as_path, _build_mask, _build_ref_plan, _build_turn_section, _comp_mask, _crop_box,
        _detect_hole_patterns, _fail, _feature_record, _find_holes, _fit_down,
        _fit_primitive, _flag, _font, _int, _load_rgb, _model_to_preview_px, _moore_boundary,
        _num, _pair, _parse_face_size, _parse_quad, _parse_scale_details, _pil, _present,
        _primitive_outline_mm, _rectify_image, _select_components, _smooth_circular,
        _work_to_model, json, math,):
    """ref_trace 主体；依赖由 ops_ref.py 入口注入以保持测试接缝。"""
    Image, _, ImageDraw, _, _ = _pil()
    image_path = _as_path(args.get("image"), "image")
    patterns_on = _flag(args.get("patterns", False))
    pattern_tol = None
    if _present(args.get("pattern_tol_mm")):
        pattern_tol = _num(args.get("pattern_tol_mm"), 0.2, "pattern_tol_mm")
        if not math.isfinite(pattern_tol) or pattern_tol <= 0:
            _fail("BAD_REQUEST", "pattern_tol_mm 必须 > 0 且有限")
    raw_quad = args.get("quad")
    raw_face = args.get("face_size_mm")
    has_quad = _present(raw_quad)
    has_face = _present(raw_face)
    if has_quad != has_face:
        _fail("BAD_REQUEST", "quad 与 face_size_mm 必须同时提供")
    quad_pts = None
    quad_flat = None
    face_size = None
    rectified_size = None
    if has_quad:
        if _present(args.get("crop")):
            _fail("BAD_REQUEST", "quad 透视校正已限定平面，不能与 crop 同时使用")
        if (_present(args.get("scale")) or _present(args.get("span"))
                or _present(args.get("scale_mm_per_px"))):
            _fail("BAD_REQUEST", "quad/face_size_mm 不能与 scale/span 同时使用")
        if _present(args.get("seed_px")):
            _fail("BAD_REQUEST", "quad 校正模式不支持 seed_px，请用 component=largest 或 all")
        im, source_size, crop_origin = _load_rgb(image_path, crop=None)
        quad_pts = _parse_quad(raw_quad, source_size)
        face_w, face_h = _parse_face_size(raw_face)
        face_size = [face_w, face_h]
        quad_flat = [float(v) for p in quad_pts for v in p]
        im, rectified_size, mm_per_px_quad = _rectify_image(im, quad_pts, face_w, face_h)
        crop = None
        crop_origin = [0, 0]
        scale_info = {"mm_per_px": mm_per_px_quad, "mode": "quad",
                      "anchor_mm": float(face_w), "note": "quad/face_size_mm 透视校正"}
        mm_per_px = mm_per_px_quad
    else:
        crop = _crop_box(args.get("crop"))
        im, source_size, crop_origin = _load_rgb(image_path, crop=crop)
        scale_info = _parse_scale_details(args)
        mm_per_px = scale_info["mm_per_px"]
    max_side = _int(args.get("max_side", 0), 0, "max_side")
    scaled = False
    scale_ratio = 1.0
    if max_side > 0 and max(im.size) > max_side:
        scale_ratio = float(max_side) / float(max(im.size))
        im = _fit_down(im, max_side)
        scaled = True
    raw_mode = args.get("mode", "threshold")
    mode_key = str(raw_mode or "threshold").strip().lower()
    mode_is_turn = mode_key in ("turn", "turning", "revolve")
    turn_on = _flag(args.get("turn", False)) or mode_is_turn
    if turn_on and patterns_on:
        _fail("BAD_REQUEST", "mode=turn/turn 与 patterns 互斥，不能同时使用")
    seg_mode = "threshold" if mode_is_turn else raw_mode
    mode = seg_mode
    mask = _build_mask(
        im, mode=seg_mode,
        threshold=args.get("threshold", 180),
        polarity=args.get("polarity", "bright"),
        bg_tol=args.get("bg_tol", 14),
        bg_color=args.get("bg_color"),
    )
    min_area = max(1, _int(args.get("min_area", 32), 32, "min_area"))
    connectivity = _int(args.get("connectivity", 4), 4, "connectivity")
    keep = args.get("component", args.get("keep", "largest"))
    seed = args.get("seed_px")
    seed_label = None
    if seed not in (None, ""):
        seed = _pair(seed, [0, 0], "seed_px")
        seed_label = list(seed)
        # 输入 seed 用原图坐标；换算到裁切/缩放后的工作图坐标。
        sx = (seed[0] - crop_origin[0]) * scale_ratio
        sy = (seed[1] - crop_origin[1]) * scale_ratio
        seed = [int(round(sx)), int(round(sy))]
    selected = _select_components(mask, keep=keep, seed_px=seed,
                                  min_area=min_area, connectivity=connectivity,
                                  seed_label=seed_label)
    calibration = {
        "mode": scale_info["mode"],
        "quad_px": quad_flat,
        "face_size_mm": face_size,
        "mm_per_px": mm_per_px,
        "rectified_size_px": rectified_size,
        "pixel_space": "rectified" if has_quad else "original",
    }
    pixel_space = calibration["pixel_space"]
    origin = _pair(args.get("origin_px"), [0, 0], "origin_px")
    offset = _pair(args.get("offset_mm", args.get("offset")), [0, 0], "offset_mm")
    flip_y = args.get("flip_y", True)
    if isinstance(flip_y, str):
        flip_y = flip_y.strip().lower() not in ("false", "0", "no", "off")
    mirror_x = bool(args.get("mirror_x", False))
    smooth = _int(args.get("smooth", 7), 7, "smooth")
    smooth_passes = _int(args.get("smooth_passes", 3), 3, "smooth_passes")
    max_points = _int(args.get("max_points", 120), 120, "max_points")
    tolerance_px = _num(args.get("tolerance_px", args.get("tolerance")), 1.8,
                        "tolerance_px")
    if tolerance_px <= 0:
        _fail("BAD_REQUEST", "tolerance_px 必须 > 0")
    round_dp = _int(args.get("round_dp", 2), 2, "round_dp")
    px_mm = mm_per_px / scale_ratio

    if turn_on:
        bore_mm = None
        if _present(args.get("bore_mm")):
            bore_mm = _num(args.get("bore_mm"), 0.0, "bore_mm")
            if not math.isfinite(bore_mm) or bore_mm < 0:
                _fail("BAD_REQUEST", "bore_mm 必须是 >= 0 的有限数字")
        comps_turn = _select_components(mask, keep="largest", min_area=min_area,
                                        connectivity=connectivity)
        comp_t = comps_turn[0]
        section_mm, turning = _build_turn_section(
            mask, comp_t, min_area, connectivity, px_mm, bore_mm, round_dp)
        features = [{
            "id": 0, "role": "outer", "parent_id": None, "contour_id": 0,
            "type": "revolve_section",
            "x": 0.0, "y": 0.0,
            "w": turning["length_mm"],
            "h": round(2.0 * turning["max_radius_mm"], round_dp),
            "d": None, "r": None, "angle": None,
            "length": turning["length_mm"],
            "width": round(2.0 * turning["max_radius_mm"], round_dp),
            "points": section_mm,
            "fit": {"rms_px": turning["symmetry_mean_px"],
                    "max_px": turning["symmetry_max_px"]},
        }]
        contour_roles = ["outer"]
        plan = _build_ref_plan(
            image_path, source_size, crop, calibration, scale_info, mm_per_px,
            features, args, smooth, smooth_passes, max_points, tolerance_px,
            patterns=None, turn=turning)
        out_path = None
        if args.get("out") not in (None, ""):
            out_path = _as_path(args.get("out"), "out", must_exist=False)
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(section_mm, fh, ensure_ascii=False)
        plan_path = None
        if args.get("plan_out") not in (None, ""):
            plan_path = _as_path(args.get("plan_out"), "plan_out", must_exist=False)
            with open(plan_path, "w", encoding="utf-8") as fh:
                json.dump(plan, fh, ensure_ascii=False, indent=2)
        report_path = None
        if args.get("report_out") not in (None, ""):
            report_path = _as_path(args.get("report_out"), "report_out", must_exist=False)
            report = {
                "source_sha256": plan["source"]["sha256"],
                "calibration": calibration,
                "plan": plan,
                "features": features,
                "assumptions": plan["assumptions"],
                "warnings": [],
            }
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
        preview_path = None
        if args.get("preview_out") not in (None, ""):
            preview_path = _as_path(args.get("preview_out"), "preview_out", must_exist=False)
            base = im.copy()
            draw = ImageDraw.Draw(base)
            tx0, ty0, tx1, ty1 = comp_t["bbox"]
            cy_px = ty0 + (ty1 - ty0) / 2.0
            cx_px = tx0 + (tx1 - tx0) / 2.0
            draw.line([(tx0, cy_px), (tx1, cy_px)], fill=(255, 210, 64), width=2)
            for sign in (-1.0, 1.0):
                poly = [(cx_px + p[0] / px_mm, cy_px + sign * p[1] / px_mm) for p in section_mm]
                if len(poly) >= 2:
                    draw.line(poly, fill=(80, 170, 255), width=2)
            base.save(preview_path, "PNG")
        data = {
            "out": out_path,
            "plan_out": plan_path,
            "report_out": report_path,
            "preview": preview_path,
            "contour_count": 1,
            "point_count": len(section_mm),
            "points": section_mm,
            "contours": [],
            "features": features,
            "contour_roles": contour_roles,
            "feature_count": 1,
            "hole_count": 0,
            "tolerance_px": tolerance_px,
            "source_size": source_size,
            "crop_px": crop,
            "scale_mm_per_px": mm_per_px,
            "origin_px": origin,
            "flip_y": flip_y,
            "mirror_x": mirror_x,
            "mode": "turn",
            "calibration": calibration,
            "pixel_space": pixel_space,
            "plan": plan,
            "section_mm": section_mm,
            "turning": turning,
        }
        return data

    contours = []
    features = []
    contour_roles = []
    feature_id = 0
    for cid, comp in enumerate(selected):
        cmask = _comp_mask(comp, mask.size)
        boundary = _moore_boundary(cmask)
        raw_work = [[float(x), float(y)] for x, y in boundary]
        raw_mm = [_work_to_model(lx, ly, scale_ratio, crop_origin, origin, offset,
                                 mm_per_px, flip_y, mirror_x) for lx, ly in raw_work]
        pts = _smooth_circular(list(raw_work), smooth, smooth_passes)
        if max_points > 0 and len(pts) > max_points:
            step = max(1, len(pts) // max_points)
            pts = pts[::step]
        px_global = []
        mm_pts = []
        poly_mm = []
        for lx, ly in pts:
            # 工作图坐标 → 原图坐标（/scale_ratio 抵消 max_side 缩放）。
            gx = lx / scale_ratio + crop_origin[0]
            gy = ly / scale_ratio + crop_origin[1]
            px_global.append([round(gx, 2), round(gy, 2)])
            mx, my = _work_to_model(lx, ly, scale_ratio, crop_origin, origin, offset,
                                    mm_per_px, flip_y, mirror_x)
            mm_pts.append([round(mx, round_dp), round(my, round_dp)])
            poly_mm.append([mx, my])
        bx = [p[0] for p in mm_pts]
        by = [p[1] for p in mm_pts]
        bbox_local = comp["bbox"]
        contours.append({
            "id": cid,
            "area_px": comp["area"],
            "bbox_px": [round(bbox_local[0] / scale_ratio + crop_origin[0], 2),
                        round(bbox_local[1] / scale_ratio + crop_origin[1], 2),
                        round(bbox_local[2] / scale_ratio + crop_origin[0], 2),
                        round(bbox_local[3] / scale_ratio + crop_origin[1], 2)],
            "point_count": len(mm_pts),
            "points_mm": mm_pts,
            "points_px": px_global,
            "bbox_mm": [round(min(bx), round_dp), round(min(by), round_dp),
                        round(max(bx), round_dp), round(max(by), round_dp)],
        })
        outer_res = _fit_primitive(raw_mm, poly_mm, px_mm, tolerance_px)
        features.append(_feature_record(feature_id, "outer", None, cid,
                                        outer_res, round_dp))
        contour_roles.append("outer")
        outer_feature_id = feature_id
        feature_id += 1

        # 同一连通域 bbox 内取反 → 不触边的内部孔洞，逐个拟合并挂在 outer 下。
        for hcomp in _find_holes(mask, comp, min_area, connectivity):
            hcmask = _comp_mask(hcomp, mask.size)
            hboundary = _moore_boundary(hcmask)
            hraw_work = [[float(x), float(y)] for x, y in hboundary]
            hraw_mm = [_work_to_model(lx, ly, scale_ratio, crop_origin, origin, offset,
                                      mm_per_px, flip_y, mirror_x)
                       for lx, ly in hraw_work]
            hpts = _smooth_circular(list(hraw_work), smooth, smooth_passes)
            if max_points > 0 and len(hpts) > max_points:
                hstep = max(1, len(hpts) // max_points)
                hpts = hpts[::hstep]
            hpoly_mm = [_work_to_model(lx, ly, scale_ratio, crop_origin, origin,
                                       offset, mm_per_px, flip_y, mirror_x)
                        for lx, ly in hpts]
            hole_res = _fit_primitive(hraw_mm, hpoly_mm, px_mm, tolerance_px)
            features.append(_feature_record(feature_id, "hole", outer_feature_id,
                                            cid, hole_res, round_dp))
            contour_roles.append("hole")
            feature_id += 1

    patterns = None
    if patterns_on:
        patterns = _detect_hole_patterns(features, round_dp, px_mm,
                                         pattern_tol_mm=pattern_tol)
        for pidx, pat in enumerate(patterns):
            for f in features:
                if f["id"] in pat["hole_ids"]:
                    f["pattern_id"] = pidx
                    f["pattern_index"] = pidx
                    f["pattern_of"] = pat["kind"]
                    f["pattern"] = dict(pat)

    single = len(contours) == 1
    out_path = None
    if args.get("out") not in (None, ""):
        out_path = _as_path(args.get("out"), "out", must_exist=False)
        payload = contours[0]["points_mm"] if single else [c["points_mm"] for c in contours]
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
    preview_path = None
    if args.get("preview_out") not in (None, ""):
        preview_path = _as_path(args.get("preview_out"), "preview_out", must_exist=False)
        # 预览画在裁切/缩放后的工作图上；轮廓与拟合基元统一经模型坐标反算回工作图像素。
        base = im.copy()
        draw = ImageDraw.Draw(base)
        palette = [(255, 64, 64), (64, 220, 120), (255, 210, 64), (80, 170, 255)]
        for ci, c in enumerate(contours):
            pts = []
            for lx, ly in c["points_px"]:
                gx = lx - crop_origin[0]
                gy = ly - crop_origin[1]
                pts.append((gx * scale_ratio, gy * scale_ratio))
            if len(pts) < 2:
                continue
            pts.append(pts[0])
            color = palette[ci % len(palette)]
            try:
                draw.line(pts, fill=color, width=2)
            except Exception:  # noqa: BLE001
                pass
            if len(pts) <= 220:
                for px, py in pts:
                    draw.ellipse([px - 2, py - 2, px + 2, py + 2], fill=color)
        # T9：外轮廓与孔分色画拟合基元 + 中心标 id/残差
        label_font = _font(12)
        for f in features:
            is_hole = f.get("role") == "hole"
            color = (255, 170, 64) if is_hole else (64, 220, 120)
            outline = _primitive_outline_mm(f)
            if len(outline) >= 2:
                pts = []
                for pmx, pmy in outline:
                    wx, wy = _model_to_preview_px(
                        pmx, pmy, scale_ratio, crop_origin, origin, offset,
                        mm_per_px, flip_y, mirror_x)
                    pts.append((wx, wy))
                try:
                    draw.line(pts + [pts[0]], fill=color, width=2)
                except Exception:  # noqa: BLE001
                    pass
            cx, cy = f.get("x"), f.get("y")
            if cx is None or cy is None:
                continue
            px, py = _model_to_preview_px(
                float(cx), float(cy), scale_ratio, crop_origin, origin, offset,
                mm_per_px, flip_y, mirror_x)
            try:
                draw.ellipse([px - 3, py - 3, px + 3, py + 3], fill=color)
            except Exception:  # noqa: BLE001
                pass
            if label_font is None:
                continue
            fit = f.get("fit") or {}
            label = "#%d %s e=%.2f/%.2f" % (
                int(f.get("id", 0)), str(f.get("type", "?")),
                float(fit.get("rms_px", 0.0)), float(fit.get("max_px", 0.0)))
            try:
                tx, ty = int(px + 4), int(py - 16)
                tb = draw.textbbox((tx, ty), label, font=label_font)
                if tb[2] > base.width - 2:
                    tx = max(2, base.width - (tb[2] - tb[0]) - 4)
                if tb[3] > base.height - 2:
                    ty = max(2, base.height - (tb[3] - tb[1]) - 4)
                tb = draw.textbbox((tx, ty), label, font=label_font)
                draw.rectangle([tb[0] - 2, tb[1] - 1, tb[2] + 2, tb[3] + 1],
                               fill=(16, 18, 24))
                draw.text((tx, ty), label, font=label_font, fill=color)
            except Exception:  # noqa: BLE001
                pass
        total_pts = sum(c["point_count"] for c in contours)
        caption = "ref_trace: %d contour(s), %d feature(s), %d pts" % (
            len(contours), len(features), total_pts)
        try:
            bar_h = 28
            draw.rectangle([0, 0, base.width, bar_h], fill=(16, 18, 24))
            font = _font(15, bold=True)
            if font:
                draw.text((8, 4), caption, font=font, fill=(240, 244, 250))
        except Exception:  # noqa: BLE001
            pass
        if max(base.size) > 1200:
            base = _fit_down(base, 1200)
        base.save(preview_path, "PNG")

    plan = _build_ref_plan(
        image_path, source_size, crop, calibration, scale_info, mm_per_px,
        features, args, smooth, smooth_passes, max_points, tolerance_px,
        patterns=patterns)
    plan_path = None
    if args.get("plan_out") not in (None, ""):
        plan_path = _as_path(args.get("plan_out"), "plan_out", must_exist=False)
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, ensure_ascii=False, indent=2)
    report_path = None
    if args.get("report_out") not in (None, ""):
        report_path = _as_path(args.get("report_out"), "report_out", must_exist=False)
        warnings = []
        if patterns_on and not patterns:
            warnings.append("patterns=true 未识别到满足容差的同径孔组，全部保留为独立孔")
        for f in features:
            fit = f.get("fit") or {}
            if (f.get("type") == "poly"
                    and float(fit.get("max_px", 0.0)) > float(tolerance_px)):
                warnings.append(
                    "feature #%d poly 拟合 max=%.3fpx 超过 tolerance_px=%.2f，已回落为 poly 兜底"
                    % (int(f.get("id", 0)), float(fit.get("max_px", 0.0)), float(tolerance_px)))
        report = {
            "source_sha256": plan["source"]["sha256"],
            "calibration": calibration,
            "plan": plan,
            "features": features,
            "assumptions": plan["assumptions"],
            "warnings": warnings,
        }
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)

    data = {
        "out": out_path,
        "plan_out": plan_path,
        "report_out": report_path,
        "preview": preview_path,
        "contour_count": len(contours),
        "point_count": contours[0]["point_count"] if single else sum(c["point_count"] for c in contours),
        "points": contours[0]["points_mm"] if single else None,
        "contours": contours,
        "features": features,
        "contour_roles": contour_roles,
        "feature_count": len(features),
        "hole_count": sum(1 for r in contour_roles if r == "hole"),
        "tolerance_px": tolerance_px,
        "source_size": source_size,
        "crop_px": crop,
        "scale_mm_per_px": mm_per_px,
        "origin_px": origin,
        "flip_y": flip_y,
        "mirror_x": mirror_x,
        "mode": mode,
        "calibration": calibration,
        "pixel_space": pixel_space,
        "plan": plan,
    }
    if patterns is not None:
        data["patterns"] = patterns
    return data
