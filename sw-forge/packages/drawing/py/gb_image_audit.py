# -*- coding: utf-8 -*-
"""
GB/T 机械工程图图片 / 拍照 / 扫描件 PDF 混合审图模块（本地适配自 gb-drawing-kit MIT）。

本地适配说明（SW Forge）：
- 仅保留离线审图能力；VLM 远端审图保留为可选命令行能力，默认不会联网调用；
- 二进制依赖 numpy / Pillow / PyMuPDF，缺失时由 drawing_check 返回 DEPENDENCY_MISSING；
- 与 gb_vector_audit / gb_common 同目录互调（上游模块名 gb_audit 已映射为 gb_vector_audit）。

提供三项核心能力（零重型本地 OCR 依赖）：
1. `prepare_image_audit_tiles`：自动切出 7 张高清局部检查切片（含顺时针 90° 旋正的竖排尺寸条带），
   供多模态 AI Agent 精读细小极限偏差、表面粗糙度符号位置与标题栏投影符号；
2. `audit_image`：对位图或扫描件 PDF 执行画质/清晰度/彩色底色离线预检，并输出标准化审图结构；
3. `audit_extracted_annotations` & `run_vlm_image_audit`：将视觉抄录出的文字、材料、基准、剖切与键槽尺寸
   送入 Python 国标确定性规则引擎（GB/T 1800.2 公差查表、GB/T 1095 键槽查表、40+ 废止国标正则），
   并支持可选 OpenAI 兼容多模态 `--vlm` 命令行直审。
"""

from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import urllib.error
import urllib.request

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps
import pymupdf

IMAGE_EXTENSIONS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")

_TILE_SPECS: tuple[tuple[str, tuple[float, float, float, float], bool, str], ...] = (
    ("01_main_top_left.png", (0.04, 0.08, 0.56, 0.58), False, "主视图左半区（端面螺纹/轴向尺寸/左段公差）"),
    ("02_main_top_right.png", (0.44, 0.08, 0.94, 0.58), False, "主视图右半区（轴向分段/总长/跳动/右段公差）"),
    ("03_lower_left_views.png", (0.06, 0.48, 0.46, 0.86), False, "中下左侧视图区（移出断面/局部放大/键槽）"),
    ("04_lower_mid_views.png", (0.38, 0.48, 0.78, 0.86), False, "中下中部视图区（第二移出断面/对称度/槽深）"),
    ("05_tech_notes.png", (0.02, 0.78, 0.42, 0.98), False, "左下角技术要求区"),
    ("06_title_and_general_ra.png", (0.56, 0.70, 0.99, 0.99), False, "右下角标题栏、第一角投影符号与集中粗糙度"),
    ("07_vertical_dims_rot90.png", (0.15, 0.30, 0.85, 0.58), True, "主视图竖排直径公差与基准符号（顺时针旋正 90°）"),
)


def _import_sibling(mod_name: str):
    """本地同目录模块导入（兼容 gb_vector_audit / gb_image_audit 互调）。"""
    mod_map = {"gb_audit": "gb_vector_audit"}
    target = mod_map.get(mod_name, mod_name)
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import importlib
    return importlib.import_module(target)


def _load_raster_image(file_path: str | Path, page_index: int = 0) -> tuple[Image.Image, str]:
    """加载位图或将扫描件 PDF 渲染为 RGB 图像，返回 (PIL.Image, source_type)。"""
    path = Path(file_path).resolve()
    ext = path.suffix.lower()
    if ext == ".pdf":
        doc = pymupdf.open(str(path))
        try:
            if len(doc) == 0:
                raise ValueError(f"PDF 文件为空: {path}")
            idx = max(0, min(len(doc) - 1, int(page_index)))
            pix = doc[idx].get_pixmap(matrix=pymupdf.Matrix(300.0 / 72.0, 300.0 / 72.0), alpha=False)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            return im, "scanned_pdf"
        finally:
            doc.close()

    with Image.open(path) as raw:
        im = ImageOps.exif_transpose(raw)
        if im.mode == "RGBA":
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[3])
            return bg, "image"
        return im.convert("RGB"), "image"


