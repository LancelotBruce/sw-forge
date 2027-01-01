# -*- coding: utf-8 -*-
"""dwg_bom 编排实现（从 ops_bom.py 拆出，保持入口与行为不变）。"""


def _bom_options(args, *, _anchor_code, _bom_template, _bom_type, sw_com):
    """解析 BOM 类型、模板、锚点/坐标与角点参数。"""
    bom_type = _bom_type(args.get("bomType"))
    template = _bom_template(args.get("template"))
    use_anchor = bool(args.get("useAnchorPoint", True))
    anchor_type = _anchor_code(args.get("anchor"))
    x_mm = float(args.get("xMm") or 0.0)
    y_mm = float(args.get("yMm") or 0.0)
    corner_raw = str(args.get("anchorCorner") or args.get("anchor_corner")
                     or args.get("xAnchor") or "rightBottom").strip().lower()
    left_bottom = corner_raw in ("leftbottom", "left_bottom", "left", "bottomleft", "bottom_left")
    corner_norm = "leftBottom" if left_bottom else "rightBottom"
    if not use_anchor and (x_mm == 0.0 and y_mm == 0.0):
        raise sw_com.SwError(
            "BAD_REQUEST：useAnchorPoint=false 时要给 xMm / yMm（xMm=表格右边界、yMm=底边，单位 mm）")
    return {
        "bom_type": bom_type,
        "template": template,
        "use_anchor": use_anchor,
        "anchor_type": anchor_type,
        "x_mm": x_mm,
        "y_mm": y_mm,
        "corner_raw": corner_raw,
        "corner_norm": corner_norm,
        "left_bottom": left_bottom,
    }


def _build_bom_info(drw, table, args, opts, view, views, sheet_now, rows, cols, x_mm, *,
                    bom_type_cn, _cell, _column_props, _sheet_names, _table_position, _table_sheet, sw_com):
    """组装 BOM 表格回执，包含锚点提示、表头与列属性。"""
    use_anchor = opts["use_anchor"]
    table_width_mm = opts["table_width_mm"]
    info = {
        "ok": True,
        "op": "dwg_bom",
        "drawing": sw_com.doc_title(drw),
        # 表格自己的 Owner 才是最准的（GetCurrentSheet 偶尔读不到）
        "sheet": _table_sheet(table) or sheet_now,
        "sheets": _sheet_names(drw),
        "view": view["name"],
        "views": [v["name"] for v in views],
        "bomType": opts["bom_type"],
        "bomTypeName": bom_type_cn.get(opts["bom_type"]),
        "template": opts["template"],
        "useAnchorPoint": use_anchor,
        "anchor": (str(args.get("anchor") or "bottom_right") if use_anchor else None),
        "atMm": None if use_anchor else [x_mm, opts["y_mm"]],
        "anchorCorner": None if use_anchor else opts["corner_norm"],
        "anchorCornerRequested": None if use_anchor else opts["corner_raw"],
        "tableWidthMm": table_width_mm,
        "xLeftMm": round(x_mm - table_width_mm, 3) if (not use_anchor and table_width_mm is not None) else None,
        "rowCount": rows,
        "columnCount": cols,
        "positionMm": _table_position(table),
    }
    try:
        info["components"] = int(table.GetComponentsCount(0))
    except Exception:  # noqa: BLE001
        info["components"] = None
    if use_anchor and info["positionMm"]:
        # 每张图纸格式自带几个 BOM 定位点不一定；新建图纸常常只有一个（还在左上角），
        # 这时 AnchorType 会被忽略。落点明显不是 gb_a2 那套 (584,66) 就给一句提示。
        px, py = info["positionMm"][0], info["positionMm"][1]
        if abs(px - 584.0) > 2.0 or abs(py - 66.0) > 2.0:
            info["anchorNote"] = ("这张图纸的 BOM 锚点在 (%.1f, %.1f) mm，"
                                  "AnchorType=%s 被忽略（该图纸格式只定义了一个定位点）。"
                                  "要固定位置就 useAnchorPoint=false 给 xMm/yMm。"
                                  % (px, py, opts["anchor_type"]))
    info["headers"] = [_cell(table, rows - 1 if rows > 1 else 0, c) for c in range(cols)]
    info["columns"] = _column_props(table, cols)
    for i in range(min(len(info["headers"]), len(info["columns"]))):
        info["columns"][i]["header"] = info["headers"][i]
    return info


