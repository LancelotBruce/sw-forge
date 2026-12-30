# -*- coding: utf-8 -*-
"""大网格诊断着色门禁回归（不连 SolidWorks）。

覆盖 2026-12-31 capture 300s 超时根因：16 万面 STL 导入件在 capture 前
color_gate 逐面扫材质覆盖，GetFaces/GetMaterialPropertyValues2 逐面 COM
调用耗尽预算。修复为大网格只扫体级覆盖并标记 faceScanSkipped。

覆盖：
  1. 超上限网格：不调用 GetFaces、返回 faceScanSkipped/faces/limit，gate 放行但带大网格警告；
  2. 超上限网格 + 体级调色板覆盖：仍能识别 diagnostic 并阻断，且不调用 GetFaces；
  3. 小网格：faceScanSkipped=False，面级诊断色仍被识别（不降级误放）；
  4. verify_delivery 的 diag_color_clean 在跳过逐面扫描时记 warn，不冒充完整通过。

运行：
  python.exe scripts/regression_diag_color_large_mesh.py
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

if "sw_forge_runtime" not in sys.modules:
    _rt = types.ModuleType("sw_forge_runtime")
    _rt._sw = lambda args: None
    _rt._target_doc = lambda sw, args: None
    _rt._need = lambda args, key: args.get(key)
    _rt._abs_path = lambda p: p
    _rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = _rt

import forge_fakes as fakes  # noqa: E402
import ops_delivery  # noqa: E402
import ops_diag  # noqa: E402
import sw_com  # noqa: E402

expect = fakes.expect

GREEN_PALETTE = tuple(ops_diag._hex_to_rgb("#43A047")) + (1.0, 1.0, 0.25, 0.25, 0.0, 0.15)
WHITE_FORMAL = (1.0, 1.0, 1.0, 1.0, 1.0, 0.25, 0.25, 0.0, 0.15)


class CountingBody(fakes.Body):
    """记录 GetFaces 调用次数：大网格路径绝不允许走逐面枚举。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.getfaces_calls = 0

    def GetFaces(self):
        self.getfaces_calls += 1
        return super().GetFaces()


def part_doc(bodies):
    return fakes.part_doc(title="T-large-color",
                          box_mm=(0.0, 0.0, 0.0, 20.0, 20.0, 100.0),
                          solid_bodies=len(bodies), planes=False, bodies=bodies)


def with_tint(state):
    orig = ops_diag.active_tint
    ops_diag.active_tint = lambda doc: state
    return orig


def expect_raises(fn, code):
    try:
        fn()
    except sw_com.SwError as exc:
        expect(code in str(exc), "error %r missing %r" % (str(exc), code))
        return exc
    raise AssertionError("expected SwError %s" % code)


def test_large_mesh_skips_face_scan():
    orig = with_tint(None)
    try:
        body = CountingBody(name="BigMesh", faces=[], face_count=162924)
        doc = part_doc([body])
        st = ops_diag.color_state(doc)
        expect(st["faceScanSkipped"] is True, "大网格应标记 faceScanSkipped：%r" % st)
        expect(st["faces"] == 162924, "应回报总面数 162924：%r" % st.get("faces"))
        expect(st["faceScanLimit"] == ops_diag.DIAG_MAX_FACE_SCAN,
               "应回报上限：%r" % st.get("faceScanLimit"))
        expect(body.getfaces_calls == 0, "大网格不应调用 GetFaces，实际 %d 次" % body.getfaces_calls)
        expect(st["clean"] is True and st["overrideCount"] == 0, "无覆盖应 clean：%r" % st)

        gate = ops_diag.color_gate(doc, phase="capture")
        expect(gate["status"] == "clean" and gate["clean"] is True, "应放行：%r" % gate)
        expect(gate.get("faceScanSkipped") is True, "gate 应透传 faceScanSkipped")
        expect(any("大网格" in w for w in gate.get("warnings") or []),
               "gate 应带大网格跳过逐面扫描警告：%r" % gate.get("warnings"))
    finally:
        ops_diag.active_tint = orig


