# -*- coding: utf-8 -*-
"""T34 结构化恢复建议与 CAPABILITY_GAP 协议（纯离线，不碰 COM/网络/文件）。

只给上层一个可审计的决策建议，不自动 retry / fallback / replan，不改现有
sw_op 的返回语义，也不改变 plan_gate / 门禁的权威。

输入（dict）：
  error_code, message, retryable, blocked, support_level, capability_id,
  attempts, max_retries, fallback_available / fallback_route / alternatives

输出（dict）：
  schema_version, error_kind, decision, retryable, max_retries, reasons,
  capability_gap?（固定 code="CAPABILITY_GAP"）

决策枚举：retry | fallback | replan | user_action | block | fail
"""

from __future__ import annotations

SCHEMA = "sw-forge.recovery-policy.v1"
DEFAULT_MAX_RETRIES = 2
CAPABILITY_GAP_CODE = "CAPABILITY_GAP"

DECISIONS = ("retry", "fallback", "replan", "user_action", "block", "fail")
ERROR_KINDS = ("transient", "invalid_argument", "environment_missing", "capability_gap",
               "tool_unavailable", "verification_failed", "policy_blocked",
               "user_action_required", "fatal")

SUPPORTED_LEVELS = {"stable", "beta", "experimental"}

# 这些错误码即使调用方带了 blocked/retryable，也必须按策略阻断处理
_POLICY_CODES = {
    "POLICY_BLOCKED", "NO_WORK_CARD", "WORK_CARD_MISSING", "WORK_CARD_BLOCKED",
    "CARD_GATE", "CARD_GATE_BLOCKED", "PLAN_GATE_BLOCKED", "PLAN_DIGEST_MISMATCH",
    "PLAN_REQUIRED", "STALE_PLAN_DIGEST", "PLAN_GATE_REQUIRED", "DOC_BUDGET_TOTAL",
    "DOC_BUDGET", "GATE_BLOCKED", "FORBIDDEN", "PERMISSION_DENIED",
}

_USER_ACTION_CODES = {
    "USER_ACTION_REQUIRED", "NEED_USER_ACTION", "NEED_USER_CONFIRM", "USER_CONFIRM",
    "CONFIRM_REQUIRED", "OWN_USER_DOC", "OWNERSHIP_CONFIRM", "CLOSE_PLACEHOLDER",
    "PLACEHOLDER_DOC", "MANUAL_REVIEW_REQUIRED", "USER_REVIEW_REQUIRED",
    "WAIT_FOR_USER",
}

# 超时/结果未知：先确认 SolidWorks 里到底执行没有，不能自动原样重试。
_UNKNOWN_OUTCOME_CODES = {
    "OPERATION_TIMEOUT", "TIMEOUT",
}

_VERIFICATION_CODES = {
    "VERIFICATION_FAILED", "VERIFY_FAILED", "DELIVERY_STALE", "DELIVERY_VERIFY_FAILED",
    "ARTIFACT_STALE", "ARTIFACT_MISSING", "ARTIFACT_FRESHNESS_UNKNOWN", "STALE_DELIVERY",
    "REOPEN_FAILED", "VERIFY_MISMATCH", "DELIVERY_MISMATCH", "RECEIPT_STALE",
    "SHA_MISMATCH", "FRESH_VERIFY_FAILED",
    # 保存前验证/落盘校验失败（T38）：模型或输出不合格，改完再存，不是“别试了”。
    "SAVE_PRECHECK_FAILED", "EMPTY_OUTPUT", "REBUILD_FAILED", "REBUILD_PENDING",
    "FEATURE_ERRORS", "VERIFICATION_UNAVAILABLE", "NO_VALID_SOLID",
}

_INVALID_ARGUMENT_CODES = {
    "BAD_REQUEST", "INVALID_ARGUMENT", "SCHEMA_ERROR", "SCHEMA", "VALIDATION_ERROR",
    "VALIDATION_FAILED", "NO_DOC", "NO_ACTIVE_DOC", "NO_SOLID_BODY", "BODY_NOT_FOUND",
    "NO_COMPONENT", "SELECT_FAILED", "NO_FACE_AT_POINT", "FILE_NOT_FOUND",
    "SW_INSTANCE_MISMATCH", "SW_DOCUMENT_STATE_UNAVAILABLE", "TARGET_NOT_FOUND",
    "INVALID_PLAN", "BAD_PLAN",
    # 目标文档没给/给不准：补齐 doc 再提交，属于可重规划。
    "DOC_REQUIRED", "DOC_AMBIGUOUS", "DOC_NOT_OPEN", "DOC_TARGET_REQUIRED",
    # 目标路径不可用：换名/解锁后重来，不是环境缺失也不是死局。
    "FILE_EXISTS", "FILE_LOCKED",
}

