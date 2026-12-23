# -*- coding: utf-8 -*-
"""
ref_analysis —— 逆向与参考核验的通用离线几何内核（numpy + Pillow，不碰 COM）。

用途：
  - 解析 STL / 3MF（含多 component、build item、矩阵变换与单位换算）。
  - 任意 X/Y/Z 平面切片 → 闭合轮廓环、面积、包围盒。
  - 正交投影 → 轮廓掩膜 + 高度场；两件网格做三视图/高度场对比。
  - `reference_check` 等上层工具复用本文件的统一口径。

约定：
  - 输入单位统一换算成 mm；STL 按 mm 读取（与 mesh_geom 一致）。
  - 轮廓比较只看“二维投影形状/高度”，不是 CAD 拓扑真值；不写死任何零件名、
    尺寸、槽数或固定阈值，阈值全部由调用方 policy 传入。
"""

from __future__ import annotations

import math
import os
import struct
import xml.etree.ElementTree as ET
import zipfile

import numpy as np

import mesh_geom


class RefAnalysisError(ValueError):
    """输入格式、参数或几何计算错误（上层按 code/message 包装）。"""


# ------------------------------------------------------------ 网格加载

_AXIS_UV = {
    "x": (0, 1, 2),  # (axis_w, u, v): 切片平面 u=y, v=z；投影沿 x 看
    "y": (1, 0, 2),
    "z": (2, 0, 1),
}

_VIEW_AXES = {
    # view -> (u_axis, v_axis, w_axis)
    "top": (0, 1, 2),
    "front": (0, 2, 1),
    "right": (1, 2, 0),
    "xy": (0, 1, 2),
    "xz": (0, 2, 1),
    "yz": (1, 2, 0),
}

_3MF_UNIT_TO_MM = {
    "micron": 0.001,
    "millimeter": 1.0,
    "centimeter": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
}


def _tag(el):
    return el.tag.rsplit("}", 1)[-1]


def _local_name(name):
    return str(name).rsplit("}", 1)[-1]


def _attr(el, local):
    """取带任意命名空间的属性（如 p:path / p:UUID），没有则 None。"""
    for k, v in el.attrib.items():
        if _local_name(k) == local:
            return v
    return None


def _parse_3mf_transform(raw):
    """3MF transform 是 12 个数（4x3 行主序，行向量约定）。返回 (A, t) 行向量 p@A+t。"""
    if not raw:
        return np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64)
    vals = [float(x) for x in str(raw).replace(",", " ").split()]
    if len(vals) != 12:
        raise RefAnalysisError("3MF transform 需要 12 个数，收到 %d 个：%r" % (len(vals), raw))
    A = np.array(vals[:9], dtype=np.float64).reshape(3, 3)
    t = np.array(vals[9:12], dtype=np.float64)
    return A, t


def _compose_transform(local, parent):
    """先 local 后 parent；t 为行向量平移。"""
    Al, tl = local
    Ap, tp = parent
    return Al @ Ap, tl @ Ap + tp


def _apply_transform(points, transform):
    A, t = transform
    return points @ A + t


def _resolve_model_path(zip_paths, current, raw):
    """把 3MF production 扩展的 p:path 解析到 zip 内的模型路径。"""
    if not raw:
        return current
    cand = str(raw).replace("\\", "/").lstrip("/")
    pairs = {p.lower(): p for p in zip_paths}
    if cand.lower() in pairs:
        return pairs[cand.lower()]
    rel = (os.path.dirname(current) + "/" + cand).replace("//", "/").lstrip("./")
    if rel.lower() in pairs:
        return pairs[rel.lower()]
    raise RefAnalysisError("3MF 引用了不存在的模型文件：%s" % raw)


def _3mf_object_meshes(models, model_path, oid, parent_tf, scale, stack=None):
    """递归展开一个 3MF object 为 [(triangles_mm, label), ...]。"""
    stack = stack or ()
    ref_key = (model_path, str(oid))
    if ref_key in stack:
        raise RefAnalysisError("3MF 组件引用成环：object id=%s" % oid)
    model = models.get(model_path)
    if model is None:
        raise RefAnalysisError("3MF 模型文件未加载：%s" % model_path)
    obj = model["objects"].get(str(oid))
    if obj is None:
        raise RefAnalysisError("3MF build/component 引用了不存在的 object id=%s（%s）" % (oid, model_path))
    label = obj.get("name") or ("object_%s" % oid)
    if obj.get("triangles") is not None:
        tris = _apply_transform(obj["triangles"], parent_tf) * scale
        return [(tris, label)]
    out = []
    zip_paths = model["zip_paths"]
    for comp in obj.get("components") or []:
        local = _parse_3mf_transform(comp.get("transform"))
        child_tf = _compose_transform(local, parent_tf)
        comp_raw_path = comp.get("path")
        comp_path = _resolve_model_path(zip_paths, model_path, comp_raw_path) if comp_raw_path else model_path
        out.extend(_3mf_object_meshes(models, comp_path, comp.get("objectid"), child_tf, scale, stack + (ref_key,)))
    return out


