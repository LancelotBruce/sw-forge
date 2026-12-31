# -*- coding: utf-8 -*-
"""
mesh_geom —— D3 测量用的轻量 STL 几何内核（只依赖 numpy，不依赖 trimesh）。

口径：
  - 只解析 STL（二进制/ASCII），三角面按原始坐标计算；零面积面剔除。
  - 点到三角网格的最近点：三角形内部做正交投影，边界取三条线段的最近点，
    对每个查询点取全局最小，精确而非采样近似。
  - 网格-网格最近对：沿用 harness `mesh-vertex-exact` 口径——两侧顶点分别
    投影到对方表面取全局最小（最多每侧 20000 个顶点，AABB 下界剪枝）。
  - 水密判定：按 1e-5 mm 焊接顶点后，每条无向边恰好出现 2 次（严格流形）。
  - 射线求交用 Möller–Trumbore；厚度测量沿用 harness 的 25 探针投票与
    交叉聚类，避免射线落在三角面接缝/顶点上时静默漏交。
"""

from __future__ import annotations

import math
import os
import struct

import numpy as np

_MAX_QUERY_POINTS = 20000
_WELD_SCALE = 1e5


class MeshError(ValueError):
    """STL 读取或网格几何输入有误。"""


def _read_stl_triangles(path: str) -> np.ndarray:
    if not os.path.isfile(path):
        raise MeshError("STL 文件不存在：%s" % path)
    with open(path, "rb") as fh:
        raw = fh.read()
    if len(raw) < 15:
        raise MeshError("STL 文件过短：%s" % path)

    count = struct.unpack_from("<I", raw, 80)[0] if len(raw) >= 84 else -1
    expected = 84 + count * 50 if count >= 0 else -1
    is_binary = (
        count >= 0
        and expected > 0
        and (len(raw) == expected or (len(raw) > expected and raw[:5].lower() != b"solid"))
    )

    if not is_binary:
        text = raw.decode("utf-8", errors="ignore")
        coords = []
        for line in text.splitlines():
            parts = line.strip().split()
            if len(parts) >= 4 and parts[0].lower() == "vertex":
                try:
                    coords.append((float(parts[1]), float(parts[2]), float(parts[3])))
                except ValueError:
                    continue
        if coords and len(coords) % 3 == 0:
            return np.asarray(coords, dtype=np.float64).reshape(-1, 3, 3)
        if not is_binary:
            # 有二进制头但长度不严格相符时，再按二进制尝试一次（部分导出器带尾巴）。
            if len(raw) >= 84 and count > 0 and len(raw) >= expected:
                pass
            else:
                raise MeshError("无法解析 STL（既不是有效的 ASCII，也不是完整的二进制）：%s" % path)

    if len(raw) < 84 + count * 50:
        raise MeshError("二进制 STL 被截断：%s" % path)
    dtype = np.dtype([("normal", "<3f4"), ("vertices", "<9f4"), ("attr", "<u2")])
    records = np.frombuffer(raw, dtype=dtype, count=count, offset=84)
    return records["vertices"].reshape(count, 3, 3).astype(np.float64)


class Mesh:
    """三角网格（三角形数组 + 派生量缓存）。"""

    def __init__(self, triangles, path: str = ""):
        tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
        if tris.shape[0] == 0:
            raise MeshError("STL 内没有三角面：%s" % (path or "<memory>"))
        e1 = tris[:, 1] - tris[:, 0]
        e2 = tris[:, 2] - tris[:, 0]
        normals = np.cross(e1, e2)
        lengths = np.linalg.norm(normals, axis=1)
        keep = lengths > 1e-12
        if not np.any(keep):
            raise MeshError("STL 内三角面全部退化：%s" % (path or "<memory>"))
        self.triangles = tris[keep]
        normals = normals[keep]
        lengths = lengths[keep]
        self.normals = normals / lengths[:, None]
        self.path = path
        self.triangle_count = int(self.triangles.shape[0])

        flat = self.triangles.reshape(-1, 3)
        self.bounds = np.array([flat.min(axis=0), flat.max(axis=0)], dtype=np.float64)

        # 1e-5 mm 焊接顶点，既用于水密判定，也用于网格-网格最近对的查询顶点。
        keys = np.round(flat * _WELD_SCALE).astype(np.int64)
        _, first_index, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
        welded = flat[first_index]
        mapped = inverse.reshape(-1, 3)
        good = (mapped[:, 0] != mapped[:, 1]) & (mapped[:, 1] != mapped[:, 2]) & (mapped[:, 0] != mapped[:, 2])
        self._welded_faces = mapped[good].astype(np.int64)
        used = np.unique(self._welded_faces) if self._welded_faces.size else np.array([], dtype=np.int64)
        self.vertices = welded[used] if used.size else np.empty((0, 3), dtype=np.float64)
        self._watertight = None
        self._cluster_index = None
        self._proj_grids = {}

    @property
    def watertight(self) -> bool:
        if self._watertight is None:
            faces = self._welded_faces
            if faces.size == 0:
                self._watertight = False
            else:
                edges = np.concatenate(
                    [faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]], axis=0
                )
                edges.sort(axis=1)
                _, counts = np.unique(edges, axis=0, return_counts=True)
                self._watertight = bool(len(counts) > 0 and np.all(counts == 2))
        return self._watertight


def load_stl(path: str) -> Mesh:
    return Mesh(_read_stl_triangles(path), path)


def _closest_on_chunk(points: np.ndarray, triangles: np.ndarray):
    """points (N,3) × triangles (M,3,3) → 最近点 (N,M,3) 与距离平方 (N,M)。"""
    a = triangles[:, 0, :]
    b = triangles[:, 1, :]
    c = triangles[:, 2, :]
    p = points[:, None, :]
    a_b = a[None, :, :]
    b_b = b[None, :, :]
    c_b = c[None, :, :]

    # 三条边分别求最近点，取最近者作为边界候选。
    best = None
    best_d2 = None
    for start, end in ((a_b, b_b), (b_b, c_b), (c_b, a_b)):
        ab = end - start
        denom = np.maximum(np.sum(ab * ab, axis=2), 1e-30)
        t = np.clip(np.sum((p - start) * ab, axis=2) / denom, 0.0, 1.0)
        q = start + t[..., None] * ab
        d2 = np.sum((p - q) ** 2, axis=2)
        if best is None:
            best, best_d2 = q, d2
        else:
            better = d2 < best_d2
            best = np.where(better[..., None], q, best)
            best_d2 = np.where(better, d2, best_d2)

    # 三角形内部：正交投影到平面，重心坐标在三角形内时采用。
    e0 = b_b - a_b
    e1 = c_b - a_b
    d00 = np.sum(e0 * e0, axis=2)
    d01 = np.sum(e0 * e1, axis=2)
    d11 = np.sum(e1 * e1, axis=2)
    rel = p - a_b
    d20 = np.sum(rel * e0, axis=2)
    d21 = np.sum(rel * e1, axis=2)
    denom = d00 * d11 - d01 * d01
    valid = np.abs(denom) > 1e-18
    safe = np.where(valid, denom, 1.0)
    v = (d11 * d20 - d01 * d21) / safe
    w = (d00 * d21 - d01 * d20) / safe
    inside = valid & (v >= -1e-9) & (w >= -1e-9) & ((v + w) <= 1.0 + 1e-9)
    proj = a_b + v[..., None] * e0 + w[..., None] * e1
    d2_proj = np.sum((p - proj) ** 2, axis=2)
    best = np.where(inside[..., None], proj, best)
    best_d2 = np.where(inside, d2_proj, best_d2)
    return best, best_d2


