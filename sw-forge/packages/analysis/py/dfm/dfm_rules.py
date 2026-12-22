"""@brief DFM/DRC JSON 规则包的校验、安全装载与按工艺合并。

规则包只保存阈值、状态级别和可读文案，不执行任何代码。默认内置规则包位于
``rules/``；调用方可通过 ``rule_packs`` 传入自定义 JSON 文件或内存对象，同 id
规则包覆盖内置包，同 id 规则覆盖旧规则。报告会记录每个规则包的 sha256，
确保结论可追溯。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable


RULE_SCHEMA = "cadstudio.dfm-rules"
RULE_VERSION = "1.0"
MAX_RULE_PACK_BYTES = 1024 * 1024
RULE_DIR = Path(__file__).resolve().parent / "rules"
PACK_STATES = {"active", "reserved"}
STATUSES = {"pass", "warning", "fail"}
SEVERITIES = {"critical", "high", "medium", "low"}
RULE_TYPES = {
    "min_value",
    "max_value",
    "range",
    "field_present",
    "field_positive",
    "ratio_min",
    "ratio_max",
    "holes_min",
    "envelope_fit",
}
TOP_LEVEL_FIELDS = {
    "schema", "version", "id", "source", "processes", "description", "state", "rules",
}
SOURCE_FIELDS = {"type", "name", "revision", "reference"}
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FIELD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_COMMON_RULE_FIELDS = {
    "type", "severity", "passStatus", "failStatus", "missingStatus",
    "passMessage", "failMessage", "missingMessage", "whenPresent",
    "thresholdField", "subprocessField", "subprocessThresholds", "detailKey",
    "processes",
}
_TYPE_RULE_FIELDS = {
    "min_value": {"field", "threshold"},
    "max_value": {"field", "threshold"},
    "range": {"field", "min", "max"},
    "field_present": {"field"},
    "field_positive": {"field"},
    "ratio_min": {"field", "compareField", "ratio"},
    "ratio_max": {"field", "compareField", "ratio"},
    "holes_min": {"threshold", "terms"},
    "envelope_fit": {"field"},
}


class DfmRuleError(ValueError):
    """@brief 表示规则包不可信、格式无效或合并后矛盾。"""


def _canonical_hash(payload: dict[str, Any]) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _finite_number(value: Any, label: str, *, allow_zero: bool = True) -> float:
    if isinstance(value, bool):
        raise DfmRuleError(f"{label} 必须是数字，不能是 boolean。")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise DfmRuleError(f"{label} 必须是数字。") from exc
    if number != number or number in (float("inf"), float("-inf")):
        raise DfmRuleError(f"{label} 必须是有限数字。")
    if number < 0 or (number == 0 and not allow_zero):
        raise DfmRuleError(f"{label} 必须{'为非负数' if allow_zero else '为正数'}。")
    return number


def _validate_field_name(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not _FIELD_NAME.fullmatch(text):
        raise DfmRuleError(f"{label} 字段名不合法: {value!r}")
    return text


def _validate_status(value: Any, label: str, default: str) -> str:
    text = str(value if value is not None else default).strip()
    if text not in STATUSES:
        raise DfmRuleError(f"{label} 必须是 {sorted(STATUSES)} 之一。")
    return text


def _validate_message(value: Any, label: str, *, required: bool) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise DfmRuleError(f"{label} 不能为空。")
    return text


def _validate_rule(rule_id: str, payload: Any) -> dict[str, Any]:
    if not _IDENTIFIER.fullmatch(rule_id):
        raise DfmRuleError(f"规则 id 不合法: {rule_id!r}")
    if not isinstance(payload, dict):
        raise DfmRuleError(f"规则 {rule_id} 必须是 object。")
    rule_type = str(payload.get("type") or "").strip()
    if rule_type not in RULE_TYPES:
        raise DfmRuleError(f"规则 {rule_id} 的 type 不受支持: {rule_type!r}")
    allowed = _COMMON_RULE_FIELDS | _TYPE_RULE_FIELDS[rule_type]
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise DfmRuleError(f"规则 {rule_id} 含未知字段: {', '.join(unknown)}")

    normalized: dict[str, Any] = {"type": rule_type}
    severity = str(payload.get("severity") or "").strip()
    if severity not in SEVERITIES:
        raise DfmRuleError(f"规则 {rule_id} 的 severity 必须是 {sorted(SEVERITIES)} 之一。")
    normalized["severity"] = severity
    normalized["passStatus"] = _validate_status(payload.get("passStatus"), f"规则 {rule_id}.passStatus", "pass")
    normalized["failStatus"] = _validate_status(payload.get("failStatus"), f"规则 {rule_id}.failStatus", "fail")
    normalized["missingStatus"] = _validate_status(
        payload.get("missingStatus"), f"规则 {rule_id}.missingStatus", normalized["failStatus"]
    )
    normalized["passMessage"] = _validate_message(
        payload.get("passMessage"), f"规则 {rule_id}.passMessage", required=True
    )
    normalized["failMessage"] = _validate_message(
        payload.get("failMessage"), f"规则 {rule_id}.failMessage", required=True
    )
    normalized["missingMessage"] = _validate_message(
        payload.get("missingMessage") or payload.get("failMessage"),
        f"规则 {rule_id}.missingMessage",
        required=True,
    )
    when_present = payload.get("whenPresent")
    if when_present is not None:
        if not isinstance(when_present, list) or not when_present:
            raise DfmRuleError(f"规则 {rule_id}.whenPresent 必须是非空字段数组。")
        normalized["whenPresent"] = [
            _validate_field_name(item, f"规则 {rule_id}.whenPresent") for item in when_present
        ]
    if "detailKey" in payload:
        normalized["detailKey"] = _validate_field_name(payload["detailKey"], f"规则 {rule_id}.detailKey")
    rule_processes = payload.get("processes")
    if rule_processes is not None:
        if not isinstance(rule_processes, list) or not rule_processes:
            raise DfmRuleError(f"规则 {rule_id}.processes 必须是非空数组。")
        normalized_rule_processes: list[str] = []
        for item in rule_processes:
            proc = str(item or "").strip()
            if not _IDENTIFIER.fullmatch(proc):
                raise DfmRuleError(f"规则 {rule_id}.processes 含非法工艺名: {item!r}")
            normalized_rule_processes.append(proc)
        if len(set(normalized_rule_processes)) != len(normalized_rule_processes):
            raise DfmRuleError(f"规则 {rule_id}.processes 不得重复。")
        normalized["processes"] = normalized_rule_processes

    def require_field(key: str) -> str:
        if key not in payload:
            raise DfmRuleError(f"规则 {rule_id} 缺少 {key}。")
        return _validate_field_name(payload[key], f"规则 {rule_id}.{key}")

    if rule_type in {"min_value", "max_value"}:
        normalized["field"] = require_field("field")
        has_threshold = "threshold" in payload
        has_threshold_field = "thresholdField" in payload
        if not has_threshold and not has_threshold_field:
            raise DfmRuleError(f"规则 {rule_id} 需要 threshold 或 thresholdField。")
        if has_threshold:
            normalized["threshold"] = _finite_number(payload["threshold"], f"规则 {rule_id}.threshold")
        if has_threshold_field:
            normalized["thresholdField"] = _validate_field_name(
                payload["thresholdField"], f"规则 {rule_id}.thresholdField"
            )
        if "subprocessThresholds" in payload:
            if not has_threshold:
                raise DfmRuleError(f"规则 {rule_id}.subprocessThresholds 需要同时提供 threshold。")
            sub = payload["subprocessThresholds"]
            if not isinstance(sub, dict) or not sub:
                raise DfmRuleError(f"规则 {rule_id}.subprocessThresholds 必须是非空 object。")
            normalized["subprocessThresholds"] = {
                str(key).strip().lower(): _finite_number(value, f"规则 {rule_id}.subprocessThresholds.{key}")
                for key, value in sub.items()
                if str(key).strip()
            }
            normalized["subprocessField"] = _validate_field_name(
                payload.get("subprocessField", "subProcess"), f"规则 {rule_id}.subprocessField"
            )
    elif rule_type == "range":
        normalized["field"] = require_field("field")
        for key in ("min", "max"):
            if key not in payload:
                raise DfmRuleError(f"规则 {rule_id} 缺少 {key}。")
            normalized[key] = _finite_number(payload[key], f"规则 {rule_id}.{key}")
        if normalized["min"] > normalized["max"]:
            raise DfmRuleError(f"规则 {rule_id} 的 min 大于 max。")
    elif rule_type in {"field_present", "field_positive", "envelope_fit"}:
        normalized["field"] = require_field("field")
    elif rule_type in {"ratio_min", "ratio_max"}:
        normalized["field"] = require_field("field")
        normalized["compareField"] = require_field("compareField")
        if "ratio" not in payload:
            raise DfmRuleError(f"规则 {rule_id} 缺少 ratio。")
        normalized["ratio"] = _finite_number(payload["ratio"], f"规则 {rule_id}.ratio", allow_zero=False)
    elif rule_type == "holes_min":
        has_threshold = "threshold" in payload
        has_threshold_field = "thresholdField" in payload
        has_terms = "terms" in payload
        if not (has_threshold or has_threshold_field or has_terms):
            raise DfmRuleError(f"规则 {rule_id} 需要 threshold、thresholdField 或 terms。")
        if has_threshold:
            normalized["threshold"] = _finite_number(payload["threshold"], f"规则 {rule_id}.threshold")
        if has_threshold_field:
            normalized["thresholdField"] = _validate_field_name(
                payload["thresholdField"], f"规则 {rule_id}.thresholdField"
            )
        if has_terms:
            terms = payload["terms"]
            if not isinstance(terms, list) or not terms:
                raise DfmRuleError(f"规则 {rule_id}.terms 必须是非空数组。")
            normalized_terms: list[dict[str, Any]] = []
            for index, term in enumerate(terms):
                if not isinstance(term, dict):
                    raise DfmRuleError(f"规则 {rule_id}.terms[{index}] 必须是 object。")
                if "const" in term:
                    if set(term) != {"const"}:
                        raise DfmRuleError(f"规则 {rule_id}.terms[{index}] 的 const 项不得带其他字段。")
                    normalized_terms.append({"const": _finite_number(term["const"], f"规则 {rule_id}.terms[{index}].const")})
                elif "field" in term and "ratio" in term:
                    if set(term) - {"field", "ratio"}:
                        raise DfmRuleError(f"规则 {rule_id}.terms[{index}] 含未知字段。")
                    normalized_terms.append({
                        "field": _validate_field_name(term["field"], f"规则 {rule_id}.terms[{index}].field"),
                        "ratio": _finite_number(term["ratio"], f"规则 {rule_id}.terms[{index}].ratio"),
                    })
                else:
                    raise DfmRuleError(f"规则 {rule_id}.terms[{index}] 必须是 {{const}} 或 {{field, ratio}}。")
            normalized["terms"] = normalized_terms
    return normalized


def validate_rule_pack(payload: Any) -> dict[str, Any]:
    """@brief 严格校验并规范化单个 DFM 规则包。"""
    if not isinstance(payload, dict):
        raise DfmRuleError("DFM 规则包必须是 JSON object。")
    unknown = sorted(set(payload) - TOP_LEVEL_FIELDS)
    if unknown:
        raise DfmRuleError("DFM 规则包含未知顶层字段: " + ", ".join(unknown))
    for field in ("schema", "version", "id", "source", "processes"):
        if field not in payload:
            raise DfmRuleError(f"DFM 规则包缺少必填字段 {field}。")
    if payload.get("schema") != RULE_SCHEMA or str(payload.get("version")) != RULE_VERSION:
        raise DfmRuleError(f"仅支持 {RULE_SCHEMA} {RULE_VERSION}。")
    pack_id = str(payload.get("id") or "")
    if not _IDENTIFIER.fullmatch(pack_id):
        raise DfmRuleError("DFM 规则包 id 只能包含字母、数字、点、下划线和连字符。")

    source = payload.get("source")
    if not isinstance(source, dict):
        raise DfmRuleError("DFM 规则包 source 必须是 object。")
    unknown_source = sorted(set(source) - SOURCE_FIELDS)
    if unknown_source:
        raise DfmRuleError("DFM 规则包 source 含未知字段: " + ", ".join(unknown_source))
    if not str(source.get("type") or "").strip() or not str(source.get("name") or "").strip():
        raise DfmRuleError("DFM 规则包 source 必须包含非空 type 和 name。")

    processes = payload.get("processes")
    if not isinstance(processes, list) or not processes:
        raise DfmRuleError("DFM 规则包 processes 必须是非空数组。")
    normalized_processes: list[str] = []
    for item in processes:
        proc = str(item or "").strip()
        if not _IDENTIFIER.fullmatch(proc):
            raise DfmRuleError(f"DFM 规则包 processes 含非法工艺名: {item!r}")
        normalized_processes.append(proc)
    if len(set(normalized_processes)) != len(normalized_processes):
        raise DfmRuleError("DFM 规则包 processes 不得重复。")

    state = str(payload.get("state") or "active").strip()
    if state not in PACK_STATES:
        raise DfmRuleError(f"DFM 规则包 state 必须是 {sorted(PACK_STATES)} 之一。")
    rules_payload = payload.get("rules")
    if rules_payload is None:
        rules_payload = {}
    if not isinstance(rules_payload, dict):
        raise DfmRuleError("DFM 规则包 rules 必须是 object。")
    if state == "active" and not rules_payload:
        raise DfmRuleError("active 规则包必须至少包含一条规则。")
    normalized_rules = {
        str(rule_id): _validate_rule(str(rule_id), rule)
        for rule_id, rule in rules_payload.items()
    }

    normalized: dict[str, Any] = {
        "schema": RULE_SCHEMA,
        "version": RULE_VERSION,
        "id": pack_id,
        "source": {key: source[key] for key in sorted(source) if source[key] not in (None, "")},
        "processes": normalized_processes,
        "state": state,
        "rules": normalized_rules,
    }
    if str(payload.get("description") or "").strip():
        normalized["description"] = str(payload["description"]).strip()
    normalized["sha256"] = _canonical_hash(normalized)
    return normalized


def _resolve_pack_path(path: Path, allowed_root: Path | None) -> Path:
    raw = Path(path).expanduser()
    if raw.is_absolute():
        resolved = raw.resolve()
    else:
        if allowed_root is None:
            raise DfmRuleError("相对规则包路径必须提供 allowed_root。")
        root = allowed_root.expanduser().resolve()
        resolved = (root / raw).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise DfmRuleError("相对规则包路径逃逸 allowed_root，已拒绝。") from exc
    if resolved.suffix.lower() != ".json" or not resolved.is_file():
        raise DfmRuleError("DFM 规则包必须是存在的 .json 文件。")
    if resolved.stat().st_size > MAX_RULE_PACK_BYTES:
        raise DfmRuleError("DFM 规则包超过 1 MiB 安全上限。")
    return resolved


def load_rule_pack(value: str | Path | dict[str, Any], *, allowed_root: Path | None = None) -> dict[str, Any]:
    """@brief 从内存对象或受限 JSON 文件装载规则包。"""
    if isinstance(value, dict):
        return validate_rule_pack(value)
    path = _resolve_pack_path(Path(value), allowed_root)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DfmRuleError(f"无法读取 DFM 规则包: {exc}") from exc
    pack = validate_rule_pack(payload)
    pack["packPath"] = str(path)
    pack["fileSha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return pack


def load_rule_packs(
    values: Iterable[str | Path | dict[str, Any]] | None,
    *,
    allowed_root: Path | None = None,
) -> list[dict[str, Any]]:
    """@brief 装载自定义规则包并拒绝同批重复 ID。"""
    packs = [load_rule_pack(value, allowed_root=allowed_root) for value in (values or [])]
    ids = [pack["id"] for pack in packs]
    if len(ids) != len(set(ids)):
        raise DfmRuleError("DFM 规则包 id 不得重复。")
    return packs


def load_builtin_rule_packs() -> list[dict[str, Any]]:
    """@brief 按文件名稳定装载内置规则包。"""
    if not RULE_DIR.is_dir():
        raise DfmRuleError(f"内置 DFM 规则包目录不存在: {RULE_DIR}")
    packs: list[dict[str, Any]] = []
    for path in sorted(RULE_DIR.glob("*.json")):
        packs.append(load_rule_pack(path))
    ids = [pack["id"] for pack in packs]
    if len(ids) != len(set(ids)):
        raise DfmRuleError("内置 DFM 规则包 id 不得重复。")
    return packs


def combine_rule_packs(
    builtin_packs: list[dict[str, Any]],
    custom_packs: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """@brief 内置包与自定义包合并；自定义同 ID 包覆盖内置包。"""
    ordered: list[dict[str, Any]] = []
    by_id: dict[str, int] = {}
    for pack in builtin_packs:
        by_id[pack["id"]] = len(ordered)
        ordered.append(pack)
    for pack in custom_packs or []:
        if pack["id"] in by_id:
            ordered[by_id[pack["id"]]] = pack
        else:
            by_id[pack["id"]] = len(ordered)
            ordered.append(pack)
    return ordered


def merge_rule_packs(
    packs: list[dict[str, Any]], process: str
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """@brief 选定适用于指定工艺的规则，按包顺序合并（后加载同 ID 规则覆盖）。"""
    effective: dict[str, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for pack in packs:
        active = pack.get("state", "active") == "active"
        applicable = active and process in pack["processes"]
        record = {
            "id": pack["id"],
            "schema": pack["schema"],
            "version": pack["version"],
            "state": pack.get("state", "active"),
            "source": pack["source"],
            "sha256": pack["sha256"],
            "fileSha256": pack.get("fileSha256"),
            "processes": pack["processes"],
            "applicable": applicable,
            "appliedRules": [],
        }
        if not applicable:
            if not active:
                record["reason"] = "规则包处于 reserved 状态，未参与判断。"
            else:
                record["reason"] = f"规则包不适用于 {process}。"
            records.append(record)
            continue
        for rule_id, rule in pack["rules"].items():
            rule_processes = rule.get("processes")
            if rule_processes and process not in rule_processes:
                continue
            merged = dict(rule)
            merged["_packId"] = pack["id"]
            merged["_packSha256"] = pack["sha256"]
            effective[rule_id] = merged
            record["appliedRules"].append(rule_id)
        records.append(record)
    return effective, records


def list_builtin_rule_packs() -> list[dict[str, Any]]:
    """@brief 返回内置规则包摘要，供 dfm_profiles 展示。"""
    items: list[dict[str, Any]] = []
    for path in sorted(RULE_DIR.glob("*.json")):
        try:
            pack = load_rule_pack(path)
        except DfmRuleError as exc:
            items.append({"file": path.name, "error": str(exc)})
            continue
        items.append({
            "id": pack["id"],
            "file": path.name,
            "state": pack.get("state", "active"),
            "processes": pack["processes"],
            "description": pack.get("description", ""),
            "ruleIds": sorted(pack["rules"]),
            "sha256": pack["sha256"],
        })
    return items


__all__ = [
    "DfmRuleError",
    "RULE_DIR",
    "RULE_SCHEMA",
    "RULE_VERSION",
    "combine_rule_packs",
    "list_builtin_rule_packs",
    "load_builtin_rule_packs",
    "load_rule_pack",
    "load_rule_packs",
    "merge_rule_packs",
    "validate_rule_pack",
]