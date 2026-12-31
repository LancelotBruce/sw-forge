# -*- coding: utf-8 -*-
"""feat_fillet 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        MM, _RAY_CONVENTION, _edge_feature_failure_error, _edge_spec_list,
        _existing_modifier_features, _feature_count, _feature_tree_names,
        _index_stability_warning, _need, _select_edges_for_feature, _size_sanity_warnings,
        _size_warning_message, _sw, _target_doc,):
    """feat_fillet 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    radius_mm = float(_need(args, "radius_mm"))
    fm = doc.FeatureManager

    specs = _edge_spec_list(args)
    picked = []
    edge_selections = []
    selected_edges = None
    used_ray = False
    existing_mods = _existing_modifier_features(doc) if specs else []
    if specs:
        # 顶层 radius_mm 是成品圆角半径，不是射线容差；射线容差只读显式
        # ray_radius_mm/tolerance_mm 或每条边的 ray_radius_mm/tolerance_mm/radius_mm，
        # 默认 0.3mm。旧实现回退到 args["radius_mm"]，R16 圆角会默认抓 4mm 外的棱边。
        picked, edge_selections, selected_edges, used_ray = _select_edges_for_feature(
            doc, specs, args, "圆角", default_tol=0.3, allow_radius_legacy=False)

    # 未带 edges/edge_indices/persistent_refs 时，FeatureFillet3 直接作用于
    # 前置 sw_feat_pick 选好的当前选择集（保持旧用法不变）。
    r = radius_mm * MM
    before_names = _feature_tree_names(doc)
    feature_count_before = _feature_count(doc)
    result = fm.FeatureFillet3(2, r, 0, 0, 0, 0, 0, 0, None, None, None, None, None, None)
    if result is None:
        exc = _edge_feature_failure_error(
            "FILLET_FAILED",
            "FeatureFillet3 返回空（Options 必须是 2，半径 %smm）" % radius_mm,
            edge_selections if specs else [], "圆角", doc,
            before_feature_names=before_names)
        exc.data["featureCountBefore"] = feature_count_before
        exc.data["featureCountAfter"] = _feature_count(doc)
        raise exc
    out = {
        "ok": True,
        "op": "fillet",
        "radius_mm": radius_mm,
        "edgesSelected": len(picked) if specs else None,
        "message": "圆角 %s mm 已应用到当前选中边" % radius_mm,
    }
    if specs:
        out["edges"] = picked
        out["edgeSelections"] = edge_selections
        # R6（2026-12-21）：圆角按**边**算，不按射线点算。两个点打在同一条边上只会倒一条边。
        # 2026-12-26 v2 重做现场：FeatureFillet3 成功后 SW 选择集可能被消费到只剩 1 个对象，
        # 再读 _selected_edge_count 会把 2 条成功圆角误报成 1 条；这里直接沿用写前预检
        # 的一一对应计数（重复命中/漏选已在 FeatureFillet3 之前阻断）。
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
        size_warns = _size_sanity_warnings(picked, radius_mm, "圆角", "半径")
        if size_warns:
            out["radiusWarnings"] = size_warns
            msg = _size_warning_message(size_warns, "圆角", "半径")
            out["warning"] = (out["warning"] + "；" + msg) if out.get("warning") else msg
        idx_warn = _index_stability_warning(edge_selections, existing_mods, "圆角")
        if idx_warn:
            out["indexStabilityWarning"] = idx_warn
            out["warning"] = (out["warning"] + "；" + idx_warn) if out.get("warning") else idx_warn
        if existing_mods:
            out["existingModifiers"] = existing_mods
        out["message"] = "圆角 %s mm 一次应用到 %d 条边" % (radius_mm, out["edgesSelected"])
    return out
