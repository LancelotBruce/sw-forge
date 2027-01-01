# -*- coding: utf-8 -*-
"""dwg_balloon 编排实现（从 ops_bom.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _drawing_doc, _pick_view, _sw, sw_com,
    ):
    """dwg_balloon 主体；依赖由 ops_bom.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    drw = _drawing_doc(sw, args)
    view, views = _pick_view(drw, args.get("view"))
    spec = args.get("target") or args.get("selector")
    if spec is None:
        spec = {}
        for k in ("index", "entityId", "pointMm", "radiusMm", "type", "tolMm"):
            if k in args:
                spec[k] = args.get(k)
    if not spec:
        raise sw_com.SwError("BAD_REQUEST：dwg_balloon 需要 target 选择器（index/entityId/pointMm+radiusMm）")
    from sw_drawing_anno import _dwg_target, _activate_view, _select_entity
    _activate_view(drw, view["name"])
    ent, geo = _dwg_target(view["obj"], spec, drw=drw)
    try:
        drw.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    if not _select_entity(ent, False, view["obj"]):
        raise sw_com.SwError("SELECT_FAILED：选不中所给实体，无法补球标")
    if bool(args.get("dryRun")):
        sw_com._clear_selection(drw)
        return {"ok": True, "op": "dwg_balloon", "dryRun": True, "drawing": sw_com.doc_title(drw),
                "view": view["name"], "created": False, "entity": {
                    "type": spec.get("type") or "EDGE", "circle": bool(geo.get("circle")),
                    "radiusMm": geo.get("radiusMm"), "centerMm": geo.get("centerMm"),
                    "ptsMm": geo.get("ptsMm")}}
    ext = sw_com._value(drw, "Extension")
    if ext is None:
        raise sw_com.SwError("COM_ERROR：取不到 ModelDocExtension")
    opts = sw_com._value(ext, "CreateBalloonOptions")
    if opts is None:
        raise sw_com.SwError("COM_ERROR：CreateBalloonOptions 返回空")
    for attr, val in (("Style", int(args.get("style", 1) or 1)),
                      ("Size", int(args.get("size", 1) or 1)),
                      ("UpperTextContent", int(args.get("upperTextContent", 1) or 1)),
                      ("LowerTextContent", 0)):
        try:
            setattr(opts, attr, val)
        except Exception:  # noqa: BLE001
            pass
    ret = sw_com._value(ext, "InsertBOMBalloon2", opts)
    note = None
    if ret is not None and not isinstance(ret, (bool, int, float, str)):
        note = ret
    elif isinstance(ret, (list, tuple)) and ret:
        note = ret[0]
    sw_com._clear_selection(drw)
    if note is None:
        raise sw_com.SwError("BALLOON_FAILED：InsertBOMBalloon2 未返回球标（选中实体可能不属于 BOM 组件）")
    text = None
    for getter in ("GetText", "GetBomBalloonText"):
        try:
            v = sw_com._value(note, getter)
            if v is not None and not isinstance(v, (bool, int, float)):
                text = str(v)
                break
        except Exception:  # noqa: BLE001
            pass
    pos_mm = None
    pos_arg = args.get("posMm") or args.get("positionMm")
    if pos_arg:
        try:
            ann = sw_com._value(note, "GetAnnotation")
            sw_com._value(ann, "SetPosition", float(pos_arg[0]) * 0.001,
                          float(pos_arg[1]) * 0.001, 0.0)
            pos_mm = [float(pos_arg[0]), float(pos_arg[1])]
        except Exception:  # noqa: BLE001
            pos_mm = None
    if pos_mm is None:
        try:
            ann = sw_com._value(note, "GetAnnotation")
            p = sw_com._value(ann, "GetPosition")
            pos_mm = [round(float(x) * 1000.0, 3) for x in p[:2]]
        except Exception:  # noqa: BLE001
            pos_mm = None
    return {"ok": True, "op": "dwg_balloon", "drawing": sw_com.doc_title(drw),
            "view": view["name"], "created": True, "text": text, "positionMm": pos_mm,
            "entity": {"type": spec.get("type") or "EDGE", "circle": bool(geo.get("circle")),
                       "radiusMm": geo.get("radiusMm"), "centerMm": geo.get("centerMm"),
                       "ptsMm": geo.get("ptsMm")}}
