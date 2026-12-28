# -*- coding: utf-8 -*-
"""工程图幅面/比例适配建议与标题栏碰撞检查（T41，纯规则、不依赖 COM）。

与 ``sw_drawing._auto_layout_views`` 共用同一套标题栏预留区口径：
右下角预留 ``min(180, max(80, 纸宽 * 0.34)) × min(60, max(36, 纸高 * 0.15))``，
安全边默认 10 mm。``drawing`` 出图后用本模块把 ``autoLayout`` 结果换算成
``paperSuggestion`` / ``scaleSuggestion``；``drawing_review`` 用本模块检查
每个视图轮廓是否压进右下标题栏预留区。
"""
from __future__ import annotations

from typing import Any

EPS = 1e-6

# 与 sw_drawing.DRAWING_TEMPLATES 保持同口径（横版优先建议；a4p 不用于自动换幅面）。
PAPER_SIZES_MM: dict[str, tuple[float, float]] = {
    "a4": (297.0, 210.0),
    "a3": (420.0, 297.0),
    "a2": (594.0, 420.0),
    "a1": (841.0, 594.0),
    "a0": (1189.0, 841.0),
}
PAPER_TEMPLATES: dict[str, str] = {
    "a4": "gb_a4.drwdot",
    "a3": "gb_a3.drwdot",
    "a2": "gb_a2.drwdot",
    "a1": "gb_a1.drwdot",
    "a0": "gb_a0.drwdot",
}
# GB/T 14690 优先采用的缩小比例；1:1 保留在首位，便于判断"当前就放得下"。
PREFERRED_SCALES: tuple[tuple[float, str], ...] = (
    (1.0, "1:1"),
    (0.5, "1:2"),
    (0.4, "1:2.5"),
    (0.2, "1:5"),
    (0.1, "1:10"),
    (0.05, "1:20"),
    (0.02, "1:50"),
    (0.01, "1:100"),
)


def _r(v, digits: int = 2):
    try:
        return round(float(v), digits)
    except (TypeError, ValueError):
        return None


def _scale_label(scale: float) -> str:
    for value, label in PREFERRED_SCALES:
        if abs(float(scale) - value) <= 1e-4:
            return label
    try:
        s = float(scale)
    except (TypeError, ValueError):
        return str(scale)
    if s <= 0:
        return str(scale)
    if s >= 1.0:
        return "%g:1" % s
    return "1:%g" % round(1.0 / s, 3)


def title_block_reserve_mm(paper_mm, margin_mm: float = 10.0) -> list[float]:
    """右下标题栏预留区（图纸 mm，左/下/右/上）。与 _auto_layout_views 同口径。"""
    width_mm, height_mm = float(paper_mm[0]), float(paper_mm[1])
    margin = max(0.0, float(margin_mm))
    reserve_w = min(180.0, max(80.0, width_mm * 0.34))
    reserve_h = min(60.0, max(36.0, height_mm * 0.15))
    return [
        round(width_mm - margin - reserve_w, 4),
        round(margin, 4),
        round(width_mm - margin, 4),
        round(margin + reserve_h, 4),
    ]


def paper_key_for_size(paper_mm) -> str | None:
    """按幅面 mm 反查模板关键字（允许 1 mm 容差）。"""
    try:
        w, h = float(paper_mm[0]), float(paper_mm[1])
    except (TypeError, ValueError, IndexError):
        return None
    for key, (pw, ph) in PAPER_SIZES_MM.items():
        if abs(w - pw) <= 1.0 and abs(h - ph) <= 1.0:
            return key
    if abs(w - 210.0) <= 1.0 and abs(h - 297.0) <= 1.0:
        return "a4p"
    return None


def _view_size_mm(rec: dict[str, Any]) -> tuple[float, float] | None:
    raw = rec.get("outlineAfterMm") or rec.get("targetOutlineMm") or rec.get("outlineMm")
    if not isinstance(raw, (list, tuple)) or len(raw) < 4:
        return None
    try:
        x0, y0, x1, y1 = (float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3]))
    except (TypeError, ValueError):
        return None
    return max(0.0, x1 - x0), max(0.0, y1 - y0)


