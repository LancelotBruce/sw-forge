# -*- coding: utf-8 -*-
"""feat_draft 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _clear_selection, _draft_faces, _face_by_dir, _find_face, _need, _sw, _target_doc,
        math, sw_com,):
    """feat_draft 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    angle_deg = float(_need(args, "angle_deg"))
    neutral = args.get("neutral")
    if neutral is None:
        neutral = "bottom"
    faces_spec = args.get("faces") or "vertical"
    flip = bool(args.get("flip", False))
    prop_type = int(args.get("prop_type", 1))

    # 面对象全部在"选面之前"取好；FeatureManager 也在选面之前拿。
    # 2026-12-14：neutral 也接受 {point_mm, normal} 定点选面——只给六向别名时，
    # 同一方向多张面（轮毂端面 vs 辐条根面）只能靠面积蒙，蒙错就是 NO_FACE。
    if isinstance(neutral, dict):
        nf, err = _find_face(doc, neutral.get("point_mm"), neutral.get("normal"))
        if nf is None:
            raise sw_com.SwError(err or "NO_FACE：中性面点选失败")
    else:
        nf = _face_by_dir(doc, str(neutral))
    targets = _draft_faces(doc, faces_spec)
    fm = doc.FeatureManager

    _clear_selection(doc)
    if not nf["face"].Select2(False, 1):
        raise sw_com.SwError("SELECT_FAILED：中性面（%s）选不上" % (neutral,))
    for f in targets:
        if not f["face"].Select2(True, 2):
            raise sw_com.SwError("SELECT_FAILED：要拔模的面选不上（法向 %s）" % (f["normal"],))
    try:
        selected = int(sw_com._value(doc.SelectionManager, "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        selected = None

    # 立刻调用——中间不要读特征树（见 docstring 的"关键坑"）。
    r = fm.InsertMultiFaceDraft(math.radians(angle_deg), flip, False, prop_type, False, False)
    if r is None:
        raise sw_com.SwError(
            "DRAFT_FAILED：InsertMultiFaceDraft 返回空（%s°，prop_type=%d，选中 %s）"
            % (angle_deg, prop_type, selected))

    name = ""
    try:
        name = str(r.Name or "")
    except Exception:  # noqa: BLE001
        name = ""

    snap = sw_com.geometry_snapshot(doc)
    kinds = {}
    if name:
        # 用 core 的 tree_items（已验证稳定）；本包 _tree_items 在拔模之后偶发取不到名字。
        for n, k, _f in sw_com.tree_items(doc):
            if str(n).strip() == name.strip():
                kinds[n] = k
    if name and kinds.get(name, "") not in ("Draft", ""):
        raise sw_com.SwError("DRAFT_FAILED：建出的特征 %s 类型是 %s，不是拔模"
                             % (name, kinds.get(name)))

    return {
        "ok": True,
        "op": "draft",
        "angleDeg": angle_deg,
        "neutral": neutral,
        "flip": flip,
        "propType": prop_type,
        "selected": selected,
        "facesDrafted": len(targets),
        "feature": name,
        "featureType": kinds.get(name),
        "volumeMm3": snap.get("volume_mm3"),
        "bboxMm": snap.get("bbox"),
        "message": "拔模 %s° 已做：中性面 %s，%d 张面，特征 %s"
                   % (angle_deg, neutral, len(targets), name or "?"),
    }
