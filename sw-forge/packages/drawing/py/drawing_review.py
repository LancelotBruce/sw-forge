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
import time

import drawing_layout_fit
from typing import Any

_MOD_TOKEN_RE = re.compile(r"<MOD-[A-Za-z0-9_-]+>")
_EPS = 1e-4


# 实机基线（壳体_v3 A2 五视图 16 尺寸）：modelDims ≈110s、titleBlock ≈11s、
# dims ≈5s、views <1s。COM 调用一旦进入无法线程级打断，所以预算门必须按
# “已用 + 预计耗时”提前判定，不能等真正超了再跳（否则会被桥 120s 超时杀掉）。
_PHASE_ESTIMATE_MS = {"modelDims": 120000.0, "titleBlock": 15000.0}


def budget_skip_reason(elapsed_ms: float, budget_ms: float | None, phase: str,
                       estimated_ms: float | None = None) -> str | None:
    """预算门：按「已用 + 预计耗时」判断慢阶段是否可能超出总预算。

    - budget_ms<=0 或 None：不限预算，返回 None；
    - estimated_ms 不传时退回旧口径（仅当已用 >= 预算才跳）；
    - 传入 estimated_ms 时，即使当前还没超，只要预计会超就提前跳过。
    """
    if budget_ms is None:
        return None
    try:
        budget = float(budget_ms)
        used = float(elapsed_ms)
    except (TypeError, ValueError):
        return None
    if budget <= 0:
        return None
    try:
        est = max(0.0, float(estimated_ms)) if estimated_ms is not None else 0.0
    except (TypeError, ValueError):
        est = 0.0
    if used >= budget:
        return ("超出预算 budgetMs=%.0f（当前已用 %.0fms），已跳过 %s；"
                "可传 includeModelDims:false 快检或增大 budgetMs" % (budget, used, phase))
    if est > 0 and used + est > budget:
        return ("预算不足 budgetMs=%.0f（已用 %.0fms + %s 预计 %.0fms），已提前跳过 %s；"
                "需要此项请增大 budgetMs（0=不限，桥预算按 args.budget_s 或默认表）"
                % (budget, used, phase, est, phase))
    return None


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


def _normalize_view(raw: dict[str, Any], index: int) -> dict[str, Any]:
    """规整每视图清单项（P9）：位置/比例/注解数缺省值显式输出。"""
    pos = raw.get("positionMm")
    if not isinstance(pos, (list, tuple)) or len(pos) < 2:
        pos = raw.get("centerMm")
    if isinstance(pos, (list, tuple)):
        pos_out = [_r(x, 4) for x in pos]
    else:
        pos_out = None
    outline = raw.get("outlineMm")
    outline_out = [_r(x, 4) for x in outline] \
        if isinstance(outline, (list, tuple)) else None
    ann = raw.get("annotationCount", raw.get("annotation_count"))
    try:
        ann_out = int(ann) if ann is not None else None
    except (TypeError, ValueError):
        ann_out = None
    dim = raw.get("dimCount", raw.get("displayDimensionCount"))
    try:
        dim_out = int(dim) if dim is not None else None
    except (TypeError, ValueError):
        dim_out = None
    scale = raw.get("scale", raw.get("scaleDecimal"))
    vtype = raw.get("type", raw.get("typeNo"))
    return {
        "index": int(raw.get("index", index)),
        "name": str(raw.get("name") or ""),
        "type": vtype,
        "typeName": raw.get("typeName") or "view",
        "kind": raw.get("kind") or "model",
        "positionMm": pos_out,
        "centerMm": pos_out[:2] if pos_out else None,
        "outlineMm": outline_out,
        "scale": _r(scale, 6),
        "scaleRatio": raw.get("scaleRatio"),
        "useSheetScale": raw.get("useSheetScale"),
        "orientation": raw.get("orientation"),
        "annotationCount": ann_out,
        "dimCount": dim_out,
    }


