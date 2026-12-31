# -*- coding: utf-8 -*-
"""T46：看图账本 conflicts[] 与未建项待复核（离线回归）。"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import image_review_ledger as L  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_conflicts_and_unbuilt_are_listed_separately():
    case = {
        "id": "双耳六爪板_94x146",
        "doc": "双耳六爪板_94x146_v1.SLDPRT",
        "part": "双耳六爪板",
        "process": "ledger",
        "reworkRounds": 0,
        "conflictToleranceMm": 0.5,
        "entries": [
            {"id": "H01", "feature": "右下Ø8纵向", "drawingValue": "28",
             "pixelMeasuredMm": 25.0, "cross_check": "像素约25 vs 标注28"},
            {"id": "H02", "feature": "图纸总长", "drawingValue": "94",
             "pixelMeasuredMm": 94.1},
            {"id": "H03", "feature": "顶边R5槽", "status": "not_built",
             "reason": "条厚7含义不明"},
        ],
        "conflicts": [
            {"item": "顶边R5槽条厚", "drawingValue": 7, "pixelMeasuredMm": 7.4,
             "note": "局部未注尺寸待复核"},
        ],
        "unbuiltItems": ["顶边R5槽", {"item": "未注倒角", "reason": "未建项单列"}],
    }
    rep = L.build_report([case], {}, "logs", None)
    item = rep["cases"][0]
    expect(item["conflictCount"] == 2, item["conflicts"])
    expect(item["pendingReviewCount"] == 3, item["unbuiltItems"])
    expect(len(rep["conflicts"]) == 2, rep["conflicts"])
    expect(len(rep["pendingReview"]) == 3, rep["pendingReview"])
    expect(rep["counts"]["conflicts"] == 2 and rep["counts"]["pendingReview"] == 3, rep["counts"])
    c0 = next(c for c in rep["conflicts"] if c["item"] == "右下Ø8纵向")
    expect(c0["drawingValue"] == 28.0 and c0["pixelMeasuredMm"] == 25.0
           and c0["diffMm"] == -3.0 and c0["absDiffMm"] == 3.0, c0)
    expect(all(c["item"] != "图纸总长" for c in rep["conflicts"]),
           "容差内不应误报冲突：%s" % rep["conflicts"])
    for p in rep["pendingReview"]:
        expect(p["status"] == "pending_review" and p["caseId"] == case["id"], p)
    md = L.render_markdown(rep)
    expect("图纸冲突（标注值 vs 像素换算值）" in md, md)
    expect("未建项（单列待复核）" in md, md)
    expect("-3" in md and "右下Ø8纵向" in md, md)


def main():
    test_conflicts_and_unbuilt_are_listed_separately()
    print("ALL PASS regression_t46_conflicts")


if __name__ == "__main__":
    main()
