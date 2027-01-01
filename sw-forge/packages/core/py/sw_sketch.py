"""SolidWorks 草图绘制、投影、约束与尺寸写入（sw_com 拆分模块）。"""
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
    MM,
    PROGID,
    SwError,
    _clear_selection,
    _point,
    _require_part,
    _sketch_face_core,
    _value,
    _xy,
    empty_dispatch,
)
from sw_read import (
    rollback,
    tree_items,
)
from sw_datum import (
    _pick_plane,
    _sketch_to_model,
    plane_mode,
    ref_plane_axes,
    select_plane,
)

_SKETCH_TYPE_HINTS = ("profile", "sketch", "草图")


def _rollback_sketch_if_ours(doc, sketch_name, what=""):
    """失败清理：只回滚「本次新建、且确实是草图」的半成品，绝不盲删树里最后一个特征。

    2026-12-28 现场（T51）：草图实体画失败时 `Extension.GetLastFeatureAdded` 返回的是
    刚选中的基准面（草图还没进树），旧的盲删清理把它当草图 rollback，用户既有基准面被删
    （3D18-H04_v3 副本复现两次，rollbackCheck 43→42、restored:false）。
    所以删前两验：①特征名 == 本次 `ActiveSketch` 名；②`GetTypeName2` 含 profile/sketch/草图。
    任一不符或读不到类型就跳过——宁可留半成品，也不删既有特征。
    返回诊断 dict（None=没取到特征），供日志/失败回包使用。
    """
    name = str(sketch_name or "").strip()
    if not name:
        return None
    try:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
    except Exception:  # noqa: BLE001
        return None
    if feat is None:
        return None
    try:
        got = str(_value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        return None
    if got != name:
        return {"action": "skip", "reason": "NAME_MISMATCH",
                "expect": name, "lastFeature": got, "what": what}
    try:
        type_name = str(_value(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        type_name = ""
    if not any(h in type_name.lower() for h in _SKETCH_TYPE_HINTS):
        return {"action": "skip", "reason": "NOT_SKETCH",
                "lastFeature": got, "typeName": type_name, "what": what}
    try:
        rollback(doc, [got])
    except Exception as exc:  # noqa: BLE001
        return {"action": "error", "reason": type(exc).__name__,
                "lastFeature": got, "what": what}
    return {"action": "deleted", "lastFeature": got, "typeName": type_name, "what": what}


def _attach_exc_diag(exc, diag):
    """把结构化诊断挂到异常上（`build` 失败回包会把它搬进 `errorData`）。"""
    if not isinstance(diag, dict):
        return exc
    data = getattr(exc, "data", None)
    merged = dict(data) if isinstance(data, dict) else {}
    for k, v in diag.items():
        merged.setdefault(k, v)
    try:
        exc.data = merged
    except Exception:  # noqa: BLE001
        pass
    return exc


def _fail_sketch_stage(doc, sm, sketch_io_key, sketch_name, what, exc,
                       code=None, message=None):
    """草图某阶段失败的统一收尾（T52）：退草图态 → 只删本次自己的草图 → 抛归一化异常。

    2026-12-28 现场：`build` 的 sketch 步传 `constraints:[{type:"horizontal",segments:[99]}]`
    （a/b 缺失）时，解析走到 `int(None)` 抛 `TypeError`；旧代码各步只 `except SwError`，
    `TypeError` 直接穿透——半成品草图留在树里（27→28 `草图21`）、文档停在草图编辑态，
    之后同文档的草图 op 全被 `COM_ERROR：草图没开始` 挡死。所以任何异常都在这里收尾。
    SwError 原样复用（保留 code/文案），其余包成 SKETCH_STEP_FAILED；
    收尾诊断（failedStage/cleanup）挂到异常 data 上，回包可见。
    """
    try:
        _value(sm, sketch_io_key, True)  # 退出，别把 SW 留在草图里
    except Exception:  # noqa: BLE001
        pass
    cleanup = _rollback_sketch_if_ours(doc, sketch_name, what=what)
    diag = {"failedStage": what, "cleanup": cleanup}
    if message:
        new = SwError(message)
        new.data = diag
        raise new from exc
    if isinstance(exc, SwError):
        _attach_exc_diag(exc, diag)
        raise exc
    new = SwError("%s：草图 %s 阶段抛未捕获异常（%s: %s）"
                  % (code or "SKETCH_STEP_FAILED", what, type(exc).__name__, exc))
    new.data = diag
    raise new from exc


def _circumcircle_mm(p1, p2, p3) -> tuple[float, float, float]:
    """三点外接圆，返回 (cx, cy, r)（mm）。三点共线抛 BAD_REQUEST。"""
    x1, y1, _ = _xy(p1)
    x2, y2, _ = _xy(p2)
    x3, y3, _ = _xy(p3)
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-9:
        raise SwError("BAD_REQUEST：三点共线，无法确定圆（三点圆要求三点不共线）")
    s1 = x1 * x1 + y1 * y1
    s2 = x2 * x2 + y2 * y2
    s3 = x3 * x3 + y3 * y3
    cx = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d
    cy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d
    r = math.hypot(x1 - cx, y1 - cy)
    if not math.isfinite(r) or r <= 1e-9:
        raise SwError("BAD_REQUEST：三点圆半径非法（点可能重合）")
    return cx, cy, r


def _arc_ccw(p_from, p_through, p_to) -> int:
    """三点弧的走向：through 落在 from→to 的逆时针弧段上返回 +1，否则 -1。"""
    cx, cy, _ = _circumcircle_mm(p_from, p_through, p_to)

    def ang(p) -> float:
        x, y, _ = _xy(p)
        return math.degrees(math.atan2(y - cy, x - cx)) % 360.0

    ccw_t = (ang(p_through) - ang(p_from)) % 360.0
    ccw_e = (ang(p_to) - ang(p_from)) % 360.0
    if ccw_t <= 1e-9 and ccw_e >= 359.999:
        return -1
    return 1 if ccw_t < ccw_e else -1


def _rect_corners_center_mm(center, corner) -> list[tuple[float, float, float]]:
    """中心矩形：center 为中心、corner 为一个顶点（轴对齐），返回 4 角点（逆时针）。"""
    cx, cy, cz = _xy(center)
    kx, ky, _ = _xy(corner)
    hx, hy = abs(kx - cx), abs(ky - cy)
    if hx <= 1e-9 or hy <= 1e-9:
        raise SwError("BAD_REQUEST：中心矩形的角点不能与中心重合（宽/高为 0）")
    return [
        (cx - hx, cy - hy, cz),
        (cx + hx, cy - hy, cz),
        (cx + hx, cy + hy, cz),
        (cx - hx, cy + hy, cz),
    ]


def _rect_corners_3pt_mm(p1, p2, p3) -> list[tuple[float, float, float]]:
    """三点角矩形：p1→p2 为一条边，p3 只决定垂直宽度（投影到边法向）。

    与 SW「3 点矩形」一致：第三点不必是角点，其在边法向上的投影距离才是宽度。
    返回 p1,p2,p2+w·n,p1+w·n（逆时针/顺时针由 p3 所在侧决定）。
    """
    x1, y1, z1 = _xy(p1)
    x2, y2, _ = _xy(p2)
    x3, y3, _ = _xy(p3)
    ux, uy = x2 - x1, y2 - y1
    length = math.hypot(ux, uy)
    if length <= 1e-9:
        raise SwError("BAD_REQUEST：三点矩形前两点重合，边长为 0")
    nx, ny = -uy / length, ux / length
    w = (x3 - x1) * nx + (y3 - y1) * ny
    if abs(w) <= 1e-9:
        raise SwError("BAD_REQUEST：三点矩形第三点落在边线上，宽度为 0")
    wx, wy = w * nx, w * ny
    return [
        (x1, y1, z1),
        (x2, y2, z1),
        (x2 + wx, y2 + wy, z1),
        (x1 + wx, y1 + wy, z1),
    ]


def _rectangle_corners_mm(raw: dict[str, Any]) -> list[tuple[float, float, float]]:
    """统一矩形入参，返回 4 个角点（mm，草图局部系）。

    三种画法：
      1) corner + opposite：两角点轴对齐（旧契约）；
      2) center + corner：中心矩形（轴对齐）；
      3) points=[p1,p2,p3]：三点角矩形（可旋转）。
    """
    pts = raw.get("points")
    if pts is not None:
        if not isinstance(pts, (list, tuple)) or len(pts) != 3:
            raise SwError("BAD_REQUEST：三点矩形需要 points 恰好 3 个点")
        return _rect_corners_3pt_mm(pts[0], pts[1], pts[2])
    if raw.get("center") is not None and raw.get("corner") is not None:
        return _rect_corners_center_mm(raw["center"], raw["corner"])
    if raw.get("corner") is not None and raw.get("opposite") is not None:
        a = _xy(raw["corner"])
        b = _xy(raw["opposite"])
        if abs(b[0] - a[0]) <= 1e-9 or abs(b[1] - a[1]) <= 1e-9:
            raise SwError("BAD_REQUEST：矩形两角点不能共线（宽或高为 0）")
        return [
            (a[0], a[1], a[2]),
            (b[0], a[1], a[2]),
            (b[0], b[1], b[2]),
            (a[0], b[1], b[2]),
        ]
    raise SwError(
        "BAD_REQUEST：rectangle 需要 corner+opposite、center+corner，"
        "或 points 三个点"
    )


_PLANE_DROP_AXIS = {"front": 2, "top": 1, "right": 0}       # 被丢弃的模型轴索引 (x,y,z)


_PLANE_AXIS_NAME = {"front": "z", "top": "y", "right": "x"}


_PLANE_CN = {"front": "前视基准面", "top": "上视基准面", "right": "右视基准面"}


_PLANE_HINT = {
    "front": "前视基准面 z=0，请写 [x, y, 0] 或 2D [u, v]（落点 (u, v, 0)）",
    "top": "上视基准面 y=0，请写 [x, 0, z] 或 2D [u, v]（落点 (u, 0, +v)）",
    "right": "右视基准面 x=0，请写 [0, y, z] 或 2D [u, v]（落点 (0, u, +v)）",
}


_OFF_PLANEeps_MM = 1e-3    # 1 µm


_DEGENERATEeps_MM = 1e-3   # 1 µm（= 1e-6 m）


# 草图点坐标语义（2026-12-26）：
#   local  点一律是草图局部 (u,v)（3 元形式必须 z≈0），不经过平面变换；
#   model  点一律是模型空间 [x,y,z] mm，自定义基准面写前校验点落在该平面上；
#   auto   兼容旧行为：2 元当局部 (u,v)，3 元当模型坐标（自定义面上 3 元点也做
#          平面方程预检，杜绝把 [a,b,0] 当模型点投飞）。
_COORDS_MODE_ALIASES = {
    "auto": "auto",
    "local": "local", "sketch": "local", "2d": "local", "uv": "local",
    "model": "model", "world": "model", "3d": "model", "model_mm": "model",
}
_COORDS_POINT_FIELDS = (
    "from", "to", "through", "corner", "opposite", "center", "point",
    "major_point", "minor_point",
)
_COORDS_PLANE_TOL_MM = 0.05


def _normalize_coords(coords) -> str:
    raw = "auto" if coords is None else str(coords).strip().lower()
    mode = _COORDS_MODE_ALIASES.get(raw)
    if not mode:
        raise SwError("BAD_REQUEST：coords 只支持 auto/local/model（收到 %r）" % coords)
    return mode


def _plane_keyword(name: str) -> str | None:
    """命中 front/top/right（含中文别名）才返回键，认不出返回 None。

    与 plane_mode 同口径，但 plane_mode 对认不出的名字一律回落 front；
    两道新校验不能用这个回落值去猜朝向（基准面1 的法向未知）。
    """
    key = (name or "").strip().lower()
    if key in ("front", "前视", "前", "front plane"):
        return "front"
    if key in ("top", "上视", "上", "俯视", "top plane"):
        return "top"
    if key in ("right", "右视", "右", "right plane"):
        return "right"
    if "上视" in key or "top" in key or "俯视" in key:
        return "top"
    if "右视" in key or "right" in key:
        return "right"
    if "前视" in key or "front" in key:
        return "front"
    return None


def _collinear_2d(pts: list[list[float]], eps: float) -> bool:
    """全部点是否共线（用点到首两点连线的垂距判，单位 mm）。"""
    a, b = pts[0], pts[1]
    ab = (b[0] - a[0], b[1] - a[1])
    lab = math.hypot(*ab)
    if lab <= eps:
        return True
    for p in pts[2:]:
        ap = (p[0] - a[0], p[1] - a[1])
        if abs(ab[0] * ap[1] - ab[1] * ap[0]) / lab > eps:
            return False
    return True


def _check_degenerate(item: dict[str, Any], mode: str) -> None:
    """投影后的图元是否已退化；退化就抛 DEGENERATE_PROFILE，绝不进 SW 建草图。"""
    kind = str(item.get("type", "")).strip().lower()
    eps = _DEGENERATEeps_MM

    def pts2(*fields: str) -> list[list[float]]:
        out: list[list[float]] = []
        for f in fields:
            v = item.get(f)
            if isinstance(v, (list, tuple)) and len(v) >= 2:
                out.append([float(v[0]), float(v[1])])
        return out

    def fail(pts: list[list[float]]) -> None:
        raise SwError(
            f"DEGENERATE_PROFILE：{kind} 在投影后退化（2D 点 {pts}），"
            f"SW 会丢弃空草图。{_PLANE_HINT[mode]}"
        )

    if kind == "rectangle":
        if isinstance(item.get("points"), (list, tuple)) and len(item["points"]) == 3:
            p = item["points"]
            try:
                x1, y1 = float(p[0][0]), float(p[0][1])
                x2, y2 = float(p[1][0]), float(p[1][1])
                x3, y3 = float(p[2][0]), float(p[2][1])
                ux, uy = x2 - x1, y2 - y1
                L = math.hypot(ux, uy)
                w = abs((x3 - x1) * (-uy / L) + (y3 - y1) * (ux / L)) if L > eps else 0.0
                if L <= eps or w <= eps:
                    fail([[x1, y1], [x2, y2], [x3, y3]])
            except (TypeError, ValueError, IndexError):
                fail([])
        elif item.get("center") is not None and item.get("corner") is not None:
            c, k = item["center"], item["corner"]
            if abs(float(k[0]) - float(c[0])) < eps or abs(float(k[1]) - float(c[1])) < eps:
                fail([[float(c[0]), float(c[1])], [float(k[0]), float(k[1])]])
        else:
            pts = pts2("corner", "opposite")
            if len(pts) == 2 and (abs(pts[0][0] - pts[1][0]) < eps
                                  or abs(pts[0][1] - pts[1][1]) < eps):
                fail(pts)
    elif kind == "circle":
        if isinstance(item.get("points"), (list, tuple)) and len(item["points"]) == 3:
            p = item["points"]
            try:
                x1, y1 = float(p[0][0]), float(p[0][1])
                x2, y2 = float(p[1][0]), float(p[1][1])
                x3, y3 = float(p[2][0]), float(p[2][1])
                area2 = abs((x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1))
                if area2 <= eps:
                    fail([[x1, y1], [x2, y2], [x3, y3]])
            except (TypeError, ValueError, IndexError):
                fail([])
        elif item.get("through") is not None and item.get("center") is not None:
            c, t = item["center"], item["through"]
            if math.hypot(float(t[0]) - float(c[0]),
                          float(t[1]) - float(c[1])) <= eps:
                fail([[float(c[0]), float(c[1])], [float(t[0]), float(t[1])]])
        else:
            pts = pts2("center")
            r, d = item.get("radius"), item.get("diameter")
            radius = float(r) if r is not None else (float(d) / 2.0 if d is not None else None)
            if radius is None or radius <= eps:
                fail(pts)
    elif kind == "line" or kind == "centerline":
        pts = pts2("from", "to")
        if len(pts) == 2 and math.dist(pts[0], pts[1]) < eps:
            fail(pts)
    elif kind == "ellipse":
        if raw_center := item.get("center"):
            c = [float(raw_center[0]), float(raw_center[1])]
            if item.get("major_point") is not None and item.get("minor_point") is not None:
                try:
                    mp = [float(item["major_point"][0]), float(item["major_point"][1])]
                    np = [float(item["minor_point"][0]), float(item["minor_point"][1])]
                    a = math.hypot(mp[0] - c[0], mp[1] - c[1])
                    b = math.hypot(np[0] - c[0], np[1] - c[1])
                    cross = abs((mp[0] - c[0]) * (np[1] - c[1])
                                - (mp[1] - c[1]) * (np[0] - c[0]))
                    if a <= eps or b <= eps or cross <= eps:
                        fail([c, mp, np])
                except (TypeError, ValueError, IndexError):
                    fail([c])
            else:
                a_val = item.get("major_radius", item.get("a"))
                b_val = item.get("minor_radius", item.get("b"))
                if a_val is None or b_val is None:
                    fail([c])
                try:
                    if float(a_val) <= eps or float(b_val) <= eps:
                        fail([c])
                except (TypeError, ValueError):
                    fail([c])
        else:
            fail([])
    elif kind == "polyline":
        raw_pts = item.get("points") or []
        pts = [[float(p[0]), float(p[1])] for p in raw_pts
               if isinstance(p, (list, tuple)) and len(p) >= 2]
        # 开放多段线是合法图元（扫掠路径、构造线），退化只认零长；
        # 「点数不足 3 / 全部共线」只对闭合多段线成立（闭合共线 = 零面积）。
        # 2026-12-12 修正：早先不分闭合一律按 len < 3 拦，会把直线扫掠路径误杀。
        if item.get("closed", True):
            if len(pts) < 3 or _collinear_2d(pts, eps):
                fail(pts)
        elif len(pts) < 2 or all(math.dist(pts[i], pts[i + 1]) < eps
                                 for i in range(len(pts) - 1)):
            fail(pts)


def _project_entities(entities: list[dict[str, Any]], on: str) -> list[dict[str, Any]]:
    """把模型空间 mm 点投影到草图平面的 2D 坐标。

    SW 的草图 API 收的是草图局部坐标，不是模型坐标。基准面草图里：
      front（z=0）→ 局部 (x, y)；top（y=0）→ 局部 (x, z)；right（x=0）→ 局部 (y, z)。
    不投影的话，top 面上 [x,0,z] 的两个点 y 都是 0，CreateCornerRectangle
    会退化成一条线，SW 直接丢弃空草图 —— 表现就是"草图退出后特征树里没看到新草图"。

    方向 A：命中 front/top/right 关键字时，先做两道纯计算校验（不碰 COM）：
      1) 3D 点若落在平面外（被丢弃的轴 ≠ 0）→ POINT_OFF_PLANE；
      2) 投影后退化（零长边/零半径/全共线）→ DEGENERATE_PROFILE。
    """
    key = plane_mode(on)
    if key in ("top", "上视", "上"):
        mode = "top"
    elif key in ("right", "右视", "右"):
        mode = "right"
    else:
        mode = "front"
    strict = _plane_keyword(on) is not None

    def proj(p, raw=None):
        vals = [float(v) for v in p]
        if len(vals) == 3 and strict:
            axis = _PLANE_DROP_AXIS[mode]
            if abs(vals[axis]) > _OFF_PLANEeps_MM:
                shown = raw if raw is not None else p
                raise SwError(
                    f"POINT_OFF_PLANE：点 {shown} 不在{_PLANE_CN[mode]}上"
                    f"（{_PLANE_AXIS_NAME[mode]}={vals[axis]} mm ≠ 0）。{_PLANE_HINT[mode]}"
                )
        if len(vals) == 2:
            # 2 维输入按"草图平面内的 (u, v)"解释，不是模型 (x, y)。
            # 2026-12-10 实测：旧实现把 2 维点当模型坐标，top 面只取 (x, -z)，
            # 点的第二分量（用户本来想当"平面内的另一个方向"）被当成法向丢掉，
            # 两个点投影后重合 → 零长度 → SW 判空草图直接丢弃，
            # 报错就是"草图退出后特征树里没看到新草图"。半径/长度全退化的 top 矩形同源。
            u, v = vals
            if mode == "top":
                return [u, -v, 0.0]
            if mode == "right":
                return [-v, u, 0.0]
            return [u, v, 0.0]
        x, y, z = (vals + [0.0, 0.0, 0.0])[:3]
        if mode == "top":
            # 上视基准面的草图局部 Y 轴指向模型 -Z（实测：输入 z=80 的矩形，
            # 拉伸后包围盒是 z -80..0）。要保证"输入模型坐标 = 得到模型坐标"，
            # 这里必须取反，否则所有按 z 正方向给的点（孔心、边、面）都会打在实体外。
            return [x, -z, 0.0]
        if mode == "right":
            # 右视基准面的局部 X 轴指向模型 -Z、局部 Y 轴指向模型 +Y
            # （实测：输入 corner[0,0,0] opposite[0,30,40]，拉伸后包围盒是
            # y 0..40、z -30..0——即 30 落到了 z 上、40 落到了 y 上）。
            # 因此 (u,v) = (-z, y) 才保证"输入模型坐标 = 得到模型坐标"。
            return [-z, y, 0.0]
        return [x, y, 0.0]

    out = []
    for raw in entities:
        if not isinstance(raw, dict):
            out.append(raw)
            continue
        item = dict(raw)
        for field in ("from", "to", "through", "corner", "opposite", "center", "point",
                      "major_point", "minor_point"):
            if field in item and isinstance(item[field], (list, tuple)):
                item[field] = proj(item[field], raw.get(field))
        if "points" in item:
            item["points"] = [proj(p, p) for p in item["points"]]
        if strict:
            _check_degenerate(item, mode)
        out.append(item)
    return out


def _iter_entity_points(entities):
    """遍历草图图元里的点字段：yield (标签, 点)。"""
    for idx, raw in enumerate(entities or [], start=1):
        if not isinstance(raw, dict):
            continue
        for field in _COORDS_POINT_FIELDS:
            if field in raw and isinstance(raw[field], (list, tuple)):
                yield "图元#%d.%s" % (idx, field), raw[field]
        if "points" in raw and isinstance(raw.get("points"), (list, tuple)):
            for pi, pt in enumerate(raw["points"], start=1):
                yield "图元#%d.points[%d]" % (idx, pi), pt


def _map_entity_points(entities, fn):
    """复制草图图元并把每个点字段经 fn(point, label) 改写。"""
    out = []
    for idx, raw in enumerate(entities or [], start=1):
        if not isinstance(raw, dict):
            out.append(raw)
            continue
        item = dict(raw)
        for field in _COORDS_POINT_FIELDS:
            if field in item and isinstance(item[field], (list, tuple)):
                item[field] = fn(item[field], "图元#%d.%s" % (idx, field))
        if "points" in item and isinstance(item.get("points"), (list, tuple)):
            item["points"] = [
                fn(pt, "图元#%d.points[%d]" % (idx, pi))
                for pi, pt in enumerate(item["points"], start=1)
            ]
        out.append(item)
    return out


def _coords_point_counts(entities):
    counts = {"2d": 0, "3d": 0}
    for _label, point in _iter_entity_points(entities):
        try:
            n = len(point)
        except TypeError:
            continue
        if n == 2:
            counts["2d"] += 1
        elif n == 3:
            counts["3d"] += 1
    return counts


def _effective_coords_mode(requested, counts):
    if requested != "auto":
        return requested
    has2 = bool(counts.get("2d"))
    has3 = bool(counts.get("3d"))
    if has2 and has3:
        return "mixed"
    if has3:
        return "model"
    if has2:
        return "local"
    return "auto"


def _lift_model_2d_entities(entities, plane_name):
    """内置标准基准面上 coords='model' 的 2 元点按面内模型坐标补齐第三轴。

    front: [x,y] → [x,y,0]；top: [x,z] → [x,0,z]；right: [y,z] → [0,y,z]。
    只用于内置基准面；自定义/实体面的 2 元点仍按草图局部 (u,v) 解释，不能猜。
    """
    key = plane_mode(plane_name)
    if key in ("top", "上视", "上"):
        mode = "top"
    elif key in ("right", "右视", "右"):
        mode = "right"
    else:
        mode = "front"

    def lift(point, _label):
        vals = [float(v) for v in point]
        if len(vals) == 2:
            if mode == "top":
                return [vals[0], 0.0, vals[1]]
            if mode == "right":
                return [0.0, vals[0], vals[1]]
            return [vals[0], vals[1], 0.0]
        return vals

    return _map_entity_points(entities, lift)


def _validate_coords_entities(entities, mode, plane_label=None, frame=None):
    """写前校验草图点坐标语义；返回 {'2d':n,'3d':m}。不触碰 COM。"""
    counts = {"2d": 0, "3d": 0}
    for label, point in _iter_entity_points(entities):
        try:
            vals = [float(v) for v in point]
        except (TypeError, ValueError):
            raise SwError("BAD_REQUEST：%s 坐标必须是数字，收到 %r" % (label, point))
        if len(vals) == 2:
            counts["2d"] += 1
            if mode == "model":
                raise SwError(
                    "BAD_REQUEST：coords='model' 时 %s 必须是 3 元模型坐标 [x,y,z] mm，"
                    "但收到 2 元点 %r。如果这是草图局部 (u,v)，请删掉 coords='model' "
                    "（或用 coords='local' / 只给 2 元点配 coords='auto'）。" % (label, point))
            continue
        if len(vals) != 3:
            raise SwError(
                "BAD_REQUEST：%s 必须是 [u,v] 或 [x,y,z]（mm），收到 %r" % (label, point))
        counts["3d"] += 1
        if mode == "local":
            if abs(vals[2]) > 1e-6:
                raise SwError(
                    "BAD_REQUEST：coords='local' 时 %s 只接受草图局部 [u,v] 或 [u,v,0]（mm），"
                    "但第三分量 %s ≠ 0（点 %r）。模型坐标点请改用 2 元/3 元配 coords='model'。"
                    % (label, vals[2], point))
            continue
        if mode in ("model", "auto") and frame and frame.get("n") and frame.get("origin_mm"):
            origin = frame["origin_mm"]
            normal = frame["n"]
            dist = abs(sum((vals[i] - float(origin[i])) * float(normal[i]) for i in range(3)))
            if dist > _COORDS_PLANE_TOL_MM:
                frame_txt = json.dumps({
                    "origin_mm": frame.get("origin_mm"),
                    "u": frame.get("u"),
                    "v": frame.get("v"),
                    "n": frame.get("n"),
                    "source": frame.get("source"),
                }, ensure_ascii=False, separators=(",", ":"))
                mode_txt = "coords='model'" if mode == "model" else "coords='auto' 的 3 元点"
                raise SwError(
                    "POINT_OFF_PLANE：%s %s 不落在基准面 %r 上（距平面 %.3f mm > %.3f mm）。"
                    "如果你给的是草图局部 (u,v) 坐标，请改用 2 元点 [u,v] 或显式传 "
                    "coords:'local'；如果给的是模型坐标，请核对点确实在该平面上。"
                    "spatialFrame=%s"
                    % (mode_txt, label, plane_label or "?", dist,
                       _COORDS_PLANE_TOL_MM, frame_txt))
    return counts


def _entities_as_local_2d(entities):
    """把所有点字段收敛为 2 元草图局部 [u,v]（供内置基准面 local 语义用）。"""
    def conv(point, label):
        vals = [float(v) for v in point]
        if len(vals) < 2:
            raise SwError("BAD_REQUEST：%s 至少需要 [u,v] 两个坐标" % label)
        if len(vals) >= 3 and abs(vals[2]) > 1e-6:
            raise SwError(
                "BAD_REQUEST：coords='local' 时 %s 第三分量 %s ≠ 0" % (label, vals[2]))
        return [vals[0], vals[1]]
    return _map_entity_points(entities, conv)


def _project_entities_via_transform(entities: list[dict[str, Any]], mat16,
                                    coords: str = "auto") -> list[dict[str, Any]]:
    """用真实草图变换把模型 mm 点转成草图局部坐标（自定义基准面专用）。

    2026-12-14 修：`_project_entities` 只认 front/top/right 关键字，落在
    「基准面1」这类偏移面上会退回 front 分支（取 x,y）。这一件上就出过事：
    草图三点全在 x=24，投影后 u 全是 24 → 矩形塌成两条 12 mm 线，退出草图
    看着有轮廓，拉伸报 `COM_NULL`，白建一件。

    这里走和 `sketch_on_face` 同一条路子（`_model_to_sketch_local`），
    代价是必须先进草图才拿得到 ModelToSketchTransform；失败由调用方
    退出草图 + 回滚半成品特征（`sketch()` 里本来就有这套兜底）。

    coords 语义（2026-12-26）：
      local  点按草图局部坐标原样落 [u,v,0]，不做模型变换（3 元须 z≈0）；
      model  点按模型坐标经 mat16 投影（必须 3 元）；
      auto   旧兼容：2 元局部原样透传，3 元按模型坐标投影。
    """
    mode = _normalize_coords(coords)

    def conv(point, label):
        vals = [float(v) for v in point]
        if len(vals) == 2:
            return [vals[0], vals[1], 0.0]
        vals = (vals + [0.0, 0.0, 0.0])[:3]
        if mode == "local":
            return [vals[0], vals[1], 0.0]
        return _model_to_sketch_local(mat16, [vals[:3]])[0]

    return _map_entity_points(entities, conv)


def _line_endpoint_m(raw: dict[str, Any], a_m: tuple[float, float, float],
                    kind: str) -> tuple[float, float, float]:
    """直线/构造线终点（米，草图局部系）。

    两种写法二选一：
      1) 两点式：from + to；
      2) 极坐标式：from + length(mm) + angle_deg（相对草图 +X 轴，逆时针为正）。
    角度在「投影后的草图局部坐标」里解释，因此 front/top/right 与面上草图都一致：
    调用方必须先把 from 投影成草图局部坐标再进来。
    """
    to = raw.get("to")
    length = raw.get("length")
    angle = raw.get("angle_deg")
    if to is not None:
        if length is not None or angle is not None:
            raise SwError(
                f"BAD_REQUEST：{kind} 不能同时给 to 和 length/angle_deg，二选一"
            )
        return _point(to)
    if length is None or angle is None:
        raise SwError(
            f"BAD_REQUEST：{kind} 需要 to，或 from + length + angle_deg"
        )
    try:
        length_mm = float(length)
        theta = math.radians(float(angle))
    except (TypeError, ValueError) as exc:
        raise SwError(
            f"BAD_REQUEST：length/angle_deg 必须是数字（mm/度），"
            f"收到 length={length!r} angle_deg={angle!r}"
        ) from exc
    if not math.isfinite(length_mm) or length_mm <= 0:
        raise SwError(f"BAD_REQUEST：length 必须为正数（mm），收到 {length!r}")
    if not math.isfinite(theta):
        raise SwError(f"BAD_REQUEST：angle_deg 必须为有限角度，收到 {angle!r}")
    return (
        a_m[0] + length_mm * MM * math.cos(theta),
        a_m[1] + length_mm * MM * math.sin(theta),
        a_m[2],
    )


def _draw_entities_raw(sm, entities: list[dict[str, Any]]):
    """画草图实体。

    返回 (counts, entity_segments)：
      counts           各类型计数（旧契约）；
      entity_segments  与 entities 等长的列表，每项是该逻辑实体创建出的
                       草图段 COM 对象列表（rectangle=4、polyline=N，其余=1；
                       point 是草图点对象，不是 SKETCHSEGMENT）。
    约束（constraints）按 entities 下标引用，所以必须保留段对象。
    """
    counts: dict[str, int] = {}
    entity_segments: list[list[Any]] = []
    if not entities:
        raise SwError("BAD_REQUEST：sketch 步骤至少要有一个 entities")
    for raw in entities:
        if not isinstance(raw, dict):
            raise SwError(f"BAD_REQUEST：entities 里每一项都必须是对象，收到 {raw!r}")
        kind = str(raw.get("type", "")).strip().lower()
        segs: list[Any] = []
        if kind == "line":
            a = _point(raw.get("from"))
            b = _line_endpoint_m(raw, a, "line")
            seg = sm.CreateLine(*a, *b)
            if seg is not None:
                segs.append(seg)
        elif kind == "centerline":
            a = _point(raw.get("from"))
            b = _line_endpoint_m(raw, a, "centerline")
            seg = sm.CreateCenterLine(*a, *b)
            if seg is not None:
                segs.append(seg)
        elif kind == "rectangle":
            # 统一拆成 4 条 line：corner+opposite / center+corner / 三点矩形。
            # 历史教训：CreateCornerRectangle 直接调用在个别状态下能进特征树，
            # 但经 sketch() 的 corner 画法会静默失败（草图无封闭轮廓），故固定 line。
            corners = _rectangle_corners_mm(raw)
            for i in range(4):
                p = _point(corners[i])
                q = _point(corners[(i + 1) % 4])
                seg = sm.CreateLine(*p, *q)
                if seg is not None:
                    segs.append(seg)
        elif kind == "circle":
            if raw.get("points") is not None:
                pts = raw["points"]
                if not isinstance(pts, (list, tuple)) or len(pts) != 3:
                    raise SwError("BAD_REQUEST：三点圆需要 points 恰好 3 个点")
                cx_mm, cy_mm, r_mm = _circumcircle_mm(pts[0], pts[1], pts[2])
                cz_mm = _xy(pts[0])[2]
            elif raw.get("center") is not None and raw.get("through") is not None:
                cx_mm, cy_mm, cz_mm = _xy(raw["center"])
                tx, ty, _ = _xy(raw["through"])
                r_mm = math.hypot(tx - cx_mm, ty - cy_mm)
                if r_mm <= 1e-9:
                    raise SwError("BAD_REQUEST：圆心与圆周点重合，半径为 0")
            else:
                if raw.get("diameter") is not None:
                    r_mm = float(raw["diameter"]) / 2.0
                elif raw.get("radius") is not None:
                    r_mm = float(raw["radius"])
                else:
                    raise SwError(
                        "BAD_REQUEST：circle 需要 radius/diameter、"
                        "center+through，或 points 三个点"
                    )
                if r_mm <= 0:
                    raise SwError("BAD_REQUEST：圆的直径/半径必须大于 0")
                cx_mm, cy_mm, cz_mm = _xy(raw["center"])
            cx, cy, cz = cx_mm * MM, cy_mm * MM, cz_mm * MM
            seg = sm.CreateCircle(cx, cy, cz, cx + r_mm * MM, cy, cz)
            if seg is not None:
                segs.append(seg)
        elif kind == "arc":
            # 2026-12-14 三层坑，逐层挖出来的（复现脚本 work/probe_arc_*.py）：
            # ① Create3PointArc(from, to, through) 的第三点会被丢掉 —— 弦长 10、矢高 0.5/1/3
            #    都建出同一个 90° 弧（弧长 11.1070 = 弦长×1.1107，半径被钉成 弦长/√2）。
            # ② 正解是 10 参 CreateArc(圆心, 起点, 终点, 方向)，本例型库里那个 4 参
            #    CreateArc(P1,P2,P3,Dir) 是旧版签名，按 4 个 VARIANT 数组传会「类型不匹配」；
            #    CreateArc2 在 SW2024 动态派发里根本没有（按名和按 dispid 都「找不到成员」）。
            # ③ 光换 API 还不够：SW 的草图推理会在退出草图时把弧终点吸附到「起点−90°」
            #    （弦长 10、矢高 3 的 123.9° 弧没事，87.2° 弧被改成 90°）。用 AddToDB=True
            #    关掉推理后端点不再动，弧长 11.035 对上解析 11.0345。
            a, b = _point(raw.get("from")), _point(raw.get("to"))
            through = _point(raw.get("through"))
            ccx, ccy, _cr = _circumcircle_mm(raw.get("from"), raw.get("through"),
                                             raw.get("to"))
            ccw = _arc_ccw(raw.get("from"), raw.get("through"), raw.get("to"))
            prev_db = None
            try:  # 关推理，避免 SW 改弧（读到就拿去还原，读不到就算了）
                prev_db = sm.AddToDB
                sm.AddToDB = True
            except Exception:  # noqa: BLE001
                prev_db = None
            try:
                seg = sm.CreateArc(ccx * MM, ccy * MM, a[2], *a, *b, ccw)
            finally:
                if prev_db is not None:
                    try:
                        sm.AddToDB = prev_db
                    except Exception:  # noqa: BLE001
                        pass
            if seg is None:  # 兜底：三点弧（形状可能被 SW 改，至少有图元）
                seg = sm.Create3PointArc(*a, *b, *through)
            if seg is not None:
                segs.append(seg)
        elif kind == "ellipse":
            # SW2024 实测（2026-12-19，测试件 几何图元_五形_01）：
            # CreateEllipse2 在动态派发里不存在；9 参 CreateEllipse(中心, 长轴端点, 短轴端点)
            # 可用且返回 SketchSegment。三个点都是草图局部绝对坐标（不是向量）。
            if raw.get("center") is None:
                raise SwError("BAD_REQUEST：ellipse 需要 center")
            cx_mm, cy_mm, cz_mm = _xy(raw["center"])
            if raw.get("major_point") is not None and raw.get("minor_point") is not None:
                mx, my, _ = _xy(raw["major_point"])
                nx, ny, _ = _xy(raw["minor_point"])
                ax, ay = mx - cx_mm, my - cy_mm
                bx, by = nx - cx_mm, ny - cy_mm
            else:
                a_val = raw.get("major_radius", raw.get("a"))
                b_val = raw.get("minor_radius", raw.get("b"))
                if a_val is None or b_val is None:
                    raise SwError(
                        "BAD_REQUEST：ellipse 需要 major_radius+minor_radius，"
                        "或 major_point+minor_point"
                    )
                a_mm, b_mm = float(a_val), float(b_val)
                if a_mm <= 0 or b_mm <= 0:
                    raise SwError("BAD_REQUEST：椭圆长/短半轴必须大于 0")
                theta = math.radians(float(raw.get("rotation_deg", 0.0) or 0.0))
                ca, sa = math.cos(theta), math.sin(theta)
                ax, ay = a_mm * ca, a_mm * sa
                bx, by = -b_mm * sa, b_mm * ca
            if abs(ax) + abs(ay) <= 1e-9 or abs(bx) + abs(by) <= 1e-9:
                raise SwError("BAD_REQUEST：椭圆长轴/短轴点与圆心重合，半轴为 0")
            if abs(ax * by - ay * bx) <= 1e-9:
                raise SwError("BAD_REQUEST：椭圆长轴与短轴点共线，无法确定椭圆")
            cx, cy, cz = cx_mm * MM, cy_mm * MM, cz_mm * MM
            seg = sm.CreateEllipse(
                cx, cy, cz,
                cx + ax * MM, cy + ay * MM, cz,
                cx + bx * MM, cy + by * MM, cz,
            )
            if seg is not None:
                segs.append(seg)
        elif kind == "polyline":
            points = raw.get("points") or []
            if len(points) < 2:
                raise SwError("BAD_REQUEST：polyline 至少要两个点")
            pts = [_point(p) for p in points]
            if raw.get("closed", True):
                pts.append(pts[0])
            for i in range(len(pts) - 1):
                seg = sm.CreateLine(*pts[i], *pts[i + 1])
                if seg is not None:
                    segs.append(seg)
        elif kind == "spline":
            # ① 过点样条：ISketchManager.CreateSpline2(PointData, SimulateNaturalEnds)
            # 2026-12-13 实测（波纹管）：101 点一条，出单一面，旋转后是无接缝母线；
            # 端点与其他段坐标完全相同时 SW 自动推断重合，可直接构成闭合轮廓。
            points = raw.get("points") or []
            if len(points) < 2:
                raise SwError("BAD_REQUEST：spline 至少要两个点")
            pts = [_point(p) for p in points]
            flat: list[float] = []
            for p in pts:
                flat.extend(p)
            arr = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(flat))
            # 一参的 CreateSpline 在 pywin32 动态派发下抛
            # `TypeError: 'NoneType' object is not callable`（可选参没被编组），
            # CreateSpline2 才回正常的 SketchSegment。2026-12-13 实测。
            # 第二参是 SimulateNaturalEnds（自然端条件），不是"闭合"。
            seg = sm.CreateSpline2(arr, bool(raw.get("simulate_natural_ends", False)))
            if seg is not None:
                segs.append(seg)
        elif kind == "spline_eq":
            # ② 方程式驱动（显式）：CreateEquationSpline(YExpression, RangeStart, RangeEnd,
            #    IsAngleRange, RotationAngle, XOffset, YOffset, LockStart, LockEnd)
            # 表达式与范围都用模型单位（本机 mm），变量名固定 x。
            yexpr = str(raw.get("y") or raw.get("expr") or "").strip()
            if not yexpr:
                raise SwError("BAD_REQUEST：spline_eq 需要 y 表达式（变量名 x）")
            seg = sm.CreateEquationSpline(
                yexpr,
                float(raw.get("x0", 0.0)),
                float(raw.get("x1", 10.0)),
                bool(raw.get("is_angle", False)),
                float(raw.get("rotation_deg", 0.0) or 0.0),
                float(raw.get("x_offset", 0.0) or 0.0),
                float(raw.get("y_offset", 0.0) or 0.0),
                bool(raw.get("lock_start", False)),
                bool(raw.get("lock_end", False)),
            )
            if seg is not None:
                segs.append(seg)
        elif kind == "spline_eq3":
            # ③ 方程式驱动（参数式）：CreateEquationSpline2(XExpr, YExpr, ZExpr,
            #    RangeStart, RangeEnd, IsAngleRange, RotationAngle, XOffset, YOffset,
            #    LockStart, LockEnd)。变量名统一 t，三段表达式都可引用 t。
            xexpr = str(raw.get("x") or "t").strip()
            yexpr = str(raw.get("y") or "0").strip()
            zexpr = str(raw.get("z") or "0").strip()
            seg = sm.CreateEquationSpline2(
                xexpr, yexpr, zexpr,
                str(raw.get("t0", 0.0)),
                str(raw.get("t1", 6.283185307179586)),
                bool(raw.get("is_angle", False)),
                float(raw.get("rotation_deg", 0.0) or 0.0),
                float(raw.get("x_offset", 0.0) or 0.0),
                float(raw.get("y_offset", 0.0) or 0.0),
                bool(raw.get("lock_start", False)),
                bool(raw.get("lock_end", False)),
            )
            if seg is not None:
                segs.append(seg)
        elif kind == "spline3":
            # ④ 3D / 贴面样条：CreateSpline3(PointData, Surfs, Direction,
            #    SimulateNaturalEnds, Status[BYREF|VARIANT])
            # 坑：Status 必须是 VARIANT(VT_BYREF|VT_VARIANT, VARIANT(VT_I4, 0))，
            # 传 BYREF|I4 / 裸 int / None 全部报「类型不匹配（参数 5）」。
            points = raw.get("points") or []
            if len(points) < 2:
                raise SwError("BAD_REQUEST：spline3 至少要两个点")
            pts = [_point(p) for p in points]
            flat: list[float] = []
            for p in pts:
                flat.extend(p)
            surfs = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_VARIANT, ())
            direction = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_VARIANT, ())
            if raw.get("direction"):
                d = [float(v) for v in raw["direction"]][:3]
                direction = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(d))
            status = VARIANT(
                pythoncom.VT_BYREF | pythoncom.VT_VARIANT,
                VARIANT(pythoncom.VT_I4, 0),
            )
            seg = sm.CreateSpline3(
                VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(flat)),
                surfs, direction, bool(raw.get("simulate_natural_ends", False)), status,
            )
            if seg is not None:
                segs.append(seg)
        elif kind == "point":
            # 异型孔靠草图点定位（不是圆），所以这里必须支持单独的点
            p = raw.get("point") or raw.get("from") or raw.get("center")
            seg = sm.CreatePoint(*_point(p))
            if seg is not None:
                segs.append(seg)
        else:
            raise SwError(
                f"BAD_REQUEST：不支持的实体类型 {kind!r}"
                "（可用 line/centerline/rectangle/circle/arc/ellipse/spline/spline_eq/spline_eq3/spline3/polyline/point）"
            )
        # 任意草图实体（含圆弧）可显式设 construction:true 转为构造几何；
        # 不能只靠 centerline 类型，因为 CreateCenterLine 只支持直线。
        if raw.get("construction"):
            if kind == "point":
                raise SwError("BAD_REQUEST：point 不支持 construction")
            for seg in segs:
                try:
                    seg.ConstructionGeometry = True
                except Exception as exc:  # noqa: BLE001
                    raise SwError(
                        f"SKETCH_CONSTRUCTION_FAILED：{kind} 设为构造几何失败（"
                        f"{type(exc).__name__}: {exc}）") from exc
        counts[kind] = counts.get(kind, 0) + 1
        entity_segments.append(segs)
    return counts, entity_segments


