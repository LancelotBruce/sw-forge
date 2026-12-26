# -*- coding: utf-8 -*-
"""国标离线矢量/位图审图回归（T40 C/D 类规则本地适配，不碰 SolidWorks）。

覆盖：
  1. 64 条规则码在本地模块中的实现落点（矢量 58 + 位图 4 + 键槽 2 处复用 → 并集 64）；
  2. 纯标准库 TTF cmap 兜底可读取仿宋字体；
  3. PDF 投影符号检查：合法第一角符号不报，反向圆台报 PROJECTION_SYMBOL_ERROR；
  4. DXF 零依赖兜底读取器：重复线/零长线/单图层可检出；
  5. 位图 4 条 D 类规则（低分辨率/低对比/偏色/位图提示）；
  6. drawing_check 文件模式与错误返回（缺文件、混传文本、不支持格式）。

用法：
    D:\\Python\\python.exe scripts\\regression_gb_vector_audit.py
"""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY_DIR = ROOT / "packages" / "drawing" / "py"
sys.path.insert(0, str(PY_DIR))

import gb_check  # noqa: E402
import gb_vector_audit as va  # noqa: E402
import ops_gb  # noqa: E402

try:
    import pymupdf  # noqa: E402
except Exception:  # pragma: no cover
    pymupdf = None
try:
    import numpy as np  # noqa: E402
    from PIL import Image, ImageDraw  # noqa: E402
except Exception:  # pragma: no cover
    np = None
    Image = None
    ImageDraw = None


PT = 72.0 / 25.4


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def issue_codes(report: dict) -> set[str]:
    return {str(i.get("code")) for i in report.get("issues", [])}


def test_rule_code_coverage() -> None:
    """64 条规则码必须全部在本地实现代码中有落点，不能只是 i18n 壳子。"""
    codes = set(va.AUDIT_RULE_I18N)
    expect(len(codes) == 64, f"上游规则码应为 64 条，实际 {len(codes)}")

    def literals(path: Path, start_marker: str = "") -> set[str]:
        text = path.read_text(encoding="utf-8")
        if start_marker:
            pos = text.find(start_marker)
            expect(pos >= 0, f"{path.name} 缺少锚点 {start_marker}")
            text = text[pos:]
        return {c for c in codes if re.search(r'["\']' + re.escape(c) + r'["\']', text)}

    # 只统计 AUDIT_RULE_I18N 字典之后的代码体，避免把 i18n 键当成实现
    vec = literals(PY_DIR / "gb_vector_audit.py", "def _pt_dist")
    img = literals(PY_DIR / "gb_image_audit.py")
    chk = literals(PY_DIR / "gb_check.py")
    covered = vec | img | chk
    missing = sorted(codes - covered)
    expect(not missing, f"以下规则码未在本地代码中实现：{missing}")
    for code in (
        "PROJECTION_SYMBOL_ERROR",
        "TEXT_OVERLAP",
        "IMAGE_LOW_RESOLUTION",
        "IMAGE_BLURRY_OR_LOW_CONTRAST",
        "IMAGE_COLOR_OR_PHOTO_CAST",
        "RASTER_INPUT_NEEDS_VISUAL_AUDIT",
        "KEYWAY_SPEC_MISMATCH",
    ):
        expect(code in covered, f"关键规则 {code} 未覆盖")


def test_font_cmap_fallback() -> None:
    fp = va.find_gb_font_path("drawing")
    if fp is None:
        print("SKIP  font_cmap_fallback（本机未找到仿宋/国标字体）")
        return
    cmap = va._get_gb_font_cmap()
    expect(len(cmap) > 1000, f"字体 cmap 解析失败，仅 {len(cmap)} 个码位：{fp}")
    expect(ord("国") in cmap and ord("钢") in cmap, "字体 cmap 应包含常用汉字")


def _pdf_point(x_mm: float, y_mm: float):
    """内部坐标（左下原点）转 PyMuPDF 坐标（左上原点），1mm 换算为 pt。"""
    return pymupdf.Point(x_mm * PT, (297.0 - y_mm) * PT)


