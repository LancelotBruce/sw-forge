# -*- coding: utf-8 -*-
"""
运动算例（Motion Study）：list / create / set_config / rotary_motor /
linear_motor / calculate / results / validate / play / stop / export_avi。

实机口径（SolidWorks 2024 SP0.1 / 2025 SP5.0）：
  - Motion Study 类型库 `swmotionstudy.tlb` 与主 SldWorks 库分开，先 EnsureModule。
  - `GetMotionStudyManager`、`CreateMotionStudy`、`Activate`、`Calculate`、`Play`、
    `Stop` 等零参成员在本机常表现为属性读取并带副作用；`SetDuration`、
    `CreateDefinition`、`CreateFeature`、`SetTime` 是方法。统一兼容处理。
  - `CreateDefinition(78)` 建旋转马达（AEMRotationalMotor），
    `CreateDefinition(77)` 建线性马达（AEMLinearMotor）；必须先把目标算例 Activate。
  - 本机 `SaveToAVI` 会快速返回 False（未产出文件），动作仍保留并如实回报；
    动画验证以 `play/stop` 与 `results` 的组件位姿采样为准。
  - 本机 `GetAngularVelocity` / `GetEulerAngles` 等结果向量读取全为 0，不能单独当
    运动证据；`validate` 可用 component + require_motion 采样 Transform2 自证转动/位移。
"""

import csv
import glob
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time

import sw_com
import paths
import sys
import motion_loads
from sw_forge_runtime import _target_doc, _need, _abs_path, log
import ops_assembly as _asm

motion_loads.bind_ops(sys.modules[__name__])

ASSEMBLY = 2
ROTARY_MOTOR = 78
LINEAR_MOTOR = 77
# swconst.swSimulationMotorDrive_e / swSimulationMotorMotion_e（SW2025 SP5.0 实读）
_DRIVE_TYPE_VALUES = {
    "displacement": 0,
    "velocity": 1,
    "acceleration": 2,
}
_DRIVE_TYPE_NAMES = {v: k for k, v in _DRIVE_TYPE_VALUES.items()}
# swconst.swSimulationMotorMotionType_e（SW2025 SP5.0 实读）
_MOTION_TYPE_NAMES = {
    0: "constant",
    1: "step",
    2: "harmonic",
    3: "function",
    4: "spline",
}
_MOTOR_MODE_ALIASES = {
    "constant": "constant",
    "constant_speed": "constant",
    "speed": "constant",
    "distance": "distance",
    "step": "distance",
    "oscillating": "oscillating",
    "oscillate": "oscillating",
    "oscillation": "oscillating",
    "harmonic": "oscillating",
    "interpolated": "interpolated",
    "interpolation": "interpolated",
    "profile": "interpolated",
    "spline": "interpolated",
    "data": "interpolated",
}
_INTERPOLATION_VALUES = {
    "cubic": 1,
    "akima": 2,
}
_INTERPOLATION_NAMES = {v: k for k, v in _INTERPOLATION_VALUES.items()}
# swconst.swAnimationPlayMode_e（由本机 swconst.tlb 实读）
PLAY_MODE_NORMAL = 1
PLAY_MODE_LOOP = 2
PLAY_MODE_RECIPROCATE = 3
_PLAY_MODE_NAMES = {
    PLAY_MODE_NORMAL: "normal",
    PLAY_MODE_LOOP: "loop",
    PLAY_MODE_RECIPROCATE: "reciprocate",
}
_PLAY_MODE_VALUES = {
    "normal": PLAY_MODE_NORMAL,
    "once": PLAY_MODE_NORMAL,
    "play_once": PLAY_MODE_NORMAL,
    "loop": PLAY_MODE_LOOP,
    "repeat": PLAY_MODE_LOOP,
    "reciprocate": PLAY_MODE_RECIPROCATE,
    "bounce": PLAY_MODE_RECIPROCATE,
    "pingpong": PLAY_MODE_RECIPROCATE,
    "ping_pong": PLAY_MODE_RECIPROCATE,
}

_TLB = {"loaded": False, "path": None, "error": None}
STUDY_TYPE_ANIMATION = 1
STUDY_TYPE_BASIC_MOTION = 2
STUDY_TYPE_MOTION_ANALYSIS = 4
_STUDY_TYPE_VALUES = {
    "animation": STUDY_TYPE_ANIMATION,
    "assembly": STUDY_TYPE_ANIMATION,
    "basic_motion": STUDY_TYPE_BASIC_MOTION,
    "basic": STUDY_TYPE_BASIC_MOTION,
    "physical_simulation": STUDY_TYPE_BASIC_MOTION,
    "motion_analysis": STUDY_TYPE_MOTION_ANALYSIS,
    "analysis": STUDY_TYPE_MOTION_ANALYSIS,
    "cosmos_motion": STUDY_TYPE_MOTION_ANALYSIS,
    "cosmos": STUDY_TYPE_MOTION_ANALYSIS,
}
_STUDY_TYPE_NAMES = {
    STUDY_TYPE_ANIMATION: "animation",
    STUDY_TYPE_BASIC_MOTION: "basic_motion",
    STUDY_TYPE_MOTION_ANALYSIS: "motion_analysis",
}
_MOTION_ADDIN = {"attempted": False, "path": None, "returnCode": None, "error": None}


def _ensure_motion_addin(sw=None, path_override=None):
    """Explicitly load SOLIDWORKS Motion (cmotionsw.dll) before StudyType=4.

    SW2025 SP5.0 实测：未加载插件时把 StudyType 设为 4/16 会被静默拒绝（保持 2 或 1）；
    显式 LoadAddIn 之后才能回读 StudyType=4，Motion Analysis 求解与 CreateDefinition 才可用。
    """
    if sw is None:
        sw = sw_com.connect()
    candidates = []
    if path_override:
        candidates.append(str(path_override))
    exe = getattr(sw_com, "SW_EXE", "") or ""
    if exe:
        candidates.append(os.path.join(os.path.dirname(exe), "cmotionsw.dll"))
    for directory in str(os.environ.get("SOLIDWORKS_TYPELIB_DIRS", "")).split(os.pathsep):
        if directory.strip():
            candidates.append(os.path.join(directory.strip(), "cmotionsw.dll"))
    candidates.extend([
        r"D:\solidworks2025\SOLIDWORKS\cmotionsw.dll",
        r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\cmotionsw.dll",
    ])
    errors = []
    seen = set()
    for path in candidates:
        try:
            norm = os.path.normcase(os.path.abspath(path))
        except Exception:  # noqa: BLE001
            continue
        if norm in seen or not os.path.isfile(path):
            continue
        seen.add(norm)
        try:
            rc = sw_com._value(sw, "LoadAddIn", path)
            _MOTION_ADDIN.update({
                "attempted": True, "path": path, "returnCode": rc, "error": None,
            })
            time.sleep(0.2)
            return dict(_MOTION_ADDIN)
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s" % (path, exc))
    _MOTION_ADDIN.update({
        "attempted": True, "path": None, "returnCode": None,
        "error": "; ".join(errors) or "未找到 cmotionsw.dll",
    })
    return dict(_MOTION_ADDIN)


def _resolve_study_type(args):
    """Resolve requested study type from args: analysis=true / study_type=..."""
    if args.get("analysis") is True or args.get("motion_analysis") is True:
        return STUDY_TYPE_MOTION_ANALYSIS
    if args.get("basic_motion") is True:
        return STUDY_TYPE_BASIC_MOTION
    raw = args.get("study_type", args.get("motion_study_type"))
    if raw is None:
        return None
    if isinstance(raw, bool):
        return STUDY_TYPE_MOTION_ANALYSIS if raw else None
    if isinstance(raw, (int, float)):
        value = int(raw)
        if value in (1, 2, 4, 16):
            return value
        raise sw_com.SwError(
            "BAD_REQUEST：study_type=%s 不支持（可用 1=animation / 2=basic_motion / 4=motion_analysis）" % raw
        )
    text = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if text in _STUDY_TYPE_VALUES:
        return _STUDY_TYPE_VALUES[text]
    if text in ("1", "2", "4", "16"):
        return int(text)
    raise sw_com.SwError(
        "BAD_REQUEST：study_type=%s 不支持（可用 animation / basic_motion / motion_analysis 或 1/2/4）" % raw
    )


def _set_study_type(study, target_type, sw=None, addin_path=None):
    """Set and verify a motion study's StudyType; loads cmotionsw.dll for type 4."""
    if target_type is None:
        return None
    if sw is None:
        sw = sw_com.connect()
    before = _safe_int(_invoke(study, "StudyType"), -1)
    addin = None
    if int(target_type) == STUDY_TYPE_MOTION_ANALYSIS:
        addin = _ensure_motion_addin(sw, path_override=addin_path)
    if before != int(target_type):
        try:
            study.StudyType = int(target_type)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "STUDY_TYPE_FAILED：写入 StudyType=%s 失败（%s: %s）" % (target_type, type(exc).__name__, exc)
            )
        time.sleep(0.05)
    after = _safe_int(_invoke(study, "StudyType"), -1)
    if after != int(target_type):
        raise sw_com.SwError(
            "STUDY_TYPE_FAILED：StudyType 请求 %s 回读仍为 %s%s"
            % (target_type, after, "（Motion 插件：%s）" % (addin or _MOTION_ADDIN))
        )
    info = {
        "requestedStudyType": int(target_type),
        "requestedStudyTypeName": _STUDY_TYPE_NAMES.get(int(target_type), str(target_type)),
        "studyTypeBefore": before,
        "studyTypeAfter": after,
    }
    if addin is not None:
        info["motionAddin"] = addin
    return info


def _ensure_motion_typelib():
    if _TLB["loaded"]:
        return _TLB["path"]
    candidates = []
    exe = getattr(sw_com, "SW_EXE", "") or ""
    if exe:
        candidates.append(os.path.join(os.path.dirname(exe), "swmotionstudy.tlb"))
    for directory in str(os.environ.get("SOLIDWORKS_TYPELIB_DIRS", "")).split(os.pathsep):
        if directory.strip():
            candidates.append(os.path.join(directory.strip(), "swmotionstudy.tlb"))
    candidates.extend([
        r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\swmotionstudy.tlb",
        r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS 2024\swmotionstudy.tlb",
    ])
    errors = []
    seen = set()
    for path in candidates:
        try:
            norm = os.path.normcase(os.path.abspath(path))
        except Exception:  # noqa: BLE001
            continue
        if norm in seen or not os.path.isfile(path):
            continue
        seen.add(norm)
        try:
            tlb = sw_com.com_load_typelib(path)
            guid, lcid, _syskind, major, minor, _flags = tlb.GetLibAttr()
            sw_com.com_ensure_typelib_module(guid, lcid, major, minor)
            _TLB.update(loaded=True, path=path, error=None)
            return path
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s" % (path, exc))
    _TLB["error"] = "; ".join(errors) or "未找到 swmotionstudy.tlb"
    return None


def _trigger(obj, name):
    """读取零参成员；若某版本暴露成方法，则调用一次。"""
    member = getattr(obj, name)
    if type(member).__name__ in ("method", "builtin_function_or_method"):
        return member()
    return member


def _invoke(obj, name, *args):
    """兼容属性和方法；带参数时只走方法。"""
    member = getattr(obj, name)
    if args:
        if callable(member):
            return member(*args)
        raise sw_com.SwError(
            "COM_ERROR：%s 的成员 %s 不是方法，不能传参" % (type(obj).__name__, name)
        )
    if type(member).__name__ in ("method", "builtin_function_or_method"):
        try:
            return member()
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            if ("-2147352573" in message or "找不到成员" in message
                    or "Member not found" in message):
                return member
            raise
    return member


def _safe_float(value, default=0.0):
    try:
        return float(value)
    except Exception:  # noqa: BLE001
        return default


def _safe_int(value, default=0):
    try:
        return int(value or 0)
    except Exception:  # noqa: BLE001
        return default


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _round_list(value, nd=4):
    return [round(float(v), nd) for v in value]


def _manager(doc):
    ext = doc.Extension
    if ext is None:
        raise sw_com.SwError("NO_EXTENSION：文档没有 Extension，无法访问 Motion Study")
    mgr = _trigger(ext, "GetMotionStudyManager")
    if mgr is None:
        raise sw_com.SwError("MOTION_UNAVAILABLE：取不到 MotionStudyManager（需要装配体且 SW Motion 可用）")
    return mgr


def _study_names(mgr):
    raw = _invoke(mgr, "GetMotionStudyNames")
    return [str(x) for x in _as_list(raw) if x is not None]


def _study_by_name(mgr, name):
    study = _invoke(mgr, "GetMotionStudy", str(name))
    if study is None:
        raise sw_com.SwError("STUDY_NOT_FOUND：算例 %s 取不到对象" % name)
    return study


def _pick_study(mgr, args):
    names = _study_names(mgr)
    wanted = args.get("study") or args.get("study_name")
    if wanted:
        wanted = str(wanted)
        if wanted not in names:
            raise sw_com.SwError(
                "STUDY_NOT_FOUND：找不到算例 %s（当前算例：%s）"
                % (wanted, ", ".join(names) or "无")
            )
        return _study_by_name(mgr, wanted), names
    if not names:
        raise sw_com.SwError("NO_MOTION_STUDY：装配体还没有 Motion Study，先用 motion action=create")
    for nm in names:
        try:
            st = _study_by_name(mgr, nm)
            if bool(_invoke(st, "IsActive")):
                return st, names
        except Exception:  # noqa: BLE001
            continue
    if len(names) == 1:
        return _study_by_name(mgr, names[0]), names
    raise sw_com.SwError(
        "STUDY_REQUIRED：有多个算例，请用 study=... 指定（当前算例：%s）" % ", ".join(names)
    )


def _activate(study):
    try:
        if bool(_invoke(study, "IsActive")):
            return False
    except Exception:  # noqa: BLE001
        pass
    _trigger(study, "Activate")
    time.sleep(0.02)
    try:
        if not bool(_invoke(study, "IsActive")):
            _trigger(study, "Activate")
            time.sleep(0.02)
        if not bool(_invoke(study, "IsActive")):
            raise sw_com.SwError("ACTIVATE_FAILED：Motion Study 激活后 IsActive 仍为 False")
    except sw_com.SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("ACTIVATE_FAILED：%s" % exc)
    return True


def _stop(study):
    try:
        if bool(_invoke(study, "IsPlaying")):
            _trigger(study, "Stop")
            time.sleep(0.03)
    except Exception as exc:  # noqa: BLE001
        log("motion stop 失败：%s" % exc)
    try:
        return bool(_invoke(study, "IsPlaying"))
    except Exception:  # noqa: BLE001
        return False


def _reset_to_start(study):
    """停止播放并把算例时间拨回 t=0；返回复位前后读数，失败不抛。"""
    before = 0.0
    try:
        before = _safe_float(_invoke(study, "GetTime"), 0.0)
    except Exception:  # noqa: BLE001
        pass
    _stop(study)
    try:
        _invoke(study, "SetTime", 0.0)
        time.sleep(0.05)
        after = _safe_float(_invoke(study, "GetTime"), 0.0)
        info = {
            "changed": abs(before) > 1e-6,
            "timeBefore": round(before, 4),
            "timeAfter": round(after, 4),
            "atStart": abs(after) <= 1e-6,
        }
        if not info["atStart"]:
            info["error"] = "SetTime(0) 后 GetTime=%.4f" % after
        return info
    except Exception as exc:  # noqa: BLE001
        log("motion SetTime(0) 复位失败：%s" % exc)
        return {"changed": abs(before) > 1e-6, "timeBefore": round(before, 4),
                "timeAfter": None, "atStart": False, "error": str(exc)}


def reset_active_motion_to_start(doc):
    """给 save 等调用做保存前兜底：有活动/唯一运动算例时复位到 t=0。

    无 Motion Study、非装配体或读取失败返回 None；不改动文档几何。
    """
    try:
        mgr = _manager(doc)
        names = _study_names(mgr)
    except Exception:  # noqa: BLE001
        return None
    if not names:
        return None
    study = None
    for nm in names:
        try:
            st = _study_by_name(mgr, nm)
            if bool(_invoke(st, "IsActive")):
                study = st
                break
        except Exception:  # noqa: BLE001
            continue
    if study is None and len(names) == 1:
        try:
            study = _study_by_name(mgr, names[0])
        except Exception:  # noqa: BLE001
            return None
    if study is None:
        return None
    try:
        _activate(study)
    except Exception as exc:  # noqa: BLE001
        log("motion 保存前激活算例失败：%s" % exc)
    info = _reset_to_start(study)
    try:
        info["study"] = str(_invoke(study, "Name") or "")
    except Exception:  # noqa: BLE001
        info["study"] = ""
    return info


def _results_for(study):
    study_type = _safe_int(_invoke(study, "StudyType"), 0)
    try:
        res = _invoke(study, "GetResults", study_type)
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)
    return res, None


