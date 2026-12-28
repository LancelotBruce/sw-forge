# -*- coding: utf-8 -*-
"""G1 离线回归：工程图图面自检报告（纯规则，不碰 SolidWorks）。

用法：
    D:\\Python\\python.exe scripts\\regression_drawing_review_g1.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
DRAWING_PY = ROOT / "packages" / "drawing" / "py"
for path in (CORE_PY, DRAWING_PY):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from drawing_review import build_report, budget_skip_reason  # noqa: E402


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
         "outlineMm": [150.0, 60.0, 240.0, 160.0], "dimCount": 1},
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
    expect(r["checks"]["viewBounds"]["titleBlockCollision"]["status"] == "pass",
           "视图与标题栏无重叠应通过")
    expect(r["checks"]["dimensionText"]["status"] == "pass", "文本应通过")
    expect(r["checks"]["modelDimensions"]["status"] == "pass", "模型尺寸应通过")
    expect(r["checks"]["modelDimensions"]["imported"] == 2, "应导入 2 条")


def test_failures_aggregate() -> None:
    sheet, views, dims, md = base()
    views[1]["scale"] = 2.0
    views[1]["outlineMm"] = [250.0, 60.0, 320.0, 160.0]   # 超出 297 纸边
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


def test_title_block_and_view_acceptance() -> None:
    sheet, views, dims, md = base()
    title_ok = {
        "available": True, "noteCount": 60,
        "notes": [
            {"name": "细节项目221", "text": "双钩船锚", "propertyLink": "双钩船锚"},
            {"name": "细节项目222", "text": "ANCHOR-T16T18", "propertyLink": "ANCHOR-T16T18"},
            {"name": "细节项目230", "text": "材质 45钢", "propertyLink": "材质 45钢"},
        ],
    }
    r = build_report(sheet, views, dims, md,
                     expected_views=["工程图视图1", "工程图视图2"],
                     expected_view_count=2,
                     expect_title={"name": "双钩船锚", "code": "ANCHOR-T16T18",
                                   "material": "45钢"},
                     title_block=title_ok)
    expect(r["checks"]["titleBlock"]["status"] == "pass", f"标题栏应 pass：{r['issues']}")
    expect(r["checks"]["viewCompleteness"]["status"] == "pass", "视图完整性应 pass")
    expect(r["summary"]["status"] == "pass", f"验收应 pass：{r['issues']}")

    title_bad = {
        "available": True, "noteCount": 60,
        "notes": [
            {"name": "细节项目221", "text": "“图样名称”",
             "propertyLink": '$PRPSHEET:"名称"'},
            {"name": "细节项目222", "text": "“图样代号”",
             "propertyLink": '$PRPSHEET:"代号"'},
            {"name": "细节项目230", "text": "材质 <未指定>",
             "propertyLink": '$PRPSHEET:"材料"'},
        ],
    }
    r2 = build_report(sheet, views, dims, md,
                      expected_view_count=4,
                      expect_title={"名称": "双钩船锚", "代号": "ANCHOR-T16T18"},
                      title_block=title_bad)
    found = codes(r2)
    expect("TITLE_PLACEHOLDER" in found, "应报标题栏占位")
    expect("TITLE_FIELD_MISSING" in found, "应报期望字段缺失")
    expect("VIEW_MISSING" in found, "应报视图数量不符")
    expect(r2["checks"]["titleBlock"]["status"] == "fail", "标题栏应 fail")
    expect(r2["checks"]["viewCompleteness"]["status"] == "fail", "视图完整性应 fail")
    expect(r2["summary"]["status"] == "fail" and not r2["summary"]["passed"],
           "有 ERROR 应 fail")


def test_title_link_unresolved() -> None:
    sheet, views, dims, md = base()
    title_bad = {
        "available": True, "noteCount": 10,
        "notes": [{"name": "n1", "text": '$PRPSHEET:"名称"',
                   "propertyLink": '$PRPSHEET:"名称"'}],
    }
    r = build_report(sheet, views, dims, md, title_block=title_bad)
    expect("TITLE_LINK_UNRESOLVED" in codes(r), "未解析公式应报 TITLE_LINK_UNRESOLVED")
    expect(r["checks"]["titleBlock"]["status"] == "fail", "标题栏应 fail")


def test_title_block_overlap() -> None:
    sheet, views, dims, md = base()
    # 模拟 A3 网格回退：视图4 压到右下标题栏预留区。
    views[1]["outlineMm"] = [180.0, 30.0, 390.0, 100.0]
    r = build_report(sheet, views, dims, md)
    vb = r["checks"]["viewBounds"]
    expect(vb["titleBlockCollision"]["status"] == "fail", "标题栏重叠应 fail")
    expect(any(c["view"] == "工程图视图2"
               for c in vb["titleBlockCollision"]["collisions"]),
           "应列出重叠视图")
    found = codes(r)
    expect("VIEW_TITLE_BLOCK_OVERLAP" in found, f"应报标题栏重叠：{found}")
    expect(vb["status"] == "fail", "标题栏重叠应让 viewBounds fail")
    expect(r["summary"]["status"] == "fail", "标题栏重叠应让总评 fail")


def test_budget_partial_review() -> None:
    expect(budget_skip_reason(100, None, "modelDims") is None, "无预算不应跳")
    expect(budget_skip_reason(100, 0, "modelDims") is None, "0 预算=不限")
    expect(budget_skip_reason(50, 80, "modelDims") is None, "未超预算不应跳")
    r = budget_skip_reason(90, 80, "modelDims")
    expect(r and "modelDims" in r and "budgetMs=80" in r, f"超预算提示不对：{r}")
    # 实机基线（2026-12-28 V3）：modelDims≈110s、titleBlock≈11s；必须按
    # 「已用+预计」提前跳过，不能等进入 COM 后超过预算（桥会 120s 杀子进程）
    r2 = budget_skip_reason(5000, 80000, "modelDims", 120000)
    expect(r2 and "提前跳过" in r2 and "预计" in r2 and "modelDims" in r2,
           f"预计超预算应提前跳过 modelDims：{r2}")
    expect(budget_skip_reason(5000, 80000, "titleBlock", 15000) is None,
           "已用5s+预计15s 未超 80s，titleBlock 不应跳")
    expect(budget_skip_reason(70000, 80000, "titleBlock", 15000) is not None,
           "已用70s+预计15s 超 80s，titleBlock 应提前跳过")

    import types
    import drawing_review as dr

    old = {
        "sheet": dr._current_sheet_info,
        "dims": dr._collect_drawing_dims,
        "model": dr._collect_model_dims,
        "title": dr._collect_title_block,
        "sw": sys.modules.get("sw_com"),
    }
    calls = {"model": 0}
    try:
        dr._current_sheet_info = lambda drw: {
            "name": "图纸1", "drawing": "测试图", "sizeMm": [297.0, 210.0], "scale": 1.0}
        dr._collect_drawing_dims = lambda drw: []
        def fake_model(drw):
            calls["model"] += 1
            return {"available": True, "scanned": 1, "dimensions": []}
        dr._collect_model_dims = fake_model
        dr._collect_title_block = lambda drw, vals: {"available": True, "noteCount": 0, "notes": []}
        sys.modules["sw_com"] = types.SimpleNamespace(
            drawing_views=lambda drw, include_sheet=True: [])
        out = dr.review_drawing(object(), include_model_dims=True, budget_ms=0.0001)
        expect(calls["model"] == 0, "超预算应跳过 modelDims，不能继续慢扫描")
        expect(out["timing"]["partial"] is True and out["summary"]["partial"] is True,
               f"应标 partial：{out['timing']}")
        expect("modelDims" in out["summary"]["skippedPhases"],
               f"应列跳过的阶段：{out['summary']}")
        expect("elapsedMs" in out["timing"] and "phasesMs" in out["timing"],
               f"应回传分阶段耗时：{out['timing']}")
    finally:
        dr._current_sheet_info = old["sheet"]
        dr._collect_drawing_dims = old["dims"]
        dr._collect_model_dims = old["model"]
        dr._collect_title_block = old["title"]
        if old["sw"] is None:
            sys.modules.pop("sw_com", None)
        else:
            sys.modules["sw_com"] = old["sw"]


def main() -> None:
    tests = [
        test_clean_pass,
        test_failures_aggregate,
        test_scale_differs_sheet_only,
        test_no_views_and_missing_sheet_size,
        test_model_unavailable_and_margin_zero,
        test_limit_truncates_names,
        test_title_block_and_view_acceptance,
        test_title_link_unresolved,
        test_title_block_overlap,
        test_budget_partial_review,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print(f"G1 drawing_review offline regression: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()