def _draw_entities(sm, entities: list[dict[str, Any]]):
    """画草图实体（统一关掉 SW 草图推理）。

    2026-12-15 实测（弹簧垫圈端切）：坐标本来是精确给的，但 SW 的推理会把新端点
    吸到已有实体的边/顶点上 —— top 面上远处的 (40,0)→(50,0) 量出来是 10.000，
    而贴着扫掠体的 (12,0)→(22,0) 被改画成 9.337；于是端切轮廓一贴上去就变形，
    FeatureCut4 四种组合全返回 None（COM_NULL，读作"草图没有封闭轮廓"）。
    AddToDB=True 关掉推理后端点不再动（跟 arc 的修法同源，见 CreateArc 那段注释）。
    """
    prev = None
    try:
        prev = sm.AddToDB
        sm.AddToDB = True
    except Exception:  # noqa: BLE001
        prev = None
    try:
        return _draw_entities_raw(sm, entities)
    finally:
        if prev is not None:
            try:
                sm.AddToDB = prev
            except Exception:  # noqa: BLE001
                pass


CONSTRAINT_TOKENS: dict[str, str] = {
    "tangent": "sgTANGENT",
    "concentric": "sgCONCENTRIC",
    "coincident": "sgCOINCIDENT",
    "collinear": "sgCOLINEAR",
    "horizontal": "sgHORIZONTAL",
    "vertical": "sgVERTICAL",
    "parallel": "sgPARALLEL",
    "perpendicular": "sgPERPENDICULAR",
    "equal": "sgSAMELENGTH",
    "symmetric": "sgSYMMETRIC",
    "midpoint": "sgATMIDDLE",
    "fix": "sgFIXED",
}


