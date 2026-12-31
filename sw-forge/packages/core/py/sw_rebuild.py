# -*- coding: utf-8 -*-
"""M2 重建脚手架：最终几何事实、规则识别、临时文档发射、面覆盖率校验。

当前只覆盖首版规则零件：
  · 棱柱类拉伸体（单一轴向：平面侧壁 + 端面轮廓，带简单圆通孔/盲孔）；
  · 同轴台阶回转体（轴线沿世界 X/Y/Z 且过原点，实心，无内孔/环面）；
  · 其余面型/拓扑明确返回 unsupported，不猜、不近似。

本模块不直接注册 op；由 ops_final_rebuild.py 在 plan/rebuild/verify/facts 中调用。
SolidWorks 读取只走 sw_core/_value 和现有 sw_read/sw_sketch/sw_feature/sw_datum API。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from typing import Any

from sw_core import MM, SwError, _value

FACTS_SCHEMA = "sw-forge.rebuild-facts.v1"
M2_PLAN_SCHEMA = "sw-forge.rebuild-m2-plan.v1"
_DEFAULT_FACE_LIMIT = 600
_POS_TOL = 0.05
_ANGLE_DOT = 0.9995
_WORLD = ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
_AXIS_NAME = ("x", "y", "z")


# ---------------------------------------------------------------------------
# 向量小工具
# ---------------------------------------------------------------------------
def _vadd(a, b):
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]


def _vsub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _vmul(a, k):
    return [a[0] * k, a[1] * k, a[2] * k]


def _vdot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vnorm(a):
    return math.sqrt(max(0.0, _vdot(a, a)))


def _vunit(a):
    n = _vnorm(a)
    if n <= 1e-12:
        return [0.0, 0.0, 1.0]
    return [a[0] / n, a[1] / n, a[2] / n]


def _vdist(a, b):
    return _vnorm(_vsub(a, b))


def _r3(v, digits=4):
    if not isinstance(v, (list, tuple)) or len(v) < 3:
        return None
    return [round(float(v[i]), digits) for i in range(3)]


def _round(v, digits=4):
    try:
        return round(float(v), digits)
    except (TypeError, ValueError):
        return None


def _to_mm(v):
    return [round(float(v[i]) / MM, 4) for i in range(3)]


def _line_distance(p1, d1, p2, d2):
    """两条近似平行直线的距离（取 p2 到直线 p1+d1 的垂距）。"""
    d = _vunit(d1)
    w = _vsub(p2, p1)
    perp = _vsub(w, _vmul(d, _vdot(w, d)))
    return _vnorm(perp)


def _axis_index(vec):
    """方向是否世界轴对齐；返回 (axisIndex, sign) 或 None。"""
    n = _vunit(vec)
    for i, w in enumerate(_WORLD):
        if abs(n[i]) >= 1.0 - 1e-3:
            return i, (1.0 if n[i] >= 0 else -1.0)
    return None


# ---------------------------------------------------------------------------
# M2.0 只读几何事实
# ---------------------------------------------------------------------------
def _face_loop_count(face):
    try:
        raw = _value(face, "GetLoops") or []
        return len(raw) if isinstance(raw, (list, tuple)) else (1 if raw else 0)
    except Exception:  # noqa: BLE001
        return 0


def _loop_edges(loop):
    """有序取环边：优先 ILoop2.GetEdges，退化时沿 CoEdge 链走。"""
    edges = []
    try:
        raw = _value(loop, "GetEdges")
        if isinstance(raw, (list, tuple)):
            edges = list(raw)
        elif raw is not None:
            edges = [raw]
    except Exception:  # noqa: BLE001
        edges = []
    if edges:
        return edges
    try:
        co = _value(loop, "GetFirstCoEdge")
    except Exception:  # noqa: BLE001
        co = None
    guard = 0
    while co is not None and guard < 10000:
        guard += 1
        try:
            edge = _value(co, "GetEdge")
        except Exception:  # noqa: BLE001
            edge = None
        if edge is not None:
            edges.append(edge)
        try:
            co = _value(co, "GetNext")
        except Exception:  # noqa: BLE001
            break
    return edges


def _edge_geometry(edge):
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
    is_line = is_circle = False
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
    samples = []
    if curve is not None and lo is not None and hi is not None:
        try:
            q = _value(curve, "Evaluate2", (lo + hi) / 2.0, 0)
            if q is not None:
                vals = list(q)
                if len(vals) >= 3:
                    mid = _to_mm(vals)
        except Exception:  # noqa: BLE001
            pass
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            try:
                q = _value(curve, "Evaluate2", lo + (hi - lo) * frac, 0)
                if q is not None:
                    vals = list(q)
                    if len(vals) >= 3:
                        samples.append(_to_mm(vals))
            except Exception:  # noqa: BLE001
                continue
    a = b = None
    try:
        v1 = _value(edge, "GetStartVertex")
        v2 = _value(edge, "GetEndVertex")
        if v1 is not None:
            a = _to_mm(_value(v1, "GetPoint"))
        if v2 is not None:
            b = _to_mm(_value(v2, "GetPoint"))
    except Exception:  # noqa: BLE001
        pass
    center = radius = None
    if is_circle and curve is not None:
        try:
            vals = [float(v) for v in list(_value(curve, "CircleParams") or [])]
            if len(vals) >= 7:
                center = _to_mm(vals[0:3])
                radius = round(vals[6] / MM, 4)
        except Exception:  # noqa: BLE001
            pass
    closed = False
    if a is not None and b is not None and _vdist(a, b) <= 0.05:
        closed = True
    if radius and length and abs(length - 2.0 * math.pi * radius) <= max(0.1, radius * 0.02):
        closed = True
    return {
        "curveType": ctype,
        "lengthMm": length,
        "startMm": a,
        "endMm": b,
        "midMm": mid,
        "centerMm": center,
        "radiusMm": radius,
        "closed": closed,
        "samplesMm": samples,
    }


def _surface_info(face):
    """返回 (surfaceType, params, faceNormal)。参数统一 mm。"""
    kind = "freeform"
    params = {}
    normal = None
    try:
        n = _value(face, "Normal")
        if n is not None and len(list(n)) >= 3:
            normal = _vunit([float(x) for x in list(n)[:3]])
    except Exception:  # noqa: BLE001
        normal = None
    try:
        surf = _value(face, "GetSurface")
    except Exception:  # noqa: BLE001
        surf = None
    if surf is None:
        return kind, params, normal
    for flag, label in (
        ("IsPlane", "plane"), ("IsCylinder", "cylinder"),
        ("IsCone", "cone"), ("IsSphere", "sphere"), ("IsTorus", "torus"),
    ):
        try:
            if bool(_value(surf, flag)):
                kind = label
                break
        except Exception:  # noqa: BLE001
            continue
    try:
        if kind == "plane":
            p = [float(v) for v in list(_value(surf, "PlaneParams") or [])]
            if len(p) >= 6:
                params = {"normal": _r3(_vunit(p[0:3])), "pointMm": _to_mm(p[3:6])}
                if normal is None:
                    normal = _vunit(p[0:3])
        elif kind == "cylinder":
            p = [float(v) for v in list(_value(surf, "CylinderParams") or [])]
            if len(p) >= 7:
                params = {
                    "originMm": _to_mm(p[0:3]),
                    "axis": _r3(_vunit(p[3:6]), 8),
                    "radiusMm": round(p[6] / MM, 4),
                }
        elif kind == "cone":
            p = [float(v) for v in list(_value(surf, "ConeParams") or [])]
            if len(p) >= 8:
                params = {
                    "originMm": _to_mm(p[0:3]),
                    "axis": _r3(_vunit(p[3:6]), 8),
                    "radius1Mm": round(p[6] / MM, 4),
                    "halfAngleRad": round(p[7], 8),
                    "halfAngleDeg": round(math.degrees(p[7]), 4),
                }
        elif kind == "sphere":
            p = [float(v) for v in list(_value(surf, "SphereParams") or [])]
            if len(p) >= 4:
                params = {"centerMm": _to_mm(p[0:3]), "radiusMm": round(p[3] / MM, 4)}
        elif kind == "torus":
            p = [float(v) for v in list(_value(surf, "TorusParams") or [])]
            if len(p) >= 8:
                params = {
                    "centerMm": _to_mm(p[0:3]),
                    "axis": _r3(_vunit(p[3:6]), 8),
                    "majorMm": round(p[6] / MM, 4),
                    "minorMm": round(p[7] / MM, 4),
                }
    except Exception:  # noqa: BLE001
        pass
    return kind, params, normal


def _edge_key(info):
    raw = "|".join([
        str(info.get("curveType")),
        str(info.get("startMm")),
        str(info.get("endMm")),
        str(info.get("midMm")),
        str(info.get("centerMm")),
        str(info.get("radiusMm")),
        str(round(info.get("lengthMm") or 0.0, 3)),
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def extract_facts(doc, max_faces: int = _DEFAULT_FACE_LIMIT):
    """只读提取重建所需 B-Rep 事实；不建特征、不改文档。"""
    try:
        limit = int(max_faces or _DEFAULT_FACE_LIMIT)
    except (TypeError, ValueError):
        limit = _DEFAULT_FACE_LIMIT
    bodies = []
    try:
        raw = _value(doc, "GetBodies2", 0, True)
        if isinstance(raw, (list, tuple)):
            bodies = list(raw)
        elif raw is not None:
            bodies = [raw]
    except Exception:  # noqa: BLE001
        bodies = []
    if not bodies:
        try:
            raw = _value(doc, "GetBodies2", -1, False)
            if isinstance(raw, (list, tuple)):
                bodies = list(raw)
            elif raw is not None:
                bodies = [raw]
        except Exception:  # noqa: BLE001
            bodies = []

    faces = []
    edge_index = {}
    warnings = []
    total_count = 0
    for bi, body in enumerate(bodies):
        try:
            fcount = int(_value(body, "GetFaceCount") or 0)
        except Exception:  # noqa: BLE001
            fcount = 0
        if fcount and total_count + fcount > limit:
            raise SwError(
                "FACTS_FACE_LIMIT：实体总面数 %d 超过 rebuild_facts 上限 %d；"
                "规则重建首版不支持高面数零件" % (total_count + fcount, limit))
        try:
            raw_faces = _value(body, "GetFaces") or []
            if not isinstance(raw_faces, (list, tuple)):
                raw_faces = [raw_faces] if raw_faces is not None else []
        except Exception as exc:  # noqa: BLE001
            raise SwError("FACTS_BODY_UNREADABLE：读实体面失败（%s）" % exc)
        for fi, face in enumerate(raw_faces):
            total_count += 1
            if total_count > limit:
                raise SwError("FACTS_FACE_LIMIT：实体总面数超过 rebuild_facts 上限 %d" % limit)
            fid = "F%d" % len(faces)
            stype, params, normal = _surface_info(face)
            area = None
            try:
                area = round(float(_value(face, "GetArea") or 0.0) * 1e6, 4)
            except Exception:  # noqa: BLE001
                area = None
            box = None
            center = None
            try:
                rb = list(_value(face, "GetBox") or [])
                if len(rb) >= 6:
                    box = [round(float(v) / MM, 4) for v in rb[:6]]
                    center = [round((box[0] + box[3]) / 2.0, 4),
                              round((box[1] + box[4]) / 2.0, 4),
                              round((box[2] + box[5]) / 2.0, 4)]
            except Exception:  # noqa: BLE001
                pass
            rec = {
                "faceId": fid,
                "bodyIndex": bi,
                "surfaceType": stype,
                "params": params,
                "normal": _r3(normal, 6) if normal else None,
                "areaMm2": area,
                "boxMm": box,
                "centerMm": center,
                "loops": [],
            }
            try:
                raw_loops = _value(face, "GetLoops") or []
                if not isinstance(raw_loops, (list, tuple)):
                    raw_loops = [raw_loops] if raw_loops is not None else []
            except Exception:  # noqa: BLE001
                raw_loops = []
            for li, loop in enumerate(raw_loops):
                try:
                    is_outer = bool(_value(loop, "IsOuter"))
                except Exception:  # noqa: BLE001
                    is_outer = False
                lrec = {"loopId": "%sL%d" % (fid, li), "isOuter": is_outer, "edges": []}
                seen_in_loop = set()
                for edge in _loop_edges(loop):
                    info = _edge_geometry(edge)
                    ekey = _edge_key(info)
                    if ekey in seen_in_loop:
                        continue
                    seen_in_loop.add(ekey)
                    erec = dict(info)
                    erec["edgeKey"] = ekey
                    lrec["edges"].append(erec)
                    if ekey not in edge_index:
                        row = dict(erec)
                        row["adjacentFaceIds"] = []
                        edge_index[ekey] = row
                    fids = edge_index[ekey]["adjacentFaceIds"]
                    if fid not in fids:
                        fids.append(fid)
                rec["loops"].append(lrec)
            faces.append(rec)
    facts = {
        "schema": FACTS_SCHEMA,
        "ok": True,
        "bodyCount": len(bodies),
        "faceCount": len(faces),
        "edgeCount": len(edge_index),
        "faces": faces,
        "edges": sorted(edge_index.values(), key=lambda x: x["edgeKey"]),
        "warnings": warnings,
    }
    facts["boundsMm"] = _bounds_from_faces(faces)
    facts["factsDigest"] = digest_facts(facts)
    return facts


def _bounds_from_faces(faces):
    boxes = [f.get("boxMm") for f in faces if isinstance(f.get("boxMm"), list) and len(f["boxMm"]) >= 6]
    if not boxes:
        return None
    return {
        "minMm": [min(b[0] for b in boxes), min(b[1] for b in boxes), min(b[2] for b in boxes)],
        "maxMm": [max(b[3] for b in boxes), max(b[4] for b in boxes), max(b[5] for b in boxes)],
    }


def digest_facts(facts):
    body = {k: v for k, v in (facts or {}).items() if k != "factsDigest"}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compact_face_signatures(facts):
    """给 plan 存的轻量面签名（验证候选覆盖率时用）。"""
    out = []
    for f in (facts or {}).get("faces") or []:
        out.append({
            "faceId": f.get("faceId"),
            "surfaceType": f.get("surfaceType"),
            "areaMm2": f.get("areaMm2"),
            "params": f.get("params") or {},
            "normal": f.get("normal"),
            "centerMm": f.get("centerMm"),
        })
    return out


# ---------------------------------------------------------------------------
# M2.1 规则识别
# ---------------------------------------------------------------------------
def _loop_entities(edge, reverse=False):
    """把事实边转成 sw_sketch 可吃的 3D 实体；不支持返回 None。"""
    ctype = edge.get("curveType")
    a, b, mid = edge.get("startMm"), edge.get("endMm"), edge.get("midMm")
    if ctype == "line":
        if not a or not b:
            return None
        return {"type": "line", "from": list(a), "to": list(b)}
    if ctype == "circle":
        center, radius = edge.get("centerMm"), edge.get("radiusMm")
        if edge.get("closed") and center and radius:
            return {"type": "circle", "center": list(center), "diameter": round(radius * 2.0, 4)}
        if a and b and mid:
            return {"type": "arc", "from": list(a), "through": list(mid), "to": list(b)}
    return None


def _flip_entity(ent):
    if ent.get("type") in ("line", "arc"):
        out = dict(ent)
        out["from"], out["to"] = out["to"], out["from"]
        return out
    return ent


def _loop_entities_closed(loop):
    """把环边按端点串成闭合链。

    SolidWorks 的 GetLoops/CoEdge 顺序不保证与 Edge.GetStartVertex 方向一致，
    因此不能按返回顺序硬拼；必须按端点邻近关系贪心串链并在必要时翻转 line/arc。
    """
    edges = loop.get("edges") or []
    if not edges:
        return None, "empty loop"
    raw_ents = []
    for edge in edges:
        ent = _loop_entities(edge)
        if ent is None:
            return None, "unsupported curveType=%s" % edge.get("curveType")
        raw_ents.append(ent)
    if len(edges) == 1:
        if raw_ents[0].get("type") == "circle":
            return raw_ents, None
    remaining = []
    for i, edge in enumerate(edges):
        a, b = edge.get("startMm"), edge.get("endMm")
        if not a or not b:
            return None, "edge missing endpoints"
        remaining.append((list(a), list(b), raw_ents[i]))
    # 固定第一条边作为链头，后续每次选能接上当前末端的一条
    first_a, cur_end, first_ent = remaining.pop(0)
    chain_start = list(first_a)
    entities = [first_ent]
    while remaining:
        best_i = None
        best_rev = False
        best_d = 1e9
        for i, (a, b, ent) in enumerate(remaining):
            da = _vdist(cur_end, a)
            db = _vdist(cur_end, b)
            if da <= 0.1 and da < best_d:
                best_i, best_rev, best_d = i, False, da
            if db <= 0.1 and db < best_d:
                best_i, best_rev, best_d = i, True, db
        if best_i is None:
            return None, "loop not contiguous after %d edge(s)" % len(entities)
        a, b, ent = remaining.pop(best_i)
        if best_rev:
            entities.append(_flip_entity(ent))
            cur_end = a
        else:
            entities.append(ent)
            cur_end = b
    if _vdist(cur_end, chain_start) > 0.1:
        # 允许最后一步整体未闭合；尝试把整条链反向再接一次（首边反向）
        return None, "loop not closed"
    return entities, None


def _inner_loop_circle(loop):
    edges = loop.get("edges") or []
    if len(edges) != 1:
        return None
    e = edges[0]
    if e.get("curveType") != "circle" or not e.get("closed"):
        return None
    if not e.get("centerMm") or not e.get("radiusMm"):
        return None
    return e


def _cap_face(faces, axis_idx, coord):
    cands = []
    for f in faces:
        if f.get("surfaceType") != "plane":
            continue
        p = f.get("params") or {}
        n, pt = p.get("normal"), p.get("pointMm")
        if not n or not pt:
            continue
        if abs(_vdot(n, _WORLD[axis_idx])) < 0.999:
            continue
        if abs(_vdot(pt, _WORLD[axis_idx]) - coord) > 0.1:
            continue
        outers = [l for l in f.get("loops") or [] if l.get("isOuter")]
        if not outers:
            continue
        cands.append(f)
    if not cands:
        return None
    cands.sort(key=lambda x: float(x.get("areaMm2") or 0.0), reverse=True)
    return cands[0]


def _outer_loop(face):
    for loop in face.get("loops") or []:
        if loop.get("isOuter"):
            return loop
    return None


def _loop_bbox2d(loop, axis_idx):
    """环的另外两轴包围盒尺寸，用于核对两个端面外轮廓是否一致。"""
    pts = []
    for e in loop.get("edges") or []:
        c, r = e.get("centerMm"), e.get("radiusMm")
        if e.get("curveType") == "circle" and e.get("closed") and c and r:
            # 整圆只看 start/end/mid 会退化成单点，必须补圆心±半径
            for sign in (-1.0, 1.0):
                pts.append([c[0] + sign * r, c[1], c[2]])
                pts.append([c[0], c[1] + sign * r, c[2]])
            continue
        for key in ("startMm", "endMm", "midMm"):
            p = e.get(key)
            if p:
                pts.append(p)
    if not pts:
        return None
    axes = [i for i in range(3) if i != axis_idx]
    lo = [min(p[i] for p in pts) for i in axes]
    hi = [max(p[i] for p in pts) for i in axes]
    return {"min": lo, "max": hi, "size": [hi[k] - lo[k] for k in range(2)]}


def _recognize_prismatic(facts):
    faces = facts.get("faces") or []
    if not faces:
        return None, [{"code": "REBUILD_EMPTY", "message": "没有可识别的面"}]
    bounds = facts.get("boundsMm") or {}
    bmin, bmax = bounds.get("minMm"), bounds.get("maxMm")
    if not bmin or not bmax:
        return None, [{"code": "REBUILD_NO_BOUNDS", "message": "读不到几何包围盒"}]
    plane_faces = [f for f in faces if f.get("surfaceType") == "plane"]
    if not plane_faces:
        return None, [{"code": "REBUILD_NO_PLANE", "message": "规则首版需要平面端面"}]
    last_reason = []
    for axis_idx in range(3):
        thickness = float(bmax[axis_idx]) - float(bmin[axis_idx])
        if thickness <= 1e-4:
            continue
        unit = list(_WORLD[axis_idx])
        cap_min = _cap_face(faces, axis_idx, bmin[axis_idx])
        cap_max = _cap_face(faces, axis_idx, bmax[axis_idx])
        if cap_min is None or cap_max is None:
            last_reason = [{"code": "REBUILD_CAP_MISSING",
                            "message": "轴 %s 端面缺失" % _AXIS_NAME[axis_idx]}]
            continue
        lo_loop = _outer_loop(cap_min)
        ho_loop = _outer_loop(cap_max)
        ob1 = _loop_bbox2d(lo_loop, axis_idx)
        ob2 = _loop_bbox2d(ho_loop, axis_idx)
        if not ob1 or not ob2 or any(abs(ob1["size"][k] - ob2["size"][k]) > 0.2 for k in range(2)):
            last_reason = [{"code": "REBUILD_CAP_PROFILE_MISMATCH",
                            "message": "轴 %s 两端面外轮廓不一致" % _AXIS_NAME[axis_idx]}]
            continue
        # 检查其余面型：只允许平行侧壁平面、垂直端面平面、平行轴圆柱面
        bad = []
        for f in faces:
            if f is cap_min or f is cap_max:
                continue
            st = f.get("surfaceType")
            p = f.get("params") or {}
            if st == "plane":
                n = p.get("normal")
                if not n:
                    bad.append(f)
                    continue
                d = abs(_vdot(n, unit))
                if d > 0.05 and d < 0.999:
                    bad.append(f)
                continue
            if st == "cylinder":
                ax = p.get("axis")
                if not ax or abs(_vdot(ax, unit)) < 0.999:
                    bad.append(f)
                continue
            bad.append(f)
        if bad:
            last_reason = [{"code": "UNSUPPORTED_SURFACE",
                            "message": "轴 %s 存在首版不支持的侧面/曲面：%s" % (
                                _AXIS_NAME[axis_idx],
                                ", ".join(sorted({str(x.get("surfaceType")) for x in bad})))}]
            continue
        outer_entities, err = _loop_entities_closed(lo_loop)
        if err:
            last_reason = [{"code": "UNSUPPORTED_PROFILE_CURVE",
                            "message": "端面外轮廓无法转草图：%s" % err}]
            continue
        # 端面内环 = 孔口
        holes = []
        for cap_side, cap_face, cap_coord in (
            ("min", cap_min, float(bmin[axis_idx])),
            ("max", cap_max, float(bmax[axis_idx])),
        ):
            for loop in cap_face.get("loops") or []:
                if loop.get("isOuter"):
                    continue
                ce = _inner_loop_circle(loop)
                if ce is None:
                    last_reason = [{"code": "UNSUPPORTED_HOLE_PROFILE",
                                    "message": "端面内环不是单圆（轴 %s）" % _AXIS_NAME[axis_idx]}]
                    holes = None
                    break
                holes.append({
                    "capSide": cap_side,
                    "capFace": cap_face,
                    "capCoord": cap_coord,
                    "centerMm": list(ce["centerMm"]),
                    "radiusMm": float(ce["radiusMm"]),
                })
            if holes is None:
                break
        if holes is None:
            continue
        cyls = [f for f in faces if f.get("surfaceType") == "cylinder"]
        cut_features = []
        emitted_cyls = set()
        hole_ok = True
        for hole in holes:
            center = hole["centerMm"]
            r = hole["radiusMm"]
            match = []
            for cf in cyls:
                cp = cf.get("params") or {}
                if not cp.get("axis") or abs(_vdot(cp["axis"], unit)) < 0.999:
                    continue
                if abs(float(cp.get("radiusMm") or 0.0) - r) > 0.1:
                    continue
                # 轴向线到孔心距离
                origin = cp.get("originMm")
                if not origin:
                    continue
                if _line_distance(origin, cp["axis"], center, unit) > 0.15:
                    continue
                box = cf.get("boxMm")
                if not box:
                    continue
                ca, cb = box[axis_idx], box[axis_idx + 3]
                if hole["capSide"] == "min":
                    if abs(ca - hole["capCoord"]) > 0.15:
                        continue
                    span = cb - hole["capCoord"]
                    dir_vec = list(unit)
                    through = abs(cb - bmax[axis_idx]) <= 0.15
                else:
                    if abs(cb - hole["capCoord"]) > 0.15:
                        continue
                    span = hole["capCoord"] - ca
                    dir_vec = [-x for x in unit]
                    through = abs(ca - bmin[axis_idx]) <= 0.15
                if span <= 0.05:
                    continue
                match.append((cf, span, through, dir_vec))
            if len(match) != 1:
                last_reason = [{"code": "UNSUPPORTED_HOLE_TOPOLOGY",
                                "message": "孔 R%s 匹配到 %d 个圆柱面（首版只支持简单通孔/盲孔）"
                                           % (r, len(match))}]
                hole_ok = False
                break
            cf, span, through, dir_vec = match[0]
            # 通孔在两端面各有一个内环，共用同一个圆柱面：只发射一刀
            if cf.get("faceId") in emitted_cyls:
                continue
            emitted_cyls.add(cf.get("faceId"))
            circle_ent = {"type": "circle", "center": list(center), "diameter": round(r * 2.0, 4)}
            cut_features.append({
                "op": "cut",
                "role": "hole",
                "planeRef": {
                    "kind": "face",
                    "pointMm": list(hole["capFace"].get("centerMm") or center),
                    "normalMm": list(hole["capFace"].get("normal") or unit),
                },
                "profile": {"outer": [], "inner": [[circle_ent]]},
                "depthMm": round(span, 4),
                "throughAll": bool(through),
                "direction": dir_vec,
                "sourceFaceIds": [cf.get("faceId")],
                "hole": {"centerMm": center, "radiusMm": r, "cap": hole["capSide"]},
            })
        if not hole_ok:
            continue
        # 盲孔底：需要有同高度平面（洞底），否则可能把台阶/通孔端误认
        bottom_ids = set()
        for cf in cut_features:
            if cf.get("throughAll"):
                continue
            center = cf["hole"]["centerMm"]
            cap_coord = (bmin if cf["hole"]["cap"] == "min" else bmax)[axis_idx]
            end_coord = cap_coord + cf["direction"][axis_idx] * cf["depthMm"]
            end_center = _vadd(center, _vmul(cf["direction"], cf["depthMm"]))
            found_bottom = None
            for f in plane_faces:
                if f is cap_min or f is cap_max:
                    continue
                p = f.get("params") or {}
                n, pt = p.get("normal"), p.get("pointMm")
                if not n or not pt or abs(_vdot(n, unit)) < 0.999:
                    continue
                if abs(_vdot(pt, unit) - end_coord) > 0.15:
                    continue
                box = f.get("boxMm")
                if box and all(box[k] - 0.15 <= end_center[k] <= box[k + 3] + 0.15 for k in range(3)):
                    found_bottom = f
                    break
            if found_bottom is None:
                last_reason = [{"code": "UNSUPPORTED_BLIND_HOLE",
                                "message": "盲孔底缺少对应平面，拒绝猜深度"}]
                cut_features = None
                break
            bottom_ids.add(found_bottom.get("faceId"))
        if cut_features is None:
            continue
        # 残余面检查：除孔圆柱/外轮廓圆柱外，不允许未解释的圆柱面或内部台阶平面
        outer_edges = lo_loop.get("edges") or []
        outer_circle = None
        if len(outer_edges) == 1 and outer_edges[0].get("curveType") == "circle" \
                and outer_edges[0].get("closed"):
            outer_circle = (outer_edges[0].get("centerMm"), float(outer_edges[0].get("radiusMm") or 0.0))
        hole_cyls = {fid for cf in cut_features for fid in (cf.get("sourceFaceIds") or [])}
        unexplained = []
        for cf in cyls:
            if cf.get("faceId") in hole_cyls:
                continue
            cp = cf.get("params") or {}
            r = float(cp.get("radiusMm") or 0.0)
            origin = cp.get("originMm")
            ok_outer = bool(outer_circle and origin and abs(r - outer_circle[1]) <= 0.1
                            and _line_distance(origin, cp.get("axis") or unit, outer_circle[0], unit) <= 0.15)
            if not ok_outer:
                unexplained.append(cf.get("faceId"))
        for f in plane_faces:
            if f is cap_min or f is cap_max or f.get("faceId") in bottom_ids:
                continue
            n = (f.get("params") or {}).get("normal")
            pt = (f.get("params") or {}).get("pointMm")
            if not n or not pt or abs(_vdot(n, unit)) < 0.999:
                continue
            coord = float(_vdot(pt, unit))
            if min(abs(coord - bmin[axis_idx]), abs(coord - bmax[axis_idx])) <= 0.15:
                continue
            unexplained.append(f.get("faceId"))
        if unexplained:
            last_reason = [{"code": "UNSUPPORTED_STEPPED_BODY",
                            "message": "存在未解释的圆柱/台阶面 %s；首版棱柱规则只支持单段拉伸+简单孔"
                                       % ",".join(str(x) for x in unexplained[:6])}]
            continue
        # 基础平面基准选择：z→front / y→top / x→right
        base_name = ("right", "top", "front")[axis_idx]
        offset = float(bmin[axis_idx])
        base_feature = {
            "op": "extrude",
            "role": "base",
            "planeRef": {"kind": "base", "base": base_name, "offsetMm": round(offset, 4)},
            "profile": {"outer": outer_entities, "inner": []},
            "depthMm": round(thickness, 4),
            "throughAll": False,
            "direction": list(unit),
            "sourceFaceIds": [cap_min.get("faceId"), cap_max.get("faceId")],
        }
        features = [base_feature] + cut_features
        return {
            "schema": M2_PLAN_SCHEMA,
            "status": "ready",
            "kind": "prismatic",
            "axis": _AXIS_NAME[axis_idx],
            "features": features,
            "summary": {
                "featureCount": len(features),
                "holeCount": len(cut_features),
                "extentMm": round(thickness, 4),
            },
        }, []
    return None, last_reason or [{"code": "UNSUPPORTED_FEATURE",
                                  "message": "未匹配到首版支持的棱柱拉伸体"}]


def _axis_plane_name(axis_idx):
    # 过轴的草图平面：Z→右视(x=0)，X→前视(z=0)，Y→右视(x=0)
    return ("front", "right", "right")[axis_idx]


def _revolve_model_point(axis_idx, radial, axial):
    if axis_idx == 2:
        return [0.0, round(radial, 4), round(axial, 4)]
    if axis_idx == 0:
        return [round(axial, 4), round(radial, 4), 0.0]
    return [0.0, round(axial, 4), round(radial, 4)]


def _recognize_revolve(facts):
    faces = facts.get("faces") or []
    if not faces:
        return None, []
    types = sorted({str(f.get("surfaceType")) for f in faces})
    if any(t not in ("plane", "cylinder") for t in types):
        return None, [{"code": "UNSUPPORTED_SURFACE",
                       "message": "回转体首版只支持平面+圆柱面，当前面型：%s" % ",".join(types)}]
    cyls = [f for f in faces if f.get("surfaceType") == "cylinder"]
    if not cyls:
        return None, [{"code": "REBUILD_NO_AXIS",
                       "message": "没有圆柱面，无法确定回转轴线"}]
    for axis_idx in range(3):
        unit = list(_WORLD[axis_idx])
        if any(not (f.get("params") or {}).get("axis") or
               abs(_vdot((f.get("params") or {}).get("axis"), unit)) < 0.999 for f in cyls):
            continue
        ax_origin = (cyls[0].get("params") or {}).get("originMm")
        if not ax_origin:
            continue
        # 共轴 + 轴线过原点（首版限制，保证草图落在标准基准面上）
        if _line_distance([0.0, 0.0, 0.0], unit, ax_origin, unit) > 0.05:
            continue
        if any(_line_distance(ax_origin, unit,
                              (f.get("params") or {}).get("originMm") or ax_origin, unit) > 0.15
               for f in cyls):
            continue
        planes = [f for f in faces if f.get("surfaceType") == "plane"]
        bounds0 = facts.get("boundsMm") or {}
        bmin0, bmax0 = bounds0.get("minMm"), bounds0.get("maxMm")
        if not bmin0 or not bmax0:
            continue
        z0, z1 = float(bmin0[axis_idx]), float(bmax0[axis_idx])
        bad_plane = []
        for f in planes:
            p = f.get("params") or {}
            n = p.get("normal")
            pt = p.get("pointMm")
            if not n or not pt or abs(_vdot(n, unit)) < 0.999:
                bad_plane.append(f)
                continue
            # 端面（轴向最外端）有内环 = 通孔/内腔，首版回转不支持
            coord = float(_vdot(pt, unit))
            if min(abs(coord - z0), abs(coord - z1)) <= 0.1:
                for loop in f.get("loops") or []:
                    if not loop.get("isOuter"):
                        bad_plane.append(f)
                        break
        if bad_plane:
            continue
        if z1 - z0 <= 1e-4:
            continue
        intervals = []
        for f in cyls:
            cp = f.get("params") or {}
            r = float(cp.get("radiusMm") or 0.0)
            box = f.get("boxMm")
            if r <= 0 or not box:
                continue
            a, b = float(box[axis_idx]), float(box[axis_idx + 3])
            if b - a <= 1e-4:
                continue
            intervals.append((max(z0, a), min(z1, b), r))
        if not intervals:
            continue
        cuts_z = sorted({round(z0, 4), round(z1, 4)} |
                        {round(x, 4) for a, b, _r in intervals for x in (a, b)
                         if z0 - 0.1 <= x <= z1 + 0.1})
        segments = []
        for i in range(len(cuts_z) - 1):
            za, zb = cuts_z[i], cuts_z[i + 1]
            if zb - za <= 1e-4:
                continue
            midz = (za + zb) / 2.0
            radii = [r for a, b, r in intervals if a <= midz <= b]
            if not radii:
                segments = []
                break
            r = max(radii)
            if segments and abs(segments[-1][2] - r) < 0.05:
                segments[-1] = (segments[-1][0], zb, r)
            else:
                segments.append((za, zb, r))
        if not segments:
            continue
        # 生成半剖轮廓（r-轴向平面）：底轴心→外径→沿台阶→顶轴心→闭合
        pts = [(0.0, segments[0][0])]
        first_r = segments[0][2]
        pts.append((first_r, segments[0][0]))
        for i, (a, b, r) in enumerate(segments):
            if i == 0:
                pts.append((r, b))
            else:
                prev_r = segments[i - 1][2]
                if abs(prev_r - r) > 0.05:
                    pts.append((prev_r, a))
                    pts.append((r, a))
                pts.append((r, b))
        pts.append((0.0, segments[-1][1]))
        # 去重相邻重复点
        clean = []
        for r, a in pts:
            if not clean or abs(clean[-1][0] - r) > 1e-5 or abs(clean[-1][1] - a) > 1e-5:
                clean.append((r, a))
        if len(clean) < 3:
            continue
        entities = []
        for i in range(len(clean)):
            p1 = _revolve_model_point(axis_idx, *clean[i])
            p2 = _revolve_model_point(axis_idx, *clean[(i + 1) % len(clean)])
            if _vdist(p1, p2) <= 1e-5:
                continue
            entities.append({"type": "line", "from": p1, "to": p2})
        axis_p1 = _revolve_model_point(axis_idx, 0.0, z0 - 1.0)
        axis_p2 = _revolve_model_point(axis_idx, 0.0, z1 + 1.0)
        entities.append({"type": "centerline", "from": axis_p1, "to": axis_p2})
        feature = {
            "op": "revolve",
            "role": "base",
            "planeRef": {"kind": "base", "base": _axis_plane_name(axis_idx), "offsetMm": 0.0},
            "profile": {"outer": entities, "inner": []},
            "angleDeg": 360.0,
            "sourceFaceIds": [f.get("faceId") for f in faces],
        }
        return {
            "schema": M2_PLAN_SCHEMA,
            "status": "ready",
            "kind": "revolved",
            "axis": _AXIS_NAME[axis_idx],
            "features": [feature],
            "summary": {"featureCount": 1, "holeCount": 0,
                        "extentMm": round(z1 - z0, 4)},
        }, []
    return None, [{"code": "UNSUPPORTED_FEATURE",
                   "message": "未匹配到首版支持的同轴台阶回转体（轴线需过原点且沿世界轴）"}]


def _unsupported_plan(reasons):
    """T58/T11：复杂件超出 M2 规则件范围时明确能力边界与手工等价路径。"""
    reasons = list(reasons or [{
        "code": "UNSUPPORTED_FEATURE",
        "message": "未匹配到首版规则零件（棱柱拉伸或同轴回转体）",
    }])
    return {
        "schema": M2_PLAN_SCHEMA,
        "status": "unsupported",
        "features": [],
        "unsupported": reasons,
        "manualEquivalentRequired": True,
        "capabilityBoundary": {
            "supported": [
                "单实体棱柱拉伸（两端外轮廓一致、侧壁为垂直平面/平行轴圆柱面、圆孔）",
                "同轴台阶回转体（轴线过原点且沿世界轴）",
            ],
            "manualEquivalentRequired": True,
            "note": "复杂件超出 M2 规则件范围；请改走手工等价三步重建（草稿→重建→几何回读），不计入 T58 自动重建样本。",
        },
    }


def recognize(facts):
    if not isinstance(facts, dict):
        return _unsupported_plan([{
            "code": "REBUILD_FACTS_INVALID",
            "message": "facts 不是对象",
        }])
    if int(facts.get("bodyCount") or 0) > 1:
        return _unsupported_plan([{
            "code": "MULTI_BODY_UNSUPPORTED",
            "message": "首版只支持单实体零件",
        }])
    plan, unsupported = _recognize_prismatic(facts)
    if plan is not None:
        plan["unsupported"] = []
        plan["manualEquivalentRequired"] = False
        return plan
    plan2, unsupported2 = _recognize_revolve(facts)
    if plan2 is not None:
        plan2["unsupported"] = []
        plan2["manualEquivalentRequired"] = False
        return plan2
    return _unsupported_plan(unsupported or unsupported2)


# ---------------------------------------------------------------------------
# M2.2 临时文档发射器
# ---------------------------------------------------------------------------
def _sketch_entities_for_feature(feature):
    profile = feature.get("profile") or {}
    if feature.get("op") == "revolve":
        return list(profile.get("outer") or [])
    if feature.get("role") == "base":
        return list(profile.get("outer") or [])
    ents = []
    for group in profile.get("inner") or []:
        ents.extend(list(group or []))
    return ents


def _create_sketch(doc, feature):
    import sw_datum
    import sw_sketch

    ents = _sketch_entities_for_feature(feature)
    if not ents:
        raise SwError("UNSUPPORTED_PROFILE：特征没有可发射的草图实体")
    plane_ref = feature.get("planeRef") or {}
    kind = str(plane_ref.get("kind") or "base").strip().lower()
    if kind == "face":
        res = sw_sketch.sketch_on_face(
            doc,
            point_mm=plane_ref.get("pointMm"),
            normal=plane_ref.get("normalMm"),
            entities=ents,
            coords="model",
        )
    else:
        base = str(plane_ref.get("base") or "front")
        offset = float(plane_ref.get("offsetMm") or 0.0)
        plane_name = base
        if abs(offset) > 0.01:
            ref = sw_datum.ref_plane(doc, on=base, distance_mm=abs(offset), flip=offset < 0)
            plane_name = ref.get("name") or base
        res = sw_sketch.sketch(doc, on=plane_name, entities=ents, coords="model")
    name = str((res or {}).get("name") or "")
    if not name:
        raise SwError("SKETCH_EMIT_FAILED：草图创建后没有返回名称")
    return name, res


def emit_rebuild_plan(sw, rebuild_plan, out_path, overwrite=False):
    """在临时零件文档按 rebuild_plan 发射特征并另存到 out_path。

    临时文档由 sw_document.scratch_part 托管；任一步失败直接丢弃，不留半成品。
    """
    import sw_document
    import sw_feature

    if not isinstance(rebuild_plan, dict) or rebuild_plan.get("status") != "ready":
        raise SwError("UNSUPPORTED_FEATURE：rebuildPlan 未就绪，不能发射")
    features = rebuild_plan.get("features") or []
    if not features:
        raise SwError("UNSUPPORTED_FEATURE：rebuildPlan 没有可发射特征")
    out_path = os.path.abspath(os.path.expanduser(str(out_path)))
    if not overwrite and os.path.exists(out_path):
        raise SwError("OUT_EXISTS：临时重建输出已存在：%s" % out_path)
    parent = os.path.dirname(out_path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    records = []
    with sw_document.scratch_part(sw, kind="part") as doc:
        for idx, feat in enumerate(features, start=1):
            op = str(feat.get("op") or "").strip().lower()
            sketch_name, sketch_res = _create_sketch(doc, feat)
            if op in ("extrude", "cut"):
                cut = feat.get("role") == "cut" or op == "cut"
                end = "through_all" if feat.get("throughAll") else "blind"
                depth = float(feat.get("depthMm") or 1.0)
                if depth <= 0:
                    raise SwError("BAD_REQUEST：特征 %d depthMm 必须为正" % idx)
                res = sw_feature.extrude(
                    doc,
                    sketch_name=sketch_name,
                    depth_mm=depth,
                    end=end,
                    cut=cut,
                    direction=feat.get("direction"),
                    one_way=bool(cut),
                    merge=True,
                )
            elif op == "revolve":
                res = sw_feature.revolve(
                    doc,
                    sketch_name=sketch_name,
                    angle_deg=float(feat.get("angleDeg") or 360.0),
                    cut=False,
                    merge=True,
                )
            else:
                raise SwError("UNSUPPORTED_FEATURE：发射器不支持 op=%r" % op)
            records.append({
                "index": idx,
                "op": op,
                "role": feat.get("role"),
                "sketch": sketch_name,
                "feature": res.get("name") if isinstance(res, dict) else None,
                "result": res if isinstance(res, dict) else None,
            })
        saved = sw_document.save_as(doc, out_path, backup=bool(overwrite))
        if not saved.get("ok"):
            raise SwError("CANDIDATE_SAVE_FAILED：临时重建件另存失败：%s"
                          % (saved.get("error") or saved))
        if not os.path.isfile(out_path):
            raise SwError("CANDIDATE_SAVE_FAILED：另存返回成功但盘上没有文件：%s" % out_path)
    return {
        "ok": True,
        "out": out_path,
        "kind": rebuild_plan.get("kind"),
        "featureCount": len(features),
        "sketchCount": len(features),
        "records": records,
        "bytes": os.path.getsize(out_path) if os.path.isfile(out_path) else 0,
    }


# ---------------------------------------------------------------------------
# M2.3 B-Rep 面覆盖率
# ---------------------------------------------------------------------------
def _match_face_sig(a, b, pos_tol=_POS_TOL, ang_tol_deg=0.5):
    ta, tb = a.get("surfaceType"), b.get("surfaceType")
    if ta != tb:
        return False
    pa, pb = a.get("params") or {}, b.get("params") or {}
    cos_min = math.cos(math.radians(ang_tol_deg))
    if ta == "plane":
        na, nb = pa.get("normal"), pb.get("normal")
        oa, ob = pa.get("pointMm"), pb.get("pointMm")
        if not na or not nb or not oa or not ob:
            return False
        if abs(_vdot(na, nb)) < cos_min:
            return False
        return abs(_vdot(na, _vsub(ob, oa))) <= pos_tol
    if ta == "cylinder":
        aa, ab = pa.get("axis"), pb.get("axis")
        oa, ob = pa.get("originMm"), pb.get("originMm")
        if not aa or not ab or not oa or not ob:
            return False
        if abs(_vdot(aa, ab)) < cos_min:
            return False
        if _line_distance(oa, aa, ob, ab) > pos_tol:
            return False
        return abs(float(pa.get("radiusMm") or 0) - float(pb.get("radiusMm") or 0)) <= pos_tol
    if ta == "cone":
        aa, ab = pa.get("axis"), pb.get("axis")
        oa, ob = pa.get("originMm"), pb.get("originMm")
        if not aa or not ab or not oa or not ob:
            return False
        if abs(_vdot(aa, ab)) < cos_min:
            return False
        if _line_distance(oa, aa, ob, ab) > pos_tol:
            return False
        if abs(float(pa.get("radius1Mm") or 0) - float(pb.get("radius1Mm") or 0)) > pos_tol:
            return False
        return abs(float(pa.get("halfAngleRad") or 0) - float(pb.get("halfAngleRad") or 0)) <= math.radians(ang_tol_deg)
    if ta == "sphere":
        ca, cb = pa.get("centerMm"), pb.get("centerMm")
        if not ca or not cb or _vdist(ca, cb) > pos_tol:
            return False
        return abs(float(pa.get("radiusMm") or 0) - float(pb.get("radiusMm") or 0)) <= pos_tol
    if ta == "torus":
        aa, ab = pa.get("axis"), pb.get("axis")
        ca, cb = pa.get("centerMm"), pb.get("centerMm")
        if not aa or not ab or not ca or not cb:
            return False
        if abs(_vdot(aa, ab)) < cos_min or _vdist(ca, cb) > pos_tol:
            return False
        return (abs(float(pa.get("majorMm") or 0) - float(pb.get("majorMm") or 0)) <= pos_tol
                and abs(float(pa.get("minorMm") or 0) - float(pb.get("minorMm") or 0)) <= pos_tol)
    return False


def face_coverage(source_signatures, candidate_signatures,
                  min_coverage=0.995, pos_tol=_POS_TOL, ang_tol_deg=0.5):
    """双向面积加权面覆盖率：源面被候选解释的比例 + 候选面被源解释的比例。"""
    src = list(source_signatures or [])
    cand = list(candidate_signatures or [])
    used = set()
    unmatched_src = []
    matched_src_area = 0.0
    for s in src:
        area = float(s.get("areaMm2") or 0.0)
        best = None
        for j, c in enumerate(cand):
            if j in used:
                continue
            if not _match_face_sig(s, c, pos_tol=pos_tol, ang_tol_deg=ang_tol_deg):
                continue
            ca = float(c.get("areaMm2") or 0.0)
            score = abs(ca - area) / max(area, 1e-6)
            if best is None or score < best[0]:
                best = (score, j)
        if best is None or best[0] > 0.05:
            unmatched_src.append(s.get("faceId") or s.get("surfaceType"))
            continue
        used.add(best[1])
        matched_src_area += area
    src_total = sum(float(s.get("areaMm2") or 0.0) for s in src)
    cand_total = sum(float(c.get("areaMm2") or 0.0) for c in cand)
    matched_cand_area = sum(float(cand[j].get("areaMm2") or 0.0) for j in used)
    src_cov = (matched_src_area / src_total) if src_total > 0 else 0.0
    cand_cov = (matched_cand_area / cand_total) if cand_total > 0 else 0.0
    unmatched_cand = [cand[j].get("faceId") or cand[j].get("surfaceType")
                      for j in range(len(cand)) if j not in used]
    ok = bool(src) and bool(cand) and src_cov >= min_coverage and cand_cov >= min_coverage
    return {
        "schema": "sw-forge.rebuild-face-coverage.v1",
        "ok": ok,
        "minCoverage": min_coverage,
        "sourceCoverage": round(src_cov, 6),
        "candidateCoverage": round(cand_cov, 6),
        "matchedCount": len(used),
        "sourceFaceCount": len(src),
        "candidateFaceCount": len(cand),
        "sourceAreaMm2": round(src_total, 4),
        "candidateAreaMm2": round(cand_total, 4),
        "unmatchedSource": unmatched_src[:20],
        "unmatchedCandidate": unmatched_cand[:20],
    }
