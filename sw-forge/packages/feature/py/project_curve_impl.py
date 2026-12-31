# -*- coding: utf-8 -*-
"""feat_project_curve 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _clear_selection, _feature_count, _find_face, _geom_snapshot, _last_feature_info,
        _need, _select_face, _select_sketch_mark, _sw, _target_doc, sw_com,):
    """feat_project_curve 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    src = str(_need(args, "sketch")).strip()
    dst_sketch = str(args.get("sketch2") or "").strip()
    point = args.get("face_point_mm")
    if not dst_sketch and not point:
        raise sw_com.SwError(
            "BAD_REQUEST：要么给 sketch2（草图到草图），要么给 face_point_mm（草图到面）"
        )
    if dst_sketch and dst_sketch == src:
        raise sw_com.SwError("BAD_REQUEST：sketch2 不能和 sketch 相同")

    before_count = _feature_count(doc)
    _clear_selection(doc)
    if not _select_sketch_mark(doc, src, 0, append=False):
        raise sw_com.SwError("SELECT_FAILED：选不中源草图 %s（名字要对得上特征树）" % src)

    if dst_sketch:
        if not _select_sketch_mark(doc, dst_sketch, 0, append=True):
            raise sw_com.SwError("SELECT_FAILED：选不中目标草图 %s" % dst_sketch)
        mode = "sketch2sketch"
    else:
        # _find_face 返回的是 dict（{"face":…, "box_mm":…, "normal":…}），不是 IFace2。
        # 2026-12-13：早先直接把 dict 传给 _select_face，Select4/Select2 全线 AttributeError，
        # 于是草图→面恒报 SELECT_FAILED。这里必须解包出 ["face"]。
        found, err = _find_face(doc, point, args.get("normal"))
        if found is None:
            raise sw_com.SwError("NO_FACE：%s" % err)
        face = found["face"] if isinstance(found, dict) else found
        if not _select_face(face, append=True):
            raise sw_com.SwError("SELECT_FAILED：选不中目标面")
        mode = "sketch2face"

    selected = int(sw_com._value(doc.SelectionManager, "GetSelectedObjectCount2", -1) or 0)
    try:
        feat = sw_com._value(doc, "InsertProjectedSketch2",
                             1 if args.get("reverse") else 0)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "PROJECT_FAILED：InsertProjectedSketch2 调用失败（%s）" % exc
        ) from exc
    # 2026-12-13 实测：InsertProjectedSketch2 的**返回值不可信**——曲线建成时也可能返回
    # None（probe2 即如此），反过来也出现过 CDispatch。所以成败只认特征树：
    # 增量 ≥1 且末特征不是草图/轮廓（本机投影曲线是「曲线1」/`RefCurve`）。
    # 返回值仅用来回填名字。reverse=true 静默不建特征时，增量 0 → 照常抛 PROJECT_FAILED。
    after_count = _feature_count(doc)
    name, kind = _last_feature_info(doc)
    if feat is not None:
        try:
            name = str(sw_com._value(feat, "Name")) or name
        except Exception:  # noqa: BLE001
            pass
    grew = (before_count is not None and after_count is not None
            and after_count > before_count)
    if not grew or kind in ("Sketch", "ProfileFeature"):
        raise sw_com.SwError(
            "PROJECT_FAILED：没生成投影曲线（特征数 %s → %s，末特征 %s/%s，选择集 %d 个对象；"
            "草图到面时 reverse 反向后会落空，两草图求交时轮廓必须真的相交）"
            % (before_count, after_count, name or "空", kind or "?", selected)
        )

    snap = _geom_snapshot(doc)
    return {
        "ok": True,
        "op": "project_curve",
        "mode": mode,
        "sketch": src,
        "sketch2": dst_sketch or None,
        "selected": selected,
        "feature": name,
        "featureType": kind,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "volumeMm3": snap.get("volume_mm3"),
        "bboxMm": snap.get("bbox"),
        "message": "投影曲线 %s 已生成（%s，选择集 %d 个对象，类型 %s）"
                   % (name or "?", "两草图求交" if mode == "sketch2sketch" else "草图投到面",
                      selected, kind or "?"),
    }
