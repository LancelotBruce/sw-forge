# -*- coding: utf-8 -*-
"""离线回归：T38 ④ 超时语义（不连 SolidWorks、不起桥）。

真机里要"撞出"一次 5 秒超时得靠大件，纯粹为了验回包字段不值得；
超时回包是 `swd.py` 里纯字符串拼装，直接按真实签名调一次就能确定判卷：
  - `_timeout_reply` 必带 code=OPERATION_TIMEOUT、legacy_code=TIMEOUT、
    outcome=UNKNOWN_OR_RUNNING、retryable=false、requires_outcome_check=true、
    budget_s/budget_source/elapsed_s/progress_age_sec、message、hint；
  - `_resolve_budget` 优先级：显式 timeout > `args.budget_s` > op 表 > 默认；两档下限都是
    5 秒、上限 86400 秒，小于 5 视为无效回落下一档；args.budget_s 总会被摘掉不下发；
  - `recovery_policy` 把 OPERATION_TIMEOUT/TIMEOUT 判成 user_action_required。

用法：
    python.exe scripts\\regression_timeout_reply.py
"""

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
BRIDGE = os.path.join(ROOT, "tools", "sw-forge-bridge")
for p in (CORE, BRIDGE):
    if p not in sys.path:
        sys.path.insert(0, p)

import recovery_policy as rp  # noqa: E402
import swd  # noqa: E402


def _bare_child():
    """不走 Child.__init__（会拉子进程），只要一个能调方法的空壳。"""
    return object.__new__(swd.Child)


def test_timeout_reply_shape():
    child = _bare_child()
    started = time.time() - 42.0
    out = child._timeout_reply("inspect", 600, "table", started)
    assert out["ok"] is False, out
    assert out["code"] == "OPERATION_TIMEOUT", out
    assert out["legacy_code"] == "TIMEOUT", out
    assert out["outcome"] == "UNKNOWN_OR_RUNNING", out
    assert out["retryable"] is False, out
    assert out["requires_outcome_check"] is True, out
    assert out["op"] == "inspect", out
    assert out["budget_s"] == 600.0 and out["budget_source"] == "table", out
    assert isinstance(out["elapsed_s"], float) and out["elapsed_s"] >= 40.0, out
    assert "progress_age_sec" in out, out
    assert out["message"] and "600" in out["message"], out
    assert out["hint"], out
    # 不许出现"可以自动重发"之类的暗示
    assert "不要" in out["hint"] or "先" in out["hint"], out


def test_budget_floor_is_five_seconds():
    sec, source = swd._resolve_budget("status", {"budget_s": 1})
    assert source != "args", (sec, source)
    sec2, source2 = swd._resolve_budget("status", {"budget_s": 5})
    assert (sec2, source2) == (5.0, "args"), (sec2, source2)
    sec3, source3 = swd._resolve_budget("status", {"budget_s": "abc"})
    assert source3 != "args", (sec3, source3)
    # args 里的 budget_s 必须被摘掉，不下发给子进程
    args = {"budget_s": 5, "doc": "A"}
    swd._resolve_budget("status", args)
    assert "budget_s" not in args, args


def test_budget_precedence_explicit_over_args():
    # 显式 timeout 最优先，同时 args.budget_s 仍要摘掉不下发
    args = {"budget_s": 30, "doc": "A"}
    sec, source = swd._resolve_budget("status", args, explicit=45)
    assert (sec, source) == (45.0, "explicit"), (sec, source)
    assert "budget_s" not in args, args
    # 显式无效（越界/非法/0）时回落到 args.budget_s
    for bad in (1, 86401, "abc", 0, None):
        args = {"budget_s": 30, "doc": "A"}
        sec, source = swd._resolve_budget("status", args, explicit=bad)
        assert (sec, source) == (30.0, "args"), (bad, sec, source)
        assert "budget_s" not in args, (bad, args)
    # 两档都无效回落到 op 表/默认
    for bad_args in (1, 86401, "abc", 0):
        args = {"budget_s": bad_args, "doc": "A"}
        sec, source = swd._resolve_budget("status", args, explicit="bad")
        assert (sec, source) == swd._op_budget("status"), (bad_args, sec, source)
        assert "budget_s" not in args, (bad_args, args)
    # 仅显式 / 仅 args / 基础边界值
    assert swd._resolve_budget("status", {}, explicit=5) == (5.0, "explicit")
    assert swd._resolve_budget("status", {}, explicit=86400) == (86400.0, "explicit")
    assert swd._resolve_budget("status", {"budget_s": 5}) == (5.0, "args")
    assert swd._resolve_budget("status", {"budget_s": 86400}) == (86400.0, "args")
    assert swd._resolve_budget("status", {}) == swd._op_budget("status")


def test_policy_classifies_timeout_as_user_action():
    for code in ("OPERATION_TIMEOUT", "TIMEOUT"):
        out = rp.decide({"error_code": code})
        assert out["error_kind"] == "user_action_required", (code, out)
        assert out["decision"] == "user_action", (code, out)
        assert out["retryable"] is False, (code, out)
        assert "OUTCOME_UNKNOWN" in out["reasons"], (code, out)


def main():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()
