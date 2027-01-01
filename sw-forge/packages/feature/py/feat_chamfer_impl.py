# -*- coding: utf-8 -*-
"""feat_chamfer 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        MM, _RAY_CONVENTION, _edge_feature_failure_error, _edge_spec_list,
        _existing_modifier_features, _feature_count, _feature_tree_names,
        _index_stability_warning, _need, _select_edges_for_feature,
        _size_sanity_warnings, _size_warning_message, _sw, _target_doc, math,
    ):
    """feat_chamfer 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    width_mm = float(_need(args, "width_mm"))
    angle_deg = float(args.get("angle_deg") or 45)
    fm = doc.FeatureManager

    specs = _edge_spec_list(args)
    picked = []
    edge_selections = []
    selected_edges = None
    used_ray = False
    existing_mods = _existing_modifier_features(doc) if specs else []
    if specs:
        picked, edge_selections, selected_edges, used_ray = _select_edges_for_feature(
            doc, specs, args, "倒角", default_tol=0.3, allow_radius_legacy=True)

    w = width_mm * MM
    ang = math.radians(angle_deg)
    before_names = _feature_tree_names(doc)
    feature_count_before = _feature_count(doc)
    result = fm.InsertFeatureChamfer(1, 1, w, ang, w, 0, 0, 0)
    if result is None:
        exc = _edge_feature_failure_error(
            "CHAMFER_FAILED",
            "InsertFeatureChamfer 返回空（ChamferType 必须是 1）",
            edge_selections if specs else [], "倒角", doc,
            before_feature_names=before_names)
        exc.data["featureCountBefore"] = feature_count_before
        exc.data["featureCountAfter"] = _feature_count(doc)
        raise exc
    out = {
        "ok": True,
        "op": "chamfer",
        "width_mm": width_mm,
        "angle_deg": angle_deg,
        "edgesSelected": len(picked) if specs else None,
        "message": "倒角 %s mm × %s° 已应用到当前选中边" % (width_mm, angle_deg),
    }
    if specs:
        out["edges"] = picked
        out["edgeSelections"] = edge_selections
        # 同 feat_fillet：用写前预检的选中边数，不在特征创建后重读选择集，避免 SW
        # 消费选择集后把多条成功倒角误报成漏选。
        sel = selected_edges
        out["edgePoints"] = len(specs)
        out["edgesSelected"] = sel if sel is not None else len(picked)
        out["edgesPicked"] = len(picked)
        if used_ray:
            out["rayConvention"] = _RAY_CONVENTION
        if sel is not None and sel > len(specs):
            unit = "射线点" if all((it.get("mode") == "ray") for it in edge_selections) else "选边项"
            out["warning"] = ("%d 个%s最终选中 %d 条边（多于%s数）：容差可能过大、"
                              "抓到了相邻棱边。核对 edgeSelections[].rayRadiusMm 与 candidates 的 hit_mm。"
                              % (len(specs), unit, sel, unit))
        size_warns = _size_sanity_warnings(picked, width_mm, "倒角", "宽度")
        if size_warns:
            out["widthWarnings"] = size_warns
            msg = _size_warning_message(size_warns, "倒角", "宽度")
            out["warning"] = (out["warning"] + "；" + msg) if out.get("warning") else msg
        idx_warn = _index_stability_warning(edge_selections, existing_mods, "倒角")
        if idx_warn:
            out["indexStabilityWarning"] = idx_warn
            out["warning"] = (out["warning"] + "；" + idx_warn) if out.get("warning") else idx_warn
        if existing_mods:
            out["existingModifiers"] = existing_mods
        out["message"] = "倒角 %s mm × %s° 一次应用到 %d 条边" % (width_mm, angle_deg,
                                                              out["edgesSelected"])
    return out
