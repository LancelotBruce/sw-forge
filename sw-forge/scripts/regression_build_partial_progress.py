# -*- coding: utf-8 -*-
"""T53/T11：build 超时回包补已完成步骤/特征名（离线回归，不连 SolidWorks/不起桥）。"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (os.path.join(ROOT, "packages", "core", "py"),
          os.path.join(ROOT, "tools", "sw-forge-bridge")):
    if p not in sys.path:
        sys.path.insert(0, p)

import swd  # noqa: E402


def _bare_child():
    return object.__new__(swd.Child)


def test_build_timeout_reports_completed_steps_and_features():
    child = _bare_child()
    try:
        swd._op_begin("build", "req-build")
        swd._sig("sw_forge build step 7: cut 切除轮廓")
        swd._sig("sw_forge build done " + json.dumps(
            {"index": 6, "op": "extrude", "name": "凸台-拉伸6"}, ensure_ascii=False))
        swd._sig("sw_forge build done " + json.dumps(
            {"index": 7, "op": "cut", "name": "切除-拉伸7"}, ensure_ascii=False))
        swd._sig("sw_forge build step 8: extrude 下一步")
        out = child._timeout_reply("build", 180, "table", time.time() - 12.0)
        assert out["code"] == "OPERATION_TIMEOUT", out
        assert out["completedStepCount"] == 2, out
        assert [s["index"] for s in out["completedSteps"]] == [6, 7], out
        assert out["createdFeatures"] == ["凸台-拉伸6", "切除-拉伸7"], out
        assert out["inProgressStep"] == {"index": 8, "op": "extrude"}, out
        assert "已完成 2 步" in out["message"] and "凸台-拉伸6" in out["message"], out
        assert "拆" not in out["hint"] or "已建部分" in out["hint"], out
        assert "禁止整批重发" in out["hint"] and "≤8 步" in out["hint"], out
    finally:
        swd._op_end()


def test_non_build_timeout_shape_unchanged():
    child = _bare_child()
    try:
        swd._op_begin("inspect", "req-inspect")
        out = child._timeout_reply("inspect", 300, "table", time.time() - 2.0)
        assert "completedSteps" not in out and "createdFeatures" not in out, out
        assert out["outcome"] == "UNKNOWN_OR_RUNNING" and out["retryable"] is False, out
    finally:
        swd._op_end()


def test_op_begin_resets_build_progress_and_malformed_line_safe():
    child = _bare_child()
    try:
        swd._op_begin("build", "req-a")
        swd._sig("sw_forge build done " + json.dumps(
            {"index": 1, "op": "sketch", "name": "草图1"}, ensure_ascii=False))
        assert swd.STATE["buildCreatedFeatures"] == ["草图1"], swd.STATE
        swd._op_begin("build", "req-b")
        assert swd.STATE["buildCompletedSteps"] == [], swd.STATE
        assert swd.STATE["buildCreatedFeatures"] == [], swd.STATE
        assert swd.STATE["buildCurrentStep"] is None, swd.STATE
        swd._sig("sw_forge build done {not-json")
        out = child._timeout_reply("build", 180, "table", time.time() - 1.0)
        assert out["completedSteps"] == [] and out["createdFeatures"] == [], out
        assert out["inProgressStep"] is None, out
    finally:
        swd._op_end()


def test_feature_build_emits_done_progress_marker():
    path = os.path.join(ROOT, "packages", "core", "py", "sw_feature.py")
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    assert '"sw_forge build done "' in src or "sw_forge build done " in src, "build 缺完成进度行"
    assert '"index": index' in src and '"name": new_name' in src, src[-2000:]


def main():
    tests = [
        test_build_timeout_reports_completed_steps_and_features,
        test_non_build_timeout_shape_unchanged,
        test_op_begin_resets_build_progress_and_malformed_line_safe,
        test_feature_build_emits_done_progress_marker,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("ALL PASS %d" % len(tests))


if __name__ == "__main__":
    main()
