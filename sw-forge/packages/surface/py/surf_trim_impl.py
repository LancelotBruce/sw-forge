# -*- coding: utf-8 -*-
"""surf_trim 编排实现（从 ops_surface.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _create_intersection_sketch, _feat_type, _feature_names, _parse_trim_piece_points,
        _read_trim_definition, _report, _select_trim_pieces, _select_trim_tool, _sw,
        _target_doc, sw_com,):
    """surf_trim 主体；依赖由 ops_surface.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    raw_bodies = args.get("bodies") or []
    if isinstance(raw_bodies, str):
        raw_bodies = [raw_bodies]
    bodies = [str(x).strip() for x in raw_bodies if str(x).strip()]
    tool = str(args.get("tool") or args.get("trimTool") or args.get("trim_tool") or "").strip()
    kind_hint = str(sw_com.arg(args, "toolKind", "") or "").strip().lower()
    intersections = sw_com.arg(args, "intersections", None)
    if intersections is None:
        intersections = sw_com.arg(args, "createIntersection", None)
    if intersections is None:
        intersections = not bool(tool)
    intersections = bool(intersections)
    if tool and intersections:
        raise sw_com.SwError("BAD_REQUEST：tool 与 intersections/createIntersection 只能二选一")
    if not tool and not intersections:
        raise sw_com.SwError("BAD_REQUEST：需要 tool（剪裁工具名）或 bodies（≥2 个相交曲面，自动生成交叉曲线）")
    if intersections and len(bodies) < 2:
        raise sw_com.SwError("BAD_REQUEST：自动交叉曲线需要 bodies 至少 2 个相交曲面体名")

    split_all = bool(sw_com.arg(args, "splitAll", True))
    split_type_raw = sw_com.arg(args, "splitType", "natural")
    split_type = str(split_type_raw or "natural").strip().lower()
    if split_type in ("natural", "自然", "0", "false"):
        linear = False
    elif split_type in ("linear", "line", "线性", "1", "true"):
        linear = True
    else:
        raise sw_com.SwError("BAD_REQUEST：splitType 只能是 natural（默认）或 linear")
    remove_picked = bool(sw_com.arg(args, "removePicked", True))
    sew = bool(sw_com.arg(args, "sew", False))

    # 选片点：Remove/Keep 模式由 PreTrimSurface 决定语义，点在目标片模型坐标（mm）上。
    # 兼容通用 points / piecePoints 与显式 removePoints / keepPoints。
    generic_raw = sw_com.arg(args, "points", None)
    if generic_raw is None:
        generic_raw = sw_com.arg(args, "piecePoints", None)
    if remove_picked:
        wrong_raw = sw_com.arg(args, "keepPoints", None)
        if wrong_raw:
            raise sw_com.SwError(
                "BAD_REQUEST：removePicked=true 时选片点用 points/removePoints，不要传 keepPoints")
        specific_raw = sw_com.arg(args, "removePoints", None)
        specific_label = "removePoints"
    else:
        wrong_raw = sw_com.arg(args, "removePoints", None)
        if wrong_raw:
            raise sw_com.SwError(
                "BAD_REQUEST：removePicked=false 时选片点用 points/keepPoints，不要传 removePoints")
        specific_raw = sw_com.arg(args, "keepPoints", None)
        specific_label = "keepPoints"
    piece_points = _parse_trim_piece_points(specific_raw, specific_label)
    generic_points = _parse_trim_piece_points(generic_raw, "points")
    if piece_points and generic_points and piece_points != generic_points:
        raise sw_com.SwError(
            "BAD_REQUEST：同时传了 %s 与 points/piecePoints 且内容不同，请只留一组" % specific_label)
    if not piece_points:
        piece_points = generic_points

    created_sketch = ""
    if intersections:
        created_sketch = _create_intersection_sketch(doc, bodies)
        tool = created_sketch

    def _cleanup_intersection():
        if created_sketch:
            try:
                sw_com.rollback(doc, [created_sketch])
            except Exception:  # noqa: BLE001
                pass
            sw_com._clear_selection(doc)

    used_kind = _select_trim_tool(doc, tool, kind_hint)
    if not used_kind:
        _cleanup_intersection()
        raise sw_com.SwError(
            "SELECT_FAILED：选不中剪裁工具 %s（试过 SKETCH/PLANE/REFERENCECURVES/CURVE/SURFACEBODY；"
            "可传 toolKind 指定 sketch/plane/curve/surface）" % tool)

    before_trim = _feature_names(doc)
    fm = doc.FeatureManager
    # API 参数顺序与语义见 docstring；BSplitSystemIn 与界面 Split all 相反。
    pre_ok = bool(fm.PreTrimSurface(False, not split_all, linear, remove_picked))
    if not pre_ok:
        sw_com._clear_selection(doc)
        _cleanup_intersection()
        raise sw_com.SwError("PRETRIM_FAILED：PreTrimSurface 返回 False（剪裁工具 %s）" % tool)

    picked_points = []
    if piece_points:
        try:
            picked_points = _select_trim_pieces(doc, piece_points)
        except Exception:
            sw_com._clear_selection(doc)
            _cleanup_intersection()
            raise
    try:
        feat = fm.PostTrimSurface(sew)
    except Exception as exc:  # noqa: BLE001
        sw_com._clear_selection(doc)
        _cleanup_intersection()
        raise sw_com.SwError("POSTTRIM_FAILED：PostTrimSurface 异常（%s）" % exc) from exc

    after_trim = _feature_names(doc)
    added = [n for n in after_trim if n not in before_trim]
    if feat is None:
        for n in reversed(added):
            f = sw_com.find_feature(doc, n)
            if f is not None and "Trim" in _feat_type(f):
                feat = f
                break
    if feat is None:
        _cleanup_intersection()
        raise sw_com.SwError(
            "FEATURE_FAILED：PostTrimSurface 没生成剪裁特征（工具 %s；新增特征 %r）。"
            "常见原因：剪裁工具没有切到任何曲面、或不闭合/歧义导致无法决定保留哪片；"
            "Remove/Keep selections 还需要用 points（或 removePoints/keepPoints）给出落在"
            "每片要选剪裁片上的模型坐标点（mm）；"
            "用相交曲面自动交叉曲线（省略 tool + 传 bodies）时最稳" % (tool, added))

    mode_note = "Remove selections" if remove_picked else "Keep selections"
    if picked_points:
        mode_note += "（点选 %d 片）" % len(picked_points)
    note = "曲面剪裁：工具 %s%s；Split all=%s，%s，%s" % (
        tool,
        "（自动交叉曲线）" if created_sketch else "",
        "开" if split_all else "关",
        "Natural" if not linear else "Linear",
        mode_note,
    )
    data = _report(doc, feat, note=note)
    data["trimTool"] = tool
    data["trimToolKind"] = used_kind
    if created_sketch:
        data["intersectionSketch"] = created_sketch
    data["piecePointsMm"] = [[round(float(v), 6) for v in p] for p in picked_points]
    data["piecePointCount"] = len(picked_points)
    data["options"] = {
        "splitAll": split_all,
        "splitType": "natural" if not linear else "linear",
        "removePicked": remove_picked,
        "sew": sew,
    }
    info = _read_trim_definition(feat)
    if info:
        data["trimDefinition"] = info
    try:
        data["surfaceBodyCount"] = len(doc.GetBodies2(1, True) or [])
    except Exception:  # noqa: BLE001
        pass
    return data
