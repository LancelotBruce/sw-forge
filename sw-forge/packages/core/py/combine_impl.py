# -*- coding: utf-8 -*-
"""combine 编排实现（从 ops_combine.py 拆出，保持入口与行为不变）。"""


def _ensure_part_doc(doc, sw_com):
    """校验目标文档存在且为零件文档。"""
    try:
        dtype = int(sw_com._doc_type(doc) or 0)
    except Exception:  # noqa: BLE001
        dtype = -1
    if dtype in (2, 3):
        raise sw_com.SwError(
            "WRONG_DOC_TYPE：combine 只作用于零件文档（当前类型 %s：2=装配 3=工程图）"
            % dtype)


def _resolve_main_body(infos, args, _resolve_body):
    """确定主实体：显式选择优先，否则按体积启发式取最大实体。"""
    main_sel = args.get("main")
    if main_sel is None:
        main_sel = args.get("main_body")
    if main_sel is None:
        # 默认主实体：优先真实体积，读不到用包围盒体积；并列取序号最小的
        def heuristic(x):
            v = x.get("volumeMm3")
            if v is None:
                v = x.get("bboxVolumeMm3") or 0.0
            return (float(v), -x["index"])
        return max(infos, key=heuristic)
    return _resolve_body(infos, main_sel)


def _resolve_tool_bodies(infos, args, main, _resolve_body, sw_com):
    """解析工具体选择列表；未指定时取除主实体外的全部实体。"""
    tools_raw = args.get("tools")
    if tools_raw is None:
        tools_raw = args.get("tool_bodies")
    if tools_raw is None:
        tools_raw = args.get("tool")
    if tools_raw is None:
        return [x for x in infos if x["index"] != main["index"]]

    if not isinstance(tools_raw, (list, tuple)):
        tools_raw = [tools_raw]
    if not tools_raw:
        raise sw_com.SwError("BAD_REQUEST：tools 不能为空（至少给 1 个工具体）")
    tools = []
    for sel in tools_raw:
        t = _resolve_body(infos, sel)
        if t["index"] == main["index"]:
            raise sw_com.SwError(
                "BAD_REQUEST：主实体不能同时出现在 tools 里（%s）" % t["name"])
        if all(t["index"] != old["index"] for old in tools):
            tools.append(t)
    if not tools:
        raise sw_com.SwError("NEED_TOOL_BODY：没有可用的工具体（文档里只有 1 个实体）")
    return tools


def _run_connectivity_precheck(sw, operation, main, tools, _evaluate_connectivity,
                               _make_pair_checker, _connectivity_error, log):
    """写前连通性/相交预检（零改动）；不可用时降级放行。"""
    try:
        connectivity = _evaluate_connectivity(
            [main] + tools, operation, main, tools, _make_pair_checker(sw))
    except Exception as exc:  # noqa: BLE001
        connectivity = {
            "code": "CONNECTIVITY_PRECHECK",
            "performed": False,
            "warning": "连通性预检异常，已降级放行：%s: %s" % (type(exc).__name__, exc),
        }
    if connectivity.get("performed") and connectivity.get("ok") is False:
        log("combine 连通性预检拦截：%s" % connectivity.get("reason"))
        raise _connectivity_error(operation, connectivity)
    return connectivity


def _clear_selection_quietly(doc, sw_com):
    try:
        sw_com._clear_selection(doc)
    except Exception:  # noqa: BLE001
        pass


def _try_combine_call(sw_com, doc, fm, body_op, label, m_arg, tool_arg,
                      state, before_feat_count, _feature_count):
    """执行一次 InsertCombineFeature 尝试并更新调用状态。"""
    try:
        res = sw_com._value(fm, "InsertCombineFeature", body_op, m_arg, tool_arg)
        state["attempts"].append(
            "%s->%s" % (label, type(res).__name__ if res is not None else "None"))
        if res is not None:
            state["feat_result"] = res
            state["made"] = True
            return True
        # 有些包装返回 None/False 但特征树其实已经多了特征
        cur = _feature_count(doc)
        if cur is not None and before_feat_count is not None and cur > before_feat_count:
            state["made"] = True
            return True
    except Exception as exc:  # noqa: BLE001
        state["call_error"] = exc
        state["attempts"].append("%s!%s: %s" % (label, type(exc).__name__, exc))
    return False


