# -*- coding: utf-8 -*-
"""工程图交付重开核验辅助（verify_delivery .SLDDRW 分支）。

职责：
  · 重开前后采集工程图尺寸快照（名称 / valueMm / Prefix / Suffix / 整条文字 / 位置）；
  · 纯函数比对两版快照，抓文字丢失、原生 token 残留、位置漂移、尺寸增删；
  · 重开后调用 drawing_review（只读），把图面自检结果压成交付回执摘要。

本模块只读，不保存、不修改图纸。COM 细节复用 sw_com 中已有的工程图读取函数。
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any

import sw_com

SCHEMA = "sw-forge.drawing-verify.v1"
_RAW_TOKEN_RE = re.compile(r"<MOD-[A-Za-z0-9_-]+>", re.I)

_VIEW_KEYS = (
    "name", "kind", "type", "typeName", "positionMm", "outlineMm",
    "scale", "scaleRatio", "useSheetScale", "orientation",
    "annotationCount", "dimCount",
)


def _safe_text(dd, which: int) -> str:
    if dd is None:
        return ""
    try:
        val = sw_com._value(dd, "GetText", int(which))
    except Exception:  # noqa: BLE001
        try:
            val = dd.GetText(int(which))
        except Exception:  # noqa: BLE001
            val = ""
    return "" if val is None else str(val)


def _raw_tokens(*texts: Any) -> list[str]:
    out: list[str] = []
    for text in texts:
        for token in _RAW_TOKEN_RE.findall("" if text is None else str(text)):
            if token not in out:
                out.append(token)
    return out


def _dim_snapshot(rec: dict[str, Any]) -> dict[str, Any]:
    dd = rec.get("dd")
    item = {k: v for k, v in rec.items() if k != "dd"}
    all_text = _safe_text(dd, 0)
    prefix = _safe_text(dd, 1)
    suffix = _safe_text(dd, 2)
    item["textAll"] = all_text
    item["text"] = all_text
    item["prefix"] = prefix
    item["suffix"] = suffix
    item["texts"] = [x for x in (prefix, all_text, suffix) if x]
    item["rawTokens"] = _raw_tokens(all_text, prefix, suffix)
    return item


def take_snapshot(drw) -> dict[str, Any]:
    """采集当前打开工程图的尺寸/视图只读快照。"""
    dims: list[dict[str, Any]] = []
    dim_error = ""
    try:
        raw = sw_com._dwg_dim_collect(drw, include_sheet=True, with_position=True) or []
    except Exception as exc:  # noqa: BLE001
        raw = []
        dim_error = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    for rec in raw:
        if isinstance(rec, dict):
            dims.append(_dim_snapshot(rec))
    dims.sort(key=lambda d: str(d.get("name") or ""))

    views: list[dict[str, Any]] = []
    view_error = ""
    try:
        raw_views = sw_com.drawing_views(drw, include_sheet=True) or []
    except Exception as exc:  # noqa: BLE001
        raw_views = []
        view_error = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    for view in raw_views:
        if not isinstance(view, dict):
            continue
        views.append({k: view.get(k) for k in _VIEW_KEYS})
    views.sort(key=lambda v: str(v.get("name") or ""))

    snapshot: dict[str, Any] = {
        "schema": SCHEMA + ".snapshot",
        "dimensionCount": len(dims),
        "dimensions": dims,
        "viewCount": len(views),
        "views": views,
    }
    if dim_error:
        snapshot["dimReadError"] = dim_error
    if view_error:
        snapshot["viewReadError"] = view_error
    return snapshot


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _r(value: Any, digits: int = 4) -> float | None:
    num = _as_float(value)
    return round(num, digits) if num is not None else None


def _point_diff_mm(a: Any, b: Any) -> float | None:
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return None
    n = min(len(a), len(b), 2)
    if n < 2:
        return None
    vals_a = [_as_float(a[i]) for i in range(2)]
    vals_b = [_as_float(b[i]) for i in range(2)]
    if any(x is None for x in vals_a + vals_b):
        return None
    return max(abs(float(vals_a[i]) - float(vals_b[i])) for i in range(2))


def _outline_diff_mm(a: Any, b: Any) -> float | None:
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return None
    n = min(len(a), len(b), 4)
    if n < 4:
        return None
    vals_a = [_as_float(a[i]) for i in range(4)]
    vals_b = [_as_float(b[i]) for i in range(4)]
    if any(x is None for x in vals_a + vals_b):
        return None
    return max(abs(float(vals_a[i]) - float(vals_b[i])) for i in range(4))


def _check_row(check_id: str, ok: bool, expected: Any = None, actual: Any = None,
               detail: str = "") -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": check_id,
        "ok": bool(ok),
        "status": "pass" if ok else "fail",
    }
    if expected is not None:
        row["expected"] = expected
    if actual is not None:
        row["actual"] = actual
    if detail:
        row["detail"] = detail
    return row


def compare_snapshots(before: dict[str, Any], after: dict[str, Any],
                      value_tol_mm: float = 0.001,
                      pos_tol_mm: float = 0.01) -> dict[str, Any]:
    """比对重开前后尺寸快照；任何文字/数值/位置/原始 token 漂移都判失败。"""
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    bdims = [d for d in (before.get("dimensions") or []) if isinstance(d, dict)]
    adims = [d for d in (after.get("dimensions") or []) if isinstance(d, dict)]
    bmap = {str(d.get("name") or ""): d for d in bdims if d.get("name")}
    amap = {str(d.get("name") or ""): d for d in adims if d.get("name")}
    missing = sorted(set(bmap) - set(amap))
    extra = sorted(set(amap) - set(bmap))

    text_mismatches: list[dict[str, Any]] = []
    value_mismatches: list[dict[str, Any]] = []
    pos_mismatches: list[dict[str, Any]] = []
    raw_issues: list[dict[str, Any]] = []
    for name in sorted(set(bmap) & set(amap)):
        b, a = bmap[name], amap[name]
        for field in ("textAll", "prefix", "suffix"):
            bv = "" if b.get(field) is None else str(b.get(field))
            av = "" if a.get(field) is None else str(a.get(field))
            if bv != av:
                text_mismatches.append({
                    "name": name, "field": field, "before": bv, "after": av,
                })
        bv = _as_float(b.get("valueMm"))
        av = _as_float(a.get("valueMm"))
        if bv is not None or av is not None:
            if bv is None or av is None or abs(bv - av) > float(value_tol_mm):
                value_mismatches.append({
                    "name": name, "before": b.get("valueMm"),
                    "after": a.get("valueMm"), "tolMm": float(value_tol_mm),
                })
        bp = b.get("textMm")
        ap = a.get("textMm")
        if bp is not None or ap is not None:
            diff = _point_diff_mm(bp, ap)
            if diff is None or diff > float(pos_tol_mm):
                pos_mismatches.append({
                    "name": name, "before": bp, "after": ap,
                    "diffMm": _r(diff, 4), "tolMm": float(pos_tol_mm),
                })
        tokens = _raw_tokens(a.get("textAll"), a.get("prefix"), a.get("suffix"))
        if tokens:
            raw_issues.append({
                "name": name, "tokens": tokens,
                "textAll": a.get("textAll") or "",
                "prefix": a.get("prefix") or "",
                "suffix": a.get("suffix") or "",
            })

    checks = [
        _check_row("drawing_dimension_count_match",
                   len(bdims) == len(adims), len(bdims), len(adims)),
        _check_row(
            "drawing_dimension_names_match", not missing and not extra,
            None, None,
            ("缺少 %s%s" % (missing, ("；新增 %s" % extra) if extra else ""))
            if (missing or extra) else "尺寸名称一致",
        ),
        _check_row(
            "drawing_dimension_text_match", not text_mismatches,
            None, None,
            "文字差异 %d 处：%s" % (
                len(text_mismatches),
                "；".join("%s.%s %r→%r" % (
                    x["name"], x["field"], x["before"], x["after"])
                    for x in text_mismatches[:8]))
            if text_mismatches else "Prefix/Suffix/整条文字一致",
        ),
        _check_row(
            "drawing_dimension_value_match", not value_mismatches,
            None, None,
            "数值差异 %d 处：%s" % (
                len(value_mismatches),
                "；".join("%s %s→%s" % (
                    x["name"], x["before"], x["after"])
                    for x in value_mismatches[:8]))
            if value_mismatches else "valueMm 一致",
        ),
        _check_row(
            "drawing_dimension_position_match", not pos_mismatches,
            None, None,
            "位置差异 %d 处：%s" % (
                len(pos_mismatches),
                "；".join("%s %s→%s（Δ=%s mm）" % (
                    x["name"], x["before"], x["after"], x["diffMm"])
                    for x in pos_mismatches[:8]))
            if pos_mismatches else "尺寸文字位置一致（tol=%g mm）" % float(pos_tol_mm),
        ),
        _check_row(
            "drawing_dimension_raw_tokens_absent", not raw_issues,
            None, None,
            "残留原始 token %d 条：%s" % (
                len(raw_issues),
                "；".join("%s %s" % (x["name"], ",".join(x["tokens"]))
                         for x in raw_issues[:8]))
            if raw_issues else "无 <MOD-...> 原始 token 残留",
        ),
    ]

    # 视图清单/轮廓/比例重开前后也应一致；缺失视图或整体漂移单独判失败。
    bviews = [v for v in (before.get("views") or []) if isinstance(v, dict)]
    aviews = [v for v in (after.get("views") or []) if isinstance(v, dict)]
    bvmap = {str(v.get("name") or ""): v for v in bviews if v.get("name")}
    avmap = {str(v.get("name") or ""): v for v in aviews if v.get("name")}
    vmissing = sorted(set(bvmap) - set(avmap))
    vextra = sorted(set(avmap) - set(bvmap))
    view_mismatches: list[dict[str, Any]] = []
    for name in sorted(set(bvmap) & set(avmap)):
        bv, av = bvmap[name], avmap[name]
        odiff = _outline_diff_mm(bv.get("outlineMm"), av.get("outlineMm"))
        pdiff = _point_diff_mm(
            (bv.get("positionMm") or [None, None])[:2] if isinstance(bv.get("positionMm"), (list, tuple)) else None,
            (av.get("positionMm") or [None, None])[:2] if isinstance(av.get("positionMm"), (list, tuple)) else None)
        bscale, ascale = _as_float(bv.get("scale")), _as_float(av.get("scale"))
        reasons = []
        if odiff is not None and odiff > float(pos_tol_mm):
            reasons.append("outline Δ=%.4f mm" % odiff)
        if pdiff is not None and pdiff > float(pos_tol_mm):
            reasons.append("position Δ=%.4f mm" % pdiff)
        if bscale is not None and ascale is not None and abs(bscale - ascale) > 1e-6:
            reasons.append("scale %s→%s" % (bscale, ascale))
        if reasons:
            view_mismatches.append({"name": name, "reasons": reasons})
    checks.append(_check_row(
        "drawing_views_match",
        not vmissing and not vextra and not view_mismatches,
        len(bviews), len(aviews),
        ("视图缺失 %s%s；变化 %s" % (
            vmissing,
            ("；新增 %s" % vextra) if vextra else "",
            "；".join("%s(%s)" % (x["name"], ",".join(x["reasons"]))
                     for x in view_mismatches[:6])))
        if (vmissing or vextra or view_mismatches) else "视图清单/轮廓/比例一致",
    ))

    passed = all(row.get("ok") for row in checks)
    return {
        "passed": passed,
        "checks": checks,
        "missingDimensions": missing,
        "extraDimensions": extra,
        "textMismatches": text_mismatches,
        "valueMismatches": value_mismatches,
        "positionMismatches": pos_mismatches,
        "rawTokenIssues": raw_issues,
        "missingViews": vmissing,
        "extraViews": vextra,
        "viewMismatches": view_mismatches,
    }


def _load_drawing_review():
    """懒加载工程图自检模块（drawing 包的只读实现）。"""
    try:
        import drawing_review  # noqa: PLC0415
        return drawing_review
    except ImportError:
        pass
    raw = os.environ.get("SW_FORGE_OP_PATH", "")
    candidates = [p.strip() for p in raw.split(os.pathsep) if p.strip()]
    here = os.path.dirname(os.path.abspath(__file__))
    # 仓库布局 packages/core/py → packages/drawing/py
    candidates.append(os.path.abspath(os.path.join(here, "..", "..", "drawing", "py")))
    for folder in candidates:
        if os.path.isfile(os.path.join(folder, "drawing_review.py")):
            if folder not in sys.path:
                sys.path.insert(0, folder)
            try:
                import drawing_review  # noqa: PLC0415
                return drawing_review
            except ImportError:
                continue
    raise sw_com.SwError(
        "DRAWING_REVIEW_UNAVAILABLE：找不到 drawing_review 模块，无法执行工程图重开自检")


def run_drawing_review(drw, **kwargs) -> dict[str, Any]:
    """调用 drawing_review.review_drawing（只读），返回原始报告。"""
    module = _load_drawing_review()
    return module.review_drawing(drw, **kwargs)


def summarize_review(report: dict[str, Any], limit: int = 20) -> dict[str, Any]:
    """压缩 drawing_review 报告，保留交付回执需要的摘要与问题列表。"""
    report = report if isinstance(report, dict) else {}
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    issues = [i for i in (report.get("issues") or []) if isinstance(i, dict)]
    checks = {}
    raw_checks = report.get("checks") if isinstance(report.get("checks"), dict) else {}
    for key, val in raw_checks.items():
        if not isinstance(val, dict):
            continue
        item = {"status": val.get("status")}
        for extra in ("count", "modelCount", "scanned", "errors", "warnings",
                      "passed", "issueCodes"):
            if extra in val:
                item[extra] = val.get(extra)
        checks[key] = item
    status = str(summary.get("status") or ("fail" if summary.get("errors") else
                                           ("warn" if summary.get("warnings") else "pass")))
    return {
        "performed": True,
        "schema": SCHEMA + ".review",
        "status": status,
        "passed": status != "fail" and not bool(summary.get("errors")),
        "errors": int(summary.get("errors") or 0),
        "warnings": int(summary.get("warnings") or 0),
        "infos": int(summary.get("infos") or 0),
        "views": summary.get("views"),
        "dimensions": summary.get("dimensions"),
        "sheet": summary.get("sheet"),
        "partial": bool(summary.get("partial")),
        "skippedPhases": list(summary.get("skippedPhases") or []),
        "checks": checks,
        "issueCodes": sorted({str(i.get("code") or "") for i in issues if i.get("code")}),
        "issues": issues[:max(1, int(limit or 20))],
        "issueCount": len(issues),
    }