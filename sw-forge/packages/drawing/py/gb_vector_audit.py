# -*- coding: utf-8 -*-
"""
GB/T 机械工程图离线审图引擎（矢量 PDF / DXF / 位图，本地适配自 gb-drawing-kit MIT）。

核心检查项：
1. PDF 审图（基于 PyMuPDF 精确提取矢量路径、填充遮罩、dashes 与文字 span）：
   - 文字与文字重叠（TEXT_OVERLAP，自动豁免同一标注内的圆括号/上下偏差对）；
   - 文字压线/被图线穿过（TEXT_LINE_COLLISION，按绘制 zorder 精确识别白底遮罩是否已断开底层线）；
   - 表面粗糙度专项：几何识别 60° V 形符号，检测符号倒置/反置（ROUGHNESS_SYMBOL_INVERTED）、
     漏写 Ra 等参数代号（ROUGHNESS_MISSING_RA）、旧国标“其余”（ROUGHNESS_OLD_STANDARD）；
   - 文字方向倒置（TEXT_INVERTED）；
   - 线型与线宽分层（LINETYPE_RATIO / MISSING_CENTERLINE / NON_MONOCHROME_LINE / DENSE_HIDDEN_LINES）；
   - 剖面线倾角与细长筋板误剖风险（HATCH_ANGLE / HATCH_RIB_RISK）；
   - 图框越界（OUT_OF_BORDER）与仿宋字体/乱码（FONT_NON_GB / GARBLED_TEXT）。
2. DXF 审图（ezdxf 可用时优先；缺失时走本地 ASCII DXF 兼容读取器）：
   - 图层与线型分层（DXF_SINGLE_LAYER / DXF_MISSING_CENTERLINE / DXF_DUPLICATE_LINE / DXF_ZERO_LENGTH）；
   - 文本倒置、粗糙度漏写 Ra / “其余”、文本估算重叠、HATCH 剖面检查。
3. 位图/扫描件：走同目录 `gb_image_audit`（低分辨率、模糊/低对比、偏色、位图提示）。
4. 可视化批注输出：render_audit_overlay(...) 在图纸上用红/橙/蓝框标出问题位置。

本地适配说明（SW Forge）：
- 上游源码来自 `gb-drawing-kit`（MIT），仅做离线文件审图，不自动对 SolidWorks 原生 PDF 下结论；
- 依赖按需加载：PDF 用 PyMuPDF，位图用 Pillow+numpy，DXF 无 ezdxf 时使用内置纯标准库读取器；
- ISO 公差查表复用本地 `gb_check.lookup_iso_tol`，不重复维护一份 GB/T 1800.2 表。
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path
import sys
from typing import Any

try:
    import ezdxf
except Exception:  # pragma: no cover - 可选依赖
    ezdxf = None

try:
    import pymupdf
except Exception:  # pragma: no cover - 可选依赖
    pymupdf = None

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover - 可选依赖
    Image = ImageDraw = ImageFont = None

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from gb_common import (  # noqa: E402
    SHEET_SIZES_MM as STANDARD_SHEETS_MM,
    clip_segment_to_rect as _shared_clip_segment_to_rect,
    find_gb_font_path,
    iter_flat_entities,
)

PT_TO_MM = 25.4 / 72.0

RA_PARAM_RE = re.compile(
    r"(?:^|[\s/\"'])(?:[UL]\s+)?(?:[\d.\-]+\s*/\s*)?(?:Ra|Rz|Ry|Rsm|Rmr|Rp|Rv|Rt)(?=\s|\d|\(|$)",
    re.I,
)
RA_HEIGHT_PARAM_RE = re.compile(
    r"(?:^|[\s/\"'])(?:[UL]\s+)?(?:[\d.\-]+\s*/\s*)?(?:Ra|Rz|Ry|Rp|Rv|Rt)(?=\s|\d|\(|$)",
    re.I,
)
RA_EXTRA_PARAM_RE = re.compile(r"(?:^|[\s/\"'])(?:Rsm|Rmr)(?=\s|\d|\(|$)", re.I)
RA_NUM_ONLY_RE = re.compile(r"^(?:0\.012|0\.025|0\.05|0\.1|0\.2|0\.4|0\.8|1\.6|3\.2|6\.3|12\.5|25|50|100)$")
HYPHEN_QTY_RE = re.compile(r"\b\d+\s*-\s*(?:[ΦφR]\d|M\d)")

_OUTDATED_GB_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\d+\s*-\s*[A-Z]{2}\s*GB/T\s*10095\.1"),
    re.compile(r"\d+\s*CB\s*\(\s*GB/T"),
    re.compile(r"GB/T\s*10095(?:\.[12])?(?:~2)?\s*[—-]\s*2008"),
    re.compile(r"GB/T\s*11365\s*[—-]\s*1989"),
    re.compile(r"GB/T\s*10089\s*[—-]\s*1988"),
    re.compile(r"GB/T\s*3480\.5\s*[—-]\s*2008"),
    re.compile(r"GB/T\s*3077\s*[—-]\s*1999"),
    re.compile(r"GB/T\s*145\s*[—-]\s*2001"),
    re.compile(r"GB/T\s*131\s*[—-]\s*1993"),
    re.compile(r"GB/T\s*894\.1\s*[—-]\s*1986"),
    re.compile(r"GB/T\s*1095\s*[—-]\s*1979"),
    re.compile(r"GB/T\s*17851\s*[—-]\s*2010"),
    re.compile(r"GB/T\s*1800(?:\.[12])?\s*[—-]\s*2009"),
    re.compile(r"GB/T\s*1801\s*[—-]\s*2009"),
    re.compile(r"GB/T\s*1182\s*[—-]\s*(?:1996|2008)"),
    re.compile(r"GB/T\s*6403\.5\s*[—-]\s*1986"),
    re.compile(r"GB/T\s*4459\.3\s*[—-]\s*2013"),
    re.compile(r"GB/T\s*15754\s*[—-]\s*1995"),
    re.compile(r"GB/T\s*1243\s*[—-]\s*(?:1997|2006)"),
    re.compile(r"GB/T\s*11357\s*[—-]\s*(?:1989|2008)"),
    re.compile(r"GB/T\s*13575\.1\s*[—-]\s*2008"),
    re.compile(r"JB/T\s*7277\s*[—-]\s*1994"),
    re.compile(r"GB/T\s*13911\s*[—-]\s*1992"),
    re.compile(r"GB/T\s*9439\s*[—-]\s*(?:1988|2010)"),
    re.compile(r"GB/T\s*197\s*[—-]\s*(?:1981|2003)"),
    re.compile(r"GB/T\s*16675\.2\s*[—-]\s*1996"),
    re.compile(r"GB/T\s*7307\s*[—-]\s*1987"),
    re.compile(r"GB/T\s*131\s*[—-]\s*1983"),
    re.compile(r"GB/T\s*11352\s*[—-]\s*1989"),
    re.compile(r"GB/T\s*1173\s*[—-]\s*1995"),
    re.compile(r"GB/T\s*1348\s*[—-]\s*(?:1988|2009)"),
    re.compile(r"GB/T\s*6414\s*[—-]\s*1999"),
    re.compile(r"GB/T\s*117\s*[—-]\s*1986"),
    re.compile(r"GB/T\s*699\s*[—-]\s*1999"),
    re.compile(r"GB/T\s*700\s*[—-]\s*1988"),
    re.compile(r"GB/T\s*14689\s*[—-]\s*1993"),
    re.compile(r"GB/T\s*10609\.1\s*[—-]\s*1989"),
    re.compile(r"GB/T\s*4458\.[1456]\s*[—-]\s*1984"),
    re.compile(r"GB/T\s*4459\.1\s*[—-]\s*1984"),
    re.compile(r"(?<![A-Za-z])D[.·](?:Cr|Zn|Ni|Cd|Cu|Sn|Ag|YCr)\b"),
    HYPHEN_QTY_RE,
)

_OUTDATED_GB_SUGGESTION = (
    "请更新为现行国标格式（如 GB/T 10095.1-2022、GB/T 11365-2019、GB/T 10089-2018、"
    "GB/T 3480.5-2021、GB/T 3077-2015、GB/T 145-2020、GB/T 894-2017、GB/T 17851-2022、"
    "GB/T 1800.1-2020、GB/T 1182-2018、GB/T 6403.5-2008、GB/T 4459.3-2000、"
    "GB/T 15754-2025、GB/T 1243-2024、GB/T 11357-2020、GB/T 13575.1-2022、"
    "JB/T 7277-2014、GB/T 9439-2023、GB/T 11352-2009、GB/T 1173-2013、GB/T 1348-2019、"
    "GB/T 6414-2017、GB/T 117-2000、GB/T 699-2015、GB/T 14689-2008、GB/T 10609.1-2008、"
    "GB/T 4458.4-2003、GB/T 4459.1-1995、GB/T 197-2018、GB/T 16675.2-2012、GB/T 7307-2001、"
    "GB/T 13911-2008 中文镀覆+产品标准如 GB/T 9797/11379，以及 4×Φ7）"
)

HOLE_THREAD_TOL_CONFUSED_RE = re.compile(r"[Φφ]\s*\d+(?:\.\d+)?\s*-\s*[4-9][HhGgFfEe](?![A-Za-z0-9])")
DECIMAL_QTY_DIA_RE = re.compile(r"(?<!\d)\d+\.\d+\s*[×xX]\s*[Φφ]\d")
_INLINE_ISO_TOL_RE = re.compile(
    r"(?<![A-Za-z-])(\d+(?:\.\d+)?)\s*(JS\d{1,2}|js\d{1,2}|[Hhfgkmn]\d{1,2})\s*\(\s*([+-]?\d+(?:\.\d+)?)\s*/\s*([+-]?\d+(?:\.\d+)?)\s*\)"
)
_NON_CAST_STEEL_RE = re.compile(
    r"^(?:Q235[A-D]?|Q345[A-E]?|Q355[A-E]?|20|20钢|30|35|35钢|40|40钢|45|45钢|50|65Mn|40Cr|35CrMo|42CrMo|38CrMoAl|20CrMnTi|20CrMnMo|17CrNiMoA|GCr15|T8|T10)$"
)
_CAST_MATERIAL_RE = re.compile(
    r"^(?:HT\d+|QT\d+-\d+|ZG\d+-\d+|ZL\d+|ZAl[A-Za-z0-9]+|ZCu[A-Za-z0-9]+|KTH\d+-\d+|KTZ\d+-\d+)$",
    re.I,
)
_CAST_PROCESS_RE = re.compile(r"铸件(?:不得有|需经|应经|须经|消除内应力)")
_THREAD_NO_TOL_RE = re.compile(
    r"^(?:\d+\s*[×xX]\s*)?M\d+(?:\.\d+)?(?:\s*[×xX]\s*(?:0\.\d+|[1-4](?:\.\d+)?))?(?:\s*(?:↓|深)\s*\d+(?:\.\d+)?)?(?:\s*EQS)?$"
)


def _lookup_iso_tol_safe(zone: str, d_val: float) -> dict[str, Any] | None:
    """复用本地 gb_check 的 GB/T 1800.2-2020 查表，未收录范围静默返回 None。"""
    try:
        import gb_check
        return gb_check.lookup_iso_tol(zone, d_val)
    except Exception:
        return None


def _check_iso_tol_inline(txt: str, bbox_mm: tuple[float, float, float, float] | list[float] | None) -> list[dict]:
    """核查单行文本中自带极限偏差的 ISO 公差带（如 Φ18H11(+0.160/0)）是否符合 GB/T 1800.2-2020。"""
    issues: list[dict] = []
    for m in _INLINE_ISO_TOL_RE.finditer(txt):
        d_val = float(m.group(1))
        zone = m.group(2)
        exp = _lookup_iso_tol_safe(zone, d_val)
        if exp is None:
            continue
        try:
            v_up = float(m.group(3))
            v_lo = float(m.group(4))
        except ValueError:
            continue
        if abs(v_up - float(exp["upper_mm"])) > 0.0015 or abs(v_lo - float(exp["lower_mm"])) > 0.0015:
            issues.append(_make_issue(
                "ISO_TOL_VALUE_MISMATCH",
                "WARN",
                "standard",
                f"公差带极限偏差与 GB/T 1800.2-2020 不符：'{m.group(0)}'（{d_val:g}{zone} 标准应为 {exp['upper_str']}/{exp['lower_str']}）",
                bbox_mm=bbox_mm,
                suggestion=f"按 GB/T 1800.2-2020 前不含后含分段查表，{d_val:g}{zone} 应注为 ({exp['upper_str']}/{exp['lower_str']})",
            ))
    return issues


def _is_outdated_gb_text(txt: str) -> bool:
    """判断文本是否包含已废止国标/行标年号、旧电镀简写或连字符数量注法。"""
    return any(pat.search(txt) for pat in _OUTDATED_GB_PATTERNS)


def _check_shared_text_syntax(txt: str, bbox_mm: tuple[float, float, float, float] | list[float] | None) -> list[dict]:
    """PDF 与 DXF 共用的单条文本国标语法及标准代号检查。"""
    issues: list[dict] = []
    if (
        re.search(r"[Φφ]\s*[Φφ]|[Φφ]\s*\d+(?:\.\d+)?\s*[×xX]\s*[Φφ]", txt)
        or re.search(r"(?<![A-Za-z])R[SR]\d", txt, re.I)
        or txt in ("+0", "-0")
        or DECIMAL_QTY_DIA_RE.search(txt)
    ):
        issues.append(_make_issue(
            "DIM_SYNTAX_ERROR",
            "ERROR",
            "standard",
            f"尺寸标注语法错误（重复前缀、非法 '+0'/'-0' 或小数乘 Φ 误标槽/沉孔深）：'{txt}'",
            bbox_mm=bbox_mm,
            suggestion="修正重复符号（如 4×Φ20、SR8），零偏差写 '0'；孔数量必为整数，浅沉孔/槽深应标为 'Φ18 ↓2.5' 或分标",
        ))
    if HOLE_THREAD_TOL_CONFUSED_RE.search(txt):
        issues.append(_make_issue(
            "HOLE_THREAD_TOL_CONFUSED",
            "ERROR",
            "standard",
            f"光孔误用螺纹公差带格式：'{txt}'",
            bbox_mm=bbox_mm,
            suggestion="光孔公差带应字母在前数字在后（如 2×Φ5H7），数字在前（7H/6g）专用于螺纹",
        ))
    issues.extend(_check_iso_tol_inline(txt, bbox_mm))
    if _is_outdated_gb_text(txt):
        issues.append(_make_issue(
            "OUTDATED_GB_STANDARD",
            "WARN",
            "standard",
            f"检测到过时或混用的国标代号/电镀简写/连字符数量注法：'{txt}'",
            bbox_mm=bbox_mm,
            suggestion=_OUTDATED_GB_SUGGESTION,
        ))
    if re.search(r"\d\s*(?:HBw|hbw|Hbw|HBS|hbs|HB(?![A-Za-z]))", txt):
        issues.append(_make_issue(
            "HARDNESS_SYMBOL_OUTDATED",
            "WARN",
            "standard",
            f"布氏硬度代号不符合现行国标：'{txt}'",
            bbox_mm=bbox_mm,
            suggestion="按 GB/T 231.1-2018 布氏硬度代号应统一写为大写 'HBW'（禁用 HBw/HBS/裸 HB）",
        ))
    if re.search(r"调质[^\n。；;]{0,24}(?:3[5-9]|[4-6]\d)\s*HRC", txt, re.I):
        issues.append(_make_issue(
            "HEAT_TREAT_CONFLICT",
            "WARN",
            "standard",
            f"热处理工艺与硬度矛盾：'{txt}'",
            bbox_mm=bbox_mm,
            suggestion="45/40Cr 等调质（淬火+高温回火）通常为 190~250HBW（约 20~25HRC），若需 45~55HRC 应改写为表面淬火或淬火+中低温回火",
        ))
    if (
        re.search(r"未注倒角[^。；;\n]{0,14}[，,]\s*(?:表面)?粗糙度", txt)
        and not re.search(r"(?:其|倒角(?:的)?)\s*(?:表面)?粗糙度", txt)
    ):
        issues.append(_make_issue(
            "ROUGHNESS_NOTE_AMBIGUOUS",
            "WARN",
            "roughness",
            f"技术要求中倒角与粗糙度句式存在主语歧义（易与总粗糙度冲突）：'{txt}'",
            bbox_mm=bbox_mm,
            suggestion="请明确主语，改写为“未注倒角为 C1，其表面粗糙度为 Ra12.5μm”（避免“未注倒角为 C1，表面粗糙度 Ra 为 12.5μm”）",
        ))
    if _THREAD_NO_TOL_RE.match(txt.strip()):
        issues.append(_make_issue(
            "THREAD_MISSING_TOL_ZONE",
            "INFO",
            "standard",
            f"普通螺纹标注疑似漏写公差带代号：'{txt}'",
            bbox_mm=bbox_mm,
            suggestion="按 GB/T 197-2018 补充螺纹公差带代号（内螺纹常用 6H/7H，外螺纹常用 6g，如 6×M6-6H ↓12）",
        ))
    if re.search(r"(?:▱|○|≡|↗|↗↗)\s*[Φφ]\d", txt):
        issues.append(_make_issue(
            "GDT_INVALID_DIAMETER_PREFIX",
            "WARN",
            "standard",
            f"非圆柱/非空间轴线公差带误加直径符号 Φ：'{txt}'",
            bbox_mm=bbox_mm,
            suggestion="平面度、圆度、圆柱度、对称度、圆跳动、全跳动等公差值前严禁加 Φ",
        ))
    return issues


def _check_material_process_conflict(
    text_records: list[tuple[str, tuple[float, float, float, float] | None]],
    title_block_rect: tuple[float, float, float, float] | None = None,
    dxf_layers: list[str] | None = None,
) -> list[dict]:
    """核查标题栏非铸造钢材牌号与技术要求中铸件毛坯工艺条文是否矛盾（限定标题栏区域避免图面尺寸数字 20/35/45 误报）。"""
    steel_hits: list[tuple[str, tuple[float, float, float, float] | None]] = []
    cast_mat_hits: list[tuple[str, tuple[float, float, float, float] | None]] = []
    cast_proc_hits: list[tuple[str, tuple[float, float, float, float] | None]] = []

    for idx, (raw_txt, bb) in enumerate(text_records):
        txt = raw_txt.strip()
        if not txt:
            continue
        if _CAST_PROCESS_RE.search(txt):
            cast_proc_hits.append((txt, bb))

        in_tb = True
        if title_block_rect is not None:
            if bb is None:
                in_tb = False
            else:
                cx = 0.5 * (bb[0] + bb[2])
                cy = 0.5 * (bb[1] + bb[3])
                in_tb = (
                    title_block_rect[0] - 2.0 <= cx <= title_block_rect[2] + 2.0
                    and title_block_rect[1] - 2.0 <= cy <= title_block_rect[3] + 2.0
                )
        if not in_tb:
            continue

        if _CAST_MATERIAL_RE.match(txt):
            cast_mat_hits.append((txt, bb))
            continue
        if dxf_layers is not None and idx < len(dxf_layers):
            if str(dxf_layers[idx]).upper() == "DIM" and re.match(r"^\d+$", txt):
                continue
        if _NON_CAST_STEEL_RE.match(txt) and not re.search(r"(?:HT|QT|ZG|ZL|ZAl|ZCu)", txt, re.I):
            steel_hits.append((txt, bb))

    if cast_mat_hits:
        return []
    if title_block_rect is None:
        # DXF 回退路径：若未限定标题栏区域，检查全图是否有任意铸造牌号；若有则不误报尺寸数字
        if any(_CAST_MATERIAL_RE.match(raw_txt.strip()) for raw_txt, _ in text_records):
            return []
        # 若纯数字钢号出现在多处，优先保留右下角或排除明显独立尺寸数字以外的明确钢号
    if steel_hits and cast_proc_hits:
        return [_make_issue(
            "MATERIAL_PROCESS_CONFLICT",
            "WARN",
            "standard",
            f"材料牌号 '{steel_hits[0][0]}' 与铸件毛坯技术要求 '{cast_proc_hits[0][0]}' 矛盾",
            bbox_mm=cast_proc_hits[0][1] or steel_hits[0][1],
            suggestion="铸件应采用 HT150/HT200/ZG 等铸造牌号；若确为 Q235A/45 钢锻件或板材焊接件，请删改铸件气孔/砂眼条文",
        )]
    return []


def _check_thread_depth_conflict(text_entries: list[dict]) -> list[dict]:
    """核查盲螺孔的底孔深度是否小于或等于有效螺纹深度（兼容单行文本与分离 span）。"""
    issues: list[dict] = []
    seen_ids: set[int] = set()
    num_only_re = re.compile(r"^(\d+(?:\.\d+)?)$")
    thread_tag_re = re.compile(r"(?:^|[\s×xX*])M\d+")

    # 1. 同字符串内部包含两行/两段螺孔与底孔深度
    inline_re = re.compile(
        r"(?:^|[\s×xX*])M\d+[^\n]{0,16}?(?:↓|深)\s*(\d+(?:\.\d+)?)[\s\S]{0,24}?孔\s*(?:↓|深)?\s*(\d+(?:\.\d+)?)"
    )
    for idx, ent in enumerate(text_entries):
        m_in = inline_re.search(ent["text"])
        if m_in:
            t_d = float(m_in.group(1))
            h_d = float(m_in.group(2))
            if h_d <= t_d + 1e-6:
                seen_ids.add(idx)
                issues.append(_make_issue(
                    "THREAD_DEPTH_CONFLICT",
                    "WARN",
                    "standard",
                    f"盲螺孔底孔深度 ({h_d:g}) 小于或等于有效螺纹深度 ({t_d:g})：'{ent['text']}'",
                    bbox_mm=ent["bbox"],
                    suggestion="盲螺孔加工必须先钻底孔再攻丝，底孔深度应大于有效螺纹深度（通常多出 ≥ 0.5d~6mm）",
                ))

    # 2. 基于空间位置配对同行深度数字与下方 '孔↓...' 行
    for i, m_ent in enumerate(text_entries):
        if i in seen_ids:
            continue
        txt_m = m_ent["text"]
        if not thread_tag_re.search(txt_m):
            continue
        mx, my = m_ent["center"]
        t_depth = None
        m_t = re.search(r"(?:↓|深)\s*(\d+(?:\.\d+)?)", txt_m)
        if m_t:
            t_depth = float(m_t.group(1))
        else:
            right_nums = []
            for j, n_ent in enumerate(text_entries):
                if j == i:
                    continue
                m_n = num_only_re.match(n_ent["text"])
                if not m_n:
                    continue
                nx, ny = n_ent["center"]
                if 0.5 < nx - mx <= 24.0 and abs(ny - my) <= 2.0:
                    right_nums.append((nx - mx, float(m_n.group(1))))
            if right_nums:
                right_nums.sort(key=lambda it: it[0])
                t_depth = right_nums[0][1]
        if t_depth is None:
            continue

        # 查找下方紧邻的 '孔...' 行
        for k, h_ent in enumerate(text_entries):
            if k == i:
                continue
            txt_h = h_ent["text"]
            if not txt_h.startswith("孔"):
                continue
            hx, hy = h_ent["center"]
            if abs(hx - mx) > 28.0 or not (1.5 <= my - hy <= 12.0):
                continue
            h_depth = None
            m_h = re.match(r"^孔\s*(?:↓|深)?\s*(\d+(?:\.\d+)?)$", txt_h)
            if m_h:
                h_depth = float(m_h.group(1))
            else:
                h_right = []
                for j, n_ent in enumerate(text_entries):
                    if j in (i, k):
                        continue
                    m_n = num_only_re.match(n_ent["text"])
                    if not m_n:
                        continue
                    nx, ny = n_ent["center"]
                    if 0.5 < nx - hx <= 15.0 and abs(ny - hy) <= 2.0:
                        h_right.append((nx - hx, float(m_n.group(1))))
                if h_right:
                    h_right.sort(key=lambda it: it[0])
                    h_depth = h_right[0][1]
            if h_depth is not None and h_depth <= t_depth + 1e-6:
                seen_ids.add(i)
                issues.append(_make_issue(
                    "THREAD_DEPTH_CONFLICT",
                    "WARN",
                    "standard",
                    f"盲螺孔底孔深度 ({h_depth:g}) 小于或等于有效螺纹深度 ({t_depth:g})（'{txt_m}' 配 '{txt_h}'）",
                    bbox_mm=h_ent["bbox"],
                    suggestion="盲螺孔底孔深度必须大于有效螺纹深度，避免丝锥顶底或螺纹有效长度不足",
                ))
                break
    return issues

_FONT_CMAP_CACHE: dict[str, set[int]] = {}


def _ttf_cmap_codepoints(path: str) -> set[int]:
    """纯标准库读取 TrueType/OpenType cmap（format 4/12），供无 fontTools 环境兜底。"""
    data = Path(path).read_bytes()

    def u16(pos):
        return int.from_bytes(data[pos:pos + 2], "big")

    def u32(pos):
        return int.from_bytes(data[pos:pos + 4], "big")

    base = 0
    if data[:4] == b"ttcf":
        if len(data) < 16:
            return set()
        base = u32(12)
    num_tables = u16(base + 4)
    cmap_off = None
    for i in range(num_tables):
        rec = base + 12 + i * 16
        if data[rec:rec + 4] == b"cmap":
            cmap_off = u32(rec + 8)
            break
    if cmap_off is None:
        return set()
    n_sub = u16(cmap_off + 2)
    subtables = []
    for i in range(n_sub):
        rec = cmap_off + 4 + i * 8
        pid, eid, off = u16(rec), u16(rec + 2), u32(rec + 4)
        subtables.append((pid, eid, cmap_off + off))
    # 优先 Unicode 全平面/基本平面，再 Windows BMP
    subtables.sort(key=lambda t: (
        0 if (t[0], t[1]) in ((3, 10), (0, 4), (0, 6)) else
        1 if (t[0], t[1]) in ((3, 1), (0, 0), (0, 1), (0, 2), (0, 3)) else 2
    ))
    for _pid, _eid, off in subtables:
        fmt = u16(off)
        if fmt == 12 and len(data) >= off + 16:
            n_groups = u32(off + 12)
            codes = set()
            for gi in range(n_groups):
                g = off + 16 + gi * 12
                if g + 12 > len(data):
                    break
                start, end, start_glyph = u32(g), u32(g + 4), u32(g + 8)
                if end < start or end - start > 0x100000:
                    continue
                for cp in range(start, end + 1):
                    if start_glyph + (cp - start) != 0:
                        codes.add(cp)
            if codes:
                return codes
        elif fmt == 4 and len(data) >= off + 14:
            seg_x2 = u16(off + 6)
            seg = seg_x2 // 2
            if seg <= 0:
                continue
            end_pos = off + 14
            start_pos = end_pos + seg * 2 + 2
            delta_pos = start_pos + seg * 2
            range_pos = delta_pos + seg * 2
            codes = set()
            for i in range(seg):
                end_c = u16(end_pos + i * 2)
                start_c = u16(start_pos + i * 2)
                delta = u16(delta_pos + i * 2)
                ro = u16(range_pos + i * 2)
                if start_c == 0xFFFF and end_c == 0xFFFF:
                    continue
                for cp in range(start_c, min(end_c, 0xFFFE) + 1):
                    if ro == 0:
                        gid = (cp + delta) & 0xFFFF
                    else:
                        pos = range_pos + i * 2 + ro + (cp - start_c) * 2
                        if pos + 2 > len(data):
                            continue
                        gid = u16(pos)
                        if gid != 0:
                            gid = (gid + delta) & 0xFFFF
                    if gid != 0:
                        codes.add(cp)
            if codes:
                return codes
    return set()


def _get_gb_font_cmap() -> set[int]:
    """缓存当前国标/仿宋字体的 Unicode cmap，用于精确识别缺字 .notdef。"""
    fp = find_gb_font_path("drawing")
    if fp is None:
        return set()
    key = str(fp)
    if key in _FONT_CMAP_CACHE:
        return _FONT_CMAP_CACHE[key]
    codes: set[int] = set()
    try:
        from fontTools.ttLib import TTFont

        tt = TTFont(key, fontNumber=0)
        cmap = tt.getBestCmap() or {}
        codes = set(cmap.keys())
        tt.close()
    except Exception:
        try:
            codes = _ttf_cmap_codepoints(key)
        except Exception:
            codes = set()
    _FONT_CMAP_CACHE[key] = codes
    return codes


AUDIT_RULE_I18N: dict[str, dict[str, str]] = {
    "DATUM_SECTION_LETTER_COLLISION": {
        "zh": "基准与剖视字母冲突",
        "en": "Datum-Section Letter Clash",
        "en_detail": "Datum letter collides with section/view label; pick a distinct letter per GB/T 1182-2018.",
    },
    "DENSE_HIDDEN_LINES": {
        "zh": "虚线过密建议改剖视",
        "en": "Dense Hidden Lines",
        "en_detail": "Excessive hidden lines clutter the view; convert to a section or half-section view.",
    },
    "DIM_30DEG_FORBIDDEN_ZONE": {
        "zh": "落入30°标注禁区",
        "en": "30° Forbidden Zone",
        "en_detail": "Dimension text falls in the (-90°, -60°] 30° forbidden zone; place horizontally via leader.",
    },
    "DIM_RADIAL_NOT_HORIZONTAL": {
        "zh": "径向尺寸未水平引出",
        "en": "Non-Horizontal Radial Dim",
        "en_detail": "Radial/diameter callout should terminate on a horizontal leader shelf.",
    },
    "DIM_SYNTAX_ERROR": {
        "zh": "尺寸语法错误",
        "en": "Dimension Syntax Error",
        "en_detail": "Invalid quantity/diameter syntax (e.g. decimal multiplier before diameter).",
    },
    "DXF_DUPLICATE_LINE": {
        "zh": "DXF重复图线",
        "en": "DXF Duplicate Line",
        "en_detail": "Overlapping duplicate LINE entities detected in DXF modelspace; deduplicate geometry.",
    },
    "DXF_MISSING_CENTERLINE_LAYER": {
        "zh": "DXF缺中心线层",
        "en": "DXF Missing Centerline Layer",
        "en_detail": "No dedicated CENTER layer or centerline linetype entities found in DXF.",
    },
    "DXF_SINGLE_LAYER": {
        "zh": "DXF未分层",
        "en": "DXF Single Layer",
        "en_detail": "All DXF entities reside on a single layer; separate OUTLINE, CENTER, DIM, HATCH, and TEXT.",
    },
    "DXF_TEXT_INVERTED": {
        "zh": "DXF文字倒置",
        "en": "DXF Inverted Text",
        "en_detail": "Text rotation in DXF causes upside-down reading; normalize angle to (-90°, 90°].",
    },
    "DXF_TEXT_OVERLAP": {
        "zh": "DXF文字重叠",
        "en": "DXF Text Overlap",
        "en_detail": "Estimated text bounding boxes overlap in DXF; adjust dimension spacing.",
    },
    "DXF_ZERO_LENGTH": {
        "zh": "DXF零长图元",
        "en": "DXF Zero-Length Entity",
        "en_detail": "Degenerate zero-length LINE or ARC entity detected in DXF; clean up geometry.",
    },
    "EMPTY_PDF": {
        "zh": "空PDF文件",
        "en": "Empty PDF",
        "en_detail": "Input PDF has zero pages and cannot be audited.",
    },
    "EXCESSIVE_DIM_OFFSET": {
        "zh": "标注距轮廓过远",
        "en": "Excessive Dim Offset",
        "en_detail": "Annotation is placed too far from the measured contour; keep first tier 7-10 mm from edge.",
    },
    "FLOATING_DIM_TEXT": {
        "zh": "尺寸数字悬空脱离",
        "en": "Floating Dimension Text",
        "en_detail": "Dimension text lacks an underlying dimension line or horizontal leader shelf within clearance.",
    },
    "FONT_GLYPH_MISSING": {
        "zh": "字体缺字/方框",
        "en": "Missing Font Glyph",
        "en_detail": "Embedded drawing font lacks glyph(s); replace special Unicode symbols with vector helpers.",
    },
    "FONT_NON_GB": {
        "zh": "未内嵌仿宋字体",
        "en": "Non-GB Font",
        "en_detail": "Chinese text detected without embedded FangSong font; set GB_DRAWING_FONT or install FangSong.",
    },
    "GARBLED_TEXT": {
        "zh": "疑似乱码字符",
        "en": "Garbled Text",
        "en_detail": "Replacement or tofu glyph detected; enable unicode_minus=False and Type42 embedding.",
    },
    "GDT_ARROW_PARALLEL_TO_SURFACE": {
        "zh": "公差箭头平行于表面",
        "en": "GD&T Arrow Parallel to Surface",
        "en_detail": "GD&T leader arrow must point normal to the toleranced surface or its extension line, not parallel along it.",
    },
    "GDT_FORM_WITH_DATUM": {
        "zh": "形状公差错带基准",
        "en": "Form Tol With Datum",
        "en_detail": "Form tolerances (straightness/flatness/roundness/cylindricity) must not reference a datum.",
    },
    "GDT_HIERARCHY_CONFLICT": {
        "zh": "几何公差层级冲突",
        "en": "GD&T Hierarchy Conflict",
        "en_detail": "Violate T_form < T_orientation < T_location or parallelism >= distance tolerance.",
    },
    "GDT_INVALID_DIAMETER_PREFIX": {
        "zh": "几何公差误加Φ",
        "en": "Invalid Φ Prefix in GD&T",
        "en_detail": "Planar/runout/symmetry/cylindricity/roundness tolerance zone must not carry a Φ prefix.",
    },
    "GDT_LEADER_INVALID_SIDE": {
        "zh": "公差框指引线出边错误",
        "en": "Invalid GD&T Leader Exit Side",
        "en_detail": "Horizontal GD&T frames must exit horizontally from left/right ends; vertical frames from top/bottom ends.",
    },
    "GDT_MISSING_DATUM": {
        "zh": "几何公差缺基准",
        "en": "GD&T Missing Datum",
        "en_detail": "Orientation, runout, coaxiality, or symmetry tolerance requires a datum reference.",
    },
    "GDT_MISSING_DIAMETER_PREFIX": {
        "zh": "几何公差漏加Φ",
        "en": "GD&T Missing Φ Prefix",
        "en_detail": "Coaxiality (and cylindrical tolerance zones) must carry a Φ prefix.",
    },
    "GDT_UNDEFINED_DATUM": {
        "zh": "引用未定义基准",
        "en": "Undefined Datum Ref",
        "en_detail": "Feature control frame references a datum letter not defined anywhere on the sheet.",
    },
    "GENERAL_ROUGHNESS_EMPTY": {
        "zh": "集中粗糙度缺数值",
        "en": "Empty General Roughness",
        "en_detail": "General surface roughness symbol above title block lacks a parameter value (e.g. Ra 6.3).",
    },
    "GEOM_OUT_OF_BORDER": {
        "zh": "几何越出图框",
        "en": "Geometry Out of Border",
        "en_detail": "Vector geometry extends outside the inner drawing frame.",
    },
    "HARDNESS_SYMBOL_OUTDATED": {
        "zh": "硬度代号过时",
        "en": "Outdated Hardness Symbol",
        "en_detail": "Use HBW for Brinell hardness per GB/T 231.1-2018 instead of HB or HBS.",
    },
    "HATCH_ANGLE": {
        "zh": "剖面线倾角不规范",
        "en": "Non-Standard Hatch Angle",
        "en_detail": "Section hatch lines should be inclined at ±45° (or ±30°/±60° for mating parts).",
    },
    "HEAT_TREAT_CONFLICT": {
        "zh": "热处理硬度矛盾",
        "en": "Heat-Treatment Conflict",
        "en_detail": "Quenched-and-tempered steel hardness exceeds physical range (~190-260 HBW / 20-32 HRC).",
    },
    "HOLE_THREAD_TOL_CONFUSED": {
        "zh": "光孔螺纹公差混用",
        "en": "Hole-Thread Tol Confused",
        "en_detail": "Plain hole uses hyphenated thread tolerance syntax; write ΦdH7 for holes or M.. -6H for threads.",
    },
    "ISO_TOL_VALUE_MISMATCH": {
        "zh": "公差带数值不符",
        "en": "ISO Tol Value Mismatch",
        "en_detail": "Written limit deviations disagree with GB/T 1800.2-2020 for the nominal size and tolerance class.",
    },
    "LEADER_LINE_CROSSING": {
        "zh": "指引线交叉",
        "en": "Leader Line Crossing",
        "en_detail": "Part-number or callout leader lines cross each other; reorder balloon anchors.",
    },
    "LINETYPE_RATIO": {
        "zh": "粗细线宽比不符",
        "en": "Linewidth Ratio Error",
        "en_detail": "Thick-to-thin line width ratio violates GB/T 4457.4 (expected >= 2:1).",
    },
    "MATERIAL_PROCESS_CONFLICT": {
        "zh": "材料与工艺矛盾",
        "en": "Material-Process Conflict",
        "en_detail": "Wrought steel material conflicts with casting-defect/annealing technical notes.",
    },
    "MISSING_CENTERLINE": {
        "zh": "缺少中心线",
        "en": "Missing Centerline",
        "en_detail": "No chain-dot centerline detected on the drawing; add axis/symmetry centerlines.",
    },
    "NON_MONOCHROME_LINE": {
        "zh": "非单色图线",
        "en": "Non-Monochrome Line",
        "en_detail": "Colored drawing geometry detected; engineering sheets should use monochrome black ink.",
    },
    "OUTDATED_GB_STANDARD": {
        "zh": "过时国标或连字符",
        "en": "Outdated GB Standard",
        "en_detail": "Superseded GB/T year, old plating shorthand (D.Cr), or hyphenated quantity (4-Φd) detected.",
    },
    "OUT_OF_BORDER": {
        "zh": "文字越出图框",
        "en": "Text Out of Border",
        "en_detail": "Text span extends beyond the inner border margins; move annotations inside the frame.",
    },
    "PARTS_LIST_MISMATCH": {
        "zh": "序号与明细栏不符",
        "en": "Parts List Mismatch",
        "en_detail": "Balloon item numbers on the assembly view do not match the parts list table.",
    },
    "ROUGHNESS_EXTRA_PARAM_ALONE": {
        "zh": "附加粗糙度参数单用",
        "en": "Aux Roughness Alone",
        "en_detail": "Auxiliary parameters (Rsm/Rmr) cannot be used alone; pair with Ra or Rz.",
    },
    "ROUGHNESS_LINE_COLLISION": {
        "zh": "粗糙度符号压线碰撞",
        "en": "Roughness Symbol Collision",
        "en_detail": "Unrelated dimension extension or leader line cuts across the surface roughness symbol or shelf.",
    },
    "ROUGHNESS_MISSING_RA": {
        "zh": "粗糙度漏写Ra",
        "en": "Missing Ra Parameter",
        "en_detail": "Surface texture symbol omits parameter code (Ra/Rz) per GB/T 131-2006.",
    },
    "ROUGHNESS_NOTE_AMBIGUOUS": {
        "zh": "倒角粗糙度有歧义",
        "en": "Ambiguous Roughness Note",
        "en_detail": "Clarify chamfer roughness subject (e.g. 'its surface roughness') to avoid ambiguity.",
    },
    "ROUGHNESS_OLD_STANDARD": {
        "zh": "旧版“其余”注法",
        "en": "Outdated Roughness Note",
        "en_detail": "Replace legacy '其余' wording with GB/T 131-2006 general roughness notation above title block.",
    },
    "ROUGHNESS_SYMBOL_INVERTED": {
        "zh": "粗糙度符号倒置",
        "en": "Inverted Roughness Symbol",
        "en_detail": "Surface roughness V-tip must point from outside material toward the surface; use horizontal leader on bottom/right faces.",
    },
    "ROUGHNESS_TEXT_ABOVE_SHELF": {
        "zh": "粗糙度字位颠倒",
        "en": "Roughness Text Misplaced",
        "en_detail": "Place Ra/Rz value directly below the horizontal shelf (position a) and process notes above (position c).",
    },
    "SECTION_UNPAIRED_LABEL": {
        "zh": "剖切标号未配对",
        "en": "Unpaired Section Label",
        "en_detail": "Section view title lacks a matching cutting-plane label (or vice versa).",
    },
    "SHEET_UNDERUTILIZED": {
        "zh": "图幅占空比过低",
        "en": "Sheet Underutilized",
        "en_detail": "Views occupy too little of the usable sheet area; increase view scale or use a tighter sheet size.",
    },
    "TEXT_CROWDING": {
        "zh": "标注文字过密",
        "en": "Text Crowding",
        "en_detail": "Adjacent annotations are tightly packed (< 0.6 mm gap); increase clearance.",
    },
    "TEXT_INVERTED": {
        "zh": "文字方向倒置",
        "en": "Inverted Text",
        "en_detail": "Text is upside-down or rotated out of readable orientation per GB/T 4458.4.",
    },
    "TEXT_LINE_COLLISION": {
        "zh": "文字压线",
        "en": "Text-Line Collision",
        "en_detail": "Drawing line crosses unmasked annotation text; shift text or break/mask underlying line.",
    },
    "TEXT_OVERLAP": {
        "zh": "文字重叠",
        "en": "Text Overlap",
        "en_detail": "Two text annotations overlap each other; separate dimension tiers or leader shelves.",
    },
    "THREAD_DEPTH_CONFLICT": {
        "zh": "螺纹与底孔深度冲突",
        "en": "Thread Depth Conflict",
        "en_detail": "Blind-hole drill depth must be strictly greater than effective thread depth.",
    },
    "THREAD_MISSING_TOL_ZONE": {
        "zh": "螺纹漏标公差带",
        "en": "Thread Missing Tol Zone",
        "en_detail": "Metric thread callout should specify tolerance class (e.g. 6H for internal, 6g for external).",
    },
    "TOLERANCE_ORDER_ERROR": {
        "zh": "上下偏差顺序错误",
        "en": "Tolerance Order Error",
        "en_detail": "Upper limit deviation must be strictly greater than lower limit deviation.",
    },
    "IMAGE_LOW_RESOLUTION": {
        "zh": "图片分辨率偏低",
        "en": "Low Image Resolution",
        "en_detail": "Image resolution is low (<1200 px); inspect zoomed tiles to verify tiny deviation digits.",
    },
    "IMAGE_BLURRY_OR_LOW_CONTRAST": {
        "zh": "图片模糊或对比度低",
        "en": "Blurry or Low Contrast",
        "en_detail": "Image appears blurry or low-contrast; recapture evenly lit, sharp orthogonal photo.",
    },
    "IMAGE_COLOR_OR_PHOTO_CAST": {
        "zh": "含彩色或拍照底色",
        "en": "Color Cast / Photo Background",
        "en_detail": "Color or photo background detected; prefer monochrome PDF/DXF export for full vector audit.",
    },
    "KEYWAY_SPEC_MISMATCH": {
        "zh": "键槽尺寸或公差不符",
        "en": "Keyway Spec Mismatch",
        "en_detail": "Keyway width, bottom height (d - t1), or depth tolerance disagrees with GB/T 1095-2003.",
    },
    "RASTER_INPUT_NEEDS_VISUAL_AUDIT": {
        "zh": "位图转入混合审图",
        "en": "Raster Hybrid Audit Mode",
        "en_detail": "Raster/scanned drawing pre-checked; inspect generated tiles via Agent Skill, pass --vlm, or run --check-texts/--check-keyway.",
    },
    "PROJECTION_SYMBOL_ERROR": {
        "zh": "投影符号方向错误",
        "en": "Wrong Projection Symbol",
        "en_detail": "GB/T requires first-angle projection symbol (smaller end on left of frustum, concentric circles on right).",
    },
    "CLOSED_DIM_CHAIN": {
        "zh": "存在封闭尺寸链",
        "en": "Closed Dimension Chain",
        "en_detail": "Collinear chained segment dimensions sum exactly to a parallel overall dimension; leave one non-critical segment open per GB/T 4458.4.",
    },
    "SECTION_ISOLATED_HATCH_ISLAND": {
        "zh": "剖面块悬空分离",
        "en": "Isolated Section Hatch Island",
        "en_detail": "Hatched section island is completely disconnected from the main body by missing visible end-face outlines across a through-hole/cavity.",
    },
}


def format_rule_label(code: str, lang: str = "zh") -> str:
    """按语言模式（zh / en / both）格式化审图规则短标签。"""
    mode = (lang or "zh").lower().strip()
    info = AUDIT_RULE_I18N.get(code)
    if not info:
        return code
    if mode == "en":
        return info["en"]
    if mode == "both":
        return f"{info['zh']} [{code}]"
    return info["zh"]


def _make_issue(
    code: str,
    severity: str,
    category: str,
    message: str,
    bbox_mm: tuple[float, float, float, float] | list[float] | None = None,
    suggestion: str = "",
) -> dict[str, Any]:
    bb = [round(float(v), 2) for v in bbox_mm] if bbox_mm is not None else None
    pos = [round(0.5 * (bb[0] + bb[2]), 2), round(0.5 * (bb[1] + bb[3]), 2)] if bb is not None else None
    info = AUDIT_RULE_I18N.get(code, {})
    return {
        "code": code,
        "title_zh": info.get("zh", code),
        "title_en": info.get("en", code),
        "severity": severity,
        "category": category,
        "message": message,
        "bbox_mm": bb,
        "pos_mm": pos,
        "suggestion": suggestion,
    }


def _detect_sheet_format(w_mm: float, h_mm: float) -> tuple[str, tuple[float, float, float, float]]:
    best_name = "CUSTOM"
    best_diff = 1e9
    for name, (sw, sh) in STANDARD_SHEETS_MM.items():
        diff = abs(w_mm - sw) + abs(h_mm - sh)
        if diff < best_diff:
            best_diff = diff
            best_name = name
    if best_diff <= 4.0:
        c_def = 5.0 if best_name in ("A3", "A4H", "A4V") else 10.0
        return best_name, (25.0, c_def, w_mm - c_def, h_mm - c_def)
    return "CUSTOM", (0.0, 0.0, w_mm, h_mm)


def _rect_intersect(a: tuple[float, float, float, float], b: tuple[float, float, float, float]):
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _rect_area(r: tuple[float, float, float, float]) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _seg_intersects_rect(p1: tuple[float, float], p2: tuple[float, float], r: tuple[float, float, float, float]) -> bool:
    """Liang-Barsky 算法判断线段是否穿过矩形内部。"""
    return _shared_clip_segment_to_rect(p1, p2, r, eps=1e-6) is not None


def _pt_dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _point_to_seg_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    px, py = pt
    ax, ay = a
    bx, by = b
    vx, vy = bx - ax, by - ay
    denom = vx * vx + vy * vy
    if denom < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / denom))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def _is_white_color(col) -> bool:
    if col is None or not isinstance(col, (tuple, list)) or len(col) < 3:
        return False
    return col[0] >= 0.94 and col[1] >= 0.94 and col[2] >= 0.94


def _is_monochrome(col) -> bool:
    if col is None or not isinstance(col, (tuple, list)) or len(col) < 3:
        return True
    return (max(col[:3]) - min(col[:3])) <= 0.15


def _classify_dashes(dashes_str: str | None) -> str:
    if not dashes_str or dashes_str in ("None", "[] 0", "[]"):
        return "solid"
    nums = [float(v) for v in re.findall(r"[-+]?\d*\.?\d+", dashes_str.split("]")[0])]
    if len(nums) <= 1:
        return "solid"
    if len(nums) == 2:
        return "hidden"
    if len(nums) == 4:
        return "center"
    return "phantom"


def _clip_segment_to_rect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    r: tuple[float, float, float, float],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Liang-Barsky 线段矩形裁剪，返回落在矩形内的子线段。"""
    return _shared_clip_segment_to_rect(p1, p2, r, eps=1e-6)


