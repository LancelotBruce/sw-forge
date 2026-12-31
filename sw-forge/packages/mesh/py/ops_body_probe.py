# -*- coding: utf-8 -*-
"""T60 逆向测量/配合审计工具（Body 清单隔离、射线拟合、轴孔审计、逆向门禁、间隙扫描）。

这一组工具把 2026-12-29 平板支架 STL 实测时的手工脚本沉淀为正式 op：

* body_isolate       只显示指定 Body / 隐藏 / 恢复，供人工隔离观察
* probe_fit / ray_fit SelectByRay + GetTessTriangles 采样，拟合圆/圆弧+平边/平面
* fit_audit          同轴轴-孔配对，算径向间隙、插入量、孔底余量、过盈区域
* reverse_compare    源 Body/网格 与 目标零件 的体积/bbox/关键截面/孔轴特征门禁
* clearance_scan     间隙/干涉报告（区分设计允许过盈与非预期碰撞），支持旋转扫掠

离线可回归部分不连 SolidWorks；只有 body_isolate / probe_fit / ray_fit 需要
活动的 SolidWorks 文档。按 2026-12-29 口径先完成代码/契约/文档/运行副本同步，
清单状态标“待验证”，不宣称实机验收。
"""

from __future__ import annotations

import json
import math
import os

import numpy as np

import body_probe
import mesh_geom as mg
import ref_analysis as ra
import sw_com
from sw_forge_runtime import _abs_path, _need, _sw, _target_doc


_MESH_EXTS = (".stl", ".stla", ".stlb", ".3mf", ".obj", ".ply", ".off", ".glb", ".gltf")


def _r(value, digits=4):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    out = round(v, digits)
    return 0.0 if out == 0 else out


def _rv(vec, digits=4):
    if vec is None:
        return None
    return [_r(x, digits) for x in list(vec)]


def _unit(vec, label="direction"):
    a = np.asarray(vec, dtype=np.float64).reshape(3)
    n = float(np.linalg.norm(a))
    if n <= 1e-12:
        raise sw_com.SwError("BAD_REQUEST：%s 不能为零向量" % label)
    return a / n


def _axis_vec(value, default=(1.0, 0.0, 0.0)):
    if value is None:
        return np.asarray(default, dtype=np.float64)
    if isinstance(value, str):
        low = value.strip().lower()
        table = {
            "x": (1, 0, 0), "+x": (1, 0, 0), "-x": (-1, 0, 0),
            "y": (0, 1, 0), "+y": (0, 1, 0), "-y": (0, -1, 0),
            "z": (0, 0, 1), "+z": (0, 0, 1), "-z": (0, 0, -1),
        }
        if low not in table:
            raise sw_com.SwError("BAD_REQUEST：axis 字符串只能是 x/y/z（可带正负号）")
        return np.asarray(table[low], dtype=np.float64)
    return _unit(value, "axis")


# ---------------------------------------------------------------- body_isolate

def body_isolate(args):
    """只显示/隐藏指定 Body（按索引或名称片段）；action=only/hide/show/all/list。"""
    doc = _target_doc(_sw(args), args)
    action = str(args.get("action") or "only").strip().lower()
    selector = args.get("bodies")
    if selector is None:
        selector = args.get("bodyFilter")
    if selector is None:
        selector = args.get("body")
    if selector is None:
        selector = args.get("select")
    manifest = body_probe.body_manifest(doc)
    if action in ("list", "state", "status"):
        return {
            "ok": True,
            "op": "body_isolate",
            "doc": sw_com.doc_title(doc),
            "action": "list",
            "bodyCount": manifest["bodyCount"],
            "bodies": manifest["bodies"],
            "overlapPairs": manifest["overlapPairs"],
            "summaryHint": manifest["summaryHint"],
        }
    if action not in ("only", "hide", "show", "all"):
        raise sw_com.SwError("BAD_REQUEST：action 只能是 only/hide/show/all/list")
    bodies, _src = body_probe.list_solid_bodies(doc)
    if not bodies:
        raise sw_com.SwError("NO_SOLID_BODY：文档里没有实体 Body")
    changed = 0
    selected_indices = []
    if action == "all":
        for body in bodies:
            if body_probe.hide_body(body, False):
                changed += 1
    else:
        if selector is None or selector == "":
            raise sw_com.SwError("BAD_REQUEST：action=%s 需要 bodies/bodyFilter 指定 Body" % action)
        _man, _selected, selected = body_probe.select_bodies(doc, selector)
        selected_indices = [int(m["index"]) for m in _selected]
        keep = set(selected_indices)
        for i, body in enumerate(bodies):
            if action == "only":
                want = i not in keep
            elif action == "hide":
                want = i in keep
            else:  # show
                want = False if i in keep else None
            if want is None:
                continue
            if body_probe.hide_body(body, want):
                changed += 1
    after = body_probe.body_manifest(doc)
    return {
        "ok": True,
        "op": "body_isolate",
        "doc": sw_com.doc_title(doc),
        "action": action,
        "requested": selector,
        "selectedIndices": selected_indices,
        "changedCount": changed,
        "bodyCount": after["bodyCount"],
        "bodies": after["bodies"],
        "overlapPairs": after["overlapPairs"],
        "summaryHint": after["summaryHint"],
        "note": "body_isolate 会保留显示态直到再次调用（show/all 恢复）；测量类 op 的 bodyFilter 会自动隔离并在结束后恢复。",
    }


# ---------------------------------------------------------------- probe_fit / ray_fit

def _axial_probe(doc, origin, direction, radius_mm):
    hit = body_probe.ray_probe(doc, origin, direction, radius_mm=radius_mm)
    if hit is None:
        return {"hit": False, "direction": _rv(direction, 6)}
    return {
        "hit": True,
        "direction": _rv(direction, 6),
        "hitPointMm": _rv(hit["hitPointMm"]),
        "distanceMm": _r(hit["distanceMm"]),
    }


def _measurement_sanity(res, mode, start_radius_mm):
    """量纲/量级自检：拟合范围超出物理上可能的上限时判失败，不返回离谱尺寸。

    轴测 shaft 模式射线从 startRadiusMm 处向内打，命中点距轴心的径向距离
    不可能超过 startRadiusMm（留 25% 余量）；另外任何 >10m 的拟合范围都按单位
    怀疑处理（SW2025 GetTessTriangles 已改为 mm，旧代码 ×1000 会在这里被拦住）。
    """
    fit = res.get("fit") or {}
    bounds = fit.get("bounds2D") or {}
    vals = []
    for key in ("uMm", "vMm"):
        pair = bounds.get(key) or []
        for v in pair:
            if isinstance(v, (int, float)) and math.isfinite(float(v)):
                vals.append(abs(float(v)))
    max_abs = max(vals) if vals else None
    issues = []
    warnings = []
    limit = None
    if mode == "shaft" and start_radius_mm is not None:
        limit = max(float(start_radius_mm) * 1.25, 1.0)
        if max_abs is not None and max_abs > limit:
            issues.append(
                "shaft 模式拟合边界 |%.3f| mm 超过射线起点半径 %.3f mm 的 1.25 倍；"
                "命中点不可能在起点外侧，疑似单位 ×1000 或测错实体" % (max_abs, float(start_radius_mm))
            )
    if max_abs is not None and max_abs > 10000.0:
        issues.append("拟合边界 |%.1f| mm > 10000 mm（10 m），按单位怀疑拦截" % max_abs)
    circle = fit.get("circle") or {}
    dia = circle.get("diameterMm")
    if isinstance(dia, (int, float)) and (not math.isfinite(float(dia)) or float(dia) > 5000.0 or float(dia) <= 0):
        issues.append("拟合圆直径 %s mm 不在合理区间 (0, 5000] mm" % dia)
    if fit.get("shape") == "plane" and mode == "shaft":
        warnings.append("shaft 模式截面拟合成平面（未命中圆柱轴段，可能起点在空处/切到端面）")
    return {
        "mode": mode,
        "maxAbsBoundMm": _r(max_abs) if max_abs is not None else None,
        "startRadiusMm": _r(start_radius_mm) if start_radius_mm is not None else None,
        "shaftBoundLimitMm": _r(limit) if limit is not None else None,
        "absoluteLimitMm": 10000.0,
        "passed": not issues,
        "issues": issues,
        "warnings": warnings,
    }


