# -*- coding: utf-8 -*-
"""feat_delete 特征/草图/实体删除编排（从 ops_feature 拆出，保持 op 入口与行为不变）。"""

import hashlib


def _parse_names(args, sw_com):
    """解析 names/name 为去空后的特征名列表并做数量校验。"""
    raw = args.get("names")
    if raw is None:
        raw = args.get("name")
    if isinstance(raw, str):
        names = [raw]
    elif isinstance(raw, (list, tuple)):
        names = list(raw)
    else:
        raise sw_com.SwError("BAD_REQUEST：names 必须是特征名或名字数组（收到 %r）" % (raw,))
    names = [str(n).strip() for n in names if str(n).strip()]
    if not names:
        raise sw_com.SwError("BAD_REQUEST：names 不能为空")
    if len(names) > 50:
        raise sw_com.SwError("BAD_REQUEST：一次最多删 50 个（收到 %d 个）" % len(names))
    return names


def _batch_meta(args, doc, names, *, delete_time_budget, delete_batch_size,
                delete_doc_label):
    """汇总本次删除的预算、批量标识、目标摘要与孤儿清理开关。"""
    time_budget_s = delete_time_budget(args)
    batch_size = delete_batch_size(args)
    doc_label = delete_doc_label(doc)
    batch_payload = "\n".join(["del", doc_label, *names])
    batch_id = "del-%s" % hashlib.sha1(batch_payload.encode("utf-8")).hexdigest()[:12]
    target_digest = hashlib.sha1("\n".join(names).encode("utf-8")).hexdigest()[:12]
    target_summary = {"kind": "feature", "count": len(names), "targets": list(names)}
    cleanup_orphans = bool(
        args.get("cleanup_orphans") or args.get("cleanup_orphan_sketches")
        or args.get("with_orphan_sketches"))
    return {
        "time_budget_s": time_budget_s,
        "batch_size": batch_size,
        "batch_id": batch_id,
        "target_digest": target_digest,
        "target_summary": target_summary,
        "cleanup_orphans": cleanup_orphans,
    }


def _all_missing_response(args, names, missing, meta, *, sketch_bounds_orphans,
                          delete_unused_ref_summary, doc):
    """全部目标都不在树里时的幂等回执。"""
    with_sketch_flag = bool(
        args.get("with_sketch") or args.get("include_source_sketch")
        or args.get("delete_source_sketch"))
    results_missing = []
    for name in names:
        results_missing.append({
            "name": name, "kind": "feature", "removed": False,
            "status": "skipped", "skipReason": "alreadyMissing",
            "code": "ALREADY_MISSING", "error": None,
            "message": "特征树里不存在（幂等跳过，未删除任何对象）",
            "elapsed": 0.0, "elapsedMs": 0.0, "removedByCascade": False,
        })
    orphan_now, orphan_err = sketch_bounds_orphans(doc)
    unused_n, unused_names = delete_unused_ref_summary(doc)
    completed_names: list[str] = []
    for nm in names:
        if nm not in completed_names:
            completed_names.append(nm)
    return {
        "ok": True,
        "op": "delete",
        "allMissing": True,
        "removed": [],
        "blocked": [],
        "missing": list(missing),
        "withSketch": with_sketch_flag,
        "cleanupOrphans": meta["cleanup_orphans"],
        "shortBatch": True,
        "batchSize": meta["batch_size"],
        "batchId": meta["batch_id"],
        "targetDigest": meta["target_digest"],
        "targetSummary": meta["target_summary"],
        "results": results_missing,
        "pending": [],
        "completed": completed_names,
        "completedCount": len(completed_names),
        "remaining": [],
        "remainingCount": 0,
        "stoppedEarly": False,
        "stopReason": None,
        "partial": False,
        "timeBudgetSec": meta["time_budget_s"],
        "timeBudgetMs": round(meta["time_budget_s"] * 1000.0, 1),
        "elapsedSec": 0.0,
        "elapsedMs": 0.0,
        "sourceSketchHints": [],
        "sourceSketches": [],
        "removedSourceSketches": [],
        "sourceSketchesRemaining": [],
        "orphanSketches": orphan_now,
        "orphanSketchCount": len(orphan_now) if orphan_now is not None else None,
        "orphanCount": len(orphan_now) if orphan_now is not None else None,
        "orphanSketchScanError": orphan_err,
        "unusedReferenceGeometry": unused_names,
        "unusedReferenceGeometryCount": unused_n,
        "featureCountBefore": None,
        "featureCountAfter": None,
        "featureCountDelta": 0,
        "message": "0 个在树里、%d 个不存在（幂等跳过，未删除任何东西）：%s"
                   % (len(missing), "、".join(names)),
    }


