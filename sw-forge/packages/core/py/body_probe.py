# -*- coding: utf-8 -*-
"""Body 清单、隔离与射线拟合（T60 逆向测量公共内核）。

设计目标（2026-12-29，平板支架复盘）：

* 导入 STL 的多实体可能已经按“一体成型/就位”状态插合，不能只看
  ``solids=3`` 就当成三个并列零件；先给出每个 Body 的 bbox/体积/面数
  与重叠对，提示先隔离再测量。
* 三角平面实体没有可用的圆柱面（``ISurface.IsCylinder`` 为 false），
  孔/轴尺寸用 ``SelectByRay`` 命中面 + ``GetTessTriangles(False)``
  采样后拟合，不依赖解析曲面。
* 所有需要隐藏其它实体的测量都在 ``isolated_bodies`` 里自动
  HideBody / 恢复，避免手工忘了恢复显示态。

本模块的纯几何函数（manifest 汇总、圆/平面拟合、轴孔审计等）不依赖
SolidWorks，可离线回归。
"""

from __future__ import annotations

import contextlib
import math

import numpy as np

import sw_com


# ---------------------------------------------------------------- 基础工具

def _round(value, digits=4):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    r = round(v, digits)
    return 0.0 if r == 0 else r


def _round_vec(vec, digits=4):
    if vec is None:
        return None
    return [_round(x, digits) for x in list(vec)]


def _unit(vec):
    a = np.asarray(vec, dtype=np.float64).reshape(3)
    n = float(np.linalg.norm(a))
    if n <= 1e-12:
        raise sw_com.SwError("BAD_REQUEST：方向向量不能为零")
    return a / n


