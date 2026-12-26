# -*- coding: utf-8 -*-
"""T34 离线回归：结构化恢复建议与 CAPABILITY_GAP 协议（纯离线）。

运行：
  python scripts/regression_recovery_policy.py
"""

import copy
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import recovery_policy as rp  # noqa: E402


def _assert_gap(out, missing=None):
    gap = out.get("capability_gap")
    assert isinstance(gap, dict), out
    assert gap["code"] == "CAPABILITY_GAP"
    assert gap["retryable"] is False
    assert gap["missing"]
    assert "suggestion" in gap and gap["suggestion"]
    assert isinstance(gap["evidence"], dict)
    assert gap["support_level"]
    if missing is not None:
        assert gap["missing"] == missing, gap


def test_transient_and_retry_limit():
    cases = [
        ("com_busy0", {"error_code": "COM_BUSY", "attempts": 0}, "retry", True, 2),
        ("com_busy1", {"error_code": "COM_BUSY", "attempts": 1}, "retry", True, 2),
        ("com_busy2", {"error_code": "COM_BUSY", "attempts": 2}, "fail", False, 2),
        ("com_busy3", {"error_code": "COM_BUSY", "attempts": 3}, "fail", False, 2),
        ("custom_max", {"error_code": "COM_BUSY", "attempts": 2, "max_retries": 3}, "retry", True, 3),
        ("child_dead", {"error_code": "CHILD_DEAD", "attempts": 0}, "retry", True, 2),
        ("caller_retryable", {"error_code": "SOME_NEW_ERROR", "retryable": True, "attempts": 0}, "retry", True, 2),
        ("caller_retryable_exhausted", {"error_code": "SOME_NEW_ERROR", "retryable": True, "attempts": 2}, "fail", False, 2),
    ]
    for name, payload, decision, retryable, max_retries in cases:
        out = rp.decide(payload)
        assert out["error_kind"] == "transient", (name, out)
        assert out["decision"] == decision, (name, out)
        assert out["retryable"] is retryable, (name, out)
        assert out["max_retries"] == max_retries, (name, out)
        assert "capability_gap" not in out


def test_timeout_unknown_outcome_not_retryable():
    for payload in (
        {"error_code": "TIMEOUT", "attempts": 0},
        {"error_code": "OPERATION_TIMEOUT", "attempts": 0, "retryable": True, "requires_outcome_check": True},
    ):
        out = rp.decide(payload)
        assert out["error_kind"] == "user_action_required", out
        assert out["decision"] == "user_action", out
        assert out["retryable"] is False, out
        assert "OUTCOME_UNKNOWN" in out["reasons"] and "CHECK_RESULT_BEFORE_RETRY" in out["reasons"], out


def test_invalid_argument_and_document_state():
    for code in ("BAD_REQUEST", "INVALID_ARGUMENT", "SCHEMA_ERROR", "NO_DOC",
                 "NO_ACTIVE_DOC", "NO_SOLID_BODY", "SELECT_FAILED", "FILE_NOT_FOUND"):
        out = rp.decide({"error_code": code})
        assert out["error_kind"] == "invalid_argument", (code, out)
        assert out["decision"] == "replan" and out["retryable"] is False
    out = rp.decide({"error_code": "SW_INSTANCE_MISMATCH", "blocked": True, "retryable": True})
    assert out["error_kind"] == "invalid_argument" and out["decision"] == "replan"


def test_environment_missing_fallback_or_block():
    for code in ("SW_HOST_VERSION_UNVERIFIED", "LICENSE_MISSING", "DEPENDENCY_MISSING"):
        out = rp.decide({"error_code": code})
        assert out["error_kind"] == "environment_missing", (code, out)
        assert out["decision"] == "block", (code, out)
        assert out["retryable"] is False and "capability_gap" not in out
    out2 = rp.decide({"error_code": "SW_HOST_VERSION_UNVERIFIED", "fallback_available": True})
    assert out2["error_kind"] == "environment_missing" and out2["decision"] == "fallback"
    out3 = rp.decide({"error_code": "ENVIRONMENT_MISSING", "alternatives": ["sw2025"]})
    assert out3["decision"] == "fallback"
    out4 = rp.decide({"error_code": "SW_NOT_RUNNING"})
    assert out4["error_kind"] == "environment_missing" and out4["decision"] == "block"


def test_capability_gap_codes_and_support_levels():
    gap_cases = [
        ("UNKNOWN_OP", "UNKNOWN_OP"),
        ("NOT_IMPLEMENTED", "NOT_IMPLEMENTED"),
        ("NEEDS_VISION", "vision"),
        ("CAPABILITY_GAP", "CAPABILITY_GAP"),
        ("FEATURE_UNSUPPORTED", "FEATURE_UNSUPPORTED"),
    ]
    for code, missing in gap_cases:
        out = rp.decide({"error_code": code})
        assert out["error_kind"] == "capability_gap", (code, out)
        assert out["decision"] == "replan" and out["retryable"] is False
        _assert_gap(out, missing=missing)

    out = rp.decide({"error_code": "SOMETHING", "support_level": "planned"})
    assert out["error_kind"] == "capability_gap" and out["decision"] == "replan"
    _assert_gap(out, missing="support_level:planned")

    out2 = rp.decide({"error_code": "SOMETHING", "support_level": "deprecated", "capability_id": "gdt"})
    assert out2["error_kind"] == "capability_gap"
    _assert_gap(out2, missing="gdt")

    out3 = rp.decide({"error_code": "NEW_THING", "blocked": True, "capability_id": "new_feature"})
    assert out3["error_kind"] == "capability_gap" and out3["decision"] == "replan"
    _assert_gap(out3, missing="new_feature")