def required_content_mm(layout_report: dict[str, Any]) -> list[float] | None:
    """从自动布局视图清单反算"按标准关系排一次所需的内容包围尺寸"。

    标准四视图优先按 front/top 同列、right/iso 在右的关系重建（不采用网格回退后
    被换行拉高的 blockMm）；非标准组合退回所有视图目标轮廓的包围盒。
    """
    if not isinstance(layout_report, dict):
        return None
    views = [v for v in (layout_report.get("views") or []) if isinstance(v, dict)]
    if not views:
        return None
    try:
        gap = float(layout_report.get("gapMm", 12.0))
    except (TypeError, ValueError):
        gap = 12.0
    items: list[tuple[str, float, float, list[float]]] = []
    for rec in views:
        size = _view_size_mm(rec)
        raw = rec.get("outlineAfterMm") or rec.get("targetOutlineMm") or rec.get("outlineMm")
        if size is None or not isinstance(raw, (list, tuple)) or len(raw) < 4:
            continue
        items.append((str(rec.get("kind") or ""), size[0], size[1], list(raw)))
    if not items:
        return None

    std_set = {"front", "top", "right", "iso"}
    kinds = [it[0] for it in items]
    by_kind = {it[0]: it for it in items}
    if (kinds and len(set(kinds)) == len(kinds)
            and set(kinds).issubset(std_set) and "front" in by_kind):
        front = by_kind["front"]
        top = by_kind.get("top")
        right = by_kind.get("right")
        iso = by_kind.get("iso")
        col1_w = max(front[1], top[1] if top else 0.0)
        col1_h = front[2] + ((gap + top[2]) if top else 0.0)
        total_w = col1_w
        if right:
            total_w += gap + right[1]
        if iso:
            total_w += gap + iso[1]
        total_h = max(col1_h, right[2] if right else 0.0,
                      iso[2] if iso else 0.0)
        return [round(total_w, 2), round(total_h, 2)]

    x0 = min(it[3][0] for it in items)
    y0 = min(it[3][1] for it in items)
    x1 = max(it[3][2] for it in items)
    y1 = max(it[3][3] for it in items)
    return [round(max(0.0, x1 - x0), 2), round(max(0.0, y1 - y0), 2)]


