# -*- coding: utf-8 -*-
"""阶段 2 离线回归：实体数变化预警 + inspect.bodies[]（不连 SolidWorks）。

覆盖：
  - extrude merge=True 导致实体数 1→2 时给 SOLID_COUNT_CHANGED 告警并带 solidBodiesAfter；
  - extrude merge=False 允许实体数增加，只报计数不告警；
  - build 汇总各步 SOLID_COUNT_CHANGED 到 solidWarnings/solidCountChanged/warning；
  - inspect 对零件输出 bodies[]/bodyCount/bodyOverlapPairs。

运行：
  python scripts/regression_solid_count_warning_t61.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "packages/core/py", ROOT / "packages/feature/py", ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import forge_server  # noqa: F401,E402
import ops_document  # noqa: E402
import regression_direction_precheck_p1 as rd  # noqa: E402
import sw_com  # noqa: E402
import sw_feature  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _SplitDoc(rd._Doc):
    """拉伸后把一个实体拆成两个（模拟 merge=True 却未合并的悬空实体）。"""

    def __init__(self, *a, split=True, **kw):
        super().__init__(*a, **kw)
        self.split = split

    def do_extrude(self):
        feat = super().do_extrude()
        if self.split:
            self._bodies = list(self._bodies) + [rd._Body([0, 0, 0], [5, 5, 5])]
        return feat


def test_extrude_merge_expected_single_warns():
    doc = _SplitDoc(body_box=([0, 0, 0], [100, 100, 50]))
    out = rd._with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=5.0, end="blind", cut=False,
        reverse=False, merge=True))
    expect(out["solidCountBefore"] == 1 and out["solidCountAfter"] == 2
           and out["solidCountDelta"] == 1, out)
    expect("SOLID_COUNT_CHANGED" in str(out.get("warning") or ""), out.get("warning"))
    bodies = out.get("solidBodiesAfter") or []
    expect(len(bodies) == 2, bodies)
    expect(any(b.get("volumeMm3") is None or b.get("bboxMm") for b in bodies), bodies)


def test_extrude_merge_false_no_warning():
    doc = _SplitDoc(body_box=([0, 0, 0], [100, 100, 50]))
    out = rd._with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=5.0, end="blind", cut=False,
        reverse=False, merge=False))
    expect(out["solidCountBefore"] == 1 and out["solidCountAfter"] == 2
           and out["solidCountDelta"] == 1, out)
    expect("SOLID_COUNT_CHANGED" not in str(out.get("warning") or ""), out.get("warning"))
    expect(len(out.get("solidBodiesAfter") or []) == 2, out.get("solidBodiesAfter"))


def test_build_collects_solid_warnings():
    doc = _SplitDoc(body_box=([0, 0, 0], [100, 100, 50]))
    saved = {}
    names = ("_require_part", "_precheck_build_sketch_refs", "sketch", "extrude",
             "doc_title", "geometry_snapshot", "build_spec")
    for n in names:
        saved[n] = getattr(sw_feature, n)
    saved_validate = sw_feature.build_spec.validate_build_steps
    sw_feature._require_part = lambda d, what: None
    sw_feature._precheck_build_sketch_refs = lambda d, steps: ([], set(), False)
    sw_feature.sketch = lambda *a, **k: {"name": "草图1", "type": "ProfileFeature"}
    def fake_extrude(d, *a, **k):
        d._bodies = list(d._bodies) + [rd._Body([0, 0, 0], [5, 5, 5])]
        return {
            "name": "拉伸1", "op": "extrude",
            "solidCountBefore": 1, "solidCountAfter": 2, "solidCountDelta": 1,
            "warning": "SOLID_COUNT_CHANGED：本次拉伸使实体数 1→2（delta +1）",
        }
    sw_feature.extrude = fake_extrude
    sw_feature.doc_title = lambda d: "测试件"
    sw_feature.geometry_snapshot = lambda d: {"volume_mm3": 1234.0}
    sw_feature.build_spec.validate_build_steps = lambda steps: None
    try:
        steps = [
            {"op": "sketch", "on": "front"},
            {"op": "extrude", "sketch": "草图1", "depth": 5.0},
        ]
        rep = sw_feature.build(doc, steps)
    finally:
        for n in names:
            setattr(sw_feature, n, saved[n])
        sw_feature.build_spec.validate_build_steps = saved_validate
    expect(rep.get("ok") is True, rep)
    expect(rep["solidCountBefore"] == 1 and rep["solidCountAfter"] == 2
           and rep["solidCountDelta"] == 1, rep)
    expect(rep.get("solidCountChanged") is True, rep)
    expect(len(rep.get("solidWarnings") or []) == 1, rep)
    expect("SOLID_COUNT_CHANGED" in str(rep.get("warning") or ""), rep.get("warning"))


def test_inspect_includes_bodies_manifest():
    doc = _SplitDoc(body_box=([0, 0, 0], [100, 100, 50]))
    doc._bodies = list(doc._bodies) + [rd._Body([100, 0, 0], [110, 10, 10])]
    saved = {}
    patch_mod = {
        ops_document: {"_sw": lambda args: object(),
                       "_target_doc": lambda sw, args: doc},
        sw_com: {
            "_doc_type": lambda d: sw_com.SW_DOC_PART,
            "doc_title": lambda d: "测试件",
            "doc_path": lambda d: "C:/tmp/test.SLDPRT",
            "active_doc_or_none": lambda sw: doc,
            "doc_summary": lambda d: {},
            "geometry_snapshot": lambda d, **k: {"volume_mm3": 1000.0},
            "part_box_mm": lambda d: None,
        },
    }
    for mod, mp in patch_mod.items():
        saved[mod] = {k: getattr(mod, k) for k in mp}
        for k, v in mp.items():
            setattr(mod, k, v)
    try:
        data = ops_document.inspect({
            "sketches": False, "features": False, "holes": False, "diag": False,
        })
    finally:
        for mod, mp in saved.items():
            for k, v in mp.items():
                setattr(mod, k, v)
    expect(data.get("ok") is True, data)
    expect(data.get("solidCount") == 2 and data.get("bodyCount") == 2, data)
    bodies = data.get("bodies") or []
    expect(len(bodies) == 2 and all("bboxMm" in b for b in bodies), bodies)
    expect(data.get("bodyOverlapPairs") == [], data.get("bodyOverlapPairs"))
    expect("bodiesError" not in data, data.get("bodiesError"))


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_solid_count_warning_t61")
