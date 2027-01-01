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


def _endpoint_entity_summary(obj):
    """弹簧/阻尼端点实体摘要；不返回 COM 对象，便于 JSON 回读比对。"""
    if obj is None:
        return None
    _m = _om()
    out = {}
    sw_type = _safe_get(obj, "GetType", None)
    if sw_type is not None:
        out["swType"] = _m._safe_int(sw_type, None)
    face_id = _safe_get(obj, "GetFaceId", None)
    if face_id is not None:
        out["faceId"] = _m._safe_int(face_id, None)
    try:
        surf = sw_com._value(obj, "GetSurface")
        if surf is not None:
            is_plane = _safe_get(surf, "IsPlane", None)
            if is_plane is not None:
                out["isPlane"] = bool(is_plane)
            if is_plane:
                pp = sw_com._value(surf, "PlaneParams")
                if pp is not None and len(pp) >= 6:
                    out["normal"] = [_round(float(pp[i]), 6) for i in range(3)]
                    out["pointMm"] = [_round(float(pp[i]) * 1000.0, 6) for i in range(3, 6)]
    except Exception as exc:  # noqa: BLE001
        out["surfaceError"] = "%s: %s" % (type(exc).__name__, exc)
    return out


def _read_endpoints(md):
    """调用 ISimulationSpring/DamperFeatureData.GetEndPoints 读回两端。

    SW2025 SP5.0 实测：前两个出参必须是 VT_BYREF|VT_DISPATCH（
    `com_byref_dispatch()`），传 `_byref_variant()` 会报“类型不匹配”；
    后两个是 byref long（swSelectType_e）。返回 bool 在本机可能为 None，
    但出参已填，故以两个出参实体是否存在为准，error 仅在异常时出现。
    """
    out = {}
    try:
        o1 = sw_com.com_byref_dispatch()
        o2 = sw_com.com_byref_dispatch()
        t1 = sw_com._byref_int(0)
        t2 = sw_com._byref_int(0)
        sw_com._value(md, "GetEndPoints", o1, o2, t1, t2)
        out["type1"] = int(getattr(t1, "value", 0) or 0)
        out["type2"] = int(getattr(t2, "value", 0) or 0)
        out["end1"] = _endpoint_entity_summary(getattr(o1, "value", None))
        out["end2"] = _endpoint_entity_summary(getattr(o2, "value", None))
    except Exception as exc:  # noqa: BLE001
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
    return out


def _contact_components_names(md):
    """读回 3D 接触的组件名列表（ContactComponents 元素是 IComponent2）。"""
    comps = _safe_get(md, "ContactComponents", None)
    if comps is None:
        return None
    try:
        items = list(comps)
    except Exception:  # noqa: BLE001
        return None
    names = []
    for comp in items:
        name = _safe_get(comp, "Name2", None)
        if not name:
            name = _safe_get(comp, "Name", None)
        names.append(str(name) if name else None)
    return names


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
        out["endpoints"] = _read_endpoints(md)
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
        out["endpoints"] = _read_endpoints(md)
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
            names = _contact_components_names(md)
            if names is not None:
                out["contactComponents"] = names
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
    exp_int = int(round(exponent))
    if abs(exponent - exp_int) > 1e-6:
        raise sw_com.SwError(
            "BAD_REQUEST：exponent（阻尼力指数）在 SW2025 只接受正整数（写入 1.5 回读为 2），当前 %r" % exponent
        )
    exponent = float(exp_int)
    load_name = _first_text(args, ("load_name", "feature_name", "name"))
    reset_time = bool(args.get("reset_time", True))

    def configure(md):
        md.DampingConstant = float(damping)
        md.ExponentOfDamperForceExpression = int(exp_int)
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


LOAD_KINDS = ("gravity", "force", "torque", "spring", "damper", "contact")


def _arg_any(args, keys):
    return any(args.get(key) is not None for key in keys)


def _wait_feature_rows(study):
    """激活算例后立即读 GetMotionFeatures 可能短暂为 0（实测需约 0.5 s 稳定）。"""
    rows = _raw_feature_rows(study)
    if rows:
        return rows
    for _ in range(10):
        time.sleep(0.1)
        rows = _raw_feature_rows(study)
        if rows:
            return rows
    return rows


def _classify_rows(rows):
    out = []
    for row in rows:
        item = dict(row)
        item["kind"] = _feature_kind(item.get("typeName"))
        out.append(item)
    return out


def _pick_load_target(study, args, action_label):
    rows = _classify_rows(_wait_feature_rows(study))
    loads = [r for r in rows if r.get("kind") in LOAD_KINDS]
    wanted = _first_text(args, ("load_name", "target_load", "target_name", "feature_name"))
    if wanted:
        wanted = str(wanted).strip()
        target = next((r for r in loads if r["name"] == wanted), None)
        if target is None:
            other = next((r for r in rows if r["name"] == wanted), None)
            if other is not None:
                raise sw_com.SwError(
                    "LOAD_NOT_FOUND：%s 不是运动负载特征（typeName=%s）；现有负载：%s"
                    % (wanted, other.get("typeName"), ", ".join(r["name"] for r in loads) or "无")
                )
            raise sw_com.SwError(
                "LOAD_NOT_FOUND：算例找不到负载 %s（现有负载：%s）"
                % (wanted, ", ".join(r["name"] for r in loads) or "无")
            )
    elif len(loads) == 1:
        target = loads[0]
    elif not loads:
        raise sw_com.SwError("LOAD_NOT_FOUND：算例 %s 没有可操作的运动负载" % (args.get("study") or ""))
    else:
        raise sw_com.SwError(
            "LOAD_NAME_REQUIRED：算例有多个运动负载（%s），请用 load_name 指定"
            % ", ".join(r["name"] for r in loads)
        )
    kind_raw = _first_text(args, ("load_kind", "kind", "load_type", "type"))
    if kind_raw:
        text = str(kind_raw).strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "gravity": "gravity", "aemgravity": "gravity",
            "force": "force", "linear_force": "force", "aemlinearforce": "force",
            "torque": "torque", "linear_torque": "torque", "aemtorque": "torque",
            "spring": "spring", "linear_spring": "spring", "aemlinearspring": "spring",
            "damper": "damper", "linear_damper": "damper", "aemlineardamper": "damper",
            "contact": "contact", "3d_contact": "contact", "contact3d": "contact", "aem3dcontact": "contact",
        }
        norm = aliases.get(text)
        if norm is None:
            raise sw_com.SwError(
                "BAD_REQUEST：load_kind=%r 不支持（可用 gravity/force/torque/spring/damper/contact）" % kind_raw
            )
        if norm != target["kind"]:
            raise sw_com.SwError(
                "LOAD_KIND_MISMATCH：负载 %s 实际是 %s（%s），与 load_kind=%s 不一致"
                % (target["name"], target["kind"], target["typeName"], norm)
            )
    return target, loads, rows


