# -*- coding: utf-8 -*-
"""回归：单文件 STL 多连通壳体自动拆件（sw_mesh_components / mesh_components）。

运行：python scripts/regression_mesh_components_shells.py
"""

import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for path in (os.path.join(ROOT, "packages", "core", "py"), os.path.join(ROOT, "packages", "mesh", "py")):
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401
import ops_reverse  # noqa: E402


def write_binary_stl(path, tris):
    with open(path, "wb") as fh:
        fh.write(b"sw-forge-components-test".ljust(80, b"\0"))
        fh.write(struct.pack("<I", len(tris)))
        for tri in tris:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for p in tri:
                fh.write(struct.pack("<3f", float(p[0]), float(p[1]), float(p[2])))
            fh.write(struct.pack("<H", 0))


def box_tris(x0, y0, z0, x1, y1, z1):
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
             (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
             (1, 2, 6), (1, 6, 5), (3, 0, 4), (3, 4, 7)]
    return [[v[i] for i in f] for f in faces]


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_single_shell_keeps_original_name():
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "single.stl")
        write_binary_stl(src, box_tris(0, 0, 0, 20, 20, 10))
        res = ops_reverse.mesh_components({"path": src})
        _assert(res["componentCount"] == 1, "单壳体应只返回 1 个组件: %s" % res["componentCount"])
        _assert(res["components"][0]["name"] == "single", "单壳体名称保持原文件名: %s" % res["components"][0]["name"])
        _assert(abs(res["components"][0]["volumeMm3"] - 4000.0) < 1e-3, "体积应为 4000")


def test_multiple_shells_are_split():
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "multi.stl")
        tris = box_tris(0, 0, 0, 20, 20, 10) + box_tris(40, 0, 0, 70, 30, 15)
        write_binary_stl(src, tris)
        res = ops_reverse.mesh_components({"path": src})
        _assert(res["componentCount"] == 2, "两不连通壳体应拆出 2 个组件: %s" % res["componentCount"])
        names = [c["name"] for c in res["components"]]
        _assert(names == ["multi_shell0", "multi_shell1"], "命名/顺序应按文件首次出现: %s" % names)
        _assert(abs(res["components"][0]["volumeMm3"] - 4000.0) < 1e-3, "壳体 0 体积 4000")
        _assert(abs(res["components"][1]["volumeMm3"] - 13500.0) < 1e-3, "壳体 1 体积 13500")
        _assert(abs(res["components"][0]["bboxMax"][0] - 20.0) < 1e-3, "壳体 0 包围盒应在 x=20 结束")
        _assert(abs(res["components"][1]["bboxMin"][0] - 40.0) < 1e-3, "壳体 1 包围盒应从 x=40 开始")
        _assert(res.get("total", {}).get("triangles") == 24, "多组件应附 overall total 三角面 24")
        picked = ops_reverse.mesh_components({"path": src, "component": 1})
        _assert(picked["selected"] == [{"index": 1, "name": "multi_shell1"}], "按索引选壳: %s" % picked.get("selected"))
        by_name = ops_reverse.mesh_components({"path": src, "component": "shell0"})
        _assert(by_name["selected"] == [{"index": 0, "name": "multi_shell0"}], "按名称片段选壳: %s" % by_name.get("selected"))
        print("PASS 单 STL 多连通壳拆件：2 组件、命名/包围盒/体积/total/component 选择器")


def main():
    test_single_shell_keeps_original_name()
    test_multiple_shells_are_split()


if __name__ == "__main__":
    main()
