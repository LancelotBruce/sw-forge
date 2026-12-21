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