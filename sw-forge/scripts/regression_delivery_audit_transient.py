# -*- coding: utf-8 -*-
"""delivery_audit 瞬态失败误报离线回归（不连 SolidWorks）。

覆盖：失败 op 之后同一文档同名 op 成功重试，或之后有晚于几何/导出锚点的成功
verify_delivery 时，不应再永久报 FAILED_OP_AFTER_GEOMETRY；未消解失败仍阻断。

    D:\\Python\\python.exe scripts\\regression_delivery_audit_transient.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402

DOC = r"C:\tmp\audit_transient_test.SLDPRT"
DOC_B = r"C:\tmp\audit_transient_other.SLDPRT"
SHA = "a" * 64


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def op_row(seq, op, ok=True, res=None, code="", doc=DOC, with_doc=True):
    row = {
        "kind": "op",
        "seq": seq,
        "t": "2026-12-26 04:00:%02d" % seq,
        "op": op,
        "ok": ok,
        "code": code,
        "args": {"doc": doc},
        "res": res or {},
    }
    if with_doc:
        row["doc"] = {"title": doc.split("\\")[-1], "path": doc, "dirty": False, "solids": 1}
    return row


def verify_ok(seq, doc=DOC):
    return op_row(seq, "verify_delivery", res={
        "path": doc, "sha256": SHA, "size": 10, "mtime": 1,
        "verdict": "pass", "reopened": True,
    }, doc=doc)


def run_audit(records):
    orig_runs, orig_read, orig_disk = (
        ops_delivery.recorder.runs, ops_delivery.recorder.read, ops_delivery._disk_facts)
    try:
        ops_delivery.recorder.runs = lambda limit=1: [{"run": "fake-run"}]
        ops_delivery.recorder.read = lambda run="": {"run": "fake-run", "records": records}
        ops_delivery._disk_facts = lambda path: {
            "path": path, "size": 10, "mtime": 1, "sha256": SHA,
        }
        return ops_delivery.delivery_audit({"action": "audit"})
    finally:
        ops_delivery.recorder.runs = orig_runs
        ops_delivery.recorder.read = orig_read
        ops_delivery._disk_facts = orig_disk


def by_code(items):
    return {str(x.get("code")) for x in items or []}


def test_transient_verify_failure_resolved_by_retry():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}),
        op_row(3, "view", res={"views": ["iso"]}),
        op_row(4, "verify_delivery", ok=False, code="DELIVERY_STALE",
               res={"verdict": "fail"}, with_doc=False),
        op_row(5, "save", res={"path": DOC, "bytes": 10,
                               "receipt": {"sha256": SHA, "size": 10, "mtime": 1}}),
        verify_ok(6),
    ]
    res = run_audit(records)
    expect("FAILED_OP_AFTER_GEOMETRY" not in by_code(res["blockers"]),
           "重试成功的 verify_delivery 不应残留 FAILED_OP_AFTER_GEOMETRY")
    check = next(c for c in res["checks"] if c["id"] == "no_failed_after_geom")
    expect(check["ok"] is True, "no_failed_after_geom 应通过")
    expect(check.get("resolvedCount") == 1, "应记录 1 条已消解失败")
    expect(res["evidence"]["resolvedFailedOps"][0]["resolvedBySeq"] == 6,
           "消解证据应指向重试成功的 seq")
    expect("FAILED_OPS_PRESENT" not in by_code(res["warnings"]),
           "已消解失败不应再报 FAILED_OPS_PRESENT 告警")


def test_readonly_failure_resolved_by_later_fresh_verify():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}),
        op_row(3, "view", ok=False, code="COM_ERROR", res={"verdict": "fail"}, with_doc=False),
        op_row(4, "save", res={"path": DOC, "bytes": 10,
                               "receipt": {"sha256": SHA, "size": 10, "mtime": 1}}),
        verify_ok(5),
    ]
    res = run_audit(records)
    expect("FAILED_OP_AFTER_GEOMETRY" not in by_code(res["blockers"]),
           "失败之后已有新的成功 verify_delivery，不应阻断")
    expect(res["counts"]["resolvedFailedOps"] == 1, "应统计 1 条已消解失败")


def test_unresolved_write_failure_still_blocks():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}),
        op_row(3, "save", res={"path": DOC, "bytes": 10,
                               "receipt": {"sha256": SHA, "size": 10, "mtime": 1}}),
        verify_ok(4),
        op_row(5, "build", ok=False, code="COM_ERROR", res={"ok": False}, with_doc=False),
    ]
    res = run_audit(records)
    expect("FAILED_OP_AFTER_GEOMETRY" in by_code(res["blockers"]),
           "核验之后又发生的未消解失败仍应阻断")
    expect(res["verdict"] == "fail", "有未消解失败时 verdict 应为 fail")
    check = next(c for c in res["checks"] if c["id"] == "no_failed_after_geom")
    expect(check["ok"] is False and check["seq"] == 5, "失败检查应指向未消解失败 seq")


def test_failure_not_resolved_by_other_doc_retry():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 04:00:00"},
        op_row(2, "build", res={"created": [{"step": 1, "name": "凸台-拉伸1"}]}),
        op_row(3, "view", ok=False, code="COM_ERROR", res={"ok": False}, with_doc=False),
        op_row(4, "view", res={"views": ["iso"]}, doc=DOC_B),
    ]
    res = run_audit(records)
    expect("FAILED_OP_AFTER_GEOMETRY" in by_code(res["blockers"]),
           "别的文档同名 op 成功不能消解本文档失败")


def main():
    test_transient_verify_failure_resolved_by_retry()
    test_readonly_failure_resolved_by_later_fresh_verify()
    test_unresolved_write_failure_still_blocks()
    test_failure_not_resolved_by_other_doc_retry()
    print("PASS regression_delivery_audit_transient: 4 项（重试消解 / verify 覆盖 / 未消解阻断 / 跨文档不消解）")


if __name__ == "__main__":
    main()