_CLUSTER_INDEX_MIN_TRIS = 2500


def _mesh_cluster_index(mesh: Mesh):
    """均匀网格空间索引（按三角 AABB 落格），缓存到 mesh 供最近点查询逐壳层搜索。"""
    if mesh._cluster_index is not None:
        return mesh._cluster_index or None
    tris = mesh.triangles
    m = tris.shape[0]
    if m <= _CLUSTER_INDEX_MIN_TRIS:
        mesh._cluster_index = {}
        return None
    bmin, bmax = np.asarray(mesh.bounds[0]), np.asarray(mesh.bounds[1])
    ext = bmax - bmin
    max_ext = float(np.max(ext))
    if max_ext <= 1e-12:
        mesh._cluster_index = {}
        return None

    # 细网格：单格尽量小，最近点查询按壳层向外扩，避免全局下界排序。
    gmax = int(round(22.0 * (m / 5000.0) ** 0.18))
    gmax = max(16, min(34, gmax))
    cell = max_ext / float(gmax)
    dims = np.array([
        max(1, min(gmax, int(math.ceil(float(ext[i]) / cell - 1e-12)))) for i in range(3)
    ], dtype=np.int64)
    tlo = tris.min(axis=1)
    thi = tris.max(axis=1)
    i0 = np.clip(np.floor((tlo - bmin) / cell).astype(np.int64), 0, dims - 1)
    i1 = np.clip(np.floor((thi - bmin) / cell).astype(np.int64), 0, dims - 1)
    nx = i1[:, 0] - i0[:, 0] + 1
    ny = i1[:, 1] - i0[:, 1] + 1
    nz = i1[:, 2] - i0[:, 2] + 1
    counts = nx * ny * nz
    total_cells = int(dims[0] * dims[1] * dims[2])
    huge = counts > 4096
    global_tris = np.flatnonzero(huge).astype(np.int64)
    normal = np.flatnonzero(~huge).astype(np.int64)
    if len(normal):
        nc = counts[normal]
        tri_ids = np.repeat(normal, nc)
        starts = np.cumsum(nc) - nc
        k = np.arange(int(nc.sum()), dtype=np.int64) - np.repeat(starts, nc)
        nz_r = np.repeat(nz[normal], nc)
        ny_r = np.repeat(ny[normal], nc)
        tx = np.repeat(i0[normal, 0], nc) + k // (ny_r * nz_r)
        ty = np.repeat(i0[normal, 1], nc) + (k // nz_r) % ny_r
        tz = np.repeat(i0[normal, 2], nc) + (k % nz_r)
        cells = (tx * dims[1] + ty) * dims[2] + tz
        order = np.argsort(cells, kind="stable")
        cells_sorted = cells[order]
        tris_sorted = tri_ids[order]
        uniq, cell_counts = np.unique(cells_sorted, return_counts=True)
        cell_ptr = np.zeros(total_cells + 1, dtype=np.int64)
        cell_ptr[uniq + 1] = cell_counts
        np.cumsum(cell_ptr, out=cell_ptr)
    else:
        tris_sorted = np.zeros(0, dtype=np.int64)
        cell_ptr = np.zeros(total_cells + 1, dtype=np.int64)
    index = {
        "dims": dims.tolist(), "cell": cell,
        "bmin": bmin, "bmax": bmax,
        "cell_ptr": cell_ptr, "tri_ids": tris_sorted,
        "global_tris": global_tris,
    }
    mesh._cluster_index = index
    return index


def _pt_tri_d2_flat(points: np.ndarray, triangles: np.ndarray):
    """逐对（点, 三角形）求最近点与距离平方，返回 (closest (N,3), d2 (N,))。"""
    a = triangles[:, 0, :]
    b = triangles[:, 1, :]
    c = triangles[:, 2, :]
    p = points
    best = None
    best_d2 = None
    for start, end in ((a, b), (b, c), (c, a)):
        ab = end - start
        denom = np.maximum(np.sum(ab * ab, axis=1), 1e-30)
        t = np.clip(np.sum((p - start) * ab, axis=1) / denom, 0.0, 1.0)
        q = start + t[:, None] * ab
        d2 = np.sum((p - q) ** 2, axis=1)
        if best is None:
            best, best_d2 = q, d2
        else:
            better = d2 < best_d2
            best = np.where(better[:, None], q, best)
            best_d2 = np.where(better, d2, best_d2)
    e0 = b - a
    e1 = c - a
    d00 = np.sum(e0 * e0, axis=1)
    d01 = np.sum(e0 * e1, axis=1)
    d11 = np.sum(e1 * e1, axis=1)
    rel = p - a
    d20 = np.sum(rel * e0, axis=1)
    d21 = np.sum(rel * e1, axis=1)
    denom = d00 * d11 - d01 * d01
    valid = np.abs(denom) > 1e-18
    safe = np.where(valid, denom, 1.0)
    v = (d11 * d20 - d01 * d21) / safe
    w = (d00 * d21 - d01 * d20) / safe
    inside = valid & (v >= -1e-9) & (w >= -1e-9) & ((v + w) <= 1.0 + 1e-9)
    proj = a + v[:, None] * e0 + w[:, None] * e1
    d2_proj = np.sum((p - proj) ** 2, axis=1)
    best = np.where(inside[:, None], proj, best)
    best_d2 = np.where(inside, d2_proj, best_d2)
    return best, best_d2


_SHELL_OFFSET_CACHE = {}


def _shell_offsets(r: int):
    offs = _SHELL_OFFSET_CACHE.get(r)
    if offs is not None:
        return offs
    out = []
    for dx in range(-r, r + 1):
        for dy in range(-r, r + 1):
            for dz in range(-r, r + 1):
                if max(abs(dx), abs(dy), abs(dz)) == r:
                    out.append((dx, dy, dz))
    offs = np.asarray(out, dtype=np.int64)
    _SHELL_OFFSET_CACHE[r] = offs
    return offs


def _closest_indexed(points: np.ndarray, mesh: Mesh, index: dict, point_chunk: int = 512):
    """细网格逐壳层扩展最近点查询：每扩一层用包围盒壳边界做精确停机下界。"""
    pts = np.asarray(points, dtype=np.float64)
    n = pts.shape[0]
    tris = mesh.triangles
    dims = np.asarray(index["dims"], dtype=np.int64)
    cell = float(index["cell"])
    bmin = index["bmin"]
    cptr = index["cell_ptr"]
    tri_flat = index["tri_ids"]
    global_tris = index["global_tris"]
    out_pt = np.zeros((n, 3), dtype=np.float64)
    out_dist = np.zeros(n, dtype=np.float64)
    out_face = np.zeros(n, dtype=np.int64)
    max_r = int(dims.max())

    def apply_pairs(pc, best_d2, best_pt, best_face, pflat, tids):
        if len(tids) == 0:
            return
        cp, d2 = _pt_tri_d2_flat(pc[pflat], tris[tids])
        order = np.lexsort((d2, pflat))
        pp = pflat[order]
        first = np.ones(len(pp), dtype=bool)
        if len(pp) > 1:
            first[1:] = pp[1:] != pp[:-1]
        take = order[first]
        ii = pflat[take]
        improve = d2[take] < best_d2[ii]
        if np.any(improve):
            sel = take[improve]
            who = pflat[sel]
            best_d2[who] = d2[sel]
            best_pt[who] = cp[sel]
            best_face[who] = tids[sel]

    def apply_cells(pc, best_d2, best_pt, best_face, pflat, cell_ids):
        if len(cell_ids) == 0:
            return
        st = cptr[cell_ids]
        cnt = cptr[cell_ids + 1] - st
        total = int(cnt.sum())
        if total == 0:
            return
        pidx = np.repeat(pflat, cnt)
        offs = np.arange(total, dtype=np.int64) - np.repeat(np.cumsum(cnt) - cnt, cnt)
        pos = np.repeat(st, cnt) + offs
        apply_pairs(pc, best_d2, best_pt, best_face, pidx, tri_flat[pos])

    for s0 in range(0, n, point_chunk):
        pc = pts[s0:s0 + point_chunk]
        k = pc.shape[0]
        best_d2 = np.full(k, np.inf, dtype=np.float64)
        best_pt = np.zeros((k, 3), dtype=np.float64)
        best_face = np.zeros(k, dtype=np.int64)
        c = np.clip(np.floor((pc - bmin) / cell).astype(np.int64), 0, dims - 1)
        all_idx = np.arange(k, dtype=np.int64)
        lin = (c[:, 0] * dims[1] + c[:, 1]) * dims[2] + c[:, 2]
        if len(global_tris):
            pflat = np.repeat(all_idx, len(global_tris))
            tids = np.tile(global_tris, k)
            apply_pairs(pc, best_d2, best_pt, best_face, pflat, tids)
        apply_cells(pc, best_d2, best_pt, best_face, all_idx, lin)

        r = 0
        dhi_grid = bmin + dims * cell
        while r < max_r:
            # 已搜索区域是格点 [c-r, c+r] 的并集；计算点到“网格内、已搜索区外”的精确下界。
            # 对每个尚未扫完的轴向，把未搜索区拆成低/高两个盒子，点到盒子的距离取最小。
            gd = np.maximum(0.0, np.maximum(bmin - pc, pc - dhi_grid))
            low_open = (c - r) > 0
            high_open = (c + r + 1) < dims
            bd2 = np.full(k, np.inf, dtype=np.float64)
            for ax in range(3):
                o1, o2 = [x for x in range(3) if x != ax]
                mlo = low_open[:, ax]
                if np.any(mlo):
                    box_hi = bmin[ax] + np.maximum(0, c[:, ax] - r) * cell
                    ga = np.maximum(0.0, np.maximum(bmin[ax] - pc[:, ax], pc[:, ax] - box_hi))
                    d2f = ga * ga + gd[:, o1] ** 2 + gd[:, o2] ** 2
                    bd2[mlo] = np.minimum(bd2[mlo], d2f[mlo])
                mhi = high_open[:, ax]
                if np.any(mhi):
                    box_lo = bmin[ax] + np.minimum(dims[ax], c[:, ax] + r + 1) * cell
                    ga = np.maximum(0.0, np.maximum(box_lo - pc[:, ax], pc[:, ax] - dhi_grid[ax]))
                    d2f = ga * ga + gd[:, o1] ** 2 + gd[:, o2] ** 2
                    bd2[mhi] = np.minimum(bd2[mhi], d2f[mhi])
            idx = np.flatnonzero(best_d2 > bd2)
            if len(idx) == 0:
                break
            r += 1
            offs = _shell_offsets(r)
            coords = c[idx][:, None, :] + offs[None, :, :]
            inb = np.all((coords >= 0) & (coords < dims), axis=2)
            cc = coords[inb]
            if len(cc) == 0:
                continue
            cnt_cells = inb.sum(axis=1)
            sel_p = np.repeat(idx, cnt_cells)
            cell_ids = (cc[:, 0] * dims[1] + cc[:, 1]) * dims[2] + cc[:, 2]
            apply_cells(pc, best_d2, best_pt, best_face, sel_p, cell_ids)

        out_pt[s0:s0 + k] = best_pt
        out_dist[s0:s0 + k] = np.sqrt(np.maximum(best_d2, 0.0))
        out_face[s0:s0 + k] = best_face
    return out_pt, out_dist, out_face


def closest_points_to_mesh(points, mesh: Mesh, point_chunk: int = 128, tri_chunk: int = 1024):
    """批量点到网格表面的精确最近点。

    返回 (closest (N,3), distances (N,), face_ids (N,))。
    """
    pts = np.asarray(points, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] != 3:
        raise MeshError("查询点必须是 N×3 数组")
    n = pts.shape[0]
    if n == 0:
        return np.zeros((0, 3)), np.zeros((0,)), np.zeros((0,), dtype=np.int64)
    index = _mesh_cluster_index(mesh)
    if index is not None:
        return _closest_indexed(pts, mesh, index)
    tris = mesh.triangles
    m = tris.shape[0]
    out_pt = np.zeros((n, 3), dtype=np.float64)
    out_d2 = np.full(n, float("inf"), dtype=np.float64)
    out_face = np.zeros(n, dtype=np.int64)

    for i0 in range(0, n, point_chunk):
        pc = pts[i0 : i0 + point_chunk]
        k = pc.shape[0]
        best_d2 = np.full(k, float("inf"), dtype=np.float64)
        best_pt = np.zeros((k, 3), dtype=np.float64)
        best_face = np.zeros(k, dtype=np.int64)
        ar = np.arange(k)
        for j0 in range(0, m, tri_chunk):
            tc = tris[j0 : j0 + tri_chunk]
            cp, d2 = _closest_on_chunk(pc, tc)
            idx = np.argmin(d2, axis=1)
            dmin = d2[ar, idx]
            improve = dmin < best_d2
            if np.any(improve):
                ii = ar[improve]
                best_d2[ii] = dmin[improve]
                best_pt[ii] = cp[ii, idx[improve]]
                best_face[ii] = j0 + idx[improve]
        out_pt[i0 : i0 + k] = best_pt
        out_d2[i0 : i0 + k] = best_d2
        out_face[i0 : i0 + k] = best_face

    return out_pt, np.sqrt(np.maximum(out_d2, 0.0)), out_face


def _aabb_lower_bound(points: np.ndarray, bounds: np.ndarray) -> np.ndarray:
    gap = np.maximum(0.0, np.maximum(bounds[0] - points, points - bounds[1]))
    return np.linalg.norm(gap, axis=1)


def _closest_side(vertices: np.ndarray, target: Mesh, max_points=None) -> dict:
    points = np.asarray(vertices, dtype=np.float64)
    if max_points is None:
        sampled = points
    else:
        stride = max(1, int(math.ceil(len(points) / float(max_points))))
        sampled = points[::stride]
    state = {
        "value": float("inf"),
        "query": np.zeros(3),
        "hit": np.zeros(3),
        "queries": 0,
    }
    if len(sampled) == 0:
        return state
    lower = _aabb_lower_bound(sampled, target.bounds)
    order = np.argsort(lower, kind="stable")

    def consider(indices):
        if len(indices) == 0:
            return
        closest, dist, _ = closest_points_to_mesh(sampled[indices], target)
        state["queries"] += int(len(indices))
        index = int(np.argmin(dist))
        value = float(dist[index])
        if value < state["value"]:
            state["value"] = value
            state["query"] = sampled[indices][index]
            state["hit"] = closest[index]

    seed_count = min(64, len(order))
    consider(order[:seed_count])
    cursor = seed_count
    chunk = 2048
    while cursor < len(order):
        rem = order[cursor:]
        mask = lower[rem] < state["value"]
        positions = np.flatnonzero(mask)
        if len(positions) == 0:
            break
        take = positions[:chunk]
        consider(rem[take])
        cursor += int(take[-1]) + 1
    return state


def closest_between_meshes(mesh_a: Mesh, mesh_b: Mesh, max_points=_MAX_QUERY_POINTS) -> dict:
    side_a = _closest_side(mesh_a.vertices, mesh_b, max_points=max_points)
    side_b = _closest_side(mesh_b.vertices, mesh_a, max_points=max_points)
    if side_a["value"] <= side_b["value"]:
        point_a = side_a["query"]
        point_b = side_a["hit"]
        value = side_a["value"]
    else:
        point_a = side_b["hit"]
        point_b = side_b["query"]
        value = side_b["value"]
    if not math.isfinite(value):
        raise MeshError("两侧网格都没有可用于最近对查询的顶点")
    return {
        "distanceMm": float(value),
        "pointA": np.asarray(point_a, dtype=np.float64),
        "pointB": np.asarray(point_b, dtype=np.float64),
        "method": "mesh-vertex-exact",
        "queries": int(side_a["queries"] + side_b["queries"]),
        "queriesWithoutPruning": int(min(len(mesh_a.vertices), max_points) + min(len(mesh_b.vertices), max_points)),
    }


def apply_pose(mesh: Mesh, pose) -> Mesh:
    """对网格施加 {translationMm:[x,y,z], rotation:[x,y,z,w]}（四元数世界位姿）。"""
    if not pose:
        return mesh
    if not isinstance(pose, dict):
        raise MeshError("pose 必须是对象：{translationMm:[x,y,z], rotation:[x,y,z,w]}")
    x, y, z, w = [float(v) for v in (pose.get("rotation") or [0.0, 0.0, 0.0, 1.0])]
    rot = np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )
    shift = np.asarray(pose.get("translationMm") or [0.0, 0.0, 0.0], dtype=np.float64).reshape(3)
    tris = np.asarray(mesh.triangles, dtype=np.float64) @ rot.T + shift
    return Mesh(tris, mesh.path)


