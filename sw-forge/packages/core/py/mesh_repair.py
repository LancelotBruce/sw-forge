# -*- coding: utf-8 -*-
"""mesh_repair —— 离线三角网格修复内核（只依赖 numpy 与 mesh_geom）。

面向 3D 打印前处理与网格互操作：
  - 顶点焊接（容差可配）与退化面清理；
  - 重复三角面去除（无向顶点三元组相同）；
  - 法线统一与朝外定向（逐壳体连通定向 + 闭合壳体积朝外 + 嵌套内腔壳反向）；
  - 边界环补洞（按边界最大边数限制，小洞直接补面、大洞用中心扇形补）；
  - 边折叠减面（只折叠流形内部边，保持流形与朝向；目标面数不可达时如实报告）；
  - 修复前后统一走 mesh_geom.part_stats / topology_stats 口径输出报告。

本模块不解析文件格式、不写盘；格式读写由 op 层复用 ref_analysis / mesh_io_extra。
"""

from __future__ import annotations

import heapq
import math

import numpy as np

import mesh_geom as mg

DEFAULT_WELD_TOL_MM = 1e-5
_AREA_EPS = 1e-12
_VOLUME_EPS = 1e-9


class MeshRepairError(ValueError):
    """网格修复输入或修复过程错误。"""


def _round4(value):
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return value


def _round_vec(values, digits=4):
    return [round(float(v), digits) for v in values]


def _unique_point_count(flat: np.ndarray, tol: float) -> int:
    if not len(flat):
        return 0
    keys = np.round(flat / float(tol)).astype(np.int64)
    return int(len(np.unique(keys, axis=0)))


def summarize_mesh(triangles, weld_tol: float = DEFAULT_WELD_TOL_MM) -> dict:
    """按 mesh_geom.part_stats 口径汇总修复前后统计（含 facets / points 及拓扑）。"""
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    raw_facets = int(len(tris))
    if raw_facets == 0:
        return {
            "facets": 0,
            "points": 0,
            "watertight": False,
            "boundaryEdges": 0,
            "nonManifoldEdges": 0,
            "shells": 0,
            "genus": None,
            "volumeMm3": 0.0,
            "surfaceAreaMm2": 0.0,
            "signedVolumeMm3": 0.0,
            "bboxMinMm": None,
            "bboxMaxMm": None,
            "sizeMm": None,
        }
    flat = tris.reshape(-1, 3)
    points_count = _unique_point_count(flat, weld_tol)
    bbox_min = _round_vec(flat.min(axis=0))
    bbox_max = _round_vec(flat.max(axis=0))
    size = _round_vec(flat.max(axis=0) - flat.min(axis=0))
    try:
        mesh = mg.Mesh(tris)
        stats = mg.part_stats(mesh)
        filtered = mesh.triangles
        signed_volume = float(np.sum(np.einsum(
            "ij,ij->i", filtered[:, 0], np.cross(filtered[:, 1], filtered[:, 2])
        )) / 6.0)
        return {
            "facets": raw_facets,
            "effectiveFacets": int(stats["triangleCount"]),
            "points": points_count,
            "watertight": bool(stats["watertight"]),
            "boundaryEdges": int(stats["boundaryEdgeCount"]),
            "nonManifoldEdges": int(stats["nonManifoldEdgeCount"]),
            "shells": int(stats["shellCount"]),
            "genus": stats["genus"],
            "volumeMm3": _round4(stats["volumeMm3"]),
            "surfaceAreaMm2": _round4(stats["surfaceAreaMm2"]),
            "signedVolumeMm3": _round4(signed_volume),
            "bboxMinMm": bbox_min,
            "bboxMaxMm": bbox_max,
            "sizeMm": size,
        }
    except mg.MeshError:
        # 全是退化面时仍给出原始计数，拓扑字段不可用
        return {
            "facets": raw_facets,
            "effectiveFacets": 0,
            "points": points_count,
            "watertight": False,
            "boundaryEdges": 0,
            "nonManifoldEdges": 0,
            "shells": 0,
            "genus": None,
            "volumeMm3": 0.0,
            "surfaceAreaMm2": 0.0,
            "signedVolumeMm3": 0.0,
            "bboxMinMm": bbox_min,
            "bboxMaxMm": bbox_max,
            "sizeMm": size,
        }


