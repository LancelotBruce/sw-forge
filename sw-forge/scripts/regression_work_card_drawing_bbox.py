# -*- coding: utf-8 -*-
"""T46/T11：开工卡图纸名义尺寸 vs 模型 bbox 独立核对与未建项待复核（离线回归）。"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = str(ROOT / "packages/core/py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import work_card as wc  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _write_card(path, card):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(card, fh, ensure_ascii=False)


def test_load_validates_optional_fields():
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "card.json")
        _write_card(p, {
            "version": 1, "part": "双耳六爪板", "solidCount": 1,
            "features": ["凸台-拉伸1"], "bboxMm": [98, 146, 18],
            "drawingNominalMm": [94, 146, 18],
            "drawingBboxToleranceMm": 0.5,
            "unbuiltItems": ["顶边R5槽"],
        })
        card, problems = wc.load(p)
        expect(card is not None and problems == [], problems)
        expect(wc._card_nominal(card) == [94.0, 146.0, 18.0], wc._card_nominal(card))

        _write_card(p, {
            "version": 1, "part": "x", "solidCount": 1, "features": ["f"],
            "drawingNominalMm": [94, 146],
        })
        _card, problems = wc.load(p)
        expect(any("drawingNominalMm" in x for x in problems), problems)

        _write_card(p, {
            "version": 1, "part": "x", "solidCount": 1, "features": ["f"],
            "drawingNominalMm": {"length": 94, "width": 146, "height": 18},
        })
        card, problems = wc.load(p)
        expect(problems == [] and wc._card_nominal(card) == [94.0, 146.0, 18.0],
               (problems, wc._card_nominal(card)))


def test_end_flags_nominal_vs_bbox_mismatch_and_unbuilt_pending():
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "card.json")
        _write_card(p, {
            "version": 1, "part": "双耳六爪板", "solidCount": 1,
            "features": ["凸台-拉伸1"], "bboxMm": [98, 146, 18],
            "drawingNominalMm": [94, 146, 18],
            "unbuiltItems": ["顶边R5槽", {"item": "右下Ø8孔", "reason": "图名与bbox差4mm待复核"}],
        })
        card, problems = wc.load(p)
        expect(problems == [], problems)
        ctx = {"level": "warn", "op": "build", "path": p, "card": card}
        reply = {"ok": True, "data": {
            "bbox": {"size_mm": [98, 146, 18]},
            "geom": {"solids": [1, 1]},
        }}
        wc.end(ctx, reply)
        rep = reply["data"]["card"]
        chk = rep["drawingBboxCheck"]
        expect(chk["status"] == "mismatch" and chk["ok"] is False, chk)
        expect(chk["drawingNominalMm"] == [94.0, 146.0, 18.0], chk)
        expect(chk["modelBboxMm"] == [98.0, 146.0, 18.0], chk)
        expect(chk["modelVsNominalDiffMm"] == [4.0, 0.0, 0.0], chk)
        expect(chk["cardMatchesNominal"] is False, chk)
        expect(chk["cardVsNominalDiffMm"] == [4.0, 0.0, 0.0], chk)
        expect(rep["ok"] is False and rep.get("warnings"), rep)
        expect(rep.get("manualReviewRequired") is True, rep)
        expect(len(rep["pendingReview"]) == 2
               and all(x["status"] == "pending_review" for x in rep["pendingReview"]), rep)

        # 图纸名义尺寸与模型一致时通过
        reply2 = {"ok": True, "data": {
            "bbox": {"size_mm": [94, 146, 18]},
            "geom": {"solids": [1, 1]},
        }}
        wc.end(ctx, reply2)
        rep2 = reply2["data"]["card"]
        chk2 = rep2["drawingBboxCheck"]
        expect(chk2["status"] == "ok" and chk2["ok"] is True, chk2)
        expect(rep2["ok"] is True and not rep2.get("warnings"), rep2)
        expect(rep2.get("manualReviewRequired") is True, rep2)

        # 回包无 bbox 时标 pending，不冒充通过
        reply3 = {"ok": True, "data": {"geom": {"solids": [1, 1]}}}
        wc.end(ctx, reply3)
        chk3 = reply3["data"]["card"]["drawingBboxCheck"]
        expect(chk3["status"] == "pending" and chk3["modelBboxMm"] is None, chk3)


def main():
    test_load_validates_optional_fields()
    test_end_flags_nominal_vs_bbox_mismatch_and_unbuilt_pending()
    print("ALL PASS regression_work_card_drawing_bbox")


if __name__ == "__main__":
    main()