def _axis_frame(axis):
    """给单位轴构造正交基 (u, v)，满足 u×v=axis 的右手约定。"""
    a = _unit(axis)
    ref = np.array([0.0, 0.0, 1.0]) if abs(a[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    u = np.cross(ref, a)
    if float(np.linalg.norm(u)) < 1e-9:
        u = np.cross(np.array([0.0, 1.0, 0.0]), a)
    u = _unit(u)
    v = _unit(np.cross(a, u))
    return u, v


# ---------------------------------------------------------------- COM 读取

def list_solid_bodies(doc):
    """枚举零件里的实体体（含隐藏）。返回 (bodies, source)。"""
    last_err = None
    for visible in (False, True):
        try:
            raw = sw_com._value(doc, "GetBodies2", 0, visible)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
        if raw is None:
            continue
        if isinstance(raw, (list, tuple)):
            bodies = [b for b in raw if b is not None]
        else:
            bodies = [raw]
        if bodies:
            return bodies, "GetBodies2(0,%s)" % ("False" if not visible else "True")
    if last_err is not None:
        # 失败不抛：调用方在 status 等只读路径里需要降级为 bodyError
        pass
    return [], ""


def _body_name(body, index):
    try:
        name = sw_com._value(body, "Name")
        if name:
            return str(name)
    except Exception:  # noqa: BLE001
        pass
    return "Body%d" % index


def _body_box_mm(body):
    """实体包围盒 [xmin,ymin,zmin,xmax,ymax,zmax] mm（GetBodyBox 包络口径）。"""
    try:
        raw = sw_com._value(body, "GetBodyBox")
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    try:
        vals = [float(v) * 1000.0 for v in raw]
    except (TypeError, ValueError):
        return None
    if len(vals) < 6:
        return None
    return vals[:6]


def _body_volume_mm3(body):
    """IBody2.GetMassProperties(1.0) 的 volume 分量；失败返回 None。"""
    raw = None
    try:
        raw = body.GetMassProperties(1.0)
    except Exception:  # noqa: BLE001
        try:
            raw = sw_com._value(body, "GetMassProperties", 1.0)
        except Exception:  # noqa: BLE001
            raw = None
    if raw is None:
        return None
    try:
        vals = list(raw)
    except TypeError:
        return None
    if len(vals) < 4:
        return None
    try:
        return float(vals[3]) * 1e9
    except (TypeError, ValueError):
        return None


def _body_int_prop(body, name):
    try:
        value = sw_com._value(body, name)
        if callable(value):
            value = value()
        return int(value)
    except Exception:  # noqa: BLE001
        return None


def _body_hidden(body):
    for name in ("IsHidden", "GetHiddenState", "Hidden"):
        try:
            value = sw_com._value(body, name)
            if callable(value):
                value = value()
            return bool(value)
        except Exception:  # noqa: BLE001
            continue
    return None


def _body_type(body):
    try:
        return int(sw_com._value(body, "GetType"))
    except Exception:  # noqa: BLE001
        return None


def _manifest_entry(body, index):
    box = _body_box_mm(body)
    size = None
    if box:
        size = [box[3] - box[0], box[4] - box[1], box[5] - box[2]]
    vol = _body_volume_mm3(body)
    entry = {
        "index": index,
        "name": _body_name(body, index),
        "type": _body_type(body),
        "bboxMm": _round_vec(box),
        "bboxMinMm": _round_vec(box[:3]) if box else None,
        "bboxMaxMm": _round_vec(box[3:6]) if box else None,
        "sizeMm": _round_vec(size),
        "volumeMm3": _round(vol),
        "faceCount": _body_int_prop(body, "GetFaceCount"),
        "vertexCount": _body_int_prop(body, "GetVertexCount"),
        "hidden": _body_hidden(body),
    }
    return entry


# ---------------------------------------------------------------- 重叠/清单

def overlap_pairs(manifest, min_overlap_mm=1e-6):
    """两个 Body 的包围盒重叠对。注意：这是 bbox 重叠，不等于几何干涉，
    但足以在导入多实体时提示“疑似已插合/一体成型”，要求先隔离测量。"""
    items = list(manifest or [])
    pairs = []
    eps = float(min_overlap_mm or 0.0)
    for i in range(len(items)):
        a = items[i]
        ba = a.get("bboxMm")
        if not ba or len(ba) < 6:
            continue
        for j in range(i + 1, len(items)):
            b = items[j]
            bb = b.get("bboxMm")
            if not bb or len(bb) < 6:
                continue
            ext = [min(ba[k + 3], bb[k + 3]) - max(ba[k], bb[k]) for k in range(3)]
            if all(e > eps for e in ext):
                vol = float(ext[0] * ext[1] * ext[2])
                relation = "bbox_overlap"
                a_in_b = all(ba[k] >= bb[k] - 1e-6 and ba[k + 3] <= bb[k + 3] + 1e-6 for k in range(3))
                b_in_a = all(bb[k] >= ba[k] - 1e-6 and bb[k + 3] <= ba[k + 3] + 1e-6 for k in range(3))
                if a_in_b and b_in_a:
                    relation = "same_bbox"
                elif a_in_b:
                    relation = "a_inside_b"
                elif b_in_a:
                    relation = "b_inside_a"
                pairs.append({
                    "aIndex": a.get("index"),
                    "bIndex": b.get("index"),
                    "aName": a.get("name"),
                    "bName": b.get("name"),
                    "overlapExtentMm": _round_vec(ext),
                    "overlapVolumeMm3": _round(vol),
                    "relation": relation,
                    "bboxOnly": True,
                })
    return pairs


def summary_hint(manifest, pairs):
    if not manifest:
        return ""
    if not pairs:
        return "检测到 %d 个实体，包围盒互不重叠。" % len(manifest)
    names = "、".join(
        "%s↔%s" % (p.get("aName"), p.get("bName")) for p in pairs[:4]
    )
    more = "" if len(pairs) <= 4 else " 等 %d 对" % len(pairs)
    return (
        "检测到 %d 个实体、%d 对包围盒重叠（%s%s）。若这是导入 STL 的多实体，"
        "优先怀疑已插合/一体成型状态：先用 body_isolate 或 bodyFilter 隔离单个 Body，"
        "再做射线/截面测量，不要直接把多个实体当并列零件。"
        % (len(manifest), len(pairs), names, more)
    )


def _resolve_indices(manifest, selector):
    if not manifest:
        raise sw_com.SwError("NO_SOLID_BODY：文档里没有实体 Body，无法按 body 选择")
    if selector is None or selector == "" or selector == "*" or selector == "all":
        return [int(item["index"]) for item in manifest]
    raw_items = selector if isinstance(selector, (list, tuple)) else [selector]
    picked = []
    for raw in raw_items:
        if isinstance(raw, dict):
            if raw.get("index") is not None:
                raw = raw.get("index")
            elif raw.get("name"):
                raw = raw.get("name")
        if isinstance(raw, bool):
            raise sw_com.SwError("BAD_REQUEST：body 选择器不能是布尔值")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            idx = int(raw)
            hits = [int(m["index"]) for m in manifest if int(m["index"]) == idx]
        else:
            text = str(raw).strip()
            if text.isdigit():
                idx = int(text)
                hits = [int(m["index"]) for m in manifest if int(m["index"]) == idx]
            else:
                low = text.lower()
                hits = [int(m["index"]) for m in manifest if low in str(m.get("name") or "").lower()]
        if not hits:
            raise sw_com.SwError(
                "BODY_NOT_FOUND：找不到 body=%r；可选：%s"
                % (raw, "; ".join("%s:%s" % (m.get("index"), m.get("name")) for m in manifest))
            )
        for idx in hits:
            if idx not in picked:
                picked.append(idx)
    return picked


def body_manifest(doc, selector=None, min_overlap_mm=1e-6):
    """读取文档的实体 Body 清单、重叠对与隔离提示。"""
    bodies, source = list_solid_bodies(doc)
    items = []
    for i, body in enumerate(bodies):
        entry = _manifest_entry(body, i)
        items.append(entry)
    if selector is not None and selector != "" and selector != "all":
        keep = set(_resolve_indices(items, selector))
        items = [it for it in items if int(it["index"]) in keep]
    pairs = overlap_pairs(items, min_overlap_mm=min_overlap_mm)
    return {
        "source": source or "unavailable",
        "bodyCount": len(items),
        "bodies": items,
        "overlapPairs": pairs,
        "summaryHint": summary_hint(items, pairs),
    }


def select_bodies(doc, selector):
    """返回 (manifest, selected_manifest_entries, selected_body_objects)。"""
    bodies, _src = list_solid_bodies(doc)
    manifest = []
    for i, body in enumerate(bodies):
        manifest.append(_manifest_entry(body, i))
    indices = _resolve_indices(manifest, selector)
    by_index = {int(m["index"]): m for m in manifest}
    selected = [by_index[i] for i in indices]
    objs = [bodies[i] for i in indices if 0 <= i < len(bodies)]
    return manifest, selected, objs


def hide_body(body, hide):
    try:
        body.HideBody(bool(hide))
        return True
    except Exception:  # noqa: BLE001
        return False


@contextlib.contextmanager
def isolated_bodies(doc, selector, restore=True):
    """只显示选中的 Body，退出时恢复进入前的隐藏状态。

    yield: {"manifest":..., "selected":[...], "selectedIndices":[...],
            "hiddenOthers":n, "selectedBodies":[...]}
    """
    bodies, _src = list_solid_bodies(doc)
    if not bodies:
        raise sw_com.SwError("NO_SOLID_BODY：文档里没有实体 Body，无法隔离")
    manifest = [_manifest_entry(b, i) for i, b in enumerate(bodies)]
    indices = _resolve_indices(manifest, selector)
    keep = set(indices)
    before = [_body_hidden(b) for b in bodies]
    changed = 0
    for i, body in enumerate(bodies):
        want_hide = i not in keep
        if before[i] is not None and bool(before[i]) == want_hide:
            continue
        if hide_body(body, want_hide):
            changed += 1
    info = {
        "manifest": manifest,
        "selected": [manifest[i] for i in indices],
        "selectedIndices": indices,
        "hiddenOthers": max(0, len(bodies) - len(indices)),
        "changedCount": changed,
        "selectedBodies": [bodies[i] for i in indices],
        "restored": False,
    }
    try:
        yield info
    finally:
        if restore:
            unknown = [i for i, h in enumerate(before) if h is None]
            for i, body in enumerate(bodies):
                if before[i] is None:
                    hide_body(body, False)
                else:
                    hide_body(body, bool(before[i]))
            info["restored"] = True
            info["restoreHadUnknownPriorState"] = len(unknown)


# ---------------------------------------------------------------- 射线与拟合

def ray_probe(doc, origin_mm, direction, radius_mm=0.05):
    """SelectByRay(TypeWanted=2 面) + GetTessTriangles(False)。

    返回 {"trianglesMm": [[[x,y,z]*3],...], "hitPointMm":..., "distanceMm":...}
    或 None。origin/direction 为模型空间 mm / 无量纲方向。
    """
    o = np.asarray(origin_mm, dtype=np.float64).reshape(3)
    d = _unit(direction)
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    ext = doc.Extension
    try:
        ok = ext.SelectByRay(
            float(o[0]) * 0.001, float(o[1]) * 0.001, float(o[2]) * 0.001,
            float(d[0]), float(d[1]), float(d[2]),
            float(radius_mm) * 0.001, 2, False, 0, 0,
        )
    except Exception:  # noqa: BLE001
        return None
    if not ok:
        return None
    try:
        sm = doc.SelectionManager
        count = int(sm.GetSelectedObjectCount2(-1))
    except Exception:  # noqa: BLE001
        count = 0
    if count <= 0:
        return None
    try:
        obj = sm.GetSelectedObject6(1, -1)
    except Exception:  # noqa: BLE001
        return None
    if obj is None:
        return None
    try:
        raw = sw_com._value(obj, "GetTessTriangles", False)
    except Exception:  # noqa: BLE001
        try:
            raw = obj.GetTessTriangles(False)
        except Exception:  # noqa: BLE001
            raw = None
    if not raw:
        return None
    try:
        # SW2025 实测：GetTessTriangles(False) 返回模型单位 mm（传 True 才是米，
        # 且仅 0.1 mm 粒度）；这里直接按 mm 使用，不能再乘 1000。
        vals = [float(v) for v in raw]
    except (TypeError, ValueError):
        return None
    tris = []
    for i in range(0, len(vals) - 8, 9):
        tris.append([
            [vals[i], vals[i + 1], vals[i + 2]],
            [vals[i + 3], vals[i + 4], vals[i + 5]],
            [vals[i + 6], vals[i + 7], vals[i + 8]],
        ])
    if not tris:
        return None
    best = None
    for tri in tris:
        hit, t = _ray_triangle_hit(o, d, tri)
        if hit is None:
            continue
        if best is None or t < best[1]:
            best = (hit, t)
    if best is None:
        # 退化兜底：取三角面质心在射线上的投影距离
        c = np.mean(np.asarray(tris[0], dtype=np.float64), axis=0)
        t = float(np.dot(c - o, d))
        best = (c, t)
    hit_pt, dist = best
    return {
        "trianglesMm": tris,
        "hitPointMm": [float(x) for x in hit_pt],
        "distanceMm": float(dist),
    }


def _ray_triangle_hit(origin, direction, tri):
    """Möller-Trumbore，返回 (hit_point, t) 或 (None, None)。"""
    v0, v1, v2 = [np.asarray(p, dtype=np.float64) for p in tri]
    e1 = v1 - v0
    e2 = v2 - v0
    p = np.cross(direction, e2)
    det = float(np.dot(e1, p))
    if abs(det) < 1e-12:
        return None, None
    inv = 1.0 / det
    tvec = origin - v0
    u = float(np.dot(tvec, p)) * inv
    if u < -1e-7 or u > 1.0 + 1e-7:
        return None, None
    q = np.cross(tvec, e1)
    v = float(np.dot(direction, q)) * inv
    if v < -1e-7 or u + v > 1.0 + 1e-7:
        return None, None
    t = float(np.dot(e2, q)) * inv
    if t < -1e-7:
        return None, None
    return origin + direction * t, t


def _fit_circle_raw(points):
    pts = np.asarray(points, dtype=np.float64)
    A = np.column_stack([2.0 * pts[:, 0], 2.0 * pts[:, 1], np.ones(len(pts))])
    b = pts[:, 0] ** 2 + pts[:, 1] ** 2
    c, *_ = np.linalg.lstsq(A, b, rcond=None)
    cx, cy = float(c[0]), float(c[1])
    r = math.sqrt(max(0.0, float(c[2]) + cx * cx + cy * cy))
    return cx, cy, r


def _line_fit_2d(points):
    pts = np.asarray(points, dtype=np.float64)
    centroid = np.mean(pts, axis=0)
    if len(pts) < 2:
        return {
            "centroid": centroid, "direction": np.array([1.0, 0.0]),
            "normal": np.array([0.0, 1.0]), "residualMax": 0.0, "span": 0.0,
        }
    centered = pts - centroid
    _, _, vt = np.linalg.svd(centered, full_matrices=False)
    direction = vt[0]
    normal = np.array([-direction[1], direction[0]])
    signed = centered @ normal
    span = float(np.max(centered @ direction) - np.min(centered @ direction))
    return {
        "centroid": centroid,
        "direction": direction,
        "normal": normal,
        "residualMax": float(np.max(np.abs(signed))),
        "span": span,
    }


def _circle_through_three(p0, p1, p2):
    ax, ay = float(p0[0]), float(p0[1])
    bx, by = float(p1[0]), float(p1[1])
    cx_, cy_ = float(p2[0]), float(p2[1])
    d = 2.0 * (ax * (by - cy_) + bx * (cy_ - ay) + cx_ * (ay - by))
    if abs(d) <= 1e-12:
        return None
    ux = ((ax * ax + ay * ay) * (by - cy_) + (bx * bx + by * by) * (cy_ - ay)
          + (cx_ * cx_ + cy_ * cy_) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx_ - bx) + (bx * bx + by * by) * (ax - cx_)
          + (cx_ * cx_ + cy_ * cy_) * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    return ux, uy, r


def _ransac_circle(pts, flat_tol_mm):
    """鲁棒圆拟合：按内点多数投票找主圆，避免防脱筋等局部凸起把最小二乘圆带偏，
    再把正常圆弧点误判成一堆假削平边。返回 (cx, cy, r, inlier_mask) 或 None。

    内点按 |dist - r| <= max(2*flat_tol, 0.05) 判定；削平边/筋点都在圆外侧或内侧
    超出该带宽，不会被算进主圆。采样三元组固定随机种子，结果可复现。
    """
    n = len(pts)
    if n < 3:
        return None
    tol = max(float(flat_tol_mm) * 2.0, 0.05)
    span = float(max(np.ptp(pts[:, 0]), np.ptp(pts[:, 1]), 1e-6))
    max_r = max(50.0, 20.0 * span)
    rng = np.random.default_rng(0)
    best = None
    iters = min(600, max(120, 12 * n))
    for _ in range(iters):
        idx = rng.choice(n, size=3, replace=False)
        cand = _circle_through_three(pts[idx[0]], pts[idx[1]], pts[idx[2]])
        if cand is None:
            continue
        cx0, cy0, r0 = cand
        if not math.isfinite(r0) or r0 <= 1e-6 or r0 > max_r:
            continue
        dist0 = np.hypot(pts[:, 0] - cx0, pts[:, 1] - cy0)
        inl = np.abs(dist0 - r0) <= tol
        cnt = int(inl.sum())
        if cnt < 3:
            continue
        rms = float(np.sqrt(np.mean((dist0[inl] - r0) ** 2)))
        score = (cnt, -rms)
        if best is None or score > best[0]:
            best = (score, cx0, cy0, r0, inl)
    if best is None:
        return None
    _, cx0, cy0, r0, inl = best
    try:
        cx, cy, r = _fit_circle_raw(pts[inl])
    except Exception:  # noqa: BLE001
        cx, cy, r = cx0, cy0, r0
    dist = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy)
    inl2 = np.abs(dist - r) <= tol
    if int(inl2.sum()) >= 3:
        try:
            cx, cy, r = _fit_circle_raw(pts[inl2])
            inl = inl2
        except Exception:  # noqa: BLE001
            pass
    if not math.isfinite(r) or r <= 1e-6 or r > max_r:
        return None
    return cx, cy, r, inl


def fit_circle_2d(points2d, flat_tol_mm=0.02):
    """拟合圆并分离“圆弧 + 削平边”（圆内弦）。

    输入 N×2 采样点；先用 RANSAC 多数内点找主圆（防脱筋/局部凸起会被当离群点，
    不会把圆拉偏、也不会误报多条削平边），再剔除圆内侧的削平边并重拟圆弧。
    随后对内侧点做直线聚类分离平边，输出每条平边的法向/距圆心距离/弦长/残差。
    """
    pts = np.asarray(points2d, dtype=np.float64).reshape(-1, 2)
    pts = np.unique(np.round(pts, 6), axis=0)
    if len(pts) < 3:
        raise ValueError("至少需要 3 个不重合采样点才能拟合")
    robust = _ransac_circle(pts, flat_tol_mm)
    if robust is not None:
        cx, cy, r, active = robust
        # 剔除圆内侧削平边点后再精修一次圆弧
        dist = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy)
        inside = (dist - r) < -float(flat_tol_mm)
        fit_mask = active & (~inside)
        if int(fit_mask.sum()) >= 3:
            try:
                cx2, cy2, r2 = _fit_circle_raw(pts[fit_mask])
                if math.isfinite(r2) and r2 > 1e-6:
                    cx, cy, r = cx2, cy2, r2
                    active = fit_mask
            except Exception:  # noqa: BLE001
                pass
    else:
        active = np.ones(len(pts), dtype=bool)
        cx = cy = r = 0.0
        for _ in range(5):
            cx, cy, r = _fit_circle_raw(pts[active])
            dist = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy)
            inside = (dist - r) < -float(flat_tol_mm)
            if r > max(50.0, 20.0 * float(np.ptp(pts[:, 0]) + np.ptp(pts[:, 1]))):
                break
            new_active = active & (~inside)
            if int(new_active.sum()) < max(3, int(0.25 * len(pts))):
                break
            if np.array_equal(new_active, active):
                break
            active = new_active
    dist_all = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy)
    residual = dist_all - r
    arc_pts = pts[active]
    circle_max_res = float(np.max(np.abs(residual[active]))) if len(arc_pts) else None
    circle_rms_res = float(np.sqrt(np.mean(residual[active] ** 2))) if len(arc_pts) else None
    # 弧段覆盖角
    angles = np.sort(np.arctan2(pts[active, 1] - cy, pts[active, 0] - cx))
    if len(angles) >= 2:
        gaps = np.diff(np.concatenate([angles, [angles[0] + 2.0 * math.pi]]))
        coverage_deg = 360.0 - float(np.degrees(np.max(gaps)))
    else:
        coverage_deg = 0.0
    # 直线判定：圆残差相对半径过大，或半径退化
    span = float(max(np.ptp(pts[:, 0]), np.ptp(pts[:, 1]), 1e-9))
    line_est = _line_fit_2d(pts)
    circle_bad = (
        not math.isfinite(r) or r <= 1e-6 or
        (circle_rms_res is not None and circle_rms_res > 0.18 * span) or
        r > 50.0 * max(span, 1e-6)
    )
    if circle_bad and line_est["residualMax"] <= max(flat_tol_mm * 2.0, 0.05):
        return {
            "shape": "plane",
            "circle": None,
            "flats": [{
                "normal2D": _round_vec(line_est["normal"], 6),
                "distanceFromCenterMm": None,
                "offsetAlongNormalMm": round(float(line_est["centroid"] @ line_est["normal"]), 4),
                "lineDirection2D": _round_vec(line_est["direction"], 6),
                "chordLengthMm": round(line_est["span"], 4),
                "maxResidualMm": round(line_est["residualMax"], 4),
                "pointCount": int(len(pts)),
            }],
            "bounds2D": {
                "uMm": _round_vec([np.min(pts[:, 0]), np.max(pts[:, 0])]),
                "vMm": _round_vec([np.min(pts[:, 1]), np.max(pts[:, 1])]),
            },
            "pointCount": int(len(pts)),
            "arcPointCount": 0,
            "confidence": 0.55,
        }
    inside_mask = residual < -float(flat_tol_mm)
    outlier_tol = max(float(flat_tol_mm) * 3.0, 0.05)
    outlier_mask = residual > outlier_tol
    flats = []
    inside_pts = pts[inside_mask]
    if len(inside_pts) >= 2:
        # 逐条拟合平边：从候选点对生成直线，按容差聚内点，取内点最多的直线后移除再找下一条。
        # 不能直接把所有内侧点做一次 PCA：两条相对的平边（如上下削平）会把主轴拉到
        # 两平边连线方向上，导致法向/距离全错。
        line_tol = max(float(flat_tol_mm) * 2.5, 0.05)
        remaining = inside_pts.copy()
        while len(remaining) >= 2 and len(flats) < 6:
            best = None
            n_rem = len(remaining)
            for i in range(n_rem):
                for j in range(i + 1, n_rem):
                    vec = remaining[j] - remaining[i]
                    nv = float(np.linalg.norm(vec))
                    if nv <= 1e-9:
                        continue
                    direction = vec / nv
                    normal = np.array([-direction[1], direction[0]])
                    signed = remaining @ normal
                    # 以点对所在直线为中心，收集容差内点
                    base = float(remaining[i] @ normal)
                    inl = np.abs(signed - base) <= line_tol
                    if best is None or int(inl.sum()) > int(best[0].sum()):
                        best = (inl, normal)
            if best is None or int(best[0].sum()) < 2:
                break
            inl_mask, normal0 = best
            group_pts = remaining[inl_mask]
            line = _line_fit_2d(group_pts)
            normal = line["normal"]
            direction = line["direction"]
            # 统一法向为正（距离取绝对值，符号只作记录）
            max_res = float(line["residualMax"])
            if max_res > line_tol + 1e-9:
                # 退化情况：丢弃这个内点最少的点，避免死循环
                remaining = remaining[~inl_mask] if int(inl_mask.sum()) == n_rem else remaining[1:]
                continue
            centroid = line["centroid"]
            d = float((centroid - np.array([cx, cy])) @ normal)
            abs_d = abs(d)
            half_chord = math.sqrt(max(r * r - abs_d * abs_d, 0.0))
            proj = (group_pts - np.array([cx, cy])) @ direction
            flats.append({
                "normal2D": _round_vec(normal, 6),
                "distanceFromCenterMm": round(abs_d, 4),
                "signedDistanceMm": round(d, 4),
                "flatHeightFromOppositeMm": round(2.0 * abs_d, 4),
                "chordLengthMm": round(2.0 * half_chord, 4),
                "measuredSpanMm": round(float(np.max(proj) - np.min(proj)), 4),
                "maxResidualMm": round(max_res, 4),
                "pointCount": int(len(group_pts)),
            })
            remaining = remaining[~inl_mask]
    hit_quality = 1.0
    if circle_rms_res is not None:
        hit_quality = 1.0 / (1.0 + circle_rms_res / 0.10)
    coverage_factor = max(0.2, min(1.0, coverage_deg / 180.0))
    confidence = max(0.0, min(1.0, 0.55 * hit_quality + 0.35 * coverage_factor + (0.10 if flats else 0.0)))
    # 再把圆参数换算回圆心
    return {
        "shape": "circle" if not flats else "arc_plus_flat",
        "circle": {
            "center2D": [round(cx, 4), round(cy, 4)],
            "radiusMm": round(r, 4),
            "diameterMm": round(2.0 * r, 4),
            "maxResidualMm": round(circle_max_res, 4) if circle_max_res is not None else None,
            "rmsResidualMm": round(circle_rms_res, 4) if circle_rms_res is not None else None,
            "arcPointCount": int(active.sum()),
            "angleCoverageDeg": round(coverage_deg, 2),
        },
        "flats": flats,
        "bounds2D": {
            "uMm": _round_vec([np.min(pts[:, 0]), np.max(pts[:, 0])]),
            "vMm": _round_vec([np.min(pts[:, 1]), np.max(pts[:, 1])]),
        },
        "pointCount": int(len(pts)),
        "arcPointCount": int(active.sum()),
        "insidePointCount": int(inside_mask.sum()),
        "outlierPointCount": int(outlier_mask.sum()),
        "outlierMaxResidualMm": round(float(np.max(residual[outlier_mask])), 4) if int(outlier_mask.sum()) else 0.0,
        "confidence": round(confidence, 3),
    }


