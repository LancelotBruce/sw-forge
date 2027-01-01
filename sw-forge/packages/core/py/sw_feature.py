"""SolidWorks 拉伸、旋转、放样、扫描、孔、阵列、圆角等特征（sw_com 拆分模块）。"""
from __future__ import annotations

import atexit
import build_spec
import contextlib
import difflib
import json
import math
import os
import paths
import re
import spatial
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

try:  # pywin32 缺失时留给 _require_win32com 报可读的错
    import pythoncom
    import win32com.client
    from win32com.client import VARIANT
except Exception:  # noqa: BLE001
    pythoncom = None  # type: ignore[assignment]
    VARIANT = None  # type: ignore[assignment]

from sw_core import (
    END_BLIND,
    END_CONDITION_NAMES,
    END_CONDITIONS,
    END_THROUGH_ALL,
    END_THROUGH_ALL_BOTH,
    END_UP_TO_BODY,
    END_UP_TO_NEXT,
    END_UP_TO_SURFACE,
    MM,
    SwError,
    _byref_int,
    _clear_selection,
    _require_part,
    _select,
    _selection_count,
    _value,
    empty_dispatch,
    select_by_id2,
)
from sw_document import (
    doc_title,
)
from sw_read import (
    _cut_failure_hint,
    _feature_key,
    _sketch_bounds_mm,
    find_feature,
    geometry_snapshot,
    list_features,
    mass_properties,
    part_box_mm,
    rollback,
    solid_box_mm,
    tree_items,
)
from sw_datum import (
    _pick_by_ray,
    _pick_plane,
    _picked_objects,
    _select_face_at,
    face_view_candidates,
    plane_on_curve,
    ref_plane,
    ref_plane_axes,
)
from sw_sketch import (
    _draw_entities,
    sketch,
    sketch_outline_precheck,
)

def rebuild(doc) -> bool | None:
    try:
        return bool(_value(doc, "EditRebuild3"))
    except Exception:  # noqa: BLE001
        return None


def _profile_spatial_frame(profile) -> dict[str, Any] | None:
    """T30：草图特征的 ModelToSketchTransform → 草图在模型里的标准 Frame（mm）。"""
    if profile is None:
        return None
    try:
        sketch = _value(profile, "GetSpecificFeature2")
        mat = _value(sketch, "ModelToSketchTransform")
        data = [float(v) for v in (_value(mat, "ArrayData") or [])]
        return spatial.frame_from_model_to_sketch(data, source="profile_model_to_sketch")
    except Exception:  # noqa: BLE001
        return None


def _resolve_spatial_direction(reverse: bool, direction: Any,
                               frame: dict[str, Any] | None,
                               base_axis: str = "+n") -> tuple[bool, dict[str, Any] | None]:
    """T30/P1：direction（+n/-n/+u…/世界轴/矢量）优先于老 reverse；非法方向写前阻断。

    P1 方向预检：线性拉伸/切除只能沿草图法向 ±n；显式 direction 与法向斜交
    （不是 ±法向）或与显式 reverse=true 互相矛盾时，不静默折算成 reverse，
    直接报 DIRECTION_CONFLICT。老调用只传 reverse 时行为不变。
    """
    if direction is None:
        return bool(reverse), None
    try:
        resolved = spatial.resolve_linear_direction(direction, frame, base_axis)
    except spatial.SpatialError as exc:
        raise SwError("%s：%s" % (exc.code, exc.message)) from exc
    dot = float(resolved.get("dot") or 0.0)
    if abs(dot) < 1.0 - 1e-3:
        angle = math.degrees(math.acos(max(-1.0, min(1.0, abs(dot)))))
        base_vec = resolved.get("baseVector")
        raise SwError(
            "DIRECTION_CONFLICT：direction=%r 与草图法向/面法向 %s 不共线"
            "（夹角约 %.1f°，|dot|=%.4f，方向矢量 %s，法向矢量 %s）。"
            "线性拉伸/切除只能沿 ±法向，请改用 reverse=bool、direction='+n'/'-n' "
            "或与法向平行的世界轴/矢量，不能拿斜向方向凑符号。"
            % (direction, base_axis, angle, abs(dot),
               resolved.get("vector"), base_vec))
    if bool(reverse) and not bool(resolved["reverse"]):
        raise SwError(
            "DIRECTION_CONFLICT：同时给了 reverse=true 与 direction=%r"
            "（按法向解析实际 reverse=false），二者冲突；方向参数与 reverse 只留一个。"
            % (direction,))
    return bool(resolved["reverse"]), resolved


def _read_definition_reverse(feature) -> bool | None:
    """从特征定义回读反向位（只读、尽力而为；读不到返回 None，不猜）。

    2026-12-26 实机复核（SW 2025）：IExtrudeFeatureData2 / IRevolveFeatureData2
    的正式属性名是 ``ReverseDirection``；旧代码写成 ``ReverseDir`` 会导致
    GetDefinition 成功但取属性失败，回执一直是 readbackReverse=null。
    ``ReverseDir`` 仅作兼容兜底。
    """
    if feature is None:
        return None
    for getter in ("GetDefinition", "GetSpecificFeature2"):
        try:
            data = _value(feature, getter)
        except Exception:  # noqa: BLE001
            continue
        if data is None:
            continue
        for prop in ("ReverseDirection", "ReverseDir"):
            try:
                return bool(_value(data, prop))
            except Exception:  # noqa: BLE001
                continue
    return None


def _read_definition_flip_side(feature) -> bool | None:
    """从切除特征定义回读 FlipSideToCut（反侧切除；只读，读不到返回 None，不猜）。

    ``FeatureCut4`` 的第 2 个参数 Flip 对应 ``IExtrudeFeatureData2.FlipSideToCut``：
    False 切轮廓内侧，True 切轮廓外侧/保留轮廓内侧。与 ReverseDirection/Dir
    （沿法向换深度方向）是两件不同的事。
    """
    if feature is None:
        return None
    for getter in ("GetDefinition", "GetSpecificFeature2"):
        try:
            data = _value(feature, getter)
        except Exception:  # noqa: BLE001
            continue
        if data is None:
            continue
        try:
            return bool(_value(data, "FlipSideToCut"))
        except Exception:  # noqa: BLE001
            continue
    return None


def _read_definition_draft_info(feature) -> dict[str, Any]:
    """回读拉伸/切除特征定义里的拔模角（度）与开关；读不到就如实标 available=False。"""
    if feature is None:
        return {"available": False, "reason": "feature is None"}
    data = _extrude_definition(feature)
    if data is None:
        return {"available": False, "reason": "GetDefinition/GetSpecificFeature2 为空"}
    info: dict[str, Any] = {"available": False, "source": "GetDefinition"}
    errors: list[str] = []
    try:
        rad = float(_value(data, "GetDraftAngle", True))
        info["draftDeg"] = round(math.degrees(rad), 6)
        info["available"] = True
    except Exception as exc:  # noqa: BLE001
        errors.append("GetDraftAngle: %s" % exc)
    for prop, key in (("GetDraftOutward", "draftOutward"),
                      ("GetDraftWhileExtruding", "draftWhileExtruding")):
        try:
            info[key] = bool(_value(data, prop, True))
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s" % (prop, exc))
    if errors:
        info["errors"] = errors
    return info


def _extrusion_args(*, single: bool, end1: int, end2: int, depth: float,
                    reverse: bool, merge: bool, draft_deg: float) -> tuple:
    # Dchk1（index 7）= "draft outward" 开关：SW 只在它为 True 时才应用
    # DraftAngle1。原先恒 False，导致 draft_deg 是静默空操作（真机实测：
    # 带 6.34° draft 与不带 draft 的体积完全相同）。有拔模角（任意符号）时打开它。
    # 实测：正角度=远离草图方向收窄；负角度=远离草图方向放宽（用于上宽下窄）。
    dchk1 = draft_deg != 0.0
    # 2026-12-08 真机消融（单变量，菱形截面 d=35）：
    #   1. `Flip`（index 1）对方向**完全无效**——Flip=T 与 Flip=F 的 V 与 z 范围
    #      一模一样。真正翻转方向的是 `Dir`（index 2）：Dir=T 使 z 从 [0,35] 变
    #      [-35,0]。原先 reverse 接到了 Flip 上，所以 reverse 一直是空操作。
    #   2. `Dang1` 要的是**弧度**。原先直接把 draft_deg 塞进去，45° 被当成 45rad
    #      截断处理，拔模角永远不是用户要的那个值。
    return (
        single, False, reverse,
        end1, end2,
        depth, depth if not single else 0.0,
        dchk1, False, False, False,
        math.radians(draft_deg), 0.0,
        False, False, False, False,
        merge, True, True,
        0, 0.0, False,
    )


UP_TO_ENDS = ("up_to_next", "up_to_face", "up_to_body")
_END_ALIASES = {"up_to_surface": "up_to_face"}
_END_REF_FACE_POINT_KEYS = ("point_mm", "face_point_mm")
_END_REF_FACE_NORMAL_KEYS = ("normal", "face_normal")
_END_REF_BODY_NAME_KEYS = ("body", "body_name")
_END_REF_BODY_INDEX_KEYS = ("index", "body_index")


def _vec3(value, what: str) -> list[float]:
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                       and math.isfinite(float(v)) for v in value)):
        raise SwError("BAD_REQUEST：%s 必须是 3 个有限数字 [x,y,z]" % what)
    return [float(v) for v in value]


def _normalize_extrude_end(end, end_condition=None) -> str:
    """归一化 end / end_condition 及别名，冲突或非法值写前拦截。"""
    raw_end = (str(end).strip().lower() if isinstance(end, str) else end)
    if raw_end in ("", None):
        raw_end = "blind"
    raw_end = _END_ALIASES.get(raw_end, raw_end)
    if end_condition is not None:
        if not isinstance(end_condition, str) or not end_condition.strip():
            raise SwError("BAD_REQUEST：end_condition 必须是非空字符串")
        cond_name = end_condition.strip().lower()
        cond_name = _END_ALIASES.get(cond_name, cond_name)
        if raw_end not in ("blind", "") and raw_end != cond_name:
            raise SwError(
                "BAD_REQUEST：end=%r 与 end_condition=%r 冲突，只能给一个"
                % (end, end_condition)
            )
        raw_end = cond_name
    if raw_end not in END_CONDITIONS:
        raise SwError(
            "BAD_REQUEST：end 只能是 %s，收到 %r"
            % (sorted(END_CONDITIONS), end_condition if end_condition is not None else end)
        )
    return raw_end


def _validate_end_reference(end: str, end_ref: Any, up_to: Any = None) -> Any:
    """校验 up_to_* 的参考参数形状，返回规范化后的 end_ref（未给为 None）。"""
    if end_ref is not None and up_to is not None and end_ref != up_to:
        raise SwError("BAD_REQUEST：end_ref 与 up_to 是同一参数的两个名字，不能给不同值")
    ref = end_ref if end_ref is not None else up_to
    if end not in UP_TO_ENDS:
        if ref is not None:
            raise SwError("BAD_REQUEST：只有 up_to_* 终止条件才允许 end_ref/up_to")
        return None
    if end == "up_to_next":
        if ref is not None:
            raise SwError("BAD_REQUEST：up_to_next 自动找下一面，不需要 end_ref/up_to")
        return None
    if ref is None:
        if end == "up_to_face":
            raise SwError(
                "BAD_REQUEST：up_to_face 需要 end_ref/up_to（"
                "{point_mm:[x,y,z],normal:[nx,ny,nz]} 或基准面名）"
            )
        raise SwError(
            "BAD_REQUEST：up_to_body 需要 end_ref/up_to（实体名或 {body|body_name|index|body_index}）"
        )
    if isinstance(ref, str):
        if not ref.strip():
            raise SwError("BAD_REQUEST：end_ref/up_to 不能为空字符串")
        return ref.strip()
    if not isinstance(ref, dict):
        raise SwError(
            "BAD_REQUEST：end_ref/up_to 必须是字符串或对象（收到 %r）" % (ref,)
        )
    if end == "up_to_face":
        has_plane = "plane" in ref and ref.get("plane") is not None
        point_key = next((k for k in _END_REF_FACE_POINT_KEYS if ref.get(k) is not None), None)
        if has_plane and point_key:
            raise SwError("BAD_REQUEST：up_to_face 的 end_ref 不能同时给 plane 和 point_mm")
        if has_plane:
            if not isinstance(ref.get("plane"), str) or not ref["plane"].strip():
                raise SwError("BAD_REQUEST：end_ref.plane 必须是非空基准面名")
            return {"kind": "plane", "plane": ref["plane"].strip()}
        if not point_key:
            raise SwError(
                "BAD_REQUEST：up_to_face 的 end_ref 需要 point_mm/face_point_mm "
                "或 plane"
            )
        point = _vec3(ref.get(point_key), "end_ref.%s" % point_key)
        normal_key = next((k for k in _END_REF_FACE_NORMAL_KEYS if ref.get(k) is not None), None)
        normal = _vec3(ref[normal_key], "end_ref.%s" % normal_key) if normal_key else None
        if normal is not None and sum(v * v for v in normal) <= 1e-12:
            raise SwError("BAD_REQUEST：end_ref.normal 不能是零向量")
        return {"kind": "face", "point_mm": point, "normal": normal}
    # up_to_body
    if "plane" in ref or any(k in ref for k in _END_REF_FACE_POINT_KEYS):
        raise SwError("BAD_REQUEST：up_to_body 的 end_ref 不能给面/基准面字段，要给实体名或序号")
    name_key = next((k for k in _END_REF_BODY_NAME_KEYS if ref.get(k) is not None), None)
    idx_key = next((k for k in _END_REF_BODY_INDEX_KEYS if ref.get(k) is not None), None)
    if name_key and idx_key:
        raise SwError("BAD_REQUEST：up_to_body 的 end_ref 实体名与序号二选一")
    if name_key:
        if not isinstance(ref[name_key], str) or not ref[name_key].strip():
            raise SwError("BAD_REQUEST：end_ref.%s 必须是非空字符串" % name_key)
        return {"kind": "body", "name": ref[name_key].strip()}
    if idx_key:
        idx = ref[idx_key]
        if not isinstance(idx, int) or isinstance(idx, bool) or idx < 1:
            raise SwError("BAD_REQUEST：end_ref.%s 必须是从 1 起的整数" % idx_key)
        return {"kind": "body", "index": idx}
    raise SwError("BAD_REQUEST：up_to_body 的 end_ref 需要 body/body_name 或 index/body_index")


def _solid_bodies(doc) -> list[Any]:
    try:
        return list(_value(doc, "GetBodies2", 0, True) or [])
    except Exception:  # noqa: BLE001
        return []


def _solid_count_safe(doc) -> int | None:
    """只读实体数；读不到返回 None（不把告警统计变成主流程故障）。"""
    try:
        raw = _value(doc, "GetBodies2", 0, True)
        if raw is None:
            return 0
        if isinstance(raw, (list, tuple)):
            return len(raw)
        return 1
    except Exception:  # noqa: BLE001
        return None


def _resolve_body_ref(doc, ref_desc: dict[str, Any]) -> dict[str, Any]:
    if isinstance(ref_desc, str):
        # 兼容 end_ref/up_to 直接给实体名字符串（与 build_spec 口径一致）。
        ref_desc = {"name": ref_desc.strip()}
    if not isinstance(ref_desc, dict):
        raise SwError("BAD_REQUEST：up_to_body 的 end_ref 必须是实体名或对象")
    bodies = _solid_bodies(doc)
    if not bodies:
        raise SwError("END_CONDITION_UNRESOLVED：当前零件没有实体体，up_to_body 没有目标体")
    names = []
    for body in bodies:
        try:
            names.append(str(_value(body, "Name") or ""))
        except Exception:  # noqa: BLE001
            names.append("")
    if ref_desc.get("name"):
        wanted = str(ref_desc["name"]).strip()
        for body, name in zip(bodies, names):
            if name == wanted:
                return {"kind": "body", "body": body, "name": name}
        raise SwError(
            "END_CONDITION_UNRESOLVED：找不到目标实体 %r；现有实体：%s"
            % (wanted, names)
        )
    idx = int(ref_desc["index"])
    if idx < 1 or idx > len(bodies):
        raise SwError(
            "END_CONDITION_UNRESOLVED：实体序号 %d 越界（共 %d 个）" % (idx, len(bodies))
        )
    return {"kind": "body", "body": bodies[idx - 1], "name": names[idx - 1]}


def _resolve_face_plane_ref(doc, ref) -> dict[str, Any]:
    if isinstance(ref, str) or (isinstance(ref, dict) and "plane" in ref):
        name = ref if isinstance(ref, str) else str(ref["plane"]).strip()
        plane_name = name
        plane_feat = None
        try:
            plane_name, plane_feat = _pick_plane(doc, name)
        except Exception:  # noqa: BLE001
            plane_name, plane_feat = name, None
        return {"kind": "plane", "name": plane_name, "input": name, "feat": plane_feat}
    if isinstance(ref, dict) and ref.get("kind") == "face":
        return {"kind": "face", "point_mm": list(ref["point_mm"]),
                "normal": list(ref["normal"]) if ref.get("normal") else None}
    raise SwError("BAD_REQUEST：up_to_face 的参考已损坏：%r" % (ref,))


def _precheck_face_direction(ref_desc: dict[str, Any], spatial_frame, reverse: bool) -> None:
    """参考面明显在草图背后时写前拦截（法向与拉伸方向平行时才判，避免斜交误杀）。"""
    if not spatial_frame or ref_desc.get("kind") != "face":
        return
    normal = ref_desc.get("normal")
    if not normal:
        return
    try:
        origin = _vec3(spatial_frame.get("origin_mm"), "spatialFrame.origin_mm")
        frame_n = _vec3(spatial_frame.get("n"), "spatialFrame.n")
    except SwError:
        return
    ln = math.sqrt(sum(v * v for v in frame_n))
    if ln <= 1e-12:
        return
    direction = [v / ln * (-1.0 if reverse else 1.0) for v in frame_n]
    face_n = ref_desc["normal"]
    lf = math.sqrt(sum(v * v for v in face_n))
    if lf <= 1e-12:
        return
    face_n = [v / lf for v in face_n]
    if abs(sum(a * b for a, b in zip(direction, face_n))) < 0.98:
        return
    along = sum((ref_desc["point_mm"][i] - origin[i]) * direction[i] for i in range(3))
    if along <= 1e-6:
        raise SwError(
            "END_CONDITION_UNRESOLVED：参考面 [%s] 不在拉伸方向前方（沿拉伸轴投影 %.3f mm），"
            "请换面或反向"
            % (", ".join("%.4g" % v for v in ref_desc["point_mm"]), along)
        )


def _select_profile_and_reference(doc, profile, ref_desc: dict[str, Any] | None) -> None:
    """选草图（mark=0）并按参考类型追加选终止参考（mark=1）。"""
    def _base():
        _clear_selection(doc)
        if not _select(profile):
            raise SwError("COM_ERROR：选不中草图")

    _base()
    if ref_desc is None:
        return
    kind = ref_desc.get("kind")
    if kind == "plane":
        ok = False
        try:
            if ref_desc.get("name"):
                ok = select_by_id2(doc, ref_desc["name"], "PLANE", True, mark=1)
        except Exception:  # noqa: BLE001
            ok = False
        if not ok and ref_desc.get("feat") is not None:
            try:
                ok = bool(ref_desc["feat"].Select2(True, 1))
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            _clear_selection(doc)
            raise SwError(
                "END_CONDITION_UNRESOLVED：选不中基准面参考 %r" % (ref_desc.get("name"),)
            )
        return
    if kind == "face":
        point = ref_desc["point_mm"]
        normal = ref_desc.get("normal")
        ok = _select_face_at(doc, point, append=True, mark=1)
        if not ok and normal:
            # 背对镜头时切标准视图后重选（注意重选会把草图选择一起清掉）。
            for vname in face_view_candidates(normal):
                try:
                    _value(doc, "ShowNamedView2", vname, -1)
                except Exception:  # noqa: BLE001
                    continue
                _base()
                if _select_face_at(doc, point, append=True, mark=1):
                    ok = True
                    break
        if not ok:
            _clear_selection(doc)
            raise SwError(
                "END_CONDITION_UNRESOLVED：选不中终止面参考点 [%s]（点要落在实体面上）"
                % ", ".join("%.4g" % v for v in point)
            )
        return
    if kind == "body":
        ok = False
        name = ref_desc.get("name") or ""
        if name:
            try:
                ok = select_by_id2(doc, name, "SOLIDBODY", True, mark=1)
            except Exception:  # noqa: BLE001
                ok = False
        if not ok and ref_desc.get("body") is not None:
            try:
                ok = bool(ref_desc["body"].Select(True, 1))
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            _clear_selection(doc)
            raise SwError(
                "END_CONDITION_UNRESOLVED：选不中目标实体 %r" % (name or ref_desc.get("index"))
            )
        return
    raise SwError("BAD_REQUEST：未知终止参考类型 %r" % (kind,))


def _extrude_definition(feature):
    if feature is None:
        return None
    for getter in ("GetDefinition", "GetSpecificFeature2"):
        try:
            data = _value(feature, getter)
        except Exception:  # noqa: BLE001
            data = None
        if data is not None:
            return data
    return None


def _describe_reference_entity(obj) -> dict[str, Any] | None:
    if obj is None:
        return None
    out: dict[str, Any] = {}
    for attr in ("Name",):
        try:
            val = _value(obj, attr)
            if val:
                out["name"] = str(val)
                break
        except Exception:  # noqa: BLE001
            continue
    try:
        val = _value(obj, "GetTypeName2")
        if val:
            out["type"] = str(val)
    except Exception:  # noqa: BLE001
        pass
    if "type" not in out:
        # 端条件参考返回的 IFace2/IBody2 在这个晚绑定对象上可能没有 Name/GetTypeName2，
        # 但 IEntity::GetType 可用（2026-12-27 实机：面返回 2）。
        try:
            sw_type = int(_value(obj, "GetType"))
            out["swType"] = sw_type
            out["type"] = "swType_%d" % sw_type
        except Exception:  # noqa: BLE001
            out["type"] = type(obj).__name__
    try:
        out["faceId"] = int(_value(obj, "GetFaceId"))
    except Exception:  # noqa: BLE001
        pass
    return out


def _read_extrusion_end_info(feature, doc=None) -> dict[str, Any]:
    """写后回读 IExtrudeFeatureData2 的端条件与参考实体（尽力而为，不猜）。

    2026-12-27 实机：GetEndConditionReference 对 UpToSurface 面参考，必须先
    AccessSelections(doc, empty_dispatch()) 才会返回 IFace2（否则 ReferenceType=3
    但返回实体为 None）；读取后必须 ReleaseSelectionAccess()。
    """
    data = _extrude_definition(feature)
    if data is None:
        return {"available": False, "error": "GetDefinition/GetSpecificFeature2 为空"}
    info: dict[str, Any] = {
        "available": True,
        "forward": None,
        "reverse": None,
        "references": {},
    }
    errors: list[str] = []
    accessed = False
    if doc is not None:
        try:
            accessed = bool(_value(data, "AccessSelections", doc, empty_dispatch()))
        except Exception as exc:  # noqa: BLE001
            errors.append("AccessSelections: %s" % exc)
    try:
        for forward, key in ((True, "forward"), (False, "reverse")):
            try:
                code = int(_value(data, "GetEndCondition", bool(forward)))
                info[key] = {
                    "code": code,
                    "name": END_CONDITION_NAMES.get(code, "unknown_%d" % code),
                }
            except Exception as exc:  # noqa: BLE001
                errors.append("GetEndCondition(%s): %s" % (key, exc))
            try:
                ref_type = _byref_int()
                obj = _value(data, "GetEndConditionReference", bool(forward), ref_type)
                info["references"][key] = {
                    "referenceType": int(getattr(ref_type, "value", 0) or 0),
                    "entity": _describe_reference_entity(obj),
                }
            except Exception as exc:  # noqa: BLE001
                errors.append("GetEndConditionReference(%s): %s" % (key, exc))
    finally:
        if accessed:
            try:
                _value(data, "ReleaseSelectionAccess")
            except Exception:  # noqa: BLE001
                pass
    if errors:
        info["errors"] = errors
    return info


def _rollback_created_feature(doc, feature_name: str) -> list[str]:
    if not feature_name:
        return []
    try:
        return list(rollback(doc, [feature_name]) or [])
    except Exception:  # noqa: BLE001
        return []


def _try_mass_state(doc):
    """尽力读体积/质心（mm）；读不到返回 None（不把方向证据/零去料预检变成主流程故障）。"""
    try:
        mp = mass_properties(doc) or {}
        raw = mp.get("volume_mm3")
        if raw is None:
            return None
        center = mp.get("center_mm")
        if center is not None and len(center) >= 3:
            center = [float(center[0]), float(center[1]), float(center[2])]
        else:
            center = None
        return {"volumeMm3": float(raw), "centerMm": center}
    except Exception:  # noqa: BLE001
        return None


def _try_volume_mm3(doc):
    """尽力读体积；读不到返回 None（不把朝料/零去料预检变成主流程故障）。"""
    state = _try_mass_state(doc)
    return state["volumeMm3"] if state is not None else None


def _profile_material_samples_mm(profile, frame) -> list[list[float]]:
    """取草图关键点（圆/矩形/多边形取已有点 + 形心）投到模型，作朝料射线采样点。"""
    if not isinstance(frame, dict):
        return []
    origin = frame.get("origin_mm")
    u = frame.get("u")
    v = frame.get("v")
    if not (origin and u and v):
        return []
    try:
        sk = _value(profile, "GetSpecificFeature2")
        pts = list(_value(sk, "GetSketchPoints2") or [])
    except Exception:  # noqa: BLE001
        return []
    local = []
    for pt in pts:
        try:
            x = float(_value(pt, "X")) / MM
            y = float(_value(pt, "Y")) / MM
        except Exception:  # noqa: BLE001
            try:
                x = float(pt[0]) / MM
                y = float(pt[1]) / MM
            except Exception:  # noqa: BLE001
                continue
        local.append([x, y])
    if not local:
        return []
    if len(local) > 1:
        n = float(len(local))
        local.append([sum(p[0] for p in local) / n, sum(p[1] for p in local) / n])
    out: list[list[float]] = []
    seen: set[tuple[float, float, float]] = set()
    for x, y in local:
        p = [round(float(origin[i]) + x * float(u[i]) + y * float(v[i]), 4) for i in range(3)]
        key = (round(p[0], 3), round(p[1], 3), round(p[2], 3))
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
        if len(out) >= 12:
            break
    return out


def _ray_hits_face(doc, origin_mm, direction, eps_mm: float = 0.05):
    """沿 direction 从点前探一小步用 SelectByRay 打一条到面的射线。

    返回 True/False；探测接口不可用时返回 None（调用方降级，不拦建模）。
    """
    ext = getattr(doc, "Extension", None)
    if ext is None:
        return None
    try:
        ray = getattr(ext, "SelectByRay")
    except Exception:  # noqa: BLE001
        return None
    origin = [float(origin_mm[i]) + float(direction[i]) * eps_mm for i in range(3)]
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    try:
        hit = bool(ray(
            origin[0] * MM, origin[1] * MM, origin[2] * MM,
            float(direction[0]), float(direction[1]), float(direction[2]),
            0.02 * MM, 2, False, 0, 0))
        return hit
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass


def _cut_material_precheck(doc, profile, frame, requested_reverse: bool,
                           one_way: bool, flip_side: bool) -> dict[str, Any]:
    """T30 切片：切除前沿法向打样品射线，判断刀前方有没有实体。

    SelectByRay 打在「草图点/形心 + 法向*0.05mm」，命中面即前方有料。
    这是写前提示（advisory）：样品点全朝空也可能只是只削边角/薄小残留，默认只提示不阻断；
    真正朝空的切除由切除后体积复核/零去料回滚兜底。接口不可用/读不到点时只回 performed=false。
    """
    base: dict[str, Any] = {"performed": False, "method": "SelectByRay"}
    if flip_side:
        base["reason"] = "flip_side=True 切轮廓外侧，草图内样品点不适用"
        return base
    if not isinstance(frame, dict) or not frame.get("n"):
        base["reason"] = "读不到草图空间帧"
        return base
    samples = _profile_material_samples_mm(profile, frame)
    if not samples:
        base["reason"] = "读不到草图点（样品点为空）"
        return base
    n = [float(v) for v in frame["n"]]
    ln = math.sqrt(sum(v * v for v in n)) or 1.0
    n = [v / ln for v in n]
    sign = -1.0 if requested_reverse else 1.0
    dir_req = [v * sign for v in n]
    dir_opp = [-v for v in dir_req]

    def probe(direction):
        hits = 0
        probed = 0
        flags: list[bool] = []
        for s in samples:
            r = _ray_hits_face(doc, s, direction)
            if r is None:
                return None, probed, hits, flags
            probed += 1
            flags.append(bool(r))
            if r:
                hits += 1
        return hits > 0, probed, hits, flags

    req, probed, req_hits, req_flags = probe(dir_req)
    if req is None:
        base["reason"] = "SelectByRay 探测不可用"
        return base
    opp, _opp_probed, opp_hits, opp_flags = probe(dir_opp)
    result = dict(base)
    sample_details = []
    for i, s in enumerate(samples):
        sample_details.append({
            "pointMm": [round(float(v), 4) for v in s],
            "requestedHit": bool(req_flags[i]) if i < len(req_flags) else None,
            "oppositeHit": (bool(opp_flags[i]) if opp is not None and i < len(opp_flags) else None),
        })
    result.update({
        "performed": True,
        "sampleCount": len(samples),
        "probedCount": probed,
        "requestedDirection": "+n" if not requested_reverse else "-n",
        "requestedDirectionVector": [round(v, 6) for v in dir_req],
        "requestedHitCount": req_hits,
        "materialAhead": bool(req),
        "oppositeHitCount": opp_hits if opp is not None else None,
        "oppositeMaterialAhead": bool(opp) if opp is not None else None,
        "anySideHasMaterial": bool(req or opp),
        "requestedDirectionEmpty": not bool(req),
        "samples": sample_details,
        "oneWay": bool(one_way),
        "policy": "warn",
        "advisoryOnly": True,
    })
    return result


