# -*- coding: utf-8 -*-
"""feat_fillet / feat_chamfer 射线容差与命中/候选回执离线回归（不连 SolidWorks）。

覆盖 2026-12-26 圆盘提手座_v1 现场问题：
  - 顶层 radius_mm=16 是成品圆角半径，绝不能被当成选边射线容差；
  - 每条边默认容差 0.3mm（不继承圆角半径），可用 ray_radius_mm/tolerance_mm 覆盖；
  - 两条平行边相距 4mm：默认只抓内棱边；显式容差 5mm 才抓两条；
  - 回执返回每条射线的命中边 (hit_mm 兜底) 与最近候选边 (edgeIndex/originDistMm)；
  - 无效容差（0/负数/非数字）在进入 SW 前 BAD_REQUEST；
  - 全未命中时 NO_EDGE 错误附带最近候选提示。

替身全部来自 `scripts/forge_fakes.py`：射线命中口径（起点到边最近点距离 ≤ 容差）
和命中实体自身的边对象，都由统一层的 `Ext.SelectByRay` 提供，本脚本不再自搓
FakeDoc/FakeBody/FakeEdge/FakeSelMgr/FakeExt。

运行：
  python scripts/regression_fillet_ray_tolerance.py
"""
from __future__ import annotations

import types
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py", "packages/feature/py"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

# 离线跑：在 import ops_feature 之前装一个 sw_forge_runtime 别名，让 `_sw(args)`
# 直接返回 args["doc"]，不去连 COM（不去连才不会因为"SW 没开"而 SKIP 掉整条用例）。
if "sw_forge_runtime" not in sys.modules:
    _rt = types.ModuleType("sw_forge_runtime")
    _rt._sw = lambda args: args.get("doc")
    _rt._target_doc = lambda sw, args: sw
    _rt._need = lambda args, key: args.get(key)
    _rt._abs_path = lambda p: p
    _rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = _rt

import forge_fakes as fakes  # noqa: E402  统一替身层（scripts/ 已在 sys.path[0]）
import ops_feature  # noqa: E402

MM = 0.001
expect = fakes.expect


def expect_raises(fn, substr):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        expect(substr in str(exc), "error %r missing %r" % (str(exc), substr))
        return exc
    raise AssertionError("expected exception containing %r" % substr)


def make_doc():
    """两条平行边都沿 +x：inner 在 y=0、outer 在 y=4，z 都是 0，各长 10mm。

    射线取起点 (0,0,0) 沿 +x——于是"垂距" inner=0、outer=4mm：默认 0.3mm 只
    抓 inner，显式 5mm 抓两条，与 2026-12-26 圆盘提手座_v1 的现场结论一致
    （两条平行棱边相距 4mm，默认容差只抓内棱）。
    邻面故意留空（`adjacent_faces=[]`）：本回归只考射线容差与候选回执，不考邻面
    诊断；留空也顺手证明"没有邻面时读不到、不阻断选边"。
    """
    inner = fakes.Edge(index=0, label="inner", length_mm=10.0,
                       start_mm=(0.0, 0.0, 0.0), end_mm=(10.0, 0.0, 0.0),
                       adjacent_faces=[])
    outer = fakes.Edge(index=1, label="outer", length_mm=10.0,
                       start_mm=(0.0, 4.0, 0.0), end_mm=(10.0, 4.0, 0.0),
                       adjacent_faces=[])
    body = fakes.Body(edges=[inner, outer], is_solid=True,
                      box_mm=(-6.0, -6.0, -1.0, 16.0, 10.0, 1.0))
    return fakes.Doc(kind="part", title="ray-tol", bodies=[body],
                     box_mm=(-6.0, -6.0, -1.0, 16.0, 10.0, 1.0))


def ray_receipt(doc, index=0):
    receipts = doc.Extension.ray_receipts
    expect(len(receipts) > index, "应记录第 %d 条射线回执，实际 %d 条" % (index + 1, len(receipts)))
    return receipts[index]


def base_args(doc, **extra):
    args = {
        "doc": doc,
        "radius_mm": 16.0,
        "edges": [{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0]}],
    }
    args.update(extra)
    return args


