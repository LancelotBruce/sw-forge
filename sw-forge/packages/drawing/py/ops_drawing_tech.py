# -*- coding: utf-8 -*-
"""工程图尺寸链校核与技术要求模板（T29，纯离线规则，零 COM）。

只做两件不碰 SolidWorks 的事，供后续工程图写入/回读 op 复用：
1. 线性尺寸链最坏情况校核：按增环/减环求封闭环名义值、上下偏差与公差带宽度，
   与给定封闭环或目标范围比对；尺寸未注公差时可回退 GB/T 1804-2000 一般公差等级，
   两者都没有则报 DIM_TOLERANCE_MISSING（不静默按 ±0 处理）。
2. 技术要求文本块：按模板/字段生成可编辑的编号文本（未注公差、粗糙度、倒角圆角、
   热处理、表面处理、硬度、材料、自定义条目），检查必填项与重复行，并提供
   “期望文本 vs 工程图回读文本”的逐行比对，供后续 InsertNote 回读验收使用。

口径：
- 不写死具体零件；加工模板只给可覆盖/可清空的通用默认值；
- 不替代现有 drawing_review / drawing_check，不修改其规则与回包；
- 状态沿用 blocked > fail > warn > pass（本模块非法入参直接抛 ValueError，
  结果内只出现 pass / warn / fail）。
"""

from __future__ import annotations

import math
import re
from typing import Any

SCHEMA_VERSION = "sw-forge.drawing-tech-template.v1"

# GB/T 1804-2000 线性尺寸一般公差（±mm）：尺寸段上界 -> 各等级公差值
_GB1804_ROWS: list[tuple[float, str, dict[str, float | None]]] = [
    (3.0, ">0.5~3", {"f": 0.05, "m": 0.1, "c": 0.2, "v": None}),
    (6.0, ">3~6", {"f": 0.05, "m": 0.1, "c": 0.3, "v": 0.5}),
    (30.0, ">6~30", {"f": 0.1, "m": 0.2, "c": 0.5, "v": 1.0}),
    (120.0, ">30~120", {"f": 0.15, "m": 0.3, "c": 0.8, "v": 1.5}),
    (400.0, ">120~400", {"f": 0.2, "m": 0.5, "c": 1.2, "v": 2.5}),
    (1000.0, ">400~1000", {"f": 0.3, "m": 0.8, "c": 2.0, "v": 4.0}),
    (2000.0, ">1000~2000", {"f": 0.5, "m": 1.2, "c": 3.0, "v": 6.0}),
    (4000.0, ">2000~4000", {"f": None, "m": 2.0, "c": 4.0, "v": 8.0}),
]

_GRADE_RE = re.compile(
    r"^(?:GB\s*/?\s*T\s*1804(?:[-—]\s*2000)?\s*[-—]?\s*)?([FMCVfmcv])$"
)

_TEMPLATE_PRESETS: dict[str, dict[str, Any]] = {
    "general": {},
    "machining": {
        "generalTolerance": "GB/T 1804-m",
        "roughness": "Ra 12.5",
        "chamfer": "C1",
        "fillet": "R2~R3",
    },
}

_REQUIRED_CODES = {
    "generalTolerance": ("TECH_REQ_TOLERANCE_MISSING", "技术要求缺少未注公差说明（generalTolerance）"),
    "roughness": ("TECH_REQ_ROUGHNESS_MISSING", "技术要求缺少未注表面粗糙度说明（roughness）"),
    "edges": ("TECH_REQ_EDGE_MISSING", "技术要求缺少未注倒角/圆角说明（edges/chamfer/fillet）"),
    "chamfer": ("TECH_REQ_CHAMFER_MISSING", "技术要求缺少未注倒角说明（chamfer）"),
    "fillet": ("TECH_REQ_FILLET_MISSING", "技术要求缺少未注圆角说明（fillet）"),
    "heatTreatment": ("TECH_REQ_HEAT_TREATMENT_MISSING", "技术要求缺少热处理说明（heatTreatment）"),
    "surfaceTreatment": ("TECH_REQ_SURFACE_TREATMENT_MISSING", "技术要求缺少表面处理说明（surfaceTreatment）"),
    "hardness": ("TECH_REQ_HARDNESS_MISSING", "技术要求缺少硬度说明（hardness）"),
    "material": ("TECH_REQ_MATERIAL_MISSING", "技术要求缺少材料说明（material）"),
    "custom": ("TECH_REQ_CUSTOM_MISSING", "技术要求缺少自定义条目（custom）"),
}