def _detect_inner_rect(
    segments: list[dict],
    w_mm: float,
    h_mm: float,
    fallback_rect: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """从粗实线线段中自动识别实际内图框边界（同时兼容非装订边 c=5mm 与 c=10mm）。"""
    left_xs = []
    right_xs = []
    bot_ys = []
    top_ys = []
    for s in segments:
        if s["kind"] != "solid" or s["width_mm"] < 0.35:
            continue
        p1, p2 = s["p1"], s["p2"]
        if abs(p1[0] - p2[0]) < 0.3 and s["length"] >= h_mm * 0.72:
            vx = 0.5 * (p1[0] + p2[0])
            if 15.0 <= vx <= 35.0:
                left_xs.append(vx)
            elif w_mm - 20.0 <= vx <= w_mm - 3.0:
                right_xs.append(vx)
        elif abs(p1[1] - p2[1]) < 0.3 and s["length"] >= w_mm * 0.72:
            vy = 0.5 * (p1[1] + p2[1])
            if 3.0 <= vy <= 20.0:
                bot_ys.append(vy)
            elif h_mm - 20.0 <= vy <= h_mm - 3.0:
                top_ys.append(vy)
    if left_xs and right_xs and bot_ys and top_ys:
        return (max(left_xs), max(bot_ys), min(right_xs), min(top_ys))
    return fallback_rect


def _extract_pdf_primitives(page: pymupdf.Page, w_mm: float, h_mm: float):
    """提取 PDF 页面中的所有文字 span（含坐标转换）、裁剪后的描边线段与白底遮罩矩形。"""
    # 1. 文字
    page_h_mm = h_mm
    spans = []
    td = page.get_text("dict")
    for b_idx, block in enumerate(td.get("blocks", [])):
        if block.get("type") != 0:
            continue
        for l_idx, line in enumerate(block.get("lines", [])):
            dir_pdf = line.get("dir", (1.0, 0.0))
            dx_s, dy_s = float(dir_pdf[0]), -float(dir_pdf[1])
            for _s_idx, sp in enumerate(line.get("spans", [])):
                txt = sp.get("text", "")
                if not txt or not txt.strip():
                    continue
                bx0, by0, bx1, by1 = [float(v) * PT_TO_MM for v in sp["bbox"]]
                # PDF 原点在左上角 -> 转为左下角毫米坐标系
                sy0 = page_h_mm - by1
                sy1 = page_h_mm - by0
                spans.append({
                    "id": len(spans),
                    "block_id": b_idx,
                    "line_id": f"{b_idx}:{l_idx}",
                    "text": txt,
                    "stripped": txt.strip(),
                    "size_pt": float(sp.get("size", 9.0)),
                    "font": str(sp.get("font", "")),
                    "color": sp.get("color", 0),
                    "dir": (dx_s, dy_s),
                    "bbox": (bx0, sy0, bx1, sy1),
                    "center": (0.5 * (bx0 + bx1), 0.5 * (sy0 + sy1)),
                    "w": bx1 - bx0,
                    "h": sy1 - sy0,
                })

    # 2. 矢量路径（用 extended=True 追踪 clip scissor，防止被 PDF clip 隐藏的线段引发误报）
    segments = []
    white_masks = []
    draw_colors_bad = []
    drawings = page.get_drawings(extended=True)
    clip_stack: dict[int, tuple[float, float, float, float]] = {}

    for d_idx, d in enumerate(drawings):
        dtype = d.get("type")
        lvl = int(d.get("level") or 0)
        if dtype == "clip":
            # 清除同级及更深层旧 clip
            for k in [k for k in clip_stack if k >= lvl]:
                del clip_stack[k]
            sc = d.get("scissor")
            if sc is not None:
                sx0, sy0_p, sx1, sy1_p = [float(v) * PT_TO_MM for v in sc]
                clip_stack[lvl] = (sx0, page_h_mm - sy1_p, sx1, page_h_mm - sy0_p)
            continue

        # 计算当前路径生效的合并裁剪矩形
        active_clip: tuple[float, float, float, float] | None = None
        for cl_lvl, cl_rect in clip_stack.items():
            if cl_lvl < lvl:
                active_clip = cl_rect if active_clip is None else _rect_intersect(active_clip, cl_rect)

        fill = d.get("fill")
        stroke = d.get("color")
        width_pt = float(d.get("width") or 0.0)
        width_mm = width_pt * PT_TO_MM
        dashes_kind = _classify_dashes(str(d.get("dashes")))
        rect = d.get("rect")

        if fill is not None and _is_white_color(fill) and rect is not None:
            rx0, ry0, rx1, ry1 = [float(v) * PT_TO_MM for v in rect]
            w_r, h_r = rx1 - rx0, ry1 - ry0
            # 按实际页面尺寸动态排除整张纸背景白底
            if w_r < w_mm * 0.92 or h_r < h_mm * 0.92:
                white_masks.append({
                    "draw_idx": d_idx,
                    "bbox": (rx0, page_h_mm - ry1, rx1, page_h_mm - ry0),
                })

        if stroke is not None and width_mm >= 0.05:
            if not _is_monochrome(stroke):
                draw_colors_bad.append((d_idx, stroke, rect))

            def to_sheet(pt, _page_h: float = page_h_mm) -> tuple[float, float]:
                return (float(pt.x) * PT_TO_MM, _page_h - float(pt.y) * PT_TO_MM)

            def push_seg(
                pa: tuple[float, float],
                pb: tuple[float, float],
                is_curve: bool = False,
                _clip: tuple[float, float, float, float] | None = active_clip,
                _d_idx: int = d_idx,
                _w_mm: float = width_mm,
                _kind: str = dashes_kind,
            ):
                if _clip is not None:
                    clipped = _clip_segment_to_rect(pa, pb, _clip)
                    if clipped is None:
                        return
                    pa, pb = clipped
                length = _pt_dist(pa, pb)
                min_len = 0.12 if is_curve else 0.15
                if length >= min_len:
                    segments.append({
                        "draw_idx": _d_idx,
                        "p1": pa,
                        "p2": pb,
                        "length": length,
                        "width_mm": _w_mm,
                        "kind": _kind,
                        "is_curve": is_curve,
                        "bbox": (min(pa[0], pb[0]), min(pa[1], pb[1]), max(pa[0], pb[0]), max(pa[1], pb[1])),
                    })

            for item in d.get("items", []):
                op = item[0]
                if op == "l":
                    push_seg(to_sheet(item[1]), to_sheet(item[2]), is_curve=False)
                elif op == "re":
                    r_box = item[1]
                    x0, y0_p, x1, y1_p = [float(v) * PT_TO_MM for v in r_box]
                    y0, y1 = page_h_mm - y1_p, page_h_mm - y0_p
                    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
                    for k in range(4):
                        push_seg(corners[k], corners[(k + 1) % 4], is_curve=False)
                elif op == "qu":
                    quad = item[1]
                    qpts = [to_sheet(quad.ul), to_sheet(quad.ur), to_sheet(quad.lr), to_sheet(quad.ll)]
                    for k in range(4):
                        push_seg(qpts[k], qpts[(k + 1) % 4], is_curve=False)
                elif op == "c":
                    pts = [to_sheet(item[1]), to_sheet(item[2]), to_sheet(item[3]), to_sheet(item[4])]
                    for a, b in [(pts[0], pts[2]), (pts[2], pts[3])]:
                        if _pt_dist(a, b) >= 0.25:
                            push_seg(a, b, is_curve=True)

    return spans, segments, white_masks, draw_colors_bad


def _check_text_overlaps(spans: list[dict]) -> list[dict]:
    issues = []
    n = len(spans)
    for i in range(n):
        a = spans[i]
        # 跳过纯空格或单符号括号在同一个公差对内
        for j in range(i + 1, n):
            b = spans[j]
            if a["line_id"] == b["line_id"]:
                continue
            inter = _rect_intersect(a["bbox"], b["bbox"])
            if inter is None:
                continue
            iw, ih = inter[2] - inter[0], inter[3] - inter[1]
            if iw <= 0.35 or ih <= 0.35:
                continue
            min_area = max(1e-6, min(_rect_area(a["bbox"]), _rect_area(b["bbox"])))
            ratio = _rect_area(inter) / min_area

            # 同一尺寸标注里的括号、公差上下偏差紧邻豁免（如 "(" 与 "+0.021"、以及上下偏差叠放微擦边）
            is_tol_pair = (
                (a["stripped"] in ("(", ")") or b["stripped"] in ("(", ")"))
                or (
                    a["size_pt"] <= 7.5
                    and b["size_pt"] <= 7.5
                    and _pt_dist(a["center"], b["center"]) < 6.0
                    and ratio < 0.28
                )
            )
            if is_tol_pair and ratio < 0.28:
                continue

            if ratio >= 0.14:
                sev = "ERROR" if ratio >= 0.30 else "WARN"
                issues.append(_make_issue(
                    "TEXT_OVERLAP",
                    sev,
                    "collision",
                    f"文字重叠（重叠率 {ratio * 100:.0f}%）：'{a['stripped']}' 与 '{b['stripped']}'",
                    bbox_mm=inter,
                    suggestion="调整标注偏移量或引线落点，错开文字包围盒",
                ))
    return issues


def _check_text_line_collisions(
    spans: list[dict],
    segments: list[dict],
    white_masks: list[dict],
    w_mm: float,
    h_mm: float,
) -> list[dict]:
    """检测图线是否未断开直接穿过文字核心区域（自动扣除被白底遮罩盖住的底层图线）。"""
    issues = []
    # 预先剔除页面外框与内框边线
    border_segs = []
    for seg in segments:
        p1, p2 = seg["p1"], seg["p2"]
        # 长度极大且贴近页边或装订线，视为图框线
        if seg["length"] > 150.0 and (
            (abs(p1[0] - p2[0]) < 0.3 and (p1[0] < 26.0 or p1[0] > w_mm - 11.0))
            or (abs(p1[1] - p2[1]) < 0.3 and (p1[1] < 11.0 or p1[1] > h_mm - 11.0))
        ):
            continue
        if seg["length"] < 1.8:
            continue
        border_segs.append(seg)

    for sp in spans:
        txt = sp["stripped"]
        if sp["size_pt"] <= 5.8 and len(txt) <= 1:
            # 跳过圆圈修正符内部字母 (M/L/E/P/R)
            continue
        if len(txt) <= 1 and txt in ("(", ")", "—", "-", "Ⅰ", "Ⅱ", "Ⅲ", "A", "B", "C", "D"):
            # 单字符基准字母或圆括号通常紧贴方框/基线，放宽检测
            continue
        x0, y0, x1, y1 = sp["bbox"]
        w, h = x1 - x0, y1 - y0
        if w < 1.2 or h < 1.2:
            continue

        # 竖排文本与横排文本分别向内缩核心框，避免表格线/尺寸基线贴边误报
        is_vert = abs(sp["dir"][1]) > 0.7
        pad_x = max(0.38, (0.28 * w) if is_vert else (0.18 * w))
        pad_y = max(0.38, (0.18 * h) if is_vert else (0.28 * h))
        if w - 2 * pad_x <= 0.45 or h - 2 * pad_y <= 0.45:
            continue
        core = (x0 + pad_x, y0 + pad_y, x1 - pad_x, y1 - pad_y)

        # 查找覆盖当前文字框的白底遮罩（只考虑在文字底层附近的白色矩形）
        covering_masks = [
            m for m in white_masks
            if _rect_intersect(core, m["bbox"]) is not None
            and _rect_area(_rect_intersect(core, m["bbox"])) >= 0.55 * _rect_area(core)
        ]
        max_mask_idx = max((m["draw_idx"] for m in covering_masks), default=-1)

        hit_thick = 0
        hit_thin_cross = 0
        hit_thin_all = 0
        ux_d, uy_d = sp["dir"]
        d_norm = math.hypot(ux_d, uy_d) or 1.0
        ux_d, uy_d = ux_d / d_norm, uy_d / d_norm
        for seg in border_segs:
            sb = seg["bbox"]
            if sb[2] < core[0] or sb[0] > core[2] or sb[3] < core[1] or sb[1] > core[3]:
                continue
            # 若存在白底遮罩且遮罩绘制顺序在该线段之后，则该线段已被白底盖住，不属于压线
            if max_mask_idx > seg["draw_idx"]:
                continue
            if _seg_intersects_rect(seg["p1"], seg["p2"], core):
                if seg["width_mm"] >= 0.36:
                    hit_thick += 1
                else:
                    hit_thin_all += 1
                    sdx = seg["p2"][0] - seg["p1"][0]
                    sdy = seg["p2"][1] - seg["p1"][1]
                    slen = max(1e-6, seg["length"])
                    cos_t = abs((sdx * ux_d + sdy * uy_d) / slen)
                    if cos_t < 0.85:
                        hit_thin_cross += 1

        if hit_thick > 0:
            issues.append(_make_issue(
                "TEXT_LINE_COLLISION",
                "WARN",
                "collision",
                f"粗实线穿过文字核心区（{hit_thick} 处）：'{txt}'",
                bbox_mm=sp["bbox"],
                suggestion="将文字移出轮廓线外，或启用 clear_bg=True 白底遮挡",
            ))
        elif hit_thin_cross >= 1:
            issues.append(_make_issue(
                "TEXT_LINE_COLLISION",
                "WARN",
                "collision",
                f"细实线/界线/引线横穿文字（{hit_thin_cross} 处）：'{txt}'",
                bbox_mm=sp["bbox"],
                suggestion="调整标注位置或延伸尺寸线避开界线与引线",
            ))
        elif hit_thin_all >= 2:
            # 两条及以上平行细线穿过才提示风险
            issues.append(_make_issue(
                "TEXT_LINE_COLLISION",
                "INFO",
                "collision",
                f"多条细线/剖面线穿过文字（{hit_thin_all} 处）：'{txt}'",
                bbox_mm=sp["bbox"],
                suggestion="在剖面线或中心线区域启用 clear_bg=True 或移至空白区",
            ))
    return issues


def _check_roughness_and_text_dir(spans: list[dict], segments: list[dict], w_mm: float, h_mm: float) -> tuple[list[dict], dict]:
    """
    几何识别 60° 粗糙度 V 形符号，核查：
    1. 符号是否倒置或反置（开口朝下/朝右）；
    2. 带延伸横线标注的粗糙度是否漏写 Ra 等参数代号；
    3. 是否仍使用旧版“其余”汉字；
    4. 所有文字是否出现倒置。
    """
    issues = []

    # 1. 全局文字方向倒置检查
    for sp in spans:
        dx, dy = sp["dir"]
        # 合法阅读方向：从左向右 (dx > -0.05) 或竖直向上 (|dx| < 0.15 and dy > 0.5)
        if dx < -0.15 or (abs(dx) < 0.15 and dy < -0.5):
            issues.append(_make_issue(
                "TEXT_INVERTED",
                "ERROR",
                "roughness",
                f"文字方向倒置（不可从下方或右方正立读取）：'{sp['stripped']}'",
                bbox_mm=sp["bbox"],
                suggestion="确保标注旋转角落在 (-90°, 90°] 范围内",
            ))

    # 2. 旧版 GB/T 131-1993 "其余" 检查
    for sp in spans:
        if "其余" in sp["stripped"]:
            issues.append(_make_issue(
                "ROUGHNESS_OLD_STANDARD",
                "WARN",
                "roughness",
                f"检测到已废止的旧版粗糙度注法 '{sp['stripped']}'（含“其余”）",
                bbox_mm=sp["bbox"],
                suggestion="请改用 GB/T 131-2006 标题栏上方集中简化注法 add_general_roughness('6.3')",
            ))

    # 3. 几何识别 60° 粗糙度 V 形符号
    cand_segs = [
        s for s in segments
        if s["kind"] == "solid" and 0.14 <= s["width_mm"] <= 0.42 and 2.2 <= s["length"] <= 14.5
    ]
    shelf_cand_segs = [
        s for s in segments
        if s["kind"] == "solid" and 0.14 <= s["width_mm"] <= 0.42 and 4.0 <= s["length"] <= 48.0
    ]

    def endpoints(seg):
        return (seg["p1"], seg["p2"])

    detected_symbols = []
    used_pairs = set()
    n_c = len(cand_segs)
    for i in range(n_c):
        s1 = cand_segs[i]
        for j in range(i + 1, n_c):
            s2 = cand_segs[j]
            # 查找共享顶点
            shared = None
            other1 = None
            other2 = None
            for a1, b1 in ((s1["p1"], s1["p2"]), (s1["p2"], s1["p1"])):
                for a2, b2 in ((s2["p1"], s2["p2"]), (s2["p2"], s2["p1"])):
                    if _pt_dist(a1, a2) <= 0.35:
                        shared = (0.5 * (a1[0] + a2[0]), 0.5 * (a1[1] + a2[1]))
                        other1, other2 = b1, b2
                        break
                if shared:
                    break
            if not shared:
                continue

            l1 = _pt_dist(shared, other1)
            l2 = _pt_dist(shared, other2)
            if min(l1, l2) < 2.2 or max(l1, l2) > 14.0:
                continue
            ratio = max(l1, l2) / min(l1, l2)
            if not (1.65 <= ratio <= 2.45):
                continue

            v1 = (other1[0] - shared[0], other1[1] - shared[1])
            v2 = (other2[0] - shared[0], other2[1] - shared[1])
            cos_ang = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
            cos_ang = max(-1.0, min(1.0, cos_ang))
            ang = math.degrees(math.acos(cos_ang))
            if not (52.0 <= ang <= 68.0):
                continue

            pair_key = (i, j)
            if pair_key in used_pairs:
                continue
            used_pairs.add(pair_key)

            short_end, long_end = (other1, other2) if l1 < l2 else (other2, other1)
            # 开口方向角（从 V 尖指向两臂中点）
            mid_arm = (0.5 * (short_end[0] + long_end[0]), 0.5 * (short_end[1] + long_end[1]))
            open_vec = (mid_arm[0] - shared[0], mid_arm[1] - shared[1])
            open_ang = math.degrees(math.atan2(open_vec[1], open_vec[0])) % 360.0

            # 查找长臂顶端的水平/竖直延伸横线（允许长工艺说明/双行框导致横线 > 14.5mm）
            shelf_segs = []
            shelf_indices = set()
            for s3 in shelf_cand_segs:
                if s3 is s1 or s3 is s2:
                    continue
                for a3, b3 in ((s3["p1"], s3["p2"]), (s3["p2"], s3["p1"])):
                    if _pt_dist(a3, long_end) <= 0.45 and s3["length"] >= 4.0:
                        shelf_segs.append((a3, b3))
                        for k_c, sc_seg in enumerate(cand_segs):
                            if sc_seg is s3:
                                shelf_indices.add(k_c)
                                break
                        break

            # 检测是否存在去除材料封闭顶盖横线（连接短臂端点与长臂中点），用于区分真实 V 形与“长臂+横线”误配
            has_remove_bar = False
            mid_long = (0.5 * (shared[0] + long_end[0]), 0.5 * (shared[1] + long_end[1]))
            for s3 in cand_segs:
                if s3 is s1 or s3 is s2:
                    continue
                if (_pt_dist(s3["p1"], short_end) <= 0.45 and _pt_dist(s3["p2"], mid_long) <= 0.45) or (
                    _pt_dist(s3["p2"], short_end) <= 0.45 and _pt_dist(s3["p1"], mid_long) <= 0.45
                ):
                    has_remove_bar = True
                    break

            detected_symbols.append({
                "idx_pair": (i, j),
                "apex": shared,
                "short_end": short_end,
                "long_end": long_end,
                "open_ang": open_ang,
                "shelf_segs": shelf_segs,
                "shelf_indices": shelf_indices,
                "has_remove_bar": has_remove_bar,
                "own_segs": {id(s1), id(s2)},
                "bbox": (
                    min(shared[0], short_end[0], long_end[0]),
                    min(shared[1], short_end[1], long_end[1]),
                    max(shared[0], short_end[0], long_end[0]),
                    max(shared[1], short_end[1], long_end[1]),
                ),
            })

    # 过滤被“真实符号的长臂+延伸横线”误配出的伪 60° 符号
    claimed_shelf_indices: set[int] = set()
    for sym in detected_symbols:
        if sym["has_remove_bar"] or sym["shelf_indices"]:
            claimed_shelf_indices.update(sym["shelf_indices"])
    detected_symbols = [
        sym for sym in detected_symbols
        if not (sym["idx_pair"][0] in claimed_shelf_indices or sym["idx_pair"][1] in claimed_shelf_indices)
    ]

    # 预收集所有水平延伸横线，避免将上方邻近粗糙度符号的文字误归属到下方符号
    all_horiz_shelves: list[tuple[int, float, float, float]] = []
    for s_idx, sym in enumerate(detected_symbols):
        if sym["shelf_segs"]:
            sa0, sb0 = sym["shelf_segs"][0]
            if abs(sa0[1] - sb0[1]) <= 0.35:
                all_horiz_shelves.append((s_idx, min(sa0[0], sb0[0]), max(sa0[0], sb0[0]), 0.5 * (sa0[1] + sb0[1])))

    # 对识别出的每个粗糙度符号判定方向、位置规范与是否漏写 Ra
    missing_ra_spans = set()
    above_shelf_spans = set()
    for sym_idx, sym in enumerate(detected_symbols):
        oa = sym["open_ang"]
        is_valid_dir = 55.0 <= oa <= 210.0

        # 收集与延伸横线关联的文本 span（横线下方位置 a/b 与上方位置 c）
        shelf_spans = []
        shelf_below_spans = []
        shelf_above_spans = []
        has_horiz_shelf = False
        shelf_y = None
        if sym["shelf_segs"]:
            sa, sb = sym["shelf_segs"][0]
            has_horiz_shelf = abs(sa[1] - sb[1]) <= 0.35
            has_vert_shelf = abs(sa[0] - sb[0]) <= 0.35
            if has_horiz_shelf:
                shelf_y = 0.5 * (sa[1] + sb[1])
                s_xmin, s_xmax = min(sa[0], sb[0]) - 2.0, max(sa[0], sb[0]) + 2.0
                s_ymin, s_ymax = shelf_y - 7.5, shelf_y + 4.5
                for sp in spans:
                    cx, cy = sp["center"]
                    if s_xmin <= cx <= s_xmax and s_ymin <= cy <= s_ymax:
                        shelf_spans.append(sp)
                        if min(sa[0], sb[0]) - 0.8 <= cx <= max(sa[0], sb[0]) + 0.8:
                            if shelf_y - 7.2 <= cy < shelf_y - 0.15:
                                shelf_below_spans.append(sp)
                            elif shelf_y + 0.25 < cy <= shelf_y + 4.2:
                                shelf_above_spans.append(sp)
            elif has_vert_shelf:
                shelf_x = 0.5 * (sa[0] + sb[0])
                s_xmin, s_xmax = shelf_x - 4.5, shelf_x + 7.5
                s_ymin, s_ymax = min(sa[1], sb[1]) - 1.5, max(sa[1], sb[1]) + 1.5
                for sp in spans:
                    cx, cy = sp["center"]
                    if s_xmin <= cx <= s_xmax and s_ymin <= cy <= s_ymax:
                        shelf_spans.append(sp)
                        if cx >= shelf_x + 0.15:
                            shelf_below_spans.append(sp)
            else:
                s_xmin, s_xmax = min(sa[0], sb[0]) - 4.0, max(sa[0], sb[0]) + 4.0
                s_ymin, s_ymax = min(sa[1], sb[1]) - 5.5, max(sa[1], sb[1]) + 5.5
                for sp in spans:
                    cx, cy = sp["center"]
                    if s_xmin <= cx <= s_xmax and s_ymin <= cy <= s_ymax:
                        shelf_spans.append(sp)

        # GB/T 131-2006 图 10/12 允许底面/右面 V 形尖贴面但经水平折线正立注写参数
        is_upright_folded = False
        if not is_valid_dir and has_horiz_shelf and shelf_spans:
            if all(sp["dir"][0] > -0.15 for sp in shelf_spans):
                is_upright_folded = True

        if not is_valid_dir and not is_upright_folded:
            issues.append(_make_issue(
                "ROUGHNESS_SYMBOL_INVERTED",
                "ERROR",
                "roughness",
                f"表面粗糙度符号倒置/反置（开口方向角 {oa:.0f}°，不可从下方或右方正立读取）",
                bbox_mm=sym["bbox"],
                suggestion="将底面/右侧面粗糙度改用带箭头指引线正立引出（add_roughness(..., leader_pt=...)）",
            ))

        # 检查是否将 Ra/Rz 等参数错写在了水平横线正上方（位置 c 仅用于加工工艺/涂层）
        if has_horiz_shelf and shelf_y is not None:
            for sp in shelf_above_spans:
                txt = sp["stripped"]
                if RA_PARAM_RE.search(txt) and sp["id"] not in above_shelf_spans:
                    cx, cy = sp["center"]
                    owned_by_upper_below = any(
                        idx2 != sym_idx
                        and (xmin2 - 1.0 <= cx <= xmax2 + 1.0)
                        and (sy2 - 7.5 <= cy < sy2 - 0.1)
                        and abs(sy2 - cy) <= abs(cy - shelf_y) + 1.0
                        for idx2, xmin2, xmax2, sy2 in all_horiz_shelves
                    )
                    if not owned_by_upper_below:
                        above_shelf_spans.add(sp["id"])
                        issues.append(_make_issue(
                            "ROUGHNESS_TEXT_ABOVE_SHELF",
                            "ERROR",
                            "roughness",
                            f"表面结构参数 '{txt}' 误注写在水平横线上方（位置 c），按 GB/T 131-2006 应注写在横线正下方（位置 a/b）",
                            bbox_mm=sp["bbox"],
                            suggestion="请将 Ra/Rz 等结构参数注写于横线正下方（位置 a），横线上方（位置 c）仅注写加工工艺/涂层",
                        ))

        # 检查是否漏写 Ra（简化代号单字母如 X/Y/Z 不计入漏写）
        for sp in shelf_spans:
            txt = sp["stripped"]
            if RA_NUM_ONLY_RE.match(txt) and not RA_PARAM_RE.search(txt) and sp["id"] not in missing_ra_spans:
                missing_ra_spans.add(sp["id"])
                issues.append(_make_issue(
                    "ROUGHNESS_MISSING_RA",
                    "ERROR",
                    "roughness",
                    f"表面粗糙度漏写参数代号 'Ra'（仅标注了 '{txt}'）",
                    bbox_mm=sp["bbox"],
                    suggestion=f"按 GB/T 131-2006 必须写为 'Ra {txt}'，不可省略参数代号",
                ))

        # 检查无关图线是否横穿粗糙度 V 臂内部或横切水平延伸横线
        sym_own_ids = set(sym.get("own_segs") or ())
        apex_pt = sym["apex"]
        long_end_pt = sym["long_end"]
        short_end_pt = sym["short_end"]
        mid_long_pt = (0.5 * (apex_pt[0] + long_end_pt[0]), 0.5 * (apex_pt[1] + long_end_pt[1]))
        v_tri_cx = (apex_pt[0] + short_end_pt[0] + long_end_pt[0]) / 3.0
        v_tri_cy = (apex_pt[1] + short_end_pt[1] + long_end_pt[1]) / 3.0
        colliding_seg_hit = False
        check_zones: list[tuple[float, float, float, float]] = [
            (
                v_tri_cx - 1.2,
                v_tri_cy - 1.2,
                v_tri_cx + 1.2,
                v_tri_cy + 1.2,
            )
        ]
        for sa_s, sb_s in sym["shelf_segs"]:
            if abs(sa_s[1] - sb_s[1]) <= 0.35:
                s_y = 0.5 * (sa_s[1] + sb_s[1])
                sx_lo, sx_hi = min(sa_s[0], sb_s[0]), max(sa_s[0], sb_s[0])
                if sx_hi - sx_lo > 2.4:
                    check_zones.append((sx_lo + 0.8, s_y - 1.0, sx_hi - 0.8, s_y + 1.0))

        for seg in segments:
            if id(seg) in sym_own_ids or seg["kind"] != "solid" or seg["length"] < 3.0:
                continue
            # 排除自身去除材料封顶线、自身延长线、自身指引折线及连接长臂的圆圈/延伸线
            if (
                _pt_dist(seg["p1"], apex_pt) <= 0.55
                or _pt_dist(seg["p2"], apex_pt) <= 0.55
                or _pt_dist(seg["p1"], long_end_pt) <= 0.55
                or _pt_dist(seg["p2"], long_end_pt) <= 0.55
                or _pt_dist(seg["p1"], short_end_pt) <= 0.55
                or _pt_dist(seg["p2"], short_end_pt) <= 0.55
                or _pt_dist(seg["p1"], mid_long_pt) <= 0.55
                or _pt_dist(seg["p2"], mid_long_pt) <= 0.55
            ):
                continue
            # 排除以点/线端点落在表面上的底边贴靠轮廓线（仅检测真正穿过符号核心或横切横线的线段）
            for cz in check_zones:
                if _seg_intersects_rect(seg["p1"], seg["p2"], cz):
                    # 若线段恰为与横线共线的同一水平面线，跳过
                    if abs(seg["p1"][1] - seg["p2"][1]) <= 0.25 and abs(0.5 * (seg["p1"][1] + seg["p2"][1]) - 0.5 * (cz[1] + cz[3])) <= 0.35:
                        continue
                    # 若为底面粗实线且仅擦及 V 尖所在水平线下方，跳过
                    if min(seg["p1"][1], seg["p2"][1]) <= apex_pt[1] + 0.15 and max(seg["p1"][1], seg["p2"][1]) <= apex_pt[1] + 0.15:
                        continue
                    colliding_seg_hit = True
                    break
            if colliding_seg_hit:
                break
        if colliding_seg_hit:
            issues.append(_make_issue(
                "ROUGHNESS_LINE_COLLISION",
                "WARN",
                "collision",
                "粗糙度符号或延伸横线被无关图线（尺寸界线/引线）穿越碰撞",
                bbox_mm=sym["bbox"],
                suggestion="改用带箭头指引线引出至空白区标注，或微调粗糙度落点避开界线",
            ))

        # 检查附加评定参数 Rsm / Rmr 是否单独使用（未配高度参数 Ra/Rz 等）
        if shelf_below_spans:
            has_extra = any(RA_EXTRA_PARAM_RE.search(sp["stripped"]) for sp in shelf_below_spans)
            has_height = any(RA_HEIGHT_PARAM_RE.search(sp["stripped"]) for sp in shelf_below_spans)
            if has_extra and not has_height:
                issues.append(_make_issue(
                    "ROUGHNESS_EXTRA_PARAM_ALONE",
                    "WARN",
                    "roughness",
                    "检测到附加评定参数（Rsm/Rmr）单独使用，缺少高度评定参数（Ra/Rz）",
                    bbox_mm=sym["bbox"],
                    suggestion="附加参数 Rsm/Rmr(c) 不能单独使用，须与 Ra 或 Rz 等高度参数联合标注",
                ))

    # 4. 检测标题栏上方“去除材料总粗糙度空框 ▽ (√)”漏写参数值
    for sym in detected_symbols:
        ax, ay = sym["apex"]
        long_len = _pt_dist(sym["apex"], sym["long_end"])
        if not (ax >= w_mm - 135.0 and ay <= 120.0 and sym["has_remove_bar"] and long_len >= 7.8):
            continue
        has_right_paren = any(
            sp["stripped"] in ("(", ")", "()")
            and ax + 2.0 <= sp["center"][0] <= ax + 30.0
            and ay - 3.0 <= sp["center"][1] <= ay + 12.0
            for sp in spans
        )
        has_ra_or_eq = any(
            (RA_PARAM_RE.search(sp["stripped"]) or "=" in sp["stripped"])
            and ax - 3.0 <= sp["center"][0] <= ax + 45.0
            and ay - 3.0 <= sp["center"][1] <= ay + 18.0
            for sp in spans
        )
        if has_right_paren and not has_ra_or_eq:
            issues.append(_make_issue(
                "GENERAL_ROUGHNESS_EMPTY",
                "WARN",
                "roughness",
                "标题栏上方集中表面结构符号（去除材料）漏写参数代号与数值（空写 '▽ (√)'）",
                bbox_mm=sym["bbox"],
                suggestion="按 GB/T 131-2006 去除材料总符号必须写明参数（如 '▽Ra 12.5 (√)'）；若铸件其余不加工应改用不去除材料圆圈符号 '◯√ (√)'",
            ))

    stats = {
        "roughness_symbols_detected": len(detected_symbols),
    }
    return issues, stats


def _check_gb_syntax_and_standards(spans: list[dict]) -> list[dict]:
    """核查尺寸语法重复前缀、单边带符号零偏差、上/下偏差顺序颠倒、过时国标代号及 30° 尺寸禁区。"""
    issues = []
    num_re = re.compile(r"^[+-]?\d+(?:\.\d+)?$")

    for sp in spans:
        txt = sp["stripped"]
        # 1~2.5 共享国标语法与标准代号检查
        issues.extend(_check_shared_text_syntax(txt, sp["bbox"]))

        # 3. GB/T 4458.4 图 12 左上方 30° 尺寸注写禁区检查：线性尺寸方向角 (-90°, -60°]
        if re.match(r"^\d+(?:\.\d+)?$", txt):
            dx, dy = sp["dir"]
            ang = math.degrees(math.atan2(dy, dx))
            if (-89.5 <= ang <= -60.0) or (90.5 <= ang <= 120.0):
                issues.append(_make_issue(
                    "DIM_30DEG_FORBIDDEN_ZONE",
                    "INFO",
                    "standard",
                    f"倾斜线性尺寸数字落入 GB/T 4458.4 左上方 30° 禁区（角度 {ang:.1f}°）：'{txt}'",
                    bbox_mm=sp["bbox"],
                    suggestion="建议改用水平引出横线注写尺寸数字，避免落入 30° 禁区",
                ))
        elif re.match(r"^(?:S?[Φφ]|S?R)\d+(?:\.\d+)?$", txt):
            dx, dy = sp["dir"]
            ang = abs(math.degrees(math.atan2(dy, dx)))
            if 5.0 < ang < 85.0:
                issues.append(_make_issue(
                    "DIM_RADIAL_NOT_HORIZONTAL",
                    "INFO",
                    "standard",
                    f"直径/半径标注数字未按水平正立注写（倾斜 {ang:.1f}°）：'{txt}'",
                    bbox_mm=sp["bbox"],
                    suggestion="Φ/R 标注应引出水平折线后水平正立注写（或垂直旋转 90° 用于轴侧径向尺寸）",
                ))

    # 4. 上下偏差数值顺序颠倒检查（同一尺寸内至少一方必须带 +/- 符号，且间距紧凑 <= 4.6mm，避免误判表格相邻行质量小数）
    tol_spans = [
        sp for sp in spans
        if sp["size_pt"] <= 7.8 and num_re.match(sp["stripped"])
    ]
    used_pairs = set()
    for i in range(len(tol_spans)):
        a = tol_spans[i]
        for j in range(i + 1, len(tol_spans)):
            b = tol_spans[j]
            if (i, j) in used_pairs:
                continue
            if not any(s["stripped"].startswith(("+", "-")) for s in (a, b)):
                continue
            # 同一读取方向
            if abs(a["dir"][0] - b["dir"][0]) > 0.2 or abs(a["dir"][1] - b["dir"][1]) > 0.2:
                continue
            is_vert = abs(a["dir"][1]) > 0.7
            if not is_vert:
                dx_c = abs(a["center"][0] - b["center"][0])
                dy_c = a["center"][1] - b["center"][1]
                if dx_c > 4.2 or not (0.8 <= abs(dy_c) <= 4.6):
                    continue
                upper_sp, lower_sp = (a, b) if dy_c > 0 else (b, a)
            else:
                # 竖排 rot=90° 时，“上方”偏差中心 X 更小
                dy_c = abs(a["center"][1] - b["center"][1])
                dx_c = a["center"][0] - b["center"][0]
                if dy_c > 4.2 or not (0.8 <= abs(dx_c) <= 4.6):
                    continue
                upper_sp, lower_sp = (a, b) if dx_c < 0 else (b, a)
            try:
                v_up = float(upper_sp["stripped"])
                v_lo = float(lower_sp["stripped"])
            except ValueError:
                continue
            if v_up < v_lo - 1e-6:
                used_pairs.add((i, j))
                issues.append(_make_issue(
                    "TOLERANCE_ORDER_ERROR",
                    "ERROR",
                    "standard",
                    f"极限偏差上下颠倒（上偏差 {upper_sp['stripped']} < 下偏差 {lower_sp['stripped']}）",
                    bbox_mm=upper_sp["bbox"],
                    suggestion="按国标规范，上偏差必须大于下偏差",
                ))

            # 5. 配对上下偏差与左侧紧邻 ISO 公差带主尺寸核对（GB/T 1800.2-2020）
            mid_x = 0.5 * (upper_sp["center"][0] + lower_sp["center"][0])
            mid_y = 0.5 * (upper_sp["center"][1] + lower_sp["center"][1])
            dx_dir, dy_dir = upper_sp["dir"]
            nx_dir, ny_dir = -dy_dir, dx_dir
            best_host = None
            best_dist = 1e9
            for sp in spans:
                if sp["size_pt"] <= 7.0 or sp["id"] in (upper_sp["id"], lower_sp["id"]):
                    continue
                if abs(sp["dir"][0] - dx_dir) > 0.25 or abs(sp["dir"][1] - dy_dir) > 0.25:
                    continue
                htxt = sp["stripped"]
                if re.search(r"(?<![A-Za-z0-9])M\d+", htxt) or _INLINE_ISO_TOL_RE.search(htxt):
                    continue
                m_iso = re.search(r"(?<![A-Za-z-])(\d+(?:\.\d+)?)\s*(JS\d{1,2}|js\d{1,2}|[Hhfgkmn]\d{1,2})(?![A-Za-z0-9])", htxt)
                if not m_iso:
                    continue
                vx, vy = mid_x - sp["center"][0], mid_y - sp["center"][1]
                along = vx * dx_dir + vy * dy_dir
                perp = abs(vx * nx_dir + vy * ny_dir)
                if 1.0 <= along <= 26.0 and perp <= 4.5 and along < best_dist:
                    best_dist = along
                    best_host = (sp, float(m_iso.group(1)), m_iso.group(2))
            if best_host is not None:
                host_sp, d_val, zone = best_host
                exp = _lookup_iso_tol_safe(zone, d_val)
                if exp is not None and (
                    abs(v_up - float(exp["upper_mm"])) > 0.0015
                    or abs(v_lo - float(exp["lower_mm"])) > 0.0015
                ):
                    issues.append(_make_issue(
                        "ISO_TOL_VALUE_MISMATCH",
                        "WARN",
                        "standard",
                        f"公差带极限偏差与 GB/T 1800.2-2020 不符：'{host_sp['stripped']}' 实标 ({upper_sp['stripped']}/{lower_sp['stripped']})，{d_val:g}{zone} 应为 ({exp['upper_str']}/{exp['lower_str']})",
                        bbox_mm=host_sp["bbox"],
                        suggestion=f"按 GB/T 1800.2-2020 前不含后含分段查表修正为 ({exp['upper_str']}/{exp['lower_str']})",
                    ))
    return issues


def _check_linetypes_and_hatch(
    segments: list[dict],
    draw_colors_bad: list,
    w_mm: float,
    h_mm: float,
) -> tuple[list[dict], dict]:
    issues = []

    thick_w = [s["width_mm"] for s in segments if s["kind"] == "solid" and s["width_mm"] >= 0.36 and s["length"] >= 2.0]
    thin_w = [s["width_mm"] for s in segments if s["kind"] == "solid" and 0.14 <= s["width_mm"] < 0.36 and s["length"] >= 2.0]
    hidden_segs = [s for s in segments if s["kind"] == "hidden"]
    center_segs = [s for s in segments if s["kind"] == "center"]

    if not center_segs:
        issues.append(_make_issue(
            "MISSING_CENTERLINE",
            "WARN",
            "linetype",
            "未检测到细点画中心线（centerline）",
            suggestion="对称结构、孔轴及圆特征应绘制超出轮廓 2~5mm 的细点画中心线",
        ))

    if thick_w and thin_w:
        med_thick = sorted(thick_w)[len(thick_w) // 2]
        med_thin = sorted(thin_w)[len(thin_w) // 2]
        ratio = med_thick / max(1e-6, med_thin)
        if ratio < 1.45:
            issues.append(_make_issue(
                "LINETYPE_RATIO",
                "WARN",
                "linetype",
                f"粗实线({med_thick:.2f}mm)与细实线({med_thin:.2f}mm)线宽比仅为 {ratio:.2f}（国标建议 ≥ 2:1）",
                suggestion="检查粗实线是否设为 0.45~0.50mm，细实线设为 0.20~0.25mm",
            ))
    else:
        med_thick = sorted(thick_w)[len(thick_w) // 2] if thick_w else 0.0
        med_thin = sorted(thin_w)[len(thin_w) // 2] if thin_w else 0.0

    if draw_colors_bad:
        # 仅保留真正非黑白灰的彩色图线告警（汇总一条，避免刷屏）
        _, col0, rect0 = draw_colors_bad[0]
        bb = None
        if rect0 is not None:
            rx0, ry0, rx1, ry1 = [float(v) * PT_TO_MM for v in rect0]
            bb = (rx0, h_mm - ry1, rx1, h_mm - ry0)
        issues.append(_make_issue(
            "NON_MONOCHROME_LINE",
            "WARN",
            "linetype",
            f"检测到 {len(draw_colors_bad)} 条非黑白图线（工程图图线应统一为纯黑）",
            bbox_mm=bb,
            suggestion="将彩色中心线/尺寸线统一改为纯黑色绘制",
        ))

    # 剖面线识别与倾角/筋板风险检查
    diag_thin = []
    for s in segments:
        if s["kind"] == "solid" and 0.14 <= s["width_mm"] <= 0.30 and 2.2 <= s["length"] <= 120.0:
            dx = s["p2"][0] - s["p1"][0]
            dy = s["p2"][1] - s["p1"][1]
            ang = math.degrees(math.atan2(dy, dx)) % 180.0
            # 排除水平/竖直线段及非常短线段（<2.2mm 的波浪截断线微段不计入剖面线）
            if 10.0 <= ang <= 80.0 or 100.0 <= ang <= 170.0:
                diag_thin.append((s, ang))

    # 按角度桶（5°容差）与垂直距离聚类成平行剖面线群
    hatch_clusters = []
    visited = [False] * len(diag_thin)
    for i in range(len(diag_thin)):
        if visited[i]:
            continue
        s0, a0 = diag_thin[i]
        rad0 = math.radians(a0)
        ux0, uy0 = math.cos(rad0), math.sin(rad0)
        nx0, ny0 = -uy0, ux0
        group = [(s0, a0)]
        visited[i] = True
        for j in range(i + 1, len(diag_thin)):
            if visited[j]:
                continue
            sj, aj = diag_thin[j]
            if abs(aj - a0) > 3.5:
                continue
            mid_i = (0.5 * (s0["p1"][0] + s0["p2"][0]), 0.5 * (s0["p1"][1] + s0["p2"][1]))
            mid_j = (0.5 * (sj["p1"][0] + sj["p2"][0]), 0.5 * (sj["p1"][1] + sj["p2"][1]))
            # 两线段中心距不大且呈近似平行排布
            if _pt_dist(mid_i, mid_j) <= 45.0:
                proj_along = abs((mid_j[0] - mid_i[0]) * ux0 + (mid_j[1] - mid_i[1]) * uy0)
                proj_perp = abs((mid_j[0] - mid_i[0]) * nx0 + (mid_j[1] - mid_i[1]) * ny0)
                if proj_perp >= 0.4 and proj_along <= max(s0["length"], sj["length"]) + 18.0:
                    group.append((sj, aj))
                    visited[j] = True
        if len(group) >= 5:
            xs = [p[0] for seg, _ in group for p in (seg["p1"], seg["p2"])]
            ys = [p[1] for seg, _ in group for p in (seg["p1"], seg["p2"])]
            bw = max(xs) - min(xs)
            bh = max(ys) - min(ys)
            avg_ang = sum(a for _, a in group) / len(group)
            hatch_clusters.append({
                "count": len(group),
                "angle": avg_ang,
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
                "aspect": max(bw, bh) / max(0.5, min(bw, bh)),
                "min_side": min(bw, bh),
            })

    for hc in hatch_clusters:
        ang = hc["angle"]
        std_angles = (30.0, 45.0, 60.0, 120.0, 135.0, 150.0)
        if min(abs(ang - sa) for sa in std_angles) > 4.0:
            issues.append(_make_issue(
                "HATCH_ANGLE",
                "WARN",
                "hatch",
                f"剖面线群（{hc['count']} 条）倾角 {ang:.1f}° 偏离国标 45°（或 30°/60°）",
                bbox_mm=hc["bbox"],
                suggestion="GB/T 4457.5 规定金属剖面线应优先使用 45° 或 135°",
            ))

    if len(hidden_segs) >= 18 and hatch_clusters:
        issues.append(_make_issue(
            "DENSE_HIDDEN_LINES",
            "INFO",
            "linetype",
            f"检测到 {len(hidden_segs)} 段虚线与剖面共存，请复核剖视图中是否按国标省略了不必要的遮挡虚线",
            suggestion="已用剖视表达清楚的内部结构，在剖视图中应省略多余虚线",
        ))

    stats = {
        "thick_lines": len(thick_w),
        "thin_lines": len(thin_w),
        "hidden_lines": len(hidden_segs),
        "center_lines": len(center_segs),
        "median_thick_mm": round(med_thick, 3),
        "median_thin_mm": round(med_thin, 3),
        "hatch_groups": len(hatch_clusters),
    }
    return issues, stats


def _seg_touch_or_close(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
    tol: float = 0.85,
) -> bool:
    """判断两条线段是否端点邻接、T 型搭接或交叉。"""
    if _segments_cross(a1, a2, b1, b2):
        return True
    if (
        _point_to_seg_dist(a1, b1, b2) <= tol
        or _point_to_seg_dist(a2, b1, b2) <= tol
        or _point_to_seg_dist(b1, a1, a2) <= tol
        or _point_to_seg_dist(b2, a1, a2) <= tol
    ):
        return True
    return False


def _check_section_island_connectivity(
    segments: list[dict],
    spans: list[dict],
    inner_rect: tuple[float, float, float, float] | None,
    w_mm: float,
    h_mm: float,
) -> list[dict]:
    """
    检测全剖/旋转剖视图中同一零件被通孔或内腔割断、因漏画孔口端面可见粗实线导致的孤立悬空剖面岛（GB/T 4458.1）。
    直接对作图区内的实体粗实线做连通分量分解，再统计各连通分量内部的剖面线，避免小剖面块被距离聚类合并。
    """
    # 装配图（存在独立“明细栏”标题，或同时存在独立表头“序号”与“名称”）通常存在多件相邻剖面，不按单一零件连通判错
    stripped_set = {sp.get("stripped", "").strip() for sp in spans}
    if "明细栏" in stripped_set or ("序号" in stripped_set and "名称" in stripped_set):
        return []

    ir = inner_rect or (10.0, 5.0, w_mm - 5.0, h_mm - 5.0)
    tb_x0 = ir[2] - 186.0
    tb_y1 = ir[1] + 62.0

    # 1. 收集作图区内的实体粗实线（过滤内图框边线与右下标题栏网格线）
    thick_segs: list[dict] = []
    for s in segments:
        if s["kind"] != "solid" or s["width_mm"] < 0.35 or s["length"] < 0.8:
            continue
        p1, p2 = s["p1"], s["p2"]
        mx, my = 0.5 * (p1[0] + p2[0]), 0.5 * (p1[1] + p2[1])
        if (
            (abs(p1[0] - p2[0]) < 0.35 and (abs(mx - ir[0]) < 1.0 or abs(mx - ir[2]) < 1.0) and s["length"] > (ir[3] - ir[1]) * 0.5)
            or (abs(p1[1] - p2[1]) < 0.35 and (abs(my - ir[1]) < 1.0 or abs(my - ir[3]) < 1.0) and s["length"] > (ir[2] - ir[0]) * 0.5)
        ):
            continue
        if mx >= tb_x0 and my <= tb_y1:
            continue
        thick_segs.append(s)

    if len(thick_segs) < 4:
        return []

    # 2. 对实体粗实线做 BFS 连通分量分解
    n_seg = len(thick_segs)
    comp_id = [-1] * n_seg
    comps: list[list[dict]] = []
    for start in range(n_seg):
        if comp_id[start] != -1:
            continue
        cid = len(comps)
        queue = [start]
        comp_id[start] = cid
        members: list[dict] = []
        head = 0
        while head < len(queue):
            u = queue[head]
            head += 1
            su = thick_segs[u]
            members.append(su)
            ub = su["bbox"]
            for v in range(n_seg):
                if comp_id[v] != -1:
                    continue
                sv = thick_segs[v]
                vb = sv["bbox"]
                if ub[2] + 1.0 < vb[0] or vb[2] + 1.0 < ub[0] or ub[3] + 1.0 < vb[1] or vb[3] + 1.0 < ub[1]:
                    continue
                if _seg_touch_or_close(su["p1"], su["p2"], sv["p1"], sv["p2"], tol=0.85):
                    comp_id[v] = cid
                    queue.append(v)
        comps.append(members)

    if len(comps) < 2:
        return []

    # 3. 收集细斜剖面线（>=1.2mm 细实线，倾角 15°~75° 或 105°~165°）
    hatch_segs: list[tuple[dict, float]] = []
    for s in segments:
        if s["kind"] == "solid" and 0.14 <= s["width_mm"] <= 0.30 and 1.2 <= s["length"] <= 120.0:
            dx = s["p2"][0] - s["p1"][0]
            dy = s["p2"][1] - s["p1"][1]
            ang = math.degrees(math.atan2(dy, dx)) % 180.0
            if 15.0 <= ang <= 75.0 or 105.0 <= ang <= 165.0:
                hatch_segs.append((s, ang))

    if len(hatch_segs) < 4:
        return []

    # 4. 计算每个粗实线连通分量的包围盒与内部剖面线主倾角
    hatched_comps: list[dict] = []
    for members in comps:
        xs = [p[0] for m in members for p in (m["p1"], m["p2"])]
        ys = [p[1] for m in members for p in (m["p1"], m["p2"])]
        bx0, by0, bx1, by1 = min(xs), min(ys), max(xs), max(ys)
        bw, bh = bx1 - bx0, by1 - by0
        if bw < 2.0 or bh < 2.0 or len(members) < 3:
            continue
        inner_angs: list[float] = []
        for hs, ang in hatch_segs:
            mx = 0.5 * (hs["p1"][0] + hs["p2"][0])
            my = 0.5 * (hs["p1"][1] + hs["p2"][1])
            if (bx0 - 0.3) <= mx <= (bx1 + 0.3) and (by0 - 0.3) <= my <= (by1 + 0.3):
                # 确认端点也基本落在该连通分量包围盒内，排除外部尺寸引线
                if (
                    (bx0 - 0.8) <= hs["p1"][0] <= (bx1 + 0.8)
                    and (bx0 - 0.8) <= hs["p2"][0] <= (bx1 + 0.8)
                    and (by0 - 0.8) <= hs["p1"][1] <= (by1 + 0.8)
                    and (by0 - 0.8) <= hs["p2"][1] <= (by1 + 0.8)
                ):
                    inner_angs.append(ang)
        if len(inner_angs) >= 2:
            # 过滤角度发散的普通轮廓斜线，要求至少 2 条近似平行的剖面线
            ang_ref = sorted(inner_angs)[len(inner_angs) // 2]
            aligned = [a for a in inner_angs if abs(a - ang_ref) <= 4.0]
            if len(aligned) >= 2:
                hatched_comps.append({
                    "bbox": (bx0, by0, bx1, by1),
                    "w": bw,
                    "h": bh,
                    "area": bw * bh,
                    "angle": sum(aligned) / len(aligned),
                    "hatch_count": len(aligned),
                })

    if len(hatched_comps) < 2:
        return []

    center_segs = [s for s in segments if s["kind"] == "center" and s["length"] >= 6.0]
    issues: list[dict] = []
    flagged: set[int] = set()

    for i in range(len(hatched_comps)):
        for j in range(i + 1, len(hatched_comps)):
            hi, hj = hatched_comps[i], hatched_comps[j]
            if abs(hi["angle"] - hj["angle"]) > 6.0:
                continue

            ix0, iy0, ix1, iy1 = hi["bbox"]
            jx0, jy0, jx1, jy1 = hj["bbox"]
            wi, hi_h = hi["w"], hi["h"]
            wj, hj_h = hj["w"], hj["h"]

            if max(wi, hi_h) < 3.5 and max(wj, hj_h) < 3.5:
                continue

            ov_x = min(ix1, jx1) - max(ix0, jx0)
            ov_y = min(iy1, jy1) - max(iy0, jy0)
            gap_y = max(iy0, jy0) - min(iy1, jy1)
            gap_x = max(ix0, jx0) - min(ix1, jx1)

            same_axial_band = (ov_x / max(1e-3, min(wi, wj)) >= 0.70) and (1.2 <= gap_y <= 15.0)
            same_radial_band = (ov_y / max(1e-3, min(hi_h, hj_h)) >= 0.70) and (1.2 <= gap_x <= 15.0)
            if not (same_axial_band or same_radial_band):
                continue

            # 排除跨主对称中心线镜像对称的中心通孔上下/左右两半剖面
            if same_axial_band:
                mid_gap = 0.5 * (max(iy0, jy0) + min(iy1, jy1))
                ov_lo, ov_hi = max(ix0, jx0), min(ix1, jx1)
                has_symmetry_cl = any(
                    abs(cs["p1"][1] - cs["p2"][1]) < 0.35
                    and abs(0.5 * (cs["p1"][1] + cs["p2"][1]) - mid_gap) <= 2.2
                    and min(cs["p1"][0], cs["p2"][0]) <= ov_lo + 1.0
                    and max(cs["p1"][0], cs["p2"][0]) >= ov_hi - 1.0
                    and cs["length"] >= max(wi, wj) + 2.0
                    for cs in center_segs
                )
                sym_height = 0.75 <= (hi_h / max(1e-3, hj_h)) <= 1.33
            else:
                mid_gap = 0.5 * (max(ix0, jx0) + min(ix1, jx1))
                ov_lo, ov_hi = max(iy0, jy0), min(iy1, jy1)
                has_symmetry_cl = any(
                    abs(cs["p1"][0] - cs["p2"][0]) < 0.35
                    and abs(0.5 * (cs["p1"][0] + cs["p2"][0]) - mid_gap) <= 2.2
                    and min(cs["p1"][1], cs["p2"][1]) <= ov_lo + 1.0
                    and max(cs["p1"][1], cs["p2"][1]) >= ov_hi - 1.0
                    and cs["length"] >= max(hi_h, hj_h) + 2.0
                    for cs in center_segs
                )
                sym_height = 0.75 <= (wi / max(1e-3, wj)) <= 1.33

            if has_symmetry_cl and sym_height:
                continue

            small_idx = i if hi["area"] <= hj["area"] else j
            if small_idx in flagged:
                continue
            flagged.add(small_idx)
            sb = hatched_comps[small_idx]["bbox"]
            issues.append(_make_issue(
                "SECTION_ISOLATED_HATCH_ISLAND",
                "ERROR",
                "standard",
                "剖视图存在孤立悬空剖面块，未在孔口或内腔端面用可见粗实线与主体连通",
                bbox_mm=sb,
                suggestion="全剖/旋转剖切过偏心通孔或内腔时，必须在孔口两侧端面补画后方实体的可见粗实线连接剖面块与主体（或直接调用 step_read_part.project_section_hlr 生成真实剖视轮廓）",
            ))

    return issues


def _check_border_and_fonts(
    page: pymupdf.Page,
    spans: list[dict],
    segments: list[dict],
    inner_rect: tuple[float, float, float, float],
    w_mm: float,
    h_mm: float,
) -> list[dict]:
    issues = []
    ix0, iy0, ix1, iy1 = inner_rect
    tol = 0.6

    # 1. 文字越出内图框检查
    for sp in spans:
        x0, y0, x1, y1 = sp["bbox"]
        if x0 < ix0 - tol or y0 < iy0 - tol or x1 > ix1 + tol or y1 > iy1 + tol:
            issues.append(_make_issue(
                "OUT_OF_BORDER",
                "ERROR",
                "layout",
                f"文字越出内图框边界：'{sp['stripped']}'",
                bbox_mm=sp["bbox"],
                suggestion="将标注或标题向内缩至图框线内侧（左侧留25mm装订边，其余三边留10mm）",
            ))

    # 2. 乱码/缺失字形检查（字面占位符 + simfang.ttf cmap 实测缺字）
    cmap_codes = _get_gb_font_cmap()
    for sp in spans:
        txt = sp["stripped"]
        if "\ufffd" in sp["text"] or re.search(r"□(?!\s*\d)", sp["text"]):
            issues.append(_make_issue(
                "GARBLED_TEXT",
                "ERROR",
                "font",
                f"检测到疑拟乱码或缺字占位符：'{txt}'",
                bbox_mm=sp["bbox"],
                suggestion="确认使用仿宋字体并启用 unicode_minus=False 与 pdf.fonttype=42",
            ))
            continue
        if cmap_codes:
            missing_chars = [ch for ch in txt if ord(ch) >= 32 and ord(ch) not in cmap_codes]
            if missing_chars:
                uniq_miss = "".join(dict.fromkeys(missing_chars))
                issues.append(_make_issue(
                    "FONT_GLYPH_MISSING",
                    "ERROR",
                    "font",
                    f"仿宋字体缺失字符字形 '{uniq_miss}'（位于 '{txt}'），将渲染为空白或方框",
                    bbox_mm=sp["bbox"],
                    suggestion="对 ⌴/⌵/↓/⌢ 请改用 add_hole_callout / add_leader_note / add_taper_callout 矢量混排符号",
                ))

    # 3. 仿宋字体内嵌检查
    has_cjk = any(any("\u4e00" <= ch <= "\u9fff" for ch in sp["text"]) for sp in spans)
    if has_cjk:
        fonts = [str(f[3]).lower() for f in page.get_fonts(full=True)]
        if not any(k in fn for fn in fonts for k in ("fang", "simfang", "stfang", "fandolfang", "仿宋")):
            issues.append(_make_issue(
                "FONT_NON_GB",
                "WARN",
                "font",
                "图面含中文但未检测到仿宋（SimFang）字体内嵌",
                suggestion="国标工程图文字应优先使用仿宋字体（Windows: simfang.ttf；Linux/macOS 可安装开源 FandolFang 或通过环境变量 GB_DRAWING_FONT 指定字体路径）",
            ))

    # 4. 非外框/非对中符号矢量线段越界检查
    cx_sheet = 0.5 * (ix0 + ix1)
    cy_sheet = 0.5 * (iy0 + iy1)
    oob_boxes = []
    for seg in segments:
        x0, y0, x1, y1 = seg["bbox"]
        # 跳过外图框（贴近页边 x=0/w_mm 或 y=0/h_mm）
        if (abs(x0) <= 0.6 and abs(x1) <= 0.6) or (abs(x0 - w_mm) <= 0.6 and abs(x1 - w_mm) <= 0.6):
            continue
        if (abs(y0) <= 0.6 and abs(y1) <= 0.6) or (abs(y0 - h_mm) <= 0.6 and abs(y1 - h_mm) <= 0.6):
            continue
        if x0 <= 0.6 and y0 <= 0.6 and x1 >= w_mm - 0.6:
            continue
        # 跳过标准对中符号（从外图框起画至伸入内图框约 5mm，最大长度 <= 35mm）
        if seg["length"] <= 35.0 and (
            abs(0.5 * (x0 + x1) - cx_sheet) < 1.5 or abs(0.5 * (y0 + y1) - cy_sheet) < 1.5
        ):
            continue
        if x0 < ix0 - 1.2 or y0 < iy0 - 1.2 or x1 > ix1 + 1.2 or y1 > iy1 + 1.2:
            oob_boxes.append(seg["bbox"])

    if oob_boxes:
        ux0 = min(b[0] for b in oob_boxes)
        uy0 = min(b[1] for b in oob_boxes)
        ux1 = max(b[2] for b in oob_boxes)
        uy1 = max(b[3] for b in oob_boxes)
        issues.append(_make_issue(
            "GEOM_OUT_OF_BORDER",
            "WARN",
            "layout",
            f"检测到 {len(oob_boxes)} 条图元线段越出内图框边界",
            bbox_mm=(ux0, uy0, ux1, uy1),
            suggestion="检查视图偏移量或延长线是否超出内图框",
        ))

    return issues


def _check_projection_symbol(
    page: pymupdf.Page,
    segments: list[dict],
    inner_rect: tuple[float, float, float, float],
    w_mm: float,
    h_mm: float,
) -> list[dict]:
    """标题栏第一角投影符号几何检查：左小右大圆台 + 右侧同心圆。"""
    if page is None:
        return []
    ix0, iy0, ix1, iy1 = inner_rect
    tb_x0 = ix1 - 186.0
    tb_y1 = iy0 + 62.0

    verts = []
    for seg in segments:
        if seg.get("kind") != "solid" or float(seg.get("width_mm", 0.0)) < 0.12:
            continue
        x0, y0, x1, y1 = seg["bbox"]
        cx = 0.5 * (x0 + x1)
        cy = 0.5 * (y0 + y1)
        if cx < tb_x0 - 1.0 or cy > tb_y1 + 1.0:
            continue
        if abs(x0 - x1) <= 0.5 and float(seg["length"]) >= 1.2:
            verts.append({
                "x": cx, "y0": min(y0, y1), "y1": max(y0, y1),
                "len": float(seg["length"]), "bbox": seg["bbox"],
            })

    trapezoid = None
    for i in range(len(verts)):
        for j in range(i + 1, len(verts)):
            a, b = verts[i], verts[j]
            if a["x"] > b["x"]:
                a, b = b, a
            dx = b["x"] - a["x"]
            if not (2.0 <= dx <= 20.0):
                continue
            cya = 0.5 * (a["y0"] + a["y1"])
            cyb = 0.5 * (b["y0"] + b["y1"])
            if abs(cya - cyb) > 1.2:
                continue
            if min(a["len"], b["len"]) < 1.4:
                continue
            if max(a["len"], b["len"]) / min(a["len"], b["len"]) < 1.15:
                continue
            # 核查上下两条斜边/横边把两个竖边端点连接成梯形
            connectors = 0
            for seg in segments:
                if seg.get("kind") != "solid":
                    continue
                p1, p2 = seg["p1"], seg["p2"]
                if abs(p1[0] - p2[0]) <= 0.5:
                    continue
                near_a = any(_pt_dist(p, (a["x"], y)) <= 1.2 for p in (p1, p2) for y in (a["y0"], a["y1"]))
                near_b = any(_pt_dist(p, (b["x"], y)) <= 1.2 for p in (p1, p2) for y in (b["y0"], b["y1"]))
                if near_a and near_b:
                    connectors += 1
            if connectors < 2:
                continue
            trapezoid = (a, b)
            break
        if trapezoid:
            break
    if not trapezoid:
        return []

    circles = []
    for d in page.get_drawings():
        rect = d.get("rect")
        if rect is None:
            continue
        x0, x1 = float(rect[0]) * PT_TO_MM, float(rect[2]) * PT_TO_MM
        y0 = h_mm - float(rect[3]) * PT_TO_MM
        y1 = h_mm - float(rect[1]) * PT_TO_MM
        cw, ch = x1 - x0, y1 - y0
        if cw < 1.2 or ch < 1.2 or cw > 20.0 or ch > 20.0:
            continue
        if abs(cw - ch) / max(cw, ch) > 0.28:
            continue
        items = d.get("items", [])
        has_curve = any(it and it[0] == "c" for it in items)
        if not has_curve and len(items) < 4:
            continue
        circles.append({
            "cx": 0.5 * (x0 + x1), "cy": 0.5 * (y0 + y1),
            "r": 0.5 * (cw + ch) * 0.5, "bbox": (x0, y0, x1, y1),
        })

    pair = None
    for i in range(len(circles)):
        for j in range(i + 1, len(circles)):
            c1, c2 = circles[i], circles[j]
            if _pt_dist((c1["cx"], c1["cy"]), (c2["cx"], c2["cy"])) <= 1.2:
                if abs(c1["r"] - c2["r"]) >= 0.3:
                    pair = (c1, c2) if c1["r"] >= c2["r"] else (c2, c1)
                    break
        if pair:
            break
    if not pair:
        return []

    a, b = trapezoid
    outer, inner = pair
    # 第一角：左竖边短、右竖边长（左小右大圆台），同心圆位于右侧
    left_short = a["len"] < b["len"] - 0.2
    circles_right = outer["cx"] > b["x"] + 0.2
    if left_short and circles_right:
        return []
    xs = [a["x"], b["x"], outer["bbox"][0], outer["bbox"][2]]
    ys = [a["y0"], a["y1"], b["y0"], b["y1"], outer["bbox"][1], outer["bbox"][3]]
    return [_make_issue(
        "PROJECTION_SYMBOL_ERROR",
        "ERROR",
        "standard",
        "标题栏投影符号方向不符合 GB/T 第一角投影（应为左小右大圆台 + 右侧同心圆）",
        bbox_mm=(min(xs), min(ys), max(xs), max(ys)),
        suggestion="按 GB/T 14689-2008 / GB/T 17451 改为第一角投影：左侧小端朝左右侧大端朝右，同心圆放在圆台右侧",
    )]


def _segments_cross(a1: tuple[float, float], a2: tuple[float, float], b1: tuple[float, float], b2: tuple[float, float]) -> tuple[float, float] | None:
    """判断两条线段是否在严格内部交叉（排除共享端点），交叉则返回交点坐标。"""
    x1, y1 = a1
    x2, y2 = a2
    x3, y3 = b1
    x4, y4 = b2
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-8:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
    u = ((x1 - x3) * (y1 - y2) - (y1 - y3) * (x1 - x2)) / denom
    if 0.04 < t < 0.96 and 0.04 < u < 0.96:
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
    return None


def _classify_gdt_symbol_cell(
    rb: tuple[float, float, float, float],
    orientation: str,
    segments: list[dict],
) -> tuple[str, str]:
    """
    依据 GD&T 框格首格内矢量几何特征确定性识别 14 种形位公差符号及大类：
    返回 (symbol_name, category)，其中 category ∈ {"form", "profile", "orientation", "position", "runout", "unknown"}。
    """
    if orientation == "v":
        col_w = rb[2] - rb[0]
        cx0, cy0, cx1, cy1 = rb[0] + 0.15, rb[1] + 0.15, rb[2] - 0.15, rb[1] + col_w - 0.15
    else:
        row_h = rb[3] - rb[1]
        cx0, cy0, cx1, cy1 = rb[0] + 0.15, rb[1] + 0.15, rb[0] + row_h - 0.15, rb[3] - 0.15
    ccx, ccy = 0.5 * (cx0 + cx1), 0.5 * (cy0 + cy1)

    cell_segs = []
    for s in segments:
        if s["kind"] != "solid":
            continue
        p1, p2 = s["p1"], s["p2"]
        if cx0 <= p1[0] <= cx1 and cy0 <= p1[1] <= cy1 and cx0 <= p2[0] <= cx1 and cy0 <= p2[1] <= cy1:
            if orientation == "v":
                # 竖排框逆时针转 90° 绘制，此处顺时针转 90° 归一到水平标准姿态：(x,y) -> (y, -x)
                np1 = (ccx + (p1[1] - ccy), ccy - (p1[0] - ccx))
                np2 = (ccx + (p2[1] - ccy), ccy - (p2[0] - ccx))
            else:
                np1, np2 = p1, p2
            cell_segs.append((s, np1, np2))

    curve_groups: dict[int, list[tuple[float, float]]] = {}
    h_segs: list[float] = []
    v_segs: list[float] = []
    d_segs: list[float] = []
    for s, p1, p2 in cell_segs:
        if s.get("is_curve"):
            grp = curve_groups.setdefault(s["draw_idx"], [])
            grp.append(p1)
            grp.append(p2)
        else:
            ln = _pt_dist(p1, p2)
            if ln < 0.7:
                continue
            dx = abs(p1[0] - p2[0])
            dy = abs(p1[1] - p2[1])
            if dy <= 0.18 and ln >= 0.8:
                h_segs.append(ln)
            elif dx <= 0.18 and ln >= 0.8:
                v_segs.append(ln)
            elif dx > 0.22 and dy > 0.22 and ln >= 0.75:
                d_segs.append(ln)

    n_curves = len(curve_groups)
    h_cnt, v_cnt, d_cnt = len(h_segs), len(v_segs), len(d_segs)

    if n_curves >= 2 and h_cnt == 0 and v_cnt == 0 and d_cnt == 0:
        return ("concentricity", "position")
    if n_curves == 1:
        pts = next(iter(curve_groups.values()))
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        cw = max(xs) - min(xs)
        ch = max(ys) - min(ys)
        aspect = cw / max(ch, 1e-4)
        if h_cnt == 1 and v_cnt == 1 and d_cnt == 0:
            return ("position", "position")
        if h_cnt == 0 and v_cnt == 0 and d_cnt == 2:
            return ("cylindricity", "form")
        if h_cnt == 1 and v_cnt == 0 and d_cnt == 0 and aspect >= 1.35:
            return ("profile_surface", "profile")
        if h_cnt == 0 and v_cnt == 0 and d_cnt == 0:
            return ("profile_line", "profile") if aspect >= 1.35 else ("circularity", "form")
        return ("unknown", "unknown")

    if n_curves == 0:
        if h_cnt == 1 and v_cnt == 0 and d_cnt == 0:
            return ("straightness", "form")
        if h_cnt == 1 and v_cnt == 1 and d_cnt == 0:
            return ("perpendicularity", "orientation")
        if h_cnt == 3 and v_cnt == 0 and d_cnt == 0:
            return ("symmetry", "position")
        if h_cnt == 2 and v_cnt == 0 and d_cnt == 2:
            return ("flatness", "form")
        if h_cnt == 1 and v_cnt == 0 and d_cnt == 1:
            return ("angularity", "orientation")
        if h_cnt == 0 and v_cnt == 0 and d_cnt == 2 and abs(d_segs[0] - d_segs[1]) <= 0.45:
            return ("parallelism", "orientation")
        if h_cnt == 1 and v_cnt == 0 and d_cnt >= 2:
            return ("total_runout", "runout")
        if h_cnt == 0 and d_cnt >= 2:
            return ("runout", "runout")

    return ("unknown", "unknown")


def _check_semantic_consistency(
    spans: list[dict],
    segments: list[dict],
    inner_rect: tuple[float, float, float, float] | None = None,
    w_mm: float | None = None,
) -> list[dict]:
    """
    高阶语义闭环审图（GB/T 1182-2018 / GB/T 4458.6 / GB/T 4458.2）：
    1. GD&T 形位公差框（含水平与竖排）基准字母存在性、基准有无规则、Φ前缀合法性、同要素层级协调核验；
    2. 剖切粗短画字母与剖视图名称（如 A—A）配对检查及基准字母避让检查；
    3. 装配图零件序号指引线防交叉与明细栏主序号一致性核验。
    """
    issues: list[dict] = []

    # 1. 通过相近正方形/矩形线段边界聚类基准框、水平 GD&T 行与竖排 GD&T 列
    datum_boxes: list[tuple[float, float, float, float]] = []
    horiz_gdt_boxes: list[tuple[float, float, float, float]] = []
    vert_gdt_boxes: list[tuple[float, float, float, float]] = []
    horiz_segs = [s for s in segments if s["kind"] == "solid" and abs(s["p1"][1] - s["p2"][1]) < 0.15 and 4.5 <= s["length"] <= 80.0]
    vert_segs = [s for s in segments if s["kind"] == "solid" and abs(s["p1"][0] - s["p2"][0]) < 0.15 and 4.5 <= s["length"] <= 80.0]
    for vs in vert_segs:
        vx = 0.5 * (vs["p1"][0] + vs["p2"][0])
        vy0, vy1 = min(vs["p1"][1], vs["p2"][1]), max(vs["p1"][1], vs["p2"][1])
        top_hs = [h for h in horiz_segs if abs(0.5 * (h["p1"][1] + h["p2"][1]) - vy1) < 0.25 and min(h["p1"][0], h["p2"][0]) - 0.3 <= vx <= max(h["p1"][0], h["p2"][0]) + 0.3]
        bot_hs = [h for h in horiz_segs if abs(0.5 * (h["p1"][1] + h["p2"][1]) - vy0) < 0.25 and min(h["p1"][0], h["p2"][0]) - 0.3 <= vx <= max(h["p1"][0], h["p2"][0]) + 0.3]
        if top_hs and bot_hs:
            hx0 = max(min(top_hs[0]["p1"][0], top_hs[0]["p2"][0]), min(bot_hs[0]["p1"][0], bot_hs[0]["p2"][0]))
            hx1 = min(max(top_hs[0]["p1"][0], top_hs[0]["p2"][0]), max(bot_hs[0]["p1"][0], bot_hs[0]["p2"][0]))
            w_b, h_b = hx1 - hx0, vy1 - vy0
            if w_b >= 4.5 and h_b >= 4.5:
                if w_b <= 6.8 and h_b <= 6.8 and abs(w_b - h_b) <= 1.2:
                    datum_boxes.append((hx0, vy0, hx1, vy1))
                elif w_b >= 14.0 and h_b <= 8.5:
                    horiz_gdt_boxes.append((hx0, vy0, hx1, vy1))
    for hs in horiz_segs:
        hy = 0.5 * (hs["p1"][1] + hs["p2"][1])
        hx0, hx1 = min(hs["p1"][0], hs["p2"][0]), max(hs["p1"][0], hs["p2"][0])
        left_vs = [v for v in vert_segs if abs(0.5 * (v["p1"][0] + v["p2"][0]) - hx0) < 0.25 and min(v["p1"][1], v["p2"][1]) - 0.3 <= hy <= max(v["p1"][1], v["p2"][1]) + 0.3]
        right_vs = [v for v in vert_segs if abs(0.5 * (v["p1"][0] + v["p2"][0]) - hx1) < 0.25 and min(v["p1"][1], v["p2"][1]) - 0.3 <= hy <= max(v["p1"][1], v["p2"][1]) + 0.3]
        if left_vs and right_vs:
            vy0 = max(min(left_vs[0]["p1"][1], left_vs[0]["p2"][1]), min(right_vs[0]["p1"][1], right_vs[0]["p2"][1]))
            vy1 = min(max(left_vs[0]["p1"][1], left_vs[0]["p2"][1]), max(right_vs[0]["p1"][1], right_vs[0]["p2"][1]))
            w_b, h_b = hx1 - hx0, vy1 - vy0
            if 4.5 <= w_b <= 8.5 and h_b >= 14.0:
                vert_gdt_boxes.append((hx0, vy0, hx1, vy1))

    gdt_row_map: dict[tuple[str, float, float, float, float], tuple[str, tuple[float, float, float, float]]] = {}
    for b in horiz_gdt_boxes:
        sig = ("h", round(b[0], 1), round(b[1], 1), round(b[2], 1), round(b[3], 1))
        gdt_row_map.setdefault(sig, ("h", b))
    for b in vert_gdt_boxes:
        sig = ("v", round(b[0], 1), round(b[1], 1), round(b[2], 1), round(b[3], 1))
        gdt_row_map.setdefault(sig, ("v", b))

    all_gdt_rects = [v[1] for v in gdt_row_map.values()]
    declared_datums: set[str] = set()
    gdt_datum_refs: list[tuple[str, tuple[float, float, float, float]]] = []
    for sp in spans:
        if sp["size_pt"] < 6.8:
            # 跳过 GD&T 框格内圆圈修正符（如 Ⓜ/Ⓛ/Ⓔ/Ⓟ/Ⓡ，字号约 5.2pt），防止误判为未声明基准
            continue
        txt = sp["stripped"]
        cx, cy = sp["center"]
        in_datum = any(b[0] - 0.3 <= cx <= b[2] + 0.3 and b[1] - 0.3 <= cy <= b[3] + 0.3 for b in datum_boxes)
        in_gdt = any(b[0] - 0.3 <= cx <= b[2] + 0.3 and b[1] - 0.3 <= cy <= b[3] + 0.3 for b in all_gdt_rects)
        if in_datum and not in_gdt and sp["size_pt"] < 9.5 and re.match(r"^[A-HJ-NP-Z]$", txt):
            declared_datums.add(txt)
        elif in_gdt and re.match(r"^[A-HJ-NP-Z](?:-[A-HJ-NP-Z])?$", txt):
            gdt_datum_refs.append((txt, sp["bbox"]))

    if declared_datums or gdt_datum_refs:
        for ref_txt, bb in gdt_datum_refs:
            for part_d in ref_txt.split("-"):
                if part_d not in declared_datums:
                    issues.append(_make_issue(
                        "GDT_UNDEFINED_DATUM",
                        "WARN",
                        "standard",
                        f"形位公差框引用了图面未声明的基准 '{part_d}'（来自 '{ref_txt}'）",
                        bbox_mm=bb,
                        suggestion=f"请补充基准符号 '{part_d}'（add_datum_symbol）或核对公差框基准字母",
                    ))

    # 1.5 解析 GD&T 行/列详细信息（含 14 符号识别与公差值提取）
    gdt_rows_info = []
    for orient, rb in gdt_row_map.values():
        row_spans = [
            sp for sp in spans
            if sp["size_pt"] >= 6.8
            and rb[0] - 0.3 <= sp["center"][0] <= rb[2] + 0.3
            and rb[1] - 0.3 <= sp["center"][1] <= rb[3] + 0.3
        ]
        if not row_spans:
            continue
        has_datum = any(re.match(r"^[A-HJ-NP-Z](?:-[A-HJ-NP-Z])?$", sp["stripped"]) for sp in row_spans)
        tol_val = None
        has_dia = False
        sort_key = (lambda s: s["center"][1]) if orient == "v" else (lambda s: s["center"][0])
        for sp in sorted(row_spans, key=sort_key):
            m_val = re.match(r"^([Φφ])?(\d+(?:\.\d+)?)(?:/\d+(?:\.\d+)?)?$", sp["stripped"])
            if m_val:
                tol_val = float(m_val.group(2))
                has_dia = bool(m_val.group(1))
                break
        if tol_val is not None:
            sym_name, sym_cat = _classify_gdt_symbol_cell(rb, orient, segments)
            gdt_rows_info.append({
                "rect": rb,
                "orient": orient,
                "has_datum": has_datum,
                "tol_val": tol_val,
                "has_dia": has_dia,
                "symbol": sym_name,
                "category": sym_cat,
            })

    # 1.6 同要素叠放框格形位公差层级冲突检查（形状 < 方向 < 位置 / 跳动）
    cat_rank = {"form": 1, "orientation": 2, "position": 3, "runout": 3}
    reported_gdt_pairs: set[tuple[int, int]] = set()
    for i in range(len(gdt_rows_info)):
        ra = gdt_rows_info[i]
        for j in range(i + 1, len(gdt_rows_info)):
            rb = gdt_rows_info[j]
            if (i, j) in reported_gdt_pairs or ra["orient"] != rb["orient"]:
                continue
            ba, bb = ra["rect"], rb["rect"]
            if ra["orient"] == "h":
                if abs(ba[0] - bb[0]) > 1.2 or not (abs(ba[1] - bb[3]) <= 0.6 or abs(bb[1] - ba[3]) <= 0.6):
                    continue
            else:
                if abs(ba[1] - bb[1]) > 1.2 or not (abs(ba[0] - bb[2]) <= 0.6 or abs(bb[0] - ba[2]) <= 0.6):
                    continue
            rank_a = cat_rank.get(ra["category"], 2 if ra["has_datum"] else 1)
            rank_b = cat_rank.get(rb["category"], 2 if rb["has_datum"] else 1)
            if rank_a == rank_b:
                continue
            low_r, high_r = (rb, ra) if rank_a > rank_b else (ra, rb)
            if (low_r["has_dia"] == high_r["has_dia"] or (low_r["category"] == "form" and not low_r["has_dia"])) and low_r["tol_val"] >= high_r["tol_val"] - 1e-6:
                reported_gdt_pairs.add((i, j))
                issues.append(_make_issue(
                    "GDT_HIERARCHY_CONFLICT",
                    "WARN",
                    "standard",
                    f"同要素形位公差层级倒挂：低层级公差 ({low_r['symbol']}={low_r['tol_val']:g}) ≥ 高层级公差 ({high_r['symbol']}={high_r['tol_val']:g})",
                    bbox_mm=low_r["rect"],
                    suggestion="按公差层级原则，同一要素必须满足：形状公差 < 方向公差 < 位置/跳动公差",
                ))

    # 1.7 逐框格核查：形状公差禁带基准、定向/定位/跳动禁缺基准、同轴度禁漏 Φ、非圆公差带禁加 Φ
    _MUST_HAVE_DATUM = {"parallelism", "perpendicularity", "angularity", "concentricity", "symmetry", "runout", "total_runout"}
    _FORBID_DIA = {"flatness", "circularity", "cylindricity", "profile_line", "profile_surface", "symmetry", "runout", "total_runout"}
    for r_info in gdt_rows_info:
        rb = r_info["rect"]
        sym_name = r_info["symbol"]
        sym_cat = r_info["category"]
        if sym_cat == "form" and r_info["has_datum"]:
            issues.append(_make_issue(
                "GDT_FORM_WITH_DATUM",
                "WARN",
                "standard",
                f"形状公差（{sym_name}）严禁标注基准",
                bbox_mm=rb,
                suggestion="GB/T 1182-2018 规定直线度、平面度、圆度、圆柱度为单一要素形状公差，框格内不得出现基准字母",
            ))
        if sym_name in _MUST_HAVE_DATUM and not r_info["has_datum"]:
            issues.append(_make_issue(
                "GDT_MISSING_DATUM",
                "WARN",
                "standard",
                f"关联要素公差（{sym_name}）缺少基准",
                bbox_mm=rb,
                suggestion="定向、同轴/对称定位与跳动公差必须引用已声明的基准字母",
            ))
        if sym_name == "concentricity" and not r_info["has_dia"]:
            issues.append(_make_issue(
                "GDT_MISSING_DIAMETER_PREFIX",
                "WARN",
                "standard",
                "同轴(心)度公差值前缺少直径符号 Φ",
                bbox_mm=rb,
                suggestion="同轴度公差带为圆柱面（或圆）内区域，公差值前必须加注 Φ",
            ))
        if r_info["has_dia"] and sym_name in _FORBID_DIA:
            issues.append(_make_issue(
                "GDT_INVALID_DIAMETER_PREFIX",
                "WARN",
                "standard",
                f"非圆柱/非空间轴线公差带（{sym_name}）误加直径符号 Φ",
                bbox_mm=rb,
                suggestion="GB/T 1182-2018 仅空间轴线/中心线的位置度、同轴度、轴线平行度/垂直度等圆柱公差带可加 Φ；平面/圆度/圆柱度/对称度/跳动禁加 Φ",
            ))

    # 1.75 几何公差框格指引线出边方向 & 端面箭头方向校验（GB/T 1182-2018）
    def _merge_gdt_frames(boxes: list[tuple[float, float, float, float]], mode: str) -> list[tuple[float, float, float, float]]:
        if not boxes:
            return []
        uniq: list[tuple[float, float, float, float]] = []
        for b in boxes:
            if not any(abs(b[0] - u[0]) < 0.4 and abs(b[1] - u[1]) < 0.4 and abs(b[2] - u[2]) < 0.4 and abs(b[3] - u[3]) < 0.4 for u in uniq):
                uniq.append(b)
        used = [False] * len(uniq)
        merged: list[tuple[float, float, float, float]] = []
        for i, b in enumerate(uniq):
            if used[i]:
                continue
            used[i] = True
            cur = list(b)
            changed = True
            while changed:
                changed = False
                for j, o in enumerate(uniq):
                    if used[j]:
                        continue
                    if mode == "h":
                        same_span = abs(cur[0] - o[0]) <= 0.8 and abs(cur[2] - o[2]) <= 0.8
                        touch = abs(cur[1] - o[3]) <= 0.8 or abs(o[1] - cur[3]) <= 0.8
                    else:
                        same_span = abs(cur[1] - o[1]) <= 0.8 and abs(cur[3] - o[3]) <= 0.8
                        touch = abs(cur[0] - o[2]) <= 0.8 or abs(o[0] - cur[2]) <= 0.8
                    if same_span and touch:
                        cur = [min(cur[0], o[0]), min(cur[1], o[1]), max(cur[2], o[2]), max(cur[3], o[3])]
                        used[j] = True
                        changed = True
            merged.append((cur[0], cur[1], cur[2], cur[3]))
        return merged

    merged_h_frames = _merge_gdt_frames([r["rect"] for r in gdt_rows_info if r["orient"] == "h"], "h")
    merged_v_frames = _merge_gdt_frames([r["rect"] for r in gdt_rows_info if r["orient"] == "v"], "v")
    thick_outline_segs = [s for s in segments if s["kind"] == "solid" and s["width_mm"] >= 0.36 and s["length"] >= 2.0]

    # 识别可能贴在框格顶边的 60° 粗糙度 V 形线段（成对呈 ~60° 夹角且两臂长比 ~2:1），避免误报顶边引线
    thin_solid_segs = [s for s in segments if s["kind"] == "solid" and 0.14 <= s["width_mm"] <= 0.36 and s["length"] >= 0.9]
    top_rough_seg_ids: set[int] = set()
    for fb in merged_h_frames:
        fx0, fy0, fx1, fy1 = fb
        cand_r = [
            s for s in thin_solid_segs
            if fx0 - 1.0 <= min(s["p1"][0], s["p2"][0]) and max(s["p1"][0], s["p2"][0]) <= fx1 + 12.0
            and fy1 - 0.5 <= min(s["p1"][1], s["p2"][1]) and max(s["p1"][1], s["p2"][1]) <= fy1 + 9.0
            and 2.0 <= s["length"] <= 12.0
        ]
        for idx_a in range(len(cand_r)):
            for idx_b in range(idx_a + 1, len(cand_r)):
                sa, sb = cand_r[idx_a], cand_r[idx_b]
                for a1, b1 in ((sa["p1"], sa["p2"]), (sa["p2"], sa["p1"])):
                    for a2, b2 in ((sb["p1"], sb["p2"]), (sb["p2"], sb["p1"])):
                        if _pt_dist(a1, a2) <= 0.45 and abs(a1[1] - fy1) <= 0.65:
                            l1, l2 = _pt_dist(a1, b1), _pt_dist(a2, b2)
                            if min(l1, l2) >= 2.0 and 1.65 <= max(l1, l2) / min(l1, l2) <= 2.45:
                                v1 = (b1[0] - a1[0], b1[1] - a1[1])
                                v2 = (b2[0] - a2[0], b2[1] - a2[1])
                                c_ang = max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)))
                                if 52.0 <= math.degrees(math.acos(c_ang)) <= 68.0:
                                    top_rough_seg_ids.add(id(sa))
                                    top_rough_seg_ids.add(id(sb))

    def _trace_leader_chain(start_pt: tuple[float, float], first_seg: dict) -> list[tuple[tuple[float, float], tuple[float, float], dict]]:
        chain: list[tuple[tuple[float, float], tuple[float, float], dict]] = []
        used_ids = {id(first_seg)}
        cur_seg = first_seg
        cur_p = start_pt
        for _ in range(5):
            other_p = cur_seg["p2"] if _pt_dist(cur_p, cur_seg["p1"]) <= _pt_dist(cur_p, cur_seg["p2"]) else cur_seg["p1"]
            chain.append((cur_p, other_p, cur_seg))
            cands = []
            for s in thin_solid_segs:
                if id(s) in used_ids or id(s) in top_rough_seg_ids:
                    continue
                if _pt_dist(other_p, s["p1"]) <= 0.45 or _pt_dist(other_p, s["p2"]) <= 0.45:
                    if s["length"] >= 1.8:
                        cands.append(s)
            if len(cands) != 1:
                break
            cur_seg = cands[0]
            used_ids.add(id(cur_seg))
            cur_p = other_p
        return chain

    def _check_frame_leaders(fb: tuple[float, float, float, float], orient: str) -> None:
        fx0, fy0, fx1, fy1 = fb
        bad_reported = False
        exiting_chains: list[list[tuple[tuple[float, float], tuple[float, float], dict]]] = []

        for s in thin_solid_segs:
            if id(s) in top_rough_seg_ids or s["length"] < 1.2:
                continue
            p1, p2 = s["p1"], s["p2"]
            # 跳过完全落在框内的格线/符号线段
            if (fx0 - 0.35 <= p1[0] <= fx1 + 0.35 and fy0 - 0.35 <= p1[1] <= fy1 + 0.35) and (
                fx0 - 0.35 <= p2[0] <= fx1 + 0.35 and fy0 - 0.35 <= p2[1] <= fy1 + 0.35
            ):
                continue

            if orient == "h":
                # 1) 顶/底边内部引出或穿过（含从白底框背后垂直/斜穿出的指引线）
                p_in = None
                for pa, pb in ((p1, p2), (p2, p1)):
                    in_x_band = (fx0 + 0.55) <= pa[0] <= (fx1 - 0.55)
                    near_top = abs(pa[1] - fy1) <= 0.55 and pb[1] > fy1 + 0.9
                    near_bot = abs(pa[1] - fy0) <= 0.55 and pb[1] < fy0 - 0.9
                    cross_top = (fy0 - 0.3 <= pa[1] <= fy1 - 0.2) and pb[1] > fy1 + 0.9 and in_x_band
                    cross_bot = (fy0 + 0.2 <= pa[1] <= fy1 + 0.3) and pb[1] < fy0 - 0.9 and in_x_band
                    if in_x_band and (near_top or near_bot or cross_top or cross_bot):
                        p_in = pa
                        break
                if p_in is not None and not bad_reported:
                    bad_reported = True
                    issues.append(_make_issue(
                        "GDT_LEADER_INVALID_SIDE",
                        "ERROR",
                        "standard",
                        "水平形位公差框格指引线从顶边或底边引出，违反 GB/T 1182-2018",
                        bbox_mm=fb,
                        suggestion="水平框格指引线必须从左侧或右侧端面中点水平引出短横线后再折向被测要素",
                    ))
                    continue

                # 2) 左/右侧端面引出检查（要求水平短横线，禁止斜拉出框）
                for pa, pb in ((p1, p2), (p2, p1)):
                    at_left = abs(pa[0] - fx0) <= 0.55 and (fy0 + 0.3) <= pa[1] <= (fy1 - 0.3) and pb[0] < fx0 - 0.8
                    at_right = abs(pa[0] - fx1) <= 0.55 and (fy0 + 0.3) <= pa[1] <= (fy1 - 0.3) and pb[0] > fx1 + 0.8
                    if at_left or at_right:
                        dx_s = abs(pb[0] - pa[0])
                        dy_s = abs(pb[1] - pa[1])
                        if dy_s / max(1e-6, math.hypot(dx_s, dy_s)) > 0.22 and not bad_reported:
                            bad_reported = True
                            issues.append(_make_issue(
                                "GDT_LEADER_INVALID_SIDE",
                                "ERROR",
                                "standard",
                                "水平形位公差框格端面直接斜拉引出，缺少水平短横线",
                                bbox_mm=fb,
                                suggestion="离开框格端面的第一段引线必须水平（对齐框格行中点），然后再转折指向被测要素",
                            ))
                        else:
                            exiting_chains.append(_trace_leader_chain(pa, s))
                        break
            else:
                # 竖排框：禁止从左/右长侧边引出
                hit_side = False
                for pa, pb in ((p1, p2), (p2, p1)):
                    in_y_band = (fy0 + 0.55) <= pa[1] <= (fy1 - 0.55)
                    near_l = abs(pa[0] - fx0) <= 0.55 and pb[0] < fx0 - 0.9
                    near_r = abs(pa[0] - fx1) <= 0.55 and pb[0] > fx1 + 0.9
                    if in_y_band and (near_l or near_r):
                        hit_side = True
                        break
                if hit_side and not bad_reported:
                    bad_reported = True
                    issues.append(_make_issue(
                        "GDT_LEADER_INVALID_SIDE",
                        "ERROR",
                        "standard",
                        "竖排形位公差框格指引线从左右长侧边引出，违反 GB/T 1182-2018",
                        bbox_mm=fb,
                        suggestion="竖排框格指引线必须从底端或顶端中点竖直引出短线后再折向被测要素",
                    ))
                    continue
                for pa, pb in ((p1, p2), (p2, p1)):
                    at_bot = abs(pa[1] - fy0) <= 0.55 and (fx0 + 0.3) <= pa[0] <= (fx1 - 0.3) and pb[1] < fy0 - 0.8
                    at_top = abs(pa[1] - fy1) <= 0.55 and (fx0 + 0.3) <= pa[0] <= (fx1 - 0.3) and pb[1] > fy1 + 0.8
                    if at_bot or at_top:
                        exiting_chains.append(_trace_leader_chain(pa, s))
                        break

        # 3) 对平面/端面方向或形状公差核查箭头是否平行于被测轮廓面（而非垂直指向表面/延长线）
        matching_rows = [
            r for r in gdt_rows_info
            if r["orient"] == orient
            and r["rect"][0] >= fx0 - 0.8 and r["rect"][2] <= fx1 + 0.8
            and r["rect"][1] >= fy0 - 0.8 and r["rect"][3] <= fy1 + 0.8
        ]
        if not any((not r["has_dia"]) and r["symbol"] in ("perpendicularity", "parallelism", "flatness") for r in matching_rows):
            return
        for chain in exiting_chains:
            if not chain:
                continue
            p_prev, tip_pt, last_seg = chain[-1]
            adx, ady = tip_pt[0] - p_prev[0], tip_pt[1] - p_prev[1]
            alen = math.hypot(adx, ady)
            if alen < 1.5:
                continue
            aux, auy = adx / alen, ady / alen
            # 检查 tip_pt 附近是否存在正交轮廓或延长线（若垂直落在一条线段的中间或延长线上则合法）
            has_ortho_target = any(
                id(seg) != id(last_seg)
                and seg["kind"] == "solid"
                and seg["length"] >= 2.5
                and _point_to_seg_dist(tip_pt, seg["p1"], seg["p2"]) <= 0.65
                and abs(((seg["p2"][0] - seg["p1"][0]) * aux + (seg["p2"][1] - seg["p1"][1]) * auy) / max(1e-6, seg["length"])) <= 0.45
                for seg in segments
            )
            if has_ortho_target:
                continue
            # 检查末端是否几乎平行且共线地刺入某个粗实线轮廓端点（如竖直箭头指竖直轴肩阶梯线）
            parallel_surface_hit = any(
                _point_to_seg_dist(tip_pt, oseg["p1"], oseg["p2"]) <= 0.65
                and abs(((oseg["p2"][0] - oseg["p1"][0]) * aux + (oseg["p2"][1] - oseg["p1"][1]) * auy) / max(1e-6, oseg["length"])) >= 0.96
                for oseg in thick_outline_segs
            )
            if parallel_surface_hit:
                issues.append(_make_issue(
                    "GDT_ARROW_PARALLEL_TO_SURFACE",
                    "WARN",
                    "standard",
                    "端面/平面几何公差指引线箭头平行于被测表面（应垂直指向表面或其延长线）",
                    bbox_mm=(tip_pt[0] - 3.5, tip_pt[1] - 3.5, tip_pt[0] + 3.5, tip_pt[1] + 3.5),
                    suggestion="从被测端面引出细实线延长线，使公差框格箭头垂直指到该延长线上",
                ))
                break

    for fb in merged_h_frames:
        _check_frame_leaders(fb, "h")
    for fb in merged_v_frames:
        _check_frame_leaders(fb, "v")

    # 1.8 材料牌号与铸件工艺一致性 & 盲螺孔底深校验
    tb_rect = (inner_rect[2] - 186.0, inner_rect[1], inner_rect[2], inner_rect[1] + 62.0) if inner_rect is not None else None
    issues.extend(_check_material_process_conflict([(sp["stripped"], sp["bbox"]) for sp in spans], title_block_rect=tb_rect))
    issues.extend(_check_thread_depth_conflict([
        {"text": sp["stripped"], "center": sp["center"], "bbox": sp["bbox"]}
        for sp in spans
    ]))

    # 2. 剖切符号粗短画字母与剖视图标题 (X—X) 双向配对校验 + 基准字母避让校验
    thick_cut_bars = [s for s in segments if s["kind"] == "solid" and s["width_mm"] >= 0.55 and 3.0 <= s["length"] <= 12.0]
    section_view_labels: dict[str, tuple[float, float, float, float]] = {}
    section_cut_labels: dict[str, tuple[float, float, float, float]] = {}
    eff_w = float(w_mm) if w_mm is not None else max([297.0] + [s["bbox"][2] for s in segments] + [sp["bbox"][2] for sp in spans])
    tb_x0_guard = (inner_rect[2] - 186.0) if inner_rect is not None else (eff_w - 196.0)
    tb_y1_guard = (inner_rect[1] + 62.0) if inner_rect is not None else 72.0
    for sp in spans:
        cx_sp, cy_sp = sp["center"]
        if cx_sp >= tb_x0_guard and cy_sp <= tb_y1_guard:
            continue
        txt = sp["stripped"]
        m_sec = re.match(r"^([A-HJ-NP-Z])\s*[—\-–]{1,2}\s*\1$", txt)
        if m_sec:
            section_view_labels.setdefault(m_sec.group(1), sp["bbox"])
        elif re.match(r"^[A-HJ-NP-Z]$", txt) and sp["size_pt"] >= 8.5:
            for bar in thick_cut_bars:
                if _point_to_seg_dist((cx_sp, cy_sp), bar["p1"], bar["p2"]) <= 18.0:
                    section_cut_labels.setdefault(txt, sp["bbox"])
                    break

    for lbl, bb in section_cut_labels.items():
        if lbl not in section_view_labels:
            issues.append(_make_issue(
                "SECTION_UNPAIRED_LABEL",
                "WARN",
                "standard",
                f"检测到剖切符号 '{lbl}' 但未找到对应的剖视图标题 '{lbl}—{lbl}'",
                bbox_mm=bb,
                suggestion=f"请核对是否遗漏了剖视图标题 '{lbl}—{lbl}'",
            ))

    for lbl, bb in section_view_labels.items():
        if lbl not in section_cut_labels:
            issues.append(_make_issue(
                "SECTION_UNPAIRED_LABEL",
                "ERROR",
                "standard",
                f"检测到剖视图/移出断面标题 '{lbl}—{lbl}' 但原视图未找到对应的剖切符号 '{lbl}'",
                bbox_mm=bb,
                suggestion=f"按 GB/T 4458.1 / 4458.6，凡标注字母名称的剖视图或移出断面必须在原视图补画完整剖切线、投射箭头及字母 '{lbl}'",
            ))

    colliding_letters = sorted(declared_datums & (set(section_cut_labels.keys()) | set(section_view_labels.keys())))
    for cl in colliding_letters:
        bb_c = section_cut_labels.get(cl)
        if bb_c is None:
            for sp in spans:
                if sp["stripped"] == cl and sp["size_pt"] >= 6.8:
                    bb_c = sp["bbox"]
                    break
        issues.append(_make_issue(
            "DATUM_SECTION_LETTER_COLLISION",
            "WARN",
            "standard",
            f"基准字母 '{cl}' 与剖视图/剖切符号字母 '{cl}' 重名冲突",
            bbox_mm=bb_c,
            suggestion=f"基准字母须避让剖视图与向视图字母，请将剖切字母或基准字母 '{cl}' 改为其他未占用字母",
        ))

    # 3. 装配图序号防交叉与明细栏核对（仅在存在明细栏表头“序号”+“名称”时触发）
    has_idx_hdr = any(sp["stripped"] == "序号" for sp in spans)
    has_name_hdr = any(sp["stripped"] == "名称" for sp in spans)
    if has_idx_hdr and has_name_hdr:
        # 查找装配图序号指引线：连接到 10pt 以上序号文字附近水平横线的细斜线
        thin_leaders = [
            s for s in segments
            if s["kind"] == "solid" and 0.14 <= s["width_mm"] <= 0.30 and 5.0 <= s["length"] <= 140.0
            and abs(s["p1"][0] - s["p2"][0]) > 1.5 and abs(s["p1"][1] - s["p2"][1]) > 1.5
            and abs(abs(math.degrees(math.atan2(s["p2"][1] - s["p1"][1], s["p2"][0] - s["p1"][0]))) - 45.0) > 1.0
        ]
        # 筛选起止靠近零件序号文字(>=10pt 纯数字或如 12-I)的引线
        part_num_spans = [
            sp for sp in spans
            if sp["size_pt"] >= 9.6 and re.match(r"^\d+(?:-[IVX]+)?$", sp["stripped"])
        ]
        pn_leaders = []
        for seg in thin_leaders:
            for sp in part_num_spans:
                sx0, sy0, sx1, sy1 = sp["bbox"]
                ref_pt = (0.5 * (sx0 + sx1), sy0 - 0.8)
                if min(_pt_dist(seg["p1"], ref_pt), _pt_dist(seg["p2"], ref_pt)) <= 9.0:
                    pn_leaders.append((seg, sp["stripped"]))
                    break

        for i in range(len(pn_leaders)):
            s1, n1 = pn_leaders[i]
            for j in range(i + 1, len(pn_leaders)):
                s2, n2 = pn_leaders[j]
                if n1 == n2:
                    continue
                hit = _segments_cross(s1["p1"], s1["p2"], s2["p1"], s2["p2"])
                if hit is not None:
                    issues.append(_make_issue(
                        "LEADER_LINE_CROSSING",
                        "WARN",
                        "collision",
                        f"装配图零件序号 '{n1}' 与 '{n2}' 指引线发生交叉",
                        bbox_mm=(hit[0] - 2.0, hit[1] - 2.0, hit[0] + 2.0, hit[1] + 2.0),
                        suggestion="调整 draw_part_numbers 序号排布或使用 elbow_pt 折线避让",
                    ))

        # 核对明细栏主序号与图面引出序号集合一致性（兼容 12-I 归并为主序号 12）
        hdr_idx_sp = next((sp for sp in spans if sp["stripped"] == "序号"), None)
        if hdr_idx_sp is not None:
            col_x0, col_x1 = hdr_idx_sp["bbox"][0] - 2.0, hdr_idx_sp["bbox"][2] + 2.0
            bom_nums: set[str] = set()
            for sp in spans:
                cx_s = sp["center"][0]
                if col_x0 <= cx_s <= col_x1 and sp["id"] != hdr_idx_sp["id"] and re.match(r"^\d+$", sp["stripped"]):
                    bom_nums.add(sp["stripped"])
            called_nums: set[str] = {sp["stripped"].split("-")[0] for sp in part_num_spans if sp["center"][0] < col_x0 - 2.0 or sp["center"][1] > hdr_idx_sp["bbox"][3] + 15.0}
            if bom_nums and called_nums:
                missing_in_view = sorted(bom_nums - called_nums, key=lambda x: int(x))
                if missing_in_view:
                    issues.append(_make_issue(
                        "PARTS_LIST_MISMATCH",
                        "INFO",
                        "standard",
                        f"明细栏中的零件序号未在图面指引线中出现：{missing_in_view[:8]}",
                        bbox_mm=hdr_idx_sp["bbox"],
                        suggestion="核对装配图各零件序号是否已全部引出标注",
                    ))

    return issues


def _check_annotation_ergonomics(
    spans: list[dict],
    segments: list[dict],
    inner_rect: tuple[float, float, float, float],
    w_mm: float,
    h_mm: float,
    sheet_fmt: str,
) -> list[dict]:
    """检查标注人体工学与版面利用：大图小件、标注远距外抛、文字过密拥挤。"""
    issues: list[dict] = []
    ix0, iy0, ix1, iy1 = inner_rect
    iw = max(1.0, ix1 - ix0)
    ih = max(1.0, iy1 - iy0)

    def _in_title_block(cx: float, cy: float) -> bool:
        return cx >= ix1 - 186.0 and cy <= iy0 + 62.0

    def _in_general_roughness(cx: float, cy: float) -> bool:
        return cx >= ix1 - 105.0 and cy <= iy0 + 88.0

    # 1. 提取图形区内的零件轮廓粗实线（剔除图框线、对中符号与标题栏框线）
    part_thick_segs: list[dict] = []
    for seg in segments:
        if seg["width_mm"] < 0.36 or seg["kind"] != "solid":
            continue
        p1, p2 = seg["p1"], seg["p2"]
        cx = 0.5 * (p1[0] + p2[0])
        cy = 0.5 * (p1[1] + p2[1])
        # 排除图框边线
        if seg["length"] > 90.0 and (
            (abs(p1[0] - p2[0]) < 0.4 and (abs(p1[0] - ix0) < 2.5 or abs(p1[0] - ix1) < 2.5 or p1[0] < 26.0 or p1[0] > w_mm - 11.0))
            or (abs(p1[1] - p2[1]) < 0.4 and (abs(p1[1] - iy0) < 2.5 or abs(p1[1] - iy1) < 2.5 or p1[1] < 11.0 or p1[1] > h_mm - 11.0))
        ):
            continue
        # 排除对中符号短粗线（贴近或跨越内图框四边）
        if seg["length"] <= 35.0 and (
            cx < ix0 + 3.0 or cx > ix1 - 3.0 or cy < iy0 + 3.0 or cy > iy1 - 3.0
        ):
            continue
        if _in_title_block(cx, cy):
            continue
        part_thick_segs.append(seg)

    # 规则 A：大图小件（视图占空比过低）
    if len(part_thick_segs) >= 6:
        px0 = min(s["bbox"][0] for s in part_thick_segs)
        py0 = min(s["bbox"][1] for s in part_thick_segs)
        px1 = max(s["bbox"][2] for s in part_thick_segs)
        py1 = max(s["bbox"][3] for s in part_thick_segs)
        part_h_ratio = (py1 - py0) / ih
        part_area_ratio = ((px1 - px0) * (py1 - py0)) / (iw * ih)
        if sheet_fmt in ("A2", "A1", "A0") and part_h_ratio < 0.32 and part_area_ratio < 0.22:
            issues.append(_make_issue(
                "SHEET_UNDERUTILIZED",
                "WARN",
                "layout",
                f"大图小件（{sheet_fmt} 图幅）：零件主体高度仅占内图框 {part_h_ratio * 100:.0f}%、面积占 {part_area_ratio * 100:.0f}%",
                bbox_mm=(px0, py0, px1, py1),
                suggestion="改用更紧凑的国标图幅（如 A3）或适当放大视图比例，避免文字偏小与界线畸长",
            ))

    # 识别结构化参数表/明细栏/孔表区域（表头下方的网格矩阵）及 GD&T/基准框格区域，免除标注偏移与悬空尺寸误报
    table_rects: list[tuple[float, float, float, float]] = []
    for sp in spans:
        st = sp["stripped"]
        if any(k in st for k in ("参数表", "明细栏", "孔表")) or st in ("参数", "代号", "数值"):
            tx0, ty0, tx1, ty1 = sp["bbox"]
            # 寻找包裹该标题的封闭矩形或网格线范围
            near_hs = [s for s in segments if s["kind"] == "solid" and abs(s["p1"][1] - s["p2"][1]) < 0.3 and min(s["p1"][0], s["p2"][0]) <= tx0 + 5.0 and max(s["p1"][0], s["p2"][0]) >= tx1 - 5.0 and min(s["p1"][1], s["p2"][1]) <= ty1 + 6.0 and max(s["p1"][1], s["p2"][1]) >= ty0 - 150.0]
            if near_hs:
                rx0 = min(min(s["p1"][0], s["p2"][0]) for s in near_hs)
                rx1 = max(max(s["p1"][0], s["p2"][0]) for s in near_hs)
                ry0 = min(min(s["p1"][1], s["p2"][1]) for s in near_hs)
                ry1 = max(max(s["p1"][1], s["p2"][1]) for s in near_hs)
                if rx1 - rx0 >= 40.0 and ry1 - ry0 >= 18.0:
                    table_rects.append((rx0 - 1.0, ry0 - 1.0, rx1 + 1.0, ry1 + 1.0))

    # 识别形位公差/基准矩形框内部区域（避免框内 0.025/A 等跳过或误报）
    gdt_cell_rects: list[tuple[float, float, float, float]] = []
    _hs_box = [s for s in segments if s["kind"] == "solid" and abs(s["p1"][1] - s["p2"][1]) < 0.15 and 4.5 <= s["length"] <= 80.0]
    _vs_box = [s for s in segments if s["kind"] == "solid" and abs(s["p1"][0] - s["p2"][0]) < 0.15 and 4.5 <= s["length"] <= 80.0]
    for vs in _vs_box:
        vx = 0.5 * (vs["p1"][0] + vs["p2"][0])
        vy0, vy1 = min(vs["p1"][1], vs["p2"][1]), max(vs["p1"][1], vs["p2"][1])
        ths = [h for h in _hs_box if abs(0.5 * (h["p1"][1] + h["p2"][1]) - vy1) < 0.25 and min(h["p1"][0], h["p2"][0]) - 0.3 <= vx <= max(h["p1"][0], h["p2"][0]) + 0.3]
        bhs = [h for h in _hs_box if abs(0.5 * (h["p1"][1] + h["p2"][1]) - vy0) < 0.25 and min(h["p1"][0], h["p2"][0]) - 0.3 <= vx <= max(h["p1"][0], h["p2"][0]) + 0.3]
        if ths and bhs:
            hx0 = max(min(ths[0]["p1"][0], ths[0]["p2"][0]), min(bhs[0]["p1"][0], bhs[0]["p2"][0]))
            hx1 = min(max(ths[0]["p1"][0], ths[0]["p2"][0]), max(bhs[0]["p1"][0], bhs[0]["p2"][0]))
            if hx1 - hx0 >= 4.5 and vy1 - vy0 >= 4.5:
                gdt_cell_rects.append((hx0 - 0.4, vy0 - 0.4, hx1 + 0.4, vy1 + 0.4))

    def _in_table_zone(cx: float, cy: float) -> bool:
        return any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in table_rects)

    def _in_gdt_or_datum_box(cx: float, cy: float) -> bool:
        return any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in gdt_cell_rects)

    # 识别技术要求/说明长文本 block，免除尺寸距离/拥挤误报
    long_blocks = {
        sp["block_id"]
        for sp in spans
        if len(sp["stripped"]) >= 16
        or re.match(r"^\d+\.\s*[\u4e00-\u9fff]", sp["stripped"])
        or any(ch in sp["stripped"] for ch in ("。", "、", "：", "；", "技术要求"))
    }

    # 筛选图形区标注短文本（尺寸/公差/粗糙度数值）
    graphic_dim_spans: list[dict] = []
    for sp in spans:
        cx, cy = sp["center"]
        if _in_title_block(cx, cy) or _in_general_roughness(cx, cy) or _in_table_zone(cx, cy):
            continue
        if sp["block_id"] in long_blocks:
            continue
        txt = sp["stripped"]
        if len(txt) > 20 or len(txt) < 1:
            continue
        graphic_dim_spans.append(sp)

    # 规则 B：标注距离被测轮廓过远（疑似越级外抛或跨层外推）
    if part_thick_segs:
        dist_limit = 34.0 if sheet_fmt in ("A2", "A1", "A0") else 28.0
        for sp in graphic_dim_spans:
            txt = sp["stripped"]
            # 仅检查含数字的尺寸/公差文本（排除纯字母基准/视图名称）
            if not re.search(r"\d", txt):
                continue
            # 跳过孤立的公差小字（跟随主尺寸报告即可）
            if sp["size_pt"] <= 6.2 and (txt.startswith("+") or txt.startswith("-") or txt == "0"):
                continue
            # 跳过比例标题 (2:1 / 5:1)、带角度分秒文本以及 GD&T/基准框格内部文字
            if (
                re.match(r"^\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?$", txt)
                or any(ch in txt for ch in ("°", "′", "″"))
                or _in_gdt_or_datum_box(sp["center"][0], sp["center"][1])
            ):
                continue
            cx, cy = sp["center"]
            min_d = min(_point_to_seg_dist((cx, cy), s["p1"], s["p2"]) for s in part_thick_segs)
            if min_d > dist_limit:
                # 若水平文字位于同视图两凸缘间的内凹轮廓外部（如总长 205），检查左右 65mm 内是否已有实线在 dist_limit 内包络
                if abs(sp["dir"][0]) > 0.7:
                    has_left = any(
                        s["bbox"][0] < cx and cx - s["bbox"][2] <= 65.0 and min(abs(s["bbox"][1] - cy), abs(s["bbox"][3] - cy)) <= dist_limit
                        for s in part_thick_segs
                    )
                    has_right = any(
                        s["bbox"][2] > cx and s["bbox"][0] - cx <= 65.0 and min(abs(s["bbox"][1] - cy), abs(s["bbox"][3] - cy)) <= dist_limit
                        for s in part_thick_segs
                    )
                    if has_left and has_right:
                        continue
                issues.append(_make_issue(
                    "EXCESSIVE_DIM_OFFSET",
                    "WARN",
                    "layout",
                    f"标注距零件实体轮廓过远（{min_d:.1f} mm > {dist_limit:.0f} mm）：'{txt}'",
                    bbox_mm=sp["bbox"],
                    suggestion="检查是否跨层外抛或选错视图；优先紧贴端面内小外大排列，或就近标于端视图/内腔",
                ))

    # 规则 B2：悬空尺寸数字检测（检查主尺寸文字旁是否有尺寸线或水平引出横线承托）
    thin_support_segs = [
        s for s in segments
        if s["kind"] == "solid" and 0.12 <= s["width_mm"] <= 0.36 and s["length"] >= 3.5
    ]
    _dim_main_re = re.compile(
        r"^(?:\d+\s*[×xX]\s*)?(?:S?[Φφ]|S?R|C|M|□)?\d+(?:\.\d+)?(?:[A-Za-z]{1,2}\d{1,2})?(?:±\d+(?:\.\d+)?)?(?:\s*EQS)?$"
    )
    for sp in graphic_dim_spans:
        txt = sp["stripped"]
        cx, cy = sp["center"]
        if sp["size_pt"] <= 6.8 or _in_gdt_or_datum_box(cx, cy):
            continue
        if re.match(r"^\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?$", txt):
            continue
        if any(ch in txt for ch in ("°", "′", "″", "Ra", "Rz", "GB/T")):
            continue
        if not _dim_main_re.match(txt):
            continue
        ux_t, uy_t = sp["dir"]
        dn = math.hypot(ux_t, uy_t) or 1.0
        ux_t, uy_t = ux_t / dn, uy_t / dn
        nx_t, ny_t = -uy_t, ux_t
        has_support = False
        for seg in thin_support_segs:
            sdx = seg["p2"][0] - seg["p1"][0]
            sdy = seg["p2"][1] - seg["p1"][1]
            sln = seg["length"]
            # 与文字阅读方向大致平行
            if abs((sdx * ux_t + sdy * uy_t) / sln) < 0.88:
                continue
            p1_l = ((seg["p1"][0] - cx) * ux_t + (seg["p1"][1] - cy) * uy_t, (seg["p1"][0] - cx) * nx_t + (seg["p1"][1] - cy) * ny_t)
            p2_l = ((seg["p2"][0] - cx) * ux_t + (seg["p2"][1] - cy) * uy_t, (seg["p2"][0] - cx) * nx_t + (seg["p2"][1] - cy) * ny_t)
            perp_d = 0.5 * abs(p1_l[1] + p2_l[1])
            if perp_d > 5.0:
                continue
            u_lo, u_hi = min(p1_l[0], p2_l[0]), max(p1_l[0], p2_l[0])
            # 线段在文字阅读轴上的投影覆盖文字中心附近
            if u_lo <= 1.5 and u_hi >= -1.5:
                has_support = True
                break
        if not has_support:
            issues.append(_make_issue(
                "FLOATING_DIM_TEXT",
                "WARN",
                "layout",
                f"尺寸数字悬空脱离（下方/侧面未检测到尺寸线或水平引出横线承托）：'{txt}'",
                bbox_mm=sp["bbox"],
                suggestion="使用 add_linear_dim / add_vertical_diameter_dim 自动延伸尺寸线，勿仅用 text_shift 将文字移出尺寸线外",
            ))

    # 规则 C：图形区标注重叠风险（间距 < 0.6 mm 的过密拥挤）
    pad = 0.30
    n_g = len(graphic_dim_spans)
    for i in range(n_g):
        a = graphic_dim_spans[i]
        ax0, ay0, ax1, ay1 = a["bbox"]
        ab_exp = (ax0 - pad, ay0 - pad, ax1 + pad, ay1 + pad)
        for j in range(i + 1, n_g):
            b = graphic_dim_spans[j]
            if a["line_id"] == b["line_id"]:
                continue
            # 排除本就属于同一尺寸的上下偏差与括号
            if (
                a["stripped"] in ("(", ")")
                or b["stripped"] in ("(", ")")
                or (
                    a["size_pt"] <= 7.5
                    and b["size_pt"] <= 7.5
                    and _pt_dist(a["center"], b["center"]) < 6.0
                )
            ):
                continue
            # 若已严重重叠则交由 TEXT_OVERLAP 报告，此处只捕擦边/过密
            raw_inter = _rect_intersect(a["bbox"], b["bbox"])
            if raw_inter is not None:
                min_area = max(1e-6, min(_rect_area(a["bbox"]), _rect_area(b["bbox"])))
                if _rect_area(raw_inter) / min_area >= 0.14:
                    continue
            exp_inter = _rect_intersect(ab_exp, (b["bbox"][0] - pad, b["bbox"][1] - pad, b["bbox"][2] + pad, b["bbox"][3] + pad))
            if exp_inter is not None:
                issues.append(_make_issue(
                    "TEXT_CROWDING",
                    "WARN",
                    "collision",
                    f"标注过密拥挤（间距 < 0.6 mm）：'{a['stripped']}' 与 '{b['stripped']}'",
                    bbox_mm=exp_inter,
                    suggestion="调整粗糙度/尺寸分区路由，或错开相邻引出线落点",
                ))

    # 规则 D：同轴平行尺寸封闭链检测
    issues.extend(_check_closed_dim_chains(graphic_dim_spans, spans, segments, _in_gdt_or_datum_box))

    return issues


def _check_closed_dim_chains(
    graphic_dim_spans: list[dict],
    all_spans: list[dict],
    segments: list[dict],
    in_gdt_or_datum_box_fn,
) -> list[dict]:
    """检测同轴平行排布的线性尺寸是否构成封闭尺寸链（GB/T 4458.4）。"""
    issues: list[dict] = []
    linear_val_re = re.compile(r"^(\d+(?:\.\d+)?)(?:±\d+(?:\.\d+)?)?$")

    # 识别被拆分括号包裹的参考尺寸，如 "(", "35", ")"
    paren_spans = [sp for sp in all_spans if sp["stripped"] in ("(", ")", "()", "[", "]")]
    line_texts: dict[Any, str] = {}
    for sp in all_spans:
        lid = sp.get("line_id")
        if lid is not None:
            line_texts[lid] = line_texts.get(lid, "") + sp["stripped"]

    def _is_ref_or_boxed(sp: dict) -> bool:
        t = sp["stripped"]
        if any(ch in t for ch in ("(", ")", "[", "]")):
            return True
        lid_txt = line_texts.get(sp.get("line_id"), "").strip()
        if (lid_txt.startswith("(") and lid_txt.endswith(")")) or (lid_txt.startswith("[") and lid_txt.endswith("]")):
            return True
        cx, cy = sp["center"]
        ux, uy = sp["dir"]
        dn = math.hypot(ux, uy) or 1.0
        ux, uy = ux / dn, uy / dn
        nx, ny = -uy, ux
        has_l = False
        has_r = False
        for psp in paren_spans:
            dx = psp["center"][0] - cx
            dy = psp["center"][1] - cy
            along = dx * ux + dy * uy
            perp = abs(dx * nx + dy * ny)
            if perp <= 1.5 and -10.0 <= along < -0.3 and psp["stripped"] in ("(", "["):
                has_l = True
            elif perp <= 1.5 and 0.3 < along <= 10.0 and psp["stripped"] in (")", "]"):
                has_r = True
        return has_l and has_r

    thin_solids = [
        s for s in segments
        if s["kind"] == "solid" and 0.12 <= s["width_mm"] <= 0.36
    ]

    reported_keys: set[tuple[Any, ...]] = set()

    for axis in (0, 1):
        # axis=0: 水平尺寸（u=x, v=y）；axis=1: 竖直尺寸（u=y, v=x）
        dim_lines: list[tuple[float, float, float]] = []
        ext_lines: list[tuple[float, float, float]] = []
        for s in thin_solids:
            p1, p2 = s["p1"], s["p2"]
            u1, v1 = (p1[0], p1[1]) if axis == 0 else (p1[1], p1[0])
            u2, v2 = (p2[0], p2[1]) if axis == 0 else (p2[1], p2[0])
            if abs(v2 - v1) <= 0.25 and abs(u2 - u1) >= 3.5:
                dim_lines.append((0.5 * (v1 + v2), min(u1, u2), max(u1, u2)))
            elif abs(u2 - u1) <= 0.25 and abs(v2 - v1) >= 3.0:
                ext_lines.append((0.5 * (u1 + u2), min(v1, v2), max(v1, v2)))

        if not dim_lines:
            continue

        # 收集同向候选线性主尺寸
        cands: list[dict[str, Any]] = []
        for sp in graphic_dim_spans:
            if sp["size_pt"] <= 6.8:
                continue
            cx, cy = sp["center"]
            if in_gdt_or_datum_box_fn(cx, cy):
                continue
            ux, uy = sp["dir"]
            dn = math.hypot(ux, uy) or 1.0
            dir_u = abs(ux / dn) if axis == 0 else abs(uy / dn)
            if dir_u < 0.9:
                continue
            if _is_ref_or_boxed(sp):
                continue
            m_val = linear_val_re.match(sp["stripped"])
            if not m_val:
                continue
            val = float(m_val.group(1))
            if val <= 0.0:
                continue
            cu, cv = (cx, cy) if axis == 0 else (cy, cx)

            # 匹配最近的承托尺寸线
            best_dl = None
            best_score = 1e9
            for dv, du0, du1 in dim_lines:
                perp_d = abs(dv - cv)
                if perp_d > 4.8:
                    continue
                if not (du0 - 1.8 <= cu <= du1 + 1.8):
                    continue
                # 优先选择文字阅读底侧的尺寸线（水平：dv <= cv；竖直旋转90°：dv >= cv）
                prefer_penalty = 0.0
                if axis == 0 and dv > cv + 1.0:
                    prefer_penalty = 2.0
                elif axis == 1 and dv < cv - 1.0:
                    prefer_penalty = 2.0
                score = perp_d + prefer_penalty
                if score < best_score:
                    best_score = score
                    best_dl = (dv, du0, du1)
            if best_dl is None:
                continue

            row_v = best_dl[0]
            # 合并同一高度上相连的尺寸线得到连续支撑区间
            same_row_segs = sorted(
                [(du0, du1) for dv, du0, du1 in dim_lines if abs(dv - row_v) <= 0.45],
                key=lambda seg: seg[0],
            )
            merged_sups: list[list[float]] = []
            for du0, du1 in same_row_segs:
                if merged_sups and du0 <= merged_sups[-1][1] + 1.0:
                    merged_sups[-1][1] = max(merged_sups[-1][1], du1)
                else:
                    merged_sups.append([du0, du1])
            sup_u0, sup_u1 = best_dl[1], best_dl[2]
            for mu0, mu1 in merged_sups:
                if mu0 - 0.1 <= best_dl[1] and best_dl[2] <= mu1 + 0.1:
                    sup_u0, sup_u1 = mu0, mu1
                    break

            cands.append({
                "sp": sp,
                "val": val,
                "cu": cu,
                "cv": cv,
                "row_v": row_v,
                "sup": (sup_u0, sup_u1),
                "u0": None,
                "u1": None,
            })

        if len(cands) < 3:
            continue

        # 按 row_v 聚类成平行尺寸排
        cands.sort(key=lambda c: c["row_v"])
        rows: list[list[dict[str, Any]]] = []
        for c in cands:
            if rows and abs(c["row_v"] - rows[-1][0]["row_v"]) <= 1.8:
                rows[-1].append(c)
            else:
                rows.append([c])

        # 在每一排内利用穿过尺寸线的细实线尺寸界线精确裁定各尺寸跨度
        for row in rows:
            avg_v = sum(c["row_v"] for c in row) / len(row)
            # 按连续支撑区间分组解析（避免把同一高度不相连的两个远距离尺寸混在一起）
            sup_groups: dict[tuple[float, float], list[dict[str, Any]]] = {}
            for c in row:
                key_sup = (round(c["sup"][0], 2), round(c["sup"][1], 2))
                sup_groups.setdefault(key_sup, []).append(c)

            for (su0, su1), grp in sup_groups.items():
                raw_ext = sorted(
                    eu for eu, ev0, ev1 in ext_lines
                    if (su0 - 0.6 <= eu <= su1 + 0.6) and (ev0 - 0.6 <= avg_v <= ev1 + 0.6)
                )
                ext_us: list[float] = []
                for eu in raw_ext:
                    if ext_us and abs(eu - ext_us[-1]) <= 0.35:
                        ext_us[-1] = 0.5 * (ext_us[-1] + eu)
                    else:
                        ext_us.append(eu)

                if len(grp) == 1:
                    c0 = grp[0]
                    if len(ext_us) >= 2 and abs(ext_us[0] - su0) <= 6.0 and abs(ext_us[-1] - su1) <= 6.0:
                        c0["u0"], c0["u1"] = ext_us[0], ext_us[-1]
                    elif len(ext_us) == 2:
                        c0["u0"], c0["u1"] = ext_us[0], ext_us[1]
                    else:
                        c0["u0"], c0["u1"] = su0, su1
                    continue

                if len(ext_us) >= len(grp) + 1:
                    intervals = [(ext_us[k], ext_us[k + 1]) for k in range(len(ext_us) - 1)]
                    used_iv: set[int] = set()
                    # 首轮：数字中心明确位于区间内部
                    for c in grp:
                        inside_idx = [
                            idx for idx, (a, b) in enumerate(intervals)
                            if idx not in used_iv and (a - 0.3 <= c["cu"] <= b + 0.3)
                        ]
                        if inside_idx:
                            best_i = min(inside_idx, key=lambda idx: intervals[idx][1] - intervals[idx][0])
                            used_iv.add(best_i)
                            c["u0"], c["u1"] = intervals[best_i]
                    # 次轮：外移窄尺寸就近匹配剩余窄区间
                    for c in grp:
                        if c["u0"] is not None:
                            continue
                        rem_idx = [
                            idx for idx, (a, b) in enumerate(intervals)
                            if idx not in used_iv and (b - a) <= 20.0
                        ]
                        if rem_idx:
                            best_i = min(
                                rem_idx,
                                key=lambda idx: min(abs(c["cu"] - intervals[idx][0]), abs(c["cu"] - intervals[idx][1])),
                            )
                            near_d = min(abs(c["cu"] - intervals[best_i][0]), abs(c["cu"] - intervals[best_i][1]))
                            if near_d <= 16.0:
                                used_iv.add(best_i)
                                c["u0"], c["u1"] = intervals[best_i]
                for c in grp:
                    if c["u0"] is None:
                        c["u0"], c["u1"] = su0, su1

        # 检查分段链与平行总尺寸是否构成封闭尺寸链
        row_avgs = [sum(c["row_v"] for c in r) / len(r) for r in rows]
        for r_idx, row in enumerate(rows):
            if len(row) < 2:
                continue
            r_sorted = sorted(row, key=lambda c: (c["u0"], c["u1"]))
            n_r = len(r_sorted)
            for i in range(n_r):
                chain = [r_sorted[i]]
                for j in range(i + 1, n_r):
                    prev = chain[-1]
                    nxt = r_sorted[j]
                    if abs(nxt["u0"] - prev["u1"]) <= 2.5 and nxt["u1"] > prev["u1"] + 0.5:
                        chain.append(nxt)
                    else:
                        break
                    if len(chain) < 2:
                        continue
                    chain_sum = sum(it["val"] for it in chain)
                    chain_u0 = chain[0]["u0"]
                    chain_u1 = chain[-1]["u1"]
                    tol_sum = max(0.05, 1e-3 * chain_sum)
                    for o_idx, o_row in enumerate(rows):
                        if o_idx == r_idx or abs(row_avgs[o_idx] - row_avgs[r_idx]) < 4.0:
                            continue
                        for ov in o_row:
                            if ov["val"] < 5.0:
                                continue
                            if abs(ov["val"] - chain_sum) > tol_sum:
                                continue
                            if abs(ov["u0"] - chain_u0) <= 3.0 and abs(ov["u1"] - chain_u1) <= 3.0:
                                dedup_key = (axis, round(chain_u0, 1), round(chain_u1, 1), round(ov["val"], 2))
                                if dedup_key in reported_keys:
                                    continue
                                reported_keys.add(dedup_key)
                                chain_txt = "+".join(it["sp"]["stripped"] for it in chain)
                                seg_dir_name = "水平" if axis == 0 else "竖直"
                                issues.append(_make_issue(
                                    "CLOSED_DIM_CHAIN",
                                    "ERROR",
                                    "standard",
                                    f"{seg_dir_name}方向存在封闭尺寸链：{chain_txt} = {chain_sum:g} 与平行总尺寸 '{ov['sp']['stripped']}' 完全封闭",
                                    bbox_mm=ov["sp"]["bbox"],
                                    suggestion="按 GB/T 4458.4 必须留空一个非关键过渡段不标（或将其改为带圆括号参考尺寸），形成开链",
                                ))

    return issues


def _import_image_audit():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import gb_image_audit
    return gb_image_audit


def audit_pdf(pdf_path: str, tiles_dir: str | Path | None = None) -> dict[str, Any]:
    """对导出的矢量 PDF（或扫描件 PDF）执行完整 GB/T 国标审图与碰撞检测，返回结构化报告字典。"""
    if pymupdf is None:
        raise RuntimeError("缺少可选依赖 PyMuPDF（pymupdf），无法执行 PDF 离线审图")
    path = Path(pdf_path).resolve()
    doc = pymupdf.open(str(path))
    if len(doc) == 0:
        return {
            "file": str(path),
            "file_type": "pdf",
            "summary": {"errors": 1, "warnings": 0, "infos": 0, "pages": 0, "passed": False},
            "issues": [_make_issue("EMPTY_PDF", "ERROR", "layout", "PDF 文件没有任何页面")],
        }

    issues: list[dict[str, Any]] = []
    first_w_mm, first_h_mm, first_fmt = 0.0, 0.0, "CUSTOM"
    agg_stats = Counter()

    for page_idx, page in enumerate(doc):
        w_mm = round(float(page.rect.width) * PT_TO_MM, 2)
        h_mm = round(float(page.rect.height) * PT_TO_MM, 2)
        sheet_fmt, fallback_rect = _detect_sheet_format(w_mm, h_mm)
        if page_idx == 0:
            first_w_mm, first_h_mm, first_fmt = w_mm, h_mm, sheet_fmt

        spans, segments, white_masks, draw_colors_bad = _extract_pdf_primitives(page, w_mm, h_mm)
        if page_idx == 0 and len(spans) == 0 and len(segments) <= 15 and len(page.get_images()) > 0:
            doc.close()
            return _import_image_audit().audit_image(str(path), tiles_dir=tiles_dir, page_index=0)
        inner_rect = _detect_inner_rect(segments, w_mm, h_mm, fallback_rect)

        page_issues: list[dict[str, Any]] = []
        page_issues.extend(_check_text_overlaps(spans))
        page_issues.extend(_check_text_line_collisions(spans, segments, white_masks, w_mm, h_mm))
        r_issues, r_stats = _check_roughness_and_text_dir(spans, segments, w_mm, h_mm)
        page_issues.extend(r_issues)
        page_issues.extend(_check_gb_syntax_and_standards(spans))
        l_issues, l_stats = _check_linetypes_and_hatch(segments, draw_colors_bad, w_mm, h_mm)
        page_issues.extend(l_issues)
        page_issues.extend(
            _check_section_island_connectivity(
                segments,
                spans,
                inner_rect,
                w_mm,
                h_mm,
            )
        )
        page_issues.extend(_check_border_and_fonts(page, spans, segments, inner_rect, w_mm, h_mm))
        page_issues.extend(_check_projection_symbol(page, segments, inner_rect, w_mm, h_mm))
        page_issues.extend(_check_semantic_consistency(spans, segments, inner_rect=inner_rect, w_mm=w_mm))
        page_issues.extend(_check_annotation_ergonomics(spans, segments, inner_rect, w_mm, h_mm, sheet_fmt))

        for it in page_issues:
            it["page"] = page_idx + 1
            issues.append(it)

        agg_stats["text_spans"] += len(spans)
        agg_stats["vector_segments"] += len(segments)
        agg_stats["white_masks"] += len(white_masks)
        for k, v in {**r_stats, **l_stats}.items():
            if isinstance(v, (int, float)):
                if k.startswith("median_"):
                    if page_idx == 0:
                        agg_stats[k] = v
                else:
                    agg_stats[k] += v

    n_pages = len(doc)
    doc.close()

    n_err = sum(1 for it in issues if it["severity"] == "ERROR")
    n_warn = sum(1 for it in issues if it["severity"] == "WARN")
    n_info = sum(1 for it in issues if it["severity"] == "INFO")

    return {
        "file": str(path),
        "file_type": "pdf",
        "page_size_mm": [first_w_mm, first_h_mm],
        "sheet_format": first_fmt,
        "summary": {
            "errors": n_err,
            "warnings": n_warn,
            "infos": n_info,
            "pages": n_pages,
            "passed": n_err == 0,
            "stats": dict(agg_stats),
        },
        "issues": issues,
    }


def _open_dxf_doc(path: Path):
    """打开 DXF：ezdxf 可用时优先，缺失时回落到零依赖 ASCII 读取器（两者实体接口一致）。"""
    if ezdxf is not None:
        return ezdxf.readfile(str(path))
    import gb_dxf_reader
    return gb_dxf_reader.readfile(str(path))


def _polyline_pts(ent) -> list[tuple[float, float]]:
    """POLYLINE 顶点坐标，兼容 ezdxf(vertices) 与零依赖读取器(dxf.points)。"""
    verts = getattr(ent, "vertices", None)
    if verts:
        return [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in verts]
    pts = getattr(getattr(ent, "dxf", None), "points", None) or []
    return [(float(p[0]), float(p[1])) for p in pts if len(p) >= 2]


def audit_dxf(dxf_path: str) -> dict[str, Any]:
    """对 DXF 工程图执行图层分层、重复线段、退化图元、文字倒置/重叠及粗糙度规范检查。"""
    path = Path(dxf_path).resolve()
    doc = _open_dxf_doc(path)
    msp = doc.modelspace()

    layers = Counter()
    entity_types = Counter()
    line_sigs = Counter()
    zero_len_count = 0
    hatch_count = 0
    bad_hatch_angles = []
    text_items = []
    issues: list[dict[str, Any]] = []
    zero_pts: list[tuple[float, float]] = []
    geo_xs: list[float] = []
    geo_ys: list[float] = []

    for ent in iter_flat_entities(msp):
        etype = ent.dxftype()

        layer = str(getattr(ent.dxf, "layer", "0"))
        layers[layer] += 1
        entity_types[etype] += 1

        if etype == "LINE":
            x1, y1 = float(ent.dxf.start.x), float(ent.dxf.start.y)
            x2, y2 = float(ent.dxf.end.x), float(ent.dxf.end.y)
            dist = math.hypot(x2 - x1, y2 - y1)
            geo_xs.extend((x1, x2))
            geo_ys.extend((y1, y2))
            if dist < 1e-4:
                zero_len_count += 1
                zero_pts.append((x1, y1))
            else:
                p_a = (round(x1, 2), round(y1, 2))
                p_b = (round(x2, 2), round(y2, 2))
                sig = (layer, min(p_a, p_b), max(p_a, p_b))
                line_sigs[sig] += 1

        elif etype in ("TEXT", "MTEXT"):
            try:
                raw_txt = ent.plain_text() if etype == "MTEXT" else str(ent.dxf.text)
            except Exception:
                raw_txt = str(getattr(ent.dxf, "text", ""))
            txt = raw_txt.strip()
            if not txt:
                continue
            ins = getattr(ent.dxf, "insert", None)
            ix = float(ins.x) if ins is not None else 0.0
            iy = float(ins.y) if ins is not None else 0.0
            rot = float(getattr(ent.dxf, "rotation", 0.0)) % 360.0
            h_txt = float(getattr(ent.dxf, "height", getattr(ent.dxf, "char_height", 3.5)) or 3.5)
            w_est = sum(h_txt * (0.86 if ord(ch) > 127 else 0.45) for ch in txt)
            pad = 0.22 * h_txt
            # 按旋转角度计算真实轴对齐包围盒（避免竖排文字旋转后估算失真）
            rad_r = math.radians(rot)
            cr, sr = math.cos(rad_r), math.sin(rad_r)
            local_corners = [(0.0, 0.0), (w_est, 0.0), (w_est, h_txt), (0.0, h_txt)]
            rot_pts = [(ix + lx * cr - ly * sr, iy + lx * sr + ly * cr) for lx, ly in local_corners]
            bx0 = min(p[0] for p in rot_pts)
            by0 = min(p[1] for p in rot_pts)
            bx1 = max(p[0] for p in rot_pts)
            by1 = max(p[1] for p in rot_pts)
            geo_xs.extend((bx0, bx1))
            geo_ys.extend((by0, by1))
            text_items.append({
                "text": txt,
                "layer": layer,
                "bbox": (bx0 + pad, by0 + pad, max(bx0 + pad + 0.8, bx1 - pad), max(by0 + pad + 0.8, by1 - pad)),
                "raw_bbox": (bx0, by0, bx1, by1),
                "center": (0.5 * (bx0 + bx1), 0.5 * (by0 + by1)),
                "rot": rot,
            })
            if 95.0 < rot <= 265.0:
                issues.append(_make_issue(
                    "DXF_TEXT_INVERTED",
                    "ERROR",
                    "roughness",
                    f"DXF 文字旋转角倒置 ({rot:.1f}°)：'{txt}'",
                    bbox_mm=(ix, iy, ix + w_est, iy + h_txt),
                    suggestion="旋转角应保持在 [-90°, 90°] 范围内",
                ))
            if "其余" in txt:
                issues.append(_make_issue(
                    "ROUGHNESS_OLD_STANDARD",
                    "WARN",
                    "roughness",
                    f"DXF 含旧版“其余”注法：'{txt}'",
                    bbox_mm=(ix, iy, ix + w_est, iy + h_txt),
                    suggestion="建议按 GB/T 131-2006 改用标题栏上方集中表面结构符号",
                ))
            issues.extend(_check_shared_text_syntax(txt, (ix, iy, ix + w_est, iy + h_txt)))
            if RA_NUM_ONLY_RE.match(txt) and ("ROUGH" in layer.upper() or "粗糙" in layer):
                issues.append(_make_issue(
                    "ROUGHNESS_MISSING_RA",
                    "ERROR",
                    "roughness",
                    f"DXF 粗糙度图层文字漏写 'Ra'：'{txt}'",
                    bbox_mm=(ix, iy, ix + w_est, iy + h_txt),
                    suggestion=f"应写为 'Ra {txt}'",
                ))

        elif etype == "LWPOLYLINE":
            try:
                pts_b = list(ent.get_points("xyb"))
                if any(abs(float(p[2])) > 1e-6 for p in pts_b):
                    entity_types["LWPOLYLINE_BULGE"] += 1
            except Exception:
                pass

        elif etype == "ELLIPSE":
            entity_types["ELLIPSE_CURVE"] += 1

        elif etype == "HATCH":
            hatch_count += 1
            ang = float(getattr(ent.dxf, "pattern_angle", 45.0)) % 180.0
            if min(abs(ang - s) for s in (0.0, 30.0, 45.0, 60.0, 90.0, 120.0, 135.0, 150.0)) > 4.0:
                bad_hatch_angles.append(ang)

        elif etype == "DIMENSION":
            dim_txt = str(getattr(ent.dxf, "text", "") or "").strip()
            if dim_txt and dim_txt != "<>":
                mp = getattr(ent.dxf, "text_midpoint", None)
                mx = float(mp.x) if mp is not None else 0.0
                my = float(mp.y) if mp is not None else 0.0
                issues.extend(_check_shared_text_syntax(dim_txt, (mx - 6.0, my - 3.0, mx + 6.0, my + 3.0)))

    # 1. 单图层堆砌检测
    if len(layers) <= 1 and sum(layers.values()) >= 8:
        only_layer = next(iter(layers.keys()), "0")
        issues.append(_make_issue(
            "DXF_SINGLE_LAYER",
            "WARN",
            "linetype",
            f"DXF 全部 {sum(layers.values())} 个图元均堆放在单一图层 '{only_layer}' 中，未按粗实线/细实线/中心线/虚线分层",
            suggestion="在渲染前通过 layer_styles 显式映射或分图层整理",
            bbox_mm=(min(geo_xs), min(geo_ys), max(geo_xs), max(geo_ys)) if geo_xs and geo_ys else None,
        ))

    # 2. 中心线图层缺失提示
    layer_names_up = " ".join(layers.keys()).upper()
    if not any(k in layer_names_up for k in ("CENTER", "AXIS", "中心", "轴")):
        issues.append(_make_issue(
            "DXF_MISSING_CENTERLINE_LAYER",
            "INFO",
            "linetype",
            "DXF 图层名称中未检测到中心线层（如 CENTER/中心线层），载入时需手动补充中心线",
        ))

    # 3. 退化零长度线 & 重合线
    _pad = 2.0
    if zero_len_count > 0:
        _zb = None
        if zero_pts:
            zx, zy = zero_pts[0]
            _zb = (zx - _pad, zy - _pad, zx + _pad, zy + _pad)
        issues.append(_make_issue(
            "DXF_ZERO_LENGTH",
            "WARN",
            "linetype",
            f"检测到 {zero_len_count} 条零长度退化线段",
            bbox_mm=_zb,
        ))
    dup_lines = sum(1 for c in line_sigs.values() if c > 1)
    if dup_lines > 0:
        _db = None
        for _sig, _cnt in line_sigs.items():
            if _cnt > 1:
                (_x0, _y0), (_x1, _y1) = _sig[1], _sig[2]
                _db = (min(_x0, _x1) - _pad, min(_y0, _y1) - _pad,
                       max(_x0, _x1) + _pad, max(_y0, _y1) + _pad)
                break
        issues.append(_make_issue(
            "DXF_DUPLICATE_LINE",
            "WARN",
            "linetype",
            f"检测到 {dup_lines} 组完全重合的重复线段",
            suggestion="清理重复实体，避免激光打印或描线时线宽加粗发虚",
            bbox_mm=_db,
        ))

    # 4. DXF 文本重叠估算
    for i in range(len(text_items)):
        for j in range(i + 1, len(text_items)):
            inter = _rect_intersect(text_items[i]["bbox"], text_items[j]["bbox"])
            if inter is not None and _rect_area(inter) > 1.0:
                issues.append(_make_issue(
                    "DXF_TEXT_OVERLAP",
                    "WARN",
                    "collision",
                    f"DXF 文字估算包围盒重叠：'{text_items[i]['text']}' 与 '{text_items[j]['text']}'",
                    bbox_mm=inter,
                ))

    if bad_hatch_angles:
        issues.append(_make_issue(
            "HATCH_ANGLE",
            "WARN",
            "hatch",
            f"检测到 {len(bad_hatch_angles)} 个非标准角度 HATCH 填充（{bad_hatch_angles[:3]}）",
        ))

    # 5. DXF 材料牌号与铸件工艺一致性 & 盲螺孔底深校验
    issues.extend(_check_material_process_conflict(
        [(it["text"], it["raw_bbox"]) for it in text_items],
        dxf_layers=[it.get("layer", "0") for it in text_items],
    ))
    issues.extend(_check_thread_depth_conflict([
        {"text": it["text"], "center": it["center"], "bbox": it["raw_bbox"]}
        for it in text_items
    ]))

    n_err = sum(1 for it in issues if it["severity"] == "ERROR")
    n_warn = sum(1 for it in issues if it["severity"] == "WARN")
    n_info = sum(1 for it in issues if it["severity"] == "INFO")

    return {
        "file": str(path),
        "file_type": "dxf",
        "summary": {
            "errors": n_err,
            "warnings": n_warn,
            "infos": n_info,
            "passed": n_err == 0,
            "stats": {
                "total_entities": sum(entity_types.values()),
                "layers": dict(layers),
                "entity_types": dict(entity_types),
                "hatch_count": hatch_count,
                "duplicate_lines": dup_lines,
                "zero_length_lines": zero_len_count,
            },
        },
        "issues": issues,
    }


def audit_file(file_path: str, tiles_dir: str | Path | None = None) -> dict[str, Any]:
    ext = Path(file_path).suffix.lower()
    if ext == ".pdf":
        return audit_pdf(file_path, tiles_dir=tiles_dir)
    if ext in (".dxf",):
        return audit_dxf(file_path)
    img_mod = _import_image_audit()
    if ext in img_mod.IMAGE_EXTENSIONS:
        return img_mod.audit_image(file_path, tiles_dir=tiles_dir)
    raise ValueError(
        f"不支持的文件格式 '{ext}'；支持 .pdf、.dxf 与常见图纸图片格式 {', '.join(img_mod.IMAGE_EXTENSIONS)}"
    )


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int], pad: int = 2) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def _resolve_issue_pixel_box(
    it: dict[str, Any],
    w_px: int,
    h_px: int,
    *,
    mm_bounds: tuple[float, float, float, float] | None = None,
    mm_y_up: bool = True,
) -> tuple[int, int, int, int] | None:
    """按 bbox_mm -> bbox_norm -> bbox_px 优先级将 issue 框换算为图像像素坐标 (x0, y0, x1, y1)。"""
    bb = it.get("bbox_mm")
    if bb and len(bb) == 4 and mm_bounds is not None:
        xmin, ymin, xmax, ymax = mm_bounds
        span_x = max(1e-6, xmax - xmin)
        span_y = max(1e-6, ymax - ymin)
        px_per_mm_x = w_px / span_x
        px_per_mm_y = h_px / span_y
        pad_mm = 1.2
        x0 = max(0, int((float(bb[0]) - xmin - pad_mm) * px_per_mm_x))
        x1 = min(w_px - 1, int((float(bb[2]) - xmin + pad_mm) * px_per_mm_x))
        if mm_y_up:
            y0 = max(0, int((ymax - float(bb[3]) - pad_mm) * px_per_mm_y))
            y1 = min(h_px - 1, int((ymax - float(bb[1]) + pad_mm) * px_per_mm_y))
        else:
            y0 = max(0, int((float(bb[1]) - ymin - pad_mm) * px_per_mm_y))
            y1 = min(h_px - 1, int((float(bb[3]) - ymin + pad_mm) * px_per_mm_y))
    else:
        bn = it.get("bbox_norm")
        bp = it.get("bbox_px")
        if bn and len(bn) == 4:
            x0 = max(2, int(round(float(bn[0]) * w_px)))
            y0 = max(2, int(round(float(bn[1]) * h_px)))
            x1 = min(w_px - 2, int(round(float(bn[2]) * w_px)))
            y1 = min(h_px - 2, int(round(float(bn[3]) * h_px)))
        elif bp and len(bp) == 4:
            x0 = max(2, int(round(float(bp[0]))))
            y0 = max(2, int(round(float(bp[1]))))
            x1 = min(w_px - 2, int(round(float(bp[2]))))
            y1 = min(h_px - 2, int(round(float(bp[3]))))
        else:
            return None

    if x1 <= x0:
        x1 = min(w_px - 2, x0 + 14)
    if y1 <= y0:
        y1 = min(h_px - 2, y0 + 14)
    return (x0, y0, x1, y1)


