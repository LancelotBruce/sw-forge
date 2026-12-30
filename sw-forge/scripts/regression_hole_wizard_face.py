# -*- coding: utf-8 -*-
"""hole_wizard 面法向别名与面上草图平面过滤离线回归（不连 SolidWorks）。

覆盖：
  - face_normal 标准字段；
  - face_normal_mm 兼容别名（旧调用误写也能落到同一平面）；
  - 两个都传且一致可接受，不一致直接 BAD_REQUEST；
  - _sketch_face_core 跳过弯曲/非平面面，优先选真正可画草图的平面面；
  - 只有非平面面匹配时给出明确 NO_FACE 诊断，而不是含糊的“草图没开始”。

    python.exe scripts\\regression_hole_wizard_face.py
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

import forge_fakes as fakes  # noqa: E402  统一替身层（scripts/ 已在 sys.path[0]）
import sw_core  # noqa: E402
import ops_hole_wizard as ohw  # noqa: E402


expect = fakes.expect


def face(box_mm, normal=(1.0, 0.0, 0.0), planar=True, name=""):
    """面替身：盒按毫米给（GetBox 走米），曲面类型走 surface_kind，平面带 Identity=4001。"""
    return fakes.Face(box_mm=box_mm, normal=normal, name=name,
                      surface_kind="plane" if planar else "cylinder",
                      identity=4001 if planar else 4002)


def doc_with(faces):
    return fakes.part_doc(title="T-hole", solid_bodies=1, planes=False,
                          bodies=[fakes.Body(faces=faces)])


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
    cylinder = face([-5, -5, -5, 5, 5, 5], (1, 0, 0), planar=False, name="cyl")
    planar = face([-20, -20, -20, 20, 20, 20], (1, 0, 0), planar=True, name="plane")
    doc = doc_with([cylinder, planar])
    found, err = sw_core._sketch_face_core(doc, point_mm=[0, 0, 0], normal=[1, 0, 0])
    expect(err is None and found["face"] is planar,
           f"should skip non-planar face, got {found['face'].name!r}")

    # 不给法向也应按点距离选最近平面，不被弯曲面包围盒抢走。
    found, err = sw_core._sketch_face_core(doc, point_mm=[0, 0, 0], normal=None)
    expect(err is None and found["face"] is planar, found["face"].name)

    only_cyl = doc_with([cylinder])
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