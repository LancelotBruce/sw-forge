# -*- coding: utf-8 -*-
"""bom 编排实现（从 ops_assembly.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _bom_children, _bom_flag, _bom_properties, _bom_suppressed, _bom_write_csv,
        _comp_info, _components, _require_assembly, _target_doc, os, sw_com,
    ):
    """bom 主体；依赖由 ops_assembly.py 入口注入以保持测试接缝。"""
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档")
    _require_assembly(doc, "BOM")
    mode_raw = args.get("mode")
    if mode_raw is None or str(mode_raw).strip() == "":
        mode = "parts" if args.get("top") is False else "top"
    else:
        mode = str(mode_raw).strip().lower()
    if mode not in ("parts", "top"):
        raise sw_com.SwError("BAD_REQUEST：mode 只能是 top 或 parts")
    group_by = str(args.get("group_by") or "file").strip().lower()
    if group_by not in ("file", "config"):
        raise sw_com.SwError("BAD_REQUEST：group_by 只能是 file 或 config")
    try:
        limit = int(args.get("limit") if args.get("limit") is not None else 1000)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：limit 必须是 1~5000 的整数")
    if limit < 1 or limit > 5000:
        raise sw_com.SwError("BAD_REQUEST：limit 必须在 1~5000 之间（收到 %d）" % limit)
    raw_props = args.get("properties")
    if raw_props is None:
        wanted = []
    elif isinstance(raw_props, str):
        wanted = [p.strip() for p in raw_props.split(",") if p.strip()]
    elif isinstance(raw_props, (list, tuple)):
        wanted = [str(p).strip() for p in raw_props if str(p).strip()]
    else:
        raise sw_com.SwError("BAD_REQUEST：properties 必须是属性名数组或逗号分隔字符串")
    dedup = []
    seen_wanted = set()
    for name in wanted:
        cf = name.casefold()
        if cf not in seen_wanted:
            dedup.append(name)
            seen_wanted.add(cf)
    wanted = dedup
    include_excluded = bool(args.get("includeExcluded", args.get("include_excluded", False)))
    include_suppressed = bool(args.get("includeSuppressed", args.get("include_suppressed", False)))
    include_envelope = bool(args.get("includeEnvelope", args.get("include_envelope", False)))
    overwrite = bool(args.get("overwrite", False))

    filters = {"suppressed": 0, "envelope": 0, "excluded": 0}
    index, rows = {}, []
    prop_cache = {}

    def add_component(comp):
        info = _comp_info(comp)
        key = (
            (info["path"] or info["name"]).casefold(),
            info["config"].casefold() if group_by == "config" else "",
        )
        if key not in index:
            row = {
                "path": info["path"],
                "file": os.path.basename(info["path"]) if info["path"] else info["name"],
                "config": info["config"],
                "qty": 0,
                "fixed": 0,
                "properties": {},
            }
            index[key] = row
            rows.append(row)
        row = index[key]
        row["qty"] += 1
        if info.get("fixed"):
            row["fixed"] += 1
        cache_key = ((info["path"] or info["name"]).casefold(), info["config"].casefold())
        if cache_key not in prop_cache:
            prop_cache[cache_key] = _bom_properties(comp, info["config"], wanted)
        props, note = prop_cache[cache_key]
        for prop_name, prop_value in props.items():
            row["properties"].setdefault(prop_name, prop_value)
        if note and not row.get("propertiesNote"):
            row["propertiesNote"] = note

    def walk(comp, depth=0):
        if depth > 32:
            return
        if not include_suppressed and _bom_suppressed(comp):
            filters["suppressed"] += 1
            return
        if not include_excluded and _bom_flag(comp, "ExcludeFromBOM"):
            filters["excluded"] += 1
            return
        if not include_envelope and _bom_flag(comp, "IsEnvelope"):
            filters["envelope"] += 1
            return
        info = _comp_info(comp)
        path_lower = str(info.get("path") or "").lower()
        is_part = path_lower.endswith(".sldprt")
        if mode == "parts" and not is_part:
            for child in _bom_children(comp):
                walk(child, depth + 1)
            return
        add_component(comp)

    for comp in _components(doc, top_only=True):
        walk(comp, 0)

    rows.sort(key=lambda r: (str(r["file"]).casefold(), str(r["config"]).casefold(), str(r["path"]).casefold()))
    for idx, row in enumerate(rows, 1):
        row["item"] = idx
    columns = list(wanted)
    if not columns:
        seen_cols = set()
        for row in rows:
            for name in (row.get("properties") or {}):
                cf = str(name).casefold()
                if cf not in seen_cols:
                    columns.append(str(name))
                    seen_cols.add(cf)
    items = []
    for row in rows[:limit]:
        item = dict(row)
        item["properties"] = dict(row.get("properties") or {})
        items.append(item)
    result = {
        "assembly": sw_com.doc_title(doc),
        "mode": mode,
        "groupBy": group_by,
        "itemCount": len(rows),
        "returnedCount": len(items),
        "instanceCount": sum(r["qty"] for r in rows),
        "leftOut": sum(filters.values()),
        "filters": filters,
        "columns": columns,
        "items": items,
        "truncated": len(rows) > len(items),
        "note": "mode=parts 递归展开子装配只计零件，mode=top 只数顶层组件；压缩/包络/从 BOM 排除默认不计"
                "（可用 includeSuppressed/includeEnvelope/includeExcluded 保留）；quantity 是实例数；"
                "自定义属性配置特定值优先于文件全局值；CSV 导出全量行，不受 limit 截断。",
    }
    csv_arg = args.get("csv")
    if csv_arg is not None and str(csv_arg).strip():
        result["csv"] = _bom_write_csv(str(csv_arg), rows, columns, overwrite=overwrite)
    return result