def _build_combine_candidates(operation, main_body, payload, sw_com,
                              _tool_variant, attempts):
    """构造直接调用 InsertCombineFeature 的候选参数组合。"""
    candidates = []
    # MainBody 参数是 typed IDispatch：Add/Common 需要传 Nothing，pywin32 早期绑定对
    # Python None 会报「类型不匹配」（-2147352571），先试空 DISPATCH 的 VARIANT。
    if operation == 1:
        main_args = [("main_body", main_body)]
    else:
        main_args = [("null_dispatch", sw_com.empty_dispatch()), ("py_none", None)]
    for m_label, m_arg in main_args:
        # 1) 官方 Object ToolVar 口径：VT_ARRAY|VT_DISPATCH
        try:
            candidates.append(("%s+dispatch_array" % m_label, m_arg,
                               _tool_variant(payload)))
        except Exception as exc:  # noqa: BLE001
            attempts.append("%s+dispatch_array_build:%s" % (m_label, exc))
        # 2) 只有一个参与实体（Subtract 单个工具体）时，某些版本也接受直接传 IBody2
        if len(payload) == 1:
            candidates.append(("%s+single_body" % m_label, m_arg,
                               payload[0]["_body"]))
        # 3) 兜底：Python list（pywin32 在部分接口会自动转 SAFEARRAY）
        candidates.append(("%s+py_list" % m_label, m_arg,
                           [t["_body"] for t in payload]))
    return candidates


def _try_direct_combine_calls(sw_com, doc, fm, operation, body_op, main_body,
                              payload, before_feat_count, state, _feature_count,
                              _tool_variant):
    candidates = _build_combine_candidates(
        operation, main_body, payload, sw_com, _tool_variant, state["attempts"])
    for label, m_arg, tool_arg in candidates:
        if _try_combine_call(
                sw_com, doc, fm, body_op, label, m_arg, tool_arg,
                state, before_feat_count, _feature_count):
            break
    return candidates


def _selection_tool_args(sw_com):
    """选择集兜底可用的空 ToolVar 变体。"""
    try:
        empty_arr = sw_com.com_array([], "dispatch")
    except Exception:  # noqa: BLE001
        empty_arr = ()
    return [("none", None), ("empty_array", empty_arr),
            ("empty_tuple", ()), ("empty_list", [])]


def _select_combine_bodies(doc, operation, main, tool_dicts, payload, sw_com):
    """按 Add/Subtract 规则用 SelectByID2 选主实体/工具体。"""
    if operation == 1:
        ok_any = sw_com.select_by_id2(doc, main["name"], "SOLIDBODY", False, 1)
        for t in tool_dicts:
            ok_any = sw_com.select_by_id2(
                doc, t["name"], "SOLIDBODY", bool(ok_any), 2) or ok_any
        return ok_any
    ok_any = False
    for t in payload:
        ok_any = sw_com.select_by_id2(
            doc, t["name"], "SOLIDBODY", bool(ok_any), 2) or ok_any
    return ok_any


def _try_selection_fallback(sw_com, doc, fm, operation, main, tool_dicts, payload,
                            body_op, before_feat_count, state, _feature_count):
    """4) 选择集兜底：SelectByID2 选实体后再以空数组调用 InsertCombineFeature。"""
    try:
        sw_com._clear_selection(doc)
        ok_any = _select_combine_bodies(
            doc, operation, main, tool_dicts, payload, sw_com)
        state["attempts"].append("select_by_id2->%s" % ("ok" if ok_any else "false"))
        sel_mains = [("sel_null_dispatch", sw_com.empty_dispatch()),
                     ("sel_py_none", None)]
        sel_tools = _selection_tool_args(sw_com)
        for sm_label, sm_arg in sel_mains:
            for st_label, t_arg in sel_tools:
                if _try_combine_call(
                        sw_com, doc, fm, body_op,
                        "%s+%s" % (sm_label, st_label), sm_arg, t_arg,
                        state, before_feat_count, _feature_count):
                    break
            if state["made"]:
                break
    except Exception as exc:  # noqa: BLE001
        state["attempts"].append("select_path!%s: %s" % (type(exc).__name__, exc))
    _clear_selection_quietly(doc, sw_com)