def probe_fit(args):
    """射线拟合测量：SelectByRay + GetTessTriangles，量孔径/轴径/削平面/深度并拟合圆与平边。"""
    mode = str(args.get("mode") or "shaft").strip().lower()
    mode_alias = {
        "inside_out": "hole", "outward": "hole", "hole": "hole", "孔": "hole",
        "outside_in": "shaft", "inward": "shaft", "shaft": "shaft", "pin": "shaft", "轴": "shaft",
        "axial": "axial", "depth": "axial", "ray": "ray", "single": "ray",
    }
    if mode not in mode_alias:
        raise sw_com.SwError("BAD_REQUEST：mode 只能是 hole/shaft/axial/ray（可写 inside_out/outside_in/depth）")
    mode = mode_alias[mode]
    doc = _target_doc(_sw(args), args)
    selector = args.get("bodyFilter")
    if selector is None:
        selector = args.get("body")
    if selector is None:
        selector = args.get("bodies")
    if selector is None:
        selector = args.get("bodyIndex")
    if selector is None:
        selector = args.get("body_index")
    axis = _axis_vec(args.get("axis"), (1.0, 0.0, 0.0))
    axis_point_raw = args.get("axisPointMm")
    if axis_point_raw is None:
        axis_point_raw = args.get("axisPoint")
    if axis_point_raw is None:
        axis_point_raw = args.get("centerMm")
    axis_point = None
    if axis_point_raw is not None:
        if len(axis_point_raw) < 3:
            raise sw_com.SwError("BAD_REQUEST：axisPointMm 必须是 [x,y,z]")
        axis_point = np.asarray([float(x) for x in axis_point_raw[:3]], dtype=np.float64)
    if mode in ("hole", "shaft") and axis_point is None:
        raise sw_com.SwError("BAD_REQUEST：probe_fit mode=%s 需要 axisPointMm（轴线上的一个点，mm）" % mode)
    ray_radius = float(args.get("rayRadiusMm", 0.05))
    if mode in ("hole", "shaft"):
        samples = int(args.get("samples", 24))
        if samples < 4 or samples > 360:
            raise sw_com.SwError("BAD_REQUEST：samples 需在 4~360 之间")
        start_radius = float(args.get("startRadiusMm", 10.0))
        flat_tol = float(args.get("flatTolMm", 0.02))
        offsets = args.get("axialOffsets")
        if offsets is None:
            n_st = int(args.get("axialSamples", 1) or 1)
            start_off = float(args.get("axialStartMm", 0.0) or 0.0)
            step = float(args.get("axialStepMm", 1.0) or 1.0)
            offsets = [start_off + step * k for k in range(max(1, n_st))]
        else:
            offsets = [float(x) for x in offsets]
        if selector is None:
            raise sw_com.SwError("BAD_REQUEST：射线拟合必须给 bodyFilter/body 指定隔离 Body，避免命中其它实体")
        res = body_probe.sample_section(
            doc, selector, axis_point, axis, mode=mode, samples=samples,
            start_radius_mm=start_radius, ray_radius_mm=ray_radius,
            axial_offsets=offsets, flat_tol_mm=flat_tol,
        )
        res.update({
            "ok": True,
            "op": "probe_fit",
            "schema": "sw-forge.probe-fit.v1",
            "doc": sw_com.doc_title(doc),
            "bodyFilter": selector,
            "rayRadiusMm": _r(ray_radius, 4),
            "flatTolMm": _r(flat_tol, 4),
        })
        if args.get("includeAxial"):
            ax = []
            with body_probe.isolated_bodies(doc, selector) as iso:
                for sign, label in ((1.0, "+axis"), (-1.0, "-axis")):
                    ax.append(dict({"label": label}, **_axial_probe(doc, axis_point, axis * sign, ray_radius)))
                res["selectedBodyIndices"] = list(iso.get("selectedIndices") or [])
                res["restored"] = bool(iso.get("restored"))
            res["axialRays"] = ax
        sanity = _measurement_sanity(res, mode, start_radius)
        res["sanity"] = sanity
        warnings = list(sanity.get("warnings") or [])
        fit0 = res.get("fit") or {}
        if int(fit0.get("outlierPointCount") or 0) > 0:
            warnings.append(
                "截面有 %d 个离群点（最大凸出 %s mm，可能是防脱筋/凸台）；圆拟合已按多数圆弧点鲁棒拟合，削平边仅统计圆内侧点。"
                % (fit0.get("outlierPointCount"), fit0.get("outlierMaxResidualMm"))
            )
        if int(fit0.get("outlierPointCount") or 0) > 0 and len(fit0.get("flats") or []) == 0:
            warnings.append("局部凸起不是削平边；如需量筋高/筋宽，请换用单射线/多截面采样。")
        res["qualityWarnings"] = warnings
        res["summary"] = _probe_summary(res)
        if not sanity.get("passed"):
            err = sw_com.SwError(
                "MEASUREMENT_SANITY_FAILED：%s 拟合量级异常（拟合范围 %s mm，startRadius=%s mm）。"
                "疑似射线采样单位/起点错误；已阻止返回错误尺寸，请检查 startRadiusMm、bodyFilter 或 CAD 单位。"
                % (mode, sanity.get("maxAbsBoundMm"), sanity.get("startRadiusMm"))
            )
            err.data = {
                "code": "MEASUREMENT_SANITY_FAILED",
                "sanity": sanity,
                "fit": fit0,
                "summary": res.get("summary"),
            }
            raise err
        return res
    # 单射线/轴向模式
    origin_raw = args.get("originMm") or axis_point_raw
    if origin_raw is None or len(origin_raw) < 3:
        raise sw_com.SwError("BAD_REQUEST：mode=%s 需要 originMm（或 axisPointMm）[x,y,z]" % mode)
    origin = np.asarray([float(x) for x in origin_raw[:3]], dtype=np.float64)
    direction_raw = args.get("direction")
    if direction_raw is not None:
        direction = _unit(direction_raw, "direction")
    elif args.get("axis") is not None:
        direction = axis
    else:
        direction = np.array([1.0, 0.0, 0.0])
    if mode == "axial" or bool(args.get("bothDirections")):
        directions = [(direction, "+direction"), (-direction, "-direction")]
    else:
        directions = [(direction, "direction")]
    if mode == "axial" and direction_raw is None and args.get("axis") is None:
        direction = axis
        directions = [(direction, "+axis"), (-direction, "-axis")]
    rays = []
    if selector is not None:
        ctx = body_probe.isolated_bodies(doc, selector)
        with ctx as iso:
            for dvec, label in directions:
                item = _axial_probe(doc, origin, dvec, ray_radius)
                item["label"] = label
                rays.append(item)
            selected_indices = list(iso.get("selectedIndices") or [])
            restored = bool(iso.get("restored"))
    else:
        for dvec, label in directions:
            item = _axial_probe(doc, origin, dvec, ray_radius)
            item["label"] = label
            rays.append(item)
        selected_indices = []
        restored = False
    return {
        "ok": True,
        "op": "probe_fit",
        "schema": "sw-forge.probe-fit.v1",
        "doc": sw_com.doc_title(doc),
        "mode": mode,
        "originMm": _rv(origin),
        "bodyFilter": selector,
        "selectedBodyIndices": selected_indices,
        "restored": restored,
        "rayRadiusMm": _r(ray_radius, 4),
        "rays": rays,
        "summary": "；".join(
            ("%s 命中 %s，距起点 %s mm" % (r.get("label"), r.get("hitPointMm"), r.get("distanceMm")))
            if r.get("hit") else "%s 未命中" % r.get("label")
            for r in rays
        ),
    }


def _probe_summary(res):
    fit = res.get("fit") or {}
    hit_rate = res.get("hitRate")
    circle = fit.get("circle") or {}
    flats = fit.get("flats") or []
    bits = [
        "%s 射线 %d/%d 命中（%.0f%%）" % (
            res.get("mode"), res.get("raysHit", 0), res.get("raysRequested", 0),
            float(hit_rate or 0.0) * 100.0,
        )
    ]
    if circle:
        bits.append("拟合圆 Ø%s mm（中心 %s，最大残差 %s mm，置信度 %s）" % (
            circle.get("diameterMm"), fit.get("centerMm"),
            circle.get("maxResidualMm"), fit.get("confidence"),
        ))
    elif fit.get("shape") == "plane":
        bits.append("拟合为平面（非圆截面）")
    if flats:
        bits.append("检出 %d 条削平边（%s）" % (
            len(flats), "；".join("距心 %s mm / 弦长 %s mm" % (
                f.get("distanceFromCenterMm"), f.get("chordLengthMm")) for f in flats)
        ))
    return "，".join(bits)


def ray_fit(args):
    """ray_fit：probe_fit 的别名（射线拟合测量孔径/轴径/削平面/深度）。"""
    return probe_fit(args)


# ---------------------------------------------------------------- fit_audit

def _load_features(args):
    raw = args.get("features")
    path = args.get("featuresPath") or args.get("features_path")
    if raw is None and path:
        p = _abs_path(path)
        if not os.path.isfile(p):
            raise sw_com.SwError("FILE_NOT_FOUND：featuresPath 不存在 %s" % p)
        with open(p, encoding="utf-8") as fh:
            raw = json.load(fh)
    if isinstance(raw, str):
        p = _abs_path(raw)
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as fh:
                raw = json.load(fh)
        else:
            raise sw_com.SwError("BAD_REQUEST：features 是字符串但不是存在的文件：%s" % raw)
    if isinstance(raw, dict):
        raw = raw.get("features") or raw.get("items")
    if not isinstance(raw, list) or not raw:
        raise sw_com.SwError("BAD_REQUEST：fit_audit 需要 features 数组（每项 kind=hole/shaft、centerMm、axis、diameterMm、rangeMm）")
    return raw