_FIELD_PATTERNS: dict[str, re.Pattern[str]] = {
    "generalTolerance": re.compile(
        r"GB\s*/?\s*T\s*1804|未注[^。；\n]{0,12}(?:线性)?尺寸?公差|一般公差", re.I
    ),
    "roughness": re.compile(r"Ra\s*\d|Rz\s*\d|表面粗糙度|粗糙度", re.I),
    "edges": re.compile(r"倒角|圆角"),
    "chamfer": re.compile(r"倒角"),
    "fillet": re.compile(r"圆角"),
    "heatTreatment": re.compile(r"热处理|调质|正火|退火|淬火|渗碳|氮化"),
    "surfaceTreatment": re.compile(r"表面处理|镀|氧化|发黑|喷涂|塑|阳极"),
    "hardness": re.compile(r"\b(?:HB|HBS|HRC|HV)\b|硬度", re.I),
    "material": re.compile(r"材料|HT\d|Q\d{3}|45钢|40Cr|6061|304"),
}

_TECH_FIELDS = (
    "generalTolerance", "roughness", "edges", "chamfer", "fillet",
    "heatTreatment", "surfaceTreatment", "hardness", "material",
)


def _r(value: float, digits: int = 6) -> float:
    out = round(float(value), digits)
    return 0.0 if out == 0 else out


def _as_num(value: Any, label: str, *, non_negative: bool = False) -> float:
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError("%s 必须是数字（收到 %r）" % (label, value))
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s 必须是数字（收到 %r）" % (label, value))
    if not math.isfinite(num):
        raise ValueError("%s 必须是有限数字（收到 %r）" % (label, value))
    if non_negative and num < 0:
        raise ValueError("%s 不能为负（收到 %r）" % (label, value))
    return _r(num)


def _parse_grade(grade: Any) -> str:
    text = str("m" if grade is None or grade == "" else grade).strip()
    match = _GRADE_RE.match(text)
    if not match:
        raise ValueError("一般公差等级写法应为 m/f/c/v（可带 GB/T 1804-），收到 %r" % (grade,))
    return match.group(1).lower()


def general_tolerance_for_size(nominal_mm: Any, grade: Any = "m") -> dict[str, Any]:
    """按 GB/T 1804-2000 查线性尺寸一般公差（对称 ±）。"""
    nominal = _as_num(nominal_mm, "nominalMm")
    if nominal <= 0.5 or nominal > 4000:
        raise ValueError("GB/T 1804-2000 仅覆盖 >0.5~4000 mm（收到 %g）" % nominal)
    grade_l = _parse_grade(grade)
    for upper, span, values in _GB1804_ROWS:
        if nominal <= upper:
            tol = values.get(grade_l)
            if tol is None:
                raise ValueError(
                    "GB/T 1804-2000 中尺寸 %g mm 的 %s 级无规定值" % (nominal, grade_l)
                )
            return {
                "standard": "GB/T 1804-2000",
                "grade": grade_l,
                "sizeRange": span,
                "nominalMm": nominal,
                "tolPlusMm": _r(tol),
                "tolMinusMm": _r(tol),
            }
    raise ValueError("nominalMm 超出 GB/T 1804-2000 范围：%g" % nominal)


def _get(general_tolerance: Any) -> str | None:
    if general_tolerance is None:
        return None
    text = str(general_tolerance).strip()
    return text or None