def _collect_source_sketches(doc, present, *, delete_source_sketches):
    """查询每个待删特征的源草图并汇总去重。"""
    source_hints = []
    source_names: list[str] = []
    for name in present:
        src = delete_source_sketches(doc, name)
        source_hints.append({"feature": name, "sourceSketches": src})
        for s in src:
            if s not in source_names and s not in present:
                source_names.append(s)
    return source_hints, source_names


def _dry_run_response(args, present, missing, with_sketch, cleanup_orphans,
                      source_hints, source_names, meta, *, sketch_bounds_orphans, doc):
    """dry_run 回执：不执行删除，只报告在场/缺失与孤儿草图现状。"""
    orphan_now, orphan_err = sketch_bounds_orphans(doc)
    return {
        "ok": True,
        "op": "delete",
        "dryRun": True,
        "present": present,
        "missing": missing,
        "withSketch": with_sketch,
        "cleanupOrphans": cleanup_orphans,
        "shortBatch": True,
        "batchSize": meta["batch_size"],
        "batchId": meta["batch_id"],
        "targetDigest": meta["target_digest"],
        "targetSummary": meta["target_summary"],
        "completed": [],
        "completedCount": 0,
        "remaining": [],
        "remainingCount": 0,
        "partial": False,
        "sourceSketchHints": source_hints,
        "sourceSketches": source_names,
        "orphanSketches": orphan_now,
        "orphanSketchScanError": orphan_err,
        "orphanSketchCount": len(orphan_now) if orphan_now is not None else None,
        "orphanCount": len(orphan_now) if orphan_now is not None else None,
        "message": "试运行：%d 个在树里、%d 个不存在，未删除任何东西%s%s"
                   % (len(present), len(missing),
                      ("；检测到源草图 %s（with_sketch=true 会一并删）" % "、".join(source_names))
                      if source_names else "",
                      ("；当前孤儿草图 %d 张（cleanup_orphans=true 会在删后清理）" % len(orphan_now))
                      if orphan_now else ("；当前无孤儿草图" if orphan_now == [] else
                                          "；孤儿草图扫描失败：%s" % orphan_err)),
    }


def _cleanup_orphans(doc, meta, results, pending, stopped_early, stop_reason, started_at,
                     *, delete_names_timed, delete_clock, sketch_bounds_orphans,
                     clear_selection):
    """删后扫孤儿草图；开启 cleanup_orphans 且仍有预算时补删并追加结果。"""
    orphan_results: list[dict] = []
    orphans_before_cleanup, orphan_err = sketch_bounds_orphans(doc)
    orphan_cleanup_skipped = None
    if meta["cleanup_orphans"]:
        if stopped_early:
            orphan_cleanup_skipped = "stopped_early:%s" % (stop_reason or "unknown")
        elif not orphans_before_cleanup:
            orphan_cleanup_skipped = orphan_err or "no_orphans"
        else:
            remaining_budget = meta["time_budget_s"] - max(0.0, delete_clock() - started_at)
            if remaining_budget <= 0:
                orphan_cleanup_skipped = "time_budget"
                stopped_early = True
                stop_reason = stop_reason or "time_budget"
            else:
                phase2 = delete_names_timed(
                    doc, list(orphans_before_cleanup), time_budget_s=remaining_budget,
                    kind="orphanSketch", batch_size=meta["batch_size"])
                orphan_results = list(phase2["results"])
                results.extend(orphan_results)
                pending.extend(phase2["pending"])
                if phase2["stoppedEarly"]:
                    stopped_early = True
                    stop_reason = stop_reason or phase2["stopReason"]
                clear_selection(doc)
    return (orphans_before_cleanup, orphan_err, orphan_results,
            orphan_cleanup_skipped, stopped_early, stop_reason)


