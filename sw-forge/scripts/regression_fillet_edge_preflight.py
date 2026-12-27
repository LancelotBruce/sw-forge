# -*- coding: utf-8 -*-
"""feat_fillet / feat_chamfer edges[] 写前预检与失败诊断回归（不连 SolidWorks）。

覆盖 2026-12-26 锥形玻璃壶_v1 的 T24 现场：
  - 两条射线重复命中同一条边：写前阻断 EDGE_SELECTION_INCOMPLETE，不创建特征、清选择集；
  - 一条射线命中、另一条漏选：写前阻断，错误带未新增边射线与最近候选；
  - 两条射线各命中一条不同边：正常一次生成一个特征；
  - 倒角共用同一套预检；
  - FeatureFillet3 返回空：错误带命中边信息、邻接面类型与疑似 torus 切向边提示，
    并回传特性数量前后值，清空选择集。

运行：
  python scripts/regression_fillet_edge_preflight.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py", "packages/feature/py", "scripts"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

import regression_fillet_ray_tolerance as base  # noqa: E402  (先装 sw_forge_runtime 假模块)
import ops_feature  # noqa: E402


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


class FakeSurface:
    def __init__(self, kind):
        self.IsPlane = kind == "plane"
        self.IsCylinder = kind == "cylinder"
        self.IsCone = kind == "cone"
        self.IsSphere = kind == "sphere"
        self.IsTorus = kind == "torus"


class FakeFace:
    def __init__(self, kind):
        self._surface = FakeSurface(kind)

    def GetSurface(self):
        return self._surface


class TangentEdge(base.FakeEdge):
    """与平面+圆环面（既有圆角面）相邻的切向边。"""

    def GetTwoAdjacentFaces2(self):
        return [FakeFace("plane"), FakeFace("torus")]


class ConsumingFeatureManager(base.FakeFeatureManager):
    """模拟 SW2025 实机：FeatureFillet3 成功后选择集被消费到只剩 1 个对象。"""

    def FeatureFillet3(self, *args):
        self.fillet_calls.append(args)
        self.doc.selections = self.doc.selections[:1]
        return object()

    def InsertFeatureChamfer(self, *args):
        self.chamfer_calls.append(args)
        self.doc.selections = self.doc.selections[:1]
        return object()


class FailingFeatureManager(base.FakeFeatureManager):
    def __init__(self, doc):
        super().__init__(doc)
        self.feature_count = 7

    def GetFeatureCount(self, *args):
        return self.feature_count

    def FeatureFillet3(self, *args):
        self.fillet_calls.append(args)
        return None

    def InsertFeatureChamfer(self, *args):
        self.chamfer_calls.append(args)
        return None


def fillet_args(doc, edges, radius=4.0):
    return {"doc": doc, "radius_mm": radius, "edges": edges}


def ray(origin):
    return {"origin_mm": origin, "direction_mm": [1.0, 0.0, 0.0]}


def test_duplicate_rays_block_before_fillet():
    doc = base.FakeDoc()
    exc = expect_raises(
        lambda: ops_feature.feat_fillet(fillet_args(doc, [ray([0, 0, 0]), ray([0, 0, 0])])),
        "EDGE_SELECTION_INCOMPLETE")
    expect(not doc.FeatureManager.fillet_calls,
           "重复命中应在 FeatureFillet3 前阻断，不能创建特征")
    expect(doc.selections == [], "阻断后应清空选择集")
    data = getattr(exc, "data", {})
    expect(data.get("edgePoints") == 2, "data.edgePoints 应为 2")
    expect(data.get("edgesSelected") == 1, "data.edgesSelected 应为 1")
    expect(data.get("raysWithoutNewEdge") == [2], "应指出射线2未新增边")
    expect(len(data.get("edgeSelections", [])) == 2, "应回传两条射线的选择明细")
    expect("射线2未新增边" in str(exc), "错误应说明射线2未新增边")
    expect("已阻断" in str(exc), "错误应明确已阻断且未创建特征")


def test_two_distinct_rays_succeed_in_one_feature():
    doc = base.FakeDoc()
    out = ops_feature.feat_fillet(fillet_args(doc, [ray([0, 0, 0]), ray([4, 0, 0])]))
    expect(out["edgesSelected"] == 2, "两条不同射线应选中两条边")
    expect(len(doc.FeatureManager.fillet_calls) == 1, "应只生成一个圆角特征")
    expect("warning" not in out, "一一对应时不应告警")


def test_post_feature_selection_consumption_keeps_precheck_count():
    """2026-12-26 圆盘提手座_v2：FeatureFillet3 后选择集变 1，回包仍应按写前 2 条边。"""
    doc = base.FakeDoc()
    doc.FeatureManager = ConsumingFeatureManager(doc)
    out = ops_feature.feat_fillet(fillet_args(doc, [ray([0, 0, 0]), ray([4, 0, 0])]))
    expect(len(doc.selections) == 1, "夹具应模拟特征创建后选择集被消费为 1")
    expect(out["edgesSelected"] == 2, "edgesSelected 应沿用写前预检的 2 条边")
    expect("warning" not in out, "选择集被消费不应误报漏选")
    expect(out["edgePoints"] == 2 and out["edgesPicked"] == 2, "射线点数/命中数应完整")

    doc2 = base.FakeDoc()
    doc2.FeatureManager = ConsumingFeatureManager(doc2)
    out2 = ops_feature.feat_chamfer({
        "doc": doc2, "width_mm": 2.0, "angle_deg": 45,
        "edges": [ray([0, 0, 0]), ray([4, 0, 0])],
    })
    expect(len(doc2.selections) == 1, "倒角夹具应模拟选择集被消费为 1")
    expect(out2["edgesSelected"] == 2 and "warning" not in out2,
           "倒角回包也应沿用写前预检的 2 条边且不误报")


def test_partial_miss_blocks_with_candidate_hint():
    doc = base.FakeDoc()
    exc = expect_raises(
        lambda: ops_feature.feat_fillet(fillet_args(doc, [ray([0, 0, 0]), ray([0, 30, 0])])),
        "EDGE_SELECTION_INCOMPLETE")
    expect(not doc.FeatureManager.fillet_calls, "漏选不应创建特征")
    data = getattr(exc, "data", {})
    expect(data.get("raysWithoutNewEdge") == [2], "应指出漏选的是射线2")
    expect("最近候选 edge#" in str(exc), "错误应带最近候选提示")


def test_chamfer_duplicate_rays_blocked():
    doc = base.FakeDoc()
    exc = expect_raises(
        lambda: ops_feature.feat_chamfer({
            "doc": doc, "width_mm": 2.0, "angle_deg": 45,
            "edges": [ray([0, 0, 0]), ray([0, 0, 0])],
        }),
        "EDGE_SELECTION_INCOMPLETE")
    expect(not doc.FeatureManager.chamfer_calls, "倒角重复命中不应调用 InsertFeatureChamfer")
    expect(doc.selections == [], "倒角阻断后应清空选择集")
    expect("未创建倒角特征" in str(exc), "错误应明确未创建倒角特征")


def test_fillet_failure_reports_tangent_edge_and_clears_selection():
    doc = base.FakeDoc()
    doc.all_edges = [TangentEdge(0.0, "tangent")]
    doc.FeatureManager = FailingFeatureManager(doc)
    exc = expect_raises(
        lambda: ops_feature.feat_fillet(fillet_args(doc, [ray([0, 0, 0])])),
        "FILLET_FAILED")
    expect(len(doc.FeatureManager.fillet_calls) == 1, "应尝试调用一次 FeatureFillet3")
    expect(doc.selections == [], "失败后应清空选择集")
    msg = str(exc)
    expect("torus" in msg and "切向边" in msg, "错误应提示 torus 切向边")
    expect("feat_pick" in msg, "错误应引导改用 feat_pick")
    data = getattr(exc, "data", {})
    expect(len(data.get("suspectedTangentEdges", [])) == 1, "data 应标出疑似切向边")
    expect(data.get("edgesSelected") == 1, "data 应保留选择集边数")
    expect(data.get("featureCountBefore") == 7 and data.get("featureCountAfter") == 7,
           "应回传失败前后特征数量，证明零残留")
    sel = data["edgeSelections"][0]["selected"][0]
    expect("plane" in sel.get("adjacentSurfaceTypes", [])
           and "torus" in sel.get("adjacentSurfaceTypes", []),
           "命中边应带邻面类型 plane+torus")


def test_chamfer_failure_diagnostics():
    doc = base.FakeDoc()
    doc.all_edges = [TangentEdge(0.0, "tangent")]
    doc.FeatureManager = FailingFeatureManager(doc)
    exc = expect_raises(
        lambda: ops_feature.feat_chamfer({
            "doc": doc, "width_mm": 2.0, "angle_deg": 45,
            "edges": [ray([0, 0, 0])],
        }),
        "CHAMFER_FAILED")
    expect(doc.selections == [], "倒角失败后应清空选择集")
    data = getattr(exc, "data", {})
    expect(len(data.get("suspectedTangentEdges", [])) == 1, "倒角失败也应带切向边提示")
    expect("feat_pick" in str(exc), "倒角失败错误应引导改用 feat_pick")


class FakeVertex:
    def __init__(self, pt_mm):
        self.pt_mm = [float(v) for v in pt_mm]

    def GetPoint(self):
        return [v * 0.001 for v in self.pt_mm]


class FakeCurve:
    def __init__(self, is_line=False, is_circle=False):
        self.IsLine = bool(is_line)
        self.IsCircle = bool(is_circle)


class SpanEdge(base.FakeEdge):
    """带真实端点/长度的直边（mm），可选邻接面类型，用于测命中边筛选。"""

    def __init__(self, start_mm, end_mm, label, adjacent=None, curve_type="line"):
        super().__init__(start_mm[0], label)
        self.start_mm = [float(v) for v in start_mm]
        self.end_mm = [float(v) for v in end_mm]
        self.adjacent = list(adjacent or [])
        self.curve_type = curve_type
        self._curve = FakeCurve(is_line=(curve_type == "line"),
                                is_circle=(curve_type == "circle"))

    def GetStartVertex(self):
        return FakeVertex(self.start_mm)

    def GetEndVertex(self):
        return FakeVertex(self.end_mm)

    def GetCurve(self):
        return self._curve

    def closest_mm(self, pt_mm):
        a, b = self.start_mm, self.end_mm
        ab = [b[i] - a[i] for i in range(3)]
        ap = [float(pt_mm[i]) - a[i] for i in range(3)]
        den = sum(v * v for v in ab) or 1.0
        t = max(0.0, min(1.0, sum(ap[i] * ab[i] for i in range(3)) / den))
        return [a[i] + t * ab[i] for i in range(3)]

    def GetTwoAdjacentFaces2(self):
        return [FakeFace(k) for k in self.adjacent]


def test_edge_expectation_length_blocks_mis_hit():
    """y=100 射线打偏到 65mm 长边：min/max_len_mm 应在圆角创建前阻断。"""
    doc = base.FakeDoc()
    doc.all_edges = [SpanEdge([0.0, -5.0, 0.0], [0.0, 60.0, 0.0], "long_intersection")]
    spec = ray([0, 0, 0])
    spec.update({"min_len_mm": 10.0, "max_len_mm": 12.0})
    exc = expect_raises(
        lambda: ops_feature.feat_fillet(fillet_args(doc, [spec])),
        "EDGE_SELECTION_UNEXPECTED")
    expect(not doc.FeatureManager.fillet_calls,
           "命中边长度不符应在 FeatureFillet3 前阻断")
    expect(doc.selections == [], "阻断后应清空选择集")
    data = getattr(exc, "data", {})
    fails = data.get("expectationFailures") or []
    expect(len(fails) == 1 and fails[0]["ray"] == 1, "应回传射线1不符合项")
    probs = "；".join(fails[0]["problems"])
    expect("65.00mm" in probs and "max_len_mm 12.00mm" in probs,
           "应指出命中边长 65 超出 max_len_mm=12，实际=%r" % probs)
    edge = fails[0]["edge"]
    expect(edge.get("curve_type") == "line", "命中边应带 curve_type=line")
    expect(edge.get("direction_mm") == [0.0, 1.0, 0.0],
           "命中边应带直边方向 [0,1,0]，实际=%r" % edge.get("direction_mm"))
    expect("未创建圆角特征" in str(exc), "错误应说明零改动")


def test_edge_expectation_length_pass_creates_fillet():
    doc = base.FakeDoc()
    doc.all_edges = [SpanEdge([0.0, -5.0, 0.0], [0.0, 60.0, 0.0], "long_target")]
    spec = ray([0, 0, 0])
    spec.update({"min_len_mm": 60.0, "max_len_mm": 70.0,
                 "expect_curve_type": "line"})
    out = ops_feature.feat_fillet(fillet_args(doc, [spec]))
    expect(out["edgesSelected"] == 1, "符合长度/类型的边应正常选中")
    expect(len(doc.FeatureManager.fillet_calls) == 1, "应符合筛选后创建圆角")


def test_edge_expectation_forbid_torus_and_wrong_curve_type():
    doc = base.FakeDoc()
    doc.all_edges = [SpanEdge([0.0, -5.0, 0.0], [0.0, 5.0, 0.0], "tangent",
                              adjacent=["plane", "torus"])]
    spec = ray([0, 0, 0])
    spec.update({"forbid_adjacent_surface_types": ["torus"]})
    exc = expect_raises(
        lambda: ops_feature.feat_fillet(fillet_args(doc, [spec])),
        "EDGE_SELECTION_UNEXPECTED")
    expect("torus" in str(exc), "错误应指出邻面含禁选类型 torus")
    expect(not doc.FeatureManager.fillet_calls, "禁选邻面应在建特征前阻断")

    doc2 = base.FakeDoc()
    doc2.all_edges = [SpanEdge([0.0, -5.0, 0.0], [0.0, 5.0, 0.0], "line_edge")]
    spec2 = ray([0, 0, 0])
    spec2.update({"expect_curve_type": "circle"})
    exc2 = expect_raises(
        lambda: ops_feature.feat_fillet(fillet_args(doc2, [spec2])),
        "EDGE_SELECTION_UNEXPECTED")
    expect("曲线类型 line" in str(exc2) and "circle" in str(exc2),
           "错误应指出实际 line 与期望 circle 不符")


def test_chamfer_edge_expectation_and_bad_filter():
    doc = base.FakeDoc()
    doc.all_edges = [SpanEdge([0.0, -5.0, 0.0], [0.0, 60.0, 0.0], "long")]
    spec = ray([0, 0, 0])
    spec.update({"max_len_mm": 12.0})
    expect_raises(
        lambda: ops_feature.feat_chamfer({
            "doc": doc, "width_mm": 2.0, "angle_deg": 45, "edges": [spec],
        }),
        "EDGE_SELECTION_UNEXPECTED")
    expect(not doc.FeatureManager.chamfer_calls, "倒角也应写前阻断")
    expect(doc.selections == [], "倒角阻断后应清空选择集")

    doc2 = base.FakeDoc()
    bad = ray([0, 0, 0])
    bad.update({"min_len_mm": 20.0, "max_len_mm": 10.0})
    expect_raises(
        lambda: ops_feature.feat_fillet(fillet_args(doc2, [bad])),
        "BAD_REQUEST")
    expect(not doc2.FeatureManager.fillet_calls, "非法筛选参数不应进入 FeatureFillet3")
    expect(doc2.selections == [], "参数错误后也应清空选择集")


def main():
    test_duplicate_rays_block_before_fillet()
    test_two_distinct_rays_succeed_in_one_feature()
    test_post_feature_selection_consumption_keeps_precheck_count()
    test_partial_miss_blocks_with_candidate_hint()
    test_chamfer_duplicate_rays_blocked()
    test_fillet_failure_reports_tangent_edge_and_clears_selection()
    test_chamfer_failure_diagnostics()
    test_edge_expectation_length_blocks_mis_hit()
    test_edge_expectation_length_pass_creates_fillet()
    test_edge_expectation_forbid_torus_and_wrong_curve_type()
    test_chamfer_edge_expectation_and_bad_filter()
    print("PASS regression_fillet_edge_preflight: 同边重复/漏选写前阻断 / 双射线成功 / "
          "torus 切向边诊断 / 前后特征数 / 倒角共用预检 / 长度与类型约束防误命中")


if __name__ == "__main__":
    main()