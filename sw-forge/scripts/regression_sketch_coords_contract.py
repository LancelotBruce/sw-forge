# -*- coding: utf-8 -*-
"""草图坐标语义 coords=auto/local/model 契约离线回归（不连 SolidWorks）。

覆盖 2026-12-26 圆盘提手座_v1 现场问题：
  - 自定义基准面上把局部 (u,v) 写成 3 元 [a,b,0] 当模型坐标 → 投飞/COM_NULL；
    现在 coords='auto' 也会用基准面方程写前预检并 POINT_OFF_PLANE（附 spatialFrame）；
  - coords='local' 一律按局部坐标透传，3 元必须 z≈0；coords='model' 只收 3 元模型坐标；
  - 内置基准面 local/model 语义与 2D 投影映射保持正确；
  - build_spec 允许并校验 sketch.coords（auto/local/model）；
  - sketch() 的预检在选基准面/InsertSketch 之前阻断错误用法（零 COM 调用）。

运行：
  python scripts/regression_sketch_coords_contract.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = str(ROOT / "packages" / "core" / "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import build_spec  # noqa: E402
import sw_sketch  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, *substrs):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        for sub in substrs:
            expect(sub in text, "error %r missing %r" % (text, sub))
        return exc
    raise AssertionError("expected exception containing %r" % (substrs,))


# 与圆盘提手座_v1 相近的 60° 倾斜基准面：法向 [-0.866, 0, 0.5]
FRAME_AXES = {
    "origin_mm": [-47.745, 0.0, 27.566],
    "u": [0.0, -1.0, 0.0],
    "v": [0.5, 0.0, 0.8660254],
    "n": [-0.8660254, 0.0, 0.5],
}
FRAME = sw_sketch.spatial.frame_from_axes(FRAME_AXES, source="refplane_transform")
# 平面内点：origin + 10*u + 20*v
ON_PLANE = [
    round(FRAME_AXES["origin_mm"][i] + 10.0 * FRAME_AXES["u"][i] + 20.0 * FRAME_AXES["v"][i], 6)
    for i in range(3)
]
OFF_PLANE = [0.0, 0.0, 0.0]


def test_normalize_coords():
    expect(sw_sketch._normalize_coords(None) == "auto", "None 默认 auto")
    expect(sw_sketch._normalize_coords("local") == "local", "local")
    expect(sw_sketch._normalize_coords("2D") == "local", "2d 别名 local")
    expect(sw_sketch._normalize_coords("model") == "model", "model")
    expect(sw_sketch._normalize_coords("world") == "model", "world 别名 model")
    expect_raises(lambda: sw_sketch._normalize_coords("plane"), "BAD_REQUEST", "coords")


def test_validate_coords_semantics():
    # local：2D 与 [u,v,0] 均可，不做平面校验，变换函数原样透传
    ents_local = [{"type": "rectangle", "corner": [10.0, 20.0], "opposite": [90.0, 60.0]}]
    cnt = sw_sketch._validate_coords_entities(ents_local, "local", plane_label="基准面2", frame=FRAME)
    expect(cnt == {"2d": 2, "3d": 0}, "local 2D 计数不对: %r" % cnt)
    proj = sw_sketch._project_entities_via_transform(ents_local, None, coords="local")
    expect(proj[0]["corner"] == [10.0, 20.0, 0.0] and proj[0]["opposite"] == [90.0, 60.0, 0.0],
           "local 模式应跳过 mat16 原样落局部 [u,v,0]：%r" % proj)

    ents_local3 = [{"type": "rectangle", "corner": [10.0, 20.0, 0.0], "opposite": [90.0, 60.0, 0.0]}]
    cnt3 = sw_sketch._validate_coords_entities(ents_local3, "local", plane_label="基准面2", frame=FRAME)
    expect(cnt3 == {"2d": 0, "3d": 2}, "local [u,v,0] 应通过")
    expect_raises(
        lambda: sw_sketch._validate_coords_entities(
            [{"type": "rectangle", "corner": [10.0, 20.0, 5.0], "opposite": [90.0, 60.0, 0.0]}],
            "local", plane_label="基准面2", frame=FRAME),
        "BAD_REQUEST", "第三分量", "coords='local'")

    # model：只收 3 元；在面上通过，不在面上 POINT_OFF_PLANE 并提示 local/附 frame
    ents_on = [{"type": "rectangle", "corner": ON_PLANE, "opposite": ON_PLANE}]
    cntm = sw_sketch._validate_coords_entities(ents_on, "model", plane_label="基准面2", frame=FRAME)
    expect(cntm == {"2d": 0, "3d": 2}, "model 在面上应通过")
    expect_raises(
        lambda: sw_sketch._validate_coords_entities(
            [{"type": "rectangle", "corner": [0.0, 0.0], "opposite": [10.0, 10.0]}],
            "model", plane_label="基准面2", frame=FRAME),
        "BAD_REQUEST", "coords='model'", "2 元")
    err = expect_raises(
        lambda: sw_sketch._validate_coords_entities(
            [{"type": "rectangle", "corner": OFF_PLANE, "opposite": [10.0, 0.0, 0.0]}],
            "model", plane_label="基准面2", frame=FRAME),
        "POINT_OFF_PLANE", "基准面2", "距平面")
    expect("spatialFrame=" in str(err), "错误应带 spatialFrame 便于纠偏: %s" % err)

    # auto：2D 局部通过；3D 模型点也必须落面，否则 POINT_OFF_PLANE 且提示 coords:'local'
    cta = sw_sketch._validate_coords_entities(
        [{"type": "rectangle", "corner": [10.0, 20.0], "opposite": [90.0, 60.0]}],
        "auto", plane_label="基准面2", frame=FRAME)
    expect(cta == {"2d": 2, "3d": 0}, "auto 2D 应通过并计 2d")
    erra = expect_raises(
        lambda: sw_sketch._validate_coords_entities(
            [{"type": "rectangle", "corner": [10.0, 20.0, 0.0], "opposite": [90.0, 60.0, 0.0]}],
            "auto", plane_label="基准面2", frame=FRAME),
        "POINT_OFF_PLANE", "coords:'local'", "spatialFrame=")
    expect("基准面2" in str(erra), "auto 预检错误应标出基准面名")


def test_effective_mode_and_transform_auto_model():
    counts2 = {"2d": 2, "3d": 0}
    counts3 = {"2d": 0, "3d": 2}
    mixed = {"2d": 1, "3d": 1}
    expect(sw_sketch._effective_coords_mode("auto", counts2) == "local", "auto+2D => local")
    expect(sw_sketch._effective_coords_mode("auto", counts3) == "model", "auto+3D => model")
    expect(sw_sketch._effective_coords_mode("auto", mixed) == "mixed", "auto 混合 => mixed")
    expect(sw_sketch._effective_coords_mode("local", counts3) == "local", "显式 local 不回退")

    ident = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
    ents = [{"type": "rectangle", "corner": [10.0, 20.0, 0.0], "opposite": [90.0, 60.0, 0.0]}]
    proj_auto = sw_sketch._project_entities_via_transform(ents, ident, coords="auto")
    expect(proj_auto[0]["corner"] == [10.0, 20.0, 0.0], "auto 3D 经 mat16 投影应正确")
    proj_model = sw_sketch._project_entities_via_transform(ents, ident, coords="model")
    expect(proj_model[0]["corner"] == [10.0, 20.0, 0.0], "model 3D 经 mat16 投影应正确")


def test_builtin_local_projection():
    ents = [{"type": "rectangle", "corner": [10.0, 20.0], "opposite": [90.0, 60.0]}]
    # top 面：2D (u,v) 投影为 [u, -v, 0]；coords=local 走同一套 2D 投影
    out = sw_sketch._project_entities(sw_sketch._entities_as_local_2d(ents), "top")
    expect(out[0]["corner"] == [10.0, -20.0, 0.0], "top 面 local 投影应为 [u,-v,0]: %r" % out)
    # model 3D 点在 front 面 z=0 通过，z≠0 被内置面校验拦住
    ents_f = [{"type": "rectangle", "corner": [10.0, 20.0, 0.0], "opposite": [90.0, 60.0, 0.0]}]
    sw_sketch._validate_coords_entities(ents_f, "model", plane_label="front")
    out_f = sw_sketch._project_entities(ents_f, "front")
    expect(out_f[0]["corner"] == [10.0, 20.0, 0.0], "front model 投影应保持 xy")
    expect_raises(
        lambda: sw_sketch._project_entities(
            [{"type": "rectangle", "corner": [10.0, 20.0, 5.0], "opposite": [90.0, 60.0, 0.0]}],
            "front"),
        "POINT_OFF_PLANE", "前视基准面")


def test_build_spec_coords_contract():
    ent = [{"type": "rectangle", "corner": [0, 0], "opposite": [80, 20]}]
    for mode in ("auto", "local", "model"):
        steps = [{"op": "sketch", "on": "基准面2", "coords": mode, "entities": ent}]
        build_spec.validate_build_steps(steps)
    expect_raises(
        lambda: build_spec.validate_build_steps(
            [{"op": "sketch", "on": "基准面2", "coords": "world", "entities": ent}]),
        "coords", "auto/local/model")
    expect_raises(
        lambda: build_spec.validate_build_steps(
            [{"op": "sketch", "on": "基准面2", "coords": 123, "entities": ent}]),
        "coords", "字符串")


def test_sketch_blocks_before_com():
    class FakeSM:
        entered = 0

        def InsertSketch(self, flag):
            FakeSM.entered += 1

    class FakeDoc:
        SketchManager = FakeSM()

    orig = {
        "_require_part": sw_sketch._require_part,
        "_pick_plane": sw_sketch._pick_plane,
        "ref_plane_axes": sw_sketch.ref_plane_axes,
        "_clear_selection": sw_sketch._clear_selection,
        "select_plane": sw_sketch.select_plane,
    }
    selected = []

    class FakeFeat:
        Name = "基准面2"

    try:
        sw_sketch._require_part = lambda doc, what: True
        sw_sketch._pick_plane = lambda doc, on: ("基准面2", FakeFeat())
        sw_sketch.ref_plane_axes = lambda feat: dict(FRAME_AXES)
        sw_sketch._clear_selection = lambda doc: None
        sw_sketch.select_plane = lambda doc, name, feat: selected.append(name) or True

        doc = FakeDoc()
        err = expect_raises(
            lambda: sw_sketch.sketch(
                doc, on="基准面2",
                entities=[{"type": "rectangle", "corner": [10.0, 20.0, 0.0],
                           "opposite": [90.0, 60.0, 0.0]}],
                coords="auto"),
            "POINT_OFF_PLANE", "coords:'local'", "spatialFrame=")
        expect("基准面2" in str(err), "sketch 预检错误应带基准面名")
        expect(FakeSM.entered == 0, "错误坐标必须在 InsertSketch 之前拦截")
        expect(not selected, "错误坐标不应走到 select_plane（零 COM 选择）")

        # 显式 local 通过预检：会走到 select_plane/InsertSketch（证明语义放行路径）
        # FakeSM 不实现完整 COM，只验证 select_plane 被调用后抛出后续错误不算预检拦截。
        try:
            sw_sketch.sketch(
                doc, on="基准面2",
                entities=[{"type": "rectangle", "corner": [10.0, 20.0],
                           "opposite": [90.0, 60.0]}],
                coords="local")
        except Exception:  # noqa: BLE001
            pass
        expect(selected == ["基准面2"], "coords=local 应通过写前预检进入选面步骤")
    finally:
        for name, fn in orig.items():
            setattr(sw_sketch, name, fn)


def main():
    test_normalize_coords()
    test_validate_coords_semantics()
    test_effective_mode_and_transform_auto_model()
    test_builtin_local_projection()
    test_build_spec_coords_contract()
    test_sketch_blocks_before_com()
    print("PASS regression_sketch_coords_contract: auto/local/model 语义 / 平面预检 / build_spec / 写前零COM拦截")


if __name__ == "__main__":
    main()