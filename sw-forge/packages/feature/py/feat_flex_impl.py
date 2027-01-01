# -*- coding: utf-8 -*-
"""feat_flex 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def _parse_flex_kind(args, _FLEX_TYPES, sw_com):
    kind = str(args.get("type") or "bend").strip().lower()
    if kind not in _FLEX_TYPES:
        raise sw_com.SwError("BAD_REQUEST：type 只认 %s（收到 %r）" % ("/".join(_FLEX_TYPES), kind))
    return kind


def _parse_flex_angle(args, sw_com):
    if args.get("angle_deg") is None:
        raise sw_com.SwError("BAD_REQUEST：缺 angle_deg（度）")
    try:
        angle_deg = float(args.get("angle_deg"))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：angle_deg 必须是数字") from exc
    if abs(angle_deg) < 1e-9:
        raise sw_com.SwError("BAD_REQUEST：angle_deg 不能为 0（SW 不会建特征）")
    return angle_deg


def _resolve_flex_axes(args, _vec3_arg, _vec3_unit, sw_com):
    rot = _vec3_unit(_vec3_arg(args.get("bend_axis"), (1.0, 0.0, 0.0), "bend_axis"), "bend_axis")
    tan = _vec3_unit(_vec3_arg(args.get("twist_axis"), (0.0, 0.0, 1.0), "twist_axis"), "twist_axis")
    if abs(sum(rot[i] * tan[i] for i in range(3))) > 0.999:
        raise sw_com.SwError("BAD_REQUEST：bend_axis 与 twist_axis 不能平行（要正交，第三轴 = cross）")
    rad = _vec3_unit([
        rot[1] * tan[2] - rot[2] * tan[1],
        rot[2] * tan[0] - rot[0] * tan[2],
        rot[0] * tan[1] - rot[1] * tan[0],
    ], "rad（bend_axis × twist_axis）")
    return rot, tan, rad


def _resolve_flex_pivot(args, bmin, bmax, _vec3_arg):
    if args.get("pivot_mm") is None:
        return [(bmin[i] + bmax[i]) / 2.0 for i in range(3)]
    return _vec3_arg(args.get("pivot_mm"), None, "pivot_mm")


def _select_body_indices(args, body_count, sw_com):
    raw_indices = args.get("body_indices")
    all_bodies = bool(args.get("all_bodies", args.get("all", False)))
    if all_bodies and raw_indices not in (None, "", []):
        raise sw_com.SwError("BAD_REQUEST：all_bodies=true 与 body_indices 二选一，不要同时传")
    if all_bodies:
        return list(range(body_count))
    if raw_indices not in (None, "", []):
        if isinstance(raw_indices, (int, str)):
            raw_indices = [raw_indices]
        try:
            selected_indices = []
            for value in raw_indices:
                idx = int(value)
                if idx < 0 or idx >= body_count:
                    raise IndexError(idx)
                if idx not in selected_indices:
                    selected_indices.append(idx)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "BAD_REQUEST：body_indices 必须是 0..%d 的整数索引列表（收到 %r）"
                % (body_count - 1, args.get("body_indices"))) from exc
        if not selected_indices:
            raise sw_com.SwError("BAD_REQUEST：body_indices 不能为空")
        return selected_indices
    return [0]


def _extreme_trim_extents(bodies, selected_indices, pivot, tan, MM):
    """用 IBody2.GetExtremePoint 取沿 twist_axis 两侧到 pivot 的精确距离（mm）。"""
    seq = []
    for s in (-1.0, 1.0):
        best_proj = None
        for body_idx in selected_indices:
            res = bodies[body_idx].GetExtremePoint(s * tan[0], s * tan[1], s * tan[2])
            if not res or not res[0]:
                raise ValueError("body[%d].GetExtremePoint 返回 %r" % (body_idx, res))
            proj = (
                (res[1] - pivot[0] * MM) * tan[0]
                + (res[2] - pivot[1] * MM) * tan[1]
                + (res[3] - pivot[2] * MM) * tan[2]
            )
            if best_proj is None or (s < 0 and proj < best_proj) or (s > 0 and proj > best_proj):
                best_proj = proj
        seq.append(best_proj)
    # seq 是米；MM = mm→m（0.001），反向换算要 /MM
    return -seq[0] / MM, seq[1] / MM


def _bbox_trim_extents(bmin, bmax, pivot, tan):
    """GetExtremePoint 不可用时退回包围盒 8 角点投影极值。"""
    proj = []
    for cx in (bmin[0], bmax[0]):
        for cy in (bmin[1], bmax[1]):
            for cz in (bmin[2], bmax[2]):
                proj.append(
                    (cx - pivot[0]) * tan[0] + (cy - pivot[1]) * tan[1] + (cz - pivot[2]) * tan[2]
                )
    return -min(proj), max(proj)


def _resolve_trim_extents(args, bodies, selected_indices, pivot, bmin, bmax,
                          tan, MM, sw_com):
    """计算自动修剪距离并解析显式覆盖值，返回 (neg_mm, pos_mm, left_mm, right_mm)。"""
    # 自动修剪值 = 选中实体沿 twist_axis 两侧到 pivot 的**精确**距离（mm）。
    # 优先用 IBody2.GetExtremePoint(±tan) 取真实极值点（返回米，精度 1e-15）；
    # GetPartBox 的包围盒会虚胖 ~0.0002mm（扭曲后 1000 → 1000.0002），拿它算 trim 会偏。
    # 实测 bend 360° 对修剪面位置极敏感：trim=500 正常（V 405453.66，bbox 363.12×80.85×383.03
    # = 模板值）；bbox 派生的 500.0001 也能出体积但 bbox 变成 363.63×81.81×383.68；
    # 499.9999 / 500.001 → 质量属性全 0 的坏壳（面还在、面积 172241）；500.01 → 0；499.5 → 404628.7。
    # 所以自动值必须精确落在实体端面上，不内收也不外扩。
    neg_mm = pos_mm = None
    try:
        neg_mm, pos_mm = _extreme_trim_extents(
            bodies, selected_indices, pivot, tan, MM)
    except Exception:  # noqa: BLE001
        neg_mm = pos_mm = None
    if neg_mm is None or pos_mm is None:
        # 兜底：GetExtremePoint 不可用时退回包围盒 8 角点投影极值（略虚胖，bend 可能出坏壳，回包会带 warning）
        neg_mm, pos_mm = _bbox_trim_extents(bmin, bmax, pivot, tan)
    if neg_mm <= 1e-6 or pos_mm <= 1e-6:
        raise sw_com.SwError(
            "BAD_REQUEST：pivot 落在实体边界上或实体全在一侧，自动修剪距离无效；"
            "请给 pivot_mm（实体中间）或显式传 left_trim_mm / right_trim_mm")
    left_mm = float(args.get("left_trim_mm")) if args.get("left_trim_mm") is not None else neg_mm
    right_mm = float(args.get("right_trim_mm")) if args.get("right_trim_mm") is not None else pos_mm
    if left_mm <= 0 or right_mm <= 0:
        raise sw_com.SwError(
            "BAD_REQUEST：left_trim_mm / right_trim_mm 必须是正数（修剪面到三重轴原点的距离，毫米；"
            "传 0 或负数 SW 直接返回 None）")
    return neg_mm, pos_mm, left_mm, right_mm


def _select_flex_bodies(doc, bodies, selected_indices, _clear_selection, sw_com):
    failed_index = None
    for order, body_idx in enumerate(selected_indices):
        try:
            selected = bool(bodies[body_idx].Select(order > 0, 1))
        except Exception:  # noqa: BLE001
            selected = False
        if not selected:
            failed_index = body_idx
            break
    if failed_index is not None:
        _clear_selection(doc)
        raise sw_com.SwError(
            "SELECT_FAILED：选不中实体 body[%d]（body.Select(appended, 1) 返回 False；"
            "请求索引 %s）" % (failed_index, selected_indices))


def _insert_flex_feature(doc, args, kind, rot, tan, rad, angle_rad, pivot,
                         left_mm, right_mm, MM, _FLEX_TYPES, _clear_selection, sw_com):
    try:
        feat = sw_com._value(
            doc.FeatureManager, "InsertFlexFeature",
            rot[0], rot[1], rot[2], tan[0], tan[1], tan[2], rad[0], rad[1], rad[2],
            angle_rad,
            pivot[0] * MM, pivot[1] * MM, pivot[2] * MM,
            _FLEX_TYPES[kind],
            left_mm * MM, right_mm * MM,
            bool(args.get("hard_edges", True)),
        )
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("FLEX_FAILED：InsertFlexFeature 抛异常（%s）" % exc) from exc
    _clear_selection(doc)
    try:
        doc.ForceRebuild3(False)
    except Exception:  # noqa: BLE001
        pass
    return feat


def _check_flex_created(feat, grew, ftype, feature_before, feature_after,
                        name, sw_com):
    if feat is None or (not grew and ftype != "Bending"):
        raise sw_com.SwError(
            "FLEX_FAILED：InsertFlexFeature 没建出特征（返回 %s，特征树 %s → %s，最后特征 %s/%s）。"
            "多半是修剪距离落到同一侧/为 0，或者两个轴算出来退化"
            % ("None" if feat is None else "对象", feature_before, feature_after, name, ftype))


def _flex_volume_warning(before_vol, after_vol):
    if before_vol and (not after_vol or after_vol <= 0):
        return ("变形后质量属性为 0（实体面还在但质量属性算不出来，多半是修剪面没落在实体端面、"
                "变形后自交成坏壳）——请核对 left_trim_mm / right_trim_mm 与 pivot_mm")
    return None


def _build_flex_response(args, kind, angle_deg, rot, tan, rad, pivot,
                         left_mm, right_mm, selected_indices, body_count,
                         feature_before, feature_after, name, ftype,
                         before_vol, after_vol, box, snap, warning,
                         _FLEX_LABEL):
    return {
        "ok": True,
        "op": "flex",
        "flexType": kind,
        "flexLabel": _FLEX_LABEL[kind],
        "feature": name,
        "featureType": ftype,
        "angleDeg": angle_deg,
        "axes": {"bend": [round(c, 6) for c in rot],
                 "twist": [round(c, 6) for c in tan],
                 "third": [round(c, 6) for c in rad]},
        "pivotMm": [round(c, 4) for c in pivot],
        "trimMm": {"left": round(left_mm, 4), "right": round(right_mm, 4)},
        "hardEdges": bool(args.get("hard_edges", True)),
        "affectedBodies": selected_indices,
        "bodyCount": body_count,
        "multiBody": len(selected_indices) > 1,
        "featureCountBefore": feature_before,
        "featureCountAfter": feature_after,
        "volumeBeforeMm3": before_vol,
        "volumeMm3": after_vol,
        "bboxBeforeMm": box.get("size_mm"),
        "bboxAfterMm": (snap.get("bbox") or {}).get("size_mm"),
        "warning": warning,
        "message": "Flex %s %.4g° 已生成：%s（%s）%s" % (
            _FLEX_LABEL[kind], angle_deg, name or "?", ftype or "?",
            ("；⚠ " + warning) if warning else ""),
    }


def run(args, *,
        MM, _FLEX_LABEL, _FLEX_TYPES, _clear_selection, _feature_count, _geom_snapshot,
        _last_feature_info, _sw, _target_doc, _vec3_arg, _vec3_unit, math, sw_com,):
    """feat_flex 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    kind = _parse_flex_kind(args, _FLEX_TYPES, sw_com)
    angle_deg = _parse_flex_angle(args, sw_com)
    rot, tan, rad = _resolve_flex_axes(args, _vec3_arg, _vec3_unit, sw_com)

    before_snap = _geom_snapshot(doc)
    box = before_snap.get("bbox") or {}
    bmin, bmax = box.get("min_mm"), box.get("max_mm")
    if not bmin or not bmax:
        raise sw_com.SwError("NO_BODY：没有实体或量不到包围盒，Flex 无从下手")
    pivot = _resolve_flex_pivot(args, bmin, bmax, _vec3_arg)

    bodies = sw_com._value(doc, "GetBodies2", 0, True) or []
    if not bodies:
        raise sw_com.SwError("NO_BODY：活动文档没有实体体（GetBodies2 为空）")
    body_count = len(bodies)
    selected_indices = _select_body_indices(args, body_count, sw_com)
    _, _, left_mm, right_mm = _resolve_trim_extents(
        args, bodies, selected_indices, pivot, bmin, bmax, tan, MM, sw_com)

    feature_before = _feature_count(doc)
    _clear_selection(doc)
    _select_flex_bodies(doc, bodies, selected_indices, _clear_selection, sw_com)

    angle_rad = math.radians(angle_deg)
    feat = _insert_flex_feature(
        doc, args, kind, rot, tan, rad, angle_rad, pivot, left_mm, right_mm,
        MM, _FLEX_TYPES, _clear_selection, sw_com)

    feature_after = _feature_count(doc)
    name, ftype = _last_feature_info(doc)
    snap = _geom_snapshot(doc)
    grew = (feature_before is not None and feature_after is not None
            and feature_after > feature_before)
    _check_flex_created(
        feat, grew, ftype, feature_before, feature_after, name, sw_com)

    after_vol = snap.get("volume_mm3")
    before_vol = before_snap.get("volume_mm3")
    warning = _flex_volume_warning(before_vol, after_vol)
    return _build_flex_response(
        args, kind, angle_deg, rot, tan, rad, pivot, left_mm, right_mm,
        selected_indices, body_count, feature_before, feature_after, name,
        ftype, before_vol, after_vol, box, snap, warning, _FLEX_LABEL)
