# -*- coding: utf-8 -*-
"""feat_rib 写前预检 / 成功判据 / 失败回滚离线回归（不连 SolidWorks）。

覆盖：
  - 非法 selection、segment 序号越界、草图无段时在 InsertRib 前拒绝；
  - InsertRib 未生成 Rib（只多出派生草图）→ RIB_NOT_CREATED，并回滚全部新增特征；
  - InsertRib 抛异常但已产生半成品 → FEAT_RIB_FAILED，并回滚半成品；
  - 生成 Rib 但体积增量 <= 0 → RIB_NOT_CREATED 并回滚；
  - 正常生成 Rib 且体积增量 > 0 → 返回筋名、回滚不触发；
  - 读不到体积时保留成功但返回 warnings，不静默宣称已验证体积。

    python scripts/regression_feat_rib.py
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

# 桥运行时把 forge_server 注册成 sw_forge_runtime；离线单测用最小桩替代，
# 避免为了 import ops_feature 拉起整台桥。
if "sw_forge_runtime" not in sys.modules:
    _rt = types.ModuleType("sw_forge_runtime")
    _rt._sw = lambda args: None
    _rt._target_doc = lambda sw, args: None
    _rt._need = lambda args, key: args.get(key)
    _rt._abs_path = lambda p: p
    _rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = _rt

import ops_feature  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, substr):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        expect(substr in str(exc), f"error message {str(exc)!r} missing {substr!r}")
        return exc
    raise AssertionError(f"expected exception containing {substr!r}")


class FakeSegment:
    def __init__(self, index):
        self.index = index
        self.selected = False

    def Select2(self, append, mark):
        self.selected = True
        return True


class FakeSketchObj:
    def __init__(self, segments=None):
        self._segments = segments

    def GetSketchSegments(self):
        return list(self._segments or [])


class FakeFeature:
    def __init__(self, name, kind="ProfileFeature", segments=None):
        self.Name = name
        self._kind = kind
        self._sketch = FakeSketchObj(segments)
        self.GetNextFeature = None

    def GetTypeName2(self):
        return self._kind

    def GetSpecificFeature2(self):
        return self._sketch

    def Select2(self, append, mark):
        return True


class FakeFM:
    def __init__(self, doc):
        self.doc = doc

    def GetFeatureCount(self, *_args):
        return len(self.doc.features)

    def InsertRib(self, *args):
        self.doc.insert_calls += 1
        self.doc.last_insert_args = args
        hook = self.doc.on_insert
        if hook:
            hook(self.doc, args)


class FakeExtension:
    def __init__(self, doc):
        self.doc = doc

    def GetLastFeatureAdded(self):
        return self.doc.features[-1] if self.doc.features else None


class FakeDoc:
    def __init__(self, features=None, snap=None, on_insert=None):
        self.features = list(features or [])
        self.snap = dict(snap or {"volume_mm3": 100.0, "bbox": [0, 0, 0, 10, 10, 10]})
        self.on_insert = on_insert
        self.insert_calls = 0
        self.selected_cleared = 0
        self.FeatureManager = FakeFM(self)
        self.Extension = FakeExtension(self)
        self._relink()

    def _relink(self):
        for i, feat in enumerate(self.features):
            feat.GetNextFeature = self.features[i + 1] if i + 1 < len(self.features) else None

    @property
    def FirstFeature(self):
        return self.features[0] if self.features else None

    def add(self, name, kind="Rib"):
        self.features.append(FakeFeature(name, kind))
        self._relink()
        return self.features[-1]

    def find(self, name):
        for feat in self.features:
            if feat.Name == name:
                return feat
        return None


def patch_ops(doc):
    """临时替换 ops_feature 的外部依赖；返回 restore 函数和 rollback 记录。"""
    calls = {"rollback": [], "selected": []}
    old = {
        "_target_doc": ops_feature._target_doc,
        "_sw": ops_feature._sw,
        "_clear_selection": ops_feature._clear_selection,
        "_select_sketch_mark": ops_feature._select_sketch_mark,
        "_geom_snapshot": ops_feature._geom_snapshot,
        "_find_feature": ops_feature._find_feature,
    }
    had_rollback = hasattr(sw_com, "rollback")
    old_rollback = getattr(sw_com, "rollback", None)

    def fake_rollback(d, names):
        calls["rollback"].append(list(names))
        removed = []
        for name in reversed(list(names)):
            for i, feat in enumerate(d.features):
                if feat.Name == name:
                    d.features.pop(i)
                    removed.append(name)
                    break
        d._relink()
        return removed

    ops_feature._target_doc = lambda sw, args: doc
    ops_feature._sw = lambda args: None
    ops_feature._clear_selection = lambda d: calls.__setitem__("selected", calls["selected"] + [1])
    ops_feature._select_sketch_mark = lambda d, name, mark, append=False: True
    ops_feature._geom_snapshot = lambda d: dict(d.snap)
    ops_feature._find_feature = lambda d, name: d.find(name)
    sw_com.rollback = fake_rollback

    def restore():
        for name, value in old.items():
            setattr(ops_feature, name, value)
        if had_rollback:
            sw_com.rollback = old_rollback
        else:
            try:
                del sw_com.rollback
            except AttributeError:
                pass

    return restore, calls


def make_doc(segments=None, snap=None, on_insert=None):
    return FakeDoc(
        features=[FakeFeature("草图1", "ProfileFeature",
                              segments=segments if segments is not None else [FakeSegment(1)])],
        snap=snap,
        on_insert=on_insert,
    )


def run_case(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"[{name}] {type(exc).__name__}: {exc}") from exc
    print(f"  ok {name}")


def main():
    def case_bad_selection():
        doc = make_doc()
        restore, calls = patch_ops(doc)
        try:
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8, "selection": "edge"}),
                "BAD_REQUEST：selection=edge 不支持")
            expect(doc.insert_calls == 0, doc.insert_calls)
            expect(calls["rollback"] == [], calls)
        finally:
            restore()

    def case_bad_thickness():
        doc = make_doc()
        restore, _ = patch_ops(doc)
        try:
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 0}), "thickness_mm 必须 > 0")
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": "abc"}), "thickness_mm 必须是数字")
            expect(doc.insert_calls == 0, doc.insert_calls)
        finally:
            restore()

    def case_bad_segment_index():
        doc = make_doc(segments=[FakeSegment(1), FakeSegment(2)])
        restore, calls = patch_ops(doc)
        try:
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8, "selection": "segment",
                 "reference_edge_index": 3}),
                "RIB_PRECHECK_FAILED：selection=segment 时 reference_edge_index=3")
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8, "selection": "segment",
                 "reference_edge_index": 0}),
                "RIB_PRECHECK_FAILED")
            expect(doc.insert_calls == 0 and calls["rollback"] == [], (doc.insert_calls, calls))
        finally:
            restore()

    def case_empty_sketch():
        doc = make_doc(segments=[])
        restore, _ = patch_ops(doc)
        try:
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8}),
                "RIB_PRECHECK_FAILED：草图 草图1 没有可用的草图段")
            expect(doc.insert_calls == 0, doc.insert_calls)
        finally:
            restore()

    def case_no_rib_created_rolls_back_all_new():
        def on_insert(doc, args):
            doc.add("派生草图1", "ProfileFeature")
            doc.add("草图2", "ProfileFeature")  # 模拟多出来的半成品

        doc = make_doc(on_insert=on_insert)
        restore, calls = patch_ops(doc)
        try:
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8}), "RIB_NOT_CREATED")
            expect(doc.insert_calls == 1, doc.insert_calls)
            expect(calls["rollback"] == [["派生草图1", "草图2"]], calls["rollback"])
            expect([f.Name for f in doc.features] == ["草图1"], [f.Name for f in doc.features])
        finally:
            restore()

    def case_insert_raises_rolls_back_partial():
        def on_insert(doc, args):
            doc.add("草图半成品", "ProfileFeature")
            raise RuntimeError("InsertRib 失败")

        doc = make_doc(on_insert=on_insert)
        restore, calls = patch_ops(doc)
        try:
            exc = expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8}), "FEAT_RIB_FAILED：InsertRib 异常")
            expect("rollback=" in str(exc), str(exc))
            expect(calls["rollback"] == [["草图半成品"]], calls["rollback"])
            expect([f.Name for f in doc.features] == ["草图1"], [f.Name for f in doc.features])
        finally:
            restore()

    def case_zero_volume_delta_rolls_back():
        def on_insert(doc, args):
            doc.add("Rib1", "Rib")

        doc = make_doc(on_insert=on_insert)
        restore, calls = patch_ops(doc)
        try:
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8}),
                "RIB_NOT_CREATED：筋特征已生成但体积没有正向变化")
            expect(calls["rollback"] == [["Rib1"]], calls["rollback"])
            expect([f.Name for f in doc.features] == ["草图1"], [f.Name for f in doc.features])
        finally:
            restore()

    def case_negative_volume_delta_rolls_back():
        def on_insert(doc, args):
            doc.add("Rib1", "Rib")
            doc.snap = {"volume_mm3": 90.0}

        doc = make_doc(on_insert=on_insert)
        restore, calls = patch_ops(doc)
        try:
            expect_raises(lambda: ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8}),
                "RIB_NOT_CREATED：筋特征已生成但体积没有正向变化")
            expect(calls["rollback"] == [["Rib1"]], calls["rollback"])
            expect([f.Name for f in doc.features] == ["草图1"], [f.Name for f in doc.features])
        finally:
            restore()

    def case_success_returns_rib_name():
        def on_insert(doc, args):
            doc.add("派生草图1", "ProfileFeature")
            doc.add("Rib1", "Rib")
            doc.snap = {"volume_mm3": 120.0}

        doc = make_doc(on_insert=on_insert)
        restore, calls = patch_ops(doc)
        try:
            out = ops_feature.feat_rib({"sketch": "草图1", "thickness_mm": 8})
            expect(out["ok"] is True and out["feature"] == "Rib1", out)
            expect(out["featureType"] == "Rib", out)
            expect(abs(out["volumeDeltaMm3"] - 20.0) < 1e-9, out)
            expect(calls["rollback"] == [], calls["rollback"])
            expect("warnings" in out and out["warnings"] == [], out)
        finally:
            restore()

    def case_segment_mode_passes_zero_reference_index():
        def on_insert(doc, args):
            doc.add("Rib1", "Rib")
            doc.snap = {"volume_mm3": 120.0}

        doc = make_doc(segments=[FakeSegment(1)], on_insert=on_insert)
        restore, _ = patch_ops(doc)
        try:
            out = ops_feature.feat_rib(
                {"sketch": "草图1", "thickness_mm": 8,
                 "selection": "segment", "reference_edge_index": 1})
            expect(out["ok"] is True, out)
            expect(out["selection"] == "segment:1", out)
            expect(doc.last_insert_args[3] == 0,
                   f"InsertRib ReferenceEdgeIndex 应为 0，实际 {doc.last_insert_args[3]}")
        finally:
            restore()

    def case_volume_unavailable_success_with_warning():
        def on_insert(doc, args):
            doc.add("Rib1", "Rib")
            doc.snap = {}

        doc = make_doc(on_insert=on_insert)
        restore, _ = patch_ops(doc)
        try:
            out = ops_feature.feat_rib({"sketch": "草图1", "thickness_mm": 8})
            expect(out["ok"] is True and out["feature"] == "Rib1", out)
            expect(out["volumeDeltaMm3"] is None, out)
            expect(any("volumeDeltaUnverified" in w for w in out["warnings"]), out)
        finally:
            restore()

    cases = [
        ("bad_selection_rejected_before_insert", case_bad_selection),
        ("bad_thickness_rejected", case_bad_thickness),
        ("segment_index_out_of_range_rejected", case_bad_segment_index),
        ("empty_sketch_rejected", case_empty_sketch),
        ("no_rib_created_rolls_back_all_new_features", case_no_rib_created_rolls_back_all_new),
        ("insert_exception_rolls_back_partial", case_insert_raises_rolls_back_partial),
        ("zero_or_negative_volume_delta_rolls_back", case_zero_volume_delta_rolls_back),
        ("negative_volume_delta_rolls_back", case_negative_volume_delta_rolls_back),
        ("success_returns_new_rib_name", case_success_returns_rib_name),
        ("segment_mode_passes_zero_reference_index", case_segment_mode_passes_zero_reference_index),
        ("volume_unavailable_succeeds_with_warning", case_volume_unavailable_success_with_warning),
    ]
    for name, fn in cases:
        run_case(name, fn)
    print(f"PASS regression_feat_rib ({len(cases)} cases)")


if __name__ == "__main__":
    main()