def test_default_does_not_inherit_fillet_radius():
    doc = make_doc()
    out = ops_feature.feat_fillet(base_args(doc))
    expect(out["ok"] is True, "fillet should succeed")
    expect(out["radius_mm"] == 16.0, "成品圆角半径仍应是 16")
    expect(out["edgesSelected"] == 1, "默认容差 0.3mm 只应命中内棱边，实际 %r" % out.get("edgesSelected"))
    receipt = ray_receipt(doc)
    expect(abs(receipt["radius_mm"] - 0.3) < 1e-9,
           "射线默认容差应为 0.3mm，实际 %r" % receipt["radius_mm"])
    expect(receipt["hits"] == ["inner"], "默认只应抓 inner，实际 %r" % receipt["hits"])
    sel = out["edgeSelections"][0]
    expect(sel["rayRadiusMm"] == 0.3, "edgeSelections.rayRadiusMm 应为 0.3")
    expect(sel["selectedCount"] == 1, "selectedCount 应为 1")
    expect(sel["selected"][0].get("hit_mm") is not None, "端点读不到时应回填 hit_mm 兜底")
    cands = sel["candidates"]
    expect(len(cands) == 2, "应返回两条候选边")
    expect(cands[0]["edgeIndex"] == 0 and cands[0]["withinRay"] is True, "最近候选应是 inner 且在容差内")
    expect(cands[1]["edgeIndex"] == 1 and cands[1]["withinRay"] is False, "outer 距起点 4mm 应标 withinRay=false")
    expect(cands[1]["originDistMm"] == 4.0, "outer 距起点应约 4mm，实际 %r" % cands[1]["originDistMm"])
    calls = doc.calls.of("FeatureFillet3")
    expect(len(calls) == 1, "应调用一次 FeatureFillet3")
    expect(abs(calls[0][1] - 16.0 * MM) < 1e-9, "FeatureFillet3 半径参数应为 16mm")


def test_explicit_edge_tolerance_can_select_both():
    doc = make_doc()
    out = ops_feature.feat_fillet(base_args(doc, edges=[{
        "origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0],
        "ray_radius_mm": 5.0,
    }]))
    expect(out["edgesSelected"] == 2, "显式 5mm 容差应命中两条边，实际 %r" % out.get("edgesSelected"))
    expect(out["edgeSelections"][0]["rayRadiusMm"] == 5.0, "应回显 5mm 容差")
    expect(ray_receipt(doc)["hits"] == ["inner", "outer"], "应命中 inner+outer")
    expect("多于射线点数" in out.get("warning", ""), "1 条射线选中 2 条边应告警容差可能过大")


def test_legacy_edge_radius_and_top_ray_alias():
    doc = make_doc()
    out = ops_feature.feat_fillet(base_args(doc, edges=[{
        "origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0],
        "radius_mm": 5.0,
    }]))
    expect(out["edgeSelections"][0]["rayRadiusMm"] == 5.0, "edges[].radius_mm 旧字段按射线容差解释")
    expect(out["edgesSelected"] == 2, "旧字段 5mm 应命中两条")

    doc2 = make_doc()
    out2 = ops_feature.feat_fillet(base_args(doc2, ray_radius_mm=5.0))
    expect(out2["edgeSelections"][0]["rayRadiusMm"] == 5.0, "顶层显式 ray_radius_mm 应生效")
    expect(out2["edgesSelected"] == 2, "顶层 ray_radius_mm=5 应命中两条")

    doc3 = make_doc()
    out3 = ops_feature.feat_fillet(base_args(doc3,
        edges=[{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0], "ray_radius_mm": 0.2}]))
    expect(out3["edgeSelections"][0]["rayRadiusMm"] == 0.2, "逐条 ray_radius_mm 应优先于顶层")
    expect(out3["edgesSelected"] == 1, "逐条 0.2mm 只应命中 inner")


def test_invalid_tolerance_rejected_before_com():
    for bad in (0, -1, "abc"):
        doc = make_doc()
        expect_raises(
            lambda bad=bad, doc=doc: ops_feature.feat_fillet(base_args(doc, edges=[{
                "origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0],
                "ray_radius_mm": bad,
            }])),
            "BAD_REQUEST")
        expect(not doc.Extension.ray_receipts, "无效容差不应进入 SelectByRay")


