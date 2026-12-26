# -*- coding: utf-8 -*-
"""T41 离线回归：工程图幅面/比例建议与标题栏碰撞（纯规则，不碰 SolidWorks）。

样例尺寸来自 2026-12-26 圆盘提手座_v1 工程图：A3/1:1 四视图标准内容
510.0×329.6 mm 放不下，改 A2 成功；A3 网格回退后视图4 压标题栏。

用法：
    D:\\Python\\python.exe scripts\\regression_t41_layout_fit.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import drawing_layout_fit as fit  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _view(name: str, kind: str, rect: list[float]) -> dict:
    return {"name": name, "kind": kind, "targetOutlineMm": rect,
            "outlineAfterMm": rect}


def a3_overflow_views() -> list[dict]:
    # 四个视图在网格回退后的目标轮廓；尺寸按 A3 现场 510.0×329.6 口径还原。
    return [
        _view("工程图视图1", "front", [20, 60, 220, 290]),
        _view("工程图视图2", "top", [20, 20, 220, 107.6]),
        _view("工程图视图3", "right", [232, 60, 352, 260]),
        _view("工程图视图4", "iso", [20, 300, 186, 390]),
    ]


def test_a3_to_a2_and_scale() -> None:
    result = {
        "paperMm": [420.0, 297.0],
        "sheetScale": {"scale": 1.0},
        "autoLayout": {
            "mode": "grid",
            "paperMm": [420.0, 297.0],
            "marginMm": 10.0,
            "gapMm": 12.0,
            "overflow": True,
            "overlapsTitleBlock": ["工程图视图4"],
            "views": a3_overflow_views(),
        },
    }
    advice = fit.advise_drawing_result(result)
    expect(advice is not None, "应生成布局建议")
    expect(advice["requiredContentMm"] == [510.0, 329.6],
           f"应还原标准内容尺寸：{advice['requiredContentMm']}")
    expect(advice["status"] == "needsAdjustment", "A3 超限应提示需调整")
    paper = advice["paperSuggestion"]
    expect(paper and paper["key"] == "a2", f"应建议 A2：{paper}")
    expect(paper["fitsAtCurrentScale"], "A2 1:1 应可容纳")
    scale = advice["scaleSuggestion"]
    expect(scale and scale["scale"] == 0.5 and scale["label"] == "1:2",
           f"应建议标准缩小比例 1:2：{scale}")
    expect(scale["fits"], "1:2 应放得下且避开标题栏")
    expect(any("标题栏" in m for m in advice["messages"]), "提示应说明标题栏重叠")


def test_a2_clean_no_advice() -> None:
    # 2026-12-26 终稿 A2/1:1 四视图实测轮廓：iso 底边 y=70 恰好贴预留区上沿，不算相交。
    views = [
        {"name": "工程图视图1", "kind": "front",
         "outlineAfterMm": [34.6254, 162.9042, 221.4254, 379.7042]},
        {"name": "工程图视图2", "kind": "top",
         "outlineAfterMm": [34.6254, 40.2958, 221.4254, 150.9042]},
        {"name": "工程图视图3", "kind": "right",
         "outlineAfterMm": [233.4254, 162.9042, 344.0338, 379.7042]},
        {"name": "工程图视图4", "kind": "iso",
         "outlineAfterMm": [356.0338, 70.0, 559.3746, 357.7958]},
    ]
    result = {
        "paperMm": [594.0, 420.0],
        "sheetScale": {"scale": 1.0},
        "autoLayout": {
            "mode": "standard", "paperMm": [594.0, 420.0],
            "marginMm": 10.0, "gapMm": 12.0,
            "overflow": False, "overlapsTitleBlock": [], "views": views,
        },
    }
    advice = fit.advise_drawing_result(result)
    expect(advice and advice["status"] == "ok", f"A2 正常应 ok：{advice}")
    expect(advice["paperSuggestion"] is None and advice["scaleSuggestion"] is None,
           "正常图不应给换幅面/缩比例建议")
    check = fit.check_title_block(views, [594.0, 420.0])
    expect(check["collisions"] == [], f"A2 终稿不应报碰撞：{check}")
    expect(check["zoneMm"] == [404.0, 10.0, 584.0, 70.0],
           f"标题栏预留区口径应一致：{check['zoneMm']}")


def test_a3_title_block_overlap_detected() -> None:
    views = [{"name": "工程图视图4", "kind": "iso",
              "outlineMm": [200.0, 30.0, 360.0, 120.0]}]
    check = fit.check_title_block(views, [420.0, 297.0])
    expect(check["zoneMm"] == [267.2, 10.0, 410.0, 54.55],
           f"A3 标题栏预留区不对：{check['zoneMm']}")
    expect(len(check["collisions"]) == 1, f"应检出 1 个重叠视图：{check}")
    hit = check["collisions"][0]
    expect(hit["view"] == "工程图视图4", "应点名重叠视图")
    expect(hit["overlapRectMm"] == [267.2, 30.0, 360.0, 54.55],
           f"重叠矩形应正确：{hit['overlapRectMm']}")


def test_required_content_grid_fallback() -> None:
    # 非标准组合（缺 front）退回目标轮廓包围盒。
    layout = {
        "gapMm": 12.0,
        "views": [
            {"kind": "top", "targetOutlineMm": [10, 10, 110, 80]},
            {"kind": "iso", "targetOutlineMm": [120, 40, 260, 150]},
        ],
    }
    expect(fit.required_content_mm(layout) == [250.0, 140.0],
           f"包围盒应覆盖所有视图：{fit.required_content_mm(layout)}")


def main() -> None:
    tests = [
        test_a3_to_a2_and_scale,
        test_a2_clean_no_advice,
        test_a3_title_block_overlap_detected,
        test_required_content_grid_fallback,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print(f"T41 layout fit offline regression: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()