def _cut_empty_diagnosis(material_precheck, requested_world_axis=None, requested_vec=None):
    """CUT_DIRECTION_EMPTY 回执诊断：把“没切出来”拆成方向反/草图落在实体外/预检不可用。"""
    mp = material_precheck if isinstance(material_precheck, dict) else {}
    samples = mp.get("samples") if isinstance(mp.get("samples"), list) else []
    requested_hits = int(mp.get("requestedHitCount") or 0)
    opposite_hits = mp.get("oppositeHitCount")
    base = {
        "requestedWorldAxis": requested_world_axis,
        "requestedVector": [round(float(v), 6) for v in requested_vec] if requested_vec else None,
        "requestedHitCount": requested_hits,
        "oppositeHitCount": opposite_hits,
        "sampleCount": mp.get("sampleCount") if mp.get("performed") else None,
        "samplePoints": samples,
        "rayMeaning": "requestedHit/oppositeHit=true 表示沿该方向射线命中实体表面/材料；false 表示射线穿过空腔或实体外未命中。",
    }
    if not mp.get("performed"):
        base.update({
            "code": "PRECHECK_UNAVAILABLE",
            "summary": "朝料采样未执行（%s），无法区分方向错或草图落在实体外。" % (mp.get("reason") or "unknown"),
            "likelyCauses": ["SelectByRay 不可用/读不到草图点", "flip_side 或非平面草图不适用"],
            "suggestedActions": ["先核对草图平面位置、轮廓是否在实体材料内，再用 inspect.bodies / 体积回读确认。"],
        })
        return base
    if requested_hits == 0 and isinstance(opposite_hits, int) and opposite_hits > 0:
        base.update({
            "code": "DIRECTION_LIKELY_REVERSED",
            "summary": "请求方向 %s 个样品射线全部未命中，反向命中 %s 个：方向很可能反了（材料在反向一侧）。"
                       % (int(mp.get("sampleCount") or 0), opposite_hits),
            "likelyCauses": ["direction/reverse 指向与材料侧相反", "基准面法向标签与实际朝向相反"],
            "suggestedActions": [
                "把 direction 改成反向世界轴/矢量，或翻转 reverse（one_way/up_to 场景不要依赖自动换向）。",
                "确认不是只削边角/薄残留；确属边角时显式传 skip_cut_precheck=true。",
            ],
        })
        return base
    if requested_hits == 0:
        base.update({
            "code": "SKETCH_OUTSIDE_MATERIAL_OR_CONTOUR_MISSING",
            "summary": "请求方向与反向的样品射线均未命中实体（样品 %s 个）：草图/轮廓落在空腔或实体外，或草图平面不穿过材料。"
                       % int(mp.get("sampleCount") or 0),
            "likelyCauses": [
                "轮廓圆/边界落在实体壁外（如内腔缺退让弧，孔圆超过内壁范围）",
                "草图平面位置不对/在空腔中，或反向也无可切材料",
                "轮廓超出实体外形或只覆盖空区域",
            ],
            "suggestedActions": [
                "对照 samplePoints 坐标检查每个圆/轮廓是否落在实体材料内；内腔上的孔先补退让弧或把圆移回壁内。",
                "核对草图所在基准面的位置和世界坐标，确认该平面穿过待切材料。",
                "确为只削边角/薄残留时显式传 skip_cut_precheck=true（切除后仍做零去料回滚）。",
            ],
        })
        return base
    base.update({
        "code": "FEATURE_CREATION_FAILED_DESPITE_SAMPLES",
        "summary": "样品射线命中 %s 个，但 SolidWorks 未生成切除特征。" % requested_hits,
        "likelyCauses": ["轮廓自交/多轮廓越界", "深度/终止条件不适用"],
        "suggestedActions": ["检查轮廓闭合/自交与 depth/end 设置；必要时传 skip_cut_precheck=true 并用体积回读复核。"],
    })
    return base


_WORLD_AXIS_TABLE = (
    ("+x", (1.0, 0.0, 0.0)), ("-x", (-1.0, 0.0, 0.0)),
    ("+y", (0.0, 1.0, 0.0)), ("-y", (0.0, -1.0, 0.0)),
    ("+z", (0.0, 0.0, 1.0)), ("-z", (0.0, 0.0, -1.0)),
)


def _unit_vec3(raw: Any, name: str = "vector") -> list[float]:
    vals = [float(raw[0]), float(raw[1]), float(raw[2])]
    length = math.sqrt(sum(v * v for v in vals))
    if length <= 1e-12:
        raise SwError("BAD_VECTOR：%s 是零向量" % name)
    return [v / length for v in vals]


def _world_axis_label(vec: Any, tol: float = 1e-3) -> str:
    """世界单位矢量 → '+x/-x/+y/-y/+z/-z'；不与任何世界轴重合时回 'custom'。"""
    u = _unit_vec3(vec)
    for label, axis in _WORLD_AXIS_TABLE:
        if sum(a * b for a, b in zip(u, axis)) >= 1.0 - tol:
            return label
    return "custom"


def _vec_axis_obj(vec: Any, **extra: Any) -> dict[str, Any]:
    u = _unit_vec3(vec)
    out = {"axis": _world_axis_label(u), "vector": [round(v, 6) for v in u]}
    out.update(extra)
    return out


def _sk_point_xy_mm(raw: Any) -> list[float] | None:
    """草图点/元组（米，或带 X/Y 的 COM 点）→ 草图局部 [u,v] mm。"""
    if raw is None:
        return None
    try:
        if isinstance(raw, (list, tuple)):
            x, y = float(raw[0]), float(raw[1])
        else:
            x, y = float(_value(raw, "X")), float(_value(raw, "Y"))
        return [x / MM, y / MM]
    except Exception:  # noqa: BLE001
        return None


def _profile_local_bbox_mm(profile, frame) -> dict[str, Any] | None:
    """草图轮廓在草图局部 u/v 上的包围盒（mm）：点 + 线段端点 + 整圆中心±半径。

    只读轮廓几何，不修改文档；读取失败返回 None（方向预检降级，不拦建模）。
    """
    if profile is None or not isinstance(frame, dict):
        return None
    try:
        sk = _value(profile, "GetSpecificFeature2")
    except Exception:  # noqa: BLE001
        return None
    xs: list[float] = []
    ys: list[float] = []
    try:
        for pt in (_value(sk, "GetSketchPoints2") or []):
            xy = _sk_point_xy_mm(pt)
            if xy:
                xs.append(xy[0])
                ys.append(xy[1])
    except Exception:  # noqa: BLE001
        pass
    try:
        segs = list(_value(sk, "GetSketchSegments") or [])
    except Exception:  # noqa: BLE001
        segs = []
    for seg in segs:
        try:
            if bool(_value(seg, "ConstructionGeometry")):
                continue
        except Exception:  # noqa: BLE001
            pass
        is_circle = False
        try:
            is_circle = bool(_value(seg, "IsCircle"))
        except Exception:  # noqa: BLE001
            is_circle = False
        if is_circle:
            try:
                c = _sk_point_xy_mm(_value(seg, "GetCenterPoint"))
                r = abs(float(_value(seg, "GetRadius"))) / MM
                if c and r > 0:
                    xs.extend([c[0] - r, c[0] + r])
                    ys.extend([c[1] - r, c[1] + r])
                    continue
            except Exception:  # noqa: BLE001
                pass
        for getter in ("GetStartPoint", "GetEndPoint"):
            try:
                xy = _sk_point_xy_mm(_value(seg, getter))
                if xy:
                    xs.append(xy[0])
                    ys.append(xy[1])
            except Exception:  # noqa: BLE001
                continue
    if not xs or not ys:
        return None
    lo = [min(xs), min(ys)]
    hi = [max(xs), max(ys)]
    return {
        "localMinMm": [round(v, 6) for v in lo],
        "localMaxMm": [round(v, 6) for v in hi],
        "sizeMm": [round(hi[0] - lo[0], 6), round(hi[1] - lo[1], 6)],
        "basis": "sketch_points_segments_circles",
    }


def _body_box_safe(doc) -> dict[str, Any] | None:
    try:
        box = solid_box_mm(doc)
        if isinstance(box, dict) and box.get("min_mm") and box.get("max_mm"):
            return box
    except Exception:  # noqa: BLE001
        pass
    return None


def _box_projection_mm(box: dict[str, Any], origin: list[float], axis: list[float]) -> tuple[float, float] | None:
    """轴对齐实体包围盒 8 角点在给定单位轴（相对 origin）上的投影范围 mm。"""
    try:
        lo = [float(v) for v in box["min_mm"][:3]]
        hi = [float(v) for v in box["max_mm"][:3]]
    except Exception:  # noqa: BLE001
        return None
    vals: list[float] = []
    for x in (lo[0], hi[0]):
        for y in (lo[1], hi[1]):
            for z in (lo[2], hi[2]):
                vals.append(sum(([x, y, z][i] - float(origin[i])) * float(axis[i]) for i in range(3)))
    return min(vals), max(vals)


def _material_side_label(material_precheck: Any) -> str:
    if not isinstance(material_precheck, dict) or not material_precheck.get("performed"):
        return "unknown"
    ahead = bool(material_precheck.get("materialAhead"))
    opp = bool(material_precheck.get("oppositeMaterialAhead"))
    if ahead and opp:
        return "both"
    if ahead:
        return "requested"
    if opp:
        return "opposite"
    return "none"


def _direction_semantics_payload() -> dict[str, Any]:
    """方向回包字段语义说明：把标签与几何证据分开，避免把 +n/-n 当世界轴绝对值。"""
    return {
        "schema": "p1.directionSemantics.v1",
        "worldAxisDirection": "模型世界坐标轴 +x/-x/+y/-y/+z/-z；不与世界轴对齐时回 custom",
        "faceNormal": "草图空间帧的平面法向（+n 即此向量）；sketchNormal 与 faceNormal 同源",
        "requested": "调用方请求方向，相对草图法向记为 +n/-n；不是世界轴标签",
        "actual": "实际方向：有几何证据时由前后质量属性体积+质心反算（source=geometry_volume）；无证据时才回退到特征定义/写入参数标签",
        "materialSide": "仅 cut：requested=材料在请求方向一侧；opposite=材料在反向；both=两侧有料；none=采样均无料；unknown/notApplicable=不可判或不适用",
        "estimatedRemoval": "按草图轮廓包围盒沿法向扫掠的上界（cut 为去料上界，extrude 为增料/扫掠范围上界），estimateOnly=true；实际体积以 volumeRemovedMm3/volumeAddedMm3 与边/剖面回读为准",
        "labelReliable": "true=标签方向与几何证据一致；false=标签与几何证据冲突（禁止只信标签）；null=无几何证据（未验证）",
        "trustRule": "有几何证据（actualDirectionSource=geometry_volume）时以 actualDirection/geometryEvidence + volumeRemovedMm3/volumeAddedMm3/重心/剖面为准；标签冲突时 direction.actual/reverse 不可靠；无证据时也需边/剖面复核",
        "labelVsGeometry": "consistent=标签与几何证据一致；conflict=相反；unverified=缺几何证据",
    }


def _direction_geometry_evidence(mass_before: Any, mass_after: Any, frame: Any,
                                 cut: bool, tol_mm: float = 0.01) -> dict[str, Any]:
    """前后体积+质心 → 本次切除/拉伸材料重心，投影到草图法向得实际方向。

    独立于 SW reverse/Flip 标签：V4 曾出现标签 +n、真实去料朝 -n。
    只有体积变化非零、前后质心可读且重心投影绝对值 > tol_mm 时才 available；
    双向对称切除/投影落回草图平面附近时如实回 available=false，不猜方向。
    """
    if not isinstance(frame, dict) or mass_before is None or mass_after is None:
        return {"available": False, "verified": False,
                "reason": "缺少草图空间帧或切除/拉伸前后质量属性"}
    try:
        origin = [float(v) for v in frame["origin_mm"][:3]]
        n = _unit_vec3(frame["n"], "frame.n")
        vb = float(mass_before.get("volumeMm3"))
        va = float(mass_after.get("volumeMm3"))
        cb = mass_before.get("centerMm")
        ca = mass_after.get("centerMm")
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "verified": False,
                "reason": "质量属性/草图空间帧字段不可用：%s: %s" % (type(exc).__name__, exc)}
    delta = (vb - va) if cut else (va - vb)
    tol_vol = max(1e-6, abs(vb) * 1e-9)
    if delta <= tol_vol:
        return {"available": False, "verified": False,
                "reason": "体积变化 %.6f mm³ 不大于容差 %.3g，无法反算实际方向" % (delta, tol_vol),
                "volumeDeltaMm3": round(delta, 6)}
    if not cb or not ca:
        return {"available": False, "verified": False,
                "reason": "前后质心不可用，无法反算实际方向"}
    try:
        if cut:
            centroid = [(vb * float(cb[i]) - va * float(ca[i])) / delta for i in range(3)]
        else:
            centroid = [(va * float(ca[i]) - vb * float(cb[i])) / delta for i in range(3)]
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "verified": False,
                "reason": "体积重心计算失败：%s: %s" % (type(exc).__name__, exc)}
    proj = sum((centroid[i] - origin[i]) * n[i] for i in range(3))
    evidence: dict[str, Any] = {
        "method": "volume_weighted_centroid",
        "volumeBeforeMm3": round(vb, 6),
        "volumeAfterMm3": round(va, 6),
        "volumeDeltaMm3": round(delta, 6),
        ("removedCentroidMm" if cut else "addedCentroidMm"): [round(v, 6) for v in centroid],
        "projectionAlongNormalMm": round(proj, 6),
        "toleranceMm": tol_mm,
    }
    if abs(proj) <= tol_mm:
        evidence.update({
            "available": False,
            "verified": False,
            "symmetric": True,
            "reason": "体积重心投影落在草图平面 ±%.3g mm 内（双向对称/退化），无法判定单向实际方向" % tol_mm,
        })
        return evidence
    vec = n if proj > 0 else [-v for v in n]
    evidence.update({
        "available": True,
        "verified": True,
        "symmetric": False,
        "source": "geometry_volume",
        "axis": _world_axis_label(vec),
        "vector": [round(v, 6) for v in vec],
        "signAlongNormal": 1 if proj > 0 else -1,
    })
    return evidence


def _overlap_ratio(a0: float, a1: float, b0: float, b1: float) -> float:
    span = max(abs(b1 - b0), 1e-9)
    inter = max(0.0, min(a1, b1) - max(a0, b0))
    return max(0.0, min(1.0, inter / span))


def _full_section_metrics(profile, frame, body_box) -> dict[str, Any] | None:
    """草图轮廓包围盒对实体在草图 u/v 截面上的覆盖率（判整圈贯穿风险用）。"""
    if not body_box or not isinstance(frame, dict):
        return None
    fb = _profile_local_bbox_mm(profile, frame)
    if not fb:
        return None
    try:
        origin = [float(v) for v in frame["origin_mm"][:3]]
        u = _unit_vec3(frame["u"], "frame.u")
        v = _unit_vec3(frame["v"], "frame.v")
    except Exception:  # noqa: BLE001
        return None
    bu = _box_projection_mm(body_box, origin, u)
    bv = _box_projection_mm(body_box, origin, v)
    if not bu or not bv:
        return None
    pu = (fb["localMinMm"][0], fb["localMaxMm"][0])
    pv = (fb["localMinMm"][1], fb["localMaxMm"][1])
    cov_u = _overlap_ratio(pu[0], pu[1], bu[0], bu[1])
    cov_v = _overlap_ratio(pv[0], pv[1], bv[0], bv[1])
    return {
        "coverageU": round(cov_u, 4),
        "coverageV": round(cov_v, 4),
        "fullFootprint": bool(cov_u >= 0.9 and cov_v >= 0.9),
        "profileLocalBBoxMm": {"min": fb["localMinMm"], "max": fb["localMaxMm"]},
        "bodyProjectionUmm": [round(bu[0], 3), round(bu[1], 3)],
        "bodyProjectionVmm": [round(bv[0], 3), round(bv[1], 3)],
        "bodyBoxSource": body_box.get("source"),
    }


def _estimate_cut_region(profile, frame, actual_reverse: bool, single_sided: bool,
                         end: str, depth_mm: float, body_box) -> dict[str, Any]:
    """预估切除范围：草图轮廓包围盒沿法向扫掠的 AABB + 体积上界（非实际去料）。

    标明 estimateOnly；实际去料量以切除后的 volumeRemovedMm3 为准。
    """
    fb = _profile_local_bbox_mm(profile, frame)
    if not fb or not isinstance(frame, dict):
        return {"available": False, "estimateOnly": True, "reason": "读不到草图轮廓包围范围"}
    try:
        origin = [float(v) for v in frame["origin_mm"][:3]]
        u = _unit_vec3(frame["u"], "frame.u")
        v = _unit_vec3(frame["v"], "frame.v")
        n = _unit_vec3(frame["n"], "frame.n")
    except Exception:  # noqa: BLE001
        return {"available": False, "estimateOnly": True, "reason": "草图空间帧不可用"}
    sign = -1.0 if actual_reverse else 1.0
    depth = abs(float(depth_mm or 0.0))
    through = end in ("through_all", "through_all_both", "up_to_next", "up_to_face",
                      "up_to_body", "up_to_surface")
    if through:
        if not body_box:
            return {"available": False, "estimateOnly": True,
                    "reason": "贯穿/终止条件估算需要实体包围盒，当前读不到实体"}
        bt = _box_projection_mm(body_box, origin, n)
        if not bt:
            return {"available": False, "estimateOnly": True, "reason": "实体包围盒投影失败"}
        if single_sided:
            t_range = (0.0, bt[1]) if sign > 0 else (bt[0], 0.0)
            basis = "profile_bbox_prism_single_to_body_end"
        else:
            t_range = bt
            basis = "profile_bbox_prism_through_body"
    else:
        if single_sided:
            t_range = tuple(sorted((0.0, sign * depth)))
            basis = "profile_bbox_prism_single_depth"
        else:
            t_range = (-depth, depth)
            basis = "profile_bbox_prism_both_sides_depth"
    x0, x1 = fb["localMinMm"][0], fb["localMaxMm"][0]
    y0, y1 = fb["localMinMm"][1], fb["localMaxMm"][1]
    t0, t1 = sorted(t_range)
    corners = []
    for x in (x0, x1):
        for y in (y0, y1):
            for t in (t0, t1):
                corners.append([origin[i] + x * u[i] + y * v[i] + t * n[i] for i in range(3)])
    lo = [min(p[i] for p in corners) for i in range(3)]
    hi = [max(p[i] for p in corners) for i in range(3)]
    vol = max(0.0, x1 - x0) * max(0.0, y1 - y0) * abs(t1 - t0)
    return {
        "available": True,
        "estimateOnly": True,
        "method": "profile_bbox_prism",
        "basis": basis,
        "profileBBoxLocalMm": {"min": fb["localMinMm"], "max": fb["localMaxMm"]},
        "sweepAlongN": {
            "tMinMm": round(t0, 3), "tMaxMm": round(t1, 3),
            "directionSign": int(sign), "singleSided": bool(single_sided),
        },
        "boundsMinMm": [round(v, 3) for v in lo],
        "boundsMaxMm": [round(v, 3) for v in hi],
        "sizeMm": [round(hi[i] - lo[i], 3) for i in range(3)],
        "volumeUpperBoundMm3": round(vol, 3),
        "note": "按草图轮廓包围盒沿法向扫掠的上界估算，非实际去料体积；实际值以 volumeRemovedMm3 为准",
    }


def _edge_circle_geom_mm(edge):
    """边是不是圆/弧 → (centerMm, radiusMm, axis)；读不到返回 None。"""
    try:
        curve = _value(edge, "GetCurve")
        if curve is None or not bool(_value(curve, "IsCircle")):
            return None
        params = None
        for key in ("CircleParams", "get_CircleParams"):
            try:
                params = _value(curve, key)
                break
            except Exception:  # noqa: BLE001
                params = None
        if not params:
            return None
        vals = [float(v) for v in list(params)]
        if len(vals) < 7:
            return None
        center = [vals[0] / MM, vals[1] / MM, vals[2] / MM]
        axis = [vals[3], vals[4], vals[5]]
        radius = vals[6] / MM
        if not (radius > 1e-6) or not all(math.isfinite(v) for v in center[:3] + axis[:3]):
            return None
        return center, radius, axis
    except Exception:  # noqa: BLE001
        return None


def _cut_hole_collision_precheck(doc, profile, frame, depth_mm: float, end: str,
                                 one_way: bool, reverse: bool,
                                 requested_vec: Any = None) -> dict[str, Any]:
    """新增圆孔与既有圆孔/圆槽边碰撞写前预检（只查完整圆轮廓 + 实体圆边）。

    针对实机痛点：M10 圆孔放在 (58,60) 与既有 Ø5@(62,62) 相交，孔口被打断成
    非整圆，随后装饰螺纹失败才发现。这里在 FeatureCut4 之前按圆心距 + 半径和
    判断是否相交，命中直接阻断；确属有意相交可传 allow_hole_collision:true
    （或 skip_cut_precheck:true）放行。
    """
    out: dict[str, Any] = {
        "checked": True,
        "available": False,
        "profileCircles": [],
        "collisions": [],
        "blocked": False,
        "clearanceMm": 0.25,
    }
    if not isinstance(frame, dict) or not frame.get("n"):
        out["reason"] = "缺少草图空间帧，跳过圆孔碰撞预检"
        return out
    try:
        origin = [float(v) for v in frame["origin_mm"][:3]]
        u = _unit_vec3(frame["u"], "frame.u")
        v = _unit_vec3(frame["v"], "frame.v")
        n = _unit_vec3(frame["n"], "frame.n")
    except Exception as exc:  # noqa: BLE001
        out["reason"] = "草图空间帧无效：%s" % exc
        return out

    circles = []
    try:
        sketch_obj = _value(profile, "GetSpecificFeature2")
        segs = _value(sketch_obj, "GetSketchSegments") or []
        if not isinstance(segs, (list, tuple)):
            segs = [segs]
        for seg in segs:
            try:
                try:
                    if bool(_value(seg, "ConstructionGeometry")):
                        continue
                except Exception:  # noqa: BLE001
                    pass
                if not bool(_value(seg, "IsCircle")):
                    continue
                # 实机 GetCenterPoint2 可能返回带 X/Y 的 COM 点对象而非 tuple，
                # 必须走与草图轮廓同一套兼容读取；否则实机每段都被静默跳过。
                c2 = _sketch_seg_point2_mm(seg, "GetCenterPoint2")
                if not c2 or len(c2) < 2:
                    continue
                cx = float(c2[0])
                cy = float(c2[1])
                rr = float(_value(seg, "GetRadius")) / MM
                if rr <= 1e-6:
                    continue
                center_model = [origin[i] + u[i] * cx + v[i] * cy for i in range(3)]
                circles.append({
                    "centerSketchMm": [round(cx, 4), round(cy, 4)],
                    "centerModelMm": [round(x, 4) for x in center_model],
                    "radiusMm": round(rr, 4),
                })
            except Exception:  # noqa: BLE001
                continue
    except Exception as exc:  # noqa: BLE001
        out["reason"] = "读取草图圆段失败：%s" % str(exc)[:120]
        return out
    out["profileCircles"] = circles
    if not circles:
        out["available"] = True
        out["reason"] = "轮廓不是单个/多个完整圆，跳过圆孔碰撞预检"
        return out

    bodies = _solid_bodies(doc)
    if not bodies:
        out["available"] = True
        out["reason"] = "当前没有实体体，无既有孔边可碰"
        return out
    existing = []
    seen = set()
    for body in bodies:
        try:
            edges = _value(body, "GetEdges") or []
            if not isinstance(edges, (list, tuple)):
                edges = [edges]
        except Exception:  # noqa: BLE001
            continue
        for edge in edges:
            geom = _edge_circle_geom_mm(edge)
            if not geom:
                continue
            center, radius, axis = geom
            dot = abs(sum(axis[i] * n[i] for i in range(3)))
            if dot < 0.98:
                continue
            delta = [center[i] - origin[i] for i in range(3)]
            cu = sum(delta[i] * u[i] for i in range(3))
            cv = sum(delta[i] * v[i] for i in range(3))
            cn = sum(delta[i] * n[i] for i in range(3))
            key = (round(radius, 3), round(cu, 2), round(cv, 2), round(cn, 2))
            if key in seen:
                continue
            seen.add(key)
            existing.append({"cu": cu, "cv": cv, "cn": cn,
                             "radiusMm": radius, "centerModelMm": center})
    out["existingCircleCount"] = len(existing)
    if not existing:
        out["available"] = True
        out["reason"] = "实体上没有与轮廓法向平行的既有圆边"
        return out

    through = end not in ("blind",)
    depth = abs(float(depth_mm or 0.0))
    t_min, t_max = -depth - 1.0, depth + 1.0
    if one_way and end == "blind":
        if requested_vec is not None:
            sign = 1.0 if sum(requested_vec[i] * n[i] for i in range(3)) >= 0 else -1.0
        else:
            sign = -1.0 if reverse else 1.0
        t_min, t_max = (-depth - 1.0, 1.0) if sign < 0 else (-1.0, depth + 1.0)
    clearance = float(out["clearanceMm"])
    collisions = []
    for pc in circles:
        for ec in existing:
            cn = ec["cn"]
            if not through and not (t_min - 1e-6 <= cn <= t_max + 1e-6):
                continue
            dist = math.hypot(float(pc["centerSketchMm"][0]) - ec["cu"],
                              float(pc["centerSketchMm"][1]) - ec["cv"])
            if dist < 0.05:
                continue  # 同心孔（沉孔/台阶孔）属有意设计
            gap = dist - (float(pc["radiusMm"]) + ec["radiusMm"])
            if gap < clearance:
                collisions.append({
                    "profileCircle": pc,
                    "existingCircle": {
                        "centerModelMm": [round(x, 4) for x in ec["centerModelMm"]],
                        "radiusMm": round(ec["radiusMm"], 4),
                    },
                    "centerDistanceMm": round(dist, 4),
                    "wallGapMm": round(gap, 4),
                    "intersects": gap < 0,
                    "tooClose": gap >= 0,
                })
    out["available"] = True
    out["collisions"] = collisions
    if collisions:
        out["blocked"] = True
    return out


def _cut_full_section_guard(profile, frame, requested_reverse: bool, single_dir: bool,
                            material_precheck: Any, end: str, depth_mm: float,
                            body_box) -> dict[str, Any]:
    """写前整圈贯穿风险预检（只在能读到实体包围盒时生效，读不到就降级放行）。"""
    if not body_box or not isinstance(frame, dict):
        return {"checked": False, "blocked": False, "reason": "读不到草图空间帧或实体包围盒"}
    metrics = _full_section_metrics(profile, frame, body_box)
    if not metrics:
        return {"checked": False, "blocked": False, "reason": "读不到草图轮廓/实体投影"}
    result: dict[str, Any] = {"checked": True, "blocked": False, "metrics": metrics}
    if not metrics.get("fullFootprint"):
        return result
    origin = [float(v) for v in frame["origin_mm"][:3]]
    n = _unit_vec3(frame["n"], "frame.n")
    bt = _box_projection_mm(body_box, origin, n) or (0.0, 0.0)
    body_len = abs(bt[1] - bt[0])
    region = _estimate_cut_region(profile, frame, requested_reverse, single_dir, end, depth_mm, body_box)
    result["estimatedRemoval"] = region
    sweep = region.get("sweepAlongN") if region.get("available") else None
    covered = abs(float(sweep["tMaxMm"]) - float(sweep["tMinMm"])) if sweep else None
    through_end = end in ("through_all", "through_all_both", "up_to_next", "up_to_face",
                          "up_to_body", "up_to_surface")
    reasons: list[str] = []
    # ① 整圈截面 + 贯穿/切深覆盖整段实体：有把零件切成两半的风险
    if through_end or (covered is not None and body_len > 1e-6 and covered >= 0.95 * body_len):
        reasons.append(
            "轮廓在草图 U/V 两向覆盖实体截面 %.0f%%/%.0f%%，切除沿法向覆盖 %.1f/%.1f mm"
            "（%s），有整圈贯穿/切断实体的风险"
            % (metrics["coverageU"] * 100.0, metrics["coverageV"] * 100.0,
               covered if covered is not None else -1.0, body_len,
               "through/终止条件" if through_end else "盲切深度≥整段"))
    # ② 整圈截面 + 单向请求方向朝空/材料在反向：SW 兜底换向就会切掉整圈
    if (single_dir and isinstance(material_precheck, dict)
            and material_precheck.get("performed")
            and not material_precheck.get("materialAhead")
            and material_precheck.get("anySideHasMaterial")):
        reasons.append(
            "单向请求方向 %s 的样品射线朝空（材料在反向，材料侧=opposite），"
            "整圈轮廓一旦被换向会切掉整圈端面"
            % material_precheck.get("requestedDirection"))
    if reasons:
        result["blocked"] = True
        result["reasons"] = reasons
        result["materialSide"] = _material_side_label(material_precheck)
        result["requestedReverse"] = bool(requested_reverse)
        result["requestedAxis"] = _world_axis_label([-v if requested_reverse else v for v in n])
    return result