def build_report(sheet: dict[str, Any] | None = None,
                 views: list[dict[str, Any]] | None = None,
                 dims: list[dict[str, Any]] | None = None,
                 model_dims: dict[str, Any] | None = None,
                 margin_mm: float = 4.0,
                 scale_tol: float = _EPS,
                 limit: int = 30,
                 expected_views: list[str] | None = None,
                 expected_view_count: int | None = None,
                 expect_title: dict[str, Any] | None = None,
                 title_block: dict[str, Any] | None = None,
                 missing_dims: dict[str, Any] | None = None) -> dict[str, Any]:
    """把只读采集结果规整成自检报告（纯函数，离线可测）。

    sheet: {name, sizeMm:[w,h], scale, ...}
    views: [{name,typeName,kind,outlineMm,scale,dimCount}]
    dims:  [{name,view,viewKind,valueMm,dimType,textMm,texts:[...]}]
    model_dims: {model,path,scanned,marked,unmarked,dimensions:[{name,marked,...}]}
    missing_dims: drawing_missing_dims 的结果（缺标候选清单，可选）
    title_block: {available, noteCount, notes:[{name,text,propertyLink}]}
    expected_views / expected_view_count: 出图验收期望的视图名/数量
    expect_title: {name/code/material 或 名称/代号/材料} 标题栏期望值
    """
    views = [v for v in (views or []) if isinstance(v, dict)]
    view_list = [_normalize_view(v, i) for i, v in enumerate(views)]
    model_views = [v for v in views if v.get("kind") != "sheet"]
    dims = [d for d in (dims or []) if isinstance(d, dict)]
    sheet = sheet if isinstance(sheet, dict) else {}
    margin_mm = max(0.0, float(margin_mm or 0.0))
    limit = max(1, int(limit or 30))
    issues: list[dict[str, Any]] = []

    # ---------------- 0) 视图数量/名称完整性 ----------------
    exp_names = [str(x) for x in (expected_views or []) if str(x).strip()]
    exp_count = int(expected_view_count) if expected_view_count is not None else None
    view_presence_issues: list[dict[str, Any]] = []
    present_names = [str(v.get("name") or "") for v in model_views]
    missing_views = [n for n in exp_names if n not in present_names]
    count_mismatch = exp_count is not None and len(model_views) != exp_count
    if count_mismatch or missing_views:
        if count_mismatch:
            view_presence_issues.append(_issue(
                "ERROR", "VIEW_MISSING",
                "模型视图数量不符：期望 %d 个，实际 %d 个（%s）"
                % (exp_count, len(model_views), "、".join(present_names) or "无"),
                expectedCount=exp_count, actualCount=len(model_views),
                present=present_names, missing=missing_views,
            ))
        else:
            view_presence_issues.append(_issue(
                "ERROR", "VIEW_MISSING",
                "缺少期望视图：%s（实际：%s）"
                % ("、".join(missing_views), "、".join(present_names) or "无"),
                missing=missing_views, present=present_names,
            ))
    check_requested = bool(exp_names) or exp_count is not None
    view_presence_check = {
        "status": ("fail" if view_presence_issues else "pass") if check_requested else "skipped",
        "expectedCount": exp_count if exp_count is not None else (len(exp_names) if exp_names else None),
        "expectedNames": exp_names or None,
        "actualCount": len(model_views),
        "presentNames": present_names,
        "missingNames": missing_views,
        "issues": view_presence_issues,
    }
    issues.extend(view_presence_issues)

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
    title_block_collision: dict[str, Any] = {
        "status": "skipped", "zoneMm": None, "collisions": [], "issues": [],
    }
    layout_utilization: dict[str, Any] = {
        "status": "skipped", "inkRatio": None, "density": None, "blockMm": None,
        "usableBandMm": None, "marginsMm": None, "marginsBandMm": None,
        "emptyBandsMm": None, "offCenterMm": None, "suggestions": [], "issues": [],
    }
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

        # T41：视图是否压进右下标题栏预留区（与 _auto_layout_views 同口径）。
        tb_check = drawing_layout_fit.check_title_block(
            model_views, [width, height], layout_margin_mm=10.0)
        tb_issues: list[dict[str, Any]] = []
        for hit in tb_check["collisions"]:
            ow, oh = hit["overlapSizeMm"]
            item = _issue(
                "ERROR", "VIEW_TITLE_BLOCK_OVERLAP",
                "视图 %s 与右下标题栏预留区重叠 %.1f×%.1f mm"
                % (hit["view"], ow, oh),
                view=hit["view"], outlineMm=hit["outlineMm"],
                overlapRectMm=hit["overlapRectMm"], overlapSizeMm=hit["overlapSizeMm"],
            )
            tb_issues.append(item)
        bounds_issues.extend(tb_issues)
        title_block_collision = {
            "status": "fail" if tb_issues else (
                "pass" if tb_check.get("checkedViews") else "skipped"),
            "zoneMm": tb_check.get("zoneMm"),
            "checkedViews": tb_check.get("checkedViews", 0),
            "collisions": tb_check["collisions"],
            "issues": tb_issues,
        }
        # T41 第三切片：版面利用 / 均衡度。**独立记账**，不并入 bounds_issues，
        # 避免把"版面偏空/偏边"这类审美项升级成影响整体 pass 的 WARN。
        bal = drawing_layout_fit.analyze_balance(model_views, [width, height], 10.0)
        layout_utilization = {
            "status": ("warn" if bal.get("issues") else
                       ("pass" if bal.get("viewCount") else "skipped")),
            "inkRatio": bal.get("inkRatio"),
            "density": bal.get("density"),
            "blockMm": bal.get("blockMm"),
            "usableBandMm": bal.get("usableBandMm"),
            "marginsMm": bal.get("marginsMm"),
            "marginsBandMm": bal.get("marginsBandMm"),
            "emptyBandsMm": bal.get("emptyBandsMm"),
            "offCenterMm": bal.get("offCenterMm"),
            "suggestions": bal.get("suggestions") or [],
            "issues": [{"severity": i.get("severity"), "code": i.get("code"),
                        "message": i.get("message")}
                       for i in (bal.get("issues") or [])],
        }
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
        "titleBlockCollision": title_block_collision,
        "layoutUtilization": layout_utilization,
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

    # ---------------- 5) 标题栏占位/期望字段/链接状态 ----------------
    title_issues: list[dict[str, Any]] = []
    title_check: dict[str, Any]
    if isinstance(title_block, dict) and title_block.get("available"):
        notes = [n for n in (title_block.get("notes") or []) if isinstance(n, dict)]
        placeholders: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        for n in notes:
            text = str(n.get("text") or "")
            link = str(n.get("propertyLink") or "")
            is_placeholder = bool(re.search(r"图样(?:名称|代号|图号)|<\s*未指定\s*>", text))
            if is_placeholder:
                placeholders.append({"note": n.get("name"), "text": text, "link": link})
                title_issues.append(_issue(
                    "ERROR", "TITLE_PLACEHOLDER",
                    "标题栏仍是模板占位文字「%s」（注释 %s）"
                    % (text, n.get("name") or "?"),
                    note=n.get("name"), text=text, propertyLink=link,
                ))
            # 文本里直接露出 $PRP/$PRPSHEET 公式，说明链接没求值/写坏。
            if "$PRP" in text.upper():
                unresolved.append({"note": n.get("name"), "text": text, "link": link})
                title_issues.append(_issue(
                    "ERROR", "TITLE_LINK_UNRESOLVED",
                    "标题栏注释 %s 文本仍是未解析公式「%s」"
                    % (n.get("name") or "?", text),
                    note=n.get("name"), text=text, propertyLink=link,
                ))

        exp_raw = expect_title if isinstance(expect_title, dict) else {}
        exp_map: dict[str, str] = {}
        for canonical, aliases in (("名称", ("名称", "name", "title")),
                                   ("代号", ("代号", "code", "number")),
                                   ("材料", ("材料", "material"))):
            for alias in aliases:
                val = exp_raw.get(alias)
                if val not in (None, ""):
                    exp_map[canonical] = str(val)
                    break
        combined_texts = [str(n.get("text") or "") for n in notes]
        found_fields: dict[str, str] = {}
        missing_fields: list[str] = []
        for field, expected in exp_map.items():
            hit = next((t for t in combined_texts if expected in t), "")
            if hit:
                found_fields[field] = hit
            else:
                missing_fields.append(field)
                title_issues.append(_issue(
                    "ERROR", "TITLE_FIELD_MISSING",
                    "标题栏未找到期望字段 %s=「%s」" % (field, expected),
                    field=field, expected=expected,
                ))
        title_check = {
            "status": "fail" if title_issues else "pass",
            "noteCount": int(title_block.get("noteCount") or len(notes)),
            "scannedNotes": len(notes),
            "fields": found_fields,
            "expected": exp_map or None,
            "missingFields": missing_fields,
            "placeholders": placeholders,
            "unresolvedLinks": unresolved,
            "issues": title_issues,
        }
    else:
        note = (title_block.get("note") if isinstance(title_block, dict) else None) \
            or "未读取标题栏注释"
        title_check = {"status": "skipped", "note": note, "issues": []}
    issues.extend(title_issues)

    # ---------------- 4.5) 缺标候选清单（T42） ----------------
    missing_check: dict[str, Any]
    if isinstance(missing_dims, dict):
        candidates = [c for c in (missing_dims.get("candidates") or [])
                      if isinstance(c, dict)]
        missing_check = {
            "status": missing_dims.get("status")
                      or ("warn" if candidates else "pass"),
            "total": int(missing_dims.get("total") or len(candidates)),
            "truncated": bool(missing_dims.get("truncated")),
            "toleranceMm": missing_dims.get("toleranceMm"),
            "drawingTokens": missing_dims.get("drawingTokens"),
            "candidates": candidates,
            "note": missing_dims.get("note"),
        }
        if missing_dims.get("skipped"):
            missing_check["skipped"] = missing_dims["skipped"]
            if missing_dims.get("skippedNote"):
                missing_check["skippedNote"] = missing_dims["skippedNote"]
        if missing_dims.get("error"):
            missing_check["error"] = missing_dims["error"]
        if candidates:
            codes = {}
            for c in candidates:
                codes[str(c.get("kind") or "?")] = codes.get(str(c.get("kind") or "?"), 0) + 1
            item = _issue(
                "WARN", "MISSING_DIM_CANDIDATES",
                "图面缺 %d 条候选标注（%s），可用 drawing_pick + drawing_dimension 补标"
                % (len(candidates),
                   "、".join("%s %d" % (k, v) for k, v in sorted(codes.items()))),
                candidates=len(candidates), kinds=codes,
            )
            issues.append(item)
            missing_check["issue"] = item
    else:
        missing_check = {
            "status": "skipped",
            "note": "未取到模型尺寸/孔/螺纹清单，缺标清单跳过",
            "candidates": [],
        }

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
        "modelViews": len(model_views),
        "sheetViews": len([v for v in views if v.get("kind") == "sheet"]),
        "totalViews": len(views),
        "viewsIncludesSheet": any(v.get("kind") == "sheet" for v in views),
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
            "viewList": {
                "status": "pass" if view_list else "skipped",
                "count": len(view_list),
                "modelCount": len(model_views),
                "views": view_list,
            },
            "viewCompleteness": view_presence_check,
            "viewScale": view_scale_check,
            "viewBounds": view_bounds_check,
            "dimensionText": dim_text_check,
            "modelDimensions": model_check,
            "titleBlock": title_check,
            "missingDims": missing_check,
        },
        "views": view_list,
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