def test_no_hit_includes_nearby_candidate_hint():
    doc = make_doc()
    expect_raises(
        lambda: ops_feature.feat_fillet(base_args(doc, edges=[{
            "origin_mm": [0.0, 30.0, 0.0], "direction_mm": [1.0, 0.0, 0.0],
        }])),
        "最近候选 edge#")
    expect(doc.calls.count("FeatureFillet3") == 0, "未命中不应调用 FeatureFillet3")


def test_chamfer_ray_tolerance_and_selection_receipt():
    doc = make_doc()
    out = ops_feature.feat_chamfer({
        "doc": doc,
        "width_mm": 2.0,
        "angle_deg": 45,
        "edges": [{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0]}],
    })
    expect(out["edgeSelections"][0]["rayRadiusMm"] == 0.3, "倒角默认射线容差应 0.3mm")
    expect(out["edgesSelected"] == 1, "倒角默认只命中 inner")
    expect(ray_receipt(doc)["hits"] == ["inner"], "倒角应只抓 inner")


def test_pick_top_face_tolerance_not_reused_as_ray_tolerance():
    doc = make_doc()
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

    doc2 = make_doc()
    out2 = ops_feature.feat_pick({
        "doc": doc2,
        "radius_mm": 5.0,
        "edges": [{"origin_mm": [0.0, 0.0, 0.0], "direction_mm": [1.0, 0.0, 0.0]}],
    })
    expect(out2["edgeSelections"][0]["rayRadiusMm"] == 5.0, "pick 旧字段 radius_mm 仍按射线容差解释")


def test_ray_hit_registers_body_own_edge_object():
    """统一层这条口径单独立一条：命中的必须是实体自身的边对象，不是现造的替身。"""
    doc = make_doc()
    body = doc.bodies[0]
    hit = doc.Extension.SelectByRay(0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.3 * MM, 1, False, 0, 0)
    expect(hit is True, "0.3mm 容差应命中 inner")
    picked = doc.SelectedObjects if hasattr(doc, "SelectedObjects") else doc.selected_objects
    expect(len(picked) == 1 and picked[0] is body.edges[0],
           "命中的应是 body.edges[0] 本体，实际 %r" % picked)
    expect(doc.SelectionManager.GetSelectedObjectType3(1, -1) == 1, "选中类型应是 1=边")
    # 同一条射线上另一条边（相距 4mm）不该被 0.3mm 容差抓到
    expect(ray_receipt(doc)["hits"] == ["inner"], "容差 0.3mm 只应命中 inner")


def test_circle_edge_is_skipped_loudly():
    """圆边没有直线最近点口径：跳过并记进回执，而不是静默当命中或当未命中。"""
    circle = fakes.Edge(index=0, label="circle", is_circle=True, diameter_mm=20.0)
    body = fakes.Body(edges=[circle], is_solid=True, box_mm=(-10, -10, 0, 10, 10, 0))
    doc = fakes.Doc(kind="part", title="circle", bodies=[body])
    hit = doc.Extension.SelectByRay(0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 5.0 * MM, 1, False, 0, 0)
    expect(hit is False, "圆边未登记最近点口径，不应算命中")
    receipt = ray_receipt(doc)
    expect(receipt["skipped"] == ["circle"], "圆边应被记进 skipped，实际 %r" % receipt["skipped"])


def main():
    test_default_does_not_inherit_fillet_radius()
    test_explicit_edge_tolerance_can_select_both()
    test_legacy_edge_radius_and_top_ray_alias()
    test_invalid_tolerance_rejected_before_com()
    test_no_hit_includes_nearby_candidate_hint()
    test_chamfer_ray_tolerance_and_selection_receipt()
    test_pick_top_face_tolerance_not_reused_as_ray_tolerance()
    test_ray_hit_registers_body_own_edge_object()
    test_circle_edge_is_skipped_loudly()
    print("PASS regression_fillet_ray_tolerance: 默认容差0.3不继承圆角半径 / 逐条与顶层覆盖 / "
          "候选回执 / 倒角 / 命中实体自身边对象 / 圆边跳过记回执")


if __name__ == "__main__":
    main()