def _parse_tolerance(obj: dict[str, Any], label: str) -> dict[str, Any]:
    """解析显式公差；返回 {provided, lowerDeviationMm, upperDeviationMm}。"""
    sym_keys = ("tolMm", "symmetricTolMm", "symmetric_tol_mm")
    sym_present = [k for k in sym_keys if obj.get(k) is not None]
    pair_sets = (
        ("tolPlusMm", "tolMinusMm"),
        ("tolPlus", "tolMinus"),
        ("upperDeviationMm", "lowerDeviationMm"),
        ("esMm", "eiMm"),
        ("es", "ei"),
    )
    pair_used = None
    for up_key, lo_key in pair_sets:
        if obj.get(up_key) is not None or obj.get(lo_key) is not None:
            pair_used = (up_key, lo_key)
            break
    if sym_present and pair_used:
        raise ValueError("%s 不能同时给对称公差和上下偏差" % label)
    if sym_present:
        tol = _as_num(obj.get(sym_present[0]), "%s.%s" % (label, sym_present[0]), non_negative=True)
        return {
            "provided": True,
            "lowerDeviationMm": -tol,
            "upperDeviationMm": tol,
            "source": "explicit",
        }
    if pair_used:
        up_key, lo_key = pair_used
        upper = _as_num(obj.get(up_key) if obj.get(up_key) is not None else 0, "%s.%s" % (label, up_key))
        lower = _as_num(obj.get(lo_key) if obj.get(lo_key) is not None else 0, "%s.%s" % (label, lo_key))
        if lower > upper:
            raise ValueError("%s 下偏差 %g 不能大于上偏差 %g" % (label, lower, upper))
        return {
            "provided": True,
            "lowerDeviationMm": lower,
            "upperDeviationMm": upper,
            "source": "explicit",
        }
    return {"provided": False, "lowerDeviationMm": None, "upperDeviationMm": None, "source": "missing"}


def _resolve_tolerance(obj: dict[str, Any], label: str, nominal: float,
                       general_tolerance: str | None) -> dict[str, Any]:
    tol = _parse_tolerance(obj, label)
    if tol["provided"]:
        return tol
    if general_tolerance:
        info = general_tolerance_for_size(nominal, general_tolerance)
        return {
            "provided": True,
            "lowerDeviationMm": -info["tolPlusMm"],
            "upperDeviationMm": info["tolPlusMm"],
            "source": "generalTolerance",
            "generalTolerance": general_tolerance,
            "grade": info["grade"],
            "sizeRange": info["sizeRange"],
        }
    return {
        "provided": False,
        "lowerDeviationMm": 0.0,
        "upperDeviationMm": 0.0,
        "source": "missing",
    }


def _parse_direction(raw: Any) -> tuple[int, str]:
    if raw is None:
        return 1, "increase"
    if isinstance(raw, bool):
        raise ValueError("direction 不能是布尔值")
    if isinstance(raw, (int, float)):
        if float(raw) == 1:
            return 1, "increase"
        if float(raw) == -1:
            return -1, "decrease"
        raise ValueError("direction 数值只能是 +1 或 -1（收到 %r）" % raw)
    text = str(raw).strip().lower()
    if text in ("increase", "increasing", "in", "plus", "+", "+1", "增环", "增"):
        return 1, "increase"
    if text in ("decrease", "decreasing", "out", "minus", "-", "-1", "减环", "减"):
        return -1, "decrease"
    raise ValueError("direction 只能是 increase/decrease 或 +1/-1（收到 %r）" % raw)


