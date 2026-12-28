# -*- coding: utf-8 -*-
"""离线回归：sw_mesh_tooth_profile / mesh_tooth_profile 通用齿形参数识别。

覆盖：真渐开线外齿（直齿/斜齿）、内齿圈、x 轴截面、默认中点/显式截面参数、
齿数/模数提示与冲突回退、非齿形返回 recognized:false、单文件多壳选件、OBJ 格式、
outPng 轮廓图与参数错误校验。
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
import numpy as np  # noqa: E402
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


def write_obj(path, tris):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# sw-forge tooth profile regression\n")
        idx = 1
        for tri in tris:
            for p in tri:
                fh.write("v %.6f %.6f %.6f\n" % (float(p[0]), float(p[1]), float(p[2])))
            fh.write("f %d %d %d\n" % (idx, idx + 1, idx + 2))
            idx += 3


def inv(angle):
    return math.tan(angle) - angle


def involute_external_poly(teeth=12, pitch_r=12.0, module=2.0, alpha_deg=20.0,
                           nflank=18, ntip=4, nroot=6):
    """标准渐开线外齿轮 2D 多边形：tip=rp+m，root=rp-1.25m。"""
    alpha = math.radians(alpha_deg)
    rb = pitch_r * math.cos(alpha)
    tip_r = pitch_r + module
    root_r = pitch_r - 1.25 * module
    pitch = 2.0 * math.pi / teeth
    psi_p = math.pi / (2.0 * teeth)
    r_lo = max(rb + 1e-4, root_r)

    def half(r):
        ar = math.acos(max(-1.0, min(1.0, rb / r)))
        return psi_p + inv(alpha) - inv(ar)

    rs = np.linspace(r_lo, tip_r, nflank + 1)
    pts = []
    for k in range(teeth):
        c = k * pitch
        h_lo = half(r_lo)
        seq = []
        # 齿槽根部圆弧：从上个齿槽中心到本齿左侧齿根
        for ang in np.linspace(c - pitch / 2.0, c - h_lo, nroot + 2)[:-1]:
            seq.append((root_r, ang))
        if root_r < r_lo - 1e-6:
            seq.append((root_r, c - h_lo))
        # 左齿廓：齿根 -> 齿顶（极角负偏移）
        for r in rs:
            seq.append((r, c - half(r)))
        # 齿顶圆弧
        h_tip = half(tip_r)
        for ang in np.linspace(c - h_tip, c + h_tip, ntip + 2)[1:-1]:
            seq.append((tip_r, ang))
        # 右齿廓：齿顶 -> 齿根
        for r in rs[::-1]:
            seq.append((r, c + half(r)))
        pts.extend((r * math.cos(ang), r * math.sin(ang)) for r, ang in seq)
    return pts


def involute_internal_poly(teeth=40, pitch_r=40.0, module=2.0, alpha_deg=20.0,
                           outer_r=48.0, nflank=10, ntip=3, nroot=3):
    """标准渐开线内齿圈内边界 + 同角投影外圆（返回 inner, outer 两个 2D 多边形）。"""
    alpha = math.radians(alpha_deg)
    rb = pitch_r * math.cos(alpha)
    tip_r = pitch_r - module
    root_r = pitch_r + 1.25 * module
    pitch = 2.0 * math.pi / teeth
    psi_p = math.pi / (2.0 * teeth)

    def half(r):
        ar = math.acos(max(-1.0, min(1.0, rb / r)))
        return psi_p - inv(alpha) + inv(ar)

    rs = np.linspace(tip_r, root_r, nflank + 1)
    pts = []
    for k in range(teeth):
        c = k * pitch
        h_root = half(root_r)
        seq = []
        # 齿槽外圆弧（内齿齿根，半径大）
        for ang in np.linspace(c - pitch / 2.0, c - h_root, nroot + 2)[:-1]:
            seq.append((root_r, ang))
        # 左侧齿廓：齿根 -> 齿顶（极角负偏移，半径递减）
        for r in rs[::-1]:
            seq.append((r, c - half(r)))
        # 齿顶内圆弧
        h_tip = half(tip_r)
        for ang in np.linspace(c - h_tip, c + h_tip, ntip + 2)[1:-1]:
            seq.append((tip_r, ang))
        # 右侧齿廓：齿顶 -> 齿根
        for r in rs:
            seq.append((r, c + half(r)))
        clean = []
        for r, ang in seq:
            xy = (r * math.cos(ang), r * math.sin(ang))
            if not clean or (abs(xy[0] - clean[-1][0]) + abs(xy[1] - clean[-1][1])) > 1e-7:
                clean.append(xy)
        pts.extend(clean)
    outer = []
    for x, y in pts:
        rr = math.hypot(x, y)
        outer.append((x / rr * outer_r, y / rr * outer_r))
    return pts, outer


def circle_poly(radius=18.0, count=128):
    return [(radius * math.cos(2 * math.pi * i / count), radius * math.sin(2 * math.pi * i / count))
            for i in range(count)]


def to3d(u, v, w, axis):
    if axis == "x":
        return (w, u, v)
    if axis == "y":
        return (u, w, v)
    return (u, v, w)


def make_solid_prism(outer, axis="z", w0=0.0, w1=10.0, layers=2, twist_deg=0.0):
    """2D 多边形拉伸成闭合棱柱；twist_deg 为沿轴向总扭转角（斜齿样件）。"""
    n = len(outer)
    layers = max(2, int(layers))
    rings = []
    for li in range(layers):
        t = li / float(layers - 1)
        ang = math.radians(twist_deg) * t
        ca, sa = math.cos(ang), math.sin(ang)
        w = w0 + (w1 - w0) * t
        rings.append([to3d(u * ca - v * sa, u * sa + v * ca, w, axis) for u, v in outer])
    tris = []
    for li in range(layers - 1):
        a = rings[li]
        b = rings[li + 1]
        for i in range(n):
            j = (i + 1) % n
            tris.append([a[i], a[j], b[j]])
            tris.append([a[i], b[j], b[i]])
    for idx, rev in ((0, False), (layers - 1, True)):
        ring = rings[idx]
        cu = sum(p[0] for p in ring) / n
        cv = sum(p[1] for p in ring) / n
        # 用轴坐标区分端面：取该环首点的轴向坐标
        ctr = to3d(cu, cv, w0 if idx == 0 else w1, axis)
        for i in range(n):
            j = (i + 1) % n
            tris.append([ctr, ring[j], ring[i]] if not rev else [ctr, ring[i], ring[j]])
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
        tris.append([ot[i], ot[j], it[j]])
        tris.append([ot[i], it[j], it[i]])
        tris.append([ob[i], ib[j], ob[j]])
        tris.append([ob[i], ib[i], ib[j]])
        tris.append([ob[i], ob[j], ot[j]])
        tris.append([ob[i], ot[j], ot[i]])
        tris.append([ib[i], it[j], ib[j]])
        tris.append([ib[i], it[i], it[j]])
    return tris


def approx(a, b, tol=0.1):
    return a is not None and abs(float(a) - float(b)) <= tol


def expect_bad_request(fn, *args):
    try:
        fn(*args)
    except sw_com.SwError as exc:
        assert "BAD_REQUEST" in str(exc), str(exc)
        return
    raise AssertionError("应报 BAD_REQUEST")


def check_common_fields(d):
    required = [
        "recognized", "teethCount", "tipDiameterMm", "rootDiameterMm", "pitchDiameterMm",
        "moduleMm", "pressureAngleDeg", "helixAngleDeg", "fitError", "confidence", "reason",
    ]
    for key in required:
        assert key in d, "缺少字段 %s: %r" % (key, d)
    assert isinstance(d["recognized"], bool)


def main():
    with tempfile.TemporaryDirectory(prefix="sw-forge-tooth-") as tmp:
        ext_poly = involute_external_poly()          # N=12, m=2, α=20°, rp=12
        ext_tris = make_solid_prism(ext_poly, "z", 0.0, 10.0, layers=2)
        ext_path = os.path.join(tmp, "ext12_inv.stl")
        write_binary_stl(ext_path, ext_tris)

        # 1. 真渐开线外齿（默认中点自动识别）
        ext = ops_reverse.mesh_tooth_profile({"path": ext_path})
        check_common_fields(ext)
        assert ext["recognized"] is True, ext
        assert ext["profile"] == "external" and ext["toothType"] == "external", ext
        assert ext["teethCount"] == 12 and ext["teeth"] == 12, ext
        assert approx(ext["tipDiameterMm"], 28.0, 0.05), ext
        assert approx(ext["rootDiameterMm"], 19.0, 0.05), ext
        assert approx(ext["pitchDiameterMm"], 24.0, 0.05), ext
        assert approx(ext["moduleMm"], 2.0, 0.01), ext
        assert ext["pressureAngleDeg"] == 20.0, ext
        assert approx(ext["helixAngleDeg"], 0.0, 0.05), ext
        assert approx(ext["fitError"], 0.0, 0.01), ext
        assert ext["fitR2"] >= 0.95 and ext["confidence"] >= 0.85, ext
        assert ext["sliceZMm"] == 5.0 and ext["valueMm"] == 5.0, ext
        assert ext["sliceSource"] == "midpoint", ext
        assert ext["loopKind"] == "outer", ext
        assert ext["moduleStandardMm"] == 2.0, ext
        assert len(ext["pressureAngleCandidates"]) == 3, ext
        best = [c for c in ext["pressureAngleCandidates"] if c["angleDeg"] == ext["pressureAngleDeg"]][0]
        assert best["status"] == "OK" and approx(best["fitError"], ext["fitError"], 1e-4), ext
        assert not ext["warnings"], ext["warnings"]

        # 2. 截面参数：sliceZMm / zRatio / value / 旧 z 别名 + 互斥/越界校验
        r_slice = ops_reverse.mesh_tooth_profile({"path": ext_path, "sliceZMm": 4.0})
        assert r_slice["recognized"] and r_slice["sliceSource"] == "sliceZMm", r_slice
        assert approx(r_slice["sliceZMm"], 4.0, 1e-6), r_slice
        r_ratio = ops_reverse.mesh_tooth_profile({"path": ext_path, "zRatio": 0.2})
        assert r_ratio["recognized"] and r_ratio["sliceSource"] == "zRatio", r_ratio
        assert approx(r_ratio["sliceZMm"], 2.0, 1e-4), r_ratio
        r_val = ops_reverse.mesh_tooth_profile({"path": ext_path, "value": 7.0})
        assert r_val["recognized"] and r_val["sliceSource"] == "value", r_val
        assert approx(r_val["sliceZMm"], 7.0, 1e-6), r_val
        r_z = ops_reverse.mesh_tooth_profile({"path": ext_path, "z": 6.0})
        assert r_z["recognized"] and r_z["sliceSource"] == "value", r_z
        assert approx(r_z["sliceZMm"], 6.0, 1e-6), r_z
        expect_bad_request(ops_reverse.mesh_tooth_profile,
                           {"path": ext_path, "sliceZMm": 5.0, "zRatio": 0.5})
        expect_bad_request(ops_reverse.mesh_tooth_profile, {"path": ext_path, "sliceZMm": 99.0})
        expect_bad_request(ops_reverse.mesh_tooth_profile, {"path": ext_path, "zRatio": 1.5})
        expect_bad_request(ops_reverse.mesh_tooth_profile, {"path": ext_path, "profile": "bogus"})
        expect_bad_request(ops_reverse.mesh_tooth_profile, {"path": ext_path, "axis": "q"})

        # 3. 提示：正确齿数/模数提示；错误 toothCountHint 回退频谱并告警
        r_hint = ops_reverse.mesh_tooth_profile({
            "path": ext_path, "toothCountHint": 12, "moduleHint": 2.0, "profile": "external",
        })
        assert r_hint["recognized"] and r_hint["hintUsed"] is True and r_hint["teethCount"] == 12, r_hint
        assert not r_hint["warnings"], r_hint["warnings"]
        r_bad_hint = ops_reverse.mesh_tooth_profile({"path": ext_path, "toothCountHint": 15})
        assert r_bad_hint["recognized"] and r_bad_hint["teethCount"] == 12, r_bad_hint
        assert r_bad_hint["hintUsed"] is False, r_bad_hint
        assert any("toothCountHint" in w for w in r_bad_hint["warnings"]), r_bad_hint["warnings"]
        r_mod_hint = ops_reverse.mesh_tooth_profile({"path": ext_path, "moduleHint": 3.0})
        assert r_mod_hint["recognized"] and any("moduleHint" in w for w in r_mod_hint["warnings"]), r_mod_hint
        r_forced_in = ops_reverse.mesh_tooth_profile({"path": ext_path, "profile": "internal"})
        assert r_forced_in["recognized"] is False and r_forced_in["reason"], r_forced_in

        # 4. 内齿圈：N=40, m=2, α=20°, rp=40（tip=76, root=85, 节圆=80）
        ring_inner, ring_outer = involute_internal_poly()
        ring_path = os.path.join(tmp, "ring40_inv.stl")
        write_binary_stl(ring_path, make_ring_prism(ring_outer, ring_inner, "z", 0.0, 10.0))
        internal = ops_reverse.mesh_tooth_profile({"path": ring_path})
        check_common_fields(internal)
        assert internal["recognized"] is True, internal
        assert internal["profile"] == "internal" and internal["loopKind"] == "hole", internal
        assert internal["teethCount"] == 40, internal
        assert approx(internal["tipDiameterMm"], 76.0, 0.05), internal
        assert approx(internal["rootDiameterMm"], 85.0, 0.05), internal
        assert approx(internal["pitchDiameterMm"], 80.0, 0.05), internal
        assert approx(internal["moduleMm"], 2.0, 0.01), internal
        assert internal["pressureAngleDeg"] == 20.0, internal
        assert approx(internal["helixAngleDeg"], 0.0, 0.05), internal
        assert internal["confidence"] >= 0.85, internal

        # 5. 外齿沿 x 轴：验证投影与 centerMm 重建
        x_path = os.path.join(tmp, "ext12_x.stl")
        write_binary_stl(x_path, make_solid_prism(ext_poly, "x", 20.0, 30.0, layers=2))
        ext_x = ops_reverse.mesh_tooth_profile({"path": x_path, "axis": "x"})
        assert ext_x["recognized"] and ext_x["profile"] == "external", ext_x
        assert ext_x["teethCount"] == 12 and ext_x["pressureAngleDeg"] == 20.0, ext_x
        assert approx(ext_x["tipDiameterMm"], 28.0, 0.05), ext_x
        assert approx(ext_x["centerMm"][0], 25.0, 1e-3), ext_x
        assert approx(ext_x["centerMm"][1], 0.0, 0.02), ext_x
        assert approx(ext_x["centerMm"][2], 0.0, 0.02), ext_x
        assert approx(ext_x["helixAngleDeg"], 0.0, 0.05), ext_x

        # 6. 斜齿：齿宽 20 mm 总扭转 8°，预期 β=atan(Δθ*rp/b)
        hel_path = os.path.join(tmp, "ext12_helical.stl")
        write_binary_stl(hel_path, make_solid_prism(ext_poly, "z", 0.0, 20.0, layers=10, twist_deg=8.0))
        expected_helix = math.degrees(math.atan(math.radians(8.0) * 12.0 / 20.0))
        hel = ops_reverse.mesh_tooth_profile({"path": hel_path})
        assert hel["recognized"] and hel["teethCount"] == 12, hel
        assert approx(hel["pitchDiameterMm"], 24.0, 0.05), hel
        assert approx(hel["helixAngleDeg"], expected_helix, 0.25), hel
        assert hel["helixMeasured"] is True and hel["helixMeta"]["measured"] is True, hel
        assert hel["helixMeta"]["phaseSlicePositionsMm"] and len(hel["helixMeta"]["phaseSlicePositionsMm"]) >= 2, hel

        # 7. 非齿形圆柱：不抛错，返回 recognized:false 且必填字段为 null/0
        circle_path = os.path.join(tmp, "circle.stl")
        write_binary_stl(circle_path, make_solid_prism(circle_poly(10.0), "z", 0.0, 10.0))
        circle = ops_reverse.mesh_tooth_profile({"path": circle_path})
        check_common_fields(circle)
        assert circle["recognized"] is False, circle
        for key in ("teethCount", "tipDiameterMm", "rootDiameterMm", "pitchDiameterMm", "moduleMm",
                    "pressureAngleDeg", "helixAngleDeg", "fitError"):
            assert circle[key] is None, (key, circle)
        assert circle["confidence"] == 0.0 and circle["reason"], circle
        assert circle["rejections"], circle

        # 8. 单文件多壳选件：外齿轮 + 内齿圈（两壳分开取）
        combo_path = os.path.join(tmp, "combo.stl")
        combo = (
            make_solid_prism(ext_poly, "z", 0.0, 10.0, layers=2)
            + make_ring_prism(ring_outer, ring_inner, "z", 0.0, 10.0)
        )
        write_binary_stl(combo_path, combo)
        got_types = {}
        for idx in (0, 1):
            got = ops_reverse.mesh_tooth_profile({"path": combo_path, "component": idx})
            assert got["componentIndex"] == idx and got["recognized"], (idx, got.get("reason"))
            got_types[got["profile"]] = got["teethCount"]
        assert got_types == {"external": 12, "internal": 40}, got_types

        # 9. 其他网格格式：OBJ（同一外齿轮 STL 内容另存 OBJ）
        obj_path = os.path.join(tmp, "ext12_inv.obj")
        write_obj(obj_path, ext_tris)
        obj = ops_reverse.mesh_tooth_profile({"path": obj_path})
        assert obj["recognized"] and obj["teethCount"] == 12, obj
        assert approx(obj["tipDiameterMm"], 28.0, 0.1) and obj["pressureAngleDeg"] == 20.0, obj

        # 10. outPng 切片轮廓图
        png_path = os.path.join(tmp, "ext12_profile.png")
        with_png = ops_reverse.mesh_tooth_profile({"path": ext_path, "outPng": png_path})
        assert with_png["recognized"] and with_png["artifacts"], with_png
        assert os.path.isfile(png_path) and os.path.getsize(png_path) > 0, png_path

    print("regression_mesh_tooth_profile PASS")


if __name__ == "__main__":
    main()