# -*- coding: utf-8 -*-
"""T64 离线回归：只读原生审计比较层（纯离线，零 COM）。

覆盖：
  正常件 / 缺件 / 体积漂移 / 特征错误 / 变换超差 / 缺配合与齿轮配合数量 /
  未预期干涉 / 允许干涉不误报 / 源文件被改 / 保存标志变化 / 超时 partial /
  fast 与 full 分级 / verify_delivery 回执适配 / CLI 输出。

运行：
  python scripts/regression_native_audit_t64.py
"""

import copy
import json
import math
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = HERE
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import native_audit as na  # noqa: E402


def _sha(value):
    return value * 64


def _identity():
    return [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]


def _rot_z(theta):
    c, s = math.cos(theta), math.sin(theta)
    return [c, s, 0.0, -s, c, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]


def base_facts():
    return {
        "schema": "sw-forge.native-audit-facts.v1",
        "source": {
            "path": "out/part_v1.SLDPRT",
            "before": {"size": 1234, "mtime": 1700000000.0,
                       "sha256": _sha("a"), "saveFlags": False, "dirty": False},
            "after": {"size": 1234, "mtime": 1700000000.0,
                      "sha256": _sha("a"), "saveFlags": False, "dirty": False},
        },
        "document": {
            "title": "part_v1",
            "docType": "part",
            "bodies": {"expectedCount": 1, "actualCount": 1},
            "volume": {"expectedMm3": 1000.0, "actualMm3": 1000.001,
                       "toleranceRel": 1e-5},
            "featureErrors": [],
        },
    }


def base_assembly():
    facts = base_facts()
    facts["document"]["docType"] = "assembly"
    facts["document"]["bodies"] = {"expectedCount": 3, "actualCount": 3}
    facts["assembly"] = {
        "expectedComponentCount": 2,
        "actualComponentCount": 2,
        "nestedComponentCount": 0,
        "unresolvedComponents": [],
        "components": [
            {"name": "base", "expectedTransform": _identity(),
             "actualTransform": _identity()},
            {"name": "gear", "expectedTransform": _identity(),
             "actualTransform": _identity()},
        ],
        "mates": {
            "expectedFixedCount": 1, "actualFixedCount": 1,
            "expectedMateCount": 2, "actualMateCount": 2,
            "expectedGearMateCount": 1, "actualGearMateCount": 1,
            "missing": [],
        },
    }
    facts["interference"] = {
        "allowedInterference": 0.0,
        "pairs": [
            {"a": "base", "b": "gear", "volumeMm3": 0.0, "allowedVolumeMm3": 0.0},
        ],
    }
    return facts


def codes(result, kind="blockers"):
    return [row.get("code") for row in result.get(kind, [])]


def test_normal_part_full_and_fast():
    out = na.audit(base_facts(), mode="full")
    assert out["schema"] == na.SCHEMA
    assert out["verdict"] == "pass", out
    assert out["partial"] is False and out["completionAllowed"] is True
    assert out["blockers"] == [] and out["warnings"] == []
    by_id = {row["id"]: row for row in out["checks"]}
    assert by_id["source_unchanged"]["status"] == "pass"
    assert by_id["body_count"]["status"] == "pass"
    assert by_id["volume_recompute"]["status"] == "pass"
    assert by_id["feature_errors"]["status"] == "pass"
    assert out["volume"]["relError"] <= 1e-5

    fast = na.audit(base_facts(), mode="fast")
    assert fast["mode"] == "fast" and fast["scope"] == "fast"
    assert fast["verdict"] == "pass", fast
    f_by_id = {row["id"]: row for row in fast["checks"]}
    assert f_by_id["volume_recompute"]["status"] == "skipped"
    assert f_by_id["interference"]["status"] == "skipped"


def test_missing_component_fails():
    facts = base_assembly()
    facts["assembly"]["expectedComponentCount"] = 3
    facts["assembly"]["components"].append({
        "name": "missing_shaft", "expectedTransform": _identity(),
        "actualTransform": None,
    })
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    found = set(codes(out))
    assert "COMPONENT_COUNT_MISMATCH" in found, found
    assert "COMPONENT_MISSING" in found, found
    assert out["completionAllowed"] is False


