# -*- coding: utf-8 -*-
"""离线回归：sw_mesh_tooth_profile / mesh_tooth_profile 通用齿形截面识别。

覆盖：外齿、内齿、x 轴截面、默认中点截面、非齿形截面报错。
运行：
  python scripts/regression_mesh_tooth_profile.py
"""

import math
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for pkg in ("core", "mesh"):
    path = os.path.join(ROOT, "packages", pkg, "py")
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401
import ops_reverse  # noqa: E402
import sw_com  # noqa: E402


def write_binary_stl(path, tris):
    with open(path, "wb") as fh:
        fh.write(b"sw-forge-tooth-test".ljust(80, b"\0"))
        fh.write(struct.pack("<I", len(tris)))
        for tri in tris:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for p in tri:
                fh.write(struct.pack("<3f", float(p[0]), float(p[1]), float(p[2])))
            fh.write(struct.pack("<H", 0))


def to3d(u, v, w, axis):
    if axis == "x":
        return (w, u, v)
    if axis == "y":
        return (u, w, v)
    return (u, v, w)


def outer_gear_poly(teeth=12, pitch_r=12.0, module=2.0, samples=8):
    """标准全齿高外齿轮 2D 多边形：tip=12+2=14，root=12-2.5=9.5。"""
    tip_r = pitch_r + module
    root_r = pitch_r - 1.25 * module
    step = 2.0 * math.pi / teeth
    pts = []
    for i in range(teeth):
        phi = i * step
        for frac, rad in ((-0.35, root_r), (-0.15, tip_r), (0.15, tip_r), (0.35, root_r)):
            a = phi + frac * step
            pts.append((rad * math.cos(a), rad * math.sin(a)))
    return pts


def inner_ring_poly(teeth=12, pitch_r=12.0, module=2.0):
    """标准全齿高内齿圈内边界 2D 多边形：tip=10，root=14.5（齿顶向内）。"""
    tip_r = pitch_r - module
    root_r = pitch_r + 1.25 * module
    step = 2.0 * math.pi / teeth
    pts = []
    for i in range(teeth):
        phi = i * step
        for frac, rad in ((-0.35, root_r), (-0.15, tip_r), (0.15, tip_r), (0.35, root_r)):
            a = phi + frac * step
            pts.append((rad * math.cos(a), rad * math.sin(a)))
    return pts


def circle_poly(radius=18.0, count=128):
    return [(radius * math.cos(2 * math.pi * i / count), radius * math.sin(2 * math.pi * i / count))
            for i in range(count)]


def make_solid_prism(outer, axis="z", w0=0.0, w1=10.0):
    n = len(outer)
    top_c = to3d(0.0, 0.0, w1, axis)
    bot_c = to3d(0.0, 0.0, w0, axis)
    top = [to3d(u, v, w1, axis) for u, v in outer]
    bot = [to3d(u, v, w0, axis) for u, v in outer]
    tris = []
    for i in range(n):
        j = (i + 1) % n
        tris.append([top_c, top[i], top[j]])
        tris.append([bot_c, bot[j], bot[i]])
        tris.append([bot[i], bot[j], top[j]])
        tris.append([bot[i], top[j], top[i]])
    return tris


def make_ring_prism(outer, inner, axis="z", w0=0.0, w1=10.0):
    assert len(outer) == len(inner)
    n = len(outer)
    ot = [to3d(u, v, w1, axis) for u, v in outer]
    ob = [to3d(u, v, w0, axis) for u, v in outer]
    it = [to3d(u, v, w1, axis) for u, v in inner]
    ib = [to3d(u, v, w0, axis) for u, v in inner]
    tris = []
    for i in range(n):
        j = (i + 1) % n
        # top / bottom annulus
        tris.append([ot[i], ot[j], it[j]])
        tris.append([ot[i], it[j], it[i]])
        tris.append([ob[i], ib[j], ob[j]])
        tris.append([ob[i], ib[i], ib[j]])
        # outer wall / inner wall
        tris.append([ob[i], ob[j], ot[j]])
        tris.append([ob[i], ot[j], ot[i]])
        tris.append([ib[i], it[j], ib[j]])
        tris.append([ib[i], it[i], it[j]])
    return tris