def ray_hits(mesh: Mesh, origin, direction, t_min: float = 1e-9):
    """射线与全部三角面求交，返回按 t 升序的 (ts, face_ids)。"""
    origin = np.asarray(origin, dtype=np.float64).reshape(3)
    d = np.asarray(direction, dtype=np.float64).reshape(3)
    d = d / float(np.linalg.norm(d))
    tris = mesh.triangles
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    pvec = np.cross(d[None, :], e2)
    det = np.sum(e1 * pvec, axis=1)
    mask = np.abs(det) > 1e-12
    if not np.any(mask):
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.int64)
    ids = np.flatnonzero(mask)
    e1m, e2m, pvecm, detm = e1[ids], e2[ids], pvec[ids], det[ids]
    inv = 1.0 / detm
    tvec = origin[None, :] - tris[ids, 0]
    u = np.sum(tvec * pvecm, axis=1) * inv
    qvec = np.cross(tvec, e1m)
    v = np.sum(d[None, :] * qvec, axis=1) * inv
    t = np.sum(e2m * qvec, axis=1) * inv
    keep = (u >= -1e-9) & (v >= -1e-9) & ((u + v) <= 1.0 + 1e-9) & (t > t_min)
    ids = ids[keep]
    t = t[keep]
    order = np.argsort(t, kind="stable")
    return t[order], ids[order]


