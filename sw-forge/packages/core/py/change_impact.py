# -*- coding: utf-8 -*-
"""T36 变更影响分析（纯规则，零 COM）。

用途：把"这一刀改完之后，哪些东西可能已经过期"算清楚，出人工复核包。
第一版**只做影响分析与复核清单**：不自动重特征、不自动通过门禁、不动交付物。

输入就是几何事实（`t13` 深度快照那一份 facts），不需要连 SolidWorks：

    {volume_mm3, surface_area_mm2, body_count, bbox{min_mm,max_mm,size_mm},
     faces:[{id,kind,area_mm2,radius_mm,center_mm,normal?}],
     edges:[{id,kind,length_mm,radius_mm,...}], feature_count}

输出 `t36.change-impact.v1`：

    changed / reasons          —— 这一刀到底改了什么（指纹 diff + 实体匹配）
    holeChanges                —— 孔按 **圆心 XY + 直径** 匹配到稳定 holeId 后的增/删/改/移
    affectedHoleIds            —— 受影响的孔（新增给新 id、删除给旧 id）
    affectedDimensions         —— 受影响的尺寸键（D:H1 直径、POS:H1 位置、HOLE:H2 存在性）
    artifacts[{status}]        —— 受影响交付物标 `stale`（附原因），其余 `fresh`
    reviewItems[]              —— 人工复核清单（一条一条可勾）
    gates                      —— 恒为 {autoRegenerate: false, autoApprove: false}

孔口径的限制（v1 明说，不装作通用）：
  - 只按面箱中心的 XY 当圆心，默认孔轴沿 Z（板类件/常规孔）。侧向孔、斜孔
    的 XY 会落在轴线延展上，v1 判不准，会进 `warnings` 而不是硬报。
  - 直径 = 2 × 圆柱面半径；锥孔/沉孔的多段圆柱各自成一个孔记录，不做合并。
  - 面事实里 `concave=False` 的圆柱面（圆柱凸台、圆角）直接跳过，不算孔；
    `concave` 缺失/为 None 时按孔计入并记 warning（取不到面片法向时只能人工确认）。
    `concave` 由采集侧算（`regression_deep_fingerprint._cylinder_concave`：面片法向
    与径向点积均值 < -0.2 判内凹），本模块不连 COM、也不猜。
"""

from __future__ import annotations

from typing import Any

import geom_fingerprint as gf

SCHEMA = "t36.change-impact.v1"

# 孔位置"没动"的容差、判"移了"的上限（mm）；超过上限就是删+增，不硬配。
# 上限给 25 mm：板类件孔距常见改动量级都在这里面；直径不一致的候选额外加罚，
# 避免"同名孔径不同"被硬当成同一个孔。
POS_SAME_MM = 0.01
POS_MOVE_MAX_MM = 25.0
DIA_MISMATCH_PENALTY_MM = 5.0
# 直径变化判"改尺寸"的容差（mm）。
DIA_SAME_MM = 0.01
# 直径变化低于这个值时归"标注级变化"，只提示不阻断。
DIA_NOISE_MM = 0.001


