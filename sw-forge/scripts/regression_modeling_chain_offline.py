# -*- coding: utf-8 -*-
"""离线回归：整条建模链路能在无 SolidWorks 环境跑通（草图→拉伸→圆角→阵列→切除→质量→另存）。

为什么有这条（2026-12-30）：替身统一层 v0 落地时只有保存前校验、特征编辑两个脚本绿通，
`ops_sketch` / `ops_analysis` 的离线覆盖是 0，等于"能挡错、不能建"。这脚本用真实
生产代码（`sw_sketch.sketch` / `sw_feature.extrude|fillet|pattern` / `sw_read.mass_properties`
/ `sw_document.save_as`）在替身上跑完整条零件建模链，把草图层从零覆盖拉起来。

口径（不许含糊）：
  · 这里验证的是**调用契约与护栏链**——参数怎么传、成员怎么调、特征怎么进树、
    写后复核怎么判、失败怎么回滚。**不是几何真值**。
  · `VolumeEngine` 只按"草图轮廓面积 × 深度"记材料增减，让"切除后体积必须减少"
    这条护栏在无 CAD 时有可判信号；它不做布尔运算，体积数不能当几何验收依据。
  · 不装 `VolumeEngine` 时体积恒为常数，切除应当被 CUT_ZERO_REMOVAL 拦下并回滚
    ——本脚本把这条也测了，防止哪天替身悄悄把护栏喂绿。
"""

