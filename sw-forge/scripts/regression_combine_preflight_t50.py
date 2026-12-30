# -*- coding: utf-8 -*-
"""T50 离线回归：combine 写前连通性/相交预检与可读回执（不连 SolidWorks）。

覆盖：
  - add：按正体积重叠连边，链式搭接可合并；分成多连通分量时零改动拦下；
  - subtract/common：工具体与主实体无正体积重叠时报缺失；
  - bbox 分离快速排除；IModeler 不可用/个别实体对未知时降级放行，不误拦；
  - combine 集成：失败在 clear_selection / InsertCombineFeature 之前抛出，
    SwError.data 带结构化连通分量和缺失对。

运行：
  python scripts/regression_combine_preflight_t50.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "packages/core/py", ROOT / "packages/feature/py"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import forge_server  # noqa: F401,E402  # 安装 sw_forge_runtime 别名
import ops_combine  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def body(index, name, lo, hi):
    lo, hi = list(lo), list(hi)
    return {
        "index": index,
        "name": name,
        "volumeMm3": 1000.0,
        "bboxMm": {
            "min": lo, "max": hi,
            "size": [hi[i] - lo[i] for i in range(3)],
        },
        "_body": object(),
    }


def pair_checker(edges, unknown_edges=()):
    """edges: 连通的 index 对；unknown_edges: 不可判定的 index 对。"""
    edges = {tuple(sorted(e)) for e in edges}
    unknown = {tuple(sorted(e)) for e in unknown_edges}

    def check(a, b):
        key = tuple(sorted((a["index"], b["index"])))
        if key in unknown:
            return {"available": False, "error": "fake IModeler unavailable"}
        if key in edges:
            return {
                "available": True,
                "interferes": True,
                "method": "IModeler.CheckInterference",
                "intersectionVolumeMm3": 12.5,
            }
        rel = ops_combine._bbox_pair_relation(a, b) or {}
        return {
            "available": True,
            "interferes": False,
            "method": "IModeler.CheckInterference",
            "bboxGapMm": rel.get("bboxGapMm"),
        }

    return check


def test_add_connectivity():
    a = body(1, "A", [0, 0, 0], [10, 10, 10])
    b = body(2, "B", [8, 0, 0], [20, 10, 10])
    c = body(3, "C", [18, 0, 0], [30, 10, 10])
    # 1-2、2-3 正重叠，1-3 bbox 不重叠：仍是一个连通分量
    rep = ops_combine._evaluate_connectivity(
        [a, b, c], 0, a, [b, c], pair_checker([(1, 2), (2, 3)]))
    expect(rep["performed"] is True and rep["ok"] is True, rep)
    expect(rep["componentCount"] == 1 and len(rep["positiveOverlapPairs"]) == 2, rep)

    # 3 与 1、2 都分离：两个连通分量，必须拦
    d = body(4, "D", [50, 0, 0], [60, 10, 10])
    rep2 = ops_combine._evaluate_connectivity(
        [a, b, d], 0, a, [b, d], pair_checker([(1, 2)]))
    expect(rep2["performed"] is True and rep2["ok"] is False, rep2)
    expect(rep2["reason"] == "BODIES_NOT_INTERSECTING", rep2)
    expect(rep2["componentCount"] == 2, rep2)
    expect(rep2["closestCrossPair"] and rep2["minCrossComponentBboxGapMm"] > 0, rep2)
    err = ops_combine._connectivity_error(0, rep2)
    expect(str(err).startswith("BODIES_NOT_INTERSECTING："), str(err))
    expect(err.data["connectivity"]["componentCount"] == 2, err.data)
    expect("未调用 InsertCombineFeature" in str(err), str(err))

    # 有实体对无法判定：降级放行（performed=False），不误报不连通
    rep3 = ops_combine._evaluate_connectivity(
        [a, b, d], 0, a, [b, d],
        pair_checker([(1, 2)], [((1, 4)), ((2, 4))]))
    expect(rep3["performed"] is False and rep3.get("ok") is None, rep3)
    expect(rep3.get("warning"), rep3)


def test_subtract_and_common_missing():
    main = body(1, "M", [0, 0, 0], [10, 10, 10])
    t1 = body(2, "T1", [2, 0, 0], [5, 10, 10])
    t2 = body(3, "T2", [20, 0, 0], [25, 10, 10])
    rep = ops_combine._evaluate_connectivity(
        [main, t1, t2], 1, main, [t1, t2], pair_checker([(1, 2)]))
    expect(rep["performed"] is True and rep["ok"] is False, rep)
    expect(rep["reason"] == "BODIES_NOT_INTERSECTING", rep)
    expect(len(rep["missingOverlaps"]) == 1, rep)
    expect(rep["missingOverlaps"][0]["tool"] == 3, rep)
    err = ops_combine._connectivity_error(1, rep)
    expect("工具体" in str(err) and "#3" in str(err), str(err))
    expect(err.data["operation"] == "subtract", err.data)

    rep_ok = ops_combine._evaluate_connectivity(
        [main, t1], 2, main, [t1], pair_checker([(1, 2)]))
    expect(rep_ok["performed"] is True and rep_ok["ok"] is True, rep_ok)

    rep_unk = ops_combine._evaluate_connectivity(
        [main, t1, t2], 1, main, [t1, t2], pair_checker([], [(1, 2), (1, 3)]))
    expect(rep_unk["performed"] is False and rep_unk.get("ok") is None, rep_unk)


def test_zero_thickness_contact_gives_actionable_hint():
    a = body(1, "A", [0, 0, 0], [10, 10, 10])
    b = body(2, "B", [10, 0, 0], [20, 10, 10])  # 共面贴合 x=10，无正体积重叠
    rep = ops_combine._evaluate_connectivity(
        [a, b], 0, a, [b], pair_checker([]))
    expect(rep["ok"] is False and rep["reason"] == "BODIES_NOT_INTERSECTING", rep)
    contacts = rep.get("zeroThicknessContactPairs") or []
    expect(len(contacts) == 1 and contacts[0]["a"] == 1 and contacts[0]["b"] == 2
           and contacts[0]["bboxGapMm"] <= 1e-3, rep)
    err = ops_combine._connectivity_error(0, rep)
    expect("零厚度贴合" in str(err) and "不会自动放宽容差" in str(err), str(err))
    # subtract：工具体仅贴合主实体也要给同样提示
    rep2 = ops_combine._evaluate_connectivity(
        [a, b], 1, a, [b], pair_checker([]))
    expect(rep2["missingOverlaps"][0]["contactOnly"] is True, rep2)
    expect(len(rep2.get("zeroThicknessContactPairs") or []) == 1, rep2)
    err2 = ops_combine._connectivity_error(1, rep2)
    expect("零厚度贴合" in str(err2), str(err2))


def test_combine_blocks_before_write():
    a = body(1, "A", [0, 0, 0], [10, 10, 10])
    b = body(2, "B", [50, 0, 0], [60, 10, 10])
    calls = {"clear": 0}

    saved = {
        "_sw": ops_combine._sw,
        "_target_doc": ops_combine._target_doc,
        "_solid_bodies": ops_combine._solid_bodies,
        "_make_pair_checker": ops_combine._make_pair_checker,
        "_doc_type": sw_com._doc_type,
        "_clear_selection": sw_com._clear_selection,
    }
    try:
        ops_combine._sw = lambda args: object()
        ops_combine._target_doc = lambda sw, args: object()
        ops_combine._solid_bodies = lambda doc: [a, b]
        ops_combine._make_pair_checker = lambda sw: pair_checker([])
        sw_com._doc_type = lambda doc: 1
        sw_com._clear_selection = lambda doc: calls.__setitem__("clear", calls["clear"] + 1)
        try:
            ops_combine.combine({"operation": "add"})
        except sw_com.SwError as exc:
            expect(str(exc).startswith("BODIES_NOT_INTERSECTING："), str(exc))
            expect(exc.data["precheck"] is True, exc.data)
            expect(exc.data["connectivity"]["componentCount"] == 2, exc.data)
        else:
            raise AssertionError("应写前拦截不相交的 add")
    finally:
        ops_combine._sw = saved["_sw"]
        ops_combine._target_doc = saved["_target_doc"]
        ops_combine._solid_bodies = saved["_solid_bodies"]
        ops_combine._make_pair_checker = saved["_make_pair_checker"]
        sw_com._doc_type = saved["_doc_type"]
        sw_com._clear_selection = saved["_clear_selection"]
    expect(calls["clear"] == 0, "预检失败不应清选择集/进入写 COM：%r" % (calls,))


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_combine_preflight_t50")