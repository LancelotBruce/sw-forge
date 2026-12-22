# -*- coding: utf-8 -*-
"""D8 设计约束保留检查（check_retention）——只读引用体检 op。

口径（优化清单 §6.2 阶段 3 D8）：
- 不改文档、不重建、不保存、不删除：仅遍历特征树、装配配合和外部参考。
- 有效引用计数 = 未压缩特征的父级依赖边 + 健康的外部文件引用 + 未压缩且健康的配合。
- 悬空/断链外部参考从 SolidWorks 的 ListExternalFileReferences2 读取（状态
  Broken/OutOfContext/Dangling 或磁盘文件缺失）；失效配合从 Component2.GetMates
  与 Extension.GetWhatsWrong 联合读取（配合自身 GetErrorCode2 错误码 + 配合实体
  的 ReferenceComponent/Reference 是否丢失）。
- 可作为改参/特征编辑前后的可选体检：首次调用返回的 snapshot 可原样作为下一次
  调用的 baseline，beforeCount 取上次数、afterCount 取本次数，并给出新增失效项。
"""

from __future__ import annotations

import os
import time

import sw_com
from sw_forge_runtime import _target_doc, log

OPS = {}

PART, ASSEMBLY, DRAWING = 1, 2, 3
DOC_KIND_NAMES = {PART: "part", ASSEMBLY: "assembly", DRAWING: "drawing"}

_ALLOWED_ARGS = {"doc", "baseline", "limit"}

# swExternalReferenceStatus_e（swconst.tlb，SW2024）：
# 0 Broken / 1 Locked / 3 InContext / 4 OutOfContext / 5 Dangling
_EXT_STATUS_NAMES = {
    0: "Broken",
    1: "Locked",
    2: "Unknown",
    3: "InContext",
    4: "OutOfContext",
    5: "Dangling",
}
_EXT_BROKEN_STATUS = {0, 4, 5}


def op(func):
    OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
    return func


# ---------------------------------------------------------------- 参数与安全读取

def _check_args(args):
    if args is None:
        return {}
    if not isinstance(args, dict):
        raise sw_com.SwError("BAD_REQUEST：check_retention 的 args 必须是对象")
    unknown = sorted(str(k) for k in args.keys() if k not in _ALLOWED_ARGS)
    if unknown:
        raise sw_com.SwError(
            "BAD_REQUEST：check_retention 不支持参数 %s（可用：%s）"
            % (", ".join(unknown), ", ".join(sorted(_ALLOWED_ARGS)))
        )
    return args


def _limit_arg(args):
    raw = args.get("limit", 1000)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise sw_com.SwError("BAD_REQUEST：limit 必须是 1–5000 的整数")
    val = int(raw)
    if val != raw or val < 1 or val > 5000:
        raise sw_com.SwError("BAD_REQUEST：limit 必须是 1–5000 的整数")
    return val


def _safe_value(obj, name, *args):
    try:
        return sw_com._value(obj, name, *args)
    except Exception:  # noqa: BLE001
        return None


def _safe_int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except Exception:  # noqa: BLE001
        return None


def _safe_bool(value):
    if value is None:
        return None
    try:
        return bool(value)
    except Exception:  # noqa: BLE001
        return None


