# -*- coding: utf-8 -*-
"""delivery_audit 诊断着色流水离线回归（不连 SolidWorks）。

覆盖 2026-12-26 实测中 pending/states 迭代结构不匹配导致的 PY_ERROR：
    AttributeError: 'str' object has no attribute 'get'
    ValueError: too many values to unpack (expected 2)

    D:\\Python\\python.exe scripts\\regression_delivery_audit_diag.py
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
import recorder  # noqa: E402


DOC_PATH = r"C:\tmp\audit_diag_test.SLDPRT"


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def make_op(seq, op, ok=True, res=None, code=""):
    return {
        "kind": "op",
        "seq": seq,
        "t": "2026-12-26 03:00:%02d" % seq,
        "op": op,
        "ok": ok,
        "code": code,
        "args": {"doc": DOC_PATH},
        "doc": {"title": "audit_diag_test.SLDPRT", "path": DOC_PATH, "dirty": False, "solids": 1},
        "res": res or {},
    }


def run_audit(records):
    orig_runs, orig_read = recorder.runs, recorder.read
    try:
        ops_delivery.recorder.runs = lambda limit=1: [{"run": "fake-run"}]
        ops_delivery.recorder.read = lambda run="": {"run": "fake-run", "records": records}
        return ops_delivery.delivery_audit({"action": "audit"})
    finally:
        ops_delivery.recorder.runs = orig_runs
        ops_delivery.recorder.read = orig_read


def by_code(items):
    return {str(x.get("code")) for x in items}


def test_tint_only_blocks_without_crash():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 03:00:00"},
        make_op(2, "diag_tint", res={"active": True, "applied": 9, "path": DOC_PATH}),
    ]
    res = run_audit(records)
    expect("DIAG_TINT_ACTIVE" in by_code(res.get("blockers") or []), "未清理诊断着色应阻断")
    check = next(c for c in res["checks"] if c["id"] == "diag_color_clean")
    expect(check["ok"] is False, "diag_color_clean 应失败")


def test_tint_then_clear_passes():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 03:00:00"},
        make_op(2, "diag_tint", res={"active": True, "applied": 9, "path": DOC_PATH}),
        make_op(3, "save", res={"path": DOC_PATH, "bytes": 10, "receipt": {"sha256": "a" * 64}}),
        make_op(4, "diag_clear", res={"clean": True, "path": DOC_PATH}),
        make_op(5, "save", res={"path": DOC_PATH, "bytes": 10, "receipt": {"sha256": "b" * 64}}),
    ]
    res = run_audit(records)
    expect("DIAG_TINT_ACTIVE" not in by_code(res.get("blockers") or []), "已 diag_clear 不应阻断")
    check = next(c for c in res["checks"] if c["id"] == "diag_color_clean")
    expect(check["ok"] is True, "diag_color_clean 应通过")


def test_diagnostic_view_warns():
    records = [
        {"kind": "session", "seq": 1, "t": "2026-12-26 03:00:00"},
        make_op(2, "diag_tint", res={"active": True, "applied": 9, "path": DOC_PATH}),
        make_op(3, "capture", res={"diagnosticColor": True, "colorGate": "bypass_diagnostic"}),
        make_op(4, "diag_clear", res={"clean": True, "path": DOC_PATH}),
        make_op(5, "save", res={"path": DOC_PATH, "bytes": 10, "receipt": {"sha256": "c" * 64}}),
    ]
    res = run_audit(records)
    expect("VIEW_IS_DIAGNOSTIC" in by_code(res.get("warnings") or []),
           "带诊断色看图应产生 VIEW_IS_DIAGNOSTIC 警告")
    expect("DIAG_TINT_ACTIVE" not in by_code(res.get("blockers") or []),
           "diag_clear 后不应残留 DIAG_TINT_ACTIVE")


def main():
    test_tint_only_blocks_without_crash()
    test_tint_then_clear_passes()
    test_diagnostic_view_warns()
    print("PASS regression_delivery_audit_diag: pending/states 迭代 / 诊断着色阻断与清理 / 带色视图告警")


if __name__ == "__main__":
    main()