def _contact_material_ids(md):
    ids = []
    for idx in (0, 1):
        try:
            ids.append(int(sw_com._value(md, "MaterialID", idx)))
        except Exception:  # noqa: BLE001
            ids.append(None)
    return ids


def _contact_snapshot(md):
    """取接触定义当前全部可改参数，供删除重建时无损继承。"""
    snap = {}
    for key in (
        "FrictionOption", "StaticFrictionCoefficient", "DynamicFrictionCoefficient",
        "StaticFrictionVelocity", "DynamicFrictionVelocity",
        "UseRestitutionCoefficient", "RestitutionCoefficient",
        "SpecifyMaterial", "Stiffness", "Penetration", "MaxDamping", "Exponent",
    ):
        val = _safe_get(md, key, None)
        if val is not None:
            snap[key] = val
    snap["_materialIds"] = _contact_material_ids(md)
    return snap


def _configure_contact_from_snapshot(md_new, snap, comps):
    """用重建快照填充新的 3D 接触定义。

    SW2025 SP5.0 实测：已有定义的 ContactComponents setter 是并集语义
    （写 [A,C] 会读回 [A,B,C]），无法移除旧组件；因此组件替换走
    “新建临时特征→删旧→改名”，新定义从空开始可得到准确的组件数组。
    """
    md_new.ContactComponents = sw_com.com_array(comps, "dispatch")
    for key in (
        "FrictionOption", "StaticFrictionCoefficient", "DynamicFrictionCoefficient",
        "StaticFrictionVelocity", "DynamicFrictionVelocity",
    ):
        if snap.get(key) is not None:
            setattr(md_new, key, int(snap[key]) if key == "FrictionOption" else float(snap[key]))
    use_rest = bool(snap.get("UseRestitutionCoefficient", True))
    md_new.UseRestitutionCoefficient = use_rest
    if use_rest and snap.get("RestitutionCoefficient") is not None:
        md_new.RestitutionCoefficient = float(snap["RestitutionCoefficient"])
    specify = bool(snap.get("SpecifyMaterial", True))
    md_new.SpecifyMaterial = specify
    if not specify:
        for key in ("Stiffness", "Penetration", "MaxDamping", "Exponent"):
            if snap.get(key) is not None:
                setattr(md_new, key, float(snap[key]))


def _contact_expected_from_snapshot(snap, full_names):
    expected = {"contactComponentCount": len(full_names)}
    for key in (
        "FrictionOption", "StaticFrictionCoefficient", "DynamicFrictionCoefficient",
        "StaticFrictionVelocity", "DynamicFrictionVelocity", "UseRestitutionCoefficient",
    ):
        if snap.get(key) is not None:
            val = snap[key]
            if key == "FrictionOption":
                expected[key] = int(val)
            elif key == "UseRestitutionCoefficient":
                expected[key] = bool(val)
            else:
                expected[key] = float(val)
    if bool(snap.get("UseRestitutionCoefficient", True)) and snap.get("RestitutionCoefficient") is not None:
        expected["RestitutionCoefficient"] = float(snap["RestitutionCoefficient"])
    specify = bool(snap.get("SpecifyMaterial", True))
    expected["SpecifyMaterial"] = specify
    if not specify:
        for key in ("Stiffness", "Penetration", "MaxDamping", "Exponent"):
            if snap.get(key) is not None:
                expected[key] = float(snap[key])
    return expected