def _weld(triangles: np.ndarray, tol: float):
    """按容差焊接顶点，返回 (points, faces, info)。"""
    flat = triangles.reshape(-1, 3)
    keys = np.round(flat / float(tol)).astype(np.int64)
    _, first, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    points = flat[first].astype(np.float64)
    faces = inverse.reshape(-1, 3).astype(np.int64)
    info = {
        "inputVertexRefs": int(len(flat)),
        "weldedPoints": int(len(points)),
        "duplicateVertexRefsMerged": int(len(flat) - len(points)),
    }
    return points, faces, info


def _face_areas(points: np.ndarray, faces: np.ndarray) -> np.ndarray:
    if not len(faces):
        return np.zeros((0,), dtype=np.float64)
    a, b, c = points[faces[:, 0]], points[faces[:, 1]], points[faces[:, 2]]
    return 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)


def _dedupe_faces(faces: np.ndarray):
    if not len(faces):
        return faces, 0
    order = np.sort(faces, axis=1)
    _, first = np.unique(order, axis=0, return_index=True)
    first = np.sort(first)
    removed = int(len(faces) - len(first))
    if removed:
        faces = faces[first]
    return faces, removed


def _signed_volume(points: np.ndarray, faces: np.ndarray) -> float:
    if not len(faces):
        return 0.0
    tris = points[faces]
    vals = np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2]))
    return float(np.sum(vals) / 6.0)


def _component_is_closed(faces: np.ndarray) -> bool:
    if not len(faces):
        return False
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]], axis=0)
    edges.sort(axis=1)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    return bool(len(counts) and np.all(counts == 2))


