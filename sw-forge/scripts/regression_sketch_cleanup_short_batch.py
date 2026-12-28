"""回归：sketch_cleanup 逐张短批清理 / 时间预算安全停止（离线）。

背景：2026-12-28 第三步实机验收发现 feat_delete cleanup_orphans 已按短批逐项删，
但独立 sketch_cleanup 仍一次性 rollback(doc, orphans)；壳体_v4 曾积 16 张孤儿草图，
整批删可能重演 >180s 被桥杀子进程。本脚本验证 sketch_cleanup 改为 batchSize=1、
逐项回执、预算到点安全停止、非法预算写前拒绝。
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "packages" / "core" / "py"
FEATURE = ROOT / "packages" / "feature" / "py"
for p in (str(CORE), str(FEATURE)):
    if p not in sys.path:
        sys.path.insert(0, p)

if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._sw = lambda *a, **k: None
    rt._target_doc = lambda *a, **k: None
    rt._need = lambda *a, **k: None
    rt._abs_path = lambda p: p
    rt._extension_save_as = lambda *a, **k: None
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import sw_com  # noqa: E402
import ops_aux  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _Doc:
    def __init__(self, sketches, consumed=()):
        self.sketches = list(sketches)
        self.consumed = set(consumed)
        self.calls = []
        self.behavior = {}


def _run(doc, args, *, clock=None):
    saved = {n: getattr(ops_aux, n) for n in
             ("_sw", "_target_doc", "_top_features", "_consumed_names",
              "_volume_mm3", "_doc_title", "_value")}
    saved_rollback = sw_com.rollback
    saved_monotonic = ops_aux.time.monotonic
    clock_fn = clock or (lambda: 0.0)

    def fake_rows(d):
        rows = [{"name": n, "type": "Cut", "feat": None} for n in d.consumed]
        rows += [{"name": n, "type": "ProfileFeature", "feat": None} for n in d.sketches]
        return rows

    def fake_rollback(d, names):
        d.calls.append(list(names))
        removed = []
        for name in list(names):
            if name not in d.sketches:
                continue
            beh = d.behavior.get(name)
            if beh == "block":
                continue
            if beh == "raise":
                raise RuntimeError("COM boom")
            d.sketches.remove(name)
            removed.append(name)
        return removed

    try:
        ops_aux._sw = lambda a: object()
        ops_aux._target_doc = lambda sw, a: doc
        ops_aux._top_features = fake_rows
        ops_aux._consumed_names = lambda d: set(d.consumed)
        ops_aux._volume_mm3 = lambda d: 1234.5
        ops_aux._doc_title = lambda d: "测试文档"
        ops_aux._value = lambda d, name, *a: 1 if name == "GetType" else None
        sw_com.rollback = fake_rollback
        ops_aux.time.monotonic = clock_fn
        return ops_aux.sketch_cleanup(args)
    finally:
        for n, v in saved.items():
            setattr(ops_aux, n, v)
        sw_com.rollback = saved_rollback
        ops_aux.time.monotonic = saved_monotonic


def test_cleanup_short_batch_per_sketch():
    doc = _Doc(["草图1", "草图2", "草图3"], consumed=["凸台1"])
    out = _run(doc, {"doc": "t"})
    expect(doc.calls == [["草图1"], ["草图2"], ["草图3"]],
           "应逐张短批调用 rollback: %r" % doc.calls)
    expect(out["shortBatch"] is True and out["batchSize"] == 1, "应标短批")
    expect(out["deleted"] == ["草图1", "草图2", "草图3"], "应全部删除: %r" % out)
    expect(out["orphanSketches"] == [] and out["remaining"] == [], "清完 orphanSketches 应为空")
    expect(len(out["results"]) == 3 and all(r["removed"] for r in out["results"]),
           "results 应逐项 removed=True: %r" % out["results"])
    expect(out["stoppedEarly"] is False and out["partial"] is False, "不应标停止")


def test_cleanup_time_budget_safe_stop():
    doc = _Doc(["草图1", "草图2", "草图3"], consumed=["凸台1"])
    ticks = {"v": 0.0}

    def clock():
        ticks["v"] += 10.0
        return ticks["v"]

    out = _run(doc, {"doc": "t", "time_budget_s": 15}, clock=clock)
    expect(doc.calls == [["草图1"]], "预算内只应删第一张: %r" % doc.calls)
    expect(out["stoppedEarly"] is True and out["partial"] is True, "应标停止/部分: %r" % out)
    expect(out["stopReason"] == "time_budget", "stopReason 应为 time_budget")
    expect(out["deleted"] == ["草图1"], "已删应只列草图1: %r" % out)
    expect(out["pending"] == ["草图2", "草图3"], "pending 应为剩余两张: %r" % out)
    expect(out["orphanSketches"] == ["草图2", "草图3"], "orphanSketches 应回读剩余两张")
    expect("安全停止" in out.get("message", ""), "message 应说明安全停止")


def test_cleanup_failure_raises_cleanup_failed():
    doc = _Doc(["草图1", "草图2"])
    doc.behavior["草图2"] = "block"
    err = None
    try:
        _run(doc, {"doc": "t"})
    except Exception as exc:  # noqa: BLE001
        err = exc
    expect(err is not None and "CLEANUP_FAILED" in str(err) and "草图2" in str(err),
           "删不掉应报 CLEANUP_FAILED: %r" % err)
    expect(doc.calls == [["草图1"], ["草图2"]], "仍应逐张尝试: %r" % doc.calls)


def test_dry_run_and_no_orphans_no_rollback():
    doc = _Doc(["草图1"], consumed=["凸台1"])
    out = _run(doc, {"doc": "t", "dry_run": True})
    expect(doc.calls == [] and out["orphanSketches"] == ["草图1"], "dry_run 不应删: %r" % out)
    doc2 = _Doc([], consumed=["凸台1", "草图1"])
    out2 = _run(doc2, {"doc": "t"})
    expect(doc2.calls == [] and out2["orphanSketches"] == [], "无孤儿不应调用 rollback")


def test_invalid_budget_rejected_before_delete():
    for bad in (True, 0, -1, "abc", 131):
        doc = _Doc(["草图1"])
        err = None
        try:
            _run(doc, {"doc": "t", "time_budget_s": bad})
        except Exception as exc:  # noqa: BLE001
            err = exc
        expect(err is not None and "BAD_REQUEST" in str(err) and "time_budget_s" in str(err),
               "非法预算 %r 应 BAD_REQUEST: %r" % (bad, err))
        expect(doc.calls == [], "非法预算不应删任何草图: %r" % doc.calls)


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("PASS", name)
    print("ALL PASS regression_sketch_cleanup_short_batch (%d)" % len(tests))


if __name__ == "__main__":
    main()