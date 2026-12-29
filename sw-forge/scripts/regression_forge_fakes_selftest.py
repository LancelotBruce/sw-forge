# -*- coding: utf-8 -*-
"""统一替身层自检：怪癖必须复刻，缺口必须显式报错。

这套自检只验"替身自己像不像真机"，不验任何 op。它存在的意义是：以后有人
嫌严格、想把替身改宽时，先在这里看见反例。

用法：
    python.exe scripts\\regression_forge_fakes_selftest.py
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import forge_fakes as fakes  # noqa: E402


def _raises(exc_type, fn, contains: str = "") -> None:
    try:
        fn()
    except exc_type as exc:  # noqa: BLE001
        if contains:
            fakes.expect(contains in str(exc), f"异常文案缺少 {contains}：{exc}")
        return
    raise AssertionError(f"应抛 {exc_type.__name__}，实际没抛")


def test_drawing_edit_rebuild_is_attribute():
    drw = fakes.drawing_doc(title="D1")
    fakes.expect(drw.EditRebuild3 is True, "图纸 EditRebuild3 取属性应得 True")
    _raises(TypeError, lambda: drw.EditRebuild3(), "not callable")


def test_sheet_properties_is_property_not_method():
    sheet = fakes.Sheet(width_mm=420, height_mm=297)
    props = sheet.GetProperties
    fakes.expect(isinstance(props, list) and len(props) == 8, f"GetProperties 应返回 8 个数：{props}")
    fakes.expect_close(fakes.m_to_mm(props[0]), 420, 1e-6, "纸宽应按米返回")
    _raises(TypeError, lambda: sheet.GetProperties(0), "not callable")


def test_view_position_write_is_silent():
    view = fakes.View(position_mm=(100, 50))
    before = view.Position
    view.Position = (999, 999)
    fakes.expect(view.Position == before, "View.Position 写入应静默不生效")
    fakes.expect(view.position_writes == [(999.0, 999.0)], "写入意图必须留痕，便于断言被调用过")


def test_unsigned_members_raise():
    view = fakes.View()
    _raises(TypeError, lambda: view.GetVisibleEntityCount(0), "非选择性的参数")
    _raises(TypeError, lambda: view.GetVisibleEntities(0, True), "非选择性的参数")
    doc = fakes.part_doc()
    _raises(TypeError, lambda: doc.Extension.Save3(""), "非选择性的参数")
    sw = fakes.Sw(documents=[doc])
    _raises(TypeError, lambda: sw.ActivateDoc3("Part1", True, 0), "非选择性的参数")
    fakes.expect(sw.ActivateDoc("Part1") is doc, "ActivateDoc(title) 应可用")


def test_units_follow_real_convention():
    edge = fakes.Edge(length_mm=25.0)
    fakes.expect_close(edge.GetLength(), 0.025, 1e-9, "边线长度应返回米")
    doc = fakes.part_doc(box_mm=(0, 0, 0, 40, 20, 10))
    fakes.expect_close(doc.GetPartBox(True)[3], 0.040, 1e-9, "GetPartBox(True) 应返回米")
    fakes.expect_close(doc.GetPartBox(False)[3], 40.0, 1e-9, "GetPartBox(False) 应返回毫米")
    mass = fakes.Mass(volume_mm3=1234.5)
    fakes.expect_close(mass.Volume(), 1234.5e-9, 1e-15, "Mass.Volume 应返回立方米")


def test_fillet_requires_selection():
    doc = fakes.part_doc()
    _raises(TypeError, lambda: doc.FeatureManager.FeatureFillet(0.5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
            "非选择性的参数")
    doc.selection_count = 1
    feat = doc.FeatureManager.FeatureFillet(0.5)
    # 特征名按本机 SW 中文口径（2026-12-30：凸台-拉伸1 / 圆角1），不是英文名
    fakes.expect(feat.Name == "圆角1", "选中后应返回圆角特征，且名字走中文口径：%r" % feat.Name)
    fakes.expect(feat.kind == "Fillet", "圆角特征类型应为 Fillet：%r" % feat.kind)


def test_unknown_member_is_loud():
    doc = fakes.part_doc()
    _raises(fakes.FakeMissing, lambda: doc.GetSomethingNeverRegistered(), "未在替身层登记")
    _raises(fakes.FakeMissing, lambda: getattr(doc, "TotallyMissing"), "未在替身层登记")


def test_dynamic_dispatch_mode():
    doc = fakes.part_doc(title="DynPart", dispatch="dynamic")
    fakes.expect(doc.GetTitle == "DynPart", "dynamic 模式下 GetTitle 取属性即得值")
    _raises(TypeError, lambda: doc.GetTitle(), "not callable")


def test_calls_recorder():
    doc = fakes.part_doc()
    doc.Extension.SelectByID2("面1", "FACE", 0, 0, 0, False, 0, None, 0)
    doc.calls.assert_count("SelectByID2", 1)
    _raises(AssertionError, lambda: doc.calls.assert_none("SelectByID2"), "不允许调用 SelectByID2")
    doc.calls.assert_none("FeatureFillet")


def test_save_as_writes_and_reports_errors():
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "x.SLDPRT")
        doc = fakes.part_doc(path=os.path.join(td, "old.SLDPRT"))
        errs = fakes.Variant(2, 0)
        warns = fakes.Variant(2, 0)
        doc.Extension.save_errors = 42
        doc.Extension.SaveAs(target, 0, 1, None, errs, warns)
        fakes.expect(errs.value == 42, f"Errors 应回写成 42，实际 {errs.value}")
        fakes.expect(os.path.getsize(target) == len(b"fake-sldprt"), "应真写盘")
        fakes.expect(doc.Extension.write_paths == [target], "应记录写盘路径")


def test_patched_restores():
    class Mod:
        value = 1

    mod = Mod()
    with fakes.patched((mod, {"value": 2})):
        fakes.expect(mod.value == 2, "补丁应生效")
    fakes.expect(mod.value == 1, "退出后应还原")


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d 项替身自检（怪癖 %d 条登记）" % (len(tests), len(fakes.QUIRK_REGISTRY)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