def _orient_and_outward(points: np.ndarray, faces: np.ndarray) -> dict:
    """统一朝向并让实体壳朝外、奇嵌套（内腔）壳反向。"""
    faces = faces.copy()
    before = faces.copy()
    n_faces = len(faces)
    if n_faces == 0:
        return {"faces": faces, "normalsFlipped": 0, "orientationConflicts": 0,
                "shellCount": 0, "nestedShellsReversed": 0}

    edge_map = {}
    for fi, (a, b, c) in enumerate(faces):
        for u, v in ((a, b), (b, c), (c, a)):
            key = (int(u), int(v)) if u < v else (int(v), int(u))
            direction = 1 if u < v else -1
            edge_map.setdefault(key, []).append((fi, direction))

    adjacency = [[] for _ in range(n_faces)]
    for entries in edge_map.values():
        if len(entries) == 2:
            (fi, di), (fj, dj) = entries
            same_dir = (di == dj)
            adjacency[fi].append((fj, same_dir))
            adjacency[fj].append((fi, same_dir))

    flip = np.zeros(n_faces, dtype=bool)
    seen = np.zeros(n_faces, dtype=bool)
    conflicts = 0
    for start in range(n_faces):
        if seen[start]:
            continue
        seen[start] = True
        stack = [start]
        while stack:
            fi = stack.pop()
            for fj, same_dir in adjacency[fi]:
                want = bool(flip[fi] ^ same_dir)
                if not seen[fj]:
                    seen[fj] = True
                    flip[fj] = want
                    stack.append(fj)
                elif bool(flip[fj]) != want:
                    conflicts += 1
    if np.any(flip):
        faces[flip] = faces[flip][:, [0, 2, 1]]

    parent = list(range(n_faces))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # 同一无向边上的所有面归入同一连通块（含非流形边）
    for entries in edge_map.values():
        if len(entries) > 1:
            base = entries[0][0]
            for fj, _ in entries[1:]:
                union(base, fj)

    comps = {}
    for fi in range(n_faces):
        comps.setdefault(find(fi), []).append(fi)

    nested_reversed = 0
    closed_shells = []
    for root, idxs in comps.items():
        idx_arr = np.asarray(idxs, dtype=np.int64)
        sv = _signed_volume(points, faces[idx_arr])
        if sv < -_VOLUME_EPS:
            faces[idx_arr] = faces[idx_arr][:, [0, 2, 1]]
            sv = -sv
        if _component_is_closed(faces[idx_arr]):
            closed_shells.append((root, idx_arr))

    # 闭合壳嵌套判定：奇嵌套（内腔）应反向，使整个网格有向体积为外壳减内腔
    shell_meshes = []
    for root, idxs in closed_shells:
        try:
            shell_meshes.append((root, idxs, mg.Mesh(points[faces[idxs]])))
        except mg.MeshError:
            shell_meshes.append((root, idxs, None))
    for i, (_root_i, idxs_i, _mesh_i) in enumerate(shell_meshes):
        if len(shell_meshes) < 2:
            break
        probe = points[faces[idxs_i[0], 0]]
        depth = 0
        for j, (_root_j, _idxs_j, mesh_j) in enumerate(shell_meshes):
            if i == j or mesh_j is None:
                continue
            try:
                inside = mg.point_in_mesh(probe, mesh_j)
            except Exception:  # noqa: BLE001
                inside = False
            if inside:
                depth += 1
        if depth % 2 == 1:
            faces[idxs_i] = faces[idxs_i][:, [0, 2, 1]]
            nested_reversed += len(idxs_i)

    flipped = int(np.sum(np.any(faces != before, axis=1)))
    return {
        "faces": faces,
        "normalsFlipped": flipped,
        "orientationConflicts": int(conflicts),
        "shellCount": len(comps),
        "nestedShellsReversed": int(nested_reversed),
    }


def _fill_holes(points: np.ndarray, faces: np.ndarray, max_edges: int):
    """按边界最大边数补洞。返回 (points, faces, info)。"""
    info = {
        "holesFound": 0,
        "holesFilled": 0,
        "holesSkipped": 0,
        "trianglesAddedByFill": 0,
        "verticesAddedByFill": 0,
        "fillSkippedReasons": [],
    }
    if max_edges <= 0 or not len(faces):
        return points, faces, info

    directed = {}
    undirected = {}
    for a, b, c in faces:
        for u, v in ((int(a), int(b)), (int(b), int(c)), (int(c), int(a))):
            directed[(u, v)] = directed.get((u, v), 0) + 1
            key = (u, v) if u < v else (v, u)
            undirected[key] = undirected.get(key, 0) + 1

    boundary = []
    for (u, v), cnt in directed.items():
        if cnt != 1 or directed.get((v, u), 0) != 0:
            continue
        key = (u, v) if u < v else (v, u)
        if undirected.get(key) == 1:
            boundary.append((u, v))
    if not boundary:
        return points, faces, info

    edge_set = set(boundary)
    next_map = {}
    branching = False
    for u, v in boundary:
        if u in next_map and next_map[u] != v:
            branching = True
        next_map[u] = v
    if branching:
        info["fillSkippedReasons"].append("边界边分叉，无法稳定追踪边界环")
        info["holesSkipped"] = 1
        return points, faces, info

    visited = set()
    loops = []
    malformed = 0
    for u, v in boundary:
        if (u, v) in visited:
            continue
        loop = []
        cur = u
        start = u
        ok = True
        while True:
            nxt = next_map.get(cur)
            if nxt is None or (cur, nxt) not in edge_set:
                ok = False
                break
            visited.add((cur, nxt))
            loop.append(cur)
            cur = nxt
            if cur == start:
                break
            if len(loop) > len(boundary):
                ok = False
                break
        if ok and len(loop) >= 3:
            loops.append(loop)
        else:
            malformed += 1
    info["holesFound"] = int(len(loops) + malformed)
    if malformed:
        info["fillSkippedReasons"].append("有 %d 条边界链无法闭合，已跳过" % malformed)
        info["holesSkipped"] += malformed

    pts = points
    out_faces = [tuple(int(x) for x in f) for f in faces]
    for loop in loops:
        n = len(loop)
        if n > max_edges:
            info["holesSkipped"] += 1
            info["fillSkippedReasons"].append("边界环 %d 边超过 fillHoles=%d" % (n, max_edges))
            continue
        if n == 3:
            # 边界方向 v0->v1->v2->v0，补面反向走边
            out_faces.append((loop[0], loop[2], loop[1]))
            info["trianglesAddedByFill"] += 1
        else:
            center = np.mean(pts[np.asarray(loop, dtype=np.int64)], axis=0)
            c_idx = int(len(pts))
            pts = np.vstack([pts, center.reshape(1, 3)])
            for i in range(n):
                a = loop[i]
                b = loop[(i + 1) % n]
                out_faces.append((c_idx, b, a))
            info["trianglesAddedByFill"] += n
            info["verticesAddedByFill"] += 1
        info["holesFilled"] += 1

    if not out_faces:
        return pts, faces, info
    return pts, np.asarray(out_faces, dtype=np.int64), info


