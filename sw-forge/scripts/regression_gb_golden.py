# -*- coding: utf-8 -*-
"""国标离线审图 golden 闭环（T40 第 4 切片，纯离线，不碰 SolidWorks）。

思路：自生成「合规基线」+「故意违规变体」的合成图（PDF 与零依赖 ASCII DXF），
断言 ① 基线零误报；② 每个违规变体只命中其预期规则码；③ 审图结果能渲染批注 PNG。
缺可选依赖时显式 SKIP（不算 PASS），避免把依赖缺失当静默通过。

用法：
    D:\\Python\\python.exe scripts\\regression_gb_golden.py
    D:\\Python\\python.exe scripts\\regression_gb_golden.py --keep   # 保留样例到 work\\gb-golden
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY_DIR = ROOT / "packages" / "drawing" / "py"
sys.path.insert(0, str(PY_DIR))

import gb_vector_audit as va  # noqa: E402

try:
    import pymupdf  # noqa: E402
except Exception:  # pragma: no cover
    pymupdf = None

MM = 72.0 / 25.4
W, H = 420.0, 297.0  # A3
FANG = r"C:\Windows\Fonts\simfang.ttf"
SONG = r"C:\Windows\Fonts\simsun.ttc"

PASS = 0
FAIL = 0
SKIP = 0


def check(cond: bool, label: str, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}" + (f"  -> {detail}" if detail else ""))


def skip(label: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  SKIP  {label}  -> {why}")


def codes(rep: dict) -> list[str]:
    return [str(i.get("code")) for i in rep.get("issues", [])]


# ---------------------------------------------------------------- PDF 合成图
def build_pdf(path: str, variant: str = "base") -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=W * MM, height=H * MM)
    font = "F1" if variant == "bad_font" else "F0"
    if variant == "bad_font":
        page.insert_font(fontname="F1", fontfile=SONG)
    else:
        page.insert_font(fontname="F0", fontfile=FANG)

    def up(y: float) -> float:          # 画图用 y 向上，页面 y 向下
        return H - y

    def L(x1, y1, x2, y2, w=0.25, dashes=None):
        page.draw_line(pymupdf.Point(x1 * MM, up(y1) * MM),
                       pymupdf.Point(x2 * MM, up(y2) * MM),
                       width=w * MM, color=(0, 0, 0), dashes=dashes)

    def R(x1, y1, x2, y2, w=0.25, thin=None):
        thin = w if thin is None else thin
        L(x1, y1, x2, y1, w); L(x2, y1, x2, y2, thin)
        L(x2, y2, x1, y2, w); L(x1, y2, x1, y1, thin)

    def T(x, y_baseline, s, size=3.5, rot=0, f=None):
        page.insert_text(pymupdf.Point(x * MM, up(y_baseline) * MM), s,
                         fontname=f or font, fontsize=size * MM,
                         color=(0, 0, 0), rotate=rot)

    thick, thin, cl = 0.5, 0.25, [10, 2, 2, 2]
    if variant == "bad_linetype_ratio":
        thick, thin = 0.45, 0.33

    # 图框：外 0.25，内 0.7（左 25 装订边）
    R(0, 0, W, H, 0.25)
    R(25, 10, W - 10, H - 10, 0.7)

    # 标题栏（右下 186×50）
    tx0, ty0, tx1, ty1 = 224.0, 10.0, 410.0, 60.0
    R(tx0, ty0, tx1, ty1, 0.7, 0.25)
    for yy in (22.5, 35.0, 47.5):
        L(tx0, yy, tx1, yy, thin)
    for xx in (284.0, 334.0, 369.0):
        L(xx, ty0, xx, ty1, thin)
    T(tx0 + 3, ty1 - 4, "圆盘提手座", 5.0)
    T(tx0 + 3, 44.0, "材料 Q235")
    T(tx0 + 3, 32.0, "比例 1:1")
    T(tx0 + 63, 44.0, "图号 DFY-001")
    T(tx0 + 63, 32.0, "设计 李")
    T(tx0 + 112, 44.0, "审核 王")
    T(tx0 + 147, 44.0, "A3")

    # 第一角投影符号：圆台（左小右大两条竖边 + 两条斜边）+ 右侧同心圆
    px, py = 375.0, 30.0
    small, big = 1.8, 3.6
    if variant == "bad_projection":
        lh, rh = big, small          # 左大右小 → 反了
    else:
        lh, rh = small, big          # 左小右大（第一角）
    L(px, py - lh / 2, px, py + lh / 2, thin)        # 左竖边
    L(px + 5, py - rh / 2, px + 5, py + rh / 2, thin)  # 右竖边
    L(px, py - lh / 2, px + 5, py - rh / 2, thin)    # 上斜边
    L(px, py + lh / 2, px + 5, py + rh / 2, thin)    # 下斜边
    L(px + 5, py, px + 8.5, py, thin)                # 轴线
    page.draw_circle(pymupdf.Point(386.5 * MM, up(py) * MM), 3 * MM,
                     width=thin * MM, color=(0, 0, 0))
    page.draw_circle(pymupdf.Point(386.5 * MM, up(py) * MM), 1.4 * MM,
                     width=thin * MM, color=(0, 0, 0))

    # 三视图：主视 / 左视 / 俯视
    R(80, 120, 180, 180, thick, thick)
    R(200, 120, 260, 180, thick, thick)
    R(80, 60, 180, 100, thick, thick)
    page.draw_circle(pymupdf.Point(130 * MM, up(150) * MM), 12 * MM,
                     width=thick * MM, color=(0, 0, 0))
    if variant != "bad_missing_centerline":
        L(74, 150, 186, 150, 0.18, cl)
        L(130, 114, 130, 186, 0.18, cl)
        L(194, 150, 266, 150, 0.18, cl)

    # 线性尺寸 100（尺寸线在轮廓下方 12mm，文字压在线上方 3mm）
    L(80, 108, 180, 108, 0.18)
    L(80, 104, 80, 114, 0.18)
    L(180, 104, 180, 114, 0.18)
    T(126, 105, "100")
    if variant == "bad_text_overlap":
        T(120, 92, "未注圆角 R2")
        T(120.8, 92, "未注倒角 C1")

    # 孔标注：引出线 + 水平横线承托（横线下 3mm）
    L(130, 162, 130, 205, 0.18)
    L(130, 205, 178, 205, 0.18)
    T(134, 202, "4×Φ12")

    # 粗糙度符号（60° V）+ Ra 3.2
    sx, sy = 100, 96
    L(sx, sy, sx + 3.5, sy + 6, 0.25)
    L(sx + 3.5, sy + 6, sx + 7, sy, 0.25)
    L(sx + 3.5, sy + 6, sx + 3.5, sy + 12, 0.25)
    T(sx + 8, sy + 5, "Ra 3.2")

    # 违规注入
    if variant == "bad_old_rough":
        T(sx + 8, sy - 6, "其余 3.2")
    elif variant == "bad_text_inverted":
        T(112, 130, "B", 4.0, rot=180)
    elif variant == "bad_out_of_border":
        T(6.0, 200.0, "越界文字")
    elif variant == "bad_garbled":
        T(150, 130, "材料□")
    elif variant == "bad_closed_chain":
        # 100 已标，再补 40 + 60 与它同层 → 构成封闭尺寸链
        L(80, 118, 120, 118, 0.18)
        L(120, 114, 120, 122, 0.18)
        L(120, 118, 180, 118, 0.18)
        L(80, 114, 80, 122, 0.18)
        L(180, 114, 180, 122, 0.18)
        T(97, 115.5, "40")
        T(147, 115.5, "60")

    try:
        doc.subset_fonts()
    except Exception:
        pass
    doc.save(path, garbage=3, deflate=True)
    doc.close()


# ---------------------------------------------------------------- DXF 合成图
def _pair(code: int, value: str) -> str:
    return f"{code}\n{value}\n"


def _line(layer: str, x1, y1, x2, y2) -> str:
    return ("0\nLINE\n" + _pair(8, layer)
            + _pair(10, f"{x1}") + _pair(20, f"{y1}") + _pair(30, "0.0")
            + _pair(11, f"{x2}") + _pair(21, f"{y2}") + _pair(31, "0.0"))


def _text(layer: str, x, y, s, h=3.5, rot=0) -> str:
    return ("0\nTEXT\n" + _pair(8, layer)
            + _pair(10, f"{x}") + _pair(20, f"{y}") + _pair(30, "0.0")
            + _pair(40, f"{h}") + _pair(1, s) + _pair(50, f"{rot}"))


def build_dxf(path: str, variant: str = "base") -> None:
    ents: list[str] = []

    def frame(layer: str):
        ents.append(_line(layer, 0, 0, 420, 0))
        ents.append(_line(layer, 420, 0, 420, 297))
        ents.append(_line(layer, 420, 297, 0, 297))
        ents.append(_line(layer, 0, 297, 0, 0))
        ents.append(_line(layer, 25, 10, 410, 10))
        ents.append(_line(layer, 410, 10, 410, 287))
        ents.append(_line(layer, 410, 287, 25, 287))
        ents.append(_line(layer, 25, 287, 25, 10))

    part = "OUTLINE"
    fine = "DIM"
    center = "CENTER"
    rough = "ROUGHNESS"
    if variant == "bad_single_layer":
        frame("0")
        part = fine = center = rough = "0"
    else:
        frame(fine)

    # 零件轮廓
    for (a, b, c, d) in [(80, 120, 180, 120), (180, 120, 180, 180),
                         (180, 180, 80, 180), (80, 180, 80, 120)]:
        ents.append(_line(part, a, b, c, d))
    # 中心线
    if variant != "bad_missing_centerline_layer":
        ents.append(_line(center, 74, 150, 186, 150))
        ents.append(_line(center, 130, 114, 130, 186))
    # 尺寸线与文字
    ents.append(_line(fine, 80, 108, 180, 108))
    ents.append(_line(fine, 80, 104, 80, 114))
    ents.append(_line(fine, 180, 104, 180, 114))
    ents.append(_text(fine, 126, 111, "100"))
    # 粗糙度
    ents.append(_text(rough, 200, 96, "Ra 3.2"))

    if variant == "bad_zero_length":
        ents.append(_line(part, 300, 60, 300, 60))
    if variant == "bad_duplicate_line":
        ents.append(_line(part, 80, 120, 180, 120))
    if variant == "bad_text_inverted":
        ents.append(_text(fine, 220, 140, "B", 4.0, 180))
    if variant == "bad_old_rough":
        ents.append(_text(rough, 200, 84, "其余 3.2"))
    if variant == "bad_missing_ra":
        ents.append(_text(rough, 200, 72, "3.2"))
    if variant == "bad_text_overlap":
        ents.append(_text(fine, 300, 150, "Φ12"))
        ents.append(_text(fine, 301, 151, "Φ14"))

    body = "".join(ents)
    content = ("0\nSECTION\n" + _pair(2, "ENTITIES") + body + "0\nENDSEC\n0\nEOF\n")
    Path(path).write_text(content, encoding="gbk", errors="replace")


# ---------------------------------------------------------------- 用例表
PDF_EXPECT = {
    "bad_old_rough": ["ROUGHNESS_OLD_STANDARD"],
    "bad_text_inverted": ["TEXT_INVERTED"],
    "bad_out_of_border": ["OUT_OF_BORDER"],
    "bad_missing_centerline": ["MISSING_CENTERLINE"],
    "bad_linetype_ratio": ["LINETYPE_RATIO"],
    "bad_text_overlap": ["TEXT_OVERLAP"],
    "bad_font": ["FONT_NON_GB"],
    "bad_garbled": ["GARBLED_TEXT"],
    "bad_projection": ["PROJECTION_SYMBOL_ERROR"],
    "bad_closed_chain": ["CLOSED_DIM_CHAIN"],
}

# 语义上必然共存的连带码：单图层必然没有中心线层，属规则重叠而非误报
ALLOW_EXTRA = {
    "pdf": {},
    "dxf": {"bad_single_layer": {"DXF_MISSING_CENTERLINE_LAYER"}},
}

DXF_EXPECT = {
    "bad_single_layer": ["DXF_SINGLE_LAYER"],
    "bad_zero_length": ["DXF_ZERO_LENGTH"],
    "bad_duplicate_line": ["DXF_DUPLICATE_LINE"],
    "bad_text_inverted": ["DXF_TEXT_INVERTED"],
    "bad_old_rough": ["ROUGHNESS_OLD_STANDARD"],
    "bad_missing_ra": ["ROUGHNESS_MISSING_RA"],
    "bad_missing_centerline_layer": ["DXF_MISSING_CENTERLINE_LAYER"],
    "bad_text_overlap": ["DXF_TEXT_OVERLAP"],
}


def _colored_pixels(png_path: Path) -> int:
    """统计批注图里的高饱和彩色像素（红/橙/蓝标注框），用于确认框真的画上去了。"""
    try:
        from PIL import Image
    except Exception:
        return -1
    with Image.open(png_path) as im:
        rgb = im.convert("RGB")
        flat = getattr(rgb, "get_flattened_data", None)
        pixels = flat() if callable(flat) else rgb.getdata()
        n = 0
        for r, g, b in pixels:
            if max(r, g, b) - min(r, g, b) > 60 and max(r, g, b) > 120:
                n += 1
        return n


def run(outdir: Path) -> None:
    print("[1] PDF 基线：合规 A3 必须零误报")
    base_pdf = outdir / "base.pdf"
    build_pdf(str(base_pdf), "base")
    rep = va.audit_pdf(str(base_pdf))
    check(rep["summary"]["errors"] == 0, "基线 PDF 无 ERROR", f"errors={rep['summary']['errors']} codes={codes(rep)}")
    check(codes(rep) == [], "基线 PDF 零 issue（含 WARN/INFO）", f"codes={codes(rep)}")

    print("[2] PDF 违规变体：只命中预期码")
    for variant, expected in PDF_EXPECT.items():
        p = outdir / f"{variant}.pdf"
        build_pdf(str(p), variant)
        r = va.audit_pdf(str(p))
        got = codes(r)
        missing = [c for c in expected if c not in got]
        check(not missing, f"{variant} 命中 {expected}", f"实际 {got}")
        extra = [c for c in got if c not in expected and c not in ALLOW_EXTRA["pdf"].get(variant, set())]
        check(not extra, f"{variant} 无额外误报", f"额外 {extra}")

    print("[3] DXF 基线：合规图必须零误报")
    base_dxf = outdir / "base.dxf"
    build_dxf(str(base_dxf), "base")
    rep = va.audit_dxf(str(base_dxf))
    check(rep["summary"]["errors"] == 0, "基线 DXF 无 ERROR", f"codes={codes(rep)}")
    check(codes(rep) == [], "基线 DXF 零 issue", f"codes={codes(rep)}")

    print("[4] DXF 违规变体：只命中预期码")
    for variant, expected in DXF_EXPECT.items():
        p = outdir / f"{variant}.dxf"
        build_dxf(str(p), variant)
        r = va.audit_dxf(str(p))
        got = codes(r)
        missing = [c for c in expected if c not in got]
        check(not missing, f"{variant} 命中 {expected}", f"实际 {got}")

    print("[5] 批注 PNG：违规图必须能渲染红/橙/蓝框")
    bad_pdf = outdir / "bad_text_inverted.pdf"
    r = va.audit_pdf(str(bad_pdf))
    png = outdir / "overlay_pdf.png"
    va.render_audit_overlay(str(bad_pdf), r, str(png))
    check(png.exists() and png.stat().st_size > 8_000, "PDF 批注 PNG 已生成", f"size={png.stat().st_size if png.exists() else 0}")
    colored_pdf = _colored_pixels(png)
    check(colored_pdf > 300, "PDF 批注 PNG 含彩色标注框", f"colored={colored_pdf}")
    # 零依赖路径也必须出批注图：不得因为没 ezdxf 就跳过
    bad_dxf = outdir / "bad_duplicate_line.dxf"
    rd = va.audit_dxf(str(bad_dxf))
    png2 = outdir / "overlay_dxf.png"
    try:
        va.render_dxf_audit_overlay(str(bad_dxf), rd, str(png2))
        check(png2.exists() and png2.stat().st_size > 8_000, "DXF 批注 PNG 已生成（无 ezdxf 兜底路径）",
              f"size={png2.stat().st_size if png2.exists() else 0}")
        colored_dxf = _colored_pixels(png2)
        check(colored_dxf > 300, "DXF 批注 PNG 含彩色标注框", f"colored={colored_dxf}")
    except Exception as exc:
        check(False, "DXF 批注 PNG 渲染失败", f"{type(exc).__name__}: {exc}")

    print("[6] 依赖缺失语义：不得把缺依赖当通过")
    old = va.pymupdf
    try:
        va.pymupdf = None
        try:
            va.audit_pdf(str(base_pdf))
            check(False, "缺 PyMuPDF 应抛 RuntimeError")
        except RuntimeError as exc:
            check("PyMuPDF" in str(exc), "缺 PyMuPDF 抛 RuntimeError（非静默通过）", str(exc))
    finally:
        va.pymupdf = old


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="保留合成样例到仓库外 E:\\SW Forge\\work\\gb-golden")
    args = ap.parse_args()

    keep_dir = ROOT.parent / "work" / "gb-golden"  # 仓库外的 E:\SW Forge\work，避免污染工作区
    outdir = keep_dir if args.keep else Path(tempfile.mkdtemp(prefix="gbgolden_"))
    outdir.mkdir(parents=True, exist_ok=True)

    if pymupdf is None:
        skip("PDF 全部用例", "缺少可选依赖 PyMuPDF（pip install pymupdf），文件模式审图不可用")
        print("\n结论：SKIP（依赖缺失），不计通过")
        return 0

    print(f"样例目录：{outdir}\n")
    run(outdir)
    print(f"\n结果：PASS {PASS} / FAIL {FAIL} / SKIP {SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
