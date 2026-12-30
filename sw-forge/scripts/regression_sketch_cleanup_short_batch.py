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
        self.type_overrides = {}
        self.after_rollback = None


def _run(doc, args, *, clock=None):
    saved = {n: getattr(ops_aux, n) for n in
             ("_sw", "_target_doc", "_top_features", "_consumed_names",
              "_volume_mm3", "_doc_title", "_value")}
    saved_rollback = sw_com.rollback
    saved_monotonic = ops_aux.time.monotonic
    clock_fn = clock or (lambda: 0.0)

    def fake_rows(d):
        rows = [{"name": n, "type": d.type_overrides.get(n, "Cut"), "feat": None}
                for n in d.consumed]
        rows += [{"name": n, "type": d.type_overrides.get(n, "ProfileFeature"), "feat": None}
                 for n in d.sketches]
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
        if d.after_rollback is not None:
            d.after_rollback(d, removed)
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
    expect(out["deletedThisCall"] == 3, "deletedThisCall 应等于本次实际删除数: %r" % out)
    expect(out["batchCount"] == 3, "逐张短批应记 3 个批次: %r" % out)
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
    expect(out["deletedThisCall"] == 1 and out["batchCount"] == 1,
           "预算停止时应只记 1 个批次/1 张: %r" % out)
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


def test_batch_size_2_groups_and_receipts():
    doc = _Doc(["草图1", "草图2", "草图3", "草图4"], consumed=["凸台1"])
    out = _run(doc, {"doc": "t", "batchSize": 2})
    expect(doc.calls == [["草图1", "草图2"], ["草图3", "草图4"]],
           "batchSize=2 应按 2 张一批 rollback: %r" % doc.calls)
    expect(out["batchSize"] == 2 and out["shortBatch"] is True, "应回 batchSize=2")
    expect(out["deleted"] == ["草图1", "草图2", "草图3", "草图4"], "应全部删除: %r" % out["deleted"])
    expect(all(r["status"] == "deleted" and r["removed"] for r in out["results"]),
           "应逐张回 deleted: %r" % out["results"])
    expect(out["completedCount"] == 4 and out["remaining"] == [] and out["orphanCount"] == 0
           and out["partial"] is False, "完成后计数应正确: %r" % out)
    expect(out["batchId"].startswith("skclean-") and len(out["targetDigest"]) == 12
           and out["unusedReferenceGeometryCount"] is not None,
           "应回 batchId/targetDigest/未引用参考几何统计: %r" % out)


def test_referenced_or_non_sketch_skipped_before_delete():
    # 第 1 批删草图1 后，草图2 被标记为已消耗（引用）；第 3 张变成非草图。
    doc = _Doc(["草图1", "草图2", "草图3"], consumed=["凸台1"])
    calls = {"n": 0}

    def hook(d, removed):
        calls["n"] += 1
        if "草图1" in removed:
            d.consumed.add("草图2")
            d.type_overrides["草图3"] = "Cut"

    doc.after_rollback = hook
    out = _run(doc, {"doc": "t"})
    expect(doc.calls == [["草图1"]], "被引用/非草图目标不应被 rollback: %r" % doc.calls)
    by_name = {r["name"]: r for r in out["results"]}
    expect(by_name["草图2"]["status"] == "skipped"
           and by_name["草图2"]["skipReason"] == "referenced"
           and by_name["草图2"]["code"] == "REFERENCED_SKETCH",
           "引用草图应 skipped/referenced: %r" % by_name.get("草图2"))
    expect(by_name["草图3"]["status"] == "skipped"
           and by_name["草图3"]["skipReason"] == "notOrphan"
           and by_name["草图3"]["code"] == "NOT_SKETCH",
           "非草图应 skipped/notOrphan: %r" % by_name.get("草图3"))
    expect(out["deleted"] == ["草图1"] and "草图2" in doc.sketches and "草图3" in doc.sketches,
           "只能删草图1，不能误删引用/非草图: %r / %r" % (out["deleted"], doc.sketches))
    expect(out["completedCount"] == 3 and out["remaining"] == [] and out["partial"] is False,
           "skipped 不应留 remaining/partial: %r" % out)


def test_already_missing_sketch_skipped_idempotent():
    doc = _Doc(["草图1", "草图2"])

    def hook(d, removed):
        if "草图1" in removed and "草图2" in d.sketches:
            d.sketches.remove("草图2")  # 模拟外部/前序操作已把它带走

    doc.after_rollback = hook
    out = _run(doc, {"doc": "t"})
    expect(doc.calls == [["草图1"]], "已消失目标不应再 rollback: %r" % doc.calls)
    by_name = {r["name"]: r for r in out["results"]}
    expect(by_name["草图2"]["status"] == "skipped"
           and by_name["草图2"]["skipReason"] == "alreadyMissing"
           and by_name["草图2"]["code"] == "ALREADY_MISSING",
           "已消失目标应 skipped/alreadyMissing: %r" % by_name.get("草图2"))
    expect(out["deleted"] == ["草图1"] and out["remaining"] == [] and out["partial"] is False,
           "幂等跳过不应当剩余/部分: %r" % out)


def test_batch_size_and_budget_ms_validation():
    for bad in (0, 3, 2.5, True, "abc"):
        doc = _Doc(["草图1"])
        err = None
        try:
            _run(doc, {"doc": "t", "batchSize": bad})
        except Exception as exc:  # noqa: BLE001
            err = exc
        expect(err is not None and "BAD_REQUEST" in str(err) and "batchSize" in str(err),
               "非法 batchSize %r 应 BAD_REQUEST: %r" % (bad, err))
        expect(doc.calls == [], "非法 batchSize 不应删除: %r" % doc.calls)
    doc = _Doc(["草图1"])
    out = _run(doc, {"doc": "t", "budgetMs": 5000})
    expect(out["timeBudgetSec"] == 5.0, "budgetMs=5000 应换算 5s: %r" % out)
    for bad in (0, -1, 130001, True, "abc"):
        doc = _Doc(["草图1"])
        err = None
        try:
            _run(doc, {"doc": "t", "budgetMs": bad})
        except Exception as exc:  # noqa: BLE001
            err = exc
        expect(err is not None and "BAD_REQUEST" in str(err) and "budgetMs" in str(err),
               "非法 budgetMs %r 应 BAD_REQUEST: %r" % (bad, err))


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("PASS", name)
    print("ALL PASS regression_sketch_cleanup_short_batch (%d)" % len(tests))


if __name__ == "__main__":
    main()