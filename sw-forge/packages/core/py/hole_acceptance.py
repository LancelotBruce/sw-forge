# -*- coding: utf-8 -*-
"""T54 孔位验收：按期望清单对照真实圆柱面/孔口弧边几何，识别相贯截断孔。

纯规则模块（不碰 COM，便于离线回归）：
  - normalize_specs(raw)         期望清单 → 扁平孔规格列表（支持分组 positions / holes）
  - evaluate(raw_or_specs, obs)  对照 hole_observations 输出逐孔验收
  - summarize(result)            汇总（可选）

状态口径（sw-forge.hole-acceptance.v1）：
  blind         盲孔，圆柱面+孔底完整、深度达标
  through       通孔，圆柱面贯穿期望深度且孔口存在
  intersect_open 相贯截断孔：孔存在，但侧壁/孔底被相交空腔或别的孔截断（需证据）
  missing       未找到对应圆柱面
  partial       半孔/深度不足/侧壁覆盖不足/直径偏差（未达验收）
  offset        圆柱面存在但轴线位置超差（未达验收）
"""
from __future__ import annotations

import math

SCHEMA = "sw-forge.hole-acceptance.v1"
ACCEPTED = ("blind", "through", "intersect_open")
FAILED = ("missing", "partial", "offset")


def _num(v, default=None):
    try:
        if isinstance(v, bool):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _vec3(v):
    if isinstance(v, dict):
        for k in ("x", "y", "z"):
            if k not in v:
                break
        else:
            v = [v["x"], v["y"], v["z"]]
    if isinstance(v, (list, tuple)) and len(v) >= 3:
        out = [_num(v[0]), _num(v[1]), _num(v[2])]
        if all(x is not None for x in out):
            return out
    return None