def check_dimension_chain(spec: dict[str, Any]) -> dict[str, Any]:
    """线性尺寸链最坏情况校核（纯离线）。

    支持两种判定：
    - 给 ``closedRing``：核对封闭环名义值 = Σ(±增/减环名义值)，且组成环最坏情况
      偏差区间被封闭环公差区间包住；
    - 给 ``target``：核对计算出的封闭环名义值及最坏情况范围落在目标区间内。
    组成环/封闭环未显式给公差时，有 ``generalTolerance`` 则回退 GB/T 1804-2000；
    没有则报 DIM_TOLERANCE_MISSING 并判 fail。
    """
    if not isinstance(spec, dict):
        raise ValueError("spec 必须是对象")
    rings_raw = spec.get("rings")
    if not isinstance(rings_raw, (list, tuple)) or not rings_raw:
        raise ValueError("rings 必须是非空数组")
    general_tolerance = _get(spec.get("generalTolerance", spec.get("general_tolerance")))
    nominal_tol = _as_num(spec.get("nominalTolMm", 1e-6), "nominalTolMm", non_negative=True)
    method = str(spec.get("method", spec.get("toleranceMethod", "worst_case")) or "worst_case")
    if method not in ("worst_case", "worstCase"):
        raise ValueError("当前仅支持最坏情况法 worst_case（收到 %r）" % method)

    issues: list[dict[str, Any]] = []
    rings_out: list[dict[str, Any]] = []
    computed_nominal_raw = 0.0
    computed_low_raw = 0.0
    computed_high_raw = 0.0
    missing_count = 0

    for idx, raw in enumerate(rings_raw):
        if not isinstance(raw, dict):
            raise ValueError("rings[%d] 必须是对象" % idx)
        name = str(raw.get("name") or ("环%d" % (idx + 1)))
        label = "rings[%d]" % idx
        nominal = _as_num(
            raw.get("nominalMm", raw.get("nominal")), "%s.nominalMm" % label
        )
        sign, dir_name = _parse_direction(raw.get("direction", raw.get("sign")))
        tol = _resolve_tolerance(raw, label, nominal, general_tolerance)
        if not tol["provided"]:
            missing_count += 1
            issues.append({
                "code": "DIM_TOLERANCE_MISSING",
                "severity": "error",
                "field": name,
                "message": "尺寸环「%s」未注公差，且未提供 generalTolerance（GB/T 1804 等级）" % name,
            })
        lower = tol["lowerDeviationMm"] if tol["provided"] else 0.0
        upper = tol["upperDeviationMm"] if tol["provided"] else 0.0
        computed_nominal_raw += sign * nominal
        if sign == 1:
            computed_low_raw += lower
            computed_high_raw += upper
        else:
            computed_low_raw += -upper
            computed_high_raw += -lower
        ring_item = {
            "name": name,
            "direction": dir_name,
            "sign": sign,
            "nominalMm": nominal,
            "tolPlusMm": upper,
            "tolMinusMm": lower,
            "toleranceSource": tol["source"],
            "toleranceMissing": not tol["provided"],
        }
        if tol.get("grade"):
            ring_item["generalToleranceGrade"] = tol["grade"]
            ring_item["generalToleranceRange"] = tol["sizeRange"]
        rings_out.append(ring_item)

    computed_nominal = _r(computed_nominal_raw)
    computed_low = _r(computed_low_raw)
    computed_high = _r(computed_high_raw)
    stack_width = _r(computed_high - computed_low)

    closed_out = None
    closed_raw = spec.get("closedRing", spec.get("closed_ring"))
    if closed_raw is not None:
        if not isinstance(closed_raw, dict):
            raise ValueError("closedRing 必须是对象")
        c_name = str(closed_raw.get("name") or "封闭环")
        c_nominal = _as_num(
            closed_raw.get("nominalMm", closed_raw.get("nominal")), "closedRing.nominalMm"
        )
        c_tol = _resolve_tolerance(closed_raw, "closedRing", c_nominal, general_tolerance)
        if not c_tol["provided"]:
            missing_count += 1
            issues.append({
                "code": "DIM_TOLERANCE_MISSING",
                "severity": "error",
                "field": c_name,
                "message": "封闭环「%s」未注公差，且未提供 generalTolerance" % c_name,
            })
        nominal_diff = _r(c_nominal - computed_nominal)
        if abs(nominal_diff) > nominal_tol:
            issues.append({
                "code": "CHAIN_NOMINAL_MISMATCH",
                "severity": "error",
                "field": c_name,
                "message": "封闭环名义值 %g 与组成环计算结果 %g 相差 %g mm" % (
                    c_nominal, computed_nominal, nominal_diff),
                "declaredNominalMm": c_nominal,
                "computedNominalMm": computed_nominal,
                "diffMm": nominal_diff,
            })
        c_low = c_tol["lowerDeviationMm"] if c_tol["provided"] else 0.0
        c_high = c_tol["upperDeviationMm"] if c_tol["provided"] else 0.0
        margin_low = _r(computed_low - c_low)
        margin_high = _r(c_high - computed_high)
        if c_tol["provided"] and (margin_low < -1e-9 or margin_high < -1e-9):
            issues.append({
                "code": "CHAIN_TOLERANCE_EXCEEDED",
                "severity": "error",
                "field": c_name,
                "message": "组成环最坏情况偏差 [%g, %g] 超出封闭环公差 [%g, %g]" % (
                    computed_low, computed_high, c_low, c_high),
                "computedLowDeviationMm": computed_low,
                "computedHighDeviationMm": computed_high,
                "declaredLowDeviationMm": c_low,
                "declaredHighDeviationMm": c_high,
                "stackWidthMm": stack_width,
                "declaredWidthMm": _r(c_high - c_low),
                "excessLowMm": _r(max(0.0, c_low - computed_low)),
                "excessHighMm": _r(max(0.0, computed_high - c_high)),
            })
        closed_out = {
            "name": c_name,
            "nominalMm": c_nominal,
            "tolPlusMm": c_high,
            "tolMinusMm": c_low,
            "toleranceSource": c_tol["source"],
            "toleranceMissing": not c_tol["provided"],
            "nominalDiffMm": nominal_diff,
            "marginLowMm": margin_low,
            "marginHighMm": margin_high,
            "worstCaseContained": bool(
                c_tol["provided"] and margin_low >= -1e-9 and margin_high >= -1e-9
            ),
        }

    target_out = None
    worst_min = _r(computed_nominal + computed_low)
    worst_max = _r(computed_nominal + computed_high)
    target_raw = spec.get("target")
    if target_raw is not None:
        if not isinstance(target_raw, dict):
            raise ValueError("target 必须是对象")
        t_nominal = _as_num(
            target_raw.get("nominalMm", target_raw.get("nominal")), "target.nominalMm"
        )
        t_tol = _resolve_tolerance(target_raw, "target", t_nominal, general_tolerance)
        if not t_tol["provided"]:
            missing_count += 1
            issues.append({
                "code": "DIM_TOLERANCE_MISSING",
                "severity": "error",
                "field": "target",
                "message": "目标范围 target 未注公差，且未提供 generalTolerance",
            })
        t_low = t_tol["lowerDeviationMm"] if t_tol["provided"] else 0.0
        t_high = t_tol["upperDeviationMm"] if t_tol["provided"] else 0.0
        t_min = _r(t_nominal + t_low)
        t_max = _r(t_nominal + t_high)
        nominal_excess_low = _r(max(0.0, t_min - computed_nominal))
        nominal_excess_high = _r(max(0.0, computed_nominal - t_max))
        worst_excess_low = _r(max(0.0, t_min - worst_min))
        worst_excess_high = _r(max(0.0, worst_max - t_max))
        if t_tol["provided"]:
            if nominal_excess_low > 1e-9 or nominal_excess_high > 1e-9:
                issues.append({
                    "code": "CHAIN_NOMINAL_OUT_OF_RANGE",
                    "severity": "error",
                    "field": "target",
                    "message": "封闭环名义值 %g 超出目标范围 [%g, %g]" % (
                        computed_nominal, t_min, t_max),
                    "computedNominalMm": computed_nominal,
                    "targetMinMm": t_min,
                    "targetMaxMm": t_max,
                    "excessLowMm": nominal_excess_low,
                    "excessHighMm": nominal_excess_high,
                })
            elif worst_excess_low > 1e-9 or worst_excess_high > 1e-9:
                issues.append({
                    "code": "CHAIN_WORST_CASE_OUT_OF_RANGE",
                    "severity": "error",
                    "field": "target",
                    "message": "封闭环最坏情况范围 [%g, %g] 超出目标范围 [%g, %g]" % (
                        worst_min, worst_max, t_min, t_max),
                    "worstCaseMinMm": worst_min,
                    "worstCaseMaxMm": worst_max,
                    "targetMinMm": t_min,
                    "targetMaxMm": t_max,
                    "excessLowMm": worst_excess_low,
                    "excessHighMm": worst_excess_high,
                })
        target_out = {
            "nominalMm": t_nominal,
            "tolPlusMm": t_high,
            "tolMinusMm": t_low,
            "toleranceSource": t_tol["source"],
            "minMm": t_min,
            "maxMm": t_max,
            "nominalInRange": bool(
                t_tol["provided"] and nominal_excess_low <= 1e-9 and nominal_excess_high <= 1e-9
            ),
            "worstCaseInRange": bool(
                t_tol["provided"] and worst_excess_low <= 1e-9 and worst_excess_high <= 1e-9
            ),
        }

    errors = sum(1 for it in issues if it["severity"] == "error")
    warnings = sum(1 for it in issues if it["severity"] == "warning")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": "dimensionChain",
        "status": "fail" if errors else ("warn" if warnings else "pass"),
        "chainName": str(spec.get("chainName") or spec.get("name") or ""),
        "method": "worst_case",
        "computed": {
            "nominalMm": computed_nominal,
            "toleranceLowMm": computed_low,
            "toleranceHighMm": computed_high,
            "stackWidthMm": stack_width,
            "worstCaseMinMm": worst_min,
            "worstCaseMaxMm": worst_max,
        },
        "rings": rings_out,
        "closedRing": closed_out,
        "target": target_out,
        "issues": issues,
        "counts": {
            "rings": len(rings_out),
            "errors": errors,
            "warnings": warnings,
            "missingTolerances": missing_count,
        },
    }


