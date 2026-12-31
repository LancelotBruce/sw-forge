# -*- coding: utf-8 -*-
"""feat_move_body 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        MM, _axis_angle_to_sw_rotation, _bodies_bbox_center_mm, _clear_selection,
        _feature_count, _geom_snapshot, _last_feature_info, _move_body_pose_readback,
        _parse_move_body_request, _sw, _target_doc, math, sw_com,):
    """feat_move_body 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    bodies = sw_com._value(doc, "GetBodies2", 0, True) or []
    bodies = list(bodies)
    if not bodies:
        raise sw_com.SwError("NO_BODY：活动文档没有实体体（GetBodies2 为空）")

    spec = _parse_move_body_request(args, len(bodies))
    selected_bodies = [bodies[i] for i in spec["body_indices"]]
    pivot = None
    if spec["mode"] == "rotate":
        pivot = spec["rotation"]["pivot_mm"]
        if pivot is None:
            pivot = _bodies_bbox_center_mm(selected_bodies)
            if pivot is None:
                raise sw_com.SwError("NO_BODY_BOX：读不到所选实体包围盒，请显式给 pivot_mm")
        spec["rotation"]["pivot_mm"] = pivot

    before_snap = _geom_snapshot(doc)
    feature_before = _feature_count(doc)
    body_before = len(bodies)

    _clear_selection(doc)
    for n, body in enumerate(selected_bodies):
        try:
            ok = bool(body.Select(n > 0, 1))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            _clear_selection(doc)
            raise sw_com.SwError(
                "SELECT_FAILED：选不中第 %d 个实体（body.Select 返回 False）"
                % (spec["body_indices"][n] + 1))
    try:
        selected_count = int(sw_com._value(doc.SelectionManager, "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        selected_count = len(selected_bodies)
    if selected_count != len(selected_bodies):
        _clear_selection(doc)
        raise sw_com.SwError(
            "SELECT_FAILED：要求选 %d 个实体，选择集实际 %d 个"
            % (len(selected_bodies), selected_count))

    is_copy = spec["action"] == "copy"
    num_copies = spec["copies"] if is_copy else 1
    try:
        if spec["mode"] == "translate":
            dx, dy, dz = [v * MM for v in spec["translate_mm"]]
            feat = sw_com._value(
                doc.FeatureManager, "InsertMoveCopyBody2",
                dx, dy, dz, 0.0,
                0.0, 0.0, 0.0,
                0.0, 0.0, 0.0,
                is_copy, num_copies,
            )
        else:
            axis = spec["rotation"]["axis"]
            a, b, c = _axis_angle_to_sw_rotation(axis, math.radians(spec["rotation"]["angle_deg"]))
            px, py, pz = [v * MM for v in pivot]
            feat = sw_com._value(
                doc.FeatureManager, "InsertMoveCopyBody2",
                0.0, 0.0, 0.0, 0.0,
                px, py, pz,
                a, b, c,
                is_copy, num_copies,
            )
    except Exception as exc:  # noqa: BLE001
        _clear_selection(doc)
        raise sw_com.SwError("MOVE_BODY_FAILED：InsertMoveCopyBody2 调用失败（%s）" % exc) from exc
    _clear_selection(doc)
    try:
        doc.ForceRebuild3(False)
    except Exception:  # noqa: BLE001
        pass

    feature_after = _feature_count(doc)
    name, ftype = _last_feature_info(doc)
    if feat is not None:
        try:
            name = str(sw_com._value(feat, "Name")) or name
        except Exception:  # noqa: BLE001
            pass
    after_bodies = list(sw_com._value(doc, "GetBodies2", 0, True) or [])
    body_after = len(after_bodies)
    expected_bodies = body_before + (len(selected_bodies) * num_copies if is_copy else 0)
    grew = (feature_before is not None and feature_after is not None
            and feature_after > feature_before)
    if feat is None or (not grew and ftype != "MoveCopyBody"):
        raise sw_com.SwError(
            "MOVE_BODY_FAILED：InsertMoveCopyBody2 没建出特征（返回 %s，特征树 %s → %s，"
            "最后特征 %s/%s，实体数 %d → %d）"
            % ("None" if feat is None else "对象", feature_before, feature_after,
               name or "空", ftype or "?", body_before, body_after))
    if body_after != expected_bodies:
        raise sw_com.SwError(
            "MOVE_BODY_FAILED：实体数不符（操作前 %d，期望 %d，实际 %d；"
            "action=%s copies=%d 选中 %d 个；特征 %s/%s）"
            % (body_before, expected_bodies, body_after, spec["action"], num_copies,
               len(selected_bodies), name or "?", ftype or "?"))

    after_snap = _geom_snapshot(doc)
    before_vol = before_snap.get("volume_mm3")
    after_vol = after_snap.get("volume_mm3")
    warning = None
    if not is_copy and spec["mode"] == "translate" and before_vol and after_vol is not None:
        if after_vol <= 0 or abs(after_vol - before_vol) / max(abs(before_vol), 1e-9) > 0.005:
            warning = "平移后体积变化超过 0.5%，请核对是否只选中了预期实体"
    if not is_copy and spec["mode"] == "rotate" and before_vol and after_vol is not None:
        if after_vol <= 0 or abs(after_vol - before_vol) / max(abs(before_vol), 1e-9) > 0.005:
            warning = "旋转后体积变化超过 0.5%，请核对旋转结果"
    if is_copy and before_vol and after_vol is not None and after_vol <= before_vol:
        warning = "复制后总体积没有增加，请核对实体数/质量属性"

    spatial_report = _move_body_pose_readback(
        before_snap, after_snap, spec, is_copy,
        len(selected_bodies), body_before)
    if spatial_report is not None and not spatial_report["verified"]:
        pose_warning = (
            "刚体位移回读偏差 %.3f mm（容差 %.2f mm），请核对移动/旋转是否生效"
            % (spatial_report["readback"]["maxErrorMm"],
               spatial_report["readback"]["toleranceMm"]))
        warning = (warning + "；" + pose_warning) if warning else pose_warning
    bbox_before = (before_snap.get("bbox") or {}).get("size_mm")
    bbox_after = (after_snap.get("bbox") or {}).get("size_mm")
    out = {
        "ok": True,
        "op": "move_body",
        "action": spec["action"],
        "mode": spec["mode"],
        "feature": name,
        "featureType": ftype,
        "bodyIndices": [i + 1 for i in spec["body_indices"]],
        "bodyCountBefore": body_before,
        "bodyCountAfter": body_after,
        "copies": num_copies if is_copy else 0,
        "featureCountBefore": feature_before,
        "featureCountAfter": feature_after,
        "volumeBeforeMm3": before_vol,
        "volumeMm3": after_vol,
        "centerBeforeMm": before_snap.get("center_mm"),
        "centerAfterMm": after_snap.get("center_mm"),
        "bboxBeforeMm": bbox_before,
        "bboxAfterMm": bbox_after,
        "spatial": spatial_report,
        "warning": warning,
    }
    if spec["mode"] == "translate":
        out["translationMm"] = [round(v, 6) for v in spec["translate_mm"]]
        msg = "复制实体（平移）完成：平移 [%s] mm" if is_copy else "实体移动完成：平移 [%s] mm"
        msg = msg % ", ".join("%.4g" % v for v in spec["translate_mm"])
    else:
        rot = spec["rotation"]
        out["rotation"] = {
            "axis": [round(v, 6) for v in rot["axis"]],
            "angleDeg": rot["angle_deg"],
            "pivotMm": [round(v, 4) for v in rot["pivot_mm"]],
        }
        msg = ("复制实体（旋转）完成：绕 [%s] 右手旋转 %.4g°（中心 %s mm）" if is_copy
               else "实体旋转完成：绕 [%s] 右手旋转 %.4g°（中心 %s mm）")
        msg = msg % (
            ", ".join("%.4g" % v for v in rot["axis"]),
            rot["angle_deg"],
            ", ".join("%.4g" % v for v in rot["pivot_mm"]))
    if is_copy:
        msg += "，生成 %d 份副本，实体数 %d → %d" % (num_copies, body_before, body_after)
    msg += "（特征 %s/%s）" % (name or "?", ftype or "?")
    out["message"] = msg
    if warning:
        out["message"] += "；⚠ " + warning
    return out
