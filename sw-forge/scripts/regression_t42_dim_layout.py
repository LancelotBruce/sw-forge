# -*- coding: utf-8 -*-
"""T42 离线回归：工程图尺寸标注互避让/自动摆位（纯规则 + 假 COM arrange）。

不连接 SolidWorks。

用法：
    python.exe scripts\\regression_t42_dim_layout.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import drawing_dim_layout as dl  # noqa: E402
import sw_drawing_anno as anno  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_box_rules() -> None:
    w, h = dl.text_box_size_mm("120", 3.5)
    expect(2.0 < w < 10.0 and h > 3.5, f"3 位数字框尺寸不对：{(w, h)}")
    w2, _ = dl.text_box_size_mm("4×直径9 通孔", 3.5)
    expect(w2 > w, "CJK 多字符应更宽")
    _, h2 = dl.text_box_size_mm("第一行\n第二行", 3.5)
    expect(h2 > h * 1.8, "多行应明显更高")
    a = [0, 0, 10, 5]
    b = [9, 4, 20, 9]
    c = [11, 0, 20, 5]
    expect(dl.boxes_overlap(a, b), "角部相交应判重叠")
    expect(not dl.boxes_overlap(a, c), "分离框不应判重叠")
    expect(dl.box_inside([5, 5, 100, 100], [594, 420], 5), "框在纸内")
    expect(not dl.box_inside([1, 5, 100, 100], [594, 420], 5), "越左边界应判出界")


def test_pair_avoidance() -> None:
    dims = [
        {"name": "D1", "view": "工程图视图1", "textMm": [100.0, 100.0], "text": "Ø120"},
        {"name": "D2", "view": "工程图视图1", "textMm": [101.0, 100.0], "text": "R20"},
    ]
    plan = dl.plan_dimension_layout(dims, paper_mm=[594, 420])
    expect(len(plan["conflictsBefore"]) == 1, f"初始应检出 1 对重叠：{plan['conflictsBefore']}")
    expect(not plan["conflictsAfter"], f"避让后不应再重叠：{plan['conflictsAfter']}")
    by = {p["name"]: p for p in plan["placements"]}
    expect(not by["D1"]["moved"], "先建那条应保持不动")
    expect(by["D2"]["moved"] and by["D2"]["displacementMm"] > 0, "后建那条应挪开")
    expect(plan["summary"]["conflictCountBefore"] == 1
           and plan["summary"]["conflictCountAfter"] == 0, f"统计不对：{plan['summary']}")
    expect(not plan["unresolved"], "应完全解决")


def test_chain_conflicts() -> None:
    dims = [
        {"name": "A", "textMm": [100.0, 100.0], "text": "Ø50 H8"},
        {"name": "B", "textMm": [101.0, 100.0], "text": "4×Ø9 通孔"},
        {"name": "C", "textMm": [101.5, 100.2], "text": "PCD70 45度均布"},
    ]
    plan = dl.plan_dimension_layout(dims, paper_mm=[594, 420])
    expect(len(plan["conflictsBefore"]) >= 2, f"三条应形成冲突链：{plan['conflictsBefore']}")
    expect(not plan["conflictsAfter"], f"处理后不应重叠：{plan['conflictsAfter']}")
    placed = {p["name"]: p["boxAfterMm"] for p in plan["placements"]}
    for i, a in enumerate(plan["placements"]):
        for b in plan["placements"][i + 1:]:
            expect(not dl.boxes_overlap(a["boxAfterMm"], b["boxAfterMm"]),
                   f"{a['name']} 与 {b['name']} 仍重叠")
    by = {p["name"]: p for p in plan["placements"]}
    expect(not by["A"]["moved"] and by["B"]["moved"] and by["C"]["moved"],
           "连通分量应只保最早 A，B/C 挪开")
    expect(len(placed) == 3, "三条都应保留")


def test_title_block_and_bounds() -> None:
    paper = [594.0, 420.0]
    reserve = [428.0, 10.0, 584.0, 80.0]
    dims = [
        {"name": "T1", "textMm": [500.0, 40.0], "text": "Ø200"},      # 在标题栏里
        {"name": "E1", "textMm": [591.0, 200.0], "text": "120"},       # 越右纸边
    ]
    plan = dl.plan_dimension_layout(dims, paper_mm=paper, obstacles=[reserve])
    by = {p["name"]: p for p in plan["placements"]}
    for nm in ("T1", "E1"):
        p = by[nm]
        expect(p["moved"], f"{nm} 应被挪动")
        expect(dl.box_inside(p["boxAfterMm"], paper, 5.0), f"{nm} 新位置应回到纸内")
        expect(not dl.boxes_overlap(p["boxAfterMm"], reserve), f"{nm} 新位置应避开标题栏")
    expect(not plan["conflictsAfter"], "标题栏/越界处理不应引入新重叠")


def test_unresolved_keeps_original() -> None:
    # 纸很小，两条大标注无论怎么挪都放不下 -> 保留原位并报 unresolved，不乱挪。
    dims = [
        {"name": "U1", "textMm": [20.0, 20.0], "text": "4×Ø9 通孔 PCD70 均布"},
        {"name": "U2", "textMm": [21.0, 20.0], "text": "4×Ø9 通孔 PCD70 均布"},
    ]
    plan = dl.plan_dimension_layout(dims, paper_mm=[30, 30], margin_mm=2.0, max_ring=2)
    by = {p["name"]: p for p in plan["placements"]}
    expect(plan["unresolved"], f"应报 unresolved：{plan['summary']}")
    expect(not by["U2"]["moved"] and by["U2"]["afterMm"] == by["U2"]["beforeMm"],
           "无干净候选时应保留原位")
    expect(len(plan["conflictsAfter"]) >= 1, "未解决时应如实保留冲突")


class FakeDim:
    def __init__(self, name: str, value_mm: float):
        self.FullName = name
        self.SystemValue = value_mm * 0.001

    def GetType(self) -> int:
        return 0


class FakeAnn:
    def __init__(self, pos_mm, prefix="", suffix="", all_text=""):
        self.pos_mm = [float(pos_mm[0]), float(pos_mm[1])]
        self.prefix = prefix
        self.suffix = suffix
        self.all_text = all_text

    def GetPosition(self):
        return (self.pos_mm[0] * 0.001, self.pos_mm[1] * 0.001, 0.0)

    def SetPosition(self, x_m, y_m, z_m):
        self.pos_mm = [x_m * 1000.0, y_m * 1000.0]
        return True


class FakeDD:
    def __init__(self, name: str, value_mm: float, pos_mm, prefix="Ø", suffix=""):
        self.name = name
        self.value_mm = value_mm
        self.ann = FakeAnn(pos_mm, prefix=prefix, suffix=suffix)
        self.dim = FakeDim(name, value_mm)

    def GetDimension2(self, idx: int):
        return self.dim if idx == 0 else None

    def GetAnnotation(self):
        return self.ann

    def GetText(self, which: int):
        if which == 1:
            return self.ann.prefix
        if which == 2:
            return self.ann.suffix
        return self.ann.all_text


class FakeView:
    def __init__(self, name: str, vtype: int, dds):
        self.Name = name
        self.Type = vtype
        self.dds = dds

    def GetDisplayDimensionCount(self):
        return len(self.dds)

    def GetDisplayDimensions(self):
        return list(self.dds)

    def GetNextView(self):
        return None


class FakeSheet:
    def __init__(self, width_mm=594.0, height_mm=420.0):
        self.width_m = width_mm / 1000.0
        self.height_m = height_mm / 1000.0

    def GetProperties(self):
        return [6.0, 1.0, 1.0, 1.0, 1.0, self.width_m, self.height_m]

    def GetName(self):
        return "图纸1"


class FakeDRW:
    def __init__(self, dds, paper=(594.0, 420.0)):
        self.view = FakeView("工程图视图1", 6, dds)
        self.sheet = FakeSheet(*paper)
        self.redraws = 0

    def GetFirstView(self):
        return self.view

    def GetCurrentSheet(self):
        return self.sheet

    def GraphicsRedraw2(self):
        self.redraws += 1
        return True


def make_fixture():
    dds = [
        FakeDD("D1@工程图视图1", 120.0, [100.0, 100.0]),
        FakeDD("D2@工程图视图1", 20.0, [101.0, 100.0], prefix="R"),
    ]
    return FakeDRW(dds), dds


def test_arrange_dry_run_then_apply() -> None:
    drw, dds = make_fixture()
    before = [list(dd.ann.pos_mm) for dd in dds]
    res = anno.drawing_dimensions(drw, action="arrange", dry_run=True)
    expect(res["ok"] and res["action"] == "arrange" and res["dryRun"], f"回包不对：{res}")
    expect(res["moved"] == ["D2@工程图视图1"], f"应只挪 D2：{res['moved']}")
    expect(res["summary"]["conflictCountBefore"] == 1
           and res["summary"]["conflictCountAfter"] == 0, f"统计不对：{res['summary']}")
    expect([list(dd.ann.pos_mm) for dd in dds] == before, "dryRun 不应改位置")
    expect(drw.redraws == 0, "dryRun 不应重绘")
    # 应用
    res2 = anno.drawing_dimensions(drw, action="arrange")
    expect(res2["ok"] and not res2["dryRun"] and res2["failed"] == [], f"应用失败：{res2}")
    expect(res2["moved"] == ["D2@工程图视图1"], f"应挪 D2：{res2['moved']}")
    expect(drw.redraws == 1, "应用后应重绘一次")
    expect(dds[0].ann.pos_mm == before[0], "D1 不应动")
    expect(dds[1].ann.pos_mm != before[1], "D2 应已移动")
    expect(res2["beforeAfter"]["D2@工程图视图1"]["afterMm"] == dds[1].ann.pos_mm,
           "回读落点应与实际一致")


def test_arrange_default_title_block() -> None:
    dds = [FakeDD("T1@工程图视图1", 200.0, [500.0, 40.0], prefix="Ø")]
    drw = FakeDRW(dds)
    res = anno.drawing_dimensions(drw, action="arrange", dry_run=True)
    expect(res["ok"] and res["moved"] == ["T1@工程图视图1"], f"标题栏内标注应挪出：{res}")
    p = res["placements"][0]
    reserve = [594 - 10 - 594 * 0.34, 10, 584, 10 + 420 * 0.15]
    expect(not dl.boxes_overlap(p["boxAfterMm"], reserve), f"应避开标题栏：{p}")
    # 关掉避标题栏时应保持不动
    res2 = anno.drawing_dimensions(drw, action="arrange", dry_run=True,
                                  avoid_title_block=False)
    expect(res2["moved"] == [], f"不限标题栏时不应挪：{res2['moved']}")


def test_arrange_no_dims() -> None:
    drw = FakeDRW([])
    res = anno.drawing_dimensions(drw, action="arrange")
    expect(res["ok"] and res["summary"]["count"] == 0, f"空图应正常返回：{res}")


def main() -> int:
    tests = [
        test_box_rules,
        test_pair_avoidance,
        test_chain_conflicts,
        test_title_block_and_bounds,
        test_unresolved_keeps_original,
        test_arrange_dry_run_then_apply,
        test_arrange_default_title_block,
        test_arrange_no_dims,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print("PASS %s" % fn.__name__)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL %s: %s: %s" % (fn.__name__, type(exc).__name__, exc))
    print("%d/%d PASS" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())