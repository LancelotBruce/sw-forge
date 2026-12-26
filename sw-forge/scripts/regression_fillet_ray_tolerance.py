# -*- coding: utf-8 -*-
"""feat_fillet / feat_chamfer 射线容差与命中/候选回执离线回归（不连 SolidWorks）。

覆盖 2026-12-26 圆盘提手座_v1 现场问题：
  - 顶层 radius_mm=16 是成品圆角半径，绝不能被当成选边射线容差；
  - 每条边默认容差 0.3mm（不继承圆角半径），可用 ray_radius_mm/tolerance_mm 覆盖；
  - 两条平行边相距 4mm：默认只抓内棱边；显式容差 5mm 才抓两条；
  - 回执返回每条射线的命中边 (hit_mm 兜底) 与最近候选边 (edgeIndex/originDistMm)；
  - 无效容差（0/负数/非数字）在进入 SW 前 BAD_REQUEST；
  - 全未命中时 NO_EDGE 错误附带最近候选提示。

运行：
  python scripts/regression_fillet_ray_tolerance.py
"""
from __future__ import annotations

import math
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py", "packages/feature/py"):
    p = str(ROOT / rel)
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


class FakeEdge:
    """x 固定、y∈[-5,5]、z=0 的直线边；故意不提供端点顶点以覆盖 hit_mm 兜底。"""

    def __init__(self, x_mm, label):
        self.x_mm = float(x_mm)
        self.label = label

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


class FakeBody:
    def __init__(self, edges):
        self.edges = edges

    def GetEdges(self):
        return list(self.edges)


class FakeSelectionManager:
    def __init__(self, doc):
        self.doc = doc

    def GetSelectedObjectCount2(self, mark):
        return len(self.doc.selections)

    def GetSelectedObjectType3(self, index, mark):
        return 1

    def GetSelectedObject6(self, index, mark):
        return self.doc.selections[index - 1]


class FakeExtension:
    def __init__(self, doc):
        self.doc = doc

    def SelectByRay(self, ox, oy, oz, dx, dy, dz, radius_m, type_wanted,
                    append, mark, option):
        origin_mm = [ox / MM, oy / MM, oz / MM]
        radius_mm = radius_m / MM
        if not append:
            self.doc.selections = []
        hits = []
        for edge in self.doc.all_edges:
            p = edge.closest_mm(origin_mm)
            dist = math.sqrt(sum((p[i] - origin_mm[i]) ** 2 for i in range(3)))
            if dist <= radius_mm + 1e-6:
                hits.append(edge)
        for edge in hits:
            if edge not in self.doc.selections:
                self.doc.selections.append(edge)
        self.doc.ray_calls.append({
            "origin_mm": origin_mm, "radius_mm": radius_mm,
            "hits": [e.label for e in hits], "append": append,
        })
        return bool(hits)


class FakeFeatureManager:
    def __init__(self, doc):
        self.doc = doc
        self.fillet_calls = []
        self.chamfer_calls = []

    def FeatureFillet3(self, *args):
        self.fillet_calls.append(args)
        return object()

    def InsertFeatureChamfer(self, *args):
        self.chamfer_calls.append(args)
        return object()


class FakeDoc:
    def __init__(self):
        self.all_edges = [FakeEdge(0.0, "inner"), FakeEdge(4.0, "outer")]
        self.selections = []
        self.ray_calls = []
        self.SelectionManager = FakeSelectionManager(self)
        self.Extension = FakeExtension(self)
        self.FeatureManager = FakeFeatureManager(self)

    def GetBodies2(self, btype, visible):
        return [FakeBody(self.all_edges)]

    def ClearSelection2(self, flag):
        self.selections = []


def base_args(doc, **extra):
    args = {
        "doc": doc,
        "radius_mm": 16.0,
        "edges": [{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0]}],
    }
    args.update(extra)
    return args


def test_default_does_not_inherit_fillet_radius():
    doc = FakeDoc()
    out = ops_feature.feat_fillet(base_args(doc))
    expect(out["ok"] is True, "fillet should succeed")
    expect(out["radius_mm"] == 16.0, "成品圆角半径仍应是 16")
    expect(out["edgesSelected"] == 1, "默认容差 0.3mm 只应命中内棱边，实际 %r" % out.get("edgesSelected"))
    expect(doc.ray_calls[0]["radius_mm"] == 0.3, "射线默认容差应为 0.3mm，实际 %r" % doc.ray_calls[0]["radius_mm"])
    expect(doc.ray_calls[0]["hits"] == ["inner"], "默认只应抓 inner，实际 %r" % doc.ray_calls[0]["hits"])
    sel = out["edgeSelections"][0]
    expect(sel["rayRadiusMm"] == 0.3, "edgeSelections.rayRadiusMm 应为 0.3")
    expect(sel["selectedCount"] == 1, "selectedCount 应为 1")
    expect(sel["selected"][0].get("hit_mm") is not None, "端点读不到时应回填 hit_mm 兜底")
    cands = sel["candidates"]
    expect(len(cands) == 2, "应返回两条候选边")
    expect(cands[0]["edgeIndex"] == 0 and cands[0]["withinRay"] is True, "最近候选应是 inner 且在容差内")
    expect(cands[1]["edgeIndex"] == 1 and cands[1]["withinRay"] is False, "outer 距起点 4mm 应标 withinRay=false")
    expect(cands[1]["originDistMm"] == 4.0, "outer 距起点应约 4mm，实际 %r" % cands[1]["originDistMm"])
    expect(len(doc.FeatureManager.fillet_calls) == 1, "应调用一次 FeatureFillet3")
    expect(abs(doc.FeatureManager.fillet_calls[0][1] - 16.0 * MM) < 1e-9, "FeatureFillet3 半径参数应为 16mm")


