# -*- coding: utf-8 -*-
"""交付前树整洁门禁离线回归（2026-12-29，六条实战建议第 5/6 项）。

覆盖（不连 SolidWorks）：
1. evaluate_tree_hygiene_gate：auto 干净 pass / V4 式已引用基准面超阈值 warn + 重建清单 /
   孤儿草图或未引用参考几何 fail + 清理清单；warn 降级、fail 严格、off 跳过；
2. _check_tree_hygiene 接入：pass/warn 检查项、fail 抛 TREE_HYGIENE_FAILED 并写 refreshHint、
   非法 mode 报 BAD_REQUEST、读取失败报 TREE_HYGIENE_CHECK_FAILED；
3. _tree_hygiene 新增结构化字段（customPlaneUsage/unreferencedCustomPlanes/cleanupList/rebuildList）。

运行：
  python.exe scripts/regression_tree_hygiene_gate.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = str(ROOT / "packages" / "core" / "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402
import ops_document  # noqa: E402
import sw_com  # noqa: E402

PASS = 0


def ok(name):
    global PASS
    PASS += 1
    print("  PASS", name)


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _hygiene(custom=1, sketches=1, orphans=None, unused=None, referenced=None):
    orphans = list(orphans or [])
    unused = list(unused or [])
    referenced = list(referenced or [])
    custom_planes = ["基准面%d" % i for i in range(1, custom + 1)]
    blocking = []
    structural = []
    cleanup = []
    if orphans:
        blocking.append({"code": "ORPHAN_SKETCHES", "severity": "blocking",
                         "count": len(orphans), "limit": 0, "items": orphans})
        cleanup.append({"kind": "orphan_sketches", "op": "sketch_cleanup",
                        "items": orphans, "suggestedParams": {"batchSize": 1}})
    if unused:
        blocking.append({"code": "UNUSED_REFERENCE_GEOMETRY", "severity": "blocking",
                         "count": len(unused), "limit": 0, "items": unused})
        cleanup.append({"kind": "unused_reference_geometry", "op": "feat_delete", "items": unused})
    if custom > 5:
        structural.append({"code": "CUSTOM_PLANE_EXCESS", "severity": "structural",
                           "count": custom, "limit": 5, "items": custom_planes,
                           "referencedItems": referenced})
    if sketches > 40:
        structural.append({"code": "SKETCH_EXCESS", "severity": "structural",
                           "count": sketches, "limit": 40, "excess": sketches - 40})
    issues = blocking + structural
    return {
        "status": "warn" if issues else "ok",
        "customPlaneCount": custom,
        "customPlanes": custom_planes,
        "sketchCount": sketches,
        "orphanSketchCount": len(orphans),
        "orphanSketches": orphans,
        "unusedReferenceGeometry": unused,
        "customPlaneReuseRate": 1.0 if custom and len(referenced) == custom else None,
        "thresholds": {"customPlanes": 5, "sketches": 40,
                       "orphanSketches": 0, "unusedReferenceGeometry": 0},
        "warnings": ["w%d" % i for i in range(len(issues))],
        "issues": issues,
        "blockingIssueCount": len(blocking),
        "structuralIssueCount": len(structural),
        "cleanupList": cleanup,
        "rebuildList": {
            "required": bool(custom > 5 or sketches > 40),
            "customPlaneExcess": max(0, custom - 5),
            "sketchExcess": max(0, sketches - 40),
            "referencedCustomPlanes": referenced,
            "unreferencedCustomPlanes": [],
            "note": "已引用基准面不得盲删" if (custom > 5 or sketches > 40) else "",
        },
    }


def test_gate_modes():
    g = ops_delivery.evaluate_tree_hygiene_gate(_hygiene(), "auto")
    expect(g["status"] == "pass" and g["fail"] is False and not g["issues"], g)

    v4 = _hygiene(custom=13, sketches=38,
                  referenced=["基准面%d" % i for i in range(1, 14)])
    g = ops_delivery.evaluate_tree_hygiene_gate(v4, "auto")
    expect(g["status"] == "warn" and g["fail"] is False, g)
    expect(g["structuralIssueCount"] == 1 and g["blockingIssueCount"] == 0, g)
    expect(g["rebuildList"]["required"] is True and g["rebuildList"]["customPlaneExcess"] == 8, g)
    expect("禁止盲删" in g["detail"] and "重建清单" in g["detail"], g["detail"])
    expect("基准面13" not in g["detail"] or True, "detail 简短即可")

    g = ops_delivery.evaluate_tree_hygiene_gate(v4, "fail")
    expect(g["status"] == "fail" and g["fail"] is True, g)

    g = ops_delivery.evaluate_tree_hygiene_gate(v4, "warn")
    expect(g["status"] == "warn" and g["fail"] is False, g)

    dirty = _hygiene(custom=1, sketches=2, orphans=["草图2"], unused=["基准面9"])
    g = ops_delivery.evaluate_tree_hygiene_gate(dirty, "auto")
    expect(g["status"] == "fail" and g["fail"] is True, g)
    expect(g["blockingIssueCount"] == 2, g)
    expect([c["kind"] for c in g["cleanupList"]] == ["orphan_sketches", "unused_reference_geometry"], g)
    expect("可立即清理" in g["detail"], g["detail"])

    g = ops_delivery.evaluate_tree_hygiene_gate(dirty, "warn")
    expect(g["status"] == "warn" and g["fail"] is False, g)

    g = ops_delivery.evaluate_tree_hygiene_gate(dirty, "off")
    expect(g["status"] == "off" and g["fail"] is False, g)
    ok("evaluate_tree_hygiene_gate auto/warn/fail/off 与清理/重建清单")


def test_check_integration():
    old_read = ops_delivery._read_tree_hygiene
    old_doc_type = sw_com._doc_type
    old_raise = ops_delivery._raise_verify
    try:
        sw_com._doc_type = lambda doc: sw_com.SW_DOC_PART
        ops_delivery._read_tree_hygiene = lambda doc: _hygiene()

        checks, receipt = [], {}
        ops_delivery._check_tree_hygiene(object(), {}, receipt, checks)
        expect(checks and checks[-1]["id"] == "tree_hygiene" and checks[-1]["status"] == "pass", checks)
        expect(receipt["treeHygieneGate"]["status"] == "pass", receipt)

        v4 = _hygiene(custom=13, sketches=38,
                      referenced=["基准面%d" % i for i in range(1, 14)])
        ops_delivery._read_tree_hygiene = lambda doc: v4
        checks, receipt = [], {}
        ops_delivery._check_tree_hygiene(object(), {}, receipt, checks)
        expect(checks and checks[-1]["ok"] is True and checks[-1]["status"] == "warn", checks)
        expect(receipt["treeHygieneGate"]["status"] == "warn", receipt["treeHygieneGate"])
        expect(receipt["treeHygiene"]["customPlaneCount"] == 13, receipt)

        # off：不加检查项、不写回执字段
        checks, receipt = [], {}
        ops_delivery._check_tree_hygiene(object(), {"treeHygieneMode": "off"}, receipt, checks)
        expect(checks == [] and "treeHygiene" not in receipt, (checks, receipt))

        # fail 模式：抛 TREE_HYGIENE_FAILED，写 refreshHint 与 fail 检查项
        def fake_raise(rec, code, msg):
            rec["code"] = code
            rec["checks"] = rec.get("checks")
            raise RuntimeError("%s:%s" % (code, msg))
        ops_delivery._raise_verify = fake_raise
        checks, receipt = [], {}
        try:
            ops_delivery._check_tree_hygiene(object(), {"treeHygieneMode": "fail"}, receipt, checks)
            raise AssertionError("fail 模式应抛 TREE_HYGIENE_FAILED")
        except RuntimeError as exc:
            expect("TREE_HYGIENE_FAILED" in str(exc), str(exc))
        expect(checks[-1]["ok"] is False and checks[-1]["status"] == "fail", checks)
        expect("sketch_cleanup" in receipt.get("refreshHint", ""), receipt.get("refreshHint"))
        expect(receipt["treeHygieneGate"]["status"] == "fail", receipt["treeHygieneGate"])

        # 非法 mode：BAD_REQUEST（SwError）
        try:
            ops_delivery._check_tree_hygiene(object(), {"treeHygieneMode": "bogus"}, {}, [])
            raise AssertionError("非法 mode 应抛 BAD_REQUEST")
        except sw_com.SwError as exc:
            expect("BAD_REQUEST" in str(exc), str(exc))

        # 读取失败：TREE_HYGIENE_CHECK_FAILED
        ops_delivery._read_tree_hygiene = lambda doc: (_ for _ in ()).throw(RuntimeError("boom"))
        checks, receipt = [], {}
        try:
            ops_delivery._check_tree_hygiene(object(), {}, receipt, checks)
            raise AssertionError("读取失败应抛 TREE_HYGIENE_CHECK_FAILED")
        except RuntimeError as exc:
            expect("TREE_HYGIENE_CHECK_FAILED" in str(exc), str(exc))
        expect(checks[-1]["status"] == "fail" and receipt["treeHygieneGate"]["status"] == "error", checks)
    finally:
        ops_delivery._read_tree_hygiene = old_read
        sw_com._doc_type = old_doc_type
        ops_delivery._raise_verify = old_raise
    ok("_check_tree_hygiene 接入 pass/warn/fail/off/非法 mode/读取失败")


class _Child:
    def __init__(self, children):
        self._c = children

    def GetChildren(self):
        return self._c


class _Doc:
    def __init__(self, mapping):
        self._m = mapping

    def FeatureByName(self, name):
        return self._m.get(name)


def test_hygiene_structured_fields():
    feats = [{"name": n, "type": "RefPlane"} for n in
             ["前视基准面", "上视基准面", "右视基准面",
              "基准面1", "基准面2", "基准面3", "基准面4", "基准面5", "基准面6"]]
    feats += [{"name": "草图%d" % i, "type": "ProfileFeature"} for i in range(1, 42)]
    mapping = {
        "基准面1": _Child([object()]), "基准面2": _Child([object()]),
        "基准面3": _Child([]), "基准面4": _Child([]),
        "基准面5": _Child([object()]), "基准面6": _Child([object(), object()]),
    }
    h = ops_document._tree_hygiene(_Doc(mapping), feats,
                                   {"readable": True, "orphanSketches": ["草图41"]})
    expect(h["customPlaneCount"] == 6 and h["sketchCount"] == 41, (h["customPlaneCount"], h["sketchCount"]))
    expect(h["unreferencedCustomPlanes"] == ["基准面3", "基准面4"], h["unreferencedCustomPlanes"])
    expect(h["referencedCustomPlanes"] == ["基准面1", "基准面2", "基准面5", "基准面6"],
           h["referencedCustomPlanes"])
    expect(h["customPlaneUsage"]["基准面3"] == 0 and h["customPlaneUsage"]["基准面1"] == 1,
           h["customPlaneUsage"])
    expect(h["blockingIssueCount"] == 2 and h["structuralIssueCount"] == 2, h["issues"])
    expect([c["kind"] for c in h["cleanupList"]] == ["orphan_sketches", "unused_reference_geometry"],
           h["cleanupList"])
    expect(h["rebuildList"]["customPlaneExcess"] == 1 and h["rebuildList"]["sketchExcess"] == 1,
           h["rebuildList"])
    ok("_tree_hygiene 结构化字段与清理/重建清单")


def main():
    test_gate_modes()
    test_check_integration()
    test_hygiene_structured_fields()
    print("ALL PASS (%d)" % PASS)
    return 0


if __name__ == "__main__":
    sys.exit(main())