def _direction_precheck_report(profile, frame, requested_reverse: bool, used_reverse: bool,
                               cut: bool, material_precheck: Any, used_single: Any,
                               end: str, depth_mm: float, flip_side: bool,
                               body_box, geometry_evidence: Any = None,
                               label_reverse: bool | None = None,
                               label_source: str = "write_arguments") -> dict[str, Any]:
    """P1 方向回执：世界轴/法向/实际方向/材料侧/预估范围；实际方向优先用几何证据。"""
    report: dict[str, Any] = {
        "schema": "p1.direction.v1",
        "available": bool(isinstance(frame, dict) and frame.get("n")),
        "cut": bool(cut),
        "end": end,
        "depthMm": float(depth_mm),
        "oneWay": bool(used_single) if cut else None,
        "flipSide": bool(flip_side),
        "semantics": _direction_semantics_payload(),
    }
    if not report["available"]:
        report["reason"] = "缺少草图空间帧（spatialFrame），无法换算世界轴方向/法向"
        report["materialSide"] = "unknown" if cut else "notApplicable"
        report["actualDirectionSource"] = "unavailable"
        report["actualDirectionVerified"] = False
        report["labelVsGeometry"] = "unverified"
        report["labelReliable"] = None
        return report
    try:
        n = _unit_vec3(frame["n"], "frame.n")
    except Exception:  # noqa: BLE001
        report["available"] = False
        report["reason"] = "草图法向不是有效单位矢量"
        report["materialSide"] = "unknown" if cut else "notApplicable"
        report["actualDirectionSource"] = "unavailable"
        report["actualDirectionVerified"] = False
        report["labelVsGeometry"] = "unverified"
        report["labelReliable"] = None
        return report
    req_vec = [-v if requested_reverse else v for v in n]
    label_rev = bool(used_reverse if label_reverse is None else label_reverse)
    label_vec = [-v if label_rev else v for v in n]
    normal = _vec_axis_obj(n, source=frame.get("source"))
    start_side = "notApplicable"
    if cut:
        start_side = "outside" if flip_side else "inside"
    label_actual = {
        "request": "-n" if label_rev else "+n",
        "reverse": label_rev,
        **_vec_axis_obj(label_vec),
        "source": label_source or "write_arguments",
    }
    report.update({
        "sketchNormal": normal,
        "faceNormal": dict(normal),
        "requested": {
            "request": "-n" if requested_reverse else "+n",
            "reverse": bool(requested_reverse),
            **_vec_axis_obj(req_vec),
        },
        "labelDirection": dict(label_actual),
        "labelSource": label_source or "write_arguments",
        "actual": dict(label_actual),
        "reverseApplied": bool(used_reverse),
        "actualWorldAxis": _world_axis_label(label_vec),
        "materialSide": _material_side_label(material_precheck) if cut else "notApplicable",
        "materialPrecheck": material_precheck if cut else None,
        "startSide": start_side,
        "estimatedRemoval": _estimate_cut_region(
            profile, frame, bool(used_reverse), bool(used_single) if used_single is not None else bool(cut is False),
            end, depth_mm, body_box),
    })
    geo = geometry_evidence if isinstance(geometry_evidence, dict) else None
    if geo is not None:
        report["geometryEvidence"] = geo
    if geo and geo.get("available"):
        try:
            geo_vec = _unit_vec3(geo.get("vector"), "geometryEvidence.vector")
            geo_rev = sum(geo_vec[i] * n[i] for i in range(3)) < 0.0
            geo_obj = _vec_axis_obj(geo_vec)
            label_vec_norm = _unit_vec3(label_actual["vector"], "labelDirection.vector")
            consistent = sum(label_vec_norm[i] * geo_vec[i] for i in range(3)) >= 0.999
            report["actual"] = {
                "request": "-n" if geo_rev else "+n",
                "reverse": bool(geo_rev),
                **geo_obj,
                "source": "geometry_volume",
                "verified": True,
            }
            report["actualWorldAxis"] = geo_obj["axis"]
            report["actualDirectionSource"] = "geometry_volume"
            report["actualDirectionVerified"] = True
            report["labelVsGeometry"] = "consistent" if consistent else "conflict"
            report["labelReliable"] = bool(consistent)
            report["estimatedRemoval"] = _estimate_cut_region(
                profile, frame, bool(geo_rev),
                bool(used_single) if used_single is not None else bool(cut is False),
                end, depth_mm, body_box)
            if not consistent:
                report["warnings"] = [
                    "方向标签与几何证据冲突：标签=%s（%s），实际几何方向=%s（source=geometry_volume）；"
                    "以 volumeRemovedMm3/体积重心与边/剖面回读为准，标签不可靠"
                    % (label_actual.get("axis"), label_actual.get("source"),
                       geo_obj.get("axis"))
                ]
        except Exception as exc:  # noqa: BLE001
            report["labelVsGeometry"] = "unverified"
            report["labelReliable"] = None
            report["actualDirectionSource"] = label_source or "write_arguments"
            report["actualDirectionVerified"] = False
            report["geometryEvidence"] = {"available": False, "verified": False,
                                          "reason": "几何证据解析失败：%s: %s" % (type(exc).__name__, exc)}
    else:
        report["actualDirectionSource"] = label_source or "write_arguments"
        report["actualDirectionVerified"] = False
        report["labelVsGeometry"] = "unverified"
        report["labelReliable"] = None
    return report


def _cut_args(*, single: bool, end1: int, end2: int, depth: float, reverse: bool,
              draft_deg: float, flip_side: bool = False) -> tuple:
    # 同 _extrusion_args：Dchk1 为 True 才应用拔模角，否则 draft_deg 静默无效；
    # reverse 走 Dir（index 2）；index 1 是 FeatureCut4 的 Flip（反侧切除/保留侧），
    # 对应 IExtrudeFeatureData2.FlipSideToCut；Dang1 必须是弧度。
    dchk1 = draft_deg != 0.0
    return (
        single, bool(flip_side), reverse,
        end1, end2,
        depth, depth if not single else 0.0,
        dchk1, False, False, False,
        math.radians(draft_deg), 0.0,
        False, False, False, False,
        False,  # NormalCut
        True, True,
        False, False, False,
        0, 0.0, False,
        True,
    )


def extrude(
    doc,
    sketch_name: str = "",
    depth_mm: float = 10.0,
    end: str = "blind",
    cut: bool = False,
    reverse: bool = False,
    merge: bool = True,
    draft_deg: float = 0.0,
    one_way: bool = False,
    direction: Any = None,
    flip_side: bool = False,
    end_condition: str | None = None,
    end_ref: Any = None,
    up_to: Any = None,
    both_ends: bool = False,
    skip_cut_precheck: bool = False,
    allow_hole_collision: bool = False,
) -> dict[str, Any]:
    """拉伸/切除。cut=True 时用的是切除配方（Sd=False，两侧同端条件）。

    one_way=True（仅 cut 有意义）：优先按**单向**切（Sd=True，只朝草图法向一侧）。
    2026-12-13 实机教训：老配方 Sd=False 且 T1=T2=blind、D1=D2=depth，等于
    从草图两侧各切 depth——三通内孔那一刀因此打穿了对面壁（体积少 8 264 mm³）。
    需要单向开孔时传 one_way=true，或干脆用 end="through_all"。

    flip_side=True（仅 cut 有效）：反侧切除/保留侧切换，映射到 FeatureCut4 的
    第 2 参数 Flip（回读 FlipSideToCut）。False 切轮廓内侧；True 切轮廓外侧、
    保留轮廓内侧（例如“圆柱实体内、草图圆外侧的料切掉”得到两圆柱公共部分）。
    与 reverse（Dir，沿法向换深度方向）互不替代。
    """
    _require_part(doc, "拉伸")
    if flip_side and not cut:
        raise SwError("BAD_REQUEST：flip_side 仅用于切除（cut=true），拉伸方向请用 reverse/direction")
    end = _normalize_extrude_end(end, end_condition)
    cond = END_CONDITIONS[end]
    if both_ends and end != "up_to_next":
        raise SwError("BAD_REQUEST：both_ends 目前只支持 end=up_to_next（双向成形到下一面）")
    ref_input = _validate_end_reference(end, end_ref, up_to)
    is_up_to = end in UP_TO_ENDS
    if end == "blind" and float(depth_mm) <= 0:
        raise SwError("BAD_REQUEST：blind 拉伸/切除需要正的 depth（mm）")

    profile = find_feature(doc, sketch_name) if sketch_name else None
    if sketch_name and profile is None:
        raise _sketch_ref_error(doc, sketch_name, "草图", "extrude")
    if profile is None:
        sketches = [feat for _name, kind, feat in tree_items(doc) if kind == "ProfileFeature"]
        if not sketches:
            raise SwError("NO_ACTIVE_DOC：这个零件里没有草图可拉伸")
        profile = sketches[-1]
    try:
        profile_name = str(_value(profile, "Name"))
    except Exception:  # noqa: BLE001
        profile_name = sketch_name
    spatial_frame = _profile_spatial_frame(profile)
    requested_reverse, resolved_direction = _resolve_spatial_direction(
        reverse, direction, spatial_frame, "+n")
    # 2026-12-30 P1：显式 direction 已解析成世界轴/±n，语义就是单向；老调用不传
    # one_way 时默认双向盲切会把方向标志用反（平板支架实测：请求 +n 却切到 +y 侧）。
    # 这里只对“给了 direction 的 cut”自动按单向处理，老 reverse-only 调用行为不变。
    auto_one_way = bool(cut and direction is not None and not bool(one_way) and not bool(flip_side))
    if auto_one_way:
        one_way = True
    requested_vec = None
    if isinstance(spatial_frame, dict) and spatial_frame.get("n"):
        try:
            nvec = _unit_vec3(spatial_frame["n"], "frame.n")
            sign_req = -1.0 if bool(requested_reverse) else 1.0
            requested_vec = [nvec[i] * sign_req for i in range(3)]
        except Exception:  # noqa: BLE001
            requested_vec = None
    # T30：实体拉伸/切除必须先用建模轮廓闭合；不再把开放轮廓送进
    # FeatureExtrusion3/FeatureCut4 换一个无信息的 COM_NULL。
    # 预检读取失败时降级放行（保持原有行为），不把“读不到”误报成“不闭合”。
    outline_precheck = None
    try:
        outline_precheck = sketch_outline_precheck(profile)
    except Exception:  # noqa: BLE001
        outline_precheck = None
    contour = (outline_precheck or {}).get("contour") or {}
    if contour.get("closed") is False:
        open_count = int(contour.get("openEndpointCount") or 0)
        open_pts = list(contour.get("openEndpoints") or [])
        err = SwError(
            "CONTOUR_NOT_CLOSED：草图 %s 轮廓未闭合（%d 个断口，开放端点：%s）。"
            "请闭合轮廓或修正圆弧/线段端点后重试；未调用拉伸/切除。"
            % (profile_name or "<未命名>", open_count,
               json.dumps(open_pts[:8], ensure_ascii=False))
        )
        err.data = {
            "precheck": "CONTOUR_NOT_CLOSED",
            "sketch": profile_name,
            "operation": "cut" if cut else "extrude",
            "contour": contour,
            "outlinePrecheck": outline_precheck,
        }
        raise err
    profile_geometry = None
    try:
        _precheck_single = (
            bool(one_way) if cut
            else not (end == END_THROUGH_ALL_BOTH or (end == "up_to_next" and both_ends))
        )
        profile_geometry = _profile_geometry_precheck(
            profile, float(depth_mm), float(draft_deg), _precheck_single, end)
    except Exception as exc:  # noqa: BLE001
        profile_geometry = {
            "available": False,
            "reason": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
        }
    if isinstance(profile_geometry, dict) and profile_geometry.get("hasOverlap"):
        _clear_selection(doc)
        overlaps = profile_geometry.get("overlaps") or []
        pairs_txt = "、".join(
            ("轮廓#%s 自交" % (o.get("contours") or ["?"])[0])
            if len(o.get("contours") or []) == 1
            else ("轮廓#%s↔#%s" % tuple((o.get("contours") or [0, 0])[:2]))
            for o in overlaps[:6]
        )
        err = SwError(
            "SKETCH_PROFILE_OVERLAP：草图 %s 有 %d 处轮廓重叠/自交（%s），"
            "未调用 %s。同草图阵列多份轮廓时底边外延会与相邻轮廓相交；"
            "请拆成单个种子轮廓+特征阵列，或缩短/调整冲突轮廓后重试。"
            % (profile_name or "<未命名>", len(overlaps), pairs_txt,
               "FeatureCut4" if cut else "FeatureExtrusion3")
        )
        err.data = {
            "precheck": "SKETCH_PROFILE_OVERLAP",
            "sketch": profile_name,
            "operation": "cut" if cut else "extrude",
            "overlaps": overlaps,
            "contours": profile_geometry.get("contours") or [],
            "draft": profile_geometry.get("draft"),
            "suggestedBaseRangeMm": profile_geometry.get("suggestedBaseRangeMm"),
            "outlinePrecheck": outline_precheck,
        }
        raise err
    if isinstance(profile_geometry, dict) and profile_geometry.get("hasDraftCollapse"):
        _clear_selection(doc)
        draft_rep = profile_geometry.get("draft") or {}
        collapsed = draft_rep.get("collapsedContours") or []
        first = collapsed[0]
        sug = first.get("suggestedBaseRangeMm") or {}
        cidx = first.get("index")
        err = SwError(
            "DRAFT_COLLAPSES_PROFILE：草图 %s 的轮廓#%s 向内拔模 %.4g° 在拉伸深度 %.4g mm 下"
            "最大缩进 %.4f mm，已超过内切圆半径 %.4f mm（缺口 %.4f mm），"
            "继续写只会落 COM_NULL；建议底边长度至少 %.4f mm（上限受相邻轮廓/孔壁间隙限制），"
            "或减小拔模角/拆成单种子+特征阵列。未调用 %s。"
            % (profile_name or "<未命名>", cidx, float(draft_deg), float(depth_mm),
               float(first.get("shrinkMm") or 0.0), float(first.get("inscribedRadiusMm") or 0.0),
               float(first.get("deficitMm") or 0.0),
               float(sug.get("minMm") or 0.0),
               "FeatureCut4" if cut else "FeatureExtrusion3")
        )
        err.data = {
            "precheck": "DRAFT_COLLAPSES_PROFILE",
            "sketch": profile_name,
            "operation": "cut" if cut else "extrude",
            "draft": draft_rep,
            "collapsedContours": collapsed,
            "contours": profile_geometry.get("contours") or [],
            "suggestedBaseRangeMm": first.get("suggestedBaseRangeMm"),
            "outlinePrecheck": outline_precheck,
        }
        raise err
    end_ref_resolved = None
    if end == "up_to_next":
        if not _solid_bodies(doc):
            raise SwError(
                "END_CONDITION_UNRESOLVED：up_to_next 需要已有实体面作为下一面，当前零件没有实体体"
            )
    elif end == "up_to_face":
        end_ref_resolved = _resolve_face_plane_ref(doc, ref_input)
        # P1：拉伸/切除都做终止面方向预检；参考面在草图背后时写前阻断。
        _precheck_face_direction(end_ref_resolved, spatial_frame, bool(requested_reverse))
    elif end == "up_to_body":
        end_ref_resolved = _resolve_body_ref(doc, ref_input)
    material_precheck = None
    hole_collision_precheck = None
    mass_before = None
    mass_after = None
    volume_before = None
    precheck_empty_note = None
    restrict_to_requested = False
    if cut and not skip_cut_precheck and not flip_side:
        try:
            hole_collision_precheck = _cut_hole_collision_precheck(
                doc, profile, spatial_frame, float(depth_mm), end,
                bool(one_way or is_up_to), bool(requested_reverse), requested_vec)
        except Exception as exc:  # noqa: BLE001
            hole_collision_precheck = {
                "checked": False, "available": False,
                "reason": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                "profileCircles": [], "collisions": [], "blocked": False,
            }
        if hole_collision_precheck.get("collisions"):
            if not allow_hole_collision:
                _clear_selection(doc)
                cols = hole_collision_precheck["collisions"]
                first = cols[0]
                pc = first.get("profileCircle") or {}
                ec = first.get("existingCircle") or {}
                text = "、".join(
                    "新孔 r=%s@%s 与既有圆边 r=%s@%s 圆心距 %.2f mm（壁距 %.2f mm）"
                    % ((c.get("profileCircle") or {}).get("radiusMm"),
                       (c.get("profileCircle") or {}).get("centerSketchMm"),
                       (c.get("existingCircle") or {}).get("radiusMm"),
                       (c.get("existingCircle") or {}).get("centerModelMm"),
                       float(c.get("centerDistanceMm") or 0.0),
                       float(c.get("wallGapMm") or 0.0))
                    for c in cols[:4]
                )
                err = SwError(
                    "CUT_HOLE_COLLISION：草图 %s 的新增圆孔与既有圆孔/圆槽边相交或过近"
                    "（%d 处）：%s。继续切会把孔口打断成非整圆、后续装饰螺纹/孔口标注会失败。"
                    "请先调整孔位/孔径或改为有意的相贯结构；确属有意相交时传 "
                    "allow_hole_collision:true 放行。未调用 FeatureCut4。"
                    % (profile_name or "<未命名>", len(cols), text)
                )
                err.data = {
                    "precheck": "CUT_HOLE_COLLISION",
                    "sketch": profile_name,
                    "operation": "cut",
                    "collisions": cols,
                    "profileCircles": hole_collision_precheck.get("profileCircles") or [],
                    "firstCollision": {"profileCircle": pc, "existingCircle": ec},
                    "suggestedArgs": {"allow_hole_collision": True},
                    "message": "新增圆孔与既有圆孔/圆槽边相交或过近；调整孔位/孔径，或有意相交时传 allow_hole_collision:true",
                }
                raise err
            hole_collision_precheck["allowedByOverride"] = True
    if cut and not skip_cut_precheck:
        try:
            material_precheck = _cut_material_precheck(
                doc, profile, spatial_frame, bool(requested_reverse),
                bool(one_way or is_up_to), bool(flip_side))
        except Exception as exc:  # noqa: BLE001
            material_precheck = {
                "performed": False, "method": "SelectByRay",
                "reason": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
            }
    if cut or spatial_frame is not None:
        # 零去料复核不依赖朝料预检：即使 skip_cut_precheck=true 也要记切除前状态；
        # extrude 也记一份，用于体积+质心反算实际拉伸方向（纯标签不可靠时兜底证据）。
        mass_before = _try_mass_state(doc)
        if cut and mass_before is not None:
            volume_before = mass_before.get("volumeMm3")
    body_box_before = _body_box_safe(doc) if cut else None
    if isinstance(material_precheck, dict) and material_precheck.get("performed"):
        # P0（2026-12-28 壳体_v4 回填）：朝料采样预检只提示不阻断。
        # 只削边角/薄小残留时，草图点与形心样品射线可能全部落在实体外而判空，
        # 但真实切除是合法的；若在此硬拦会误伤。是否真去料改由切除后的
        # CUT_ZERO_REMOVAL 体积复核兜底；单向/终止条件切除遇到“请求方向判空”
        # 时只按请求方向试切，不再自动尝试反向，避免偏好把料切到对面。
        if not material_precheck.get("anySideHasMaterial"):
            precheck_empty_note = (
                "朝料预检：请求方向与反向的样品射线均未命中实体（样品 %s 个）；"
                "可能为只削边角/薄残留，已继续切除"
                % material_precheck.get("sampleCount"))
            restrict_to_requested = bool(one_way or is_up_to)
        elif bool(one_way or is_up_to) and not material_precheck.get("materialAhead"):
            precheck_empty_note = (
                "朝料预检：请求方向 %s 的样品射线未命中实体（反向有料，样品 %s 个）；"
                "可能为只削边角/薄残留，不自动换向，只按请求方向试切"
                % (material_precheck.get("requestedDirection"),
                   material_precheck.get("sampleCount")))
            restrict_to_requested = True
    # 2026-12-30 P1：显式 direction 的世界轴写前材料侧校验。请求方向朝空、反向有料时
    # 直接阻断（老 reverse-only 调用仍保持只提示不阻断，避免误伤削边角）；
    # skip_cut_precheck=true 可显式跳过本预检（写后几何回执/零去料回滚仍生效）。
    if (cut and direction is not None and not skip_cut_precheck and not flip_side
            and bool(one_way or is_up_to) and isinstance(material_precheck, dict)
            and material_precheck.get("performed")
            and material_precheck.get("anySideHasMaterial")
            and not material_precheck.get("materialAhead")
            and material_precheck.get("oppositeMaterialAhead")):
        _clear_selection(doc)
        req_axis = _world_axis_label(requested_vec) if requested_vec else None
        err = SwError(
            "CUT_DIRECTION_MISMATCH：显式 direction=%r 解析后的世界方向 %s（%s）前方样品射线未命中实体，"
            "反向有料（样品 %s 个：请求方向命中 %s，反向命中 %s）；未调用 FeatureCut4。"
            "请把 direction 改成反向世界轴/矢量（或 reverse=%s），确为只削边角时传 skip_cut_precheck=true。"
            % (direction, req_axis, json.dumps([round(v, 6) for v in (requested_vec or [])]),
               material_precheck.get("sampleCount"), material_precheck.get("requestedHitCount"),
               material_precheck.get("oppositeHitCount"), "false" if requested_reverse else "true")
        )
        err.data = {
            "precheck": "CUT_DIRECTION_MISMATCH",
            "operation": "cut",
            "sketch": profile_name,
            "requestedDirectionInput": direction,
            "requestedWorldAxis": req_axis,
            "requestedVector": [round(v, 6) for v in (requested_vec or [])],
            "materialPrecheck": material_precheck,
            "autoOneWay": auto_one_way,
        }
        raise err
    full_section_guard = None
    if cut and not skip_cut_precheck and not flip_side:
        # P1（2026-12-28 壳体_v4 回填）：整圈贯穿/整面换向风险写前阻断。
        # 只在能读到实体包围盒且轮廓确实覆盖整圈截面时触发；显式 skip_cut_precheck
        # 可跳过（仍保留下面的体积复核/零去料回滚）。
        try:
            full_section_guard = _cut_full_section_guard(
                profile, spatial_frame, bool(requested_reverse),
                bool(one_way or is_up_to), material_precheck, end,
                float(depth_mm), body_box_before)
        except Exception as exc:  # noqa: BLE001
            full_section_guard = {
                "checked": False, "blocked": False,
                "reason": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
            }
        if full_section_guard.get("blocked"):
            _clear_selection(doc)
            reasons = "；".join(full_section_guard.get("reasons") or [])
            err = SwError(
                "CUT_FULL_SECTION_RISK：整圈贯穿/换向风险，未调用 FeatureCut4。%s"
                "（草图 %s，请求方向 %s，材料侧=%s，预估去料范围 %s）。"
                "请核对 reverse/direction 与材料侧，或把轮廓改小/分段切；"
                "若确需整圈贯穿或整面切除，显式传 skip_cut_precheck=true 跳过本预检"
                "（切除后的体积复核/零去料回滚仍生效）。"
                % (reasons, profile_name or "<未命名>",
                   full_section_guard.get("requestedAxis"),
                   full_section_guard.get("materialSide"),
                   json.dumps((full_section_guard.get("estimatedRemoval") or {}).get("sizeMm"),
                              ensure_ascii=False)))
            err.data = {
                "precheck": "CUT_FULL_SECTION_RISK",
                "operation": "cut",
                "sketch": profile_name,
                "fullSection": full_section_guard,
                "materialPrecheck": material_precheck,
            }
            raise err
    solid_count_before = _solid_count_safe(doc)
    _select_profile_and_reference(doc, profile, end_ref_resolved)
    depth = float(depth_mm) * MM
    fm = doc.FeatureManager
    feature = None
    attempts: list[str] = []
    used_reverse = bool(requested_reverse)
    used_single = None
    used_method = ""
    used_flip_side = bool(flip_side) and bool(cut)
    if cut:
        end1 = END_THROUGH_ALL if cond == END_THROUGH_ALL_BOTH else cond
        # 面上草图（sketch_on_face）的法向指向实体外，through_all 朝外切不到
        # 任何料——SW 直接返回空（真机实测）。reverse（Dir=T）对 cut4 无效，
        # 材料在内侧时靠下面的 through_all 兜底（盲切到包围盒最大尺寸）。
        if is_up_to:
            combos = (((True, bool(requested_reverse)),) if restrict_to_requested
                      else ((True, bool(requested_reverse)), (True, not bool(requested_reverse))))
        elif cond == END_THROUGH_ALL_BOTH:
            combos = ((False, False), (False, True))
        elif one_way:
            # 单向优先：Sd=True 时 D2/T2 不生效，只朝法向一侧切。
            # 预检判请求方向朝空但可能是边角/薄残留时，只试请求方向，不再换向兜底。
            combos = (((True, False),) if restrict_to_requested
                      else ((True, False), (True, True), (False, False), (False, True)))
        else:
            combos = ((False, False), (True, False), (False, True), (True, True))
        for single, rev in combos:
            end2 = end1 if not single else END_BLIND
            actual_rev = bool(rev) if is_up_to else bool(rev or requested_reverse)
            if is_up_to and attempts:
                # 失败尝试可能消费选择集，重试前重选草图 + 终止参考。
                _select_profile_and_reference(doc, profile, end_ref_resolved)
            # 标签要打**实际**传下去的 Dir（rev or reverse），否则日志会骗人：
            # 2026-12-13 三通管单向切调 reverse=true 成功，method 却写 reverse=False。
            attempts.append(f"FeatureCut4(single={single}, end={end}, d={float(depth_mm):g}mm, reverse={actual_rev}, flip_side={used_flip_side})")
            feature = _value(
                fm, "FeatureCut4",
                *_cut_args(single=single, end1=end1, end2=end2,
                           depth=depth, reverse=actual_rev, draft_deg=draft_deg,
                           flip_side=used_flip_side),
            )
            if feature is not None:
                used_reverse = actual_rev
                used_single = bool(single)
                used_method = "cut"
                break
        if feature is None and restrict_to_requested:
            _clear_selection(doc)
            pre_txt = json.dumps(material_precheck, ensure_ascii=False, separators=(",", ":"))
            empty_axis = _world_axis_label(requested_vec) if requested_vec else None
            empty_diag = _cut_empty_diagnosis(material_precheck, empty_axis, requested_vec)
            sample_preview = [
                {"pointMm": s.get("pointMm"), "requestedHit": s.get("requestedHit"),
                 "oppositeHit": s.get("oppositeHit")}
                for s in (empty_diag.get("samplePoints") or [])[:6]
            ]
            err = SwError(
                "CUT_DIRECTION_EMPTY：朝料预检请求方向样品未命中，且按请求方向未生成切除特征；"
                "已禁止自动换向与 through_all 兜底（草图 %s，尝试：%s）。"
                "诊断[%s]：%s 采样命中：请求方向 %s/%s，反向 %s；采样点(前%s个)：%s。"
                "建议：%s；确为只削边角/薄残留时可显式 skip_cut_precheck=true 跳过采样提示"
                "（切除后体积复核仍执行）｜预检=%s"
                % (profile_name or "<未命名>", "；".join(attempts),
                   empty_diag.get("code"), empty_diag.get("summary"),
                   material_precheck.get("requestedHitCount") if isinstance(material_precheck, dict) else "?",
                   material_precheck.get("sampleCount") if isinstance(material_precheck, dict) else "?",
                   material_precheck.get("oppositeHitCount") if isinstance(material_precheck, dict) else "?",
                   min(6, len(empty_diag.get("samplePoints") or [])),
                   json.dumps(sample_preview, ensure_ascii=False, separators=(",", ":")),
                   "；".join(empty_diag.get("suggestedActions") or []), pre_txt))
            err.data = {
                "precheck": "CUT_DIRECTION_EMPTY",
                "operation": "cut",
                "sketch": profile_name,
                "materialPrecheck": material_precheck,
                "samples": empty_diag.get("samplePoints") or [],
                "diagnosis": empty_diag,
                "attempts": list(attempts),
                "requestedWorldAxis": empty_axis,
                "requestedVector": [round(v, 6) for v in requested_vec] if requested_vec else None,
                "restrictedToRequestedDirection": True,
            }
            raise err
        if feature is None and end == "through_all":
            # through_all 全部落空时，退回盲切并把深度取到实体包围盒最大尺寸
            # （切得比实体深没有副作用，等价于"贯穿"）。真机实测：面上草图
            # 的 cut4 只能朝面法向（向外）切——Dir/Flip/负深度/mid_plane/
            # NormalCut 全试过都拿不到朝内的料；材料在内侧时（如顶面打
            # 通孔）此兜底也会落空，报下面的明确错误。
            try:
                box = part_box_mm(doc) or {}
                size = box.get("size_mm") or [0, 0, 0]
                fallback = max(size) or 10.0
            except Exception:  # noqa: BLE001
                fallback = 10.0
            attempts.append(f"FeatureCut4(single=False, end=blind, d={fallback:g}mm, reverse=False, flip_side={used_flip_side}, through_all 兜底)")
            feature = _value(
                fm, "FeatureCut4",
                *_cut_args(single=False, end1=END_BLIND, end2=END_BLIND,
                           depth=fallback * MM, reverse=False, draft_deg=draft_deg,
                           flip_side=used_flip_side),
            )
            used_reverse = False
            used_single = False
            used_method = "through_all_blind_fallback"
            if feature is None:
                raise SwError(
                    "COM_NULL：面上草图的切除只能朝面法向（向外）切，材料在"
                    "法向内侧时（如顶面打通孔）切不到料。对策：在材料另一侧的"
                    "面上画草图再切，或改用基准面草图；" + "；".join(attempts)
                )
    else:
        if cond == END_THROUGH_ALL_BOTH:
            end1, end2, single = END_THROUGH_ALL, END_THROUGH_ALL, False
        elif end == "up_to_next" and both_ends:
            end1, end2, single = END_UP_TO_NEXT, END_UP_TO_NEXT, False
        else:
            end1, end2, single = cond, END_BLIND, True
        attempts.append(
            f"FeatureExtrusion3(end={end}, single={single}, d={float(depth_mm):g}mm, draft={float(draft_deg):g}deg, reverse={bool(used_reverse)}, merge={bool(merge)})"
        )
        feature = _value(
            fm, "FeatureExtrusion3",
            *_extrusion_args(single=single, end1=end1, end2=end2, depth=depth,
                             reverse=used_reverse, merge=merge, draft_deg=draft_deg),
        )
        used_single = bool(single)
        used_method = "extrude"
    if feature is None:
        if is_up_to:
            _clear_selection(doc)
            raise SwError(
                "END_CONDITION_UNRESOLVED：SW 没有生成终止条件特征（"
                + "；".join(attempts)
                + "）。可能原因：拉伸方向没有下一面/参考面不在前方/参考体不可达/"
                "轮廓未闭合或与终止条件不相容"
            )
        try:
            hint = _cut_failure_hint(doc, cut)
        except Exception:  # noqa: BLE001
            hint = ""
        raise SwError(
            "COM_NULL：SW 没有生成特征（" + "；".join(attempts) + "）。"
            "常见原因：草图没有封闭轮廓、草图被别的特征吃掉、或选中的不是草图"
            + ("｜现场：" + hint if hint else "")
        )
    # 不再做前后树差集：`feature_names` 每次都是整棵树（含实体文件夹子特征），
    # 2026-12-10 实测一个盒子件上读一次 ~80 s，两次就把拉伸拖到 158 s。
    name = ""
    feat = None
    try:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
        if feat is not None:
            name = str(_value(feat, "Name"))
    except Exception:  # noqa: BLE001
        feat = None
    try:
        feat_type = str(_value(feat, "GetTypeName2")) if feat is not None else ""
    except Exception:  # noqa: BLE001
        feat_type = ""
    volume_after = None
    volume_removed = None
    zero_removal = None
    if cut or spatial_frame is not None:
        mass_after = _try_mass_state(doc)
        if cut and mass_after is not None:
            volume_after = mass_after.get("volumeMm3")
    if cut:
        if volume_before is not None and volume_after is not None:
            volume_removed = volume_before - volume_after
            tol = max(1e-6, abs(volume_before) * 1e-9)
            zero_removal = bool(volume_removed <= tol)
            if zero_removal:
                rolled = _rollback_created_feature(doc, name)
                _clear_selection(doc)
                pre_txt = ("；朝料预检=%s" % json.dumps(
                    material_precheck, ensure_ascii=False, separators=(",", ":"))
                           if material_precheck is not None else "")
                err = SwError(
                    "CUT_ZERO_REMOVAL：切除后体积未减少（%.4f → %.4f mm³，去料 %.4f mm³，"
                    "容差 %.4g），已回滚新建特征 %s。方向可能朝空、轮廓落在已有孔口内，"
                    "或刀与边界相切是零厚度；请核对 reverse/direction 与草图位置%s"
                    % (volume_before, volume_after, volume_removed, tol,
                       name or "<未命名>", pre_txt))
                err.data = {
                    "precheck": "CUT_ZERO_REMOVAL",
                    "operation": "cut",
                    "sketch": profile_name,
                    "featureName": name,
                    "rolledBack": rolled,
                    "volumeBeforeMm3": round(volume_before, 6),
                    "volumeAfterMm3": round(volume_after, 6),
                    "volumeRemovedMm3": round(volume_removed, 6),
                    "materialPrecheck": material_precheck,
                }
                raise err
    # 2026-12-30 P1：写后几何方向复核。SW 的 FeatureCut4 Dir 在单向盲切下曾出现
    # “请求 -y、实际去料在 +y 侧”的标签反转；这里用前后体积+质心反算的真实去料
    # 方向与 requested_vec 点积比较，方向相反立即删除本次新特征并回滚报错，
    # 绝不让切错侧的几何留在文档里（回包/异常都带 requested/actual/volumeRemoved/centroid）。
    geometry_evidence_early = _direction_geometry_evidence(
        mass_before, mass_after, spatial_frame, bool(cut))
    cut_dir_align = None
    direction_retry_info = None
    if (cut and requested_vec is not None and direction is not None
            and geometry_evidence_early.get("available")
            and (bool(one_way) or bool(is_up_to))):
        def _alignment_with_requested(ev: dict[str, Any]) -> float | None:
            try:
                ev_vec = [float(v) for v in ev.get("vector")[:3]]
                rv = _unit_vec3(requested_vec, "requested_vec")
                ev_u = _unit_vec3(ev_vec, "actual_vec")
                return sum(rv[i] * ev_u[i] for i in range(3))
            except Exception:  # noqa: BLE001
                return None

        cut_dir_align = _alignment_with_requested(geometry_evidence_early)
        if cut_dir_align is not None and cut_dir_align < -0.1:
            first_ev = geometry_evidence_early
            first_name = name
            first_align = cut_dir_align
            first_volume_removed = volume_removed
            first_centroid = first_ev.get("removedCentroidMm") or first_ev.get("addedCentroidMm")
            # 写后几何发现显式 direction 对应的 COM reverse 落反：不把反向结果留在文档，
            # 但如果写前材料预检没有禁止换向，则按同一“请求方向”再修正一次 COM reverse，
            # 用前后体积+质心验证最终几何是否真等于请求方向；重试与首试都写进回执，非静默反向。
            retry_allowed = (not restrict_to_requested and not flip_side
                             and used_single is not None)
            rolled_first = _rollback_created_feature(doc, first_name)
            if not rolled_first:
                retry_allowed = False
            _clear_selection(doc)
            if retry_allowed:
                _select_profile_and_reference(doc, profile, end_ref_resolved)
                alt_rev = not bool(used_reverse)
                end1_retry = END_THROUGH_ALL if cond == END_THROUGH_ALL_BOTH else cond
                end2_retry = end1_retry if used_single else END_BLIND
                attempts.append(
                    "direction-retry: FeatureCut4(single=%s, end=%s, d=%gmm, reverse=%s, flip_side=%s)"
                    % (bool(used_single), end, float(depth_mm), alt_rev, used_flip_side))
                retry_feature = _value(
                    fm, "FeatureCut4",
                    *_cut_args(single=bool(used_single), end1=end1_retry, end2=end2_retry,
                               depth=depth, reverse=alt_rev, draft_deg=draft_deg,
                               flip_side=used_flip_side),
                )
                if retry_feature is not None:
                    feature = retry_feature
                    name = str(_value(feature, "Name") or "")
                    feat = feature
                    try:
                        feat_type = str(_value(feat, "GetTypeName2"))
                    except Exception:  # noqa: BLE001
                        feat_type = ""
                    used_reverse = alt_rev
                    mass_after = _try_mass_state(doc)
                    if mass_after is not None:
                        volume_after = mass_after.get("volumeMm3")
                    if volume_before is not None and volume_after is not None:
                        volume_removed = volume_before - volume_after
                        tol = max(1e-6, abs(volume_before) * 1e-9)
                        zero_removal = bool(volume_removed <= tol)
                    geometry_evidence_early = _direction_geometry_evidence(
                        mass_before, mass_after, spatial_frame, bool(cut))
                    retry_align = _alignment_with_requested(geometry_evidence_early)
                    accepted = (retry_align is not None and retry_align > 0.1
                                and not bool(zero_removal))
                    direction_retry_info = {
                        "attempted": True,
                        "reason": "post_write_geometry_conflict",
                        "firstFeature": first_name,
                        "firstRolledBack": bool(rolled_first),
                        "firstReverse": bool(not alt_rev),
                        "firstActualVector": first_ev.get("vector"),
                        "firstActualWorldAxis": first_ev.get("axis"),
                        "firstDirectionAlignment": round(first_align, 6),
                        "firstVolumeRemovedMm3": (round(float(first_volume_removed), 6)
                                                  if first_volume_removed is not None else None),
                        "firstRemovedCentroidMm": first_centroid,
                        "retryReverse": bool(alt_rev),
                        "retryFeature": name,
                        "retryActualVector": geometry_evidence_early.get("vector"),
                        "retryActualWorldAxis": geometry_evidence_early.get("axis"),
                        "retryDirectionAlignment": (round(retry_align, 6)
                                                   if retry_align is not None else None),
                        "retryVolumeRemovedMm3": (round(float(volume_removed), 6)
                                                  if volume_removed is not None else None),
                        "zeroRemoval": bool(zero_removal),
                        "accepted": bool(accepted),
                    }
                    if accepted:
                        cut_dir_align = retry_align
                    else:
                        _rollback_created_feature(doc, name)
                        _clear_selection(doc)
                else:
                    direction_retry_info = {
                        "attempted": True,
                        "reason": "post_write_geometry_conflict",
                        "firstFeature": first_name,
                        "firstRolledBack": bool(rolled_first),
                        "firstActualVector": first_ev.get("vector"),
                        "firstActualWorldAxis": first_ev.get("axis"),
                        "firstDirectionAlignment": round(first_align, 6),
                        "firstVolumeRemovedMm3": (round(float(first_volume_removed), 6)
                                                  if first_volume_removed is not None else None),
                        "firstRemovedCentroidMm": first_centroid,
                        "retryReverse": bool(not used_reverse),
                        "retryFeature": None,
                        "accepted": False,
                    }
            else:
                direction_retry_info = {
                    "attempted": False,
                    "reason": ("precheck_restricted_to_requested_direction"
                               if restrict_to_requested else
                               ("flip_side" if flip_side else "single_direction_unknown")),
                    "firstFeature": first_name,
                    "firstRolledBack": bool(rolled_first),
                    "firstActualVector": first_ev.get("vector"),
                    "firstActualWorldAxis": first_ev.get("axis"),
                    "firstDirectionAlignment": round(first_align, 6),
                    "firstVolumeRemovedMm3": (round(float(first_volume_removed), 6)
                                              if first_volume_removed is not None else None),
                    "firstRemovedCentroidMm": first_centroid,
                    "accepted": False,
                }
            if cut_dir_align is None or cut_dir_align < -0.1 or bool(zero_removal):
                ev = geometry_evidence_early if direction_retry_info.get("retryFeature") is None \
                    else first_ev
                centroid = ev.get("removedCentroidMm") or ev.get("addedCentroidMm")
                req_axis = _world_axis_label(requested_vec)
                act_axis = ev.get("axis")
                suggested_vec = ev.get("vector")
                err = SwError(
                    "CUT_DIRECTION_GEOMETRY_CONFLICT：切除后几何回执显示实际去料方向与请求方向相反"
                    "（requested=%s %s，actual=%s %s，夹角余弦 %.3f，去料 %.4f mm³，质心 %s）；"
                    "已回滚新建特征 %s。可执行建议：把 direction 改为 %s（矢量 %s），"
                    "或直接去掉 direction 使用该平面的默认切割方向（本轮首试实际去料在 %s 侧）；"
                    "若已按实际几何方向切对但只是零去料/薄残留，请核对草图位置或传 skip_cut_precheck=true。"
                    % (req_axis, json.dumps([round(v, 6) for v in requested_vec]), act_axis,
                       json.dumps(ev.get("vector")), cut_dir_align, float(volume_removed or 0.0),
                       json.dumps([round(v, 4) for v in centroid] if centroid else None),
                       name or first_name or "<未命名>", act_axis,
                       json.dumps(suggested_vec), act_axis)
                )
                err.data = {
                    "precheck": "CUT_DIRECTION_GEOMETRY_CONFLICT",
                    "operation": "cut",
                    "sketch": profile_name,
                    "featureName": first_name or name,
                    "rolledBack": bool(rolled_first),
                    "requestedWorldAxis": req_axis,
                    "requestedVector": [round(v, 6) for v in requested_vec],
                    "actualWorldAxis": act_axis,
                    "actualVector": ev.get("vector"),
                    "directionAlignment": round(cut_dir_align, 6),
                    "volumeRemovedMm3": round(float(volume_removed or 0.0), 6),
                    "removedCentroidMm": centroid,
                    "geometryEvidence": ev,
                    "materialPrecheck": material_precheck,
                    "autoOneWay": auto_one_way,
                    "suggestedDirectionVector": suggested_vec,
                    "suggestedDirectionWorldAxis": act_axis,
                    "suggestedActions": [
                        "把 direction 改为 %s（矢量 %s）" % (act_axis, json.dumps(suggested_vec)),
                        "或去掉 direction 使用该平面的默认切割方向（本轮首试实际去料在 %s 侧）" % act_axis,
                    ],
                    "directionRetry": direction_retry_info,
                }
                raise err
    readback_rev = _read_definition_reverse(feat)
    readback_flip = _read_definition_flip_side(feat) if cut else None
    readback_draft = _read_definition_draft_info(feat)
    flip_verified = readback_flip is not None
    flip_consistent = (bool(readback_flip) == bool(used_flip_side)) if flip_verified else None
    end_readback = None
    end_verified = None
    end_ref_verified = None
    end_verify_reasons: list[str] = []
    geom_readback = None
    if is_up_to:
        end_readback = _read_extrusion_end_info(feat, doc)
        cond_ok = False
        ref_ok = True
        ref_checkable = False
        if end_readback.get("available"):
            fwd = (end_readback.get("forward") or {}).get("code")
            rev = (end_readback.get("reverse") or {}).get("code")
            if both_ends:
                cond_ok = (fwd == cond and rev == cond)
            else:
                cond_ok = (fwd == cond or rev == cond)
            if not cond_ok:
                end_verify_reasons.append(
                    "端条件回读不一致：期望 %s(%d)，回读 forward=%r reverse=%r"
                    % (end, cond, fwd, rev)
                )
            if end in ("up_to_face", "up_to_body"):
                refs = end_readback.get("references") or {}
                entities = [
                    (refs.get(k) or {}).get("entity") for k in ("forward", "reverse")
                ]
                ref_errors = [e for e in (end_readback.get("errors") or [])
                              if "GetEndConditionReference" in e]
                if not ref_errors:
                    ref_checkable = True
                    ref_ok = any(
                        isinstance(v, dict) and bool(v.get("name") or v.get("type"))
                        for v in entities
                    )
                    if not ref_ok:
                        end_verify_reasons.append(
                            "终止参考回读为空：期望有参考实体，%s" % (entities,)
                        )
                end_ref_verified = bool(ref_ok) if ref_checkable else None
        else:
            end_verify_reasons.append(
                "端条件回读不可用：%s" % (end_readback.get("error") or "unknown")
            )
        try:
            geom_readback = geometry_snapshot(doc)
        except Exception as exc:  # noqa: BLE001
            geom_readback = {"massError": "%s: %s" % (type(exc).__name__, exc)}
        if "volume_mm3" not in geom_readback:
            end_verify_reasons.append(
                "体积回读失败：%s" % (geom_readback.get("massError") or geom_readback,)
            )
        end_verified = bool(
            end_readback.get("available") and cond_ok and ref_ok
            and "volume_mm3" in geom_readback
        )
        if not end_verified:
            removed = _rollback_created_feature(doc, name)
            _clear_selection(doc)
            raise SwError(
                "END_CONDITION_VERIFY_FAILED：终止条件写后回读未通过（%s）；"
                "已回滚 %s"
                % ("；".join(end_verify_reasons), removed or name or "新特征")
            )
    dir_report = spatial.readback_direction(
        bool(requested_reverse), used_reverse, readback_rev, spatial_frame, "+n",
        source=("feature_definition" if readback_rev is not None else "write_arguments"))
    dir_report = spatial.apply_resolved_direction(dir_report, resolved_direction)
    if (cut and direction_retry_info and direction_retry_info.get("accepted")
            and cut_dir_align is not None and cut_dir_align > 0.1):
        # 显式 direction 经“写后几何冲突→COM reverse 修正重试”后已按请求方向落盘：
        # 此时 old reverse 布尔相对 n 的符号约定不成立于该平面，方向回执以几何一致为准。
        dir_report["directionFlipped"] = False
        if isinstance(dir_report.get("direction"), dict):
            dir_report["direction"]["flipped"] = False
            dir_report["direction"]["reversed"] = False
    solid_count_after = _solid_count_safe(doc)
    solid_count_delta = (
        int(solid_count_after) - int(solid_count_before)
        if solid_count_after is not None and solid_count_before is not None else None)
    out = {
        "op": "cut" if cut else "extrude",
        "name": name,
        "type": feat_type,
        "sketch": profile_name,
        "end": end,
        "depth_mm": float(depth_mm),
        "draftDeg": float(draft_deg),
        "draftApplied": bool(draft_deg != 0.0),
        "draftReadback": readback_draft,
        "draftReadbackDeg": readback_draft.get("draftDeg"),
        "draftReadbackVerified": bool(readback_draft.get("available")),
        "reverse": bool(reverse),
        "requestedReverse": bool(requested_reverse),
        "actualReverse": bool(used_reverse),
        "comReverse": bool(used_reverse),
        "solidCountBefore": solid_count_before,
        "solidCountAfter": solid_count_after,
        "solidCountDelta": solid_count_delta,
        "actualSingle": used_single,
        "single": used_single,
        "directionMethod": used_method,
        "merge": bool(merge) and not cut,
        "oneWay": bool(one_way) and bool(cut),
        "directionAutoOneWay": bool(auto_one_way),
        "flipSide": bool(flip_side),
        "requestedFlipSide": bool(flip_side),
        "actualFlipSide": bool(used_flip_side),
        "readbackFlipSide": readback_flip,
        "flipSideVerified": flip_verified,
        "flipSideConsistent": flip_consistent,
        "method": attempts[-1],
        "direction": dir_report["direction"],
        "directionFlipped": dir_report["directionFlipped"],
        "directionVerified": dir_report["directionVerified"],
        "directionSource": dir_report["directionSource"],
        "readbackReverse": dir_report["readbackReverse"],
        "readbackConsistent": dir_report["readbackConsistent"],
    }
    if spatial_frame is not None:
        out["spatialFrame"] = spatial_frame
    if outline_precheck is not None:
        _c = outline_precheck.get("contour") or {}
        out["contourPrecheck"] = {
            "closed": _c.get("closed"),
            "openEndpointCount": int(_c.get("openEndpointCount") or 0),
            "segmentCount": outline_precheck.get("segmentCount"),
            "constructionCount": outline_precheck.get("constructionCount"),
            "unreadableSegmentCount": outline_precheck.get("unreadableSegmentCount"),
        }
    if isinstance(profile_geometry, dict) and profile_geometry.get("available"):
        out["profilePrecheck"] = {
            "contourCount": len(profile_geometry.get("contours") or []),
            "contours": profile_geometry.get("contours") or [],
            "overlaps": profile_geometry.get("overlaps") or [],
            "draft": profile_geometry.get("draft"),
        }
    if resolved_direction is not None:
        out["directionInput"] = direction
        out["directionResolved"] = resolved_direction
    if is_up_to:
        out["bothEnds"] = bool(both_ends)
        out["endRef"] = ref_input
        out["endConditionReadback"] = end_readback
        out["endConditionVerified"] = end_verified
        out["endReferenceVerified"] = end_ref_verified
        if geom_readback:
            out.update(geom_readback)
    if cut and material_precheck is not None:
        out["materialPrecheck"] = material_precheck
    if cut:
        out["cutPrecheckPolicy"] = (
            "skipped" if skip_cut_precheck
            else ("block_explicit_direction" if direction is not None else "warn"))
    if cut and full_section_guard is not None:
        out["fullSectionGuard"] = full_section_guard
    if cut and hole_collision_precheck is not None:
        out["holeCollisionPrecheck"] = hole_collision_precheck
    if cut and volume_before is not None and volume_after is not None:
        out["volumeBeforeMm3"] = round(volume_before, 6)
        out["volumeAfterMm3"] = round(volume_after, 6)
        out["volumeRemovedMm3"] = round(volume_removed, 6)
        out["zeroRemoval"] = bool(zero_removal)
    elif (not cut) and mass_before is not None and mass_after is not None:
        vb_add = float(mass_before.get("volumeMm3"))
        va_add = float(mass_after.get("volumeMm3"))
        out["volumeBeforeMm3"] = round(vb_add, 6)
        out["volumeAfterMm3"] = round(va_add, 6)
        out["volumeAddedMm3"] = round(va_add - vb_add, 6)
    # P1 方向回执：世界轴方向 / 面法向 / 实际方向 / 材料侧 / 预估范围。
    # 实际方向优先用前后体积+质心反算的几何证据；标签只作回退并在冲突时标 labelReliable=false。
    geometry_evidence = geometry_evidence_early
    label_reverse = (dir_report.get("readbackReverse")
                     if dir_report.get("readbackReverse") is not None
                     else bool(used_reverse))
    dp = _direction_precheck_report(
        profile, spatial_frame, bool(requested_reverse), bool(used_reverse),
        bool(cut), material_precheck, used_single, end, float(depth_mm),
        bool(used_flip_side), body_box_before if cut else _body_box_safe(doc),
        geometry_evidence=geometry_evidence,
        label_reverse=bool(label_reverse),
        label_source=str(dir_report.get("directionSource") or "write_arguments"))
    out["directionPrecheck"] = dp
    out["directionSemantics"] = dp.get("semantics")
    out["actualDirectionSource"] = dp.get("actualDirectionSource")
    out["actualDirectionVerified"] = dp.get("actualDirectionVerified")
    out["labelReliable"] = dp.get("labelReliable")
    out["labelVsGeometry"] = dp.get("labelVsGeometry")
    if dp.get("labelDirection") is not None:
        out["labelDirection"] = dp["labelDirection"]
    if dp.get("geometryEvidence") is not None:
        out["geometryEvidence"] = dp["geometryEvidence"]
    if dp.get("available"):
        out["worldAxisDirection"] = dp["actual"]["axis"]
        out["faceNormal"] = dp["faceNormal"]
        out["actualDirection"] = dp["actual"]
        out["materialSide"] = dp["materialSide"]
        out["estimatedRemoval"] = dp["estimatedRemoval"]
    # 2026-12-30 P1：薄回显——requested / actual / volumeRemoved / centroid 一眼可核对。
    req_axis_top = _world_axis_label(requested_vec) if requested_vec else None
    act_axis_top = dp.get("actual", {}).get("axis") if dp.get("available") else None
    removed_centroid = geometry_evidence.get("removedCentroidMm")
    added_centroid = geometry_evidence.get("addedCentroidMm")
    out["requestedWorldAxis"] = req_axis_top
    out["requestedVector"] = [round(v, 6) for v in requested_vec] if requested_vec else None
    if cut:
        out["actualWorldAxis"] = act_axis_top
        out["removedCentroidMm"] = removed_centroid
        out["directionSummary"] = {
            "schema": "sw-forge.cutDirectionSummary.v1",
            "requested": {"input": direction, "reverse": bool(requested_reverse),
                          "worldAxis": req_axis_top,
                          "vector": [round(v, 6) for v in requested_vec] if requested_vec else None},
            "actual": {"worldAxis": act_axis_top,
                       "vector": geometry_evidence.get("vector"),
                       "source": geometry_evidence.get("source") or "unavailable"},
            "volumeRemovedMm3": round(float(volume_removed), 6) if volume_removed is not None else None,
            "removedCentroidMm": removed_centroid,
            "materialSide": dp.get("materialSide") if dp.get("available") else None,
            "labelVsGeometry": dp.get("labelVsGeometry"),
            "requestedVsGeometry": (
                "unverified" if cut_dir_align is None
                else ("consistent" if cut_dir_align > 0.1
                      else ("conflict" if cut_dir_align < -0.1 else "orthogonal"))),
            "directionAlignment": round(cut_dir_align, 6) if cut_dir_align is not None else None,
            "autoOneWay": bool(auto_one_way),
            "autoRetried": bool(direction_retry_info and direction_retry_info.get("accepted")),
        }
        if direction_retry_info is not None:
            out["directionRetry"] = direction_retry_info
    else:
        out["actualWorldAxis"] = act_axis_top
        out["addedCentroidMm"] = added_centroid
    warnings: list[str] = []
    if dp.get("labelVsGeometry") == "conflict":
        warnings.extend(dp.get("warnings") or [])
    if is_up_to and end_readback:
        ref_errors = [e for e in (end_readback.get("errors") or [])
                      if "GetEndConditionReference" in e]
        if ref_errors and end in ("up_to_face", "up_to_body"):
            warnings.append(
                "终止参考回读接口不可用，endReferenceVerified=null：%s" % "；".join(ref_errors)
            )
    if dir_report["directionFlipped"]:
        warnings.append(
            "方向回执：请求 %s，实际写入 %s（SW 兜底换向），directionFlipped=true"
            % (dir_report["direction"]["requested"]["request"],
               dir_report["direction"]["actual"]["request"]))
    if dir_report["readbackConsistent"] is False:
        warnings.append(
            "方向回读不一致：写入 reverse=%s，特征定义回读 reverse=%s"
            % (bool(used_reverse), bool(readback_rev)))
    if cut and flip_consistent is False:
        warnings.append(
            "反侧切除回读不一致：写入 flip_side=%s，特征定义回读 FlipSideToCut=%s"
            % (bool(used_flip_side), readback_flip))
    elif cut and used_flip_side and not flip_verified:
        warnings.append("反侧切除回读不可用：未能从特征定义读到 FlipSideToCut，flipSideVerified=false")
    if precheck_empty_note:
        warnings.append(
            "%s；%s，已按实际切除体积复核（去料 %s mm³）"
            % (precheck_empty_note,
               ("预检仅提示不阻断" if direction is None
                else "显式 direction 预检通过，写后几何方向已复核"),
               ("%.3f" % volume_removed) if volume_removed is not None else "?"))
    if solid_count_delta not in (None, 0):
        try:
            import body_probe
            manifest = body_probe.body_manifest(doc)
            out["solidBodiesAfter"] = manifest.get("bodies")
        except Exception as exc:  # noqa: BLE001
            out["solidBodiesAfterError"] = "%s: %s" % (type(exc).__name__, exc)
        expected_single = ((not cut) and bool(merge)) or bool(cut)
        if expected_single or solid_count_delta < 0:
            warnings.append(
                "SOLID_COUNT_CHANGED：本次%s使实体数 %s→%s（delta %+d），"
                "与 merge=%s 的预期不符；可能新增了未合并/悬空实体或布尔未连通。"
                "请回读 inspect.bodies[]（名称/体积/bbox/隐藏）定位，必要时回滚并按贯通/相交关系重建。"
                % ("切除" if cut else "拉伸", solid_count_before, solid_count_after,
                   solid_count_delta, bool(merge)))
    if warnings:
        out["warning"] = "；".join(warnings)
    return out