def _parse_model_xml(raw_bytes, model_path, zip_paths):
    """解析单个 .model XML 的 resources。"""
    try:
        root = ET.fromstring(raw_bytes)
    except Exception as exc:  # noqa: BLE001
        raise RefAnalysisError("3MF 模型 XML 解析失败：%s（%s）" % (model_path, exc))
    unit_raw = root.attrib.get("unit", "millimeter")
    resources = None
    for child in list(root):
        if _tag(child) == "resources":
            resources = child
            break
    objects = {}
    if resources is not None:
        for el in list(resources):
            if _tag(el) != "object":
                continue
            oid = el.attrib.get("id")
            if oid is None:
                continue
            entry = {
                "id": oid,
                "name": el.attrib.get("name") or "",
                "type": el.attrib.get("type") or "",
            }
            mesh_el = None
            comps_el = None
            for sub in list(el):
                sub_name = _tag(sub)
                if sub_name == "mesh":
                    mesh_el = sub
                elif sub_name == "components":
                    comps_el = sub
            if mesh_el is not None:
                verts = []
                tris = []
                for sub in list(mesh_el):
                    sn = _tag(sub)
                    if sn == "vertices":
                        for v in list(sub):
                            if _tag(v) == "vertex":
                                verts.append([
                                    float(v.attrib.get("x", 0.0)),
                                    float(v.attrib.get("y", 0.0)),
                                    float(v.attrib.get("z", 0.0)),
                                ])
                    elif sn == "triangles":
                        for t in list(sub):
                            if _tag(t) == "triangle":
                                tris.append([
                                    int(t.attrib.get("v1", 0)),
                                    int(t.attrib.get("v2", 0)),
                                    int(t.attrib.get("v3", 0)),
                                ])
                if verts and tris:
                    v_arr = np.asarray(verts, dtype=np.float64)
                    t_arr = np.asarray(tris, dtype=np.int64)
                    entry["triangles"] = v_arr[t_arr]
            if comps_el is not None:
                comps = []
                for c in list(comps_el):
                    if _tag(c) == "component":
                        comps.append({
                            "objectid": c.attrib.get("objectid"),
                            "path": _attr(c, "path"),
                            "transform": c.attrib.get("transform"),
                        })
                entry["components"] = comps
            objects[str(oid)] = entry
    return {"path": model_path, "unit": unit_raw, "objects": objects, "zip_paths": zip_paths}


def parse_3mf(path):
    """解析 3MF（含 Bambu/Prusa 的 production 扩展多文件）→ 网格列表。"""
    if not os.path.isfile(path):
        raise RefAnalysisError("3MF 文件不存在：%s" % path)
    try:
        zf = zipfile.ZipFile(path, "r")
    except Exception as exc:  # noqa: BLE001
        raise RefAnalysisError("打不开 3MF（不是有效 zip）：%s（%s）" % (path, exc))
    with zf:
        names = zf.namelist()
        model_names = [n for n in names if n.lower().endswith(".model")]
        if not model_names:
            raise RefAnalysisError("3MF 里找不到 .model 文件：%s" % path)
        model_names.sort(key=lambda n: 0 if n.lower().endswith("3dmodel.model") else 1)
        root_name = model_names[0]
        models = {}
        for mn in model_names:
            try:
                raw = zf.read(mn)
            except Exception as exc:  # noqa: BLE001
                raise RefAnalysisError("读取 3MF 模型失败：%s（%s）" % (mn, exc))
            models[mn] = _parse_model_xml(raw, mn, names)
        try:
            root_root = ET.fromstring(zf.read(root_name))
        except Exception as exc:  # noqa: BLE001
            raise RefAnalysisError("3MF 根模型解析失败：%s（%s）" % (path, exc))
        # Bambu/Orca 的 model_settings.config 里有可读对象名，能标出 Small/Medium/Large 等
        settings_names = {}
        for meta_name in names:
            if not meta_name.lower().endswith("model_settings.config"):
                continue
            try:
                mroot = ET.fromstring(zf.read(meta_name))
            except Exception:  # noqa: BLE001
                continue
            for obj in mroot.iter():
                if _tag(obj) != "object" or not obj.attrib.get("id"):
                    continue
                for sub in list(obj):
                    if _tag(sub) in ("metadata", "part"):
                        for node in ([sub] + list(sub)):
                            if _tag(node) != "metadata":
                                continue
                            if node.attrib.get("key") == "name" and node.attrib.get("value"):
                                settings_names.setdefault(obj.attrib.get("id"), node.attrib.get("value"))
                                break
                        if obj.attrib.get("id") in settings_names:
                            break
    root_model = models[root_name]
    unit_raw = root_model["unit"]
    scale = _3MF_UNIT_TO_MM.get(str(unit_raw).strip().lower())
    if scale is None:
        raise RefAnalysisError("3MF unit 不支持：%r（支持 %s）" % (unit_raw, ", ".join(sorted(_3MF_UNIT_TO_MM))))

    build = None
    for child in list(root_root):
        if _tag(child) == "build":
            build = child
            break
    items = []
    if build is not None:
        for el in list(build):
            if _tag(el) == "item":
                items.append({
                    "objectid": el.attrib.get("objectid"),
                    "path": _attr(el, "path"),
                    "transform": el.attrib.get("transform"),
                    "partnumber": el.attrib.get("partnumber"),
                })
    if not items:
        for oid, obj in root_model["objects"].items():
            if obj.get("triangles") is not None:
                items.append({"objectid": oid, "path": None, "transform": None, "partnumber": None})

    out = []
    for idx, item in enumerate(items):
        tf = _parse_3mf_transform(item.get("transform"))
        item_path = _resolve_model_path(names, root_name, item.get("path")) if item.get("path") else root_name
        meshes = _3mf_object_meshes(models, item_path, item.get("objectid"), tf, scale)
        for sub_idx, (tris, label) in enumerate(meshes):
            if tris is None or tris.size == 0:
                continue
            name = settings_names.get(str(item.get("objectid"))) or label
            if item.get("partnumber"):
                name = "%s (%s)" % (name, item.get("partnumber"))
            if len(meshes) > 1:
                name = "%s/%s" % (label, sub_idx)
            if len(items) > 1 and idx:
                name = "%s #%d" % (name, idx + 1)
            out.append({
                "name": name,
                "object_id": str(item.get("objectid")),
                "build_index": idx,
                "triangles": np.asarray(tris, dtype=np.float64),
                "unit_scale": scale,
            })
    if not out:
        raise RefAnalysisError("3MF 里没有可解析的三角网格：%s" % path)
    return {"format": "3mf", "unit": unit_raw, "unit_scale": scale, "meshes": out}


