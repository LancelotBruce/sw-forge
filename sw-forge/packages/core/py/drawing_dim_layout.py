# -*- coding: utf-8 -*-
"""工程图尺寸标注互避让/自动摆位（T42，纯规则零 COM）。

输入是 `drawing_dimensions` 收集到的尺寸文字落点（图纸 mm）与文字内容，
输出最小位移的避让方案：只解决标注与标注的文字框重叠、越出纸边、压标题栏，
不改尺寸值、不重排视图、不估算图形墨迹。

约定：
- 文字落点 `textMm` 按 SW `IAnnotation.GetPosition()` 口径当作文字框中心；
  文字框大小按字高/字符类型估算（CJK 1.0h、ASCII 0.62h、符号 0.4h），
  多行按行数增高。
- 冲突连通分量里保留最早一条（索引最小）不动，其余按 8 方向逐圈外移，
  选位移最小且不撞已放置文字框/硬障碍/纸边的候选；找不到完全无冲突
  候选时保留原位并记入 `unresolved`，绝不硬挪到更糟的位置。
"""

from __future__ import annotations

from typing import Any, Iterable

DEFAULT_FONT_HEIGHT_MM = 3.5
DEFAULT_SPACING_MM = 1.5
DEFAULT_MARGIN_MM = 5.0
_MAX_RING = 12


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:  # noqa: BLE001
        return default


def _char_width_em(ch: str) -> float:
    code = ord(ch)
    if ch.isspace():
        return 0.35
    if code >= 0x2E80 or ch in "ØΦ⌀∅×±°":
        return 1.0
    if ch.isdigit() or ch.isalpha():
        return 0.62
    return 0.4


def _fallback_text(item: dict[str, Any]) -> str:
    val = item.get("valueMm")
    if val is None:
        return ""
    try:
        num = float(val)
    except Exception:  # noqa: BLE001
        return str(val)
    txt = ("%.2f" % num).rstrip("0").rstrip(".")
    return txt or "0"


def text_box_size_mm(text: Any, font_height_mm: float = DEFAULT_FONT_HEIGHT_MM) -> tuple[float, float]:
    """按字高估算文字框 (宽, 高) mm；空文字给最小占位框。"""
    h = max(0.5, _f(font_height_mm, DEFAULT_FONT_HEIGHT_MM))
    raw = str(text or "").strip()
    lines = raw.splitlines() if raw else [""]
    widest = 0.0
    for line in lines:
        em = sum(_char_width_em(ch) for ch in line)
        widest = max(widest, em)
    width = max(widest * h, h * 0.8) + h * 0.25
    height = max(1, len(lines)) * h * 1.35
    return (round(width, 3), round(height, 3))


def make_box(center_mm: Iterable[float], size_mm: tuple[float, float]) -> list[float]:
    x = _f(list(center_mm)[0])
    y = _f(list(center_mm)[1])
    w, h = float(size_mm[0]), float(size_mm[1])
    return [round(x - w * 0.5, 4), round(y - h * 0.5, 4),
            round(x + w * 0.5, 4), round(y + h * 0.5, 4)]


def boxes_overlap(a: Iterable[float], b: Iterable[float], pad_mm: float = 0.0) -> bool:
    """两矩形是否重叠（含 pad 外扩）；贴边不算重叠。"""
    ax0, ay0, ax1, ay1 = [float(v) for v in list(a)[:4]]
    bx0, by0, bx1, by1 = [float(v) for v in list(b)[:4]]
    p = max(0.0, _f(pad_mm))
    return not (ax1 + p <= bx0 or bx1 + p <= ax0 or ay1 + p <= by0 or by1 + p <= ay0)


def box_inside(box: Iterable[float], paper_mm: Iterable[float],
               margin_mm: float = DEFAULT_MARGIN_MM) -> bool:
    x0, y0, x1, y1 = [float(v) for v in list(box)[:4]]
    m = max(0.0, _f(margin_mm, DEFAULT_MARGIN_MM))
    pw, ph = [float(v) for v in list(paper_mm)[:2]]
    if pw <= 0 or ph <= 0:
        return True
    return x0 >= m - 1e-6 and y0 >= m - 1e-6 and x1 <= pw - m + 1e-6 and y1 <= ph - m + 1e-6