THIN_TYPES = {
    "one_direction": 0,
    "opposite": 1,
    "mid_plane": 2,
    "two_direction": 3,
}


def _thin_args(*, depth: float, thk1: float, thk2: float, reverse: bool,
               merge: bool, cap_ends: bool, draft_deg: float) -> tuple:
    """FeatureExtrusionThin2 的 30 个位置参数（顺序照 2026-12-13 TLB 转储）。"""
    dchk1 = draft_deg != 0.0
    return (
        True, False, reverse,       # Sd, Flip, Dir（反向走 Dir，Flip 无效）
        END_BLIND, END_BLIND,       # T1, T2
        depth, 0.0,                 # D1, D2
        dchk1, False, False, False,  # Dchk1, Dchk2, Ddir1, Ddir2
        math.radians(draft_deg), 0.0,
        False, False, False, False,  # OffsetReverse1/2, TranslateSurface1/2
        merge,
        thk1, thk2,                 # Thk1, Thk2
        bool(cap_ends), False,      # EndThk（封端）, RevThinDir
        False, False, 0.0,          # CapEnds? / AddBends / BendRad（钣金用，恒关）
        True, True,                 # UseFeatScope, UseAutoSelect
        0, 0.0, False,              # T0, StartOffset, FlipStartOffset
    )


def _cut_thin_args(*, depth: float, thk1: float, thk2: float, reverse: bool,
                   cap_ends: bool, draft_deg: float) -> tuple:
    """FeatureCutThin2 的 29 个位置参数（顺序照 2026-12-13 TLB 转储）。

    与 `_thin_args` 的唯一结构差异：**没有 Merge**（拉伸 30 参、切除 29 参）。
    **Sd 必须是 True**：传 False 等于"两侧都切"，而 T2=blind 且 D2=0，
    SW 直接返回 None（2026-12-13 实测：四档全 None 就是这个原因）。
    """
    dchk1 = draft_deg != 0.0
    return (
        True, False, reverse,       # Sd(单方向), Flip, Dir
        END_BLIND, END_BLIND,       # T1, T2
        depth, 0.0,                 # D1, D2
        dchk1, False, False, False,
        math.radians(draft_deg), 0.0,
        False, False, False, False,
        thk1, thk2,                 # Thk1, Thk2
        bool(cap_ends), False,      # EndThk, RevThinDir
        False, False, 0.0,          # CapEnds / AddBends / BendRad
        True, True,
        0, 0.0, False,
    )


