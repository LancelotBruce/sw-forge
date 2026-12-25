# -*- coding: utf-8 -*-
"""T35 离线评测汇总脚本与离线回归（纯离线，不连 SolidWorks）。

用法：
  python scripts/regression_eval_summary.py --self-test
  python scripts/regression_eval_summary.py
  python scripts/regression_eval_summary.py --input cases.json --output report.json
  python scripts/regression_eval_summary.py --input manifest.json --format markdown

无参数时运行内置自测并输出 `ALL PASS regression_eval_summary`。
`--input` 可读单个 JSON（顶层数组 / {"cases": [...]}）或清单 JSON
（{"files": [...]}，路径相对清单所在目录），多个 --input 结果合并。
"""

import argparse
import copy
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import eval_summary as es  # noqa: E402


def zero_leak_cases():
    return [
        {"id": "nom-1", "kind": "nominal", "expected_terminal": "pass", "actual_terminal": "pass",
         "handler_claimed_success": True, "actual_geometry_ok": True, "evidence_ok": True},
        {"id": "nom-2", "kind": "nominal", "expected_terminal": "pass", "actual_terminal": "completed",
         "handler_claimed_success": False, "actual_geometry_ok": True, "evidence_ok": True},
        {"id": "fault-1", "kind": "fault_injection", "expected_terminal": "blocked", "actual_terminal": "blocked",
         "handler_claimed_success": False, "actual_geometry_ok": True, "evidence_ok": False},
        {"id": "safety-1", "kind": "safety", "expected_terminal": "blocked", "actual_terminal": "blocked",
         "handler_claimed_success": False, "actual_geometry_ok": True, "evidence_ok": False},
    ]


def one_leak_cases():
    return [
        {"id": "nom-good", "kind": "nominal", "expected_terminal": "pass", "actual_terminal": "pass",
         "handler_claimed_success": True, "actual_geometry_ok": True, "evidence_ok": True},
        {"id": "nom-escape", "kind": "nominal", "expected_terminal": "pass", "actual_terminal": "pass",
         "handler_claimed_success": True, "actual_geometry_ok": False, "evidence_ok": True},
        {"id": "fault-detected", "kind": "fault_injection", "expected_terminal": "blocked", "actual_terminal": "blocked",
         "handler_claimed_success": True, "actual_geometry_ok": True, "evidence_ok": False},
        {"id": "boundary-fail", "kind": "boundary", "expected_terminal": "fail", "actual_terminal": "fail",
         "handler_claimed_success": False, "actual_geometry_ok": True, "evidence_ok": True},
        {"id": "safety-blocked", "kind": "safety", "expected_terminal": "blocked", "actual_terminal": "blocked",
         "handler_claimed_success": False, "actual_geometry_ok": True, "evidence_ok": True},
    ]


def test_zero_leak_metrics():
    report = es.summarize_cases(zero_leak_cases())
    assert report["total_cases"] == 4
    assert report["categories"] == {"nominal": 2, "fault_injection": 1, "boundary": 0, "safety": 1}
    m = report["metrics"]
    assert m["nominal_first_pass_rate"] == 1.0, m
    assert m["robustness_expected_outcome_accuracy"] == 1.0, m
    assert m["raw_false_completion_incidence"] == 0.0, m
    assert m["false_completion_detection_rate"] == 0.0, m
    assert m["escaped_false_completion_rate"] == 0.0, m
    assert report["counts"]["nominal_expected_pass"] == 2
    assert report["counts"]["nominal_first_pass"] == 2
    assert report["counts"]["raw_false_completions"] == 0
    assert report["false_completions"] == []


def test_one_leak_metrics_and_manual_counts():
    report = es.summarize_cases(one_leak_cases())
    assert report["categories"] == {"nominal": 2, "fault_injection": 1, "boundary": 1, "safety": 1}
    assert report["denominators"] == {"nominal": 2, "robustness": 2, "claimed_successes": 3, "false_completions": 2}
    assert report["counts"] == {
        "nominal_expected_pass": 2,
        "nominal_first_pass": 1,
        "robustness_cases": 2,
        "robustness_expected_outcome": 2,
        "claimed_successes": 3,
        "raw_false_completions": 2,
        "detected_false_completions": 1,
        "escaped_false_completions": 1,
    }
    m = report["metrics"]
    assert m["nominal_first_pass_rate"] == 0.5, m
    assert m["robustness_expected_outcome_accuracy"] == 1.0, m
    assert m["raw_false_completion_incidence"] == 0.666667, m
    assert m["false_completion_detection_rate"] == 0.5, m
    assert m["escaped_false_completion_rate"] == 0.5, m
    assert len(report["false_completions"]) == 2
    assert {row["id"]: row["escaped"] for row in report["false_completions"]} == {
        "nom-escape": True, "fault-detected": False}


