# -*- coding: utf-8 -*-
"""离线回归：已有修饰特征时按 edge_index 选倒角/圆角的稳定性提示与失败诊断。

壳体_v5.1 实测：追加修饰特征后边表重建，旧 edge_index 可能漂移（edge83 建 C1
倒角失败，改 persistent_ref 6/6 成功）。这里锁定：
  1. 特征树已有倒角/圆角时，索引选边成功回执带 indexStabilityWarning；
  2. 索引选边失败时 data 带 existingModifiers / indexStabilityHint，
     edgeFailures[].edgeIdentity 带边长/中点/曲线/邻面，重试计划不再建议旧索引，
     而是标记 requiresFreshPersistentRef=true。

用法：
    python.exe scripts\\regression_v51_edge_index_stability.py
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py", "packages/feature/py", "scripts"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

import regression_fillet_edge_preflight as _fp  # noqa: F401,E402  (装 sw_forge_runtime 假模块)
import forge_fakes as fakes  # noqa: E402
import ops_feature  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


BOX = (-6.0, -6.0, -3.0, 6.0, 6.0, 3.0)


def _doc_with_modifiers():
    body = fakes.Body(edges=[
        fakes.Edge(index=0, label="inner", length_mm=10.0,
                   start_mm=(0.0, -5.0, 0.0), end_mm=(0.0, 5.0, 0.0), adjacent_faces=[]),
        fakes.Edge(index=1, label="outer", length_mm=10.0,
                   start_mm=(4.0, -5.0, 0.0), end_mm=(4.0, 5.0, 0.0), adjacent_faces=[]),
    ], is_solid=True, box_mm=BOX)
    doc = fakes.Doc(kind="part", title="壳体_v5.1假件", bodies=[body], box_mm=BOX)
    doc._append_feature(fakes.Feature("圆角1", "Fillet"))
    doc._append_feature(fakes.Feature("倒角1", "Chamfer"))
    return doc


def test_success_warning_when_index_used_with_existing_modifiers():
    doc = _doc_with_modifiers()
    out = ops_feature.feat_chamfer({"doc": doc, "width_mm": 1.0, "edge_indices": [0, 1]})
    expect(out.get("edgesSelected") == 2, "应成功选中 2 条边：%s" % out)
    warn = out.get("indexStabilityWarning") or ""
    expect("persistent_ref" in warn and "漂移" in warn,
           "已有修饰特征时索引选边应给出漂移提示：%r" % warn)
    expect(any(m.get("name") == "倒角1" for m in out.get("existingModifiers") or []),
           "回执应列出已有修饰特征：%s" % out.get("existingModifiers"))


def test_failure_diagnostics_and_no_stale_index_retry():
    doc = _doc_with_modifiers()
    fm = doc.FeatureManager
    fm.InsertFeatureChamfer = lambda *a, **k: None  # 模拟返回空
    err = None
    try:
        ops_feature.feat_chamfer({"doc": doc, "width_mm": 1.0, "edge_indices": [0, 1]})
    except Exception as exc:  # noqa: BLE001
        err = exc
    expect(err is not None and "CHAMFER_FAILED" in str(err), "应抛 CHAMFER_FAILED：%r" % err)
    data = getattr(err, "data", None) or {}
    expect(data.get("existingModifiers"), "data 应带 existingModifiers：%s" % data)
    hint = data.get("indexStabilityHint") or ""
    expect("persistent_ref" in hint and "edge_index" in hint,
           "data 应带 indexStabilityHint：%r" % hint)
    failures = data.get("edgeFailures") or []
    expect(failures, "应带 edgeFailures")
    ident = failures[0].get("edgeIdentity") or {}
    expect(ident.get("lengthMm") == 10.0 and ident.get("midpointMm"),
           "edgeIdentity 应带边长与中点：%s" % ident)
    expect(failures[0].get("edge", {}).get("edgeIndex") == 0,
           "edge 应回边索引而非选择序号：%s" % failures[0].get("edge"))
    plan = data.get("singleEdgeRetryPlan") or []
    expect(plan and all(p.get("requiresFreshPersistentRef") is False for p in plan),
           "失败回滚后应直接把当前边转成 persistent_ref 单边重试参数：%s" % plan)
    suggested = [((p.get("suggestedArgs") or {}).get("edges") or [{}])[0] for p in plan]
    expect(all(isinstance(e.get("persistent_ref"), str) and e.get("persistent_ref")
               and "edge_index" not in e for e in suggested),
           "重试建议应带 persistent_ref 而不是旧的 edge_index：%s" % plan)
    expect("边长=10.00mm" in str(err) and "边索引0" in str(err),
           "错误消息应带边身份（索引/边长/中点）：%s" % str(err))


def main():
    tests = [
        test_success_warning_when_index_used_with_existing_modifiers,
        test_failure_diagnostics_and_no_stale_index_retry,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("PASS 已有修饰特征时 edge_index 漂移提示与失败诊断")


if __name__ == "__main__":
    main()