def advise_layout(paper_mm, required_mm, margin_mm: float = 10.0,
                  scale: float = 1.0, overflow: bool = False,
                  overlaps_title_block: list[str] | None = None,
                  paper_key: str | None = None) -> dict[str, Any]:
    """根据当前幅面/所需内容/是否超限给出图幅与标准比例建议（纯计算）。"""
    width_mm, height_mm = float(paper_mm[0]), float(paper_mm[1])
    req_w, req_h = float(required_mm[0]), float(required_mm[1])
    margin = max(0.0, float(margin_mm))
    try:
        scale = float(scale)
    except (TypeError, ValueError):
        scale = 1.0
    overlaps = [str(x) for x in (overlaps_title_block or []) if x not in (None, "")]
    key = paper_key or paper_key_for_size([width_mm, height_mm])

    avail_w = max(0.0, width_mm - 2.0 * margin)
    avail_h = max(0.0, height_mm - 2.0 * margin)
    zone = title_block_reserve_mm([width_mm, height_mm], margin)
    reserve_h = zone[3] - zone[1]

    out: dict[str, Any] = {
        "status": "ok",
        "paperKey": key,
        "paperMm": [round(width_mm, 2), round(height_mm, 2)],
        "requiredContentMm": [round(req_w, 2), round(req_h, 2)],
        "availableMm": [round(avail_w, 2), round(avail_h, 2)],
        "titleBlockReserveMm": zone,
        "currentScale": scale,
        "currentScaleLabel": _scale_label(scale),
        "overflow": bool(overflow),
        "overlapsTitleBlock": overlaps,
        "paperSuggestion": None,
        "scaleSuggestion": None,
        "messages": [],
    }
    if req_w <= EPS or req_h <= EPS:
        return out
    if not overflow and not overlaps:
        return out

    out["status"] = "needsAdjustment"
    messages: list[str] = []
    if overflow:
        messages.append(
            "当前 %s 幅面可用 %.1f×%.1f mm 放不下 %.1f×%.1f mm 的内容（含间距）"
            % ((key or "自定义").upper(), avail_w, avail_h, req_w, req_h))
    if overlaps:
        messages.append("视图与右下标题栏预留区重叠：%s" % "、".join(overlaps))

    # 图幅建议：当前比例下，内容能放进安全边且高度让出标题栏预留区的最小横版图幅。
    for cand_key in ("a4", "a3", "a2", "a1", "a0"):
        if cand_key == key:
            continue
        pw, ph = PAPER_SIZES_MM[cand_key]
        c_avail_w = pw - 2.0 * margin
        c_avail_h = ph - 2.0 * margin
        c_zone = title_block_reserve_mm([pw, ph], margin)
        c_reserve_h = c_zone[3] - c_zone[1]
        if (req_w * scale <= c_avail_w + EPS
                and req_h * scale + c_reserve_h <= c_avail_h + EPS):
            label = cand_key.upper()
            out["paperSuggestion"] = {
                "key": cand_key,
                "label": label,
                "template": PAPER_TEMPLATES[cand_key],
                "paperMm": [pw, ph],
                "availableMm": [round(c_avail_w, 2), round(c_avail_h, 2)],
                "fitsAtCurrentScale": True,
                "note": "改用 %s（%g×%g mm）可在当前 %s 比例下容纳视图并避开标题栏"
                        % (label, pw, ph, _scale_label(scale)),
            }
            messages.append(out["paperSuggestion"]["note"])
            break

    # 比例建议：留在当前幅面，把视图缩到 GB 优先标准比例，同时给标题栏让出高度。
    usable_w = avail_w
    usable_h = max(0.0, avail_h - reserve_h)
    fit_ratio = min(1.0, usable_w / req_w if req_w > EPS else 1.0,
                    usable_h / req_h if req_h > EPS else 1.0)
    fit_ratio = max(0.0, fit_ratio)
    chosen = None
    standard = True
    for cand_scale, label in PREFERRED_SCALES:
        if cand_scale <= fit_ratio + 1e-9:
            chosen = (cand_scale, label)
            break
    if chosen is None and fit_ratio > EPS:
        chosen = (round(fit_ratio, 4), _scale_label(fit_ratio))
        standard = False
    if chosen is not None:
        cand_scale, label = chosen
        fits = (req_w * cand_scale <= usable_w + EPS
                and req_h * cand_scale + reserve_h <= avail_h + EPS)
        out["scaleSuggestion"] = {
            "scale": cand_scale,
            "label": label,
            "standard": standard,
            "paperKey": key,
            "paperMm": [round(width_mm, 2), round(height_mm, 2)],
            "fitRatio": round(fit_ratio, 4),
            "scaledContentMm": [round(req_w * cand_scale, 2),
                                round(req_h * cand_scale, 2)],
            "fits": bool(fits),
            "note": "留在 %s 幅面时，标准比例降至 %s 可完整放下并避开标题栏"
                    % ((key or "当前").upper(), label),
        }
        messages.append(out["scaleSuggestion"]["note"])
    out["messages"] = messages
    return out


def advise_drawing_result(result: dict[str, Any]) -> dict[str, Any] | None:
    """读取 drawing op 回包，生成适配建议（结果里没有自动布局时返回 None）。"""
    if not isinstance(result, dict):
        return None
    layout = result.get("autoLayout")
    if not isinstance(layout, dict):
        return None
    paper_mm = result.get("paperMm") or layout.get("paperMm")
    if not (isinstance(paper_mm, (list, tuple)) and len(paper_mm) >= 2):
        return None
    required = required_content_mm(layout)
    if not required:
        return None
    sheet_scale = result.get("sheetScale")
    scale = 1.0
    if isinstance(sheet_scale, dict) and sheet_scale.get("scale") is not None:
        try:
            scale = float(sheet_scale.get("scale"))
        except (TypeError, ValueError):
            scale = 1.0
    else:
        for v in (result.get("views") or []):
            if isinstance(v, dict) and v.get("scale") is not None:
                try:
                    scale = float(v.get("scale"))
                    break
                except (TypeError, ValueError):
                    continue
    return advise_layout(
        paper_mm,
        required,
        margin_mm=float(layout.get("marginMm", 10.0) or 10.0),
        scale=scale,
        overflow=bool(layout.get("overflow")),
        overlaps_title_block=list(layout.get("overlapsTitleBlock") or []),
    )


