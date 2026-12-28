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
    find_feature,
    geometry_snapshot,
    list_features,
    mass_properties,
    part_box_mm,
    rollback,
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
    """T30：direction（+n/-n/+u…/世界轴/矢量）优先于老 reverse；非法方向写前阻断。"""
    if direction is None:
        return bool(reverse), None
    try:
        resolved = spatial.resolve_linear_direction(direction, frame, base_axis)
    except spatial.SpatialError as exc:
        raise SwError("%s：%s" % (exc.code, exc.message)) from exc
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
    end_ref_resolved = None
    if end == "up_to_next":
        if not _solid_bodies(doc):
            raise SwError(
                "END_CONDITION_UNRESOLVED：up_to_next 需要已有实体面作为下一面，当前零件没有实体体"
            )
    elif end == "up_to_face":
        end_ref_resolved = _resolve_face_plane_ref(doc, ref_input)
        if not cut:
            _precheck_face_direction(end_ref_resolved, spatial_frame, bool(requested_reverse))
    elif end == "up_to_body":
        end_ref_resolved = _resolve_body_ref(doc, ref_input)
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
            combos = ((True, bool(requested_reverse)), (True, not bool(requested_reverse)))
        elif cond == END_THROUGH_ALL_BOTH:
            combos = ((False, False), (False, True))
        elif one_way:
            # 单向优先：Sd=True 时 D2/T2 不生效，只朝法向一侧切
            combos = ((True, False), (True, True), (False, False), (False, True))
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
            f"FeatureExtrusion3(end={end}, single={single}, d={float(depth_mm):g}mm)"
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
    readback_rev = _read_definition_reverse(feat)
    readback_flip = _read_definition_flip_side(feat) if cut else None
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
    out = {
        "op": "cut" if cut else "extrude",
        "name": name,
        "type": feat_type,
        "sketch": profile_name,
        "end": end,
        "depth_mm": float(depth_mm),
        "reverse": bool(reverse),
        "requestedReverse": bool(requested_reverse),
        "actualReverse": bool(used_reverse),
        "actualSingle": used_single,
        "directionMethod": used_method,
        "merge": bool(merge) and not cut,
        "oneWay": bool(one_way) and bool(cut),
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
    warnings: list[str] = []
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

    参数形状照 `pan-318-dsh-solidworks/driver/Program.cs:1948` 的 FeatureRevolve2，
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
    return [{"n": normal, "origin_mm": origin}]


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
    before_counts = _build_counts(doc) if atomic else None
    current_step: dict[str, Any] = {"index": None, "op": None}
    try:
        for index, step in enumerate(steps, start=1):
            if not isinstance(step, dict):
                raise SwError(f"BAD_REQUEST：第 {index} 步不是对象")
            op = str(step.get("op", "")).strip().lower()
            current_step = {"index": index, "op": op}
            if op != "sketch" and tree_ok:
                # 同批前面有 sketch 步时，用 SW 刚生成的真实草图名再核对一次。
                _check_step_sketch_refs(doc, step, index, known_names)
            # 卡死诊断：真挂住时从 stderr 最后一格就知道是哪一步、哪个草图。
            # stderr 不进 stdout 协议，加它没有风险。
            if op == "sketch":
                step_desc = "on=%s" % str(step.get("on", "front"))
            else:
                step_desc = "sketch=%s" % str(step.get("sketch", "") or "")
            print("sw_forge build step %d: %s %s" % (index, op, step_desc),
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
    except Exception as exc:  # noqa: BLE001 - 非 SwError 也必须回滚，不能把半成品留在文档里
        if isinstance(exc, SwError):
            error_text = str(exc)
        else:
            error_text = "BUILD_FAILED：%s: %s" % (type(exc).__name__, exc)
        report: dict[str, Any] = {
            "ok": False,
            "error": error_text,
            "errorType": type(exc).__name__,
            "failedStep": current_step,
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
        # 新特征名直接取各步回包，不再做整树差集（读一次树几十秒到几分钟）
        "newFeatures": [c.get("name") for c in created if c.get("name")],
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }
    report.update(geometry_snapshot(doc))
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


def _build_name_sets(doc):
    sketches: list[str] = []
    all_names: set[str] = set()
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
