# -*- coding: utf-8 -*-
"""G1 工程图图面自检（只读、无弹窗、不保存）。

定位：出图收尾前给 agent 一份可直接消费的“图面自检报告”，只做能确定性判定
的四类检查，避免把 PDF/视觉启发式误报带进来：

  1. 视图比例：各模型视图的 ScaleDecimal 是否一致、是否偏离图纸比例；
  2. 视图越界：按 IView.GetOutline（图纸 mm）对照当前图纸幅面和 4 mm 安全边；
  3. 标注文本：显示尺寸前缀里是否残留 ``<MOD-DIAM>`` / ``<MOD-RADIUS>`` 等
     本机不解析的原始 token；
  4. 模型尺寸导入：已标记 MarkedForDrawing 的模型尺寸是否已出现在当前图纸，
     并提示尚未标记的尺寸数量（只读，不改 MarkedForDrawing）。

复杂 GD&T / DrawingSpec 不在本期范围。纯规则部分 ``build_report`` 不依赖
pywin32，离线可测；COM 读取集中在 ``review_drawing``。
"""

from __future__ import annotations

import re
from typing import Any

_MOD_TOKEN_RE = re.compile(r"<MOD-[A-Za-z0-9_-]+>")
_EPS = 1e-4


def _r(v, digits: int = 4):
    if v is None:
        return None
    try:
        return round(float(v), digits)
    except (TypeError, ValueError):
        return None


def _issue(severity: str, code: str, message: str, **extra) -> dict[str, Any]:
    item = {"severity": severity, "code": code, "message": message}
    item.update(extra)
    return item