import math
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
for _path in (CORE, HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import forge_server  # noqa: E402,F401  只为按生产口径装载模块
import forge_fakes as fakes  # noqa: E402
import sw_com  # noqa: E402
import sw_document  # noqa: E402
import sw_feature  # noqa: E402
import sw_read  # noqa: E402
import sw_sketch  # noqa: E402

BOX = (0.0, 0.0, 0.0, 40.0, 20.0, 10.0)


def _rect_entities():
    return [
        {"type": "line", "from": [0, 0], "to": [40, 0]},
        {"type": "line", "from": [40, 0], "to": [40, 20]},
        {"type": "line", "from": [40, 20], "to": [0, 20]},
        {"type": "line", "from": [0, 20], "to": [0, 0]},
    ]


def _part(**kw):
    kw.setdefault("title", "ChainPart")
    kw.setdefault("box_mm", BOX)
    # 实体必须是"真有 12 条棱的盒体"：圆角那站靠 SelectByRay 打射线拾边，
    # 实体没有边就等于射线永远打空（以前替身会凭包围盒凭空造一条边，测不出真问题）。
    kw.setdefault("bodies", [fakes.box_body(BOX)])
    return fakes.part_doc(**kw)


def _block():
    """基准块：前视面画 40×20 矩形并拉 10 mm。返回 (doc, 草图名, 拉伸回包)。"""
    doc = _part()
    doc.volume_engine = fakes.VolumeEngine()
    sk = sw_sketch.sketch(doc, on="front", entities=_rect_entities())
    ext = sw_feature.extrude(doc, sketch_name=sk["name"], depth_mm=10)
    return doc, sk["name"], ext


def _raises(fn, contains, code=""):
    try:
        fn()
    except sw_com.SwError as exc:
        text = str(exc)
        assert contains in text, "报错内容不含 %r：%s" % (contains, text)
        if code:
            assert text.startswith(code), "错误码不是 %s：%s" % (code, text)
        return exc
    raise AssertionError("应当报错但没有报：%r" % contains)


# ---------------------------------------------------------------- 草图站
def test_sketch_closed_contour_on_front():
    doc = _part()
    out = sw_sketch.sketch(doc, on="front", entities=_rect_entities())
    assert out["segments"] == 4, out
    assert out["entities"] == {"line": 4}, out
    assert out["spatialPrecheck"]["contour"]["closed"] is True, out
    assert out["spatialPrecheck"]["contour"]["openEndpointCount"] == 0, out
    assert out["name"] == "草图1", out


def test_sketch_resolves_each_base_plane():
    for keyword, want in (("front", "前视基准面"), ("top", "上视基准面"),
                          ("right", "右视基准面")):
        doc = _part()
        out = sw_sketch.sketch(doc, on=keyword, entities=_rect_entities())
        assert out["on"] == want, (keyword, out)


def test_sketch_rejects_unknown_plane():
    doc = _part()
    _raises(lambda: sw_sketch.sketch(doc, on="不存在的面", entities=_rect_entities()),
            "基准面")


# ---------------------------------------------------------------- 拉伸站
def test_extrude_appends_feature_to_tree():
    doc, sketch_name, out = _block()
    assert out["name"] == "凸台-拉伸1", out
    assert out["type"] == "Boss-Extrude", out
    assert out["sketch"] == sketch_name, out
    assert out["depth_mm"] == 10.0, out
    names = sw_read.feature_names(doc)
    assert names[-1] == "凸台-拉伸1", names
    assert "草图1" in names, names


def test_extrude_second_boss_gets_next_index():
    doc, _sk, first = _block()
    sk2 = sw_sketch.sketch(doc, on="front", entities=_rect_entities())
    second = sw_feature.extrude(doc, sketch_name=sk2["name"], depth_mm=5)
    assert first["name"] == "凸台-拉伸1" and second["name"] == "凸台-拉伸2", (first, second)


def test_extrude_missing_sketch_reports_clearly():
    doc = _part()
    _raises(lambda: sw_feature.extrude(doc, sketch_name="草图9", depth_mm=10), "草图9")


# ---------------------------------------------------------------- 圆角 / 阵列
def test_fillet_creates_feature_after_ray_pick():
    doc, _sk, _ext = _block()
    out = sw_feature.fillet(doc, edges=[[40, 0, 10]], radius_mm=2)
    assert out["name"] == "圆角1", out
    assert out["radius_mm"] == 2.0, out
    assert sw_read.feature_names(doc)[-1] == "圆角1"
    # 射线拾取必须真的走过 SelectByRay（不是靠"默认选中"混过去）
    assert doc.Extension.select_by_ray_calls, "圆角没走 SelectByRay"


def test_fillet_off_body_reports_nothing_picked():
    doc, _sk, _ext = _block()
    _raises(lambda: sw_feature.fillet(doc, edges=[[400, 400, 400]], radius_mm=2),
            "一条边都没选中")


def test_linear_pattern_seeds_from_named_feature():
    doc, _sk, ext = _block()
    out = sw_feature.pattern(doc, feature=ext["name"], kind="linear",
                             count=3, spacing_mm=15)
    assert out["name"] == "线性阵列1", out
    assert out["method"] == "FeatureLinearPattern2", out
    assert out["instances"] == 3 and out["instancesVerified"] is True, out
    assert sw_read.feature_names(doc)[-1] == "线性阵列1"


def test_pattern_unknown_seed_reports():
    doc, _sk, _ext = _block()
    _raises(lambda: sw_feature.pattern(doc, feature="没有这个特征", kind="linear"),
            "找不到特征")


# ---------------------------------------------------------------- 切除站
def test_cut_reduces_volume_with_engine():
    doc, _sk, _ext = _block()
    before = sw_read.mass_properties(doc)["volume_mm3"]
    sk2 = sw_sketch.sketch(doc, on="top", entities=[
        {"type": "circle", "center": [20, 10], "radius": 5}])
    out = sw_feature.extrude(doc, sketch_name=sk2["name"], depth_mm=10, cut=True)
    assert out["name"] == "切除-拉伸1", out
    assert out["type"] == "Cut-Extrude", out
    after = sw_read.mass_properties(doc)["volume_mm3"]
    assert after < before, (before, after)
    # 面积×深度 ≈ 785 mm³，容差放到 1e-6 相对量级之外，只验方向与量级
    assert abs((before - after) - math.pi * 5 ** 2 * 10) < 1.0, (before, after)


def test_cut_without_engine_is_blocked_and_rolled_back():
    doc = _part()  # 故意不装 VolumeEngine：体积恒定 → 护栏必须拦
    sk = sw_sketch.sketch(doc, on="front", entities=_rect_entities())
    sw_feature.extrude(doc, sketch_name=sk["name"], depth_mm=10)
    sk2 = sw_sketch.sketch(doc, on="top", entities=[
        {"type": "circle", "center": [20, 10], "radius": 5}])
    _raises(lambda: sw_feature.extrude(doc, sketch_name=sk2["name"], depth_mm=10,
                                       cut=True), "体积未减少", code="CUT_ZERO_REMOVAL")


# ---------------------------------------------------------------- 读数 / 保存
def test_mass_properties_units():
    doc = _part()
    doc.mass.volume_mm3 = 8000.0
    doc.mass.mass_kg = 0.0624
    doc.mass.center_mm = (20.0, 10.0, 5.0)
    out = sw_read.mass_properties(doc)
    assert abs(out["volume_mm3"] - 8000.0) < 1e-6, out
    assert abs(out["mass_kg"] - 0.0624) < 1e-9, out
    assert out["center_mm"] == [20.0, 10.0, 5.0], out


def test_save_as_writes_file_after_rebuild_gate():
    doc, _sk, _ext = _block()
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "chain.sldprt")
        out = sw_document.save_as(doc, path=target)
        assert out["ok"] is True, out
        assert out["bytes"] == len(doc.Extension.save_bytes), out
        assert os.path.isfile(target)