_SINGLE_SEGMENT_CONSTRAINTS = {"horizontal", "vertical", "fix"}


SKETCH_RELATION_TYPE_NAMES: dict[int, str] = {
    0: "invalid", 1: "distance", 2: "angle", 3: "radius", 4: "horizontal",
    5: "vertical", 6: "tangent", 7: "parallel", 8: "perpendicular",
    9: "coincident", 10: "concentric", 11: "symmetric", 12: "midpoint",
    13: "atIntersect", 14: "equal", 15: "diameter", 16: "offsetEdge",
    17: "fixed", 18: "arcAngle90", 19: "arcAngle180", 20: "arcAngle270",
    21: "arcAngleTop", 22: "arcAngleBottom", 23: "arcAngleLeft",
    24: "arcAngleRight", 25: "horizontalPoints", 26: "verticalPoints",
    27: "collinear", 28: "coradial", 29: "snapGrid", 30: "snapLength",
    31: "snapAngle", 32: "useEdge", 33: "ellipseAngle90",
    34: "ellipseAngle180", 35: "ellipseAngle270", 36: "ellipseAngleTop",
    37: "ellipseAngleBottom", 38: "ellipseAngleLeft", 39: "ellipseAngleRight",
    40: "pierce", 41: "doubleDistance", 42: "mergePoints", 43: "angle3Point",
    44: "arcLength", 45: "normal", 46: "normalPoints", 47: "sketchOffset",
    48: "alongX", 49: "alongY", 50: "alongZ", 51: "alongXPoints",
    52: "alongYPoints", 53: "alongZPoints", 54: "parallelYZ", 55: "parallelZX",
    56: "intersection", 57: "patterned", 58: "isobypoint", 59: "sameIsoparam",
    60: "fitSpline", 61: "equalCurvature", 62: "equalTangent", 63: "tangentFace",
    64: "alongX3D", 65: "alongY3D", 66: "alongXPoints3D", 67: "alongYPoints3D",
    68: "traction", 69: "beltTraction", 70: "blockFixedLock",
    71: "blockNormalLock", 72: "blockRotateLock", 73: "fakeSlotConstraint",
    74: "fixedSlot", 75: "sameSlots", 76: "linearPatternCount",
    77: "circularPatternCount", 78: "radialOffset", 79: "planarOffset",
    80: "equalCurv3DAlign", 81: "flangeFaceDist", 82: "conicRho", 83: "c3Touch",
    84: "doubleAngle", 85: "sameCurveLength",
}


