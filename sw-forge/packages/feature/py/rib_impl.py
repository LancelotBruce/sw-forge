# -*- coding: utf-8 -*-
"""feat_rib 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _clear_selection, _feature_count, _feature_tree_names, _find_feature, _geom_snapshot,
        _last_feature_info, _need, _rib_feature_names, _rib_rollback_new,
        _rib_sketch_segments, _select_sketch_mark, _sw, _sw_feature, _target_doc, math,
        sw_com,):
    """feat_rib 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    sketch = str(_need(args, "sketch") or "").strip()
    if not sketch:
        raise sw_com.SwError("BAD_REQUEST：sketch 不能为空")
    try:
        thr = float(_need(args, "thickness_mm"))
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：thickness_mm 必须是数字") from exc
    if not math.isfinite(thr) or thr <= 0:
        raise sw_com.SwError("BAD_REQUEST：thickness_mm 必须 > 0 且有限")
    try:
        ref_idx = int(args.get("reference_edge_index", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：reference_edge_index 必须是整数") from exc
    if ref_idx < 0:
        raise sw_com.SwError("BAD_REQUEST：reference_edge_index 不能为负")
    try:
        draft_ang = float(args.get("draft_angle_deg", 1.0) if args.get("draft_angle_deg") is not None else 1.0)
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：draft_angle_deg 必须是数字") from exc
    if not math.isfinite(draft_ang):
        raise sw_com.SwError("BAD_REQUEST：draft_angle_deg 必须有限")
    is_2sided = bool(args.get("is_2sided", True))
    rev_thk = bool(args.get("reverse_thickness", False))
    rev_mat = bool(args.get("reverse_material", False))
    drafted = bool(args.get("draft", False))
    draft_out = bool(args.get("draft_outward", True))
    norm_sk = bool(args.get("norm_to_sketch", False))
    draft_wall = bool(args.get("drafted_from_wall", False))
    sel_mode = str(args.get("selection") or "sketch").strip().lower()
    if sel_mode not in ("sketch", "feature", "segment", "segments"):
        raise sw_com.SwError(
            "BAD_REQUEST：selection=%s 不支持（只认 sketch/feature/segment/segments）" % sel_mode)

    feat = _find_feature(doc, sketch)
    if feat is None:
        raise sw_com.SwError("BAD_REQUEST：找不到草图 %s" % sketch)
    try:
        kind = str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind not in ("ProfileFeature", "3DProfileFeature"):
        raise sw_com.SwError("BAD_REQUEST：%s 不是草图（类型 %s）" % (sketch, kind))

    segs = _rib_sketch_segments(feat)
    if not segs:
        raise sw_com.SwError("RIB_PRECHECK_FAILED：草图 %s 没有可用的草图段（为空或读取失败）" % sketch)
    if sel_mode == "segment" and not (1 <= ref_idx <= len(segs)):
        raise sw_com.SwError(
            "RIB_PRECHECK_FAILED：selection=segment 时 reference_edge_index=%s 超出草图段范围 1..%d"
            % (ref_idx, len(segs)))

    # T30 第三批切片（2026-12-28）：筋材料侧预检。沿草图平面法向 ±n 从各段中点
    # 打射线，报告两侧有没有料。**只提示不阻断**：合法筋常画在空腔里、两侧沿法向
    # 都是空气，硬拦会误伤；真实成败仍由新增 Rib + 体积增量兜底。
    rib_material = None
    if _sw_feature is not None and not bool(args.get("skip_material_precheck", False)):
        try:
            _frame = _sw_feature._profile_spatial_frame(feat)
            rib_material = _sw_feature.rib_material_precheck(doc, feat, _frame)
        except Exception as exc:  # noqa: BLE001
            rib_material = {"performed": False, "method": "SelectByRay",
                            "reason": "%s: %s" % (type(exc).__name__, str(exc)[:160])}

    before_count = _feature_count(doc)
    ribs_before = _rib_feature_names(doc)
    before_names = _feature_tree_names(doc)
    before_snap = _geom_snapshot(doc)
    before_vol = before_snap.get("volume_mm3")
    before_bbox = before_snap.get("bbox")

    def _pick():
        _clear_selection(doc)
        if sel_mode in ("sketch", "feature"):
            if not _select_sketch_mark(doc, sketch, 0, append=False):
                raise sw_com.SwError("SELECT_FAILED：选不中草图 %s" % sketch)
            return "sketch"
        if sel_mode == "segments":
            want = list(range(len(segs)))
        else:
            want = [ref_idx - 1]
        picked = []
        for i in want:
            seg = segs[i]
            ok = False
            try:
                ok = bool(seg.Select2(False if not picked else True, 0))
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                picked.append(i + 1)
        if not picked:
            raise sw_com.SwError("SELECT_FAILED：草图段选择失败（%s）" % sketch)
        if sel_mode == "segment" and len(picked) != 1:
            raise sw_com.SwError("SELECT_FAILED：草图段选择失败（%s 第 %d 段）" % (sketch, ref_idx))
        return "segment:%s" % ",".join(str(x) for x in picked)

    fm = doc.FeatureManager
    via = _pick()
    # 2026-12-26 真机：selection=segment 时已把目标段 Select2 进选择集，再传
    # ReferenceEdgeIndex=1 会静默不生成；传 0 与 segments 全选一致可正常生成。
    insert_ref_idx = 0 if sel_mode in ("segment", "segments") else int(ref_idx)
    try:
        fm.InsertRib(bool(is_2sided), bool(rev_thk), float(thr * sw_com.MM), int(insert_ref_idx),
                     bool(rev_mat), bool(drafted), bool(draft_out),
                     float(math.radians(draft_ang)), bool(norm_sk), bool(draft_wall))
    except Exception as exc:  # noqa: BLE001
        _clear_selection(doc)
        rb = _rib_rollback_new(doc, before_names)
        raise sw_com.SwError(
            "FEAT_RIB_FAILED：InsertRib 异常：%s；rollback=%s" % (exc, rb)) from exc
    _clear_selection(doc)

    after_count = _feature_count(doc)
    new_name, new_kind = _last_feature_info(doc)
    ribs_after = _rib_feature_names(doc)
    new_ribs = [name for name in ribs_after if name not in ribs_before]
    # 2026-12-26 SW2025 实测：InsertRib 会生成派生草图并塞进新筋的子树，
    # GetLastFeatureAdded 可能回派生草图；真正可靠的是树里新增的 Rib 特征。
    if new_ribs:
        new_name = new_ribs[-1]
        new_kind = "Rib"
    added = (after_count is None or before_count is None or after_count > before_count)
    created = bool(added and new_name and new_name not in ("", "基准面1", "原点"))
    # 有没有新增：优先看新增 Rib；拿不到计数时看最后特征名变化与类型
    ok_rib = bool(new_ribs or (created and str(new_kind).lower() == "rib"))
    if not ok_rib:
        rb = _rib_rollback_new(doc, before_names)
        _mat_note = ""
        if isinstance(rib_material, dict) and rib_material.get("performed"):
            _mat_note = ("材料侧实测：+n 命中 %s/%s 段、-n 命中 %s/%s 段（%s）；"
                         % (rib_material.get("sidePlusHitCount"), rib_material.get("probedCount"),
                            rib_material.get("sideMinusHitCount"), rib_material.get("probedCount"),
                            rib_material.get("sidesWithMaterial")))
        raise sw_com.SwError(
            "RIB_NOT_CREATED：InsertRib 未生成筋特征（via=%s，特征数 %s→%s，最后特征=%s/%s；"
            "可检查轮廓是否贴靠凸台/底板，左/右反向轮廓可试 reverse_material:true；"
            "%s新增特征=%s，已回滚=%s，残留=%s）"
            % (via, before_count, after_count, new_name, new_kind, _mat_note,
               rb.get("newFeatures"), rb.get("removed"), rb.get("residual")))

    after_snap = _geom_snapshot(doc)
    after_vol = after_snap.get("volume_mm3")
    delta = None
    if isinstance(before_vol, (int, float)) and isinstance(after_vol, (int, float)):
        delta = after_vol - before_vol
    if delta is not None and delta <= 1e-6:
        rb = _rib_rollback_new(doc, before_names)
        _mat_note2 = ""
        if isinstance(rib_material, dict) and rib_material.get("performed"):
            _mat_note2 = "材料侧：%s（+n %s/%s、-n %s/%s）；" % (
                rib_material.get("sidesWithMaterial"),
                rib_material.get("sidePlusHitCount"), rib_material.get("probedCount"),
                rib_material.get("sideMinusHitCount"), rib_material.get("probedCount"))
        raise sw_com.SwError(
            "RIB_NOT_CREATED：筋特征已生成但体积没有正向变化（delta=%s；%s新增特征=%s，"
            "已回滚=%s，残留=%s）"
            % (delta, _mat_note2, rb.get("newFeatures"), rb.get("removed"), rb.get("residual")))

    warnings = []
    if delta is None:
        warnings.append("volumeDeltaUnverified：未能回读体积增量，仅按新增 Rib 特征判定成功")
    return {
        "ok": True,
        "sketch": sketch,
        "feature": new_name,
        "featureType": new_kind,
        "featureCount": {"before": before_count, "after": after_count},
        "volumeBeforeMm3": before_vol,
        "volumeAfterMm3": after_vol,
        "volumeDeltaMm3": delta,
        "bboxBeforeMm": before_bbox,
        "bboxAfterMm": after_snap.get("bbox"),
        "selection": via,
        "warnings": warnings,
        "ribMaterialPrecheck": rib_material,
        "params": {
            "thickness_mm": thr, "is_2sided": is_2sided, "reverse_thickness": rev_thk,
            "reverse_material": rev_mat, "reference_edge_index": ref_idx,
            "draft": drafted, "norm_to_sketch": norm_sk, "selection": sel_mode, "via": via,
        },
    }
