# -*- coding: utf-8 -*-
"""工程图结构快照与跨版本数值门（纯函数，不碰 COM，离线可测）。

为什么要它（2026-12-30）：`drawing_review` 已经能做单张图的图面自检（比例一致性、
越界、标注 token、模型尺寸导入），但它判断的是"这一张图本身对不对"，判断不了
"这次出图跟上次比，视图有没有漂、比例有没有被改、标注数值有没有变"。出图域此前
零离线覆盖，改 `sw_drawing` / `sw_drawing_anno` 之后只能靠实机肉眼看。

这里补的就是那一段：把两次采集结果做成同构快照，按名字配对后做数值比对，
位移用毫米容差、比例用严格相等、尺寸数值用毫米容差。口径与
`drawing_review` 的 `margin_mm` / `scale_tol` 保持一致，不另立一套。

配对键（与参考实现同构，但按本方字段名落地）：
  · 视图：`name`；无名时回落 `#<index>`
  · 尺寸：`name`；无名时回落 `view|valueMm|dimType`

快照来源：视图取 `drawing_review.build_report` 的 `views`（已是规整过的
`viewList`），尺寸取 `_collect_drawing_dims` 的结果。两者都是只读采集，
本模块不发起任何 COM 调用。
"""

from __future__ import annotations

from typing import Any, Iterable

SNAPSHOT_SCHEMA = "sw-forge-drawing-snapshot/1"
DIFF_SCHEMA = "sw-forge-drawing-structure-diff/1"

DEFAULT_POSITION_TOLERANCE_MM = 1.0
DEFAULT_SCALE_EPS = 1e-6
DEFAULT_VALUE_EPS_MM = 1e-6


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:  # NaN
        return None
    return out


def _round(value, digits: int = 4):
    num = _num(value)
    return None if num is None else round(num, digits)


def _pair(value) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    nums = [_num(value[0]), _num(value[1])]
    if any(x is None for x in nums):
        return None
    return [nums[0], nums[1]]


def _quad(value) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return None
    nums = [_num(x) for x in value[:4]]
    if any(x is None for x in nums):
        return None
    return nums


# ---------------------------------------------------------------- 快照

def normalize_view(raw: dict[str, Any], index: int = 0) -> dict[str, Any]:
    """把一个视图采集项规整成快照项（缺省值显式给 None，不留空洞）。"""
    raw = raw if isinstance(raw, dict) else {}
    pos = _pair(raw.get("positionMm") or raw.get("centerMm"))
    outline = _quad(raw.get("outlineMm"))
    scale = _num(raw.get("scale", raw.get("scaleDecimal")))
    try:
        dim_count = int(raw.get("dimCount", raw.get("displayDimensionCount")))
    except (TypeError, ValueError):
        dim_count = None
    try:
        ann_count = int(raw.get("annotationCount", raw.get("annotation_count")))
    except (TypeError, ValueError):
        ann_count = None
    name = str(raw.get("name") or "").strip()
    return {
        "name": name or "#%d" % int(index),
        "index": int(raw.get("index", index)),
        "typeName": raw.get("typeName") or "view",
        "kind": raw.get("kind") or "model",
        "positionMm": [_round(x) for x in pos] if pos else None,
        "outlineMm": [_round(x) for x in outline] if outline else None,
        "scale": _round(scale, 6),
        "dimCount": dim_count,
        "annotationCount": ann_count,
    }


def normalize_dim(raw: dict[str, Any]) -> dict[str, Any]:
    """把一个尺寸采集项规整成快照项。`valueMm` 缺失时用 `textMm` 兜底。"""
    raw = raw if isinstance(raw, dict) else {}
    value = _num(raw.get("valueMm"))
    if value is None:
        value = _num(raw.get("textMm"))
    texts = raw.get("texts")
    return {
        "name": str(raw.get("name") or "").strip(),
        "view": str(raw.get("view") or "").strip(),
        "viewKind": raw.get("viewKind") or "",
        "dimType": raw.get("dimType") or "",
        "valueMm": _round(value),
        "textMm": _round(raw.get("textMm")),
        "texts": [str(t) for t in texts] if isinstance(texts, (list, tuple)) else [],
    }