def build_report(sheet: dict[str, Any] | None = None,
                 views: list[dict[str, Any]] | None = None,
                 dims: list[dict[str, Any]] | None = None,
                 model_dims: dict[str, Any] | None = None,
                 margin_mm: float = 4.0,
                 scale_tol: float = _EPS,
                 limit: int = 30) -> dict[str, Any]:
    """把只读采集结果规整成自检报告（纯函数，离线可测）。

    sheet: {name, sizeMm:[w,h], scale, ...}
    views: [{name,typeName,kind,outlineMm,scale,dimCount}]
    dims:  [{name,view,viewKind,valueMm,dimType,textMm,texts:[...]}]
    model_dims: {model,path,scanned,marked,unmarked,dimensions:[{name,marked,...}]}
    """
    views = [v for v in (views or []) if isinstance(v, dict)]
    model_views = [v for v in views if v.get("kind") != "sheet"]
    dims = [d for d in (dims or []) if isinstance(d, dict)]
    sheet = sheet if isinstance(sheet, dict) else {}
    margin_mm = max(0.0, float(margin_mm or 0.0))
    limit = max(1, int(limit or 30))
    issues: list[dict[str, Any]] = []

    # ---------------- 1) 视图比例一致性 ----------------
    scale_views = []
    distinct_scales: list[float] = []
    for v in model_views:
        s = _r(v.get("scale"), 6)
        if s is None:
            continue
        scale_views.append({"view": v.get("name"), "typeName": v.get("typeName"), "scale": s})
        if not any(abs(s - x) <= scale_tol for x in distinct_scales):
            distinct_scales.append(s)

    sheet_scale = _r(sheet.get("scale"), 6)
    scale_issues: list[dict[str, Any]] = []
    if len(distinct_scales) > 1:
        target = sheet_scale if sheet_scale is not None else distinct_scales[0]
        off = [item for item in scale_views
               if abs(float(item["scale"]) - float(target)) > scale_tol]
        names = "、".join(str(x["view"]) for x in off[:8]) or "、".join(str(x["view"]) for x in scale_views[:8])
        for item in off:
            scale_issues.append({
                "severity": "WARN", "code": "VIEW_SCALE_MISMATCH",
                "message": "视图 %s 比例 %s:1 与基准比例 %s:1 不一致"
                           % (item["view"], item["scale"], target),
                "view": item["view"], "scale": item["scale"], "referenceScale": target,
            })
        if not off:
            # 理论上不会走到；兜底把分组摘要放进报告，避免漏掉不一致
            scale_issues.append({
                "severity": "WARN", "code": "VIEW_SCALE_MISMATCH",
                "message": "视图比例不一致：%s（%s）" % (distinct_scales, names),
                "scales": distinct_scales,
            })
    elif len(distinct_scales) == 1 and sheet_scale is not None:
        diff = abs(distinct_scales[0] - sheet_scale) > scale_tol
        if diff:
            for item in scale_views:
                scale_issues.append({
                    "severity": "WARN", "code": "VIEW_SCALE_MISMATCH",
                    "message": "视图 %s 比例 %s:1 与图纸比例 %s:1 不一致"
                               % (item["view"], item["scale"], sheet_scale),
                    "view": item["view"], "scale": item["scale"],
                    "referenceScale": sheet_scale,
                })
    issues.extend(scale_issues)
    view_scale_check = {
        "status": "warn" if scale_issues else ("pass" if scale_views else "skipped"),
        "sheetScale": sheet_scale,
        "distinctScales": distinct_scales,
        "views": scale_views,
        "issues": scale_issues,
    }

    # ---------------- 2) 视图是否超出图框 ----------------
    size = sheet.get("sizeMm")
    width = height = None
    if isinstance(size, (list, tuple)) and len(size) >= 2:
        try:
            width, height = float(size[0]), float(size[1])
        except (TypeError, ValueError):
            width = height = None
    bounds_views: list[dict[str, Any]] = []
    bounds_issues: list[dict[str, Any]] = []
    if width and height and width > 0 and height > 0:
        usable = [margin_mm, margin_mm, width - margin_mm, height - margin_mm]
        for v in model_views:
            name = str(v.get("name") or "")
            outline = v.get("outlineMm")
            if not (isinstance(outline, (list, tuple)) and len(outline) >= 4):
                bounds_views.append({"view": name, "outlineMm": outline, "checked": False})
                continue
            try:
                x0, y0, x1, y1 = (float(outline[0]), float(outline[1]),
                                  float(outline[2]), float(outline[3]))
            except (TypeError, ValueError):
                bounds_views.append({"view": name, "outlineMm": outline, "checked": False})
                continue
            overflow = {
                "leftMm": _r(max(0.0, usable[0] - x0), 3),
                "bottomMm": _r(max(0.0, usable[1] - y0), 3),
                "rightMm": _r(max(0.0, x1 - usable[2]), 3),
                "topMm": _r(max(0.0, y1 - usable[3]), 3),
            }
            outside_paper = x0 < -_EPS or y0 < -_EPS or x1 > width + _EPS or y1 > height + _EPS
            outside_margin = any(float(overflow[k]) > _EPS for k in overflow)
            inside = not outside_margin
            rec = {
                "view": name,
                "outlineMm": [_r(x0, 3), _r(y0, 3), _r(x1, 3), _r(y1, 3)],
                "checked": True,
                "insideMargin": inside,
                "insidePaper": not outside_paper,
                "overflowMm": overflow if outside_margin else None,
            }
            bounds_views.append(rec)
            if outside_paper:
                detail = "视图 %s 超出图纸 %.1f×%.1f mm（轮廓 %.1f,%.1f–%.1f,%.1f）" % (
                    name, width, height, x0, y0, x1, y1)
                item = _issue("ERROR", "VIEW_OUT_OF_SHEET", detail,
                              view=name, outlineMm=rec["outlineMm"], overflowMm=overflow)
                bounds_issues.append(item)
            elif outside_margin:
                detail = "视图 %s 越过 %.1f mm 安全边（余量 %.1f/%.1f/%.1f/%.1f mm）" % (
                    name, margin_mm, overflow["leftMm"], overflow["bottomMm"],
                    overflow["rightMm"], overflow["topMm"])
                item = _issue("WARN", "VIEW_OUT_OF_FRAME", detail,
                              view=name, outlineMm=rec["outlineMm"], overflowMm=overflow)
                bounds_issues.append(item)
        bounds_status = ("fail" if any(i["severity"] == "ERROR" for i in bounds_issues)
                         else ("warn" if bounds_issues else ("pass" if bounds_views else "skipped")))
    else:
        bounds_status = "skipped"
    issues.extend(bounds_issues)
    view_bounds_check = {
        "status": bounds_status,
        "sheetSizeMm": [_r(width, 2), _r(height, 2)] if width and height else None,
        "marginMm": margin_mm,
        "views": bounds_views,
        "issues": bounds_issues,
    }

    # ---------------- 3) 标注文本原始 token ----------------
    text_issues: list[dict[str, Any]] = []
    for d in dims:
        texts = []
        raw_list = d.get("texts")
        if isinstance(raw_list, (list, tuple)):
            texts.extend(str(x) for x in raw_list if x not in (None, ""))
        if d.get("text") not in (None, ""):
            texts.append(str(d.get("text")))
        seen_tokens: set[str] = set()
        for text in texts:
            for token in _MOD_TOKEN_RE.findall(text):
                if token in seen_tokens:
                    continue
                seen_tokens.add(token)
                text_issues.append(_issue(
                    "ERROR", "RAW_MOD_TAG",
                    "尺寸 %s（视图 %s）文本残留 %s，PDF/界面不会解析"
                    % (d.get("name"), d.get("view"), token),
                    view=d.get("view"), name=d.get("name"),
                    valueMm=_r(d.get("valueMm"), 3), token=token, text=text,
                ))
    issues.extend(text_issues)
    dim_text_check = {
        "status": "fail" if text_issues else ("pass" if dims else "skipped"),
        "scanned": len(dims),
        "issues": text_issues,
    }

    # ---------------- 4) 模型标记尺寸是否导入 ----------------
    md = model_dims if isinstance(model_dims, dict) else None
    model_check: dict[str, Any]
    if md is None:
        model_check = {"status": "skipped", "note": "未读取参考模型尺寸"}
    else:
        dim_names = {str(d.get("name")) for d in dims if d.get("name")}
        mlist = [x for x in (md.get("dimensions") or []) if isinstance(x, dict)]
        unmarked = [x for x in mlist if not bool(x.get("marked"))]
        marked = [x for x in mlist if bool(x.get("marked"))]
        missing_marked = [x for x in marked if x.get("name") not in dim_names]
        model_issues: list[dict[str, Any]] = []
        if not md.get("available", True):
            model_check = {
                "status": "unavailable",
                "note": md.get("note") or "取不到参考模型文档，跳过模型尺寸对照",
                "scanned": int(md.get("scanned") or 0),
            }
        else:
            if missing_marked:
                names = "、".join(str(x.get("name")) for x in missing_marked[:8])
                more = "" if len(missing_marked) <= 8 else " 等 %d 条" % len(missing_marked)
                model_issues.append(_issue(
                    "WARN", "MODEL_DIMS_NOT_IMPORTED",
                    "模型已标记尺寸有 %d 条未导入当前图纸：%s%s"
                    % (len(missing_marked), names, more),
                    count=len(missing_marked),
                    names=[str(x.get("name")) for x in missing_marked[:limit]],
                ))
            if unmarked:
                model_issues.append(_issue(
                    "INFO", "MODEL_DIMS_UNMARKED",
                    "模型仍有 %d 条尺寸未标记 MarkedForDrawing（导入前可先 markModel=true）"
                    % len(unmarked),
                    count=len(unmarked),
                    names=[str(x.get("name")) for x in unmarked[:limit]],
                ))
            model_check = {
                "status": "warn" if missing_marked else "pass",
                "model": md.get("model") or md.get("path"),
                "path": md.get("path"),
                "scanned": int(md.get("scanned") or len(mlist)),
                "marked": len(marked),
                "unmarked": len(unmarked),
                "imported": len(marked) - len(missing_marked),
                "missingMarked": [str(x.get("name")) for x in missing_marked[:limit]],
                "missingMarkedCount": len(missing_marked),
                "unmarkedNames": [str(x.get("name")) for x in unmarked[:limit]],
                "issues": model_issues,
            }
            issues.extend(model_issues)

    # ---------------- 汇总 ----------------
    if not model_views:
        msg = "当前图纸没有任何模型视图"
        item = _issue("WARN", "NO_VIEWS", msg)
        issues.append(item)
        view_scale_check["issues"].append(item)
        view_scale_check["status"] = "warn"
        view_bounds_check["issues"].append(item)

    errors = sum(1 for i in issues if i["severity"] == "ERROR")
    warnings = sum(1 for i in issues if i["severity"] == "WARN")
    infos = sum(1 for i in issues if i["severity"] == "INFO")
    summary = {
        "errors": errors,
        "warnings": warnings,
        "infos": infos,
        "passed": errors == 0,
        "status": "fail" if errors else ("warn" if warnings else "pass"),
        "views": len(model_views),
        "dimensions": len(dims),
        "sheet": sheet.get("name"),
    }
    return {
        "ok": True,
        "op": "drawing_review",
        "drawing": {
            "title": sheet.get("drawing") or sheet.get("name"),
            "sheet": sheet.get("name"),
            "sheetSizeMm": [_r(width, 2), _r(height, 2)] if width and height else None,
            "sheetScale": sheet_scale,
            "marginMm": margin_mm,
        },
        "checks": {
            "viewScale": view_scale_check,
            "viewBounds": view_bounds_check,
            "dimensionText": dim_text_check,
            "modelDimensions": model_check,
        },
        "issues": issues,
        "summary": summary,
    }