def _draw_overlay_boxes_on_image(
    img: Image.Image,
    items: list[tuple[int, dict[str, Any], tuple[int, int, int, int]]],
    *,
    lang: str = "zh",
    font_size: int = 18,
) -> Image.Image:
    """在图像上绘制红/橙/蓝问题框与防重叠中文/双语标签（含 2px 牵引连线）。"""
    draw = ImageDraw.Draw(img)
    w_px, h_px = img.size
    color_map = {
        "ERROR": (220, 38, 38),
        "WARN": (234, 88, 12),
        "INFO": (37, 99, 235),
    }

    try:
        overlay_fp = find_gb_font_path("overlay")
        if overlay_fp is not None:
            font = ImageFont.truetype(str(overlay_fp), size=max(15, int(font_size)))
        else:
            font = ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()

    issue_boxes = [box for _, _, box in items]
    placed_pills: list[tuple[int, int, int, int]] = []
    pad_x, pad_y = 6, 3

    for idx, it, box in items:
        x0, y0, x1, y1 = box
        col = color_map.get(str(it.get("severity", "WARN")).upper(), (220, 38, 38))
        draw.rectangle([x0, y0, x1, y1], outline=col, width=3)

        suffix = str(it.get("label_suffix") or "").strip()
        tag = f"#{idx} {format_rule_label(str(it.get('code', '')), lang=lang)}" + (f" ({suffix})" if suffix else "")
        tb = draw.textbbox((0, 0), tag, font=font)
        tw = max(1, tb[2] - tb[0])
        th = max(1, tb[3] - tb[1])
        pw = tw + pad_x * 2
        ph = th + pad_y * 2
        step_y = ph + 4

        # 候补放置位：正上方 -> 右侧齐顶 -> 正下方 -> 右侧上下错层 -> 左侧齐顶 -> 正上方错层
        candidates: list[tuple[int, int]] = [
            (x0, y0 - ph - 2),
            (x1 + 6, y0),
            (x0, y1 + 2),
            (x1 + 6, y0 - step_y),
            (x1 + 6, y0 + step_y),
            (x1 + 6, y0 + 2 * step_y),
            (x1 + 6, y0 - 2 * step_y),
            (x0 - pw - 6, y0),
            (x0, y0 - ph - 2 - step_y),
            (x0, y1 + 2 + step_y),
        ]

        chosen: tuple[int, int, int, int] | None = None
        fallback_non_pill: tuple[int, int, int, int] | None = None
        for cx, cy in candidates:
            px0 = max(2, min(w_px - pw - 2, cx))
            py0 = max(2, min(h_px - ph - 2, cy))
            rect = (px0, py0, px0 + pw, py0 + ph)
            if any(_rects_overlap(rect, p, pad=2) for p in placed_pills):
                continue
            if fallback_non_pill is None:
                fallback_non_pill = rect
            if not any(_rects_overlap(rect, ib, pad=1) for ib in issue_boxes if ib != box):
                chosen = rect
                break

        if chosen is None:
            chosen = fallback_non_pill or (
                max(2, min(w_px - pw - 2, x0)),
                max(2, min(h_px - ph - 2, y0 - ph - 2)),
                max(2, min(w_px - pw - 2, x0)) + pw,
                max(2, min(h_px - ph - 2, y0 - ph - 2)) + ph,
            )

        placed_pills.append(chosen)
        px0, py0, px1, py1 = chosen
        # 若标签移到了问题框右侧/下方较远处，绘制 2px 牵引连线保持对应关系
        if px0 > x1 + 3 or py0 > y1 + 3 or py1 < y0 - 3 or px1 < x0 - 3:
            ax = min(max(int(0.5 * (px0 + px1)), x0), x1)
            ay = min(max(int(0.5 * (py0 + py1)), y0), y1)
            bx = min(max(ax, px0), px1)
            by = min(max(ay, py0), py1)
            draw.line([(ax, ay), (bx, by)], fill=col, width=2)

        draw.rectangle([px0, py0, px1, py1], fill=col)
        draw.text((px0 + pad_x - tb[0], py0 + pad_y - tb[1]), tag, fill=(255, 255, 255), font=font)

    return img