def extrude_thin(
    doc,
    sketch_name: str = "",
    depth_mm: float = 10.0,
    thickness_mm: float = 2.0,
    thickness2_mm: float = 0.0,
    thin_type: str = "one_direction",
    reverse: bool = False,
    merge: bool = True,
    cap_ends: bool = False,
    draft_deg: float = 0.0,
    cut: bool = False,
    direction: Any = None,
) -> dict[str, Any]:
    """薄壁拉伸 / 薄壁切除：按给定壁厚长成壳，或沿轮廓切出一圈等宽槽。

    cut=False 走 `FeatureExtrusionThin2`（30 参），cut=True 走
    `FeatureCutThin2`（29 参，无 Merge，Sd 必须 True）。
    两者都先建一件单向的，再统一走
    GetDefinition → ThinWallType / SetWallThickness → ModifyDefinition
    把四档类型一次性提交。**Component 必须是空 DISPATCH**（传 None 直接
    DISP_E_TYPEMISMATCH，这是 2026-12-13 之前四档全失败的真正原因）。
    """
    _require_part(doc, "薄壁拉伸")
    key = str(thin_type or "one_direction").strip().lower()
    if key not in THIN_TYPES:
        raise SwError(
            "BAD_REQUEST：thin_type 只能是 %s，收到 %r"
            % (sorted(THIN_TYPES), thin_type)
        )
    kind = THIN_TYPES[key]
    t1 = float(thickness_mm)
    t2 = float(thickness2_mm or 0.0)
    if t1 <= 0:
        raise SwError("BAD_REQUEST：薄壁厚度必须大于 0")
    if kind == 3 and t2 <= 0:
        raise SwError("BAD_REQUEST：双向薄壁需要 thickness2 > 0")
    if kind != 3:
        t2 = 0.0  # 其余三档只认一个壁厚
    depth = float(depth_mm) * MM

    profile = _pick_profile(doc, sketch_name, "薄壁切除" if cut else "薄壁拉伸")
    try:
        profile_name = str(_value(profile, "Name"))
    except Exception:  # noqa: BLE001
        profile_name = sketch_name
    spatial_frame = _profile_spatial_frame(profile)
    requested_reverse, resolved_direction = _resolve_spatial_direction(
        reverse, direction, spatial_frame, "+n")
    # T30 第三批切片（2026-12-28）：薄壁沿开口轮廓长壳是常态，这里只读数不拦；
    # 回包给出 contourGate，调用方能看出"薄壁 + 开口"是预期还是误画。
    outline_precheck = None
    try:
        outline_precheck = sketch_outline_precheck(profile)
    except Exception:  # noqa: BLE001
        outline_precheck = None
    _contour = (outline_precheck or {}).get("contour") or {}
    thin_gate = contour_gate(_contour, thin=True, op="cut_thin" if cut else "extrude_thin")
    _clear_selection(doc)
    if not _select(profile):
        raise SwError("COM_ERROR：选不中草图 %s" % profile_name)

    if cut:
        feat = _value(
            doc.FeatureManager, "FeatureCutThin2",
            *_cut_thin_args(depth=depth, thk1=t1 * MM, thk2=t2 * MM,
                            reverse=requested_reverse, cap_ends=cap_ends,
                            draft_deg=draft_deg),
        )
    else:
        feat = _value(
            doc.FeatureManager, "FeatureExtrusionThin2",
            *_thin_args(depth=depth, thk1=t1 * MM, thk2=t2 * MM,
                        reverse=requested_reverse, merge=merge,
                        cap_ends=cap_ends, draft_deg=draft_deg),
        )
    if feat is None:
        raise SwError(
            "COM_NULL：SW 没有生成薄壁%s特征（草图 %s）。常见原因：轮廓不闭合且"
            "没封端、草图被别的特征吃掉、草图为空，或切除方向打不进材料。"
            % ("切除" if cut else "拉伸", profile_name)
        )

    applied = {"thinWallType": kind, "thickness_mm": t1, "thickness2_mm": t2}
    notes: list[str] = []
    defn = None
    try:
        defn = _value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        notes.append("GetDefinition 失败：%s" % exc)
    if defn is not None:
        try:
            _value(defn, "AccessSelections", doc, empty_dispatch())
            defn.ThinWallType = kind
            _value(defn, "SetWallThickness", True, t1 * MM)
            _value(defn, "SetWallThickness", False, t2 * MM)
            _value(feat, "ModifyDefinition", defn, doc, empty_dispatch())
        except Exception as exc:  # noqa: BLE001
            notes.append("定义改写失败：%s: %s" % (type(exc).__name__, exc))
        finally:
            try:
                _value(defn, "ReleaseSelectionAccess")
            except Exception:  # noqa: BLE001
                pass
        # 回读校验：类型/壁厚没落地就当失败，别让调用方拿着单向件当双向用。
        # SetWallThickness(False, 0) 是空操作（0=不改），非双向档 t2 回读会是
        # 默认 1.0，所以只在真的要了两侧厚度时才比 t2。
        try:
            check = _value(feat, "GetDefinition")
            got_kind = int(_value(check, "ThinWallType"))
            got_t1 = float(_value(check, "GetWallThickness", True)) / MM
            got_t2 = float(_value(check, "GetWallThickness", False)) / MM
            applied.update({"readbackType": got_kind, "readbackThk1": round(got_t1, 3),
                            "readbackThk2": round(got_t2, 3)})
            bad_thk = abs(got_t1 - t1) > 0.01 or (t2 > 0 and abs(got_t2 - t2) > 0.01)
            if got_kind != kind or bad_thk:
                raise SwError(
                    "THIN_APPLY_FAILED：薄壁定义没落地（要 type=%d thk=%g/%g，"
                    "回读 type=%d thk=%g/%g）%s"
                    % (kind, t1, t2, got_kind, got_t1, got_t2,
                       ("；" + "；".join(notes)) if notes else "")
                )
        except SwError:
            raise
        except Exception as exc:  # noqa: BLE001
            notes.append("回读失败：%s: %s" % (type(exc).__name__, exc))

    _value(doc, "EditRebuild3")
    name = ""
    try:
        last = _value(doc.Extension, "GetLastFeatureAdded")
        if last is not None:
            name = str(_value(last, "Name"))
    except Exception:  # noqa: BLE001
        pass
    try:
        feat_type = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        feat_type = ""
    readback_rev = _read_definition_reverse(feat)
    dir_report = spatial.readback_direction(
        bool(requested_reverse), bool(requested_reverse), readback_rev, spatial_frame, "+n",
        source=("feature_definition" if readback_rev is not None else "write_arguments"))
    dir_report = spatial.apply_resolved_direction(dir_report, resolved_direction)
    out = {
        "op": "cut_thin" if cut else "extrude_thin",
        "name": name,
        "type": feat_type or ("CutThin" if cut else "ExtruThin"),
        "sketch": profile_name,
        "depth_mm": float(depth_mm),
        "cut": bool(cut),
        "thin_type": key,
        "thickness_mm": t1,
        "thickness2_mm": t2,
        "cap_ends": bool(cap_ends),
        "merge": bool(merge),
        "thin": applied,
        "notes": notes,
        "reverse": bool(reverse),
        "requestedReverse": bool(requested_reverse),
        "actualReverse": bool(requested_reverse),
        "direction": dir_report["direction"],
        "directionFlipped": dir_report["directionFlipped"],
        "directionVerified": dir_report["directionVerified"],
        "directionSource": dir_report["directionSource"],
        "readbackReverse": dir_report["readbackReverse"],
        "readbackConsistent": dir_report["readbackConsistent"],
    }
    if spatial_frame is not None:
        out["spatialFrame"] = spatial_frame
    if outline_precheck is not None:
        out["outlinePrecheck"] = outline_precheck
    out["contourGate"] = thin_gate
    if resolved_direction is not None:
        out["directionInput"] = direction
        out["directionResolved"] = resolved_direction
    if dir_report["readbackConsistent"] is False:
        out["warning"] = (
            "方向回读不一致：写入 reverse=%s，特征定义回读 reverse=%s"
            % (bool(requested_reverse), bool(readback_rev)))
    return out


def _pick_profile(doc, sketch_name: str, what: str):
    """按名字找草图特征；名字空时取树里最后一张草图。找不到就报清楚。"""
    profile = find_feature(doc, sketch_name) if sketch_name else None
    if profile is None and not sketch_name:
        sketches = [feat for _n, kind, feat in tree_items(doc) if kind == "ProfileFeature"]
        if sketches:
            profile = sketches[-1]
    if profile is None:
        if sketch_name:
            raise _sketch_ref_error(doc, sketch_name, "草图", what or "特征")
        raise SwError(f"NO_ACTIVE_DOC：零件里没有草图（{what}找不到可用轮廓）")
    return profile


def _sketch_seg_point2_mm(seg, getter: str) -> list[float] | None:
    """读草图段的 2D 点（米→mm）；点/元组都兼容，读不到返回 None。"""
    try:
        val = _value(seg, getter)
    except Exception:  # noqa: BLE001
        return None
    if val is None:
        return None
    try:
        if isinstance(val, (tuple, list)) and len(val) >= 2:
            return [float(val[0]) * 1000.0, float(val[1]) * 1000.0]
        for ax, ay in (("X", "Y"), ("x", "y")):
            try:
                return [float(getattr(val, ax)) * 1000.0, float(getattr(val, ay)) * 1000.0]
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        return None
    return None


def _sketch_profile_segments_mm(profile_feature) -> dict[str, Any] | None:
    """T30：把草图段读成局部 2D mm 列表，分离中心线（构造线）与轮廓段。"""
    if profile_feature is None:
        return None
    try:
        sk = _value(profile_feature, "GetSpecificFeature2")
        segs = _value(sk, "GetSketchSegments") or []
    except Exception:  # noqa: BLE001
        return None
    centerlines: list[dict[str, Any]] = []
    profile: list[dict[str, Any]] = []
    for seg in segs:
        try:
            is_construction = bool(_value(seg, "ConstructionGeometry"))
        except Exception:  # noqa: BLE001
            is_construction = False
        item: dict[str, Any] = {
            "from": _sketch_seg_point2_mm(seg, "GetStartPoint2"),
            "to": _sketch_seg_point2_mm(seg, "GetEndPoint2"),
        }
        center = _sketch_seg_point2_mm(seg, "GetCenterPoint2")
        if center is not None:
            item["center"] = center
        try:
            length_mm = float(_value(seg, "GetLength")) * 1000.0
            if math.isfinite(length_mm) and length_mm > 0:
                item["lengthMm"] = length_mm
        except Exception:  # noqa: BLE001
            pass
        (centerlines if is_construction else profile).append(item)
    return {"centerlines": centerlines, "profile": profile}


def _sketch_segment_polyline_mm(seg, arc_steps: int = 12) -> dict[str, Any] | None:
    """读取单个草图段为 2D 折线（mm）；圆弧/整圆按转向采样，直线直接两端点。"""
    s = _sketch_seg_point2_mm(seg, "GetStartPoint2")
    e = _sketch_seg_point2_mm(seg, "GetEndPoint2")
    center = _sketch_seg_point2_mm(seg, "GetCenterPoint2")
    radius = None
    try:
        rv = float(_value(seg, "GetRadius")) * 1000.0
        if math.isfinite(rv) and rv > 0:
            radius = rv
    except Exception:  # noqa: BLE001
        radius = None
    is_circle = False
    try:
        is_circle = bool(_value(seg, "IsCircle"))
    except Exception:  # noqa: BLE001
        is_circle = False
    if center is not None and radius is not None and radius > 1e-9:
        cx, cy = float(center[0]), float(center[1])
        if s is None and e is None:
            s = [cx + radius, cy]
        if s is None:
            s = e
        if e is None:
            e = s
        if s is None:
            return None
        a0 = math.atan2(float(s[1]) - cy, float(s[0]) - cx)
        full = bool(is_circle) or (
            e is not None and math.hypot(float(e[0]) - float(s[0]), float(e[1]) - float(s[1])) <= 1e-5)
        if full:
            n = max(24, int(arc_steps) * 4)
            pts = [[cx + radius * math.cos(a0 + 2.0 * math.pi * i / n),
                    cy + radius * math.sin(a0 + 2.0 * math.pi * i / n)] for i in range(n)]
            return {"pts": pts, "closed": True}
        a1 = math.atan2(float(e[1]) - cy, float(e[0]) - cx)
        rot = None
        try:
            rot = int(_value(seg, "GetRotationDir"))
        except Exception:  # noqa: BLE001
            rot = None
        two_pi = 2.0 * math.pi
        if rot is not None and rot < 0:
            sweep = -((a0 - a1) % two_pi)
            if sweep > -1e-9:
                sweep = -two_pi
        else:
            sweep = (a1 - a0) % two_pi
            if sweep < 1e-9:
                sweep = two_pi
        n = max(2, min(48, int(abs(sweep) / (math.pi / 12.0)) + 2))
        pts = [[cx + radius * math.cos(a0 + sweep * i / n),
                cy + radius * math.sin(a0 + sweep * i / n)] for i in range(n + 1)]
        pts[0] = [float(s[0]), float(s[1])]
        pts[-1] = [float(e[0]), float(e[1])]
        return {"pts": pts, "closed": False}
    if s is None or e is None:
        return None
    if math.hypot(e[0] - s[0], e[1] - s[1]) <= 1e-6:
        return None
    return {"pts": [list(s), list(e)], "closed": False}


def _sketch_profile_loops_mm(profile_feature) -> dict[str, Any] | None:
    """把草图非构造段拼成闭合 2D 轮廓；读不到/拓扑复杂返回 available=False，不阻断旧调用。"""
    if profile_feature is None:
        return None
    try:
        sk = _value(profile_feature, "GetSpecificFeature2")
        segs = list(_value(sk, "GetSketchSegments") or [])
    except Exception:  # noqa: BLE001
        return None
    edges: list[dict[str, Any]] = []
    loops: list[dict[str, Any]] = []
    skipped = 0
    for seg in segs:
        try:
            if bool(_value(seg, "ConstructionGeometry")):
                continue
        except Exception:  # noqa: BLE001
            pass
        poly = _sketch_segment_polyline_mm(seg)
        if poly is None:
            skipped += 1
            continue
        if poly.get("closed"):
            loops.append({"pts": poly["pts"], "closed": True})
        else:
            edges.append({"pts": poly["pts"]})
    if not edges and not loops:
        return {
            "available": False,
            "reason": "no_readable_closed_segments",
            "segments": len(segs),
            "skippedSegments": skipped,
            "contours": [],
        }

    def _key(pt):
        return (round(float(pt[0]), 4), round(float(pt[1]), 4))

    adj: dict[tuple[float, float], list[int]] = {}
    for i, edge in enumerate(edges):
        for pt in (edge["pts"][0], edge["pts"][-1]):
            adj.setdefault(_key(pt), []).append(i)
    visited: set[int] = set()
    open_edges = 0
    for i, edge in enumerate(edges):
        if i in visited:
            continue
        start_key = _key(edge["pts"][0])
        if len(adj.get(start_key, [])) != 2:
            open_edges += 1
            visited.add(i)
            continue
        cur_edge = i
        cur_key = start_key
        poly_pts: list[list[float]] = []
        closed = False
        guard = 0
        while guard <= len(edges) + 1:
            guard += 1
            visited.add(cur_edge)
            _pts = edges[cur_edge]["pts"]
            if _key(_pts[0]) == cur_key:
                seq = _pts
            elif _key(_pts[-1]) == cur_key:
                seq = list(reversed(_pts))
            else:
                break
            if poly_pts:
                poly_pts.extend(seq[1:])
            else:
                poly_pts.extend(seq)
            cur_key = _key(seq[-1])
            if cur_key == start_key:
                if len(poly_pts) >= 4 and _key(poly_pts[-1]) == _key(poly_pts[0]):
                    poly_pts = poly_pts[:-1]
                closed = len(poly_pts) >= 3
                break
            nxt = [j for j in adj.get(cur_key, []) if j not in visited and j != cur_edge]
            if len(nxt) != 1:
                break
            cur_edge = nxt[0]
        if closed:
            loops.append({"pts": poly_pts, "closed": True})
        else:
            open_edges += 1
    contours = []
    for poly in loops:
        pts = [[float(p[0]), float(p[1])] for p in poly["pts"]]
        area2 = 0.0
        for k in range(len(pts)):
            x1, y1 = pts[k]
            x2, y2 = pts[(k + 1) % len(pts)]
            area2 += x1 * y2 - x2 * y1
        area = abs(area2) * 0.5
        if area <= 1e-8:
            continue
        if area2 < 0:
            pts = list(reversed(pts))
        perim = sum(math.hypot(pts[(k + 1) % len(pts)][0] - pts[k][0],
                               pts[(k + 1) % len(pts)][1] - pts[k][1])
                    for k in range(len(pts)))
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        edge_lens = [math.hypot(pts[(k + 1) % len(pts)][0] - pts[k][0],
                                pts[(k + 1) % len(pts)][1] - pts[k][1])
                     for k in range(len(pts))]
        contours.append({
            "pts": pts,
            "areaMm2": area,
            "perimeterMm": perim,
            "bboxMm": [min(xs), min(ys), max(xs), max(ys)],
            "longestEdgeMm": max(edge_lens) if edge_lens else 0.0,
            "vertexCount": len(pts),
        })
    return {
        "available": bool(contours),
        "contours": contours,
        "openEdges": open_edges,
        "skippedSegments": skipped,
    }


def _polygon_point_in_poly(pt, poly) -> bool:
    x, y = float(pt[0]), float(pt[1])
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if ((y1 > y) != (y2 > y)):
            xin = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < xin:
                inside = not inside
    return inside


def _polygon_point_seg_dist(pt, a, b) -> float:
    px, py = float(pt[0]), float(pt[1])
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    dx, dy = bx - ax, by - ay
    den = dx * dx + dy * dy
    if den <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / den
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _polygon_inradius_mm(poly) -> float:
    """三角形用精确 2A/P；一般多边形用边界内网格采样估算最大内切圆半径（mm）。"""
    if len(poly) == 3:
        area2 = 0.0
        perim = 0.0
        for i in range(3):
            x1, y1 = poly[i]
            x2, y2 = poly[(i + 1) % 3]
            area2 += x1 * y2 - x2 * y1
            perim += math.hypot(x2 - x1, y2 - y1)
        if perim > 1e-12:
            return abs(area2) / perim  # 2*Area / Perimeter == |cross| / perimeter
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    best = 0.0
    grid = 18
    for ix in range(1, grid):
        x = minx + (maxx - minx) * ix / grid
        for iy in range(1, grid):
            y = miny + (maxy - miny) * iy / grid
            if not _polygon_point_in_poly([x, y], poly):
                continue
            dmin = min(_polygon_point_seg_dist([x, y], poly[k], poly[(k + 1) % len(poly)])
                       for k in range(len(poly)))
            if dmin > best:
                best = dmin
    return best


def _segment_intersection(a, b, c, d, eps: float = 1e-9):
    """返回线段 ab/cd 的交叉点（mm）；仅端点接触/共线贴合返回 None。"""
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    cx, cy = float(c[0]), float(c[1])
    dx, dy = float(d[0]), float(d[1])
    rx, ry = bx - ax, by - ay
    sx, sy = dx - cx, dy - cy
    rxs = rx * sy - ry * sx
    qpx, qpy = cx - ax, cy - ay
    if abs(rxs) <= 1e-12:
        # 共线贴合（如相邻矩形共享边）在草图里可能合法，不按重叠阻断；
        # 只拦真正的边交叉。
        return None
    t = (qpx * sy - qpy * sx) / rxs
    u = (qpx * ry - qpy * rx) / rxs
    # 只把严格穿过两条边内部的交点算重叠，端点接触/共享顶点不误报。
    if t <= 1e-6 or t >= 1.0 - 1e-6 or u <= 1e-6 or u >= 1.0 - 1e-6:
        return None
    return [ax + t * rx, ay + t * ry]


def _polygons_overlap(a, b) -> dict[str, Any] | None:
    ax0, ay0, ax1, ay1 = a["bboxMm"]
    bx0, by0, bx1, by1 = b["bboxMm"]
    if ax1 < bx0 - 1e-6 or bx1 < ax0 - 1e-6 or ay1 < by0 - 1e-6 or by1 < ay0 - 1e-6:
        return None
    pa, pb = a["pts"], b["pts"]
    for i in range(len(pa)):
        a0, a1 = pa[i], pa[(i + 1) % len(pa)]
        for j in range(len(pb)):
            b0, b1 = pb[j], pb[(j + 1) % len(pb)]
            hit = _segment_intersection(a0, a1, b0, b1)
            if hit is not None:
                return {"reason": "edge_intersection", "pointMm": [round(hit[0], 6), round(hit[1], 6)]}
    return None


def _polygon_self_intersects(poly) -> list[float] | None:
    n = len(poly)
    if n < 4:
        return None
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = poly[j], poly[(j + 1) % n]
            hit = _segment_intersection(a, b, c, d)
            if hit is not None:
                return [round(hit[0], 6), round(hit[1], 6)]
    return None


def _profile_geometry_precheck(profile_feature, depth_mm: float, draft_deg: float,
                               single: bool = True, end: str = "blind") -> dict[str, Any] | None:
    """草图轮廓写前几何预检：多轮廓重叠/自交 + 向内拔模缩进预算。"""
    loops = _sketch_profile_loops_mm(profile_feature)
    if not loops or not loops.get("available"):
        return loops
    contours = loops["contours"]
    summary = []
    min_inradius = None
    for idx, c in enumerate(contours):
        r = _polygon_inradius_mm(c["pts"])
        if min_inradius is None or r < min_inradius:
            min_inradius = r
        summary.append({
            "index": idx,
            "areaMm2": round(c["areaMm2"], 6),
            "perimeterMm": round(c["perimeterMm"], 6),
            "bboxMm": [round(v, 6) for v in c["bboxMm"]],
            "longestEdgeMm": round(c["longestEdgeMm"], 6),
            "inscribedRadiusMm": round(r, 6),
        })
    overlaps = []
    for idx, c in enumerate(contours):
        self_hit = _polygon_self_intersects(c["pts"])
        if self_hit is not None:
            overlaps.append({
                "contours": [idx],
                "reason": "self_intersection",
                "pointMm": self_hit,
            })
    for i in range(len(contours)):
        for j in range(i + 1, len(contours)):
            hit = _polygons_overlap(contours[i], contours[j])
            if hit is not None:
                overlaps.append({
                    "contours": [i, j],
                    "reason": hit["reason"],
                    "pointMm": hit["pointMm"],
                    "bboxA": [round(v, 6) for v in contours[i]["bboxMm"]],
                    "bboxB": [round(v, 6) for v in contours[j]["bboxMm"]],
                })
    shrink = 0.0
    if draft_deg > 0 and end == "blind" and depth_mm > 0:
        if single:
            shrink = float(depth_mm) * math.tan(math.radians(float(draft_deg)))
        else:
            shrink = float(depth_mm) * math.tan(math.radians(float(draft_deg)))
    draft_report = {
        "requestedDeg": float(draft_deg),
        "inward": bool(draft_deg > 0),
        "singleDirection": bool(single),
        "maxShrinkMm": round(shrink, 6),
        "inscribedRadiusMm": round(min_inradius, 6) if min_inradius is not None else None,
        "collapsedContours": [],
    }
    suggested = None
    if shrink > 0:
        for item, c in zip(summary, contours):
            r = item["inscribedRadiusMm"]
            if r <= 1e-9 or shrink >= r - 1e-9:
                ratio = (shrink * 1.05 / r) if r > 1e-9 else None
                sug_min = (item["longestEdgeMm"] * ratio) if ratio is not None else None
                collapse = {
                    "index": item["index"],
                    "inscribedRadiusMm": r,
                    "shrinkMm": round(shrink, 6),
                    "deficitMm": round(max(0.0, shrink - r), 6),
                    "longestEdgeMm": item["longestEdgeMm"],
                    "suggestedBaseRangeMm": {
                        "minMm": round(sug_min, 6) if sug_min is not None else None,
                        "maxMm": None,
                        "note": "按当前轮廓等比例放大到内切圆半径大于缩进量（1.05 安全系数）；上限受相邻轮廓/孔壁间隙限制",
                    },
                }
                draft_report["collapsedContours"].append(collapse)
                if suggested is None:
                    suggested = collapse["suggestedBaseRangeMm"]
    return {
        "available": True,
        "contours": summary,
        "openEdges": loops.get("openEdges", 0),
        "skippedSegments": loops.get("skippedSegments", 0),
        "overlaps": overlaps,
        "hasOverlap": bool(overlaps),
        "draft": draft_report,
        "hasDraftCollapse": bool(draft_report["collapsedContours"]),
        "suggestedBaseRangeMm": suggested,
    }


def _precheck_revolve_sketch(profile_feature) -> dict[str, Any]:
    data = _sketch_profile_segments_mm(profile_feature)
    if data is None:
        return {
            "schema": spatial.SCHEMA, "ok": True, "available": False,
            "axisCount": 0, "errors": [],
            "warnings": ["草图段不可读，跳过旋转轮廓侧别预检"],
        }
    try:
        return spatial.precheck_revolve(data.get("profile") or [], data.get("centerlines") or [])
    except Exception as exc:  # noqa: BLE001
        return {
            "schema": spatial.SCHEMA, "ok": True, "available": False,
            "axisCount": 0, "errors": [],
            "warnings": ["旋转轮廓预检异常，已放行由 SW 校验：%s: %s" % (type(exc).__name__, exc)],
        }


def _sketch_centerlines(profile_feature) -> list:
    """草图里的构造几何段（中心线）。取不到就回空表，绝不抛——它是"补轴"用的旁证。"""
    try:
        sk = _value(profile_feature, "GetSpecificFeature2")
        segs = _value(sk, "GetSketchSegments") or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for seg in segs:
        try:
            if bool(_value(seg, "ConstructionGeometry")):
                out.append(seg)
        except Exception:  # noqa: BLE001
            continue
    return out


def _centerline_brief(segs, limit: int = 4) -> str:
    """中心线端点摘要（mm），给报错文案用：轴偏到哪一眼能看出来。"""
    parts = []
    for seg in list(segs)[:limit]:
        try:
            a = [round(float(v) * 1000.0, 2) for v in _value(seg, "GetStartPoint2")]
            b = [round(float(v) * 1000.0, 2) for v in _value(seg, "GetEndPoint2")]
            parts.append("%s→%s" % (a, b))
        except Exception:  # noqa: BLE001
            parts.append("?")
    return "；".join(parts)


def revolve(
    doc,
    sketch_name: str = "",
    angle_deg: float = 360.0,
    flip: bool = False,
    cut: bool = False,
    merge: bool = True,
    thin: bool = False,
    thickness_mm: float = 0.0,
    thickness2_mm: float = 0.0,
    thin_type: str = "one_direction",
) -> dict[str, Any]:
    """草图绕中心线旋转成实体（不是曲面）。

    参数形状照已验证的 FeatureRevolve2，
    20 个位置参数依次是：
      SingleDir, IsSolid, IsThin, IsCut, ReverseDir, BothDirectionUpToSameEntity,
      Dir1Type, Dir2Type, Dir1Angle(弧度), Dir2Angle,
      OffsetReverse1, OffsetReverse2, OffsetDistance1, OffsetDistance2,
      ThinType, ThinThickness1, ThinThickness2,
      Merge, UseFeatScope, UseAutoSelect
    草图里必须有中心线，且闭合轮廓在中心线一侧；否则返回空。

    thin=True 时轮廓可以是**开口**的，按壁厚转出一层壳（ThinType 与拉伸同一套
    THIN_TYPES 枚举：0 单向外扩 / 1 反向 / 2 中面 / 3 双向）。
    """
    _require_part(doc, "旋转")
    angle = float(angle_deg)
    if not (0.0 < angle <= 360.0):
        raise SwError("BAD_REQUEST：旋转角度必须在 (0, 360] 度之间")
    profile = _pick_profile(doc, sketch_name, "旋转")
    try:
        profile_name = str(_value(profile, "Name"))
    except Exception:  # noqa: BLE001
        profile_name = sketch_name
    spatial_frame = _profile_spatial_frame(profile)
    revolve_precheck = _precheck_revolve_sketch(profile)
    if revolve_precheck and not revolve_precheck.get("ok", True):
        raise SwError(
            "REVOLVE_PRECHECK_FAILED：旋转轮廓未通过写前预检（草图 %s）：%s"
            % (profile_name, "；".join(revolve_precheck.get("errors") or ["轮廓侧别不成立"]))
        )
    # T30 第三批切片（2026-12-28）：闭合预检推广到旋转。
    # 旋转轮廓可以靠草图中心线成面（半剖轮廓），所以只对"确认没有中心线"的
    # 开放轮廓写前阻断；有中心线/中心线状态读不到时只警告，不误伤合法半剖。
    outline_precheck = None
    try:
        outline_precheck = sketch_outline_precheck(profile)
    except Exception:  # noqa: BLE001
        outline_precheck = None
    # 中心线三态直接看草图段数据：有构造线=True、读到了段但无构造线=False、
    # 草图段读不到=None。不能拿 revolve_precheck.available 判——无中心线时
    # spatial.precheck_revolve 也回 available=False，会把"确认无中心线"误降成
    # "状态未知"，导致开放式旋转轮廓漏拦、走到 COM 才报 REVOLVE_FAILED。
    _outline_data = _sketch_profile_segments_mm(profile)
    if _outline_data is None:
        has_centerline = None
    else:
        has_centerline = bool(_outline_data.get("centerlines"))
    contour = (outline_precheck or {}).get("contour") or {}
    contour_decision = contour_gate(
        contour, thin=bool(thin), has_centerline=has_centerline, op="revolve")
    if contour_decision.get("decision") == "block":
        err = SwError(
            "CONTOUR_NOT_CLOSED：旋转草图 %s 轮廓未闭合（%d 个断口，开放端点：%s），"
            "而且草图里没有中心线——旋转必须靠闭合轮廓或中心线成面。"
            "请闭合轮廓或补中心线后重试；未调用 FeatureRevolve2。"
            % (profile_name or "<未命名>", int(contour_decision.get("openEndpointCount") or 0),
               json.dumps(list(contour_decision.get("openEndpoints") or [])[:8],
                          ensure_ascii=False)))
        err.data = {
            "precheck": "CONTOUR_NOT_CLOSED",
            "sketch": profile_name,
            "operation": "revolve",
            "contour": contour,
            "contourGate": contour_decision,
            "outlinePrecheck": outline_precheck,
        }
        raise err
    fm = doc.FeatureManager
    thin_key = ""
    t1 = float(thickness_mm or 0.0)
    t2 = float(thickness2_mm or 0.0)
    thin_kind = 0
    if thin:
        thin_key = str(thin_type or "one_direction").strip().lower()
        if thin_key not in THIN_TYPES:
            raise SwError("BAD_REQUEST：thin_type 只能是 %s，收到 %r"
                          % (sorted(THIN_TYPES), thin_type))
        thin_kind = THIN_TYPES[thin_key]
        if t1 <= 0:
            raise SwError("BAD_REQUEST：薄壁旋转需要 thickness > 0")
        if thin_kind == 3 and t2 <= 0:
            raise SwError("BAD_REQUEST：双向薄壁旋转需要 thickness2 > 0")
        if thin_kind != 3:
            t2 = 0.0
    attempts: list[str] = []
    feature = None
    used_rev = bool(flip)
    used_axis = False
    used_plan_index = -1
    # 2026-12-21 消融（probe_revolve_axis.py，偏心中心线 y=10 不过原点 + 一侧矩形）：
    #   只选草图 mark0、草图mark0+中心线、草图mark4+中心线、只选草图+reverse、
    #   中心线先选+草图后选 —— 五种配方**全部成功**，体积都精确 18849.56 mm³。
    #   所以"偏心中心线"本身不是 REVOLVE_FAILED 的充分原因（F4 的真因未复现）。
    # 但仍按"先最小、再补轴、最后反向"的顺序试：不替换已被验证的路径，
    # 只在它失败时才把草图里的中心线显式选成回转轴（多中心线/轴是模型边时更确定）。
    plans: list[tuple[bool, bool]] = [(bool(flip), False),
                                      (bool(flip), True)]
    if angle >= 360.0:
        plans.append((not bool(flip), False))
        plans.append((not bool(flip), True))
    elif not bool(flip):
        plans.extend([(True, False), (True, True)])
    centerlines = _sketch_centerlines(profile)
    for plan_index, (rev, use_axis) in enumerate(plans):
        _clear_selection(doc)
        if not _select(profile):
            raise SwError("COM_ERROR：选不中草图 %s" % profile_name)
        axis_sel = False
        if use_axis:
            if not centerlines:
                continue
            try:
                axis_sel = bool(centerlines[0].Select4(True, empty_dispatch()))
            except Exception:  # noqa: BLE001
                axis_sel = False
            if not axis_sel:
                continue
        args = (
            True,            # SingleDir
            True,            # IsSolid（要实体，不是曲面）
            bool(thin),      # IsThin
            bool(cut),       # IsCut
            rev,             # ReverseDir
            False,           # BothDirectionUpToSameEntity
            0,               # Dir1Type: blind
            0,               # Dir2Type
            math.radians(angle),
            0.0,
            False, False,
            0.0, 0.0,
            thin_kind, t1 * MM, t2 * MM,   # ThinType + 两个薄壁厚度（m）
            bool(merge), True, True,
        )
        attempts.append("FeatureRevolve2(angle=%g°, reverse=%s, axis=%s%s)"
                        % (angle, rev, ("显式中心线" if axis_sel else "自动"),
                           ", thin=%s/%g" % (thin_key, t1) if thin else ""))
        feature = _value(fm, "FeatureRevolve2", *args)
        if feature is not None:
            used_rev = bool(rev)
            used_axis = bool(axis_sel)
            used_plan_index = plan_index
            break
    if feature is None:
        raise SwError(
            "REVOLVE_FAILED：SolidWorks 没能旋转草图 %s（试过 %d 个配方）。"
            "草图里找到 %d 条中心线%s；闭合轮廓要在轴的一侧、不能跨轴，轮廓不能自交。"
            % (profile_name, len(attempts), len(centerlines),
               ("（%s）" % _centerline_brief(centerlines)) if centerlines else "")
        )
    try:
        fname = str(_value(feature, "Name"))
    except Exception:  # noqa: BLE001
        fname = ""
    readback_rev = _read_definition_reverse(feature)
    dir_report = spatial.readback_direction(
        bool(flip), used_rev, readback_rev, spatial_frame, "+n",
        source=("feature_definition" if readback_rev is not None else "write_arguments"))
    direction_relevant = angle < 360.0
    result = {
        "ok": True,
        "name": fname,
        "type": "revolve_thin" if thin else "revolve",
        "sketch": profile_name,
        "angle_deg": angle,
        "attempts": attempts,
        "newFeatures": [fname] if fname else [],
        "message": "旋转 %s°：%s" % (angle, fname or "(未命名特征)"),
        "flip": bool(flip),
        "actualFlip": bool(used_rev),
        "actualAxis": "explicit_centerline" if used_axis else "auto",
        "directionPlanIndex": used_plan_index,
        "directionRelevant": direction_relevant,
        "direction": dir_report["direction"],
        "directionFlipped": dir_report["directionFlipped"],
        "directionVerified": dir_report["directionVerified"],
        "directionSource": dir_report["directionSource"],
        "readbackReverse": dir_report["readbackReverse"],
        "readbackConsistent": dir_report["readbackConsistent"],
    }
    if spatial_frame is not None:
        result["spatialFrame"] = spatial_frame
    result["revolvePrecheck"] = revolve_precheck
    if outline_precheck is not None:
        result["outlinePrecheck"] = outline_precheck
    result["contourGate"] = contour_decision
    if result["directionFlipped"] and direction_relevant:
        result["warning"] = (
            "方向回执：请求 flip=%s，实际写入 reverse=%s（SW 兜底换向），"
            "directionFlipped=true" % (bool(flip), bool(used_rev)))
    if dir_report["readbackConsistent"] is False:
        result["warning"] = (
            "方向回读不一致：写入 reverse=%s，特征定义回读 reverse=%s"
            % (bool(used_rev), bool(readback_rev)))
    if thin:
        result.update({"thin": True, "thin_type": thin_key,
                       "thickness_mm": t1, "thickness2_mm": t2})
    return result