def _sentence(text: Any) -> str:
    s = str(text or "").strip()
    if s and s[-1] not in "。；;.!！?？":
        s += "。"
    return s


def _dup_key(line: str) -> str:
    text = re.sub(r"^\s*(?:\d+|[一二三四五六七八九十]+)\s*[.、)）]\s*", "", str(line))
    return re.sub(r"\s+", " ", text).strip()


def _as_bool(value: Any, label: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError("%s 必须是布尔值（收到 %r）" % (label, value))
    return value


def _required_fields(raw: Any) -> list[str]:
    if raw is None:
        return ["generalTolerance", "roughness"]
    if not isinstance(raw, (list, tuple)):
        raise ValueError("required 必须是字段名数组")
    out: list[str] = []
    allowed = set(_REQUIRED_CODES)
    for item in raw:
        field = str(item)
        if field not in allowed:
            raise ValueError("required 含未知字段 %r（可选：%s）" % (field, ", ".join(sorted(allowed))))
        if field not in out:
            out.append(field)
    return out


def _normalize_note_lines(value: Any, label: str) -> list[str]:
    if isinstance(value, str):
        raw = value.splitlines()
    elif isinstance(value, (list, tuple)):
        raw = []
        for idx, item in enumerate(value):
            if isinstance(item, dict):
                if "text" not in item:
                    raise ValueError("%s[%d] 对象缺少 text" % (label, idx))
                raw.append(str(item["text"]))
            elif isinstance(item, str):
                raw.append(item)
            else:
                raise ValueError("%s[%d] 必须是字符串或 {text} 对象" % (label, idx))
    else:
        raise ValueError("%s 必须是字符串或行数组" % label)
    out = []
    for line in raw:
        norm = re.sub(r"\s+", " ", str(line).replace("\u3000", " ")).strip()
        if norm:
            out.append(norm)
    return out


def _field_present(field: str, lines: list[str], fields: dict[str, Any]) -> bool:
    if field == "custom":
        return bool(fields.get("custom"))
    if field == "edges":
        if fields.get("edges") or fields.get("chamfer") or fields.get("fillet"):
            return True
    elif field in fields and fields.get(field):
        return True
    pattern = _FIELD_PATTERNS.get(field)
    if pattern is None:
        return False
    return any(pattern.search(line) for line in lines)


def _missing_issue(field: str, **extra: Any) -> dict[str, Any]:
    code, message = _REQUIRED_CODES[field]
    out = {"code": code, "severity": "error", "field": field, "message": message}
    out.update(extra)
    return out


def render_technical_requirements(spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """生成可编辑的技术要求文本块（不写死零件，不直接写图）。"""
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        raise ValueError("spec 必须是对象")
    template = str(spec.get("template") or "general").strip().lower()
    if template not in _TEMPLATE_PRESETS:
        raise ValueError("未知技术要求模板 %r（可选：%s）" % (
            template, ", ".join(sorted(_TEMPLATE_PRESETS))))
    values: dict[str, Any] = dict(_TEMPLATE_PRESETS[template])
    for key in _TECH_FIELDS:
        if key in spec:
            values[key] = spec[key]
    custom_raw = spec.get("custom", values.get("custom", []))
    if custom_raw is None:
        custom_raw = []
    if not isinstance(custom_raw, (list, tuple)):
        raise ValueError("custom 必须是字符串数组")
    custom_lines: list[str] = []
    for idx, item in enumerate(custom_raw):
        if isinstance(item, dict):
            text = item.get("text")
        elif isinstance(item, str):
            text = item
        else:
            raise ValueError("custom[%d] 必须是字符串或 {text} 对象" % idx)
        if text is not None and str(text).strip():
            custom_lines.append(str(text).strip())
    values["custom"] = custom_lines

    required = _required_fields(spec.get("required"))
    numbering = _as_bool(spec.get("numbering"), "numbering", True)
    start_raw = spec.get("start", 1)
    if isinstance(start_raw, bool) or not isinstance(start_raw, int) or start_raw < 1:
        raise ValueError("start 必须是 >=1 的整数")

    entries: list[dict[str, str]] = []

    def add(code: str, text: Any) -> None:
        cleaned = _sentence(text)
        if cleaned:
            entries.append({"code": code, "text": cleaned})

    general_tol = values.get("generalTolerance")
    if general_tol is not None and str(general_tol).strip():
        add("generalTolerance", "未注线性尺寸公差按 %s 执行" % str(general_tol).strip())

    roughness = values.get("roughness")
    if roughness is not None and str(roughness).strip():
        r_text = str(roughness).strip()
        if "粗糙度" not in r_text:
            r_text = "未注表面粗糙度 %s" % r_text
        add("roughness", r_text)

    edges = values.get("edges")
    if edges is not None and str(edges).strip():
        add("edges", edges)
    else:
        edge_parts = []
        if values.get("chamfer") is not None and str(values.get("chamfer")).strip():
            edge_parts.append("未注倒角 %s" % str(values.get("chamfer")).strip())
        if values.get("fillet") is not None and str(values.get("fillet")).strip():
            edge_parts.append("未注圆角 %s" % str(values.get("fillet")).strip())
        if edge_parts:
            add("chamfer" if len(edge_parts) == 1 and "倒角" in edge_parts[0] else "edges",
                "，".join(edge_parts))

    for field in ("heatTreatment", "surfaceTreatment", "hardness"):
        val = values.get(field)
        if val is not None and str(val).strip():
            add(field, val)
    material = values.get("material")
    if material is not None and str(material).strip():
        m_text = str(material).strip()
        if not m_text.startswith("材料"):
            m_text = "材料：%s" % m_text
        add("material", m_text)
    for item in custom_lines:
        add("custom", item)

    lines = [e["text"] for e in entries]
    numbered = [
        "%d. %s" % (start_raw + idx, text) for idx, text in enumerate(lines)
    ] if numbering else list(lines)
    text_out = "\n".join(numbered)

    issues: list[dict[str, Any]] = []
    if not lines:
        issues.append({
            "code": "TECH_REQ_EMPTY",
            "severity": "warning",
            "field": None,
            "message": "技术要求文本块为空",
        })
    checks: dict[str, bool] = {}
    for field in required:
        present = _field_present(field, lines, values)
        checks[field] = present
        if not present:
            issues.append(_missing_issue(field))
    # 重复行检查（归一后完全相同）
    seen: set[str] = set()
    duplicates: list[str] = []
    for line in lines:
        key = _dup_key(line)
        if key in seen and key not in duplicates:
            duplicates.append(key)
        seen.add(key)
    for dup in duplicates:
        issues.append({
            "code": "TECH_REQ_DUPLICATE",
            "severity": "warning",
            "field": None,
            "message": "技术要求存在重复条目：%s" % dup,
            "text": dup,
        })

    errors = sum(1 for it in issues if it["severity"] == "error")
    warnings = sum(1 for it in issues if it["severity"] == "warning")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": "technicalRequirements",
        "template": template,
        "blockTitle": "技术要求",
        "lines": lines,
        "numberedLines": numbered,
        "text": text_out,
        "entries": entries,
        "required": required,
        "checks": checks,
        "issues": issues,
        "counts": {
            "lines": len(lines),
            "errors": errors,
            "warnings": warnings,
        },
        "status": "fail" if errors else ("warn" if warnings else "pass"),
    }


def check_technical_requirements(notes: Any, required: Any = None) -> dict[str, Any]:
    """检查已有技术要求条目：必填项缺失（未注公差/粗糙度等）、重复、可选编号。"""
    lines = _normalize_note_lines(notes, "notes")
    req = _required_fields(required)
    issues: list[dict[str, Any]] = []
    if not lines:
        issues.append({
            "code": "TECH_REQ_MISSING",
            "severity": "error",
            "field": None,
            "message": "工程图没有任何技术要求条目",
        })
    checks: dict[str, bool] = {}
    for field in req:
        present = bool(lines) and (True if field == "custom" else _field_present(field, lines, {}))
        checks[field] = present
        if not present and lines:
            issues.append(_missing_issue(field))

    seen: set[str] = set()
    duplicates: list[str] = []
    for line in lines:
        key = _dup_key(line)
        if key in seen and key not in duplicates:
            duplicates.append(key)
        seen.add(key)
    for dup in duplicates:
        issues.append({
            "code": "TECH_REQ_DUPLICATE",
            "severity": "warning",
            "field": None,
            "message": "技术要求存在重复条目：%s" % dup,
            "text": dup,
        })

    errors = sum(1 for it in issues if it["severity"] == "error")
    warnings = sum(1 for it in issues if it["severity"] == "warning")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": "technicalRequirementsCheck",
        "status": "fail" if errors else ("warn" if warnings else "pass"),
        "lines": lines,
        "required": req,
        "checks": checks,
        "issues": issues,
        "counts": {"lines": len(lines), "errors": errors, "warnings": warnings},
    }