def check_title_block(views: list[dict[str, Any]], paper_mm,
                      layout_margin_mm: float = 10.0) -> dict[str, Any]:
    """检查模型视图轮廓是否与右下标题栏预留区相交（纯规则）。"""
    zone = title_block_reserve_mm(paper_mm, layout_margin_mm)
    collisions: list[dict[str, Any]] = []
    checked = 0
    for v in (views or []):
        if not isinstance(v, dict):
            continue
        if v.get("kind") == "sheet" or v.get("typeName") == "sheet":
            continue
        outline = v.get("outlineMm")
        if not (isinstance(outline, (list, tuple)) and len(outline) >= 4):
            continue
        try:
            x0, y0, x1, y1 = (float(outline[0]), float(outline[1]),
                              float(outline[2]), float(outline[3]))
        except (TypeError, ValueError):
            continue
        checked += 1
        ox0, oy0 = max(x0, zone[0]), max(y0, zone[1])
        ox1, oy1 = min(x1, zone[2]), min(y1, zone[3])
        ow, oh = ox1 - ox0, oy1 - oy0
        if ow > EPS and oh > EPS:
            collisions.append({
                "view": str(v.get("name") or ""),
                "outlineMm": [_r(x0, 3), _r(y0, 3), _r(x1, 3), _r(y1, 3)],
                "overlapRectMm": [_r(ox0, 3), _r(oy0, 3), _r(ox1, 3), _r(oy1, 3)],
                "overlapSizeMm": [_r(ow, 3), _r(oh, 3)],
            })
    return {
        "zoneMm": [_r(x, 3) for x in zone],
        "checkedViews": checked,
        "collisions": collisions,
    }

# ---------------- T41 版面利用 / 均衡布局（纯规则，零 COM） ----------------

# 阈值都是经验值：先按现有实机样本（提手座 A3 网格回退、3D18-H04 A3/0.5、壳体_v3 A2/1:2）
# 校准，后续有新样本再调；判定只出 WARN/建议，不阻断写盘。
BALANCE_DEFAULTS: dict[str, float] = {
    "min_ink_ratio": 0.12,   # 视图轮廓面积 / 可用区面积：低于此说明图面用得少
    "min_density": 0.30,     # 视图轮廓面积 / 块包围盒面积：低于此说明块内过疏
    "max_density": 0.92,     # 高于此说明视图挤在一起，可以加大间距
    "center_tol": 0.06,      # 块中心偏移（占可用区短边比例）容差；A2 上 30 mm 偏移要能报出来
    "band_ratio": 0.12,      # 单侧空带（占可用区短边比例）超过记"宽空带"
}

BALANCE_DEFAULT = BALANCE_DEFAULTS  # 兼容别名


def block_bottom_mm(total_h: float, paper_mm, margin_mm: float = 10.0,
                    reserve_h_mm: float | None = None) -> tuple[float, str]:
    """标准布局块的垂直落位（mm）：能整块避开右下标题栏带时在"带之上"居中。

    右下标题栏只占图纸底部 ``reserve_h`` 高的一条，视觉重心偏下；把块放在
    ``[margin, reserve_top]`` 这条带内居中，上下留白才对称，而不是在整张可用区
    居中后底部被标题栏顶住（现场"A3/0.5 四视图上半部偏空"就是这么来的）。
    块高超过带高时退回全可用区居中，由调用方再做逐视图避让。

    返回 ``(bottom_mm, mode)``，mode ∈ {"reserve_band", "centered"}。
    """
    height_mm = float(paper_mm[1])
    margin = max(0.0, float(margin_mm))
    avail_h = max(0.0, height_mm - 2.0 * margin)
    total_h = max(0.0, float(total_h))
    if reserve_h_mm is None:
        zone = title_block_reserve_mm(paper_mm, margin)
        reserve_h = max(0.0, zone[3] - zone[1])
    else:
        reserve_h = max(0.0, float(reserve_h_mm))
    band_h = avail_h - reserve_h
    if reserve_h > EPS and total_h <= band_h + EPS:
        # 带起点是标题栏顶（margin + reserve_h），终点是上安全边。
        return (round(margin + reserve_h + max(0.0, (band_h - total_h) / 2.0), 4),
                "reserve_band")
    return (round(margin + max(0.0, (avail_h - total_h) / 2.0), 4), "centered")