def load_mesh_components(path):
    """读 STL / 3MF / OBJ / PLY / OFF / GLB / glTF 为组件列表 [{'name', 'index', 'triangles', ...}]（mm）。"""
    path = os.path.abspath(os.path.expanduser(str(path or "").strip()))
    if not path:
        raise RefAnalysisError("缺少网格文件路径")
    if not os.path.isfile(path):
        raise RefAnalysisError("文件不存在：%s" % path)
    ext = os.path.splitext(path)[1].lower()
    if ext in (".stl", ".stla", ".stlb"):
        mesh = mesh_geom.load_stl(path)
        tris = mesh.triangles
        return {
            "format": "stl",
            "unit": "mm",
            "path": path,
            "components": [{
                "index": 0,
                "name": os.path.splitext(os.path.basename(path))[0],
                "object_id": None,
                "build_index": 0,
                "triangles": tris,
            }],
        }
    if ext == ".3mf":
        parsed = parse_3mf(path)
        comps = []
        for i, item in enumerate(parsed["meshes"]):
            comps.append({
                "index": i,
                "name": item["name"],
                "object_id": item["object_id"],
                "build_index": item["build_index"],
                "triangles": item["triangles"],
            })
        return {
            "format": "3mf",
            "unit": parsed["unit"],
            "unit_scale": parsed["unit_scale"],
            "path": path,
            "components": comps,
        }
    # 多格式离线适配：OBJ / PLY / OFF / GLB / glTF（纯 Python + numpy，单位统一 mm）
    import mesh_io_extra
    if ext in mesh_io_extra.EXTRA_MESH_EXTENSIONS:
        try:
            loaded = mesh_io_extra.load_any_components(path)
        except mesh_io_extra.MeshFormatError as exc:
            raise RefAnalysisError(str(exc)) from exc
        return loaded
    raise RefAnalysisError(
        "不支持的网格格式 %s（纯离线支持 STL / 3MF / OBJ / PLY / OFF / GLB / glTF；"
        "STEP/IGES/SLDPRT 等 CAD 文件请先经 SolidWorks 原生导出 STL/3MF；"
        "FBX/BLEND 等重格式需先用 Blender 转出通用网格）" % ext)


def select_components(loaded, selector=None):
    comps = loaded["components"]
    if selector is None or selector == "" or selector == "all":
        return comps
    if isinstance(selector, bool):
        raise RefAnalysisError("component 选择器不能是布尔值")
    if isinstance(selector, (int, float)):
        idx = int(selector)
        if idx < 0 or idx >= len(comps):
            raise RefAnalysisError("component 索引 %s 越界（共 %d 个）" % (idx, len(comps)))
        return [comps[idx]]
    text = str(selector).strip()
    if text.isdigit():
        idx = int(text)
        if 0 <= idx < len(comps):
            return [comps[idx]]
    exact = [c for c in comps if c["name"] == text]
    if len(exact) == 1:
        return exact
    partial = [c for c in comps if text.lower() in c["name"].lower()]
    if len(partial) == 1:
        return partial
    if not partial:
        raise RefAnalysisError("找不到 component=%r；可选：%s" %
                               (text, "; ".join("%d:%s" % (c["index"], c["name"]) for c in comps)))
    raise RefAnalysisError("component=%r 命中多个：%s" %
                           (text, "; ".join("%d:%s" % (c["index"], c["name"]) for c in partial)))


def mesh_stats(triangles):
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    if tris.shape[0] == 0:
        raise RefAnalysisError("网格没有三角面")
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    cr = np.cross(e1, e2)
    area = float(np.sum(np.linalg.norm(cr, axis=1)) * 0.5)
    vol_signed = float(np.sum(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2]))) / 6.0)
    flat = tris.reshape(-1, 3)
    bmin = flat.min(axis=0)
    bmax = flat.max(axis=0)
    # 水密性用 mesh_geom 的焊接边判定
    try:
        mg = mesh_geom.Mesh(tris)
        watertight = bool(mg.watertight)
        verts = int(mg.vertices.shape[0])
    except Exception:  # noqa: BLE001
        watertight = None
        verts = int(np.unique(np.round(flat * 1e5).astype(np.int64), axis=0).shape[0])
    return {
        "triangles": int(tris.shape[0]),
        "vertices": verts,
        "bboxMin": [round(float(x), 4) for x in bmin],
        "bboxMax": [round(float(x), 4) for x in bmax],
        "bboxSize": [round(float(x), 4) for x in (bmax - bmin)],
        "bboxCenter": [round(float(x), 4) for x in ((bmin + bmax) * 0.5)],
        "areaMm2": round(area, 4),
        "volumeMm3": round(abs(vol_signed), 4),
        "signedVolumeMm3": round(vol_signed, 4),
        "watertight": watertight,
    }


# ------------------------------------------------------------ 切片

def _round_key(x, y, tol):
    return (int(round(x / tol)), int(round(y / tol)))


def _point_in_poly(x, y, poly):
    """射线法；poly [(u,v), ...]。"""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-30) + xi):
            inside = not inside
        j = i
    return inside


def _poly_area(poly):
    if len(poly) < 3:
        return 0.0
    arr = np.asarray(poly, dtype=np.float64)
    x = arr[:, 0]
    y = arr[:, 1]
    return float(0.5 * abs(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)))