def test_volume_drift_and_fast_tier():
    facts = base_facts()
    facts["document"]["volume"]["actualMm3"] = 1000.0 * (1.0 + 5e-5)
    out = na.audit(facts, mode="full")
    assert out["verdict"] == "fail"
    assert "VOLUME_DRIFT" in codes(out)
    row = next(r for r in out["checks"] if r["id"] == "volume_recompute")
    assert row["status"] == "fail"
    assert row["details"]["relError"] > 1e-5
    # 同一事实 fast 不跑体积重算，只按轻量项放行（scope 明确为 fast）
    fast = na.audit(facts, mode="fast")
    assert fast["verdict"] == "pass"
    assert any(r["id"] == "volume_recompute" and r["status"] == "skipped" for r in fast["checks"])


def test_feature_error_fails():
    facts = base_facts()
    facts["document"]["featureErrors"] = [{"feature": "凸台-拉伸1", "error": "重建失败"}]
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    assert "FEATURE_ERRORS" in codes(out)


def test_transform_out_of_tolerance():
    facts = base_assembly()
    # 旋转 5e-4 rad > 1e-4；平移 0.2 mm > 0.05 mm
    mat = _rot_z(5e-4)
    mat[9] = 0.0002  # 0.2 mm
    facts["assembly"]["components"][1]["actualTransform"] = mat
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    assert "TRANSFORM_OUT_OF_TOLERANCE" in codes(out), out
    row = next(r for r in out["checks"] if r["id"] == "component_transform[gear]")
    assert row["details"]["translationMm"] > 0.05
    assert row["details"]["rotationRad"] > 1e-4
    assert row["details"]["translationMm"] < 0.25


def test_missing_mate_and_gear_count():
    facts = base_assembly()
    facts["assembly"]["mates"]["missing"] = ["同心1", "齿轮配合1"]
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    assert "MATE_MISSING" in codes(out)

    facts = base_assembly()
    facts["assembly"]["mates"]["actualGearMateCount"] = 0
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    assert "GEAR_MATE_COUNT_MISMATCH" in codes(out)


def test_interference_unexpected_and_allowed():
    facts = base_assembly()
    facts["interference"]["pairs"] = [
        {"a": "base", "b": "gear", "volumeMm3": 0.25, "allowedVolumeMm3": 0.0},
    ]
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    assert "INTERFERENCE_UNEXPECTED" in codes(out), out
    assert out["interference"]["unexpectedPairs"] == 1
    assert out["interference"]["allowedPairs"] == 0

    facts = base_assembly()
    facts["interference"]["pairs"] = [
        {"a": "base", "b": "gear", "volumeMm3": 0.25, "allowedVolumeMm3": 0.5},
        {"a": "base", "b": "cover", "volumeMm3": 0.0, "allowedVolumeMm3": 0.0},
    ]
    out = na.audit(facts)
    assert out["verdict"] == "pass", out
    assert out["blockers"] == []
    assert out["interference"]["allowedPairs"] == 2
    assert out["interference"]["unexpectedPairs"] == 0
    row = next(r for r in out["checks"] if r["id"] == "interference[base|gear]")
    assert row["status"] == "pass" and row["details"]["allowed"] is True


def test_source_changed_and_save_flag():
    facts = base_facts()
    facts["source"]["after"]["sha256"] = _sha("b")
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    assert "SOURCE_CHANGED" in codes(out)

    facts = base_facts()
    facts["source"]["after"]["size"] = 9999
    out = na.audit(facts)
    assert "SOURCE_CHANGED" in codes(out)

    facts = base_facts()
    facts["source"]["after"]["saveFlags"] = True
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    assert "SOURCE_SAVE_STATE_CHANGED" in codes(out), out

    facts = base_facts()
    facts["source"]["after"]["dirty"] = True
    out = na.audit(facts)
    assert "SOURCE_SAVE_STATE_CHANGED" in codes(out)


def test_timeout_returns_partial_not_pass():
    facts = base_facts()
    facts["timeout"] = {"timedOut": True, "phase": "interference", "budgetMs": 30000}
    out = na.audit(facts)
    assert out["verdict"] == "partial"
    assert out["partial"] is True
    assert out["completionAllowed"] is False
    assert out["blockers"] == []
    assert "NATIVE_AUDIT_TIMEOUT" in codes(out, "warnings")
    row = next(r for r in out["checks"] if r["id"] == "audit_timeout")
    assert row["status"] == "partial"


def test_missing_facts_is_blocked_not_pass():
    facts = base_facts()
    del facts["document"]["volume"]
    out = na.audit(facts)
    assert out["verdict"] == "fail"
    assert "FACT_MISSING" in codes(out)
    assert out["completionAllowed"] is False


