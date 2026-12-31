# -*- coding: utf-8 -*-
"""surf_fill 编排实现（从 ops_surface.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _fail_feature, _report, _select_first, _selector_list, _sw, _target_doc, log,
        semantic_select, sw_com,):
    """surf_fill 主体；依赖由 ops_surface.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    boundaries = _selector_list(args.get("boundaries"))
    raw_res = args.get("resolution")
    if raw_res is None:
        resolution = 3
    else:
        try:
            resolution = int(raw_res)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：resolution 必须是整数 1/2/3") from exc
        if resolution == 32:
            resolution = 3  # 旧默认 32 不是官方档位，按旧意图取最高档
        if resolution not in (1, 2, 3):
            raise sw_com.SwError(
                "BAD_REQUEST：resolution 只能是 1/2/3（曲面填充分辨率；旧值 32 兼容为 3），收到 %s"
                % raw_res)

    curvature = str(args.get("curvature") or "").strip().lower()
    if curvature in ("contact", "swcontact", "0", "接触"):
        boundary_mark = 257
    elif curvature in ("tangent", "swtangent", "1", "相切"):
        boundary_mark = 513
    elif curvature in ("", "none", "free", "default"):
        boundary_mark = 1
    else:
        raise sw_com.SwError(
            "BAD_REQUEST：curvature 只能为空、contact 或 tangent（收到 %r）" % curvature)

    raw_options = args.get("options")
    if raw_options is None:
        options = 0
        if bool(args.get("optimizeSurface", args.get("optimize", False))):
            options |= 1
        if bool(args.get("tryToFormSolid", args.get("formSolid", False))):
            options |= 2
        if bool(args.get("mergeResult", args.get("merge", False))):
            options |= 4
        if bool(args.get("reverseDirection", False)):
            options |= 8
        if bool(args.get("reverseSurface", False)):
            options |= 16
    else:
        try:
            options = int(raw_options)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：options 必须是整数位掩码") from exc
        if options < 0:
            raise sw_com.SwError("BAD_REQUEST：options 不能为负（收到 %s）" % options)

    constraints = _selector_list(args.get("constraintCurves"))

    ext = doc.Extension
    if boundaries or constraints:
        sw_com._clear_selection(doc)
    picked_boundaries = 0
    boundary_labels = []
    for selector in boundaries:
        if isinstance(selector, dict):
            mark = int(selector.get("mark") or boundary_mark)
            try:
                info = semantic_select.select(
                    doc, selector, mark=mark, append=picked_boundaries > 0,
                    default_kind="sketch_segment", allow_group_fallback=False)
                boundary_labels.append(info.get("label") or semantic_select.label_of(selector))
                picked_boundaries += 1
            except sw_com.SwError as exc:
                log("边界 %s 没选上，继续（%s）" % (semantic_select.label_of(selector), exc))
        else:
            ok, _ = _select_first(ext, selector, ["EDGE", "SKETCH", "REFERENCE"],
                                  boundary_mark, append=picked_boundaries > 0, doc=doc)
            if ok:
                boundary_labels.append(selector)
                picked_boundaries += 1
            else:
                log("边界 %s 没选上，继续" % selector)

    if boundaries and picked_boundaries < len(boundaries):
        raise sw_com.SwError(
            "SELECT_FAILED：填充边界只选上 %d/%d（%s）"
            % (picked_boundaries, len(boundaries), "、".join(boundary_labels) or "无"))

    # sketch_contour 选中后是 IContour（SW 选择类型 96），InsertFillSurface2 仅在
    # 显式把该对象作为 VPatchBoundaries 传入时才认（官方 Insert Fill-surface 示例）；
    # 只放选择集/传 EMPTY 会返回空特征，2026-12-25 实机确认。
    contour_sel_obj = None
    for selector in boundaries:
        if isinstance(selector, dict):
            skind = str(selector.get("kind") or selector.get("type") or "sketch_segment").lower()
            if skind in ("sketch_contour", "sketchcontour", "contour"):
                try:
                    contour_sel_obj = doc.SelectionManager.GetSelectedObject6(1, boundary_mark)
                except Exception:  # noqa: BLE001
                    contour_sel_obj = None
                break

    constraint_labels = []
    for selector in constraints:
        if isinstance(selector, dict):
            try:
                info = semantic_select.select(
                    doc, selector, mark=4, append=True,
                    default_kind="sketch_segment", allow_group_fallback=False)
                constraint_labels.append(info.get("label") or semantic_select.label_of(selector))
            except sw_com.SwError as exc:
                raise sw_com.SwError(
                    "SELECT_FAILED：约束曲线 %s 没选上（%s）"
                    % (semantic_select.label_of(selector), exc)) from exc
        else:
            ok, _ = _select_first(ext, selector, ["EDGE", "SKETCH", "REFERENCE"],
                                  4, append=True, doc=doc)
            if not ok:
                raise sw_com.SwError("SELECT_FAILED：约束曲线 %s 没选上" % selector)
            constraint_labels.append(selector)

    try:
        empty = sw_com.empty_dispatch()
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：缺 pywin32（%s）" % exc)

    fm = doc.FeatureManager
    # (Resolutions, Options, VPatchBoundaries, VCurvatureControlType, VFaces, VConstraintCurves)
    if contour_sel_obj is not None:
        feat = fm.InsertFillSurface2(resolution, options, contour_sel_obj,
                                     0 if boundary_mark != 513 else 1, empty, empty)
    else:
        feat = fm.InsertFillSurface2(resolution, options, empty, empty, empty, empty)
    detail = "边界 %s（mark%s）" % (
        "、".join(boundary_labels) if boundary_labels else "沿用当前选择集", boundary_mark)
    detail += "，resolution=%s，options=%s" % (resolution, options)
    if constraint_labels:
        detail += "，约束曲线 %s（mark4）" % "、".join(constraint_labels)
    _fail_feature(feat, "填充曲面", detail)
    return _report(doc, feat)
