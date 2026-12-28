# -*- coding: utf-8 -*-
"""T45/T41 离线回归：工程图入参契约（视图别名 / model 候选路径 / 布局策略）。

绕开 SolidWorks，只测 ``packages/core/py/drawing_params.py`` 的纯规则：
  * 中文视图别名、大小写、前导 "*"、重复视图、非法视图的报错文本；
  * ``model`` 文档名 → 候选绝对路径（补 .SLDPRT/.SLDASM、按搜索目录拼）与择优；
  * ``layoutPolicy`` 归一与 ``guard_verdict`` 写前阻断（用 T41 现场 A3 超限尺寸）。

用法：
    python.exe scripts\\regression_t45_drawing_params.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import drawing_params as dp  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_view_aliases() -> None:
    got = dp.normalize_views("前视,上视，右视,等轴测")
    expect(got == ["front", "top", "right", "iso"], "中文视图别名应归一成英文键，得到 %r" % (got,))

    got = dp.normalize_views(["*前视", "FRONT", "俯视", "当前模型视图"])
    expect(got == ["front", "top", "current"], "大小写/前导星号应归一，得到 %r" % (got,))

    got = dp.normalize_views(["front", "前视", "front"])
    expect(got == ["front"], "重复视图应去重（SW 侧同名视图会冲突），得到 %r" % (got,))

    got = dp.normalize_views(None)
    expect(got == ["front", "top", "right", "iso"], "缺省应是四视图，得到 %r" % (got,))

    got = dp.normalize_views(["front", "", " "])
    expect(got == ["front"], "空项应被跳过，得到 %r" % (got,))

    try:
        dp.normalize_views(["前视", "斜视"])
    except dp.DrawingParamError as exc:
        text = str(exc)
        expect("斜视" in text, "报错要指出非法视图名：%s" % text)
        expect("front" in text, "报错要列英文可用键：%s" % text)
        expect("前视" in text, "报错要列中文别名：%s" % text)
    else:
        raise AssertionError("非法视图应报 DrawingParamError")


def test_layout_policy() -> None:
    expect(dp.parse_layout_policy(None) == "block", "默认策略应为 block")
    expect(dp.parse_layout_policy("BLOCK") == "block", "策略应大小写不敏感")
    expect(dp.parse_layout_policy("suggest") == "suggest", "suggest 应透传")
    expect(dp.parse_layout_policy(" allow ") == "allow", "allow 应透传")
    try:
        dp.parse_layout_policy("keep")
    except dp.DrawingParamError as exc:
        expect("layoutPolicy" in str(exc), "非法策略报错要指明字段：%s" % exc)
    else:
        raise AssertionError("非法策略应报 DrawingParamError")


def test_model_candidates() -> None:
    abs_path = r"C:\Temp\sw-forge\work\out\3D18-H04_v1.SLDPRT"
    got = dp.model_candidates(abs_path, [r"C:\Temp\sw-forge\out"])
    expect(got[0].lower() == abs_path.lower(), "绝对路径应排第一，得到 %r" % (got,))
    expect(len(got) == 1, "绝对路径不应再拼搜索目录，得到 %r" % (got,))

    got = dp.model_candidates("3D18-H04_v1", [r"C:\Temp\sw-forge\work\out"])
    expect(any(p.lower().endswith("3d18-h04_v1.sldprt") for p in got),
           "文档名应自动补 .SLDPRT，得到 %r" % (got,))
    expect(any(p.lower().startswith(r"c:\temp\sw-forge\work\out") for p in got),
           "应把搜索目录拼进来，得到 %r" % (got,))
    expect(any(p.lower().endswith("3d18-h04_v1.sldasm") for p in got),
           "文档名也应尝试 .SLDASM，得到 %r" % (got,))

    got = dp.model_candidates("sub/part.SLDPRT", [r"C:\Temp\a"])
    expect(any(p.lower().endswith("part.sldprt") for p in got),
           "带扩展名的相对路径应保留扩展名，得到 %r" % (got,))

    expect(dp.model_candidates("", []) == [], "空 model 应回空候选")
    expect(dp.model_candidates("%TEMP%\\x.SLDPRT", []), "环境变量应展开而非丢弃")

    # 择优：exists 注入，按顺序取第一个真实存在的候选
    existing = {r"C:\Temp\sw-forge\work\out\3D18-H04_v1.SLDPRT".lower()}
    picked = dp.pick_existing(got, exists=lambda p: p.lower() in existing)
    expect(picked is None or picked.lower().endswith(".sldprt"), "择优结果应为候选之一")

    picked = dp.pick_existing(
        [r"C:\no\a.SLDPRT", r"C:\Temp\sw-forge\work\out\3D18-H04_v1.SLDPRT"],
        exists=lambda p: p.lower() in existing)
    expect(picked == r"C:\Temp\sw-forge\work\out\3D18-H04_v1.SLDPRT",
           "应跳过不存在的候选，得到 %r" % (picked,))
    expect(dp.pick_existing([r"C:\no\a.SLDPRT"], exists=lambda p: False) is None,
           "全不存在时应回 None")


def _a3_overflow_result() -> dict:
    """T41 现场尺寸：A3/1:1 四视图 510.0×329.6 mm，视图4 压标题栏。"""
    def view(name: str, kind: str, rect: list[float]) -> dict:
        return {"name": name, "kind": kind, "targetOutlineMm": rect,
                "outlineAfterMm": rect}

    return {
        "paperMm": [420.0, 297.0],
        "sheetScale": {"scale": 1.0},
        "autoLayout": {
            "mode": "grid",
            "paperMm": [420.0, 297.0],
            "marginMm": 10.0,
            "gapMm": 12.0,
            "overflow": True,
            "overlapsTitleBlock": ["工程图视图4"],
            "views": [
                view("工程图视图1", "front", [20, 60, 220, 290]),
                view("工程图视图2", "top", [20, 20, 220, 107.6]),
                view("工程图视图3", "right", [232, 60, 352, 260]),
                view("工程图视图4", "iso", [20, 300, 186, 390]),
            ],
        },
    }


def test_guard_verdict() -> None:
    result = _a3_overflow_result()
    blocked = dp.guard_verdict(result, policy="block")
    expect(isinstance(blocked, dict) and blocked.get("blocked") is True,
           "A3 超限 + block 应阻断，得到 %r" % (blocked,))
    expect(blocked.get("code") == "DRAWING_LAYOUT_OVERFLOW", "阻断码应为 DRAWING_LAYOUT_OVERFLOW")
    paper = blocked.get("paperSuggestion") or {}
    expect(paper.get("key") == "a2", "应建议换 A2，得到 %r" % (paper,))
    expect(blocked.get("requiredContentMm") == [510.0, 329.6],
           "应带所需内容尺寸，得到 %r" % (blocked.get("requiredContentMm"),))
    expect("layoutPolicy" in (blocked.get("hint") or ""),
           "hint 要给出放行写法：%r" % (blocked.get("hint"),))
    expect(blocked.get("scaleSuggestion"), "同时应给标准比例建议")

    expect(dp.guard_verdict(result, policy="suggest") is None, "suggest 不应阻断")
    expect(dp.guard_verdict(result, policy="allow") is None, "allow 不应阻断")

    ok_result = _a3_overflow_result()
    ok_result["paperMm"] = [594.0, 420.0]
    ok_result["autoLayout"]["paperMm"] = [594.0, 420.0]
    ok_result["autoLayout"]["overflow"] = False
    ok_result["autoLayout"]["overlapsTitleBlock"] = []
    expect(dp.guard_verdict(ok_result, policy="block") is None,
           "布局正常时不应阻断")

    broken = {"paperMm": [420.0, 297.0], "autoLayout": {"views": "not-a-list"}}
    verdict = dp.guard_verdict(broken, policy="block")
    expect(verdict is None or verdict.get("blocked") is not True,
           "建议算不出来时不能反过来拦正常出图，得到 %r" % (verdict,))


def test_scale_ratio() -> None:
    expect(dp.parse_scale(None) == 1.0, "None 比例应回落 1.0")
    expect(abs(dp.parse_scale("1:2") - 0.5) < 1e-9, "1:2 应解析成 0.5")
    expect(abs(dp.parse_scale("2:1") - 2.0) < 1e-9, "2:1 应解析成 2.0")
    expect(abs(dp.parse_scale("1：2") - 0.5) < 1e-9, "全角冒号应归一")
    expect(abs(dp.parse_scale(0.4) - 0.4) < 1e-9, "数值比例原样")
    try:
        dp.parse_scale("abc")
    except dp.DrawingParamError:
        pass
    else:
        raise AssertionError("非法比例应报 DrawingParamError")
    for bad in (True, 0, -1):
        try:
            dp.parse_scale(bad)
        except dp.DrawingParamError:
            continue
        raise AssertionError("布尔/非正比例应报错：%r" % (bad,))

    num, den, label = dp.scale_ratio(0.5)
    expect((num, den, label) == (1, 2, "1:2"),
           "0.5 应写成 Sheet.SetScale(1, 2)，得到 %r" % ((num, den, label),))
    num, den, label = dp.scale_ratio(2.0)
    expect((num, den, label) == (2, 1, "2:1"),
           "2.0 应写成 (2, 1)，得到 %r" % ((num, den, label),))
    num, den, label = dp.scale_ratio(1.0)
    expect((num, den, label) == (1, 1, "1:1"),
           "1:1 应写成 (1, 1)，得到 %r" % ((num, den, label),))
    num, den, label = dp.scale_ratio(0.4)
    expect(num == 2 and den == 5 and label == "1:2.5",
           "0.4 应是 2/5 且标签 1:2.5，得到 %r" % ((num, den, label),))
    num, den, label = dp.scale_ratio(0.05)
    expect((num, den) == (1, 20) and label == "1:20",
           "0.05 应是 1/20，得到 %r" % ((num, den, label),))
    num, den, label = dp.scale_ratio(0.37)
    expect(num == 37 and den == 100, "非标比例应按 limit_denominator 折成 37/100，得到 %r"
           % ((num, den, label),))


def test_auto_switch_target() -> None:
    blocked = dp.guard_verdict(_a3_overflow_result(), policy="block")
    target = dp.auto_switch_target(blocked, "a3", 1.0)
    expect(isinstance(target, dict), "有建议时应给出切换目标，得到 %r" % (target,))
    expect(target["to"]["paper"] == "a2" and target["to"]["paperLabel"] == "A2",
           "应换到 A2，得到 %r" % (target["to"],))
    expect(target["from"] == {"paper": "a3", "scale": 1.0}, "from 应记原幅面/比例")
    assert_scale = target["to"]["scale"]
    expect(abs(assert_scale - 1.0) < 1e-9,
           "幅面建议写明当前比例就放得下时应保留 1:1，不能跟着再缩到 0.5，"
           "得到 %r" % (assert_scale,))
    expect(target["to"]["scaleLabel"] is None, "换幅面够用时不应带比例建议标签")
    expect(target["reason"], "reason 要带守卫给出的原因")

    expect(dp.auto_switch_target(None, "a3", 1.0) is None, "没阻断就没有目标")
    expect(dp.auto_switch_target({"blocked": False}, "a3", 1.0) is None,
           "blocked=False 不切换")
    expect(dp.auto_switch_target({"blocked": True}, "a3", 1.0) is None,
           "只有阻断没有建议时不切换（不能瞎猜幅面）")
    only_paper = {"blocked": True, "paperSuggestion": {"key": "a2", "label": "A2"}}
    t2 = dp.auto_switch_target(only_paper, "a3", 0.5)
    expect(t2["to"]["paper"] == "a2" and t2["to"]["scale"] == 0.5,
           "只有幅面建议时比例保持原值，得到 %r" % (t2["to"],))
    paper_needs_smaller = {"blocked": True,
                           "paperSuggestion": {"key": "a1", "label": "A1",
                                               "fitsAtCurrentScale": False},
                           "scaleSuggestion": {"scale": 0.5, "label": "1:2"}}
    t2b = dp.auto_switch_target(paper_needs_smaller, "a3", 1.0)
    expect(t2b["to"]["paper"] == "a1" and t2b["to"]["scale"] == 0.5,
           "幅面建议明确当前比例放不下时才同时降比例，得到 %r" % (t2b["to"],))
    only_scale = {"blocked": True, "scaleSuggestion": {"scale": 0.5, "label": "1:2"}}
    t3 = dp.auto_switch_target(only_scale, "a3", 1.0)
    expect(t3["to"]["paper"] == "a3" and t3["to"]["scale"] == 0.5,
           "只有比例建议时幅面保持原值，得到 %r" % (t3["to"],))


def main() -> int:
    tests = (test_view_aliases, test_layout_policy, test_model_candidates,
             test_guard_verdict, test_scale_ratio, test_auto_switch_target)
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as exc:
            failed += 1
            print("FAIL %s: %s" % (fn.__name__, exc))
        else:
            print("PASS %s" % fn.__name__)
    print("%d/%d passed" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