def _delete_motion_feature_obj(doc, feature, label):
    """按已验证的 Select2(True,0)+EditDelete 路径删除运动特征。"""
    _m = _om()
    try:
        _m._invoke(doc, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    selected = False
    sel_error = None
    try:
        selected = bool(_m._invoke(feature, "Select2", True, 0))
    except Exception as exc:  # noqa: BLE001
        sel_error = "%s: %s" % (type(exc).__name__, exc)
    if not selected:
        try:
            sel_count = _m._safe_int(_m._invoke(doc.SelectionManager, "GetSelectedObjectCount2", -1), 0)
            selected = sel_count > 0
        except Exception:  # noqa: BLE001
            pass
    if not selected:
        raise sw_com.SwError("无法选中运动特征 %s（%s）" % (label, sel_error or "Select2 返回 False"))
    try:
        _m._invoke(doc, "EditDelete")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EditDelete 删除运动特征 %s 失败（%s: %s）" % (label, type(exc).__name__, exc))
    finally:
        try:
            _m._invoke(doc, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass
    time.sleep(0.08)


def _recreate_contact_load(doc, study, old_feature, old_name, final_name, comps, full_names, snap):
    """组件需要移除/替换时重建 3D 接触：先建新临时特征，成功后再删旧并改名。"""
    _m = _om()
    existing_names = {r["name"] for r in _raw_feature_rows(study)}
    temp_name = "%s__recreate_tmp" % old_name
    while temp_name in existing_names:
        temp_name += "_"
    expected = _contact_expected_from_snapshot(snap, full_names)

    def configure(md_new):
        _configure_contact_from_snapshot(md_new, snap, comps)

    try:
        created = _create_load_feature(
            study, CONTACT_3D, "contact", configure, expected,
            load_name=temp_name, reset_time=False,
        )
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "LOAD_UPDATE_FAILED：接触组件替换需重建特征，新建临时特征失败（旧特征保留）：%s: %s"
            % (type(exc).__name__, exc)
        )
    rows = _raw_feature_rows(study)
    new_row = next((r for r in rows if r["name"] == temp_name and r["typeName"] == TYPE_NAMES[CONTACT_3D]), None)
    if new_row is None:
        raise sw_com.SwError(
            "LOAD_UPDATE_FAILED：接触重建后找不到临时特征 %s（旧特征保留）" % temp_name
        )
    new_feature = new_row["obj"]
    created_def = created.get("definitionReadbackAfterCreate") or created.get("definitionReadback") or {}
    created_names = [str(n) for n in (created_def.get("contactComponents") or []) if n]
    if set(created_names) != set(full_names):
        try:
            _delete_motion_feature_obj(doc, new_feature, temp_name)
        except Exception:  # noqa: BLE001
            pass
        raise sw_com.SwError(
            "LOAD_UPDATE_FAILED：接触重建出的新特征组件集合不符期望 %r 实际 %r，已删除临时特征并保留旧特征"
            % (full_names, created_names)
        )
    try:
        _delete_motion_feature_obj(doc, old_feature, old_name)
    except Exception as exc:  # noqa: BLE001
        try:
            _delete_motion_feature_obj(doc, new_feature, temp_name)
        except Exception:  # noqa: BLE001
            pass
        raise sw_com.SwError(
            "LOAD_UPDATE_FAILED：接触组件替换重建后删除旧特征失败，已尝试清理临时特征：%s" % exc
        )
    rows_after_del = _raw_feature_rows(study)
    still_old = next((r for r in rows_after_del if r["name"] == old_name and r["typeName"] == TYPE_NAMES[CONTACT_3D]), None)
    if still_old is not None:
        raise sw_com.SwError("LOAD_UPDATE_FAILED：接触重建后旧特征 %s 仍在（%d 个特征）" % (old_name, len(rows_after_del)))
    new_row2 = next(
        (r for r in rows_after_del if r["name"] == temp_name and r["typeName"] == TYPE_NAMES[CONTACT_3D]), None
    )
    if new_row2 is None:
        raise sw_com.SwError("LOAD_UPDATE_FAILED：删除旧接触后找不到临时特征 %s" % temp_name)
    new_feature2 = new_row2["obj"]
    if temp_name != final_name:
        try:
            new_feature2.Name = final_name
            time.sleep(0.05)
            got_name, got_type = _raw_feature_name_type(new_feature2)
            if got_name != final_name:
                raise sw_com.SwError("改名后回读为 %r" % got_name)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "LOAD_UPDATE_FAILED：接触重建后改名失败（当前 %s → 目标 %s；%s: %s）"
                % (temp_name, final_name, type(exc).__name__, exc)
            )
    rows_final = _raw_feature_rows(study)
    final_row = next(
        (r for r in rows_final if r["name"] == final_name and r["typeName"] == TYPE_NAMES[CONTACT_3D]), None
    )
    if final_row is None:
        raise sw_com.SwError("LOAD_UPDATE_FAILED：接触重建改名后找不到特征 %s" % final_name)
    md_after = _m._invoke(final_row["obj"], "GetDefinition")
    if md_after is None:
        raise sw_com.SwError("LOAD_UPDATE_FAILED：接触重建后 GetDefinition 返回空")
    after = _describe_definition(md_after, "contact")
    _validate_definition("contact", after, expected)
    final_names = [str(n) for n in (after.get("contactComponents") or []) if n]
    if set(final_names) != set(full_names):
        raise sw_com.SwError(
            "LOAD_UPDATE_FAILED：接触重建改名后组件集合期望 %r 实际 %r"
            % (full_names, final_names)
        )
    info = {
        "recreated": True,
        "reason": "SolidWorks 2025 的 ContactComponents setter 为并集语义，无法移除旧组件；已删除旧特征并重建",
        "oldName": old_name,
        "tempName": temp_name,
        "finalName": final_name,
        "deletedOld": True,
        "materialIdsBefore": snap.get("_materialIds"),
        "materialIdsAfter": _contact_material_ids(md_after),
        "createdDefinition": created.get("definitionReadback"),
        "createdDefinitionAfterCreate": created.get("definitionReadbackAfterCreate"),
    }
    return final_row["obj"], info