def _insert_combine_feature(sw_com, doc, fm, operation, body_op, main, tool_dicts,
                            payload, before_feat_count, _feature_count,
                            _tool_variant):
    """尝试所有参数/选择集路径创建 Combine 特征，返回调用状态。"""
    state = {
        "attempts": [],
        "feat_result": None,
        "call_error": None,
        "made": False,
    }
    # Add/Common：MainBody=Nothing，全部参与实体都要进 ToolVar；
    # Subtract：MainBody=被减实体，ToolVar 只放工具体。
    main_body = main["_body"]

    _try_direct_combine_calls(
        sw_com, doc, fm, operation, body_op, main_body, payload,
        before_feat_count, state, _feature_count, _tool_variant)
    if not state["made"]:
        _try_selection_fallback(
            sw_com, doc, fm, operation, main, tool_dicts, payload, body_op,
            before_feat_count, state, _feature_count)
    return state


def _resolve_created_feature(doc, before_feat_count, last_name0, feat_result,
                             _last_feature, _feature_count):
    """回读特征树，判断是否真的新增了 Combine 特征并补全返回对象。"""
    after_name, after_kind, after_feat = _last_feature(doc)
    after_feat_count = _feature_count(doc)
    created = False
    if after_feat_count is not None and before_feat_count is not None:
        created = after_feat_count > before_feat_count
    elif after_name and (after_name != last_name0 or "combine" in after_kind.lower()):
        created = True

    if feat_result is None and after_name:
        # 有些包装返回 None/False 但特征树确实多了一个 Combine 特征
        if after_name != last_name0 or "combine" in after_kind.lower():
            try:
                feat_result = after_feat
            except Exception:  # noqa: BLE001
                pass
    return after_name, after_kind, after_feat, after_feat_count, created, feat_result


def _readback_feature_identity(sw_com, feat_obj, feat_name, feat_kind):
    if feat_obj is not None:
        try:
            feat_name = str(sw_com._value(feat_obj, "Name") or feat_name)
            feat_kind = str(sw_com._value(feat_obj, "GetTypeName2") or feat_kind)
        except Exception:  # noqa: BLE001
            pass
    return feat_name, feat_kind


def _readback_after_combine(doc, _doc_volume, _solid_bodies, log):
    after_volume = _doc_volume(doc)
    after_infos = []
    try:
        after_infos = _solid_bodies(doc)
    except Exception as exc:  # noqa: BLE001
        log("combine 回读实体失败：%s" % exc)
    after_body_count = len(after_infos) if after_infos else None
    return after_volume, after_infos, after_body_count


def _evaluate_geometry_change(operation, before_body_count, before_volume,
                              after_body_count, after_volume, after_infos,
                              main, tools, feat_name, tol=1e-3):
    """几何变化自检：返回 (d_vol, empty_result, no_change, empty_reason)。"""
    d_vol = None
    if before_volume is not None and after_volume is not None:
        d_vol = round(after_volume - before_volume, 3)

    # 几何变化自检（空操作 / 把整件切光 → 回滚并报错）
    no_change = False
    if d_vol is not None and after_body_count is not None:
        no_change = (abs(d_vol) <= tol and after_body_count == before_body_count)
    elif d_vol is not None:
        no_change = abs(d_vol) <= tol
    empty_result = (after_body_count == 0) or (
        after_volume is not None and after_volume <= tol)
    empty_reason = None
    if empty_result:
        empty_reason = "结果为空（实体数 %s，体积 %s）" % (after_body_count, after_volume)
    elif no_change:
        empty_reason = "几何没有变化（体积差 %s，实体数 %s→%s）" % (
            d_vol, before_body_count, after_body_count)

    # Subtract 实机坑（2026-12-21）：工具体与主实体完全不相交时，SW 仍会建出
    # CombineBodies 并把工具体直接吃掉（总体积少了工具体那份、实体数 -1），
    # 看起来像"切掉了"，实际主实体一点没少。判据看结果实体（名字=组合特征名）
    # 的体积有没有低于主实体原体积；没少就是空减，回滚。
    if operation == 1 and not empty_result and not no_change:
        mvol = main.get("volumeMm3")
        res_body = None
        for x in after_infos:
            if feat_name and x.get("name") == feat_name:
                res_body = x
                break
        if res_body is not None:
            rvol = res_body.get("volumeMm3")
            if mvol is not None and rvol is not None and \
                    float(rvol) >= float(mvol) - max(tol, float(mvol) * 1e-9):
                empty_result = True
                empty_reason = (
                    "主实体体积未减少（%.3f → %.3f mm³，工具体 %.3f mm³ 与主实体不相交，"
                    "SW 只是把工具体吃掉了）"
                    % (float(mvol), float(rvol), float(tools[0].get("volumeMm3") or 0.0)))
    return d_vol, empty_result, no_change, empty_reason


