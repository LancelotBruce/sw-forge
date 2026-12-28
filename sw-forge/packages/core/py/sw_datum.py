"""SolidWorks 基准面、基准轴与参考面创建/选择（sw_com 拆分模块）。"""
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
    SwError,
    _clear_selection,
    _point,
    _require_part,
    _select,
    _sketch_face_core,
    _value,
    empty_dispatch,
    select_by_id2,
)
from sw_read import (
    find_feature,
    part_box_mm,
    rollback,
    tree_items,
)

def _body_center_mm(doc) -> tuple[float, float, float]:
    """实体包围盒中心（毫米）。只用来决定"射线从哪边射入"，不参与精度断言。"""
    try:
        box = part_box_mm(doc) or {}
        lo, hi = box.get("min_mm"), box.get("max_mm")
        if lo and hi:
            return tuple((float(l) + float(h)) / 2.0 for l, h in zip(lo[:3], hi[:3]))
    except Exception:  # noqa: BLE001
        pass
    return (0.0, 0.0, 0.0)


def _local_body_center_mm(doc, pt) -> tuple[float, float, float]:
    """含 pt / 离 pt 最近的实体包围盒中心（毫米）。

    多实体文档里射线起点方向必须按"本件"中心算：用整文档包围盒中心时，
    目标点在另一件眼里位于体内，起点会落进实体内部 → SelectByRay 命中错边或漏选
    （2026-12-21 金样本合验实测：G08 圆角/倒角随其它实体位置漂移 107 mm³）。
    IBody2.GetBodyBox 返回 [xmin,ymin,zmin,xmax,ymax,zmax]，单位米。
    """
    best = None
    try:
        bodies = _value(doc, "GetBodies2", 0, False) or []
    except Exception:  # noqa: BLE001
        bodies = []
    for body in bodies:
        try:
            bb = list(_value(body, "GetBodyBox") or [])
        except Exception:  # noqa: BLE001
            continue
        if len(bb) < 6:
            continue
        lo = [float(x) / MM for x in bb[:3]]
        hi = [float(x) / MM for x in bb[3:6]]
        dsq = sum(max(lo[i] - pt[i], 0.0, pt[i] - hi[i]) ** 2 for i in range(3))
        if best is None or dsq < best[0]:
            best = (dsq, [(lo[i] + hi[i]) / 2.0 for i in range(3)])
    if best is not None:
        return tuple(best[1])
    return _body_center_mm(doc)


def _pick_by_ray(doc, point_mm, type_wanted: int = 1, append: bool = False,
                 offset_mm: float = 5.0, radius_mm: float = 1.0, mark: int = 0) -> bool:
    """从**实体外部**朝 point_mm 打一条拾取射线，选中命中面/边。

    2026-12-10 修（金样本 G09/G10 逼出来的三处错）：
      ① 调用对象错了：`SelectionManager.SelectByRay` 在本机后期绑定下直接
         AttributeError，能工作的是 `doc.Extension.SelectByRay`；
      ② 参数个数错了：Extension 版是 11 参（…, Radius, TypeWanted, Append,
         Mark, Option），旧实现按 13 参调，异常被 `break` 吞成"一条边都没选中"；
      ③ **射线起点不能落在实体内部**：起点在体内时 SW 会返回离它最近的任意
         一条边，实测 4 条射线里第一条命中了对角那条，圆角只倒出 3 条
         （V=31678.097 而不是 31570.796）。改成从包围盒中心的反方向、偏出
         实体 5 mm 再射回来，4 条竖边各中一条。
    TypeWanted: 1=边、2=面。
    """
    pt = [float(v) for v in point_mm][:3] + [0.0] * (3 - len(point_mm[:3]))
    c = _local_body_center_mm(doc, pt)
    vec = [pt[0] - c[0], pt[1] - c[1], pt[2] - c[2]]
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    unit = [v / norm for v in vec]
    if norm < 1e-6:                      # 点就在中心：默认沿 +Z 射回来
        unit = [0.0, 0.0, 1.0]
    origin = [pt[i] + unit[i] * float(offset_mm) for i in range(3)]
    try:
        return bool(doc.Extension.SelectByRay(
            origin[0] * MM, origin[1] * MM, origin[2] * MM,
            -unit[0], -unit[1], -unit[2],
            float(radius_mm) * MM, int(type_wanted), bool(append), int(mark), 0))
    except Exception:  # noqa: BLE001
        return False


def _picked_objects(doc) -> list:
    """当前选择集里的对象（1-based 索引，第二个参数 -1 = 所有类型）。"""
    out = []
    try:
        n = int(_value(doc.SelectionManager, "GetSelectedObjectCount2", -1))
    except Exception:  # noqa: BLE001
        return out
    for i in range(1, n + 1):
        try:
            obj = _value(doc.SelectionManager, "GetSelectedObject6", i, -1)
        except Exception:  # noqa: BLE001
            obj = None
        if obj is not None:
            out.append(obj)
    return out


def base_planes(doc) -> list[tuple[str, Any]]:
    return [(name, feat) for name, kind, feat in tree_items(doc) if kind == "RefPlane"]


