# -*- coding: utf-8 -*-
"""cosmetic_thread 编排实现（从 ops_cosmetic.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        MM, _all_circular_edges, _diameter_from_size, _match_thread_edge, _parse_end,
        _parse_standard, _sw, _target_doc, log, sw_com,):
    """cosmetic_thread 主体；依赖由 ops_cosmetic.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)

    pt = args.get("edge_point_mm")
    if not (isinstance(pt, (list, tuple)) and len(pt) == 3):
        raise sw_com.SwError(
            "BAD_REQUEST：给 edge_point_mm:[x,y,z]（mm，圆边上一点或孔口圆心）")
    edge_mm = [float(pt[0]), float(pt[1]), float(pt[2])]
    px, py, pz = (v * MM for v in edge_mm)

    center_mm = args.get("edge_center_mm")
    if center_mm is not None:
        if not (isinstance(center_mm, (list, tuple)) and len(center_mm) == 3):
            raise sw_com.SwError(
                "BAD_REQUEST：edge_center_mm 必须是 [x,y,z]（mm），或直接省略")
        center_mm = [float(v) for v in center_mm]

    size = str(args.get("size") or "M12x1.75").strip()
    standard = _parse_standard(args.get("standard"))
    std_type = str(args.get("standard_type") or "机械螺纹")
    end_type = _parse_end(args.get("end_type"))
    depth_mm = float(args.get("depth_mm", 0.0) or 0.0)
    note = str(args.get("note") or size)

    dia_mm = args.get("diameter_mm")
    if dia_mm in (None, ""):
        dia_mm = _diameter_from_size(size)
    if dia_mm is None or float(dia_mm) <= 0:
        # 圆心吸附依赖直径；没有规格时无法从圆心判断是哪个孔。
        dia_mm = None
    else:
        dia_mm = float(dia_mm)
    dia_m = (dia_mm or 0.0) * MM

    doc.ClearSelection2(True)
    selected = False
    select_error = None
    try:
        selected = bool(doc.Extension.SelectByID2(
            "", "EDGE", px, py, pz, False, 0, sw_com.empty_dispatch(), 0))
    except Exception as exc:  # noqa: BLE001
        select_error = str(exc)[:160]
        log("装饰螺纹首次选边异常：%s" % select_error)

    matched = None
    selected_via = "exact_point"
    if not selected:
        try:
            matched = _match_thread_edge(
                doc, edge_mm, dia_mm, center_mm=center_mm)
        except Exception as exc:  # noqa: BLE001
            log("装饰螺纹圆边兜底匹配异常：%s" % exc)
            matched = None

        if matched and not matched.get("ambiguous") and matched.get("pointMm"):
            pmm = matched["pointMm"]
            try:
                selected = bool(doc.Extension.SelectByID2(
                    "", "EDGE", pmm[0] * MM, pmm[1] * MM, pmm[2] * MM,
                    False, 0, sw_com.empty_dispatch(), 0))
                if selected:
                    selected_via = matched.get("via") or "nearest_edge"
            except Exception as exc:  # noqa: BLE001
                log("装饰螺纹吸附后选边异常：%s" % exc)
                selected = False

    if not selected:
        # 兜底也没选中：把候选圆边枚举出来，让上层/用户能直接改传参。
        candidates = []
        if matched and matched.get("ambiguous"):
            candidates = matched.get("candidates") or []
        else:
            try:
                candidates = _all_circular_edges(doc)[:8]
            except Exception:  # noqa: BLE001
                candidates = []

        lines = []
        for edge, geom in candidates:
            c = geom.get("centerMm")
            cs = "(%g, %g, %g)" % (c[0], c[1], c[2]) if c else "?"
            kind = "完整圆" if geom.get("closed") else "圆弧"
            lines.append("  r=%g mm 圆心=%s（%s）" % (geom["radiusMm"], cs, kind))

        tip = (
            "NO_EDGE：在 (%.2f, %.2f, %.2f) mm 没选中装饰螺纹需要的圆边。"
            "装饰螺纹选孔口/轴端的圆周边，而不是圆心、圆柱面中部或草图线段。"
            % tuple(edge_mm)
        )
        if dia_mm is None and center_mm is None:
            tip += (
                "若传的是圆心坐标，请同时给 size（如 \"M12x1.75\"）或 diameter_mm，"
                "或改传圆周上一点 / edge_center_mm。"
            )
        else:
            tip += (
                "也可直接给圆周点（如孔口 r=6.1、圆心 y=20 → [6.1,20,0]），"
                "或用 edge_center_mm 明确孔心。"
            )
        if select_error:
            tip += " COM 选边报错：%s。" % select_error
        if lines:
            tip += "当前零件前 %d 条圆边：\n" % len(lines) + "\n".join(lines)
        else:
            tip += "当前实体没枚举到圆边（可能没有孔/轴、文档是工程图/草图，或实体被压缩）。"
        raise sw_com.SwError(tip)

    feat = None
    try:
        feat = doc.FeatureManager.InsertCosmeticThread3(
            int(standard), std_type, size, dia_m, int(end_type), depth_mm * MM, note)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "COSMETIC_THREAD_FAILED：InsertCosmeticThread3 抛错（%s）；"
            "检查标准枚举/尺寸字符串/直径是否合法" % str(exc)[:160]) from exc
    if feat is None:
        raise sw_com.SwError(
            "COSMETIC_THREAD_FAILED：InsertCosmeticThread3 返回空。"
            "选中的边必须是圆边（孔口/外圆），标准/尺寸字符串要合法（如 GB + \"M12x1.75\"）。")

    name = ""
    kind = ""
    try:
        name = str(sw_com._value(feat, "Name") or "")
    except Exception as exc:  # noqa: BLE001
        log("装饰螺纹线读名字失败：%s" % exc)
    try:
        kind = str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception as exc:  # noqa: BLE001
        log("装饰螺纹线读类型失败：%s" % exc)

    selected_edge = {"via": selected_via}
    if matched and not matched.get("ambiguous"):
        g = matched.get("geom") or {}
        selected_edge.update({
            "centerMm": g.get("centerMm"),
            "radiusMm": round(g["radiusMm"], 4) if g.get("radiusMm") is not None else None,
            "distanceMm": (round(matched["distMm"], 4)
                           if matched.get("distMm") is not None else None),
            "pointMm": ([round(v, 4) for v in matched["pointMm"]]
                        if matched.get("pointMm") else None),
        })

    return {
        "ok": True,
        "name": name,
        "featureType": kind,
        "standard": int(standard),
        "standardType": std_type,
        "size": size,
        "diameterMm": round(dia_mm, 3) if dia_mm is not None else None,
        "endType": int(end_type),
        "depthMm": depth_mm,
        "note": note,
        "edgePointMm": edge_mm,
        "edgeCenterMm": center_mm,
        "selectedEdge": selected_edge,
        "message": "已加装饰螺纹线 %s（%s %s，大径 Ø%g mm）；注解特征，体积/表面积不变；"
                   "在特征树「注解」文件夹下（顶层 Feature 链看不到，用 FeatureByName 找）"
                   % (name, std_type, size, dia_mm or 0.0),
    }
