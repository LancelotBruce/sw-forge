# -*- coding: utf-8 -*-
"""2026-12-31 四项工具缺口离线回归（不连 SolidWorks）。

覆盖：
  1. 草图轮廓重叠/自交写前预检 -> SKETCH_PROFILE_OVERLAP，不调 COM；
  2. 向内拔模缩进超过轮廓内切圆 -> DRAFT_COLLAPSES_PROFILE，不调 COM，
     回显缩进量/内切圆半径/建议底边范围；
  3. extrude 回包补齐 draftDeg/single + 拔模定义回读；
  4. feat_pattern 回读实例数（TotalInstances）与参考轴 origin/direction；
  5. section_mesh 共面/平面开放链自动 epsilon 偏移复切并给出 autoOffset 字段。

运行：
  python scripts/regression_tool_gaps_20261231.py
"""
from __future__ import annotations

import math
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "packages/core/py", ROOT / "packages/feature/py",
          ROOT / "packages/mesh/py", ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._sw = lambda *a, **k: None
    rt._target_doc = lambda *a, **k: None
    rt._need = lambda *a, **k: None
    rt._abs_path = lambda p: p
    rt._extension_save_as = lambda *a, **k: None
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import mesh_geom as mg  # noqa: E402
import ops_feature as ops  # noqa: E402
import regression_direction_precheck_p1 as rd  # noqa: E402
import sw_feature  # noqa: E402
from sw_core import SwError  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _Seg:
    def __init__(self, a, b):
        self.a = a
        self.b = b

    @property
    def ConstructionGeometry(self):
        return False

    def GetStartPoint2(self):
        return (self.a[0] / 1000.0, self.a[1] / 1000.0)

    def GetEndPoint2(self):
        return (self.b[0] / 1000.0, self.b[1] / 1000.0)

    def GetCenterPoint2(self):
        raise AttributeError("line has no center")

    def GetRadius(self):
        raise AttributeError("line has no radius")

    def IsCircle(self):
        return False


class _Sketch:
    def __init__(self, segs):
        self.segs = segs

    def GetSketchSegments(self):
        return self.segs


class _Profile:
    Name = "草图1"

    def __init__(self, segs):
        self.sk = _Sketch(segs)

    def GetSpecificFeature2(self):
        return self.sk


def _tri(pts):
    return [_Seg(pts[i], pts[(i + 1) % 3]) for i in range(3)]


def _square(size=10.0):
    pts = [(0, 0), (size, 0), (size, size), (0, size)]
    return [_Seg(pts[i], pts[(i + 1) % 4]) for i in range(4)]


def _expect_sw_error(fn, prefix):
    try:
        fn()
    except SwError as exc:
        expect(str(exc).startswith(prefix), "错误码应为 %s，实际 %r" % (prefix, str(exc)[:120]))
        return exc
    raise AssertionError("应抛 %s" % prefix)


def test_overlap_precheck_blocks_extrude():
    prof = _Profile(_tri([(0, 0), (10, 0), (0, 5)]) + _tri([(5, 0), (15, 0), (5, 5)]))
    doc = rd._Doc(body_box=([0, 0, 0], [100, 100, 50]))
    exc = _expect_sw_error(
        lambda: rd._with_patches(lambda rolled: sw_feature.extrude(
            doc, sketch_name="草图1", depth_mm=10.0, draft_deg=0.0), profile=prof),
        "SKETCH_PROFILE_OVERLAP")
    data = exc.data or {}
    expect(data.get("precheck") == "SKETCH_PROFILE_OVERLAP", data)
    expect(data.get("overlaps") and data["overlaps"][0]["contours"] == [0, 1], data)
    expect(data.get("contours") and len(data["contours"]) == 2, data)
    expect(not doc.FeatureManager.calls, "重叠预检应写前阻断，不调 COM")