def base_plane_feats(doc, limit: int = 3) -> list[tuple[str, Any]]:
    """只走**顶层**链、凑够 limit 个基准面就停的 base_planes。

    `tree_items` 会把整棵树（含「实体」「曲面实体」文件夹的子特征）读一遍，
    螺旋线在场时一次实测 40–300 s；而三个标准基准面就挂在树的最前面，
    读几个节点就够。2026-12-10 建螺旋线后再开草图就卡在这里。
    """
    out: list[tuple[str, Any]] = []
    try:
        feat = _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        feat = None
    guard = 0
    while feat is not None and len(out) < limit and guard < 64:
        guard += 1
        try:
            kind = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            kind = ""
        if kind == "RefPlane":
            try:
                out.append((str(_value(feat, "Name")), feat))
            except Exception:  # noqa: BLE001
                pass
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def plane_mode(name: str) -> str:
    """把任何语言的基准面名归一成 front/top/right。

    必须按"名字里包含"来判：_pick_plane 返回的是树里的真实名（中文模板下是
    「上视基准面」），不是 short key。早先 _project_entities 只认 top/上视，
    拿到「上视基准面」就落到 front 分支，矩形被压成一条线（y 全 0），
    草图没有封闭轮廓 → 拉伸静默返回 None。这是 0.3.0 考题第一个 FAIL 的根因。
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
    return "front"


def _pick_plane(doc, on: str):
    """on: front/top/right（任何语言的模板都认）或基准面自己的名字。

    返回 (名字, 特征对象)。**名字走不通时不读树**：直接返回特征对象 None，
    由 `select_plane` 用 SelectByID2 按名字选（螺旋线在场时读树 100 s+）。
    """
    key = (on or "front").strip().lower()
    by_key = {"front": 0, "top": 1, "right": 2, "前视": 0, "上视": 1, "右视": 2}
    if key in by_key:
        planes = base_plane_feats(doc, limit=3)
        if not planes:
            raise SwError("COM_NULL：这个零件里没有基准面")
        idx = by_key[key]
        if idx >= len(planes):
            raise SwError(f"COM_NULL：找不到第 {idx + 1} 个基准面")
        return planes[idx]
    return (str(on).strip(), None)


def insert_axis(doc, refs=None) -> dict[str, Any]:
    """两个基准面求交生成基准轴，供 `ref_plane_angle` 绕轴转面用。

    为什么要有这条：`ref_plane_angle` 要求传 `axis`（基准轴名），
    但新建零件里一根轴都没有，`SelectByID2('基准轴1','AXIS')` 直接 SELECT_FAILED。
    而"任意角度下刀"又只有绕轴转面这一条稳路（曲线垂直面上建出来的是
    **3D 草图**，不能当拉伸/切除轮廓用——`FeatureCut4` 直接 COM_NULL），
    所以必须先能把轴建出来。默认 上视 × 右视，得到沿 +Z 的 基准轴1。
    """
    _require_part(doc, "基准轴")
    refs = list(refs or ["top", "right"])
    if len(refs) != 2:
        raise SwError("BAD_REQUEST：基准轴需要两个基准面，例如 [\"top\", \"right\"]")
    _clear_selection(doc)
    n0, f0 = _pick_plane(doc, refs[0])
    if not select_plane(doc, n0, f0):
        raise SwError(f"COM_ERROR：选不中基准面 {n0!r}")
    n1, f1 = _pick_plane(doc, refs[1])
    second = False
    if f1 is not None:
        try:
            second = bool(f1.Select2(True, 1))
        except Exception:  # noqa: BLE001
            second = False
    if not second:
        second = select_by_id2(doc, n1, "PLANE", True, mark=1)
    if not second:
        _clear_selection(doc)
        raise SwError(f"COM_ERROR：选不中第二个基准面 {n1!r}")
    axis = doc.InsertAxis2(True)
    _clear_selection(doc)
    if not axis:
        raise SwError("COM_NULL：InsertAxis2 没生成基准轴（两面是否平行/重合？）")
    # 2026-12-15 修：InsertAxis2 只回 bool，但名字**不能写死** "基准轴1"——
    # 第二根轴 SW 实际命名 "基准轴2"，写死会让调用方的 plane(axis=...) 绕错轴。
    # 实测代价（#5 镂空球径向钻孔）：第二带的旋转面转成了绕 Y 轴的水平面，
    # 偏移出的切平面不与球面相交，FeatureCut4 四次全 COM_NULL。
    axis_name = ""
    try:
        last = _value(doc.Extension, "GetLastFeatureAdded")
        if last is not None:
            nm = str(_value(last, "Name") or "")
            if nm.startswith("基准轴"):
                axis_name = nm
    except Exception:  # noqa: BLE001
        axis_name = ""
    if not axis_name:
        try:
            for nm2, kind2, _f2 in tree_items(doc):
                if str(kind2) == "RefAxis" or str(nm2).startswith("基准轴"):
                    axis_name = str(nm2)
        except Exception:  # noqa: BLE001
            axis_name = ""
    return {"ok": True, "name": axis_name or "基准轴1", "refs": [n0, n1],
            "nameVerified": bool(axis_name)}


def select_plane(doc, name: str, feat=None) -> bool:
    """选中基准面：有特征对象就先 Select2，失败再退回按名字 SelectByID2。

    本机偶发窗口/命令状态让 RefPlane.Select2 回 False（同一时刻
    SelectByID2(name,"PLANE") 正常）；仅试特征对象会误报选不中基准面，
    所以保留名字兜底。
    """
    if feat is not None:
        if _select(feat):
            return True
    return select_by_id2(doc, name, "PLANE", False)


def plane_axes_match(a, b, tol_mm: float = 0.05, tol_dot: float = 1e-5) -> bool:
    """两张基准面坐标系是否重合（原点距离 ≤ tol_mm 且 u/v/n 同向，夹角余弦 ≥ 1-tol_dot）。"""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    oa, ob = a.get("origin_mm"), b.get("origin_mm")
    if not (isinstance(oa, (list, tuple)) and isinstance(ob, (list, tuple))):
        return False
    if len(oa) < 3 or len(ob) < 3:
        return False
    try:
        dist = math.sqrt(sum((float(oa[i]) - float(ob[i])) ** 2 for i in range(3)))
    except (TypeError, ValueError):
        return False
    if dist > tol_mm:
        return False
    for key in ("u", "v", "n"):
        va, vb = a.get(key), b.get(key)
        if not (isinstance(va, (list, tuple)) and isinstance(vb, (list, tuple))):
            return False
        if len(va) < 3 or len(vb) < 3:
            return False
        try:
            aa = [float(va[i]) for i in range(3)]
            bb = [float(vb[i]) for i in range(3)]
        except (TypeError, ValueError):
            return False
        na = math.sqrt(sum(x * x for x in aa))
        nb = math.sqrt(sum(x * x for x in bb))
        if na <= 0.0 or nb <= 0.0:
            return False
        cos = sum(aa[i] * bb[i] for i in range(3)) / (na * nb)
        if cos < 1.0 - tol_dot:
            return False
    return True


def _top_level_plane_axes(doc):
    """只走顶层链收集 (名字, axes)；找重复面够用，不做递归树遍历。"""
    out = []
    try:
        feat = _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        feat = None
    guard = 0
    while feat is not None and guard < 500:
        guard += 1
        try:
            kind = str(_value(feat, "GetTypeName2") or "")
        except Exception:  # noqa: BLE001
            kind = ""
        if kind == "RefPlane":
            try:
                nm = str(_value(feat, "Name") or "")
            except Exception:  # noqa: BLE001
                nm = ""
            ax = ref_plane_axes(feat) if nm else None
            if nm and ax:
                out.append((nm, ax))
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def reuse_coplanar_plane(doc, result):
    """新建基准面若与已有面坐标系重合，则回滚新面并复用已有面。

    解决"同一 z/x/y 面反复新建基准面"导致特征树变长；返回结果保留原请求字段，
    加 reused=True / reusedExisting=<已有面名> / rolledBack=<刚建又被删的面名>。
    只在确认新面已真正删除时才报告复用，否则保留新面并给 reuseWarning。
    """
    if not isinstance(result, dict):
        return result
    name = str(result.get("name") or "")
    new = result.get("newFeatures")
    axes = result.get("axes")
    if (not name or not isinstance(new, list) or len(new) != 1
            or new[0] != name or not isinstance(axes, dict)):
        return result
    existing = None
    existing_axes = None
    for nm, ax in _top_level_plane_axes(doc):
        if nm == name:
            continue
        if plane_axes_match(ax, axes):
            existing, existing_axes = nm, ax
            break
    if not existing:
        return result
    removed = rollback(doc, [name])
    if name not in removed:
        out = dict(result)
        out["reuseWarning"] = (
            f"发现已有重合基准面 {existing!r}，但回滚新面 {name!r} 未确认删除，保留新面")
        return out
    out = dict(result)
    out.update({
        "name": existing,
        "type": "RefPlane",
        "newFeatures": [],
        "rolledBack": name,
        "reused": True,
        "reusedExisting": existing,
        "reuseReason": "与已有基准面坐标系重合（原点距离≤0.05mm，u/v/n 同向），未重复新建",
        "axes": existing_axes,
        "requested": {
            "base": result.get("base"),
            "distanceMm": result.get("distanceMm"),
        },
    })
    try:
        out["spatialFrame"] = spatial.frame_from_axes(existing_axes, source="refplane_transform")
    except spatial.SpatialError as exc:
        out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def ref_plane(doc, on: str = "front", distance_mm: float = 50.0, flip: bool = False) -> dict[str, Any]:
    """在标准基准面上偏移出一个平行新基准面。

    `on` 认 front/top/right 或已存在基准面的名字（`_pick_plane` 同一套）。
    偏移量单位 mm，`flip=true` 取反方向。

    纪律：任何需要"新特征叫什么"的地方都走 `GetLastFeatureAdded`，别再读整棵树。
    `feature_names` 一次 40–300 s（螺旋线或在场实体时更久），会把 COM 调用饿死；
    2026-12-10 已把 ref_plane/sketch/sketch_on_face/extrude/revolve/loft/hole/build
    里的前后差集全部摘掉。
    约束常量 8 = swRefPlaneReferenceConstraint_Distance，距离单位是米。

    约束常量表（2026-12-10 从 `swconst.tlb` 直接 dump 出来的，别再猜）：
      1 Parallel / 2 Perpendicular / 4 Coincident / 8 Distance / 16 Angle
      32 Tangent / 64 Project / 128 MidPlane
      256 Flip / 512 OriginOnCurve / 1024 ProjectToNearest / 2048 ...
    **每多一个引用，SelectByID2 的 mark 必须跟着变 0/1/2**——所以这里单引用
    用 mark 0 就够；两个引用见 `plane_on_curve`。
    """
    _require_part(doc, "基准面")
    plane_name, plane_feat = _pick_plane(doc, on)
    _clear_selection(doc)
    if not select_plane(doc, plane_name, plane_feat):
        raise SwError(f"COM_ERROR：选不中基准面 {plane_name!r}")
    dist = float(distance_mm) * MM
    if flip:
        dist = -dist
    if abs(dist) < 1e-12:
        raise SwError("BAD_REQUEST：偏移距离不能为 0")
    feat = _value(doc.FeatureManager, "InsertRefPlane", 8, dist, 0, 0.0, 0, 0.0)
    if feat is None:
        raise SwError(
            "REF_PLANE_FAILED：SolidWorks 没建出偏移基准面。"
            "检查基准面是否真被选中、距离是否非 0"
        )
    name = str(_value(feat, "Name"))
    kind = ""
    try:
        kind = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind != "RefPlane":
        rollback(doc, [name])
        raise SwError(f"REF_PLANE_FAILED：建出来的不是基准面（{name} 类型 {kind}）")
    out = {
        "op": "plane",
        "base": plane_name,
        "name": name,
        "type": kind,
        "distanceMm": float(distance_mm) * (-1 if flip else 1),
        "newFeatures": [name],
    }
    axes = ref_plane_axes(feat)
    if axes:
        base_axes = ref_plane_axes(plane_feat) if plane_feat is not None else None
        issue = plane_offset_problem(base_axes, axes, float(distance_mm))
        if issue:
            rollback(doc, [name])
            _clear_selection(doc)
            err = SwError(
                f"REF_PLANE_OFFSET_MISMATCH：{name!r} 沿 {plane_name!r} 法向的实测偏移 "
                f"{issue['actualAbsMm']}mm 与请求 {issue['expectedAbsMm']}mm 不符"
                f"（偏差 {issue['deltaMm']}mm），已回滚删除该基准面；"
                "请改用 plane(parallel_to=..., through_mm=...) 或核对 flip/方向"
            )
            err.data = {
                "op": "plane",
                "base": plane_name,
                "rolledBack": name,
                **issue,
            }
            raise err
        out["axes"] = axes
    if axes:
        try:
            out["spatialFrame"] = spatial.frame_from_axes(axes, source="refplane_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def plane_offset_problem(base_axes: dict | None, new_axes: dict | None,
                         distance_mm: float, tol_mm: float = 0.05) -> dict | None:
    """校验新建偏移基准面原点沿基面法向的实际位移是否等于请求距离。

    现场（壳体_v2）：plane(on=..., distance_mm=40, flip=true) 回包 origin 仍是 0，
    即 SW 没按请求偏移，但以前照样返回成功。返回 None 表示通过/缺坐标无法判定；
    返回 dict 表示明确不符，由调用方 rollback 并报 REF_PLANE_OFFSET_MISMATCH。
    """
    if not base_axes or not new_axes:
        return None
    try:
        o0 = [float(v) for v in base_axes["origin_mm"]]
        o1 = [float(v) for v in new_axes["origin_mm"]]
        n = [float(v) for v in base_axes["n"]]
    except (KeyError, TypeError, ValueError):
        return None
    if len(o0) < 3 or len(o1) < 3 or len(n) < 3:
        return None
    norm = math.sqrt(sum(v * v for v in n))
    if norm < 1e-9:
        return None
    n = [v / norm for v in n]
    signed = sum((o1[i] - o0[i]) * n[i] for i in range(3))
    want = abs(float(distance_mm))
    actual_abs = abs(signed)
    delta = abs(actual_abs - want)
    if delta <= max(tol_mm, want * 1e-3):
        return None
    return {
        "expectedAbsMm": round(want, 4),
        "actualAbsMm": round(actual_abs, 4),
        "actualSignedMm": round(signed, 4),
        "deltaMm": round(delta, 4),
        "baseOriginMm": [round(v, 4) for v in o0],
        "newOriginMm": [round(v, 4) for v in o1],
        "baseNormal": [round(v, 6) for v in n],
        "baseAxesDegenerate": False,
    }


def ref_plane_axes(feat) -> dict[str, list[float]] | None:
    """读自定义基准面自身的坐标系（`RefPlane.Transform.ArrayData`）。

    2026-12-14 从 `基准面3`（上视绕基准轴1 转 30°）dump 出的真值：
      [0,0,-1,  -0.866,0.5,0,  0.5,0.866,0,  0,0,0,  1,0,0,0]
    前 12 个数是**列主序 3×3**的三列：u、v、n（模型坐标，互相正交），
    实测 u=(0,0,-1)、v=(-0.866,0.5,0)、n=(0.5,0.866,0)——法向就是第三列，
    与"上视绕 Z 转 30° 得到 60° 方向法向"的几何预期一致。
    读不到返回 None，调用方自己决定是否硬失败。
    """
    try:
        obj = feat.GetSpecificFeature2
        mat = obj.Transform
        data = [float(v) for v in mat.ArrayData]
    except Exception:  # noqa: BLE001
        return None
    if len(data) < 12:
        return None
    return {
        "u": [round(data[0], 6), round(data[1], 6), round(data[2], 6)],
        "v": [round(data[3], 6), round(data[4], 6), round(data[5], 6)],
        "n": [round(data[6], 6), round(data[7], 6), round(data[8], 6)],
        "origin_mm": [round(data[9] / MM, 4), round(data[10] / MM, 4), round(data[11] / MM, 4)]
        if len(data) >= 12 else None,
    }


_REF_PLANE_CONSTRAINTS = {
    "parallel": 1,
    "perpendicular": 2,
    "coincident": 4,
    "distance": 8,
    "angle": 16,
    "tangent": 32,
    "project": 64,
    "midplane": 128,
    "mid": 128,
}


def _select_face_at(doc, point_mm, append: bool = False, mark: int = 0) -> bool:
    """按模型坐标点选实体面（`SelectByID2` 的 FACE 通道，可设 mark）。

    `SelectByID2("", "FACE", x, y, z, append, mark, callout, 0)` 三个坐标单位是**米**，
    点取面中心（`_sketch_face_core` 给的 `center_mm`）最稳；点落在面外会选到空。
    """
    try:
        return bool(doc.Extension.SelectByID2(
            "", "FACE",
            float(point_mm[0]) * MM, float(point_mm[1]) * MM, float(point_mm[2]) * MM,
            bool(append), int(mark), empty_dispatch(), 0))
    except Exception:  # noqa: BLE001
        return False


_FACE_VIEW_BY_NORMAL = (
    ((0.0, 1.0, 0.0), "*上视"), ((0.0, -1.0, 0.0), "*下视"),
    ((0.0, 0.0, 1.0), "*前视"), ((0.0, 0.0, -1.0), "*后视"),
    ((1.0, 0.0, 0.0), "*右视"), ((-1.0, 0.0, 0.0), "*左视"),
)


_FACE_VIEW_ORDER = ("*上视", "*前视", "*右视", "*下视", "*后视", "*左视")


def face_view_candidates(normal_mm=None) -> list[str]:
    """能看见法向为 normal_mm 的面的标准视图，最正的排前面；没给法向则按默认顺序。"""
    if not normal_mm:
        return list(_FACE_VIEW_ORDER)
    try:
        n = [float(v) for v in list(normal_mm)[:3]]
    except Exception:  # noqa: BLE001
        return list(_FACE_VIEW_ORDER)
    ln = math.sqrt(sum(v * v for v in n))
    if ln <= 1e-12:
        return list(_FACE_VIEW_ORDER)
    n = [v / ln for v in n]
    scored = []
    for vec, vname in _FACE_VIEW_BY_NORMAL:
        dot = sum(a * b for a, b in zip(n, vec))
        scored.append((-dot, _FACE_VIEW_ORDER.index(vname), vname))
    scored.sort()
    return [vname for _d, _i, vname in scored]


def select_face_with_view_retry(doc, point_mm, normal_mm=None, append: bool = False,
                                mark: int = 1) -> tuple[bool, str | None]:
    """按点选面，背视图失败时自动切到能看见它的标准视图重试。

    返回 (是否选中, 用过的视图名)。第一次就在当前视图选中时视图名为 None（不动视角）。
    成功后不切回原视图（SW 没有便宜可靠的"原名视图"可回读）。
    """
    if _select_face_at(doc, point_mm, append=append, mark=mark):
        return True, None
    for vname in face_view_candidates(normal_mm):
        try:
            _value(doc, "ShowNamedView2", vname, -1)
        except Exception:  # noqa: BLE001
            continue
        try:
            _clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass
        if _select_face_at(doc, point_mm, append=append, mark=mark):
            return True, vname
    return False, None


def ref_plane_multi(doc, refs: list[dict[str, Any]], flip: bool = False) -> dict[str, Any]:
    """按"参考 + 约束"清单建基准面——对应 SW 对话框里的第一/二/三参考。

    **补的是哪两块**（到 2026-12-14 为止桥里一直没有的能力）：
      ① 中点面 `midplane`(128)：两张**互相平行**的参考面之间的正中面
         （`refs:[{on:"front"},{on:"基准面1","constraint":"midplane"}]` 这种写法不对，
          正确是**两个参考都参与**：第一参考给 `midplane`，第二参考 mark=1）；
      ② 平行 `parallel`(1) / 垂直 `perpendicular`(2) / 相切 `tangent`(32)，
         配 `coincident`(4) 或 `distance`(8) 做第二约束。

    refs 每项：
      `on`      平面名（front/top/right 或 `基准面1`…）
      `axis`    基准轴名（走 SelectByID2 的 AXIS）
      `face_point_mm` + `face_normal`  实体面（按点选面，可带法向做核验）
      `constraint`  parallel/perpendicular/coincident/distance/angle/tangent/project/midplane
      `value`       distance 用 mm、angle 用度，其它约束忽略
    最多 3 个参考，mark 依次 0/1/2——**mark 必须错开，全 0 会一律 `None`**。
    """
    _require_part(doc, "基准面")
    if not isinstance(refs, list) or not refs:
        raise SwError("BAD_REQUEST：refs 要给 1–3 个参考")
    if len(refs) > 3:
        raise SwError("BAD_REQUEST：基准面最多 3 个参考")
    _clear_selection(doc)
    cons: list[tuple[int, float]] = []
    picked: list[str] = []
    keys = {"front": 0, "top": 1, "right": 2, "前视": 0, "上视": 1, "右视": 2}
    for i, ref in enumerate(refs):
        if not isinstance(ref, dict):
            raise SwError(f"BAD_REQUEST：第 {i + 1} 个参考不是对象")
        cname = str(ref.get("constraint") or ("distance" if i == 0 else "coincident")).strip().lower()
        if cname not in _REF_PLANE_CONSTRAINTS:
            raise SwError(
                f"BAD_REQUEST：不认识的约束 {cname!r}（可用："
                f"{', '.join(sorted(_REF_PLANE_CONSTRAINTS))}）"
            )
        cval = _REF_PLANE_CONSTRAINTS[cname]
        axis = str(ref.get("axis") or "").strip()
        face_pt = ref.get("face_point_mm") or ref.get("point_mm")
        on = str(ref.get("on") or "").strip()
        if axis:
            ok = select_by_id2(doc, axis, "AXIS", True if i else False, mark=i)
            label = f"基准轴 {axis}"
        elif face_pt:
            ok = _select_face_at(doc, face_pt, append=(i > 0), mark=i)
            label = f"面 @{face_pt}"
        elif on:
            if on.lower() in keys:
                planes = base_plane_feats(doc, limit=3)
                if not planes:
                    raise SwError("COM_NULL：这个零件里没有基准面")
                on = planes[keys[on.lower()]][0]
            ok = select_by_id2(doc, on, "PLANE", True if i else False, mark=i)
            label = f"基准面 {on}"
        else:
            raise SwError(f"BAD_REQUEST：第 {i + 1} 个参考要给 on / axis / face_point_mm 之一")
        if not ok:
            _clear_selection(doc)
            raise SwError(f"COM_ERROR：选不中第 {i + 1} 个参考（{label}）")
        picked.append(label)
        if cval == 8:
            d = float(ref.get("value", 0.0)) * MM
        elif cval == 16:
            d = float(ref.get("value", 0.0)) * (math.pi / 180.0)
        else:
            d = 0.0
        cons.append((cval, d))
    while len(cons) < 3:
        cons.append((0, 0.0))
    feat = _value(doc.FeatureManager, "InsertRefPlane",
                  cons[0][0], cons[0][1], cons[1][0], cons[1][1], cons[2][0], cons[2][1])
    if feat is None:
        _clear_selection(doc)
        raise SwError(
            "REF_PLANE_FAILED：SolidWorks 没建出基准面。已选的参考："
            + "；".join(f"{p} → 约束 {c}" for p, c in zip(picked, [k for k, _ in cons]))
            + "。常见原因：第二参考与第一参考不平行（中点面要求两参考严格平行）、"
              "相切面不是曲面、mark 没按 0/1/2 错开"
        )
    name = str(_value(feat, "Name"))
    try:
        kind = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind != "RefPlane":
        rollback(doc, [name])
        raise SwError(f"REF_PLANE_FAILED：建出来的不是基准面（{name} 类型 {kind}）")
    _clear_selection(doc)
    axes = ref_plane_axes(feat)
    if axes is None:
        try:
            _value(doc, "ForceRebuild3", False)
        except Exception:  # noqa: BLE001
            pass
        axes = ref_plane_axes(feat)
    out = {
        "op": "plane",
        "mode": "multi",
        "refs": [
            {"ref": p, "constraint": _ref_constraint_name(c)}
            for p, c in zip(picked, cons)
        ],
        "name": name,
        "type": kind,
        "axes": axes,
        "newFeatures": [name],
    }
    if axes:
        try:
            out["spatialFrame"] = spatial.frame_from_axes(axes, source="refplane_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def _ref_constraint_name(value: int) -> str:
    for k, v in _REF_PLANE_CONSTRAINTS.items():
        if v == int(value):
            return "midplane" if k == "mid" else k
    return "none" if int(value) == 0 else str(value)


_PLANE_STD_NORMALS = {"front": [0.0, 0.0, 1.0], "top": [0.0, 1.0, 0.0], "right": [1.0, 0.0, 0.0]}


_PLANE_KEYS = {"front": 0, "top": 1, "right": 2, "前视": 0, "上视": 1, "右视": 2}


def _ref_plane_of(doc, ref: dict[str, Any]) -> tuple[list[float], float, str]:
    """把一个参考（标准面/自定义面/实体面）解析成 (法向 n, 常数 c, 名字)。

    基准面按 `x·n = c` 表示：标准面 c=0；自定义面 c = origin·n（`ref_plane_axes` 实读）；
    实体面用 `_sketch_face_core` 找面，c = 面中心·n。
    """
    on = str(ref.get("on") or "").strip()
    face_pt = ref.get("face_point_mm") or ref.get("point_mm")
    if face_pt:
        info, _none = _sketch_face_core(doc, point_mm=face_pt, normal=ref.get("face_normal"))
        face = info["face"]
        n = [float(v) for v in (_value(face, "Normal") or [0.0, 0.0, 1.0])]
        norm = math.sqrt(sum(v * v for v in n)) or 1.0
        n = [v / norm for v in n]
        box = list(_value(face, "GetBox") or [])
        if len(box) < 6:
            raise SwError(f"NO_FACE：读不到面 @{face_pt} 的包围盒")
        center = [(box[i] + box[i + 3]) / 2.0 / MM for i in range(3)]
        c = sum(a * b for a, b in zip(n, center))
        return n, c, f"面 @{face_pt}"
    if on.lower() in _PLANE_KEYS:
        n = list(_PLANE_STD_NORMALS[on.lower()])
        return n, 0.0, f"{on}基准面"
    name, feat = _pick_plane(doc, on)
    if feat is not None:
        axes = ref_plane_axes(feat) or {}
    else:
        feat = find_feature(doc, name)
        axes = ref_plane_axes(feat) if feat is not None else {}
    if not axes or not axes.get("n"):
        raise SwError(f"NO_FACE：读不到基准面 {name!r} 的法向（不是自定义基准面？）")
    n = [float(v) for v in axes["n"]]
    o = axes.get("origin_mm") or [0.0, 0.0, 0.0]
    return n, sum(a * b for a, b in zip(n, o)), name


def _offset_plane_from(doc, ref: dict[str, Any], dist_mm: float, label: str) -> dict[str, Any]:
    """从一个参考（面/基准面）沿其法向偏移 dist_mm 建面——只用最稳的 `8=Distance` 路径。"""
    _clear_selection(doc)
    on = str(ref.get("on") or "").strip()
    axis = str(ref.get("axis") or "").strip()
    face_pt = ref.get("face_point_mm") or ref.get("point_mm")
    if face_pt:
        ok = _select_face_at(doc, face_pt, append=False, mark=0)
    elif axis:
        ok = select_by_id2(doc, axis, "AXIS", False, mark=0)
    elif on.lower() in _PLANE_KEYS:
        planes = base_plane_feats(doc, limit=3)
        ok = bool(planes) and select_by_id2(doc, planes[_PLANE_KEYS[on.lower()]][0], "PLANE", False, mark=0)
    else:
        ok = select_by_id2(doc, on, "PLANE", False, mark=0)
    if not ok:
        _clear_selection(doc)
        raise SwError(f"COM_ERROR：选不中基准参考（{label}）")
    # 负距离不能直接传负数：SW 的 `8=Distance` 只吃正数，反向要 OR 上 `256=OptionFlip`。
    # 实测（2026-12-14）：实体面上 `InsertRefPlane(8, -0.02)` 建出来的面仍贴在该面上，
    # 换成 `8|256` + 0.02 才真的偏移出去。
    cval = 8 if abs(float(dist_mm)) >= 1e-12 and float(dist_mm) >= 0 else 0
    if float(dist_mm) < 0:
        cval = 8 | 256
    if abs(float(dist_mm)) < 1e-12:
        raise SwError("BAD_REQUEST：偏移距离为 0（目标面与参考面重合）")
    feat = _value(doc.FeatureManager, "InsertRefPlane", cval, abs(float(dist_mm)) * MM, 0, 0.0, 0, 0.0)
    if feat is None:
        _clear_selection(doc)
        raise SwError(f"REF_PLANE_FAILED：偏移 {dist_mm:.3f} mm 没建出来（参考 {label}）")
    name = str(_value(feat, "Name"))
    _clear_selection(doc)
    axes = ref_plane_axes(feat)
    if axes is None:
        try:
            _value(doc, "ForceRebuild3", False)
        except Exception:  # noqa: BLE001
            pass
        axes = ref_plane_axes(feat)
    out = {
        "op": "plane",
        "base": label,
        "name": name,
        "distanceMm": round(float(dist_mm), 4),
        "axes": axes,
        "newFeatures": [name],
    }
    if axes:
        try:
            out["spatialFrame"] = spatial.frame_from_axes(axes, source="refplane_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def ref_plane_midplane(doc, ref_a: dict[str, Any], ref_b: dict[str, Any]) -> dict[str, Any]:
    """两张**平行**参考面之间的中面（"两侧对称"的中点位）。

    为什么不用 `InsertRefPlane(128=MidPlane)`：2026-12-14 在 SW2024 上把 128 放在
    第一/第二/第三约束槽、参考放 mark 0/1 与 1/2 全部试过，能建面的那几组结果都
    **退化成与第一参考重合的面**（实测中面 position 0 而不是 15），建不出来的那几组
    直接返回 None。所以中面按几何算：两平面写成 `x·n = c` 后中面就是 `x·n = (c1+c2)/2`，
    再用最稳的 `8=Distance` 从第一参考偏移 (c_mid − c1) 建面。
    要求两张参考法向平行（|n1·n2| ≥ 0.999），否则报 `NOT_PARALLEL`。
    """
    na, ca, la = _ref_plane_of(doc, ref_a)
    nb, cb, lb = _ref_plane_of(doc, ref_b)
    dot = sum(a * b for a, b in zip(na, nb))
    if abs(dot) < 0.999:
        raise SwError(
            f"NOT_PARALLEL：中点面要求两张参考平行，实测 n1={na} · n2={nb} = {dot:.4f}"
        )
    if dot < 0:
        nb = [-v for v in nb]
        cb = -cb
    c_mid = (ca + cb) / 2.0
    out = _offset_plane_from(doc, ref_a, c_mid - ca, la)
    out["mode"] = "midplane"
    out["refs"] = [la, lb]
    out["planeMm"] = {"c1": round(ca, 4), "c2": round(cb, 4), "cMid": round(c_mid, 4)}
    return out


def ref_plane_through(doc, base: dict[str, Any], point_mm, mode: str = "parallel") -> dict[str, Any]:
    """过一点、与参考面**平行/相切**的基准面（都用"法向偏移"算，不依赖 SW 的约束槽）。

    平行 = 过指定点且与 `base` 平行；相切 = 过曲面上一点且与 `base` 平行
    （切平面在点处的法向就等于 `base` 法向，所以两者数学上是同一件事，
    区别只在验收语境：相切要给出曲面上的点、并核验到轴线距离 = R）。
    """
    n, c, label = _ref_plane_of(doc, base)
    p = [float(v) for v in (point_mm or [])]
    if len(p) < 3:
        raise SwError("BAD_REQUEST：point_mm 要给三点 [x,y,z]（mm）")
    c2 = sum(a * b for a, b in zip(n, p))
    out = _offset_plane_from(doc, base, c2 - c, label)
    out["mode"] = "tangent" if mode == "tangent" else "parallel"
    out["through_mm"] = [round(v, 4) for v in p]
    out["offsetMm"] = round(c2 - c, 4)
    return out


def ref_plane_angle(doc, on: str = "上视", axis: str = "", angle_deg: float = 45.0,
                    flip: bool = False) -> dict[str, Any]:
    """绕基准轴转动出一个**角度基准面**（任意方位的草图面）。

    为什么要有这条路：`ref_plane` 只会"平行偏移"（约束 8=Distance，单引用），
    面+轴+角度（16=Angle 配 4=Coincident，两引用）以前根本没有，
    于是"斜槽/斜筋/斜向草图"只能靠旋转草图轮廓去凑——实测那条路不可靠：
    同一份 60° 矩形在空白件转得对，在实体件退化成 1.05°；
    显式世界坐标的 4 条线也会被 SW 改形（5/6.3 的矩形量出 4.596/4.98/5.329/7.093）。
    换成"先转基准面、再在面上画**轴对齐**矩形"就稳了：60° 键槽 5×40 矩形
    量出 5.0/40.0/5.0/40.0，一次切成功。

    约束常量（swconst.tlb 实读）：1 Parallel / 2 Perpendicular / 4 Coincident /
    8 Distance / 16 Angle / 128 MidPlane。两个引用时 **mark 必须错开 0/1**。
    `angle_deg` 是绕轴的角度（度），`flip` 取反向。
    """
    _require_part(doc, "基准面")
    plane_name, plane_feat = _pick_plane(doc, on)
    axis_name = str(axis or "").strip()
    if not axis_name:
        raise SwError("BAD_REQUEST：角度基准面要给 axis（基准轴名，如 基准轴1）")
    ang = float(angle_deg) * (math.pi / 180.0)
    if abs(ang) < 1e-12:
        raise SwError("BAD_REQUEST：角度不能为 0")
    if flip:
        ang = -ang
    _clear_selection(doc)
    if not select_plane(doc, plane_name, plane_feat):
        raise SwError(f"COM_ERROR：选不中基准面 {plane_name!r}")
    if not select_by_id2(doc, axis_name, "AXIS", True, mark=1):
        _clear_selection(doc)
        raise SwError(f"COM_ERROR：选不中基准轴 {axis_name!r}")
    feat = _value(doc.FeatureManager, "InsertRefPlane", 16, ang, 4, 0.0, 0, 0.0)
    if feat is None:
        _clear_selection(doc)
        raise SwError(
            "REF_PLANE_FAILED：SolidWorks 没建出角度基准面。"
            "三个已知条件：①基准面与基准轴都要被选中（mark 0 和 1）；②角度非 0；"
            "③**基准轴必须落在基准面内**——轴垂直于该面时，绕轴转等于面内自转，"
            "SW 直接返回 None（实测：上视+Z轴 90° 成功 → n=(1,0,0)；前视+Z轴 90° 失败）"
        )
    name = str(_value(feat, "Name"))
    try:
        kind = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind != "RefPlane":
        rollback(doc, [name])
        raise SwError(f"REF_PLANE_FAILED：建出来的不是基准面（{name} 类型 {kind}）")
    _clear_selection(doc)
    # 刚建出来的基准面，Transform 有时要等一次重建才可读；读不到就重试一次。
    axes = ref_plane_axes(feat)
    if axes is None:
        try:
            _value(doc, "ForceRebuild3", False)
        except Exception:  # noqa: BLE001
            try:
                doc.EditRebuild3()
            except Exception:  # noqa: BLE001
                pass
        axes = ref_plane_axes(feat)
    out = {
        "op": "plane",
        "mode": "angle",
        "base": plane_name,
        "axis": axis_name,
        "angleDeg": float(angle_deg) * (-1 if flip else 1),
        "name": name,
        "type": kind,
        "axes": axes,
        "newFeatures": [name],
    }
    if axes:
        try:
            out["spatialFrame"] = spatial.frame_from_axes(axes, source="refplane_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def _sketch_to_model(mat16, pts_mm):
    """草图局部 mm 点 → 模型 mm 点。

    ── ArrayData 的真实布局（2026-12-10 连下标 dump 出来的，别再按 4 列切）──
      [0..8]  = 3×3 旋转，**行主序**（r0=d0,d1,d2；r1=d3,d4,d5；r2=d6,d7,d8）
      [9..11] = 平移（米）
      [12..15]= 缩放/尾巴
    上视基准面草图的实测值：旋转 (1,0,0)/(0,0,1)/(0,-1,0)、平移全 0；按 4 列
    切会读到 `(1,0,0,0)`、`(0,1,0,-1)` 这种非正交行，算不了。
    换算：sketch = model × R + t（行向量约定），所以 model = (sketch − t) × R⁻¹。
    """
    r = [mat16[0:3], mat16[3:6], mat16[6:9]]
    t = [mat16[9] / MM, mat16[10] / MM, mat16[11] / MM]
    det = (r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1])
           - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
           + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0]))
    if abs(det) < 1e-12:
        raise SwError("COM_ERROR：草图变换矩阵不可逆")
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
        x, y, z = [float(v) for v in raw] + [0.0] * (3 - len(raw))
        v = (x - t[0], y - t[1], z - t[2])
        out.append([v[0] * inv[0][j] + v[1] * inv[1][j] + v[2] * inv[2][j]
                    for j in range(3)])
    return out


def _sketch_normal(mat16):
    """草图法向在模型空间的单位向量（旋转矩阵第 3 列 = 草图 Z 轴）。"""
    n = (mat16[2], mat16[5], mat16[8])
    ln = math.sqrt(sum(v * v for v in n)) or 1.0
    return tuple(v / ln for v in n)


def plane_on_curve(doc, curve: str = "", point_mm=None, reverse: bool = False) -> dict[str, Any]:
    """过曲线上一点、垂直于该曲线的基准面（弹簧/螺纹的轮廓面）。

    为什么要它：`sweep` 吃曲线时，**轮廓平面不垂直于路径起点，SW 会把轮廓
    正交投影到法平面**，体积按 cosθ 缩水（2026-12-10 实测 V=626.57，理论
    3997.53，比值正好 = cosθ）。有了这张面，Φ3 轮廓扫出来的 V=2248.45，
    理论 2248.61，比值 0.9999。

    ── 破案记录（别重复踩）────────────────────────────────────────────
    1. `InsertRefPlane(2|512, ...)` 单引用（只有曲线）**永远返回 None**，
       把 OptionOriginOnCurve 换到第 2/3 槽位也一样。曲线本身定不了一个面，
       必须再给一个"曲线上的点"。
    2. 真正的坑是 **选择标记**：`SelectByID2` 的 mark 就是引用槽位序号，
       两个引用必须 mark=0 和 mark=1。全部用默认 mark=0 时，SW 认为两个引用
       挤在第 1 槽，直接拒绝（三种约束组合、点/线/螺旋线、3 点定面全 None，
       耗时都是 0.1 s，是这个特征）。mark 改对后一次成功。
    3. 三点定面同理：三个点 mark=0/1/2，`(4,0,4,0,4,0)` 立刻出 `基准面1`。
    4. 点要真在曲线上：这里现开一张 3D 草图放一个点（`EXTSKETCHPOINT`），
       实测可被基准面约束引用。
    5. **那张放点的 3D 草图是强依赖，别删**（2026-12-13 实测 B7）：基准面 →
       轮廓草图 → 扫描是整条下游链，删掉辅助草图会**级联删掉**基准面、轮廓
       草图和扫出来的实体（当时只剩半边，只能重建）。返回体里的
       `helperSketch` 就是它，收尾清场时必须跳过。
    """
    _require_part(doc, "垂直曲线基准面")
    curve = str(curve or "").strip()
    if not curve:
        raise SwError("BAD_REQUEST：plane_on_curve 要给 curve（曲线特征名，如螺旋线）")
    if point_mm is None:
        raise SwError("BAD_REQUEST：要给 point（曲线上的点，mm）—— 曲线自己定不出面")
    px, py, pz = _point(point_mm)  # 米
    sm = doc.SketchManager
    try:
        _value(sm, "Insert3DSketch", True)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：进不了 3D 草图（{type(exc).__name__}: {exc}）") from exc
    try:
        sm.CreatePoint(px, py, pz)
    except Exception as exc:  # noqa: BLE001
        try:
            _value(doc, "InsertSketch2", True)
        except Exception:  # noqa: BLE001
            pass
        raise SwError(f"COM_ERROR：3D 草图画点失败（{exc}）") from exc
    _value(doc, "InsertSketch2", True)  # 退出 3D 草图

    # 记下这张放点的辅助草图名：它是基准面的强依赖，删它会级联删掉
    # 基准面 / 轮廓草图 / 扫描（见 docstring 第 5 条）。
    helper = ""
    try:
        last = doc.Extension.GetLastFeatureAdded
        if last is not None and str(_value(last, "GetTypeName2")) == "3DProfileFeature":
            helper = str(_value(last, "Name"))
    except Exception:  # noqa: BLE001
        helper = ""

    _clear_selection(doc)
    curve_kind = ""
    for kind in ("REFERENCECURVES", "REFCURVE", "SKETCH"):
        if select_by_id2(doc, curve, kind, append=False, mark=0):
            curve_kind = kind
            break
    if not curve_kind:
        raise SwError(f"SELECT_FAILED：选不中曲线 {curve!r}（REFERENCECURVES/REFCURVE/SKETCH 都试过）")
    try:
        point_ok = bool(doc.Extension.SelectByID2(
            "", "EXTSKETCHPOINT", px, py, pz, True, 1, empty_dispatch(), 0))
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"SELECT_FAILED：选不中曲线上的点（{exc}）") from exc
    if not point_ok:
        raise SwError(
            "SELECT_FAILED：选不中 (%.4f, %.4f, %.4f) mm 处的草图点，"
            "确认这个点确实落在曲线上" % (px / MM, py / MM, pz / MM))

    # 2 = Perpendicular，4 = Coincident；引用靠 mark 0/1 对齐这两个槽位
    feat = _value(doc.FeatureManager, "InsertRefPlane", 2, 0.0, 4, 0.0, 0, 0.0)
    if feat is None:
        raise SwError(
            "REF_PLANE_FAILED：垂直基准面没建出来。两个引用必须一个 mark=0"
            "（曲线）一个 mark=1（点），且点要在曲线上"
        )
    name = str(_value(feat, "Name"))
    kind = ""
    try:
        kind = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind != "RefPlane":
        rollback(doc, [name])
        raise SwError(f"REF_PLANE_FAILED：建出来的不是基准面（{name} 类型 {kind}）")
    return {
        "op": "plane",
        "mode": "perpendicular",
        "base": curve,
        "curveKind": curve_kind,
        "name": name,
        "type": kind,
        "helperSketch": helper,
        "pointMm": [round(px / MM, 6), round(py / MM, 6), round(pz / MM, 6)],
        "message": "基准面 %s：过 (%.3f, %.3f, %.3f) mm，垂直于 %s（辅助草图 %s 不可删）"
                   % (name, px / MM, py / MM, pz / MM, curve, helper or "?"),
    }
