# -*- coding: utf-8 -*-
"""
GB/T 机械工程图套件跨模块共享底层工具与常量（本地适配自 gb-drawing-kit MIT）。

统一提供：
1. 图幅尺寸标准表 `SHEET_SIZES_MM` 与毫米-磅换算 `MM_TO_PT` / `mm_lw`；
2. Liang-Barsky 线段矩形裁剪 `clip_segment_to_rect`；
3. 非递归 DXF `INSERT` 块展开迭代器 `iter_flat_entities`。
"""

from __future__ import annotations

from collections import deque
import importlib.util
import math
import os
from pathlib import Path
import shutil
import subprocess
from typing import Sequence

MM_TO_PT: float = 72.0 / 25.4


def has_module(name: str) -> bool:
    """安全探测指定 Python 模块是否可导入。"""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def canonical_axis(vec: Sequence[float], digits: int = 6) -> list[float]:
    """单位化三维方向向量，并将首个非零分量的符号归一化为正。"""
    norm = math.sqrt(sum(float(v) * float(v) for v in vec))
    if norm <= 1e-12:
        return [0.0, 0.0, 0.0]
    unit = [float(v) / norm for v in vec]
    for comp in unit:
        if abs(comp) > 1e-6:
            if comp < 0:
                unit = [-c for c in unit]
            break
    return [round(0.0 if abs(c) < 1e-9 else c, digits) for c in unit]

