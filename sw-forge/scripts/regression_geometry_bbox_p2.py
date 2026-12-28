"""2026-12-28 P2 几何量可信度离线回归（不连 SolidWorks）。

覆盖：
1. 圆角包络虚显：GetBodyBox 虚胖时用 GetExtremePoint 极值点收紧，bbox 报紧盒并保留包络对照；
2. 多实体：逐体极值点紧盒并集；
3. 极值点不可用/返 False/结果越界：退回 GetBodyBox 包络并标 trust=envelope_only + warning；
4. geometry_snapshot：输出 bboxTrust/tightBboxMm/bboxEnvelopeMm；无实体退回 GetPartBox 标 legacy_part_box。
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "packages" / "core" / "py"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._sw = lambda *a, **k: None
    rt._target_doc = lambda *a, **k: None
    rt._need = lambda *a, **k: None
    rt._abs_path = lambda p: p
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import sw_read  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _Body:
    """假实体：GetBodyBox 返回米制包络；GetExtremePoint 沿 ±轴返回紧盒坐标（米）。"""

    def __init__(self, env_mm, tight_mm=None, extreme_mode="ok"):
        self.env_mm = env_mm
        self.tight_mm = tight_mm
        self.extreme_mode = extreme_mode
        self.calls = 0

    def GetBodyBox(self):
        return [v / 1000.0 for v in self.env_mm]

    def GetExtremePoint(self, dx, dy, dz, ox, oy, oz):
        if self.extreme_mode == "missing":
            raise AttributeError("GetExtremePoint")
        self.calls += 1
        if self.extreme_mode == "false":
            return (False, 0.0, 0.0, 0.0)
        lo = self.tight_mm[:3]
        hi = self.tight_mm[3:]
        d = (dx, dy, dz)
        pt = [0.0, 0.0, 0.0]
        for i in range(3):
            pt[i] = hi[i] if d[i] > 0 else lo[i]
        if self.extreme_mode == "outside":
            pt = [v + 500.0 for v in pt]
        return (True, pt[0] / 1000.0, pt[1] / 1000.0, pt[2] / 1000.0)


class _Doc:
    def __init__(self, bodies):
        self._bodies = bodies

    def GetBodies2(self, typ, visible):
        return self._bodies


def test_inflated_envelope_is_tightened():
    env = [-117.0, -105.0, -5.941653, 125.0, 105.0, 185.941653]
    tight = [-117.0, -105.0, 0.0, 125.0, 105.0, 180.0]
    b = _Body(env, tight)
    box = sw_read.solid_box_mm(_Doc([b]))
    expect(box is not None, "应读到包围盒")
    expect(box["source"] == "solid_bodies" and box["method"] == "extreme_points" and box["trust"] == "tight",
           "紧盒来源/口径不对: %r" % box)
    expect(box["tight"] is True and box["size_mm"] == [242.0, 210.0, 180.0], "紧盒尺寸不对: %r" % box)
    expect(box["min_mm"] == [-117.0, -105.0, 0.0] and box["max_mm"] == [125.0, 105.0, 180.0],
           "紧盒范围不对: %r" % box)
    expect(box["envelopeInflated"] is True and abs(box["envelopeInflationMaxMm"] - 5.941653) < 1e-6,
           "包络虚显标记/数值不对: %r" % box)
    expect(box["envelopeMm"]["size_mm"] == [242.0, 210.0, 191.883306],
           "包络对照未原样保留: %r" % box.get("envelopeMm"))
    expect(box["envelopeOverhangMm"]["min"] == [0.0, 0.0, 5.941653]
           and box["envelopeOverhangMm"]["max"] == [0.0, 0.0, 5.941653],
           "两侧外扩量不对: %r" % box.get("envelopeOverhangMm"))
    expect(b.calls == 6, "应正好查 6 个轴向极值，实际 %d" % b.calls)


def test_multi_body_tight_union():
    b1 = _Body([0.0, 0.0, 0.0, 10.0, 20.0, 30.0], [0.0, 0.0, 0.0, 9.0, 18.0, 27.0])
    b2 = _Body([-5.0, 0.0, 0.0, 5.0, 10.0, 10.0], [-4.0, 1.0, 0.0, 5.0, 9.0, 8.0])
    box = sw_read.solid_box_mm(_Doc([b1, b2]))
    expect(box["bodyCount"] == 2 and box["method"] == "extreme_points", "多实体口径不对: %r" % box)
    expect(box["min_mm"] == [-4.0, 0.0, 0.0] and box["max_mm"] == [9.0, 18.0, 27.0],
           "多实体紧盒并集不对: %r" % box)


def test_fallback_when_extreme_unavailable():
    b = _Body([0.0, 0.0, 0.0, 10.0, 20.0, 30.0], extreme_mode="missing")
    box = sw_read.solid_box_mm(_Doc([b]))
    expect(box["method"] == "envelope_fallback" and box["trust"] == "envelope_only" and box["tight"] is False,
           "缺极值点应退回包络并标不可信: %r" % box)
    expect(box["size_mm"] == [10.0, 20.0, 30.0] and "warning" in box, "退回包络数值/告警不对: %r" % box)


def test_fallback_when_any_body_returns_false():
    b1 = _Body([0.0, 0.0, 0.0, 10.0, 20.0, 30.0], [0.0, 0.0, 0.0, 9.0, 18.0, 27.0])
    b2 = _Body([-5.0, 0.0, 0.0, 5.0, 10.0, 10.0], extreme_mode="false")
    box = sw_read.solid_box_mm(_Doc([b1, b2]))
    expect(box["method"] == "envelope_fallback" and box["tight"] is False,
           "任一实体极值点失败应整体退回包络: %r" % box)
    expect(box["min_mm"] == [-5.0, 0.0, 0.0] and box["max_mm"] == [10.0, 20.0, 30.0],
           "退回包络并集不对: %r" % box)


def test_fallback_when_extreme_outside_envelope():
    b = _Body([0.0, 0.0, 0.0, 10.0, 20.0, 30.0], [0.0, 0.0, 0.0, 9.0, 18.0, 27.0], extreme_mode="outside")
    box = sw_read.solid_box_mm(_Doc([b]))
    expect(box["method"] == "envelope_fallback" and "extremeError" in box,
           "极值点越界应拒绝并退回包络: %r" % box)
    expect(box["max_mm"] == [10.0, 20.0, 30.0], "越界退回后仍应是包络: %r" % box)


def test_geometry_snapshot_fields_and_legacy_fallback():
    saved = {n: getattr(sw_read, n) for n in ("_doc_type", "mass_properties", "part_box_mm", "_all_solid_bodies")}
    try:
        sw_read._doc_type = lambda doc: sw_read.SW_DOC_PART
        sw_read.mass_properties = lambda doc, include_inertia=False: {"volume_mm3": 1.0, "surface_area_mm2": 2.0}
        b = _Body([-117.0, -105.0, -5.941653, 125.0, 105.0, 185.941653],
                  [-117.0, -105.0, 0.0, 125.0, 105.0, 180.0])
        snap = sw_read.geometry_snapshot(_Doc([b]))
        expect(snap.get("bboxTrust") == "tight" and snap.get("bboxSource") == "solid_bodies",
               "snapshot 紧盒口径不对: %r" % snap)
        expect(snap.get("tightBboxMm", {}).get("size_mm") == [242.0, 210.0, 180.0],
               "snapshot 缺 tightBboxMm 或不紧: %r" % snap)
        expect(snap.get("bboxEnvelopeMm", {}).get("size_mm") == [242.0, 210.0, 191.883306],
               "snapshot 缺 bboxEnvelopeMm: %r" % snap)

        sw_read._all_solid_bodies = lambda doc: []
        sw_read.part_box_mm = lambda doc: {
            "min_mm": [-117.0, -105.0, -87.5], "max_mm": [125.0, 110.0, 185.94],
            "size_mm": [242.0, 215.0, 273.44], "source": "GetPartBox"}
        snap2 = sw_read.geometry_snapshot(_Doc([]))
        expect(snap2.get("bboxTrust") == "legacy_part_box" and snap2.get("bboxSource") == "GetPartBox",
               "退回 GetPartBox 应标 legacy_part_box: %r" % snap2)
        expect("bboxWarning" in snap2 and "tightBboxMm" not in snap2,
               "退回旧口径应带告警且不给 tightBboxMm: %r" % snap2)
    finally:
        for k, v in saved.items():
            setattr(sw_read, k, v)


def main():
    tests = [
        test_inflated_envelope_is_tightened,
        test_multi_body_tight_union,
        test_fallback_when_extreme_unavailable,
        test_fallback_when_any_body_returns_false,
        test_fallback_when_extreme_outside_envelope,
        test_geometry_snapshot_fields_and_legacy_fallback,
    ]
    passed = 0
    for fn in tests:
        try:
            fn()
            print("PASS", fn.__name__)
            passed += 1
        except Exception as exc:  # noqa: BLE001
            print("FAIL", fn.__name__, repr(exc))
    print("ALL PASS regression_geometry_bbox_p2 (%d)" % passed if passed == len(tests)
          else "FAILED %d/%d" % (passed, len(tests)))
    return 0 if passed == len(tests) else 1


if __name__ == "__main__":
    sys.exit(main())