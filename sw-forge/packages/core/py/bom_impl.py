# -*- coding: utf-8 -*-
"""bom 编排实现（从 ops_assembly.py 拆出，保持入口与行为不变）。"""


def _property_names(raw_props, sw_com):
    """解析 properties 参数并按忽略大小写去重。"""
    if raw_props is None:
        return []
    if isinstance(raw_props, str):
        wanted = [p.strip() for p in raw_props.split(",") if p.strip()]
    elif isinstance(raw_props, (list, tuple)):
        wanted = [str(p).strip() for p in raw_props if str(p).strip()]
    else:
        raise sw_com.SwError("BAD_REQUEST：properties 必须是属性名数组或逗号分隔字符串")
    dedup, seen = [], set()
    for name in wanted:
        cf = name.casefold()
        if cf not in seen:
            dedup.append(name)
            seen.add(cf)
    return dedup


def _bom_options(args, sw_com):
    """读取并校验 BOM 模式、分组、数量和过滤选项。"""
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
    return {
        "mode": mode,
        "group_by": group_by,
        "limit": limit,
        "wanted": _property_names(args.get("properties"), sw_com),
        "include_excluded": bool(args.get("includeExcluded", args.get("include_excluded", False))),
        "include_suppressed": bool(args.get("includeSuppressed", args.get("include_suppressed", False))),
        "include_envelope": bool(args.get("includeEnvelope", args.get("include_envelope", False))),
        "overwrite": bool(args.get("overwrite", False)),
    }


class _BomCollector:
    """按 BOM 选项遍历装配树，合并同文件/配置组件并缓存属性读取。"""

    def __init__(self, opts, *, _bom_children, _bom_flag, _bom_properties,
                 _bom_suppressed, _comp_info, os):
        self.mode = opts["mode"]
        self.group_by = opts["group_by"]
        self.wanted = opts["wanted"]
        self.include_excluded = opts["include_excluded"]
        self.include_suppressed = opts["include_suppressed"]
        self.include_envelope = opts["include_envelope"]
        self._bom_children = _bom_children
        self._bom_flag = _bom_flag
        self._bom_properties = _bom_properties
        self._bom_suppressed = _bom_suppressed
        self._comp_info = _comp_info
        self._os = os
        self.filters = {"suppressed": 0, "envelope": 0, "excluded": 0}
        self.index = {}
        self.rows = []
        self.prop_cache = {}

    def _add_component(self, comp):
        info = self._comp_info(comp)
        base = (info["path"] or info["name"]).casefold()
        key = (base, info["config"].casefold() if self.group_by == "config" else "")
        if key not in self.index:
            row = {
                "path": info["path"],
                "file": self._os.path.basename(info["path"]) if info["path"] else info["name"],
                "config": info["config"],
                "qty": 0,
                "fixed": 0,
                "properties": {},
            }
            self.index[key] = row
            self.rows.append(row)
        row = self.index[key]
        row["qty"] += 1
        if info.get("fixed"):
            row["fixed"] += 1
        cache_key = (base, info["config"].casefold())
        if cache_key not in self.prop_cache:
            self.prop_cache[cache_key] = self._bom_properties(comp, info["config"], self.wanted)
        props, note = self.prop_cache[cache_key]
        for prop_name, prop_value in props.items():
            row["properties"].setdefault(prop_name, prop_value)
        if note and not row.get("propertiesNote"):
            row["propertiesNote"] = note

    def walk(self, comp, depth=0):
        if depth > 32:
            return
        if not self.include_suppressed and self._bom_suppressed(comp):
            self.filters["suppressed"] += 1
            return
        if not self.include_excluded and self._bom_flag(comp, "ExcludeFromBOM"):
            self.filters["excluded"] += 1
            return
        if not self.include_envelope and self._bom_flag(comp, "IsEnvelope"):
            self.filters["envelope"] += 1
            return
        info = self._comp_info(comp)
        path_lower = str(info.get("path") or "").lower()
        if self.mode == "parts" and not path_lower.endswith(".sldprt"):
            for child in self._bom_children(comp):
                self.walk(child, depth + 1)
            return
        self._add_component(comp)


def _bom_columns(wanted, rows):
    """未显式指定属性列时，按行里首次出现的属性名忽略大小写汇总列。"""
    columns = list(wanted)
    if columns:
        return columns
    seen = set()
    for row in rows:
        for name in (row.get("properties") or {}):
            cf = str(name).casefold()
            if cf not in seen:
                columns.append(str(name))
                seen.add(cf)
    return columns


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
    opts = _bom_options(args, sw_com)

    collector = _BomCollector(
        opts,
        _bom_children=_bom_children,
        _bom_flag=_bom_flag,
        _bom_properties=_bom_properties,
        _bom_suppressed=_bom_suppressed,
        _comp_info=_comp_info,
        os=os,
    )
    for comp in _components(doc, top_only=True):
        collector.walk(comp, 0)

    rows = collector.rows
    rows.sort(key=lambda r: (str(r["file"]).casefold(), str(r["config"]).casefold(), str(r["path"]).casefold()))
    for idx, row in enumerate(rows, 1):
        row["item"] = idx
    columns = _bom_columns(opts["wanted"], rows)
    items = []
    for row in rows[:opts["limit"]]:
        item = dict(row)
        item["properties"] = dict(row.get("properties") or {})
        items.append(item)
    result = {
        "assembly": sw_com.doc_title(doc),
        "mode": opts["mode"],
        "groupBy": opts["group_by"],
        "itemCount": len(rows),
        "returnedCount": len(items),
        "instanceCount": sum(r["qty"] for r in rows),
        "leftOut": sum(collector.filters.values()),
        "filters": collector.filters,
        "columns": columns,
        "items": items,
        "truncated": len(rows) > len(items),
        "note": "mode=parts 递归展开子装配只计零件，mode=top 只数顶层组件；压缩/包络/从 BOM 排除默认不计"
                "（可用 includeSuppressed/includeEnvelope/includeExcluded 保留）；quantity 是实例数；"
                "自定义属性配置特定值优先于文件全局值；CSV 导出全量行，不受 limit 截断。",
    }
    csv_arg = args.get("csv")
    if csv_arg is not None and str(csv_arg).strip():
        result["csv"] = _bom_write_csv(str(csv_arg), rows, columns, overwrite=opts["overwrite"])
    return result