def prepare_image_audit_tiles(
    file_path: str | Path,
    tiles_dir: str | Path,
    upscale: int = 2,
    page_index: int = 0,
) -> dict[str, Any]:
    """为图片或扫描件 PDF 生成 7 张高清局部检查切片（含竖排公差带旋正切片）。"""
    im, src_type = _load_raster_image(file_path, page_index=page_index)
    w, h = im.size
    out_dir = Path(tiles_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    scale = max(1, int(upscale))
    resampler = getattr(Image, "Resampling", Image).LANCZOS
    tiles_info: list[dict[str, Any]] = []

    for name, (x0r, y0r, x1r, y1r), rot_cw90, purpose in _TILE_SPECS:
        box = (
            max(0, min(w - 1, int(w * x0r))),
            max(0, min(h - 1, int(h * y0r))),
            max(1, min(w, int(w * x1r))),
            max(1, min(h, int(h * y1r))),
        )
        sub = im.crop(box)
        if rot_cw90:
            sub = sub.rotate(-90, expand=True)
        if scale > 1 and max(sub.size) < 2400:
            sub = sub.resize((sub.width * scale, sub.height * scale), resampler)
        out_p = out_dir / name
        sub.save(out_p, format="PNG")
        tiles_info.append({
            "name": name,
            "path": str(out_p),
            "size": [sub.width, sub.height],
            "rotated_cw90": rot_cw90,
            "purpose": purpose,
        })

    return {
        "source_type": src_type,
        "image_size": [w, h],
        "tiles_dir": str(out_dir),
        "tiles": tiles_info,
    }


def audit_image(
    file_path: str | Path,
    tiles_dir: str | Path | None = None,
    page_index: int = 0,
) -> dict[str, Any]:
    """
    对工程图照片、CAD 截图或扫描件 PDF 执行画质离线预检并可选切出高清审图切片。
    """
    gb_audit = _import_sibling("gb_audit")
    _make_issue = gb_audit._make_issue

    path = Path(file_path).resolve()
    im, src_type = _load_raster_image(path, page_index=page_index)
    w, h = im.size

    arr = np.asarray(im, dtype=np.float32)
    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]

    # 清晰度（局部梯度）与动态范围计算
    gx = np.abs(np.diff(gray, axis=1))
    gy = np.abs(np.diff(gray, axis=0))
    grad_mean = float(0.5 * (gx.mean() + gy.mean()))
    p2, p98 = np.percentile(gray, [2.0, 98.0])
    dyn_range = float(p98 - p2)

    # 彩色度/拍照偏色检测（RGB 通道极差较大且非单纯红蓝批注图）
    ch_span = arr.max(axis=2) - arr.min(axis=2)
    color_ratio = float((ch_span > 24.0).mean())

    issues: list[dict[str, Any]] = []
    if max(w, h) < 1200:
        issues.append(_make_issue(
            "IMAGE_LOW_RESOLUTION",
            "WARN",
            "image",
            f"输入图像分辨率偏低（{w}×{h} px），极小极限偏差数字可能存在模糊风险",
            suggestion="建议重新导出 300 DPI 以上图片/矢量 PDF，或结合切片放大复核公差偏差数字",
        ))
    if dyn_range < 80.0 or grad_mean < 1.2:
        issues.append(_make_issue(
            "IMAGE_BLURRY_OR_LOW_CONTRAST",
            "WARN",
            "image",
            f"图像对比度偏低或偏模糊（动态范围={dyn_range:.1f}, 边缘梯度={grad_mean:.2f}）",
            suggestion="拍照时尽量正对图纸保持对焦清晰、光线均匀，避免反光阴影",
        ))
    if color_ratio > 0.12:
        issues.append(_make_issue(
            "IMAGE_COLOR_OR_PHOTO_CAST",
            "INFO",
            "image",
            f"检测到较高彩色/环境底色比例（{color_ratio * 100:.1f}%），可能为实拍照片或彩色 CAD 截图",
            suggestion="若为纸质图纸拍照，建议拍正平视角；若由 CAD 导出，推荐导出单色矢量 PDF/DXF 以获全量国标矢量规则检查",
        ))

    tiles_meta: dict[str, Any] | None = None
    if tiles_dir is not None:
        tiles_meta = prepare_image_audit_tiles(path, tiles_dir, upscale=2, page_index=page_index)

    issues.append(_make_issue(
        "RASTER_INPUT_NEEDS_VISUAL_AUDIT",
        "INFO",
        "image",
        "当前输入为位图/扫描件：已开启离线画质预检"
        + (f"并生成 {len(tiles_meta['tiles'])} 张高清局部切片" if tiles_meta else "")
        + "；如需识别文字公差与粗糙度符号，请配合 AI Agent 精读切片、使用 --vlm，或使用 --check-texts/--check-keyway 核验",
        suggestion="推荐工作流：1) Agent Skill 读取切片并跑 --check-texts/--check-keyway；2) 命令行传入 --vlm；3) 从 CAD 直接导出矢量 .pdf/.dxf",
    ))

    n_err = sum(1 for it in issues if it["severity"] == "ERROR")
    n_warn = sum(1 for it in issues if it["severity"] == "WARN")
    n_info = sum(1 for it in issues if it["severity"] == "INFO")

    report: dict[str, Any] = {
        "file": str(path),
        "file_type": src_type,
        "summary": {
            "errors": n_err,
            "warnings": n_warn,
            "infos": n_info,
            "passed": n_err == 0,
            "stats": {
                "width_px": w,
                "height_px": h,
                "dynamic_range": round(dyn_range, 2),
                "edge_gradient": round(grad_mean, 3),
                "color_ratio": round(color_ratio, 4),
            },
        },
        "issues": issues,
    }
    if tiles_meta is not None:
        report["tiles"] = tiles_meta["tiles"]
        report["tiles_dir"] = tiles_meta["tiles_dir"]
    return report