def test_draft_collapse_precheck_blocks_extrude():
    prof = _Profile(_tri([(0, 0), (10, 0), (0, 5)]))
    doc = rd._Doc(body_box=([0, 0, 0], [100, 100, 50]))
    exc = _expect_sw_error(
        lambda: rd._with_patches(lambda rolled: sw_feature.extrude(
            doc, sketch_name="草图1", depth_mm=10.0, draft_deg=47.16), profile=prof),
        "DRAFT_COLLAPSES_PROFILE")
    data = exc.data or {}
    expect(data.get("precheck") == "DRAFT_COLLAPSES_PROFILE", data)
    draft = data.get("draft") or {}
    expect(draft.get("maxShrinkMm", 0) > 10.0, draft)
    collapsed = data.get("collapsedContours") or []
    expect(collapsed and collapsed[0]["inscribedRadiusMm"] > 0, collapsed)
    sug = data.get("suggestedBaseRangeMm") or {}
    expect(sug.get("minMm") and sug["minMm"] > collapsed[0]["longestEdgeMm"], sug)
    expect(not doc.FeatureManager.calls, "拔模缩进预检应写前阻断，不调 COM")


def test_extrude_receipt_draft_fields_and_readback():
    class _DraftDef:
        def GetDraftAngle(self, forward):
            return math.radians(2.0)

        def GetDraftOutward(self, forward):
            return True

        def GetDraftWhileExtruding(self, forward):
            return True

    class _DraftFeat(rd._Feat):
        def GetDefinition(self):
            return _DraftDef()

    doc = rd._Doc(body_box=([0, 0, 0], [100, 100, 50]))
    doc.feat = _DraftFeat("拉伸1")
    prof = _Profile(_square())
    out = rd._with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=10.0, draft_deg=2.0, merge=True), profile=prof)
    expect(out.get("draftDeg") == 2.0 and out.get("draftApplied") is True, out)
    expect(out.get("single") is True and out.get("actualSingle") is True, out)
    expect(out.get("merge") is True and "volumeAddedMm3" in out, out)
    expect("solidCountBefore" in out and "solidCountAfter" in out, out)
    rb = out.get("draftReadback") or {}
    expect(rb.get("available") is True and abs(rb.get("draftDeg", 0) - 2.0) < 1e-6, rb)
    expect(out.get("draftReadbackVerified") is True
           and abs(out.get("draftReadbackDeg", 0) - 2.0) < 1e-6, out)


def _run_circular_pattern(pat_feat, axis_obj, instances=6):
    class _Seed:
        Name = "凸台-拉伸4"

        def Select2(self, append, mark):
            return True

    class _AxisFeat:
        def GetSpecificFeature2(self):
            return axis_obj

    class _Ext:
        def GetLastFeatureAdded(self):
            return None

        def SelectByID2(self, *a, **k):
            return True

    class _FM:
        def FeatureCircularPattern4(self, *args):
            self.args = args
            return pat_feat

    class _Doc:
        Extension = _Ext()
        FeatureManager = _FM()

    doc = _Doc()
    seed = _Seed()
    saved = {}

    def setp(obj, name, val):
        saved[(obj, name)] = getattr(obj, name)
        setattr(obj, name, val)

    try:
        setp(ops, "_sw", lambda _args: object())
        setp(ops, "_target_doc", lambda _sw, _args: doc)
        setp(ops, "_need", lambda args, key: args.get(key))
        setp(ops, "_clear_selection", lambda _doc: None)
        setp(ops, "_ensure_ref_axis", lambda _doc: ("基准轴1", True))
        setp(ops, "_unmerged_bodies_for_feature", lambda _doc, _name: [])

        def _find(_doc, name):
            if name == "凸台-拉伸4":
                return seed
            if name == "基准轴1":
                return _AxisFeat()
            return None

        setp(ops, "_find_feature", _find)
        setp(ops.sw_com, "part_box_mm", lambda _doc: {"size_mm": [20.0, 20.0, 10.0]})
        vols = iter([100.0, 130.0])
        setp(ops.sw_com, "mass_properties", lambda _doc: {"volume_mm3": next(vols)})
        setp(ops.sw_com, "empty_dispatch", lambda: None)
        payload = {
            "doc": "T", "kind": "circular", "count": 6, "spacing_mm": 60.0,
            "axis": "", "feature": "凸台-拉伸4", "body_pattern": "false",
        }
        return ops.feat_pattern(payload)
    finally:
        for (obj, name), val in reversed(list(saved.items())):
            setattr(obj, name, val)