def fit_section_points(points3d, axis_point_mm, axis, flat_tol_mm=0.02):
    """把 3D 采样点投影到垂直 axis 的平面，并做圆/圆弧+平边/平面拟合。"""
    pts = np.asarray(points3d, dtype=np.float64).reshape(-1, 3)
    if len(pts) < 3:
        raise ValueError("至少需要 3 个采样点")
    a = _unit(axis)
    origin = np.asarray(axis_point_mm, dtype=np.float64).reshape(3)
    u, v = _axis_frame(a)
    rel = pts - origin
    pts2 = np.column_stack([rel @ u, rel @ v])
    out = fit_circle_2d(pts2, flat_tol_mm=flat_tol_mm)
    # 把圆心/平边换算到世界坐标：世界点 = along_axis 分量取 axis_point 的轴向投影
    c2 = (out.get("circle") or {}).get("center2D")
    along = float((origin - origin) @ a)
    if c2 is not None:
        center3 = origin + u * c2[0] + v * c2[1] + a * along
        out["centerMm"] = _round_vec(center3)
        out["frame"] = {
            "axis": _round_vec(a, 6),
            "axisPointMm": _round_vec(origin),
            "u": _round_vec(u, 6),
            "v": _round_vec(v, 6),
        }
        for flat in out.get("flats") or []:
            n2 = flat.get("normal2D") or [0, 1]
            flat["normalMm"] = _round_vec(u * n2[0] + v * n2[1], 6)
    return out