_CAPABILITY_CODES = {
    "UNKNOWN_OP", "UNKNOWN_TOOL", "NO_SUCH_OP", "NO_SUCH_TOOL", "OP_NOT_FOUND",
    "TOOL_NOT_FOUND", "NOT_IMPLEMENTED", "NOT_SUPPORTED", "UNSUPPORTED",
    "CAPABILITY_GAP", "NEEDS_VISION", "FEATURE_UNSUPPORTED", "UNSUPPORTED_FEATURE",
    "METHOD_NOT_IMPLEMENTED",
}

_ENVIRONMENT_CODES = {
    "SW_HOST_VERSION_UNVERIFIED", "SW_NOT_RUNNING", "ENVIRONMENT_MISSING",
    "LICENSE_MISSING", "LICENSE_EXPIRED", "DEPENDENCY_MISSING", "VERSION_MISMATCH",
    "UNSUPPORTED_PLATFORM", "SW_COM_RESTORE_FAILED", "SW_COM_BATCH_FAILED",
}

_TOOL_UNAVAILABLE_CODES = {
    "TOOL_UNAVAILABLE", "BACKEND_UNAVAILABLE", "BACKEND_MISSING", "BRIDGE_OFFLINE",
    "BRIDGE_UNREACHABLE", "SW_BRIDGE_UNAVAILABLE", "NO_BACKEND",
    "CONNECTOR_UNAVAILABLE", "ROUTE_UNAVAILABLE",
}

_TRANSIENT_CODES = {
    "SW_COM_BUSY", "COM_BUSY", "BUSY", "SW_BUSY", "TEMP_UNAVAILABLE",
    "TEMPORARY_UNAVAILABLE", "RESOURCE_BUSY", "CHILD_DEAD",
}

_FATAL_CODES = {
    "PY_ERROR", "COM_ERROR", "SW_ERROR", "INTERNAL_ERROR", "UNKNOWN_ERROR", "FATAL",
}

_CAPABILITY_MISSING_ALIASES = {
    "NEEDS_VISION": "vision",
}


class RecoveryPolicyError(ValueError):
    """输入不合法；由调用方转成明确错误码。"""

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


def _as_nonneg_int(value, name, default):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RecoveryPolicyError("BAD_%s" % name.upper(), "%s 必须是非负整数" % name)
    return value


def _norm_code(raw):
    if raw is None:
        return ""
    text = str(raw).strip()
    for sep in ("：", ":"):
        if sep in text:
            text = text.split(sep, 1)[0].strip()
            break
    return text.upper().replace(" ", "_")


