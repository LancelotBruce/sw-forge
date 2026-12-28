# -*- coding: utf-8 -*-
"""
measure —— 离线 STL 网格测量：角度 / 间隙 / 壁厚 / 最近点 / 两点距离 / 整体统计 / 平面截面。

只读 STL 文件，不连接 SolidWorks、不占用实机窗口；SolidWorks 文档先用
`export`（format=stl）导出网格后再测。几何内核在 `mesh_geom.py`（只依赖 numpy），
算法口径对齐 dsh-cad-harness 的 measure_angle / measure_gap / measure_gapclosest /
measure_thickness，并在薄壁射线上保留 25 探针投票（避免接缝/顶点漏交）。
截面与整体统计分别复用 `mesh_geom.section_mesh` / `mesh_geom.part_stats`，
与 `mesh_slice` / `mesh_components` 共用同一套离线网格内核。

用法：
  measure({kind:"angle", aDir:[1,0,0], bDir:[0,1,0], aOrigin:[0,0,0], bOrigin:[0,0,0]})
  measure({kind:"gap", meshA:"a.stl", meshB:"b.stl"})
  measure({kind:"thickness", meshA:"part.stl", from:[-5,0,0], direction:"+x"})
  measure({kind:"closest", mesh:"part.stl", points:[[0,0,0],[10,20,30]]})
  measure({kind:"distance", pointA:[0,0,0], pointB:[3,4,12]})
  measure({kind:"part", mesh:"part.stl"})
  measure({kind:"section", mesh:"part.stl", planePoint:[0,0,5], planeNormal:[0,0,1], includeSvg:true})
"""

from __future__ import annotations

import math
import os

import numpy as np

import mesh_geom as mg

OPS = {}

_MAX_CLOSEST_POINTS = 5000


def op(func):
    OPS[func.__name__] = func
    return func


def _bad(message):
    import sw_com
    raise sw_com.SwError("BAD_REQUEST：" + message)


def _round(value, digits: int = 3) -> float:
    v = round(float(value), digits)
    return 0.0 if v == 0 else v


def _r3v(vec) -> list:
    return [_round(x, 3) for x in np.asarray(vec, dtype=float).reshape(3)]


def _r4v(vec) -> list:
    return [_round(x, 4) for x in np.asarray(vec, dtype=float).reshape(3)]


def _vec3(value, label: str):
    try:
        arr = np.asarray(value, dtype=float)
    except Exception:
        _bad("%s 必须是三个数字 [x,y,z]" % label)
    if arr.shape != (3,):
        _bad("%s 必须是三个数字 [x,y,z]（收到 %r）" % (label, value))
    if not np.all(np.isfinite(arr)):
        _bad("%s 不能含 NaN/Inf" % label)
    return arr.astype(float)


def _positive_float(value, label: str, default=None, allow_zero: bool = True):
    if value is None or value == "":
        return default
    try:
        v = float(value)
    except Exception:
        _bad("%s 必须是数字（收到 %r）" % (label, value))
    if not math.isfinite(v) or v < 0 or (not allow_zero and v == 0):
        _bad("%s 必须是%s数字（收到 %r）" % (label, "非负" if allow_zero else "正", value))
    return v


def _mesh_path(raw, label: str, ext: str = ".stl") -> str:
    if not isinstance(raw, str) or not raw.strip():
        _bad("%s 需要 STL 文件路径" % label)
    path = os.path.abspath(os.path.expanduser(os.path.expandvars(raw.strip().strip('"'))))
    if not os.path.isfile(path):
        _bad("%s 文件不存在：%s" % (label, path))
    if os.path.splitext(path)[1].lower() != ext:
        _bad("%s 目前只支持 STL（%s）；STEP/零件文档请先导出 STL（sw_forge_export）" % (label, path))
    return path


def _mesh_pair(args: dict):
    """从 meshA/meshB 或 meshes[] 读取一对 STL 路径（不要求都存在，缺失返回 None）。"""
    raw_meshes = args.get("meshes")
    if raw_meshes is not None and not isinstance(raw_meshes, (list, tuple)):
        _bad("meshes 必须是路径数组，如 [\"a.stl\",\"b.stl\"]")
    raw_meshes = list(raw_meshes or [])
    a_raw = args.get("meshA")
    b_raw = args.get("meshB")
    if a_raw in (None, "") and raw_meshes:
        a_raw = raw_meshes[0]
    if b_raw in (None, "") and len(raw_meshes) > 1:
        b_raw = raw_meshes[1]
    return a_raw, b_raw