def sample_section(doc, selector, axis_point_mm, axis, mode="shaft",
                   samples=24, start_radius_mm=10.0, ray_radius_mm=0.05,
                   axial_offsets=None, flat_tol_mm=0.02):
    """对单个/多个已隔离 Body 做径向射线采样并拟合。"""
    origin = np.asarray(axis_point_mm, dtype=np.float64).reshape(3)
    a = _unit(axis)
    u, v = _axis_frame(a)
    offsets = axial_offsets if axial_offsets is not None else [0.0]
    all_pts = []
    stations = []
    misses = 0
    total = 0
    with isolated_bodies(doc, selector) as iso:
        for off in offsets:
            off = float(off)
            station_origin = origin + a * off
            pts = []
            st_miss = 0
            for k in range(int(samples)):
                ang = 2.0 * math.pi * k / int(samples)
                radial = u * math.cos(ang) + v * math.sin(ang)
                if mode == "hole":
                    o = station_origin
                    d = radial
                elif mode == "shaft":
                    o = station_origin + radial * float(start_radius_mm)
                    d = -radial
                else:
                    raise sw_com.SwError("BAD_REQUEST：sample_section mode 只能是 hole/shaft")
                total += 1
                hit = ray_probe(doc, o, d, radius_mm=ray_radius_mm)
                if hit is None:
                    misses += 1
                    st_miss += 1
                    continue
                pts.append(hit["hitPointMm"])
            if pts:
                all_pts.extend(pts)
                try:
                    fit = fit_section_points(pts, station_origin, a, flat_tol_mm=flat_tol_mm)
                    # 对每个 station，圆心要把轴向偏移加回去
                    if fit.get("centerMm"):
                        fit["centerMm"] = _round_vec(
                            np.asarray(fit["centerMm"]) + a * off
                        )
                    stations.append({
                        "axialOffsetMm": round(off, 4),
                        "hitCount": len(pts),
                        "missCount": st_miss,
                        "fit": fit,
                    })
                except Exception as exc:  # noqa: BLE001
                    stations.append({
                        "axialOffsetMm": round(off, 4),
                        "hitCount": len(pts),
                        "missCount": st_miss,
                        "fitError": str(exc),
                    })
            else:
                stations.append({
                    "axialOffsetMm": round(off, 4),
                    "hitCount": 0,
                    "missCount": st_miss,
                    "fit": None,
                })
        selected_indices = list(iso.get("selectedIndices") or [])
    fit_all = None
    if len(all_pts) >= 3:
        # 多轴向位置的点先按各自轴向偏移抵消再合并拟合（同一截面的话轴向偏移=0）
        pts3 = np.asarray(all_pts, dtype=np.float64)
        if offsets and any(abs(float(o)) > 1e-9 for o in offsets):
            # 合并拟合只对同截面有效；多站时返回主站拟合，不让轴向展开点污染圆
            fit_all = stations[0].get("fit") if stations else None
        else:
            fit_all = fit_section_points(pts3, origin, a, flat_tol_mm=flat_tol_mm)
    return {
        "mode": mode,
        "axis": _round_vec(a, 6),
        "axisPointMm": _round_vec(origin),
        "samplesPerStation": int(samples),
        "stationsCount": len(offsets),
        "raysRequested": total,
        "raysHit": total - misses,
        "raysMissed": misses,
        "hitRate": round((total - misses) / float(total), 4) if total else 0.0,
        "selectedBodyIndices": selected_indices,
        "fit": fit_all,
        "stations": stations,
        "restored": bool(iso.get("restored")),
    }