def test_pose_dict_and_nested_unresolved():
    facts = base_assembly()
    facts["assembly"]["components"][0]["expectedTransform"] = {
        "origin_mm": [0, 0, 0], "u": [1, 0, 0], "v": [0, 1, 0], "n": [0, 0, 1]}
    facts["assembly"]["components"][0]["actualTransform"] = {
        "origin_mm": [0.01, 0, 0], "u": [1, 0, 0], "v": [0, 1, 0], "n": [0, 0, 1]}
    facts["assembly"]["nestedComponentCount"] = 1
    facts["assembly"]["unresolvedComponents"] = ["gear"]
    out = na.audit(facts)
    found = set(codes(out))
    assert "NESTED_COMPONENTS" in found
    assert "UNRESOLVED_COMPONENTS" in found
    row = next(r for r in out["checks"] if r["id"] == "component_transform[base]")
    assert row["status"] == "pass"


def test_verify_receipt_adapter():
    receipt = {
        "ok": True,
        "path": "out/part_v1.SLDPRT",
        "sha256": _sha("a"),
        "size": 1234,
        "mtime": 1700000000.0,
        "actual": {"snapshot": {
            "solidCount": 1,
            "volume_mm3": 1000.0,
            "featureErrorScan": {"ok": True, "errors": []},
        }},
    }
    facts = base_facts()
    # 只保留 before 与期望，实际值由 verify 回执补全
    facts["source"].pop("after", None)
    facts["document"].pop("bodies", None)
    facts["document"].pop("volume", None)
    facts["document"].pop("featureErrors", None)
    facts["document"].update({
        "expectedSolidCount": 1,
        "expectedVolumeMm3": 1000.0,
    })
    merged = na.facts_from_verify_receipt(receipt, facts)
    assert merged["source"]["after"]["sha256"] == _sha("a")
    out = na.audit(merged)
    assert out["verdict"] == "pass", out


def test_cli_writes_native_audit_json_and_exit_codes():
    with tempfile.TemporaryDirectory() as td:
        facts_path = os.path.join(td, "facts.json")
        out_path = os.path.join(td, "native_audit.json")
        with open(facts_path, "w", encoding="utf-8") as fh:
            json.dump(base_facts(), fh, ensure_ascii=False)
        proc = subprocess.run(
            [sys.executable, os.path.join(SCRIPTS, "native_audit.py"),
             "--facts", facts_path, "--out", out_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert proc.returncode == 0, proc.stderr
        payload = json.load(open(out_path, "r", encoding="utf-8"))
        assert payload["verdict"] == "pass" and payload["schema"] == na.SCHEMA

        bad = base_assembly()
        bad["interference"]["pairs"] = [
            {"a": "a", "b": "b", "volumeMm3": 1.0, "allowedVolumeMm3": 0.0}]
        with open(facts_path, "w", encoding="utf-8") as fh:
            json.dump(bad, fh, ensure_ascii=False)
        proc = subprocess.run(
            [sys.executable, os.path.join(SCRIPTS, "native_audit.py"),
             "--facts", facts_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert json.loads(proc.stdout)["verdict"] == "fail"

        timeout_facts = base_facts()
        timeout_facts["timeout"] = {"timedOut": True, "phase": "volume"}
        with open(facts_path, "w", encoding="utf-8") as fh:
            json.dump(timeout_facts, fh, ensure_ascii=False)
        proc = subprocess.run(
            [sys.executable, os.path.join(SCRIPTS, "native_audit.py"),
             "--facts", facts_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert json.loads(proc.stdout)["verdict"] == "partial"


def main():
    tests = [
        test_normal_part_full_and_fast,
        test_missing_component_fails,
        test_volume_drift_and_fast_tier,
        test_feature_error_fails,
        test_transform_out_of_tolerance,
        test_missing_mate_and_gear_count,
        test_interference_unexpected_and_allowed,
        test_source_changed_and_save_flag,
        test_timeout_returns_partial_not_pass,
        test_missing_facts_is_blocked_not_pass,
        test_pose_dict_and_nested_unresolved,
        test_verify_receipt_adapter,
        test_cli_writes_native_audit_json_and_exit_codes,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("T64 regression PASS (%d cases)" % len(tests))


if __name__ == "__main__":
    main()