def _append_missing_pending_receipts(results, missing, pending, stop_reason):
    """T53 逐项回执补齐：缺失按 alreadyMissing，预算到点未尝试按 pending。"""
    seen_receipt_names = {r.get("name") for r in results}
    for name in missing:
        if name not in seen_receipt_names:
            results.append({
                "name": name, "kind": "feature", "removed": False,
                "status": "skipped", "skipReason": "alreadyMissing",
                "code": "ALREADY_MISSING", "error": None,
                "message": "特征树里不存在（幂等跳过）",
                "elapsed": 0.0, "elapsedMs": 0.0, "removedByCascade": False,
            })
            seen_receipt_names.add(name)
    pending_code = "PENDING_BUDGET" if stop_reason == "time_budget" else "PENDING_STOPPED"
    for name in pending:
        if name not in seen_receipt_names:
            results.append({
                "name": name, "kind": "feature", "removed": False,
                "status": "pending", "skipReason": None,
                "code": pending_code, "error": None,
                "message": "预算到点/异常停止，尚未尝试；先回读，再带 rebind_doc:true 续跑剩余",
                "elapsed": 0.0, "elapsedMs": 0.0, "removedByCascade": False,
            })
            seen_receipt_names.add(name)


def _remaining_and_completed(present_remaining, remaining_sources, orphan_remaining,
                             cleanup_orphans, with_sketch, results):
    """汇总 remaining 去重列表与已完成项列表。"""
    remaining_list: list[str] = []
    remaining_candidates = list(present_remaining)
    if with_sketch:
        remaining_candidates += list(remaining_sources)
    if cleanup_orphans:
        remaining_candidates += list(orphan_remaining)
    for name in remaining_candidates:
        if name and name not in remaining_list:
            remaining_list.append(name)
    completed_list: list[str] = []
    for r in results:
        if r.get("status") in ("deleted", "skipped") and r.get("name") not in completed_list:
            completed_list.append(r.get("name"))
    return remaining_list, completed_list


def _delete_notes(stopped_early, stop_reason, pending, blocked, missing, delta_vol,
                  source_names, with_sketch, remaining_sources, removed_sources,
                  cleanup_orphans, orphan_results, removed_orphans, orphan_remaining,
                  orphan_cleanup_skipped, orphan_err, orphans_after):
    """生成回执 message 里的分号提示列表。"""
    note = []
    if stopped_early:
        note.append("达到时间预算/异常，已安全停止（%s），未处理 %d 个：%s；"
                    "先 inspect.treeHygiene/status 回读，确认同一文档后带 rebind_doc:true 只续跑 remaining"
                    % (stop_reason or "stopped", len(pending), "、".join(pending) or "无"))
    if blocked:
        note.append("有 %d 个没删掉（被引用/压缩/选不中）：%s" % (len(blocked), "、".join(blocked)))
    if missing:
        note.append("有 %d 个名字不存在：%s" % (len(missing), "、".join(missing)))
    if delta_vol is not None and abs(delta_vol) > 1e-6:
        note.append("体积变化 %.3f mm³（删父特征会连坐子特征，属正常）" % delta_vol)
    if source_names:
        if with_sketch:
            if remaining_sources:
                note.append("源草图未删净：%s（被别处引用/压缩/选不中）" % "、".join(remaining_sources))
            elif removed_sources:
                note.append("源草图已随删：%s" % "、".join(removed_sources))
        else:
            note.append("源草图仍在树里：%s（需一并删请加 with_sketch:true）" % "、".join(source_names))
    if cleanup_orphans:
        if orphan_results:
            note.append("孤儿草图清理：删 %d 张%s" % (
                len(removed_orphans),
                ("，残留 %s" % "、".join(orphan_remaining)) if orphan_remaining else ""))
        elif orphan_cleanup_skipped and orphan_cleanup_skipped not in ("no_orphans",) and not orphan_err:
            note.append("孤儿草图清理跳过：%s" % orphan_cleanup_skipped)
    if not cleanup_orphans and orphans_after:
        note.append("删后仍有 %d 张孤儿草图：%s（可加 cleanup_orphans:true 或跑 sketch_cleanup）"
                    % (len(orphans_after), "、".join(orphans_after)))
    return note


