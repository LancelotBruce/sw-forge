# -*- coding: utf-8 -*-
"""hole_wizard 面法向别名与面上草图平面过滤离线回归（不连 SolidWorks）。

覆盖：
  - face_normal 标准字段；
  - face_normal_mm 兼容别名（旧调用误写也能落到同一平面）；
  - 两个都传且一致可接受，不一致直接 BAD_REQUEST；
  - _sketch_face_core 跳过弯曲/非平面面，优先选真正可画草图的平面面；
  - 只有非平面面匹配时给出明确 NO_FACE 诊断，而不是含糊的“草图没开始”。

    D:\\Python\\python.exe scripts\\regression_hole_wizard_face.py
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py", "packages/feature/py"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

# ops_hole_wizard 顶层导入 sw_forge_runtime；离线回归用桩，避免依赖运行态。
if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._sw = lambda *a, **k: None
    rt._target_doc = lambda *a, **k: None
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import sw_core  # noqa: E402
import ops_hole_wizard as ohw  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeSurface:
    def __init__(self, planar):
        self.IsPlane = bool(planar)
        self.Identity = 4001 if planar else 4002


class FakeFace:
    def __init__(self, box_mm, normal=(1.0, 0.0, 0.0), planar=True, name=""):
        self.name = name
        self.Normal = list(normal)
        self._box_m = [v * 0.001 for v in box_mm]
        self._surface = FakeSurface(planar)

    def GetBox(self):
        return list(self._box_m)

    def GetSurface(self):
        return self._surface


class FakeBody:
    def __init__(self, faces):
        self._faces = list(faces)

    def GetFaces(self):
        return list(self._faces)


class FakeDoc:
    def __init__(self, faces):
        self._bodies = [FakeBody(faces)]

    def GetBodies2(self, *args):
        return list(self._bodies)


def test_alias():
    n, alias = ohw._resolve_face_normal({})
    expect(n is None and alias is False, (n, alias))

    n, alias = ohw._resolve_face_normal({"face_normal": [1, 0, 0]})
    expect(n == [1.0, 0.0, 0.0] and alias is False, (n, alias))

    n, alias = ohw._resolve_face_normal({"face_normal_mm": [0, 0, 1]})
    expect(n == [0.0, 0.0, 1.0] and alias is True, (n, alias))

    n, alias = ohw._resolve_face_normal({
        "face_normal": [0, 1, 0], "face_normal_mm": [0, 1, 0],
    })
    expect(n == [0.0, 1.0, 0.0] and alias is False, (n, alias))

    try:
        ohw._resolve_face_normal({
            "face_normal": [1, 0, 0], "face_normal_mm": [0, 0, 1],
        })
    except sw_core.SwError as exc:
        expect("BAD_REQUEST" in str(exc) and "不一致" in str(exc), str(exc))
    else:
        raise AssertionError("conflicting face_normal / face_normal_mm should fail")


def test_planar_filter():
    cylinder = FakeFace([-5, -5, -5, 5, 5, 5], (1, 0, 0), planar=False, name="cyl")
    planar = FakeFace([-20, -20, -20, 20, 20, 20], (1, 0, 0), planar=True, name="plane")
    doc = FakeDoc([cylinder, planar])
    found, err = sw_core._sketch_face_core(doc, point_mm=[0, 0, 0], normal=[1, 0, 0])
    expect(err is None and found["face"] is planar,
           f"should skip non-planar face, got {found['face'].name!r}")

    # 不给法向也应按点距离选最近平面，不被弯曲面包围盒抢走。
    found, err = sw_core._sketch_face_core(doc, point_mm=[0, 0, 0], normal=None)
    expect(err is None and found["face"] is planar, found["face"].name)

    only_cyl = FakeDoc([cylinder])
    try:
        sw_core._sketch_face_core(only_cyl, point_mm=[0, 0, 0], normal=[1, 0, 0])
    except sw_core.SwError as exc:
        msg = str(exc)
        expect("NO_FACE" in msg and "都不是平面" in msg and "face_normal_mm" in msg, msg)
    else:
        raise AssertionError("only non-planar faces should raise NO_FACE")


def main():
    test_alias()
    test_planar_filter()
    print("PASS hole_wizard_face: alias + planar face filter (offline)")


if __name__ == "__main__":
    main()