def approx(a, b, tol=0.15):
    return abs(float(a) - float(b)) <= tol


def main():
    with tempfile.TemporaryDirectory(prefix="sw-forge-tooth-") as tmp:
        # 1. 外齿（z 轴）
        ext_path = os.path.join(tmp, "ext12.stl")
        write_binary_stl(ext_path, make_solid_prism(outer_gear_poly(), "z", 0.0, 10.0))
        ext = ops_reverse.mesh_tooth_profile({"path": ext_path})
        assert ext["toothType"] == "external", ext
        assert ext["teeth"] == 12, ext
        assert approx(ext["tipDiameterMm"], 28.0, 0.3), ext
        assert approx(ext["rootDiameterMm"], 19.0, 0.3), ext
        assert approx(ext["moduleMm"], 2.0, 0.05), ext
        assert approx(ext["pitchDiameterMm"], 24.0, 0.6), ext
        assert ext["confidence"] == "high" and ext["fitR2"] >= 0.9, ext
        assert approx(ext["valueMm"], 5.0, 1e-6), ext  # 默认取包围盒中点

        # 2. 内齿（z 轴）：外圆 18 与内齿边界顶点数一致
        int_inner = inner_ring_poly()
        int_outer = circle_poly(18.0, len(int_inner))
        int_path = os.path.join(tmp, "int12.stl")
        write_binary_stl(int_path, make_ring_prism(int_outer, int_inner, "z", 0.0, 10.0))
        internal = ops_reverse.mesh_tooth_profile({"path": int_path, "value": 5.0})
        assert internal["toothType"] == "internal", internal
        assert internal["teeth"] == 12, internal
        assert approx(internal["tipDiameterMm"], 20.0, 0.3), internal
        assert approx(internal["rootDiameterMm"], 29.0, 0.3), internal
        assert approx(internal["pitchDiameterMm"], 24.0, 0.6), internal
        assert internal["confidence"] == "high", internal

        # 3. 外齿沿 x 轴（验证 axis 投影/中心重建）
        x_path = os.path.join(tmp, "ext12_x.stl")
        write_binary_stl(x_path, make_solid_prism(outer_gear_poly(), "x", 20.0, 30.0))
        ext_x = ops_reverse.mesh_tooth_profile({"path": x_path, "axis": "x", "value": 25.0})
        assert ext_x["toothType"] == "external" and ext_x["teeth"] == 12, ext_x
        assert approx(ext_x["tipDiameterMm"], 28.0, 0.3), ext_x
        assert approx(ext_x["centerMm"][0], 25.0, 1e-4), ext_x
        assert approx(ext_x["centerMm"][1], 0.0, 0.05), ext_x

        # 4. 非齿形截面（圆柱）明确报 NO_TOOTH_PROFILE
        circle_path = os.path.join(tmp, "circle.stl")
        write_binary_stl(circle_path, make_solid_prism(circle_poly(10.0), "z", 0.0, 10.0))
        try:
            ops_reverse.mesh_tooth_profile({"path": circle_path, "value": 5.0})
            raise AssertionError("圆截面不应识别为齿形")
        except sw_com.SwError as exc:
            assert "NO_TOOTH_PROFILE" in str(exc), str(exc)

        # 5. 单文件多壳选件：外齿轮 + 内齿圈
        combo_path = os.path.join(tmp, "combo.stl")
        combo = (
            make_solid_prism(outer_gear_poly(), "z", 0.0, 10.0)
            + make_ring_prism(int_outer, int_inner, "z", 0.0, 10.0)
        )
        write_binary_stl(combo_path, combo)
        picked = None
        for idx in (0, 1):
            got = ops_reverse.mesh_tooth_profile({"path": combo_path, "component": idx, "value": 5.0})
            assert got["componentIndex"] == idx
            if got["toothType"] == "internal":
                picked = got
        assert picked is not None and picked["teeth"] == 12, picked

    print("regression_mesh_tooth_profile PASS")


if __name__ == "__main__":
    main()