# ============================================================ COM 只读采集

def _current_sheet_info(drw) -> dict[str, Any]:
    """读当前图纸名、幅面 mm、比例（只读）。"""
    import sw_com  # noqa: PLC0415

    info: dict[str, Any] = {"drawing": sw_com.doc_title(drw)}
    sh = None
    for getter in (lambda: sw_com._value(drw, "GetCurrentSheet"),
                   lambda: drw.GetCurrentSheet()):
        try:
            sh = getter()
        except Exception:  # noqa: BLE001
            continue
        if sh is not None:
            break
    if sh is not None:
        for attr in ("GetName", "Name"):
            try:
                info["name"] = str(sw_com._value(sh, attr))
                break
            except Exception:  # noqa: BLE001
                continue
        try:
            props = [float(x) for x in (sw_com._value(sh, "GetProperties") or [])]
        except Exception:  # noqa: BLE001
            props = []
        if len(props) >= 7:
            info["sizeMm"] = [round(props[5] * 1000.0, 2), round(props[6] * 1000.0, 2)]
            denom = props[3] or 1.0
            info["scale"] = round(props[2] / denom, 6)
            info["paperCode"] = int(round(props[0]))
            info["firstAngle"] = bool(props[4])
    if not info.get("name"):
        try:
            names = [str(x) for x in (sw_com._value(drw, "GetSheetNames") or [])]
            info["name"] = names[0] if names else None
            info["sheetCount"] = len(names)
        except Exception:  # noqa: BLE001
            info["name"] = None
    return info