def fit_audit(args):
    """轴孔配合审计：自动找同轴 hole-shaft 配对，输出径向间隙/插入量/孔底余量/过盈区域。"""
    features = _load_features(args)
    res = body_probe.audit_fits(
        features,
        axis_tol_deg=float(args.get("axisTolDeg", 2.0)),
        offset_tol_mm=float(args.get("offsetTolMm", 0.1)),
        allow_interference=bool(args.get("allowInterference", False)),
        max_interference_mm=float(args.get("maxInterferenceMm", 0.0)),
        require_insertion=bool(args.get("requireInsertion", True)),
    )
    res.update({"ok": True, "op": "fit_audit"})
    # 给人类读的短摘要
    parts = []
    for p in res["pairs"]:
        parts.append(
            "%s↔%s：单边间隙 %s mm，插入 %s mm，孔底余 %s mm%s%s" % (
                p["holeId"], p["shaftId"], p["radialClearanceMm"], p["insertionMm"],
                p["holeBottomRemainMm"],
                "，筋过盈 %s mm" % p["ribInterferenceMm"] if p["ribInterferenceMm"] else "",
                "，状态=%s" % p["status"],
            )
        )
    res["summaryText"] = "；".join(parts) if parts else "没有同轴轴-孔配对"
    return res


# ---------------------------------------------------------------- reverse_compare