SHEET_SIZES_MM: dict[str, tuple[float, float]] = {
    "A4H": (297.0, 210.0),
    "A4V": (210.0, 297.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A0": (1189.0, 841.0),
}


def mm_lw(mm_val: float) -> float:
    """将国标毫米线宽换算为 matplotlib point 线宽。"""
    return float(mm_val) * MM_TO_PT


def clip_segment_to_rect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    rect: tuple[float, float, float, float],
    eps: float = 1e-6,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Liang-Barsky 线段矩形裁剪；若落入矩形内有效长度大于 eps 则返回裁剪端点，否则返回 None。"""
    x0, y0 = float(p1[0]), float(p1[1])
    x1, y1 = float(p2[0]), float(p2[1])
    xmin, ymin, xmax, ymax = float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])
    if max(x0, x1) < xmin or min(x0, x1) > xmax or max(y0, y1) < ymin or min(y0, y1) > ymax:
        return None
    dx = x1 - x0
    dy = y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in [(-dx, x0 - xmin), (dx, xmax - x0), (-dy, y0 - ymin), (dy, ymax - y0)]:
        if abs(p) < 1e-12:
            if q < 0.0:
                return None
        else:
            t = q / p
            if p < 0.0:
                if t > t1:
                    return None
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return None
                if t < t1:
                    t1 = t
    if t1 <= t0 + eps:
        return None
    return ((x0 + t0 * dx, y0 + t0 * dy), (x0 + t1 * dx, y0 + t1 * dy))


def iter_flat_entities(msp):
    """非递归展开 DXF 模型空间实体（含 INSERT 块引用中的虚拟实体）。"""
    queue = deque(msp)
    while queue:
        ent = queue.popleft()
        if ent.dxftype() == "INSERT":
            try:
                virtuals = list(ent.virtual_entities())
                queue.extendleft(reversed(virtuals))
            except Exception:
                continue
        else:
            yield ent


_DRAWING_FONT_CANDIDATES: tuple[str, ...] = (
    # Windows
    r"C:\Windows\Fonts\simfang.ttf",
    r"C:\Windows\Fonts\STFANGSO.TTF",
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    # macOS
    "/Library/Fonts/Songti.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    # Linux
    "/usr/share/fonts/truetype/fandol/FandolFang-Regular.otf",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)

_OVERLAY_FONT_CANDIDATES: tuple[str, ...] = (
    # Windows
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\simfang.ttf",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
    # Linux
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)

_FC_MATCH_FAMILIES: tuple[str, ...] = (
    "FangSong",
    "FandolFang",
    "Noto Serif CJK SC",
    "Noto Sans CJK SC",
    "WenQuanYi Zen Hei",
)

_FC_MATCH_KEYWORDS: tuple[str, ...] = ("fang", "song", "cjk", "noto", "wqy", "hei", "kai")


def find_gb_font_path(kind: str = "drawing") -> Path | None:
    """
    跨平台查找国标工程图或审图批注字体文件。

    支持通过环境变量显式指定：
    - `GB_DRAWING_FONT`：绘图主字体（及 `kind="drawing"`）
    - `GB_AUDIT_OVERLAY_FONT`：审图批注框标签字体（`kind="overlay"`）
    """
    if kind == "overlay":
        env_overlay = os.environ.get("GB_AUDIT_OVERLAY_FONT", "").strip()
        if env_overlay:
            p = Path(env_overlay).expanduser()
            if p.is_file():
                return p
    else:
        env_draw = os.environ.get("GB_DRAWING_FONT", "").strip()
        if env_draw:
            p = Path(env_draw).expanduser()
            if p.is_file():
                return p

    candidates = _OVERLAY_FONT_CANDIDATES if kind == "overlay" else _DRAWING_FONT_CANDIDATES
    for raw in candidates:
        p = Path(raw)
        if p.is_file():
            return p

    if kind == "overlay":
        return find_gb_font_path("drawing")

    if shutil.which("fc-match"):
        for fam in _FC_MATCH_FAMILIES:
            try:
                proc = subprocess.run(
                    ["fc-match", "-f", "%{file}\n", fam],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
            except Exception:
                continue
            out = (proc.stdout or "").strip().splitlines()
            if not out:
                continue
            p = Path(out[0].strip())
            if p.is_file() and any(k in p.name.lower() for k in _FC_MATCH_KEYWORDS):
                return p

    return None


# GB/T 1095-2003 / GB/T 1096-2003 普通平键及键槽剖面尺寸 (d_min, d_max]: dict
GB_KEYWAY_TABLE: list[tuple[float, float, dict[str, float | str]]] = [
    (6.0, 8.0, {"b": 2.0, "h": 2.0, "t1": 1.2, "t2": 1.0, "t1_tol": 0.1, "t2_tol": 0.1, "b_tol_n9_up": "-0.004", "b_tol_n9_lo": "-0.029", "b_tol_n9": "-0.029", "b_tol_js9": "±0.0125"}),
    (8.0, 10.0, {"b": 3.0, "h": 3.0, "t1": 1.8, "t2": 1.4, "t1_tol": 0.1, "t2_tol": 0.1, "b_tol_n9_up": "-0.004", "b_tol_n9_lo": "-0.029", "b_tol_n9": "-0.029", "b_tol_js9": "±0.0125"}),
    (10.0, 12.0, {"b": 4.0, "h": 4.0, "t1": 2.5, "t2": 1.8, "t1_tol": 0.1, "t2_tol": 0.1, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.030", "b_tol_n9": "-0.030", "b_tol_js9": "±0.015"}),
    (12.0, 17.0, {"b": 5.0, "h": 5.0, "t1": 3.0, "t2": 2.3, "t1_tol": 0.1, "t2_tol": 0.1, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.030", "b_tol_n9": "-0.030", "b_tol_js9": "±0.015"}),
    (17.0, 22.0, {"b": 6.0, "h": 6.0, "t1": 3.5, "t2": 2.8, "t1_tol": 0.1, "t2_tol": 0.1, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.030", "b_tol_n9": "-0.030", "b_tol_js9": "±0.015"}),
    (22.0, 30.0, {"b": 8.0, "h": 7.0, "t1": 4.0, "t2": 3.3, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.036", "b_tol_n9": "-0.036", "b_tol_js9": "±0.018"}),
    (30.0, 38.0, {"b": 10.0, "h": 8.0, "t1": 5.0, "t2": 3.3, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.036", "b_tol_n9": "-0.036", "b_tol_js9": "±0.018"}),
    (38.0, 44.0, {"b": 12.0, "h": 8.0, "t1": 5.0, "t2": 3.3, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.043", "b_tol_n9": "-0.043", "b_tol_js9": "±0.0215"}),
    (44.0, 50.0, {"b": 14.0, "h": 9.0, "t1": 5.5, "t2": 3.8, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.043", "b_tol_n9": "-0.043", "b_tol_js9": "±0.0215"}),
    (50.0, 58.0, {"b": 16.0, "h": 10.0, "t1": 6.0, "t2": 4.3, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.043", "b_tol_n9": "-0.043", "b_tol_js9": "±0.0215"}),
    (58.0, 65.0, {"b": 18.0, "h": 11.0, "t1": 7.0, "t2": 4.4, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.043", "b_tol_n9": "-0.043", "b_tol_js9": "±0.0215"}),
    (65.0, 75.0, {"b": 20.0, "h": 12.0, "t1": 7.5, "t2": 4.9, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.052", "b_tol_n9": "-0.052", "b_tol_js9": "±0.026"}),
    (75.0, 85.0, {"b": 22.0, "h": 14.0, "t1": 9.0, "t2": 5.4, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.052", "b_tol_n9": "-0.052", "b_tol_js9": "±0.026"}),
    (85.0, 95.0, {"b": 25.0, "h": 14.0, "t1": 9.0, "t2": 5.4, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.052", "b_tol_n9": "-0.052", "b_tol_js9": "±0.026"}),
    (95.0, 110.0, {"b": 28.0, "h": 16.0, "t1": 10.0, "t2": 6.4, "t1_tol": 0.2, "t2_tol": 0.2, "b_tol_n9_up": "0", "b_tol_n9_lo": "-0.052", "b_tol_n9": "-0.052", "b_tol_js9": "±0.026"}),
]