def _sketch_frames(feat) -> list[dict[str, Any]]:
    """读草图所在平面的法向/原点：`ISketch.ModelToSketchTransform.ArrayData`。

    `ProfileFeature.GetSpecificFeature2` 直接给 ISketch，读
    `ModelToSketchTransform` **不需要进草图**（进草图那条路见
    `_active_sketch_matrix`，代价是会改活动文档状态）。

    方向约定：`ModelToSketchTransform` 是**模型→草图**。前 9 个数是列主序 3×3
    旋转矩阵 A（草图轴在模型里的方向），后 3 个数是平移 t（米），满足
    `p_sketch = A·p_model + t`。因此草图原点（p_sketch=0）在模型里是
    `-Aᵀ·t`，模型法向是 A 的第三行（即 Aᵀ 的第三列）。

    2026-12-22 实机复核（SW2024 SP0.1）：
      * front 偏移 30、top 偏移 25、right 偏移 20 的基准面草图原点分别算出
        (0,0,30)/(0,25,0)/(20,0,0)，与 `RefPlane.Transform.ArrayData` 一致；
      * 实体上视面（y=15）上的草图算出原点 (0,15,0)、法向 (0,1,0)，与
        `GetReferenceEntity().Normal` 一致。
    旧实现额外返回“草图→模型”的解释（把 t 当原点），在偏移面/实体面草图上
    会凭空多出一个沿面法向错位的假原点，可能误匹配到另一张平行基准面
    （如 y=15 的面草图误配成上视基准面 y=0）。现在只返回真解释。
    """
    try:
        sketch = _value(feat, "GetSpecificFeature2")
        mat = _value(sketch, "ModelToSketchTransform")
        data = [float(v) for v in (_value(mat, "ArrayData") or [])]
    except Exception:  # noqa: BLE001
        return []
    if len(data) < 12:
        return []
    # 列主序 3×3：A[:,0]=(d0,d1,d2) A[:,1]=(d3,d4,d5) A[:,2]=(d6,d7,d8)
    a = [[data[0], data[3], data[6]],
         [data[1], data[4], data[7]],
         [data[2], data[5], data[8]]]
    t = [data[9] / MM, data[10] / MM, data[11] / MM]
    origin = [-sum(a[i][k] * t[i] for i in range(3)) for k in range(3)]
    normal = _unit([a[2][0], a[2][1], a[2][2]])
    # A 的行向量是草图 u/v/n 轴在模型里的方向（与上面 normal 取第 3 行一致）
    u_axis = _unit([a[0][0], a[0][1], a[0][2]])
    v_axis = _unit([a[1][0], a[1][1], a[1][2]])
    return [{"n": normal, "origin_mm": origin, "u": u_axis, "v": v_axis}]


def _unit(vec: list[float]) -> list[float]:
    length = math.sqrt(sum(c * c for c in vec)) or 1.0
    return [c / length for c in vec]


def _plane_by_key(items, key: str):
    """在**已读好**的树里按短键（front/top/right/前视…）或全名找基准面。

    只认 RefPlane：实体平面（`PlanarFace`）没有 `Transform`，读不到法向，
    这里不猜，交给调用方报错。短键用"名字包含"匹配，避免 plane_mode 的
    兜底默认（对不上就返回 front）把别的面当成前视。
    """
    tokens = {
        "front": ("前视", "front"), "top": ("上视", "top"), "right": ("右视", "right"),
        "前视": ("前视",), "上视": ("上视",), "右视": ("右视",),
    }.get((key or "").strip().lower()) or ((key or "").strip(),)
    for name, kind, feat in items:
        if kind != "RefPlane":
            continue
        if any(t and t.lower() in name.lower() for t in tokens if t):
            return name, feat
    return None, None


def _variant_int(value) -> int | None:
    """把 pywin32 的 byref VARIANT / 标量统一成 int；读不到返回 None。"""
    if value is None:
        return None
    try:
        raw = getattr(value, "value", value)
        if isinstance(raw, (tuple, list)):
            raw = raw[0] if raw else None
        return int(raw) if raw is not None else None
    except Exception:  # noqa: BLE001
        return None


