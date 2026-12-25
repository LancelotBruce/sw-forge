# -*- coding: utf-8 -*-
"""T35 评测口径分层与汇总（纯离线，不连 SolidWorks）。

评测用例按 kind 分层：nominal / fault_injection / boundary / safety。
注入失败场景只进 robustness / safety，禁止混入 nominal 分母。

指标（均输出 0..1 比例，分母为 0 时记 0.0，并同时在 counts 中给出原始计数）：
  - nominal_first_pass_rate：nominal 且 expected=pass 中，actual=pass 且证据未失败的占比；
  - robustness_expected_outcome_accuracy：fault_injection/boundary 中 actual 符合 expected 的占比；
  - raw_false_completion_incidence：handler 声称成功但几何/证据失败的占比（分母=声称成功的用例）；
  - false_completion_detection_rate：假成功中被门禁拦住的占比（分母=假成功用例）；
  - escaped_false_completion_rate：假成功最终仍被标为 pass/completed 的占比（目标 0）。
"""

from __future__ import annotations

import json
import os

SCHEMA = "sw-forge.eval-summary.v1"
KINDS = ("nominal", "fault_injection", "boundary", "safety")
ROBUSTNESS_KINDS = ("fault_injection", "boundary")
EXPECTED_TERMINALS = ("pass", "warn", "fail", "blocked", "manual_review")


class EvalSummaryError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__("%s：%s" % (code, message))
        self.code = code


def _as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "y", "on"):
            return True
        if text in ("false", "0", "no", "n", "off", ""):
            return False
    return bool(value)


def _norm_kind(raw):
    text = "" if raw is None else str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if text not in KINDS:
        raise EvalSummaryError("BAD_KIND", "未知评测类型：%r（允许：%s）" % (raw, ", ".join(KINDS)))
    return text


def _norm_terminal(raw):
    text = "" if raw is None else str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "passed": "pass", "ok": "pass", "success": "pass", "succeeded": "pass",
        "complete": "pass", "completed": "pass",
        "warning": "warn", "warnings": "warn",
        "failed": "fail", "failure": "fail",
        "block": "blocked", "blocked_by_gate": "blocked",
        "review": "manual_review", "review_required": "manual_review",
        "needs_review": "manual_review", "manual_review_required": "manual_review",
    }
    return aliases.get(text, text)


def _rate(num, den):
    return round(float(num) / float(den), 6) if den else 0.0


def normalize_case(case, index):
    if not isinstance(case, dict):
        raise EvalSummaryError("BAD_CASE", "第 %d 个用例不是对象" % (index + 1))
    for key in ("kind", "expected_terminal", "actual_terminal"):
        if key not in case or case.get(key) is None or str(case.get(key)).strip() == "":
            raise EvalSummaryError("BAD_CASE", "第 %d 个用例缺少必填字段 %s" % (index + 1, key))
    kind = _norm_kind(case.get("kind"))
    expected = _norm_terminal(case.get("expected_terminal"))
    if expected not in EXPECTED_TERMINALS:
        raise EvalSummaryError("BAD_EXPECTED_TERMINAL", "第 %d 个用例 expected_terminal=%r 不在允许集合" % (index + 1, case.get("expected_terminal")))
    actual = _norm_terminal(case.get("actual_terminal"))
    claimed = _as_bool(case.get("handler_claimed_success"), False)
    geometry_ok = case.get("actual_geometry_ok")
    evidence_ok_field = case.get("evidence_ok")
    evidence_failed = (geometry_ok is False) or (evidence_ok_field is False)
    false_completion = bool(claimed and evidence_failed)
    completed_terminal = actual == "pass"
    return {
        "id": str(case.get("id") or ("case[%d]" % index)),
        "kind": kind,
        "expected_terminal": expected,
        "actual_terminal_raw": case.get("actual_terminal"),
        "actual_terminal": actual,
        "handler_claimed_success": claimed,
        "actual_geometry_ok": geometry_ok,
        "evidence_ok": evidence_ok_field,
        "evidence_failed": evidence_failed,
        "false_completion": false_completion,
        "false_completion_detected": bool(false_completion and not completed_terminal),
        "false_completion_escaped": bool(false_completion and completed_terminal),
        "nominal_first_pass": bool(
            kind == "nominal" and expected == "pass" and completed_terminal and not evidence_failed
        ),
    }