_NON_DRAWING_HOSTS = {
    "RefPlane", "RefAxis", "RefPoint", "RefCurve", "RefSurface", "RefDatum",
    "Origin", "DatumOrigin", "DatumTarget", "CoordSys", "CoordinateSystem",
}


def _non_drawing_host_reason(feat_name, kind):
    """T42：判断某个特征的尺寸是否本来就不该出现在工程图上。

    返回 ``reference`` / ``fillet`` / ``pattern`` 或 None：
    - 参考几何（基准面/轴/原点/坐标系）的偏移、角度是建模辅助参数；
    - 圆角/倒角半径按 GB 惯例写在技术要求（未注圆角 R…），不逐条标注；
    - 阵列/镜像的驱动参数（间距、角度、周长派生值）不是图面尺寸。
    """
    k = str(kind or "")
    name = str(feat_name or "")
    low = (k + " " + name).lower()
    if k in _NON_DRAWING_HOSTS or k.startswith(("Ref", "Datum")):
        return "reference"
    if any(t in low for t in ("fillet", "chamfer", "圆角", "倒角")):
        return "fillet"
    if any(t in low for t in ("pattern", "mirror", "阵列", "镜像")):
        return "pattern"
    return None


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
    skipped = {"reference": 0, "fillet": 0, "pattern": 0}
    try:
        items = sw_com.tree_items(model_doc)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "note": "遍历模型特征树失败：%s" % str(exc)[:160],
                "model": ref.get("title"), "path": ref.get("path"),
                "scanned": 0, "dimensions": []}

    for feat_name, kind, feat in items:
        skip = _non_drawing_host_reason(feat_name, kind)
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
            if skip:
                # 参考几何偏移、圆角/倒角半径、阵列/镜像驱动参数不是"该标没标"的图面尺寸
                skipped[skip] += 1
                continue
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

    holes: dict[str, int] = {}
    try:
        for dia, count in (sw_com._model_hole_diameter_counts(model_doc) or {}).items():
            cnt = int(count or 0)
            if cnt > 0:
                holes["%g" % round(float(dia), 3)] = cnt
    except Exception as exc:  # noqa: BLE001 —— 孔统计失败只降级缺标清单
        holes = {}
        stat_err = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    else:
        stat_err = None

    threads: dict[str, int] = {}
    try:
        spec = sw_com._model_cosmetic_threads(model_doc) or {}
        for entry in spec.get("entries") or []:
            name = str(entry.get("threadSpec") or "").upper().strip()
            if name:
                threads[name] = threads.get(name, 0) + 1
    except Exception as exc:  # noqa: BLE001
        threads = {}
        stat_err = stat_err or "%s: %s" % (type(exc).__name__, str(exc)[:120])

    out = {
        "available": True,
        "model": ref.get("title") or ref.get("path"),
        "path": ref.get("path"),
        "view": ref.get("view"),
        "scanned": len(dims),
        "dimensions": dims,
        "holesMm": holes,
        "threads": threads,
        "skipped": skipped,
    }
    if any(skipped.values()):
        out["skippedNote"] = ("已跳过不作为图面尺寸的驱动参数：参考几何 %d、圆角/倒角 %d、"
                              "阵列/镜像 %d" % (skipped["reference"], skipped["fillet"],
                                                skipped["pattern"]))
    if stat_err:
        out["statsError"] = stat_err
    return out


