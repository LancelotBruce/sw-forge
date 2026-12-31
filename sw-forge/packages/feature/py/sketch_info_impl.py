# -*- coding: utf-8 -*-
"""sketch_info 编排实现（从 ops_aux.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        SKETCH_TYPES, _need, _point_mm, _sketch_dimensions_info, _sketch_relations_info,
        _sketch_status_info, _sw, _target_doc, _top_features, sw_com,):
    """sketch_info 主体；依赖由 ops_aux.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    name = str(_need(args, "sketch") or args.get("name")).strip()
    table = _top_features(doc)
    row = next((r for r in table if r["name"] == name), None)
    if row is None:
        row = next((r for r in table if r["name"].lower() == name.lower()), None)
    if row is None and sw_com.find_feature(doc, name) is not None:
        return {"name": name, "note": "找到同名特征但不是顶层条目（可能是被消耗草图的子节点）"}
    if row is None:
        avail = [r["name"] for r in table if r["type"] in SKETCH_TYPES]
        raise sw_com.SwError("NOT_FOUND：找不到草图 %s（顶层草图：%s）"
                             % (name, ", ".join(avail[:40]) or "无"))
    if row["type"] not in SKETCH_TYPES:
        raise sw_com.SwError("BAD_REQUEST：%s 不是草图（类型 %s）" % (row["name"], row["type"]))
    try:
        sketch = sw_com._value(row["feat"], "GetSpecificFeature2")
        segs = list(sw_com._value(sketch, "GetSketchSegments") or [])
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_NULL：读不到草图图元（%s: %s）" % (type(exc).__name__, exc)) from exc

    out_segs = []
    xs, ys = [], []
    total = 0.0
    n_construction = 0
    for seg in segs:
        item = {}
        try:
            s, e = sw_com._seg_endpoints_mm(seg)
            item["from"] = [round(s[0], 3), round(s[1], 3)]
            item["to"] = [round(e[0], 3), round(e[1], 3)]
            xs += [s[0], e[0]]
            ys += [s[1], e[1]]
        except Exception:  # noqa: BLE001
            pass
        try:
            ln = float(sw_com._value(seg, "GetLength")) * 1000.0
            item["lengthMm"] = round(ln, 4)
            total += ln
        except Exception:  # noqa: BLE001
            pass
        try:
            item["construction"] = bool(sw_com._value(seg, "ConstructionGeometry"))
        except Exception:  # noqa: BLE001
            item["construction"] = None
        if item.get("construction"):
            n_construction += 1
        try:
            item["rawType"] = int(sw_com._value(seg, "GetType"))
        except Exception:  # noqa: BLE001
            pass
        radius = None
        try:
            radius = float(sw_com._value(seg, "GetRadius")) * 1000.0
        except Exception:  # noqa: BLE001
            radius = None
        if radius is not None:
            is_circle = None
            try:
                is_circle = bool(sw_com._value(seg, "IsCircle"))
            except Exception:  # noqa: BLE001
                is_circle = None
            # 整圆的起/终点重合、弧不重合：用弧长≈2πR 再兜一层
            ln = item.get("lengthMm")
            if is_circle is None and ln is not None:
                is_circle = abs(ln - 2 * 3.141592653589793 * radius) < 0.05
            item["kind"] = "circle" if is_circle else "arc"
            item["radiusMm"] = round(radius, 4)
            try:
                item["centerMm"] = _point_mm(sw_com._value(seg, "GetCenterPoint2"))
            except Exception:  # noqa: BLE001
                item["centerMm"] = None
            # 圆弧只按端点算 bbox 会缩水（整圆起=终），用 圆心±R 补全
            cm = item.get("centerMm")
            if cm:
                xs += [cm[0] - radius, cm[0] + radius]
                ys += [cm[1] - radius, cm[1] + radius]
        else:
            item["kind"] = "line" if "rawType" in item else "other"
        out_segs.append(item)

    result = {
        "name": row["name"],
        "type": row["type"],
        "segmentCount": len(out_segs),
        "constructionCount": n_construction,
        "lengthMm": round(total, 4),
        "coordNote": "坐标是草图局部 mm（未做 ModelToSketch 反变换）",
        "segments": out_segs,
    }
    # 2026-12-24：约束状态 / 几何关系 / 尺寸清单（只读回读）
    result.update(_sketch_status_info(sketch))
    result.update(_sketch_relations_info(sketch))
    result.update(_sketch_dimensions_info(row["feat"]))
    result["statusNote"] = (
        "constrainedStatus 为当前内存中草图的实时回读，未保存也未重开文档；"
        "如需落盘复核，请先保存并重新打开后再调用 sketch_info。"
    )
    if xs:
        result["bboxMm"] = [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)]
    cl = [s for s in out_segs if s.get("construction")]
    if cl:
        result["centerlines"] = [{"from": s.get("from"), "to": s.get("to")} for s in cl]
    return result