# ---------------------------------------------------------------- 轴孔配合审计（离线）

def _feature_float(f, *names):
    for name in names:
        if f.get(name) is not None:
            try:
                return float(f[name])
            except (TypeError, ValueError):
                continue
    return None


def _axis_arg(value, default=(1.0, 0.0, 0.0)):
    if value is None:
        return np.asarray(default, dtype=np.float64)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("x", "+x"):
            return np.array([1.0, 0.0, 0.0])
        if low == "-x":
            return np.array([-1.0, 0.0, 0.0])
        if low in ("y", "+y"):
            return np.array([0.0, 1.0, 0.0])
        if low == "-y":
            return np.array([0.0, -1.0, 0.0])
        if low in ("z", "+z"):
            return np.array([0.0, 0.0, 1.0])
        if low == "-z":
            return np.array([0.0, 0.0, -1.0])
        raise sw_com.SwError("BAD_REQUEST：axis 字符串只能是 x/y/z（可带正负号），收到 %r" % value)
    return _unit(value)


def _feature_range(f, center, axis):
    """返回特征沿轴线的标量区间 (lo, hi)，相对 center 沿 axis 的投影。"""
    rng = f.get("rangeMm") or f.get("axisRangeMm")
    if isinstance(rng, (list, tuple)) and len(rng) >= 2:
        lo, hi = float(rng[0]), float(rng[1])
        return (min(lo, hi), max(lo, hi))
    start = f.get("startMm")
    end = f.get("endMm")
    if start is not None and end is not None:
        return (
            min(float(np.dot(np.asarray(start, dtype=np.float64) - center, axis)),
                float(np.dot(np.asarray(end, dtype=np.float64) - center, axis))),
            max(float(np.dot(np.asarray(start, dtype=np.float64) - center, axis)),
                float(np.dot(np.asarray(end, dtype=np.float64) - center, axis))),
        )
    depth = _feature_float(f, "depthMm", "lengthMm", "axialLengthMm")
    if depth is not None:
        start_off = _feature_float(f, "fromCenterMm", "startOffsetMm") or 0.0
        return (min(start_off, start_off + depth), max(start_off, start_off + depth))
    return (0.0, 0.0)