def check_note_readback(expected: Any, actual: Any) -> dict[str, Any]:
    """比对期望技术要求文本与工程图回读文本（逐行归一空白后按顺序/增删判定）。"""
    exp = _normalize_note_lines(expected, "expected")
    got = _normalize_note_lines(actual, "actual")
    missing: list[str] = []
    extra: list[str] = []
    got_pool: dict[str, int] = {}
    for line in got:
        got_pool[line] = got_pool.get(line, 0) + 1
    for line in exp:
        if got_pool.get(line, 0) > 0:
            got_pool[line] -= 1
        else:
            missing.append(line)
    exp_pool: dict[str, int] = {}
    for line in exp:
        exp_pool[line] = exp_pool.get(line, 0) + 1
    for line in got:
        if exp_pool.get(line, 0) > 0:
            exp_pool[line] -= 1
        else:
            extra.append(line)
    order_mismatch = bool(not missing and not extra and exp != got)
    issues: list[dict[str, Any]] = []
    if missing:
        issues.append({
            "code": "TECH_NOTE_MISSING",
            "severity": "error",
            "field": "actual",
            "message": "回读缺少 %d 条期望技术要求" % len(missing),
            "lines": missing,
        })
    if extra:
        issues.append({
            "code": "TECH_NOTE_EXTRA",
            "severity": "error",
            "field": "actual",
            "message": "回读多出 %d 条未期望技术要求" % len(extra),
            "lines": extra,
        })
    if order_mismatch:
        issues.append({
            "code": "TECH_NOTE_ORDER_MISMATCH",
            "severity": "error",
            "field": "actual",
            "message": "回读条目顺序与期望不一致",
        })
    matched = exp == got
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": "noteReadback",
        "status": "pass" if matched else "fail",
        "matched": matched,
        "expectedLines": exp,
        "actualLines": got,
        "missing": missing,
        "extra": extra,
        "orderMismatch": order_mismatch,
        "issues": issues,
        "counts": {
            "expected": len(exp),
            "actual": len(got),
            "missing": len(missing),
            "extra": len(extra),
        },
    }