def _rect_of(rec) -> list[float] | None:
    if isinstance(rec, dict):
        raw = (rec.get("outlineAfterMm") or rec.get("targetOutlineMm")
               or rec.get("outlineMm"))
    else:
        raw = rec
    if not isinstance(raw, (list, tuple)) or len(raw) < 4:
        return None
    try:
        return [float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])]
    except (TypeError, ValueError):
        return None


def analyze_balance(rects, paper_mm, margin_mm: float = 10.0,
                    reserve_h_mm: float | None = None,
                    thresholds: dict[str, float] | None = None) -> dict[str, Any]:
    """量版面上的"用得够不够、匀不匀"（纯规则）。

    ``rects`` 可以是视图记录 dict（取 ``outlineAfterMm/targetOutlineMm/outlineMm``），
    也可以是 ``[x0,y0,x1,y1]`` 列表。返回利用率、块包围盒、四边留白与空带、
    块中心偏移、均衡判定与建议；只出结论不改坐标。
    """
    th = dict(BALANCE_DEFAULTS)
    th.update({k: float(v) for k, v in (thresholds or {}).items()})
    width_mm, height_mm = float(paper_mm[0]), float(paper_mm[1])
    margin = max(0.0, float(margin_mm))
    avail_w = max(0.0, width_mm - 2.0 * margin)
    avail_h = max(0.0, height_mm - 2.0 * margin)
    if reserve_h_mm is None:
        zone = title_block_reserve_mm(paper_mm, margin)
        reserve_h = max(0.0, zone[3] - zone[1])
    else:
        reserve_h = max(0.0, float(reserve_h_mm))

    boxes = []
    for rec in (rects or []):
        r = _rect_of(rec)
        if r is None:
            continue
        if r[2] - r[0] <= EPS or r[3] - r[1] <= EPS:
            continue
        boxes.append(r)
    out: dict[str, Any] = {
        "status": "ok" if boxes else "skipped",
        "paperMm": [round(width_mm, 2), round(height_mm, 2)],
        "availableMm": [round(avail_w, 2), round(avail_h, 2)],
        "titleBlockReserveHeighMm": round(reserve_h, 2),
        "viewCount": len(boxes),
        "blockMm": None,
        "usableBandMm": None,
        "viewAreaMm2": None,
        "blockAreaMm2": None,
        "inkRatio": None,
        "density": None,
        "marginsMm": None,
        "emptyBandsMm": None,
        "offCenterMm": None,
        "balanced": None,
        "issues": [],
        "suggestions": [],
    }
    if not boxes:
        return out

    bx0 = min(b[0] for b in boxes)
    by0 = min(b[1] for b in boxes)
    bx1 = max(b[2] for b in boxes)
    by1 = max(b[3] for b in boxes)
    block_w, block_h = max(0.0, bx1 - bx0), max(0.0, by1 - by0)
    view_area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes)
    block_area = block_w * block_h
    usable_area = avail_w * avail_h
    band_h = max(0.0, avail_h - reserve_h)

    margins = {
        "leftMm": round(max(0.0, bx0 - margin), 3),
        "bottomMm": round(max(0.0, by0 - margin), 3),
        "rightMm": round(max(0.0, margin + avail_w - bx1), 3),
        "topMm": round(max(0.0, margin + avail_h - by1), 3),
    }
    # 有效可用带（避开右下标题栏）内的留白：这才是视觉上"上下是否匀"的口径。
    band_bottom = margin + reserve_h      # 标题栏顶
    band_top = margin + avail_h           # 上安全边
    margins_band = {
        "bottomMm": round(max(0.0, by0 - band_bottom), 3),
        "topMm": round(max(0.0, band_top - by1), 3),
    }
    short_side = min(avail_w, avail_h) or 1.0
    band_limit = th["band_ratio"] * short_side
    empty_bands = [k for k, v in margins.items() if v > band_limit]
    if block_h <= band_h + EPS:
        empty_bands += ["band:" + k for k, v in margins_band.items() if v > band_limit]

    cx, cy = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
    if block_h <= band_h + EPS:
        target_cy = band_bottom + band_h / 2.0
    else:
        target_cy = margin + avail_h / 2.0
    target_cx = margin + avail_w / 2.0
    dx, dy = cx - target_cx, cy - target_cy

    ink_ratio = view_area / usable_area if usable_area > EPS else 0.0
    density = view_area / block_area if block_area > EPS else 0.0

    issues: list[dict[str, Any]] = []
    suggestions: list[dict[str, Any]] = []

    def _issue(sev, code, msg, **extra):
        item = {"severity": sev, "code": code, "message": msg}
        item.update(extra)
        issues.append(item)
        return item

    if ink_ratio < th["min_ink_ratio"]:
        _issue("WARN", "LAYOUT_UNDERUSED",
               "视图轮廓仅占可用区 %.1f%%（阈值 %.0f%%），幅面偏大或比例偏小"
               % (ink_ratio * 100.0, th["min_ink_ratio"] * 100.0),
               inkRatio=round(ink_ratio, 4))
        suggestions.append({
            "code": "SCALE_UP_OR_SHRINK_PAPER",
            "message": "可放大出图比例或换小一档幅面，让图形占满版面",
        })
    if block_area > EPS and density < th["min_density"]:
        _issue("WARN", "LAYOUT_TOO_SPARSE",
               "块内视图只占 %.1f%%（阈值 %.0f%%），视图间距过大"
               % (density * 100.0, th["min_density"] * 100.0),
               density=round(density, 4))
        suggestions.append({
            "code": "REDUCE_GAP",
            "message": "缩小视图间距（gapMm 现约按行/列统一值）可让块更紧凑",
        })
    if density > th["max_density"]:
        _issue("WARN", "LAYOUT_TOO_TIGHT",
               "块内视图占 %.1f%%（上限 %.0f%%），视图几乎贴在一起"
               % (density * 100.0, th["max_density"] * 100.0),
               density=round(density, 4))
        suggestions.append({
            "code": "INCREASE_GAP",
            "message": "加大视图间距让版面更舒展（仍要保持三视图对齐关系）",
        })
    if abs(dy) > th["center_tol"] * short_side:
        _issue("WARN", "LAYOUT_OFF_CENTER_V",
               "块在可用%s内垂直偏移 %.1f mm（容差 %.1f mm）"
               % ("带" if block_h <= band_h + EPS else "区", dy,
                  th["center_tol"] * short_side),
               offCenterMm=round(dy, 3))
        suggestions.append({
            "code": "REBALANCE_VERTICAL",
            "message": "把块在标题栏带之上的区域重新居中（block_bottom_mm 的 reserve_band 落位）",
            "moveDyMm": round(-dy, 2),
        })
    if abs(dx) > th["center_tol"] * short_side:
        _issue("WARN", "LAYOUT_OFF_CENTER_H",
               "块在可用区内水平偏移 %.1f mm（容差 %.1f mm）"
               % (dx, th["center_tol"] * short_side),
               offCenterMm=round(dx, 3))
        suggestions.append({
            "code": "REBALANCE_HORIZONTAL",
            "message": "把块左右居中",
            "moveDxMm": round(-dx, 2),
        })

    out.update({
        "blockMm": [round(bx0, 3), round(by0, 3), round(bx1, 3), round(by1, 3)],
        "usableBandMm": [round(margin + reserve_h, 3), round(margin + avail_h, 3)],
        "viewAreaMm2": round(view_area, 2),
        "blockAreaMm2": round(block_area, 2),
        "inkRatio": round(ink_ratio, 4),
        "density": round(density, 4),
        "marginsMm": margins,
        "marginsBandMm": margins_band,
        "emptyBandsMm": empty_bands,
        "offCenterMm": {"dxMm": round(dx, 3), "dyMm": round(dy, 3)},
        "balanced": not issues,
        "issues": issues,
        "suggestions": suggestions,
    })
    return out