def test_large_mesh_body_palette_still_blocks():
    orig = with_tint(None)
    try:
        body = CountingBody(name="BigMesh", faces=[], face_count=162924,
                            material=GREEN_PALETTE)
        doc = part_doc([body])
        st = ops_diag.color_state(doc)
        expect(st["faceScanSkipped"] is True, "体覆盖大网格仍应走体级扫描")
        expect(st["diagnosticCount"] == 1 and st["overrideCount"] == 1,
               "体级调色板覆盖应识别为 diagnostic：%r" % st)
        expect(body.getfaces_calls == 0, "有体覆盖时也不应调用 GetFaces")
        out = expect_raises(lambda: ops_diag.color_gate(doc, phase="capture"),
                            "DIAG_COLOR_RESIDUE")
        expect("BigMesh" in str(out), "阻断信息应带体名：%s" % out)
    finally:
        ops_diag.active_tint = orig


def test_large_mesh_body_formal_warns():
    orig = with_tint(None)
    try:
        body = CountingBody(name="BigMesh", faces=[], face_count=162924,
                            material=WHITE_FORMAL)
        doc = part_doc([body])
        gate = ops_diag.color_gate(doc, phase="capture")
        expect(gate["status"] == "bypass_formal", "体级正式外观应告警放行：%r" % gate)
        expect(any("大网格" in w for w in gate.get("warnings") or []),
               "formal 放行也应带大网格跳过警告：%r" % gate.get("warnings"))
        expect(body.getfaces_calls == 0, "体级 formal 不应调用 GetFaces")
    finally:
        ops_diag.active_tint = orig


def test_small_mesh_face_scan_still_runs():
    orig = with_tint(None)
    try:
        face = fakes.Face(material=GREEN_PALETTE, area_mm2=100.0,
                          box_mm=(5, -2, -1, 15, 2, 1))
        body = CountingBody(name="Small", faces=[face], face_count=1)
        doc = part_doc([body])
        st = ops_diag.color_state(doc)
        expect(st["faceScanSkipped"] is False, "小网格不应跳过逐面扫描")
        expect(st["diagnosticCount"] == 1, "小网格面级诊断色应被识别：%r" % st)
        expect(body.getfaces_calls >= 1, "小网格应正常调用 GetFaces")
        expect_raises(lambda: ops_diag.color_gate(doc, phase="capture"), "DIAG_COLOR_RESIDUE")
    finally:
        ops_diag.active_tint = orig


def test_verify_delivery_large_mesh_warns():
    orig = with_tint(None)
    orig_store = ops_delivery._store_verify_receipt
    try:
        ops_delivery._store_verify_receipt = lambda r: "fake-receipt.json"
        body = CountingBody(name="BigMesh", faces=[], face_count=162924)
        doc = part_doc([body])
        receipt = {"ok": True, "verdict": "pass", "checks": []}
        checks = []
        ops_delivery._check_diag_color(doc, receipt, checks, "memory", False)
        expect(receipt["verdict"] == "warn", "跳过逐面扫描时 verify 应记 warn：%r" % receipt["verdict"])
        row = next(c for c in checks if c["id"] == "diag_color_clean")
        expect(row["ok"] is True and row.get("status") == "warn", "diag_color_clean 应为 warn：%r" % row)
        expect("跳过逐面" in (row.get("detail") or ""), "detail 应说明跳过逐面扫描：%r" % row)
        expect(receipt["diagColorGate"]["faceScanSkipped"] is True,
               "回执 gate 应标 faceScanSkipped")
        expect(body.getfaces_calls == 0, "verify 大网格不应调用 GetFaces")
    finally:
        ops_diag.active_tint = orig
        ops_delivery._store_verify_receipt = orig_store


def main():
    test_large_mesh_skips_face_scan()
    test_large_mesh_body_palette_still_blocks()
    test_large_mesh_body_formal_warns()
    test_small_mesh_face_scan_still_runs()
    test_verify_delivery_large_mesh_warns()
    print("PASS regression_diag_color_large_mesh: 大网格跳过逐面扫描 / 体级覆盖不放过 / 小网格照常扫描 / verify warn")


if __name__ == "__main__":
    main()