def slice_triangles(triangles, axis, value, merge_tol=None):
    """用 axis=value 平面切三角网格，返回轮廓环与面积（mm/mm²）。"""
    axis_name = str(axis or "z").strip().lower()
    if axis_name not in _AXIS_UV:
        raise RefAnalysisError("axis 只能是 x/y/z，收到 %r" % (axis,))
    w_axis, u_axis, v_axis = _AXIS_UV[axis_name]
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    if tris.shape[0] == 0:
        return {"axis": axis_name, "valueMm": float(value), "loops": [], "areaMm2": 0.0,
                "bboxUvMm": None, "segmentCount": 0}
    flat = tris.reshape(-1, 3)
    span = float(np.max(flat.max(axis=0) - flat.min(axis=0))) or 1.0
    eps = max(1e-9, span * 1e-9)
    tol = float(merge_tol) if merge_tol not in (None, "") else max(1e-5, span * 2e-6)
    val = float(value)

    d = tris[:, :, w_axis] - val
    segments = []
    # 逐三角与平面求交（轴对齐平面；共面三角跳过避免重复边）
    for k in range(tris.shape[0]):
        dk = d[k]
        if np.all(dk > eps) or np.all(dk < -eps):
            continue
        if np.all(np.abs(dk) <= eps):
            continue
        v = tris[k]
        pts = []
        for i in range(3):
            j = (i + 1) % 3
            di = dk[i]
            dj = dk[j]
            if abs(di) <= eps and abs(dj) <= eps:
                continue
            if (di > eps and dj < -eps) or (di < -eps and dj > eps):
                t = di / (di - dj)
                pts.append(v[i] + t * (v[j] - v[i]))
            elif abs(di) <= eps and abs(dj) > eps:
                pts.append(v[i])
        if len(pts) < 2:
            continue
        # 去重
        uniq = []
        for p in pts:
            if all((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2 > tol * tol for q in uniq):
                uniq.append(p)
        if len(uniq) < 2:
            continue
        if len(uniq) == 2:
            a, b = uniq
        else:
            # 理论上最多 2 个交点；极端共顶点取最远两点
            best = (0.0, uniq[0], uniq[1])
            for i in range(len(uniq)):
                for j in range(i + 1, len(uniq)):
                    dist = float(np.linalg.norm(uniq[i] - uniq[j]))
                    if dist > best[0]:
                        best = (dist, uniq[i], uniq[j])
            a, b = best[1], best[2]
        pa = (float(a[u_axis]), float(a[v_axis]))
        pb = (float(b[u_axis]), float(b[v_axis]))
        if abs(pa[0] - pb[0]) + abs(pa[1] - pb[1]) <= tol:
            continue
        segments.append((pa, pb))

    if not segments:
        return {"axis": axis_name, "valueMm": val, "loops": [], "areaMm2": 0.0,
                "bboxUvMm": None, "segmentCount": 0}

    # 端点吸附到统一 key，串成环/链
    point_of = {}

    def key_of(p):
        k = _round_key(p[0], p[1], tol)
        if k not in point_of:
            point_of[k] = [p[0], p[1]]
        return k

    seg_keys = []
    adj = {}
    for a, b in segments:
        ka, kb = key_of(a), key_of(b)
        if ka == kb:
            continue
        idx = len(seg_keys)
        seg_keys.append((ka, kb))
        adj.setdefault(ka, []).append(idx)
        adj.setdefault(kb, []).append(idx)
    used = [False] * len(seg_keys)
    loops = []
    for si in range(len(seg_keys)):
        if used[si]:
            continue
        used[si] = True
        ka, kb = seg_keys[si]
        start = ka
        cur = kb
        keys = [ka]
        closed = False
        guard = 0
        while guard <= len(seg_keys) + 2:
            guard += 1
            keys.append(cur)
            if cur == start:
                closed = True
                keys.pop()  # 去掉重复闭合点
                break
            nxt = None
            for ei in adj.get(cur, []):
                if not used[ei]:
                    nxt = ei
                    break
            if nxt is None:
                break
            used[nxt] = True
            a, b = seg_keys[nxt]
            cur = b if a == cur else a
        pts = [point_of[k] for k in keys]
        # 清理连续重合点
        clean = []
        for p in pts:
            if not clean or (abs(p[0] - clean[-1][0]) + abs(p[1] - clean[-1][1]) > tol):
                clean.append(p)
        if len(clean) >= 2 and closed:
            if abs(clean[0][0] - clean[-1][0]) + abs(clean[0][1] - clean[-1][1]) <= tol:
                clean.pop()
        if len(clean) < (3 if closed else 2):
            continue
        # 去掉共线冗余点（只保留拐点）
        simp = []
        n = len(clean)
        for i in range(n):
            p0 = clean[(i - 1) % n] if closed else clean[max(0, i - 1)]
            p1 = clean[i]
            p2 = clean[(i + 1) % n] if closed else clean[min(n - 1, i + 1)]
            cross = (p1[0] - p0[0]) * (p2[1] - p1[1]) - (p1[1] - p0[1]) * (p2[0] - p1[0])
            if abs(cross) > tol * tol * 4:
                simp.append(p1)
        if len(simp) >= (3 if closed else 2):
            clean = simp
        loops.append({"points": [[round(float(x), 4), round(float(y), 4)] for x, y in clean],
                      "closed": closed, "areaMm2": round(_poly_area(clean), 4) if closed else 0.0})

    # 面积：按闭环嵌套深度做 even-odd 扣洞，避免依赖三角面朝向
    closed_loops = [lp for lp in loops if lp["closed"] and lp["areaMm2"] > 0]
    total_area = 0.0
    for i, lp in enumerate(closed_loops):
        if not lp["points"]:
            continue
        px, py = lp["points"][0]
        depth = 0
        for j, other in enumerate(closed_loops):
            if i == j or other["areaMm2"] <= lp["areaMm2"]:
                continue
            if _point_in_poly(px, py, other["points"]):
                depth += 1
        total_area += lp["areaMm2"] if depth % 2 == 0 else -lp["areaMm2"]
    total_area = max(0.0, total_area)

    # 闭环周长
    for lp in loops:
        pts = lp["points"]
        if len(pts) >= 2:
            arr = np.asarray(pts, dtype=np.float64)
            nxt = np.roll(arr, -1, axis=0) if lp["closed"] else arr[1:]
            prev = arr if lp["closed"] else arr[:-1]
            lp["perimeterMm"] = round(float(np.sum(np.linalg.norm(nxt - prev, axis=1))), 4)
        else:
            lp["perimeterMm"] = 0.0

    all_pts = np.asarray([p for lp in loops for p in lp["points"]], dtype=np.float64) if loops else np.empty((0, 2))
    bbox = None
    if all_pts.size:
        mn = all_pts.min(axis=0)
        mx = all_pts.max(axis=0)
        bbox = [round(float(mn[0]), 4), round(float(mn[1]), 4), round(float(mx[0]), 4), round(float(mx[1]), 4)]
    return {
        "axis": axis_name,
        "valueMm": round(val, 4),
        "loops": loops,
        "loopCount": len(loops),
        "closedLoopCount": len(closed_loops),
        "areaMm2": round(total_area, 4),
        "perimeterMm": round(sum(lp["perimeterMm"] for lp in closed_loops), 4),
        "bboxUvMm": bbox,
        "segmentCount": len(seg_keys),
        "mergeTolMm": round(tol, 6),
    }


def slice_mesh(triangles, axis="z", values=None, value=None):
    if values is None:
        if value is None:
            raise RefAnalysisError("切片需要 values 数组或 value")
        values = [value]
    if not isinstance(values, (list, tuple)):
        values = [values]
    if not values:
        raise RefAnalysisError("values 不能为空")
    out = []
    for v in values:
        try:
            fv = float(v)
        except (TypeError, ValueError):
            raise RefAnalysisError("切片值必须是数字，收到 %r" % (v,))
        out.append(slice_triangles(triangles, axis, fv))
    return out


# ------------------------------------------------------------ 投影 / 高度场

def _view_axes(view):
    key = str(view or "top").strip().lower()
    if key not in _VIEW_AXES:
        raise RefAnalysisError("view 只能是 top/front/right（或 xy/xz/yz），收到 %r" % (view,))
    return _VIEW_AXES[key]


def _projected_bounds(tris, view):
    u_axis, v_axis, w_axis = _view_axes(view)
    flat = tris.reshape(-1, 3)
    u = flat[:, u_axis]
    v = flat[:, v_axis]
    w = flat[:, w_axis]
    return (float(u.min()), float(v.min()), float(u.max()), float(v.max()),
            float(w.min()), float(w.max()))


def silhouette_mask(tris, view, u0, v0, u1, v1, step):
    """按固定网格栅格化二维投影轮廓（bool 掩膜，行 0 对应 v1 顶）。"""
    from PIL import Image, ImageDraw
    tris = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    u_axis, v_axis, _ = _view_axes(view)
    W = max(1, int(math.ceil((u1 - u0) / step - 1e-9)))
    H = max(1, int(math.ceil((v1 - v0) / step - 1e-9)))
    im = Image.new("L", (W, H), 0)
    draw = ImageDraw.Draw(im)
    uv = tris[:, :, [u_axis, v_axis]]
    for tri in uv:
        pts = [((p[0] - u0) / step, (v1 - p[1]) / step) for p in tri]
        draw.polygon(pts, fill=255)
    return np.asarray(im) > 0


def height_field(tris, view, u0, v0, u1, v1, step):
    """沿视轴取最大高度（wmax）的栅格高度场；空像素为 NaN。"""
    tris = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    u_axis, v_axis, w_axis = _view_axes(view)
    W = max(1, int(math.ceil((u1 - u0) / step - 1e-9)))
    H = max(1, int(math.ceil((v1 - v0) / step - 1e-9)))
    Z = np.full((H, W), -np.inf, dtype=np.float64)
    uv = tris[:, :, [u_axis, v_axis]]
    ww = tris[:, :, w_axis]
    for k in range(tris.shape[0]):
        p = uv[k]
        z = ww[k]
        u = (p[:, 0] - u0) / step
        v = (v1 - p[:, 1]) / step
        xmin = max(int(math.floor(u.min())), 0)
        xmax = min(int(math.ceil(u.max())), W - 1)
        ymin = max(int(math.floor(v.min())), 0)
        ymax = min(int(math.ceil(v.max())), H - 1)
        if xmax < xmin or ymax < ymin:
            continue
        xs = np.arange(xmin, xmax + 1) + 0.5
        ys = np.arange(ymin, ymax + 1) + 0.5
        XX, YY = np.meshgrid(xs, ys)
        den = (v[1] - v[2]) * (u[0] - u[2]) + (u[2] - u[1]) * (v[0] - v[2])
        if abs(den) < 1e-12:
            continue
        a = ((v[1] - v[2]) * (XX - u[2]) + (u[2] - u[1]) * (YY - v[2])) / den
        b = ((v[2] - v[0]) * (XX - u[2]) + (u[0] - u[2]) * (YY - v[2])) / den
        c = 1.0 - a - b
        m = (a >= -1e-7) & (b >= -1e-7) & (c >= -1e-7)
        if not m.any():
            continue
        zz = a * z[0] + b * z[1] + c * z[2]
        sub = Z[ymin:ymax + 1, xmin:xmax + 1]
        sub[m] = np.maximum(sub[m], zz[m])
    out = np.where(np.isfinite(Z), Z, np.nan)
    return out


def _choose_step(tris_list, view, step_mm=None, max_pixels=360):
    if step_mm not in (None, ""):
        step = float(step_mm)
        if step <= 0:
            raise RefAnalysisError("step_mm 必须大于 0")
    else:
        spans = []
        for tris in tris_list:
            u0, v0, u1, v1, _, _ = _projected_bounds(tris, view)
            spans.append(max(u1 - u0, v1 - v0))
        longest = max(spans) if spans else 1.0
        step = longest / float(max_pixels) if longest > 0 else 1.0
    return step


def _compare_view(tgt, ref, view, step, align="bbox_center"):
    tu0, tv0, tu1, tv1, tw0, tw1 = _projected_bounds(tgt, view)
    ru0, rv0, ru1, rv1, rw0, rw1 = _projected_bounds(ref, view)
    tgt_bbox = [tu0, tv0, tu1, tv1]
    ref_bbox = [ru0, rv0, ru1, rv1]
    offset = [0.0, 0.0]
    tgt_shifted = tgt
    if str(align).lower() == "bbox_center":
        tcx, tcy = (tu0 + tu1) * 0.5, (tv0 + tv1) * 0.5
        rcx, rcy = (ru0 + ru1) * 0.5, (rv0 + rv1) * 0.5
        offset = [rcx - tcx, rcy - tcy]
        if abs(offset[0]) > 1e-9 or abs(offset[1]) > 1e-9:
            u_axis, v_axis, _ = _view_axes(view)
            shift3 = np.zeros(3)
            shift3[u_axis] = offset[0]
            shift3[v_axis] = offset[1]
            tgt_shifted = tgt + shift3
    elif str(align).lower() not in ("none", ""):
        raise RefAnalysisError("align 只能是 bbox_center 或 none，收到 %r" % (align,))

    # 公共网格范围
    tu0, tv0, tu1, tv1, _, _ = _projected_bounds(tgt_shifted, view)
    u0 = min(tu0, ru0) - step
    v0 = min(tv0, rv0) - step
    u1 = max(tu1, ru1) + step
    v1 = max(tv1, rv1) + step
    W = int(math.ceil((u1 - u0) / step)) + 1
    H = int(math.ceil((v1 - v0) / step)) + 1
    if W <= 0 or H <= 0 or W * H > 4_000_000:
        raise RefAnalysisError("投影网格过大（%dx%d），请增大 step_mm" % (W, H))
    u1 = u0 + W * step
    v1 = v0 + H * step

    tmask = silhouette_mask(tgt_shifted, view, u0, v0, u1, v1, step)
    rmask = silhouette_mask(ref, view, u0, v0, u1, v1, step)
    inter = np.logical_and(tmask, rmask)
    union = np.logical_or(tmask, rmask)
    iou = float(inter.sum()) / float(union.sum()) if union.any() else 1.0
    missing = float(np.logical_and(rmask, ~tmask).sum()) * step * step
    extra = float(np.logical_and(tmask, ~rmask).sum()) * step * step
    metrics = {
        "view": view,
        "grid": {"originUvMm": [round(u0, 4), round(v0, 4)],
                 "stepMm": round(step, 4), "width": W, "height": H},
        "iou": round(iou, 5),
        "refAreaMm2": round(float(rmask.sum()) * step * step, 4),
        "targetAreaMm2": round(float(tmask.sum()) * step * step, 4),
        "missingAreaMm2": round(missing, 4),
        "extraAreaMm2": round(extra, 4),
        "bboxRefUvMm": [round(x, 4) for x in ref_bbox],
        "bboxTargetUvMm": [round(x, 4) for x in tgt_bbox],
        "alignOffsetUvMm": [round(offset[0], 4), round(offset[1], 4)],
    }
    return metrics, rmask, tmask, {"u0": u0, "v0": v0, "u1": u1, "v1": v1, "step": step, "W": W, "H": H}


def _height_compare(tgt, ref, view, grid, height_tol=0.3, t_base=None, r_base=None):
    u0, v0, u1, v1 = grid["u0"], grid["v0"], grid["u1"], grid["v1"]
    step = grid["step"]
    # 沿视轴的高度场；各自以整体网格在视轴方向的最低点（包围盒 min）为 0，
    # 避免摆放高度差污染对比，也不会把顶面自身最低点误当基准。
    th = height_field(tgt, view, u0, v0, u1, v1, step)
    rh = height_field(ref, view, u0, v0, u1, v1, step)
    t_valid = np.isfinite(th)
    r_valid = np.isfinite(rh)
    if not t_valid.any() or not r_valid.any():
        return None
    if t_base is None:
        t_base = float(np.nanmin(th))
    if r_base is None:
        r_base = float(np.nanmin(rh))
    t_base = float(t_base)
    r_base = float(r_base)
    th = th - t_base
    rh = rh - r_base
    both = t_valid & r_valid
    if not both.any():
        return {"overlapAreaMm2": 0.0, "meanAbsDzMm": None, "p95AbsDzMm": None,
                "maxAbsDzMm": None, "areaDzGtTolMm2": 0.0, "tolMm": float(height_tol),
                "refMinW": round(r_base, 4), "targetMinW": round(t_base, 4)}
    dz = np.abs(th - rh)[both]
    return {
        "overlapAreaMm2": round(float(both.sum()) * step * step, 4),
        "meanAbsDzMm": round(float(dz.mean()), 4),
        "p95AbsDzMm": round(float(np.percentile(dz, 95)), 4),
        "maxAbsDzMm": round(float(dz.max()), 4),
        "areaDzGtTolMm2": round(float((dz > float(height_tol)).sum()) * step * step, 4),
        "tolMm": round(float(height_tol), 4),
        "refMinW": round(r_base, 4),
        "targetMinW": round(t_base, 4),
        "heightView": view,
    }


# ------------------------------------------------------------ 出图

def _font(size=18):
    try:
        from PIL import ImageFont
        for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
            if os.path.isfile(p):
                return ImageFont.truetype(p, size)
    except Exception:  # noqa: BLE001
        pass
    try:
        from PIL import ImageFont
        return ImageFont.load_default()
    except Exception:  # noqa: BLE001
        return None


def _save_mask_png(mask, bounds, path, title="", color=(70, 110, 160)):
    from PIL import Image, ImageDraw
    H, W = mask.shape
    arr = np.full((H, W, 3), 255, dtype=np.uint8)
    arr[mask] = color
    scale = 2 if max(W, H) <= 500 else 1
    if scale != 1:
        arr = np.repeat(np.repeat(arr, scale, axis=0), scale, axis=1)
    im = Image.fromarray(arr)
    canvas = Image.new("RGB", (im.width, im.height + 34), "white")
    canvas.paste(im, (0, 34))
    if title:
        ImageDraw.Draw(canvas).text((8, 6), title, fill=(30, 30, 30), font=_font(18))
    canvas.save(path)
    return path


def _save_compare_sheet(metrics_list, masks, out_png, title=""):
    """masks: [(metrics, rmask, tmask), ...] 输出每视图一行三联（参考/当前/差异）。"""
    from PIL import Image, ImageDraw
    if not masks:
        return None
    cell = 300
    pad = 8
    gap = 12
    top = 42
    label_h = 24
    row_gap = 16
    W = cell * 3 + pad * 2 + gap * 2
    H = top + len(masks) * (cell + pad * 2 + label_h + row_gap)
    sheet = Image.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(sheet)
    dr.text((10, 8), title or "Shape check", fill=(30, 30, 30), font=_font(18))
    for row, (met, rmask, tmask) in enumerate(masks):
        Hm, Wm = rmask.shape
        union = np.logical_or(rmask, tmask)
        ys, xs = np.nonzero(union)
        if ys.size:
            y0c, y1c = max(0, int(ys.min()) - 2), min(Hm, int(ys.max()) + 3)
            x0c, x1c = max(0, int(xs.min()) - 2), min(Wm, int(xs.max()) + 3)
        else:
            y0c, y1c, x0c, x1c = 0, Hm, 0, Wm
        y_row = top + row * (cell + pad * 2 + label_h + row_gap)
        dr.text((pad, y_row), "%s  IoU=%.4f  missing=%.2f mm2  extra=%.2f mm2" % (
            met["view"], met["iou"], met["missingAreaMm2"], met["extraAreaMm2"]),
                fill=(30, 30, 30), font=_font(15))
        diff = np.full((y1c - y0c, x1c - x0c, 3), 255, dtype=np.uint8)
        r_sub = rmask[y0c:y1c, x0c:x1c]
        t_sub = tmask[y0c:y1c, x0c:x1c]
        diff[np.logical_and(r_sub, t_sub)] = (70, 150, 70)
        diff[np.logical_and(r_sub, ~t_sub)] = (230, 50, 50)
        diff[np.logical_and(~r_sub, t_sub)] = (50, 100, 235)
        panels = [
            ("Reference", (235, 140, 60)),
            ("Target", (70, 120, 210)),
        ]
        for col, (label, color) in enumerate(panels):
            sub = rmask[y0c:y1c, x0c:x1c] if col == 0 else tmask[y0c:y1c, x0c:x1c]
            a = np.full((sub.shape[0], sub.shape[1], 3), 255, dtype=np.uint8)
            a[sub] = color
            im = Image.fromarray(a)
            scale = min((cell - 8) / max(1, im.width), (cell - 8) / max(1, im.height))
            im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.NEAREST)
            x0 = pad + col * (cell + gap) + (cell - im.width) // 2
            y0 = y_row + label_h + (cell - im.height) // 2
            sheet.paste(im, (x0, y0))
        im = Image.fromarray(diff)
        scale = min((cell - 8) / max(1, im.width), (cell - 8) / max(1, im.height))
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.NEAREST)
        x0 = pad + 2 * (cell + gap) + (cell - im.width) // 2
        y0 = y_row + label_h + (cell - im.height) // 2
        sheet.paste(im, (x0, y0))
        for col, lab in enumerate(("Reference", "Target", "Diff (red=missing, blue=extra, green=overlap)")):
            dr.text((pad + col * (cell + gap) + 2, y_row + 16), lab, fill=(80, 80, 80), font=_font(11))
    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    sheet.save(out_png)
    return out_png