def _normalize_feature(raw, index):
    if not isinstance(raw, dict):
        raise sw_com.SwError("BAD_REQUEST：features[%d] 必须是对象" % index)
    kind = str(raw.get("kind") or raw.get("type") or "").strip().lower()
    if kind in ("pin", "shaft", "轴", "轴头", "轴段"):
        kind = "shaft"
    elif kind in ("hole", "bore", "孔", "轴孔"):
        kind = "hole"
    if kind not in ("hole", "shaft"):
        raise sw_com.SwError("BAD_REQUEST：features[%d].kind 必须是 hole 或 shaft" % index)
    center = raw.get("centerMm") or raw.get("axisPointMm") or raw.get("center")
    if center is None or len(center) < 3:
        raise sw_com.SwError("BAD_REQUEST：features[%d] 缺 centerMm（轴线上的一个点）" % index)
    center = np.asarray(center[:3], dtype=np.float64)
    axis = _axis_arg(raw.get("axis") or raw.get("axisDirectionMm"), (1.0, 0.0, 0.0))
    diameter = _feature_float(raw, "diameterMm", "diameter", "diaMm")
    radius = _feature_float(raw, "radiusMm")
    if diameter is None and radius is not None:
        diameter = 2.0 * radius
    if diameter is None:
        raise sw_com.SwError("BAD_REQUEST：features[%d] 缺 diameterMm 或 radiusMm" % index)
    lo, hi = _feature_range(raw, center, axis)
    max_d = _feature_float(raw, "maxDiameterMm", "ribDiameterMm", "overSizeDiameterMm")
    flat_h = _feature_float(raw, "flatHeightMm", "profileHeightMm")
    return {
        "id": str(raw.get("id") or raw.get("name") or "%s%d" % (kind, index)),
        "kind": kind,
        "body": raw.get("body") or raw.get("bodyName"),
        "center": center,
        "axis": axis,
        "diameterMm": float(diameter),
        "radiusMm": float(diameter) / 2.0,
        "rangeMm": [lo, hi],
        "lengthMm": max(0.0, hi - lo),
        "maxDiameterMm": float(max_d) if max_d is not None else None,
        "flatHeightMm": float(flat_h) if flat_h is not None else None,
    }


