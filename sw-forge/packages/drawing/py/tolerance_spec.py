# -*- coding: utf-8 -*-
"""尺寸公差请求归一化（纯函数，不碰 SolidWorks）。

把工具的宽松入参整理成 `sw_com.drawing_tolerance` 能直接消费的规格：
  - symmetric：对称 ±value（mm）
  - bilateral：上/下偏差（mm，带符号；下偏差 <= 上偏差）
  - limit：极限公差（同上下偏差，写回 IDimensionTolerance）
  - fit：孔/轴配合代号（H7/g6）；withTol=swTolFITWITHTOL(8)，symbolOnly=swTolFIT(7)
  - basic / clear：基本尺寸 / 去掉公差

GB/T 1800.2 查表只用于回读校验与提示，不替代 SolidWorks 的真实标注。
"""

from __future__ import annotations

import math
import re

# swTolType_e（SW2024 interop 核对）
TOL_NONE = 0
TOL_BASIC = 1
TOL_BILATERAL = 2
TOL_LIMIT = 3
TOL_SYMMETRIC = 4
TOL_FIT = 7          # swTolFIT（与 swTolMETRIC 同值；仅配合代号，SW 图面显示 H7/g6）
TOL_FIT_WITH_TOL = 8
TOL_FIT_ONLY = 9     # swTolFITTOLONLY（读取兼容；SW2025 普通尺寸图面可能不显示代号）

TOL_TYPE_NAMES = {
    TOL_NONE: "none",
    TOL_BASIC: "basic",
    TOL_BILATERAL: "bilateral",
    TOL_LIMIT: "limit",
    TOL_SYMMETRIC: "symmetric",
    5: "min",
    6: "max",
    TOL_FIT: "fit",
    TOL_FIT_WITH_TOL: "fitWithTol",
    TOL_FIT_ONLY: "fitOnly",
    10: "block",
    11: "general",
}

_FIT_TOKEN_RE = re.compile(r"^[A-Za-z]{1,2}\d{1,2}$")
_FIT_PAIR_RE = re.compile(r"([A-Za-z]{1,2}\d{1,2})\s*/\s*([A-Za-z]{1,2}\d{1,2})")


def _first(args, *keys):
    for key in keys:
        val = args.get(key)
        if val is not None:
            return val
    return None


def _num(value, label, positive=False, non_negative=False):
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError("%s 必须是数字（收到 %r）" % (label, value))
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s 必须是数字（收到 %r）" % (label, value))
    if not math.isfinite(num):
        raise ValueError("%s 必须是有限数字（收到 %r）" % (label, value))
    if positive and num <= 0:
        raise ValueError("%s 必须 > 0（收到 %g）" % (label, num))
    if non_negative and num < 0:
        raise ValueError("%s 不能为负（收到 %g）" % (label, num))
    return round(num, 6)


def parse_fit_pair(text):
    """从 'H7/g6' / 'Φ30H7/g6' 里拆出 (hole, shaft)。"""
    match = _FIT_PAIR_RE.search(str(text or ""))
    if not match:
        raise ValueError("配合代号应写成『孔/轴』，如 H7/g6（收到 %r）" % (text,))
    return match.group(1), match.group(2)


def _normalize_zone(zone, label):
    token = str(zone or "").strip()
    if not _FIT_TOKEN_RE.match(token):
        raise ValueError(
            "%s 公差带写法不合法：%r（单孔示例 H8；配合写 H7/g6，即『孔/轴』，示例 H7 / g6 / JS7）"
            % (label, zone))
    return token


def single_zone_grade(args):
    """识别单孔公差带请求（fitOnly/holeFit/hole 无 shaft/fit='H8'）。

    返回归一化代号（如 H8）或 None；不合法写法直接抛 ValueError。
    单轴请求不在此分支（当前只支持单孔；轴仍需 hole+shaft）。
    """
    if not isinstance(args, dict):
        return None
    for key in ("fitOnly", "fit_only", "singleFit", "single_fit"):
        val = args.get(key)
        if val is not None and str(val).strip():
            text = str(val).strip()
            return None if "/" in text else _normalize_zone(text, "单孔")
    hole = _first(args, "hole", "holeFit", "hole_fit")
    shaft = _first(args, "shaft", "shaftFit", "shaft_fit")
    if hole is not None and shaft is None:
        text = str(hole).strip()
        return None if "/" in text else _normalize_zone(text, "单孔")
    pair_text = _first(args, "fit", "fitText", "fit_text")
    if pair_text and "/" not in str(pair_text):
        return _normalize_zone(pair_text, "单孔")
    return None


