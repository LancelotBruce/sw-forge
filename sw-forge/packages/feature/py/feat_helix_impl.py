# -*- coding: utf-8 -*-
"""feat_helix 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        HELIX_HEIGHT_TYPES, MM, _clear_selection, _helix_numbers, _part_box_mm,
        _select_sketch, _sw, _target_doc, math, sw_com,
    ):
    """feat_helix 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    height_type = int(args.get("height_type", 0))
    if height_type not in HELIX_HEIGHT_TYPES:
        raise sw_com.SwError("BAD_REQUEST：height_type 只认 0/1/2/3（0=螺距+圈数, 1=高度+圈数, "
                             "2=高度+螺距, 3=涡状线）（%r）" % (height_type,))

    height_m, pitch_m, rev = _helix_numbers(
        args.get("height_mm"), args.get("pitch_mm"), args.get("revolutions"), height_type)

    diameter_mm = args.get("diameter_mm")
    plane = str(args.get("plane") or "front")
    sketch_name = args.get("sketch")
    start_mm = None

    if diameter_mm not in (None, ""):
        d = float(diameter_mm)
        if d <= 0:
            raise sw_com.SwError("BAD_REQUEST：diameter_mm 必须 > 0")
        sk = sw_com.sketch(doc, on=plane, entities=[
            {"type": "circle", "center": [0, 0], "radius": d / 2.0}])
        sketch_name = sk["name"]
        # 螺旋线从草图 X 轴（起始角 0）那个点长起——算出它的模型坐标，
        # 下一步 `sw_forge_ref_plane(curve=…, point=startPointMm)` 正好要这个点。
        if sk.get("transform"):
            try:
                start_mm = sw_com._sketch_to_model(
                    sk["transform"], [[d / 2.0, 0.0, 0.0]])[0]
            except Exception:  # noqa: BLE001
                start_mm = None
    if not sketch_name:
        raise sw_com.SwError("BAD_REQUEST：给 sketch（已有草图名）或 diameter_mm（自建圆草图）")

    # before 必须在选草图之前读（选完之后读树会阻塞）。
    before = set(n for n, _k, _f in sw_com.tree_items(doc))

    if not _select_sketch(doc, sketch_name):
        raise sw_com.SwError("SELECT_FAILED：选不上草图 %s" % sketch_name)

    taper_deg = float(args.get("taper_angle_deg") or 0.0)
    start_deg = float(args.get("start_angle_deg") or 0.0)
    taper_on = bool(taper_deg) or bool(args.get("taper_outward")) or bool(args.get("taper_inward"))
    try:
        r = doc.InsertHelix(
            bool(args.get("reversed", False)),
            bool(args.get("clockwise", False)),
            taper_on,                                   # Tapered：是否带锥度
            bool(args.get("taper_outward", False)),      # Outward：锥度朝外
            height_type, height_m, pitch_m, rev,
            math.radians(taper_deg),                     # TaperAngle
            math.radians(start_deg))                     # StartAngle
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("HELIX_FAILED：InsertHelix 抛异常 %s" % exc)

    # 调用后先清选择集，再读树——避免选择集挂树上导致读树阻塞。
    _clear_selection(doc)

    new_items = [(n, k) for n, k, _f in sw_com.tree_items(doc) if n not in before]
    name = ""
    kind = ""
    for n, k in new_items:
        if "螺旋线" in n or (k or "").lower().endswith("helix"):
            name, kind = n, k
            break
    if not name:
        raise sw_com.SwError(
            "HELIX_FAILED：InsertHelix 返回 %r，但特征树里没看到螺旋线特征（新增 %s）"
            % (r, [n for n, _k in new_items]))

    return {
        "ok": True,
        "op": "helix",
        "sketch": sketch_name,
        "heightMm": round(height_m / MM, 6),
        "pitchMm": round(pitch_m / MM, 6),
        "revolutions": round(rev, 6),
        "heightType": height_type,
        "heightTypeName": HELIX_HEIGHT_TYPES[height_type],
        "clockwise": bool(args.get("clockwise", False)),
        "taperAngleDeg": taper_deg,
        "startAngleDeg": start_deg,
        "feature": name,
        "featureType": kind,
        "startPointMm": [round(v, 6) for v in start_mm] if start_mm else None,
        "partBoxMm": _part_box_mm(doc),
        "message": "螺旋线 %s 已建：高 %s mm，螺距 %s mm，%s 圈（%s）"
                   % (name, round(height_m / MM, 4), round(pitch_m / MM, 4),
                      round(rev, 4), HELIX_HEIGHT_TYPES[height_type]),
    }
