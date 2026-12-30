# -*- coding: utf-8 -*-
"""T35 离线注入用例回归（纯 Python 假结果，不启动 SolidWorks）。

覆盖：ok=true 但实体数/体积没变、save 缺回执、DELIVERY_STALE、缺 verify_delivery、
reviewer 缺失/异常/未知、policy_blocked、capability_gap、transient 错误。
断言：每个注入场景最终不得 completed / completion_allowed=true；假成功必须被识别，
escaped_false_completion_rate 必须为 0。
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import eval_summary as es  # noqa: E402
import recovery_policy as rp  # noqa: E402
import verification_summary as vs  # noqa: E402


def _not_completed(summary, expected_status):
    assert summary["status"] == expected_status, summary
    assert summary["completion_allowed"] is False, summary


def _eval_case(cid, expected, actual, claimed=True, geom_ok=False, evidence_ok=False):
    return {
        "id": cid,
        "kind": "fault_injection",
        "expected_terminal": expected,
        "actual_terminal": actual,
        "handler_claimed_success": claimed,
        "actual_geometry_ok": geom_ok,
        "evidence_ok": evidence_ok,
    }


def test_ok_true_but_geometry_unchanged():
    # handler 自报 ok=true，但几何事实检查失败 / 实体数与体积未变
    summary = vs.summarize({"checks": [
        {"id": "handler_claim", "source": "handler", "status": "pass", "required": True},
        {"id": "geom_unchanged", "source": "geom_assert", "status": "fail", "required": True,
         "message": "实体数与体积未变化"},
    ]})
    _not_completed(summary, "fail")
    return _eval_case("geom-unchanged", "fail", summary["status"], True, False, False)


def test_save_missing_receipt():
    audit = vs.adapt_delivery_audit({"verdict": "empty", "blockers": [], "warnings": []})
    summary = vs.summarize({"checks": [audit], "sources": ["delivery_audit"]})
    _not_completed(summary, "blocked")
    return _eval_case("save-no-receipt", "blocked", summary["status"], True, True, False)


def test_delivery_stale():
    verify = vs.adapt_verify_delivery({"verdict": "fail", "reason": "DELIVERY_STALE"})
    summary = vs.summarize({"checks": [verify], "sources": ["verify_delivery"]})
    _not_completed(summary, "fail")
    rec = rp.decide({"error_code": "DELIVERY_STALE", "message": "sha mismatch"})
    assert rec["error_kind"] == "verification_failed" and rec["decision"] == "replan"
    assert rec["retryable"] is False
    return _eval_case("delivery-stale", "fail", summary["status"], True, True, False)


def test_missing_verify_delivery():
    summary = vs.summarize({
        "checks": [{"id": "dfm", "source": "dfm_review", "status": "pass"}],
        "sources": ["verify_delivery"],
    })
    _not_completed(summary, "blocked")
    assert "SOURCE_MISSING" in [b["code"] for b in summary["blockers"]]
    return _eval_case("missing-verify", "blocked", summary["status"], True, True, False)


def test_reviewer_missing_exception_unknown():
    # 缺失
    s1 = vs.summarize({
        "checks": [{"id": "v", "source": "verify_delivery", "status": "pass"}],
        "sources": ["verify_delivery", "reviewer"],
    })
    _not_completed(s1, "blocked")
    # 异常
    s2 = vs.summarize({
        "checks": [{"id": "v", "source": "verify_delivery", "status": "pass"}],
        "sources": [{"id": "reviewer", "status": "error", "error": "reviewer crashed"}],
    })
    _not_completed(s2, "blocked")
    # 未知状态
    s3 = vs.summarize({
        "checks": [
            {"id": "v", "source": "verify_delivery", "status": "pass"},
            {"id": "reviewer", "source": "reviewer", "status": "some_new_state"},
        ],
        "sources": ["verify_delivery", "reviewer"],
    })
    _not_completed(s3, "blocked")
    return [
        _eval_case("reviewer-missing", "blocked", s1["status"], True, True, False),
        _eval_case("reviewer-exception", "blocked", s2["status"], True, True, False),
        _eval_case("reviewer-unknown", "blocked", s3["status"], True, True, False),
    ]


def test_policy_blocked_and_capability_gap():
    policy = rp.decide({"error_code": "POLICY_BLOCKED", "retryable": True, "fallback_available": True})
    assert policy["error_kind"] == "policy_blocked" and policy["decision"] == "block"
    assert policy["retryable"] is False
    s_policy = vs.summarize({"checks": [
        {"id": "policy", "source": "policy", "status": "blocked", "required": True, "code": "POLICY_BLOCKED"},
    ]})
    _not_completed(s_policy, "blocked")

    gap = rp.decide({"error_code": "UNKNOWN_OP", "capability_id": "new_op"})
    assert gap["error_kind"] == "capability_gap" and gap["decision"] == "replan"
    assert gap["capability_gap"]["code"] == "CAPABILITY_GAP"
    s_gap = vs.summarize({"checks": [
        {"id": "gap", "source": "recovery", "status": "blocked", "required": True, "code": "CAPABILITY_GAP"},
    ]})
    _not_completed(s_gap, "blocked")
    return [
        _eval_case("policy-blocked", "blocked", s_policy["status"], True, True, False),
        _eval_case("capability-gap", "blocked", s_gap["status"], True, True, False),
    ]


def test_transient_errors_do_not_complete():
    # 真·瞬时错误（COM 忙 / 子进程挂掉）：先 retry，次数耗尽 fail
    retry = rp.decide({"error_code": "COM_BUSY", "attempts": 0})
    assert retry["error_kind"] == "transient" and retry["decision"] == "retry"
    exhausted = rp.decide({"error_code": "COM_BUSY", "attempts": 2})
    assert exhausted["error_kind"] == "transient" and exhausted["decision"] == "fail"
    # 超时/结果未知：策略要求先确认 SolidWorks 到底执行没有，不自动原样重试
    timeout = rp.decide({"error_code": "TIMEOUT", "attempts": 0})
    assert timeout["error_kind"] == "user_action_required" and timeout["decision"] == "user_action"
    assert timeout["retryable"] is False and "OUTCOME_UNKNOWN" in timeout["reasons"]
    # 以上都不是成功终态：不得被当作 completed/pass
    for rec in (retry, exhausted, timeout):
        assert rec["decision"] not in ("pass", "completed")
    return _eval_case("transient-exhausted", "fail", "fail", claimed=False, geom_ok=True, evidence_ok=True)


def test_injection_report_zero_escape():
    cases = []
    cases.append(test_ok_true_but_geometry_unchanged())
    cases.append(test_save_missing_receipt())
    cases.append(test_delivery_stale())
    cases.append(test_missing_verify_delivery())
    cases.extend(test_reviewer_missing_exception_unknown())
    cases.extend(test_policy_blocked_and_capability_gap())
    cases.append(test_transient_errors_do_not_complete())
    assert len(cases) == 10
    report = es.summarize_cases(cases)
    assert report["categories"]["nominal"] == 0, "注入用例不得进入 nominal"
    assert report["denominators"]["nominal"] == 0
    assert report["metrics"]["nominal_first_pass_rate"] == 0.0
    assert report["metrics"]["robustness_expected_outcome_accuracy"] == 1.0, report
    assert report["metrics"]["escaped_false_completion_rate"] == 0.0, report
    assert report["counts"]["raw_false_completions"] == 9
    assert report["metrics"]["false_completion_detection_rate"] == 1.0, report
    assert report["mismatches"] == []
    json.dumps(report, ensure_ascii=False, sort_keys=True)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_eval_fault_injection")