def normalize_request(args):
    """把工具入参归一化；不合法时抛 ValueError（调用方转 BAD_REQUEST）。"""
    if not isinstance(args, dict):
        raise ValueError("参数必须是对象")
    name = str(args.get("name") or "").strip()
    if not name:
        raise ValueError("必须给 name（尺寸 FullName，可先用 sw_dwg_dimensions action=list 查）")

    action = str(args.get("action") or "set").strip().lower()
    action = {"read": "get", "apply": "set", "remove": "clear", "off": "clear"}.get(action, action)
    if action not in ("get", "set", "clear"):
        raise ValueError("action 只认 get / set / clear（收到 %r）" % action)
    if action == "get":
        return {"action": "get", "name": name}
    if action == "clear":
        return {"action": "clear", "name": name, "kind": "clear", "tolType": TOL_NONE}

    raw_kind_provided = _first(args, "kind", "type") is not None
    raw_kind = str(_first(args, "kind", "type") or "symmetric").strip().lower().replace("-", "_")
    # 只传 fitOnly/holeFit 单孔代号时，默认按 fit 分支处理，不必再显式写 kind。
    if not raw_kind_provided and _first(
            args, "fitOnly", "fit_only", "singleFit", "single_fit",
            "holeFit", "hole_fit", "hole", "fit", "fitText", "fit_text") is not None:
        raw_kind = "fit"
    kind_alias = {
        "sym": "symmetric",
        "symmetrical": "symmetric",
        "bi": "bilateral",
        "bilat": "bilateral",
        "lim": "limit",
        "fit_with_tol": "fit",
        "fitwithtol": "fit",
        "fit_only": "fit_only",
        "fittolonly": "fit_only",
        "symbolonly": "fit_only",
        "symbol_only": "fit_only",
        "none": "clear",
        "clear": "clear",
        "off": "clear",
    }
    kind = kind_alias.get(raw_kind, raw_kind)
    if kind not in ("symmetric", "bilateral", "limit", "fit", "fit_only", "basic", "clear"):
        raise ValueError(
            "kind 只认 symmetric / bilateral / limit / fit / basic / clear（收到 %r）" % raw_kind)

    if kind == "clear":
        return {"action": "set", "name": name, "kind": "clear", "tolType": TOL_NONE}
    if kind == "basic":
        return {"action": "set", "name": name, "kind": "basic", "tolType": TOL_BASIC}

    if kind == "symmetric":
        raw = _first(args, "value", "tol", "tolerance", "plusMinus", "plus_minus")
        val = _num(raw, "对称公差 value")
        if val < 0:
            raise ValueError("对称公差 value 不能为负（收到 %g）；要单边请用 bilateral" % val)
        return {
            "action": "set", "name": name, "kind": "symmetric",
            "tolType": TOL_SYMMETRIC, "valueMm": val,
            "minMm": round(-val, 6), "maxMm": val,
        }

    if kind in ("bilateral", "limit"):
        upper = _first(args, "upper", "upperMm", "upper_mm", "tolUpper", "plus")
        lower = _first(args, "lower", "lowerMm", "lower_mm", "tolLower", "minus")
        if upper is None or lower is None:
            raise ValueError("%s 必须同时给 upper（上偏差 mm）和 lower（下偏差 mm）" % kind)
        upper = _num(upper, "上偏差 upper")
        lower = _num(lower, "下偏差 lower")
        if lower > upper:
            raise ValueError("下偏差不能大于上偏差（lower=%g，upper=%g）" % (lower, upper))
        return {
            "action": "set", "name": name, "kind": kind,
            "tolType": TOL_BILATERAL if kind == "bilateral" else TOL_LIMIT,
            "minMm": lower, "maxMm": upper,
        }

    # fit / fit_only
    hole = _first(args, "hole", "holeFit", "hole_fit")
    shaft = _first(args, "shaft", "shaftFit", "shaft_fit")
    pair_text = _first(args, "fit", "fitText", "fit_text")
    single_zone = single_zone_grade(args)
    if single_zone:
        nominal_raw = _first(args, "nominalMm", "nominal_mm", "d")
        if nominal_raw in (None, ""):
            raise ValueError(
                "单孔公差带 %s 需给 nominalMm（或由尺寸当前值自动读取后重试）"
                % single_zone)
        nominal = _num(nominal_raw, "名义尺寸 nominalMm", positive=True)
        try:
            import gb_check  # 延迟导入，避免纯归一化也被表依赖拖住
            gb = gb_check.lookup_iso_tol(single_zone, nominal)
        except ValueError as exc:
            raise ValueError("单孔公差带 %s 查表失败：%s" % (single_zone, exc))
        # SW 原生 SetFitValues 需要孔/轴成对；单孔用 GB/T 1800.2 转等效上下偏差写
        # 双边公差（type=2），回包保留请求代号与查表结果，语义清晰且回读可校验。
        return {
            "action": "set", "name": name,
            "kind": "bilateral", "tolType": TOL_BILATERAL,
            "minMm": gb["lower_mm"], "maxMm": gb["upper_mm"],
            "fitDisplay": single_zone,
            "singleZone": single_zone, "singleKind": "hole",
            "requestedKind": kind,
            "equivalent": "bilateral",
            "nominalMm": nominal,
            "gbEquivalent": gb,
        }
    if (hole is None or shaft is None) and pair_text:
        parsed_hole, parsed_shaft = parse_fit_pair(pair_text)
        hole = hole if hole is not None else parsed_hole
        shaft = shaft if shaft is not None else parsed_shaft
    if hole is None or shaft is None:
        raise ValueError(
            "配合公差必须给 hole + shaft（如 H7 / g6），或给 fit='H7/g6'；"
            "单孔可只给 hole='H8'（或 fitOnly='H8'，按 GB 表转等效上下偏差）")
    hole = _normalize_zone(hole, "孔")
    shaft = _normalize_zone(shaft, "轴")

    fit_mode = "symbolOnly" if kind == "fit_only" else "withTol"
    raw_mode = _first(args, "fitMode", "fit_mode")
    if raw_mode is not None and str(raw_mode).strip():
        mode = str(raw_mode).strip().lower().replace("-", "_")
        if mode in ("withtol", "with_tol", "tol", "values", "number", "numeric"):
            fit_mode = "withTol"
        elif mode in ("symbolonly", "symbol_only", "only", "symbol", "text"):
            fit_mode = "symbolOnly"
        else:
            raise ValueError("fitMode 只认 withTol / symbolOnly（收到 %r）" % raw_mode)

    nominal_raw = _first(args, "nominalMm", "nominal_mm", "d")
    nominal = _num(nominal_raw, "名义尺寸 nominalMm", positive=True) if nominal_raw not in (None, "") else None
    return {
        "action": "set", "name": name,
        "kind": "fit" if fit_mode == "withTol" else "fit_only",
        # 实机 SW2025：swTolFIT(7) 图面显示 H7/g6；swTolFITTOLONLY(9) 普通尺寸图面不显示代号，
        # 所以“仅代号”走 swTolFIT(7)。
        "tolType": TOL_FIT_WITH_TOL if fit_mode == "withTol" else TOL_FIT,
        "fitMode": fit_mode, "hole": hole, "shaft": shaft,
        "fitDisplay": "%s/%s" % (hole, shaft),
        "nominalMm": nominal,
    }


