# -*- coding: utf-8 -*-
"""T65 稳定契约名与中文展示名分层（纯离线，零 COM）。

边界（契约层 vs 展示层）：
- 契约层：op/参数键、manifest 键、文件名、选择器、哈希等永远是稳定 ASCII 原值；
  本模块绝不修改或回写任何契约字段。
- 展示层：按 key/kind/language 读取只读映射，产出可选 `displayName`；
  中文只进入展示文本，不进入文件名、路径、manifest 键或选择器。

容错约定：
- 映射文件缺失、损坏、schema 不符、语言不支持、键缺失、契约键非 ASCII 时，
  一律回退原英文键并返回明确 fallbackReason/note，不抛异常。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re

SCHEMA_VERSION = "sw-forge.display-names.v1"
DEFAULT_LANGUAGE = "zh"
SUPPORTED_LANGUAGES = ("zh", "en")
DEFAULT_CATALOG_NAME = "display_names.json"
DISPLAY_ONLY_FIELDS = ("displayName",)

_ASCII_CONTRACT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/\-]*$")


def default_catalog_path():
    """返回随模块分发的 display_names.json 绝对路径。"""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), DEFAULT_CATALOG_NAME)


def is_contract_identifier(value):
    """契约层标识必须是稳定 ASCII（非空、无空白、首字符为字母或数字）。"""
    return isinstance(value, str) and bool(_ASCII_CONTRACT_ID.match(value))


def normalize_language(language):
    """把 zh-CN / zh_CN / zh-Hans / en-US 等归一成 zh/en；未知返回 None。"""
    if not isinstance(language, str):
        return None
    value = language.strip().lower().replace("_", "-")
    if not value:
        return None
    if value == "zh" or value.startswith("zh-"):
        return "zh"
    if value == "en" or value.startswith("en-"):
        return "en"
    return None


def _empty_catalog():
    return {"schemaVersion": SCHEMA_VERSION, "kinds": {}}


def _status(ok, path, catalog=None, error_code=None, message=None):
    return {
        "ok": bool(ok),
        "path": path,
        "schemaVersion": SCHEMA_VERSION,
        "catalog": catalog if catalog is not None else _empty_catalog(),
        "errorCode": error_code,
        "message": message,
    }


def _validate_catalog(data):
    """返回 (catalog, error_code, message)；只接受严格的 kinds 字典结构。"""
    if not isinstance(data, dict):
        return None, "catalog_corrupt", "展示名映射根节点不是对象"
    schema = data.get("schemaVersion")
    if schema != SCHEMA_VERSION:
        return None, "catalog_schema_mismatch", (
            "展示名映射 schemaVersion 不符：期望 %s，实际 %r" % (SCHEMA_VERSION, schema)
        )
    kinds = data.get("kinds")
    if not isinstance(kinds, dict):
        return None, "catalog_corrupt", "展示名映射缺少 kinds 对象"
    clean_kinds = {}
    for kind, mapping in kinds.items():
        if not is_contract_identifier(kind):
            return None, "catalog_corrupt", "展示名映射的 kind 不是稳定 ASCII：%r" % (kind,)
        if not isinstance(mapping, dict):
            return None, "catalog_corrupt", "展示名映射 kind=%s 不是对象" % kind
        clean_mapping = {}
        for key, label in mapping.items():
            if not is_contract_identifier(key):
                return None, "catalog_corrupt", (
                    "展示名映射的 contract key 不是稳定 ASCII：%r" % (key,)
                )
            if not isinstance(label, str) or not label.strip():
                return None, "catalog_corrupt", (
                    "展示名映射 %s/%s 的标签不是非空字符串" % (kind, key)
                )
            clean_mapping[key] = label
        clean_kinds[kind] = clean_mapping
    return {
        "schemaVersion": SCHEMA_VERSION,
        "defaultLanguage": data.get("defaultLanguage", DEFAULT_LANGUAGE),
        "languages": list(data.get("languages", list(SUPPORTED_LANGUAGES))),
        "kinds": clean_kinds,
    }, None, None


def load_catalog(path=None):
    """只读加载展示名映射；任何读取/解析/结构异常都转成 status，不抛异常。"""
    catalog_path = os.path.abspath(path) if path else default_catalog_path()
    if not os.path.isfile(catalog_path):
        return _status(False, catalog_path, error_code="catalog_missing",
                       message="展示名映射文件不存在：%s" % catalog_path)
    try:
        with open(catalog_path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except OSError as exc:
        return _status(False, catalog_path, error_code="catalog_unreadable",
                       message="展示名映射文件无法读取：%s" % exc)
    except (ValueError, UnicodeError) as exc:
        return _status(False, catalog_path, error_code="catalog_corrupt",
                       message="展示名映射文件不是合法 JSON：%s" % exc)
    catalog, error_code, message = _validate_catalog(data)
    if error_code:
        return _status(False, catalog_path, error_code=error_code, message=message)
    return _status(True, catalog_path, catalog=catalog)


def _catalog_for(catalog=None, catalog_path=None):
    if catalog is not None:
        validated, error_code, message = _validate_catalog(catalog)
        if error_code:
            return None, error_code, message
        return validated, None, None
    loaded = load_catalog(catalog_path)
    if not loaded["ok"]:
        return None, loaded["errorCode"], loaded["message"]
    return loaded["catalog"], None, None


def _fallback_result(key, kind, language, reason, note, catalog_error=None):
    display = key if isinstance(key, str) else ""
    return {
        "schemaVersion": SCHEMA_VERSION,
        "key": key,
        "kind": kind,
        "language": language,
        "displayName": display,
        "matched": False,
        "fallback": True,
        "fallbackReason": reason,
        "note": note,
        "catalogError": catalog_error,
    }


def resolve_display_name(key, kind="feature", language=DEFAULT_LANGUAGE, catalog=None,
                         catalog_path=None):
    """解析单个契约键的展示名。

    契约键必须是稳定 ASCII；返回的 key 永远是原契约键，displayName 只用于展示。
    language=en 时 displayName 即原英文键（不视为缺映射）。
    """
    lang = normalize_language(language)
    if lang is None:
        return _fallback_result(
            key, kind, language,
            "unsupported_language",
            "不支持的展示语言 %r；仅支持 zh/en，已回退英文契约键" % (language,),
        )
    if not isinstance(kind, str) or not kind or not is_contract_identifier(kind):
        return _fallback_result(
            key, kind, lang,
            "invalid_kind",
            "kind 必须是稳定 ASCII 标识，已回退英文契约键",
        )
    if not isinstance(key, str) or not key:
        return _fallback_result(
            key, kind, lang,
            "invalid_contract_key",
            "契约键必须是非空 ASCII 字符串，已回退原键",
        )
    if not is_contract_identifier(key):
        return _fallback_result(
            key, kind, lang,
            "non_ascii_contract_key",
            "契约键必须是稳定 ASCII，不能使用中文键：%r" % (key,),
        )
    catalog_obj, catalog_error, catalog_message = _catalog_for(catalog, catalog_path)
    if catalog_error:
        return _fallback_result(
            key, kind, lang,
            catalog_error,
            "展示名映射不可用（%s）：%s；已回退英文契约键" % (catalog_error, catalog_message),
            catalog_error={"errorCode": catalog_error, "message": catalog_message},
        )
    if lang == "en":
        return {
            "schemaVersion": SCHEMA_VERSION,
            "key": key,
            "kind": kind,
            "language": "en",
            "displayName": key,
            "matched": True,
            "fallback": False,
            "fallbackReason": None,
            "note": None,
            "catalogError": None,
        }
    mapping = catalog_obj.get("kinds", {}).get(kind, {})
    label = mapping.get(key)
    if not isinstance(label, str) or not label:
        return _fallback_result(
            key, kind, "zh",
            "missing_mapping",
            "缺少 %s/%s 的中文展示名，已回退英文契约键" % (kind, key),
        )
    return {
        "schemaVersion": SCHEMA_VERSION,
        "key": key,
        "kind": kind,
        "language": "zh",
        "displayName": label,
        "matched": True,
        "fallback": False,
        "fallbackReason": None,
        "note": None,
        "catalogError": None,
    }


def annotate_record(record, key_field="name", kind="feature", language=DEFAULT_LANGUAGE,
                    catalog=None, catalog_path=None):
    """深拷贝记录并只追加/更新 `displayName` 展示字段。

    其余字段（name / path / hash / manifest 键 / selectors / geometry 等）原样保留，
    保证同一契约在 zh/en 下除展示文本外完全一致。
    """
    out = copy.deepcopy(record)
    key = out.get(key_field) if isinstance(out, dict) else None
    resolved = resolve_display_name(
        key, kind=kind, language=language, catalog=catalog, catalog_path=catalog_path
    )
    if isinstance(out, dict):
        out["displayName"] = resolved["displayName"]
    return out


def annotate_records(records, key_field="name", kind="feature", language=DEFAULT_LANGUAGE,
                     catalog=None, catalog_path=None):
    """批量 annotate_record；返回新列表，不修改入参。"""
    return [
        annotate_record(item, key_field=key_field, kind=kind, language=language,
                        catalog=catalog, catalog_path=catalog_path)
        for item in records
    ]


def _strip_display_fields(value):
    if isinstance(value, dict):
        return {
            key: _strip_display_fields(val)
            for key, val in value.items()
            if key not in DISPLAY_ONLY_FIELDS
        }
    if isinstance(value, list):
        return [_strip_display_fields(item) for item in value]
    if isinstance(value, tuple):
        return [_strip_display_fields(item) for item in value]
    return value


def contract_fingerprint(payload):
    """对去掉 displayName 后的契约内容做稳定 SHA-256，用于证明语言切换不改契约。"""
    canonical = json.dumps(
        _strip_display_fields(payload),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