def _action_set_load(doc, args):
    """修改已有运动负载：GetDefinition 就地改传入字段 -> ModifyDefinition -> 回读校验。"""
    _m = _om()
    mgr = _m._manager(doc)
    study, names = _m._pick_study(mgr, args)
    addin = _ensure_load_study(study, args)
    target, load_rows, all_rows = _pick_load_target(study, args, "set_load")
    feature = target["obj"]
    old_name = target["name"]
    kind = target["kind"]
    type_name = target["typeName"]
    if bool(_safe_get(study, "IsPlaying", False)):
        _m._trigger(study, "Stop")
        time.sleep(0.05)
    reset_time = bool(args.get("reset_time", True))
    time_reset = None
    if reset_time:
        try:
            time_reset = _m._reset_to_start(study)
        except Exception as exc:  # noqa: BLE001
            time_reset = {"changed": False, "error": str(exc)}

    md = _m._invoke(feature, "GetDefinition")
    if md is None:
        raise sw_com.SwError("LOAD_UPDATE_FAILED：%s.GetDefinition 返回空" % old_name)
    before = _describe_definition(md, kind)
    expected = {}
    changed = []
    extra = {}
    contact_recreate = False
    desired_contact_components = None
    desired_contact_names = None

    def mark(field):
        if field not in changed:
            changed.append(field)

    if kind == "gravity":
        axis_keys = ("gravity_axis", "axis")
        rev_given = args.get("reverse") is not None
        if _arg_any(args, axis_keys):
            idx, letter, sign = _parse_gravity_axis(args.get("gravity_axis", args.get("axis")))
            eff_neg = (sign < 0) ^ bool(args.get("reverse", False)) if rev_given else (sign < 0)
            md.Axis = int(idx)
            md.ReverseDirection = bool(eff_neg)
            expected["Axis"] = int(idx)
            expected["ReverseDirection"] = bool(eff_neg)
            mark("gravity_axis")
            if rev_given:
                mark("reverse")
            extra["gravityAxis"] = ("-" if eff_neg else "+") + letter
            extra["axisIndex"] = int(idx)
            extra["axisLetter"] = letter
            extra["reverse"] = bool(eff_neg)
        elif rev_given:
            eff_neg = bool(args.get("reverse"))
            md.ReverseDirection = eff_neg
            expected["ReverseDirection"] = eff_neg
            mark("reverse")
            cur_axis = _m._safe_int(before.get("Axis", _safe_get(md, "Axis", 2)), 2)
            letter = {0: "x", 1: "y", 2: "z"}.get(cur_axis, "z")
            extra["gravityAxis"] = ("-" if eff_neg else "+") + letter
            extra["axisIndex"] = cur_axis
            extra["axisLetter"] = letter
            extra["reverse"] = eff_neg
        strength_keys = ("strength", "gravity_strength", "gravity_acceleration")
        if _arg_any(args, strength_keys):
            val, _ = _field_number(args, strength_keys, "strength（重力加速度 m/s²）")
            if val <= 0:
                raise sw_com.SwError("BAD_REQUEST：strength（重力加速度）必须大于 0，当前 %r" % val)
            md.Strength = float(val)
            expected["Strength"] = float(val)
            mark("strength")
            extra["strength"] = _round(val, 6)

    elif kind in ("force", "torque"):
        action_name = kind
        default_face_spec = {"kind": "plane", "pick": "max_z"} if kind == "force" else {"kind": "cylinder", "pick": "max_radius"}
        default_face_kind = "plane" if kind == "force" else "cylinder"
        loc_keys = ("component", "moving_component", "load_component", "moving",
                    "load_face", "moving_face", "load_radius_mm", "moving_radius_mm")
        dir_keys = ("direction_component", "direction_face", "direction_radius_mm")
        loc_given = _arg_any(args, loc_keys)
        dir_given = _arg_any(args, dir_keys)
        if kind == "torque" and dir_given:
            raise sw_com.SwError("BAD_REQUEST：torque 不支持 direction_component/direction_face 参数")
        comp = None
        comp_full = None
        load_ref = None
        if loc_given:
            comp_name, _ = _m._first_arg_value(args, ("component", "moving_component", "load_component", "moving"))
            if comp_name:
                comp, comp_full = _m._resolve_component(doc, str(comp_name), "component")
            else:
                comp = _safe_get(md, "ReferenceComponent", None)
                if comp is None:
                    raise sw_com.SwError("BAD_REQUEST：修改载荷面需要 component（定义里取不到 ReferenceComponent）")
                comp_full = str(_safe_get(comp, "Name2", "") or "")
            spec = args.get("load_face", args.get("moving_face"))
            radius = args.get("load_radius_mm", args.get("moving_radius_mm"))
            if spec is None and radius is None:
                spec = default_face_spec
            face, geo = _m._face_from_args(
                comp, spec, radius, default_kind=default_face_kind,
                label="力载荷面" if kind == "force" else "扭矩作用面",
            )
            load_ref = _m._corresponding(comp, face, "载荷面")
            md.ActionLocation = load_ref
            md.ReferenceComponent = comp
            expected["actionLocation"] = True
            expected["referenceComponent"] = True
            mark("component")
            mark("load_face")
            extra["component"] = comp_full
            extra["loadFace"] = _m._face_brief(geo)
            if kind == "force" and not dir_given:
                md.ActionDirection = load_ref
                expected["actionDirection"] = True
                mark("direction")
                extra["directionComponent"] = comp_full
                extra["directionFace"] = _m._face_brief(geo)
            elif kind == "torque":
                md.ActionDirection = load_ref
                expected["actionDirection"] = True
        if dir_given:
            dir_comp_name = args.get("direction_component")
            if dir_comp_name:
                dir_comp, dir_full = _m._resolve_component(doc, str(dir_comp_name), "direction_component")
            else:
                if comp is None:
                    comp = _safe_get(md, "ReferenceComponent", None)
                    if comp is None:
                        raise sw_com.SwError("BAD_REQUEST：修改力方向需要 direction_component 或已有 ReferenceComponent")
                    comp_full = str(_safe_get(comp, "Name2", "") or "")
                dir_comp, dir_full = comp, comp_full
            dir_face, dir_geo = _m._face_from_args(
                dir_comp, args.get("direction_face"), args.get("direction_radius_mm"),
                default_kind="plane", label="力方向参考面",
            )
            dir_ref = _m._corresponding(dir_comp, dir_face, "力方向参考面")
            md.ActionDirection = dir_ref
            expected["actionDirection"] = True
            mark("direction")
            extra["directionComponent"] = dir_full
            extra["directionFace"] = _m._face_brief(dir_geo)
            extra["directionFaceCount"] = _m._component_face_count(dir_comp)
            if comp_full:
                extra["movingFaceCount"] = _m._component_face_count(comp)
        value_keys = (
            ("force_n", "force", "magnitude", "value")
            if kind == "force" else ("torque_nm", "torque", "magnitude", "value")
        )
        label = "force_n（恒力 N）" if kind == "force" else "torque_nm（恒扭矩 N·m）"
        rev_in = args.get("reverse") if args.get("reverse") is not None else None
        if _arg_any(args, value_keys):
            raw_val, _ = _field_number(args, value_keys, label)
            if raw_val == 0:
                raise sw_com.SwError("BAD_REQUEST：%s 不能为 0" % label)
            sign_flip = raw_val < 0
            magnitude = abs(raw_val)
            cur_rev = bool(before.get("ReverseDirection", _safe_get(md, "ReverseDirection", False)))
            if rev_in is not None:
                eff_rev = bool(rev_in) ^ sign_flip
            else:
                eff_rev = cur_rev ^ sign_flip
            md.FunctionConstantValue = float(magnitude)
            md.ReverseDirection = bool(eff_rev)
            expected["FunctionConstantValue"] = float(magnitude)
            expected["ReverseDirection"] = bool(eff_rev)
            mark("value")
            if eff_rev != cur_rev:
                mark("direction")
            extra["reverse"] = bool(eff_rev)
            extra["inputValue"] = _round(raw_val, 9)
            if kind == "force":
                extra["forceN"] = _round(magnitude, 9)
            else:
                extra["torqueNm"] = _round(magnitude, 9)
        elif rev_in is not None:
            md.ReverseDirection = bool(rev_in)
            expected["ReverseDirection"] = bool(rev_in)
            mark("reverse")
            extra["reverse"] = bool(rev_in)

    elif kind in ("spring", "damper"):
        geom_keys = (
            "component", "component1", "end1_component", "moving_component", "anchor_component",
            "component2", "end2_component", "base_component", "relative_component", "other_component",
            "end1_face", "face1", "load_face", "end1_radius_mm",
            "end2_face", "face2", "end2_radius_mm",
        )
        if _arg_any(args, geom_keys):
            c1, f1, c2, f2 = _endpoint_components(doc, args, kind)
            face1, geo1 = _endpoint_face(c1, args, 1, "max_z", ("弹簧" if kind == "spring" else "阻尼") + "端点1参考面")
            face2, geo2 = _endpoint_face(c2, args, 2, "min_z", ("弹簧" if kind == "spring" else "阻尼") + "端点2参考面")
            ref1 = _m._corresponding(c1, face1, "端点1参考面")
            ref2 = _m._corresponding(c2, face2, "端点2参考面")
            md.SetEndPoints(ref1, ref2)
            mark("endpoints")
            extra.update({
                "component1": f1, "component2": f2,
                "end1Face": _m._face_brief(geo1), "end2Face": _m._face_brief(geo2),
                "endPointsSet": True,
                "endpointFaceCount1": _m._component_face_count(c1),
                "endpointFaceCount2": _m._component_face_count(c2),
            })

        if kind == "spring":
            k_keys = ("spring_constant_n_per_m", "spring_constant", "stiffness_n_per_m", "k_n_per_m", "k", "spring_constant_n_per_mm")
            if _arg_any(args, k_keys):
                k, k_key = _field_number(args, k_keys, "spring_constant_n_per_m（弹簧刚度 N/m）")
                if k_key == "spring_constant_n_per_mm":
                    k *= 1000.0
                if k <= 0:
                    raise sw_com.SwError("BAD_REQUEST：spring_constant_n_per_m 必须大于 0，当前 %r" % k)
                md.SpringConstant = float(k)
                expected["SpringConstant"] = float(k)
                mark("spring_constant_n_per_m")
                extra["springConstantNPerM"] = _round(k, 6)
            free_keys = ("free_length_mm", "free_length", "free_length_m")
            if _arg_any(args, free_keys):
                free_raw, free_key = _field_number(args, free_keys, "free_length_mm（自由长度 mm）")
                free_mm = free_raw * 1000.0 if free_key == "free_length_m" else free_raw
                if free_mm < 0:
                    raise sw_com.SwError("BAD_REQUEST：free_length_mm 不能为负，当前 %r" % free_mm)
                md.FreeLength = float(free_mm / 1000.0)
                expected["FreeLength"] = float(free_mm / 1000.0)
                mark("free_length_mm")
                extra["freeLengthMm"] = _round(free_mm, 6)
            coil_keys = ("coil_diameter_mm", "coil_diameter", "coil_diameter_m")
            wire_keys = ("wire_diameter_mm", "wire_diameter", "wire_diameter_m")
            coil_given = _arg_any(args, coil_keys)
            wire_given = _arg_any(args, wire_keys)
            if coil_given or wire_given:
                before_coil_mm = float(before.get("CoilDiameter") or 0.0) * 1000.0
                before_wire_mm = float(before.get("WireDiameter") or 0.0) * 1000.0
                if coil_given:
                    coil_raw, coil_key = _field_number(args, coil_keys, "coil_diameter_mm（线圈直径 mm）")
                    coil_mm = coil_raw * 1000.0 if coil_key == "coil_diameter_m" else coil_raw
                    mark("coil_diameter_mm")
                else:
                    coil_mm = before_coil_mm
                if wire_given:
                    wire_raw, wire_key = _field_number(args, wire_keys, "wire_diameter_mm（钢丝直径 mm）")
                    wire_mm = wire_raw * 1000.0 if wire_key == "wire_diameter_m" else wire_raw
                    mark("wire_diameter_mm")
                else:
                    wire_mm = before_wire_mm
                if coil_mm <= 0 or wire_mm <= 0:
                    raise sw_com.SwError("BAD_REQUEST：coil_diameter_mm 与 wire_diameter_mm 必须大于 0")
                if wire_mm >= coil_mm:
                    raise sw_com.SwError(
                        "BAD_REQUEST：wire_diameter_mm(%r) 必须小于 coil_diameter_mm(%r)" % (wire_mm, coil_mm)
                    )
                md.CoilDiameter = float(coil_mm / 1000.0)
                md.WireDiameter = float(wire_mm / 1000.0)
                expected["CoilDiameter"] = float(coil_mm / 1000.0)
                expected["WireDiameter"] = float(wire_mm / 1000.0)
                extra["coilDiameterMm"] = _round(coil_mm, 6)
                extra["wireDiameterMm"] = _round(wire_mm, 6)
            coils_keys = ("number_of_coils", "coils", "number_of_coil")
            if _arg_any(args, coils_keys):
                coils_raw, _ = _field_number(args, coils_keys, "number_of_coils（线圈圈数）")
                coils_int = int(round(coils_raw))
                if coils_raw <= 0 or abs(coils_raw - coils_int) > 1e-6:
                    raise sw_com.SwError("BAD_REQUEST：number_of_coils 必须为正整数，当前 %r" % coils_raw)
                md.NumberOfCoils = int(coils_int)
                expected["NumberOfCoils"] = int(coils_int)
                mark("number_of_coils")
                extra["numberOfCoils"] = int(coils_int)
            if args.get("reverse") is not None:
                md.ReverseDirection = bool(args.get("reverse"))
                expected["ReverseDirection"] = bool(args.get("reverse"))
                mark("reverse")
                extra["reverse"] = bool(args.get("reverse"))
            damping_keys = ("damping_ns_per_m", "damping_constant", "damping_constant_ns_per_m", "spring_damping_ns_per_m")
            has_raw = args.get("has_damper", args.get("spring_has_damper"))
            damping_given = _arg_any(args, damping_keys)
            if has_raw is not None or damping_given:
                if has_raw is None:
                    has_damper = True
                else:
                    has_damper = bool(has_raw)
                if has_damper:
                    if damping_given:
                        damping, _ = _field_number(args, damping_keys, "damping_ns_per_m（弹簧内阻尼 N·s/m）")
                        if damping <= 0:
                            raise sw_com.SwError("BAD_REQUEST：damping_ns_per_m 必须大于 0，当前 %r" % damping)
                        md.DampingConstant = float(damping)
                        expected["DampingConstant"] = float(damping)
                        extra["dampingNsPerM"] = _round(damping, 9)
                        mark("damping")
                    else:
                        existing_damp = float(before.get("DampingConstant", -1.0))
                        if existing_damp <= 0:
                            raise sw_com.SwError("BAD_REQUEST：启用 has_damper 需要提供 damping_ns_per_m")
                        extra["dampingNsPerM"] = _round(existing_damp, 9)
                    md.HasDamper = True
                    expected["HasDamper"] = True
                    mark("has_damper")
                    extra["hasDamper"] = True
                else:
                    if damping_given:
                        raise sw_com.SwError("BAD_REQUEST：has_damper=false 时不能同时提供 damping_ns_per_m")
                    md.HasDamper = False
                    expected["HasDamper"] = False
                    mark("has_damper")
                    extra["hasDamper"] = False
        else:
            d_keys = ("damping_ns_per_m", "damping_constant", "damping_constant_ns_per_m", "damping")
            if _arg_any(args, d_keys):
                damping, _ = _field_number(args, d_keys, "damping_ns_per_m（阻尼系数 N·s/m）")
                if damping <= 0:
                    raise sw_com.SwError("BAD_REQUEST：damping_ns_per_m 必须大于 0，当前 %r" % damping)
                md.DampingConstant = float(damping)
                expected["DampingConstant"] = float(damping)
                mark("damping_ns_per_m")
                extra["dampingNsPerM"] = _round(damping, 9)
            e_keys = ("exponent", "damper_exponent", "force_exponent")
            if _arg_any(args, e_keys):
                exponent, _ = _field_number(args, e_keys, "exponent（阻尼力指数）")
                if exponent <= 0:
                    raise sw_com.SwError("BAD_REQUEST：exponent 必须大于 0，当前 %r" % exponent)
                exp_int = int(round(exponent))
                if abs(exponent - exp_int) > 1e-6:
                    raise sw_com.SwError(
                        "BAD_REQUEST：exponent（阻尼力指数）在 SW2025 只接受正整数（写入 1.5 回读为 2），当前 %r" % exponent
                    )
                md.ExponentOfDamperForceExpression = int(exp_int)
                expected["ExponentOfDamperForceExpression"] = float(exp_int)
                mark("exponent")
                extra["exponent"] = _round(exp_int, 9)

    elif kind == "contact":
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
        if comp_names:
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
            current_raw = _contact_components_names(md)
            if current_raw is None:
                raise sw_com.SwError("LOAD_UPDATE_FAILED：无法回读当前接触组件 ContactComponents")
            current_names = [str(n) for n in current_raw if n]
            requested_set = set(full_names)
            current_set = set(current_names)
            extra["components"] = full_names
            extra["contactComponentCount"] = len(full_names)
            if requested_set == current_set:
                # 组件集合未变：不做写入，避免并集语义把旧组件带回来。
                extra["contactComponentsAction"] = "unchanged"
            elif current_set.issubset(requested_set):
                # 仅新增组件时，ContactComponents 并集语义可正常生效。
                md.ContactComponents = sw_com.com_array(comps, "dispatch")
                expected["contactComponentCount"] = len(full_names)
                mark("components")
                extra["contactComponentsAction"] = "add"
            else:
                # 含移除/替换：SW2025 的 ContactComponents setter 只会并集，
                # 无法移除旧组件；标记为重建，后面删旧建新。
                contact_recreate = True
                desired_contact_components = comps
                desired_contact_names = full_names
                mark("components")
                extra["contactComponentsAction"] = "recreate"

        if args.get("friction_option") is not None or args.get("friction") is not None:
            friction_raw = args.get("friction_option", args.get("friction"))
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
            md.FrictionOption = int(friction_opt)
            expected["FrictionOption"] = int(friction_opt)
            mark("friction_option")
            extra["frictionOption"] = int(friction_opt)
            extra["frictionOptionName"] = {0: "off", 1: "full", 2: "dynamic"}[friction_opt]

        numeric_contact = (
            ("StaticFrictionCoefficient", ("static_friction", "static_friction_coefficient", "static_friction_coef"),
             "static_friction", 0.0, False),
            ("DynamicFrictionCoefficient", ("dynamic_friction", "dynamic_friction_coefficient", "dynamic_friction_coef"),
             "dynamic_friction", 0.0, False),
            ("StaticFrictionVelocity", ("static_friction_velocity", "static_velocity"),
             "static_friction_velocity", 0.0, False),
            ("DynamicFrictionVelocity", ("dynamic_friction_velocity", "dynamic_velocity"),
             "dynamic_friction_velocity", 0.0, False),
        )
        for api_name, keys, field, min_val, strict in numeric_contact:
            if _arg_any(args, keys):
                val, _ = _field_number(args, keys, field)
                if val < min_val or (strict and val <= min_val):
                    raise sw_com.SwError("BAD_REQUEST：%s 不能为负，当前 %r" % (field, val))
                setattr(md, api_name, float(val))
                expected[api_name] = float(val)
                mark(field)
                extra[field] = _round(val, 9)

        rest_keys = ("restitution", "restitution_coefficient")
        rest_given = _arg_any(args, rest_keys)
        use_raw = args.get("use_restitution", args.get("use_restitution_coefficient"))
        if rest_given and use_raw is not None and not bool(use_raw):
            raise sw_com.SwError("BAD_REQUEST：use_restitution=false 时不能同时提供 restitution")
        if rest_given:
            rest, _ = _field_number(args, rest_keys, "restitution（恢复系数）")
            if rest < 0 or rest > 1:
                raise sw_com.SwError("BAD_REQUEST：restitution 需在 0~1 之间，当前 %r" % rest)
            md.UseRestitutionCoefficient = True
            md.RestitutionCoefficient = float(rest)
            expected["UseRestitutionCoefficient"] = True
            expected["RestitutionCoefficient"] = float(rest)
            mark("restitution")
            extra["useRestitutionCoefficient"] = True
            extra["restitutionCoefficient"] = _round(rest, 9)
        elif use_raw is not None:
            md.UseRestitutionCoefficient = bool(use_raw)
            expected["UseRestitutionCoefficient"] = bool(use_raw)
            mark("use_restitution")
            extra["useRestitutionCoefficient"] = bool(use_raw)

        custom_specs = (
            ("Stiffness", ("stiffness", "contact_stiffness"), "stiffness", "positive_or_zero"),
            ("Penetration", ("penetration", "contact_penetration"), "penetration", "positive_or_zero"),
            ("MaxDamping", ("max_damping", "contact_max_damping"), "max_damping", "positive_or_zero"),
            ("Exponent", ("contact_exponent", "contact_exponent_force"), "contact_exponent", "positive"),
        )
        custom = {}
        for api_name, keys, field, rule in custom_specs:
            if _arg_any(args, keys):
                val, _ = _field_number(args, keys, field)
                if rule == "positive" and val <= 0:
                    raise sw_com.SwError("BAD_REQUEST：%s 必须大于 0，当前 %r" % (field, val))
                if rule == "positive_or_zero" and val < 0:
                    raise sw_com.SwError("BAD_REQUEST：%s 不能为负，当前 %r" % (field, val))
                custom[api_name] = float(val)
        specify_raw = args.get("specify_material")
        if custom and specify_raw is not None and bool(specify_raw):
            raise sw_com.SwError(
                "BAD_REQUEST：提供 stiffness/penetration/max_damping/contact_exponent 时需 specify_material=false（或省略以自动启用自定义接触参数）"
            )
        if specify_raw is not None:
            specify_material = bool(specify_raw)
            md.SpecifyMaterial = specify_material
            expected["SpecifyMaterial"] = specify_material
            mark("specify_material")
            extra["specifyMaterial"] = specify_material
        elif custom:
            specify_material = False
            md.SpecifyMaterial = False
            expected["SpecifyMaterial"] = False
            mark("specify_material")
            extra["specifyMaterial"] = False
        for api_name, val in custom.items():
            setattr(md, api_name, float(val))
            expected[api_name] = float(val)
            mark(api_name.lower())
        if custom:
            extra["customMaterial"] = {k: _round(v, 9) for k, v in custom.items()}

    new_name = args.get("new_name", args.get("rename_to"))
    new_name = str(new_name).strip() if new_name is not None and str(new_name).strip() else ""
    if new_name and new_name != old_name:
        if any(r["name"] == new_name for r in all_rows):
            raise sw_com.SwError("LOAD_NAME_EXISTS：算例已有同名特征 %s" % new_name)
        mark("name")
    need_modify = any(f != "name" for f in changed)
    if not need_modify and not (new_name and new_name != old_name):
        raise sw_com.SwError(
            "BAD_REQUEST：set_load 至少需要修改参数或 new_name 之一（可改字段随负载类型："
            "gravity=strength/gravity_axis/reverse；force/torque=force_n|torque_nm/component/load_face/direction_*/reverse；"
            "spring=spring_constant/free_length/coil_diameter/wire_diameter/number_of_coils/has_damper/damping/reverse/两端组件；"
            "damper=damping/exponent/两端组件；contact=components/friction_option/摩擦/恢复系数/材料参数）"
        )

    modify_result = None
    contact_recreate_info = None
    final_name = new_name if (new_name and new_name != old_name) else old_name
    if contact_recreate:
        snap = _contact_snapshot(md)
        feature, contact_recreate_info = _recreate_contact_load(
            doc, study, feature, old_name, final_name,
            desired_contact_components, desired_contact_names, snap,
        )
        time.sleep(0.05)
    else:
        if need_modify:
            try:
                modify_result = _m._invoke(feature, "ModifyDefinition", md, doc, sw_com.empty_dispatch())
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError("LOAD_UPDATE_FAILED：ModifyDefinition 失败（%s: %s）" % (type(exc).__name__, exc))
            if modify_result is False:
                raise sw_com.SwError("LOAD_UPDATE_FAILED：ModifyDefinition 返回 False")
            time.sleep(0.05)

        rename_error = None
        final_name = old_name
        if new_name and new_name != old_name:
            try:
                feature.Name = new_name
                time.sleep(0.05)
                got_name, _ = _raw_feature_name_type(feature)
                if got_name != new_name:
                    rename_error = "改名后回读为 %r" % got_name
                else:
                    final_name = new_name
            except Exception as exc:  # noqa: BLE001
                rename_error = "%s: %s" % (type(exc).__name__, exc)
            if rename_error:
                raise sw_com.SwError("LOAD_UPDATE_FAILED：负载改名失败（%s）" % rename_error)

    md2 = _m._invoke(feature, "GetDefinition")
    if md2 is None:
        raise sw_com.SwError("LOAD_UPDATE_FAILED：修改后 GetDefinition 返回空")
    after = _describe_definition(md2, kind)
    if expected:
        _validate_definition(kind, after, expected)
    if kind == "contact" and extra.get("components") and not contact_recreate:
        got_names = [str(n) for n in (after.get("contactComponents") or []) if n]
        want_names = [str(n) for n in (desired_contact_names or extra.get("components") or []) if n]
        if set(got_names) != set(want_names):
            raise sw_com.SwError(
                "LOAD_READBACK_MISMATCH：contact 组件集合期望 %r 实际 %r"
                % (want_names, got_names)
            )
    fresh_rows = _classify_rows(_raw_feature_rows(study))
    final_row = next((r for r in fresh_rows if r["name"] == final_name), None)
    if final_row is None:
        raise sw_com.SwError("LOAD_UPDATE_FAILED：修改后特征列表找不到 %s" % final_name)

    row = _m._summary(study)
    out = {
        "action": "set_load",
        "changed": bool(changed),
        "fieldsChanged": changed,
        "previousName": old_name,
        "loadName": final_name,
        "loadKind": kind,
        "loadTypeName": final_row.get("typeName") or type_name,
        "before": before,
        "after": after,
        "definitionReadbackAfterUpdate": after,
        "modifyDefinitionResult": modify_result,
        "recreated": bool(contact_recreate_info),
        "contactRecreate": contact_recreate_info,
        "timeReset": time_reset,
        "study": row,
        "availableStudies": names,
        "motionAddin": addin,
    }
    out.update(extra)
    return out