def _draw_base_page(page, reverse_symbol: bool = False, extra_text: str = "") -> None:
    page.draw_rect(
        pymupdf.Rect(_pdf_point(25, 5), _pdf_point(415, 292)),
        color=(0, 0, 0), width=0.7 * PT,
    )
    page.draw_rect(
        pymupdf.Rect(_pdf_point(275, 5), _pdf_point(415, 41)),
        color=(0, 0, 0), width=0.7 * PT,
    )
    # 标题栏第一角投影符号：左小右大圆台 + 右侧同心圆
    left_h, right_h = (5.4, 2.6) if reverse_symbol else (2.8, 5.4)
    xl, xr, cy = 386.7, 392.9, 9.8
    pts_l = (_pdf_point(xl, cy - left_h / 2), _pdf_point(xl, cy + left_h / 2))
    pts_r = (_pdf_point(xr, cy - right_h / 2), _pdf_point(xr, cy + right_h / 2))
    for p1, p2 in (
        (pts_l[0], pts_l[1]), (pts_r[0], pts_r[1]),
        (pts_l[0], pts_r[0]), (pts_l[1], pts_r[1]),
    ):
        page.draw_line(p1, p2, color=(0, 0, 0), width=0.3 * PT)
    center = _pdf_point(400.0, cy)
    for r_mm in (2.7, 1.4):
        page.draw_circle(center=center, radius=r_mm * PT, color=(0, 0, 0), width=0.35 * PT)
    page.insert_text(_pdf_point(50, 230), "GB/T 1804-2000", fontsize=10, fontname="helv")
    if extra_text:
        page.insert_text(_pdf_point(50, 215), extra_text, fontsize=10, fontname="helv")


def _make_pdf(path: Path, reverse_symbol: bool = False, extra_text: str = "") -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=420.0 * PT, height=297.0 * PT)
    _draw_base_page(page, reverse_symbol=reverse_symbol, extra_text=extra_text)
    doc.save(str(path))
    doc.close()


def test_pdf_projection_symbol(tmp: Path) -> None:
    expect(pymupdf is not None, "缺少 PyMuPDF，无法执行 PDF 回归")
    good = tmp / "projection_ok.pdf"
    bad = tmp / "projection_bad.pdf"
    _make_pdf(good, reverse_symbol=False)
    _make_pdf(bad, reverse_symbol=True)

    r_good = ops_gb.drawing_check({"file": str(good)})
    expect(r_good.get("ok") is True, f"合法 PDF 审图 op 应 ok：{r_good}")
    expect(
        "PROJECTION_SYMBOL_ERROR" not in issue_codes(r_good),
        f"合法第一角投影符号不应报错，实际 {issue_codes(r_good)}",
    )

    r_bad = ops_gb.drawing_check({"file": str(bad)})
    expect(r_bad.get("ok") is True, f"反向符号 PDF 审图 op 应 ok：{r_bad}")
    expect(
        "PROJECTION_SYMBOL_ERROR" in issue_codes(r_bad),
        f"反向圆台应报 PROJECTION_SYMBOL_ERROR，实际 {issue_codes(r_bad)}",
    )

    # 旧标准号文字在 PDF 矢量链路里也能被识别
    old = tmp / "old_standard.pdf"
    _make_pdf(old, extra_text="GB/T 1182-2008")
    r_old = va.audit_file(str(old))
    expect(
        "OUTDATED_GB_STANDARD" in issue_codes(r_old),
        f"PDF 文本 GB/T 1182-2008 应报 OUTDATED_GB_STANDARD，实际 {issue_codes(r_old)}",
    )


def _make_minimal_dxf(path: Path) -> None:
    pairs = ["0", "SECTION", "2", "ENTITIES"]
    # 两条完全重复的线 + 一条零长线 + 7 条不同线，全部在 0 图层（共 10 个图元触发单图层规则）
    line_specs = [
        (0, 0, 20, 0),
        (0, 0, 20, 0),
        (5, 5, 5, 5),
        (100, 10, 160, 10),
        (100, 20, 160, 20),
        (100, 30, 160, 30),
        (100, 40, 160, 40),
        (100, 50, 160, 50),
        (100, 60, 160, 60),
        (100, 70, 160, 70),
    ]
    for x1, y1, x2, y2 in line_specs:
        pairs += [
            "0", "LINE", "8", "0",
            "10", str(x1), "20", str(y1), "11", str(x2), "21", str(y2),
        ]
    pairs += ["0", "ENDSEC", "0", "EOF"]
    path.write_text("\n".join(pairs) + "\n", encoding="ascii")