_POINT_INSIDE_DIRS = (
    np.array([0.5773, 0.5774, 0.5775]) / np.linalg.norm([0.5773, 0.5774, 0.5775]),
    np.array([-0.3211, 0.7333, -0.5122]) / np.linalg.norm([-0.3211, 0.7333, -0.5122]),
    np.array([0.4111, -0.6222, 0.6713]) / np.linalg.norm([0.4111, -0.6222, 0.6713]),
)


def point_in_mesh(point, mesh: Mesh, cluster_tol: float = 1e-7) -> bool:
    """闭合网格点包含测试：三方向射线奇偶多数表决。"""
    p = np.asarray(point, dtype=np.float64).reshape(3)
    votes = 0
    for d in _POINT_INSIDE_DIRS:
        ts, _ = ray_hits(mesh, p, d, t_min=1e-9)
        if len(ts):
            unique = [float(ts[0])]
            for t in ts[1:]:
                if float(t) - unique[-1] > cluster_tol:
                    unique.append(float(t))
            odd = len(unique) % 2 == 1
        else:
            odd = False
        votes += 1 if odd else 0
    return votes >= 2


def _projection_grid(mesh: Mesh, direction):
    """按射线方向建立二维投影索引：射线只可能与投影点所在格内的三角形相交。"""
    d = np.asarray(direction, dtype=np.float64).reshape(3)
    n = float(np.linalg.norm(d))
    if n <= 1e-12:
        raise MeshError("射线方向不能为零向量")
    d = d / n
    key = tuple(np.round(d, 8).tolist())
    cached = mesh._proj_grids.get(key)
    if cached is not None:
        return cached

    ref = np.zeros(3, dtype=np.float64)
    ref[int(np.argmin(np.abs(d)))] = 1.0
    u = np.cross(d, ref)
    u = u / float(np.linalg.norm(u))
    v = np.cross(d, u)

    tris = mesh.triangles
    m = tris.shape[0]
    pu = tris @ u
    pv = tris @ v
    xmin, xmax = float(pu.min()), float(pu.max())
    ymin, ymax = float(pv.min()), float(pv.max())
    wx, wy = xmax - xmin, ymax - ymin
    if wx <= 1e-12 and wy <= 1e-12:
        grid = {"u": u, "v": v, "xmin": xmin, "ymin": ymin, "cell": 1.0,
                "gx": 1, "gy": 1, "cell_ptr": np.array([0, 0], dtype=np.int64),
                "tri_ids": np.zeros(0, dtype=np.int64),
                "global_tris": np.zeros(0, dtype=np.int64)}
        mesh._proj_grids[key] = grid
        return grid
    g = int(round(math.sqrt(m / 5.0)))
    g = max(4, min(96, g))
    cell = max(wx, wy) / float(g)
    if cell <= 1e-12:
        cell = 1.0
    gx = max(1, min(g, int(math.floor(wx / cell)) + 1))
    gy = max(1, min(g, int(math.floor(wy / cell)) + 1))

    tri_x0 = np.clip(np.floor((pu.min(axis=1) - xmin) / cell).astype(np.int64), 0, gx - 1)
    tri_x1 = np.clip(np.floor((pu.max(axis=1) - xmin) / cell).astype(np.int64), 0, gx - 1)
    tri_y0 = np.clip(np.floor((pv.min(axis=1) - ymin) / cell).astype(np.int64), 0, gy - 1)
    tri_y1 = np.clip(np.floor((pv.max(axis=1) - ymin) / cell).astype(np.int64), 0, gy - 1)
    nx = tri_x1 - tri_x0 + 1
    ny = tri_y1 - tri_y0 + 1
    counts = nx * ny
    # 投影跨格过多的少数大三角放入全局列表，避免索引膨胀。
    huge = counts > 512
    global_tris = np.flatnonzero(huge).astype(np.int64)
    normal_ids = np.flatnonzero(~huge).astype(np.int64)
    if len(normal_ids):
        nc = counts[normal_ids]
        tri_ids = np.repeat(normal_ids, nc)
        starts = np.cumsum(nc) - nc
        k = np.arange(int(nc.sum()), dtype=np.int64) - np.repeat(starts, nc)
        nx_r = np.repeat(nx[normal_ids], nc)
        tx = np.repeat(tri_x0[normal_ids], nc) + (k % nx_r)
        ty = np.repeat(tri_y0[normal_ids], nc) + (k // nx_r)
        cells = ty * gx + tx
        order = np.argsort(cells, kind="stable")
        cells_s = cells[order]
        tris_s = tri_ids[order]
        uniq, cnt = np.unique(cells_s, return_counts=True)
        cell_ptr = np.zeros(gx * gy + 1, dtype=np.int64)
        cell_ptr[uniq + 1] = cnt
        np.cumsum(cell_ptr, out=cell_ptr)
    else:
        tris_s = np.zeros(0, dtype=np.int64)
        cell_ptr = np.zeros(gx * gy + 1, dtype=np.int64)
    grid = {
        "u": u, "v": v, "xmin": xmin, "ymin": ymin, "cell": cell,
        "gx": gx, "gy": gy, "cell_ptr": cell_ptr, "tri_ids": tris_s,
        "global_tris": global_tris,
    }
    mesh._proj_grids[key] = grid
    return grid


def _ray_pair_hits(pts, tris, pidx, tids, d):
    """对 (点, 三角形) 对做 Möller–Trumbore，只返回正向命中 (point_idx, t)。"""
    if len(tids) == 0:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float64)
    v0 = tris[tids, 0]
    e1 = tris[tids, 1] - v0
    e2 = tris[tids, 2] - v0
    pvec = np.cross(d[None, :], e2)
    det = np.sum(e1 * pvec, axis=1)
    mask = np.abs(det) > 1e-12
    if not np.any(mask):
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float64)
    ids = np.flatnonzero(mask)
    inv = 1.0 / det[ids]
    e1m, e2m, pvecm, v0m = e1[ids], e2[ids], pvec[ids], v0[ids]
    pm = pidx[ids]
    tvec = pts[pm] - v0m
    uu = np.sum(tvec * pvecm, axis=1) * inv
    qvec = np.cross(tvec, e1m)
    vv = np.sum(d[None, :] * qvec, axis=1) * inv
    tt = np.sum(e2m * qvec, axis=1) * inv
    keep = (uu >= -1e-9) & (vv >= -1e-9) & ((uu + vv) <= 1.0 + 1e-9) & (tt > 1e-9)
    return pm[keep], tt[keep]


