# -*- coding: utf-8 -*-
"""边中点 / 按边索引或持久引用选边 / 射线方向提示 / 拓扑自检时间预算回归（不连 SW）。

覆盖 2026-12-29 五角星框_v2 倒角实测暴露的选边与诊断问题：
  - list_edges 圆弧 mid_mm 必须落在弧上（Evaluate2），不是弦中点；
  - feat_fillet / feat_chamfer 支持 edge_indices / edges[].edge_index 选边；
  - 支持 list_edges(include_persist_ref=true) 返回的 persistent_ref 选边；
  - 射线方向口径回显与异常方向提示；
  - geometry_diag 超时间预算返回 partial（保留实际 face_count / 已扫面数 / 进度），
    不写缓存（verify partial 比对见 regression_verify_surface.py）。

运行：
  python scripts\\regression_edge_mid_and_select.py
"""
from __future__ import annotations

import math
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py", "packages/feature/py", "scripts"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

import regression_fillet_ray_tolerance as base  # noqa: E402
import regression_fillet_edge_preflight as fp  # noqa: E402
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


class SelectableEdge(fp.SpanEdge):
    """带 Select4/Select2 的直边；选择集写入 doc.selections。"""

    def __init__(self, start_mm, end_mm, label, doc, adjacent=None, curve_type="line"):
        super().__init__(start_mm, end_mm, label, adjacent=adjacent, curve_type=curve_type)
        self.doc = doc
        self.select_calls = 0

    def Select4(self, append, null_dispatch):
        self.select_calls += 1
        if not append:
            self.doc.selections = []
        if self not in self.doc.selections:
            self.doc.selections.append(self)
        return True

    def Select2(self, append, mark):
        return self.Select4(append, None)


class PersistExtension(base.FakeExtension):
    """在 FakeExtension 上模拟 GetPersistReference3 / GetObjectByPersistReference3。"""

    def __init__(self, doc):
        super().__init__(doc)
        self.by_bytes = {}

    def GetPersistReference3(self, edge):
        for raw, obj in self.by_bytes.items():
            if obj is edge:
                # 模拟 COM Byte 数组（可迭代的 int 列表）
                return list(raw)
        raw = bytes([0x50, 0x52, len(self.by_bytes) & 0xFF])
        self.by_bytes[raw] = edge
        return list(raw)

    def GetObjectByPersistReference3(self, raw, err):
        try:
            key = bytes(int(v) & 0xFF for v in list(raw))
        except Exception:  # noqa: BLE001
            key = bytes(raw or b"")
        return self.by_bytes.get(key)


class PersistDoc(base.FakeDoc):
    def __init__(self):
        super().__init__()
        self.Extension = PersistExtension(self)
        self.all_edges = [
            SelectableEdge([0.0, -5.0, 0.0], [0.0, 5.0, 0.0], "inner", self),
            SelectableEdge([4.0, -5.0, 0.0], [4.0, 5.0, 0.0], "outer", self),
        ]


