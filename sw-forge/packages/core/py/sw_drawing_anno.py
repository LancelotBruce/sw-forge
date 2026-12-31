"""SolidWorks 工程图二维拾取、尺寸、公差与符号标注（sw_com 拆分模块）。"""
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
    DOC_TYPE_NAMES,
    SW_DOC_DRAWING,
    SwError,
    _doc_type,
    _selection_count,
    _value,
    connect,
    empty_dispatch,
    select_by_id2,
)
from sw_drawing import (
    DWG_DIM_MAKERS,
    DWG_VISIBLE_TYPES,
    PREF_INPUT_DIM_ON_CREATE,
    SW_SEL_EDGES,
    SW_SEL_SKETCHSEGS,
    SW_SEL_VERTICES,
    VIEW_TYPE_NAMES,
    VIEW_TYPE_SHEET,
    _dwg_log,
    _mt_map,
    _view_find,
    _view_meta,
    _view_outline_mm,
    _view_transform,
    _xyz_mm,
    drawing_views,
)
import drawing_dim_text
import drawing_dim_layout
import drawing_layout_fit

# 最近一次 drawing_pick 的 (文档, 视图, 类型) → index → 实体指纹。
# 2026-12-26 实机：未激活视图时 GetVisibleEntities2 可能读到旧边表；视图激活/重建
# 后边数 35→31、顺序也变，调用方刚 pick 拿到的 index 立刻错位。这里缓存实体指纹，
# `_dwg_target` 按 index 解析时优先用 entityId / 几何签名追回同一条边。
_PICK_INDEX_CACHE: dict[tuple[str, str, str], dict[int, dict[str, Any]]] = {}
_PICK_INDEX_CACHE_ORDER: list[tuple[str, str, str]] = []
_PICK_INDEX_CACHE_MAX = 32
_PICK_GEOM_KEYS = ("entityType", "ptsMm", "modelPtsMm", "lengthMm", "dir",
                   "circle", "radiusMm")


def _pick_doc_key(drw) -> str:
    raw = ""
    for getter in ("GetPathName", "GetTitle"):
        try:
            val = _value(drw, getter)
        except Exception:  # noqa: BLE001
            continue
        if val:
            raw = str(val).strip()
            if raw:
                break
    return os.path.normcase(raw)


def _pick_cache_put(drw, view_name: str, kind: str,
                    entries: dict[int, dict[str, Any]]) -> None:
    doc_key = _pick_doc_key(drw)
    if not doc_key:
        return
    key = (doc_key, str(view_name), str(kind).upper())
    _PICK_INDEX_CACHE[key] = entries
    try:
        _PICK_INDEX_CACHE_ORDER.remove(key)
    except ValueError:
        pass
    _PICK_INDEX_CACHE_ORDER.append(key)
    while len(_PICK_INDEX_CACHE_ORDER) > _PICK_INDEX_CACHE_MAX:
        old = _PICK_INDEX_CACHE_ORDER.pop(0)
        _PICK_INDEX_CACHE.pop(old, None)


def _pick_cache_get(drw, view_name: str, kind: str, index: int):
    if drw is None:
        return None
    key = (_pick_doc_key(drw), str(view_name), str(kind).upper())
    entries = _PICK_INDEX_CACHE.get(key) or {}
    return entries.get(int(index))


def _pick_entry_from_row(row: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    if row.get("entityId") is not None:
        entry["entityId"] = row.get("entityId")
    for key in _PICK_GEOM_KEYS:
        if row.get(key) is not None:
            entry[key] = row.get(key)
    return entry


def _active_view_name(drw) -> str:
    try:
        cur = _value(drw, "ActiveDrawingView")
        return str(_value(cur, "Name") or "") if cur is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _activate_view(drw, view_name: str) -> bool:
    """切到目标视图（读边表前调用，确保 SW 已刷新该视图的可见实体）。"""
    if not view_name or _active_view_name(drw) == view_name:
        return False
    try:
        _value(drw, "ActivateView", view_name)
        return True
    except Exception:  # noqa: BLE001
        return False


def _pick_geo_matches(geo: dict[str, Any], cached: dict[str, Any],
                      tol: float = 0.05) -> bool:
    """当前边与上次 pick 指纹是否同一条（端点按无序比较，容差 mm）。"""
    if not geo or not cached:
        return False
    for key in ("entityType", "dir", "circle"):
        if cached.get(key) is not None and geo.get(key) != cached.get(key):
            return False
    for key in ("lengthMm", "radiusMm"):
        if cached.get(key) is not None:
            cur = geo.get(key)
            if cur is None or abs(float(cur) - float(cached[key])) > tol:
                return False

    def _pt_close(a, b) -> bool:
        return (len(a) >= 2 and len(b) >= 2
                and abs(float(a[0]) - float(b[0])) <= tol
                and abs(float(a[1]) - float(b[1])) <= tol
                and (len(a) < 3 or len(b) < 3
                     or abs(float(a[2]) - float(b[2])) <= tol))

    for key in ("ptsMm", "modelPtsMm"):
        want = cached.get(key)
        if want is None:
            continue
        cur = geo.get(key)
        if not cur or len(cur) != len(want):
            return False
        if len(want) == 1:
            if not _pt_close(cur[0], want[0]):
                return False
        else:
            fwd = all(_pt_close(cur[i], want[i]) for i in range(len(want)))
            rev = all(_pt_close(cur[-1 - i], want[i]) for i in range(len(want)))
            if not (fwd or rev):
                return False
    return True


def _visible_entities(view, kind: str) -> list:
    """取视图可见实体。

    装配体工程图按 `IView.GetVisibleComponents()` 逐组件调用
    `GetVisibleEntities2(comp, type)`；零件视图或取不到组件时退回
    `GetVisibleEntities2(空DISPATCH, type)`（首参必须封装 VT_DISPATCH 空值，
    传 None 会 DISP_E_TYPEMISMATCH）。返回的是**模型空间**实体，坐标要再投影。
    """
    code = DWG_VISIBLE_TYPES.get(str(kind or "").upper())
    if code is None:
        raise SwError("BAD_REQUEST：types 只认 %s（收到 %r）"
                      % ("/".join(DWG_VISIBLE_TYPES), kind))
    # 装配体工程图：GetVisibleEntities2(Nothing, code) 只返回顶层/首个组件的边，
    # 其余零件（如销轴）虽然在视图里可见，却不在边表里，导致按点选不中、
    # 球标/尺寸漏件。逐一遍历 IView.GetVisibleComponents() 并按组件取可见实体。
    comps = None
    try:
        comps = _value(view, "GetVisibleComponents")
    except Exception:  # noqa: BLE001
        comps = None
    if comps is not None and not isinstance(comps, (list, tuple)):
        comps = [comps]
    if comps:
        out = []
        seen_ids = set()
        first_err = None
        for comp in comps:
            if comp is None:
                continue
            try:
                raw = _value(view, "GetVisibleEntities2", comp, code)
            except Exception as exc:  # noqa: BLE001
                if first_err is None:
                    first_err = exc
                continue
            if raw is None:
                continue
            items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
            for e in items:
                if e is None or isinstance(e, (int, float, str, bool)):
                    continue
                try:
                    eid = _entity_id(e)
                except Exception:  # noqa: BLE001
                    eid = None
                if eid:
                    if eid in seen_ids:
                        continue
                    seen_ids.add(eid)
                out.append(e)
        if out:
            return out
        if first_err is not None:
            raise SwError("PICK_FAILED：GetVisibleEntities2(%s) 失败（%s: %s）"
                          % (kind, type(first_err).__name__, str(first_err)[:120]))
    try:
        raw = _value(view, "GetVisibleEntities2", empty_dispatch(), code)
    except Exception as exc:  # noqa: BLE001
        raise SwError("PICK_FAILED：GetVisibleEntities2(%s) 失败（%s: %s）"
                      % (kind, type(exc).__name__, str(exc)[:120]))
    if raw is None:
        return []
    items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    return [e for e in items
            if e is not None and not isinstance(e, (int, float, str, bool))]


def _curve_circle_mm(entity):
    """边是不是圆/弧 → {"radiusMm", "centerMm"}；不是圆返回 None。"""
    try:
        curve = _value(entity, "GetCurve")
    except Exception:  # noqa: BLE001
        return None
    if curve is None:
        return None
    try:
        if not bool(_value(curve, "IsCircle")):
            return None
    except Exception:  # noqa: BLE001
        return None
    params = None
    for key in ("CircleParams", "get_CircleParams"):
        try:
            params = _value(curve, key)
            break
        except Exception:  # noqa: BLE001
            params = None
    if not params:
        return {"radiusMm": None, "centerMm": None}
    try:
        vals = [float(v) for v in list(params)]
    except Exception:  # noqa: BLE001
        return {"radiusMm": None, "centerMm": None}
    # ICurve.CircleParams 布局：center(3) + axis(3) + radius(1)，单位米
    radius = vals[6] * 1000.0 if len(vals) >= 7 else (
        vals[3] * 1000.0 if len(vals) >= 4 else None)
    center = ([round(vals[0] * 1000.0, 4), round(vals[1] * 1000.0, 4),
               round(vals[2] * 1000.0, 4)] if len(vals) >= 3 else None)
    axis = None
    if len(vals) >= 7:
        axis = [round(vals[3], 6), round(vals[4], 6), round(vals[5], 6)]
    return {"radiusMm": radius, "centerMm": center, "axis": axis}


def _entity_geom(entity, xform, scale: float = 1.0) -> dict[str, Any]:
    """IEntity → 图纸几何（端点懒解析；边 ≈121ms/条，顶点几乎免费）。"""
    info: dict[str, Any] = {"entityType": None, "ptsMm": None, "modelPtsMm": None,
                            "lengthMm": None, "dir": None, "circle": False,
                            "radiusMm": None, "centerMm": None,
                            "centerModelMm": None, "circleAxisModel": None}
    try:
        etype = int(_value(entity, "GetType"))
    except Exception:  # noqa: BLE001
        etype = 0
    info["entityType"] = etype

    def _proj(p):
        return _mt_map(xform, p) if xform else p

    if etype == SW_SEL_VERTICES:
        try:
            p = _xyz_mm(_value(entity, "GetPoint"))
            info["modelPtsMm"] = [[round(v, 4) for v in p]]
            s = _proj(p)
            info["ptsMm"] = [[round(s[0], 4), round(s[1], 4)]]
            info["lengthMm"] = 0.0
        except Exception:  # noqa: BLE001
            pass
        return info

    if etype in (SW_SEL_EDGES, SW_SEL_SKETCHSEGS):
        p1 = p2 = None
        if etype == SW_SEL_EDGES:
            try:
                v1 = _value(entity, "GetStartVertex")
                v2 = _value(entity, "GetEndVertex")
                if v1 is not None:
                    p1 = _xyz_mm(_value(v1, "GetPoint"))
                if v2 is not None:
                    p2 = _xyz_mm(_value(v2, "GetPoint"))
            except Exception:  # noqa: BLE001
                p1 = p2 = None
        else:
            # 草图段：只有 ISketchLine/ISketchArc 才有 GetStartPoint/GetEndPoint
            try:
                p1 = _xyz_mm(_value(entity, "GetStartPoint"))
                p2 = _xyz_mm(_value(entity, "GetEndPoint"))
            except Exception:  # noqa: BLE001
                p1 = p2 = None
        if p1 is not None and p2 is not None:
            a, b = _proj(p1), _proj(p2)
            s1 = [round(a[0], 4), round(a[1], 4)]
            s2 = [round(b[0], 4), round(b[1], 4)]
            info["ptsMm"] = [s1, s2]
            info["modelPtsMm"] = [[round(v, 4) for v in p1], [round(v, 4) for v in p2]]
            dx, dy = s2[0] - s1[0], s2[1] - s1[1]
            info["lengthMm"] = round(math.hypot(dx, dy), 4)
            info["dir"] = "h" if abs(dx) >= abs(dy) else "v"
        circ = _curve_circle_mm(entity)
        if circ:
            info["circle"] = True
            if circ.get("radiusMm") is not None:
                info["radiusMm"] = round(float(circ["radiusMm"]) * float(scale or 1.0), 4)
            center_model = circ.get("centerMm")
            if center_model:
                info["centerModelMm"] = [round(float(v), 4) for v in center_model[:3]]
                cs = _proj(center_model)
                info["centerMm"] = [round(cs[0], 4), round(cs[1], 4)]
            if circ.get("axis"):
                info["circleAxisModel"] = [round(float(v), 6) for v in circ["axis"][:3]]
    return info


def _entity_id(entity):
    """实体句柄（边才有 GetID；拿不到就 None，不编造）。"""
    try:
        return int(_value(entity, "GetID"))
    except Exception:  # noqa: BLE001
        return None


def _seg_dist2d(p, a, b) -> float:
    """点到线段距离（mm，二维）。"""
    px, py = float(p[0]), float(p[1])
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    dx, dy = bx - ax, by - ay
    if abs(dx) < 1e-12 and abs(dy) < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + dx * t), py - (ay + dy * t))


def _pick_point_dist(geo, point, prefer_center: bool = False):
    """选择器 pointMm 到实体几何的距离；prefer_center 用于已知半径的圆/弧。"""
    pts = geo.get("ptsMm") or []
    center = geo.get("centerMm")
    if prefer_center and center:
        return math.hypot(float(center[0]) - float(point[0]),
                          float(center[1]) - float(point[1]))
    if pts and len(pts) >= 2:
        return _seg_dist2d(point, pts[0], pts[1])
    if pts:
        return math.hypot(float(pts[0][0]) - float(point[0]),
                          float(pts[0][1]) - float(point[1]))
    if center:
        return math.hypot(float(center[0]) - float(point[0]),
                          float(center[1]) - float(point[1]))
    return None


def _inside_outline(pt, outline) -> bool:
    if not outline or not pt:
        return False
    return (outline[0] - 0.05 <= float(pt[0]) <= outline[2] + 0.05
            and outline[1] - 0.05 <= float(pt[1]) <= outline[3] + 0.05)


def drawing_pick(drw, view_name: str = "", types=None, resolve: str = "lazy",
                 resolve_limit: int = 48, near_mm=None, tol_mm: float = 2.0,
                 direction: str = "any", min_length_mm=None,
                 max_length_mm=None) -> dict[str, Any]:
    """拾取视图里的可标注实体（`drawing_pick` 的底座）。

    args:
      view_name: 视图名（空=第一个模型视图）
      types: ["EDGE"] / ["EDGE","VERTEX"] / ["SKETCHSEG"]（type 码来自 swSelectType_e）
      resolve: none（只给句柄）/ lazy（默认，只解前 resolveLimit 条）/ all
      near_mm: [x, y] 图纸 mm；给了就按"点到线段距离"排序并加 nearDistMm
      direction: any / h / v（按图纸方向过滤，需解析坐标）
      min_length_mm / max_length_mm: 按图纸长度过滤

    **筛选类参数会自动升级成 resolve=all**（不解析坐标就无从判断），
    回包里 resolveUpgraded=true 明示，别当成懒解析还这么快。

    返回 {ok, view, viewType, outlineMm, count, types:{EDGE:n}, entities,
          resolved, resolveMs, elapsedMs, insideOutline:"n/total"}
    """
    t0 = time.perf_counter()
    kinds: list[str] = []
    for item in (types or ["EDGE"]):
        key = str(item or "").strip().upper()
        if key not in DWG_VISIBLE_TYPES:
            raise SwError("BAD_REQUEST：types 只认 %s（收到 %r）"
                          % ("/".join(DWG_VISIBLE_TYPES), item))
        if key not in kinds:
            kinds.append(key)

    mode = str(resolve or "lazy").strip().lower()
    if mode not in ("none", "lazy", "all"):
        raise SwError("BAD_REQUEST：resolve 只认 none/lazy/all（收到 %r）" % resolve)

    filtered = bool(
        near_mm is not None
        or str(direction or "any").strip().lower() not in ("any", "")
        or min_length_mm is not None
        or max_length_mm is not None)
    if mode == "none" and filtered:
        raise SwError("BAD_REQUEST：带筛选（near/direction/长度）必须 resolve=lazy/all，"
                      "不给坐标就筛不了")
    upgraded = bool(filtered and mode != "all")
    want_all = bool(mode == "all" or filtered)

    view = _view_find(drw, str(view_name or ""))
    vname, vtype = _view_meta(view)
    # 先激活目标视图：实机 pick 未激活的视图读到旧边表（35 条），随后
    # drawing_dimension 激活视图重建后只剩 31 条，index 全部错位。
    activated = _activate_view(drw, vname)
    outline = _view_outline_mm(view)
    xform = _view_transform(view)
    scale = 1.0
    try:
        scale = float(_value(view, "ScaleDecimal"))
    except Exception:  # noqa: BLE001
        scale = 1.0

    buckets: list[tuple[str, list]] = []
    counts: dict[str, int] = {}
    for kind in kinds:
        ents = _visible_entities(view, kind)
        counts[kind] = len(ents)
        buckets.append((kind, ents))

    budget = max(1, int(resolve_limit or 48))
    rows: list[dict[str, Any]] = []
    resolved = 0
    for kind, ents in buckets:
        kind_cache: dict[int, dict[str, Any]] = {}
        for index, ent in enumerate(ents):
            row: dict[str, Any] = {"type": kind, "index": index,
                                   "entityId": _entity_id(ent)}
            if mode != "none" and (want_all or resolved < budget):
                geo = _entity_geom(ent, xform, scale)
                for key in ("entityType", "ptsMm", "modelPtsMm", "lengthMm",
                            "dir", "radiusMm", "centerMm", "centerModelMm", "circleAxisModel"):
                    if geo.get(key) is not None:
                        row[key] = geo[key]
                if geo.get("circle"):
                    row["circle"] = True
                resolved += 1
            else:
                row["pending"] = True
            kind_cache[index] = _pick_entry_from_row(row)
            rows.append(row)
        _pick_cache_put(drw, vname, kind, kind_cache)

    # 方向 / 长度 / 邻近过滤：只在有坐标的行上做，未解析的直接丢弃并计数
    dir_key = str(direction or "any").strip().lower()
    if dir_key in ("h", "horizontal"):
        dir_key = "h"
    elif dir_key in ("v", "vertical"):
        dir_key = "v"
    else:
        dir_key = "any"
    dropped = 0
    if filtered:
        kept: list[dict[str, Any]] = []
        for row in rows:
            pts = row.get("ptsMm")
            if not pts:
                dropped += 1
                continue
            if dir_key != "any" and row.get("dir") != dir_key:
                dropped += 1
                continue
            length = row.get("lengthMm")
            if min_length_mm is not None and (length is None or length < float(min_length_mm)):
                dropped += 1
                continue
            if max_length_mm is not None and (length is None or length > float(max_length_mm)):
                dropped += 1
                continue
            kept.append(row)
        rows = kept

    if near_mm is not None:
        target = [float(near_mm[0]), float(near_mm[1])]
        for row in rows:
            pts = row.get("ptsMm") or []
            if len(pts) >= 2:
                row["nearDistMm"] = round(_seg_dist2d(target, pts[0], pts[1]), 4)
            elif pts:
                row["nearDistMm"] = round(
                    math.hypot(float(pts[0][0]) - target[0],
                               float(pts[0][1]) - target[1]), 4)
        rows.sort(key=lambda r: r.get("nearDistMm", 1e9))
        if tol_mm:
            rows = [r for r in rows if r.get("nearDistMm", 1e9) <= float(tol_mm)]

    inside = sum(1 for r in rows
                 if r.get("ptsMm") and _inside_outline(r["ptsMm"][0], outline))
    elapsed = int((time.perf_counter() - t0) * 1000)
    _dwg_log("drawing_pick view=%s types=%s count=%s resolved=%d %dms"
             % (vname, counts, len(rows), resolved, elapsed))
    return {
        "ok": True,
        "view": vname,
        "viewType": vtype,
        "viewTypeName": VIEW_TYPE_NAMES.get(vtype, "view"),
        "outlineMm": outline,
        "types": counts,
        "count": len(rows),
        "entities": rows,
        "resolve": mode,
        "resolveUpgraded": upgraded,
        "resolved": resolved,
        "viewActivated": activated,
        "dropped": dropped,
        "insideOutline": "%d/%d" % (inside, len(rows)),
        "elapsedMs": elapsed,
    }