def _component_selector(args: dict, side: str = "A"):
    """measure 的组件选择器：单网格/A 侧用 component（别名 componentA），B 侧用 componentB。"""
    if side == "B":
        return args.get("componentB")
    raw = args.get("componentA")
    if raw in (None, ""):
        raw = args.get("component")
    return raw if raw not in ("",) else None


def _load(raw, label: str, component=None) -> mg.Mesh:
    path = _mesh_path(raw, label)
    selector = None if component in (None, "", "all") else component
    if selector is None:
        try:
            return mg.load_stl(path)
        except mg.MeshError as exc:
            _bad("%s 解析失败：%s" % (label, exc))
    try:
        import ref_analysis as ra
        loaded = ra.load_mesh_components(path)
        comps = ra.select_components(loaded, selector)
        if len(comps) != 1:
            _bad("%s component 选择器应命中 1 个组件，实际 %d 个" % (label, len(comps)))
        tris = comps[0]["triangles"]
        if tris is None or len(tris) == 0:
            _bad("%s 所选组件没有三角面：%r" % (label, selector))
        mesh = mg.Mesh(tris, path)
        mesh.component = comps[0]["name"]
        mesh.component_index = comps[0]["index"]
        return mesh
    except mg.MeshError as exc:
        _bad("%s 解析失败：%s" % (label, exc))
    except Exception as exc:  # noqa: BLE001
        if hasattr(exc, "code") or exc.__class__.__name__ == "SwError":
            raise
        _bad("%s 组件选择失败：%s" % (label, exc))


def _component_fields(mesh: mg.Mesh) -> dict:
    out = {}
    if getattr(mesh, "component", None):
        out["component"] = mesh.component
        out["componentIndex"] = getattr(mesh, "component_index", None)
    return out


# ---------------------------------------------------------------- 角度

def _side(label: str, index: int, args: dict, warnings: list) -> dict:
    direction = args.get("%sDir" % label)
    probe = args.get("%sProbe" % label)
    pair = args.get("%sPoints" % label)
    origin = args.get("%sOrigin" % label)

    if pair is not None:
        try:
            pts = np.asarray(pair, dtype=float)
        except Exception:
            _bad("%sPoints 必须是两个 [x,y,z] 点" % label)
        if pts.shape != (2, 3) or not np.all(np.isfinite(pts)):
            _bad("%sPoints 必须是两个 [x,y,z] 点" % label)
        vector = pts[1] - pts[0]
        if float(np.linalg.norm(vector)) <= 0:
            _bad("%sPoints 两点重合，无法确定方向" % label)
        base = pts[0] if origin is None else _vec3(origin, "%sOrigin" % label)
        return {"dir": vector, "origin": base, "source": "%sPoints" % label, "anchored": False}

    if direction is not None:
        vector = _vec3(direction, "%sDir" % label)
        if float(np.linalg.norm(vector)) <= 0:
            _bad("%sDir 必须是非零向量" % label)
        if origin is None:
            base = np.zeros(3)
            anchored = True
        else:
            base = _vec3(origin, "%sOrigin" % label)
            anchored = False
        return {"dir": vector, "origin": base, "source": "%sDir" % label, "anchored": anchored}

    if probe is not None:
        point = _vec3(probe, "%sProbe" % label)
        a_raw, b_raw = _mesh_pair(args)
        raw = a_raw if index == 0 else b_raw
        if raw in (None, ""):
            _bad("%sProbe 需要该侧的 STL 网格（%s 或 meshes[%d]）" % (
                label, "meshA" if index == 0 else "meshB", index))
        mesh = _load(raw, "%s 侧网格" % label, _component_selector(args, "A" if index == 0 else "B"))
        snap = mg.snap_to_surface(mesh, point)
        if not mesh.watertight:
            warnings.append(
                "%s 侧网格不水密——从不封闭网格取面法向可能落在非实体边界面上，角度需谨慎" % label
            )
        return {
            "dir": snap["normal"],
            "origin": snap["snapped"],
            "source": "%sProbe（最近面法向，吸附距离 %s mm）" % (
                label, _round(snap["distance"], 3)),
            "anchored": False,
        }

    _bad("%s 侧必须给出一种方向来源：%sDir [x,y,z]、%sProbe [x,y,z] 或 %sPoints [[x,y,z],[x,y,z]]"
         % (label, label, label, label))