def _normalize_single_letter(lbl: str) -> str | None:
    s = str(lbl or "").strip().upper()
    if not s:
        return None
    m = re.match(r"^([A-Z])(?:\s*[—\-–]\s*\1)?$", s)
    if m:
        return m.group(1)
    if len(s) == 1 and "A" <= s <= "Z":
        return s
    return None


def parse_keyway_spec_arg(raw: str) -> dict[str, float]:
    """解析命令行键槽核验参数（如 'd=25,b=8,h=21.5,tol=0.2'）。"""
    out: dict[str, float] = {}
    for part in str(raw).split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip().lower()
        val = float(v.strip())
        if k in ("d", "d_mm", "dia"):
            out["d_mm"] = val
        elif k in ("b", "b_mm", "w"):
            out["b_mm"] = val
        elif k in ("h", "bottom_h", "bottom_h_mm"):
            out["bottom_h_mm"] = val
        elif k in ("tol", "bottom_tol", "bottom_tol_mm", "t1_tol"):
            out["bottom_tol_mm"] = abs(val)
    if "d_mm" not in out:
        raise ValueError(f"键槽参数缺少轴径 d=...: '{raw}'")
    return out


def audit_extracted_annotations(
    texts: list[str] | None = None,
    *,
    material: str | None = None,
    keyways: list[dict[str, Any]] | None = None,
    section_labels: list[str] | None = None,
    datum_letters: list[str] | None = None,
) -> dict[str, Any]:
    """
    对视觉抄录出的图面文本、材料、剖切/基准字母及平键键槽尺寸执行确定性国标查表与语法校验。
    """
    gb_audit = _import_sibling("gb_audit")
    gb_templates = _import_sibling("gb_templates")
    _make_issue = gb_audit._make_issue

    issues: list[dict[str, Any]] = []
    text_list = [str(t).strip() for t in (texts or []) if str(t).strip()]

    # 1. 共享单行国标语法与 ISO 公差查表
    for txt in text_list:
        issues.extend(gb_audit._check_shared_text_syntax(txt, bbox_mm=None))

    # 2. 材料牌号与铸件工艺矛盾检测
    if text_list or material:
        records: list[tuple[str, tuple[float, float, float, float] | None]] = [(t, None) for t in text_list]
        if material and str(material).strip():
            records.append((str(material).strip(), None))
        issues.extend(gb_audit._check_material_process_conflict(records, title_block_rect=None))

    # 3. 基准字母与剖切字母冲突检测
    sec_set = {c for s in (section_labels or []) if (c := _normalize_single_letter(s))}
    dat_set: set[str] = set()
    for d in (datum_letters or []):
        for tok in re.split(r"[\s,\-]+", str(d).strip().upper()):
            if c := _normalize_single_letter(tok):
                dat_set.add(c)
    overlap = sorted(sec_set & dat_set)
    for ch in overlap:
        issues.append(_make_issue(
            "DATUM_SECTION_LETTER_COLLISION",
            "WARN",
            "standard",
            f"基准字母 '{ch}' 与剖视图/剖切符号字母 '{ch}' 重名冲突",
            suggestion=f"依据 GB/T 1182-2018，基准字母应避开剖切符号已占用的 '{ch}'（或调整剖视字母）",
        ))

    # 4. 平键键槽 GB/T 1095-2003 查表核对
    for kw_item in (keyways or []):
        if kw_item is None or "d_mm" not in kw_item:
            continue
        d_val = float(kw_item["d_mm"])
        spec = gb_templates.lookup_keyway(d_val)
        exp_b = float(spec["b"])
        exp_t1 = float(spec["t1"])
        exp_h = round(d_val - exp_t1, 3)
        exp_tol = float(spec["t1_tol"])

        if kw_item.get("b_mm") is not None:
            got_b = float(kw_item["b_mm"])
            if abs(got_b - exp_b) > 0.05:
                issues.append(_make_issue(
                    "KEYWAY_SPEC_MISMATCH",
                    "ERROR",
                    "standard",
                    f"轴径 Φ{d_val:g} 平键键槽宽 b={got_b:g} 与 GB/T 1095-2003 不符（标准应为 b={exp_b:g}）",
                    suggestion=f"查 GB/T 1095-2003：d={d_val:g} 应选键宽 {exp_b:g}N9（{spec['b_tol_n9_up']}/{spec['b_tol_n9_lo']}）",
                ))
        if kw_item.get("bottom_h_mm") is not None:
            got_h = float(kw_item["bottom_h_mm"])
            if abs(got_h - exp_h) > 0.05:
                issues.append(_make_issue(
                    "KEYWAY_SPEC_MISMATCH",
                    "ERROR",
                    "standard",
                    f"轴径 Φ{d_val:g} 移出断面键槽底高 {got_h:g} 与 GB/T 1095-2003 不符（标准 d-t1={d_val:g}-{exp_t1:g}={exp_h:g}）",
                    suggestion=f"移出断面槽底距对侧圆柱轮廓高应标为 {exp_h:g}(0/-{exp_tol:g})",
                ))
        if kw_item.get("bottom_tol_mm") is not None:
            got_tol = abs(float(kw_item["bottom_tol_mm"]))
            if abs(got_tol - exp_tol) > 0.01:
                issues.append(_make_issue(
                    "KEYWAY_SPEC_MISMATCH",
                    "ERROR",
                    "standard",
                    f"轴径 Φ{d_val:g} 键槽深度公差 ±/-{got_tol:g} 与 GB/T 1095-2003 不符（b={exp_b:g} 标准公差为 {exp_tol:g}）",
                    suggestion=f"b<=6(d<=22) 槽深公差为 0.1，b>=8(d>22) 为 0.2；此处应改为 0/-{exp_tol:g}",
                ))

    n_err = sum(1 for it in issues if it["severity"] == "ERROR")
    n_warn = sum(1 for it in issues if it["severity"] == "WARN")
    n_info = sum(1 for it in issues if it["severity"] == "INFO")

    return {
        "file": "<extracted_annotations>",
        "file_type": "extracted_annotations",
        "summary": {
            "errors": n_err,
            "warnings": n_warn,
            "infos": n_info,
            "passed": n_err == 0,
            "stats": {
                "checked_texts": len(text_list),
                "checked_keyways": len(keyways or []),
            },
        },
        "issues": issues,
    }