def _features(study):
    try:
        raw = _invoke(study, "GetMotionFeatures")
    except Exception as exc:  # noqa: BLE001
        return [], "%s: %s" % (type(exc).__name__, exc)
    rows = []
    for feature in _as_list(raw):
        if feature is None:
            continue
        item = {"name": "", "typeId": 0, "typeName": ""}
        try:
            item["name"] = str(_invoke(feature, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        type_name = ""
        for getter in ("GetTypeName2", "GetTypeName"):
            try:
                value = _invoke(feature, getter)
                if value:
                    type_name = str(value)
                    break
            except Exception:  # noqa: BLE001
                continue
        item["typeName"] = type_name
        try:
            item["typeId"] = _safe_int(_invoke(feature, "GetType"), 0)
        except Exception:  # noqa: BLE001
            pass
        rows.append(item)
    return rows, None


def _count_motors(features):
    return sum(1 for item in features if "motor" in str(item.get("typeName") or "").lower())


def _frame_rate(study):
    try:
        props = _invoke(study, "GetProperties", _safe_int(_invoke(study, "StudyType"), 1))
        if props is None:
            return None
        return _safe_float(_invoke(props, "GetFrameRate"), 0.0)
    except Exception:  # noqa: BLE001
        return None


def _summary(study):
    name = str(_invoke(study, "Name") or "")
    study_type = _safe_int(_invoke(study, "StudyType"), 0)
    duration = _safe_float(_invoke(study, "GetDuration"), 0.0)
    active = bool(_invoke(study, "IsActive"))
    playing = bool(_invoke(study, "IsPlaying"))
    current_time = _safe_float(_invoke(study, "GetTime"), 0.0)
    feat_count = _safe_int(_invoke(study, "GetMotionFeaturesCount"), 0)
    features, feat_err = _features(study)
    motor_feature_count = _count_motors(features)
    load_info = motion_loads.classify_features(features)
    try:
        reported_motors = _safe_int(_invoke(study, "GetNumOfExternalMotors"), 0)
    except Exception:  # noqa: BLE001
        reported_motors = 0
    try:
        external_forces = _safe_int(_invoke(study, "GetNumOfExternalForces"), 0)
    except Exception:  # noqa: BLE001
        external_forces = 0
    res, res_err = _results_for(study)
    play_mode = _safe_int(_invoke(study, "PlayMode"), 0) or None
    row = {
        "name": name,
        "studyType": study_type,
        "durationSeconds": round(duration, 4),
        "active": active,
        "playing": playing,
        "time": round(current_time, 4),
        "frameRate": _frame_rate(study),
        "playMode": play_mode,
        "playModeName": _PLAY_MODE_NAMES.get(play_mode),
        "featureCount": feat_count,
        "motorFeatureCount": motor_feature_count,
        "reportedMotorCount": reported_motors,
        "motorCount": max(reported_motors, motor_feature_count),
        "externalForceCount": external_forces,
        "loadFeatureCount": load_info["loadFeatureCount"],
        "loadCounts": load_info["counts"],
        "motionFeatures": features,
        "resultsAvailable": res is not None,
    }
    if feat_err:
        row["motionFeaturesError"] = feat_err
    if res is not None:
        try:
            row["resultsOutOfDate"] = bool(_invoke(res, "IsOutOfDate"))
        except Exception as exc:  # noqa: BLE001
            row["resultsOutOfDate"] = None
            row["resultsOutOfDateError"] = "%s: %s" % (type(exc).__name__, exc)
    if res_err:
        row["resultsError"] = res_err
    return row


def _component_face_count(comp):
    try:
        return len(_asm._component_faces(comp))
    except Exception:  # noqa: BLE001
        return None


def _face_brief(geo):
    out = {}
    for key in ("kind", "radiusMm", "pointMm", "axis", "normal"):
        value = (geo or {}).get(key)
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            out[key] = _round_list(value, 4)
        elif isinstance(value, (int, float)):
            out[key] = round(float(value), 4)
        else:
            out[key] = value
    return out


def _face_from_args(comp, face_spec=None, radius_mm=None, default_kind="cylinder", label="面"):
    spec = dict(face_spec) if isinstance(face_spec, dict) else {}
    if radius_mm is not None and "radiusMm" not in spec and "radius_mm" not in spec:
        spec["radiusMm"] = radius_mm
    if default_kind and not spec.get("kind"):
        spec["kind"] = default_kind
    rad = spec.get("radiusMm", spec.get("radius_mm"))
    if isinstance(rad, (list, tuple)):
        if len(rad) != 2:
            raise sw_com.SwError("BAD_REQUEST：%s 半径范围需为 [min, max] mm" % label)
        lo, hi = float(rad[0]), float(rad[1])
        filtered = dict(spec)
        filtered.pop("radiusMm", None)
        filtered.pop("radius_mm", None)
        rows = []
        for face in _asm._component_faces(comp):
            geo = _asm._face_geometry(face)
            if filtered.get("kind") and geo.get("kind") != filtered.get("kind"):
                continue
            radius = _safe_float(geo.get("radiusMm"), -1.0)
            if radius < lo - 0.05 or radius > hi + 0.05:
                continue
            rows.append((face, geo))
        if not rows:
            raise sw_com.SwError(
                "FACE_NOT_FOUND：组件 %s 没有半径在 [%g, %g] mm 的%s"
                % (_asm._comp_name(comp), lo, hi, label)
            )
        pick = str(filtered.get("pick") or "max_radius").lower()
        if pick == "min_radius":
            return min(rows, key=lambda t: _safe_float(t[1].get("radiusMm"), 0.0))
        return max(rows, key=lambda t: _safe_float(t[1].get("radiusMm"), 0.0))
    try:
        return _asm._match_faces(comp, spec)
    except sw_com.SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("FACE_NOT_FOUND：组件 %s 的%s匹配失败（%s）" % (_asm._comp_name(comp), label, exc))


def _corresponding(comp, face, label):
    try:
        obj = comp.GetCorresponding(face)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("CORRESPONDING_FAILED：%s 映射装配体上下文失败（%s）" % (label, exc))
    if obj is None:
        raise sw_com.SwError("CORRESPONDING_FAILED：%s 的 GetCorresponding 返回空" % label)
    return obj


def _resolve_component(doc, wanted, role="component"):
    comps = _asm._components(doc, top_only=True)
    wanted = str(wanted or "").strip()
    if not wanted:
        raise sw_com.SwError("BAD_REQUEST：%s 不能为空" % role)
    names = [_asm._comp_name(c) for c in comps]
    for comp, name in zip(comps, names):
        if name == wanted:
            return comp, name
    hits = [c for c in comps if _asm._comp_name(c).split("-", 1)[0] == wanted]
    if len(hits) == 1:
        return hits[0], _asm._comp_name(hits[0])
    hits = [c for c in comps if wanted in _asm._comp_name(c)]
    if len(hits) == 1:
        return hits[0], _asm._comp_name(hits[0])
    if len(hits) > 1:
        raise sw_com.SwError(
            "COMPONENT_AMBIGUOUS：%s=%s 匹配到多个组件（%s），请写全名"
            % (role, wanted, ", ".join(_asm._comp_name(c) for c in hits))
        )
    raise sw_com.SwError(
        "COMPONENT_NOT_FOUND：找不到组件 %s=%s（可用：%s）"
        % (role, wanted, ", ".join(names) or "无")
    )


def _set_load_references(md, refs):
    # 本机 SW2025 SP5.0 实测：LoadReferences 只接受 VT_ARRAY|VT_DISPATCH 的
    # VARIANT；tuple/list 赋值不报错但读回是 None（马达没有承载对象，算例
    # 会“计算成功”却全程不动）。必须写后回读，不能用“setter 没抛异常”当成功。
    variants = [
        ("variant_dispatch", sw_com.com_array(refs, "dispatch")),
        ("variant_variant", sw_com.com_array(refs, "variant")),
        ("tuple", tuple(refs)),
        ("list", list(refs)),
        ("single", refs[0] if len(refs) == 1 else None),
    ]
    errors = []
    for label, value in variants:
        if label == "single" and value is None:
            continue
        try:
            md.LoadReferences = value
        except Exception as exc:  # noqa: BLE001
            errors.append("%s set: %s" % (label, exc))
            continue
        try:
            got = _invoke(md, "LoadReferences")
        except Exception as exc:  # noqa: BLE001
            errors.append("%s read: %s" % (label, exc))
            continue
        if got is None:
            errors.append("%s readback=None" % label)
            continue
        if isinstance(got, (tuple, list)) and not got:
            errors.append("%s readback=empty" % label)
            continue
        return label
    raise sw_com.SwError("MOTOR_LOADREF_FAILED：设置 LoadReferences 失败（%s）" % "; ".join(errors))


def _profile_units(raw, default, angular=False):
    text = str(raw if raw is not None else default).strip().lower()
    if angular:
        if text in ("deg", "degree", "degrees", "°"):
            return "deg"
        if text in ("rad", "radian", "radians"):
            return "rad"
        raise sw_com.SwError("BAD_REQUEST：旋转 profile 单位=%s 不支持（可用 deg / rad）" % raw)
    if text in ("mm", "millimeter", "millimeters"):
        return "mm"
    if text in ("m", "meter", "meters"):
        return "m"
    raise sw_com.SwError("BAD_REQUEST：profile 单位=%s 不支持（可用 m / mm）" % raw)


def _profile_drive_type(raw):
    if isinstance(raw, (int, float)):
        value = int(raw)
        if value in _DRIVE_TYPE_NAMES:
            return value
    text = str(raw if raw is not None else "displacement").strip().lower()
    if text in ("disp", "position", "距离", "位移"):
        text = "displacement"
    if text in _DRIVE_TYPE_VALUES:
        return _DRIVE_TYPE_VALUES[text]
    raise sw_com.SwError(
        "BAD_REQUEST：drive_type=%s 不支持（可用 displacement/velocity/acceleration，或 0/1/2）" % raw
    )


def _profile_interpolation(raw):
    if isinstance(raw, (int, float)):
        value = int(raw)
        if value in _INTERPOLATION_NAMES:
            return value
    text = str(raw if raw is not None else "akima").strip().lower()
    if text in ("akim",):
        text = "akima"
    if text in _INTERPOLATION_VALUES:
        return _INTERPOLATION_VALUES[text]
    raise sw_com.SwError(
        "BAD_REQUEST：interpolation=%s 不支持（可用 cubic/akima，或 1/2）" % raw
    )


def _parse_profile_points(raw, units, angular=False):
    kind_text = "角度" if angular else "位移"
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)):
        raise sw_com.SwError(
            "BAD_REQUEST：profile_points 需要二维数组 [[时间s, %s], ...] 或对象数组" % kind_text
        )
    if angular:
        scale = math.pi / 180.0 if units == "deg" else 1.0
        value_keys = (
            "value", "angle", "angleDeg", "angleRad", "degrees", "radians",
            "angle_deg", "angle_rad",
        )
    else:
        scale = 0.001 if units == "mm" else 1.0
        value_keys = (
            "value", "valueMm", "displacement", "displacementMm",
            "position", "positionMm",
        )
    points = []
    previous = None
    for index, item in enumerate(raw):
        if isinstance(item, dict):
            t = item.get("time", item.get("t", item.get("timeSeconds", item.get("time_s"))))
            v = None
            for key in value_keys:
                if key in item:
                    v = item.get(key)
                    break
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            t, v = item[0], item[1]
        else:
            raise sw_com.SwError(
                "BAD_REQUEST：profile_points[%d] 需要 [时间s, %s] 或 {time,value}" % (index, kind_text)
            )
        if t is None or v is None:
            raise sw_com.SwError("BAD_REQUEST：profile_points[%d] 缺少 time 或 value" % index)
        t_val = _safe_float(t, float("nan"))
        v_val = _safe_float(v, float("nan"))
        if not math.isfinite(t_val) or not math.isfinite(v_val):
            raise sw_com.SwError("BAD_REQUEST：profile_points[%d] 不是有限数值" % index)
        if t_val < 0:
            raise sw_com.SwError("BAD_REQUEST：profile_points[%d] 时间不能为负：%s" % (index, t_val))
        if previous is not None and t_val <= previous:
            raise sw_com.SwError(
                "BAD_REQUEST：profile_points 时间必须严格递增（第 %d 项 %s <= 前一项 %s）"
                % (index, t_val, previous)
            )
        previous = t_val
        points.append((t_val, v_val * scale))
    if len(points) < 2:
        raise sw_com.SwError("BAD_REQUEST：profile 至少需要 2 个数据点，当前 %d" % len(points))
    return points


def _read_profile_csv(path):
    if not os.path.isfile(path):
        raise sw_com.SwError("BAD_REQUEST：profile_csv 不存在：%s" % path)
    points = []
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            for line_no, row in enumerate(csv.reader(handle), 1):
                if not row or not row[0].strip() or row[0].strip().startswith("#"):
                    continue
                try:
                    t_val = float(row[0].strip())
                    v_val = float(row[1].strip())
                except (IndexError, ValueError):
                    if not points and line_no <= 2:
                        continue  # 容忍首行表头
                    raise sw_com.SwError(
                        "BAD_REQUEST：profile_csv 第 %d 行不是两列数值（时间s,位移）" % line_no
                    )
                points.append((t_val, v_val))
    except sw_com.SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：读取 profile_csv 失败（%s）" % exc)
    if len(points) < 2:
        raise sw_com.SwError("BAD_REQUEST：profile_csv 至少需要 2 个数据点，当前 %d" % len(points))
    previous = None
    for index, (t_val, _v_val) in enumerate(points):
        if not math.isfinite(t_val) or not math.isfinite(_v_val) or t_val < 0:
            raise sw_com.SwError("BAD_REQUEST：profile_csv 第 %d 个数据点非法" % (index + 1))
        if previous is not None and t_val <= previous:
            raise sw_com.SwError(
                "BAD_REQUEST：profile_csv 时间必须严格递增（第 %d 点 %s <= 前一点 %s）"
                % (index + 1, t_val, previous)
            )
        previous = t_val
    return points


def _write_profile_csv(points_m):
    root = os.environ.get("SW_FORGE_WORK") or tempfile.gettempdir()
    out_dir = os.path.join(root, "tmp")
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception:  # noqa: BLE001
        out_dir = tempfile.gettempdir()
    fd, path = tempfile.mkstemp(prefix="motion_profile_", suffix=".csv", dir=out_dir)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        for t_val, v_val in points_m:
            writer.writerow(["%.9g" % t_val, "%.12g" % v_val])
    return path


def _normalize_motor_profile(args, angular=False):
    quantity = "angular" if angular else "linear"
    csv_arg = (
        args.get("profile_csv")
        or args.get("spline_csv")
        or args.get("profile_path")
        or args.get("motion_profile_csv")
    )
    points_raw = args.get("profile_points")
    if points_raw is None:
        points_raw = args.get("profile")
    if points_raw is None:
        points_raw = args.get("spline_points")
    if csv_arg and points_raw is not None:
        raise sw_com.SwError("BAD_REQUEST：profile_csv 与 profile_points 只能二选一")
    if not csv_arg and points_raw is None:
        return None
    if angular:
        canonical_unit = "rad"
        csv_default = "rad"
        points_default = "deg"
    else:
        canonical_unit = "m"
        csv_default = "m"
        points_default = "mm"

    def convert_points(points_in, units_in):
        if units_in == canonical_unit:
            return list(points_in)
        if angular:
            factor = math.pi / 180.0 if units_in == "deg" else 1.0
        else:
            factor = 0.001 if units_in == "mm" else 1.0
        return [(t, v * factor) for t, v in points_in]

    if csv_arg:
        source_path = str(_abs_path(str(csv_arg)))
        points_raw_units = _read_profile_csv(source_path)
        units = _profile_units(
            args.get("profile_csv_units", args.get("profile_units")),
            csv_default,
            angular=angular,
        )
        points_base = convert_points(points_raw_units, units)
        # 始终落一份纯数值、规范单位的 CSV 给 SW：源文件可能带表头/注释/非规范单位，
        # LoadSplineData 只认两列数值，直接喂源文件在带表头时会解析失败。
        csv_path = _write_profile_csv(points_base)
        generated = True
        units_out = units
        source = "csv"
    else:
        units = _profile_units(args.get("profile_units"), points_default, angular=angular)
        points_base = _parse_profile_points(points_raw, units, angular=angular)
        csv_path = _write_profile_csv(points_base)
        generated = True
        units_out = units
        source = "points"
    drive_type = _profile_drive_type(args.get("drive_type", "displacement"))
    interpolation = _profile_interpolation(args.get("interpolation", "akima"))
    endpoints = [
        [round(points_base[0][0], 6), round(points_base[0][1], 10)],
        [round(points_base[-1][0], 6), round(points_base[-1][1], 10)],
    ]
    out = {
        "quantity": quantity,
        "csvPath": csv_path,
        "source": source,
        "units": units_out,
        "generated": generated,
        "points": points_base,
        "pointCount": len(points_base),
        "timeRangeSeconds": [round(points_base[0][0], 6), round(points_base[-1][0], 6)],
        "endpoints": endpoints,
        "driveType": drive_type,
        "driveTypeName": _DRIVE_TYPE_NAMES[drive_type],
        "interpolation": _INTERPOLATION_NAMES[interpolation],
        "interpolationType": interpolation,
    }
    if angular:
        out["endpointsRad"] = endpoints
        out["endpointsDeg"] = [
            [round(points_base[0][0], 6), round(math.degrees(points_base[0][1]), 6)],
            [round(points_base[-1][0], 6), round(math.degrees(points_base[-1][1]), 6)],
        ]
    else:
        out["pointsM"] = points_base
        out["endpointsM"] = endpoints
    return out


def _first_arg_value(args, keys):
    for key in keys:
        value = args.get(key)
        if value is not None:
            return value, key
    return None, None


def _normalize_motor_drive(args, angular, study, profile):
    """解析马达驱动模式：constant / distance / oscillating / interpolated。

    实机（SW2025 SP5.0）口径：
      - DistanceMotor(displacement, start, duration) 的位移按原生单位 rad/m 生效
        （官方帮助标为 degrees，但旋转实测传 90 会转 90 rad；线性传 0.05 走 50 mm）。
      - OscillatingMotor(displacement, frequency) 同样按 rad/m 生效；频率 Hz；
        波形从 0 升到位移峰值再回 0（周期 1/f），不是 ± 对称正弦。
      - ISimulationMotorFeatureData 没有相位属性，OscillatingMotor 也没有 phase 入参；
        非零 phase_shift_deg 只能明确拒绝，避免静默忽略。
    """
    raw_mode, _mode_key = _first_arg_value(args, ("motion_mode", "mode", "motor_mode"))
    if raw_mode is None:
        mode = "interpolated" if profile is not None else "constant"
    else:
        text = str(raw_mode).strip().lower().replace("-", "_").replace(" ", "_")
        if text not in _MOTOR_MODE_ALIASES:
            raise sw_com.SwError(
                "BAD_REQUEST：motion_mode=%s 不支持（可用 constant / distance / oscillating / interpolated）"
                % raw_mode
            )
        mode = _MOTOR_MODE_ALIASES[text]
    if profile is not None and mode != "interpolated":
        raise sw_com.SwError(
            "BAD_REQUEST：motion_mode=%s 与 profile_csv/profile_points 冲突；插值驱动请用 motion_mode=interpolated 或不传"
            % mode
        )
    if mode == "interpolated" and profile is None:
        raise sw_com.SwError(
            "BAD_REQUEST：motion_mode=interpolated 需要 profile_csv 或 profile_points"
        )
    if mode in ("constant", "interpolated"):
        return {"mode": mode}

    # 位移输入：旋转默认 deg，线性默认 mm；显式 *_rad / *_m 时直接按原生单位。
    if angular:
        raw_disp_rad, _ = _first_arg_value(args, ("displacement_rad",))
        if raw_disp_rad is not None:
            native_disp = _safe_float(raw_disp_rad, float("nan"))
            disp_rad = native_disp
            disp_deg = math.degrees(disp_rad) if math.isfinite(disp_rad) else float("nan")
            disp_unit = "rad"
            input_source = "displacement_rad"
        else:
            raw_disp, input_source = _first_arg_value(
                args, ("displacement_deg", "angle_deg", "distance_deg", "displacement", "distance")
            )
            if raw_disp is None:
                raise sw_com.SwError(
                    "BAD_REQUEST：旋转 %s 马达需要 displacement_deg（或 displacement，单位 deg）" % mode
                )
            disp_deg = _safe_float(raw_disp, float("nan"))
            disp_rad = math.radians(disp_deg) if math.isfinite(disp_deg) else float("nan")
            native_disp = disp_rad
            disp_unit = "rad"
        if not math.isfinite(native_disp) or abs(native_disp) < 1e-12:
            bad_value = raw_disp_rad if raw_disp_rad is not None else raw_disp
            raise sw_com.SwError("BAD_REQUEST：旋转马达位移必须是有限非零值，当前 %r" % bad_value)
        result_fields = {
            "displacementDeg": round(disp_deg, 6),
            "displacementRad": round(disp_rad, 9),
            "nativeDisplacement": round(native_disp, 9),
            "nativeDisplacementUnit": "rad",
            "displacementInputSource": input_source,
        }
    else:
        raw_disp_m, _ = _first_arg_value(args, ("displacement_m",))
        if raw_disp_m is not None:
            native_disp = _safe_float(raw_disp_m, float("nan"))
            disp_m = native_disp
            disp_mm = disp_m * 1000.0 if math.isfinite(disp_m) else float("nan")
            input_source = "displacement_m"
        else:
            raw_disp, input_source = _first_arg_value(
                args, ("displacement_mm", "distance_mm", "displacement", "distance")
            )
            if raw_disp is None:
                raise sw_com.SwError(
                    "BAD_REQUEST：线性 %s 马达需要 displacement_mm（或 displacement，单位 mm）" % mode
                )
            disp_mm = _safe_float(raw_disp, float("nan"))
            disp_m = disp_mm / 1000.0 if math.isfinite(disp_mm) else float("nan")
            native_disp = disp_m
        disp_unit = "m"
        if not math.isfinite(native_disp) or abs(native_disp) < 1e-12:
            raise sw_com.SwError(
                "BAD_REQUEST：线性马达位移必须是有限非零值，当前 %r" % (raw_disp_m if raw_disp_m is not None else raw_disp)
            )
        result_fields = {
            "displacementMm": round(disp_mm, 6),
            "displacementM": round(disp_m, 9),
            "nativeDisplacement": round(native_disp, 9),
            "nativeDisplacementUnit": "m",
            "displacementInputSource": input_source,
        }

    if mode == "distance":
        start_raw, _ = _first_arg_value(
            args, ("start_time", "start_time_seconds", "start_s", "start")
        )
        start_time = 0.0 if start_raw is None else _safe_float(start_raw, float("nan"))
        if not math.isfinite(start_time) or start_time < 0:
            raise sw_com.SwError("BAD_REQUEST：distance 马达 start_time 必须 >= 0 秒，当前 %r" % start_raw)
        dur_raw, _ = _first_arg_value(
            args, ("move_duration", "move_duration_seconds", "motor_duration",
                   "duration_time", "run_duration", "duration_seconds", "duration")
        )
        if dur_raw is None:
            try:
                study_duration = _safe_float(_invoke(study, "GetDuration"), 0.0)
            except Exception:  # noqa: BLE001
                study_duration = 0.0
            dur_raw = study_duration - start_time
        duration = _safe_float(dur_raw, float("nan"))
        if not math.isfinite(duration) or duration <= 0:
            raise sw_com.SwError(
                "BAD_REQUEST：distance 马达需要正的 move_duration（秒；也可用 duration），"
                "当前 %r，且算例时长减 start_time=%s" % (dur_raw, start_time)
            )
        result_fields.update({
            "startTimeSeconds": round(start_time, 6),
            "durationSeconds": round(duration, 6),
            "nativeMethod": "DistanceMotor",
        })
        return {
            "mode": "distance",
            "apiDisplacement": native_disp,
            "apiDisplacementUnit": disp_unit,
            "startTime": start_time,
            "duration": duration,
            "resultFields": result_fields,
        }

    # oscillating
    freq_raw, _ = _first_arg_value(args, ("frequency_hz", "frequency", "freq"))
    frequency = 1.0 if freq_raw is None else _safe_float(freq_raw, float("nan"))
    if not math.isfinite(frequency) or frequency <= 0:
        raise sw_com.SwError("BAD_REQUEST：oscillating 马达 frequency_hz 必须 > 0 Hz，当前 %r" % freq_raw)
    phase_raw, _ = _first_arg_value(args, ("phase_shift_deg", "phase_shift", "phase"))
    phase_value = None
    if phase_raw is not None:
        phase_value = _safe_float(phase_raw, float("nan"))
        if not math.isfinite(phase_value):
            raise sw_com.SwError("BAD_REQUEST：phase_shift_deg 必须是有限数值，当前 %r" % phase_raw)
        if abs(phase_value) > 1e-9:
            raise sw_com.SwError(
                "UNSUPPORTED_OPTION：SW2025 ISimulationMotorFeatureData.OscillatingMotor(displacement, frequency) "
                "只接受位移与频率，接口没有相位属性/入参；phase_shift_deg=%s 不能写入，"
                "如需错相请等后续 Expression/插值曲线模式" % phase_raw
            )
    result_fields.update({
        "frequencyHz": round(frequency, 6),
        "phaseShiftDeg": 0.0 if phase_value is not None else None,
        "nativePhaseShiftSupported": False,
        "oscillationWaveform": "0_to_displacement_to_0",
        "nativeMethod": "OscillatingMotor",
    })
    if phase_value is not None:
        result_fields["phaseShiftNote"] = (
            "SW2025 原生振荡马达无相位 API，仅接受 0°；非零相位请改用 profile 插值曲线"
        )
    return {
        "mode": "oscillating",
        "apiDisplacement": native_disp,
        "apiDisplacementUnit": disp_unit,
        "frequency": frequency,
        "resultFields": result_fields,
    }


