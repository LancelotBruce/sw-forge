# -*- coding: utf-8 -*-
"""待人工/图纸复核项挂账离线回归（2026-12-29，六条实战建议第 6/6 项）。

覆盖（不连 SolidWorks）：
1. normalize：字符串/对象/分组 items/别名 drawingAmbiguities/openQuestions，
   强制 status=pending_manual_review、resolved=False（传 completed 也不生效）；
2. _check_pending_reviews：未传不改回执；显式空清单 pass；非空 warn +
   manual_review_required=True + receipt.pendingReviews；
3. verification_summary 适配后 status=warn / manual_review_required=True /
   completion_allowed=False，确保“待复核”不会混成“已完成”；
4. 非法项/空项/错误类型报 BAD_REQUEST。

运行：
  python.exe scripts/regression_pending_reviews.py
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
import sw_com  # noqa: E402
import verification_summary as vs  # noqa: E402

PASS = 0


def ok(name):
    global PASS
    PASS += 1
    print("  PASS", name)


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_normalize_and_aliases():
    found, items = ops_delivery._normalize_pending_reviews({})
    expect(found is False and items == [], (found, items))

    found, items = ops_delivery._normalize_pending_reviews({"pendingReviews": ["Ø50 孔深待复核"]})
    expect(found is True and len(items) == 1, items)
    expect(items[0]["id"] == "R1" and items[0]["question"] == "Ø50 孔深待复核"
           and items[0]["status"] == "pending_manual_review" and items[0]["resolved"] is False, items)

    found, items = ops_delivery._normalize_pending_reviews({
        "drawingAmbiguities": {
            "items": [
                {"id": "DWG-1", "title": "Ø50 孔深", "question": "右凸台 Ø50 孔深 20 与图面白区冲突",
                 "drawing_ref": "主视图右凸台", "current_handling": "暂按 20 保留",
                 "status": "completed", "resolved": True},
                "未注小孔口 C1 倒角是否补建",
            ]
        },
        "openQuestions": [{"title": "油孔终点 y25 近似", "impact": "孔深度"}],
    })
    expect(found is True and len(items) == 3, items)
    a, b, c = items
    expect(a["id"] == "DWG-1" and a["drawingRef"] == "主视图右凸台"
           and a["currentHandling"] == "暂按 20 保留", a)
    expect(a["status"] == "pending_manual_review" and a["resolved"] is False,
           "传入 completed/resolved 必须被覆盖")
    expect(b["id"] == "R2" and "未注小孔口" in b["question"], b)
    expect(c["id"] == "R3" and c["impact"] == "孔深度", c)
    ok("normalize 字符串/对象/分组/别名与强制 pending 状态")


def test_check_rows_and_summary():
    checks, receipt = [], {}
    ops_delivery._check_pending_reviews({}, receipt, checks)
    expect(checks == [] and "pendingReviews" not in receipt, (checks, receipt))

    checks, receipt = [], {}
    ops_delivery._check_pending_reviews({"drawingAmbiguities": []}, receipt, checks)
    expect(len(checks) == 1 and checks[0]["id"] == "pending_reviews"
           and checks[0]["status"] == "pass" and checks[0]["ok"] is True, checks)
    expect(receipt["pendingReviews"]["count"] == 0
           and receipt["pendingReviews"]["manualReviewRequired"] is False
           and receipt["pendingReviews"]["completionAllowed"] is True, receipt)

    checks, receipt = [], {}
    ops_delivery._check_pending_reviews({
        "drawingAmbiguities": [
            {"id": "DWG-1", "question": "Ø50 孔深 20 图面白区歧义", "currentHandling": "暂按20，不改"},
            {"id": "DWG-2", "question": "未注小孔口 C1 倒角简化未建", "currentHandling": "简化"},
        ]
    }, receipt, checks)
    expect(len(checks) == 1 and checks[0]["id"] == "pending_reviews"
           and checks[0]["status"] == "warn" and checks[0]["ok"] is True
           and checks[0].get("manual_review_required") is True
           and checks[0].get("pendingReviewCount") == 2, checks)
    pr = receipt["pendingReviews"]
    expect(pr["count"] == 2 and pr["manualReviewRequired"] is True
           and pr["completionAllowed"] is False, pr)
    expect(all(it["status"] == "pending_manual_review" and it["resolved"] is False
               for it in pr["items"]), pr)
    expect("不计入已完成" in pr["note"] and "单列" in pr["note"], pr["note"])

    # 与 verification_summary 对齐：待复核项必须导致 completion_allowed=False
    rows = vs.adapt_result_rows(checks, "verify_delivery", required=False)
    summary = vs.summarize({"checks": rows, "sources": ["verify_delivery"]})
    expect(summary["status"] == "warn" and summary["manual_review_required"] is True
           and summary["completion_allowed"] is False, summary)
    # 无待复核项时 pass + completion_allowed=True
    checks_ok, receipt_ok = [], {}
    ops_delivery._check_pending_reviews({"drawingAmbiguities": []}, receipt_ok, checks_ok)
    rows_ok = vs.adapt_result_rows(checks_ok, "verify_delivery", required=False)
    summary_ok = vs.summarize({"checks": rows_ok, "sources": ["verify_delivery"]})
    expect(summary_ok["status"] == "pass" and summary_ok["completion_allowed"] is True, summary_ok)
    ok("显式空清单 pass / 非空 warn + 人工复核 / summary completion_allowed=False")


def test_bad_inputs():
    bad_cases = [
        {"pendingReviews": [{"id": "x", "question": "  "}]},
        {"pendingReviews": [123]},
        {"pendingReviews": [None]},
        {"drawingAmbiguities": {"items": [""]}},
    ]
    for args in bad_cases:
        try:
            ops_delivery._check_pending_reviews(args, {}, [])
            raise AssertionError("应报 BAD_REQUEST: %r" % (args,))
        except sw_com.SwError as exc:
            expect("BAD_REQUEST" in str(exc), str(exc))
    ok("非法项/空项/错误类型报 BAD_REQUEST")


def main():
    test_normalize_and_aliases()
    test_check_rows_and_summary()
    test_bad_inputs()
    print("ALL PASS (%d)" % PASS)
    return 0


if __name__ == "__main__":
    sys.exit(main())