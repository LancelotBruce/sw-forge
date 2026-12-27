# -*- coding: utf-8 -*-
"""T33 验证结论统一汇总与门禁降级规则（纯离线，不碰 COM，不读盘）。

只做“结论聚合 + 门禁判定”，不改写现有 verify_delivery / delivery_audit /
dfm_review / plan_gate 的判定逻辑：

  - 统一四态与优先级：blocked > fail > warn > pass；
  - required 的 fail / blocked 覆盖顶层 pass；optional 的 fail 降级为 warn；
  - 未知 / 空 / 缺失来源 / 执行异常一律 blocked；
  - 输出 completion_allowed，只有 status=pass 且 manual_review_required=false 才为 true；
  - 保留每条子检查的原始状态与证据，便于追责和人工复核。
"""

from __future__ import annotations

import copy

SCHEMA = "sw-forge.verification-summary.v1"
RULE = "blocked>fail>warn>pass"

_PASS_WORDS = {"pass", "passed", "ok", "success", "succeeded", "clear", "green"}
_WARN_WORDS = {"warn", "warning", "warnings", "review_required", "manual_review",
               "manual_review_required", "needs_review"}
_FAIL_WORDS = {"fail", "failed", "failure", "red"}
_BLOCKED_WORDS = {"blocked", "block", "missing", "empty", "retired", "unknown",
                  "unavailable", "not_run", "not_verified", "unverified", "error",
                  "exception", "timeout", "invalid", "cancelled", "skipped"}
_REVIEW_WORDS = {"review_required", "manual_review", "manual_review_required", "needs_review"}


class VerificationSummaryError(ValueError):
    """输入结构不合法；由调用方转成明确错误码。"""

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


def _map_status(raw):
    """返回 (mapped_status, known_status)。未知/空/None 一律 blocked。"""
    if raw is None:
        return "blocked", False
    text = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if not text:
        return "blocked", False
    if text in _PASS_WORDS:
        return "pass", True
    if text in _WARN_WORDS:
        return "warn", True
    if text in _FAIL_WORDS:
        return "fail", True
    if text in _BLOCKED_WORDS:
        return "blocked", True
    return "blocked", False


def _normalize_check(item, index):
    if not isinstance(item, dict):
        return {
            "id": "check[%d]" % index,
            "source": "unknown",
            "status": "blocked",
            "rawStatus": None,
            "required": True,
            "manual_review_required": False,
            "details": item,
            "message": "检查项不是对象，无法验证",
            "code": "INVALID_CHECK",
            "knownStatus": False,
        }
    raw = item.get("status")
    if raw is None and "verdict" in item:
        raw = item.get("verdict")
    mapped, known = _map_status(raw)
    raw_text = "" if raw is None else str(raw).strip().lower()
    required = _as_bool(item.get("required", True), default=True)
    manual = _as_bool(item.get("manual_review_required", False), default=False)
    if raw_text in _REVIEW_WORDS:
        manual = True
    if mapped == "warn":
        # WARN 需要确认：没有显式声明时也按需人工复核处理
        manual = True
    status = mapped
    downgraded_from = None
    if mapped == "fail" and not required:
        status = "warn"
        downgraded_from = "fail"
        manual = True
    out = {
        "id": str(item.get("id") or item.get("name") or ("check[%d]" % index)),
        "source": str(item.get("source") or item.get("module") or "unknown"),
        "status": status,
        "rawStatus": raw,
        "required": required,
        "manual_review_required": manual,
        "details": copy.deepcopy(item.get("details", {})),
        "message": str(item.get("message") or item.get("hint") or ""),
        "knownStatus": known,
    }
    if item.get("code"):
        out["code"] = str(item.get("code"))
    if downgraded_from:
        out["downgradedFrom"] = downgraded_from
    if raw is not None:
        out["rawStatusText"] = str(raw)
    return out