def _probe_interpolated_motor(md, profile):
    points = profile.get("points") or profile.get("pointsM") or []
    angular = profile.get("quantity") == "angular"
    sample_idx = sorted(set([0, len(points) // 2, len(points) - 1]))
    samples = []
    for idx in sample_idx:
        t_val, expected = points[idx]
        raw = _invoke(md, "GetInterpolatedValue", float(t_val))
        got = _safe_float(raw, float("nan"))
        if not math.isfinite(got):
            raise sw_com.SwError(
                "SPLINE_VERIFY_FAILED：GetInterpolatedValue(%s) 无有效读数（%r）" % (t_val, raw)
            )
        tolerance = max(1e-6 if angular else 1e-5, abs(expected) * 0.02)
        if abs(got - expected) > tolerance:
            raise sw_com.SwError(
                "SPLINE_VERIFY_FAILED：t=%s 插值回读 %s，与样条点期望 %s 偏差超限（tol=%s）"
                % (t_val, got, expected, tolerance)
            )
        row = {
            "time": round(t_val, 6),
            "expected": round(expected, 10),
        }
        if angular:
            row.update({
                "valueRad": round(got, 10),
                "valueDeg": round(math.degrees(got), 6),
                "expectedRad": round(expected, 10),
                "expectedDeg": round(math.degrees(expected), 6),
            })
        else:
            row.update({
                "valueM": round(got, 9),
                "valueMm": round(got * 1000.0, 6),
                "expectedM": round(expected, 9),
            })
        samples.append(row)
    spline_count = None
    try:
        raw_spline = _invoke(md, "SplineData")
        if raw_spline is not None:
            vals = _as_list(raw_spline)
            spline_count = len(vals) // 2 if len(vals) >= 2 else len(vals)
    except Exception:  # noqa: BLE001
        pass
    return {
        "interpolationSamples": samples,
        "splineDataPointCount": spline_count,
    }


def _create_motor(study, def_type, direction_ref, relative_comp, load_ref,
                  value, reverse=False, name=None, location_ref=None, profile=None, drive=None):
    _activate(study)
    before_count = _safe_int(_invoke(study, "GetMotionFeaturesCount"), 0)
    md = _invoke(study, "CreateDefinition", int(def_type))
    if md is None:
        raise sw_com.SwError("MOTOR_DEF_FAILED：CreateDefinition(%d) 返回空" % int(def_type))
    md.DirectionReference = direction_ref
    drive_mode = drive.get("mode") if drive else ("interpolated" if profile is not None else "constant")
    profile_info = None
    drive_info = None
    if drive_mode == "distance":
        member = getattr(md, "DistanceMotor", None)
        if not callable(member):
            raise sw_com.SwError("MOTOR_MODE_FAILED：ISimulationMotorFeatureData.DistanceMotor 不可调用")
        member(float(drive["apiDisplacement"]), float(drive["startTime"]), float(drive["duration"]))
        drive_info = dict(drive.get("resultFields") or {})
    elif drive_mode == "oscillating":
        member = getattr(md, "OscillatingMotor", None)
        if not callable(member):
            raise sw_com.SwError("MOTOR_MODE_FAILED：ISimulationMotorFeatureData.OscillatingMotor 不可调用")
        member(float(drive["apiDisplacement"]), float(drive["frequency"]))
        drive_info = dict(drive.get("resultFields") or {})
    elif profile is not None:
        interpolated = getattr(md, "InterpolatedMotor")
        if not callable(interpolated):
            raise sw_com.SwError("MOTOR_PROFILE_FAILED：InterpolatedMotor 不可调用")
        interpolated(int(profile["driveType"]), int(profile["interpolationType"]))
        load_raw = _invoke(md, "LoadSplineData", profile["csvPath"])
        if load_raw is False:
            raise sw_com.SwError("SPLINE_LOAD_FAILED：LoadSplineData(%s) 返回 False" % profile["csvPath"])
        probe = _probe_interpolated_motor(md, profile)
        profile_info = {
            "driveMode": "interpolated",
            "profileQuantity": profile.get("quantity", "linear"),
            "driveTypeName": profile["driveTypeName"],
            "interpolation": profile["interpolation"],
            "profileSource": profile["source"],
            "profileUnits": profile["units"],
            "profileCsv": profile["csvPath"],
            "profileGeneratedCsv": bool(profile["generated"]),
            "profilePointCount": profile["pointCount"],
            "profileTimeRangeSeconds": profile["timeRangeSeconds"],
            "splineDataPointCount": probe.get("splineDataPointCount"),
            "interpolationSamples": probe.get("interpolationSamples"),
        }
        if profile.get("quantity") == "angular":
            profile_info["profileEndpointsRad"] = profile.get("endpointsRad")
            profile_info["profileEndpointsDeg"] = profile.get("endpointsDeg")
        else:
            profile_info["profileEndpointsM"] = profile.get("endpointsM")
    else:
        member = getattr(md, "ConstantSpeedMotor")
        if not callable(member):
            raise sw_com.SwError("MOTOR_SPEED_FAILED：ConstantSpeedMotor 不可调用")
        member(float(value))
    md.ReverseDirection = bool(reverse)
    if relative_comp is not None:
        md.RelativeComponent = relative_comp
    loc_error = None
    loc_ref = location_ref if location_ref is not None else load_ref
    try:
        md.Location = loc_ref
    except Exception as exc:  # noqa: BLE001
        loc_error = str(exc)
    ref_mode = _set_load_references(md, [load_ref])
    velocity = 0.0 if profile is not None or drive_mode in ("distance", "oscillating") else _safe_float(
        _invoke(md, "Velocity"), float(value)
    )
    motor_type = _safe_int(_invoke(md, "MotorType"), -1)
    motion_type = _safe_int(_invoke(md, "MotionType"), -1)
    drive_type = _safe_int(_invoke(md, "DriveType"), -1)
    expected_motion_type = {"distance": 1, "oscillating": 2}.get(drive_mode)
    if expected_motion_type is not None and motion_type != expected_motion_type:
        raise sw_com.SwError(
            "MOTOR_MODE_MISMATCH：%s 模式写入后 MotionType 期望 %d 实际 %d"
            % (drive_mode, expected_motion_type, motion_type)
        )
    before_rows, _before_err = _features(study)
    before_names = {str(item.get("name") or "") for item in before_rows}
    feature = _invoke(study, "CreateFeature", md)
    create_returned_null = feature is None
    adopted_created_feature = False
    rescue_name = None
    if feature is None:
        # 实机（SW2025 SP5.0）删除后重建同名算例时，CreateFeature 会返回 None，
        # 但马达特征其实已经插入（旧代码据此误报 MOTOR_CREATE_FAILED 并留下
        # 幽灵马达）。先回读真实特征列表：只要确实新增了马达特征就接管它，
        # 只有特征数没有增加时才按失败上报。
        time.sleep(0.08)
        after_rows_probe, _probe_err = _features(study)
        after_count_probe = _safe_int(_invoke(study, "GetMotionFeaturesCount"), 0)
        raw_features = _as_list(_invoke(study, "GetMotionFeatures"))
        candidates = []
        for obj in raw_features:
            if obj is None:
                continue
            try:
                nm = str(_invoke(obj, "Name") or "")
            except Exception:  # noqa: BLE001
                nm = ""
            if nm not in before_names:
                candidates.append(obj)
        if candidates:
            feature = candidates[-1]
            adopted_created_feature = True
        elif after_count_probe > before_count and len(raw_features) > len(before_rows):
            feature = raw_features[-1]
            adopted_created_feature = True
        if feature is None:
            # 实机（SW2025 SP5.0）还有更隐蔽的一种状态：删除同名算例后立即重建同名算例，
            # CreateFeature 返回 None（不抛错），自动读回也暂时看不到任何新特征；只有当
            # 算例被改名成另一个尚未用过的名字时，SW 才把幽灵马达真正落进算例树。
            # 这里在失败前做一次“改名唤醒”：若改名后出现新特征就接管并保留新名字
            # （改名回原名会被 SW 内部缓存拒绝，不能静默撒谎），否则尽量把算例名恢复后报错。
            original_study_name = str(_invoke(study, "Name") or "")
            rescue_name = None
            rescue_error = None
            if original_study_name:
                for suffix in ("_rebirth", "_rebirth2", "_rebirth3"):
                    candidate_name = original_study_name + suffix
                    try:
                        study.Name = candidate_name
                    except Exception as exc:  # noqa: BLE001
                        rescue_error = "%s: %s" % (type(exc).__name__, exc)
                        continue
                    time.sleep(0.08)
                    now_name = str(_invoke(study, "Name") or "")
                    if now_name != candidate_name:
                        rescue_error = "重命名后回读仍为 %r" % now_name
                        continue
                    rescue_raw = _as_list(_invoke(study, "GetMotionFeatures"))
                    rescue_candidates = []
                    for obj in rescue_raw:
                        if obj is None:
                            continue
                        try:
                            nm = str(_invoke(obj, "Name") or "")
                        except Exception:  # noqa: BLE001
                            nm = ""
                        if nm not in before_names:
                            rescue_candidates.append(obj)
                    if rescue_candidates:
                        feature = rescue_candidates[-1]
                        adopted_created_feature = True
                        rescue_name = candidate_name
                        break
                    rescue_error = "改名 %s 后未出现新特征" % candidate_name
                    # 唤醒失败时不要永久留下改名副作用；尽力改回原名再走正常报错。
                    try:
                        study.Name = original_study_name
                    except Exception:  # noqa: BLE001
                        pass
                    time.sleep(0.03)
            if feature is None:
                raise sw_com.SwError(
                    "MOTOR_CREATE_FAILED：CreateFeature 返回空且特征数未新增（%d → %d，特征：%s）；"
                    "若刚删除并重建了同名算例，SW2025 会把马达延迟到算例改名后才落树，"
                    "请停手勿重试，改用已有算例或给算例换一个未用过的名字（改名唤醒结果：%s）"
                    % (before_count, after_count_probe,
                       ", ".join(str(item.get("name") or "?") for item in after_rows_probe) or "无",
                       rescue_error or "未尝试")
                )
    rename_error = None
    if name:
        try:
            feature.Name = str(name)
        except Exception as exc:  # noqa: BLE001
            rename_error = str(exc)
    after_count = _safe_int(_invoke(study, "GetMotionFeaturesCount"), 0)
    features, feat_err = _features(study)
    feature_name = ""
    feature_type = ""
    try:
        feature_name = str(_invoke(feature, "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    for getter in ("GetTypeName2", "GetTypeName"):
        try:
            got = _invoke(feature, getter)
            if got:
                feature_type = str(got)
                break
        except Exception:  # noqa: BLE001
            continue
    if after_count <= before_count and not any(
            str(f.get("name") or "") == feature_name for f in features):
        raise sw_com.SwError(
            "MOTOR_NOT_CREATED：特征数没有增加（%d → %d）%s"
            % (before_count, after_count, ("，%s" % feat_err) if feat_err else "")
        )
    result = {
        "motorName": feature_name,
        "motorTypeName": feature_type,
        "velocity": round(velocity, 4),
        "reverse": bool(reverse),
        "motorType": motor_type,
        "motionType": motion_type,
        "motionTypeName": _MOTION_TYPE_NAMES.get(motion_type),
        "driveType": drive_type,
        "driveTypeName": _DRIVE_TYPE_NAMES.get(drive_type),
        "driveMode": drive_mode,
        "loadReferenceMode": ref_mode,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "features": features,
        "createReturnedNull": bool(create_returned_null),
        "adoptedCreatedFeature": bool(adopted_created_feature),
        **(profile_info or {}),
        **(drive_info or {}),
    }
    if loc_error:
        result["locationError"] = loc_error
    if rename_error:
        result["renameError"] = rename_error
    if name and feature_name != str(name):
        result["requestedMotorName"] = str(name)
        result["nameApplied"] = False
        result["renameError"] = (
            result.get("renameError")
            or "请求马达名 %r 写入后回读仍为 %r（SW 可能拒绝了该特征改名）" % (str(name), feature_name)
        )
    elif name:
        result["nameApplied"] = True
    if rescue_name:
        result["studyRenamedTo"] = rescue_name
        result["rescueNote"] = (
            "SW2025 删除后同名重建算例会吞掉 CreateFeature 返回值并把马达延迟落树；"
            "已在改名 %s 后接管幽灵马达，后续请用新算例名继续操作" % rescue_name
        )
    return result


def _component_transform(comp):
    try:
        transform = _invoke(comp, "Transform2")
        data = _invoke(transform, "ArrayData")
    except Exception:  # noqa: BLE001
        return None
    vals = [float(v) for v in _as_list(data)]
    return vals if len(vals) >= 12 else None


def _translation_vector_mm(t0, t1):
    if not t0 or not t1:
        return [0.0, 0.0, 0.0]
    return [round((float(t1[i]) - float(t0[i])) * 1000.0, 4) for i in (9, 10, 11)]


def _angle_translation(t0, t1):
    if not t0 or not t1:
        return 0.0, 0.0
    dot = sum(float(a) * float(b) for a, b in zip(t0[:9], t1[:9]))
    cos_theta = max(-1.0, min(1.0, (dot - 1.0) / 2.0))
    angle_deg = math.degrees(math.acos(cos_theta))
    vec = _translation_vector_mm(t0, t1)
    dist = math.sqrt(sum(v * v for v in vec))
    return angle_deg, dist


def _rotation_vector_deg(t0, t1):
    """返回相对旋转向量（度，右手法则）：[rx, ry, rz]，范数=转角，方向=转轴。

    例：绕 +Z 顺时针 90° -> [0, 0, -90]；绕 +Z 逆时针 90° -> [0, 0, 90]。
    仅看现有 rotationFromStartDeg（0~180°无符号）无法区分顺/逆时针，故补此字段。
    """
    if not t0 or not t1:
        return [0.0, 0.0, 0.0]
    # 实机 ITransform.ArrayData 的 3x3 旋转块是转置存法（世界旋转 = 矩阵转置）：
    # 右视顺时针 90° 时实读块为 [[0,-1,0],[1,0,0],[0,0,1]]、平移 (0,26.6,0)。
    # 这里显式转置后再按右手法则提取旋转向量，避免把顺时针误判成逆时针。
    r0 = [[float(t0[0]), float(t0[3]), float(t0[6])],
          [float(t0[1]), float(t0[4]), float(t0[7])],
          [float(t0[2]), float(t0[5]), float(t0[8])]]
    r1 = [[float(t1[0]), float(t1[3]), float(t1[6])],
          [float(t1[1]), float(t1[4]), float(t1[7])],
          [float(t1[2]), float(t1[5]), float(t1[8])]]
    rel = [[sum(r1[i][k] * r0[j][k] for k in range(3)) for j in range(3)] for i in range(3)]
    cos_theta = max(-1.0, min(1.0, (rel[0][0] + rel[1][1] + rel[2][2] - 1.0) / 2.0))
    vx = (rel[2][1] - rel[1][2]) / 2.0
    vy = (rel[0][2] - rel[2][0]) / 2.0
    vz = (rel[1][0] - rel[0][1]) / 2.0
    sin_norm = math.sqrt(vx * vx + vy * vy + vz * vz)
    if sin_norm < 1e-9:
        return [0.0, 0.0, 0.0]
    theta_deg = math.degrees(math.atan2(sin_norm, cos_theta))
    return [
        round(vx / sin_norm * theta_deg, 3),
        round(vy / sin_norm * theta_deg, 3),
        round(vz / sin_norm * theta_deg, 3),
    ]


def _vector_value(obj):
    if obj is None:
        return None
    for name in ("ArrayData", "Value"):
        try:
            value = _invoke(obj, name)
            if value is not None:
                return _round_list(_as_list(value), 6)
        except Exception:  # noqa: BLE001
            continue
    return None


def _parse_times(args, duration, default):
    raw = args.get("times", args.get("sample_times"))
    if raw is None:
        return list(default)
    if isinstance(raw, (int, float)):
        raw = [raw]
    times = []
    for item in _as_list(raw):
        try:
            times.append(float(item))
        except Exception:  # noqa: BLE001
            continue
    return times or list(default)


def _sample_motion(study, comp, times, include_vectors=False, include_matrix=False):
    original_time = _safe_float(_invoke(study, "GetTime"), 0.0)
    _activate(study)
    _stop(study)
    results, _res_err = _results_for(study)
    rows = []
    base_transform = None
    try:
        for idx, value in enumerate(times):
            t = float(value)
            _invoke(study, "SetTime", t)
            time.sleep(0.05)
            transform = _component_transform(comp)
            if transform is None:
                raise sw_com.SwError("TRANSFORM_READ_FAILED：读不到组件 Transform2")
            if base_transform is None:
                base_transform = transform
            angle, dist = _angle_translation(base_transform, transform)
            rotation_vector = _rotation_vector_deg(base_transform, transform)
            row = {
                "time": round(t, 4),
                "rotationFromStartDeg": round(angle, 3),
                "rotationVectorDeg": rotation_vector,
                "translationFromStartMm": round(dist, 3),
                "translationVectorMm": _translation_vector_mm(base_transform, transform),
            }
            if include_matrix:
                row["matrix"] = _round_list(transform, 6)
            if include_vectors and results is not None:
                vectors = {}
                for key, method in (
                    ("eulerAngles", "GetEulerAngles"),
                    ("angularVelocity", "GetAngularVelocity"),
                    ("angularAcceleration", "GetAngularAcceleration"),
                    ("cmPosition", "GetCMPosition"),
                    ("linearVelocity", "GetLinearVelocity"),
                ):
                    try:
                        vectors[key] = _vector_value(_invoke(results, method, t, comp))
                    except Exception as exc:  # noqa: BLE001
                        vectors[key] = "ERR: %s" % exc
                row["apiVectors"] = vectors
            rows.append(row)
    finally:
        try:
            _invoke(study, "SetTime", original_time)
        except Exception:  # noqa: BLE001
            pass
    max_angle = max([row["rotationFromStartDeg"] for row in rows] or [0.0])
    max_dist = max([row["translationFromStartMm"] for row in rows] or [0.0])
    dominant = max(
        rows,
        key=lambda row: sum(float(v) * float(v) for v in (row.get("rotationVectorDeg") or [0, 0, 0])),
        default=None,
    )
    return {
        "component": _asm._comp_name(comp),
        "samples": rows,
        "maxRotationDeg": round(max_angle, 3),
        "maxRotationVectorDeg": (dominant or {}).get("rotationVectorDeg", [0.0, 0.0, 0.0]),
        "maxTranslationMm": round(max_dist, 3),
        "moved": bool(max_angle > 0.05 or max_dist > 0.01),
    }


def _sample_components(study, comps, times, include_matrix=False):
    """同一时间轴采样多个组件（用于多组件/刚性组同步验证）。"""
    original_time = _safe_float(_invoke(study, "GetTime"), 0.0)
    _activate(study)
    _stop(study)
    rows = [[] for _ in comps]
    bases = [None for _ in comps]
    try:
        for value in times:
            t = float(value)
            _invoke(study, "SetTime", t)
            time.sleep(0.05)
            for idx, (comp, full_name) in enumerate(comps):
                transform = _component_transform(comp)
                if transform is None:
                    raise sw_com.SwError(
                        "TRANSFORM_READ_FAILED：读不到组件 %s 的 Transform2" % full_name
                    )
                if bases[idx] is None:
                    bases[idx] = transform
                angle, dist = _angle_translation(bases[idx], transform)
                row = {
                    "time": round(t, 4),
                    "rotationFromStartDeg": round(angle, 3),
                    "rotationVectorDeg": _rotation_vector_deg(bases[idx], transform),
                    "translationFromStartMm": round(dist, 3),
                    "translationVectorMm": _translation_vector_mm(bases[idx], transform),
                    "positionMm": [
                        round(float(transform[9]) * 1000.0, 3),
                        round(float(transform[10]) * 1000.0, 3),
                        round(float(transform[11]) * 1000.0, 3),
                    ],
                }
                if include_matrix:
                    row["matrix"] = _round_list(transform, 6)
                rows[idx].append(row)
    finally:
        try:
            _invoke(study, "SetTime", original_time)
        except Exception:  # noqa: BLE001
            pass
    evidence = []
    for idx, (comp, full_name) in enumerate(comps):
        comp_rows = rows[idx]
        max_angle = max([row["rotationFromStartDeg"] for row in comp_rows] or [0.0])
        max_dist = max([row["translationFromStartMm"] for row in comp_rows] or [0.0])
        dominant = max(
            comp_rows,
            key=lambda row: sum(float(v) * float(v) for v in (row.get("rotationVectorDeg") or [0, 0, 0])),
            default=None,
        )
        evidence.append({
            "component": full_name,
            "samples": comp_rows,
            "maxRotationDeg": round(max_angle, 3),
            "maxRotationVectorDeg": (dominant or {}).get("rotationVectorDeg", [0.0, 0.0, 0.0]),
            "maxTranslationMm": round(max_dist, 3),
            "moved": bool(max_angle > 0.05 or max_dist > 0.01),
        })
    return evidence


_VIEW_ALIASES = {
    "iso": (7, "*Isometric"),
    "isometric": (7, "*Isometric"),
    "*isometric": (7, "*Isometric"),
    "front": (1, "*Front"),
    "*front": (1, "*Front"),
    "back": (2, "*Back"),
    "*back": (2, "*Back"),
    "left": (3, "*Left"),
    "*left": (3, "*Left"),
    "right": (4, "*Right"),
    "*right": (4, "*Right"),
    "top": (5, "*Top"),
    "*top": (5, "*Top"),
    "bottom": (6, "*Bottom"),
    "*bottom": (6, "*Bottom"),
    "trimetric": (8, "*Trimetric"),
    "*trimetric": (8, "*Trimetric"),
    "dimetric": (9, "*Dimetric"),
    "*dimetric": (9, "*Dimetric"),
}


def _motion_named_view(raw):
    """返回 (官方视图名, 视图 ID)，与 ShowNamedView2(name, id) 的参数顺序一致。"""
    value = str(raw or "iso").strip()
    key = value.lower()
    if key in _VIEW_ALIASES:
        view_id, view_name = _VIEW_ALIASES[key]
        return view_name, view_id
    if value.startswith("*"):
        return value, 7
    raise sw_com.SwError(
        "BAD_REQUEST：view=%s 不支持（可用 iso/front/back/left/right/top/bottom/trimetric/dimetric 或 *Isometric 这类官方名）"
        % raw
    )


def _build_profile_segments(args):
    raw_segments = args.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        raise sw_com.SwError("BAD_REQUEST：build_profiles 需要非空 segments 数组")
    default_radius = args.get("radius_mm", args.get("radiusMm"))
    segments = []
    s_acc = 0.0
    for index, raw in enumerate(raw_segments):
        if not isinstance(raw, dict):
            raise sw_com.SwError("BAD_REQUEST：segments[%d] 必须是对象" % index)
        def pick(*keys, **kw):
            default = kw.get("default")
            for key in keys:
                if raw.get(key) is not None:
                    return raw.get(key)
            return default
        z0 = _safe_float(pick("zStartMm", "z_start_mm", "z0"), float("nan"))
        z1 = _safe_float(pick("zEndMm", "z_end_mm", "z1"), float("nan"))
        th0 = _safe_float(pick("thetaStartDeg", "theta_start_deg", "theta0"), float("nan"))
        th1 = _safe_float(pick("thetaEndDeg", "theta_end_deg", "theta1"), float("nan"))
        if any(math.isnan(v) for v in (z0, z1, th0, th1)):
            raise sw_com.SwError(
                "BAD_REQUEST：segments[%d] 需要 zStartMm/zEndMm/thetaStartDeg/thetaEndDeg 四个数值" % index
            )
        radius_raw = pick("radiusMm", "radius_mm", default=default_radius)
        radius = _safe_float(radius_raw, 0.0) if radius_raw is not None else 0.0
        dz = z1 - z0
        dth = th1 - th0
        if radius > 0 and abs(dth) > 1e-12:
            length = math.sqrt(dz * dz + (radius * math.radians(dth)) ** 2)
        else:
            length = abs(dz)
        length = max(0.0, length)
        name = str(pick("name", default="S%d" % (index + 1)))
        segments.append({
            "name": name,
            "zStartMm": z0, "zEndMm": z1,
            "thetaStartDeg": th0, "thetaEndDeg": th1,
            "radiusMm": radius,
            "lengthMm": length,
            "s0": s_acc, "s1": s_acc + length,
        })
        s_acc += length
    if s_acc <= 1e-12:
        raise sw_com.SwError("BAD_REQUEST：segments 总弧长为 0，无法生成路径曲线")
    return segments, s_acc


def _profile_at_arc(segments, total_length, s):
    s = max(0.0, min(float(total_length), float(s)))
    for seg in segments:
        if s <= seg["s1"] + 1e-9:
            length = seg["lengthMm"]
            u = 0.0 if length <= 1e-12 else max(0.0, min(1.0, (s - seg["s0"]) / length))
            z = seg["zStartMm"] + (seg["zEndMm"] - seg["zStartMm"]) * u
            th = seg["thetaStartDeg"] + (seg["thetaEndDeg"] - seg["thetaStartDeg"]) * u
            return z, th, seg["name"]
    last = segments[-1]
    return last["zEndMm"], last["thetaEndDeg"], last["name"]


def _smoothstep(u):
    u = max(0.0, min(1.0, float(u)))
    return u * u * (3.0 - 2.0 * u)


def _action_build_profiles(args):
    """由分段 z/theta 轨迹生成同步的两列马达数据曲线（旋转 rad、线性 m），无需连接 SW。"""
    segments, total_length = _build_profile_segments(args)
    duration = _safe_float(args.get("duration_s", args.get("duration", args.get("durationSeconds"))), float("nan"))
    if math.isnan(duration) or duration <= 0:
        raise sw_com.SwError("BAD_REQUEST：build_profiles 需要 duration_s > 0")
    dt = _safe_float(args.get("dt_s", args.get("dt", 0.025)), 0.025)
    if dt <= 0:
        raise sw_com.SwError("BAD_REQUEST：dt_s 必须大于 0")
    count = int(round(duration / dt))
    if count < 1:
        raise sw_com.SwError("BAD_REQUEST：duration_s / dt_s 至少要有 2 个采样点")
    times = [round(min(duration, i * dt), 6) for i in range(count + 1)]
    times[-1] = round(duration, 6)

    one_way = bool(args.get("one_way", False)) or str(args.get("mode") or "").lower() in ("one_way", "forward")
    hold_end = _safe_float(args.get("hold_end_s", args.get("hold_at_end_s", args.get("hold1_s", 0.0))), 0.0)
    hold_start = _safe_float(args.get("hold_start_s", args.get("hold_at_start_s", args.get("hold2_s", 0.0))), 0.0)
    if hold_end < 0 or hold_start < 0:
        raise sw_com.SwError("BAD_REQUEST：hold_end_s / hold_start_s 不能为负")
    up_raw = args.get("up_s", args.get("rise_s"))
    down_raw = args.get("down_s", args.get("return_s"))
    if one_way:
        up_s = _safe_float(up_raw, max(0.0, duration - hold_end))
        down_s = 0.0
        if up_s <= 0:
            raise sw_com.SwError("BAD_REQUEST：one_way 的 up_s 必须大于 0")
        if up_s + hold_end > duration + 1e-6:
            raise sw_com.SwError("BAD_REQUEST：up_s + hold_end_s 超过 duration_s")
    else:
        if up_raw is None and down_raw is None:
            available = duration - hold_end - hold_start
            if available <= 0:
                raise sw_com.SwError("BAD_REQUEST：duration_s 扣除两端停顿后不足以往返")
            up_s = available / 2.0
            down_s = available / 2.0
        else:
            up_s = _safe_float(up_raw if up_raw is not None else down_raw, 0.0)
            down_s = _safe_float(down_raw if down_raw is not None else up_raw, 0.0)
        if up_s <= 0 or down_s <= 0:
            raise sw_com.SwError("BAD_REQUEST：往返模式 up_s / down_s 必须大于 0")
        if up_s + hold_end + down_s + hold_start > duration + 1e-6:
            raise sw_com.SwError(
                "BAD_REQUEST：up_s+hold_end_s+down_s+hold_start_s=%s 超过 duration_s=%s"
                % (up_s + hold_end + down_s + hold_start, duration)
            )

    def path_distance(t):
        if one_way:
            if t <= up_s:
                return total_length * _smoothstep(t / up_s)
            return total_length
        if t <= up_s:
            return total_length * _smoothstep(t / up_s)
        if t <= up_s + hold_end:
            return total_length
        t_down = up_s + hold_end
        if t <= t_down + down_s:
            return total_length * (1.0 - _smoothstep((t - t_down) / down_s))
        return 0.0

    rows = []
    for t in times:
        s = path_distance(t)
        z, th_deg, seg_name = _profile_at_arc(segments, total_length, s)
        rows.append({
            "time": t,
            "zMm": z,
            "thetaDeg": th_deg,
            "thetaRad": math.radians(th_deg),
            "segment": seg_name,
            "sMm": s,
        })

    out_dir = args.get("out_dir") or args.get("output_dir")
    if out_dir:
        out_dir = _abs_path(str(out_dir))
    else:
        out_dir = os.path.dirname(_abs_path(str(args.get("rotary_csv") or args.get("rotaryCsv") or "")))
    if not out_dir:
        out_dir = os.path.join(tempfile.gettempdir(), "sw_forge_motion_profiles")
    os.makedirs(out_dir, exist_ok=True)
    rotary_path = _abs_path(str(args.get("rotary_csv") or args.get("rotaryCsv") or os.path.join(out_dir, "rotary_profile.csv")))
    linear_path = _abs_path(str(args.get("linear_csv") or args.get("linearCsv") or os.path.join(out_dir, "linear_profile.csv")))
    expected_path = _abs_path(str(args.get("expected_json") or args.get("expectedJson") or os.path.join(out_dir, "motion_profiles.expected.json")))
    overwrite = bool(args.get("overwrite", True))
    for path in (rotary_path, linear_path, expected_path):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.exists(path) and not overwrite:
            raise sw_com.SwError("FILE_EXISTS：%s 已存在（overwrite:true 可覆盖）" % path)

    with open(rotary_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        for row in rows:
            writer.writerow(["%.6f" % row["time"], "%.12f" % row["thetaRad"]])
    with open(linear_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        for row in rows:
            writer.writerow(["%.6f" % row["time"], "%.9f" % (row["zMm"] / 1000.0)])

    raw_checks = args.get("check_times")
    if isinstance(raw_checks, (int, float)):
        raw_checks = [raw_checks]
    if raw_checks:
        check_times = [float(v) for v in _as_list(raw_checks)]
    else:
        check_times = [0.0, duration / 4.0, duration / 2.0, 3.0 * duration / 4.0, duration]
    checks = []
    for tq in check_times:
        row = min(rows, key=lambda r: abs(r["time"] - tq))
        checks.append({
            "time": round(row["time"], 6),
            "zMm": round(row["zMm"], 6),
            "thetaDeg": round(row["thetaDeg"], 6),
            "thetaRad": round(row["thetaRad"], 9),
            "segment": row["segment"],
            "sMm": round(row["sMm"], 6),
        })
    meta = {
        "action": "build_profiles",
        "mode": "one_way" if one_way else "up_down",
        "durationS": round(duration, 6),
        "dtS": round(dt, 6),
        "points": len(rows),
        "timeline": {
            "upS": round(up_s, 6), "holdEndS": round(hold_end, 6),
            "downS": round(down_s, 6), "holdStartS": round(hold_start, 6),
            "oneWay": one_way,
        },
        "totalArcLengthMm": round(total_length, 6),
        "segments": [
            {
                "name": seg["name"], "arcLengthMm": round(seg["lengthMm"], 6),
                "sRangeMm": [round(seg["s0"], 6), round(seg["s1"], 6)],
                "zStartMm": seg["zStartMm"], "zEndMm": seg["zEndMm"],
                "thetaStartDeg": seg["thetaStartDeg"], "thetaEndDeg": seg["thetaEndDeg"],
                "radiusMm": seg["radiusMm"],
            }
            for seg in segments
        ],
        "zRangeMm": [round(min(r["zMm"] for r in rows), 6), round(max(r["zMm"] for r in rows), 6)],
        "thetaRangeDeg": [round(min(r["thetaDeg"] for r in rows), 6), round(max(r["thetaDeg"] for r in rows), 6)],
        "rotaryCsv": rotary_path,
        "linearCsv": linear_path,
        "expectedJson": expected_path,
        "columns": {"rotary": ["time_s", "angle_rad"], "linear": ["time_s", "z_m"]},
        "checks": checks,
    }
    with open(expected_path, "w", encoding="utf-8") as handle:
        json.dump(meta, handle, ensure_ascii=False, indent=2)
    return meta


def _motion_frame_pattern(raw):
    pattern = str(raw or "frame_%04d.png").strip()
    try:
        pattern % 0
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "BAD_REQUEST：pattern=%s 需包含一个整数占位符（如 frame_%%04d.png）：%s" % (pattern, exc)
        )
    ext = os.path.splitext(pattern)[1].lower()
    if ext not in (".png", ".bmp", ".jpg", ".jpeg"):
        raise sw_com.SwError("BAD_REQUEST：pattern 扩展名需为 .png/.bmp/.jpg/.jpeg，当前 %s" % (ext or "无"))
    return pattern


def _frame_pattern_for_glob(pattern):
    return re.sub(r"%0?\d*d", "*", pattern)


def _capture_frame_times(args, duration, frame_rate=None):
    raw = args.get("times", args.get("sample_times"))
    if raw is not None:
        if isinstance(raw, (int, float)):
            raw = [raw]
        times = []
        for item in _as_list(raw):
            try:
                times.append(float(item))
            except Exception:  # noqa: BLE001
                continue
        if not times:
            raise sw_com.SwError("BAD_REQUEST：times 为空或不含数值")
        fps = _safe_float(args.get("fps", frame_rate), 25.0)
        if fps <= 0:
            span = times[-1] - times[0]
            fps = round((len(times) - 1) / span, 6) if span > 0 and len(times) > 1 else 25.0
        return [round(t, 6) for t in times], float(fps or 25.0)
    fps = _safe_float(args.get("fps", args.get("frame_rate", frame_rate)), 25.0)
    if fps <= 0:
        raise sw_com.SwError("BAD_REQUEST：fps 必须大于 0")
    start = _safe_float(args.get("start_time", args.get("start", 0.0)), 0.0)
    end = _safe_float(args.get("end_time", args.get("end", duration)), duration)
    if end < start - 1e-9:
        raise sw_com.SwError("BAD_REQUEST：end_time(%s) 小于 start_time(%s)" % (end, start))
    if duration > 0:
        start = max(0.0, min(duration, start))
        end = max(0.0, min(duration, end))
    count = int(round((end - start) * fps))
    times = [round(start + i / fps, 6) for i in range(count + 1)]
    if not times or abs(times[-1] - end) > 1e-6:
        times.append(round(end, 6))
    return times, float(fps)


def _find_ffmpeg(args):
    """定位 ffmpeg：显式参数 > 环境变量 SW_FORGE_FFMPEG > config.json 的 ffmpeg > PATH > 常见 Python 包。"""
    raw = args.get("ffmpeg")
    source = "args.ffmpeg" if raw else ""
    if not raw:
        raw = os.environ.get("SW_FORGE_FFMPEG", "").strip()
        source = "SW_FORGE_FFMPEG" if raw else ""
    if not raw:
        try:
            cfg_val = str(paths.config().get("ffmpeg") or "").strip()
        except Exception:  # noqa: BLE001
            cfg_val = ""
        if cfg_val:
            raw = cfg_val
            source = "config.json:ffmpeg"
    candidates = []
    if raw:
        candidates.append(str(raw))
    else:
        found = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
        if found:
            return found
        for module_name, getter in (("static_ffmpeg", "get_ffmpeg_exe"), ("imageio_ffmpeg", "get_ffmpeg_exe")):
            try:
                module = __import__(module_name)
                fn = getattr(module, getter, None)
                if callable(fn):
                    candidates.append(str(fn()))
            except Exception:  # noqa: BLE001
                continue
    for candidate in candidates:
        resolved = candidate if os.path.isfile(candidate) else (shutil.which(candidate) or "")
        if resolved and os.path.isfile(resolved):
            return resolved
    raise sw_com.SwError(
        "FFMPEG_NOT_FOUND：找不到 ffmpeg；请传 ffmpeg 参数、设置环境变量 SW_FORGE_FFMPEG，"
        "或在 %%APPDATA%%\\sw-forge\\config.json 写 \"ffmpeg\"（当前：%s）"
        % (source or "未配置")
    )


def _encode_frames_to_mp4(frames_dir, pattern, fps, output, ffmpeg, overwrite=True, crf=18, preset="slow", start_number=0, timeout=600):
    output = _abs_path(str(output))
    if os.path.exists(output) and not overwrite:
        raise sw_com.SwError("FILE_EXISTS：%s 已存在（overwrite:true 可覆盖）" % output)
    parent = os.path.dirname(output)
    if parent:
        os.makedirs(parent, exist_ok=True)
    input_pattern = os.path.join(frames_dir, pattern)
    command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", str(fps),
    ]
    if int(start_number or 0) != 0:
        command.extend(["-start_number", str(int(start_number))])
    command.extend([
        "-i", input_pattern,
        "-c:v", "libx264", "-preset", str(preset), "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", output,
    ])
    started = time.perf_counter()
    proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    elapsed = time.perf_counter() - started
    if proc.returncode != 0:
        tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1500:]
        raise sw_com.SwError("VIDEO_EXPORT_FAILED：ffmpeg 退出码 %s（%s）" % (proc.returncode, tail))
    if not os.path.isfile(output) or os.path.getsize(output) <= 0:
        raise sw_com.SwError("VIDEO_EXPORT_FAILED：ffmpeg 返回 0 但未产出有效视频（%s）" % output)
    return {
        "output": output,
        "sizeBytes": os.path.getsize(output),
        "elapsedSeconds": round(elapsed, 3),
        "frameCount": len(glob.glob(os.path.join(frames_dir, _frame_pattern_for_glob(pattern)))),
        "command": command,
    }


def _capture_result_frames(doc, args, out_dir, pattern, width, height, fps, times):
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    comp_name = args.get("component") or args.get("moving_component") or args.get("rotor_component")
    if not comp_name:
        raise sw_com.SwError("BAD_REQUEST：capture_frames 需要 component（承载运动的刚体件/子装配）")
    comp, comp_full = _resolve_component(doc, comp_name, "component")
    evidence = _sample_motion(study, comp, times, include_matrix=True)
    samples = evidence.get("samples") or []
    if not samples:
        raise sw_com.SwError("CAPTURE_FAILED：没有可回放的采样帧")
    if any(not row.get("matrix") for row in samples):
        raise sw_com.SwError("CAPTURE_FAILED：结果样本缺少矩阵，无法回放")
    out_dir = _abs_path(str(out_dir))
    os.makedirs(out_dir, exist_ok=True)
    overwrite = bool(args.get("overwrite", True))
    existing = glob.glob(os.path.join(out_dir, _frame_pattern_for_glob(pattern)))
    if existing and not overwrite:
        raise sw_com.SwError("FRAME_EXISTS：%s 已有 %d 个帧文件（overwrite:true 可覆盖）" % (out_dir, len(existing)))
    width = int(round(_safe_float(args.get("width", args.get("capture_width", 1600)), 1600.0)))
    height = int(round(_safe_float(args.get("height", args.get("capture_height", 900)), 900.0)))
    if width < 64 or height < 64:
        raise sw_com.SwError("BAD_REQUEST：width/height 需不小于 64")
    view_name, view_id = _motion_named_view(args.get("view", "iso"))
    zoom = _safe_float(args.get("zoom", args.get("zoom_factor", 1.0)), 1.0)
    if zoom <= 0:
        raise sw_com.SwError("BAD_REQUEST：zoom 必须大于 0")
    settle = max(0.0, _safe_float(args.get("settle_sec", args.get("frame_wait_sec", 0.035)), 0.035))
    aim_raw = args.get("aim_time")
    if aim_raw is not None:
        aim_row = min(samples, key=lambda r: abs(float(r["time"]) - float(aim_raw)))
    else:
        aim_row = samples[len(samples) // 2]
    sw = sw_com.connect()
    mu = sw_com._value(sw, "GetMathUtility")
    if mu is None:
        raise sw_com.SwError("CAPTURE_FAILED：GetMathUtility 返回空")
    try:
        mu._FlagAsMethod("CreateTransform")
    except Exception:  # noqa: BLE001
        pass

    def apply_matrix(matrix):
        arr = [float(x) for x in _as_list(matrix)]
        if len(arr) < 16:
            arr = (arr + [0.0] * 16)[:16]
        else:
            arr = arr[:16]
        transform = mu.CreateTransform(sw_com.com_array(arr, "r8"))
        return bool(_invoke(comp, "SetTransformAndSolve3", transform, False))

    ext = os.path.splitext(pattern)[1].lower()
    frames_meta = []
    first_path = os.path.join(out_dir, pattern % 0)
    started = time.perf_counter()
    try:
        if not apply_matrix(aim_row["matrix"]):
            raise sw_com.SwError("CAPTURE_FAILED：取景姿态 SetTransformAndSolve3 返回 False")
        time.sleep(0.25)
        sw_com._value(doc, "ShowNamedView2", view_name, view_id)
        time.sleep(0.4)
        if bool(args.get("fit", True)):
            _invoke(doc, "ViewZoomtofit2")
            time.sleep(0.4)
        if abs(zoom - 1.0) > 1e-9:
            active_view = _invoke(doc, "ActiveView")
            if active_view is None:
                raise sw_com.SwError("CAPTURE_FAILED：取不到 ActiveView，不能应用 zoom")
            active_view.ZoomByFactor(zoom)
            time.sleep(0.4)
        for index, row in enumerate(samples):
            ok = apply_matrix(row.get("matrix"))
            if not ok:
                raise sw_com.SwError("CAPTURE_FAILED：第 %d 帧 SetTransformAndSolve3 返回 False" % index)
            if settle > 0:
                time.sleep(settle)
            final_path = os.path.join(out_dir, pattern % index)
            if ext == ".bmp":
                bmp_path = final_path
            else:
                bmp_path = os.path.join(out_dir, "_capture_tmp_%05d.bmp" % index)
            saved = bool(sw_com._value(doc, "SaveBMP", bmp_path, width, height))
            if not saved or not os.path.isfile(bmp_path) or os.path.getsize(bmp_path) < 512:
                raise sw_com.SwError("CAPTURE_FAILED：第 %d 帧 SaveBMP 未写出图片（%s）" % (index, bmp_path))
            if ext != ".bmp":
                try:
                    from PIL import Image
                except Exception as exc:  # noqa: BLE001
                    raise sw_com.SwError("PIL_MISSING：帧转换 PNG 需要 Pillow（%s）" % exc)
                Image.open(bmp_path).convert("RGB").save(final_path)
                try:
                    os.remove(bmp_path)
                except OSError:
                    pass
            item = {
                "index": index,
                "file": os.path.basename(final_path),
                "time": row.get("time"),
                "rotationFromStartDeg": row.get("rotationFromStartDeg"),
                "rotationVectorDeg": row.get("rotationVectorDeg"),
                "translationFromStartMm": row.get("translationFromStartMm"),
                "matrix": row.get("matrix"),
            }
            frames_meta.append(item)
    finally:
        try:
            apply_matrix(samples[0]["matrix"])
        except Exception:  # noqa: BLE001
            pass
    meta_path = os.path.join(out_dir, "meta.json")
    meta = {
        "action": "capture_frames",
        "study": str(_invoke(study, "Name") or ""),
        "component": comp_full,
        "fps": round(float(fps), 6),
        "durationSeconds": round(max(times) - min(times), 6) if len(times) > 1 else 0.0,
        "times": [round(float(t), 6) for t in times],
        "view": view_name,
        "viewId": view_id,
        "zoom": zoom,
        "width": width,
        "height": height,
        "pattern": pattern,
        "framesDir": out_dir,
        "frames": frames_meta,
        "cameraAimTime": aim_row.get("time"),
        "cameraAimIndex": samples.index(aim_row),
    }
    with open(meta_path, "w", encoding="utf-8") as handle:
        json.dump(meta, handle, ensure_ascii=False, indent=2)
    return {
        "action": "capture_frames",
        "study": meta["study"],
        "component": comp_full,
        "framesDir": out_dir,
        "pattern": pattern,
        "frames": len(frames_meta),
        "firstFrame": os.path.join(out_dir, pattern % 0),
        "lastFrame": os.path.join(out_dir, pattern % (len(frames_meta) - 1)),
        "metaPath": meta_path,
        "fps": meta["fps"],
        "durationSeconds": meta["durationSeconds"],
        "view": view_name,
        "viewId": view_id,
        "zoom": zoom,
        "width": width,
        "height": height,
        "cameraAimTime": aim_row.get("time"),
        "cameraAimIndex": samples.index(aim_row),
        "elapsedSeconds": round(time.perf_counter() - started, 3),
        "availableStudies": names,
    }


def _action_capture_frames(doc, args):
    mgr = _manager(doc)
    study, _names = _pick_study(mgr, args)
    _activate(study)
    summary = _summary(study)
    duration = _safe_float(summary.get("durationSeconds"), 0.0)
    times, fps = _capture_frame_times(args, duration, summary.get("frameRate"))
    out_dir = args.get("out_dir") or args.get("frames_dir")
    if not out_dir:
        raise sw_com.SwError("BAD_REQUEST：capture_frames 需要 out_dir 或 frames_dir")
    pattern = _motion_frame_pattern(args.get("pattern"))
    return _capture_result_frames(doc, args, out_dir, pattern, args.get("width", 1600), args.get("height", 900), fps, times)


def _action_export_video(doc, args):
    output = args.get("output") or args.get("path") or args.get("video") or args.get("mp4")
    if not output:
        raise sw_com.SwError("BAD_REQUEST：export_video 需要 output（.mp4 输出路径）")
    output = _abs_path(str(output))
    if not os.path.splitext(output)[1]:
        output += ".mp4"
    ffmpeg = _find_ffmpeg(args)
    frames_dir = args.get("frames_dir") or args.get("out_dir")
    if not frames_dir:
        frames_dir = os.path.join(os.path.dirname(output), os.path.splitext(os.path.basename(output))[0] + "_frames")
    frames_dir = _abs_path(str(frames_dir))
    pattern = _motion_frame_pattern(args.get("pattern"))
    existing = glob.glob(os.path.join(frames_dir, _frame_pattern_for_glob(pattern)))
    component = args.get("component") or args.get("moving_component") or args.get("rotor_component")
    recapture = bool(args.get("recapture", False))
    captured = False
    capture_out = None
    fps = _safe_float(args.get("fps", args.get("frame_rate", 25.0)), 25.0)
    if recapture or (not existing and component):
        mgr = _manager(doc)
        study, _names = _pick_study(mgr, args)
        _activate(study)
        summary = _summary(study)
        duration = _safe_float(summary.get("durationSeconds"), 0.0)
        times, fps = _capture_frame_times(args, duration, summary.get("frameRate"))
        capture_out = _capture_result_frames(
            doc, args, frames_dir, pattern, args.get("width", 1600), args.get("height", 900), fps, times,
        )
        captured = True
        existing = glob.glob(os.path.join(frames_dir, _frame_pattern_for_glob(pattern)))
    if not existing:
        raise sw_com.SwError(
            "FRAMES_NOT_FOUND：%s 下没有匹配 %s 的帧；请先 capture_frames 或传 component 自动抓帧" % (frames_dir, pattern)
        )
    if fps <= 0:
        raise sw_com.SwError("BAD_REQUEST：fps 必须大于 0")
    started = time.perf_counter()
    encoded = _encode_frames_to_mp4(
        frames_dir, pattern, fps, output, ffmpeg,
        overwrite=bool(args.get("overwrite", False)),
        crf=_safe_float(args.get("crf", 18), 18),
        preset=str(args.get("preset", "slow")),
        start_number=int(_safe_float(args.get("start_number", 0), 0)),
        timeout=_safe_float(args.get("encode_timeout", 600), 600),
    )
    study_name = (capture_out or {}).get("study")
    if not study_name:
        try:
            mgr = _manager(doc)
            study, _names = _pick_study(mgr, args)
            study_name = str(_invoke(study, "Name") or "")
        except Exception:  # noqa: BLE001
            study_name = ""
    out = {
        "action": "export_video",
        "study": study_name,
        "output": encoded["output"],
        "framesDir": frames_dir,
        "pattern": pattern,
        "frameCount": encoded["frameCount"],
        "fps": round(fps, 6),
        "captured": captured,
        "sizeBytes": encoded["sizeBytes"],
        "elapsedSeconds": round(time.perf_counter() - started, 3),
        "ffmpeg": ffmpeg,
        "crf": _safe_float(args.get("crf", 18), 18),
        "preset": str(args.get("preset", "slow")),
    }
    if capture_out:
        out["capture"] = capture_out
    return out


def _action_list(doc, args):
    mgr = _manager(doc)
    names = _study_names(mgr)
    motion_addin = None
    if names:
        # SW2025 SP5.0：cmotionsw.dll 未加载时 StudyType=4 会被读成 1，
        # Motion Analysis 算例的类型/特征/结果都会跟着失真；list 先确保插件加载。
        motion_addin = _ensure_motion_addin(
            sw_com.connect(), path_override=args.get("motion_addin_path")
        )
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
            if bool(_invoke(_study_by_name(mgr, name), "IsActive")):
                active_name = name
                break
        except Exception:  # noqa: BLE001
            continue
    rows = []
    try:
        for name in scan_names:
            try:
                study = _study_by_name(mgr, name)
                activated_for_read = False
                try:
                    if not bool(_invoke(study, "IsActive")):
                        _activate(study)
                        activated_for_read = True
                except Exception:  # noqa: BLE001
                    pass
                row = _summary(study)
                if _safe_int(row.get("featureCount"), 0) == 0 and row.get("resultsAvailable"):
                    # 重开文档首次读取偶发特征计数全 0（已有旧结果但特征暂未枚举）：
                    # 短暂等待后重读一次兜底，避免 list 误报 0 马达。
                    time.sleep(0.12)
                    retry_row = _summary(study)
                    if _safe_int(retry_row.get("featureCount"), 0) > 0:
                        retry_row["featureCountRecoveredByRetry"] = True
                        row = retry_row
                row["name"] = name
                row["available"] = True
                row["activatedForRead"] = activated_for_read
            except Exception as exc:  # noqa: BLE001
                row = {"name": name, "available": False, "error": "%s: %s" % (type(exc).__name__, exc)}
            rows.append(row)
    finally:
        if active_name:
            try:
                previous = _study_by_name(mgr, active_name)
                if not bool(_invoke(previous, "IsActive")):
                    _activate(previous)
            except Exception:  # noqa: BLE001
                pass
    out = {
        "action": "list",
        "assembly": sw_com.doc_title(doc),
        "motionTypeLibrary": _TLB.get("path"),
        "motionTypeLibraryError": _TLB.get("error"),
        "motionAddin": motion_addin,
        "studyCount": len(names),
        "studies": rows,
    }
    if motion_addin is not None:
        # 实机 LoadAddIn 返回码：0=本次加载成功，2=插件已在运行；都不算失败。
        out["motionAddinLoaded"] = bool(
            motion_addin.get("returnCode") in (0, 2) and not motion_addin.get("error")
        )
    if wanted:
        out["studyFilter"] = wanted
        out["studyNames"] = names
    return out


def _action_set_study_type(doc, args):
    """把已有算例切换为 Animation / Basic Motion / Motion Analysis（并回读校验）。"""
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    target_type = _resolve_study_type(args)
    if target_type is None:
        raise sw_com.SwError(
            "BAD_REQUEST：set_study_type 需要 analysis=true 或 study_type=animation|basic_motion|motion_analysis"
        )
    _activate(study)
    duration_before = _safe_float(_invoke(study, "GetDuration"), 0.0)
    info = _set_study_type(
        study, target_type, sw=sw_com.connect(),
        addin_path=args.get("motion_addin_path"),
    )
    time.sleep(0.05)
    duration_after = _safe_float(_invoke(study, "GetDuration"), 0.0)
    restored_duration = None
    if duration_before > 0 and abs(duration_after - duration_before) > 1e-6:
        _invoke(study, "SetDuration", duration_before)
        time.sleep(0.03)
        restored_duration = duration_before
    row = _summary(study)
    return {
        "action": "set_study_type",
        "changed": True,
        "studyName": row.get("name") or str(_invoke(study, "Name") or ""),
        "durationBefore": round(duration_before, 4),
        "durationAfter": round(_safe_float(_invoke(study, "GetDuration"), 0.0), 4),
        "restoredDuration": restored_duration,
        "study": row,
        "availableStudies": names,
        **info,
    }


def _action_create(doc, args):
    mgr = _manager(doc)
    before = _study_names(mgr)
    wanted = args.get("study") or args.get("name")
    wanted = str(wanted).strip() if wanted else ""
    if wanted and wanted in before:
        raise sw_com.SwError("STUDY_EXISTS：算例 %s 已存在" % wanted)
    target_type = _resolve_study_type(args)
    addin_path = args.get("motion_addin_path")
    sw = sw_com.connect()
    if target_type == STUDY_TYPE_MOTION_ANALYSIS:
        _ensure_motion_addin(sw, path_override=addin_path)
    study = _trigger(mgr, "CreateMotionStudy")
    if study is None:
        raise sw_com.SwError("CREATE_FAILED：CreateMotionStudy 返回空")
    after = _study_names(mgr)
    created_name = str(_invoke(study, "Name") or "")
    if created_name not in after and len(after) <= len(before):
        raise sw_com.SwError(
            "CREATE_FAILED：CreateMotionStudy 后算例列表未增加（%s → %s）"
            % (before, after)
        )
    if wanted:
        study.Name = wanted
        created_name = wanted
    type_info = _set_study_type(study, target_type, sw=sw, addin_path=addin_path) if target_type is not None else None
    duration = args.get("duration", args.get("duration_seconds", 4.0))
    if duration is not None:
        _invoke(study, "SetDuration", float(duration))
        time.sleep(0.03)
    duration_readback = _safe_float(_invoke(study, "GetDuration"), -1.0)
    _activate(study)
    time.sleep(0.03)
    row = _summary(study)
    out = {
        "action": "create",
        "created": True,
        "newStudy": row.get("name") or created_name,
        "studiesBefore": before,
        "studiesAfter": _study_names(mgr),
        "durationRequested": float(duration) if duration is not None else None,
        "durationReadback": round(duration_readback, 4),
        "study": row,
    }
    if type_info is not None:
        out.update(type_info)
    return out


def _parse_play_mode(args):
    raw = args.get("play_mode", args.get("mode"))
    if raw is None and "loop" in args and args.get("loop") is not None:
        raw = "loop" if bool(args.get("loop")) else "normal"
    if raw is None:
        return None
    if isinstance(raw, bool):
        return PLAY_MODE_LOOP if raw else PLAY_MODE_NORMAL
    if isinstance(raw, (int, float)):
        value = int(raw)
        if value in _PLAY_MODE_NAMES:
            return value
        raise sw_com.SwError(
            "BAD_REQUEST：play_mode=%s 不支持（可用：normal/loop/reciprocate 或 1/2/3）" % raw
        )
    text = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if text in _PLAY_MODE_VALUES:
        return _PLAY_MODE_VALUES[text]
    raise sw_com.SwError(
        "BAD_REQUEST：play_mode=%s 不支持（可用：normal/loop/reciprocate 或 1/2/3）" % raw
    )


def _action_set_config(doc, args):
    """修改已有运动算例的时长 / 帧率 / 播放模式（normal|loop|reciprocate），并回读校验。"""
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    duration = None
    for key in ("duration", "duration_seconds", "seconds"):
        if args.get(key) is not None:
            duration = _safe_float(args.get(key), -1.0)
            break
    frame_rate = None
    for key in ("frame_rate", "fps", "frames_per_second"):
        if args.get(key) is not None:
            frame_rate = _safe_float(args.get(key), -1.0)
            break
    play_mode = _parse_play_mode(args)
    new_name = args.get("new_name", args.get("rename_to"))
    new_name = str(new_name).strip() if new_name is not None else ""
    if duration is None and frame_rate is None and play_mode is None and not new_name:
        raise sw_com.SwError(
            "BAD_REQUEST：set_config 至少需要 duration / frame_rate / play_mode（或 loop）/ new_name 之一"
        )
    if duration is not None and duration <= 0:
        raise sw_com.SwError("BAD_REQUEST：duration 必须大于 0 秒，当前 %s" % args.get("duration", args.get("duration_seconds")))
    if frame_rate is not None:
        if frame_rate < 1 or frame_rate > 10000:
            raise sw_com.SwError("BAD_REQUEST：frame_rate 需在 1~10000 fps，当前 %s" % frame_rate)
        frame_rate = int(round(frame_rate))

    _activate(study)
    if bool(_invoke(study, "IsPlaying")):
        _trigger(study, "Stop")
        time.sleep(0.05)
    before = _summary(study)
    study_type = _safe_int(before.get("studyType"), _safe_int(_invoke(study, "StudyType"), 1))
    is_motion_analysis = study_type == STUDY_TYPE_MOTION_ANALYSIS
    applied = {}
    warnings = []
    frame_rate_ignored = False
    frame_rate_to_apply = frame_rate
    if frame_rate is not None and is_motion_analysis:
        frame_rate_ignored = True
        frame_rate_to_apply = None
        warnings.append(
            "Motion Analysis 下 SetFrameRate 不可用，已忽略 frame_rate=%s；"
            "请用 results/capture_frames 的 times/fps 采样网格控制输出帧率"
            % frame_rate
        )

    if duration is not None:
        raw = _invoke(study, "SetDuration", float(duration))
        if raw is False:
            raise sw_com.SwError("SET_CONFIG_FAILED：SetDuration(%s) 返回 False" % duration)
        applied["durationSeconds"] = round(float(duration), 4)
        current_time = _safe_float(_invoke(study, "GetTime"), 0.0)
        if current_time > duration + 1e-6:
            _invoke(study, "SetTime", 0.0)

    if frame_rate_to_apply is not None:
        props = _invoke(study, "GetProperties", _safe_int(_invoke(study, "StudyType"), 1))
        if props is None:
            raise sw_com.SwError("SET_CONFIG_FAILED：GetProperties 返回空，无法设置帧率")
        raw = _invoke(props, "SetFrameRate", int(frame_rate_to_apply))
        if raw is False:
            raise sw_com.SwError("SET_CONFIG_FAILED：SetFrameRate(%s) 返回 False" % frame_rate_to_apply)
        applied["frameRate"] = frame_rate_to_apply

    if play_mode is not None:
        try:
            study.PlayMode = int(play_mode)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("SET_CONFIG_FAILED：写入 PlayMode=%s 失败（%s）" % (play_mode, exc))
        applied["playMode"] = int(play_mode)
        applied["playModeName"] = _PLAY_MODE_NAMES[play_mode]

    if new_name:
        old_name = str(_invoke(study, "Name") or before.get("name") or "")
        if new_name in names and new_name != old_name:
            raise sw_com.SwError("STUDY_EXISTS：算例 %s 已存在" % new_name)
        if new_name != old_name:
            try:
                study.Name = new_name
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError("SET_CONFIG_FAILED：重命名算例失败（%s）" % exc)
            names = _study_names(mgr)
            if new_name not in names:
                raise sw_com.SwError(
                    "SET_CONFIG_FAILED：重命名后算例列表未出现 %s（%s）" % (new_name, names)
                )
            applied["name"] = new_name
            applied["previousName"] = old_name

    time.sleep(0.03)
    after = _summary(study)
    mismatches = []
    if duration is not None and abs(_safe_float(after.get("durationSeconds"), -1.0) - duration) > 0.002:
        mismatches.append("durationSeconds 期望 %s 实际 %s" % (round(duration, 4), after.get("durationSeconds")))
    if frame_rate_to_apply is not None and _safe_int(after.get("frameRate"), -1) != int(frame_rate_to_apply):
        mismatches.append("frameRate 期望 %s 实际 %s" % (frame_rate_to_apply, after.get("frameRate")))
    if play_mode is not None and _safe_int(after.get("playMode"), -1) != int(play_mode):
        mismatches.append("playMode 期望 %s 实际 %s" % (play_mode, after.get("playMode")))
    if new_name and str(after.get("name") or "") != new_name:
        mismatches.append("name 期望 %s 实际 %s" % (new_name, after.get("name")))
    if mismatches:
        raise sw_com.SwError("SET_CONFIG_FAILED：回读校验不一致（%s）" % "；".join(mismatches))
    out = {
        "action": "set_config",
        "changed": bool(applied),
        "applied": applied,
        "before": {
            k: before.get(k)
            for k in ("name", "durationSeconds", "frameRate", "playMode", "playModeName", "time", "resultsOutOfDate")
        },
        "study": after,
        "availableStudies": names,
    }
    if frame_rate_ignored:
        out["frameRateIgnored"] = True
        out["requestedFrameRate"] = frame_rate
        out["warnings"] = warnings
        out["sampleGridNote"] = (
            "Motion Analysis 不改变算例 frame_rate；请在 results/capture_frames 传 times 或 fps，"
            "按采样网格读取/回放"
        )
    return out


def _component_arg(args, keys, label):
    for key in keys:
        value = args.get(key)
        if value:
            return value
    raise sw_com.SwError("BAD_REQUEST：缺少 %s（可用参数：%s）" % (label, " / ".join(keys)))


def _action_rotary_motor(doc, args):
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    rotor_name = _component_arg(args, ("rotor_component", "rotor", "rotor_name", "moving_component"), "rotor_component")
    rotor_comp, rotor_full = _resolve_component(doc, rotor_name, "rotor_component")

    # 旋转马达的方向参考、旋转位置和承载面都取转子自身的圆柱面；SW 的
    # Motor 属性管理器也是这样选的。旧口径把机架件表面当方向参考/相对件，
    # 实测会出现“只动一帧/锁死”或运动学不生效，因此这里不再用 shaft_face。
    rotor_spec = args.get("rotor_face")
    rotor_radius = args.get("rotor_radius_mm", args.get("rotor_radius"))
    if rotor_spec is None and rotor_radius is None:
        rotor_spec = {"kind": "cylinder", "pick": "max_radius"}
    rotor_face, rotor_geo = _face_from_args(
        rotor_comp, rotor_spec, rotor_radius,
        default_kind="cylinder", label="转子圆柱面",
    )
    direction_ref = rotor_face
    load_ref = rotor_face
    location_ref = rotor_face

    # 可选固定/参考件：仅作为相对参考件，不要求它的面参与马达定义。
    relative_comp = None
    relative_full = None
    rel_name = args.get("relative_component") or args.get("shaft_component") or args.get("base_component")
    if rel_name:
        try:
            relative_comp, relative_full = _resolve_component(doc, rel_name, "relative_component")
        except sw_com.SwError:
            if args.get("relative_component"):
                raise
            # 旧调用传了 shaft_component 但该件不存在时，不阻断转子自参考马达。
            relative_comp = None

    profile = _normalize_motor_profile(args, angular=True)
    drive = _normalize_motor_drive(args, angular=True, study=study, profile=profile)
    drive_mode = drive["mode"]
    rpm = _safe_float(args.get("rpm", args.get("speed", 60.0)), 60.0)
    # SW2025 SP5.0 实机：ConstantSpeedMotor 写入值按 rad/s 生效（传 30 时实测
    # 太阳轮 0.25s 转 429.7° = 30 rad/s；传 π 时 0.25s 转 45° = 30 rpm）。
    # 文档标称 RPM 与本机 API 行为不一致，这里按 rpm -> rad/s 换算后写入。
    speed_rad_s = rpm * math.pi / 30.0
    if profile is not None or drive_mode != "constant":
        rpm = 0.0
        speed_rad_s = 0.0
    reverse = bool(args.get("reverse", False))
    motor_name = args.get("motor_name") or args.get("feature_name") or args.get("name")
    created = _create_motor(study, ROTARY_MOTOR, direction_ref, relative_comp, load_ref,
                            speed_rad_s, reverse, motor_name, location_ref=location_ref,
                            profile=profile, drive=drive)
    time.sleep(0.03)
    row = _summary(study)
    out = {
        "action": "rotary_motor",
        "study": row,
        "availableStudies": names,
        "shaftComponent": relative_full,
        "rotorComponent": rotor_full,
        "shaftFace": None,
        "rotorFace": _face_brief(rotor_geo),
        "rpm": round(rpm, 4),
        "speedRadPerSec": round(speed_rad_s, 6),
        **created,
    }
    if drive_mode == "distance":
        out["note"] = (
            "距离旋转马达（DistanceMotor）已写入：displacement_deg 按度输入，内部换算为 rad；"
            "SW2025 实测该 API 位移按 rad 生效（官方帮助写 degrees 与实机不符），"
            "start_time + duration 秒后停住；请用 results/validate 采样复核转角与起点/终点"
        )
    elif drive_mode == "oscillating":
        out["note"] = (
            "振荡旋转马达（OscillatingMotor）已写入：displacement_deg 按度输入、内部换算为 rad，"
            "frequency_hz 为 Hz；SW2025 实测波形是 0→位移峰值→0（周期 1/f），不是 ± 对称正弦；"
            "该 API 无相位参数，非零 phase_shift_deg 会被拒绝；请用 results/validate 采样复核"
        )
    elif profile is not None:
        out["suggestedDurationSeconds"] = profile["timeRangeSeconds"][1]
        out["note"] = (
            "插值旋转马达（InterpolatedMotor + LoadSplineData）已写入；CSV 两列为 时间(s)+角度(rad)，"
            "profile_points 默认 deg、profile_csv 默认 rad，内部换算为 rad；"
            "可用分段反向的角度曲线实现换向棱错开，再 set_config 设置 duration 后 calculate，"
            "并用 results/validate 多组件采样复核"
        )
    else:
        out["note"] = (
            "旋转马达特征创建路径已实机验证；rpm 会换算为 rad/s 写入 ConstantSpeedMotor，"
            "请用 results/validate 采样复核转向与角度"
        )
    return out


def _arg_present(args, keys):
    return any(key in args and args.get(key) is not None for key in keys)


def _drive_mode_from_motion_type(motion_type):
    return {
        0: "constant",
        1: "distance",
        2: "oscillating",
        3: "function",
        4: "interpolated",
    }.get(int(motion_type), "unknown")


def _action_set_motor(doc, args):
    """修改已有马达的方向、转速或距离/振荡驱动参数，并回读校验。

    实机路径：IMotionFeature.GetDefinition -> 改 ReverseDirection / 重调
    ConstantSpeedMotor/DistanceMotor/OscillatingMotor -> IFeature.ModifyDefinition。
    距离/振荡参数经 SW2025 定义对象不能可靠回读，因此更新时必须显式重传该模式的
    完整参数（distance: 位移 + start_time + move_duration；oscillating: 位移 + frequency_hz），
    否则无法保证未传字段保留旧值；reverse/new_name 仍可单独修改。
    """
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    if bool(_invoke(study, "IsPlaying")):
        _trigger(study, "Stop")
        time.sleep(0.05)
    reset_time = bool(args.get("reset_time", True))
    if reset_time:
        # 必须在 ModifyDefinition 之前归零：实机在非零时刻改写马达定义后，
        # 后续 results 的 SetTime 采样会出现时间偏移（0.25s 采到 0.05s 位姿）。
        _invoke(study, "SetTime", 0.0)
        time.sleep(0.03)

    wanted = args.get("motor_name") or args.get("feature_name") or args.get("name")
    wanted = str(wanted).strip() if wanted else ""
    infos = []
    raw_features = _invoke(study, "GetMotionFeatures")
    for feature in _as_list(raw_features):
        if feature is None:
            continue
        name = ""
        try:
            name = str(_invoke(feature, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        type_name = ""
        for getter in ("GetTypeName2", "GetTypeName"):
            try:
                got = _invoke(feature, getter)
                if got:
                    type_name = str(got)
                    break
            except Exception:  # noqa: BLE001
                continue
        infos.append({"feature": feature, "name": name, "typeName": type_name})
    motors = [i for i in infos if "motor" in (i["typeName"] + " " + i["name"]).lower()]
    if not motors:
        motors = infos
    if wanted:
        target = next((i for i in motors if i["name"] == wanted), None)
        if target is None:
            raise sw_com.SwError(
                "MOTOR_NOT_FOUND：算例 %s 找不到马达 %s（现有：%s）"
                % (args.get("study") or "", wanted, ", ".join(i["name"] for i in motors) or "无")
            )
    elif len(motors) == 1:
        target = motors[0]
    elif not motors:
        raise sw_com.SwError("MOTOR_NOT_FOUND：算例 %s 没有可修改的马达特征" % (args.get("study") or ""))
    else:
        raise sw_com.SwError(
            "MOTOR_NAME_REQUIRED：算例有多个马达（%s），请用 motor_name 指定"
            % ", ".join(i["name"] for i in motors)
        )

    feature = target["feature"]
    old_name = target["name"]
    type_name = target["typeName"]
    md = _invoke(feature, "GetDefinition")
    if md is None:
        raise sw_com.SwError("MOTOR_UPDATE_FAILED：%s.GetDefinition 返回空" % old_name)
    before_velocity = _safe_float(_invoke(md, "Velocity"), 0.0)
    before_motion_type = _safe_int(_invoke(md, "MotionType"), 0)
    before_drive_type = _safe_int(_invoke(md, "DriveType"), -1)
    before_reverse = bool(_invoke(md, "ReverseDirection"))
    before_mode = _drive_mode_from_motion_type(before_motion_type)
    lower_type = type_name.lower()

    reverse_in = args.get("reverse")
    rpm_in = args.get("rpm")
    velocity_in = args.get("velocity")
    new_name = args.get("new_name", args.get("rename_to"))
    new_name = str(new_name).strip() if new_name is not None else ""

    raw_mode, _mode_key = _first_arg_value(args, ("motion_mode", "mode", "motor_mode"))
    requested_mode = None
    if raw_mode is not None:
        mode_text = str(raw_mode).strip().lower().replace("-", "_").replace(" ", "_")
        if mode_text not in _MOTOR_MODE_ALIASES:
            raise sw_com.SwError(
                "BAD_REQUEST：motion_mode=%s 不支持（可用 constant / distance / oscillating / interpolated）"
                % raw_mode
            )
        requested_mode = _MOTOR_MODE_ALIASES[mode_text]

    rotary_disp_keys = ("displacement_rad", "displacement_deg", "angle_deg", "distance_deg", "displacement", "distance")
    linear_disp_keys = ("displacement_m", "displacement_mm", "distance_mm", "displacement", "distance")
    start_keys = ("start_time", "start_time_seconds", "start_s", "start")
    duration_keys = (
        "move_duration", "move_duration_seconds", "motor_duration",
        "duration_time", "run_duration", "duration_seconds", "duration",
    )
    freq_keys = ("frequency_hz", "frequency", "freq")
    phase_keys = ("phase_shift_deg", "phase_shift", "phase")
    profile_keys = ("profile_csv", "profile_points", "profile_units", "profile_csv_units", "drive_type", "interpolation")

    explicit_rot = _arg_present(args, rotary_disp_keys) or rpm_in is not None
    explicit_lin = _arg_present(args, linear_disp_keys) or velocity_in is not None
    if "linear" in lower_type:
        is_rotary = False
    elif "rotational" in lower_type or "rotary" in lower_type:
        is_rotary = True
    elif explicit_rot and not explicit_lin:
        is_rotary = True
    elif explicit_lin and not explicit_rot:
        is_rotary = False
    else:
        is_rotary = bool(rpm_in is not None and "linear" not in lower_type)

    profile_args_given = _arg_present(args, profile_keys)
    if requested_mode == "interpolated" or profile_args_given:
        raise sw_com.SwError(
            "UNSUPPORTED_OPTION：set_motor 不支持修改或切换到 profile/interpolated 插值驱动；"
            "请用 rotary_motor/linear_motor 重新创建，或只用 reverse/new_name 修改已有插值马达"
        )

    all_drive_param_keys = (
        set(rotary_disp_keys) | set(linear_disp_keys) | set(start_keys) | set(duration_keys)
        | set(freq_keys) | set(phase_keys)
    )
    drive_params_given = any(
        key in args and args.get(key) is not None for key in all_drive_param_keys
    )
    target_velocity = None
    rpm_val = None
    drive_update_needed = False
    target_mode = requested_mode

    if requested_mode is None:
        if drive_params_given:
            if before_mode in ("distance", "oscillating"):
                target_mode = before_mode
            else:
                raise sw_com.SwError(
                    "BAD_REQUEST：当前马达是 %s（MotionType=%d），修改位移/时间/频率参数时"
                    "请显式传 motion_mode=distance 或 oscillating"
                    % (before_mode, before_motion_type)
                )
        elif rpm_in is not None or velocity_in is not None:
            if before_mode in ("distance", "oscillating"):
                raise sw_com.SwError(
                    "MOTOR_MODE_UNSUPPORTED：马达 %s 是%s（MotionType=%d）；"
                    "set_motor 支持修改其位移/时间/频率参数，若要改回恒速请显式传 motion_mode=constant 并提供 rpm/velocity"
                    % (old_name, "距离马达" if before_mode == "distance" else "振荡马达", before_motion_type)
                )
            target_mode = "constant"

    if target_mode in ("distance", "oscillating"):
        if rpm_in is not None or velocity_in is not None:
            raise sw_com.SwError(
                "BAD_REQUEST：%s 模式不接受 rpm/velocity；若要切换为恒速请传 motion_mode=constant"
                % target_mode
            )
        if target_mode == "distance" and (_arg_present(args, freq_keys) or _arg_present(args, phase_keys)):
            raise sw_com.SwError("BAD_REQUEST：distance 模式不接受 frequency_hz/phase_shift_deg")
        if target_mode == "oscillating" and (_arg_present(args, start_keys) or _arg_present(args, duration_keys)):
            raise sw_com.SwError("BAD_REQUEST：oscillating 模式不接受 start_time/move_duration")
        if drive_params_given or before_mode != target_mode:
            drive_update_needed = True
    elif target_mode == "constant":
        if drive_params_given:
            raise sw_com.SwError(
                "BAD_REQUEST：constant 模式不接受 displacement_*/start_time/move_duration/frequency_hz/phase_shift_deg"
            )
        if rpm_in is not None and velocity_in is not None:
            raise sw_com.SwError("BAD_REQUEST：rpm 与 velocity 二选一，不能同时传")
        if before_mode != "constant" or rpm_in is not None or velocity_in is not None:
            drive_update_needed = True
        if before_mode != "constant" and rpm_in is None and velocity_in is None:
            raise sw_com.SwError(
                "BAD_REQUEST：切换为 constant 模式需要提供 rpm（旋转）或 velocity（线性）"
            )

    if rpm_in is not None and velocity_in is not None:
        raise sw_com.SwError("BAD_REQUEST：rpm 与 velocity 二选一，不能同时传")
    if rpm_in is not None:
        if not is_rotary:
            raise sw_com.SwError("MOTOR_TYPE_MISMATCH：%s 不是旋转马达，不能写 rpm" % old_name)
        rpm_val = _safe_float(rpm_in, 0.0)
        if rpm_val <= 0:
            raise sw_com.SwError("BAD_REQUEST：rpm 必须大于 0（换向请用 reverse），当前 %s" % rpm_in)
        target_velocity = rpm_val * math.pi / 30.0
    if velocity_in is not None:
        if is_rotary:
            raise sw_com.SwError("MOTOR_TYPE_MISMATCH：%s 是旋转马达，请用 rpm 而不是 velocity" % old_name)
        target_velocity = _safe_float(velocity_in, 0.0)

    drive = None
    if drive_update_needed and target_mode in ("distance", "oscillating"):
        disp_keys = rotary_disp_keys if is_rotary else linear_disp_keys
        disp_label = (
            "displacement_deg/displacement_rad" if is_rotary else "displacement_mm/displacement_m"
        )
        if not _arg_present(args, disp_keys):
            raise sw_com.SwError(
                "BAD_REQUEST：修改 %s 马达需要显式提供 %s；SW2025 定义对象不能可靠回读已有位移，"
                "不能静默保留旧位移" % (target_mode, disp_label)
            )
        if target_mode == "distance":
            if not _arg_present(args, start_keys):
                raise sw_com.SwError(
                    "BAD_REQUEST：修改 distance 马达需要显式提供 start_time（秒）；"
                    "SW2025 定义对象不能可靠回读已有起始时间"
                )
            if not _arg_present(args, duration_keys):
                raise sw_com.SwError(
                    "BAD_REQUEST：修改 distance 马达需要显式提供 move_duration（秒）；"
                    "SW2025 定义对象不能可靠回读已有持续时长"
                )
        else:
            if not _arg_present(args, freq_keys):
                raise sw_com.SwError(
                    "BAD_REQUEST：修改 oscillating 马达需要显式提供 frequency_hz；"
                    "SW2025 定义对象不能可靠回读已有频率"
                )
        drive_args = dict(args)
        drive_args["motion_mode"] = target_mode
        drive = _normalize_motor_drive(drive_args, angular=is_rotary, study=study, profile=None)

    if reverse_in is None and rpm_in is None and velocity_in is None and not new_name and not drive_update_needed:
        raise sw_com.SwError(
            "BAD_REQUEST：set_motor 至少需要 reverse / new_name / motion_mode+位移时间频率参数 / rpm / velocity 之一"
        )
    if new_name and new_name != old_name:
        existing = [i["name"] for i in infos]
        if new_name in existing:
            raise sw_com.SwError("MOTOR_NAME_EXISTS：马达名称 %s 已存在" % new_name)

    drive_result_fields = None
    native_method = None
    if drive_update_needed and target_mode == "constant" and target_velocity is not None:
        _invoke(md, "ConstantSpeedMotor", float(target_velocity))
        native_method = "ConstantSpeedMotor"
    elif drive_update_needed and target_mode == "distance":
        member = getattr(md, "DistanceMotor", None)
        if not callable(member):
            raise sw_com.SwError("MOTOR_MODE_FAILED：ISimulationMotorFeatureData.DistanceMotor 不可调用")
        member(float(drive["apiDisplacement"]), float(drive["startTime"]), float(drive["duration"]))
        drive_result_fields = dict(drive.get("resultFields") or {})
        native_method = "DistanceMotor"
    elif drive_update_needed and target_mode == "oscillating":
        member = getattr(md, "OscillatingMotor", None)
        if not callable(member):
            raise sw_com.SwError("MOTOR_MODE_FAILED：ISimulationMotorFeatureData.OscillatingMotor 不可调用")
        member(float(drive["apiDisplacement"]), float(drive["frequency"]))
        drive_result_fields = dict(drive.get("resultFields") or {})
        native_method = "OscillatingMotor"

    if reverse_in is not None:
        md.ReverseDirection = bool(reverse_in)
    elif native_method is not None and before_reverse:
        # 重写驱动方法后显式保留原反向标记，避免某些版本重置方向。
        md.ReverseDirection = True

    changed_fields = []
    if reverse_in is not None:
        changed_fields.append("reverse")
    if target_velocity is not None:
        if before_mode != "constant":
            changed_fields.append("drive")
        changed_fields.append("velocity")
    if drive_result_fields is not None and "drive" not in changed_fields:
        changed_fields.append("drive")

    modify_result = None
    if reverse_in is not None or native_method is not None:
        try:
            modify_result = _invoke(feature, "ModifyDefinition", md, doc, sw_com.empty_dispatch())
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("MOTOR_UPDATE_FAILED：ModifyDefinition 失败（%s: %s）" % (type(exc).__name__, exc))
        if modify_result is False:
            raise sw_com.SwError("MOTOR_UPDATE_FAILED：ModifyDefinition 返回 False")

    if new_name and new_name != old_name:
        try:
            feature.Name = new_name
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("MOTOR_UPDATE_FAILED：马达改名失败（%s）" % exc)
        changed_fields.append("name")

    time.sleep(0.05)
    fresh_infos = []
    for item in _as_list(_invoke(study, "GetMotionFeatures")):
        if item is None:
            continue
        nm = ""
        try:
            nm = str(_invoke(item, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        fresh_infos.append((item, nm))
    final_name = new_name or old_name
    fresh = next((item for item, nm in fresh_infos if nm == final_name), None)
    if fresh is None and not new_name and len(fresh_infos) == 1:
        fresh = fresh_infos[0][0]
        final_name = fresh_infos[0][1]
    if fresh is None:
        raise sw_com.SwError("MOTOR_UPDATE_FAILED：修改后找不到马达 %s" % final_name)
    md2 = _invoke(fresh, "GetDefinition")
    if md2 is None:
        raise sw_com.SwError("MOTOR_UPDATE_FAILED：修改后 GetDefinition 返回空")
    after_reverse = bool(_invoke(md2, "ReverseDirection"))
    after_velocity = _safe_float(_invoke(md2, "Velocity"), 0.0)
    after_motion_type = _safe_int(_invoke(md2, "MotionType"), -1)
    after_drive_type = _safe_int(_invoke(md2, "DriveType"), -1)
    after_mode = _drive_mode_from_motion_type(after_motion_type)
    mismatches = []
    if reverse_in is not None and after_reverse != bool(reverse_in):
        mismatches.append("reverse 期望 %s 实际 %s" % (bool(reverse_in), after_reverse))
    if target_velocity is not None and abs(after_velocity - float(target_velocity)) > 1e-3:
        mismatches.append("velocity 期望 %s 实际 %s" % (round(float(target_velocity), 6), round(after_velocity, 6)))
    if target_mode is not None:
        expected_motion_type = {"constant": 0, "distance": 1, "oscillating": 2}.get(target_mode)
        if expected_motion_type is not None and after_motion_type != expected_motion_type:
            mismatches.append("motionType 期望 %d 实际 %d" % (expected_motion_type, after_motion_type))
        if target_mode in ("distance", "oscillating") and drive_update_needed and after_drive_type != 0:
            mismatches.append("driveType 期望 0（displacement）实际 %d" % after_drive_type)
    if mismatches:
        raise sw_com.SwError("MOTOR_UPDATE_FAILED：写后回读不一致（%s）" % "；".join(mismatches))

    time_after = _safe_float(_invoke(study, "GetTime"), -1.0)
    before = {
        "reverse": before_reverse,
        "velocity": round(before_velocity, 6),
        "motionType": before_motion_type,
        "motionTypeName": _MOTION_TYPE_NAMES.get(before_motion_type),
        "driveMode": before_mode,
        "driveType": before_drive_type,
        "driveTypeName": _DRIVE_TYPE_NAMES.get(before_drive_type),
    }
    after = {
        "reverse": after_reverse,
        "velocity": round(after_velocity, 6),
        "motionType": after_motion_type,
        "motionTypeName": _MOTION_TYPE_NAMES.get(after_motion_type),
        "driveMode": after_mode,
        "driveType": after_drive_type,
        "driveTypeName": _DRIVE_TYPE_NAMES.get(after_drive_type),
    }
    if is_rotary:
        before["rpm"] = round(before_velocity * 30.0 / math.pi, 4)
        after["rpm"] = round(after_velocity * 30.0 / math.pi, 4)
    if drive_result_fields:
        after.update(drive_result_fields)
    row = _summary(study)
    out = {
        "action": "set_motor",
        "changed": bool(changed_fields),
        "fieldsChanged": changed_fields,
        "motorName": str(final_name),
        "previousName": old_name,
        "motorTypeName": type_name,
        "isRotary": bool(is_rotary),
        "before": before,
        "after": after,
        "reverse": after_reverse,
        "velocity": round(after_velocity, 4),
        "previousDriveMode": before_mode,
        "driveMode": after_mode,
        "motionType": after_motion_type,
        "motionTypeName": _MOTION_TYPE_NAMES.get(after_motion_type),
        "driveType": after_drive_type,
        "driveTypeName": _DRIVE_TYPE_NAMES.get(after_drive_type),
        "nativeMethod": native_method,
        "modifyDefinitionResult": modify_result,
        "timeAfter": round(time_after, 4) if time_after >= 0 else None,
        "study": row,
        "availableStudies": names,
    }
    if drive_result_fields:
        out.update(drive_result_fields)
        out["driveParamReadbackSupported"] = False
        out["driveParamReadbackNote"] = (
            "SW2025 马达定义对象只可靠回读 MotionType/DriveType/ReverseDirection 等；"
            "位移、start_time、move_duration、frequency_hz 无可靠 getter，"
            "本次写后回读已校验模式/类型/反向，数值请 calculate 后用 results 采样验证"
        )
    if target_velocity is not None:
        out["speedRadPerSec"] = round(after_velocity, 6)
    if rpm_val is not None:
        out["rpm"] = round(rpm_val, 4)
    if native_method in ("DistanceMotor", "OscillatingMotor"):
        out["note"] = (
            "已通过 IFeature.ModifyDefinition(md, doc, None) 重写马达驱动并回读 MotionType/DriveType/反向；"
            "距离/振荡的位移、时间或频率数值无法从定义对象可靠回读，请 calculate 后用 results 采样复核"
        )
    elif native_method == "ConstantSpeedMotor" and before_mode != "constant":
        out["note"] = (
            "已切换为恒速马达并回读 MotionType/Velocity/反向；请 calculate 后用 results 复核运动"
        )
    else:
        out["note"] = (
            "已通过 IFeature.ModifyDefinition(md, doc, None) 写回并回读；若修改了方向/转速，"
            "请在 t=0 保存后再 calculate，计算后停在中途姿态直接保存会触发 SAVE_STATE_CHANGED；"
            "排查转向请用 results 的 rotationVectorDeg（绕 +Z 顺时针为 Z 分量为负）"
        )
    return out


def _action_linear_motor(doc, args):
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    moving_name = _component_arg(
        args, ("moving_component", "component", "rotor_component", "moving", "rotor"), "moving_component"
    )
    direction_name = args.get("direction_component") or args.get("reference_component") or args.get("base_component")
    if not direction_name:
        direction_name = moving_name
    moving_comp, moving_full = _resolve_component(doc, moving_name, "moving_component")
    direction_comp, direction_full = _resolve_component(doc, direction_name, "direction_component")
    direction_spec = args.get("direction_face")
    direction_radius = args.get("direction_radius_mm", args.get("direction_radius"))
    if direction_spec is None and direction_radius is None:
        direction_face, direction_geo = _face_from_args(
            direction_comp, {"kind": "plane", "pick": "max_z"}, None,
            default_kind="plane", label="方向参考面",
        )
    else:
        direction_face, direction_geo = _face_from_args(
            direction_comp, direction_spec, direction_radius,
            default_kind="plane", label="方向参考面",
        )
    load_spec = args.get("load_face", args.get("moving_face"))
    load_radius = args.get("load_radius_mm", args.get("moving_radius_mm", args.get("rotor_radius_mm")))
    if load_spec is None and load_radius is None:
        load_spec = {"kind": "cylinder", "pick": "max_radius"}
    load_face, load_geo = _face_from_args(
        moving_comp, load_spec, load_radius,
        default_kind="cylinder", label="运动件载荷面",
    )
    direction_ref = _corresponding(direction_comp, direction_face, "方向参考面")
    load_ref = _corresponding(moving_comp, load_face, "运动件载荷面")
    profile = _normalize_motor_profile(args)
    drive = _normalize_motor_drive(args, angular=False, study=study, profile=profile)
    drive_mode = drive["mode"]
    velocity = 0.0 if profile is not None or drive_mode != "constant" else _safe_float(
        args.get("velocity", args.get("speed", 10.0)), 10.0
    )
    reverse = bool(args.get("reverse", False))
    motor_name = args.get("motor_name") or args.get("feature_name") or args.get("name")
    relative_comp = direction_comp
    if args.get("relative_component"):
        relative_comp, _ = _resolve_component(doc, args.get("relative_component"), "relative_component")
    created = _create_motor(
        study, LINEAR_MOTOR, direction_ref, relative_comp, load_ref,
        velocity, reverse, motor_name, profile=profile, drive=drive,
    )
    time.sleep(0.03)
    row = _summary(study)
    out = {
        "action": "linear_motor",
        "study": row,
        "availableStudies": names,
        "directionComponent": direction_full,
        "movingComponent": moving_full,
        "directionFace": _face_brief(direction_geo),
        "loadFace": _face_brief(load_geo),
        "velocity": round(velocity, 4),
        **created,
    }
    if direction_full != moving_full:
        direction_faces = _component_face_count(direction_comp)
        moving_faces = _component_face_count(moving_comp)
        if direction_faces is not None:
            out["directionFaceCount"] = direction_faces
        if moving_faces is not None:
            out["movingFaceCount"] = moving_faces
        if direction_faces is not None and moving_faces is not None and direction_faces > max(200, moving_faces * 2):
            out["performanceHint"] = (
                "direction_component=%s 面数 %d，远高于 moving_component=%s 的 %d 面；"
                "高面数件做方向参考面匹配可能极慢/卡住，建议把低面数运动件自身端面作为 direction_component，"
                "高面数件放到 relative_component"
                % (direction_full, direction_faces, moving_full, moving_faces)
            )
    if drive_mode == "distance":
        out["note"] = (
            "距离线性马达（DistanceMotor）已写入：displacement_mm 按 mm 输入，内部换算为 m；"
            "SW2025 实测该 API 位移按 m 生效（传 0.05 走 50 mm），start_time + duration 秒后停住；"
            "请用 results/validate 采样复核位移与终点"
        )
    elif drive_mode == "oscillating":
        out["note"] = (
            "振荡线性马达（OscillatingMotor）已写入：displacement_mm 按 mm 输入、内部换算为 m，"
            "frequency_hz 为 Hz；SW2025 实测波形是 0→位移峰值→0（周期 1/f），不是 ± 对称正弦；"
            "该 API 无相位参数，非零 phase_shift_deg 会被拒绝；请用 results/validate 采样复核"
        )
    elif profile is not None:
        out["suggestedDurationSeconds"] = profile["timeRangeSeconds"][1]
        out["note"] = (
            "插值线性马达（LoadSplineData）已写入；CSV 两列为 时间(s)+位移(m)，"
            "drive_type 默认 displacement、interpolation 默认 akima；请用 set_config 设置 duration 后 calculate，"
            "再用 results/validate 的多组件采样复核"
        )
    else:
        out["note"] = (
            "线性马达特征创建路径已实机验证；direction_component/relative_component 需给独立固定基准件"
            "（同一运动件自相对会零位移）；SW2025 实测 velocity=10 对应 10000 mm/s（内部按 m/s 计），"
            "建议用 results/validate 采样复核"
        )
    return out


def _action_calculate(doc, args):
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    _stop(study)
    started = time.perf_counter()
    raw = _trigger(study, "Calculate")
    elapsed = time.perf_counter() - started
    calculated = True if raw is None else bool(raw)
    if not calculated:
        raise sw_com.SwError("CALCULATE_FAILED：Motion Study Calculate 返回 False")
    play = bool(args.get("play", False))
    wait = bool(args.get("wait", True)) and not play
    wait_timeout = _safe_float(args.get("wait_timeout", args.get("calc_timeout", 300.0)), 300.0)
    wait_started = time.perf_counter()
    playing = bool(_invoke(study, "IsPlaying"))
    while wait and playing and (time.perf_counter() - wait_started) < wait_timeout:
        time.sleep(0.2)
        playing = bool(_invoke(study, "IsPlaying"))
    wait_elapsed = time.perf_counter() - wait_started
    if wait and playing:
        raise sw_com.SwError(
            "CALCULATE_TIMEOUT：Calculate 已返回但 IsPlaying 在 %.1fs 后仍为 True，"
            "求解可能仍在后台运行或算例被卡住" % wait_timeout
        )
    motion_reset = None
    if not play:
        if playing:
            _stop(study)
        motion_reset = _reset_to_start(study)
        playing = bool(_invoke(study, "IsPlaying"))
    else:
        time.sleep(0.05)
        playing = bool(_invoke(study, "IsPlaying"))
    row = _summary(study)
    out = {
        "action": "calculate",
        "calculated": calculated,
        "elapsedSeconds": round(elapsed, 3),
        "waitSeconds": round(wait_elapsed, 3) if wait else 0.0,
        "playing": playing,
        "study": row,
        "availableStudies": names,
    }
    if motion_reset is not None:
        out["motionReset"] = motion_reset
    return out


def _component_specs(raw):
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    return [str(item).strip() for item in _as_list(raw) if str(item).strip()]


def _action_results(doc, args):
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    row = _summary(study)
    out = {
        "action": "results",
        "study": row,
        "availableStudies": names,
    }
    if _safe_int(row.get("studyType"), 0) == STUDY_TYPE_MOTION_ANALYSIS:
        out["viewportNote"] = (
            "Motion Analysis 的结果采样通过 SetTime 逐时刻求值，会重置视口为极小端视图；"
            "导出动画请用 capture_frames（按结果矩阵回放并固定相机），不要边 SetTime 边截图"
        )
    comp_spec = args.get("component") or args.get("moving_component") or args.get("rotor_component")
    requested = _component_specs(args.get("components"))
    all_requested = bool(args.get("all_components", False))
    if not comp_spec and not requested and not all_requested:
        return out
    duration = _safe_float(row.get("durationSeconds"), 0.0)
    times = _parse_times(args, duration, [0.0, duration / 2.0, duration])
    include_vectors = bool(args.get("include_vectors", False))
    include_matrix = bool(args.get("include_matrix", False))
    if all_requested or requested:
        comps = []
        if all_requested:
            comps = [(comp, _asm._comp_name(comp)) for comp in _asm._components(doc, top_only=True)]
        else:
            for index, name in enumerate(requested):
                comp, full_name = _resolve_component(doc, name, "components[%d]" % index)
                comps.append((comp, full_name))
        if not comps:
            raise sw_com.SwError("BAD_REQUEST：没有可采样的顶层组件")
        evidence_list = _sample_components(
            study, comps, times, include_matrix=include_matrix,
        )
        out["study"] = _summary(study)
        out["component"] = comps[0][1] if len(comps) == 1 else None
        out["componentsEvidence"] = evidence_list
        out["evidence"] = {
            "mode": "multi",
            "componentCount": len(evidence_list),
            "movedComponents": [item["component"] for item in evidence_list if item.get("moved")],
            "stationaryComponents": [item["component"] for item in evidence_list if not item.get("moved")],
            "maxRotationDeg": max([float(item.get("maxRotationDeg") or 0.0) for item in evidence_list] or [0.0]),
            "maxTranslationMm": max([float(item.get("maxTranslationMm") or 0.0) for item in evidence_list] or [0.0]),
            "moved": any(bool(item.get("moved")) for item in evidence_list),
        }
        if include_vectors:
            out["vectorNote"] = (
                "多组件采样只回 Transform2；本机 SW2025 SP5.0 实测 GetAngularVelocity/GetEulerAngles "
                "等 API 向量常返回 (0,0,0)"
            )
        return out
    comp, comp_full = _resolve_component(doc, comp_spec, "component")
    evidence = _sample_motion(
        study, comp, times,
        include_vectors=include_vectors,
        include_matrix=include_matrix,
    )
    out["study"] = _summary(study)
    out["component"] = comp_full
    out["evidence"] = evidence
    if include_vectors:
        out["vectorNote"] = "本机 SW2025 SP5.0 实测 GetAngularVelocity/GetEulerAngles 等 API 向量常返回 (0,0,0)；运动证据以 Transform2 采样为准"
    return out


def _action_validate(doc, args):
    mgr = _manager(doc)
    names = _study_names(mgr)
    wanted = args.get("study") or args.get("study_name")
    wanted = str(wanted) if wanted else None
    min_duration = _safe_float(
        args.get("min_duration_seconds", args.get("min_duration", 0.001)), 0.001
    )
    min_motors = _safe_int(
        args.get("min_motors", args.get("min_motor_count", args.get("minimum_motor_count", 1))), 1
    )
    expected_type = args.get("expected_study_type", args.get("expected_type"))
    require_results = bool(args.get("require_results", True))
    require_motion = bool(args.get("require_motion", False))
    checks = []
    issues = []

    def check(cid, passed, fail_message, success_message, study_name=None):
        item = {
            "id": cid,
            "passed": bool(passed),
            "message": success_message if passed else fail_message,
        }
        if study_name:
            item["study"] = study_name
        checks.append(item)
        if not passed:
            issues.append(fail_message)

    target = None
    if wanted:
        if wanted in names:
            target = _study_by_name(mgr, wanted)
    else:
        for nm in names:
            try:
                st = _study_by_name(mgr, nm)
                if bool(_invoke(st, "IsActive")):
                    target = st
                    break
            except Exception:  # noqa: BLE001
                continue
        if target is None and len(names) == 1:
            target = _study_by_name(mgr, names[0])

    check(
        "study-present",
        target is not None,
        "未找到可用 Motion Study: %s" % (wanted or "（需指定 study，或保持恰有一个/活动的算例）"),
        "已找到 Motion Study: %s" % (wanted or (names[0] if names else "")),
    )
    check(
        "type-library",
        bool(_TLB.get("path")),
        "未确认 swmotionstudy.tlb，Motion 结果读取可能不完整（%s）" % (_TLB.get("error") or "unknown"),
        "已确认 swmotionstudy.tlb: %s" % _TLB.get("path"),
    )
    evidence = None
    components_evidence = None
    summary = None
    moving_specs = _component_specs(args.get("moving_components"))
    stationary_specs = _component_specs(args.get("stationary_components"))
    requested_specs = _component_specs(args.get("components"))
    all_components = bool(args.get("all_components", False))
    motion_reset = None
    if target is not None:
        try:
            _activate(target)
        except Exception:  # noqa: BLE001
            pass
        # 计算/验证完成后停在 t=0，避免中途姿态被 save 当作未保存改动
        motion_reset = _reset_to_start(target)
        summary = _summary(target)
        sname = str(summary.get("name") or wanted or "")
        duration = _safe_float(summary.get("durationSeconds"), 0.0)
        motor_count = _safe_int(summary.get("motorCount"), 0)
        check(
            "duration",
            duration >= min_duration,
            "%s 时长 %gs 小于要求 %gs" % (sname, duration, min_duration),
            "%s 时长 %gs 满足要求" % (sname, duration),
            sname,
        )
        check(
            "motor-count",
            motor_count >= min_motors,
            "%s 马达数量 %d 小于要求 %d" % (sname, motor_count, min_motors),
            "%s 检测到 %d 个马达特征" % (sname, motor_count),
            sname,
        )
        if expected_type is not None:
            actual_type = _safe_int(summary.get("studyType"), 0)
            check(
                "study-type",
                actual_type == _safe_int(expected_type, -1),
                "%s StudyType=%d，期望 %s" % (sname, actual_type, expected_type),
                "%s StudyType=%d 符合要求" % (sname, actual_type),
                sname,
            )
        if require_results:
            available = bool(summary.get("resultsAvailable"))
            check(
                "results-present",
                available,
                "%s 没有可读取的计算结果" % sname,
                "%s 计算结果可读取" % sname,
                sname,
            )
            check(
                "results-fresh",
                available and summary.get("resultsOutOfDate") is False,
                "%s 结果不存在或已经过期，必须重新 Calculate" % sname,
                "%s 结果存在且未过期" % sname,
                sname,
            )
            if summary.get("resultsError"):
                check(
                    "results-readable",
                    False,
                    "%s 结果读取失败: %s" % (sname, summary["resultsError"]),
                    "",
                    sname,
                )
        if summary.get("motionFeaturesError"):
            check(
                "motion-features-readable",
                False,
                "%s 运动特征读取失败: %s" % (sname, summary["motionFeaturesError"]),
                "",
                sname,
            )

        comp_spec = args.get("component") or args.get("moving_component") or args.get("rotor_component")
        multi_mode = bool(all_components or requested_specs or moving_specs or stationary_specs)
        default_times = [0.0, duration / 4.0, duration / 2.0, 3.0 * duration / 4.0, duration]
        times = _parse_times(args, duration, default_times)

        if multi_mode:
            comps = []
            seen_full = set()

            def add_comp(item):
                comp_obj, full_name = item
                if full_name in seen_full:
                    return
                seen_full.add(full_name)
                comps.append((comp_obj, full_name))

            if all_components:
                for comp_obj in _asm._components(doc, top_only=True):
                    add_comp((comp_obj, _asm._comp_name(comp_obj)))
            for index, name in enumerate(requested_specs):
                add_comp(_resolve_component(doc, name, "components[%d]" % index))
            for index, name in enumerate(moving_specs):
                add_comp(_resolve_component(doc, name, "moving_components[%d]" % index))
            for index, name in enumerate(stationary_specs):
                add_comp(_resolve_component(doc, name, "stationary_components[%d]" % index))
            if comp_spec:
                add_comp(_resolve_component(doc, comp_spec, "component"))
            if not comps:
                raise sw_com.SwError("BAD_REQUEST：没有可采样的顶层组件")
            components_evidence = _sample_components(
                target, comps, times,
                include_matrix=False,
            )
            by_full = {item["component"]: item for item in components_evidence}

            moving_checks = []
            for index, spec in enumerate(moving_specs):
                _c, full_name = _resolve_component(doc, spec, "moving_components[%d]" % index)
                moving_checks.append((full_name, "motion-evidence:%s" % full_name))
            if comp_spec:
                _c, full_name = _resolve_component(doc, comp_spec, "component")
                if not any(full_name == item[0] for item in moving_checks) and not any(
                    full_name == _resolve_component(doc, spec, "stationary_components[%d]" % idx)[1]
                    for idx, spec in enumerate(stationary_specs)
                ):
                    moving_checks.append((full_name, "motion-evidence"))
            if require_motion or moving_specs:
                for full_name, cid in moving_checks:
                    item = by_full.get(full_name) or {}
                    check(
                        cid,
                        bool(item.get("moved")),
                        "%s 在采样时刻未观察到运动（最大转角 %s°，最大位移 %s mm）"
                        % (full_name, item.get("maxRotationDeg"), item.get("maxTranslationMm")),
                        "%s 观察到运动（最大转角 %s°，最大位移 %s mm）"
                        % (full_name, item.get("maxRotationDeg"), item.get("maxTranslationMm")),
                        sname,
                    )
            tol_trans = _safe_float(
                args.get("stationary_tolerance_mm", args.get("static_tolerance_mm", 0.01)), 0.01
            )
            tol_rot = _safe_float(
                args.get("stationary_tolerance_deg", args.get("static_tolerance_deg", 0.05)), 0.05
            )
            for index, spec in enumerate(stationary_specs):
                _c, full_name = _resolve_component(doc, spec, "stationary_components[%d]" % index)
                item = by_full.get(full_name) or {}
                max_t = float(item.get("maxTranslationMm") or 0.0)
                max_r = float(item.get("maxRotationDeg") or 0.0)
                check(
                    "stationary:%s" % full_name,
                    max_t <= tol_trans and max_r <= tol_rot,
                    "%s 应为静止，但采样到位移 %s mm / 转角 %s°（容差 %s mm / %s°）"
                    % (full_name, max_t, max_r, tol_trans, tol_rot),
                    "%s 保持静止（最大位移 %s mm / 转角 %s°）" % (full_name, max_t, max_r),
                    sname,
                )
            evidence = {
                "mode": "multi",
                "componentCount": len(components_evidence),
                "movedComponents": [item["component"] for item in components_evidence if item.get("moved")],
                "stationaryComponents": [item["component"] for item in components_evidence if not item.get("moved")],
                "maxRotationDeg": max([float(item.get("maxRotationDeg") or 0.0) for item in components_evidence] or [0.0]),
                "maxTranslationMm": max([float(item.get("maxTranslationMm") or 0.0) for item in components_evidence] or [0.0]),
                "moved": any(bool(item.get("moved")) for item in components_evidence),
            }
        elif comp_spec:
            comp, comp_full = _resolve_component(doc, comp_spec, "component")
            evidence = _sample_motion(
                target, comp, times,
                include_vectors=bool(args.get("include_vectors", False)),
                include_matrix=False,
            )
            evidence["component"] = comp_full
            if require_motion:
                check(
                    "motion-evidence",
                    bool(evidence.get("moved")),
                    "%s 在采样时刻未观察到运动（最大转角 %s°，最大位移 %s mm）"
                    % (comp_full, evidence.get("maxRotationDeg"), evidence.get("maxTranslationMm")),
                    "%s 观察到运动（最大转角 %s°，最大位移 %s mm）"
                    % (comp_full, evidence.get("maxRotationDeg"), evidence.get("maxTranslationMm")),
                    sname,
                )
        summary = _summary(target)
    status = "pass" if checks and all(item["passed"] for item in checks) else "fail"
    out = {
        "action": "validate",
        "status": status,
        "checks": checks,
        "issues": issues,
        "matchedStudies": [summary.get("name")] if summary else [],
        "requirements": {
            "study": wanted,
            "expectedStudyType": expected_type,
            "minDurationSeconds": min_duration,
            "minMotors": min_motors,
            "requireResults": require_results,
            "requireMotion": require_motion,
            "components": requested_specs,
            "allComponents": all_components,
            "movingComponents": moving_specs,
            "stationaryComponents": stationary_specs,
        },
        "summary": summary,
    }
    if evidence is not None:
        out["evidence"] = evidence
    if components_evidence is not None:
        out["componentsEvidence"] = components_evidence
    if motion_reset is not None:
        out["motionReset"] = motion_reset
    return out


def _action_play(doc, args):
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    recalculated = None
    if args.get("calculate"):
        if bool(_invoke(study, "IsPlaying")):
            _trigger(study, "Stop")
            time.sleep(0.05)
        raw = _trigger(study, "Calculate")
        recalculated = True if raw is None else bool(raw)
        if not recalculated:
            raise sw_com.SwError("PLAY_FAILED：播放前 Calculate 返回 False")
    from_start = bool(args.get("from_start", args.get("reset_time", False)))
    if from_start:
        _invoke(study, "SetTime", 0.0)
    _trigger(study, "Play")
    time.sleep(0.08)
    return {
        "action": "play",
        "study": str(_invoke(study, "Name") or ""),
        "playing": bool(_invoke(study, "IsPlaying")),
        "fromStart": from_start,
        "recalculated": recalculated,
        "availableStudies": names,
    }


def _action_stop(doc, args):
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    _trigger(study, "Stop")
    time.sleep(0.05)
    return {
        "action": "stop",
        "study": str(_invoke(study, "Name") or ""),
        "playing": bool(_invoke(study, "IsPlaying")),
        "availableStudies": names,
    }


def _action_export_avi(doc, args):
    mgr = _manager(doc)
    study, names = _pick_study(mgr, args)
    _activate(study)
    _stop(study)
    path = args.get("path") or args.get("avi") or args.get("output")
    if not path:
        raise sw_com.SwError("BAD_REQUEST：export_avi 需要 path（.avi 输出路径）")
    path_out = _abs_path(str(path))
    if not path_out.lower().endswith(".avi"):
        path_out += ".avi"
    if os.path.exists(path_out) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：%s 已存在（overwrite:true 可覆盖）" % path_out)
    parent = os.path.dirname(path_out)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    params = _trigger(mgr, "CreateAVIParameter")
    if params is None:
        raise sw_com.SwError("AVI_PARAM_FAILED：CreateAVIParameter 返回空")
    mapping = (
        ("screen_width", "ScreenWidth"),
        ("screen_height", "ScreenHeight"),
        ("fps", "FramePerSecond"),
        ("frame_rate", "FramePerSecond"),
        ("save_entire_animation", "SaveEntireAnimation"),
        ("start_time", "StartTime"),
        ("end_time", "EndTime"),
        ("preserve_ratio", "PreserveRatio"),
        ("output_type", "OutputType"),
        ("renderer_type", "RendererType"),
        ("image_size", "ImageSize"),
        ("motion_blur", "MotionBlur"),
        ("blur_length", "BlurLength"),
        ("blur_offset", "BlurOffset"),
        ("aspect_ratio", "AspectRatio"),
        ("screen_ratio", "ScreenRatio"),
    )
    applied = {}
    for arg_key, prop in mapping:
        if arg_key in args and args[arg_key] is not None:
            try:
                setattr(params, prop, args[arg_key])
                applied[prop] = args[arg_key]
            except Exception as exc:  # noqa: BLE001
                applied[prop] = "ERR: %s" % exc
    started = time.perf_counter()
    try:
        saved = bool(_invoke(study, "SaveToAVI", path_out, params))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("AVI_EXPORT_FAILED：SaveToAVI 异常（%s: %s）" % (type(exc).__name__, exc))
    elapsed = time.perf_counter() - started
    exists = os.path.exists(path_out)
    out = {
        "action": "export_avi",
        "study": str(_invoke(study, "Name") or ""),
        "path": path_out,
        "saved": saved,
        "exists": exists,
        "size": os.path.getsize(path_out) if exists else 0,
        "elapsedSeconds": round(elapsed, 3),
        "parametersApplied": applied,
        "availableStudies": names,
    }
    if not saved or not exists or out["size"] <= 0:
        out["message"] = "SaveToAVI 返回 False 或未产出文件；本机 SW2025 SP5.0 实测快速返回 False，动画请先用 action=play/stop，运动证据用 action=results 采样"
    return out


def motion(args):
    """运动算例（Motion Study）：list/create/set_study_type/set_config/rotary_motor/linear_motor/set_motor/calculate/results/validate/play/stop/export_avi/capture_frames/export_video/build_profiles/gravity/force/torque/spring/damper/contact/set_load/delete_load/loads。"""
    args = args or {}
    action = str(args.get("action") or "list").strip().lower().replace("-", "_")
    if action in ("build_profiles", "profiles", "dual_motor_profiles", "profile_curves"):
        return _action_build_profiles(args)
    if not (args.get("doc") or args.get("path") or args.get("title")):
        raise sw_com.SwError("DOC_REQUIRED：motion 必须显式带 doc（文档标题或路径），不要依赖活动文档")
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有目标文档；先打开或新建装配体")
    kind = _safe_int(sw_com._doc_type(doc), 0)
    if kind != ASSEMBLY:
        raise sw_com.SwError(
            "WRONG_DOC_TYPE：motion 只作用于装配体，当前文档类型是 %s（1=零件 2=装配 3=工程图）"
            % (kind or "未知")
        )
    _ensure_motion_typelib()
    if action in ("list", "inspect", "status"):
        return _action_list(doc, args)
    if action in ("create", "new", "new_study", "create_study"):
        return _action_create(doc, args)
    if action in ("set_study_type", "study_type", "convert_study"):
        return _action_set_study_type(doc, args)
    if action in ("set_config", "config", "configure", "set_properties"):
        return _action_set_config(doc, args)
    if action in ("gravity", "add_gravity", "gravity_load"):
        return motion_loads._action_gravity(doc, args)
    if action in ("force", "linear_force", "constant_force", "add_force"):
        return motion_loads._action_force_like(doc, args, "force")
    if action in ("torque", "constant_torque", "add_torque"):
        return motion_loads._action_force_like(doc, args, "torque")
    if action in ("spring", "linear_spring", "add_spring", "spring_load"):
        return motion_loads._action_spring(doc, args)
    if action in ("damper", "linear_damper", "add_damper", "damper_load"):
        return motion_loads._action_damper(doc, args)
    if action in ("contact", "3d_contact", "add_contact", "contact_load", "contact3d"):
        return motion_loads._action_contact(doc, args)
    if action in ("set_load", "update_load", "modify_load"):
        return motion_loads._action_set_load(doc, args)
    if action in ("delete_load", "remove_load", "del_load"):
        return motion_loads._action_delete_load(doc, args)
    if action in ("loads", "load_list", "list_loads", "motion_loads"):
        return motion_loads._action_loads(doc, args)
    if action in ("rotary_motor", "rotary", "rotational_motor", "motor_rotary", "add_rotary_motor"):
        return _action_rotary_motor(doc, args)
    if action in ("set_motor", "update_motor", "modify_motor", "motor_set", "motor_update"):
        return _action_set_motor(doc, args)
    if action in ("linear_motor", "linear", "motor_linear", "add_linear_motor"):
        return _action_linear_motor(doc, args)
    if action in ("calculate", "calc", "compute"):
        return _action_calculate(doc, args)
    if action in ("results", "result", "summary"):
        return _action_results(doc, args)
    if action in ("validate", "check", "verify"):
        return _action_validate(doc, args)
    if action == "play":
        return _action_play(doc, args)
    if action == "stop":
        return _action_stop(doc, args)
    if action in ("export_avi", "save_avi", "avi"):
        return _action_export_avi(doc, args)
    if action in ("capture_frames", "render_frames", "replay_frames", "frames"):
        return _action_capture_frames(doc, args)
    if action in ("export_video", "save_video", "render_video", "mp4"):
        return _action_export_video(doc, args)
    raise sw_com.SwError(
        "BAD_REQUEST：motion action=%s 不支持（可用：list/create/set_study_type/set_config/gravity/force/torque/spring/damper/contact/set_load/delete_load/loads/rotary_motor/linear_motor/set_motor/calculate/results/validate/play/stop/export_avi/capture_frames/export_video/build_profiles）"
        % action
    )
    # 2027-01-01 已进行优化 fp=a882dd0c impl=packages/core/py/motion_loads.py=3e96842b


OPS = {
    "motion": motion,
}