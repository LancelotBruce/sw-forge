# -*- coding: utf-8 -*-
"""feat_mirror_feature 编排实现（从 ops_mirror.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        MARK_FEATURE, MARK_PLANE, _check_plane_through_centroid, _delete_feature_fast,
        _last_feature, _mirror_target_items, _resolve_about, _sw, _target_doc, _top_features,
        log, mirror_of_mirror_report, sw_com, time,):
    """feat_mirror_feature 主体；依赖由 ops_mirror.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    t_ref = time.perf_counter()
    ref = _resolve_about(doc, args.get("about"))
    resolve_ms = int((time.perf_counter() - t_ref) * 1000)
    plane_name = ref.get("name") or ref.get("label")

    feats = args.get("features") or []
    if isinstance(feats, str):
        feats = [feats]
    if args.get("feature"):
        feats = [args["feature"]] + list(feats or [])
    feats = [str(f) for f in feats if str(f).strip()]
    if not feats:
        raise sw_com.SwError("BAD_REQUEST：要镜像哪个特征？给 feature 或 features")

    # T30 第三批切片（2026-12-28）：二次镜像预检。
    # 目标是「镜向N」特征本身时，SW 多半静默不建或把已有镜像副本再镜像一遍
    # （4 份重叠），要白等一次 InsertMirrorFeature2 再走空壳回滚。写前挡掉；
    # force:true 放行（与 SUSPECT_PLANE 同一开关，老调用不受影响）。
    mirror_targets = mirror_of_mirror_report(_mirror_target_items(doc, feats))
    if mirror_targets["isMirrorOfMirror"] and not bool(args.get("force", False)):
        err = sw_com.SwError(
            "MIRROR_OF_MIRROR：要镜像的特征里已经包含镜像特征 %s。对「镜向N」再镜像"
            "会得到空壳或把同一特征镜像成 4 份重叠。请镜像原创特征（切除-拉伸/凸台等），"
            "或改用另一张过质心的面做第二次镜像；确要照做请加 force:true"
            % "、".join("%s(%s)" % (h["name"], h["typeName"] or "类型未知")
                        for h in mirror_targets["mirrorTargets"]))
        err.data = {
            "precheck": "MIRROR_OF_MIRROR",
            "mirrorTargets": mirror_targets["mirrorTargets"],
            "targetPrecheck": mirror_targets,
        }
        raise err

    geom_arg = args.get("geom_pattern")
    geom_auto = False
    if geom_arg is None:
        # 2026-12-25（零件15 镜向2 实测）：放样/圆顶这类曲面特征，勾「几何体阵列」镜像后
        # 形状会走样（镜像圆顶 5580.13、y 只到 213.29），不勾才与源件逐位一致（5270.73、
        # y 到 225.64）。未显式给 geom_pattern 时：含 Dome/Blend/Boundary/Sweep 自动 False。
        kinds = []
        for nm in feats:
            try:
                kinds.append(str(sw_com._value(doc.FeatureByName(nm), "GetTypeName2") or ""))
            except Exception:  # noqa: BLE001
                kinds.append("")
        sensitive = any(("Dome" in k or "Blend" in k or "Boundary" in k or "Sweep" in k
                         or any(w in nm for w in ("圆顶", "放样", "边界", "扫描")))
                        for k, nm in zip(kinds, feats))
        geom = not sensitive
        geom_auto = True
    else:
        geom = bool(geom_arg)
    merge = bool(args.get("merge", True))

    # ── R3（2026-12-21）：空镜像快速回滚 ──────────────────────────────────
    # 流水里 4 次 MIRROR_EMPTY 每次要白等 13–20 s 才发现是空壳。拆开计时
    # （5 特征试件）发现贵的是**扫树**，不是镜像本身：
    #   sw_com.tree_items 一趟 1.8–2.6 s（递归子特征链）；一次 feat_mirror 原来
    #   扫三趟（挑基准面 _ref_planes 一趟、镜像前 mirrors_before 一趟、镜像后
    #   再一趟）；空壳回滚 sw_com.rollback 里的 find_feature 又递归扫两趟（~4.3 s）。
    #   而 InsertMirrorFeature2 ~0.1 s、rebuild ~0.15 s、mass_properties 1–20 ms。
    # 现在全换成便宜读数：
    #   · 挑基准面：_top_features 只走顶层链（基准面必在顶层，见该函数说明）
    #   · 镜像前后判"建没建出镜向特征"：GetLastFeatureAdded 名字变没变（一次 COM 读）
    #   · 空壳删除：_delete_feature_fast（顶层链找对象 + GetFeatureCount 回读）
    timing = {}
    timing["resolveAboutMs"] = resolve_ms
    t_all = time.perf_counter()
    last0 = _last_feature(doc)
    center0 = None
    t0 = time.perf_counter()
    try:
        mp0 = sw_com.mass_properties(doc) or {}
        v0 = mp0.get("volume_mm3")
        center0 = mp0.get("center_mm")
    except Exception:  # noqa: BLE001
        v0 = None
    timing["massMs"] = int((time.perf_counter() - t0) * 1000)

    doc.ClearSelection2(True)
    if ref["kind"] == "plane":
        _check_plane_through_centroid(doc, ref, args, center0)
        picked_ref = sw_com.select_by_id2(doc, plane_name, "PLANE", False, MARK_PLANE)
    else:
        picked_ref, _ref_view = sw_com.select_face_with_view_retry(
            doc, ref["point_mm"], append=False, mark=MARK_PLANE)
    if not picked_ref:
        raise sw_com.SwError("SELECT_FAILED：镜像面 %r 选不中" % plane_name)
    picked = []
    for name in feats:
        if sw_com.select_by_id2(doc, name, "BODYFEATURE", True, MARK_FEATURE):
            picked.append(name)
    if not picked:
        raise sw_com.SwError("SELECT_FAILED：特征 %r 一个都没选中" % feats)

    t0 = time.perf_counter()
    feat = doc.FeatureManager.InsertMirrorFeature2(False, geom, merge, False, 0)
    sw_com.rebuild(doc)
    timing["insertMs"] = int((time.perf_counter() - t0) * 1000)

    t0 = time.perf_counter()
    last1 = _last_feature(doc)
    created = bool(last1[0]) and last1[0] != last0[0]
    new_mirrors = [last1[0]] if created else []
    t1 = time.perf_counter()
    try:
        v1 = (sw_com.mass_properties(doc) or {}).get("volume_mm3")
    except Exception:  # noqa: BLE001
        v1 = None
    delta = (v1 - v0) if (v0 is not None and v1 is not None) else None
    failed = (delta is None) or abs(delta) < 1e-6
    t2 = time.perf_counter()
    timing["lastMs"] = int((t1 - t0) * 1000)
    timing["mass1Ms"] = int((t2 - t1) * 1000)
    timing["verifyMs"] = int((t2 - t0) * 1000)
    # mirrorFeatures 字段只在成功回包里用；失败路径要马上回滚，不走这一趟顶层链
    mirrors = []
    if not failed:
        t2b = time.perf_counter()
        mirrors = [nm for nm, _k, _f in _top_features(doc)
                   if ("镜向" in str(nm) or "Mirror" in str(nm))]
        timing["topMs"] = int((time.perf_counter() - t2b) * 1000)
    result = {
        "mode": "feature",
        "plane": plane_name,
        "features": picked,
        "geomPattern": geom,
        "geomPatternAuto": geom_auto,
        "targetPrecheck": mirror_targets,
        "merge": merge,
        "mirrorFeatures": mirrors,
        "newMirrors": new_mirrors,
        "volumeBeforeMm3": round(v0, 3) if v0 else None,
        "volumeAfterMm3": round(v1, 3) if v1 is not None else None,
        "volumeDeltaMm3": round(delta, 3) if delta is not None else None,
        "ok": not failed,
    }
    try:
        result["feature"] = str(sw_com._value(feat, "Name") or "") or (new_mirrors[-1] if new_mirrors else "")
    except Exception:  # noqa: BLE001
        result["feature"] = new_mirrors[-1] if new_mirrors else ""
    if failed:
        # 失败不留空壳：立刻把这次建出的「镜向N」删掉。
        # 特征对象直接来自 GetLastFeatureAdded（new_feat），不再扫树找它。
        rolled = []
        t_rb = time.perf_counter()
        for name in new_mirrors:
            try:
                if _delete_feature_fast(doc, name, feat=last1[2]):
                    rolled.append(name)
            except Exception as exc:  # noqa: BLE001
                log("镜像空壳清理失败：%s" % exc)
        timing["rollbackMs"] = int((time.perf_counter() - t_rb) * 1000)
        timing["totalMs"] = int((time.perf_counter() - t_all) * 1000)
        log("MIRROR_EMPTY_TIMING %s created=%s rolled=%s" % (timing, new_mirrors, rolled))
        if new_mirrors:
            hint = ("树里新建了 %s 但体积没变（ΔV=%s）：这次镜像是空壳，已回滚 %s。"
                    "常见原因：镜像面选错（过质心的另一张面，或特征与该面平行/就在面上）。"
                    % (new_mirrors, result["volumeDeltaMm3"], rolled or "无（删除没生效）"))
        else:
            hint = ("树里没建出新的镜向特征、体积也没变（ΔV=%s）：SW 没接受这次镜像。"
                    "常见原因：镜像面选错、特征与镜像面平行/重合，或这个镜像已经存在（重复镜像）。"
                    % result["volumeDeltaMm3"])
        hint += ("滚花螺母这种 60 份交叉沟的教程口径是 about:\"right\" + geom_pattern:true + merge:true"
                 "（判空+回滚 %d ms）" % timing["totalMs"])
        log("特征镜像没出几何：%s → %s" % (picked, hint))
        raise sw_com.SwError("MIRROR_EMPTY：" + hint)
    timing["totalMs"] = int((time.perf_counter() - t_all) * 1000)
    result["timing"] = timing
    return result
