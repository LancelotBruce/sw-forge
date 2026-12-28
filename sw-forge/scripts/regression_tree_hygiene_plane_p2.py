# -*- coding: utf-8 -*-
"""2026-12-28 P2 特征树/基准面整洁离线回归（不连 SolidWorks）。

覆盖：
1. 特征树整洁度：默认/自定义基准面、基准轴、草图、孤草图、未引用参考几何、复用率与阈值告警；
2. 自定义基准面/草图超阈值、未引用参考几何分别给可执行提示；
3. sketchBounds 不可读时孤草图数标 None，不误报；
4. plane 坐标系匹配 plane_axes_match（重合/平移/旋转/反向）；
5. plane 创建查重：与已有面重合→回滚新面并复用已有面；不重合→保留新面；回滚失败→保留新面并给 warning。

运行：
  python.exe scripts/regression_tree_hygiene_plane_p2.py
"""
from __future__ import annotations

import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = str(ROOT / "packages" / "core" / "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import ops_document  # noqa: E402
import sw_datum  # noqa: E402

PASS = 0


def ok(name):
    global PASS
    PASS += 1
    print("  PASS", name)


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _ChildFeature:
    def __init__(self, children=None, fail=False):
        self._children = children
        self._fail = fail

    def GetChildren(self):
        if self._fail:
            raise RuntimeError("children unreadable")
        return self._children


class _HygieneDoc:
    def __init__(self, mapping):
        self.mapping = mapping

    def FeatureByName(self, name):
        return self.mapping.get(name)


def _feat(name, tp, suppressed=False):
    return {"name": name, "type": tp, "suppressed": suppressed}


def test_hygiene_warn_counts_and_reuse_rate():
    feats = [
        _feat("前视基准面", "RefPlane"),
        _feat("上视基准面", "RefPlane"),
        _feat("右视基准面", "RefPlane"),
        _feat("基准面1", "RefPlane"),
        _feat("基准面2", "RefPlane"),
        _feat("基准面3", "RefPlane"),
        _feat("基准面4", "RefPlane"),
        _feat("基准面5", "RefPlane"),
        _feat("基准面6", "RefPlane"),
        _feat("基准轴1", "RefAxis"),
        _feat("点1", "RefPoint"),
        _feat("草图1", "ProfileFeature"),
        _feat("草图2", "ProfileFeature"),
        _feat("凸台-拉伸1", "Extrusion", suppressed=True),
    ]
    mapping = {
        # 基准面1/2 被引用，3 未引用，4/5 被引用，6 不可读
        "基准面1": _ChildFeature([object()]),
        "基准面2": _ChildFeature([object(), object()]),
        "基准面3": _ChildFeature([]),
        "基准面4": _ChildFeature([object()]),
        "基准面5": _ChildFeature([object()]),
        "基准面6": _ChildFeature(fail=True),
        "基准轴1": _ChildFeature(None),
        "点1": _ChildFeature([object()]),
    }
    sb = {"readable": True, "orphanSketches": ["草图2"]}
    h = ops_document._tree_hygiene(_HygieneDoc(mapping), feats, sb)
    expect(h["planeCount"] == 9 and h["defaultPlaneCount"] == 3 and h["customPlaneCount"] == 6,
           "基准面计数错误: %r" % h)
    expect(h["axisCount"] == 1 and h["referenceGeometryCount"] == 11, "参考几何计数错误")
    expect(h["sketchCount"] == 2, "草图计数错误（压缩特征不应计入）")
    expect(h["orphanSketchCount"] == 1 and h["orphanSketches"] == ["草图2"], "孤草图统计错误")
    expect(h["unusedReferenceGeometry"] == ["基准面3", "基准轴1"], "未引用参考几何错误: %r"
           % h["unusedReferenceGeometry"])
    expect(h["customPlaneUsageCheckedCount"] == 5 and h["customPlaneReferencedCount"] == 4,
           "基准面复用计数错误: %r" % h)
    expect(abs(h["customPlaneReuseRate"] - 0.8) < 1e-6, "复用率错误")
    expect(h["status"] == "warn" and len(h["warnings"]) == 3, "应给出 3 条整洁度提示: %r" % h["warnings"])
    text = " ".join(h["warnings"])
    expect("sketch_face" in text and "复用" in text, "基准面提示应包含复用/sketch_face 建议")
    expect("孤儿草图" in text and "sketch_cleanup" in text, "孤草图提示应包含清理建议")
    # 2026-12-29：结构化清理/重建清单（门禁复用）
    expect(h["blockingIssueCount"] == 2 and h["structuralIssueCount"] == 1,
           "问题分级错误: %r" % h.get("issues"))
    expect([c["kind"] for c in h["cleanupList"]] == ["orphan_sketches", "unused_reference_geometry"],
           "清理清单错误: %r" % h.get("cleanupList"))
    expect(h["rebuildList"]["required"] is True
           and sorted(h["rebuildList"]["referencedCustomPlanes"]) == ["基准面1", "基准面2", "基准面4", "基准面5"]
           and "禁止盲删" in h["rebuildList"]["note"], "重建清单错误: %r" % h.get("rebuildList"))
    ok("整洁度统计/复用率/阈值告警")


def test_hygiene_ok_case():
    feats = [_feat("前视基准面", "RefPlane"), _feat("上视基准面", "RefPlane"),
             _feat("右视基准面", "RefPlane"), _feat("基准面1", "RefPlane"),
             _feat("草图1", "ProfileFeature")]
    mapping = {"基准面1": _ChildFeature([object()])}
    h = ops_document._tree_hygiene(_HygieneDoc(mapping), feats,
                                   {"readable": True, "orphanSketches": []})
    expect(h["status"] == "ok" and not h["warnings"], "整洁模型不应告警: %r" % h["warnings"])
    expect(h["customPlaneReuseRate"] == 1.0 and h["unusedReferenceGeometry"] == [],
           "复用率/未引用统计错误")
    ok("整洁模型无告警")


def test_hygiene_unknown_orphan_not_false_warn():
    feats = [_feat("前视基准面", "RefPlane"), _feat("上视基准面", "RefPlane"),
             _feat("右视基准面", "RefPlane"), _feat("基准面1", "RefPlane")]
    mapping = {"基准面1": _ChildFeature([object()])}
    h = ops_document._tree_hygiene(_HygieneDoc(mapping), feats,
                                   {"readable": False, "error": "no sketch"})
    expect(h["orphanSketchCount"] is None, "不可读时应为 None")
    expect(h["status"] == "ok", "不可读孤草图不应触告警: %r" % h["warnings"])
    h2 = ops_document._tree_hygiene(_HygieneDoc(mapping), feats, None)
    expect(h2["orphanSketchCount"] is None, "缺 sketchBounds 时应为 None")
    ok("孤草图不可读不误报")


def _axes(origin=(0, 0, 0), u=(0, 0, -1), v=(-0.866, 0.5, 0), n=(0.5, 0.866, 0)):
    return {"origin_mm": list(origin), "u": list(u), "v": list(v), "n": list(n)}


def test_plane_axes_match():
    a = _axes()
    expect(sw_datum.plane_axes_match(a, _axes()), "同坐标系应匹配")
    expect(not sw_datum.plane_axes_match(a, _axes(origin=(0, 0, 50))), "平移 50mm 不应匹配")
    expect(sw_datum.plane_axes_match(a, _axes(origin=(0.01, -0.01, 0.01))), "0.05mm 内应匹配")
    expect(not sw_datum.plane_axes_match(a, _axes(n=(0.5, 0.866, 0.01))), "法向偏斜不应匹配")
    expect(not sw_datum.plane_axes_match(a, _axes(n=(-0.5, -0.866, 0))), "法向反向不应匹配")
    expect(not sw_datum.plane_axes_match(a, _axes(u=(0, 0, 1), v=(0.866, -0.5, 0),
                                               n=(0.5, 0.866, 0))), "u 反向不应匹配")
    expect(not sw_datum.plane_axes_match(None, a), "缺失 axes 不应匹配")
    ok("plane_axes_match 重合/平移/反向判定")


class _PlaneFeature:
    def __init__(self, name, axes, nxt=None):
        self.Name = name
        self._axes = axes
        self._next = nxt
        self._mat = types.SimpleNamespace(
            ArrayData=[axes["u"][0], axes["u"][1], axes["u"][2],
                       axes["v"][0], axes["v"][1], axes["v"][2],
                       axes["n"][0], axes["n"][1], axes["n"][2],
                       axes["origin_mm"][0] / 1000.0, axes["origin_mm"][1] / 1000.0,
                       axes["origin_mm"][2] / 1000.0, 1.0, 0.0, 0.0, 0.0])

    @property
    def GetSpecificFeature2(self):
        return self

    @property
    def Transform(self):
        return self._mat

    def GetTypeName2(self):
        return "RefPlane"

    def GetNextFeature(self):
        return self._next


class _PlaneDoc:
    def __init__(self, feats):
        self.FirstFeature = feats


def _chain(feats):
    for i in range(len(feats) - 1, 0, -1):
        feats[i - 1]._next = feats[i]
    return feats[0]


def test_reuse_coplanar_plane_paths():
    old_rollback = sw_datum.rollback
    calls = []

    def fake_rollback(doc, names):
        calls.append(list(names))
        return list(names)

    try:
        sw_datum.rollback = fake_rollback
        a = _axes()
        existing = _PlaneFeature("基准面1", a)
        new_feat = _PlaneFeature("基准面7", a)
        doc = _PlaneDoc(_chain([existing, new_feat]))
        result = {"op": "plane", "name": "基准面7", "newFeatures": ["基准面7"], "axes": _axes(),
                  "base": "前视基准面", "distanceMm": 30.0}
        out = sw_datum.reuse_coplanar_plane(doc, result)
        expect(out.get("reused") is True and out["name"] == "基准面1", "应复用已有基准面1: %r" % out)
        expect(out["newFeatures"] == [] and out["rolledBack"] == "基准面7", "应回滚新面")
        expect(calls and calls[0] == ["基准面7"], "rollback 应删除新面: %r" % calls)
        expect(out["requested"] == {"base": "前视基准面", "distanceMm": 30.0}, "应保留原请求字段")
        expect(out["axes"]["origin_mm"] == list(a["origin_mm"]), "axes 应换为已有面")
        ok("重合面→回滚新面并复用已有面")

        calls.clear()
        other = _PlaneFeature("基准面1", _axes(origin=(0, 0, 20)))
        new_feat = _PlaneFeature("基准面8", a)
        doc2 = _PlaneDoc(_chain([other, new_feat]))
        result2 = {"name": "基准面8", "newFeatures": ["基准面8"], "axes": _axes()}
        out2 = sw_datum.reuse_coplanar_plane(doc2, result2)
        expect(out2 is result2 and out2.get("reused") is None and not calls,
               "不重合不应回滚/复用: %r" % out2)
        ok("不重合→保留新面")

        def fail_rollback(doc, names):
            return []
        sw_datum.rollback = fail_rollback
        existing = _PlaneFeature("基准面1", a)
        new_feat = _PlaneFeature("基准面9", a)
        doc3 = _PlaneDoc(_chain([existing, new_feat]))
        result3 = {"name": "基准面9", "newFeatures": ["基准面9"], "axes": _axes()}
        out3 = sw_datum.reuse_coplanar_plane(doc3, result3)
        expect(out3.get("reused") is None and out3["name"] == "基准面9",
               "回滚失败应保留新面: %r" % out3)
        expect("reuseWarning" in out3 and "基准面1" in out3["reuseWarning"],
               "回滚失败应给 reuseWarning")
        ok("回滚失败→保留新面并给 warning")
    finally:
        sw_datum.rollback = old_rollback


TESTS = [
    test_hygiene_warn_counts_and_reuse_rate,
    test_hygiene_ok_case,
    test_hygiene_unknown_orphan_not_false_warn,
    test_plane_axes_match,
    test_reuse_coplanar_plane_paths,
]


def main():
    for t in TESTS:
        t()
    print("ALL PASS (%d/%d)" % (PASS, 7))
    expect(PASS == 7, "PASS 计数应为 7，实际 %d" % PASS)
    return 0


if __name__ == "__main__":
    sys.exit(main())