def _axis_line_metrics(p1, d1, p2, d2) -> dict:
    u1 = np.asarray(d1, dtype=float)
    u2 = np.asarray(d2, dtype=float)
    n1 = float(np.linalg.norm(u1))
    n2 = float(np.linalg.norm(u2))
    if n1 <= 0 or n2 <= 0:
        _bad("方向向量必须非零")
    u1, u2 = u1 / n1, u2 / n2
    a1 = np.asarray(p1, dtype=float)
    a2 = np.asarray(p2, dtype=float)
    w = a2 - a1
    dot = float(u1 @ u2)
    b = dot
    c = 1.0
    d = float(u1 @ w)
    e = float(u2 @ w)
    denom = 1.0 - b * b
    if abs(denom) < 1e-9:
        perp = w - u1 * d
        distance = float(np.linalg.norm(perp))
        close_a = a2 - perp
        close_b = a2
    else:
        sc = (b * e - c * d) / denom
        tc = (1.0 * e - b * d) / denom
        close_a = a1 - u1 * sc
        close_b = a2 - u2 * tc
        distance = float(np.linalg.norm(close_b - close_a))
    angle = float(np.degrees(np.arccos(max(-1.0, min(1.0, dot)))))
    acute = min(angle, 180.0 - angle)
    return {
        "distanceMm": distance,
        "angleDeg": angle,
        "acuteDeg": acute,
        "supplementDeg": 180.0 - angle,
        "closeA": close_a,
        "closeB": close_b,
        "intersection": (close_a + close_b) / 2.0 if distance <= 1e-6 else None,
    }


def _measure_angle(args: dict) -> dict:
    warnings = []
    first = _side("a", 0, args, warnings)
    second = _side("b", 1, args, warnings)
    metrics = _axis_line_metrics(first["origin"], first["dir"], second["origin"], second["dir"])
    anchored_at_origin = bool(first["anchored"] and second["anchored"])
    missing = [k for k in ("a", "b") if (first if k == "a" else second)["anchored"]]
    if missing:
        hints = "、".join("%sOrigin" % k for k in missing)
        warnings.append(
            "有一侧只给了方向、没有给点，该直线锚在原点 (0,0,0)；"
            "lineDistanceMm / coplanar / crossingPointMm 描述的是该锚点——"
            "要测真实直线间距请补 %s（直线上的任一点）" % hints
        )
    tol = _positive_float(args.get("parallelToleranceDeg"), "parallelToleranceDeg", default=0.5)
    parallel = metrics["acuteDeg"] <= tol
    perpendicular = abs(metrics["acuteDeg"] - 90.0) <= tol
    coplanar = metrics["distanceMm"] <= 1e-6 or parallel
    if parallel and metrics["distanceMm"] <= 1e-6:
        warnings.append("两条方向平行且直线重合：角度是 0°，但同一根直线之间没有可定义的间距")

    u1 = np.asarray(first["dir"], dtype=float) / float(np.linalg.norm(first["dir"]))
    u2 = np.asarray(second["dir"], dtype=float) / float(np.linalg.norm(second["dir"]))
    if metrics["distanceMm"] > 1e-9:
        common = (metrics["closeB"] - metrics["closeA"]) / metrics["distanceMm"]
    else:
        common = np.cross(u1, u2)
    out = {
        "kind": "angle",
        "aDir": _r3v(u1),
        "bDir": _r3v(u2),
        "aOriginMm": _r3v(first["origin"]),
        "bOriginMm": _r3v(second["origin"]),
        "aSource": first["source"],
        "bSource": second["source"],
        "anchoredAtOrigin": anchored_at_origin,
        "angleDeg": _round(metrics["angleDeg"], 3),
        "acuteDeg": _round(metrics["acuteDeg"], 3),
        "supplementDeg": _round(metrics["supplementDeg"], 3),
        "parallel": bool(parallel),
        "perpendicular": bool(perpendicular),
        "coplanar": bool(coplanar),
        "lineDistanceMm": _round(metrics["distanceMm"], 3),
        "commonNormalMm": _r3v(common),
        "convention": "angleDeg 是按给定方向量得的角度(0..180)；acuteDeg=min(angle,180-angle) 是通常说的"
                      "两直线夹角(0..90)；supplementDeg=180-angleDeg。平行直线的 lineDistanceMm 是垂距，"
                      "异面直线是最短距离。",
        "warnings": warnings,
    }
    if metrics["intersection"] is not None:
        out["crossingPointMm"] = _r3v(metrics["intersection"])
    return out


# ---------------------------------------------------------------- 间隙 / 最近对