def _dwg_app(app=None):
    """拿 ISldWorks（用户开关只在 app 上）。已传入就直接用，否则连一次。"""
    if app is not None:
        return app
    try:
        return connect(launch=False)
    except Exception:  # noqa: BLE001
        return None


def _pref_toggle(app, code: int, value=None):
    """读/写用户开关；value=None 只读。拿不到返回 None，绝不抛。

    swInputDimValOnCreate（=10，反射 DLL 确认；12 是 swXTAssemSaveFormat，
    写错会悄悄改装配保存格式）关掉后建尺寸不再弹「输入值」模态框 ——
    这就是当年把工程图尺寸降级成只读的最大那根钉子。
    """
    if app is None:
        return None
    try:
        if value is None:
            return bool(_value(app, "GetUserPreferenceToggle", int(code)))
        return bool(_value(app, "SetUserPreferenceToggle", int(code), bool(value)))
    except Exception:  # noqa: BLE001
        return None


def _select_entity(ent, append: bool = False, view=None) -> bool:
    """选中实体：优先 IEntity.Select4，退回 IView.SelectEntity。

    `Select4(Append, SelectData)` 的 SelectData 同 Callout 一样要空 DISPATCH。
    """
    try:
        if bool(_value(ent, "Select4", bool(append), empty_dispatch())):
            return True
    except Exception:  # noqa: BLE001
        pass
    if view is not None:
        try:
            return bool(_value(view, "SelectEntity", ent, bool(append)))
        except Exception:  # noqa: BLE001
            return False
    return False


def _selection_types(doc) -> list:
    """选择集里每个对象的 swSelectType_e（诊断"选中的到底是边还是尺寸"用）。"""
    out: list = []
    try:
        mgr = _value(doc, "SelectionManager")
        n = int(_value(mgr, "GetSelectedObjectCount2", -1))
        for i in range(1, n + 1):
            out.append(int(_value(mgr, "GetSelectedObjectType3", i, -1)))
    except Exception:  # noqa: BLE001
        pass
    return out


def _select_by_point(doc, pt_mm, kind: str = "EDGE", append: bool = False) -> bool:
    """按图纸坐标点选实体（`SelectByID2("", kind, x, y, 0, append, ...)`）。

    第三通道：同一对实体第二次建尺寸时，Select4 / IView.SelectEntity 会
    "返回 True 却把前一条顶掉"（计数 1→1），此时按坐标点选仍能把对象加进选择集。
    坐标就是 `_entity_geom` 给出的图纸 mm 端点/中点，单位换成米。
    """
    try:
        return bool(doc.Extension.SelectByID2(
            "", str(kind), float(pt_mm[0]) * 0.001, float(pt_mm[1]) * 0.001, 0.0,
            bool(append), 0, empty_dispatch(), 0))
    except Exception:  # noqa: BLE001
        return False


def _dwg_pick_candidate(pos, ent, geo, dist):
    """PICK_FAR 候选实体摘要（供批量标注失败项回显，避免只给一个距离）。"""
    def _pt(p):
        try:
            return [round(float(p[0]), 3), round(float(p[1]), 3)]
        except Exception:  # noqa: BLE001
            return p
    pts = [_pt(p) for p in (geo.get("ptsMm") or [])[:4]]
    mid = geo.get("midMm")
    if not mid and pts:
        if len(pts) >= 2:
            mid = [round((pts[0][0] + pts[1][0]) / 2.0, 3),
                   round((pts[0][1] + pts[1][1]) / 2.0, 3)]
        else:
            mid = pts[0]
    out = {
        "entityIndex": pos,
        "distMm": round(float(dist), 3),
        "curveType": geo.get("curveType") or geo.get("curve_type"),
        "radiusMm": geo.get("radiusMm"),
        "centerMm": _pt(geo["centerMm"]) if geo.get("centerMm") is not None else None,
        "midMm": _pt(mid) if mid else None,
        "lengthMm": geo.get("lengthMm") if geo.get("lengthMm") is not None else geo.get("lenMm"),
        "pointsMm": pts,
    }
    try:
        eid = _entity_id(ent)
        if eid is not None:
            out["entityId"] = int(eid)
    except Exception:  # noqa: BLE001
        pass
    return out


def _dwg_target_point(ents, geo_at, spec, kind, drw=None, xform=None, scale=1.0):
    """按图纸点（可选 radiusMm）从实体表里选出最近的一条。"""
    point = spec.get("pointMm") or spec.get("atMm")
    if point is None:
        raise SwError("BAD_REQUEST：实体选择器要有 index / pointMm / entityId 之一")
    best, best_geom, best_dist = None, None, None
    near: list[tuple[float, int, Any, dict[str, Any]]] = []
    want_r = spec.get("radiusMm")
    if want_r is None:
        want_r = spec.get("radius_mm")
    # 空间预筛（无半径的按点选）：先让 SolidWorks 在图纸点上做一次射线选取，
    # 命中就直接解析这一条，避免 200+ 条边全量 GetCurve/顶点（实测单条 0.1~0.3s）。
    if want_r is None and drw is not None:
        try:
            try:
                _value(drw, "ClearSelection2", True)
            except Exception:  # noqa: BLE001
                pass
            if _select_by_point(drw, point, kind, False):
                mgr = _value(drw, "SelectionManager")
                nsel = int(_value(mgr, "GetSelectedObjectCount2", -1))
                hit = None
                if nsel == 1:
                    hit = _value(mgr, "GetSelectedObject6", 1, -1)
                if hit is not None:
                    g = _entity_geom(hit, xform, scale)
                    d = _pick_point_dist(g, point)
                    tol0 = float(spec.get("tolMm") or 3.0)
                    if d is not None and d <= tol0:
                        g["nearDistMm"] = round(d, 4)
                        return hit, g
        except Exception:  # noqa: BLE001 —— 射线失败就退回全表扫描
            pass
    for pos, ent in enumerate(ents):
        geo = geo_at(pos, ent)
        if want_r is not None:
            rv = geo.get("radiusMm")
            if rv is None or abs(float(rv) - float(want_r)) > 0.15:
                continue
        # 指定了 radiusMm 时按圆心定位：圆弧只有两个端点，按弦距会把圆心点选
        # 误判成 PICK_FAR（壳体 Ø120/Ø40 实测），同径多段弧还会被弦长带偏。
        # 整圆没有端点仍走圆心；未指定半径的点选保持原弦距/端点口径不变。
        dist = _pick_point_dist(geo, point, prefer_center=want_r is not None)
        if dist is None:
            continue
        near.append((float(dist), pos, ent, geo))
        if best_dist is None or dist < best_dist:
            best, best_geom, best_dist, best_pos = ent, geo, dist, pos
    if best is None:
        raise SwError("PICK_EMPTY：%s 全部解析不出坐标（视图可能是空视图）" % kind)
    tol = float(spec.get("tolMm") or 3.0)
    if best_dist > tol:
        cands = []
        for dist, pos, ent, geo in sorted(near, key=lambda x: x[0])[:5]:
            cands.append(_dwg_pick_candidate(pos, ent, geo, dist))
        brief = "；".join(
            "候选%s %s dist=%.2fmm%s" % (
                c.get("entityIndex"),
                c.get("curveType") or kind,
                c.get("distMm"),
                (" r=%.2f" % float(c.get("radiusMm"))) if c.get("radiusMm") is not None else "")
            for c in cands[:3])
        msg = ("PICK_FAR：离 %s 最近的 %s 还有 %.2f mm（容差 %.2f）"
               % (point, kind, best_dist, tol))
        if brief:
            msg += "；%s" % brief
        if want_r is not None:
            msg += ("；传了 radiusMm=%s 只匹配该半径（容差 0.15mm），可核对半径或改用显式 "
                    "{\"circle\":{\"centerMm\":[x,y],\"radiusMm\":R}} / {\"edge\":{...}} 选择器"
                    % want_r)
        else:
            msg += ("；可显式指定 {\"circle\":{\"centerMm\":[x,y],\"radiusMm\":R}} 或 "
                    "{\"edge\":{\"pointMm\":[x,y]}} / {\"edge\":{\"index\":N}}")
        err = SwError(msg)
        err.data = {
            "code": "PICK_FAR",
            "kind": kind,
            "pointMm": point,
            "tolMm": tol,
            "bestDistMm": round(best_dist, 4),
            "wantRadiusMm": want_r,
            "candidates": cands,
            "hints": [
                "从 candidates 取 entityIndex/entityId 或 centerMm+radiusMm 重试",
                "整圆/多孔优先用 circle 选择器（centerMm+radiusMm），边可用 edge 选择器",
            ],
        }
        raise err
    best_geom["nearDistMm"] = round(best_dist, 4)
    if 'best_pos' in locals():
        try:
            best_geom["nearEntityIndex"] = best_pos
        except Exception:  # noqa: BLE001
            pass
    return best, best_geom


def _normalize_entity_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """兼容显式 circle / edge 选择器别名（壳体_v5.1 批量标注建议）。

    - {"circle": {"centerMm": [x,y], "radiusMm": R}}
    - {"edge": {"pointMm": [x,y]}} / {"edge": {"midMm": [x,y]}} / {"edge": {"index": N}}
    - 顶层 {"centerMm": [x,y], "radiusMm": R}
    """
    out = dict(spec)
    circ = out.pop("circle", None)
    if isinstance(circ, dict):
        outer = out
        out = dict(circ)
        out.update(outer)
        if "pointMm" not in out and "atMm" not in out:
            if out.get("centerMm") is not None:
                out["pointMm"] = out["centerMm"]
            elif out.get("center_mm") is not None:
                out["pointMm"] = out["center_mm"]
    if "pointMm" not in out and "atMm" not in out:
        if out.get("centerMm") is not None:
            out["pointMm"] = out["centerMm"]
        elif out.get("center_mm") is not None:
            out["pointMm"] = out["center_mm"]
    edge = out.pop("edge", None)
    if isinstance(edge, dict):
        outer = out
        out = dict(edge)
        out.update(outer)
        if "pointMm" not in out and "atMm" not in out and out.get("midMm") is not None:
            out["pointMm"] = out["midMm"]
    return out


def _dwg_target(view, spec, resolve_limit: int = 400, drw=None,
                cache: dict[str, Any] | None = None):
    """把调用方给的实体选择器解析成 (entity, geom)。

    spec 支持：
      {"index": 3, "type": "EDGE"}          按上次 drawing_pick 的序号
      {"pointMm": [x, y], "type": "EDGE"}   按图纸点就近（会自动解坐标）
      {"entityId": 1234}                    按边 GetID
      "EDGE#3"                              字符串简写

    index 优先对应最近一次 drawing_pick 的边表：缓存里有 entityId/几何签名时，
    即使视图激活/重建后边表顺序变化，也会按指纹找回同一条边；找不到时报
    PICK_STALE 要求重新 drawing_pick，绝不静默换一条边建错尺寸。
    """
    if spec in (None, "", {}):
        raise SwError("BAD_REQUEST：实体选择器为空")
    if isinstance(spec, str):
        raw = str(spec).strip()
        if "#" in raw:
            kind, _, idx = raw.partition("#")
            spec = {"type": kind.strip(), "index": int(idx.strip())}
        elif raw.isdigit():
            spec = {"index": int(raw)}
        else:
            raise SwError("BAD_REQUEST：实体选择器只认 EDGE#3 这种写法（收到 %r）" % raw)
    if not isinstance(spec, dict):
        raise SwError("BAD_REQUEST：实体选择器必须是对象或 EDGE#3 字符串")
    spec = _normalize_entity_spec(spec)

    kind = str(spec.get("type") or "EDGE").strip().upper()
    if kind not in DWG_VISIBLE_TYPES:
        raise SwError("BAD_REQUEST：实体 type 只认 %s（收到 %r）"
                      % ("/".join(DWG_VISIBLE_TYPES), spec.get("type")))
    vname_cache, _ = _view_meta(view)
    vc: dict[str, Any] | None = None
    if cache is not None:
        vc = cache.setdefault(vname_cache, {})
        ents_cache = vc.setdefault("ents", {})
        if kind not in ents_cache:
            ents_cache[kind] = _visible_entities(view, kind)
        ents = ents_cache[kind]
    else:
        ents = _visible_entities(view, kind)
    if not ents:
        raise SwError("PICK_EMPTY：视图里没有可见的 %s（换个 type 或确认视图激活）" % kind)

    if vc is not None:
        if "xform" not in vc:
            vc["xform"] = _view_transform(view)
        xform = vc["xform"]
    else:
        xform = _view_transform(view)
    scale = 1.0
    if vc is not None:
        if "scale" not in vc:
            try:
                vc["scale"] = float(_value(view, "ScaleDecimal"))
            except Exception:  # noqa: BLE001
                vc["scale"] = 1.0
        scale = float(vc["scale"])
    else:
        try:
            scale = float(_value(view, "ScaleDecimal"))
        except Exception:  # noqa: BLE001
            scale = 1.0

    def _geo_at(pos: int, ent):
        """几何解析结果按视图+类型缓存；批量建尺寸时避免每条重复解析全部边。"""
        if vc is None:
            return _entity_geom(ent, xform, scale)
        geoms = vc.setdefault("geoms", {}).setdefault(kind, [None] * len(ents))
        geo = geoms[pos]
        if geo is None:
            geo = _entity_geom(ent, xform, scale)
            geoms[pos] = geo
        return dict(geo)

    index = spec.get("index")
    if index is not None:
        i = int(index)
        vname, _ = _view_meta(view)
        cached = _pick_cache_get(drw, vname, kind, i)
        has_sig = bool(cached and any(cached.get(k) is not None
                                      for k in _PICK_GEOM_KEYS))
        if cached is not None and (cached.get("entityId") is not None or has_sig):
            want_id = cached.get("entityId")
            id_hits: list[tuple[int, Any]] = []
            if want_id is not None:
                id_hits = [(pos, ent) for pos, ent in enumerate(ents)
                           if _entity_id(ent) == int(want_id)]
            # 实机 SW2025 上 IEdge.GetID 常对所有边都返回 0，不能当唯一键；
            # 只有该 id 在当前边表里唯一时才信它，否则靠几何签名定位。
            id_unique = len(id_hits) == 1
            id_geo = None
            if id_unique:
                hit_pos, hit_ent = id_hits[0]
                id_geo = _geo_at(hit_pos, hit_ent)
                if (not has_sig) or _pick_geo_matches(id_geo, cached):
                    return hit_ent, id_geo
            if has_sig:
                matched: list[tuple[Any, dict[str, Any]]] = []
                for pos, ent in enumerate(ents):
                    geo = _geo_at(pos, ent)
                    if _pick_geo_matches(geo, cached):
                        matched.append((ent, geo))
                if len(matched) == 1:
                    return matched[0]
                if len(matched) > 1:
                    raise SwError(
                        "PICK_AMBIGUOUS：上次 drawing_pick 的 %s#%d 在当前视图匹配到 %d 条"
                        "同几何边；请改用 pointMm 选择器或重新 drawing_pick；"
                        "同径整圆/多孔请用 {pointMm:[圆心x,圆心y], radiusMm:半径} "
                        "精确选中（radiusMm 容差 0.15 mm，圆心/半径取 drawing_pick 回包的 centerMm/radiusMm）"
                        % (kind, i, len(matched)))
                raise SwError(
                    "PICK_STALE：上次 drawing_pick 的 %s#%d（entityId=%s）在当前视图已找不到"
                    "或视图已重建；请重新执行 drawing_pick 取新边表"
                    % (kind, i, want_id))
            if id_unique:
                hit_pos, hit_ent = id_hits[0]
                return hit_ent, _geo_at(hit_pos, hit_ent)
            # 缓存只有重复 id（无几何签名，如 resolve=none）：退回当前边表序号
            # 兼容旧调用，但 resolve=lazy/all 会走上面的几何指纹路径。
        if i < 0 or i >= len(ents):
            raise SwError("PICK_RANGE：%s 只有 %d 条（index=%d 越界）"
                          % (kind, len(ents), i))
        return ents[i], _geo_at(i, ents[i])

    entity_id = spec.get("entityId")
    if entity_id is not None:
        for pos, ent in enumerate(ents):
            if _entity_id(ent) == int(entity_id):
                return ent, _geo_at(pos, ent)
        raise SwError("PICK_MISS：没有 entityId=%s 的 %s" % (entity_id, kind))

    point = spec.get("pointMm") or spec.get("atMm")
    if point is None:
        raise SwError("BAD_REQUEST：实体选择器要有 index / pointMm / entityId 之一")
    return _dwg_target_point(ents, _geo_at, spec, kind, drw=drw,
                             xform=xform, scale=scale)