def _empty_bom_error(drw, _bom_features, _delete_feature, sw_com):
    """空表（只有表头）时尝试删除并抛出带特征名的错误。"""
    name = None
    feats = _bom_features(drw)
    if feats:
        name = feats[-1]["name"]
    removed = _delete_feature(drw, name) if name else False
    raise sw_com.SwError(
        "BOM_EMPTY：插出来的表没有任何数据行（rowCount=1，只含表头）。"
        "多半是 BomType 或视图选错；已%s那张空表 %s。"
        % ("尝试删除" if removed else "未能删除", name or "（未拿到特征名）"))


def run(args, *,
        BOM_TYPE_CN, _activate_sheet, _anchor_code, _auto_balloon, _bom_features,
        _bom_template, _bom_type, _cell, _column_props, _current_sheet,
        _delete_feature, _drawing_doc, _insert_bom, _pick_view, _sheet_names, _sw,
        _table_dims, _table_position, _table_sheet, _table_width_mm, os, sw_com,
    ):
    """dwg_bom 主体；依赖由 ops_bom.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    drw = _drawing_doc(sw, args)
    sheet_wanted = str(args.get("sheet") or "").strip()
    if sheet_wanted:
        _activate_sheet(drw, sheet_wanted)
    sheet_now = _current_sheet(drw)
    view, views = _pick_view(drw, args.get("view"))
    opts = _bom_options(
        args,
        _anchor_code=_anchor_code,
        _bom_template=_bom_template,
        _bom_type=_bom_type,
        sw_com=sw_com,
    )
    use_anchor = opts["use_anchor"]
    x_mm, y_mm = opts["x_mm"], opts["y_mm"]
    anchor_type, bom_type = opts["anchor_type"], opts["bom_type"]
    template = opts["template"]

    before_names = {f["name"] for f in _bom_features(drw)}
    table = _insert_bom(view["obj"], use_anchor, x_mm, y_mm, anchor_type, bom_type, template)
    if table is None:
        raise sw_com.SwError(
            "BOM_FAILED：InsertBomTable4 返回 None（视图 %s，模板 %s）。"
            "常见原因：视图不是装配体视图、模板不可读、或文档正处在编辑状态。"
            % (view["name"], os.path.basename(template)))

    rows, cols = _table_dims(table)
    table_width_mm = _table_width_mm(table, cols)
    if not use_anchor and opts["left_bottom"]:
        # xMm 语义是右边界；要按左边界摆放就先量出表宽，删掉临时表再按
        # 右边界 = 左边界 + 表宽 重插，避免让调用方自己猜表宽。
        if table_width_mm is None:
            raise sw_com.SwError("BOM_WIDTH_UNKNOWN：无法读取列宽，不能按左边界自动反推右边界")
        new_names = [f["name"] for f in _bom_features(drw) if f["name"] not in before_names]
        if not new_names or not _delete_feature(drw, new_names[-1]):
            raise sw_com.SwError("BOM_REPLACE_FAILED：按左边界重摆时删不掉临时表 %r"
                                 % (new_names[-1] if new_names else ""))
        x_mm = x_mm + table_width_mm
        table = _insert_bom(view["obj"], use_anchor, x_mm, y_mm, anchor_type, bom_type, template)
        if table is None:
            raise sw_com.SwError("BOM_FAILED：按左边界重摆时 InsertBomTable4 返回 None")
        rows, cols = _table_dims(table)
    opts["table_width_mm"] = table_width_mm
    info = _build_bom_info(
        drw, table, args, opts, view, views, sheet_now, rows, cols, x_mm,
        bom_type_cn=BOM_TYPE_CN,
        _cell=_cell,
        _column_props=_column_props,
        _sheet_names=_sheet_names,
        _table_position=_table_position,
        _table_sheet=_table_sheet,
        sw_com=sw_com,
    )

    if rows <= 1:
        _empty_bom_error(drw, _bom_features, _delete_feature, sw_com)

    if bool(args.get("autoBalloon", False)):
        info["balloons"] = _auto_balloon(
            drw, view["name"], int(args.get("balloonLayout", 1) or 1))
    return info