def _gap(args: dict) -> dict:
    a_raw, b_raw = _mesh_pair(args)
    if a_raw in (None, "") or b_raw in (None, ""):
        _bad("gap 需要两个 STL 网格：meshA + meshB（或 meshes:[a,b]）")
    mesh_a = _load(a_raw, "网格 A", _component_selector(args, "A"))
    mesh_b = _load(b_raw, "网格 B", _component_selector(args, "B"))
    if args.get("poseA"):
        mesh_a = _apply_pose_safe(mesh_a, args["poseA"], "poseA")
    if args.get("poseB"):
        mesh_b = _apply_pose_safe(mesh_b, args["poseB"], "poseB")
    raw_mp = args.get("maxPoints")
    max_points = 20000
    if raw_mp not in (None, ""):
        try:
            max_points = int(raw_mp)
        except Exception:
            _bad("maxPoints 必须是 1..20000 的整数")
        if max_points < 1 or max_points > 20000:
            _bad("maxPoints 必须在 1..20000 之间（收到 %r）" % raw_mp)

    warnings = []
    if not mesh_a.watertight:
        warnings.append("网格 A 不水密——最近距离仍可计算，但不要据此推断封闭实体间隙")
    if not mesh_b.watertight:
        warnings.append("网格 B 不水密——最近距离仍可计算，但不要据此推断封闭实体间隙")
    try:
        result = mg.closest_between_meshes(mesh_a, mesh_b, max_points=max_points)
    except mg.MeshError as exc:
        _bad(str(exc))

    info = {
        "kind": "gap",
        "meshA": mesh_a.path,
        "meshB": mesh_b.path,
        "distanceMm": _round(result["distanceMm"], 4),
        "pointA": _r4v(result["pointA"]),
        "pointB": _r4v(result["pointB"]),
        "method": result["method"],
        "queries": result["queries"],
        "queriesWithoutPruning": result["queriesWithoutPruning"],
        "watertightA": bool(mesh_a.watertight),
        "watertightB": bool(mesh_b.watertight),
        "warnings": warnings,
    }
    if result["distanceMm"] <= 1e-6:
        info["contact"] = True
        warnings.append("两网格最近距离为 0：表面接触或相交（本工具只报表面最近距离，不做体积求交）")
    return info


def _apply_pose_safe(mesh: mg.Mesh, pose, label: str) -> mg.Mesh:
    try:
        return mg.apply_pose(mesh, pose)
    except Exception as exc:
        _bad("%s 无效：%s" % (label, exc))


# ---------------------------------------------------------------- 壁厚（射线材质段）

def _axis_vector(spec, field: str = "direction"):
    table = {"x": [1.0, 0.0, 0.0], "y": [0.0, 1.0, 0.0], "z": [0.0, 0.0, 1.0]}
    if isinstance(spec, str):
        key = spec.strip().lower()
        sign = 1.0
        if key[:1] in ("+", "-"):
            sign = -1.0 if key[0] == "-" else 1.0
            key = key[1:]
        elif key[-1:] in ("+", "-"):
            sign = -1.0 if key[-1] == "-" else 1.0
            key = key[:-1]
        if key not in table:
            _bad('%s 必须是 "x"/"y"/"z"（可带 +/-）或 [x,y,z] 向量（收到 %r）' % (field, spec))
        vector = np.asarray(table[key], dtype=float) * sign
    else:
        try:
            vector = np.asarray(spec, dtype=float)
        except Exception:
            _bad("%s 必须是方向名或三个数字的向量" % field)
        if vector.shape != (3,) or not np.all(np.isfinite(vector)):
            _bad("%s 向量必须是三个有限数字" % field)
    length = float(np.linalg.norm(vector))
    if length <= 0:
        _bad("%s 必须是非零向量" % field)
    return vector / length