# ------------------------------------------------------------ 高层比较

def compare_meshes(tgt_tris, ref_tris, views=None, step_mm=None, align="bbox_center",
                   height_view="top", height_tol_mm=0.3, checks=None,
                   out_png=None, title=""):
    """对比两套三角网格的投影轮廓与高度场。返回 JSON 可序列化结果。"""
    tgt = np.asarray(tgt_tris, dtype=np.float64).reshape(-1, 3, 3)
    ref = np.asarray(ref_tris, dtype=np.float64).reshape(-1, 3, 3)
    if tgt.shape[0] == 0 or ref.shape[0] == 0:
        raise RefAnalysisError("对比双方都必须有三角面")
    views = list(views or ["top", "front", "right"])
    checks = set(checks or ["silhouette", "height", "bbox"])
    valid = []
    for v in views:
        _view_axes(v)
    metrics = {}
    sheet_masks = []
    grids = {}
    for v in views:
        step = _choose_step([tgt, ref], v, step_mm)
        met, rmask, tmask, grid = _compare_view(tgt, ref, v, step, align)
        metrics["silhouette_" + v] = met
        grids[v] = grid
        sheet_masks.append((met, rmask, tmask))
    height_metrics = None
    if "height" in checks and height_view:
        hv = str(height_view).strip().lower()
        if hv not in grids:
            # 需要额外计算该视图的高度；按同一步长栅格
            step = _choose_step([tgt, ref], hv, step_mm)
            _, _, _, grid = _compare_view(tgt, ref, hv, step, align)
        else:
            step = grids[hv]["step"] if hv in grids else _choose_step([tgt, ref], hv, step_mm)
        # 使用与 silhouette 相同的对齐偏移：把 target 平移到与网格一致
        # _compare_view 内部已平移 target；这里重算时按相同 align 逻辑
        tu0, tv0, tu1, tv1, _, _ = _projected_bounds(tgt, hv)
        ru0, rv0, ru1, rv1, _, _ = _projected_bounds(ref, hv)
        if str(align).lower() == "bbox_center":
            off = [(ru0 + ru1 - tu0 - tu1) * 0.5, (rv0 + rv1 - tv0 - tv1) * 0.5]
            u_axis, v_axis, _ = _view_axes(hv)
            shift3 = np.zeros(3)
            shift3[u_axis] = off[0]
            shift3[v_axis] = off[1]
            tgt_for_h = tgt + shift3
        else:
            tgt_for_h = tgt
        # 公共网格与 silhouette 一样大
        tg0, tg1, tg2, tg3, _, _ = _projected_bounds(tgt_for_h, hv)
        u0 = min(tg0, ru0) - step
        v0 = min(tg1, rv0) - step
        u1 = max(tg2, ru1) + step
        v1 = max(tg3, rv1) + step
        W = int(math.ceil((u1 - u0) / step)) + 1
        H = int(math.ceil((v1 - v0) / step)) + 1
        u1 = u0 + W * step
        v1 = v0 + H * step
        tg_w0 = _projected_bounds(tgt_for_h, hv)[4]
        rf_w0 = _projected_bounds(ref, hv)[4]
        height_metrics = _height_compare(tgt_for_h, ref, hv,
                                         {"u0": u0, "v0": v0, "u1": u1, "v1": v1, "step": step},
                                         height_tol_mm, t_base=tg_w0, r_base=rf_w0)
        if height_metrics:
            height_metrics["grid"] = {"originUvMm": [round(u0, 4), round(v0, 4)],
                                      "stepMm": round(step, 4), "width": W, "height": H}
            metrics["height_" + hv] = height_metrics

    # bbox 对比：三轴尺寸差
    tstat = mesh_stats(tgt)
    rstat = mesh_stats(ref)
    tsize = np.array(tstat["bboxSize"])
    rsize = np.array(rstat["bboxSize"])
    delta = None
    bbox_delta = [round(float(abs(tsize[i] - rsize[i])), 4) for i in range(3)]
    bbox_meta = {
        "refSizeMm": rstat["bboxSize"],
        "targetSizeMm": tstat["bboxSize"],
        "deltaSizeMm": bbox_delta,
        "maxDeltaSizeMm": round(max(bbox_delta), 4),
    }
    metrics["bbox"] = bbox_meta

    artifact = None
    if out_png:
        artifact = _save_compare_sheet(
            [m[0] for m in sheet_masks], sheet_masks, out_png,
            title=title or ("IoU " + ", ".join("%s=%.3f" % (m[0]["view"], m[0]["iou"]) for m in sheet_masks)))
    return {
        "views": views,
        "checks": sorted(checks),
        "metrics": metrics,
        "artifacts": [artifact] if artifact else [],
    }