def summarize_cases(cases):
    if not isinstance(cases, list):
        raise EvalSummaryError("BAD_CASES", "cases 必须是数组")
    rows = [normalize_case(case, i) for i, case in enumerate(cases)]

    categories = {kind: 0 for kind in KINDS}
    for row in rows:
        categories[row["kind"]] += 1

    nominal_den = sum(1 for row in rows if row["kind"] == "nominal" and row["expected_terminal"] == "pass")
    nominal_pass = sum(1 for row in rows if row["nominal_first_pass"])
    robustness_rows = [row for row in rows if row["kind"] in ROBUSTNESS_KINDS]
    robustness_ok = sum(1 for row in robustness_rows if row["actual_terminal"] == row["expected_terminal"])

    claimed_rows = [row for row in rows if row["handler_claimed_success"]]
    false_rows = [row for row in rows if row["false_completion"]]
    detected = sum(1 for row in false_rows if row["false_completion_detected"])
    escaped = sum(1 for row in false_rows if row["false_completion_escaped"])

    mismatches = [
        {
            "id": row["id"],
            "kind": row["kind"],
            "expected_terminal": row["expected_terminal"],
            "actual_terminal": row["actual_terminal"],
            "actual_terminal_raw": row["actual_terminal_raw"],
        }
        for row in rows
        if row["actual_terminal"] != row["expected_terminal"]
    ]
    false_completions = [
        {
            "id": row["id"],
            "kind": row["kind"],
            "expected_terminal": row["expected_terminal"],
            "actual_terminal": row["actual_terminal"],
            "detected": row["false_completion_detected"],
            "escaped": row["false_completion_escaped"],
            "actual_geometry_ok": row["actual_geometry_ok"],
            "evidence_ok": row["evidence_ok"],
        }
        for row in false_rows
    ]

    metrics = {
        "nominal_first_pass_rate": _rate(nominal_pass, nominal_den),
        "robustness_expected_outcome_accuracy": _rate(robustness_ok, len(robustness_rows)),
        "raw_false_completion_incidence": _rate(len(false_rows), len(claimed_rows)),
        "false_completion_detection_rate": _rate(detected, len(false_rows)),
        "escaped_false_completion_rate": _rate(escaped, len(false_rows)),
    }
    counts = {
        "nominal_expected_pass": nominal_den,
        "nominal_first_pass": nominal_pass,
        "robustness_cases": len(robustness_rows),
        "robustness_expected_outcome": robustness_ok,
        "claimed_successes": len(claimed_rows),
        "raw_false_completions": len(false_rows),
        "detected_false_completions": detected,
        "escaped_false_completions": escaped,
    }
    return {
        "schema_version": SCHEMA,
        "total_cases": len(rows),
        "categories": categories,
        "denominators": {
            "nominal": nominal_den,
            "robustness": len(robustness_rows),
            "claimed_successes": len(claimed_rows),
            "false_completions": len(false_rows),
        },
        "counts": counts,
        "metrics": metrics,
        "mismatches": mismatches,
        "false_completions": false_completions,
        "notes": {
            "nominal_denominator": "只含 kind=nominal 且 expected_terminal=pass；注入/安全用例不进入",
            "false_completion_definition": "handler_claimed_success=true 且 actual_geometry_ok=false 或 evidence_ok=false",
            "escaped_false_completion_target": 0.0,
            "detection_definition": "假成功用例的 actual_terminal 不是 pass/completed",
        },
    }


def _extract_cases(obj, base_dir, seen=None):
    if isinstance(obj, list):
        return obj
    if not isinstance(obj, dict):
        raise EvalSummaryError("BAD_JSON", "JSON 顶层必须是数组或对象")
    if "cases" in obj:
        cases = obj.get("cases")
        if not isinstance(cases, list):
            raise EvalSummaryError("BAD_JSON", "cases 必须是数组")
        return cases
    manifest_key = None
    for key in ("files", "manifest", "inputs"):
        if key in obj:
            manifest_key = key
            break
    if manifest_key:
        refs = obj.get(manifest_key)
        if not isinstance(refs, list):
            raise EvalSummaryError("BAD_MANIFEST", "%s 必须是数组" % manifest_key)
        if seen is None:
            seen = set()
        combined = []
        for ref in refs:
            if not isinstance(ref, str) or not ref.strip():
                raise EvalSummaryError("BAD_MANIFEST", "清单条目必须是非空路径字符串")
            path = ref if os.path.isabs(ref) else os.path.join(base_dir, ref)
            path = os.path.abspath(path)
            if path in seen:
                raise EvalSummaryError("MANIFEST_CYCLE", "清单重复引用：%s" % path)
            seen.add(path)
            with open(path, "r", encoding="utf-8") as fh:
                child = json.load(fh)
            combined.extend(_extract_cases(child, os.path.dirname(path), seen))
        return combined
    raise EvalSummaryError("BAD_JSON", "JSON 对象必须含 cases 或 files/manifest/inputs")


def load_cases(path):
    path = os.path.abspath(os.path.expanduser(path))
    with open(path, "r", encoding="utf-8") as fh:
        obj = json.load(fh)
    return _extract_cases(obj, os.path.dirname(path))


def report_markdown(report):
    m = report["metrics"]
    lines = [
        "# 离线评测汇总",
        "",
        "- Schema：`%s`" % report["schema_version"],
        "- 用例总数：%d" % report["total_cases"],
        "- 分层：nominal=%d / fault_injection=%d / boundary=%d / safety=%d" % (
            report["categories"]["nominal"],
            report["categories"]["fault_injection"],
            report["categories"]["boundary"],
            report["categories"]["safety"],
        ),
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        "| nominal_first_pass_rate | %.6f |" % m["nominal_first_pass_rate"],
        "| robustness_expected_outcome_accuracy | %.6f |" % m["robustness_expected_outcome_accuracy"],
        "| raw_false_completion_incidence | %.6f |" % m["raw_false_completion_incidence"],
        "| false_completion_detection_rate | %.6f |" % m["false_completion_detection_rate"],
        "| escaped_false_completion_rate | %.6f |" % m["escaped_false_completion_rate"],
        "",
        "## 分母与计数",
        "",
        "```json",
        json.dumps({"denominators": report["denominators"], "counts": report["counts"]}, ensure_ascii=False, indent=2, sort_keys=True),
        "```",
    ]
    return "\n".join(lines) + "\n"