def _build_missing_dims(model_dims: dict[str, Any],
                        dims: list[dict[str, Any]]) -> dict[str, Any]:
    """T42：模型清单 ⇄ 图面文字差集，产出缺标候选（纯规则，见 drawing_missing_dims）。

    只读：候选里的 ``suggest`` 只是建议的 ``drawing_pick``/``drawing_dimension``
    调用形状，绝不自动补标。孔壁统计会把外圆柱凸台一并计入，因此候选里写明
    "外圆柱也会计入，请按需采用"，不做成判定性错误。
    """
    import drawing_missing_dims as md  # noqa: PLC0415

    texts: list[str] = []
    for rec in dims or []:
        if not isinstance(rec, dict):
            continue
        for text in rec.get("texts") or []:
            if text not in (None, ""):
                texts.append(str(text))
        if rec.get("valueMm") is not None:
            texts.append(str(rec.get("valueMm")))
    inventory = {
        "modelDims": [d for d in (model_dims.get("dimensions") or [])
                      if isinstance(d, dict)],
        "holesMm": model_dims.get("holesMm") or {},
        "threads": model_dims.get("threads") or {},
    }
    report = md.missing_candidates(inventory, texts)
    report["status"] = "warn" if report.get("candidates") else "pass"
    report["note"] = ("孔候选来自圆柱面统计，外圆柱凸台也会计入，请按需采用；"
                      "候选只作建议，不自动补标")
    if model_dims.get("skipped"):
        report["skipped"] = dict(model_dims.get("skipped") or {})
        if model_dims.get("skippedNote"):
            report["skippedNote"] = model_dims.get("skippedNote")
    return report


