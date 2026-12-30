# -*- coding: utf-8 -*-
"""T29 离线回归：工程图尺寸链校核与技术要求模板（纯离线，零 COM）。

覆盖：
  GB/T 1804-2000 一般公差查表与边界/非法等级；
  技术要求模板渲染（general / machining 预设、字段覆盖/清空、编号、自定义条目）；
  必填项（未注公差/粗糙度等）缺失、重复条目、空块；
  已有技术要求文本检查；
  期望文本 vs 工程图回读文本（顺序、缺行、多行、空白归一）；
  线性尺寸链最坏情况校核（封闭环通过/超差/名义不符、目标范围通过/超差、未注公差缺失与一般公差回退）；
  非法入参抛 ValueError、结果确定性 JSON、不污染 COM/既有审核规则。

运行：
  python scripts/regression_drawing_tech_template_t29.py
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DRAWING_PY = os.path.join(ROOT, "packages", "drawing", "py")
if DRAWING_PY not in sys.path:
    sys.path.insert(0, DRAWING_PY)

import ops_drawing_tech as dtt  # noqa: E402


def _expect_error(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError:
        return
    raise AssertionError("expected ValueError from %s" % getattr(fn, "__name__", fn))


def test_general_tolerance_table_and_errors():
    expected = [
        (3.0, "m", 0.1), (6.0, "m", 0.1), (6.001, "m", 0.2),
        (30.0, "m", 0.2), (30.01, "m", 0.3), (120.0, "m", 0.3),
        (120.01, "m", 0.5), (400.0, "m", 0.5), (400.01, "m", 0.8),
        (1000.0, "m", 0.8), (1000.01, "m", 1.2), (2000.0, "m", 1.2),
        (2000.01, "m", 2.0), (50.0, "c", 0.8), (50.0, "v", 1.5),
        (500.0, "f", 0.3), (50.0, "GB/T 1804-M", 0.3),
    ]
    for nominal, grade, tol in expected:
        res = dtt.general_tolerance_for_size(nominal, grade)
        assert res["standard"] == "GB/T 1804-2000", res
        assert res["tolPlusMm"] == tol, (nominal, grade, res)
        assert res["tolMinusMm"] == tol, (nominal, grade, res)
        assert res["nominalMm"] == round(float(nominal), 6)
    assert dtt.general_tolerance_for_size(50, "GB/T1804-m")["grade"] == "m"
    # 表中无规定值的尺寸段/等级
    _expect_error(dtt.general_tolerance_for_size, 0.5, "m")
    _expect_error(dtt.general_tolerance_for_size, 4000.1, "m")
    _expect_error(dtt.general_tolerance_for_size, 2000.1, "f")
    _expect_error(dtt.general_tolerance_for_size, 3, "v")
    _expect_error(dtt.general_tolerance_for_size, 50, "x")
    _expect_error(dtt.general_tolerance_for_size, "abc", "m")


def test_tech_render_general_and_preset():
    spec = {
        "template": "general",
        "generalTolerance": "GB/T 1804-m",
        "roughness": "Ra 12.5",
        "chamfer": "C1",
        "fillet": "R2~R3",
        "heatTreatment": "调质处理 220~250HB",
        "custom": ["去除毛刺、锐边"],
    }
    res = dtt.render_technical_requirements(spec)
    assert res["status"] == "pass", res
    assert res["lines"] == [
        "未注线性尺寸公差按 GB/T 1804-m 执行。",
        "未注表面粗糙度 Ra 12.5。",
        "未注倒角 C1，未注圆角 R2~R3。",
        "调质处理 220~250HB。",
        "去除毛刺、锐边。",
    ], res["lines"]
    assert res["text"].splitlines()[0] == "1. 未注线性尺寸公差按 GB/T 1804-m 执行。"
    assert res["text"].splitlines()[-1] == "5. 去除毛刺、锐边。"
    assert res["blockTitle"] == "技术要求"
    assert res["checks"] == {"generalTolerance": True, "roughness": True}
    assert all(e["code"] for e in res["entries"])
    # numbering=false 与 start=3
    plain = dtt.render_technical_requirements({**spec, "numbering": False})
    assert plain["numberedLines"] == plain["lines"]
    assert plain["text"] == "\n".join(plain["lines"])
    shifted = dtt.render_technical_requirements({**spec, "start": 3})
    assert shifted["numberedLines"][0].startswith("3. ")
    # machining 预设：空 spec 自动带默认四项并 pass
    preset = dtt.render_technical_requirements({"template": "machining"})
    assert preset["status"] == "pass", preset
    assert any("GB/T 1804-m" in x for x in preset["lines"])
    assert any("Ra 12.5" in x for x in preset["lines"])
    assert any("C1" in x and "R2~R3" in x for x in preset["lines"])
    # 显式空值可清空预设默认值
    cleared = dtt.render_technical_requirements({"template": "machining", "roughness": ""})
    assert cleared["status"] == "fail"
    assert any(i["code"] == "TECH_REQ_ROUGHNESS_MISSING" for i in cleared["issues"])
    no_tol = dtt.render_technical_requirements({"template": "machining", "generalTolerance": ""})
    assert any(i["code"] == "TECH_REQ_TOLERANCE_MISSING" for i in no_tol["issues"])


def test_tech_required_duplicates_and_empty():
    base = {"generalTolerance": "GB/T 1804-m", "roughness": "Ra 12.5"}
    # 缺未注公差
    res = dtt.render_technical_requirements({"roughness": "Ra 12.5"})
    assert res["status"] == "fail"
    assert [i["code"] for i in res["issues"]] == ["TECH_REQ_TOLERANCE_MISSING"]
    # 缺粗糙度
    res = dtt.render_technical_requirements({"generalTolerance": "GB/T 1804-m"})
    assert [i["code"] for i in res["issues"]] == ["TECH_REQ_ROUGHNESS_MISSING"]
    # 自定义必填字段缺失
    res = dtt.render_technical_requirements({**base, "required": ["generalTolerance", "roughness", "heatTreatment"]})
    assert res["status"] == "fail"
    assert any(i["code"] == "TECH_REQ_HEAT_TREATMENT_MISSING" for i in res["issues"])
    # 空块且 required=[]：warn 而非 fail
    res = dtt.render_technical_requirements({"required": []})
    assert res["status"] == "warn", res
    assert res["issues"][0]["code"] == "TECH_REQ_EMPTY"
    # 自定义条目重复：warn
    res = dtt.render_technical_requirements({**base, "custom": ["未注表面粗糙度 Ra 12.5"]})
    assert res["status"] == "warn", res
    assert any(i["code"] == "TECH_REQ_DUPLICATE" for i in res["issues"])
    # 非法模板/数值/编号
    _expect_error(dtt.render_technical_requirements, {"template": "unknown"})
    _expect_error(dtt.render_technical_requirements, {"numbering": "yes"})
    _expect_error(dtt.render_technical_requirements, {"start": 0})
    _expect_error(dtt.render_technical_requirements, {"custom": "not-a-list"})
    _expect_error(dtt.render_technical_requirements, {"required": ["no_such_field"]})


def test_check_existing_technical_notes():
    good = ["1. 未注线性尺寸公差按 GB/T 1804-m 执行。", "2. 未注表面粗糙度 Ra 12.5。"]
    res = dtt.check_technical_requirements(good)
    assert res["status"] == "pass", res
    assert res["checks"] == {"generalTolerance": True, "roughness": True}
    # 缺未注公差
    res = dtt.check_technical_requirements(["未注表面粗糙度 Ra 12.5。"])
    assert res["status"] == "fail"
    assert any(i["code"] == "TECH_REQ_TOLERANCE_MISSING" for i in res["issues"])
    # 空清单
    res = dtt.check_technical_requirements([])
    assert res["status"] == "fail"
    assert any(i["code"] == "TECH_REQ_MISSING" for i in res["issues"])
    # 重复条目
    res = dtt.check_technical_requirements(good + ["未注表面粗糙度 Ra 12.5。"])
    assert res["status"] == "warn"
    assert any(i["code"] == "TECH_REQ_DUPLICATE" for i in res["issues"])
    # 自定义必填 field：材料
    res = dtt.check_technical_requirements(["材料：HT150。", "未注公差按 GB/T 1804-m。"],
                                          required=["generalTolerance", "material"])
    assert res["status"] == "pass", res
    res = dtt.check_technical_requirements(["未注公差按 GB/T 1804-m。"], required=["material"])
    assert any(i["code"] == "TECH_REQ_MATERIAL_MISSING" for i in res["issues"])
    _expect_error(dtt.check_technical_requirements, 123)
    _expect_error(dtt.check_technical_requirements, [{"no_text": "x"}])


def test_readback_compare():
    expected = ["1. 未注线性尺寸公差按 GB/T 1804-m 执行。", "2. 未注表面粗糙度 Ra 12.5。"]
    actual = ["  1.  未注线性尺寸公差按 GB/T 1804-m 执行。 ", "2. 未注表面粗糙度\tRa 12.5。"]
    res = dtt.check_note_readback(expected, actual)
    assert res["status"] == "pass" and res["matched"] is True, res
    # 少一行
    res = dtt.check_note_readback(expected, actual[:1])
    assert res["status"] == "fail"
    assert res["missing"] == [expected[1]] and not res["extra"] and not res["orderMismatch"]
    assert any(i["code"] == "TECH_NOTE_MISSING" for i in res["issues"])
    # 多一行
    res = dtt.check_note_readback(expected, actual + ["3. 未注倒角 C1。"])
    assert res["extra"] == ["3. 未注倒角 C1。"]
    assert any(i["code"] == "TECH_NOTE_EXTRA" for i in res["issues"])
    # 顺序错
    res = dtt.check_note_readback(expected, list(reversed(actual)))
    assert res["orderMismatch"] is True and not res["missing"] and not res["extra"]
    assert any(i["code"] == "TECH_NOTE_ORDER_MISMATCH" for i in res["issues"])
    # 同时缺+多
    res = dtt.check_note_readback(expected, [expected[0], "3. 多余条目。"])
    assert res["missing"] == [expected[1]] and res["extra"] == ["3. 多余条目。"]
    # 字符串输入按行拆
    res = dtt.check_note_readback("\n".join(expected), "\n".join(actual))
    assert res["status"] == "pass"
    _expect_error(dtt.check_note_readback, None, [])
    _expect_error(dtt.check_note_readback, [], [123])


def test_dimension_chain_closed_and_target():
    rings = [
        {"name": "A", "nominalMm": 20, "direction": "increase", "tolPlusMm": 0.1, "tolMinusMm": -0.1},
        {"name": "B", "nominalMm": 10, "direction": "decrease", "tolPlusMm": 0.05, "tolMinusMm": -0.05},
    ]
    res = dtt.check_dimension_chain({
        "chainName": "轴向链", "rings": rings,
        "closedRing": {"name": "C", "nominalMm": 10, "tolPlusMm": 0.15, "tolMinusMm": -0.15},
    })
    assert res["status"] == "pass", res
    assert res["computed"] == {
        "nominalMm": 10.0, "toleranceLowMm": -0.15, "toleranceHighMm": 0.15,
        "stackWidthMm": 0.3, "worstCaseMinMm": 9.85, "worstCaseMaxMm": 10.15,
    }, res["computed"]
    assert res["closedRing"]["worstCaseContained"] is True
    assert res["closedRing"]["marginLowMm"] == 0.0 and res["closedRing"]["marginHighMm"] == 0.0
    assert res["counts"]["missingTolerances"] == 0
    # 封闭环公差不够：超差 fail
    res = dtt.check_dimension_chain({
        "rings": rings,
        "closedRing": {"name": "C", "nominalMm": 10, "tolPlusMm": 0.1, "tolMinusMm": -0.1},
    })
    assert res["status"] == "fail"
    exceeded = [i for i in res["issues"] if i["code"] == "CHAIN_TOLERANCE_EXCEEDED"]
    assert len(exceeded) == 1, res["issues"]
    assert exceeded[0]["excessLowMm"] == 0.05 and exceeded[0]["excessHighMm"] == 0.05
    # 封闭环名义值不符
    res = dtt.check_dimension_chain({
        "rings": rings,
        "closedRing": {"name": "C", "nominalMm": 10.5, "tolPlusMm": 0.2, "tolMinusMm": -0.2},
    })
    assert any(i["code"] == "CHAIN_NOMINAL_MISMATCH" for i in res["issues"])
    # 对称公差/上下偏差别名
    res = dtt.check_dimension_chain({
        "rings": [
            {"name": "A", "nominalMm": 20, "tolMm": 0.1},
            {"name": "B", "nominalMm": 10, "direction": -1, "esMm": 0.05, "eiMm": -0.05},
        ],
        "closedRing": {"name": "C", "nominalMm": 10, "tolMm": 0.2},
    })
    assert res["status"] == "pass", res
    assert res["rings"][0]["tolPlusMm"] == 0.1 and res["rings"][0]["tolMinusMm"] == -0.1
    # 目标范围：通过
    res = dtt.check_dimension_chain({
        "rings": [
            {"name": "A", "nominalMm": 20, "tolMm": 0.1},
            {"name": "B", "nominalMm": 10, "direction": "decrease", "tolMm": 0.1},
        ],
        "target": {"nominalMm": 10, "tolMm": 0.3},
    })
    assert res["status"] == "pass", res
    assert res["target"]["nominalInRange"] is True and res["target"]["worstCaseInRange"] is True
    # 目标范围：名义通过但最坏情况超差
    res = dtt.check_dimension_chain({
        "rings": [
            {"name": "A", "nominalMm": 20, "tolMm": 0.1},
            {"name": "B", "nominalMm": 10, "direction": "decrease", "tolMm": 0.1},
        ],
        "target": {"nominalMm": 10, "tolMm": 0.1},
    })
    assert res["status"] == "fail"
    fail = [i for i in res["issues"] if i["code"] == "CHAIN_WORST_CASE_OUT_OF_RANGE"]
    assert len(fail) == 1 and fail[0]["excessLowMm"] == 0.1 and fail[0]["excessHighMm"] == 0.1
    # 目标范围：名义本身超差
    res = dtt.check_dimension_chain({
        "rings": [{"name": "A", "nominalMm": 20, "tolMm": 0.1}],
        "target": {"nominalMm": 11, "tolMm": 0.1},
    })
    assert [i["code"] for i in res["issues"]] == ["CHAIN_NOMINAL_OUT_OF_RANGE"]


def test_dimension_chain_missing_and_general_tolerance():
    # 未注公差且无 generalTolerance：三条都报缺失，fail
    res = dtt.check_dimension_chain({
        "rings": [
            {"name": "A", "nominalMm": 20},
            {"name": "B", "nominalMm": 10, "direction": "decrease"},
        ],
        "closedRing": {"name": "C", "nominalMm": 10},
    })
    assert res["status"] == "fail"
    missing = [i for i in res["issues"] if i["code"] == "DIM_TOLERANCE_MISSING"]
    assert len(missing) == 3 and res["counts"]["missingTolerances"] == 3, res
    assert all(r["toleranceMissing"] for r in res["rings"])
    # 给 generalTolerance：20/10/10 均为 m 级 ±0.2；组成环总宽 0.8 <= 封闭环 ±0.5 宽 1.0 → pass
    res = dtt.check_dimension_chain({
        "generalTolerance": "GB/T 1804-m",
        "rings": [
            {"name": "A", "nominalMm": 20},
            {"name": "B", "nominalMm": 10, "direction": "decrease"},
        ],
        "closedRing": {"name": "C", "nominalMm": 10, "tolPlusMm": 0.5, "tolMinusMm": -0.5},
    })
    assert res["status"] == "pass", res
    assert res["counts"]["missingTolerances"] == 0
    assert [r["toleranceSource"] for r in res["rings"]] == ["generalTolerance", "generalTolerance"]
    assert res["rings"][0]["tolPlusMm"] == 0.2 and res["rings"][0]["generalToleranceGrade"] == "m"
    assert res["computed"]["stackWidthMm"] == 0.8
    # 一般公差存在但封闭环不够：仍报超差
    res = dtt.check_dimension_chain({
        "generalTolerance": "GB/T 1804-m",
        "rings": [{"name": "A", "nominalMm": 50}],
        "closedRing": {"name": "C", "nominalMm": 50, "tolPlusMm": 0.2, "tolMinusMm": -0.2},
    })
    assert res["status"] == "fail"
    assert any(i["code"] == "CHAIN_TOLERANCE_EXCEEDED" for i in res["issues"])


def test_dimension_chain_invalid_and_determinism():
    _expect_error(dtt.check_dimension_chain, {})
    _expect_error(dtt.check_dimension_chain, {"rings": []})
    _expect_error(dtt.check_dimension_chain, {"rings": [{"nominalMm": 10, "direction": 2}]})
    _expect_error(dtt.check_dimension_chain, {"rings": ["bad"]})
    _expect_error(dtt.check_dimension_chain, {"rings": [{"nominalMm": "x"}]})
    _expect_error(dtt.check_dimension_chain, {"rings": [{"nominalMm": 10, "tolMm": 0.1, "tolPlusMm": 0.1}]})
    _expect_error(dtt.check_dimension_chain, {"rings": [{"nominalMm": 10, "tolMinusMm": 0.2, "tolPlusMm": 0.1}]})
    _expect_error(dtt.check_dimension_chain, {"rings": [{"nominalMm": 10}], "method": "rss"})
    spec = {
        "chainName": "确定性", "rings": [
            {"name": "A", "nominalMm": 12.3456, "tolPlusMm": 0.02, "tolMinusMm": -0.01},
        ],
        "closedRing": {"name": "C", "nominalMm": 12.3456, "tolMm": 0.02},
    }
    a = dtt.check_dimension_chain(spec)
    b = dtt.check_dimension_chain(json.loads(json.dumps(spec)))
    assert json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(b, ensure_ascii=False, sort_keys=True)
    assert a["schemaVersion"] == dtt.SCHEMA_VERSION


def test_pure_offline_no_com():
    # 模块只依赖标准库；导入后不应拉起 sw_com
    assert "sw_com" not in sys.modules
    assert dtt.__file__.replace("\\", "/").endswith("packages/drawing/py/ops_drawing_tech.py")


def main():
    tests = [
        test_general_tolerance_table_and_errors,
        test_tech_render_general_and_preset,
        test_tech_required_duplicates_and_empty,
        test_check_existing_technical_notes,
        test_readback_compare,
        test_dimension_chain_closed_and_target,
        test_dimension_chain_missing_and_general_tolerance,
        test_dimension_chain_invalid_and_determinism,
        test_pure_offline_no_com,
    ]
    for fn in tests:
        fn()
        print("PASS %s" % fn.__name__)
    print("ALL PASS regression_drawing_tech_template_t29")


if __name__ == "__main__":
    main()
