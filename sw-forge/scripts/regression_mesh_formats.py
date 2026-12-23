# -*- coding: utf-8 -*-
"""离线回归：多格式网格适配 + mesh_convert（不需要 SolidWorks）。

运行：
  python scripts/regression_mesh_formats.py

覆盖：
  - OBJ / PLY(ASCII, binary LE) / OFF / GLB 读取
  - ref_analysis.load_mesh_components 自动识别新增格式
  - mesh_components / mesh_convert op：组件、尺寸、STL/3MF 写出与写后回读
  - reference_check 对 OBJ/GLB 网格参考的量化路径
  - CAD/Blender/图纸格式的明确路由提示
"""

import importlib.util
import json
import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
for p in (CORE, os.path.join(ROOT, "packages", "mesh", "py"), os.path.join(ROOT, "packages", "analysis", "py")):
    if p not in sys.path:
        sys.path.insert(0, p)

import forge_server  # noqa: F401,E402  提供 sw_forge_runtime
import numpy as np  # noqa: E402
import ref_analysis as ra  # noqa: E402
import mesh_io_extra as mio  # noqa: E402


def _load(name, rel):
    path = os.path.join(ROOT, rel)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rev = _load("reg_mesh_formats_ops_reverse", r"packages\mesh\py\ops_reverse.py")
refop = _load("reg_mesh_formats_ops_reference", r"packages\analysis\py\ops_reference.py")


def bbox_of(comps):
    tris = np.concatenate([c["triangles"].reshape(-1, 3, 3) for c in comps], axis=0)
    pts = tris.reshape(-1, 3)
    return pts.min(axis=0), pts.max(axis=0)


