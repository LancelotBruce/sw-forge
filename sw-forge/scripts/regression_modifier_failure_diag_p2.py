# -*- coding: utf-8 -*-
"""2026-12-28 P2 修饰特征失败可解释离线回归（不连 SolidWorks）。

覆盖：
1. 多边 feat_fillet 失败：data.edgeFailures 逐射线给出命中边、命中面详情、是否已倒角/圆角、
   是否相贯线、单边重试建议；data.singleEdgeRetryPlan 给出每条射线单边 args；
2. 失败时若 SW 留下半成品特征：自动 rollback 并回读 residual，featureCountAfter 回到基线；
3. feat_chamfer 失败共用同一套诊断与回滚；
4. 写前筛选（expect_curve_type/forbid_adjacent_surface_types 等）仍先于特征 API 生效。
"""
from __future__ import annotations

import math
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEATURE = ROOT / "packages" / "feature" / "py"
CORE = ROOT / "packages" / "core" / "py"
for p in (str(CORE), str(FEATURE)):
    if p not in sys.path:
        sys.path.insert(0, p)

if "sw_forge_runtime" not in sys.modules:
    _rt = types.ModuleType("sw_forge_runtime")
    _rt._sw = lambda args: args.get("doc")
    _rt._target_doc = lambda sw, args: sw
    _rt._need = lambda args, key: args.get(key)
    _rt._abs_path = lambda p: p
    _rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = _rt

import ops_feature  # noqa: E402

MM = 0.001


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, substr):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        expect(substr in str(exc), "error %r missing %r" % (str(exc), substr))
        return exc
    raise AssertionError("expected exception containing %r" % substr)


class FFeat:
    def __init__(self, name, kind):
        self.Name = name
        self._kind = kind
        self._next = None

    def GetTypeName2(self):
        return self._kind

    def GetNextFeature(self):
        return self._next


class FSurface:
    def __init__(self, kind):
        self.IsPlane = kind == "plane"
        self.IsCylinder = kind == "cylinder"
        self.IsCone = kind == "cone"
        self.IsSphere = kind == "sphere"
        self.IsTorus = kind == "torus"


class FFace:
    def __init__(self, kind, feature):
        self._surface = FSurface(kind)
        self._feature = feature

    def GetSurface(self):
        return self._surface

    def GetFeature(self):
        return self._feature

    def GetBox(self):
        return [0.0, 0.0, 0.0, 0.02, 0.02, 0.02]


class FCurve:
    def __init__(self, kind):
        self.IsLine = kind == "line"
        self.IsCircle = kind == "circle"


class FEdge:
    def __init__(self, x_mm, label, faces, curve_kind="other"):
        self.x_mm = float(x_mm)
        self.label = label
        self._faces = faces
        self._curve = FCurve(curve_kind)

    def closest_mm(self, pt_mm):
        x = self.x_mm
        y = max(-5.0, min(5.0, float(pt_mm[1])))
        return [x, y, 0.0]

    def GetClosestPointOn(self, x_m, y_m, z_m):
        p = self.closest_mm([x_m / MM, y_m / MM, z_m / MM])
        return [p[0] * MM, p[1] * MM, p[2] * MM, 0.0]

    def GetStartVertex(self):
        return None

    def GetEndVertex(self):
        return None

    def GetCurveParams3(self):
        return None

    def GetCurve(self):
        return self._curve

    def GetTwoAdjacentFaces2(self):
        return list(self._faces)


class FSelectionManager:
    def __init__(self, doc):
        self.doc = doc

    def GetSelectedObjectCount2(self, mark):
        return len(self.doc.selections)

    def GetSelectedObjectType3(self, index, mark):
        return 1

    def GetSelectedObject6(self, index, mark):
        return self.doc.selections[index - 1]


class FExtension:
    def __init__(self, doc):
        self.doc = doc

    def SelectByRay(self, ox, oy, oz, dx, dy, dz, radius_m, type_wanted,
                    append, mark, option):
        origin = [ox / MM, oy / MM, oz / MM]
        radius = radius_m / MM
        if not append:
            self.doc.selections = []
        hits = []
        for edge in self.doc.all_edges:
            p = edge.closest_mm(origin)
            dist = math.sqrt(sum((p[i] - origin[i]) ** 2 for i in range(3)))
            if dist <= radius + 1e-6:
                hits.append(edge)
        for edge in hits:
            if edge not in self.doc.selections:
                self.doc.selections.append(edge)
        return bool(hits)


