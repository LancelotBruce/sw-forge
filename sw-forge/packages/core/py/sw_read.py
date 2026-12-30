"""SolidWorks 特征/特征树/测量/属性与材料读取（sw_com 拆分模块）。"""
from __future__ import annotations

import atexit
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
    DEFAULT_MATERIAL_DB,
    DOC_TYPE_NAMES,
    MM,
    SW_DOC_ASSEMBLY,
    SW_DOC_PART,
    SwError,
    TREE_SKIP_TYPES,
    _byref_bool,
    _byref_bstr,
    _byref_int,
    _byref_variant,
    _clear_selection,
    _doc_type,
    _find_sw_exe,
    _select,
    _value,
    connect,
)
from sw_document import (
    active_doc,
    doc_config,
    doc_configs,
    doc_file_info,
    doc_path,
    doc_title,
    doc_update_stamp,
    is_dirty,
    is_read_only,
    read_units,
)

def list_features(doc, limit: int = 200) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    feat = _value(doc, "FirstFeature")
    guard = 0
    while feat is not None and guard < limit:
        guard += 1
        try:
            name = str(_value(feat, "Name"))
        except Exception:  # noqa: BLE001
            name = "?"
        try:
            type_name = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            type_name = "?"
        # 2026-12-21：压缩状态随树一起回读。IsSuppressed 在 pywin32 下是
        # 属性式 bool（加括号会 TypeError）；读不到就给 None，不拿 False 冒充。
        try:
            suppressed = bool(_value(feat, "IsSuppressed"))
        except Exception:  # noqa: BLE001
            try:
                raw = _value(feat, "IsSuppressed2", 1, None)
                if isinstance(raw, (tuple, list)):
                    suppressed = bool(raw[0]) if raw else None
                else:
                    suppressed = bool(raw)
            except Exception:  # noqa: BLE001
                suppressed = None
        features.append({"name": name, "type": type_name, "suppressed": suppressed})
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return features


_HOLE_SKETCH_TYPES = ("ProfileFeature", "3DProfileFeature")
_HOLEWZD_RAW_PROPS = (
    "Diameter", "Depth", "HoleDiameter", "HoleDepth",
    "ThruHoleDiameter", "ThruHoleDepth",
    "TapDrillDiameter", "TapDrillDepth",
    "ThruTapDrillDiameter", "ThruTapDrillDepth",
    "ThreadDepth", "ThreadDiameter",
    "CounterBoreDiameter", "CounterBoreDepth",
    "CounterSinkDiameter", "CounterSinkAngle",
)


def _holewzd_float(d, prop):
    try:
        val = _value(d, prop)
        return float(val) if val is not None else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _holewzd_int(d, prop, default=0):
    try:
        val = _value(d, prop)
        return int(val) if val is not None else default
    except Exception:  # noqa: BLE001
        return default


def _holewzd_text(d, prop):
    try:
        val = _value(d, prop)
        return str(val).strip() if val is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _hole_point_list(raw):
    """把 GetSketchPoints 的 VARIANT 返回值归一成点对象列表。"""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        if len(raw) == 1 and isinstance(raw[0], (list, tuple)):
            return list(raw[0])
        return list(raw)
    try:
        return list(raw)
    except Exception:  # noqa: BLE001
        return [raw]


def _hole_sketch_to_model_mm(mat16, pts_mm):
    """草图局部 mm → 模型 mm（与 sw_datum._sketch_to_model 同一布局）。

    ModelToSketchTransform.ArrayData：[0..8] 3×3 旋转（行主序，单位向量），
    [9..11] 平移（米），行向量约定 sketch = model × R + t。
    这里只给孔位回读用；不依赖 sw_datum，避免模块循环导入。
    """
    r = [mat16[0:3], mat16[3:6], mat16[6:9]]
    t = [mat16[9] / MM, mat16[10] / MM, mat16[11] / MM]
    det = (r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1])
           - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
           + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0]))
    if abs(det) < 1e-12:
        raise SwError("COM_ERROR：孔位草图变换矩阵不可逆")
    inv = [
        [(r[1][1] * r[2][2] - r[1][2] * r[2][1]) / det,
         (r[0][2] * r[2][1] - r[0][1] * r[2][2]) / det,
         (r[0][1] * r[1][2] - r[0][2] * r[1][1]) / det],
        [(r[1][2] * r[2][0] - r[1][0] * r[2][2]) / det,
         (r[0][0] * r[2][2] - r[0][2] * r[2][0]) / det,
         (r[0][2] * r[1][0] - r[0][0] * r[1][2]) / det],
        [(r[1][0] * r[2][1] - r[1][1] * r[2][0]) / det,
         (r[0][1] * r[2][0] - r[0][0] * r[2][1]) / det,
         (r[0][0] * r[1][1] - r[0][1] * r[1][0]) / det],
    ]
    out = []
    for raw in pts_mm:
        x, y, z = (list(raw) + [0.0] * (3 - len(raw)))[:3]
        v = (float(x) - t[0], float(y) - t[1], float(z) - t[2])
        out.append([v[0] * inv[0][j] + v[1] * inv[1][j] + v[2] * inv[2][j]
                    for j in range(3)])
    return out


def _hole_feature_positions(d, sketch_feat=None):
    """读异型孔的孔位点并尽量换到模型 mm；失败时明确标成 sketch-local。"""
    try:
        pts = _hole_point_list(_value(d, "GetSketchPoints"))
    except Exception:  # noqa: BLE001
        pts = []
    if not pts:
        return [], "unknown"
    sketch_obj = None
    try:
        sketch_obj = _value(pts[0], "GetSketch")
    except Exception:  # noqa: BLE001
        sketch_obj = None
    if sketch_obj is None and sketch_feat is not None:
        try:
            sketch_obj = _value(sketch_feat, "GetSpecificFeature2")
        except Exception:  # noqa: BLE001
            sketch_obj = None
    mat16 = None
    if sketch_obj is not None:
        try:
            mat = _value(sketch_obj, "ModelToSketchTransform")
            arr = [float(v) for v in (_value(mat, "ArrayData") or [])]
            if len(arr) >= 12:
                mat16 = arr
        except Exception:  # noqa: BLE001
            mat16 = None
    local_mm = []
    for pt in pts:
        try:
            local_mm.append([
                float(_value(pt, "X")) * 1000.0,
                float(_value(pt, "Y")) * 1000.0,
                float(_value(pt, "Z")) * 1000.0,
            ])
        except Exception:  # noqa: BLE001
            continue
    if not local_mm:
        return [], "unknown"
    if mat16 is not None:
        try:
            model = _hole_sketch_to_model_mm(mat16, local_mm)
            return [[round(v, 4) for v in p] for p in model], "model"
        except Exception:  # noqa: BLE001
            pass
    return [[round(v, 4) for v in p] for p in local_mm], "sketch-local"


def _holewzd_inspect_one(feat, name, sketch_info):
    """一个 HoleWzd 特征 → 孔型/规格/深度/螺纹/沉孔/位置清单（只读）。"""
    row: dict[str, Any] = {"name": name, "featureType": "HoleWzd"}
    try:
        row["suppressed"] = bool(_value(feat, "IsSuppressed"))
    except Exception:  # noqa: BLE001
        try:
            raw = _value(feat, "IsSuppressed2", 1, None)
            row["suppressed"] = bool(raw[0]) if isinstance(raw, (tuple, list)) and raw else bool(raw)
        except Exception:  # noqa: BLE001
            row["suppressed"] = None
    sketch_name, sketch_feat = sketch_info if sketch_info else ("", None)
    if sketch_name:
        row["sketch"] = sketch_name
    try:
        d = _value(feat, "GetDefinition")
        if d is None:
            raise ValueError("GetDefinition 返回空")
    except Exception as exc:  # noqa: BLE001
        row.update({
            "type": "unknown",
            "positions": [],
            "positionCount": 0,
            "positionSpace": "unknown",
            "error": "%s: %s" % (type(exc).__name__, exc),
        })
        return row
    raw = {p: _holewzd_float(d, p) for p in _HOLEWZD_RAW_PROPS}
    size = _holewzd_text(d, "FastenerSize")
    standard = _holewzd_text(d, "Standard")
    standard2 = _holewzd_int(d, "Standard2")
    fastener_type = _holewzd_text(d, "FastenerType")
    fastener_type2 = _holewzd_int(d, "FastenerType2")
    hole_type = _holewzd_int(d, "Type")
    end_condition = _holewzd_int(d, "EndCondition")
    threaded = bool(
        raw["TapDrillDiameter"] > 0 or raw["ThruTapDrillDiameter"] > 0
        or raw["ThreadDepth"] > 0 or "螺纹" in fastener_type or "管螺纹" in fastener_type
    )
    through = end_condition in (1, 9)  # 1=ThroughAll, 9=ThroughAllBoth
    has_counterbore = bool(
        raw["CounterBoreDiameter"] > 1e-12 or raw["CounterBoreDepth"] > 1e-12
        or "柱形沉" in fastener_type or "柱形沉头" in fastener_type
    )
    has_countersink = bool(
        raw["CounterSinkDiameter"] > 1e-12 or raw["CounterSinkAngle"] > 1e-12
        or "锥形沉" in fastener_type or "锥形沉头" in fastener_type
    )
    if threaded:
        diameter_prop = "ThruTapDrillDiameter" if through else "TapDrillDiameter"
    else:
        diameter_prop = "ThruHoleDiameter" if through else "HoleDiameter"
        if not through and raw[diameter_prop] <= 0 and raw["Diameter"] > 0:
            diameter_prop = "Diameter"
    depth_prop = None
    if not through:
        depth_prop = "TapDrillDepth" if threaded else "HoleDepth"
        if not threaded and raw[depth_prop] <= 0 and raw["Depth"] > 0:
            depth_prop = "Depth"
    if has_counterbore:
        hole_kind = "counterbore"
    elif has_countersink:
        hole_kind = "countersink"
    elif threaded:
        hole_kind = "pipetap" if ("/" in size or "管" in fastener_type) else "tap"
    else:
        hole_kind = "hole"

    def mm(prop):
        return round(float(raw.get(prop, 0.0)) / MM, 6)

    row.update({
        "type": hole_kind,
        "standard": standard or str(standard2),
        "standardIndex": standard2,
        "fastenerType": fastener_type,
        "fastenerTypeIndex": fastener_type2,
        "size": size,
        "typeCode": hole_type,
        "endCondition": end_condition,
        "endConditionName": {0: "blind", 1: "through", 9: "through_both"}.get(
            end_condition, "other_%d" % end_condition),
        "through": through,
        "threaded": threaded,
        "diameterMm": mm(diameter_prop),
        "depthMm": mm(depth_prop) if depth_prop else None,
        "threadDepthMm": mm("ThreadDepth") if threaded else None,
        "threadDiameterMm": mm("ThreadDiameter") if threaded else None,
        "counterbore": ({
            "diameterMm": mm("CounterBoreDiameter"),
            "depthMm": mm("CounterBoreDepth"),
        } if has_counterbore else None),
        "countersink": ({
            "diameterMm": mm("CounterSinkDiameter"),
            "angleDeg": round(math.degrees(float(raw.get("CounterSinkAngle", 0.0))), 6),
        } if has_countersink else None),
    })
    try:
        positions, space = _hole_feature_positions(d, sketch_feat)
    except Exception as exc:  # noqa: BLE001
        positions, space = [], "unknown"
        row["positionWarning"] = "%s: %s" % (type(exc).__name__, exc)
    row["positions"] = positions
    row["positionCount"] = len(positions)
    row["positionSpace"] = space
    return row


def hole_features(doc, limit: int = 500) -> list[dict[str, Any]]:
    """只读巡检零件里的异型孔（HoleWzd）：孔型/规格/深度/螺纹/沉孔与孔位。

    只读 IWizardHoleFeatureData2 与孔位草图点，不改特征、不建第二套创建入口。
    HoleWzd 的孔位草图按树序紧挨在特征前面（3D 草图链不在这里；见 ops_aux）。
    """
    out: list[dict[str, Any]] = []
    pending_sketch = None
    try:
        feat = _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while feat is not None and guard < limit:
        guard += 1
        try:
            name = str(_value(feat, "Name"))
        except Exception:  # noqa: BLE001
            name = "?"
        try:
            type_name = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            type_name = "?"
        if type_name in _HOLE_SKETCH_TYPES:
            pending_sketch = (name, feat)
        elif type_name == "HoleWzd":
            out.append(_holewzd_inspect_one(feat, name, pending_sketch))
        else:
            pending_sketch = None
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _t54_vec3_mm(raw):
    try:
        vals = list(raw) if isinstance(raw, (list, tuple)) else None
        if vals is None:
            vals = [raw.X, raw.Y, raw.Z]
        if len(vals) < 3:
            return None
        return [round(float(vals[0]) / MM, 4),
                round(float(vals[1]) / MM, 4),
                round(float(vals[2]) / MM, 4)]
    except Exception:  # noqa: BLE001
        return None