def read_binary_stl_summary(path):
    data = Path(path).read_bytes()
    n = struct.unpack_from("<I", data, 80)[0]
    assert len(data) == 84 + 50 * n, "binary STL 长度不符"
    rec = np.frombuffer(data, dtype=[("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("attr", "<u2")], count=n, offset=84)
    pts = rec["v"].reshape(-1, 3).astype(np.float64)
    return n, pts.min(axis=0), pts.max(axis=0)


def make_glb(path):
    pos = np.array([
        [0.0, 0.0, 0.0],
        [0.01, 0.0, 0.0],
        [0.01, 0.02, 0.0],
        [0.0, 0.02, 0.0],
    ], dtype="<f4")
    idx = np.array([0, 1, 2, 0, 2, 3], dtype="<u2")
    bin_data = pos.tobytes() + idx.tobytes()
    if len(bin_data) % 4:
        bin_data += b"\x00" * (4 - len(bin_data) % 4)
    doc = {
        "asset": {"version": "2.0", "generator": "regression_mesh_formats"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "glb_quad", "translation": [0, 0, 0.005], "scale": [2, 1, 1]}],
        "meshes": [{"name": "quad_mesh", "primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5123, "count": 6, "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": 48},
            {"buffer": 0, "byteOffset": 48, "byteLength": 12},
        ],
        "buffers": [{"byteLength": len(bin_data)}],
    }
    jb = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    if len(jb) % 4:
        jb += b" " * (4 - len(jb) % 4)
    total = 12 + 8 + len(jb) + 8 + len(bin_data)
    with open(path, "wb") as fh:
        fh.write(b"glTF" + struct.pack("<II", 2, total))
        fh.write(struct.pack("<II", len(jb), 0x4E4F534A) + jb)
        fh.write(struct.pack("<II", len(bin_data), 0x004E4942) + bin_data)


def make_binary_ply(path):
    header = (
        "ply\nformat binary_little_endian 1.0\n"
        "element vertex 4\nproperty float x\nproperty float y\nproperty float z\n"
        "element face 1\nproperty list uchar int vertex_indices\nend_header\n"
    ).encode("ascii")
    body = b""
    for x, y, z in [(0, 0, 0), (10, 0, 0), (10, 20, 0), (0, 20, 0)]:
        body += struct.pack("<fff", x, y, z)
    body += struct.pack("<B4i", 4, 0, 1, 2, 3)
    Path(path).write_bytes(header + body)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="sw_forge_mesh_formats_"))
    passed = []
    try:
        obj = tmp / "sample.obj"
        obj.write_text(
            "v 0 0 0\nv 10 0 0\nv 10 20 0\nv 0 20 0\n"
            "v 0 0 5\nv 10 0 5\nv 10 20 5\nv 0 20 5\n"
            "o A\nf 1 2 3 4\no B\nf 5 6 7\nf 5 7 8\n",
            encoding="utf-8",
        )
        loaded = ra.load_mesh_components(str(obj))
        assert loaded["format"] == "obj"
        assert [c["name"] for c in loaded["components"]] == ["A", "B"]
        assert [len(c["triangles"]) for c in loaded["components"]] == [2, 2]
        passed.append("ref_analysis 读取 OBJ（分组/四边形三角化）")

        ply_a = tmp / "sample_ascii.ply"
        ply_a.write_text(
            "ply\nformat ascii 1.0\nelement vertex 4\n"
            "property float x\nproperty float y\nproperty float z\n"
            "element face 1\nproperty list uchar int vertex_indices\nend_header\n"
            "0 0 0\n10 0 0\n10 20 0\n0 20 0\n4 0 1 2 3\n",
            encoding="utf-8",
        )
        assert len(ra.load_mesh_components(str(ply_a))["components"][0]["triangles"]) == 2

        ply_b = tmp / "sample_bin.ply"
        make_binary_ply(ply_b)
        loaded_b = ra.load_mesh_components(str(ply_b))
        assert len(loaded_b["components"][0]["triangles"]) == 2
        assert np.allclose(bbox_of(loaded_b["components"])[1], [10, 20, 0])
        passed.append("PLY ASCII / binary_little_endian 读取")

        off = tmp / "sample.off"
        off.write_text(
            "OFF\n4 1 0\n0 0 0\n10 0 0\n10 20 0\n0 20 0\n4 0 1 2 3\n",
            encoding="utf-8",
        )
        assert len(ra.load_mesh_components(str(off))["components"][0]["triangles"]) == 2
        passed.append("OFF 读取")

        glb = tmp / "sample.glb"
        make_glb(glb)
        loaded_glb = ra.load_mesh_components(str(glb))
        assert loaded_glb["unit_scale"] == 1000.0
        mn, mx = bbox_of(loaded_glb["components"])
        assert np.allclose(mn, [0, 0, 5.0], atol=1e-4), mn
        assert np.allclose(mx, [20.0, 20.0, 5.0], atol=1e-4), mx
        passed.append("GLB 读取（节点 TRS + 默认米→毫米）")

        # mesh_components 对新格式直接生效
        comp = rev.mesh_components({"path": str(glb)})
        assert comp["ok"] and comp["componentCount"] == 1 and comp["components"][0]["triangles"] == 2
        passed.append("mesh_components 支持 GLB")

        # mesh_convert：OBJ -> 3MF（保留对象名），GLB -> STL（mm 尺寸正确）
        obj_3mf = tmp / "sample_obj.3mf"
        r1 = rev.mesh_convert({"path": str(obj), "out": str(obj_3mf)})
        assert r1["ok"] and r1["outFormat"] == "3mf" and r1["triangleTotal"] == 4
        assert r1["readback"]["ok"] and r1["readback"]["components"] == 2
        assert len(r1["receipt"]["sha256"]) == 64
        sys.path.insert(0, CORE)
        rb_loaded = ra.load_mesh_components(str(obj_3mf))
        assert [c["name"] for c in rb_loaded["components"]] == ["A", "B #2"]

        glb_stl = tmp / "sample_glb.stl"
        r2 = rev.mesh_convert({"path": str(glb), "out": str(glb_stl)})
        assert r2["ok"] and r2["readback"]["ok"]
        n, mn, mx = read_binary_stl_summary(glb_stl)
        assert n == 2 and np.allclose(mn, [0, 0, 5.0], atol=1e-4) and np.allclose(mx, [20, 20, 5.0], atol=1e-4)
        # 已存在不覆盖；显式 overwrite=true 可重写
        try:
            rev.mesh_convert({"path": str(glb), "out": str(glb_stl)})
            raise AssertionError("应拒绝覆盖已存在文件")
        except Exception as exc:  # noqa: BLE001
            assert "FILE_EXISTS" in str(exc), exc
        rev.mesh_convert({"path": str(glb), "out": str(glb_stl), "overwrite": True})
        passed.append("mesh_convert：写出 STL/3MF + 写后回读 + 覆盖保护")

        # unitScale 覆盖
        scaled_stl = tmp / "sample_scaled.stl"
        r3 = rev.mesh_convert({"path": str(obj), "out": str(scaled_stl), "unitScale": 2.0})
        assert r3["ok"] and np.allclose(r3["sizeMm"], [20, 40, 10], atol=1e-4), r3["sizeMm"]
        passed.append("mesh_convert：unitScale 换算")

        # reference_check 接受 OBJ 目标 + GLB 参考，走量化路径
        ref_res = refop.reference_check({
            "target": {"path": str(obj), "component": "A"},
            "references": [str(glb)],
            "outDir": str(tmp / "ref_check"),
            "options": {"stepMm": 1.0},
        })
        assert ref_res.get("ok"), ref_res
        ref_item = ref_res["report"]["references"][0]
        assert ref_item["kind"] == "mesh" and ref_item.get("quantitative") is True, ref_item
        assert any(c.get("category") == "silhouette" for c in ref_item.get("checks", []))
        passed.append("reference_check 支持 OBJ/GLB 网格参考")

        # 路由提示
        for suffix, keyword in [(".step", "SolidWorks"), (".fbx", "Blender"), (".dxf", "reference_check")]:
            fake = tmp / ("x" + suffix)
            fake.write_text("dummy", encoding="utf-8")
            try:
                mio.load_any_components(fake)
                raise AssertionError("应当拒绝 %s" % suffix)
            except mio.MeshFormatError as exc:
                assert keyword in str(exc), str(exc)
        passed.append("CAD / Blender / 图纸格式路由提示")

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(json.dumps({"status": "PASS", "checks": passed}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()