def test_save_gate_blocks_only_when_still_needs_rebuild():
    """保存前重建的口径（2026-12-29 实机结论）：EditRebuild3 返回 False 不等于失败，
    只有"重建后仍待重建"才中止；这条护栏必须两条分支都测到。"""
    doc, _sk, _ext = _block()
    doc.rebuild_ok = False
    doc.needs_rebuild = False
    with tempfile.TemporaryDirectory() as td:
        ok_out = sw_document.save_as(doc, path=os.path.join(td, "clean.sldprt"))
        assert ok_out["ok"] is True, ok_out

    doc2, _sk, _ext = _block()
    doc2.rebuild_ok = False
    doc2.needs_rebuild = True
    doc2.Extension.save_bytes = b""
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "dirty.sldprt")
        bad = sw_document.save_as(doc2, path=target)
        assert bad["ok"] is False, bad
        assert "REBUILD_FAILED" in bad["error"], bad
        assert not os.path.exists(target), "重建失败不许留半成品"


# ---------------------------------------------------------------- 替身自身
def test_volume_engine_areas():
    eng = fakes.VolumeEngine()
    doc = _part()
    sk = sw_sketch.sketch(doc, on="front", entities=_rect_entities())
    rect = doc.SketchManager.last_sketch
    assert abs(eng.sketch_area_mm2(rect) - 800.0) < 1e-6, eng.sketch_area_mm2(rect)
    cir = sw_sketch.sketch(doc, on="top", entities=[
        {"type": "circle", "center": [20, 10], "radius": 5}])
    circle = doc.SketchManager.last_sketch
    assert abs(eng.sketch_area_mm2(circle) - math.pi * 25) < 1e-6
    assert cir["name"] == circle.Name
    assert abs(eng.delta_mm3(circle, 10.0) - math.pi * 25 * 10) < 1e-6


def test_feature_tree_walks_in_creation_order():
    doc, _sk, _ext = _block()
    sw_feature.fillet(doc, edges=[[40, 0, 10]], radius_mm=2)
    names, feat = [], doc.FirstFeature
    while feat is not None:
        names.append(feat.Name)
        feat = feat.GetNextFeature()
    assert names == ["前视基准面", "上视基准面", "右视基准面", "草图1",
                     "凸台-拉伸1", "圆角1"], names
    assert doc.GetFeatureCount() == len(names)


def test_unknown_member_raises_fake_missing():
    doc = _part()
    try:
        doc.Extension.NoSuchMember()
    except fakes.FakeMissing as exc:
        assert "未在替身层登记" in str(exc), exc
        return
    raise AssertionError("替身缺成员时必须抛 FakeMissing，不能静默返回 None")


def test_clear_selection_resets_both_counters():
    doc, _sk, _ext = _block()
    sw_feature.fillet(doc, edges=[[40, 0, 10]], radius_mm=2)
    doc.ClearSelection2(True)
    assert doc.selection_count == 0 and doc.SelectionManager.GetSelectedObjectCount2(-1) == 0


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()