def points_in_mesh_batch(points, mesh: Mesh, dirs=None, cluster_tol: float = 1e-7):
    """批量点在网格内判定：三方向射线奇偶多数投票（投影索引加速，结果与逐点口径一致）。"""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    n = len(pts)
    if n == 0:
        return np.zeros(0, dtype=bool)
    if dirs is None:
        dirs = _POINT_INSIDE_DIRS
    votes = np.zeros(n, dtype=np.int16)
    tris = mesh.triangles
    for raw_d in dirs:
        d = np.asarray(raw_d, dtype=np.float64).reshape(3)
        dn = float(np.linalg.norm(d))
        if dn <= 1e-12:
            continue
        d = d / dn
        grid = _projection_grid(mesh, d)
        pu = pts @ grid["u"]
        pv = pts @ grid["v"]
        ix = np.floor((pu - grid["xmin"]) / grid["cell"]).astype(np.int64)
        iy = np.floor((pv - grid["ymin"]) / grid["cell"]).astype(np.int64)
        gx, gy = int(grid["gx"]), int(grid["gy"])
        in_grid = (ix >= 0) & (ix < gx) & (iy >= 0) & (iy < gy)
        cell_ptr = grid["cell_ptr"]
        tri_flat = grid["tri_ids"]
        hit_parts = []
        hit_t_parts = []

        idx_in = np.flatnonzero(in_grid)
        for c0 in range(0, len(idx_in), 2048):
            sp = idx_in[c0:c0 + 2048]
            cids = iy[sp] * gx + ix[sp]
            st = cell_ptr[cids]
            cnt = cell_ptr[cids + 1] - st
            total = int(cnt.sum())
            if total == 0:
                continue
            pidx = np.repeat(sp, cnt)
            offs = np.arange(total, dtype=np.int64) - np.repeat(np.cumsum(cnt) - cnt, cnt)
            pos = np.repeat(st, cnt) + offs
            hp, ht = _ray_pair_hits(pts, tris, pidx, tri_flat[pos], d)
            if len(hp):
                hit_parts.append(hp)
                hit_t_parts.append(ht)

        gids = grid["global_tris"]
        if len(gids):
            for c0 in range(0, n, 1024):
                sp = np.arange(c0, min(n, c0 + 1024), dtype=np.int64)
                pidx = np.repeat(sp, len(gids))
                tids = np.tile(gids, len(sp))
                hp, ht = _ray_pair_hits(pts, tris, pidx, tids, d)
                if len(hp):
                    hit_parts.append(hp)
                    hit_t_parts.append(ht)

        if hit_parts:
            pp = np.concatenate(hit_parts)
            tt = np.concatenate(hit_t_parts)
            order = np.lexsort((tt, pp))
            pp = pp[order]
            tt = tt[order]
            new_cluster = np.ones(len(pp), dtype=bool)
            if len(pp) > 1:
                new_cluster[1:] = (pp[1:] != pp[:-1]) | ((tt[1:] - tt[:-1]) > float(cluster_tol))
            counts = np.bincount(pp[new_cluster], minlength=n)
            votes += ((counts % 2) == 1).astype(np.int16)
    return votes >= 2


def snap_to_surface(mesh: Mesh, point):
    """最近表面点 + 命中面法向（供角度 probe 使用）。"""
    p = np.asarray(point, dtype=np.float64).reshape(1, 3)
    closest, dist, face = closest_points_to_mesh(p, mesh)
    snapped = closest[0]
    return {
        "snapped": snapped,
        "distance": float(dist[0]),
        "normal": mesh.normals[int(face[0])],
        "faceId": int(face[0]),
    }


# ---------------------------------------------------------------- 网格整体统计 / 水密 / genus / 截面


def _mesh_edges(faces: np.ndarray) -> np.ndarray:
    if faces.size == 0:
        return np.empty((0, 2), dtype=np.int64)
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]], axis=0)
    edges.sort(axis=1)
    return np.unique(edges, axis=0)


def _vertex_roots(vertex_count: int, edges: np.ndarray) -> np.ndarray:
    parent = np.arange(vertex_count, dtype=np.int64)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = int(parent[x])
        return x

    for a, b in edges:
        ra, rb = find(int(a)), find(int(b))
        if ra != rb:
            parent[rb] = ra
    return np.array([find(i) for i in range(vertex_count)], dtype=np.int64)