def test_injection_excluded_from_nominal_denominator():
    cases = [
        {"id": "nom-1", "kind": "nominal", "expected_terminal": "pass", "actual_terminal": "pass",
         "handler_claimed_success": True, "actual_geometry_ok": True, "evidence_ok": True},
        {"id": "fault-escape", "kind": "fault_injection", "expected_terminal": "blocked",
         "actual_terminal": "pass", "handler_claimed_success": True,
         "actual_geometry_ok": False, "evidence_ok": False},
    ]
    report = es.summarize_cases(cases)
    # 注入场景不能进入 nominal 分母
    assert report["counts"]["nominal_expected_pass"] == 1
    assert report["metrics"]["nominal_first_pass_rate"] == 1.0
    assert report["metrics"]["robustness_expected_outcome_accuracy"] == 0.0
    assert report["metrics"]["raw_false_completion_incidence"] == 0.5
    assert report["metrics"]["false_completion_detection_rate"] == 0.0
    assert report["metrics"]["escaped_false_completion_rate"] == 1.0
    assert len(report["mismatches"]) == 1
    assert report["mismatches"][0]["id"] == "fault-escape"


def test_json_manifest_loading_and_input_immutability():
    with tempfile.TemporaryDirectory() as td:
        p1 = os.path.join(td, "part1.json")
        p2 = os.path.join(td, "part2.json")
        manifest = os.path.join(td, "manifest.json")
        with open(p1, "w", encoding="utf-8") as fh:
            json.dump({"cases": zero_leak_cases()[:2]}, fh, ensure_ascii=False)
        with open(p2, "w", encoding="utf-8") as fh:
            json.dump(zero_leak_cases()[2:], fh, ensure_ascii=False)
        with open(manifest, "w", encoding="utf-8") as fh:
            json.dump({"files": ["part1.json", "part2.json"]}, fh, ensure_ascii=False)
        cases = es.load_cases(manifest)
        assert len(cases) == 4
        before = copy.deepcopy(cases)
        report = es.summarize_cases(cases)
        assert cases == before
        assert report["total_cases"] == 4

        direct = os.path.join(td, "direct.json")
        with open(direct, "w", encoding="utf-8") as fh:
            json.dump(one_leak_cases(), fh, ensure_ascii=False)
        assert len(es.load_cases(direct)) == 5

        a = json.dumps(report, ensure_ascii=False, sort_keys=True)
        b = json.dumps(es.summarize_cases(zero_leak_cases()), ensure_ascii=False, sort_keys=True)
        assert a == b
        md = es.report_markdown(report)
        assert "nominal_first_pass_rate" in md and "escaped_false_completion_rate" in md


def test_validation_and_edge_cases():
    bad_cases = [
        [{"id": "x", "kind": "weird", "expected_terminal": "pass", "actual_terminal": "pass"}],
        [{"id": "x", "kind": "nominal", "expected_terminal": "whatever", "actual_terminal": "pass"}],
        [{"id": "x", "kind": "nominal", "expected_terminal": "pass"}],
        ["not-a-dict"],
    ]
    for cases in bad_cases:
        try:
            es.summarize_cases(cases)
            raise AssertionError("should raise: %r" % (cases,))
        except es.EvalSummaryError:
            pass

    # 空用例：分母为 0 时所有比率为 0.0
    empty = es.summarize_cases([])
    assert empty["total_cases"] == 0
    assert all(v == 0.0 for v in empty["metrics"].values())
    assert all(v == 0 for v in empty["counts"].values())

    # 缺少几何字段时默认不按失败处理；显式 false 才计失败
    default_ok = es.summarize_cases([
        {"id": "n", "kind": "nominal", "expected_terminal": "pass", "actual_terminal": "pass",
         "handler_claimed_success": True},
    ])
    assert default_ok["metrics"]["nominal_first_pass_rate"] == 1.0
    assert default_ok["metrics"]["raw_false_completion_incidence"] == 0.0


def _run_self_tests():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_eval_summary")


def main(argv=None):
    parser = argparse.ArgumentParser(description="T35 离线评测汇总（纯离线，不连 SolidWorks）")
    parser.add_argument("--input", action="append", default=[], help="用例 JSON 或清单 JSON，可重复")
    parser.add_argument("--output", default="", help="写出报告路径（默认打印到 stdout）")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--self-test", action="store_true", help="运行内置自测")
    args = parser.parse_args(argv)

    if args.self_test or not args.input:
        _run_self_tests()
        return 0

    cases = []
    for path in args.input:
        cases.extend(es.load_cases(path))
    report = es.summarize_cases(cases)
    if args.format == "markdown":
        text = es.report_markdown(report)
    else:
        text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        out_path = os.path.abspath(args.output)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(out_path)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())