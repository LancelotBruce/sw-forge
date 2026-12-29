# -*- coding: utf-8 -*-
"""T62 离线回归：局部重叠采样穿透判定的保守上界、薄筋/楔形与静态-motion 一致性。

运行：
  D:\\Python\\python.exe scripts\\regression_t62_penetration_offline.py
"""

import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for pkg in ("core", "mesh", "feature"):
    path = os.path.join(ROOT, "packages", pkg, "py")
    if path not in sys.path:
        sys.path.insert(0, path)
sys.path.insert(0, HERE)

import forge_server  # noqa: E402,F401
import mesh_geom as mg  # noqa: E402
import ops_body_probe  # noqa: E402


def box_tris(x0, x1, y0, y1, z0, z1):
    v = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
        (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
    ]
    return [[v[a], v[b], v[c]] for a, b, c in faces]


def make_mesh(path, tris):
    with open(path, "wb") as fh:
        fh.write(b"sw-forge t62 regression".ljust(80, b"\0"))
        fh.write(struct.pack("<I", len(tris)))
        for tri in tris:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for p in tri:
                fh.write(struct.pack("<3f", float(p[0]), float(p[1]), float(p[2])))
            fh.write(struct.pack("<H", 0))
    import ref_analysis as ra
    comp = ra.load_mesh_components(path)["components"][0]
    return mg.Mesh(comp["triangles"].reshape(-1, 3, 3), path)


def test_box_overlap_conservative_bound(tmp):
    a = make_mesh(os.path.join(tmp, "a.stl"), box_tris(0, 10, 0, 10, 0, 10))
    b = make_mesh(os.path.join(tmp, "b.stl"), box_tris(9.65, 19.65, 0, 10, 0, 10))
    part_a = {"name": "A", "mesh": a}
    part_b = {"name": "B", "mesh": b}
    res = ops_body_probe._pair_clearance(part_a, part_b, margin_mm=0.02)
    assert res["status"] == "collision", res
    assert abs(res["penetrationApproxMm"] - 0.35) <= 1e-3, res
    assert res["penetrationUpperMm"] >= res["penetrationApproxMm"] + 0.019, res
    assert res["sampleMode"].startswith("overlap_aabb"), res
    assert res["converged"] is True and res["sampleCount"] > 0, res
    # 阈值 0.36 小于保守上界 0.37，必须拒绝为 allowed
    allow_low = [{"a": "A", "b": "B", "maxInterferenceMm": 0.36, "reason": "临界"}]
    c_low = ops_body_probe._classify_collision(dict(res), allow_low)
    assert c_low["status"] == "unexpected_interference", c_low
    allow_ok = [{"a": "A", "b": "B", "maxInterferenceMm": 0.39, "reason": "足够"}]
    c_ok = ops_body_probe._classify_collision(dict(res), allow_ok)
    assert c_ok["status"] == "allowed_interference", c_ok
    print("  conservative margin OK (approx %.4f upper %.4f)" % (
        res["penetrationApproxMm"], res["penetrationUpperMm"]))


def test_thin_rib_and_strip(tmp):
    # 薄筋 0.5 mm 宽插入槽体：y 0.2..0.5 为过盈 0.3
    rib = make_mesh(os.path.join(tmp, "rib.stl"), box_tris(0, 10, 0, 0.5, 0, 10))
    slot = make_mesh(os.path.join(tmp, "slot.stl"), box_tris(2, 4, 0.2, 5, 0, 10))
    r = ops_body_probe._pair_clearance({"name": "rib", "mesh": rib}, {"name": "slot", "mesh": slot})
    assert r["status"] == "collision", r
    assert abs(r["penetrationApproxMm"] - 0.3) <= 0.02, r
    assert r["converged"] is True, r
    # 长条薄板只在中段局部过盈 0.25，验证局部重叠采样没有全局均匀抽样漏点
    strip = make_mesh(os.path.join(tmp, "strip.stl"), box_tris(0, 200, 0, 2, 0, 2))
    patch = make_mesh(os.path.join(tmp, "patch.stl"), box_tris(99, 101, 1.75, 10, 0, 2))
    r2 = ops_body_probe._pair_clearance({"name": "strip", "mesh": strip}, {"name": "patch", "mesh": patch})
    assert r2["status"] == "collision", r2
    assert abs(r2["penetrationApproxMm"] - 0.25) <= 0.02, r2
    print("  thin rib/strip OK (rib %.4f, strip %.4f)" % (
        r["penetrationApproxMm"], r2["penetrationApproxMm"]))


def test_static_motion_same_pose(tmp):
    a = make_mesh(os.path.join(tmp, "ma.stl"), box_tris(0, 10, 0, 10, 0, 10))
    b = make_mesh(os.path.join(tmp, "mb.stl"), box_tris(9.65, 19.65, 0, 10, 0, 10))
    pa = {"name": "A", "mesh": a}
    pb = {"name": "B", "mesh": b}
    static = ops_body_probe._pair_clearance(pa, pb, sample_limit=128, dense=False, margin_mm=0.02)
    motion = ops_body_probe._pair_clearance(pa, pb, sample_limit=256, dense=True, margin_mm=0.02)
    diff = abs(static["penetrationUpperMm"] - motion["penetrationUpperMm"])
    assert diff <= 0.02, (static, motion)
    assert static["penetrationUpperMm"] == motion["penetrationUpperMm"], (static, motion)
    print("  static/motion same-pose OK (upper %.4f/%.4f)" % (
        static["penetrationUpperMm"], motion["penetrationUpperMm"]))


def main():
    print("T62 penetration offline regression:")
    with tempfile.TemporaryDirectory(prefix="sw_forge_t62_") as tmp:
        test_box_overlap_conservative_bound(tmp)
        test_thin_rib_and_strip(tmp)
        test_static_motion_same_pose(tmp)
    print("ALL OK")


if __name__ == "__main__":
    main()