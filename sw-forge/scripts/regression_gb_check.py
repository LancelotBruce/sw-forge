# -*- coding: utf-8 -*-
"""国标文本核查离线回归（T40 首批纯文字规则补缺，不碰 SolidWorks）。

用法：
    D:\\Python\\python.exe scripts\\regression_gb_check.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "drawing" / "py"))

import gb_check  # noqa: E402
import ops_gb  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def codes_for(text: str) -> set[str]:
    return {i["code"] for i in gb_check.check_texts(texts=[text])["issues"]}


def test_clean_samples() -> None:
    clean = [
        "Φ18H11(+0.110/0)",
        "4×Φ7",
        "45HRC",
        "200~250HBW",
        "调质 220HBW",
        "未注倒角 C1，其表面粗糙度 Ra12.5μm",
        "▱0.02",
        "SR8",
        "0",
        "M10-6H ↓12 孔↓18",
        "Φ20(+0.10/-0.05)",
        "Φ20(0/-0.02)",
        "Ra 1.6 Rsm 0.1",
        "其余倒角 C1",
        "□ 5",
    ]
    for text in clean:
        found = codes_for(text)
        expect(not found, f"干净样本 {text!r} 不应报错，实际 {found}")


def test_dim_syntax_and_outdated() -> None:
    cases = {
        "1.5×Φ7": "DIM_SYNTAX_ERROR",
        "ΦΦ20": "DIM_SYNTAX_ERROR",
        "Φ18×Φ2.5": "DIM_SYNTAX_ERROR",
        "RS8": "DIM_SYNTAX_ERROR",
        "+0": "DIM_SYNTAX_ERROR",
        "-0": "DIM_SYNTAX_ERROR",
        "GB/T 1182-2008": "OUTDATED_GB_STANDARD",
        "4-Φ7": "OUTDATED_GB_STANDARD",
    }
    for text, code in cases.items():
        found = codes_for(text)
        expect(code in found, f"{text!r} 应报 {code}，实际 {found}")


def test_hardness_and_heat_treat() -> None:
    for text in ("220 HBS", "220 HB", "180 HBw"):
        found = codes_for(text)
        expect("HARDNESS_SYMBOL_OUTDATED" in found,
               f"{text!r} 应报旧硬度代号，实际 {found}")
    expect("HEAT_TREAT_CONFLICT" in codes_for("调质 45~50HRC"),
           "调质 + 高 HRC 应报工艺冲突")
    expect("HEAT_TREAT_CONFLICT" not in codes_for("调质 220HBW"),
           "调质 + HBW 不应报冲突")


def test_roughness_and_gdt() -> None:
    amb = "未注倒角 C1，表面粗糙度 Ra12.5μm"
    expect("ROUGHNESS_NOTE_AMBIGUOUS" in codes_for(amb),
           "倒角后接表面粗糙度应报主语歧义")
    expect("ROUGHNESS_NOTE_AMBIGUOUS" not in codes_for(
        "未注倒角 C1，其表面粗糙度 Ra12.5μm"), "有“其”限定不应报")
    for text in ("▱Φ0.02", "○Φ0.02", "↗Φ0.02"):
        expect("GDT_INVALID_DIAMETER_PREFIX" in codes_for(text),
               f"{text!r} 应报 GD&T 误加 Φ")


def test_tolerance_order_and_roughness() -> None:
    for text in ("Φ20(-0.10/+0.05)", "Φ20(+0.05/+0.10)", "Φ20(-0.02/0)"):
        found = codes_for(text)
        expect("TOLERANCE_ORDER_ERROR" in found,
               f"{text!r} 应报上下偏差颠倒，实际 {found}")
    found = codes_for("Φ18H11(0/+0.110)")
    expect("TOLERANCE_ORDER_ERROR" in found,
           f"内联 ISO 公差上下颠倒应报 ERROR，实际 {found}")
    expect("ISO_TOL_VALUE_MISMATCH" not in found,
           f"上下颠倒时不应再叠加数值不符 WARN，实际 {found}")

    for text in ("Rsm 0.1", "Rmr(c) 0.1"):
        expect("ROUGHNESS_EXTRA_PARAM_ALONE" in codes_for(text),
               f"{text!r} 应报附加参数单用")
    expect("ROUGHNESS_EXTRA_PARAM_ALONE" not in codes_for("Ra 1.6 Rsm 0.1"),
           "补了 Ra 后不应报附加参数单用")

    expect("ROUGHNESS_OLD_STANDARD" in codes_for("其余 Ra6.3"),
           "旧“其余”+粗糙度线索应报")
    expect("ROUGHNESS_OLD_STANDARD" not in codes_for("其余倒角 C1"),
           "普通技术要求“其余倒角”不应误报")


def test_thread_depth_conflict() -> None:
    expect("THREAD_DEPTH_CONFLICT" in codes_for("M10↓12 孔↓10"),
           "底孔深 ≤ 螺纹深应报")
    expect("THREAD_DEPTH_CONFLICT" not in codes_for("M10↓12 孔↓18"),
           "底孔深 > 螺纹深不应报")


def test_garbled_and_section_pairs() -> None:
    for text in ("工件\ufffd", "□", "M10□"):
        expect("GARBLED_TEXT" in codes_for(text),
               f"{text!r} 应报乱码/缺字占位")
    expect("GARBLED_TEXT" not in codes_for("□ 5"),
           "方框后跟数字（如方钢尺寸）不应误报")

    warn = gb_check.check_texts(texts=[], sections=["A"], section_views=[])["issues"]
    expect(len(warn) == 1 and warn[0]["code"] == "SECTION_UNPAIRED_LABEL"
           and warn[0]["severity"] == "WARN",
           f"仅有剖切符号 A 应报 1 条 WARN：{warn}")
    err = gb_check.check_texts(texts=[], sections=[], section_views=["B—B"])["issues"]
    expect(len(err) == 1 and err[0]["code"] == "SECTION_UNPAIRED_LABEL"
           and err[0]["severity"] == "ERROR",
           f"仅有剖视图标题 B—B 应报 1 条 ERROR：{err}")
    paired = gb_check.check_texts(
        texts=[], sections=["A"], section_views=["A—A"])["issues"]
    expect(not paired, f"配对完整不应报错：{paired}")
    both = gb_check.check_texts(
        texts=[], sections=["A"], section_views=["B—B"])["issues"]
    expect(len(both) == 2 and {i["severity"] for i in both} == {"WARN", "ERROR"},
           f"A 缺标题 + B 缺剖切符号应各报 1 条：{both}")
    # 未传 sectionViews 时不启用配对，兼容既有 sections 调用
    legacy = gb_check.check_texts(
        texts=[], sections=["A—A"], datums=["A"])["issues"]
    expect(all(i["code"] != "SECTION_UNPAIRED_LABEL" for i in legacy),
           f"未传 sectionViews 不应新增配对告警：{legacy}")


def test_gdt_undefined_datum() -> None:
    ok = gb_check.check_texts(
        texts=[], gdt_refs=["A", "A-B"], datums=["A", "B"])["issues"]
    expect(not ok, f"基准引用都有声明不应报：{ok}")

    miss = gb_check.check_texts(
        texts=[], gdt_refs=["A-B"], datums=["A"])["issues"]
    expect(len(miss) == 1 and miss[0]["code"] == "GDT_UNDEFINED_DATUM"
           and miss[0]["severity"] == "WARN" and miss[0]["text"] == "B",
           f"A-B 缺 B 应报 1 条 WARN：{miss}")
    expect("B" in miss[0]["message"] and "A-B" in miss[0]["message"],
           f"告警应写明缺失基准与来源：{miss[0]['message']}")

    none_declared = gb_check.check_texts(
        texts=[], gdt_refs=["C"], datums=[])["issues"]
    expect(len(none_declared) == 1
           and none_declared[0]["code"] == "GDT_UNDEFINED_DATUM",
           f"datums 显式为空时 C 应报未声明：{none_declared}")

    dash = gb_check.check_texts(
        texts=[], gdt_refs=["A—B"], datums=["A"])["issues"]
    expect(len(dash) == 1 and dash[0]["text"] == "B",
           f"全角连字符引用应同样解析：{dash}")

    for kwargs in ({"gdt_refs": ["A"], "datums": None},
                   {"gdt_refs": None, "datums": ["A"]},
                   {"gdt_refs": ["⊥ 0.02 A"], "datums": []}):
        silent = gb_check.check_texts(texts=[], **kwargs)["issues"]
        expect(not silent, f"输入不全或非纯基准引用应沉默：{kwargs} -> {silent}")


def test_drawing_check_op() -> None:
    report = ops_gb.drawing_check({"texts": ["ΦΦ20", "220HBS"]})
    expect(report.get("ok") is True, f"drawing_check 应 ok：{report}")
    expect(report["summary"]["errors"] == 1 and report["summary"]["warnings"] == 1,
           f"应 1 ERROR + 1 WARN：{report['summary']}")
    expect(report["summary"]["passed"] is False, "有 ERROR 时 passed 应为 false")
    expect("check_dim_syntax" in report["rules"]
           and "check_hardness_symbol" in report["rules"]
           and "check_tolerance_order" in report["rules"]
           and "check_roughness_extra_param" in report["rules"]
           and "check_roughness_old_standard" in report["rules"]
           and "check_garbled_text" in report["rules"],
           f"rules 应列出新规则：{report['rules']}")
    expect(callable(gb_check.check_decimal_qty), "旧函数名 check_decimal_qty 应保留")

    paired = ops_gb.drawing_check({
        "texts": ["45HRC"], "sections": ["A"], "sectionViews": ["A—A"],
    })
    expect(paired.get("ok") is True and paired["summary"]["errors"] == 0
           and paired["summary"]["warnings"] == 0,
           f"sectionViews 配对完整不应报：{paired}")
    unpaired = ops_gb.drawing_check({
        "texts": ["45HRC"], "sections": ["A"], "sectionViews": ["B—B"],
    })
    expect(unpaired["summary"]["errors"] == 1 and unpaired["summary"]["warnings"] == 1,
           f"A 缺标题 + B—B 缺剖切符号应 1 ERROR + 1 WARN：{unpaired['summary']}")
    legacy = ops_gb.drawing_check({
        "texts": ["45HRC"], "sections": ["A"], "datums": ["A"],
    })
    expect(all(i["code"] != "SECTION_UNPAIRED_LABEL" for i in legacy["issues"]),
           f"不传 sectionViews 时保持既有行为：{legacy['issues']}")

    gdt_miss = ops_gb.drawing_check({
        "texts": ["45HRC"], "datums": ["A"], "gdtRefs": ["A-B"],
    })
    expect(gdt_miss["summary"]["warnings"] == 1
           and any(i["code"] == "GDT_UNDEFINED_DATUM" for i in gdt_miss["issues"]),
           f"gdtRefs 引用未声明基准应报 WARN：{gdt_miss}")
    gdt_ok = ops_gb.drawing_check({
        "texts": ["45HRC"], "datums": ["A", "B"], "gdtRefs": ["A-B"],
    })
    expect(gdt_ok["summary"]["errors"] == 0 and gdt_ok["summary"]["warnings"] == 0,
           f"gdtRefs 与 datums 匹配不应报：{gdt_ok['summary']}")
    gdt_silent = ops_gb.drawing_check({"texts": ["45HRC"], "gdtRefs": ["A"]})
    expect(all(i["code"] != "GDT_UNDEFINED_DATUM" for i in gdt_silent["issues"]),
           f"未给 datums 时应沉默：{gdt_silent['issues']}")


def main() -> None:
    tests = [
        ("clean_samples", test_clean_samples),
        ("dim_syntax_and_outdated", test_dim_syntax_and_outdated),
        ("hardness_and_heat_treat", test_hardness_and_heat_treat),
        ("roughness_and_gdt", test_roughness_and_gdt),
        ("tolerance_order_and_roughness", test_tolerance_order_and_roughness),
        ("thread_depth_conflict", test_thread_depth_conflict),
        ("garbled_and_section_pairs", test_garbled_and_section_pairs),
        ("gdt_undefined_datum", test_gdt_undefined_datum),
        ("drawing_check_op", test_drawing_check_op),
    ]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS  %s" % name)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL  %s: %s" % (name, exc))
    print("\n%d/%d PASS" % (len(tests) - failed, len(tests)))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()