def render_audit_overlay(
    pdf_path: str,
    report: dict[str, Any],
    out_png_path: str,
    dpi: int = 200,
    page_index: int | None = None,
    lang: str = "zh",
) -> str:
    """将审图检出结果用红/橙/蓝框与双语标签绘制到 PDF 渲染图上（支持 bbox_mm 与外部 bbox_norm/bbox_px 合并）。"""
    doc = pymupdf.open(str(Path(pdf_path).resolve()))
    issues_all = report.get("issues", [])
    if page_index is None:
        first_page = next(
            (
                int(it.get("page", 1)) - 1
                for it in issues_all
                if it.get("bbox_mm") or it.get("bbox_norm") or it.get("bbox_px")
            ),
            0,
        )
        page_index = max(0, min(len(doc) - 1, first_page))
    page = doc[page_index]
    w_mm = float(page.rect.width) * PT_TO_MM
    h_mm = float(page.rect.height) * PT_TO_MM

    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    doc.close()

    target_page_no = page_index + 1
    page_items: list[tuple[int, dict[str, Any], tuple[int, int, int, int]]] = []
    for idx, it in enumerate(issues_all, start=1):
        if int(it.get("page", 1)) != target_page_no:
            continue
        box = _resolve_issue_pixel_box(
            it,
            pix.width,
            pix.height,
            mm_bounds=(0.0, 0.0, w_mm, h_mm),
            mm_y_up=True,
        )
        if box is not None:
            page_items.append((idx, it, box))

    _draw_overlay_boxes_on_image(
        img,
        page_items,
        lang=lang,
        font_size=max(15, int(dpi * 0.085)),
    )

    out = Path(out_png_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out))
    return str(out)