def summarize(payload):
    """聚合 `{checks:[...], sources:[...]}`，返回统一四态与门禁结果。"""
    if isinstance(payload, dict):
        checks_in = payload.get("checks")
        sources_in = payload.get("sources")
    elif isinstance(payload, list):
        checks_in = payload
        sources_in = None
    else:
        raise VerificationSummaryError("BAD_INPUT", "输入必须是对象或检查项列表")

    blockers = []
    warnings = []
    normalized = []
    present_refs = set()

    if checks_in is None:
        checks_in = []
    if not isinstance(checks_in, list):
        blockers.append({
            "id": "checks",
            "source": "verification_summary",
            "status": "blocked",
            "code": "INVALID_CHECKS",
            "message": "checks 必须是数组",
        })
        checks_in = []
    elif len(checks_in) == 0:
        blockers.append({
            "id": "no_checks",
            "source": "verification_summary",
            "status": "blocked",
            "code": "NO_CHECKS",
            "message": "没有任何验证检查项，无法判定完成",
        })

    for index, item in enumerate(checks_in):
        norm = _normalize_check(item, index)
        normalized.append(norm)
        present_refs.add(norm["id"])
        present_refs.add(norm["source"])
        if norm["status"] == "blocked":
            code = norm.get("code") or "CHECK_BLOCKED"
            if not norm["knownStatus"]:
                code = "UNKNOWN_CHECK_STATUS"
            blockers.append({
                "id": norm["id"],
                "source": norm["source"],
                "status": "blocked",
                "code": code,
                "rawStatus": norm.get("rawStatusText"),
                "message": norm["message"] or "检查项状态为 blocked/未知/空/执行异常，不能视为完成",
            })
        elif norm["status"] == "fail":
            blockers.append({
                "id": norm["id"],
                "source": norm["source"],
                "status": "fail",
                "code": norm.get("code") or "REQUIRED_CHECK_FAILED",
                "message": norm["message"] or "必需检查项失败",
            })
        elif norm["status"] == "warn":
            warning = {
                "id": norm["id"],
                "source": norm["source"],
                "status": "warn",
                "code": norm.get("code") or ("OPTIONAL_CHECK_FAILED" if norm.get("downgradedFrom") else "CHECK_WARNING"),
                "manual_review_required": bool(norm["manual_review_required"]),
                "message": norm["message"] or "检查项警告，需要人工确认",
            }
            warnings.append(warning)

    # sources 是“应当出现/已经执行”的来源清单；缺失或执行异常一律 blocked
    normalized_sources = []
    if sources_in is not None:
        if not isinstance(sources_in, list):
            blockers.append({
                "id": "sources",
                "source": "verification_summary",
                "status": "blocked",
                "code": "INVALID_SOURCES",
                "message": "sources 必须是数组",
            })
        else:
            for index, src in enumerate(sources_in):
                if isinstance(src, str):
                    sid = src.strip()
                    if not sid:
                        blockers.append({
                            "id": "source[%d]" % index,
                            "source": "verification_summary",
                            "status": "blocked",
                            "code": "INVALID_SOURCE",
                            "message": "来源名称为空",
                        })
                        continue
                    normalized_sources.append(sid)
                    if sid not in present_refs:
                        blockers.append({
                            "id": "source:%s" % sid,
                            "source": "verification_summary",
                            "status": "blocked",
                            "code": "SOURCE_MISSING",
                            "message": "缺少来源 %s 的检查结果" % sid,
                        })
                    continue

                if not isinstance(src, dict):
                    blockers.append({
                        "id": "source[%d]" % index,
                        "source": "verification_summary",
                        "status": "blocked",
                        "code": "INVALID_SOURCE",
                        "message": "来源条目必须是字符串或对象",
                    })
                    continue
                sid = str(src.get("id") or src.get("source") or src.get("name") or ("source[%d]" % index))
                normalized_sources.append(sid)
                has_error = bool(src.get("error"))
                src_status, known_src = _map_status(src.get("status")) if "status" in src else ("pass", True)
                if has_error or (src.get("ok") is False and src_status == "pass") or src_status == "blocked" or not known_src:
                    blockers.append({
                        "id": "source:%s" % sid,
                        "source": "verification_summary",
                        "status": "blocked",
                        "code": "SOURCE_UNAVAILABLE",
                        "message": "来源 %s 缺失或执行异常，无法验证" % sid,
                    })
                elif src_status == "fail":
                    blockers.append({
                        "id": "source:%s" % sid,
                        "source": "verification_summary",
                        "status": "blocked",
                        "code": "SOURCE_UNAVAILABLE",
                        "message": "来源 %s 执行失败，无法验证" % sid,
                    })
                elif src_status == "warn":
                    warnings.append({
                        "id": "source:%s" % sid,
                        "source": "verification_summary",
                        "status": "warn",
                        "code": "SOURCE_WARNING",
                        "manual_review_required": True,
                        "message": "来源 %s 返回警告，需要人工确认" % sid,
                    })
                elif sid not in present_refs:
                    blockers.append({
                        "id": "source:%s" % sid,
                        "source": "verification_summary",
                        "status": "blocked",
                        "code": "SOURCE_MISSING",
                        "message": "缺少来源 %s 的检查结果" % sid,
                    })

    has_blocked = any(row["status"] == "blocked" for row in blockers)
    has_fail = any(row["status"] == "fail" for row in blockers)
    if has_blocked:
        status = "blocked"
    elif has_fail:
        status = "fail"
    elif warnings:
        status = "warn"
    else:
        status = "pass"

    manual_flags = [bool(row.get("manual_review_required")) for row in normalized]
    manual_flags.extend(bool(row.get("manual_review_required")) for row in warnings)
    manual_review_required = any(manual_flags) or status == "warn"
    completion_allowed = (status == "pass" and not manual_review_required)

    counts = {
        "checks": len(normalized),
        "pass": sum(1 for row in normalized if row["status"] == "pass"),
        "warn": sum(1 for row in normalized if row["status"] == "warn"),
        "fail": sum(1 for row in normalized if row["status"] == "fail"),
        "blocked": sum(1 for row in normalized if row["status"] == "blocked"),
        "blockers": len(blockers),
        "warnings": len(warnings),
    }
    return {
        "schema_version": SCHEMA,
        "status": status,
        "completion_allowed": completion_allowed,
        "manual_review_required": manual_review_required,
        "blockers": blockers,
        "warnings": warnings,
        "checks": normalized,
        "sources": normalized_sources,
        "rule": RULE,
        "counts": counts,
    }