def _decimate(points: np.ndarray, faces: np.ndarray, target_facets: int):
    """流形边折叠减面：返回 (points, faces, info)。"""
    pts = np.asarray(points, dtype=np.float64).copy()
    f_list = [tuple(int(x) for x in f) for f in faces]
    info = {
        "targetFacets": int(target_facets),
        "targetReached": False,
        "collapsedEdges": 0,
        "facetsRemovedByDecimate": 0,
        "verticesRemovedByDecimate": 0,
    }
    active = len(f_list)
    if active <= target_facets:
        info["targetReached"] = True
        return pts, faces, info
    if target_facets < 4:
        target_facets = 4

    n_pts = len(pts)
    vfaces = [set() for _ in range(n_pts)]
    for fi, (a, b, c) in enumerate(f_list):
        vfaces[a].add(fi)
        vfaces[b].add(fi)
        vfaces[c].add(fi)
    version = [0] * n_pts
    heap = []
    seen_edges = set()
    for a, b, c in f_list:
        for u, v in ((a, b), (b, c), (c, a)):
            if u > v:
                u, v = v, u
            key = (u, v)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            d = pts[u] - pts[v]
            heapq.heappush(heap, (float(d @ d), u, v, 0, 0))

    alive = [True] * active
    collapsed = 0

    while active > target_facets and heap:
        _d2, u, v, vu, vv = heapq.heappop(heap)
        if version[u] != vu or version[v] != vv:
            continue
        if not vfaces[u] or not vfaces[v]:
            continue
        shared = [fi for fi in (vfaces[u] & vfaces[v]) if alive[fi]]
        if len(shared) != 2:
            continue
        opps = []
        bad_shared = False
        for fi in shared:
            tri = f_list[fi]
            if u not in tri or v not in tri:
                bad_shared = True
                break
            op = [w for w in tri if w != u and w != v]
            if len(op) != 1:
                bad_shared = True
                break
            opps.append(int(op[0]))
        if bad_shared or len(opps) != 2 or opps[0] == opps[1]:
            continue

        neigh_u = set()
        for fi in vfaces[u]:
            if alive[fi]:
                neigh_u.update(f_list[fi])
        neigh_u.discard(u)
        neigh_u.discard(v)
        neigh_v = set()
        for fi in vfaces[v]:
            if alive[fi]:
                neigh_v.update(f_list[fi])
        neigh_v.discard(u)
        neigh_v.discard(v)
        if (neigh_u & neigh_v) != set(opps):
            continue

        mid = (pts[u] + pts[v]) * 0.5
        ok = True
        for fi in list(vfaces[v]):
            if not alive[fi]:
                continue
            tri = f_list[fi]
            if u in tri:
                continue
            old_a, old_b, old_c = pts[tri[0]], pts[tri[1]], pts[tri[2]]
            old_n = np.cross(old_b - old_a, old_c - old_a)
            new_pts = []
            for vi in tri:
                if vi == v:
                    new_pts.append(mid)
                else:
                    new_pts.append(pts[vi])
            new_n = np.cross(new_pts[1] - new_pts[0], new_pts[2] - new_pts[0])
            if float(np.linalg.norm(new_n)) <= 1e-12:
                ok = False
                break
            if float(np.dot(old_n, new_n)) <= 0.0:
                ok = False
                break
        if not ok:
            continue

        for fi in list(vfaces[v]):
            if not alive[fi]:
                vfaces[v].discard(fi)
                continue
            tri = f_list[fi]
            if u in tri:
                alive[fi] = False
                active -= 1
                for x in tri:
                    vfaces[x].discard(fi)
            else:
                new_tri = tuple(u if x == v else x for x in tri)
                if len(set(new_tri)) != 3:
                    alive[fi] = False
                    active -= 1
                    for x in tri:
                        vfaces[x].discard(fi)
                    continue
                f_list[fi] = new_tri
                vfaces[v].discard(fi)
                vfaces[u].add(fi)
        pts[u] = mid
        vfaces[v].clear()
        version[u] += 1
        version[v] += 1
        collapsed += 1

        nbrs = set()
        for fi in vfaces[u]:
            if alive[fi]:
                nbrs.update(f_list[fi])
        nbrs.discard(u)
        for w in nbrs:
            a, b = (u, w) if u < w else (w, u)
            d = pts[a] - pts[b]
            heapq.heappush(heap, (float(d @ d), a, b, version[a], version[b]))

    kept = [fi for fi, is_alive in enumerate(alive) if is_alive]
    used = sorted({x for fi in kept for x in f_list[fi]})
    mapping = {old: new for new, old in enumerate(used)}
    new_faces = np.asarray([[mapping[x] for x in f_list[fi]] for fi in kept], dtype=np.int64)
    new_points = pts[used] if used else np.zeros((0, 3), dtype=np.float64)
    info["collapsedEdges"] = int(collapsed)
    info["facetsRemovedByDecimate"] = int(len(faces) - len(new_faces))
    info["verticesRemovedByDecimate"] = int(len(points) - len(new_points))
    info["targetReached"] = bool(len(new_faces) <= target_facets)
    if not info["targetReached"]:
        info["note"] = "可折叠的流形内部边已用尽，未达到 targetFacets（%d > %d）" % (
            len(new_faces), target_facets)
    return new_points, new_faces, info