SKETCH_CONSTRAINED_STATUS_NAMES: dict[int, str] = {
    1: "unknown", 2: "underConstrained", 3: "fullyConstrained",
    4: "overConstrained", 5: "noSolution", 6: "invalidSolution",
    7: "autosolveOff",
}


SKETCH_CONSTRAINED_STATUS_LABELS: dict[int, str] = {
    1: "未知", 2: "欠定义", 3: "完全定义", 4: "过定义",
    5: "无解", 6: "无效解", 7: "自动求解关闭",
}


SKETCH_DIMENSION_TYPE_NAMES: dict[int, str] = {
    0: "unknown", 1: "ordinate", 2: "linear", 3: "angular", 4: "arcLength",
    5: "radial", 6: "diameter", 7: "horizontalOrdinate", 8: "verticalOrdinate",
    9: "zAxis", 10: "chamfer", 11: "horizontalLinear", 12: "verticalLinear",
    13: "scalar", 14: "radialLinear", 15: "diametricLinear", 16: "angularOrdinate",
}


SKETCH_ARC_END_CONDITIONS: dict[int, str] = {
    0: "none", 1: "center", 2: "min", 3: "max",
}


SKETCH_RELATION_ENTITY_TYPE_NAMES: dict[int, str] = {
    0: "unknown", 1: "subSketch", 2: "point", 3: "line", 4: "arc",
    5: "ellipse", 6: "parabola", 7: "spline", 8: "hatch", 9: "text",
    10: "plane", 11: "cylinder", 12: "sphere", 13: "surface", 14: "dimension",
}


DIMENSION_DRIVEN_STATE_NAMES: dict[int, str] = {
    0: "unknown", 1: "driven", 2: "driving",
}


def _resolve_constraint_segment(entity_segments, ref, what: str):
    """把约束里的 a/b 引用解析成一个草图段 COM 对象。

    ref 支持：
      整数 i                -> 第 i 个逻辑实体的第 0 段；
      {"index": i, "seg": j} -> 第 i 个逻辑实体的第 j 段（rectangle/polyline）。
    """
    if ref is None:
        raise SwError(
            f"BAD_REQUEST：{what} 缺少引用；需要实体下标或 {{\"index\":i,\"seg\":j}}"
            "（段级引用写在 a/b 里，不是 segments）"
        )
    if isinstance(ref, bool):
        raise SwError(f"BAD_REQUEST：{what} 的引用不支持布尔值")
    if isinstance(ref, dict):
        if ref.get("index") is None:
            raise SwError(f"BAD_REQUEST：{what} 的 {{\"index\":i[, \"seg\":j]}} 缺 index")
        try:
            idx = int(ref.get("index"))
            sub = int(ref.get("seg", 0))
        except (TypeError, ValueError):
            raise SwError(
                f"BAD_REQUEST：{what} 的 index/seg 必须是整数"
                f"（收到 index={ref.get('index')!r}, seg={ref.get('seg')!r}）")
    else:
        try:
            idx, sub = int(ref), 0
        except (TypeError, ValueError):
            raise SwError(
                f"BAD_REQUEST：{what} 的引用只能是实体下标或 {{\"index\":i,\"seg\":j}}"
                f"（收到 {ref!r}）")
    if idx < 0 or idx >= len(entity_segments):
        raise SwError(f"BAD_REQUEST：约束 {what} 引用了不存在的实体下标 {idx}")
    segs = entity_segments[idx]
    if not segs:
        raise SwError(f"BAD_REQUEST：约束 {what} 的实体 {idx} 没有可选段（point 不支持段级约束）")
    if sub < 0 or sub >= len(segs):
        raise SwError(
            f"BAD_REQUEST：约束 {what} 的实体 {idx} 只有 {len(segs)} 段，"
            f"seg={sub} 越界"
        )
    return segs[sub]


def _sketch_object_name(obj, fallback: str = "") -> str:
    """草图/草图特征对象名（GetName/Name 逐级试）；取不到回 fallback。"""
    if obj is None:
        return fallback
    for attr in ("GetName", "Name"):
        try:
            v = _value(obj, attr)
            if v:
                return str(v)
        except Exception:  # noqa: BLE001
            continue
    return fallback


def _sketch_point_xyz_mm(pt) -> list[float]:
    """SketchPoint / 点对象 -> 草图局部 [x,y,z] mm（API 坐标是米）。"""
    if isinstance(pt, (tuple, list)):
        vals = [float(v) for v in pt[:3]]
    else:
        vals = []
        for attr in ("X", "Y", "Z"):
            try:
                vals.append(float(_value(pt, attr)))
            except Exception:  # noqa: BLE001
                vals.append(0.0)
    while len(vals) < 3:
        vals.append(0.0)
    return [round(vals[0] * 1000.0, 6), round(vals[1] * 1000.0, 6), round(vals[2] * 1000.0, 6)]


def _sketch_points(sk) -> list[Any]:
    try:
        return list(_value(sk, "GetSketchPoints2") or [])
    except Exception:  # noqa: BLE001
        try:
            return list(_value(sk, "GetSketchPoints") or [])
        except Exception:  # noqa: BLE001
            return []


def _find_sketch_point_near(sk, coord_mm, tol_mm: float, what: str):
    """在 ActiveSketch 的点里找离 coord_mm 最近的一个，超出容差报 BAD_REQUEST。"""
    pts = _sketch_points(sk)
    if not pts:
        raise SwError(f"BAD_REQUEST：{what} 按坐标找点时当前草图没有点")
    want = [float(v) for v in coord_mm]
    while len(want) < 3:
        want.append(0.0)
    cands = []
    nearest = None
    for idx, pt in enumerate(pts):
        xyz = _sketch_point_xyz_mm(pt)
        d = math.sqrt((xyz[0] - want[0]) ** 2 + (xyz[1] - want[1]) ** 2
                      + (xyz[2] - want[2]) ** 2)
        if nearest is None or d < nearest[0]:
            nearest = (d, idx, pt, xyz)
        if d <= tol_mm:
            cands.append((d, idx, pt, xyz))
    if not cands:
        d, idx, _pt, xyz = nearest
        raise SwError(
            f"BAD_REQUEST：{what} 在坐标 {want[:3]} mm 附近 {tol_mm} mm 内找不到草图点"
            f"（最近点 #{idx} {xyz[:2]}，距离 {round(d, 4)} mm）"
        )
    cands.sort(key=lambda t: (t[0], t[1]))
    d, idx, pt, xyz = cands[0]
    return pt, {
        "kind": "point",
        "via": "coordinate",
        "pointIndex": idx,
        "pointMm": xyz[:2],
        "distanceMm": round(d, 6),
        "matchedCount": len(cands),
    }


def _point_from_segment_feature(sk, seg, field: str, what: str):
    """取段端点/圆心对应的 SketchPoint（优先 GetXxxPoint2，退到 tuple 坐标匹配）。"""
    methods = {
        "center": ("GetCenterPoint2", "GetCenterPoint"),
        "start": ("GetStartPoint2", "GetStartPoint"),
        "end": ("GetEndPoint2", "GetEndPoint"),
    }[field]
    val = None
    via = methods[0]
    for meth in methods:
        try:
            val = _value(seg, meth)
            if val is not None:
                via = meth
                break
        except Exception:  # noqa: BLE001
            continue
    if val is None:
        raise SwError(f"BAD_REQUEST：{what} 取不到段的 {field} 点")
    if isinstance(val, (tuple, list)):
        # 普通端点返回 tuple（米）；换回 SketchPoint 对象以便 Select2。
        pt, info = _find_sketch_point_near(sk, _sketch_point_xyz_mm(val), 0.05, what)
        info["via"] = f"{via}->coordinate"
        return pt, info
    xyz = _sketch_point_xyz_mm(val)
    idx = None
    try:
        for i, p in enumerate(_sketch_points(sk)):
            q = _sketch_point_xyz_mm(p)
            if (abs(q[0] - xyz[0]) < 1e-3 and abs(q[1] - xyz[1]) < 1e-3
                    and abs(q[2] - xyz[2]) < 1e-3):
                idx = i
                break
    except Exception:  # noqa: BLE001
        pass
    info = {"kind": "point", "via": via, "pointMm": xyz[:2]}
    if idx is not None:
        info["pointIndex"] = idx
    return val, info


def _resolve_constraint_target(sk, entity_segments, ref, what: str):
    """把约束 a/b 解析成 (COM对象, kind, 说明)。

    支持：
      整数 / {"index":i,"seg":j}   -> 草图段（原行为）
      {"point": i}                 -> 第 i 个 SketchPoint（0 起，GetSketchPoints2 顺序）
      {"point": [x,y]| [x,y,z]}    -> 草图局部坐标最近的 SketchPoint（默认容差 0.05 mm；
                                      可加 tolerance_mm/tol）
      {"center_of": 实体引用}      -> 该圆/圆弧的圆心点（也认 arc_center）
      {"endpoint_of": 实体引用, "which":"start"|"end"} -> 该段起点/终点
      {"sketch_point": ...}        -> point 的别名
    """
    if not isinstance(ref, dict):
        seg = _resolve_constraint_segment(entity_segments, ref, what)
        return seg, "segment", {"kind": "segment", "via": "entity", "entity": ref}

    if "point" in ref or "sketch_point" in ref:
        spec = ref.get("point", ref.get("sketch_point"))
        if isinstance(spec, dict):
            # 允许 {"point": {"center_of": 0}} / {"point": {"endpoint_of":0,...}}
            inner = dict(spec)
            if "tolerance_mm" in ref and "tolerance_mm" not in inner:
                inner["tolerance_mm"] = ref["tolerance_mm"]
            if "tol" in ref and "tol" not in inner:
                inner["tol"] = ref["tol"]
            return _resolve_constraint_target(sk, entity_segments, inner, what)
        if isinstance(spec, (list, tuple)):
            tol_raw = ref.get("tolerance_mm", ref.get("tol", 0.05))
            try:
                tol = float(tol_raw)
            except (TypeError, ValueError):
                raise SwError(f"BAD_REQUEST：{what}.tolerance_mm 必须是数字")
            if tol < 0:
                raise SwError(f"BAD_REQUEST：{what}.tolerance_mm 不能为负")
            pt, info = _find_sketch_point_near(sk, spec, tol, what)
            return pt, "point", info
        if isinstance(spec, bool):
            raise SwError(f"BAD_REQUEST：{what}.point 不支持布尔值")
        try:
            idx = int(spec)
        except (TypeError, ValueError):
            raise SwError(
                f"BAD_REQUEST：{what}.point 只认点索引、[x,y] 坐标，或 center_of/endpoint_of 对象")
        pts = _sketch_points(sk)
        if idx < 0 or idx >= len(pts):
            raise SwError(
                f"BAD_REQUEST：{what}.point={idx} 越界（当前草图共 {len(pts)} 个点，0 起）")
        xyz = _sketch_point_xyz_mm(pts[idx])
        return pts[idx], "point", {
            "kind": "point", "via": "index", "pointIndex": idx, "pointMm": xyz[:2]}

    if "center_of" in ref or "arc_center" in ref:
        inner = ref.get("center_of", ref.get("arc_center"))
        seg = _resolve_constraint_segment(entity_segments, inner, f"{what}.center_of")
        pt, info = _point_from_segment_feature(sk, seg, "center", f"{what}.center_of")
        return pt, "point", info

    if "endpoint_of" in ref:
        inner = ref.get("endpoint_of")
        which = str(ref.get("which") or "start").strip().lower()
        if which in ("first", "from", "p1"):
            which = "start"
        if which in ("last", "to", "p2"):
            which = "end"
        if which not in ("start", "end"):
            raise SwError(f"BAD_REQUEST：{what}.which 只认 start/end")
        seg = _resolve_constraint_segment(entity_segments, inner, f"{what}.endpoint_of")
        pt, info = _point_from_segment_feature(sk, seg, which, f"{what}.endpoint_of")
        info["endpoint"] = which
        return pt, "point", info

    if "index" in ref or "seg" in ref:
        seg = _resolve_constraint_segment(entity_segments, ref, what)
        return seg, "segment", {"kind": "segment", "via": "entity", "entity": ref}

    raise SwError(
        f"BAD_REQUEST：{what} 引用格式不支持；可用实体下标/{{index,seg}}，"
        '或 {"point":i}/{"point":[x,y]}/{"center_of":i}/{"endpoint_of":i,"which":"start"}')