def compare_target_to_components(target_tris, loaded, selector=None, views=None, checks=None,
                                 step_mm=None, align="bbox_center", height_view="top",
                                 height_tol_mm=0.3, out_png=None, max_components=16):
    """把目标网格与参考文件的一个/多个组件比较；多组件时给每个打分并选最佳。"""
    comps = select_components(loaded, selector)
    if len(comps) > int(max_components):
        raise RefAnalysisError(
            "参考文件含 %d 个组件，超过一次比较多组件上限 %d，请用 component 指定" %
            (len(comps), int(max_components)))
    results = []
    for comp in comps:
        res = compare_meshes(
            target_tris, comp["triangles"], views=views, step_mm=step_mm, align=align,
            height_view=height_view, height_tol_mm=height_tol_mm, checks=checks)
        sil = [v["iou"] for k, v in res["metrics"].items() if k.startswith("silhouette_")]
        score = float(sum(sil) / len(sil)) if sil else 0.0
        results.append({
            "index": comp["index"],
            "name": comp["name"],
            "score": round(score, 5),
            "metrics": res["metrics"],
        })
    best = max(results, key=lambda r: r["score"])
    artifacts = []
    if out_png:
        best_comp = next(c for c in comps if c["index"] == best["index"])
        res = compare_meshes(
            target_tris, best_comp["triangles"], views=views, step_mm=step_mm, align=align,
            height_view=height_view, height_tol_mm=height_tol_mm, checks=checks,
            out_png=out_png,
            title="Target vs %s" % best_comp["name"])
        artifacts = res["artifacts"]
    return {
        "bestIndex": best["index"],
        "bestName": best["name"],
        "bestScore": best["score"],
        "metrics": best["metrics"],
        "components": [{
            "index": r["index"], "name": r["name"], "score": r["score"],
            "silhouetteIoU": {k.replace("silhouette_", ""): v["iou"]
                              for k, v in r["metrics"].items() if k.startswith("silhouette_")},
            "heightP95Mm": (r["metrics"].get("height_" + (height_view or "top"), {}) or {}).get("p95AbsDzMm")
            if isinstance(r["metrics"].get("height_" + (height_view or "top")), dict) else None,
            "maxBboxDeltaMm": r["metrics"]["bbox"]["maxDeltaSizeMm"],
        } for r in results],
        "artifacts": artifacts,
    }


