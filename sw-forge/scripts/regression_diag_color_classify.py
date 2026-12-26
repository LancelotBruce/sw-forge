# -*- coding: utf-8 -*-
"""诊断色 vs 正式外观分类回归（verify_delivery / color_gate，不连 SolidWorks）。

覆盖 2026-12-26 圆盘提手座_v1 现场问题：
  - Hole Wizard 白色孔壁（[1,1,1]）不是诊断临时色，verify_delivery 不应阻断，
    应自动告警放行并在回包列出 faceIndex/bodyName/centerMm/areaMm2/color/source；
  - 诊断来源（sidecar active 或命中 diag_tint 固定调色板）仍阻断；
  - allow_color_override=true 仅作为调色板同色覆盖的显式正式外观豁免；
  - diag_clear 回包提示正式外观 save/rebuild 后会回来，不要反复清。

运行：
  python scripts/regression_diag_color_classify.py
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py",):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

# ops_diag/ops_delivery 依赖 sw_forge_runtime；离线用最小桩，避免起整台桥。
if "sw_forge_runtime" not in sys.modules:
    _rt = types.ModuleType("sw_forge_runtime")
    _rt._sw = lambda args: None
    _rt._target_doc = lambda sw, args: None
    _rt._need = lambda args, key: args.get(key)
    _rt._abs_path = lambda p: p
    _rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = _rt

import ops_delivery  # noqa: E402
import ops_diag  # noqa: E402
import sw_com  # noqa: E402

MM = sw_com.MM


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, code):
    try:
        fn()
    except sw_com.SwError as exc:
        expect(code in str(exc), "error %r missing %r" % (str(exc), code))
        return exc
    except Exception as exc:  # noqa: BLE001
        raise AssertionError("expected SwError %s, got %s: %s" % (code, type(exc).__name__, exc))
    raise AssertionError("expected SwError %s" % code)


class FakeFace:
    def __init__(self, material=None, center_mm=(10.0, 0.0, 0.0), area_mm2=100.0):
        self.material = material
        self.center_mm = center_mm
        self.area_mm2 = area_mm2

    def GetBox(self):
        cx, cy, cz = self.center_mm
        return [(cx - 5) * MM, (cy - 2) * MM, (cz - 1) * MM,
                (cx + 5) * MM, (cy + 2) * MM, (cz + 1) * MM]

    def GetArea(self):
        return self.area_mm2 * MM * MM

    def GetMaterialPropertyValues2(self, scope):
        return self.material


class FakeBody:
    def __init__(self, name, faces, material=None):
        self.Name = name
        self.faces = faces
        self.MaterialPropertyValues2 = material

    def GetFaces(self):
        return list(self.faces)


class FakeDoc:
    def __init__(self, bodies):
        self.bodies = bodies

    def GetType(self):
        return sw_com.SW_DOC_PART

    def GetBodies2(self, btype, visible):
        return self.bodies if btype == 0 else []


WHITE = (1.0, 1.0, 1.0, 1.0, 1.0, 0.25, 0.25, 0.0, 0.15)
GREEN_PALETTE = tuple(ops_diag._hex_to_rgb("#43A047")) + (1.0, 1.0, 0.25, 0.25, 0.0, 0.15)


def assert_detail(d, color, source, center=(10.0, 0.0, 0.0), area=100.0):
    expect(d.get("color") == color, "颜色应为 %s，实际 %r" % (color, d.get("color")))
    expect(d.get("source") == source, "source 应为 %s，实际 %r" % (source, d.get("source")))
    expect(d.get("diagnostic") is (source == "diagnostic"), "diagnostic 标志与 source 不一致")
    expect(d.get("bodyName") == "B1", "应带 bodyName")
    expect(d.get("centerMm") == list(center), "应带 centerMm")
    expect(d.get("areaMm2") == area, "应带 areaMm2")
    expect(d.get("faceIndex") is not None, "应带 faceIndex")
    expect(d.get("sourceReason"), "应带 sourceReason")


def with_tint(state):
    orig = ops_diag.active_tint
    ops_diag.active_tint = lambda doc: state
    return orig


def restore_tint(orig):
    ops_diag.active_tint = orig


def test_formal_white_auto_passes_with_details():
    orig_tint = with_tint(None)
    orig_store = ops_delivery._store_verify_receipt
    try:
        doc = FakeDoc([FakeBody("B1", [FakeFace(WHITE)])])
        st = ops_diag.color_state(doc)
        expect(st["overrideCount"] == 1 and st["formalCount"] == 1 and st["diagnosticCount"] == 0,
               "白色覆盖应归 formal：%r" % {k: st.get(k) for k in ("overrideCount", "formalCount", "diagnosticCount")})
        assert_detail(st["faceOverrideDetails"][0], "#FFFFFF", "formal")
        expect(st["faceOverrideDetails"][0].get("likelyFeatureAppearance") is True,
               "白色正式外观应标 likelyFeatureAppearance")

        gate = ops_diag.color_gate(doc, phase="capture")
        expect(gate["status"] == "bypass_formal" and gate["formalColors"] is True,
               "formal-only 出图门禁应自动告警放行：%r" % gate.get("status"))
        expect(gate["diagnosticColor"] is False, "不应误标 diagnosticColor")
        expect(any("Hole Wizard" in w or "正式外观" in w for w in gate.get("warnings") or []),
               "警告应说明正式外观/ Hole Wizard")

        receipt = {"ok": True, "verdict": "pass", "checks": []}
        checks = []
        ops_delivery._store_verify_receipt = lambda r: "fake-receipt.json"
        ops_delivery._check_diag_color(doc, receipt, checks, "memory", False)
        expect(receipt["verdict"] == "warn", "formal-only 交付核验应为 warn（不阻断）")
        row = next(c for c in checks if c["id"] == "diag_color_clean")
        expect(row["ok"] is True and row.get("status") == "warn", "diag_color_clean 应是 warn 通过")
        expect("非诊断外观覆盖" in (row.get("detail") or ""), "check detail 应说明非诊断外观")
        gate_rc = receipt["diagColorGate"]
        expect(gate_rc["formalCount"] == 1 and gate_rc["diagnosticCount"] == 0,
               "回执 gate 应带 formal/diagnostic 计数")
        expect(gate_rc["overrideDetails"][0]["color"] == "#FFFFFF", "回执应带颜色明细")
        expect(gate_rc["overrideDetails"][0]["centerMm"] == [10.0, 0.0, 0.0],
               "回执应带中心明细")
    finally:
        restore_tint(orig_tint)
        ops_delivery._store_verify_receipt = orig_store


def test_palette_and_tint_active_still_block():
    orig_tint = with_tint(None)
    orig_store = ops_delivery._store_verify_receipt
    try:
        doc = FakeDoc([FakeBody("B1", [FakeFace(GREEN_PALETTE)])])
        st = ops_diag.color_state(doc)
        expect(st["diagnosticCount"] == 1 and st["formalCount"] == 0,
               "调色板绿色应归 diagnostic")
        assert_detail(st["faceOverrideDetails"][0], "#43A047", "diagnostic")
        expect(st["faceOverrideDetails"][0].get("paletteName") == "green",
               "应标出命中调色板色名 green")

        expect_raises(lambda: ops_diag.color_gate(doc, phase="capture"), "DIAG_COLOR_RESIDUE")
        # allow_diag_color=true 允许内部拍带色图（不得交付）
        gate_diag = ops_diag.color_gate(doc, allow_diag_color=True, phase="capture")
        expect(gate_diag["status"] == "bypass_diagnostic" and gate_diag["diagnosticColor"] is True,
               "allow_diag_color 应走 bypass_diagnostic")
        # allow_color_override=true 作为正式配色的显式豁免
        gate_ov = ops_diag.color_gate(doc, allow_color_override=True, phase="capture")
        expect(gate_ov["status"] == "bypass_formal" and gate_ov["formalColors"] is True,
               "allow_color_override 应显式放行并留痕")
        expect(any("显式确认" in w for w in gate_ov.get("warnings") or []),
               "allow_color_override 放行应留显式确认说明")

        receipt = {"ok": True, "verdict": "pass", "checks": []}
        checks = []
        ops_delivery._store_verify_receipt = lambda r: "fake-receipt.json"
        exc = expect_raises(
            lambda: ops_delivery._check_diag_color(doc, receipt, checks, "memory", False),
            "DIAG_COLOR_RESIDUE")
        data = getattr(exc, "data", None) or {}
        expect(data.get("verdict") == "fail", "诊断色阻断回执 verdict=fail")
        fail_row = next(c for c in data.get("checks", []) if c["id"] == "diag_color_clean")
        expect(fail_row["ok"] is False and "颜色=#43A047" in (fail_row.get("detail") or ""),
               "失败明细应含颜色: %r" % fail_row.get("detail"))
        expect("Hole Wizard" in (fail_row.get("detail") or "") or "正式外观" in (fail_row.get("detail") or ""),
               "失败提示应区分正式外观")

        receipt2 = {"ok": True, "verdict": "pass", "checks": []}
        checks2 = []
        ops_delivery._check_diag_color(doc, receipt2, checks2, "memory", True)
        expect(receipt2["verdict"] == "warn", "调色板同色显式豁免应为 warn")
        row2 = next(c for c in checks2 if c["id"] == "diag_color_clean")
        expect(row2["ok"] is True and row2.get("status") == "warn",
               "allow_color_override=true 应 warn 放行")

        # sidecar active：即使白色覆盖也一律 diagnostic 阻断
        restore_tint(orig_tint)
        orig_tint = with_tint({"active": True, "path": "x"})
        doc2 = FakeDoc([FakeBody("B1", [FakeFace(WHITE)])])
        st2 = ops_diag.color_state(doc2)
        expect(st2["tintActive"] is True and st2["diagnosticCount"] == 1,
               "sidecar active 时白色也应归 diagnostic")
        assert_detail(st2["faceOverrideDetails"][0], "#FFFFFF", "diagnostic")
        expect_raises(lambda: ops_diag.color_gate(doc2, phase="capture"), "DIAG_TINT_ACTIVE")
        receipt3 = {"ok": True, "verdict": "pass", "checks": []}
        expect_raises(
            lambda: ops_delivery._check_diag_color(doc2, receipt3, [], "memory", False),
            "DIAG_TINT_ACTIVE")
    finally:
        restore_tint(orig_tint)
        ops_delivery._store_verify_receipt = orig_store


def test_body_override_and_diag_clear_note():
    orig_tint = with_tint(None)
    orig_sw = ops_diag._sw
    orig_target = ops_diag._target_doc
    orig_clear = ops_diag.clear_doc_tint
    try:
        body_mat = (0.2, 0.4, 0.6, 1.0, 1.0, 0.25, 0.25, 0.0, 0.15)
        doc = FakeDoc([FakeBody("B1", [FakeFace(None)], material=body_mat)])
        st = ops_diag.color_state(doc)
        expect(st["overrideCount"] == 1 and st["formalCount"] == 1,
               "非调色板体覆盖应归 formal：%r" % st)
        bd = st["bodyOverrideDetails"][0]
        expect(bd.get("kind") == "body" and bd.get("bodyName") == "B1",
               "体覆盖明细应带 kind/bodyName")
        expect(bd.get("source") == "formal" and bd.get("diagnostic") is False,
               "非调色板体覆盖应 formal")
        expect(bd.get("color") == "#336699", "体颜色应转 #RRGGBB：%r" % bd.get("color"))

        ops_diag._sw = lambda args: None
        ops_diag._target_doc = lambda sw, args: object()
        ops_diag.clear_doc_tint = lambda doc: {
            "title": "T.SLDPRT", "path": "C:/tmp/T.SLDPRT",
            "clean": True, "facesWithOverrideBefore": 3, "bodiesWithOverrideBefore": 0,
            "facesTotal": 10, "bodiesTotal": 1, "remainingFaces": 0, "remainingBodies": 0,
            "remainingOverrideCount": 0, "stateCleared": True, "stateFile": "state.json",
            "stateError": None, "errors": [],
        }
        out = ops_diag.diag_clear({"doc": "T"})
        expect(out.get("ok") is True and out.get("clean") is True, "diag_clear 应成功")
        note = out.get("persistenceNote") or ""
        expect("Hole Wizard" in note and "formal" in note and "不要反复 diag_clear" in note,
               "diag_clear 应提示正式外观 rebuild 会恢复: %r" % note)
    finally:
        restore_tint(orig_tint)
        ops_diag._sw = orig_sw
        ops_diag._target_doc = orig_target
        ops_diag.clear_doc_tint = orig_clear


def main():
    test_formal_white_auto_passes_with_details()
    test_palette_and_tint_active_still_block()
    test_body_override_and_diag_clear_note()
    print("PASS regression_diag_color_classify: formal白色告警放行 / 诊断调色板与sidecar阻断 / 明细字段 / diag_clear提示")


if __name__ == "__main__":
    main()