def repair_triangles(triangles, *, weld_tol_mm: float = DEFAULT_WELD_TOL_MM,
                     dedupe: bool = True, fix_normals: bool = True,
                     fill_holes: int = 0, target_facets: int = 0) -> dict:
    """修复单个三角网格组件，返回 {triangles, changes, warnings}。"""
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    if len(tris) == 0:
        raise MeshRepairError("网格没有三角面")
    try:
        weld_tol = float(weld_tol_mm)
    except (TypeError, ValueError):
        raise MeshRepairError("weldTolMm 必须是正数")
    if not math.isfinite(weld_tol) or weld_tol <= 0:
        raise MeshRepairError("weldTolMm 必须是正数")

    points, faces, weld_info = _weld(tris, weld_tol)
    changes = dict(weld_info)
    changes["inputFacets"] = int(len(tris))

    # 去掉顶点索引重复的面与零面积面（修复几何的前提）
    duplicate_index = (
        (faces[:, 0] == faces[:, 1])
        | (faces[:, 1] == faces[:, 2])
        | (faces[:, 0] == faces[:, 2])
    )
    areas = _face_areas(points, faces)
    collinear = areas <= _AREA_EPS
    bad = duplicate_index | collinear
    changes["degenerateFacetsRemoved"] = int(np.sum(bad))
    if np.any(bad):
        faces = faces[~bad]

    if dedupe:
        faces, dup_faces = _dedupe_faces(faces)
    else:
        dup_faces = 0
    changes["duplicateFacetsRemoved"] = int(dup_faces)

    warnings = []
    if not len(faces):
        raise MeshRepairError("修复后没有剩余三角面（输入可能全是退化面）")

    if fix_normals:
        orient = _orient_and_outward(points, faces)
        faces = orient["faces"]
        changes["normalsFlipped"] = int(orient["normalsFlipped"])
        changes["orientationConflicts"] = int(orient["orientationConflicts"])
        changes["nestedShellsReversed"] = int(orient["nestedShellsReversed"])
        if orient["orientationConflicts"]:
            warnings.append("存在 %d 处相邻面朝向冲突（非流形/不可定向边），已按尽量一致处理" %
                            orient["orientationConflicts"])
    else:
        changes["normalsFlipped"] = 0

    fill_info = {
        "holesFound": 0, "holesFilled": 0, "holesSkipped": 0,
        "trianglesAddedByFill": 0, "verticesAddedByFill": 0,
        "fillSkippedReasons": [],
    }
    if fill_holes and int(fill_holes) > 0:
        points, faces, fill_info = _fill_holes(points, faces, int(fill_holes))
        changes.update({
            "holesFound": fill_info["holesFound"],
            "holesFilled": fill_info["holesFilled"],
            "holesSkipped": fill_info["holesSkipped"],
            "trianglesAddedByFill": fill_info["trianglesAddedByFill"],
            "verticesAddedByFill": fill_info["verticesAddedByFill"],
        })
        if fill_info["fillSkippedReasons"]:
            warnings.extend(fill_info["fillSkippedReasons"])
    else:
        changes.update({
            "holesFound": 0, "holesFilled": 0, "holesSkipped": 0,
            "trianglesAddedByFill": 0, "verticesAddedByFill": 0,
        })

    dec_info = {
        "targetFacets": int(target_facets or 0), "targetReached": True,
        "collapsedEdges": 0, "facetsRemovedByDecimate": 0,
        "verticesRemovedByDecimate": 0,
    }
    if target_facets and int(target_facets) > 0 and len(faces) > int(target_facets):
        points, faces, dec_info = _decimate(points, faces, int(target_facets))
        changes.update({
            "decimateTargetFacets": dec_info["targetFacets"],
            "decimateTargetReached": dec_info["targetReached"],
            "collapsedEdges": dec_info["collapsedEdges"],
            "facetsRemovedByDecimate": dec_info["facetsRemovedByDecimate"],
            "verticesRemovedByDecimate": dec_info["verticesRemovedByDecimate"],
        })
        if not dec_info["targetReached"]:
            warnings.append(dec_info.get("note") or "减面未达到 targetFacets")
    else:
        changes.update({
            "decimateTargetFacets": int(target_facets or 0),
            "decimateTargetReached": True,
            "collapsedEdges": 0,
            "facetsRemovedByDecimate": 0,
            "verticesRemovedByDecimate": 0,
        })

    if not len(faces):
        raise MeshRepairError("修复后没有剩余三角面（减面过度或输入无效）")
    out_tris = points[faces].astype(np.float64)
    # 结果拓扑提示（不抛错，调用方读 after 字段自行判断）
    try:
        after_mesh = mg.Mesh(out_tris)
        if not after_mesh.watertight:
            warnings.append("修复后仍非严格水密（可能存在未补的大洞、非流形边或开放边界）")
    except mg.MeshError as exc:
        warnings.append("修复后网格无法通过几何内核检查：%s" % exc)

    return {"triangles": out_tris, "changes": changes, "warnings": warnings}