def _feature_name(feat):
    if isinstance(feat, str):
        return feat.strip()
    try:
        name = sw_com._value(feat, "Name")
        return str(name or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _feature_type(feat):
    if isinstance(feat, str):
        return ""
    try:
        tp = sw_com._value(feat, "GetTypeName2")
        return str(tp or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _is_suppressed(obj):
    try:
        return bool(sw_com._value(obj, "IsSuppressed"))
    except Exception:  # noqa: BLE001
        return False


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        return [value]
    return [value]


def _name_list(value):
    """GetParents/GetChildren 返回 COM 特征数组或 None，转成去重名字列表。"""
    out = []
    for item in _as_list(value):
        if item is None:
            continue
        name = _feature_name(item)
        if name and name not in out:
            out.append(name)
    return out


# ---------------------------------------------------------------- 特征树与错误

def _scan_feature_tree(doc, limit):
    features = []
    truncated = False
    try:
        feat = sw_com._value(doc, "FirstFeature")
    except Exception as exc:  # noqa: BLE001
        return {"features": [], "parentPairs": [], "truncated": False,
                "error": "%s: %s" % (type(exc).__name__, exc)}
    guard = 0
    while feat is not None:
        if guard >= limit:
            truncated = True
            break
        guard += 1
        name = _feature_name(feat)
        tp = _feature_type(feat)
        sup = _is_suppressed(feat)
        parents = [] if sup else _name_list(_safe_value(feat, "GetParents"))
        children = [] if sup else _name_list(_safe_value(feat, "GetChildren"))
        features.append({
            "name": name or "?",
            "type": tp or "?",
            "suppressed": bool(sup),
            "parents": parents,
            "children": children,
        })
        try:
            feat = sw_com._value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    suppressed = {f["name"] for f in features if f["suppressed"]}
    pairs = []
    seen = set()
    for f in features:
        if f["suppressed"] or not f["parents"]:
            continue
        for parent in f["parents"]:
            if parent in suppressed:
                continue
            key = (f["name"], parent)
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    return {
        "features": features,
        "parentPairs": pairs,
        "truncated": truncated,
        "error": "",
    }


def _whats_wrong(doc):
    """Extension.GetWhatsWrong 的健壮读取，返回 (reportedCount, rows, error)。"""
    ext = _safe_value(doc, "Extension")
    if ext is None:
        return None, [], "文档没有 Extension，无法读取 GetWhatsWrong"
    reported = _safe_int(_safe_value(ext, "GetWhatsWrongCount"))
    rows = []
    error = ""
    try:
        v_feats = sw_com._byref_variant()
        v_codes = sw_com._byref_variant()
        v_warns = sw_com._byref_variant()
        ret = sw_com._value(ext, "GetWhatsWrong", v_feats, v_codes, v_warns)
        feats = _as_list(v_feats.value if hasattr(v_feats, "value") else None)
        codes = _as_list(v_codes.value if hasattr(v_codes, "value") else None)
        warns = _as_list(v_warns.value if hasattr(v_warns, "value") else None)
        if isinstance(ret, (list, tuple)) and len(ret) >= 3 and not feats:
            feats, codes, warns = _as_list(ret[0]), _as_list(ret[1]), _as_list(ret[2])
        for i, item in enumerate(feats):
            if item is None:
                continue
            name = _feature_name(item)
            tp = _feature_type(item)
            code = _safe_int(codes[i] if i < len(codes) else None)
            is_warn = bool(warns[i]) if i < len(warns) else False
            if not name:
                continue
            rows.append({
                "name": name,
                "type": tp,
                "code": code,
                "warning": is_warn,
                "source": "whatsWrong",
            })
    except Exception as exc:  # noqa: BLE001
        error = "%s: %s" % (type(exc).__name__, exc)
    if reported is None:
        reported = len(rows)
    return reported, rows, error


def _merge_error_features(feature_errors_result, whats_rows, mate_rows):
    """按特征名合并 GetErrorCode2 / GetWhatsWrong / 配合对象错误，输出一行一特征。"""
    merged = {}

    def add(name, tp, code, is_warn, source, reason=""):
        name = str(name or "").strip()
        if not name:
            return
        item = merged.setdefault(name, {
            "name": name,
            "type": tp or "",
            "codes": [],
            "severity": "warning",
            "sources": [],
            "reason": "",
        })
        if tp and not item["type"]:
            item["type"] = tp
        code_i = _safe_int(code)
        if code_i is not None and code_i not in item["codes"]:
            item["codes"].append(code_i)
        if not is_warn:
            item["severity"] = "error"
        if source and source not in item["sources"]:
            item["sources"].append(source)
        if reason and not item["reason"]:
            item["reason"] = reason

    if isinstance(feature_errors_result, dict):
        for row in feature_errors_result.get("errors") or []:
            add(row.get("name"), row.get("type"), row.get("code"), False, "featureError")
        for row in feature_errors_result.get("warnings") or []:
            add(row.get("name"), row.get("type"), row.get("code"), True, "featureError")
    for row in whats_rows or []:
        add(row.get("name"), row.get("type"), row.get("code"), bool(row.get("warning")),
            row.get("source") or "whatsWrong")
    for row in mate_rows or []:
        code = row.get("code")
        if (code is None or code == 0) and not row.get("issues"):
            continue
        add(row.get("name"), row.get("type"), code, bool(row.get("warning")),
            "mate", row.get("reason") or "")

    out = []
    for item in merged.values():
        item["code"] = item["codes"][0] if item["codes"] else None
        out.append(item)
    out.sort(key=lambda r: (0 if r.get("severity") == "error" else 1, r.get("name") or ""))
    return out


# ---------------------------------------------------------------- 外部参考

def _doc_external_columns(doc):
    """优先用 ListExternalFileReferences2 的 7 列输出；失败退回仅路径列表。"""
    errors = []
    try:
        refs = [sw_com._byref_variant() for _ in range(7)]
        sw_com._value(doc, "ListExternalFileReferences2", *refs)
        cols = [_as_list(r.value if hasattr(r, "value") else None) for r in refs]
        if any(cols):
            names = ("modelPath", "componentPath", "feature", "dataType",
                     "status", "refEntity", "featComp")
            out = []
            n = max((len(c) for c in cols), default=0)
            for i in range(n):
                row = {}
                for key, col in zip(names, cols):
                    row[key] = col[i] if i < len(col) else None
                out.append(row)
            return out, errors
    except Exception as exc:  # noqa: BLE001
        errors.append("ListExternalFileReferences2: %s: %s" % (type(exc).__name__, exc))

    try:
        count = _safe_int(_safe_value(doc, "ListExternalFileReferencesCount", False))
        flat = _safe_value(doc, "ListExternalFileReferences", False)
        rows = []
        for path in _as_list(flat):
            if path is None or str(path) == "":
                continue
            rows.append({
                "modelPath": path,
                "componentPath": "",
                "feature": "",
                "dataType": "",
                "status": None,
                "refEntity": "",
                "featComp": "",
            })
        if not rows and count:
            errors.append("ListExternalFileReferences 计数=%d 但未返回路径" % count)
        return rows, errors
    except Exception as exc:  # noqa: BLE001
        errors.append("ListExternalFileReferences: %s: %s" % (type(exc).__name__, exc))
    return [], errors


def _scan_external_refs(doc):
    raw, errors = _doc_external_columns(doc)
    entries = []
    seen = set()
    for row in raw:
        path = str(row.get("modelPath") or "").strip()
        comp_path = str(row.get("componentPath") or "").strip()
        feat = str(row.get("feature") or "").strip()
        data_type = str(row.get("dataType") or "").strip()
        ref_entity = str(row.get("refEntity") or "").strip()
        feat_comp = str(row.get("featComp") or "").strip()
        status = _safe_int(row.get("status"))
        key = (path, comp_path, feat, ref_entity, status, data_type)
        if key in seen:
            continue
        seen.add(key)
        exists = None
        if path:
            try:
                exists = os.path.exists(path)
            except Exception:  # noqa: BLE001
                exists = None
        status_name = _EXT_STATUS_NAMES.get(status, "未知(%s)" % status if status is not None else "")
        reasons = []
        if exists is False:
            reasons.append("外部文件缺失")
        if status in _EXT_BROKEN_STATUS:
            reasons.append("外部引用状态 %s" % status_name)
        broken = bool(reasons)
        entries.append({
            "kind": "external_ref",
            "name": feat or "(外部引用)",
            "feature": feat,
            "type": data_type or "ExternalReference",
            "path": path,
            "componentPath": comp_path,
            "refEntity": ref_entity,
            "featComp": feat_comp,
            "status": status,
            "statusName": status_name,
            "exists": exists,
            "broken": broken,
            "reason": "；".join(reasons),
        })
    healthy = [e for e in entries if not e["broken"]]
    broken = [e for e in entries if e["broken"]]
    return {
        "entries": entries,
        "healthy": healthy,
        "broken": broken,
        "errors": errors,
    }


# ---------------------------------------------------------------- 装配配合

def _scan_mates(doc):
    kind = _safe_int(_safe_value(doc, "GetType"))
    if kind != ASSEMBLY:
        return {"mates": [], "broken": [], "suppressed": 0, "errors": [], "componentCount": 0}
    comps = _as_list(_safe_value(doc, "GetComponents", True))
    mates = {}
    order = []
    errors = []
    for comp in comps:
        try:
            comp_mates = _as_list(sw_com._value(comp, "GetMates"))
        except Exception as exc:  # noqa: BLE001
            cname = _feature_name(comp) or "?"
            errors.append("读取组件 %s 的 GetMates 失败（%s: %s）" % (cname, type(exc).__name__, exc))
            continue
        for mate in comp_mates:
            if mate is None:
                continue
            name = _feature_name(mate) or "?"
            if name in mates:
                continue
            tp = _feature_type(mate)
            sup = _is_suppressed(mate)
            code, is_warn, err = (None, False, "")
            issues = []
            ent_count = None
            if not sup:
                code, is_warn, err = sw_com._feature_error_one(mate)
                if err:
                    errors.append("读取配合 %s 的误差码失败（%s）" % (name, err))
                if code:
                    issues.append("配合错误码 %s%s" % (code, "（警告）" if is_warn else ""))
                ent_count = _safe_int(_safe_value(mate, "GetMateEntityCount"))
                entity_issues = []
                if ent_count is None:
                    errors.append("配合 %s 的 GetMateEntityCount 读取失败" % name)
                elif ent_count <= 0:
                    entity_issues.append("配合实体数为 0")
                else:
                    for idx in range(min(ent_count, 50)):
                        try:
                            me = sw_com._value(mate, "MateEntity", idx)
                            if me is None:
                                entity_issues.append("实体%d 读不到 MateEntity 对象" % idx)
                                continue
                            rc = _safe_value(me, "ReferenceComponent")
                            ref = _safe_value(me, "Reference")
                            if rc is None:
                                entity_issues.append("实体%d 缺少引用组件" % idx)
                            if ref is None:
                                entity_issues.append("实体%d 缺少参考实体" % idx)
                        except Exception as exc:  # noqa: BLE001
                            entity_issues.append("实体%d 读取异常（%s）" % (idx, type(exc).__name__))
                issues.extend(entity_issues)
            row = {
                "name": name,
                "type": tp,
                "feature": name,
                "kind": "mate",
                "code": code,
                "warning": bool(is_warn),
                "severity": "warning" if is_warn else "error",
                "suppressed": bool(sup),
                "entityCount": ent_count,
                "issues": issues,
                "reason": "；".join(issues),
            }
            mates[name] = row
            order.append(name)
    return {
        "mates": [mates[n] for n in order],
        "broken": [mates[n] for n in order if (not mates[n]["suppressed"]) and mates[n]["issues"]],
        "suppressed": sum(1 for m in mates.values() if m["suppressed"]),
        "errors": errors,
        "componentCount": len(comps),
    }


def _broken_mates_from_whats_wrong(whats_rows, mate_scan):
    """Component2.GetMates 漏掉时，用 GetWhatsWrong 里的 Mate* 特征补全。"""
    existing = {m["name"]: m for m in mate_scan.get("mates") or []}
    extra = []
    for row in whats_rows or []:
        tp = str(row.get("type") or "")
        if not tp.startswith("Mate") or tp == "MateGroup":
            continue
        name = row.get("name")
        if not name or name in existing:
            continue
        item = {
            "name": name,
            "type": tp,
            "feature": name,
            "kind": "mate",
            "code": row.get("code"),
            "warning": bool(row.get("warning")),
            "severity": "warning" if row.get("warning") else "error",
            "suppressed": False,
            "entityCount": None,
            "issues": ["GetWhatsWrong 报告配合问题（代码 %s）" % row.get("code")],
            "reason": "GetWhatsWrong 报告配合问题（代码 %s）" % row.get("code"),
        }
        existing[name] = item
        extra.append(item)
    return extra


# ---------------------------------------------------------------- baseline 解析与主扫描

def _to_count(raw):
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise sw_com.SwError("BAD_REQUEST：baseline 不能是布尔值")
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    if isinstance(raw, list):
        return len(raw)
    if isinstance(raw, dict):
        base = raw
        if isinstance(base.get("data"), dict):
            base = base["data"]
        snap = base.get("snapshot") if isinstance(base.get("snapshot"), dict) else base
        for key in ("validTotal", "afterCount", "total"):
            val = snap.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return max(0, int(val))
        counts = snap.get("counts") if isinstance(snap.get("counts"), dict) else base.get("counts")
        if isinstance(counts, dict):
            for key in ("validTotal", "total", "afterCount"):
                val = counts.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    return max(0, int(val))
    raise sw_com.SwError(
        "BAD_REQUEST：baseline 需为上一次 check_retention 的返回/snapshot、引用名列表或非负整数"
    )


def _baseline_names(raw, field):
    if not isinstance(raw, dict):
        return None
    base = raw
    if isinstance(base.get("data"), dict):
        base = base["data"]
    candidates = [base.get(field)]
    snap = base.get("snapshot")
    if isinstance(snap, dict):
        candidates.append(snap.get(field))
    for value in candidates:
        if isinstance(value, list):
            out = set()
            for item in value:
                if isinstance(item, str):
                    out.add(item)
                elif isinstance(item, dict) and item.get("name"):
                    out.add(str(item.get("name")))
            return out
    return None


def _doc_kind(doc):
    return _safe_int(_safe_value(doc, "GetType"))


def _doc_title(doc):
    try:
        return sw_com.doc_title(doc)
    except Exception:  # noqa: BLE001
        return str(_safe_value(doc, "GetTitle") or "")


def _configuration(doc):
    try:
        return sw_com.doc_config(doc)
    except Exception:  # noqa: BLE001
        return ""


def _check_retention(doc, args):
    limit = _limit_arg(args)
    warnings = []

    tree = _scan_feature_tree(doc, limit)
    if tree.get("error"):
        warnings.append("特征树扫描异常：%s" % tree["error"])
    if tree.get("truncated"):
        warnings.append("特征数超过 limit=%d，仅扫描前 %d 个特征" % (limit, limit))

    try:
        ferr = sw_com.feature_errors(doc)
    except Exception as exc:  # noqa: BLE001
        ferr = {"ok": False, "errors": [], "warnings": [], "error": "%s: %s" % (type(exc).__name__, exc)}
    if isinstance(ferr, dict) and ferr.get("error"):
        warnings.append("GetErrorCode2 扫描异常：%s" % ferr["error"])

    reported_wrong, whats_rows, ww_err = _whats_wrong(doc)
    if ww_err:
        warnings.append("GetWhatsWrong 读取异常：%s" % ww_err)

    ext = _scan_external_refs(doc)
    warnings.extend(ext.get("errors") or [])

    mates = _scan_mates(doc)
    warnings.extend(mates.get("errors") or [])
    extra_mates = _broken_mates_from_whats_wrong(whats_rows, mates)
    all_mate_rows = list(mates.get("mates") or []) + extra_mates
    broken_mates = list(mates.get("broken") or []) + [m for m in extra_mates if m["issues"]]
    # 按名字去重（whatsWrong 与 component.GetMates 可能重叠）
    dedup_broken = []
    seen_mate = set()
    for row in broken_mates:
        key = row.get("name")
        if key in seen_mate:
            continue
        seen_mate.add(key)
        dedup_broken.append(row)
    broken_mates = dedup_broken

    error_features = _merge_error_features(ferr, whats_rows, all_mate_rows)
    if (reported_wrong or 0) > 0 and not error_features:
        warnings.append("SolidWorks 报告 %d 个重建问题，但未能定位到具体特征" % reported_wrong)

    broken_refs = list(ext.get("broken") or [])
    feature_errors = [r for r in error_features if r.get("severity") == "error"]
    # 有错误码的普通特征也进入 brokenRefs（来源特征名可直接定位），配合由 brokenMates 负责。
    for row in error_features:
        if row.get("severity") != "error":
            continue
        if any(src == "mate" for src in row.get("sources") or []):
            continue
        broken_refs.append({
            "kind": "feature_ref",
            "name": row.get("name") or "",
            "feature": row.get("name") or "",
            "type": row.get("type") or "",
            "code": row.get("code"),
            "reason": row.get("reason") or "特征重建错误，可能存在悬空参考",
        })
    # 同名/同路径重复项只留一条
    dedup_refs = []
    seen_refs = set()
    for row in broken_refs:
        key = (row.get("kind"), row.get("name"), row.get("path"), row.get("code"))
        if key in seen_refs:
            continue
        seen_refs.add(key)
        dedup_refs.append(row)
    broken_refs = dedup_refs

    active_features = sum(1 for f in tree["features"] if not f["suppressed"])
    valid_feature_refs = len(tree["parentPairs"])
    valid_external_refs = len(ext.get("healthy") or [])
    valid_mates = sum(
        1 for m in (mates.get("mates") or [])
        if not m.get("suppressed") and not m.get("issues")
    )
    valid_total = valid_feature_refs + valid_external_refs + valid_mates

    counts = {
        "validTotal": valid_total,
        "featureRefs": valid_feature_refs,
        "externalRefs": valid_external_refs,
        "mates": valid_mates,
        "features": len(tree["features"]),
        "activeFeatures": active_features,
        "components": mates.get("componentCount") or 0,
        "mateTotal": len(mates.get("mates") or []),
        "suppressedMates": mates.get("suppressed") or 0,
        "externalRefTotal": len(ext.get("entries") or []),
        "brokenRefs": len(broken_refs),
        "brokenMates": len(broken_mates),
        "errorFeatures": len([r for r in error_features if r.get("severity") == "error"]),
        "warningFeatures": len([r for r in error_features if r.get("severity") == "warning"]),
    }

    baseline = args.get("baseline") if isinstance(args, dict) else None
    before_count = _to_count(baseline) if baseline is not None else valid_total
    base_mate_names = _baseline_names(baseline, "brokenMates")
    base_ref_names = _baseline_names(baseline, "brokenRefs")
    current_mate_names = [r.get("name") for r in broken_mates]
    current_ref_names = [r.get("name") for r in broken_refs]
    new_broken_mates = (
        [n for n in current_mate_names if n not in base_mate_names]
        if base_mate_names is not None else []
    )
    new_broken_refs = (
        [n for n in current_ref_names if n not in base_ref_names]
        if base_ref_names is not None else []
    )

    kind_id = _doc_kind(doc)
    kind_name = DOC_KIND_NAMES.get(kind_id, "unknown(%s)" % kind_id)
    ok = (not broken_mates) and (not broken_refs) and (not feature_errors)
    snapshot = {
        "doc": _doc_title(doc),
        "docType": kind_name,
        "configuration": _configuration(doc),
        "validTotal": valid_total,
        "counts": counts,
        "brokenMates": current_mate_names,
        "brokenRefs": current_ref_names,
        "errorFeatures": [r.get("name") for r in error_features],
        "takenAt": int(time.time()),
    }
    return {
        "ok": ok,
        "healthy": ok,
        "scanned": True,
        "doc": snapshot["doc"],
        "docType": kind_name,
        "docTypeId": kind_id,
        "configuration": snapshot["configuration"],
        "beforeCount": before_count,
        "afterCount": valid_total,
        "deltaCount": valid_total - before_count,
        "baselineUsed": baseline is not None,
        "counts": counts,
        "brokenMates": broken_mates,
        "brokenRefs": broken_refs,
        "errorFeatures": error_features,
        "newBrokenMates": new_broken_mates,
        "newBrokenRefs": new_broken_refs,
        "whatsWrong": {
            "reportedCount": reported_wrong,
            "listedCount": len(whats_rows),
        },
        "warnings": warnings,
        "snapshot": snapshot,
    }


@op
def check_retention(args):
    """只读设计约束保留检查：特征引用/装配配合/外部参考计数与失效清单。"""
    args = _check_args(args)
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError(
            "NO_ACTIVE_DOC：没有活动文档；先打开一个零件/装配体，或用 doc 指定已打开的文档标题/路径"
        )
    return _check_retention(doc, args)