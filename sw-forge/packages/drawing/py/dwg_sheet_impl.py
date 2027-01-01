# -*- coding: utf-8 -*-
"""dwg_sheet 编排实现（从 ops_sheet.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        PAPERS, _current_sheet, _drawing_doc, _next_sheet_name, _sheet_brief,
        _sheet_names, _sw, sw_com,
    ):
    """dwg_sheet 主体；依赖由 ops_sheet.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    drw = _drawing_doc(sw, args)
    action = str(args.get("action") or "list").strip().lower()
    if action not in ("list", "new", "activate"):
        raise sw_com.SwError(
            "BAD_REQUEST：不认识的 action %r。可用：list / new / activate" % args.get("action"))

    names = _sheet_names(drw)
    if action == "list":
        sheets = [_sheet_brief(drw, n) for n in names]
        return {"ok": True, "op": "dwg_sheet", "action": "list",
                "drawing": sw_com.doc_title(drw), "count": len(sheets),
                "current": _current_sheet(drw), "sheets": sheets}

    if action == "activate":
        want = str(args.get("name") or "").strip()
        if not want:
            raise sw_com.SwError("BAD_REQUEST：activate 要给 name")
        if want not in names:
            raise sw_com.SwError(
                "NO_SHEET：没有图纸 %r（现有：%s）" % (want, "、".join(names)))
        drw.ActivateSheet(want)
        return {"ok": True, "op": "dwg_sheet", "action": "activate",
                "drawing": sw_com.doc_title(drw), "current": _current_sheet(drw),
                "sheets": [_sheet_brief(drw, n) for n in names]}

    # ---- new
    want = str(args.get("name") or "").strip() or _next_sheet_name(names)
    if want in names:
        raise sw_com.SwError(
            "SHEET_EXISTS：已经有一张叫 %r 的图纸（现有：%s）。换个 name，"
            "或者先用 action=activate 切过去。" % (want, "、".join(names)))

    paper_key = str(args.get("paper") or "").strip().lower()
    if paper_key and paper_key not in PAPERS:
        raise sw_com.SwError(
            "BAD_REQUEST：不认识的 paper %r。可用：%s" % (args.get("paper"), " / ".join(PAPERS)))
    if not paper_key:
        # 不给就沿用第一张图纸的图幅
        base = _sheet_brief(drw, names[0]) if names else {}
        paper_key = base.get("paper") if base.get("paper") in PAPERS else "a4"
    paper_code, template_code, width_mm, height_mm = PAPERS[paper_key]

    scale = float(args.get("scale") or 1.0)
    if scale <= 0:
        raise sw_com.SwError("BAD_REQUEST：scale 必须 > 0")

    args16 = (want, paper_code, template_code, 1.0, 1.0, True, "",
              0.0, 0.0, "", 0.0, 0.0, 0.0, 0.0, 0, 0)
    ret = None
    try:
        ret = drw.NewSheet4(*args16)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "SHEET_FAILED：NewSheet4（16 参）失败：%s: %s"
            % (type(exc).__name__, str(exc)[:200])) from exc

    names_after = _sheet_names(drw)
    if want not in names_after:
        raise sw_com.SwError(
            "SHEET_FAILED：NewSheet4 返回 %r，但图纸列表里没有 %r（现有：%s）"
            % (ret, want, "、".join(names_after)))

    drw.ActivateSheet(want)
    scale_note = None
    try:
        sh = drw.Sheet(want)
        sh.SetScale(float(scale), 1.0, False, False)
    except Exception as exc:  # noqa: BLE001
        scale_note = "%s: %s" % (type(exc).__name__, str(exc)[:140])

    info = _sheet_brief(drw, want)
    if scale_note:
        info["scaleError"] = scale_note
    # NewSheet4 的 Scale1/Scale2 不生效，这里必须回读确认
    if info.get("scale") is not None and abs(float(info["scale"]) - scale) > 1e-6:
        info["scaleNote"] = ("SetScale 后回读 %s，与请求的 %s 不一致"
                            % (info.get("scale"), scale))
    return {
        "ok": True, "op": "dwg_sheet", "action": "new",
        "drawing": sw_com.doc_title(drw),
        "sheet": info,
        "current": _current_sheet(drw),
        "count": len(names_after),
        "sheets": [_sheet_brief(drw, n) for n in names_after],
        "requestedScale": scale,
    }