def snapshot(views: Iterable[dict[str, Any]] | None = None,
             dims: Iterable[dict[str, Any]] | None = None,
             sheet: dict[str, Any] | None = None,
             label: str = "") -> dict[str, Any]:
    """组装一份结构快照。视图/尺寸都可缺省，缺省即空清单。"""
    view_list = [normalize_view(v, i) for i, v in enumerate(views or []) if isinstance(v, dict)]
    dim_list = [normalize_dim(d) for d in (dims or []) if isinstance(d, dict)]
    sheet = sheet if isinstance(sheet, dict) else {}
    size = _pair(sheet.get("sizeMm"))
    return {
        "schema": SNAPSHOT_SCHEMA,
        "label": str(label or ""),
        "sheet": {
            "name": sheet.get("name") or "",
            "sizeMm": [_round(x, 2) for x in size] if size else None,
            "scale": _round(sheet.get("scale", sheet.get("scaleDecimal")), 6),
        },
        "views": view_list,
        "dims": dim_list,
    }


def snapshot_from_report(report: dict[str, Any],
                         dims: Iterable[dict[str, Any]] | None = None,
                         label: str = "") -> dict[str, Any]:
    """从 `drawing_review.build_report` 的结果直接取视图做快照。

    报告里只有视图清单与尺寸计数，没有逐条尺寸，所以尺寸仍由调用方从
    `_collect_drawing_dims` 传入。
    """
    report = report if isinstance(report, dict) else {}
    drawing = report.get("drawing") if isinstance(report.get("drawing"), dict) else {}
    sheet = {
        "name": drawing.get("sheet") or "",
        "sizeMm": drawing.get("sheetSizeMm"),
        "scale": drawing.get("sheetScale"),
    }
    return snapshot(views=report.get("views") or [], dims=dims, sheet=sheet, label=label)


# ---------------------------------------------------------------- 配对

def _view_key(item: dict[str, Any]) -> str:
    return str(item.get("name") or "")


def _dim_key(item: dict[str, Any]) -> str:
    name = str(item.get("name") or "")
    if name:
        return name
    value = item.get("valueMm")
    return "%s|%s|%s" % (item.get("view") or "", "" if value is None else value,
                        item.get("dimType") or "")


def _index(items: Iterable[dict[str, Any]], key_fn) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        key = key_fn(item)
        if not key:
            continue
        out.setdefault(key, item)  # 重名只取第一条，后续在 diff 里按数量差体现
    return out


# ---------------------------------------------------------------- 比对

def _moved(before: dict[str, Any], after: dict[str, Any], tolerance_mm: float):
    a = _pair(before.get("positionMm"))
    b = _pair(after.get("positionMm"))
    if a is None or b is None:
        return None
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    if abs(dx) > tolerance_mm or abs(dy) > tolerance_mm:
        return {"dx": _round(dx), "dy": _round(dy)}
    return None


def _scale_changed(before: dict[str, Any], after: dict[str, Any], scale_eps: float) -> bool:
    a = _num(before.get("scale"))
    b = _num(after.get("scale"))
    if a is None or b is None:
        return False
    return abs(a - b) > scale_eps