def _ensure_sketch_editing(doc, sm=None, sketch_name: str = "", what: str = "",
                           allow_reenter: bool = True):
    """确保当前在草图编辑态；丢失时尝试重进已知草图，失败则显式报错。

    背景：部分命令（如 EditRebuild3）会退出草图编辑态；后续 Select/SketchAddConstraints/
    尺寸创建在非编辑态下可能静默无效。这里绝不假装成功：能自动重进就重进并回报 recovered，
    否则抛 SKETCH_NOT_ACTIVE。
    """
    sm = sm or _value(doc, "SketchManager")
    sk = None
    try:
        sk = _value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        sk = None
    info = {
        "what": what,
        "activeBefore": sk is not None,
        "recovered": False,
        "sketch": _sketch_object_name(sk, sketch_name),
    }
    if sk is not None:
        return sk, info
    if not allow_reenter:
        raise SwError(
            "SKETCH_NOT_ACTIVE：%s 需要草图编辑态，但 ActiveSketch 为空" % (what or "当前操作"))
    # 先试最后添加的特征（新建草图场景最快，不扫特征树）
    feat = None
    via = ""
    try:
        last = _value(doc.Extension, "GetLastFeatureAdded")
    except Exception:  # noqa: BLE001
        last = None
    if last is not None:
        try:
            lname = str(_value(last, "Name"))
            ltype = str(_value(last, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            lname, ltype = "", ""
        is_sketch = ltype == "ProfileFeature" or "Sketch" in ltype or "Profile" in ltype
        if is_sketch and (not sketch_name or lname == sketch_name or sketch_name in lname):
            feat, via = last, "lastFeature"
            sketch_name = lname or sketch_name
    if feat is None and sketch_name:
        try:
            _clear_selection(doc)
            ok = bool(_value(doc, "SelectByID2", sketch_name, "SKETCH",
                             0.0, 0.0, 0.0, False, 0, None, 0))
            if ok:
                # SelectByID2 之后无需再取 Feature 对象，EditSketch 直接进选中草图
                via = "selectByName"
            else:
                for n, kind, f in tree_items(doc):
                    if n == sketch_name or (kind == "ProfileFeature" and sketch_name in n):
                        feat, via = f, "tree"
                        break
        except Exception:  # noqa: BLE001
            feat = None
    if via == "selectByName":
        try:
            _value(doc, "EditSketch")
        except Exception as exc:  # noqa: BLE001
            raise SwError(
                f"SKETCH_NOT_ACTIVE：%s 时 ActiveSketch 为空，"
                f"重新进入草图 {sketch_name!r} 失败（{type(exc).__name__}: {exc}）"
                % (what or "当前操作")) from exc
    elif feat is not None:
        try:
            _clear_selection(doc)
            try:
                picked = bool(feat.Select4(False, empty_dispatch()))
            except Exception:  # noqa: BLE001
                picked = bool(feat.Select2(False, 0))
            if not picked:
                raise SwError("选不中草图特征")
            _value(doc, "EditSketch")
        except Exception as exc:  # noqa: BLE001
            raise SwError(
                f"SKETCH_NOT_ACTIVE：%s 时 ActiveSketch 为空，"
                f"重新进入草图 {sketch_name!r} 失败（{type(exc).__name__}: {exc}）"
                % (what or "当前操作")) from exc
    else:
        raise SwError(
            "SKETCH_NOT_ACTIVE：%s 时 ActiveSketch 为空，且%s找不到可重新进入的草图；"
            "请勿在退出草图后继续加约束/尺寸"
            % (what or "当前操作",
               f"草图 {sketch_name!r}" if sketch_name else "未指定草图名"))
    try:
        sk = _value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        sk = None
    if sk is None:
        raise SwError(
            "SKETCH_NOT_ACTIVE：%s 时 ActiveSketch 为空，尝试重新进入%s后仍为空"
            % (what or "当前操作", f"草图 {sketch_name!r}" if sketch_name else "草图"))
    info.update({"recovered": True, "sketch": _sketch_object_name(sk, sketch_name),
                 "via": via})
    try:
        sys.stderr.write("sw_forge sketch: %s 草图编辑态丢失，已重新进入 %s（%s）\n" %
                         (what or "sketch", info["sketch"], via))
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    return sk, info


def _select_sketch_segment(seg, append: bool) -> bool:
    """选中一个草图段；Select2 优先，失败退 Select4（空 callout dispatch）。"""
    try:
        if bool(seg.Select2(append, 0)):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        return bool(seg.Select4(append, VARIANT(pythoncom.VT_DISPATCH, None)))
    except Exception:  # noqa: BLE001
        return False


def _sketch_relation_types(sk) -> list[int]:
    """回读当前草图全部几何关系的类型号（GetRelationType 是属性，不是方法）。"""
    try:
        rm = sk.RelationManager
        rels = list(rm.GetRelations(0) or [])
    except Exception:  # noqa: BLE001
        return []
    types: list[int] = []
    for r in rels:
        try:
            v = getattr(r, "GetRelationType", None)
            types.append(int(v() if callable(v) else v))
        except Exception:  # noqa: BLE001
            continue
    return types


def _apply_sketch_constraints(doc, sm, entity_segments, constraints,
                              sketch_name: str | None = None) -> dict[str, Any]:
    """在草图编辑态内逐条加几何关系。

    a/b 既可以是原实体引用（整数 / {"index":i,"seg":j}），也可以是点级引用：
      {"point": i} / {"point": [x,y]} / {"center_of": 实体引用} /
      {"endpoint_of": 实体引用, "which": "start"|"end"}。
    SW 的 SketchAddConstraints 无返回值、对"已满足/非法名"不抛异常，所以：
      - 调用前校验约束名与引用（非法直接 BAD_REQUEST，不进 SW）；
      - 每条记录 selected / 目标说明 / 关系类型增量 / 错误；
      - 不因为单条约束失败而中断整张草图（几何仍可拉伸），但失败必须在回包里可见；
      - 若 ActiveSketch 丢失（例如中途触发重建退出草图），自动尝试重进已知草图，
        重进失败则显式抛 SKETCH_NOT_ACTIVE，绝不假装成功。
    """
    if not constraints:
        return {"requested": 0, "applied": 0, "failed": 0, "items": [],
                "relationCount": None, "constrainedStatus": None, "editState": None}
    if not isinstance(constraints, list):
        raise SwError("BAD_REQUEST：constraints 必须是数组")
    sk, edit_state = _ensure_sketch_editing(
        doc, sm, sketch_name or "", "constraints", allow_reenter=True)

    # 先把全部约束解析/校验完，避免一半合法一半参数错的尴尬。
    parsed: list[dict[str, Any]] = []
    for i, c in enumerate(constraints):
        if not isinstance(c, dict):
            raise SwError(f"BAD_REQUEST：constraints[{i}] 必须是对象")
        ctype = str(c.get("type", "")).strip().lower()
        token = CONSTRAINT_TOKENS.get(ctype)
        if token is None:
            raise SwError(
                f"BAD_REQUEST：不支持的约束类型 {ctype!r}；"
                f"可用 {sorted(CONSTRAINT_TOKENS)}"
            )
        if c.get("a") is None:
            hint = ""
            if "segments" in c:
                hint = ("（这里出现 segments 字段：段级约束要写在 a/b，"
                        '如 {"type":"horizontal","a":{"index":0,"seg":0}}）')
            raise SwError(
                f"BAD_REQUEST：constraints[{i}] 的 {ctype} 约束缺少 a（第一个实体或点引用）{hint}")
        obj_a, kind_a, info_a = _resolve_constraint_target(
            sk, entity_segments, c.get("a"), f"constraints[{i}].a")
        obj_b = kind_b = info_b = None
        if ctype not in _SINGLE_SEGMENT_CONSTRAINTS:
            if c.get("b") is None:
                raise SwError(f"BAD_REQUEST：{ctype} 约束需要 b（第二个实体或点）")
            obj_b, kind_b, info_b = _resolve_constraint_target(
                sk, entity_segments, c.get("b"), f"constraints[{i}].b")
        parsed.append({"i": i, "type": ctype, "token": token,
                       "obj_a": obj_a, "kind_a": kind_a, "info_a": info_a,
                       "obj_b": obj_b, "kind_b": kind_b, "info_b": info_b})

    before_types = _sketch_relation_types(sk)
    items: list[dict[str, Any]] = []
    applied = 0
    failed = 0
    for p in parsed:
        i = p["i"]
        ctype = p["type"]
        token = p["token"]
        # 每条之前确认仍在草图编辑态；丢了就试重进，重不进直接报错（不静默算成功）
        try:
            sk, cur_state = _ensure_sketch_editing(
                doc, sm, edit_state.get("sketch") or sketch_name or "",
                f"constraints[{i}]", allow_reenter=True)
        except SwError as exc:
            raise SwError(
                f"SKETCH_EDIT_STATE_LOST：加第 {i} 条 {ctype} 约束前 ActiveSketch 丢失，"
                f"自动重进失败（{exc}）") from exc
        if cur_state.get("recovered"):
            edit_state["recovered"] = True
            edit_state.setdefault("recoveredAt", []).append(i)
            # 换进重进后的草图对象：关系基线以当前为准，避免误报新增
            before_types = _sketch_relation_types(sk)
        doc.ClearSelection2(True)
        ok_a = _select_sketch_segment(p["obj_a"], False)
        ok_b = True
        if p["obj_b"] is not None:
            ok_b = _select_sketch_segment(p["obj_b"], True)
        if not (ok_a and ok_b):
            failed += 1
            items.append({"index": i, "type": ctype, "token": token,
                          "status": "select_failed", "selected": [ok_a, ok_b],
                          "targets": [p["info_a"], p["info_b"]]})
            continue
        try:
            doc.SketchAddConstraints(token)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            items.append({"index": i, "type": ctype, "token": token,
                          "status": "error", "error": f"{type(exc).__name__}: {exc}",
                          "targets": [p["info_a"], p["info_b"]]})
            continue
        # SW 对"本就满足"的约束不新增关系，这不算失败；只记录是否有新增类型。
        after_types = _sketch_relation_types(sk)
        new_types = [t for t in after_types if t not in before_types]
        before_types = after_types
        applied += 1
        items.append({"index": i, "type": ctype, "token": token,
                      "status": "accepted", "newRelationTypes": new_types,
                      "selected": [ok_a, ok_b], "targetKinds": [p["kind_a"], p["kind_b"]],
                      "targets": [p["info_a"], p["info_b"]]})
    relation_count = len(before_types)
    constrained_status = None
    if sk is not None:
        try:
            raw = _value(sk, "GetConstrainedStatus")
            constrained_status = int(raw) if raw is not None else None
        except Exception:  # noqa: BLE001
            constrained_status = None
    return {"requested": len(constraints), "applied": applied, "failed": failed,
            "items": items, "relationCount": relation_count,
            "constrainedStatus": constrained_status, "editState": edit_state}


DIMENSION_KINDS: dict[str, tuple[str, bool, str]] = {
    "radius": ("AddRadialDimension2", False, "mm"),
    "diameter": ("AddDiameterDimension2", False, "mm"),
    "length": ("AddDimension2", False, "mm"),
    "horizontal": ("AddHorizontalDimension2", True, "mm"),
    "vertical": ("AddVerticalDimension2", True, "mm"),
    "distance": ("AddDimension2", True, "mm"),
    "angle": ("AddDimension2", True, "deg"),
}


_DIM_INPUT_TOGGLE = 10  # swUserPreferenceToggle_e.swInputDimValOnCreate


_ARC_END_INDEX: dict[str, int] = {
    "1": 1, "first": 1, "start": 1, "起点": 1,
    "2": 2, "second": 2, "end": 2, "终点": 2,
}


_ARC_END_CONDITION_CODES: dict[str, int] = {
    "none": 0, "0": 0, "无": 0,
    "center": 1, "1": 1, "圆心": 1,
    "min": 2, "2": 2, "最小": 2,
    "max": 3, "3": 3, "最大": 3,
}


def _parse_arc_end_condition(raw, where: str) -> dict[str, Any] | None:
    """解析 dimensions[i].arc_end_condition。

    规范写法：{"index": 1, "condition": "min"}（index 1=起点端/2=终点端；
    condition 取 none/center/min/max 或 0..3）。也认 {start:...}/{end:...} 单端写法。
    """
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        raw = {"index": raw[0], "condition": raw[1]}
    if not isinstance(raw, dict):
        raise SwError(
            f"BAD_REQUEST：{where} 要是对象，如 {{\"index\":1,\"condition\":\"min\"}}"
        )
    # {start:"min"} / {end:"center"} 单端写法
    if "condition" not in raw and ("start" in raw or "end" in raw):
        keys = [k for k in ("start", "end") if k in raw]
        if len(keys) != 1:
            raise SwError(f"BAD_REQUEST：{where} 不能同时给 start 和 end")
        key = keys[0]
        raw = {"index": key, "condition": raw[key]}
    if "index" not in raw or ("condition" not in raw and "value" not in raw):
        raise SwError(
            f"BAD_REQUEST：{where} 需要 index(1=起点端/2=终点端) 和 condition"
            "（none/center/min/max 或 0..3）"
        )
    idx_raw = str(raw.get("index")).strip().lower()
    try:
        index = _ARC_END_INDEX[idx_raw]
    except KeyError:
        raise SwError(
            f"BAD_REQUEST：{where}.index={raw.get('index')!r} 不合法，只认 1/2 或 start/end"
        )
    cond_raw = raw.get("condition", raw.get("value"))
    if isinstance(cond_raw, bool):
        raise SwError(f"BAD_REQUEST：{where}.condition 不支持布尔值")
    cond_key = str(cond_raw).strip().lower()
    if cond_key not in _ARC_END_CONDITION_CODES:
        raise SwError(
            f"BAD_REQUEST：{where}.condition={cond_raw!r} 不合法，"
            "只认 none/center/min/max 或 0..3"
        )
    code = _ARC_END_CONDITION_CODES[cond_key]
    return {
        "index": index,
        "condition": code,
        "conditionName": SKETCH_ARC_END_CONDITIONS.get(code, str(code)),
    }


def _dim_read_value(dim, unit: str) -> float | None:
    """读尺寸当前值：线性/半径返回 mm，角度返回度。"""
    try:
        v = float(dim.SystemValue)
    except Exception:  # noqa: BLE001
        return None
    if unit == "deg":
        return round(math.degrees(v), 4)
    return round(v / MM, 4)


def _dim_default_text_mm(kind: str, a_pts, b_pts) -> list[float]:
    """没给 text 时按实体包围盒给一个不压图元的标注落点（仅影响显示位置）。"""
    pts = list(a_pts) + list(b_pts or [])
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    cx = (min(xs) + max(xs)) / 2.0
    cy = (min(ys) + max(ys)) / 2.0
    if kind == "horizontal":
        return [round(cx, 3), round(min(ys) - 12.0, 3)]
    if kind == "vertical":
        return [round(max(xs) + 12.0, 3), round(cy, 3)]
    if kind in ("radius", "diameter"):
        return [round(cx + 14.0, 3), round(cy + 14.0, 3)]
    if kind == "angle":
        # 找两线共顶点，沿两射线夹角平分线放标注，决定标锐角还是钝角。
        vertex = None
        for p in a_pts:
            for q in b_pts or []:
                if abs(p[0] - q[0]) < 1e-2 and abs(p[1] - q[1]) < 1e-2:
                    vertex = p
                    break
            if vertex:
                break
        if vertex:
            def _other(pts):
                if abs(pts[0][0] - vertex[0]) < 1e-2 and abs(pts[0][1] - vertex[1]) < 1e-2:
                    return pts[1]
                return pts[0]
            d1 = _other(a_pts)
            d2 = _other(b_pts)
            u1 = (d1[0] - vertex[0], d1[1] - vertex[1])
            u2 = (d2[0] - vertex[0], d2[1] - vertex[1])
            n1 = math.hypot(*u1) or 1.0
            n2 = math.hypot(*u2) or 1.0
            bx = u1[0] / n1 + u2[0] / n2
            by = u1[1] / n1 + u2[1] / n2
            bn = math.hypot(bx, by)
            if bn > 1e-6:
                return [round(vertex[0] + bx / bn * 15.0, 3),
                        round(vertex[1] + by / bn * 15.0, 3)]
    return [round(cx + 10.0, 3), round(cy + 10.0, 3)]


def _apply_sketch_dimensions(doc, entity_segments, dimensions,
                             sm=None, sketch_name: str | None = None) -> dict[str, Any]:
    """在草图编辑态内逐条建驱动尺寸并可选改值。

    与约束一致：非法类型/越界下标在碰 SW 前直接 BAD_REQUEST；单条失败不中断
    整张草图，但在 items 里可见。建尺寸期间临时关闭“创建时输入值”模态框，
    结束（含异常）恢复原偏好。ActiveSketch 丢失时先尝试重进已知草图，
    重进失败直接抛 SKETCH_NOT_ACTIVE。
    """
    if not dimensions:
        return {"requested": 0, "created": 0, "failed": 0, "items": [],
                "editState": None}
    if not isinstance(dimensions, list):
        raise SwError("BAD_REQUEST：dimensions 必须是数组")

    parsed: list[dict[str, Any]] = []
    for i, d in enumerate(dimensions):
        if not isinstance(d, dict):
            raise SwError(f"BAD_REQUEST：dimensions[{i}] 必须是对象")
        kind = str(d.get("type", "")).strip().lower()
        if kind not in DIMENSION_KINDS:
            raise SwError(
                f"BAD_REQUEST：不支持的尺寸类型 {kind!r}；"
                f"可用 {sorted(DIMENSION_KINDS)}"
            )
        method, need_b, unit = DIMENSION_KINDS[kind]
        seg_a = _resolve_constraint_segment(entity_segments, d.get("a"),
                                            f"dimensions[{i}].a")
        seg_b = None
        if need_b:
            if d.get("b") is None:
                raise SwError(f"BAD_REQUEST：{kind} 尺寸需要 b（第二个实体）")
            seg_b = _resolve_constraint_segment(entity_segments, d.get("b"),
                                               f"dimensions[{i}].b")
        value = d.get("value", None)
        if value is not None:
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise SwError(f"BAD_REQUEST：dimensions[{i}].value 必须是数字")
        text = d.get("text", None)
        if text is not None:
            if not (isinstance(text, (list, tuple)) and len(text) == 2
                    and all(isinstance(v, (int, float)) for v in text)):
                raise SwError(f"BAD_REQUEST：dimensions[{i}].text 必须是 [x,y]（mm）")
            text = [float(text[0]), float(text[1])]
        aec = _parse_arc_end_condition(
            d.get("arc_end_condition", d.get("arcEndCondition")),
            f"dimensions[{i}].arc_end_condition",
        )
        parsed.append({"i": i, "kind": kind, "method": method, "unit": unit,
                       "seg_a": seg_a, "seg_b": seg_b, "value": value, "text": text,
                       "aec": aec})

    sm = sm or _value(doc, "SketchManager")
    sk, edit_state = _ensure_sketch_editing(
        doc, sm, sketch_name or "", "dimensions", allow_reenter=True)

    # 关“创建尺寸时输入值”模态框。注意偏好开关在 ISldWorks 应用对象上，
    # 不是 IModelDoc2（在 doc 上调会静默失败，2026-12-12 零件62 实测）。
    app = None
    try:
        app = _value(doc, "Application")
    except Exception:  # noqa: BLE001
        app = None
    if app is None:
        try:
            import win32com.client as _w32
            app = _w32.GetActiveObject(PROGID)
        except Exception:  # noqa: BLE001
            app = None
    old_toggle = None
    if app is not None:
        try:
            old_toggle = app.GetUserPreferenceToggle(_DIM_INPUT_TOGGLE)
            app.SetUserPreferenceToggle(_DIM_INPUT_TOGGLE, False)
        except Exception:  # noqa: BLE001
            old_toggle = None

    # 兜底：即便开关没生效，也在标注期间自动确认“修改”模态框，避免 COM 阻塞。
    stop_guard = threading.Event()

    def _modify_guard():
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        WM_COMMAND = 0x0111
        IDOK = 1

        def _enum(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, buf, 64)
            if buf.value == "#32770":
                title = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, title, 256)
                if title.value == "修改":
                    user32.PostMessageW(hwnd, WM_COMMAND, IDOK, 0)
            return True

        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        while not stop_guard.wait(0.2):
            try:
                user32.EnumWindows(proc(_enum), 0)
            except Exception:  # noqa: BLE001
                pass

    guard = threading.Thread(target=_modify_guard, daemon=True)
    guard.start()

    items: list[dict[str, Any]] = []
    created = 0
    failed = 0
    aec_applied = 0
    try:
        for p in parsed:
            i = p["i"]
            kind = p["kind"]
            # 编辑态保护放在 try 外：重进失败必须抛 SKETCH_NOT_ACTIVE，
            # 不能被下面的通用 except 吞成一条普通 failed item。
            sk, cur_state = _ensure_sketch_editing(
                doc, sm, edit_state.get("sketch") or sketch_name or "",
                f"dimensions[{i}]", allow_reenter=True)
            if cur_state.get("recovered"):
                edit_state["recovered"] = True
                edit_state.setdefault("recoveredAt", []).append(i)
            try:
                a_pts = _seg_endpoints_mm(p["seg_a"])
                b_pts = _seg_endpoints_mm(p["seg_b"]) if p["seg_b"] is not None else None
                if p["text"] is not None:
                    tx, ty = p["text"]
                else:
                    tx, ty = _dim_default_text_mm(kind, a_pts, b_pts)

                doc.ClearSelection2(True)
                ok_a = _select_sketch_segment(p["seg_a"], False)
                ok_b = True
                if p["seg_b"] is not None:
                    ok_b = _select_sketch_segment(p["seg_b"], True)
                if not (ok_a and ok_b):
                    failed += 1
                    items.append({"index": i, "type": kind, "status": "select_failed",
                                  "selected": [ok_a, ok_b]})
                    continue

                dd = _value(doc, p["method"], tx * MM, ty * MM, 0.0)
                if dd is None:
                    failed += 1
                    items.append({"index": i, "type": kind, "status": "no_dimension"})
                    continue
                dim = _value(dd, "GetDimension2", 0)
                before = _dim_read_value(dim, p["unit"])
                set_rc = None
                after = before
                if p["value"] is not None and dim is not None:
                    new_value = math.radians(p["value"]) if p["unit"] == "deg" \
                        else p["value"] * MM
                    try:
                        set_rc = int(_value(dim, "SetSystemValue3", new_value, 1, None))
                    except Exception as exc:  # noqa: BLE001
                        set_rc = f"error:{type(exc).__name__}"
                    after = _dim_read_value(dim, p["unit"])
                name = None
                try:
                    name = str(dim.FullName)
                except Exception:  # noqa: BLE001
                    pass
                aec_result = None
                if p["aec"] is not None:
                    want_idx = p["aec"]["index"]
                    want_code = p["aec"]["condition"]
                    aec_result = {
                        "index": want_idx,
                        "requested": p["aec"]["conditionName"],
                        "condition": want_code,
                        "returnCode": None,
                        "readback": None,
                        "readbackNames": None,
                        "ok": False,
                    }
                    if dim is None:
                        aec_result["error"] = "dimension object unavailable"
                    else:
                        try:
                            rc = int(_value(dim, "SetArcEndCondition", want_idx, want_code))
                            aec_result["returnCode"] = rc
                        except Exception as exc:  # noqa: BLE001
                            rc = None
                            aec_result["returnCode"] = f"error:{type(exc).__name__}: {exc}"
                        try:
                            rb = [int(_value(dim, "GetArcEndCondition", 1)),
                                  int(_value(dim, "GetArcEndCondition", 2))]
                            aec_result["readback"] = rb
                            aec_result["readbackNames"] = [
                                SKETCH_ARC_END_CONDITIONS.get(v, str(v)) for v in rb
                            ]
                            aec_result["ok"] = bool(
                                isinstance(rc, int) and rc == 0
                                and rb[want_idx - 1] == want_code
                            )
                        except Exception as exc:  # noqa: BLE001
                            aec_result["readbackError"] = f"{type(exc).__name__}: {exc}"
                            # 回读不了时只能信 SetArcEndCondition 的返回值
                            aec_result["ok"] = bool(isinstance(rc, int) and rc == 0)
                    if aec_result["ok"]:
                        aec_applied += 1
                created += 1
                item = {
                    "index": i, "type": kind, "method": p["method"], "name": name,
                    "status": "created", "unit": p["unit"],
                    "before": before, "requested": p["value"], "after": after,
                    "setValueReturn": set_rc,
                }
                if aec_result is not None:
                    item["arcEndCondition"] = aec_result
                items.append(item)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                items.append({"index": i, "type": kind, "status": "error",
                              "error": f"{type(exc).__name__}: {exc}"})
    finally:
        stop_guard.set()
        if app is not None and old_toggle is not None:
            try:
                app.SetUserPreferenceToggle(_DIM_INPUT_TOGGLE, old_toggle)
            except Exception:  # noqa: BLE001
                pass

    return {"requested": len(parsed), "created": created, "failed": failed,
            "arcEndConditionApplied": aec_applied, "items": items,
            "editState": edit_state}


def _sketch_seg_count(sm) -> int | None:
    """当前草图里的段数（阵列前后对账用）。读不到就回 None。"""
    try:
        sk = _value(sm, "ActiveSketch")
        segs = _value(sk, "GetSketchSegments")
        return len(segs) if segs is not None else 0
    except Exception:  # noqa: BLE001
        return None


def _sketch_pattern(sm, doc, entity_segments, entities, spec: dict[str, Any]) -> dict[str, Any]:
    """草图阵列（ISketchManager.CreateLinear/CircularSketchStepAndRepeat）。

    和特征阵列（feat_pattern）是两回事：这里是**在草图里复制图元**，出草图时
    一个特征、一条轮廓；特征阵列复制的是已经长出来的实体。做波纹管这类"沿轴
    一串相同单元"的件，草图阵列后一次旋转/拉伸就能得到连续无缝的一体件，
    不用靠相邻实体贴合（贴合处会留成多实体）。

    spec:
      type          "linear" | "circular"
      linear:       count_x（默认取 count）、count_y、spacing_x/spacing（mm）、
                    spacing_y（mm）、angle_x/angle_y（度）
      circular:     radius（mm）、angle（度，默认 360）、count、
                    spacing_deg（相邻实例夹角，度；不给就按等分算）、
                    rotate_instances（默认 true）
      seeds         参与复制的 entity 下标列表；不给就用除 centerline 外的全部图元
      skip          要跳过的实例序号（从 1 计），给 [2,3] 会拼成 "2,3"
    单位：SW 草图阵列的间距/半径收**模型单位**（本机 mm），角度收弧度。
    实测签名（tlb 直读）：`CreateLinearSketchStepAndRepeat(
      NumX(I4), NumY(I4), SpacingX(R8), SpacingY(R8), AngleX(R8), AngleY(R8),
      DeleteInstances(BSTR!), XSpacingDim/…(BOOL))`；
    `CreateCircularSketchStepAndRepeat(ArcRadius(R8), ArcAngle(R8), PatternNum(I4),
      PatternSpacing(R8 = **相邻夹角弧度**), PatternRotate(BOOL),
      DeleteInstances(BSTR!), …)`。
    `DeleteInstances` 是字符串不是布尔：传 True/False 会被当成怪字符串，直接给 ""。
    """
    if not isinstance(spec, dict):
        raise SwError("BAD_REQUEST：pattern 必须是对象")
    kind = str(spec.get("type", "linear")).strip().lower()
    if kind in ("linear", "rect", "linearrect", "linear_x"):
        kind = "linear"
    elif kind in ("circular", "polar", "circ", "circle"):
        kind = "circular"
    else:
        raise SwError("BAD_REQUEST：pattern.type 只能是 linear / circular，收到 %r"
                      % spec.get("type"))

    seeds = spec.get("seeds")
    if seeds:
        idx: list[int] = []
        for raw in seeds:
            try:
                idx.append(int(raw))
            except Exception:  # noqa: BLE001
                raise SwError("BAD_REQUEST：pattern.seeds 里只能放 entity 下标整数")
    else:
        idx = []
        for i, raw in enumerate(entities or []):
            t = str((raw or {}).get("type", "")).strip().lower()
            # 中心线不参与阵列：复制出来只多几条轴，还会把旋转轴搞乱
            if t and t != "centerline":
                idx.append(i)
    if not idx:
        raise SwError("BAD_REQUEST：草图阵列没有种子图元（entities 是空的？）")

    _clear_selection(doc)
    picked = 0
    for i in idx:
        if i < 0 or i >= len(entity_segments):
            raise SwError("BAD_REQUEST：pattern.seeds 下标 %d 超出图元范围（共 %d 个）"
                          % (i, len(entity_segments)))
        for seg in entity_segments[i] or []:
            try:
                ok = bool(_value(seg, "Select", True))
            except Exception as exc:  # noqa: BLE001
                raise SwError("SELECT_FAILED：选不中草图段（%s: %s）"
                              % (type(exc).__name__, exc)) from exc
            if ok:
                picked += 1
    if not picked:
        raise SwError("SELECT_FAILED：草图阵列一个段都没选上，SW 会当成空阵列")

    before = _sketch_seg_count(sm)
    # DeleteInstances 是 BSTR（"2,3" 这种要跳过的实例序号），不是布尔
    skip = spec.get("skip") or []
    try:
        delete = ",".join(str(int(x)) for x in skip)
    except (TypeError, ValueError):
        raise SwError("BAD_REQUEST：pattern.skip 只能放实例序号整数")
    if kind == "linear":
        try:
            nx = int(spec.get("count_x", spec.get("count", 2)) or 2)
            ny = int(spec.get("count_y", 1) or 1)
        except (TypeError, ValueError):
            raise SwError("BAD_REQUEST：pattern.count_x / count_y 必须是整数")
        if nx < 1 or ny < 1 or nx * ny < 2:
            raise SwError("BAD_REQUEST：线性数组 count_x*count_y 至少 ＝2")
        sx = float(spec.get("spacing_x", spec.get("spacing", 10.0))) * MM
        sy = float(spec.get("spacing_y", 0.0)) * MM
        ax = math.radians(float(spec.get("angle_x", 0.0) or 0.0))
        ay = math.radians(float(spec.get("angle_y", 0.0) or 0.0))
        res = _value(sm, "CreateLinearSketchStepAndRepeat",
                     nx, ny, sx, sy, ax, ay, delete,
                     False, False, False, False, False)
        info = {"type": "linear", "count_x": nx, "count_y": ny,
                "spacing_x": sx / MM, "spacing_y": sy / MM,
                "angle_x": math.degrees(ax), "angle_y": math.degrees(ay)}
    else:
        angle_deg = float(spec.get("angle", 360.0) or 360.0)
        try:
            num = int(spec.get("count", spec.get("number", 4)) or 4)
        except (TypeError, ValueError):
            raise SwError("BAD_REQUEST：pattern.count 必须是整数")
        if num < 2:
            raise SwError("BAD_REQUEST：圆周数组 count 至少 2")
        cx, cy, cz = _xy(spec.get("center", [0.0, 0.0, 0.0]))
        # 相邻夹角：给了就用，不给按等分算（整圈 angle/count，末个不压在种子上）
        if spec.get("spacing_deg") is not None:
            spacing_deg = float(spec["spacing_deg"])
        elif abs(angle_deg - 360.0) < 1e-6:
            spacing_deg = angle_deg / num
        else:
            spacing_deg = angle_deg / max(num - 1, 1)
        # 不用 CreateCircularSketchStepAndRepeat：实测它的圆弧中心不由选择集决定，
        # 而是落在「种子 + ArcRadius·(+X)」，Ø8 孔在 (25,0) 的件会被绕到 (50,0)，
        # 选不选中心点都一样（2026-12-14 三组消融）。改用 RotateOrCopy3DAboutVector
        # ——绕任意基点/轴复制，位置与解析值完全一致。
        res = _value(sm, "RotateOrCopy3DAboutVector",
                     True, num - 1, False,
                     cx * MM, cy * MM, cz * MM,
                     0.0, 0.0, 1.0,
                     math.radians(spacing_deg))
        info = {"type": "circular", "count": num, "angle": angle_deg,
                "spacing_deg": round(spacing_deg, 4),
                "center": [round(cx, 3), round(cy, 3), round(cz, 3)],
                "api": "RotateOrCopy3DAboutVector"}
    after = _sketch_seg_count(sm)
    info.update({"seeds": picked, "skip": delete,
                 "segmentsBefore": before, "segmentsAfter": after})
    # 段数没涨说明 SW 把阵列吃掉了（种子没选中/间距 0），别让调用方拿着一个
    # 单波草图去旋转。
    if before is not None and after is not None and after <= before:
        raise SwError("SKETCH_PATTERN_FAILED：草图阵列后段数没变化（%s → %s），"
                      "检查 spacing/radius 是否为 0、种子是否被选中" % (before, after))
    return info


def sketch(doc, on: str = "front", entities: list[dict[str, Any]] | None = None,
           constraints: list[dict[str, Any]] | None = None,
           dimensions: list[dict[str, Any]] | None = None,
           pattern: dict[str, Any] | None = None,
           rotate_deg: float | None = None,
           coords: str | None = "auto") -> dict[str, Any]:
    """在基准面上画草图并退出草图（退出后草图是选中态，直接可以拉伸）。

    coords（可选，默认 auto）明确点坐标语义：
      auto   兼容旧行为：2 元点是草图局部 (u,v)，3 元点是模型 [x,y,z] mm；
             自定义基准面上的 3 元点会按基准面方程预检，不在面上直接 POINT_OFF_PLANE；
      local  所有点（2 元或 [u,v,0]）一律当作草图局部坐标，不做模型投影；
      model  所有点按 3 元模型坐标 [x,y,z] mm；标准前/上/右视基准面允许 2 元
             面内模型坐标（front [x,y]、top [x,z]、right [y,z]，缺的轴向自动补 0）。
    回包 coordsMode 给出实际生效语义（auto 混合输入时为 local/model/mixed）。

    constraints 可选，在退出草图前加几何关系（相切/同心/共线等），
    格式见 _apply_sketch_constraints。
    dimensions 可选，在退出草图前加驱动尺寸（半径/直径/长度/水平/竖直/
    距离/角度），格式见 _apply_sketch_dimensions。
    pattern 可选，**草图阵列**（不是特征阵列），在退出草图前复制图元，
    格式见 _sketch_pattern。
    rotate_deg 可选，画完图元后把**当前草图所有实体**绕草图原点旋转这个角度。

    为什么需要 rotate_deg（2026-12-14 实测）：SW 的草图自动推理会把
    **旋转矩形**的两条边拉成水平/竖直（取 60° 键槽矩形时，3.3 mm 的
    宽度被改成 4.33 mm，周长 16.6→18.66，导致 cut 轮廓与预期不符、甚至
    报 COM_NULL）。关 swSketchInference/HV 捕捉这几个系统开关（249/275/95）
    实测无效。可行做法：**先画轴对齐矩形**（推理不会改它，实测 20×10 精确
    得出 4 段 60 mm），再调用 IModelDoc2::SketchModifyRotate 整张草图旋转。
    """
    _require_part(doc, "草图")
    coord_req = _normalize_coords(coords)
    # T30：画前预检（圆弧三点是否可解、方向/扫角、开放轮廓如实报告），
    # 参数级错误在 InsertSketch 之前就拦住，不把 SW 留在草图模式里。
    try:
        spatial_precheck = spatial.precheck_entities(entities or [])
    except spatial.SpatialError as exc:
        raise SwError("%s：%s" % (exc.code, exc.message)) from exc
    if not spatial_precheck["ok"]:
        raise SwError("SPATIAL_PRECHECK_FAILED：%s"
                      % "；".join(spatial_precheck["errors"]))
    # 3D 草图（2026-12-14 起）：on="3d" 走 Insert3DSketch，不选基准面、不投影。
    # 3D 样条（spline3）必须在这里画——二维草图里 CreateSpline3 什么都生不出来。
    is_3d = str(on or "").strip().lower() in ("3d", "3dsketch", "3d_sketch", "three_d")
    coords_counts = None
    coord_effective = "3d"
    plane_frame = None
    if is_3d:
        if coord_req != "auto":
            raise SwError(
                "BAD_REQUEST：on='3d' 的 3D 草图点直接是模型坐标，不支持 coords=%r" % coords)
        plane_name, plane_feat = "3D草图", None
        projected = entities or []
        _clear_selection(doc)
    else:
        plane_name, plane_feat = _pick_plane(doc, on)
        builtin = _plane_keyword(plane_name) is not None
        if not builtin and plane_feat is not None:
            try:
                axes = ref_plane_axes(plane_feat)
                if axes:
                    plane_frame = spatial.frame_from_axes(axes, source="refplane_transform")
            except Exception:  # noqa: BLE001
                plane_frame = None
        # 方向 A：坐标语义/退化校验是纯计算，必须在 InsertSketch 之前跑完——一旦进
        # 草图再抛错，SW 就停在草图模式里，后续所有 op 全废。projected 仍是纯数据，
        # _draw_entities(sm, projected) 用法不变。
        # 自定义基准面（基准面1 这类）拿不到固定投影规则，只能进草图后用
        # ModelToSketchTransform 换算；projected 先留 None 当标记。
        if builtin:
            if coord_req == "local":
                coords_counts = _validate_coords_entities(
                    entities or [], "local", plane_label=plane_name)
                projected = _project_entities(_entities_as_local_2d(entities or []), plane_name)
            elif coord_req == "model":
                model_entities = _lift_model_2d_entities(entities or [], plane_name)
                coords_counts = _validate_coords_entities(
                    model_entities, "model", plane_label=plane_name)
                projected = _project_entities(model_entities, plane_name)
            else:
                coords_counts = _validate_coords_entities(
                    entities or [], "auto", plane_label=plane_name)
                projected = _project_entities(entities or [], plane_name)
            coord_effective = _effective_coords_mode(coord_req, coords_counts or {})
        else:
            # 自定义基准面：local 只收局部点（3 元须 z≈0）；model 只收 3 元模型点；
            # auto 的 3 元模型点也先在基准面上做平面方程预检，错点不进入草图会话。
            coords_counts = _validate_coords_entities(
                entities or [], coord_req, plane_label=plane_name, frame=plane_frame)
            coord_effective = _effective_coords_mode(coord_req, coords_counts or {})
            projected = None
        _clear_selection(doc)
        if not select_plane(doc, plane_name, plane_feat):
            raise SwError(f"COM_ERROR：选不中基准面 {plane_name!r}")
    sm = doc.SketchManager
    # 进/出草图用的是同一对方法：2D 走 InsertSketch，3D 走 Insert3DSketch。
    sketch_io_key = "Insert3DSketch" if is_3d else "InsertSketch"
    try:
        _value(sm, sketch_io_key, True)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：进不了草图（{type(exc).__name__}: {exc}）") from exc
    active = None
    try:
        active = _value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        active = None
    if active is None:
        raise SwError(
            f"COM_ERROR：草图没开始（基准面 {plane_name!r} 可能没选中）。"
            "SW 里如果有未完成的草图或正在等对话框，也会这样"
        )
    try:
        mat16 = _sketch_matrix(sm)
    except Exception:  # noqa: BLE001
        mat16 = None
    active_sketch_name = _sketch_object_name(active)
    if projected is None:
        # 自定义基准面：这一步才拿得到真实变换（垫在 InsertSketch 之后，
        # 失败一律退出草图 + 回滚半成品，别把文档留在草图模式）
        if mat16 is None:
            try:
                _value(sm, sketch_io_key, True)
            except Exception:  # noqa: BLE001
                pass
            raise SwError(
                "SKETCH_TRANSFORM_FAILED：基准面 %r 上读不到草图变换，"
                "模型坐标无法换算成草图局部坐标；可改用 2 维草图坐标"
                % plane_name)
        try:
            projected = _project_entities_via_transform(entities or [], mat16, coords=coord_req)
        except Exception as exc:  # noqa: BLE001 - T52：非 SwError 也要收尾
            _fail_sketch_stage(doc, sm, sketch_io_key, active_sketch_name,
                               "project_entities", exc)
    try:
        counts, entity_segments = _draw_entities(sm, projected)
    except Exception as exc:  # noqa: BLE001 - T52：非 SwError 也要收尾
        # 半成品草图不要留在树里（用 GetLastFeatureAdded，别读整棵树）
        _fail_sketch_stage(doc, sm, sketch_io_key, active_sketch_name,
                           "draw_entities", exc)
    constraints_result = None
    rotate_result = None
    if rotate_deg:
        # 整张草图绕原点旋转，用于画"轴对齐再转角度"的旋转轮廓（见函数 docstring）
        try:
            # SketchModifyRotate 只转**选中**的图元：不选就只动上一次画完还亮着的那条线，
            # 轮廓会变成一个奇怪的斜梯形（2026-12-14 实测：宽 5 的槽变成 5.19 的歪槽）。
            active_sk = _value(sm, "ActiveSketch")
            for seg in _value(active_sk, "GetSketchSegments") or []:
                try:
                    _value(seg, "Select4", True, None)
                except Exception:  # noqa: BLE001
                    _value(seg, "Select2", True, 0)
            # SketchModifyRotate(CenterX, CenterY, Angle)：只有 3 个参数（2026-12-14 从 sldworks.tlb 查到），
            # 角度是弧度，中心点用草图原点。
            _value(doc, "SketchModifyRotate", 0.0, 0.0,
                   math.radians(float(rotate_deg)))
            _clear_selection(doc)
            rotate_result = float(rotate_deg)
        except Exception as exc:  # noqa: BLE001 - T52：非 SwError 也要收尾
            _fail_sketch_stage(
                doc, sm, sketch_io_key, active_sketch_name, "sketch_rotate", exc,
                message=("SKETCH_ROTATE_FAILED：草图旋转失败（%s: %s）"
                         % (type(exc).__name__, exc)))
    if constraints:
        try:
            constraints_result = _apply_sketch_constraints(
                doc, sm, entity_segments, constraints,
                sketch_name=active_sketch_name or None)
        except Exception as exc:  # noqa: BLE001 - T52：参数/COM 异常都走同一收尾
            # 约束参数非法：退出并回滚半成品草图，与画实体失败同处理
            _fail_sketch_stage(doc, sm, sketch_io_key, active_sketch_name,
                               "constraints", exc)
    dimensions_result = None
    if dimensions:
        try:
            dimensions_result = _apply_sketch_dimensions(
                doc, entity_segments, dimensions,
                sm=sm, sketch_name=active_sketch_name or None)
        except Exception as exc:  # noqa: BLE001 - T52：参数/COM 异常都走同一收尾
            # 尺寸参数非法：退出并回滚半成品草图，与约束失败同处理
            _fail_sketch_stage(doc, sm, sketch_io_key, active_sketch_name,
                               "dimensions", exc)
    pattern_result = None
    if pattern:
        try:
            pattern_result = _sketch_pattern(sm, doc, entity_segments, projected, pattern)
        except Exception as exc:  # noqa: BLE001 - T52：参数/COM 异常都走同一收尾
            # 阵列失败：退出并回滚半成品草图，与约束/尺寸失败同处理
            _fail_sketch_stage(doc, sm, sketch_io_key, active_sketch_name,
                               "pattern", exc)
    _value(sm, sketch_io_key, True)
    # 退出后直接问"最后加的特征是谁"，不再做前后树差集
    # （螺旋线在场时一次 tree_items 实测 40–300 s）
    new_sketch = ""
    sketch_type = ""
    try:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
        if feat is not None:
            sketch_type = str(_value(feat, "GetTypeName2"))
            # 2D 草图是 ProfileFeature；3D 草图是 3DSketch（2026-12-14 实测），
            # 所以按"类型名里带 Sketch/Profile"认，别只认 ProfileFeature。
            if sketch_type == "ProfileFeature" or "Sketch" in sketch_type or "Profile" in sketch_type:
                new_sketch = str(_value(feat, "Name"))
    except Exception:  # noqa: BLE001
        new_sketch = ""
    if not new_sketch:
        raise SwError(
            "COM_ERROR：草图退出后没拿到新草图特征（最后特征类型 %r）" % (sketch_type or "未知"))
    result = {
        "op": "sketch",
        "on": plane_name,
        "name": new_sketch,
        "entities": counts,
        "segments": sum(counts.values()),
        "constraints": constraints_result,
        "dimensions": dimensions_result,
        "pattern": pattern_result,
        "rotateDeg": rotate_result,
        "spatialPrecheck": spatial_precheck,
        "coordsMode": coord_effective,
        "coordsRequested": coord_req,
        "coordsPointCounts": coords_counts,
    }
    if mat16:
        # transform 是草图坐标系（16 double，m 单位）——螺旋线靠它算起点，
        # originMm 是同一个原点换算成 mm，给人看。
        result["transform"] = mat16
        try:
            # T30：`ModelToSketchTransform` 是模型→草图矩阵（前 9 数按列主序存 A）；
            # 草图局部轴在模型里是 Aᵀ 的行，原点 -Aᵀ·t。必须用专用转换，
            # 不能再走按行主序读 u/v/n 的 frame_from_transform，否则旋转/斜置
            # 基准面的 spatialFrame 会相对 axes 转置（v3 基准面2 实机）。
            result["spatialFrame"] = spatial.frame_from_model_to_sketch(
                mat16, source="sketch_active_transform")
        except spatial.SpatialError as exc:
            result["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
        try:
            o, pu, pv, pn = _sketch_to_model(
                mat16, [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
            result["originMm"] = [round(v, 6) for v in o]
            # 2026-12-23：把草图局部轴显式翻成模型坐标（mm），每条轴是单位方向。
            # 偏移基准面（尤其 top/right）的局部 u/v 常与标准面反向，2D entities
            # 按 (u,v) 直接落进草图，调用方拿这个字段就不必靠拉伸后包围盒猜方向。
            result["axes"] = {
                "origin_mm": [round(v, 6) for v in o],
                "u": [round(pu[i] - o[i], 6) for i in range(3)],
                "v": [round(pv[i] - o[i], 6) for i in range(3)],
                "n": [round(pn[i] - o[i], 6) for i in range(3)],
                "convention": "sketch local (a,b) -> model = origin_mm + a*u + b*v",
                "input2d": ("model_plane_xy（front: x,y / top: x,z / right: y,z）"
                            if not is_3d and _plane_keyword(plane_name) is not None
                            else "sketch_local_uv（自定义/偏移基准面按草图局部 u,v 直落）"),
            }
        except Exception:  # noqa: BLE001
            pass
    return result


def _sketch_matrix(sm):
    """读活动草图的 ModelToSketchTransform（16 double，行主序，行向量约定）。"""
    active = None
    try:
        active = _value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        active = None
    if active is None:
        raise SwError("COM_ERROR：草图没开始（面可能没选中）")
    try:
        mat = _value(active, "ModelToSketchTransform")
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：拿不到 ModelToSketchTransform（{exc}）") from exc
    data = list(_value(mat, "ArrayData") or [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])
    if len(data) != 16:
        raise SwError(f"COM_ERROR：ModelToSketchTransform.ArrayData 长度 {len(data)} ≠ 16")
    return data


def _model_to_sketch_local(mat16, pts_mm):
    """模型空间 mm 点 → 草图局部 mm 点。

    矩阵本身用米、点用 mm，所以平移先 `/MM` 换成 mm 再算；行向量约定：
    sketch = model × R + t。**布局按 `_sketch_to_model` 的实测结论**：[0..8] 是
    3×3 旋转（行主序）、[9..11] 是平移。早先按 4 列切（`mat16[i*4:i*4+4]`）读到的是
    错行、平移被当成 1 米；另有 `x/MM` 把 mm 放大 1000 倍的老毛病，靠结尾 `*MM`
    勉强抵消、但让平移彻底失效（纯旋转面看着对，一换面就错位）。2026-12-10 一起改正。
    """
    r = [mat16[0:3], mat16[3:6], mat16[6:9]]
    t = [mat16[9] / MM, mat16[10] / MM, mat16[11] / MM]
    out = []
    for raw in pts_mm:
        x, y, z = [float(v) for v in raw] + [0.0] * (3 - len(raw))
        out.append([x * r[0][j] + y * r[1][j] + z * r[2][j] + t[j]
                    for j in range(3)])
    return out


def _face_center_frame(center_mm, normal):
    """面的平面方程参考帧（原点=面心，n=面法向；仅用于写前平面预检与回包标注）。"""
    c = [float(v) for v in center_mm[:3]]
    n = [float(v) for v in normal[:3]]
    ln = math.sqrt(sum(v * v for v in n)) or 1.0
    n = [v / ln for v in n]
    helper = [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0]
    # u = helper × n，v = n × u，保证 u × v = n（右手）
    u = [helper[1] * n[2] - helper[2] * n[1],
         helper[2] * n[0] - helper[0] * n[2],
         helper[0] * n[1] - helper[1] * n[0]]
    lu = math.sqrt(sum(v * v for v in u)) or 1.0
    u = [v / lu for v in u]
    v = [n[1] * u[2] - n[2] * u[1],
         n[2] * u[0] - n[0] * u[2],
         n[0] * u[1] - n[1] * u[0]]
    return {"origin_mm": c, "u": u, "v": v, "n": n, "source": "face_center"}


def _coordinate_map(original_entities, projected_entities, mat16, requested, effective):
    """回包用：每个输入点同时给出输入值、草图局部 [u,v,w] 与模型 3D [x,y,z] mm。"""
    out: list[dict[str, Any]] = []
    original_entities = list(original_entities or [])
    projected_entities = list(projected_entities or [])

    def add(idx, field, raw_point, local_point):
        inp = [float(v) for v in raw_point]
        local = [float(v) for v in local_point]
        model = _sketch_to_model(mat16, [[local[0], local[1], 0.0]])[0]
        if requested == "local":
            kind = "local"
        elif requested == "model":
            kind = "model"
        else:
            kind = "local" if len(inp) == 2 else "model"
        out.append({
            "entity": idx,
            "field": field,
            "input_kind": kind,
            "input": inp,
            "sketch_local_mm": [round(local[0], 6), round(local[1], 6), round(local[2], 6)],
            "model_mm": [round(float(v), 6) for v in model],
        })

    for idx, raw in enumerate(original_entities, start=1):
        if not isinstance(raw, dict) or idx - 1 >= len(projected_entities):
            continue
        proj = projected_entities[idx - 1]
        if not isinstance(proj, dict):
            continue
        for field in _COORDS_POINT_FIELDS:
            if isinstance(raw.get(field), (list, tuple)) and isinstance(proj.get(field), (list, tuple)):
                add(idx, field, raw[field], proj[field])
        if isinstance(raw.get("points"), (list, tuple)) and isinstance(proj.get("points"), (list, tuple)):
            for pi, (rp, lp) in enumerate(zip(raw["points"], proj["points"]), start=1):
                if isinstance(rp, (list, tuple)) and isinstance(lp, (list, tuple)):
                    add(idx, "points[%d]" % pi, rp, lp)
    return out


def sketch_on_face(doc, point_mm=None, normal=None, entities=None, constraints=None,
                    dimensions=None, coords=None):
    """在实体面上画草图并退出（2.1 面上草图）。

    流程：找面 → 选中 → InsertSketch(True) → 读 ModelToSketchTransform →
    模型坐标投影成草图局部坐标 → _draw_entities 画 → 加约束 → 退出。

    coords（2026-12-28 T30 切片）：
      auto（默认）  2 元点按草图局部 [u,v]；3 元点按模型 [x,y,z] mm，写前校平面
      local         所有点按草图局部 [u,v] / [u,v,0] 原样落，不做变换
      model         所有点必须是 3 元模型坐标，写前校是否落在该实体面平面
    回包同时给 coords_mode、coordinate_map（每点 input / sketch_local_mm / model_mm）。
    spatialFrame.origin_mm 是实际草图坐标原点（由 ModelToSketchTransform 解出，通常≠面心）；
    面心原点另见 face_center_mm / face_frame.origin_mm（origin_role=face_center）。
    """
    _require_part(doc, "面上草图")
    coord_requested = _normalize_coords(coords)
    # T30：与 sketch 同一套写前预检，参数错误不进入面上草图。
    try:
        spatial_precheck = spatial.precheck_entities(entities or [])
    except spatial.SpatialError as exc:
        raise SwError("%s：%s" % (exc.code, exc.message)) from exc
    if not spatial_precheck["ok"]:
        raise SwError("SPATIAL_PRECHECK_FAILED：%s"
                      % "；".join(spatial_precheck["errors"]))
    found, err = _sketch_face_core(doc, point_mm, normal)
    if found is None:
        raise SwError(err or "NO_FACE")
    face = found["face"]
    face_center = found["center_mm"]
    face_normal = found["normal"]
    plane_frame = _face_center_frame(face_center, face_normal)
    coords_counts = _validate_coords_entities(
        entities or [], coord_requested, plane_label="该实体面", frame=plane_frame)
    _clear_selection(doc)
    picked = False
    try:
        picked = bool(face.Select4(False, VARIANT(pythoncom.VT_DISPATCH, None)))
    except Exception:  # noqa: BLE001
        picked = False
    if not picked:
        try:
            picked = bool(face.Select2(False, 0))
        except Exception:  # noqa: BLE001
            picked = False
    if not picked:
        raise SwError("COM_ERROR：选不中目标面")
    sm = doc.SketchManager
    try:
        _value(sm, "InsertSketch", True)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：进不了面上草图（{type(exc).__name__}: {exc}）") from exc
    active_obj = _value(sm, "ActiveSketch")
    if active_obj is None:
        c = found.get("center_mm") or [0.0, 0.0, 0.0]
        raise SwError(
            "COM_ERROR：面上草图没开始（InsertSketch 未进入草图；选中面中心 "
            "[%.3g, %.3g, %.3g] mm，面可能不是平面，或 SolidWorks 有命令/对话框未结束）"
            % (c[0], c[1], c[2]))
    active_sketch_name = _sketch_object_name(active_obj)
    mat16 = None
    projected = []
    try:
        mat16 = _sketch_matrix(sm)
        projected = _project_entities_via_transform(
            list(entities or []), mat16, coords=coord_requested)
        counts, entity_segments = _draw_entities(sm, projected)
    except Exception as exc:  # noqa: BLE001 - T52：不再盲删最后特征，走守卫
        _fail_sketch_stage(doc, sm, "InsertSketch", active_sketch_name,
                           "sketch_face.draw_entities", exc)
    constraints_result = None
    if constraints:
        try:
            constraints_result = _apply_sketch_constraints(
                doc, sm, entity_segments, constraints,
                sketch_name=active_sketch_name or None)
        except Exception as exc:  # noqa: BLE001 - T52：不再盲删最后特征，走守卫
            _fail_sketch_stage(doc, sm, "InsertSketch", active_sketch_name,
                               "sketch_face.constraints", exc)
    dimensions_result = None
    if dimensions:
        try:
            dimensions_result = _apply_sketch_dimensions(
                doc, entity_segments, dimensions,
                sm=sm, sketch_name=active_sketch_name or None)
        except Exception as exc:  # noqa: BLE001 - T52：不再盲删最后特征，走守卫
            _fail_sketch_stage(doc, sm, "InsertSketch", active_sketch_name,
                               "sketch_face.dimensions", exc)
    _value(sm, "InsertSketch", True)
    # 同 sketch()：退出后直接问最后特征，不做树差集（固态件在场时一次读树 ~200 s）
    new_sketch = ""
    try:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
        if feat is not None and str(_value(feat, "GetTypeName2")) == "ProfileFeature":
            new_sketch = str(_value(feat, "Name"))
    except Exception:  # noqa: BLE001
        new_sketch = ""
    if not new_sketch:
        raise SwError("COM_ERROR：面上草图退出后没拿到新草图特征（最后特征不是草图）")
    coord_effective = _effective_coords_mode(coord_requested, coords_counts)
    out = {
        "op": "sketch_face",
        "face_normal": found["normal"],
        "face_center_mm": found["center_mm"],
        "name": new_sketch,
        "entities": counts,
        "segments": sum(counts.values()),
        "constraints": constraints_result,
        "dimensions": dimensions_result,
        "spatialPrecheck": spatial_precheck,
        "coords_requested": coord_requested,
        "coords_mode": coord_effective,
        "coords_counts": coords_counts,
        "coordinate_map": _coordinate_map(
            entities or [], projected, mat16, coord_requested, coord_effective) if mat16 else [],
        "face_frame": plane_frame,
    }
    if out["face_frame"]:
        out["face_frame"]["origin_role"] = "face_center"
        out["face_frame"]["origin_note"] = "面心（face_center_mm）为原点的参考帧，轴向与草图一致"
    if mat16:
        try:
            frame = spatial.frame_from_model_to_sketch(
                mat16, source="sketch_face_active_transform")
            frame["origin_role"] = "sketch_origin"
            frame["origin_note"] = (
                "实际草图坐标原点（ModelToSketchTransform 的平移量），通常不等于面心；"
                "面心原点见 face_center_mm / face_frame.origin_mm")
            out["spatialFrame"] = frame
            out["sketch_origin_mm"] = frame.get("origin_mm")
            try:
                face_frame = spatial.make_frame(
                    found["center_mm"], frame["u"], frame["v"], frame["n"],
                    source="face_center")
                face_frame["origin_role"] = "face_center"
                face_frame["origin_note"] = "面心（face_center_mm）为原点，u/v/n 取自实际草图坐标系"
                out["face_frame"] = face_frame
            except spatial.SpatialError as exc:
                out["faceFrameError"] = "%s：%s" % (exc.code, exc.message)
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def sketch_outline_precheck(profile) -> dict[str, Any]:
    """读已建草图特征并复用 spatial.precheck_entities 判定轮廓闭合。

    T30：给 extrude/cut 写前阻断用。读取 SolidWorks 原始端点（米→mm，不经过
    sketch_info 的 3 位小数显示舍入），忽略构造线/中心线；整圆或首尾重合的
    样条按闭合图元记，不破坏闭合判定。读取失败由调用方按“预检不可用”降级，
    不冒充已闭合/未闭合。
    """
    sketch = _value(profile, "GetSpecificFeature2")
    segs = list(_value(sketch, "GetSketchSegments") or [])
    pseudo: list[dict[str, Any]] = []
    construction_count = 0
    skipped_count = 0
    closed_primitive_count = 0
    for seg in segs:
        construction = False
        try:
            construction = bool(_value(seg, "ConstructionGeometry"))
        except Exception:  # noqa: BLE001
            construction = False
        if construction:
            construction_count += 1
            continue
        try:
            s, e = _seg_endpoints_mm(seg)
        except Exception:  # noqa: BLE001
            skipped_count += 1
            continue
        if math.hypot(e[0] - s[0], e[1] - s[1]) <= 1e-5:
            closed_primitive_count += 1
            pseudo.append({"type": "circle"})
        else:
            pseudo.append({"type": "line", "from": [s[0], s[1]], "to": [e[0], e[1]]})
    out = spatial.precheck_entities(pseudo)
    out["segmentCount"] = len(segs)
    out["constructionCount"] = construction_count
    out["closedPrimitiveCountFromSketch"] = closed_primitive_count
    out["unreadableSegmentCount"] = skipped_count
    return out


def _seg_endpoints_mm(seg) -> tuple[tuple[float, float], tuple[float, float]]:
    """取草图段两端点（mm）。GetStartPoint/GetEndPoint 返回 tuple 或点对象。"""
    sp = _value(seg, "GetStartPoint")
    ep = _value(seg, "GetEndPoint")

    def conv(p):
        if isinstance(p, (tuple, list)):
            return float(p[0]) / MM, float(p[1]) / MM
        return float(p.X) / MM, float(p.Y) / MM

    return conv(sp), conv(ep)


def _seg_is_horizontal(seg):
    try:
        s, e = _seg_endpoints_mm(seg)
    except Exception:  # noqa: BLE001
        return None
    return abs(e[0] - s[0]) >= abs(e[1] - s[1])