def resolve_fit_gb(hole, shaft, nominal_mm):
    """按 GB/T 1800.2 查孔/轴极限偏差并算间隙/过盈（纯查表，查不到不猜）。"""
    import gb_check  # 延迟导入，避免纯归一化也被表依赖拖住

    try:
        nominal = float(nominal_mm)
    except (TypeError, ValueError):
        nominal = 0.0
    if not (nominal > 0):
        return {
            "status": "NO_NOMINAL",
            "message": "未拿到名义尺寸（nominalMm 或尺寸当前值），未查 GB 表",
        }
    try:
        h = gb_check.lookup_iso_tol(hole, nominal)
        s = gb_check.lookup_iso_tol(shaft, nominal)
    except ValueError as exc:
        return {"status": "NOT_IN_TABLE", "nominalMm": round(nominal, 4), "message": str(exc)}

    c_min = round(h["lower_mm"] - s["upper_mm"], 4)
    c_max = round(h["upper_mm"] - s["lower_mm"], 4)
    if c_min >= 0:
        fit_class = "clearance"
    elif c_max <= 0:
        fit_class = "interference"
    else:
        fit_class = "transition"
    return {
        "status": "ok",
        "nominalMm": round(nominal, 4),
        "hole": h,
        "shaft": s,
        "fit": "%s/%s" % (h["zone"], s["zone"]),
        "fitClass": fit_class,
        "clearanceMinMm": c_min,
        "clearanceMaxMm": c_max,
        "std": h["std"],
    }