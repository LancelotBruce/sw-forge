# -*- coding: utf-8 -*-
"""运动负载特征（Motion Analysis）：重力 / 恒力 / 恒扭矩 / 列表。

SW2025 SP5.0 真桥探针口径（阶段0，2027-01-01）：
  - swFmAEMGravity=74、swFmAEMLinearForce=75、swFmAEMTorque=76、
    swFmAEMLinearSpring=81（不要用旧接口 79）、swFmAEMLinearDamper=83、
    swFmAEM3DContact=85。
  - 负载特征 GetTypeName2() 分别为 AEMGravity / AEMLinearForce / AEMTorque /
    AEMLinearSpring / AEMLinearDamper / AEM3DContact；GetMovementFeatures 的 typeId
    一律 102，不可用于分类。
  - GetNumOfExternalForces() 对六类负载恒为 0；列表分类只能按 typeName。
  - CreateFeature 返回值不可信（创建阻尼时曾返回前一个弹簧特征），必须以
    创建前后 GetMotionFeatures 的 (name,typeName) 差集确认新特征。
  - 重力默认 Axis=2(Z)、ReverseDirection=True(-Z)、Strength=9.80665 m/s²；
    Strength 单位 m/s²，ReverseDirection=True 表示沿轴反方向。
  - 力/扭矩 FunctionConstantValue 单位 N / N·m；ActionLocation/ActionDirection
    传装配体上下文的对应面（_corresponding），并设 ReferenceComponent。
"""

import math
import time
from collections import Counter

import sw_com

GRAVITY = 74
LINEAR_FORCE = 75
TORQUE = 76
LINEAR_SPRING_LEGACY = 79
LINEAR_SPRING = 81
LINEAR_DAMPER = 83
CONTACT_3D = 85

TYPE_NAMES = {
    GRAVITY: "AEMGravity",
    LINEAR_FORCE: "AEMLinearForce",
    TORQUE: "AEMTorque",
    LINEAR_SPRING: "AEMLinearSpring",
    LINEAR_DAMPER: "AEMLinearDamper",
    CONTACT_3D: "AEM3DContact",
}

TYPE_NAME_TO_KIND = {
    "AEMGravity": "gravity",
    "AEMLinearForce": "force",
    "AEMTorque": "torque",
    "AEMLinearSpring": "spring",
    "AEMLinearDamper": "damper",
    "AEM3DContact": "contact",
}

LOAD_KINDS = ("gravity", "force", "torque", "spring", "damper", "contact")

_GRAVITY_AXIS_INDEX = {"x": 0, "y": 1, "z": 2}
_GRAVITY_AXIS_NAME = {0: "x", 1: "y", 2: "z"}

_GRAVITY_DEFAULT_STRENGTH = 9.80665


_OPS_MODULE = None


def bind_ops(module):
    """由 ops_motion 绑定当前模块实例，避免桥按 swforge_ops_motion 加载时
    在 motion_loads 里再次 import 出第二个 ops_motion（状态/_TLB/缓存分裂）。"""
    global _OPS_MODULE
    _OPS_MODULE = module


def _om():
    # 桥会把 ops_motion.py 加载为 swforge_ops_motion；即使其它模块又 import 了
    # 同名的 ops_motion，也必须优先使用桥的当前实例，避免 _TLB/缓存状态分裂。
    import sys
    bridge_mod = sys.modules.get("swforge_ops_motion")
    if bridge_mod is not None:
        return bridge_mod
    if _OPS_MODULE is None:
        raise RuntimeError("motion_loads 尚未绑定 ops_motion 模块实例；请通过 ops_motion 调用")
    return _OPS_MODULE


def classify_features(features):
    """按 typeName 对 motionFeatures 分类计数（不依赖 GetNumOfExternalForces）。"""
    counts = {kind: 0 for kind in LOAD_KINDS}
    other = []
    for item in features or []:
        type_name = str(item.get("typeName") or "")
        kind = TYPE_NAME_TO_KIND.get(type_name)
        if kind:
            counts[kind] += 1
        else:
            other.append(item)
    return {
        "counts": counts,
        "loadFeatureCount": sum(counts.values()),
        "otherFeatureCount": len(other),
        "otherFeatures": other,
    }


def _feature_kind(type_name):
    return TYPE_NAME_TO_KIND.get(str(type_name or ""))