def _rollback_empty_combine(doc, operation, empty_result, no_change, empty_reason,
                            d_vol, before_body_count, after_body_count,
                            feat_obj, feat_name, main, tools, sw_com,
                            _rollback_feature):
    if not (empty_result or no_change):
        return
    rolled = _rollback_feature(doc, feat_obj, feat_name)
    if not empty_reason:
        empty_reason = "几何没有变化（体积差 %s，实体数 %s→%s）" % (
            d_vol, before_body_count, after_body_count)
    raise sw_com.SwError(
        "COMBINE_EMPTY：%s，已回滚特征 %s=%s（主实体=%s，工具体=%s，需要确保工具体与主实体相交/接触）"
        % (empty_reason, feat_name or "?", "成功" if rolled else "未确认",
           main["name"], [t["name"] for t in tools]))


def _collect_volume_warnings(operation, main, tools, after_volume):
    """音量范围警告（只报告不拦）。"""
    warnings = []
    main_vol = main.get("volumeMm3")
    tool_vols = [t.get("volumeMm3") for t in tools]
    if main_vol is not None and all(v is not None for v in tool_vols) and after_volume is not None:
        sum_v = float(main_vol) + sum(float(v) for v in tool_vols)
        if operation == 0:
            if after_volume + 1e-2 < max([float(main_vol)] + [float(v) for v in tool_vols]):
                warnings.append("Add 后体积 %.3f 小于最大输入体积，结果可疑" % after_volume)
            if after_volume > sum_v + 1e-2:
                warnings.append("Add 后体积 %.3f 大于各输入体积之和 %.3f，结果可疑"
                                % (after_volume, sum_v))
        elif operation == 1:
            if after_volume > float(main_vol) + 1e-2:
                warnings.append("Subtract 后体积 %.3f 大于主实体原体积 %.3f，结果可疑"
                                % (after_volume, float(main_vol)))
        elif operation == 2:
            cap = min([float(main_vol)] + [float(v) for v in tool_vols])
            if after_volume > cap + 1e-2:
                warnings.append("Common 后体积 %.3f 大于输入最小体积 %.3f，结果可疑"
                                % (after_volume, cap))
    return warnings


def _rename_combine_feature(args, feat_obj, feat_name, sw_com, warnings):
    renamed = None
    new_name = args.get("name")
    if new_name:
        try:
            feat_obj.Name = str(new_name)
            renamed = str(sw_com._value(feat_obj, "Name") or "")
            if renamed:
                feat_name = renamed
        except Exception as exc:  # noqa: BLE001
            warnings.append("特征改名失败：%s" % exc)
    return renamed, feat_name


def _public_body(info):
    return {k: v for k, v in info.items() if k != "_body"}


def _build_combine_response(operation, feat_name, feat_kind, main, tools,
                            before_body_count, after_body_count, after_infos,
                            before_volume, after_volume, d_vol,
                            before_feat_count, after_feat_count, created,
                            renamed, connectivity, warnings,
                            op_keys, op_labels):
    out = {
        "ok": True,
        "op": "combine",
        "operation": op_keys.get(operation, str(operation)),
        "operationLabel": op_labels.get(operation),
        "operationType": operation,
        "feature": feat_name,
        "featureType": feat_kind,
        "mainBody": _public_body(main),
        "toolBodies": [_public_body(t) for t in tools],
        "bodyCountBefore": before_body_count,
        "bodyCountAfter": after_body_count,
        "bodiesAfter": [_public_body(x) for x in after_infos],
        "volumeBeforeMm3": before_volume,
        "volumeAfterMm3": after_volume,
        "volumeDeltaMm3": d_vol,
        "featureCountBefore": before_feat_count,
        "featureCountAfter": after_feat_count,
        "created": created,
        "message": "%s 完成：%s（%s），实体 %s→%s，体积 %s→%s mm³"
                   % (op_labels.get(operation), feat_name or "?", feat_kind or "?",
                      before_body_count, after_body_count, before_volume, after_volume),
    }
    if renamed is not None:
        out["renamed"] = renamed
    if connectivity is not None:
        out["connectivityPrecheck"] = connectivity
    if warnings:
        out["warning"] = "；".join(warnings)
        out["warnings"] = warnings
    return out


