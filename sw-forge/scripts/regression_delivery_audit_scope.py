# -*- coding: utf-8 -*-
"""delivery_audit 并发误报隔离离线回归（T32，不连 SolidWorks）。

覆盖共享 run 流水混入其他文档/并发会话操作时的误报隔离：
  1. 其他文档或旧日志无归属失败不计入目标文档 blockers/warnings
  2. 目标文档自身失败重试成功按 targetDocKey 正确消解（裸文件名与全路径同键）
  3. 其他文档的真实失败单列可查，指定其 doc 审计时仍能检出
  4. diag_tint 按文档隔离，其他文档未清色不阻断本件
  5. 指定 doc 在本 run 无记录时明确报 AUDIT_SCOPE_NOT_FOUND
  6. recorder 失败行保留目标文档键；成功行优先 args.doc，不被活动文档快照带偏

    python.exe scripts\\regression_delivery_audit_scope.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402
import recorder  # noqa: E402

DOC_A = r"C:\tmp\audit_scope_a.SLDPRT"
DOC_B = r"C:\tmp\audit_scope_b.SLDPRT"
KEY_A = "name:audit_scope_a.sldprt"
KEY_B = "name:audit_scope_b.sldprt"
SHA = "a" * 64


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def op_row(seq, op, ok=True, res=None, code="", doc=DOC_A, target_key=None,
           with_doc=True, with_args_doc=True, doc_facts=None):
    args = {}
    if doc is not None and with_args_doc:
        args["doc"] = doc
    row = {
        "kind": "op",
        "seq": seq,
        "t": "2026-12-26 04:00:%02d" % seq,
        "op": op,
        "ok": ok,
        "code": code,
        "args": args,
        "res": res or {},
    }
    if with_doc and doc is not None:
        row["doc"] = doc_facts if doc_facts is not None else {
            "title": str(doc).replace("\\", "/").split("/")[-1],
            "path": doc, "dirty": False, "solids": 1,
        }
    if target_key:
        row["targetDocKey"] = target_key
    return row


def verify_ok(seq, doc=DOC_A):
    return op_row(seq, "verify_delivery", res={
        "path": doc, "sha256": SHA, "size": 10, "mtime": 1,
        "verdict": "pass", "reopened": True,
    }, doc=doc)


def run_audit(records, doc=""):
    orig_runs, orig_read, orig_disk = (
        ops_delivery.recorder.runs, ops_delivery.recorder.read, ops_delivery._disk_facts)
    try:
        ops_delivery.recorder.runs = lambda limit=1: [{"run": "fake-run"}]
        ops_delivery.recorder.read = lambda run="": {"run": "fake-run", "records": records}
        ops_delivery._disk_facts = lambda path: {
            "path": path, "size": 10, "mtime": 1, "sha256": SHA,
        }
        args = {"action": "audit"}
        if doc:
            args["doc"] = doc
        return ops_delivery.delivery_audit(args)
    finally:
        ops_delivery.recorder.runs = orig_runs
        ops_delivery.recorder.read = orig_read
        ops_delivery._disk_facts = orig_disk


def by_code(items):
    return {str(x.get("code")) for x in items or []}


def test_cross_doc_and_unattributed_failures_isolated():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}, target_key=KEY_A),
        op_row(3, "save", res={"path": DOC_A, "bytes": 10,
                               "receipt": {"sha256": SHA, "size": 10, "mtime": 1}}, target_key=KEY_A),
        verify_ok(4),
        # 旧日志/无目标无快照的并发失败：只能归为 unattributed
        op_row(5, "drawing_dimension", ok=False, code="VIEW_NOT_FOUND",
               doc=None, with_doc=False),
        # 明确属于另一文档的失败：归 external
        op_row(6, "drawing_dimension", ok=False, code="VIEW_NOT_FOUND",
               doc=DOC_B, with_doc=False),
        # 本件 view 被环境占用：归 environmentBusy，不算几何失败
        op_row(7, "view", ok=False, code="SW_BUSY", doc=DOC_A,
               with_doc=False, target_key=KEY_A),
    ]
    res = run_audit(records, doc="audit_scope_a.SLDPRT")
    expect(res["scope"]["docKey"] == KEY_A, "应命中目标文档归属键")
    expect(res["scope"]["excludedOps"] == 2, "另外两条画图失败应被排除出目标文档")
    expect(res["scope"]["unattributedFailedOps"] == 1, "无归属失败应单独计数")
    codes_w = by_code(res["warnings"])
    codes_b = by_code(res["blockers"])
    expect("FAILED_OPS_PRESENT" not in codes_w, "其他文档/无归属失败不应报 FAILED_OPS_PRESENT")
    expect("FAILED_OP_AFTER_GEOMETRY" not in codes_b, "其他文档失败不应阻断本件")
    expect("EVIDENCE_VIEW_BLOCKED" in codes_w, "SW_BUSY 应降级为环境占用阻塞提示")
    expect("ENVIRONMENT_BUSY" not in codes_w, "view 占用已由 EVIDENCE_VIEW_BLOCKED 表达，不重复告警")
    view_check = next(c for c in res["checks"] if c["id"] == "fresh_view")
    expect(view_check["status"] == "blocked" and view_check.get("blockedByEnvironment"),
           "fresh_view 应为 environment blocked 而不是几何失败")
    expect(res["evidence"]["environmentBusyOps"] == [
        {"seq": 7, "op": "view", "code": "SW_BUSY"}], "环境占用应单列记录")
    expect(res["counts"]["unresolvedFailedOps"] == 0, "本件不应有未消解几何失败")


def test_own_retry_resolved_via_target_doc_key():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]},
               doc="audit_scope_a.SLDPRT", with_doc=False, target_key=KEY_A),
        op_row(3, "feat_fillet", ok=False, code="FILLET_FAILED",
               doc="audit_scope_a.SLDPRT", with_doc=False, target_key=KEY_A),
        op_row(4, "feat_fillet", res={"feature": "圆角1"},
               doc="audit_scope_a.SLDPRT", with_doc=False, target_key=KEY_A),
        op_row(5, "view", res={"views": ["iso"]}, target_key=KEY_A),
        op_row(6, "save", res={"path": DOC_A, "bytes": 10,
                               "receipt": {"sha256": SHA, "size": 10, "mtime": 1}}, target_key=KEY_A),
        verify_ok(7),
    ]
    res = run_audit(records, doc=DOC_A)
    expect("FAILED_OPS_PRESENT" not in by_code(res["warnings"]),
           "本件失败后同名 op 成功重试应被消解")
    expect("FAILED_OP_AFTER_GEOMETRY" not in by_code(res["blockers"]),
           "重试成功后不应阻断")
    expect(res["evidence"]["resolvedFailedOps"][0]["resolvedBySeq"] == 4,
           "消解证据应指向重试成功 seq=4")
    expect(res["counts"]["unresolvedFailedOps"] == 0, "未消解失败应为 0")


def test_other_doc_real_failure_still_detected():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}, target_key=KEY_A),
        op_row(3, "save", res={"path": DOC_A, "bytes": 10,
                               "receipt": {"sha256": SHA, "size": 10, "mtime": 1}}, target_key=KEY_A),
        verify_ok(4),
        op_row(5, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]},
               doc=DOC_B, target_key=KEY_B),
        op_row(6, "view", ok=False, code="COM_ERROR", doc=DOC_B,
               with_doc=False, target_key=KEY_B),
    ]
    res_a = run_audit(records, doc=DOC_A)
    expect("FAILED_OP_AFTER_GEOMETRY" not in by_code(res_a["blockers"]),
           "A 不应被 B 的未消解失败阻断")
    res_b = run_audit(records, doc=DOC_B)
    expect("FAILED_OP_AFTER_GEOMETRY" in by_code(res_b["blockers"]),
           "指定审计 B 时仍应检出 B 自己的真实失败")
    expect(res_b["verdict"] == "fail", "B 存在真实失败，verdict 应为 fail")


def test_diag_tint_isolated_per_doc():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}, target_key=KEY_A),
        op_row(3, "save", res={"path": DOC_A, "bytes": 10,
                               "receipt": {"sha256": SHA, "size": 10, "mtime": 1}}, target_key=KEY_A),
        verify_ok(4),
        op_row(5, "diag_tint", res={"active": True, "applied": 3, "path": DOC_B},
               doc=DOC_B, target_key=KEY_B),
    ]
    res_a = run_audit(records, doc=DOC_A)
    expect("DIAG_TINT_ACTIVE" not in by_code(res_a["blockers"]),
           "B 未清诊断色不应阻断 A")
    res_b = run_audit(records, doc=DOC_B)
    expect("DIAG_TINT_ACTIVE" in by_code(res_b["blockers"]),
           "B 未被清理的诊断色在审计 B 时仍应阻断")


def test_explicit_missing_scope_not_found():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}, target_key=KEY_A),
    ]
    res = run_audit(records, doc="不存在的零件.SLDPRT")
    expect("AUDIT_SCOPE_NOT_FOUND" in by_code(res["blockers"]),
           "显式指定文档在 run 中无记录应明确阻断而不是误 pass")
    expect(res["verdict"] == "fail", "scope 未命中 verdict 应为 fail")


def test_recorder_attributes_failed_op_and_prefers_args_doc():
    written = []
    orig_write, orig_facts = recorder._write, recorder._doc_facts
    try:
        recorder._write = lambda obj: (written.append(dict(obj)) or True)
        recorder._doc_facts = lambda: {"title": "wrong_active.SLDPRT", "path": r"C:\tmp\wrong_active.SLDPRT"}
        # 失败行：args.doc 是裸文件名，也要留下目标键
        recorder.record_op("save", {"doc": "audit_scope_a.SLDPRT"},
                           {"ok": False, "code": "SW_INSTANCE_MISMATCH", "message": "x"},
                           time.perf_counter())
        # 成功行：args.doc 指向工程图，活动文档快照是别的零件；归属应认 args.doc
        recorder.record_op("drawing_dimension", {"doc": r"C:\tmp\drawing.SLDDRW"},
                           {"ok": True, "data": {}}, time.perf_counter())
        # 失败行无 args.doc：退回操作后活动文档快照，并保留 targetDoc
        recorder._doc_facts = lambda: {"title": "other - 图纸1", "path": r"C:\tmp\other.SLDDRW"}
        recorder.record_op("drawing_dimension", {},
                           {"ok": False, "code": "VIEW_NOT_FOUND", "message": "x"},
                           time.perf_counter())
    finally:
        recorder._write = orig_write
        recorder._doc_facts = orig_facts
    expect(len(written) == 3, "应写入 3 条录制记录")
    expect(written[0].get("targetDocKey") == "name:audit_scope_a.sldprt",
           "失败行应保留 args.doc 归一后的 targetDocKey")
    expect(written[1].get("targetDocKey") == "name:drawing.slddrw",
           "成功行归属应优先 args.doc，不被活动文档快照带偏")
    expect(written[2].get("targetDocKey") == "name:other.slddrw"
           and isinstance(written[2].get("targetDoc"), dict),
           "失败且无 args.doc 时应尽力取活动文档兜底并记 targetDoc")


def test_audit_without_run_picks_matching_doc_run():
    """共享桥不传 run：最新 run 是别家/空 run 时，应挑最近包含目标文档的 run。"""
    target_records = [
        {"kind": "session", "seq": 1, "t": "2026-12-30 15:50:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}, target_key=KEY_A),
        op_row(3, "save", res={"path": DOC_A, "bytes": 10,
                               "receipt": {"sha256": SHA, "size": 10, "mtime": 1}}, target_key=KEY_A),
        verify_ok(4),
    ]
    newer_other = [
        {"kind": "session", "seq": 1, "t": "2026-12-30 15:55:00"},
        op_row(2, "ref_trace", res={"ok": True}, target_key="name:other_part.sldprt",
               doc="other_part.SLDPRT"),
    ]
    runs_map = {"run-old-target": target_records, "run-new-other": newer_other}
    orig_runs, orig_read, orig_disk = (
        ops_delivery.recorder.runs, ops_delivery.recorder.read, ops_delivery._disk_facts)
    try:
        ops_delivery.recorder.runs = lambda limit=1: [
            {"run": "run-new-other"}, {"run": "run-old-target"}]
        ops_delivery.recorder.read = lambda run="": {
            "run": run or "run-new-other", "records": runs_map.get(run or "run-new-other", [])}
        ops_delivery._disk_facts = lambda path: {
            "path": path, "size": 10, "mtime": 1, "sha256": SHA,
        }
        res = ops_delivery.delivery_audit({"action": "audit", "doc": DOC_A})
    finally:
        ops_delivery.recorder.runs = orig_runs
        ops_delivery.recorder.read = orig_read
        ops_delivery._disk_facts = orig_disk
    expect(res.get("run") == "run-old-target", "应跳到最近包含目标文档的 run，不误审计更新的别家 run")
    expect(res["scope"]["docKey"] == KEY_A, "目标文档归属键应命中")
    fresh = next(c for c in res["checks"] if c["id"] == "fresh_verify")
    expect(fresh["status"] == "fresh", "目标 run 的 verify 应被正确读取并判 fresh")


def main():
    test_cross_doc_and_unattributed_failures_isolated()
    test_own_retry_resolved_via_target_doc_key()
    test_other_doc_real_failure_still_detected()
    test_diag_tint_isolated_per_doc()
    test_explicit_missing_scope_not_found()
    test_recorder_attributes_failed_op_and_prefers_args_doc()
    test_audit_without_run_picks_matching_doc_run()
    print("PASS regression_delivery_audit_scope: 7 项（跨文档/无归属隔离、重试消解、他件真实失败检出、诊断色隔离、scope 未命中阻断、录制归属、无 run 按 doc 选 run）")


if __name__ == "__main__":
    main()