def _ray_spans(mesh: mg.Mesh, origin: np.ndarray, direction: np.ndarray,
               tolerance_mm: float, max_span_mm, label: str) -> dict:
    in_origin = np.asarray(origin, dtype=float)
    in_dir = np.asarray(direction, dtype=float)
    seed = np.array([0.0, 0.0, 1.0]) if abs(in_dir[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    u = np.cross(in_dir, seed)
    u = u / float(np.linalg.norm(u))
    v = np.cross(in_dir, u)

    watertight = mesh.watertight
    point_inside = mg.point_in_mesh(in_origin, mesh) if watertight else None

    def probe(offset) -> dict:
        off = u * offset[0] + v * offset[1]
        line_origin = in_origin + off
        ts, face_ids = mg.ray_hits(mesh, line_origin, in_dir)
        events = []
        dropped = 0
        if len(ts):
            hit_points = line_origin[None, :] + ts[:, None] * in_dir[None, :]
            normals = mesh.normals[face_ids]
            signs = normals @ in_dir
            order = np.argsort(ts, kind="stable")
            ts = ts[order]
            hit_points = hit_points[order]
            normals = normals[order]
            signs = signs[order]

            groups = [[0]]
            for i in range(1, len(ts)):
                if float(ts[i]) - float(ts[groups[-1][-1]]) <= tolerance_mm:
                    groups[-1].append(i)
                else:
                    groups.append([i])

            for group in groups:
                entering = [i for i in group if signs[i] < 0]
                exiting = [i for i in group if signs[i] > 0]
                net = len(entering) - len(exiting)
                if net == 0:
                    dropped += 1
                    continue
                side = entering if net > 0 else exiting
                normal = np.sum(normals[side], axis=0)
                length = float(np.linalg.norm(normal))
                events.append({
                    "kind": "enter" if net > 0 else "exit",
                    "t": float(np.mean(ts[side])),
                    "point": [float(x) for x in np.mean(hit_points[side], axis=0)],
                    "normal": [float(x) for x in (normal / length if length > 0 else normal)],
                })

        starts_inside = (events[0]["kind"] == "exit") if events else bool(point_inside)
        spans = []
        violations = []
        inside = starts_inside
        start_t = 0.0 if inside else None
        start_point = [float(x) for x in line_origin] if inside else None
        start_normal = None
        for event in events:
            if event["kind"] == "enter":
                if inside:
                    violations.append("two entering crossings in a row at t=%smm" % _round(event["t"], 3))
                inside, start_t, start_point, start_normal = True, event["t"], event["point"], event["normal"]
            else:
                if not inside:
                    violations.append("exiting crossing while already outside at t=%smm" % _round(event["t"], 3))
                    continue
                spans.append({
                    "part": label,
                    "enterMm": start_t,
                    "exitMm": event["t"],
                    "thicknessMm": event["t"] - start_t,
                    "atMm": (start_t + event["t"]) / 2.0,
                    "entryPoint": start_point,
                    "exitPoint": event["point"],
                    "entryNormal": start_normal,
                    "exitNormal": event["normal"],
                })
                inside, start_t, start_point, start_normal = False, None, None, None

        if point_inside and not events:
            violations.append("the start point is inside the solid but the ray found no crossings")
        if inside and not violations:
            violations.append("the ray is still inside material after its last crossing")
        return {
            "offset": offset,
            "spans": spans,
            "events": events,
            "startsInside": bool(starts_inside),
            "violations": violations,
            "dropped": dropped,
        }

    ring_1 = 1e-3
    ring_2 = 1e-2
    unit_ring = [(math.cos(k * math.pi / 6), math.sin(k * math.pi / 6)) for k in range(12)]
    candidates = [probe((0.0, 0.0))]
    for radius in (ring_1, ring_2):
        for dx, dy in unit_ring:
            candidates.append(probe((dx * radius, dy * radius)))

    clean = [candidate for candidate in candidates if not candidate["violations"]]
    pool = clean or candidates

    def same_answer(a: dict, b: dict) -> bool:
        if len(a["spans"]) != len(b["spans"]):
            return False
        if a["startsInside"] != b["startsInside"]:
            return False
        return all(
            abs(x["thicknessMm"] - y["thicknessMm"]) <= 1e-3 and abs(x["enterMm"] - y["enterMm"]) <= 1e-3
            for x, y in zip(a["spans"], b["spans"])
        )

    votes = []
    for i in pool:
        votes.append(sum(1 for j in pool if same_answer(i, j)))
    best_index = max(
        range(len(pool)),
        key=lambda i: (votes[i], -abs(pool[i]["offset"][0]) - abs(pool[i]["offset"][1])),
    )
    winner = pool[best_index]
    agreement = votes[best_index] / len(pool)
    nudged = float(np.hypot(winner["offset"][0], winner["offset"][1]))

    warnings = []
    if winner["dropped"]:
        warnings.append(
            "part %s: dropped %d zero-thickness crossing cluster(s) (a tangent ray, not a wall)"
            % (label, winner["dropped"])
        )
    if watertight and point_inside is not None and winner["startsInside"] != point_inside and nudged == 0:
        warnings.append(
            "part %s: the ray's first crossing says the start point is %s but the solid test says %s — "
            "treat this part's spans as unreliable"
            % (label, "inside" if winner["startsInside"] else "outside", "inside" if point_inside else "outside")
        )
    if winner["violations"]:
        warnings.append(
            "part %s: the inside/outside walk is inconsistent (%s) — no probe of this line was "
            "self-consistent, so every span here is suspect"
            % (label, "; ".join(winner["violations"]))
        )
    if agreement < 1.0 and not winner["violations"]:
        warnings.append(
            "part %s: only %d/%d probes of this line agree — the ray runs close to tangent to a surface, "
            "so the answer depends on a micron-scale offset. The reported spans come from the line "
            "displaced by %smm." % (label, votes[best_index], len(pool), _round(nudged, 3))
        )

    spans = winner["spans"]
    clipped = False
    if max_span_mm is not None:
        kept = []
        for span in spans:
            if span["enterMm"] > max_span_mm:
                clipped = True
                continue
            if span["exitMm"] > max_span_mm:
                span = dict(span, exitMm=max_span_mm, thicknessMm=max_span_mm - span["enterMm"], clipped=True)
                clipped = True
            kept.append(span)
        spans = kept

    return {
        "spans": spans,
        "crossings": winner["events"],
        "startsInside": bool(point_inside) if point_inside is not None else winner["startsInside"],
        "parityOdd": len(winner["events"]) % 2 == 1,
        "clipped": clipped,
        "nudgedMm": nudged,
        "probeAgreement": agreement,
        "warnings": warnings,
    }


def _measure_thickness(args: dict) -> dict:
    a_raw, b_raw = _mesh_pair(args)
    if a_raw in (None, ""):
        _bad("thickness 需要至少一个 STL 网格（meshA 或 meshes:[a] / [a,b]）")
    # 按 (路径, 组件选择器) 去重保序：同一 STL 可分别测两个不同 component
    entries = []
    for raw, selector in ((a_raw, _component_selector(args, "A")), (b_raw, _component_selector(args, "B"))):
        if raw in (None, ""):
            continue
        key = (os.path.abspath(os.path.expanduser(os.path.expandvars(str(raw).strip().strip('"')))), str(selector))
        if key not in entries:
            entries.append(key)
    if len(entries) > 2:
        _bad("thickness 最多同时测 2 个网格（收到 %d 个）" % len(entries))

    if args.get("from") is None:
        _bad("thickness 需要 from [x,y,z] 射线起点")
    origin = _vec3(args["from"], "from")
    if args.get("direction") is None:
        _bad('thickness 需要 direction（"+x"…"-z" 或 [x,y,z] 向量）')
    direction = _axis_vector(args["direction"], field="direction")
    tolerance = _positive_float(args.get("toleranceMm"), "toleranceMm", default=1e-6)
    max_span = _positive_float(args.get("maxSpanMm"), "maxSpanMm", default=None)

    warnings = []
    watertight = {}
    parts = {}
    for index, (raw, selector) in enumerate(entries):
        label = "ab"[index]
        mesh = _load(raw, "part %s" % label, selector)
        watertight[label] = bool(mesh.watertight)
        if not watertight[label]:
            warnings.append(
                "part %s is NOT watertight — every span computed on an open mesh is unreliable; "
                "fix the mesh before trusting this number" % label
            )
        parts[label] = _ray_spans(mesh, origin, direction, tolerance, max_span, label)
        warnings.extend(parts[label]["warnings"])
        if parts[label]["parityOdd"] and not parts[label]["startsInside"]:
            warnings.append(
                "part %s: an odd number of crossings (%d) — that cannot happen on a closed solid, "
                "so the ray is grazing an edge or the mesh is open"
                % (label, len(parts[label]["crossings"]))
            )

    spans = [span for label in parts for span in parts[label]["spans"]]
    spans.sort(key=lambda span: span["enterMm"])
    gaps = []
    for first, second in zip(spans, spans[1:]):
        gaps.append({
            "afterMm": first["exitMm"],
            "beforeMm": second["enterMm"],
            "gapMm": second["enterMm"] - first["exitMm"],
            "between": "same-part" if first["part"] == second["part"] else "%s→%s" % (first["part"], second["part"]),
        })

    def clean(span: dict) -> dict:
        cleaned = {
            "part": span["part"],
            "enterMm": _round(span["enterMm"], 3),
            "exitMm": _round(span["exitMm"], 3),
            "thicknessMm": _round(span["thicknessMm"], 3),
            "atMm": _round(span["atMm"], 3),
            "entryPoint": _r3v(span["entryPoint"]),
            "exitPoint": _r3v(span["exitPoint"]),
            "exitNormal": _r3v(span["exitNormal"]),
        }
        if span.get("clipped"):
            cleaned["clipped"] = True
        if span.get("entryNormal") is not None:
            cleaned["entryNormal"] = _r3v(span["entryNormal"])
        return cleaned

    if not spans:
        warnings.append(
            "the ray crosses no material — check `from` (was it meant to be inside the part?) "
            "and `direction` (is the axis the one you meant?). A ray lying exactly in a face plane "
            "or along an edge is undefined: nudge `from` by a fraction of a millimetre and try again"
        )

    return {
        "kind": "thickness",
        "direction": _r3v(direction),
        "from": _r3v(origin),
        "fromInsideSolid": any(parts[label]["startsInside"] for label in parts),
        "spans": [clean(span) for span in spans],
        "gaps": [
            {
                "afterMm": _round(gap["afterMm"], 3),
                "beforeMm": _round(gap["beforeMm"], 3),
                "gapMm": _round(gap["gapMm"], 3),
                "between": gap["between"],
            }
            for gap in gaps
        ],
        "thinnestSpanMm": _round(min((span["thicknessMm"] for span in spans), default=0.0), 3),
        "clipped": any(span.get("clipped") for span in spans),
        "nudgedMm": _round(max(parts[label]["nudgedMm"] for label in parts), 3),
        "probeAgreement": min(parts[label]["probeAgreement"] for label in parts),
        "watertightA": watertight.get("a", False),
        "watertightB": watertight.get("b"),
        "warnings": warnings,
    }


# ---------------------------------------------------------------- 最近点

def _parse_points(args: dict) -> np.ndarray:
    raw = args.get("points")
    if raw is None and args.get("point") is not None:
        raw = [args["point"]]
    if raw is None:
        _bad("closest 需要 points（[[x,y,z],…]）或 point（[x,y,z]）；两网格最近点请用 kind=\"gap\"")
    try:
        arr = np.asarray(raw, dtype=float)
    except Exception:
        _bad("points 必须是 [[x,y,z],…] 或 [x,y,z]")
    if arr.shape == (3,):
        arr = arr.reshape(1, 3)
    if arr.ndim != 2 or arr.shape[1] != 3 or arr.shape[0] == 0:
        _bad("points 必须是非空的 [[x,y,z],…] 或 [x,y,z]")
    if not np.all(np.isfinite(arr)):
        _bad("points 不能含 NaN/Inf")
    if arr.shape[0] > _MAX_CLOSEST_POINTS:
        _bad("closest 单次最多 %d 个查询点（收到 %d 个），请分批" % (_MAX_CLOSEST_POINTS, arr.shape[0]))
    return arr


def _measure_closest(args: dict) -> dict:
    raw_mesh = args.get("mesh")
    a_raw, b_raw = _mesh_pair(args)
    if raw_mesh in (None, ""):
        raw_mesh = a_raw
    if raw_mesh in (None, ""):
        _bad("closest 需要 mesh（或 meshA）与 points/point")

    # 没给查询点但给了两个网格：按两网格最近对处理（等价 gap，便于统一入口）。
    if args.get("points") is None and args.get("point") is None:
        if b_raw not in (None, ""):
            out = _gap(args)
            out["kind"] = "closest"
            out["mode"] = "mesh-mesh"
            return out
        _bad("closest 需要 points/point；或提供 meshA+meshB 做两网格最近点")

    mesh = _load(raw_mesh, "mesh", _component_selector(args, "A"))
    points = _parse_points(args)
    try:
        closest, dist, face_ids = mg.closest_points_to_mesh(points, mesh)
    except mg.MeshError as exc:
        _bad(str(exc))

    results = []
    for i in range(len(points)):
        results.append({
            "point": _r4v(points[i]),
            "closestPoint": _r4v(closest[i]),
            "distanceMm": _round(dist[i], 4),
            "faceId": int(face_ids[i]),
        })
    return {
        "kind": "closest",
        "mesh": mesh.path,
        "count": int(len(points)),
        "minDistanceMm": _round(float(np.min(dist)), 4),
        "results": results,
        "watertight": bool(mesh.watertight),
    }


# ---------------------------------------------------------------- 两点距离 / 整体统计 / 截面

def _jsonable(obj, digits: int = 4):
    """把 numpy 数组/标量转成可 JSON 序列化结构，浮点按 digits 四舍五入。"""
    if isinstance(obj, dict):
        return {k: _jsonable(v, digits) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v, digits) for v in obj]
    if isinstance(obj, np.ndarray):
        return [_jsonable(v, digits) for v in obj.tolist()]
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        val = float(obj)
        if not math.isfinite(val):
            return None
        rounded = round(val, digits)
        return 0.0 if rounded == 0 else rounded
    return obj


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _measure_distance(args: dict) -> dict:
    raw_a = args.get("pointA")
    raw_b = args.get("pointB")
    if raw_a is None or raw_b is None:
        pts = args.get("points")
        if isinstance(pts, (list, tuple)) and len(pts) == 2:
            raw_a, raw_b = pts[0], pts[1]
    if raw_a is None or raw_b is None:
        _bad("distance 需要 pointA 和 pointB 两个 [x,y,z] 点（或 points 恰好两个点）")
    pa = _vec3(raw_a, "pointA")
    pb = _vec3(raw_b, "pointB")
    delta = pb - pa
    dist = float(np.linalg.norm(delta))
    return {
        "kind": "distance",
        "pointA": _r4v(pa),
        "pointB": _r4v(pb),
        "deltaMm": _r4v(delta),
        "absoluteDeltaMm": _r4v(np.abs(delta)),
        "distanceMm": _round(dist, 4),
        "midpointMm": _r4v((pa + pb) / 2.0),
    }


def _measure_part(args: dict) -> dict:
    raw_mesh = args.get("mesh")
    if raw_mesh in (None, ""):
        a_raw, _b_raw = _mesh_pair(args)
        raw_mesh = a_raw
    if raw_mesh in (None, ""):
        _bad("part 需要 mesh（或 meshA/meshes[0]）STL 路径")
    mesh = _load(raw_mesh, "mesh", _component_selector(args, "A"))
    stats = mg.part_stats(mesh)
    warnings = []
    if not stats["watertight"]:
        warnings.append(
            "网格不水密（%d 条边界边、%d 条非流形边），genus 不可定义；体积/质心按有向四面体累计仅供参考"
            % (stats["boundaryEdgeCount"], stats["nonManifoldEdgeCount"])
        )
    elif stats["genus"] is None:
        warnings.append("网格水密但 Euler 特征不是闭合可定向曲面的偶数形式，genus 不可定义")
    out = {"kind": "part", "mesh": mesh.path, "warnings": warnings}
    out.update(_component_fields(mesh))
    out.update(_jsonable(stats, 4))
    return out


def _measure_section(args: dict) -> dict:
    raw_mesh = args.get("mesh")
    if raw_mesh in (None, ""):
        a_raw, _b_raw = _mesh_pair(args)
        raw_mesh = a_raw
    if raw_mesh in (None, ""):
        _bad("section 需要 mesh（或 meshA/meshes[0]）STL 路径")
    mesh = _load(raw_mesh, "mesh", _component_selector(args, "A"))
    raw_normal = args.get("planeNormal")
    if raw_normal is None:
        raw_normal = args.get("sectionNormal") if args.get("sectionNormal") is not None else args.get("normal")
    if raw_normal is None:
        _bad("section 需要 planeNormal（截面法向 [x,y,z]，非零向量）")
    raw_point = args.get("planePoint")
    if raw_point is None:
        raw_point = args.get("sectionPoint")
    if raw_point is None:
        raw_point = args.get("planeOrigin")
    point = np.zeros(3, dtype=float) if raw_point is None else _vec3(raw_point, "planePoint")
    normal = _vec3(raw_normal, "planeNormal")
    if float(np.linalg.norm(normal)) <= 1e-12:
        _bad("planeNormal 不能为零向量")
    include_svg = _truthy(args.get("includeSvg")) or _truthy(args.get("svg"))
    try:
        res = mg.section_mesh(mesh, point, normal, include_svg=include_svg)
    except mg.MeshError as exc:
        _bad(str(exc))
    out = _jsonable(res, 4)
    out["kind"] = "section"
    out["mesh"] = mesh.path
    out.update(_component_fields(mesh))
    out["watertight"] = bool(mesh.watertight)
    return out


# ---------------------------------------------------------------- 统一入口

@op
def measure(args: dict) -> dict:
    """统一测量入口：kind=angle（角度/两直线）/gap（两 STL 间隙）/thickness（射线方向壁厚/跨件间隙）/closest（点到网格最近点）/distance（两点距离）/part（网格体积/面积/质心/水密/genus）/section（平面截面闭合环/孔/面积/周长/可选 SVG）。离线只读 STL，不连 SolidWorks。"""
    if not isinstance(args, dict):
        _bad("参数必须是对象")
    kind = str(args.get("kind") or args.get("action") or "").strip().lower()
    if kind not in ("angle", "gap", "thickness", "closest", "distance", "part", "section"):
        _bad('kind 必填，可选 "angle" | "gap" | "thickness" | "closest" | "distance" | "part" | "section"（收到 %r）' % (args.get("kind"),))
    if kind == "angle":
        return _measure_angle(args)
    if kind == "gap":
        return _gap(args)
    if kind == "thickness":
        return _measure_thickness(args)
    if kind == "distance":
        return _measure_distance(args)
    if kind == "part":
        return _measure_part(args)
    if kind == "section":
        return _measure_section(args)
    return _measure_closest(args)