def test_list_edges_arc_mid_on_curve():
    class CPD:
        UMinValue = 0.0
        UMaxValue = math.pi

    class ArcCurve:
        IsLine = False
        IsCircle = True

        def __init__(self):
            self.radius = 2.0
            self.CircleParams = [0.0, 0.0, 0.0, 0.0, 0.0, 1.0, self.radius * 0.001]

        def GetLength(self, lo, hi):
            return self.radius * (hi - lo) * 0.001

        def Evaluate2(self, u, deriv):
            # 半圆 from angle 0 to pi；u=pi/2 的弧上点是 (0, r, 0) mm
            return [self.radius * math.cos(u) * 0.001,
                    self.radius * math.sin(u) * 0.001,
                    0.0, 0.0, 0.0, 0.0]

    class ArcEdge(fp.SpanEdge):
        def __init__(self):
            super().__init__([2.0, 0.0, 0.0], [-2.0, 0.0, 0.0], "arc",
                             curve_type="circle")
            self._curve = ArcCurve()

        def GetCurveParams3(self):
            return CPD()

        def GetCurve(self):
            return self._curve

    class BadLineCurve:
        IsLine = True
        IsCircle = False

        def GetLength(self, lo, hi):
            return 0.002

        def Evaluate2(self, u, deriv):
            # 模拟 SW2025 直线 Evaluate2 参数口径不一致：点跑出线段外
            return [0.0, 0.0, 0.01]

    class LineEdge(fp.SpanEdge):
        def __init__(self):
            super().__init__([0.0, 0.0, 0.0], [0.0, 0.0, 2.0], "line",
                             curve_type="line")
            self._curve = BadLineCurve()

        def GetCurveParams3(self):
            return CPD()

        def GetCurve(self):
            return self._curve

    doc = base.FakeDoc()
    arc = ArcEdge()
    line = LineEdge()
    doc.all_edges = [arc, line]
    out = ops_feature.list_edges({"doc": doc})
    expect(out["edgeCount"] == 2, "应有 2 条边")
    e = out["edges"][0]
    expect(e.get("curve_type") == "circle", "曲线类型应为 circle")
    mid = e.get("mid_mm")
    expect(mid is not None, "圆弧应返回 mid_mm")
    expect(abs(mid[0]) < 1e-3 and abs(mid[1] - 2.0) < 1e-3,
           "圆弧 mid_mm 应在弧上 (0,2,0)，实际=%r（弦中点在 y=0）" % (mid,))
    expect(e.get("radius_mm") == 2.0 and e.get("center_mm") == [0.0, 0.0, 0.0],
           "圆弧半径/圆心应保留")
    le = out["edges"][1]
    expect(le.get("mid_mm") == [0.0, 0.0, 1.0],
           "直线 mid_mm 必须退回端点平均 (0,0,1)，不能采用跑偏的 Evaluate2，实际=%r" % (le.get("mid_mm"),))


def test_index_selection_fillet_and_chamfer():
    doc = PersistDoc()
    out = ops_feature.feat_fillet({
        "doc": doc, "radius_mm": 0.5, "edge_indices": [0, 1],
    })
    expect(out["edgesSelected"] == 2, "edge_indices 应选中 2 条边")
    expect(len(doc.FeatureManager.fillet_calls) == 1, "只应建一个圆角特征")
    expect(not doc.ray_calls, "按索引选边不应调用 SelectByRay")
    expect(out["edgeSelections"][0]["mode"] == "index"
           and out["edgeSelections"][1]["edgeIndex"] == 1, "回执应标 index 模式与全局索引")
    expect(out["edgeSelections"][0]["selected"][0].get("mid_mm") == [0.0, 0.0, 0.0],
           "索引选边应回真实直边中点")

    doc2 = PersistDoc()
    out2 = ops_feature.feat_chamfer({
        "doc": doc2, "width_mm": 0.5, "angle_deg": 45,
        "edges": [{"edge_index": 1}],
    })
    expect(out2["edgesSelected"] == 1, "edges[].edge_index 应选中 1 条边")
    expect(out2["edgeSelections"][0]["edgeIndex"] == 1, "应回选中的全局边索引 1")
    expect(len(doc2.FeatureManager.chamfer_calls) == 1, "倒角应创建一次")

    doc3 = PersistDoc()
    exc = expect_raises(
        lambda: ops_feature.feat_fillet({"doc": doc3, "radius_mm": 0.5,
                                         "edge_indices": [0, 0]}),
        "EDGE_SELECTION_INCOMPLETE")
    expect(not doc3.FeatureManager.fillet_calls, "重复索引应在建特征前阻断")
    expect(doc3.selections == [], "阻断后应清空选择集")
    expect("边索引" in str(exc), "阻断错误应说明边索引项")

    doc4 = PersistDoc()
    expect_raises(lambda: ops_feature.feat_fillet(
        {"doc": doc4, "radius_mm": 0.5, "edge_indices": [99]}),
        "EDGE_INDEX_OUT_OF_RANGE")


def test_persistent_ref_roundtrip():
    doc = PersistDoc()
    listed = ops_feature.list_edges({"doc": doc, "include_persist_ref": True})
    expect(all(e.get("persist_ref") for e in listed["edges"]),
           "include_persist_ref 应给每条边返回 persist_ref")
    ref = listed["edges"][1]["persist_ref"]
    out = ops_feature.feat_fillet({
        "doc": doc, "radius_mm": 0.5,
        "edges": [{"persistent_ref": ref}],
    })
    expect(out["edgesSelected"] == 1, "持久引用应选中 1 条边")
    expect(out["edgeSelections"][0]["mode"] == "persist", "回执应标 persist 模式")
    expect(out["edgeSelections"][0].get("persistentRefSha256"), "应回持久引用摘要")
    expect(len(doc.FeatureManager.fillet_calls) == 1, "持久引用选边应创建圆角")

    doc2 = PersistDoc()
    expect_raises(lambda: ops_feature.feat_fillet({
        "doc": doc2, "radius_mm": 0.5,
        "edges": [{"persistent_ref": "not-a-valid-ref"}],
    }), "NO_EDGE")


