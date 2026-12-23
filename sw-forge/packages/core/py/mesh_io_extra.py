"""sw-forge 多格式离线网格适配。

现有 ref_analysis 原本只读 STL / 3MF；本模块补齐常见网格格式（纯 Python + numpy）：
  - OBJ、PLY（ASCII / binary LE / BE）、OFF、GLB / glTF 2.0（静态三角网格）。
  - 统一输出与 ref_analysis.load_mesh_components 相同的组件结构，并可写出 STL / 3MF（mm）。
  - 不硬解 CAD 实体或 Blender 重格式：STEP/IGES/SLDPRT 等由 SolidWorks 原生
    打开并导出；FBX/BLEND/DAE 等后续走可选 Blender 适配器；图纸/图片保持参考登记。
  - 单位：glTF 规范默认米 -> mm（×1000）；OBJ/PLY/OFF 无自带单位，默认按 mm。

设计参考同行项目的格式适配层 + 写后回读校验思路；不写死零件、尺寸或固定阈值。
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import struct
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote

import numpy as np


class MeshFormatError(ValueError):
    """输入文件无法按当前适配器解析。"""


UNIT_TO_MM = {
    "m": 1000.0,
    "meter": 1000.0,
    "cm": 10.0,
    "mm": 1.0,
    "millimeter": 1.0,
    "in": 25.4,
    "inch": 25.4,
    "ft": 304.8,
}

# 本模块纯离线直接读取的扩展名（STL / 3MF 已由 ref_analysis 原有内核处理）
EXTRA_MESH_EXTENSIONS = frozenset({".obj", ".ply", ".off", ".glb", ".gltf"})
CAD_ROUTE_EXTENSIONS = frozenset({
    ".step", ".stp", ".iges", ".igs", ".brep", ".sldprt", ".sldasm",
    ".x_t", ".x_b", ".sat",
})
BLENDER_ROUTE_EXTENSIONS = frozenset({".fbx", ".blend", ".dae", ".3ds", ".usd", ".usdz"})
DRAWING_ROUTE_EXTENSIONS = frozenset({".dxf", ".dwg", ".svg", ".pdf", ".png", ".jpg", ".jpeg"})
WRITE_FORMATS = (".stl", ".3mf")


def _triangles_from_faces(vertices, faces):
    """把顶点、三角面索引整理成 (M,3,3) 三角形数组，滤掉退化面。"""
    verts = np.asarray(vertices, dtype=np.float64)
    if verts.size == 0 or len(faces) == 0:
        return np.zeros((0, 3, 3), dtype=np.float64)
    f = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    valid = (f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])
    valid &= (f >= 0).all(axis=1) & (f < len(verts)).all(axis=1)
    f = f[valid]
    if len(f) == 0:
        return np.zeros((0, 3, 3), dtype=np.float64)
    return verts[f]


def _append_polygon(out_faces, indices):
    """多边形扇形三角化。"""
    idx = [int(v) for v in indices]
    if len(idx) < 3:
        return
    for k in range(1, len(idx) - 1):
        out_faces.append((idx[0], idx[k], idx[k + 1]))


# ---------------------------------------------------------------------------
# OBJ
# ---------------------------------------------------------------------------
def read_obj(path):
    """读取 OBJ：支持 v、f（含 v/vt/vn、负索引、多边形扇形三角化）、o / g 分组。"""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    # 合并反斜杠续行
    lines = []
    buf = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        lines.append(buf + line)
        buf = ""
    if buf:
        lines.append(buf)

    verts = []
    parts = {}
    order = []
    cur_obj = ""
    cur_group = ""
    any_object = False

    def ensure(name):
        if name not in parts:
            parts[name] = []
            order.append(name)
        return name

    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        toks = s.split()
        head = toks[0]
        if head == "v" and len(toks) >= 4:
            try:
                verts.append((float(toks[1]), float(toks[2]), float(toks[3])))
            except ValueError:
                continue
        elif head == "o":
            any_object = True
            cur_obj = " ".join(toks[1:]).strip() or "object"
            cur_group = ""
            ensure(cur_obj)
        elif head == "g":
            cur_group = " ".join(toks[1:]).strip() or "group"
            if not any_object:
                ensure(cur_group)
        elif head == "f" and len(toks) >= 4:
            name = cur_obj or cur_group or "part"
            ensure(name)
            idxs = []
            for tok in toks[1:]:
                first = tok.split("/")[0]
                try:
                    i = int(first)
                except ValueError:
                    continue
                if i < 0:
                    i = len(verts) + i
                else:
                    i -= 1
                idxs.append(i)
            _append_polygon(parts[name], idxs)

    comps = []
    for name in order:
        tris = _triangles_from_faces(verts, parts[name])
        if len(tris):
            comps.append({"name": name, "triangles": tris})
    if not comps:
        raise MeshFormatError("OBJ 没有可解析的三角面：%s" % path)
    return comps


# ---------------------------------------------------------------------------
# PLY
# ---------------------------------------------------------------------------
_PLY_TYPES = {
    "char": "i1", "int8": "i1",
    "uchar": "u1", "uint8": "u1",
    "short": "i2", "int16": "i2",
    "ushort": "u2", "uint16": "u2",
    "int": "i4", "int32": "i4",
    "uint": "u4", "uint32": "u4",
    "float": "f4", "float32": "f4",
    "double": "f8", "float64": "f8",
}
_PLY_STRUCT = {
    "i1": "b", "u1": "B", "i2": "h", "u2": "H",
    "i4": "i", "u4": "I", "f4": "f", "f8": "d",
}


def _ply_type(name):
    key = str(name).strip().lower()
    if key not in _PLY_TYPES:
        raise MeshFormatError("PLY 不支持的数据类型：%s" % name)
    return _PLY_TYPES[key]


def read_ply(path):
    data = Path(path).read_bytes()
    pos = 0
    header = []
    while True:
        nl = data.find(b"\n", pos)
        if nl < 0:
            raise MeshFormatError("PLY 头缺少 end_header：%s" % path)
        line = data[pos:nl].decode("ascii", errors="replace").strip()
        pos = nl + 1
        header.append(line)
        if line == "end_header":
            break

    fmt = None
    elements = []
    for line in header:
        if not line or line.startswith("comment") or line.startswith("obj_info"):
            continue
        toks = line.split()
        if toks[0] == "format" and len(toks) >= 2:
            fmt = toks[1]
        elif toks[0] == "element" and len(toks) >= 3:
            elements.append({"name": toks[1], "count": int(toks[2]), "props": []})
        elif toks[0] == "property" and elements:
            if len(toks) >= 5 and toks[1] == "list":
                elements[-1]["props"].append({
                    "name": toks[4], "list": True,
                    "count_type": toks[2], "item_type": toks[3],
                })
            elif len(toks) >= 3:
                elements[-1]["props"].append({
                    "name": toks[2], "list": False, "type": toks[1],
                })
    if fmt not in {"ascii", "binary_little_endian", "binary_big_endian"}:
        raise MeshFormatError("PLY 不支持的 format：%s" % fmt)

    verts = []
    faces = []

    if fmt == "ascii":
        tokens = data[pos:].decode("utf-8", errors="replace").split()
        ti = 0

        def take():
            nonlocal ti
            if ti >= len(tokens):
                raise MeshFormatError("PLY ASCII 数据不完整：%s" % path)
            t = tokens[ti]
            ti += 1
            return t

        for el in elements:
            for _ in range(el["count"]):
                row = {}
                for prop in el["props"]:
                    if prop["list"]:
                        n = int(take())
                        vals = [int(take()) if _ply_type(prop["item_type"]).startswith(("i", "u")) else float(take())
                                for _ in range(n)]
                        row[prop["name"]] = vals
                    else:
                        t = take()
                        row[prop["name"]] = int(t) if _ply_type(prop["type"]).startswith(("i", "u")) else float(t)
                if el["name"] == "vertex":
                    verts.append((float(row.get("x", 0.0)), float(row.get("y", 0.0)), float(row.get("z", 0.0))))
                elif el["name"] == "face":
                    vals = None
                    for prop in el["props"]:
                        if prop["list"]:
                            vals = row.get(prop["name"])
                            break
                    if vals:
                        _append_polygon(faces, vals)
    else:
        endian = "<" if fmt == "binary_little_endian" else ">"
        body = data[pos:]
        bp = 0
        for el in elements:
            props = el["props"]
            has_list = any(p["list"] for p in props)
            if not has_list:
                dtype_fields = []
                for idx, p in enumerate(props):
                    dtype_fields.append(("p%d" % idx, endian + _ply_type(p["type"])))
                dt = np.dtype(dtype_fields)
                need = el["count"] * dt.itemsize
                if bp + need > len(body):
                    raise MeshFormatError("PLY 二进制数据不完整：%s" % path)
                if el["name"] == "vertex":
                    arr = np.frombuffer(body, dtype=dt, count=el["count"], offset=bp)
                    names = {p["name"]: "p%d" % i for i, p in enumerate(props)}
                    xs = arr[names["x"]] if "x" in names else np.zeros(el["count"])
                    ys = arr[names["y"]] if "y" in names else np.zeros(el["count"])
                    zs = arr[names["z"]] if "z" in names else np.zeros(el["count"])
                    verts.extend(zip(xs.astype(float), ys.astype(float), zs.astype(float)))
                bp += need
                continue

            for _ in range(el["count"]):
                row = {}
                for p in props:
                    if p["list"]:
                        ct = endian + _PLY_STRUCT[_ply_type(p["count_type"])]
                        csize = struct.calcsize(ct)
                        if bp + csize > len(body):
                            raise MeshFormatError("PLY 二进制数据不完整：%s" % path)
                        n = struct.unpack_from(ct, body, bp)[0]
                        bp += csize
                        it = endian + _PLY_STRUCT[_ply_type(p["item_type"])]
                        isize = struct.calcsize(it)
                        need = n * isize
                        if bp + need > len(body):
                            raise MeshFormatError("PLY 二进制数据不完整：%s" % path)
                        vals = list(struct.unpack_from(endian + str(n) + _PLY_STRUCT[_ply_type(p["item_type"])], body, bp)) if n else []
                        bp += need
                        row[p["name"]] = vals
                    else:
                        st = endian + _PLY_STRUCT[_ply_type(p["type"])]
                        size = struct.calcsize(st)
                        if bp + size > len(body):
                            raise MeshFormatError("PLY 二进制数据不完整：%s" % path)
                        row[p["name"]] = struct.unpack_from(st, body, bp)[0]
                        bp += size
                if el["name"] == "vertex":
                    verts.append((float(row.get("x", 0.0)), float(row.get("y", 0.0)), float(row.get("z", 0.0))))
                elif el["name"] == "face":
                    vals = None
                    for p in props:
                        if p["list"]:
                            vals = row.get(p["name"])
                            break
                    if vals:
                        _append_polygon(faces, vals)

    tris = _triangles_from_faces(verts, faces)
    if len(tris) == 0:
        raise MeshFormatError("PLY 没有可解析的三角面：%s" % path)
    return [{"name": Path(path).stem, "triangles": tris}]


# ---------------------------------------------------------------------------
# OFF
# ---------------------------------------------------------------------------
def read_off(path):
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    lines = []
    for raw in text.splitlines():
        s = raw.split("#", 1)[0].strip()
        if s:
            lines.append(s)
    if not lines:
        raise MeshFormatError("OFF 文件为空：%s" % path)
    toks = " ".join(lines).split()
    header = toks[0].upper()
    if header not in {"OFF", "COFF", "NOFF", "STOFF"}:
        raise MeshFormatError("OFF 文件头无法识别：%s" % toks[0])
    if len(toks) < 4:
        raise MeshFormatError("OFF 头缺少顶点/面数量：%s" % path)
    try:
        nv, nf, _ne = int(toks[1]), int(toks[2]), int(toks[3])
    except ValueError as exc:
        raise MeshFormatError("OFF 头数量无效：%s" % path) from exc
    idx = 4
    extra_per_vertex = 0
    if header == "COFF":
        extra_per_vertex = 1
    elif header == "NOFF":
        extra_per_vertex = 3
    elif header == "STOFF":
        extra_per_vertex = 2
    verts = []
    for _ in range(nv):
        if idx + 3 > len(toks):
            raise MeshFormatError("OFF 顶点数据不完整：%s" % path)
        verts.append((float(toks[idx]), float(toks[idx + 1]), float(toks[idx + 2])))
        idx += 3 + extra_per_vertex
    faces = []
    for _ in range(nf):
        if idx >= len(toks):
            raise MeshFormatError("OFF 面数据不完整：%s" % path)
        n = int(toks[idx])
        idx += 1
        if n < 3 or idx + n > len(toks):
            raise MeshFormatError("OFF 面索引无效：%s" % path)
        vals = [int(toks[idx + k]) for k in range(n)]
        idx += n
        _append_polygon(faces, vals)
    tris = _triangles_from_faces(verts, faces)
    if len(tris) == 0:
        raise MeshFormatError("OFF 没有可解析的三角面：%s" % path)
    return [{"name": Path(path).stem, "triangles": tris}]


# ---------------------------------------------------------------------------
# GLB / glTF
# ---------------------------------------------------------------------------
_GLTF_COMPONENT_DTYPES = {
    5120: np.dtype("<i1"),
    5121: np.dtype("<u1"),
    5122: np.dtype("<i2"),
    5123: np.dtype("<u2"),
    5125: np.dtype("<u4"),
    5126: np.dtype("<f4"),
}
_GLTF_TYPE_COMPONENTS = {
    "SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4,
    "MAT2": 4, "MAT3": 9, "MAT4": 16,
}


def _load_gltf_document(path):
    path = Path(path)
    if path.suffix.lower() == ".glb":
        data = path.read_bytes()
        if len(data) < 20 or data[:4] != b"glTF":
            raise MeshFormatError("不是有效的 GLB 文件：%s" % path)
        version, _length = struct.unpack_from("<II", data, 4)
        if version != 2:
            raise MeshFormatError("仅支持 glTF 2.0 GLB，当前版本：%s" % version)
        pos = 12
        doc = None
        bin_chunk = b""
        while pos + 8 <= len(data):
            clen, ctype = struct.unpack_from("<II", data, pos)
            pos += 8
            chunk = data[pos:pos + clen]
            pos += clen
            if ctype == 0x4E4F534A:  # JSON
                doc = json.loads(chunk.decode("utf-8", errors="replace").rstrip("\x00 \t\r\n"))
            elif ctype == 0x004E4942:  # BIN
                bin_chunk = chunk
        if doc is None:
            raise MeshFormatError("GLB 缺少 JSON 块：%s" % path)
        doc["_bin_chunk"] = bin_chunk
        return doc, path.parent
    else:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise MeshFormatError("glTF JSON 读取失败：%s" % path) from exc
        return doc, path.parent


def _read_gltf_buffers(doc, base_dir):
    chunk = doc.get("_bin_chunk", b"")
    buffers = []
    for idx, b in enumerate(doc.get("buffers", [])):
        uri = b.get("uri")
        if not uri:
            buffers.append(chunk)
            continue
        if uri.startswith("data:"):
            try:
                b64 = uri.split(",", 1)[1]
                buffers.append(base64.b64decode(b64))
            except Exception as exc:
                raise MeshFormatError("glTF data URI 解码失败") from exc
        else:
            target = (base_dir / unquote(uri)).resolve()
            if not target.is_file():
                raise MeshFormatError("glTF 外部缓冲不存在：%s" % target)
            buffers.append(target.read_bytes())
    return buffers


def _gltf_accessor(doc, buffers, acc_idx):
    acc = doc["accessors"][acc_idx]
    if "sparse" in acc:
        raise MeshFormatError("暂不支持 glTF sparse accessor（accessor=%d）" % acc_idx)
    ctype = acc["componentType"]
    if ctype not in _GLTF_COMPONENT_DTYPES:
        raise MeshFormatError("不支持的 glTF componentType：%s" % ctype)
    dt = _GLTF_COMPONENT_DTYPES[ctype]
    comps = _GLTF_TYPE_COMPONENTS.get(acc["type"])
    if comps is None:
        raise MeshFormatError("不支持的 glTF accessor 类型：%s" % acc["type"])
    count = int(acc["count"])
    if "bufferView" not in acc:
        # 全部为 0 的 accessor
        return np.zeros((count, comps), dtype=np.float64), acc
    bv = doc["bufferViews"][acc["bufferView"]]
    buf_idx = int(bv.get("buffer", 0))
    if buf_idx >= len(buffers):
        raise MeshFormatError("glTF bufferView 引用了不存在的 buffer")
    buf = buffers[buf_idx]
    base = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    stride = bv.get("byteStride")
    if stride:
        if base + (count - 1) * int(stride) + comps * dt.itemsize > len(buf):
            raise MeshFormatError("glTF accessor 超出 buffer 长度")
        arr = np.ndarray(
            shape=(count, comps), dtype=dt, buffer=buf, offset=base,
            strides=(int(stride), dt.itemsize),
        ).astype(np.float64)
    else:
        need = count * comps * dt.itemsize
        if base + need > len(buf):
            raise MeshFormatError("glTF accessor 超出 buffer 长度")
        arr = np.frombuffer(buf, dtype=dt, count=count * comps, offset=base).reshape(count, comps).astype(np.float64)
    if acc.get("normalized") and ctype != 5126:
        info = np.iinfo(dt)
        denom = max(abs(info.min), info.max)
        arr = arr / float(denom)
    return arr, acc


def _gltf_node_matrix(node):
    if "matrix" in node:
        vals = np.asarray(node["matrix"], dtype=np.float64)
        if vals.size != 16:
            raise MeshFormatError("glTF node.matrix 长度不是 16")
        return vals.reshape((4, 4), order="F")
    m = np.eye(4, dtype=np.float64)
    t = np.asarray(node.get("translation", [0, 0, 0]), dtype=np.float64)
    r = np.asarray(node.get("rotation", [0, 0, 0, 1]), dtype=np.float64)
    s = np.asarray(node.get("scale", [1, 1, 1]), dtype=np.float64)
    if len(t) != 3 or len(r) != 4 or len(s) != 3:
        raise MeshFormatError("glTF node TRS 分量长度无效")
    x, y, z, w = r
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n > 0:
        x, y, z, w = x / n, y / n, z / n, w / n
    rot = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), 0],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), 0],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), 0],
        [0, 0, 0, 1],
    ], dtype=np.float64)
    scale_m = np.eye(4, dtype=np.float64)
    scale_m[0, 0], scale_m[1, 1], scale_m[2, 2] = s
    trans_m = np.eye(4, dtype=np.float64)
    trans_m[:3, 3] = t
    return trans_m @ rot @ scale_m


def read_gltf(path, *, unit="m", unit_scale=None):
    """读取 .glb / .gltf（glTF 2.0），按节点装配世界变换，默认把米换算为毫米。"""
    path = Path(path)
    doc, base_dir = _load_gltf_document(path)
    required = set(str(x) for x in doc.get("extensionsRequired", []))
    blocked = [x for x in ("KHR_draco_mesh_compression", "EXT_meshopt_compression", "KHR_mesh_quantization") if x in required]
    if blocked:
        raise MeshFormatError(
            "暂不支持 glTF 压缩/量化扩展：%s；请先用 Blender / 外部工具转标准 GLB 或 OBJ" % ", ".join(blocked))
    buffers = _read_gltf_buffers(doc, base_dir)
    nodes = doc.get("nodes", [])
    meshes = doc.get("meshes", [])
    scenes = doc.get("scenes", [])
    scene_idx = doc.get("scene", 0)
    if scenes:
        if scene_idx < 0 or scene_idx >= len(scenes):
            scene_idx = 0
        roots = list(scenes[scene_idx].get("nodes", []))
    else:
        roots = list(range(len(nodes)))
    if nodes:
        child_set = set()
        for n in nodes:
            child_set.update(n.get("children", []))
        roots = [r for r in roots if r not in child_set] or [i for i in range(len(nodes)) if i not in child_set]

    if unit_scale is not None:
        scale = float(unit_scale)
    else:
        # 严格按 glTF 规范默认 1 单位 = 1 米 -> 毫米；允许显式指定源单位
        scale = UNIT_TO_MM.get(str(unit).lower())
        if scale is None:
            raise MeshFormatError("不支持的 glTF 单位：%s" % unit)

    components = []
    warnings = []
    used_names = {}

    def unique_name(raw):
        base = raw or "mesh"
        c = used_names.get(base, 0) + 1
        used_names[base] = c
        return base if c == 1 else "%s #%d" % (base, c)

    def visit(node_idx, parent_world):
        if node_idx < 0 or node_idx >= len(nodes):
            return
        node = nodes[node_idx]
        world = parent_world @ _gltf_node_matrix(node)
        if "mesh" in node:
            mesh_idx = node["mesh"]
            if 0 <= mesh_idx < len(meshes):
                mesh = meshes[mesh_idx]
                node_name = node.get("name") or mesh.get("name") or ("mesh_%d" % mesh_idx)
                primitives = mesh.get("primitives", [])
                for pi, prim in enumerate(primitives):
                    mode = int(prim.get("mode", 4))
                    if mode != 4:
                        warnings.append("跳过非三角图元 mode=%s（节点 %s）" % (mode, node_name))
                        continue
                    attrs = prim.get("attributes", {})
                    if "POSITION" not in attrs:
                        warnings.append("跳过缺少 POSITION 的图元（节点 %s）" % node_name)
                        continue
                    positions, _ = _gltf_accessor(doc, buffers, attrs["POSITION"])
                    if positions.shape[1] < 3:
                        warnings.append("跳过 POSITION 维度不足的图元（节点 %s）" % node_name)
                        continue
                    if "indices" in prim:
                        idx_arr, _ = _gltf_accessor(doc, buffers, prim["indices"])
                        indices = idx_arr.reshape(-1).astype(np.int64)
                    else:
                        indices = np.arange(len(positions), dtype=np.int64)
                    if len(indices) < 3 or len(indices) % 3 != 0:
                        warnings.append("跳过顶点数不是 3 的倍数的图元（节点 %s）" % node_name)
                        continue
                    if indices.max() >= len(positions) or indices.min() < 0:
                        raise MeshFormatError("glTF 索引越界（节点 %s）" % node_name)
                    p3 = positions[:, :3].copy()
                    p3 = p3 @ world[:3, :3].T + world[:3, 3]
                    tris = p3[indices].reshape(-1, 3, 3) * scale
                    if len(tris) == 0:
                        continue
                    name = node_name if len(primitives) == 1 else "%s/%d" % (node_name, pi)
                    components.append({"name": unique_name(name), "triangles": tris})
        for child in node.get("children", []):
            visit(child, world)

    for r in roots:
        visit(r, np.eye(4, dtype=np.float64))
    if not components:
        raise MeshFormatError("glTF/GLB 中没有可解析的三角网格：%s" % path)
    return components, warnings


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------
def load_any_components(path, *, unit_scale=None, glb_unit="m"):
    """读取 STL/3MF 之外的新增网格格式，返回统一组件结构。

    返回：{"format","unit","unit_scale","path","components":[{"index","name","triangles"}], "warnings"}
    """
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise MeshFormatError("文件不存在：%s" % p)
    ext = p.suffix.lower()
    warnings = []

    if ext == ".obj":
        parts = read_obj(p)
        fmt, unit, used_scale = "obj", "unitless", 1.0
    elif ext == ".ply":
        parts = read_ply(p)
        fmt, unit, used_scale = "ply", "unitless", 1.0
    elif ext == ".off":
        parts = read_off(p)
        fmt, unit, used_scale = "off", "unitless", 1.0
    elif ext in {".glb", ".gltf"}:
        parts, warnings = read_gltf(p, unit=glb_unit, unit_scale=unit_scale)
        fmt = "glb" if ext == ".glb" else "gltf"
        unit = "custom" if unit_scale is not None else glb_unit
        if unit_scale is not None:
            used_scale = float(unit_scale)
        else:
            used_scale = UNIT_TO_MM.get(str(glb_unit).lower(), 1000.0)
    elif ext in {".stl", ".stla", ".stlb", ".3mf"}:
        raise MeshFormatError("%s 已由现有 ref_analysis 支持，无需走草稿适配器" % ext)
    elif ext in {".step", ".stp", ".iges", ".igs", ".brep", ".sldprt", ".sldasm", ".x_t", ".x_b", ".sat"}:
        raise MeshFormatError(
            "%s 属于 CAD/B-Rep 实体格式，不做纯离线硬解；路由：SolidWorks 原生打开 -> 导出 STL/3MF -> reference_check" % ext)
    elif ext in {".fbx", ".blend", ".dae", ".3ds", ".usd", ".usdz"}:
        raise MeshFormatError(
            "%s 属于重网格/场景格式，后续可选 Blender 适配器；当前请用 Blender/外部工具先转 OBJ/GLB/STL" % ext)
    elif ext in {".dxf", ".dwg", ".svg", ".pdf", ".png", ".jpg", ".jpeg"}:
        raise MeshFormatError("%s 属于图纸/图像参考，不走网格转换；由 reference_check 登记为图纸/图像参考" % ext)
    else:
        raise MeshFormatError("未知格式：%s" % ext)

    # 非 glTF 格式：统一乘 unit_scale（默认 1.0，用户可显式覆盖）
    if fmt not in {"glb", "gltf"} and unit_scale is not None:
        used_scale = float(unit_scale)
        for part in parts:
            part["triangles"] = part["triangles"] * used_scale

    comps = []
    for i, part in enumerate(parts):
        tris = np.asarray(part["triangles"], dtype=np.float64).reshape(-1, 3, 3)
        comps.append({"index": i, "name": part["name"], "triangles": tris})
    return {
        "format": fmt,
        "unit": unit,
        "unit_scale": used_scale,
        "path": str(p),
        "components": comps,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 写出 STL / 3MF
# ---------------------------------------------------------------------------
def write_stl(components, path):
    """把多个组件合并写为二进制 STL（mm）。"""
    parts = [np.asarray(c["triangles"], dtype=np.float64).reshape(-1, 3, 3) for c in components]
    parts = [p for p in parts if len(p)]
    if not parts:
        raise MeshFormatError("没有可写出的三角面")
    tris = np.concatenate(parts, axis=0)
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    lens = np.linalg.norm(normals, axis=1)
    lens[lens == 0] = 1.0
    normals = normals / lens[:, None]
    rec = np.zeros(len(tris), dtype=[("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("attr", "<u2")])
    rec["n"] = normals.astype("<f4")
    rec["v"] = tris.astype("<f4")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as f:
        header = b"sw-forge draft multi-format mesh converter".ljust(80, b" ")[:80]
        f.write(header)
        f.write(struct.pack("<I", len(tris)))
        f.write(rec.tobytes())
    return {"path": str(target), "format": "stl", "triangles": int(len(tris)), "components": len(parts)}


def _xml_escape_attr(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def write_3mf(components, path):
    """把组件写为核心 3MF（mm，保留对象名，供现有 mesh_components / reference_check 读取）。"""
    clean = []
    for c in components:
        tris = np.asarray(c["triangles"], dtype=np.float64).reshape(-1, 3, 3)
        if len(tris):
            clean.append((c.get("name") or "part", tris))
    if not clean:
        raise MeshFormatError("没有可写出的三角面")
    model_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
        ' <resources>',
    ]
    build_lines = [' <build>']
    for oid, (name, tris) in enumerate(clean, start=1):
        verts, inverse = np.unique(tris.reshape(-1, 3), axis=0, return_inverse=True)
        faces = inverse.reshape(-1, 3)
        model_lines.append('  <object id="%d" type="model" name="%s">' % (oid, _xml_escape_attr(name)))
        model_lines.append('   <mesh>')
        model_lines.append('    <vertices>')
        for x, y, z in verts:
            model_lines.append('     <vertex x="%.9g" y="%.9g" z="%.9g"/>' % (x, y, z))
        model_lines.append('    </vertices>')
        model_lines.append('    <triangles>')
        for v1, v2, v3 in faces:
            model_lines.append('     <triangle v1="%d" v2="%d" v3="%d"/>' % (v1, v2, v3))
        model_lines.append('    </triangles>')
        model_lines.append('   </mesh>')
        model_lines.append('  </object>')
        build_lines.append('  <item objectid="%d"/>' % oid)
    model_lines.extend([' </resources>'])
    model_lines.extend(build_lines)
    model_lines.append(' </build>')
    model_lines.append('</model>')
    model_xml = "\n".join(model_lines) + "\n"

    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        '</Types>\n'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        '</Relationships>\n'
    )
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("3D/3dmodel.model", model_xml)
    return {"path": str(target), "format": "3mf", "components": len(clean),
            "triangles": int(sum(len(t) for _, t in clean))}


def summarize(loaded):
    comps = loaded.get("components", [])
    all_tris = np.concatenate([c["triangles"].reshape(-1, 3, 3) for c in comps], axis=0) if comps else np.zeros((0, 3, 3))
    if len(all_tris):
        pts = all_tris.reshape(-1, 3)
        bbox = {"min": [float(v) for v in pts.min(axis=0)], "max": [float(v) for v in pts.max(axis=0)]}
        size = [bbox["max"][i] - bbox["min"][i] for i in range(3)]
    else:
        bbox, size = None, None
    return {
        "format": loaded.get("format"),
        "path": loaded.get("path"),
        "unit": loaded.get("unit"),
        "unit_scale": loaded.get("unit_scale"),
        "components": [
            {"index": c.get("index", i), "name": c.get("name"), "triangles": int(len(c["triangles"]))}
            for i, c in enumerate(comps)
        ],
        "triangle_total": int(len(all_tris)),
        "bbox_mm": bbox,
        "size_mm": size,
        "warnings": loaded.get("warnings", []),
    }


def convert_file(src, dst=None, *, unit_scale=None, glb_unit="m"):
    loaded = load_any_components(src, unit_scale=unit_scale, glb_unit=glb_unit)
    result = summarize(loaded)
    if dst:
        ext = Path(dst).suffix.lower()
        if ext == ".stl":
            result["written"] = write_stl(loaded["components"], dst)
        elif ext == ".3mf":
            result["written"] = write_3mf(loaded["components"], dst)
        else:
            raise MeshFormatError("草稿写出格式仅支持 .stl / .3mf，收到：%s" % ext)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="sw-forge 多格式网格适配草稿（OBJ/PLY/OFF/GLB/GLTF -> STL/3MF）")
    ap.add_argument("src", help="输入网格文件")
    ap.add_argument("dst", nargs="?", help="输出 .stl 或 .3mf；省略则只打印信息")
    ap.add_argument("--unit-scale", type=float, default=None, help="源文件单位换算到 mm 的倍数（覆盖默认）")
    ap.add_argument("--glb-unit", default="m", choices=sorted(UNIT_TO_MM.keys()),
                    help="GLB/glTF 源单位（规范默认 m -> ×1000 mm）")
    args = ap.parse_args(argv)
    try:
        res = convert_file(args.src, args.dst, unit_scale=args.unit_scale, glb_unit=args.glb_unit)
    except MeshFormatError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())