def _collect_title_block(drw, expected_values: list[str] | None = None) -> dict[str, Any]:
    """只读读图纸格式/标题栏注释（GetFirstView().GetNotes）。

    返回标题相关注释：text 是显示文字，propertyLink 是原始公式（如
    ``$PRPSHEET:"名称"``）。只保留可能属于标题栏的注释，避免把 90+ 个
    图框分区号/表格文字全塞进报告。模板占位文字被 SetText 改掉后不再
    含关键字，因此同时保留命中 expectTitle 期望值的注释，保证验收可回读。
    """
    import sw_com  # noqa: PLC0415

    try:
        view = sw_com._value(drw, "GetFirstView")
        raw_notes = sw_com._value(view, "GetNotes")
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "note": "读取图纸注释失败：%s: %s" % (
            type(exc).__name__, str(exc)[:120]), "notes": []}
    if raw_notes is None:
        return {"available": False, "note": "当前图纸没有可读注释（GetNotes 为空）", "notes": []}
    try:
        seq = list(raw_notes)
    except TypeError:
        seq = [raw_notes]
    keys = ("图样", "名称", "代号", "材料", "材质", "未指定", "PRPSHEET", "$PRPSHEET")
    expected_vals = [str(v) for v in (expected_values or []) if v not in (None, "")]
    notes: list[dict[str, Any]] = []
    for n in seq:
        rec = {"name": "", "text": "", "propertyLink": ""}
        for key, attr in (("name", "GetName"), ("text", "GetText"),
                          ("propertyLink", "PropertyLinkedText")):
            try:
                val = sw_com._value(n, attr)
            except Exception:  # noqa: BLE001
                val = ""
            rec[key] = str(val) if val is not None else ""
        hay = rec["text"] + " " + rec["propertyLink"]
        if any(k in hay for k in keys) or any(v in rec["text"] for v in expected_vals):
            notes.append(rec)
    return {"available": True, "noteCount": len(seq), "notes": notes}


