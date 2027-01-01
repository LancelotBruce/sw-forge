# -*- coding: utf-8 -*-
"""surf_net_blend 编排实现（从 ops_surface.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _NETBLEND_RETRY_SLEEP, _netblend_prepare, _new_feature_or_fail, _report,
        _selector_list, _surf_net_blend_once, _sw, _target_doc, sw_com, time,
    ):
    """surf_net_blend 主体；依赖由 ops_surface.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    raw_d1 = _selector_list(args.get("direction1", args.get("curves1")))
    raw_d2 = _selector_list(args.get("direction2", args.get("curves2")))
    if not raw_d1 and not raw_d2:
        raise sw_com.SwError("BAD_REQUEST：surf_net_blend 需要 direction1 或 direction2 曲线")
    if len(raw_d1) > 3 or len(raw_d2) > 3:
        raise sw_com.SwError(
            "BAD_REQUEST：每个方向最多 3 条曲线（官方 mark 档位限制），"
            "direction1=%d，direction2=%d" % (len(raw_d1), len(raw_d2)))

    create_solid = bool(args.get("createSolid", args.get("solid", False)))
    merge = bool(args.get("merge", args.get("mergeBody", False)))
    feature_scope = bool(args.get("featureScope", False))
    auto_select = bool(args.get("autoSelect", True))
    tess = float(args.get("tessToleranceFactor", 0.0001) or 0.0001)
    force_non_rational = bool(args.get("forceNonRational", True))
    influence1 = int(args.get("influence1", 32))
    influence2 = int(args.get("influence2", 32))
    trim1 = bool(args.get("trim1", False))
    trim2 = bool(args.get("trim2", False))
    closed1 = bool(args.get("closed1", False))
    closed2 = bool(args.get("closed2", False))

    raw_retries = sw_com.arg(args, "retries", 1)
    try:
        retries = int(raw_retries)
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：retries 必须是 0–2 的整数") from exc
    if retries < 0 or retries > 2:
        raise sw_com.SwError("BAD_REQUEST：retries 只能是 0–2（默认 1）")

    prepared = _netblend_prepare(doc, raw_d1, raw_d2)
    max_attempts = retries + 1
    for attempt in range(1, max_attempts + 1):
        ctx = {}
        try:
            out = _surf_net_blend_once(
                doc, prepared,
                create_solid=create_solid, merge=merge, feature_scope=feature_scope,
                auto_select=auto_select, tess=tess, force_non_rational=force_non_rational,
                influence1=influence1, influence2=influence2,
                trim1=trim1, trim2=trim2, closed1=closed1, closed2=closed2,
                ctx=ctx)
            out["attempts"] = attempt
            out["retriesUsed"] = attempt - 1
            if attempt > 1 and out.get("note"):
                out["note"] += "（第 %d 次尝试成功）" % attempt
            return out
        except sw_com.SwError as exc:
            try:
                sw_com._clear_selection(doc)
            except Exception:  # noqa: BLE001
                pass
            msg = str(exc)
            # 特征可能其实已经落地、只是 GetLastFeatureAdded/特征树回读慢一拍：
            # 重试前先隔一会儿只复查特征树，查到就按成功返回，避免重复插入；
            # 确认不到才清选择集重新整轮选择+插入。
            if msg.startswith("FEATURE_FAILED") and ctx.get("ready"):
                try:
                    sw_com._activate_doc(doc)
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(_NETBLEND_RETRY_SLEEP)
                try:
                    feat = _new_feature_or_fail(
                        doc, ctx["before_count"], ctx["before_name"], "边界曲面",
                        ctx["detail"], before_names=ctx["before_names"])
                except sw_com.SwError as recheck_exc:
                    exc = recheck_exc
                    msg = str(exc)
                else:
                    out = _report(doc, feat,
                                  note="边界曲面（NetBlend）：%s（延迟回读确认成功）"
                                  % ctx["detail"])
                    out["attempts"] = attempt
                    out["retriesUsed"] = attempt - 1
                    if attempt > 1 and out.get("note"):
                        out["note"] += "（第 %d 次尝试成功）" % attempt
                    return out
            retryable = msg.startswith(("SELECT_FAILED", "FEATURE_FAILED"))
            if attempt >= max_attempts or not retryable:
                if attempt > 1:
                    raise sw_com.SwError(
                        "%s（边界曲面共尝试 %d 次仍失败）" % (msg, attempt)) from exc
                raise
            try:
                sw_com._activate_doc(doc)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(_NETBLEND_RETRY_SLEEP)