def run(args, *,
        BODY_OP_TYPES, OP_KEYS, OP_LABELS, _connectivity_error, _describe_bodies,
        _doc_volume, _evaluate_connectivity, _feature_count, _last_feature,
        _make_pair_checker, _op_type, _resolve_body, _rollback_feature, _solid_bodies, _sw,
        _target_doc, _tool_variant, log, sw_com,):
    """combine 主体；依赖由 ops_combine.py 入口注入以保持测试接缝。"""
    args = args or {}
    operation = _op_type(args)
    sw = _sw(args)
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有目标文档；先打开或新建零件")
    _ensure_part_doc(doc, sw_com)

    infos = _solid_bodies(doc)
    if len(infos) < 2:
        raise sw_com.SwError(
            "NEED_MULTI_BODY：布尔运算至少需要 2 个实体，当前只有 1 个（%s）。"
            "先用不合并的拉伸/阵列等建出多实体" % _describe_bodies(infos))

    main = _resolve_main_body(infos, args, _resolve_body)
    tools = _resolve_tool_bodies(infos, args, main, _resolve_body, sw_com)
    if not tools:
        raise sw_com.SwError("NEED_TOOL_BODY：没有可用的工具体（文档里只有 1 个实体）")

    # T50：写前连通性/相交预检（零改动）。Add 需全体按正体积重叠连通；
    # Subtract/Common 需每个工具体与主实体正体积重叠。IModeler 不可用或
    # 个别实体对无法判定时降级放行，不破坏原有 combine 路径。
    connectivity = _run_connectivity_precheck(
        sw, operation, main, tools, _evaluate_connectivity,
        _make_pair_checker, _connectivity_error, log)

    # 选实体前去掉残留选择集
    _clear_selection_quietly(doc, sw_com)

    before_feat_count = _feature_count(doc)
    before_volume = _doc_volume(doc)
    before_body_count = len(infos)
    last_name0, last_kind0, _ = _last_feature(doc)

    fm = sw_com._value(doc, "FeatureManager")
    if fm is None:
        raise sw_com.SwError("COM_NULL：取不到 FeatureManager")
    tool_dicts = tools
    body_op = BODY_OP_TYPES[operation]
    # Add/Common：MainBody=Nothing，全部参与实体都要进 ToolVar；
    # Subtract：MainBody=被减实体，ToolVar 只放工具体。
    if operation == 1:
        payload = tool_dicts
    else:
        payload = [main] + tool_dicts

    state = _insert_combine_feature(
        sw_com, doc, fm, operation, body_op, main, tool_dicts, payload,
        before_feat_count, _feature_count, _tool_variant)

    try:
        sw_com.rebuild(doc)
    except Exception:  # noqa: BLE001
        pass

    (after_name, after_kind, after_feat, after_feat_count,
     created, feat_result) = _resolve_created_feature(
        doc, before_feat_count, last_name0, state["feat_result"],
        _last_feature, _feature_count)

    if not created:
        raise sw_com.SwError(
            "COMBINE_FAILED：InsertCombineFeature 未建出特征（operation=%s，主实体=%s，工具体=%s；"
            "调用记录：%s%s）"
            % (OP_LABELS.get(operation), main["name"], [t["name"] for t in tools],
               " | ".join(state["attempts"]),
               ("；最后异常：%s" % state["call_error"]) if state["call_error"] else ""))

    # 生成后的实体与体积
    feat_obj = feat_result or after_feat
    feat_name = after_name
    feat_kind = after_kind
    feat_name, feat_kind = _readback_feature_identity(
        sw_com, feat_obj, feat_name, feat_kind)

    after_volume, after_infos, after_body_count = _readback_after_combine(
        doc, _doc_volume, _solid_bodies, log)

    d_vol, empty_result, no_change, empty_reason = _evaluate_geometry_change(
        operation, before_body_count, before_volume,
        after_body_count, after_volume, after_infos,
        main, tools, feat_name)
    _rollback_empty_combine(
        doc, operation, empty_result, no_change, empty_reason,
        d_vol, before_body_count, after_body_count,
        feat_obj, feat_name, main, tools, sw_com, _rollback_feature)

    warnings = _collect_volume_warnings(operation, main, tools, after_volume)

    # 可选改名
    renamed, feat_name = _rename_combine_feature(
        args, feat_obj, feat_name, sw_com, warnings)

    return _build_combine_response(
        operation, feat_name, feat_kind, main, tools,
        before_body_count, after_body_count, after_infos,
        before_volume, after_volume, d_vol,
        before_feat_count, after_feat_count, created,
        renamed, connectivity, warnings, OP_KEYS, OP_LABELS)