def test_dxf_fallback(tmp: Path) -> None:
    dxf = tmp / "fallback.dxf"
    _make_minimal_dxf(dxf)
    r = ops_gb.drawing_check({"file": str(dxf)})
    expect(r.get("ok") is True, f"DXF 审图 op 应 ok：{r}")
    found = issue_codes(r)
    for code in ("DXF_SINGLE_LAYER", "DXF_DUPLICATE_LINE", "DXF_ZERO_LENGTH"):
        expect(code in found, f"最小 DXF 应报 {code}，实际 {found}")


def test_image_rules(tmp: Path) -> None:
    expect(Image is not None and np is not None, "缺少 Pillow/numpy，无法执行位图回归")
    all_codes: set[str] = set()

    small = tmp / "small.png"
    Image.new("RGB", (400, 300), (255, 255, 255)).save(small)
    all_codes |= issue_codes(ops_gb.drawing_check({"file": str(small)}))

    low_contrast = tmp / "low_contrast.png"
    Image.new("RGB", (1600, 1200), (128, 128, 128)).save(low_contrast)
    all_codes |= issue_codes(ops_gb.drawing_check({"file": str(low_contrast)}))

    colorful = tmp / "colorful.png"
    im = Image.new("RGB", (1600, 1200), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    for x in range(0, 1600, 16):
        fill = ((255, 0, 0) if (x // 16) % 2 == 0 else (0, 0, 255))
        draw.rectangle([x, 0, x + 7, 1200], fill=fill)
    im.save(colorful)
    all_codes |= issue_codes(ops_gb.drawing_check({"file": str(colorful)}))

    for code in (
        "IMAGE_LOW_RESOLUTION",
        "IMAGE_BLURRY_OR_LOW_CONTRAST",
        "IMAGE_COLOR_OR_PHOTO_CAST",
        "RASTER_INPUT_NEEDS_VISUAL_AUDIT",
    ):
        expect(code in all_codes, f"位图样本应覆盖 {code}，实际 {all_codes}")


def test_drawing_check_file_errors(tmp: Path) -> None:
    missing = ops_gb.drawing_check({"file": str(tmp / "nope.pdf")})
    expect(missing.get("ok") is False and missing.get("code") == "FILE_NOT_FOUND",
           f"缺文件应返回 FILE_NOT_FOUND，实际 {missing}")

    both = ops_gb.drawing_check({"file": str(tmp / "a.pdf"), "texts": ["M10"]})
    expect(both.get("ok") is False and both.get("code") == "BAD_REQUEST",
           f"file 与 texts 混传应返回 BAD_REQUEST，实际 {both}")

    txt = tmp / "note.txt"
    txt.write_text("not a drawing", encoding="utf-8")
    unsupported = ops_gb.drawing_check({"file": str(txt)})
    expect(unsupported.get("ok") is False and unsupported.get("code") == "UNSUPPORTED_FORMAT",
           f"不支持格式应返回 UNSUPPORTED_FORMAT，实际 {unsupported}")


def main() -> int:
    tests = [
        ("rule_code_coverage", test_rule_code_coverage),
        ("font_cmap_fallback", test_font_cmap_fallback),
    ]
    with tempfile.TemporaryDirectory(prefix="gb_vector_audit_") as td:
        tmp = Path(td)
        if pymupdf is not None:
            tests.append(("pdf_projection_symbol", lambda: test_pdf_projection_symbol(tmp)))
        tests.extend([
            ("dxf_fallback", lambda: test_dxf_fallback(tmp)),
            ("image_rules", lambda: test_image_rules(tmp)),
            ("drawing_check_file_errors", lambda: test_drawing_check_file_errors(tmp)),
        ])
        passed = 0
        for name, fn in tests:
            fn()
            passed += 1
            print(f"PASS  {name}")
        print(f"\n{passed}/{len(tests)} PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())