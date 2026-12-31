# -*- coding: utf-8 -*-
"""feat_split_line 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _body_faces, _clear_selection, _feature_count, _find_face, _geom_snapshot,
        _last_feature_info, _need, _promote_construction_segments, _select_sketch_mark, _sw,
        _target_doc, sw_com,):
    """feat_split_line 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    src = str(_need(args, "sketch")).strip()
    specs = args.get("faces") or []
    if not specs:
        raise sw_com.SwError("BAD_REQUEST：faces 不能为空（每项给 point_mm，可带 normal）")
    directional = bool(args.get("directional", False))
    flip = bool(args.get("flip", False))
    include_construction = bool(
        sw_com.arg(args, "includeConstruction", False)
        or sw_com.arg(args, "projectConstruction", False)
    )

    faces_before = len(_body_faces(doc, include_surfaces=True))
    before_count = _feature_count(doc)
    before_names = set()
    cursor = sw_com._value(doc, "FirstFeature")
    while cursor is not None:
        before_names.add(str(sw_com._value(cursor, "Name")))
        cursor = sw_com._value(cursor, "GetNextFeature")
    _clear_selection(doc)

    promoted, skipped_centerlines = [], []
    if include_construction:
        promoted, skipped_centerlines = _promote_construction_segments(doc, src)
        _clear_selection(doc)

    if not _select_sketch_mark(doc, src, 4, append=False):
        raise sw_com.SwError("SELECT_FAILED：选不中草图 %s（或没能带上 Mark=4）" % src)

    picked = 0
    methods = []
    for index, spec in enumerate(specs, start=1):
        if isinstance(spec, dict):
            point, normal = spec.get("point_mm"), spec.get("normal")
        else:
            point, normal = spec, None
        found, err = _find_face(doc, point, normal, include_surfaces=True)
        if found is None:
            raise sw_com.SwError("NO_FACE：第 %d 个目标面找不到（%s）" % (index, err))
        # 同 feat_project_curve：_find_face 返回 dict，必须解包成 IFace2。
        # 早先这里把 dict 当面用，Select2 抛 AttributeError 被吞掉，等于**永远**走射线兜底
        # （回包 methods 恒为 SelectByRay 就是这个原因），掩盖了类型错误。
        face = found["face"] if isinstance(found, dict) else found
        # 仍必须 Mark=1，而 Select4 没有 mark 参数，所以主路径仍是 Select2(Append, 1)；
        # 本机 2026-12-13 实测它对箱体面返回 False，射线后备（第 10 参带 Mark）是实际可用路径。
        ok = False
        method = ""
        try:
            ok = bool(face.Select2(True, 1))
            method = "Select2"
        except Exception:  # noqa: BLE001
            ok = False
        if not ok and point:
            ok = sw_com._pick_by_ray(doc, point, type_wanted=2,
                                     append=True, mark=1)
            method = "SelectByRay"
        if not ok:
            raise sw_com.SwError("SELECT_FAILED：第 %d 个目标面选不中（Mark=1）" % index)
        methods.append(method)
        picked += 1

    try:
        sw_com._value(doc, "InsertSplitLineProject", directional, flip)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "SPLIT_FAILED：InsertSplitLineProject 调用失败（%s）" % exc
        ) from exc

    faces_after = len(_body_faces(doc, include_surfaces=True))
    after_count = _feature_count(doc)
    name, kind = _last_feature_info(doc)
    # InsertSplitLineProject 是 void，GetLastFeatureAdded 在部分版本会指到旧草图；
    # 以特征树新增项为准。
    cursor = sw_com._value(doc, "FirstFeature")
    while cursor is not None:
        nm = str(sw_com._value(cursor, "Name"))
        if nm not in before_names:
            name = nm
            try:
                kind = str(sw_com._value(cursor, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                pass
        cursor = sw_com._value(cursor, "GetNextFeature")
    grew = faces_after > faces_before
    if not grew and not (before_count is not None and after_count is not None
                         and after_count > before_count):
        raise sw_com.SwError(
            "SPLIT_FAILED：没生成分割线（草图 mark4 + %d 张面 mark1；"
            "草图轮廓要压在面上，且面要在投影方向的可达范围内）" % picked
        )

    snap = _geom_snapshot(doc)
    return {
        "ok": True,
        "op": "split_line",
        "sketch": src,
        "faces": picked,
        "selectMethods": methods,
        "directional": directional,
        "flip": flip,
        "includeConstruction": include_construction,
        "promotedConstructionSegments": promoted,
        "promotedConstructionCount": len(promoted),
        "skippedCenterlines": skipped_centerlines,
        "feature": name,
        "featureType": kind,
        "facesBefore": faces_before,
        "facesAfter": faces_after,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "volumeMm3": snap.get("volume_mm3"),
        "message": "分割线 %s 已生成：%d 张面参与，面数 %d → %d%s"
                   % (name or "?", picked, faces_before, faces_after,
                      "；已把 %d 段构造几何转为普通几何" % len(promoted)
                      if promoted else ""),
    }
