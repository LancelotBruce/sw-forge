# -*- coding: utf-8 -*-
"""surf_sweep 编排实现（从 ops_surface.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _fail_feature, _need, _report, _select_first, _sw, _target_doc, math,
        semantic_select, sw_com,
    ):
    """surf_sweep 主体；依赖由 ops_surface.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    raw_path = args.get("path")
    profile = str(args.get("profile") or "").strip()
    circular = bool(sw_com.arg(args, "circularProfile", False))
    diameter = float(args.get("diameter") or 10.0)
    twist = float(args.get("twist") or 0.0)

    if not profile and not circular:
        raise sw_com.SwError("BAD_REQUEST：要么给 profile（轮廓草图），要么 circularProfile=true")

    ext = doc.Extension
    sw_com._clear_selection(doc)

    if profile:
        ok, _ = _select_first(ext, profile, ["SKETCH"], 1, doc=doc)
        if not ok:
            raise sw_com.SwError("SELECT_FAILED：选不中轮廓草图 %s" % profile)

    if isinstance(raw_path, dict):
        # 支持只选整张草图的一部分：sketch_contour（闭合轮廓）/ sketch_segment / sketch_group
        path_sel = raw_path
        path_kind = str(raw_path.get("kind") or "sketch_contour").strip().lower()
        if circular and path_kind in ("sketch_contour", "sketchcontour", "contour"):
            # SW2025 实机：圆形轮廓扫描路径必须用选择组（界面「闭合组」）；
            # IContour(type=96) 在多轮廓草图里会被 InsertSweepSurface3 当第一个轮廓。
            sketch_name = str(raw_path.get("sketch") or "").strip()
            if not sketch_name:
                raise sw_com.SwError("BAD_REQUEST：sketch_contour 路径需要 sketch 名")
            seg_names = semantic_select.contour_segment_names(
                doc, sketch_name, raw_path.get("index", raw_path.get("contour", 1)))
            path_sel = {"kind": "sketch_group", "sketch": sketch_name,
                        "segments": seg_names}
        try:
            pinfo = semantic_select.select(
                doc, path_sel, mark=4, append=bool(profile),
                default_kind="sketch_contour", allow_group_fallback=True)
        except sw_com.SwError as exc:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中路径 %s（%s）"
                % (semantic_select.label_of(raw_path), exc)) from exc
        path_label = pinfo.get("label") or semantic_select.label_of(raw_path)
    else:
        path = str(_need(args, "path"))
        ok, _ = _select_first(ext, path, ["SKETCH"], 4, append=bool(profile), doc=doc)
        if not ok:
            raise sw_com.SwError("SELECT_FAILED：选不中路径草图 %s" % path)
        path_label = path

    fm = doc.FeatureManager
    # (Propagate, TwistCtrlOption, KeepTangency, BAdvancedSmoothing,
    #  StartMatchingType, EndMatchingType, PathAlign, UseFeatScope, UseAutoSelect,
    #  TwistAngle, BMergeSmoothFaces, CircularProfile, CircularProfileDiameter, Direction)
    # 2026-12-16 实机：TwistCtrlOption 写死 0 时 twist 不生效（bbox 仍 120.8 而非 130.4）；
    # 有 twist 时切到 swTwistControlConstantTwistAlongPath = 8（同 feat_sweep_cut 的档位）。
    if circular:
        # 圆形轮廓扫描：API 直径是米；官方示例 UseFeatScope/UseAutoSelect/BMergeSmoothFaces=True
        feat = fm.InsertSweepSurface3(
            False, (8 if twist else 0), True, True,
            0, 0, 0, True, True,
            math.radians(twist), True, True, diameter * sw_com.MM, 0,
        )
    else:
        feat = fm.InsertSweepSurface3(
            True, (8 if twist else 0), True, True,
            0, 0, 0, False, False,
            math.radians(twist), False, False, 0, 0,
        )
    detail = "轮廓 %s，路径 %s mark4" % (
        profile or ("圆形轮廓 Ø%gmm" % diameter), path_label)
    if feat is None:
        detail += "；当时选择集=%s" % (semantic_select.describe_selection(doc),)
    _fail_feature(feat, "扫描曲面", detail)
    return _report(doc, feat)
