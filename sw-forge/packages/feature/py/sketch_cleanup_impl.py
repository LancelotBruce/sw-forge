# -*- coding: utf-8 -*-
"""sketch_cleanup 编排实现（从 ops_aux.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        SKETCH_TYPES, _cleanup_batch_size, _cleanup_time_budget, _consumed_names, _doc_title,
        _stable_batch_id, _sw, _target_doc, _top_features, _unused_reference_geometry,
        _value, _volume_mm3, hashlib, sw_com, time,):
    """sketch_cleanup 主体；依赖由 ops_aux.py 入口注入以保持测试接缝。"""
    doc_arg = str(args.get("doc") or "").strip()
    if not doc_arg:
        raise sw_com.SwError(
            "BAD_REQUEST：sketch_cleanup 会删草图，必须显式给 doc（文档标题或全路径）；"
            "只想看有哪些孤儿草图请照样带 doc 再加 dry_run:true。")
    doc = _target_doc(_sw(args), args)
    if _value(doc, "GetType") not in (1, None):  # swDocPART = 1
        raise sw_com.SwError("BAD_REQUEST：sketch_cleanup 只支持零件文档")
    dry = bool(args.get("dry_run", False))
    time_budget_s = _cleanup_time_budget(args)
    batch_size = _cleanup_batch_size(args)

    table = _top_features(doc)
    consumed = _consumed_names(doc)
    sketches = [row["name"] for row in table if row["type"] in SKETCH_TYPES]
    orphans = [n for n in sketches if n not in consumed]
    doc_label = _doc_title(doc)
    batch_id = _stable_batch_id("skclean", doc_label, orphans)
    target_digest = hashlib.sha1("\n".join(orphans).encode("utf-8")).hexdigest()[:12]
    result = {
        "doc": doc_label,
        "sketchCount": len(sketches),
        "consumedCount": len(sketches) - len(orphans),
        "orphans": list(orphans),
        "orphanSketches": list(orphans),
        "dryRun": dry,
        "deleted": [],
        "deletedThisCall": 0,
        "batchCount": 0,
        "remaining": list(orphans),
        "shortBatch": True,
        "batchSize": batch_size,
        "batchId": batch_id,
        "targetDigest": target_digest,
        "targetSummary": {"kind": "orphanSketch", "count": len(orphans), "targets": list(orphans)},
        "results": [],
        "pending": [],
        "completed": [],
        "completedCount": 0,
        "partial": False,
        "stoppedEarly": False,
        "stopReason": None,
        "timeBudgetSec": time_budget_s,
    }
    if dry or not orphans:
        unused_n, unused_names = _unused_reference_geometry(doc, table, orphans)
        result["orphanCount"] = len(orphans)
        result["unusedReferenceGeometry"] = unused_names
        result["unusedReferenceGeometryCount"] = unused_n
        return result

    vol_before = _volume_mm3(doc)
    started = time.monotonic()
    results = []
    raw_removed_all = []
    pending = []
    stop_reason = None
    stopped_early = False
    batch_count = 0

    for start in range(0, len(orphans), batch_size):
        chunk = orphans[start:start + batch_size]
        if time.monotonic() - started >= time_budget_s:
            pending = list(orphans[start:])
            stop_reason = "time_budget"
            stopped_early = True
            break
        batch_count += 1

        # 短批写前复查：每批只看一次实时树/消耗集合，再决定这一批里谁可删。
        live_rows = _top_features(doc)
        live_names = {row["name"] for row in live_rows}
        live_sketch_names = {row["name"] for row in live_rows if row["type"] in SKETCH_TYPES}
        live_consumed = _consumed_names(doc)
        active = []
        for name in chunk:
            t_skip = time.monotonic()
            if name not in live_names:
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": False,
                    "status": "skipped", "skipReason": "alreadyMissing",
                    "code": "ALREADY_MISSING", "error": None,
                    "message": "目标已不在树里（幂等跳过）",
                    "elapsed": 0.0, "elapsedMs": 0.0,
                })
                continue
            if name not in live_sketch_names:
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": False,
                    "status": "skipped", "skipReason": "notOrphan",
                    "code": "NOT_SKETCH", "error": None,
                    "message": "目标不是草图类型，不按孤儿草图删除",
                    "elapsed": round(max(0.0, time.monotonic() - t_skip), 3),
                    "elapsedMs": round(max(0.0, time.monotonic() - t_skip) * 1000.0, 1),
                })
                continue
            if name in live_consumed:
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": False,
                    "status": "skipped", "skipReason": "referenced",
                    "code": "REFERENCED_SKETCH", "error": None,
                    "message": "草图已被特征消耗/引用，不删",
                    "elapsed": round(max(0.0, time.monotonic() - t_skip), 3),
                    "elapsedMs": round(max(0.0, time.monotonic() - t_skip) * 1000.0, 1),
                })
                continue
            active.append(name)
        if not active:
            continue

        t0 = time.monotonic()
        raw_removed = []
        exc = None
        try:
            raw_removed = sw_com.rollback(doc, active) or []
            raw_removed_all.extend(raw_removed)
        except Exception as e:  # noqa: BLE001
            exc = e
        elapsed = max(0.0, time.monotonic() - t0)
        names_now = {row["name"] for row in _top_features(doc)}
        for name in active:
            removed = name not in names_now
            if removed:
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": True,
                    "status": "deleted", "skipReason": None,
                    "code": None, "error": None, "message": None,
                    "elapsed": round(elapsed, 3), "elapsedMs": round(elapsed * 1000.0, 1),
                })
            else:
                code = "COM_ERROR" if exc is not None else "NOT_REMOVED"
                err = ("%s: %s" % (type(exc).__name__, str(exc)[:300])
                       if exc is not None else
                       "仍留在树里（被引用/压缩/选不中或删除未生效）")
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": False,
                    "status": "failed", "skipReason": None,
                    "code": code, "error": err, "message": err,
                    "elapsed": round(elapsed, 3), "elapsedMs": round(elapsed * 1000.0, 1),
                })
        if exc is not None:
            pending.extend(orphans[start + batch_size:])
            stop_reason = "error"
            stopped_early = True
            break

    table2 = _top_features(doc)
    consumed2 = _consumed_names(doc)
    sketches2 = [row["name"] for row in table2 if row["type"] in SKETCH_TYPES]
    orphans_after = [n for n in sketches2 if n not in consumed2]
    result["deleted"] = [r["name"] for r in results if r.get("status") == "deleted"]
    result["deletedThisCall"] = len(result["deleted"])
    result["batchCount"] = batch_count
    result["remaining"] = list(orphans_after)
    result["orphanSketches"] = list(orphans_after)
    result["results"] = results
    result["pending"] = pending
    result["completed"] = [r["name"] for r in results
                           if r.get("status") in ("deleted", "skipped")]
    result["completedCount"] = len(result["completed"])
    result["orphanCount"] = len(orphans_after)
    result["stoppedEarly"] = stopped_early
    result["stopReason"] = stop_reason
    result["partial"] = bool(stopped_early or orphans_after or any(
        r.get("status") == "failed" for r in results))
    result["elapsedSec"] = round(max(0.0, time.monotonic() - started), 3)
    result["volumeBeforeMm3"] = vol_before
    result["volumeAfterMm3"] = _volume_mm3(doc)
    if vol_before is not None and result["volumeAfterMm3"] is not None:
        result["volumeDeltaMm3"] = round(result["volumeAfterMm3"] - vol_before, 4)
    result["removedRaw"] = raw_removed_all
    unused_n, unused_names = _unused_reference_geometry(doc, table2, orphans_after)
    result["unusedReferenceGeometry"] = unused_names
    result["unusedReferenceGeometryCount"] = unused_n
    if stopped_early:
        result["message"] = (
            "达到时间预算/异常，已安全停止（%s），已删 %d 张，未处理 %d 张：%s；"
            "先 inspect.treeHygiene/status 回读，确认同一文档后带 rebind_doc:true 只续跑 remaining"
            % (stop_reason or "stopped", len(result["deleted"]), len(pending),
               "、".join(pending) or "无"))
        return result
    if result["remaining"]:
        raise sw_com.SwError(
            "CLEANUP_FAILED：%s 没删掉（已删 %s）" % (", ".join(result["remaining"]),
                                                   ", ".join(result["deleted"]) or "-"))
    result["message"] = "已清理 %d 张孤儿草图，剩余 0 张" % len(result["deleted"])
    return result