def audit_fits(features, axis_tol_deg=2.0, offset_tol_mm=0.1,
               allow_interference=False, max_interference_mm=0.0,
               require_insertion=True):
    """同轴轴-孔配对审计：径向间隙、插入量、孔底余量、过盈区域。"""
    items = [_normalize_feature(f, i) for i, f in enumerate(features or [])]
    holes = [f for f in items if f["kind"] == "hole"]
    shafts = [f for f in items if f["kind"] == "shaft"]
    if not holes and not shafts:
        raise sw_com.SwError("BAD_REQUEST：features 里没有 hole/shaft 可审计")
    axis_cos = math.cos(math.radians(float(axis_tol_deg)))
    pairs = []
    matched_holes = set()
    matched_shafts = set()
    for hi, hole in enumerate(holes):
        for si, shaft in enumerate(shafts):
            if hole.get("body") and shaft.get("body") and hole["body"] != shaft["body"]:
                # 同 body 不算轴孔配合；body 名不同才配对
                pass
            cosang = abs(float(np.dot(hole["axis"], shaft["axis"])))
            angle = math.degrees(math.acos(max(-1.0, min(1.0, cosang))))
            if angle > float(axis_tol_deg) + 1e-9:
                continue
            # 把 shaft 中心投影到 hole 轴线上，计算两轴线的垂直偏距
            delta = shaft["center"] - hole["center"]
            along = float(np.dot(delta, hole["axis"]))
            perp_vec = delta - hole["axis"] * along
            offset = float(np.linalg.norm(perp_vec))
            if offset > float(offset_tol_mm) + 1e-9:
                continue
            # 统一到 hole 轴向的公共坐标系
            h_lo, h_hi = hole["rangeMm"]
            # shaft 的轴向区间换算到 hole.center 投影基准
            s_center_proj = along
            s_lo, s_hi = shaft["rangeMm"]
            if float(np.dot(shaft["axis"], hole["axis"])) < 0:
                s_lo, s_hi = -s_hi, -s_lo
            s_lo += s_center_proj
            s_hi += s_center_proj
            overlap_lo = max(h_lo, s_lo)
            overlap_hi = min(h_hi, s_hi)
            insertion = max(0.0, overlap_hi - overlap_lo)
            radial_clear = (hole["diameterMm"] - shaft["diameterMm"]) / 2.0
            rib_inter = 0.0
            if shaft.get("maxDiameterMm") is not None:
                rib_inter = max(0.0, (shaft["maxDiameterMm"] - hole["diameterMm"]) / 2.0)
            flat_clear = None
            if shaft.get("flatHeightMm") is not None:
                flat_clear = (hole["diameterMm"] - shaft["flatHeightMm"]) / 2.0
            bottom_remain = hole["lengthMm"] - insertion
            radial_inter = max(0.0, -radial_clear)
            worst_inter = max(radial_inter, rib_inter)
            allowed = bool(allow_interference) and worst_inter <= float(max_interference_mm) + 1e-9
            if insertion <= 1e-9 and require_insertion:
                # 同一轴线可能串着多个孔（平板支架下位左右孔同轴），
                # 轴与另一个孔只是共线、没有插入量，不能算配合对。
                continue
            if insertion <= 1e-9:
                status = "coaxial_no_insertion"
            elif radial_clear >= -1e-9 and rib_inter <= 1e-9:
                status = "clearance"
            elif allowed:
                status = "allowed_interference"
            elif radial_inter > 1e-9 or rib_inter > 1e-9:
                status = "interference"
            else:
                status = "clearance"
            pair = {
                "holeId": hole["id"],
                "shaftId": shaft["id"],
                "holeBody": hole.get("body"),
                "shaftBody": shaft.get("body"),
                "axisAngleDeg": round(angle, 4),
                "axisOffsetMm": round(offset, 4),
                "holeDiameterMm": round(hole["diameterMm"], 4),
                "shaftDiameterMm": round(shaft["diameterMm"], 4),
                "radialClearanceMm": round(radial_clear, 4),
                "diametralClearanceMm": round(2.0 * radial_clear, 4),
                "insertionMm": round(insertion, 4),
                "holeLengthMm": round(hole["lengthMm"], 4),
                "holeBottomRemainMm": round(bottom_remain, 4),
                "shaftLengthMm": round(shaft["lengthMm"], 4),
                "radialInterferenceMm": round(radial_inter, 4),
                "ribInterferenceMm": round(rib_inter, 4),
                "flatClearanceMm": round(flat_clear, 4) if flat_clear is not None else None,
                "status": status,
                "allowedInterference": bool(allowed),
            }
            if rib_inter > 0:
                pair["interferenceRegions"] = [{
                    "type": "shaft_max_diameter",
                    "shaftMaxDiameterMm": round(shaft["maxDiameterMm"], 4),
                    "holeDiameterMm": round(hole["diameterMm"], 4),
                    "singleSideInterferenceMm": round(rib_inter, 4),
                }]
            if radial_inter > 0:
                pair["interferenceRegions"] = pair.get("interferenceRegions", []) + [{
                    "type": "diameter",
                    "singleSideInterferenceMm": round(radial_inter, 4),
                }]
            pairs.append((hi, si, pair))
            if insertion > 1e-9:
                matched_holes.add(hi)
                matched_shafts.add(si)
    out_pairs = [p for _, _, p in pairs]
    return {
        "schema": "sw-forge.fit-audit.v1",
        "featureCount": len(items),
        "holeCount": len(holes),
        "shaftCount": len(shafts),
        "pairCount": len(out_pairs),
        "pairs": out_pairs,
        "unmatchedHoles": [holes[i]["id"] for i in range(len(holes)) if i not in matched_holes],
        "unmatchedShafts": [shafts[i]["id"] for i in range(len(shafts)) if i not in matched_shafts],
        "thresholds": {
            "axisTolDeg": float(axis_tol_deg),
            "offsetTolMm": float(offset_tol_mm),
            "allowInterference": bool(allow_interference),
            "maxInterferenceMm": float(max_interference_mm),
        },
        "summary": {
            "clearancePairs": sum(1 for p in out_pairs if p["status"] == "clearance"),
            "allowedInterferencePairs": sum(1 for p in out_pairs if p["status"] == "allowed_interference"),
            "interferencePairs": sum(1 for p in out_pairs if p["status"] == "interference"),
            "noInsertionPairs": sum(1 for p in out_pairs if p["status"] == "coaxial_no_insertion"),
        },
    }


# ---------------------------------------------------------------- 共用导出

__all__ = [
    "list_solid_bodies",
    "body_manifest",
    "select_bodies",
    "isolated_bodies",
    "overlap_pairs",
    "summary_hint",
    "ray_probe",
    "fit_circle_2d",
    "fit_section_points",
    "sample_section",
    "audit_fits",
]