def adapt_verify_delivery(result, required=True, check_id="verify_delivery"):
    """verify_delivery 只读适配：pass→pass, warn→warn+人工复核, fail→fail，其余 blocked。"""
    if not isinstance(result, dict):
        return {
            "id": check_id, "source": "verify_delivery", "status": "blocked",
            "required": bool(required), "manual_review_required": False,
            "details": result, "message": "verify_delivery 结果不是对象",
        }
    raw = result.get("verdict")
    if raw is None:
        raw = result.get("status")
    text = "" if raw is None else str(raw).strip().lower()
    out = {
        "id": check_id,
        "source": "verify_delivery",
        "required": bool(required),
        "manual_review_required": text in ("warn", "warning", "review_required"),
        "details": copy.deepcopy(result),
    }
    if text in ("pass", "passed", "ok"):
        out["status"] = "pass"
        out["message"] = "verify_delivery 通过"
    elif text in ("warn", "warning"):
        out["status"] = "warn"
        out["message"] = "verify_delivery 返回 warn，需要人工复核"
    elif text in ("fail", "failed"):
        out["status"] = "fail"
        out["message"] = "verify_delivery 失败"
    else:
        out["status"] = "blocked"
        out["code"] = "VERIFY_DELIVERY_UNKNOWN"
        out["message"] = "verify_delivery 没有可识别的 verdict"
    return out


def adapt_delivery_audit(result, required=True, check_id="delivery_audit"):
    """delivery_audit 只读适配：blockers→fail, warnings→warn, empty/retired→blocked。"""
    if not isinstance(result, dict):
        return {
            "id": check_id, "source": "delivery_audit", "status": "blocked",
            "required": bool(required), "manual_review_required": False,
            "details": result, "message": "delivery_audit 结果不是对象",
        }
    verdict = str(result.get("verdict") or "").strip().lower()
    blockers = result.get("blockers") or []
    warnings = result.get("warnings") or []
    retired = bool(result.get("retired")) or verdict == "retired"
    out = {
        "id": check_id,
        "source": "delivery_audit",
        "required": bool(required),
        "details": copy.deepcopy(result),
    }
    if retired:
        out.update(status="blocked", code="DELIVERY_AUDIT_RETIRED",
                   message="delivery_audit 为 retired，无有效交付证据", manual_review_required=False)
    elif verdict == "empty":
        out.update(status="blocked", code="DELIVERY_AUDIT_EMPTY",
                   message="delivery_audit 为 empty，无有效交付证据", manual_review_required=False)
    elif blockers or verdict == "fail":
        out.update(status="fail", code="DELIVERY_AUDIT_FAILED",
                   message="delivery_audit 存在阻断项", manual_review_required=False)
    elif warnings or verdict == "warn":
        out.update(status="warn", code="DELIVERY_AUDIT_WARN",
                   message="delivery_audit 存在警告，需要人工确认", manual_review_required=True)
    elif verdict == "pass":
        out.update(status="pass", message="delivery_audit 通过", manual_review_required=False)
    else:
        out.update(status="blocked", code="DELIVERY_AUDIT_UNKNOWN",
                   message="delivery_audit 没有可识别的 verdict", manual_review_required=False)
    return out