def diff_snapshots(before: dict[str, Any],
                   after: dict[str, Any],
                   position_tolerance_mm: float = DEFAULT_POSITION_TOLERANCE_MM,
                   scale_eps: float = DEFAULT_SCALE_EPS,
                   value_eps_mm: float = DEFAULT_VALUE_EPS_MM) -> dict[str, Any]:
    """两版结构快照做数值比对；`ok` 为 True 表示没有超出容差的变化。"""
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    tolerance = max(0.0, float(position_tolerance_mm or 0.0))
    scale_eps = max(0.0, float(scale_eps or 0.0))
    value_eps = max(0.0, float(value_eps_mm or 0.0))

    old_views = _index(before.get("views") or [], _view_key)
    new_views = _index(after.get("views") or [], _view_key)
    moved_views, rescaled_views, dim_count_changed = [], [], []
    for key, old in old_views.items():
        new = new_views.get(key)
        if not new:
            continue
        shift = _moved(old, new, tolerance)
        if shift:
            moved_views.append({"name": key, "dx": shift["dx"], "dy": shift["dy"],
                                "beforeMm": old.get("positionMm"),
                                "afterMm": new.get("positionMm")})
        if _scale_changed(old, new, scale_eps):
            rescaled_views.append({"name": key, "before": old.get("scale"),
                                  "after": new.get("scale")})
        if (old.get("dimCount") is not None and new.get("dimCount") is not None
                and old.get("dimCount") != new.get("dimCount")):
            dim_count_changed.append({"name": key, "before": old.get("dimCount"),
                                      "after": new.get("dimCount")})

    old_dims = _index(before.get("dims") or [], _dim_key)
    new_dims = _index(after.get("dims") or [], _dim_key)
    value_changed = []
    for key, old in old_dims.items():
        new = new_dims.get(key)
        if not new:
            continue
        a = _num(old.get("valueMm"))
        b = _num(new.get("valueMm"))
        if a is None or b is None:
            continue
        if abs(a - b) > value_eps:
            value_changed.append({"name": key, "view": old.get("view") or new.get("view") or "",
                                  "beforeMm": _round(a), "afterMm": _round(b),
                                  "deltaMm": _round(b - a)})

    sheet_before = before.get("sheet") if isinstance(before.get("sheet"), dict) else {}
    sheet_after = after.get("sheet") if isinstance(after.get("sheet"), dict) else {}
    sheet_change = {}
    if _scale_changed(sheet_before, sheet_after, scale_eps):
        sheet_change["scale"] = {"before": sheet_before.get("scale"),
                                 "after": sheet_after.get("scale")}
    size_before, size_after = _pair(sheet_before.get("sizeMm")), _pair(sheet_after.get("sizeMm"))
    if size_before and size_after and (abs(size_before[0] - size_after[0]) > tolerance
                                       or abs(size_before[1] - size_after[1]) > tolerance):
        sheet_change["sizeMm"] = {"before": sheet_before.get("sizeMm"),
                                  "after": sheet_after.get("sizeMm")}

    added_views = sorted(set(new_views) - set(old_views))
    removed_views = sorted(set(old_views) - set(new_views))
    added_dims = sorted(set(new_dims) - set(old_dims))
    removed_dims = sorted(set(old_dims) - set(new_dims))

    counts = {
        "viewsAdded": len(added_views),
        "viewsRemoved": len(removed_views),
        "viewsMoved": len(moved_views),
        "viewsRescaled": len(rescaled_views),
        "viewDimCountChanged": len(dim_count_changed),
        "dimsAdded": len(added_dims),
        "dimsRemoved": len(removed_dims),
        "dimsValueChanged": len(value_changed),
        "sheetChanged": len(sheet_change),
    }
    changed = sum(counts.values())
    return {
        "schema": DIFF_SCHEMA,
        "ok": changed == 0,
        "tolerance": {"positionMm": tolerance, "scaleEps": scale_eps, "valueEpsMm": value_eps},
        "views": {
            "added": added_views,
            "removed": removed_views,
            "moved": moved_views,
            "rescaled": rescaled_views,
            "dimCountChanged": dim_count_changed,
        },
        "dims": {
            "added": added_dims,
            "removed": removed_dims,
            "valueChanged": value_changed,
        },
        "sheet": sheet_change,
        "counts": counts,
        "summary": _summarize(counts, tolerance),
    }


def _summarize(counts: dict[str, int], tolerance: float) -> str:
    if not any(counts.values()):
        return "结构一致（视图位移容差 %.2f mm）" % tolerance
    parts = []
    labels = (
        ("viewsMoved", "视图位移"),
        ("viewsRescaled", "视图比例变化"),
        ("viewDimCountChanged", "视图标注数变化"),
        ("viewsAdded", "新增视图"),
        ("viewsRemoved", "缺失视图"),
        ("dimsValueChanged", "尺寸数值变化"),
        ("dimsAdded", "新增尺寸"),
        ("dimsRemoved", "缺失尺寸"),
        ("sheetChanged", "图纸属性变化"),
    )
    for key, label in labels:
        if counts.get(key):
            parts.append("%s %d" % (label, counts[key]))
    return "结构变化：" + "、".join(parts)