def _t54_feature_name(face):
    try:
        feat = _value(face, "GetFeature")
        if feat is not None:
            return str(_value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    return ""


def _t54_surface_meta(face, with_feature: bool = True):
    """(kind, axisOriginMm, axisDir, radiusMm, featureName)。只读，失败给空值。

    with_feature=False 时跳过 GetFeature/Name，用于全量面粗扫；
    只有需要保留特征名的圆柱面/相邻面才取，减少逐面 COM 往返。
    """
    kind, origin, axis, radius, fname = "other", None, None, None, ""
    try:
        surf = _value(face, "GetSurface")
    except Exception:  # noqa: BLE001
        surf = None
    if surf is not None:
        try:
            if bool(_value(surf, "IsPlane")):
                kind = "plane"
            elif bool(_value(surf, "IsCylinder")):
                kind = "cylinder"
                p = [float(v) for v in _value(surf, "CylinderParams")]
                if len(p) >= 7:
                    origin = [round(p[0] / MM, 4), round(p[1] / MM, 4), round(p[2] / MM, 4)]
                    axis = [round(p[3], 8), round(p[4], 8), round(p[5], 8)]
                    radius = round(p[6] / MM, 4)
            elif bool(_value(surf, "IsCone")):
                kind = "cone"
            elif bool(_value(surf, "IsSphere")):
                kind = "sphere"
            elif bool(_value(surf, "IsTorus")):
                kind = "torus"
        except Exception:  # noqa: BLE001
            pass
    if with_feature:
        fname = _t54_feature_name(face)
    return kind, origin, axis, radius, fname


def _t54_adjacent_faces(edge):
    out = []
    try:
        coedges = _value(edge, "GetCoEdges") or []
    except Exception:  # noqa: BLE001
        coedges = []
    if not isinstance(coedges, (list, tuple)):
        coedges = [coedges]
    for co in coedges:
        try:
            loop = _value(co, "GetLoop")
            face = _value(loop, "GetFace") if loop is not None else None
        except Exception:  # noqa: BLE001
            face = None
        if face is None:
            continue
        kind, origin, axis, radius, fname = _t54_surface_meta(face)
        row = {"surfaceType": kind, "featureName": fname}
        if kind == "cylinder":
            row.update({"axisOriginMm": origin, "axisDir": axis, "radiusMm": radius})
        out.append(row)
        if len(out) >= 4:
            break
    return out


def _t54_edge_detail(edge):
    """一条边的曲线参数/曲线对象只取一次，派生长度、端点、中点、圆心。

    只有圆边才查相邻面摘要（hole_acceptance 只用圆边的 adjacentFaces）。
    """
    curve = None
    lo = hi = None
    try:
        cpd = _value(edge, "GetCurveParams3")
        if cpd is not None:
            lo = float(_value(cpd, "UMinValue"))
            hi = float(_value(cpd, "UMaxValue"))
    except Exception:  # noqa: BLE001
        pass
    try:
        curve = _value(edge, "GetCurve")
    except Exception:  # noqa: BLE001
        curve = None
    is_line = False
    is_circle = False
    if curve is not None:
        try:
            is_line = bool(_value(curve, "IsLine"))
        except Exception:  # noqa: BLE001
            pass
        try:
            is_circle = bool(_value(curve, "IsCircle"))
        except Exception:  # noqa: BLE001
            pass
    ctype = "circle" if is_circle else ("line" if is_line else "other")
    length = None
    if curve is not None and lo is not None and hi is not None:
        try:
            val = _value(curve, "GetLength", lo, hi)
            if val is not None:
                length = round(abs(float(val)) / MM, 4)
        except Exception:  # noqa: BLE001
            pass
    mid = None
    if curve is not None and lo is not None and hi is not None:
        try:
            q = _value(curve, "Evaluate2", (lo + hi) / 2.0, 0)
            if q is not None:
                vals = list(q)
                if len(vals) >= 3:
                    mid = [round(float(vals[0]) / MM, 4), round(float(vals[1]) / MM, 4),
                           round(float(vals[2]) / MM, 4)]
        except Exception:  # noqa: BLE001
            pass
    a = b = None
    try:
        v1 = _value(edge, "GetStartVertex")
        v2 = _value(edge, "GetEndVertex")
        if v1 is not None:
            a = _t54_vec3_mm(_value(v1, "GetPoint"))
        if v2 is not None:
            b = _t54_vec3_mm(_value(v2, "GetPoint"))
    except Exception:  # noqa: BLE001
        pass
    center = er = None
    if is_circle and curve is not None:
        try:
            params = _value(curve, "CircleParams")
            vals = [float(v) for v in list(params)] if params else []
            if len(vals) >= 7:
                center = [round(vals[0] / MM, 4), round(vals[1] / MM, 4),
                          round(vals[2] / MM, 4)]
                er = round(vals[6] / MM, 4)
        except Exception:  # noqa: BLE001
            pass
    return {
        "curveType": ctype,
        "lengthMm": length,
        "startMm": a,
        "endMm": b,
        "midMm": mid,
        "centerMm": center,
        "radiusMm": er,
        "adjacentFaces": _t54_adjacent_faces(edge) if is_circle else [],
    }


def _t54_norm_vec(raw):
    try:
        vals = [float(raw[0]), float(raw[1]), float(raw[2])]
    except Exception:  # noqa: BLE001
        return None
    n = math.sqrt(sum(x * x for x in vals))
    if n < 1e-12:
        return None
    return [x / n for x in vals]


def _t54_line_distance(p0, u, q0, v):
    """两空间直线最短距离；平行/异面都可用。"""
    w = [p0[i] - q0[i] for i in range(3)]
    cross = [u[1] * v[2] - u[2] * v[1],
             u[2] * v[0] - u[0] * v[2],
             u[0] * v[1] - u[1] * v[0]]
    n = math.sqrt(sum(x * x for x in cross))
    if n < 1e-9:
        proj = sum(w[i] * u[i] for i in range(3))
        perp = [w[i] - u[i] * proj for i in range(3)]
        return math.sqrt(sum(x * x for x in perp))
    return abs(sum(w[i] * cross[i] for i in range(3))) / n


def _t54_box_t_range(box, start, axis):
    ts = []
    for x in (box[0], box[3]):
        for y in (box[1], box[4]):
            for z in (box[2], box[5]):
                ts.append((x - start[0]) * axis[0] + (y - start[1]) * axis[1]
                          + (z - start[2]) * axis[2])
    return min(ts), max(ts)


def hole_observations(doc, max_faces: int = 4000,
                      specs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """T54 孔位验收用只读几何采样：枚举圆柱面 + 边界圆/弧边 + 相邻面摘要。

    只读，不建特征、不改文档；只在调用方显式给 holeExpectations 时启用。
    输出结构供纯规则模块 hole_acceptance.evaluate 使用。

    specs：已归一化的期望孔规格列表（hole_acceptance.normalize_specs 输出）。
    传入 specs 时第一遍只扫圆柱面轴线/半径/特征名/包围盒，仅对落在期望孔
    附近的候选圆柱面逐边采集曲线与相邻面细节；其余圆柱面保留轴线/半径/
    包围盒，够 missing/nearMiss/相贯检测用。specs=None 保持原全量采集口径。
    """
    focus_specs = specs if isinstance(specs, list) and specs else None
    bodies = []
    try:
        raw = _value(doc, "GetBodies2", 0, True)
        bodies = list(raw) if isinstance(raw, (list, tuple)) else ([raw] if raw else [])
    except Exception:  # noqa: BLE001
        bodies = []
    if not bodies:
        try:
            raw = _value(doc, "GetBodies2", -1, False)
            bodies = list(raw) if isinstance(raw, (list, tuple)) else ([raw] if raw else [])
        except Exception:  # noqa: BLE001
            bodies = []
    face_count = 0
    cylinders = []
    records = []
    for body in bodies:
        try:
            faces = _value(body, "GetFaces") or []
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(faces, (list, tuple)):
            faces = [faces]
        for fi, face in enumerate(faces):
            if face_count >= max_faces:
                break
            face_count += 1
            kind, origin, axis, radius, _ = _t54_surface_meta(face, with_feature=False)
            if kind != "cylinder" or not origin or not axis or radius is None:
                continue
            fname = _t54_feature_name(face)
            box = None
            try:
                raw_box = list(_value(face, "GetBox") or [])
                if len(raw_box) >= 6:
                    box = [round(float(v) / MM, 3) for v in raw_box[:6]]
            except Exception:  # noqa: BLE001
                box = None
            cyl = {
                "faceIndex": face_count - 1,
                "faceSlot": fi,
                "featureName": fname,
                "axisOriginMm": origin,
                "axisDir": axis,
                "radiusMm": radius,
                "diameterMm": round(radius * 2.0, 4),
                "areaMm2": None,
                "boxMm": box,
                "edges": [],
            }
            cylinders.append(cyl)
            records.append((cyl, face))
        if face_count >= max_faces:
            break

    # 粗筛条件比 hole_acceptance 的候选阈值略宽，避免漏掉真候选/近邻面。
    focus = []
    if focus_specs is not None:
        for spec in focus_specs:
            if not isinstance(spec, dict):
                continue
            s_axis = _t54_norm_vec(spec.get("axis"))
            try:
                start = [float(v) for v in list(spec.get("startMm"))[:3]]
                s_r = float(spec.get("radiusMm"))
                depth = float(spec.get("depthMm") or 0.0)
                pos_tol = float(spec.get("positionToleranceMm")
                                if spec.get("positionToleranceMm") is not None else 0.5)
                rad_tol = float(spec.get("radiusToleranceMm")
                                if spec.get("radiusToleranceMm") is not None else 0.15)
            except Exception:  # noqa: BLE001
                continue
            if not s_axis or len(start) < 3:
                continue
            focus.append((start, s_axis, s_r, depth,
                          max(pos_tol * 4.0, 5.0) + 0.5,
                          max(rad_tol * 2.0, 0.25) + 0.5))
    cos_axis = math.cos(math.radians(5.0))
    seen_edges = set()
    for cyl, face in records:
        need_detail = focus_specs is None
        if not need_detail:
            f_axis = _t54_norm_vec(cyl.get("axisDir"))
            f_origin = cyl.get("axisOriginMm")
            f_r = cyl.get("radiusMm")
            box = cyl.get("boxMm")
            if f_axis and f_origin is not None and f_r is not None:
                for start, s_axis, s_r, depth, max_off, max_dr in focus:
                    if abs(sum(s_axis[i] * f_axis[i] for i in range(3))) < cos_axis:
                        continue
                    if abs(f_r - s_r) > max_dr:
                        continue
                    if _t54_line_distance(start, s_axis, f_origin, f_axis) > max_off:
                        continue
                    if isinstance(box, (list, tuple)) and len(box) >= 6 and depth > 0:
                        tmin, tmax = _t54_box_t_range(box, start, s_axis)
                        if min(tmax, depth) - max(tmin, 0.0) < -1.0:
                            continue
                    need_detail = True
                    break
        if not need_detail:
            continue
        try:
            cyl["areaMm2"] = round(float(_value(face, "GetArea")) * 1e6, 3)
        except Exception:  # noqa: BLE001
            pass
        try:
            edges = _value(face, "GetEdges") or []
        except Exception:  # noqa: BLE001
            edges = []
        if not isinstance(edges, (list, tuple)):
            edges = [edges]
        for edge in edges:
            info = _t54_edge_detail(edge)
            ctype = info["curveType"]
            length = info["lengthMm"]
            a = info["startMm"]
            b = info["endMm"]
            mid = info["midMm"]
            center = info["centerMm"]
            er = info["radiusMm"]
            # 共享边按几何特征去重（同一条边会在相邻两面上各出现一次）
            key_src = "%s|%s|%s|%s|%s|%s" % (
                ctype, center, a, b, mid,
                round(length, 3) if length is not None else None)
            if key_src in seen_edges:
                continue
            seen_edges.add(key_src)
            e = {
                "edgeKey": key_src,
                "curveType": ctype,
                "lengthMm": length,
                "startMm": a,
                "endMm": b,
                "adjacentFaces": info["adjacentFaces"],
            }
            if mid is not None:
                e["midMm"] = mid
            if center is not None:
                e["centerMm"] = center
            if er is not None:
                e["radiusMm"] = er
            cyl["edges"].append(e)
    return {
        "schema": "sw-forge.hole-observations.v1",
        "ok": True,
        "bodyCount": len(bodies),
        "faceCount": face_count,
        "cylinderFaceCount": len(cylinders),
        "cylinders": cylinders,
    }


def _feature_error_one(feat):
    """读一个特征的 GetErrorCode2；返回 (code, is_warning, err)。"""
    try:
        raw = _value(feat, "GetErrorCode2", False)
        if isinstance(raw, (tuple, list)):
            code = int(raw[0]) if raw else 0
            is_warn = bool(raw[1]) if len(raw) > 1 else False
        else:
            code = int(getattr(raw, "value", raw) or 0)
            is_warn = False
        return code, is_warn, ""
    except Exception:  # noqa: BLE001
        pass
    try:
        flag = _byref_bool()
        raw = feat.GetErrorCode2(flag)
        code = int(raw[0]) if isinstance(raw, (tuple, list)) else int(raw or 0)
        return code, bool(getattr(flag, "value", False)), ""
    except Exception as exc:  # noqa: BLE001
        return None, False, "%s: %s" % (type(exc).__name__, exc)


def feature_errors(doc, limit: int = 1000) -> dict[str, Any]:
    """逐特征读 GetErrorCode2，返回错误/警告清单；扫描失败时 ok=False。

    GetErrorCode2 需要 ByRef IsWarning；gen_py 在纯值/ByRef 两种绑定下行为不同，
    这里先试普通调用再试 ByRef。压缩特征不参与错误判定。
    """
    errors, warnings = [], []
    try:
        feat = _value(doc, "FirstFeature")
        guard = 0
        while feat is not None and guard < limit:
            guard += 1
            try:
                name = str(_value(feat, "Name"))
            except Exception:  # noqa: BLE001
                name = "?"
            try:
                type_name = str(_value(feat, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                type_name = "?"
            try:
                suppressed = bool(_value(feat, "IsSuppressed"))
            except Exception:  # noqa: BLE001
                suppressed = False
            if not suppressed:
                code, is_warn, err = _feature_error_one(feat)
                if err:
                    return {"ok": False, "errors": errors, "warnings": warnings,
                            "error": "%s: %s" % (name, err)}
                if code:
                    row = {"name": name, "type": type_name, "code": int(code)}
                    (warnings if is_warn else errors).append(row)
            try:
                feat = _value(feat, "GetNextFeature")
            except Exception:  # noqa: BLE001
                break
        return {"ok": True, "errors": errors, "warnings": warnings, "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": errors, "warnings": warnings,
                "error": "%s: %s" % (type(exc).__name__, exc)}


def read_material(doc) -> dict[str, Any]:
    """材料名与材料库标识（空字符串表示未指定材料）。"""
    material = ""
    material_id = ""
    try:
        material = str(_value(doc, "MaterialUserName"))
    except Exception:  # noqa: BLE001
        pass
    try:
        material_id = str(_value(doc, "MaterialIdName"))
    except Exception:  # noqa: BLE001
        pass
    # 写材料后 MaterialUserName 可能不刷新，但 MaterialIdName 会立刻变成
    # "库名|材料名|序号"，以它为准补出材料名。
    # 2026-12-21：刚赋完材料时 MaterialUserName 会回一个怪值 "texture"（前端盖 v1
    # 收尾实测：material.after 显示 texture，而 materialIdAfter 是
    # "solidworks materials|灰铸铁|12"、密度 7200 都对）。这种占位值按"未刷新"处理，
    # 别让它盖掉 MaterialIdName 里的真名。
    if material.strip().lower() in ("texture", "<default>", "default", "none"):
        material = ""
    if not material and material_id:
        parts = material_id.split("|")
        if len(parts) >= 2 and parts[1].strip():
            material = parts[1].strip()
    return {
        "material": material,
        "materialId": material_id,
        "config": doc_config(doc),
        "assigned": bool(material or material_id),
    }


def doc_summary(doc) -> dict[str, Any]:
    """只读文档摘要：路径/配置/单位/材质/更新信息（updateStamp、脏标记、盘上 mtime/size）。

    每项独立降级为 *Error，单项 COM 读取失败不拖垮 status/inspect 主回包。
    """
    out: dict[str, Any] = {}
    try:
        out["title"] = doc_title(doc)
    except Exception as exc:  # noqa: BLE001
        out["title"] = ""
        out["titleError"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        out["path"] = doc_path(doc)
    except Exception as exc:  # noqa: BLE001
        out["path"] = ""
        out["pathError"] = "%s: %s" % (type(exc).__name__, exc)
    for key, fn in (
        ("configuration", lambda: doc_config(doc)),
        ("configurations", lambda: doc_configs(doc)),
        ("updateStamp", lambda: doc_update_stamp(doc)),
        ("dirty", lambda: is_dirty(doc)),
        ("readOnly", lambda: is_read_only(doc)),
    ):
        try:
            out[key] = fn()
        except Exception as exc:  # noqa: BLE001
            out[key + "Error"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        out.update(doc_file_info(doc))
    except Exception as exc:  # noqa: BLE001
        out["fileInfoError"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        out["units"] = read_units(doc)
    except Exception as exc:  # noqa: BLE001
        out["unitsError"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        out["material"] = read_material(doc)
    except Exception as exc:  # noqa: BLE001
        out["materialError"] = "%s: %s" % (type(exc).__name__, exc)
    return out


def parse_material_names(path: str) -> list[str]:
    """解析 .sldmat 里的材料名（UTF-8/UTF-16 都能吃，ET 按 BOM/声明识别）。

    SW 材料库是 XML：材料条目通常是 ``<material name="...">``，个别版本把名字
    放在子元素 ``<name>``。两种都收，去重保序。
    """
    with open(path, "rb") as fh:
        data = fh.read()
    root = ET.fromstring(data)
    names: list[str] = []
    seen: set[str] = set()
    for mat in root.iter("material"):
        nm = (mat.get("name") or "").strip()
        if not nm:
            child = mat.find("name")
            if child is not None and child.text:
                nm = child.text.strip()
        if nm and nm not in seen:
            seen.add(nm)
            names.append(nm)
    return names


def suggest_material_names(requested: str, names: list[str], limit: int = 8) -> list[dict]:
    """材料名模糊匹配：子串包含优先，其次 difflib 相似度，再补牌号数字命中。

    中文牌号（45钢）和库内英文名（AISI 1045）字面相似度低，但数字 token 相同，
    所以额外用 ``\\d+`` 命中兜底，给出"牌号数字相近"的候选。
    """
    q = (requested or "").strip().lower()
    q_digits = set(re.findall(r"\d+", q))
    scored: list[tuple[float, str, str]] = []
    for n in names:
        nl = n.lower()
        score = 0.0
        reason = ""
        if q and q in nl:
            score = 0.9 + 0.1 * (len(q) / max(1, len(nl)))
            reason = "名称包含"
        else:
            ratio = difflib.SequenceMatcher(None, q, nl).ratio()
            if ratio < 0.5 and q_digits:
                n_digits = set(re.findall(r"\d+", nl))
                if q_digits & n_digits:
                    ratio = max(ratio, 0.55)
                    reason = "牌号数字相近"
            if ratio >= 0.45:
                score = ratio
                reason = "名称相似"
        if score > 0:
            scored.append((score, n, reason))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [{"name": n, "score": round(s, 3), "reason": r}
            for s, n, r in scored[:limit]]


def find_material_databases() -> list[str]:
    """列出本机 SolidWorks 安装/用户材料库 .sldmat 全路径（英文库优先）。

    默认 ``database='solidworks materials.sldmat'`` 只是库内相对名，不是路径；
    以前直接 ``os.path.isfile(db)`` 永远 False，导致 material 静默失败时拿不到
    ``nameInDb`` 与库内候选。这里按 exe 目录下的 ``lang/*/sldmaterials`` 和
    ``%ProgramData%/SOLIDWORKS/*/Custom Materials`` 反查真实文件。
    """
    dirs: list[str] = []
    try:
        exe = _find_sw_exe()
    except Exception:  # noqa: BLE001
        exe = ""
    if exe:
        lang = os.path.join(os.path.dirname(exe), "lang")
        if os.path.isdir(lang):
            try:
                for lang_name in sorted(os.listdir(lang)):
                    d = os.path.join(lang, lang_name, "sldmaterials")
                    if os.path.isdir(d) and d not in dirs:
                        dirs.append(d)
            except OSError:
                pass
    pds = []
    for pd in (os.environ.get("ProgramData"), r"C:\ProgramData"):
        if pd and pd not in pds:
            pds.append(pd)
    for pd in pds:
        root = os.path.join(pd, "SOLIDWORKS")
        if not os.path.isdir(root):
            continue
        try:
            versions = sorted(os.listdir(root), reverse=True)
        except OSError:
            continue
        for ver in versions:
            for sub in ("Custom Materials", "自定义材料"):
                d = os.path.join(root, ver, sub)
                if os.path.isdir(d) and d not in dirs:
                    dirs.append(d)
    files: list[str] = []
    for d in dirs:
        try:
            for name in sorted(os.listdir(d)):
                if name.lower().endswith(".sldmat"):
                    p = os.path.join(d, name)
                    if os.path.isfile(p) and p not in files:
                        files.append(p)
        except OSError:
            pass
    # 英文默认库排在最前面，方便直接把数据库列表交给调用方选
    files.sort(key=lambda p: (
        0 if os.path.basename(p).lower() == DEFAULT_MATERIAL_DB.lower() else 1,
        0 if os.sep + "english" + os.sep in p.lower() else 1,
        p.lower(),
    ))
    return files


def resolve_material_db_path(database: str = "") -> str:
    """把库名/相对名/全路径解析成真实存在的 .sldmat 路径；找不到回空串。"""
    db = (database or DEFAULT_MATERIAL_DB).strip()
    if db and os.path.isfile(db):
        return os.path.abspath(db)
    base = os.path.basename(db.replace("/", os.sep)).lower()
    if not base:
        return ""
    # 用户常传库名（不带 .sldmat）；同时匹配带/不带扩展名的 basename。
    wanted = {base}
    if not base.endswith(".sldmat"):
        wanted.add(base + ".sldmat")
    for p in find_material_databases():
        if os.path.basename(p).lower() in wanted:
            return p
    return ""


def find_material_across_databases(material: str, exclude_path: str = "",
                                   limit: int = 8) -> list[dict[str, Any]]:
    """在所有已发现 .sldmat 里找相近材料名（跨库候选，带来源库名）。

    现场 HT150 不在默认英文库，但 DIN 库里有 ``0.6015 (EN-GJL-150)``。失败诊断
    给跨库候选比只说"不在库中"更有用。只收 score>=0.5 的候选并按分数降序。
    """
    q = (material or "").strip()
    if not q:
        return []
    ex_norm = (os.path.normcase(os.path.abspath(exclude_path))
               if exclude_path else "")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in find_material_databases():
        if ex_norm and os.path.normcase(os.path.abspath(p)) == ex_norm:
            continue
        try:
            names = parse_material_names(p)
        except Exception:  # noqa: BLE001
            continue
        for s in suggest_material_names(q, names, limit=3):
            if float(s.get("score") or 0) < 0.5:
                continue
            key = str(s.get("name") or "").lower()
            if not key or key in seen:
                continue
            seen.add(key)
            rows.append({
                "database": os.path.basename(p),
                "path": p,
                "name": s.get("name"),
                "score": s.get("score"),
                "reason": s.get("reason"),
            })
    rows.sort(key=lambda r: (-float(r.get("score") or 0),
                             str(r.get("name") or "").lower()))
    return rows[:max(1, int(limit))]


def set_material(doc, material: str, database: str = "") -> dict[str, Any]:
    if not material or not material.strip():
        raise SwError("material 不能为空")
    before = read_material(doc)
    config = before["config"] or "默认"
    db = database or DEFAULT_MATERIAL_DB
    api_return = None
    try:
        api_return = _value(doc, "SetMaterialPropertyName2", config, db, material)
    except Exception as exc:  # noqa: BLE001
        raise SwError(
            f"写入材料失败：{type(exc).__name__}: {exc}；"
            f"参数=({config!r}, {db!r}, {material!r})"
        ) from exc
    after = read_material(doc)
    changed = (after["material"] != before["material"]
               or after.get("materialId") != before.get("materialId"))
    # SetMaterialPropertyName2 是 void 方法，成功时返回值常为 None；必须以写后
    # 回读是否变化/是否已是目标值为准，不能要求 apiReturn 为真。
    applied = bool(changed)

    def _identity(info: dict[str, Any]) -> set[str]:
        vals: set[str] = set()
        nm = str(info.get("material") or "").strip().lower()
        if nm:
            vals.add(nm)
        mid = str(info.get("materialId") or "").strip()
        if mid:
            vals.add(mid.lower())
            parts = mid.split("|")
            if len(parts) >= 2 and parts[1].strip():
                vals.add(parts[1].strip().lower())
        return vals

    target_l = material.strip().lower()
    already_set = (not changed) and (
        target_l in _identity(before) or target_l in _identity(after))
    db_path = resolve_material_db_path(db)
    result: dict[str, Any] = {
        "before": before["material"],
        "after": after["material"],
        "materialIdBefore": before.get("materialId", ""),
        "materialIdAfter": after.get("materialId", ""),
        "requested": material,
        "database": db,
        "databasePath": db_path or None,
        "config": config,
        "apiReturn": api_return,
        "changed": changed,
        "applied": applied,
        "alreadySet": already_set,
    }
    # 静默失败（API 返回 False 或材料名没变）时，尽量给出可操作的诊断：
    # 库文件能解析就列相近名；外部库没加载时说明 SW2024 无直接加载 API。
    if not applied and not already_set:
        if db_path:
            try:
                names = parse_material_names(db_path)
                result["dbMaterialCount"] = len(names)
                result["nameInDb"] = material in names
                result["suggestions"] = suggest_material_names(material, names)
            except Exception as exc:  # noqa: BLE001
                result["dbParseError"] = f"{type(exc).__name__}: {exc}"
        else:
            result["databaseNotFound"] = db
            result["availableDatabases"] = [
                {"name": os.path.basename(p), "path": p}
                for p in find_material_databases()
            ]
        if result.get("nameInDb") is not True:
            others = find_material_across_databases(material, exclude_path=db_path)
            if others:
                result["otherDatabaseSuggestions"] = others
        result["hint"] = (
            "SetMaterialPropertyName2 未生效。常见原因：①材料名与库内不完全一致"
            "（全/半角、空格、牌号写法）；②外部 .sldmat 未加载——SW2024 没有可直接"
            "加载外部材料库的 API，需把库放进材料目录后重启 SW，或在"
            "「工具>选项>文件位置>材料数据库」添加后再指派。"
        )
    return result


def sketch_lengths(doc, only_name: str = "") -> list[dict]:
    """枚举顶层草图（2D/3D），逐段求长度并求和（mm）。

    扫描路径的展开长度可直接用它核对：``FeatureManager.GetFeatures(True)`` 取顶层
    特征，草图特征 ``GetSpecificFeature2`` 得 ISketch，``GetSketchSegments`` 后
    每段 ``GetLength``。only_name 非空时只返回同名草图。
    """
    fm = _value(doc, "FeatureManager")
    feats = _value(fm, "GetFeatures", True) or []
    out: list[dict] = []
    for f in feats:
        try:
            fname = str(_value(f, "Name"))
            ftype = str(_value(f, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            continue
        if ftype not in ("ProfileFeature", "3DProfileFeature"):
            continue
        if only_name and fname != only_name:
            continue
        seg_count = 0
        total = 0.0
        seg_detail: list[dict] = []
        try:
            sketch = _value(f, "GetSpecificFeature2")
            segs = _value(sketch, "GetSketchSegments") or []
            for seg in segs:
                try:
                    # SW API 长度单位是米，对外统一成 mm
                    seg_len = float(_value(seg, "GetLength")) * 1000.0
                    total += seg_len
                    seg_count += 1
                    # 逐段端点也带上：轮廓被 SW 自动推理改形时，光看总长看不出来
                    try:
                        a = [round(float(v) * 1000.0, 3) for v in _value(seg, "GetStartPoint2")]
                        b = [round(float(v) * 1000.0, 3) for v in _value(seg, "GetEndPoint2")]
                    except Exception:  # noqa: BLE001
                        a = b = None
                    seg_detail.append({"len": round(seg_len, 3), "from": a, "to": b})
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            out.append({"name": fname, "type": ftype, "segments": 0,
                        "length_mm": None, "error": f"{type(exc).__name__}: {exc}"})
            continue
        out.append({"name": fname, "type": ftype, "segments": seg_count,
                    "segDetail": seg_detail,
                    "length_mm": round(total, 4)})
    return out


def part_summary(max_features: int = 60) -> dict[str, Any]:
    try:
        sw = connect()
        doc = active_doc(sw)
    except SwError as exc:
        return {"ok": False, "error": str(exc)}

    try:
        doc_type = int(_value(doc, "GetType"))
    except Exception:  # noqa: BLE001
        doc_type = 0
    summary: dict[str, Any] = {
        "ok": True,
        "title": str(_value(doc, "GetTitle")),
        "path": str(_value(doc, "GetPathName")),
        "type": DOC_TYPE_NAMES.get(doc_type, f"未知({doc_type})"),
        "configuration": doc_config(doc),
    }
    try:
        summary["featureCount"] = int(_value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        summary["featureCount"] = None
    try:
        features = list_features(doc)
        summary["featureCountFromTree"] = len(features)
        # 2026-12-21：`features` 是**顶层链**，里面有文件夹（FtrFolder）、Origin、
        # 实体/曲面实体文件夹这些非建模节点，拿 len() 当"特征数"会对不上账
        # （前端盖 v1 的 68 = 66 节点含文件夹）。这里把口径拆开，别让人误读。
        summary["treeNodeCount"] = len(features)
        summary["sketchCount"] = sum(1 for f in features if f.get("type") == "ProfileFeature")
        summary["folderCount"] = sum(1 for f in features if f.get("type") == "FtrFolder")
        summary["modelingFeatureCount"] = len(features) - summary["sketchCount"] - summary["folderCount"]
        summary["features"] = features[:max_features]
        summary["featuresTruncated"] = len(features) > max_features
    except Exception as exc:  # noqa: BLE001
        summary["featureError"] = f"{type(exc).__name__}: {exc}"
    try:
        summary["material"] = read_material(doc)
    except Exception as exc:  # noqa: BLE001
        summary["materialError"] = str(exc)
    return summary


def _feature_key(feat):
    """特征去重键。优先 GetID，退化到 (名字, 类型)。"""
    try:
        return ("id", int(_value(feat, "GetID")))
    except Exception:  # noqa: BLE001
        try:
            return ("nm", str(_value(feat, "Name")), str(_value(feat, "GetTypeName2")))
        except Exception:  # noqa: BLE001
            return ("obj", id(feat))


def tree_items(doc) -> list[tuple[str, str, Any]]:
    """特征树里（去掉文件夹）的 (名字, 类型, 特征对象)，保持树里的顺序。

    **必须递归子特征**：SolidWorks 把实体/曲面特征挂在「实体」「曲面实体」两个
    文件夹的**子特征链**上，只走顶层 `GetNextFeature` 会完全看不到它们
    （2026-12-10 实测：一个旋转曲面零件的顶层链表只有 19 个节点，里面没有
    「曲面-旋转1」，于是 `find_feature` 返回 None、`_select_bodies` 一个体都选不上）。
    """
    items: list[tuple[str, str, Any]] = []
    seen: set = set()
    budget = [0]

    def walk(first):
        feat = first
        while feat is not None and budget[0] < 4000:
            budget[0] += 1
            key = _feature_key(feat)
            if key in seen:
                # 2026-12-10 实测：SW 的父子链会回指——「凸台-拉伸1」的子链里是
                # 「草图1」，而草图1 的 GetNextFeature 又回到顶层的凸台，递归会
                # 一路套到深 139 层、撞满 4000 节点预算（单次 tree_items 79 s）。
                # 见过就跳过，递归深度因此被特征总数钳住。
                try:
                    feat = _value(feat, "GetNextFeature")
                except Exception:  # noqa: BLE001
                    return
                continue
            seen.add(key)
            try:
                name = str(_value(feat, "Name"))
            except Exception:  # noqa: BLE001
                name = "?"
            try:
                kind = str(_value(feat, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                kind = "?"
            try:
                sub = _value(feat, "GetFirstSubFeature")
            except Exception:  # noqa: BLE001
                sub = None
            if kind not in TREE_SKIP_TYPES:
                items.append((name, kind, feat))
            if sub is not None:
                walk(sub)  # 体特征在文件夹的子链里（顺序：先父后子，尽量贴近树的时序）
            try:
                feat = _value(feat, "GetNextFeature")
            except Exception:  # noqa: BLE001
                break

    try:
        walk(_value(doc, "FirstFeature"))
    except Exception:  # noqa: BLE001
        pass
    return items


def feature_names(doc) -> list[str]:
    return [name for name, _kind, _feat in tree_items(doc)]


def find_feature(doc, name: str):
    lowered = name.strip().lower()
    for item_name, _kind, feat in tree_items(doc):
        if item_name.lower() == lowered:
            return feat
    return None


def _read_moment_of_inertia_kg_mm2(doc):
    """读质量惯性张量（3×3 对称，kg·mm²）。

    优先走官方推荐的 `IModelDocExtension.CreateMassProperty()` +
    `IMassProperty.GetMomentOfInertia(0)`；SW 返回 SI 单位 kg·m²，转 kg·mm²
    乘 1e6。读不到返回 (None, 原因)，不编造零矩阵。
    """
    try:
        ext = _value(doc, "Extension")
        if ext is None:
            return None, "文档没有 Extension，读不到 IMassProperty"
        mp = _value(ext, "CreateMassProperty")
        if mp is None:
            return None, "CreateMassProperty 返回空对象"
        raw = None
        err = None
        try:
            raw = _value(mp, "GetMomentOfInertia", 0)
        except Exception as exc:  # noqa: BLE001
            err = exc
        if raw is None:
            try:
                member = getattr(mp, "GetMomentOfInertia")
                raw = member(0) if callable(member) else member
            except Exception as exc:  # noqa: BLE001
                err = err or exc
        if raw is None:
            return None, "GetMomentOfInertia 返回空（%s）" % (err or "无详情")
        # 少数代理会把数组包一层 tuple；递归拆到 9 个数为止。
        vals = raw
        for _ in range(3):
            if isinstance(vals, (list, tuple)) and len(vals) == 1 and isinstance(vals[0], (list, tuple)):
                vals = vals[0]
            else:
                break
        try:
            nums = [float(v) for v in vals]
        except Exception as exc:  # noqa: BLE001
            return None, "GetMomentOfInertia 结果不是 9 个数字（%s）" % exc
        if len(nums) != 9 or not all(math.isfinite(v) for v in nums):
            return None, "GetMomentOfInertia 返回 %d 个值（期望 9 个有限数字）" % len(nums)
        tensor = [
            [round(nums[row * 3 + col] * 1_000_000.0, 6) for col in range(3)]
            for row in range(3)
        ]
        return tensor, None
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)


def mass_properties(doc, include_inertia: bool = False) -> dict[str, Any]:
    """体积/质量/表面积/重心；可选惯性张量（单位统一成 mm / kg / mm2）。"""
    raw = None
    try:
        raw = _value(doc, "GetMassProperties2", _byref_int(0))
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None:
        try:
            raw = _value(doc, "GetMassProperties")
        except Exception as exc:  # noqa: BLE001
            raise SwError(f"COM_NULL：读不到质量属性（{type(exc).__name__}: {exc}）") from exc
    if raw is None:
        raise SwError("COM_NULL：读不到质量属性")
    vals = [float(v) for v in raw]
    if len(vals) < 6:
        raise SwError(f"COM_ERROR：质量属性返回 {len(vals)} 个数，少于 6 个")
    volume_m3 = vals[3]
    density = (vals[5] / volume_m3) if volume_m3 else 0.0
    out = {
        "volume_mm3": volume_m3 * 1e9,
        "surface_area_mm2": vals[4] * 1e6,
        "mass_kg": vals[5],
        "density_kg_m3": density,
        "center_mm": [vals[0] / MM, vals[1] / MM, vals[2] / MM],
    }
    if include_inertia:
        tensor, inertia_err = _read_moment_of_inertia_kg_mm2(doc)
        out["moment_of_inertia_kg_mm2"] = tensor
        if inertia_err:
            out["inertia_warning"] = "惯性矩读取失败：%s" % inertia_err
    return out


def part_box_mm(doc) -> dict[str, Any] | None:
    """包围盒（mm）。GetPartBox(False) 给文档单位，本机是 mm。"""
    try:
        raw = _value(doc, "GetPartBox", False)
    except Exception:  # noqa: BLE001
        return None
    if raw is None:
        return None
    try:
        vals = [float(v) for v in raw]
    except Exception:  # noqa: BLE001
        return None
    if len(vals) < 6:
        return None
    lo = vals[0:3]
    hi = vals[3:6]
    return {
        "min_mm": lo,
        "max_mm": hi,
        "size_mm": [hi[i] - lo[i] for i in range(3)],
    }


def _new_box_mm(lo, hi, source: str) -> dict[str, Any]:
    lo = [float(v) for v in lo[:3]]
    hi = [float(v) for v in hi[:3]]
    return {
        "min_mm": [round(v, 6) for v in lo],
        "max_mm": [round(v, 6) for v in hi],
        "size_mm": [round(hi[i] - lo[i], 6) for i in range(3)],
        "source": source,
    }


def _all_solid_bodies(doc) -> list[Any]:
    """枚举实体体（含隐藏）；拿不到就回空，不抛。"""
    for visible in (False, True):
        try:
            raw = _value(doc, "GetBodies2", 0, visible)
            bodies = list(raw or [])
        except Exception:  # noqa: BLE001
            bodies = []
        if bodies:
            return bodies
    return []


def _body_extreme_box_mm(body):
    """用 IBody2.GetExtremePoint 沿 ±X/±Y/±Z 取坐标极值，返回 (lo_mm, hi_mm)。

    GetBodyBox 会把未裁剪圆角/样条曲面的包络算进包围盒（壳体_v4 的 R5 让 z 两端各
    虚胖 5.941653 mm），不能直接当实体尺寸。沿 6 个轴向求体上极值点得到的是裁剪后
    真实几何的坐标极值。任何一步读不到/返回异常都回 None，由调用方退回包络并标明。
    """
    lo = [0.0, 0.0, 0.0]
    hi = [0.0, 0.0, 0.0]
    for axis in range(3):
        for sign in (-1.0, 1.0):
            d = [0.0, 0.0, 0.0]
            d[axis] = sign
            try:
                res = body.GetExtremePoint(d[0], d[1], d[2], 0.0, 0.0, 0.0)
            except Exception:  # noqa: BLE001
                return None
            if not isinstance(res, (tuple, list)) or len(res) < 3:
                return None
            if len(res) >= 4:
                ok = res[0]
                if ok is False or ok == 0:
                    return None
                pt = [res[1], res[2], res[3]]
            else:
                pt = [res[0], res[1], res[2]]
            try:
                coord = float(pt[axis]) / MM
            except (TypeError, ValueError):
                return None
            if not math.isfinite(coord):
                return None
            if sign < 0:
                lo[axis] = coord
            else:
                hi[axis] = coord
    if any(hi[i] < lo[i] for i in range(3)):
        return None
    return lo, hi


def solid_box_mm(doc) -> dict[str, Any] | None:
    """仅由实体体求并集包围盒（mm）。

    口径分两层：
    - 包络：IBody2.GetBodyBox 并集（快，但圆角/样条可能虚胖）；
    - 紧盒：每个体 IBody2.GetExtremePoint 沿 ±X/±Y/±Z 的坐标极值并集（裁剪后真实
      几何，壳体_v4 实测 z=0..180 而非 -5.94..185.94）。
    紧盒成功且落在包络内（容差 0.05 mm）时作为主结果，source='solid_bodies'、
    method='extreme_points'、trust='tight'，原包络放 envelopeMm 供对照；读不到
    极值点时退回包络，method='envelope_fallback'、trust='envelope_only' 并带
    warning，提醒圆角/样条可能虚胖。没有实体或两种都读不到返回 None。
    """
    bodies = _all_solid_bodies(doc)
    if not bodies:
        return None
    env_boxes: list[tuple[list[float], list[float]]] = []
    tight_boxes: list[tuple[list[float], list[float]]] = []
    extreme_ok = True
    extreme_error = None
    for body in bodies:
        try:
            raw = _value(body, "GetBodyBox")
            vals = [float(v) for v in (raw or [])]
        except Exception:  # noqa: BLE001
            vals = []
        if len(vals) >= 6:
            env_boxes.append(([vals[i] / MM for i in range(3)],
                              [vals[i + 3] / MM for i in range(3)]))
        tb = _body_extreme_box_mm(body)
        if tb is None:
            extreme_ok = False
        else:
            tight_boxes.append(tb)
    env_lo = env_hi = None
    env_box = None
    if len(env_boxes) == len(bodies):
        env_lo = [min(b[0][i] for b in env_boxes) for i in range(3)]
        env_hi = [max(b[1][i] for b in env_boxes) for i in range(3)]
        env_box = _new_box_mm(env_lo, env_hi, "solid_bodies")
    if extreme_ok and tight_boxes and env_lo is not None and env_hi is not None:
        tlo = [min(b[0][i] for b in tight_boxes) for i in range(3)]
        thi = [max(b[1][i] for b in tight_boxes) for i in range(3)]
        # 紧盒正常应完全落在包络内；若明显越界说明接口读数异常，宁可退回包络并告警
        if all(tlo[i] >= env_lo[i] - 0.05 and thi[i] <= env_hi[i] + 0.05 for i in range(3)):
            box = _new_box_mm(tlo, thi, "solid_bodies")
            box["bodyCount"] = len(tight_boxes)
            box["method"] = "extreme_points"
            box["trust"] = "tight"
            box["tight"] = True
            box["envelopeMm"] = {
                "min_mm": env_box["min_mm"],
                "max_mm": env_box["max_mm"],
                "size_mm": env_box["size_mm"],
            }
            # 包络相对紧盒向两侧多占的量：min 侧 = 紧盒min - 包络min，max 侧 = 包络max - 紧盒max
            over_min = [round(max(0.0, tlo[i] - env_lo[i]), 6) for i in range(3)]
            over_max = [round(max(0.0, env_hi[i] - thi[i]), 6) for i in range(3)]
            overhang = max(over_min + over_max)
            box["envelopeOverhangMm"] = {"min": over_min, "max": over_max}
            box["envelopeInflated"] = overhang > 0.01
            if overhang > 0.01:
                box["envelopeInflationMaxMm"] = round(overhang, 6)
            return box
        extreme_ok = False
        extreme_error = "GetExtremePoint 结果越出 GetBodyBox 包络 0.05mm 以上，已退回包络"
    if env_lo is None or env_hi is None:
        return None
    box = _new_box_mm(env_lo, env_hi, "solid_bodies")
    box["bodyCount"] = len(env_boxes)
    box["method"] = "envelope_fallback"
    box["trust"] = "envelope_only"
    box["tight"] = False
    box["warning"] = ("GetExtremePoint 不可用或校验不过，退回 GetBodyBox 包络；"
                      "圆角/样条可能虚胖，不能直接当交付验收尺寸")
    if not extreme_ok and extreme_error:
        box["extremeError"] = extreme_error
    return box


_SKETCH_TYPES = ("ProfileFeature", "3DProfileFeature")


def _sk_local_xy_mm(point, from_meter: bool = True):
    """草图点/端点 → 草图局部 [u,v] mm。支持 tuple 或带 X/Y 的点对象。"""
    if isinstance(point, (list, tuple)):
        if len(point) < 2:
            return None
        x, y = float(point[0]), float(point[1])
    else:
        try:
            x = float(_value(point, "X"))
            y = float(_value(point, "Y"))
        except Exception:  # noqa: BLE001
            return None
    if from_meter:
        x, y = x / MM, y / MM
    return [x, y]


def _sketch_bounds_mm(feat) -> dict[str, Any] | None:
    """单个草图特征的占用范围（模型 mm）：草图点/线段端点 + 整圆中心±半径，经变换投到模型。"""
    try:
        sk = _value(feat, "GetSpecificFeature2")
        mat = _value(sk, "ModelToSketchTransform")
        data = [float(v) for v in (_value(mat, "ArrayData") or [])]
        frame = spatial.frame_from_model_to_sketch(data)
    except Exception:  # noqa: BLE001
        return None
    origin, u, v = frame["origin_mm"], frame["u"], frame["v"]
    local_pts: list[list[float]] = []
    circles: list[list[float]] = []
    try:
        for pt in (_value(sk, "GetSketchPoints2") or []):
            xy = _sk_local_xy_mm(pt)
            if xy:
                local_pts.append(xy)
    except Exception:  # noqa: BLE001
        pass
    try:
        segs = _value(sk, "GetSketchSegments") or []
    except Exception:  # noqa: BLE001
        segs = []
    for seg in segs:
        is_circle = False
        try:
            is_circle = bool(_value(seg, "IsCircle"))
        except Exception:  # noqa: BLE001
            is_circle = False
        if is_circle:
            try:
                c = _sk_local_xy_mm(_value(seg, "GetCenterPoint"))
                r = float(_value(seg, "GetRadius")) / MM
                if c and r > 0:
                    circles.append([c[0], c[1], r])
                    continue
            except Exception:  # noqa: BLE001
                pass
        for getter in ("GetStartPoint", "GetEndPoint"):
            try:
                xy = _sk_local_xy_mm(_value(seg, getter))
                if xy:
                    local_pts.append(xy)
            except Exception:  # noqa: BLE001
                continue
    if not local_pts and not circles:
        return None
    corners: list[list[float]] = []
    for x, y in local_pts:
        corners.append([float(origin[i]) + x * float(u[i]) + y * float(v[i]) for i in range(3)])
    for cx, cy, r in circles:
        for dx, dy in ((-r, -r), (r, -r), (r, r), (-r, r)):
            x, y = cx + dx, cy + dy
            corners.append([float(origin[i]) + x * float(u[i]) + y * float(v[i]) for i in range(3)])
    lo = [min(p[i] for p in corners) for i in range(3)]
    hi = [max(p[i] for p in corners) for i in range(3)]
    return _new_box_mm(lo, hi, "sketch_geometry")


def sketch_bounds(doc, include_bounds: bool = True) -> dict[str, Any]:
    """列出顶层草图占用范围，并按特征消耗关系标出孤草图（只读，不删）。

    orphan 判据与 sketch_cleanup 同口径：顶层草图名若出现在任何顶层特征的
    GetFirstSubFeature→GetNextSubFeature 子特征链里即已消耗；HoleWzd 的孔位草图
    是紧挨在其前面的顶层草图。读不到 FeatureManager 时返回 readable=false。
    include_bounds=False 时只判孤草图与计数，跳过逐草图几何边界计算（供树整洁
    门禁等只需要 orphan 列表的调用方复用）。
    """
    out: dict[str, Any] = {
        "readable": False, "count": 0, "sketches": [],
        "orphanSketches": [], "orphanSketchBounds": [],
    }
    try:
        fm = _value(doc, "FeatureManager")
        feats = list(_value(fm, "GetFeatures", True) or [])
    except Exception as exc:  # noqa: BLE001
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
        return out
    rows = []
    for feat in feats:
        try:
            name = str(_value(feat, "Name"))
        except Exception:  # noqa: BLE001
            continue
        try:
            ftype = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            ftype = "?"
        rows.append({"name": name, "type": ftype, "feat": feat})
    consumed: set[str] = set()
    for idx, row in enumerate(rows):
        try:
            sub = _value(row["feat"], "GetFirstSubFeature")
        except Exception:  # noqa: BLE001
            sub = None
        guard = 0
        while sub is not None and guard < 60:
            guard += 1
            try:
                sub_name = str(_value(sub, "Name"))
                sub_type = str(_value(sub, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                break
            if sub_type in _SKETCH_TYPES:
                consumed.add(sub_name)
            try:
                sub = _value(sub, "GetNextSubFeature")
            except Exception:  # noqa: BLE001
                break
        if row["type"] == "HoleWzd":
            for j in range(idx - 1, -1, -1):
                if rows[j]["type"] in _SKETCH_TYPES:
                    consumed.add(rows[j]["name"])
                    break
                if rows[j]["type"] != "HoleWzd":
                    break
    out["readable"] = True
    for row in rows:
        if row["type"] not in _SKETCH_TYPES:
            continue
        bounds = _sketch_bounds_mm(row["feat"]) if include_bounds else None
        orphan = row["name"] not in consumed
        item = {
            "name": row["name"],
            "type": row["type"],
            "orphan": orphan,
            "min_mm": (bounds or {}).get("min_mm"),
            "max_mm": (bounds or {}).get("max_mm"),
            "size_mm": (bounds or {}).get("size_mm"),
            "boundsSource": (bounds or {}).get("source"),
        }
        out["sketches"].append(item)
        if orphan:
            out["orphanSketches"].append(row["name"])
            out["orphanSketchBounds"].append(item)
    out["count"] = len(out["sketches"])
    return out


def _cyl_face_inventory(doc, face_limit: int = 1200, max_list: int = 10) -> dict[str, Any]:
    """数一下件里有多少圆柱面（孔/轴），供 cut 失败时对账。

    2026-12-21：F3/F5 两次 COM_NULL 根因完全不同（草图整块落在已有孔口里 /
    刀底与 r=22 弧槽壁相切形成零厚度），SW 都只回同一句"草图没封闭"。这里给
    **事实清单**（有几个圆柱面、多大直径），不回根因结论——判根因需要草图世界
    坐标，代价高且容易误判。面数超上限就直接跳过，不拖慢主流程。
    """
    try:
        bodies = []
        for body_type, visible in ((0, False), (1, False)):
            bodies = list(_value(doc, "GetBodies2", body_type, visible) or [])
            if bodies:
                break
    except Exception:  # noqa: BLE001
        return {"skipped": True, "reason": "取不到实体"}
    per_body = []
    total = 0
    for body in bodies:
        try:
            cnt = int(_value(body, "GetFaceCount"))
        except Exception:  # noqa: BLE001
            try:
                cnt = len(list(_value(body, "GetFaces") or []))
            except Exception:  # noqa: BLE001
                continue
        per_body.append((body, cnt))
        total += cnt
    if total > face_limit:
        return {"skipped": True, "faceCount": total,
                "reason": f"面数 {total} 超过 {face_limit}，跳过圆柱面清点"}
    dias: list[float] = []
    for body, _cnt in per_body:
        try:
            faces = list(_value(body, "GetFaces") or [])
        except Exception:  # noqa: BLE001
            continue
        for face in faces:
            try:
                surf = _value(face, "GetSurface")
                if surf is None or not bool(_value(surf, "IsCylinder")):
                    continue
                params = list(_value(surf, "CylinderParams") or [])
            except Exception:  # noqa: BLE001
                continue
            if len(params) >= 7:
                dias.append(round(float(params[6]) * 2.0 * 1000.0, 2))
    dias.sort()
    return {"skipped": False, "faceCount": total, "solidCount": len(bodies),
            "cylCount": len(dias), "diametersMm": dias[:max_list]}


def _cut_failure_hint(doc, cut: bool) -> str:
    """cut/extrude 返回空时的可执行提示（只在失败路径上付代价）。"""
    parts: list[str] = []
    box = part_box_mm(doc)
    if box:
        size = box.get("size_mm") or [0, 0, 0]
        parts.append("件包围盒 %.1f×%.1f×%.1f mm" % (size[0], size[1], size[2]))
    inv = _cyl_face_inventory(doc)
    if inv.get("skipped"):
        parts.append("圆柱面清点跳过（%s）" % inv.get("reason"))
    elif inv.get("cylCount"):
        parts.append("%d 个圆柱面，直径(mm) 前几个：%s" % (
            inv["cylCount"], ", ".join(("%g" % d) for d in inv["diametersMm"])))
    else:
        parts.append("件里没有圆柱面")
    parts.append(
        "对照这两条：①轮廓是否整体落在上面某个 Ø 之内（落在已有孔口内，刀没有料可切）；"
        "②刀底是否正好与某个面/圆柱壁相切（深度差 <0.01 mm 即零厚度，切不出来）"
    )
    return "；".join(parts)


def _component_box_mm(comp):
    """单个装配组件的世界包围盒（mm）。优先 IComponent2.GetBox(False, False)。

    2026-12-31 按 T62 实测口径：GetBox 返回装配体坐标下的 [x1,y1,z1,x2,y2,z2]（米）。
    隐藏组件/隐藏实体时退回 (True, False)/(False, True) 再试一次；仍读不到返回 None。
    """
    raw = None
    for args in ((False, False), (True, False), (False, True)):
        try:
            candidate = _value(comp, "GetBox", *args)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(candidate, (tuple, list)) and len(candidate) >= 6:
            raw = [float(v) for v in candidate[:6]]
            break
    if raw is None:
        return None
    lo = [raw[0] / MM, raw[1] / MM, raw[2] / MM]
    hi = [raw[3] / MM, raw[4] / MM, raw[5] / MM]
    if any(hi[i] - lo[i] < -1e-6 for i in range(3)):
        return None
    return lo, hi


def assembly_box_mm(doc, include_components: bool = False) -> dict[str, Any] | None:
    """装配体顶层组件的世界包围盒并集（mm），可选附逐组件清单。

    只读 GetComponents(True) + IComponent2.GetBox，不碰草图/基准面/参考几何；
    抑制组件跳过。全部组件都读不到时返回 None，由调用方报 bboxError。
    """
    try:
        comps = list(_value(doc, "GetComponents", True) or [])
    except Exception:  # noqa: BLE001
        return None
    lo_all = [float("inf")] * 3
    hi_all = [float("-inf")] * 3
    rows = []
    used = 0
    for comp in comps:
        try:
            if bool(_value(comp, "IsSuppressed")):
                continue
        except Exception:  # noqa: BLE001
            pass
        pair = _component_box_mm(comp)
        if pair is None:
            continue
        lo, hi = pair
        for i in range(3):
            lo_all[i] = min(lo_all[i], lo[i])
            hi_all[i] = max(hi_all[i], hi[i])
        used += 1
        if include_components:
            name = ""
            for getter in ("Name2", "Name"):
                try:
                    name = str(_value(comp, getter) or "")
                except Exception:  # noqa: BLE001
                    name = ""
                if name:
                    break
            rows.append({
                "name": name or "(无名)",
                "min_mm": [round(v, 6) for v in lo],
                "max_mm": [round(v, 6) for v in hi],
                "size_mm": [round(hi[i] - lo[i], 6) for i in range(3)],
            })
    if used == 0:
        return None
    box = _new_box_mm(lo_all, hi_all, "component_get_box")
    box["componentCount"] = used
    box["method"] = "IComponent2.GetBox"
    box["trust"] = "component_world_box"
    if include_components:
        box["components"] = rows
    return box


def geometry_snapshot(doc, include_inertia: bool = False) -> dict[str, Any]:
    """自校验用的那一组数：体积、质量、表面积、包围盒。

    键名保持 snake_case 原样（volume_mm3 / surface_area_mm2 / mass_kg /
    center_mm / bbox），shot.py 与 run_golden.py 都按这套读。
    失败不抛：写 massError / bboxError 让上层显式报出来，特征树照旧能看。
    """
    out: dict[str, Any] = {}
    try:
        out.update(mass_properties(doc, include_inertia=include_inertia))
    except SwError as exc:
        out["massError"] = str(exc)
    # GetPartBox 只在 IPartDoc 上有；工程图/装配体调它必然报接口缺失，
    # 那种失败会掩盖真正的几何问题，所以先按文档类型挡一道。
    if _doc_type(doc) == SW_DOC_PART:
        # 2026-12-28：bbox 以实体为准（孤草图不再把范围撑大）；实体读不到才回退
        # GetPartBox，并显式标注来源，读模型的一方不必猜是哪种口径。
        box = solid_box_mm(doc)
        if box is not None:
            out["bbox"] = box
            out["bboxSource"] = box.get("source") or "solid_bodies"
            out["bboxTrust"] = box.get("trust") or "unknown"
            if box.get("tight"):
                out["tightBboxMm"] = {k: box[k] for k in ("min_mm", "max_mm", "size_mm")}
                if box.get("envelopeMm") is not None:
                    out["bboxEnvelopeMm"] = box["envelopeMm"]
            elif box.get("warning"):
                out["bboxWarning"] = box["warning"]
        else:
            box = part_box_mm(doc)
            if box is not None:
                out["bbox"] = box
                out["bboxSource"] = "GetPartBox"
                out["bboxTrust"] = "legacy_part_box"
                out["bboxWarning"] = ("无实体或实体包围盒读取失败，退回 GetPartBox；"
                                      "该口径含草图/基准面，不可用于交付验收尺寸")
            else:
                out["bboxError"] = "GetBodyBox/GetPartBox 都返回空（空壳零件或无实体）"
    elif _doc_type(doc) == SW_DOC_ASSEMBLY:
        # 装配体没有 IPartDoc.GetPartBox；按组件 IComponent2.GetBox 求并集补 bbox。
        abox = assembly_box_mm(doc)
        if abox is not None:
            out["bbox"] = abox
            out["bboxSource"] = "component_get_box"
            out["bboxTrust"] = "component_world_box"
        else:
            out["bboxError"] = "装配体组件 GetBox 全部返回空（无组件或组件不可见）"
    return out


def _vsub(a, b):
    return [a[i] - b[i] for i in range(3)]


def _vdot(a, b):
    return sum(a[i] * b[i] for i in range(3))


def _vcross(a, b):
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _vnorm(a):
    return math.sqrt(_vdot(a, a)) or 1.0


def _vunit(a):
    n = _vnorm(a)
    return [x / n for x in a]


def _point_line_dist(p, o, d):
    """点 p 到过 o、方向 d 的直线的距离（mm，入参已为 mm）。"""
    w = _vsub(p, o)
    c = _vcross(w, d)
    return math.sqrt(_vdot(c, c)) / _vnorm(d)


def _cluster_axes(axes, tol_mm):
    """把柱/锥面的轴按"方向平行 + 轴线共线"聚成组。

    axes: [{"origin":[mm], "dir":[单位向量], "radius_mm":float, "kind":str}]
    返回 [{"direction","origin_mm","count","radii_mm"}]，半径去重升序、最多 12 个。
    """
    groups = []
    for ax in axes:
        d = ax["dir"]
        o = ax["origin"]
        placed = False
        for g in groups:
            gd = g["dir"]
            if abs(_vdot(d, gd)) < 0.995:  # 夹角约 >5.7°，不算平行
                continue
            if _point_line_dist(o, g["origin"], gd) > tol_mm:
                continue  # 平行但不共线（如吊钩环轴与直杆轴），另立一组
            if _vdot(d, gd) < 0:
                d = [-x for x in d]
            g["members"].append(ax)
            g["dir"] = _vunit([gd[i] + d[i] for i in range(3)])
            placed = True
            break
        if not placed:
            groups.append({"dir": list(d), "origin": list(o), "members": [ax]})

    out = []
    for g in groups:
        radii = sorted({
            round(float(m.get("radius_mm") or 0.0), 3)
            for m in g["members"]
            if m.get("radius_mm")
        })
        out.append({
            "direction": [round(x, 4) for x in g["dir"]],
            "origin_mm": [round(x, 3) for x in g["origin"]],
            "count": len(g["members"]),
            "radii_mm": radii[:12],
        })
    return out


_DIAG_CACHE: dict = {}


_DIAG_CACHE_MAX = 12


DIAG_AUTO_FACE_LIMIT = 150

# 时间预算（2026-12-29）：面数≤150 不代表逐面 COM 一定快（五角星框_v2 112 面
# 实测完整 inspect diag 单次要 ~225s，verify_delivery 双快照 ~450s 超过客户端等待）。
# 非 force 的 auto 模式默认带 15s 预算；fast 模式（verify_delivery 快照默认）5s；
# 预算到了就返回 partial 结果（保留已扫描面统计 + 实际面/体数），不阻塞调用端。
DIAG_AUTO_BUDGET_MS = 15000
DIAG_FAST_BUDGET_MS = 5000


def _diag_cache_key(doc, volume_mm3=None, features=None) -> str:
    """拓扑自检的缓存签名。任何一项取不到就留空——宁可少命中也不串结果。"""
    title = doc_title(doc) or ""
    path = doc_path(doc) or ""
    parts = [title, path]
    if path and os.path.isfile(path):
        try:
            st = os.stat(path)
            parts += [str(st.st_mtime_ns), str(st.st_size)]
        except Exception:  # noqa: BLE001
            pass
    if features is None:
        try:
            features = list_features(doc)
        except Exception:  # noqa: BLE001
            features = None
    if isinstance(features, list):
        parts.append(",".join(str(f.get("name") if isinstance(f, dict) else f) for f in features))
    else:
        parts.append("?")
    if volume_mm3 is None:
        try:
            volume_mm3 = mass_properties(doc).get("volume_mm3")
        except Exception:  # noqa: BLE001
            volume_mm3 = None
    parts.append("" if volume_mm3 is None else "%.3f" % float(volume_mm3))
    return "|".join(parts)


def geometry_diag(doc, force: bool = False, cache_key: str = None,
                  volume_mm3=None, features=None,
                  auto_face_limit: int = DIAG_AUTO_FACE_LIMIT,
                  time_budget_ms=None, fast: bool = False,
                  count_only: bool = False) -> dict[str, Any]:
    """零件拓扑与回转体倾向诊断。

    只做只读遍历，任何单项失败都跳过/降级，整体不抛（调用方也包了 try）。
    非零件文档返回 skipped。单位统一 mm / mm²。

    force=False 且面数 > auto_face_limit 时直接返回 skipped（带 hint），
    不进去逐面走 COM；force=True 强制跑并写缓存。
    时间预算：time_budget_ms 显式给数字时按它截断逐面扫描；未给时 fast=True
    用 DIAG_FAST_BUDGET_MS，非 force 的 auto 用 DIAG_AUTO_BUDGET_MS，force=True
    默认不限时（兼容旧全量语义）。预算耗尽返回 partial=True/complete=False
    的未完成结果（face_count 仍是实际面数，scanned_face_count 才是已扫面数，
    progress 回报预算/已扫进度），不写缓存；后续完整扫描仍会照常执行。

    count_only=True（2026-12-29）：只统计体/面/边/顶点数量，不取 GetFaces
    数组、不逐面读 GetArea/GetSurface；用于 verify_delivery 的重开前后拓扑
    快照（只比对 face_count/body_count）。结果带 mode="counts"/topologyOnly=True，
    不写入完整结果缓存，避免污染完整 diag。
    """
    if _doc_type(doc) != SW_DOC_PART:
        return {"ok": False, "skipped": True, "reason": "仅零件文档可做拓扑诊断"}

    if count_only:
        t_counts = time.perf_counter()
        bodies = []
        for body_type, visible in ((0, False), (1, False)):
            try:
                bodies = list(_value(doc, "GetBodies2", body_type, visible) or [])
                if bodies:
                    break
            except Exception:  # noqa: BLE001
                continue
        face_total = edge_total = vertex_total = 0
        failures = 0

        def _count_prop(body, prop, array_prop):
            nonlocal failures
            try:
                raw = _value(body, prop)
                if raw is not None:
                    return int(raw)
            except Exception:  # noqa: BLE001
                pass
            try:
                return len(list(_value(body, array_prop) or []))
            except Exception:  # noqa: BLE001
                failures += 1
                return 0

        for body in bodies:
            face_total += _count_prop(body, "GetFaceCount", "GetFaces")
            edge_total += _count_prop(body, "GetEdgeCount", "GetEdges")
            vertex_total += _count_prop(body, "GetVertexCount", "GetVertices")
        counts_ms = (time.perf_counter() - t_counts) * 1000
        if failures:
            return {
                "ok": False,
                "mode": "counts",
                "topologyOnly": True,
                "skipped": True,
                "partial": False,
                "complete": False,
                "body_count": len(bodies),
                "face_count": face_total,
                "scanned_face_count": 0,
                "edge_count": edge_total,
                "vertex_count": vertex_total,
                "reason": "计数模式有 %d 项体计数属性读取失败" % failures,
                "timings": {"countMs": round(counts_ms, 1), "facesMs": 0.0,
                            "scanMs": 0.0},
            }
        return {
            "ok": True,
            "mode": "counts",
            "topologyOnly": True,
            "skipped": False,
            "partial": False,
            "complete": True,
            "body_count": len(bodies),
            "face_count": face_total,
            "scanned_face_count": 0,
            "edge_count": edge_total,
            "vertex_count": vertex_total,
            "reason": "",
            "summary": [
                "拓扑计数模式：实体 %d / 面 %d / 边 %d / 顶点 %d（不逐面校验面型/面积）"
                % (len(bodies), face_total, edge_total, vertex_total)
            ],
            "timings": {"countMs": round(counts_ms, 1), "facesMs": 0.0,
                        "scanMs": 0.0},
        }

    key = cache_key if cache_key is not None else _diag_cache_key(
        doc, volume_mm3=volume_mm3, features=features)
    cached = _DIAG_CACHE.get(key)
    if cached is not None:
        out = dict(cached)
        out["cached"] = True
        return out

    bodies = []
    for body_type, visible in ((0, False), (1, False)):
        try:
            bodies = list(_value(doc, "GetBodies2", body_type, visible) or [])
            if bodies:
                break
        except Exception:  # noqa: BLE001
            continue

    # 判"要不要跑"只看计数属性，**不取面数组**（2026-12-16 改）。
    # 实测（滚花螺母_v4，1749 面）：GetFaceCount 15.5 ms / GetEdgeCount 2.8 ms /
    # GetVertexCount 12 ms，而 body.GetFaces 取整个数组要 29–45 s（轻化件要先把几何
    # 全解析出来）。原来为了数面去取数组，复杂件上光这一步就几分钟——流水里 inspect
    # p99 187 s、最慢 266 s 基本都耗在这里，而且明明是要"跳过"却先付了最贵的代价。
    t_counts = time.perf_counter()
    per_body = []  # [[body, face_count, faces(真要跑时才填)]]
    face_probe = 0
    for body in bodies:
        cnt = None
        try:
            cnt = int(_value(body, "GetFaceCount"))
        except Exception:  # noqa: BLE001
            cnt = None
        if cnt is None:
            try:  # 兜底：没有计数属性时才取数组（老版本/异常实体）
                cnt = len(list(_value(body, "GetFaces") or []))
            except Exception:  # noqa: BLE001
                continue
        per_body.append([body, cnt, None])
        face_probe += cnt
    counts_ms = (time.perf_counter() - t_counts) * 1000
    budget_ms = None
    try:
        if time_budget_ms is not None and time_budget_ms != "":
            budget_ms = float(time_budget_ms)
            if not math.isfinite(budget_ms) or budget_ms <= 0:
                budget_ms = None
        elif fast:
            budget_ms = float(DIAG_FAST_BUDGET_MS)
        elif not force:
            budget_ms = float(DIAG_AUTO_BUDGET_MS)
    except (TypeError, ValueError):
        budget_ms = None

    if not force and face_probe > auto_face_limit:
        return {
            "ok": False,
            "skipped": True,
            "partial": False,
            "face_count": face_probe,
            "reason": "面数 %d 超过自动上限 %d：拓扑自检默认跳过（复杂件上要几十秒到几分钟）。"
                      "确实需要时传 diag=true（op 侧 force=true）；算过一次会缓存，下次同件秒回。"
                      % (face_probe, auto_face_limit),
            "hint": "diag=true",
            "timings": {"countMs": round(counts_ms, 1), "scanMs": 0.0},
        }

    # 边/顶点也走计数属性：GetEdges/GetVertices 数组同样是数分钟级（4688 边 / 2940 顶点）。
    # 提前到面循环之前统计，预算截断时也能回传准确的总边/顶点数。
    edge_total = vertex_total = 0
    for item in per_body:
        body = item[0]
        try:
            edge_total += int(_value(body, "GetEdgeCount"))
        except Exception:  # noqa: BLE001
            try:
                edge_total += len(list(_value(body, "GetEdges") or []))
            except Exception:  # noqa: BLE001
                pass
        try:
            vertex_total += int(_value(body, "GetVertexCount"))
        except Exception:  # noqa: BLE001
            try:
                vertex_total += len(list(_value(body, "GetVertices") or []))
            except Exception:  # noqa: BLE001
                pass

    # 真要跑了才取面数组（≤ auto_face_limit 时这一步才付出代价）
    t_faces = time.perf_counter()
    for item in per_body:
        try:
            item[2] = list(_value(item[0], "GetFaces") or [])
        except Exception:  # noqa: BLE001
            item[2] = []
    faces_ms = (time.perf_counter() - t_faces) * 1000
    scan_started = time.perf_counter()
    deadline = (scan_started + budget_ms / 1000.0) if budget_ms else None

    kinds = ("plane", "cylinder", "cone", "sphere", "torus", "freeform")
    counts = {k: 0 for k in kinds}
    areas = {k: 0.0 for k in kinds}
    axes = []
    cyl_radii, cone_radii, torus_major, torus_minor = [], [], [], []
    inner_loops = outer_loops = 0
    plane_inner_loops = 0
    face_total = 0

    done_faces = 0
    last_log = 0.0
    aborted_by_budget = False
    for body, body_faces, faces in per_body:
        for face in faces:
            if deadline is not None and time.perf_counter() >= deadline:
                aborted_by_budget = True
                break
            done_faces += 1
            now = time.time()
            if done_faces == 1 or now - last_log >= 2.0:
                last_log = now
                try:
                    print("inspect diag: 面 %d/%d" % (done_faces, face_probe),
                          file=sys.stderr, flush=True)
                except Exception:  # noqa: BLE001
                    pass
            face_total += 1
            area_mm2 = 0.0
            try:
                area_mm2 = float(_value(face, "GetArea") or 0.0) * 1e6
            except Exception:  # noqa: BLE001
                pass

            kind = "freeform"
            surf = None
            try:
                surf = _value(face, "GetSurface")
            except Exception:  # noqa: BLE001
                surf = None
            if surf is not None:
                for flag, label in (
                    ("IsPlane", "plane"),
                    ("IsCylinder", "cylinder"),
                    ("IsCone", "cone"),
                    ("IsSphere", "sphere"),
                    ("IsTorus", "torus"),
                ):
                    try:
                        if bool(_value(surf, flag)):
                            kind = label
                            break
                    except Exception:  # noqa: BLE001
                        continue

                # 参数读取失败不影响面型/面积统计。
                try:
                    if kind == "cylinder":
                        p = list(_value(surf, "CylinderParams"))
                        if len(p) >= 7:
                            o = [p[0] / MM, p[1] / MM, p[2] / MM]
                            d = _vunit([p[3], p[4], p[5]])
                            r = float(p[6]) / MM
                            axes.append({"origin": o, "dir": d, "radius_mm": r, "kind": kind})
                            cyl_radii.append(round(r, 3))
                    elif kind == "cone":
                        # 本机 ConeParams 实测 8 个：origin(3)+axis(3)+radius1+halfAngle；
                        # 没有 radius2（由高度与半角推出）；ConeParams2 才是 11 个。
                        p = list(_value(surf, "ConeParams"))
                        if len(p) >= 8:
                            o = [p[0] / MM, p[1] / MM, p[2] / MM]
                            d = _vunit([p[3], p[4], p[5]])
                            r1 = float(p[6]) / MM
                            axes.append({"origin": o, "dir": d,
                                         "radius_mm": r1, "kind": kind})
                            cone_radii.append(round(r1, 3))
                    elif kind == "torus":
                        p = list(_value(surf, "TorusParams"))
                        if len(p) >= 8:
                            torus_major.append(round(float(p[6]) / MM, 3))
                            torus_minor.append(round(float(p[7]) / MM, 3))
                except Exception:  # noqa: BLE001
                    pass

            counts[kind] += 1
            areas[kind] += area_mm2

            try:
                for loop in list(_value(face, "GetLoops") or []):
                    try:
                        if bool(_value(loop, "IsOuter")):
                            outer_loops += 1
                        else:
                            inner_loops += 1
                            # 柱/锥面的内环是曲面边界（如圆柱另一端），不等于孔；
                            # 只有平面上的内环才是端面孔口（通孔两端各一个）。
                            if kind == "plane":
                                plane_inner_loops += 1
                    except Exception:  # noqa: BLE001
                        continue
            except Exception:  # noqa: BLE001
                pass
        if aborted_by_budget:
            break

    scan_ms = (time.perf_counter() - scan_started) * 1000
    if aborted_by_budget:
        try:
            print("inspect diag: 时间预算 %dms 用尽，已扫描 %d/%d 面"
                  % (int(budget_ms or 0), done_faces, face_probe),
                  file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass
        if deadline is not None and time.perf_counter() < deadline and done_faces >= face_probe:
            aborted_by_budget = False
    if aborted_by_budget:
        partial = {
            "ok": False,
            "partial": True,
            "complete": False,
            "skipped": False,
            "body_count": len(bodies),
            "face_count": face_probe,
            "scanned_face_count": done_faces,
            "edge_count": edge_total,
            "vertex_count": vertex_total,
            "face_types": counts,
            "area_mm2": {k: round(v, 1) for k, v in areas.items()},
            "reason": "拓扑自检在时间预算 %dms 内未完成：已扫描 %d/%d 面；"
                      "fast/auto 模式先返回已扫部分，避免调用端等整件逐面 COM 超时。"
                      % (int(budget_ms or 0), done_faces, face_probe),
            "hint": "需要完整拓扑自检可传 diag=true（force 全量，可能较慢）或调大 diagBudgetMs",
            "progress": {
                "scannedFaces": done_faces,
                "totalFaces": face_probe,
                "budgetMs": round(float(budget_ms or 0), 1),
                "elapsedMs": round(scan_ms, 1),
                "abortedByBudget": True,
            },
            "timings": {
                "countMs": round(counts_ms, 1),
                "facesMs": round(faces_ms, 1),
                "scanMs": round(scan_ms, 1),
            },
        }
        return partial

    total_area = sum(areas.values())
    revolved_area = areas["cylinder"] + areas["cone"]
    revolved_ratio = (revolved_area / total_area) if total_area > 0 else 0.0
    freeform_ratio = (areas["freeform"] / total_area) if total_area > 0 else 0.0

    box = part_box_mm(doc) or {}
    size = box.get("size_mm") or [0.0, 0.0, 0.0]
    max_dim = max(size) if size else 0.0
    tol_mm = max(1.0, min(10.0, 0.005 * max_dim)) if max_dim > 0 else 1.0

    axis_groups = _cluster_axes(axes, tol_mm)
    revolved_faces = counts["cylinder"] + counts["cone"]
    axisymmetric_likely = (
        revolved_faces >= 2
        and len(axis_groups) == 1
        and revolved_ratio >= 0.45
        and freeform_ratio < 0.25
    )
    bent_likely = (
        not axisymmetric_likely
        and (len(axis_groups) >= 2 or freeform_ratio >= 0.25)
    )

    warnings: list[str] = []
    if axisymmetric_likely:
        warnings.append(
            "疑似轴对称回转体：%d 个柱/锥面共 1 条轴、回转面面积占比 %.0f%%、"
            "自由曲面占比 %.0f%%。若目标含弯曲钩身/侧向回勾/吊环，旋转建模无法表达，"
            "应改用 sweep 扫掠钩身 + 吊环凸轮廓旋转 + 组合合并（参考 local-patches.md "
            "挂钩重做任务单）。"
            % (revolved_faces, revolved_ratio * 100, freeform_ratio * 100)
        )

    def _uniq(seq, limit=12):
        out = []
        for x in seq:
            if x not in out:
                out.append(x)
        return out[:limit]

    summary = [
        "拓扑：实体 %d / 面 %d / 边 %d / 顶点 %d；面型 平面%d 圆柱%d 圆锥%d 球%d "
        "环面%d 自由曲面%d"
        % (len(bodies), face_total, edge_total, vertex_total,
           counts["plane"], counts["cylinder"], counts["cone"], counts["sphere"],
           counts["torus"], counts["freeform"]),
    ]
    if axis_groups:
        parts = []
        for g in axis_groups:
            radii = (" R=" + "/".join(str(r) for r in g["radii_mm"][:6])) if g["radii_mm"] else ""
            parts.append("%d 面%s" % (g["count"], radii))
        summary.append("柱锥轴组 %d（容差 %.1fmm）：%s"
                       % (len(axis_groups), tol_mm, "；".join(parts)))
    else:
        summary.append("柱锥轴组 0（无解析柱/锥面）")
    summary.append(
        "端面孔口(平面内环) %d、曲面边界内环 %d、外环 %d；环面 %d（可能是吊环或圆角）；"
        "回转面积占比 %.0f%%、自由曲面 %.0f%%"
        % (plane_inner_loops, inner_loops - plane_inner_loops, outer_loops,
           counts["torus"], revolved_ratio * 100, freeform_ratio * 100)
    )
    if bent_likely:
        summary.append("存在多轴柱/锥或较高自由曲面占比，可能是弯曲/扫掠/放样件（信息项，非错误）")
    summary.extend(warnings)

    result = {
        "ok": True,
        "partial": False,
        "complete": True,
        "skipped": False,
        "body_count": len(bodies),
        "face_count": face_total,
        "scanned_face_count": face_total,
        "edge_count": edge_total,
        "vertex_count": vertex_total,
        "face_types": counts,
        "area_mm2": {k: round(v, 1) for k, v in areas.items()},
        "cylinder_radii_mm": _uniq(cyl_radii),
        "cone_radii_mm": _uniq(cone_radii),
        "torus_major_radii_mm": _uniq(torus_major),
        "torus_minor_radii_mm": _uniq(torus_minor),
        "axis_groups": axis_groups,
        "axis_tol_mm": round(tol_mm, 3),
        "inner_loops": plane_inner_loops,
        "all_inner_loops": inner_loops,
        "outer_loops": outer_loops,
        "revolved_area_ratio": round(revolved_ratio, 3),
        "freeform_area_ratio": round(freeform_ratio, 3),
        "axisymmetric_likely": axisymmetric_likely,
        "bent_likely": bent_likely,
        "warnings": warnings,
        "summary": summary,
        "progress": {
            "scannedFaces": face_total,
            "totalFaces": face_probe,
            "budgetMs": (round(float(budget_ms), 1) if budget_ms else None),
            "elapsedMs": round(scan_ms, 1),
            "abortedByBudget": False,
        },
        # 分阶段耗时（2026-12-16）：出问题时不用再猜是"数面贵"还是"逐面扫贵"
        "timings": {
            "countMs": round(counts_ms, 1),
            "facesMs": round(faces_ms, 1),
            "scanMs": round(scan_ms, 1),
        },
    }
    # 写缓存（简单 FIFO，最多 _DIAG_CACHE_MAX 条）；只缓存完整结果
    try:
        _DIAG_CACHE[key] = result
        while len(_DIAG_CACHE) > _DIAG_CACHE_MAX:
            _DIAG_CACHE.pop(next(iter(_DIAG_CACHE)))
    except Exception:  # noqa: BLE001
        pass
    return result


def rollback(doc, names: list[str]) -> list[str]:
    """按名字倒序删掉本次建的特征（一步失败整步撤销的后半截）。

    **每一步都回读特征树校验**：旧实现只要 `EditDelete` 没抛异常就把名字记成"已删"，
    但草图这类对象在"没真正选中"时会弹「无任何一个所选的实体可被删除」并空跑，
    于是出现"报删未删"（2026-12-12 踩过两次：草图2 / 草图5 都留在了树里）。
    """
    removed: list[str] = []
    for name in reversed(names):
        feat = find_feature(doc, name)
        if feat is None:
            continue
        try:
            _clear_selection(doc)
            if not _select(feat):
                continue
            _value(doc, "EditDelete")
            _clear_selection(doc)
            if find_feature(doc, name) is None:   # 回读校验：真没了才记
                removed.append(name)
        except Exception:  # noqa: BLE001
            continue
    return removed


PROP_TYPE_TEXT = 30


PROP_TYPE_NUMBER = 3


PROP_TYPE_DOUBLE = 5


PROP_TYPE_DATE = 64


PROP_TYPE_YESNO = 11


PROP_REPLACE = 1


def custom_props_manager(doc, config: str = ""):
    """取 CustomPropertyManager。config="" 是全局（自定义），给配置名就是配置特定。"""
    return _value(doc.Extension, "CustomPropertyManager", str(config or ""))


def custom_props_list(cpm) -> list[dict[str, Any]]:
    """枚举全部属性 [{name, type, value}]。value 是**原始存储值**，永不求值。"""
    try:
        names, types, values = _byref_variant(), _byref_variant(), _byref_variant()
        cpm.GetAll(names, types, values)
    except Exception as exc:  # noqa: BLE001
        raise SwError("PROP_READ_FAILED：枚举自定义属性失败（%s）" % exc) from exc
    ns = list(names.value or ())
    ts = list(types.value or ())
    vs = list(values.value or ())
    return [
        {
            "name": str(name),
            "type": (ts[i] if i < len(ts) else None),
            "value": ("" if i >= len(vs) or vs[i] is None else str(vs[i])),
        }
        for i, name in enumerate(ns)
    ]


def custom_prop_get(cpm, name: str, use_cached: bool = False) -> dict[str, Any]:
    """读单条属性，同时拿原始值与求值结果。

    返回 {code, found, value, resolved, wasResolved, linkTo}；code 为本机实测语义：
    2=找到、1=没找到。wasResolved 不可靠（裸表达式也返 True），调用方不要拿它判求值。
    """
    name = str(name)
    errors: list[str] = []

    def _pack(code, val, res, was, link):
        code_n = int(code) if isinstance(code, (int, bool)) else None
        return {
            "code": code_n,
            "found": (code_n == 2) if code_n is not None else bool(val or res),
            "value": "" if val is None else str(val),
            "resolved": "" if res is None else str(res),
            "wasResolved": bool(was),
            "linkTo": bool(link),
        }

    try:  # ① 动态包装
        val, res, was, link = _byref_bstr(), _byref_bstr(), _byref_bool(), _byref_bool()
        code = cpm.Get6(name, bool(use_cached), val, res, was, link)
        return _pack(code, val.value, res.value, was.value, link.value)
    except Exception as exc:  # noqa: BLE001
        errors.append("dynamic=%s: %s" % (type(exc).__name__, str(exc)[:80]))

    try:  # ② gen_py 早期绑定
        raw = cpm.Get6(name, bool(use_cached), "", "", False, False)
        if isinstance(raw, (list, tuple)) and len(raw) >= 5:
            return _pack(raw[0], raw[1], raw[2], raw[3], raw[4])
        errors.append("early=返回不是 5 元组：%r" % (raw,))
    except Exception as exc:  # noqa: BLE001
        errors.append("early=%s: %s" % (type(exc).__name__, str(exc)[:80]))

    raise SwError("PROP_READ_FAILED：读属性 %s 失败（%s）" % (name, "；".join(errors)))


def custom_prop_add(cpm, name: str, value, ftype: int = PROP_TYPE_TEXT,
                    overwrite: bool = True) -> int:
    """写属性。返回 Add3 的原始码：0 成功 / 1 被拒 / 2 已存在未覆盖。"""
    try:
        code = cpm.Add3(str(name), int(ftype), value,
                        PROP_REPLACE if overwrite else 0)
    except Exception as exc:  # noqa: BLE001
        raise SwError("PROP_WRITE_FAILED：写属性 %s 异常（%s: %s）"
                      % (name, type(exc).__name__, str(exc)[:120])) from exc
    return int(code) if isinstance(code, (int, bool)) else -1


def custom_prop_delete(cpm, name: str) -> int:
    """删属性。返回 Delete2 原始码：0 删掉 / 1 不存在。"""
    try:
        code = cpm.Delete2(str(name))
    except Exception as exc:  # noqa: BLE001
        raise SwError("PROP_DELETE_FAILED：删属性 %s 异常（%s: %s）"
                      % (name, type(exc).__name__, str(exc)[:120])) from exc
    return int(code) if isinstance(code, (int, bool)) else -1