def _dwg_dim_collect(drw, include_sheet: bool = True,
                     with_position: bool = True) -> list[dict[str, Any]]:
    """收集全部显示尺寸（含图纸视图上的），按 FullName 去重。

    只用 `GetDisplayDimensions()` 数组：本机 `GetFirstDisplayDimension` 链
    对多数视图返回空（实测），`GetNext3/4/5` 干脆 MISSING。
    回包每个条目带 `dd`（COM 对象，仅供内部用，出口前要剥掉）。
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    view_cache: dict[str, Any] = {}
    view = None
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while view is not None and guard < 64:
        guard += 1
        vname, vtype = _view_meta(view)
        if include_sheet or vtype != VIEW_TYPE_SHEET:
            view_cache[vname] = True
            dds = None
            try:
                dds = _value(view, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            if dds is None:
                try:
                    cnt = int(_value(view, "GetDisplayDimensionCount"))
                    dds = view.IGetDisplayDimensions(cnt) if cnt > 0 else None
                except Exception:  # noqa: BLE001
                    dds = None
            items = list(dds) if isinstance(dds, (list, tuple)) else (
                [dds] if dds is not None else [])
            for dd in items:
                if dd is None:
                    continue
                try:
                    dim = _value(dd, "GetDimension2", 0)
                except Exception:  # noqa: BLE001
                    dim = None
                if dim is None:
                    continue
                try:
                    name = str(dim.FullName)
                except Exception:  # noqa: BLE001
                    name = ""
                if not name or name in seen:
                    continue
                seen.add(name)
                rec: dict[str, Any] = {
                    "name": name,
                    "view": vname,
                    "viewType": vtype,
                    "viewKind": "sheet" if vtype == VIEW_TYPE_SHEET else "model",
                    "valueMm": None,
                    "dimType": None,
                    "textMm": None,
                    "dd": dd,
                }
                try:
                    rec["valueMm"] = round(float(dim.SystemValue) * 1000.0, 4)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    rec["dimType"] = int(_value(dim, "GetType"))
                except Exception:  # noqa: BLE001
                    pass
                if with_position:
                    try:
                        ann = _value(dd, "GetAnnotation")
                        if ann is not None:
                            pos = _xyz_mm(_value(ann, "GetPosition"))
                            rec["textMm"] = [round(pos[0], 4), round(pos[1], 4)]
                    except Exception:  # noqa: BLE001
                        pass
                out.append(rec)
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _display_dim_get_text(dd, which: int) -> str:
    try:
        val = _value(dd, "GetText", int(which))
    except Exception:  # noqa: BLE001
        try:
            val = dd.GetText(int(which))
        except Exception:  # noqa: BLE001
            val = ""
    return "" if val is None else str(val)


def _display_dim_set_text(dd, which: int, value: str) -> bool:
    try:
        _value(dd, "SetText", int(which), str(value))
        return True
    except Exception:  # noqa: BLE001
        try:
            dd.SetText(int(which), str(value))
            return True
        except Exception:  # noqa: BLE001
            return False


def drawing_pdf_text_risks(drw, limit: int = 12) -> list[dict[str, Any]]:
    """扫描尺寸文字字段里可能导致 SW 原生 PDF 导出失败的高风险写法。

    只做诊断/提示，不改图。保守规则见 drawing_dim_text.pdf_text_field_risks：
    原生尺寸常见的 ``Ø`` / ``3×Ø`` 不报，只有 ``Ø9``、多行 Ø/°、``%%c/%%d`` 才报。
    """
    risks: list[dict[str, Any]] = []
    try:
        dims = _dwg_dim_collect(drw, include_sheet=True, with_position=False)
    except Exception:  # noqa: BLE001
        return risks
    for rec in dims:
        dd = rec.get("dd")
        if dd is None:
            continue
        for field, which in (("all", 0), ("prefix", 1), ("suffix", 2)):
            txt = _display_dim_get_text(dd, which)
            if not txt:
                continue
            reasons = drawing_dim_text.pdf_text_field_risks(txt)
            if not reasons:
                continue
            risks.append({
                "name": rec.get("name"),
                "view": rec.get("view"),
                "field": field,
                "text": txt[:240],
                "reasons": reasons,
                "suggested": drawing_dim_text.pdf_text_field_suggestion(txt),
            })
            if len(risks) >= int(limit or 12):
                return risks
    return risks


def _dimension_text_format(drw, font_name: str = "Arial"):
    if not font_name:
        return None
    tf = None
    try:
        tf = drw.Extension.GetUserPreferenceTextFormat(1, 0)
    except Exception:  # noqa: BLE001
        try:
            tf = _value(drw.Extension, "GetUserPreferenceTextFormat", 1, 0)
        except Exception:  # noqa: BLE001
            tf = None
    if tf is None:
        return None
    try:
        tf.TypeFaceName = str(font_name)
    except Exception:  # noqa: BLE001
        try:
            _set = getattr(tf, "TypeFaceName")
            _ = _set
            setattr(tf, "TypeFaceName", str(font_name))
        except Exception:  # noqa: BLE001
            pass
    return tf


def apply_dimension_text_to_dd(dd, prefix: Any = None, suffix: Any = None,
                               text: Any = None, text_format=None) -> dict[str, Any]:
    """对一条 IDisplayDimension 做文字归一/自定义并回读（T42）。

    使用 swDimensionTextParts_e：1=Prefix、2=Suffix、0=All（仅 SetText 用）。
    自动归一：``<MOD-DIAM>``→Ø、``<MOD-RADIUS>``→R、``TRUE R``→R、``ØM8``→M8。
    写后若回读仍残留原始 token/TRUE R/ØM，或 SetText 失败，抛 RuntimeError。

    持久化保护（2026-12-30 实机）：当前前缀含原生 ``<MOD-DIAM>``/``<MOD-RADIUS>``
    的线性尺寸，只写 Prefix（如 SetText(1,"Ø")）在保存重开会按原生直径属性
    拼回 token（实测变 ``Ø<MOD-DIAM>``），因此自动改走整条文字覆写
    ``SetText(0, "Ø"+数值+Suffix)``；代价是文字不再随模型数值联动。
    """
    cur_prefix = _display_dim_get_text(dd, 1)
    cur_suffix = _display_dim_get_text(dd, 2)
    cur_all = _display_dim_get_text(dd, 0)
    plan = drawing_dim_text.plan_dimension_text(
        cur_prefix, cur_suffix, cur_all,
        prefix=prefix, suffix=suffix, text=text)
    persistence_guarded = False
    overridden_value_mm = None
    if (text is None and not plan.get("textOverride")
            and drawing_dim_text.has_native_symbol_prefix(cur_prefix)):
        try:
            dim = _value(dd, "GetDimension2", 0)
            if dim is None:
                raise RuntimeError("GetDimension2(0) 返回 None")
            overridden_value_mm = round(float(_value(dim, "SystemValue")) * 1000.0, 4)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "TEXT_OVERRIDE_UNAVAILABLE：前缀含原生 token %r，改为整条覆写需要"
                "读取尺寸值，但读取失败：%s" % (cur_prefix, str(exc)[:120]))
        target_all = drawing_dim_text.build_symbol_override(
            plan["prefix"], overridden_value_mm, plan["suffix"])
        plan = {
            "prefix": plan["prefix"],
            "suffix": plan["suffix"],
            "all": target_all,
            "textOverride": True,
            "normalized": True,
            "operations": [{"which": 0, "field": "all", "value": target_all}],
            "changed": ["all"],
            "pdfSafeReplacements": [],
            "persistenceGuarded": True,
        }
        persistence_guarded = True
    targets = {"prefix": plan["prefix"], "suffix": plan["suffix"]}
    if plan.get("textOverride"):
        targets = {"all": plan["all"]}
    for field, val in targets.items():
        if val and drawing_dim_text.has_bad_dimension_text(val):
            raise ValueError("TEXT_UNSAFE：%s 归一后仍残留异常文字 %r" % (field, val))

    for op in plan["operations"]:
        if not _display_dim_set_text(dd, int(op["which"]), str(op["value"])):
            raise RuntimeError("SetText(%s=%s) 失败" % (op["which"], op["field"]))

    if text_format is not None:
        probe = plan.get("all") if plan.get("textOverride") else (
            (plan.get("prefix") or "") + (plan.get("suffix") or ""))
        if probe and ("Ø" in probe or "R" in probe):
            try:
                _value(dd, "SetTextFormat", 0, text_format)
            except Exception:  # noqa: BLE001
                try:
                    dd.SetTextFormat(0, text_format)
                except Exception:  # noqa: BLE001
                    pass

    rb_prefix = _display_dim_get_text(dd, 1)
    rb_suffix = _display_dim_get_text(dd, 2)
    rb_all = _display_dim_get_text(dd, 0)
    if plan.get("textOverride"):
        target = plan["all"]
        # 实机 SW2025：swDimensionTextAll(0) 只用于 SetText，GetText(0) 恒返回 ''；
        # SetText(0, "3×M8") 会把整条覆盖文字写进 Prefix（GetText(1)），Suffix 清空。
        # 所以先看 GetText(0)（兼容其他版本），否则按 prefix==目标且 suffix 为空确认。
        if rb_all != target and rb_prefix == target and rb_suffix:
            _display_dim_set_text(dd, 2, "")
            rb_prefix = _display_dim_get_text(dd, 1)
            rb_suffix = _display_dim_get_text(dd, 2)
            rb_all = _display_dim_get_text(dd, 0)
        if rb_all != target and not (rb_prefix == target and not rb_suffix):
            raise RuntimeError(
                "TEXT_READBACK_MISMATCH：all 回读 %r（prefix=%r suffix=%r），期望 %r"
                % (rb_all, rb_prefix, rb_suffix, target))
        check_items = [("all", rb_all or rb_prefix), ("prefix", rb_prefix),
                       ("suffix", rb_suffix)]
    else:
        check_items = [("prefix", rb_prefix), ("suffix", rb_suffix)]
        if plan["prefix"] != cur_prefix and rb_prefix != plan["prefix"]:
            raise RuntimeError("TEXT_READBACK_MISMATCH：prefix 回读 %r，期望 %r"
                               % (rb_prefix, plan["prefix"]))
        if plan["suffix"] != cur_suffix and rb_suffix != plan["suffix"]:
            raise RuntimeError("TEXT_READBACK_MISMATCH：suffix 回读 %r，期望 %r"
                               % (rb_suffix, plan["suffix"]))
    for field, val in check_items:
        if val and drawing_dim_text.has_bad_dimension_text(val):
            raise RuntimeError("TEXT_READBACK_DIRTY：%s 回读仍含异常文字 %r"
                               % (field, val))
    if plan.get("textOverride"):
        # text 模式由 SetText(0) 整条覆盖；底层 prefix/suffix 可能仍是旧 token，
        # 不要把它们回填到回包里当“归一后的文字”。
        return {
            "prefix": None,
            "suffix": None,
            "all": rb_all or rb_prefix,
            "textOverride": True,
            "normalized": True,
            "changed": plan["changed"],
            "applied": plan["operations"],
            "pdfSafeReplacements": plan.get("pdfSafeReplacements", []),
            "persistenceGuarded": persistence_guarded,
            "linkedToModel": False,
            "overriddenValueMm": overridden_value_mm,
            "readback": {"prefix": rb_prefix, "suffix": rb_suffix, "all": rb_all},
        }
    return {
        "prefix": rb_prefix if plan["prefix"] != cur_prefix else plan["prefix"],
        "suffix": rb_suffix if plan["suffix"] != cur_suffix else plan["suffix"],
        "all": None,
        "textOverride": False,
        "normalized": bool(plan["operations"]),
        "changed": plan["changed"],
        "applied": plan["operations"],
        "persistenceGuarded": False,
        "linkedToModel": True,
        "overriddenValueMm": None,
        "readback": {"prefix": rb_prefix, "suffix": rb_suffix, "all": rb_all},
    }


def _delete_dim_by_annotation(drw, rec: dict[str, Any]) -> bool:
    """删除模型导入的显示尺寸：走 IAnnotation.Select2(True,0) + drw.EditDelete()。

    实机 2026-12-26：``SelectByID2(...,"DIMENSION")`` 对 ``D2@孔螺纹线2`` 这类
    模型导入标注选不中；Annotation 直接选中再 EditDelete 才有效。
    """
    dd = rec.get("dd")
    name = str(rec.get("name") or "")
    if dd is None:
        return False
    try:
        ann = _value(dd, "GetAnnotation")
    except Exception:  # noqa: BLE001
        return False
    if ann is None:
        return False
    try:
        _value(drw, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    selected = False
    for flag in (True, False):
        try:
            if bool(_value(ann, "Select2", flag, 0)):
                selected = True
                break
        except Exception:  # noqa: BLE001
            try:
                if bool(ann.Select2(flag, 0)):
                    selected = True
                    break
            except Exception:  # noqa: BLE001
                continue
    if not selected:
        return False
    try:
        _value(drw, "EditDelete")
    except Exception:  # noqa: BLE001
        try:
            drw.EditDelete()
        except Exception:  # noqa: BLE001
            return False
    # 删除成功后该 FullName 不应再出现在全图显示尺寸里。
    try:
        left = {d["name"] for d in _dwg_dim_collect(drw, include_sheet=True,
                                                   with_position=False)}
        return bool(name) and name not in left
    except Exception:  # noqa: BLE001
        return True


def _delete_dim_by_name(drw, name: str) -> bool:
    """按精确名删一条显示尺寸（SelectByID2 优先，模型标注走 Annotation 回退）。"""
    try:
        if select_by_id2(drw, name, "DIMENSION"):
            try:
                if bool(drw.Extension.DeleteSelection2(0)):
                    return True
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    try:
        dims = _dwg_dim_collect(drw, include_sheet=True, with_position=False)
    except Exception:  # noqa: BLE001
        dims = []
    rec = next((d for d in dims if d.get("name") == name), None)
    if rec is None:
        return False
    return _delete_dim_by_annotation(drw, rec)


def _dwg_sheet_paper_mm(drw) -> list[float] | None:
    """读当前图纸宽高 [宽, 高] mm；读不到返回 None。"""
    sh = None
    for getter in (lambda: _value(drw, "GetCurrentSheet"),
                   lambda: drw.GetCurrentSheet()):
        try:
            sh = getter()
        except Exception:  # noqa: BLE001
            continue
        if sh is not None:
            break
    if sh is None:
        return None
    try:
        props = [float(x) for x in (list(_value(sh, "GetProperties") or []))]
    except Exception:  # noqa: BLE001
        return None
    if len(props) < 7:
        return None
    return [round(props[5] * 1000.0, 2), round(props[6] * 1000.0, 2)]


def _dwg_dim_for_layout(d: dict[str, Any]) -> dict[str, Any]:
    """从收集记录生成布局输入：尽量回读显示文字，读不到用数值兜底。"""
    dd = d.get("dd")
    text = ""
    if dd is not None:
        try:
            all_txt = _display_dim_get_text(dd, 0).strip()
            prefix = drawing_dim_text.normalize_dimension_text(
                _display_dim_get_text(dd, 1).strip())
            suffix = drawing_dim_text.normalize_dimension_text(
                _display_dim_get_text(dd, 2).strip())
            if all_txt:
                text = drawing_dim_text.normalize_dimension_text(all_txt)
            else:
                num = ""
                if d.get("valueMm") is not None:
                    try:
                        num = ("%.2f" % float(d["valueMm"])).rstrip("0").rstrip(".")
                    except Exception:  # noqa: BLE001
                        num = str(d["valueMm"])
                text = prefix + num + suffix
        except Exception:  # noqa: BLE001
            text = ""
    return {
        "name": d.get("name"),
        "view": d.get("view"),
        "textMm": d.get("textMm"),
        "valueMm": d.get("valueMm"),
        "dimType": d.get("dimType"),
        "text": text,
    }


def drawing_dimensions(drw, action: str = "list", view_name: str = "",
                       name: str = "", names=None, position_mm=None,
                       include_sheet: bool = True,
                       with_position: bool = True,
                       dry_run: bool = False,
                       font_height_mm: float = 3.5,
                       spacing_mm: float = 1.5,
                       margin_mm: float = 5.0,
                       avoid_title_block: bool = True) -> dict[str, Any]:
    """工程图尺寸清单管理：list / delete / move / arrange（`drawing_dimensions` 的底座）。

    args:
      action: list（默认）/ delete / move / arrange
      view_name: 只处理这个视图里的尺寸（空=全部；图纸视图默认也在内）
      name / names: delete/move 的目标尺寸名（FullName，如 "D1@图纸1"）
      position_mm: move 的新文字落点 [x, y]（图纸 mm）
      include_sheet: 默认 true，把图纸视图（草图尺寸）一起算进来
      dry_run: arrange 时只算方案不改位置
      font_height_mm / spacing_mm / margin_mm: arrange 文字框估算与边距
      avoid_title_block: arrange 时把右下标题栏预留区当硬障碍（默认 true）

    list 回包 dims 里每条带 view/viewKind/valueMm/dimType/textMm；
    delete 回包带 deleted / missing；move 回包带 moved / beforeMm / afterMm；
    arrange 回包带 placements / conflictsBefore / conflictsAfter / unresolved /
    moved / failed / beforeAfter / summary。
    """
    act = str(action or "list").strip().lower()
    if act not in ("list", "delete", "move", "arrange"):
        raise SwError("BAD_REQUEST：action 只认 list/delete/move/arrange（收到 %r）" % action)

    dims = _dwg_dim_collect(drw, include_sheet=include_sheet,
                            with_position=with_position or act == "arrange")
    want_view = str(view_name or "").strip()
    if want_view:
        dims = [d for d in dims if want_view in d["view"] or d["view"] in want_view]

    def _clean(rec):
        return {k: v for k, v in rec.items() if k != "dd"}

    if act == "list":
        return {"ok": True, "action": "list", "count": len(dims),
                "views": drawing_views(drw, include_sheet=include_sheet),
                "dims": [_clean(d) for d in dims]}

    if act == "arrange":
        paper = _dwg_sheet_paper_mm(drw)
        obstacles = []
        if avoid_title_block and paper:
            obstacles.append(drawing_layout_fit.title_block_reserve_mm(
                paper, margin_mm=10.0))
        plan_input = [_dwg_dim_for_layout(d) for d in dims]
        plan = drawing_dim_layout.plan_dimension_layout(
            plan_input, paper_mm=paper, obstacles=obstacles,
            font_height_mm=font_height_mm, spacing_mm=spacing_mm,
            margin_mm=margin_mm)
        placements = plan["placements"]
        rec_by_name = {d["name"]: d for d in dims}
        moved: list[str] = []
        failed: list[dict[str, Any]] = []
        before_after: dict[str, Any] = {}
        for p in placements:
            nm = p["name"]
            rec = rec_by_name.get(nm)
            p["applied"] = False
            p["actualMm"] = None
            if not p["moved"]:
                p["applied"] = True
                p["actualMm"] = list(p["beforeMm"])
                continue
            if dry_run:
                moved.append(nm)
                before_after[nm] = {"beforeMm": list(p["beforeMm"]),
                                    "afterMm": list(p["afterMm"]),
                                    "planned": True}
                continue
            if rec is None or rec.get("dd") is None:
                failed.append({"name": nm, "reason": "MISSING_DD"})
                continue
            target = p["afterMm"]
            ok = False
            try:
                ann = _value(rec["dd"], "GetAnnotation")
                ok = bool(_value(ann, "SetPosition",
                                 float(target[0]) * 0.001,
                                 float(target[1]) * 0.001, 0.0))
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                failed.append({"name": nm, "reason": "SET_POSITION_FAILED"})
                continue
            actual = None
            try:
                ann = _value(rec["dd"], "GetAnnotation")
                pos = _xyz_mm(_value(ann, "GetPosition"))
                actual = [round(pos[0], 4), round(pos[1], 4)]
            except Exception:  # noqa: BLE001
                actual = None
            if actual is None:
                actual = list(target)
            if abs(actual[0] - target[0]) > 0.2 or abs(actual[1] - target[1]) > 0.2:
                failed.append({"name": nm, "reason": "READBACK_MISMATCH",
                               "targetMm": list(target), "actualMm": actual})
                continue
            p["applied"] = True
            p["actualMm"] = actual
            p["afterMm"] = actual
            moved.append(nm)
            before_after[nm] = {"beforeMm": list(p["beforeMm"]),
                                "afterMm": actual}
        if moved and not dry_run:
            _dwg_ann_redraw(drw)
        applied_count = sum(1 for p in placements if p.get("applied"))
        summary = dict(plan["summary"])
        summary.update({
            "dryRun": bool(dry_run),
            "appliedCount": applied_count,
            "failedCount": len(failed),
        })
        return {"ok": len(failed) == 0, "action": "arrange",
                "dryRun": bool(dry_run), "paperMm": paper,
                "moved": moved, "failed": failed,
                "beforeAfter": before_after,
                "placements": placements,
                "conflictsBefore": plan["conflictsBefore"],
                "conflictsAfter": plan["conflictsAfter"],
                "unresolved": plan["unresolved"],
                "summary": summary}

    targets = [str(n) for n in (names or []) if str(n).strip()]
    if str(name or "").strip():
        targets.append(str(name).strip())
    if not targets:
        raise SwError("BAD_REQUEST：%s 必须给 name 或 names" % act)

    by_name = {d["name"]: d for d in dims}
    if act == "delete":
        deleted, missing = [], []
        for target in targets:
            if target not in by_name:
                missing.append(target)
                continue
            if _delete_dim_by_name(drw, target):
                deleted.append(target)
            else:
                missing.append(target)
        left = {d["name"] for d in _dwg_dim_collect(drw, include_sheet=include_sheet,
                                                   with_position=False)}
        still = [n for n in deleted if n in left]
        return {"ok": bool(deleted) and not still, "action": "delete",
                "deleted": deleted, "missing": missing, "stillPresent": still,
                "before": len(dims), "after": len(left)}

    # move：必须自己有 dd 才能 SetPosition；坐标万字一一对应（mm → 米）
    if position_mm is None:
        raise SwError("BAD_REQUEST：move 必须给 positionMm: [x, y]（图纸 mm）")
    pos = [float(position_mm[0]), float(position_mm[1])]
    moved, missing, before_after = [], [], {}
    for target in targets:
        rec = by_name.get(target)
        if rec is None or rec.get("dd") is None:
            missing.append(target)
            continue
        before = rec.get("textMm")
        ok = False
        try:
            ann = _value(rec["dd"], "GetAnnotation")
            ok = bool(_value(ann, "SetPosition", pos[0] * 0.001, pos[1] * 0.001, 0.0))
        except Exception:  # noqa: BLE001
            ok = False
        after = None
        try:
            ann = _value(rec["dd"], "GetAnnotation")
            p = _xyz_mm(_value(ann, "GetPosition"))
            after = [round(p[0], 4), round(p[1], 4)]
        except Exception:  # noqa: BLE001
            after = None
        if ok:
            moved.append(target)
            before_after[target] = {"beforeMm": before, "afterMm": after}
        else:
            missing.append(target)
    return {"ok": bool(moved) and not missing, "action": "move",
            "moved": moved, "missing": missing, "positionMm": pos,
            "detail": before_after}


_DWG_TOL_TYPE_NAMES = {
    0: "none", 1: "basic", 2: "bilateral", 3: "limit", 4: "symmetric",
    5: "min", 6: "max", 7: "fit", 8: "fitWithTol", 9: "fitOnly",
    10: "block", 11: "general",
}


_DWG_FIT_TYPE_NAMES = {
    0: "user", 1: "clearance", 2: "transitional", 3: "press",
}


def _dwg_tol_read_number(tol, which: str):
    """读 IDimensionTolerance 的 Min/Max（米）。优先无 out 参数的 GetXxxValue，
    兼容 GetXxxValue2 的 (状态, 值) 元组返回。"""
    for meth in ("Get%sValue" % which, "Get%sValue2" % which):
        try:
            attr = getattr(tol, meth)
        except Exception:  # noqa: BLE001
            continue
        try:
            res = attr() if type(attr).__name__ in ("method", "builtin_function_or_method") else attr
        except Exception:  # noqa: BLE001
            continue
        if isinstance(res, (int, float)) and not isinstance(res, bool):
            return float(res)
        if isinstance(res, (tuple, list)):
            nums = [float(x) for x in res
                    if isinstance(x, (int, float)) and not isinstance(x, bool)]
            if len(nums) == 1:
                return nums[0]
            if len(nums) >= 2:
                # 状态位通常是 0/1；公差值在米单位下远小于 1
                if nums[0] in (0.0, 1.0) and nums[1] not in (0.0, 1.0):
                    return nums[1]
                if nums[1] in (0.0, 1.0) and nums[0] not in (0.0, 1.0):
                    return nums[0]
                return nums[1] if meth.endswith("2") else nums[0]
    return None


def _dwg_tol_read_fit(tol, dim):
    """读配合代号，返回 (hole, shaft)；读不到返回 (None, None)。"""
    hole = shaft = None
    try:
        val = _value(tol, "GetHoleFitValue")
        hole = str(val or "").strip() or None
    except Exception:  # noqa: BLE001
        try:
            hole = str(getattr(tol, "HoleFitValue", "") or "").strip() or None
        except Exception:  # noqa: BLE001
            hole = None
    try:
        val = _value(tol, "GetShaftFitValue")
        shaft = str(val or "").strip() or None
    except Exception:  # noqa: BLE001
        try:
            shaft = str(getattr(tol, "ShaftFitValue", "") or "").strip() or None
        except Exception:  # noqa: BLE001
            shaft = None
    if hole is None and shaft is None:
        try:
            combined = str(_value(dim, "GetToleranceFitValues") or "").strip()
        except Exception:  # noqa: BLE001
            combined = ""
        if combined:
            parts = re.split(r"\s*/\s*|\s+", combined, maxsplit=1)
            if len(parts) == 2:
                hole, shaft = parts[0].strip() or None, parts[1].strip() or None
    return hole, shaft


def _dwg_tol_state(dim) -> dict[str, Any]:
    """读取 IDimension.FullName 对应尺寸的公差状态（mm）。"""
    tol = _value(dim, "Tolerance")
    if tol is None:
        raise SwError("NO_TOLERANCE_OBJECT：这条尺寸没有 IDimensionTolerance 对象")
    type_code = int(_value(tol, "Type"))
    state: dict[str, Any] = {
        "type": type_code,
        "typeName": _DWG_TOL_TYPE_NAMES.get(type_code, str(type_code)),
        "minMm": None,
        "maxMm": None,
        "hole": None,
        "shaft": None,
        "fit": None,
        "fitType": None,
        "fitTypeName": None,
    }
    if type_code in (2, 3, 4, 7, 8, 9):
        min_m = _dwg_tol_read_number(tol, "Min")
        max_m = _dwg_tol_read_number(tol, "Max")
        if min_m is not None:
            state["minMm"] = round(min_m * 1000.0, 4)
        if max_m is not None:
            state["maxMm"] = round(max_m * 1000.0, 4)
    if type_code in (7, 8, 9):
        hole, shaft = _dwg_tol_read_fit(tol, dim)
        state["hole"] = hole
        state["shaft"] = shaft
        if hole and shaft:
            state["fit"] = "%s/%s" % (hole, shaft)
        try:
            fit_type = int(_value(tol, "FitType"))
            state["fitType"] = fit_type
            state["fitTypeName"] = _DWG_FIT_TYPE_NAMES.get(fit_type, str(fit_type))
        except Exception:  # noqa: BLE001
            pass
    if state["type"] in (2, 3, 4):
        state["upperMm"] = state["maxMm"]
        state["lowerMm"] = state["minMm"]
    return state


def _dwg_tol_redraw(drw) -> None:
    try:
        _value(drw, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass


def _dwg_tol_set_values(tol, min_m: float, max_m: float) -> bool:
    """写上下偏差（米）。SetValues2 优先，失败再退 SetValues。"""
    try:
        ok = bool(_value(tol, "SetValues2", min_m, max_m, 1, ""))
    except Exception:  # noqa: BLE001
        ok = False
    if ok:
        return True
    try:
        return bool(_value(tol, "SetValues", min_m, max_m))
    except Exception:  # noqa: BLE001
        return False


def _dwg_tol_restore(drw, dim, state: dict[str, Any]) -> None:
    """尽力恢复到写入前状态，避免失败时图面留下半套标注。"""
    try:
        tol = _value(dim, "Tolerance")
        setattr(tol, "Type", int(state["type"]))
        if state["type"] in (2, 3, 4) and state.get("minMm") is not None and state.get("maxMm") is not None:
            _dwg_tol_set_values(tol, state["minMm"] / 1000.0, state["maxMm"] / 1000.0)
        elif state["type"] in (7, 8, 9) and (state.get("hole") or state.get("shaft")):
            try:
                _value(tol, "SetFitValues", state.get("hole") or "", state.get("shaft") or "")
            except Exception:  # noqa: BLE001
                pass
            if state.get("fitType") is not None:
                try:
                    setattr(tol, "FitType", int(state["fitType"]))
                except Exception:  # noqa: BLE001
                    pass
        _dwg_tol_redraw(drw)
    except Exception:  # noqa: BLE001
        pass


def _dwg_tol_close(a, b, eps: float = 0.0006) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) <= eps


def drawing_tolerance(drw, action: str = "set", name: str = "",
                      spec: dict[str, Any] | None = None,
                      nominal_mm=None) -> dict[str, Any]:
    """读写/清除工程图尺寸公差（IDimensionTolerance）。

    action:
      get   只读当前公差（类型、上下偏差、配合代号）
      set   按 spec 写入：symmetric / bilateral / limit / fit / basic / clear
      clear 清除公差（swTolNONE）

    写公差前先按 FullName 找到真实尺寸对象；写入后强制回读，不匹配就回滚并报
    TOL_READBACK_MISMATCH；SolidWorks 拒绝写入报 TOL_SET_FAILED。
    """
    if _doc_type(drw) != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：drawing_tolerance 只对工程图有效（当前是 %s）"
                      % DOC_TYPE_NAMES.get(_doc_type(drw), "未知"))
    act = str(action or "set").strip().lower()
    if act not in ("get", "set", "clear"):
        raise SwError("BAD_REQUEST：action 只认 get / set / clear（收到 %r）" % action)
    target = str(name or "").strip()
    if not target:
        raise SwError("BAD_REQUEST：必须给 name（尺寸 FullName）")

    dims = _dwg_dim_collect(drw, include_sheet=True, with_position=False)
    rec = next((d for d in dims if d["name"] == target), None)
    if rec is None:
        raise SwError("DIM_NOT_FOUND：没找到尺寸 %r（先用 sw_dwg_dimensions action=list 看 FullName）"
                      % target)
    if rec.get("dd") is None:
        raise SwError("DIM_NOT_FOUND：尺寸 %r 没有可用的显示对象" % target)
    dim = _value(rec["dd"], "GetDimension2", 0)
    if dim is None:
        raise SwError("DIM_NOT_FOUND：尺寸 %r 取不到 IDimension" % target)

    before = _dwg_tol_state(dim)
    base = {"action": act, "name": target, "view": rec.get("view"),
            "dimValueMm": rec.get("valueMm")}

    if act == "get":
        return dict(base, ok=True, tolerance=before, before=before)

    if act == "clear":
        spec = {"kind": "clear", "tolType": 0}
    if not isinstance(spec, dict):
        raise SwError("BAD_REQUEST：set 缺少已归一化的公差规格")

    kind = str(spec.get("kind") or "").strip().lower()
    expected_type = int(spec.get("tolType", 0))
    tol = _value(dim, "Tolerance")
    if tol is None:
        raise SwError("NO_TOLERANCE_OBJECT：这条尺寸没有 IDimensionTolerance 对象")

    try:
        setattr(tol, "Type", expected_type)
        if kind in ("symmetric", "bilateral", "limit"):
            min_m = float(spec["minMm"]) / 1000.0
            max_m = float(spec["maxMm"]) / 1000.0
            ok = _dwg_tol_set_values(tol, min_m, max_m)
            if not ok:
                _dwg_tol_restore(drw, dim, before)
                raise SwError("TOL_SET_FAILED：SolidWorks 拒绝写入 %s 公差 %+g/%+g mm"
                              % (kind, spec["minMm"], spec["maxMm"]))
        elif kind in ("fit", "fit_only"):
            try:
                ok = bool(_value(tol, "SetFitValues",
                                 str(spec.get("hole") or ""), str(spec.get("shaft") or "")))
            except Exception as exc:  # noqa: BLE001
                _dwg_tol_restore(drw, dim, before)
                raise SwError("TOL_SET_FAILED：SetFitValues 调用失败（%s）" % exc)
            if not ok:
                _dwg_tol_restore(drw, dim, before)
                raise SwError("TOL_SET_FAILED：SolidWorks 拒绝写入配合代号 %s"
                              % spec.get("fitDisplay", ""))
        elif kind in ("basic", "clear"):
            pass
        else:
            raise SwError("BAD_REQUEST：未知公差 kind %r" % kind)
    except SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        _dwg_tol_restore(drw, dim, before)
        raise SwError("TOL_SET_FAILED：写公差异常（%s）" % exc)

    _dwg_tol_redraw(drw)
    after = _dwg_tol_state(dim)

    # ---------- 强制回读校验 ----------
    mismatch = None
    if after["type"] != expected_type:
        mismatch = "公差类型 期望 %s(%d)，回读 %s(%d)" % (
            _DWG_TOL_TYPE_NAMES.get(expected_type, "?"), expected_type,
            after["typeName"], after["type"])
    elif kind == "symmetric":
        val = float(spec["valueMm"])
        got_max = after.get("maxMm")
        got_min = after.get("minMm")
        ok_min = _dwg_tol_close(got_min, -val) or _dwg_tol_close(got_min, val)
        if not (_dwg_tol_close(got_max, val) and ok_min):
            mismatch = "对称公差 期望 ±%g mm，回读 min=%s / max=%s mm" % (val, got_min, got_max)
    elif kind in ("bilateral", "limit"):
        if not (_dwg_tol_close(after.get("minMm"), spec["minMm"])
                and _dwg_tol_close(after.get("maxMm"), spec["maxMm"])):
            mismatch = "公差 期望 下 %+g / 上 %+g mm，回读 下 %s / 上 %s mm" % (
                spec["minMm"], spec["maxMm"], after.get("minMm"), after.get("maxMm"))
    elif kind in ("fit", "fit_only"):
        want_h = str(spec.get("hole") or "").strip()
        want_s = str(spec.get("shaft") or "").strip()
        got_h = after.get("hole")
        got_s = after.get("shaft")
        if (got_h is None and got_s is None):
            # 个别 SW 版本/pywin32 组合读不回 GetHoleFitValue；写入已成功，明确标未核验
            after["readbackWarning"] = "回读不到孔/轴配合代号，需用 get 或界面复核"
        elif (got_h or "").casefold() != want_h.casefold() or (got_s or "").casefold() != want_s.casefold():
            mismatch = "配合代号 期望 %s/%s，回读 %s/%s" % (want_h, want_s, got_h, got_s)

    if mismatch:
        _dwg_tol_restore(drw, dim, before)
        raise SwError("TOL_READBACK_MISMATCH：%s（已尝试恢复原公差）" % mismatch)

    return dict(base, ok=True, tolerance=after, before=before, after=after,
                readbackVerified=not bool(after.get("readbackWarning")))


_DWG_SF_SYM_TYPES = {
    "basic": 0,
    "machining": 1, "machining_required": 1, "machiningrequired": 1,
    "no_machining": 2, "nomachining": 2, "dont_machine": 2,
}


_DWG_SF_SYM_NAMES = {0: "basic", 1: "machining", 2: "no_machining"}


_DWG_DATUM_STYLES = {0: "default", 1: "square", 2: "round_gb"}


# T27：SolidWorks 2022+ 原生 GTol（GtolFrame XML）。特性名与官方符号名对齐，
# 中文别名只做入口归一，输出仍写官方 IGTOL-* 符号名。
_DWG_GTOL_SYMBOLS = {
    "straightness": "IGTOL-STRAIGHT",
    "flatness": "IGTOL-FLAT",
    "circularity": "IGTOL-CIRC",
    "cylindricity": "IGTOL-CYL",
    "line_profile": "IGTOL-LPROF",
    "surface_profile": "IGTOL-SPROF",
    "parallelism": "IGTOL-PARA",
    "perpendicularity": "IGTOL-PERP",
    "angularity": "IGTOL-ANGULAR",
    "position": "IGTOL-POSI",
    "concentricity": "IGTOL-CONC",
    "symmetry": "IGTOL-SYMMETRY",
    "circular_runout": "IGTOL-SRUN",
    "total_runout": "IGTOL-TRUN",
}
_DWG_GTOL_CHAR_ALIASES = {
    "直线度": "straightness",
    "平面度": "flatness",
    "圆度": "circularity",
    "圆柱度": "cylindricity",
    "线轮廓度": "line_profile",
    "面轮廓度": "surface_profile",
    "平行度": "parallelism",
    "垂直度": "perpendicularity",
    "倾斜度": "angularity",
    "位置度": "position",
    "同轴度": "concentricity",
    "对称度": "symmetry",
    "圆跳动": "circular_runout",
    "全跳动": "total_runout",
}
_DWG_GTOL_CHAR_NAMES = {value: key for key, value in _DWG_GTOL_CHAR_ALIASES.items()}
_DWG_GTOL_FORM = {"straightness", "flatness", "circularity", "cylindricity"}
_DWG_GTOL_DATUM_REQUIRED = (
    set(_DWG_GTOL_SYMBOLS) - _DWG_GTOL_FORM
    - {"line_profile", "surface_profile"}
)
_DWG_GTOL_DIAMETER_ALLOWED = {
    "straightness", "position", "parallelism", "perpendicularity",
    "angularity", "concentricity",
}
_DWG_GTOL_MATERIAL_NAMES = {
    "M": "MaximumMaterialCondition",
    "L": "LeastMaterialCondition",
    "S": "RegardlessToFeatureSize",
}


def _dwg_gtol_characteristic(value) -> str:
    raw = str(value or "").strip()
    key = _DWG_GTOL_CHAR_ALIASES.get(raw, raw.lower().replace("-", "_").replace(" ", "_"))
    if key not in _DWG_GTOL_SYMBOLS:
        raise SwError(
            "BAD_REQUEST：不支持的形位公差特性 %r；可选 %s（或对应中文名）"
            % (value, "/".join(_DWG_GTOL_SYMBOLS))
        )
    return key


def _dwg_gtol_tolerance_text(value) -> str:
    """把显式公差值归一成有限非指数十进制字符串；不接受布尔或猜测默认值。"""
    if isinstance(value, bool) or value is None:
        raise SwError("BAD_REQUEST：公差必须显式给出为大于 0 的数值（如 0.015）")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)) or float(value) <= 0:
            raise SwError("BAD_REQUEST：公差必须为有限正数")
        text = format(float(value), ".15g")
        if "e" in text.lower():
            from decimal import Decimal
            text = format(Decimal(str(value)), "f")
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"\d+(?:\.\d+)?", text):
            raise SwError("BAD_REQUEST：公差字符串必须是普通十进制数（如 \"0.015\"）")
    else:
        raise SwError("BAD_REQUEST：公差只接受数字或普通十进制字符串")
    from decimal import Decimal, InvalidOperation
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:  # pragma: no cover - 上面的格式校验已挡住
        raise SwError("BAD_REQUEST：公差数值无效") from exc
    if not dec.is_finite() or dec <= 0:
        raise SwError("BAD_REQUEST：公差必须大于 0")
    # 去掉无意义的尾随 0，但不把 10 变成 1E+1。
    out = format(dec, "f").rstrip("0").rstrip(".")
    return out or "0"


def _dwg_gtol_datums(datums) -> list[str]:
    if datums is None:
        return []
    if isinstance(datums, str):
        items = [datums]
    elif isinstance(datums, (list, tuple)):
        items = list(datums)
    else:
        raise SwError("BAD_REQUEST：datums 必须是基准字母数组（如 [\"A\"]）")
    out: list[str] = []
    for item in items:
        if isinstance(item, dict):
            item = item.get("label")
        label = str(item or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{1,2}", label):
            raise SwError("BAD_REQUEST：基准标识无效 %r（只接受 1-2 位大写字母）" % (item,))
        if label in out:
            raise SwError("BAD_REQUEST：同一公差框内基准标识不得重复（%s）" % label)
        out.append(label)
    if len(out) > 3:
        raise SwError("BAD_REQUEST：一个公差框最多 3 个顺序基准")
    return out


def _dwg_gtol_material(value):
    if value in (None, ""):
        return None
    key = str(value).strip().upper()
    if key not in _DWG_GTOL_MATERIAL_NAMES:
        raise SwError("BAD_REQUEST：materialCondition 只认 M / L / S（收到 %r）" % (value,))
    return key


def _dwg_gtol_build_xml(characteristic: str, tolerance, diameter: bool,
                        datums, material_condition=None) -> str:
    char = _dwg_gtol_characteristic(characteristic)
    tol = _dwg_gtol_tolerance_text(tolerance)
    if not isinstance(diameter, bool):
        raise SwError("BAD_REQUEST：diameter 必须为布尔值")
    refs = _dwg_gtol_datums(datums)
    cond = _dwg_gtol_material(material_condition)
    if char in _DWG_GTOL_FORM and refs:
        raise SwError("BAD_REQUEST：形状公差不能引用基准（%s）" % char)
    if char in _DWG_GTOL_DATUM_REQUIRED and not refs:
        raise SwError("BAD_REQUEST：%s 必须显式提供基准 datums" % char)
    if diameter and char not in _DWG_GTOL_DIAMETER_ALLOWED:
        raise SwError("BAD_REQUEST：%s 不支持圆柱公差带（diameter=true）" % char)
    if cond is not None and (char not in {"position", "straightness"} or not diameter):
        raise SwError("BAD_REQUEST：材料条件只支持带圆柱公差带的位置度或轴线直线度")

    root = ET.Element("GtolFrame")
    ET.SubElement(root, "ToleranceSymbol").text = _DWG_GTOL_SYMBOLS[char]
    limits = ET.SubElement(root, "ToleranceRangeInfo")
    ET.SubElement(limits, "PrimaryToleranceValue").text = tol
    ET.SubElement(limits, "PrimaryRangeSymbol").text = "phi" if diameter else ""
    if cond:
        material = ET.SubElement(root, "MaterialCondition")
        ET.SubElement(material, _DWG_GTOL_MATERIAL_NAMES[cond]).text = "true"
    for index in range(3):
        compartment = ET.SubElement(root, "DatumCompartment")
        if index < len(refs):
            detail = ET.SubElement(compartment, "DatumDetail")
            ET.SubElement(detail, "DatumLetter").text = refs[index]
    return ET.tostring(root, encoding="unicode", short_empty_elements=False)


def _dwg_gtol_verify_xml(actual, expected: str) -> None:
    if not isinstance(actual, str) or not actual or len(actual) > 65536 or "<!" in actual:
        raise SwError("ANNOT_READBACK_MISMATCH：GTol XML 回读无效")
    try:
        wanted = ET.fromstring(expected)
        found = ET.fromstring(actual)
    except ET.ParseError as exc:
        raise SwError("ANNOT_READBACK_MISMATCH：GTol XML 回读无法解析") from exc

    def compare(a, b, path):
        if a.tag != b.tag or a.attrib != b.attrib:
            return path + "（实际节点 %s）" % b.tag
        if (a.text or "") != (b.text or "") or (a.tail or "") != (b.tail or ""):
            return path + "（预期 %r，实际 %r）" % (a.text, b.text)
        if len(a) != len(b):
            return path + "（子节点数不同：%s）" % ",".join(child.tag for child in b)
        for index, (ca, cb) in enumerate(zip(a, b), 1):
            diff = compare(ca, cb, path + "/%s[%d]" % (ca.tag, index))
            if diff:
                return diff
        return None

    diff = compare(wanted, found, "GtolFrame")
    if diff:
        raise SwError("ANNOT_READBACK_MISMATCH：GTol 内容回读不一致：%s" % diff)


def _dwg_gtol_frame_xmls(symbol) -> list[str]:
    out: list[str] = []
    try:
        count = int(_value(symbol, "GetFrameCount") or 0)
    except Exception:  # noqa: BLE001
        return out
    for index in range(1, count + 1):
        try:
            frame = _value(symbol, "GetFrame", index)
            xml = str(_value(frame, "GetSymbolXml") or "")
        except Exception:  # noqa: BLE001
            xml = ""
        out.append(xml)
    return out


def _dwg_gtol_parse_summary(xml: str) -> dict[str, Any]:
    try:
        root = ET.fromstring(xml or "")
    except ET.ParseError:
        return {"xml": xml}
    symbol = (root.findtext("ToleranceSymbol") or "").strip()
    tol = (root.findtext("ToleranceRangeInfo/PrimaryToleranceValue") or "").strip()
    range_sym = (root.findtext("ToleranceRangeInfo/PrimaryRangeSymbol") or "").strip()
    datums = [
        (node.text or "").strip()
        for node in root.findall("DatumCompartment/DatumDetail/DatumLetter")
        if (node.text or "").strip()
    ]
    char = next((k for k, v in _DWG_GTOL_SYMBOLS.items() if v == symbol), symbol)
    return {
        "characteristic": char,
        "characteristicName": _DWG_GTOL_CHAR_NAMES.get(char, char),
        "symbol": symbol,
        "tolerance": tol,
        "diameter": range_sym == "phi",
        "datums": datums,
        "xml": xml,
    }


def _dwg_gtol_text(summary: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in summary:
        if not item.get("symbol"):
            continue
        bits = [str(item.get("characteristicName") or item.get("characteristic") or "GTol"),
                str(item.get("tolerance") or "?")]
        if item.get("diameter"):
            bits.insert(1, "Ø")
        if item.get("datums"):
            bits.append("基准 " + "|".join(item["datums"]))
        parts.append(" ".join(bits))
    return "；".join(parts)


_DWG_ATTACH_OFFSET_MM = (12.0, 12.0)


def _dwg_ann_redraw(drw) -> None:
    try:
        _value(drw, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass


def _dwg_view_list(drw) -> list:
    out = []
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while view is not None and guard < 64:
        guard += 1
        out.append(view)
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _dwg_ann_pos_mm(ann):
    try:
        pos = _xyz_mm(_value(ann, "GetPosition"))
        return [round(pos[0], 4), round(pos[1], 4)]
    except Exception:  # noqa: BLE001
        return None


def _dwg_ann_base(ann, view_name: str, vtype: int) -> dict[str, Any]:
    name = ""
    try:
        name = str(_value(ann, "GetName") or "")
    except Exception:  # noqa: BLE001
        pass
    attached_count = 0
    try:
        attached_count = int(_value(ann, "GetAttachedEntityCount2") or 0)
    except Exception:  # noqa: BLE001
        pass
    return {
        "name": name,
        "view": view_name,
        "viewType": vtype,
        "viewKind": "sheet" if vtype == VIEW_TYPE_SHEET else "model",
        "attached": attached_count > 0,
        "attachedCount": attached_count,
        "positionMm": _dwg_ann_pos_mm(ann),
    }


def _dwg_sf_state(sf, ann, view_name: str, vtype: int) -> dict[str, Any]:
    rec = _dwg_ann_base(ann, view_name, vtype)
    stype = None
    for meth in ("GetSymbolType", "GetSymbol"):
        try:
            val = _value(sf, meth)
            if val is not None:
                stype = int(val)
                break
        except Exception:  # noqa: BLE001
            continue
    texts: dict[str, str] = {}
    for idx, key in (
        (1, "materialAllowance"), (2, "productionMethod"),
        (3, "samplingLength"), (4, "otherRoughness"),
        (5, "maxRoughness"), (6, "minRoughness"),
        (7, "roughnessSpacing"),
    ):
        try:
            val = str(_value(sf, "GetText", idx) or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if val:
            texts[key] = val
    try:
        is_attached = bool(_value(sf, "IsAttached"))
        rec["isAttached"] = is_attached
        rec["attached"] = bool(rec["attached"] or is_attached)
    except Exception:  # noqa: BLE001
        pass
    rec.update({
        "symbolType": stype,
        "symbolTypeName": _DWG_SF_SYM_NAMES.get(stype, str(stype) if stype is not None else None),
        "text": texts.get("maxRoughness", ""),
        "texts": texts,
    })
    return rec


def _dwg_datum_state(tag, ann, view_name: str, vtype: int) -> dict[str, Any]:
    rec = _dwg_ann_base(ann, view_name, vtype)
    label = None
    try:
        label = str(_value(tag, "GetLabel") or "").strip()
    except Exception:  # noqa: BLE001
        label = None
    style = None
    try:
        style = int(_value(tag, "GetDisplayStyle"))
    except Exception:  # noqa: BLE001
        style = None
    rec.update({
        "label": label,
        "displayStyle": style,
        "displayStyleName": _DWG_DATUM_STYLES.get(style, str(style) if style is not None else None),
    })
    return rec


def _dwg_gtol_state(symbol, ann, view_name: str, vtype: int) -> dict[str, Any]:
    rec = _dwg_ann_base(ann, view_name, vtype)
    fmt = None
    try:
        fmt = int(_value(symbol, "GetFormat"))
    except Exception:  # noqa: BLE001
        fmt = None
    xmls = _dwg_gtol_frame_xmls(symbol)
    frames = [_dwg_gtol_parse_summary(xml) for xml in xmls]
    # 旧式（format=1）GTol 没有 GtolFrame XML：按文本段回读，避免 list 看似“空框”。
    legacy_texts: list[str] = []
    try:
        cnt = int(_value(symbol, "GetTextCount") or 0)
    except Exception:  # noqa: BLE001
        cnt = 0
    for i in range(max(0, min(cnt, 32))):
        try:
            t = str(_value(symbol, "GetTextAtIndex", i) or "").strip()
        except Exception:  # noqa: BLE001
            t = ""
        if t:
            legacy_texts.append(t)
    text = _dwg_gtol_text(frames)
    if not text and legacy_texts:
        text = " ".join(legacy_texts)
    rec.update({
        "format": fmt,
        "frameCount": len(frames),
        "frames": frames,
        "legacyTexts": legacy_texts,
        "text": text,
    })
    return rec


def _dwg_public(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if not str(k).startswith("_")}


def _dwg_collect_sf(drw) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for view in _dwg_view_list(drw):
        vname, vtype = _view_meta(view)
        items = None
        try:
            raw = _value(view, "GetSFSymbols")
            if raw is not None:
                items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
        except Exception:  # noqa: BLE001
            items = None
        if items is None:
            items = []
            try:
                cnt = int(_value(view, "GetSFSymbolCount") or 0)
                if cnt > 0:
                    raw = _value(view, "IGetSFSymbols", cnt)
                    if raw is not None:
                        items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
            except Exception:  # noqa: BLE001
                items = []
        for sf in (items or []):
            if sf is None:
                continue
            try:
                ann = _value(sf, "GetAnnotation")
            except Exception:  # noqa: BLE001
                ann = None
            if ann is None:
                continue
            rec = _dwg_sf_state(sf, ann, vname, vtype)
            rec["_sf"] = sf
            rec["_ann"] = ann
            out.append(rec)
    return out


def _dwg_collect_datum(drw) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for view in _dwg_view_list(drw):
        vname, vtype = _view_meta(view)
        items: list = []
        try:
            raw = _value(view, "GetDatumTags")
            if raw is not None:
                items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
        except Exception:  # noqa: BLE001
            items = []
        if not items:
            try:
                cnt = int(_value(view, "GetDatumTagCount") or 0)
                if cnt > 0:
                    tag = _value(view, "GetFirstDatumTag")
                    guard = 0
                    while tag is not None and guard < 64:
                        guard += 1
                        items.append(tag)
                        try:
                            tag = _value(tag, "GetNext")
                        except Exception:  # noqa: BLE001
                            break
            except Exception:  # noqa: BLE001
                pass
        for tag in items:
            if tag is None:
                continue
            try:
                ann = _value(tag, "GetAnnotation")
            except Exception:  # noqa: BLE001
                ann = None
            if ann is None:
                continue
            rec = _dwg_datum_state(tag, ann, vname, vtype)
            rec["_tag"] = tag
            rec["_ann"] = ann
            out.append(rec)
    return out


def _dwg_collect_gtol(drw) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for view in _dwg_view_list(drw):
        vname, vtype = _view_meta(view)
        items: list = []
        try:
            raw = _value(view, "GetGTols")
            if raw is not None:
                items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
        except Exception:  # noqa: BLE001
            items = []
        for sym in items:
            if sym is None:
                continue
            try:
                ann = _value(sym, "GetAnnotation")
            except Exception:  # noqa: BLE001
                ann = None
            if ann is None:
                continue
            rec = _dwg_gtol_state(sym, ann, vname, vtype)
            rec["_gtol"] = sym
            rec["_ann"] = ann
            out.append(rec)
    return out


def _dwg_ann_delete(drw, ann) -> bool:
    """选中并删除一条标注（粗糙度符号/基准标签共用）。"""
    try:
        _value(drw, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    ok = False
    try:
        ok = bool(_value(ann, "Select2", False, 0))
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        try:
            if int(_selection_count(drw) or 0) < 1:
                return False
        except Exception:  # noqa: BLE001
            return False
    try:
        _value(drw, "EditDelete")
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass
    return True


def _dwg_mid_mm(geo, view) -> list[float]:
    pts = list((geo or {}).get("ptsMm") or [])
    if pts:
        if len(pts) >= 2:
            return [(float(pts[0][0]) + float(pts[1][0])) / 2.0,
                    (float(pts[0][1]) + float(pts[1][1])) / 2.0]
        return [float(pts[0][0]), float(pts[0][1])]
    outline = _view_outline_mm(view) or [0, 0, 0, 0]
    return [(outline[0] + outline[2]) / 2.0, (outline[1] + outline[3]) / 2.0]


def _dwg_activate_and_select_edge(drw, view, target):
    """解析并选中视图里的实体；返回 (ent, geom)。与 drawing_dimension 同款激活/兜底。"""
    vname, _ = _view_meta(view)
    try:
        cur = _value(drw, "ActiveDrawingView")
        cur_name = str(_value(cur, "Name") or "") if cur is not None else ""
    except Exception:  # noqa: BLE001
        cur_name = ""
    if cur_name != vname:
        try:
            _value(drw, "ActivateView", vname)
        except Exception:  # noqa: BLE001
            pass
    try:
        _value(drw, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    ent, geo = _dwg_target(view, target, drw=drw)
    ok = _select_entity(ent, False, view)
    cnt = _selection_count(drw)
    if (not ok) or (cnt is not None and cnt < 1):
        try:
            ok2 = bool(view.SelectEntity(ent, False))
        except Exception:  # noqa: BLE001
            ok2 = False
        cnt2 = _selection_count(drw)
        if (not ok2) or (cnt2 is not None and cnt2 < 1):
            raise SwError("PICK_FAILED：没选中视图实体（选择器 %r，选中数 %s）"
                          % (target, cnt2 if cnt2 is not None else cnt))
    return ent, geo


def _dwg_gtol_select_target(drw, view, target):
    """T27：按父项目 `SelectionManager.CreateSelectData` + `data.View=view` 选边。

    `InsertGtol` / `InsertDatumTag2` 是否把标注挂到指定视图边，取决于选中数据
    里的 View；只用空 `DISPATCH` 的 `Select4` 在部分场景会选中实体却丢视图上下文。
    """
    vname, _ = _view_meta(view)
    try:
        cur = _value(drw, "ActiveDrawingView")
        cur_name = str(_value(cur, "Name") or "") if cur is not None else ""
    except Exception:  # noqa: BLE001
        cur_name = ""
    if cur_name != vname:
        try:
            _value(drw, "ActivateView", vname)
        except Exception:  # noqa: BLE001
            pass
    try:
        _value(drw, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    ent, geo = _dwg_target(view, target, drw=drw)
    selected = False
    try:
        mgr = _value(drw, "SelectionManager")
        data = _value(mgr, "CreateSelectData")
        try:
            data.View = view
        except Exception:  # noqa: BLE001
            try:
                setattr(data, "View", view)
            except Exception:  # noqa: BLE001
                pass
        selected = bool(_value(ent, "Select4", False, data))
    except Exception:  # noqa: BLE001
        selected = False
    if not selected:
        selected = _select_entity(ent, False, view)
    cnt = _selection_count(drw)
    if (not selected) or (cnt is not None and cnt < 1):
        raise SwError("PICK_FAILED：没选中视图实体（选择器 %r，选中数 %s）"
                      % (target, cnt))
    return ent, geo


def _dwg_gtol_attachment_check(ann, target_ent, app=None) -> dict[str, Any]:
    """回读标注的真实挂接对象；优先用 GetAttachedEntities3/Count3。"""
    info: dict[str, Any] = {
        "method": "count2",
        "attachedCount": 0,
        "attached": False,
        "targetSame": None,
        "verified": False,
    }
    count2 = 0
    try:
        count2 = int(_value(ann, "GetAttachedEntityCount2") or 0)
    except Exception:  # noqa: BLE001
        count2 = 0
    info["attachedCount"] = count2
    info["attached"] = count2 > 0
    info["verified"] = count2 > 0

    count3 = None
    try:
        count3 = int(_value(ann, "GetAttachedEntityCount3") or 0)
    except Exception:  # noqa: BLE001
        count3 = None
    if count3 is None:
        return info
    info["method"] = "entities3"
    info["attachedCount"] = count3
    info["attached"] = count3 > 0
    info["verified"] = False
    if count3 != 1:
        return info
    try:
        raw = _value(ann, "GetAttachedEntities3")
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None:
        return info
    items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    if len(items) != 1 or items[0] is None:
        return info
    info["verified"] = True
    if target_ent is not None and app is not None:
        try:
            same = int(_value(app, "IsSame", target_ent, items[0]) or 0)
            info["targetSame"] = (same == 1)
            info["verified"] = (same == 1)
        except Exception:  # noqa: BLE001
            info["targetSame"] = None
    return info


def _dwg_gtol_set_position(ann, position_mm) -> list[float]:
    if position_mm is None:
        raise SwError("BAD_REQUEST：形位公差挂边时必须给 positionMm（[x,y] 图纸 mm）")
    try:
        if isinstance(position_mm, (str, bytes)) or len(position_mm) < 2:
            raise ValueError
        px, py = float(position_mm[0]), float(position_mm[1])
        if not (math.isfinite(px) and math.isfinite(py)):
            raise ValueError
    except Exception as exc:  # noqa: BLE001
        raise SwError("BAD_REQUEST：positionMm 必须是两个有限数字 [x,y]") from exc
    if not bool(_value(ann, "SetPosition", px * 0.001, py * 0.001, 0.0)):
        raise SwError("ANNOT_POSITION_FAILED：SetPosition(%g, %g)mm 返回 False" % (px, py))
    actual = _dwg_ann_pos_mm(ann)
    if actual is None:
        raise SwError("ANNOT_POSITION_FAILED：SetPosition 后读不到标注位置")
    if abs(float(actual[0]) - px) > 0.02 or abs(float(actual[1]) - py) > 0.02:
        raise SwError("ANNOT_POSITION_FAILED：标注位置回读不符（期望 %g,%g，实际 %s）"
                      % (px, py, actual))
    return actual


def _dwg_sf_text(ra=None, text: str = "") -> str:
    raw_text = str(text or "").strip()
    if raw_text:
        return raw_text
    if ra is None:
        raise SwError("BAD_REQUEST：必须给 ra（如 3.2，单位 μm）或 text（如 \"Ra 3.2\"）")
    if isinstance(ra, bool):
        raise SwError("BAD_REQUEST：ra 必须是数字或字符串（收到 bool）")
    if isinstance(ra, (int, float)):
        val = float(ra)
        if val <= 0:
            raise SwError("BAD_REQUEST：ra 必须 > 0（收到 %r）" % ra)
        return "Ra %g" % val
    s = str(ra).strip()
    if not s:
        raise SwError("BAD_REQUEST：ra 不能为空")
    if re.match(r"^ra\s*", s, re.IGNORECASE):
        rest = s[2:].strip()
        if not rest:
            raise SwError("BAD_REQUEST：ra 缺少数值（收到 %r）" % ra)
        return "Ra " + rest
    return "Ra " + s


def _dwg_sf_symbol_type(value) -> int:
    if value is None or str(value).strip() == "":
        return 1
    raw = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if raw.isdigit():
        code = int(raw)
        if code in _DWG_SF_SYM_NAMES:
            return code
    if raw in _DWG_SF_SYM_TYPES:
        return _DWG_SF_SYM_TYPES[raw]
    raise SwError("BAD_REQUEST：symbolType 只认 %s（收到 %r）"
                  % ("/".join(("basic", "machining", "no_machining")), value))


def _dwg_datum_label(value) -> str:
    raw = str(value if value is not None and str(value).strip() else "A").strip().upper()
    if not re.match(r"^[A-Z0-9]{1,4}$", raw):
        raise SwError("BAD_REQUEST：基准标签只认 1-4 位字母/数字（如 A/B/C），收到 %r" % value)
    return raw


def _dwg_ann_name_diff(all_recs, before_names: set[str]):
    return [r for r in all_recs if r.get("name") and r["name"] not in before_names]


def _dwg_ann_targets(name: str, names) -> list[str]:
    targets: list[str] = []
    if names:
        if isinstance(names, str):
            names = [names]
        for item in names:
            s = str(item or "").strip()
            if s:
                targets.append(s)
    if str(name or "").strip():
        targets.insert(0, str(name).strip())
    out: list[str] = []
    seen: set[str] = set()
    for item in targets:
        if item not in seen:
            seen.add(item)
            out.append(item)
    if not out:
        raise SwError("BAD_REQUEST：delete 必须给 name 或 names（先用 action=list 看标注名）")
    return out


def drawing_roughness(drw, action: str = "add", name: str = "", names=None,
                      ra=None, text: str = "", symbol_type="machining",
                      target=None, view_name: str = "",
                      position_mm=None, offset_mm=None) -> dict[str, Any]:
    """工程图表面粗糙度符号（ISFSymbol）：add / list / delete。

    add：
      - 给 target（与 sw_dwg_pick 同款的 {"type":"EDGE","index":N}）时先选中边，
        用 LeaderType=1 挂到边上并带引线，IsAttached=True；
      - 不给 target 时建独立符号，必须给 positionMm；
      - positionMm 是符号标注位置（图纸 mm），更新用 Annotation.SetPosition；
        挂接符号不给 positionMm 时默认放在所选边中点右上 12mm。
      - 写后强制回读文本、符号类型、挂接状态与位置，不一致回滚并报
        ANNOT_READBACK_MISMATCH。
    """
    if _doc_type(drw) != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：drawing_roughness 只对工程图有效（当前是 %s）"
                      % DOC_TYPE_NAMES.get(_doc_type(drw), "未知"))
    act = str(action or "add").strip().lower()
    if act not in ("add", "list", "delete"):
        raise SwError("BAD_REQUEST：action 只认 add / list / delete（收到 %r）" % action)

    if act == "list":
        recs = _dwg_collect_sf(drw)
        want_view = str(view_name or "").strip()
        if want_view:
            recs = [r for r in recs if r.get("view") == want_view]
        items = [_dwg_public(r) for r in recs]
        return {"ok": True, "action": "list", "kind": "roughness",
                "items": items, "count": len(items)}

    if act == "delete":
        targets = _dwg_ann_targets(name, names)
        recs = _dwg_collect_sf(drw)
        before = len(recs)
        by_name = {r["name"]: r for r in recs if r.get("name")}
        deleted: list[str] = []
        missing: list[str] = []
        failed: list[str] = []
        for target_name in targets:
            rec = by_name.get(target_name)
            if rec is None:
                missing.append(target_name)
                continue
            if _dwg_ann_delete(drw, rec["_ann"]):
                deleted.append(target_name)
            else:
                failed.append(target_name)
        _dwg_ann_redraw(drw)
        after_recs = _dwg_collect_sf(drw)
        after_names = {r.get("name") for r in after_recs}
        still_present = [n for n in deleted if n in after_names]
        return {"ok": bool(deleted) and not missing and not failed and not still_present,
                "action": "delete", "kind": "roughness",
                "deleted": deleted, "missing": missing, "failed": failed,
                "stillPresent": still_present,
                "before": before, "after": len(after_recs)}

    # ---------------- add ----------------
    want_text = _dwg_sf_text(ra, text)
    sym_code = _dwg_sf_symbol_type(symbol_type)
    view = None
    ent = None
    geo = {}
    pos: list[float] | None = None
    if target is not None:
        view = _view_find(drw, str(view_name or ""))
        ent, geo = _dwg_activate_and_select_edge(drw, view, target)
        if position_mm is not None:
            pos = [float(position_mm[0]), float(position_mm[1])]
        else:
            mid = _dwg_mid_mm(geo, view)
            off = _DWG_ATTACH_OFFSET_MM
            if offset_mm is not None:
                off = (float(offset_mm[0]), float(offset_mm[1]))
            pos = [mid[0] + off[0], mid[1] + off[1]]
    else:
        if position_mm is None:
            raise SwError("BAD_REQUEST：不挂边（没给 target）时必须给 positionMm（符号落点）")
        pos = [float(position_mm[0]), float(position_mm[1])]

    before = _dwg_collect_sf(drw)
    before_names = {r.get("name") for r in before if r.get("name")}
    created_ann = None
    created_name = ""
    try:
        ext = _value(drw, "Extension")
        if ext is None:
            raise SwError("ANNOT_ADD_FAILED：取不到工程图 Extension，无法 InsertSurfaceFinishSymbol3")
        leader_type = 1 if target is not None else 0
        sf = _value(ext, "InsertSurfaceFinishSymbol3",
                    sym_code, leader_type, 0.0, 0.0, 0.0,
                    0, 0,
                    "", "", "", "",
                    want_text, "", "")
        if sf is None:
            raise SwError("ANNOT_ADD_FAILED：InsertSurfaceFinishSymbol3 返回空（符号没建成）")
        ann = _value(sf, "GetAnnotation")
        if ann is None:
            raise SwError("ANNOT_ADD_FAILED：新建粗糙度符号取不到 IAnnotation")
        created_ann = ann
        created_name = str(_value(ann, "GetName") or "")
        if not created_name or created_name in before_names:
            raise SwError("ANNOT_ADD_FAILED：没有拿到新标注名（%r 已存在或为空）" % created_name)

        ok_pos = bool(_value(ann, "SetPosition", pos[0] * 0.001, pos[1] * 0.001, 0.0))
        if not ok_pos:
            raise SwError("ANNOT_POSITION_FAILED：SetPosition(%g, %g)mm 返回 False"
                          % (pos[0], pos[1]))
        _dwg_ann_redraw(drw)

        after = _dwg_collect_sf(drw)
        rec = next((r for r in after if r.get("name") == created_name), None)
        if rec is None:
            raise SwError("ANNOT_READBACK_MISMATCH：新建符号 %s 回读不到" % created_name)
        want_attached = target is not None
        mismatch = None
        if rec.get("text") != want_text:
            mismatch = "文本 期望 %r，回读 %r" % (want_text, rec.get("text"))
        elif rec.get("symbolType") != sym_code:
            mismatch = "符号类型 期望 %s(%s)，回读 %s(%s)" % (
                sym_code, _DWG_SF_SYM_NAMES.get(sym_code),
                rec.get("symbolType"), rec.get("symbolTypeName"))
        elif bool(rec.get("attached")) != want_attached:
            mismatch = "挂接状态 期望 %s，回读 %s（attachedCount=%s）" % (
                want_attached, rec.get("attached"), rec.get("attachedCount"))
        else:
            got_pos = rec.get("positionMm")
            if (not got_pos or abs(got_pos[0] - pos[0]) > 0.75
                    or abs(got_pos[1] - pos[1]) > 0.75):
                mismatch = "位置 期望 (%g, %g)mm，回读 %s" % (pos[0], pos[1], got_pos)
        if mismatch:
            raise SwError("ANNOT_READBACK_MISMATCH：%s（已回滚新建符号）" % mismatch)

        # 壳体_v5.1：独立 positionMm 放置回包 attached=false 但未明确提示；
        # 这里把「挂边引线」回读成 attachment（attached/targetSame/verified），
        # 独立符号显式回 attached=false + warning，避免误以为已挂到尺寸/表面。
        attachment = _dwg_gtol_attachment_check(
            ann, ent if target is not None else None,
            app=_dwg_app() if target is not None else None)
        if target is not None and attachment.get("targetSame") is False:
            raise SwError(
                "ANNOT_READBACK_MISMATCH：粗糙度符号挂接对象与目标边不一致"
                "（attachment=%s，已回滚新建符号）" % attachment)
        attached = bool(rec.get("attached"))
        item = _dwg_public(rec)
        out = {
            "ok": True, "action": "add", "kind": "roughness",
            "name": created_name, "view": rec.get("view"),
            "item": item, "readbackVerified": True,
            "attached": attached,
            "attachedCount": rec.get("attachedCount"),
            "leaderType": leader_type,
            "attachment": attachment,
            "attachmentVerified": bool(attachment.get("verified")),
            "requestedText": want_text, "requestedSymbolType": sym_code,
            "positionMm": pos, "before": len(before), "after": len(after),
        }
        if target is None and not attached:
            out["warning"] = (
                "独立粗糙度符号未挂任何实体（attached=false）：不能随尺寸/视图移动，"
                "也不能当作挂在表面或引线上的粗糙度；需要挂边请改用 target 边选择器"
                "（LeaderType=1 带引线）并用 attachmentVerified 复核")
        return out
    except SwError:
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise
    except Exception as exc:  # noqa: BLE001
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise SwError("ANNOT_ADD_FAILED：新建粗糙度符号异常（%s: %s）"
                      % (type(exc).__name__, str(exc)[:160]))
    finally:
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass


def drawing_datum(drw, action: str = "add", name: str = "", names=None,
                  label="A", target=None, view_name: str = "",
                  position_mm=None, display_style: str = "") -> dict[str, Any]:
    """工程图基准标签（IDatumTag）：add / list / delete。

    add 必须给 target（视图边实体选择器，与 sw_dwg_pick 同款）；先选中边再
    InsertDatumTag2()，随后 SetLabel 写 A/B/C 并回读。
    positionMm 可选：挂接标签的位置会受所选边约束，实际落点以回读为准。
    """
    if _doc_type(drw) != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：drawing_datum 只对工程图有效（当前是 %s）"
                      % DOC_TYPE_NAMES.get(_doc_type(drw), "未知"))
    act = str(action or "add").strip().lower()
    if act not in ("add", "list", "delete"):
        raise SwError("BAD_REQUEST：action 只认 add / list / delete（收到 %r）" % action)

    if act == "list":
        recs = _dwg_collect_datum(drw)
        want_view = str(view_name or "").strip()
        if want_view:
            recs = [r for r in recs if r.get("view") == want_view]
        items = [_dwg_public(r) for r in recs]
        return {"ok": True, "action": "list", "kind": "datum",
                "items": items, "count": len(items)}

    if act == "delete":
        targets = _dwg_ann_targets(name, names)
        recs = _dwg_collect_datum(drw)
        before = len(recs)
        by_name = {r["name"]: r for r in recs if r.get("name")}
        deleted: list[str] = []
        missing: list[str] = []
        failed: list[str] = []
        for target_name in targets:
            rec = by_name.get(target_name)
            if rec is None:
                missing.append(target_name)
                continue
            if _dwg_ann_delete(drw, rec["_ann"]):
                deleted.append(target_name)
            else:
                failed.append(target_name)
        _dwg_ann_redraw(drw)
        after_recs = _dwg_collect_datum(drw)
        after_names = {r.get("name") for r in after_recs}
        still_present = [n for n in deleted if n in after_names]
        return {"ok": bool(deleted) and not missing and not failed and not still_present,
                "action": "delete", "kind": "datum",
                "deleted": deleted, "missing": missing, "failed": failed,
                "stillPresent": still_present,
                "before": before, "after": len(after_recs)}

    # ---------------- add ----------------
    if target is None:
        raise SwError("BAD_REQUEST：基准标签必须给 target（先用 sw_dwg_pick 选边）")
    want_label = _dwg_datum_label(label)
    want_style = None
    raw_style = str(display_style or "").strip().lower()
    if raw_style:
        if raw_style in ("square", "方框"):
            want_style = 1
        elif raw_style in ("round_gb", "round", "圆圈", "圆框"):
            want_style = 2
        else:
            raise SwError("BAD_REQUEST：displayStyle 只认 square / round_gb（收到 %r）"
                          % (display_style,))
    view = _view_find(drw, str(view_name or ""))
    _dwg_activate_and_select_edge(drw, view, target)
    before = _dwg_collect_datum(drw)
    before_names = {r.get("name") for r in before if r.get("name")}
    created_ann = None
    created_name = ""
    try:
        tag = _value(drw, "InsertDatumTag2")
        if tag is None:
            raise SwError("ANNOT_ADD_FAILED：InsertDatumTag2 返回空（基准标签没建成）")
        ann = _value(tag, "GetAnnotation")
        if ann is None:
            raise SwError("ANNOT_ADD_FAILED：新建基准标签取不到 IAnnotation")
        created_ann = ann
        created_name = str(_value(ann, "GetName") or "")
        if not created_name or created_name in before_names:
            raise SwError("ANNOT_ADD_FAILED：没有拿到新标注名（%r 已存在或为空）" % created_name)
        if not bool(_value(tag, "SetLabel", want_label)):
            raise SwError("ANNOT_ADD_FAILED：SetLabel(%r) 返回 False" % want_label)
        if want_style is not None and not bool(_value(tag, "SetDisplayStyle", False, want_style)):
            raise SwError("ANNOT_ADD_FAILED：SetDisplayStyle(False, %d) 返回 False" % want_style)
        if position_mm is not None:
            px, py = float(position_mm[0]), float(position_mm[1])
            if not bool(_value(ann, "SetPosition", px * 0.001, py * 0.001, 0.0)):
                raise SwError("ANNOT_POSITION_FAILED：SetPosition(%g, %g)mm 返回 False"
                              % (px, py))
        _dwg_ann_redraw(drw)

        after = _dwg_collect_datum(drw)
        rec = next((r for r in after if r.get("name") == created_name), None)
        if rec is None:
            raise SwError("ANNOT_READBACK_MISMATCH：新建基准标签 %s 回读不到" % created_name)
        mismatch = None
        if rec.get("label") != want_label:
            mismatch = "标签 期望 %r，回读 %r" % (want_label, rec.get("label"))
        elif want_style is not None and rec.get("displayStyle") != want_style:
            mismatch = "显示样式 期望 %s(%s)，回读 %s(%s)" % (
                want_style, _DWG_DATUM_STYLES.get(want_style),
                rec.get("displayStyle"), rec.get("displayStyleName"))
        elif not bool(rec.get("attached")):
            mismatch = "挂接状态 期望 True，回读 False（attachedCount=%s）" % rec.get("attachedCount")
        if mismatch:
            raise SwError("ANNOT_READBACK_MISMATCH：%s（已回滚新建基准标签）" % mismatch)

        item = _dwg_public(rec)
        return {
            "ok": True, "action": "add", "kind": "datum",
            "name": created_name, "view": rec.get("view"),
            "item": item, "readbackVerified": True,
            "requestedLabel": want_label,
            "requestedDisplayStyle": (
                _DWG_DATUM_STYLES.get(want_style) if want_style is not None else None),
            "positionMm": item.get("positionMm"),
            "before": len(before), "after": len(after),
        }
    except SwError:
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise
    except Exception as exc:  # noqa: BLE001
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise SwError("ANNOT_ADD_FAILED：新建基准标签异常（%s: %s）"
                      % (type(exc).__name__, str(exc)[:160]))
    finally:
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass


def drawing_gtol(drw, action: str = "add", name: str = "", names=None,
                 characteristic: str = "", tolerance=None, diameter: bool = False,
                 datums=None, material_condition=None, target=None,
                 view_name: str = "", position_mm=None, app=None) -> dict[str, Any]:
    """工程图形位公差框（IGtol，T27）：add / list / delete。

    add 仅支持边线目标：先按 `SelectionManager.CreateSelectData` + `data.View`
    选边，再 `InsertGtol` → `ConvertFormat` → `GetFormat()==2` → `AddFrame` →
    `SetSymbolXml`；写后核对 XML、附着对象和位置，失败删除本次新建标注。
    """
    if _doc_type(drw) != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：drawing_gtol 只对工程图有效（当前是 %s）"
                      % DOC_TYPE_NAMES.get(_doc_type(drw), "未知"))
    act = str(action or "add").strip().lower()
    if act not in ("add", "list", "delete"):
        raise SwError("BAD_REQUEST：action 只认 add / list / delete（收到 %r）" % action)

    if act == "list":
        recs = _dwg_collect_gtol(drw)
        want_view = str(view_name or "").strip()
        if want_view:
            recs = [r for r in recs if r.get("view") == want_view]
        items = [_dwg_public(r) for r in recs]
        return {"ok": True, "action": "list", "kind": "gtol",
                "items": items, "count": len(items)}

    if act == "delete":
        targets = _dwg_ann_targets(name, names)
        recs = _dwg_collect_gtol(drw)
        before = len(recs)
        by_name = {r["name"]: r for r in recs if r.get("name")}
        deleted: list[str] = []
        missing: list[str] = []
        failed: list[str] = []
        for target_name in targets:
            rec = by_name.get(target_name)
            if rec is None:
                missing.append(target_name)
                continue
            if _dwg_ann_delete(drw, rec["_ann"]):
                deleted.append(target_name)
            else:
                failed.append(target_name)
        _dwg_ann_redraw(drw)
        after_recs = _dwg_collect_gtol(drw)
        after_names = {r.get("name") for r in after_recs}
        still_present = [n for n in deleted if n in after_names]
        return {"ok": bool(deleted) and not missing and not failed and not still_present,
                "action": "delete", "kind": "gtol",
                "deleted": deleted, "missing": missing, "failed": failed,
                "stillPresent": still_present,
                "before": before, "after": len(after_recs)}

    # ---------------- add ----------------
    if target is None:
        raise SwError("BAD_REQUEST：形位公差框必须给 target（先用 sw_dwg_pick 选边）")
    if position_mm is None:
        raise SwError("BAD_REQUEST：形位公差框挂边时必须给 positionMm（[x,y] 图纸 mm）")
    char = _dwg_gtol_characteristic(characteristic)
    want_xml = _dwg_gtol_build_xml(char, tolerance, bool(diameter), datums,
                                   material_condition)
    view = _view_find(drw, str(view_name or ""))
    target_ent, _geo = _dwg_gtol_select_target(drw, view, target)
    before = _dwg_collect_gtol(drw)
    before_names = {r.get("name") for r in before if r.get("name")}
    created_ann = None
    created_name = ""
    try:
        symbol = _value(drw, "InsertGtol")
        if symbol is None:
            raise SwError("ANNOT_ADD_FAILED：InsertGtol 返回空（形位公差框没建成）")
        ann = _value(symbol, "GetAnnotation")
        if ann is None:
            raise SwError("ANNOT_ADD_FAILED：新建形位公差框取不到 IAnnotation")
        created_ann = ann
        created_name = str(_value(ann, "GetName") or "")
        if not created_name or created_name in before_names:
            raise SwError("ANNOT_ADD_FAILED：没有拿到新标注名（%r 已存在或为空）" % created_name)
        try:
            can_convert = bool(_value(symbol, "CanConvertFormat"))
        except Exception as exc:  # noqa: BLE001
            raise SwError("GTOL_UNAVAILABLE：当前 SolidWorks 不支持 CanConvertFormat（%s: %s）"
                          % (type(exc).__name__, str(exc)[:120])) from exc
        if not can_convert:
            raise SwError("GTOL_UNAVAILABLE：当前 SolidWorks 不支持 ConvertFormat（SolidWorks 2022+ 原生 GTol）")
        try:
            conv = int(_value(symbol, "ConvertFormat"))
        except Exception as exc:  # noqa: BLE001
            raise SwError("GTOL_UNAVAILABLE：ConvertFormat 调用失败（%s: %s）"
                          % (type(exc).__name__, str(exc)[:120])) from exc
        if conv != 0:
            raise SwError("GTOL_UNAVAILABLE：ConvertFormat 返回 %s（非 0）" % conv)
        try:
            fmt = int(_value(symbol, "GetFormat"))
        except Exception as exc:  # noqa: BLE001
            raise SwError("GTOL_UNAVAILABLE：GetFormat 调用失败（%s: %s）"
                          % (type(exc).__name__, str(exc)[:120])) from exc
        if fmt != 2:
            raise SwError("ANNOT_READBACK_MISMATCH：GTol 格式为 %s，期望 2（XML 格式）" % fmt)
        if not bool(_value(symbol, "AddFrame")):
            raise SwError("ANNOT_ADD_FAILED：GTol AddFrame 返回 False")
        count = int(_value(symbol, "GetFrameCount") or 0)
        frame = _value(symbol, "GetFrame", count)
        if frame is None:
            raise SwError("ANNOT_ADD_FAILED：GTol GetFrame(%d) 返回空" % count)
        if not bool(_value(frame, "SetSymbolXml", want_xml)):
            raise SwError("ANNOT_ADD_FAILED：GTol Frame.SetSymbolXml 返回 False")
        actual_xml = str(_value(frame, "GetSymbolXml") or "")
        _dwg_gtol_verify_xml(actual_xml, want_xml)
        # 新建并转换后的符号可能带空白占位框，只允许当前有效框存在。
        for index in range(count - 1, 0, -1):
            previous = _value(symbol, "GetFrame", index)
            if previous is None:
                raise SwError("ANNOT_READBACK_MISMATCH：GTol 第 %d 层框不存在" % index)
            previous_xml = str(_value(previous, "GetSymbolXml") or "")
            if previous_xml != "":
                raise SwError("ANNOT_READBACK_MISMATCH：GTol 出现非空占位框 %d" % index)
            if not bool(_value(symbol, "DeleteFrame", index)):
                raise SwError("ANNOT_ADD_FAILED：GTol DeleteFrame(%d) 返回 False" % index)
        if int(_value(symbol, "GetFrameCount") or 0) != 1:
            raise SwError("ANNOT_READBACK_MISMATCH：单框 GTol 出现非预期框数量")
        final_frame = _value(symbol, "GetFrame", 1)
        _dwg_gtol_verify_xml(str(_value(final_frame, "GetSymbolXml") or ""), want_xml)

        attachment = _dwg_gtol_attachment_check(ann, target_ent, _dwg_app(app))
        if not attachment.get("verified"):
            raise SwError(
                "ANNOT_READBACK_MISMATCH：形位公差框未挂到指定目标边"
                "（method=%s, count=%s, targetSame=%s）"
                % (attachment.get("method"), attachment.get("attachedCount"),
                   attachment.get("targetSame")))
        position = _dwg_gtol_set_position(ann, position_mm)
        _dwg_ann_redraw(drw)

        after = _dwg_collect_gtol(drw)
        rec = next((r for r in after if r.get("name") == created_name), None)
        if rec is None:
            raise SwError("ANNOT_READBACK_MISMATCH：新建形位公差框 %s 回读不到" % created_name)
        if int(rec.get("format") or 0) != 2 or int(rec.get("frameCount") or 0) != 1:
            raise SwError("ANNOT_READBACK_MISMATCH：GTol 回读格式/框数不符（format=%s, count=%s）"
                          % (rec.get("format"), rec.get("frameCount")))
        frames = rec.get("frames") or []
        if not frames or str(frames[0].get("xml") or "") != want_xml:
            _dwg_gtol_verify_xml(str((frames[0] if frames else {}).get("xml") or ""), want_xml)
        if not bool(rec.get("attached")):
            raise SwError("ANNOT_READBACK_MISMATCH：GTol 回读 attached=False")

        item = _dwg_public(rec)
        return {
            "ok": True, "action": "add", "kind": "gtol",
            "name": created_name, "view": rec.get("view"),
            "item": item, "readbackVerified": True,
            "requested": {
                "characteristic": char,
                "tolerance": _dwg_gtol_tolerance_text(tolerance),
                "diameter": bool(diameter),
                "datums": _dwg_gtol_datums(datums),
                "materialCondition": _dwg_gtol_material(material_condition),
            },
            "positionMm": position,
            "attachment": attachment,
            "before": len(before), "after": len(after),
        }
    except SwError:
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise
    except Exception as exc:  # noqa: BLE001
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise SwError("ANNOT_ADD_FAILED：新建形位公差框异常（%s: %s）"
                      % (type(exc).__name__, str(exc)[:160]))
    finally:
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass


def _dwg_dim_resolve_view(drw, view_name, batch_ctx=None):
    """解析并激活尺寸所属视图；重复激活会把选择集弄成追加失效，已在目标视图就不动。"""
    if batch_ctx is not None:
        view_cache = batch_ctx.setdefault("views", {})
        vkey = str(view_name or "")
        if vkey not in view_cache:
            view_cache[vkey] = _view_find(drw, vkey)
        view = view_cache[vkey]
    else:
        view = _view_find(drw, str(view_name or ""))
    vname, vtype = _view_meta(view)
    if vtype == VIEW_TYPE_SHEET and str(view_name or "").strip() == "":
        raise SwError("BAD_REQUEST：建尺寸要指定模型视图（不给 view 时拿到的是图纸本身）")
    # 激活目标视图再选实体：Add*Dimension2 把尺寸挂到"当前活动视图"上。
    # 但**重复激活**会把选择集弄成"追加失效"（2026-12-13 G29 实测：
    # 第二张尺寸的第二个实体 Select4 返回 True 却把前一条顶掉，1→1），
    # 所以先读 ActiveDrawingView，已经在目标视图上就不要再 ActivateView。
    try:
        cur = _value(drw, "ActiveDrawingView")
        cur_name = str(_value(cur, "Name") or "") if cur is not None else ""
    except Exception:  # noqa: BLE001
        cur_name = ""
    if cur_name != vname:
        try:
            _value(drw, "ActivateView", vname)
        except Exception:  # noqa: BLE001
            pass
    return view, vname, vtype


def _dwg_dim_validate_targets(view, kind_key, ent_a, geo_a, ent_b, geo_b):
    """尺寸目标写前校验：直径/半径单实体、侧视圆拦截、双实体同源。"""
    if kind_key in ("diameter", "radius"):
        if ent_b is not None:
            raise SwError("BAD_REQUEST：%s 只吃单条实体（b 要留空）" % kind_key)
        # 侧视三维圆边线：圆平面垂直图纸，AddDiameterDimension2 会读出模型
        # 直径的 2 倍（齿圈视图2 实测 116.066→232.132）。这里用圆轴在图纸上
        # 的投影长度提前拦截：轴投影≈0 才是正对圆面，投影不为 0 就是侧视边线。
        if geo_a.get("circle") and geo_a.get("circleAxisModel"):
            try:
                xf = _view_transform(view)
                ax3 = [float(v) for v in geo_a["circleAxisModel"][:3]]
                norm = math.sqrt(sum(v * v for v in ax3)) or 1.0
                px_ = float(xf[0]) * ax3[0] + float(xf[3]) * ax3[1] + float(xf[6]) * ax3[2]
                py_ = float(xf[1]) * ax3[0] + float(xf[4]) * ax3[1] + float(xf[7]) * ax3[2]
                proj_ratio = math.hypot(px_, py_) / norm
                if proj_ratio > 0.15:
                    raise SwError(
                        "DIAMETER_EDGE_ON：所选圆边在当前视图是侧视投影（圆轴投影比 %.3f），"
                        "直接做%s会读出模型直径的 2 倍（实测 116.066→232.132）。"
                        "请改用两条边线做线性尺寸；圆直径请切到正对圆面的视图，"
                        "用 {pointMm:[圆心x,圆心y], radiusMm:半径} 选择器" % (proj_ratio, kind_key))
            except SwError:
                raise
            except Exception:  # noqa: BLE001
                pass
    elif ent_b is None:
        raise SwError("BAD_REQUEST：%s 需要两条同源实体（a 和 b）" % kind_key)

    if ent_b is not None:
        ta = geo_a.get("entityType")
        tb = geo_b.get("entityType")
        if ta != tb:
            raise SwError("MIXED_ENTITY_SOURCE：a=%s / b=%s 不同源，"
                          "混用视图边线与草图段 SW 会静默建不出来" % (ta, tb))


def _dwg_dim_text_pos(view, geo_a, geo_b, text_mm=None, offset_mm=None):
    """文字落点：显式 textMm 优先，否则取所选几何中点并叠 offset。"""
    if text_mm is not None:
        pos = [float(text_mm[0]), float(text_mm[1])]
    else:
        pts = list(geo_a.get("ptsMm") or [])
        pts += list((geo_b or {}).get("ptsMm") or [])
        if not pts:
            outline = _view_outline_mm(view) or [0, 0, 0, 0]
            pos = [(outline[0] + outline[2]) / 2.0, (outline[1] + outline[3]) / 2.0]
        else:
            pos = [sum(float(p[0]) for p in pts) / len(pts),
                   sum(float(p[1]) for p in pts) / len(pts)]
    if offset_mm is not None:
        pos = [pos[0] + float(offset_mm[0]), pos[1] + float(offset_mm[1])]
    return pos


def drawing_dimension(drw, a, b=None, kind: str = "auto", text_mm=None,
                      expect_mm=None, tol_mm: float = 0.05, view_name: str = "",
                      app=None, offset_mm=None, prefix=None, suffix=None,
                      text=None, font_name: str = "Arial",
                      _batch_ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    """在工程图视图上建一条真驱动尺寸（`drawing_dimension` 的底座）。

    闸门（顺序照做，少一步就会踩对应的坑）：
      ① `swInputDimValOnCreate` 设 False（常量 10，反射 DLL 确认），
         finally 里恢复原值 —— 否则建尺寸弹「修改数值」模态框，调用直接挂死；
      ② 选中态用 `Select4` + `GetSelectedObjectCount2(-1)` 双校验，
         不拿 ActiveSketch 当判据（实测它建视图后恒非 None，完全不可信）；
      ③ 双实体必须**同源**（同为视图边线，或同为草图段），混用直接
         MIXED_ENTITY_SOURCE —— SW 会静默建不出来；
      ④ 建完按 `FullName` 与建前快照做差分，锁定**这一条**新尺寸再 SetPosition，
         绝不按名字前缀去猜，免得把别人的 D1 挪走；
      ⑤ 给了 expectMm 就回读 SystemValue×1000 自检，超差自动删掉刚建这条
         并返回 DIM_VALUE_MISMATCH（图面不留污染）；
      ⑥ T42：建完统一尺寸文字——自动把 `<MOD-DIAM>`→Ø、`<MOD-RADIUS>`→R、
         `TRUE R`→R、`ØM8`→M8；可选 prefix/suffix 覆盖，或 text 整条覆盖
         （text 不能与 prefix/suffix 同给）；写后回读，失败则回滚刚建尺寸并报
         DIM_TEXT_FAILED。

    返回 {ok, name, valueMm, expectMm, deltaMm, view, kind, textMm,
          dimensionText, rolledBack, elapsedMs}
    """
    # 2026-12-31 已进行优化：拆出视图解析、目标校验与文字落点辅助函数
    if text is not None and (prefix is not None or suffix is not None):
        raise SwError("BAD_REQUEST：text 不能与 prefix/suffix 同时给")
    kind_key = str(kind or "auto").strip().lower()
    if kind_key not in DWG_DIM_MAKERS:
        raise SwError("BAD_REQUEST：kind 只认 %s（收到 %r）"
                      % ("/".join(DWG_DIM_MAKERS), kind))
    t0 = time.perf_counter()

    view, vname, vtype = _dwg_dim_resolve_view(drw, view_name, _batch_ctx)

    if _batch_ctx is not None:
        before = _batch_ctx["names"]
    else:
        before = {d["name"] for d in _dwg_dim_collect(drw, with_position=False)}
    target_cache = _batch_ctx.get("target_cache") if _batch_ctx is not None else None
    ent_a, geo_a = _dwg_target(view, a, drw=drw, cache=target_cache)
    ent_b, geo_b = (_dwg_target(view, b, drw=drw, cache=target_cache)
                    if b is not None else (None, None))
    _dwg_dim_validate_targets(view, kind_key, ent_a, geo_a, ent_b, geo_b)
    pos = _dwg_dim_text_pos(view, geo_a, geo_b, text_mm, offset_mm)

    app_obj = _dwg_app(app)
    owns_pref = _batch_ctx is None
    old_pref = (_pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, None)
                if owns_pref else None)
    created_name = ""
    value_mm = None
    rolled_back = False
    text_report: dict[str, Any] | None = None
    sel_attempts: list[dict[str, Any]] = []
    sel_order = ""
    try:
        if owns_pref:
            _pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, False)
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass

        expect_sel = 2 if ent_b is not None else 1

        def _try_select(order, tag: str):
            """按给定顺序逐条选中；Select4 → SelectEntity → 坐标点选 三通道兜底。"""
            try:
                _value(drw, "ClearSelection2", True)
            except Exception:  # noqa: BLE001
                pass
            picked = 0
            trace: list[str] = []
            for slot, item in enumerate(order):
                ent, pt = item if isinstance(item, tuple) else (item, None)
                append = slot > 0
                cnt0 = _selection_count(drw)
                ok = _select_entity(ent, append, view)
                cnt1 = _selection_count(drw)
                trace.append("%s#%d Select4=%s %s->%s" % (tag, slot, ok, cnt0, cnt1))
                if ok and cnt1 is not None and cnt1 >= picked + 1:
                    picked += 1
                    continue
                # Select4 吃进去却不进选择集（追加被吞）→ 退回 IView.SelectEntity
                try:
                    ok2 = bool(view.SelectEntity(ent, True))
                except Exception:  # noqa: BLE001
                    ok2 = False
                cnt2 = _selection_count(drw)
                trace.append("%s#%d SelectEntity=%s ->%s" % (tag, slot, ok2, cnt2))
                if ok2 and cnt2 is not None and cnt2 >= picked + 1:
                    picked += 1
                    continue
                # 两条通道都"假成功" → 按实体中点坐标点选（同样的追加语义）
                if pt:
                    ok3 = _select_by_point(drw, pt, tag_kind, True)
                    cnt3 = _selection_count(drw)
                    trace.append("%s#%d SelectByID2=%.2f,%.2f %s->%s"
                                 % (tag, slot, float(pt[0]), float(pt[1]), ok3, cnt3))
                    if ok3 and cnt3 is not None and cnt3 >= picked + 1:
                        picked += 1
                        continue
                return picked, trace
            return picked, trace

        def _mid_pt(geo):
            pts = (geo or {}).get("ptsMm") or []
            if not pts:
                return None
            if len(pts) >= 2:
                return [(float(pts[0][0]) + float(pts[1][0])) / 2.0,
                        (float(pts[0][1]) + float(pts[1][1])) / 2.0]
            return [float(pts[0][0]), float(pts[0][1])]

        pairs = [(ent_a, _mid_pt(geo_a))]
        if ent_b is not None:
            pairs.append((ent_b, _mid_pt(geo_b)))
        tag_kind = "EDGE"
        try:
            tag_kind = str(_value(ent_a, "GetType"))
            tag_kind = {1: "EDGE", 2: "FACE", 3: "VERTEX", 10: "SKETCHSEGMENT"}.get(
                int(tag_kind), "EDGE")
        except Exception:  # noqa: BLE001
            tag_kind = "EDGE"
        # 门控以"尺寸真的建出来"为准，而不是只看选择集计数：
        # 2026-12-13 G29 实测，同一对边在同一视图上第二次建尺寸时，
        # Select4/SelectEntity 都返回 True 且实际把前一条顶掉（计数 1→1），
        # 但当时 Add*Dimension2 依然能用这对实体建出正确尺寸 ——
        # 说明计数不可靠、建尺寸本身才是可标注态的真凭据。
        maker = DWG_DIM_MAKERS[kind_key]
        orders = [("F", pairs)]
        if len(pairs) > 1:
            orders.append(("R", list(reversed(pairs))))
        dd = None
        for tag, order in orders:
            picked, trace = _try_select(order, tag)
            sel_types = _selection_types(drw)
            sel_attempts.append({"order": tag, "picked": picked,
                                 "expect": expect_sel, "selectedTypes": sel_types,
                                 "trace": " / ".join(trace)})
            dd = _value(drw, maker, pos[0] * 0.001, pos[1] * 0.001, 0.0)
            if dd is not None:
                sel_order = tag
                break
        if dd is None:
            raise SwError("ADD_DIM_FAILED：%s 返回 None（选不中/实体不同源/"
                          "该约束已存在）；选择尝试 %s" % (maker, sel_attempts))
        dim = _value(dd, "GetDimension2", 0)
        if dim is None:
            raise SwError("ADD_DIM_FAILED：%s 建的尺寸取不到 IDimension" % maker)
        created_name = str(dim.FullName)
        if created_name in before:
            raise SwError("DIM_REEXISTING：新建的 %r 本来就在图面上（没有新建成功）"
                          % created_name)
        value_mm = round(float(dim.SystemValue) * 1000.0, 4)

        try:
            ann = _value(dd, "GetAnnotation")
            _value(ann, "SetPosition", pos[0] * 0.001, pos[1] * 0.001, 0.0)
        except Exception:  # noqa: BLE001
            pass

        if expect_mm is not None:
            delta = abs(value_mm - float(expect_mm))
            if delta > float(tol_mm):
                if _delete_dim_by_name(drw, created_name):
                    rolled_back = True
                err = SwError(
                    "DIM_VALUE_MISMATCH：%s 实测 %.4f mm，期望 %.4f，"
                    "差 %.4f > %.4f；已删除刚建这条（rolledBack=%s）"
                    % (created_name, value_mm, float(expect_mm),
                       delta, float(tol_mm), rolled_back))
                err.data = {
                    "code": "DIM_VALUE_MISMATCH",
                    "createdName": created_name,
                    "valueMm": value_mm,
                    "expectMm": float(expect_mm),
                    "deltaMm": round(delta, 4),
                    "tolMm": float(tol_mm),
                    "kind": kind_key,
                    "view": vname,
                    "rolledBack": rolled_back,
                }
                raise err

        # T42：建完统一尺寸文字（自动归一 <MOD-DIAM>/TRUE R/ØM，支持 prefix/suffix/text）
        try:
            if _batch_ctx is not None:
                font_cache = _batch_ctx.setdefault("font_cache", {})
                if font_name in font_cache:
                    tf = font_cache[font_name]
                else:
                    tf = _dimension_text_format(drw, font_name)
                    font_cache[font_name] = tf
            else:
                tf = _dimension_text_format(drw, font_name)
            text_report = apply_dimension_text_to_dd(
                dd, prefix=prefix, suffix=suffix, text=text, text_format=tf)
        except Exception as exc:  # noqa: BLE001
            if _delete_dim_by_name(drw, created_name):
                rolled_back = True
            raise SwError("DIM_TEXT_FAILED：%s 文本归一/写入失败：%s（rolledBack=%s）"
                          % (created_name, str(exc)[:180], rolled_back))
        if _batch_ctx is not None:
            _batch_ctx["names"].add(created_name)
    finally:
        if owns_pref and old_pref is not None:
            _pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, old_pref)
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass

    text_after = None
    if _batch_ctx is None:
        try:
            dims = _dwg_dim_collect(drw, with_position=True)
            rec = next((d for d in dims if d["name"] == created_name), None)
            if rec:
                text_after = rec.get("textMm")
        except Exception:  # noqa: BLE001
            text_after = None

    elapsed = int((time.perf_counter() - t0) * 1000)
    _dwg_log("drawing_dimension %s %s -> %s = %.4f mm (%dms)"
             % (kind_key, vname, created_name, value_mm or 0.0, elapsed))
    return {
        "ok": True,
        "name": created_name,
        "valueMm": value_mm,
        "expectMm": None if expect_mm is None else float(expect_mm),
        "deltaMm": None if expect_mm is None else round(abs(value_mm - float(expect_mm)), 4),
        "view": vname,
        "viewType": vtype,
        "kind": kind_key,
        "maker": DWG_DIM_MAKERS[kind_key],
        "requestedTextMm": [round(pos[0], 4), round(pos[1], 4)],
        "textMm": text_after,
        "dimensionText": text_report,
        "expectationApplied": expect_mm is not None,
        "rolledBack": rolled_back,
        "inputDimPopupSuppressed": True,
        "selectionOrder": sel_order,
        "selection": sel_attempts,
        "elapsedMs": elapsed,
    }
    # 2026-12-31 已进行优化 fp=83166fa0


def _batch_item_val(item: dict[str, Any], camel: str, snake: str, default=None):
    if camel in item and item.get(camel) is not None:
        return item.get(camel)
    if snake in item and item.get(snake) is not None:
        return item.get(snake)
    return default


def drawing_dimension_batch(drw, items, view_name: str = "", kind: str = "auto",
                            tol_mm: float = 0.05, font_name: str = "Arial",
                            stop_on_error: bool = False, app=None) -> dict[str, Any]:
    """批量建真驱动尺寸（`drawing_dimension` 的批量入口）。

    P2 性能优化：整批只做 1 次尺寸快照 + 1 次回读，视图/实体表/几何解析按视图缓存，
    `swInputDimValOnCreate` 与文字格式只处理一次；单条仍复用 `drawing_dimension` 的
    校验/回读/文字归一/回滚逻辑。某项失败默认继续并记入 `failed`，`stopOnError:true`
    则遇错即停。items 每项支持 a/b/view/kind/textMm/offsetMm/expectMm/tolMm/prefix/
    suffix/text/fontName（也认 snake_case）。
    """
    if not isinstance(items, list) or not items:
        raise SwError("BAD_REQUEST：items 必须是非空数组")
    t_all = time.perf_counter()
    app_obj = _dwg_app(app)
    old_pref = _pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, None)
    created: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    ctx: dict[str, Any] = {
        "names": set(),
        "views": {},
        "target_cache": {},
        "font_cache": {},
    }
    timings: dict[str, Any] = {}
    try:
        _pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, False)
        t_snap = time.perf_counter()
        try:
            ctx["names"] = {d["name"] for d in _dwg_dim_collect(drw, with_position=False)}
        except Exception:  # noqa: BLE001
            ctx["names"] = set()
        timings["snapshotMs"] = int((time.perf_counter() - t_snap) * 1000)

        items_ms = 0
        for idx, raw in enumerate(items):
            t_item = time.perf_counter()
            if not isinstance(raw, dict):
                failed.append({"index": idx, "code": "BAD_REQUEST",
                               "message": "items[%d] 必须是对象" % idx,
                               "rolledBack": False})
                if stop_on_error:
                    break
                continue
            try:
                res = drawing_dimension(
                    drw,
                    a=raw.get("a"),
                    b=raw.get("b"),
                    kind=str(_batch_item_val(raw, "kind", "kind", kind) or "auto"),
                    text_mm=_batch_item_val(raw, "textMm", "text_mm", None),
                    expect_mm=_batch_item_val(raw, "expectMm", "expect_mm", None),
                    tol_mm=float(_batch_item_val(raw, "tolMm", "tol_mm", tol_mm)),
                    view_name=str(_batch_item_val(raw, "view", "view", view_name) or ""),
                    app=app,
                    offset_mm=_batch_item_val(raw, "offsetMm", "offset_mm", None),
                    prefix=raw.get("prefix"),
                    suffix=raw.get("suffix"),
                    text=raw.get("text"),
                    font_name=str(_batch_item_val(raw, "fontName", "font_name", font_name) or "Arial"),
                    _batch_ctx=ctx,
                )
                res = dict(res)
                res["index"] = idx
                created.append(res)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                code = msg.split("：", 1)[0].strip() if "：" in msg else ""
                if not code or len(code) > 40 or " " in code:
                    code = type(exc).__name__
                data = getattr(exc, "data", None)
                rec = {
                    "index": idx,
                    "code": code,
                    "message": msg,
                    "rolledBack": ("rolledBack=True" in msg) or ("已删掉" in msg),
                    "a": raw.get("a"),
                    "b": raw.get("b"),
                }
                if isinstance(data, dict):
                    rec["details"] = data
                    if data.get("rolledBack"):
                        rec["rolledBack"] = True
                    if data.get("candidates"):
                        rec["candidates"] = data["candidates"]
                    if data.get("pointMm") is not None:
                        rec["pointMm"] = data["pointMm"]
                    if data.get("valueMm") is not None:
                        rec["valueMm"] = data.get("valueMm")
                        rec["expectMm"] = data.get("expectMm")
                        rec["deltaMm"] = data.get("deltaMm")
                failed.append(rec)
                if stop_on_error:
                    break
            finally:
                items_ms += int((time.perf_counter() - t_item) * 1000)
        timings["itemsMs"] = items_ms

        t_read = time.perf_counter()
        if created:
            try:
                dims = _dwg_dim_collect(drw, with_position=True)
                pos_map = {d["name"]: d.get("textMm") for d in dims}
                for rec in created:
                    rec["textMm"] = pos_map.get(rec["name"])
            except Exception:  # noqa: BLE001
                pass
        timings["readbackMs"] = int((time.perf_counter() - t_read) * 1000)
        timings["totalMs"] = int((time.perf_counter() - t_all) * 1000)
        done = len(created) + len(failed)
        return {
            "ok": True,
            "batch": True,
            "count": len(items),
            "createdCount": len(created),
            "failedCount": len(failed),
            "allSucceeded": len(failed) == 0,
            "stoppedEarly": bool(stop_on_error and failed and done < len(items)),
            "created": created,
            "failed": failed,
            "timings": timings,
            "uniqueViews": len(ctx.get("target_cache") or {}),
            "cachedDimensionNames": len(ctx.get("names") or ()),
        }
    finally:
        if old_pref is not None:
            _pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, old_pref)
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass


# ============================================================ 工程图注释（T29 技术要求块）

def _dwg_collect_notes_raw(drw) -> list[dict[str, Any]]:
    """遍历所有视图（含图纸/模型/剖视）收集 INote；按 (view,name,text) 去重。"""
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return rows
    guard = 0
    while view is not None and guard < 200:
        guard += 1
        try:
            vname = str(_value(view, "GetName2") or _value(view, "Name") or "")
        except Exception:  # noqa: BLE001
            vname = ""
        raw = None
        try:
            raw = _value(view, "GetNotes")
        except Exception:  # noqa: BLE001
            raw = None
        if raw is None:
            notes = []
        elif isinstance(raw, (list, tuple)):
            notes = [n for n in raw if n is not None]
        else:
            notes = [raw]
        for note in notes:
            try:
                name = str(_value(note, "GetName") or "")
                text = str(_value(note, "GetText") or "")
            except Exception:  # noqa: BLE001
                continue
            key = (vname, name, text)
            if key in seen:
                continue
            seen.add(key)
            rec: dict[str, Any] = {
                "view": vname,
                "name": name,
                "text": text,
                "lineCount": len(text.replace("\r", "\n").split("\n")),
                "positionMm": None,
                "charHeightMm": None,
                "_note": note,
                "_ann": None,
            }
            try:
                ann = _value(note, "GetAnnotation")
                rec["_ann"] = ann
                if ann is not None:
                    pos = _xyz_mm(_value(ann, "GetPosition"))
                    rec["positionMm"] = [round(pos[0], 3), round(pos[1], 3)]
            except Exception:  # noqa: BLE001
                pass
            try:
                tf = _value(note, "GetTextFormat")
                if tf is not None:
                    ch = _value(tf, "CharHeight")
                    if ch is not None:
                        rec["charHeightMm"] = round(float(ch) * 1000.0, 3)
            except Exception:  # noqa: BLE001
                pass
            rows.append(rec)
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
        if view is None:
            break
    return rows


def drawing_collect_notes(drw) -> list[dict[str, Any]]:
    """列出工程图全部注释（公开字段，剥离 COM 对象）。"""
    return [_dwg_public(r) for r in _dwg_collect_notes_raw(drw)]


def drawing_insert_note(drw, text: str, position_mm, char_height_mm: float = 3.0,
                        view_name: str = "") -> dict[str, Any]:
    """用 IModelDoc2.InsertNote 写多行注释并设置字高/位置，返回可回读的注释记录。"""
    if _doc_type(drw) != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：drawing_insert_note 只对工程图有效（当前是 %s）"
                      % DOC_TYPE_NAMES.get(_doc_type(drw), "未知"))
    if not str(text or "").strip():
        raise SwError("BAD_REQUEST：注释文本不能为空")
    if position_mm is None or len(position_mm) < 2:
        raise SwError("BAD_REQUEST：写注释必须给 positionMm=[x,y]（图纸 mm）")
    pos = [float(position_mm[0]), float(position_mm[1])]
    target_view = str(view_name or "").strip()
    if not target_view:
        try:
            for row in drawing_views(drw, include_sheet=False):
                if row.get("kind") == "model":
                    target_view = str(row.get("name") or "")
                    break
        except Exception:  # noqa: BLE001
            target_view = ""
    if target_view:
        try:
            _value(drw, "ActivateView", target_view)
        except Exception:  # noqa: BLE001
            pass
    try:
        _value(drw, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    note = _value(drw, "InsertNote", str(text))
    if note is None:
        raise SwError("ANNOT_ADD_FAILED：InsertNote 返回空（注释没建成）")
    name = str(_value(note, "GetName") or "")
    try:
        tf = _value(note, "GetTextFormat")
        if tf is not None:
            tf.CharHeight = float(char_height_mm) * 0.001
            _value(note, "SetTextFormat", 0, tf)
    except Exception:  # noqa: BLE001
        pass
    ann = None
    try:
        ann = _value(note, "GetAnnotation")
        if ann is not None:
            _value(ann, "SetPosition", pos[0] * 0.001, pos[1] * 0.001, 0.0)
    except Exception:  # noqa: BLE001
        pass
    try:
        _value(drw, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    try:
        _value(drw, "EditRebuild3")
    except Exception:  # noqa: BLE001
        pass
    try:
        _value(drw, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    return {
        "name": name,
        "view": target_view,
        "text": str(text),
        "requestedPositionMm": pos,
        "requestedCharHeightMm": float(char_height_mm),
        "created": True,
    }


def drawing_delete_note(drw, note_name: str = "") -> dict[str, Any]:
    """按注释名删除工程图注释并回读确认。"""
    name = str(note_name or "").strip()
    if not name:
        return {"ok": False, "removed": False, "name": "", "error": "BAD_REQUEST：note_name 为空"}
    rows = _dwg_collect_notes_raw(drw)
    rec = next((r for r in rows if r.get("name") == name), None)
    if rec is None:
        return {"ok": False, "removed": False, "name": name, "error": "NOTE_NOT_FOUND"}
    ann = rec.get("_ann")
    if ann is None and rec.get("_note") is not None:
        try:
            ann = _value(rec["_note"], "GetAnnotation")
        except Exception:  # noqa: BLE001
            ann = None
    ok_del = bool(ann is not None and _dwg_ann_delete(drw, ann))
    try:
        _dwg_ann_redraw(drw)
    except Exception:  # noqa: BLE001
        pass
    after = {r.get("name") for r in _dwg_collect_notes_raw(drw)}
    still = name in after
    return {"ok": bool(ok_del and not still), "removed": bool(ok_del and not still),
            "name": name, "stillPresent": still,
            "error": "" if ok_del and not still else ("DELETE_FAILED" if not ok_del else "STILL_PRESENT")}
