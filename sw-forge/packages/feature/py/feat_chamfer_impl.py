# -*- coding: utf-8 -*-
"""feat_chamfer 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        MM, _RAY_CONVENTION, _edge_feature_failure_error, _edge_spec_list,
        _existing_modifier_features, _feature_count, _feature_tree_names,
        _geom_snapshot, _index_stability_warning, _last_feature_info,
        _modifier_geom_stats, _need, _rename_new_modifier_feature,
        _select_edges_for_feature, _size_sanity_warnings, _size_warning_message,
        _sw, _target_doc, math, sw_com,):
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
    stats_before = _modifier_geom_stats(doc)
    result = fm.InsertFeatureChamfer(1, 1, w, ang, w, 0, 0, 0)
    if result is None:
        exc = _edge_feature_failure_error(
            "CHAMFER_FAILED",
            "InsertFeatureChamfer 返回空（ChamferType 必须是 1）",
            edge_selections if specs else [], "倒角", doc,
            before_feature_names=before_names)
        exc.data["featureCountBefore"] = feature_count_before
        exc.data["featureCountAfter"] = _feature_count(doc)
        exc.data["geometryBefore"] = stats_before
        exc.data["geometryAfter"] = _modifier_geom_stats(doc)
        raise exc

    def _feature_name(obj):
        if obj is None:
            return ""
        try:
            return str(sw_com._value(obj, "Name") or "")
        except Exception:  # noqa: BLE001
            return ""

    actual_name = _feature_name(result)
    feature_type = ""
    try:
        feature_type = str(sw_com._value(result, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        feature_type = ""
    if not actual_name:
        try:
            actual_name, feature_type = _last_feature_info(doc)
        except Exception:  # noqa: BLE001
            actual_name, feature_type = "", feature_type
    final_name, renamed_from = _rename_new_modifier_feature(
        result, actual_name, "倒角", before_names)
    feature_count_after = _feature_count(doc)
    stats_after = _modifier_geom_stats(doc)
    out = {
        "ok": True,
        "op": "chamfer",
        "width_mm": width_mm,
        "angle_deg": angle_deg,
        "edgesSelected": len(picked) if specs else None,
        "featureName": final_name or None,
        "featureType": feature_type or None,
        "renamedFrom": renamed_from,
        "featureCountBefore": feature_count_before,
        "featureCountAfter": feature_count_after,
        "geometryBefore": stats_before,
        "geometryAfter": stats_after,
        "message": "倒角 %s mm × %s° 已应用到当前选中边" % (width_mm, angle_deg),
    }
    vb, va = stats_before.get("volumeMm3"), stats_after.get("volumeMm3")
    out["volumeBeforeMm3"] = vb
    out["volumeAfterMm3"] = va
    out["volumeDeltaMm3"] = (round(float(va) - float(vb), 4)
                             if vb is not None and va is not None else None)
    fb, fa = stats_before.get("faceCount"), stats_after.get("faceCount")
    out["faceCountBefore"] = fb
    out["faceCountAfter"] = fa
    out["faceCountDelta"] = (int(fa) - int(fb)
                             if fb is not None and fa is not None else None)
    if final_name:
        base_msg = "倒角 %s mm × %s° 已应用到当前选中边" % (width_mm, angle_deg)
        out["message"] = "%s（%s）" % (base_msg, final_name)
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
