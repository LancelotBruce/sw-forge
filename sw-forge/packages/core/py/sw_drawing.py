"""SolidWorks 工程图模板、视图、布局与标题栏（sw_com 拆分模块）。"""
from __future__ import annotations

import atexit
import contextlib
import difflib
import json
import math
import os
import paths
import re
import spatial
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

import drawing_dim_text
import drawing_layout_fit

try:  # pywin32 缺失时留给 _require_win32com 报可读的错
    import pythoncom
    import win32com.client
    from win32com.client import VARIANT
except Exception:  # noqa: BLE001
    pythoncom = None  # type: ignore[assignment]
    VARIANT = None  # type: ignore[assignment]

from sw_core import (
    DOC_TYPE_NAMES,
    MM,
    SW_DOC_DRAWING,
    SwError,
    _clear_selection,
    _doc_type,
    _require_part,
    _value,
    empty_dispatch,
)
from sw_document import (
    doc_path,
    doc_title,
    open_documents,
)
from sw_read import (
    tree_items,
)
from sw_dimension import (
    _activate_doc,
)

def drawing_template_dir() -> str:
    """工程图模板目录（不写死版本/路径）：SW_FORGE_DRAWING_TEMPLATE_DIR > ProgramData 下各版本 templates。"""
    env = os.environ.get("SW_FORGE_DRAWING_TEMPLATE_DIR", "").strip()
    if env:
        return os.path.expanduser(os.path.expandvars(env))
    root = os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "SOLIDWORKS")
    cands = []
    if os.path.isdir(root):
        for ent in sorted(os.listdir(root), reverse=True):
            t = os.path.join(root, ent, "templates")
            if os.path.isdir(t):
                cands.append(t)
    for t in cands:
        if os.path.isfile(os.path.join(t, "gb_a4.drwdot")):
            return t
    return cands[0] if cands else os.path.join(root, "SOLIDWORKS 2024", "templates")


DRAWING_TEMPLATES: dict[str, tuple[str, tuple[float, float]]] = {
    "a4": ("gb_a4.drwdot", (297.0, 210.0)),
    "a4p": ("gb_a4p.drwdot", (210.0, 297.0)),
    "a3": ("gb_a3.drwdot", (420.0, 297.0)),
    "a2": ("gb_a2.drwdot", (594.0, 420.0)),
    "a1": ("gb_a1.drwdot", (841.0, 594.0)),
    "a0": ("gb_a0.drwdot", (1189.0, 841.0)),
}


DRAWING_VIEW_NAMES: dict[str, list[str]] = {
    "front": ["*前视", "*Front"],
    "back": ["*后视", "*Back"],
    "left": ["*左视", "*Left"],
    "right": ["*右视", "*Right"],
    "top": ["*上视", "*Top"],
    "bottom": ["*下视", "*Bottom"],
    "iso": ["*等轴测", "*Isometric"],
    "dimetric": ["*二等轴测", "*Dimetric"],
    "trimetric": ["*三等轴测", "*Trimetric"],
    "current": ["*当前模型视图", "*Current Model View"],
}


DRAWING_LAYOUT: dict[str, dict[str, tuple[float, float]]] = {
    "a4": {
        "front": (75.0, 110.0),
        "top": (75.0, 150.0),
        "right": (135.0, 110.0),
        "iso": (215.0, 128.0),
    },
    "a3": {
        "front": (105.0, 160.0),
        "top": (105.0, 215.0),
        "right": (185.0, 160.0),
        "iso": (310.0, 180.0),
    },
}


def drawing_template_path(paper: str = "a4") -> tuple[str, tuple[float, float]]:
    """纸张关键字 / 模板全路径 → (模板路径, 图幅 mm)。"""
    key = str(paper or "a4").strip().lower()
    if key in DRAWING_TEMPLATES:
        name, size = DRAWING_TEMPLATES[key]
        return os.path.join(drawing_template_dir(), name), size
    if os.path.isfile(paper):
        return paper, (297.0, 210.0)
    raise SwError(
        "BAD_REQUEST：不认识的图纸模板 %r。可用：%s，或给 .drwdot 全路径"
        % (paper, " / ".join(sorted(DRAWING_TEMPLATES)))
    )