def _candidate_offsets(step_x: float, step_y: float,
                       max_ring: int = _MAX_RING) -> list[tuple[float, float]]:
    dirs = [(0, 1), (0, -1), (1, 0), (-1, 0),
            (1, 1), (-1, 1), (1, -1), (-1, -1)]
    out: list[tuple[float, float]] = []
    for k in range(1, max_ring + 1):
        ring = []
        for dx, dy in dirs:
            ox, oy = dx * step_x * k, dy * step_y * k
            ring.append((ox, oy))
        ring.sort(key=lambda p: (p[0] * p[0] + p[1] * p[1]))
        out.extend(ring)
    return out


def _hit_names(box: list[float], boxes: dict[str, list[float]],
               pad_mm: float, skip: str | None = None) -> list[str]:
    hits = []
    for name, other in boxes.items():
        if name == skip:
            continue
        if boxes_overlap(box, other, pad_mm):
            hits.append(name)
    return hits


def _obstacle_hits(box: list[float], obstacles: list[list[float]],
                   pad_mm: float = 0.0) -> int:
    return sum(1 for ob in obstacles if boxes_overlap(box, ob, pad_mm))


def plan_dimension_layout(
    dims: list[dict[str, Any]],
    paper_mm: Iterable[float] | None = None,
    obstacles: list[Iterable[float]] | None = None,
    font_height_mm: float = DEFAULT_FONT_HEIGHT_MM,
    spacing_mm: float = DEFAULT_SPACING_MM,
    margin_mm: float = DEFAULT_MARGIN_MM,
    max_ring: int = _MAX_RING,
) -> dict[str, Any]:
    """为尺寸文字算避让摆位；纯规则，不调 COM。

    每条 dim 需带 `name` 与 `textMm`（[x, y] 图纸 mm）；`text` 缺省时用
    `valueMm` 兜底估算宽度。返回 `placements`（每条含 beforeMm/afterMm/
    moved/displacementMm/boxBeforeMm/boxAfterMm/text/sizeMm）、
    `conflictsBefore`、`conflictsAfter`、`unresolved`、`summary`。
    """
    paper = [float(v) for v in list(paper_mm)[:2]] if paper_mm is not None else None
    obs: list[list[float]] = []
    for ob in obstacles or []:
        vals = [float(v) for v in list(ob)[:4]]
        if len(vals) == 4 and vals[2] > vals[0] and vals[3] > vals[1]:
            obs.append(vals)
    gap = max(0.0, _f(spacing_mm, DEFAULT_SPACING_MM))
    pad = gap * 0.5
    fh = max(0.5, _f(font_height_mm, DEFAULT_FONT_HEIGHT_MM))

    items: list[dict[str, Any]] = []
    for idx, d in enumerate(dims or []):
        pos = d.get("textMm")
        if not isinstance(pos, (list, tuple)) or len(pos) < 2:
            continue
        before = [round(_f(pos[0]), 4), round(_f(pos[1]), 4)]
        text = d.get("text")
        if text is None or str(text) == "":
            text = _fallback_text(d)
        text = str(text)
        size = text_box_size_mm(text, fh)
        box = make_box(before, size)
        items.append({
            "name": str(d.get("name") or ("dim_%d" % idx)),
            "index": idx,
            "view": str(d.get("view") or ""),
            "beforeMm": before,
            "text": text,
            "sizeMm": [size[0], size[1]],
            "boxBeforeMm": box,
        })

    names = [it["name"] for it in items]
    boxes: dict[str, list[float]] = {it["name"]: it["boxBeforeMm"] for it in items}
    before_pairs: list[dict[str, Any]] = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            if boxes_overlap(a["boxBeforeMm"], b["boxBeforeMm"], pad):
                before_pairs.append({"a": a["name"], "b": b["name"]})

    # 初始“干净”= 不撞任何其它标注、不压硬障碍、不出纸边。
    needs_move: set[str] = set()
    for it in items:
        nm = it["name"]
        others = _hit_names(it["boxBeforeMm"], boxes, pad, skip=nm)
        if others or _obstacle_hits(it["boxBeforeMm"], obs):
            needs_move.add(nm)
        elif paper is not None and not box_inside(it["boxBeforeMm"], paper, margin_mm):
            needs_move.add(nm)

    # 连通分量：每条冲突边连起来；分量内保留索引最小的一条，其余挪。
    parent = {nm: nm for nm in names}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for pair in before_pairs:
        union(pair["a"], pair["b"])
    by_index = {it["name"]: it["index"] for it in items}
    comps: dict[str, list[str]] = {}
    for nm in needs_move:
        comps.setdefault(find(nm), []).append(nm)
    frozen: set[str] = set()
    item_by_name = {it["name"]: it for it in items}

    def _initially_clear(nm: str) -> bool:
        it = item_by_name[nm]
        if _obstacle_hits(it["boxBeforeMm"], obs):
            return False
        if paper is not None and not box_inside(it["boxBeforeMm"], paper, margin_mm):
            return False
        return True

    for group in comps.values():
        # 只含单条的（例如只压标题栏/越界）不冻结；多条分量保最早一条，
        # 但若最早那条自己就压障碍/越界，则保留其中最早一条干净的。
        if len(group) >= 2:
            group.sort(key=lambda n: by_index.get(n, 0))
            keep = next((n for n in group if _initially_clear(n)), None)
            if keep is not None:
                frozen.add(keep)
    needs_move -= frozen

    placed: dict[str, list[float]] = {}
    # 先放不动的（含原本干净 + 分量保留项），再按原顺序放要挪的。
    for it in items:
        nm = it["name"]
        if nm not in needs_move:
            placed[nm] = list(it["boxBeforeMm"])

    unresolved: list[str] = []
    for it in items:
        nm = it["name"]
        if nm not in needs_move:
            continue
        w, h = it["sizeMm"]
        sx = max(w + gap, fh * 1.5)
        sy = max(h + gap, fh * 1.5)
        best: tuple[float, int, float, list[float]] | None = None
        best_pos: list[float] | None = None
        for ox, oy in _candidate_offsets(sx, sy, max_ring):
            pos = [round(it["beforeMm"][0] + ox, 4),
                   round(it["beforeMm"][1] + oy, 4)]
            box = make_box(pos, (w, h))
            hard = _obstacle_hits(box, obs)
            if paper is not None and not box_inside(box, paper, margin_mm):
                hard += 1
            hits = len(_hit_names(box, placed, pad))
            dist = (ox * ox + oy * oy) ** 0.5
            score = (hard * 10000.0 + hits * 1000.0 + dist, hits, dist, box)
            if best is None or score[:3] < best[:3]:
                best = score
                best_pos = pos
        # 只有“完全干净”的候选才采用；否则保留原位并报 unresolved。
        if best is not None and best[0] < 1000.0 and best_pos is not None:
            it["afterMm"] = best_pos
            it["boxAfterMm"] = make_box(best_pos, (w, h))
        else:
            it["afterMm"] = list(it["beforeMm"])
            it["boxAfterMm"] = list(it["boxBeforeMm"])
            unresolved.append(nm)
        placed[nm] = it["boxAfterMm"]

    for it in items:
        if "afterMm" not in it:
            it["afterMm"] = list(it["beforeMm"])
            it["boxAfterMm"] = list(it["boxBeforeMm"])
        dx = it["afterMm"][0] - it["beforeMm"][0]
        dy = it["afterMm"][1] - it["beforeMm"][1]
        it["moved"] = abs(dx) > 1e-6 or abs(dy) > 1e-6
        it["displacementMm"] = round((dx * dx + dy * dy) ** 0.5, 4)

    after_boxes = {it["name"]: it["boxAfterMm"] for it in items}
    after_pairs: list[dict[str, Any]] = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            if boxes_overlap(a["boxAfterMm"], b["boxAfterMm"], pad):
                after_pairs.append({"a": a["name"], "b": b["name"]})

    placements = [{
        "name": it["name"],
        "view": it["view"],
        "text": it["text"],
        "sizeMm": list(it["sizeMm"]),
        "beforeMm": list(it["beforeMm"]),
        "afterMm": list(it["afterMm"]),
        "boxBeforeMm": list(it["boxBeforeMm"]),
        "boxAfterMm": list(it["boxAfterMm"]),
        "moved": bool(it["moved"]),
        "displacementMm": it["displacementMm"],
    } for it in items]

    moved_count = sum(1 for p in placements if p["moved"])
    return {
        "placements": placements,
        "conflictsBefore": before_pairs,
        "conflictsAfter": after_pairs,
        "unresolved": unresolved,
        "summary": {
            "count": len(items),
            "conflictCountBefore": len(before_pairs),
            "conflictCountAfter": len(after_pairs),
            "movedCount": moved_count,
            "unresolvedCount": len(unresolved),
            "fontHeightMm": round(fh, 3),
            "spacingMm": round(gap, 3),
            "marginMm": round(_f(margin_mm, DEFAULT_MARGIN_MM), 3),
            "paperMm": paper,
            "obstacleCount": len(obs),
        },
    }