def _sketch_reference_info(feat) -> dict[str, Any]:
    """读草图挂靠的参考实体：基准面（RefPlane）还是实体平面（PlanarFace）。

    `ISketch.GetReferenceEntity(byref LEntityType)` 的实测结果（SW2024）：
      * 基准面草图：实体是 Feature，`GetTypeName2()=="RefPlane"`，LEntityType=4；
      * 实体平面草图：实体是 Face，`Normal` 可读、没有 `GetTypeName2`，LEntityType=2；
        `ModelToSketchTransform` 仍有 16 个 double，但面部参考本身不是 RefPlane，
        没有 `IRefPlane.Transform`，所以按基准面名单匹配时不能被当成 RefPlane。
    """
    out: dict[str, Any] = {"kind": "unknown", "entityType": None, "type": "", "normal": None}
    try:
        sketch = _value(feat, "GetSpecificFeature2")
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    if sketch is None:
        return out
    entity_type = _byref_int(0)
    try:
        entity = _value(sketch, "GetReferenceEntity", entity_type)
    except Exception as exc:  # noqa: BLE001
        out["entityType"] = _variant_int(entity_type)
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    out["entityType"] = _variant_int(entity_type)
    if entity is None:
        return out
    try:
        out["type"] = str(_value(entity, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        out["type"] = ""
    if out["type"] == "RefPlane":
        out["kind"] = "refplane"
        return out
    # 实体平面：IFace2/Normal 是属性，返回 (nx, ny, nz)
    try:
        raw = _value(entity, "Normal")
        vals = [float(v) for v in list(raw)][:3]
        if len(vals) == 3 and sum(v * v for v in vals) > 1e-12:
            out["kind"] = "planar_face"
            out["normal"] = _unit(vals)
            return out
    except Exception:  # noqa: BLE001
        pass
    # 兼容 Normal 受 COM 包装影响读不出的情况：实测实体面固定是 2
    if out["entityType"] == 2:
        out["kind"] = "planar_face"
    elif out["type"]:
        out["kind"] = "other"
    return out


def _sketch_plane_normals(feat, ref_info: dict[str, Any] | None = None) -> list[list[float]]:
    """草图平面法向候选：优先取参考面法向，再用 ModelToSketchTransform 兜底。"""
    out: list[list[float]] = []
    if ref_info and ref_info.get("normal"):
        out.append(list(ref_info["normal"]))
    for frame in _sketch_frames(feat):
        normal = frame.get("n")
        if normal and len(normal) >= 3:
            out.append([float(c) for c in normal[:3]])
    return out


def _is_top_plane_normal(normal: list[float]) -> bool:
    """是否上视方向（世界 Y 轴 ±）。前视法向 Z、右视法向 X，均不满足。"""
    return len(normal) >= 3 and abs(float(normal[1])) >= 0.999


def _feature_is_suppressed(feat) -> bool:
    try:
        return bool(_value(feat, "IsSuppressed"))
    except Exception:  # noqa: BLE001
        try:
            raw = _value(feat, "IsSuppressed2", 1, None)
            if isinstance(raw, (tuple, list)):
                return bool(raw[0]) if raw else False
            return bool(raw)
        except Exception:  # noqa: BLE001
            return False


def _loft_sketch_entries(doc) -> list[tuple[str, Any]]:
    """顶层链里未压缩的草图，保持创建顺序（loft 前置检查用）。

    只走顶层 `GetNextFeature`，不递归子特征：用于放样的轮廓/插队草图都是未消费
    的顶层草图；被特征消费的草图挂在别的特征下面，不可能是“轮廓之外最后一张”。
    这样避开 `tree_items()` 对螺旋线/实体文件夹的昂贵递归（实测 J03 3.8 s → 毫秒级）。
    """
    out: list[tuple[str, Any]] = []
    seen: set = set()
    try:
        feat = _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        return out
    while feat is not None and len(seen) < 4000:
        key = _feature_key(feat)
        if key in seen:
            break
        seen.add(key)
        try:
            kind = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            kind = ""
        if kind == "ProfileFeature" and not _feature_is_suppressed(feat):
            try:
                name = str(_value(feat, "Name"))
            except Exception:  # noqa: BLE001
                name = "?"
            out.append((name, feat))
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _loft_preflight_trailing_top(sketch_entries: list[tuple[str, Any]],
                                 selected_names: list[str]) -> dict[str, Any] | None:
    """放样雷区前置检查：轮廓之外最后一张草图在上视面时 SW 会静默回 None。

    2026-12-21 R6-2 实测：轮廓（前视 + 基准面1）本身没问题，只要最后创建的是
    轮廓外一张上视面草图，`InsertProtrusionBlend2` 就回 None（选择集确实是 2 个，
    重建重试也无效）；把该草图挪到轮廓之前建即正常。这里在选对象/重建前拦下，
    避免再等 SW 失败。
    """
    if not sketch_entries or not selected_names:
        return None
    selected = set(selected_names)
    last_name, last_feat = sketch_entries[-1]
    if last_name in selected:
        return None
    ref = _sketch_reference_info(last_feat)
    top_normal = next((n for n in _sketch_plane_normals(last_feat, ref)
                       if _is_top_plane_normal(n)), None)
    if top_normal is None:
        return None
    return {"sketch": last_name,
            "normal": [round(float(c), 4) for c in top_normal],
            "referenceKind": ref.get("kind") or "unknown"}


def _loft_face_sketch_hint(sketch_feats: list[tuple[str, Any]], limit: int = 4) -> str:
    face_names = [name for name, feat in sketch_feats
                  if _sketch_reference_info(feat).get("kind") == "planar_face"]
    if not face_names:
        return ""
    shown = "、".join(face_names[:limit])
    more = "" if len(face_names) <= limit else " 等 %d 张" % len(face_names)
    return ("另发现画在实体平面上的草图：%s%s（PlanarFace 无 Transform，"
            "按面匹配只认 RefPlane，可改用 profiles 显式指定或在基准面上重画）"
            % (shown, more))


def _loft_profile_preflight(doc, names: list[str]) -> dict[str, Any]:
    """多截面 loft 的截面一致性预检（只读，不选对象不重建）。

    逐张轮廓读：所在平面法向/原点、草图占用包围盒、截面中心与尺度、相邻截面
    法向夹角与面内扭转角（接缝旋转的代理指标）。明显不可能的跳变（相邻尺度
    超过 4 倍或中心偏移超过 2 倍截面跨度）在选对象前直接抛 LOFT_PROFILE_MISMATCH；
    其他仅作 preflight 证据回传，不误杀渐进扭转/变径的合法放样。
    """
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for name in names:
        feat = find_feature(doc, name)
        row: dict[str, Any] = {"name": name}
        frames = _sketch_frames(feat) if feat is not None else []
        if frames:
            frame = frames[0]
            row["originMm"] = [round(float(v), 4) for v in frame.get("origin_mm") or []]
            row["normal"] = [round(float(v), 6) for v in frame.get("n") or []]
            if frame.get("u"):
                row["u"] = [round(float(v), 6) for v in frame["u"]]
        bounds = _sketch_bounds_mm(feat) if feat is not None else None
        if bounds:
            lo, hi = bounds.get("min_mm"), bounds.get("max_mm")
            size = bounds.get("size_mm") or [hi[i] - lo[i] for i in range(3)]
            row["minMm"] = [round(float(v), 4) for v in lo]
            row["maxMm"] = [round(float(v), 4) for v in hi]
            row["sizeMm"] = [round(float(v), 4) for v in size]
            row["centerMm"] = [round((float(lo[i]) + float(hi[i])) / 2.0, 4) for i in range(3)]
            row["spanMm"] = round(max(abs(float(v)) for v in size), 4)
            row["circumferenceSpanMm"] = round(
                sum(abs(float(v)) for v in size), 4)
        rows.append(row)
    for i in range(len(rows) - 1):
        a, b = rows[i], rows[i + 1]
        if a.get("spanMm") and b.get("spanMm"):
            ratio = float(b["spanMm"]) / max(float(a["spanMm"]), 1e-9)
            if ratio > 4.0 or ratio < 0.25:
                issues.append({
                    "kind": "scale_jump", "from": a["name"], "to": b["name"],
                    "scaleRatio": round(ratio, 4),
                    "fromSpanMm": a["spanMm"], "toSpanMm": b["spanMm"],
                    "message": "相邻截面尺度跳变 %.2f 倍（>4x 或 <0.25x）" % ratio,
                })
            ca, cb = a.get("centerMm"), b.get("centerMm")
            if ca and cb:
                shift = math.sqrt(sum((float(ca[k]) - float(cb[k])) ** 2 for k in range(3)))
                ref = max(float(a["spanMm"]), float(b["spanMm"]), 1e-9)
                if shift > 2.0 * ref:
                    issues.append({
                        "kind": "center_jump", "from": a["name"], "to": b["name"],
                        "centerShiftMm": round(shift, 4), "refSpanMm": round(ref, 4),
                        "message": "相邻截面中心偏移 %.3f mm（超过 2 倍截面跨度 %.3f mm）"
                                   % (shift, ref),
                    })
        na, nb = a.get("normal"), b.get("normal")
        if na and nb:
            dot = abs(sum(float(na[k]) * float(nb[k]) for k in range(3)))
            a["_dotNext"] = round(dot, 6)
            if dot < 0.99:
                issues.append({
                    "kind": "plane_not_parallel", "from": a["name"], "to": b["name"],
                    "normalDot": round(dot, 6),
                    "message": "相邻截面不平行（|dot|=%.4f），放样容易扭转自交" % dot,
                })
            ua, ub = a.get("u"), b.get("u")
            if ua and ub and dot >= 0.999:
                # 面内 u 轴相对旋转角（绕截面法向），作为接缝/扭转一致性代理
                cross = [
                    float(ua[1]) * float(ub[2]) - float(ua[2]) * float(ub[1]),
                    float(ua[2]) * float(ub[0]) - float(ua[0]) * float(ub[2]),
                    float(ua[0]) * float(ub[1]) - float(ua[1]) * float(ub[0]),
                ]
                sin_a = sum(cross[k] * float(na[k]) for k in range(3))
                cos_a = sum(float(ua[k]) * float(ub[k]) for k in range(3))
                a["_twistNextDeg"] = round(math.degrees(math.atan2(sin_a, cos_a)), 3)
    blocking = [it for it in issues if it["kind"] in ("scale_jump", "center_jump")]
    return {
        "checked": len(rows),
        "profiles": rows,
        "issues": issues,
        "blocking": blocking,
        "centerShiftMatters": True,
        "seamConsistency": "以相邻截面面内 u 轴转角作为接缝旋转代理；渐进扭转合法，不阻断",
    }


def loft(doc, profiles: list[str] | None = None,
         planes: list[str] | None = None,
         guides: list[str] | None = None,
         keep_tangency: bool | None = None,
         guide_influence: int = 0) -> dict[str, Any]:
    """两张以上草图放样成实体。参数形状照 `Program.cs:1984` 的 InsertProtrusionBlend2。

    轮廓必须闭合、且在不同平面上；同平面两张草图会失败（这是 SolidWorks 的限制，
    不是我们的）。取轮廓有三种方式，优先级 profiles > planes > 最后两张：

    * `profiles`：显式名字，顺序即放样顺序（最稳）。
    * `planes`：给基准面名单（`front`/`top`/`right` 短键或「基准面1」全名），
      按面自动找**落在该面上**的草图，顺序即放样顺序。这条是为了治
      "中间插了一张草图就把最后两张顶掉"的坑——顺序由面决定，不由树尾决定。
      判定：草图法向与面法向平行（|dot| ≥ 0.9999）且草图原点落在该面内
      （沿面法向的距离 ≤ 0.2 mm）。
    * 都不给：取树里**最后两张**草图（R6 起回包带 `pickedBy`/`candidates`，
      出错也能照名字核对）。
    """
    _require_part(doc, "放样")
    names = [str(n) for n in (profiles or []) if str(n).strip()]
    plane_keys = [str(p) for p in (planes or []) if str(p).strip()]
    guide_names = [str(g) for g in (guides or []) if str(g).strip()]
    # 2026-12-25 实测（零件15 臂放样）：
    # * 引导线选择标记用 mark=2；mark=4 会得到另一种形状，mark=0/8 等于没引导；
    #   一张整草图里塞两条引导链（草图1 整张）SW 直接回 None，要拆成每链一张草图。
    # * 有引导线时 KeepTangency 必须 True：实测 KT=False 碎成 30 个面，KT=True 得 12 面。
    # * GuideCurveInfluence：0 与 1 结果同（体积一致），2 明显变瘦，默认 0。
    if keep_tangency is None:
        keep_tangency = bool(guide_names)
    influence = int(guide_influence or 0)
    picked_by = "explicit"
    candidates: list[str] = []
    plane_matches: list[dict[str, Any]] = []
    items: list[tuple[str, str, Any]] | None = None
    sketch_feats: list[tuple[str, Any]] | None = None
    if len(names) < 2 and len(plane_keys) >= 2:
        items = tree_items(doc)
        sketch_feats = [(name, feat) for name, kind, feat in items if kind == "ProfileFeature"]
        candidates = [name for name, _feat in sketch_feats]
        if len(sketch_feats) < 2:
            raise SwError(
                "BAD_REQUEST：放样至少要两张草图（树里只有 %d 张：%s）"
                % (len(sketch_feats), ", ".join(candidates) or "无")
            )
        frames: list[tuple[str, dict[str, Any]]] = []
        for name, feat in sketch_feats:
            for frame in _sketch_frames(feat):
                frames.append((name, frame))
        if not frames:
            raise SwError(
                "LOFT_PROFILE_UNREADABLE：一张草图平面都读不到（0/%d）。"
                "按面选轮廓需要草图的 ModelToSketchTransform，请改用 profiles 显式指定。"
                % len(sketch_feats)
            )
        for key in plane_keys:
            pname, pfeat = _plane_by_key(items, key)
            if pfeat is None:
                raise SwError(
                    "LOFT_PLANE_NOT_FOUND：树里找不到基准面 %r（只支持基准面 RefPlane；"
                    "可选：%s）"
                    % (key, ", ".join(n for n, k, _f in items if k == "RefPlane") or "无")
                )
            paxes = ref_plane_axes(pfeat)
            if not paxes or paxes.get("origin_mm") is None:
                raise SwError(
                    "LOFT_PLANE_NO_AXES：读不到基准面 %r 的法向/原点" % pname
                )
            pn = paxes["n"]
            po = paxes["origin_mm"]
            best = None
            for sname, frame in frames:
                sn = frame["n"]
                dot = abs(sum(a * b for a, b in zip(sn, pn)))
                if dot < 0.9999:
                    continue
                gap = abs(sum((a - b) * c for a, b, c in zip(frame["origin_mm"], po, pn)))
                if gap > 0.2:
                    continue
                if best is None or gap < best["gapMm"]:
                    best = {"plane": pname, "sketch": sname,
                            "normalDot": round(dot, 6), "gapMm": round(gap, 4)}
            if best is None:
                face_names = {name for name, feat in sketch_feats
                              if _sketch_reference_info(feat).get("kind") == "planar_face"}
                face_hits: list[tuple[str, float]] = []
                for sname, frame in frames:
                    if sname not in face_names:
                        continue
                    sn = frame["n"]
                    dot = abs(sum(a * b for a, b in zip(sn, pn)))
                    if dot < 0.9999:
                        continue
                    gap = abs(sum((a - b) * c for a, b, c in zip(frame["origin_mm"], po, pn)))
                    face_hits.append((sname, gap))
                if face_hits:
                    face_hits.sort(key=lambda hit: hit[1])
                    fname, fgap = face_hits[0]
                    raise SwError(
                        "LOFT_PROFILE_ON_FACE_UNSUPPORTED：基准面 %r（法向 %s）上没有可匹配的"
                        "基准面草图；草图 %r 落在实体平面上（PlanarFace 无 Transform），"
                        "与请求基准面法向一致但偏移 %.4f mm，planes 按 RefPlane 名单匹配不到它。"
                        "修复：改用 profiles 显式指定该实体面草图（放样本身支持实体面草图），"
                        "或在该位置新建/复用重合基准面后再按面选。"
                        % (pname, [round(c, 4) for c in pn], fname, fgap)
                    )
                face_hint = _loft_face_sketch_hint(sketch_feats)
                raise SwError(
                    "LOFT_PROFILE_NOT_ON_PLANE：%r（法向 %s）上没有草图。树里草图：%s%s"
                    % (pname, [round(c, 4) for c in pn], ", ".join(candidates),
                       ("；" + face_hint) if face_hint else "")
                )
            plane_matches.append(best)
        names = [m["sketch"] for m in plane_matches]
        if len(set(names)) < len(names):
            raise SwError(
                "LOFT_PROFILE_DUPLICATE：按面选出的草图有重复（%s），两张轮廓不能在同一张草图/同一平面上"
                % " → ".join(names)
            )
        picked_by = "plane-match"
    if len(names) < 2:
        if sketch_feats is None:
            sketch_feats = [(name, feat) for name, kind, feat in tree_items(doc)
                            if kind == "ProfileFeature"]
        candidates = [name for name, _feat in sketch_feats]
        if len(candidates) < 2:
            raise SwError(
                "BAD_REQUEST：放样至少要两张草图（树里只有 %d 张：%s；或显式传 profiles）"
                % (len(candidates), ", ".join(candidates) or "无")
            )
        names = candidates[-2:]
        picked_by = "tail-of-tree"
    # Q5 前置检查：轮廓之外最后一张草图在上视面时，SW 会静默回 None（连选择集都正常）。
    # 在清选择/放样/重建之前拦下，直接给可读错误码与修复指引。
    # 只扫顶层链（毫秒级），不为此再跑一次昂贵的 tree_items。
    sketch_entries = _loft_sketch_entries(doc)
    trail = _loft_preflight_trailing_top(sketch_entries, names)
    if trail is not None:
        raise SwError(
            "LOFT_TRAILING_TOP_SKETCH：轮廓之外最后一张草图 %r 落在上视面"
            "（法向 %s，参考类型 %s）。SolidWorks 放样在这种情况下会静默返回空结果"
            "（即使选择集点数正常、重建重试也不行）。"
            "修复：把 %r 挪到轮廓草图之前建，或改画在前视/右视/其他基准面；"
            "只传 profiles 也绕不过这个雷区。本次未选择对象、未重建。"
            % (trail["sketch"], trail["normal"], trail["referenceKind"], trail["sketch"])
        )
    preflight: dict[str, Any] = {}
    try:
        preflight = _loft_profile_preflight(doc, names)
        if preflight.get("blocking"):
            detail = "；".join(str(it.get("message")) for it in preflight["blocking"])
            raise SwError(
                "LOFT_PROFILE_MISMATCH：多截面放样预检不通过（%s）：%s。"
                "本次未选择对象、未重建；请检查轮廓顺序/截面是否画错平面或尺寸。"
                % (" → ".join(names), detail))
    except SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        preflight = {"error": "%s: %s" % (type(exc).__name__, exc)}
    # 同 sweep：不再做前后树差集（读一次树可能几十秒），成功后直接问最后特征。
    _clear_selection(doc)
    # 带引导线时轮廓要打 mark=1（2026-12-25 实测：轮廓 mark=0 + 引导 mark=2 回 None，
    # 轮廓 mark=1 + 引导 mark=2 成功；无引导时保持原来的 mark=0 不动）。
    pmark = 1 if guide_names else 0
    for index, name in enumerate(names):
        if not select_by_id2(doc, name, "SKETCH", append=index > 0, mark=pmark):
            raise SwError("SELECT_FAILED：选不中放样轮廓 %s" % name)
    for gname in guide_names:
        if not select_by_id2(doc, gname, "SKETCH", append=True, mark=2):
            raise SwError("SELECT_FAILED：选不中放样引导线 %s" % gname)
    expected_sel = len(names) + len(guide_names)
    # 选择集点数校验（2026-12-21 实测的坑）：草图刚建完就放样时，SW 会把
    # "最近创建的草图"一起算进选择集——回包里明明只有 2 个轮廓名字，
    # InsertProtrusionBlend2 照样回 None，看着像"轮廓不合格"，其实是多选了。
    # 实测：最后建的是**上视**上的草图时必炸（前视/右视上的多一张不炸）。
    # 这里把选择集压到恰好 N 个再放样；压不下来就直接报出来，别再让它伪装成几何错误。
    selected = _selection_count(doc)
    if selected != expected_sel:
        _clear_selection(doc)
        for index, name in enumerate(names):
            select_by_id2(doc, name, "SKETCH", append=index > 0, mark=pmark)
        for gname in guide_names:
            select_by_id2(doc, gname, "SKETCH", append=True, mark=2)
        selected = _selection_count(doc)
        if selected != expected_sel:
            _clear_selection(doc)
            raise SwError(
                "SELECT_FAILED：放样选择集里有 %d 个对象（应 %d 个：轮廓 %s%s）。"
                "通常是刚建完一张别的草图、它还挂在选择集里——先选中别的对象再放样，"
                "或把那张草图画在轮廓之前。"
                % (selected, expected_sel, ", ".join(names),
                   ("；引导线 " + ", ".join(guide_names)) if guide_names else "")
            )
    fm = doc.FeatureManager
    feature = _value(
        fm, "InsertProtrusionBlend2",
        False, bool(keep_tangency), False, 1, 0, 0, 0, 0,
        False, False, False, 0, 0, 0,
        True, True, True, influence,
    )
    rebuilt = False
    if feature is None:
        # 兜底一次：重建后重选再放样。注意：上视面草图雷区已在前置检查里拦下，
        # 这里重试只处理其他偶发选择态残留（实测上视雷区重建重试无效，不能靠它兜）。
        rebuilt = True
        try:
            _value(doc, "EditRebuild3")
        except Exception:  # noqa: BLE001
            pass
        _clear_selection(doc)
        for index, name in enumerate(names):
            select_by_id2(doc, name, "SKETCH", append=index > 0, mark=pmark)
        for gname in guide_names:
            select_by_id2(doc, gname, "SKETCH", append=True, mark=2)
        feature = _value(
            fm, "InsertProtrusionBlend2",
            False, bool(keep_tangency), False, 1, 0, 0, 0, 0,
            False, False, False, 0, 0, 0,
            True, True, True, influence,
        )
    if feature is None:
        _clear_selection(doc)
        raise SwError(
            "LOFT_FAILED：SolidWorks 没能放样 %s。轮廓要闭合、在不同平面上，顺序要对。"
            "%s"
            "（本次取轮廓方式=%s，选择集 %d 个，已重建重试仍失败%s）"
            "已知雷区：轮廓之外**最后建的一张草图在上视面上**时，放样会拒——"
            "把那张草图挪到轮廓之前建，或换个方向的面（前视/右视不会触发）。"
            % (" → ".join(names),
               ("带引导线（%s）失败常见：每条引导链必须单独一张草图、两端都落在首尾轮廓上"
                "（整张草图里塞两条链 SW 回 None）；引导线可用 mark=2 选中、轮廓 mark=1。"
                % "、".join(guide_names)) if guide_names else "",
               picked_by, selected,
               "；树里全部草图：" + ", ".join(candidates) if candidates else "")
            + (("；截面预检 issue：" + "；".join(
                str(it.get("message")) for it in (preflight.get("issues") or [])))
               if preflight.get("issues") else "")
        )
    lname = str(_value(feature, "Name"))
    result: dict[str, Any] = {
        "ok": True,
        "name": lname,
        "type": "loft",
        "profiles": names,
        "guides": guide_names,
        "keepTangency": bool(keep_tangency),
        "guideCurveInfluence": influence,
        "pickedBy": picked_by,
        "candidates": candidates,
        "newFeatures": [lname],
        "message": "放样 %d 个轮廓（%s）%s" % (
            len(names), picked_by,
            ("，带引导线 " + "、".join(guide_names)) if guide_names else ""),
    }
    if preflight:
        result["preflight"] = preflight
    if rebuilt:
        result["retriedAfterRebuild"] = True
    if plane_matches:
        result["planeMatches"] = plane_matches
        result["message"] = "放样 %d 个轮廓（按面选：%s）" % (
            len(names), " → ".join("%s@%s" % (m["sketch"], m["plane"]) for m in plane_matches)
        )
    return result


SWEEP_TWIST_CONSTANT = 8  # swTwistControlConstantTwistAlongPath（与 feat_sweep_cut 同源）


def _sweep_twist_options(twist: Any = 0, twist_angle_deg: Any = 0.0) -> tuple[int, float]:
    """归一化扫掠扭转参数：布尔 True→8；有角度但未给控制档→8；拒绝非法值。"""
    if isinstance(twist, bool):
        ctrl = SWEEP_TWIST_CONSTANT if twist else 0
    else:
        try:
            ctrl = int(twist or 0)
        except (TypeError, ValueError) as exc:
            raise SwError("BAD_REQUEST：twist 必须是布尔或整数控制档（0 无扭转 / 8 沿路径恒定扭转）") from exc
    if ctrl < 0:
        raise SwError("BAD_REQUEST：twist 不能为负数（%r）" % (twist,))
    try:
        ang = float(twist_angle_deg or 0.0)
    except (TypeError, ValueError) as exc:
        raise SwError("BAD_REQUEST：twist_angle_deg 必须是数字（度）") from exc
    if not math.isfinite(ang):
        raise SwError("BAD_REQUEST：twist_angle_deg 不能是 NaN/Inf")
    if abs(ang) > 1e-12 and ctrl == 0:
        ctrl = SWEEP_TWIST_CONSTANT
    return ctrl, ang


def sweep(doc, profile: str = "", path: str = "", twist: Any = 0,
          twist_angle_deg: float = 0.0) -> dict[str, Any]:
    """轮廓沿路径扫掠成实体。参数形状照 `Program.cs:2009` 的 InsertProtrusionSwept4。

    路径可以是一条**草图**，也可以是一条**曲线特征**（螺旋线这类）。2026-12-10 实测：
    螺旋线用 `SelectByID2(name, "SKETCH")` 选不上（返回 False），换成
    `"REFERENCECURVES"` 就能选上，`InsertProtrusionSwept4` 直接出 `扫描1`（类型 `Sweep`）。
    所以这里按 SKETCH → REFERENCECURVES 顺序兜底。

    **扭转（T2，2026-12-23 SW2024 SP0.1 实测）**：必须走 `IFeatureManager.InsertProtrusionSwept4`
    的 20 参重载（`IModelDoc2` 的 11 参旧版没有 TwistAngle 位）。`twist=8` 对应
    `swTwistControlConstantTwistAlongPath`，扭转角 `twist_angle_deg` 度；`twist` 传 True 也归一化到 8，
    只给非 0 角度会自动切 8。旧 `doc.InsertProtrusionSwept4` 仅在无扭转且 FeatureManager 失败时兜底。

    **几何前提**：轮廓平面要垂直于路径起点，否则扫出来的体积不可信
    （实测非垂直摆放时 V=626.57 mm³，而按 πr²·L 应有 3997.53）。要出真弹簧/螺纹，
    还得先有一个"垂直于曲线"的基准面。
    """
    _require_part(doc, "扫掠")
    profile = str(profile or "").strip()
    path = str(path or "").strip()
    twist_ctrl, twist_deg = _sweep_twist_options(twist, twist_angle_deg)
    # 读树很贵（螺旋线在场时实测一次 100 s+），所以**只在名字没给全时读一次**，
    # 名字都给全就完全跳过；成功后的新特征名直接问 GetLastFeatureAdded，不再读树。
    if not profile or not path:
        items = tree_items(doc)
        sketches = [str(_value(feat, "Name")) for _n, kind, feat in items
                    if kind == "ProfileFeature"]
        curves = [str(_value(feat, "Name")) for _n, kind, feat in items
                  if str(kind) in ("Helix",)]
        if not profile:
            profile = sketches[-1] if sketches else ""
        if not path:
            path = curves[-1] if curves else (sketches[-2] if len(sketches) >= 2 else "")
    if not profile or not path:
        raise SwError("BAD_REQUEST：扫掠需要 profile 与 path（两张草图，或草图 + 曲线）")
    # 选之前不要读树：选完 N 个对象再读树会长时间阻塞（拔模 2026-12-10 实测 100 s+）。
    curve_like = ("螺旋线" in path) or ("helix" in path.lower())
    kinds = (("REFERENCECURVES", "SKETCH") if curve_like
             else ("SKETCH", "REFERENCECURVES"))
    before = ""
    try:
        before = str(_value(_value(doc.Extension, "GetLastFeatureAdded"), "Name") or "")
    except Exception:  # noqa: BLE001
        before = ""

    def _select_pair(pmark: int, kmark: int) -> str:
        _clear_selection(doc)
        if not select_by_id2(doc, profile, "SKETCH", append=False, mark=pmark):
            raise SwError("SELECT_FAILED：选不中扫掠轮廓 %s" % profile)
        pk = ""
        for kind in kinds:
            if select_by_id2(doc, path, kind, append=True, mark=kmark):
                pk = kind
                break
        if not pk:
            raise SwError("SELECT_FAILED：选不中扫掠路径 %s（草图与曲线都没选中）" % path)
        return pk

    def _last_sweep():
        feature = None
        try:
            feature = _value(doc.Extension, "GetLastFeatureAdded")
        except Exception:  # noqa: BLE001
            feature = None
        name = str(_value(feature, "Name") or "") if feature is not None else ""
        try:
            ftype = str(_value(feature, "GetTypeName2") or "") if feature is not None else ""
        except Exception:  # noqa: BLE001
            ftype = ""
        if name and (not before or name != before) and ftype == "Sweep":
            return feature, name, ftype
        return None, name, ftype

    feature = None
    name = ""
    ftype = ""
    path_kind = ""
    used_marks = (0, 0)
    last_error = ""
    # 20 参 FeatureManager 重载：TwistCtrlOption 第 3 位、TwistAngle(弧度) 第 16 位。
    # 选槽位优先 (1,4)，失败退回旧 (0,0)（与 feat_sweep_cut 同策略，实机两者都通）。
    for pmark, kmark in ((1, 4), (0, 0)):
        try:
            path_kind = _select_pair(pmark, kmark)
        except SwError as exc:
            last_error = str(exc)
            continue
        try:
            _value(doc.FeatureManager, "InsertProtrusionSwept4",
                   True, False, int(twist_ctrl), False, False, 0, 0,
                   False, 0.0, 0.0, 0, 0, True, True, True,
                   math.radians(float(twist_deg)), False, False, 0.0, 0)
        except Exception as exc:  # noqa: BLE001
            last_error = "%s: %s" % (type(exc).__name__, exc)
        feature, name, ftype = _last_sweep()
        if feature is not None:
            used_marks = (pmark, kmark)
            break

    # 旧版 IModelDoc2 11 参兜底只在无扭转时启用：旧签名没有 TwistAngle 位，不能假装修成功。
    used_legacy = False
    if feature is None and twist_ctrl == 0 and abs(twist_deg) <= 1e-12:
        path_kind = _select_pair(0, 0)
        try:
            _value(doc, "InsertProtrusionSwept4",
                   True, False, 0, False, False, 0, 0, False, 0, 0, 0)
        except Exception as exc:  # noqa: BLE001
            last_error = "%s: %s" % (type(exc).__name__, exc)
        feature, name, ftype = _last_sweep()
        if feature is not None:
            used_marks = (0, 0)
            used_legacy = True

    if feature is None:
        raise SwError(
            "SWEEP_FAILED：扫掠没成立（最后特征=%r/%r%s）。路径要从轮廓平面出发、"
            "且是一条连续曲线；扭转需走 20 参 FeatureManager API。"
            % (name or "", ftype or "未知", ("；" + last_error) if last_error else "")
        )

    # 回读扭转定义：请求了扭转就必须与请求一致，不一致删掉新建特征再报错（不留坏特征）。
    read_ctrl = None
    read_deg = None
    try:
        defn = _value(feature, "GetDefinition")
        if defn is not None:
            v = _value(defn, "TwistControlType")
            read_ctrl = int(v or 0) if v is not None else 0
            a = _value(defn, "GetTwistAngle")
            read_deg = math.degrees(float(a or 0.0))
    except Exception:  # noqa: BLE001
        read_ctrl = None
        read_deg = None
    if twist_ctrl != 0 or abs(twist_deg) > 1e-12:
        mismatch = (
            read_ctrl is None or read_deg is None
            or int(read_ctrl) != int(twist_ctrl)
            or abs(float(read_deg) - float(twist_deg)) > 1e-3
        )
        if mismatch:
            rollback(doc, [name])
            raise SwError(
                "SWEEP_FAILED：扭转参数回读不一致，已删除新建特征 %s"
                "（请求 TwistControlType=%s / %.4f°，回读 %r / %r°）"
                % (name, twist_ctrl, twist_deg,
                   read_ctrl, round(read_deg, 4) if read_deg is not None else None)
            )

    message = "扫掠 %s 沿 %s（%s）" % (profile, path, path_kind)
    if abs(twist_deg) > 1e-12:
        message += "，扭转 %.4g°" % twist_deg
    out: dict[str, Any] = {
        "ok": True,
        "name": name,
        "type": "sweep",
        "featureType": ftype,
        "profile": profile,
        "path": path,
        "pathKind": path_kind,
        "selectionMarks": {"profile": used_marks[0], "path": used_marks[1]},
        "twist": int(twist_ctrl),
        "twistAngleDeg": float(twist_deg),
        "twistAngleRad": math.radians(float(twist_deg)),
        "options": {
            "twist": int(twist_ctrl),
            "twistAngleDeg": float(twist_deg),
            "legacyApi": bool(used_legacy),
        },
        "newFeatures": [name],
        "message": message,
    }
    if read_ctrl is not None and read_deg is not None:
        out["twistReadback"] = {
            "twistControlType": int(read_ctrl),
            "twistAngleDeg": round(float(read_deg), 6),
        }
    return out


def _sweep_candidates(doc, limit: int = 5) -> dict[str, list[str]]:
    """扫掠失败时给候选（R4，2026-12-20）。

    流水里 15 次失败（7 次最后停在 `草图8`、4 次停在 `螺旋线/涡状线1`）回的
    都是"轮廓要闭合/路径要连续"这类通则，调用方还得自己去特征树里翻名字。
    这里按类型把能当轮廓的草图、能当路径的草图/曲线各列最多 limit 个。

    同名副本 `草图1<2>` 与 `草图1` 只留一个（SW 里 `<n>` 是实例后缀，
    列全了只会让清单变成噪声）。
    """
    sketches: list[str] = []
    curves: list[str] = []
    seen: set[str] = set()

    def _add(bucket: list[str], name: str) -> None:
        base = name.split("<")[0].strip().lower()
        if not base or base in seen:
            return
        seen.add(base)
        bucket.append(name)

    try:
        for item in list_features(doc):
            name = str(item.get("name") or "")
            typ = str(item.get("type") or "")
            if not name:
                continue
            if typ == "ProfileFeature" or typ.startswith("Sketch"):
                _add(sketches, name)
            elif ("Curve" in typ) or ("Helix" in typ) or ("曲线" in name):
                _add(curves, name)
    except Exception as exc:  # noqa: BLE001
        log("扫掠候选读取失败：%s" % exc)
    return {"sketches": sketches[-limit:], "curves": curves[-limit:]}


def _sweep_candidates_note(doc) -> str:
    """候选清单拼成一句话；一个都没读到就回空串（别在错误消息里塞空括号）。"""
    try:
        cands = _sweep_candidates(doc)
    except Exception:  # noqa: BLE001
        return ""
    parts = []
    if cands.get("sketches"):
        parts.append("草图 %s" % "、".join(cands["sketches"]))
    if cands.get("curves"):
        parts.append("曲线 %s" % "、".join(cands["curves"]))
    if not parts:
        return ""
    return "当前件里可用的候选：" + "；".join(parts) + "。"


def sweep_cut(doc, profile: str = "", path: str = "", thin: bool = False,
              thickness_mm: float = 0.0, thickness2_mm: float = 0.0,
              thin_type: int = 0, profile_type: str = "sketch",
              circular_diameter_mm: float = 0.0, guides: list[str] | None = None,
              merge_smooth: bool = False, start_matching: int = 0, end_matching: int = 0,
              twist: int = 0, twist_angle_deg: float = 0.0, keep_tangency: bool = False,
              advanced_smoothing: bool = False, alignment: bool = False,
              path_align: int = 0, propagate: bool = True,
              feat_scope: bool = True, auto_select: bool = True,
              direction: int = 0) -> dict[str, Any]:
    """轮廓沿路径**扫掠切除**（扫掠刀体），扫掠的减料版本。

    参数是照着 SW「切除-扫描」属性面板一项项对齐的：

    | 面板 | 参数 | 落到的 API 位 |
    |---|---|---|
    | 轮廓：草图轮廓 | `profile`（草图名） | 选择集 |
    | 轮廓：圆形轮廓 | `profile_type="circular"` + `circular_diameter_mm` | CircularProfile / CircularProfileDiameter |
    | 轮廓：实体轮廓 | `profile`（实体名）+ `profile_type="solid"` | 选择集（SOLIDBODY） |
    | 路径 | `path` | 选择集 |
    | 引导线 | `guides=[...]`（mark=4） | 选择集 |
    | 合并平滑的面 | `merge_smooth` | BMergeSmoothFaces |
    | 起始/结束处相切类型 | `start_matching` / `end_matching`（0 无 / 1 相切 / 2 垂直） | Start/EndMatchingType |
    | 薄壁特征 | `thin` + `thickness_mm` / `thickness2_mm` / `thin_type` | IsThinBody / Thickness1/2 / ThinType |
    | 扭转控制 | `twist` + `twist_angle_deg` | TwistCtrlOption / TwistAngle(弧度) |
    | 保持相切 / 高级平滑 / 与结束端面对齐 | `keep_tangency` / `advanced_smoothing` / `alignment` | 同名位 |

    API 是 `IFeatureManager::InsertCutSwept5`（22 参，2024 tlb 实读；`InsertSweptCut`
    这个名字不存在，且方法在 IFeatureManager 上，`doc.InsertCutSwept5` 报 AttributeError）。

    判成功两道关：① 调用前后 `GetLastFeatureAdded` 名字必须变（失败时它回上一特征，
    单看类型名会假阳性）；② 前后体积差必须 > 0（刀体没碰到材料就是空切）。
    """
    _require_part(doc, "扫掠切除")
    twist_ctrl, twist_deg = _sweep_twist_options(twist, twist_angle_deg)
    profile = str(profile or "").strip()
    path = str(path or "").strip()
    kind_p = str(profile_type or "sketch").strip().lower()
    circular = kind_p in ("circular", "circle", "圆形", "圆形轮廓")
    if circular:
        if float(circular_diameter_mm or 0.0) <= 0.0:
            raise SwError("BAD_REQUEST：圆形轮廓要同时给 circular_diameter_mm")
    elif not profile:
        raise SwError("BAD_REQUEST：扫掠切除需要 profile（草图名或实体名）")
    if not path:
        raise SwError("BAD_REQUEST：扫掠切除需要 path（草图或曲线特征）")
    # ── R4 前置校验（2026-12-20）：已知注定失败的组合在动 COM 之前就拒 ─────────
    # 实体轮廓这一档在本机 SW2024 SP0.1 上 100% 静默失败（2026-12-15 实测：选择集
    # mark 0/1/4、BODYFEATURE、UseFeatScope/UseAutoSelect 四种组合、螺旋与草图路径
    # 全试过，一律不建特征、体积不变）。原来要跑完整轮两套 mark 才在末尾报同一句，
    # 现在直接在这里回，省掉整轮 COM（含两次选择 + 两次InsertCutSwept5）。
    if kind_p in ("solid", "body", "实体", "实体轮廓"):
        raise SwError(
            "SWEEP_CUT_NO_SOLID_PROFILE：实体轮廓这一档在本机 SW2024 SP0.1 上"
            "InsertCutSwept5 静默失败（SW 侧不认 body 当轮廓，实测选择本身是对的）。"
            "改用草图轮廓（profile_type=sketch）或圆形轮廓（circular）——"
            "把实体截面的边用「转换实体引用」投影到一张草图里，再用那张草图当轮廓。")
    try:
        vol_before = float(mass_properties(doc).get("volume_mm3") or 0.0)
    except Exception:  # noqa: BLE001
        vol_before = 0.0
    before = ""
    try:
        before = str(_value(_value(doc.Extension, "GetLastFeatureAdded"), "Name") or "")
    except Exception:  # noqa: BLE001
        before = ""
    args22 = (bool(propagate), bool(alignment), int(twist_ctrl),
              bool(keep_tangency), bool(advanced_smoothing),
              int(start_matching), int(end_matching),
              bool(thin), float(thickness_mm) * MM, float(thickness2_mm) * MM, int(thin_type),
              int(path_align), bool(feat_scope), bool(auto_select),
              math.radians(float(twist_deg)), bool(merge_smooth),
              False, False, False,
              bool(circular), float(circular_diameter_mm) * MM, int(direction))

    # ── 选择槽位 mark（2026-12-16 实测，重建滚花螺母时抓到）────────────────────
    # 轮廓 mark=1、路径 mark=4 是 SW 认的"分槽"选择：右视基准面上的路径草图（不过轮廓）
    # 只有这组 mark 能建出 SweepCut（实测 mark(1,4) 成，其余 8 组全失败）；
    # 旧代码 profile/path 都 mark=0，靠几何自动归类 —— 路径正好穿过轮廓尖点时能成
    # （v8 的前视面路径），路径不过轮廓时 InsertCutSwept5 一律失败
    # （不建特征，GetLastFeatureAdded 还停在草图）。旧写法 (0,0) 留作兜底。
    curve_like = ("螺旋线" in path) or ("helix" in path.lower())
    # 2026-12-16 加 REFCURVE：投影曲线特征（曲线1 / RefCurve）只有 SelectByID2(名,"REFCURVE")
    # 能选中（REFERENCECURVES/SKETCH 都 False）。
    kinds = (("REFERENCECURVES", "REFCURVE", "SKETCH") if curve_like
             else ("SKETCH", "REFERENCECURVES", "REFCURVE"))

    def _select_for_sweep(pmark, kmark, gmark):
        _clear_selection(doc)
        if not circular:
            if kind_p in ("solid", "body", "实体", "实体轮廓"):
                if not select_by_id2(doc, profile, "SOLIDBODY", append=False, mark=pmark):
                    raise SwError("SELECT_FAILED：选不中扫掠切除的实体轮廓 %s" % profile)
            elif not select_by_id2(doc, profile, "SKETCH", append=False, mark=pmark):
                raise SwError("SELECT_FAILED：选不中扫掠切除的轮廓 %s" % profile)
        pk = ""
        for kind in kinds:
            if select_by_id2(doc, path, kind, append=True, mark=kmark):
                pk = kind
                break
        if not pk:
            raise SwError("SELECT_FAILED：选不中扫掠切除的路径 %s" % path)
        pg: list[str] = []
        for g in (guides or []):
            gname = str(g or "").strip()
            if not gname:
                continue
            okg = select_by_id2(doc, gname, "REFERENCECURVES", append=True, mark=gmark) \
                or select_by_id2(doc, gname, "SKETCH", append=True, mark=gmark)
            if okg:
                pg.append(gname)
        return pk, pg

    feature = None
    name = ""
    kind_name = ""
    path_kind = ""
    picked_guides: list[str] = []
    used_marks = (1, 4)
    for pmark, kmark, gmark in ((1, 4, 8), (0, 0, 4)):
        path_kind, picked_guides = _select_for_sweep(pmark, kmark, gmark)
        # InsertCutSwept5 在 **IFeatureManager** 上（IModelDoc2 的 dispatch 里没有这一支，
        # 直接 doc.InsertCutSwept5 报 AttributeError）。先走 FeatureManager，再退回 doc。
        ok = False
        try:
            _value(doc.FeatureManager, "InsertCutSwept5", *args22)
            ok = True
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            try:
                _value(doc, "InsertCutSwept5", *args22)
            except Exception:  # noqa: BLE001
                pass
        feature = None
        try:
            feature = _value(doc.Extension, "GetLastFeatureAdded")
        except Exception:  # noqa: BLE001
            feature = None
        name = str(_value(feature, "Name") or "")
        try:
            kind_name = str(_value(feature, "GetTypeName2") or "")
        except Exception:  # noqa: BLE001
            kind_name = ""
        used_marks = (pmark, kmark)
        if name and (not before or name != before) and kind_name not in ("", "RefPlane", "ProfileFeature"):
            break  # 成了：这个 mark 槽位作数
    if not name or (before and name == before) or kind_name in ("", "RefPlane", "ProfileFeature"):
        # solid 那一档已在函数开头前置拒绝（R4），这里只剩草图/圆形轮廓两条路。
        # R4：附带候选清单，别让人再去特征树里翻名字。
        # 读树前先清选择集：选完草图/曲线后直接读特征树会阻塞（feat_helix 踩过）。
        try:
            _clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass
        raise SwError(
            "SWEEP_CUT_FAILED：扫掠切除没成立（最后特征=%r/%r）。轮廓要闭合、"
            "轮廓平面要垂直于路径起点、路径要连续。常见三因：① 轮廓草图没闭合"
            "（有缺口/多段没接上）；② 轮廓草图不在路径起点、或所在平面与路径起点不垂直；"
            "③ 路径自身断开（分段草图/曲线有缝），或路径穿过轮廓内部导致自相交。%s"
            % (name, kind_name, _sweep_candidates_note(doc)))
    removed = 0.0
    try:
        vol_after = float(mass_properties(doc).get("volume_mm3") or 0.0)
        removed = vol_before - vol_after
    except Exception:  # noqa: BLE001
        removed = 0.0
    if vol_before and removed <= 1e-6:
        raise SwError(
            "SWEEP_CUT_EMPTY：特征建出来了但一点料都没切掉（%s）。刀体没碰到实体——"
            "检查轮廓是否落在材料外侧、路径是否穿过实体。" % name)
    return {
        "ok": True,
        "name": name,
        "type": "sweep_cut",
        "featureType": kind_name,
        "profile": profile or ("圆形 Ø%s" % circular_diameter_mm),
        "profileType": ("circular" if circular else kind_p),
        "path": path,
        "pathKind": path_kind,
        "guides": picked_guides,
        "selectionMarks": {"profile": used_marks[0], "path": used_marks[1]},
        "removed_mm3": round(removed, 3),
        "volume_mm3": round(vol_before - removed, 3) if vol_before else None,
        "options": {
            "thin": bool(thin), "thicknessMm": thickness_mm,
            "thickness2Mm": thickness2_mm, "thinType": int(thin_type),
            "mergeSmooth": bool(merge_smooth), "startMatching": int(start_matching),
            "endMatching": int(end_matching), "twist": int(twist_ctrl),
            "twistAngleDeg": float(twist_deg), "keepTangency": bool(keep_tangency),
            "advancedSmoothing": bool(advanced_smoothing), "alignment": bool(alignment),
        },
        "newFeatures": [name],
        "message": "扫掠切除 %s 沿 %s（%s），切掉 %.3f mm³"
                   % (profile or "圆形轮廓", path, path_kind, removed),
    }


def _build_counts(doc) -> dict[str, int]:
    """轻量计数：只用于回滚核对，避免在失败路径整树扫描。"""
    counts = {"features": -1, "solids": -1}
    try:
        counts["features"] = int(_value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        pass
    for getter in (lambda: doc.GetBodies2(0, False),
                   lambda: doc.Extension.GetBodies2(0, False)):
        try:
            bodies = getter()
            counts["solids"] = 0 if bodies is None else len(list(bodies))
            break
        except Exception:  # noqa: BLE001
            continue
    return counts


def _build_created_names(created) -> list[str]:
    names: list[str] = []
    for item in created or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def build(doc, steps: list[dict[str, Any]], atomic: bool = True) -> dict[str, Any]:
    """按顺序跑 sketch / extrude（含 cut）步骤，最后回读体积与包围盒。

    atomic=True 时某一步失败会删掉本次调用已经建出来的特征，零件回到调用前。
    """
    _require_part(doc, "建模")
    try:
        build_spec.validate_build_steps(steps)
    except build_spec.BuildSpecError as exc:
        raise SwError(f"BAD_REQUEST：{exc}") from exc
    started = time.perf_counter()
    try:
        _initial_sketches, known_names, tree_ok = _precheck_build_sketch_refs(doc, steps)
    except _SketchRefError as exc:
        return _missing_sketch_failure(
            doc_title(doc), exc, (time.perf_counter() - started) * 1000)
    created: list[dict[str, Any]] = []
    completed_steps: list[dict[str, Any]] = []
    before_counts = _build_counts(doc)
    current_step: dict[str, Any] = {"index": None, "op": None}
    try:
        for index, step in enumerate(steps, start=1):
            step_started = time.perf_counter()
            if not isinstance(step, dict):
                raise SwError(f"BAD_REQUEST：第 {index} 步不是对象")
            op = str(step.get("op", "")).strip().lower()
            current_step = {"index": index, "op": op}
            if op != "sketch" and tree_ok:
                # 同批前面有 sketch 步时，用 SW 刚生成的真实草图名再核对一次。
                _check_step_sketch_refs(doc, step, index, known_names)
            # 卡死诊断：真挂住时从 stderr 最后一格就知道是哪一步、哪个草图。
            # stderr 不进 stdout 协议，加它没有风险。带时间戳，便于崩溃后还原步骤节奏。
            if op == "sketch":
                step_desc = "on=%s entities=%s" % (
                    str(step.get("on", "front")),
                    len(step.get("entities") or []) if isinstance(step.get("entities"), list) else "?")
            else:
                step_desc = "sketch=%s depth=%s end=%s reverse=%s" % (
                    str(step.get("sketch", "") or ""),
                    step.get("depth", ""),
                    step.get("end", ""),
                    bool(step.get("reverse", False)))
            print("sw_forge build step %d: %s %s ts=%s" % (
                index, op, step_desc, time.strftime("%Y-%m-%d %H:%M:%S")),
                file=sys.stderr, flush=True)
            if op == "sketch":
                created.append(sketch(doc, on=str(step.get("on", "front")),
                                      entities=step.get("entities") or [],
                                      constraints=step.get("constraints") or None,
                                      dimensions=step.get("dimensions") or None,
                                      pattern=step.get("pattern") or None,
                                      rotate_deg=step.get("rotate_deg") or step.get("rotateDeg") or None,
                                      coords=step.get("coords")))
            elif op in ("extrude", "cut"):
                if step.get("thin"):
                    created.append(extrude_thin(
                        doc,
                        sketch_name=str(step.get("sketch", "") or ""),
                        depth_mm=float(step.get("depth", 10.0)),
                        thickness_mm=float(step.get("thickness", 2.0)),
                        thickness2_mm=float(step.get("thickness2", 0.0) or 0.0),
                        thin_type=str(step.get("thin_type", "one_direction")
                                      or "one_direction"),
                        reverse=bool(step.get("reverse", False)),
                        merge=bool(step.get("merge", True)),
                        cap_ends=bool(step.get("cap_ends", False)),
                        draft_deg=float((step.get("draft") if step.get("draft") is not None else step.get("draft_deg", 0.0)) or 0.0),
                        cut=(op == "cut"),
                        direction=step.get("direction"),
                    ))
                else:
                    step_cut = (op == "cut") or bool(step.get("cut", False))
                    step_flip_side = bool(step.get(
                        "flip_side",
                        step.get("flipSide", step.get("flip", False) if step_cut else False),
                    ))
                    step_end = step.get("end")
                    step_end_condition = step.get("end_condition")
                    created.append(extrude(
                    doc,
                    sketch_name=str(step.get("sketch", "") or ""),
                    depth_mm=float(step.get("depth", 10.0)),
                    end=str(step_end or "blind"),
                    end_condition=step_end_condition,
                    end_ref=step.get("end_ref"),
                    up_to=step.get("up_to"),
                    both_ends=bool(step.get("both_ends", False)),
                    cut=step_cut,
                    reverse=bool(step.get("reverse", False)),
                    merge=bool(step.get("merge", True)),
                    draft_deg=float((step.get("draft") if step.get("draft") is not None else step.get("draft_deg", 0.0)) or 0.0),
                    # one_way：cut 只朝一侧切（不加就是老的双向盲切）
                    one_way=bool(step.get("one_way", False)),
                    direction=step.get("direction"),
                    # flip_side：cut 反侧切除（FeatureCut4 的第 2 参数 Flip）；兼容 cut 步写 flip
                    flip_side=step_flip_side,
                    skip_cut_precheck=bool(step.get("skip_cut_precheck", False)),
                    allow_hole_collision=bool(step.get("allow_hole_collision", False)),
                ))
            elif op == "revolve":
                created.append(revolve(
                    doc,
                    sketch_name=str(step.get("sketch", "") or ""),
                    angle_deg=float(step.get("angle", 360.0)),
                    flip=bool(step.get("flip", False)),
                    cut=bool(step.get("cut", False)),
                    merge=bool(step.get("merge", True)),
                    thin=bool(step.get("thin", False)),
                    thickness_mm=float(step.get("thickness", 0.0) or 0.0),
                    thickness2_mm=float(step.get("thickness2", 0.0) or 0.0),
                    thin_type=str(step.get("thin_type", "one_direction")
                                  or "one_direction"),
                ))
            elif op == "loft":
                explicit = step.get("profiles") or []
                if not explicit and step.get("sketch"):
                    explicit = [str(step.get("sketch"))]
                created.append(loft(
                    doc,
                    profiles=list(explicit) or None,
                    planes=list(step.get("planes") or []) or None,
                    guides=list(step.get("guides") or []) or None,
                    keep_tangency=(bool(step.get("keep_tangency"))
                                   if step.get("keep_tangency") is not None else None),
                    guide_influence=int(step.get("guide_influence", 0) or 0),
                ))
            elif op == "plane":
                if step.get("curve"):
                    created.append(plane_on_curve(
                        doc,
                        curve=str(step.get("curve")),
                        point_mm=step.get("point"),
                    ))
                else:
                    created.append(ref_plane(
                        doc,
                        on=str(step.get("on", "front")),
                        distance_mm=float(step.get("distance", 50.0)),
                        flip=bool(step.get("flip", False)),
                    ))
            elif op == "sweep":
                twist_val = step.get("twist", 0)
                twist_ang = step.get(
                    "twist_angle_deg",
                    step.get("twist_angle", step.get("twist_deg", 0.0)),
                )
                created.append(sweep(
                    doc,
                    profile=str(step.get("profile") or step.get("sketch") or ""),
                    path=str(step.get("path") or ""),
                    twist=twist_val,
                    twist_angle_deg=twist_ang if twist_ang is not None else 0.0,
                ))
            else:
                raise SwError(
                    f"BAD_REQUEST：第 {index} 步的 op={op!r} 还不支持"
                    "（本版支持 sketch / plane / extrude / cut / revolve / loft / sweep）"
                )
            created[-1]["step"] = index
            new_name = str((created[-1] or {}).get("name") or "").strip()
            if new_name:
                known_names.add(new_name.casefold())
            step_ms = int((time.perf_counter() - step_started) * 1000)
            completed_steps.append({
                "index": index, "op": op, "name": new_name, "elapsedMs": step_ms,
            })
            # T53/T11（2027-01-01）：每步成功写一行结构化进度，桥超时回包据此
            # 报已完成步骤与已写入特征树的特征名，调用方回读后拆批续跑。
            try:
                print("sw_forge build done " + json.dumps(
                    {"index": index, "op": op, "name": new_name,
                     "elapsedMs": step_ms,
                     "ts": time.strftime("%Y-%m-%d %H:%M:%S")},
                    ensure_ascii=False), file=sys.stderr, flush=True)
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001 - 非 SwError 也必须回滚，不能把半成品留在文档里
        if isinstance(exc, SwError):
            error_text = str(exc)
        else:
            error_text = "BUILD_FAILED：%s: %s" % (type(exc).__name__, exc)
        try:
            print("sw_forge build fail step=%s op=%s ts=%s error=%s" % (
                current_step.get("index"), current_step.get("op"),
                time.strftime("%Y-%m-%d %H:%M:%S"), error_text[:240]),
                file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass
        report: dict[str, Any] = {
            "ok": False,
            "error": error_text,
            "errorType": type(exc).__name__,
            "failedStep": current_step,
            "completedSteps": completed_steps,
            "created": created,
            "doc": doc_title(doc),
        }
        if getattr(exc, "data", None) is not None:
            # T30/T50：把写前诊断（断口坐标/实体连通分量等）原样带到 build 回包，
            # 不仅留在异常字符串里，调用方/日志可结构化查阅。
            report["errorData"] = exc.data
        if isinstance(exc, _SketchRefError):
            report["errorType"] = "SwError"
            report["sketchRefError"] = True
            report["availableSketches"] = list(exc.available)
            report["suggestedSketches"] = list(exc.suggested)
        if atomic:
            names = _build_created_names(created)
            removed: list[str] = []
            rollback_error = None
            try:
                removed = list(rollback(doc, names) or [])
            except Exception as rb_exc:  # noqa: BLE001 - 回滚异常不覆盖主错误
                rollback_error = "%s: %s" % (type(rb_exc).__name__, rb_exc)
            report["rolled_back"] = removed
            if rollback_error:
                report["rollbackError"] = rollback_error
            # 只对 rollback 没确认删掉的名字回查，避免全量树扫描。
            residual: list[str] = []
            removed_set = set(removed)
            for name in names:
                if name in removed_set:
                    continue
                try:
                    if find_feature(doc, name) is not None:
                        residual.append(name)
                except Exception:  # noqa: BLE001 - 查不到不等于已删，保守记残留
                    residual.append(name)
            report["rollbackResidual"] = residual
            after_counts = _build_counts(doc)
            report["rollbackCheck"] = {
                "before": before_counts,
                "after": after_counts,
                "restored": bool(before_counts == after_counts and not residual),
            }
        try:
            report.update(geometry_snapshot(doc))
            # R6（2026-12-21）：atomic 回滚后再读几何，体积是**回滚后**的，不是失败那一刻的。
            # 不说清楚会被当成"失败步建出来一半的体积"去对账。
            if report.get("rolled_back"):
                report["geometryNote"] = ("几何量在回滚后回读：本次已建特征 %s 已删除，"
                                          "volume 是回到调用前的值，不是失败步的中间状态"
                                          % ", ".join(report["rolled_back"]))
        except Exception:  # noqa: BLE001
            pass
        report["duration_ms"] = int((time.perf_counter() - started) * 1000)
        return report

    report = {
        "ok": True,
        "doc": doc_title(doc),
        "created": created,
        "completedSteps": completed_steps,
        # 新特征名直接取各步回包，不再做整树差集（读一次树几十秒到几分钟）
        "newFeatures": [c.get("name") for c in created if c.get("name")],
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }
    report.update(geometry_snapshot(doc))
    after_counts = _build_counts(doc)
    sol_before = before_counts.get("solids") if isinstance(before_counts, dict) else None
    sol_after = after_counts.get("solids") if isinstance(after_counts, dict) else None
    sol_delta = (int(sol_after) - int(sol_before)
                 if sol_before is not None and sol_after is not None
                 and sol_before >= 0 and sol_after >= 0 else None)
    report["solidCountBefore"] = sol_before
    report["solidCountAfter"] = sol_after
    report["solidCountDelta"] = sol_delta
    solid_warnings = []
    for c in created:
        if isinstance(c, dict) and c.get("warning") and "SOLID_COUNT_CHANGED" in str(c.get("warning")):
            solid_warnings.append({
                "step": c.get("step"), "name": c.get("name"),
                "solidCountBefore": c.get("solidCountBefore"),
                "solidCountAfter": c.get("solidCountAfter"),
                "solidCountDelta": c.get("solidCountDelta"),
                "warning": c.get("warning"),
            })
    if sol_delta not in (None, 0) and not solid_warnings:
        solid_warnings.append({
            "step": None, "name": None,
            "solidCountBefore": sol_before,
            "solidCountAfter": sol_after,
            "solidCountDelta": sol_delta,
            "warning": "SOLID_COUNT_CHANGED：整批 build 后实体数 %s→%s（delta %+d），请回读 inspect.bodies[] 定位未合并/悬空实体。"
                       % (sol_before, sol_after, sol_delta),
        })
    if solid_warnings:
        report["solidWarnings"] = solid_warnings
        report["solidCountChanged"] = True
        text = "；".join(str(w.get("warning")) for w in solid_warnings)
        report["warning"] = (str(report.get("warning") or "") + "；" + text).strip("；")
    return report


def rebuild_report(doc) -> dict[str, Any]:
    """重建一次并回读体积/包围盒。逐特征的错误码还没接（本机未验证）。"""
    flag = None
    try:
        flag = bool(_value(doc, "EditRebuild3"))
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：重建失败（{type(exc).__name__}: {exc}）") from exc
    report: dict[str, Any] = {
        "ok": True,
        "rebuilt": flag,
        "doc": doc_title(doc),
        "features": [{"name": n, "type": k} for n, k, _f in tree_items(doc)],
    }
    report.update(geometry_snapshot(doc))
    return report


def _require_selection(doc):
    n = 0
    try:
        n = int(_value(doc.SelectionManager, "GetSelectedObjectCount2", -1))
    except Exception:  # noqa: BLE001
        pass
    if n < 1:
        raise SwError("COM_ERROR：当前没有选中任何面/边（先用 sw_feat_pick 选）")


def hole(doc, points, diameter_mm, end="through_all", depth_mm=None) -> dict[str, Any]:
    """孔：在 front 平面（z=0）按给定点打圆孔（草图圆 + 切除几何等价）。"""
    _require_part(doc, "打孔")
    if not points:
        raise SwError("BAD_REQUEST：points 不能为空")
    if float(diameter_mm) <= 0:
        raise SwError("BAD_REQUEST：diameter_mm 必须为正")
    end = (end or "through_all").strip().lower()
    if end not in ("through_all", "blind"):
        raise SwError("BAD_REQUEST：end 只能是 through_all / blind")
    if end == "blind" and depth_mm is None:
        raise SwError("BAD_REQUEST：blind 孔需要 depth_mm")
    sm = doc.SketchManager
    sm.InsertSketch(True)
    _draw_entities(sm, [
        {"type": "circle", "center": list(points[0]), "diameter": float(diameter_mm)}
    ])
    sm.InsertSketch(True)
    # 新草图 = 刚退出草图后 SW 加进来的最后一个特征，不读整树
    sketch_feat = _value(doc.Extension, "GetLastFeatureAdded")
    created = [str(_value(sketch_feat, "Name"))] if sketch_feat is not None else []
    if not created or not created[-1]:
        raise SwError("COM_NULL：草图圆没建出来")
    profile = find_feature(doc, created[-1])
    if profile is None:
        raise SwError("NO_ACTIVE_DOC：找不到新草图")
    _clear_selection(doc)
    if not _select(profile):
        raise SwError("COM_ERROR：选不中草图")
    cond = 4 if end == "through_all" else 1
    depth_val = float(depth_mm) if end == "blind" else 0.0
    feature = _value(
        doc.FeatureManager, "FeatureCut4",
        False, False, False,
        cond, cond,
        depth_val * MM, depth_val * MM,
        False, False, False, False,
        0.0, 0.0,
        False, False, False, False,
        False, True, True,
        False, False, False,
        0, 0.0, False,
        True,
    )
    if feature is None:
        rollback(doc, created)
        raise SwError("COM_NULL：孔的切除没生成")
    cut_name = ""
    try:
        cut_name = str(_value(feature, "Name"))
    except Exception:  # noqa: BLE001
        cut_name = ""
    return {
        "op": "hole",
        "name": cut_name,
        "sketch": created[-1],
        "diameter_mm": float(diameter_mm),
        "end": end,
        "depth_mm": float(depth_mm) if end == "blind" else None,
        "points": [list(p[:3]) for p in points],
    }


def _auto_axis(doc):
    for _name, kind, feat in tree_items(doc):
        if kind == "RefAxis":
            return _name
    return None


def pattern(doc, feature, kind="linear", count=2, spacing_mm=10.0, angle_deg=0.0,
            equal_spacing=True, flip=False, flip2=False, geometry_pattern=False) -> dict[str, Any]:
    """阵列：feature 为种子特征名（特征树准确名）。"""
    _require_part(doc, "阵列")
    if not feature:
        raise SwError("BAD_REQUEST：feature 不能为空")
    if int(count) < 2:
        raise SwError("BAD_REQUEST：count 至少 2")
    if kind not in ("linear", "circular"):
        raise SwError("BAD_REQUEST：kind 只能是 linear / circular")
    feat = find_feature(doc, feature)
    if feat is None:
        raise SwError(f"NO_ACTIVE_DOC：找不到特征 {feature!r}")
    _clear_selection(doc)
    if not _select(feat):
        raise SwError("COM_ERROR：选不中种子特征")
    method = "FeatureLinearPattern2" if kind == "linear" else "FeatureCircularPattern2"
    total_angle = float(angle_deg) if (kind == "circular" and not equal_spacing) else float(angle_deg) * float(count)
    if kind == "linear":
        args = (int(count), float(spacing_mm) * MM, False, False,
                False, False, False, False,
                False, False, False, False, False,
                bool(geometry_pattern), False, False)
    else:
        args = (int(count), float(total_angle) * MM,
                0.0, 0.0, 0.0,
                False, False, False, False, False,
                bool(geometry_pattern), False, False, False, False)
    try:
        created = _value(doc.FeatureManager, method, *args)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：{method} 调用失败（{exc}）") from exc
    if created is None:
        raise SwError(f"COM_NULL：{method} 没生成阵列")
    try:
        instances = int(_value(created, "GetInstancesCount"))
    except Exception:  # noqa: BLE001
        # 取不到实测就明确报"未校验"，绝不拿请求值冒充（齿轮阵列事故的教训）。
        instances = None
    return {
        "op": "pattern",
        "name": str(_value(created, "Name")),
        "method": method,
        "feature": feature,
        "kind": kind,
        "count": int(count),
        "totalAngleDeg": total_angle if kind == "circular" else None,
        "instances": instances,
        "instancesVerified": instances is not None,
    }


def fillet(doc, edges, radius_mm) -> dict[str, Any]:
    """圆角：edges 为边中点 [x,y,z] 数组。"""
    _require_part(doc, "圆角")
    if not edges:
        raise SwError("BAD_REQUEST：edges 不能为空")
    if float(radius_mm) <= 0:
        raise SwError("BAD_REQUEST：radius_mm 必须为正")
    _clear_selection(doc)
    for p in edges:
        pt = [float(v) for v in p][:3] + [0.0] * (3 - len(p[:3]))
        _pick_by_ray(doc, pt, type_wanted=1, append=True)
    picked = _picked_objects(doc)
    if not picked:
        raise SwError("COM_ERROR：一条边都没选中（射线打不中，检查 edges 中点是否真在实体棱上）")
    try:
        # 边已在选择集里，RadiusCount/Radius 传 0 让 SW 用当前选择集：
        # 传 (len(picked), picked) 会报 -2147352571「类型不匹配」（2026-12-10 实测）。
        feat = _value(doc.FeatureManager, "FeatureFillet3", 2, float(radius_mm) * MM,
                      0, 0, 0, 0, 0, 0, None, None, None, None, None, None)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：FeatureFillet3 失败（{exc}）") from exc
    if feat is None:
        raise SwError("COM_NULL：圆角没生成")
    return {"op": "fillet", "name": str(_value(feat, "Name")), "radius_mm": float(radius_mm)}


def chamfer(doc, edges, width_mm, angle_deg=45.0) -> dict[str, Any]:
    """倒角：edges 为边中点 [x,y,z] 数组。"""
    _require_part(doc, "倒角")
    if not edges:
        raise SwError("BAD_REQUEST：edges 不能为空")
    if float(width_mm) <= 0:
        raise SwError("BAD_REQUEST：width_mm 必须为正")
    _clear_selection(doc)
    for p in edges:
        pt = [float(v) for v in p][:3] + [0.0] * (3 - len(p[:3]))
        _pick_by_ray(doc, pt, type_wanted=1, append=True)
    picked = _picked_objects(doc)
    if not picked:
        raise SwError("COM_ERROR：一条边都没选中（射线打不中，检查 edges 中点是否真在实体棱上）")
    try:
        # 本机 SW2024 没有 FeatureManager.FeatureChamfer，只有 InsertFeatureChamfer
        # （ChamferType=1）。边靠当前选择集，不再传数组。
        feat = _value(doc.FeatureManager, "InsertFeatureChamfer",
                      1, 1, float(width_mm) * MM, math.radians(float(angle_deg)),
                      float(width_mm) * MM, 0, 0, 0)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：InsertFeatureChamfer 失败（{exc}）") from exc
    if feat is None:
        raise SwError("COM_NULL：倒角没生成")
    return {"op": "chamfer", "name": str(_value(feat, "Name")),
            "width_mm": float(width_mm), "angle_deg": float(angle_deg)}


def shell(doc, faces, thickness_mm, outward=False) -> dict[str, Any]:
    """抽壳：faces 为要移除的面中心 [x,y,z] 数组；空数组=封闭抽壳。"""
    _require_part(doc, "抽壳")
    if float(thickness_mm) <= 0:
        raise SwError("BAD_REQUEST：thickness_mm 必须为正")
    _clear_selection(doc)
    if faces:
        for p in faces:
            pt = [float(v) for v in p][:3] + [0.0] * (3 - len(p[:3]))
            _pick_by_ray(doc, pt, type_wanted=2, append=True)
        picked = _picked_objects(doc)
        if not picked:
            raise SwError("COM_ERROR：一个面都没选中（射线打不中，检查面中心坐标是否真在实体面上）")
        try:
            # InsertFeatureShell 是 IModelDoc2 的方法，不在 FeatureManager 上
            # （挂错对象报「<unknown>.InsertFeatureShell」）；面靠当前选择集。
            feat = doc.InsertFeatureShell(float(thickness_mm) * MM, bool(outward))
        except Exception as exc:  # noqa: BLE001
            raise SwError(f"COM_ERROR：抽壳失败（{exc}）") from exc
    else:
        try:
            feat = doc.InsertFeatureShell(float(thickness_mm) * MM, bool(outward))
        except Exception as exc:  # noqa: BLE001
            raise SwError(f"COM_ERROR：封闭抽壳失败（{exc}）") from exc
    # 返回值恒 None（InsertFeatureShell 无返回值），按树里最后一个特征认。
    if feat is None:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
    if feat is None:
        raise SwError("COM_NULL：抽壳没生成")
    return {"op": "shell", "name": str(_value(feat, "Name")),
            "thickness_mm": float(thickness_mm), "outward": bool(outward)}

class _SketchRefError(SwError):
    """build 草图名预检/解析失败；带上候选信息供回包结构化展示。"""

    def __init__(self, message, step_index=None, op="", requested="",
                 available=None, suggested=None):
        super().__init__(message)
        self.step_index = step_index
        self.op = op
        self.requested = requested
        self.available = list(available or [])
        self.suggested = list(suggested or [])


def _tree_entry_readable(doc) -> bool:
    """特征树入口能不能读到：读不到就是"读取失败"，不能当成"空树"。

    `tree_items()` 会把 `FirstFeature` 读失败异常吞掉并返回空列表，空列表又会被
    build 写前预检当成"这个零件真的没有草图"而拦下正常构建（2026-12-30 实测：
    T2 扫掠回归的假 doc 就是这么被误拦成 SKETCH_NOT_FOUND 的）。
    """
    try:
        _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        return False
    return True


def _build_name_sets(doc):
    sketches: list[str] = []
    all_names: set[str] = set()
    if not _tree_entry_readable(doc):
        # 树读不到：按"读取失败"上报，让调用方跳过预检，交给各 op 自己报错。
        return sketches, all_names, False
    ok = True
    try:
        items = tree_items(doc)
    except Exception:  # noqa: BLE001
        items = []
        ok = False
    for name, kind, _feat in items:
        text = str(name)
        all_names.add(text.casefold())
        if kind == "ProfileFeature" and text not in sketches:
            sketches.append(text)
    return sketches, all_names, ok


def _build_sketch_suggestions(requested: str, sketches: list[str]) -> list[str]:
    requested = str(requested or "").strip()
    if not requested:
        return []
    out: list[str] = []

    def add(name):
        if name in sketches and name not in out:
            out.append(name)

    def _num_key(text):
        m = re.match(r"^\s*(草图|Sketch)\s*(\d+)\s*$", text or "", flags=re.I)
        if not m:
            return None
        return (m.group(1).casefold(), int(m.group(2)))

    want = _num_key(requested)
    if want:
        same = []
        for name in sketches:
            got = _num_key(name)
            if got and got[0] == want[0]:
                same.append((abs(got[1] - want[1]), 0 if got[1] >= want[1] else 1, got[1], name))
        for _gap, _side, _num, name in sorted(same):
            add(name)
    for name in difflib.get_close_matches(requested, sketches, n=2, cutoff=0.3):
        add(name)
    return out[:3]


def _build_sketch_refs(step: dict[str, Any]):
    """返回某一步显式引用的草图/轮廓名：[(label, name, 可省略自动取最新)]。"""
    op = str(step.get("op") or "").strip().lower()
    refs: list[tuple[str, str, bool]] = []

    def add(label, raw, can_omit=True):
        if isinstance(raw, str) and raw.strip():
            refs.append((label, raw.strip(), can_omit))

    if op in ("extrude", "cut", "revolve"):
        add("sketch", step.get("sketch"), True)
    elif op == "loft":
        profiles = step.get("profiles")
        if isinstance(profiles, list) and profiles:
            for i, p in enumerate(profiles, start=1):
                add("profiles[%d]" % i, p, True)
        else:
            add("sketch", step.get("sketch"), True)
    elif op == "sweep":
        add("profile", step.get("profile") or step.get("sketch"), True)
        raw_path = step.get("path")
        if isinstance(raw_path, str) and raw_path.strip():
            refs.append(("path", raw_path.strip(), False))
    return refs


def _sketch_ref_error(doc, requested, what="", op="", step_index=None):
    sketches, _all_names, tree_ok = _build_name_sets(doc)
    suggested = _build_sketch_suggestions(requested, sketches)
    where = ""
    if step_index is not None:
        where = "第 %d 步 %s 的" % (step_index, op or "特征")
    elif op:
        where = "%s 的" % op
    msg = "SKETCH_NOT_FOUND：%s%s %r 不存在" % (where, what or "草图", requested)
    if suggested:
        msg += "；最接近：%s" % "、".join(suggested)
    if sketches:
        msg += "；可用草图：%s" % "、".join(sketches)
        latest = sketches[-1]
        if "path" not in (what or ""):
            msg += "（省略 sketch 时默认使用最新草图 %s）" % latest
    elif tree_ok:
        msg += "；树里当前没有草图"
    else:
        msg += "；特征树读取失败，无法列可用草图"
    return _SketchRefError(
        msg, step_index=step_index, op=op or "", requested=requested,
        available=sketches, suggested=suggested)


def _check_step_sketch_refs(doc, step, step_index, known_names=None):
    """执行某步前核对显式草图名是否存在；known_names 为当前可用特征名集合。"""
    refs = _build_sketch_refs(step)
    if known_names is None:
        _sketches, known_names, tree_ok = _build_name_sets(doc)
        if not tree_ok:
            return refs
    op = str(step.get("op") or "").strip().lower()
    for label, name, _can_omit in refs:
        if name.casefold() in known_names:
            continue
        # created 名可能没回读全：缺名时只对这一个名字复查一次特征树，避免误拦。
        try:
            if find_feature(doc, name) is not None:
                known_names.add(name.casefold())
                continue
        except Exception:  # noqa: BLE001
            pass
        # 直接指定了名字却不存在：给出可用草图和最近名称，不让 COM 先写坏再回滚。
        if label == "path":
            # 路径也可能是曲线特征；错误提示用草图候选兜底。
            raise _sketch_ref_error(doc, name, "path", op, step_index)
        raise _sketch_ref_error(doc, name, "草图/" + label, op, step_index)
    return refs


def _precheck_build_sketch_refs(doc, steps):
    """build 写前预检：有缺失草图名且此前没有本批 sketch 步骤时直接拦下。

    同一批里前面有 sketch 步时，新草图名要等 SW 实际生成后才能核对，留给执行
    循环在下一步前调用 _check_step_sketch_refs。返回初始
    (sketches, known_names, tree_ok)；特征树读取失败时 tree_ok=False，跳过预检
    交给各 op 自己报错，避免短暂 COM 抖动把正常 build 误拦。
    """
    sketches, known_names, tree_ok = _build_name_sets(doc)
    if not tree_ok:
        return sketches, known_names, tree_ok
    prior_sketch = False
    for index, step in enumerate(steps, start=1):
        op = str(step.get("op") or "").strip().lower()
        if op == "sketch":
            prior_sketch = True
            continue
        if prior_sketch:
            continue
        _check_step_sketch_refs(doc, step, index, known_names)
    return sketches, known_names, tree_ok


def _missing_sketch_failure(doc_title_value, error, duration_ms):
    return {
        "ok": False,
        "error": str(error),
        "errorType": "SwError",
        "failedStep": {"index": getattr(error, "step_index", None),
                       "op": getattr(error, "op", "") or None},
        "created": [],
        "doc": doc_title_value,
        "precheck": True,
        "modelUntouched": True,
        "availableSketches": list(getattr(error, "available", []) or []),
        "suggestedSketches": list(getattr(error, "suggested", []) or []),
        "rolled_back": [],
        "rollbackResidual": [],
        "duration_ms": int(duration_ms),
    }


# ---------------------------------------------------------------- T30 第三批切片
# 2026-12-28：① 闭合预检从 extrude/cut 推广到 revolve / extrude_thin；
# ② 筋特征（Rib）材料侧预检。两者都只出"决策/事实"，阻断由 call op 层决定。


def contour_gate(contour, *, thin=False, has_centerline=None, op="extrude"):
    """把轮廓闭合读数翻成三态决策（纯规则，零 COM，可离线测）。

    extrude/cut 的硬阻断口径不变（闭合为 False 就拦），这里只是把同一份读数
    推广给另外两个特征，并区分"开放轮廓本来就是合法"的情形：

    - ``thin=True``（薄壁拉伸/薄壁旋转）：开口轮廓是常态，只 warn；
    - ``op="revolve"`` + 草图里有中心线：轮廓可以靠中心线成面（半剖轮廓），
      只 warn；中心线状态读不到时同样只 warn，不冒充"没有中心线"；
    - 其余（实体拉伸式要求整圈闭合、旋转且确认无中心线）：block。

    返回 ``{decision: pass|warn|block, code, reason, ...}``；``closed`` 为
    ``None`` 表示读不到，一律 pass——读不到不能冒充"未闭合"。
    """
    contour = contour or {}
    closed = contour.get("closed")
    open_count = int(contour.get("openEndpointCount") or 0)
    base = {
        "op": op,
        "closed": closed,
        "openEndpointCount": open_count,
        "openEndpoints": list(contour.get("openEndpoints") or [])[:8],
        "thin": bool(thin),
        "hasCenterline": has_centerline,
    }
    if closed is True:
        return dict(base, decision="pass", code="", reason="轮廓闭合")
    if closed is None:
        return dict(base, decision="pass", code="",
                    reason="闭合状态读不到（不冒充未闭合）")
    if thin:
        return dict(base, decision="warn", code="CONTOUR_OPEN_THIN",
                    reason="薄壁特征允许开口轮廓（%d 个断口），按壁厚沿轮廓长壳" % open_count)
    if op == "revolve":
        if has_centerline is True:
            return dict(base, decision="warn", code="CONTOUR_OPEN_AXIS_DEPENDENT",
                        reason=("轮廓有 %d 个断口，靠草图中心线成面；"
                                "若 SW 报空请先闭合轮廓" % open_count))
        if has_centerline is None:
            return dict(base, decision="warn", code="CONTOUR_OPEN_AXIS_UNKNOWN",
                        reason=("轮廓有 %d 个断口，草图中心线状态读不到；"
                                "旋转必须靠中心线成面，失败时先补中心线" % open_count))
    return dict(base, decision="block", code="CONTOUR_NOT_CLOSED",
                reason="实体特征要求闭合轮廓，发现 %d 个断口" % open_count)


def _sketch_segment_samples_mm(profile, frame, limit: int = 6) -> list[dict[str, Any]]:
    """取草图轮廓段的中点（模型 mm）+ 草图平面法向，作筋的材料侧射线采样点。

    筋的加厚方向是**草图平面法向**（InsertRib 的厚度沿 n 两侧/单侧），
    所以采样方向与切除预检同一个 n，不用平面内线法向。
    """
    if not isinstance(frame, dict):
        return []
    origin = frame.get("origin_mm")
    n = frame.get("n")
    u = frame.get("u")
    v = frame.get("v")
    if not (origin and n and u and v):
        return []
    ln = math.sqrt(sum(float(c) * float(c) for c in n)) or 1.0
    n_dir = [float(c) / ln for c in n]
    pack = _sketch_profile_segments_mm(profile)
    if not pack:
        return []
    out: list[dict[str, Any]] = []
    for seg in pack.get("profile") or []:
        a = seg.get("from")
        b = seg.get("to")
        if not a or not b:
            continue
        dx = float(b[0]) - float(a[0])
        dy = float(b[1]) - float(a[1])
        length = math.hypot(dx, dy)
        if length <= 1e-9:
            continue
        mx = (float(a[0]) + float(b[0])) / 2.0
        my = (float(a[1]) + float(b[1])) / 2.0
        mid = [float(origin[i]) + mx * float(u[i]) + my * float(v[i]) for i in range(3)]
        out.append({
            "mid": [round(c, 4) for c in mid],
            "normal": [round(c, 6) for c in n_dir],
            "lengthMm": round(length, 3),
        })
        if len(out) >= limit:
            break
    return out


def rib_material_precheck(doc, profile, frame) -> dict[str, Any]:
    """筋特征材料侧预检（advisory，只提示不阻断）。

    沿草图平面法向 ``±n`` 从每段中点打射线，统计两侧有没有料。筋常画在空腔里、
    线两侧沿法向都可能是空气却是合法筋（厚度长到两面之间），所以这里**不做
    写前阻断**，只把事实回给调用方：生成失败时能据此判断"是不是两侧都悬空"，
    并提示先试 ``reverse_material`` / ``reverse_thickness``。

    接口不可用/读不到段时回 ``performed=False`` 并给 ``reason``，不冒充"无料"。
    """
    base: dict[str, Any] = {"performed": False, "method": "SelectByRay"}
    samples = _sketch_segment_samples_mm(profile, frame)
    if not samples:
        base["reason"] = "读不到草图轮廓段中点（0 段可采样）"
        return base
    _ray = globals().get("_ray_hits_face")
    if _ray is None:  # 射线探测接口还没落到本文件时如实降级，不冒充"无料"
        base["reason"] = "射线探测接口（_ray_hits_face）不可用"
        return base
    plus = 0
    minus = 0
    probed = 0
    for s in samples:
        n_dir = s["normal"]
        hit_plus = _ray(doc, s["mid"], n_dir)
        if hit_plus is None:
            base["reason"] = "SelectByRay 探测不可用"
            return base
        hit_minus = _ray(doc, s["mid"], [-c for c in n_dir])
        if hit_minus is None:
            base["reason"] = "SelectByRay 探测不可用"
            return base
        probed += 1
        plus += 1 if hit_plus else 0
        minus += 1 if hit_minus else 0
    if plus and minus:
        sides = "both"
    elif plus:
        sides = "plus"
    elif minus:
        sides = "minus"
    else:
        sides = "none"
    advice = []
    if sides == "none":
        advice.append("沿草图法向两侧都没打到料：若 InsertRib 没生成，先试 reverse_material / "
                      "reverse_thickness，或确认草图线两端确实搭在已有实体上")
    elif sides == "plus":
        advice.append("只有 +n 侧有料：单侧加厚请确认 reverse_thickness 与 reverse_material 的取舍")
    elif sides == "minus":
        advice.append("只有 -n 侧有料：单侧加厚请确认 reverse_thickness 与 reverse_material 的取舍")
    return dict(
        base,
        performed=True,
        segmentCount=len(samples),
        probedCount=probed,
        sidePlusHitCount=plus,
        sideMinusHitCount=minus,
        sidesWithMaterial=sides,
        anySideHasMaterial=sides != "none",
        policy="warn",
        advisoryOnly=True,
        advice=advice,
        samples=samples,
    )