class FFakeFeatureManager:
    def __init__(self, doc):
        self.doc = doc
        self.fillet_calls = 0
        self.chamfer_calls = 0
        self.add_partial_fillet = True
        self.add_partial_chamfer = True

    def GetFeatureCount(self, *args):
        return len(self.doc.tree_features)

    def _append_partial(self, name, kind):
        f = FFeat(name, kind)
        self.doc.tree_features.append(f)
        self.doc.link_tree()

    def FeatureFillet3(self, *args):
        self.fillet_calls += 1
        if self.add_partial_fillet:
            self._append_partial("圆角-半成品1", "Fillet")
        return None

    def InsertFeatureChamfer(self, *args):
        self.chamfer_calls += 1
        if self.add_partial_chamfer:
            self._append_partial("倒角-半成品1", "Chamfer")
        return None


class FBody:
    def __init__(self, edges):
        self._edges = edges

    def GetEdges(self):
        return list(self._edges)


class FDoc:
    def __init__(self):
        self.fillet1 = FFeat("圆角1", "Fillet")
        self.chamfer1 = FFeat("倒角1", "Chamfer")
        self.base = FFeat("基体-拉伸1", "Extrusion")
        self.tree_features = [self.base, self.fillet1, self.chamfer1]
        self.link_tree()
        self.rollback_calls = []
        self.SelectionManager = FSelectionManager(self)
        self.Extension = FExtension(self)
        self.FeatureManager = FFakeFeatureManager(self)

    def link_tree(self):
        feats = self.tree_features
        for i, f in enumerate(feats):
            f._next = feats[i + 1] if i + 1 < len(feats) else None

    @property
    def FirstFeature(self):
        self.link_tree()
        return self.tree_features[0] if self.tree_features else None

    def GetBodies2(self, typ, visible):
        return [FBody(self.all_edges)]

    def ClearSelection2(self, flag):
        self.selections = []


def make_doc():
    doc = FDoc()
    plane_chamfer = FFace("plane", doc.chamfer1)
    torus_fillet = FFace("torus", doc.fillet1)
    plane_base = FFace("plane", doc.base)
    cyl_base = FFace("cylinder", doc.base)
    # 边1：邻接既有倒角平面 + 既有圆角环面，曲线为 other（相贯线）
    e1 = FEdge(0.0, "e1", [plane_chamfer, torus_fillet], curve_kind="other")
    # 边2：邻接普通平面/圆柱面，直线边
    e2 = FEdge(20.0, "e2", [plane_base, cyl_base], curve_kind="line")
    doc.all_edges = [e1, e2]
    doc.selections = []
    return doc


def patched_rollback(doc, names):
    doc.rollback_calls.append(list(names))
    # 模拟 SW rollback：把新增顶层特征从树里删掉
    before = {f.Name for f in doc.tree_features}
    removed = []
    for name in names:
        keep = []
        for f in doc.tree_features:
            if f.Name == name:
                removed.append(name)
            else:
                keep.append(f)
        doc.tree_features = keep
    doc.link_tree()
    expect(all(n in before for n in names), "rollback 只能删本次新增的特征: %r" % names)
    return removed


def run_failure(doc, op_name):
    saved = ops_feature.sw_com.rollback
    ops_feature.sw_com.rollback = lambda d, names: patched_rollback(d, names)
    try:
        if op_name == "fillet":
            return expect_raises(
                lambda: ops_feature.feat_fillet({
                    "doc": doc, "radius_mm": 2.0,
                    "edges": [
                        {"origin_mm": [0, 0, 0], "direction_mm": [1, 0, 0]},
                        {"origin_mm": [20, 0, 0], "direction_mm": [1, 0, 0]},
                    ],
                }), "FILLET_FAILED")
        return expect_raises(
            lambda: ops_feature.feat_chamfer({
                "doc": doc, "width_mm": 1.5, "angle_deg": 45,
                "edges": [
                    {"origin_mm": [0, 0, 0], "direction_mm": [1, 0, 0]},
                    {"origin_mm": [20, 0, 0], "direction_mm": [1, 0, 0]},
                ],
            }), "CHAMFER_FAILED")
    finally:
        ops_feature.sw_com.rollback = saved