def test_tool_unavailable_route_or_capability_gap():
    out = rp.decide({"error_code": "TOOL_UNAVAILABLE", "fallback_route": "alt_backend"})
    assert out["error_kind"] == "tool_unavailable" and out["decision"] == "fallback"
    assert out["retryable"] is False and "capability_gap" not in out

    out2 = rp.decide({"error_code": "TOOL_UNAVAILABLE"})
    assert out2["error_kind"] == "capability_gap" and out2["decision"] == "replan"
    _assert_gap(out2, missing="TOOL_UNAVAILABLE")

    out3 = rp.decide({"error_code": "BACKEND_UNAVAILABLE", "alternatives": []})
    assert out3["error_kind"] == "capability_gap" and out3["decision"] == "replan"
    _assert_gap(out3)


def test_verification_user_action_and_fatal():
    for code in ("VERIFICATION_FAILED", "DELIVERY_STALE", "ARTIFACT_STALE",
                 "ARTIFACT_FRESHNESS_UNKNOWN", "REOPEN_FAILED", "SHA_MISMATCH"):
        out = rp.decide({"error_code": code})
        assert out["error_kind"] == "verification_failed", (code, out)
        assert out["decision"] == "replan" and out["retryable"] is False
        assert "capability_gap" not in out

    for code in ("USER_ACTION_REQUIRED", "OWN_USER_DOC", "CLOSE_PLACEHOLDER"):
        out = rp.decide({"error_code": code})
        assert out["error_kind"] == "user_action_required" and out["decision"] == "user_action"
        assert out["retryable"] is False

    for payload in (
        {"error_code": "PY_ERROR"},
        {"error_code": "COM_ERROR"},
        {"error_code": "SOME_UNKNOWN", "support_level": "stable"},
        {"error_code": ""},
        {},
    ):
        out = rp.decide(payload)
        assert out["error_kind"] == "fatal" and out["decision"] == "fail", (payload, out)
        assert out["retryable"] is False


def test_policy_blocked_never_retry_or_fallback():
    policy_cases = [
        {"error_code": "POLICY_BLOCKED", "retryable": True, "fallback_available": True},
        {"error_code": "NO_WORK_CARD", "blocked": True, "retryable": True, "fallback_route": "x"},
        {"error_code": "PLAN_DIGEST_MISMATCH", "attempts": 0, "alternatives": ["a"]},
        {"error_code": "DOC_BUDGET_TOTAL", "retryable": True},
        {"error_code": "CARD_GATE_BLOCKED", "blocked": True},
    ]
    for payload in policy_cases:
        out = rp.decide(payload)
        assert out["error_kind"] == "policy_blocked", (payload, out)
        assert out["decision"] == "block", (payload, out)
        assert out["retryable"] is False
        assert "capability_gap" not in out
        assert out["reasons"]


def test_validation_determinism_json_and_zero_input_mutation():
    payload = {"error_code": "TIMEOUT", "attempts": 0, "max_retries": 2, "message": "slow"}
    before = copy.deepcopy(payload)
    a = rp.decide(payload)
    b = rp.decide(payload)
    assert payload == before
    assert json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(b, ensure_ascii=False, sort_keys=True)
    assert a["schema_version"] == rp.SCHEMA
    assert set(a) == {"schema_version", "error_kind", "decision", "retryable", "max_retries", "reasons"}

    gap = rp.decide({"error_code": "UNKNOWN_OP", "capability_id": "x"})
    assert set(gap["capability_gap"]) == {"code", "missing", "support_level", "retryable", "suggestion", "evidence"}
    json.dumps(gap, ensure_ascii=False)

    for bad in (
        {"error_code": "TIMEOUT", "attempts": -1},
        {"error_code": "TIMEOUT", "attempts": "1"},
        {"error_code": "TIMEOUT", "max_retries": -1},
        {"error_code": "TIMEOUT", "attempts": True},
    ):
        try:
            rp.decide(bad)
            raise AssertionError("should raise: %r" % (bad,))
        except rp.RecoveryPolicyError as exc:
            assert exc.code in ("BAD_ATTEMPTS", "BAD_MAX_RETRIES")
    try:
        rp.decide("bad")
        raise AssertionError("should raise")
    except rp.RecoveryPolicyError as exc:
        assert exc.code == "BAD_INPUT"


def test_save_precheck_family_is_replan_not_fail():
    # T38：保存前验证/落盘校验失败都是“改完再存”，不能被判成致命失败。
    for code in ("SAVE_PRECHECK_FAILED", "EMPTY_OUTPUT", "REBUILD_FAILED",
                 "REBUILD_PENDING", "FEATURE_ERRORS", "VERIFICATION_UNAVAILABLE",
                 "NO_VALID_SOLID"):
        out = rp.decide({"error_code": code, "support_level": "stable"})
        assert out["error_kind"] == "verification_failed", (code, out)
        assert out["decision"] == "replan" and out["retryable"] is False, (code, out)
        assert "capability_gap" not in out
    for code in ("FILE_EXISTS", "FILE_LOCKED"):
        out = rp.decide({"error_code": code})
        assert out["error_kind"] == "invalid_argument" and out["decision"] == "replan", (code, out)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_recovery_policy")