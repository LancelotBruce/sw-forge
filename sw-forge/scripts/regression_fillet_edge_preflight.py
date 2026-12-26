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


def main():
    test_duplicate_rays_block_before_fillet()
    test_two_distinct_rays_succeed_in_one_feature()
    test_post_feature_selection_consumption_keeps_precheck_count()
    test_partial_miss_blocks_with_candidate_hint()
    test_chamfer_duplicate_rays_blocked()
    test_fillet_failure_reports_tangent_edge_and_clears_selection()
    test_chamfer_failure_diagnostics()
    print("PASS regression_fillet_edge_preflight: 同边重复/漏选写前阻断 / 双射线成功 / "
          "torus 切向边诊断 / 前后特征数 / 倒角共用预检")


if __name__ == "__main__":
    main()