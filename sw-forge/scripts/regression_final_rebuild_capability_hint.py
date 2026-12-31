# -*- coding: utf-8 -*-
"""T58：final_rebuild 复杂件能力边界提示（manualEquivalentRequired）离线回归。"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = str(ROOT / "packages/core/py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import ops_final_rebuild as fr  # noqa: E402
import sw_rebuild as rb  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_recognize_unsupported_sets_capability_boundary():
    p1 = rb.recognize({"bodyCount": 2})
    expect(p1["status"] == "unsupported" and p1.get("manualEquivalentRequired") is True, p1)
    expect(p1["unsupported"][0]["code"] == "MULTI_BODY_UNSUPPORTED", p1)
    expect(p1["capabilityBoundary"]["manualEquivalentRequired"] is True, p1)
    expect("T58" in p1["capabilityBoundary"]["note"], p1)

    p2 = rb.recognize({"bodyCount": 1, "faces": []})
    expect(p2["status"] == "unsupported" and p2.get("manualEquivalentRequired") is True, p2)
    expect(p2["unsupported"] and p2["unsupported"][0]["code"], p2)
    expect(isinstance(rb.recognize("bad"), dict)
           and rb.recognize("bad").get("manualEquivalentRequired") is True, "非法 facts 也要给边界")


def test_action_plan_exposes_top_level_manual_equivalent_fields():
    orig = (fr._sw, fr._target_doc, fr._plan_payload)
    plan = {
        "planDigest": "digest-1",
        "drawingGate": {"status": "pending"},
        "recognition": {
            "status": "unsupported",
            "manualEquivalentRequired": True,
            "capabilityBoundary": {"supported": [], "manualEquivalentRequired": True,
                                   "note": "手工等价三步重建"},
            "unsupported": [{"code": "REBUILD_CAP_PROFILE_MISMATCH",
                             "message": "轴 Z 两端面外轮廓不一致"}],
        },
    }
    try:
        fr._sw = lambda args: object()
        fr._target_doc = lambda sw, args: object()
        fr._plan_payload = lambda sw, doc, args: (plan, ["M2 规则识别未就绪"])
        out = fr._action_plan({})
        expect(out["manualEquivalentRequired"] is True, out)
        expect(out["capabilityBoundary"]["manualEquivalentRequired"] is True, out)
        expect(out["plan"]["recognition"]["manualEquivalentRequired"] is True, out)
    finally:
        fr._sw, fr._target_doc, fr._plan_payload = orig
    # 旧规则件/已识别件不误标
    plan2 = {"planDigest": "digest-2", "drawingGate": {},
             "recognition": {"status": "ready", "manualEquivalentRequired": False}}
    try:
        fr._sw = lambda args: object()
        fr._target_doc = lambda sw, args: object()
        fr._plan_payload = lambda sw, doc, args: (plan2, [])
        out2 = fr._action_plan({})
        expect(out2["manualEquivalentRequired"] is False, out2)
    finally:
        fr._sw, fr._target_doc, fr._plan_payload = orig


def main():
    test_recognize_unsupported_sets_capability_boundary()
    test_action_plan_exposes_top_level_manual_equivalent_fields()
    print("ALL PASS regression_final_rebuild_capability_hint")


if __name__ == "__main__":
    main()
