# -*- coding: utf-8 -*-
"""T61 离线回归：已旋转组件世界平面法向（Transform2 转置口径）。

覆盖：
* 平板支架 v4 后支撑架已旋转 12° 的 Transform2.ArrayData 原始值
* _world_plane('top') 应把局部上视面法向换算为世界 +X（与主体框架右视面平行）
* _plane_relation 与主体框架右视距离应为 14.7 mm（与直连 AddMate5 成功值一致）

运行：
  D:\\Python\\python.exe scripts\\regression_t61_closure_offline.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for pkg in ("core", "mesh", "feature"):
    path = os.path.join(ROOT, "packages", pkg, "py")
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401
import ops_assembly  # noqa: E402


def test_rotated_plane_world_transform():
    # 2026-12-30 从平板支架_v4_装配.SLDASM 的 平板支架_后支撑架-1 实读
    support_raw = [
        0.0, -0.978148, -0.207912,
        1.0, 0.0, 0.0,
        0.0, -0.207912, 0.978148,
        -0.0147, 0.267157, 0.038761,
        1.0, 0.0, 0.0, 0.0,
    ]
    frame_raw = [
        1.0, 0.0, 0.0,
        0.0, 1.0, 0.0,
        0.0, 0.0, 1.0,
        0.0, 0.0, 0.0,
        1.0, 0.0, 0.0, 0.0,
    ]
    point, normal = ops_assembly._world_plane(support_raw, "top")
    assert all(abs(a - b) < 1e-5 for a, b in zip(point, [-14.7, 267.157, 38.761])), point
    assert all(abs(a - b) < 1e-5 for a, b in zip(normal, [1.0, 0.0, 0.0])), normal
    rel = ops_assembly._plane_relation(support_raw, "top", frame_raw, "right")
    assert abs(rel["parallelDeg"]) < 1e-4, rel
    assert abs(rel["distanceMm"] - 14.7) < 1e-3, rel
    print("T61 assembly rotated-plane offline regression PASS")


def main():
    test_rotated_plane_world_transform()


if __name__ == "__main__":
    main()