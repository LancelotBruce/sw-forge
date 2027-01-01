# -*- coding: utf-8 -*-
"""verify_delivery 编排实现（从 ops_delivery.py 拆出，保持入口与行为不变）。"""


class _VerifyCtx:
    """单次 verify_delivery 的上下文：回执、计时、批量统计与注入依赖。"""

    def __init__(self, args, sw, doc, receipt, timing, batch_report, started, *,
                 os, sys, time, sw_com, drawing_delivery, _check_diag_color,
                 _check_hole_acceptance, _check_pending_reviews, _check_row,
                 _check_sketch_gate, _check_tree_hygiene, _compare_snapshots,
                 _disk_facts, _is_drawing_path, _norm_path, _previous_verify_receipt,
                 _raise_verify, _reopen_reuse_decision, _return_verify,
                 _take_snapshot, _verify_ms_since):
        self.args = args
        self.sw = sw
        self.doc = doc
        self.receipt = receipt
        self.timing = timing
        self.batch_report = batch_report
        self.started = started
        self.checks = []
        self.os = os
        self.sys = sys
        self.time = time
        self.sw_com = sw_com
        self.drawing_delivery = drawing_delivery
        self.diag_color = _check_diag_color
        self.hole_acceptance = _check_hole_acceptance
        self.pending_reviews = _check_pending_reviews
        self.check_row = _check_row
        self.sketch_gate = _check_sketch_gate
        self.tree_hygiene = _check_tree_hygiene
        self.compare_snapshots = _compare_snapshots
        self.disk_facts = _disk_facts
        self.is_drawing_path = _is_drawing_path
        self.norm_path = _norm_path
        self.previous_verify_receipt = _previous_verify_receipt
        self.raise_verify = _raise_verify
        self.reopen_reuse_decision = _reopen_reuse_decision
        self.return_verify = _return_verify
        self.take_snapshot = _take_snapshot
        self.verify_ms_since = _verify_ms_since

    def mark(self, key, t0):
        self.timing[key] = self.verify_ms_since(t0)

    def phase(self, name):
        # 任何一行 stderr 都会刷新桥的 progress_age_sec/lastSignal，
        # 这里输出阶段名与累计秒数，便于 /health、/job 看清卡在哪一步。
        try:
            print("[verify_delivery] phase=%s elapsed=%.1fs"
                  % (name, max(0.0, self.time.perf_counter() - self.started)),
                  file=self.sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass


def _parse_options(args, *, sw_com, drawing_verify_options):
    """校验容差参数并汇总本次核验选项。"""
    try:
        rel_tol = float(args.get("rel_tol", 1e-5))
        bbox_tol = float(args.get("bbox_tol_mm", 0.01))
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：rel_tol / bbox_tol_mm 必须是数字")
    if not (rel_tol > 0 and rel_tol <= 1):
        raise sw_com.SwError("BAD_REQUEST：rel_tol 需在 (0, 1]")
    if bbox_tol < 0:
        raise sw_com.SwError("BAD_REQUEST：bbox_tol_mm 不能为负")
    return {
        "rel_tol": rel_tol,
        "bbox_tol": bbox_tol,
        "reopen": bool(args.get("reopen", False)),
        "keep_open": bool(args.get("keep_open", True)),
        # 默认计数快照：verify 的 reopen 快照只需要面数/实体数等轻量拓扑一致性，
        # counts 只读体计数属性，不取 GetFaces、不逐面 COM 扫描；仍可显式传
        # diag=fast（5s 预算 partial）或 diag=true（全量逐面）做严格诊断。
        "diag_arg": args.get("diag", "counts"),
        "reuse": bool(args.get("reuse_reopen_if_unchanged", False)),
        "drawing_opts": drawing_verify_options(args),
    }


def _new_receipt(args, target_path, title, doc_path, opts, started, focus_t, *,
                 os, time, verify_ms_since):
    """初始化回执骨架、计时与命令批量统计。"""
    receipt = {
        "ok": True,
        "path": target_path,
        "doc": title,
        "docPath": os.path.abspath(doc_path) if doc_path else "",
        "sha256": None,
        "size": None,
        "mtime": None,
        "reopened": False,
        "reopenRequested": opts["reopen"],
        "expected": {},
        "actual": {},
        "checks": [],
        "verdict": "pass",
        "rel_tol": opts["rel_tol"],
        "bbox_tol_mm": opts["bbox_tol"],
        "verifiedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    receipt["_summarySource"] = "verify_delivery" if bool(args.get("summary", False)) else None
    timing = {"focusMs": verify_ms_since(focus_t)}
    receipt["timing"] = timing
    receipt["_startedAtPerf"] = started
    batch_report = {
        "schema": "sw-forge.verify-batch.v1",
        "attempted": 0,
        "entered": 0,
        "nested": 0,
        "fallback": False,
        "skipped": [],
    }
    receipt["commandBatch"] = batch_report
    return receipt, timing, batch_report


def _check_file_and_receipt(ctx, target_path, lookback_runs):
    """校验盘上文件与最近 save/export 回执一致，返回磁盘事实。"""
    receipt = ctx.receipt
    os = ctx.os
    if not target_path:
        checks = [ctx.check_row("file_exists", False, True, False, "文档未保存，没有盘上文件")]
        receipt["checks"] = checks
        ctx.raise_verify(receipt, "DELIVERY_STALE", "目标文档没有落盘路径，先 save/export")
    if not os.path.isfile(target_path):
        receipt["actual"] = {"exists": False}
        receipt["checks"] = [ctx.check_row("file_exists", False, True, False, "文件不存在")]
        ctx.raise_verify(receipt, "DELIVERY_STALE", "文件不存在：%s" % target_path)
    t0 = ctx.time.perf_counter()
    try:
        facts = ctx.disk_facts(target_path)
    except OSError as exc:
        receipt["checks"] = [ctx.check_row("file_readable", False, True, False, str(exc))]
        ctx.raise_verify(receipt, "DELIVERY_STALE", "读不了盘上文件：%s" % exc)
    ctx.mark("statHashMs", t0)
    receipt["path"] = facts["path"]
    receipt["sha256"] = facts["sha256"]
    receipt["size"] = facts["size"]
    receipt["mtime"] = facts["mtime"]
    receipt["actual"] = {"file": facts}

    t0 = ctx.time.perf_counter()
    lookup = ctx.latest_file_receipt(facts["path"])
    ctx.mark("receiptLookupMs", t0)
    if not lookup:
        receipt["checks"] = [ctx.check_row(
            "receipt_exists", False, True, False,
            "最近 %d 个 run 里没有该路径的 save/export 回执"
            % max(1, int(lookback_runs)))]
        ctx.raise_verify(
            receipt, "DELIVERY_RECEIPT_MISSING",
            "最近 %d 个 run 没有找到该路径的 save/export 回执；先保存/导出并保留 receipt"
            % max(1, int(lookback_runs)))
    exp = lookup["receipt"]
    receipt["expected"] = {
        "receipt": {k: exp.get(k) for k in ("local_copy", "size", "mtime", "sha256",
                                            "sha256_skipped", "sha256_error") if k in exp},
        "receiptSeq": lookup["seq"],
        "receiptOp": lookup["op"],
        "receiptTime": lookup["t"],
        "receiptRun": lookup.get("run") or "",
    }
    checks = []
    exp_sha = exp.get("sha256")
    sha_ok = isinstance(exp_sha, str) and bool(exp_sha) \
        and exp_sha.strip().lower() == facts["sha256"].lower()
    checks.append(ctx.check_row("sha256_match", sha_ok, exp_sha, facts["sha256"],
                                "" if exp_sha else "回执缺少 sha256，先 save/export hash=true"))
    size_ok = exp.get("size") == facts["size"]
    checks.append(ctx.check_row("size_match", size_ok, exp.get("size"), facts["size"]))
    mtime_ok = exp.get("mtime") == facts["mtime"]
    checks.append(ctx.check_row("mtime_match", mtime_ok, exp.get("mtime"), facts["mtime"]))
    receipt["checks"] = checks
    bad = [row for row in checks if not row["ok"]]
    if bad:
        detail = "；".join("%s(expected=%s actual=%s)%s" % (
            row["id"], row.get("expected"), row.get("actual"),
            (" " + row["detail"]) if row.get("detail") else "") for row in bad)
        ctx.raise_verify(receipt, "DELIVERY_STALE", "盘上文件与回执不一致：%s" % detail)
    ctx.checks = checks
    return facts


def _run_tail_checks(ctx):
    """草图门禁、待审检查与告警结论。"""
    receipt = ctx.receipt
    checks = ctx.checks
    t0 = ctx.time.perf_counter()
    ctx.sketch_gate(ctx.doc, ctx.args, receipt, checks)
    ctx.mark("sketchGateMs", t0)
    t0 = ctx.time.perf_counter()
    ctx.pending_reviews(ctx.args, receipt, checks)
    ctx.mark("pendingReviewsMs", t0)
    if any(row.get("status") == "warn" for row in checks):
        receipt["verdict"] = "warn"


def _check_reopen_guard(ctx, doc_path, facts, opts):
    """校验重开对象、路径一致性与保存状态，返回是否工程图。"""
    receipt = ctx.receipt
    checks = ctx.checks
    ext = ctx.os.path.splitext(facts["path"])[1].lower()
    if ext not in (".sldprt", ".slddrw"):
        ctx.raise_verify(receipt, "BAD_REQUEST", "reopen 只支持零件 .SLDPRT 或工程图 .SLDDRW")
    is_drawing = ext == ".slddrw"
    if not doc_path or ctx.norm_path(doc_path) != ctx.norm_path(facts["path"]):
        ctx.raise_verify(receipt, "BAD_REQUEST",
                         "reopen 只能核验当前打开的文档本身（显式 path 与 doc 路径不一致）")
    try:
        dirty = bool(ctx.sw_com.is_dirty(ctx.doc))
    except Exception:  # noqa: BLE001
        dirty = True
    if dirty:
        detail = ("文档有未保存改动；先 save 再 verify_delivery。"
                  "view/capture 出图已不置脏；此处仍是真实未保存改动，保存后再验")
        checks.append(ctx.check_row("saved_state", False, False, True, detail))
        receipt["checks"] = checks
        receipt["refreshHint"] = "sw_forge_save（op=save）→ 重新 verify_delivery"
        ctx.raise_verify(receipt, "DELIVERY_STALE",
                         "文档有未保存改动，拒绝关闭重开以免丢修改；先 save 再 verify_delivery"
                         "（view/capture 出图不应再把文档置脏，补一次 save 即可）")
    return is_drawing


def _try_reuse_reopen(ctx, facts, is_drawing, opts):
    """命中上次成功 reopen 回执时直接复用并返回；未命中返回 None。"""
    if not opts["reuse"]:
        return None
    receipt = ctx.receipt
    checks = ctx.checks
    t0 = ctx.time.perf_counter()
    prev_verify = ctx.previous_verify_receipt(facts["path"])
    ctx.mark("previousVerifyMs", t0)
    reusable, reuse_reason = ctx.reopen_reuse_decision(prev_verify, facts)
    if not reusable:
        receipt["reopenReuseMiss"] = reuse_reason
        receipt["reopenReuseMissDetail"] = (
            "上次 reopen 回执不可复用（%s），已退回完整关闭重开核验" % reuse_reason)
        return None
    receipt["reopened"] = False
    receipt["reopenSkipped"] = True
    receipt["reopenSkippedReason"] = reuse_reason
    receipt["reopenReuse"] = {
        "verifiedAt": prev_verify.get("verifiedAt") or "",
        "sha256": prev_verify.get("sha256"),
        "size": prev_verify.get("size"),
        "mtime": prev_verify.get("mtime"),
        "verdict": prev_verify.get("verdict"),
        "reopened": True,
        "receiptFile": prev_verify.get("receiptFile") or ctx.verify_receipts_file(),
    }
    if is_drawing and isinstance(prev_verify.get("drawingVerify"), dict):
        dv = dict(prev_verify["drawingVerify"])
        dv["reused"] = True
        receipt["drawingVerify"] = dv
        receipt["reopenReuse"]["drawingVerify"] = {
            "status": dv.get("status"),
            "reviewStatus": dv.get("reviewStatus"),
        }
    checks.append(ctx.check_row(
        "reopen_reused", True, facts["sha256"], prev_verify.get("sha256"),
        "盘上文件哈希/size/mtime 与上次成功 reopen 回执一致，按 reuse_reopen_if_unchanged "
        "复用该回执（上次核验 %s）；本次未重新关闭/重开，要重验几何传 "
        "reuse_reopen_if_unchanged=false"
        % (prev_verify.get("verifiedAt") or "?")))
    receipt["checks"] = checks
    if any(row.get("status") == "warn" for row in checks) \
            or prev_verify.get("verdict") == "warn":
        receipt["verdict"] = "warn"
    return ctx.return_verify(receipt)


def _fail_snapshot_before(ctx, is_drawing, exc):
    """关闭前快照失败时补检查项并按图纸/零件选择错误码抛出。"""
    receipt = ctx.receipt
    checks = ctx.checks
    checks.append(ctx.check_row("snapshot_before", False, True, False, str(exc)))
    receipt["checks"] = checks
    code = "DELIVERY_DRAWING_MISMATCH" if is_drawing else "DELIVERY_REOPEN_FAILED"
    ctx.raise_verify(receipt, code, "关闭前快照失败：%s" % exc)


def _record_before_snapshot(ctx, is_drawing, before):
    """把关闭前快照写入回执并补工程图快照检查项。"""
    receipt = ctx.receipt
    checks = ctx.checks
    if is_drawing:
        receipt["expected"]["drawing"] = before
        if before.get("dimReadError") or before.get("viewReadError"):
            checks.append(ctx.check_row(
                "drawing_snapshot_before", False, True, False,
                "；".join(x for x in (before.get("dimReadError"),
                                      before.get("viewReadError")) if x)))
        else:
            checks.append(ctx.check_row(
                "drawing_snapshot_before", True, True, True,
                "关闭前 %d 条尺寸 / %d 个视图" % (
                    int(before.get("dimensionCount") or 0),
                    int(before.get("viewCount") or 0))))
    else:
        receipt["expected"]["snapshot"] = before


def _reopen_document(ctx, is_drawing, facts):
    """受控关闭当前文档并按盘上路径重开，返回重开文档与 OpenDoc6 状态码。"""
    receipt = ctx.receipt
    checks = ctx.checks
    doc = ctx.doc
    t0 = ctx.time.perf_counter()
    try:
        close_res = ctx.sw_com.close_document(ctx.sw, doc, discard=False)
    except Exception as exc:  # noqa: BLE001
        close_res = {"closed": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    ctx.mark("closeMs", t0)
    ctx.phase("close")
    if not close_res.get("closed"):
        checks.append(ctx.check_row("close_before_reopen", False, True, False,
                                    str(close_res.get("error") or "close_document 未关闭")))
        receipt["checks"] = checks
        ctx.raise_verify(receipt, "DELIVERY_REOPEN_FAILED", "受控关闭目标文档失败")

    t0 = ctx.time.perf_counter()
    try:
        reopened_doc, errs, warns = ctx.sw_com.open_document_by_path(
            ctx.sw, facts["path"],
            ctx.sw_com.SW_DOC_DRAWING if is_drawing else ctx.sw_com.SW_DOC_PART, 1)
    except Exception as exc:  # noqa: BLE001
        checks.append(ctx.check_row("reopen", False, 0, None, str(exc)))
        receipt["checks"] = checks
        ctx.raise_verify(receipt, "DELIVERY_REOPEN_FAILED", "OpenDoc6 重开异常：%s" % exc)
    ctx.mark("openMs", t0)
    ctx.phase("open")
    receipt["reopenErrors"] = errs
    receipt["reopenWarnings"] = warns
    reopen_ok = reopened_doc is not None and int(errs or 0) == 0
    checks.append(ctx.check_row("reopen", reopen_ok, 0, errs,
                                "OpenDoc6 errors=%s warnings=%s" % (errs, warns)))
    if not reopen_ok:
        receipt["checks"] = checks
        ctx.raise_verify(receipt, "DELIVERY_REOPEN_FAILED",
                         "OpenDoc6 重开失败（errors=%s warnings=%s）" % (errs, warns))
    receipt["reopened"] = True
    t0 = ctx.time.perf_counter()
    ctx.sw_com._activate_doc(reopened_doc)
    ctx.mark("activateMs", t0)
    return reopened_doc, errs, warns


def _fail_snapshot_after(ctx, is_drawing, exc):
    """重开后快照失败时补检查项并抛出。"""
    receipt = ctx.receipt
    checks = ctx.checks
    checks.append(ctx.check_row("snapshot_after", False, True, False, str(exc)))
    receipt["checks"] = checks
    code = "DELIVERY_DRAWING_MISMATCH" if is_drawing else "DELIVERY_REOPEN_FAILED"
    ctx.raise_verify(receipt, code, "重开后的快照失败：%s" % exc)


def _record_after_snapshot(ctx, is_drawing, after):
    """把重开后快照写入回执并补工程图快照检查项。"""
    receipt = ctx.receipt
    checks = ctx.checks
    if is_drawing:
        receipt["actual"]["drawing"] = after
        if after.get("dimReadError") or after.get("viewReadError"):
            checks.append(ctx.check_row(
                "drawing_snapshot_after", False, True, False,
                "；".join(x for x in (after.get("dimReadError"),
                                      after.get("viewReadError")) if x)))
        else:
            checks.append(ctx.check_row(
                "drawing_snapshot_after", True, True, True,
                "重开后 %d 条尺寸 / %d 个视图" % (
                    int(after.get("dimensionCount") or 0),
                    int(after.get("viewCount") or 0))))
    else:
        receipt["actual"]["snapshot"] = after


def _drawing_review(ctx, reopened_doc, drawing_opts, checks):
    """运行工程图图面自检并返回摘要与对应检查行。"""
    receipt = ctx.receipt
    t0 = ctx.time.perf_counter()
    try:
        raw_review = ctx.readonly(
            "drawingReview", lambda: ctx.drawing_delivery.run_drawing_review(
                reopened_doc, **(drawing_opts["reviewKwargs"] or {})))
        summary = ctx.drawing_delivery.summarize_review(
            raw_review, limit=drawing_opts["reviewLimit"])
    except Exception as exc:  # noqa: BLE001
        summary = {
            "performed": True,
            "schema": ctx.drawing_delivery.SCHEMA + ".review",
            "status": "fail",
            "passed": False,
            "errors": 1,
            "warnings": 0,
            "infos": 0,
            "error": "%s: %s" % (type(exc).__name__, exc),
            "issueCodes": ["DRAWING_REVIEW_FAILED"],
            "issues": [],
            "issueCount": 1,
        }
    ctx.mark("drawingReviewMs", t0)
    receipt["drawingReview"] = summary
    if summary.get("error"):
        checks.append(ctx.check_row(
            "drawing_review", False, "pass", "error",
            str(summary.get("error")), status="fail"))
        return summary
    r_errors = int(summary.get("errors") or 0)
    r_warnings = int(summary.get("warnings") or 0)
    if r_errors:
        r_status = "fail"
    elif r_warnings or summary.get("status") == "warn":
        r_status = "warn"
    else:
        r_status = "pass"
    r_detail = "drawing_review status=%s errors=%s warnings=%s partial=%s" % (
        summary.get("status"), r_errors, r_warnings, summary.get("partial"))
    if summary.get("issueCodes"):
        r_detail += "；codes=" + ",".join(summary["issueCodes"][:10])
    checks.append(ctx.check_row(
        "drawing_review", r_errors == 0, 0, r_errors, r_detail, status=r_status))
    return summary


def _compare_after(ctx, is_drawing, before, after, reopened_doc, opts, warns):
    """比对重开前后快照；工程图追加图面自检。"""
    receipt = ctx.receipt
    checks = ctx.checks
    drawing_opts = opts["drawing_opts"]
    t0 = ctx.time.perf_counter()
    drawing_compare = None
    drawing_review_summary = None
    if is_drawing:
        drawing_compare = ctx.drawing_delivery.compare_snapshots(
            before, after,
            value_tol_mm=drawing_opts["valueTolMm"],
            pos_tol_mm=drawing_opts["posTolMm"])
        receipt["drawingCompare"] = drawing_compare
        checks.extend(drawing_compare.get("checks") or [])
        if drawing_opts["reviewEnabled"]:
            drawing_review_summary = _drawing_review(ctx, reopened_doc, drawing_opts, checks)
        else:
            receipt["drawingReview"] = {
                "performed": False, "status": "skipped",
                "reason": "drawingReview=false，跳过图面自检；交付审计不接受此回执",
            }
            checks.append(ctx.check_row(
                "drawing_review", True, "pass", "skipped",
                "drawingReview=false，跳过图面自检；交付审计不接受此回执",
                status="warn"))
    else:
        checks.extend(ctx.compare_snapshots(before, after, opts["rel_tol"], opts["bbox_tol"]))
    ctx.mark("compareMs", t0)
    if int(warns or 0) != 0:
        checks.append(ctx.check_row("reopen_warnings", True, 0, warns,
                                    "OpenDoc6 返回非零警告码", status="warn"))
    receipt["checks"] = checks
    return drawing_compare, drawing_review_summary


def _summarize_drawing_verify(ctx, before, after, opts, drawing_compare, review_summary):
    """写回工程图交付核验摘要 drawingVerify。"""
    receipt = ctx.receipt
    checks = ctx.checks
    drawing_opts = opts["drawing_opts"]

    def _ck_ok(check_id):
        row = next((r for r in checks if r.get("id") == check_id), None)
        return bool(row and row.get("ok"))

    drawing_checks = [
        r for r in checks
        if str(r.get("id") or "").startswith("drawing_")
        or r.get("id") in ("snapshot_before", "snapshot_after")
    ]
    review_performed = bool(
        drawing_opts["reviewEnabled"]
        and isinstance(review_summary, dict)
        and review_summary.get("performed"))
    dv_failed = any(not r.get("ok") for r in drawing_checks) \
        or (isinstance(drawing_compare, dict) and not drawing_compare.get("passed"))
    dv_warn = any(r.get("status") == "warn" for r in drawing_checks)
    dv_status = "fail" if dv_failed else ("warn" if dv_warn else "pass")
    receipt["drawingVerify"] = {
        "schema": ctx.drawing_delivery.SCHEMA,
        "performed": True,
        "status": dv_status,
        "dimensionCountBefore": before.get("dimensionCount"),
        "dimensionCountAfter": after.get("dimensionCount"),
        "dimensionTextsMatch": _ck_ok("drawing_dimension_text_match"),
        "dimensionValuesMatch": _ck_ok("drawing_dimension_value_match"),
        "dimensionPositionsMatch": _ck_ok("drawing_dimension_position_match"),
        "rawTokenCount": len((drawing_compare or {}).get("rawTokenIssues") or []),
        "viewsMatch": _ck_ok("drawing_views_match"),
        "reviewPerformed": review_performed,
        "reviewStatus": (review_summary or {}).get("status"),
        "reviewErrors": (review_summary or {}).get("errors"),
        "reviewWarnings": (review_summary or {}).get("warnings"),
        "reviewPartial": bool((review_summary or {}).get("partial")),
    }


def _restore_open_state(ctx, opts, facts, reopened_doc, prev_path):
    """恢复打开状态：按 keep_open 保留/关闭重开文档，并切回原活动文档。"""
    receipt = ctx.receipt
    t0 = ctx.time.perf_counter()
    try:
        if opts["keep_open"]:
            ctx.sw_com.focus_doc(ctx.sw, facts["path"])
            receipt["keptOpen"] = True
        else:
            closed_after = ctx.sw_com.close_document(ctx.sw, reopened_doc, discard=False)
            receipt["closedAfterVerify"] = bool(closed_after.get("closed"))
            receipt["keptOpen"] = False
        if prev_path and ctx.norm_path(prev_path) != ctx.norm_path(facts["path"]) \
                and ctx.os.path.isfile(prev_path):
            ctx.sw_com.focus_doc(ctx.sw, prev_path)
            receipt["activeRestored"] = True
    except Exception as exc:  # noqa: BLE001
        receipt["restoreWarning"] = "%s: %s" % (type(exc).__name__, exc)
    ctx.mark("restoreMs", t0)


def _finish_verify(ctx, is_drawing):
    """汇总结论：未通过按图纸/零件选择错误码抛出，通过则返回回执。"""
    receipt = ctx.receipt
    checks = ctx.checks
    if any(row.get("status") == "warn" for row in checks):
        receipt["verdict"] = "warn"
    failed = [row for row in checks if not row["ok"]]
    if failed:
        detail = "；".join("%s(%s)" % (row["id"], row.get("detail") or
                                      "expected=%s actual=%s" % (row.get("expected"), row.get("actual")))
                           for row in failed)
        if is_drawing:
            ctx.raise_verify(receipt, "DELIVERY_DRAWING_MISMATCH",
                             "工程图重开核验未通过：%s" % detail)
        ctx.raise_verify(receipt, "DELIVERY_GEOMETRY_MISMATCH", "重开核验未通过：%s" % detail)
    receipt["ok"] = True
    ctx.phase("done")
    return ctx.return_verify(receipt)


def run(args, *,
        _RECEIPT_LOOKBACK_RUNS, _check_diag_color, _check_hole_acceptance,
        _check_pending_reviews, _check_row, _check_sketch_gate, _check_tree_hygiene,
        _compare_snapshots, _disk_facts, _drawing_verify_options, _expand, _is_drawing_path,
        _latest_file_receipt, _norm_path, _previous_verify_receipt, _raise_verify,
        _reopen_reuse_decision, _return_verify, _sw, _take_snapshot, _verify_ms_since,
        _verify_receipts_file, drawing_delivery, os, sw_com, sys, time,):
    """verify_delivery 主体；依赖由 ops_delivery.py 入口注入以保持测试接缝。"""
    args = args or {}
    doc_ref = str(args.get("doc") or "").strip()
    if not doc_ref:
        raise sw_com.SwError("BAD_REQUEST：verify_delivery 必须给 doc（文档标题或全路径）")
    started = time.perf_counter()
    opts = _parse_options(args, sw_com=sw_com, drawing_verify_options=_drawing_verify_options)

    focus_t = time.perf_counter()
    sw = _sw(args)
    doc = sw_com.focus_doc(sw, doc_ref)
    title = sw_com.doc_title(doc) or ""
    doc_path = sw_com.doc_path(doc) or ""
    explicit = str(args.get("path") or "").strip()
    target_path = _expand(explicit) if explicit else (os.path.abspath(doc_path) if doc_path else "")
    receipt, timing, batch_report = _new_receipt(
        args, target_path, title, doc_path, opts, started, focus_t,
        os=os, time=time, verify_ms_since=_verify_ms_since)
    ctx = _VerifyCtx(
        args, sw, doc, receipt, timing, batch_report, started,
        os=os, sys=sys, time=time, sw_com=sw_com, drawing_delivery=drawing_delivery,
        _check_diag_color=_check_diag_color,
        _check_hole_acceptance=_check_hole_acceptance,
        _check_pending_reviews=_check_pending_reviews,
        _check_row=_check_row,
        _check_sketch_gate=_check_sketch_gate,
        _check_tree_hygiene=_check_tree_hygiene,
        _compare_snapshots=_compare_snapshots,
        _disk_facts=_disk_facts,
        _is_drawing_path=_is_drawing_path,
        _norm_path=_norm_path,
        _previous_verify_receipt=_previous_verify_receipt,
        _raise_verify=_raise_verify,
        _reopen_reuse_decision=_reopen_reuse_decision,
        _return_verify=_return_verify,
        _take_snapshot=_take_snapshot,
        _verify_ms_since=_verify_ms_since)
    ctx.latest_file_receipt = _latest_file_receipt
    ctx.verify_receipts_file = _verify_receipts_file

    def _run_readonly(phase_name, fn):
        # verify 本体在 _COM_BATCH_SKIP，但只读扫描段必须显式包 command_batch；
        # 回包 commandBatch 记录每段是否真正进了批量，fallback=true 时看 skipped[].reason
        #（最常见 com_in_progress：SW 被别的命令/对话框占着，批量原样跳过）。
        state = {}
        batch_report["attempted"] += 1
        try:
            with sw_com.command_batch(sw, op="verify_delivery", status=state):
                return fn()
        finally:
            if state.get("entered"):
                batch_report["entered"] += 1
                if state.get("mode") == "nested":
                    batch_report["nested"] += 1
            else:
                reason = state.get("reason") or "unknown"
                batch_report["fallback"] = True
                batch_report["skipped"].append({"phase": phase_name, "reason": reason})
                try:
                    print("[verify_delivery] batch=fallback phase=%s reason=%s"
                          % (phase_name, reason), file=sys.stderr, flush=True)
                except Exception:  # noqa: BLE001
                    pass

    ctx.readonly = _run_readonly
    ctx.phase("focused")
    facts = _check_file_and_receipt(ctx, target_path, _RECEIPT_LOOKBACK_RUNS)
    checks = ctx.checks
    allow_color_override = bool(args.get("allow_color_override"))

    # 诊断着色门禁（条 13）：带诊断色/材质覆盖默认拒绝交付；reopen 前先在当前文档查一次，
    # reopen 后再对盘上重开的文档查一次，防止清理后没保存导致盘上仍带色。
    # verify 在 _COM_BATCH_SKIP（close/open 文档生命周期不能包批量），但只读扫描段
    # 不在 command_batch 内时，SW 每次 COM 调用都要走 UI/刷新路径：112 面件实测
    # memoryDiag 15–17s、treeHygiene 8–11s、snapshot 12–16s。只把只读阶段包进
    # command_batch 后各降到 <1s；close/open 仍在批量外单独执行，失败照常恢复标志。
    ctx.phase("memoryDiag:start")
    t0 = time.perf_counter()
    _run_readonly("memoryDiag", lambda: ctx.diag_color(
        doc, receipt, checks, "memory", allow_color_override))
    ctx.mark("memoryDiagMs", t0)
    ctx.phase("memoryDiag")
    t0 = time.perf_counter()
    ctx.hole_acceptance(doc, args, receipt, checks)
    ctx.mark("holeAcceptanceMs", t0)
    t0 = time.perf_counter()
    _run_readonly("treeHygiene", lambda: ctx.tree_hygiene(doc, args, receipt, checks))
    ctx.mark("treeHygieneMs", t0)
    ctx.phase("treeHygiene")
    _run_tail_checks(ctx)

    if not opts["reopen"]:
        if ctx.is_drawing_path(facts["path"]):
            receipt["drawingVerify"] = {
                "schema": drawing_delivery.SCHEMA,
                "performed": False,
                "reason": "reopen=false；工程图交付审计要求 verify_delivery reopen=true",
            }
        return _return_verify(receipt)

    is_drawing = _check_reopen_guard(ctx, doc_path, facts, opts)
    reused = _try_reuse_reopen(ctx, facts, is_drawing, opts)
    if reused is not None:
        return reused

    prev_doc = sw_com.active_doc_or_none(sw)
    prev_path = ""
    try:
        prev_path = sw_com.doc_path(prev_doc) if prev_doc is not None else ""
    except Exception:  # noqa: BLE001
        prev_path = ""
    ctx.phase("snapshotBefore:start")
    t0 = time.perf_counter()
    try:
        if is_drawing:
            before = _run_readonly(
                "snapshotBefore", lambda: drawing_delivery.take_snapshot(doc))
        else:
            before = _run_readonly("snapshotBefore", lambda: ctx.take_snapshot(
                sw, doc_path, doc, opts["diag_arg"]))
    except Exception as exc:  # noqa: BLE001
        _fail_snapshot_before(ctx, is_drawing, exc)
    ctx.mark("snapshotBeforeMs", t0)
    ctx.phase("snapshotBefore")
    _record_before_snapshot(ctx, is_drawing, before)

    reopened_doc, _errs, warns = _reopen_document(ctx, is_drawing, facts)
    ctx.phase("snapshotAfter:start")
    t0 = time.perf_counter()
    try:
        if is_drawing:
            after = _run_readonly(
                "snapshotAfter", lambda: drawing_delivery.take_snapshot(reopened_doc))
        else:
            after = _run_readonly("snapshotAfter", lambda: ctx.take_snapshot(
                sw, facts["path"], reopened_doc, opts["diag_arg"]))
    except Exception as exc:  # noqa: BLE001
        _fail_snapshot_after(ctx, is_drawing, exc)
    ctx.mark("snapshotAfterMs", t0)
    ctx.phase("snapshotAfter")
    _record_after_snapshot(ctx, is_drawing, after)

    drawing_compare, review_summary = _compare_after(
        ctx, is_drawing, before, after, reopened_doc, opts, warns)
    t0 = time.perf_counter()
    _run_readonly("afterDiag", lambda: ctx.diag_color(
        reopened_doc, receipt, checks, "after_reopen", allow_color_override))
    ctx.mark("afterDiagMs", t0)
    ctx.phase("afterDiag")

    if is_drawing:
        _summarize_drawing_verify(ctx, before, after, opts, drawing_compare, review_summary)
    _restore_open_state(ctx, opts, facts, reopened_doc, prev_path)
    return _finish_verify(ctx, is_drawing)
