"""P1 回归：feat_delete 短批删除 / 逐项回执 / 时间预算安全停止 / 孤儿草图清理（离线）。

背景（2026-12-28 壳体_v4 实战）：feat_delete 一次传 8 个特征名，单次 rollback 连删
超 180s 被桥杀子进程，结果未知且特征未删；单删可完成但不自动清源草图/孤儿。
覆盖：
1. 逐特征短批删除并逐项返回 {name, removed, elapsed, elapsedMs, error}；
2. with_sketch：父特征先删、级联带走源草图，源草图记为 removedByCascade；
3. 某特征删不掉：标 removed=False/error，blocked 单列，不冒充 removed；
4. 达到 time_budget_s：安全停止（stoppedEarly/partial/pending），剩余特征仍在树里；
5. cleanup_orphans=true：删后自动清孤儿草图并回读 orphanSketches=[]；
6. cleanup_orphans=false：回读并列出删后残留 orphanSketches；
7. dry_run 返回当前 orphanSketches 且不动树；
8. time_budget_s 非法（布尔/0/超 130）写前 BAD_REQUEST。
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
import ops_feature  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _FeatRow:
    def __init__(self, name, type_name, subs=None):
        self.Name = name
        self._type = type_name
        self._subs = subs or []

    def GetTypeName2(self):
        return self._type

    def GetFirstSubFeature(self):
        return self._subs[0] if self._subs else None

    def GetNextSubFeature(self):
        return None


class _Doc:
    def __init__(self, tree, orphans=None, rollback_behavior=None):
        self.tree = dict(tree)
        self.orphans = list(orphans or [])
        self.rollback_behavior = rollback_behavior or {}
        self.rollback_calls = []
        self.rollback_groups = []


def _with_patches(fn, doc, *, clock=None, sketch_bounds_fn=None):
    saved = {n: getattr(ops_feature, n) for n in
             ("_sw", "_target_doc", "_find_feature", "_feature_count",
              "_geom_snapshot", "_clear_selection", "_DELETE_CLOCK")}
    saved_rollback = sw_com.rollback
    saved_bounds = sw_com.sketch_bounds
    clock_fn = clock or (lambda: 0.0)

    def fake_find(d, name):
        return d.tree.get(name)

    def fake_rollback(d, seq):
        d.rollback_groups.append(list(seq))
        d.rollback_calls.extend(list(seq))
        removed = []
        # 模拟 sw_read.rollback：内部倒序；这里通常只传一个名字
        for name in reversed(list(seq)):
            if name not in d.tree:
                continue
            behavior = d.rollback_behavior.get(name)
            if behavior == "block":
                continue
            feat = d.tree.pop(name)
            removed.append(name)
            if name in d.orphans:
                d.orphans.remove(name)
            for sub in getattr(feat, "_subs", []) or []:
                sub_name = getattr(sub, "Name", None)
                if sub_name and sub_name in d.tree:
                    d.tree.pop(sub_name, None)
                if sub_name in d.orphans:
                    d.orphans.remove(sub_name)
        return removed

    try:
        ops_feature._sw = lambda a: object()
        ops_feature._target_doc = lambda sw, a: doc
        ops_feature._find_feature = fake_find
        ops_feature._feature_count = lambda d: len(d.tree)
        ops_feature._geom_snapshot = lambda d: {"volume_mm3": 1000.0, "solidCount": 1}
        ops_feature._clear_selection = lambda d: None
        ops_feature._DELETE_CLOCK = clock_fn
        sw_com.rollback = fake_rollback
        sw_com.sketch_bounds = sketch_bounds_fn or (
            lambda d: {"readable": True, "orphanSketches": list(d.orphans)})
        return fn()
    finally:
        for n, v in saved.items():
            setattr(ops_feature, n, v)
        sw_com.rollback = saved_rollback
        sw_com.sketch_bounds = saved_bounds


def _run_feat_delete(doc, args, **kw):
    return _with_patches(lambda: ops_feature.feat_delete(args), doc, **kw)


def test_per_item_results_and_batch_order():
    tree = {
        "切除1": _FeatRow("切除1", "Cut"),
        "切除2": _FeatRow("切除2", "Cut"),
        "切除3": _FeatRow("切除3", "Cut"),
        "草图1": _FeatRow("草图1", "ProfileFeature"),
        "草图2": _FeatRow("草图2", "ProfileFeature"),
    }
    doc = _Doc(tree)
    out = _run_feat_delete(doc, {"names": ["切除1", "切除2", "切除3", "草图1"]})
    expect(doc.rollback_calls == ["草图1", "切除3", "切除2", "切除1"],
           "应按倒序逐项调用 rollback 单特征: %r" % doc.rollback_calls)
    expect(out["removed"] == ["切除1", "切除2", "切除3", "草图1"], "removed 不完整: %r" % out["removed"])
    expect(out["blocked"] == [] and out["missing"] == [], "blocked/missing 应为空: %r" % out)
    results = out.get("results") or []
    expect(len(results) == 4, "results 应逐项 4 条: %r" % results)
    for r in results:
        expect(set(("name", "removed", "elapsed", "elapsedMs", "error")) <= set(r),
               "逐项结果缺字段: %r" % r)
        expect(r["removed"] is True and r["error"] is None, "逐项应为成功: %r" % r)
    expect(out.get("shortBatch") is True and out.get("batchSize") == 1,
           "应标明短批/批大小 1: %r" % out)
    expect("orphanSketches" in out and out["orphanSketches"] is not None,
           "应回读 orphanSketches: %r" % out)


def test_with_sketch_cascade_marked():
    sk = _FeatRow("草图5", "ProfileFeature")
    feat = _FeatRow("凸台-拉伸9", "Extrusion", subs=[sk])
    doc = _Doc({"凸台-拉伸9": feat, "草图5": sk})
    out = _run_feat_delete(doc, {"names": ["凸台-拉伸9"], "with_sketch": True})
    expect(doc.rollback_calls == ["凸台-拉伸9"], "父特征先删即可，源草图应级联: %r" % doc.rollback_calls)
    expect(out["removedSourceSketches"] == ["草图5"], "源草图应记为已删: %r" % out)
    expect(out["sourceSketchesRemaining"] == [], "源草图不应残留")
    by_name = {r["name"]: r for r in out["results"]}
    expect(by_name["凸台-拉伸9"]["removed"] is True, "父特征应成功")
    expect(by_name["草图5"]["removed"] is True and by_name["草图5"]["removedByCascade"] is True,
           "级联带走源草图应标 removedByCascade: %r" % by_name)


def test_blocked_item_does_not_fake_success():
    tree = {"切除1": _FeatRow("切除1", "Cut"), "切除2": _FeatRow("切除2", "Cut")}
    doc = _Doc(tree, rollback_behavior={"切除2": "block"})
    out = _run_feat_delete(doc, {"names": ["切除1", "切除2"]})
    expect(out["removed"] == ["切除1"] and out["blocked"] == ["切除2"],
           "删不掉的应进 blocked: %r" % out)
    by_name = {r["name"]: r for r in out["results"]}
    expect(by_name["切除2"]["removed"] is False and by_name["切除2"]["error"],
           "失败项应有 error: %r" % by_name["切除2"])
    expect("切除2" in doc.tree, "失败项应仍在树里")


def test_time_budget_stops_early_with_pending():
    tree = {n: _FeatRow(n, "Cut") for n in ("切除1", "切除2", "切除3", "切除4")}
    doc = _Doc(tree)
    # 每次读时钟 +1：started=1，第 1 项预算检查 2-1=1 < 2.5 放行；t0=3 after=4；
    # 第 2 项检查 5-1=4 >= 2.5 → 到预算停下
    ticks = {"v": 0.0}

    def clock():
        ticks["v"] += 1.0
        return ticks["v"]

    out = _run_feat_delete(
        doc, {"names": ["切除1", "切除2", "切除3", "切除4"], "time_budget_s": 2.5}, clock=clock)
    expect(out["stoppedEarly"] is True and out["partial"] is True,
           "应标记安全停止/部分完成: %r" % out)
    expect(out["stopReason"] == "time_budget", "stopReason 应为 time_budget: %r" % out)
    expect(out["removed"] == ["切除4"], "预算内只应删掉倒序第一项（切除4）: %r" % out)
    expect(out["blocked"] == [], "未尝试的 pending 不应误报 blocked: %r" % out)
    expect(set(out["pending"]) == {"切除1", "切除2", "切除3"}, "pending 名单不对: %r" % out["pending"])
    expect(set(doc.tree) == {"切除1", "切除2", "切除3"}, "剩余项应保留在树里: %r" % list(doc.tree))
    expect("安全停止" in out.get("message", ""), "message 应说明安全停止: %r" % out.get("message"))


def test_cleanup_orphans_removes_and_reports_empty():
    tree = {
        "切除1": _FeatRow("切除1", "Cut"),
        "草图9": _FeatRow("草图9", "ProfileFeature"),
        "草图10": _FeatRow("草图10", "ProfileFeature"),
    }
    doc = _Doc(tree, orphans=["草图9", "草图10"])
    out = _run_feat_delete(doc, {"names": ["切除1"], "cleanup_orphans": True})
    expect(out["removed"] == ["切除1"], "特征应删除")
    expect(sorted(out["removedOrphanSketches"]) == ["草图10", "草图9"],
           "孤儿草图应被清理: %r" % out["removedOrphanSketches"])
    expect(out["orphanSketches"] == [] and out["orphanSketchesRemaining"] == [],
           "清理后回读 orphanSketches 应为空: %r" % out.get("orphanSketches"))
    expect(sorted(doc.orphans) == [], "假文档孤儿集合应清空: %r" % doc.orphans)
    kinds = {r["kind"] for r in out["results"]}
    expect("orphanSketch" in kinds, "逐项 results 应含 orphanSketch: %r" % out["results"])


def test_orphans_not_cleaned_by_default_but_listed():
    tree = {"切除1": _FeatRow("切除1", "Cut"), "草图9": _FeatRow("草图9", "ProfileFeature")}
    doc = _Doc(tree, orphans=["草图9"])
    out = _run_feat_delete(doc, {"names": ["切除1"]})
    expect(out["orphanSketches"] == ["草图9"] and out["removedOrphanSketches"] == [],
           "默认不删孤儿，但应回读列出: %r" % out)
    expect("草图9" in doc.tree and "草图9" in doc.orphans, "默认不应动孤儿草图")
    expect("orphanSketches" in out and out.get("orphanSketchCount") == 1,
           "应回 orphanSketchCount: %r" % out)


def test_dry_run_reports_orphans_without_changes():
    tree = {"切除1": _FeatRow("切除1", "Cut"), "草图9": _FeatRow("草图9", "ProfileFeature")}
    doc = _Doc(tree, orphans=["草图9"])
    out = _run_feat_delete(doc, {"names": ["切除1"], "dry_run": True})
    expect(out["dryRun"] is True and out["orphanSketches"] == ["草图9"],
           "dry_run 应返回当前 orphanSketches: %r" % out)
    expect(set(doc.tree) == {"切除1", "草图9"} and doc.orphans == ["草图9"],
           "dry_run 不应改动树: %r / %r" % (list(doc.tree), doc.orphans))


def test_invalid_time_budget_rejected():
    for bad in (True, 0, -1, "abc", 131):
        err = None
        try:
            doc = _Doc({"切除1": _FeatRow("切除1", "Cut")})
            _run_feat_delete(doc, {"names": ["切除1"], "time_budget_s": bad})
        except Exception as exc:  # noqa: BLE001
            err = exc
        expect(err is not None and "BAD_REQUEST" in str(err) and "time_budget_s" in str(err),
               "非法预算 %r 应 BAD_REQUEST: %r" % (bad, err))


def test_batch_size_2_groups_and_stable_batch_id():
    tree = {n: _FeatRow(n, "Cut") for n in ("切除1", "切除2", "切除3", "切除4")}
    doc = _Doc(tree)
    dry = _run_feat_delete(doc, {"names": ["切除1", "切除2", "切除3", "切除4"], "dry_run": True})
    out = _run_feat_delete(doc, {"names": ["切除1", "切除2", "切除3", "切除4"], "batchSize": 2})
    expect(doc.rollback_groups == [["切除4", "切除3"], ["切除2", "切除1"]],
           "batchSize=2 应按倒序每 2 个一批 rollback: %r" % doc.rollback_groups)
    expect(out["batchSize"] == 2 and out["shortBatch"] is True, "应回 batchSize=2/短批")
    expect(len(out["results"]) == 4 and all(r["status"] == "deleted" and r["removed"] for r in out["results"]),
           "仍应逐项回执 deleted: %r" % out["results"])
    expect(out["completedCount"] == 4 and out["remaining"] == [] and out["partial"] is False,
           "全部完成应 completedCount=4/remaining=[]/partial=false: %r" % out)
    expect(out["batchId"] == dry["batchId"] and out["batchId"].startswith("del-")
           and out["targetDigest"] == dry["targetDigest"] and len(out["targetDigest"]) == 12,
           "batchId/targetDigest 应稳定且 dry/run 一致: %r vs %r" % (out.get("batchId"), dry.get("batchId")))


def test_missing_target_idempotent_skipped_receipt():
    tree = {"切除1": _FeatRow("切除1", "Cut")}
    doc = _Doc(tree)
    out = _run_feat_delete(doc, {"names": ["切除1", "不存在"]})
    expect(out["removed"] == ["切除1"] and out["missing"] == ["不存在"], "应只删存在的: %r" % out)
    by_name = {r["name"]: r for r in out["results"]}
    miss = by_name.get("不存在") or {}
    expect(miss.get("status") == "skipped" and miss.get("skipReason") == "alreadyMissing"
           and miss.get("code") == "ALREADY_MISSING" and miss.get("removed") is False,
           "不存在目标应回 skipped/alreadyMissing: %r" % miss)
    expect(set(out["completed"]) == {"切除1", "不存在"} and out["remaining"] == []
           and out["partial"] is False,
           "missing 幂等跳过不应算 partial/remaining: %r" % out)


def test_partial_remaining_and_resume_complete():
    names = ["切除1", "切除2", "切除3", "切除4"]
    tree = {n: _FeatRow(n, "Cut") for n in names}
    doc = _Doc(tree)
    ticks = {"v": 0.0}

    def clock():
        ticks["v"] += 1.0
        return ticks["v"]

    out1 = _run_feat_delete(doc, {"names": names, "time_budget_s": 3.5}, clock=clock)
    expect(out1["stoppedEarly"] is True and out1["partial"] is True,
           "预算到点应 partial: %r" % out1)
    expect(len(out1["pending"]) == 3 and set(out1["remaining"]) == set(out1["pending"]),
           "remaining 应列出待续跑目标: %r / %r" % (out1["pending"], out1["remaining"]))
    pending_results = [r for r in out1["results"] if r["status"] == "pending"]
    expect(len(pending_results) == 3 and all(r["code"] == "PENDING_BUDGET" for r in pending_results),
           "未尝试项应逐项回 pending/PENDING_BUDGET: %r" % pending_results)
    expect(set(out1["remaining"]).isdisjoint(set(out1["completed"])),
           "completed 与 remaining 不应重叠: %r" % out1)

    out2 = _run_feat_delete(doc, {"names": list(out1["remaining"])})
    expect(out2["partial"] is False and out2["remaining"] == [] and out2["blocked"] == [],
           "续跑剩余应全部完成: %r" % out2)
    expect(set(out1["removed"]) | set(out2["removed"]) == set(names),
           "两轮合并应覆盖 4/4: %r + %r" % (out1["removed"], out2["removed"]))
    expect(not (set(out1["removed"]) & set(out2["removed"])), "续跑不应重复删已完成项")


def test_batch_size_and_budget_ms_validation():
    for bad in (0, 3, -1, 2.5, "2.5", True, "abc"):
        doc = _Doc({"切除1": _FeatRow("切除1", "Cut")})
        err = None
        try:
            _run_feat_delete(doc, {"names": ["切除1"], "batchSize": bad})
        except Exception as exc:  # noqa: BLE001
            err = exc
        expect(err is not None and "BAD_REQUEST" in str(err) and "batchSize" in str(err),
               "非法 batchSize %r 应 BAD_REQUEST: %r" % (bad, err))
        expect(doc.rollback_calls == [], "非法 batchSize 不应删任何特征: %r" % doc.rollback_calls)
    doc = _Doc({"切除1": _FeatRow("切除1", "Cut")})
    out = _run_feat_delete(doc, {"names": ["切除1"], "budgetMs": 50000})
    expect(out["timeBudgetSec"] == 50.0 and out["timeBudgetMs"] == 50000.0,
           "budgetMs 应换算为秒: %r" % out)
    for bad in (0, -1, 130001, True, "abc"):
        doc = _Doc({"切除1": _FeatRow("切除1", "Cut")})
        err = None
        try:
            _run_feat_delete(doc, {"names": ["切除1"], "budgetMs": bad})
        except Exception as exc:  # noqa: BLE001
            err = exc
        expect(err is not None and "BAD_REQUEST" in str(err) and "budgetMs" in str(err),
               "非法 budgetMs %r 应 BAD_REQUEST: %r" % (bad, err))


def test_blocked_marks_partial_and_status():
    tree = {"切除1": _FeatRow("切除1", "Cut"), "切除2": _FeatRow("切除2", "Cut")}
    doc = _Doc(tree, rollback_behavior={"切除2": "block"})
    out = _run_feat_delete(doc, {"names": ["切除1", "切除2"]})
    by_name = {r["name"]: r for r in out["results"]}
    expect(by_name["切除2"]["status"] == "failed" and by_name["切除2"]["code"] == "NOT_REMOVED",
           "失败项应标 failed/NOT_REMOVED: %r" % by_name.get("切除2"))
    expect(out["partial"] is True and out["remaining"] == ["切除2"] and out["completed"] == ["切除1"],
           "有 blocked 应 partial 且 remaining 保留失败项: %r" % out)


def test_all_missing_returns_idempotent_skips():
    doc = _Doc({})
    out = _run_feat_delete(doc, {"names": ["切除1", "切除2"]})
    expect(out["ok"] is True and out.get("allMissing") is True, "全不存在应幂等 ok: %r" % out)
    expect(out["removed"] == [] and out["missing"] == ["切除1", "切除2"]
           and out["partial"] is False and out["remaining"] == [],
           "全不存在不应删/不应 partial: %r" % out)
    expect(len(out["results"]) == 2
           and all(r["status"] == "skipped" and r["skipReason"] == "alreadyMissing"
                   and r["code"] == "ALREADY_MISSING" for r in out["results"]),
           "全不存在应逐项 skipped/alreadyMissing: %r" % out["results"])
    expect(out["completedCount"] == 2 and out["batchId"].startswith("del-"),
           "完成/批号应稳定回执: %r" % out)
    expect(doc.rollback_calls == [], "全不存在不得调 rollback: %r" % doc.rollback_calls)


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("PASS", name)
    print("ALL PASS regression_feat_delete_batch_p1 (%d)" % len(tests))


if __name__ == "__main__":
    main()