def review_drawing(drw, margin_mm: float = 4.0, include_model_dims: bool = True,
                   scale_tol: float = _EPS, limit: int = 30,
                   expected_views: list[str] | None = None,
                   expected_view_count: int | None = None,
                   expect_title: dict[str, Any] | None = None,
                   budget_ms: float | None = None) -> dict[str, Any]:
    """对当前活动图纸做只读自检，返回 ``build_report`` 结果。

    严禁调用重建、重绘、激活视图/图纸、设置 MarkedForDrawing、保存等写接口；
    只读 Getter。任何一项读失败都降级为 ``skipped/unavailable`` 并保留其余结果。
    budget_ms>0 时：视图/尺寸主检查照常跑，慢阶段（模型尺寸对照/标题栏注释）
    若已超总预算则跳过并在 timing.skippedPhases / summary.partial 标记。
    """
    import sw_com  # noqa: PLC0415

    started = time.perf_counter()
    budgeting = budget_ms is not None and float(budget_ms or 0) > 0
    budget = float(budget_ms) if budgeting else None
    phase_ms: dict[str, float] = {}
    skipped_phases: list[dict[str, str]] = []

    def elapsed_ms() -> float:
        return (time.perf_counter() - started) * 1000.0

    t0 = time.perf_counter()
    sheet = _current_sheet_info(drw)
    phase_ms["sheet"] = round((time.perf_counter() - t0) * 1000.0, 1)

    t0 = time.perf_counter()
    try:
        raw_views = sw_com.drawing_views(drw, include_sheet=True)
    except Exception as exc:  # noqa: BLE001
        raw_views = []
        sheet["viewReadError"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    phase_ms["views"] = round((time.perf_counter() - t0) * 1000.0, 1)

    t0 = time.perf_counter()
    try:
        dims = _collect_drawing_dims(drw)
    except Exception as exc:  # noqa: BLE001
        dims = []
        sheet["dimReadError"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    phase_ms["dims"] = round((time.perf_counter() - t0) * 1000.0, 1)
    views = [dict(v) for v in raw_views]

    if not include_model_dims:
        model_dims = {
            "available": False, "note": "includeModelDims=false，跳过",
            "skipped": True, "scanned": 0, "dimensions": []}
    else:
        skip_reason = budget_skip_reason(
            elapsed_ms(), budget, "modelDims", _PHASE_ESTIMATE_MS.get("modelDims"))
        if skip_reason:
            model_dims = {
                "available": False, "note": skip_reason, "skipped": True,
                "budgetSkipped": True, "scanned": 0, "dimensions": []}
            skipped_phases.append({"phase": "modelDims", "reason": skip_reason})
        else:
            t0 = time.perf_counter()
            try:
                model_dims = _collect_model_dims(drw)
            except Exception as exc:  # noqa: BLE001
                model_dims = {
                    "available": False, "skipped": True,
                    "note": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                    "scanned": 0, "dimensions": []}
            phase_ms["modelDims"] = round((time.perf_counter() - t0) * 1000.0, 1)

    expect_vals: list[str] = []
    if isinstance(expect_title, dict):
        for v in expect_title.values():
            if v not in (None, ""):
                s = str(v)
                if s not in expect_vals:
                    expect_vals.append(s)
    skip_reason = budget_skip_reason(
        elapsed_ms(), budget, "titleBlock", _PHASE_ESTIMATE_MS.get("titleBlock"))
    if skip_reason:
        title_block = {"available": False, "note": skip_reason, "notes": []}
        skipped_phases.append({"phase": "titleBlock", "reason": skip_reason})
    else:
        t0 = time.perf_counter()
        try:
            title_block = _collect_title_block(drw, expect_vals)
        except Exception as exc:  # noqa: BLE001
            title_block = {"available": False, "note": "%s: %s" % (
                type(exc).__name__, str(exc)[:120]), "notes": []}
        phase_ms["titleBlock"] = round((time.perf_counter() - t0) * 1000.0, 1)

    missing = None
    if model_dims.get("available") or model_dims.get("holesMm") or model_dims.get("threads"):
        try:
            missing = _build_missing_dims(model_dims, dims)
        except Exception as exc:  # noqa: BLE001 —— 缺标清单失败不能拖垮其余检查
            missing = {"status": "error",
                       "error": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                       "candidates": []}

    result = build_report(sheet=sheet, views=views, dims=dims, model_dims=model_dims,
                          margin_mm=margin_mm, scale_tol=scale_tol, limit=limit,
                          expected_views=expected_views,
                          expected_view_count=expected_view_count,
                          expect_title=expect_title, title_block=title_block,
                          missing_dims=missing)
    elapsed = round(elapsed_ms(), 1)
    result["timing"] = {
        "elapsedMs": elapsed,
        "phasesMs": phase_ms,
        "budgetMs": budget,
        "skippedPhases": skipped_phases,
        "partial": bool(skipped_phases),
    }
    result["summary"]["partial"] = bool(skipped_phases)
    result["summary"]["skippedPhases"] = [x["phase"] for x in skipped_phases]
    return result