def _raw_feature_rows(study):
    _m = _om()
    raw = _m._invoke(study, "GetMotionFeatures")
    rows = []
    for obj in _m._as_list(raw):
        if obj is None:
            continue
        name = ""
        type_name = ""
        try:
            name = str(_m._invoke(obj, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        for getter in ("GetTypeName2", "GetTypeName"):
            try:
                got = _m._invoke(obj, getter)
                if got:
                    type_name = str(got)
                    break
            except Exception:  # noqa: BLE001
                continue
        rows.append({"obj": obj, "name": name, "typeName": type_name})
    return rows


def _raw_feature_name_type(feature):
    _m = _om()
    if feature is None:
        return "", ""
    name = ""
    type_name = ""
    try:
        name = str(_m._invoke(feature, "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    for getter in ("GetTypeName2", "GetTypeName"):
        try:
            got = _m._invoke(feature, getter)
            if got:
                type_name = str(got)
                break
        except Exception:  # noqa: BLE001
            continue
    return name, type_name


def _safe_get(obj, name, default=None):
    _m = _om()
    try:
        return _m._invoke(obj, name)
    except Exception:  # noqa: BLE001
        return default


def _round(value, nd=6):
    try:
        return round(float(value), nd)
    except Exception:  # noqa: BLE001
        return value


def _describe_definition(md, kind):
    """只返回可 JSON 序列化的定义字段；不可读字段省略，不抛异常。"""
    _m = _om()
    out = {"kind": kind}
    if kind == "gravity":
        axis = _safe_get(md, "Axis", None)
        reverse = _safe_get(md, "ReverseDirection", None)
        strength = _safe_get(md, "Strength", None)
        if axis is not None:
            out["Axis"] = _m._safe_int(axis, -1)
        if reverse is not None:
            out["ReverseDirection"] = bool(reverse)
        if strength is not None:
            out["Strength"] = _round(strength, 6)
        return out
    if kind in ("force", "torque"):
        force_type = _safe_get(md, "ForceType", None)
        if force_type is not None:
            out["ForceType"] = _m._safe_int(force_type, -1)
        action_type = _safe_get(md, "ActionType", None)
        if action_type is not None:
            out["ActionType"] = _m._safe_int(action_type, -1)
        function_type = _safe_get(md, "ForceFunctionType", None)
        if function_type is not None:
            out["ForceFunctionType"] = _m._safe_int(function_type, -1)
        constant_value = _safe_get(md, "FunctionConstantValue", None)
        if constant_value is not None:
            out["FunctionConstantValue"] = _round(constant_value, 9)
        reverse = _safe_get(md, "ReverseDirection", None)
        if reverse is not None:
            out["ReverseDirection"] = bool(reverse)
        out["actionLocation"] = _safe_get(md, "ActionLocation", None) is not None
        out["actionDirection"] = _safe_get(md, "ActionDirection", None) is not None
        out["referenceComponent"] = _safe_get(md, "ReferenceComponent", None) is not None
        return out
    if kind == "spring":
        for key in ("Type", "ReverseDirection", "HasDamper"):
            got = _safe_get(md, key, None)
            if got is not None:
                out[key] = bool(got) if key in ("ReverseDirection", "HasDamper") else _m._safe_int(got, -1)
        for key in ("SpringConstant", "FreeLength", "CoilDiameter", "WireDiameter", "DampingConstant"):
            got = _safe_get(md, key, None)
            if got is not None:
                out[key] = _round(got, 9)
        coils = _safe_get(md, "NumberOfCoils", None)
        if coils is not None:
            out["NumberOfCoils"] = _m._safe_int(coils, 0)
        return out
    if kind == "damper":
        for key in ("Type",):
            got = _safe_get(md, key, None)
            if got is not None:
                out[key] = _m._safe_int(got, 0)
        exponent = _safe_get(md, "ExponentOfDamperForceExpression", None)
        if exponent is not None:
            out["ExponentOfDamperForceExpression"] = _round(exponent, 9)
        damping = _safe_get(md, "DampingConstant", None)
        if damping is not None:
            out["DampingConstant"] = _round(damping, 9)
        return out
    if kind == "contact":
        friction = _safe_get(md, "FrictionOption", None)
        if friction is not None:
            out["FrictionOption"] = _m._safe_int(friction, -1)
        for key in (
            "StaticFrictionCoefficient", "DynamicFrictionCoefficient",
            "StaticFrictionVelocity", "DynamicFrictionVelocity",
            "RestitutionCoefficient", "Stiffness", "Penetration",
            "MaxDamping", "Exponent",
        ):
            got = _safe_get(md, key, None)
            if got is not None:
                out[key] = _round(got, 9)
        for key in ("UseRestitutionCoefficient", "SpecifyMaterial"):
            got = _safe_get(md, key, None)
            if got is not None:
                out[key] = bool(got)
        comps = _safe_get(md, "ContactComponents", None)
        if comps is not None:
            try:
                out["contactComponentCount"] = len(comps)
            except Exception:  # noqa: BLE001
                out["contactComponentCount"] = None
        return out
    return out


def _validate_definition(kind, readback, expected):
    """创建前核对关键字段；不一致直接阻止落特征。"""
    errors = []
    for key, want in (expected or {}).items():
        if key not in readback:
            errors.append("%s 缺回读" % key)
            continue
        got = readback.get(key)
        if isinstance(want, bool):
            ok = bool(got) is bool(want)
        elif isinstance(want, (int, float)) and not isinstance(want, bool):
            try:
                ok = math.isfinite(float(got)) and abs(float(got) - float(want)) <= max(1e-9, abs(float(want)) * 1e-6)
            except Exception:  # noqa: BLE001
                ok = False
        else:
            ok = got == want
        if not ok:
            errors.append("%s 期望 %r 实际 %r" % (key, want, got))
    if errors:
        raise sw_com.SwError(
            "LOAD_READBACK_MISMATCH：%s 定义写入后回读不一致（%s）；回读=%s"
            % (kind, "; ".join(errors), readback)
        )


def _field_number(args, keys, label, default=None):
    for key in keys:
        if key in args and args.get(key) is not None:
            raw = args.get(key)
            if isinstance(raw, bool):
                raise sw_com.SwError("BAD_REQUEST：%s 必须是数字，不能是布尔值" % label)
            try:
                value = float(raw)
            except Exception:  # noqa: BLE001
                raise sw_com.SwError("BAD_REQUEST：%s=%r 不是有效数字" % (label, raw))
            if not math.isfinite(value):
                raise sw_com.SwError("BAD_REQUEST：%s=%r 不能是 NaN/Inf" % (label, raw))
            return value, key
    if default is not None:
        return float(default), None
    raise sw_com.SwError("BAD_REQUEST：缺少 %s" % label)


def _first_text(args, keys):
    _m = _om()
    value, _key = _m._first_arg_value(args, keys)
    text = str(value).strip() if value is not None else ""
    return text or None


def _parse_gravity_axis(raw):
    text = str(raw if raw is not None else "-z").strip().lower().replace(" ", "")
    sign = 1
    if text.startswith("+"):
        text = text[1:]
    elif text.startswith("-"):
        sign = -1
        text = text[1:]
    if text not in _GRAVITY_AXIS_INDEX:
        raise sw_com.SwError(
            "BAD_REQUEST：gravity_axis=%r 不支持（可用 x/y/z/+x/-x/+y/-y/+z/-z）" % raw
        )
    return _GRAVITY_AXIS_INDEX[text], text, sign


def _ensure_load_study(study, args):
    """激活算例并加载 Motion 插件，要求 StudyType=4（Motion Analysis）。"""
    _m = _om()
    _m._activate(study)
    addin = None
    try:
        addin = _m._ensure_motion_addin(
            sw_com.connect(), path_override=args.get("motion_addin_path")
        )
    except Exception as exc:  # noqa: BLE001
        addin = {"attempted": True, "path": args.get("motion_addin_path"), "returnCode": None, "error": str(exc)}
    study_type = _m._safe_int(_safe_get(study, "StudyType", 0), 0)
    if study_type != 4:
        raise sw_com.SwError(
            "STUDY_TYPE_UNSUPPORTED：运动负载（重力/恒力/恒扭矩/线性弹簧/线性阻尼等）需 Motion Analysis（StudyType=4），"
            "当前 StudyType=%s；请先 motion action=set_study_type analysis=true" % study_type
        )
    return addin


def _create_load_feature(study, def_type, kind, configure, expected, load_name=None, reset_time=True):
    """创建单个负载特征：创建前回读校验，创建后用特征差集接管。"""
    _m = _om()
    expected_type = TYPE_NAMES.get(def_type, "")
    before_rows = _raw_feature_rows(study)
    before_counter = Counter((r["name"], r["typeName"]) for r in before_rows)
    before_count = _m._safe_int(_safe_get(study, "GetMotionFeaturesCount", 0), len(before_rows))

    md = _m._invoke(study, "CreateDefinition", int(def_type))
    if md is None:
        raise sw_com.SwError("LOAD_DEF_FAILED：CreateDefinition(%d) 返回空" % int(def_type))
    configure(md)
    readback = _describe_definition(md, kind)
    _validate_definition(kind, readback, expected)

    returned = _m._invoke(study, "CreateFeature", md)
    time.sleep(0.08)

    after_rows = _raw_feature_rows(study)
    after_counter = Counter((r["name"], r["typeName"]) for r in after_rows)
    new_rows = []
    seen = Counter()
    for row in after_rows:
        key = (row["name"], row["typeName"])
        seen[key] += 1
        if seen[key] > before_counter.get(key, 0):
            new_rows.append(row)
    if not new_rows:
        after_count = _m._safe_int(_safe_get(study, "GetMotionFeaturesCount", 0), len(after_rows))
        raise sw_com.SwError(
            "LOAD_NOT_CREATED：创建 %s 后特征列表未新增（%d → %d；现有：%s）"
            % (kind, before_count, after_count,
               ", ".join("%s/%s" % (r["name"], r["typeName"]) for r in after_rows) or "无")
        )
    preferred = [r for r in new_rows if r["typeName"] == expected_type]
    detected = (preferred or new_rows)[-1]
    feature = detected["obj"]
    detected_name = detected["name"]
    detected_type = detected["typeName"]

    returned_name, returned_type = _raw_feature_name_type(returned)
    create_returned_null = returned is None
    create_returned_mismatch = bool(
        returned is not None and (returned_name != detected_name or returned_type != detected_type)
    )

    rename_error = None
    final_name = detected_name
    if load_name and str(load_name) != detected_name:
        try:
            feature.Name = str(load_name)
            time.sleep(0.03)
            final_name, final_type_tmp = _raw_feature_name_type(feature)
            if final_type_tmp:
                detected_type = final_type_tmp
            if final_name != str(load_name):
                rename_error = "改名后回读为 %r" % final_name
        except Exception as exc:  # noqa: BLE001
            rename_error = "%s: %s" % (type(exc).__name__, exc)
            final_name, _ = _raw_feature_name_type(feature)

    definition_after = None
    after_def_error = None
    try:
        md_after = _m._invoke(feature, "GetDefinition")
        if md_after is not None:
            definition_after = _describe_definition(md_after, kind)
    except Exception as exc:  # noqa: BLE001
        after_def_error = "%s: %s" % (type(exc).__name__, exc)

    after_count = _m._safe_int(_safe_get(study, "GetMotionFeaturesCount", 0), len(after_rows))
    rows_for_output = _raw_feature_rows(study) or after_rows
    feature_rows = []
    for row in rows_for_output:
        feature_rows.append({
            "name": row["name"],
            "typeName": row["typeName"],
            "typeId": _m._safe_int(_safe_get(row["obj"], "GetType", 0), 0),
        })

    time_reset = None
    if reset_time:
        try:
            time_reset = _m._reset_to_start(study)
        except Exception as exc:  # noqa: BLE001
            time_reset = {"changed": False, "error": str(exc)}

    return {
        "loadName": final_name,
        "loadTypeName": detected_type or expected_type,
        "loadKind": kind,
        "requestedLoadName": str(load_name) if load_name else None,
        "renameError": rename_error,
        "definitionReadback": readback,
        "definitionReadbackAfterCreate": definition_after,
        "definitionReadbackAfterCreateError": after_def_error,
        "createReturnedNull": bool(create_returned_null),
        "createReturnedMismatch": bool(create_returned_mismatch),
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "features": feature_rows,
        "timeReset": time_reset,
    }


def _resolve_face_spec(args, comp, default_spec, default_kind, label):
    _m = _om()
    spec = args.get("load_face")
    if spec is None:
        spec = args.get("moving_face")
    radius = args.get("load_radius_mm")
    if radius is None:
        radius = args.get("moving_radius_mm")
    if spec is None and radius is None:
        spec = default_spec
    return _m._face_from_args(comp, spec, radius, default_kind=default_kind, label=label)


def _component_for_load(doc, args, action_label):
    _m = _om()
    name, _key = _m._first_arg_value(args, ("component", "moving_component", "load_component", "moving"))
    if not name:
        raise sw_com.SwError("BAD_REQUEST：%s 需要 component（或 moving_component）" % action_label)
    return _m._resolve_component(doc, str(name), "component")


def _action_gravity(doc, args):
    _m = _om()
    mgr = _m._manager(doc)
    study, names = _m._pick_study(mgr, args)
    addin = _ensure_load_study(study, args)

    raw_axis = args.get("gravity_axis")
    if raw_axis is None:
        raw_axis = args.get("axis")
    axis_index, axis_letter, axis_sign = _parse_gravity_axis(raw_axis)
    reverse_input = bool(args.get("reverse", False))
    effective_negative = (axis_sign < 0) ^ reverse_input
    direction = ("-" if effective_negative else "+") + axis_letter
    strength, strength_key = _field_number(
        args, ("strength", "gravity_strength", "gravity_acceleration"),
        "strength（重力加速度 m/s²）", default=_GRAVITY_DEFAULT_STRENGTH,
    )
    if strength <= 0:
        raise sw_com.SwError("BAD_REQUEST：strength（重力加速度）必须大于 0，当前 %r" % strength)
    load_name = _first_text(args, ("load_name", "feature_name", "name"))
    reset_time = bool(args.get("reset_time", True))

    def configure(md):
        md.Axis = int(axis_index)
        md.ReverseDirection = bool(effective_negative)
        md.Strength = float(strength)

    expected = {
        "Axis": int(axis_index),
        "ReverseDirection": bool(effective_negative),
        "Strength": float(strength),
    }
    created = _create_load_feature(
        study, GRAVITY, "gravity", configure, expected,
        load_name=load_name, reset_time=reset_time,
    )
    row = _m._summary(study)
    out = {
        "action": "gravity",
        "study": row,
        "availableStudies": names,
        "gravityAxis": direction,
        "axisIndex": int(axis_index),
        "axisLetter": axis_letter,
        "reverse": bool(effective_negative),
        "reverseInput": reverse_input,
        "strength": _round(strength, 6),
        "units": "m/s^2",
        "motionAddin": addin,
        **created,
    }
    return out


def _action_force_like(doc, args, action_name, def_type, value_keys, label, units, default_face_spec, default_face_kind):
    _m = _om()
    mgr = _m._manager(doc)
    study, names = _m._pick_study(mgr, args)
    addin = _ensure_load_study(study, args)

    comp, comp_full = _component_for_load(doc, args, action_name)
    load_face, load_geo = _resolve_face_spec(
        args, comp, default_face_spec, default_face_kind,
        "力载荷面" if action_name == "force" else "扭矩作用面",
    )
    load_ref = _m._corresponding(comp, load_face, "载荷面")

    # 力的方向：默认与载荷面相同；可显式指定方向参考组件/面。扭矩按探针口径默认同面。
    direction_comp = comp
    direction_full = comp_full
    if action_name == "force" and args.get("direction_component"):
        direction_comp, direction_full = _m._resolve_component(
            doc, args.get("direction_component"), "direction_component"
        )
        direction_face, direction_geo = _m._face_from_args(
            direction_comp, args.get("direction_face"), args.get("direction_radius_mm"),
            default_kind="plane", label="力方向参考面",
        )
        direction_ref = _m._corresponding(direction_comp, direction_face, "力方向参考面")
    else:
        direction_geo = load_geo
        direction_ref = load_ref

    raw_value, value_key = _field_number(args, value_keys, label)
    if raw_value == 0:
        raise sw_com.SwError("BAD_REQUEST：%s 不能为 0" % label)
    sign_flip = raw_value < 0
    magnitude = abs(raw_value)
    reverse_input = bool(args.get("reverse", False))
    effective_reverse = reverse_input ^ sign_flip
    load_name = _first_text(args, ("load_name", "feature_name", "name"))
    reset_time = bool(args.get("reset_time", True))

    def configure(md):
        md.ActionLocation = load_ref
        md.ActionDirection = direction_ref
        md.ReferenceComponent = comp
        md.ActionType = 0
        md.ForceFunctionType = 0
        md.FunctionConstantValue = float(magnitude)
        md.ReverseDirection = bool(effective_reverse)

    expected_force_type = 0 if action_name == "force" else 1
    expected = {
        "ForceType": expected_force_type,
        "ActionType": 0,
        "ForceFunctionType": 0,
        "FunctionConstantValue": float(magnitude),
        "ReverseDirection": bool(effective_reverse),
        "actionLocation": True,
        "actionDirection": True,
        "referenceComponent": True,
    }
    created = _create_load_feature(
        study, def_type, action_name, configure, expected,
        load_name=load_name, reset_time=reset_time,
    )
    row = _m._summary(study)
    out = {
        "action": action_name,
        "study": row,
        "availableStudies": names,
        "component": comp_full,
        "loadFace": _m._face_brief(load_geo),
        "directionFace": _m._face_brief(direction_geo),
        "directionComponent": direction_full,
        "reverse": bool(effective_reverse),
        "reverseInput": reverse_input,
        "inputValue": _round(raw_value, 9),
        "inputValueKey": value_key,
        "units": units,
        "motionAddin": addin,
        **created,
    }
    if action_name == "force":
        out["forceN"] = _round(magnitude, 9)
    else:
        out["torqueNm"] = _round(magnitude, 9)
    if direction_full != comp_full:
        out["directionFaceCount"] = _m._component_face_count(direction_comp)
        out["movingFaceCount"] = _m._component_face_count(comp)
    return out


def _action_force(doc, args):
    return _action_force_like(
        doc, args, "force", LINEAR_FORCE,
        ("force_n", "force", "magnitude", "value"),
        "force_n（恒力 N）", "N",
        {"kind": "plane", "pick": "max_z"}, "plane",
    )


def _action_torque(doc, args):
    return _action_force_like(
        doc, args, "torque", TORQUE,
        ("torque_nm", "torque", "magnitude", "value"),
        "torque_nm（恒扭矩 N·m）", "N*m",
        {"kind": "cylinder", "pick": "max_radius"}, "cylinder",
    )


def _endpoint_components(doc, args, action_label):
    """解析弹簧/阻尼两端组件（component + component2）。"""
    _m = _om()
    name1, _key1 = _m._first_arg_value(
        args, ("component", "component1", "end1_component", "moving_component", "anchor_component")
    )
    name2, _key2 = _m._first_arg_value(
        args, ("component2", "end2_component", "base_component", "relative_component", "other_component")
    )
    if not name1:
        raise sw_com.SwError("BAD_REQUEST：%s 需要 component（端点1组件）" % action_label)
    if not name2:
        raise sw_com.SwError("BAD_REQUEST：%s 需要 component2（端点2组件）" % action_label)
    comp1, full1 = _m._resolve_component(doc, str(name1), "component1")
    comp2, full2 = _m._resolve_component(doc, str(name2), "component2")
    return comp1, full1, comp2, full2


def _endpoint_face(comp, args, side, default_pick, label):
    """端点参考面：端1默认 plane/max_z，端2默认 plane/min_z。"""
    _m = _om()
    if side == 1:
        spec = args.get("end1_face")
        if spec is None:
            spec = args.get("face1")
        if spec is None:
            spec = args.get("load_face")
        radius = args.get("end1_radius_mm")
        if radius is None:
            radius = args.get("face1_radius_mm")
        if radius is None:
            radius = args.get("load_radius_mm")
    else:
        spec = args.get("end2_face")
        if spec is None:
            spec = args.get("face2")
        radius = args.get("end2_radius_mm")
        if radius is None:
            radius = args.get("face2_radius_mm")
    if spec is None and radius is None:
        spec = {"kind": "plane", "pick": default_pick}
    return _m._face_from_args(comp, spec, radius, default_kind="plane", label=label)


def _action_spring(doc, args):
    """线性弹簧（ID 81，完整 ISimulationSpringFeatureData）。"""
    _m = _om()
    mgr = _m._manager(doc)
    study, names = _m._pick_study(mgr, args)
    addin = _ensure_load_study(study, args)

    comp1, full1, comp2, full2 = _endpoint_components(doc, args, "spring")
    face1, geo1 = _endpoint_face(comp1, args, 1, "max_z", "弹簧端点1参考面")
    face2, geo2 = _endpoint_face(comp2, args, 2, "min_z", "弹簧端点2参考面")
    ref1 = _m._corresponding(comp1, face1, "弹簧端点1参考面")
    ref2 = _m._corresponding(comp2, face2, "弹簧端点2参考面")

    k, k_key = _field_number(
        args,
        ("spring_constant_n_per_m", "spring_constant", "stiffness_n_per_m", "k_n_per_m", "k", "spring_constant_n_per_mm"),
        "spring_constant_n_per_m（弹簧刚度 N/m）",
    )
    if k_key == "spring_constant_n_per_mm":
        k *= 1000.0
    if k <= 0:
        raise sw_com.SwError("BAD_REQUEST：spring_constant_n_per_m 必须大于 0，当前 %r" % k)

    free_raw, free_key = _field_number(
        args, ("free_length_mm", "free_length", "free_length_m"),
        "free_length_mm（自由长度 mm）", default=0.0,
    )
    free_mm = free_raw * 1000.0 if free_key == "free_length_m" else free_raw
    if free_mm < 0:
        raise sw_com.SwError("BAD_REQUEST：free_length_mm 不能为负，当前 %r" % free_mm)
    free_m = free_mm / 1000.0

    coil_raw, coil_key = _field_number(
        args, ("coil_diameter_mm", "coil_diameter", "coil_diameter_m"),
        "coil_diameter_mm（线圈直径 mm）", default=10.0,
    )
    coil_mm = coil_raw * 1000.0 if coil_key == "coil_diameter_m" else coil_raw
    wire_raw, wire_key = _field_number(
        args, ("wire_diameter_mm", "wire_diameter", "wire_diameter_m"),
        "wire_diameter_mm（钢丝直径 mm）", default=1.0,
    )
    wire_mm = wire_raw * 1000.0 if wire_key == "wire_diameter_m" else wire_raw
    if coil_mm <= 0 or wire_mm <= 0:
        raise sw_com.SwError("BAD_REQUEST：coil_diameter_mm 与 wire_diameter_mm 必须大于 0")
    if wire_mm >= coil_mm:
        raise sw_com.SwError(
            "BAD_REQUEST：wire_diameter_mm(%r) 必须小于 coil_diameter_mm(%r)" % (wire_mm, coil_mm)
        )
    coil_m = coil_mm / 1000.0
    wire_m = wire_mm / 1000.0

    coils_raw, _coils_key = _field_number(
        args, ("number_of_coils", "coils", "number_of_coil"),
        "number_of_coils（线圈圈数）", default=5.0,
    )
    coils_int = int(round(coils_raw))
    if coils_raw <= 0 or abs(coils_raw - coils_int) > 1e-6:
        raise sw_com.SwError("BAD_REQUEST：number_of_coils 必须为正整数，当前 %r" % coils_raw)

    damping_keys = ("damping_ns_per_m", "damping_constant", "damping_constant_ns_per_m", "spring_damping_ns_per_m")
    has_damper_raw = args.get("has_damper", args.get("spring_has_damper"))
    if has_damper_raw is None:
        has_damper = any(args.get(key) is not None for key in damping_keys)
    else:
        has_damper = bool(has_damper_raw)
    damping = None
    if has_damper:
        damping, _dkey = _field_number(args, damping_keys, "damping_ns_per_m（弹簧内阻尼 N·s/m）")
        if damping <= 0:
            raise sw_com.SwError("BAD_REQUEST：damping_ns_per_m 必须大于 0，当前 %r" % damping)

    reverse = bool(args.get("reverse", False))
    load_name = _first_text(args, ("load_name", "feature_name", "name"))
    reset_time = bool(args.get("reset_time", True))

    def configure(md):
        md.SpringConstant = float(k)
        md.FreeLength = float(free_m)
        md.CoilDiameter = float(coil_m)
        md.WireDiameter = float(wire_m)
        md.NumberOfCoils = int(coils_int)
        md.ReverseDirection = bool(reverse)
        md.HasDamper = bool(has_damper)
        if has_damper:
            md.DampingConstant = float(damping)
        md.SetEndPoints(ref1, ref2)

    expected = {
        "Type": 0,
        "SpringConstant": float(k),
        "FreeLength": float(free_m),
        "CoilDiameter": float(coil_m),
        "WireDiameter": float(wire_m),
        "NumberOfCoils": int(coils_int),
        "ReverseDirection": bool(reverse),
        "HasDamper": bool(has_damper),
    }
    if has_damper:
        expected["DampingConstant"] = float(damping)

    created = _create_load_feature(
        study, LINEAR_SPRING, "spring", configure, expected,
        load_name=load_name, reset_time=reset_time,
    )
    row = _m._summary(study)
    out = {
        "action": "spring",
        "study": row,
        "availableStudies": names,
        "component1": full1,
        "component2": full2,
        "end1Face": _m._face_brief(geo1),
        "end2Face": _m._face_brief(geo2),
        "endPointsSet": True,
        "springConstantNPerM": _round(k, 6),
        "springConstantNPerMm": _round(k / 1000.0, 9),
        "freeLengthMm": _round(free_mm, 6),
        "freeLengthM": _round(free_m, 6),
        "coilDiameterMm": _round(coil_mm, 6),
        "wireDiameterMm": _round(wire_mm, 6),
        "numberOfCoils": int(coils_int),
        "reverse": bool(reverse),
        "hasDamper": bool(has_damper),
        "dampingNsPerM": _round(damping, 9) if has_damper else None,
        "units": "N/m",
        "endpointFaceCount1": _m._component_face_count(comp1),
        "endpointFaceCount2": _m._component_face_count(comp2),
        "motionAddin": addin,
        **created,
    }
    return out


def _action_damper(doc, args):
    """线性阻尼（ID 83，ISimulationDamperFeatureData）。"""
    _m = _om()
    mgr = _m._manager(doc)
    study, names = _m._pick_study(mgr, args)
    addin = _ensure_load_study(study, args)

    comp1, full1, comp2, full2 = _endpoint_components(doc, args, "damper")
    face1, geo1 = _endpoint_face(comp1, args, 1, "max_z", "阻尼端点1参考面")
    face2, geo2 = _endpoint_face(comp2, args, 2, "min_z", "阻尼端点2参考面")
    ref1 = _m._corresponding(comp1, face1, "阻尼端点1参考面")
    ref2 = _m._corresponding(comp2, face2, "阻尼端点2参考面")

    damping, _dkey = _field_number(
        args,
        ("damping_ns_per_m", "damping_constant", "damping_constant_ns_per_m", "damping"),
        "damping_ns_per_m（阻尼系数 N·s/m）",
    )
    if damping <= 0:
        raise sw_com.SwError("BAD_REQUEST：damping_ns_per_m 必须大于 0，当前 %r" % damping)
    exponent, _ekey = _field_number(
        args, ("exponent", "damper_exponent", "force_exponent"),
        "exponent（阻尼力指数）", default=1.0,
    )
    if exponent <= 0:
        raise sw_com.SwError("BAD_REQUEST：exponent 必须大于 0，当前 %r" % exponent)
    load_name = _first_text(args, ("load_name", "feature_name", "name"))
    reset_time = bool(args.get("reset_time", True))

    def configure(md):
        md.DampingConstant = float(damping)
        exp_value = int(round(exponent)) if abs(exponent - round(exponent)) < 1e-9 else float(exponent)
        md.ExponentOfDamperForceExpression = exp_value
        md.SetEndPoints(ref1, ref2)

    expected = {
        "Type": 0,
        "DampingConstant": float(damping),
        "ExponentOfDamperForceExpression": float(exponent),
    }
    created = _create_load_feature(
        study, LINEAR_DAMPER, "damper", configure, expected,
        load_name=load_name, reset_time=reset_time,
    )
    row = _m._summary(study)
    out = {
        "action": "damper",
        "study": row,
        "availableStudies": names,
        "component1": full1,
        "component2": full2,
        "end1Face": _m._face_brief(geo1),
        "end2Face": _m._face_brief(geo2),
        "endPointsSet": True,
        "dampingNsPerM": _round(damping, 9),
        "exponent": _round(exponent, 9),
        "units": "N*s/m",
        "endpointFaceCount1": _m._component_face_count(comp1),
        "endpointFaceCount2": _m._component_face_count(comp2),
        "motionAddin": addin,
        **created,
    }
    return out


def _action_contact(doc, args):
    """三维接触（ID 85，ISimulationContactFeatureData）。"""
    _m = _om()
    mgr = _m._manager(doc)
    study, names = _m._pick_study(mgr, args)
    addin = _ensure_load_study(study, args)

    raw = args.get("components")
    if raw is None:
        raw = args.get("contact_components")
    comp_names = []
    if raw is not None:
        if isinstance(raw, str):
            comp_names = [raw]
        elif isinstance(raw, (list, tuple)):
            comp_names = list(raw)
        else:
            raise sw_com.SwError("BAD_REQUEST：components 必须是组件名数组")
    else:
        for key in ("component", "component2", "component3", "component4"):
            val = args.get(key)
            if isinstance(val, (list, tuple)):
                comp_names.extend(val)
            elif val is not None:
                comp_names.append(val)
    if not comp_names:
        raise sw_com.SwError("BAD_REQUEST：contact 需要 components 数组（或 component + component2）")

    comps = []
    full_names = []
    seen = set()
    for idx, item in enumerate(comp_names):
        if not isinstance(item, str) or not item.strip():
            raise sw_com.SwError("BAD_REQUEST：components[%d] 必须是非空组件名" % idx)
        comp, full = _m._resolve_component(doc, item.strip(), "contact component")
        if full in seen:
            raise sw_com.SwError("BAD_REQUEST：components 存在重复组件 %s" % full)
        seen.add(full)
        comps.append(comp)
        full_names.append(full)

    friction_raw = args.get("friction_option", args.get("friction", "full"))
    if isinstance(friction_raw, str):
        text = friction_raw.strip().lower()
        if text in ("off", "none", "0"):
            friction_opt = 0
        elif text in ("full", "static", "1"):
            friction_opt = 1
        elif text in ("dynamic", "2"):
            friction_opt = 2
        else:
            raise sw_com.SwError(
                "BAD_REQUEST：friction_option=%r 不支持（可用 off/full/dynamic 或 0/1/2）" % friction_raw
            )
    else:
        try:
            friction_opt = int(friction_raw)
        except Exception:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：friction_option=%r 必须是 off/full/dynamic 或 0/1/2" % friction_raw)
        if friction_opt not in (0, 1, 2):
            raise sw_com.SwError("BAD_REQUEST：friction_option=%r 必须是 0/1/2" % friction_raw)
    friction_name = {0: "off", 1: "full", 2: "dynamic"}[friction_opt]

    static_f, _ = _field_number(
        args, ("static_friction", "static_friction_coefficient", "static_friction_coef"),
        "static_friction（静摩擦系数）", default=0.3,
    )
    dynamic_f, _ = _field_number(
        args, ("dynamic_friction", "dynamic_friction_coefficient", "dynamic_friction_coef"),
        "dynamic_friction（动摩擦系数）", default=0.25,
    )
    static_vel, _ = _field_number(
        args, ("static_friction_velocity", "static_velocity"),
        "static_friction_velocity（静摩擦临界速度）", default=0.001,
    )
    dynamic_vel, _ = _field_number(
        args, ("dynamic_friction_velocity", "dynamic_velocity"),
        "dynamic_friction_velocity（动摩擦临界速度）", default=0.001,
    )
    for label, val in (
        ("static_friction", static_f), ("dynamic_friction", dynamic_f),
        ("static_friction_velocity", static_vel), ("dynamic_friction_velocity", dynamic_vel),
    ):
        if val < 0:
            raise sw_com.SwError("BAD_REQUEST：%s 不能为负，当前 %r" % (label, val))

    restitution_keys = ("restitution", "restitution_coefficient")
    use_rest_raw = args.get("use_restitution", args.get("use_restitution_coefficient"))
    if use_rest_raw is None:
        use_restitution = any(args.get(k) is not None for k in restitution_keys)
    else:
        use_restitution = bool(use_rest_raw)
    restitution = None
    if use_restitution:
        restitution, _ = _field_number(
            args, restitution_keys, "restitution（恢复系数）", default=0.5,
        )
        if restitution < 0 or restitution > 1:
            raise sw_com.SwError("BAD_REQUEST：restitution 需在 0~1 之间，当前 %r" % restitution)

    custom_specs = (
        ("Stiffness", ("stiffness", "contact_stiffness"), "stiffness（接触刚度）", "positive_or_zero"),
        ("Penetration", ("penetration", "contact_penetration"), "penetration（允许穿透量）", "positive_or_zero"),
        ("MaxDamping", ("max_damping", "contact_max_damping"), "max_damping（最大接触阻尼）", "positive_or_zero"),
        ("Exponent", ("contact_exponent", "contact_exponent_force"), "contact_exponent（接触力指数）", "positive"),
    )
    custom = {}
    for api_name, keys, label, rule in custom_specs:
        if any(args.get(k) is not None for k in keys):
            val, _ = _field_number(args, keys, label)
            if rule == "positive" and val <= 0:
                raise sw_com.SwError("BAD_REQUEST：%s 必须大于 0，当前 %r" % (label, val))
            if rule == "positive_or_zero" and val < 0:
                raise sw_com.SwError("BAD_REQUEST：%s 不能为负，当前 %r" % (label, val))
            custom[api_name] = float(val)

    specify_raw = args.get("specify_material")
    if specify_raw is None:
        specify_material = not bool(custom)
    else:
        specify_material = bool(specify_raw)
    if specify_material and custom:
        raise sw_com.SwError(
            "BAD_REQUEST：提供 stiffness/penetration/max_damping/contact_exponent 时需 specify_material=false（或省略以自动启用自定义接触参数）"
        )

    load_name = _first_text(args, ("load_name", "feature_name", "name"))
    reset_time = bool(args.get("reset_time", True))

    def configure(md):
        md.ContactComponents = sw_com.com_array(comps, "dispatch")
        md.FrictionOption = int(friction_opt)
        md.StaticFrictionCoefficient = float(static_f)
        md.DynamicFrictionCoefficient = float(dynamic_f)
        md.StaticFrictionVelocity = float(static_vel)
        md.DynamicFrictionVelocity = float(dynamic_vel)
        md.UseRestitutionCoefficient = bool(use_restitution)
        if use_restitution:
            md.RestitutionCoefficient = float(restitution)
        md.SpecifyMaterial = bool(specify_material)
        for api_name, val in custom.items():
            setattr(md, api_name, float(val))

    expected = {
        "FrictionOption": int(friction_opt),
        "StaticFrictionCoefficient": float(static_f),
        "DynamicFrictionCoefficient": float(dynamic_f),
        "StaticFrictionVelocity": float(static_vel),
        "DynamicFrictionVelocity": float(dynamic_vel),
        "UseRestitutionCoefficient": bool(use_restitution),
        "SpecifyMaterial": bool(specify_material),
        "contactComponentCount": len(comps),
    }
    if use_restitution:
        expected["RestitutionCoefficient"] = float(restitution)
    for api_name, val in custom.items():
        expected[api_name] = float(val)

    created = _create_load_feature(
        study, CONTACT_3D, "contact", configure, expected,
        load_name=load_name, reset_time=reset_time,
    )
    row = _m._summary(study)
    out = {
        "action": "contact",
        "study": row,
        "availableStudies": names,
        "components": full_names,
        "contactComponentCount": len(comps),
        "frictionOption": int(friction_opt),
        "frictionOptionName": friction_name,
        "staticFrictionCoefficient": _round(static_f, 9),
        "dynamicFrictionCoefficient": _round(dynamic_f, 9),
        "staticFrictionVelocity": _round(static_vel, 9),
        "dynamicFrictionVelocity": _round(dynamic_vel, 9),
        "useRestitutionCoefficient": bool(use_restitution),
        "restitutionCoefficient": _round(restitution, 9) if use_restitution else None,
        "specifyMaterial": bool(specify_material),
        "customMaterial": {k: _round(v, 9) for k, v in custom.items()} if custom else None,
        "motionAddin": addin,
        **created,
    }
    return out


def _describe_load_feature(row):
    _m = _om()
    type_name = row["typeName"]
    kind = _feature_kind(type_name)
    item = {
        "name": row["name"],
        "typeName": type_name,
        "kind": kind,
    }
    if not kind:
        return item
    try:
        md = _m._invoke(row["obj"], "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        item["definitionReadbackError"] = "%s: %s" % (type(exc).__name__, exc)
        return item
    if md is None:
        item["definitionReadbackError"] = "GetDefinition 返回空"
        return item
    item["definition"] = _describe_definition(md, kind)
    return item


def _action_loads(doc, args):
    """列出各算例中的负载特征（按 typeName 分类；可带 study 过滤）。"""
    _m = _om()
    mgr = _m._manager(doc)
    names = _m._study_names(mgr)
    motion_addin = None
    if names:
        try:
            motion_addin = _m._ensure_motion_addin(
                sw_com.connect(), path_override=args.get("motion_addin_path")
            )
        except Exception as exc:  # noqa: BLE001
            motion_addin = {"attempted": True, "path": args.get("motion_addin_path"), "returnCode": None, "error": str(exc)}
    wanted = args.get("study") or args.get("study_name")
    wanted = str(wanted).strip() if wanted else ""
    if wanted:
        if wanted not in names:
            raise sw_com.SwError(
                "STUDY_NOT_FOUND：找不到算例 %s（当前算例：%s）" % (wanted, ", ".join(names) or "无")
            )
        scan_names = [wanted]
    else:
        scan_names = names
    active_name = None
    for name in names:
        try:
            if bool(_m._invoke(_m._study_by_name(mgr, name), "IsActive")):
                active_name = name
                break
        except Exception:  # noqa: BLE001
            continue
    studies = []
    try:
        for name in scan_names:
            try:
                study = _m._study_by_name(mgr, name)
                activated_for_read = False
                try:
                    if not bool(_m._invoke(study, "IsActive")):
                        _m._activate(study)
                        activated_for_read = True
                except Exception:  # noqa: BLE001
                    pass
                summary = _m._summary(study)
                raw_rows = _raw_feature_rows(study)
                loads = []
                other = []
                for row in raw_rows:
                    if _feature_kind(row["typeName"]):
                        loads.append(_describe_load_feature(row))
                    else:
                        other.append({"name": row["name"], "typeName": row["typeName"]})
                row_out = dict(summary)
                row_out.update({
                    "name": name,
                    "available": True,
                    "activatedForRead": activated_for_read,
                    "loads": loads,
                    "otherMotionFeatures": other,
                })
            except Exception as exc:  # noqa: BLE001
                row_out = {"name": name, "available": False, "error": "%s: %s" % (type(exc).__name__, exc)}
            studies.append(row_out)
    finally:
        if active_name:
            try:
                previous = _m._study_by_name(mgr, active_name)
                if not bool(_m._invoke(previous, "IsActive")):
                    _m._activate(previous)
            except Exception:  # noqa: BLE001
                pass
    total_counts = {kind: 0 for kind in LOAD_KINDS}
    total_loads = 0
    for row in studies:
        for kind, count in (row.get("loadCounts") or {}).items():
            if kind in total_counts:
                total_counts[kind] += int(count or 0)
        total_loads += int(row.get("loadFeatureCount") or 0)
    out = {
        "action": "loads",
        "assembly": sw_com.doc_title(doc),
        "motionTypeLibrary": _m._TLB.get("path"),
        "motionTypeLibraryError": _m._TLB.get("error"),
        "motionAddin": motion_addin,
        "studyCount": len(studies),
        "totalLoadFeatureCount": total_loads,
        "totalLoadCounts": total_counts,
        "studies": studies,
    }
    if motion_addin is not None:
        out["motionAddinLoaded"] = bool(
            motion_addin.get("returnCode") in (0, 2) and not motion_addin.get("error")
        )
    if wanted:
        out["studyFilter"] = wanted
        out["studyNames"] = names
    return out
