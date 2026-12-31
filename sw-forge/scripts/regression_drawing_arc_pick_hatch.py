# -*- coding: utf-8 -*-
"""离线回归：工程图圆弧按圆心+半径拾取，以及剖视 hatch=0 的倒角/圆角诊断。

壳体_v5.1 实机暴露的两个通用缺口：
  1. 给 radiusMm 的选择器仍按弦距匹配，圆弧圆心点选报 PICK_FAR；
  2. 剖视 hatch=0 只归因于剖切没穿材料，漏掉倒角/圆角组合触发 SW 剖视算坏。

用法：
    python.exe scripts\\regression_drawing_arc_pick_hatch.py
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
DRAWING_PY = ROOT / "packages" / "drawing" / "py"
for path in (CORE_PY, DRAWING_PY):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._sw = lambda *a, **k: None
    rt._target_doc = lambda *a, **k: None
    rt._need = lambda *a, **k: None
    rt._abs_path = lambda p: p
    rt._extension_save_as = lambda *a, **k: None
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import ops_drawing  # noqa: E402
import sw_drawing_anno as anno  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_radius_selector_prefers_center_over_arc_chord():
    geos = {
        "arcA": {
            "entityType": 1,
            "radiusMm": 30.0,
            "centerMm": [320.0, 120.0],
            "ptsMm": [[350.0, 120.0], [320.0, 150.0]],
        },
        "arcB": {
            "entityType": 1,
            "radiusMm": 30.0,
            "centerMm": [500.0, 120.0],
            "ptsMm": [[500.0, 90.0], [530.0, 120.0]],
        },
    }
    old = (anno._view_meta, anno._visible_entities, anno._view_transform,
           anno._entity_geom)
    try:
        anno._view_meta = lambda view: ("工程图视图1", "standard")
        anno._visible_entities = lambda view, kind: ["arcA", "arcB"]
        anno._view_transform = lambda view: None
        anno._entity_geom = lambda ent, xform, scale: geos[ent]
        ent, geo = anno._dwg_target(
            None, {"pointMm": [320.0, 120.0], "radiusMm": 30.0},
            drw=None, cache=None)
    finally:
        (anno._view_meta, anno._visible_entities, anno._view_transform,
         anno._entity_geom) = old
    expect(ent == "arcA", "应按圆心选中 arcA，实际 %r" % (ent,))
    expect(geo["nearDistMm"] == 0.0, "圆心点选距离应为 0，实际 %r" % geo)
    # 同一几何在未指定半径时仍按弦距，不改旧点选口径。
    d_chord = anno._pick_point_dist(geos["arcA"], [320.0, 120.0])
    d_center = anno._pick_point_dist(geos["arcA"], [320.0, 120.0],
                                     prefer_center=True)
    expect(d_chord > 10.0, "弦距应明显大于圆心距，实际 %.3f" % d_chord)
    expect(d_center == 0.0, "圆心距应为 0，实际 %.3f" % d_center)


def test_no_hatch_diagnosis_mentions_modifier_interaction():
    result = {
        "verify": {
            "checks": {"hatch": {"ok": False, "detail": "hatchCount=0"}},
            "evidence": {"visibleEdges": 40},
        }
    }
    ops_drawing._attach_no_hatch_diagnosis(result, 200.0)
    diag = result.get("sectionDiagnosis") or {}
    expect(diag.get("code") == "SECTION_NO_HATCH", diag)
    blob = " ".join(diag.get("likelyCauses") or [])
    expect("倒角" in blob and "圆角" in blob, "原因里应提示倒角/圆角组合：" + blob)
    expect("C1→C2" in str(diag.get("advice") or ""), "建议里应给出 C1→C2 排查口径")
    ok_result = {
        "verify": {
            "checks": {"hatch": {"ok": True}},
            "evidence": {"visibleEdges": 10},
        }
    }
    ops_drawing._attach_no_hatch_diagnosis(ok_result, 200.0)
    expect("sectionDiagnosis" not in ok_result, "hatch 正常时不应挂诊断")


def main() -> None:
    test_radius_selector_prefers_center_over_arc_chord()
    test_no_hatch_diagnosis_mentions_modifier_interaction()
    print("PASS 工程图圆弧按圆心拾取 / 剖视无剖面线倒角圆角诊断")


if __name__ == "__main__":
    main()