def _load_json_file(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _normalize_snapshot(raw, label, component=None):
    """把网格文件 / JSON 清单 / 内联对象统一成对比快照。"""
    if isinstance(raw, str):
        p = _abs_path(raw)
        if not os.path.isfile(p):
            raise sw_com.SwError("FILE_NOT_FOUND：%s 文件不存在：%s" % (label, p))
        if os.path.splitext(p)[1].lower() == ".json":
            raw = _load_json_file(p)
            if isinstance(raw, dict) and raw.get("source") and "path" in raw and not raw.get("volumeMm3"):
                raw = raw["source"]
        else:
            raw = {"path": p}
    if not isinstance(raw, dict):
        raise sw_com.SwError("BAD_REQUEST：%s 必须是网格路径、JSON 清单或对象" % label)
    path = raw.get("path")
    if path and not (raw.get("volumeMm3") is not None or raw.get("volume_mm3") is not None):
        p = _abs_path(path)
        if not os.path.isfile(p):
            raise sw_com.SwError("FILE_NOT_FOUND：%s 网格不存在：%s" % (label, p))
        loaded = ra.load_mesh_components(p)
        comps = ra.select_components(loaded, component if component is not None else raw.get("component"))
        if len(comps) != 1:
            raise sw_com.SwError(
                "BAD_REQUEST：%s 文件含 %d 个组件，请用 component 指定一个（%s）"
                % (label, len(comps), "; ".join("%s:%s" % (c.get("index"), c.get("name")) for c in comps[:8]))
            )
        comp = comps[0]
        tris = np.asarray(comp["triangles"], dtype=np.float64).reshape(-1, 3, 3)
        stats = ra.mesh_stats(tris)
        snap = {
            "kind": "mesh",
            "label": label,
            "path": p,
            "component": comp.get("name"),
            "componentIndex": comp.get("index"),
            "volumeMm3": stats["volumeMm3"],
            "surfaceAreaMm2": stats["areaMm2"],
            "bboxMinMm": stats["bboxMin"],
            "bboxMaxMm": stats["bboxMax"],
            "sizeMm": stats["bboxSize"],
            "triangles": stats["triangles"],
            "watertight": stats["watertight"],
            "_mesh": mg.Mesh(tris, p),
            "_sections": {},
        }
        return snap
    vol = raw.get("volumeMm3", raw.get("volume_mm3", raw.get("volMm3", raw.get("volume"))))
    bmin = raw.get("bboxMinMm")
    bmax = raw.get("bboxMaxMm")
    bbox = raw.get("bboxMm") or raw.get("bbox")
    if isinstance(bbox, dict):
        bmin = bmin or bbox.get("min_mm") or bbox.get("min")
        bmax = bmax or bbox.get("max_mm") or bbox.get("max")
    elif isinstance(bbox, (list, tuple)) and len(bbox) >= 6:
        bmin = bmin or bbox[:3]
        bmax = bmax or bbox[3:6]
    if bmin is not None and bmax is not None:
        bmin = [float(x) for x in bmin[:3]]
        bmax = [float(x) for x in bmax[:3]]
        size = [bmax[i] - bmin[i] for i in range(3)]
    else:
        size = raw.get("sizeMm") or raw.get("bboxSize")
        bmin = bmax = None
    return {
        "kind": "snapshot",
        "label": label,
        "name": raw.get("name"),
        "path": raw.get("path"),
        "volumeMm3": _r(vol, 4) if vol is not None else None,
        "surfaceAreaMm2": _r(raw.get("surfaceAreaMm2"), 4) if raw.get("surfaceAreaMm2") is not None else None,
        "bboxMinMm": _rv(bmin) if bmin is not None else None,
        "bboxMaxMm": _rv(bmax) if bmax is not None else None,
        "sizeMm": _rv(size) if size is not None else None,
        "features": raw.get("features"),
        "sections": raw.get("sections"),
        "_mesh": None,
        "_sections": {},
    }


def _section_metrics(snap, point, normal):
    mesh = snap.get("_mesh")
    if mesh is None:
        return None
    key = tuple(round(float(x), 5) for x in list(point) + list(normal))
    cache = snap.get("_sections")
    if cache is not None and key in cache:
        return cache[key]
    sec = mg.section_mesh(mesh, point, normal)
    # 截面 UV 包围盒
    all_pts = []
    for loop in sec.get("loops") or []:
        if loop.get("closed") and loop.get("pointsMm"):
            all_pts.append(np.asarray(loop["pointsMm"], dtype=np.float64))
    bbox_uv = None
    if all_pts:
        pts = np.vstack(all_pts)
        # 用截面局部坐标系：uAxis/vAxis 在 sec 里
        u = np.asarray(sec.get("uAxis"), dtype=np.float64)
        v = np.asarray(sec.get("vAxis"), dtype=np.float64)
        uv = np.column_stack([pts @ u, pts @ v])
        bbox_uv = [_r(float(uv[:, 0].min())), _r(float(uv[:, 1].min())),
                   _r(float(uv[:, 0].max())), _r(float(uv[:, 1].max()))]
    out = {
        "netAreaMm2": _r(sec.get("netAreaMm2"), 4),
        "outerAreaMm2": _r(sec.get("outerAreaMm2"), 4),
        "holeAreaMm2": _r(sec.get("holeAreaMm2"), 4),
        "holeCount": int(sec.get("holeCount") or 0),
        "closedLoopCount": int(sec.get("closedLoopCount") or 0),
        "openChainCount": int(sec.get("openChainCount") or 0),
        "bboxUvMm": bbox_uv,
        "holes": [
            {
                "centerMm": _rv(h.get("centerMm")),
                "equivalentDiameterMm": _r(h.get("equivalentDiameterMm")),
                "areaMm2": _r(h.get("areaMm2")),
            }
            for h in (sec.get("holes") or [])
        ],
    }
    if cache is not None:
        cache[key] = out
    return out


def _compare_feature_lists(source_feats, target_feats, tol_mm, tol_pct):
    checks = []
    if not source_feats and not target_feats:
        return checks
    def as_map(items):
        out = {}
        if isinstance(items, dict):
            return {str(k): v for k, v in items.items()}
        if isinstance(items, list):
            for i, it in enumerate(items):
                if isinstance(it, dict):
                    key = str(it.get("id") or it.get("name") or it.get("kind") or i)
                    out[key] = it
        return out
    sm, tm = as_map(source_feats), as_map(target_feats)
    for key in sorted(set(sm) | set(tm)):
        a, b = sm.get(key), tm.get(key)
        if a is None or b is None:
            checks.append({
                "name": "feature:%s" % key, "type": "feature", "passed": False,
                "detail": "源/目标缺该特征", "sourceFound": a is not None, "targetFound": b is not None,
            })
            continue
        if isinstance(a, dict) and isinstance(b, dict):
            nums = [k for k in a if isinstance(a.get(k), (int, float)) and isinstance(b.get(k), (int, float))]
            if not nums:
                checks.append({
                    "name": "feature:%s" % key, "type": "feature", "passed": True,
                    "detail": "无可比数值字段（仅核对存在性）",
                })
                continue
            for field in nums:
                av, bv = float(a[field]), float(b[field])
                diff = abs(bv - av)
                pct = diff / max(abs(av), 1e-9) * 100.0
                passed = diff <= tol_mm + 1e-9 or pct <= tol_pct + 1e-9
                checks.append({
                    "name": "feature:%s.%s" % (key, field), "type": "feature",
                    "passed": bool(passed), "source": _r(av), "target": _r(bv),
                    "delta": _r(diff), "deltaPct": _r(pct), "tolMm": tol_mm, "tolPct": tol_pct,
                })
        else:
            try:
                av, bv = float(a), float(b)
            except (TypeError, ValueError):
                checks.append({
                    "name": "feature:%s" % key, "type": "feature", "passed": str(a) == str(b),
                    "detail": "非数值特征按字符串比较",
                })
                continue
            diff = abs(bv - av)
            pct = diff / max(abs(av), 1e-9) * 100.0
            passed = diff <= tol_mm + 1e-9 or pct <= tol_pct + 1e-9
            checks.append({
                "name": "feature:%s" % key, "type": "feature", "passed": bool(passed),
                "source": _r(av), "target": _r(bv), "delta": _r(diff), "deltaPct": _r(pct),
                "tolMm": tol_mm, "tolPct": tol_pct,
            })
    return checks


def reverse_compare(args):
    """逆向结果对比门禁：源 Body/网格 vs 目标件的体积/bbox/关键截面/孔轴特征，超阈值判失败。"""
    if args.get("source") is None or args.get("target") is None:
        raise sw_com.SwError("BAD_REQUEST：reverse_compare 需要 source 和 target")
    source = _normalize_snapshot(args.get("source"), "source", args.get("sourceComponent"))
    target = _normalize_snapshot(args.get("target"), "target", args.get("targetComponent"))
    vol_tol_pct = float(args.get("volumeTolPct", 1.0))
    bbox_tol = float(args.get("bboxTolMm", 0.2))
    sec_tol = float(args.get("sectionTolMm", 0.5))
    sec_area_tol = float(args.get("sectionAreaTolPct", 2.0))
    feat_tol_mm = float(args.get("featureTolMm", 0.05))
    feat_tol_pct = float(args.get("featureTolPct", 0.5))
    checks = []

    # 1) 体积
    sv, tv = source.get("volumeMm3"), target.get("volumeMm3")
    if sv is not None and tv is not None:
        diff = abs(float(tv) - float(sv))
        pct = diff / max(abs(float(sv)), 1e-9) * 100.0
        checks.append({
            "name": "volume", "type": "volume", "passed": pct <= vol_tol_pct + 1e-9,
            "source": _r(sv), "target": _r(tv), "delta": _r(diff),
            "deltaPct": _r(pct), "tolPct": vol_tol_pct,
        })
    else:
        checks.append({
            "name": "volume", "type": "volume", "passed": False,
            "detail": "源或目标缺 volumeMm3，无法做体积门禁",
        })

    # 2) bbox
    ssize, tsize = source.get("sizeMm"), target.get("sizeMm")
    if ssize is not None and tsize is not None:
        delta = [abs(float(tsize[i]) - float(ssize[i])) for i in range(3)]
        shift = None
        if source.get("bboxMinMm") and target.get("bboxMinMm"):
            shift = [abs(float(target["bboxMinMm"][i]) - float(source["bboxMinMm"][i])) for i in range(3)]
        max_delta = max(delta + (shift or []))
        checks.append({
            "name": "bbox", "type": "bbox", "passed": max_delta <= bbox_tol + 1e-9,
            "sourceSizeMm": _rv(ssize), "targetSizeMm": _rv(tsize),
            "deltaSizeMm": _rv(delta), "minCornerShiftMm": _rv(shift) if shift else None,
            "maxDeltaMm": _r(max_delta), "tolMm": bbox_tol,
        })
    else:
        checks.append({
            "name": "bbox", "type": "bbox", "passed": False,
            "detail": "源或目标缺 bbox 尺寸，无法做 bbox 门禁",
        })

    # 3) 关键截面：用户指定，或网格-网格默认取 z 中位截面做一次粗检
    sections = args.get("sections")
    if sections is None and source.get("_mesh") is not None and target.get("_mesh") is not None:
        sbox = source.get("bboxMinMm"), source.get("bboxMaxMm")
        zmid = (float(sbox[0][2]) + float(sbox[1][2])) / 2.0
        sections = [{"id": "autoZMid", "axis": "z", "valueMm": zmid}]
    for idx, spec in enumerate(sections or []):
        spec = spec if isinstance(spec, dict) else {"valueMm": float(spec)}
        axis = str(spec.get("axis") or "z").strip().lower()
        if axis not in ("x", "y", "z"):
            raise sw_com.SwError("BAD_REQUEST：sections[%d].axis 只能是 x/y/z" % idx)
        normal = {"x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}[axis]
        point = spec.get("planePointMm") or spec.get("planePoint") or spec.get("planePointMm")
        value = spec.get("valueMm", spec.get("value"))
        if point is None:
            if value is None:
                raise sw_com.SwError("BAD_REQUEST：sections[%d] 需要 valueMm 或 planePointMm" % idx)
            point = [0.0, 0.0, 0.0]
            point[{"x": 0, "y": 1, "z": 2}[axis]] = float(value)
        point = [float(x) for x in point[:3]]
        sec_id = str(spec.get("id") or "%s=%s" % (axis, _r(value if value is not None else point[{"x": 0, "y": 1, "z": 2}[axis]])))
        sm_ = _section_metrics(source, point, normal)
        tm_ = _section_metrics(target, point, normal)
        if sm_ is None or tm_ is None:
            # 清单形态：按 id 在 sections 列表里找
            def find_in_snap(snap, sid):
                raw = snap.get("sections")
                if isinstance(raw, list):
                    for item in raw:
                        if isinstance(item, dict) and str(item.get("id")) == sid:
                            return item
                return None
            sm_ = sm_ or find_in_snap(source, sec_id)
            tm_ = tm_ or find_in_snap(target, sec_id)
        if sm_ is None or tm_ is None:
            checks.append({
                "name": "section:%s" % sec_id, "type": "section", "passed": False,
                "detail": "源或目标缺该截面数据（网格请给对应 plane；清单请在 sections 里按 id 提供）",
            })
            continue
        sa, ta = sm_.get("netAreaMm2") or sm_.get("areaMm2"), tm_.get("netAreaMm2") or tm_.get("areaMm2")
        area_ok = False
        area_detail = ""
        if sa is not None and ta is not None:
            diff = abs(float(ta) - float(sa))
            pct = diff / max(abs(float(sa)), 1e-9) * 100.0
            area_ok = pct <= sec_area_tol + 1e-9
            area_detail = {"sourceAreaMm2": _r(sa), "targetAreaMm2": _r(ta), "areaDeltaPct": _r(pct)}
        shape_ok = True
        shape_detail = {}
        if "holeCount" in sm_ and "holeCount" in tm_:
            shape_ok = int(sm_["holeCount"]) == int(tm_["holeCount"])
            shape_detail["holeCount"] = [sm_["holeCount"], tm_["holeCount"]]
        sb, tb = sm_.get("bboxUvMm"), tm_.get("bboxUvMm")
        if sb and tb:
            bd = [abs(float(tb[i]) - float(sb[i])) for i in range(4)]
            shape_detail["bboxUvDeltaMm"] = _rv(bd)
            shape_detail["bboxUvMaxDeltaMm"] = _r(max(bd))
            shape_ok = shape_ok and max(bd) <= sec_tol + 1e-9
        # 孔心/孔径粗比较：按数量一致时最近匹配
        sh, th = sm_.get("holes"), tm_.get("holes")
        if isinstance(sh, list) and isinstance(th, list) and len(sh) == len(th) and sh:
            max_hole_d = 0.0
            for a in sh:
                best = None
                for b in th:
                    if a.get("centerMm") and b.get("centerMm"):
                        d_center = float(np.linalg.norm(
                            np.asarray(a["centerMm"], dtype=float) - np.asarray(b["centerMm"], dtype=float)
                        ))
                    else:
                        d_center = 0.0
                    d_dia = abs(float(a.get("equivalentDiameterMm") or 0.0) - float(b.get("equivalentDiameterMm") or 0.0))
                    score = d_center + d_dia
                    if best is None or score < best[0]:
                        best = (score, d_center, d_dia)
                if best:
                    max_hole_d = max(max_hole_d, best[1], best[2])
            shape_detail["holeCenterDiameterMaxDeltaMm"] = _r(max_hole_d)
            shape_ok = shape_ok and max_hole_d <= max(sec_tol, feat_tol_mm) + 1e-9
        checks.append({
            "name": "section:%s" % sec_id, "type": "section",
            "passed": bool(area_ok and shape_ok),
            "areaCheck": area_ok,
            "shapeCheck": shape_ok,
            **(area_detail if isinstance(area_detail, dict) else {}),
            **shape_detail,
        })

    # 4) 孔轴/关键特征
    sec_feature_args = args.get("features")
    if sec_feature_args:
        for i, feat in enumerate(sec_feature_args):
            if not isinstance(feat, dict):
                continue
            name = str(feat.get("name") or feat.get("id") or "feature%d" % i)
            if feat.get("source") is None or feat.get("target") is None:
                continue
            try:
                av, bv = float(feat["source"]), float(feat["target"])
            except (TypeError, ValueError):
                checks.append({
                    "name": "feature:%s" % name, "type": "feature",
                    "passed": str(feat["source"]) == str(feat["target"]),
                })
                continue
            tol = float(feat.get("tolMm", feat_tol_mm))
            tol_pct = float(feat.get("tolPct", feat_tol_pct))
            diff = abs(bv - av)
            pct = diff / max(abs(av), 1e-9) * 100.0
            checks.append({
                "name": "feature:%s" % name, "type": "feature",
                "passed": diff <= tol + 1e-9 or pct <= tol_pct + 1e-9,
                "source": _r(av), "target": _r(bv), "delta": _r(diff),
                "deltaPct": _r(pct), "tolMm": tol, "tolPct": tol_pct,
            })
    checks.extend(_compare_feature_lists(
        source.get("features"), target.get("features"), feat_tol_mm, feat_tol_pct
    ))

    failed = [c for c in checks if not c.get("passed")]
    def public(snap):
        return {k: v for k, v in snap.items() if not k.startswith("_")}
    return {
        "ok": True,
        "op": "reverse_compare",
        "schema": "sw-forge.reverse-compare.v1",
        "passed": len(failed) == 0,
        "verdict": "pass" if not failed else "fail",
        "checks": checks,
        "failedChecks": failed,
        "source": public(source),
        "target": public(target),
        "thresholds": {
            "volumeTolPct": vol_tol_pct,
            "bboxTolMm": bbox_tol,
            "sectionTolMm": sec_tol,
            "sectionAreaTolPct": sec_area_tol,
            "featureTolMm": feat_tol_mm,
            "featureTolPct": feat_tol_pct,
        },
        "summary": "通过 %d/%d 项；%s" % (
            len(checks) - len(failed), len(checks),
            "全部通过" if not failed else "失败项：" + "、".join(c.get("name", "?") for c in failed),
        ),
    }


# ---------------------------------------------------------------- clearance_scan

def _load_clearance_parts(args):
    raw_parts = args.get("parts")
    if raw_parts is None:
        raw_parts = []
        if args.get("paths"):
            raw_parts = [{"path": p} for p in args.get("paths")]
        elif args.get("path"):
            raw_parts = [{"path": args.get("path")}]
    if not raw_parts:
        raise sw_com.SwError("BAD_REQUEST：clearance_scan 需要 path / paths / parts")
    parts = []
    for i, item in enumerate(raw_parts):
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict) or not item.get("path"):
            raise sw_com.SwError("BAD_REQUEST：parts[%d] 需要 path" % i)
        p = _abs_path(item["path"])
        if not os.path.isfile(p):
            raise sw_com.SwError("FILE_NOT_FOUND：clearance_scan 文件不存在：%s" % p)
        loaded = ra.load_mesh_components(p)
        comps = ra.select_components(loaded, item.get("component"))
        if len(comps) == 1 and item.get("component") is None and item.get("name"):
            comps = comps
        if len(comps) > 1 and item.get("component") is None:
            # 单文件多壳：自动拆成多个零件（对平板支架这类单 STL 三壳最实用）
            for comp in comps:
                tris = np.asarray(comp["triangles"], dtype=np.float64).reshape(-1, 3, 3)
                parts.append({
                    "name": str(comp.get("name") or "part%d" % len(parts)),
                    "path": p,
                    "componentIndex": comp.get("index"),
                    "mesh": mg.Mesh(tris, p),
                })
            continue
        if len(comps) != 1:
            raise sw_com.SwError(
                "BAD_REQUEST：parts[%d] 选择器 %r 命中 %d 个组件，应命中 1 个"
                % (i, item.get("component"), len(comps))
            )
        comp = comps[0]
        tris = np.asarray(comp["triangles"], dtype=np.float64).reshape(-1, 3, 3)
        parts.append({
            "name": str(item.get("name") or comp.get("name") or "part%d" % i),
            "path": p,
            "componentIndex": comp.get("index"),
            "mesh": mg.Mesh(tris, p),
        })
    return parts


def _sample_mesh_points(mesh, limit=128, dense=False):
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    verts = mesh.vertices
    centroids = np.mean(tris, axis=1)
    chunks = [verts, centroids]
    if dense:
        # 面心仍可能漏掉中间窄带穿透；扫掠默认追加边中点，且保持确定性顺序。
        edges = np.vstack([
            (tris[:, 0] + tris[:, 1]) * 0.5,
            (tris[:, 1] + tris[:, 2]) * 0.5,
            (tris[:, 2] + tris[:, 0]) * 0.5,
        ])
        chunks.append(edges)
    pts = np.vstack(chunks)
    if len(pts) > limit:
        idx = np.linspace(0, len(pts) - 1, num=int(limit)).astype(int)
        pts = pts[np.unique(idx)]
    return pts


# 用固定 3 方向射线做批量点在网格内测试（与 mg.point_in_mesh 同口径，但向量化）。
_INSIDE_RAY_DIRS = (
    np.array([0.5773, 0.5774, 0.5775]) / np.linalg.norm([0.5773, 0.5774, 0.5775]),
    np.array([-0.3211, 0.7333, -0.5122]) / np.linalg.norm([-0.3211, 0.7333, -0.5122]),
    np.array([0.4111, -0.6222, 0.6713]) / np.linalg.norm([0.4111, -0.6222, 0.6713]),
)


def _points_in_mesh_batch(points, mesh, dirs=_INSIDE_RAY_DIRS, cluster_tol=1e-7, chunk=32):
    """批量点在网格内判定：复用 mesh_geom 的投影索引 + 三方向多数表决。

    旧实现按点块 × 全部三角面暴力求交，大网格上不可用；新实现数学口径不变。
    """
    _ = chunk
    return mg.points_in_mesh_batch(points, mesh, dirs=dirs, cluster_tol=cluster_tol)


def _inside_points(points, mesh, limit=24, boundary_tol=1e-4):
    """兼容旧接口：批量返回确实进入 mesh 内部的点。"""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    if len(pts) == 0:
        return []
    bounds = mesh.bounds
    lo, hi = bounds[0], bounds[1]
    eps = 1e-7
    cand = pts[np.all((pts >= lo - eps) & (pts <= hi + eps), axis=1)]
    if len(cand) == 0:
        return []
    in_mask = _points_in_mesh_batch(cand, mesh)
    cand = cand[in_mask]
    if len(cand) == 0:
        return []
    if limit is not None and len(cand) > int(limit):
        idx = np.linspace(0, len(cand) - 1, num=int(limit)).astype(int)
        cand = cand[np.unique(idx)]
    _cp, dist, _fi = mg.closest_points_to_mesh(cand, mesh)
    keep = np.asarray(dist, dtype=np.float64) > float(boundary_tol)
    return [cand[i] for i in range(len(cand)) if bool(keep[i])]


def _overlap_bounds(mesh_a, mesh_b, pad=1e-6):
    ba = np.asarray(mesh_a.bounds, dtype=np.float64)
    bb = np.asarray(mesh_b.bounds, dtype=np.float64)
    lo = np.maximum(ba[0], bb[0]) - pad
    hi = np.minimum(ba[1], bb[1]) + pad
    return lo, hi


def _overlap_triangle_ids(mesh, rlo, rhi):
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    tlo = tris.min(axis=1)
    thi = tris.max(axis=1)
    mask = np.all(thi >= rlo, axis=1) & np.all(tlo <= rhi, axis=1)
    return np.flatnonzero(mask)


def _tri_bary_points(tris, level):
    """对给定三角生成重心网格点，返回 (points, localTriIdx)。"""
    tris = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    if len(tris) == 0:
        return np.zeros((0, 3), dtype=np.float64), np.zeros(0, dtype=int)
    if level == 1:
        pts = np.vstack([
            tris.reshape(-1, 3),
            tris.mean(axis=1),
            (tris[:, 0] + tris[:, 1]) * 0.5,
            (tris[:, 1] + tris[:, 2]) * 0.5,
            (tris[:, 2] + tris[:, 0]) * 0.5,
        ])
        per = 7
        fid = np.repeat(np.arange(len(tris)), per)
    else:
        n = max(2, int(level))
        bary = []
        for i in range(n + 1):
            for j in range(n + 1 - i):
                k = n - i - j
                bary.append((i / float(n), j / float(n), k / float(n)))
        bary = np.asarray(bary, dtype=np.float64)
        q = (bary[None, :, 0:1] * tris[:, None, 0, :]
             + bary[None, :, 1:2] * tris[:, None, 1, :]
             + bary[None, :, 2:3] * tris[:, None, 2, :])
        pts = q.reshape(-1, 3)
        fid = np.repeat(np.arange(len(tris)), len(bary))
    return pts, fid


def _overlap_candidates(mesh, rlo, rhi, max_samples=10000):
    """只在两网格 AABB 交集内采样该网格表面点，并记录来源三角；大网格封顶均匀抽稀。"""
    face_ids = _overlap_triangle_ids(mesh, rlo, rhi)
    if len(face_ids) == 0:
        return np.zeros((0, 3), dtype=np.float64), np.zeros(0, dtype=int), face_ids
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    pts, local_fid = _tri_bary_points(tris[face_ids], 1)
    keep = np.all((pts >= rlo) & (pts <= rhi), axis=1)
    pts = pts[keep]
    fid = face_ids[local_fid[keep]]
    if len(pts) == 0:
        return pts, fid, face_ids
    # 顶点/边中点跨面重复，按坐标去重，保留首个来源面
    key = np.round(pts, 6)
    _uniq, idx = np.unique(key, axis=0, return_index=True)
    idx = np.sort(idx)
    pts, fid = pts[idx], fid[idx]
    if max_samples is not None and len(pts) > int(max_samples):
        stride = int(math.ceil(len(pts) / float(max_samples)))
        pts, fid = pts[::stride], fid[::stride]
    return pts, fid, face_ids


def _neighbor_faces(mesh, face_ids, rlo, rhi):
    """返回命中面本身（局部加密只针对已有内点的面，避免邻面扩张拖慢）。"""
    _ = (mesh, rlo, rhi)
    return np.unique(np.asarray(face_ids, dtype=int))


# 大网格/深穿透时限制内点与加密面规模：采样求深度本身是近似估计，
# 全量送精确最近点会在 4 万面轴段内部数千点上逐壳层扩展数百格而卡死。
_PEN_MAX_INSIDE_POINTS = 512
_PEN_MAX_REFINE_FACES = 96
_PEN_MAX_FINAL_POINTS = 1024


def _penetration_side(src_mesh, dst_mesh, rlo, rhi, boundary_tol=1e-4,
                      refine_level=4, max_refine_rounds=2, converged_tol=0.01):
    """测 src 表面点进入 dst 实体的深度。

    返回 (depths, points, face_ids, stats)；depths 为每个内点的到 dst 表面距离。
    采样先覆盖 AABB 交集内的顶点/边中点/面心，再只对命中的面及邻面做局部重心加密。
    """
    pts, fids, base_faces = _overlap_candidates(src_mesh, rlo, rhi)
    stats = {"baseSampleCount": int(len(pts)), "refineSampleCount": 0,
             "insideCount": 0, "refineRounds": 0, "converged": True}
    if len(pts) == 0:
        return np.zeros(0), np.zeros((0, 3)), np.zeros(0, dtype=int), stats
    in_mask = _points_in_mesh_batch(pts, dst_mesh)
    cand = pts[in_mask]
    cand_fid = fids[in_mask]
    if len(cand) == 0:
        return np.zeros(0), np.zeros((0, 3)), np.zeros(0, dtype=int), stats
    if len(cand) > _PEN_MAX_INSIDE_POINTS:
        stride = int(math.ceil(len(cand) / float(_PEN_MAX_INSIDE_POINTS)))
        cand, cand_fid = cand[::stride], cand_fid[::stride]
    _cp, dist, _fi = mg.closest_points_to_mesh(cand, dst_mesh)
    dist = np.asarray(dist, dtype=np.float64).reshape(-1)
    keep = dist > float(boundary_tol)
    if not np.any(keep):
        return np.zeros(0), np.zeros((0, 3)), np.zeros(0, dtype=int), stats
    cur_max = float(np.max(dist[keep]))
    all_inside_pts = [cand[keep]]
    all_fid = [cand_fid[keep]]
    tris = np.asarray(src_mesh.triangles, dtype=np.float64)
    active_faces = np.unique(cand_fid[keep])
    if len(active_faces) > _PEN_MAX_REFINE_FACES:
        stride = int(math.ceil(len(active_faces) / float(_PEN_MAX_REFINE_FACES)))
        active_faces = active_faces[::stride]
    converged = False
    for round_i in range(max(1, int(max_refine_rounds))):
        nf = _neighbor_faces(src_mesh, active_faces, rlo, rhi)
        if len(nf) == 0:
            converged = True
            break
        if len(nf) > _PEN_MAX_REFINE_FACES:
            stride = int(math.ceil(len(nf) / float(_PEN_MAX_REFINE_FACES)))
            nf = nf[::stride]
        stats["refineRounds"] = round_i + 1
        rpts, rfid_local = _tri_bary_points(tris[nf], refine_level)
        rkeep = np.all((rpts >= rlo) & (rpts <= rhi), axis=1)
        rpts = rpts[rkeep]
        rfid = nf[rfid_local[rkeep]]
        stats["refineSampleCount"] += int(len(rpts))
        if len(rpts) == 0:
            converged = True
            break
        rin = _points_in_mesh_batch(rpts, dst_mesh)
        rp = rpts[rin]
        rf = rfid[rin]
        if len(rp) == 0:
            converged = True
            break
        if len(rp) > _PEN_MAX_INSIDE_POINTS:
            stride = int(math.ceil(len(rp) / float(_PEN_MAX_INSIDE_POINTS)))
            rp, rf = rp[::stride], rf[::stride]
        _cp, rd, _fi = mg.closest_points_to_mesh(rp, dst_mesh)
        rd = np.asarray(rd, dtype=np.float64).reshape(-1)
        rk = rd > float(boundary_tol)
        if not np.any(rk):
            converged = True
            break
        rp, rf, rd = rp[rk], rf[rk], rd[rk]
        all_inside_pts.append(rp)
        all_fid.append(rf)
        new_max = max(cur_max, float(np.max(rd)))
        delta = new_max - cur_max
        cur_max = new_max
        active_faces = np.unique(rf)
        if len(active_faces) > _PEN_MAX_REFINE_FACES:
            stride = int(math.ceil(len(active_faces) / float(_PEN_MAX_REFINE_FACES)))
            active_faces = active_faces[::stride]
        if delta <= converged_tol:
            converged = True
            break
    stats["converged"] = bool(converged)
    pts_out = np.vstack(all_inside_pts)
    fid_out = np.concatenate(all_fid)
    if len(pts_out) == 0:
        return np.zeros(0), np.zeros((0, 3)), np.zeros(0, dtype=int), stats
    if len(pts_out) > _PEN_MAX_FINAL_POINTS:
        stride = int(math.ceil(len(pts_out) / float(_PEN_MAX_FINAL_POINTS)))
        pts_out, fid_out = pts_out[::stride], fid_out[::stride]
    # 用最终内点集重算一次距离，避免漏掉加密带来的更小/更大深度
    _cp, all_dist, _fi = mg.closest_points_to_mesh(pts_out, dst_mesh)
    all_dist = np.asarray(all_dist, dtype=np.float64).reshape(-1)
    keep2 = all_dist > float(boundary_tol)
    pts_out = pts_out[keep2]
    all_dist = all_dist[keep2]
    fid_out = fid_out[keep2]
    stats["insideCount"] = int(len(pts_out))
    return all_dist, pts_out, fid_out, stats


def _penetration_info(mesh_a, mesh_b, sample_limit=128, dense=False, margin_mm=0.02):
    """局部重叠采样求穿透深度，并给出保守上界（采样最大值 + marginMm）。

    不再做全局均匀抽样：先取两网格 AABB 交集内的表面候选点（顶点/边中点/面心），
    用批量射线法判定内点，再只对命中面及邻面做局部重心加密，输出收敛标记。
    """
    _ = (sample_limit, dense)  # 兼容旧参数；静态与 motion 共用同一局部收敛算法
    margin = max(0.0, float(margin_mm))
    rlo, rhi = _overlap_bounds(mesh_a, mesh_b)
    if np.any(rlo > rhi):
        return {
            "penetrates": False, "insidePointCount": 0,
            "penetrationApproxMm": 0.0, "penetrationUpperMm": 0.0,
            "penetrationRangeMm": [0.0, 0.0], "marginMm": _r(margin),
            "sampleCount": 0, "sampleMode": "overlap_aabb_skip",
            "converged": True, "collisionPoints": [],
        }
    da, pa, _fa, sa = _penetration_side(mesh_a, mesh_b, rlo, rhi)
    db, pb, _fb, sb = _penetration_side(mesh_b, mesh_a, rlo, rhi)
    depths = np.concatenate([da, db]) if (len(da) or len(db)) else np.zeros(0)
    points = []
    if len(pa):
        points.extend([p for p in pa[:8]])
    if len(pb):
        points.extend([p for p in pb[:max(0, 8 - len(points))]])
    max_depth = float(np.max(depths)) if len(depths) else 0.0
    min_depth = float(np.min(depths)) if len(depths) else 0.0
    penetrates = bool(len(depths) > 0)
    upper = (max_depth + margin) if penetrates else 0.0
    sample_count = sum(int(s.get("baseSampleCount", 0)) + int(s.get("refineSampleCount", 0))
                       for s in (sa, sb))
    return {
        "penetrates": penetrates,
        "insidePointCount": int(len(depths)),
        "penetrationApproxMm": _r(max_depth) if penetrates else 0.0,
        "penetrationUpperMm": _r(upper) if penetrates else 0.0,
        "penetrationRangeMm": [_r(min_depth), _r(max_depth)] if penetrates else [0.0, 0.0],
        "marginMm": _r(margin),
        "sampleCount": sample_count,
        "sampleMode": "overlap_aabb_lv1+local_refine",
        "converged": bool(sa.get("converged", True) and sb.get("converged", True)),
        "collisionPoints": [_rv(p) for p in points[:8]],
    }


def _pair_clearance(part_a, part_b, sample_limit=128, contact_tol=0.01, dense=False,
                    margin_mm=0.02):
    # AABB 已明显分离：不可能接触/穿透，跳过局部采样；用较少采样点估算间隙。
    ba, bb = part_a["mesh"].bounds, part_b["mesh"].bounds
    dvec = np.maximum(0.0, np.maximum(ba[0] - bb[1], bb[0] - ba[1]))
    aabb_gap = float(np.linalg.norm(dvec))
    if aabb_gap > float(contact_tol) + 1e-9:
        try:
            gap = mg.closest_between_meshes(part_a["mesh"], part_b["mesh"], max_points=400)
            dist = float(gap["distanceMm"])
            closest_a = gap["pointA"]
            closest_b = gap["pointB"]
        except Exception:  # noqa: BLE001
            dist = aabb_gap
            closest_a = closest_b = None
        return {
            "a": part_a["name"],
            "b": part_b["name"],
            "status": "clearance",
            "clearanceMm": _r(dist),
            "minDistanceMm": _r(dist),
            "closestPointA": _rv(closest_a),
            "closestPointB": _rv(closest_b),
            "penetrates": False,
            "penetrationApproxMm": 0.0,
            "penetrationUpperMm": 0.0,
            "penetrationRangeMm": [0.0, 0.0],
            "marginMm": _r(margin_mm),
            "sampleCount": 0,
            "sampleMode": "aabb_disjoint_skip",
            "converged": True,
            "insidePointCount": 0,
            "collisionPoints": [],
        }
    # 先做穿透判定：真穿透时最近距离必为 0，跳过整网格最近对查询。
    pen = _penetration_info(
        part_a["mesh"], part_b["mesh"], sample_limit=sample_limit, dense=dense,
        margin_mm=margin_mm)
    if pen["penetrates"]:
        dist = 0.0
        closest_a = closest_b = None
    else:
        try:
            gap = mg.closest_between_meshes(part_a["mesh"], part_b["mesh"], max_points=2000)
            dist = float(gap["distanceMm"])
            closest_a = gap["pointA"]
            closest_b = gap["pointB"]
        except Exception as exc:  # noqa: BLE001
            # 退回 AABB 最近距离
            dist = aabb_gap
            closest_a = closest_b = None
            _ = exc
    if pen["penetrates"]:
        status = "collision"
        clearance = -float(pen["penetrationApproxMm"] or 0.0)
    elif dist <= contact_tol:
        status = "contact"
        clearance = 0.0
    else:
        status = "clearance"
        clearance = dist
    return {
        "a": part_a["name"],
        "b": part_b["name"],
        "status": status,
        "clearanceMm": _r(clearance),
        "minDistanceMm": _r(dist),
        "closestPointA": _rv(closest_a),
        "closestPointB": _rv(closest_b),
        "penetrates": bool(pen["penetrates"]),
        "penetrationApproxMm": pen["penetrationApproxMm"],
        "penetrationUpperMm": pen.get("penetrationUpperMm", 0.0),
        "penetrationRangeMm": pen.get("penetrationRangeMm", [0.0, 0.0]),
        "marginMm": pen.get("marginMm", _r(margin_mm)),
        "sampleCount": pen.get("sampleCount", 0),
        "sampleMode": pen.get("sampleMode"),
        "converged": pen.get("converged", True),
        "insidePointCount": pen["insidePointCount"],
        "collisionPoints": pen["collisionPoints"],
    }


def _allowed_lookup(allow_pairs):
    out = []
    for item in allow_pairs or []:
        if not isinstance(item, dict):
            continue
        a, b = str(item.get("a") or ""), str(item.get("b") or "")
        if not a or not b:
            continue
        out.append({
            "a": a, "b": b,
            "maxInterferenceMm": float(item.get("maxInterferenceMm", 0.0) or 0.0),
            "reason": item.get("reason") or "设计允许过盈/配合",
        })
    return out


def _match_allowed(name_a, name_b, allowed):
    for item in allowed:
        pair = {name_a.lower(), name_b.lower()}
        want = {item["a"].lower(), item["b"].lower()}
        if pair == want or (item["a"].lower() in name_a.lower() and item["b"].lower() in name_b.lower()) or \
                (item["a"].lower() in name_b.lower() and item["b"].lower() in name_a.lower()):
            return item
    return None


def _classify_collision(res, allowed):
    """把原始 collision 按 allowedInterference 分成允许过盈 / 非预期干涉。

    判定用保守上界 penetrationUpperMm（采样最大值 + marginMm），避免漏采导致
    把实际超阈值的过盈误判为允许。
    """
    if res.get("status") != "collision":
        return res
    allow = _match_allowed(res.get("a", ""), res.get("b", ""), allowed)
    if allow is not None:
        upper = res.get("penetrationUpperMm")
        if upper is None:
            upper = float(res.get("penetrationApproxMm") or 0.0) + float(res.get("marginMm") or 0.0)
        within = res.get("penetrationApproxMm") is None or \
            float(upper) <= allow["maxInterferenceMm"] + 1e-9
        res["decisionPenetrationMm"] = _r(upper)
        if within:
            res["status"] = "allowed_interference"
            res["allowReason"] = allow["reason"]
            res["allowedInterference"] = True
            res["allowedMaxInterferenceMm"] = allow["maxInterferenceMm"]
        else:
            res["status"] = "unexpected_interference"
            res["allowReason"] = "保守上界 %s mm 超出允许过盈阈值 %s mm" % (
                _r(upper), allow["maxInterferenceMm"])
            res["allowedInterference"] = False
            res["allowedMaxInterferenceMm"] = allow["maxInterferenceMm"]
    else:
        res["status"] = "unexpected_interference"
        res["allowedInterference"] = False
    return res


def _rotate_mesh_about_axis(mesh, axis_point, axis, angle_deg):
    a = _unit(axis, "motion axis")
    p0 = np.asarray(axis_point, dtype=np.float64).reshape(3)
    ang = math.radians(float(angle_deg))
    c, s = math.cos(ang), math.sin(ang)
    K = np.array([[0.0, -a[2], a[1]], [a[2], 0.0, -a[0]], [-a[1], a[0], 0.0]])
    R = np.eye(3) * c + s * K + (1.0 - c) * np.outer(a, a)
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    rotated = (tris - p0) @ R.T + p0
    return mg.Mesh(rotated, mesh.path)


def _cluster_zones(collision_entries, grid_mm=5.0):
    buckets = {}
    g = max(float(grid_mm), 1e-6)
    for entry in collision_entries:
        pair_key = "|".join(sorted([str(entry.get("a")), str(entry.get("b"))]))
        for p in entry.get("collisionPoints") or []:
            if not p or len(p) < 3:
                continue
            key = (pair_key, int(math.floor(p[0] / g)), int(math.floor(p[1] / g)), int(math.floor(p[2] / g)))
            slot = buckets.setdefault(key, {"pair": pair_key, "points": []})
            slot["points"].append(p)
    zones = []
    for key in sorted(buckets):
        pts = np.asarray(buckets[key]["points"], dtype=np.float64)
        zones.append({
            "pair": buckets[key]["pair"],
            "pointCount": len(pts),
            "bboxMinMm": _rv(pts.min(axis=0)),
            "bboxMaxMm": _rv(pts.max(axis=0)),
            "centerMm": _rv(pts.mean(axis=0)),
            "suggestedAction": "局部倒圆/倒角或调整折叠姿态避让（按实际碰撞区复核）",
        })
    return zones


def clearance_scan(args):
    """间隙/干涉报告：区分设计允许过盈与非预期碰撞，支持折叠姿态旋转扫掠并给出需倒圆/倒角区域。"""
    parts = _load_clearance_parts(args)
    if len(parts) < 2:
        # 单个组件也允许，但只有 motion 对同一文档/多变量无法校验；直接回信息
        return {
            "ok": True, "op": "clearance_scan", "schema": "sw-forge.clearance-scan.v1",
            "partCount": len(parts), "parts": [{"name": p["name"]} for p in parts],
            "pairs": [], "summary": "只加载到 1 个零件，没有可比较的零件对",
        }
    contact_tol = float(args.get("contactTolMm", 0.01))
    margin_mm = float(args.get("penetrationMarginMm", 0.02))
    sample_limit = int(args.get("collisionSamples", 128))
    motion_sample_raw = args.get("motionCollisionSamples")
    motion_sample_limit = (max(1, int(motion_sample_raw)) if motion_sample_raw is not None
                           else max(sample_limit * 2, 256))
    allowed = _allowed_lookup(args.get("allowedInterference") or args.get("allowPairs"))
    pairs = []
    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            res = _pair_clearance(parts[i], parts[j], sample_limit=sample_limit,
                                  contact_tol=contact_tol, margin_mm=margin_mm)
            res = _classify_collision(res, allowed)
            pairs.append(res)
    motion_out = []
    motions = args.get("motions") or args.get("poseSweeps") or []
    for mi, m in enumerate(motions):
        if not isinstance(m, dict):
            continue
        mname = str(m.get("part") or m.get("name") or "")
        target_parts = [p for p in parts if p["name"] == mname or mname.lower() in p["name"].lower()]
        if len(target_parts) != 1:
            motion_out.append({
                "index": mi, "part": mname, "error": "part 选择器需命中 1 个零件",
            })
            continue
        moving = target_parts[0]
        against_names = m.get("against")
        others = [p for p in parts if p is not moving]
        if against_names:
            wanted = [str(x).lower() for x in against_names]
            others = [p for p in others if any(w in p["name"].lower() for w in wanted)]
        axis_point = m.get("axisPointMm") or m.get("pivotMm")
        if axis_point is None:
            motion_out.append({"index": mi, "part": moving["name"], "error": "缺 axisPointMm"})
            continue
        axis_point = [float(x) for x in axis_point[:3]]
        axis = _axis_vec(m.get("axis"), (0, 0, 1))
        start = float(m.get("startDeg", 0.0) or 0.0)
        if m.get("angleDeg") is not None:
            end = start + float(m.get("angleDeg"))
        else:
            end = float(m.get("endDeg", 90.0))
        step = m.get("stepDeg")
        steps = m.get("steps")
        if steps is not None:
            steps = max(1, int(steps))
        else:
            step = float(step or 5.0)
            steps = max(1, int(math.ceil(abs(end - start) / max(step, 1e-6))) + 1)
        angles = [start + (end - start) * k / float(steps - 1) for k in range(steps)] if steps > 1 else [start]
        step_results = []
        collisions = []
        allowed_collisions = []
        min_clearance = float("inf")
        min_unexpected_clearance = float("inf")
        first_collision_angle = None
        for ang in angles:
            rot = _rotate_mesh_about_axis(moving["mesh"], axis_point, axis, ang)
            rot_part = {"name": moving["name"], "mesh": rot}
            step_clearances = []
            step_colls = []
            step_allowed = []
            for other in others:
                pr = _pair_clearance(
                    rot_part, other, sample_limit=motion_sample_limit,
                    contact_tol=contact_tol, dense=True, margin_mm=margin_mm)
                pr = _classify_collision(pr, allowed)
                cl = pr.get("clearanceMm")
                status = pr.get("status")
                if status in ("clearance", "contact") and cl is not None:
                    step_clearances.append(cl)
                    if cl < min_clearance:
                        min_clearance = cl
                if status == "unexpected_interference":
                    if cl is not None and cl < min_unexpected_clearance:
                        min_unexpected_clearance = cl
                    coll = dict(pr)
                    coll["angleDeg"] = _r(ang)
                    step_colls.append(coll)
                    collisions.append(coll)
                    if first_collision_angle is None:
                        first_collision_angle = _r(ang)
                elif status == "allowed_interference":
                    coll = dict(pr)
                    coll["angleDeg"] = _r(ang)
                    step_allowed.append(coll)
                    allowed_collisions.append(coll)
            pair_payload = lambda c: {
                "a": c["a"], "b": c["b"], "status": c.get("status"),
                "penetrationApproxMm": c.get("penetrationApproxMm"),
                "penetrationUpperMm": c.get("penetrationUpperMm"),
                "penetrationRangeMm": c.get("penetrationRangeMm", [0.0, 0.0]),
                "marginMm": c.get("marginMm"),
                "sampleCount": c.get("sampleCount"),
                "sampleMode": c.get("sampleMode"),
                "converged": c.get("converged"),
                "allowReason": c.get("allowReason"),
                "allowedMaxInterferenceMm": c.get("allowedMaxInterferenceMm"),
            }
            step_results.append({
                "angleDeg": _r(ang),
                "minClearanceMm": _r(min(step_clearances)) if step_clearances else None,
                "collisions": len(step_colls),
                "allowedCollisions": len(step_allowed),
                "collisionPairs": [pair_payload(c) for c in step_colls] if step_colls else [],
                "allowedPairs": [pair_payload(c) for c in step_allowed] if step_allowed else [],
            })
        unexpected_pen = [float(c.get("penetrationApproxMm") or 0.0) for c in collisions]
        allowed_pen = [float(c.get("penetrationApproxMm") or 0.0) for c in allowed_collisions]
        motion_out.append({
            "index": mi,
            "part": moving["name"],
            "against": [p["name"] for p in others],
            "axisPointMm": _rv(axis_point),
            "axis": _rv(axis, 6),
            "fromDeg": _r(start),
            "toDeg": _r(end),
            "stepCount": len(angles),
            "motionCollisionSamples": motion_sample_limit,
            "minClearanceMm": _r(min_clearance) if math.isfinite(min_clearance) else None,
            "minUnexpectedClearanceMm": _r(min_unexpected_clearance) if math.isfinite(min_unexpected_clearance) else None,
            "collides": bool(collisions),
            "firstCollisionAngleDeg": first_collision_angle,
            "collisionCount": len(collisions),
            "unexpectedCollisionCount": len(collisions),
            "allowedCollisionCount": len(allowed_collisions),
            "allowedCollisionAnglesDeg": sorted(set(c["angleDeg"] for c in allowed_collisions)),
            "penetrationRangeMm": [out_min(unexpected_pen) or 0.0,
                                   _r(max(unexpected_pen)) if unexpected_pen else 0.0],
            "allowedPenetrationRangeMm": [out_min(allowed_pen) or 0.0,
                                          _r(max(allowed_pen)) if allowed_pen else 0.0],
            "steps": step_results,
            "collisionZones": _cluster_zones(collisions, grid_mm=float(args.get("zoneGridMm", 5.0))),
        })
    unexpected = [p for p in pairs if p["status"] == "unexpected_interference"]
    allowed_out = [p for p in pairs if p["status"] == "allowed_interference"]
    collisions_static = [p for p in pairs if p["status"] == "collision"]
    all_clear = [p["clearanceMm"] for p in pairs if p.get("clearanceMm") is not None and
                 p["status"] in ("clearance", "contact")]
    out = {
        "ok": True,
        "op": "clearance_scan",
        "schema": "sw-forge.clearance-scan.v1",
        "partCount": len(parts),
        "parts": [{"name": p["name"], "path": p["path"], "componentIndex": p.get("componentIndex")} for p in parts],
        "pairs": pairs,
        "unexpectedInterferences": unexpected,
        "allowedInterferences": allowed_out,
        "contactPairs": [p for p in pairs if p["status"] == "contact"],
        "minClearanceMm": _r(min(all_clear)) if all_clear else None,
        "motionSweeps": motion_out,
        "needsFilletZones": _cluster_zones(unexpected, grid_mm=float(args.get("zoneGridMm", 5.0))),
        "thresholds": {
            "contactTolMm": contact_tol,
            "collisionSamples": sample_limit,
            "motionCollisionSamples": motion_sample_limit,
            "penetrationMarginMm": _r(margin_mm),
            "penetrationSampleMode": "overlap_aabb_lv1+local_refine",
        },
        "summary": "静态 %d 对：非预期干涉 %d 对、设计允许过盈 %d 对、碰撞待判定 %d 对、最小间隙 %s mm；旋转扫掠 %d 组" % (
            len(pairs), len(unexpected), len(allowed_out), len(collisions_static),
            out_min(all_clear), len(motion_out),
        ),
    }
    return out


def out_min(values):
    return _r(min(values)) if values else None


OPS = {
    "body_isolate": body_isolate,
    "probe_fit": probe_fit,
    "ray_fit": ray_fit,
    "fit_audit": fit_audit,
    "reverse_compare": reverse_compare,
    "clearance_scan": clearance_scan,
}