def _display_dim_texts(dd) -> list[str]:
    """读取显示尺寸的可显示文本；本机前缀在 GetText(1)，部分尺寸 GetText(0) 也有。"""
    import sw_com  # noqa: PLC0415

    out: list[str] = []
    for which in (1, 0):
        try:
            txt = sw_com._value(dd, "GetText", which)
        except Exception:  # noqa: BLE001
            txt = None
        if txt not in (None, "") and str(txt) not in out:
            out.append(str(txt))
    return out


def _collect_drawing_dims(drw) -> list[dict[str, Any]]:
    """只读收集当前图纸全部显示尺寸（含图纸视图），并取文本前缀。"""
    import sw_com  # noqa: PLC0415

    raw = sw_com._dwg_dim_collect(drw, include_sheet=True, with_position=True)
    out: list[dict[str, Any]] = []
    for rec in raw:
        item = {k: v for k, v in rec.items() if k != "dd"}
        item["texts"] = _display_dim_texts(rec.get("dd"))
        out.append(item)
    return out


def _iter_feature_display_dims(feat):
    """遍历模型特征的显示尺寸链（只读，不发任何写调用）。"""
    import sw_com  # noqa: PLC0415

    try:
        dd = sw_com._value(feat, "GetFirstDisplayDimension")
    except Exception:  # noqa: BLE001
        return
    guard = 0
    while dd is not None and guard < 2000:
        guard += 1
        yield dd
        nxt = None
        for meth in ("GetNext3", "GetNext2", "GetNext"):
            try:
                nxt = sw_com._value(dd, meth)
                break
            except Exception:  # noqa: BLE001
                continue
        if nxt is dd:
            break
        dd = nxt


