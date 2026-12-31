# -*- coding: utf-8 -*-
"""feat_mirror 编排实现（从 ops_mirror.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        MARK_PLANE, _BODY_KINDS, _bodies, _body_area_mm2, _body_name,
        _check_plane_through_centroid, _resolve_about, _resolve_mirror_target,
        _select_mirror_body, _sw, _target_doc, log, sw_com,):
    """feat_mirror 主体；依赖由 ops_mirror.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    ref = _resolve_about(doc, args.get("about"))
    plane_name = ref.get("name") or ref.get("label")

    bt_arg = args.get("body_type", args.get("bodyType"))
    # 2026-12-25：支持 bodies 一次镜像多个体（源件「镜向1」就是一个特征同时镜像了
    # 放样曲面 + D 形盖面两个曲面体；之前只接受单 body，只能拆成两次调用）。
    bodies_arg = args.get("bodies")
    multi = None
    if isinstance(bodies_arg, (list, tuple)):
        multi = [str(b) for b in bodies_arg if str(b).strip()]
    elif isinstance(bodies_arg, str) and bodies_arg.strip():
        multi = [seg.strip() for seg in bodies_arg.split(",") if seg.strip()]
    if multi:
        first = _resolve_mirror_target(doc, multi[0], bt_arg)
        bt = first["body_type"]
        pool = first["pool"]
        targets = [first]
        for nm in multi[1:]:
            targets.append(_resolve_mirror_target(doc, nm, "surface" if bt == 1 else "solid"))
    else:
        targets = [_resolve_mirror_target(doc, args.get("body"), bt_arg)]
        bt = targets[0]["body_type"]
        pool = targets[0]["pool"]
    body_names = [t["name"] for t in targets]
    body_name = "、".join(body_names)
    kind_cn = _BODY_KINDS[bt]["cn"]

    scope = int(args.get("scope", 0))
    knit = bool(args.get("knit", False))
    before_bodies = len(pool)
    before_area = None
    if bt == 1:
        before_area = sum((_body_area_mm2(b) or 0.0) for b in pool)

    doc.ClearSelection2(True)
    if ref["kind"] == "plane":
        _check_plane_through_centroid(doc, ref, args)
        picked_ref = sw_com.select_by_id2(doc, plane_name, "PLANE", False, MARK_PLANE)
    else:
        picked_ref, _ref_view = sw_com.select_face_with_view_retry(
            doc, ref["point_mm"], append=False, mark=MARK_PLANE)
    if not picked_ref:
        raise sw_com.SwError("SELECT_FAILED：镜像面 %r 选不中" % plane_name)
    for target in targets:
        if not _select_mirror_body(doc, target):
            raise sw_com.SwError(
                "SELECT_FAILED：%s %r 选不中（实体名用基体特征名，曲面体用曲面特征名）"
                % (kind_cn, target["name"]))

    # BMerge 必须 False：单实体上合并必失败（文件头第 3 条）；曲面体同理，BKnit 默认不勾
    feat = doc.FeatureManager.InsertMirrorFeature2(True, False, False, knit, scope)
    sw_com.rebuild(doc)

    after = _bodies(doc, bt)
    added = len(after) - before_bodies
    if added <= 0:
        raise sw_com.SwError(
            "MIRROR_FAILED：镜像没产生新%s（期望 +%d，实际 +%d；BMerge 必须是 False；"
            "scope 用 0；镜像面与被镜像体重叠；bodies 多体时每个体都必须选中）"
            % (kind_cn, len(targets), added))

    result = {
        "bodyType": _BODY_KINDS[bt]["label"],
        "mirrored": added,
        "plane": plane_name,
        "source": body_name,
        "sources": body_names,
        "scope": scope,
        "bodiesBefore": before_bodies,
        "bodiesAfter": len(after),
        "bodies": [_body_name(b) for b in after],
    }
    if bt == 1:
        after_area = sum((_body_area_mm2(b) or 0.0) for b in after)
        result["knit"] = knit
        result["surfaceAreaBeforeMm2"] = round(before_area, 1)
        result["surfaceAreaAfterMm2"] = round(after_area, 1)
    try:
        result["feature"] = str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    if bt == 0:
        try:
            props = sw_com.mass_properties(doc)
            result["volumeMm3"] = round(props.get("volume_mm3") or 0, 1)
        except Exception as exc:  # noqa: BLE001
            log("镜像后质量属性读取失败：%s" % exc)
    return result