def test_ray_direction_hint_and_convention():
    # 有效命中：沿射线距离 2.0mm > ray_radius_mm 是正常情况（垂距才看 ray_radius），
    # 2026-12-29 实测正常射线被旧逻辑误报反向后改回不提示。
    valid = {"mode": "ray", "rayRadiusMm": 0.05,
             "selected": [{"originDistMm": 2.0, "mid_mm": [0, 0, 0]}],
             "candidates": []}
    hint = ops_feature._ray_direction_hint(valid)
    expect(hint is None, "有效命中不应给方向提示（沿射线距离≠射线容差），实际=%r" % hint)
    # 容差内最近候选是另一条边、射线却命中别的边：仍应提示可能反向/穿过相邻边。
    wrong = {"mode": "ray", "rayRadiusMm": 0.05,
             "selected": [{"originDistMm": 2.0, "edgeIndex": 9}],
             "candidates": [{"withinRay": True, "edgeIndex": 3}]}
    hint_wrong = ops_feature._ray_direction_hint(wrong)
    expect(hint_wrong and ("方向" in hint_wrong or "取反" in hint_wrong),
           "命中别边应提示核对方向/取反，实际=%r" % hint_wrong)
    miss_near = {"mode": "ray", "rayRadiusMm": 0.05, "selected": [],
                 "candidates": [{"withinRay": True, "edgeIndex": 3}]}
    hint2 = ops_feature._ray_direction_hint(miss_near)
    expect(hint2 and "取反" in hint2, "起点附近有候选但未命中应提示取反，实际=%r" % hint2)

    # 尺寸合理性告警：邻面可达 80.16mm 时 R100 应告警，R8 不告警。
    picked_ok = [{"edgeIndex": 4, "mid_mm": [0, 5, -80],
                  "adjacentFaces": [{"maxCornerDistMm": 80.16},
                                    {"maxCornerDistMm": 160.08}]}]
    expect(ops_feature._size_sanity_warnings(picked_ok, 8, "圆角", "半径") == [],
           "R8 在 80mm 邻面内不应告警")
    big = ops_feature._size_sanity_warnings(picked_ok, 100, "圆角", "半径")
    expect(len(big) == 1 and big[0]["edgeIndex"] == 4
           and abs(big[0]["maxAdjacentReachMm"] - 80.16) < 1e-6
           and abs(big[0]["exceedsByMm"] - 19.84) < 1e-6,
           "R100 超邻面应告警并给最小可达范围，实际=%r" % big)
    msg = ops_feature._size_warning_message(big, "圆角", "半径")
    expect(msg and "圆角半径 100.0 mm" in msg and "80.16" in msg,
           "尺寸告警文案不全，实际=%r" % msg)
    expect(ops_feature._size_sanity_warnings([{"edgeIndex": 1, "adjacentFaces": []}],
                                             100, "圆角", "半径") == [],
           "读不到邻面盒时应跳过告警不误报")

    doc = PersistDoc()
    out = ops_feature.feat_fillet({
        "doc": doc, "radius_mm": 0.5,
        "edges": [{"origin_mm": [0, 0, 0], "direction_mm": [1, 0, 0]}],
    })
    expect(out.get("rayConvention"), "射线选边成功回执应带 rayConvention 方向口径")

    doc2 = PersistDoc()
    exc = expect_raises(lambda: ops_feature.feat_fillet({
        "doc": doc2, "radius_mm": 0.5,
        "edges": [{"origin_mm": [0, 30, 0], "direction_mm": [1, 0, 0]}],
    }), "NO_EDGE")
    expect("direction_mm" in str(exc), "全未命中错误应说明 direction_mm 方向口径")


