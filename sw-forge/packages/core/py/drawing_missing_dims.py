# -*- coding: utf-8 -*-
"""工程图缺标候选清单（T42，纯规则、不依赖 COM）。

现场问题（2026-12-26 圆盘提手座_v1 / 2026-12-27 3D18-H04_v1）：
``drawing autoAnnotate:true`` 只导入模型「已标记」尺寸，图面常年缺 Ø200/Ø60/70/120/
R20/R12 这类关键尺寸，但 ``drawing_review`` 只能报「模型尺寸未导入」的条数，
没人告诉模型"到底该补哪几条"。本模块把模型清单（尺寸值/孔径计数/螺纹规格）
与图面已有文字做差集，输出可直接拿去 ``drawing_pick`` + ``drawing_dimension`` 的
候选清单。

口径：
  * 只做"值对不对得上"的粗筛，不判断该值是否真的需要标（工艺/参考尺寸自行剔除）；
  * 图面文字里的数字按容差匹配（默认 0.1 mm），``3×M8``/``Ø200``/``R20``/``70``
    都能被认出来；
  * 结果只作建议，不自动补标（写操作要模型自己发）。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

NUM_RE = re.compile(r"\d+(?:\.\d+)?")
THREAD_RE = re.compile(r"(\d+)\s*[×xX]\s*(M\d+(?:\.\d+)?)|(?<![0-9A-Za-z])(M\d+(?:\.\d+)?)")
DIA_RE = re.compile(r"[ØΦ⌀]\s*(\d+(?:\.\d+)?)")
RAD_RE = re.compile(r"(?<![A-Za-z])R\s*(\d+(?:\.\d+)?)")


def _f(value: Any) -> float | None:
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return None


def tokenize_texts(texts: Iterable[Any]) -> dict[str, Any]:
    """把图面尺寸文字拆成可比较的数字集合。

    返回 ``{"numbers":[float...], "diameters":[...], "radii":[...],
    "threads":{"M8":3,...}}``；数字集合包含直径/半径值本身，便于"模型 200 mm
    的尺寸是否已出现"这类粗判。
    """
    numbers: list[float] = []
    diameters: list[float] = []
    radii: list[float] = []
    threads: dict[str, int] = {}

    def push(seq: list[float], val: float) -> None:
        if not any(abs(val - x) <= 1e-6 for x in seq):
            seq.append(val)

    for raw in texts or []:
        text = str(raw or "")
        if not text.strip():
            continue
        for match in NUM_RE.finditer(text):
            val = _f(match.group(0))
            if val is not None:
                push(numbers, val)
        for match in DIA_RE.finditer(text):
            val = _f(match.group(1))
            if val is not None:
                push(diameters, val)
                push(numbers, val)
        for match in RAD_RE.finditer(text):
            val = _f(match.group(1))
            if val is not None:
                push(radii, val)
                push(numbers, val)
        for match in THREAD_RE.finditer(text):
            spec = match.group(2) or match.group(3)
            if not spec:
                continue
            count = int(match.group(1)) if match.group(2) and match.group(1) else 1
            spec = spec.upper()
            threads[spec] = max(threads.get(spec, 0), count)
    return {"numbers": gathered(numbers), "diameters": gathered(diameters),
            "radii": gathered(radii), "threads": threads}


def gathered(values: list[float]) -> list[float]:
    return sorted({round(float(v), 3) for v in (values or [])})


def _has(values: Iterable[float], target: float, tol: float) -> bool:
    return any(abs(float(v) - float(target)) <= tol for v in (values or []))


def _label_num(val: float) -> str:
    return ("%g" % round(float(val), 3))


def _thread_nominal(spec: str) -> float | None:
    """M8 → 8.0（用于把"螺纹孔壁"从孔候选里剔掉，避免 M8 同时报 3×M8 与 3×Ø8）。"""
    text = str(spec or "").strip().upper()
    if not text.startswith("M"):
        return None
    return _f(text[1:])


def missing_candidates(inventory: dict[str, Any] | None,
                       texts: Iterable[Any] | None,
                       tol: float = 0.1,
                       limit: int = 40) -> dict[str, Any]:
    """按模型清单与图面文字算缺标候选。

    ``inventory`` 支持三类键（都可选）：
      * ``modelDims``: ``[{name, feature, valueMm}]``（模型里的尺寸与值）
      * ``holesMm``: ``{"8.0": 3}`` 或 ``[{diaMm, count}]``（孔壁按直径计数）
      * ``threads``: ``{"M8": 3}`` 或 ``[{threadSpec, count}]``（装饰螺纹规格）
    """
    tol = max(0.0, float(tol or 0.0))
    limit = max(1, int(limit or 40))
    inv = inventory if isinstance(inventory, dict) else {}
    tokens = tokenize_texts(texts or [])
    numbers = tokens["numbers"]
    diameters = tokens["diameters"]

    candidates: list[dict[str, Any]] = []

    def add(rec: dict[str, Any]) -> None:
        key = (rec["kind"], rec.get("label"))
        if any((c["kind"], c.get("label")) == key for c in candidates):
            return
        candidates.append(rec)

    # 1) 孔：模型孔壁直径在图面完全没有对应 Ø 值
    holes = inv.get("holesMm") or {}
    threads_inv = inv.get("threads") or {}
    inv_thread_specs: list[str] = []
    if isinstance(threads_inv, dict):
        inv_thread_specs = [str(k).upper() for k, v in threads_inv.items()
                            if int(v or 0) > 0]
    elif isinstance(threads_inv, (list, tuple)):
        inv_thread_specs = [str(it.get("threadSpec") or "").upper()
                            for it in threads_inv
                            if isinstance(it, dict)
                            and int(it.get("count") or 0) > 0]
    hole_items: list[tuple[float, int]] = []
    if isinstance(holes, dict):
        for dia, count in holes.items():
            dia_mm, cnt = _f(dia), int(count or 0)
            if dia_mm is not None and cnt > 0:
                hole_items.append((dia_mm, cnt))
    elif isinstance(holes, (list, tuple)):
        for item in holes:
            if not isinstance(item, dict):
                continue
            dia_mm, cnt = _f(item.get("diaMm")), int(item.get("count") or 0)
            if dia_mm is not None and cnt > 0:
                hole_items.append((dia_mm, cnt))
    thread_specs = list(inv_thread_specs)
    for dia_mm, cnt in sorted(hole_items):
        if _has(diameters, dia_mm, tol):
            continue
        if any(abs((_thread_nominal(spec) or -1e9) - dia_mm) <= tol
               for spec in thread_specs):
            # M8 的孔壁也是 Ø8：螺纹已经要单独报了，不再重复算孔
            continue
        add({
            "kind": "hole",
            "label": "%d×Ø%s" % (cnt, _label_num(dia_mm)),
            "valueMm": dia_mm,
            "count": cnt,
            "priority": 1,
            "reason": "模型里有 %d 个 Ø%s 孔，图面没有任何 Ø%s 尺寸" % (
                cnt, _label_num(dia_mm), _label_num(dia_mm)),
            "suggest": {"op": "drawing_pick",
                        "args": {"types": ["CIRCLE", "EDGE"]},
                        "then": {"op": "drawing_dimension", "kind": "diameter",
                                 "expect_mm": dia_mm}},
        })

    # 2) 螺纹：模型装饰螺纹规格在图面没有 M 规格（孔标注常只写到 M 号）
    threads = inv.get("threads") or {}
    thread_items: list[tuple[str, int]] = []
    if isinstance(threads, dict):
        for spec, cnt in threads.items():
            text = str(spec or "").upper().strip()
            if text and int(cnt or 0) > 0:
                thread_items.append((text, int(cnt)))
    elif isinstance(threads, (list, tuple)):
        for item in threads:
            if not isinstance(item, dict):
                continue
            text = str(item.get("threadSpec") or "").upper().strip()
            if text and int(item.get("count") or 0) > 0:
                thread_items.append((text, int(item["count"])))
    for spec, cnt in sorted(thread_items):
        if spec in tokens["threads"]:
            continue
        add({
            "kind": "thread",
            "label": "%d×%s" % (cnt, spec),
            "threadSpec": spec,
            "count": cnt,
            "priority": 1,
            "reason": "模型里有 %d 处 %s 螺纹，图面没有 %s 标注" % (cnt, spec, spec),
            "suggest": {"op": "drawing_pick",
                        "args": {"types": ["CIRCLE", "EDGE"]},
                        "then": {"op": "drawing_dimension", "prefix": "%d×" % cnt,
                                 "suffix": spec}},
        })

    # 3) 模型尺寸：值在图面找不到 → 候选（标记过的优先提示"该导没导"）
    for dim in inv.get("modelDims") or []:
        if not isinstance(dim, dict):
            continue
        val = _f(dim.get("valueMm"))
        if val is None:
            continue
        if _has(numbers, val, tol):
            continue
        name = str(dim.get("name") or "")
        feature = str(dim.get("feature") or "")
        add({
            "kind": "dimension",
            "label": _label_num(val),
            "valueMm": val,
            "dimName": name,
            "feature": feature,
            "marked": bool(dim.get("marked")),
            "priority": 2 if dim.get("marked") else 3,
            "reason": "模型尺寸 %s（%s）%s 未出现在图面" % (
                name or "?", feature or "?", _label_num(val)),
            "suggest": {"op": "drawing_pick",
                        "args": {"types": ["EDGE", "VERTEX"]},
                        "then": {"op": "drawing_dimension",
                                 "expect_mm": val}},
        })

    candidates.sort(key=lambda c: (c.get("priority", 9),
                                   c.get("kind", ""), str(c.get("label"))))
    truncated = len(candidates) > limit
    return {
        "candidates": candidates[:limit],
        "total": len(candidates),
        "truncated": truncated,
        "toleranceMm": tol,
        "drawingTokens": {"numbers": len(numbers),
                          "diameters": diameters,
                          "radii": tokens["radii"],
                          "threads": tokens["threads"]},
    }
