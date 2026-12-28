# -*- coding: utf-8 -*-
"""T41 第三切片离线回归：版面利用与均衡布局（纯规则，不碰 SolidWorks）。

核心两条：
1. ``block_bottom_mm`` 在"能整块避开右下标题栏带"时把块放在带上居中；
2. ``analyze_balance`` 能把"旧落位（全可用区居中）造成的上半部偏空"判成
   ``LAYOUT_OFF_CENTER_V``，把新落位判成均衡。

夹具尺寸取自实机样本：A3/0.5 四视图（3D18-H04 现场"上半部偏空"）、
A2/1:2 四视图（圆盘提手座_v2 实测轮廓，块高 339.4 刚好进 A2 的带上）、
A2/1:2 五视图（壳体_v3 正样本，宽度更大但同样能进带）。

用法：
    D:\\Python\\python.exe scripts\\regression_t41_layout_balance.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import drawing_layout_fit as fit  # noqa: E402

A3 = [420.0, 297.0]
A2 = [594.0, 420.0]
MARGIN = 10.0
GAP = 12.0


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _view(name: str, kind: str, rect: list[float]) -> dict:
    return {"name": name, "kind": kind, "targetOutlineMm": rect,
            "outlineAfterMm": rect}


def a3_four_view_block(bottom: float) -> list[dict]:
    """A3 四视图块（front 90×60、top 90×60、right 90×60、iso 110×150）。

    ``bottom`` 给块底：旧逻辑取全可用区居中 73.5，新逻辑取带上居中 95.775。
    left 固定 53（块宽 314 在 400 可用宽里居中）。
    """
    left = 53.0
    front_y0 = bottom + GAP + 60.0
    front_cy = front_y0 + 30.0
    return [
        _view("工程图视图1", "front", [left, front_y0, left + 90.0, front_y0 + 60.0]),
        _view("工程图视图2", "top", [left, bottom, left + 90.0, bottom + 60.0]),
        _view("工程图视图3", "right",
              [left + 90.0 + GAP, front_cy - 30.0,
               left + 90.0 + GAP + 90.0, front_cy + 30.0]),
        _view("工程图视图4", "iso",
              [left + 180.0 + 2 * GAP, bottom,
               left + 180.0 + 2 * GAP + 110.0, bottom + 150.0]),
    ]


def a2_tangshou_v2() -> list[dict]:
    """圆盘提手座_v2 实测轮廓（A2/1:2 四视图，2026-12-26 实机回读）。"""
    return [
        _view("工程图视图1", "front", [34.6254, 162.9042, 221.4254, 379.7042]),
        _view("工程图视图2", "top", [34.6254, 40.2958, 221.4254, 150.9042]),
        _view("工程图视图3", "right", [233.4254, 162.9042, 344.0338, 379.7042]),
        _view("工程图视图4", "iso", [356.0338, 70.0, 559.3746, 357.7958]),
    ]


def a2_five_view_v3() -> list[dict]:
    """壳体_v3 A2/1:2 五视图（正样本，块比提手座更大，宽度接近可用区）。"""
    return [
        _view("视图1", "front", [34.0, 150.0, 250.0, 380.0]),
        _view("视图2", "top", [34.0, 30.0, 250.0, 140.0]),
        _view("视图3", "right", [262.0, 150.0, 400.0, 380.0]),
        _view("视图4", "iso", [412.0, 120.0, 570.0, 372.0]),
        _view("视图5", "section", [412.0, 30.0, 570.0, 110.0]),
    ]


# ---------------------------------------------------------------- 落位规则

def test_block_bottom_reserve_band() -> None:
    bottom, mode = fit.block_bottom_mm(150.0, A3, MARGIN)
    reserve = fit.title_block_reserve_mm(A3, MARGIN)
    reserve_h = reserve[3] - reserve[1]
    expect(mode == "reserve_band", "块高 150 应能整块避开 A3 标题栏带")
    band_h = (A3[1] - 2 * MARGIN) - reserve_h
    expect(abs(bottom - (MARGIN + reserve_h + (band_h - 150.0) / 2.0)) < 1e-6,
           "带上居中公式不对：%.3f" % bottom)
    expect(bottom >= MARGIN + reserve_h - 1e-6, "块底不能低于标题栏顶")
    # 旧逻辑（全可用区居中）会比新逻辑低 reserve_h/2 ≈ 22.3 mm
    old_bottom = MARGIN + (277.0 - 150.0) / 2.0
    expect(bottom - old_bottom > 20.0, "新落位应比旧居中明显上移")


def test_block_bottom_fallback_when_too_tall() -> None:
    bottom, mode = fit.block_bottom_mm(260.0, A3, MARGIN)
    expect(mode == "centered", "块高超过带上高度时应退回全可用区居中")
    expect(abs(bottom - (MARGIN + (277.0 - 260.0) / 2.0)) < 1e-6, "退回居中公式不对")
    # A2 提手座块高 339.4 刚好进带（A2 带高 340）
    bottom2, mode2 = fit.block_bottom_mm(339.4, A2, MARGIN)
    expect(mode2 == "reserve_band", "339.4 应刚好进 A2 的带上（340）")


def test_a2_tangshou_band_symmetry() -> None:
    views = a2_tangshou_v2()
    rects = [v["outlineAfterMm"] for v in views]
    ys = [r[1] for r in rects]
    total_h = max(r[3] for r in rects) - min(ys)
    bottom, mode = fit.block_bottom_mm(total_h, A2, MARGIN)
    expect(mode == "reserve_band", "提手座 v2 块高 339.4 应在 A2 带上居中")
    # 旧落位（全可用区居中）应被判定偏下
    old = fit.analyze_balance(a2_tangshou_v2(), A2, MARGIN)
    expect(old["balanced"] is False, "旧落位应被判不均衡")
    codes = {i["code"] for i in old["issues"]}
    expect("LAYOUT_OFF_CENTER_V" in codes, "旧落位应报 LAYOUT_OFF_CENTER_V，实际 %s" % codes)
    expect(old["offCenterMm"]["dyMm"] < -20.0, "旧落位应偏下 20 mm 以上")
    # 新落位：整块上移 (bottom - 原块底)
    dx_mm = bottom - min(ys)
    moved = [_view(v["name"], v["kind"],
                   [v["outlineAfterMm"][0], v["outlineAfterMm"][1] + dx_mm,
                    v["outlineAfterMm"][2], v["outlineAfterMm"][3] + dx_mm])
             for v in views]
    new = fit.analyze_balance(moved, A2, MARGIN)
    expect("LAYOUT_OFF_CENTER_V" not in {i["code"] for i in new["issues"]},
           "新落位不应再报垂直偏移")
    band = new["marginsBandMm"]
    expect(abs(band["bottomMm"] - band["topMm"]) < 1.5,
           "新落位上下带内留白应基本对称：%.2f / %.2f" % (band["bottomMm"], band["topMm"]))


# ---------------------------------------------------------------- 利用率与空带

def test_a3_half_empty_detected() -> None:
    old = fit.analyze_balance(a3_four_view_block(73.5), A3, MARGIN)   # 旧落位
    new = fit.analyze_balance(a3_four_view_block(95.775), A3, MARGIN)  # 新落位
    expect("LAYOUT_OFF_CENTER_V" in {i["code"] for i in old["issues"]},
           "旧落位应报垂直偏移")
    expect(old["offCenterMm"]["dyMm"] < -15.0, "旧落位 dy 应明显为负")
    expect("LAYOUT_OFF_CENTER_V" not in {i["code"] for i in new["issues"]},
           "新落位不应报垂直偏移")
    expect(new["balanced"] is True, "新落位应整体判均衡，issues=%s" % new["issues"])
    expect(abs(new["offCenterMm"]["dyMm"]) < 1.0, "带上居中后 dy 应接近 0")
    # 带内上下留白对称
    expect(abs(new["marginsBandMm"]["bottomMm"] - new["marginsBandMm"]["topMm"]) < 1.0,
           "带上居中后上下留白应相等")


def test_underused_and_too_sparse() -> None:
    tiny = [_view("视图1", "front", [20.0, 20.0, 80.0, 60.0])]
    bal = fit.analyze_balance(tiny, A3, MARGIN)
    codes = {i["code"] for i in bal["issues"]}
    expect("LAYOUT_UNDERUSED" in codes, "单个小视图应报 LAYOUT_UNDERUSED")
    expect(bal["inkRatio"] < 0.12, "inkRatio 应低于阈值")
    # 四视图摊得很开：块内密度低
    spread = [
        _view("视图1", "front", [20.0, 20.0, 70.0, 60.0]),
        _view("视图2", "top", [20.0, 200.0, 70.0, 240.0]),
        _view("视图3", "right", [300.0, 20.0, 350.0, 60.0]),
        _view("视图4", "iso", [300.0, 200.0, 350.0, 240.0]),
    ]
    bal2 = fit.analyze_balance(spread, A3, MARGIN)
    expect("LAYOUT_TOO_SPARSE" in {i["code"] for i in bal2["issues"]},
           "视图摊开应报 LAYOUT_TOO_SPARSE，实际 %s" % {i["code"] for i in bal2["issues"]})
    expect(bal2["density"] < fit.BALANCE_DEFAULTS["min_density"], "density 应低于阈值")


def test_too_tight() -> None:
    # 2×2 紧贴（gap 0）：块 200×200，四视图各 100×100 → density = 1.0
    # 块按新规则落在 A3 带上居中（bottom=70.775、left=110），不夹带偏边问题。
    tight = [
        _view("视图1", "front", [110.0, 170.775, 210.0, 270.775]),
        _view("视图2", "top", [110.0, 70.775, 210.0, 170.775]),
        _view("视图3", "right", [210.0, 170.775, 310.0, 270.775]),
        _view("视图4", "iso", [210.0, 70.775, 310.0, 170.775]),
    ]
    bal = fit.analyze_balance(tight, A3, MARGIN)
    codes = {i["code"] for i in bal["issues"]}
    expect("LAYOUT_TOO_TIGHT" in codes, "视图紧贴应报 LAYOUT_TOO_TIGHT，实际 %s" % codes)
    expect(any(s["code"] == "INCREASE_GAP" for s in bal["suggestions"]),
           "紧贴时应给 INCREASE_GAP 建议")


# ---------------------------------------------------------------- 边界与正样本

def test_v3_five_view_positive() -> None:
    views = a2_five_view_v3()
    bal = fit.analyze_balance(views, A2, MARGIN)
    expect(bal["viewCount"] == 5, "五视图应被识别")
    expect("LAYOUT_TOO_TIGHT" not in {i["code"] for i in bal["issues"]},
           "正样本不应报过挤")
    # V3 正样本允许偏下（落在带外但在可用区内），只要求不报"越过安全边"类问题
    expect(bal["status"] == "ok", "正样本应有可量结果")


def test_skipped_and_odd_input() -> None:
    empty = fit.analyze_balance([], A3, MARGIN)
    expect(empty["status"] == "skipped" and empty["balanced"] is None,
           "空输入应 skipped 且不给 balanced 结论")
    # 退化矩形（宽或高为 0）应被忽略
    zero = [_view("视图1", "front", [10.0, 10.0, 10.0, 50.0]),
            _view("视图2", "top", [20.0, 20.0, 80.0, 20.0])]
    bal = fit.analyze_balance(zero, A3, MARGIN)
    expect(bal["status"] == "skipped", "全退化矩形应 skipped")
    # 缺字段的记录不应抛异常
    bad = [{"name": "x"}, {"outlineMm": [1, 2]}, None]
    bal2 = fit.analyze_balance(bad, A3, MARGIN)
    expect(bal2["status"] == "skipped", "非法记录应被跳过而不是抛错")


TESTS = [
    test_block_bottom_reserve_band,
    test_block_bottom_fallback_when_too_tall,
    test_a2_tangshou_band_symmetry,
    test_a3_half_empty_detected,
    test_underused_and_too_sparse,
    test_too_tight,
    test_v3_five_view_positive,
    test_skipped_and_odd_input,
]


def main() -> int:
    failed = 0
    for fn in TESTS:
        try:
            fn()
            print("PASS %s" % fn.__name__)
        except AssertionError as exc:
            failed += 1
            print("FAIL %s: %s" % (fn.__name__, exc))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("ERROR %s: %s: %s" % (fn.__name__, type(exc).__name__, exc))
    total = len(TESTS)
    print("T41 layout balance offline regression: %d/%d PASS" % (total - failed, total))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