def _final_response(meta, present, with_sketch, removed, blocked, missing, results,
                    pending, completed_list, remaining_list, stopped_early, stop_reason,
                    partial, total_elapsed, source_hints, source_names, removed_sources,
                    remaining_sources, orphans_after, orphan_after_err, unused_names,
                    unused_n, orphan_results, removed_orphans, orphan_remaining,
                    orphan_cleanup_skipped, before_count, after_count, count_delta,
                    before_vol, after_vol, delta_vol, after, note):
    """组装最终删除回执。"""
    orphan_count = len(orphans_after) if orphans_after is not None else None
    return {
        "ok": True,
        "op": "delete",
        "removed": removed,
        "blocked": blocked,
        "missing": missing,
        "withSketch": with_sketch,
        "cleanupOrphans": meta["cleanup_orphans"],
        "shortBatch": True,
        "batchSize": meta["batch_size"],
        "batchId": meta["batch_id"],
        "targetDigest": meta["target_digest"],
        "targetSummary": meta["target_summary"],
        "results": results,
        "pending": pending,
        "completed": completed_list,
        "completedCount": len(completed_list),
        "remaining": remaining_list,
        "remainingCount": len(remaining_list),
        "stoppedEarly": stopped_early,
        "stopReason": stop_reason,
        "partial": partial,
        "timeBudgetSec": meta["time_budget_s"],
        "timeBudgetMs": round(meta["time_budget_s"] * 1000.0, 1),
        "elapsedSec": round(total_elapsed, 3),
        "elapsedMs": round(total_elapsed * 1000.0, 1),
        "sourceSketchHints": source_hints,
        "sourceSketches": source_names,
        "removedSourceSketches": removed_sources,
        "sourceSketchesRemaining": remaining_sources,
        "orphanSketches": orphans_after,
        "orphanSketchCount": orphan_count,
        "orphanCount": orphan_count,
        "orphanSketchScanError": orphan_after_err,
        "unusedReferenceGeometry": unused_names,
        "unusedReferenceGeometryCount": unused_n,
        "orphanSketchResults": orphan_results,
        "removedOrphanSketches": removed_orphans,
        "orphanSketchesRemaining": orphan_remaining,
        "orphanCleanupSkipped": orphan_cleanup_skipped,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "featureCountDelta": count_delta,
        "volumeBeforeMm3": before_vol,
        "volumeMm3": after_vol,
        "volumeDeltaMm3": delta_vol,
        "solids": after.get("solidCount"),
        "message": "已删 %d/%d 个：%s%s" % (
            len(removed), len(present), "、".join(removed) or "(无)",
            ("；" + "；".join(note)) if note else ""),
    }


