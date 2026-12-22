# -*- coding: utf-8 -*-
"""G1 离线回归：工程图图面自检报告（纯规则，不碰 SolidWorks）。

用法：
    D:\\Python\\python.exe scripts\\regression_drawing_review_g1.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "drawing" / "py"))

from drawing_review import build_report  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def codes(report: dict) -> set[str]:
    return {i["code"] for i in report["issues"]}


def base():
    sheet = {"name": "图纸1", "drawing": "测试图", "sizeMm": [297.0, 210.0], "scale": 1.0}
    views = [
        {"name": "工程图视图1", "typeName": "standard", "kind": "model", "scale": 1.0,
         "outlineMm": [20.0, 20.0, 120.0, 100.0], "dimCount": 2},
        {"name": "工程图视图2", "typeName": "standard", "kind": "model", "scale": 1.0,
         "outlineMm": [150.0, 20.0, 240.0, 120.0], "dimCount": 1},
        {"name": "图纸1", "typeName": "sheet", "kind": "sheet", "scale": 1.0,
         "outlineMm": [0.0, 0.0, 297.0, 210.0], "dimCount": 0},
    ]
    dims = [
        {"name": "D1@草图1", "view": "工程图视图1", "valueMm": 18.0, "texts": ["Ø", ""]},
        {"name": "D2@草图1", "view": "工程图视图2", "valueMm": 10.0, "texts": ["R"]},
    ]
    model_dims = {
        "available": True, "model": "测试件", "path": "D:\\tmp\\测试件.SLDPRT",
        "scanned": 2,
        "dimensions": [
            {"name": "D1@草图1", "marked": True, "valueMm": 18.0},
            {"name": "D2@草图1", "marked": True, "valueMm": 10.0},
        ],
    }
    return sheet, views, dims, model_dims


def test_clean_pass() -> None:
    sheet, views, dims, md = base()
    r = build_report(sheet, views, dims, md)
    expect(r["summary"]["status"] == "pass", f"干净图应 pass：{r['issues']}")
    expect(r["summary"]["passed"] and r["summary"]["errors"] == 0, "不应有错误")
    expect(r["checks"]["viewScale"]["status"] == "pass", "比例应通过")
    expect(r["checks"]["viewScale"]["distinctScales"] == [1.0], "比例集合应为 [1.0]")
    expect(r["checks"]["viewBounds"]["status"] == "pass", "边界应通过")
    expect(r["checks"]["dimensionText"]["status"] == "pass", "文本应通过")
    expect(r["checks"]["modelDimensions"]["status"] == "pass", "模型尺寸应通过")
    expect(r["checks"]["modelDimensions"]["imported"] == 2, "应导入 2 条")


def test_failures_aggregate() -> None:
    sheet, views, dims, md = base()
    views[1]["scale"] = 2.0
    views[1]["outlineMm"] = [250.0, 20.0, 320.0, 120.0]   # 超出 297 纸边
    views[0]["outlineMm"] = [1.0, 20.0, 120.0, 100.0]     # 越过 4 mm 安全边
    dims[0]["texts"] = ["<MOD-DIAM>", ""]
    dims[1]["texts"] = ["<MOD-RADIUS>", ""]
    md["dimensions"] = [
        {"name": "D1@草图1", "marked": True, "valueMm": 18.0},
        {"name": "D2@草图1", "marked": False, "valueMm": 10.0},
        {"name": "D3@草图1", "marked": True, "valueMm": 6.0},
    ]
    md["scanned"] = 3
    r = build_report(sheet, views, dims, md)
    found = codes(r)
    for code in ("VIEW_SCALE_MISMATCH", "VIEW_OUT_OF_FRAME", "VIEW_OUT_OF_SHEET",
                 "RAW_MOD_TAG", "MODEL_DIMS_NOT_IMPORTED", "MODEL_DIMS_UNMARKED"):
        expect(code in found, f"缺少问题码 {code}，实际 {found}")
    expect(r["summary"]["status"] == "fail" and not r["summary"]["passed"], "有 ERROR 应 fail")
    expect(r["checks"]["viewScale"]["status"] == "warn", "比例不一致应 warn")
    expect(r["checks"]["viewBounds"]["status"] == "fail", "越出纸边应 fail")
    expect(r["checks"]["dimensionText"]["status"] == "fail", "原始 token 应 fail")
    expect(r["checks"]["modelDimensions"]["status"] == "warn", "缺已标记尺寸应 warn")
    expect(r["checks"]["modelDimensions"]["missingMarked"] == ["D3@草图1"], "应列出 D3 未导入")
    expect(r["checks"]["modelDimensions"]["unmarked"] == 1, "应有 1 条未标记尺寸")
    expect(sum(1 for i in r["issues"] if i["code"] == "RAW_MOD_TAG") == 2, "两处 token 各报一次")


def test_scale_differs_sheet_only() -> None:
    sheet, views, dims, md = base()
    views[0]["scale"] = 0.5
    views[1]["scale"] = 0.5
    r = build_report(sheet, views, dims, md)
    expect(r["checks"]["viewScale"]["status"] == "warn", "与图纸比例不同应 warn")
    expect(codes(r) == {"VIEW_SCALE_MISMATCH"}, f"只应报比例问题：{codes(r)}")
    expect(r["summary"]["status"] == "warn", "仅 WARN 应为 warn")


def test_no_views_and_missing_sheet_size() -> None:
    r = build_report({"name": "图纸1"}, [], [], None)
    expect("NO_VIEWS" in codes(r), "无视图应报 NO_VIEWS")
    expect(r["checks"]["viewBounds"]["status"] == "skipped", "无幅面应跳过边界检查")
    expect(r["checks"]["modelDimensions"]["status"] == "skipped", "未采集模型尺寸应 skipped")
    expect(r["summary"]["status"] == "warn", "无视图无错误应为 warn")


def test_model_unavailable_and_margin_zero() -> None:
    sheet, views, dims, _md = base()
    views[0]["outlineMm"] = [2.0, 2.0, 100.0, 100.0]
    md = {"available": False, "note": "未打开参考模型", "scanned": 0, "dimensions": []}
    r = build_report(sheet, views, dims, md, margin_mm=0)
    expect(r["checks"]["viewBounds"]["status"] == "pass", "margin=0 且在图内应通过")
    expect(r["checks"]["modelDimensions"]["status"] == "unavailable", "模型不可用应 unavailable")
    expect(r["checks"]["modelDimensions"]["note"] == "未打开参考模型", "应保留说明")


def test_limit_truncates_names() -> None:
    sheet, views, dims, md = base()
    md["dimensions"] = [
        {"name": f"D{i}@草图1", "marked": True, "valueMm": float(i)}
        for i in range(1, 6)
    ]
    md["scanned"] = 5
    r = build_report(sheet, views, dims, md, limit=2)
    mc = r["checks"]["modelDimensions"]
    expect(mc["missingMarkedCount"] == 3, "缺 3 条已标记")
    expect(len(mc["missingMarked"]) == 2, "limit=2 时输出名单应截断")


def main() -> None:
    tests = [
        test_clean_pass,
        test_failures_aggregate,
        test_scale_differs_sheet_only,
        test_no_views_and_missing_sheet_size,
        test_model_unavailable_and_margin_zero,
        test_limit_truncates_names,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print(f"G1 drawing_review offline regression: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()