def _f(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def holes_from_facts(facts: dict[str, Any], *, axis: str = "z"):
    """从面事实里提取孔记录（圆柱面 → 圆心 XY + 直径），并按坐标分配稳定 holeId。"""
    axis_idx = {"x": 0, "y": 1, "z": 2}.get(str(axis).lower(), 2)
    xy = [i for i in (0, 1, 2) if i != axis_idx]
    holes: list[dict[str, Any]] = []
    warnings: list[str] = []
    convex_skipped = 0
    unknown_concave = 0
    for face in facts.get("faces") or []:
        if str(face.get("kind") or "") != "cylinder":
            continue
        concave = face.get("concave")
        if concave is False:
            # 外凸圆柱面 = 圆柱凸台 / 圆角，不是孔；v1.1 按面片法向判，不再当孔报。
            convex_skipped += 1
            continue
        radius = _f(face.get("radius_mm"))
        center = face.get("center_mm")
        if radius is None or not isinstance(center, (list, tuple)) or len(center) < 3:
            warnings.append("面 %s 是圆柱面但半径/中心读不到，未计入孔" % face.get("id"))
            continue
        c = [_f(v) for v in center[:3]]
        if any(v is None for v in c):
            warnings.append("面 %s 中心含非数值，未计入孔" % face.get("id"))
            continue
        if concave is None:
            unknown_concave += 1
        holes.append({
            "faceId": face.get("id"),
            "centerMm": [round(float(c[i]), 4) for i in range(3)],
            "diaMm": round(radius * 2.0, 4),
            "areaMm2": _f(face.get("area_mm2")),
            "_xy": [round(float(c[xy[0]]), 4), round(float(c[xy[1]]), 4)],
        })
    # 稳定编号：先按 (y, x) 排序再给 H1..Hn——同一几何每次跑编号一致。
    holes.sort(key=lambda h: (h["_xy"][1], h["_xy"][0], h["diaMm"]))
    for i, hole in enumerate(holes, 1):
        hole["holeId"] = "H%d" % i
    for hole in holes:
        hole.pop("_xy", None)
    if convex_skipped:
        warnings.append("跳过 %d 个外凸圆柱面（圆柱凸台/圆角，按法向判为非孔）" % convex_skipped)
    if unknown_concave:
        warnings.append("%d 个圆柱面凹凸未知（取不到面片法向），已按孔计入，需人工确认"
                        % unknown_concave)
    return holes, warnings


def _dist2(a: list[float], b: list[float]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def match_holes(before: list[dict[str, Any]], after: list[dict[str, Any]], *,
                axis: str = "z",
                pos_same_mm: float = POS_SAME_MM,
                pos_move_max_mm: float = POS_MOVE_MAX_MM,
                dia_same_mm: float = DIA_SAME_MM,
                ambiguity_margin_mm: float = 0.1) -> dict[str, Any]:
    """孔的一对一指派：先按原地不动配（≤pos_same），再按最近位置配移孔。

    返回 matched/unmatched/ambiguous，逐条带 holeId 与变化类型
    （unchanged / resized / moved / resized+moved）。
    """
    axis_idx = {"x": 0, "y": 1, "z": 2}.get(str(axis).lower(), 2)
    xy = [i for i in (0, 1, 2) if i != axis_idx]

    def key_xy(h):
        return [float(h["centerMm"][xy[0]]), float(h["centerMm"][xy[1]])]

    matched: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    used_after: set[int] = set()
    pending_old: list[dict[str, Any]] = []

    # 第一轮：位置基本没动的配对（同孔身份最稳的一条路）。
    for old in before:
        best_i, best_d = None, None
        for i, new in enumerate(after):
            if i in used_after:
                continue
            d = _dist2(key_xy(old), key_xy(new))
            if d > pos_same_mm:
                continue
            if best_d is None or d < best_d:
                best_i, best_d = i, d
        if best_i is None:
            pending_old.append(old)
            continue
        used_after.add(best_i)
        matched.append(_pair(old, after[best_i], best_d, dia_same_mm, pos_same_mm, "same"))

    # 第二轮：剩下的按"距离 + 直径不一致罚分"配（≤pos_move_max），判"孔移了"。
    for old in pending_old:
        best_i, best_score, best_d = None, None, None
        for i, new in enumerate(after):
            if i in used_after:
                continue
            d = _dist2(key_xy(old), key_xy(new))
            if d > pos_move_max_mm:
                continue
            score = d
            if abs(float(old["diaMm"]) - float(new["diaMm"])) > dia_same_mm:
                score += DIA_MISMATCH_PENALTY_MM
            if best_score is None or score < best_score:
                best_i, best_score, best_d = i, score, d
        if best_i is None:
            continue
        # 歧义：第二候选分数与最优差不到 margin，不敢假装唯一。
        rivals = []
        for i, new in enumerate(after):
            if i in used_after or i == best_i:
                continue
            d = _dist2(key_xy(old), key_xy(new))
            if d > pos_move_max_mm:
                continue
            score = d
            if abs(float(old["diaMm"]) - float(new["diaMm"])) > dia_same_mm:
                score += DIA_MISMATCH_PENALTY_MM
            if score - best_score <= ambiguity_margin_mm:
                rivals.append({"newHoleId": new["holeId"], "distanceMm": round(d, 4)})
        used_after.add(best_i)
        pair = _pair(old, after[best_i], best_d, dia_same_mm, pos_same_mm, "moved")
        if rivals:
            pair["ambiguousWith"] = rivals
            ambiguous.append({"oldHoleId": old["holeId"], "rivals": rivals})
        matched.append(pair)

    matched_ids_old = {m["oldHoleId"] for m in matched}
    removed = [h["holeId"] for h in before if h["holeId"] not in matched_ids_old]
    matched_ids_new = {m["newHoleId"] for m in matched}
    added = [h["holeId"] for h in after if h["holeId"] not in matched_ids_new]

    resized = [m for m in matched if "resized" in m["change"]]
    moved = [m for m in matched if "moved" in m["change"]]
    return {
        "schema": SCHEMA,
        "axisAssumed": str(axis),
        "matched": matched,
        "added": added,
        "removed": removed,
        "resized": [{"holeId": m["oldHoleId"], "fromMm": m["diaBeforeMm"],
                     "toMm": m["diaAfterMm"]} for m in resized],
        "moved": [{"holeId": m["oldHoleId"], "deltaMm": m["positionDeltaMm"]} for m in moved],
        "ambiguous": ambiguous,
        "counts": {
            "before": len(before), "after": len(after),
            "matched": len(matched), "added": len(added), "removed": len(removed),
            "resized": len(resized), "moved": len(moved), "ambiguous": len(ambiguous),
        },
    }


def _pair(old, new, distance, dia_same_mm, pos_same_mm, route) -> dict[str, Any]:
    change = []
    if abs(float(old["diaMm"]) - float(new["diaMm"])) > dia_same_mm:
        change.append("resized")
    if route == "moved" and distance > pos_same_mm:
        change.append("moved")
    if not change:
        change.append("unchanged")
    return {
        "oldHoleId": old["holeId"],
        "newHoleId": new["holeId"],
        "diaBeforeMm": old["diaMm"],
        "diaAfterMm": new["diaMm"],
        "diaDeltaMm": round(float(new["diaMm"]) - float(old["diaMm"]), 4),
        "positionDeltaMm": round(float(distance), 4),
        "change": change,
    }


def analyze(before_facts: dict[str, Any], after_facts: dict[str, Any], *,
            artifacts: list[dict[str, Any]] | None = None,
            axis: str = "z",
            before_pose: dict[str, Any] | None = None,
            after_pose: dict[str, Any] | None = None,
            match_kwargs: dict[str, Any] | None = None) -> dict[str, Any]:
    """一次变更影响分析 + 复核包。artifacts 只描述依赖，不读文件不写文件。

    `before_pose`/`after_pose` 可选：零件没有真位姿时传"实体包围盒中心 + 三轴"，
    这样纯刚体位移只会点亮 POSE_CHANGED，不会污染形状判定（与 T13 同口径）。
    """
    before_fp = gf.build_fingerprint(before_facts, pose=before_pose)
    after_fp = gf.build_fingerprint(after_facts, pose=after_pose)
    diff = gf.diff_fingerprints(before_fp, after_fp)

    kwargs = dict(match_kwargs or {})
    face_match = gf.match_entities(before_facts.get("faces") or [],
                                   after_facts.get("faces") or [], **kwargs)
    edge_kwargs = dict(kwargs)
    edge_match = gf.match_entities(before_facts.get("edges") or [],
                                   after_facts.get("edges") or [], **edge_kwargs)

    before_holes, warn_b = holes_from_facts(before_facts, axis=axis)
    after_holes, warn_a = holes_from_facts(after_facts, axis=axis)
    hole_changes = match_holes(before_holes, after_holes, axis=axis)

    affected_holes: list[str] = []
    for item in hole_changes["resized"]:
        affected_holes.append("%s（Ø%s→Ø%s）" % (item["holeId"], item["fromMm"], item["toMm"]))
    for item in hole_changes["moved"]:
        affected_holes.append("%s（位移 %s mm）" % (item["holeId"], item["deltaMm"]))
    for hid in hole_changes["added"]:
        affected_holes.append("%s（新增）" % hid)
    for hid in hole_changes["removed"]:
        affected_holes.append("%s（删除）" % hid)

    affected_dims: list[str] = []
    for item in hole_changes["resized"]:
        affected_dims.append("D:%s" % item["holeId"])
    for item in hole_changes["moved"]:
        affected_dims.append("POS:%s" % item["holeId"])
    for hid in hole_changes["added"] + hole_changes["removed"]:
        affected_dims.append("HOLE:%s" % hid)

    reasons = _reasons(diff, face_match, edge_match, hole_changes)
    review = _review_items(reasons, hole_changes, face_match, edge_match)
    marked = _mark_artifacts(artifacts or [], reason_codes=reasons,
                             affected_dims=affected_dims, diff=diff)

    return {
        "schema": SCHEMA,
        "changed": bool(diff.get("changed")),
        "reasons": reasons,
        "fingerprints": {
            "before": {k: before_fp.get(k) for k in ("shapeHash", "topologyHash",
                                                     "metricsHash", "poseHash")},
            "after": {k: after_fp.get(k) for k in ("shapeHash", "topologyHash",
                                                   "metricsHash", "poseHash")},
            "deltas": diff.get("deltas"),
            "poseChanged": bool(diff.get("poseChanged")),
        },
        "entities": {
            "faces": face_match.get("counts"),
            "edges": edge_match.get("counts"),
            "faceAmbiguous": face_match.get("hasAmbiguity"),
            "edgeAmbiguous": edge_match.get("hasAmbiguity"),
        },
        "holes": {
            "before": before_holes,
            "after": after_holes,
            **{k: hole_changes[k] for k in
               ("matched", "added", "removed", "resized", "moved", "ambiguous", "counts",
                "axisAssumed")},
        },
        "affectedHoleIds": sorted({h.split("（")[0] for h in affected_holes}),
        "affectedHoleDetails": affected_holes,
        "affectedDimensions": affected_dims,
        "artifacts": marked,
        "reviewItems": review,
        "warnings": warn_b + warn_a,
        "gates": {"autoRegenerate": False, "autoApprove": False},
    }


def _reasons(diff, face_match, edge_match, hole_changes) -> list[str]:
    reasons: list[str] = []
    if diff.get("shapeChanged"):
        reasons.append("SHAPE_CHANGED")
    if diff.get("metricsChanged"):
        reasons.append("METRICS_CHANGED")
    if diff.get("poseChanged"):
        reasons.append("POSE_CHANGED")
    counts = (face_match.get("counts") or {})
    if counts.get("unmatchedNew") or counts.get("unmatchedOld"):
        reasons.append("FACES_ADDED_OR_REMOVED")
    ecounts = (edge_match.get("counts") or {})
    if ecounts.get("unmatchedNew") or ecounts.get("unmatchedOld"):
        reasons.append("EDGES_ADDED_OR_REMOVED")
    if hole_changes["resized"]:
        reasons.append("HOLES_RESIZED")
    if hole_changes["moved"]:
        reasons.append("HOLES_MOVED")
    if hole_changes["added"]:
        reasons.append("HOLES_ADDED")
    if hole_changes["removed"]:
        reasons.append("HOLES_REMOVED")
    if hole_changes["ambiguous"] or face_match.get("hasAmbiguity"):
        reasons.append("MATCH_AMBIGUOUS")
    return reasons


def _review_items(reasons, hole_changes, face_match, edge_match) -> list[str]:
    items: list[str] = []
    if not reasons:
        items.append("无变化：不需要复核")
        return items
    for item in hole_changes["resized"]:
        items.append("孔 %s 直径 Ø%s→Ø%s：核对图纸标注与该孔的加工刀具/钻头是否同步"
                     % (item["holeId"], item["fromMm"], item["toMm"]))
    for item in hole_changes["moved"]:
        items.append("孔 %s 位置移动 %s mm：核对孔距链、装配干涉与配合件过孔"
                     % (item["holeId"], item["deltaMm"]))
    for hid in hole_changes["added"]:
        items.append("新增孔 %s：核对是否需要在图纸上补标注、是否需要注释/孔表行" % hid)
    for hid in hole_changes["removed"]:
        items.append("删除孔 %s：核对旧图纸/旧孔表是否还有引用" % hid)
    if "SHAPE_CHANGED" in reasons:
        items.append("形状指纹变了：核对所有以旧几何为准的图纸视图是否需要重生成")
    if "POSE_CHANGED" in reasons:
        items.append("位姿指纹变了：核对装配体定位（配合/坐标系）是否仍成立")
    if "FACES_ADDED_OR_REMOVED" in reasons:
        items.append("面增删：核对依赖特定面/边的特征（圆角、倒角、阵列方向边）是否仍选得中")
    if "MATCH_AMBIGUOUS" in reasons:
        items.append("匹配存在歧义：人工确认哪些孔/面属于同一实体，再决定是否重生成")
    return items


def _mark_artifacts(artifacts, *, reason_codes, affected_dims, diff) -> list[dict[str, Any]]:
    """按依赖标记交付物新鲜度。依赖可写孔号（H1）、尺寸键（D:H1 / POS:H1 / HOLE:H1）或 "*"。

    `*` = 依赖整体几何（图纸/模型/打包件），只要这一刀改了东西（形状或位姿）就 stale；
    按孔号/尺寸键依赖的只认自己那一项，避免一处改动把所有交付物都标脏。
    """
    any_changed = bool(diff.get("changed"))
    out: list[dict[str, Any]] = []
    for art in artifacts:
        name = str(art.get("name") or art.get("path") or "未命名交付物")
        deps = [str(d) for d in (art.get("dependsOn") or [])]
        hit: list[str] = []
        wildcard = "*" in deps
        if wildcard and any_changed:
            hit.append("*")
        for dep in deps:
            if dep == "*":
                continue
            if dep in affected_dims:
                hit.append(dep)
                continue
            for dim_key in affected_dims:
                hole_id = dim_key.split(":", 1)[1] if ":" in dim_key else dim_key
                if dep == hole_id or dep == hole_id.split("（")[0]:
                    hit.append(dep)
                    break
        status = "stale" if hit else "fresh"
        row = {"name": name, "status": status, "dependsOn": deps}
        if hit:
            row["staleReasons"] = sorted(set(reason_codes)) if wildcard else hit
        out.append(row)
    return out


def cylinder_axis_key(params: Any) -> str:
    """把圆柱面的轴向归成 `x`/`y`/`z`/`oblique`（读 `params.axis`，非单位或斜向归 oblique）。"""
    if not isinstance(params, dict):
        return "oblique"
    axis = params.get("axis")
    if not isinstance(axis, (list, tuple)) or len(axis) < 3:
        return "oblique"
    vals = [abs(_f(v) or 0.0) for v in axis[:3]]
    top = max(vals)
    if top < 0.9:
        return "oblique"
    return "xyz"[vals.index(top)]


def from_rebuild_facts(rf: dict[str, Any], *,
                       concave_by_face: dict[str, bool] | None = None,
                       only_axis: str | None = None):
    """把 `final_rebuild` 的 facts（`sw-forge.rebuild-facts.v1`）映射成本模块认的几何事实。

    只做字段搬运，不连 COM、不猜凹凸：

        surfaceType→kind、params.radiusMm→radius_mm、params.axis→axis_key、
        areaMm2→area_mm2、boxMm→box_mm、faceId→id；
        边按 edgeKey→id、curveType→kind、lengthMm→length_mm、centerMm/radiusMm 直传。

    **孔心**：圆柱面优先用 `params.originMm`（轴线上的点，对沉孔/缺口孔仍落在孔轴上），
    读不到才回退面箱中心 `centerMm`。

    **孔轴**：圆柱面算出 `axis_key`（`x`/`y`/`z`/`oblique`）。传 `only_axis="z"` 时只保留
    该轴向的圆柱面（其余面照留），其余轴向的孔不会污染该次判定；不传且件上有多向孔时，
    在回包 `warnings` 里明说"存在多个孔轴向，须按轴分组各调一次"。

    `concave_by_face` 由采集侧给 `{faceId: True/False}`；缺省 None = 未知，圆柱面
    按孔计入并进 `warnings`（与直接喂 facts 同口径）。面积按面求和补 `surface_area_mm2`
    （rebuild-facts 本身不含体积，故 `volume_mm3` 留空，指纹比形状/拓扑/面积，不比体积）。

    已知限制（v1）：斜孔归 `oblique`，不参与 `x`/`y`/`z` 任一轴判定，只会进 warnings；
    `sw_rebuild.extract_facts` 默认 `max_faces=600`，高面数件在采集侧就会先被拦。
    """
    concave_by_face = concave_by_face or {}
    want_axis = str(only_axis).lower() if only_axis else None
    if want_axis not in (None, "x", "y", "z"):
        raise ValueError("only_axis 只支持 x / y / z 或 None（斜孔按 oblique 记，不参与轴判定）")
    faces: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    axis_counts: dict[str, int] = {}
    skipped_other_axis = 0
    fallback_center = 0
    for face in rf.get("faces") or []:
        if not isinstance(face, dict):
            continue
        stype = str(face.get("surfaceType") or "other")
        params = face.get("params") if isinstance(face.get("params"), dict) else {}
        is_cyl = stype == "cylinder"
        axis_key = cylinder_axis_key(params) if is_cyl else None
        if is_cyl:
            axis_counts[axis_key] = axis_counts.get(axis_key, 0) + 1
            if want_axis and axis_key != want_axis:
                skipped_other_axis += 1
                continue
        center = face.get("centerMm")
        if is_cyl:
            origin = params.get("originMm")
            if isinstance(origin, (list, tuple)) and len(origin) >= 3:
                center = list(origin[:3])
            elif isinstance(center, (list, tuple)):
                fallback_center += 1
        faces.append({
            "id": face.get("faceId"),
            "kind": "cylinder" if is_cyl else stype,
            "radius_mm": _f(params.get("radiusMm")),
            "center_mm": center,
            "area_mm2": _f(face.get("areaMm2")),
            "box_mm": face.get("boxMm"),
            "origin_mm": params.get("originMm"),
            "normal": params.get("normal"),
            "axis_key": axis_key,
            "concave": concave_by_face.get(face.get("faceId")),
        })
    for edge in rf.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        edges.append({
            "id": edge.get("edgeKey"),
            "kind": str(edge.get("curveType") or "other"),
            "length_mm": _f(edge.get("lengthMm")),
            "center_mm": edge.get("centerMm"),
            "radius_mm": _f(edge.get("radiusMm")),
        })
    area_total = sum(f["area_mm2"] for f in faces if f["area_mm2"] is not None)
    bounds = rf.get("boundsMm") if isinstance(rf.get("boundsMm"), dict) else None
    warnings: list[str] = []
    if skipped_other_axis:
        warnings.append("only_axis=%s：跳过 %d 个其它轴向的圆柱面（不参与本次孔判定）"
                        % (want_axis, skipped_other_axis))
    if fallback_center:
        warnings.append("%d 个圆柱面读不到轴线点 originMm，孔心回退为面箱中心（沉孔/缺口孔可能偏）"
                        % fallback_center)
    if not want_axis:
        hole_axes = sorted(k for k in axis_counts if k != "oblique")
        if len(hole_axes) > 1:
            warnings.append("件上存在多个孔轴向 %s：须按轴分组（only_axis）各调一次，"
                            "否则侧孔会被当成假孔" % "/".join(hole_axes))
        if "oblique" in axis_counts:
            warnings.append("%d 个圆柱面轴向非正交（斜孔/斜面圆柱），本版不参与轴判定"
                            % axis_counts["oblique"])
    out: dict[str, Any] = {
        "faces": faces,
        "edges": edges,
        "body_count": rf.get("bodyCount"),
        "surface_area_mm2": round(area_total, 4) if area_total else None,
        "cylinderAxisCounts": axis_counts,
        "warnings": warnings,
    }
    if bounds and bounds.get("minMm") and bounds.get("maxMm"):
        out["bbox"] = {"min_mm": list(bounds["minMm"]), "max_mm": list(bounds["maxMm"])}
    return out