def test_geometry_diag_budget_partial():
    import sw_read

    class SlowFace:
        def GetArea(self):
            time.sleep(0.03)
            return 1e-6

        def GetSurface(self):
            return None

        def GetLoops(self):
            return []

    class Body:
        def GetFaceCount(self):
            return 2

        def GetFaces(self):
            return [SlowFace(), SlowFace()]

        def GetEdgeCount(self):
            return 3

        def GetVertexCount(self):
            return 2

    class Doc:
        def GetBodies2(self, btype, visible):
            return [Body()]

    orig = sw_read._doc_type
    sw_read._doc_type = lambda doc: sw_read.SW_DOC_PART
    try:
        key = "diag-budget-test-20261229"
        sw_read._DIAG_CACHE.pop(key, None)
        res = sw_read.geometry_diag(
            Doc(), cache_key=key, volume_mm3=1.0, features=[],
            time_budget_ms=25)
        expect(res.get("partial") is True and res.get("ok") is False,
               "预算耗尽应返回 partial 且 ok=false，实际=%r" % res)
        expect(res.get("face_count") == 2 and res.get("scanned_face_count") == 1,
               "partial 应保留实际面数与已扫面数，实际=%r" % res)
        expect(res.get("edge_count") == 3 and res.get("vertex_count") == 2,
               "partial 应保留准确边/顶点数")
        expect(res.get("progress", {}).get("abortedByBudget") is True,
               "progress 应标 abortedByBudget")
        expect(key not in sw_read._DIAG_CACHE, "partial 结果不应写缓存")
    finally:
        sw_read._doc_type = orig


def test_geometry_diag_count_only():
    import sw_read
    import ops_delivery

    class Body:
        def __init__(self):
            self.faces_called = False

        def GetFaceCount(self):
            return 112

        def GetEdgeCount(self):
            return 224

        def GetVertexCount(self):
            return 120

        def GetFaces(self):
            self.faces_called = True
            raise AssertionError("count_only 不应调用 GetFaces")

    body = Body()

    class Doc:
        def GetBodies2(self, btype, visible):
            return [body]

    orig = sw_read._doc_type
    sw_read._doc_type = lambda doc: sw_read.SW_DOC_PART
    try:
        key = "diag-counts-test-20261229"
        sw_read._DIAG_CACHE.pop(key, None)
        res = sw_read.geometry_diag(
            Doc(), cache_key=key, volume_mm3=1.0, features=[], count_only=True)
        expect(res.get("ok") is True and res.get("mode") == "counts",
               "count_only 应返回 mode=counts，实际=%r" % res)
        expect(res.get("topologyOnly") is True and res.get("complete") is True,
               "count_only 应标 topologyOnly/complete")
        expect(res.get("body_count") == 1 and res.get("face_count") == 112
               and res.get("edge_count") == 224 and res.get("vertex_count") == 120,
               "count_only 应返回准确体/面/边/顶点数，实际=%r" % res)
        expect(body.faces_called is False, "count_only 不应调用 GetFaces")
        expect("cached" not in res and key not in sw_read._DIAG_CACHE,
               "count_only 不应写完整 diag 缓存")

        snap = {
            "volume_mm3": 10.0,
            "bbox": {"min_mm": [0, 0, 0], "max_mm": [1, 1, 1],
                     "size_mm": [1, 1, 1]},
            "solidCount": 1, "surfaceBodyCount": 0,
            "modelingFeatureCount": 1, "featureCount": 1,
            "needsRebuild": False,
            "featureErrorScan": {"ok": True, "errors": []},
            "geometry_diag": res,
        }
        rows = ops_delivery._compare_snapshots(snap, snap, 1e-5, 0.01)
        row = [r for r in rows if r["id"] == "geometry_diag_match"][0]
        expect(row["ok"] is True and "拓扑计数模式" in row.get("detail", ""),
               "计数模式快照对比应通过并注明计数模式，实际=%r" % row)
        bad = dict(res, face_count=111)
        rows2 = ops_delivery._compare_snapshots(
            snap, dict(snap, geometry_diag=bad), 1e-5, 0.01)
        row2 = [r for r in rows2 if r["id"] == "geometry_diag_match"][0]
        expect(row2["ok"] is False, "计数模式面数不一致应判失败")
    finally:
        sw_read._doc_type = orig


def main():
    test_list_edges_arc_mid_on_curve()
    test_index_selection_fillet_and_chamfer()
    test_persistent_ref_roundtrip()
    test_ray_direction_hint_and_convention()
    test_geometry_diag_budget_partial()
    test_geometry_diag_count_only()
    print("PASS regression_edge_mid_and_select: 圆弧真实中点 / 边索引选边 / 持久引用选边 / "
          "射线方向口径与提示 / diag 时间预算 partial / counts 计数模式")


if __name__ == "__main__":
    main()