def _first(d, keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _first_any(d, keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k], k
    return None, None


def _norm_dir(v):
    v = _vec3(v)
    if not v:
        return None
    n = math.sqrt(sum(x * x for x in v))
    if n < 1e-12:
        return None
    return [x / n for x in v]


def _as_bool(v, default=False):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on", "through", "通", "通孔"):
        return True
    if s in ("0", "false", "no", "off", "blind", "盲孔"):
        return False
    return default


def _norm_one(raw, common, idx, count_ctx):
    if not isinstance(raw, dict):
        raise ValueError("孔期望规格必须是对象")
    merged = dict(common)
    for k, v in raw.items():
        if k in ("positions", "holes", "specs", "groups"):
            continue
        merged[k] = v

    axis = _norm_dir(_first(merged, ("axis", "axisDir", "axis_dir", "direction", "dir")))
    if axis is None:
        raise ValueError("期望孔 %s 缺少或非法 axis（需 3 元方向向量）" % count_ctx)
    start = _vec3(_first(merged, (
        "start_mm", "startMm", "position_mm", "positionMm", "position",
        "center_mm", "centerMm", "center", "point_mm", "pointMm")))
    if start is None:
        raise ValueError("期望孔 %s 缺少或非法起点 start_mm/position_mm" % count_ctx)
    diameter = _num(_first_any(merged, ("diameterMm", "diameter_mm", "diameter", "diaMm", "dia_mm", "dia"))[0])
    if diameter is None or diameter <= 0:
        raise ValueError("期望孔 %s 缺少或非法直径 diameterMm" % count_ctx)
    depth = _num(_first_any(merged, ("depthMm", "depth_mm", "depth", "drillDepthMm", "drill_depth_mm"))[0])
    if depth is None or depth <= 0:
        raise ValueError("期望孔 %s 缺少或非法深度 depthMm" % count_ctx)
    mode = _first(merged, ("mode", "type", "holeType", "hole_type"))
    through = _as_bool(_first(merged, ("through", "is_through", "throughAll", "through_all")), default=False)
    if isinstance(mode, str):
        if mode.strip().lower() in ("through", "through_all", "通孔", "通"):
            through = True
        elif mode.strip().lower() in ("blind", "盲孔", "盲"):
            through = False
    pos_tol = _num(_first(merged, (
        "positionToleranceMm", "position_tolerance_mm", "positionTolMm", "position_tol_mm",
        "position_tol")), 0.5)
    rad_tol = _num(_first(merged, (
        "radiusToleranceMm", "radius_tolerance_mm", "radiusTolMm", "radius_tol_mm",
        "diameter_tolerance_mm")), 0.15)
    depth_tol = _num(_first(merged, (
        "depthToleranceMm", "depth_tolerance_mm", "depthTolMm", "depth_tol_mm")), 0.35)
    rim_pass = _num(_first(merged, (
        "rimPassDeg", "rim_pass_deg", "rimCoveragePassDeg")), 350.0)
    label = str(_first(merged, ("name", "group", "label", "id")) or "H")
    pos = [round(float(x), 4) for x in start]
    return {
        "id": str(_first(merged, ("id", "name")) or ("%s#%d" % (label, idx))),
        "group": str(_first(merged, ("group", "name", "label")) or ""),
        "startMm": pos,
        "axis": [round(float(x), 8) for x in axis],
        "diameterMm": round(float(diameter), 4),
        "radiusMm": round(float(diameter) / 2.0, 4),
        "depthMm": round(float(depth), 4),
        "through": bool(through),
        "mode": "through" if through else "blind",
        "positionToleranceMm": max(0.0, pos_tol if pos_tol is not None else 0.5),
        "radiusToleranceMm": max(0.0, rad_tol if rad_tol is not None else 0.15),
        "depthToleranceMm": max(0.0, depth_tol if depth_tol is not None else 0.35),
        "rimPassDeg": min(360.0, max(180.0, rim_pass if rim_pass is not None else 350.0)),
    }


def normalize_specs(raw):
    """把多种写法归一成扁平期望孔列表；非法输入抛 ValueError（附可读原因）。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        raise ValueError("holeExpectations 需为对象或数组，不接受裸字符串")
    groups = []
    if isinstance(raw, list):
        groups = raw
    elif isinstance(raw, dict):
        inner = _first(raw, ("groups", "holes", "specs"))
        if isinstance(inner, list):
            common = {k: v for k, v in raw.items() if k not in ("groups", "holes", "specs")}
            for item in inner:
                if isinstance(item, dict):
                    # group-level holes 可各自覆写公共字段
                    merged = dict(common)
                    merged.update(item)
                    groups.append(merged)
                else:
                    raise ValueError("holeExpectations.holes/groups 的条目必须是对象")
        else:
            groups = [raw]
    else:
        raise ValueError("holeExpectations 需为对象或数组")

    specs = []
    for gi, group in enumerate(groups):
        if not isinstance(group, dict):
            raise ValueError("holeExpectations 第 %d 组不是对象" % (gi + 1))
        positions = _first(group, ("positions", "points", "starts"))
        if isinstance(positions, list) and positions:
            common = {k: v for k, v in group.items() if k not in ("positions", "points", "starts")}
            label = str(_first(common, ("name", "group", "label", "id")) or ("G%d" % (gi + 1)))
            for pi, pt in enumerate(positions):
                item = dict(common)
                item.setdefault("start_mm", pt)
                # 每个孔默认独立 id；若组内给 holeIds 可指定
                ids = common.get("holeIds") or common.get("hole_ids")
                if isinstance(ids, list) and pi < len(ids):
                    item["id"] = str(ids[pi])
                else:
                    item["id"] = "%s#%d" % (label, pi + 1)
                # 公共字段里的 id/name 不能覆盖逐孔 id
                merged_for_one = dict(item)
                ctx = "%s#%d" % (label, pi + 1)
                specs.append(_norm_one(merged_for_one, {}, pi + 1, ctx))
            continue
        inner_holes = _first(group, ("holes", "specs"))
        if isinstance(inner_holes, list):
            common = {k: v for k, v in group.items() if k not in ("holes", "specs")}
            for hi, sub in enumerate(inner_holes):
                ctx = "%d/%d" % (gi + 1, hi + 1)
                specs.append(_norm_one(sub, common, hi + 1, ctx))
            continue
        ctx = "第 %d 组" % (gi + 1)
        specs.append(_norm_one(group, {}, 1, ctx))
    return specs


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _add(a, b, s=1.0):
    return [a[0] + b[0] * s, a[1] + b[1] * s, a[2] + b[2] * s]


def _norm(a):
    return math.sqrt(_dot(a, a))


def _line_perp_distance(p0, u, q0):
    """点 q0 到过 p0 方向 u（单位）的直线距离。"""
    w = _sub(q0, p0)
    t = _dot(w, u)
    perp = [w[i] - u[i] * t for i in range(3)]
    return _norm(perp)


def _axis_line_distance(p0, u, q0, v):
    """两空间直线最短距离（近似平行/异面都可用）。"""
    w = _sub(p0, q0)
    cross = [u[1] * v[2] - u[2] * v[1],
             u[2] * v[0] - u[0] * v[2],
             u[0] * v[1] - u[1] * v[0]]
    n = _norm(cross)
    if n < 1e-9:
        return _line_perp_distance(p0, u, q0)
    return abs(_dot(w, cross)) / n


def _feature_name(row):
    f = row.get("feature")
    if isinstance(f, dict) and f.get("name"):
        return str(f.get("name"))
    if row.get("featureName"):
        return str(row.get("featureName"))
    return ""


def _edge_list(face):
    vals = face.get("edges")
    return vals if isinstance(vals, list) else []


def _face_points_t(face, start, axis):
    """用面的圆边中心 + 边端点投影到孔轴，得到轴向范围；退化时用 bbox 角点。"""
    ts = []
    for e in _edge_list(face):
        c = _vec3(e.get("centerMm") or e.get("center_mm"))
        if c:
            ts.append(_dot(_sub(c, start), axis))
        for key in ("startMm", "start_mm", "endMm", "end_mm", "midMm", "mid_mm"):
            p = _vec3(e.get(key))
            if p:
                ts.append(_dot(_sub(p, start), axis))
    if len(ts) < 2 or (max(ts) - min(ts)) < 1e-6:
        box = face.get("boxMm") or face.get("box_mm")
        if isinstance(box, (list, tuple)) and len(box) >= 6:
            for x in (box[0], box[3]):
                for y in (box[1], box[4]):
                    for z in (box[2], box[5]):
                        ts.append(_dot(_sub([float(x), float(y), float(z)], start), axis))
    return ts


def _arc_edge_evidence(edge, start, axis, radius, rad_tol):
    """返回圆/弧边在孔轴上的位置与角度贡献；不合格返回 None。"""
    if str(edge.get("curveType") or edge.get("curve_type") or "").lower() != "circle":
        return None
    er = _num(edge.get("radiusMm") if edge.get("radiusMm") is not None else edge.get("radius_mm"))
    if er is None or abs(er - radius) > max(rad_tol * 2.0, 0.25):
        return None
    c = _vec3(edge.get("centerMm") or edge.get("center_mm"))
    if c is None:
        return None
    if _line_perp_distance(start, axis, c) > max(rad_tol * 2.0, 0.35):
        return None
    length = _num(edge.get("lengthMm") if edge.get("lengthMm") is not None else edge.get("length_mm"))
    if length is None or length <= 1e-6:
        # 用弦长估算不够准；不编造，直接跳过
        return None
    ang = min(2.0 * math.pi, length / er)
    key = edge.get("edgeKey") or edge.get("edge_key") or edge.get("id") or (
        "%s|%s|%.3f" % (tuple(round(v, 3) for v in c), str(edge.get("startMm") or edge.get("start_mm")),
                        length))
    t = _dot(_sub(c, start), axis)
    return {
        "key": str(key),
        "tMm": t,
        "angleDeg": math.degrees(ang),
        "feature": _feature_name(edge) or str(edge.get("featureName") or ""),
        "adjacent": edge.get("adjacentFaces") or edge.get("adjacent_faces") or [],
    }


def _evaluate_one(spec, obs):
    cylinders = [c for c in (obs.get("cylinders") if isinstance(obs, dict) else []) or []
                 if isinstance(c, dict)]
    start = spec["startMm"]
    axis = spec["axis"]
    radius = spec["radiusMm"]
    depth = spec["depthMm"]
    pos_tol = spec["positionToleranceMm"]
    rad_tol = spec["radiusToleranceMm"]
    depth_tol = spec["depthToleranceMm"]
    rim_pass = spec["rimPassDeg"]

    # 1) 找同半径/近平行/在期望轴附近有轴向重叠的圆柱面
    candidates = []
    near_radius = []
    for f in cylinders:
        f_axis = _norm_dir(f.get("axisDir") or f.get("axis_dir"))
        if not f_axis:
            continue
        cosang = abs(_dot(axis, f_axis))
        if cosang < math.cos(math.radians(3.0)):
            continue
        f_r = _num(f.get("radiusMm") if f.get("radiusMm") is not None else f.get("radius_mm"))
        if f_r is None or f_r <= 1e-6:
            continue
        origin = _vec3(f.get("axisOriginMm") or f.get("axis_origin_mm"))
        if origin is None:
            continue
        axis_off = _axis_line_distance(start, axis, origin, f_axis)
        ts = _face_points_t(f, start, axis)
        if not ts:
            continue
        tmin, tmax = min(ts), max(ts)
        overlap = min(tmax, depth) - max(tmin, 0.0)
        if overlap < -0.05:
            continue
        rad_err = abs(f_r - radius)
        if rad_err <= max(rad_tol * 2.0, 0.25) and axis_off <= max(pos_tol * 4.0, 5.0):
            candidates.append((axis_off, rad_err, f, f_axis))
        elif rad_err <= 1.5 and axis_off <= max(pos_tol * 2.0, 2.0):
            near_radius.append((axis_off, rad_err, f, f_axis))

    base_evidence = {
        "matchedFaceCount": 0,
        "matchedFaces": [],
        "observedDepthMm": 0.0,
        "sidewallAreaMm2": 0.0,
        "angularCoverageDeg": 0.0,
        "sidewallCoverageDegAtExpected": 0.0,
        "topRimCoverageDeg": 0.0,
        "bottomRimCoverageDeg": 0.0,
        "topRimComplete": False,
        "bottomRimComplete": False,
        "intermediateArcPlanes": [],
        "fragmentedSidewall": False,
        "openingFeatures": [],
        "intersectedBy": [],
        "axisOffsetMm": None,
        "radiusErrorMm": None,
    }

    if not candidates:
        out = {
            "id": spec["id"], "group": spec["group"], "expected": spec,
            "status": "missing", "accepted": False,
            "reason": "no_matching_cylinder",
            "message": "未找到与期望同轴同直径的圆柱面（位置容差 ±%g mm，直径容差 ±%g mm）"
                       % (pos_tol, rad_tol),
            "evidence": base_evidence,
        }
        if near_radius:
            near = sorted(near_radius, key=lambda x: (x[0], x[1]))[0]
            out["evidence"]["nearMiss"] = {
                "axisOffsetMm": round(near[0], 3),
                "radiusErrorMm": round(near[1], 3),
                "radiusMm": round(_num(near[2].get("radiusMm")) or 0.0, 3),
                "feature": _feature_name(near[2]),
            }
        return out

    candidates.sort(key=lambda x: (x[0], x[1]))
    best_off = candidates[0][0]
    # 同一圆柱面会被相邻特征拆成多片：取轴线/半径与最佳候选一致的所有面片
    matched = []
    for axis_off, rad_err, f, f_axis in candidates:
        if abs(axis_off - best_off) <= max(0.15, pos_tol * 0.5):
            matched.append((axis_off, rad_err, f, f_axis))

    face_ids = []
    feature_names = []
    total_area = 0.0
    min_t = None
    max_t = None
    arc_edges = {}
    for axis_off, rad_err, f, f_axis in matched:
        face_ids.append(f.get("faceIndex") if f.get("faceIndex") is not None else f.get("face_index"))
        fn = _feature_name(f)
        if fn and fn not in feature_names:
            feature_names.append(fn)
        area = _num(f.get("areaMm2") if f.get("areaMm2") is not None else f.get("area_mm2"), 0.0) or 0.0
        total_area += area
        ts = _face_points_t(f, start, axis)
        if ts:
            lo, hi = min(ts), max(ts)
            min_t = lo if min_t is None else min(min_t, lo)
            max_t = hi if max_t is None else max(max_t, hi)
        for e in _edge_list(f):
            ev = _arc_edge_evidence(e, start, axis, radius, rad_tol)
            if ev is None:
                continue
            # 只统计在孔轴附近（半径/中心匹配）的圆边；同一物理边跨面共享时按 key 去重
            arc_edges.setdefault(ev["key"], ev)

    if min_t is None or max_t is None:
        min_t, max_t = 0.0, 0.0
    observed_depth = max(0.0, max_t)
    sidewall_span = max(1e-6, max_t - min_t)
    # 期望深度内的等效满圆周覆盖：面积/(r*depth) 转角度，封顶 360°；
    # 局部补片在 span 内覆盖不足同样会拉低 angle（用面积/期望深度更贴近验收口径）。
    coverage_deg = min(360.0, math.degrees(total_area / (radius * depth))) if depth > 0 else 0.0
    span_coverage_deg = min(360.0, math.degrees(total_area / (radius * sidewall_span))) if sidewall_span > 0 else 0.0
    # 将 area 按 r*span 算的局部覆盖与按期望深度算的总覆盖都保留，分类用期望深度口径。
    # 圆边角度按轴向位置归类：起点面、期望孔底面、以及两者之间的相贯开口面
    rim_tol = max(0.75, depth_tol + 0.25)
    top_deg = 0.0
    bottom_deg = 0.0
    intermediate = {}
    for ev in arc_edges.values():
        t = ev["tMm"]
        ang = ev["angleDeg"]
        if abs(t) <= rim_tol:
            if t >= -rim_tol:
                top_deg += ang
        elif abs(t - depth) <= rim_tol:
            bottom_deg += ang
        elif 0.75 < t < depth - 0.75:
            key = round(t * 4.0) / 4.0
            row = intermediate.setdefault(key, {"axialMm": key, "coverageDeg": 0.0, "features": []})
            row["coverageDeg"] += ang
            if ev["feature"] and ev["feature"] not in row["features"]:
                row["features"].append(ev["feature"])
    top_deg = min(360.0, top_deg)
    bottom_deg = min(360.0, bottom_deg)
    intermediate_list = []
    for k in sorted(intermediate):
        row = intermediate[k]
        cov = min(360.0, row["coverageDeg"])
        row["coverageDeg"] = round(cov, 2)
        # 中间高度的完整圆边（>= rim_pass）是台阶/孔底，不是相贯开口；
        # 只有局部圆弧才作为相贯截断证据。
        if 20.0 <= cov < rim_pass:
            intermediate_list.append(row)

    # 相邻面证据：非共轴圆柱/平面（排除起止端面与孔底面）视为相贯开口
    opening_features = []
    for ev in arc_edges.values():
        t = ev["tMm"]
        if t <= rim_tol or abs(t - depth) <= rim_tol:
            # 底边/顶边相邻面：只记录非共轴/非孔底平面
            pass
        for adj in ev.get("adjacent") or []:
            if not isinstance(adj, dict):
                continue
            akind = str(adj.get("surfaceType") or adj.get("surface_type") or adj.get("kind") or "").lower()
            afn = str(adj.get("featureName") or adj.get("feature") or "")
            aaxis = _norm_dir(adj.get("axisDir") or adj.get("axis_dir"))
            ar = _num(adj.get("radiusMm") if adj.get("radiusMm") is not None else adj.get("radius_mm"))
            if akind == "cylinder" and aaxis and abs(_dot(axis, aaxis)) >= math.cos(math.radians(3.0)) \
                    and ar is not None and abs(ar - radius) <= max(rad_tol * 2.0, 0.25) \
                    and _axis_line_distance(start, axis, _vec3(adj.get("axisOriginMm") or adj.get("axis_origin_mm")) or start, aaxis) <= pos_tol:
                continue  # 同一孔圆柱面的相邻补片，不算相贯
            if akind == "plane":
                # 孔底/顶端平面不算相贯；只有实际侧壁深度范围中间高度的平面才算开窗证据
                if rim_tol < t < max(rim_tol, observed_depth - rim_tol):
                    if afn and afn not in opening_features:
                        opening_features.append(afn)
                continue
            if akind == "cylinder":
                # 共轴但半径不同的台阶/沉孔不是相贯；非共轴且在实际孔深内才算
                if aaxis and abs(_dot(axis, aaxis)) >= math.cos(math.radians(3.0)):
                    continue
                if t > observed_depth + rim_tol:
                    continue
                if afn and afn not in opening_features:
                    opening_features.append(afn)
                continue
            if t <= observed_depth + rim_tol and afn and afn not in opening_features:
                opening_features.append(afn)

    # 跨孔/空腔圆柱面相交证据：另一圆柱轴线不平行且与期望孔轴距离 <= 半径和（+容差），
    # 且交线高度落在期望孔深度区间内。
    intersected_by = []
    for f in cylinders:
        if f.get("faceIndex") in face_ids:
            continue
        f_axis = _norm_dir(f.get("axisDir") or f.get("axis_dir"))
        f_r = _num(f.get("radiusMm") if f.get("radiusMm") is not None else f.get("radius_mm"))
        f_origin = _vec3(f.get("axisOriginMm") or f.get("axis_origin_mm"))
        if not f_axis or f_r is None or f_r <= 1e-6 or not f_origin:
            continue
        cosang = abs(_dot(axis, f_axis))
        if cosang >= math.cos(math.radians(15.0)):
            continue  # 只把明显不平行（相交）的圆柱当相贯对象
        # 两轴最近点（近似用距离 + 期望轴上的投影位置）
        # 解 p + t u 与 q + s v 最近点，u=axis, v=f_axis
        w0 = _sub(start, f_origin)
        a = 1.0
        b = _dot(axis, f_axis)
        c = 1.0
        d = _dot(axis, w0)
        e = _dot(f_axis, w0)
        den = a * c - b * b
        if abs(den) < 1e-9:
            continue
        t = (b * e - c * d) / den
        s = (a * e - b * d) / den
        pa = _add(start, axis, t)
        pb = _add(f_origin, f_axis, s)
        dist = _norm(_sub(pa, pb))
        if dist <= radius + f_r + max(rad_tol, 0.25) \
                and (-rim_tol <= t <= max(0.0, min(depth, observed_depth)) + rim_tol):
            intersected_by.append({
                "feature": _feature_name(f),
                "axisTmm": round(t, 3),
                "axisDistanceMm": round(dist, 3),
                "radiusMm": round(f_r, 3),
            })

    axis_off = round(best_off, 3)
    radius_err = round(min(rad_err for _, rad_err, _, _ in matched), 3)
    # 多个面片但两端都读不到任何圆边：侧壁被非轴向截断（相贯/被腔体开窗），
    # 不是“半孔”（半孔仍会有半圆孔口弧）；这是缺失圆边时的辅助证据。
    fragmented_evidence = bool(
        len(matched) >= 2 and top_deg < 20.0 and bottom_deg < 20.0
        and 120.0 <= coverage_deg < 350.0
    )
    evidence = dict(base_evidence)
    evidence.update({
        "matchedFaceCount": len(matched),
        "matchedFaces": face_ids,
        "featureNames": feature_names,
        "observedStartMm": round(min_t, 3),
        "observedBottomMm": round(max_t, 3),
        "observedDepthMm": round(observed_depth, 3),
        "sidewallAreaMm2": round(total_area, 3),
        "angularCoverageDeg": round(coverage_deg, 2),
        "spanCoverageDeg": round(span_coverage_deg, 2),
        "sidewallCoverageDegAtExpected": round(coverage_deg, 2),
        "topRimCoverageDeg": round(top_deg, 2),
        "bottomRimCoverageDeg": round(bottom_deg, 2),
        "topRimComplete": top_deg >= rim_pass,
        "bottomRimComplete": bottom_deg >= rim_pass,
        "intermediateArcPlanes": intermediate_list,
        "openingFeatures": opening_features,
        "intersectedBy": intersected_by,
        "axisOffsetMm": axis_off,
        "radiusErrorMm": radius_err,
        "fragmentedSidewall": fragmented_evidence,
        "terminalDepthMismatchMm": round(observed_depth - depth, 3),
    })

    common = {"id": spec["id"], "group": spec["group"], "expected": spec, "evidence": evidence}

    # 2) 位置超差：圆柱面找到了但轴线偏了
    if best_off > pos_tol:
        return dict(common, status="offset", accepted=False,
                    reason="axis_offset_exceeds_tolerance",
                    message="孔轴线偏移 %.3f mm，超出容差 %.3f mm（match=%d 面）"
                            % (best_off, pos_tol, len(matched)))
    if radius_err > rad_tol:
        return dict(common, status="partial", accepted=False,
                    reason="radius_mismatch",
                    message="配合直径偏差 %.3f mm（半径），超出容差 %.3f mm" % (radius_err, rad_tol))

    has_open_evidence = bool(intermediate_list) or bool(opening_features) \
        or bool(intersected_by) or fragmented_evidence
    reaches_depth = observed_depth >= depth - depth_tol
    depth_excess = observed_depth > depth + depth_tol
    starts_at_face = min_t <= rim_tol
    bottom_incomplete = bottom_deg < rim_pass
    sidewall_short = coverage_deg < 300.0

    # 3) 期望通孔
    if spec["through"]:
        if reaches_depth and not starts_at_face:
            # 从内部深处才开始，不算通到起点
            return dict(common, status="partial", accepted=False,
                        reason="sidewall_not_reaching_start",
                        message="圆柱面未延伸到起点面（起点 %.2f mm）" % min_t)
        if reaches_depth and not depth_excess:
            return dict(common, status="through", accepted=True,
                        reason="through_sidewall_reaches_expected_depth",
                        message="通孔侧壁贯穿期望深度 %.1f mm；侧壁覆盖 %.0f°"
                                % (depth, coverage_deg))
        if has_open_evidence and (observed_depth < depth - depth_tol):
            return dict(common, status="intersect_open", accepted=True,
                        reason="intersected_before_expected_exit",
                        message="通孔在 %.2f mm 处被相交结构截断（期望 %.2f mm），有 %.0f° 中间弧/相邻面证据"
                                % (observed_depth, depth, sum(x["coverageDeg"] for x in intermediate_list)))
        return dict(common, status="partial", accepted=False,
                    reason="depth_mismatch" if reaches_depth else "depth_insufficient",
                    message="通孔深度 %.2f mm，期望 %.2f mm（Δ=%.2f mm）"
                            % (observed_depth, depth, observed_depth - depth))

    # 4) 期望盲孔
    if depth_excess:
        return dict(common, status="partial", accepted=False,
                    reason="depth_excess",
                    message="侧壁深度 %.2f mm，超过期望 %.2f mm（Δ=+%.2f mm）"
                            % (observed_depth, depth, observed_depth - depth))
    if not starts_at_face:
        return dict(common, status="partial", accepted=False,
                    reason="sidewall_not_reaching_start",
                    message="圆柱面未延伸到起点面（最近 %.2f mm，期望从 0 开始）" % min_t)

    if reaches_depth and not bottom_incomplete and not sidewall_short:
        return dict(common, status="blind", accepted=True,
                    reason="blind_sidewall_and_bottom_rim_complete",
                    message="盲孔完整：侧壁 %.0f°、孔底弧 %.0f°、深度 %.2f/%.2f mm"
                            % (coverage_deg, bottom_deg, observed_depth, depth))

    if has_open_evidence and (not bottom_incomplete or intermediate_list
                              or opening_features or intersected_by or fragmented_evidence):
        ev_txt = []
        if intermediate_list:
            ev_txt.append("中间弧面 " + "、".join("z=%.2fmm/%.0f°" % (x["axialMm"], x["coverageDeg"])
                                                  for x in intermediate_list[:4]))
        if opening_features:
            ev_txt.append("相邻特征 " + "、".join(opening_features[:4]))
        if intersected_by:
            ev_txt.append("相交圆柱 " + "、".join(sorted(set(str(x.get("feature") or "?")
                                                              for x in intersected_by))[:4]))
        if fragmented_evidence:
            ev_txt.append("多面片侧壁 %.0f° 且两端无完整孔口弧" % coverage_deg)
        return dict(common, status="intersect_open", accepted=True,
                    reason="sidewall_truncated_by_intersection",
                    message="孔存在但被相贯截断：侧壁深度 %.2f/%.2f mm、覆盖 %.0f°、孔底弧 %.0f°；证据：%s"
                            % (observed_depth, depth, coverage_deg, bottom_deg, "；".join(ev_txt)))

    if not reaches_depth:
        return dict(common, status="partial", accepted=False,
                    reason="depth_insufficient",
                    message="孔深不足：%.2f/%.2f mm（差 %.2f mm），无相贯开口证据"
                            % (observed_depth, depth, depth - observed_depth))
    if bottom_incomplete:
        return dict(common, status="partial", accepted=False,
                    reason="bottom_rim_incomplete",
                    message="孔底圆不完整：%.0f°（阈值 %.0f°），无相贯开口证据"
                            % (bottom_deg, rim_pass))
    return dict(common, status="partial", accepted=False,
                reason="sidewall_coverage_insufficient",
                message="侧壁覆盖不足：%.0f°（期望满 360°，阈值 300°）" % coverage_deg)


def evaluate(raw, observations):
    """期望清单 + 观测几何 → holeAcceptance 结果对象。"""
    specs = normalize_specs(raw) if not (isinstance(raw, list) and raw and isinstance(raw[0], dict)
                                         and "axis" in raw[0] and "radiusMm" in raw[0]) else raw
    obs = observations if isinstance(observations, dict) else {}
    if obs.get("ok") is False:
        return {
            "schema": SCHEMA,
            "ok": False,
            "pass": False,
            "total": len(specs),
            "accepted": 0,
            "counts": {},
            "holes": [],
            "warnings": ["hole_observations_failed: %s" % (obs.get("error") or "unknown")],
        }
    holes = [_evaluate_one(spec, obs) for spec in specs]
    counts = {k: 0 for k in ACCEPTED + FAILED}
    for h in holes:
        counts[h["status"]] = counts.get(h["status"], 0) + 1
    accepted = sum(1 for h in holes if h.get("accepted"))
    result = {
        "schema": SCHEMA,
        "ok": True,
        "pass": accepted == len(holes),
        "total": len(holes),
        "accepted": accepted,
        "notAccepted": len(holes) - accepted,
        "counts": counts,
        "observation": {
            "faceCount": obs.get("faceCount"),
            "cylinderFaceCount": obs.get("cylinderFaceCount"),
            "bodyCount": obs.get("bodyCount"),
        },
        "holes": holes,
        "warnings": [],
    }
    if not holes:
        result["warnings"].append("empty_expectations")
    missing = [h["id"] for h in holes if not h.get("accepted")]
    if missing:
        result["warnings"].append("not_accepted: " + ", ".join(missing[:12]))
    return result