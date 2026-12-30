# -*- coding: utf-8 -*-
"""T64 只读原生审计（纯离线比较层，零 COM/零 SolidWorks 调用）。

输入一份事实 JSON（由只读采集器或现有 verify_delivery 回执转换而来），
输出稳定的 native_audit.json：
  - verdict: pass / warn / fail / partial
  - blockers / warnings / checks
  - volume / assembly / interference 分账结果
  - tolerances 与 coverage

口径：
  - 审计前后源文件 size/mtime/sha256 与保存标志必须不变；
  - 实体数、最高精度体积重算、特征错误按期望核对；
  - 装配核对组件数量/无嵌套/无未解析/组件变换（平移 0.05mm、旋转 1e-4rad）、
    固定与配合数量、齿轮配合数量；
  - 干涉按 allowedInterference 分账，允许值内不误报；
  - timeout 或阶段未完成返回 partial，不冒充 pass；
  - fast 模式只跑轻量项（源文件、实体数、特征错误、组件数与配合计数），
    体积重算、组件变换、干涉标 skipped；full 模式全跑。

    python.exe scripts\\native_audit.py --facts facts.json --out native_audit.json
    python.exe scripts\\native_audit.py --facts facts.json --mode fast
    python.exe scripts\\native_audit.py --verify-receipt verify.json --facts facts.json
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from pathlib import Path

SCHEMA = "sw-forge.native-audit.v1"
FACTS_SCHEMA = "sw-forge.native-audit-facts.v1"
DEFAULT_TRANSLATION_TOL_MM = 0.05
DEFAULT_ROTATION_TOL_RAD = 1e-4
DEFAULT_VOLUME_REL_TOL = 1e-5
_EPS = 1e-12


class NativeAuditError(ValueError):
    """输入事实结构不可用（不是审计不通过）。"""


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _as_list(value):
    return value if isinstance(value, list) else []


def _num(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _check(check_id, status, message="", required=True, expected=None, actual=None,
           details=None, code=None):
    row = {
        "id": check_id,
        "status": status,
        "required": bool(required),
        "message": message,
    }
    if expected is not None:
        row["expected"] = expected
    if actual is not None:
        row["actual"] = actual
    if details is not None:
        row["details"] = details
    if code:
        row["code"] = code
    return row


def _blocker(check_id, code, message, details=None):
    out = {"check": check_id, "code": code, "message": message}
    if details is not None:
        out["details"] = details
    return out


def _warning(check_id, code, message, details=None):
    out = {"check": check_id, "code": code, "message": message}
    if details is not None:
        out["details"] = details
    return out


# ------------------------------------------------------------------ 变换口径

def _rotation_matrix(value):
    """从 Transform2 16 元或 Pose 对象取 3x3 本地轴矩阵（行=u/v/n）。"""
    if isinstance(value, (list, tuple)) and len(value) >= 9:
        d = [_num(x) for x in value[:9]]
        if any(x is None for x in d):
            raise NativeAuditError("变换矩阵前 9 个旋转分量必须都是数字")
        return [[d[0], d[1], d[2]],
                [d[3], d[4], d[5]],
                [d[6], d[7], d[8]]]
    if isinstance(value, dict):
        if all(k in value for k in ("u", "v", "n")):
            rows = []
            for key in ("u", "v", "n"):
                seq = value.get(key)
                if not isinstance(seq, (list, tuple)) or len(seq) < 3:
                    raise NativeAuditError("Pose.%s 需要 3 个数" % key)
                rows.append([float(x) for x in seq[:3]])
            return rows
        if "rotation" in value:
            return _rotation_matrix(value.get("rotation"))
    raise NativeAuditError("无法识别变换旋转分量：需要 Transform2 数组或 Pose(u/v/n)")


def _origin_mm(value):
    """从 Transform2 16 元（米）或 Pose 对象取平移原点（mm）。"""
    if isinstance(value, (list, tuple)) and len(value) >= 12:
        t = [_num(x) for x in value[9:12]]
        if any(x is None for x in t):
            raise NativeAuditError("变换矩阵平移分量必须都是数字")
        return [t[0] * 1000.0, t[1] * 1000.0, t[2] * 1000.0]
    if isinstance(value, dict):
        for key in ("origin_mm", "originMm", "origin", "translation_mm", "translation"):
            seq = value.get(key)
            if isinstance(seq, (list, tuple)) and len(seq) >= 3:
                vals = [_num(x) for x in seq[:3]]
                if any(x is None for x in vals):
                    raise NativeAuditError("Pose.%s 必须是数字" % key)
                return [float(x) for x in vals]
    raise NativeAuditError("无法识别变换平移分量：需要 Transform2 数组或 Pose(origin_mm)")


def _mat3_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def transform_delta(expected, actual):
    """返回两个位姿之间的平移/旋转误差（mm / rad），兼容 Transform2 或 Pose。"""
    re = _rotation_matrix(expected)
    ra = _rotation_matrix(actual)
    te = _origin_mm(expected)
    ta = _origin_mm(actual)
    translation = math.sqrt(sum((ta[i] - te[i]) ** 2 for i in range(3)))
    # 相对旋转 = R_actual * R_expected^T，与 spatial.pose_delta 同口径。
    ret = [[re[j][i] for j in range(3)] for i in range(3)]
    rel = _mat3_mul(ra, ret)
    trace = rel[0][0] + rel[1][1] + rel[2][2]
    cos_t = max(-1.0, min(1.0, (trace - 1.0) / 2.0))
    raw = [rel[2][1] - rel[1][2], rel[0][2] - rel[2][0], rel[1][0] - rel[0][1]]
    sin_t = math.sqrt(sum(x * x for x in raw)) / 2.0
    rotation = math.atan2(sin_t, cos_t)
    if sin_t < _EPS and cos_t > 0:
        rotation = 0.0
    return {"translationMm": translation, "rotationRad": rotation}


# ------------------------------------------------------------------ 取数辅助

def _source_snapshot(source, which):
    source = _as_dict(source)
    snap = source.get(which)
    if not isinstance(snap, dict):
        return None
    out = {}
    for key in ("path", "size", "mtime", "sha256", "saveFlags", "dirty", "needsRebuild"):
        if key in snap:
            out[key] = snap[key]
    if "sha" in snap and "sha256" not in out:
        out["sha256"] = snap.get("sha")
    return out


def _feature_errors(document):
    doc = _as_dict(document)
    if "featureErrors" in doc:
        return doc.get("featureErrors")
    scan = doc.get("featureErrorScan")
    if isinstance(scan, dict):
        return scan.get("errors")
    return None


def _document_bodies(document):
    doc = _as_dict(document)
    if "bodies" in doc:
        bodies = doc.get("bodies")
        if isinstance(bodies, dict):
            exp = bodies.get("expectedCount", bodies.get("expected"))
            act = bodies.get("actualCount", bodies.get("actual"))
            return _int(exp), _int(act)
        if isinstance(bodies, (int, float)) and not isinstance(bodies, bool):
            return None, _int(bodies)
    exp = doc.get("expectedSolidCount", doc.get("expectedBodyCount"))
    act = doc.get("actualSolidCount", doc.get("actualBodyCount"))
    if exp is None and isinstance(doc.get("snapshot"), dict):
        act = doc["snapshot"].get("solidCount", act)
    return _int(exp), _int(act)


def _document_volume(document):
    doc = _as_dict(document)
    vol = doc.get("volume")
    if isinstance(vol, dict):
        exp = vol.get("expectedMm3", vol.get("expected"))
        act = vol.get("actualMm3", vol.get("actual"))
        tol = vol.get("toleranceRel", vol.get("relTol"))
        return _num(exp), _num(act), _num(tol)
    exp = doc.get("expectedVolumeMm3", doc.get("expectedVolume"))
    act = doc.get("actualVolumeMm3", doc.get("actualVolume"))
    tol = doc.get("volumeToleranceRel")
    if act is None and isinstance(doc.get("snapshot"), dict):
        act = doc["snapshot"].get("volume_mm3", act)
    return _num(exp), _num(act), _num(tol)


def _component_name(item, index):
    item = _as_dict(item)
    for key in ("name", "id", "component", "title"):
        if item.get(key) is not None and str(item.get(key)).strip():
            return str(item[key]).strip()
    return "component[%d]" % index


def _component_transform(item, which):
    item = _as_dict(item)
    for key in (which + "Transform", which + "Pose", which):
        if key in item:
            return item[key]
    return None


def _mates_counts(assembly):
    mates = _as_dict(_as_dict(assembly).get("mates"))
    def pair(short, long_name):
        exp = mates.get("expected" + long_name)
        act = mates.get("actual" + long_name)
        if exp is None and isinstance(mates.get(short), dict):
            exp = mates[short].get("expected")
            act = mates[short].get("actual")
        return _int(exp), _int(act)
    fixed = pair("fixed", "FixedCount")
    total = pair("mates", "MateCount")
    gear = pair("gearMates", "GearMateCount")
    return {
        "fixed": fixed,
        "mates": total,
        "gearMates": gear,
        "missing": _as_list(mates.get("missing")),
    }


# ------------------------------------------------------------------ 核心审计

def audit(facts, mode="full"):
    facts = copy.deepcopy(facts) if isinstance(facts, dict) else {}
    mode = "fast" if str(mode).strip().lower() == "fast" else "full"
    full = mode == "full"
    checks = []
    blockers = []
    warnings = []

    def add(row):
        checks.append(row)
        if row["status"] in ("fail", "blocked"):
            code = row.get("code") or ("FACT_MISSING" if row["status"] == "blocked" else "CHECK_FAILED")
            blockers.append(_blocker(row["id"], code, row.get("message") or ""))
        elif row["status"] == "warn":
            code = row.get("code") or "CHECK_WARN"
            warnings.append(_warning(row["id"], code, row.get("message") or ""))
        return row

    # 0. timeout：直接 partial，不再继续判断成 pass
    timeout = facts.get("timeout")
    timed_out = bool(timeout.get("timedOut")) if isinstance(timeout, dict) else bool(timeout)
    if timed_out:
        phase = timeout.get("phase") if isinstance(timeout, dict) else None
        budget = timeout.get("budgetMs") if isinstance(timeout, dict) else None
        add(_check("audit_timeout", "partial", "只读审计超时，未完成全量核对",
                   True, expected=False, actual=True,
                   details={"phase": phase, "budgetMs": budget},
                   code="NATIVE_AUDIT_TIMEOUT"))
        partial_reason = _warning(
            "audit_timeout", "NATIVE_AUDIT_TIMEOUT",
            "只读审计超时，结果标记 partial，不冒充通过",
            {"phase": phase, "budgetMs": budget})
        warnings.append(partial_reason)
        return _finish(mode, checks, blockers, warnings, facts, partial=True)

    # 1. 源文件前后不变（size/mtime/sha256 + 保存标志）
    source = _as_dict(facts.get("source"))
    before = _source_snapshot(source, "before")
    after = _source_snapshot(source, "after")
    if before is None or after is None:
        add(_check("source_unchanged", "blocked", "缺审计前后源文件快照，无法证明源文件未被改动",
                   True, expected="before+after", actual={"before": before, "after": after},
                   code="FACT_MISSING"))
    else:
        diffs = []
        for key in ("size", "mtime", "sha256"):
            if key in before and key in after:
                if before.get(key) != after.get(key):
                    diffs.append({"field": key, "before": before.get(key), "after": after.get(key)})
        for key in ("saveFlags", "dirty", "needsRebuild"):
            if key in before and key in after:
                if before.get(key) != after.get(key):
                    diffs.append({"field": key, "before": before.get(key), "after": after.get(key)})
        if not diffs:
            add(_check("source_unchanged", "pass", "源文件 size/mtime/sha256 与保存标志未变",
                       True, expected=before, actual=after))
        else:
            code = "SOURCE_CHANGED" if any(d["field"] in ("size", "mtime", "sha256") for d in diffs) \
                else "SOURCE_SAVE_STATE_CHANGED"
            add(_check("source_unchanged", "fail", "源文件或保存标志在审计期间发生变化",
                       True, expected=before, actual=after, details={"diffs": diffs}, code=code))

    # 2. 文档存在 + 实体数
    document = _as_dict(facts.get("document"))
    if not document and not _as_dict(facts.get("source")).get("path"):
        add(_check("document_present", "blocked", "缺 document 事实", True, code="FACT_MISSING"))
    else:
        add(_check("document_present", "pass", "已提供文档事实", True))

    exp_bodies, act_bodies = _document_bodies(document)
    if exp_bodies is None or act_bodies is None:
        add(_check("body_count", "blocked", "缺期望/实际实体数", True,
                   expected=exp_bodies, actual=act_bodies, code="FACT_MISSING"))
    elif exp_bodies != act_bodies:
        add(_check("body_count", "fail", "实体数不符：期望 %d，实际 %d" % (exp_bodies, act_bodies),
                   True, exp_bodies, act_bodies, code="BODY_COUNT_MISMATCH"))
    else:
        add(_check("body_count", "pass", "实体数一致：%d" % act_bodies, True, exp_bodies, act_bodies))

    # 3. 特征错误
    errors = _feature_errors(document)
    if errors is None:
        add(_check("feature_errors", "blocked", "缺 featureErrors 事实", True, code="FACT_MISSING"))
    elif errors:
        add(_check("feature_errors", "fail", "存在 %d 条特征错误" % len(errors), True,
                   expected=[], actual=errors, code="FEATURE_ERRORS"))
    else:
        add(_check("feature_errors", "pass", "无特征错误", True, expected=[], actual=[]))

    # 4. 最高精度体积重算（full）
    exp_vol, act_vol, tol = _document_volume(document)
    rel_tol = tol if tol is not None else DEFAULT_VOLUME_REL_TOL
    if not full:
        add(_check("volume_recompute", "skipped", "fast 模式跳过体积重算", False,
                   details={"mode": mode}))
    elif exp_vol is None or act_vol is None:
        add(_check("volume_recompute", "blocked", "缺期望/实际体积", True,
                   expected=exp_vol, actual=act_vol, code="FACT_MISSING"))
    else:
        delta = act_vol - exp_vol
        rel = abs(delta) / abs(exp_vol) if abs(exp_vol) > _EPS else (0.0 if abs(delta) <= _EPS else float("inf"))
        detail = {"deltaMm3": delta, "relError": rel, "toleranceRel": rel_tol}
        if rel > rel_tol + _EPS:
            add(_check("volume_recompute", "fail",
                       "体积漂移：期望 %.6f，实际 %.6f，相对误差 %.3g > %.3g"
                       % (exp_vol, act_vol, rel, rel_tol),
                       True, exp_vol, act_vol, details=detail, code="VOLUME_DRIFT"))
        else:
            add(_check("volume_recompute", "pass", "体积在容差内（相对误差 %.3g）" % rel,
                       True, exp_vol, act_vol, details=detail))

    # 5. 装配核对（full 才做变换/齿轮配合；fast 做数量/缺件/未解析）
    assembly_present = isinstance(facts.get("assembly"), dict)
    doc_type = str(document.get("docType") or document.get("type") or "").lower()
    is_assembly = assembly_present or doc_type == "assembly"
    assembly_summary = {"applicable": bool(is_assembly)}
    if not is_assembly:
        add(_check("assembly_applicable", "skipped", "非装配文档，跳过装配核对", False))
    else:
        assembly = _as_dict(facts.get("assembly")) or {"actualComponentCount": None}
        exp_count = _int(assembly.get("expectedComponentCount", assembly.get("expectedCount")))
        act_count = _int(assembly.get("actualComponentCount", assembly.get("actualCount")))
        if exp_count is None or act_count is None:
            add(_check("component_count", "blocked", "缺期望/实际组件数量", True,
                       expected=exp_count, actual=act_count, code="FACT_MISSING"))
        elif exp_count != act_count:
            add(_check("component_count", "fail",
                       "组件数量不符：期望 %d，实际 %d" % (exp_count, act_count),
                       True, exp_count, act_count, code="COMPONENT_COUNT_MISMATCH"))
        else:
            add(_check("component_count", "pass", "组件数量一致：%d" % act_count,
                       True, exp_count, act_count))

        nested = _int(assembly.get("nestedComponentCount")) or 0
        if nested > 0:
            add(_check("no_nested_components", "fail", "存在 %d 个嵌套组件" % nested,
                       True, expected=0, actual=nested, code="NESTED_COMPONENTS"))
        else:
            add(_check("no_nested_components", "pass", "无嵌套组件", True, expected=0, actual=nested))

        unresolved = _as_list(assembly.get("unresolvedComponents"))
        if unresolved:
            add(_check("no_unresolved_components", "fail",
                       "存在未解析组件：%s" % ", ".join(str(x) for x in unresolved[:10]),
                       True, expected=[], actual=unresolved, code="UNRESOLVED_COMPONENTS"))
        else:
            add(_check("no_unresolved_components", "pass", "无未解析组件", True, expected=[], actual=[]))

        components = _as_list(assembly.get("components"))
        component_results = []
        missing_names = []
        if components:
            for idx, item in enumerate(components):
                name = _component_name(item, idx)
                exp_tr = _component_transform(item, "expected")
                act_tr = _component_transform(item, "actual")
                if exp_tr is None and act_tr is None:
                    # 仅列名/存在性，不计算误差
                    component_results.append({"name": name, "checked": bool(act_tr is not None),
                                              "missing": act_tr is None and bool(item.get("expectedPresence", True))})
                    if act_tr is None and bool(item.get("expectedPresence", True)):
                        missing_names.append(name)
                    continue
                if act_tr is None:
                    missing_names.append(name)
                    component_results.append({"name": name, "checked": False, "missing": True})
                    continue
                if exp_tr is None:
                    component_results.append({"name": name, "checked": False, "missing": False})
                    continue
                try:
                    delta = transform_delta(exp_tr, act_tr)
                except NativeAuditError as exc:
                    add(_check("component_transform[%s]" % name, "blocked", str(exc), True,
                               code="FACT_INVALID"))
                    continue
                tr_tol = _num(assembly.get("translationTolMm", assembly.get("translationToleranceMm"))) \
                    or DEFAULT_TRANSLATION_TOL_MM
                rot_tol = _num(assembly.get("rotationTolRad", assembly.get("rotationToleranceRad"))) \
                    or DEFAULT_ROTATION_TOL_RAD
                ok = delta["translationMm"] <= tr_tol + _EPS and delta["rotationRad"] <= rot_tol + _EPS
                component_results.append({"name": name, "checked": True, "missing": False,
                                          "translationErrorMm": delta["translationMm"],
                                          "rotationErrorRad": delta["rotationRad"],
                                          "ok": ok})
                if ok:
                    add(_check("component_transform[%s]" % name, "pass",
                               "变换在容差内：平移 %.6g mm ≤ %.6g，旋转 %.6g rad ≤ %.6g"
                               % (delta["translationMm"], tr_tol, delta["rotationRad"], rot_tol),
                               True, {"translationTolMm": tr_tol, "rotationTolRad": rot_tol}, delta,
                               details=delta))
                else:
                    add(_check("component_transform[%s]" % name, "fail",
                               "变换超差：平移 %.6g mm / 旋转 %.6g rad"
                               % (delta["translationMm"], delta["rotationRad"]),
                               True, {"translationTolMm": tr_tol, "rotationTolRad": rot_tol},
                               delta, details=delta,
                               code="TRANSFORM_OUT_OF_TOLERANCE"))
        if missing_names:
            add(_check("component_missing", "fail",
                       "缺少组件：%s" % ", ".join(missing_names[:10]),
                       True, expected=[], actual=missing_names, code="COMPONENT_MISSING"))
        elif components:
            add(_check("component_missing", "pass", "组件齐全", True, expected=[], actual=[]))

        mates = _mates_counts(assembly)
        if mates["missing"]:
            add(_check("mates_present", "fail",
                       "缺少配合：%s" % ", ".join(str(x) for x in mates["missing"][:10]),
                       True, expected=[], actual=mates["missing"], code="MATE_MISSING"))
        else:
            add(_check("mates_present", "pass", "无缺失配合", True, expected=[], actual=[]))

        for key, label, code in (("fixed", "固定组件", "FIXED_COUNT_MISMATCH"),
                                 ("mates", "配合", "MATE_COUNT_MISMATCH"),
                                 ("gearMates", "齿轮配合", "GEAR_MATE_COUNT_MISMATCH")):
            exp_c, act_c = mates[key]
            if exp_c is None and act_c is None:
                add(_check("%s_count" % key, "skipped", "未提供%s计数" % label, False))
            elif exp_c is None or act_c is None:
                add(_check("%s_count" % key, "blocked", "缺%s期望/实际计数" % label, True,
                           expected=exp_c, actual=act_c, code="FACT_MISSING"))
            elif exp_c != act_c:
                add(_check("%s_count" % key, "fail", "%s数量不符：期望 %d，实际 %d"
                           % (label, exp_c, act_c), True, exp_c, act_c, code=code))
            else:
                add(_check("%s_count" % key, "pass", "%s数量一致：%d" % (label, act_c),
                           True, exp_c, act_c))
        assembly_summary.update({
            "expectedComponentCount": exp_count,
            "actualComponentCount": act_count,
            "nestedComponentCount": nested,
            "unresolvedComponents": unresolved,
            "components": component_results,
            "mates": mates,
        })

    # 6. 干涉分账（full）
    interference_summary = {"evaluated": False, "allowedPairs": 0, "unexpectedPairs": 0, "pairs": []}
    if not full:
        add(_check("interference", "skipped", "fast 模式跳过干涉核对", False))
    elif not isinstance(facts.get("interference"), dict) and not is_assembly:
        add(_check("interference", "skipped", "非装配且未提供干涉事实，跳过干涉核对", False))
    else:
        interf = _as_dict(facts.get("interference"))
        global_allowed = _num(interf.get("allowedInterference")) or 0.0
        pairs = _as_list(interf.get("pairs"))
        interference_summary["evaluated"] = True
        if not pairs:
            add(_check("interference", "pass", "无干涉对", True, expected=[], actual=[]))
        for idx, pair in enumerate(pairs):
            pair = _as_dict(pair)
            a = str(pair.get("a") or "body[%d].a" % idx)
            b = str(pair.get("b") or "body[%d].b" % idx)
            vol = _num(pair.get("volumeMm3", pair.get("volume")))
            allowed = _num(pair.get("allowedVolumeMm3", pair.get("allowed")))
            if allowed is None:
                allowed = global_allowed
            if vol is None:
                add(_check("interference[%s|%s]" % (a, b), "blocked", "干涉对缺体积",
                           True, expected=allowed, actual=None, code="FACT_MISSING"))
                continue
            # 数值噪声：允许值内或量级小于 1e-9 视为无干涉
            within = vol <= allowed + 1e-9
            entry = {"a": a, "b": b, "volumeMm3": vol, "allowedVolumeMm3": allowed,
                     "allowed": within}
            interference_summary["pairs"].append(entry)
            if within:
                interference_summary["allowedPairs"] += 1
                add(_check("interference[%s|%s]" % (a, b), "pass",
                           "干涉 %.6g mm³ 在允许值 %.6g mm³ 内" % (vol, allowed),
                           True, allowed, vol, details=entry))
            else:
                interference_summary["unexpectedPairs"] += 1
                add(_check("interference[%s|%s]" % (a, b), "fail",
                           "非预期干涉 %.6g mm³ > 允许 %.6g mm³" % (vol, allowed),
                           True, allowed, vol, details=entry, code="INTERFERENCE_UNEXPECTED"))

    return _finish(mode, checks, blockers, warnings, facts, partial=False,
                   assembly=assembly_summary, interference=interference_summary)


def _finish(mode, checks, blockers, warnings, facts, partial=False,
            assembly=None, interference=None):
    if partial:
        verdict = "partial"
    elif blockers:
        verdict = "fail"
    elif warnings:
        verdict = "warn"
    else:
        verdict = "pass"
    doc = _as_dict(facts.get("document"))
    exp_vol, act_vol, tol = _document_volume(doc)
    volume = {
        "expectedMm3": exp_vol,
        "actualMm3": act_vol,
        "toleranceRel": tol if tol is not None else DEFAULT_VOLUME_REL_TOL,
    }
    if exp_vol is not None and act_vol is not None:
        delta = act_vol - exp_vol
        volume["deltaMm3"] = delta
        volume["relError"] = abs(delta) / abs(exp_vol) if abs(exp_vol) > _EPS else (
            0.0 if abs(delta) <= _EPS else None)
    if assembly is None:
        assembly = {"applicable": False}
    if interference is None:
        interference = {"evaluated": False, "allowedPairs": 0, "unexpectedPairs": 0, "pairs": []}
    return {
        "schema": SCHEMA,
        "factsSchema": FACTS_SCHEMA,
        "mode": mode,
        "scope": "full" if mode == "full" else "fast",
        "verdict": verdict,
        "partial": bool(partial),
        "completionAllowed": verdict in ("pass", "warn"),
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
        "volume": volume,
        "assembly": assembly,
        "interference": interference,
        "tolerances": {
            "translationMm": DEFAULT_TRANSLATION_TOL_MM,
            "rotationRad": DEFAULT_ROTATION_TOL_RAD,
            "volumeRel": DEFAULT_VOLUME_REL_TOL,
        },
    }


# ------------------------------------------------------------------ verify 回执适配

def facts_from_verify_receipt(receipt, facts=None):
    """把现有 verify_delivery 回执中可复用的只读事实并入 facts（不改原回执）。

    - source.after：取回执 path/sha256/size/mtime；
    - document.actual*：取 actual.snapshot 里的 solidCount/volume_mm3/featureErrorScan；
    期望值仍由 facts 提供（体积期望/实体期望不会被回执里的 before 快照代替）。
    """
    out = copy.deepcopy(facts) if isinstance(facts, dict) else {}
    receipt = _as_dict(receipt)
    source = out.setdefault("source", {})
    if isinstance(source, dict):
        after = source.setdefault("after", {})
        if isinstance(after, dict):
            for key in ("path", "size", "mtime", "sha256"):
                if key in receipt and after.get(key) is None:
                    after[key] = receipt.get(key)
    snap = _as_dict(_as_dict(receipt.get("actual")).get("snapshot"))
    if snap:
        doc = out.setdefault("document", {})
        if isinstance(doc, dict):
            if doc.get("actualSolidCount") is None and snap.get("solidCount") is not None:
                doc["actualSolidCount"] = snap.get("solidCount")
            if doc.get("actualVolumeMm3") is None and snap.get("volume_mm3") is not None:
                doc["actualVolumeMm3"] = snap.get("volume_mm3")
            if doc.get("featureErrors") is None:
                scan = _as_dict(snap.get("featureErrorScan"))
                if "errors" in scan:
                    doc["featureErrors"] = _as_list(scan.get("errors"))
    return out


# ------------------------------------------------------------------ CLI

def _load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None):
    ap = argparse.ArgumentParser(description="T64 只读原生审计（纯离线比较层，零 COM）")
    ap.add_argument("--facts", help="事实 JSON 路径")
    ap.add_argument("--verify-receipt", help="可选：verify_delivery 回执 JSON，用于补全实际快照")
    ap.add_argument("--mode", choices=("fast", "full"), default="full")
    ap.add_argument("--out", help="输出 native_audit.json 路径；省略打印到 stdout")
    args = ap.parse_args(argv)
    if not args.facts and not args.verify_receipt:
        ap.error("至少提供 --facts 或 --verify-receipt")
    facts = {}
    if args.facts:
        facts = _load_json(args.facts)
    if args.verify_receipt:
        receipt = _load_json(args.verify_receipt)
        facts = facts_from_verify_receipt(receipt, facts)
    result = audit(facts, mode=args.mode)
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    if result["verdict"] == "partial":
        return 2
    if result["verdict"] == "fail":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