def run(args, *, sw_com,
        _DELETE_BODY_KEYS, _DELETE_CLOCK,
        _sw, _target_doc, _find_feature,
        _delete_bodies, _delete_time_budget, _delete_batch_size,
        _delete_doc_label, _sketch_bounds_orphans, _delete_unused_ref_summary,
        _delete_source_sketches, _feature_count, _geom_snapshot,
        _clear_selection, _delete_names_timed):
    """feat_delete 主体：COM、特征查找与删除辅助均由 ops_feature 入口注入。"""
    args = args or {}
    body_mode = any(k in args for k in _DELETE_BODY_KEYS)
    if body_mode and (args.get("names") not in (None, "", []) or args.get("name") not in (None, "")):
        raise sw_com.SwError(
            "BAD_REQUEST：names（特征）与 bodies/body_indices/body_names/body（实体）不要混在同一次调用")
    doc = _target_doc(_sw(args), args)
    if body_mode:
        return _delete_bodies(doc, args)

    names = _parse_names(args, sw_com)
    meta = _batch_meta(
        args, doc, names, delete_time_budget=_delete_time_budget,
        delete_batch_size=_delete_batch_size, delete_doc_label=_delete_doc_label)
    cleanup_orphans = meta["cleanup_orphans"]

    present, missing = [], []
    for name in names:
        (present if _find_feature(doc, name) is not None else missing).append(name)
    if not present:
        return _all_missing_response(
            args, names, missing, meta, sketch_bounds_orphans=_sketch_bounds_orphans,
            delete_unused_ref_summary=_delete_unused_ref_summary, doc=doc)

    with_sketch = bool(args.get("with_sketch") or args.get("include_source_sketch")
                       or args.get("delete_source_sketch"))
    source_hints, source_names = _collect_source_sketches(
        doc, present, delete_source_sketches=_delete_source_sketches)

    if bool(args.get("dry_run")):
        return _dry_run_response(
            args, present, missing, with_sketch, cleanup_orphans, source_hints,
            source_names, meta, sketch_bounds_orphans=_sketch_bounds_orphans, doc=doc)

    before_count = _feature_count(doc)
    before = _geom_snapshot(doc)
    _clear_selection(doc)
    # 与旧 rollback 倒序口径一致：先删父特征（可能级联带走草图），再补删残留源草图。
    # 逐特征调用 rollback([name])，每项之间检查总时间预算。
    delete_seq = list(source_names) + list(present) if with_sketch else list(present)
    planned = list(reversed(delete_seq))
    started_at = _DELETE_CLOCK()
    phase1 = _delete_names_timed(
        doc, planned, time_budget_s=meta["time_budget_s"], kind="feature",
        started_at=started_at, batch_size=meta["batch_size"])
    results = list(phase1["results"])
    pending = list(phase1["pending"])
    stopped_early = bool(phase1["stoppedEarly"])
    stop_reason = phase1["stopReason"]
    _clear_selection(doc)

    # 删后孤儿草图：无论是否自动清理都回读；开启 cleanup_orphans 且还有预算时一并删。
    (orphans_before_cleanup, orphan_err, orphan_results, orphan_cleanup_skipped,
     stopped_early, stop_reason) = _cleanup_orphans(
        doc, meta, results, pending, stopped_early, stop_reason, started_at,
        delete_names_timed=_delete_names_timed, delete_clock=_DELETE_CLOCK,
        sketch_bounds_orphans=_sketch_bounds_orphans, clear_selection=_clear_selection)

    after_count = _feature_count(doc)
    after = _geom_snapshot(doc)
    present_remaining = [n for n in present if _find_feature(doc, n) is not None]
    removed = [n for n in present if n not in present_remaining]
    attempted = {r.get("name") for r in results if r.get("kind") in ("feature", "orphanSketch")}
    # 预算到点未尝试的算 pending，不要误报成“被引用/压缩/选不中”的 blocked
    blocked = [n for n in present_remaining if n in attempted]
    source_still_present = [s for s in source_names if _find_feature(doc, s) is not None]
    if with_sketch:
        removed_sources = [s for s in source_names if s not in source_still_present]
        remaining_sources = source_still_present
    else:
        removed_sources = []
        remaining_sources = [s for s in source_names if _find_feature(doc, s) is not None]

    orphans_after, orphan_after_err = _sketch_bounds_orphans(doc)
    removed_orphans = []
    if cleanup_orphans and orphans_before_cleanup:
        removed_orphans = [s for s in orphans_before_cleanup if _find_feature(doc, s) is None]
    elif cleanup_orphans and orphan_results:
        removed_orphans = [r["name"] for r in orphan_results if r.get("removed")]
    orphan_remaining = [r["name"] for r in orphan_results if not r.get("removed")]
    if orphans_after is not None:
        orphan_remaining = list(orphans_after)

    _append_missing_pending_receipts(results, missing, pending, stop_reason)
    remaining_list, completed_list = _remaining_and_completed(
        present_remaining, remaining_sources, orphan_remaining, cleanup_orphans,
        with_sketch, results)
    unused_n, unused_names = _delete_unused_ref_summary(doc)
    partial = bool(stopped_early or blocked or pending
                   or (with_sketch and remaining_sources)
                   or (cleanup_orphans and orphan_remaining))
    total_elapsed = max(0.0, _DELETE_CLOCK() - started_at)

    before_vol = before.get("volume_mm3")
    after_vol = after.get("volume_mm3")
    delta_vol = None
    if isinstance(before_vol, (int, float)) and isinstance(after_vol, (int, float)):
        delta_vol = round(float(after_vol) - float(before_vol), 4)
    count_delta = None
    if before_count is not None and after_count is not None:
        count_delta = int(after_count) - int(before_count)

    note = _delete_notes(
        stopped_early, stop_reason, pending, blocked, missing, delta_vol,
        source_names, with_sketch, remaining_sources, removed_sources,
        cleanup_orphans, orphan_results, removed_orphans, orphan_remaining,
        orphan_cleanup_skipped, orphan_err, orphans_after)
    return _final_response(
        meta, present, with_sketch, removed, blocked, missing, results, pending,
        completed_list, remaining_list, stopped_early, stop_reason, partial,
        total_elapsed, source_hints, source_names, removed_sources, remaining_sources,
        orphans_after, orphan_after_err, unused_names, unused_n, orphan_results,
        removed_orphans, orphan_remaining, orphan_cleanup_skipped, before_count,
        after_count, count_delta, before_vol, after_vol, delta_vol, after, note)