def render_views(tris, views=None, step_mm=None, out_dir=None, prefix="mesh", max_pixels=360):
    """把网格的三视图轮廓掩膜画成 PNG（不依赖参考，用来人工/视觉核对）。"""
    tris = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    views = list(views or ["top", "front", "right"])
    out = {"views": {}, "artifacts": []}
    for v in views:
        _view_axes(v)
        step = _choose_step([tris], v, step_mm, max_pixels=max_pixels)
        u0, v0, u1, v1, w0, w1 = _projected_bounds(tris, v)
        u0 -= step
        v0 -= step
        u1 += step
        v1 += step
        mask = silhouette_mask(tris, v, u0, v0, u1, v1, step)
        m = {
            "view": v,
            "grid": {"originUvMm": [round(u0, 4), round(v0, 4)], "stepMm": round(step, 4),
                     "width": int(mask.shape[1]), "height": int(mask.shape[0])},
            "areaMm2": round(float(mask.sum()) * step * step, 4),
            "bboxUvMm": [round(u0 + step, 4), round(v0 + step, 4), round(u1 - step, 4), round(v1 - step, 4)],
            "wRangeMm": [round(w0, 4), round(w1, 4)],
        }
        out["views"][v] = m
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
            p = os.path.join(out_dir, "%s_%s.png" % (prefix, v))
            _save_mask_png(mask, m["grid"], p, title="%s %s  area=%.2f mm2" % (prefix, v, m["areaMm2"]))
            out["artifacts"].append(p)
    return out