def _collect_model_dims(drw) -> dict[str, Any]:
    """只读扫描参考模型的 DisplayDimension 标记状态。"""
    import sw_com  # noqa: PLC0415

    try:
        ref = sw_com.drawing_referenced_model(drw)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "note": "取不到参考模型：%s" % str(exc)[:160],
                "scanned": 0, "dimensions": []}
    model_doc = ref.get("doc")
    if model_doc is None:
        return {"available": False, "note": "参考模型文档为空",
                "scanned": 0, "dimensions": []}

    seen: set[str] = set()
    dims: list[dict[str, Any]] = []
    try:
        items = sw_com.tree_items(model_doc)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "note": "遍历模型特征树失败：%s" % str(exc)[:160],
                "model": ref.get("title"), "path": ref.get("path"),
                "scanned": 0, "dimensions": []}

    for feat_name, _kind, feat in items:
        for dd in _iter_feature_display_dims(feat):
            try:
                dim = sw_com._value(dd, "GetDimension2", 0)
                if dim is None:
                    continue
                name = str(dim.FullName)
            except Exception:  # noqa: BLE001
                continue
            if not name or name in seen:
                continue
            seen.add(name)
            rec: dict[str, Any] = {
                "name": name,
                "feature": feat_name,
                "marked": False,
                "valueMm": None,
            }
            try:
                rec["marked"] = bool(sw_com._value(dd, "MarkedForDrawing"))
            except Exception:  # noqa: BLE001
                pass
            try:
                rec["valueMm"] = round(float(dim.SystemValue) * 1000.0, 3)
            except Exception:  # noqa: BLE001
                pass
            dims.append(rec)

    return {
        "available": True,
        "model": ref.get("title") or ref.get("path"),
        "path": ref.get("path"),
        "view": ref.get("view"),
        "scanned": len(dims),
        "dimensions": dims,
    }


def review_drawing(drw, margin_mm: float = 4.0, include_model_dims: bool = True,
                   scale_tol: float = _EPS, limit: int = 30) -> dict[str, Any]:
    """对当前活动图纸做只读自检，返回 ``build_report`` 结果。

    严禁调用重建、重绘、激活视图/图纸、设置 MarkedForDrawing、保存等写接口；
    只读 Getter。任何一项读失败都降级为 ``skipped/unavailable`` 并保留其余结果。
    """
    import sw_com  # noqa: PLC0415

    sheet = _current_sheet_info(drw)
    try:
        raw_views = sw_com.drawing_views(drw, include_sheet=True)
    except Exception as exc:  # noqa: BLE001
        raw_views = []
        sheet["viewReadError"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    views = [dict(v) for v in raw_views]
    try:
        dims = _collect_drawing_dims(drw)
    except Exception as exc:  # noqa: BLE001
        dims = []
        sheet["dimReadError"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    model_dims = _collect_model_dims(drw) if include_model_dims else {
        "available": False, "note": "includeModelDims=false，跳过", "scanned": 0, "dimensions": []}
    return build_report(sheet=sheet, views=views, dims=dims, model_dims=model_dims,
                        margin_mm=margin_mm, scale_tol=scale_tol, limit=limit)