def render_dxf_audit_overlay(
    dxf_path: str,
    report: dict[str, Any],
    out_png_path: str,
    dpi: int = 200,
    lang: str = "zh",
) -> str:
    """将 DXF 审图检出结果（含外部 --issues-json 视觉项）绘制为带红/橙/蓝框的 PNG 批注图。"""
    import io
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import LineCollection
    from matplotlib.figure import Figure
    from matplotlib.font_manager import FontProperties

    path = Path(dxf_path).resolve()
    doc = _open_dxf_doc(path)
    msp = doc.modelspace()

    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    texts: list[tuple[str, float, float, float, float]] = []
    all_pts: list[tuple[float, float]] = []

    def _add_pt(x: float, y: float) -> bool:
        if math.isfinite(x) and math.isfinite(y):
            all_pts.append((x, y))
            return True
        return False

    def _add_seg(x1: float, y1: float, x2: float, y2: float) -> None:
        if _add_pt(x1, y1) and _add_pt(x2, y2):
            segments.append(((x1, y1), (x2, y2)))

    for ent in iter_flat_entities(msp):
        etype = ent.dxftype()
        if etype == "LINE":
            _add_seg(float(ent.dxf.start.x), float(ent.dxf.start.y), float(ent.dxf.end.x), float(ent.dxf.end.y))
        elif etype in ("LWPOLYLINE", "POLYLINE"):
            try:
                pts_raw = (
                    [(float(p[0]), float(p[1])) for p in ent.get_points("xy")]
                    if etype == "LWPOLYLINE"
                    else _polyline_pts(ent)
                )
            except Exception:
                pts_raw = []
            if len(pts_raw) >= 2:
                for i in range(len(pts_raw) - 1):
                    _add_seg(pts_raw[i][0], pts_raw[i][1], pts_raw[i + 1][0], pts_raw[i + 1][1])
                if bool(getattr(ent, "closed", False)):
                    _add_seg(pts_raw[-1][0], pts_raw[-1][1], pts_raw[0][0], pts_raw[0][1])
            elif len(pts_raw) == 1:
                _add_pt(pts_raw[0][0], pts_raw[0][1])
        elif etype == "CIRCLE":
            cx, cy = float(ent.dxf.center.x), float(ent.dxf.center.y)
            r = float(ent.dxf.radius)
            if math.isfinite(r) and r > 0.0:
                n_seg = 64
                pts_c = [
                    (cx + r * math.cos(2.0 * math.pi * k / n_seg), cy + r * math.sin(2.0 * math.pi * k / n_seg))
                    for k in range(n_seg + 1)
                ]
                for i in range(n_seg):
                    _add_seg(pts_c[i][0], pts_c[i][1], pts_c[i + 1][0], pts_c[i + 1][1])
        elif etype == "ARC":
            cx, cy = float(ent.dxf.center.x), float(ent.dxf.center.y)
            r = float(ent.dxf.radius)
            a0 = float(ent.dxf.start_angle)
            a1 = float(ent.dxf.end_angle)
            if a1 <= a0:
                a1 += 360.0
            if math.isfinite(r) and r > 0.0:
                n_seg = max(12, int(math.ceil((a1 - a0) / 6.0)))
                pts_a = [
                    (
                        cx + r * math.cos(math.radians(a0 + (a1 - a0) * k / n_seg)),
                        cy + r * math.sin(math.radians(a0 + (a1 - a0) * k / n_seg)),
                    )
                    for k in range(n_seg + 1)
                ]
                for i in range(n_seg):
                    _add_seg(pts_a[i][0], pts_a[i][1], pts_a[i + 1][0], pts_a[i + 1][1])
        elif etype in ("ELLIPSE", "SPLINE"):
            try:
                pts_f = [(float(p.x), float(p.y)) for p in ent.flattening(0.5)]
                for i in range(len(pts_f) - 1):
                    _add_seg(pts_f[i][0], pts_f[i][1], pts_f[i + 1][0], pts_f[i + 1][1])
            except Exception:
                pass
        elif etype in ("TEXT", "MTEXT"):
            try:
                raw_txt = ent.plain_text() if etype == "MTEXT" else str(ent.dxf.text)
            except Exception:
                raw_txt = str(getattr(ent.dxf, "text", ""))
            txt = raw_txt.strip()
            if not txt:
                continue
            ins = getattr(ent.dxf, "insert", None)
            ix = float(ins.x) if ins is not None else 0.0
            iy = float(ins.y) if ins is not None else 0.0
            rot = float(getattr(ent.dxf, "rotation", 0.0)) % 360.0
            h_txt = float(getattr(ent.dxf, "height", getattr(ent.dxf, "char_height", 3.5)) or 3.5)
            if _add_pt(ix, iy):
                texts.append((txt, ix, iy, rot, h_txt))

    issues_all = report.get("issues", [])
    for it in issues_all:
        bb = it.get("bbox_mm")
        if bb and len(bb) == 4:
            _add_pt(float(bb[0]), float(bb[1]))
            _add_pt(float(bb[2]), float(bb[3]))

    if all_pts:
        min_x = min(p[0] for p in all_pts)
        max_x = max(p[0] for p in all_pts)
        min_y = min(p[1] for p in all_pts)
        max_y = max(p[1] for p in all_pts)
    else:
        min_x, min_y, max_x, max_y = 0.0, 0.0, 297.0, 210.0

    span_x = max(20.0, max_x - min_x)
    span_y = max(20.0, max_y - min_y)
    pad_x_mm = max(4.0, span_x * 0.03)
    pad_y_mm = max(4.0, span_y * 0.03)
    xmin_p = min_x - pad_x_mm
    xmax_p = max_x + pad_x_mm
    ymin_p = min_y - pad_y_mm
    ymax_p = max_y + pad_y_mm
    view_w = max(1e-3, xmax_p - xmin_p)
    view_h = max(1e-3, ymax_p - ymin_p)

    if view_w >= view_h:
        w_px = 2200
        h_px = max(900, int(round(w_px * (view_h / view_w))))
    else:
        h_px = 2200
        w_px = max(900, int(round(h_px * (view_w / view_h))))

    fig = Figure(figsize=(w_px / dpi, h_px / dpi), dpi=dpi, facecolor="white")
    ax = fig.add_axes([0.0, 0.0, 1.0, 1.0], facecolor="white")
    ax.set_xlim(xmin_p, xmax_p)
    ax.set_ylim(ymin_p, ymax_p)
    ax.axis("off")

    if segments:
        ax.add_collection(LineCollection(segments, colors="#111827", linewidths=0.9))

    draw_fp = find_gb_font_path("drawing")
    font_prop = FontProperties(fname=str(draw_fp)) if draw_fp is not None else None
    px_per_mm_y = h_px / view_h
    for txt, ix, iy, rot, h_txt in texts:
        pt_size = max(5.0, min(22.0, h_txt * px_per_mm_y * (72.0 / dpi) * 0.9))
        kw: dict[str, Any] = {
            "fontsize": pt_size,
            "rotation": rot,
            "color": "#111827",
            "ha": "left",
            "va": "bottom",
        }
        if font_prop is not None:
            kw["fontproperties"] = font_prop
        ax.text(ix, iy, txt, **kw)

    buf = io.BytesIO()
    FigureCanvasAgg(fig).print_png(buf)
    buf.seek(0)
    with Image.open(buf) as rendered:
        img = rendered.convert("RGB")

    real_w, real_h = img.size
    items: list[tuple[int, dict[str, Any], tuple[int, int, int, int]]] = []
    for idx, it in enumerate(issues_all, start=1):
        box = _resolve_issue_pixel_box(
            it,
            real_w,
            real_h,
            mm_bounds=(xmin_p, ymin_p, xmax_p, ymax_p),
            mm_y_up=True,
        )
        if box is not None:
            items.append((idx, it, box))

    _draw_overlay_boxes_on_image(
        img,
        items,
        lang=lang,
        font_size=max(18, int(round(real_w * 0.011))),
    )

    out = Path(out_png_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out), format="PNG")
    return str(out)