def check_diagnostics(exc, op_name):
    data = getattr(exc, "data", {})
    failures = data.get("edgeFailures") or []
    expect(len(failures) == 2, "%s edgeFailures 应逐射线 2 条: %r" % (op_name, failures))
    f1, f2 = failures
    expect(f1["ray"] == 1 and f2["ray"] == 2, "edgeFailures 射线序号不对: %r" % failures)
    expect(len(f1["adjacentFaces"]) == 2, "射线1 应带 2 个命中面详情: %r" % f1)
    expect(f1["touchesExistingModifier"] is True
           and "fillet" in f1["adjacentModifierKinds"]
           and "chamfer" in f1["adjacentModifierKinds"],
           "射线1 应识别出邻接既有圆角+倒角面: %r" % f1)
    expect(any("倒角1" in str(x.get("features")) for x in f1["adjacentFaces"])
           and any("圆角1" in str(x.get("features")) for x in f1["adjacentFaces"]),
           "命中面应带父特征名: %r" % f1["adjacentFaces"])
    expect(f1["suspectedExistingFilletTangentEdge"] is True
           and f1["suspectedIntersectionCurve"] is True,
           "射线1 应标出切向圆角边与相贯线: %r" % f1)
    expect("相贯线" in f1["suggestion"] and "单边" in f1["suggestion"]
           and "已" in f1["suggestion"], "射线1 建议不完整: %r" % f1["suggestion"])
    expect(f2["touchesExistingModifier"] is False
           and f2["suspectedIntersectionCurve"] is False,
           "射线2 不应误标已修饰/相贯线: %r" % f2)
    expect("单边重试" in f2["suggestion"], "射线2 应建议单边重试: %r" % f2["suggestion"])
    plans = data.get("singleEdgeRetryPlan") or []
    expect(len(plans) == 2 and all(len(p["suggestedArgs"]["edges"]) == 1 for p in plans),
           "singleEdgeRetryPlan 应每条射线只含 1 条单边 args: %r" % plans)
    expect(plans[0]["suggestedArgs"]["edges"][0]["origin_mm"] == [0, 0, 0]
           and plans[1]["suggestedArgs"]["edges"][0]["origin_mm"] == [20, 0, 0],
           "单边重试 args 的 origin 对应错位: %r" % plans)
    msg = str(exc)
    expect("命中面=" in msg and "已修饰=" in msg and "相贯线=是" in msg
           and "单边" in msg and "feat_pick" in msg,
           "%s 错误文案缺少逐边诊断/单边建议/feat_pick: %s" % (op_name, msg))
    rb = data.get("partialFeatureRollback") or {}
    name = "圆角-半成品1" if op_name == "fillet" else "倒角-半成品1"
    expect(rb.get("newFeatures") == [name] and rb.get("removed") == [name]
           and rb.get("residual") == [],
           "%s 失败后应回滚半成品特征: %r" % (op_name, rb))
    expect(data.get("featureCountBefore") == 3 and data.get("featureCountAfter") == 3,
           "%s 回滚后特征数应回到 3: %r" % (op_name, data))
    expect("已回滚" in msg and name in msg, "%s 文案应说明已回滚半成品: %s" % (op_name, msg))


def test_fillet_failure_explain_and_rollback():
    doc = make_doc()
    exc = run_failure(doc, "fillet")
    expect(doc.FeatureManager.fillet_calls == 1, "应调用一次 FeatureFillet3")
    expect(doc.selections == [], "失败后应清空选择集")
    expect(doc.rollback_calls == [["圆角-半成品1"]], "应对半成品特征调用 rollback")
    check_diagnostics(exc, "fillet")


def test_chamfer_failure_explain_and_rollback():
    doc = make_doc()
    exc = run_failure(doc, "chamfer")
    expect(doc.FeatureManager.chamfer_calls == 1, "应调用一次 InsertFeatureChamfer")
    expect(doc.selections == [], "失败后应清空选择集")
    expect(doc.rollback_calls == [["倒角-半成品1"]], "应对半成品特征调用 rollback")
    check_diagnostics(exc, "chamfer")


def test_pre_filters_still_block_before_feature_api():
    doc = make_doc()
    doc.FeatureManager.add_partial_fillet = False
    exc = expect_raises(
        lambda: ops_feature.feat_fillet({
            "doc": doc, "radius_mm": 2.0,
            "edges": [{
                "origin_mm": [20, 0, 0], "direction_mm": [1, 0, 0],
                "expect_curve_type": "circle",
                "forbid_adjacent_surface_types": ["cylinder"],
            }],
        }),
        "EDGE_SELECTION_UNEXPECTED")
    expect(doc.FeatureManager.fillet_calls == 0, "写前筛选不符不应调用 FeatureFillet3")
    expect(doc.rollback_calls == [], "写前阻断不应触发失败回滚")
    data = getattr(exc, "data", {})
    expect(len(data.get("expectationFailures") or []) == 1,
           "仍应回传 expectationFailures: %r" % data)
    expect(doc.selections == [], "写前阻断后应清空选择集")


def main():
    tests = [
        test_fillet_failure_explain_and_rollback,
        test_chamfer_failure_explain_and_rollback,
        test_pre_filters_still_block_before_feature_api,
    ]
    passed = 0
    for fn in tests:
        try:
            fn()
            print("PASS", fn.__name__)
            passed += 1
        except Exception as exc:  # noqa: BLE001
            print("FAIL", fn.__name__, repr(exc))
    print("ALL PASS regression_modifier_failure_diag_p2 (%d)" % passed if passed == len(tests)
          else "FAILED %d/%d" % (passed, len(tests)))
    return 0 if passed == len(tests) else 1


if __name__ == "__main__":
    sys.exit(main())