def adapt_dfm_review(result, required=True, check_id="dfm_review"):
    """dfm_review 只读适配：blocked→blocked, review_required→warn+人工复核。"""
    if not isinstance(result, dict):
        return {
            "id": check_id, "source": "dfm_review", "status": "blocked",
            "required": bool(required), "manual_review_required": False,
            "details": result, "message": "dfm_review 结果不是对象",
        }
    raw = result.get("status")
    if raw is None:
        raw = result.get("verdict")
    text = "" if raw is None else str(raw).strip().lower()
    out = {
        "id": check_id,
        "source": "dfm_review",
        "required": bool(required),
        "details": copy.deepcopy(result),
    }
    if text == "blocked":
        out.update(status="blocked", code="DFM_REVIEW_BLOCKED",
                   message="dfm_review 被阻断", manual_review_required=False)
    elif text == "review_required":
        out.update(status="warn", code="DFM_REVIEW_REVIEW_REQUIRED",
                   message="dfm_review 需要工程师复核", manual_review_required=True)
    elif text in ("pass", "passed", "ok"):
        out.update(status="pass", message="dfm_review 通过", manual_review_required=False)
    elif text in ("warn", "warning"):
        out.update(status="warn", message="dfm_review 警告，需要人工确认", manual_review_required=True)
    elif text in ("fail", "failed"):
        out.update(status="fail", code="DFM_REVIEW_FAILED",
                   message="dfm_review 失败", manual_review_required=False)
    else:
        out.update(status="blocked", code="DFM_REVIEW_UNKNOWN",
                   message="dfm_review 状态未知/为空", manual_review_required=False)
    return out


def adapt_artifact_freshness(result, required=True, check_id="artifact_freshness"):
    """T32 artifact_ledger.diff_artifacts 只读适配：pass/warn/fail，其余 blocked。"""
    if not isinstance(result, dict):
        return {
            "id": check_id, "source": "artifact_freshness", "status": "blocked",
            "required": bool(required), "manual_review_required": False,
            "details": result, "message": "artifact freshness 结果不是对象",
        }
    verdict = str(result.get("verdict") or "").strip().lower()
    out = {
        "id": check_id,
        "source": "artifact_freshness",
        "required": bool(required),
        "details": copy.deepcopy(result),
    }
    if verdict == "pass" and not result.get("manual_review_required"):
        out.update(status="pass", message="交付物文件级新鲜度通过", manual_review_required=False)
    elif verdict == "warn":
        out.update(status="warn", code="ARTIFACT_FRESHNESS_UNKNOWN",
                   message="交付物新鲜度无法确认，需要人工复核", manual_review_required=True)
    elif verdict == "fail":
        out.update(status="fail", code="ARTIFACT_FRESHNESS_FAILED",
                   message="交付物过期或缺失", manual_review_required=False)
    else:
        out.update(status="blocked", code="ARTIFACT_FRESHNESS_UNKNOWN",
                   message="交付物新鲜度结果不可识别，不能视为完成", manual_review_required=False)
    return out


_BLOCKED_ROW_STATUS = {"missing", "stale", "retired", "empty", "unknown", "blocked",
                       "not_verified", "unverified", "skipped"}
_SOFT_MISSING = {"missing", "stale"}


def adapt_result_rows(rows, source, required=True):
    """把 op 自带 checks 行（`id/ok/status/detail`）映射成聚合器检查项。

    只读适配：`ok` 缺失或状态为 missing/stale/retired/empty/unknown 一律 blocked；
    `ok=False` 或 status=fail → fail；status=warn → warn + 人工复核。
    """
    if not isinstance(rows, list):
        return [{
            "id": source, "source": source, "status": "blocked",
            "required": bool(required), "manual_review_required": False,
            "code": "INVALID_CHECKS", "message": "%s 的 checks 不是数组" % source,
        }]
    out = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            out.append({
                "id": "%s[%d]" % (source, index), "source": source, "status": "blocked",
                "required": bool(required), "manual_review_required": False,
                "code": "INVALID_CHECK", "message": "检查项不是对象",
            })
            continue
        cid = str(row.get("id") or "%s[%d]" % (source, index))
        raw = row.get("status")
        text = "" if raw is None else str(raw).strip().lower()
        ok = row.get("ok")
        detail = row.get("detail") or row.get("label") or row.get("message") or ""
        item = {
            "id": cid, "source": source, "required": bool(required),
            "details": {"ok": ok, "status": text, "detail": detail},
        }
        if text in _SOFT_MISSING and not required and ok is False:
            # 可选检查缺证据：不阻断，但必须人工确认（降级为 warn）
            item.update(status="warn", code="CHECK_EVIDENCE_MISSING",
                        message=detail or "可选检查缺少证据（%s），需要人工确认" % text,
                        manual_review_required=True)
        elif text in _BLOCKED_ROW_STATUS or ok is None:
            item.update(status="blocked", code="CHECK_EVIDENCE_MISSING",
                        message=detail or "检查项缺少有效证据（%s）" % (text or "no-status"),
                        manual_review_required=False)
        elif text == "warn":
            item.update(status="warn", code="CHECK_WARNING",
                        message=detail or "检查项警告，需要人工确认",
                        manual_review_required=True)
        elif ok is False or text in ("fail", "failed"):
            item.update(status="fail", code="CHECK_FAILED",
                        message=detail or "检查项失败", manual_review_required=False)
        else:
            item.update(status="pass", manual_review_required=False)
            if detail:
                item["message"] = detail
        out.append(item)
    return out
