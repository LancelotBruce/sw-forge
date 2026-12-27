# -*- coding: utf-8 -*-
"""T42 离线回归：工程图缺标候选清单（纯规则，不碰 SolidWorks）。

样例取 2026-12-26 圆盘提手座_v1 / 2026-12-27 3D18-H04_v1 的现场文字：
`3×M8、M6、Ø200、Ø60、70、Ø11、Ø6.40、120、8、R20、R12`，模型侧有 Ø200/70/120/8/
R20 等尺寸和 M8/M6 装饰螺纹、Ø10 光孔。

用法：
    D:\\Python\\python.exe scripts\\regression_t42_missing_dims.py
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

import drawing_missing_dims as md  # noqa: E402
import drawing_review as dr  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_tokenize() -> None:
    tokens = md.tokenize_texts(["3×M8", "Ø200", "R20", "70", "2×Ø11", "M6",
                                "Ø6.40", "4xM8"])
    expect(tokens["threads"].get("M8") == 4,
           "3×M8 与 4xM8 应取最大数量 4，得到 %r" % (tokens["threads"],))
    expect(tokens["threads"].get("M6") == 1, "M6 单条应计 1，得到 %r" % (tokens["threads"],))
    for dia in (200.0, 11.0, 6.4):
        expect(any(abs(x - dia) <= 1e-6 for x in tokens["diameters"]),
               "Ø 直径应被识别：%s，得到 %r" % (dia, tokens["diameters"]))
    expect(any(abs(x - 20.0) <= 1e-6 for x in tokens["radii"]),
           "R20 应进半径集合，得到 %r" % (tokens["radii"],))
    expect(any(abs(x - 70.0) <= 1e-6 for x in tokens["numbers"]),
           "裸数字 70 应进数字集合，得到 %r" % (tokens["numbers"],))


def test_missing_basic() -> None:
    texts = ["3×M8", "M6", "Ø200", "70", "Ø11", "120", "R20"]
    inventory = {
        "modelDims": [
            {"name": "D1@草图1", "feature": "草图1", "valueMm": 200.0, "marked": True},
            {"name": "D2@草图1", "feature": "草图1", "valueMm": 120.0, "marked": True},
            {"name": "D3@草图9", "feature": "草图9", "valueMm": 55.5, "marked": False},
        ],
        "holesMm": {"8.0": 3, "10.0": 2},
        "threads": {"M8": 3, "M6": 1},
    }
    out = md.missing_candidates(inventory, texts)
    kinds = {(c["kind"], c.get("label")) for c in out["candidates"]}
    expect(("hole", "2×Ø10") in kinds, "Ø10 光孔应成为候选，得到 %r" % (kinds,))
    expect(("hole", "3×Ø8") not in kinds,
           "M8 螺纹孔壁 Ø8 不应重复报孔，得到 %r" % (kinds,))
    expect(("dimension", "55.5") in kinds, "模型 55.5 未出现应成为候选，得到 %r" % (kinds,))
    expect(("dimension", "200") not in kinds, "Ø200 已在图面，不应报，得到 %r" % (kinds,))
    expect(("thread", "3×M8") not in kinds, "M8 已标注，不应报，得到 %r" % (kinds,))
    expect(all(c.get("priority") in (1, 2, 3) for c in out["candidates"]),
           "候选应带优先级")
    expect(out["candidates"][0]["priority"] <= out["candidates"][-1]["priority"],
           "候选应按优先级排序")
    marked = [c for c in out["candidates"] if c.get("dimName") == "D3@草图9"]
    expect(marked and marked[0]["priority"] == 3, "未标记尺寸优先级应为 3")
    expect(("dimension", "120") not in kinds, "120 已在图面，不应报，得到 %r" % (kinds,))


def test_missing_threads_and_limit() -> None:
    inventory = {"threads": {"M8": 3, "M6": 1}, "holesMm": {}}
    out = md.missing_candidates(inventory, ["Ø200"])
    labels = {c["label"] for c in out["candidates"]}
    expect("3×M8" in labels and "1×M6" in labels,
           "未标注的两组螺纹都应成为候选，得到 %r" % (labels,))

    many = {"modelDims": [{"name": "D%d" % i, "valueMm": 100.0 + i}
                          for i in range(30)]}
    out = md.missing_candidates(many, [], limit=5)
    expect(len(out["candidates"]) == 5 and out["total"] == 30 and out["truncated"],
           "limit 应截断并标记 truncated，得到 %r" % (
               (len(out["candidates"]), out["total"], out["truncated"]),))

    empty = md.missing_candidates({}, [])
    expect(empty["candidates"] == [] and empty["total"] == 0,
           "空清单不应产生候选")


def test_review_integration() -> None:
    model_dims = {
        "available": True,
        "scanned": 1,
        "dimensions": [{"name": "D9@草图9", "feature": "草图9",
                        "valueMm": 55.5, "marked": True}],
        "holesMm": {"10.0": 2},
        "threads": {"M6": 1},
        "skipped": {"reference": 2, "fillet": 1, "pattern": 0},
        "skippedNote": "已跳过不作为图面尺寸的驱动参数：参考几何 2、圆角/倒角 1、阵列/镜像 0",
    }
    dims = [{"name": "D1@工程图视图1", "valueMm": 200.0, "texts": ["Ø200"]}]
    missing = dr._build_missing_dims(model_dims, dims)
    expect(missing["status"] == "warn" and missing["candidates"],
           "有缺项时状态应为 warn 且带候选，得到 %r" % (missing["status"],))

    report = dr.build_report(
        sheet={"name": "图纸1", "sizeMm": [594.0, 420.0], "scale": 1.0},
        views=[{"name": "工程图视图1", "kind": "front", "typeName": "模型视图",
                "outlineMm": [20, 20, 120, 120], "scale": 1.0}],
        dims=dims, model_dims=model_dims, missing_dims=missing)
    check = report["checks"]["missingDims"]
    expect(check["status"] == "warn" and check["candidates"],
           "报告应带 checks.missingDims 候选")
    codes = [i["code"] for i in report["issues"]]
    expect("MISSING_DIM_CANDIDATES" in codes,
           "缺标应产生 WARN 议题，得到 %r" % (codes,))
    expect((check.get("skipped") or {}).get("reference") == 2,
           "被跳过的驱动参数计数要透传到 checks.missingDims，得到 %r"
           % (check.get("skipped"),))
    expect(report["summary"]["errors"] == 0,
           "缺标是 WARN 不能升成 ERROR，得到 %r" % (report["summary"],))

    report2 = dr.build_report(sheet={}, views=[], dims=[], model_dims={})
    expect(report2["checks"]["missingDims"]["status"] == "skipped",
           "没有模型清单时应 skipped")


def test_skip_drivers() -> None:
    expect(dr._non_drawing_host_reason("基准面1", "RefPlane") == "reference",
           "基准面尺寸应判为参考几何")
    expect(dr._non_drawing_host_reason("原点", "Origin") == "reference",
           "原点应判为参考几何")
    expect(dr._non_drawing_host_reason("圆角1", "Fillet") == "fillet",
           "圆角半径应跳过（技术要求统一注明）")
    expect(dr._non_drawing_host_reason("倒角2", "") == "fillet", "看名字也要认出倒角")
    expect(dr._non_drawing_host_reason("阵列(圆周)1", "CirPattern") == "pattern",
           "圆周阵列驱动参数应跳过")
    expect(dr._non_drawing_host_reason("镜像1", "MirrorPattern") == "pattern",
           "镜像驱动参数应跳过")
    expect(dr._non_drawing_host_reason("凸台-拉伸1", "Extrusion") is None,
           "普通实体特征不能被跳过")
    expect(dr._non_drawing_host_reason("切除-拉伸1", "Cut") is None,
           "切除特征不能被跳过")


def main() -> int:
    tests = (test_tokenize, test_missing_basic, test_missing_threads_and_limit,
             test_review_integration, test_skip_drivers)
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
