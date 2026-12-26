# -*- coding: utf-8 -*-
"""T39 build 非 SwError 异常回滚实机回归（需要正在运行的 SolidWorks）。

安全边界：
  - 只使用 sw_com.scratch_part() 新建临时草稿零件，退出即丢弃关闭；
  - 不保存、不触碰用户已打开的文档，结束后核对活动文档恢复；
  - 通过 monkeypatch sw_feature.extrude 在第 3 步注入 TypeError（非 SwError），
    前 2 步（sketch + extrude）与回滚、特征/实体计数回读都走真实 SolidWorks COM。

运行（使用带 pywin32 的桥解释器）：
    D:\\Python\\python.exe scripts\\regression_build_rollback_live.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import sw_com  # noqa: E402
import sw_feature  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def main():
    sw = sw_com.connect()
    active_before = sw_com.doc_title(sw.ActiveDoc) if sw.ActiveDoc else ""
    print("连接成功；测试前活动文档:", active_before or "(无)")

    with sw_com.scratch_part(sw) as doc:
        title = sw_com.doc_title(doc)
        print("临时草稿零件:", title)
        before = sw_feature._build_counts(doc)
        orig_extrude = sw_feature.extrude
        calls = {"n": 0}

        def flaky_extrude(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise TypeError("T39 live fault injection: non-SwError")
            return orig_extrude(*args, **kwargs)

        sw_feature.extrude = flaky_extrude
        try:
            res = sw_feature.build(doc, [
                {"op": "sketch", "on": "front",
                 "entities": [{"type": "circle", "center": [0, 0], "radius": 10}]},
                {"op": "extrude", "depth": 10},
                {"op": "extrude", "depth": 5},
            ], atomic=True)
        finally:
            sw_feature.extrude = orig_extrude

        expect(res.get("ok") is False, f"应返回失败：{res}")
        expect(str(res.get("error", "")).startswith("BUILD_FAILED：TypeError:"),
               f"错误前缀不对：{res.get('error')}")
        expect(res.get("failedStep") == {"index": 3, "op": "extrude"},
               f"failedStep 不对：{res.get('failedStep')}")
        names = [c.get("name") for c in (res.get("created") or [])
                 if isinstance(c, dict) and c.get("name")]
        expect(len(names) >= 2, f"前两步应已建出特征：{res.get('created')}")
        expect(set(res.get("rolled_back") or []) == set(names),
               f"回滚名单与已建特征不一致：{res.get('rolled_back')} vs {names}")
        expect(res.get("rollbackResidual") == [],
               f"回滚后仍有残留：{res.get('rollbackResidual')}")
        check = res.get("rollbackCheck") or {}
        expect(check.get("restored") is True, f"rollbackCheck 未恢复：{check}")
        expect(check.get("before") == check.get("after"),
               f"回滚前后计数不一致：{check}")
        expect(before == check.get("after"),
               f"回滚后计数未回到调用前：before={before} after={check.get('after')}")
        for name in names:
            expect(sw_feature.find_feature(doc, name) is None,
                   f"回滚后特征仍在树里：{name}")
        print("回滚验证通过：failedStep/rolled_back/rollbackResidual/rollbackCheck 均正确")

        # 回滚后文档仍可继续正常建模（证明没有留下损坏状态）。
        ok = sw_feature.build(doc, [
            {"op": "sketch", "on": "front",
             "entities": [{"type": "circle", "center": [0, 0], "radius": 6}]},
            {"op": "extrude", "depth": 8},
        ], atomic=True)
        expect(ok.get("ok") is True, f"回滚后正常 build 失败：{ok}")
        expect(len(ok.get("newFeatures") or []) >= 2, f"回滚后正常 build 特征不足：{ok}")
        print("回滚后正常 build 通过:", ok.get("newFeatures"))

    active_after = sw_com.doc_title(sw.ActiveDoc) if sw.ActiveDoc else ""
    expect(active_after == active_before,
           f"测试后活动文档未恢复：{active_after!r} vs {active_before!r}")
    print("PASS regression_build_rollback_live (临时件已关闭，活动文档已恢复)")


if __name__ == "__main__":
    main()