# -*- coding: utf-8 -*-
"""T32/T11：非导出任务 exportRequired:false（导出证据标 N/A）离线回归。"""
import hashlib
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = str(ROOT / "packages/core/py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _codes(items):
    return {str(x.get("code")) for x in items or []}


def test_export_required_false_marks_not_required():
    with tempfile.TemporaryDirectory(prefix="swforge_export_req_") as tmp:
        target = os.path.join(tmp, "non_export.SLDPRT")
        with open(target, "wb") as fh:
            fh.write(b"part-bytes")
        sha = hashlib.sha256(b"part-bytes").hexdigest()
        size = os.path.getsize(target)
        gate_file = os.path.join(tmp, "delivery-gate.json")
        old_gate = os.environ.get("SW_FORGE_DELIVERY_GATE")
        os.environ["SW_FORGE_DELIVERY_GATE"] = gate_file
        records = [
            {"kind": "session", "seq": 1, "t": "2027-01-01 06:00:00"},
            {"kind": "op", "seq": 2, "t": "2027-01-01 06:00:01", "op": "build", "ok": True,
             "args": {"doc": target}, "res": {"created": [{"step": 1, "name": "凸台-拉伸1"}]},
             "doc": {"title": os.path.basename(target), "path": target, "dirty": False, "solids": 1}},
            {"kind": "op", "seq": 3, "t": "2027-01-01 06:00:02", "op": "save", "ok": True,
             "args": {"doc": target}, "res": {"path": target, "receipt": {
                 "sha256": sha, "size": size, "mtime": 1}},
             "doc": {"title": os.path.basename(target), "path": target, "dirty": False, "solids": 1}},
            {"kind": "op", "seq": 4, "t": "2027-01-01 06:00:03", "op": "inspect", "ok": True,
             "args": {"doc": target}, "res": {},
             "doc": {"title": os.path.basename(target), "path": target, "dirty": False, "solids": 1}},
            {"kind": "op", "seq": 5, "t": "2027-01-01 06:00:04", "op": "view", "ok": True,
             "args": {"doc": target}, "res": {"views": ["iso"]},
             "doc": {"title": os.path.basename(target), "path": target, "dirty": False, "solids": 1}},
            {"kind": "op", "seq": 6, "t": "2027-01-01 06:00:05", "op": "verify_delivery", "ok": True,
             "args": {"doc": target, "reopen": True},
             "res": {"path": target, "sha256": sha, "size": size, "mtime": 1,
                     "verdict": "pass", "reopened": True},
             "doc": {"title": os.path.basename(target), "path": target, "dirty": False, "solids": 1}},
        ]
        orig_runs, orig_read, orig_disk = (
            ops_delivery.recorder.runs, ops_delivery.recorder.read, ops_delivery._disk_facts)
        try:
            ops_delivery.recorder.runs = lambda limit=1: [{"run": "fake-run"}]
            ops_delivery.recorder.read = lambda run="": {"run": "fake-run", "records": records}
            ops_delivery._disk_facts = lambda path: {
                "path": path, "size": size, "mtime": 1, "sha256": sha}

            res_default = ops_delivery.delivery_audit({"action": "audit", "doc": target})
            expect("EVIDENCE_EXPORT_STALE" in _codes(res_default["warnings"]),
                   "默认未声明 exportRequired:false 时应保留导出过期告警：%s" % res_default["warnings"])
            exp_def = next(c for c in res_default["checks"] if c["id"] == "fresh_export")
            expect(exp_def["status"] in ("stale", "missing") and exp_def["ok"] is False, exp_def)

            res_na = ops_delivery.delivery_audit({
                "action": "audit", "doc": target, "exportRequired": False})
            expect(res_na.get("exportRequired") is False, res_na)
            expect("EVIDENCE_EXPORT_STALE" not in _codes(res_na["warnings"]),
                   "exportRequired:false 应抑制导出过期告警：%s" % res_na["warnings"])
            exp_na = next(c for c in res_na["checks"] if c["id"] == "fresh_export")
            expect(exp_na["status"] == "not_required" and exp_na["ok"] is True
                   and exp_na["required"] is False, exp_na)
            expect(exp_na["detail"] and "N/A" in exp_na["detail"], exp_na)
            expect(res_na["verdict"] == "pass", res_na["verdict"])

            aff = ops_delivery.delivery_audit({
                "action": "affected", "doc": target, "export_required": "false"})
            expect(aff.get("exportRequired") is False, aff)
            expect(all(x["id"] != "fresh_export" for x in aff["affectedChecks"]),
                   "非导出任务 affectedChecks 不应再催 fresh_export：%s" % aff["affectedChecks"])

            st = ops_delivery.delivery_audit({
                "action": "status", "doc": target, "path": target, "exportRequired": False})
            expect(st["ready"] is True and st["state"] == "ready", st)
            pr = ops_delivery.delivery_audit({
                "action": "present", "doc": target, "path": target, "exportRequired": False})
            expect(pr["ok"] is True and pr["state"] == "presented", pr)
            expect(pr["receipt"]["verdict"] == "pass", pr["receipt"])

            try:
                ops_delivery.delivery_audit({
                    "action": "audit", "doc": target, "exportRequired": "maybe"})
            except sw_com.SwError as exc:
                expect("BAD_REQUEST" in str(exc) and "exportRequired" in str(exc), str(exc))
            else:
                raise AssertionError("非法 exportRequired 应报 BAD_REQUEST")
        finally:
            ops_delivery.recorder.runs = orig_runs
            ops_delivery.recorder.read = orig_read
            ops_delivery._disk_facts = orig_disk
            if old_gate is None:
                os.environ.pop("SW_FORGE_DELIVERY_GATE", None)
            else:
                os.environ["SW_FORGE_DELIVERY_GATE"] = old_gate


def main():
    test_export_required_false_marks_not_required()
    print("ALL PASS regression_export_required")


if __name__ == "__main__":
    main()