def _drawing_views(drw) -> list[dict[str, Any]]:
    """枚举图纸里的视图对象（跳过"图纸N"本身）。"""
    out: list[dict[str, Any]] = []
    try:
        v = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while v is not None and guard < 200:
        guard += 1
        try:
            name = str(_value(v, "Name"))
        except Exception:  # noqa: BLE001
            name = ""
        if name and not name.startswith("图纸"):
            item = {"name": name}
            for key, attr, factor in (
                ("positionMm", "Position", 1000.0),
                ("outlineMm", "GetOutline", 1000.0),
            ):
                try:
                    raw = _value(v, attr) or []
                    item[key] = [round(float(x) * factor, 2) for x in raw]
                except Exception:  # noqa: BLE001
                    item[key] = None
            try:
                item["viewType"] = int(_value(v, "GetType"))
            except Exception:  # noqa: BLE001
                item["viewType"] = None
            try:
                item["scale"] = round(float(_value(v, "ScaleDecimal")), 4)
            except Exception:  # noqa: BLE001
                item["scale"] = None
            out.append(item)
        try:
            v = _value(v, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _fit_views_in_sheet(drw, made: list[dict[str, Any]], paper_size, margin_mm: float = 4.0):
    """把越出图框的视图挪回来（默认落位只按图纸比例猜，不按真实轮廓）。

    2026-12-14 起的兜底：#4 手轮 Ø220 两视图按默认落位建出来，前视视图轮廓
    x 从 −10.94 到 220.94（左半截跑到图框外），人看着像"视图被裁了"。
    这里按 `GetOutline`（图纸 mm）算一次，越界就平移，再回读确认。
    """
    report = []
    moved_names: list[str] = []
    if not paper_size:
        return report
    width_mm, height_mm = float(paper_size[0]), float(paper_size[1])
    by_name = {h["view"]: h for h in made}
    guard = 0
    vv = _value(drw, "GetFirstView")
    while vv is not None and guard < 200:
        guard += 1
        name = str(_value(vv, "Name") or "")
        hit = by_name.get(name)
        if hit is not None:
            try:
                outline = _view_outline_mm(vv)
                pos = _value(vv, "Position") or (0.0, 0.0, 0.0)
                px, py = float(pos[0]) / MM, float(pos[1]) / MM
                dx = dy = 0.0
                w = outline[2] - outline[0]
                h = outline[3] - outline[1]
                avail_w = width_mm - 2 * margin_mm
                avail_h = height_mm - 2 * margin_mm
                if w > avail_w or h > avail_h:
                    # 1:1 下真放不进图框（例：Ø220 等轴测轮廓 196×298 > A3 可用 289）。
                    # 这种不硬塞：给建议比例，把视图**居中**摆放，别一边进一边出。
                    item_extra = {"oversize": True,
                                  "suggestedScale": round(min(avail_w / w, avail_h / h), 3)}
                    dx = (width_mm - w) / 2.0 - outline[0]
                    dy = (height_mm - h) / 2.0 - outline[1]
                else:
                    item_extra = {}
                    if outline[0] - margin_mm < 0:
                        dx = margin_mm - outline[0]
                    elif outline[2] + margin_mm > width_mm:
                        dx = (width_mm - margin_mm) - outline[2]
                    if outline[1] - margin_mm < 0:
                        dy = margin_mm - outline[1]
                    elif outline[3] + margin_mm > height_mm:
                        dy = (height_mm - margin_mm) - outline[3]
                item = {"view": name, "outlineMm": outline, "movedMm": [round(dx, 2), round(dy, 2)]}
                item.update(item_extra)
                if abs(dx) > 0.01 or abs(dy) > 0.01:
                    # Position 的单位是**米**（View.Position 读写都是 m），
                    # dx/dy 是图纸 mm —— 必须 *MM，否则视图会被挪到 119.94 m 外，
                    # GetOutline 回读直接变成 119824 这种数（第一次就踩了）。
                    vv.Position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,
                                          ((px + dx) * MM, (py + dy) * MM, 0.0))
                    # 注意：**移完立刻 GetOutline 读到的是位置本身**（还按 mm 报，
                    # ×1000 之后变成 119824 这种鬼数）。所以这里只记预测值，
                    # 真实轮廓等结尾 rebuild+redraw 之后第二遍再读。
                    item["outlinePredictedMm"] = [round(outline[0] + dx, 2),
                                                  round(outline[1] + dy, 2),
                                                  round(outline[2] + dx, 2),
                                                  round(outline[3] + dy, 2)]
                    moved_names.append(name)
                    hit["fitMm"] = [round(dx, 2), round(dy, 2)]
                report.append(item)
            except Exception as exc:  # noqa: BLE001
                report.append({"view": name, "error": f"{type(exc).__name__}: {str(exc)[:90]}"})
        try:
            vv = _value(vv, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass
    if moved_names:
        # 视图挪过之后必须重建一次，GetOutline 才会回到真实轮廓口径。
        try:
            drw.EditRebuild3()
        except Exception:  # noqa: BLE001
            pass
        try:
            drw.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass
        after = {}
        guard = 0
        vv = _value(drw, "GetFirstView")
        while vv is not None and guard < 200:
            guard += 1
            nm = str(_value(vv, "Name") or "")
            if nm in moved_names:
                try:
                    after[nm] = _view_outline_mm(vv)
                except Exception:  # noqa: BLE001
                    pass
            try:
                vv = _value(vv, "GetNextView")
            except Exception:  # noqa: BLE001
                break
        for item in report:
            nm = item.get("view")
            if nm in after and after[nm] is not None:
                item["outlineAfterMm"] = after[nm]
    return report


def _view_objects_by_name(drw) -> dict[str, Any]:
    """枚举图纸视图 COM 对象（跳过图纸本身），按视图名索引。"""
    out: dict[str, Any] = {}
    try:
        vv = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while vv is not None and guard < 200:
        guard += 1
        try:
            name = str(_value(vv, "Name") or "")
        except Exception:  # noqa: BLE001
            name = ""
        if name and not name.startswith("图纸"):
            out[name] = vv
        try:
            vv = _value(vv, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _layout_standard_views(by_kind, avail_w, avail_h, margin, gap,
                           width_mm, height_mm, reserve, eps, reserve_h):
    """按标准三视图/等轴测关系算目标轮廓；放不下时返回 ok=False 让调用方退回网格。"""
    front = by_kind["front"]
    top = by_kind.get("top")
    right = by_kind.get("right")
    iso = by_kind.get("iso")
    col1_w = max(front["w"], top["w"] if top else 0.0)
    col1_h = front["h"] + ((gap + top["h"]) if top else 0.0)
    total_w = col1_w
    if right:
        total_w += gap + right["w"]
    if iso:
        total_w += gap + iso["w"]
    # 上视只叠在前视下方；右视/等轴测可以比前视+上视更高，不能把它们
    # 的整高再加一遍 gap+top，否则 A2 船锚 354.8 mm 会被误算成 417.8 mm。
    total_h = max(col1_h, right["h"] if right else 0.0,
                  iso["h"] if iso else 0.0)
    if total_w > avail_w + eps or total_h > avail_h + eps:
        return {
            "ok": False,
            "warnings": [
                "标准视图总尺寸 %.1f×%.1f mm 超出可用区 %.1f×%.1f mm，已退回网格排版"
                % (total_w, total_h, avail_w, avail_h)
            ],
        }

    left = margin + max(0.0, (avail_w - total_w) / 2.0)
    # 右下标题栏只占底部一条：能整块避开时在"标题栏顶~上安全边"之间居中，
    # 否则退回全可用区居中（T41 版面均衡；现场 A3/0.5 四视图上半部偏空即此因）。
    bottom, bottom_mode = drawing_layout_fit.block_bottom_mm(
        total_h, [width_mm, height_mm], margin, reserve_h)
    rel: dict[str, list[float]] = {}

    def _put(kind, x0, y0, item):
        rel[kind] = [x0, y0, x0 + item["w"], y0 + item["h"]]

    front_y0 = bottom + ((gap + top["h"]) if top else 0.0)
    fx0 = left
    _put("front", fx0, front_y0, front)
    if top:
        fcx = fx0 + front["w"] / 2.0
        _put("top", fcx - top["w"] / 2.0, bottom, top)
    cur_x = left + col1_w + gap
    if right:
        front_cy = front_y0 + front["h"] / 2.0
        _put("right", cur_x, front_cy - right["h"] / 2.0, right)
        cur_x += right["w"] + gap
    if iso:
        block_cy = bottom + total_h / 2.0
        _put("iso", cur_x, block_cy - iso["h"] / 2.0, iso)
    warnings: list[str] = []
    # 标题栏避让：逐个视图检查右下预留区；能单独上移就让开，不再
    # 为省等轴测的空间把整块顶出纸外。移不动的记 warning。
    for kind, rect in list(rel.items()):
        if (rect[2] > reserve[0] and rect[0] < reserve[2]
                and rect[3] > reserve[1] and rect[1] < reserve[3]):
            need = reserve[3] - rect[1]
            if rect[3] + need <= height_mm - margin + eps:
                rect[1] += need
                rect[3] += need
            else:
                warnings.append(
                    "%s 与右下标题栏预留区重叠约 %.1f mm，纸面高度不足无法完全避让"
                    % (by_kind[kind]["name"], need))
    desired = {by_kind[kind]["name"]: list(rect) for kind, rect in rel.items()}
    block_mm = {"left": round(left, 2), "bottom": round(bottom, 2),
                "width": round(total_w, 2), "height": round(total_h, 2)}
    return {"ok": True, "desired": desired, "block": block_mm, "warnings": warnings}


def _layout_grid_views(items, avail_w, avail_h, margin, gap,
                       width_mm, height_mm, reserve, eps):
    """非标准视图（或标准放不下）的网格排版。"""
    warnings: list[str] = []
    desired: dict[str, list[float]] = {}
    order_key = {"front": 0, "top": 1, "right": 2, "bottom": 3,
                 "left": 4, "back": 5, "iso": 6}
    seq = sorted(items, key=lambda it: (order_key.get(it["kind"], 20),
                                         it["name"]))
    rows: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_w = 0.0
    for it in seq:
        add = it["w"] + (gap if cur else 0.0)
        if cur and cur_w + add > avail_w + eps:
            rows.append(cur)
            cur = [it]
            cur_w = it["w"]
        else:
            cur.append(it)
            cur_w += add
    if cur:
        rows.append(cur)
    row_ws = [sum(it["w"] for it in row) + gap * (len(row) - 1) for row in rows]
    row_hs = [max(it["h"] for it in row) for row in rows]
    total_w = max(row_ws) if row_ws else 0.0
    total_h = sum(row_hs) + gap * (len(rows) - 1 if rows else 0)
    overflow = False
    if total_w > avail_w + eps or total_h > avail_h + eps:
        overflow = True
        warnings.append(
            "网格排版总尺寸 %.1f×%.1f mm 超出可用区 %.1f×%.1f mm，部分视图可能越界"
            % (total_w, total_h, avail_w, avail_h))
    left = margin + max(0.0, (avail_w - total_w) / 2.0)
    block_top = height_mm - margin - max(0.0, (avail_h - total_h) / 2.0)
    # 网格从顶部往下排；y 轴向上，所以 row 底 = row 顶 - row_h。
    for row, rw, rh in zip(rows, row_ws, row_hs):
        x = left + max(0.0, (total_w - rw) / 2.0)
        row_bottom = block_top - rh
        for it in row:
            y0 = row_bottom + (rh - it["h"]) / 2.0
            desired[it["name"]] = [x, y0, x + it["w"], y0 + it["h"]]
            x += it["w"] + gap
        block_top -= rh + gap
        # 若与右下标题栏预留区重叠，把该行整体上移（在纸内能移多少移多少）。
        row_names = [it["name"] for it in row]
        hit = False
        shift = 0.0
        for nm in row_names:
            r = desired[nm]
            if (r[2] > reserve[0] and r[0] < reserve[2]
                    and r[3] > reserve[1] and r[1] < reserve[3]):
                hit = True
                shift = max(shift, r[3] - reserve[1])
        if hit and shift > eps:
            top_room = max(0.0, height_mm - margin - max(
                desired[nm][3] for nm in row_names))
            dy = min(shift, top_room)
            for nm in row_names:
                r = desired[nm]
                desired[nm] = [r[0], r[1] + dy, r[2], r[3] + dy]
            if shift - dy > eps:
                warnings.append(
                    "网格布局与右下标题栏仍有约 %.1f mm 重叠空间不足" % (shift - dy))
    block_mm = {"left": round(left, 2),
                "bottom": round(min(r[1] for r in desired.values()), 2),
                "width": round(total_w, 2), "height": round(total_h, 2)}
    return {"desired": desired, "block": block_mm,
            "overflow": overflow, "warnings": warnings}


def _auto_layout_views(drw, made: list[dict[str, Any]], paper_size,
                       margin_mm: float = 10.0, gap_mm: float = 12.0) -> dict[str, Any]:
    """按实际视图轮廓自动排版（标准三视图对齐 + 避让右下标题栏）。

    与旧 _fit_views_in_sheet 的区别：旧逻辑只把越界视图推回纸内，默认落位重叠
    或等轴测图偏移时不管；这里先量每个视图真实 outline（mm），按
    front/top/right/iso 的标准关系重新排：前视与上视同中心 X、前视与右视同中心 Y，
    等轴测放右侧，块整体居中，并预留右下角标题栏区域。非四标准视图走网格排版。
    只移动视图，不改比例；放不下时报告 overflow/layoutWarnings，不硬缩。
    """
    # 2026-12-31 已进行优化：拆出标准视图排版与网格排版辅助函数
    if not paper_size:
        return {"mode": "skipped", "views": [], "movedCount": 0}
    width_mm, height_mm = float(paper_size[0]), float(paper_size[1])
    margin = max(0.0, float(margin_mm))
    gap = max(0.0, float(gap_mm))
    avail_w = width_mm - 2.0 * margin
    avail_h = height_mm - 2.0 * margin
    if avail_w <= 0 or avail_h <= 0:
        return {"mode": "skipped", "views": [], "movedCount": 0,
                "note": "图纸幅面小于安全边，跳过自动布局"}

    objs = _view_objects_by_name(drw)
    kind_of = {str(h.get("view")): str(h.get("kind") or h.get("view"))
               for h in made if h.get("view")}
    items: list[dict[str, Any]] = []
    for name, view in objs.items():
        if name not in kind_of:
            continue
        outline = _view_outline_mm(view)
        if not outline:
            continue
        items.append({
            "name": name, "kind": kind_of[name],
            "outline": outline,
            "w": max(0.0, outline[2] - outline[0]),
            "h": max(0.0, outline[3] - outline[1]),
        })
    if not items:
        return {"mode": "skipped", "views": [], "movedCount": 0,
                "note": "没有可读取 outline 的模型视图"}

    kinds = {it["kind"] for it in items}
    by_kind = {it["kind"]: it for it in items}
    std_set = {"front", "top", "right", "iso"}
    # 标题栏预留区（右下角）：A2≈180×60，小图按幅面缩小；只用于避让判断。
    reserve_w = min(180.0, max(80.0, width_mm * 0.34))
    reserve_h = min(60.0, max(36.0, height_mm * 0.15))
    reserve = [width_mm - margin - reserve_w, margin,
               width_mm - margin, margin + reserve_h]
    layout_warnings: list[str] = []
    eps = 1e-6

    desired: dict[str, list[float]] = {}
    mode = "grid"
    block_mm: dict[str, float] | None = None
    overflow = False
    if kinds and kinds.issubset(std_set) and "front" in by_kind:
        std = _layout_standard_views(
            by_kind, avail_w, avail_h, margin, gap, width_mm, height_mm,
            reserve, eps, reserve_h)
        layout_warnings.extend(std.get("warnings") or [])
        if std.get("ok"):
            mode = "standard"
            desired = std["desired"]
            block_mm = std["block"]
        else:
            overflow = True

    if mode == "grid":
        grid = _layout_grid_views(
            items, avail_w, avail_h, margin, gap, width_mm, height_mm,
            reserve, eps)
        desired = grid["desired"]
        block_mm = grid["block"]
        overflow = overflow or bool(grid.get("overflow"))
        layout_warnings.extend(grid.get("warnings") or [])

    # 应用平移：View.Position 是米；平移量由 outline 差值（mm）算最稳。
    moves: list[dict[str, Any]] = []
    moved_names: set[str] = set()
    for it in items:
        name = it["name"]
        dest = desired.get(name)
        if not dest:
            continue
        cur = it["outline"]
        dx = dest[0] - cur[0]
        dy = dest[1] - cur[1]
        rec = {"name": name, "kind": it["kind"],
               "fromOutlineMm": cur,
               "targetOutlineMm": [round(dest[0], 2), round(dest[1], 2),
                                   round(dest[2], 2), round(dest[3], 2)],
               "movedMm": [round(dx, 2), round(dy, 2)]}
        if abs(dx) > 0.01 or abs(dy) > 0.01:
            try:
                view = objs[name]
                pos = _value(view, "Position") or (0.0, 0.0, 0.0)
                px, py = float(pos[0]) / MM, float(pos[1]) / MM
                view.Position = VARIANT(
                    pythoncom.VT_ARRAY | pythoncom.VT_R8,
                    ((px + dx) * MM, (py + dy) * MM, 0.0))
                moved_names.add(name)
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        moves.append(rec)

    if moved_names:
        try:
            drw.EditRebuild3()
        except Exception:  # noqa: BLE001
            pass
        try:
            drw.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass
        after_objs = _view_objects_by_name(drw)
        for rec in moves:
            nm = rec["name"]
            if nm in after_objs:
                try:
                    rec["outlineAfterMm"] = _view_outline_mm(after_objs[nm])
                except Exception:  # noqa: BLE001
                    pass
    # 版面利用 / 均衡度（T41 第三切片）：只量不改，供 drawing_review 与人工判。
    balance_rects = [rec.get("outlineAfterMm") or rec.get("targetOutlineMm")
                     for rec in moves if rec.get("outlineAfterMm") or rec.get("targetOutlineMm")]
    try:
        layout_balance = drawing_layout_fit.analyze_balance(
            balance_rects, [width_mm, height_mm], margin, reserve_h)
    except Exception as exc:  # noqa: BLE001
        layout_balance = {"status": "skipped", "error": f"{type(exc).__name__}: {str(exc)[:120]}"}

    # 最终再检查与标题栏预留区的重叠（只报告，不改）。
    final_overlap = []
    for rec in moves:
        r = rec.get("outlineAfterMm") or rec.get("targetOutlineMm")
        if not r:
            continue
        if r[2] > reserve[0] and r[0] < reserve[2] and r[3] > reserve[1] and r[1] < reserve[3]:
            final_overlap.append(rec["name"])
    return {
        "mode": mode,
        "paperMm": [round(width_mm, 2), round(height_mm, 2)],
        "marginMm": round(margin, 2),
        "gapMm": round(gap, 2),
        "titleBlockReserveMm": [round(x, 2) for x in reserve],
        "blockMm": block_mm,
        "views": moves,
        "movedCount": len(moved_names),
        "overflow": overflow,
        "overlapsTitleBlock": final_overlap,
        "warnings": layout_warnings,
        "layoutBalance": layout_balance,
    }
    # 2026-12-31 已进行优化 fp=c1730648


def drawing_from_model(
    sw,
    model_path: str,
    views: list[str] | tuple = ("front", "top", "right", "iso"),
    paper: str = "a4",
    layout: dict | None = None,
    save_path: str | None = None,
    saver=None,
    scale: float | None = 1.0,
    title: str | None = None,
    code: str | None = None,
    material: str | None = None,
    auto_layout: bool | None = None,
    layout_margin_mm: float = 10.0,
    layout_gap_mm: float = 12.0,
    auto_annotate: bool = False,
    annotate_types: int = 32768,
    mark_model: bool = True,
    eliminate_duplicates: bool = True,
    layout_guard=None,
) -> dict[str, Any]:
    """从磁盘上的零件/装配投影出标准视图，返回图纸与每个视图的落位。

    `saver` 是保存函数（`saver(doc, path) -> dict`），由调用方注入：
    真正的 SaveAs 封装在 forge_server 里，这里直接 import 会循环导入。

    `layout_guard`（T41，可选）是存盘前的回调 `(autoLayoutReport, paper_mm,
    sheet_scale) -> dict|None`；返回 `{"blocked": True, ...}` 时**不写盘**，
    出图结果照常返回并把该 dict 挂在 `layoutBlocked` 上，由 op 层转成失败回包。
    """
    model_path = os.path.abspath(model_path)
    if not os.path.isfile(model_path):
        raise SwError("NO_FILE：找不到模型文件 %s（工程图必须从磁盘读模型）" % model_path)
    tpl, paper_size = drawing_template_path(paper)
    if not os.path.isfile(tpl):
        raise SwError("NO_TEMPLATE：图纸模板不存在 %s" % tpl)

    kinds = [str(k).strip().lower() for k in (views or []) if str(k).strip()]
    if not kinds:
        raise SwError("BAD_REQUEST：views 不能为空")
    unknown = [k for k in kinds if k not in DRAWING_VIEW_NAMES]
    if unknown:
        raise SwError("BAD_REQUEST：不认识的视图 %s。可用：%s"
                      % ("、".join(unknown), " / ".join(DRAWING_VIEW_NAMES)))

    key = str(paper).strip().lower()
    do_auto_layout = (layout is None) if auto_layout is None else bool(auto_layout)
    spots = dict((layout or {}).get("spots") or {}) if isinstance(layout, dict) else {}
    if isinstance(layout, dict) and not spots:
        spots = {k: v for k, v in layout.items() if isinstance(v, (list, tuple)) and len(v) >= 2}
    if not spots:
        spots = dict(DRAWING_LAYOUT.get(key, DRAWING_LAYOUT["a4"]))
    # 没给位置的补到图框右下角错开摆，别叠在一起
    for i, k in enumerate(kinds):
        if k not in spots:
            spots[k] = (float(paper_size[0]) * 0.35 + i * 30.0, float(paper_size[1]) * 0.35)

    drw = _value(sw, "NewDocument", tpl, 0, 0, 0)
    if drw is None:
        raise SwError("NEW_FAILED：建不出工程图（模板 %s）" % tpl)
    _activate_doc(drw)

    attempts: list[dict[str, Any]] = []
    made: list[dict[str, Any]] = []
    for kind in kinds:
        x_mm, y_mm = float(spots[kind][0]), float(spots[kind][1])
        hit = None
        for cand in DRAWING_VIEW_NAMES[kind]:
            t0 = time.perf_counter()
            try:
                v = _value(drw, "CreateDrawViewFromModelView3",
                           model_path, cand, x_mm * MM, y_mm * MM, 0.0)
                ms = int((time.perf_counter() - t0) * 1000)
                ok = v is not None
                attempts.append({"kind": kind, "name": cand, "ok": ok, "ms": ms})
                if ok:
                    hit = {"kind": kind, "usedName": cand,
                           "view": str(_value(v, "Name")),
                           "xMm": x_mm, "yMm": y_mm, "ms": ms,
                           "_obj": v}
                    break
            except Exception as exc:  # noqa: BLE001
                attempts.append({"kind": kind, "name": cand, "ok": False,
                                 "ms": int((time.perf_counter() - t0) * 1000),
                                 "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
        if hit is None:
            tried = " → ".join(a["name"] for a in attempts if a["kind"] == kind)
            # 整张图纸都白做了，关掉再报，别留一个半成品抢活动位
            try:
                title = doc_title(drw)
                sw.CloseDoc(title)
            except Exception:  # noqa: BLE001
                pass
            raise SwError(
                "VIEW_FAILED：%s 视图建不出来（试过 %s）。"
                "中文版 SW 只认 `*前视` 这类本地化名，英文名会静默返回 None；"
                "另确认模型文件存在且能被本机 SW 打开。" % (kind, tried)
            )
        made.append(hit)

    # 比例必须**先把视图从"使用图纸比例"切出来，再写 ScaleDecimal**：
    # 新建的视图 `UseSheetScale=True`（模板图纸比例 2:1），此时 ScaleDecimal 是派生值，
    # 直接写会被覆盖回 2.0（probe_dwg5 定案）。
    # 另外两个坑：① `View.SetScale(...)` 在本机后期绑定下 AttributeError，只能属性赋值；
    # ② `CreateDrawViewFromModelView3` 返回的是临时 wrapper，对它赋值不落到真实视图上 ——
    #    必须重新 GetFirstView 遍历拿对象，按名字回填。
    if scale is not None:
        by_name = {h["view"]: h for h in made}
        vv = _value(drw, "GetFirstView")
        guard = 0
        while vv is not None and guard < 200:
            guard += 1
            nm = str(_value(vv, "Name") or "")
            hit = by_name.get(nm)
            if hit is not None:
                try:
                    vv.UseSheetScale = False
                    vv.ScaleDecimal = float(scale)
                    hit["scale"] = round(float(_value(vv, "ScaleDecimal")), 4)
                    try:
                        ratio = _value(vv, "ScaleRatio") or ()
                        hit["scaleRatio"] = [round(float(x), 4) for x in ratio]
                    except Exception:  # noqa: BLE001
                        hit["scaleRatio"] = None
                except Exception as exc:  # noqa: BLE001
                    hit["scale"] = None
                    hit["scaleError"] = f"{type(exc).__name__}: {str(exc)[:100]}"
            try:
                vv = _value(vv, "GetNextView")
            except Exception:  # noqa: BLE001
                break
        try:
            drw.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass
    for hit in made:
        hit.pop("_obj", None)

    # 图纸级比例也要显式压回 1:1：建完四视图后模板图纸比例会被带到 2:1，
    # 标题栏"比例"格链接的是图纸比例（不是各视图比例），不重置就显示 2:1。
    sheet_scale = None
    if scale is not None:
        try:
            sheet_scale = drawing_set_sheet_scale(drw, float(scale))
        except Exception as exc:  # noqa: BLE001
            sheet_scale = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}

    # 落位：默认走自动排版（按真实轮廓对齐 + 避开右下标题栏），显式 layout
    # 或 autoLayout=false 时沿用旧 _fit_views_in_sheet 的“仅推回越界视图”兜底。
    auto_layout_report = None
    if do_auto_layout:
        try:
            auto_layout_report = _auto_layout_views(
                drw, made, paper_size,
                margin_mm=float(layout_margin_mm),
                gap_mm=float(layout_gap_mm))
        except Exception as exc:  # noqa: BLE001
            auto_layout_report = {"mode": "error",
                                  "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    try:
        view_fit = _fit_views_in_sheet(drw, made, paper_size)
    except Exception as exc:  # noqa: BLE001
        view_fit = [{"error": f"{type(exc).__name__}: {str(exc)[:120]}"}]

    # 标题栏联动：gb_a2/gb_a4 模板标题栏是 $PRPSHEET 链接注释，必须直接改
    # INote 才能在图面显示；drawing_link_title 内会回读验证（notes.verified）。
    title_links = None
    if any(x is not None and str(x) != "" for x in (title, code, material)):
        try:
            title_links = drawing_link_title(
                drw, name=title, code=code, material=material,
                model_path=model_path, sw=sw, write_model=False)
        except Exception as exc:  # noqa: BLE001
            title_links = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}

    # 可选自动尺寸导入（对应界面「模型项目」）；默认关闭，避免不改标题栏的出图
    # 场景突然多出一堆尺寸。autoAnnotate=true 时默认先补 MarkedForDrawing。
    annotate_report = None
    if auto_annotate:
        try:
            model_doc = None
            try:
                model_doc = drawing_referenced_model(drw).get("doc")
            except Exception:  # noqa: BLE001
                model_doc = None
            annotate_report = drawing_import_dimensions(
                drw, view_name=(made[0]["view"] if made else None),
                all_views=True, types=int(annotate_types),
                eliminate_duplicates=bool(eliminate_duplicates),
                model_doc=model_doc, mark_model=bool(mark_model))
            try:
                annotate_report["diameterSymbols"] = drawing_normalize_diameter_symbols(drw)
            except Exception as exc:  # noqa: BLE001
                annotate_report["diameterSymbols"] = {
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        except Exception as exc:  # noqa: BLE001
            annotate_report = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}

    saved = None
    layout_blocked = None
    if save_path:
        save_path = os.path.abspath(save_path)
        # T41：写盘前判定放在 os.makedirs 之前——被拦下时连目标目录都不建。
        if layout_guard is not None:
            try:
                verdict = layout_guard(auto_layout_report, paper_size,
                                       sheet_scale)
            except Exception as exc:  # noqa: BLE001 —— 判定异常不拦正常出图
                verdict = {"blocked": False,
                           "error": "%s: %s" % (type(exc).__name__,
                                               str(exc)[:160])}
            if isinstance(verdict, dict) and verdict.get("blocked"):
                layout_blocked = verdict
        if layout_blocked is None:
            os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
            if saver is None:
                raise SwError("BAD_REQUEST：给了 save_path 但没注入 saver")
            res = saver(drw, save_path) or {}
            if not res.get("ok"):
                raise SwError("SAVE_FAILED：图纸存不下来 %s（错误 %s）"
                              % (save_path, res.get("errors")))
            saved = save_path

    return {
        "ok": True,
        "op": "drawing",
        "drawing": doc_title(drw),
        "model": model_path,
        "template": os.path.basename(tpl),
        "paperMm": list(paper_size),
        "views": made,
        "viewObjects": _drawing_views(drw),
        "attempts": attempts,
        "sheetScale": sheet_scale,
        "titleLinks": title_links,
        "autoLayout": auto_layout_report,
        "viewFit": view_fit,
        "annotate": annotate_report,
        "saved": saved,
        "layoutBlocked": layout_blocked,
    }


DRAWING_TITLE_FIELDS = ("名称", "代号", "材料")


def drawing_set_sheet_scale(drw, scale: float = 1.0) -> dict[str, Any]:
    """把当前图纸（第一张）的图纸比例显式设为 scale（标题栏比例格跟随它）。

    ``ISheet.SetScale(Numerator, Denominator, ...)`` 要的是**比例的分子/分母**，
    不是小数：2026-12 现场把 ``(scale, scale)`` 传进去，1:2 就变成 ``0.5,0.5``，
    PDF 标题栏“比例”格原样显示 ``0.5,0.5``（T41 遗留项）。现在统一走
    ``drawing_params.scale_ratio`` 折成整数比，回包带上 label（如 1:2）便于核对。
    ``scale`` 支持小数或 "1:2"/"2:1" 字符串。
    """
    from drawing_params import parse_scale, scale_ratio  # 同目录，避免顶层环

    value = parse_scale(scale)
    num, den, label = scale_ratio(value)
    names = _value(drw, "GetSheetNames")
    sheet = drw.Sheet(names[0])
    sheet.SetScale(float(num), float(den), False, False)
    return {"sheet": str(names[0]), "scale": value, "numerator": num,
            "denominator": den, "label": label, "requested": scale}


def _set_custom_properties(cpm, mapping: dict[str, Any]) -> dict[str, str]:
    """写自定义属性（30=文本，1=覆盖已有）。空值跳过。"""
    written: dict[str, str] = {}
    for key, val in mapping.items():
        if val is None or str(val) == "":
            continue
        cpm.Add3(str(key), 30, str(val), 1)
        written[str(key)] = str(val)
    return written


def get_custom_properties(cpm) -> dict[str, str]:
    """读全部自定义属性 名→值。

    本机后期绑定下 Get3(Field,UseCached) 报"非选择性参数"（ValOut/Resolved 是
    必需 byref），GetAll 也不能无参调用；正确姿势是 GetAll(Names,Types,Values)
    三个 VT_BYREF|VT_VARIANT，第三个才是值（第二个是类型码，30=文本）。
    """
    try:
        import pythoncom
        from win32com.client import VARIANT

        def _byref_variant():
            return VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)

        names, types, values = _byref_variant(), _byref_variant(), _byref_variant()
        cpm.GetAll(names, types, values)
        out: dict[str, str] = {}
        for name, val in zip(names.value or (), values.value or ()):
            out[str(name)] = val
        return out
    except Exception:  # noqa: BLE001
        return {}


def _find_open_model(sw, model_path: str | None):
    """按绝对路径在已打开文档里找模型（用于模型级 $PRPSHEET 双写）；找不到返回 None。"""
    if not model_path:
        return None
    try:
        target = os.path.normcase(os.path.abspath(model_path))
    except Exception:  # noqa: BLE001
        return None
    for doc in open_documents(sw):
        try:
            p = doc_path(doc) or ""
            if p and os.path.normcase(os.path.abspath(p)) == target:
                return doc
        except Exception:  # noqa: BLE001
            continue
    return None


def _drawing_sheet_notes(drw) -> list[Any]:
    """读图纸格式/标题栏里的全部注释（GetFirstView().GetNotes，只读）。

    gb_a2/gb_a4 的「图样名称 / 图样代号 / 材料」是图纸格式注释，不在
    Sheet.TitleBlock 特性里（本机 Sheet.TitleBlock 返回 None）；首视图即图纸本身，
    GetNotes 能拿到 94 条注释，其中标题栏字段的 PropertyLinkedText 是
    ``$PRPSHEET:"名称"`` 这类公式。GetText 返回的是已解析/占位后的显示文字。
    """
    try:
        view = _value(drw, "GetFirstView")
        notes = _value(view, "GetNotes")
    except Exception:  # noqa: BLE001
        return []
    if notes is None:
        return []
    try:
        return [n for n in notes if n is not None]
    except TypeError:
        return [notes]


def _note_record(note) -> dict[str, Any]:
    rec: dict[str, Any] = {"name": "", "text": "", "propertyLink": ""}
    for key, attr in (("name", "GetName"), ("text", "GetText"),
                      ("propertyLink", "PropertyLinkedText")):
        try:
            val = _value(note, attr)
        except Exception:  # noqa: BLE001
            val = ""
        rec[key] = str(val) if val is not None else ""
    return rec


def _title_field_of_note(text: str, link: str) -> str | None:
    """按显示文本或属性链接识别标题栏字段；不识别的注释返回 None。"""
    text = str(text or "")
    link = str(link or "")
    if "图样名称" in text or "图样名称" in link:
        return "名称"
    if "图样代号" in text or "图样代号" in link:
        return "代号"
    if (("材质" in text or "材料" in text)
            and ("未指定" in text or "<未指定>" in text)):
        return "材料"
    for key in re.findall(r'\$PRP(?:SHEET)?\s*:\s*"([^"]+)"', link):
        if key in ("名称", "图样名称"):
            return "名称"
        if key in ("代号", "图样代号"):
            return "代号"
        if key in ("材料", "材质"):
            return "材料"
    return None


def drawing_title_notes(drw, name: str | None = None, code: str | None = None,
                        material: str | None = None) -> dict[str, Any]:
    """直接改写图纸格式里的标题栏注释，确保图面真正显示名称/代号/材料。

    背景（2026-12-25 双钩船锚实机）：gb_a2 模板标题栏三格是
    ``$PRPSHEET:"名称" / "代号" / "材料"`` 链接；旧 drawing_link_title 只写
    图纸级自定义属性，模型没打开时标题栏仍是占位文字「图样名称 / 图样代号 /
    材质 <未指定>」，但 API 返回成功。这里按 PropertyLinkedText 或占位文字定位
    具体 INote，用 INote.SetText 写入最终文字并重建回读确认，只改工程图自身，
    不改源零件；模板若换字段名，unresolvedFields 会明确暴露。
    """
    values: dict[str, str] = {}
    if name not in (None, ""):
        values["名称"] = str(name)
    if code not in (None, ""):
        values["代号"] = str(code)
    if material not in (None, ""):
        mat = str(material).strip()
        values["材料"] = mat if mat.startswith("材质") else "材质 %s" % mat

    notes = _drawing_sheet_notes(drw)
    if not notes:
        return {
            "available": False,
            "values": values,
            "changed": [],
            "already": [],
            "unresolvedFields": sorted(values),
            "verified": False,
            "note": "当前图纸/模板没有可读取的标题栏注释（GetFirstView().GetNotes 为空）",
        }

    targets: list[tuple[str, str, str, str]] = []  # noteName, field, old, new
    unchanged: list[dict[str, Any]] = []
    for n in notes:
        rec = _note_record(n)
        field = _title_field_of_note(rec["text"], rec["propertyLink"])
        if not field or field not in values:
            continue
        new_text = values[field]
        if rec["text"] == new_text:
            unchanged.append({"note": rec["name"], "field": field,
                              "text": rec["text"]})
            targets.append((rec["name"], field, rec["text"], new_text))
            continue
        try:
            n.SetText(new_text)
            targets.append((rec["name"], field, rec["text"], new_text))
        except Exception as exc:  # noqa: BLE001
            targets.append((rec["name"], field, rec["text"],
                            "__ERROR__:%s: %s" % (type(exc).__name__, str(exc)[:120])))

    try:
        _value(drw, "EditRebuild3")
    except Exception:  # noqa: BLE001
        pass
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass

    after_by_name: dict[str, dict[str, Any]] = {}
    for n in _drawing_sheet_notes(drw):
        rec = _note_record(n)
        if rec["name"]:
            after_by_name[rec["name"]] = rec

    changed: list[dict[str, Any]] = []
    matched_fields: set[str] = set()
    for note_name, field, old, new in targets:
        after = after_by_name.get(note_name, {}).get("text", "")
        ok = (after == new and not new.startswith("__ERROR__"))
        if ok:
            matched_fields.add(field)
        changed.append({
            "note": note_name, "field": field, "before": old,
            "value": new, "after": after, "ok": ok,
        })

    unresolved = sorted(f for f in values if f not in matched_fields)
    verified = bool(values) and not unresolved
    return {
        "available": True,
        "values": values,
        "changed": changed,
        "already": unchanged,
        "matchedFields": sorted(matched_fields),
        "unresolvedFields": unresolved,
        "verified": verified,
    }


def drawing_link_title(drw, name: str | None = None, code: str | None = None,
                       material: str | None = None, model_path: str | None = None,
                       sw=None, write_model: bool = True) -> dict[str, Any]:
    """写标题栏「名称/代号/材料」并确保图面显示生效。

    先写图纸级自定义属性（兼容旧行为）；模型已打开且 write_model=True 时同步
    模型级属性（drawing op 默认不写，避免参考零件变脏后保存工程图触发
    「必须保存零部件文档」模态框）。gb_a2/gb_a4 模板实际显示的是
    ``$PRPSHEET`` 链接注释，因此再直接改写对应 INote 并回读确认
    （见 drawing_title_notes）。返回值 notes.verified 是“图面确实生效”的
    判据，不再只看 Add3 返回。
    """
    mapping = {"名称": name, "代号": code, "材料": material}
    dcpm = drw.Extension.CustomPropertyManager("")
    drawing_written = _set_custom_properties(dcpm, mapping)

    model_written: dict[str, str] = {}
    model_open = False
    if sw is not None and write_model:
        model_doc = _find_open_model(sw, model_path)
        if model_doc is not None:
            model_open = True
            try:
                mcpm = model_doc.Extension.CustomPropertyManager("")
                model_written = _set_custom_properties(mcpm, mapping)
            except Exception as exc:  # noqa: BLE001
                model_written = {"error": f"{type(exc).__name__}: {str(exc)[:100]}"}

    notes = drawing_title_notes(drw, name=name, code=code, material=material)
    try:
        _value(drw, "EditRebuild3")
    except Exception:  # noqa: BLE001
        pass
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass
    return {
        "drawing": drawing_written,
        "model": model_written,
        "modelOpen": model_open,
        "notes": notes,
        "verified": bool(notes.get("verified")) if mapping_has_value(mapping) else True,
    }


def mapping_has_value(mapping: dict[str, Any]) -> bool:
    return any(v is not None and str(v) != "" for v in mapping.values())


NON_DRAWING_DIM_HOST_TYPES = {
    "RefPlane", "RefAxis", "RefPoint", "RefCurve", "RefSurface",
    "RefDatum", "Origin", "CoordSys", "CoordinateSystem",
    "DatumOrigin", "DatumTarget", "CenterOfMass", "Centerline", "CenterMark",
}
_SKETCH_DIM_PROBE_LIMIT = 32


def _is_non_drawing_dim_host(kind: str) -> bool:
    """构造/参考几何的宿主是否不应补标工程图尺寸（ProfileFeature 单独处理）。"""
    k = str(kind or "")
    return (k in NON_DRAWING_DIM_HOST_TYPES
            or k.startswith("Ref")
            or k.startswith("Datum")
            or k in ("Origin", "CoordSys", "CoordinateSystem"))


def _walk_model_features(model_doc) -> list[Any]:
    """遍历模型全部特征（含 HoleWzd 子特征链）。

    ``sw_read.tree_items`` 只沿 GetNextFeature 走子特征，HoleWzd 下的
    ``孔螺纹线1/2/3`` 挂在 GetNextSubFeature 兄弟链上，抓不到；这里双向都遍历。
    """
    out: list[Any] = []
    seen: set[tuple[str, str]] = set()

    def walk_chain(first, next_name: str) -> None:
        cur = first
        guard = 0
        while cur is not None and guard < 5000:
            guard += 1
            try:
                name = str(_value(cur, "Name") or "")
                kind = str(_value(cur, "GetTypeName2") or "")
            except Exception:  # noqa: BLE001
                break
            key = (name, kind)
            if key in seen:
                return
            seen.add(key)
            out.append(cur)
            sub = None
            try:
                sub = _value(cur, "GetFirstSubFeature")
            except Exception:  # noqa: BLE001
                sub = None
            if sub is not None:
                walk_chain(sub, "GetNextSubFeature")
            try:
                cur = _value(cur, next_name)
            except Exception:  # noqa: BLE001
                break

    try:
        first = _value(model_doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        first = None
    if first is not None:
        walk_chain(first, "GetNextFeature")
    return out


def _select_display_dim_by_name(model_doc, full_name: str):
    """按 FullName 选中模型尺寸，返回 IDisplayDimension（失败返回 None）。"""
    try:
        model_doc.ClearSelection2(True)
        ok = model_doc.Extension.SelectByID2(
            str(full_name), "DIMENSION", 0.0, 0.0, 0.0,
            False, 0, empty_dispatch(), 0)
        if not ok:
            return None
        return _value(model_doc.SelectionManager, "GetSelectedObject6", 1, -1)
    except Exception:  # noqa: BLE001
        return None


def _set_model_dim_marked(model_doc, full_name: str, value: bool,
                          fallback_dd=None) -> tuple[bool, str | None]:
    """写 MarkedForDrawing 并立即回读；优先按 FullName 选中对象写入。

    SW2025 后期绑定下，部分从 Feature.GetFirstDisplayDimension 拿到的
    DisplayDimension wrapper 直接赋值不落库（基准面2 实测 false 回读 True）；
    重新 SelectByID2("DIMENSION") 拿到的对象赋值才稳定。写后必回读校验。
    """
    target = bool(value)
    if full_name:
        sel = _select_display_dim_by_name(model_doc, full_name)
        if sel is not None:
            try:
                sel.MarkedForDrawing = target
                rb = bool(_value(sel, "MarkedForDrawing"))
                if rb == target:
                    return True, None
            except Exception as exc:  # noqa: BLE001
                last_err = "%s: %s" % (type(exc).__name__, str(exc)[:100])
        else:
            last_err = "SelectByID2 选不中"
    else:
        last_err = "缺 FullName"
    if fallback_dd is not None:
        try:
            fallback_dd.MarkedForDrawing = target
            rb2 = bool(_value(fallback_dd, "MarkedForDrawing"))
            if rb2 == target:
                return True, None
            last_err += "；fallback 回读仍为 %s" % rb2
        except Exception as exc:  # noqa: BLE001
            last_err += "；fallback 失败: %s" % str(exc)[:100]
    return False, last_err


def _feature_display_dim_items(model_doc, name: str, kind: str, feat) -> list[dict[str, Any]]:
    """枚举一个特征下全部 DisplayDimension。

    先走官方 GetFirstDisplayDimension/GetNext3；ProfileFeature 上 SW 只暴露
    第一条，AutoDimension2 产生的 D2/D3 等藏在参数表里，再用 Parameter 按
    D1..Dn 连续探测补全（只读盘点，不改尺寸值）。
    """
    items: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    def add_dd(dd, full_name: str = "") -> None:
        if dd is None:
            return
        fn = str(full_name or "")
        dim = None
        try:
            dim = _value(dd, "GetDimension2", 0)
            if not fn and dim is not None:
                fn = str(_value(dim, "FullName") or "")
        except Exception:  # noqa: BLE001
            dim = None
        if fn and fn in seen_names:
            return
        if fn:
            seen_names.add(fn)
        dim_type = None
        try:
            dim_type = _value(dd, "GetType")
            if callable(dim_type):
                dim_type = dim_type()
            dim_type = int(dim_type)
        except Exception:  # noqa: BLE001
            pass
        items.append({"fullName": fn, "dd": dd, "dimType": dim_type})

    dd = None
    try:
        dd = _value(feat, "GetFirstDisplayDimension")
    except Exception:  # noqa: BLE001
        dd = None
    guard = 0
    while dd is not None and guard < 256:
        guard += 1
        add_dd(dd)
        try:
            dd = _value(dd, "GetNext3")
        except Exception:  # noqa: BLE001
            dd = None

    if kind == "ProfileFeature":
        for i in range(1, _SKETCH_DIM_PROBE_LIMIT + 1):
            short = "D%d@%s" % (i, name)
            dim = None
            try:
                dim = model_doc.Parameter(short)
            except Exception:  # noqa: BLE001
                dim = None
            if dim is None:
                break
            try:
                fn = str(_value(dim, "FullName") or short)
            except Exception:  # noqa: BLE001
                fn = short
            if fn in seen_names:
                continue
            dd_sel = _select_display_dim_by_name(model_doc, fn)
            add_dd(dd_sel, fn)
    return items


def mark_model_dimensions_for_drawing(model_doc,
                                      repair_polluted: bool = True) -> dict[str, Any]:
    """把模型里该进工程图的尺寸置为 MarkedForDrawing，并清理已知污染。

    原设计链路（T42 审查结论）：
      - ``hole_std(autoDimension=true)`` → ``sketch_dimension_circles`` 会给孔
        草图补直径尺寸并置 MarkedForDrawing，这是工程图 Ø6.6/Ø11 的合法来源；
      - 因此不能按 ``@草图*`` 一刀切删/不标：ProfileFeature 上**已有**的直径
        尺寸保留，但只保留直径类（IDisplayDimension.GetType()==5），未标记的
        草图尺寸不再补标（避免构造草图线尺寸混进图面）；
      - 基准面/基准轴/参考几何的尺寸一律不补标；旧版 markModel 已标脏的
        （参考几何宿主、草图里的非直径尺寸）在 repair_polluted=True 时恢复
        为未标记，并在 ``repaired`` 里逐条列出，不静默改动；
      - 其余实体特征（拉伸/切除/孔/圆角/ICE 等）维持原“未标则补标”。

    注意 SolidityWorks 2025 实测：草图 D2/D3 在 GetFirstDisplayDimension 链
    里看不到，但 ModelDoc.Parameter("D2@草图10") + SelectByID2("DIMENSION")
    能读到同一个 IDisplayDimension 并改 MarkedForDrawing，所以这里按 D1..Dn
    探测只读盘点后再修。
    """
    scanned = marked = already = unmarked = skipped = 0
    repaired: list[dict[str, Any]] = []
    errors: list[str] = []
    if model_doc is None:
        return {"scanned": 0, "marked": 0, "already": 0,
                "unmarked": 0, "skipped": 0, "repaired": [], "errors": []}

    try:
        features = _walk_model_features(model_doc)
        feature_kinds: dict[str, str] = {}
        for feat in features:
            try:
                fn = str(_value(feat, "Name") or "")
                fk = str(_value(feat, "GetTypeName2") or "")
            except Exception:  # noqa: BLE001
                continue
            if fn:
                feature_kinds.setdefault(fn, fk)
        seen_full_names: set[str] = set()
        for feat in features:
            try:
                name = str(_value(feat, "Name") or "")
                kind = str(_value(feat, "GetTypeName2") or "")
            except Exception:  # noqa: BLE001
                continue
            # 同一个尺寸会被多个特征暴露（如凸台-拉伸2/草图5 都返回
            # D1@基准面2、CBORE 返回 Thru Hole Dia.@草图9），必须按 FullName
            # 去重，并按尺寸真正的宿主特征（FullName 第二段）分类，不能按
            # 暴露它的容器特征分类，否则会把参考/草图尺寸又补标回来。
            if kind in NON_DRAWING_DIM_HOST_TYPES or _is_non_drawing_dim_host(kind):
                pass
            elif kind != "ProfileFeature" and not kind:
                continue
            items = _feature_display_dim_items(model_doc, name, kind, feat)
            for item in items:
                dd = item["dd"]
                full_name = item["fullName"]
                if full_name:
                    if full_name in seen_full_names:
                        continue
                    seen_full_names.add(full_name)
                owner = name
                if full_name.count("@") >= 2:
                    owner = full_name.split("@")[1]
                host_kind = feature_kinds.get(owner, kind)
                scanned += 1
                dim_type = item["dimType"]
                try:
                    is_marked = bool(_value(dd, "MarkedForDrawing"))
                except Exception as exc:  # noqa: BLE001
                    errors.append("%s: 读 MarkedForDrawing 失败: %s"
                                  % (full_name or name, str(exc)[:100]))
                    continue

                if _is_non_drawing_dim_host(host_kind):
                    if not is_marked:
                        skipped += 1
                        continue
                    if not repair_polluted:
                        skipped += 1
                        continue
                    ok_set, err = _set_model_dim_marked(
                        model_doc, full_name, False, fallback_dd=dd)
                    if ok_set:
                        unmarked += 1
                        repaired.append({
                            "name": full_name, "host": owner,
                            "hostType": host_kind,
                            "dimType": dim_type,
                            "reason": "reference geometry host not for drawing",
                        })
                    else:
                        errors.append("%s: 清除参考几何标记失败: %s"
                                      % (full_name, err))
                    continue

                if host_kind == "ProfileFeature":
                    # hole_std 合法补标只产生直径尺寸；线性定位/构造尺寸不补标。
                    if not is_marked:
                        skipped += 1
                        continue
                    if dim_type == 5:  # swDimensionType_Diameter
                        already += 1
                        continue
                    if not repair_polluted:
                        skipped += 1
                        continue
                    ok_set, err = _set_model_dim_marked(
                        model_doc, full_name, False, fallback_dd=dd)
                    if ok_set:
                        unmarked += 1
                        repaired.append({
                            "name": full_name, "host": owner,
                            "hostType": host_kind,
                            "dimType": dim_type,
                            "reason": "sketch non-diameter dimension not from hole_std",
                        })
                    else:
                        errors.append("%s: 清除草图非直径标记失败: %s"
                                      % (full_name, err))
                    continue

                # 实体特征：保持“未标记 → 补标记”
                if is_marked:
                    already += 1
                else:
                    ok_set, err = _set_model_dim_marked(
                        model_doc, full_name, True, fallback_dd=dd)
                    if ok_set:
                        marked += 1
                    else:
                        errors.append("%s: 补标失败: %s"
                                      % (full_name or name, err))
    finally:
        try:
            model_doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass

    return {"scanned": scanned, "marked": marked, "already": already,
            "unmarked": unmarked, "skipped": skipped,
            "repaired": repaired, "errors": errors}


def sketch_dimension_circles(doc, sketch_name: str,
                              expected_dia_mm: float | None = None) -> dict[str, Any]:
    """给草图里的圆补直径驱动尺寸（AutoDimension2 全实体自动标注）。

    背景：hole_std 用 CreateCircle 按圆心+圆周点画圆，几何完全定义但没有
    直径驱动尺寸，工程图「模型项目」因此导不出 Ø6.6/Ø11。本机 AddDimension2
    在无 GUI 自动化下会返回 None/死锁，而 AutoDimension2 对纯圆草图实测
    rv=0、约 0.03s 生成直径（2026-12-11 p12）。同一草图内多个等径圆，SW 只
    生成一个直径尺寸（自动去重）。

    expected_dia_mm 给定时，只把数值匹配（±0.05）的新增尺寸计为直径并置
    MarkedForDrawing；不给则把所有新增尺寸都当直径（孔草图只有圆）。
    """
    _require_part(doc, "草图标注")
    entry_title = doc_title(doc)
    _activate_doc(doc, entry_title)

    profiles = [(n, f) for n, t, f in tree_items(doc) if t == "ProfileFeature"]
    hit = [f for n, f in profiles if n == sketch_name]
    if not hit:
        hit = [f for n, f in profiles if sketch_name in n]
    if not hit:
        raise SwError("NOT_FOUND：找不到草图 %r，现有 %s"
                      % (sketch_name, [n for n, _ in profiles]))
    feat = hit[0]
    real_name = next((n for n, f in profiles if f is feat), sketch_name)

    def _sketch_dim_names():
        names: set[str] = set()
        try:
            dd = _value(feat, "GetFirstDisplayDimension")
            while dd is not None:
                try:
                    dim = _value(dd, "GetDimension2", 0)
                    if dim is not None:
                        names.add(str(dim.FullName))
                except Exception:  # noqa: BLE001
                    pass
                dd = _value(dd, "GetNext3")
        except Exception:  # noqa: BLE001
            pass
        return names

    before = _sketch_dim_names()

    sm = _value(doc, "SketchManager")
    _clear_selection(doc)
    try:
        feat.Select2(False, 0)
    except Exception:  # noqa: BLE001
        pass
    autodim_err = None
    try:
        _value(sm, "InsertSketch", True)  # 选中草图后进入编辑
    except Exception as exc:  # noqa: BLE001
        raise SwError("COM_ERROR：进入草图 %s 失败：%s" % (real_name, exc))
    sk = _value(sm, "ActiveSketch")
    rv = None
    if sk is not None:
        try:
            rv = int(_value(sk, "AutoDimension2", 1, 1, -1, 1, -1))
        except Exception as exc:  # noqa: BLE001
            autodim_err = str(exc)[:150]
    else:
        autodim_err = "ActiveSketch=None"
    try:
        _value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    try:
        _value(sm, "InsertSketch", True)  # 退出草图
    except Exception:  # noqa: BLE001
        pass

    _activate_doc(doc, entry_title)
    all_dims: list[dict[str, Any]] = []
    dd = None
    try:
        dd = _value(feat, "GetFirstDisplayDimension")
    except Exception:  # noqa: BLE001
        dd = None
    while dd is not None:
        try:
            dim = _value(dd, "GetDimension2", 0)
            if dim is not None:
                fn = str(dim.FullName)
                val = round(float(dim.SystemValue) * 1000.0, 3)
                is_new = fn not in before
                match = expected_dia_mm is None or \
                    abs(val - float(expected_dia_mm)) <= 0.05
                if is_new and match:
                    try:
                        dd.MarkedForDrawing = True
                    except Exception:  # noqa: BLE001
                        pass
                all_dims.append({
                    "name": fn, "value_mm": val,
                    "marked": bool(_value(dd, "MarkedForDrawing")),
                    "new": is_new, "matched": match,
                })
        except Exception:  # noqa: BLE001
            pass
        try:
            dd = _value(dd, "GetNext3")
        except Exception:  # noqa: BLE001
            dd = None

    matched = [d for d in all_dims if d.get("matched", True)]
    created = [d for d in matched if d["new"]]
    return {
        "ok": bool(matched),
        "sketch": real_name,
        "return_code": rv,
        "expected_dia_mm": expected_dia_mm,
        "created": created,
        "existing": [d for d in matched if not d["new"]],
        "all_dims": all_dims,
        "error": None if (rv == 0 or matched) else autodim_err,
    }


def drawing_collect_dimension_values(drw) -> list[dict[str, Any]]:
    """遍历图纸所有视图的显示尺寸，返回 [{view,name,value_mm,marked}]。

    用于金样本断言「孔径确实进了工程图」——比 PDF 文本提取可靠（直径符号
    在 PDF 字体子集里可能是私有码，数字本身一般可提取）。

    2026-12-11 实测：IView.GetFirstDisplayDimension 链在本机对多数视图返回空，
    必须用 GetDisplayDimensionCount + GetDisplayDimensions() 数组（剖面视图
    也能拿到）；数组取不到时再退回 FirstDisplayDimension 链。
    """
    out: list[dict[str, Any]] = []

    def _emit(vname, dd):
        try:
            dim = _value(dd, "GetDimension2", 0)
            if dim is None:
                return
            out.append({
                "view": vname,
                "name": str(dim.FullName),
                "value_mm": round(float(dim.SystemValue) * 1000.0, 3),
                "marked": bool(_value(dd, "MarkedForDrawing")),
            })
        except Exception:  # noqa: BLE001
            pass

    vw = None
    try:
        vw = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    while vw is not None:
        vname = ""
        try:
            vname = str(_value(vw, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        if vname and not vname.startswith("图纸"):
            dds = None
            cnt = 0
            try:
                cnt = int(_value(vw, "GetDisplayDimensionCount"))
            except Exception:  # noqa: BLE001
                cnt = 0
            try:
                dds = _value(vw, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            if dds is None and cnt > 0:
                try:
                    dds = vw.IGetDisplayDimensions(cnt)
                except Exception:  # noqa: BLE001
                    dds = None
            if dds:
                for dd in dds:
                    _emit(vname, dd)
            else:
                dd = None
                try:
                    dd = _value(vw, "GetFirstDisplayDimension")
                except Exception:  # noqa: BLE001
                    dd = None
                while dd is not None:
                    _emit(vname, dd)
                    try:
                        dd = _value(dd, "GetNext3")
                    except Exception:  # noqa: BLE001
                        dd = None
        try:
            vw = _value(vw, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def drawing_normalize_diameter_symbols(drw, font_name: str = "Arial") -> dict[str, Any]:
    """把直径/半径尺寸前缀里的字面 ``<MOD-DIAM>`` / ``<MOD-RADIUS>`` 换成真实符号。

    实机根因（2026-12-11 p18/p20）：本机 AutoDimension2 给圆生成的是**线性尺寸 +
    字面前缀 token**（IDimension.GetType=0，并非真正的直径尺寸），SW 显示与 PDF
    导出都不解析 ``<MOD-DIAM>``，原样画出一串 ASCII。前缀是普通文本，用
    ``IDisplayDimension.SetText(1, "Ø")`` 替换即可，数值由主尺寸自动追加。

    只对命中的尺寸局部应用字体（默认 Arial，U+00D8 映射可靠、PDF 嵌入正常），
    **不写文档全局尺寸字体**，避免标题栏/其他尺寸被连带改字体（p19 全局改仿宋
    曾导致 PyMuPDF 渲染缺字）。替换后重建一次。
    """
    tf = None
    if font_name:
        try:
            tf = drw.Extension.GetUserPreferenceTextFormat(1, 0)
            tf.TypeFaceName = font_name
        except Exception:  # noqa: BLE001
            tf = None

    fixed: list[dict[str, Any]] = []
    vw = None
    try:
        vw = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return {"count": 0, "fixed": [], "font": font_name, "error": "no view"}

    while vw is not None:
        vname = ""
        try:
            vname = str(_value(vw, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        if vname and not vname.startswith("图纸"):
            dds = None
            cnt = 0
            try:
                cnt = int(_value(vw, "GetDisplayDimensionCount"))
            except Exception:  # noqa: BLE001
                cnt = 0
            try:
                dds = _value(vw, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            if dds is None and cnt > 0:
                try:
                    dds = vw.IGetDisplayDimensions(cnt)
                except Exception:  # noqa: BLE001
                    dds = None
            for dd in (dds or []):
                try:
                    prefix = _value(dd, "GetText", 1) or ""
                    try:
                        suffix = _value(dd, "GetText", 2) or ""
                    except Exception:  # noqa: BLE001
                        suffix = ""
                    # T42：统一走纯规则规划，除 <MOD-DIAM>/<MOD-RADIUS> 外，
                    # 也归一 TRUE R、ØM8→M8（含 prefix=Ø + suffix=M8 跨字段写法）。
                    plan = drawing_dim_text.plan_dimension_text(prefix, suffix)
                    if not plan["operations"]:
                        continue
                    dim = _value(dd, "GetDimension2", 0)
                    val = round(float(dim.SystemValue) * 1000.0, 3) if dim else None
                    # 统一走 T42 写入口：前缀含原生 token 时自动改整条覆写并回读，
                    # 避免 SetText(1,"Ø") 保存重开后被 SW 拼回 Ø<MOD-DIAM>。
                    from sw_drawing_anno import apply_dimension_text_to_dd
                    info = apply_dimension_text_to_dd(dd, text_format=tf)
                    if info.get("textOverride"):
                        new_prefix, new_suffix = "", ""
                        new_text = info.get("all") or ""
                    else:
                        new_prefix = info.get("prefix") or ""
                        new_suffix = info.get("suffix") or ""
                        new_text = new_prefix + new_suffix
                    fixed.append({"view": vname, "value_mm": val,
                                  "old": prefix + suffix,
                                  "oldPrefix": prefix, "oldSuffix": suffix,
                                  "new": new_text,
                                  "newPrefix": new_prefix,
                                  "newSuffix": new_suffix,
                                  "textOverride": bool(info.get("textOverride")),
                                  "persistenceGuarded": bool(info.get("persistenceGuarded"))})
                except Exception:  # noqa: BLE001
                    pass
        try:
            vw = _value(vw, "GetNextView")
        except Exception:  # noqa: BLE001
            break

    try:
        _value(drw, "EditRebuild3")
        _value(drw, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    return {"count": len(fixed), "fixed": fixed, "font": font_name}


def _model_hole_diameter_counts(model_doc, tol: float = 0.01) -> dict[float, int]:
    """数模型里圆柱面（孔壁）按直径分组的数量，返回 {dia_mm: count}。

    本机实测（2026-12-12，work\\probe_c_model_holes.py 读 G20 件）：
    ``Surface.CylinderParams[6]`` 是半径，**单位 m**，×1000 得 mm 半径、×2 得直径；
    G20 板上 3×Ø6.6 + 2×Ø10 通孔精确数成 {6.6:3, 10.0:2}。
    局限：外圆柱凸台同径也会被计入——本功能面向"工程图上的孔标注"，N 取
    max(图面条数, 模型孔数)，故模型漏数时退回图面口径，不会比现状更差。
    取不到面/参数时返回 {}（调用方按图面条数兜底）。
    """
    counts: dict[float, int] = {}
    if model_doc is None:
        return counts
    try:
        bodies = _value(model_doc, "GetBodies2", 0, True) or []
    except Exception:  # noqa: BLE001
        return counts
    for body in bodies:
        try:
            faces = _value(body, "GetFaces") or []
        except Exception:  # noqa: BLE001
            continue
        for face in faces:
            try:
                surf = _value(face, "GetSurface")
                if surf is None or not _value(surf, "IsCylinder"):
                    continue
                params = list(_value(surf, "CylinderParams"))
                dia = round(float(params[6]) * 1000.0 * 2.0, 3)
                if dia <= 0:
                    continue
                hit = next((k for k in counts if abs(k - dia) <= tol), None)
                key = hit if hit is not None else dia
                counts[key] = counts.get(key, 0) + 1
            except Exception:  # noqa: BLE001
                continue
    return counts


def _model_cosmetic_threads(model_doc, tol: float = 0.01) -> dict[str, Any]:
    """读取模型 CosmeticThread 的装饰螺纹定义（公称直径计数，独立于圆柱面统计）。

    实机事实（SW2025 SP5.0，2026-12-26 圆盘提手座_v2 probe）：
      - HoleWzd 子特征 ``孔螺纹线1/2/3`` 挂在 GetFirstSubFeature → GetNextSubFeature
        链上，Feature.GetDefinition() 可读：ThreadCallout='M8 Tapped Hole'、
        Diameter=0.0078m（7.8 = 孔标注显示值），M6 为 6.0；
      - 这与 ops_cosmetic.py 记录的独立 InsertCosmeticThread3 生成
        ``装饰螺纹线1`` 抛“找不到成员”是两类来源，不能把任一结论硬套到另一类；
      - 这里绝不静默吞错：读失败/缺字段都会进 errors，由合并回包原样带出。
    """
    out: dict[str, Any] = {"entries": [], "errors": []}
    if model_doc is None:
        return out
    visited: set[tuple[str, str]] = set()

    def walk(feat) -> None:
        name = "?"
        kind = "?"
        try:
            name = str(_value(feat, "Name") or "")
            kind = str(_value(feat, "GetTypeName2") or "")
        except Exception:  # noqa: BLE001
            pass
        key = (name, kind)
        if key in visited:
            return
        visited.add(key)
        if kind == "CosmeticThread":
            try:
                definition = _value(feat, "GetDefinition")
                if definition is None:
                    raise RuntimeError("GetDefinition 返回 None")
                callout = str(_value(definition, "ThreadCallout") or "")
                dia_raw = _value(definition, "Diameter")
                if dia_raw is None:
                    raise RuntimeError("GetDefinition 缺 Diameter")
                spec = drawing_dim_text.find_thread_spec(callout)
                if not spec:
                    raise RuntimeError("ThreadCallout 未识别出螺纹规格: %r" % callout)
                dia_mm = round(float(dia_raw) * 1000.0, 3)
                out["entries"].append({
                    "name": name,
                    "callout": callout,
                    "threadSpec": spec,
                    "diaMm": dia_mm,
                })
            except Exception as exc:  # noqa: BLE001
                out["errors"].append("%s: 读取 CosmeticThread 定义失败: %s"
                                     % (name, str(exc)[:140]))
        try:
            sub = _value(feat, "GetFirstSubFeature")
        except Exception:  # noqa: BLE001
            sub = None
        guard = 0
        while sub is not None and guard < 256:
            guard += 1
            walk(sub)
            try:
                sub = _value(sub, "GetNextSubFeature")
            except Exception:  # noqa: BLE001
                break

    try:
        top = _value(model_doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        top = None
    guard = 0
    while top is not None and guard < 5000:
        guard += 1
        walk(top)
        try:
            top = _value(top, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _display_dim_counts_by_dia(drw, tol: float = 0.01) -> list[dict[str, Any]]:
    """遍历图纸全部视图显示尺寸，按直径（mm）分组计数，返回 [{dia,count}] 按 dia 升序。"""
    vals: list[float] = []
    vw = None
    try:
        vw = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return []
    while vw is not None:
        vname = ""
        try:
            vname = str(_value(vw, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        if vname and not vname.startswith("图纸"):
            dds = None
            try:
                dds = _value(vw, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            for dd in (dds or []):
                try:
                    dim = _value(dd, "GetDimension2", 0)
                    if dim is not None:
                        vals.append(round(float(dim.SystemValue) * 1000.0, 3))
                except Exception:  # noqa: BLE001
                    pass
        try:
            vw = _value(vw, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    out: list[dict[str, Any]] = []
    for v in vals:
        if v <= 0:
            continue
        hit = next((o for o in out if abs(o["dia"] - v) <= tol), None)
        if hit is None:
            out.append({"dia": v, "count": 1})
        else:
            hit["count"] += 1
    out.sort(key=lambda o: o["dia"])
    return out


def _collect_merge_display_dims(drw, thread_by_name, tol):
    """遍历全部视图收集可合并的显示尺寸；GetFirstView 失败返回 None 沿用早退口径。"""
    found: list[dict[str, Any]] = []
    try:
        vw = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return None
    while vw is not None:
        vname = ""
        try:
            vname = str(_value(vw, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        if vname and not vname.startswith("图纸"):
            dds = None
            try:
                cnt = int(_value(vw, "GetDisplayDimensionCount"))
            except Exception:  # noqa: BLE001
                cnt = 0
            try:
                dds = _value(vw, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            if dds is None and cnt > 0:
                try:
                    dds = vw.IGetDisplayDimensions(cnt)
                except Exception:  # noqa: BLE001
                    dds = None
            for dd in (dds or []):
                try:
                    dim = _value(dd, "GetDimension2", 0)
                    if dim is None:
                        continue
                    val = round(float(dim.SystemValue) * 1000.0, 3)
                    if val <= 0:
                        continue
                    full_name = str(_value(dim, "FullName") or "")
                    owner = full_name.split("@")[1] if full_name.count("@") >= 2 else ""
                    try:
                        prefix = _value(dd, "GetText", 1)
                        suffix = _value(dd, "GetText", 2)
                    except Exception:  # noqa: BLE001
                        prefix, suffix = "", ""
                    prefix = "" if prefix is None else str(prefix)
                    suffix = "" if suffix is None else str(suffix)
                    spec = drawing_dim_text.find_thread_spec(prefix, suffix)
                    auto_callout = False
                    ent = thread_by_name.get(owner)
                    # 自动孔标注按“图面尺寸宿主是否是 CosmeticThread 且直径匹配”
                    # 判定，不能因为前缀里已混入 M8（历史污染/导入值）就当成
                    # 普通尺寸：SW 原生仍会追加 M8，前缀写 3×M8 会显示 3×M8M8。
                    if (ent is not None
                            and abs(float(ent.get("diaMm", 0.0)) - val) <= tol):
                        spec = str(ent.get("threadSpec") or "") or spec
                        auto_callout = bool(spec)
                    found.append({
                        "view": vname, "dd": dd, "dia": val,
                        "owner": owner, "prefix": prefix, "suffix": suffix,
                        "threadSpec": spec, "threadCallout": auto_callout,
                    })
                except Exception:  # noqa: BLE001
                    pass
        try:
            vw = _value(vw, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return found


def _bucket_merge_display_dims(found, tol):
    """按 (直径容差, 螺纹规格) 分组，避免同直径光孔/螺纹孔误合并。"""
    buckets: list[dict[str, Any]] = []
    for rec in found:
        spec_key = str(rec.get("threadSpec") or "").lower()
        hit = None
        for b in buckets:
            if abs(b["dia"] - rec["dia"]) <= tol and b["threadKey"] == spec_key:
                hit = b
                break
        if hit is None:
            buckets.append({
                "dia": rec["dia"], "threadKey": spec_key,
                "threadSpec": rec.get("threadSpec"),
                "items": [rec],
            })
        else:
            hit["items"].append(rec)
    buckets.sort(key=lambda b: (b["dia"], b["threadKey"]))
    return buckets


def drawing_merge_diameter_annotations(drw, dia_tolerance_mm: float = 0.01,
                                        model_doc=None) -> dict[str, Any]:
    """同视图内同直径孔只留 1 条标注，前缀写成「N×Ø」（如 3×Ø6.6）。

    实机取证（2026-12-12，work\\probe_c_p1_p2_p3.py 与 probe_c_delete*.py）：
      - ``InsertModelAnnotations4`` 的 ``eliminateDuplicates`` 只去同一次插入的重复，
        不同草图里的同径圆仍各导 1 条（3 个 Ø6.6 出 3 条），加工图不规范。
      - ``IDisplayDimension`` 没有 Delete/Select2；删冗余必须走
        ``dd.GetAnnotation().Select2(True, 0)`` 再 ``drw.EditDelete()``。
      - ``dd.Visible`` 与 ``ann.Visible=False`` 都不影响 PDF 输出，不能当删除用。
      - 保留条用 ``IDisplayDimension.SetText(1, "N×Ø")`` 改前缀，数值由主尺寸自动追加。
      - T42（2026-12-26）：螺纹尺寸常是 prefix=Ø / suffix=M8；只改前缀会拼成
        ``3×ØM8``。按 prefix/suffix 识别 M 规格后，螺纹组合输出 ``3×M8``。

    只动 annotate 已导入的显示尺寸：不重导、不改 types / eliminateDuplicates、不碰几何。
    默认由 ``ops_drawing.drawing_annotate`` 的 ``mergeSameDia=false`` 关闭，保证旧用例零变化。

    回包字段：groups 每组带 ``nSource``（"drawing"=N 取图面条数 / "model"=图面
    仅 1 条时由模型同径数补回）、``drawingCount``、``modelCount`` 各自保留；
    ``verified`` 三态——无可合并项且无错误为 None（并置 ``skipped=true``）、
    合并且重建后每径恰 1 条为 True、有错误或条数不为 1 为 False。

    T42 审查口径：
      - 公称螺纹直径计数（CosmeticThread.Diameter，7.8/6.0）与底孔圆柱面计数
        （6.8/5.0）分开，不混用 max()；分组按 (直径, 螺纹规格) 区分。
      - 图面 >=2 条时 N 只按图面条数，不被模型同径凸台/外圆柱放大；
        图面 ==1 条才用模型同径数量补 N。
      - 自动孔标注（threadCallout）只写 prefix="3×"、suffix=""，由 SW 原生
        追加 M8；图面最终文字校验在 ops_drawing 合并后导出 PDF 回读，
        独立回包字段 ``textVerified`` / ``textErrors``（离线无 PDF 时为 null）。
    """
    # 2026-12-31 已进行优化：拆出显示尺寸收集与分组辅助函数
    out: dict[str, Any] = {
        "enabled": True, "groups": [], "removed": 0, "added": 0, "leader": False,
        "after": [], "verified": None, "skipped": False, "errors": [],
        "textVerified": None, "textErrors": [],
    }
    tol = max(0.0, float(dia_tolerance_mm))
    model_hole_counts = _model_hole_diameter_counts(model_doc, tol)
    thread_info = _model_cosmetic_threads(model_doc, tol)
    thread_entries = thread_info.get("entries") or []
    thread_by_name = {e["name"]: e for e in thread_entries if e.get("name")}
    out["modelThreads"] = thread_entries
    out["modelThreadErrors"] = list(thread_info.get("errors") or [])

    # 遍历全部视图的显示尺寸（与 drawing_normalize_diameter_symbols 同口径）
    found = _collect_merge_display_dims(drw, thread_by_name, tol)
    if found is None:
        return out
    buckets = _bucket_merge_display_dims(found, tol)

    def thread_model_count(dia: float, spec: str | None) -> int:
        if not spec:
            return 0
        want = str(spec).lower()
        cnt = 0
        for e in thread_entries:
            if (str(e.get("threadSpec") or "").lower() == want
                    and abs(float(e.get("diaMm", 0.0)) - dia) <= tol):
                cnt += 1
        return cnt

    for b in buckets:
        items = b["items"]
        dia = b["dia"]
        thread_spec = b.get("threadSpec")
        is_thread = bool(thread_spec)
        # N 取数口径（2026-12-12 修订）：图面优先——图面上同径有几条标注就
        # 说明用户想合并几条，绝不因模型里还有同径凸台/轴而放大 N。
        #   图面 >=2 条：n=图面条数，完全不看模型数（G21 孔 vs 凸台反例）；
        #   图面 ==1 条：n=max(1, 模型同径数)，仅此情形靠模型补回被 SW 自动
        #               去重吞掉的数量信息（同一草图多圆/阵列孔裸 Ø）；
        #   图面 ==0 条：不处理。
        # 螺纹用 CosmeticThread 公称直径计数；光孔用圆柱面统计，两套分开。
        drawing_count = len(items)
        if is_thread:
            model_count = thread_model_count(dia, thread_spec)
            model_count_source = "cosmeticThread"
        else:
            model_count = model_hole_counts.get(
                next((c for c in model_hole_counts if abs(c - dia) <= tol), None), 0)
            model_count_source = "cylinderSurface"
        if drawing_count >= 2:
            n, n_source = drawing_count, "drawing"
        elif drawing_count == 1:
            n, n_source = max(1, model_count), "model"
        else:
            continue
        if n < 2:
            # 图面 1 条且模型也数不到第二条：裸 Ø 无需加前缀、也不算合并组；
            # 但单条自动孔标注若前缀被写成 Ø/3×M8（SW 还会原生追加 M8），
            # 仍要归一为「前缀空 + SW 追加 M6/M8」，否则图面是 ØM6 / M8M8。
            lead = items[0]
            auto_single = bool(
                is_thread and lead.get("threadCallout") and not lead.get("suffix"))
            if not auto_single:
                continue
            new_prefix, new_suffix = "", ""
            text = str(thread_spec or lead.get("threadSpec") or "")
            if lead["prefix"] == new_prefix and lead["suffix"] == new_suffix:
                continue
            out["groups"].append({
                "dia": dia, "count": 1,
                "drawingCount": drawing_count, "modelCount": model_count,
                "modelCountSource": model_count_source,
                "nSource": n_source, "text": text,
                "isThread": True,
                "threadSpec": thread_spec,
                "threadCallout": True,
                "normalizedOnly": True,
                "prefix": new_prefix, "suffix": new_suffix,
                "owners": [it.get("owner") for it in items],
            })
            try:
                lead["dd"].SetText(1, new_prefix)
                if lead["suffix"]:
                    lead["dd"].SetText(2, new_suffix)
            except Exception as exc:  # noqa: BLE001
                out["errors"].append("dia %g: 单条螺纹标注 SetText 失败: %s" % (
                    dia, str(exc)[:120]))
            continue
        lead = items[0]
        lead_prefix, lead_suffix = lead["prefix"], lead["suffix"]
        # 自动孔标注（prefix=Ø、suffix 为空，M8 由 SW 原生追加）走
        # thread_callout 分支：只写 prefix=3×，不写 suffix/M。
        use_thread_callout = bool(
            is_thread and any(it.get("threadCallout") for it in items)
            and not lead_suffix)
        plan = drawing_dim_text.plan_merge_callout(
            n, dia, lead_prefix, lead_suffix, thread_spec=thread_spec,
            thread_callout=use_thread_callout)
        text = plan["text"]
        out["groups"].append({
            "dia": dia, "count": n,
            "drawingCount": drawing_count, "modelCount": model_count,
            "modelCountSource": model_count_source,
            "nSource": n_source, "text": text,
            "isThread": bool(plan["thread"]),
            "threadSpec": plan["threadSpec"],
            "threadCallout": bool(use_thread_callout),
            "prefix": plan["prefix"], "suffix": plan["suffix"],
            "owners": [it.get("owner") for it in items],
        })
        # 冗余条：GetAnnotation().Select2 + EditDelete（只留第一条）；
        # 删除失败必须进 errors，不能静默吞掉——否则回包 groups 说已合并、
        # 图上却仍是 N 条，调用方被误导。
        if len(items) >= 2:
            for it in items[1:]:
                dd = it["dd"]
                label = ""
                try:
                    label = str(_value(dd, "Name") or "")
                except Exception:  # noqa: BLE001
                    pass
                try:
                    ann = _value(dd, "GetAnnotation")
                    if ann is None:
                        out.setdefault("errors", []).append(
                            "dia %g: 冗余标注无 Annotation，无法删除" % dia)
                        continue
                    try:
                        _value(drw, "ClearSelection2", True)
                    except Exception:  # noqa: BLE001
                        pass
                    if bool(ann.Select2(True, 0)):
                        try:
                            _value(drw, "EditDelete")
                            out["removed"] += 1
                        except Exception as exc:  # noqa: BLE001
                            out["errors"].append("dia %g: EditDelete 失败: %s" % (
                                dia, str(exc)[:120]))
                    else:
                        out["errors"].append(
                            "dia %g: 冗余标注 Select2 失败（label=%s）" % (dia, label))
                except Exception as exc:  # noqa: BLE001
                    out["errors"].append("dia %g: 删除异常: %s" % (
                        dia, str(exc)[:120]))
        # 保留条改前缀（普通孔 N×Ø，螺纹 N×M；自动孔标注只写前缀让 SW 追加 M）
        if n >= 2:
            try:
                if use_thread_callout:
                    lead["dd"].SetText(1, plan["prefix"])
                elif drawing_dim_text.has_native_symbol_prefix(lead_prefix):
                    # 前缀含 <MOD-DIAM>/<MOD-RADIUS> 时由 apply 自动转整条覆写，
                    # 防止重开后出现 2×Ø<MOD-DIAM>。
                    from sw_drawing_anno import apply_dimension_text_to_dd
                    apply_dimension_text_to_dd(
                        lead["dd"], prefix=plan["prefix"], suffix=plan["suffix"])
                else:
                    lead["dd"].SetText(1, plan["prefix"])
                    if plan["suffix"] != lead_suffix:
                        lead["dd"].SetText(2, plan["suffix"])
            except Exception as exc:  # noqa: BLE001
                out["errors"].append("dia %g: SetText 失败: %s" % (
                    dia, str(exc)[:120]))

    try:
        _value(drw, "EditRebuild3")
        _value(drw, "GraphicsRedraw2")
    except Exception as exc:  # noqa: BLE001
        out["errors"].append("rebuild 失败: %s" % str(exc)[:120])

    # 删除/重建后重新数一遍全图显示尺寸——断言不能只查 groups，否则
    # EditDelete 静默失败时回包仍写 count:3，图上却还是 3 条。
    after = _display_dim_counts_by_dia(drw, tol)
    out["after"] = after
    expected_counts: dict[float, int] = {}
    for g in out["groups"]:
        expected_counts[g["dia"]] = expected_counts.get(g["dia"], 0) + 1
    # verified 三态：无可合并项且无错误 → None + skipped=true（单孔零件不
    # 该显示成 false 像坏了）；有合并且全部验过 → true；有错误或重建后
    # 条数不为目标条数 → false。图面文字是否真的显示 3×M8 另由
    # textVerified 回读确认（离线 fake 无 PDF 时为 None，不伪装已验证）。
    if not out["groups"] and not out["errors"]:
        out["skipped"] = True
        out["verified"] = None
    elif out["errors"] or out.get("textErrors") or not all(
            next((a["count"] for a in after if abs(a["dia"] - d) <= tol), 0)
            == need for d, need in expected_counts.items()):
        out["verified"] = False
    else:
        out["verified"] = True
    return out
    # 2026-12-31 已进行优化 fp=ba0c40e9


def _view_dimension_count(view) -> int | None:
    try:
        return int(_value(view, "GetDisplayDimensionCount"))
    except Exception:  # noqa: BLE001
        return None


def drawing_import_dimensions(drw, view_name: str | None = None,
                              all_views: bool = True, types: int = 32768,
                              eliminate_duplicates: bool = True,
                              model_doc=None, mark_model: bool = False) -> dict[str, Any]:
    """把模型尺寸导入工程图（对应界面「模型项目」）。

    view_name 给定时先选中并激活该视图（AllViews=True 时仍以它为入口）；
    types 默认 32768=仅已标记为工程图的尺寸。mark_model=True 时先批量补标记。
    返回插入注解数与各视图尺寸数。
    """
    mark_info = None
    if mark_model and model_doc is not None:
        mark_info = mark_model_dimensions_for_drawing(model_doc)

    if view_name:
        drw.ClearSelection2(True)
        drw.Extension.SelectByID2(
            str(view_name), "DRAWINGVIEW", 0.0, 0.0, 0.0,
            False, 0, empty_dispatch(), 0)
        drw.ActivateView(str(view_name))

    drw.ClearSelection2(True)
    annots = drw.InsertModelAnnotations4(
        0, int(types), bool(all_views), bool(eliminate_duplicates),
        False, False, False, False)

    inserted = 0
    if annots is not None:
        try:
            inserted = len(annots)
        except Exception:  # noqa: BLE001
            inserted = 1

    per_view: list[dict[str, Any]] = []
    vv = _value(drw, "GetFirstView")
    guard = 0
    while vv is not None and guard < 200:
        guard += 1
        nm = str(_value(vv, "Name") or "")
        if nm and not nm.startswith("图纸"):
            per_view.append({"name": nm, "dimensions": _view_dimension_count(vv)})
        try:
            vv = _value(vv, "GetNextView")
        except Exception:  # noqa: BLE001
            break

    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass

    return {
        "inserted": inserted,
        "types": int(types),
        "allViews": bool(all_views),
        "duplicatesEliminated": bool(eliminate_duplicates),
        "entryView": view_name,
        "perView": per_view,
        "markModel": mark_info,
    }


def _normalize_line_mm(line) -> tuple[tuple[float, float], tuple[float, float]]:
    """接受 [[x1,y1],[x2,y2]] 或 [x1,y1,x2,y2]，返回两个端点（mm）。"""
    if len(line) == 2 and isinstance(line[0], (list, tuple)):
        (x1, y1), (x2, y2) = line
    elif len(line) == 4:
        x1, y1, x2, y2 = line
    else:
        raise SwError("BAD_REQUEST：line 必须是 [[x1,y1],[x2,y2]] 或 [x1,y1,x2,y2]")
    return (float(x1), float(y1)), (float(x2), float(y2))


def drawing_create_section(drw, parent_view: str, line_mm, place_mm,
                           label: str = "A", depth_mm: float = 200.0,
                           not_aligned: bool = True, reverse: bool = False,
                           auto_hatch: bool = True) -> dict[str, Any]:
    """在父视图上画剖切线并生成剖视图。

    parent_view：父视图名（如「工程图视图1」），会先激活。
    line_mm：剖切线两端，**父视图模型坐标**（前视即 XY，单位 mm）。
    place_mm：剖视图中心在图纸上的坐标 [x,y]（mm）；not_aligned=True 时生效。
    depth_mm：沿剖切方向的贯穿深度（mm），必须大于模型该方向尺寸，传 0 会空剖。
    not_aligned：True=自由放置（swCreateSectionView_NotAligned=1）；False=对齐投影。
    reverse：翻转剖切方向（Options 加 ChangeDirection=4）。
    """
    (x1, y1), (x2, y2) = _normalize_line_mm(line_mm)
    px, py = float(place_mm[0]), float(place_mm[1])

    before = {v["name"] for v in _drawing_views(drw)}

    drw.ActivateView(str(parent_view))
    drw.ClearSelection2(True)
    skm = drw.SketchManager
    seg = skm.CreateLine(x1 * MM, y1 * MM, 0.0, x2 * MM, y2 * MM, 0.0)
    if seg is None:
        raise SwError("SECTION_LINE_FAILED：剖切线没画出来（检查坐标是否在父视图模型范围内）")
    try:
        seg.Select2(False, 0)
    except Exception:  # noqa: BLE001
        pass

    options = (1 if not_aligned else 0) | (4 if reverse else 0)
    sec = drw.CreateSectionViewAt5(
        px * MM, py * MM, 0.0, str(label), int(options), None, float(depth_mm) * MM)
    if sec is None:
        raise SwError(
            "SECTION_VIEW_FAILED：CreateSectionViewAt5 返回空（剖切线未被识别/深度不足/"
            "放置点冲突）。可尝试加大 depth_mm、换 not_aligned=true、或翻转 reverse。")

    section_info: dict[str, Any] = {}
    try:
        ds = _value(sec, "GetSection")
        if ds is None:
            section_info["sectionDataMissing"] = True
        else:
            for meth, margs in (
                ("SetAutoHatch", (bool(auto_hatch),)),
                ("SetPartialSection", (False,)),
                ("SetReversedCutDirection", (bool(reverse),)),
            ):
                try:
                    getattr(ds, meth)(*margs)
                    section_info.setdefault("applied", []).append(meth)
                except Exception as exc:  # noqa: BLE001
                    section_info.setdefault("failed", []).append("%s: %s" % (meth, exc))
            try:
                section_info["label"] = str(_value(ds, "GetLabel"))
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        section_info["error"] = str(exc)

    try:
        _value(drw, "EditRebuild3")
    except Exception:  # noqa: BLE001
        pass
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass

    name = str(_value(sec, "Name") or "")
    pos = outline = None
    for v in _drawing_views(drw):
        if v["name"] == name:
            pos, outline = v.get("positionMm"), v.get("outlineMm")
            break
    after = [v for v in _drawing_views(drw) if v["name"] not in before]

    return {
        "name": name,
        "label": section_info.get("label", str(label)),
        "positionMm": pos,
        "outlineMm": outline,
        "depthMm": float(depth_mm),
        "options": int(options),
        "reverse": bool(reverse),
        "sectionInfo": section_info,
        "newViews": after,
    }


def drawing_referenced_model(drw) -> dict[str, Any]:
    """工程图 → 第一个带参考模型的视图所指的零件/装配文档。

    活动文档停在图纸上就能读模型属性，不用切窗口（2026-12-13 实测 31 条属性全部读到）。
    """
    kind = _doc_type(drw)
    if kind != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：model=drawing 只能在工程图上用（当前是%s）"
                      % DOC_TYPE_NAMES.get(kind, "未知"))
    try:
        view = _value(drw, "GetFirstView")
    except Exception as exc:  # noqa: BLE001
        raise SwError("PROP_READ_FAILED：工程图取不到视图链（%s）" % exc) from exc
    guard = 0
    while view is not None and guard < 200:
        guard += 1
        try:
            name = str(_value(view, "Name") or "")
        except Exception:  # noqa: BLE001
            name = ""
        if name and not name.startswith("图纸"):
            try:
                ref = view.ReferencedDocument
            except Exception:  # noqa: BLE001
                ref = None
            if ref is not None:
                return {"doc": ref, "view": name,
                        "path": doc_path(ref), "title": doc_title(ref)}
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    raise SwError("NO_MODEL：图纸里没有带参考模型的视图")


VIEW_TYPE_SHEET = 1                      # swDrawingViewTypes_e.swDrawingSheet


VIEW_TYPE_NAMES = {1: "sheet", 2: "section", 3: "detail", 4: "projected",
                   5: "auxiliary", 6: "standard", 7: "named", 8: "relative",
                   9: "detached", 10: "alternate"}


SW_SEL_EDGES = 1                         # swSelectType_e


SW_SEL_FACES = 2


SW_SEL_VERTICES = 3


SW_SEL_SKETCHSEGS = 10


SW_SEL_DIMENSIONS = 14


DWG_VISIBLE_TYPES = {"EDGE": SW_SEL_EDGES, "FACE": SW_SEL_FACES,
                     "VERTEX": SW_SEL_VERTICES, "SKETCHSEG": SW_SEL_SKETCHSEGS}


DWG_DIM_MAKERS = {"auto": "AddDimension2", "horizontal": "AddHorizontalDimension2",
                  "vertical": "AddVerticalDimension2",
                  "diameter": "AddDiameterDimension2", "radius": "AddRadialDimension2"}


PREF_INPUT_DIM_ON_CREATE = 10            # swUserPreferenceToggle_e.swInputDimValOnCreate


def _dwg_log(msg: str) -> None:
    """best-effort 日志（sw_com 里没有统一 log；宿主注入了同名函数就用它）。"""
    fn = globals().get("log")
    if callable(fn):
        try:
            fn(msg)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        print("[dwg] %s" % msg, file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass


def _xyz_mm(p, div: float = MM) -> tuple[float, float, float]:
    """点 → mm 三元组。`GetPoint` / `GetPosition` 返回米制 [x, y, z] 或 MathPoint。"""
    vals = None
    if isinstance(p, (tuple, list)):
        vals = list(p)
    elif p is not None:
        for names in (("X", "Y", "Z"), ("x", "y", "z")):
            try:
                vals = [getattr(p, n) for n in names]
                break
            except Exception:  # noqa: BLE001
                vals = None
        if vals is None:
            try:
                vals = list(_value(p, "ArrayData"))[:3]
            except Exception:  # noqa: BLE001
                vals = None
    if not vals:
        return (0.0, 0.0, 0.0)
    out = []
    for i in range(3):
        try:
            out.append(float(vals[i]) / float(div))
        except Exception:  # noqa: BLE001
            out.append(0.0)
    return (out[0], out[1], out[2])


def _view_transform(view):
    """`IView.ModelToViewTransform.ArrayData` → 16 个 double；取不到返回 None。

    本机实测可读，返回行主序 4×4；比例已含在 m0..m10 里，平移 m12..m14 单位是米。
    """
    try:
        mt = _value(view, "ModelToViewTransform")
        if mt is None:
            return None
        arr = [float(v) for v in _value(mt, "ArrayData")]
    except Exception:  # noqa: BLE001
        return None
    return arr if len(arr) >= 15 else None


def _mt_map(data, p_mm):
    """模型 mm → 图纸 mm。

    2026-12-13 G29 实测的 ArrayData 布局（**列主序 3×4 + 比例**，不是行主序 4×4）：
        [0..2]  x 轴向量   [3..5]  y 轴向量   [6..8]  z 轴向量
        [9..11] 平移（米） [12]   比例
    实测样例（前视、1:1、视图点 (75,110)）：[1,0,0, 0,1,0, 0,0,1, 0.075,0.11,-0.005, 1.0, ...]

    早期按行主序（m4/m8 当系数、m12 当平移）读，结果每条边都变成"水平"：
    方向判据全错、坐标整片落到 GetOutline 盒外 —— 这条断言在 G29 里钉死了。
    """
    x, y, z = float(p_mm[0]), float(p_mm[1]), float(p_mm[2])
    sc = 1.0
    if len(data) > 12:
        try:
            got = float(data[12])
            if got > 1e-12:
                sc = got
        except Exception:  # noqa: BLE001
            sc = 1.0
    return (sc * (x * data[0] + y * data[3] + z * data[6]) + data[9] * 1000.0,
            sc * (x * data[1] + y * data[4] + z * data[7]) + data[10] * 1000.0,
            sc * (x * data[2] + y * data[5] + z * data[8]) + data[11] * 1000.0)


def _view_outline_mm(view):
    """图纸空间包围盒 [xmin, ymin, xmax, ymax]（mm）；`GetOutline` 单位是米。"""
    try:
        raw = _value(view, "GetOutline")
    except Exception:  # noqa: BLE001
        return None
    if raw is None:
        return None
    try:
        vals = [float(v) * 1000.0 for v in list(raw)[:4]]
    except Exception:  # noqa: BLE001
        return None
    if len(vals) < 4:
        return None
    return [round(vals[0], 4), round(vals[1], 4), round(vals[2], 4), round(vals[3], 4)]


def _view_meta(view) -> tuple[str, int]:
    """(视图名, swDrawingViewTypes_e)；读不到就是 ("", 0)。"""
    name, vtype = "", 0
    try:
        name = str(_value(view, "Name") or "")
    except Exception:  # noqa: BLE001
        name = ""
    try:
        vtype = int(_value(view, "Type"))
    except Exception:  # noqa: BLE001
        vtype = 0
    return name, vtype


def _view_annotation_count(view):
    """IView 注解总数；老版本缺 GetAnnotationCount 时退回 GetAnnotations 长度。"""
    try:
        return int(_value(view, "GetAnnotationCount"))
    except Exception:  # noqa: BLE001
        pass
    try:
        raw = _value(view, "GetAnnotations")
        return len(list(raw)) if raw is not None else None
    except Exception:  # noqa: BLE001
        return None


def drawing_views(drw, include_sheet: bool = True) -> list[dict[str, Any]]:
    """遍历图纸所有视图（从 `GetFirstView` 起，**默认含图纸本身**）。

    2026-12-13 实测：老函数 drawing_collect_dimension_values 用名字前缀
    `not vname.startswith("图纸")` 把图纸过滤掉，于是图纸草图上标的尺寸
    （实测 图纸1 上就有 3 条）永远读不到。这里改用 `IView.Type`
    （1 = swDrawingSheet，反射 DLL 确认）判定，不再靠中文名字猜。

    P9：每视图补齐 positionMm（3 维，mm，centerMm 保留前两维兼容）、
    scaleRatio/useSheetScale/orientation 与 annotationCount（IView 注解数）。
    """
    out: list[dict[str, Any]] = []
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while view is not None and guard < 64:
        guard += 1
        name, vtype = _view_meta(view)
        kind = "sheet" if vtype == VIEW_TYPE_SHEET else "model"
        rec: dict[str, Any] = {
            "name": name,
            "type": vtype,
            "typeName": VIEW_TYPE_NAMES.get(vtype, "view"),
            "kind": kind,
            "outlineMm": _view_outline_mm(view),
            "positionMm": None,
            "centerMm": None,
            "scale": None,
            "scaleRatio": None,
            "useSheetScale": None,
            "orientation": None,
            "annotationCount": None,
            "dimCount": None,
        }
        try:
            pos = [round(v, 4) for v in _xyz_mm(_value(view, "Position"))]
            rec["positionMm"] = pos
            rec["centerMm"] = pos[:2]
        except Exception:  # noqa: BLE001
            pass
        try:
            rec["scale"] = round(float(_value(view, "ScaleDecimal")), 6)
        except Exception:  # noqa: BLE001
            pass
        try:
            ratio = _value(view, "ScaleRatio")
            if ratio is not None:
                rec["scaleRatio"] = [round(float(v), 6) for v in ratio] \
                    if isinstance(ratio, (tuple, list)) else round(float(ratio), 6)
        except Exception:  # noqa: BLE001
            pass
        try:
            rec["useSheetScale"] = bool(_value(view, "UseSheetScale"))
        except Exception:  # noqa: BLE001
            pass
        try:
            rec["orientation"] = str(_value(view, "GetOrientationName") or "") or None
        except Exception:  # noqa: BLE001
            pass
        rec["annotationCount"] = _view_annotation_count(view)
        try:
            rec["dimCount"] = int(_value(view, "GetDisplayDimensionCount"))
        except Exception:  # noqa: BLE001
            pass
        if include_sheet or kind != "sheet":
            out.append(rec)
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _view_find(drw, name: str = "", first_model: bool = True):
    """按名取 IView。空名 → 第一个模型视图（没有就退到图纸本身）。

    精确名优先，其次子串（"工程图视图1" vs "工程图视图1-剖面"）。
    一个都对不上抛 VIEW_NOT_FOUND 并把现有视图名列出来。
    """
    views: list[tuple[str, Any]] = []
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        raise SwError("VIEW_NOT_FOUND：这张图纸读不到任何视图")
    guard = 0
    while view is not None and guard < 64:
        guard += 1
        vname, vtype = _view_meta(view)
        views.append((vname, view))
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    if not views:
        raise SwError("VIEW_NOT_FOUND：这张图纸读不到任何视图")
    want = str(name or "").strip()
    if not want:
        if first_model:
            for vname, view in views:
                try:
                    if int(_value(view, "Type")) != VIEW_TYPE_SHEET:
                        return view
                except Exception:  # noqa: BLE001
                    continue
        return views[0][1]
    for vname, view in views:
        if vname == want:
            return view
    for vname, view in views:
        if want and (want in vname or vname in want):
            return view
    raise SwError("VIEW_NOT_FOUND：没有视图 %r（现有 %s）"
                  % (want, [v[0] for v in views]))


def read_derived_view(view) -> dict[str, Any]:
    """回读派生视图的原生父视图、标签、位置、比例与可见几何（T28 ③，只读不改图）。

    读取接口：
    `IView.Type`（2=剖视 3=局部放大）、`GetBaseView`、`GetSection`/`GetDetail`、
    `owner.GetLabel`、`IView.Position`、`IView.ScaleRatio`、`GetFaceHatchCount`、
    `GetVisibleComponents` + `GetVisibleEntityCount2(comp, 1)`、局部圆的
    `GetProfileItems()[0].GetCenterPoint2` / `GetRadius`。读不到的字段留 None，不抛错。
    """
    out: dict[str, Any] = {
        "kind": "", "label": "", "parentName": "", "positionMm": None, "scale": None,
        "visibleEdges": None, "hatchCount": None, "profileCenterMm": None, "radiusMm": None,
    }
    try:
        vtype = int(_value(view, "Type") or 0)
    except Exception:  # noqa: BLE001
        return out
    if vtype not in (2, 3):
        return out
    section = vtype == 2
    out["kind"] = "section" if section else "detail"
    parent = None
    owner = None
    try:
        parent = _value(view, "GetBaseView")
    except Exception:  # noqa: BLE001
        parent = None
    try:
        owner = _value(view, "GetSection" if section else "GetDetail")
    except Exception:  # noqa: BLE001
        owner = None
    if parent is not None:
        try:
            out["parentName"] = str(_value(parent, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
    if owner is not None:
        try:
            label = _value(owner, "GetLabel")
            if isinstance(label, (tuple, list)):
                label = label[0] if label else ""
            out["label"] = str(label or "")
        except Exception:  # noqa: BLE001
            pass
    try:
        pos = _value(view, "Position") or (0.0, 0.0, 0.0)
        out["positionMm"] = [round(float(pos[0]) * 1000.0, 3), round(float(pos[1]) * 1000.0, 3)]
    except Exception:  # noqa: BLE001
        pass
    try:
        ratio = _value(view, "ScaleRatio") or ()
        if len(ratio) >= 2 and float(ratio[1]):
            out["scale"] = round(float(ratio[0]) / float(ratio[1]), 6)
    except Exception:  # noqa: BLE001
        pass
    try:
        comps = _value(view, "GetVisibleComponents") or ()
        if len(comps) == 1:
            out["visibleEdges"] = int(_value(view, "GetVisibleEntityCount2", comps[0], 1) or 0)
    except Exception:  # noqa: BLE001
        pass
    if section:
        try:
            out["hatchCount"] = int(_value(view, "GetFaceHatchCount") or 0)
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            items = _value(owner, "GetProfileItems") or ()
            if len(items) == 1:
                center = _value(items[0], "GetCenterPoint2") or ()
                if len(center) >= 2:
                    out["profileCenterMm"] = [round(float(center[0]) * 1000.0, 3),
                                              round(float(center[1]) * 1000.0, 3)]
                out["radiusMm"] = round(float(_value(items[0], "GetRadius")) * 1000.0, 3)
        except Exception:  # noqa: BLE001
            pass
    return out


def verify_derived(expected: dict, evidence: dict, tol_mm: float = 0.5) -> dict:
    """把派生视图回读值和请求逐项对齐（T28 ③），返回 {status, failures, checks}。

    清单口径「四项不一致即失败」：类型/父视图、label、图纸位置、比例（剖视另查剖面线）。
    回读不到的项记失败而不是冒充通过。
    """
    checks: dict[str, Any] = {}
    failures: list[str] = []

    def _note(key, ok, detail):
        checks[key] = {"ok": ok, "detail": detail}
        if not ok:
            failures.append("%s: %s" % (key, detail))

    kind = expected.get("kind")
    if kind:
        _note("kind", evidence.get("kind") == kind,
              "回读 %r，期望 %r" % (evidence.get("kind"), kind))
    parent = expected.get("parentName")
    if parent:
        _note("parentName", evidence.get("parentName") == parent,
              "回读 %r，期望 %r" % (evidence.get("parentName"), parent))
    label = expected.get("label")
    if label:
        _note("label", evidence.get("label") == label,
              "回读 %r，期望 %r" % (evidence.get("label"), label))
    want_pos = expected.get("positionMm")
    got_pos = evidence.get("positionMm")
    if want_pos and got_pos:
        delta = max(abs(float(got_pos[0]) - float(want_pos[0])),
                    abs(float(got_pos[1]) - float(want_pos[1])))
        _note("positionMm", delta <= tol_mm,
              "偏差 %.3f mm（容差 %.2f），回读 %s 期望 %s"
              % (delta, tol_mm, got_pos, list(want_pos)))
    elif want_pos:
        _note("positionMm", False, "回读不到视图位置")
    want_scale = expected.get("scale")
    if want_scale:
        got_scale = evidence.get("scale")
        _note("scale",
              got_scale is not None and abs(float(got_scale) - float(want_scale)) <= 1e-6,
              "回读 %r，期望 %r" % (got_scale, want_scale))
    if kind == "section":
        hatch = evidence.get("hatchCount")
        _note("hatch", hatch is not None and hatch > 0, "剖面线块数 %r" % (hatch,))
    edges = evidence.get("visibleEdges")
    if edges is None:
        _note("visibleEdges", False, "回读不到可见几何数")
    else:
        _note("visibleEdges", edges > 0, "可见边 %r" % (edges,))
    status = "pass" if not failures else "fail"
    return {"status": status, "ok": status == "pass", "failures": failures, "checks": checks}


def drawing_list_sections(drw) -> list[dict[str, Any]]:
    """列出当前图纸的所有剖视图（只读）：name/label/parentName/positionMm/hatchCount/visibleEdges。

    2026-12-31 壳体_v5.1：重复 drawing_section(label="A") 会悄悄追加同名
    「剖面视图 A-A」；这里作为 replaceExisting / delete / list 的统一口径。
    """
    rows: list[dict[str, Any]] = []
    try:
        objects = _view_objects_by_name(drw)
    except Exception:  # noqa: BLE001
        objects = {}
    for name, obj in objects.items():
        try:
            info = read_derived_view(obj)
        except Exception:  # noqa: BLE001
            continue
        if info.get("kind") != "section":
            continue
        row = {"name": name}
        row.update(info)
        rows.append(row)
    return rows


def drawing_delete_view(drw, view_name: str) -> dict[str, Any]:
    """按视图名删除模型/派生视图（优先 Extension.SelectByID2 + EditDelete）。

    旧脚本用 IView.Select4/Select2 报 AttributeError；这里统一走
    `drw.Extension.SelectByID2(name, "DRAWINGVIEW", 0,0,0, False, 0, empty_dispatch(), 0)`
    + `drw.EditDelete()` + 重读视图表确认已消失。
    """
    name = str(view_name or "").strip()
    out: dict[str, Any] = {"ok": False, "removed": False, "stillPresent": None,
                           "name": name, "selected": False, "error": ""}
    if not name:
        out["error"] = "BAD_REQUEST：view_name 不能为空"
        return out
    try:
        before = _view_objects_by_name(drw)
    except Exception as exc:  # noqa: BLE001
        out["error"] = "READ_VIEWS_FAILED: %s" % exc
        return out
    if name not in before:
        out["error"] = "VIEW_NOT_FOUND"
        return out
    try:
        _clear_selection(drw)
    except Exception:  # noqa: BLE001
        pass
    selected = False
    last_err = ""
    try:
        ext = _value(drw, "Extension")
        if ext is not None:
            selected = bool(_value(
                ext, "SelectByID2", name, "DRAWINGVIEW",
                0.0, 0.0, 0.0, False, 0, empty_dispatch(), 0))
    except Exception as exc:  # noqa: BLE001
        last_err = "%s: %s" % (type(exc).__name__, exc)
    out["selected"] = selected
    if not selected:
        # 兜底：直接对 IView 尝试 Select2(False,0)（部分版本可用，失败不抛）。
        try:
            view = before.get(name)
            if view is not None:
                selected = bool(_value(view, "Select2", False, 0))
                out["selected"] = selected
        except Exception as exc:  # noqa: BLE001
            last_err = last_err or ("%s: %s" % (type(exc).__name__, exc))
    if not selected:
        out["error"] = "SELECT_FAILED：%s" % (last_err or "SelectByID2/Select2 都未选中视图")
        return out
    try:
        _value(drw, "EditDelete")
    except Exception as exc:  # noqa: BLE001
        out["error"] = "DELETE_CALL_FAILED：%s: %s" % (type(exc).__name__, exc)
    finally:
        try:
            _clear_selection(drw)
        except Exception:  # noqa: BLE001
            pass
    try:
        after = _view_objects_by_name(drw)
        still = name in after
    except Exception as exc:  # noqa: BLE001
        still = None
        out["error"] = out["error"] or ("VERIFY_FAILED: %s" % exc)
    out["stillPresent"] = still
    out["removed"] = (still is False)
    out["ok"] = bool(out["removed"])
    if not out["ok"] and not out["error"]:
        out["error"] = "DELETE_NOT_APPLIED：EditDelete 后视图仍在，可能被视图锁定/受保护"
    return out
