# -*- coding: utf-8 -*-
"""dwg_detail_view 编排实现（从 ops_detail.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        VIEW_TYPE_DETAIL, _current_sheet, _drawing_doc, _next_label, _outline_mm,
        _pick_parent, _set_position, _sheet_names, _style_code, _sw, _view_brief, _views,
        sw_com, view_rules,):
    """dwg_detail_view 主体；依赖由 ops_detail.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    drw = _drawing_doc(sw, args)

    sheet = str(args.get("sheet") or "").strip()
    if sheet:
        names = _sheet_names(drw)
        if sheet not in names:
            raise sw_com.SwError("NO_SHEET：没有图纸 %r（现有：%s）" % (sheet, "、".join(names)))
        drw.ActivateSheet(sheet)
    sheet_now = _current_sheet(drw)

    parent, views_before = _pick_parent(drw, args.get("view"))
    before_names = {v["name"] for v in views_before}

    center = args.get("centerMm") or [0.0, 0.0]
    radius = float(args.get("radiusMm") if args.get("radiusMm") is not None else 10.0)
    if radius <= 0:
        raise sw_com.SwError("BAD_REQUEST：radiusMm 必须 > 0")
    cx, cy = float(center[0]), float(center[1])

    scale = float(args.get("scale") if args.get("scale") is not None else 2.0)
    if scale <= 0:
        raise sw_com.SwError("BAD_REQUEST：scale 必须 > 0")
    # T28 写前校验（#102 第②条）：局部放大比例必须严格大于父视图比例。
    # 默认 fail 硬拦；读不到父比例判 unknown 放行并告警，不冒充通过。
    try:
        scale_mode = view_rules.normalize_mode(
            args.get("scaleGate", args.get("scale_gate")), default="fail")
    except ValueError as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s" % exc) from exc
    try:
        parent_scale = sw_com._value(parent["obj"], "ScaleDecimal")
    except Exception:  # noqa: BLE001
        parent_scale = None
    scale_gate = view_rules.check_detail_scale(scale, parent_scale, scale_mode)
    if scale_gate["status"] == "fail":
        raise sw_com.SwError(
            "DETAIL_SCALE_NOT_GREATER：%s。%s" % (scale_gate["detail"], scale_gate["advice"]))
    style = _style_code(args.get("style"))
    label = str(args.get("label") or "").strip() or _next_label(drw)
    label_auto = not str(args.get("label") or "").strip()

    full_outline = bool(args.get("fullOutline", True))
    jagged = bool(args.get("jagged", False))
    no_outline = bool(args.get("noOutline", False))
    shape_intensity = int(args.get("shapeIntensity") if args.get("shapeIntensity") is not None else 1)

    place = args.get("placeMm")
    if place:
        px, py = float(place[0]), float(place[1])
    else:
        outline = _outline_mm(parent["obj"])
        if outline and len(outline) >= 4:
            px = outline[2] + 45.0
            py = (outline[1] + outline[3]) / 2.0
        else:
            px, py = 400.0, 300.0

    sw_com._clear_selection(drw)
    try:
        drw.ActivateView(parent["name"])
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "ACTIVATE_FAILED：切不到父视图 %r：%s" % (parent["name"], str(exc)[:150])) from exc

    seg = None
    try:
        seg = drw.SketchManager.CreateCircleByRadius(cx * sw_com.MM, cy * sw_com.MM, 0.0,
                                                    radius * sw_com.MM)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "DETAIL_CIRCLE_FAILED：放大圆没画出来（%s: %s）。"
            "坐标是父视图的模型坐标（mm），圆心要落在模型范围内。" % (type(exc).__name__, str(exc)[:150]))
    if seg is None:
        raise sw_com.SwError(
            "DETAIL_CIRCLE_FAILED：CreateCircleByRadius 返回空（父视图 %s，圆心 %s mm）"
            % (parent["name"], [cx, cy]))
    selected = False
    try:
        selected = bool(seg.Select2(False, 0))
    except Exception:  # noqa: BLE001
        selected = False
    if not selected:
        raise sw_com.SwError(
            "SELECT_FAILED：放大圆画出来了但选不中，CreateDetailViewAt4 需要先选中这个圆。")

    ret = sw_com._value(
        drw, "CreateDetailViewAt4",
        px * sw_com.MM, py * sw_com.MM, 0.0, int(style), float(scale), 1.0,
        str(label), 0, bool(full_outline), bool(jagged), bool(no_outline),
        int(shape_intensity))
    if ret is None:
        raise sw_com.SwError(
            "DETAIL_FAILED：CreateDetailViewAt4 返回 None（父视图 %s，标签 %s，比例 %s:1，落点 %s mm）。"
            "常见原因：放大圆没选中、圆与模型没相交、或落点压到别的视图。"
            % (parent["name"], label, scale, [px, py]))
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass

    views_after = _views(drw)
    new_ones = [v for v in views_after if v["name"] not in before_names]
    target_obj = new_ones[0]["obj"] if new_ones else ret

    # CreateDetailViewAt4 的落点会随放大圆在模型里的位置漂（实测偏 16–36 mm），
    # 所以建完统一把 Position 压回请求坐标，保证 sheet 上的位置可控。
    # 注意：直接赋 tuple 会被 gen_py 错位解读（实测写成 (0, py)），必须走 VT_ARRAY|VT_R8。
    repositioned = _set_position(target_obj, px * sw_com.MM, py * sw_com.MM)
    if repositioned:
        try:
            drw.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass

    info = _view_brief(target_obj)
    info["name"] = info.get("name") or (new_ones[0]["name"] if new_ones else None)
    info["repositioned"] = repositioned
    if info.get("type") is not None and int(info["type"]) != VIEW_TYPE_DETAIL:
        info["typeNote"] = "Type=%s（预期 3=局部放大视图）" % info.get("type")
    pos = info.get("positionMm")
    err = None
    if pos:
        err = [round(float(pos[0]) - px, 2), round(float(pos[1]) - py, 2)]
        info["positionErrorMm"] = err
    sw_com._clear_selection(drw)

    # T28 ③：建后回读（父子关系/label/位置/比例/局部圆），不一致只报不删视图
    verify = None
    try:
        evidence = sw_com.read_derived_view(target_obj)
        verify = sw_com.verify_derived(
            {"kind": "detail", "parentName": parent["name"],
             "label": info.get("label") or label, "positionMm": [px, py], "scale": scale},
            evidence)
        verify["evidence"] = evidence
    except Exception as exc:  # noqa: BLE001
        verify = {"status": "unknown", "ok": False,
                  "failures": ["建后回读异常：%s" % exc], "checks": {}}

    return {
        "ok": True,
        "op": "dwg_detail_view",
        "drawing": sw_com.doc_title(drw),
        "sheet": sheet_now,
        "parentView": parent["name"],
        "circle": {"centerMm": [cx, cy], "radiusMm": radius},
        "placeMm": [px, py],
        "style": style,
        "requestedScale": scale,
        "scaleGate": scale_gate,
        "label": info.get("label") or label,
        "labelAuto": label_auto,
        "view": info,
        "verify": verify,
        "newViews": [v["name"] for v in new_ones],
        "views": [v["name"] for v in views_after],
    }