def topology_stats(mesh: Mesh) -> dict:
    """水密/边界边/非流形边/壳体数/Euler 特征/总 genus。

    genus 只在严格水密（每条边恰好 2 面）且连通壳体为可定向闭曲面时定义；
    不满足条件返回 None，不用 0 冒充。多壳体用 χ = 2·shells − 2·genus_total。
    """
    faces = mesh._welded_faces
    edges = _mesh_edges(faces)
    v_count = int(len(mesh.vertices))
    f_count = int(len(faces))
    e_count = int(len(edges))
    boundary = 0
    nonmanifold = 0
    if e_count:
        all_edges = np.concatenate(
            [faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]], axis=0
        )
        all_edges.sort(axis=1)
        _, counts = np.unique(all_edges, axis=0, return_counts=True)
        boundary = int(np.sum(counts == 1))
        nonmanifold = int(np.sum(counts > 2))
    roots = _vertex_roots(v_count, edges)
    shells = 0
    if f_count:
        face_roots = roots[faces[:, 0]]
        shells = int(len(np.unique(face_roots)))
    euler = int(v_count - e_count + f_count)
    watertight = bool(mesh.watertight)
    genus = None
    if watertight and shells > 0:
        numer = 2 * shells - euler
        if numer >= 0 and numer % 2 == 0:
            genus = int(numer // 2)
    return {
        "vertexCount": v_count,
        "triangleCount": f_count,
        "edgeCount": e_count,
        "boundaryEdgeCount": boundary,
        "nonManifoldEdgeCount": nonmanifold,
        "shellCount": shells,
        "watertight": watertight,
        "eulerCharacteristic": euler,
        "genus": genus,
    }


def part_stats(mesh: Mesh) -> dict:
    """网格整体几何真值：体积/表面积/质心/bbox + 拓扑水密/genus。"""
    topo = topology_stats(mesh)
    tris = mesh.triangles
    v0, v1, v2 = tris[:, 0, :], tris[:, 1, :], tris[:, 2, :]
    cross = np.cross(v1 - v0, v2 - v0)
    area = float(0.5 * np.sum(np.linalg.norm(cross, axis=1)))

    # 体积/质心按全网格有向四面体积分：外壳正、独立内腔壳（法向朝腔体）负，
    # 自动得到“外壳体积减内腔体积”；多个同向分离实体也会正常相加。
    # 不能按连通壳体分别取 abs 相加，否则中空件会把内腔体积加进去。
    vol_terms = np.einsum("ij,ij->i", v0, np.cross(v1, v2)) / 6.0
    centroid_terms = (v0 + v1 + v2) / 4.0
    signed_volume = float(np.sum(vol_terms))
    volume_total = abs(signed_volume)
    moment = np.sum(centroid_terms * vol_terms[:, None], axis=0)
    centroid = (moment / signed_volume) if volume_total > 1e-12 else np.mean(mesh.vertices, axis=0)
    lo, hi = mesh.bounds[0], mesh.bounds[1]
    out = {
        "triangleCount": int(mesh.triangle_count),
        "vertexCount": topo["vertexCount"],
        "watertight": topo["watertight"],
        "genus": topo["genus"],
        "shellCount": topo["shellCount"],
        "eulerCharacteristic": topo["eulerCharacteristic"],
        "boundaryEdgeCount": topo["boundaryEdgeCount"],
        "nonManifoldEdgeCount": topo["nonManifoldEdgeCount"],
        "volumeMm3": float(volume_total),
        "surfaceAreaMm2": area,
        "centroidMm": centroid,
        "bbox": {
            "minMm": lo,
            "maxMm": hi,
            "sizeMm": hi - lo,
        },
    }
    return out


def _plane_basis(normal: np.ndarray):
    n = np.asarray(normal, dtype=np.float64).reshape(3)
    norm = float(np.linalg.norm(n))
    if not math.isfinite(norm) or norm <= 1e-12:
        raise MeshError("截面法向不能为零向量")
    n = n / norm
    helper = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(n, helper)
    u = u / float(np.linalg.norm(u))
    v = np.cross(n, u)
    return n, u, v


def _poly_area2(points: np.ndarray) -> float:
    if len(points) < 3:
        return 0.0
    x, y = points[:, 0], points[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def _poly_centroid2(points: np.ndarray) -> np.ndarray:
    if len(points) == 0:
        return np.zeros(2)
    if len(points) < 3:
        return np.mean(points, axis=0)
    x, y = points[:, 0], points[:, 1]
    cross = x * np.roll(y, -1) - np.roll(x, -1) * y
    a6 = float(np.sum(cross))
    if abs(a6) <= 1e-12:
        return np.mean(points, axis=0)
    cx = float(np.sum((x + np.roll(x, -1)) * cross)) / (3.0 * a6)
    cy = float(np.sum((y + np.roll(y, -1)) * cross)) / (3.0 * a6)
    return np.array([cx, cy])


def _point_in_poly(pt: np.ndarray, poly: np.ndarray) -> bool:
    x, y = float(pt[0]), float(pt[1])
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = float(poly[i, 0]), float(poly[i, 1])
        x2, y2 = float(poly[(i + 1) % n, 0]), float(poly[(i + 1) % n, 1])
        if (y1 > y) != (y2 > y):
            xin = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < xin:
                inside = not inside
    return inside


def _trace_segments(points3d: dict, segments: list):
    """把无向线段图拆成闭合环与开放链（碰到分支时优先直行）。"""
    adj = {k: [] for k in points3d}
    for seg_id, (a, b) in enumerate(segments):
        adj[a].append((seg_id, b))
        adj[b].append((seg_id, a))
    unused = set(range(len(segments)))

    def walk(start, first_edge, nxt):
        unused.discard(first_edge)
        path = [start]
        prev, cur = start, nxt
        closed = False
        while True:
            path.append(cur)
            if cur == start:
                closed = True
                break
            cands = [(ei, nb) for ei, nb in adj.get(cur, []) if ei in unused]
            if not cands:
                break
            if len(cands) == 1:
                ei, nb = cands[0]
            else:
                dprev = points3d[cur] - points3d[prev]
                nprev = float(np.linalg.norm(dprev))
                best = None
                for ei, nb in cands:
                    dnb = points3d[nb] - points3d[cur]
                    nlen = float(np.linalg.norm(dnb))
                    if nprev <= 1e-15 or nlen <= 1e-15:
                        score = -2.0
                    else:
                        score = float(np.dot(dprev / nprev, dnb / nlen))
                    if best is None or score > best[0]:
                        best = (score, ei, nb)
                _, ei, nb = best
            unused.discard(ei)
            prev, cur = cur, nb
        return path, closed

    paths = []
    # 先从度 1 的端点走出开放链，剩下的都是环。
    while True:
        start = None
        for key in points3d:
            live = [e for e, _ in adj.get(key, []) if e in unused]
            if len(live) == 1:
                start = key
                break
        if start is None:
            break
        edge = next(e for e, _ in adj[start] if e in unused)
        seg = segments[edge]
        nxt = seg[1] if seg[0] == start else seg[0]
        paths.append(walk(start, edge, nxt))

    while unused:
        edge = next(iter(unused))
        seg = segments[edge]
        paths.append(walk(seg[0], edge, seg[1]))
    return paths


def _section_svg(loops: list, bounds) -> str:
    min_u, min_v, max_u, max_v = bounds
    w = max(max_u - min_u, 1e-6)
    h = max(max_v - min_v, 1e-6)
    pad = 0.05 * max(w, h)
    width = w + 2 * pad
    height = h + 2 * pad

    def xy(pt):
        return pt[0] - min_u + pad, (max_v - pt[1]) + pad

    paths = []
    for loop in loops:
        pts = loop.get("_pts2")
        if pts is None or len(pts) < 2:
            continue
        coords = [xy(p) for p in pts]
        d = "M " + " L ".join("%.4f %.4f" % (x, y) for x, y in coords)
        if loop["closed"]:
            d += " Z"
        paths.append((loop["kind"], d))
    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %.4f %.4f" width="800" height="%d">'
        % (width, height, max(200, int(800 * height / width))),
        '<g fill="#dbeafe" fill-rule="evenodd" stroke="#1d4ed8" stroke-width="%g">' % (max(width, height) / 800.0),
    ]
    for kind, d in paths:
        if kind == "open":
            out.append('<path d="%s" fill="none"/>' % d)
        else:
            out.append('<path d="%s"/>' % d)
    out.append("</g></svg>")
    return "".join(out)


def _section_mesh_once(mesh: Mesh, point, normal, include_svg: bool = False, merge_tol=None) -> dict:
    """平面截网格：闭合环/孔/面积/周长/孔心孔距，可选 SVG。

    平面过 point、法向 normal，单位 mm。网格不水密或有共面三角面时在
    warnings 中显式说明；面积只统计闭合环，不用开放链凑数。
    `merge_tol` 为端点焊接容差 mm（默认 1e-5）；`mesh_slice` 通过它沿用
    轴对齐切片的历史容差口径，两个入口共用本函数作为唯一切片内核。
    """
    p0 = np.asarray(point, dtype=np.float64).reshape(3)
    if not np.all(np.isfinite(p0)):
        raise MeshError("截面点不能含 NaN/Inf")
    n, u, v = _plane_basis(normal)
    tris = mesh.triangles
    d = np.einsum("ijk,k->ij", tris - p0[None, None, :], n)
    scale = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    eps = max(1e-9, scale * 1e-9)
    zero = np.abs(d) <= eps
    pos = d > eps
    neg = d < -eps
    coplanar_mask = zero.all(axis=1)
    coplanar = int(np.sum(coplanar_mask))
    mixed_mask = (~(pos.all(axis=1) | neg.all(axis=1))) & (~coplanar_mask)
    mixed_ids = np.flatnonzero(mixed_mask)

    if merge_tol in (None, ""):
        weld = 1e-5
    else:
        try:
            weld = float(merge_tol)
        except (TypeError, ValueError) as exc:
            raise MeshError("merge_tol 必须是正数（mm）") from exc
        if not math.isfinite(weld) or weld <= 0:
            raise MeshError("merge_tol 必须是正数（mm）")
    quant_points = {}
    segments = []

    def qkey(p):
        return (
            int(round(float(p[0]) / weld)),
            int(round(float(p[1]) / weld)),
            int(round(float(p[2]) / weld)),
        )

    def add_point(p):
        key = qkey(p)
        if key not in quant_points:
            quant_points[key] = np.asarray(p, dtype=np.float64).copy()
        return key

    for tid in mixed_ids:
        tri = tris[tid]
        dt = d[tid]
        pts = []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            da, db = float(dt[a]), float(dt[b])
            pa, pb = tri[a], tri[b]
            if zero[tid, a] and zero[tid, b]:
                pts.append(pa)
                pts.append(pb)
            elif zero[tid, a]:
                pts.append(pa)
            elif zero[tid, b]:
                pts.append(pb)
            elif (da > 0 and db < 0) or (da < 0 and db > 0):
                t = da / (da - db)
                pts.append(pa + t * (pb - pa))
        if len(pts) < 2:
            continue
        # 去重（同一点只在 weld 容差内保留一个）
        uniq = []
        for pt in pts:
            if all(float(np.linalg.norm(np.asarray(pt) - np.asarray(q))) > weld for q in uniq):
                uniq.append(pt)
        if len(uniq) < 2:
            continue
        # 三交点（共面边 + 另一条交线）时取最远一对，避免退化成两条重复段
        if len(uniq) > 2:
            best = None
            for i in range(len(uniq)):
                for j in range(i + 1, len(uniq)):
                    dist = float(np.linalg.norm(np.asarray(uniq[i]) - np.asarray(uniq[j])))
                    if best is None or dist > best[0]:
                        best = (dist, i, j)
            if best is None or best[0] <= weld:
                continue
            uniq = [uniq[best[1]], uniq[best[2]]]
        if float(np.linalg.norm(np.asarray(uniq[0]) - np.asarray(uniq[1]))) <= weld:
            continue
        keys = [add_point(pt) for pt in uniq]
        if keys[0] == keys[1]:
            continue
        seg = tuple(sorted(keys))
        if seg not in segments:
            segments.append(seg)

    warnings = []
    if not mesh.watertight:
        warnings.append("网格不水密：截面环可能断裂或不闭合，面积/孔结果需复核")
    if coplanar:
        warnings.append("有 %d 个三角面与截面共面，已跳过；若截面正好贴合外表面，建议把平面点沿法向平移 0.01 mm 再测" % coplanar)
    if not segments:
        warnings.append("截面平面与网格没有交线")

    paths = _trace_segments(quant_points, segments) if segments else []
    loops_raw = []
    open_chains = []
    for path, closed in paths:
        # path 最后一节点在闭合时等于首节点；输出时去掉重复尾点
        if closed and len(path) > 1 and path[-1] == path[0]:
            path = path[:-1]
        pts3 = [quant_points[k] for k in path]
        pts2 = np.array([[(p - p0) @ u, (p - p0) @ v] for p in pts3], dtype=np.float64)
        if closed and len(pts2) >= 3:
            area_signed = _poly_area2(pts2)
            if area_signed < 0:
                pts2 = pts2[::-1].copy()
                pts3 = pts3[::-1]
                area_signed = -area_signed
            if area_signed <= 1e-9:
                closed = False
            else:
                perim = float(np.sum(np.linalg.norm(pts2 - np.roll(pts2, -1, axis=0), axis=1)))
                c2 = _poly_centroid2(pts2)
                c3 = p0 + u * c2[0] + v * c2[1]
                loops_raw.append({
                    "closed": True,
                    "kind": "loop",
                    "area": float(area_signed),
                    "perimeter": perim,
                    "center2": c2,
                    "center3": c3,
                    "pts2": pts2,
                    "pts3": pts3,
                })
                continue
        if len(pts2) >= 2:
            perim = float(np.sum(np.linalg.norm(np.diff(pts2, axis=0), axis=1)))
            c2 = np.mean(pts2, axis=0)
            c3 = p0 + u * c2[0] + v * c2[1]
            open_chains.append({
                "closed": False,
                "kind": "open",
                "area": None,
                "perimeter": perim,
                "center2": c2,
                "center3": c3,
                "pts2": pts2,
                "pts3": pts3,
            })

    closed_loops = [l for l in loops_raw if l["closed"]]
    # 按面积从大到小，保证父环先于子环
    closed_loops.sort(key=lambda l: l["area"], reverse=True)
    n_closed = len(closed_loops)
    parent = [None] * n_closed
    for i in range(n_closed):
        candidates = []
        pt = closed_loops[i]["pts2"][0]
        for j in range(n_closed):
            if i == j:
                continue
            if closed_loops[j]["area"] <= closed_loops[i]["area"] + 1e-9:
                continue
            if _point_in_poly(pt, closed_loops[j]["pts2"]):
                candidates.append(j)
        if candidates:
            parent[i] = min(candidates, key=lambda j: closed_loops[j]["area"])
    depth_cache = {}

    def depth_of(i):
        if i in depth_cache:
            return depth_cache[i]
        dval = 0 if parent[i] is None else depth_of(parent[i]) + 1
        depth_cache[i] = dval
        return dval

    labels = []
    for i in range(n_closed):
        depth = depth_of(i)
        labels.append("hole" if depth % 2 == 1 else "outer")

    loops_out = []
    holes_out = []
    for i, loop in enumerate(closed_loops):
        kind = labels[i]
        lid = i
        center = loop["center3"]
        holes_children = []
        if kind == "outer":
            holes_children = [j for j in range(n_closed) if parent[j] == i and labels[j] == "hole"]
        net_area = loop["area"] - sum(closed_loops[j]["area"] for j in holes_children) if kind == "outer" else loop["area"]
        item = {
            "id": lid,
            "kind": kind,
            "closed": True,
            "parentId": parent[i],
            "areaMm2": float(loop["area"]),
            "netAreaMm2": float(net_area),
            "perimeterMm": float(loop["perimeter"]),
            "centerMm": center,
            "holeIds": holes_children,
            "pointCount": int(len(loop["pts3"])),
            "pointsMm": loop["pts3"],
            "_pts2": loop["pts2"],
        }
        loops_out.append(item)
        if kind == "hole":
            eq_d = 2.0 * math.sqrt(max(loop["area"], 0.0) / math.pi)
            holes_out.append({
                "loopId": lid,
                "parentId": parent[i],
                "centerMm": center,
                "areaMm2": float(loop["area"]),
                "perimeterMm": float(loop["perimeter"]),
                "equivalentDiameterMm": float(eq_d),
            })
    for chain in open_chains:
        loops_out.append({
            "id": len(loops_out),
            "kind": "open",
            "closed": False,
            "parentId": None,
            "areaMm2": None,
            "netAreaMm2": None,
            "perimeterMm": float(chain["perimeter"]),
            "centerMm": chain["center3"],
            "holeIds": [],
            "pointCount": int(len(chain["pts3"])),
            "pointsMm": chain["pts3"],
            "_pts2": chain["pts2"],
        })
        warnings.append("截面存在开放链（%d 段，%.3f mm），已保留但不计入面积" % (
            max(len(chain["pts3"]) - 1, 0), chain["perimeter"]))
    hole_dists = []
    for i in range(len(holes_out)):
        for j in range(i + 1, len(holes_out)):
            a = np.asarray(holes_out[i]["centerMm"])
            b = np.asarray(holes_out[j]["centerMm"])
            hole_dists.append({
                "a": holes_out[i]["loopId"],
                "b": holes_out[j]["loopId"],
                "distanceMm": float(np.linalg.norm(b - a)),
                "deltaMm": b - a,
            })
    outer_area = sum(l["areaMm2"] for l in loops_out if l["kind"] == "outer" and l["closed"])
    hole_area = sum(l["areaMm2"] for l in loops_out if l["kind"] == "hole" and l["closed"])
    net_area = outer_area - hole_area
    total_perim = sum(l["perimeterMm"] for l in loops_out)

    result = {
        "planePointMm": p0,
        "planeNormal": n,
        "uAxis": u,
        "vAxis": v,
        "loopCount": int(len(loops_out)),
        "closedLoopCount": int(len(closed_loops)),
        "openChainCount": int(len(open_chains)),
        "outerCount": int(sum(1 for l in loops_out if l["kind"] == "outer")),
        "holeCount": int(len(holes_out)),
        "outerAreaMm2": float(outer_area),
        "holeAreaMm2": float(hole_area),
        "netAreaMm2": float(net_area),
        "totalPerimeterMm": float(total_perim),
        "loops": loops_out,
        "holes": holes_out,
        "holeCentersMm": [h["centerMm"] for h in holes_out],
        "holeDistancesMm": hole_dists,
        "coplanarTriangleCount": coplanar,
        "segmentCount": int(len(segments)),
        "mergeTolMm": float(weld),
        "warnings": warnings,
    }
    if include_svg and loops_out:
        all_pts = np.vstack([l["_pts2"] for l in loops_out])
        bounds = (
            float(all_pts[:, 0].min()), float(all_pts[:, 1].min()),
            float(all_pts[:, 0].max()), float(all_pts[:, 1].max()),
        )
        result["svg"] = _section_svg(loops_out, bounds)
    for loop in loops_out:
        loop.pop("_pts2", None)
    return result


def section_mesh(mesh: Mesh, point, normal, include_svg: bool = False, merge_tol=None) -> dict:
    """平面截网格（带共面自动微偏移复切）。

    当截面恰好落在 STL 网格共面层时，原始平面会把共面三角面跳过，可能只剩
    开放链并丢孔环。这里先按请求平面切；若存在共面三角面，再沿截面法向
    ±epsilon 尝试复切，选共面更少、闭合环更多的结果，并在回包写明
    requestedPlanePointMm / autoOffsetApplied / autoOffsetMm / coplanarWarning。
    """
    res = _section_mesh_once(mesh, point, normal, include_svg=include_svg, merge_tol=merge_tol)
    p0 = np.asarray(res.get("planePointMm"), dtype=np.float64).reshape(3)
    res["requestedPlanePointMm"] = p0.tolist()
    res["autoOffsetApplied"] = False
    res["autoOffsetMm"] = 0.0
    cop_warn = next((w for w in (res.get("warnings") or [])
                     if isinstance(w, str) and "与截面共面" in w), None)
    res["coplanarWarning"] = cop_warn
    cop = int(res.get("coplanarTriangleCount") or 0)
    open_n = int(res.get("openChainCount") or 0)
    if cop <= 0 and open_n <= 0:
        return res

    nvec = np.asarray(res.get("planeNormal"), dtype=np.float64).reshape(3)
    scale = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    base = max(1e-4, scale * 1e-6)

    def _score(x):
        return (
            int(x.get("coplanarTriangleCount") or 0) > 0,
            int(x.get("openChainCount") or 0),
            -int(x.get("closedLoopCount") or 0),
        )

    best = (_score(res), None, res)
    for sign in (1.0, -1.0):
        for mult in (1.0, 4.0):
            offset = float(sign * base * mult)
            q = (p0 + offset * nvec).tolist()
            cand = _section_mesh_once(mesh, q, res.get("planeNormal"),
                                      include_svg=include_svg, merge_tol=merge_tol)
            key = _score(cand)
            if key < best[0]:
                best = (key, offset, cand)

    if best[1] is not None:
        offset = best[1]
        cand = best[2]
        cand["requestedPlanePointMm"] = p0.tolist()
        cand["autoOffsetApplied"] = True
        cand["autoOffsetMm"] = round(float(offset), 9)
        cand["autoOffsetDirection"] = [round(float(v), 9) for v in nvec]
        cand["originalCoplanarTriangleCount"] = cop
        cand["originalOpenChainCount"] = int(res.get("openChainCount") or 0)
        cand["originalClosedLoopCount"] = int(res.get("closedLoopCount") or 0)
        cand["coplanarWarning"] = cop_warn
        cand["autoOffsetReason"] = "coplanar_faces" if cop > 0 else "open_chain_on_plane"
        warnings = [w for w in (cand.get("warnings") or [])
                    if not (isinstance(w, str) and w.startswith("有 ")
                            and "与截面共面" in w)]
        if cop > 0:
            warnings.append(
                "原截面与 %d 个三角面共面，已沿法向 %+.6g mm 自动偏移复切"
                "（autoOffsetApplied=true）" % (cop, offset)
            )
        else:
            warnings.append(
                "原截面在平面处出现 %d 条开放链，已沿法向 %+.6g mm 自动偏移复切"
                "（autoOffsetApplied=true）" % (open_n, offset)
            )
        cand["warnings"] = warnings
        return cand
    res["autoOffsetAttempted"] = True
    return res