def _has_fallback(payload):
    if _as_bool(payload.get("fallback_available"), False):
        return True
    for key in ("fallback_route", "fallback", "alternatives", "routes"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return True
        if isinstance(val, (list, tuple, dict)) and len(val) > 0:
            return True
    return False


def _capability_gap(code, payload, missing):
    support = payload.get("support_level")
    support_text = str(support).strip().lower() if support is not None else "unknown"
    return {
        "code": CAPABILITY_GAP_CODE,
        "missing": str(missing),
        "support_level": support_text,
        "retryable": False,
        "suggestion": "先查 T14 能力预检 / lookup_api / 已有替代 op；仍缺失再补工具或文档；本模块不自动生成代码或执行未知工具",
        "evidence": {
            "error_code": code,
            "message": str(payload.get("message") or ""),
            "support_level": support_text,
            "blocked": _as_bool(payload.get("blocked"), False),
        },
    }


def decide(payload):
    """把一次错误/失败输入映射成结构化恢复建议。"""
    if not isinstance(payload, dict):
        raise RecoveryPolicyError("BAD_INPUT", "输入必须是对象")

    code = _norm_code(payload.get("error_code") if "error_code" in payload else payload.get("code"))
    support_raw = payload.get("support_level")
    support = str(support_raw).strip().lower() if support_raw is not None else ""
    attempts = _as_nonneg_int(payload.get("attempts"), "attempts", 0)
    max_retries = _as_nonneg_int(payload.get("max_retries"), "max_retries", DEFAULT_MAX_RETRIES)
    retryable_in = _as_bool(payload.get("retryable"), False)
    blocked_in = _as_bool(payload.get("blocked"), False)
    fallback_ok = _has_fallback(payload)
    capability_id = payload.get("capability_id")

    reasons = []
    error_kind = None
    decision = None
    capability_gap = None

    if code in _POLICY_CODES:
        error_kind = "policy_blocked"
        decision = "block"
        reasons = ["POLICY_BLOCKED_NEVER_RETRY_OR_FALLBACK"]
    elif code in _UNKNOWN_OUTCOME_CODES:
        error_kind = "user_action_required"
        decision = "user_action"
        reasons = ["OUTCOME_UNKNOWN", "CHECK_RESULT_BEFORE_RETRY"]
    elif code in _USER_ACTION_CODES:
        error_kind = "user_action_required"
        decision = "user_action"
        reasons = ["NEEDS_USER_OR_MANUAL_ACTION"]
    elif code in _VERIFICATION_CODES:
        error_kind = "verification_failed"
        decision = "replan"
        reasons = ["VERIFICATION_FAILED_NO_SUCCESS_REPORT"]
    elif code in _INVALID_ARGUMENT_CODES:
        error_kind = "invalid_argument"
        decision = "replan"
        reasons = ["ARGUMENT_OR_DOCUMENT_STATE_INVALID"]
    elif code in _CAPABILITY_CODES:
        error_kind = "capability_gap"
        decision = "replan"
        reasons = ["CAPABILITY_NOT_REGISTERED_OR_UNSUPPORTED"]
    elif support and support not in SUPPORTED_LEVELS:
        error_kind = "capability_gap"
        decision = "replan"
        reasons = ["SUPPORT_LEVEL_NOT_AVAILABLE"]
    elif code in _ENVIRONMENT_CODES:
        error_kind = "environment_missing"
        if fallback_ok:
            decision = "fallback"
            reasons = ["ENVIRONMENT_MISSING", "FALLBACK_AVAILABLE"]
        else:
            decision = "block"
            reasons = ["ENVIRONMENT_MISSING", "NO_FALLBACK_BACKEND"]
    elif code in _TOOL_UNAVAILABLE_CODES:
        if fallback_ok:
            error_kind = "tool_unavailable"
            decision = "fallback"
            reasons = ["TOOL_UNAVAILABLE", "FALLBACK_ROUTE_AVAILABLE"]
        else:
            error_kind = "capability_gap"
            decision = "replan"
            reasons = ["TOOL_UNAVAILABLE_NO_ROUTE"]
    elif code in _TRANSIENT_CODES:
        error_kind = "transient"
        if attempts < max_retries:
            decision = "retry"
            reasons = ["TRANSIENT_ERROR", "ATTEMPTS_BEFORE_LIMIT"]
        else:
            decision = "fail"
            reasons = ["TRANSIENT_RETRY_EXHAUSTED"]
    elif code in _FATAL_CODES:
        error_kind = "fatal"
        decision = "fail"
        reasons = ["FATAL_ERROR_NO_RETRY"]
    elif blocked_in:
        # 未知错误但调用方明确 blocked：按能力缺口交回重新规划，不自动重试
        error_kind = "capability_gap"
        decision = "replan"
        reasons = ["BLOCKED_UNCLASSIFIED_AS_CAPABILITY_GAP"]
    elif retryable_in:
        error_kind = "transient"
        if attempts < max_retries:
            decision = "retry"
            reasons = ["CALLER_MARKED_RETRYABLE", "ATTEMPTS_BEFORE_LIMIT"]
        else:
            decision = "fail"
            reasons = ["CALLER_MARKED_RETRYABLE", "TRANSIENT_RETRY_EXHAUSTED"]
    else:
        error_kind = "fatal"
        decision = "fail"
        reasons = ["UNKNOWN_ERROR_NO_AUTO_RETRY"]

    if error_kind == "capability_gap":
        missing = (str(capability_id).strip() if capability_id else "") or _CAPABILITY_MISSING_ALIASES.get(code) or code or "unknown_capability"
        if support and support not in SUPPORTED_LEVELS and not capability_id and not code:
            missing = "support_level:%s" % support
        elif support and support not in SUPPORTED_LEVELS and code not in _CAPABILITY_CODES and not capability_id:
            missing = "support_level:%s" % support
        capability_gap = _capability_gap(code, payload, missing)

    out_retryable = (decision == "retry") and error_kind == "transient"
    result = {
        "schema_version": SCHEMA,
        "error_kind": error_kind,
        "decision": decision,
        "retryable": out_retryable,
        "max_retries": max_retries,
        "reasons": reasons,
    }
    if capability_gap is not None:
        result["capability_gap"] = capability_gap
    return result


# 兼容更语义化的别名
classify_error = decide