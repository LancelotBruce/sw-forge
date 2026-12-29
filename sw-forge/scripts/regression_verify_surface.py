# -*- coding: utf-8 -*-
"""verify_delivery / delivery_audit 纯曲面件误判回归。

不连 SolidWorks：
    python.exe scripts\\regression_verify_surface.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import ops_delivery  # noqa: E402
import ops_document  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def make_snap(solid=0, surface=0, volume=None, bbox=None, faces=6, body_count=0,
              body_bbox=None):
    return {
        "volume_mm3": volume,
        "bbox": bbox or {
            "min_mm": [0.0, 0.0, 0.0],
            "max_mm": [10.0, 20.0, 30.0],
            "size_mm": [10.0, 20.0, 30.0],
        },
        "bodyBBox": body_bbox,
        "solidCount": solid,
        "surfaceBodyCount": surface,
        "modelingFeatureCount": 5,
        "featureCount": 22,
        "geometry_diag": {
            "ok": True,
            "face_count": faces,
            "body_count": body_count,
        },
        "needsRebuild": False,
        "featureErrorScan": {"ok": True, "errors": [], "warnings": [], "error": ""},
    }


def by_id(checks):
    return {c["id"]: c for c in checks}


def test_pure_surface_passes():
    b = make_snap(solid=0, surface=1, volume=None)
    a = make_snap(solid=0, surface=1, volume=None)
    checks = ops_delivery._compare_snapshots(b, a, rel_tol=1e-5, bbox_tol=0.01)
    m = by_id(checks)
    expect(m["volume_positive"]["ok"] is True, "纯曲面件不应再要求体积 > 0")
    expect("不适用" in m["volume_positive"]["expected"], "体积判据应标注不适用")
    expect(m["volume_match"]["ok"] is True, "纯曲面件不应再报体积缺失")
    expect(m["solid_count_positive"]["ok"] is True, "纯曲面件不应被实体数 0 卡住")
    expect("不适用" in m["solid_count_positive"]["expected"], "实体数判据应标注不适用")
    expect(m["surface_count_positive"]["ok"] is True, "曲面体数应 > 0")
    expect(m["surfaceBodyCount_match"]["ok"] is True, "曲面体数应一致")
    expect(all(c["ok"] for c in checks), "纯曲面件前后快照一致时应全部通过：%s" % (
        [c["id"] for c in checks if not c["ok"]],))


def test_pure_surface_count_change_fails():
    b = make_snap(solid=0, surface=1, volume=None)
    a = make_snap(solid=0, surface=2, volume=None)
    checks = ops_delivery._compare_snapshots(b, a, rel_tol=1e-5, bbox_tol=0.01)
    m = by_id(checks)
    expect(m["surfaceBodyCount_match"]["ok"] is False, "曲面体数量变化应判 stale")
    expect(m["surface_count_positive"]["ok"] is True, "2 个曲面体应 >0")


def shifted_bbox(dx):
    return {
        "min_mm": [dx, 0.0, 0.0],
        "max_mm": [10.0 + dx, 20.0, 30.0],
        "size_mm": [10.0, 20.0, 30.0],
    }


def test_pure_surface_partbox_drift_uses_bodybox():
    body = shifted_bbox(0.0)
    b = make_snap(solid=0, surface=1, volume=None, bbox=shifted_bbox(0.0), body_bbox=body)
    a = make_snap(solid=0, surface=1, volume=None, bbox=shifted_bbox(3.921297), body_bbox=body)
    checks = ops_delivery._compare_snapshots(b, a, rel_tol=1e-5, bbox_tol=0.01)
    m = by_id(checks)
    expect(m["bbox_match"]["ok"] is True, "GetPartBox 漂移但曲面体并集一致时应通过")
    expect("曲面体包围盒并集" in m["bbox_match"]["detail"], "回执应说明旁证依据")

    a2 = make_snap(solid=0, surface=1, volume=None, bbox=shifted_bbox(3.921297),
                   body_bbox=shifted_bbox(2.0))
    checks2 = ops_delivery._compare_snapshots(b, a2, rel_tol=1e-5, bbox_tol=0.01)
    m2 = by_id(checks2)
    expect(m2["bbox_match"]["ok"] is False, "曲面体并集也跟着偏时应失败")

    a3 = make_snap(solid=0, surface=1, volume=None, bbox=shifted_bbox(3.921297), body_bbox=None)
    checks3 = ops_delivery._compare_snapshots(b, a3, rel_tol=1e-5, bbox_tol=0.01)
    expect(by_id(checks3)["bbox_match"]["ok"] is False, "没有曲面体旁证时 bbox 偏离仍应失败")


def test_empty_part_still_fails():
    b = make_snap(solid=0, surface=0, volume=None)
    a = make_snap(solid=0, surface=0, volume=None)
    checks = ops_delivery._compare_snapshots(b, a, rel_tol=1e-5, bbox_tol=0.01)
    m = by_id(checks)
    expect(m["volume_positive"]["ok"] is False, "空件仍应要求体积 > 0")
    expect(m["solid_count_positive"]["ok"] is False, "空件仍应要求实体数 > 0")
    expect("surface_count_positive" not in m, "空件不是纯曲面件，不应追加曲面判据")


def test_solid_part_keeps_strict_volume_checks():
    b = make_snap(solid=1, surface=0, volume=1000.0)
    a = make_snap(solid=1, surface=0, volume=1000.05)
    checks = ops_delivery._compare_snapshots(b, a, rel_tol=1e-5, bbox_tol=0.01)
    m = by_id(checks)
    expect(m["volume_positive"]["ok"] is True, "实体件体积 >0 应通过")
    expect(m["volume_match"]["ok"] is False, "实体件体积相对误差超限应失败")
    expect(m["solid_count_positive"]["ok"] is True, "实体件实体数 >0 应通过")


def test_solid_lost_on_reopen_fails():
    b = make_snap(solid=1, surface=0, volume=1000.0)
    a = make_snap(solid=0, surface=1, volume=None)
    checks = ops_delivery._compare_snapshots(b, a, rel_tol=1e-5, bbox_tol=0.01)
    m = by_id(checks)
    expect(m["solidCount_match"]["ok"] is False, "重开后实体消失应失败")
    expect(m["volume_positive"]["ok"] is False, "重开后实体体积缺失应失败")


def test_body_count_fallbacks():
    class FakeExt:
        def GetBodies2(self, body_type, visible_only):
            return [1, 2]

    class FakeDoc:
        def GetBodies2(self, body_type, visible_only):
            raise RuntimeError("GetBodies2 unavailable")

        @property
        def Extension(self):
            return FakeExt()

    expect(ops_delivery._body_count(FakeDoc(), 1) == 2, "GetBodies2 失败应回落 Extension.GetBodies2")

    class NoExtDoc:
        def GetBodies2(self, body_type, visible_only):
            raise RuntimeError("GetBodies2 unavailable")

    expect(ops_delivery._body_count(NoExtDoc(), 1) == -1, "全部读取失败应返回 -1")

    class NoneDoc:
        def GetBodies2(self, body_type, visible_only):
            return None

    expect(ops_delivery._body_count(NoneDoc(), 1) == 0, "GetBodies2 返回 None 应按 0 个曲面体")


def test_take_snapshot_includes_surface_count():
    class FakeBody:
        def GetBodyBox(self):
            return [0.0, 0.0, 0.0, 0.01, 0.02, 0.03]

    class FakeDoc:
        def __init__(self):
            self.body = FakeBody()

        def GetBodies2(self, body_type, visible_only):
            return [] if body_type == 0 else [self.body]

    orig_inspect = ops_document.inspect
    orig_fe = sw_com.feature_errors
    orig_nr = sw_com.needs_rebuild
    orig_inspect_attr = ops_delivery._take_snapshot.__globals__.get("ops_document")
    try:
        ops_document.inspect = lambda args: {
            "volume_mm3": None,
            "bbox": {"min_mm": [0, 0, 0], "max_mm": [1, 1, 1], "size_mm": [1, 1, 1]},
            "solidCount": 0,
            "modelingFeatureCount": 1,
            "features": [{"name": "曲面-填充1"}],
            "geometry_diag": {"ok": True, "face_count": 1, "body_count": 0},
        }
        sw_com.feature_errors = lambda doc_obj: {"ok": True, "errors": [], "warnings": []}
        sw_com.needs_rebuild = lambda doc_obj: False
        snap = ops_delivery._take_snapshot(None, "fake.SLDPRT", FakeDoc())
    finally:
        ops_document.inspect = orig_inspect
        sw_com.feature_errors = orig_fe
        sw_com.needs_rebuild = orig_nr
        _ = orig_inspect_attr
    expect(snap["surfaceBodyCount"] == 1, "快照应带 surfaceBodyCount")
    expect(snap["solidCount"] == 0, "快照实体数应为 0")
    expect(snap["featureCount"] == 1, "快照特征数应为 1")
    expect(snap["bodyBBox"] is not None, "纯曲面件快照应带曲面体并集包围盒")
    expect(all(abs(v - w) < 1e-9 for v, w in zip(snap["bodyBBox"]["size_mm"], [10.0, 20.0, 30.0])),
           "GetBodyBox 米应换算成 mm")


def test_partial_diag_compare_tolerates_budget_but_catches_face_drift():
    b = make_snap(solid=1, surface=0, volume=301.78, faces=112, body_count=1)
    a = make_snap(solid=1, surface=0, volume=301.78, faces=112, body_count=1)
    b["geometry_diag"] = {"ok": False, "partial": True, "face_count": 112,
                          "scanned_face_count": 20, "body_count": 1}
    a["geometry_diag"] = {"ok": False, "partial": True, "face_count": 112,
                          "scanned_face_count": 18, "body_count": 1}
    checks = ops_delivery._compare_snapshots(b, a, rel_tol=1e-5, bbox_tol=0.01)
    row = by_id(checks)["geometry_diag_match"]
    expect(row["ok"] is True and "partial" in row.get("detail", ""),
           "partial 拓扑快照面数/体数一致应放行并说明，实际=%r" % row)

    a2 = make_snap(solid=1, surface=0, volume=301.78, faces=112, body_count=1)
    a2["geometry_diag"] = {"ok": False, "partial": True, "face_count": 113,
                           "scanned_face_count": 18, "body_count": 1}
    checks2 = ops_delivery._compare_snapshots(b, a2, rel_tol=1e-5, bbox_tol=0.01)
    row2 = by_id(checks2)["geometry_diag_match"]
    expect(row2["ok"] is False and "不一致" in row2.get("detail", ""),
           "partial 拓扑快照实际面数变化必须判失败，实际=%r" % row2)


def main():
    test_pure_surface_passes()
    test_pure_surface_count_change_fails()
    test_pure_surface_partbox_drift_uses_bodybox()
    test_empty_part_still_fails()
    test_solid_part_keeps_strict_volume_checks()
    test_solid_lost_on_reopen_fails()
    test_body_count_fallbacks()
    test_take_snapshot_includes_surface_count()
    test_partial_diag_compare_tolerates_budget_but_catches_face_drift()
    print("PASS regression_verify_surface: 纯曲面件 verify_delivery 判定 / 曲面体计数回落 / 包围盒旁证 / 快照字段 / partial 拓扑快照")


if __name__ == "__main__":
    main()