def _format_report_text(rep: dict[str, Any], lang: str = "zh") -> str:
    mode = (lang or "zh").lower().strip()
    s = rep["summary"]
    status = "PASS" if s["passed"] else "FAIL"
    lines = [
        f"[{status}] {rep['file']} ({rep['file_type'].upper()}) | "
        f"ERROR={s['errors']}, WARN={s['warnings']}, INFO={s['infos']}",
    ]
    for idx, it in enumerate(rep["issues"], start=1):
        loc = f" @ {it['pos_mm']}mm" if it["pos_mm"] else ""
        code = it["code"]
        info = AUDIT_RULE_I18N.get(code, {})
        if mode == "en":
            label = info.get("en", code)
            detail = info.get("en_detail") or it["message"]
            lines.append(f"  {idx}. [{it['severity']}] {label} ({code}){loc}: {detail}")
        elif mode == "both":
            label_zh = info.get("zh", code)
            label_en = info.get("en", code)
            detail_en = info.get("en_detail", "")
            lines.append(f"  {idx}. [{it['severity']}] {label_zh} / {label_en} ({code}){loc}: {it['message']}")
            if detail_en:
                lines.append(f"      EN: {detail_en}")
        else:
            label_zh = info.get("zh", code)
            lines.append(f"  {idx}. [{it['severity']}] {label_zh} ({code}){loc}: {it['message']}")
    if rep.get("tiles_dir"):
        cnt = len(rep.get("tiles") or [])
        if mode == "en":
            lines.append(f"  -> Generated {cnt} zoomed audit tiles (incl. 90-deg rotated vertical dims): {rep['tiles_dir']}")
        else:
            lines.append(f"  -> 已生成 {cnt} 张高清放大审图切片（含90°旋正竖排尺寸）: {rep['tiles_dir']}")
    if rep.get("audit_png"):
        if mode == "en":
            lines.append(f"  -> Saved annotated overlay PNG: {rep['audit_png']}")
        else:
            lines.append(f"  -> 已输出红橙蓝错误批注图: {rep['audit_png']}")
    elif rep.get("file") and rep.get("issues") and rep.get("file_type") in ("pdf", "dxf", "image", "scanned_pdf"):
        stem = Path(str(rep["file"])).stem
        if rep.get("file_type") in ("image", "scanned_pdf"):
            if mode == "en":
                lines.append(
                    f'  -> [DELIVERABLE REQUIRED] Annotated overlay PNG not generated yet. After visual audit, run with --issues-json "<issues.json>" --overlay-out "{stem}_audit.png".'
                )
            else:
                lines.append(
                    f'  -> [必交交付提醒] 尚未生成红橙蓝错误批注图！审图任务交付前请将检出项写入临时 JSON 并执行 --issues-json "<issues.json>" --overlay-out "{stem}_审图批注.png" 输出批注图。'
                )
        else:
            if mode == "en":
                lines.append(
                    f'  -> [DELIVERABLE TIP] Annotated overlay PNG not generated yet. Pass --overlay-out "{stem}_audit.png" (optionally with --issues-json) to export highlighted boxes.'
                )
            else:
                lines.append(
                    f'  -> [必交交付提醒] 尚未生成红橙蓝错误批注图！若当前为审图交付任务，请追加 --overlay-out "{stem}_审图批注.png"（可叠加 --issues-json 合并人工精审项）输出批注图。'
                )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="GB/T 机械工程图 3.0 双轨自动审图引擎（矢量 PDF/DXF + 图片/扫描件混合审图）")
    parser.add_argument("files", nargs="*", help="待检查的 .pdf / .dxf / 图片（.png/.jpg/.webp/.bmp/.tif）文件路径")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    parser.add_argument("--annotate-dir", default=None, help="为存在检出项的 PDF/DXF 生成红橙蓝标框 PNG（若输入为图片且未指定 --tiles-dir，则自动切图到该目录下）")
    parser.add_argument("--tiles-dir", default=None, help="为图片或扫描 PDF 导出 7 张高清局部放大切片目录")
    parser.add_argument("--vlm", action="store_true", help="对图片/扫描件启用 OpenAI 兼容多模态 VLM 联合审图（需配置 GB_AUDIT_VLM_API_KEY 或 OPENAI_API_KEY）")
    parser.add_argument("--vlm-model", default=None, help="可选 VLM 模型名（如 gpt-4o / qwen-vl-max）")
    parser.add_argument("--vlm-base-url", default=None, help="可选 OpenAI 兼容接口 Base URL")
    parser.add_argument("--check-texts", nargs="+", default=None, help="对从图片抄录的标注文本列表执行国标语法与 ISO 公差查表校验")
    parser.add_argument("--material", default=None, help="配合 --check-texts 使用，指定标题栏材料牌号（如 45钢 / HT200）")
    parser.add_argument("--sections", nargs="+", default=None, help="配合 --check-texts 使用，检查剖切字母（如 A—A B—B）是否与基准冲突")
    parser.add_argument("--datums", nargs="+", default=None, help="配合 --check-texts 使用，指定图面基准字母（如 A B C）")
    parser.add_argument("--check-keyway", action="append", default=None, help="按 GB/T 1095-2003 核验键槽，格式如 d=25,b=8,h=21.5,tol=0.2（可多次传入）")
    parser.add_argument("--issues-json", default=None, help="传入含 bbox_norm / bbox_px / bbox_mm 坐标的审图 JSON（支持 PDF/DXF/图片/扫描件叠加绘制红橙蓝错误批注图）")
    parser.add_argument("--overlay-out", default=None, help="红橙蓝错误批注图输出 PNG 路径（支持 PDF/DXF/图片/扫描件）")
    parser.add_argument("--lang", choices=("zh", "en", "both"), default="zh", help="报告与批注图语言（默认 zh）")
    parser.add_argument("--strict", action="store_true", help="若任一文件或核验项存在 ERROR 则返回非零退出码 1")
    args = parser.parse_args()

    has_check_inputs = any([args.check_texts, args.material, args.sections, args.datums, args.check_keyway])
    if not args.files and not has_check_inputs:
        parser.print_help()
        return 2

    external_issues: list[dict[str, Any]] = []
    if args.issues_json:
        ij_path = Path(args.issues_json)
        if not ij_path.is_file():
            print(f"[ERROR] 指定的 JSON 不存在: {args.issues_json}", file=sys.stderr)
            return 2
        raw_payload = json.loads(ij_path.read_text(encoding="utf-8"))
        raw_list = raw_payload.get("issues", []) if isinstance(raw_payload, dict) else raw_payload
        for item in raw_list:
            if isinstance(item, dict):
                base = _make_issue(
                    str(item.get("code") or "DIM_SYNTAX_ERROR"),
                    str(item.get("severity") or "WARN").upper(),
                    str(item.get("category") or "visual"),
                    str(item.get("message") or ""),
                    bbox_mm=item.get("bbox_mm"),
                    suggestion=str(item.get("suggestion") or ""),
                )
                for extra_k in ("bbox_norm", "bbox_px", "label_suffix", "page"):
                    if extra_k in item:
                        base[extra_k] = item[extra_k]
                external_issues.append(base)

    img_mod = _import_image_audit()
    reports = []
    any_error = False

    if has_check_inputs:
        try:
            kw_list = [img_mod.parse_keyway_spec_arg(raw) for raw in (args.check_keyway or [])]
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2
        det_rep = img_mod.audit_extracted_annotations(
            texts=args.check_texts,
            material=args.material,
            keyways=kw_list,
            section_labels=args.sections,
            datum_letters=args.datums,
        )
        if det_rep["summary"]["errors"] > 0:
            any_error = True
        reports.append(det_rep)

    for f in args.files:
        p = Path(f)
        if not p.exists():
            msg = f"File not found: {f}" if args.lang == "en" else f"文件不存在: {f}"
            print(f"[ERROR] {msg}", file=sys.stderr)
            return 2

        eff_tiles_dir = args.tiles_dir
        if eff_tiles_dir is None and args.annotate_dir and p.suffix.lower() in img_mod.IMAGE_EXTENSIONS:
            eff_tiles_dir = str(Path(args.annotate_dir) / f"{p.stem}_tiles")

        try:
            if args.vlm and p.suffix.lower() in (*img_mod.IMAGE_EXTENSIONS, ".pdf"):
                if p.suffix.lower() in img_mod.IMAGE_EXTENSIONS:
                    rep = img_mod.run_vlm_image_audit(
                        f,
                        tiles_dir=eff_tiles_dir,
                        lang=args.lang,
                        model=args.vlm_model,
                        base_url=args.vlm_base_url,
                    )
                else:
                    rep = audit_file(f, tiles_dir=eff_tiles_dir)
                    if rep.get("file_type") == "scanned_pdf":
                        rep = img_mod.run_vlm_image_audit(
                            f,
                            tiles_dir=eff_tiles_dir,
                            lang=args.lang,
                            model=args.vlm_model,
                            base_url=args.vlm_base_url,
                        )
            else:
                rep = audit_file(f, tiles_dir=eff_tiles_dir)
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2

        ftype = rep.get("file_type")
        if external_issues and ftype in ("pdf", "dxf", "image", "scanned_pdf"):
            if ftype in ("image", "scanned_pdf"):
                merged = [
                    it for it in rep["issues"]
                    if it["code"] != "RASTER_INPUT_NEEDS_VISUAL_AUDIT"
                ]
            else:
                merged = list(rep["issues"])
            for ext_item in external_issues:
                item_copy = dict(ext_item)
                if ftype == "pdf" and "page" not in item_copy:
                    item_copy["page"] = 1
                merged.append(item_copy)
            rep["issues"] = merged
            rep["summary"]["errors"] = sum(1 for it in merged if it["severity"] == "ERROR")
            rep["summary"]["warnings"] = sum(1 for it in merged if it["severity"] == "WARN")
            rep["summary"]["infos"] = sum(1 for it in merged if it["severity"] == "INFO")
            rep["summary"]["passed"] = rep["summary"]["errors"] == 0

        if rep["summary"]["errors"] > 0:
            any_error = True

        out_overlay_target = args.overlay_out
        if not out_overlay_target and args.annotate_dir:
            out_overlay_target = str(Path(args.annotate_dir) / (p.stem + "_audit.png"))

        if out_overlay_target and rep["issues"]:
            if ftype == "pdf":
                rep["audit_png"] = render_audit_overlay(f, rep, out_overlay_target, lang=args.lang)
            elif ftype == "dxf":
                rep["audit_png"] = render_dxf_audit_overlay(f, rep, out_overlay_target, lang=args.lang)
            elif ftype in ("image", "scanned_pdf") and any(
                it.get("bbox_norm") or it.get("bbox_px") for it in rep["issues"]
            ):
                rep["audit_png"] = img_mod.render_image_audit_overlay(
                    f, rep, out_overlay_target, lang=args.lang
                )
        reports.append(rep)

    if args.json:
        payload = reports[0] if len(reports) == 1 else {"reports": reports}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for rep in reports:
            print(_format_report_text(rep, lang=args.lang))

    if args.strict and any_error:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