def _encode_png_b64(img_path: str | Path, max_side: int = 1600) -> str:
    im, _ = _load_raster_image(img_path)
    if max(im.size) > max_side:
        ratio = max_side / float(max(im.size))
        resampler = getattr(Image, "Resampling", Image).LANCZOS
        im = im.resize((max(1, int(im.width * ratio)), max(1, int(im.height * ratio))), resampler)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _parse_json_from_llm(raw_text: str) -> dict[str, Any]:
    txt = str(raw_text or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt)
    if m:
        txt = m.group(1).strip()
    return json.loads(txt)


def render_image_audit_overlay(
    file_path: str | Path,
    report: dict[str, Any],
    out_png_path: str | Path,
    *,
    lang: str = "zh",
    min_width: int = 1800,
    page_index: int = 0,
) -> str:
    """
    在图片或扫描件 PDF 上绘制红/橙/蓝审图错误框与双语标签（自动升采样保证清晰、智能防截断与防重叠）。

    每条 issue 可提供 `bbox_norm: [x0, y0, x1, y1]`（归一化 0..1，左上角原点）或 `bbox_px: [x0, y0, x1, y1]`，
    以及可选 `label_suffix`（如 "21.5→21.0"）。
    """
    gb_audit = _import_sibling("gb_audit")
    _gb_common = _import_sibling("_gb_common")

    im, _ = _load_raster_image(file_path, page_index=page_index)
    orig_w, orig_h = im.size
    if orig_w < min_width:
        scale = min(3.0, float(min_width) / float(max(1, orig_w)))
        resampler = getattr(Image, "Resampling", Image).LANCZOS
        im = im.resize((max(1, int(round(orig_w * scale))), max(1, int(round(orig_h * scale)))), resampler)
    else:
        scale = 1.0

    w_px, h_px = im.size
    draw = ImageDraw.Draw(im)

    color_map = {
        "ERROR": (220, 38, 38),
        "WARN": (234, 88, 12),
        "INFO": (37, 99, 235),
    }

    font_size = max(18, int(round(w_px * 0.0115)))
    try:
        overlay_fp = _gb_common.find_gb_font_path("overlay")
        font = ImageFont.truetype(str(overlay_fp), size=font_size) if overlay_fp is not None else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()

    issues_all = report.get("issues", [])
    items: list[tuple[int, dict[str, Any], tuple[int, int, int, int]]] = []
    for idx, it in enumerate(issues_all, start=1):
        bn = it.get("bbox_norm")
        bp = it.get("bbox_px")
        if bn and len(bn) == 4:
            x0 = max(2, int(round(float(bn[0]) * w_px)))
            y0 = max(2, int(round(float(bn[1]) * h_px)))
            x1 = min(w_px - 2, int(round(float(bn[2]) * w_px)))
            y1 = min(h_px - 2, int(round(float(bn[3]) * h_px)))
        elif bp and len(bp) == 4:
            x0 = max(2, int(round(float(bp[0]) * scale)))
            y0 = max(2, int(round(float(bp[1]) * scale)))
            x1 = min(w_px - 2, int(round(float(bp[2]) * scale)))
            y1 = min(h_px - 2, int(round(float(bp[3]) * scale)))
        else:
            continue
        if x1 <= x0:
            x1 = min(w_px - 2, x0 + 16)
        if y1 <= y0:
            y1 = min(h_px - 2, y0 + 16)
        items.append((idx, it, (x0, y0, x1, y1)))

    issue_boxes = [b for _, _, b in items]
    placed_pills: list[tuple[int, int, int, int]] = []
    pad_x, pad_y = 8, 4

    for idx, it, box in items:
        x0, y0, x1, y1 = box
        col = color_map.get(str(it.get("severity", "WARN")).upper(), (220, 38, 38))
        draw.rectangle([x0, y0, x1, y1], outline=col, width=3)

        base_lbl = gb_audit.format_rule_label(str(it.get("code", "")), lang=lang)
        suffix = str(it.get("label_suffix") or "").strip()
        tag = f"#{idx} {base_lbl}" + (f" ({suffix})" if suffix else "")
        tb = draw.textbbox((0, 0), tag, font=font)
        tw = max(1, tb[2] - tb[0])
        th = max(1, tb[3] - tb[1])
        pw = tw + pad_x * 2
        ph = th + pad_y * 2
        step_y = ph + 6

        candidates: list[tuple[int, int]] = [
            (x0, y0 - ph - 3),
            (x0, y1 + 3),
            (x1 + 8, y0),
            (x0 - pw - 8, y0),
            (x1 + 8, y0 - step_y),
            (x1 + 8, y0 + step_y),
            (x0 - pw - 8, y0 - step_y),
            (x0 - pw - 8, y0 + step_y),
            (x0, y0 - ph - 3 - step_y),
            (x0, y1 + 3 + step_y),
            (x0, y0 - ph - 3 - 2 * step_y),
            (x0, y1 + 3 + 2 * step_y),
        ]

        chosen: tuple[int, int, int, int] | None = None
        fallback_non_pill: tuple[int, int, int, int] | None = None
        for cx, cy in candidates:
            px0 = max(4, min(w_px - pw - 4, cx))
            py0 = max(4, min(h_px - ph - 4, cy))
            rect = (px0, py0, px0 + pw, py0 + ph)
            if any(gb_audit._rects_overlap(rect, p, pad=3) for p in placed_pills):
                continue
            if fallback_non_pill is None:
                fallback_non_pill = rect
            if not any(gb_audit._rects_overlap(rect, ib, pad=2) for ib in issue_boxes if ib != box):
                chosen = rect
                break

        if chosen is None:
            chosen = fallback_non_pill or (
                max(4, min(w_px - pw - 4, x0)),
                max(4, min(h_px - ph - 4, y0 - ph - 3)),
                max(4, min(w_px - pw - 4, x0)) + pw,
                max(4, min(h_px - ph - 4, y0 - ph - 3)) + ph,
            )

        placed_pills.append(chosen)
        px0, py0, px1, py1 = chosen
        if px0 > x1 + 4 or py0 > y1 + 4 or py1 < y0 - 4 or px1 < x0 - 4:
            ax = min(max(int(0.5 * (px0 + px1)), x0), x1)
            ay = min(max(int(0.5 * (py0 + py1)), y0), y1)
            bx = min(max(ax, px0), px1)
            by = min(max(ay, py0), py1)
            draw.line([(ax, ay), (bx, by)], fill=col, width=2)

        draw.rectangle([px0, py0, px1, py1], fill=col)
        draw.text((px0 + pad_x - tb[0], py0 + pad_y - tb[1]), tag, fill=(255, 255, 255), font=font)

    out = Path(out_png_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    im.save(str(out), format="PNG")
    return str(out)


def run_vlm_image_audit(
    file_path: str | Path,
    *,
    tiles_dir: str | Path | None = None,
    overlay_out: str | Path | None = None,
    lang: str = "zh",
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: int = 90,
) -> dict[str, Any]:
    """
    可选：结合 OpenAI 兼容多模态接口 + Python 确定性查表引擎对图纸照片/截图执行自动审图。
    未配置 API Key 时安全降级，返回离线画质预检与引导建议，绝不抛出未处理异常。
    """
    import tempfile

    gb_audit = _import_sibling("gb_audit")
    _make_issue = gb_audit._make_issue

    eff_key = (api_key or os.environ.get("GB_AUDIT_VLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
    eff_base = (base_url or os.environ.get("GB_AUDIT_VLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    eff_model = (model or os.environ.get("GB_AUDIT_VLM_MODEL") or "gpt-4o-mini").strip()

    with tempfile.TemporaryDirectory(prefix="gb_vlm_tiles_") as tmp_dir:
        use_tiles_dir = tiles_dir if tiles_dir is not None else tmp_dir
        base_report = audit_image(file_path, tiles_dir=use_tiles_dir)

        if not eff_key:
            base_report["vlm_status"] = "skipped_no_api_key"
            if tiles_dir is None:
                base_report.pop("tiles_dir", None)
                base_report.pop("tiles", None)
            base_report["issues"] = [
                it for it in base_report["issues"]
                if it["code"] != "RASTER_INPUT_NEEDS_VISUAL_AUDIT"
            ]
            base_report["issues"].append(_make_issue(
                "RASTER_INPUT_NEEDS_VISUAL_AUDIT",
                "INFO",
                "image",
                "未检测到 VLM API Key（GB_AUDIT_VLM_API_KEY / OPENAI_API_KEY），已跳过远端视觉识别；"
                "可配置环境变量后重跑 --vlm，或使用 --tiles-dir 切出高清局部图交由 AI Agent Skill 精读审图",
                suggestion="设置 GB_AUDIT_VLM_API_KEY 后即可命令行 --vlm 一键审照片，或加 --tiles-dir <目录> 导出切片",
            ))
            s = base_report["summary"]
            s["infos"] = sum(1 for it in base_report["issues"] if it["severity"] == "INFO")
            return base_report

        content_parts: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    "你是资深中国国家标准(GB/T)机械工程图审核专家。请结合整图与局部放大切片（含90°旋正竖排公差），"
                    "严格按如下 JSON 结构输出（不要输出多余文字）：\n"
                    "{\n"
                    '  "material": "标题栏材料如45钢或null",\n'
                    '  "section_labels": ["A-A", "B-B"],\n'
                    '  "datum_letters": ["A", "B"],\n'
                    '  "texts": ["抄录图上所有尺寸公差文本如 Φ25g6(-0.007/-0.020)、2-M6-7H ↓18、全部技术要求语句"],\n'
                    '  "keyways": [{"d_mm": 25, "b_mm": 8, "bottom_h_mm": 21.5, "bottom_tol_mm": 0.2}],\n'
                    '  "visual_issues": [\n'
                    '    {"code": "ROUGHNESS_TEXT_ABOVE_SHELF|TEXT_LINE_COLLISION|ROUGHNESS_SYMBOL_INVERTED|PROJECTION_SYMBOL_ERROR|DIM_SYNTAX_ERROR|OUTDATED_GB_STANDARD", '
                    '"severity": "ERROR|WARN", "bbox_norm": [0.1, 0.2, 0.3, 0.25], "message": "具体问题与位置描述", "suggestion": "改法"}\n'
                    "  ]\n"
                    "}\n"
                    "特别重点检查：1) 粗糙度Ra数值是否错写到横线正上方；2) 第一角投影特征符号是否画反(应左小右大圆台)；"
                    "3) 尺寸数字是否压在中心线上；4) 键槽轴径d、键宽b、槽底高h与公差。"
                ),
            },
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{_encode_png_b64(file_path)}"},
            },
        ]

        for tile in base_report.get("tiles", []):
            content_parts.append({"type": "text", "text": f"[切片 {tile['name']}] {tile['purpose']}"})
            content_parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{_encode_png_b64(tile['path'])}"},
            })

        payload = {
            "model": eff_model,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": content_parts}],
        }
        req = urllib.request.Request(
            f"{eff_base}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {eff_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            raw_msg = body["choices"][0]["message"]["content"]
            parsed = _parse_json_from_llm(raw_msg)
        except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError, ValueError) as exc:
            base_report["vlm_status"] = f"vlm_error: {exc}"
            return base_report

    det_report = audit_extracted_annotations(
        texts=parsed.get("texts") or [],
        material=parsed.get("material"),
        keyways=parsed.get("keyways") or [],
        section_labels=parsed.get("section_labels") or [],
        datum_letters=parsed.get("datum_letters") or [],
    )

    merged_issues = [
        it for it in base_report["issues"]
        if it["code"] != "RASTER_INPUT_NEEDS_VISUAL_AUDIT"
    ]
    merged_issues.extend(det_report["issues"])
    for vi in (parsed.get("visual_issues") or []):
        code = str(vi.get("code") or "DIM_SYNTAX_ERROR").strip()
        sev = str(vi.get("severity") or "WARN").upper()
        if sev not in ("ERROR", "WARN", "INFO"):
            sev = "WARN"
        item = _make_issue(
            code,
            sev,
            "visual_vlm",
            str(vi.get("message") or ""),
            suggestion=str(vi.get("suggestion") or ""),
        )
        if vi.get("bbox_norm"):
            item["bbox_norm"] = vi["bbox_norm"]
        merged_issues.append(item)

    base_report["vlm_status"] = "ok"
    base_report["vlm_model"] = eff_model
    base_report["issues"] = merged_issues
    base_report["summary"]["errors"] = sum(1 for it in merged_issues if it["severity"] == "ERROR")
    base_report["summary"]["warnings"] = sum(1 for it in merged_issues if it["severity"] == "WARN")
    base_report["summary"]["infos"] = sum(1 for it in merged_issues if it["severity"] == "INFO")
    base_report["summary"]["passed"] = base_report["summary"]["errors"] == 0
    if overlay_out and any(it.get("bbox_norm") or it.get("bbox_px") for it in merged_issues):
        base_report["audit_png"] = render_image_audit_overlay(file_path, base_report, overlay_out, lang=lang)
    return base_report
