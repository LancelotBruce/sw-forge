# -*- coding: utf-8 -*-
"""
特征工具：选择层 + 圆角 / 倒角 / 抽壳 / 阵列 / 孔 / 特征编辑。

────────────────────────────────────────────────────────────
本机 SW2024 实测事实（2026-12-07）
────────────────────────────────────────────────────────────
1. sw_com.py 里没有 Select4 / SelectByRay 选面层，一个面、一条边都
   选不中。pick 首先打通这层：法向 + 最近点选面，射线打边。
2. 圆角/倒角/抽壳/阵列/孔全依赖“先选中再调用”。没有 pick，这些
   特征工具全部不可用。
3. 只能在 front/top/right 三个基准面上画草图（sw_com.base_planes）。
   在实体面上画草图要用 ISketch.ModelToSketchTransform 做 mm→草图坐标
   换算（本机 IMathUtility 取不到矩阵，只能手算 16 double 行主序）。
4. FeatureFillet3 的 Options 必须传 2，传 0/1 返回空。
   InsertFeatureChamfer 的 ChamferType 必须传 1，传 0 长特征但不切材料。
   IModelDoc2.InsertFeatureShell(Thickness, Outward) 不是 FeatureManager 方法。
5. 圆角/倒角/抽壳作用于已选边/面，必须先用 pick 把对象选上。
   所以 pick 是 op1，其余全依赖 pick 选好的选择集。

状态：op 清单以文件末尾 OPS 为准；feat_edit 已升级为统一特征编辑入口（2026-12-21）。
"""

import base64
import hashlib
import math
import os
import re
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.append(_HERE)

import sw_com
import spatial
from sw_forge_runtime import _sw, _target_doc, _need, _abs_path, log

try:  # T30：筋材料侧预检要用 core 的射线采样（同仓 core/py 在 sys.path 上）
    import sw_feature as _sw_feature
except Exception:  # noqa: BLE001
    _sw_feature = None

MM = 0.001  # 米→毫米换算（SW 内部用米）

# TypeWanted 枚举（IModelDocExtension.SelectByRay）
TYPEWANT_EDGE = 1
TYPEWANT_FACE = 2

_RAY_CONVENTION = (
    "origin_mm 是射线起点，direction_mm 是射线从起点出发的前进方向（单位向量，"
    "不是面法线，也不是指向面的反方向）；起点落在边上时请朝实体/目标边一侧发射，"
    "命中对侧或重复时尝试把 direction_mm 取反，或改用 edge_index 直接选边。"
)


# ------------------------------------------------------------ 辅助：选择

def _null_dispatch():
    """VT_DISPATCH 的空 VARIANT（配方收敛到 sw_com.empty_dispatch，别本地另建）。"""
    return sw_com.empty_dispatch()


def _select_face(face, append=False):
    """选中一张面。append=True 追加到当前选择集（拔模这类多面特征要用）。

    优先 Select4(append, 空 DISPATCH)，失败退回 Select2(append, 0)。
    注意 2026-12-10 前的实现把 append 写死成 False，多面选择会被逐次覆盖。
    """
    try:
        return bool(face.Select4(bool(append), _null_dispatch()))
    except Exception:  # noqa: BLE001
        try:
            return bool(face.Select2(bool(append), 0))
        except Exception:  # noqa: BLE001
            return False


def _select_edge_append(edge, append=False):
    """选中一条边；append=True 追加到现有选择集（多边圆角/倒角按索引选边用）。"""
    try:
        return bool(edge.Select4(bool(append), _null_dispatch()))
    except Exception:  # noqa: BLE001
        try:
            return bool(edge.Select2(bool(append), 0))
        except Exception:  # noqa: BLE001
            return False


def _select_edge(edge):
    """选中一条边。边对象通常也有 Select2/Select4。"""
    return _select_edge_append(edge, append=False)


def _clear_selection(doc):
    """清空当前选择集（IModelDocExtension.ClearSelection2? 无现成，逐个取消）。"""
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass


def _body_faces(doc, include_surfaces=False):
    """枚举活动文档的实体面；include_surfaces=True 时连曲面体的面一起枚举。"""
    faces = []
    bodies = []
    try:
        bodies.extend(sw_com._value(doc, "GetBodies2", 0, True) or [])
        if include_surfaces:
            bodies.extend(sw_com._value(doc, "GetBodies2", 1, True) or [])
    except Exception as exc:  # noqa: BLE001
        log("GetBodies2 失败: %s" % exc)
        return faces
    if not bodies:
        return faces
    for body in bodies:
        try:
            body_faces = sw_com._value(body, "GetFaces") or []
        except Exception:  # noqa: BLE001
            continue
        for face in body_faces:
            try:
                box = list(sw_com._value(face, "GetBox") or [])
                center = [(box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2]
                area = sw_com._value(face, "GetArea")
                try:
                    normal = list(sw_com._value(face, "Normal") or [0, 0, 1])
                except Exception:  # noqa: BLE001
                    normal = [0, 0, 1]
                faces.append({
                    "face": face,
                    "box_mm": [v / MM for v in box],
                    "center_mm": [v / MM for v in center],
                    "area_mm2": area / (MM * MM),
                    "normal": normal,
                })
            except Exception:  # noqa: BLE001
                continue
    return faces


# ------------------------------------------------------------ 辅助：模型空间点探针

PROBE_DEFAULT_TOL_MM = 0.5
PROBE_KINDS = ("auto", "face", "edge", "vertex")
PROBE_KIND_ALIASES = {
    "": "auto", "auto": "auto", "all": "auto", "any": "auto",
    "face": "face", "faces": "face", "surface": "face", "surfaces": "face",
    "edge": "edge", "edges": "edge",
    "vertex": "vertex", "vertices": "vertex", "point": "vertex", "points": "vertex",
}
PROBE_KIND_ORDER = {"vertex": 0, "edge": 1, "face": 2}
PROBE_SURFACE_LABELS = {
    "plane": "平面",
    "cylinder": "圆柱面",
    "cone": "圆锥面",
    "sphere": "球面",
    "torus": "环面",
    "freeform": "自由曲面",
}
PROBE_CURVE_LABELS = {"line": "直线", "circle": "圆/圆弧", "other": "其他曲线"}


def _parse_point_mm(value, name="point_mm"):
    """校验并返回模型空间点 [x,y,z]（mm）。"""
    if not isinstance(value, (list, tuple)) or len(value) < 3:
        raise sw_com.SwError("BAD_REQUEST：%s 必须是模型空间 [x,y,z]（mm）" % name)
    try:
        return [float(value[0]), float(value[1]), float(value[2])]
    except Exception:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s 必须是三个数字（mm）" % name)


def _round_pt(pt, digits=4):
    return [round(float(v), digits) for v in pt[:3]]


def _dist3_mm(a, b):
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)))


def _closest_point_mm(entity, point_mm):
    """实体上离 point_mm 最近的点（mm）；COM 读不到返回 None。"""
    try:
        raw = sw_com._value(entity, "GetClosestPointOn",
                            float(point_mm[0]) * MM,
                            float(point_mm[1]) * MM,
                            float(point_mm[2]) * MM)
    except Exception:  # noqa: BLE001
        return None
    if raw is None:
        return None
    try:
        got = sw_com._xyz_mm(raw)
        return [float(got[0]), float(got[1]), float(got[2])]
    except Exception:  # noqa: BLE001
        return None


def _point_box_dist_mm(pt, box_mm):
    """点到包围盒的最近距离（mm），用于大模型的面预剪枝。"""
    if not box_mm or len(box_mm) < 6:
        return 0.0
    d2 = 0.0
    for i, lo, hi in ((0, box_mm[0], box_mm[3]), (1, box_mm[1], box_mm[4]), (2, box_mm[2], box_mm[5])):
        v = float(pt[i])
        if v < lo:
            d2 += (lo - v) ** 2
        elif v > hi:
            d2 += (v - hi) ** 2
    return math.sqrt(d2)


def _face_surface(face):
    """(surface对象, 类型名, Identity)。平面/圆柱/圆锥/球/环/自由曲面。"""
    surf = None
    try:
        surf = sw_com._value(face, "GetSurface")
    except Exception:  # noqa: BLE001
        surf = None
    kind = "freeform"
    ident = None
    if surf is not None:
        for flag, label in (
            ("IsPlane", "plane"),
            ("IsCylinder", "cylinder"),
            ("IsCone", "cone"),
            ("IsSphere", "sphere"),
            ("IsTorus", "torus"),
        ):
            try:
                if bool(sw_com._value(surf, flag)):
                    kind = label
                    break
            except Exception:  # noqa: BLE001
                continue
        try:
            ident = int(sw_com._value(surf, "Identity"))
        except Exception:  # noqa: BLE001
            ident = None
        if kind == "freeform" and ident is not None:
            kind = {
                4001: "plane", 4002: "cylinder", 4003: "cone",
                4004: "sphere", 4005: "torus", 4006: "freeform",
            }.get(ident, "freeform")
    return surf, kind, ident


def _surface_geom_mm(surf, kind):
    """曲面的轴/半径等可读几何（mm）；读不到就不写，不编造。"""
    out = {}
    if surf is None:
        return out
    try:
        if kind == "cylinder":
            p = [float(v) for v in sw_com._value(surf, "CylinderParams")]
            if len(p) >= 7:
                out["axis_origin_mm"] = _round_pt([p[0] / MM, p[1] / MM, p[2] / MM])
                out["axis_dir"] = [round(v, 6) for v in p[3:6]]
                out["radius_mm"] = round(p[6] / MM, 4)
                out["diameter_mm"] = round(p[6] / MM * 2.0, 4)
        elif kind == "cone":
            p = [float(v) for v in sw_com._value(surf, "ConeParams")]
            if len(p) >= 8:
                out["axis_origin_mm"] = _round_pt([p[0] / MM, p[1] / MM, p[2] / MM])
                out["axis_dir"] = [round(v, 6) for v in p[3:6]]
                out["radius_mm"] = round(p[6] / MM, 4)
                out["half_angle_deg"] = round(math.degrees(p[7]), 4)
        elif kind == "sphere":
            p = [float(v) for v in sw_com._value(surf, "SphereParams")]
            if len(p) == 4:
                out["shape_center_mm"] = _round_pt([p[0] / MM, p[1] / MM, p[2] / MM])
                out["radius_mm"] = round(p[3] / MM, 4)
                out["diameter_mm"] = round(p[3] / MM * 2.0, 4)
        elif kind == "torus":
            p = [float(v) for v in sw_com._value(surf, "TorusParams")]
            if len(p) >= 8:
                out["shape_center_mm"] = _round_pt([p[0] / MM, p[1] / MM, p[2] / MM])
                out["axis_dir"] = [round(v, 6) for v in p[3:6]]
                out["major_radius_mm"] = round(p[6] / MM, 4)
                out["minor_radius_mm"] = round(p[7] / MM, 4)
    except Exception:  # noqa: BLE001
        return out
    return out


def _face_normal(face, surf=None, kind=None):
    """面法向（只对平面有意义）；读不到返回 None。"""
    if kind is not None and kind != "plane":
        return None
    try:
        n = [float(v) for v in sw_com._value(face, "Normal")][:3]
        if len(n) == 3 and any(abs(v) > 1e-12 for v in n):
            return [round(v, 6) for v in n]
    except Exception:  # noqa: BLE001
        pass
    try:
        pc = sw_com._face_plane(face)
        if pc:
            n = [float(v) for v in pc[0]][:3]
            if len(n) == 3:
                return [round(v, 6) for v in n]
    except Exception:  # noqa: BLE001
        pass
    return None


def _feature_meta(feat):
    """特征对象 → {name, type}；空对象返回 None。"""
    if feat is None:
        return None
    name, kind = "", ""
    try:
        name = str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        name = ""
    try:
        kind = str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        try:
            kind = str(sw_com._value(feat, "Type") or "")
        except Exception:  # noqa: BLE001
            kind = ""
    if not name and not kind:
        return None
    return {"name": name, "type": kind}


def _edge_adjacent_faces(edge):
    faces = []
    try:
        coedges = sw_com._value(edge, "GetCoEdges") or []
    except Exception:  # noqa: BLE001
        coedges = []
    if not isinstance(coedges, (list, tuple)):
        coedges = [coedges]
    for co in coedges:
        try:
            loop = sw_com._value(co, "GetLoop")
            face = sw_com._value(loop, "GetFace") if loop is not None else None
        except Exception:  # noqa: BLE001
            face = None
        if face is not None:
            faces.append(face)
    return faces


def _entity_features(entity, kind):
    """实体所在特征（面→GetFeature；边/顶点→经相邻面回溯），去重。"""
    raw = []
    if kind == "face":
        try:
            raw.append(sw_com._value(entity, "GetFeature"))
        except Exception:  # noqa: BLE001
            pass
    elif kind == "edge":
        for face in _edge_adjacent_faces(entity):
            try:
                raw.append(sw_com._value(face, "GetFeature"))
            except Exception:  # noqa: BLE001
                continue
    elif kind == "vertex":
        try:
            edges = sw_com._value(entity, "GetEdges") or []
        except Exception:  # noqa: BLE001
            edges = []
        for edge in list(edges)[:4]:
            for face in _edge_adjacent_faces(edge):
                try:
                    raw.append(sw_com._value(face, "GetFeature"))
                except Exception:  # noqa: BLE001
                    continue
    out, seen = [], set()
    for feat in raw:
        meta = _feature_meta(feat)
        if not meta:
            continue
        key = (meta.get("name"), meta.get("type"))
        if key in seen:
            continue
        seen.add(key)
        out.append(meta)
    return out


def _edge_endpoints_mm(edge):
    try:
        v1 = sw_com._value(edge, "GetStartVertex")
        v2 = sw_com._value(edge, "GetEndVertex")
        if v1 is None or v2 is None:
            return None, None
        a = sw_com._xyz_mm(sw_com._value(v1, "GetPoint"))
        b = sw_com._xyz_mm(sw_com._value(v2, "GetPoint"))
        if a is None or b is None:
            return None, None
        return list(a), list(b)
    except Exception:  # noqa: BLE001
        return None, None


def _edge_eval_mid_mm(edge):
    """按曲线参数区间中点取真实边中点（mm）。

    圆弧/样条边的 mid 必须落在曲线上，不能取两端点连线中点（弦中点会落到弧内侧，
    2026-12-29 五角星框_v2 实测偏差约 0.09~0.10 mm）。读不到曲线参数时返回 None，
    调用方再退回端点平均。
    直线边不在此取点：SW2025 实测直线 ICurve::Evaluate2 的入参与
    GetCurveParams3 的 UMin/UMax 并不同口径，算出的点会落到线段外（v2 上出现
    z=2.8 而边端点是 1.8/0.2）；直线段中点直接由两端点平均即可。
    """
    try:
        cpd = sw_com._value(edge, "GetCurveParams3")
        if cpd is None:
            return None
        lo = float(sw_com._value(cpd, "UMinValue"))
        hi = float(sw_com._value(cpd, "UMaxValue"))
        if not (math.isfinite(lo) and math.isfinite(hi)):
            return None
        curve = sw_com._value(edge, "GetCurve")
        if curve is None:
            return None
        if bool(sw_com._value(curve, "IsLine")):
            return None
        raw = sw_com._value(curve, "Evaluate2", (lo + hi) / 2.0, 0)
        if raw is None:
            return None
        vals = list(raw)
        if len(vals) < 3:
            return None
        pt = [float(vals[0]) / MM, float(vals[1]) / MM, float(vals[2]) / MM]
        if not all(math.isfinite(v) for v in pt):
            return None
        return pt
    except Exception:  # noqa: BLE001
        return None


def _edge_length_mm(edge):
    """边长度（mm）：优先曲线参数区间积分，退化为两端直线距离。"""
    try:
        cpd = sw_com._value(edge, "GetCurveParams3")
        if cpd is not None:
            lo = float(sw_com._value(cpd, "UMinValue"))
            hi = float(sw_com._value(cpd, "UMaxValue"))
            curve = sw_com._value(edge, "GetCurve")
            if curve is not None:
                val = sw_com._value(curve, "GetLength", lo, hi)
                if val is not None:
                    return round(abs(float(val)) / MM, 4)
    except Exception:  # noqa: BLE001
        pass
    span = _edge_span_mm(edge)
    if span:
        return float(span["len_mm"])
    a, b = _edge_endpoints_mm(edge)
    if a is not None and b is not None:
        return round(_dist3_mm(a, b), 4)
    return None


def _edge_curve_meta(edge):
    """边曲线类型 + 圆/弧半径中心（读不到就给 None，不编造）。"""
    curve_type = "other"
    try:
        curve = sw_com._value(edge, "GetCurve")
        if curve is not None:
            if bool(sw_com._value(curve, "IsLine")):
                curve_type = "line"
            elif bool(sw_com._value(curve, "IsCircle")):
                curve_type = "circle"
    except Exception:  # noqa: BLE001
        pass
    out = {"curve_type": curve_type}
    circ = sw_com._curve_circle_mm(edge)
    if circ:
        if circ.get("radiusMm") is not None:
            out["radius_mm"] = round(float(circ["radiusMm"]), 4)
            out["diameter_mm"] = round(float(circ["radiusMm"]) * 2.0, 4)
        if circ.get("centerMm") is not None:
            out["center_mm"] = _round_pt(circ["centerMm"])
    return out


def _probe_bodies(doc):
    """探针枚举的实体：优先可见实体，退化全部实体。"""
    bodies = []
    try:
        bodies = list(sw_com._value(doc, "GetBodies2", 0, True) or [])
    except Exception:  # noqa: BLE001
        bodies = []
    if not bodies:
        try:
            bodies = list(sw_com._value(doc, "GetBodies2", -1, False) or [])
        except Exception:  # noqa: BLE001
            bodies = []
    return bodies


def _keep_top(items, item, limit):
    items.append(item)
    items.sort(key=lambda x: x.get("_dist", 1e18))
    if len(items) > limit:
        del items[limit:]


def _enrich_face_info(face, info):
    box = None
    try:
        box = list(sw_com._value(face, "GetBox") or [])
    except Exception:  # noqa: BLE001
        box = None
    if len(box) >= 6:
        box_mm = [float(v) / MM for v in box[:6]]
        info["box_mm"] = [round(v, 3) for v in box_mm]
        info["center_mm"] = _round_pt([
            (box_mm[0] + box_mm[3]) / 2.0,
            (box_mm[1] + box_mm[4]) / 2.0,
            (box_mm[2] + box_mm[5]) / 2.0,
        ])
    try:
        area = float(sw_com._value(face, "GetArea")) * 1e6
        info["area_mm2"] = round(area, 3)
    except Exception:  # noqa: BLE001
        pass
    surf, kind, ident = _face_surface(face)
    info["surface_type"] = kind
    if ident is not None:
        info["surface_identity"] = ident
    if kind == "plane":
        normal = _face_normal(face, surf, kind)
        if normal:
            info["normal"] = normal
    else:
        info.update(_surface_geom_mm(surf, kind))
    feats = _entity_features(face, "face")
    if feats:
        info["feature"] = feats[0]
        info["features"] = feats


def _probe_faces(bodies, point_mm, limit=6):
    items = []
    total = 0
    for body in bodies:
        try:
            faces = sw_com._value(body, "GetFaces") or []
        except Exception:  # noqa: BLE001
            continue
        for face in faces:
            total += 1
            box_mm = None
            try:
                raw_box = list(sw_com._value(face, "GetBox") or [])
                if len(raw_box) >= 6:
                    box_mm = [float(v) / MM for v in raw_box[:6]]
            except Exception:  # noqa: BLE001
                box_mm = None
            if box_mm is not None and len(items) >= limit:
                if _point_box_dist_mm(point_mm, box_mm) > items[-1]["_dist"] + 1e-4:
                    continue
            cp = _closest_point_mm(face, point_mm)
            approx = False
            if cp is None:
                plane = sw_com._face_plane(face)
                if plane:
                    n, p0, _area = plane
                    pt_m = [float(v) * MM for v in point_mm[:3]]
                    d = sum((pt_m[i] - p0[i]) * n[i] for i in range(3))
                    cp = [(pt_m[i] - d * n[i]) / MM for i in range(3)]
                elif box_mm is not None:
                    cp = [
                        min(max(point_mm[i], box_mm[i]), box_mm[i + 3])
                        for i in range(3)
                    ]
                    approx = True
                else:
                    continue
            dist = _dist3_mm(cp, point_mm)
            info = {
                "_obj": face,
                "_dist": dist,
                "kind": "face",
                "distance_mm": round(dist, 4),
                "closest_point_mm": _round_pt(cp),
            }
            if approx:
                info["approx"] = True
            if box_mm is not None:
                info["_box_mm"] = box_mm
            _keep_top(items, info, limit)
    for info in items:
        _enrich_face_info(info["_obj"], info)
    return items, total


def _enrich_edge_info(edge, info):
    length = _edge_length_mm(edge)
    if length is not None:
        info["length_mm"] = length
    info.update(_edge_curve_meta(edge))
    a, b = _edge_endpoints_mm(edge)
    if a is not None and b is not None:
        info["start_mm"] = _round_pt(a)
        info["end_mm"] = _round_pt(b)
    mid = _edge_eval_mid_mm(edge)
    if mid is None and a is not None and b is not None:
        mid = [(a[i] + b[i]) / 2.0 for i in range(3)]
    if mid is not None:
        info["mid_mm"] = _round_pt(mid, 4)
    feats = _entity_features(edge, "edge")
    if feats:
        info["feature"] = feats[0]
        info["features"] = feats


def _probe_edges(bodies, point_mm, limit=4):
    items = []
    total = 0
    for body in bodies:
        try:
            edges = sw_com._value(body, "GetEdges") or []
        except Exception:  # noqa: BLE001
            continue
        for edge in edges:
            total += 1
            cp = _closest_point_mm(edge, point_mm)
            if cp is None:
                continue
            dist = _dist3_mm(cp, point_mm)
            info = {
                "_obj": edge,
                "_dist": dist,
                "kind": "edge",
                "distance_mm": round(dist, 4),
                "closest_point_mm": _round_pt(cp),
            }
            _keep_top(items, info, limit)
    for info in items:
        _enrich_edge_info(info["_obj"], info)
    return items, total


def _enrich_vertex_info(vertex, info):
    feats = _entity_features(vertex, "vertex")
    if feats:
        info["feature"] = feats[0]
        info["features"] = feats


def _probe_vertices(bodies, point_mm, limit=4):
    items = []
    total = 0
    for body in bodies:
        try:
            vertices = sw_com._value(body, "GetVertices") or []
        except Exception:  # noqa: BLE001
            continue
        for vertex in vertices:
            total += 1
            try:
                raw_p = sw_com._value(vertex, "GetPoint")
                if raw_p is None:
                    continue
                p = list(sw_com._xyz_mm(raw_p))
            except Exception:  # noqa: BLE001
                continue
            dist = _dist3_mm(p, point_mm)
            info = {
                "_obj": vertex,
                "_dist": dist,
                "kind": "vertex",
                "distance_mm": round(dist, 4),
                "point_mm": _round_pt(p),
                "closest_point_mm": _round_pt(p),
            }
            _keep_top(items, info, limit)
    for info in items:
        _enrich_vertex_info(info["_obj"], info)
    return items, total


def _public_entity(info):
    if not info:
        return None
    return {k: v for k, v in info.items() if not str(k).startswith("_")}


def _probe_collect(doc, point_mm, bodies=None):
    if bodies is None:
        bodies = _probe_bodies(doc)
    faces, nf = _probe_faces(bodies, point_mm)
    edges, ne = _probe_edges(bodies, point_mm)
    vertices, nv = _probe_vertices(bodies, point_mm)
    return {
        "faces": faces, "edges": edges, "vertices": vertices,
        "counts": {"faces": nf, "edges": ne, "vertices": nv},
    }


def _candidate_brief(c):
    bits = []
    surf = c.get("surface_type")
    if surf:
        bits.append(PROBE_SURFACE_LABELS.get(surf, surf))
    ctype = c.get("curve_type")
    if ctype:
        bits.append(PROBE_CURVE_LABELS.get(ctype, ctype))
    if c.get("area_mm2") is not None:
        bits.append("面积 %.2f mm²" % float(c["area_mm2"]))
    if c.get("length_mm") is not None:
        bits.append("长 %.2f mm" % float(c["length_mm"]))
    if c.get("normal"):
        bits.append("法向 (%s)" % ", ".join("%g" % v for v in c["normal"][:3]))
    feat = c.get("feature")
    if isinstance(feat, dict) and feat.get("name"):
        bits.append("特征 %s" % feat["name"])
    return "距 %.3f mm%s" % (float(c.get("distance_mm") or 0.0),
                            ("（%s）" % "，".join(bits)) if bits else "")


def _face_measure(doc, face_info, point_mm):
    """(最近点 mm, 距离 mm, 是否近似)。点不在面上时最近点取面/包围盒近似。"""
    face = face_info["face"]
    cp = _closest_point_mm(face, point_mm)
    approx = False
    if cp is None:
        plane = sw_com._face_plane(face)
        if plane:
            n, p0, _area = plane
            pt_m = [float(v) * MM for v in point_mm[:3]]
            d = sum((pt_m[i] - p0[i]) * n[i] for i in range(3))
            cp = [(pt_m[i] - d * n[i]) / MM for i in range(3)]
        else:
            box = face_info.get("box_mm")
            if box:
                cp = [min(max(point_mm[i], box[i]), box[i + 3]) for i in range(3)]
                approx = True
            else:
                c = face_info.get("center_mm")
                cp = list(c) if c is not None else None
                approx = True
    if cp is None:
        return None, float("inf"), True
    return cp, _dist3_mm(cp, point_mm), approx


def _face_point_candidates(doc, point_mm, normal=None, tolerance_mm=None, limit=6,
                           include_surfaces=False):
    """点附近的候选面：按离散面最近距离排序（不再只看面中心距离）。"""
    faces = _body_faces(doc, include_surfaces=include_surfaces)
    if not faces:
        return []
    cands = []
    for f in faces:
        if normal is not None:
            fn = f["normal"]
            dot = abs(fn[0] * normal[0] + fn[1] * normal[1] + fn[2] * normal[2])
            if dot < 0.98:
                continue
        cp, dist, approx = _face_measure(doc, f, point_mm)
        if cp is None:
            continue
        item = dict(f)
        item["_dist"] = dist
        item["distance_mm"] = round(dist, 4)
        item["closest_point_mm"] = _round_pt(cp)
        if approx:
            item["approx"] = True
        cands.append(item)
    cands.sort(key=lambda c: (c["_dist"], -float(c.get("area_mm2") or 0.0)))
    top = cands[:limit] if limit else cands
    for item in top:
        surf, kind, ident = _face_surface(item["face"])
        item["surface_type"] = kind
        if ident is not None:
            item["surface_identity"] = ident
        feats = _entity_features(item["face"], "face")
        if feats:
            item["feature"] = feats[0]
            item["features"] = feats
    return top


def _public_candidate(c):
    """feat_pick 的候选面回包（去掉 COM 对象/内部键，保留关键几何）。"""
    out = {}
    for key in ("distance_mm", "closest_point_mm", "surface_type", "area_mm2",
                "normal", "center_mm", "box_mm", "feature", "approx"):
        if c.get(key) is not None:
            out[key] = c[key]
    return out


def _find_face(doc, point_mm=None, normal=None, tolerance_mm=None,
               include_surfaces=False):
    """按法向 + 点与面的关系选面。point_mm/normal 均为模型空间 mm。

    2026-12-25 T31：给了 point_mm 时不再按“面中心到点的距离”排序，而是用
    IFace2.GetClosestPointOn 求点到面的最近距离/最近点；点必须落在面内或
    距面 ≤ tolerance_mm（默认 0.5 mm）。找不到时报最近候选，便于纠正坐标。
    只给 normal 的旧路径保持不变（仍按法向点积、同向里取点积最大）。
    """
    faces = _body_faces(doc, include_surfaces=include_surfaces)
    if not faces:
        return None, "NO_FACE：活动文档里没有可枚举的面"

    if normal is None and point_mm is None:
        return None, "BAD_REQUEST：必须给 point 或 normal 之一"

    if point_mm is None:
        scored = []
        for f in faces:
            fn = f["normal"]
            dot = abs(fn[0] * normal[0] + fn[1] * normal[1] + fn[2] * normal[2])
            if dot < 0.98:
                continue
            scored.append((dot, f))
        if not scored:
            return None, "NO_FACE：没有面的法向与给定法向一致（点积 > 0.98）"
        scored.sort(key=lambda t: t[0], reverse=True)
        return scored[0][1], None

    try:
        pt = _parse_point_mm(point_mm)
    except sw_com.SwError as exc:
        return None, str(exc)
    tol = PROBE_DEFAULT_TOL_MM if tolerance_mm is None else float(tolerance_mm)
    if tol < 0:
        return None, "BAD_REQUEST：tolerance_mm 不能为负"

    cands = _face_point_candidates(doc, pt, normal=normal, limit=8,
                                   include_surfaces=include_surfaces)
    if not cands:
        if normal is not None:
            return None, "NO_FACE：没有面的法向与给定法向一致（点积 > 0.98）"
        return None, "NO_FACE：活动文档里没有可枚举的面"

    inside = [c for c in cands if c["_dist"] <= tol + 1e-6]
    if not inside:
        hint = "；".join("%s %s" % (PROBE_SURFACE_LABELS.get(c.get("surface_type"), c.get("surface_type") or "面"),
                                    _candidate_brief(c)) for c in cands[:3])
        return None, (
            "NO_FACE_AT_POINT：点 (%s) 在容差 %.3f mm 内没有面。最近候选：%s。"
            "可用 sw_feat_probe 查看该点周围实体，或检查坐标/加大 tolerance_mm。"
            % (", ".join("%.3f" % v for v in pt), tol, hint)
        )

    best = inside[0]
    info = dict(best)
    info["face"] = best["face"]
    info["in_tolerance"] = True
    info["candidates"] = [_public_candidate(c) for c in cands[:3]]
    return info, None


def _to_sketch_space(pt_mm, mat):
    """把模型空间 [x,y,z] mm 换成草图空间 mm。

    ISketch.ModelToSketchTransform.ArrayData 返回 16 double，行主序行向量：
      [r00 r01 r02 r03  r10 r11 r12 r13  r20 r21 r22 r23  r30 r31 r32 r33]
    换算：sketch_pt = model_pt (作为行向量) × mat，再把结果 / MM（矩阵本身用米）。
    """
    data = list(mat.ArrayData) if mat else [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    mx = [data[i * 4:(i * 4) + 4] for i in range(4)]
    x, y, z = [v / MM for v in pt_mm]
    sx = x * mx[0][0] + y * mx[1][0] + z * mx[2][0] + mx[3][0]
    sy = x * mx[0][1] + y * mx[1][1] + z * mx[2][1] + mx[3][1]
    sz = x * mx[0][2] + y * mx[1][2] + z * mx[2][2] + mx[3][2]
    return [sx, sy, sz]


def _edge_span_mm(edge):
    """边的真实中点与端点弦长（mm）。闭合边（圆）没有端点顶点，返回 None。

    中点优先走曲线参数 Evaluate2（圆弧取弧上点），读不到才退回端点平均。
    """
    try:
        a = list(sw_com._value(sw_com._value(edge, "GetStartVertex"), "GetPoint") or [])
        b = list(sw_com._value(sw_com._value(edge, "GetEndVertex"), "GetPoint") or [])
    except Exception:  # noqa: BLE001
        return None
    if len(a) < 3 or len(b) < 3:
        return None
    a = [float(v) / MM for v in a[:3]]
    b = [float(v) / MM for v in b[:3]]
    mid = _edge_eval_mid_mm(edge)
    if mid is None:
        mid = [(a[i] + b[i]) / 2.0 for i in range(3)]
    return {
        "mid_mm": [round(v, 4) for v in mid],
        "len_mm": round(sum((b[i] - a[i]) ** 2 for i in range(3)) ** 0.5, 2),
    }


def _edge_ray_tolerance(spec, default=0.3, top=None):
    """解析一条选边射线的容差（mm）。

    优先级：edges[i].ray_radius_mm / tolerance_mm / 旧字段 radius_mm
            → 顶层显式 ray_radius_mm / tolerance_mm（top）→ default。
    圆角顶层 radius_mm 是成品圆角半径，**绝不能**继承成选边射线容差
    （否则 R16 圆角会把 4mm 边距的外棱边一起抓进来）。
    """
    def _positive(raw, label):
        try:
            val = float(raw)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：%s 必须是正数（mm），收到 %r" % (label, raw))
        if not math.isfinite(val) or val <= 0:
            raise sw_com.SwError("BAD_REQUEST：%s 必须 > 0（mm），收到 %r" % (label, raw))
        return val

    if isinstance(spec, dict):
        for key in ("ray_radius_mm", "tolerance_mm", "radius_mm"):
            if spec.get(key) is not None:
                return _positive(spec.get(key), "edges[].%s" % key)
    if top is not None:
        return _positive(top, "ray_radius_mm/tolerance_mm")
    return _positive(default, "default_ray_tolerance")


def _ray_top_tolerance(args, allow_radius_legacy=False, allow_tolerance=True):
    """顶层显式射线容差；只有倒角/选边才允许读旧字段 radius_mm。

    feat_pick 的顶层 tolerance_mm 属于选面容差，不能偷当射线容差，故 pick 传
    allow_tolerance=False；edges[].tolerance_mm 仍在每条射线对象里生效。
    """
    if args.get("ray_radius_mm") is not None:
        return args.get("ray_radius_mm")
    if allow_tolerance and args.get("tolerance_mm") is not None:
        return args.get("tolerance_mm")
    if allow_radius_legacy and args.get("radius_mm") is not None:
        return args.get("radius_mm")
    return None


def _modifier_kind_of_features(feats):
    """从相邻面的所属特征判断是否已倒角/圆角；返回 'fillet'/'chamfer'/None。"""
    for meta in feats or []:
        text = " ".join(str(meta.get(k) or "") for k in ("name", "type")).lower()
        if "chamfer" in text or "倒角" in text:
            return "chamfer"
        if "fillet" in text or "圆角" in text or "blend" in text:
            return "fillet"
    return None


def _existing_modifier_features(doc):
    """特征树里现有的倒角/圆角特征（名称+类型+顺序）。

    2026-12-31 壳体_v5.1 实测：追加修饰特征后边表会重建，旧 `edge_index` 可能
    指向别的边（edge83 建 C1 倒角失败，改 persistent_ref 6/6 成功）。这里只读
    特征树做提示/诊断，不阻断已有调用。
    """
    out = []
    try:
        items = sw_com.tree_items(doc)
    except Exception:  # noqa: BLE001
        try:
            items = _tree_items(doc)
        except Exception:  # noqa: BLE001
            return out
    for order, (name, kind, _feat) in enumerate(items or []):
        text = ("%s %s" % (name or "", kind or "")).lower()
        mod = None
        if "chamfer" in text or "倒角" in text:
            mod = "chamfer"
        elif "fillet" in text or "圆角" in text or "blend" in text:
            mod = "fillet"
        if mod:
            out.append({"name": str(name or ""), "type": str(kind or ""),
                        "kind": mod, "order": order})
    return out


def _index_stability_warning(edge_selections, existing_mods, noun):
    """索引模式 + 已有修饰特征时的选边稳定性提示（不阻断）。"""
    if not existing_mods:
        return None
    if not any(it.get("mode") == "index" for it in (edge_selections or [])):
        return None
    labels = ["%s(%s)" % (m.get("name") or "?", m.get("kind") or "?")
              for m in existing_mods[:6]]
    extra = " 等 %d 个" % len(existing_mods) if len(existing_mods) > 6 else ""
    return ("特征树已有修饰特征 %s%s：追加倒角/圆角后边表会重建，edge_index 可能漂移"
            "（壳体_v5.1 实测旧索引选边失败）。本次按索引选中了边，建议先 feat_pick/"
            "list_edges 按 mid_mm/len_mm 核对，再改用 persistent_ref 建%s。"
            % ("、".join(labels), extra, noun))


def _edge_adjacent_face_details(edge, mid_mm=None):
    """命中边两侧面的轻量身份：面型/父特征/中心；失败诊断用，读不到不阻断。

    mid_mm 给出时额外计算 maxCornerDistMm（边中点 → 该面包围盒最远角点），
    作为圆角/倒角尺寸能否落在该邻面内的保守上界，供写前合理性告警。
    """
    try:
        faces = list(sw_com._value(edge, "GetTwoAdjacentFaces2") or [])
    except Exception:  # noqa: BLE001
        return []
    out = []
    for idx, face in enumerate(faces[:2]):
        try:
            _, kind, ident = _face_surface(face)
        except Exception:  # noqa: BLE001
            kind, ident = "unknown", None
        item = {"faceSlot": idx + 1, "surfaceType": kind}
        if ident is not None:
            item["surfaceIdentity"] = ident
        try:
            box = [float(v) for v in (sw_com._value(face, "GetBox") or [])]
            if len(box) >= 6:
                item["center_mm"] = [round((box[i] + box[i + 3]) / 2.0 / MM, 2)
                                     for i in range(3)]
                if mid_mm is not None and len(mid_mm) >= 3:
                    lo = [box[i] / MM for i in range(3)]
                    hi = [box[i + 3] / MM for i in range(3)]
                    far = 0.0
                    for cx in (lo[0], hi[0]):
                        for cy in (lo[1], hi[1]):
                            for cz in (lo[2], hi[2]):
                                d = math.sqrt((cx - mid_mm[0]) ** 2
                                              + (cy - mid_mm[1]) ** 2
                                              + (cz - mid_mm[2]) ** 2)
                                if d > far:
                                    far = d
                    item["maxCornerDistMm"] = round(far, 2)
        except Exception:  # noqa: BLE001
            pass
        feats = []
        try:
            feats = _entity_features(face, "face") or []
        except Exception:  # noqa: BLE001
            feats = []
        if feats:
            item["features"] = ["%s(%s)" % (m.get("name") or "", m.get("type") or "")
                                for m in feats[:4]]
        mod = _modifier_kind_of_features(feats)
        if mod is None and kind == "torus":
            mod = "fillet"
        if mod:
            item["modifierKind"] = mod
        out.append(item)
    return out


def _edge_adjacent_surface_types(edge):
    """命中边两侧面的曲面类型；读不到就返回空列表，不阻断选边。"""
    kinds = []
    for face in _edge_adjacent_face_details(edge):
        kind = face.get("surfaceType")
        if kind and kind not in kinds:
            kinds.append(kind)
    return kinds


def _edge_pick_info(edge, origin_mm=None, edge_index=None, with_adjacency=False):
    """单条命中边的身份信息：优先端点中点/长度，失败时用最近点兜底。

    额外带 curve_type（line/circle/other）与直边方向 direction_mm，供调用方
    在 edges[] 里用长度/类型/邻面约束识别"打偏到另一条边"（T24 现场 y=100
    射线误命中长 65mm 相贯线，结果生成了 +742 mm³ 的错误圆角）。
    """
    span = _edge_span_mm(edge)
    out = dict(span) if span else {"mid_mm": None, "len_mm": None}
    mid = _edge_eval_mid_mm(edge)
    if mid is not None:
        out["mid_mm"] = [round(v, 4) for v in mid]
    lm = _edge_length_mm(edge)
    if lm is not None:
        out["len_mm"] = round(float(lm), 4)
    meta = _edge_curve_meta(edge)
    curve_type = meta.get("curve_type") or "other"
    out["curve_type"] = curve_type
    for key in ("radius_mm", "diameter_mm", "center_mm"):
        if meta.get(key) is not None:
            out[key] = meta[key]
    if curve_type == "line":
        a, b = _edge_endpoints_mm(edge)
        if a is not None and b is not None:
            vec = [b[i] - a[i] for i in range(3)]
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 1e-9:
                out["direction_mm"] = [round(v / norm, 4) for v in vec]
    if origin_mm is not None and len(origin_mm) >= 3:
        hit = _closest_point_mm(edge, origin_mm)
        if hit is not None:
            out["hit_mm"] = [round(v, 2) for v in hit]
            out["originDistMm"] = round(_dist3_mm(hit, origin_mm), 3)
    if edge_index is not None:
        out["edgeIndex"] = int(edge_index)
    if with_adjacency:
        face_details = _edge_adjacent_face_details(edge, mid_mm=mid or out.get("mid_mm"))
        kinds = []
        modifiers = []
        for face in face_details:
            kind = face.get("surfaceType")
            if kind and kind not in kinds:
                kinds.append(kind)
            mod = face.get("modifierKind")
            if mod and mod not in modifiers:
                modifiers.append(mod)
        if kinds:
            out["adjacentSurfaceTypes"] = kinds
        if face_details:
            out["adjacentFaces"] = face_details
        if modifiers:
            out["touchesExistingModifier"] = True
            out["adjacentModifierKinds"] = modifiers
            if "fillet" in modifiers:
                out["touchesExistingFillet"] = True
            if "chamfer" in modifiers:
                out["touchesExistingChamfer"] = True
        # 曲线类型 other 多为相贯线/样条边（如支管根部相贯线）；多边合并失败时
        # 要单独提示拆边。圆弧圆角面是 torus，它旁边的边界边多是既有圆角的
        # 切向边，拿来直接再倒圆角通常会被 SW 返回空（见 T24 锥形玻璃壶现场）。
        if curve_type == "other":
            out["suspectedIntersectionCurve"] = True
        if "torus" in kinds:
            out["suspectedFilletTangentEdge"] = True
    return out


def _nearby_edge_candidates(edges, origin_mm, radius_mm, limit=5):
    """按最近点距离返回射线附近候选边，便于调 origin/direction 或容差。"""
    if not origin_mm or len(origin_mm) < 3:
        return []
    rows = []
    for i, edge in enumerate(edges or []):
        hit = _closest_point_mm(edge, origin_mm)
        if hit is None:
            continue
        rows.append((_dist3_mm(hit, origin_mm), i, edge, hit))
    rows.sort(key=lambda item: item[0])
    out = []
    for dist, i, edge, hit in rows[:max(1, int(limit))]:
        info = _edge_pick_info(edge, origin_mm, edge_index=i)
        info["hit_mm"] = [round(v, 2) for v in hit]
        info["originDistMm"] = round(dist, 3)
        info["withinRay"] = dist <= float(radius_mm) + 1e-6
        out.append(info)
    return out


def _format_candidate_hint(item):
    cands = item.get("candidates") or []
    if not cands:
        return "射线%d(容差%.3fmm): 无可用候选" % (item.get("index"), item.get("rayRadiusMm"))
    c = cands[0]
    return ("射线%d(容差%.3fmm): 最近候选 edge#%s 距起点 %smm 长 %smm 最近点 %s"
            % (item.get("index"), item.get("rayRadiusMm"), c.get("edgeIndex"),
               c.get("originDistMm"), c.get("len_mm"), c.get("hit_mm")))


def _all_body_edges(doc):
    """活动文档里所有实体的边（拍平成一个列表）。射线选边 / 多边倒角共用。"""
    try:
        bodies = doc.GetBodies2(-1, False) or []
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("GET_BODIES_FAILED：%s" % exc)
    edges = []
    for body in bodies:
        try:
            edges.extend(body.GetEdges() or [])
        except Exception:  # noqa: BLE001
            continue
    return edges


def _indexed_body_edges(doc):
    """按 list_edges 的顺序拍平实体边：[{globalIndex, bodyIndex, edgeIndex, edge}]。

    globalIndex 与 `list_edges` 返回的 `edges[].index` 完全一致（都按
    `_probe_bodies` 的体顺序 + body.GetEdges 的局部顺序）。用于
    feat_fillet/feat_chamfer 的 `edge_indices` 选边，避开射线挑边。
    """
    out = []
    for bi, body in enumerate(_probe_bodies(doc)):
        try:
            edges = list(sw_com._value(body, "GetEdges") or [])
        except Exception:  # noqa: BLE001
            edges = []
        for ei, edge in enumerate(edges):
            out.append({
                "globalIndex": len(out),
                "bodyIndex": bi,
                "edgeIndex": ei,
                "edge": edge,
            })
    return out


def _edge_persist_ref_bytes(doc, edge):
    """取边的 SW 持久引用字节串（GetPersistReference3，单参数/旧双参数都试）。"""
    try:
        ext = sw_com._value(doc, "Extension")
    except Exception:  # noqa: BLE001
        ext = None
    if ext is None:
        return None
    pref = None
    try:
        pref = sw_com._value(ext, "GetPersistReference3", edge)
    except Exception:  # noqa: BLE001
        pref = None
    if not pref:
        try:
            holder = sw_com._byref_variant()
            sw_com._value(ext, "GetPersistReference3", edge, holder)
            pref = getattr(holder, "value", None)
        except Exception:  # noqa: BLE001
            pref = None
    if not pref:
        return None
    try:
        if isinstance(pref, (bytes, bytearray)):
            return bytes(pref)
        return bytes(bytearray(int(b) & 0xFF for b in list(pref)))
    except Exception:  # noqa: BLE001
        return None


def _encode_persist_ref(raw):
    if not raw:
        return None
    try:
        return base64.b64encode(bytes(raw)).decode("ascii")
    except Exception:  # noqa: BLE001
        return None


def _decode_persist_ref(value):
    """解析调用方传回的持久引用：支持 base64 / hex 字符串或字节值列表。"""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, (list, tuple)):
        try:
            return bytes(bytearray(int(v) & 0xFF for v in value))
        except Exception:  # noqa: BLE001
            pass
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("b64:"):
        text = text[4:].strip()
    if text.startswith("hex:"):
        try:
            return bytes.fromhex(text[4:].strip())
        except Exception:  # noqa: BLE001
            return None
    try:
        return base64.b64decode(text, validate=True)
    except Exception:  # noqa: BLE001
        pass
    try:
        return bytes.fromhex(text)
    except Exception:  # noqa: BLE001
        return None


def _edge_from_persist_ref(doc, raw):
    """按持久引用字节串取回边对象；失败返回 (None, 错误说明)。"""
    if not raw:
        return None, "持久引用为空或不是合法 base64/hex"
    try:
        ext = sw_com._value(doc, "Extension")
    except Exception as exc:  # noqa: BLE001
        return None, "取 Extension 失败：%s" % exc
    if ext is None:
        return None, "文档没有 Extension"
    try:
        err = sw_com._byref_int(0)
        obj = sw_com._value(ext, "GetObjectByPersistReference3", raw, err)
    except Exception as exc:  # noqa: BLE001
        return None, "GetObjectByPersistReference3 调用失败：%s" % exc
    if obj is None:
        err_val = getattr(err, "value", None)
        return None, "GetObjectByPersistReference3 返回空（err=%s）" % err_val
    return obj, None


def _edge_spec_mode(spec, idx):
    """识别 edges[i] 选边方式：index / persist / ray。"""
    if not isinstance(spec, dict):
        raise sw_com.SwError(
            "BAD_REQUEST：edges[%d] 必须是对象 "
            "{edge_index:N} / {persistent_ref:\"...\"} / {origin_mm,direction_mm}" % idx)
    has_ray = spec.get("origin_mm") is not None or spec.get("direction_mm") is not None
    has_index = any(spec.get(k) is not None for k in ("edge_index", "edgeIndex", "index"))
    has_persist = any(spec.get(k) is not None for k in (
        "persistent_ref", "persistentRef", "persist_ref", "persistRef"))
    if sum(bool(v) for v in (has_ray, has_index, has_persist)) > 1:
        raise sw_com.SwError(
            "BAD_REQUEST：edges[%d] 同时给了射线/边索引/持久引用，请只选一种方式" % idx)
    if has_index:
        return "index"
    if has_persist:
        return "persist"
    return "ray"


def _parse_edge_index(value, idx, edge_count):
    try:
        if isinstance(value, bool):
            raise ValueError("bool")
        num = int(value)
        if str(value).strip() != str(num) and not isinstance(value, int):
            # 允许 1.0 这类整数值，但拒绝 1.5 / 非数字字符串
            if float(value) != float(num):
                raise ValueError("non-int")
    except Exception:  # noqa: BLE001
        raise sw_com.SwError(
            "BAD_REQUEST：edges[%d] 的 edge_index 必须是整数，收到 %r" % (idx, value))
    if num < 0 or num >= edge_count:
        raise sw_com.SwError(
            "EDGE_INDEX_OUT_OF_RANGE：edges[%d] edge_index=%d 超出范围"
            "（活动文档共 %d 条边，索引 0..%d；先用 list_edges 查看 edges[].index）"
            % (idx, num, edge_count, max(0, edge_count - 1)))
    return num


def _ray_direction_hint(item):
    """射线命中异常时给方向口径提示（单向射线，反向/背向常命中对侧或漏选）。"""
    if item.get("mode", "ray") != "ray":
        return None
    selected = item.get("selected") or []
    cands = item.get("candidates") or []
    near = [c for c in cands if c.get("withinRay")]
    if not selected:
        if near:
            return ("起点附近有候选边但本条射线未新增边：direction_mm 是射线从 origin_mm "
                    "出发的前进方向（不是面法线），可能反了或背向目标，尝试取反 direction_mm")
        return ("射线未命中任何边：确认 origin_mm 落在目标边附近，direction_mm 为射线"
                "从 origin_mm 出发的前进方向（不是面法线）")
    near_idx = near[0].get("edgeIndex") if near else None
    hit_idxs = {s.get("edgeIndex") for s in selected if s.get("edgeIndex") is not None}
    if near_idx is not None and hit_idxs and near_idx not in hit_idxs:
        return ("最近候选 edge#%s 在容差内，但射线命中了别的边：可能 direction_mm 反向"
                "打到对侧，或射线穿过了相邻边；可把 direction_mm 取反/调小 ray_radius_mm，"
                "或改用 edge_index 直接选边" % near_idx)
    # 命中边已通过 SelectByRay 容差校验：originDistMm 是沿射线前进方向的距离，
    # 与 ray_radius_mm（射线垂距容差）不是一个口径，不能拿来判反向/打偏。
    # 有效命中一律不给方向提示（2026-12-29 实测：起点外 5mm 正常打边被误报）。
    return None


def _pick_edges_by_ray(doc, edges, origin_mm, direction_mm, radius_mm=0.5, append=False):
    """用 SelectByRay 打一条射线，返回真正被选中的边（数量 + 每条的中点和长度）。

    append=True（2026-12-16 新增）：不清空已有选择、SelectByRay 用 Append=True，
    只统计本次新增的那几条边。多条射线凑成一个多边倒角/圆角就靠这个——
    以前只能一条射线一个特征，4 条棱边＝4 个倒角，特征树里冗长且没法统一改宽度。

    2026-12-10 修：旧实现对 edges 列表里的每一条边都打一次同样的射线，再把
    SelectByRay 的 True 计数当结果——那等于"文档有多少条边"（射线命中时每次都
    True → 92，未命中时 → 0），和"命中几条边"毫无关系。表现就是同一射线时而
    0 条时而几十条。正确做法：只打一次，然后从 SelectionManager 数选中的边。

    TypeWanted=1 是 EDGE；Append=False 表示先清空选择。
    """
    ext = doc.Extension
    before = 0
    if append:
        try:
            before = int(doc.SelectionManager.GetSelectedObjectCount2(-1) or 0)
        except Exception:  # noqa: BLE001
            before = 0
    else:
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
    try:
        hit = ext.SelectByRay(
            origin_mm[0] * MM, origin_mm[1] * MM, origin_mm[2] * MM,
            direction_mm[0], direction_mm[1], direction_mm[2],
            radius_mm * MM,
            TYPEWANT_EDGE,
            bool(append),   # Append
            0,       # Mark
            0,       # Option
        )
    except Exception as exc:  # noqa: BLE001
        log("SelectByRay 失败: %s" % exc)
        return {"count": 0, "edges": [], "hit": False}
    if not hit:
        return {"count": 0, "edges": [], "hit": False}

    picked = []
    try:
        mgr = doc.SelectionManager
        total = mgr.GetSelectedObjectCount2(-1)
        for i in range(before + 1, total + 1):
            if mgr.GetSelectedObjectType3(i, -1) != 1:  # 1 = swSelEDGES
                continue
            info = None
            try:
                sel_obj = mgr.GetSelectedObject6(i, -1)
                info = _edge_pick_info(sel_obj, origin_mm, with_adjacency=True)
            except Exception:  # noqa: BLE001
                info = None
            picked.append(info or {"mid_mm": None, "len_mm": None})
        return {"count": len(picked), "edges": picked, "hit": True}
    except Exception as exc:  # noqa: BLE001
        log("读选择集失败: %s" % exc)
        return {"count": 1 if hit else 0, "edges": [], "hit": bool(hit)}


def _selected_edge_count(doc):
    """当前选择集里的对象数（SW 自己的计数，重复选同一实体不会翻倍）。

    R6（2026-12-21）：圆角/倒角按**边**算，不按射线点算——两个点打在同一条边上只会倒一条边。
    以前回执里的 edgesSelected 是"射线命中条数"（含重复），看不出被合并。
    `_edge_span_mm` 目前对这版 SW 回 None（mid/len 全空），所以拿不到边身份，
    改用 SW 选择集自己的计数做去重口径。
    """
    try:
        return int(doc.SelectionManager.GetSelectedObjectCount2(-1) or 0)
    except Exception:  # noqa: BLE001
        return None


def _edge_selection_brief(edge_selections):
    """把每条选边项的命中结果压成一行，用于阻断/失败错误说明。"""
    parts = []
    for item in edge_selections or []:
        selected = item.get("selected") or []
        mode = item.get("mode", "ray")
        if mode == "index":
            label = "边索引%s" % item.get("edgeIndex")
        elif mode == "persist":
            label = "持久引用%s" % item.get("index")
        else:
            label = "射线%s" % item.get("index")
        if not selected:
            detail = item.get("error")
            parts.append("%s未新增边%s" % (label, ("（%s）" % detail) if detail else ""))
            continue
        hits = []
        for info in selected[:3]:
            mid = info.get("mid_mm") if info.get("mid_mm") is not None else info.get("hit_mm")
            desc = "mid=%s len=%s" % (mid, info.get("len_mm"))
            kinds = info.get("adjacentSurfaceTypes") or []
            if kinds:
                desc += " 邻面=%s" % "/".join(kinds)
            mods = info.get("adjacentModifierKinds") or []
            if mods:
                desc += " 已修饰=%s" % "/".join(mods)
            if info.get("suspectedIntersectionCurve"):
                desc += " 疑相贯线"
            hits.append(desc)
        parts.append("%s新增%d条(%s)" % (label, len(selected), "；".join(hits)))
    return "；".join(parts)


def _parse_edge_expectations(specs):
    """解析 edges[] 的可选命中边约束（写前筛选，不符合就阻断）。

    每条 spec 支持：
      min_len_mm / max_len_mm：命中边长度范围（mm，容差 0.05mm）；
      expect_curve_type / curve_type：line / circle / other 或它们的列表；
      forbid_adjacent_surface_types：命中边任一邻面类型出现在此列表则拒绝
        （如 ["torus"] 拒绝既有圆角切向边）。
    """
    out = []
    for idx, spec in enumerate(specs or [], start=1):
        if not isinstance(spec, dict):
            out.append({})
            continue
        min_len = spec.get("min_len_mm")
        max_len = spec.get("max_len_mm")
        parsed_len = {}
        for key, val in (("min_len_mm", min_len), ("max_len_mm", max_len)):
            if val is None:
                parsed_len[key] = None
                continue
            try:
                num = float(val)
            except (TypeError, ValueError):
                raise sw_com.SwError(
                    "BAD_REQUEST：edges[%d].%s 必须是正数（mm），收到 %r"
                    % (idx, key, val))
            if not math.isfinite(num) or num <= 0:
                raise sw_com.SwError(
                    "BAD_REQUEST：edges[%d].%s 必须 > 0（mm），收到 %r"
                    % (idx, key, val))
            parsed_len[key] = num
        if (parsed_len["min_len_mm"] is not None
                and parsed_len["max_len_mm"] is not None
                and parsed_len["min_len_mm"] > parsed_len["max_len_mm"]):
            raise sw_com.SwError(
                "BAD_REQUEST：edges[%d].min_len_mm=%s 大于 max_len_mm=%s"
                % (idx, parsed_len["min_len_mm"], parsed_len["max_len_mm"]))
        raw_curve = spec.get("expect_curve_type", spec.get("curve_type"))
        curve_types = []
        if raw_curve is not None:
            items = raw_curve if isinstance(raw_curve, (list, tuple)) else [raw_curve]
            for ct in items:
                s = str(ct or "").strip().lower()
                if s and s not in curve_types:
                    curve_types.append(s)
        raw_forbid = spec.get("forbid_adjacent_surface_types")
        forbid = []
        if raw_forbid is not None:
            items = raw_forbid if isinstance(raw_forbid, (list, tuple)) else [raw_forbid]
            for kind in items:
                s = str(kind or "").strip().lower()
                if s and s not in forbid:
                    forbid.append(s)
        out.append({
            "min_len_mm": parsed_len["min_len_mm"],
            "max_len_mm": parsed_len["max_len_mm"],
            "expect_curve_type": curve_types,
            "forbid_adjacent_surface_types": forbid,
        })
    return out


def _has_edge_expectation(expect):
    if not expect:
        return False
    return (expect.get("min_len_mm") is not None
            or expect.get("max_len_mm") is not None
            or bool(expect.get("expect_curve_type"))
            or bool(expect.get("forbid_adjacent_surface_types")))


def _edge_expectation_problems(expect, info):
    """单条命中边相对 expected filters 的不符合项（空列表=通过）。"""
    if not _has_edge_expectation(expect):
        return []
    probs = []
    mn = expect.get("min_len_mm")
    mx = expect.get("max_len_mm")
    if mn is not None or mx is not None:
        length = info.get("len_mm")
        if length is None:
            probs.append("无法读取命中边长度，不能校验 %s"
                         % ("min_len_mm=%s" % mn if mn is not None else "")
                         + ("/" if mn is not None and mx is not None else "")
                         + ("max_len_mm=%s" % mx if mx is not None else ""))
        else:
            lv = float(length)
            tol = 0.05
            if mn is not None and lv < float(mn) - tol:
                probs.append("边长 %.2fmm < min_len_mm %.2fmm" % (lv, float(mn)))
            if mx is not None and lv > float(mx) + tol:
                probs.append("边长 %.2fmm > max_len_mm %.2fmm" % (lv, float(mx)))
    allowed = expect.get("expect_curve_type") or []
    if allowed:
        got = str(info.get("curve_type") or "other").strip().lower()
        if got not in allowed:
            probs.append("曲线类型 %s 不在 expect_curve_type=%s" % (got, allowed))
    forbid = set(expect.get("forbid_adjacent_surface_types") or [])
    if forbid:
        kinds = {str(k).strip().lower() for k in (info.get("adjacentSurfaceTypes") or [])}
        bad = sorted(forbid & kinds)
        if bad:
            probs.append("邻面含禁选类型 %s" % "/".join(bad))
    return probs


def _preflight_edge_ray_selection(specs, picked, edge_selections, noun, doc):
    """写前核对选边项与实体选择集是否一一对应；不满足则零改动阻断。

    支持三种选边方式混用：射线（mode=ray）、边索引（mode=index）、持久引用
    （mode=persist）。每条射线允许显式放大容差选中多条边（selected > rays），
    但要求每条射线都新增边且总选中边数不少于选边项数；索引/持久引用每项必须
    恰好选中 1 条。重复命中同边/漏选在 FeatureFillet3 / InsertFeatureChamfer
    之前阻断，避免半成功特征。
    若 edges[] 给了 min_len_mm/max_len_mm/expect_curve_type/
    forbid_adjacent_surface_types 等筛选约束，命中边不符也在建特征前阻断
    （EDGE_SELECTION_UNEXPECTED），并回传每条选边项的逐项不符合项。
    """
    try:
        expects = _parse_edge_expectations(specs)
    except sw_com.SwError:
        _clear_selection(doc)
        raise
    all_ray = all((item.get("mode", "ray") == "ray") for item in edge_selections)
    missing = [item for item in edge_selections
               if int(item.get("selectedCount") or 0) == 0]
    sel = _selected_edge_count(doc)
    actual = sel if sel is not None else len(picked)
    if missing or actual < len(specs):
        brief = _edge_selection_brief(edge_selections)
        hint_parts = []
        for item in (missing or edge_selections):
            if item.get("mode", "ray") == "ray":
                hint_parts.append(_format_candidate_hint(item))
            elif item.get("error"):
                hint_parts.append(str(item.get("error")))
            elif item.get("mode") == "index":
                hint_parts.append("边索引 %s 未选中（可能重复/已被占用）" % item.get("edgeIndex"))
            else:
                hint_parts.append("持久引用 %s 未选中（对象失效或重复）" % item.get("index"))
        hints = "；".join(hint_parts)
        unit = "射线" if all_ray else "选边项"
        expect_desc = ("期望每条射线各新增 1 条边" if all_ray
                       else "射线每项至少新增 1 条边，边索引/持久引用每项恰好 1 条")
        msg = (
            "EDGE_SELECTION_INCOMPLETE：%s edges 给了 %d 条%s，最终选中 %d 条边"
            "（%s），已阻断且未创建%s特征；%s。%s。"
            "请检查 origin_mm/direction_mm 是否重复命中同一边或漏选"
            % (noun, len(specs), unit, actual, expect_desc, noun, brief, hints))
        if all_ray:
            msg += "，可先用 feat_pick 确认每条射线各命中一条边。"
        else:
            msg += ("；也可改用 edges=[{edge_index:N}] / edge_indices:[...]"
                    "（索引来自 list_edges edges[].index）或 persistent_ref 直接选边。")
        _clear_selection(doc)
        exc = sw_com.SwError(msg)
        exc.data = {
            "edgePoints": len(specs),
            "edgesSelected": actual,
            "edgesPicked": len(picked),
            "edgeSelections": edge_selections,
            "raysWithoutNewEdge": [item.get("index") for item in missing],
        }
        if all_ray:
            exc.data["rayConvention"] = _RAY_CONVENTION
        raise exc
    failures = []
    for idx, item in enumerate(edge_selections):
        expect = expects[idx] if idx < len(expects) else {}
        if not _has_edge_expectation(expect):
            continue
        for info in item.get("selected") or []:
            probs = _edge_expectation_problems(expect, info)
            if probs:
                failures.append({
                    "ray": item.get("index"),
                    "selectionIndex": item.get("index"),
                    "mode": item.get("mode", "ray"),
                    "edgeIndex": item.get("edgeIndex", info.get("edgeIndex")),
                    "problems": probs,
                    "edge": {
                        "edgeIndex": info.get("edgeIndex"),
                        "mid_mm": info.get("mid_mm"),
                        "hit_mm": info.get("hit_mm"),
                        "len_mm": info.get("len_mm"),
                        "curve_type": info.get("curve_type"),
                        "direction_mm": info.get("direction_mm"),
                        "adjacentSurfaceTypes": info.get("adjacentSurfaceTypes") or [],
                    },
                })
    if failures:
        _clear_selection(doc)
        brief = _edge_selection_brief(edge_selections)
        detail = "；".join(
            "%s%s: %s" % (
                ("射线" if f.get("mode", "ray") == "ray"
                 else ("边索引" if f.get("mode") == "index" else "持久引用")),
                f["ray"], "；".join(f["problems"]))
            for f in failures)
        exc = sw_com.SwError(
            "EDGE_SELECTION_UNEXPECTED：%s edges[] 命中边不符合预期筛选（%s）；"
            "已阻断且未创建%s特征；%s。请核对 origin_mm 是否打偏到相邻边，必要时"
            "调整 min_len_mm/max_len_mm/expect_curve_type/"
            "forbid_adjacent_surface_types，或先用 feat_pick 查 "
            "mid_mm/len_mm/curve_type/direction_mm/邻面。"
            % (noun, detail, noun, brief))
        exc.data = {
            "edgePoints": len(specs),
            "edgesSelected": actual,
            "edgesPicked": len(picked),
            "edgeSelections": edge_selections,
            "expectationFailures": failures,
        }
        if all_ray:
            exc.data["rayConvention"] = _RAY_CONVENTION
        raise exc
    return actual


def _edge_spec_list(args):
    """取圆角/倒角的选边项：edges[]，或顶层 edge_indices / persistent_refs。"""
    specs = args.get("edges")
    if isinstance(specs, list) and specs:
        return specs
    idxs = args.get("edge_indices", args.get("edgeIndices"))
    if idxs is not None:
        if not isinstance(idxs, (list, tuple)):
            idxs = [idxs]
        idxs = list(idxs)
        if idxs:
            return [{"edge_index": v} for v in idxs]
    refs = args.get("persistent_refs", args.get("persistentRefs"))
    if refs is not None:
        if not isinstance(refs, (list, tuple)):
            refs = [refs]
        refs = list(refs)
        if refs:
            return [{"persistent_ref": v} for v in refs]
    return None


def _select_edges_for_feature(doc, specs, args, noun, default_tol=0.3,
                               allow_radius_legacy=False):
    """按射线/边索引/持久引用选齐多条边，返回 (picked, edge_selections, selected, used_ray)。

    三种方式可在同一个 edges[] 里混用；索引来自 list_edges edges[].index
    （同一 body/edge 枚举顺序）。选不齐或与预期筛选不符在写前阻断。
    """
    picked = []
    edge_selections = []
    selected_any = False
    all_edges_cache = None
    indexed_edges = None
    top_tol = _ray_top_tolerance(args, allow_radius_legacy=allow_radius_legacy)
    _clear_selection(doc)
    try:
        for idx, spec in enumerate(specs, start=1):
            mode = _edge_spec_mode(spec, idx)
            if mode == "ray":
                if all_edges_cache is None:
                    all_edges_cache = _all_body_edges(doc)
                if not all_edges_cache:
                    raise sw_com.SwError("NO_EDGE：活动文档里没有可枚举的边")
                tol = _edge_ray_tolerance(spec, default=default_tol, top=top_tol)
                origin = spec.get("origin_mm")
                direction = spec.get("direction_mm")
                if origin is None or direction is None:
                    raise sw_com.SwError(
                        "BAD_REQUEST：edges[%d] 射线选边必须同时给 "
                        "origin_mm 与 direction_mm（收到 origin=%r direction=%r）"
                        % (idx, origin, direction))
                got = _pick_edges_by_ray(
                    doc, all_edges_cache, origin, direction,
                    radius_mm=tol, append=bool(selected_any))
                item = {
                    "index": idx,
                    "mode": "ray",
                    "origin_mm": origin,
                    "direction_mm": direction,
                    "rayRadiusMm": round(tol, 4),
                    "selectedCount": got["count"],
                    "selected": got["edges"],
                    "candidates": _nearby_edge_candidates(all_edges_cache, origin, tol),
                }
                hint = _ray_direction_hint(item)
                if hint:
                    item["directionHint"] = hint
                edge_selections.append(item)
                picked.extend(got["edges"])
                if got["count"] > 0:
                    selected_any = True
            elif mode == "index":
                if indexed_edges is None:
                    indexed_edges = _indexed_body_edges(doc)
                if not indexed_edges:
                    raise sw_com.SwError("NO_EDGE：活动文档里没有可枚举的边")
                raw_val = spec.get("edge_index", spec.get("edgeIndex", spec.get("index")))
                edge_idx = _parse_edge_index(raw_val, idx, len(indexed_edges))
                rec = indexed_edges[edge_idx]
                edge = rec["edge"]
                ok = _select_edge_append(edge, append=bool(selected_any))
                info = _edge_pick_info(edge, with_adjacency=True)
                info["edgeIndex"] = edge_idx
                info["body_index"] = rec["bodyIndex"]
                info["localEdgeIndex"] = rec["edgeIndex"]
                item = {
                    "index": idx,
                    "mode": "index",
                    "edgeIndex": edge_idx,
                    "selectedCount": 1 if ok else 0,
                    "selected": [info] if ok else [],
                    "candidates": [],
                }
                if not ok:
                    item["error"] = ("边索引 %d 选中失败（Select4/Select2 返回 False，"
                                     "可能该边已失效或与先前项重复）" % edge_idx)
                edge_selections.append(item)
                if ok:
                    picked.append(info)
                    selected_any = True
            else:
                raw_val = spec.get(
                    "persistent_ref",
                    spec.get("persistentRef",
                             spec.get("persist_ref", spec.get("persistRef"))))
                raw = _decode_persist_ref(raw_val)
                obj, err = _edge_from_persist_ref(doc, raw)
                ok = False
                info = None
                if obj is not None:
                    ok = _select_edge_append(obj, append=bool(selected_any))
                    if ok:
                        info = _edge_pick_info(obj, with_adjacency=True)
                    else:
                        err = "持久引用对象选中失败（Select4/Select2 返回 False）"
                item = {
                    "index": idx,
                    "mode": "persist",
                    "persistentRefBytes": len(raw or b""),
                    "persistentRefSha256": (hashlib.sha256(raw).hexdigest()[:16]
                                            if raw else None),
                    "selectedCount": 1 if ok else 0,
                    "selected": [info] if ok else [],
                    "candidates": [],
                }
                if err:
                    item["error"] = err
                edge_selections.append(item)
                if ok:
                    picked.append(info)
                    selected_any = True
    except Exception:
        _clear_selection(doc)
        raise
    if not picked:
        all_ray = all((item.get("mode") == "ray") for item in edge_selections)
        if all_ray:
            hints = "；".join(_format_candidate_hint(item) for item in edge_selections)
            msg = ("NO_EDGE：%d 条射线一条边都没打中，没东西可%s（%s）。%s"
                   % (len(specs), noun, hints, _RAY_CONVENTION))
        else:
            hints = "；".join(
                (item.get("error") or ("边索引 %s" % item.get("edgeIndex")
                                       if item.get("mode") == "index"
                                       else "持久引用 %s" % item.get("index")))
                for item in edge_selections)
            msg = ("NO_EDGE：%d 条选边项一条边都没选中，没东西可%s（%s）"
                   % (len(specs), noun, hints))
        _clear_selection(doc)
        raise sw_com.SwError(msg)
    selected = _preflight_edge_ray_selection(specs, picked, edge_selections, noun, doc)
    used_ray = any((item.get("mode") == "ray") for item in edge_selections)
    return picked, edge_selections, selected, used_ray


def _rollback_new_edge_features(doc, before_names):
    """圆角/倒角失败后回滚本次新增的半成品顶层特征，并回读残留。"""
    before = set(before_names or [])
    try:
        after = _feature_tree_names(doc)
    except Exception:  # noqa: BLE001
        after = []
    new_names = [n for n in after if n not in before]
    removed = []
    if new_names:
        try:
            removed = list(sw_com.rollback(doc, new_names) or [])
        except Exception:  # noqa: BLE001
            removed = []
    try:
        remain = set(_feature_tree_names(doc))
    except Exception:  # noqa: BLE001
        remain = set()
    residual = [n for n in new_names if n in remain]
    return {"newFeatures": new_names, "removed": removed, "residual": residual}


def _edge_feature_failure_error(code, base_message, edge_selections, noun, doc,
                                before_feature_names=None):
    """特征 API 返回空时带回命中边/命中面/已修饰/相贯线诊断与单边重试建议，清空选择集。"""
    selected_count = _selected_edge_count(doc)
    edge_selections = edge_selections or []
    brief = _edge_selection_brief(edge_selections)
    multi = len(edge_selections) > 1
    existing_mods = _existing_modifier_features(doc)
    index_with_modifiers = bool(
        existing_mods and any(it.get("mode") == "index" for it in edge_selections))
    failures = []
    tangent = []
    retry_plan = []
    for item in edge_selections:
        for info in (item.get("selected") or []):
            mid = info.get("mid_mm") if info.get("mid_mm") is not None else info.get("hit_mm")
            adj = info.get("adjacentFaces") or []
            mods = info.get("adjacentModifierKinds") or []
            touches_mod = bool(info.get("touchesExistingModifier")
                               or info.get("suspectedFilletTangentEdge"))
            is_inter = bool(info.get("suspectedIntersectionCurve")
                            or str(info.get("curve_type") or "").lower() == "other")
            suggestions = []
            if info.get("suspectedFilletTangentEdge"):
                suggestions.append(
                    "邻接 torus 圆角面，疑似既有圆角切向边，不能直接再用%s处理" % noun)
            if touches_mod:
                mod_label = "/".join(mods) if mods else "fillet/chamfer(据邻面特征推断)"
                suggestions.append(
                    "命中边邻接已有圆角/倒角面（%s），避开已修饰边或先删/重排原修饰特征"
                    % mod_label)
            if is_inter:
                suggestions.append(
                    "该边为相贯线/other 曲线，多边合并易失败，建议拆成单边分别重试")
            if multi:
                if item.get("mode") == "index" and info.get("edgeIndex") is not None:
                    if index_with_modifiers:
                        suggestions.append(
                            "单边重试不要沿用旧 edge_index（特征树已有修饰特征，追加修饰后"
                            "索引会漂移）；先 list_edges include_persist_ref:true 取 "
                            "persistent_ref，或按 mid_mm/len_mm 重新 list_edges 核对后再选")
                    else:
                        suggestions.append("单边重试：edges 只保留 {edge_index:%s}" % info.get("edgeIndex"))
                elif item.get("mode") == "persist":
                    suggestions.append("单边重试：edges 只保留本项 {persistent_ref}")
                else:
                    suggestions.append(
                        "单边重试：edges 只保留本射线一条 {origin_mm,direction_mm,ray_radius_mm}")
            if not suggestions:
                suggestions.append(
                    "核对命中边中点/邻面后用 feat_pick 从非切向方向重新选边，或拆单边重试")
            face_features = []
            for face in adj:
                for feat_label in (face.get("features") or []):
                    if feat_label not in face_features:
                        face_features.append(feat_label)
            rec = {
                "ray": item.get("index"),
                "mode": item.get("mode", "ray"),
                "selectionIndex": item.get("index"),
                "origin_mm": item.get("origin_mm"),
                "direction_mm": item.get("direction_mm"),
                "rayRadiusMm": item.get("rayRadiusMm"),
                "edge": {
                    "edgeIndex": info.get("edgeIndex"),
                    "mid_mm": mid,
                    "hit_mm": info.get("hit_mm"),
                    "len_mm": info.get("len_mm"),
                    "curve_type": info.get("curve_type"),
                    "direction_mm": info.get("direction_mm"),
                    "radius_mm": info.get("radius_mm"),
                    "diameter_mm": info.get("diameter_mm"),
                    "adjacentSurfaceTypes": info.get("adjacentSurfaceTypes") or [],
                },
                "edgeIdentity": {
                    "edgeIndex": info.get("edgeIndex"),
                    "lengthMm": info.get("len_mm"),
                    "midpointMm": mid,
                    "curveType": info.get("curve_type"),
                    "adjacentSurfaceTypes": info.get("adjacentSurfaceTypes") or [],
                    "adjacentFaceFeatures": face_features,
                },
                "adjacentFaces": adj,
                "touchesExistingModifier": touches_mod,
                "adjacentModifierKinds": mods,
                "suspectedExistingFilletTangentEdge": bool(
                    info.get("suspectedFilletTangentEdge")),
                "suspectedIntersectionCurve": is_inter,
                "suggestion": "；".join(suggestions),
            }
            failures.append(rec)
            if info.get("suspectedFilletTangentEdge"):
                tangent.append({
                    "ray": item.get("index"),
                    "mid_mm": mid,
                    "adjacentSurfaceTypes": info.get("adjacentSurfaceTypes") or [],
                    "adjacentFaces": adj,
                })
            retry_spec = None
            plan_appended = False
            if item.get("mode") == "index" and info.get("edgeIndex") is not None:
                if index_with_modifiers:
                    pref = _persist_ref_b64_by_index(doc, info.get("edgeIndex"))
                    if pref:
                        retry_spec = {"persistent_ref": pref}
                        retry_plan.append({
                            "ray": item.get("index"),
                            "mode": item.get("mode", "ray"),
                            "edgeIndex": info.get("edgeIndex"),
                            "mid_mm": mid,
                            "lengthMm": info.get("len_mm"),
                            "suggestedArgs": {"edges": [retry_spec]},
                            "requiresFreshPersistentRef": False,
                            "persistentRefSource": "current_edge_index_at_failure",
                            "suggestion": ("已把当前边转换为 persistent_ref 单边重试 args；"
                                           "不要沿用旧 edge_index（已有修饰特征后索引会漂移）"),
                        })
                        plan_appended = True
                    else:
                        retry_plan.append({
                            "ray": item.get("index"),
                            "mode": item.get("mode", "ray"),
                            "edgeIndex": info.get("edgeIndex"),
                            "mid_mm": mid,
                            "lengthMm": info.get("len_mm"),
                            "suggestedArgs": None,
                            "requiresFreshPersistentRef": True,
                            "suggestion": ("旧 edge_index 在已有修饰特征后可能漂移且未能取到持久引用："
                                           "请重新 list_edges include_persist_ref:true 取 "
                                           "persistent_ref，按 mid_mm/len_mm 核对后单边重试"),
                        })
                        plan_appended = True
                else:
                    retry_spec = {"edge_index": info.get("edgeIndex")}
            elif item.get("origin_mm") is not None and item.get("direction_mm") is not None:
                retry_spec = {
                    "origin_mm": item.get("origin_mm"),
                    "direction_mm": item.get("direction_mm"),
                }
                if item.get("rayRadiusMm") is not None:
                    retry_spec["ray_radius_mm"] = item.get("rayRadiusMm")
            if retry_spec is not None and not plan_appended:
                retry_plan.append({
                    "ray": item.get("index"),
                    "mode": item.get("mode", "ray"),
                    "edgeIndex": info.get("edgeIndex"),
                    "mid_mm": mid,
                    "suggestedArgs": {"edges": [retry_spec]},
                })
    rollback = None
    if before_feature_names is not None:
        rollback = _rollback_new_edge_features(doc, before_feature_names)
    _clear_selection(doc)
    msg = "%s：%s" % (code, base_message)
    if brief:
        msg += "；本次选中边：" + brief
    if failures:
        shown = []
        for f in failures[:4]:
            bits = []
            if f["adjacentFaces"]:
                bits.append("命中面=" + "/".join(
                    str(x.get("surfaceType") or "?") for x in f["adjacentFaces"]))
            if f["touchesExistingModifier"]:
                bits.append("已修饰=" + "/".join(
                    f["adjacentModifierKinds"] or ["圆角/倒角面"]))
            if f["suspectedIntersectionCurve"]:
                bits.append("相贯线=是")
            if f["suspectedExistingFilletTangentEdge"]:
                bits.append("切向圆角边=是")
            if f.get("mode") == "index":
                eidx = (f.get("edge") or {}).get("edgeIndex")
                label = "边索引%s" % ("?" if eidx is None else eidx)
            elif f.get("mode") == "persist":
                label = "持久引用%s" % f["ray"]
            else:
                label = "射线%s" % f["ray"]
            if f.get("mode") == "index" and f.get("edgeIdentity"):
                ident = f["edgeIdentity"]
                len_mm = ident.get("lengthMm")
                mid = ident.get("midpointMm")
                if len_mm is not None:
                    bits.append("边长=%.2fmm" % float(len_mm))
                if mid:
                    bits.append("中点=(%.2f,%.2f,%.2f)" % tuple(float(x) for x in mid[:3]))
            shown.append("%s(%s)" % (label, "，".join(bits) if bits else "无附加特征"))
        msg += "；逐边诊断：" + "；".join(shown)
        if multi:
            if index_with_modifiers:
                msg += ("；注意：特征树已有修饰特征 %d 个，追加修饰后 edge_index 可能漂移，"
                        "不要照抄旧索引重试；请改用 persistent_ref（list_edges "
                        "include_persist_ref:true）或按 mid_mm/len_mm 重新核对"
                        % len(existing_mods))
            else:
                msg += "；可拆成单边逐条重试（data.singleEdgeRetryPlan 给出每条选边项的单边 args）"
        tips = []
        if index_with_modifiers:
            if any((p.get("suggestedArgs") or {}).get("edges") for p in retry_plan):
                tips.append("数据里 singleEdgeRetryPlan 已给出基于当前边 persistent_ref 的"
                            "单边重试 args（不再沿用旧 edge_index）")
            else:
                tips.append("数据里 singleEdgeRetryPlan 已标记 requiresFreshPersistentRef=true，"
                            "旧 edge_index 不作为重试参数")
        if any(f["suspectedExistingFilletTangentEdge"] for f in failures):
            tips.append(
                "命中边邻接 torus 圆角面/既有圆角，疑似切向边，不能直接再用%s处理" % noun)
        if any(f["suspectedIntersectionCurve"] for f in failures):
            tips.append("命中边含相贯线/other 曲线，多边合并易失败，建议单边重试")
        if any(f["touchesExistingModifier"] and not f["suspectedExistingFilletTangentEdge"]
               for f in failures):
            tips.append(
                "部分命中边已倒角/圆角（邻面父特征为倒角/圆角），先避让或删除原修饰特征")
        if tips:
            msg += "；" + "；".join(tips)
        msg += ("；可先用 feat_pick 核对命中边/面（data.edgeFailures 含逐边命中面、"
                "是否已倒角/圆角、是否相贯线与单边重试建议）")
    elif edge_selections:
        msg += "；请核对命中边中点/邻面，或用 feat_pick 从非切向方向重新选边"
    elif selected_count is not None:
        msg += ("；当前选择集有 %d 条边，请先用 feat_pick 确认命中边中点/邻面再重试"
                % selected_count)
    if rollback and rollback.get("removed"):
        msg += "；失败产生的半成品特征已回滚：%s" % ",".join(rollback["removed"])
    if rollback and rollback.get("residual"):
        msg += ("；注意：回滚后仍残留 %s，请用 feat_delete 清理"
                % ",".join(rollback["residual"]))
    exc = sw_com.SwError(msg)
    exc.data = {
        "edgesSelected": selected_count,
        "edgeSelections": edge_selections,
        "edgeFailures": failures,
        "singleEdgeRetryPlan": retry_plan,
        "suspectedTangentEdges": tangent,
    }
    if existing_mods:
        exc.data["existingModifiers"] = existing_mods
    if index_with_modifiers:
        exc.data["indexStabilityHint"] = (
            "特征树已有倒角/圆角特征，追加修饰后 edge_index 可能漂移；"
            "请重新 list_edges(include_persist_ref:true) 取 persistent_ref，"
            "按 mid_mm/len_mm 核对后再选边，不要直接复用旧 edge_index")
    if any((it.get("mode", "ray") == "ray") for it in edge_selections):
        exc.data["rayConvention"] = _RAY_CONVENTION
    if rollback is not None:
        exc.data["partialFeatureRollback"] = rollback
    return exc


# ------------------------------------------------------------ 辅助：特征树


def _tree_items(doc):
    """返回特征树条目 [(name, kind, feature)]。"""
    try:
        mgr = doc.FeatureManager
    except Exception as exc:  # noqa: BLE001
        log("FeatureManager 取不出来: %s" % exc)
        return []
    items = []
    try:
        feat = mgr.GetFirstFeature()
    except Exception:  # noqa: BLE001
        return items
    while feat:
        try:
            name = feat.Name or ""
            kind = feat.GetTypeName2() if hasattr(feat, "GetTypeName2") else str(feat.Type)
        except Exception:  # noqa: BLE001
            name, kind = "", ""
        items.append((name, kind, feat))
        try:
            feat = feat.GetNextFeature()
        except Exception:  # noqa: BLE001
            break
    return items


def _find_feature(doc, name):
    """按名字找特征对象。用 sw_com 的树遍历（inspect 已验证可用）。"""
    return sw_com.find_feature(doc, name)


def _ref_axis_names(doc):
    """树里所有 RefAxis 的名字（按树序）。"""
    try:
        return [n for n, k, f in sw_com.tree_items(doc) if k == "RefAxis"]
    except Exception:  # noqa: BLE001
        return []


def _find_plane_by_name(doc, keywords):
    """按名字（中/英）找基准面。keywords 需小写。"""
    try:
        items = sw_com.tree_items(doc)
    except Exception:  # noqa: BLE001
        return None
    for n, k, f in items:
        low = n.lower()
        if any(w in low for w in keywords):
            return f
    return None


def _ensure_ref_axis(doc):
    """造一根参考轴，供圆周阵列用。返回 (轴名或 "", 是否新建)。

    2026-12-09 修（齿轮绕错轴，见 CHANGELOG）：旧实现插完轴后取 `axes[0]`，
    即"树里第一根 RefAxis"——文档里只要残留过别的参考轴（上次试错留下的），
    就会拿到**旧轴**；阵列 `ok:true`，齿却绕水平轴翻成"轮圈"。两处改法：
      1. 只认本次新建的那根（before/after 名字差集），不再按树序取；
      2. 优先建真正的 Z 轴：右视基准面 × 上视基准面 的交线（YZ ∩ XZ），
         失败才退回"从第一个圆柱面造轴"。
    """
    before = set(_ref_axis_names(doc))

    # 1) 首选：右视 × 上视 = Z 轴（画盘/齿轮这类默认绕 Z 的件最稳）
    p1 = _find_plane_by_name(doc, ("右视", "right"))
    p2 = _find_plane_by_name(doc, ("上视", "top"))
    if p1 is not None and p2 is not None:
        _clear_selection(doc)
        try:
            ok1 = bool(p1.Select2(False, 0))
            ok2 = bool(p2.Select2(True, 0)) if ok1 else False
        except Exception:  # noqa: BLE001
            ok1 = ok2 = False
        if ok1 and ok2:
            try:
                made = bool(doc.InsertAxis2(True))
            except Exception:  # noqa: BLE001
                made = False
            if made:
                fresh = [n for n in _ref_axis_names(doc) if n not in before]
                if fresh:
                    _clear_selection(doc)
                    return fresh[-1], True

    # 2) 退回：从零件里第一个圆柱面（孔壁/外圆）用 InsertAxis2(True) 造轴
    bodies = sw_com._value(doc, "GetBodies2", 0, False) or []
    cyl_face = None
    for body in bodies:
        for face in (sw_com._value(body, "GetFaces") or []):
            try:
                surf = sw_com._value(face, "GetSurface")
                if surf and sw_com._value(surf, "IsCylinder"):
                    cyl_face = face
                    break
            except Exception:  # noqa: BLE001
                continue
        if cyl_face is not None:
            break
    if cyl_face is None:
        return "", False
    _clear_selection(doc)
    if not bool(cyl_face.Select2(False, 0)):
        return "", False
    try:
        if not bool(doc.InsertAxis2(True)):
            return "", False
    except Exception:  # noqa: BLE001
        return "", False
    fresh = [n for n in _ref_axis_names(doc) if n not in before]
    _clear_selection(doc)
    if not fresh:
        return "", False
    return fresh[-1], True


def _ref_axis_geometry_info(doc, axis_name):
    """回读参考轴原点/方向（mm，单位向量）；读不到如实标 verified=False。"""
    out = {
        "name": axis_name,
        "originMm": None,
        "direction": None,
        "verified": False,
        "source": None,
    }
    feat = _find_feature(doc, axis_name) if axis_name else None
    if feat is None:
        out["error"] = "找不到参考轴特征 %s" % axis_name
        return out
    for getter, source in (("GetSpecificFeature2", "IRefAxis.GetRefAxisParams"),
                           ("GetDefinition", "IRefAxis.GetRefAxisParams")):
        try:
            obj = sw_com._value(feat, getter)
            if obj is None:
                continue
            params = sw_com._value(obj, "GetRefAxisParams")
        except Exception as exc:  # noqa: BLE001
            out.setdefault("errors", []).append("%s: %s" % (getter, exc))
            continue
        if params is None:
            continue
        try:
            if hasattr(params, "ArrayData"):
                params = params.ArrayData
            vals = [float(x) for x in params]
        except Exception as exc:  # noqa: BLE001
            out.setdefault("errors", []).append("params: %s" % exc)
            continue
        if len(vals) >= 6:
            org = vals[:3]
            direction = vals[3:6]
        else:
            out.setdefault("errors", []).append("GetRefAxisParams 返回长度 %d < 6" % len(vals))
            continue
        if direction is None:
            continue
        norm = math.sqrt(sum(v * v for v in direction))
        if norm <= 1e-12:
            out.setdefault("errors", []).append("轴方向长度为 0")
            continue
        origin = [round(float(org[0]) / MM, 6), round(float(org[1]) / MM, 6), round(float(org[2]) / MM, 6)]
        unit = [round(float(v) / norm, 6) for v in direction]
        out["originMm"] = origin
        out["direction"] = unit
        out["verified"] = True
        out["source"] = source
        out.pop("error", None)
        return out
    return out


def _read_pattern_instances(result, expected_count):
    """回读圆周/线性阵列实例数；优先读 IFeature.GetDefinition 的 TotalInstances。"""
    reads = {}
    errors = []
    definition = None
    try:
        definition = sw_com._value(result, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        errors.append("GetDefinition: %s" % exc)
    if definition is not None:
        for prop in ("TotalInstances2", "TotalInstances"):
            try:
                reads[prop] = int(sw_com._value(definition, prop))
            except Exception as exc:  # noqa: BLE001
                errors.append("%s: %s" % (prop, exc))
    try:
        reads["GetInstancesCount"] = int(sw_com._value(result, "GetInstancesCount"))
    except Exception as exc:  # noqa: BLE001
        errors.append("GetInstancesCount: %s" % exc)
    # 优先级：定义对象里的 TotalInstances2/TotalInstances 是明确回读；再退 GetInstancesCount
    instances = None
    source = None
    for key in ("TotalInstances2", "TotalInstances", "GetInstancesCount"):
        if reads.get(key) is not None:
            instances = reads[key]
            source = key
            break
    values = [v for v in reads.values() if v is not None]
    consistent = len(set(values)) <= 1
    verified = bool(instances is not None and instances == int(expected_count) and consistent)
    return {
        "instances": instances,
        "instancesVerified": verified,
        "instancesSource": source,
        "instancesReadback": reads,
        "instancesConsistent": consistent,
        "instancesMatchRequested": (instances == int(expected_count)) if instances is not None else None,
        "instancesReadErrors": errors,
    }


# ------------------------------------------------------------ 操作：probe（只读）

def _probe_kind_label(info):
    kind = info.get("kind")
    if kind == "face":
        return "面（%s）" % PROBE_SURFACE_LABELS.get(info.get("surface_type"), info.get("surface_type") or "面")
    if kind == "edge":
        return "边（%s）" % PROBE_CURVE_LABELS.get(info.get("curve_type"), info.get("curve_type") or "边")
    if kind == "vertex":
        return "顶点"
    return "实体"


def probe(args):
    """按模型空间点探测最近的面/边/顶点（只读，不修改选择集和模型）。"""
    doc = _target_doc(_sw(args), args)
    raw_point = args.get("point_mm")
    if raw_point is None:
        raw_point = args.get("at_mm") if args.get("at_mm") is not None else args.get("point")
    point_mm = _parse_point_mm(raw_point)
    raw_kind = str(args.get("kind") or args.get("target") or "auto").strip().lower()
    kind = PROBE_KIND_ALIASES.get(raw_kind)
    if kind is None:
        raise sw_com.SwError("BAD_REQUEST：kind 只能是 auto/face/edge/vertex（收到 %r）" % raw_kind)
    tol_raw = args.get("tolerance_mm")
    if tol_raw in (None, ""):
        tol = PROBE_DEFAULT_TOL_MM
    else:
        try:
            tol = float(tol_raw)
        except Exception:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：tolerance_mm 必须是数字（mm）")
    if tol < 0:
        raise sw_com.SwError("BAD_REQUEST：tolerance_mm 不能为负")

    body_filter = args.get("bodyFilter")
    if body_filter is None:
        body_filter = args.get("body_filter")
    if body_filter is None:
        body_filter = args.get("body")
    body_filter_info = None
    probe_bodies = None
    if body_filter is not None and body_filter != "" and body_filter != "all":
        import body_probe
        _man, selected, probe_bodies = body_probe.select_bodies(doc, body_filter)
        body_filter_info = {
            "selector": body_filter,
            "matchedIndices": [int(m["index"]) for m in selected],
            "matchedNames": [m.get("name") for m in selected],
        }
    data = _probe_collect(doc, point_mm, bodies=probe_bodies)
    groups = {"face": data["faces"], "edge": data["edges"], "vertex": data["vertices"]}
    if kind == "auto":
        pool = list(data["faces"]) + list(data["edges"]) + list(data["vertices"])
    else:
        pool = list(groups[kind])
    pool.sort(key=lambda it: (it["_dist"], PROBE_KIND_ORDER.get(it["kind"], 9)))
    best = pool[0] if pool else None
    hit = bool(best is not None and best["_dist"] <= tol + 1e-6)
    nearest = [_public_entity(it) for it in pool[:5]]
    out = {
        "ok": True,
        "op": "probe",
        "point_mm": _round_pt(point_mm),
        "kind_requested": kind,
        "tolerance_mm": round(tol, 4),
        "hit": hit,
        "kind": best["kind"] if hit else "none",
        "entity": _public_entity(best) if hit else None,
        "distance_mm": best["distance_mm"] if best is not None else None,
        "nearest": nearest,
        "counts": data["counts"],
    }
    if body_filter_info is not None:
        out["bodyFilter"] = body_filter_info
    if hit:
        out["feature"] = best.get("feature")
        out["features"] = best.get("features") or ([best["feature"]] if best.get("feature") else [])
        out["message"] = "命中%s，距探测点 %.3f mm（容差 %.3f mm）" % (
            _probe_kind_label(best), float(best["distance_mm"]), tol)
    elif best is not None:
        out["message"] = "未命中：容差 %.3f mm 内没有%s；最近 %s %s" % (
            tol, {"face": "面", "edge": "边", "vertex": "顶点"}.get(kind, "实体"),
            _probe_kind_label(best), _candidate_brief(best))
    else:
        out["message"] = "未命中：文档里没有可枚举的面/边/顶点"
    return out


# ------------------------------------------------------------ 操作：list_edges（全量枚举，只读）

def _list_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return default


def list_edges(args):
    """全量枚举模型边线（可选同时枚举面），只读，不修改选择集和模型。

    args:
      kind: edges（默认）| faces | both
      include_faces / faces: 布尔别名，追加面枚举
      limit: 可选上限（>0 才截断输出列表；总数与 truncated 仍完整返回）
      body_index: 可选只枚举指定实体序号
      include_persist_ref: 可选 true 时每条边额外回 `persist_ref`（base64，
          供 feat_fillet/feat_chamfer 的 persistent_ref 跨重建选边；默认不加）
      doc: 目标文档

    边的 `mid_mm` 取曲线参数区间中点的真实位置（Evaluate2），圆弧落点在弧上，
    不再是两端点弦中点；直线与圆弧一致。
    """
    doc = _target_doc(_sw(args), args)
    raw_kind = str(args.get("kind") or "edges").strip().lower()
    if raw_kind not in ("edge", "edges", "face", "faces", "both", "all"):
        raise sw_com.SwError("BAD_REQUEST：kind 只能是 edges/faces/both（收到 %r）" % raw_kind)
    want_edges = raw_kind in ("edge", "edges", "both", "all")
    want_faces = raw_kind in ("face", "faces", "both", "all")
    if _list_bool(args.get("include_faces"), False) or _list_bool(args.get("faces"), False):
        want_faces = True
    if not want_edges and not want_faces:
        want_edges = True
    body_filter = args.get("body_index")
    if body_filter in (None, ""):
        body_idx = None
    else:
        try:
            body_idx = int(body_filter)
        except Exception:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：body_index 必须是整数")
    limit = 0
    if args.get("limit") not in (None, ""):
        try:
            limit = int(args.get("limit"))
        except Exception:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：limit 必须是整数")
        if limit < 0:
            raise sw_com.SwError("BAD_REQUEST：limit 不能为负")
    want_persist = _list_bool(
        args.get("include_persist_ref", args.get("includePersistRef")), False)
    bodies = _probe_bodies(doc)
    edges_out, faces_out, errors = [], [], []
    for bi, body in enumerate(bodies):
        if body_idx is not None and bi != body_idx:
            continue
        if want_edges:
            try:
                edges = list(sw_com._value(body, "GetEdges") or [])
            except Exception as exc:  # noqa: BLE001
                edges = []
                errors.append("体 %d 读取边线失败：%s" % (bi, exc))
            for ei, edge in enumerate(edges):
                info = {
                    "kind": "edge",
                    "index": len(edges_out),
                    "body_index": bi,
                    "edge_index": ei,
                }
                _enrich_edge_info(edge, info)
                if want_persist:
                    pref = _encode_persist_ref(_edge_persist_ref_bytes(doc, edge))
                    if pref:
                        info["persist_ref"] = pref
                if info.get("curve_type") == "line" and info.get("start_mm") and info.get("end_mm"):
                    d = [info["end_mm"][i] - info["start_mm"][i] for i in range(3)]
                    n = math.sqrt(sum(v * v for v in d))
                    if n > 1e-12:
                        info["direction"] = [round(v / n, 6) for v in d]
                edges_out.append(info)
        if want_faces:
            try:
                faces = list(sw_com._value(body, "GetFaces") or [])
            except Exception as exc:  # noqa: BLE001
                faces = []
                errors.append("体 %d 读取面失败：%s" % (bi, exc))
            for fi, face in enumerate(faces):
                info = {
                    "kind": "face",
                    "index": len(faces_out),
                    "body_index": bi,
                    "face_index": fi,
                }
                _enrich_face_info(face, info)
                faces_out.append(info)
    out = {
        "ok": True,
        "op": "list_edges",
        "bodyCount": len(bodies),
        "edgeCount": len(edges_out),
        "faceCount": len(faces_out),
        "edges": edges_out[:limit] if limit else edges_out,
        "faces": faces_out[:limit] if limit else faces_out,
    }
    if limit:
        out["truncated"] = bool(len(edges_out) > limit or len(faces_out) > limit)
    if errors:
        out["errors"] = errors
    if not bodies:
        out["note"] = "活动文档没有可枚举的实体（确认是零件且有实体）"
    elif want_edges and not edges_out:
        out["note"] = "实体上没有可枚举的边线"
    return out
    # 2027-01-01 已进行优化 fp=93ebd873


# ------------------------------------------------------------ 操作：pick

def feat_pick(args):
    """选面或选边。面：给 point_mm 或 normal；边：给 origin_mm + direction_mm 射线。"""
    doc = _target_doc(_sw(args), args)
    _clear_selection(doc)

    # 多面选择（2026-12-13 新增）：faces=[{point_mm,normal}, ...]。
    # 第一张不追加、其余 append，最后一次性交给抽壳/拔模这类"要移除多个面"的特征。
    # 旧的单面调用（point_mm / normal）行为完全不变；2026-12-25 T31 起按点到面
    # 最近距离 + 容差选面，回包附 distance_mm / closest_point_mm / candidates。
    many = args.get("faces")
    if isinstance(many, list) and many:
        picked = []
        for idx, spec in enumerate(many, start=1):
            if not isinstance(spec, dict):
                raise sw_com.SwError("BAD_REQUEST：faces 每一项必须是 {point_mm,normal}")
            tol = spec.get("tolerance_mm", args.get("tolerance_mm"))
            info, err = _find_face(doc, spec.get("point_mm"), spec.get("normal"), tolerance_mm=tol)
            if err:
                raise sw_com.SwError("第 %d 张面：%s" % (idx, err))
            face = info["face"] if isinstance(info, dict) else info
            if not _select_face(face, append=(idx > 1)):
                raise sw_com.SwError("SELECT_FAILED：第 %d 张面选不中" % idx)
            item = {
                "center_mm": info.get("center_mm") if isinstance(info, dict) else None,
                "area_mm2": info.get("area_mm2") if isinstance(info, dict) else None,
                "normal": info.get("normal") if isinstance(info, dict) else None,
            }
            if isinstance(info, dict):
                for key in ("surface_type", "distance_mm", "closest_point_mm",
                            "in_tolerance", "candidates"):
                    if info.get(key) is not None:
                        item[key] = info[key]
            picked.append(item)
        return {
            "ok": True,
            "op": "pick_faces",
            "selected": len(picked),
            "faces": picked,
            "message": "已选中 %d 张面" % len(picked),
        }

    point_mm = args.get("point_mm")
    normal = args.get("normal")
    origin_mm = args.get("origin_mm")
    direction_mm = args.get("direction_mm")

    # 多边选择（2026-12-16 新增）：edges=[{origin_mm,direction_mm,radius_mm}, ...]。
    # 第一条射线不追加、其余 append，最后一次性交给倒角/圆角这类"要作用在多个边"的特征。
    # 旧的单射线调用（origin_mm + direction_mm）行为不变。
    many_edges = args.get("edges")
    if isinstance(many_edges, list) and many_edges:
        edges = _all_body_edges(doc)
        if not edges:
            raise sw_com.SwError("NO_EDGE：活动文档里没有可枚举的边")
        _clear_selection(doc)
        picked = []
        edge_selections = []
        top_tol = _ray_top_tolerance(args, allow_radius_legacy=True, allow_tolerance=False)
        for idx, spec in enumerate(many_edges, start=1):
            if not isinstance(spec, dict):
                raise sw_com.SwError("BAD_REQUEST：edges 每一项必须是 {origin_mm,direction_mm}")
            tol = _edge_ray_tolerance(spec, default=0.5, top=top_tol)
            origin = spec.get("origin_mm")
            direction = spec.get("direction_mm")
            got = _pick_edges_by_ray(
                doc, edges, origin, direction,
                radius_mm=tol,
                append=(idx > 1))
            item = {
                "index": idx,
                "mode": "ray",
                "origin_mm": origin,
                "direction_mm": direction,
                "rayRadiusMm": round(tol, 4),
                "selectedCount": got["count"],
                "selected": got["edges"],
                "candidates": _nearby_edge_candidates(edges, origin, tol),
            }
            hint = _ray_direction_hint(item)
            if hint:
                item["directionHint"] = hint
            edge_selections.append(item)
            picked.extend(got["edges"])
        return {
            "ok": True,
            "op": "pick_edges",
            "selected": len(picked),
            "edges": picked,
            "edgeSelections": edge_selections,
            "rayConvention": _RAY_CONVENTION,
            "message": ("%d 条射线共选中 %d 条边" % (len(many_edges), len(picked)))
                       if picked else "射线没打中边",
        }

    if origin_mm and direction_mm:
        # 选边：射线
        try:
            bodies = doc.GetBodies2(-1, False) or []
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("GET_BODIES_FAILED：%s" % exc)
        edges = []
        for body in bodies:
            try:
                body_edges = body.GetEdges() or []
            except Exception:  # noqa: BLE001
                continue
            edges.extend(body_edges)
        if not edges:
            raise sw_com.SwError("NO_EDGE：活动文档里没有可枚举的边")
        ray_tol = _edge_ray_tolerance({}, default=0.5,
                                       top=_ray_top_tolerance(args, allow_radius_legacy=True,
                                                              allow_tolerance=False))
        picked = _pick_edges_by_ray(doc, edges, origin_mm, direction_mm,
                                    radius_mm=ray_tol)
        count = picked["count"]
        hint_item = {
            "index": 1, "mode": "ray", "origin_mm": origin_mm,
            "direction_mm": direction_mm, "rayRadiusMm": round(ray_tol, 4),
            "selectedCount": count, "selected": picked["edges"],
            "candidates": _nearby_edge_candidates(edges, origin_mm, ray_tol) if not count else [],
        }
        out = {
            "ok": True,
            "op": "pick_edge",
            "selected": count,
            "edges": picked["edges"],
            "origin_mm": origin_mm,
            "direction_mm": direction_mm,
            "rayRadiusMm": round(ray_tol, 4),
            "rayConvention": _RAY_CONVENTION,
            "candidates": _nearby_edge_candidates(edges, origin_mm, ray_tol) if not count else [],
            "message": ("射线选中 %d 条边" % count) if count else "射线没打中边",
        }
        hint = _ray_direction_hint(hint_item)
        if hint:
            out["directionHint"] = hint
        return out

    # 选面
    face_info, err = _find_face(doc, point_mm, normal, tolerance_mm=args.get("tolerance_mm"))
    if err:
        raise sw_com.SwError(err)
    face = face_info["face"] if isinstance(face_info, dict) else face_info
    if not _select_face(face):
        raise sw_com.SwError("SELECT_FAILED：面找到了但选不中")
    face_out = {
        "box_mm": face_info.get("box_mm") if isinstance(face_info, dict) else None,
        "center_mm": face_info.get("center_mm") if isinstance(face_info, dict) else None,
        "area_mm2": face_info.get("area_mm2") if isinstance(face_info, dict) else None,
        "normal": face_info.get("normal") if isinstance(face_info, dict) else None,
    }
    if isinstance(face_info, dict):
        for key in ("surface_type", "distance_mm", "closest_point_mm",
                    "in_tolerance", "candidates"):
            if face_info.get(key) is not None:
                face_out[key] = face_info[key]
    msg = "面已选中"
    if isinstance(face_info, dict) and point_mm is not None and face_info.get("distance_mm") is not None:
        msg = "面已选中（距给定点 %.3f mm）" % float(face_info["distance_mm"])
    return {
        "ok": True,
        "op": "pick_face",
        "face": face_out,
        "message": msg,
    }
    # 2027-01-01 已进行优化 fp=fd0cb855


# ------------------------------------------------------------ 操作：圆角

def _size_sanity_warnings(picked, size_mm, noun, size_label):
    """写前尺寸合理性告警：尺寸大于命中边任一邻面的可达最远角点距离时提示。

    只告警不阻断：SolidWorks 对溢流/裁剪圆角可能合法生成，但结果几何往往超出
    用户预期（2026-12-29 实测 R100 在 80 宽端面上静默 ok）。读不到邻面盒时跳过。
    """
    out = []
    for i, info in enumerate(picked or [], 1):
        limits = []
        for face in (info.get("adjacentFaces") or []):
            v = face.get("maxCornerDistMm")
            if v is not None:
                try:
                    limits.append(float(v))
                except (TypeError, ValueError):
                    pass
        if not limits:
            continue
        limit = min(limits)
        if float(size_mm) > limit + 0.05:
            out.append({
                "edgeOrdinal": i,
                "edgeIndex": info.get("edgeIndex"),
                "mid_mm": info.get("mid_mm") or info.get("hit_mm"),
                "sizeMm": round(float(size_mm), 4),
                "maxAdjacentReachMm": round(limit, 2),
                "exceedsByMm": round(float(size_mm) - limit, 2),
                "kind": noun,
            })
    return out


def _size_warning_message(warnings, noun, size_label):
    if not warnings:
        return None
    w0 = warnings[0]
    edge = ("边#%s" % w0["edgeIndex"]) if w0.get("edgeIndex") is not None else ("第%d条边" % w0["edgeOrdinal"])
    return ("%s%s %s mm 超过命中边邻面可达范围（%s 最小约 %.2f mm，超出 %.2f mm）："
            "SolidWorks 可能裁剪/溢流生成非预期几何，请核对%s与邻面尺寸"
            % (noun, size_label, w0["sizeMm"], edge, w0["maxAdjacentReachMm"],
               w0["exceedsByMm"], size_label))


def feat_fillet(args):
    """圆角选中边。args: radius_mm（毫米）。

    选边方式（三选一或混合）：
      - 前置 feat_pick 已选中（只给 radius_mm）；
      - `edges: [{origin_mm,direction_mm,ray_radius_mm?}, ...]` 射线选边；
      - `edges: [{edge_index:N}, ...]` 或顶层 `edge_indices:[N,...]`：按
        `list_edges` 的 `edges[].index` 直接选边（不依赖射线方向/起点）；
      - `edges: [{persistent_ref:"..."}, ...]` 或顶层 `persistent_refs:[...]`：
        按 SW 持久引用（`list_edges include_persist_ref:true` 返回的 base64）
        跨重建取同一条边。
    射线/索引/持久引用可混用；一次选齐多条边、只建一个圆角特征。每条选边项
    还可带筛选约束：min_len_mm / max_len_mm / expect_curve_type /
    forbid_adjacent_surface_types（如 ["torus"]）；命中边不符合时在建特征前
    阻断并报 EDGE_SELECTION_UNEXPECTED，data.expectationFailures 列明原因。
    射线口径见回执 rayConvention：direction_mm 是从 origin_mm 出发的前进方向。
    """
    doc = _target_doc(_sw(args), args)
    radius_mm = float(_need(args, "radius_mm"))
    fm = doc.FeatureManager

    specs = _edge_spec_list(args)
    picked = []
    edge_selections = []
    selected_edges = None
    used_ray = False
    existing_mods = _existing_modifier_features(doc) if specs else []
    if specs:
        # 顶层 radius_mm 是成品圆角半径，不是射线容差；射线容差只读显式
        # ray_radius_mm/tolerance_mm 或每条边的 ray_radius_mm/tolerance_mm/radius_mm，
        # 默认 0.3mm。旧实现回退到 args["radius_mm"]，R16 圆角会默认抓 4mm 外的棱边。
        picked, edge_selections, selected_edges, used_ray = _select_edges_for_feature(
            doc, specs, args, "圆角", default_tol=0.3, allow_radius_legacy=False)

    # 未带 edges/edge_indices/persistent_refs 时，FeatureFillet3 直接作用于
    # 前置 sw_feat_pick 选好的当前选择集（保持旧用法不变）。
    r = radius_mm * MM
    before_names = _feature_tree_names(doc)
    feature_count_before = _feature_count(doc)
    stats_before = _modifier_geom_stats(doc)
    result = fm.FeatureFillet3(2, r, 0, 0, 0, 0, 0, 0, None, None, None, None, None, None)
    if result is None:
        exc = _edge_feature_failure_error(
            "FILLET_FAILED",
            "FeatureFillet3 返回空（Options 必须是 2，半径 %smm）" % radius_mm,
            edge_selections if specs else [], "圆角", doc,
            before_feature_names=before_names)
        exc.data["featureCountBefore"] = feature_count_before
        exc.data["featureCountAfter"] = _feature_count(doc)
        exc.data["geometryBefore"] = stats_before
        exc.data["geometryAfter"] = _modifier_geom_stats(doc)
        raise exc

    def _feature_name(obj):
        if obj is None:
            return ""
        try:
            name = str(sw_com._value(obj, "Name") or "")
            return name
        except Exception:  # noqa: BLE001
            return ""

    # 读取新建特征名（兼容返回 Feature 对象或靠 GetLastFeatureAdded 回退）
    actual_name = _feature_name(result)
    feature_type = ""
    try:
        feature_type = str(sw_com._value(result, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        feature_type = ""
    if not actual_name:
        try:
            actual_name, feature_type = _last_feature_info(doc)
        except Exception:  # noqa: BLE001
            actual_name, feature_type = "", feature_type
    final_name, renamed_from = _rename_new_modifier_feature(
        result, actual_name, "圆角", before_names)
    feature_count_after = _feature_count(doc)
    stats_after = _modifier_geom_stats(doc)
    out = {
        "ok": True,
        "op": "fillet",
        "radius_mm": radius_mm,
        "edgesSelected": len(picked) if specs else None,
        "featureName": final_name or None,
        "featureType": feature_type or None,
        "renamedFrom": renamed_from,
        "featureCountBefore": feature_count_before,
        "featureCountAfter": feature_count_after,
        "geometryBefore": stats_before,
        "geometryAfter": stats_after,
        "message": "圆角 %s mm 已应用到当前选中边" % radius_mm,
    }
    vb, va = stats_before.get("volumeMm3"), stats_after.get("volumeMm3")
    out["volumeBeforeMm3"] = vb
    out["volumeAfterMm3"] = va
    out["volumeDeltaMm3"] = (round(float(va) - float(vb), 4)
                             if vb is not None and va is not None else None)
    fb, fa = stats_before.get("faceCount"), stats_after.get("faceCount")
    out["faceCountBefore"] = fb
    out["faceCountAfter"] = fa
    out["faceCountDelta"] = (int(fa) - int(fb)
                             if fb is not None and fa is not None else None)
    if final_name:
        base_msg = "圆角 %s mm 已应用到当前选中边" % radius_mm
        out["message"] = "%s（%s）" % (base_msg, final_name)
    if specs:
        out["edges"] = picked
        out["edgeSelections"] = edge_selections
        # R6（2026-12-21）：圆角按**边**算，不按射线点算。两个点打在同一条边上只会倒一条边。
        # 2026-12-26 v2 重做现场：FeatureFillet3 成功后 SW 选择集可能被消费到只剩 1 个对象，
        # 再读 _selected_edge_count 会把 2 条成功圆角误报成 1 条；这里直接沿用写前预检
        # 的一一对应计数（重复命中/漏选已在 FeatureFillet3 之前阻断）。
        sel = selected_edges
        out["edgePoints"] = len(specs)
        out["edgesSelected"] = sel if sel is not None else len(picked)
        out["edgesPicked"] = len(picked)
        if used_ray:
            out["rayConvention"] = _RAY_CONVENTION
        if sel is not None and sel > len(specs):
            unit = "射线点" if all((it.get("mode") == "ray") for it in edge_selections) else "选边项"
            out["warning"] = ("%d 个%s最终选中 %d 条边（多于%s数）：容差可能过大、"
                              "抓到了相邻棱边。核对 edgeSelections[].rayRadiusMm 与 candidates 的 hit_mm。"
                              % (len(specs), unit, sel, unit))
        size_warns = _size_sanity_warnings(picked, radius_mm, "圆角", "半径")
        if size_warns:
            out["radiusWarnings"] = size_warns
            msg = _size_warning_message(size_warns, "圆角", "半径")
            out["warning"] = (out["warning"] + "；" + msg) if out.get("warning") else msg
        idx_warn = _index_stability_warning(edge_selections, existing_mods, "圆角")
        if idx_warn:
            out["indexStabilityWarning"] = idx_warn
            out["warning"] = (out["warning"] + "；" + idx_warn) if out.get("warning") else idx_warn
        if existing_mods:
            out["existingModifiers"] = existing_mods
        out["message"] = "圆角 %s mm 一次应用到 %d 条边" % (radius_mm, out["edgesSelected"])
    return out
    # 2027-01-01 已进行优化 fp=0c51df3a


# ------------------------------------------------------------ 操作：倒角

def feat_chamfer(args):
    """倒角选中边。args: width_mm（毫米），angle_deg（度，默认45）。

    选边方式与 feat_fillet 一致：前置 feat_pick 选好；或 `edges[]` 用射线
    `{origin_mm,direction_mm}` / 边索引 `{edge_index:N}` / 持久引用
    `{persistent_ref:"..."}`（也可顶层 `edge_indices` / `persistent_refs`）。
    一次选齐多条边后只发一次 `InsertFeatureChamfer`，特征树里只有一个「倒角1」。
    每条选边项支持与 feat_fillet 相同的筛选约束 min_len_mm/max_len_mm/
    expect_curve_type/forbid_adjacent_surface_types，不符时写前阻断
    EDGE_SELECTION_UNEXPECTED。射线口径见回执 rayConvention。
    """
    doc = _target_doc(_sw(args), args)
    width_mm = float(_need(args, "width_mm"))
    angle_deg = float(args.get("angle_deg") or 45)
    fm = doc.FeatureManager

    specs = _edge_spec_list(args)
    picked = []
    edge_selections = []
    selected_edges = None
    used_ray = False
    existing_mods = _existing_modifier_features(doc) if specs else []
    if specs:
        picked, edge_selections, selected_edges, used_ray = _select_edges_for_feature(
            doc, specs, args, "倒角", default_tol=0.3, allow_radius_legacy=True)

    w = width_mm * MM
    ang = math.radians(angle_deg)
    before_names = _feature_tree_names(doc)
    feature_count_before = _feature_count(doc)
    stats_before = _modifier_geom_stats(doc)
    result = fm.InsertFeatureChamfer(1, 1, w, ang, w, 0, 0, 0)
    if result is None:
        exc = _edge_feature_failure_error(
            "CHAMFER_FAILED",
            "InsertFeatureChamfer 返回空（ChamferType 必须是 1）",
            edge_selections if specs else [], "倒角", doc,
            before_feature_names=before_names)
        exc.data["featureCountBefore"] = feature_count_before
        exc.data["featureCountAfter"] = _feature_count(doc)
        exc.data["geometryBefore"] = stats_before
        exc.data["geometryAfter"] = _modifier_geom_stats(doc)
        raise exc

    def _feature_name(obj):
        if obj is None:
            return ""
        try:
            return str(sw_com._value(obj, "Name") or "")
        except Exception:  # noqa: BLE001
            return ""

    actual_name = _feature_name(result)
    feature_type = ""
    try:
        feature_type = str(sw_com._value(result, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        feature_type = ""
    if not actual_name:
        try:
            actual_name, feature_type = _last_feature_info(doc)
        except Exception:  # noqa: BLE001
            actual_name, feature_type = "", feature_type
    final_name, renamed_from = _rename_new_modifier_feature(
        result, actual_name, "倒角", before_names)
    feature_count_after = _feature_count(doc)
    stats_after = _modifier_geom_stats(doc)
    out = {
        "ok": True,
        "op": "chamfer",
        "width_mm": width_mm,
        "angle_deg": angle_deg,
        "edgesSelected": len(picked) if specs else None,
        "featureName": final_name or None,
        "featureType": feature_type or None,
        "renamedFrom": renamed_from,
        "featureCountBefore": feature_count_before,
        "featureCountAfter": feature_count_after,
        "geometryBefore": stats_before,
        "geometryAfter": stats_after,
        "message": "倒角 %s mm × %s° 已应用到当前选中边" % (width_mm, angle_deg),
    }
    vb, va = stats_before.get("volumeMm3"), stats_after.get("volumeMm3")
    out["volumeBeforeMm3"] = vb
    out["volumeAfterMm3"] = va
    out["volumeDeltaMm3"] = (round(float(va) - float(vb), 4)
                             if vb is not None and va is not None else None)
    fb, fa = stats_before.get("faceCount"), stats_after.get("faceCount")
    out["faceCountBefore"] = fb
    out["faceCountAfter"] = fa
    out["faceCountDelta"] = (int(fa) - int(fb)
                             if fb is not None and fa is not None else None)
    if final_name:
        base_msg = "倒角 %s mm × %s° 已应用到当前选中边" % (width_mm, angle_deg)
        out["message"] = "%s（%s）" % (base_msg, final_name)
    if specs:
        out["edges"] = picked
        out["edgeSelections"] = edge_selections
        # 同 feat_fillet：用写前预检的选中边数，不在特征创建后重读选择集，避免 SW
        # 消费选择集后把多条成功倒角误报成漏选。
        sel = selected_edges
        out["edgePoints"] = len(specs)
        out["edgesSelected"] = sel if sel is not None else len(picked)
        out["edgesPicked"] = len(picked)
        if used_ray:
            out["rayConvention"] = _RAY_CONVENTION
        if sel is not None and sel > len(specs):
            unit = "射线点" if all((it.get("mode") == "ray") for it in edge_selections) else "选边项"
            out["warning"] = ("%d 个%s最终选中 %d 条边（多于%s数）：容差可能过大、"
                              "抓到了相邻棱边。核对 edgeSelections[].rayRadiusMm 与 candidates 的 hit_mm。"
                              % (len(specs), unit, sel, unit))
        size_warns = _size_sanity_warnings(picked, width_mm, "倒角", "宽度")
        if size_warns:
            out["widthWarnings"] = size_warns
            msg = _size_warning_message(size_warns, "倒角", "宽度")
            out["warning"] = (out["warning"] + "；" + msg) if out.get("warning") else msg
        idx_warn = _index_stability_warning(edge_selections, existing_mods, "倒角")
        if idx_warn:
            out["indexStabilityWarning"] = idx_warn
            out["warning"] = (out["warning"] + "；" + idx_warn) if out.get("warning") else idx_warn
        if existing_mods:
            out["existingModifiers"] = existing_mods
        out["message"] = "倒角 %s mm × %s° 一次应用到 %d 条边" % (width_mm, angle_deg,
                                                              out["edgesSelected"])
    return out
    # 2027-01-01 已进行优化 fp=1feb3b6b


# ------------------------------------------------------------ 操作：抽壳

def feat_shell(args):
    """抽壳选中面。args: thickness_mm（毫米），outward（布尔，默认 False）。"""
    doc = _target_doc(_sw(args), args)
    thickness_mm = float(_need(args, "thickness_mm"))
    outward = bool(args.get("outward", False))

    t = thickness_mm * MM
    # InsertFeatureShell 是 IModelDoc2 方法，不是 FeatureManager
    try:
        doc.InsertFeatureShell(t, outward)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("SHELL_FAILED：InsertFeatureShell 抛异常 %s" % exc)

    # 返回值恒 None，用特征树前后差集 + 类型名 "Shell" 认特征（在 JS 层或后续 inspect 做）
    return {
        "ok": True,
        "op": "shell",
        "thickness_mm": thickness_mm,
        "outward": outward,
        "message": "抽壳 %s mm（%s）已应用到当前选中面" % (thickness_mm, "向外" if outward else "向里"),
    }


# ------------------------------------------------------------ 操作：拔模

# 方向别名 → 法向（模型空间单位向量）。只为"挑面"，不代表 SW 基准面朝向。
FACE_DIRS = {
    "bottom": (0.0, 0.0, -1.0),
    "top": (0.0, 0.0, 1.0),
    "front": (0.0, -1.0, 0.0),
    "back": (0.0, 1.0, 0.0),
    "left": (-1.0, 0.0, 0.0),
    "right": (1.0, 0.0, 0.0),
}


def _face_by_dir(doc, alias):
    """按方向别名挑面积最大的那张面。"""
    d = FACE_DIRS.get(str(alias))
    if d is None:
        raise sw_com.SwError(
            "BAD_REQUEST：不认的面方向 %s（可用 %s）" % (alias, "/".join(FACE_DIRS)))
    faces = _body_faces(doc)
    if not faces:
        raise sw_com.SwError("NO_FACE：活动文档里没有可枚举的面（先有实体）")
    cand = [f for f in faces if sum(f["normal"][i] * d[i] for i in range(3)) > 0.9]
    if not cand:
        # 2026-12-14 加：报错时把零件里最大的几张面连同法向一起吐出来。
        # 否则只会看到「没有法向朝 left 的面」，根本猜不到中性面该往哪找
        # （#4 手轮就是：辐条压进轮毂后根面被 union 吃掉，中性面确实没了）。
        top = sorted(faces, key=lambda f: -f["area_mm2"])[:6]
        table = "；".join(
            "n=(%.2f,%.2f,%.2f) A=%.1fmm²" % (tuple(f["normal"]) + (f["area_mm2"],))
            for f in top)
        raise sw_com.SwError(
            "NO_FACE：没有法向朝 %s 的面。最大的 6 张面：%s。"
            "若目标是已被 union 吃掉的端面，改用 faces 逐面选，或调特征顺序让它先存在。"
            % (alias, table))
    cand.sort(key=lambda f: -f["area_mm2"])
    return cand[0]


def _draft_faces(doc, spec):
    """要拔模的面：vertical / all / 方向别名列表 / [{point_mm, normal}]。"""
    if isinstance(spec, str):
        low = spec.strip().lower()
        if low == "vertical":
            faces = [f for f in _body_faces(doc) if abs(f["normal"][2]) < 0.1]
            if not faces:
                raise sw_com.SwError("NO_FACE：没有竖直方向的面可拔模")
            return faces
        if low == "all":
            faces = _body_faces(doc)
            if not faces:
                raise sw_com.SwError("NO_FACE：活动文档里没有可枚举的面")
            return faces
        return [_face_by_dir(doc, low)]
    out = []
    for item in list(spec):
        if isinstance(item, str):
            out.append(_face_by_dir(doc, item))
            continue
        face, err = _find_face(doc, item.get("point_mm"), item.get("normal"))
        if face is None:
            raise sw_com.SwError(err or "NO_FACE")
        out.append(face)
    if not out:
        raise sw_com.SwError("BAD_REQUEST：faces 为空")
    return out


def feat_draft(args):
    """拔模（中性面拔模）。args:
    angle_deg: 拔模角（度，必填）
    neutral: 中性面，方向别名 bottom（默认）/ top / front / back / left / right，
             或 {point_mm:[x,y,z], normal:[nx,ny,nz]} 定点选（同方向有多张面时用这个）
    faces: 要拔模的面，vertical（默认，所有竖直侧面）/ all / 方向别名列表 /
           [{point_mm:[x,y,z], normal:[nx,ny,nz]}]
    flip: 翻转拔模方向，默认 false
    prop_type: swDraftPropertyType_e，默认 1（中性面拔模）

    ── 2026-12-10 实测配方（60×40×10 板，底面中性 + 4 侧面 10°）────────────
    1. 底面 `Select2(False, mark=1)`，四个侧面 `Select2(True, mark=2)`
       （选择计数 1→2→3→4→5）；`_select_face(append=True)` 的追加语义在同一批
       面对象上验证有效。
    2. `FeatureManager.InsertMultiFaceDraft(rad(angle), flip, False, 1, False, False)`
       → 特征 `拔模1`（类型 `Draft`）。
    3. 结果：V 24000 → 25804.72 mm³，bbox 60×40×10 → 63.53×43.53×10；
       单边外扩 1.7633 mm = 10·tan(10°)，与解析值完全吻合。
    **关键坑**：选完面之后**不能读特征树**（`tree_items` 会阻塞 100 s+，拔模调用
    根本发不出去）；必须先选面、立刻调用，读完体积/树放到调用之后。这就是
    12-10 前两轮"拔模不产特征"的真实原因。
    """
    doc = _target_doc(_sw(args), args)
    angle_deg = float(_need(args, "angle_deg"))
    neutral = args.get("neutral")
    if neutral is None:
        neutral = "bottom"
    faces_spec = args.get("faces") or "vertical"
    flip = bool(args.get("flip", False))
    prop_type = int(args.get("prop_type", 1))

    # 面对象全部在"选面之前"取好；FeatureManager 也在选面之前拿。
    # 2026-12-14：neutral 也接受 {point_mm, normal} 定点选面——只给六向别名时，
    # 同一方向多张面（轮毂端面 vs 辐条根面）只能靠面积蒙，蒙错就是 NO_FACE。
    if isinstance(neutral, dict):
        nf, err = _find_face(doc, neutral.get("point_mm"), neutral.get("normal"))
        if nf is None:
            raise sw_com.SwError(err or "NO_FACE：中性面点选失败")
    else:
        nf = _face_by_dir(doc, str(neutral))
    targets = _draft_faces(doc, faces_spec)
    fm = doc.FeatureManager

    _clear_selection(doc)
    if not nf["face"].Select2(False, 1):
        raise sw_com.SwError("SELECT_FAILED：中性面（%s）选不上" % (neutral,))
    for f in targets:
        if not f["face"].Select2(True, 2):
            raise sw_com.SwError("SELECT_FAILED：要拔模的面选不上（法向 %s）" % (f["normal"],))
    try:
        selected = int(sw_com._value(doc.SelectionManager, "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        selected = None

    # 立刻调用——中间不要读特征树（见 docstring 的"关键坑"）。
    r = fm.InsertMultiFaceDraft(math.radians(angle_deg), flip, False, prop_type, False, False)
    if r is None:
        raise sw_com.SwError(
            "DRAFT_FAILED：InsertMultiFaceDraft 返回空（%s°，prop_type=%d，选中 %s）"
            % (angle_deg, prop_type, selected))

    name = ""
    try:
        name = str(r.Name or "")
    except Exception:  # noqa: BLE001
        name = ""

    snap = sw_com.geometry_snapshot(doc)
    kinds = {}
    if name:
        # 用 core 的 tree_items（已验证稳定）；本包 _tree_items 在拔模之后偶发取不到名字。
        for n, k, _f in sw_com.tree_items(doc):
            if str(n).strip() == name.strip():
                kinds[n] = k
    if name and kinds.get(name, "") not in ("Draft", ""):
        raise sw_com.SwError("DRAFT_FAILED：建出的特征 %s 类型是 %s，不是拔模"
                             % (name, kinds.get(name)))

    return {
        "ok": True,
        "op": "draft",
        "angleDeg": angle_deg,
        "neutral": neutral,
        "flip": flip,
        "propType": prop_type,
        "selected": selected,
        "facesDrafted": len(targets),
        "feature": name,
        "featureType": kinds.get(name),
        "volumeMm3": snap.get("volume_mm3"),
        "bboxMm": snap.get("bbox"),
        "message": "拔模 %s° 已做：中性面 %s，%d 张面，特征 %s"
                   % (angle_deg, neutral, len(targets), name or "?"),
    }
    # 2027-01-01 已进行优化 fp=bac60f11


# ------------------------------------------------------------ 操作：阵列

def _circular_pattern_hint(doc, count):
    """圆周阵列返回空时的人话诊断（2026-12-16 加）：算外径/周长/每份弧长，指向"自相交"。"""
    base = ("常见原因：圆周阵列自相交——单份切除沿圆周方向的宽度 > 周长/count。"
            "实测（滚花螺母 Ø30 排 60 份）：V 沟口宽 1.30 能成、口宽 2.26 返回空（45/55 份能成）。"
            "→ 减小 count，或缩窄截面（如 V 沟口宽）后再试。")
    try:
        box = sw_com.part_box_mm(doc)
        if box and count > 0:
            a, b = sorted(box["size_mm"])[:2]  # 两个较小跨度里较大的那个 ≈ 外径
            d = max(a, b)
            if d > 0:
                circ = math.pi * d
                return ("当前外接圆约 Ø%.1f mm → 周长约 %.1f mm，%d 份每份弧长约 %.2f mm。%s"
                        % (d, circ, count, circ / count, base))
    except Exception as exc:  # noqa: BLE001
        log("圆周阵列诊断计算失败：%s" % exc)
    return base


# 母特征名打错时列候选（R2，2026-12-20）：流水里 1 次 `找不到种子特征 凸台-拉伸2`，
# 回包只说"找不到"，调用方只能 inspect 全树重猜。
# 只列**能当母特征**的实体特征：基准面/基准轴/原点/草图本身都排掉
# （草图单独阵列没有意义，SW 也不认）。
_NOT_SEED_TYPES = {
    "RefPlane", "RefAxis", "RefPoint", "Origin", "OriginProfileFeature",
    "ProfileFeature", "Sketch", "MateGroup", "Sensor", "Comment",
    # 特征树顶部的 UI 文件夹节点（`*Folder`，如 EnvFolder 光源与相机、
    # MaterialFolder 材质、ConfigTableFolder Tables）不是特征，不能当母特征。
    "DetailCabinet",
}


def _pattern_seed_candidates(doc, limit: int = 8) -> list[str]:
    """特征树里可当阵列母特征的名字，取最近建的 limit 个。"""
    try:
        feats = sw_com.list_features(doc)
    except Exception as exc:  # noqa: BLE001
        log("阵列母特征候选读取失败：%s" % exc)
        return []
    names = []
    for item in feats:
        name = str(item.get("name") or "")
        typ = str(item.get("type") or "")
        if not name or typ in _NOT_SEED_TYPES or typ.startswith("Sketch"):
            continue
        if typ.endswith("Folder"):  # 树顶部文件夹
            continue
        names.append(name)
    return names[-limit:]


def _seed_not_found(doc, name: str):
    """种子特征找不到时的统一回包（带候选）。"""
    cands = _pattern_seed_candidates(doc)
    return sw_com.SwError(
        "NOT_FOUND：找不到种子特征 %s。可当母特征的有：%s"
        % (name, "、".join(cands) if cands else "（特征树里没有可阵列的实体特征）"))


def _unmerged_bodies_for_feature(doc, seed_name: str):
    """找出只由 seed_name 这一个特征生成的独立实体（未合并的凸台）。

    2026-12-27 根因：`凸台-拉伸3` 这类建在偏移面上的独立实体，用
    FeatureCircularPattern4 按母特征(mark=4)阵列时，SW 会建出
    CirPattern 特征但实例数为 0（PatternBodyArray 为空、体积 ΔV=0）；
    geometry_pattern=true 时更直接返回 None。正确做法是按实体阵列：
    参考轴 mark=1 + 母实体 mark=256（ICircularPatternFeatureData 文档口径）。
    IBody2.GetFeatures() 可回读实体参与过的建模特征：只有 seed_name
    一个建模特征的实体才是这次拉伸新建的独立实体，避免误把合并凸台所在
    的基体整体阵列。
    """
    out = []
    try:
        bodies = sw_com._value(doc, "GetBodies2", 0, False) or []
    except Exception as exc:  # noqa: BLE001
        log("实体阵列母实体枚举失败：%s" % exc)
        return out
    for body in bodies:
        try:
            feats = sw_com._value(body, "GetFeatures") or []
            names = []
            for ft in feats:
                if ft is None:
                    continue
                try:
                    names.append(str(sw_com._value(ft, "Name") or ""))
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            continue
        if seed_name in names and all(
                n == seed_name or n.startswith("草图") for n in names if n):
            out.append(body)
    return out


def _edge_endpoints_m(edge):
    """取边两端模型坐标（米），读不到返回 None。"""
    try:
        a = list(sw_com._value(sw_com._value(edge, "GetStartVertex"), "GetPoint") or [])
        b = list(sw_com._value(sw_com._value(edge, "GetEndVertex"), "GetPoint") or [])
    except Exception:  # noqa: BLE001
        return None
    if len(a) < 3 or len(b) < 3:
        return None
    return ([float(v) for v in a[:3]], [float(v) for v in b[:3]])


def _same_edge_by_points(edge, pts, tol_m=1e-6):
    """按两端点坐标判断是不是同一条边（端点顺序不敏感）。"""
    got = _edge_endpoints_m(edge)
    if got is None:
        return False
    (a, b), (c, d) = got, pts

    def close(p, q):
        return all(abs(p[i] - q[i]) <= tol_m for i in range(3))

    return (close(a, c) and close(b, d)) or (close(a, d) and close(b, c))


def _reacquire_direction_edge(doc, edge):
    """T59：缓存 IEdge 在选择种子后偶发失效，选中前按两条路重取真实边。

    返回 (新边, 来源)。来源：persist=持久引用重取，reenum=按端点坐标重枚举，
    None=两条路都失败（调用方按原错误处理）。
    """
    pts = _edge_endpoints_m(edge)
    # 路 1：持久引用（SW 原生跨重建标识），拿回同一拓扑边。
    # 实机口径（SW2025 SP5.0）：`GetPersistReference3(obj)` 是**单参数、返回值**形态，
    # 回一个 Byte 数组（实测 455 字节）；旧写法 `(obj, byref Variant)` 会报
    # DISP_E_BADPARAMCOUNT（-2147352562 无效的参数数目）。两种形态都试，先按新的来。
    ext = sw_com._value(doc, "Extension")
    if ext is not None:
        pref = None
        try:
            pref = sw_com._value(ext, "GetPersistReference3", edge)
        except Exception:  # noqa: BLE001  老版本可能只认 byref 形态
            pref = None
        if not pref:
            try:
                holder = sw_com._byref_variant()
                sw_com._value(ext, "GetPersistReference3", edge, holder)
                pref = getattr(holder, "value", None)
            except Exception:  # noqa: BLE001
                pref = None
        if pref:
            try:
                err = sw_com._byref_int(0)
                fresh = sw_com._value(ext, "GetObjectByPersistReference3", pref, err)
                if fresh is not None and bool(sw_com._value(fresh, "Select2", True, 1)):
                    return fresh, "persist"
            except Exception:  # noqa: BLE001
                pass
    # 路 2：按端点坐标在实体的边里重枚举（不依赖旧对象，必定是新建对象）。
    if pts is not None:
        try:
            bodies = sw_com._value(doc, "GetBodies2", 0, False) or []
            for body in bodies:
                for cand in (sw_com._value(body, "GetEdges") or []):
                    if cand is edge:
                        continue
                    if not _same_edge_by_points(cand, pts):
                        continue
                    if bool(sw_com._value(cand, "Select2", True, 1)):
                        return cand, "reenum"
        except Exception:  # noqa: BLE001
            pass
    return None, None


def feat_pattern(args):
    """线性或圆周阵列。args:
    kind: "linear" | "circular"
    count: 份数
    spacing_mm: 线性间距（毫米） / 圆周总角度或单份间隔（度）
    equal_spacing: 圆周 True=总角度平分，False=每份间隔
    flip / flip2: 布尔
    geometry_pattern: 布尔
    body_pattern: 圆周阵列是否按实体阵列。auto（默认）自动识别只由母特征
        生成的独立实体（未合并凸台）并按实体 mark=256 阵列，其余走特征阵列；
        true 强制按实体阵列；false 强制按特征阵列。
    axis: 线性方向轴 "x"/"y"/"z" 或三分量向量（默认 x）；圆周时是参考轴名（留空自动建 Z 轴）
    attempts: 圆周阵列失败自动重试次数（默认 3，夹在 1..5）；每次都用干净选择集重来
    direction_name: 已废弃（仅兼容保留，不再传给 SW；线性方向请用 axis）
    feature: 可选，种子特征名；给了就先按名字选中它（否则用当前选择集）
    """
    doc = _target_doc(_sw(args), args)
    kind = str(args.get("kind") or "linear")
    seed_name = str(args.get("feature") or "").strip()
    seed = None
    if seed_name:
        # 快速路径：种子就是最后一个特征时别读树（`_find_feature` 读树实测 81 s，
        # 是"刚建完特征就阵列"的典型场景）。读失败再退回全树查找。
        try:
            last = sw_com._value(doc.Extension, "GetLastFeatureAdded")
            if last is not None and str(sw_com._value(last, "Name")) == seed_name:
                seed = last
        except Exception:  # noqa: BLE001
            seed = None
        if seed is None:
            seed = _find_feature(doc, seed_name)
        if seed is None:
            raise _seed_not_found(doc, seed_name)
    fm = doc.FeatureManager

    if kind == "linear":
        count1 = int(_need(args, "count"))
        spacing1 = float(_need(args, "spacing_mm")) * MM
        flip1 = bool(args.get("flip", False))
        geometry_pattern = bool(args.get("geometry_pattern", False))
        # Q4（2026-12-21）：direction_name 已废弃，仅兼容旧调用不报错；
        # 线性方向只认 axis（x/y/z/向量），不再把该参数传给 FeatureLinearPattern4。
        dname1 = ""
        if seed is None:
            raise sw_com.SwError("PATTERN_FAILED：线性阵列需要 feature 指定种子特征")
        # 本机 SW2024 实测（2026-12-08）：线性阵列必须同时选中
        #   母特征（mark=4）+ 一条直边当方向（mark=1，append=True），
        #   只选母特征 FeatureLinearPattern4 返回 None。
        #   方向由 edge.Select2(True,1) 几何选择，无需 CreateSelectData
        #   （本机 SelectionManager.CreateSelectData 报 -2147352573 找不到成员）。
        #
        # 顺序很重要（2026-12-10 金样本 G11 逼出来的）：**先枚举边，再选种子**。
        # 反过来（先 Select2 选种子，再 GetBodies2/GetEdges）会命中"选完对象再读树"
        # 的阻塞，实测 3 孔阵列一路拖到 288 s；调换后枚举 14 条边 0.18 s、阵列调用 0.24 s。
        direction_edge = None
        # 2026-12-14：方向不再写死 X。axis 可给 "x"/"y"/"z"，或三分量向量（取主轴）。
        axis_arg = args.get("axis", "x")
        if isinstance(axis_arg, (list, tuple)) and len(axis_arg) == 3:
            comps = [abs(float(v)) for v in axis_arg]
            axis_idx = comps.index(max(comps))
        else:
            axis_idx = {"x": 0, "y": 1, "z": 2}.get(str(axis_arg).strip().lower(), 0)
        others = [i for i in (0, 1, 2) if i != axis_idx]
        candidates = []
        bodies = sw_com._value(doc, "GetBodies2", 0, False) or []
        for body in bodies:
            for edge in (sw_com._value(body, "GetEdges") or []):
                try:
                    a = list(sw_com._value(sw_com._value(edge, "GetStartVertex"), "GetPoint") or [])
                    b = list(sw_com._value(sw_com._value(edge, "GetEndVertex"), "GetPoint") or [])
                    if len(a) < 3 or len(b) < 3:
                        continue
                    a = [v / MM for v in a[:3]]
                    b = [v / MM for v in b[:3]]
                    if (abs(a[others[0]] - b[others[0]]) < 0.01
                            and abs(a[others[1]] - b[others[1]]) < 0.01
                            and abs(a[axis_idx] - b[axis_idx]) > 5):
                        candidates.append((edge, min(a[axis_idx], b[axis_idx]),
                                           max(a[axis_idx], b[axis_idx])))
                except Exception:  # noqa: BLE001
                    continue
        # 优先选起点最靠近原点的一条边，让默认阵列落在实体内。
        candidates.sort(key=lambda item: item[1])
        for edge, _low, _high in candidates:
            # 边的顶点顺序决定方向；若两条端点顺序反了，flip 交给调用方控制。
            a = list(sw_com._value(sw_com._value(edge, "GetStartVertex"), "GetPoint") or [])
            b = list(sw_com._value(sw_com._value(edge, "GetEndVertex"), "GetPoint") or [])
            if len(a) >= 3 and len(b) >= 3 and a[axis_idx] <= b[axis_idx]:  # 正方向
                direction_edge = edge
                break
        if direction_edge is None and candidates:
            direction_edge = candidates[0][0]  # 退而求其次，用 flip 控制方向
        if direction_edge is None:
            raise sw_com.SwError(
                "PATTERN_FAILED：找不到沿 %s 方向、跨度 >5 mm 的直边；"
                "换 axis，或先在件上留一条该方向的直边" % "xyz"[axis_idx]
            )
        # 边枚举已完成，现在才动选择集（见上面的顺序说明）。
        _clear_selection(doc)
        if not bool(seed.Select2(False, 4)):
            raise sw_com.SwError("SELECT_FAILED：选不中种子特征 %s" % seed_name)
        # T59（2026-12-29）：T13 夹具全量跑实测——选完种子后，先前枚举缓存的
        # IEdge 偶发失效，`Select2` 回 False 就抛 SELECT_FAILED（同一几何单独跑却
        # 通过）。故首次失败不直接报错，先按持久引用/端点坐标重取真实边再选。
        edge_source = "cached"
        if not bool(direction_edge.Select2(True, 1)):  # mark=1, append
            fresh, source = _reacquire_direction_edge(doc, direction_edge)
            if fresh is None or source is None:
                raise sw_com.SwError(
                    "SELECT_FAILED：选不中方向直边（缓存边、持久引用重取、端点坐标重枚举三条路都失败）"
                )
            direction_edge, edge_source = fresh, source
        # FeatureLinearPattern4(20 参)
        result = fm.FeatureLinearPattern4(
            count1, spacing1,
            1, 0.0,          # Num2, Spacing2（单向阵列不设第二方向）
            flip1, False,    # FlipDir1, FlipDir2
            dname1, "",      # DName1, DName2
            geometry_pattern, False,  # GeometryPattern, VaryInstance
            False, False,    # HasOffset1, HasOffset2
            False, False,    # CtrlByNum1, CtrlByNum2
            False, False,    # FromCentroid1, FromCentroid2
            0.0, 0.0,        # RevOffset1, RevOffset2
            0.0, 0.0,        # Offset1, Offset2
        )
        if result is None:
            raise sw_com.SwError("PATTERN_FAILED：FeatureLinearPattern4 返回空")
        inst_info = _read_pattern_instances(result, count1)
        return {
            "ok": True,
            "op": "pattern_linear",
            "count": count1,
            "spacing_mm": spacing1 / MM,
            # T59：cached=一次选中；persist/reenum=缓存边失效后重取成功（可观测证据）
            "directionEdgeSource": edge_source,
            "instances": inst_info.get("instances"),
            "instancesVerified": bool(inst_info.get("instancesVerified")),
            "instancesSource": inst_info.get("instancesSource"),
            "instancesReadback": inst_info.get("instancesReadback"),
            "instancesReadErrors": inst_info.get("instancesReadErrors"),
            "message": "线性阵列 %d 份，间距 %s mm%s" % (
                count1, spacing1 / MM,
                "（已回读实例数）" if inst_info.get("instancesVerified") else "（份数未实测）"),
        }

    if kind == "circular":
        count = int(_need(args, "count"))
        equal_spacing = bool(args.get("equal_spacing", True))
        # 2026-12-09 修（齿轮阵列静默失败）：FeatureCircularPattern4 的 Angle 参数是
        # **总角度**，不是每份角度。40 份传 9° 会让 40 个实例全挤在 9° 扇形里，
        # 而 SW 认为这合法（rebuild 无错、特征树无错），只在体积上露馅。
        # 现在口径分开：
        #   total_angle_deg 给了 → 按总角度原样用；
        #   没给 → spacing_mm 当"每份角度"，总角度 = 每份 × count；
        #   equal_spacing=false（不等分）→ 传的就是每份角度，不再乘。
        if args.get("total_angle_deg") is not None:
            total_angle = float(args["total_angle_deg"])
            angle_deg = total_angle / float(count)
        else:
            angle_deg = float(_need(args, "spacing_mm"))  # 复用 spacing_mm 作为每份角度
            total_angle = angle_deg * float(count)

        # ── R2 参数预检（2026-12-20）──────────────────────────────────────
        # 失败样本 19 次里 15 次是 Pattern 返回空。其中最贵的一档是 count 与零件
        # 尺寸根本不匹配：每份弧长不足 0.3 mm 时单份截面宽度一定超过弧长，
        # 圆周阵列必然自相交，SW 只会白跑（流水里单次 0.4–61 s）再回空。
        # 只拦这一档"必然不可能"，宁可漏报也不误杀：阈值定在 0.3 mm 且 count ≥ 8。
        try:
            _box = sw_com.part_box_mm(doc)
            if _box and count >= 8:
                _a, _b = sorted(_box["size_mm"])[:2]
                _d = float(max(_a, _b))
                if _d > 0:
                    _arc = math.pi * _d / float(count)
                    if _arc < 0.3:
                        _maxn = int(math.floor(math.pi * _d / 0.3))
                        raise sw_com.SwError(
                            "PATTERN_PRECONDITION：count=%d 在 Ø%.1f mm 的件上每份弧长只有 "
                            "%.3f mm（< 0.3 mm）。单份截面宽度一定大于弧长，圆周阵列会自相交，"
                            "SW 建不出来。count 建议 ≤ %d（把每份弧长放到 0.3 mm 以上），"
                            "或者改用线性阵列/镜像；要更密的纹路就缩窄单份截面再试。"
                            % (count, _d, _arc, _maxn))
        except sw_com.SwError:
            raise
        except Exception as exc:  # noqa: BLE001
            log("圆周阵列参数预检跳过：%s" % exc)
        flip = bool(args.get("flip", False))
        geometry_pattern = bool(args.get("geometry_pattern", False))
        axis_name = args.get("axis") or ""

        # 本机 SW2024 实测（2026-12-08）：圆周阵列必须同时选中
        #   母特征（mark=4）+ 参考轴（mark=1，append），否则 Pattern* 返回 None。
        #   已验证的调用形状：
        #   FeatureCircularPattern4(count, angle_rad, False, "", False, equal_spacing, False)
        # 没显式轴名时从圆柱面 InsertAxis2 造一根参考轴。
        # 顺序：先造轴（_ensure_ref_axis 会清选择集）→ 选母特征 mark=4 → 选轴 mark=1(append)。
        # 2026-12-14：一次阵列多个特征（`features:[名字…]`）。
        # 为什么需要：拔模这类"依附在拉伸面上的修饰特征"单独阵列出不来，
        # 只阵列拉伸母特征又会把拔模留在第 1 份上——实测 3×120° 只加了
        # 2 根未拔模的辐条（体积差正是 2×一个梯形辐条）。SW 侧的做法是把
        # 母特征和它的拔模一起进选择集（都用 mark=4），这里补上这条路。
        seeds = []
        if seed is not None:
            seeds.append(seed)
        for extra in (args.get("features") or []):
            extra = str(extra).strip()
            if not extra:
                continue
            extra_feat = _find_feature(doc, extra)
            if extra_feat is None:
                raise _seed_not_found(doc, extra)
            seeds.append(extra_feat)
        if not seeds:
            raise sw_com.SwError("PATTERN_FAILED：圆周阵列需要 feature 或 features 指定母特征")
        axis_created = False
        if not axis_name:
            axis_name, axis_created = _ensure_ref_axis(doc)
        if not axis_name:
            raise sw_com.SwError("PATTERN_FAILED：找不到/建不出参考轴，请用 axis 传轴名")

        # 2026-12-27：独立实体凸台（如 3D18-H04 的眼环）必须走“按实体阵列”
        # （axis mark=1 + body mark=256）；按母特征 mark=4 会建出 0 实例空阵列。
        # body_pattern 默认 auto：只在确实找到只属于 seed 的独立实体时切实体阵列；
        # 合并凸台/切除/圆角等仍走原特征阵列，避免把基体一起复制。
        body_pattern_arg = args.get("body_pattern", "auto")
        if isinstance(body_pattern_arg, str):
            _bm = body_pattern_arg.strip().lower()
            if _bm in ("false", "0", "no", "off", "feature"):
                _body_mode = False
            elif _bm in ("true", "1", "yes", "on", "body"):
                _body_mode = True
            else:
                _body_mode = None  # auto
        elif body_pattern_arg is None:
            _body_mode = None
        else:
            _body_mode = bool(body_pattern_arg)
        body_seeds = []
        if len(seeds) == 1 and seed_name and _body_mode is not False:
            body_seeds = _unmerged_bodies_for_feature(doc, seed_name)
        if _body_mode is True and not body_seeds:
            raise sw_com.SwError(
                "PATTERN_BODY_NOT_FOUND：body_pattern=true 但没找到只属于 %s 的独立实体；"
                "合并凸台/切除/圆角请改用特征阵列（body_pattern=false 或不传）"
                % seed_name)
        use_body_pattern = bool(body_seeds) if _body_mode is None else bool(_body_mode and body_seeds)
        body_names = []
        if use_body_pattern:
            body_names = [str(sw_com._value(b, "Name") or "") for b in body_seeds]

        # 2026-12-16（按流水失败率改）：同一组参数"这轮空、下一轮成"在流水里很密——
        # 01:04 与 01:09 两次 count=60 完全同参，一次空一次成；01:11 又空 814 ms。
        # 根因是失败时原本直接 raise、**没清选择集**，下一次带着半套选择进来更容易再空。
        # 现在改成"每次都从干净选择集重来"，失败自动重试 attempts 次（默认 3，
        # args.attempts 可改，夹在 1..5），并把每次耗时写进回包：
        #   秒回（合计 < 6 s）多半是状态/选择集问题；
        #   每次都算几秒才空，更像几何自相交（该减 count / 缩窄截面）。
        def _sel_seeds_and_axis():
            """选母特征(mark=4) + 参考轴(mark=1, append)。返回 (ok, 失败原因)。"""
            _clear_selection(doc)
            for idx, one in enumerate(seeds):
                # 第 1 个不追加、其余 append；mark 一律 4（母特征槽位）
                if not bool(one.Select2(idx > 0, 4)):
                    return False, ("SELECT_FAILED：选不中母特征 %s"
                                   % (seed_name if idx == 0 and seed_name
                                      else str(sw_com._value(one, "Name"))))
            try:
                axis_ok = bool(doc.Extension.SelectByID2(
                    axis_name, "AXIS", 0, 0, 0, True, 1, _null_dispatch(), 0))  # mark=1, append
            except Exception:  # noqa: BLE001
                axis_ok = False
                axis_feat = _find_feature(doc, axis_name)
                if axis_feat is not None:
                    axis_ok = bool(axis_feat.Select2(False, 1))
            if not axis_ok:
                return False, "PATTERN_FAILED：选不中参考轴 %s" % axis_name
            return True, ""

        def _sel_bodies_and_axis():
            """选参考轴(mark=1) + 独立母实体(mark=256, append)。

            实体阵列顺序按 ICircularPatternFeatureData 文档：先选轴，再按
            SOLIDBODY 名称选实体（本机 SW2025 实测 axis 先 / body 后最稳；
            IBody2.Select2 要 ISelectData 不能直接传 mark，故走 Extension）。
            """
            _clear_selection(doc)
            try:
                axis_ok = bool(doc.Extension.SelectByID2(
                    axis_name, "AXIS", 0, 0, 0, False, 1, _null_dispatch(), 0))
            except Exception:  # noqa: BLE001
                axis_ok = False
            if not axis_ok:
                axis_feat = _find_feature(doc, axis_name)
                if axis_feat is not None:
                    axis_ok = bool(axis_feat.Select2(False, 1))
            if not axis_ok:
                return False, "PATTERN_FAILED：选不中参考轴 %s" % axis_name
            for idx, body_name in enumerate(body_names):
                try:
                    ok = bool(doc.Extension.SelectByID2(
                        body_name, "SOLIDBODY", 0, 0, 0, True, 256,
                        _null_dispatch(), 0))
                except Exception:  # noqa: BLE001
                    ok = False
                if not ok:
                    return False, ("SELECT_FAILED：选不中母实体 %s" % body_name)
            return True, ""

        # FeatureCircularPattern4(7 参) —— 本机验证可用；Angle 传总角度（等分时）
        pass_angle = angle_deg if not equal_spacing else total_angle
        try:
            vol_before = (sw_com.mass_properties(doc) or {}).get("volume_mm3")
        except Exception:  # noqa: BLE001
            vol_before = None

        raw_attempts = args.get("attempts")
        try:
            attempts = max(1, min(5, int(raw_attempts))) if raw_attempts not in (None, "") else 3
        except Exception:  # noqa: BLE001
            attempts = 3

        def _cleanup_auto_axis():
            """本轮自动建的参考轴在阵列失败时回滚，避免遗留 基准轴N。"""
            if not axis_created or not axis_name:
                return {"attempted": False, "removed": False}
            info = {"attempted": True, "removed": False, "axis": axis_name}
            try:
                raw_removed = sw_com.rollback(doc, [axis_name])
                info["rollbackReturned"] = raw_removed
                info["removed"] = _find_feature(doc, axis_name) is None
            except Exception as exc:  # noqa: BLE001
                info["error"] = "%s: %s" % (type(exc).__name__, exc)
            return info

        result = None
        tries = []
        try:
            for i in range(attempts):
                sel_ok, why = (_sel_bodies_and_axis() if use_body_pattern
                               else _sel_seeds_and_axis())
                if not sel_ok:
                    raise sw_com.SwError(why)  # 选不中就是硬失败，重试没意义
                started_i = time.perf_counter()
                result = fm.FeatureCircularPattern4(
                    count, math.radians(pass_angle), flip, "",
                    geometry_pattern, equal_spacing, False,
                )
                tries.append({
                    "attempt": i + 1,
                    "ms": int((time.perf_counter() - started_i) * 1000),
                    "ok": result is not None,
                })
                if result is not None:
                    break
                _clear_selection(doc)
                # R2（2026-12-20）：首次就算了几秒才回空，说明是几何问题（自相交），
                # 再试同样的参数只是重复白耗（流水里单次 0.4–61 s）。
                # 只在"秒回"（状态/选择集问题）时才值得重试。
                if tries[-1]["ms"] >= 3000:
                    break
                time.sleep(0.2)
        except sw_com.SwError as exc:
            cleanup = _cleanup_auto_axis()
            if cleanup.get("removed"):
                raise sw_com.SwError(
                    "%s；已回滚并清理本次自动创建的临时基准轴 %s"
                    % (exc, axis_name)) from exc
            raise
        finally:
            # 成没成都别把选择集留给下一个 op（这正是连续失败的来源）
            try:
                _clear_selection(doc)
            except Exception:  # noqa: BLE001
                pass
        if result is None:
            cleanup = _cleanup_auto_axis()
            axis_note = ""
            if cleanup.get("attempted"):
                if cleanup.get("removed"):
                    axis_note = "；已回滚并清理本次自动创建的临时基准轴 %s" % axis_name
                else:
                    axis_note = "；临时基准轴 %s 自动清理失败（%s）" % (
                        axis_name, cleanup.get("error") or "回读仍在特征树")
            total_ms = sum(t["ms"] for t in tries)
            if total_ms < 6000:
                shape = ("%d 次合计只花了 %d ms，更像状态问题（不是几何）：① 母特征是不是已经被别的"
                         "阵列占用了（inspect 看特征树里有没有同母特征的另一条阵列，2026-12-16 实测"
                         "Ø30 圆柱、母特征已被占时三次全空、每次仅 120–180 ms）；② 前一步是否留下了"
                         "编辑中的草图/特征" % (len(tries), total_ms))
            else:
                shape = ("%d 次合计 %d ms 才算完，更像几何自相交：减 count 或缩窄单份截面"
                         % (len(tries), total_ms))
            raise sw_com.SwError(
                "PATTERN_FAILED：FeatureCircularPattern4 返回空（count=%d，轴 %s，试了 %d 次：%s）。%s；%s%s"
                % (count, axis_name, len(tries),
                   "、".join("%d次%dms%s" % (t["attempt"], t["ms"], "" if t["ok"] else "空")
                             for t in tries),
                   _circular_pattern_hint(doc, count), shape, axis_note))
        try:
            _clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass
        vol_delta = None
        try:
            vol_after = (sw_com.mass_properties(doc) or {}).get("volume_mm3")
            if vol_before is not None and vol_after is not None:
                vol_delta = vol_after - vol_before
        except Exception:  # noqa: BLE001
            vol_after = None
        inst_info = _read_pattern_instances(result, count)
        axis_info = _ref_axis_geometry_info(doc, axis_name)
        out = {
            "ok": True,
            "op": "pattern_circular",
            "count": count,
            "angle_deg": angle_deg,
            "totalAngleDeg": total_angle,
            "anglePassedDeg": pass_angle,
            "axis": axis_name,
            "axis_created": bool(axis_created),
            "axisOriginMm": axis_info.get("originMm"),
            "axisDirection": axis_info.get("direction"),
            "axisGeometryVerified": bool(axis_info.get("verified")),
            "axisGeometry": axis_info,
            "bodyPattern": bool(use_body_pattern),
            "bodySeeds": body_names,
            "volumeBeforeMm3": round(vol_before, 3) if vol_before is not None else None,
            "volumeAfterMm3": round(vol_after, 3) if vol_after is not None else None,
            "volumeDeltaMm3": round(vol_delta, 3) if vol_delta is not None else None,
            "instances": inst_info.get("instances"),
            "instancesVerified": bool(inst_info.get("instancesVerified")),
            "instancesSource": inst_info.get("instancesSource"),
            "instancesReadback": inst_info.get("instancesReadback"),
            "instancesConsistent": inst_info.get("instancesConsistent"),
            "instancesMatchRequested": inst_info.get("instancesMatchRequested"),
            "instancesReadErrors": inst_info.get("instancesReadErrors"),
            # 每次尝试的耗时：第 1 次就成说明本来就没问题，第 2/3 次才成 =
            # 典型的"选择集残留"（流水里这类占多数），值得事后查前一步做了什么。
            "patternAttempts": tries,
            "message": "圆周阵列 %d 份，每份 %s°，总角度 %s°（轴 %s%s，%s）；%s" % (
                count, round(angle_deg, 4), round(total_angle, 4), axis_name,
                "，自动创建" if axis_created else "",
                "按实体阵列" if use_body_pattern else "按特征阵列",
                ("实例数已回读核验" if inst_info.get("instancesVerified")
                 else "份数未实测，请用体积/包围盒复核")),
        }
        if vol_delta is not None and abs(vol_delta) < 1e-6:
            # 特征建出来了但体积一点没变：实例没生成 / 全与本体重叠
            out["warning"] = ("体积没变（ΔV=0）：阵列特征建出来了但没长出几何，"
                              "实例可能全与本体重叠或没生成。" + _circular_pattern_hint(doc, count))
        if inst_info.get("instances") is not None and not inst_info.get("instancesVerified"):
            note = ("实例数回读不一致：请求 %d，回读 %r（来源 %s，读数 %s）"
                    % (count, inst_info.get("instances"), inst_info.get("instancesSource"),
                       inst_info.get("instancesReadback")))
            out["warning"] = (str(out.get("warning") or "") + "；" + note).strip("；")
        return out

    raise sw_com.SwError("BAD_REQUEST：kind 必须是 linear 或 circular，收到 %s" % kind)
    # 2027-01-01 已进行优化 fp=f3ffaf07


# ------------------------------------------------------------ 操作：孔

def feat_hole(args):
    """孔：在指定面上按点打圆孔（草图圆 + 切除几何等价，非标准件特征）。
    args: points [[x,y,z]...] 模型空间 mm；diameter_mm；face（可选，选中的面）；
    end: "through_all" | "blind"；depth_mm（blind 时必填）。
    """
    doc = _target_doc(_sw(args), args)
    points = _need(args, "points")
    diameter_mm = float(_need(args, "diameter_mm"))
    end = str(args.get("end") or "through_all")
    depth_mm = float(args.get("depth_mm") or 0)

    # 在 front 平面（z=0）上建草图 + 画圆：sw_com.sketch 已经做 InsertSketch。
    # points 是模型空间 mm；front 面草图坐标与 model 空间 x/y 一致（z=0）。
    entities = []
    for p in points:
        cx, cy, cz = p[0], p[1], p[2]
        entities.append({
            "type": "circle",
            "center": [cx, cy, 0.0],
            "diameter": diameter_mm,
        })
    # sw_com.sketch 成功时返回 {"op","on","name",...}（没有 ok 键），失败直接抛异常。
    # 用 .get("ok") 判断会把成功误判成失败（报 "...失败 None"）。
    try:
        sketch_result = sw_com.sketch(doc, "front", entities)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("SKETCH_FAILED：sw_com.sketch 失败 %s" % exc)
    sketch_name = sketch_result.get("name") or "Sketch1"

    # 然后 extrude cut 穿透。
    # 本机 SW2024 实测：through_all 的 FeatureCut4 仍要求 depth 参数非 0，
    # 传 0 会 COM_NULL（build op 的默认 depth=10 才能生成特征）。
    if end == "blind":
        cut_depth = depth_mm
    else:
        cut_depth = depth_mm if depth_mm > 0 else 10.0
    end_mode = "blind" if end == "blind" else "through_all"
    # sw_com.extrude 成功时返回 {"op","name",...}（没有 ok 键），失败直接抛异常。
    try:
        result = sw_com.extrude(doc, sketch_name, cut_depth, end=end_mode, cut=True, merge=True)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("HOLE_FAILED：extrude cut 失败 %s" % exc)

    return {
        "ok": True,
        "op": "hole",
        "holes": len(points),
        "diameter_mm": diameter_mm,
        "end": end,
        "message": "打了 %d 个直径 %s mm 的孔（%s）" % (len(points), diameter_mm, end),
    }


# ------------------------------------------------------------ 操作：螺旋线

HELIX_HEIGHT_TYPES = {
    # SolidWorks.Interop.swconst.swHelixDefinedBy_e
    # （2026-12-12 用安装目录下的 SolidWorks.Interop.swconst.dll
    #   反射核对，旧表把 0 和 2 写反了，见 CHANGELOG [0.1.5] 续 · 2026-12-12）
    0: "pitch_rev",      # 螺距 + 圈数（高度由二者算出）
    1: "height_rev",     # 高度 + 圈数（螺距由二者算出）
    2: "height_pitch",   # 高度 + 螺距（圈数由二者算出）
    3: "spiral",         # 涡状线：平面螺旋，按 螺距（每圈径向增量）+ 圈数
}


def _helix_numbers(height_mm, pitch_mm, rev, height_type):
    """按 height_type 补齐三个量，返回 (height_m, pitch_m, revolutions)。

    SW 的 InsertHelix 三个参数一次性传，未参与定义的那个值由另外两个推出；
    这里先自己算好，保证回包里能报出实际生效的高度/螺距/圈数。
    """
    h = None if height_mm in (None, "") else float(height_mm)
    p = None if pitch_mm in (None, "") else float(pitch_mm)
    r = None if rev in (None, "") else float(rev)

    if height_type == 0:      # 螺距 + 圈数
        if p is None or r is None:
            raise sw_com.SwError("BAD_REQUEST：height_type=0（螺距+圈数）必须给 pitch_mm 和 revolutions")
        if p <= 0 or r <= 0:
            raise sw_com.SwError("BAD_REQUEST：pitch_mm 与 revolutions 必须 > 0")
        h = p * r
    elif height_type == 1:    # 高度 + 圈数
        if h is None or r is None:
            raise sw_com.SwError("BAD_REQUEST：height_type=1（高度+圈数）必须给 height_mm 和 revolutions")
        if r <= 0:
            raise sw_com.SwError("BAD_REQUEST：revolutions 必须 > 0")
        p = h / r
    elif height_type == 2:    # 高度 + 螺距
        if h is None or p is None:
            raise sw_com.SwError("BAD_REQUEST：height_type=2（高度+螺距）必须给 height_mm 和 pitch_mm")
        if p <= 0:
            raise sw_com.SwError("BAD_REQUEST：pitch_mm 必须 > 0")
        r = h / p
    elif height_type == 3:    # 涡状线：螺距 + 圈数（高度不参与求解，只为回包可读）
        if p is None:
            raise sw_com.SwError("BAD_REQUEST：height_type=3（涡状线）必须给 pitch_mm")
        if r is None:
            r = 1.0
        if p <= 0 or r <= 0:
            raise sw_com.SwError("BAD_REQUEST：涡状线的 pitch_mm 与 revolutions 必须 > 0")
        h = p * r
    else:
        raise sw_com.SwError("BAD_REQUEST：height_type 只认 0/1/2/3（%r）" % (height_type,))

    if h <= 0:
        raise sw_com.SwError("BAD_REQUEST：算出的高度是 %s mm，必须 > 0" % h)
    return h * MM, p * MM, r


def _select_sketch(doc, name):
    """按名字选中一张草图（SelectByID2 的 Callout 只认空 VT_DISPATCH）。"""
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    try:
        return bool(doc.Extension.SelectByID2(
            str(name), "SKETCH", 0, 0, 0, False, 0, sw_com.empty_dispatch(), 0))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("SELECT_FAILED：选草图 %s 出错 %s" % (name, exc))


def _part_box_mm(doc):
    """GetPartBox 的毫米包围盒（曲线件没有实体，读不了质量属性，只能用它）。

    **返回布局是 min/max 三元组**：`[minX, minY, minZ, maxX, maxY, maxZ]`
    （2026-12-10 踩过：按 xmin/xmax,ymin/ymax,zmin/zmax 交错读会算出
    0×10×40 这种怪尺寸）。
    """
    try:
        box = list(doc.GetPartBox(True) or [])
    except Exception:  # noqa: BLE001
        return None
    if len(box) != 6:
        return None
    mn = [float(v) / MM for v in box[0:3]]
    mx = [float(v) / MM for v in box[3:6]]
    return {
        "min_mm": mn,
        "max_mm": mx,
        "size_mm": [mx[i] - mn[i] for i in range(3)],
    }


def feat_sweep_cut(args):
    """扫掠切除（扫掠刀体减料），参数与 SW「切除-扫描」面板对齐。args:

    profile: 草图名（默认）或实体名（配 profile_type="solid"）
    profile_type: sketch（默认）/ circular（圆形轮廓）/ solid（实体轮廓）
    circular_diameter_mm: 圆形轮廓的直径（profile_type=circular 时必给）
    path: 路径，草图名或曲线特征名（螺旋线走 REFERENCECURVES）
    guides: 引导线名字列表（选择时 mark=4）
    merge_smooth: 合并平滑的面
    start_matching / end_matching: 起始/结束处相切类型，0 无 / 1 相切 / 2 垂直
    thin / thickness_mm / thickness2_mm / thin_type: 薄壁特征
    twist / twist_angle_deg: 扭转控制 / 扭转角度
    keep_tangency / advanced_smoothing / alignment / path_align / direction: 其它勾选

    例：`{"op":"feat_sweep_cut","profile":"草图6","path":"螺旋线/涡状线2"}`
        `{"op":"feat_sweep_cut","profile_type":"circular","circular_diameter_mm":3,
           "path":"螺旋线/涡状线1"}`
    回包带 `removed_mm3`（切掉多少料），空切会直接报 SWEEP_CUT_EMPTY。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    guides = args.get("guides")
    if isinstance(guides, str):
        guides = [guides]
    # 扭转档：统一由 sw_com._sweep_twist_options 归一化（True→8；有角度无档位→8）。
    # 旧注释：2026-12-16 从 swconst.tlb 导出，swTwistControlConstantTwistAlongPath = 8。
    # 之前一直传 1..3（那是 FollowPath / KeepNormalConstant / 带引导线的档位），
    # 直线路径上这几种跟"无扭转"几何完全相同，所以体积一模一样，被误判成"参数无效"。
    twist = args.get("twist", 0)
    twist_deg = args.get("twist_angle_deg", 0.0)
    return sw_com.sweep_cut(
        doc,
        profile=str(args.get("profile") or ""),
        path=str(args.get("path") or ""),
        thin=bool(args.get("thin", False)),
        thickness_mm=float(args.get("thickness_mm", args.get("thickness", 0.0)) or 0.0),
        thickness2_mm=float(args.get("thickness2_mm", args.get("thickness2", 0.0)) or 0.0),
        thin_type=int(args.get("thin_type", 0) or 0),
        profile_type=str(args.get("profile_type") or "sketch"),
        circular_diameter_mm=float(args.get("circular_diameter_mm", 0.0) or 0.0),
        guides=guides or [],
        merge_smooth=bool(args.get("merge_smooth", False)),
        start_matching=int(args.get("start_matching", 0) or 0),
        end_matching=int(args.get("end_matching", 0) or 0),
        twist=twist,
        twist_angle_deg=twist_deg,
        keep_tangency=bool(args.get("keep_tangency", False)),
        advanced_smoothing=bool(args.get("advanced_smoothing", False)),
        alignment=bool(args.get("alignment", False)),
        path_align=int(args.get("path_align", 0) or 0),
        propagate=bool(args.get("propagate", True)),
        feat_scope=bool(args.get("feat_scope", True)),
        auto_select=bool(args.get("auto_select", True)),
        direction=int(args.get("direction", 0) or 0),
    )


def feat_helix(args):
    """螺旋线/涡状线（曲线特征，不是实体）。args:
    sketch: 已存在的草图名（草图里得有一条圆或圆弧）；给了 diameter_mm 时可省略
    diameter_mm: 没有现成草图时，自己建一张圆草图（配 plane，默认 front）
    plane: diameter_mm 模式下画草图的基准面，默认 front
    height_mm / pitch_mm / revolutions: 三个量按 height_type 取两个
    height_type: 0=螺距+圈数 / 1=高度+圈数 / 2=高度+螺距 / 3=涡状线（平面螺旋）
    clockwise: True=左旋，默认 False（右旋）
    reversed: 从草图反向长，默认 False
    taper_angle_deg: 锥度角（0=圆柱螺旋），默认 0
    taper_outward / taper_inward: 锥度方向，默认 False
    start_angle_deg: 起始角（涡状线常用 180° 做左右对称），默认 0

    返回里的 startPointMm 是螺旋线起点（模型坐标 mm），直接喂
    `sw_forge_ref_plane(curve=<特征名>, point=startPointMm)` 就能拿到
    垂直于曲线的轮廓面，再 sketch + sweep 就是真弹簧/螺纹。

    ── 2026-12-10 实测（本机 SW2024）────────────────────────────────────
    `IModelDoc2.InsertHelix(Reversed, Clockwise, Tapered, Outward,
    Helixdef, Height, Pitch, Revolutions, TaperAngle, StartAngle)` 十个参数，
    全 double 用米/弧度。选中草图后直接调，返 **None**，特征名 `螺旋线/涡状线1`。

    ── 2026-12-12 修正（0.1.6）─────────────────────────────────────────
    旧实现把第 3/4 参当成"拔模朝外/朝内"、把 `radians(taper)` 放到第 10 位，
    且把 Helixdef 的 0 与 2 记反。真实含义是：第 3 参 Tapered=是否带锥度，
    第 4 参 Outward=锥度朝外，第 9 参 TaperAngle，第 10 参 StartAngle。
    Helixdef 取值见 `HELIX_HEIGHT_TYPES`（3=涡状线）。

    两个坑：
    1. **曲线件读不到质量属性**（`COM_NULL：读不到质量属性`），验收只能靠
       `GetPartBox` 的包围盒 + 特征树类型，别用 `geometry_snapshot`。
    2. 选完草图后**再读特征树会阻塞**（同拔模/sweep 那个毛病）。所以 `before`
       在选中之前取，调用后先 `ClearSelection2` 再读一次树做差集。
    3. **曲线件不能被镜像特征镜像**（`InsertMirrorFeature2` 静默返回 None，
       还会把本特征重解成默认值）。要左右对称请走「草图内 转换实体引用 +
       镜像实体」，见 `docs/关于紧箍咒的经验总结报告.md`。
    """
    doc = _target_doc(_sw(args), args)
    height_type = int(args.get("height_type", 0))
    if height_type not in HELIX_HEIGHT_TYPES:
        raise sw_com.SwError("BAD_REQUEST：height_type 只认 0/1/2/3（0=螺距+圈数, 1=高度+圈数, "
                             "2=高度+螺距, 3=涡状线）（%r）" % (height_type,))

    height_m, pitch_m, rev = _helix_numbers(
        args.get("height_mm"), args.get("pitch_mm"), args.get("revolutions"), height_type)

    diameter_mm = args.get("diameter_mm")
    plane = str(args.get("plane") or "front")
    sketch_name = args.get("sketch")
    start_mm = None

    if diameter_mm not in (None, ""):
        d = float(diameter_mm)
        if d <= 0:
            raise sw_com.SwError("BAD_REQUEST：diameter_mm 必须 > 0")
        sk = sw_com.sketch(doc, on=plane, entities=[
            {"type": "circle", "center": [0, 0], "radius": d / 2.0}])
        sketch_name = sk["name"]
        # 螺旋线从草图 X 轴（起始角 0）那个点长起——算出它的模型坐标，
        # 下一步 `sw_forge_ref_plane(curve=…, point=startPointMm)` 正好要这个点。
        if sk.get("transform"):
            try:
                start_mm = sw_com._sketch_to_model(
                    sk["transform"], [[d / 2.0, 0.0, 0.0]])[0]
            except Exception:  # noqa: BLE001
                start_mm = None
    if not sketch_name:
        raise sw_com.SwError("BAD_REQUEST：给 sketch（已有草图名）或 diameter_mm（自建圆草图）")

    # before 必须在选草图之前读（选完之后读树会阻塞）。
    before = set(n for n, _k, _f in sw_com.tree_items(doc))

    if not _select_sketch(doc, sketch_name):
        raise sw_com.SwError("SELECT_FAILED：选不上草图 %s" % sketch_name)

    taper_deg = float(args.get("taper_angle_deg") or 0.0)
    start_deg = float(args.get("start_angle_deg") or 0.0)
    taper_on = bool(taper_deg) or bool(args.get("taper_outward")) or bool(args.get("taper_inward"))
    try:
        r = doc.InsertHelix(
            bool(args.get("reversed", False)),
            bool(args.get("clockwise", False)),
            taper_on,                                   # Tapered：是否带锥度
            bool(args.get("taper_outward", False)),      # Outward：锥度朝外
            height_type, height_m, pitch_m, rev,
            math.radians(taper_deg),                     # TaperAngle
            math.radians(start_deg))                     # StartAngle
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("HELIX_FAILED：InsertHelix 抛异常 %s" % exc)

    # 调用后先清选择集，再读树——避免选择集挂树上导致读树阻塞。
    _clear_selection(doc)

    new_items = [(n, k) for n, k, _f in sw_com.tree_items(doc) if n not in before]
    name = ""
    kind = ""
    for n, k in new_items:
        if "螺旋线" in n or (k or "").lower().endswith("helix"):
            name, kind = n, k
            break
    if not name:
        raise sw_com.SwError(
            "HELIX_FAILED：InsertHelix 返回 %r，但特征树里没看到螺旋线特征（新增 %s）"
            % (r, [n for n, _k in new_items]))

    return {
        "ok": True,
        "op": "helix",
        "sketch": sketch_name,
        "heightMm": round(height_m / MM, 6),
        "pitchMm": round(pitch_m / MM, 6),
        "revolutions": round(rev, 6),
        "heightType": height_type,
        "heightTypeName": HELIX_HEIGHT_TYPES[height_type],
        "clockwise": bool(args.get("clockwise", False)),
        "taperAngleDeg": taper_deg,
        "startAngleDeg": start_deg,
        "feature": name,
        "featureType": kind,
        "startPointMm": [round(v, 6) for v in start_mm] if start_mm else None,
        "partBoxMm": _part_box_mm(doc),
        "message": "螺旋线 %s 已建：高 %s mm，螺距 %s mm，%s 圈（%s）"
                   % (name, round(height_m / MM, 4), round(pitch_m / MM, 4),
                      round(rev, 4), HELIX_HEIGHT_TYPES[height_type]),
    }
    # 2027-01-01 已进行优化 fp=ec6205a8


# ------------------------------------------------------------ 操作：特征编辑

# swSetValueInConfiguration_e（与 ops_param 同一组常量）
SET_THIS_CONFIG = 1
SET_ALL_CONFIGS = 2
SET_SPECIFIC_CONFIG = 3

# swDimensionType_e
SW_DIM_ANGULAR = 3

# 统一特征编辑策略表：每类「新建特征」在这里登记可编辑字段与尺寸名。
# 现有新建入口保持不变；编辑统一走 feat_edit，按 GetTypeName2 分发到策略。
# 字段名优先沿用旧 feat_edit 的 radius / width，同时接受 *_mm 别名（与新建工具对齐）。
_EDIT_STRATEGIES = (
    {
        "key": "fillet",
        "label": "圆角",
        "exact": (),
        "contains": ("fillet",),
        "fields": (
            {"name": "radius", "aliases": ("radius", "radius_mm"), "dim": "D1",
             "unit": "mm", "positive": True, "label": "圆角半径"},
        ),
    },
    {
        "key": "chamfer",
        "label": "倒角",
        "exact": (),
        "contains": ("chamfer",),
        "fields": (
            {"name": "width", "aliases": ("width", "width_mm"), "dim": "D1",
             "unit": "mm", "positive": True, "label": "倒角宽度"},
        ),
    },
    {
        "key": "shell",
        "label": "抽壳",
        "exact": ("shell",),
        "contains": ("shell",),
        "fields": (
            {"name": "thickness", "aliases": ("thickness", "thickness_mm"), "dim": "D1",
             "unit": "mm", "positive": True, "label": "抽壳厚度"},
        ),
    },
    {
        "key": "extrude",
        "label": "拉伸/切除",
        # 本机 GetTypeName2 实测凸台-拉伸1 为 Extrusion；切除可能是 ICE / Cut / Cut-Extrude。
        # 用精确集合避免把 Cut-Sweep 之类误判为拉伸切除。
        "exact": ("extrusion", "extrude", "boss", "boss-extrude", "cut", "ice",
                  "cut-extrude", "extrudedcut"),
        "contains": ("extrusion", "extrude"),
        "fields": (
            {"name": "depth", "aliases": ("depth", "depth_mm"), "dim": "D1",
             "unit": "mm", "positive": True, "label": "拉伸/切除深度"},
        ),
    },
    {
        "key": "base_flange",
        "label": "钣金基体法兰",
        # 2026-12-23 P0 实机（SW2024 SP0.1）：本机基体法兰 GetTypeName2=SMBaseFlange，
        # GetDefinition 返回 IBaseFlangeFeatureData；须改基体法兰特征本身（改外层
        # SheetMetal 文件夹特征的 Thickness 几何不变）。AccessSelections 后改
        # Thickness(米) + ModifyDefinition 可真正驱动体积/包围盒。
        # 仅支持厚度；折弯半径/折弯系数/止裂槽等其它字段本轮不开放。
        "exact": ("smbaseflange",),
        "contains": (),
        "custom": "base_flange_data",
        "fields": (
            {"name": "thickness", "aliases": ("thickness", "thickness_mm"),
             "dim": "BaseFlange.Thickness", "unit": "mm", "positive": True,
             "label": "钣金基体法兰厚度"},
        ),
    },
    {
        "key": "surface_revolve",
        "label": "旋转曲面",
        # 2026-12-23 P0 实机（SW2024 SP0.1）：本机旋转曲面 GetTypeName2=RevolvRefSurf，
        # GetDefinition 返回 ISurfRevolveFeatureData；AccessSelections 后
        # SetRevolutionAngle(True, 弧度) + ModifyDefinition 可真正驱动曲面几何。
        # 先走 exact 精确匹配，避免被 revolve 策略的 contains=(revolv,) 抢走。
        "exact": ("revolvrefsurf",),
        "contains": (),
        "custom": "surface_revolve_data",
        "fields": (
            {"name": "angle", "aliases": ("angle", "angle_deg"),
             "dim": "SurfaceRevolve.Angle", "unit": "deg", "positive": True,
             "max": 360.0, "label": "旋转曲面角度"},
        ),
    },
    {
        "key": "revolve",
        "label": "旋转",
        # 本机 GetTypeName2 实测旋转1 为 Revolution；薄壁/切除旋转可能落到 Revolve/RevolveThin。
        "exact": ("revolution", "revolve", "revolved", "revolve_thin", "revolve-cut"),
        "contains": ("revolv", "revolution"),
        "fields": (
            {"name": "angle", "aliases": ("angle", "angle_deg"), "dim": "D1",
             "unit": "deg", "positive": True, "max": 360.0, "label": "旋转角度"},
        ),
    },
    {
        "key": "draft",
        "label": "拔模",
        # 本机 SW2024 SP0.1 实测：InsertMultiFaceDraft 建出的特征类型为 Draft，
        # 拔模角是 D1@拔模N（SystemValue 为弧度；IDimension.GetType() 返回 1，
        # 与 Revolution 同类，feat_edit 的 deg 校验放行 1/3/None）。
        # 该特征 GetDefinition 返回“找不到成员”，中性面/方向/拔模面没有可改写的
        # 定义对象，因此编辑策略只开放拔模角；方向/中性面需重建特征。
        "exact": ("draft", "multifacedraft"),
        "contains": ("draft",),
        "fields": (
            {"name": "angle", "aliases": ("angle", "angle_deg"), "dim": "D1",
             "unit": "deg", "positive": True, "max": 90.0, "max_exclusive": True,
             "label": "拔模角度"},
        ),
    },
    {
        "key": "linear_pattern",
        "label": "线性阵列",
        # 2026-12-21 F2 实机（SW2024 SP0.1）：FeatureLinearPattern4 建出的特征
        # GetTypeName2=LPattern，GetDefinition/GetFirstDisplayDimension 均不可用；
        # 但 IDimension 可直接读写且 SetSystemValue3 生效：
        #   D1@阵列(线性)N = 份数（int，GetType=2，SystemValue=3.0）；
        #   D3@阵列(线性)N = 第一方向间距（mm，GetType=0，SystemValue=0.02）。
        "exact": ("lpattern", "linearpattern", "linear_pattern"),
        "contains": ("lpattern",),
        "fields": (
            {"name": "count", "aliases": ("count", "instances"), "dim": "D1",
             "unit": "count", "positive": True, "integer": True, "min": 2,
             "label": "阵列份数"},
            {"name": "spacing", "aliases": ("spacing_mm", "spacing", "distance_mm", "distance"),
             "dim": "D3", "unit": "mm", "positive": True, "label": "阵列间距"},
        ),
    },
    {
        "key": "circular_pattern",
        "label": "圆周阵列",
        # 本机 SW2024 SP0.1 实测：FeatureCircularPattern4 建出 CirPattern；
        #   D1@阵列(圆周)N = 份数（int，GetType=2，SystemValue=4.0）；
        #   D3@阵列(圆周)N = 角度（GetType=1，SystemValue=2π 弧度 = 360°）。
        # 等分模式（feat_pattern 默认 equal_spacing=True）下 D3 是总角度，改小后
        # 实例在总角度内重新均布；不等分模式下同一尺寸代表每份间隔。
        # 方向/轴/翻转/等分开关/几何图案不在 D 尺寸里，需重建。
        "exact": ("cirpattern", "circularpattern", "circular_pattern"),
        "contains": ("cirpattern",),
        "fields": (
            {"name": "count", "aliases": ("count", "instances"), "dim": "D1",
             "unit": "count", "positive": True, "integer": True, "min": 2,
             "label": "阵列份数"},
            {"name": "angle", "aliases": ("total_angle_deg", "totalAngleDeg", "total_angle",
                                           "angle_deg", "angle", "range_deg", "range",
                                           "spacing_deg"),
             "dim": "D3", "unit": "deg", "positive": True, "max": 360.0,
             "label": "阵列角度"},
        ),
    },
    {
        "key": "helix",
        "label": "螺旋线/涡状线",
        # 2026-12-21 F8 实机（SW2024 SP0.1）：Helix 没有可改高度/螺距/圈数的 D 尺寸
        # （GetFirstDisplayDimension 只有一个 D7=起始角/0 值，GetType=1 角度类），
        # 三个建模参数在 IFeature.GetDefinition() 返回的 IHelixFeatureData 里：
        #   DefinedBy(0 螺距+圈数 / 1 高度+圈数 / 2 高度+螺距 / 3 涡状线)，
        #   Height(m) / Pitch(m) / Revolution(圈)，ModifyDefinition 后 SW 按
        #   DefinedBy 自动重算被派生的一量（如 2 模式设 Pitch/Height，Revolution 跟随；
        #   0 模式改 Height 会被忽略）。不能套 IDimension.SetSystemValue3，走 custom。
        "exact": ("helix",),
        "contains": ("helix", "spiral"),
        "custom": "helix_data",
        "fields": (
            {"name": "height", "aliases": ("height", "height_mm"), "dim": "HelixData.Height",
             "unit": "mm", "positive": True, "label": "螺旋线高度"},
            {"name": "pitch", "aliases": ("pitch", "pitch_mm"), "dim": "HelixData.Pitch",
             "unit": "mm", "positive": True, "label": "螺旋线螺距"},
            {"name": "revolutions", "aliases": ("revolutions", "revolution", "rev", "turns"),
             "dim": "HelixData.Revolution", "unit": "count", "positive": True,
             "label": "螺旋线圈数"},
        ),
    },
    {
        "key": "hole_wizard",
        "label": "异型孔向导(HoleWzd)",
        # 2026-12-21 F9 实机（SW2024 SP0.1）：HoleWzd 的 GetDefinition 返回
        # IWizardHoleFeatureData2（不是单一 D 尺寸），参数在定义对象里：
        #   - 螺纹孔：盲孔 TapDrillDiameter/TapDrillDepth，通孔 ThruTapDrillDiameter/
        #     ThruTapDrillDepth，ThreadDepth/ThreadDiameter；规格变更走 ChangeStandard。
        #   - 柱形沉孔：CounterBoreDiameter/CounterBoreDepth；锥形沉孔：
        #     CounterSinkDiameter/CounterSinkAngle（弧度）；主孔盲孔 HoleDiameter/HoleDepth，
        #     通孔 ThruHoleDiameter/ThruHoleDepth。
        # 统一走 AccessSelections → 改字段/ChangeStandard → ModifyDefinition → 重建；
        # 不套 IDimension.SetSystemValue3，仅支持 scope=current。
        "exact": ("holewzd",),
        "contains": ("holewzd",),
        "custom": "hole_wizard_data",
        "fields": (
            {"name": "size", "aliases": ("size", "fastener_size", "thread_size", "spec"),
             "dim": "HoleWizard.FastenerSize", "unit": "text",
             "label": "螺纹/紧固件规格"},
            {"name": "diameter",
             "aliases": ("diameter", "diameter_mm"),
             "dim": "HoleWizard.Diameter", "unit": "mm", "positive": True,
             "label": "主孔径/底孔径"},
            {"name": "depth",
             "aliases": ("depth", "depth_mm"),
             "dim": "HoleWizard.Depth", "unit": "mm", "positive": True,
             "label": "盲孔深度"},
            {"name": "thread_depth",
             "aliases": ("thread_depth", "thread_depth_mm"),
             "dim": "HoleWizard.ThreadDepth", "unit": "mm", "positive": True,
             "label": "螺纹深度"},
            {"name": "counterbore_diameter",
             "aliases": ("counterbore_diameter", "counterbore_diameter_mm",
                         "cb_diameter", "cb_diameter_mm"),
             "dim": "HoleWizard.CounterBoreDiameter", "unit": "mm", "positive": True,
             "label": "柱形沉孔直径"},
            {"name": "counterbore_depth",
             "aliases": ("counterbore_depth", "counterbore_depth_mm",
                         "cb_depth", "cb_depth_mm"),
             "dim": "HoleWizard.CounterBoreDepth", "unit": "mm", "positive": True,
             "label": "柱形沉孔深度"},
            {"name": "countersink_diameter",
             "aliases": ("countersink_diameter", "countersink_diameter_mm",
                         "cs_diameter", "cs_diameter_mm"),
             "dim": "HoleWizard.CounterSinkDiameter", "unit": "mm", "positive": True,
             "label": "锥形沉孔直径"},
            {"name": "countersink_angle",
             "aliases": ("countersink_angle", "countersink_angle_deg",
                         "cs_angle", "cs_angle_deg"),
             "dim": "HoleWizard.CounterSinkAngle", "unit": "deg", "positive": True,
             "max": 180.0, "max_exclusive": True,
             "label": "锥形沉孔角度"},
        ),
    },
    {
        "key": "sweep",
        "label": "扫描/扫描切除",
        # 2026-12-22 F5 实机（SW2024 SP0.1）：扫描成实体 GetTypeName2=Sweep、
        # 扫描切除 GetTypeName2=SweepCut；GetDefinition 均返回 ISweepFeatureData：
        #   CircularProfile/CircularProfileDiameter（圆形轮廓，米；仅圆形轮廓有值），
        #   TwistControlType + GetTwistAngle/SetTwistAngle（弧度；扭转角，常扭转=8），
        #   其余 Merge/AdvancedSmoothing/切向/方向/引导线/薄壁等为辅助开关或引用对象。
        # 实机 ModifyDefinition：圆形直径 4→6mm、扭转 0→0.5rad 均可改且回读一致。
        "exact": ("sweep", "sweepcut"),
        "contains": (),
        "custom": "sweep_data",
        "fields": (
            {"name": "diameter",
             "aliases": ("diameter", "diameter_mm", "circular_diameter_mm", "circular_diameter"),
             "dim": "Sweep.CircularProfileDiameter", "unit": "mm", "positive": True,
             "label": "圆形轮廓直径"},
            {"name": "twist_angle",
             "aliases": ("twist_angle", "twist_angle_deg", "twist_deg", "twist"),
             "dim": "Sweep.TwistAngle", "unit": "deg",
             "label": "扭转角度"},
        ),
    },
    {
        "key": "dome",
        "label": "圆顶",
        # 2026-12-21 F6 实机（SW2024 SP0.1）：InsertDome 建出 Dome；
        #   D1@圆顶N = 圆顶高度（mm，GetType=0，SystemValue=0.005 m = 5 mm）。
        # 反向/椭圆/目标面不在 D 尺寸里，需重建。
        "exact": ("dome",),
        "contains": ("dome",),
        "fields": (
            {"name": "height", "aliases": ("height", "height_mm"), "dim": "D1",
             "unit": "mm", "positive": True, "label": "圆顶高度"},
        ),
    },
)

# 已登记但暂未接入编辑策略的新建特征：给出明确原因，不冒充支持。
_EDIT_UNSUPPORTED = (
    {"key": "pattern", "label": "阵列", "contains": ("pattern",),
     "reason": "只接入了线性阵列（LPattern）和圆周阵列（CirPattern）的份数与间距/角度；"
               "其他阵列（草图驱动/表格驱动/填充等）需重建"},
    {"key": "hole", "label": "孔/异型孔", "contains": ("holewzd", "holewizard", "hole"),
     "reason": "HoleWzd（异型孔向导）已接入统一编辑；其他孔/旧式孔特征请按实际生成的树特征类型处理或重建"},
    {"key": "sweep", "label": "其他扫描", "contains": ("sweep",),
     "reason": "Sweep/SweepCut 已接入统一编辑（圆形轮廓直径、扭转角）；曲面扫描或其他扫描变体暂未接入，请删除重建"},
    {"key": "loft", "label": "放样", "contains": ("loft", "blend"), "rebuild": True,
     "reason": "放样为非标量定义特征：由截面草图/引导线/中心线/起止约束定义，无独立主控标量尺寸"
               "（本机 GetTypeName2 实测为 Blend；ILoftFeatureData 的 Merge/AdvancedSmoothing/"
               "StartTangentLength/StartConstraintDraftAngle 可写且回读稳定，但简单放样体积/包围盒不变；"
               "截面/引导曲线为对象数组，切向/拔模/薄壁需配套引用，均非单一标量）；"
               "请删除原特征后按新定义重建"},
    {"key": "flex", "label": "弯曲", "contains": ("flex", "bending"), "rebuild": True,
     "reason": "弯曲为非标量定义特征（本机 GetTypeName2 实测为 Bending）；"
               "IFeature.GetDefinition/GetSpecificFeature2/GetChildren 均为空，无 IFlexFeatureData 或专用数据对象可用；"
               "D1@弯曲N/D2@弯曲N 尺寸虽可 SetSystemValue3 写入并回读，但重建后包围盒/体积不变（不驱动几何）；"
               "变形类型/角度/轴/三重轴原点/修剪距离/粗硬边线均无标量编辑入口，请删除原特征后用 feat_flex 按新定义重建"},
    {"key": "thread", "label": "螺纹", "contains": ("thread",),
     "reason": "螺纹/装饰螺纹参数在螺纹定义里，不是单一 D 尺寸"},
    {"key": "sketch", "label": "草图", "contains": ("profilefeature",),
     "reason": "草图不是建模特征，改草图尺寸请用 sw_param_set 或草图编辑工具"},
    {"key": "mirror", "label": "镜像", "contains": ("mirror",), "rebuild": True,
     "reason": "镜像为非标量定义特征（镜像面/源特征/实体），无独立标量尺寸，请删除原特征后按新定义重建"},
    {"key": "split_line", "label": "分割线", "contains": ("splitline", "split_line"), "rebuild": True,
     "reason": "分割线为非标量定义特征（投影/轮廓面），无独立标量尺寸，请删除原特征后按新定义重建"},
    {"key": "project_curve", "label": "投影曲线", "contains": ("project", "projectioncurve"), "rebuild": True,
     "reason": "投影曲线为非标量定义特征（草图/投影面），无独立标量尺寸，请删除原特征后按新定义重建"},
    {"key": "move_body", "label": "移动/复制实体", "contains": ("movecopybody", "movecopy"), "rebuild": True,
     "reason": "移动/复制实体为非标量定义特征（实体选择/平移或旋转/旋转中心/复制份数），无独立标量尺寸，"
               "请删除原特征后用 feat_move_body 按新定义重建"},
    {"key": "surface", "label": "曲面特征", "contains": ("surf", "surface"),
     "reason": "仅旋转曲面（RevolvRefSurf）角度已接入；其他曲面特征编辑策略未接入"},
    {"key": "sheet_metal", "label": "钣金特征",
     "contains": ("sheetmetal", "baseflange", "edgeflange", "flatpattern",
                  "miterflange", "hem", "jog", "processbend", "sketchbend"),
     "reason": "仅基体法兰（SMBaseFlange）厚度已接入；其他钣金特征编辑策略未接入"},
)


def _edit_supported_summary():
    parts = []
    for st in _EDIT_STRATEGIES:
        names = []
        for f in st["fields"]:
            names.append("/".join(f["aliases"]))
        parts.append("%s(%s)" % (st["label"], ", ".join(names)))
    return "；".join(parts)


def _edit_match_strategy(kind):
    low = str(kind or "").strip().lower()
    if not low:
        return None
    # 精确类型名优先，避免例如 RevolvRefSurf 被 revolve 的 contains=("revolv",) 抢走。
    for st in _EDIT_STRATEGIES:
        if low in st.get("exact", ()):
            return st
    for st in _EDIT_STRATEGIES:
        if any(tok in low for tok in st.get("contains", ())):
            return st
    return None


def _edit_unsupported_reason(kind):
    low = str(kind or "").strip().lower()
    for item in _EDIT_UNSUPPORTED:
        if any(tok in low for tok in item.get("contains", ())):
            return item["label"], item["reason"]
    return None, None


def _edit_unsupported_is_rebuild(kind):
    """@brief 判断不支持项是否应直接给出删除重建指引。"""
    low = str(kind or "").strip().lower()
    for item in _EDIT_UNSUPPORTED:
        if any(tok in low for tok in item.get("contains", ())):
            return bool(item.get("rebuild"))
    return False


def _edit_feature_type(feat):
    for attr in ("GetTypeName2", "GetTypeName"):
        try:
            val = sw_com._value(feat, attr)
            if val:
                return str(val)
        except Exception:  # noqa: BLE001
            continue
    return ""


def _edit_dim_type(dim):
    try:
        val = sw_com._value(dim, "GetType")
        if val is not None:
            return int(val)
    except Exception:  # noqa: BLE001
        pass
    return None


def _edit_configs(doc):
    return sw_com.doc_configs(doc)


def _edit_active_config(doc):
    return sw_com.doc_config(doc)


def _edit_config_array(name):
    return sw_com.config_variant(name)


def _edit_read_si(dim, config_name, active_name=""):
    """读指定配置的尺寸系统值：共用 sw_com 的 GetSystemValue2 回退链。"""
    try:
        return sw_com.read_dim_config_si(dim, config_name, active_name)
    except sw_com.SwError as exc:
        raise sw_com.SwError("EDIT_FAILED：%s" % exc) from exc


def _edit_resolve_scope(doc, scope):
    """返回 (which-configs 常量, 写入用配置数组, scope 标签, 目标配置名列表, 活动配置名)。"""
    raw = str(scope or "current").strip()
    configs = _edit_configs(doc)
    active = _edit_active_config(doc)
    if raw in ("", "current"):
        return SET_THIS_CONFIG, None, "current", ([active] if active else []), active
    if raw == "all":
        return SET_ALL_CONFIGS, None, "all", list(configs), active
    if raw not in configs:
        raise sw_com.SwError(
            "BAD_REQUEST：scope=%s 既不是 current/all，也不是已有配置（现有：%s）"
            % (raw, ", ".join(configs) or "无")
        )
    return SET_SPECIFIC_CONFIG, _edit_config_array(raw), raw, [raw], active


def _edit_volume(doc):
    try:
        mp = sw_com.mass_properties(doc) or {}
        vol = mp.get("volume_mm3")
        return float(vol) if vol is not None else None
    except Exception:  # noqa: BLE001
        return None


def _edit_center(doc):
    """质心 mm；圆周阵列改角度时份数/体积/bbox 常不变，但实例重排会移动质心。"""
    try:
        mp = sw_com.mass_properties(doc) or {}
        c = mp.get("center_mm")
        if isinstance(c, (list, tuple)) and len(c) >= 3:
            return [float(c[0]), float(c[1]), float(c[2])]
    except Exception:  # noqa: BLE001
        pass
    return None


def _edit_whats_wrong(doc):
    try:
        return int(sw_com._value(doc.Extension, "GetWhatsWrongCount"))
    except Exception:  # noqa: BLE001
        return None


def _edit_feature_error(feat):
    try:
        val = sw_com._value(feat, "GetErrorCode2", False)
        if isinstance(val, (tuple, list)) and val:
            val = val[0]
        return int(val) if val is not None else None
    except Exception:  # noqa: BLE001
        return None


def _edit_dim(doc, feat, name, dim_name):
    """取特征尺寸：先 feat.Parameter(Dn)，再退回 doc.Parameter(Dn@特征名)。"""
    try:
        dim = feat.Parameter(dim_name)
    except Exception:  # noqa: BLE001
        dim = None
    if dim is not None:
        return dim
    try:
        return doc.Parameter("%s@%s" % (dim_name, name))
    except Exception:  # noqa: BLE001
        return None


def _edit_to_system(value, unit):
    if unit == "mm":
        return value * MM
    if unit == "deg":
        return math.radians(value)
    if unit == "count":
        return value
    raise sw_com.SwError("BAD_REQUEST：不支持的单位 %s" % unit)


def _edit_from_system(si_value, unit):
    if unit == "mm":
        return si_value / MM
    if unit == "deg":
        return math.degrees(si_value)
    if unit == "count":
        return si_value
    raise sw_com.SwError("BAD_REQUEST：不支持的单位 %s" % unit)


def _edit_tol(target):
    return max(1e-4, abs(target) * 1e-6)


def _edit_fmt(value, unit):
    if unit == "mm":
        return "%gmm" % value
    if unit == "deg":
        return "%g°" % value
    return "%g" % value


def _edit_rollback(doc, items, which, config_names, active_name=""):
    """把已写入的尺寸按配置恢复旧值并重建；回读确认恢复成功。"""
    ok_all = True
    for item in items:
        before_by_cfg = item.get("before_by_cfg") or {}
        try:
            if before_by_cfg:
                # 每个配置恢复自己的旧值：scope=all 时不同配置旧值可能不同，
                # 不能用同一个 before_si 覆盖全部。
                for cfg, before_si in before_by_cfg.items():
                    if cfg:
                        sw_com.write_dim_config_si(item["dim"], before_si, cfg)
                    else:
                        sw_com.write_dim_config_si(
                            item["dim"], before_si, "", which=which, config_names=config_names)
            else:
                item["dim"].SetSystemValue3(item["before_si"], which, config_names)
        except Exception:  # noqa: BLE001
            ok_all = False
    try:
        sw_com._value(doc, "EditRebuild3")
    except Exception:  # noqa: BLE001
        ok_all = False
    for item in items:
        before_by_cfg = item.get("before_by_cfg") or {}
        try:
            if before_by_cfg:
                for cfg, before_si in before_by_cfg.items():
                    after_si = _edit_read_si(item["dim"], cfg, active_name)
                    if abs(after_si - before_si) > _edit_tol(before_si):
                        ok_all = False
            else:
                after_si = float(sw_com._value(item["dim"], "SystemValue"))
                after_user = _edit_from_system(after_si, item["unit"])
                if abs(after_user - item["before_user"]) > _edit_tol(item["before_user"]):
                    ok_all = False
        except Exception:  # noqa: BLE001
            ok_all = False
    return ok_all


HELIX_MODES = {0: "pitch_rev", 1: "height_rev", 2: "height_pitch", 3: "spiral"}


def _helix_read_def(feat):
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读取螺旋线定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：螺旋线 GetDefinition 返回空")
    try:
        mode = int(sw_com._value(d, "DefinedBy"))
        height_mm = float(sw_com._value(d, "Height")) / MM
        pitch_mm = float(sw_com._value(d, "Pitch")) / MM
        rev = float(sw_com._value(d, "Revolution"))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读螺旋线定义字段失败（%s）" % exc) from exc
    return {"definedBy": mode, "height_mm": height_mm, "pitch_mm": pitch_mm, "rev": rev}


def _helix_apply_def(feat, doc, state):
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：写前读取螺旋线定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：写前螺旋线 GetDefinition 返回空")
    try:
        d.DefinedBy = int(state["definedBy"])
        d.Height = float(state["height_mm"]) * MM
        d.Pitch = float(state["pitch_mm"]) * MM
        d.Revolution = float(state["rev"])
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：设置螺旋线定义字段失败（%s）" % exc) from exc
    try:
        ok = feat.ModifyDefinition(d, doc, sw_com.empty_dispatch())
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：ModifyDefinition 抛异常（%s）" % exc) from exc
    if not ok:
        raise sw_com.SwError("EDIT_FAILED：ModifyDefinition 返回 False")


def _helix_plan(cur, chosen, name):
    """把用户给的目标字段折算成新的 HelixFeatureData（保持 高=螺距×圈数）。

    单改某个当前模式下的派生量时切换到能让它驱动的模式，并保留一个既有量：
      - 0(螺距+圈数) 下改高度：切 2(高度+螺距)，保留螺距，圈数随高度变；
      - 1(高度+圈数) 下改螺距：切 0(螺距+圈数)，保留圈数，高度随螺距变；
      - 2(高度+螺距) 下改圈数：切 0(螺距+圈数)，保留螺距，高度随圈数变。
    其他情况保持当前模式由 SW 重算派生量；同时改两个及以上字段时按所给两量定模式。
    涡状线(DefinedBy=3) 没有高度，只允许改螺距/圈数。
    """
    mode = int(cur["definedBy"])
    if mode not in HELIX_MODES:
        raise sw_com.SwError(
            "EDIT_NOT_SUPPORTED：螺旋线 %s 的 DefinedBy=%r 不在 0/1/2/3 中，暂不支持编辑"
            % (name, mode)
        )
    keys = set(chosen.keys())
    vals = {k: float(chosen[k][1]) for k in keys}
    cur_map = {"height": float(cur["height_mm"]),
               "pitch": float(cur["pitch_mm"]),
               "revolutions": float(cur["rev"])}
    if all(abs(vals[k] - cur_map[k]) <= _edit_tol(cur_map[k]) for k in keys):
        # 目标与原值相同：保持定义方式与三个量不动，别为了“重写一次”白切模式。
        return dict(cur)

    if mode == 3:
        if "height" in keys:
            raise sw_com.SwError(
                "BAD_REQUEST：特征 %s 是涡状线（DefinedBy=3），没有高度参数；"
                "只支持改 pitch_mm / revolutions" % name
            )
        h = 0.0
        p = vals.get("pitch", float(cur["pitch_mm"]))
        r = vals.get("revolutions", float(cur["rev"]))
        if p <= 0 or r <= 0:
            raise sw_com.SwError("BAD_REQUEST：涡状线的 pitch_mm 与 revolutions 必须 > 0")
        return {"definedBy": 3, "height_mm": h, "pitch_mm": p, "rev": r}

    h = float(cur["height_mm"])
    p = float(cur["pitch_mm"])
    r = float(cur["rev"])
    if p <= 0 or r <= 0 or h <= 0:
        raise sw_com.SwError(
            "EDIT_FAILED：特征 %s 当前尺寸不一致（高 %s mm，螺距 %s mm，%s 圈），无法安全编辑"
            % (name, h, p, r)
        )

    if len(keys) == 1:
        key = next(iter(keys))
        val = vals[key]
        if key == "height":
            if mode == 0:
                mode, h, r = 2, val, val / p
            elif mode == 1:
                h, p = val, val / r
            else:
                h, r = val, val / p
        elif key == "pitch":
            if mode == 1:
                mode, p, h = 0, val, val * r
            elif mode == 0:
                p, h = val, val * r
            else:
                p, r = val, h / val
        elif key == "revolutions":
            if mode == 2:
                mode, r, h = 0, val, p * val
            elif mode == 0:
                r, h = val, p * val
            else:
                r, p = val, h / val
    elif len(keys) == 2:
        if keys == {"height", "pitch"}:
            mode, h, p, r = 2, vals["height"], vals["pitch"], vals["height"] / vals["pitch"]
        elif keys == {"height", "revolutions"}:
            mode, h, r, p = 1, vals["height"], vals["revolutions"], vals["height"] / vals["revolutions"]
        else:
            mode, p, r, h = 0, vals["pitch"], vals["revolutions"], vals["pitch"] * vals["revolutions"]
    else:
        h, p, r = vals["height"], vals["pitch"], vals["revolutions"]
        expect = p * r
        if abs(h - expect) > max(1e-3, abs(h) * 1e-5):
            raise sw_com.SwError(
                "BAD_REQUEST：高度/螺距/圈数不一致（高度 %g != 螺距 %g × 圈数 %g = %g）；"
                "三个量同时给时必须满足 高度 = 螺距 × 圈数" % (h, p, r, expect)
            )
        if mode not in (0, 1, 2):
            mode = 2

    if h <= 0 or p <= 0 or r <= 0:
        raise sw_com.SwError(
            "BAD_REQUEST：折算后的高度/螺距/圈数必须都 > 0（当前 %g / %g / %g）" % (h, p, r)
        )
    return {"definedBy": mode, "height_mm": h, "pitch_mm": p, "rev": r}


def _helix_rollback(feat, doc, state):
    ok_all = True
    try:
        _helix_apply_def(feat, doc, state)
    except Exception:  # noqa: BLE001
        ok_all = False
    try:
        sw_com._value(doc, "EditRebuild3")
    except Exception:  # noqa: BLE001
        ok_all = False
    try:
        after = _helix_read_def(feat)
        if int(after["definedBy"]) != int(state["definedBy"]):
            ok_all = False
        if abs(float(after["height_mm"]) - float(state["height_mm"])) > _edit_tol(state["height_mm"]):
            ok_all = False
        if abs(float(after["pitch_mm"]) - float(state["pitch_mm"])) > _edit_tol(state["pitch_mm"]):
            ok_all = False
        if abs(float(after["rev"]) - float(state["rev"])) > _edit_tol(state["rev"]):
            ok_all = False
    except Exception:  # noqa: BLE001
        ok_all = False
    return ok_all


def _feat_edit_helix(args, doc, feat, name, kind, strategy, chosen):
    """F8：通过 IHelixFeatureData + IFeature::ModifyDefinition 编辑螺旋线。

    Helix 没有高度/螺距/圈数的 D 显示尺寸（只有一个起始角类 D7），因此不能走
    IDimension.SetSystemValue3。这里保留与普通 feat_edit 相同的写前快照、写后
    重建/回读、错误码与包围盒检查、失败回滚；只支持 scope=current。
    """
    scope_raw = str(args.get("scope") or "current").strip()
    if scope_raw not in ("", "current"):
        raise sw_com.SwError(
            "BAD_REQUEST：螺旋线通过 HelixFeatureData 修改，仅支持 scope=current"
            "（当前配置）；不支持 scope=%s。请先切换到目标配置再编辑" % scope_raw
        )
    dry_run = bool(args.get("dry_run", args.get("dryRun", False)))
    cur = _helix_read_def(feat)
    target = _helix_plan(cur, chosen, name)

    def _user_value(state, field):
        if field == "height":
            return float(state["height_mm"])
        if field == "pitch":
            return float(state["pitch_mm"])
        return float(state["rev"])

    plan_items = []
    for field in chosen.keys():
        spec, target_user, source_key = chosen[field]
        plan_items.append({
            "field": field,
            "aliasUsed": source_key,
            "label": spec["label"],
            "dimName": spec["dim"],
            "unit": spec["unit"],
            "before_user": _user_value(cur, field),
            "target_user": _user_value(target, field),
        })

    mode_before = int(cur["definedBy"])
    mode_name_before = HELIX_MODES.get(mode_before, str(mode_before))
    mode_name_after = HELIX_MODES.get(int(target["definedBy"]), str(target["definedBy"]))

    if dry_run:
        results = []
        for it in plan_items:
            results.append({
                "label": it["field"],
                "field": it["field"],
                "dim": it["dimName"],
                "beforeMm": it["before_user"],
                "targetMm": it["target_user"],
                "unit": it["unit"],
                "ok": True,
            })
        return {
            "ok": True,
            "op": "edit",
            "dryRun": True,
            "feature": name,
            "featureType": kind or "Helix",
            "strategy": strategy["key"],
            "scope": "current",
            "configsEdited": [],
            "changed": [],
            "results": results,
            "helixBefore": cur,
            "helixAfter": target,
            "helixDefinedByBefore": mode_name_before,
            "helixDefinedByAfter": mode_name_after,
            "message": "预演：%s 可改 %s（定义方式 %s -> %s，未写入）" % (
                name,
                ", ".join("%s: %s" % (
                    it["field"], _edit_fmt(it["target_user"], it["unit"]))
                    for it in plan_items),
                mode_name_before, mode_name_after,
            ),
        }

    vol_before = _edit_volume(doc)
    center_before = _edit_center(doc)
    box_before = _part_box_mm(doc)
    errs_before = _edit_whats_wrong(doc)
    feat_err_before = _edit_feature_error(feat)

    write_error = None
    try:
        _helix_apply_def(feat, doc, target)
    except Exception as exc:  # noqa: BLE001
        write_error = exc

    rebuild_error = None
    rebuild_returned = None
    if write_error is None:
        try:
            rebuild_returned = sw_com._value(doc, "EditRebuild3")
        except Exception as exc:  # noqa: BLE001
            rebuild_error = exc

    after = None
    errs_after = None
    check_failures = []
    if write_error is None and rebuild_error is None:
        try:
            after = _helix_read_def(feat)
        except Exception as exc:  # noqa: BLE001
            check_failures.append("读回螺旋线定义失败（%s）" % exc)
        if after is not None:
            if int(after["definedBy"]) != int(target["definedBy"]):
                check_failures.append(
                    "定义方式写入 %s，回读 %s"
                    % (HELIX_MODES.get(int(target["definedBy"]), target["definedBy"]),
                       HELIX_MODES.get(int(after["definedBy"]), after["definedBy"]))
                )
            for it in plan_items:
                got = _user_value(after, it["field"])
                if abs(got - it["target_user"]) > _edit_tol(it["target_user"]):
                    check_failures.append(
                        "%s 写入 %s，回读 %s"
                        % (it["field"], _edit_fmt(it["target_user"], it["unit"]),
                           _edit_fmt(got, it["unit"]))
                    )
            if int(after["definedBy"]) != 3:
                if (float(after["height_mm"]) <= 0 or float(after["pitch_mm"]) <= 0
                        or float(after["rev"]) <= 0):
                    check_failures.append(
                        "回读尺寸非正：高 %s mm，螺距 %s mm，%s 圈"
                        % (after["height_mm"], after["pitch_mm"], after["rev"])
                    )
            else:
                if float(after["pitch_mm"]) <= 0 or float(after["rev"]) <= 0:
                    check_failures.append(
                        "涡状线回读尺寸非正：螺距 %s mm，%s 圈"
                        % (after["pitch_mm"], after["rev"])
                    )
        errs_after = _edit_whats_wrong(doc)
        feat_err_after = _edit_feature_error(feat)
        if errs_after is not None and errs_before is not None and errs_after > errs_before:
            check_failures.append("重建报错数增加（%s -> %s）" % (errs_before, errs_after))
        if (feat_err_before is not None and feat_err_after is not None
                and feat_err_after != 0 and feat_err_after != feat_err_before):
            check_failures.append("特征错误码变成 %s" % feat_err_after)

    vol_after = _edit_volume(doc) if write_error is None and rebuild_error is None else None
    center_after = _edit_center(doc) if write_error is None and rebuild_error is None else None
    if (vol_before is not None and vol_before > 1e-6
            and vol_after is not None and vol_after <= 1e-6):
        check_failures.append("体积掉到 0（%s -> %s）" % (vol_before, vol_after))
    box_after = _part_box_mm(doc) if write_error is None and rebuild_error is None else None

    if write_error is not None or rebuild_error is not None or check_failures:
        rolled_back = _helix_rollback(feat, doc, cur)
        details = []
        if write_error is not None:
            details.append("写入异常：%s" % write_error)
        if rebuild_error is not None:
            details.append("重建异常：%s" % rebuild_error)
        details.extend(check_failures)
        raise sw_com.SwError(
            "EDIT_FAILED：特征 %s 编辑失败：%s；已恢复旧值=%s"
            % (name, "；".join(details) or "未知原因", "是" if rolled_back else "否（请检查模型）")
        )

    results = []
    changed = []
    param_changed = int(after["definedBy"]) != mode_before
    for it in plan_items:
        after_val = _user_value(after, it["field"])
        unit = it["unit"]
        if abs(after_val - it["before_user"]) > _edit_tol(it["before_user"]):
            param_changed = True
        results.append({
            "label": it["field"],
            "field": it["field"],
            "dim": it["dimName"],
            "beforeMm": it["before_user"],
            "targetMm": it["target_user"],
            "afterMm": after_val,
            "unit": unit,
            "ok": True,
        })
        changed.append("%s=%s" % (it["field"], _edit_fmt(after_val, unit)))

    delta = None
    volume_changed = None
    if vol_before is not None and vol_after is not None:
        delta = round(vol_after - vol_before, 3)
        volume_changed = abs(vol_after - vol_before) > 1e-6
    box_changed = None
    if box_before and box_after:
        ba, bb = box_before.get("size_mm") or [], box_after.get("size_mm") or []
        if len(ba) == 3 and len(bb) == 3:
            box_changed = any(abs(float(ba[i]) - float(bb[i])) > 1e-6 for i in range(3))
    center_changed = None
    if center_before and center_after:
        center_changed = any(
            abs(center_before[i] - center_after[i]) > 1e-4 for i in range(3))
    geometry_changed = None
    if volume_changed is not None or box_changed is not None or center_changed is not None:
        geometry_changed = bool(volume_changed) or bool(box_changed) or bool(center_changed)
    if param_changed:
        # 曲线件没有体积/质心；改螺距但保持高度时包围盒也可能不变，
        # 但螺旋线的圈数/节距已变，属于真实几何变化，不能误报为“没变”。
        geometry_changed = True
    warning = None
    if geometry_changed is False:
        warning = ("定义已写入并回读一致，但体积、包围盒和质心均未变化；"
                   "可能目标值与原值相同，或该参数未改变曲线范围")
    msg = "特征 %s 已改：%s" % (name, ", ".join(changed))
    if int(after["definedBy"]) != mode_before:
        msg += "（定义方式 %s → %s" % (mode_name_before, mode_name_after)
    else:
        msg += "（定义方式 %s" % mode_name_after
    if int(after["definedBy"]) == 3:
        msg += "；现 螺距 %gmm / %g 圈）" % (after["pitch_mm"], after["rev"])
    else:
        msg += "；现 高 %gmm / 螺距 %gmm / %g 圈）" % (
            after["height_mm"], after["pitch_mm"], after["rev"])
    if warning:
        msg += "；⚠ " + warning

    return {
        "ok": True,
        "op": "edit",
        "dryRun": False,
        "feature": name,
        "featureType": kind or "Helix",
        "strategy": strategy["key"],
        "scope": "current",
        "configsEdited": [],
        "activeConfig": _edit_active_config(doc) or None,
        "changed": changed,
        "results": results,
        "rebuildErrors": errs_after,
        "rebuildReturned": rebuild_returned,
        "volumeBeforeMm3": round(vol_before, 3) if vol_before is not None else None,
        "volumeAfterMm3": round(vol_after, 3) if vol_after is not None else None,
        "volumeDeltaMm3": delta,
        "geometryChanged": geometry_changed,
        "warning": warning,
        "centerBeforeMm": center_before,
        "centerAfterMm": center_after,
        "boxBeforeMm": (box_before or {}).get("size_mm"),
        "boxAfterMm": (box_after or {}).get("size_mm"),
        "helixBefore": cur,
        "helixAfter": after,
        "helixDefinedByBefore": mode_name_before,
        "helixDefinedByAfter": mode_name_after,
        "message": msg,
    }


SWEEP_TWIST_CONSTANT = 8  # swTwistControlConstantTwistAlongPath（本机 swconst 实测）


def _sweep_get(obj, name):
    try:
        val = sw_com._value(obj, name)
    except Exception:  # noqa: BLE001
        val = getattr(obj, name)
    if callable(val):
        try:
            val = val()
        except TypeError:
            pass
    return val


def _sweep_read_def(feat):
    """读取 ISweepFeatureData（Sweep / SweepCut 通用）。长度按 mm，扭转角按度。"""
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读取扫描定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：扫描 GetDefinition 返回空")
    try:
        circular = bool(_sweep_get(d, "CircularProfile"))
        diameter_mm = float(_sweep_get(d, "CircularProfileDiameter") or 0.0) / MM
        twist_type = int(_sweep_get(d, "TwistControlType") or 0)
        twist_rad = float(_sweep_get(d, "GetTwistAngle") or 0.0)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读扫描定义字段失败（%s）" % exc) from exc
    return {
        "circularProfile": circular,
        "diameter_mm": diameter_mm,
        "twistControlType": twist_type,
        "twistAngleRad": twist_rad,
        "twistAngleDeg": math.degrees(twist_rad),
    }


def _sweep_apply_def(feat, doc, state):
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：写前读取扫描定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：写前扫描 GetDefinition 返回空")
    try:
        if state.get("circularProfile"):
            d.CircularProfileDiameter = float(state["diameter_mm"]) * MM
        d.TwistControlType = int(state.get("twistControlType") or 0)
        d.SetTwistAngle(float(state.get("twistAngleRad") or 0.0))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：设置扫描定义字段失败（%s）" % exc) from exc
    try:
        ok = feat.ModifyDefinition(d, doc, sw_com.empty_dispatch())
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：ModifyDefinition 抛异常（%s）" % exc) from exc
    if not ok:
        raise sw_com.SwError("EDIT_FAILED：ModifyDefinition 返回 False")


def _sweep_plan(cur, chosen, name):
    """把用户目标字段折算成新的 ISweepFeatureData 状态。

    - diameter 只在圆形轮廓（CircularProfile=True，通常是 profile_type=circular 的
      SweepCut）上生效；草图轮廓扫描没有圆形直径，明确拒绝。
    - twist_angle：非 0 时切到 ConstantTwistAlongPath(8) 并写 SetTwistAngle(弧度)；
      归 0 时清回 TwistControlType=0。其它方向/切向/引导线/薄壁字段不在这里改。
    """
    target = dict(cur)
    if "diameter" in chosen:
        if not cur.get("circularProfile"):
            raise sw_com.SwError(
                "EDIT_NOT_SUPPORTED：特征 %s 是草图轮廓扫描（CircularProfile=False），"
                "没有圆形轮廓直径可改；请重建为 profile_type=circular 的扫描切除，"
                "或改草图尺寸用 param_set" % name
            )
        target["diameter_mm"] = float(chosen["diameter"][1])
    if "twist_angle" in chosen:
        deg = float(chosen["twist_angle"][1])
        target["twistAngleDeg"] = deg
        target["twistAngleRad"] = math.radians(deg)
        target["twistControlType"] = (
            SWEEP_TWIST_CONSTANT if abs(deg) > _edit_tol(0.0) else 0
        )
    return target


def _sweep_public(state):
    return {
        "circularProfile": bool(state.get("circularProfile")),
        "diameterMm": round(float(state.get("diameter_mm") or 0.0), 6),
        "twistAngleDeg": round(float(state.get("twistAngleDeg") or 0.0), 4),
        "twistControlType": int(state.get("twistControlType") or 0),
    }


def _sweep_summary(state):
    parts = []
    if state.get("circularProfile"):
        parts.append("圆形轮廓 Ø%gmm" % float(state.get("diameter_mm") or 0.0))
    else:
        parts.append("草图轮廓")
    deg = float(state.get("twistAngleDeg") or 0.0)
    if abs(deg) > _edit_tol(0.0):
        parts.append("扭转 %g°" % round(deg, 4))
    else:
        parts.append("扭转 0°")
    return "，".join(parts)


def _sweep_rollback(feat, doc, state):
    ok_all = True
    try:
        _sweep_apply_def(feat, doc, state)
    except Exception:  # noqa: BLE001
        ok_all = False
    try:
        sw_com._value(doc, "EditRebuild3")
    except Exception:  # noqa: BLE001
        ok_all = False
    try:
        after = _sweep_read_def(feat)
        if bool(after.get("circularProfile")) != bool(state.get("circularProfile")):
            ok_all = False
        if state.get("circularProfile"):
            if abs(float(after["diameter_mm"]) - float(state["diameter_mm"])) > _edit_tol(state["diameter_mm"]):
                ok_all = False
        if int(after["twistControlType"]) != int(state.get("twistControlType") or 0):
            ok_all = False
        if abs(float(after["twistAngleDeg"]) - float(state.get("twistAngleDeg") or 0.0)) > max(
                1e-3, _edit_tol(float(state.get("twistAngleDeg") or 0.0))):
            ok_all = False
    except Exception:  # noqa: BLE001
        ok_all = False
    return ok_all


def _edit_def_call(obj, name, *args):
    try:
        return sw_com._value(obj, name, *args)
    except Exception:
        attr = getattr(obj, name)
        return attr(*args) if callable(attr) else attr


def _edit_signature_changed(a, b, tol=1e-4):
    """比较曲面体/几何签名（列表/字典/数字递归，数字容差 tol）。"""
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a.keys()) != set(b.keys()):
            return True
        return any(_edit_signature_changed(a[k], b[k], tol) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            return True
        return any(_edit_signature_changed(x, y, tol) for x, y in zip(a, b))
    if (isinstance(a, (int, float)) and isinstance(b, (int, float))
            and not isinstance(a, bool) and not isinstance(b, bool)):
        return abs(float(a) - float(b)) > tol
    return a != b


def _base_flange_read_def(feat):
    """读取 SMBaseFlange 的 IBaseFlangeFeatureData 厚度（返回 mm）。"""
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读取基体法兰定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：基体法兰 GetDefinition 返回空")
    try:
        thickness_m = float(_edit_def_call(d, "Thickness") or 0.0)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读基体法兰 Thickness 失败（%s）" % exc) from exc
    return {"thickness_mm": thickness_m / MM}


def _base_flange_apply_def(feat, doc, state):
    """写 SMBaseFlange.Thickness：AccessSelections → 改值 → ModifyDefinition。"""
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：写前读取基体法兰定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：写前基体法兰 GetDefinition 返回空")
    dd = sw_com.empty_dispatch()
    try:
        try:
            d.AccessSelections(doc, feat)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EDIT_FAILED：基体法兰 AccessSelections 失败（%s）" % exc) from exc
        try:
            d.Thickness = float(state["thickness_mm"]) * MM
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EDIT_FAILED：设置基体法兰 Thickness 失败（%s）" % exc) from exc
        try:
            ok = feat.ModifyDefinition(d, doc, dd)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EDIT_FAILED：基体法兰 ModifyDefinition 抛异常（%s）" % exc) from exc
        if not ok:
            raise sw_com.SwError("EDIT_FAILED：基体法兰 ModifyDefinition 返回 False")
    finally:
        try:
            d.ReleaseSelectionAccess()
        except Exception:  # noqa: BLE001
            pass


def _base_flange_plan(cur, chosen, name):
    target = dict(cur)
    target["thickness_mm"] = float(chosen["thickness"][1])
    return target


def _base_flange_user_value(state, field):
    return float(state["thickness_mm"])


def _base_flange_public(state):
    return {"thicknessMm": round(float(state.get("thickness_mm") or 0.0), 6)}


def _base_flange_summary(state):
    return "厚度 %g mm" % round(float(state.get("thickness_mm") or 0.0), 4)


def _surface_revolve_read_def(feat):
    """读取 RevolvRefSurf 的 ISurfRevolveFeatureData 角度（度）。"""
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读取旋转曲面定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：旋转曲面 GetDefinition 返回空")
    try:
        fwd = float(_edit_def_call(d, "GetRevolutionAngle", True) or 0.0)
        try:
            rev = float(_edit_def_call(d, "GetRevolutionAngle", False) or 0.0)
        except Exception:  # noqa: BLE001
            rev = 0.0
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读旋转曲面角度失败（%s）" % exc) from exc
    return {
        "angle_deg": math.degrees(fwd),
        "reverse_angle_deg": math.degrees(rev),
    }


def _surface_revolve_apply_def(feat, doc, state):
    """写 RevolvRefSurf 正向角度：AccessSelections → SetRevolutionAngle → ModifyDefinition。"""
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：写前读取旋转曲面定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：写前旋转曲面 GetDefinition 返回空")
    dd = sw_com.empty_dispatch()
    try:
        try:
            d.AccessSelections(doc, feat)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EDIT_FAILED：旋转曲面 AccessSelections 失败（%s）" % exc) from exc
        try:
            _edit_def_call(d, "SetRevolutionAngle", True, math.radians(float(state["angle_deg"])))
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EDIT_FAILED：设置旋转曲面角度失败（%s）" % exc) from exc
        try:
            ok = feat.ModifyDefinition(d, doc, dd)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EDIT_FAILED：旋转曲面 ModifyDefinition 抛异常（%s）" % exc) from exc
        if not ok:
            raise sw_com.SwError("EDIT_FAILED：旋转曲面 ModifyDefinition 返回 False")
    finally:
        try:
            d.ReleaseSelectionAccess()
        except Exception:  # noqa: BLE001
            pass


def _surface_revolve_plan(cur, chosen, name):
    target = dict(cur)
    target["angle_deg"] = float(chosen["angle"][1])
    return target


def _surface_revolve_user_value(state, field):
    return float(state["angle_deg"])


def _surface_revolve_public(state):
    return {
        "angleDeg": round(float(state.get("angle_deg") or 0.0), 4),
        "reverseAngleDeg": round(float(state.get("reverse_angle_deg") or 0.0), 4),
    }


def _surface_revolve_summary(state):
    return "角度 %g°" % round(float(state.get("angle_deg") or 0.0), 4)


def _edit_surface_signature(doc):
    """曲面体几何签名：每个曲面体的包围盒 + 面数 + 面积（用于判断曲面角度是否真变）。"""
    try:
        bodies = sw_com._value(doc, "GetBodies2", 1, True) or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for body in bodies:
        box = []
        try:
            raw = sw_com._value(body, "GetBodyBox") or []
            box = [round(float(x) / MM, 4) for x in list(raw)[:6]]
        except Exception:  # noqa: BLE001
            pass
        faces = []
        try:
            faces = sw_com._value(body, "GetFaces") or []
        except Exception:  # noqa: BLE001
            faces = []
        area = 0.0
        for face in faces:
            try:
                area += float(sw_com._value(face, "GetArea") or 0.0) * 1e6
            except Exception:  # noqa: BLE001
                pass
        out.append({
            "boxMm": box,
            "faces": len(faces),
            "areaMm2": round(area, 4),
        })
    return out


def _feat_edit_single_def(args, doc, feat, name, kind, strategy, chosen, *,
                          feature_label, read_state, apply_state, plan_state,
                          user_value, public_state, summary_state, geometry_fn=None):
    """单字段定义对象编辑通用链（SMBaseFlange / RevolvRefSurf）。

    只支持 scope=current；写后重建、fresh GetDefinition 回读、whatsWrong/几何对比，
    失败按原定义回滚并回读确认。geometry_fn 用于曲面体这类体积为 0 的几何对比。
    """
    scope_raw = str(args.get("scope") or "current").strip()
    if scope_raw not in ("", "current"):
        raise sw_com.SwError(
            "BAD_REQUEST：%s通过特征定义对象修改，仅支持 scope=current"
            "（当前配置）；不支持 scope=%s。请先切换到目标配置再编辑"
            % (feature_label, scope_raw)
        )
    dry_run = bool(args.get("dry_run", args.get("dryRun", False)))
    cur = read_state(feat)
    target = plan_state(cur, chosen, name)

    plan_items = []
    for field in chosen.keys():
        spec, _target_user, source_key = chosen[field]
        plan_items.append({
            "field": field,
            "aliasUsed": source_key,
            "label": spec["label"],
            "dimName": spec["dim"],
            "unit": spec["unit"],
            "before_user": user_value(cur, field),
            "target_user": user_value(target, field),
        })

    if dry_run:
        results = [{
            "label": it["field"],
            "field": it["field"],
            "dim": it["dimName"],
            "beforeMm": it["before_user"],
            "targetMm": it["target_user"],
            "unit": it["unit"],
            "ok": True,
        } for it in plan_items]
        return {
            "ok": True,
            "op": "edit",
            "dryRun": True,
            "feature": name,
            "featureType": kind or strategy["label"],
            "strategy": strategy["key"],
            "scope": "current",
            "configsEdited": [],
            "changed": [],
            "results": results,
            "definitionBefore": public_state(cur),
            "definitionAfter": public_state(target),
            "message": "预演：%s 可改 %s（%s，未写入）" % (
                name,
                ", ".join("%s: %s" % (
                    it["field"], _edit_fmt(it["target_user"], it["unit"]))
                    for it in plan_items),
                summary_state(target),
            ),
        }

    vol_before = _edit_volume(doc)
    center_before = _edit_center(doc)
    box_before = _part_box_mm(doc)
    extra_before = geometry_fn(doc) if geometry_fn else None
    errs_before = _edit_whats_wrong(doc)
    feat_err_before = _edit_feature_error(feat)

    write_error = None
    try:
        apply_state(feat, doc, target)
    except Exception as exc:  # noqa: BLE001
        write_error = exc

    rebuild_error = None
    rebuild_returned = None
    if write_error is None:
        try:
            rebuild_returned = sw_com._value(doc, "EditRebuild3")
        except Exception as exc:  # noqa: BLE001
            rebuild_error = exc

    after = None
    errs_after = None
    check_failures = []
    if write_error is None and rebuild_error is None:
        try:
            after = read_state(feat)
        except Exception as exc:  # noqa: BLE001
            check_failures.append("读回定义失败（%s）" % exc)
        if after is not None:
            for it in plan_items:
                got = user_value(after, it["field"])
                tol = max(1e-3, _edit_tol(it["target_user"])) if it["unit"] == "deg" else _edit_tol(it["target_user"])
                if abs(got - it["target_user"]) > tol:
                    check_failures.append(
                        "%s 写入 %s，回读 %s"
                        % (it["field"], _edit_fmt(it["target_user"], it["unit"]),
                           _edit_fmt(got, it["unit"]))
                    )
        errs_after = _edit_whats_wrong(doc)
        feat_err_after = _edit_feature_error(feat)
        if errs_after is not None and errs_before is not None and errs_after > errs_before:
            check_failures.append("重建报错数增加（%s -> %s）" % (errs_before, errs_after))
        if (feat_err_before is not None and feat_err_after is not None
                and feat_err_after != 0 and feat_err_after != feat_err_before):
            check_failures.append("特征错误码变成 %s" % feat_err_after)

    vol_after = _edit_volume(doc) if write_error is None and rebuild_error is None else None
    center_after = _edit_center(doc) if write_error is None and rebuild_error is None else None
    if (vol_before is not None and vol_before > 1e-6
            and vol_after is not None and vol_after <= 1e-6):
        check_failures.append("体积掉到 0（%s -> %s）" % (vol_before, vol_after))
    box_after = _part_box_mm(doc) if write_error is None and rebuild_error is None else None
    extra_after = geometry_fn(doc) if (geometry_fn and write_error is None and rebuild_error is None) else None

    if write_error is not None or rebuild_error is not None or check_failures:
        rolled_back = True
        try:
            apply_state(feat, doc, cur)
            sw_com._value(doc, "EditRebuild3")
            restored = read_state(feat)
            for it in plan_items:
                tol = max(1e-3, _edit_tol(user_value(cur, it["field"]))) if it["unit"] == "deg" else _edit_tol(user_value(cur, it["field"]))
                if abs(user_value(restored, it["field"]) - user_value(cur, it["field"])) > tol:
                    rolled_back = False
        except Exception:  # noqa: BLE001
            rolled_back = False
        details = []
        if write_error is not None:
            details.append("写入异常：%s" % write_error)
        if rebuild_error is not None:
            details.append("重建异常：%s" % rebuild_error)
        details.extend(check_failures)
        raise sw_com.SwError(
            "EDIT_FAILED：特征 %s 编辑失败：%s；已恢复旧值=%s"
            % (name, "；".join(details) or "未知原因", "是" if rolled_back else "否（请检查模型）")
        )

    results = []
    changed = []
    definition_changed = False
    for it in plan_items:
        after_val = user_value(after, it["field"])
        if abs(after_val - it["before_user"]) > _edit_tol(it["before_user"]):
            definition_changed = True
        results.append({
            "label": it["field"],
            "field": it["field"],
            "dim": it["dimName"],
            "beforeMm": it["before_user"],
            "targetMm": it["target_user"],
            "afterMm": after_val,
            "unit": it["unit"],
            "ok": True,
        })
        changed.append("%s=%s" % (it["field"], _edit_fmt(after_val, it["unit"])))

    delta = None
    volume_changed = None
    if vol_before is not None and vol_after is not None:
        delta = round(vol_after - vol_before, 3)
        volume_changed = abs(vol_after - vol_before) > 1e-6
    box_changed = None
    if box_before and box_after:
        ba, bb = box_before.get("size_mm") or [], box_after.get("size_mm") or []
        if len(ba) == 3 and len(bb) == 3:
            box_changed = any(abs(float(ba[i]) - float(bb[i])) > 1e-6 for i in range(3))
    center_changed = None
    if center_before and center_after:
        center_changed = any(
            abs(center_before[i] - center_after[i]) > 1e-4 for i in range(3))
    extra_changed = None
    if geometry_fn and extra_before is not None and extra_after is not None:
        extra_changed = _edit_signature_changed(extra_before, extra_after)
    flags = [x for x in (volume_changed, box_changed, center_changed, extra_changed) if x is not None]
    geometry_changed = any(flags) if flags else None

    warning = None
    if not definition_changed and not geometry_changed:
        warning = "目标值与原值相同，定义与几何均未变化"
    elif definition_changed and not geometry_changed:
        warning = ("定义已写入并回读一致，但体积、包围盒、质心和曲面几何均未变化；"
                   "该参数可能未影响当前特征几何")
    msg = "特征 %s 已改：%s（%s）" % (name, ", ".join(changed), summary_state(after))
    if warning:
        msg += "；⚠ " + warning

    out = {
        "ok": True,
        "op": "edit",
        "dryRun": False,
        "feature": name,
        "featureType": kind or strategy["label"],
        "strategy": strategy["key"],
        "scope": "current",
        "configsEdited": [],
        "activeConfig": _edit_active_config(doc) or None,
        "changed": changed,
        "results": results,
        "rebuildErrors": errs_after,
        "rebuildReturned": rebuild_returned,
        "volumeBeforeMm3": round(vol_before, 3) if vol_before is not None else None,
        "volumeAfterMm3": round(vol_after, 3) if vol_after is not None else None,
        "volumeDeltaMm3": delta,
        "geometryChanged": geometry_changed,
        "definitionChanged": definition_changed,
        "warning": warning,
        "centerBeforeMm": center_before,
        "centerAfterMm": center_after,
        "boxBeforeMm": (box_before or {}).get("size_mm"),
        "boxAfterMm": (box_after or {}).get("size_mm"),
        "definitionBefore": public_state(cur),
        "definitionAfter": public_state(after),
        "message": msg,
    }
    if geometry_fn:
        out["geometrySignatureBefore"] = extra_before
        out["geometrySignatureAfter"] = extra_after
    return out


def _feat_edit_sweep(args, doc, feat, name, kind, strategy, chosen):
    """F5：通过 ISweepFeatureData + IFeature::ModifyDefinition 编辑 Scan/SweepCut。

    支持字段：圆形轮廓直径（仅 CircularProfile=True 的扫描切除/圆形轮廓扫描）、
    扭转角度（TwistControlType + SetTwistAngle）。仅支持 scope=current；
    写后重建并回读字段/几何，失败按原定义回滚。
    """
    scope_raw = str(args.get("scope") or "current").strip()
    if scope_raw not in ("", "current"):
        raise sw_com.SwError(
            "BAD_REQUEST：扫描通过 ISweepFeatureData 修改，仅支持 scope=current"
            "（当前配置）；不支持 scope=%s。请先切换到目标配置再编辑" % scope_raw
        )
    dry_run = bool(args.get("dry_run", args.get("dryRun", False)))
    cur = _sweep_read_def(feat)
    target = _sweep_plan(cur, chosen, name)

    def _user_value(state, field):
        if field == "diameter":
            return float(state["diameter_mm"])
        return float(state["twistAngleDeg"])

    plan_items = []
    for field in chosen.keys():
        spec, _target_user, source_key = chosen[field]
        plan_items.append({
            "field": field,
            "aliasUsed": source_key,
            "label": spec["label"],
            "dimName": spec["dim"],
            "unit": spec["unit"],
            "before_user": _user_value(cur, field),
            "target_user": _user_value(target, field),
        })

    if dry_run:
        results = []
        for it in plan_items:
            results.append({
                "label": it["field"],
                "field": it["field"],
                "dim": it["dimName"],
                "beforeMm": it["before_user"],
                "targetMm": it["target_user"],
                "unit": it["unit"],
                "ok": True,
            })
        return {
            "ok": True,
            "op": "edit",
            "dryRun": True,
            "feature": name,
            "featureType": kind or "Sweep",
            "strategy": strategy["key"],
            "scope": "current",
            "configsEdited": [],
            "changed": [],
            "results": results,
            "sweepBefore": _sweep_public(cur),
            "sweepAfter": _sweep_public(target),
            "message": "预演：%s 可改 %s（%s，未写入）" % (
                name,
                ", ".join("%s: %s" % (
                    it["field"], _edit_fmt(it["target_user"], it["unit"]))
                    for it in plan_items),
                _sweep_summary(target),
            ),
        }

    vol_before = _edit_volume(doc)
    center_before = _edit_center(doc)
    box_before = _part_box_mm(doc)
    errs_before = _edit_whats_wrong(doc)
    feat_err_before = _edit_feature_error(feat)

    write_error = None
    try:
        _sweep_apply_def(feat, doc, target)
    except Exception as exc:  # noqa: BLE001
        write_error = exc

    rebuild_error = None
    rebuild_returned = None
    if write_error is None:
        try:
            rebuild_returned = sw_com._value(doc, "EditRebuild3")
        except Exception as exc:  # noqa: BLE001
            rebuild_error = exc

    after = None
    errs_after = None
    check_failures = []
    if write_error is None and rebuild_error is None:
        try:
            after = _sweep_read_def(feat)
        except Exception as exc:  # noqa: BLE001
            check_failures.append("读回扫描定义失败（%s）" % exc)
        if after is not None:
            if bool(after.get("circularProfile")) != bool(cur.get("circularProfile")):
                check_failures.append("圆形轮廓状态被意外改变")
            for it in plan_items:
                got = _user_value(after, it["field"])
                tol = max(1e-3, _edit_tol(it["target_user"])) if it["unit"] == "deg" else _edit_tol(it["target_user"])
                if abs(got - it["target_user"]) > tol:
                    check_failures.append(
                        "%s 写入 %s，回读 %s"
                        % (it["field"], _edit_fmt(it["target_user"], it["unit"]),
                           _edit_fmt(got, it["unit"]))
                    )
            if "twist_angle" in chosen and int(after["twistControlType"]) != int(target["twistControlType"]):
                check_failures.append(
                    "扭转控制类型写入 %s，回读 %s"
                    % (target["twistControlType"], after["twistControlType"])
                )
            if (after.get("circularProfile") and float(after["diameter_mm"]) <= 0
                    and target.get("circularProfile") and cur.get("diameter_mm", 0) > 0):
                check_failures.append("回读圆形轮廓直径非正：%s" % after["diameter_mm"])
        errs_after = _edit_whats_wrong(doc)
        feat_err_after = _edit_feature_error(feat)
        if errs_after is not None and errs_before is not None and errs_after > errs_before:
            check_failures.append("重建报错数增加（%s -> %s）" % (errs_before, errs_after))
        if (feat_err_before is not None and feat_err_after is not None
                and feat_err_after != 0 and feat_err_after != feat_err_before):
            check_failures.append("特征错误码变成 %s" % feat_err_after)

    vol_after = _edit_volume(doc) if write_error is None and rebuild_error is None else None
    center_after = _edit_center(doc) if write_error is None and rebuild_error is None else None
    if (vol_before is not None and vol_before > 1e-6
            and vol_after is not None and vol_after <= 1e-6):
        check_failures.append("体积掉到 0（%s -> %s）" % (vol_before, vol_after))
    box_after = _part_box_mm(doc) if write_error is None and rebuild_error is None else None

    if write_error is not None or rebuild_error is not None or check_failures:
        rolled_back = _sweep_rollback(feat, doc, cur)
        details = []
        if write_error is not None:
            details.append("写入异常：%s" % write_error)
        if rebuild_error is not None:
            details.append("重建异常：%s" % rebuild_error)
        details.extend(check_failures)
        raise sw_com.SwError(
            "EDIT_FAILED：特征 %s 编辑失败：%s；已恢复旧值=%s"
            % (name, "；".join(details) or "未知原因", "是" if rolled_back else "否（请检查模型）")
        )

    results = []
    changed = []
    definition_changed = False
    for it in plan_items:
        after_val = _user_value(after, it["field"])
        if abs(after_val - it["before_user"]) > _edit_tol(it["before_user"]):
            definition_changed = True
        results.append({
            "label": it["field"],
            "field": it["field"],
            "dim": it["dimName"],
            "beforeMm": it["before_user"],
            "targetMm": it["target_user"],
            "afterMm": after_val,
            "unit": it["unit"],
            "ok": True,
        })
        changed.append("%s=%s" % (it["field"], _edit_fmt(after_val, it["unit"])))

    delta = None
    volume_changed = None
    if vol_before is not None and vol_after is not None:
        delta = round(vol_after - vol_before, 3)
        volume_changed = abs(vol_after - vol_before) > 1e-6
    box_changed = None
    if box_before and box_after:
        ba, bb = box_before.get("size_mm") or [], box_after.get("size_mm") or []
        if len(ba) == 3 and len(bb) == 3:
            box_changed = any(abs(float(ba[i]) - float(bb[i])) > 1e-6 for i in range(3))
    center_changed = None
    if center_before and center_after:
        center_changed = any(
            abs(center_before[i] - center_after[i]) > 1e-4 for i in range(3))
    geometry_changed = None
    if volume_changed is not None or box_changed is not None or center_changed is not None:
        geometry_changed = bool(volume_changed) or bool(box_changed) or bool(center_changed)

    warning = None
    if not definition_changed and not geometry_changed:
        warning = "目标值与原值相同，定义与实体几何均未变化"
    elif definition_changed and not geometry_changed:
        warning = ("定义已写入并回读一致，但体积、包围盒和质心均未变化；"
                   "圆形截面扭转可能不改变实体外形，或该参数未影响当前扫描几何")
    msg = "特征 %s 已改：%s（%s）" % (name, ", ".join(changed), _sweep_summary(after))
    if warning:
        msg += "；⚠ " + warning

    return {
        "ok": True,
        "op": "edit",
        "dryRun": False,
        "feature": name,
        "featureType": kind or "Sweep",
        "strategy": strategy["key"],
        "scope": "current",
        "configsEdited": [],
        "activeConfig": _edit_active_config(doc) or None,
        "changed": changed,
        "results": results,
        "rebuildErrors": errs_after,
        "rebuildReturned": rebuild_returned,
        "volumeBeforeMm3": round(vol_before, 3) if vol_before is not None else None,
        "volumeAfterMm3": round(vol_after, 3) if vol_after is not None else None,
        "volumeDeltaMm3": delta,
        "geometryChanged": geometry_changed,
        "definitionChanged": definition_changed,
        "warning": warning,
        "centerBeforeMm": center_before,
        "centerAfterMm": center_after,
        "boxBeforeMm": (box_before or {}).get("size_mm"),
        "boxAfterMm": (box_after or {}).get("size_mm"),
        "sweepBefore": _sweep_public(cur),
        "sweepAfter": _sweep_public(after),
        "message": msg,
    }


HOLEWZD_RAW_PROPS = (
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
        val = sw_com._value(d, prop)
        return float(val) if val is not None else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _holewzd_int(d, prop, default=0):
    try:
        val = sw_com._value(d, prop)
        return int(val) if val is not None else default
    except Exception:  # noqa: BLE001
        return default


def _holewzd_text(d, prop):
    try:
        val = sw_com._value(d, prop)
        return str(val) if val is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _holewzd_snapshot(feat):
    """读 HoleWzd 的 IWizardHoleFeatureData2，归一成可规划/可回读的状态。"""
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：读取异型孔定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：异型孔向导 GetDefinition 返回空")
    raw = {p: _holewzd_float(d, p) for p in HOLEWZD_RAW_PROPS}
    size = _holewzd_text(d, "FastenerSize").strip()
    standard = _holewzd_text(d, "Standard").strip()
    standard2 = _holewzd_int(d, "Standard2")
    fastener_type = _holewzd_text(d, "FastenerType").strip()
    fastener_type2 = _holewzd_int(d, "FastenerType2")
    hole_type = _holewzd_int(d, "Type")
    end_condition = _holewzd_int(d, "EndCondition")
    threaded = bool(
        raw["TapDrillDiameter"] > 0 or raw["ThruTapDrillDiameter"] > 0
        or raw["ThreadDepth"] > 0 or "螺纹" in fastener_type or "管螺纹" in fastener_type
    )
    through = end_condition in (1, 9)   # 1=ThroughAll, 9=ThroughAllBoth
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
    active_props = []

    def _add_prop(prop):
        if prop and prop not in active_props:
            active_props.append(prop)

    _add_prop(diameter_prop)
    if through:
        _add_prop("ThruTapDrillDepth" if threaded else "ThruHoleDepth")
    else:
        _add_prop(depth_prop)
    if threaded:
        _add_prop("ThreadDepth")
    if has_counterbore:
        _add_prop("CounterBoreDiameter")
        _add_prop("CounterBoreDepth")
    if has_countersink:
        _add_prop("CounterSinkDiameter")
        _add_prop("CounterSinkAngle")
    return {
        "size": size,
        "standard": standard or str(standard2),
        "standard2": standard2,
        "fastenerType": fastener_type,
        "fastenerType2": fastener_type2,
        "typeCode": hole_type,
        "endCondition": end_condition,
        "through": through,
        "threaded": threaded,
        "hasCounterbore": has_counterbore,
        "hasCountersink": has_countersink,
        "holeKind": hole_kind,
        "diameterProp": diameter_prop,
        "depthProp": depth_prop,
        "activeProps": active_props,
        "raw": raw,
    }


def _holewzd_prop_for_field(snap, field):
    if field == "diameter":
        return snap["diameterProp"]
    if field == "depth":
        return snap["depthProp"]
    if field == "thread_depth":
        return "ThreadDepth" if snap["threaded"] else None
    if field == "counterbore_diameter":
        return "CounterBoreDiameter" if snap["hasCounterbore"] else None
    if field == "counterbore_depth":
        return "CounterBoreDepth" if snap["hasCounterbore"] else None
    if field == "countersink_diameter":
        return "CounterSinkDiameter" if snap["hasCountersink"] else None
    if field == "countersink_angle":
        return "CounterSinkAngle" if snap["hasCountersink"] else None
    return None


def _holewzd_user_value(snap, field):
    if field == "size":
        return snap["size"]
    prop = _holewzd_prop_for_field(snap, field)
    if not prop:
        return None
    raw = snap["raw"].get(prop)
    if raw is None:
        return None
    if field == "countersink_angle":
        return math.degrees(float(raw))
    return float(raw) / MM


def _holewzd_public(snap):
    def _mm(prop):
        return round(float(snap["raw"].get(prop, 0.0)) / MM, 6)

    out = {
        "featureType": "HoleWzd",
        "holeKind": snap["holeKind"],
        "standard": snap["standard"],
        "standardIndex": snap["standard2"],
        "fastenerType": snap["fastenerType"],
        "fastenerTypeIndex": snap["fastenerType2"],
        "typeCode": snap["typeCode"],
        "endCondition": snap["endCondition"],
        "through": snap["through"],
        "threaded": snap["threaded"],
        "size": snap["size"],
        "diameterMm": _mm(snap["diameterProp"]),
    }
    if snap["depthProp"]:
        out["depthMm"] = _mm(snap["depthProp"])
    if snap["threaded"]:
        out["threadDepthMm"] = _mm("ThreadDepth")
        out["threadDiameterMm"] = _mm("ThreadDiameter")
    if snap["hasCounterbore"]:
        out["counterboreDiameterMm"] = _mm("CounterBoreDiameter")
        out["counterboreDepthMm"] = _mm("CounterBoreDepth")
    if snap["hasCountersink"]:
        out["countersinkDiameterMm"] = _mm("CounterSinkDiameter")
        out["countersinkAngleDeg"] = round(
            math.degrees(float(snap["raw"].get("CounterSinkAngle", 0.0))), 6)
    return out


def _holewzd_summary(snap):
    parts = ["%s %s" % (snap["holeKind"], snap["size"] or "?")]
    if snap["diameterProp"]:
        parts.append("主孔 Ø%gmm" % (snap["raw"][snap["diameterProp"]] / MM))
    if snap["depthProp"]:
        parts.append("深 %gmm" % (snap["raw"][snap["depthProp"]] / MM))
    if snap["threaded"]:
        parts.append("螺纹深 %gmm（公称 Ø%gmm）" % (
            snap["raw"]["ThreadDepth"] / MM, snap["raw"]["ThreadDiameter"] / MM))
    if snap["hasCounterbore"]:
        parts.append("柱沉孔 Ø%gmm×%gmm" % (
            snap["raw"]["CounterBoreDiameter"] / MM, snap["raw"]["CounterBoreDepth"] / MM))
    if snap["hasCountersink"]:
        parts.append("锥沉孔 Ø%gmm×%g°" % (
            snap["raw"]["CounterSinkDiameter"] / MM,
            math.degrees(snap["raw"]["CounterSinkAngle"])))
    if snap["through"]:
        parts.append("贯通")
    return "，".join(parts)


def _holewzd_fmt(value, unit):
    if unit == "text":
        return str(value)
    return _edit_fmt(float(value), unit)


def _holewzd_plan(snap, chosen, name):
    """把入参折算成 HoleWzd 写入计划并做可用性/几何关系预检。"""
    size_target = None
    size_changed = False
    if "size" in chosen:
        size_target = str(chosen["size"][1]).strip()
        if not size_target:
            raise sw_com.SwError("BAD_REQUEST：size 不能为空")
        size_changed = size_target.upper() != snap["size"].strip().upper()

    sets = []
    for field, (spec, val, alias) in chosen.items():
        if field == "size":
            continue
        if field == "depth" and snap["through"]:
            raise sw_com.SwError(
                "BAD_REQUEST：特征 %s 是贯通孔，没有盲孔深度 depth 可改；"
                "贯通深度由几何/贯穿条件决定（可改 diameter/沉头/螺纹参数）" % name)
        if field == "thread_depth" and not snap["threaded"]:
            raise sw_com.SwError(
                "BAD_REQUEST：特征 %s 不是螺纹孔（%s），不能改 thread_depth"
                % (name, snap["fastenerType"] or snap["holeKind"]))
        if field.startswith("counterbore_") and not snap["hasCounterbore"]:
            raise sw_com.SwError(
                "BAD_REQUEST：特征 %s 不是柱形沉孔（%s），不能改 %s"
                % (name, snap["holeKind"], field))
        if field.startswith("countersink_") and not snap["hasCountersink"]:
            raise sw_com.SwError(
                "BAD_REQUEST：特征 %s 不是锥形沉孔（%s），不能改 %s"
                % (name, snap["holeKind"], field))
        prop = _holewzd_prop_for_field(snap, field)
        if not prop:
            raise sw_com.SwError(
                "BAD_REQUEST：特征 %s 当前定义不支持字段 %s（孔型 %s）"
                % (name, field, snap["holeKind"]))
        if spec["unit"] == "mm":
            target_si = float(val) * MM
        elif spec["unit"] == "deg":
            target_si = math.radians(float(val))
        else:
            raise sw_com.SwError("BAD_REQUEST：字段 %s 单位 %s 不支持" % (field, spec["unit"]))
        sets.append({
            "field": field,
            "alias": alias,
            "spec": spec,
            "prop": prop,
            "target_user": float(val),
            "target_si": target_si,
            "unit": spec["unit"],
        })

    # 预检：未改规格时，当前值 + 显式覆盖值可完整计算；
    # 改规格时标准派生量由 ChangeStandard 决定，只校验用户显式同时给出的成对字段。
    def _eff(field):
        if field in chosen:
            return float(chosen[field][1])
        return _holewzd_user_value(snap, field)

    explicit = set(chosen.keys())
    if not size_changed:
        diam = _eff("diameter") if snap["diameterProp"] else None
        if snap["threaded"]:
            if not snap["through"]:
                if "depth" in explicit or "thread_depth" in explicit:
                    depth = _eff("depth")
                    td = _eff("thread_depth")
                    if depth <= td + 1e-6:
                        raise sw_com.SwError(
                            "BAD_REQUEST：盲孔螺纹深度（%g mm）必须小于底孔深度（%g mm）；"
                            "两者相等或更深会触发 SW2024 异型孔坏分支" % (td, depth))
            elif "thread_depth" in explicit:
                through_depth = float(snap["raw"].get("ThruTapDrillDepth", 0.0)) / MM
                td = _eff("thread_depth")
                if through_depth > 1e-9 and td > through_depth + 1e-6:
                    raise sw_com.SwError(
                        "BAD_REQUEST：通孔螺纹深度（%g mm）不能超过通孔深度（%g mm）；"
                        "通孔螺纹深度会被 SW 截断到通孔深度" % (td, through_depth))
        if snap["hasCounterbore"]:
            cb_d = _eff("counterbore_diameter")
            cb_h = _eff("counterbore_depth")
            if cb_d <= diam + 1e-9:
                raise sw_com.SwError(
                    "BAD_REQUEST：柱形沉孔直径（%g mm）必须大于主孔径（%g mm）；"
                    "否则会切出无效/反转几何" % (cb_d, diam))
            if not snap["through"] and ("counterbore_depth" in explicit or "depth" in explicit):
                depth = _eff("depth")
                if cb_h >= depth - 1e-6:
                    raise sw_com.SwError(
                        "BAD_REQUEST：柱形沉孔深度（%g mm）必须小于盲孔深度（%g mm）"
                        % (cb_h, depth))
        if snap["hasCountersink"]:
            cs_d = _eff("countersink_diameter")
            if cs_d <= diam + 1e-9:
                raise sw_com.SwError(
                    "BAD_REQUEST：锥形沉孔直径（%g mm）必须大于主孔径（%g mm）"
                    % (cs_d, diam))
    else:
        if (snap["threaded"] and not snap["through"]
                and "depth" in explicit and "thread_depth" in explicit):
            depth = float(chosen["depth"][1])
            td = float(chosen["thread_depth"][1])
            if depth <= td + 1e-6:
                raise sw_com.SwError(
                    "BAD_REQUEST：盲孔螺纹深度（%g mm）必须小于底孔深度（%g mm）" % (td, depth))
        if snap["hasCounterbore"] and "diameter" in explicit and "counterbore_diameter" in explicit:
            diam = float(chosen["diameter"][1])
            cb_d = float(chosen["counterbore_diameter"][1])
            if cb_d <= diam + 1e-9:
                raise sw_com.SwError(
                    "BAD_REQUEST：柱形沉孔直径（%g mm）必须大于主孔径（%g mm）" % (cb_d, diam))
        if snap["hasCountersink"] and "diameter" in explicit and "countersink_diameter" in explicit:
            diam = float(chosen["diameter"][1])
            cs_d = float(chosen["countersink_diameter"][1])
            if cs_d <= diam + 1e-9:
                raise sw_com.SwError(
                    "BAD_REQUEST：锥形沉孔直径（%g mm）必须大于主孔径（%g mm）" % (cs_d, diam))

    return {"size": size_target, "sizeChanged": size_changed, "sets": sets}


def _holewzd_apply_def(feat, doc, plan, before):
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EDIT_FAILED：写前读取异型孔定义失败（%s）" % exc) from exc
    if d is None:
        raise sw_com.SwError("EDIT_FAILED：写前异型孔 GetDefinition 返回空")
    dd = sw_com.empty_dispatch()
    try:
        try:
            d.AccessSelections(doc, dd)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EDIT_FAILED：异型孔 AccessSelections 失败（%s）" % exc) from exc
        if plan.get("sizeChanged"):
            try:
                changed = d.ChangeStandard(
                    int(before["standard2"]), int(before["fastenerType2"]), plan["size"])
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError(
                    "BAD_REQUEST：规格 %s 不被当前标准/紧固件类型接受（%s）"
                    % (plan["size"], str(exc)[:160])) from exc
            if changed is False:
                raise sw_com.SwError(
                    "BAD_REQUEST：规格 %s 不被当前标准/紧固件类型接受（ChangeStandard 返回 False）"
                    % plan["size"])
        for item in plan.get("sets", []):
            try:
                setattr(d, item["prop"], float(item["target_si"]))
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError(
                    "EDIT_FAILED：设置 %s=%s 失败（%s）"
                    % (item["prop"], item["target_user"], exc)) from exc
        try:
            ok = feat.ModifyDefinition(d, doc, dd)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EDIT_FAILED：异型孔 ModifyDefinition 抛异常（%s）" % exc) from exc
        if not ok:
            raise sw_com.SwError("EDIT_FAILED：异型孔 ModifyDefinition 返回 False")
    finally:
        try:
            d.ReleaseSelectionAccess()
        except Exception:  # noqa: BLE001
            pass


def _holewzd_invariant_failures(snap):
    fails = []
    diam = float(snap["raw"].get(snap["diameterProp"], 0.0))
    if diam <= 1e-9:
        fails.append("主孔径非正（%s=%g）" % (snap["diameterProp"], diam / MM))
    if snap["threaded"]:
        td = float(snap["raw"].get("ThreadDepth", 0.0))
        if td <= 1e-9:
            fails.append("螺纹深度非正")
        if not snap["through"]:
            depth = float(snap["raw"].get(snap["depthProp"], 0.0))
            if depth <= 1e-9:
                fails.append("盲孔深度非正")
            elif td > 1e-9 and depth <= td + 1e-6:
                fails.append("螺纹深度（%g mm）必须小于底孔深度（%g mm）"
                             % (td / MM, depth / MM))
        else:
            through_depth = float(snap["raw"].get("ThruTapDrillDepth", 0.0))
            if through_depth > 1e-9 and td > through_depth + 1e-6:
                fails.append("通孔螺纹深度（%g mm）超过通孔深度（%g mm）"
                             % (td / MM, through_depth / MM))
    if snap["hasCounterbore"]:
        cb_d = float(snap["raw"].get("CounterBoreDiameter", 0.0))
        cb_h = float(snap["raw"].get("CounterBoreDepth", 0.0))
        if cb_d <= 1e-9:
            fails.append("柱形沉孔直径非正")
        elif cb_d <= diam + 1e-9:
            fails.append("柱形沉孔直径（%g mm）不大于主孔径（%g mm）"
                         % (cb_d / MM, diam / MM))
        if cb_h <= 1e-9:
            fails.append("柱形沉孔深度非正")
        elif not snap["through"]:
            depth = float(snap["raw"].get(snap["depthProp"], 0.0))
            if depth > 1e-9 and cb_h >= depth - 1e-6:
                fails.append("柱形沉孔深度（%g mm）不小于盲孔深度（%g mm）"
                             % (cb_h / MM, depth / MM))
    if snap["hasCountersink"]:
        cs_d = float(snap["raw"].get("CounterSinkDiameter", 0.0))
        ang = float(snap["raw"].get("CounterSinkAngle", 0.0))
        if cs_d <= 1e-9:
            fails.append("锥形沉孔直径非正")
        elif cs_d <= diam + 1e-9:
            fails.append("锥形沉孔直径（%g mm）不大于主孔径（%g mm）"
                         % (cs_d / MM, diam / MM))
        if ang <= 1e-9 or ang >= math.pi:
            fails.append("锥形沉孔角度（%g°）必须在 (0, 180°) 内" % math.degrees(ang))
    return fails


def _holewzd_rollback(feat, doc, before):
    ok_all = True
    try:
        d = sw_com._value(feat, "GetDefinition")
        if d is None:
            return False
        dd = sw_com.empty_dispatch()
        try:
            d.AccessSelections(doc, dd)
        except Exception:  # noqa: BLE001
            return False
        try:
            cur_size = _holewzd_text(d, "FastenerSize").strip()
            if cur_size.upper() != before["size"].strip().upper():
                try:
                    if not d.ChangeStandard(
                            int(before["standard2"]), int(before["fastenerType2"]),
                            before["size"]):
                        ok_all = False
                except Exception:  # noqa: BLE001
                    ok_all = False
            for prop in before.get("activeProps") or []:
                if prop in before["raw"]:
                    try:
                        setattr(d, prop, float(before["raw"][prop]))
                    except Exception:  # noqa: BLE001
                        ok_all = False
            try:
                if not feat.ModifyDefinition(d, doc, dd):
                    ok_all = False
            except Exception:  # noqa: BLE001
                ok_all = False
        finally:
            try:
                d.ReleaseSelectionAccess()
            except Exception:  # noqa: BLE001
                pass
        try:
            sw_com._value(doc, "EditRebuild3")
        except Exception:  # noqa: BLE001
            ok_all = False
        after = _holewzd_snapshot(feat)
        if after["size"].strip().upper() != before["size"].strip().upper():
            ok_all = False
        for prop in before.get("activeProps") or []:
            old = float(before["raw"].get(prop, 0.0))
            new = float(after["raw"].get(prop, 0.0))
            if abs(new - old) > _edit_tol(old):
                ok_all = False
    except Exception:  # noqa: BLE001
        ok_all = False
    return ok_all


def _holewzd_feat_name(feat):
    try:
        return str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        return ""


def _feat_edit_hole_wizard(args, doc, feat, name, kind, strategy, chosen):
    """F9：通过 IWizardHoleFeatureData2 + IFeature::ModifyDefinition 编辑 HoleWzd。

    支持孔向导定义里的规格/孔径/深度/沉头/螺纹深度；不套 IDimension，
    仅支持 scope=current。写后回读定义并做几何关系/体积/错误码检查，失败按原定义回滚。
    """
    scope_raw = str(args.get("scope") or "current").strip()
    if scope_raw not in ("", "current"):
        raise sw_com.SwError(
            "BAD_REQUEST：异型孔向导通过 IWizardHoleFeatureData2 修改，仅支持 scope=current"
            "（当前配置）；不支持 scope=%s" % scope_raw)
    dry_run = bool(args.get("dry_run", args.get("dryRun", False)))
    cur = _holewzd_snapshot(feat)
    plan = _holewzd_plan(cur, chosen, name)
    plan_set_by_field = {it["field"]: it for it in plan["sets"]}

    plan_items = []
    for field, (spec, _val, source_key) in chosen.items():
        if field == "size":
            plan_items.append({
                "field": field,
                "aliasUsed": source_key,
                "label": spec["label"],
                "prop": "FastenerSize",
                "unit": "text",
                "before": cur["size"],
                "target": plan["size"],
            })
        else:
            it = plan_set_by_field[field]
            plan_items.append({
                "field": field,
                "aliasUsed": source_key,
                "label": spec["label"],
                "prop": it["prop"],
                "unit": spec["unit"],
                "before": _holewzd_user_value(cur, field),
                "target": it["target_user"],
            })

    notes = []
    if plan["sizeChanged"]:
        notes.append("规格变更走 ChangeStandard；未显式指定的标准派生尺寸会按新规格的默认值重算")

    if dry_run:
        results = []
        for item in plan_items:
            results.append({
                "label": item["label"],
                "field": item["field"],
                "prop": item["prop"],
                "unit": item["unit"],
                "before": item["before"],
                "target": item["target"],
                "ok": True,
            })
        msg = "预演：%s 可改 %s（未写入）" % (
            name,
            ", ".join("%s: %s" % (
                it["field"], _holewzd_fmt(it["target"], it["unit"]))
                for it in plan_items))
        if notes:
            msg += "；" + "；".join(notes)
        return {
            "ok": True,
            "op": "edit",
            "dryRun": True,
            "feature": name,
            "featureType": kind or "HoleWzd",
            "strategy": strategy["key"],
            "scope": "current",
            "configsEdited": [],
            "changed": [],
            "results": results,
            "holeBefore": _holewzd_public(cur),
            "holeAfter": None,
            "sizeChanged": plan["sizeChanged"],
            "notes": notes,
            "message": msg,
        }

    did_write = bool(plan["sizeChanged"] or plan["sets"])
    vol_before = _edit_volume(doc)
    center_before = _edit_center(doc)
    box_before = _part_box_mm(doc)
    errs_before = _edit_whats_wrong(doc)

    write_error = None
    rebuild_error = None
    rebuild_returned = None
    if did_write:
        try:
            _holewzd_apply_def(feat, doc, plan, cur)
        except Exception as exc:  # noqa: BLE001
            write_error = exc
    if write_error is None and did_write:
        try:
            rebuild_returned = sw_com._value(doc, "EditRebuild3")
        except Exception as exc:  # noqa: BLE001
            rebuild_error = exc

    after = None
    errs_after = None
    check_failures = []
    if write_error is None and rebuild_error is None:
        try:
            after = _holewzd_snapshot(feat)
        except Exception as exc:  # noqa: BLE001
            check_failures.append("读回异型孔定义失败（%s）" % exc)
        if after is not None:
            for item in plan_items:
                if item["field"] == "size":
                    if str(after["size"]).strip().upper() != str(item["target"]).strip().upper():
                        check_failures.append(
                            "size 写入 %s，回读 %s" % (item["target"], after["size"]))
                else:
                    got = _holewzd_user_value(after, item["field"])
                    if got is None:
                        check_failures.append("%s 回读为空" % item["field"])
                    elif abs(float(got) - float(item["target"])) > _edit_tol(float(item["target"])):
                        check_failures.append(
                            "%s 写入 %s，回读 %s"
                            % (item["field"],
                               _holewzd_fmt(item["target"], item["unit"]),
                               _holewzd_fmt(got, item["unit"])))
            check_failures.extend(_holewzd_invariant_failures(after))
        if did_write:
            errs_after = _edit_whats_wrong(doc)
            if errs_after is not None and errs_before is not None and errs_after > errs_before:
                check_failures.append("重建报错数增加（%s -> %s）" % (errs_before, errs_after))

    vol_after = _edit_volume(doc) if write_error is None and rebuild_error is None else None
    center_after = _edit_center(doc) if write_error is None and rebuild_error is None else None
    if (vol_before is not None and vol_before > 1e-6
            and vol_after is not None and vol_after <= 1e-6):
        check_failures.append("体积掉到 0（%s -> %s）" % (vol_before, vol_after))
    box_after = _part_box_mm(doc) if write_error is None and rebuild_error is None else None

    if write_error is not None or rebuild_error is not None or check_failures:
        bad_request = (write_error is not None
                       and str(write_error).startswith("BAD_REQUEST：")
                       and rebuild_error is None and not check_failures)
        rolled_back = _holewzd_rollback(feat, doc, cur) if (did_write and not bad_request) else True
        current_name = _holewzd_feat_name(feat) or name
        details = []
        if write_error is not None:
            details.append("写入异常：%s" % write_error if not bad_request else str(write_error))
        if rebuild_error is not None:
            details.append("重建异常：%s" % rebuild_error)
        details.extend(check_failures)
        name_note = ("；当前特征名=%s" % current_name) if current_name != name else ""
        if bad_request:
            raise sw_com.SwError("%s（未写入模型）%s" % (str(write_error), name_note))
        raise sw_com.SwError(
            "EDIT_FAILED：特征 %s 编辑失败：%s；已恢复旧值=%s%s"
            % (name, "；".join(details) or "未知原因",
               "是" if rolled_back else "否（请检查模型）", name_note))

    results = []
    changed = []
    definition_changed = False
    for item in plan_items:
        field = item["field"]
        if field == "size":
            after_val = after["size"]
            if str(after_val).strip().upper() != str(item["before"]).strip().upper():
                definition_changed = True
        else:
            after_val = _holewzd_user_value(after, field)
            if after_val is not None and abs(float(after_val) - float(item["before"])) > _edit_tol(float(item["before"])):
                definition_changed = True
        results.append({
            "label": item["label"],
            "field": field,
            "prop": item["prop"],
            "unit": item["unit"],
            "before": item["before"],
            "target": item["target"],
            "after": after_val,
            "ok": True,
        })
        changed.append("%s=%s" % (field, _holewzd_fmt(after_val, item["unit"])))

    derived_changes = []
    chosen_fields = {it["field"] for it in plan_items}
    for field in ("diameter", "depth", "thread_depth",
                  "counterbore_diameter", "counterbore_depth",
                  "countersink_diameter", "countersink_angle"):
        if field in chosen_fields:
            continue
        b = _holewzd_user_value(cur, field)
        a = _holewzd_user_value(after, field)
        if a is None or b is None:
            continue
        if abs(float(a) - float(b)) > _edit_tol(float(b)):
            derived_changes.append({
                "field": field,
                "before": b,
                "after": a,
                "unit": "deg" if field == "countersink_angle" else "mm",
            })
            definition_changed = True
    if plan["sizeChanged"] and str(cur["size"]).strip().upper() != str(after["size"]).strip().upper():
        definition_changed = True

    delta = None
    volume_changed = None
    if vol_before is not None and vol_after is not None:
        delta = round(vol_after - vol_before, 3)
        volume_changed = abs(vol_after - vol_before) > 1e-6
    box_changed = None
    if box_before and box_after:
        ba, bb = box_before.get("size_mm") or [], box_after.get("size_mm") or []
        if len(ba) == 3 and len(bb) == 3:
            box_changed = any(abs(float(ba[i]) - float(bb[i])) > 1e-6 for i in range(3))
    center_changed = None
    if center_before and center_after:
        center_changed = any(
            abs(center_before[i] - center_after[i]) > 1e-4 for i in range(3))
    geometry_changed = None
    if volume_changed is not None or box_changed is not None or center_changed is not None:
        geometry_changed = bool(volume_changed) or bool(box_changed) or bool(center_changed)

    warning = None
    if not definition_changed and not geometry_changed:
        warning = "目标值与原值相同，定义与实体几何均未变化"
    elif definition_changed and not geometry_changed:
        warning = ("定义已写入并回读一致，但体积、包围盒和质心均未变化；"
                   "可能只改了螺纹深度等不改变实体孔形的参数（装饰螺纹/标注变化）")
    name_after = _holewzd_feat_name(feat) or name
    msg = "特征 %s 已改：%s（%s）" % (
        name, ", ".join(changed), _holewzd_summary(after))
    if derived_changes:
        msg += "；随规格联动：" + ", ".join(
            "%s %s→%s" % (
                d["field"],
                _holewzd_fmt(d["before"], d["unit"]),
                _holewzd_fmt(d["after"], d["unit"]))
            for d in derived_changes)
    if notes:
        msg += "；" + "；".join(notes)
    if name_after != name:
        msg += "；⚠ 规格变更后特征名已变为 %s，后续请用新名" % name_after
    if warning:
        msg += "；⚠ " + warning

    return {
        "ok": True,
        "op": "edit",
        "dryRun": False,
        "feature": name,
        "featureAfter": name_after,
        "featureType": kind or "HoleWzd",
        "strategy": strategy["key"],
        "scope": "current",
        "configsEdited": [],
        "activeConfig": _edit_active_config(doc) or None,
        "changed": changed,
        "results": results,
        "derivedChanges": derived_changes,
        "rebuildErrors": errs_after,
        "rebuildReturned": rebuild_returned,
        "volumeBeforeMm3": round(vol_before, 3) if vol_before is not None else None,
        "volumeAfterMm3": round(vol_after, 3) if vol_after is not None else None,
        "volumeDeltaMm3": delta,
        "geometryChanged": geometry_changed,
        "definitionChanged": definition_changed,
        "warning": warning,
        "centerBeforeMm": center_before,
        "centerAfterMm": center_after,
        "boxBeforeMm": (box_before or {}).get("size_mm"),
        "boxAfterMm": (box_after or {}).get("size_mm"),
        "holeBefore": _holewzd_public(cur),
        "holeAfter": _holewzd_public(after),
        "sizeChanged": plan["sizeChanged"],
        "notes": notes,
        "message": msg,
    }


def feat_edit(args):
    """统一特征编辑入口：按特征类型分发到已登记的编辑策略。

    对外仍是一个工具/一个 op：
      - op：`feat_edit`（桥），MCP：`sw_feat op=edit`，JS：`sw_feat_edit_feature`
      - 现有支持：圆角 radius、倒角 width、拉伸/切除 depth、抽壳 thickness（单位 mm）、
        旋转 angle / angle_deg（单位度，范围 (0, 360]）、
        拔模 angle / angle_deg（单位度，范围 (0, 90)，仅改拔模角；方向/中性面不可直接编辑）、
        线性阵列 count / instances（整数 ≥ 2，D1）与 spacing_mm / spacing（mm，D3）、
        圆周阵列 count / instances（整数 ≥ 2，D1）与 total_angle_deg / angle_deg / angle（度，范围 (0, 360]，D3）、
        圆顶 height / height_mm（单位 mm，D1，仅改高度；反向/椭圆/目标面不可直接编辑）、
        螺旋线/涡状线 height / pitch / revolutions（mm、mm、圈；走 HelixFeatureData，
        仅 scope=current；涡状线只支持 pitch/revolutions，单改派生量会切换定义方式）、
        异型孔向导 HoleWzd size（规格字符串，走 ChangeStandard）、diameter / diameter_mm、
        depth / depth_mm、thread_depth / thread_depth_mm、counterbore_diameter/counterbore_depth
        （mm）、countersink_diameter（mm）/countersink_angle_deg（度）（走
        IWizardHoleFeatureData2 + ModifyDefinition，仅 scope=current；通孔不支持 depth；
        非螺纹不支持 thread_depth；非沉孔不支持对应沉头字段）、
        扫描/扫描切除 Sweep/SweepCut diameter / diameter_mm / circular_diameter_mm /
        circular_diameter（仅 CircularProfile=True 的圆形轮廓，如 profile_type=circular 的
        扫描切除；草图轮廓不支持）、twist_angle / twist_angle_deg / twist_deg / twist（度，
        走 ISweepFeatureData + ModifyDefinition，仅 scope=current；非 0 自动切
        ConstantTwistAlongPath(8)，其它方向/引导线/切向/薄壁需重建）、
        钣金基体法兰 SMBaseFlange thickness / thickness_mm（mm，走 IBaseFlangeFeatureData
        + ModifyDefinition，仅 scope=current；只支持基体法兰特征，外层 SheetMetal 文件夹
        特征会拒绝）、旋转曲面 RevolvRefSurf angle / angle_deg（度，范围 (0,360]，走
        ISurfRevolveFeatureData + ModifyDefinition，仅 scope=current；其他曲面特征拒绝）
      - 放样（本机 GetTypeName2=Blend）、弯曲（本机 GetTypeName2=Bending）等非标量特征
        明确返回 EDIT_NOT_SUPPORTED + “非标量定义特征，请删除原特征后按新定义重建”
        （弯曲无 GetDefinition/专用数据对象，D1/D2 写入不改变几何；重建用 feat_flex）
      - 别名：radius_mm / width_mm / depth_mm / thickness_mm / pitch_mm / rev 等价
      - scope：current（默认，与旧行为一致）/ all / 具体配置名
      - dry_run：true 只读目标尺寸并预演，不写入

    每次写入都走已验证的 `IDimension.SetSystemValue3` 正路（不走不生效的
    FeatureData 直接赋值），并做：写前值保存 → 写后重建 → 回读比对 →
    whatsWrong/体积检查；任一步失败自动恢复旧值并重建，绝不谎报成功。
    """
    doc = _target_doc(_sw(args), args)
    name = str(_need(args, "feature") or "").strip()
    if not name:
        raise sw_com.SwError("BAD_REQUEST：feature 不能为空")

    title = sw_com.doc_title(doc)
    sw_com._activate_doc(doc, title)

    # 常用场景是刚建完就改，最后特征快路径避免整树遍历。
    feat = None
    try:
        last = sw_com._value(doc.Extension, "GetLastFeatureAdded")
        if last is not None and str(sw_com._value(last, "Name")) == name:
            feat = last
    except Exception:  # noqa: BLE001
        feat = None
    if feat is None:
        feat = _find_feature(doc, name)
    if feat is None:
        raise sw_com.SwError("NOT_FOUND：找不到特征 %s" % name)

    kind = _edit_feature_type(feat)
    low_kind = kind.lower()
    strategy = _edit_match_strategy(low_kind)
    if strategy is None:
        label, reason = _edit_unsupported_reason(low_kind)
        if label and _edit_unsupported_is_rebuild(low_kind):
            raise sw_com.SwError(
                "EDIT_NOT_SUPPORTED：特征 %s（%s，%s）非标量定义特征，请删除重建：%s。"
                "已接入：%s。"
                % (name, kind or "?", label, reason, _edit_supported_summary())
            )
        if label:
            raise sw_com.SwError(
                "EDIT_NOT_SUPPORTED：特征 %s（%s，%s）暂未接入统一编辑：%s。"
                "已接入：%s。需要直接改原始尺寸可用 sw_param_list 查名后走 sw_param_set。"
                % (name, kind or "?", label, reason, _edit_supported_summary())
            )
        raise sw_com.SwError(
            "EDIT_NOT_SUPPORTED：特征 %s 的类型 %s 未登记编辑策略。已接入：%s。"
            % (name, kind or "?", _edit_supported_summary())
        )

    # 把入参里的字段别名归并到策略字段；未知参数直接拒绝，避免静默忽略。
    ignored = {"feature", "doc", "docProp", "scope", "dry_run", "dryRun", "launch"}
    field_by_alias = {}
    for spec in strategy["fields"]:
        for alias in spec["aliases"]:
            field_by_alias[alias] = spec

    chosen = {}  # canonical name -> (spec, raw value, source alias)
    for raw_key, raw_val in list(args.items()):
        if raw_key in ignored:
            continue
        spec = field_by_alias.get(raw_key)
        if spec is None:
            if strategy["key"] == "draft" and raw_key in (
                    "neutral", "flip", "faces", "prop_type"):
                raise sw_com.SwError(
                    "BAD_REQUEST：拔模特征 %s 当前只支持改角度 angle/angle_deg；"
                    "中性面/方向/拔模面需重建特征（本机 InsertMultiFaceDraft 没有可改写的定义对象）"
                    % name
                )
            if strategy["key"] in ("linear_pattern", "circular_pattern") and raw_key in (
                    "axis", "direction", "direction_name", "flip", "flip2",
                    "equal_spacing", "geometry_pattern", "features"):
                raise sw_com.SwError(
                    "BAD_REQUEST：阵列特征 %s 当前只支持改份数 count/instances 与%s；"
                    "方向/轴/翻转/等分/几何图案/母特征需重建特征（本机阵列特征没有可改写的定义对象）"
                    % (name, "间距 spacing_mm" if strategy["key"] == "linear_pattern"
                       else "角度 total_angle_deg/angle_deg")
                )
            if strategy["key"] == "dome" and raw_key in (
                    "reverse", "elliptic", "face_point_mm", "face_normal", "face"):
                raise sw_com.SwError(
                    "BAD_REQUEST：圆顶特征 %s 当前只支持改高度 height/height_mm；"
                    "反向/椭圆/目标面需重建特征（本机 InsertDome 没有可改写的定义对象）"
                    % name
                )
            allowed = ", ".join("/".join(s["aliases"]) for s in strategy["fields"])
            raise sw_com.SwError(
                "BAD_REQUEST：特征 %s（%s）不支持参数 %s；可改字段：%s"
                % (name, strategy["label"], raw_key, allowed)
            )
        if spec.get("unit") == "text":
            if raw_val is None or isinstance(raw_val, (bool, list, dict)):
                raise sw_com.SwError("BAD_REQUEST：%s 必须是非空字符串" % raw_key)
            val = str(raw_val).strip()
            if not val:
                raise sw_com.SwError("BAD_REQUEST：%s 必须是非空字符串" % raw_key)
            if len(val) > 64:
                raise sw_com.SwError("BAD_REQUEST：%s 过长（最多 64 字符）" % raw_key)
            prev = chosen.get(spec["name"])
            if prev is not None and str(prev[1]).strip().upper() != val.upper():
                raise sw_com.SwError(
                    "BAD_REQUEST：%s 和 %s 给了不同值（%s / %s）"
                    % (prev[2], raw_key, prev[1], val))
            if prev is None:
                chosen[spec["name"]] = (spec, val, raw_key)
            continue
        if raw_val is None or isinstance(raw_val, bool):
            raise sw_com.SwError("BAD_REQUEST：%s 必须是数字" % raw_key)
        try:
            val = float(raw_val)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：%s 必须是数字" % raw_key) from exc
        if not math.isfinite(val):
            raise sw_com.SwError("BAD_REQUEST：%s 必须是有限数字" % raw_key)
        if spec.get("positive") and val <= 0:
            raise sw_com.SwError("BAD_REQUEST：%s 必须大于 0" % raw_key)
        if spec.get("integer") and abs(val - round(val)) > 1e-9:
            raise sw_com.SwError("BAD_REQUEST：%s 必须是整数（当前 %g）" % (raw_key, val))
        if spec.get("integer"):
            val = float(round(val))
        if spec.get("min") is not None and val < float(spec["min"]):
            raise sw_com.SwError(
                "BAD_REQUEST：%s 不能小于 %g（当前 %g）" % (raw_key, float(spec["min"]), val)
            )
        if spec.get("max") is not None:
            limit = float(spec["max"])
            if spec.get("max_exclusive"):
                if val >= limit:
                    raise sw_com.SwError(
                        "BAD_REQUEST：%s 必须小于 %g（当前 %g）" % (raw_key, limit, val)
                    )
            elif val > limit:
                raise sw_com.SwError(
                    "BAD_REQUEST：%s 不能大于 %g（当前 %g）" % (raw_key, limit, val)
                )
        prev = chosen.get(spec["name"])
        if prev is not None and abs(prev[1] - val) > _edit_tol(val):
            raise sw_com.SwError(
                "BAD_REQUEST：%s 和 %s 给了不同值（%g / %g）"
                % (prev[2], raw_key, prev[1], val)
            )
        if prev is None:
            chosen[spec["name"]] = (spec, val, raw_key)

    if not chosen:
        allowed = ", ".join("/".join(s["aliases"]) for s in strategy["fields"])
        raise sw_com.SwError(
            "BAD_REQUEST：没有可改的参数（特征 %s，可改：%s）" % (name, allowed)
        )

    if strategy.get("custom") == "helix_data":
        return _feat_edit_helix(args, doc, feat, name, kind, strategy, chosen)
    if strategy.get("custom") == "sweep_data":
        return _feat_edit_sweep(args, doc, feat, name, kind, strategy, chosen)
    if strategy.get("custom") == "base_flange_data":
        return _feat_edit_single_def(
            args, doc, feat, name, kind, strategy, chosen,
            feature_label="钣金基体法兰",
            read_state=_base_flange_read_def,
            apply_state=_base_flange_apply_def,
            plan_state=_base_flange_plan,
            user_value=_base_flange_user_value,
            public_state=_base_flange_public,
            summary_state=_base_flange_summary,
            geometry_fn=None,
        )
    if strategy.get("custom") == "surface_revolve_data":
        return _feat_edit_single_def(
            args, doc, feat, name, kind, strategy, chosen,
            feature_label="旋转曲面",
            read_state=_surface_revolve_read_def,
            apply_state=_surface_revolve_apply_def,
            plan_state=_surface_revolve_plan,
            user_value=_surface_revolve_user_value,
            public_state=_surface_revolve_public,
            summary_state=_surface_revolve_summary,
            geometry_fn=_edit_surface_signature,
        )
    if strategy.get("custom") == "hole_wizard_data":
        return _feat_edit_hole_wizard(args, doc, feat, name, kind, strategy, chosen)

    which, config_names, scope_label, target_configs, active_name = _edit_resolve_scope(
        doc, args.get("scope"))
    edit_configs = list(target_configs) or [None]
    dry_run = bool(args.get("dry_run", args.get("dryRun", False)))

    plan = []
    for canon, (spec, target_user, source_key) in chosen.items():
        dim = _edit_dim(doc, feat, name, spec["dim"])
        if dim is None:
            raise sw_com.SwError(
                "EDIT_FAILED：特征 %s 找不到尺寸 %s" % (name, spec["dim"])
            )
        dtype = _edit_dim_type(dim)
        if spec["unit"] == "mm" and dtype == SW_DIM_ANGULAR:
            raise sw_com.SwError(
                "EDIT_FAILED：特征 %s 的 %s 是角度尺寸，不能按毫米改 %s"
                % (name, spec["dim"], canon)
            )
        # 2026-12-21 实机（SW2024 SP0.1）：Revolution 的 D1@旋转1 用 IDimension.GetType()
        # 返回 1（swOrdinateDimension），不是 swAngularDimension=3；本机角度尺寸实测返回 1，
        # 放行 1，仅拦截明确读到线性/其它类型的情况。单位由旋转策略固定为 deg。
        if spec["unit"] == "deg" and dtype not in (None, SW_DIM_ANGULAR, 1):
            raise sw_com.SwError(
                "EDIT_FAILED：特征 %s 的 %s 不是角度尺寸（GetType=%r），不能按度改 %s"
                % (name, spec["dim"], dtype, canon)
            )
        # 本机 SW2024 实测：LPattern/CirPattern 的份数尺寸 D1 GetType()=2。
        if spec["unit"] == "count" and dtype not in (None, 2):
            raise sw_com.SwError(
                "EDIT_FAILED：特征 %s 的 %s 不是份数尺寸（GetType=%r），不能按整数改 %s"
                % (name, spec["dim"], dtype, canon)
            )
        before_by_cfg = {}
        before_by_cfg_user = {}
        for cfg in edit_configs:
            try:
                bsi = _edit_read_si(dim, cfg, active_name)
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError(
                    "EDIT_FAILED：读特征 %s 的 %s 失败（配置 %s：%s）"
                    % (name, spec["dim"], cfg or "active", exc)
                ) from exc
            before_by_cfg[cfg] = bsi
            before_by_cfg_user[cfg] = _edit_from_system(bsi, spec["unit"])
        primary_cfg = active_name if active_name in before_by_cfg else edit_configs[0]
        before_si = before_by_cfg[primary_cfg]
        before_user = before_by_cfg_user[primary_cfg]
        target_si = _edit_to_system(target_user, spec["unit"])
        plan.append({
            "doc": doc, "field": canon, "aliasUsed": source_key,
            "label": spec["label"], "dimName": spec["dim"], "dim": dim,
            "unit": spec["unit"], "before_si": before_si, "before_user": before_user,
            "target_si": target_si, "target_user": target_user,
            "configs": edit_configs,
            "before_by_cfg": before_by_cfg,
            "before_by_cfg_user": before_by_cfg_user,
        })

    def _result_item(item, after_user=None, ok=True, error=None, per_config=None):
        out = {
            "label": item["field"],
            "field": item["field"],
            "dim": item["dimName"],
            "beforeMm": item["before_user"],
            "targetMm": item["target_user"],
            "unit": item["unit"],
            "ok": ok,
        }
        if after_user is not None:
            out["afterMm"] = after_user
        if per_config is not None:
            out["perConfig"] = per_config
        if error:
            out["error"] = error
        return out

    if dry_run:
        plan_results = []
        for it in plan:
            per = [{
                "config": cfg or "",
                "beforeMm": it["before_by_cfg_user"][cfg],
                "targetMm": it["target_user"],
            } for cfg in it["configs"]]
            plan_results.append(_result_item(it, per_config=per))
        return {
            "ok": True,
            "op": "edit",
            "dryRun": True,
            "feature": name,
            "featureType": kind or "?",
            "strategy": strategy["key"],
            "scope": scope_label,
            "configsEdited": [c for c in target_configs if c],
            "changed": [],
            "results": plan_results,
            "message": "预演：%s 可改 %s（未写入；配置：%s）" % (
                name,
                ", ".join("%s: %s -> %s" % (
                    it["field"], _edit_fmt(it["before_user"], it["unit"]),
                    _edit_fmt(it["target_user"], it["unit"])) for it in plan),
                ", ".join(c for c in target_configs if c) or "active",
            ),
        }

    # 写的是非活动配置时，活动配置的体积/bbox 不会变；不能据此判“几何没变”。
    touches_active = (
        scope_label == "current"
        or not target_configs
        or not active_name
        or active_name in target_configs
    )
    vol_before = _edit_volume(doc) if touches_active else None
    center_before = _edit_center(doc) if touches_active else None
    box_before = _part_box_mm(doc) if touches_active else None
    errs_before = _edit_whats_wrong(doc)
    feat_err_before = _edit_feature_error(feat)

    written = []
    write_error = None
    try:
        for item in plan:
            written.append(item)  # 先记再写，写一半抛异常也要尝试恢复
            if scope_label == "all" and target_configs:
                # 2026-12-21 Q9 实测：SetSystemValue3(值, SET_ALL_CONFIGS=2, None)
                # 在本机 SW2024 SP0.1 写入后 GetSystemValue2(非活动配置) 读回 0；
                # 逐配置按 SET_SPECIFIC_CONFIG 写，回读稳定。
                for cfg in item["configs"]:
                    if cfg:
                        sw_com.write_dim_config_si(item["dim"], item["target_si"], cfg)
                    else:
                        sw_com.write_dim_config_si(
                            item["dim"], item["target_si"], "", which=which,
                            config_names=config_names)
            else:
                sw_com.write_dim_config_si(
                    item["dim"], item["target_si"], "", which=which,
                    config_names=config_names)
    except Exception as exc:  # noqa: BLE001
        write_error = exc

    rebuild_error = None
    rebuild_returned = None
    if write_error is None:
        try:
            rebuild_returned = sw_com._value(doc, "EditRebuild3")
        except Exception as exc:  # noqa: BLE001
            rebuild_error = exc

    results = []
    check_failures = []
    if write_error is None and rebuild_error is None:
        errs_after = _edit_whats_wrong(doc)
        feat_err_after = _edit_feature_error(feat)
        for item in plan:
            per_cfg = []
            read_error = None
            item_ok = True
            for cfg in item["configs"]:
                try:
                    after_si = _edit_read_si(item["dim"], cfg, active_name)
                    after_user_cfg = _edit_from_system(after_si, item["unit"])
                except Exception as exc:  # noqa: BLE001
                    read_error = "读回配置 %s 失败（%s）" % (cfg or "active", exc)
                    per_cfg.append({"config": cfg or "", "ok": False,
                                    "error": str(exc)})
                    item_ok = False
                    check_failures.append("%s：%s" % (item["dimName"], read_error))
                    continue
                cfg_ok = abs(after_user_cfg - item["target_user"]) <= _edit_tol(
                    item["target_user"])
                per_cfg.append({
                    "config": cfg or "",
                    "afterMm": after_user_cfg,
                    "ok": cfg_ok,
                })
                if not cfg_ok:
                    item_ok = False
                    check_failures.append(
                        "%s[%s] 写入 %s，回读 %s"
                        % (item["field"], cfg or "active",
                           _edit_fmt(item["target_user"], item["unit"]),
                           _edit_fmt(after_user_cfg, item["unit"]))
                    )
            primary_cfg = (
                active_name if active_name in item["configs"] else item["configs"][0])
            primary_after = None
            for one in per_cfg:
                if one.get("config") == (primary_cfg or "") and one.get("afterMm") is not None:
                    primary_after = one["afterMm"]
                    break
            err = None
            if read_error:
                err = read_error
            elif not item_ok:
                err = "写后回读对不上目标"
            results.append(_result_item(
                item, after_user=primary_after, ok=item_ok, error=err, per_config=per_cfg))
        if errs_after is not None and errs_before is not None and errs_after > errs_before:
            check_failures.append("重建报错数增加（%s -> %s）" % (errs_before, errs_after))
        if (feat_err_before is not None and feat_err_after is not None
                and feat_err_after != 0 and feat_err_after != feat_err_before):
            check_failures.append("特征错误码变成 %s" % feat_err_after)
    else:
        errs_after = None
        for item in plan:
            results.append(_result_item(item, ok=False, error="写入或重建失败"))

    vol_after = (
        _edit_volume(doc)
        if touches_active and write_error is None and rebuild_error is None else None
    )
    center_after = (
        _edit_center(doc)
        if touches_active and write_error is None and rebuild_error is None else None
    )
    if (vol_before is not None and vol_before > 1e-6
            and vol_after is not None and vol_after <= 1e-6):
        check_failures.append("体积掉到 0（%s -> %s）" % (vol_before, vol_after))
    box_after = (
        _part_box_mm(doc)
        if touches_active and write_error is None and rebuild_error is None else None
    )

    if write_error is not None or rebuild_error is not None or check_failures:
        rolled_back = _edit_rollback(
            doc, written, which, config_names, active_name=active_name)
        details = []
        if write_error is not None:
            details.append("写入异常：%s" % write_error)
        if rebuild_error is not None:
            details.append("重建异常：%s" % rebuild_error)
        details.extend(check_failures)
        raise sw_com.SwError(
            "EDIT_FAILED：特征 %s 编辑失败：%s；已恢复旧值=%s"
            % (name, "；".join(details) or "未知原因", "是" if rolled_back else "否（请检查模型）")
        )

    changed = []
    for r in results:
        changed.append("%s=%s" % (r["field"], _edit_fmt(r["afterMm"], r["unit"])))
    delta = None
    volume_changed = None
    if touches_active and vol_before is not None and vol_after is not None:
        delta = round(vol_after - vol_before, 3)
        volume_changed = abs(vol_after - vol_before) > 1e-6
    box_changed = None
    if touches_active and box_before and box_after:
        ba, bb = box_before.get("size_mm") or [], box_after.get("size_mm") or []
        if len(ba) == 3 and len(bb) == 3:
            box_changed = any(abs(float(ba[i]) - float(bb[i])) > 1e-6 for i in range(3))
    center_changed = None
    if touches_active and center_before and center_after:
        center_changed = any(
            abs(center_before[i] - center_after[i]) > 1e-4 for i in range(3))
    geometry_changed = None
    if touches_active and (
            volume_changed is not None or box_changed is not None
            or center_changed is not None):
        geometry_changed = (
            bool(volume_changed) or bool(box_changed) or bool(center_changed))
    warning = None
    if geometry_changed is False:
        warning = ("尺寸已改并回读一致，但体积、包围盒和质心均未变化；"
                   "可能该尺寸不是当前端条件/方向的控制尺寸（例如双向切除 D1 朝外），"
                   "或特征当前不影响实体")
    msg = "特征 %s 已改：%s" % (name, ", ".join(changed))
    if not touches_active:
        msg += "（仅写入配置 %s；活动配置 %s 未变，未做体积对比）" % (
            ", ".join(c for c in target_configs if c) or "?",
            active_name or "?")
    if warning:
        msg += "；⚠ " + warning

    return {
        "ok": True,
        "op": "edit",
        "dryRun": False,
        "feature": name,
        "featureType": kind or "?",
        "strategy": strategy["key"],
        "scope": scope_label,
        "configsEdited": [c for c in target_configs if c],
        "activeConfig": active_name or None,
        "changed": changed,
        "results": results,
        "rebuildErrors": errs_after,
        "rebuildReturned": rebuild_returned,
        "volumeBeforeMm3": round(vol_before, 3) if vol_before is not None else None,
        "volumeAfterMm3": round(vol_after, 3) if vol_after is not None else None,
        "volumeDeltaMm3": delta,
        "geometryChanged": geometry_changed,
        "warning": warning,
        "centerBeforeMm": center_before,
        "centerAfterMm": center_after,
        "boxBeforeMm": (box_before or {}).get("size_mm"),
        "boxAfterMm": (box_after or {}).get("size_mm"),
        "message": msg,
    }
    # 2027-01-01 已进行优化 fp=9c1d235d


# ------------------------------------------------------------ 操作：投影

# 2026-12-13：本机互操作程序集反射出的签名（SolidWorks.Interop.sldworks.dll）
#   IModelDoc2.InsertProjectedSketch2(int Reverse) -> object
#       Reverse 0=默认方向 / 1=反向（仅"草图到面"且面在草图背面时需要）
#       选择集：源草图 mark=0，目标草图或目标面 mark=0，Append=True
#   IModelDoc2.InsertSplitLineProject(bool IsDirectional, bool FlipDir) -> void
#       选择集硬性要求：草图 mark=4，目标面 mark=1（多面逐个 append）
#       IsDirectional=False 双向投影；True 时 FlipDir 决定沿法向还是反法向
# 两者都不返回可判别结果（SplitLine 是 void），所以一律回读特征名/类型，
# 再加上"面数有没有变多"来自证，读不到就当失败，绝不谎报成功。


def _feature_count(doc):
    try:
        return int(sw_com._value(doc.FeatureManager, "GetFeatureCount", True))
    except Exception:  # noqa: BLE001
        return None


def _last_feature_info(doc):
    """最后加的特征 (name, type)。分割线返回 void，只能靠它自证。"""
    try:
        feat = sw_com._value(doc.Extension, "GetLastFeatureAdded")
    except Exception:  # noqa: BLE001
        feat = None
    if feat is None:
        return "", ""
    name = kind = ""
    try:
        name = str(sw_com._value(feat, "Name"))
    except Exception:  # noqa: BLE001
        pass
    try:
        kind = str(sw_com._value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        pass
    return name, kind


def _select_sketch_mark(doc, name, mark, append=False):
    """按名字选草图并带 Mark。

    先试特征对象自身的 `Select2(Append, Mark)`（Mark 就是第 2 参）；
    失败退回 `Extension.SelectByID2(..., Mark, 空 DISPATCH, 0)`。
    """
    feat = _find_feature(doc, name)
    if feat is not None:
        try:
            if bool(feat.Select2(bool(append), int(mark))):
                return True
        except Exception:  # noqa: BLE001
            pass
    return sw_com.select_by_id2(doc, name, "SKETCH", append=bool(append), mark=int(mark))


def _geom_snapshot(doc):
    try:
        return sw_com.geometry_snapshot(doc) or {}
    except Exception:  # noqa: BLE001
        return {}


def _modifier_geom_stats(doc):
    """圆角/倒角回包用的轻量几何前后读数：体积、面数、实体数。"""
    out = {"volumeMm3": None, "faceCount": None, "solidCount": None}
    try:
        snap = _geom_snapshot(doc)
        if isinstance(snap, dict) and snap.get("volume_mm3") is not None:
            out["volumeMm3"] = round(float(snap["volume_mm3"]), 4)
    except Exception:  # noqa: BLE001
        pass
    try:
        bodies = doc.GetBodies2(-1, True) or []
        if not isinstance(bodies, (list, tuple)):
            bodies = [bodies]
        solid = 0
        faces = 0
        for body in bodies:
            try:
                if bool(sw_com._value(body, "IsSolid")):
                    solid += 1
            except Exception:  # noqa: BLE001
                pass
            try:
                fs = body.GetFaces() or []
                if not isinstance(fs, (list, tuple)):
                    fs = [fs]
                faces += len(fs)
            except Exception:  # noqa: BLE001
                pass
        out["solidCount"] = solid
        out["faceCount"] = faces
    except Exception:  # noqa: BLE001
        pass
    return out


def _next_auto_feature_name(noun, before_names):
    """按已有名字算下一个应得的自动序号（消除失败回滚/命名计数器跳号）。"""
    pat = re.compile(r"^%s(\d+)$" % re.escape(noun))
    nums = []
    for name in before_names or []:
        m = pat.match(str(name or "").strip())
        if m:
            nums.append(int(m.group(1)))
    return "%s%d" % (noun, max(nums or [0]) + 1)


def _rename_new_modifier_feature(result, actual_name, noun, before_names):
    """若 SW 计数器因失败尝试跳号（如首个成功叫圆角2），尝试改回顺序名。"""
    actual = str(actual_name or "").strip()
    desired = _next_auto_feature_name(noun, before_names)
    if not actual or actual == desired or not re.match(r"^%s\d+$" % re.escape(noun), actual):
        return actual, None
    try:
        result.Name = desired
    except Exception:  # noqa: BLE001
        return actual, None
    new_name = actual
    try:
        new_name = str(sw_com._value(result, "Name") or desired)
    except Exception:  # noqa: BLE001
        new_name = desired
    if new_name == desired and new_name != actual:
        return new_name, actual
    return actual, None


def _persist_ref_b64_by_index(doc, edge_idx):
    """按当前边表索引取 persistent_ref（base64）；失败返回 None。"""
    try:
        recs = _indexed_body_edges(doc)
        idx = int(edge_idx)
        if 0 <= idx < len(recs):
            return _encode_persist_ref(_edge_persist_ref_bytes(doc, recs[idx]["edge"]))
    except Exception:  # noqa: BLE001
        pass
    return None


def feat_project_curve(args):
    """投影曲线：两张草图求交，或草图投影到面。

    args:
      sketch       源草图特征名（如「草图1」）
      sketch2      目标草图名 —— 给了就是"草图到草图"（两草图求交得 3D 曲线）
      face_point_mm + normal  目标面 —— 不给 sketch2 时走"草图到面"
      reverse      布尔，是否反转投影方向（只对草图到面有意义）
    """
    doc = _target_doc(_sw(args), args)
    src = str(_need(args, "sketch")).strip()
    dst_sketch = str(args.get("sketch2") or "").strip()
    point = args.get("face_point_mm")
    if not dst_sketch and not point:
        raise sw_com.SwError(
            "BAD_REQUEST：要么给 sketch2（草图到草图），要么给 face_point_mm（草图到面）"
        )
    if dst_sketch and dst_sketch == src:
        raise sw_com.SwError("BAD_REQUEST：sketch2 不能和 sketch 相同")

    before_count = _feature_count(doc)
    _clear_selection(doc)
    if not _select_sketch_mark(doc, src, 0, append=False):
        raise sw_com.SwError("SELECT_FAILED：选不中源草图 %s（名字要对得上特征树）" % src)

    if dst_sketch:
        if not _select_sketch_mark(doc, dst_sketch, 0, append=True):
            raise sw_com.SwError("SELECT_FAILED：选不中目标草图 %s" % dst_sketch)
        mode = "sketch2sketch"
    else:
        # _find_face 返回的是 dict（{"face":…, "box_mm":…, "normal":…}），不是 IFace2。
        # 2026-12-13：早先直接把 dict 传给 _select_face，Select4/Select2 全线 AttributeError，
        # 于是草图→面恒报 SELECT_FAILED。这里必须解包出 ["face"]。
        found, err = _find_face(doc, point, args.get("normal"))
        if found is None:
            raise sw_com.SwError("NO_FACE：%s" % err)
        face = found["face"] if isinstance(found, dict) else found
        if not _select_face(face, append=True):
            raise sw_com.SwError("SELECT_FAILED：选不中目标面")
        mode = "sketch2face"

    selected = int(sw_com._value(doc.SelectionManager, "GetSelectedObjectCount2", -1) or 0)
    try:
        feat = sw_com._value(doc, "InsertProjectedSketch2",
                             1 if args.get("reverse") else 0)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "PROJECT_FAILED：InsertProjectedSketch2 调用失败（%s）" % exc
        ) from exc
    # 2026-12-13 实测：InsertProjectedSketch2 的**返回值不可信**——曲线建成时也可能返回
    # None（probe2 即如此），反过来也出现过 CDispatch。所以成败只认特征树：
    # 增量 ≥1 且末特征不是草图/轮廓（本机投影曲线是「曲线1」/`RefCurve`）。
    # 返回值仅用来回填名字。reverse=true 静默不建特征时，增量 0 → 照常抛 PROJECT_FAILED。
    after_count = _feature_count(doc)
    name, kind = _last_feature_info(doc)
    if feat is not None:
        try:
            name = str(sw_com._value(feat, "Name")) or name
        except Exception:  # noqa: BLE001
            pass
    grew = (before_count is not None and after_count is not None
            and after_count > before_count)
    if not grew or kind in ("Sketch", "ProfileFeature"):
        raise sw_com.SwError(
            "PROJECT_FAILED：没生成投影曲线（特征数 %s → %s，末特征 %s/%s，选择集 %d 个对象；"
            "草图到面时 reverse 反向后会落空，两草图求交时轮廓必须真的相交）"
            % (before_count, after_count, name or "空", kind or "?", selected)
        )

    snap = _geom_snapshot(doc)
    return {
        "ok": True,
        "op": "project_curve",
        "mode": mode,
        "sketch": src,
        "sketch2": dst_sketch or None,
        "selected": selected,
        "feature": name,
        "featureType": kind,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "volumeMm3": snap.get("volume_mm3"),
        "bboxMm": snap.get("bbox"),
        "message": "投影曲线 %s 已生成（%s，选择集 %d 个对象，类型 %s）"
                   % (name or "?", "两草图求交" if mode == "sketch2sketch" else "草图投到面",
                      selected, kind or "?"),
    }
    # 2027-01-01 已进行优化 fp=6aa53347


def _promote_construction_segments(doc, sketch_name):
    """把草图中参与特征的构造几何临时转成普通几何。

    SolidWorks 官方规则：草图用于创建特征时构造几何会被忽略；分割线投影
    也不会切构造圆弧/直线。为兼容“教程里画成构造线但实际要求投影切面”
    的场景，本函数只把普通构造段（Style != -1）改成普通几何；中心线
    （CreateCenterLine 生成，Style == -1）保持构造，避免把它们投到面上
    多切出竖直线/水平线。

    改动落在原草图并保留普通几何状态：实测切回构造后重建会让分割线失效。
    """
    feat = _find_feature(doc, sketch_name)
    if feat is None:
        raise sw_com.SwError("SELECT_FAILED：找不到草图 %s，无法转换构造线" % sketch_name)
    try:
        sketch = feat.GetSpecificFeature2
        segs = list(sw_com._value(sketch, "GetSketchSegments") or [])
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "BAD_REQUEST：读不到草图 %s 的线段（%s）" % (sketch_name, exc)
        ) from exc
    promoted, skipped = [], []
    for seg in segs:
        try:
            is_const = bool(sw_com._value(seg, "ConstructionGeometry"))
        except Exception:  # noqa: BLE001
            continue
        if not is_const:
            continue
        try:
            style = int(sw_com._value(seg, "Style"))
        except Exception:  # noqa: BLE001
            style = 4
        try:
            name = str(sw_com._value(seg, "GetName") or "")
        except Exception:  # noqa: BLE001
            name = ""
        if style == -1:
            # 中心线默认样式（-1），始终保持构造几何
            skipped.append(name)
            continue
        try:
            # 属性不能走 _value(..., 值)：那是 getattr 取属性，不接受 setter 参数
            seg.ConstructionGeometry = False
            if not bool(seg.ConstructionGeometry):
                promoted.append(name)
        except Exception:  # noqa: BLE001
            pass
    if promoted:
        try:
            doc.ForceRebuild3(False)
        except Exception:  # noqa: BLE001
            pass
    return promoted, skipped


def feat_split_line(args):
    """分割线（投影型）：把草图轮廓投到面上，把面切成几块。

    args:
      sketch       草图特征名（选择时 Mark 必须为 4）
      faces        [{"point_mm": [x,y,z], "normal": [x,y,z]}] 目标面，Mark=1
      directional  布尔，False=双向投影（默认），True=单向
      flip         布尔，仅 directional=True 有效，控制沿法向还是反法向
      includeConstruction 布尔，默认 False。SolidWorks 默认忽略构造几何；
                    设 True 时先把草图里的普通构造线/弧转成普通几何（中心线
                    保持构造），再创建投影分割线；原草图会保留普通几何状态，
                    否则后续重建分割线会失效。
    """
    doc = _target_doc(_sw(args), args)
    src = str(_need(args, "sketch")).strip()
    specs = args.get("faces") or []
    if not specs:
        raise sw_com.SwError("BAD_REQUEST：faces 不能为空（每项给 point_mm，可带 normal）")
    directional = bool(args.get("directional", False))
    flip = bool(args.get("flip", False))
    include_construction = bool(
        sw_com.arg(args, "includeConstruction", False)
        or sw_com.arg(args, "projectConstruction", False)
    )

    faces_before = len(_body_faces(doc, include_surfaces=True))
    before_count = _feature_count(doc)
    before_names = set()
    cursor = sw_com._value(doc, "FirstFeature")
    while cursor is not None:
        before_names.add(str(sw_com._value(cursor, "Name")))
        cursor = sw_com._value(cursor, "GetNextFeature")
    _clear_selection(doc)

    promoted, skipped_centerlines = [], []
    if include_construction:
        promoted, skipped_centerlines = _promote_construction_segments(doc, src)
        _clear_selection(doc)

    if not _select_sketch_mark(doc, src, 4, append=False):
        raise sw_com.SwError("SELECT_FAILED：选不中草图 %s（或没能带上 Mark=4）" % src)

    picked = 0
    methods = []
    for index, spec in enumerate(specs, start=1):
        if isinstance(spec, dict):
            point, normal = spec.get("point_mm"), spec.get("normal")
        else:
            point, normal = spec, None
        found, err = _find_face(doc, point, normal, include_surfaces=True)
        if found is None:
            raise sw_com.SwError("NO_FACE：第 %d 个目标面找不到（%s）" % (index, err))
        # 同 feat_project_curve：_find_face 返回 dict，必须解包成 IFace2。
        # 早先这里把 dict 当面用，Select2 抛 AttributeError 被吞掉，等于**永远**走射线兜底
        # （回包 methods 恒为 SelectByRay 就是这个原因），掩盖了类型错误。
        face = found["face"] if isinstance(found, dict) else found
        # 仍必须 Mark=1，而 Select4 没有 mark 参数，所以主路径仍是 Select2(Append, 1)；
        # 本机 2026-12-13 实测它对箱体面返回 False，射线后备（第 10 参带 Mark）是实际可用路径。
        ok = False
        method = ""
        try:
            ok = bool(face.Select2(True, 1))
            method = "Select2"
        except Exception:  # noqa: BLE001
            ok = False
        if not ok and point:
            ok = sw_com._pick_by_ray(doc, point, type_wanted=2,
                                     append=True, mark=1)
            method = "SelectByRay"
        if not ok:
            raise sw_com.SwError("SELECT_FAILED：第 %d 个目标面选不中（Mark=1）" % index)
        methods.append(method)
        picked += 1

    try:
        sw_com._value(doc, "InsertSplitLineProject", directional, flip)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "SPLIT_FAILED：InsertSplitLineProject 调用失败（%s）" % exc
        ) from exc

    faces_after = len(_body_faces(doc, include_surfaces=True))
    after_count = _feature_count(doc)
    name, kind = _last_feature_info(doc)
    # InsertSplitLineProject 是 void，GetLastFeatureAdded 在部分版本会指到旧草图；
    # 以特征树新增项为准。
    cursor = sw_com._value(doc, "FirstFeature")
    while cursor is not None:
        nm = str(sw_com._value(cursor, "Name"))
        if nm not in before_names:
            name = nm
            try:
                kind = str(sw_com._value(cursor, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                pass
        cursor = sw_com._value(cursor, "GetNextFeature")
    grew = faces_after > faces_before
    if not grew and not (before_count is not None and after_count is not None
                         and after_count > before_count):
        raise sw_com.SwError(
            "SPLIT_FAILED：没生成分割线（草图 mark4 + %d 张面 mark1；"
            "草图轮廓要压在面上，且面要在投影方向的可达范围内）" % picked
        )

    snap = _geom_snapshot(doc)
    return {
        "ok": True,
        "op": "split_line",
        "sketch": src,
        "faces": picked,
        "selectMethods": methods,
        "directional": directional,
        "flip": flip,
        "includeConstruction": include_construction,
        "promotedConstructionSegments": promoted,
        "promotedConstructionCount": len(promoted),
        "skippedCenterlines": skipped_centerlines,
        "feature": name,
        "featureType": kind,
        "facesBefore": faces_before,
        "facesAfter": faces_after,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "volumeMm3": snap.get("volume_mm3"),
        "message": "分割线 %s 已生成：%d 张面参与，面数 %d → %d%s"
                   % (name or "?", picked, faces_before, faces_after,
                      "；已把 %d 段构造几何转为普通几何" % len(promoted)
                      if promoted else ""),
    }
    # 2027-01-01 已进行优化 fp=a5141024


def feat_dome(args):
    """圆顶（插入 → 特征 → 圆顶）。

    args:
      face_point_mm + face_normal : 要鼓起来的那张面（同 feat_pick 的选面口径；
                                    给面中心点最稳，如顶面 [0,218,0]）
      height_mm : 圆顶高度（mm，>0，必填）
      reverse   : 反向（布尔，默认 False）——穹顶朝另一侧鼓
      elliptic  : 椭圆圆顶（布尔，默认 False）——不勾就是标准球面

    实机坑（2026-12-16，百岁山瓶 v2 圆顶那一步）：IModelDoc2.InsertDome(Height,
    ReverseDir, DoEllipticSurface) 要求目标面用 **mark=1** 选中（官方 API 示例就是
    SelectByID2("", "FACE", x, y, z, False, 1, Nothing, 0)）。mark=0（_select_face 的
    Select4、_select_face_at 默认 mark=0、SelectByRay）时函数**静默空转**：不抛异常、
    不报错、特征树不增、体积不变——连测三种选面都这德行，容易被误判成「API 不存在」。
    另：本方法返回值恒 Void，只能拿「特征树前后差 + 最后特征 GetTypeName2=='Dome'」自证。
    """
    doc = _target_doc(_sw(args), args)
    height_mm = float(_need(args, "height_mm"))
    if height_mm <= 0:
        raise sw_com.SwError("BAD_REQUEST：height_mm 必须大于 0（收到 %s）" % height_mm)
    reverse = bool(args.get("reverse", False))
    elliptic = bool(args.get("elliptic", False))
    point = args.get("face_point_mm")
    normal = args.get("face_normal")
    found, err = _find_face(doc, point, normal)
    if found is None:
        raise sw_com.SwError(err or "NO_FACE：找不到目标面")
    center = found.get("center_mm") or point

    before_count = _feature_count(doc)
    before_snap = _geom_snapshot(doc)
    _clear_selection(doc)
    # 2026-12-25：SelectByID2("FACE") 按当前视角拾取，面背对镜头会选不中（实测默认等轴测
    # 下选 +Y 圆端面 SELECT_FAILED，切 "*上视" 后立刻成功）。失败时自动转视图重试一次。
    hit, view_used = sw_com.select_face_with_view_retry(
        doc, center, normal_mm=(normal or found.get("normal")), append=False, mark=1)
    if not hit:
        raise sw_com.SwError(
            "SELECT_FAILED：mark=1 的 SelectByID2 没选中面（center=%s；已自动切"
            "上/前/右/下/后/左六个标准视图重试仍不行，检查点是否真在面内、法向是否给对）"
            % (center,))

    try:
        doc.InsertDome(height_mm * MM, reverse, elliptic)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("DOME_FAILED：InsertDome 抛异常（%s）" % exc) from exc

    after_count = _feature_count(doc)
    name, kind = _last_feature_info(doc)
    snap = _geom_snapshot(doc)
    grew = before_count is not None and after_count is not None and after_count > before_count
    if kind != "Dome" and not grew:
        raise sw_com.SwError(
            "DOME_FAILED：InsertDome 静默空转（特征树 %s → %s，最后特征 %s/%s）。"
            "确认面是用 mark=1 选中的（SelectByID2(..., False, 1, callout, 0)）"
            % (before_count, after_count, name, kind))

    return {
        "ok": True,
        "op": "dome",
        "feature": name,
        "featureType": kind,
        "height_mm": height_mm,
        "reverse": reverse,
        "elliptic": elliptic,
        "faceCenterMm": center,
        "viewSwitchedTo": view_used,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "volumeBeforeMm3": before_snap.get("volume_mm3"),
        "volumeMm3": snap.get("volume_mm3"),
        "message": "圆顶 %s mm 已生成：%s（%s）" % (height_mm, name or "?", kind or "?"),
    }


# ---------------------------------------------------------------- Flex 特征
# IFeatureManager.InsertFlexFeature(RotX,RotY,RotZ, TanX,TanY,TanZ, RadX,RadY,RadZ,
#                                   Angle, PivotX,PivotY,PivotZ, Type, LeftTrim, RightTrim, HardEdges)
#
# 实机结论（2026-12-17，对照 莫比乌斯模板.SLDPRT 验收）：
# 1. 三个向量的语义（实测）：rot = 弯曲轴（面板红 X）；tan = 扭转轴 / 修剪面法向（面板蓝 Z）；
#    rad = 第三轴（与两者正交，本 op 取单位 cross(rot, tan)）。
# 2. Type 枚举（实测，和 API 文档写的顺序不一样！）：
#    0=弯曲、1=锥削、2=扭曲、3=伸展、4=实验（文档写 1=Twisting/2=Tapering，实际 2 才是扭曲）。
# 3. Angle 单位是弧度（传 180 会当 180 rad 炸出 91000mm 的怪形）。
# 4. LeftTrim/RightTrim 是「修剪面到三重轴原点的距离（米，正数）」，不是 UI 那种
#    「从包围盒极值内收」；传 0 → 两修剪面都落在原点 → InsertFlexFeature 直接返回 None；
#    传 1e-5 → 修剪面贴着原点 → 炸出巨怪形。UI 的 0mm 默认在 API 里要自己算成
#    包围盒沿 tan 轴的极值（本 op 省略时自动算）。
# 5. 必须先选中实体：body.Select(False, 1)，不选返回 None。
# 6. 复现 莫比乌斯模板（80×5×1000 直条）：twist rot=[1,0,0] tan=[0,0,1] 180°（trim 自动 ±500）
#    → bbox [109.3, 93.2, 1000] V 405442；紧接 bend rot=[0,-1,0] tan=[0,0,1] 360°
#    → bbox [363.1, 80.8, 383.0] V 405454，与模板最终环逐位对上。
#    折弯轴取反号会得到体积 0 的坏壳（ringB），所以这里不自动翻号。
# 7. 方向/符号敏感，用户给的轴原样透传（单位化），不擅自改向。
# 8. F7 实机（2026-12-22，SW2024 SP0.1，测试_弯曲编辑_01.SLDPRT）：Bending 特征
#    IFeature.GetDefinition / GetSpecificFeature2 / GetChildren 均为空，无 IFlexFeatureData；
#    D1@弯曲N / D2@弯曲N 可 SetSystemValue3 写入并回读，但包围盒/体积不变（不驱动几何），
#    因此 feat_edit 走 _EDIT_UNSUPPORTED rebuild:True，改参数只能删除后用本 op 重建。

_FLEX_TYPES = {"bend": 0, "taper": 1, "twist": 2, "stretch": 3}
# 实测 Type 值与产品面板标签的对应（面板：折弯/扭曲/锥削/伸展）
_FLEX_LABEL = {"bend": "折弯", "taper": "锥削", "twist": "扭曲", "stretch": "伸展"}


def _vec3_arg(value, default, name):
    if value is None:
        return list(default)
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise sw_com.SwError("BAD_REQUEST：%s 必须是 [x, y, z]（收到 %r）" % (name, value))
    try:
        return [float(value[0]), float(value[1]), float(value[2])]
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s 三个分量必须都是数字" % name) from exc


def _vec3_unit(vec, name):
    norm = math.sqrt(vec[0] * vec[0] + vec[1] * vec[1] + vec[2] * vec[2])
    if norm < 1e-12:
        raise sw_com.SwError("BAD_REQUEST：%s 不能是零向量" % name)
    return [vec[0] / norm, vec[1] / norm, vec[2] / norm]


def feat_flex(args):
    """Flex 特征（插入 → 特征 → 弯曲）：把实体按三重轴做 弯曲/扭曲/锥削/伸展。

    注意：建成后的 Bending 特征没有 GetDefinition/专用数据对象，D1/D2 不能驱动几何；
    统一编辑入口 feat_edit 会明确返回 EDIT_NOT_SUPPORTED + 删除重建指引。
    改参数请删除原特征后用本 op 按新定义重建。

    args:
      type        bend（默认）/ twist / taper / stretch
      angle_deg   变形量（度，必填，必须非零；可负=反向）
      bend_axis   弯曲轴方向 [x,y,z]（面板红 X），默认 [1,0,0]
      twist_axis  扭转轴 / 修剪面法向 [x,y,z]（面板蓝 Z），默认 [0,0,1]
      pivot_mm    三重轴原点（绝对坐标 mm），省略 = 包围盒中心
      left_trim_mm / right_trim_mm
                  两修剪面到三重轴原点的距离（正数，沿 twist_axis 两侧，mm），
                  省略 = 自动取包围盒相对 pivot 在 twist_axis 上的精确投影极值（两侧各取各的，整件参与）
      hard_edges  粗硬边线，默认 True
      body_indices 要变形的实体索引列表（0 起，对应 GetBodies2 顺序）；默认 [0]
      all_bodies   true = 选中全部实体一起变形（等价 body_indices=[0..n-1]）
      doc         目标文档

    多实体（2026-12-31 FloW 扭转轴）：默认仍只作用 bodies[0] 保持旧行为；
    传 all_bodies=true 或 body_indices=[0,1,...] 时把所有选中实体一起选入同一个
    Flex 特征，一次扭曲成型，回包 affectedBodies / multiBody 如实标明。
    """
    doc = _target_doc(_sw(args), args)
    kind = str(args.get("type") or "bend").strip().lower()
    if kind not in _FLEX_TYPES:
        raise sw_com.SwError("BAD_REQUEST：type 只认 %s（收到 %r）" % ("/".join(_FLEX_TYPES), kind))
    if args.get("angle_deg") is None:
        raise sw_com.SwError("BAD_REQUEST：缺 angle_deg（度）")
    try:
        angle_deg = float(args.get("angle_deg"))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：angle_deg 必须是数字") from exc
    if abs(angle_deg) < 1e-9:
        raise sw_com.SwError("BAD_REQUEST：angle_deg 不能为 0（SW 不会建特征）")

    rot = _vec3_unit(_vec3_arg(args.get("bend_axis"), (1.0, 0.0, 0.0), "bend_axis"), "bend_axis")
    tan = _vec3_unit(_vec3_arg(args.get("twist_axis"), (0.0, 0.0, 1.0), "twist_axis"), "twist_axis")
    if abs(sum(rot[i] * tan[i] for i in range(3))) > 0.999:
        raise sw_com.SwError("BAD_REQUEST：bend_axis 与 twist_axis 不能平行（要正交，第三轴 = cross）")
    rad = _vec3_unit([
        rot[1] * tan[2] - rot[2] * tan[1],
        rot[2] * tan[0] - rot[0] * tan[2],
        rot[0] * tan[1] - rot[1] * tan[0],
    ], "rad（bend_axis × twist_axis）")

    before_snap = _geom_snapshot(doc)
    box = before_snap.get("bbox") or {}
    bmin, bmax = box.get("min_mm"), box.get("max_mm")
    if not bmin or not bmax:
        raise sw_com.SwError("NO_BODY：没有实体或量不到包围盒，Flex 无从下手")

    if args.get("pivot_mm") is None:
        pivot = [(bmin[i] + bmax[i]) / 2.0 for i in range(3)]
    else:
        pivot = _vec3_arg(args.get("pivot_mm"), None, "pivot_mm")

    bodies = sw_com._value(doc, "GetBodies2", 0, True) or []
    if not bodies:
        raise sw_com.SwError("NO_BODY：活动文档没有实体体（GetBodies2 为空）")
    body_count = len(bodies)
    raw_indices = args.get("body_indices")
    all_bodies = bool(args.get("all_bodies", args.get("all", False)))
    if all_bodies and raw_indices not in (None, "", []):
        raise sw_com.SwError("BAD_REQUEST：all_bodies=true 与 body_indices 二选一，不要同时传")
    if all_bodies:
        selected_indices = list(range(body_count))
    elif raw_indices not in (None, "", []):
        if isinstance(raw_indices, (int, str)):
            raw_indices = [raw_indices]
        try:
            selected_indices = []
            for value in raw_indices:
                idx = int(value)
                if idx < 0 or idx >= body_count:
                    raise IndexError(idx)
                if idx not in selected_indices:
                    selected_indices.append(idx)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "BAD_REQUEST：body_indices 必须是 0..%d 的整数索引列表（收到 %r）"
                % (body_count - 1, args.get("body_indices"))) from exc
        if not selected_indices:
            raise sw_com.SwError("BAD_REQUEST：body_indices 不能为空")
    else:
        selected_indices = [0]

    # 自动修剪值 = 选中实体沿 twist_axis 两侧到 pivot 的**精确**距离（mm）。
    # 优先用 IBody2.GetExtremePoint(±tan) 取真实极值点（返回米，精度 1e-15）；
    # GetPartBox 的包围盒会虚胖 ~0.0002mm（扭曲后 1000 → 1000.0002），拿它算 trim 会偏。
    # 实测 bend 360° 对修剪面位置极敏感：trim=500 正常（V 405453.66，bbox 363.12×80.85×383.03
    # = 模板值）；bbox 派生的 500.0001 也能出体积但 bbox 变成 363.63×81.81×383.68；
    # 499.9999 / 500.001 → 质量属性全 0 的坏壳（面还在、面积 172241）；500.01 → 0；499.5 → 404628.7。
    # 所以自动值必须精确落在实体端面上，不内收也不外扩。
    neg_mm = pos_mm = None
    try:
        seq = []
        for s in (-1.0, 1.0):
            best_proj = None
            for body_idx in selected_indices:
                res = bodies[body_idx].GetExtremePoint(s * tan[0], s * tan[1], s * tan[2])
                if not res or not res[0]:
                    raise ValueError("body[%d].GetExtremePoint 返回 %r" % (body_idx, res))
                proj = (
                    (res[1] - pivot[0] * MM) * tan[0]
                    + (res[2] - pivot[1] * MM) * tan[1]
                    + (res[3] - pivot[2] * MM) * tan[2]
                )
                if best_proj is None or (s < 0 and proj < best_proj) or (s > 0 and proj > best_proj):
                    best_proj = proj
            seq.append(best_proj)
        # seq 是米；MM = mm→m（0.001），反向换算要 /MM
        neg_mm, pos_mm = -seq[0] / MM, seq[1] / MM
    except Exception:  # noqa: BLE001
        neg_mm = pos_mm = None
    if neg_mm is None or pos_mm is None:
        # 兜底：GetExtremePoint 不可用时退回包围盒 8 角点投影极值（略虚胖，bend 可能出坏壳，回包会带 warning）
        proj = []
        for cx in (bmin[0], bmax[0]):
            for cy in (bmin[1], bmax[1]):
                for cz in (bmin[2], bmax[2]):
                    proj.append(
                        (cx - pivot[0]) * tan[0] + (cy - pivot[1]) * tan[1] + (cz - pivot[2]) * tan[2]
                    )
        neg_mm = -min(proj)
        pos_mm = max(proj)
    if neg_mm <= 1e-6 or pos_mm <= 1e-6:
        raise sw_com.SwError(
            "BAD_REQUEST：pivot 落在实体边界上或实体全在一侧，自动修剪距离无效；"
            "请给 pivot_mm（实体中间）或显式传 left_trim_mm / right_trim_mm")
    left_mm = float(args.get("left_trim_mm")) if args.get("left_trim_mm") is not None else neg_mm
    right_mm = float(args.get("right_trim_mm")) if args.get("right_trim_mm") is not None else pos_mm
    if left_mm <= 0 or right_mm <= 0:
        raise sw_com.SwError(
            "BAD_REQUEST：left_trim_mm / right_trim_mm 必须是正数（修剪面到三重轴原点的距离，毫米；"
            "传 0 或负数 SW 直接返回 None）")

    feature_before = _feature_count(doc)
    _clear_selection(doc)
    failed_index = None
    for order, body_idx in enumerate(selected_indices):
        try:
            selected = bool(bodies[body_idx].Select(order > 0, 1))
        except Exception:  # noqa: BLE001
            selected = False
        if not selected:
            failed_index = body_idx
            break
    if failed_index is not None:
        _clear_selection(doc)
        raise sw_com.SwError(
            "SELECT_FAILED：选不中实体 body[%d]（body.Select(appended, 1) 返回 False；"
            "请求索引 %s）" % (failed_index, selected_indices))

    angle_rad = math.radians(angle_deg)
    try:
        feat = sw_com._value(
            doc.FeatureManager, "InsertFlexFeature",
            rot[0], rot[1], rot[2], tan[0], tan[1], tan[2], rad[0], rad[1], rad[2],
            angle_rad,
            pivot[0] * MM, pivot[1] * MM, pivot[2] * MM,
            _FLEX_TYPES[kind],
            left_mm * MM, right_mm * MM,
            bool(args.get("hard_edges", True)),
        )
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("FLEX_FAILED：InsertFlexFeature 抛异常（%s）" % exc) from exc
    _clear_selection(doc)
    try:
        doc.ForceRebuild3(False)
    except Exception:  # noqa: BLE001
        pass

    feature_after = _feature_count(doc)
    name, ftype = _last_feature_info(doc)
    snap = _geom_snapshot(doc)
    grew = (feature_before is not None and feature_after is not None
            and feature_after > feature_before)
    if feat is None or (not grew and ftype != "Bending"):
        raise sw_com.SwError(
            "FLEX_FAILED：InsertFlexFeature 没建出特征（返回 %s，特征树 %s → %s，最后特征 %s/%s）。"
            "多半是修剪距离落到同一侧/为 0，或者两个轴算出来退化"
            % ("None" if feat is None else "对象", feature_before, feature_after, name, ftype))

    after_vol = snap.get("volume_mm3")
    before_vol = before_snap.get("volume_mm3")
    warning = None
    if before_vol and (not after_vol or after_vol <= 0):
        warning = ("变形后质量属性为 0（实体面还在但质量属性算不出来，多半是修剪面没落在实体端面、"
                   "变形后自交成坏壳）——请核对 left_trim_mm / right_trim_mm 与 pivot_mm")
    after_box = (snap.get("bbox") or {}).get("size_mm")
    return {
        "ok": True,
        "op": "flex",
        "flexType": kind,
        "flexLabel": _FLEX_LABEL[kind],
        "feature": name,
        "featureType": ftype,
        "angleDeg": angle_deg,
        "axes": {"bend": [round(c, 6) for c in rot],
                 "twist": [round(c, 6) for c in tan],
                 "third": [round(c, 6) for c in rad]},
        "pivotMm": [round(c, 4) for c in pivot],
        "trimMm": {"left": round(left_mm, 4), "right": round(right_mm, 4)},
        "hardEdges": bool(args.get("hard_edges", True)),
        "affectedBodies": selected_indices,
        "bodyCount": body_count,
        "multiBody": len(selected_indices) > 1,
        "featureCountBefore": feature_before,
        "featureCountAfter": feature_after,
        "volumeBeforeMm3": before_vol,
        "volumeMm3": after_vol,
        "bboxBeforeMm": box.get("size_mm"),
        "bboxAfterMm": after_box,
        "warning": warning,
        "message": "Flex %s %.4g° 已生成：%s（%s）%s" % (
            _FLEX_LABEL[kind], angle_deg, name or "?", ftype or "?",
            ("；⚠ " + warning) if warning else ""),
    }
    # 2027-01-01 已进行优化 fp=a53fe5ac


# ------------------------------------------------------------ 操作：实体变换（移动 / 复制实体）

_MOVE_BODY_ACTIONS = ("move", "copy")
_MOVE_BODY_MAX_COPIES = 100


def _axis_angle_to_sw_rotation(axis, angle_rad):
    """把「任意轴 + 右手角」换成 InsertMoveCopyBody2 的 (RotAngleX, RotAngleY, RotAngleZ)。

    SW2024 实机探针（2026-12-23，测试_实体变换_01.SLDPRT）确认：
      * 该 API 参数名虽叫 RotAngleX/Y/Z，实际依次是绕 +Z / +Y / +X 的右手旋转；
      * 合成顺序 R = Rx(c) * Ry(b) * Rz(a)（先 a、再 b、最后 c）；
      * 角度单位弧度，旋转中心 RotPointX/Y/Z 单位米。
    把任意轴角先转成 Rodrigues 矩阵，再按 R = Rx(c) Ry(b) Rz(a) 分解回欧拉角。
    """
    x, y, z = axis
    ca = math.cos(angle_rad)
    sa = math.sin(angle_rad)
    omc = 1.0 - ca
    r00 = ca + x * x * omc
    r01 = x * y * omc - z * sa
    r02 = x * z * omc + y * sa
    r10 = y * x * omc + z * sa
    r11 = ca + y * y * omc
    r12 = y * z * omc - x * sa
    r20 = z * x * omc - y * sa
    r21 = z * y * omc + x * sa
    r22 = ca + z * z * omc

    b = math.asin(max(-1.0, min(1.0, r02)))
    cb = math.cos(b)
    if abs(cb) > 1e-9:
        a = math.atan2(-r01, r00)
        c = math.atan2(-r12, r22)
    else:
        # 万向锁（sin b = ±1）：令 c=0，由 r10/r11 回收 a。
        a = math.atan2(r10, r11)
        c = 0.0
    return a, b, c


def _parse_move_body_request(args, body_count):
    """校验并归一化 feat_move_body 参数（纯逻辑，离线回归可直接调用）。"""
    if body_count <= 0:
        raise sw_com.SwError("NO_BODY：活动文档没有实体体（GetBodies2 为空）")

    action = str(args.get("action") or "move").strip().lower()
    if action not in _MOVE_BODY_ACTIONS:
        raise sw_com.SwError("BAD_REQUEST：action 只认 move / copy（收到 %r）" % action)

    raw_copies = args.get("copies")
    if raw_copies is None:
        copies = 1
    else:
        if isinstance(raw_copies, bool) or not isinstance(raw_copies, (int, float)):
            raise sw_com.SwError("BAD_REQUEST：copies 必须是 1–%d 的整数" % _MOVE_BODY_MAX_COPIES)
        if float(raw_copies) != int(raw_copies):
            raise sw_com.SwError("BAD_REQUEST：copies 必须是整数（收到 %r）" % raw_copies)
        copies = int(raw_copies)
    if action == "copy":
        if copies < 1 or copies > _MOVE_BODY_MAX_COPIES:
            raise sw_com.SwError(
                "BAD_REQUEST：action=copy 时 copies 必须在 1–%d 之间（收到 %r）"
                % (_MOVE_BODY_MAX_COPIES, raw_copies))
    elif copies != 1:
        raise sw_com.SwError("BAD_REQUEST：只有 action=copy 才能把 copies 设为 %d；move 请用 copies=1" % copies)

    raw_indices = args.get("body_indices")
    if raw_indices is None:
        indices = list(range(body_count))
    else:
        if not isinstance(raw_indices, (list, tuple)) or not raw_indices:
            raise sw_com.SwError("BAD_REQUEST：body_indices 必须是非空数组（1 起编号）")
        indices = []
        for item in raw_indices:
            if isinstance(item, bool) or not isinstance(item, int):
                raise sw_com.SwError("BAD_REQUEST：body_indices 只能放整数（收到 %r）" % (item,))
            if item < 1 or item > body_count:
                raise sw_com.SwError(
                    "BAD_REQUEST：body_indices 越界（收到 %d，当前实体数 %d）" % (item, body_count))
            if item - 1 not in indices:
                indices.append(item - 1)

    translate_raw = args.get("translate_mm")
    angle_raw = args.get("angle_deg")
    axis_raw = args.get("axis")
    pivot_raw = args.get("pivot_mm")

    if translate_raw is not None and angle_raw is not None:
        raise sw_com.SwError(
            "BAD_REQUEST：SW 的移动/复制实体特征单次只能平移或旋转，不能同时给 "
            "translate_mm 和 angle_deg；请分两次调用")
    if translate_raw is None and angle_raw is None:
        if axis_raw is not None or pivot_raw is not None:
            raise sw_com.SwError("BAD_REQUEST：给了 axis / pivot_mm 但没给 angle_deg（旋转角度必填）")
        raise sw_com.SwError("BAD_REQUEST：二者必填其一：translate_mm（平移向量 mm）或 angle_deg（旋转角度度）")

    if translate_raw is not None:
        vec = _vec3_arg(translate_raw, None, "translate_mm")
        if math.sqrt(vec[0] ** 2 + vec[1] ** 2 + vec[2] ** 2) < 1e-9:
            raise sw_com.SwError("BAD_REQUEST：translate_mm 不能是零向量")
        return {
            "action": action,
            "copies": copies,
            "body_indices": indices,
            "mode": "translate",
            "translate_mm": vec,
            "rotation": None,
        }

    try:
        if isinstance(angle_raw, bool):
            raise ValueError("bool")
        angle_deg = float(angle_raw)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：angle_deg 必须是数字") from exc
    if abs(angle_deg) < 1e-9:
        raise sw_com.SwError("BAD_REQUEST：angle_deg 不能为 0")
    axis = _vec3_unit(_vec3_arg(axis_raw, (0.0, 0.0, 1.0), "axis"), "axis")
    pivot = _vec3_arg(pivot_raw, None, "pivot_mm") if pivot_raw is not None else None
    return {
        "action": action,
        "copies": copies,
        "body_indices": indices,
        "mode": "rotate",
        "translate_mm": None,
        "rotation": {"axis": axis, "angle_deg": angle_deg, "pivot_mm": pivot},
    }


def _bodies_bbox_center_mm(bodies):
    """所选实体并集包围盒中心（mm）；GetBodyBox 返回米。读不到返回 None。"""
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for body in bodies:
        try:
            raw = sw_com._value(body, "GetBodyBox")
            vals = [float(v) for v in raw] if raw is not None else []
        except Exception:  # noqa: BLE001
            vals = []
        if len(vals) < 6:
            return None
        for i in range(3):
            lo[i] = min(lo[i], vals[i] / MM)
            hi[i] = max(hi[i], vals[i + 3] / MM)
    return [(lo[i] + hi[i]) / 2.0 for i in range(3)]


def _move_body_pose_readback(before_snap, after_snap, spec, is_copy,
                             selected_count, body_count):
    """T30：单实体/全体移动后，用几何中心回读核对刚体位移是否与请求一致。"""
    if is_copy or selected_count != body_count:
        return None
    cb = before_snap.get("center_mm")
    ca = after_snap.get("center_mm")
    if not (isinstance(cb, (list, tuple)) and isinstance(ca, (list, tuple))
            and len(cb) >= 3 and len(ca) >= 3):
        return None
    actual = [float(ca[i]) - float(cb[i]) for i in range(3)]
    if spec["mode"] == "translate":
        requested = [float(v) for v in spec["translate_mm"]]
        expected = requested
        req = {"type": "translate", "translationMm": [round(v, 6) for v in requested]}
    else:
        rot = spec["rotation"]
        pivot = [float(v) for v in rot["pivot_mm"]]
        rel = [float(cb[i]) - pivot[i] for i in range(3)]
        rotated = spatial.rotate_vector(rel, rot["axis"], rot["angle_deg"])
        expected = [rotated[i] - rel[i] for i in range(3)]
        req = {
            "type": "rotate",
            "axis": [round(float(v), 6) for v in rot["axis"]],
            "angleDeg": float(rot["angle_deg"]),
            "pivotMm": [round(v, 4) for v in pivot],
        }
    err = [actual[i] - expected[i] for i in range(3)]
    max_err = max(abs(v) for v in err)
    tol_mm = 0.05
    return {
        "schema": spatial.SCHEMA,
        "kind": "rigid_body_delta",
        "request": req,
        "readback": {
            "centerBeforeMm": [round(float(v), 4) for v in cb[:3]],
            "centerAfterMm": [round(float(v), 4) for v in ca[:3]],
            "actualCenterDeltaMm": [round(v, 4) for v in actual],
            "expectedCenterDeltaMm": [round(v, 4) for v in expected],
            "maxErrorMm": round(max_err, 4),
            "toleranceMm": tol_mm,
        },
        "verified": bool(max_err <= tol_mm),
    }


def feat_move_body(args):
    """移动/复制实体（零件级实体变换，对应 SW「移动/复制实体」特征）。

    args:
      body_indices  要变换的实体编号（1 起，按 GetBodies2 顺序），省略=全部实体
      action        move（默认，移动）/ copy（复制，保留原实体）
      copies        action=copy 时新增的副本数（1–100，默认 1）；
                    每份副本按同一变换的整数倍累积偏移/旋转
      translate_mm  [dx,dy,dz] 平移向量（mm），与 angle_deg 二选一（SW 单特征不能同时平移+旋转）
      angle_deg     绕 axis 的右手旋转角（度，可负），与 translate_mm 二选一
      axis          旋转轴方向 [x,y,z]，默认 [0,0,1]
      pivot_mm      旋转中心 [x,y,z]（mm），省略=所选实体包围盒中心
      doc           目标文档（必填，文档守卫）
    """
    doc = _target_doc(_sw(args), args)
    bodies = sw_com._value(doc, "GetBodies2", 0, True) or []
    bodies = list(bodies)
    if not bodies:
        raise sw_com.SwError("NO_BODY：活动文档没有实体体（GetBodies2 为空）")

    spec = _parse_move_body_request(args, len(bodies))
    selected_bodies = [bodies[i] for i in spec["body_indices"]]
    pivot = None
    if spec["mode"] == "rotate":
        pivot = spec["rotation"]["pivot_mm"]
        if pivot is None:
            pivot = _bodies_bbox_center_mm(selected_bodies)
            if pivot is None:
                raise sw_com.SwError("NO_BODY_BOX：读不到所选实体包围盒，请显式给 pivot_mm")
        spec["rotation"]["pivot_mm"] = pivot

    before_snap = _geom_snapshot(doc)
    feature_before = _feature_count(doc)
    body_before = len(bodies)

    _clear_selection(doc)
    for n, body in enumerate(selected_bodies):
        try:
            ok = bool(body.Select(n > 0, 1))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            _clear_selection(doc)
            raise sw_com.SwError(
                "SELECT_FAILED：选不中第 %d 个实体（body.Select 返回 False）"
                % (spec["body_indices"][n] + 1))
    try:
        selected_count = int(sw_com._value(doc.SelectionManager, "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        selected_count = len(selected_bodies)
    if selected_count != len(selected_bodies):
        _clear_selection(doc)
        raise sw_com.SwError(
            "SELECT_FAILED：要求选 %d 个实体，选择集实际 %d 个"
            % (len(selected_bodies), selected_count))

    is_copy = spec["action"] == "copy"
    num_copies = spec["copies"] if is_copy else 1
    try:
        if spec["mode"] == "translate":
            dx, dy, dz = [v * MM for v in spec["translate_mm"]]
            feat = sw_com._value(
                doc.FeatureManager, "InsertMoveCopyBody2",
                dx, dy, dz, 0.0,
                0.0, 0.0, 0.0,
                0.0, 0.0, 0.0,
                is_copy, num_copies,
            )
        else:
            axis = spec["rotation"]["axis"]
            a, b, c = _axis_angle_to_sw_rotation(axis, math.radians(spec["rotation"]["angle_deg"]))
            px, py, pz = [v * MM for v in pivot]
            feat = sw_com._value(
                doc.FeatureManager, "InsertMoveCopyBody2",
                0.0, 0.0, 0.0, 0.0,
                px, py, pz,
                a, b, c,
                is_copy, num_copies,
            )
    except Exception as exc:  # noqa: BLE001
        _clear_selection(doc)
        raise sw_com.SwError("MOVE_BODY_FAILED：InsertMoveCopyBody2 调用失败（%s）" % exc) from exc
    _clear_selection(doc)
    try:
        doc.ForceRebuild3(False)
    except Exception:  # noqa: BLE001
        pass

    feature_after = _feature_count(doc)
    name, ftype = _last_feature_info(doc)
    if feat is not None:
        try:
            name = str(sw_com._value(feat, "Name")) or name
        except Exception:  # noqa: BLE001
            pass
    after_bodies = list(sw_com._value(doc, "GetBodies2", 0, True) or [])
    body_after = len(after_bodies)
    expected_bodies = body_before + (len(selected_bodies) * num_copies if is_copy else 0)
    grew = (feature_before is not None and feature_after is not None
            and feature_after > feature_before)
    if feat is None or (not grew and ftype != "MoveCopyBody"):
        raise sw_com.SwError(
            "MOVE_BODY_FAILED：InsertMoveCopyBody2 没建出特征（返回 %s，特征树 %s → %s，"
            "最后特征 %s/%s，实体数 %d → %d）"
            % ("None" if feat is None else "对象", feature_before, feature_after,
               name or "空", ftype or "?", body_before, body_after))
    if body_after != expected_bodies:
        raise sw_com.SwError(
            "MOVE_BODY_FAILED：实体数不符（操作前 %d，期望 %d，实际 %d；"
            "action=%s copies=%d 选中 %d 个；特征 %s/%s）"
            % (body_before, expected_bodies, body_after, spec["action"], num_copies,
               len(selected_bodies), name or "?", ftype or "?"))

    after_snap = _geom_snapshot(doc)
    before_vol = before_snap.get("volume_mm3")
    after_vol = after_snap.get("volume_mm3")
    warning = None
    if not is_copy and spec["mode"] == "translate" and before_vol and after_vol is not None:
        if after_vol <= 0 or abs(after_vol - before_vol) / max(abs(before_vol), 1e-9) > 0.005:
            warning = "平移后体积变化超过 0.5%，请核对是否只选中了预期实体"
    if not is_copy and spec["mode"] == "rotate" and before_vol and after_vol is not None:
        if after_vol <= 0 or abs(after_vol - before_vol) / max(abs(before_vol), 1e-9) > 0.005:
            warning = "旋转后体积变化超过 0.5%，请核对旋转结果"
    if is_copy and before_vol and after_vol is not None and after_vol <= before_vol:
        warning = "复制后总体积没有增加，请核对实体数/质量属性"

    spatial_report = _move_body_pose_readback(
        before_snap, after_snap, spec, is_copy,
        len(selected_bodies), body_before)
    if spatial_report is not None and not spatial_report["verified"]:
        pose_warning = (
            "刚体位移回读偏差 %.3f mm（容差 %.2f mm），请核对移动/旋转是否生效"
            % (spatial_report["readback"]["maxErrorMm"],
               spatial_report["readback"]["toleranceMm"]))
        warning = (warning + "；" + pose_warning) if warning else pose_warning
    bbox_before = (before_snap.get("bbox") or {}).get("size_mm")
    bbox_after = (after_snap.get("bbox") or {}).get("size_mm")
    out = {
        "ok": True,
        "op": "move_body",
        "action": spec["action"],
        "mode": spec["mode"],
        "feature": name,
        "featureType": ftype,
        "bodyIndices": [i + 1 for i in spec["body_indices"]],
        "bodyCountBefore": body_before,
        "bodyCountAfter": body_after,
        "copies": num_copies if is_copy else 0,
        "featureCountBefore": feature_before,
        "featureCountAfter": feature_after,
        "volumeBeforeMm3": before_vol,
        "volumeMm3": after_vol,
        "centerBeforeMm": before_snap.get("center_mm"),
        "centerAfterMm": after_snap.get("center_mm"),
        "bboxBeforeMm": bbox_before,
        "bboxAfterMm": bbox_after,
        "spatial": spatial_report,
        "warning": warning,
    }
    if spec["mode"] == "translate":
        out["translationMm"] = [round(v, 6) for v in spec["translate_mm"]]
        msg = "复制实体（平移）完成：平移 [%s] mm" if is_copy else "实体移动完成：平移 [%s] mm"
        msg = msg % ", ".join("%.4g" % v for v in spec["translate_mm"])
    else:
        rot = spec["rotation"]
        out["rotation"] = {
            "axis": [round(v, 6) for v in rot["axis"]],
            "angleDeg": rot["angle_deg"],
            "pivotMm": [round(v, 4) for v in rot["pivot_mm"]],
        }
        msg = ("复制实体（旋转）完成：绕 [%s] 右手旋转 %.4g°（中心 %s mm）" if is_copy
               else "实体旋转完成：绕 [%s] 右手旋转 %.4g°（中心 %s mm）")
        msg = msg % (
            ", ".join("%.4g" % v for v in rot["axis"]),
            rot["angle_deg"],
            ", ".join("%.4g" % v for v in rot["pivot_mm"]))
    if is_copy:
        msg += "，生成 %d 份副本，实体数 %d → %d" % (num_copies, body_before, body_after)
    msg += "（特征 %s/%s）" % (name or "?", ftype or "?")
    out["message"] = msg
    if warning:
        out["message"] += "；⚠ " + warning
    return out
    # 2027-01-01 已进行优化 fp=b9165f4a


# ------------------------------------------------------------ 操作：删特征 / 删实体

_DELETE_BODY_KEYS = ("bodies", "body", "body_indices", "body_names")


def _solid_body_objects(doc):
    bodies = list(sw_com._value(doc, "GetBodies2", 0, True) or [])
    names = []
    for idx, body in enumerate(bodies, 1):
        try:
            name = str(sw_com._value(body, "Name") or "").strip()
        except Exception:  # noqa: BLE001
            name = ""
        names.append(name or ("Body%d" % idx))
    return bodies, names


def _parse_delete_body_request(args, available_names):
    """解析 feat_delete 的实体选择参数（纯函数，供离线回归）。

    支持 `body_indices`（1 基编号）与 `bodies` / `body_names` / `body`（实体 Name 精确匹配；
    `bodies`/`body` 兼容整数编号）。返回 1 基编号/名称/缺失名称；不碰 COM。
    """
    args = args or {}
    raw_indices = []
    raw_names = []

    def _as_list(value, key):
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            return list(value)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            return [value]
        raise sw_com.SwError("BAD_REQUEST：%s 必须是数组或单个值（收到 %r）" % (key, value))

    for item in _as_list(args.get("body_indices"), "body_indices"):
        if isinstance(item, bool) or not isinstance(item, int):
            raise sw_com.SwError("BAD_REQUEST：body_indices 只接受 1 基整数（收到 %r）" % (item,))
        raw_indices.append(item)
    for key in ("bodies", "body"):
        if key not in args:
            continue
        for item in _as_list(args.get(key), key):
            if isinstance(item, bool):
                raise sw_com.SwError("BAD_REQUEST：%s 不接受布尔值" % key)
            if isinstance(item, int):
                raw_indices.append(item)
            elif isinstance(item, str) and item.strip():
                raw_names.append(item.strip())
            else:
                raise sw_com.SwError("BAD_REQUEST：%s 元素只能是实体名或 1 基编号（收到 %r）" % (key, item))
    for item in _as_list(args.get("body_names"), "body_names"):
        if not isinstance(item, str) or not item.strip():
            raise sw_com.SwError("BAD_REQUEST：body_names 只接受非空字符串（收到 %r）" % (item,))
        raw_names.append(item.strip())

    if not raw_indices and not raw_names:
        raise sw_com.SwError("BAD_REQUEST：bodies/body_indices/body_names/body 不能为空")

    count = len(available_names)
    indices = []
    for num in raw_indices:
        if num < 1 or num > count:
            raise sw_com.SwError(
                "BAD_REQUEST：实体编号 %d 越界（当前 %d 个实体：%s）"
                % (num, count, "、".join("%d=%s" % (i, available_names[i - 1]) for i in range(1, count + 1)) or "无"))
        if (num - 1) not in indices:
            indices.append(num - 1)

    missing_names = []
    for name in raw_names:
        if name in available_names:
            idx = available_names.index(name)
            if idx not in indices:
                indices.append(idx)
        elif name not in missing_names:
            missing_names.append(name)

    return {
        "mode": "bodies",
        "indices": indices,
        "present_names": [available_names[i] for i in indices],
        "missing_names": missing_names,
        "available_names": list(available_names),
    }


def _select_body_for_delete(body, append):
    """选中实体（供 InsertDeleteBody2 使用），优先已验证的 Select2。"""
    try:
        if bool(body.Select2(bool(append), _null_dispatch())):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        if bool(body.Select2(bool(append), None)):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        return bool(body.Select(bool(append), 0))
    except Exception:  # noqa: BLE001
        return False


def _delete_bodies(doc, args):
    bodies, names = _solid_body_objects(doc)
    if not bodies:
        raise sw_com.SwError("NOT_FOUND：当前文档没有实体（GetBodies2 返回空）")
    spec = _parse_delete_body_request(args, names)
    if not spec["indices"]:
        raise sw_com.SwError(
            "NOT_FOUND：实体里一个都没找到（%s）。先用 mass_properties/inspect 核对实体名，"
            "或用 1 基 body_indices（当前：%s）"
            % ("、".join(spec["missing_names"]), "、".join(
                "%d=%s" % (i, n) for i, n in enumerate(names, 1))))
    if len(spec["indices"]) >= len(bodies):
        raise sw_com.SwError(
            "ALL_BODIES_SELECTED：不能一次删除全部 %d 个实体（会留下空零件）。"
            "确认要清空请改删对应特征或重建文档" % len(bodies))

    if bool(args.get("dry_run")):
        return {
            "ok": True,
            "op": "delete",
            "mode": "bodies",
            "dryRun": True,
            "present": spec["present_names"],
            "presentBodies": spec["present_names"],
            "missing": spec["missing_names"],
            "missingBodies": spec["missing_names"],
            "bodyCount": len(bodies),
            "availableBodies": names,
            "message": "试运行：%d 个实体在、%d 个不存在，未删除任何东西"
                       % (len(spec["present_names"]), len(spec["missing_names"])),
        }

    before_count = _feature_count(doc)
    before_snap = _geom_snapshot(doc)
    body_before = len(bodies)
    selected = [bodies[i] for i in spec["indices"]]
    _clear_selection(doc)
    picked = []
    for n, idx in enumerate(spec["indices"]):
        body = bodies[idx]
        if not _select_body_for_delete(body, append=(n > 0)):
            _clear_selection(doc)
            raise sw_com.SwError(
                "SELECT_FAILED：实体 %d（%s）没选中，停止删除" % (idx + 1, names[idx]))
        picked.append(names[idx])

    selected_count = None
    try:
        selected_count = int(doc.SelectionManager.GetSelectedObjectCount2(-1))
    except Exception:  # noqa: BLE001
        selected_count = len(picked)
    if selected_count != len(picked):
        _clear_selection(doc)
        raise sw_com.SwError(
            "SELECT_FAILED：选择集数量不符（期望 %d 个实体，实际 %s）；停止删除"
            % (len(picked), selected_count))

    try:
        feat = sw_com._value(doc.FeatureManager, "InsertDeleteBody2", False)
    except Exception as exc:  # noqa: BLE001
        _clear_selection(doc)
        raise sw_com.SwError("DELETE_BODY_FAILED：InsertDeleteBody2 调用失败（%s）" % exc) from exc
    finally:
        _clear_selection(doc)
    if feat is None:
        raise sw_com.SwError(
            "DELETE_BODY_FAILED：InsertDeleteBody2 返回空对象（选中 %d 个实体：%s）"
            % (len(picked), "、".join(picked)))
    try:
        doc.ForceRebuild3(False)
    except Exception:  # noqa: BLE001
        pass

    after_bodies, after_names = _solid_body_objects(doc)
    body_after = len(after_bodies)
    expected = body_before - len(picked)
    if body_after != expected:
        raise sw_com.SwError(
            "DELETE_BODY_FAILED：实体数不符（操作前 %d，删除 %d 个，期望 %d，实际 %d）"
            % (body_before, len(picked), expected, body_after))
    after_snap = _geom_snapshot(doc)
    feature_after = _feature_count(doc)
    try:
        feat_name = str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        feat_name = ""

    before_vol = before_snap.get("volume_mm3")
    after_vol = after_snap.get("volume_mm3")
    delta_vol = None
    if before_vol is not None and after_vol is not None:
        delta_vol = after_vol - before_vol
    out = {
        "ok": True,
        "op": "delete",
        "mode": "bodies",
        "removed": picked,
        "removedBodies": picked,
        "missing": spec["missing_names"],
        "missingBodies": spec["missing_names"],
        "bodyCountBefore": body_before,
        "bodyCountAfter": body_after,
        "bodyCountDelta": body_after - body_before,
        "bodyNamesAfter": after_names,
        "feature": feat_name,
        "featureCountBefore": before_count,
        "featureCountAfter": feature_after,
        "volumeBeforeMm3": before_vol,
        "volumeMm3": after_vol,
        "volumeDeltaMm3": delta_vol,
        "volumeBefore": before_vol,
        "volumeAfter": after_vol,
    }
    out["message"] = "已删 %d 个实体：%s；实体数 %d → %d（DeleteBody 特征 %s）" % (
        len(picked), "、".join(picked), body_before, body_after, feat_name or "?")
    if spec["missing_names"]:
        out["message"] += "；未找到：" + "、".join(spec["missing_names"])
    return out


_DELETE_SKETCH_TYPES = ("ProfileFeature", "3DProfileFeature")


def _delete_source_sketches(doc, feature_name: str) -> list[str]:
    """读某顶层特征的子特征链，收集它消耗的草图名（只读提示，不改树）。"""
    feat = _find_feature(doc, feature_name)
    if feat is None:
        return []
    try:
        if str(sw_com._value(feat, "GetTypeName2")) in _DELETE_SKETCH_TYPES:
            return []
    except Exception:  # noqa: BLE001
        pass
    names: list[str] = []
    try:
        sub = sw_com._value(feat, "GetFirstSubFeature")
    except Exception:  # noqa: BLE001
        sub = None
    guard = 0
    while sub is not None and guard < 80:
        guard += 1
        try:
            sub_type = str(sw_com._value(sub, "GetTypeName2"))
            sub_name = str(sw_com._value(sub, "Name"))
        except Exception:  # noqa: BLE001
            break
        if sub_type in _DELETE_SKETCH_TYPES and sub_name not in names:
            names.append(sub_name)
        try:
            sub = sw_com._value(sub, "GetNextSubFeature")
        except Exception:  # noqa: BLE001
            break
    return names


_DELETE_ORPHAN_KEYS = ("cleanup_orphans", "cleanup_orphan_sketches", "with_orphan_sketches")
_DELETE_BUDGET_DEFAULT_S = 90.0
_DELETE_BUDGET_MAX_S = 130.0
_DELETE_CLOCK = time.monotonic


def _delete_time_budget(args) -> float:
    raw = args.get("time_budget_s", args.get("time_budget"))
    if raw is None and ("budgetMs" in args or "budget_ms" in args):
        raw_ms = args.get("budgetMs", args.get("budget_ms"))
        if isinstance(raw_ms, bool):
            raise sw_com.SwError("BAD_REQUEST：budgetMs 必须是正数（毫秒），不能是布尔值")
        try:
            ms = float(raw_ms)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：budgetMs 必须是数字（毫秒），收到 %r" % (raw_ms,)) from exc
        if not math.isfinite(ms) or ms <= 0:
            raise sw_com.SwError("BAD_REQUEST：budgetMs 必须大于 0 毫秒（收到 %r）" % (raw_ms,))
        if ms > _DELETE_BUDGET_MAX_S * 1000.0:
            raise sw_com.SwError(
                "BAD_REQUEST：budgetMs=%.0f 超过安全上限 %.0f 毫秒（桥 op 总超时 180s，"
                "需留时间回读并回包）；请拆成多次调用或减小预算"
                % (ms, _DELETE_BUDGET_MAX_S * 1000.0))
        return ms / 1000.0
    if raw is None:
        return _DELETE_BUDGET_DEFAULT_S
    if isinstance(raw, bool):
        raise sw_com.SwError("BAD_REQUEST：time_budget_s 必须是正数（秒），不能是布尔值")
    try:
        val = float(raw)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：time_budget_s 必须是数字（秒），收到 %r" % (raw,)) from exc
    if not math.isfinite(val) or val <= 0:
        raise sw_com.SwError("BAD_REQUEST：time_budget_s 必须大于 0 秒（收到 %r）" % (raw,))
    if val > _DELETE_BUDGET_MAX_S:
        raise sw_com.SwError(
            "BAD_REQUEST：time_budget_s=%.1f 超过安全上限 %.0f 秒（桥 op 总超时 180s，"
            "需留时间回读并回包）；请拆成多次调用或减小预算"
            % (val, _DELETE_BUDGET_MAX_S))
    return val


def _delete_batch_size(args) -> int:
    raw = args.get("batch_size", args.get("batchSize", 1))
    if raw is None:
        return 1
    if isinstance(raw, bool):
        raise sw_com.SwError("BAD_REQUEST：batchSize 必须是整数 1 或 2（不能是布尔值）")
    try:
        val_f = float(raw)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：batchSize 必须是整数 1 或 2，收到 %r" % (raw,)) from exc
    if not math.isfinite(val_f) or val_f != int(val_f):
        raise sw_com.SwError("BAD_REQUEST：batchSize 必须是整数 1 或 2，收到 %r" % (raw,))
    val = int(val_f)
    if val not in (1, 2):
        raise sw_com.SwError(
            "BAD_REQUEST：batchSize 只支持 1 或 2（短批上限 2，避免单次 rollback 超时；收到 %r）" % (raw,))
    return val


def _delete_doc_label(doc) -> str:
    for name in ("GetTitle", "GetPathName"):
        try:
            val = sw_com._value(doc, name)
            if val:
                return str(val)
        except Exception:  # noqa: BLE001
            pass
    return "doc"


def _delete_unused_ref_summary(doc):
    try:
        import ops_aux
        return ops_aux._unused_reference_geometry(doc)
    except Exception:  # noqa: BLE001
        return None, []


def _sketch_bounds_orphans(doc):
    """只读返回当前孤儿草图名单；读不到返回 (None, 原因)。"""
    try:
        sb = sw_com.sketch_bounds(doc)
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, str(exc)[:160])
    if not isinstance(sb, dict) or not sb.get("readable"):
        return None, str((sb or {}).get("error") or "FeatureManager 不可读")
    return [str(n) for n in (sb.get("orphanSketches") or [])], None


def _delete_names_timed(doc, planned, *, time_budget_s: float, kind: str = "feature",
                        started_at: float | None = None, clock=None,
                        batch_size: int = 1) -> dict:
    """T53 短批删除：按 batch_size（1–2）调用 rollback，逐项状态回执与预算安全停止。

    - 默认 batch_size=1：每个目标单独 rollback([name])，逐项计时并核树；
    - batch_size=2：每 2 个一调用，仍按目标逐项回执（deleted/failed）；
    - 预算只在批边界检查；到点或 COM 异常时返回 pending + stoppedEarly/stopReason；
    - 每个回执带 status（deleted/failed）、code、message、skipReason，兼容旧 removed 字段。
    """
    clock = clock or _DELETE_CLOCK
    started = clock() if started_at is None else float(started_at)
    batch_size = max(1, int(batch_size or 1))
    results: list[dict] = []
    pending: list[str] = []
    stop_reason = None
    idx = 0
    total_planned = len(planned)
    while idx < total_planned:
        elapsed_total = clock() - started
        if elapsed_total >= time_budget_s:
            pending = list(planned[idx:])
            stop_reason = "time_budget"
            break
        chunk = list(planned[idx:idx + batch_size])
        active: list[str] = []
        for name in chunk:
            if _find_feature(doc, name) is None:
                # 典型：父特征先删时级联带走了源草图；按已删除回执但注明级联。
                results.append({
                    "name": name, "kind": kind, "removed": True,
                    "status": "deleted", "code": None, "error": None,
                    "message": "已随父特征级联带走", "skipReason": None,
                    "elapsed": 0.0, "elapsedMs": 0.0, "removedByCascade": True,
                })
                continue
            active.append(name)
        if active:
            t0 = clock()
            err = None
            raw_removed = []
            exc = None
            try:
                raw_removed = sw_com.rollback(doc, active) or []
            except Exception as e:  # noqa: BLE001
                exc = e
            dt = max(0.0, clock() - t0)
            for name in active:
                gone = _find_feature(doc, name) is None
                removed = bool(name in raw_removed or gone)
                if removed:
                    status = "deleted"
                    code = None
                    err = None
                    msg = None
                else:
                    status = "failed"
                    if exc is not None:
                        code = "COM_ERROR"
                        err = "%s: %s" % (type(exc).__name__, str(exc)[:300])
                    else:
                        code = "NOT_REMOVED"
                        err = "仍留在树里（被引用/压缩/选不中或删除未生效）"
                    msg = err
                results.append({
                    "name": name, "kind": kind, "removed": bool(removed),
                    "status": status, "code": code, "error": err,
                    "message": msg, "skipReason": None,
                    "elapsed": round(dt, 3), "elapsedMs": round(dt * 1000.0, 1),
                    "removedByCascade": False,
                })
            if exc is not None:
                pending = list(planned[idx + batch_size:])
                stop_reason = "error"
                break
        idx += len(chunk)
    total = max(0.0, clock() - started)
    return {
        "results": results,
        "pending": pending,
        "stoppedEarly": bool(stop_reason),
        "stopReason": stop_reason,
        "elapsedSec": round(total, 3),
        "elapsedMs": round(total * 1000.0, 1),
    }


def feat_delete(args):
    """删特征 / 删草图 / 删实体（孤儿草图、试错残留、建错件的清理口）。

    args:
      names        : 特征名 或 名字数组（按特征树里的 Name 精确匹配；与实体参数二选一）
      body_indices : 1 基实体编号数组（P10：走 DeleteBody 特征，历史可回退）
      bodies       : 实体名（或 1 基编号）数组/单值；body_names/body 为别名
      with_sketch  : True 时把待删特征的源草图一并删除（别名 include_source_sketch /
                     delete_source_sketch；默认 False）。删除顺序仍由 rollback 倒序保证：
                     先删父特征（可能级联带走草图），再清点仍残留的源草图。
      cleanup_orphans : True 时在删完特征后把当前孤儿草图一并删掉（别名
                     cleanup_orphan_sketches / with_orphan_sketches；默认 False）。
                     无论是否开启，回包都回读 orphanSketches 供确认是否清空。
      time_budget_s : 本次 op 的软预算（秒，默认 90，上限 130；默认留出总回读/扫描余量）。逐特征删并在每批
                     之间检查；到点安全停止并回 partial/completed/remaining/pending，不把子进程拖到超时被杀。
      budgetMs      : 软预算的毫秒别名（与 time_budget_s 二选一，上限 130000）
      batchSize     : 短批大小（1 或 2，默认 1；batch_size 为 snake_case 别名）。批间查预算，
                     每项仍给 deleted/failed/skipped/pending 逐项回执，并回稳定 batchId/targetDigest。
      rebind_doc    : 超时/绑定失配后先 status + inspect.treeHygiene 回读，确认同一文档再用 true 续跑剩余。
      dry_run      : True 只回读报告"在不在"与源草图提示，不删（默认 False）

    ── 为什么要有这个 op（2026-12-21，前端盖 v1 收尾时定的）
    桥此前没有对外删特征的口子，清理前端盖特征树里两张失败尝试留下的孤儿草图
    （草图17 / 草图19）只能另起一个 COM 进程直连 `sw_com.connect()` 调内部
    `rollback()`，**绕过了桥的全局串行锁**——万一这时桥里还有 op 在跑，就是两路
    同时操作同一个 SolidWorks 实例。包成 op 之后清理走正规队列。

    自证口径：
      1. 查询前一律先按 Name 精确定位；删除走 `sw_com.rollback()`，每步删完回读特征树；
         实体删除走 `FeatureManager.InsertDeleteBody2(False)`，删后回读实体数必须等于
         前值减选中数，且需要提交 DeleteBody 特征。
      2. 名字**一个都不存在**时也按 T53 幂等口径返回 ok：逐项 `skipped/alreadyMissing`
         + `missing[]`，不静默成功也不删除任何东西（便于超时后重发同一批核对结果）；
         `names` 参数缺失/非法仍抛 BAD_REQUEST。
      3. 存在却没删掉的（被引用、被压缩、选不中）单列在 `blocked`，不冒充 removed。
      4. 删前后回读特征数 / 体积 / 实体数，让调用方自己判断有没有连带删掉别的东西
         ——删父特征会连坐子特征，体积也会掉，这两个数字是唯一的证据。
    """
    args = args or {}
    body_mode = any(k in args for k in _DELETE_BODY_KEYS)
    if body_mode and (args.get("names") not in (None, "", []) or args.get("name") not in (None, "")):
        raise sw_com.SwError(
            "BAD_REQUEST：names（特征）与 bodies/body_indices/body_names/body（实体）不要混在同一次调用")
    doc = _target_doc(_sw(args), args)
    if body_mode:
        return _delete_bodies(doc, args)
    raw = args.get("names")
    if raw is None:
        raw = args.get("name")
    if isinstance(raw, str):
        names = [raw]
    elif isinstance(raw, (list, tuple)):
        names = list(raw)
    else:
        raise sw_com.SwError("BAD_REQUEST：names 必须是特征名或名字数组（收到 %r）" % (raw,))
    names = [str(n).strip() for n in names if str(n).strip()]
    if not names:
        raise sw_com.SwError("BAD_REQUEST：names 不能为空")
    if len(names) > 50:
        raise sw_com.SwError("BAD_REQUEST：一次最多删 50 个（收到 %d 个）" % len(names))
    time_budget_s = _delete_time_budget(args)
    batch_size = _delete_batch_size(args)
    doc_label = _delete_doc_label(doc)
    batch_payload = "\n".join(["del", doc_label, *names])
    batch_id = "del-%s" % hashlib.sha1(batch_payload.encode("utf-8")).hexdigest()[:12]
    target_digest = hashlib.sha1("\n".join(names).encode("utf-8")).hexdigest()[:12]
    target_summary = {"kind": "feature", "count": len(names), "targets": list(names)}
    cleanup_orphans = bool(
        args.get("cleanup_orphans") or args.get("cleanup_orphan_sketches")
        or args.get("with_orphan_sketches"))

    present, missing = [], []
    for name in names:
        (present if _find_feature(doc, name) is not None else missing).append(name)
    if not present:
        with_sketch_flag = bool(
            args.get("with_sketch") or args.get("include_source_sketch")
            or args.get("delete_source_sketch"))
        results_missing = []
        for name in names:
            results_missing.append({
                "name": name, "kind": "feature", "removed": False,
                "status": "skipped", "skipReason": "alreadyMissing",
                "code": "ALREADY_MISSING", "error": None,
                "message": "特征树里不存在（幂等跳过，未删除任何对象）",
                "elapsed": 0.0, "elapsedMs": 0.0, "removedByCascade": False,
            })
        orphan_now, orphan_err = _sketch_bounds_orphans(doc)
        unused_n, unused_names = _delete_unused_ref_summary(doc)
        completed_names: list[str] = []
        for nm in names:
            if nm not in completed_names:
                completed_names.append(nm)
        return {
            "ok": True,
            "op": "delete",
            "allMissing": True,
            "removed": [],
            "blocked": [],
            "missing": list(missing),
            "withSketch": with_sketch_flag,
            "cleanupOrphans": cleanup_orphans,
            "shortBatch": True,
            "batchSize": batch_size,
            "batchId": batch_id,
            "targetDigest": target_digest,
            "targetSummary": target_summary,
            "results": results_missing,
            "pending": [],
            "completed": completed_names,
            "completedCount": len(completed_names),
            "remaining": [],
            "remainingCount": 0,
            "stoppedEarly": False,
            "stopReason": None,
            "partial": False,
            "timeBudgetSec": time_budget_s,
            "timeBudgetMs": round(time_budget_s * 1000.0, 1),
            "elapsedSec": 0.0,
            "elapsedMs": 0.0,
            "sourceSketchHints": [],
            "sourceSketches": [],
            "removedSourceSketches": [],
            "sourceSketchesRemaining": [],
            "cascaded": [],
            "cascadedCount": 0,
            "orphanSketches": orphan_now,
            "orphanSketchCount": len(orphan_now) if orphan_now is not None else None,
            "orphanCount": len(orphan_now) if orphan_now is not None else None,
            "orphanSketchScanError": orphan_err,
            "unusedReferenceGeometry": unused_names,
            "unusedReferenceGeometryCount": unused_n,
            "featureCountBefore": None,
            "featureCountAfter": None,
            "featureCountDelta": 0,
            "message": "0 个在树里、%d 个不存在（幂等跳过，未删除任何东西）：%s"
                       % (len(missing), "、".join(names)),
        }

    with_sketch = bool(args.get("with_sketch") or args.get("include_source_sketch")
                       or args.get("delete_source_sketch"))
    source_hints = []
    source_names: list[str] = []
    for name in present:
        src = _delete_source_sketches(doc, name)
        source_hints.append({"feature": name, "sourceSketches": src})
        for s in src:
            if s not in source_names and s not in present:
                source_names.append(s)

    if bool(args.get("dry_run")):
        orphan_now, orphan_err = _sketch_bounds_orphans(doc)
        return {
            "ok": True,
            "op": "delete",
            "dryRun": True,
            "present": present,
            "missing": missing,
            "withSketch": with_sketch,
            "cleanupOrphans": cleanup_orphans,
            "shortBatch": True,
            "batchSize": batch_size,
            "batchId": batch_id,
            "targetDigest": target_digest,
            "targetSummary": target_summary,
            "completed": [],
            "completedCount": 0,
            "remaining": [],
            "remainingCount": 0,
            "partial": False,
            "sourceSketchHints": source_hints,
            "sourceSketches": source_names,
            "orphanSketches": orphan_now,
            "orphanSketchScanError": orphan_err,
            "orphanSketchCount": len(orphan_now) if orphan_now is not None else None,
            "orphanCount": len(orphan_now) if orphan_now is not None else None,
            "message": "试运行：%d 个在树里、%d 个不存在，未删除任何东西%s%s"
                       % (len(present), len(missing),
                          ("；检测到源草图 %s（with_sketch=true 会一并删）" % "、".join(source_names))
                          if source_names else "",
                          ("；当前孤儿草图 %d 张（cleanup_orphans=true 会在删后清理）" % len(orphan_now))
                          if orphan_now else ("；当前无孤儿草图" if orphan_now == [] else
                                              "；孤儿草图扫描失败：%s" % orphan_err)),
        }

    before_count = _feature_count(doc)
    before = _geom_snapshot(doc)
    tree_names_before = _feature_tree_names(doc)
    _clear_selection(doc)
    # 与旧 rollback 倒序口径一致：先删父特征（可能级联带走草图），再补删残留源草图。
    # 逐特征调用 rollback([name])，每项之间检查总时间预算。
    delete_seq = list(source_names) + list(present) if with_sketch else list(present)
    planned = list(reversed(delete_seq))
    started_at = _DELETE_CLOCK()
    phase1 = _delete_names_timed(
        doc, planned, time_budget_s=time_budget_s, kind="feature", started_at=started_at,
        batch_size=batch_size)
    results = list(phase1["results"])
    pending = list(phase1["pending"])
    stopped_early = bool(phase1["stoppedEarly"])
    stop_reason = phase1["stopReason"]
    _clear_selection(doc)

    # 删后孤儿草图：无论是否自动清理都回读；开启 cleanup_orphans 且还有预算时一并删。
    orphan_results: list[dict] = []
    orphans_before_cleanup, orphan_err = _sketch_bounds_orphans(doc)
    orphan_cleanup_skipped = None
    if cleanup_orphans:
        if stopped_early:
            orphan_cleanup_skipped = "stopped_early:%s" % (stop_reason or "unknown")
        elif not orphans_before_cleanup:
            orphan_cleanup_skipped = orphan_err or "no_orphans"
        else:
            remaining_budget = time_budget_s - max(0.0, _DELETE_CLOCK() - started_at)
            if remaining_budget <= 0:
                orphan_cleanup_skipped = "time_budget"
                stopped_early = True
                stop_reason = stop_reason or "time_budget"
            else:
                phase2 = _delete_names_timed(
                    doc, list(orphans_before_cleanup), time_budget_s=remaining_budget,
                    kind="orphanSketch", batch_size=batch_size)
                orphan_results = list(phase2["results"])
                results.extend(orphan_results)
                pending.extend(phase2["pending"])
                if phase2["stoppedEarly"]:
                    stopped_early = True
                    stop_reason = stop_reason or phase2["stopReason"]
                _clear_selection(doc)

    after_count = _feature_count(doc)
    after = _geom_snapshot(doc)
    present_remaining = [n for n in present if _find_feature(doc, n) is not None]
    removed = [n for n in present if n not in present_remaining]
    attempted = {r.get("name") for r in results if r.get("kind") in ("feature", "orphanSketch")}
    # 预算到点未尝试的算 pending，不要误报成“被引用/压缩/选不中”的 blocked
    blocked = [n for n in present_remaining if n in attempted]
    source_still_present = [s for s in source_names if _find_feature(doc, s) is not None]
    if with_sketch:
        removed_sources = [s for s in source_names if s not in source_still_present]
        remaining_sources = source_still_present
    else:
        removed_sources = []
        remaining_sources = [s for s in source_names if _find_feature(doc, s) is not None]

    orphans_after, orphan_after_err = _sketch_bounds_orphans(doc)
    removed_orphans = []
    if cleanup_orphans and orphans_before_cleanup:
        removed_orphans = [s for s in orphans_before_cleanup if _find_feature(doc, s) is None]
    elif cleanup_orphans and orphan_results:
        removed_orphans = [r["name"] for r in orphan_results if r.get("removed")]
    orphan_remaining = [r["name"] for r in orphan_results if not r.get("removed")]
    if orphans_after is not None:
        orphan_remaining = list(orphans_after)
    # 级联删除透明化：调用方没点名、但这次删完也不在树里的对象（如父特征被删后
    # 连带消失的子特征/源草图/关联装饰螺纹注解）单列出来，不让人误以为还有残留。
    tree_names_after = set(_feature_tree_names(doc))
    planned_targets = set(names) | set(source_names) | set(removed_orphans)
    cascaded = [n for n in tree_names_before
                if n not in tree_names_after and n not in planned_targets]
    for r in results:
        if r.get("name") in cascaded:
            r["removedByCascade"] = True

    # T53 逐项回执补齐：请求里原本就不存在的按 skipped/alreadyMissing，预算到点未尝试的按 pending。
    seen_receipt_names = {r.get("name") for r in results}
    for name in missing:
        if name not in seen_receipt_names:
            results.append({
                "name": name, "kind": "feature", "removed": False,
                "status": "skipped", "skipReason": "alreadyMissing",
                "code": "ALREADY_MISSING", "error": None,
                "message": "特征树里不存在（幂等跳过）",
                "elapsed": 0.0, "elapsedMs": 0.0, "removedByCascade": False,
            })
            seen_receipt_names.add(name)
    pending_code = "PENDING_BUDGET" if stop_reason == "time_budget" else "PENDING_STOPPED"
    for name in pending:
        if name not in seen_receipt_names:
            results.append({
                "name": name, "kind": "feature", "removed": False,
                "status": "pending", "skipReason": None,
                "code": pending_code, "error": None,
                "message": "预算到点/异常停止，尚未尝试；先回读，再带 rebind_doc:true 续跑剩余",
                "elapsed": 0.0, "elapsedMs": 0.0, "removedByCascade": False,
            })
            seen_receipt_names.add(name)

    remaining_list: list[str] = []
    remaining_candidates = list(present_remaining)
    if with_sketch:
        remaining_candidates += list(remaining_sources)
    if cleanup_orphans:
        remaining_candidates += list(orphan_remaining)
    for name in remaining_candidates:
        if name and name not in remaining_list:
            remaining_list.append(name)
    completed_list: list[str] = []
    for r in results:
        if r.get("status") in ("deleted", "skipped") and r.get("name") not in completed_list:
            completed_list.append(r.get("name"))
    unused_n, unused_names = _delete_unused_ref_summary(doc)
    orphan_count = len(orphans_after) if orphans_after is not None else None
    partial = bool(stopped_early or blocked or pending
                   or (with_sketch and remaining_sources)
                   or (cleanup_orphans and orphan_remaining))

    total_elapsed = max(0.0, _DELETE_CLOCK() - started_at)

    before_vol = before.get("volume_mm3")
    after_vol = after.get("volume_mm3")
    delta_vol = None
    if isinstance(before_vol, (int, float)) and isinstance(after_vol, (int, float)):
        delta_vol = round(float(after_vol) - float(before_vol), 4)
    count_delta = None
    if before_count is not None and after_count is not None:
        count_delta = int(after_count) - int(before_count)

    note = []
    if stopped_early:
        note.append("达到时间预算/异常，已安全停止（%s），未处理 %d 个：%s；"
                    "先 inspect.treeHygiene/status 回读，确认同一文档后带 rebind_doc:true 只续跑 remaining"
                    % (stop_reason or "stopped", len(pending), "、".join(pending) or "无"))
    if blocked:
        note.append("有 %d 个没删掉（被引用/压缩/选不中）：%s" % (len(blocked), "、".join(blocked)))
    if cascaded:
        note.append("级联带走 %d 个未点名对象：%s" % (len(cascaded), "、".join(cascaded)))
    if missing:
        note.append("有 %d 个名字不存在：%s" % (len(missing), "、".join(missing)))
    if delta_vol is not None and abs(delta_vol) > 1e-6:
        note.append("体积变化 %.3f mm³（删父特征会连坐子特征，属正常）" % delta_vol)
    if source_names:
        if with_sketch:
            if remaining_sources:
                note.append("源草图未删净：%s（被别处引用/压缩/选不中）" % "、".join(remaining_sources))
            elif removed_sources:
                note.append("源草图已随删：%s" % "、".join(removed_sources))
        else:
            note.append("源草图仍在树里：%s（需一并删请加 with_sketch:true）" % "、".join(source_names))
    if cleanup_orphans:
        if orphan_results:
            note.append("孤儿草图清理：删 %d 张%s" % (
                len(removed_orphans),
                ("，残留 %s" % "、".join(orphan_remaining)) if orphan_remaining else ""))
        elif orphan_cleanup_skipped and orphan_cleanup_skipped not in ("no_orphans",) and not orphan_err:
            note.append("孤儿草图清理跳过：%s" % orphan_cleanup_skipped)
    if not cleanup_orphans and orphans_after:
        note.append("删后仍有 %d 张孤儿草图：%s（可加 cleanup_orphans:true 或跑 sketch_cleanup）"
                    % (len(orphans_after), "、".join(orphans_after)))

    return {
        "ok": True,
        "op": "delete",
        "removed": removed,
        "blocked": blocked,
        "missing": missing,
        "withSketch": with_sketch,
        "cleanupOrphans": cleanup_orphans,
        "shortBatch": True,
        "batchSize": batch_size,
        "batchId": batch_id,
        "targetDigest": target_digest,
        "targetSummary": target_summary,
        "results": results,
        "pending": pending,
        "completed": completed_list,
        "completedCount": len(completed_list),
        "remaining": remaining_list,
        "remainingCount": len(remaining_list),
        "stoppedEarly": stopped_early,
        "stopReason": stop_reason,
        "partial": partial,
        "timeBudgetSec": time_budget_s,
        "timeBudgetMs": round(time_budget_s * 1000.0, 1),
        "elapsedSec": round(total_elapsed, 3),
        "elapsedMs": round(total_elapsed * 1000.0, 1),
        "sourceSketchHints": source_hints,
        "sourceSketches": source_names,
        "removedSourceSketches": removed_sources,
        "sourceSketchesRemaining": remaining_sources,
        "cascaded": cascaded,
        "cascadedCount": len(cascaded),
        "orphanSketches": orphans_after,
        "orphanSketchCount": orphan_count,
        "orphanCount": orphan_count,
        "orphanSketchScanError": orphan_after_err,
        "unusedReferenceGeometry": unused_names,
        "unusedReferenceGeometryCount": unused_n,
        "orphanSketchResults": orphan_results,
        "removedOrphanSketches": removed_orphans,
        "orphanSketchesRemaining": orphan_remaining,
        "orphanCleanupSkipped": orphan_cleanup_skipped,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "featureCountDelta": count_delta,
        "volumeBeforeMm3": before_vol,
        "volumeMm3": after_vol,
        "volumeDeltaMm3": delta_vol,
        "solids": after.get("solidCount"),
        "message": "已删 %d/%d 个：%s%s" % (
            len(removed), len(present), "、".join(removed) or "(无)",
            ("；" + "；".join(note)) if note else ""),
    }
    # 2027-01-01 已进行优化 fp=f65deca7


# ------------------------------------------------------------ 操作：压缩 / 解除压缩

_SUPPRESS_MAX = 50
_SUPPRESS_REJECT_TYPES = {"OriginProfileFeature", "Origin"}


def _config_names(doc):
    """当前文档的全部配置名（顺序与 IsSuppressed2(swAllConfiguration) 对齐）。"""
    try:
        raw = sw_com._value(doc, "GetConfigurationNames")
        return [str(n) for n in raw] if raw else []
    except Exception as exc:  # noqa: BLE001
        log("GetConfigurationNames 失败: %s" % exc)
        return []


def _config_variant(names):
    try:
        return sw_com.com_array([str(n) for n in names], "bstr")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：构造配置数组失败（%s）" % exc)


def _suppression_scope(doc, raw_scope):
    """把 scope（current / all / 配置名 / 配置名数组）转成 SetSuppression2 的参数。

    返回 (config_opt, config_names_arg, target_configs, all_configs)。
      current → swThisConfiguration=1，Config_names 忽略（传 None 即可）；
      all     → swAllConfiguration=2，Config_names 忽略；
      具体名  → swSpecifyConfiguration=3，Config_names 必须是 VARIANT 字符串数组
                （实测：直接传 Python list/tuple 或 VT_VARIANT 数组都静默无效）。
    """
    configs = _config_names(doc)
    active = sw_com.doc_config(doc)
    if isinstance(raw_scope, (list, tuple)):
        wanted = [str(x).strip() for x in raw_scope if str(x).strip()]
        if not wanted:
            raise sw_com.SwError("BAD_REQUEST：scope 数组不能为空")
    else:
        text = str(raw_scope or "current").strip()
        if text in ("", "current"):
            if not active:
                raise sw_com.SwError("COM_NULL：读不到活动配置名，无法按 current 压缩")
            return 1, None, [active], configs
        if text == "all":
            if not configs:
                raise sw_com.SwError("COM_NULL：读不到配置列表，无法按 all 压缩")
            return 2, None, list(configs), configs
        wanted = [text]

    unknown = [n for n in wanted if n not in configs]
    if unknown:
        raise sw_com.SwError(
            "BAD_REQUEST：scope 含不存在的配置 %s（现有：%s）"
            % ("、".join(unknown), "、".join(configs) or "无")
        )
    wanted = list(dict.fromkeys(wanted))
    return 3, _config_variant(wanted), wanted, configs


def _suppression_states(doc, feat, configs):
    """回读特征在各配置下的压缩状态：{配置名: bool|None}。"""
    configs = list(configs or [])
    if not configs:
        configs = _config_names(doc)
    try:
        raw = sw_com._value(feat, "IsSuppressed2", 2, None)
        if isinstance(raw, (tuple, list)):
            vals = [bool(v) for v in raw]
            if configs and len(vals) >= len(configs):
                return {configs[i]: vals[i] for i in range(len(configs))}
        elif isinstance(raw, bool) and len(configs) == 1:
            return {configs[0]: raw}
    except Exception as exc:  # noqa: BLE001
        log("IsSuppressed2 失败: %s" % exc)
    # 兜底：IsSuppressed 只反映活动配置；拿不到就记 None，不拿 False 冒充
    try:
        return {sw_com.doc_config(doc): bool(sw_com._value(feat, "IsSuppressed"))}
    except Exception as exc:  # noqa: BLE001
        log("IsSuppressed 失败: %s" % exc)
        return {c: None for c in configs} or {"": None}


def _call_suppress(feat, target_suppressed, config_opt, config_arg):
    state = 0 if target_suppressed else 1  # swSuppressFeature=0 / swUnSuppressFeature=1
    try:
        ok = bool(sw_com._value(feat, "SetSuppression2", state, int(config_opt), config_arg))
        return ok, None
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, exc)


def _restore_suppression(feat, before):
    """按配置逐个恢复到 before（回滚用；3=swSpecifyConfiguration）。"""
    errors = []
    for cfg, value in before.items():
        if value is None:
            continue
        ok, err = _call_suppress(feat, bool(value), 3, _config_variant([cfg]))
        if not ok:
            errors.append("%s: %s" % (cfg, err or "SetSuppression2 返回 False"))
    return errors


def _whats_wrong(doc):
    try:
        return int(doc.Extension.GetWhatsWrongCount())
    except Exception:  # noqa: BLE001
        return None


def _solid_count(doc):
    for call in (lambda: doc.GetBodies2(0, False),
                 lambda: doc.Extension.GetBodies2(0, False)):
        try:
            raw = call()
            return 0 if raw is None else len(list(raw))
        except Exception:  # noqa: BLE001
            continue
    return None


def _is_system_node(name, kind):
    return (kind in sw_com.TREE_SKIP_TYPES
            or str(kind or "").endswith("Folder")
            or kind in _SUPPRESS_REJECT_TYPES
            or name == "原点")


def _suppress_common(args, op_name):
    """feat_suppress / feat_unsuppress 的共用实现（直接 Feature.SetSuppression2）。"""
    suppress = (op_name == "feat_suppress")
    target = True if suppress else False
    doc = _target_doc(_sw(args), args)
    raw = args.get("names")
    if raw is None:
        raw = args.get("name")
    if isinstance(raw, str):
        names = [raw]
    elif isinstance(raw, (list, tuple)):
        names = list(raw)
    else:
        raise sw_com.SwError("BAD_REQUEST：names 必须是特征名或名字数组（收到 %r）" % (raw,))
    names = list(dict.fromkeys(str(n).strip() for n in names if str(n).strip()))
    if not names:
        raise sw_com.SwError("BAD_REQUEST：names 不能为空")
    if len(names) > _SUPPRESS_MAX:
        raise sw_com.SwError("BAD_REQUEST：一次最多处理 %d 个（收到 %d 个）"
                             % (_SUPPRESS_MAX, len(names)))

    scope_opt, scope_arg, target_configs, all_configs = _suppression_scope(
        doc, args.get("scope", args.get("configuration"))
    )
    dry = bool(args.get("dry_run"))

    items = sw_com.tree_items(doc)
    by_exact = {n: (n, k, f) for n, k, f in items}
    by_low = {}
    for n, k, f in items:
        by_low.setdefault(n.lower(), []).append((n, k, f))
    # tree_items 会跳过文件夹等系统节点，命中不了时会误报 missing；另建一份
    # 顶层全量索引（含文件夹）用于明确拒绝，给出 "BAD_REQUEST + 节点类型"。
    system_by_exact = {}
    system_by_low = {}
    try:
        for row in sw_com.list_features(doc):
            rn, rk = str(row.get("name") or ""), str(row.get("type") or "")
            if _is_system_node(rn, rk):
                system_by_exact[rn] = rk
                system_by_low.setdefault(rn.lower(), []).append((rn, rk))
    except Exception as exc:  # noqa: BLE001
        log("列系统节点失败: %s" % exc)

    present, missing, rejected = [], [], []
    for req in names:
        item = by_exact.get(req)
        if item is None:
            cand = by_low.get(req.lower()) or []
            if len(cand) == 1:
                item = cand[0]
        if item is None:
            sys_hit = None
            if req in system_by_exact:
                sys_hit = (req, system_by_exact[req])
            else:
                cand = system_by_low.get(req.lower()) or []
                if len(cand) == 1:
                    sys_hit = cand[0]
            if sys_hit is not None:
                rejected.append({"name": sys_hit[0], "type": sys_hit[1],
                                 "why": "文件夹/系统节点不可压缩"})
            else:
                missing.append(req)
            continue
        real, kind, feat = item
        if _is_system_node(real, kind):
            rejected.append({"name": real, "type": kind, "why": "文件夹/系统节点不可压缩"})
            continue
        present.append((req, real, kind, feat))

    if rejected:
        raise sw_com.SwError(
            "BAD_REQUEST：以下节点是文件夹/系统节点，不可压缩或解除压缩：%s"
            % "、".join("%s(%s)" % (r["name"], r["type"]) for r in rejected)
        )
    if not present:
        raise sw_com.SwError(
            "NOT_FOUND：特征树里一个都没找到（%s）。先用 inspect {features:true} 核对真实名字"
            % "、".join(names)
        )

    entries = []
    for req, real, kind, feat in present:
        states = _suppression_states(doc, feat, all_configs)
        before = {c: states.get(c) for c in target_configs}
        already = bool(before) and all(v is target for v in before.values())
        entries.append({
            "requested": req, "name": real, "type": kind, "feat": feat,
            "before": before, "already": already, "after": None,
            "changed": False, "ok": True, "error": None, "attempted": False,
        })

    def public(e):
        return {
            "requested": e["requested"], "name": e["name"], "type": e["type"],
            "before": e["before"], "after": e["after"],
            "already": e["already"], "changed": e["changed"],
            "ok": e["ok"], "error": e["error"],
        }

    scope_label = ("current" if scope_opt == 1 else
                   "all" if scope_opt == 2 else ",".join(target_configs))
    if dry:
        return {
            "ok": True,
            "op": "suppress" if suppress else "unsuppress",
            "dryRun": True,
            "scope": scope_label,
            "configurations": target_configs,
            "activeConfiguration": sw_com.doc_config(doc),
            "results": [dict(public(e), wouldChange=(not e["already"])) for e in entries],
            "missing": missing,
            "message": "试运行：%d 个待检查，%d 个已在目标状态，%d 个不存在；未修改任何东西"
                       % (len(entries), sum(1 for e in entries if e["already"]), len(missing)),
        }

    before_count = _feature_count(doc)
    before_geom = _geom_snapshot(doc)
    before_solids = _solid_count(doc)
    before_errors = _whats_wrong(doc)

    for e in entries:
        if e["already"]:
            e["after"] = dict(e["before"])
            continue
        e["attempted"] = True
        ok_call, err = _call_suppress(e["feat"], target, scope_opt, scope_arg)
        e["_callOk"] = ok_call
        e["_callErr"] = err

    def refresh_final():
        for e in entries:
            states = _suppression_states(doc, e["feat"], all_configs)
            e["after"] = {c: states.get(c) for c in target_configs}
            reached = bool(e["after"]) and all(v is target for v in e["after"].values())
            if e["already"]:
                e["changed"] = False
                e["ok"] = True
                e["error"] = None
            elif e.get("_callOk") and reached:
                e["changed"] = True
                e["ok"] = True
                e["error"] = None
            else:
                e["changed"] = any(e["after"].get(c) != e["before"].get(c) for c in target_configs)
                e["ok"] = False
                if not e.get("_callOk"):
                    e["error"] = e.get("_callErr") or "SetSuppression2 返回 False"
                elif not reached:
                    e["error"] = "回读状态未达到目标（before=%s after=%s）" % (e["before"], e["after"])
                else:
                    e["error"] = e.get("_callErr") or "未知失败"

    refresh_final()
    failed = [e for e in entries if not e["ok"]]

    rolled_back, rollback_failed = [], []
    if failed:
        # 有失败就尽力把本次已改动的特征恢复到操作前，避免留半截状态
        for e in entries:
            if not e["attempted"]:
                continue
            differs = any(e["after"].get(c) != e["before"].get(c) for c in target_configs)
            if not differs:
                continue
            errs = _restore_suppression(e["feat"], e["before"])
            if errs:
                rollback_failed.append({"name": e["name"], "errors": errs})
            else:
                rolled_back.append(e["name"])
        refresh_final()

    after_count = _feature_count(doc)
    after_geom = _geom_snapshot(doc)
    after_solids = _solid_count(doc)
    after_errors = _whats_wrong(doc)
    before_vol = before_geom.get("volume_mm3")
    after_vol = after_geom.get("volume_mm3")
    delta_vol = None
    if isinstance(before_vol, (int, float)) and isinstance(after_vol, (int, float)):
        delta_vol = round(float(after_vol) - float(before_vol), 4)

    changed_names = [e["name"] for e in entries if e["ok"] and e["changed"]]
    already_names = [e["name"] for e in entries if e["already"]]
    failed_names = [{"name": e["name"], "error": e["error"]} for e in failed]

    notes = []
    if failed:
        notes.append("%d 个失败（%s）" % (len(failed), "、".join(e["name"] for e in failed)))
    if rolled_back:
        notes.append("已回滚 %d 个：%s" % (len(rolled_back), "、".join(rolled_back)))
    if rollback_failed:
        notes.append("回滚失败：%s" % "、".join(r["name"] for r in rollback_failed))
    if missing:
        notes.append("%d 个名字不存在：%s" % (len(missing), "、".join(missing)))
    if delta_vol is not None and abs(delta_vol) > 1e-6:
        notes.append("体积变化 %.3f mm³" % delta_vol)

    verb = "压缩" if suppress else "解除压缩"
    return {
        "ok": not failed,
        "op": "suppress" if suppress else "unsuppress",
        "dryRun": False,
        "scope": scope_label,
        "configurations": target_configs,
        "activeConfiguration": sw_com.doc_config(doc),
        "results": [public(e) for e in entries],
        "changed": changed_names,
        "already": already_names,
        "failed": failed_names,
        "missing": missing,
        "rolledBack": rolled_back,
        "rollbackFailed": rollback_failed,
        "featureCountBefore": before_count,
        "featureCountAfter": after_count,
        "volumeBeforeMm3": before_vol,
        "volumeMm3": after_vol,
        "volumeDeltaMm3": delta_vol,
        "solidCountBefore": before_solids,
        "solidCount": after_solids,
        "rebuildErrorsBefore": before_errors,
        "rebuildErrors": after_errors,
        "message": ("%s：切换 %d 个（%s），原本已处于目标状态 %d 个%s"
                    % (verb, len(changed_names), "、".join(changed_names) or "无",
                       len(already_names),
                       ("；" + "；".join(notes)) if notes else "")),
    }


def feat_suppress(args):
    """压缩（suppress）一个或多个特征 / 草图。

    args:
      doc      必填（feat_ 前缀走 doc_guard）
      names    特征名或名字数组（也认 name；最多 50 个）
      scope    压缩范围：current（默认，活动配置）/ all（全部配置）/ 具体配置名或名字数组
      dry_run  true 只回读当前状态与将会变化的项，不写

    自证口径：
      1. 写前逐个回读 before；写后重新 IsSuppressed2(swAllConfiguration) 回读 after；
         after 必须每个目标配置都是 True 才算成功，SetSuppression2 的返回值不单独当成功。
      2. 文件夹/Origin 等系统节点直接 BAD_REQUEST，不写任何东西；名字一个不存在 → NOT_FOUND；
         缺失与其他合法名字同批时，缺失单列 missing，继续处理存在的。
      3. 任一实际失败就把本次已改动的特征按配置逐个恢复到 before，并回读体积 / 实体数 /
         重建错误数，回滚结果记在 rolledBack / rollbackFailed。
    """
    return _suppress_common(args, "feat_suppress")


def feat_unsuppress(args):
    """解除压缩（unsuppress）一个或多个特征 / 草图。

    args 同 feat_suppress：doc 必填，names（或 name），scope（current/all/配置名），dry_run。
    成功回读判据为各目标配置下 IsSuppressed2 均为 False；失败时同样按配置恢复 before。
    """
    return _suppress_common(args, "feat_unsuppress")


def _feature_tree_names(doc):
    """按树顺序返回顶层特征名（失败回滚时用来找调用后新增的派生草图/特征）。"""
    out = []
    try:
        feat = sw_com._value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        feat = None
    guard = 0
    while feat is not None and guard < 500:
        guard += 1
        try:
            name = str(sw_com._value(feat, "Name") or "")
        except Exception:  # noqa: BLE001
            name = ""
        if name:
            out.append(name)
        try:
            feat = sw_com._value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _rib_feature_names(doc):
    """按树顺序返回当前文档里所有 Rib 特征名（实测 InsertRib 会把派生草图一起
    塞进树，Extension.GetLastFeatureAdded 有时回的是派生草图而不是筋本身）。"""
    out = []
    try:
        feat = sw_com._value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        feat = None
    guard = 0
    while feat is not None and guard < 500:
        guard += 1
        try:
            kind = str(sw_com._value(feat, "GetTypeName2") or "")
        except Exception:  # noqa: BLE001
            kind = ""
        if kind == "Rib":
            try:
                out.append(str(sw_com._value(feat, "Name") or ""))
            except Exception:  # noqa: BLE001
                pass
        try:
            feat = sw_com._value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _rib_sketch_segments(feat):
    """读草图段用于写前校验；读不到时返回 []（按无可用段处理）。"""
    try:
        sk_obj = sw_com._value(feat, "GetSpecificFeature2")
        return list(sw_com._value(sk_obj, "GetSketchSegments") or [])
    except Exception:  # noqa: BLE001
        return []


def _rib_rollback_new(doc, before_names, fallback_name=""):
    """失败回滚：删除调用前后特征树里所有新增顶层特征，并回读残留。"""
    before = set(before_names or [])
    try:
        after = _feature_tree_names(doc)
    except Exception:  # noqa: BLE001
        after = []
    new_names = [n for n in after if n not in before]
    if not new_names and fallback_name and fallback_name not in before:
        new_names = [fallback_name]
    removed = []
    if new_names:
        try:
            removed = list(sw_com.rollback(doc, new_names) or [])
        except Exception:  # noqa: BLE001
            removed = []
    try:
        remain = set(_feature_tree_names(doc))
    except Exception:  # noqa: BLE001
        remain = set()
    residual = [n for n in new_names if n in remain]
    return {"newFeatures": new_names, "removed": removed, "residual": residual}


def feat_rib(args):
    """筋特征：把开放草图轮廓沿法向生成筋（IFeatureManager.InsertRib）。

    args:
      sketch              草图特征名（必需；开放轮廓，通常是一条斜线）
      thickness_mm        筋厚 mm（必需，>0）
      is_2sided           默认 True：草图两侧同时加厚（Thickness 为总厚）
      reverse_thickness   默认 False：单侧加厚时反向（仅 is_2sided=False 有意义）
      reverse_material    默认 False：翻转材料侧（草图哪一侧长肉；左/右筋按草图线方向可能需要 True）
      reference_edge_index 默认 0（官方示例值）；selection=segment 时作为 1-based 草图段序号用于预选，传给 InsertRib 的 ReferenceEdgeIndex 固定 0（实测传 1 会静默不生成）
      draft               默认 False：是否拔模
      draft_outward / draft_angle_deg / drafted_from_wall 同 API（默认值与官方示例一致）
      norm_to_sketch      默认 False（官方示例值）
      selection           默认 "sketch"；"segment"/"segments" 预热选中草图片段再调用

    写前校验：草图存在且类型为草图、草图段非空、selection 合法、segment 模式 index 在范围内。
    成功判据：特征树出现新的 Rib 特征，且体积增量 > 0。
    InsertRib 返回 void，SW2025 实测会把派生草图塞进新筋子树、GetLastFeatureAdded
    有时回派生草图，所以按“调用前后 Rib 特征名集合差”自证并返回筋名。
    未生成新 Rib 或体积增量非正时回滚本次新增特征，返回 RIB_NOT_CREATED（含 rollback 回执）。
    """
    doc = _target_doc(_sw(args), args)
    sketch = str(_need(args, "sketch") or "").strip()
    if not sketch:
        raise sw_com.SwError("BAD_REQUEST：sketch 不能为空")
    try:
        thr = float(_need(args, "thickness_mm"))
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：thickness_mm 必须是数字") from exc
    if not math.isfinite(thr) or thr <= 0:
        raise sw_com.SwError("BAD_REQUEST：thickness_mm 必须 > 0 且有限")
    try:
        ref_idx = int(args.get("reference_edge_index", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：reference_edge_index 必须是整数") from exc
    if ref_idx < 0:
        raise sw_com.SwError("BAD_REQUEST：reference_edge_index 不能为负")
    try:
        draft_ang = float(args.get("draft_angle_deg", 1.0) if args.get("draft_angle_deg") is not None else 1.0)
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：draft_angle_deg 必须是数字") from exc
    if not math.isfinite(draft_ang):
        raise sw_com.SwError("BAD_REQUEST：draft_angle_deg 必须有限")
    is_2sided = bool(args.get("is_2sided", True))
    rev_thk = bool(args.get("reverse_thickness", False))
    rev_mat = bool(args.get("reverse_material", False))
    drafted = bool(args.get("draft", False))
    draft_out = bool(args.get("draft_outward", True))
    norm_sk = bool(args.get("norm_to_sketch", False))
    draft_wall = bool(args.get("drafted_from_wall", False))
    sel_mode = str(args.get("selection") or "sketch").strip().lower()
    if sel_mode not in ("sketch", "feature", "segment", "segments"):
        raise sw_com.SwError(
            "BAD_REQUEST：selection=%s 不支持（只认 sketch/feature/segment/segments）" % sel_mode)

    feat = _find_feature(doc, sketch)
    if feat is None:
        raise sw_com.SwError("BAD_REQUEST：找不到草图 %s" % sketch)
    try:
        kind = str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind not in ("ProfileFeature", "3DProfileFeature"):
        raise sw_com.SwError("BAD_REQUEST：%s 不是草图（类型 %s）" % (sketch, kind))

    segs = _rib_sketch_segments(feat)
    if not segs:
        raise sw_com.SwError("RIB_PRECHECK_FAILED：草图 %s 没有可用的草图段（为空或读取失败）" % sketch)
    if sel_mode == "segment" and not (1 <= ref_idx <= len(segs)):
        raise sw_com.SwError(
            "RIB_PRECHECK_FAILED：selection=segment 时 reference_edge_index=%s 超出草图段范围 1..%d"
            % (ref_idx, len(segs)))

    # T30 第三批切片（2026-12-28）：筋材料侧预检。沿草图平面法向 ±n 从各段中点
    # 打射线，报告两侧有没有料。**只提示不阻断**：合法筋常画在空腔里、两侧沿法向
    # 都是空气，硬拦会误伤；真实成败仍由新增 Rib + 体积增量兜底。
    rib_material = None
    if _sw_feature is not None and not bool(args.get("skip_material_precheck", False)):
        try:
            _frame = _sw_feature._profile_spatial_frame(feat)
            rib_material = _sw_feature.rib_material_precheck(doc, feat, _frame)
        except Exception as exc:  # noqa: BLE001
            rib_material = {"performed": False, "method": "SelectByRay",
                            "reason": "%s: %s" % (type(exc).__name__, str(exc)[:160])}

    before_count = _feature_count(doc)
    ribs_before = _rib_feature_names(doc)
    before_names = _feature_tree_names(doc)
    before_snap = _geom_snapshot(doc)
    before_vol = before_snap.get("volume_mm3")
    before_bbox = before_snap.get("bbox")

    def _pick():
        _clear_selection(doc)
        if sel_mode in ("sketch", "feature"):
            if not _select_sketch_mark(doc, sketch, 0, append=False):
                raise sw_com.SwError("SELECT_FAILED：选不中草图 %s" % sketch)
            return "sketch"
        if sel_mode == "segments":
            want = list(range(len(segs)))
        else:
            want = [ref_idx - 1]
        picked = []
        for i in want:
            seg = segs[i]
            ok = False
            try:
                ok = bool(seg.Select2(False if not picked else True, 0))
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                picked.append(i + 1)
        if not picked:
            raise sw_com.SwError("SELECT_FAILED：草图段选择失败（%s）" % sketch)
        if sel_mode == "segment" and len(picked) != 1:
            raise sw_com.SwError("SELECT_FAILED：草图段选择失败（%s 第 %d 段）" % (sketch, ref_idx))
        return "segment:%s" % ",".join(str(x) for x in picked)

    fm = doc.FeatureManager
    via = _pick()
    # 2026-12-26 真机：selection=segment 时已把目标段 Select2 进选择集，再传
    # ReferenceEdgeIndex=1 会静默不生成；传 0 与 segments 全选一致可正常生成。
    insert_ref_idx = 0 if sel_mode in ("segment", "segments") else int(ref_idx)
    try:
        fm.InsertRib(bool(is_2sided), bool(rev_thk), float(thr * sw_com.MM), int(insert_ref_idx),
                     bool(rev_mat), bool(drafted), bool(draft_out),
                     float(math.radians(draft_ang)), bool(norm_sk), bool(draft_wall))
    except Exception as exc:  # noqa: BLE001
        _clear_selection(doc)
        rb = _rib_rollback_new(doc, before_names)
        raise sw_com.SwError(
            "FEAT_RIB_FAILED：InsertRib 异常：%s；rollback=%s" % (exc, rb)) from exc
    _clear_selection(doc)

    after_count = _feature_count(doc)
    new_name, new_kind = _last_feature_info(doc)
    ribs_after = _rib_feature_names(doc)
    new_ribs = [name for name in ribs_after if name not in ribs_before]
    # 2026-12-26 SW2025 实测：InsertRib 会生成派生草图并塞进新筋的子树，
    # GetLastFeatureAdded 可能回派生草图；真正可靠的是树里新增的 Rib 特征。
    if new_ribs:
        new_name = new_ribs[-1]
        new_kind = "Rib"
    added = (after_count is None or before_count is None or after_count > before_count)
    created = bool(added and new_name and new_name not in ("", "基准面1", "原点"))
    # 有没有新增：优先看新增 Rib；拿不到计数时看最后特征名变化与类型
    ok_rib = bool(new_ribs or (created and str(new_kind).lower() == "rib"))
    if not ok_rib:
        rb = _rib_rollback_new(doc, before_names)
        _mat_note = ""
        if isinstance(rib_material, dict) and rib_material.get("performed"):
            _mat_note = ("材料侧实测：+n 命中 %s/%s 段、-n 命中 %s/%s 段（%s）；"
                         % (rib_material.get("sidePlusHitCount"), rib_material.get("probedCount"),
                            rib_material.get("sideMinusHitCount"), rib_material.get("probedCount"),
                            rib_material.get("sidesWithMaterial")))
        raise sw_com.SwError(
            "RIB_NOT_CREATED：InsertRib 未生成筋特征（via=%s，特征数 %s→%s，最后特征=%s/%s；"
            "可检查轮廓是否贴靠凸台/底板，左/右反向轮廓可试 reverse_material:true；"
            "%s新增特征=%s，已回滚=%s，残留=%s）"
            % (via, before_count, after_count, new_name, new_kind, _mat_note,
               rb.get("newFeatures"), rb.get("removed"), rb.get("residual")))

    after_snap = _geom_snapshot(doc)
    after_vol = after_snap.get("volume_mm3")
    delta = None
    if isinstance(before_vol, (int, float)) and isinstance(after_vol, (int, float)):
        delta = after_vol - before_vol
    if delta is not None and delta <= 1e-6:
        rb = _rib_rollback_new(doc, before_names)
        _mat_note2 = ""
        if isinstance(rib_material, dict) and rib_material.get("performed"):
            _mat_note2 = "材料侧：%s（+n %s/%s、-n %s/%s）；" % (
                rib_material.get("sidesWithMaterial"),
                rib_material.get("sidePlusHitCount"), rib_material.get("probedCount"),
                rib_material.get("sideMinusHitCount"), rib_material.get("probedCount"))
        raise sw_com.SwError(
            "RIB_NOT_CREATED：筋特征已生成但体积没有正向变化（delta=%s；%s新增特征=%s，"
            "已回滚=%s，残留=%s）"
            % (delta, _mat_note2, rb.get("newFeatures"), rb.get("removed"), rb.get("residual")))

    warnings = []
    if delta is None:
        warnings.append("volumeDeltaUnverified：未能回读体积增量，仅按新增 Rib 特征判定成功")
    return {
        "ok": True,
        "sketch": sketch,
        "feature": new_name,
        "featureType": new_kind,
        "featureCount": {"before": before_count, "after": after_count},
        "volumeBeforeMm3": before_vol,
        "volumeAfterMm3": after_vol,
        "volumeDeltaMm3": delta,
        "bboxBeforeMm": before_bbox,
        "bboxAfterMm": after_snap.get("bbox"),
        "selection": via,
        "warnings": warnings,
        "ribMaterialPrecheck": rib_material,
        "params": {
            "thickness_mm": thr, "is_2sided": is_2sided, "reverse_thickness": rev_thk,
            "reverse_material": rev_mat, "reference_edge_index": ref_idx,
            "draft": drafted, "norm_to_sketch": norm_sk, "selection": sel_mode, "via": via,
        },
    }
    # 2027-01-01 已进行优化 fp=3cffb899


OPS = {
    "probe": probe,
    "list_edges": list_edges,
    "feat_pick": feat_pick,
    "feat_delete": feat_delete,
    "feat_suppress": feat_suppress,
    "feat_unsuppress": feat_unsuppress,
    "feat_flex": feat_flex,
    "feat_move_body": feat_move_body,
    "feat_fillet": feat_fillet,
    "feat_chamfer": feat_chamfer,
    "feat_shell": feat_shell,
    "feat_draft": feat_draft,
    "feat_pattern": feat_pattern,
    "feat_hole": feat_hole,
    "feat_helix": feat_helix,
    "feat_sweep_cut": feat_sweep_cut,
    "feat_project_curve": feat_project_curve,
    "feat_split_line": feat_split_line,
    "feat_edit": feat_edit,
    "feat_dome": feat_dome,
    "feat_rib": feat_rib,
}