def _action_delete_load(doc, args):
    """删除已有运动负载：IFeature.Select2(True,0) + EditDelete，回读确认消失。"""
    _m = _om()
    mgr = _m._manager(doc)
    study, names = _m._pick_study(mgr, args)
    addin = _ensure_load_study(study, args)
    target, load_rows, all_rows = _pick_load_target(study, args, "delete_load")
    feature = target["obj"]
    name = target["name"]
    kind = target["kind"]
    type_name = target["typeName"]
    before_count = len(all_rows)
    before_counts = {k: sum(1 for r in load_rows if r.get("kind") == k) for k in LOAD_KINDS}
    try:
        _m._invoke(doc, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    selected = False
    sel_error = None
    try:
        selected = bool(_m._invoke(feature, "Select2", True, 0))
    except Exception as exc:  # noqa: BLE001
        sel_error = "%s: %s" % (type(exc).__name__, exc)
    if not selected:
        try:
            sel_count = _m._safe_int(_m._invoke(doc.SelectionManager, "GetSelectedObjectCount2", -1), 0)
            selected = sel_count > 0
        except Exception:  # noqa: BLE001
            pass
    if not selected:
        raise sw_com.SwError("LOAD_DELETE_FAILED：无法选中运动负载 %s（%s）" % (name, sel_error or "Select2 返回 False"))
    try:
        _m._invoke(doc, "EditDelete")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("LOAD_DELETE_FAILED：EditDelete 失败（%s: %s）" % (type(exc).__name__, exc))
    finally:
        try:
            _m._invoke(doc, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass
    time.sleep(0.08)
    after_rows = _classify_rows(_raw_feature_rows(study))
    still = next((r for r in after_rows if r["name"] == name and r["typeName"] == type_name), None)
    if still is not None:
        raise sw_com.SwError(
            "LOAD_DELETE_FAILED：EditDelete 后负载 %s 仍在（%d 个特征）" % (name, len(after_rows))
        )
    after_loads = [r for r in after_rows if r.get("kind") in LOAD_KINDS]
    after_counts = {k: sum(1 for r in after_loads if r.get("kind") == k) for k in LOAD_KINDS}
    row = _m._summary(study)
    return {
        "action": "delete_load",
        "deleted": True,
        "loadName": name,
        "loadKind": kind,
        "loadTypeName": type_name,
        "featureCountBefore": before_count,
        "featureCountAfter": len(after_rows),
        "loadCountsBefore": before_counts,
        "loadCountsAfter": after_counts,
        "remainingLoads": [{"name": r["name"], "kind": r.get("kind"), "typeName": r["typeName"]} for r in after_loads],
        "study": row,
        "availableStudies": names,
        "motionAddin": addin,
    }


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