def test_feat_pattern_reads_instances_and_axis_geometry():
    class _PatDef:
        TotalInstances2 = 6
        TotalInstances = 6

    class _PatFeat:
        Name = "阵列(圆周)1"

        def GetDefinition(self):
            return _PatDef()

    class _AxisObj:
        def GetRefAxisParams(self):
            return (0.001, 0.002, 0.003, 0.0, 0.0, 1.0)

    out = _run_circular_pattern(_PatFeat(), _AxisObj())
    expect(out.get("instances") == 6 and out.get("instancesVerified") is True, out)
    expect(out.get("instancesSource") == "TotalInstances2", out)
    expect(out.get("axisOriginMm") == [1.0, 2.0, 3.0], out)
    expect(out.get("axisDirection") == [0.0, 0.0, 1.0], out)
    expect(out.get("axisGeometryVerified") is True, out)
    expect("实例数已回读核验" in str(out.get("message")), out.get("message"))


def test_feat_pattern_unverified_path_stays_honest():
    class _PatFeat:
        Name = "阵列(圆周)1"

        def GetDefinition(self):
            raise AttributeError("no definition")

    class _AxisObj:
        def GetRefAxisParams(self):
            raise AttributeError("no params")

    out = _run_circular_pattern(_PatFeat(), _AxisObj())
    expect(out.get("instances") is None and out.get("instancesVerified") is False, out)
    expect(out.get("axisGeometryVerified") is False, out)
    expect("份数未实测" in str(out.get("message")), out.get("message"))


def _box_mesh():
    def quad(a, b, c, d):
        return [[a, b, c], [a, c, d]]
    v = [(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0),
         (0, 0, 10), (10, 0, 10), (10, 10, 10), (0, 10, 10)]
    tris = []
    for q in [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
              (2, 3, 7, 6), (1, 2, 6, 5), (3, 0, 4, 7)]:
        tris += quad(*[v[i] for i in q])
    return mg.Mesh(tris)


def test_section_mesh_auto_offset_on_coplanar_plane():
    mesh = _box_mesh()
    res = mg.section_mesh(mesh, [0, 0, 10.0], [0, 0, 1.0])
    expect(res.get("autoOffsetApplied") is True, res)
    expect(res.get("autoOffsetReason") == "coplanar_faces", res)
    expect(res.get("requestedPlanePointMm") == [0.0, 0.0, 10.0], res)
    expect(res.get("autoOffsetMm") and abs(res["autoOffsetMm"]) >= 1e-4, res)
    expect(res.get("closedLoopCount") == 1 and res.get("openChainCount") == 0, res)
    expect(res.get("coplanarWarning"), "应保留原始共面告警")
    expect(any("自动偏移复切" in str(w) for w in (res.get("warnings") or [])), res.get("warnings"))
    # 非共面高度不触发偏移
    res2 = mg.section_mesh(mesh, [0, 0, 5.0], [0, 0, 1.0])
    expect(res2.get("autoOffsetApplied") is False and res2.get("openChainCount") == 0, res2)


def main():
    tests = [
        test_overlap_precheck_blocks_extrude,
        test_draft_collapse_precheck_blocks_extrude,
        test_extrude_receipt_draft_fields_and_readback,
        test_feat_pattern_reads_instances_and_axis_geometry,
        test_feat_pattern_unverified_path_stays_honest,
        test_section_mesh_auto_offset_on_coplanar_plane,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("ALL PASS %d" % len(tests))


if __name__ == "__main__":
    main()