def test_explicit_edge_tolerance_can_select_both():
    doc = FakeDoc()
    out = ops_feature.feat_fillet(base_args(doc, edges=[{
        "origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0],
        "ray_radius_mm": 5.0,
    }]))
    expect(out["edgesSelected"] == 2, "显式 5mm 容差应命中两条边，实际 %r" % out.get("edgesSelected"))
    expect(out["edgeSelections"][0]["rayRadiusMm"] == 5.0, "应回显 5mm 容差")
    expect(doc.ray_calls[0]["hits"] == ["inner", "outer"], "应命中 inner+outer")
    expect("多于射线点数" in out.get("warning", ""), "1 条射线选中 2 条边应告警容差可能过大")


def test_legacy_edge_radius_and_top_ray_alias():
    doc = FakeDoc()
    out = ops_feature.feat_fillet(base_args(doc, edges=[{
        "origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0],
        "radius_mm": 5.0,
    }]))
    expect(out["edgeSelections"][0]["rayRadiusMm"] == 5.0, "edges[].radius_mm 旧字段按射线容差解释")
    expect(out["edgesSelected"] == 2, "旧字段 5mm 应命中两条")

    doc2 = FakeDoc()
    out2 = ops_feature.feat_fillet(base_args(doc2, ray_radius_mm=5.0))
    expect(out2["edgeSelections"][0]["rayRadiusMm"] == 5.0, "顶层显式 ray_radius_mm 应生效")
    expect(out2["edgesSelected"] == 2, "顶层 ray_radius_mm=5 应命中两条")

    doc3 = FakeDoc()
    out3 = ops_feature.feat_fillet(base_args(doc3,
        edges=[{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0], "ray_radius_mm": 0.2}]))
    expect(out3["edgeSelections"][0]["rayRadiusMm"] == 0.2, "逐条 ray_radius_mm 应优先于顶层")
    expect(out3["edgesSelected"] == 1, "逐条 0.2mm 只应命中 inner")


def test_invalid_tolerance_rejected_before_com():
    for bad in (0, -1, "abc"):
        doc = FakeDoc()
        expect_raises(
            lambda bad=bad, doc=doc: ops_feature.feat_fillet(base_args(doc, edges=[{
                "origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0],
                "ray_radius_mm": bad,
            }])),
            "BAD_REQUEST")
        expect(not doc.ray_calls, "无效容差不应进入 SelectByRay")


def test_no_hit_includes_nearby_candidate_hint():
    doc = FakeDoc()
    expect_raises(
        lambda: ops_feature.feat_fillet(base_args(doc, edges=[{
            "origin_mm": [0.0, 30.0, 0.0], "direction_mm": [1.0, 0.0, 0.0],
        }])),
        "最近候选 edge#")
    expect(not doc.FeatureManager.fillet_calls, "未命中不应调用 FeatureFillet3")


def test_chamfer_ray_tolerance_and_selection_receipt():
    doc = FakeDoc()
    out = ops_feature.feat_chamfer({
        "doc": doc,
        "width_mm": 2.0,
        "angle_deg": 45,
        "edges": [{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0]}],
    })
    expect(out["edgeSelections"][0]["rayRadiusMm"] == 0.3, "倒角默认射线容差应 0.3mm")
    expect(out["edgesSelected"] == 1, "倒角默认只命中 inner")
    expect(doc.ray_calls[0]["hits"] == ["inner"], "倒角应只抓 inner")


def test_pick_top_face_tolerance_not_reused_as_ray_tolerance():
    doc = FakeDoc()
    out = ops_feature.feat_pick({
        "doc": doc,
        "edges": [{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0]}],
        # feat_pick 顶层 tolerance_mm 是选面容差；不能被当成射线容差吃进 SelectByRay。
        "tolerance_mm": 5.0,
    })
    expect(out["edgeSelections"][0]["rayRadiusMm"] == 0.5,
           "pick 多边默认 0.5mm，顶层 tolerance_mm 不应改写射线容差，实际 %r"
           % out["edgeSelections"][0]["rayRadiusMm"])
    expect(out["selected"] == 1, "默认 0.5mm 只应选中 inner")

    doc2 = FakeDoc()
    out2 = ops_feature.feat_pick({
        "doc": doc2,
        "radius_mm": 5.0,
        "edges": [{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0]}],
    })
    expect(out2["edgeSelections"][0]["rayRadiusMm"] == 5.0, "pick 旧字段 radius_mm 仍按射线容差解释")


def main():
    test_default_does_not_inherit_fillet_radius()
    test_explicit_edge_tolerance_can_select_both()
    test_legacy_edge_radius_and_top_ray_alias()
    test_invalid_tolerance_rejected_before_com()
    test_no_hit_includes_nearby_candidate_hint()
    test_chamfer_ray_tolerance_and_selection_receipt()
    test_pick_top_face_tolerance_not_reused_as_ray_tolerance()
    print("PASS regression_fillet_ray_tolerance: 默认容差0.3不继承圆角半径 / 逐条与顶层覆盖 / 候选回执 / 倒角")


if __name__ == "__main__":
    main()