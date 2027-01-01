# -*- coding: utf-8 -*-
"""feat_edit 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def _lookup_feature(doc, name, *, sw_com, find_feature):
    """解析目标特征；优先用最后添加特征快路径，失败再回退全树查找。"""
    # 常用场景是刚建完就改，最后特征快路径避免整树遍历。
    feat = None
    try:
        last = sw_com._value(doc.Extension, "GetLastFeatureAdded")
        if last is not None and str(sw_com._value(last, "Name")) == name:
            feat = last
    except Exception:  # noqa: BLE001
        feat = None
    if feat is None:
        feat = find_feature(doc, name)
    if feat is None:
        raise sw_com.SwError("NOT_FOUND：找不到特征 %s" % name)
    return feat


def _resolve_strategy(name, kind, *, sw_com, match_strategy, unsupported_reason,
                      unsupported_is_rebuild, supported_summary):
    """按特征类型解析编辑策略；不支持时给出对应 EDIT_NOT_SUPPORTED 诊断。"""
    low_kind = kind.lower()
    strategy = match_strategy(low_kind)
    if strategy is not None:
        return strategy
    label, reason = unsupported_reason(low_kind)
    if label and unsupported_is_rebuild(low_kind):
        raise sw_com.SwError(
            "EDIT_NOT_SUPPORTED：特征 %s（%s，%s）非标量定义特征，请删除重建：%s。"
            "已接入：%s。"
            % (name, kind or "?", label, reason, supported_summary())
        )
    if label:
        raise sw_com.SwError(
            "EDIT_NOT_SUPPORTED：特征 %s（%s，%s）暂未接入统一编辑：%s。"
            "已接入：%s。需要直接改原始尺寸可用 sw_param_list 查名后走 sw_param_set。"
            % (name, kind or "?", label, reason, supported_summary())
        )
    raise sw_com.SwError(
        "EDIT_NOT_SUPPORTED：特征 %s 的类型 %s 未登记编辑策略。已接入：%s。"
        % (name, kind or "?", supported_summary())
    )


def _reject_unknown_field(name, strategy, raw_key, *, sw_com):
    """对已知不支持重建的字段给出专门提示，其余走通用不支持错误。"""
    if strategy["key"] == "draft" and raw_key in (
            "neutral", "flip", "faces", "prop_type"):
        raise sw_com.SwError(
            "BAD_REQUEST：拔模特征 %s 当前只支持改角度 angle/angle_deg；"
            "中性面/方向/拔模面需重建特征（本机 InsertMultiFaceDraft 没有可改写的定义对象）"
            % name
        )
    if strategy["key"] in ("linear_pattern", "circular_pattern") and raw_key in (
            "axis", "direction", "direction_name", "flip", "flip2",
            "equal_spacing", "geometry_pattern", "features"):
        raise sw_com.SwError(
            "BAD_REQUEST：阵列特征 %s 当前只支持改份数 count/instances 与%s；"
            "方向/轴/翻转/等分/几何图案/母特征需重建特征（本机阵列特征没有可改写的定义对象）"
            % (name, "间距 spacing_mm" if strategy["key"] == "linear_pattern"
               else "角度 total_angle_deg/angle_deg")
        )
    if strategy["key"] == "dome" and raw_key in (
            "reverse", "elliptic", "face_point_mm", "face_normal", "face"):
        raise sw_com.SwError(
            "BAD_REQUEST：圆顶特征 %s 当前只支持改高度 height/height_mm；"
            "反向/椭圆/目标面需重建特征（本机 InsertDome 没有可改写的定义对象）"
            % name
        )
    allowed = ", ".join("/".join(s["aliases"]) for s in strategy["fields"])
    raise sw_com.SwError(
        "BAD_REQUEST：特征 %s（%s）不支持参数 %s；可改字段：%s"
        % (name, strategy["label"], raw_key, allowed)
    )


def _choose_text_field(spec, raw_key, raw_val, chosen, *, sw_com):
    """校验文本字段并归并到 canonical 字段。"""
    if raw_val is None or isinstance(raw_val, (bool, list, dict)):
        raise sw_com.SwError("BAD_REQUEST：%s 必须是非空字符串" % raw_key)
    val = str(raw_val).strip()
    if not val:
        raise sw_com.SwError("BAD_REQUEST：%s 必须是非空字符串" % raw_key)
    if len(val) > 64:
        raise sw_com.SwError("BAD_REQUEST：%s 过长（最多 64 字符）" % raw_key)
    prev = chosen.get(spec["name"])
    if prev is not None and str(prev[1]).strip().upper() != val.upper():
        raise sw_com.SwError(
            "BAD_REQUEST：%s 和 %s 给了不同值（%s / %s）"
            % (prev[2], raw_key, prev[1], val))
    if prev is None:
        chosen[spec["name"]] = (spec, val, raw_key)


def _choose_number_field(spec, raw_key, raw_val, chosen, *, sw_com, math, edit_tol):
    """校验数字字段（有限、正数/整数/上下限）并归并到 canonical 字段。"""
    if raw_val is None or isinstance(raw_val, bool):
        raise sw_com.SwError("BAD_REQUEST：%s 必须是数字" % raw_key)
    try:
        val = float(raw_val)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s 必须是数字" % raw_key) from exc
    if not math.isfinite(val):
        raise sw_com.SwError("BAD_REQUEST：%s 必须是有限数字" % raw_key)
    if spec.get("positive") and val <= 0:
        raise sw_com.SwError("BAD_REQUEST：%s 必须大于 0" % raw_key)
    if spec.get("integer") and abs(val - round(val)) > 1e-9:
        raise sw_com.SwError("BAD_REQUEST：%s 必须是整数（当前 %g）" % (raw_key, val))
    if spec.get("integer"):
        val = float(round(val))
    if spec.get("min") is not None and val < float(spec["min"]):
        raise sw_com.SwError(
            "BAD_REQUEST：%s 不能小于 %g（当前 %g）" % (raw_key, float(spec["min"]), val)
        )
    if spec.get("max") is not None:
        limit = float(spec["max"])
        if spec.get("max_exclusive"):
            if val >= limit:
                raise sw_com.SwError(
                    "BAD_REQUEST：%s 必须小于 %g（当前 %g）" % (raw_key, limit, val)
                )
        elif val > limit:
            raise sw_com.SwError(
                "BAD_REQUEST：%s 不能大于 %g（当前 %g）" % (raw_key, limit, val)
            )
    prev = chosen.get(spec["name"])
    if prev is not None and abs(prev[1] - val) > edit_tol(val):
        raise sw_com.SwError(
            "BAD_REQUEST：%s 和 %s 给了不同值（%g / %g）"
            % (prev[2], raw_key, prev[1], val)
        )
    if prev is None:
        chosen[spec["name"]] = (spec, val, raw_key)


def _choose_fields(args, name, strategy, *, sw_com, math, edit_tol):
    """归并字段别名、校验参数类型与重复赋值，返回 canonical -> (spec, value, alias)。"""
    # 把入参里的字段别名归并到策略字段；未知参数直接拒绝，避免静默忽略。
    ignored = {"feature", "doc", "docProp", "scope", "dry_run", "dryRun", "launch"}
    field_by_alias = {}
    for spec in strategy["fields"]:
        for alias in spec["aliases"]:
            field_by_alias[alias] = spec

    chosen = {}
    for raw_key, raw_val in list(args.items()):
        if raw_key in ignored:
            continue
        spec = field_by_alias.get(raw_key)
        if spec is None:
            _reject_unknown_field(name, strategy, raw_key, sw_com=sw_com)
        if spec.get("unit") == "text":
            _choose_text_field(spec, raw_key, raw_val, chosen, sw_com=sw_com)
        else:
            _choose_number_field(
                spec, raw_key, raw_val, chosen, sw_com=sw_com, math=math,
                edit_tol=edit_tol)
    if not chosen:
        allowed = ", ".join("/".join(s["aliases"]) for s in strategy["fields"])
        raise sw_com.SwError(
            "BAD_REQUEST：没有可改的参数（特征 %s，可改：%s）" % (name, allowed)
        )
    return chosen


def _dispatch_custom(args, doc, feat, name, kind, strategy, chosen, *,
                     feature_edit_helix, feature_edit_sweep, feature_edit_hole_wizard,
                     feature_edit_single_def, base_flange, surface_revolve,
                     surface_signature):
    """按策略 custom 字段分发到专用编辑实现；非自定义返回 None。"""
    custom = strategy.get("custom")
    if custom == "helix_data":
        return feature_edit_helix(args, doc, feat, name, kind, strategy, chosen)
    if custom == "sweep_data":
        return feature_edit_sweep(args, doc, feat, name, kind, strategy, chosen)
    if custom == "base_flange_data":
        return feature_edit_single_def(
            args, doc, feat, name, kind, strategy, chosen,
            feature_label="钣金基体法兰",
            read_state=base_flange["read"], apply_state=base_flange["apply"],
            plan_state=base_flange["plan"], user_value=base_flange["user_value"],
            public_state=base_flange["public"], summary_state=base_flange["summary"],
            geometry_fn=None,
        )
    if custom == "surface_revolve_data":
        return feature_edit_single_def(
            args, doc, feat, name, kind, strategy, chosen,
            feature_label="旋转曲面",
            read_state=surface_revolve["read"], apply_state=surface_revolve["apply"],
            plan_state=surface_revolve["plan"], user_value=surface_revolve["user_value"],
            public_state=surface_revolve["public"], summary_state=surface_revolve["summary"],
            geometry_fn=surface_signature,
        )
    if custom == "hole_wizard_data":
        return feature_edit_hole_wizard(args, doc, feat, name, kind, strategy, chosen)
    return None


def _build_plan(doc, feat, name, chosen, edit_configs, active_name, *,
                sw_com, SW_DIM_ANGULAR, edit_dim, edit_dim_type, edit_read_si,
                edit_from_system, edit_to_system):
    """解析每个待改字段的尺寸对象、单位校验、各配置旧值并生成写入计划。"""
    plan = []
    for canon, (spec, target_user, source_key) in chosen.items():
        dim = edit_dim(doc, feat, name, spec["dim"])
        if dim is None:
            raise sw_com.SwError(
                "EDIT_FAILED：特征 %s 找不到尺寸 %s" % (name, spec["dim"])
            )
        dtype = edit_dim_type(dim)
        if spec["unit"] == "mm" and dtype == SW_DIM_ANGULAR:
            raise sw_com.SwError(
                "EDIT_FAILED：特征 %s 的 %s 是角度尺寸，不能按毫米改 %s"
                % (name, spec["dim"], canon)
            )
        # 2026-12-21 实机（SW2024 SP0.1）：Revolution 的 D1@旋转1 用 IDimension.GetType()
        # 返回 1（swOrdinateDimension），不是 swAngularDimension=3；本机角度尺寸实测返回 1，
        # 放行 1，仅拦截明确读到线性/其它类型的情况。单位由旋转策略固定为 deg。
        if spec["unit"] == "deg" and dtype not in (None, SW_DIM_ANGULAR, 1):
            raise sw_com.SwError(
                "EDIT_FAILED：特征 %s 的 %s 不是角度尺寸（GetType=%r），不能按度改 %s"
                % (name, spec["dim"], dtype, canon)
            )
        # 本机 SW2024 实测：LPattern/CirPattern 的份数尺寸 D1 GetType()=2。
        if spec["unit"] == "count" and dtype not in (None, 2):
            raise sw_com.SwError(
                "EDIT_FAILED：特征 %s 的 %s 不是份数尺寸（GetType=%r），不能按整数改 %s"
                % (name, spec["dim"], dtype, canon)
            )
        before_by_cfg = {}
        before_by_cfg_user = {}
        for cfg in edit_configs:
            try:
                bsi = edit_read_si(dim, cfg, active_name)
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError(
                    "EDIT_FAILED：读特征 %s 的 %s 失败（配置 %s：%s）"
                    % (name, spec["dim"], cfg or "active", exc)
                ) from exc
            before_by_cfg[cfg] = bsi
            before_by_cfg_user[cfg] = edit_from_system(bsi, spec["unit"])
        primary_cfg = active_name if active_name in before_by_cfg else edit_configs[0]
        before_si = before_by_cfg[primary_cfg]
        before_user = before_by_cfg_user[primary_cfg]
        target_si = edit_to_system(target_user, spec["unit"])
        plan.append({
            "doc": doc, "field": canon, "aliasUsed": source_key,
            "label": spec["label"], "dimName": spec["dim"], "dim": dim,
            "unit": spec["unit"], "before_si": before_si, "before_user": before_user,
            "target_si": target_si, "target_user": target_user,
            "configs": edit_configs,
            "before_by_cfg": before_by_cfg,
            "before_by_cfg_user": before_by_cfg_user,
        })
    return plan


def _result_item(item, after_user=None, ok=True, error=None, per_config=None):
    """构造单字段回执项。"""
    out = {
        "label": item["field"],
        "field": item["field"],
        "dim": item["dimName"],
        "beforeMm": item["before_user"],
        "targetMm": item["target_user"],
        "unit": item["unit"],
        "ok": ok,
    }
    if after_user is not None:
        out["afterMm"] = after_user
    if per_config is not None:
        out["perConfig"] = per_config
    if error:
        out["error"] = error
    return out


def _dry_run_result(name, kind, strategy, scope_label, target_configs, plan, *, edit_fmt):
    """生成 dry_run 预演回执。"""
    plan_results = []
    for it in plan:
        per = [{
            "config": cfg or "",
            "beforeMm": it["before_by_cfg_user"][cfg],
            "targetMm": it["target_user"],
        } for cfg in it["configs"]]
        plan_results.append(_result_item(it, per_config=per))
    return {
        "ok": True,
        "op": "edit",
        "dryRun": True,
        "feature": name,
        "featureType": kind or "?",
        "strategy": strategy["key"],
        "scope": scope_label,
        "configsEdited": [c for c in target_configs if c],
        "changed": [],
        "results": plan_results,
        "message": "预演：%s 可改 %s（未写入；配置：%s）" % (
            name,
            ", ".join("%s: %s -> %s" % (
                it["field"], edit_fmt(it["before_user"], it["unit"]),
                edit_fmt(it["target_user"], it["unit"])) for it in plan),
            ", ".join(c for c in target_configs if c) or "active",
        ),
    }


def _write_plan(plan, scope_label, target_configs, which, config_names, *, sw_com):
    """写入计划中的尺寸值；先记录再写，异常时返回已写列表供回滚。"""
    written = []
    write_error = None
    try:
        for item in plan:
            written.append(item)  # 先记再写，写一半抛异常也要尝试恢复
            if scope_label == "all" and target_configs:
                # 2026-12-21 Q9 实测：SetSystemValue3(值, SET_ALL_CONFIGS=2, None)
                # 在本机 SW2024 SP0.1 写入后 GetSystemValue2(非活动配置) 读回 0；
                # 逐配置按 SET_SPECIFIC_CONFIG 写，回读稳定。
                for cfg in item["configs"]:
                    if cfg:
                        sw_com.write_dim_config_si(item["dim"], item["target_si"], cfg)
                    else:
                        sw_com.write_dim_config_si(
                            item["dim"], item["target_si"], "", which=which,
                            config_names=config_names)
            else:
                sw_com.write_dim_config_si(
                    item["dim"], item["target_si"], "", which=which,
                    config_names=config_names)
    except Exception as exc:  # noqa: BLE001
        write_error = exc
    return written, write_error


def _rebuild_doc(doc, write_error, *, sw_com):
    """写入成功后触发 EditRebuild3；返回 (rebuild_error, rebuild_returned)。"""
    rebuild_error = None
    rebuild_returned = None
    if write_error is None:
        try:
            rebuild_returned = sw_com._value(doc, "EditRebuild3")
        except Exception as exc:  # noqa: BLE001
            rebuild_error = exc
    return rebuild_error, rebuild_returned


def _readback_item(item, active_name, *, edit_read_si, edit_from_system, edit_tol, edit_fmt):
    """写后逐配置回读并比对目标值，返回 (结果项, 失败描述列表)。"""
    per_cfg = []
    read_error = None
    item_ok = True
    failures = []
    for cfg in item["configs"]:
        try:
            after_si = edit_read_si(item["dim"], cfg, active_name)
            after_user_cfg = edit_from_system(after_si, item["unit"])
        except Exception as exc:  # noqa: BLE001
            read_error = "读回配置 %s 失败（%s）" % (cfg or "active", exc)
            per_cfg.append({"config": cfg or "", "ok": False,
                            "error": str(exc)})
            item_ok = False
            failures.append("%s：%s" % (item["dimName"], read_error))
            continue
        cfg_ok = abs(after_user_cfg - item["target_user"]) <= edit_tol(
            item["target_user"])
        per_cfg.append({
            "config": cfg or "",
            "afterMm": after_user_cfg,
            "ok": cfg_ok,
        })
        if not cfg_ok:
            item_ok = False
            failures.append(
                "%s[%s] 写入 %s，回读 %s"
                % (item["field"], cfg or "active",
                   edit_fmt(item["target_user"], item["unit"]),
                   edit_fmt(after_user_cfg, item["unit"]))
            )
    primary_cfg = (
        active_name if active_name in item["configs"] else item["configs"][0])
    primary_after = None
    for one in per_cfg:
        if one.get("config") == (primary_cfg or "") and one.get("afterMm") is not None:
            primary_after = one["afterMm"]
            break
    err = None
    if read_error:
        err = read_error
    elif not item_ok:
        err = "写后回读对不上目标"
    return (_result_item(item, after_user=primary_after, ok=item_ok, error=err,
                         per_config=per_cfg), failures)


def _readback_plan(doc, feat, plan, active_name, write_error, rebuild_error,
                   errs_before, feat_err_before, *, edit_read_si, edit_from_system,
                   edit_tol, edit_fmt, edit_whats_wrong, edit_feature_error):
    """写后回读各字段并核对重建错误；失败返回按写/重建错误短路。"""
    results = []
    check_failures = []
    errs_after = None
    if write_error is None and rebuild_error is None:
        errs_after = edit_whats_wrong(doc)
        feat_err_after = edit_feature_error(feat)
        for item in plan:
            one_result, failures = _readback_item(
                item, active_name, edit_read_si=edit_read_si,
                edit_from_system=edit_from_system, edit_tol=edit_tol, edit_fmt=edit_fmt)
            results.append(one_result)
            check_failures.extend(failures)
        if errs_after is not None and errs_before is not None and errs_after > errs_before:
            check_failures.append("重建报错数增加（%s -> %s）" % (errs_before, errs_after))
        if (feat_err_before is not None and feat_err_after is not None
                and feat_err_after != 0 and feat_err_after != feat_err_before):
            check_failures.append("特征错误码变成 %s" % feat_err_after)
    else:
        for item in plan:
            results.append(_result_item(item, ok=False, error="写入或重建失败"))
    return results, check_failures, errs_after


def _capture_before_metrics(doc, feat, touches_active, *, edit_volume, edit_center,
                            part_box_mm, edit_whats_wrong, edit_feature_error):
    """记录写入前的体积/质心/包围盒与错误计数。"""
    # 写的是非活动配置时，活动配置的体积/bbox 不会变；不能据此判“几何没变”。
    return {
        "vol": edit_volume(doc) if touches_active else None,
        "center": edit_center(doc) if touches_active else None,
        "box": part_box_mm(doc) if touches_active else None,
        "errs": edit_whats_wrong(doc),
        "feat_err": edit_feature_error(feat),
    }


def _capture_after_metrics(doc, touches_active, write_error, rebuild_error, vol_before,
                           *, edit_volume, edit_center, part_box_mm):
    """记录写入后的体积/质心/包围盒，并在体积掉到 0 时追加失败描述。"""
    ok = touches_active and write_error is None and rebuild_error is None
    vol_after = edit_volume(doc) if ok else None
    center_after = edit_center(doc) if ok else None
    failures = []
    if (vol_before is not None and vol_before > 1e-6
            and vol_after is not None and vol_after <= 1e-6):
        failures.append("体积掉到 0（%s -> %s）" % (vol_before, vol_after))
    box_after = part_box_mm(doc) if ok else None
    return vol_after, center_after, box_after, failures


def _raise_edit_failure(doc, written, which, config_names, active_name, write_error,
                        rebuild_error, check_failures, name, *, sw_com, edit_rollback):
    """回滚已写字段并按写/重建/校验失败汇总抛出 EDIT_FAILED。"""
    if not (write_error is not None or rebuild_error is not None or check_failures):
        return
    rolled_back = edit_rollback(
        doc, written, which, config_names, active_name=active_name)
    details = []
    if write_error is not None:
        details.append("写入异常：%s" % write_error)
    if rebuild_error is not None:
        details.append("重建异常：%s" % rebuild_error)
    details.extend(check_failures)
    raise sw_com.SwError(
        "EDIT_FAILED：特征 %s 编辑失败：%s；已恢复旧值=%s"
        % (name, "；".join(details) or "未知原因", "是" if rolled_back else "否（请检查模型）")
    )


def _edit_response(name, kind, strategy, scope_label, target_configs, active_name,
                   results, errs_after, rebuild_returned, before, vol_after,
                   center_after, box_after, touches_active, edit_fmt):
    """组装成功回执，含体积/包围盒/质心变化与零变化告警。"""
    changed = []
    for r in results:
        changed.append("%s=%s" % (r["field"], edit_fmt(r["afterMm"], r["unit"])))
    vol_before = before["vol"]
    center_before = before["center"]
    box_before = before["box"]
    delta = None
    volume_changed = None
    if touches_active and vol_before is not None and vol_after is not None:
        delta = round(vol_after - vol_before, 3)
        volume_changed = abs(vol_after - vol_before) > 1e-6
    box_changed = None
    if touches_active and box_before and box_after:
        ba, bb = box_before.get("size_mm") or [], box_after.get("size_mm") or []
        if len(ba) == 3 and len(bb) == 3:
            box_changed = any(abs(float(ba[i]) - float(bb[i])) > 1e-6 for i in range(3))
    center_changed = None
    if touches_active and center_before and center_after:
        center_changed = any(
            abs(center_before[i] - center_after[i]) > 1e-4 for i in range(3))
    geometry_changed = None
    if touches_active and (
            volume_changed is not None or box_changed is not None
            or center_changed is not None):
        geometry_changed = (
            bool(volume_changed) or bool(box_changed) or bool(center_changed))
    warning = None
    if geometry_changed is False:
        warning = ("尺寸已改并回读一致，但体积、包围盒和质心均未变化；"
                   "可能该尺寸不是当前端条件/方向的控制尺寸（例如双向切除 D1 朝外），"
                   "或特征当前不影响实体")
    msg = "特征 %s 已改：%s" % (name, ", ".join(changed))
    if not touches_active:
        msg += "（仅写入配置 %s；活动配置 %s 未变，未做体积对比）" % (
            ", ".join(c for c in target_configs if c) or "?",
            active_name or "?")
    if warning:
        msg += "；⚠ " + warning

    return {
        "ok": True,
        "op": "edit",
        "dryRun": False,
        "feature": name,
        "featureType": kind or "?",
        "strategy": strategy["key"],
        "scope": scope_label,
        "configsEdited": [c for c in target_configs if c],
        "activeConfig": active_name or None,
        "changed": changed,
        "results": results,
        "rebuildErrors": errs_after,
        "rebuildReturned": rebuild_returned,
        "volumeBeforeMm3": round(vol_before, 3) if vol_before is not None else None,
        "volumeAfterMm3": round(vol_after, 3) if vol_after is not None else None,
        "volumeDeltaMm3": delta,
        "geometryChanged": geometry_changed,
        "warning": warning,
        "centerBeforeMm": center_before,
        "centerAfterMm": center_after,
        "boxBeforeMm": (box_before or {}).get("size_mm"),
        "boxAfterMm": (box_after or {}).get("size_mm"),
        "message": msg,
    }


def run(args, *,
        SW_DIM_ANGULAR, _base_flange_apply_def, _base_flange_plan, _base_flange_public,
        _base_flange_read_def, _base_flange_summary, _base_flange_user_value, _edit_center,
        _edit_dim, _edit_dim_type, _edit_feature_error, _edit_feature_type, _edit_fmt,
        _edit_from_system, _edit_match_strategy, _edit_read_si, _edit_resolve_scope,
        _edit_rollback, _edit_supported_summary, _edit_surface_signature, _edit_to_system,
        _edit_tol, _edit_unsupported_is_rebuild, _edit_unsupported_reason, _edit_volume,
        _edit_whats_wrong, _feat_edit_helix, _feat_edit_hole_wizard, _feat_edit_single_def,
        _feat_edit_sweep, _find_feature, _need, _part_box_mm, _surface_revolve_apply_def,
        _surface_revolve_plan, _surface_revolve_public, _surface_revolve_read_def,
        _surface_revolve_summary, _surface_revolve_user_value, _sw, _target_doc, math,
        sw_com,):
    """feat_edit 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    name = str(_need(args, "feature") or "").strip()
    if not name:
        raise sw_com.SwError("BAD_REQUEST：feature 不能为空")

    title = sw_com.doc_title(doc)
    sw_com._activate_doc(doc, title)
    feat = _lookup_feature(doc, name, sw_com=sw_com, find_feature=_find_feature)
    kind = _edit_feature_type(feat)
    strategy = _resolve_strategy(
        name, kind, sw_com=sw_com, match_strategy=_edit_match_strategy,
        unsupported_reason=_edit_unsupported_reason,
        unsupported_is_rebuild=_edit_unsupported_is_rebuild,
        supported_summary=_edit_supported_summary)
    chosen = _choose_fields(
        args, name, strategy, sw_com=sw_com, math=math, edit_tol=_edit_tol)

    custom_result = _dispatch_custom(
        args, doc, feat, name, kind, strategy, chosen,
        feature_edit_helix=_feat_edit_helix, feature_edit_sweep=_feat_edit_sweep,
        feature_edit_hole_wizard=_feat_edit_hole_wizard,
        feature_edit_single_def=_feat_edit_single_def,
        base_flange={
            "read": _base_flange_read_def, "apply": _base_flange_apply_def,
            "plan": _base_flange_plan, "user_value": _base_flange_user_value,
            "public": _base_flange_public, "summary": _base_flange_summary,
        },
        surface_revolve={
            "read": _surface_revolve_read_def, "apply": _surface_revolve_apply_def,
            "plan": _surface_revolve_plan, "user_value": _surface_revolve_user_value,
            "public": _surface_revolve_public, "summary": _surface_revolve_summary,
        },
        surface_signature=_edit_surface_signature)
    if custom_result is not None:
        return custom_result

    which, config_names, scope_label, target_configs, active_name = _edit_resolve_scope(
        doc, args.get("scope"))
    edit_configs = list(target_configs) or [None]
    dry_run = bool(args.get("dry_run", args.get("dryRun", False)))
    plan = _build_plan(
        doc, feat, name, chosen, edit_configs, active_name,
        sw_com=sw_com, SW_DIM_ANGULAR=SW_DIM_ANGULAR, edit_dim=_edit_dim,
        edit_dim_type=_edit_dim_type, edit_read_si=_edit_read_si,
        edit_from_system=_edit_from_system, edit_to_system=_edit_to_system)

    if dry_run:
        return _dry_run_result(
            name, kind, strategy, scope_label, target_configs, plan, edit_fmt=_edit_fmt)

    # 写的是非活动配置时，活动配置的体积/bbox 不会变；不能据此判“几何没变”。
    touches_active = (
        scope_label == "current"
        or not target_configs
        or not active_name
        or active_name in target_configs
    )
    before = _capture_before_metrics(
        doc, feat, touches_active, edit_volume=_edit_volume, edit_center=_edit_center,
        part_box_mm=_part_box_mm, edit_whats_wrong=_edit_whats_wrong,
        edit_feature_error=_edit_feature_error)
    written, write_error = _write_plan(
        plan, scope_label, target_configs, which, config_names, sw_com=sw_com)
    rebuild_error, rebuild_returned = _rebuild_doc(
        doc, write_error, sw_com=sw_com)
    results, check_failures, errs_after = _readback_plan(
        doc, feat, plan, active_name, write_error, rebuild_error,
        before["errs"], before["feat_err"], edit_read_si=_edit_read_si,
        edit_from_system=_edit_from_system, edit_tol=_edit_tol, edit_fmt=_edit_fmt,
        edit_whats_wrong=_edit_whats_wrong, edit_feature_error=_edit_feature_error)
    vol_after, center_after, box_after, metric_failures = _capture_after_metrics(
        doc, touches_active, write_error, rebuild_error, before["vol"],
        edit_volume=_edit_volume, edit_center=_edit_center, part_box_mm=_part_box_mm)
    check_failures.extend(metric_failures)
    _raise_edit_failure(
        doc, written, which, config_names, active_name, write_error, rebuild_error,
        check_failures, name, sw_com=sw_com, edit_rollback=_edit_rollback)
    return _edit_response(
        name, kind, strategy, scope_label, target_configs, active_name, results,
        errs_after, rebuild_returned, before, vol_after, center_after, box_after,
        touches_active, edit_fmt=_edit_fmt)
