# -*- coding: utf-8 -*-
"""工程图交付重开核验离线回归（verify_delivery .SLDDRW 分支 + delivery_audit）。

不连接 SolidWorks，用假 COM 文档 / 假快照验证：
1. 重开前后尺寸快照比对：文字/数值/位置变化、尺寸增删、视图变化、<MOD-...> 残留；
2. verify_delivery(reopen=true) 对 .SLDDRW 走关闭→OpenDoc6(SW_DOC_DRAWING)→重开快照对比
   →drawing_review→drawingVerify 回执；文字/位置漂移报 DELIVERY_DRAWING_MISMATCH；
3. delivery_audit fresh_verify 对 .SLDDRW 要求 reopen 回执 + drawingVerify + drawing_review；
4. reuse_reopen_if_unchanged 对没有 drawingVerify 的旧工程图回执拒绝复用。

    python.exe scripts\\regression_verify_drawing_reopen.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
DRAWING_PY = ROOT / "packages" / "drawing" / "py"
for _p in (str(CORE_PY), str(DRAWING_PY)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import drawing_delivery as dd  # noqa: E402
import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402
import recorder  # noqa: E402
import sw_com  # noqa: E402
from forge_fakes import expect  # noqa: E402 统一断言（scripts/ 在 sys.path[0]）


def _snap(dims, views=None):
    views = views if views is not None else [{
        "name": "Sheet1", "kind": "sheet", "positionMm": [0, 0, 0],
        "outlineMm": [0, 0, 420, 297], "scale": 1.0,
    }]
    return {"schema": dd.SCHEMA + ".snapshot", "dimensionCount": len(dims),
            "dimensions": dims, "viewCount": len(views), "views": views}


def _dim(name, value=60.0, all_text="Ø60", prefix="", suffix="", pos=(100.0, 80.0)):
    return {"name": name, "valueMm": value, "dimType": "linear",
            "textAll": all_text, "text": all_text, "prefix": prefix, "suffix": suffix,
            "texts": [x for x in (prefix, all_text, suffix) if x],
            "rawTokens": [], "textMm": list(pos)}


def test_drawing_review_loader():
    mod = dd._load_drawing_review()
    expect(callable(getattr(mod, "review_drawing", None)), "应能加载 drawing_review.review_drawing")
    summary = dd.summarize_review(_review_ok())
    expect(summary.get("performed") and summary.get("status") == "pass", summary)
    expect(summary.get("errors") == 0 and summary.get("warnings") == 0, summary)
    expect(summary.get("checks", {}).get("dimensionText", {}).get("status") == "pass", summary)


def test_recorder_keeps_drawing_verify_summary():
    """run 日志摘要必须保留 drawingVerify，否则 delivery_audit fresh_verify 永远判缺回执。"""
    dv = {
        "schema": dd.SCHEMA, "performed": True, "status": "pass",
        "dimensionCountBefore": 12, "dimensionCountAfter": 12,
        "dimensionTextsMatch": True, "dimensionValuesMatch": True,
        "dimensionPositionsMatch": True, "rawTokenCount": 0, "viewsMatch": True,
        "reviewPerformed": True, "reviewStatus": "pass",
        "reviewErrors": 0, "reviewWarnings": 0, "reviewPartial": False,
    }
    brief = recorder._brief_result("verify_delivery", {
        "ok": True,
        "data": {
            "path": "T42_draw_reopen_01.SLDDRW", "sha256": "abc", "size": 1,
            "mtime": 1, "reopened": True, "verdict": "pass",
            "reopenSkipped": False,
            "reopenReuse": {"reopened": True, "verdict": "pass"},
            "drawingVerify": dv,
            "checks": [{"id": "drawing_review", "ok": True, "status": "pass"}],
        },
    })
    expect(isinstance(brief.get("drawingVerify"), dict), brief)
    expect(brief["drawingVerify"].get("reviewPerformed") is True, brief)
    expect(brief["drawingVerify"].get("status") == "pass", brief)
    expect(brief.get("reopenReuse", {}).get("reopened") is True, brief)
    ok, detail = ops_delivery._drawing_verify_receipt_ok(brief)
    expect(ok, "录制摘要应可直接通过工程图重开复核判据：%s" % detail)


def test_compare_snapshots():
    base = _snap([_dim("RD5"), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    same = _snap([_dim("RD5"), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    res = dd.compare_snapshots(base, same)
    expect(res["passed"], "完全一致应通过：%r" % (res["checks"],))

    # 文字被 SW 改回 raw token / 前缀丢失
    bad = _snap([_dim("RD5", all_text="Ø<MOD-DIAM>"), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    res = dd.compare_snapshots(base, bad)
    expect(not res["passed"], "文字漂移应失败")
    ids = {c["id"]: c for c in res["checks"]}
    expect(not ids["drawing_dimension_text_match"]["ok"], "应报文字不一致")
    expect(not ids["drawing_dimension_raw_tokens_absent"]["ok"], "应报 raw token 残留")
    expect(any("<MOD-DIAM>" in x["tokens"] for x in res["rawTokenIssues"]), res["rawTokenIssues"])

    # 文字丢失
    lost = _snap([_dim("RD5", all_text="60"), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    expect(not dd.compare_snapshots(base, lost)["passed"], "文字丢失应失败")

    # 位置漂移
    moved = _snap([_dim("RD5", pos=(100.05, 80.0)), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    res = dd.compare_snapshots(base, moved, pos_tol_mm=0.01)
    expect(not res["passed"], "位置漂移应失败")
    expect(any(x["name"] == "RD5" for x in res["positionMismatches"]), res["positionMismatches"])

    # 数值变化
    val = _snap([_dim("RD5", value=60.5), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    res = dd.compare_snapshots(base, val)
    expect(not res["passed"] and res["valueMismatches"], "数值变化应失败")

    # 尺寸丢失
    missing = _snap([_dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    res = dd.compare_snapshots(base, missing)
    expect(not res["passed"] and res["missingDimensions"] == ["RD5"], res)

    # 视图丢失
    view_lost = _snap([_dim("RD5"), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))],
                      views=[])
    expect(not dd.compare_snapshots(base, view_lost)["passed"], "视图丢失应失败")


def _install_verify_fakes(tmpdir, path, snapshots, review_report):
    saved = {
        "_sw": ops_delivery._sw,
        "focus_doc": sw_com.focus_doc,
        "doc_title": sw_com.doc_title,
        "doc_path": sw_com.doc_path,
        "is_dirty": sw_com.is_dirty,
        "command_batch": sw_com.command_batch,
        "_latest_file_receipt": ops_delivery._latest_file_receipt,
        "_check_diag_color": ops_delivery._check_diag_color,
        "close_document": sw_com.close_document,
        "open_document_by_path": sw_com.open_document_by_path,
        "_activate_doc": sw_com._activate_doc,
        "take_snapshot": dd.take_snapshot,
        "run_drawing_review": dd.run_drawing_review,
        "env": os.environ.get("SW_FORGE_VERIFY_RECEIPTS"),
    }
    os.environ["SW_FORGE_VERIFY_RECEIPTS"] = os.path.join(tmpdir, "verify-receipts.json")
    fake_sw = object()
    fake_doc = object()
    reopened_doc = object()
    state = {"open_type": None, "snap_idx": 0, "closed": False}

    class _NullBatch:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_batch(sw, **kw):
        st = kw.get("status")
        if isinstance(st, dict):
            st.update(entered=True, mode="acquired", reason="", occupied=False)
        return _NullBatch()

    def fake_lookup(want):
        cur = ops_delivery._disk_facts(path)
        return {
            "seq": 7, "op": "save", "t": "2026-12-30 12:00:00", "run": "r1",
            "receipt": {"local_copy": path, "size": cur["size"],
                        "mtime": cur["mtime"], "sha256": cur["sha256"]},
        }

    def fake_snapshot(doc):
        idx = state["snap_idx"]
        state["snap_idx"] += 1
        return snapshots[min(idx, len(snapshots) - 1)]

    def fake_close(sw, doc, discard=False):
        state["closed"] = True
        return {"closed": True}

    def fake_open(sw, p, doc_type, silent):
        state["open_type"] = doc_type
        return reopened_doc, 0, 0

    ops_delivery._sw = lambda args: fake_sw
    sw_com.focus_doc = lambda sw, ref: fake_doc
    sw_com.doc_title = lambda doc: os.path.basename(path)
    sw_com.doc_path = lambda doc: path
    sw_com.is_dirty = lambda doc: False
    sw_com.command_batch = fake_batch
    ops_delivery._latest_file_receipt = fake_lookup
    ops_delivery._check_diag_color = lambda doc, receipt, checks, phase, allow: checks.append(
        ops_delivery._check_row("diag_color_clean", True, 0, 0, "phase=%s" % phase))
    sw_com.close_document = fake_close
    sw_com.open_document_by_path = fake_open
    sw_com._activate_doc = lambda doc: None
    dd.take_snapshot = fake_snapshot
    dd.run_drawing_review = lambda drw, **kwargs: review_report
    return saved, state


def _restore_fakes(saved):
    ops_delivery._sw = saved["_sw"]
    sw_com.focus_doc = saved["focus_doc"]
    sw_com.doc_title = saved["doc_title"]
    sw_com.doc_path = saved["doc_path"]
    sw_com.is_dirty = saved["is_dirty"]
    sw_com.command_batch = saved["command_batch"]
    ops_delivery._latest_file_receipt = saved["_latest_file_receipt"]
    ops_delivery._check_diag_color = saved["_check_diag_color"]
    sw_com.close_document = saved["close_document"]
    sw_com.open_document_by_path = saved["open_document_by_path"]
    sw_com._activate_doc = saved["_activate_doc"]
    dd.take_snapshot = saved["take_snapshot"]
    dd.run_drawing_review = saved["run_drawing_review"]
    if saved["env"] is None:
        os.environ.pop("SW_FORGE_VERIFY_RECEIPTS", None)
    else:
        os.environ["SW_FORGE_VERIFY_RECEIPTS"] = saved["env"]


def _review_ok():
    return {
        "summary": {"status": "pass", "errors": 0, "warnings": 0, "infos": 0,
                    "views": 2, "dimensions": 2, "partial": False,
                    "skippedPhases": []},
        "checks": {
            "viewBounds": {"status": "pass"},
            "dimensionText": {"status": "pass", "count": 2},
            "rawTokens": {"status": "pass"},
        },
        "issues": [],
    }


def test_verify_delivery_drawing_success_and_failure():
    tmpdir = tempfile.mkdtemp(prefix="swforge-drawing-reopen-")
    path = os.path.join(tmpdir, "油泵盖.SLDDRW")
    with open(path, "wb") as fh:
        fh.write(b"fake-slddrw-bytes")
    before = _snap([_dim("RD5"), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    after_same = _snap([_dim("RD5"), _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    saved, state = _install_verify_fakes(tmpdir, path, [before, after_same], _review_ok())
    try:
        res = ops_delivery.verify_delivery({"doc": "油泵盖.SLDDRW", "reopen": True})
        expect(res.get("reopened") is True, "工程图应标记 reopened=true")
        expect(state["open_type"] == sw_com.SW_DOC_DRAWING, "OpenDoc6 类型应为 SW_DOC_DRAWING")
        dv = res.get("drawingVerify") or {}
        expect(dv.get("performed") and dv.get("reviewPerformed"), dv)
        expect(dv.get("status") == "pass", dv)
        expect(dv.get("dimensionTextsMatch") and dv.get("dimensionPositionsMatch"), dv)
        expect((res.get("drawingReview") or {}).get("status") == "pass", res.get("drawingReview"))
        ids = {c.get("id") for c in res.get("checks", [])}
        for cid in ("drawing_dimension_text_match", "drawing_dimension_position_match",
                    "drawing_dimension_raw_tokens_absent", "drawing_review"):
            expect(cid in ids, "缺少检查项 %s: %r" % (cid, ids))
    finally:
        _restore_fakes(saved)

    # 重开后被 SW 拼回 raw token => 必须 fail 并返回 DELIVERY_DRAWING_MISMATCH
    tmpdir2 = tempfile.mkdtemp(prefix="swforge-drawing-reopen-fail-")
    path2 = os.path.join(tmpdir2, "油泵盖_bad.SLDDRW")
    with open(path2, "wb") as fh:
        fh.write(b"fake-slddrw-bytes-2")
    bad_after = _snap([_dim("RD5", all_text="Ø<MOD-DIAM>"),
                       _dim("RD7", 20.0, "Ø20H7", pos=(150.0, 60.0))])
    saved2, state2 = _install_verify_fakes(tmpdir2, path2, [before, bad_after], _review_ok())
    try:
        err = None
        data = None
        try:
            ops_delivery.verify_delivery({"doc": "油泵盖_bad.SLDDRW", "reopen": True})
        except sw_com.SwError as exc:
            err = str(exc)
            data = getattr(exc, "data", None)
        expect(err and "DELIVERY_DRAWING_MISMATCH" in err, "应报 DELIVERY_DRAWING_MISMATCH: %r" % err)
        expect(data and data.get("verdict") == "fail", data)
        dv = (data or {}).get("drawingVerify") or {}
        expect(dv.get("status") == "fail", dv)
        expect(dv.get("dimensionTextsMatch") is False, dv)
        expect(dv.get("rawTokenCount", 0) >= 1, dv)
        expect(state2["open_type"] == sw_com.SW_DOC_DRAWING, "失败路径也应走工程图重开")
    finally:
        _restore_fakes(saved2)


def _audit_records(doc, verify_res):
    sha = "a" * 64
    return [
        {"kind": "session", "seq": 1, "t": "2026-12-30 12:00:00"},
        {"kind": "op", "seq": 2, "t": "2026-12-30 12:00:01", "op": "save", "ok": True,
         "code": "", "args": {"doc": doc}, "doc": {"title": os.path.basename(doc), "path": doc,
         "dirty": False, "solids": 0},
         "res": {"path": doc, "bytes": 10, "receipt": {
             "local_copy": doc, "size": 10, "mtime": 1, "sha256": sha}}},
        {"kind": "op", "seq": 3, "t": "2026-12-30 12:00:02", "op": "verify_delivery", "ok": True,
         "code": "", "args": {"doc": doc, "reopen": True},
         "doc": {"title": os.path.basename(doc), "path": doc, "dirty": False, "solids": 0},
         "res": dict({"path": doc, "sha256": sha, "size": 10, "mtime": 1,
                      "verdict": "pass"}, **verify_res)},
    ]


def _run_audit(records, doc):
    saved = (ops_delivery.recorder.runs, ops_delivery.recorder.read, ops_delivery._disk_facts)
    try:
        ops_delivery.recorder.runs = lambda limit=1: [{"run": "fake-run"}]
        ops_delivery.recorder.read = lambda run="": {"run": "fake-run", "records": records}
        ops_delivery._disk_facts = lambda path: {
            "path": path, "size": 10, "mtime": 1, "sha256": "a" * 64}
        return ops_delivery.delivery_audit({"action": "audit", "doc": doc})
    finally:
        ops_delivery.recorder.runs, ops_delivery.recorder.read, ops_delivery._disk_facts = saved


def test_audit_requires_drawing_reopen_receipt():
    doc = r"C:\tmp\drawing_audit.SLDDRW"
    # 1) reopen=false（回执即使 verdict=pass 也不够）
    res = _run_audit(_audit_records(doc, {"reopened": False,
                       "drawingVerify": {"performed": False, "reason": "reopen=false"}}), doc)
    check = next(c for c in res["checks"] if c["id"] == "fresh_verify")
    expect(check["ok"] is False and check["status"] == "stale", check)
    expect("工程图" in check["detail"], check)
    expect("DELIVERY_STALE" in {b["code"] for b in res["blockers"]}, res["blockers"])

    # 2) reopened=true 但缺 drawingVerify（旧回执/伪造回执）仍拦
    res = _run_audit(_audit_records(doc, {"reopened": True}), doc)
    check = next(c for c in res["checks"] if c["id"] == "fresh_verify")
    expect(check["ok"] is False and "drawingVerify" in check["detail"], check)

    # 3) 有 drawingVerify 但 review 未执行仍拦
    res = _run_audit(_audit_records(doc, {
        "reopened": True,
        "drawingVerify": {"performed": True, "reviewPerformed": False, "status": "pass"},
    }), doc)
    check = next(c for c in res["checks"] if c["id"] == "fresh_verify")
    expect(check["ok"] is False and "drawing_review" in check["detail"], check)

    # 4) 完整回执通过 fresh_verify
    res = _run_audit(_audit_records(doc, {
        "reopened": True,
        "drawingVerify": {"performed": True, "reviewPerformed": True, "status": "pass",
                          "reviewStatus": "pass", "dimensionTextsMatch": True},
    }), doc)
    check = next(c for c in res["checks"] if c["id"] == "fresh_verify")
    expect(check["ok"] is True and check["status"] == "fresh", check)
    expect("工程图已关闭重开并复核尺寸文字" in check["detail"], check)
    expect("DELIVERY_STALE" not in {b["code"] for b in res["blockers"]}, res["blockers"])


def test_reuse_decision_drawing_requires_drawing_verify():
    facts = {"path": r"C:\tmp\a.SLDDRW", "sha256": "a" * 64, "size": 100, "mtime": 200}
    good = {
        "reopened": True, "ok": True, "verdict": "pass", "sha256": "a" * 64,
        "size": 100, "mtime": 200, "path": facts["path"], "verifiedAt": "2026-12-30 12:00:00",
        "drawingVerify": {"performed": True, "reviewPerformed": True, "status": "pass"},
    }
    expect(ops_delivery._reopen_reuse_decision(good, facts) == (True, "hash_unchanged"),
           "完整工程图回执应可复用")
    bad = dict(good)
    bad.pop("drawingVerify")
    expect(ops_delivery._reopen_reuse_decision(bad, facts)[1] == "previous_drawing_verify_missing",
           "缺 drawingVerify 的工程图回执不可复用")
    bad2 = dict(good, drawingVerify={"performed": True, "reviewPerformed": False, "status": "pass"})
    expect(ops_delivery._reopen_reuse_decision(bad2, facts)[1] == "previous_drawing_verify_not_ok",
           "review 未执行的工程图回执不可复用")


def main():
    test_compare_snapshots()
    test_drawing_review_loader()
    test_recorder_keeps_drawing_verify_summary()
    test_verify_delivery_drawing_success_and_failure()
    test_audit_requires_drawing_reopen_receipt()
    test_reuse_decision_drawing_requires_drawing_verify()
    print("PASS regression_verify_drawing_reopen (快照比对 / 工程图重开 / drawing_review 加载 / 审计门禁 / 同哈希复用)")


if __name__ == "__main__":
    main()