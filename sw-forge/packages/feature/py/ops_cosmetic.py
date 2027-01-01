# -*- coding: utf-8 -*-
"""装饰螺纹线（CosmeticThread）：给已有的圆孔口/轴边加"牙线"标注，不生成实体牙型。

对应 SW 界面：插入 → 注解 → 装饰螺纹线（异形孔向导里勾「装饰螺纹线」得到的也是它）。
入口 `cosmetic_thread`，走 IFeatureManager::InsertCosmeticThread3（SW2024 实测，2026-12-16）。

────────────────────────────────────────────────────────────
本机实测事实（2026-12-16 滚花螺母 M12 孔）
────────────────────────────────────────────────────────────
1. 先选中一条**圆边**（内孔口/外圆），再调
   `InsertCosmeticThread3(Standard, StandardType, Size, Diameter, EndType, Depth, Note)`。
   Standard 取 swCosmeticStandardType_e（GB=13、ISO=8、ANSI Metric=1 …，见 STANDARD_ENUM）；
   EndType 取 swCosmeticEndConditions_e（Blind=0 / BlindUptoNext=1 / Through=2 / Blind2Dia=3）。
   实测调用：InsertCosmeticThread3(13, "机械螺纹", "M12x1.75", 0.012, 2, 0.0, "M12x1.75")
   → 返回 Feature「装饰螺纹线1」，GetTypeName2 == "CosmeticThread"。
2. **SelectByID2 的 Callout 必须空 VT_DISPATCH**（sw_com.empty_dispatch），
   传 None 直接抛「类型不匹配 -2147352571」，与选什么无关。
3. 它是**注解**不是实体特征：挂在特征树「注解」文件夹下，
   顶层 `doc.FirstFeature → GetNextFeature` 链看不到，要用 `doc.FeatureByName("装饰螺纹线1")`。
4. 参数**回读分两类来源**（2026-12-26 实机补充）：
   - 独立 `InsertCosmeticThread3` 生成的「装饰螺纹线1」：仍以 2026-12-16 实测为准，
     Feature.GetDefinition() 抛「找不到成员」，判成功只能看返回名字 + 类型 +
     截图孔口牙线；
   - 异形孔向导 HoleWzd 内部生成的子特征（`孔螺纹线1/2/3`）：挂在
     GetFirstSubFeature → GetNextSubFeature 兄弟链上，SW2025 SP5.0 实测
     GetDefinition() 可读，ThreadCallout='M8 Tapped Hole'、Diameter=0.0078m；
     工程图同径合并用它区分公称螺纹直径与底孔圆柱面（见 sw_drawing.py
     `_model_cosmetic_threads`）。两类来源不要互相套用结论。
5. 纯注释特征：体积/表面积一点不变（实测 9665.950 / 4398.1 加前加后相同），不是失败。
6. 直径/深度单位：Diameter、Depth 传**米**（0.012 = 12 mm）；端点/盲孔深度 Depth=0 即可。
7. 2026-12-24：点选失败时不再只抛一句 NO_EDGE。自动按两条线索吸附真实孔口圆边：
   (a) 输入点距某条圆边很近（容差 edge_tol_mm，默认 2 mm，兼容倒角/拾取偏差）；
   (b) 给了螺纹规格（size/diameter_mm）或显式圆心 edge_center_mm 时，
       按半径≈螺纹大径/2 + 距圆心最近来选（直接给圆心坐标当圆周点会失败）。
   仍无法唯一确定时，错误里列出当前零件的候选圆边（半径/圆心），便于上层改传圆周点或圆心。
"""
import math
import re

import sw_com
from sw_forge_runtime import _sw, _target_doc, log

MM = 0.001  # 米→毫米换算（SW 内部用米）

# swCosmeticStandardType_e（swconst.tlb 实读）
STANDARD_ENUM = {
    "ansi inch": 0, "ansi_inch": 0, "ansii": 0,
    "ansi metric": 1, "ansi_metric": 1, "ansim": 1,
    "bsi": 2, "dme": 3, "din": 4,
    "hasco metric": 5, "hasco_metric": 5, "helicoil inch": 6, "helicoil_inch": 6,
    "helicoil metric": 7, "helicoil_metric": 7,
    "iso": 8, "jis": 9, "pcs": 10, "progressive": 11, "superior": 12,
    "gb": 13, "ks": 14, "is": 15, "as": 16, "none": -2,
}

# swCosmeticEndConditions_e（swconst.tlb 实读）
END_ENUM = {
    "blind": 0, "盲孔": 0,
    "blind_up_to_next": 1, "uptonext": 1, "到下一面": 1,
    "through": 2, "通孔": 2, "贯穿": 2,
    "blind_2dia": 3, "blind2dia": 3, "2dia": 3,
}


def _parse_standard(v):
    if isinstance(v, bool):
        raise sw_com.SwError("BAD_REQUEST：standard 传字符串（GB/ISO/ANSI Metric…）或枚举整数")
    if isinstance(v, int):
        return v
    key = str(v if v not in (None, "") else "GB").strip().lower()
    if key in STANDARD_ENUM:
        return STANDARD_ENUM[key]
    if key.lstrip("-").isdigit():
        return int(key)
    raise sw_com.SwError(
        "BAD_REQUEST：不认识的螺纹标准 %r，可用：GB / ISO / ANSI Metric / ANSI Inch / "
        "BSI / DIN / JIS / KS / AS / None 或枚举整数" % (v,))


def _parse_end(v):
    if isinstance(v, bool):
        raise sw_com.SwError("BAD_REQUEST：end_type 传 through/blind/blind_up_to_next/blind_2dia 或 0..3")
    if isinstance(v, int):
        return v
    key = str(v if v not in (None, "") else "through").strip().lower()
    if key in END_ENUM:
        return END_ENUM[key]
    if key.isdigit():
        return int(key)
    raise sw_com.SwError(
        "BAD_REQUEST：不认识的终止条件 %r，可用：through / blind / blind_up_to_next / blind_2dia" % (v,))


def _diameter_from_size(size):
    """从 "M12x1.75" / "M12" 里抠出公称直径（mm）；抠不到返回 None。"""
    m = re.match(r"^\s*[Mm]\s*(\d+(?:\.\d+)?)", str(size or ""))
    return float(m.group(1)) if m else None


def _all_circular_edges(doc):
    """枚举所有实体上的圆/圆弧边。

    返回 [(edge, geom)]，geom = {radiusMm, centerMm, closed}。
    半径/圆心复用 sw_com._curve_circle_mm（米→毫米，CircleParams 布局 center3+axis3+r1）；
    closed 表示两端点重合（完整孔口圆），取不到时为 None（不因此过滤）。
    """
    out = []
    try:
        bodies = doc.GetBodies2(-1, True) or []
    except Exception:  # noqa: BLE001
        bodies = []
    if not isinstance(bodies, (list, tuple)):
        bodies = [bodies]
    for body in bodies:
        try:
            edges = body.GetEdges() or []
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(edges, (list, tuple)):
            edges = [edges]
        for edge in edges:
            try:
                geom = sw_com._curve_circle_mm(edge)
            except Exception:  # noqa: BLE001
                geom = None
            if not geom or geom.get("radiusMm") is None:
                continue
            closed = None
            try:
                p1 = edge.GetStartPoint()
                p2 = edge.GetEndPoint()
                if p1 is not None and p2 is not None:
                    closed = (
                        abs(float(p1[0]) - float(p2[0])) < 1e-5
                        and abs(float(p1[1]) - float(p2[1])) < 1e-5
                        and abs(float(p1[2]) - float(p2[2])) < 1e-5
                    )
            except Exception:  # noqa: BLE001
                closed = None
            out.append((edge, {
                "radiusMm": float(geom["radiusMm"]),
                "centerMm": geom.get("centerMm"),
                "closed": closed,
            }))
    return out


def _closest_on_edge_mm(edge, x_mm, y_mm, z_mm, center_mm=None, radius_mm=None):
    """输入点到边的最近距离与最近点（均为 mm）。

    优先 IEdge.GetClosestPointOn（入参/返回都是米）；拿不到距离时用点到圆心的
    径向差近似（只在点与圆近似共面时可靠，仅作兜底）。
    返回 (dist_mm, point_mm)；无法计算时对应位置为 None。
    """
    try:
        q = edge.GetClosestPointOn(x_mm * MM, y_mm * MM, z_mm * MM)
        vals = [float(v) for v in list(q)]
        # 只取前 3 个坐标。实测第 4 个值不是距离（圆心输入时返回约 π=3.14159
        # 的曲线参数），距离一律用输入点与最近点的欧氏距离重算。
        if len(vals) >= 3:
            closest = [vals[0] * 1000.0, vals[1] * 1000.0, vals[2] * 1000.0]
            d = math.sqrt(sum((x_mm - closest[i]) ** 2 for i in range(3)))
            return d, closest
    except Exception:  # noqa: BLE001
        pass
    if center_mm is not None and radius_mm is not None:
        dc = math.sqrt(sum((x_mm - center_mm[i]) ** 2 for i in range(3)))
        return abs(dc - float(radius_mm)), None
    return None, None


def _match_thread_edge(doc, point_mm, diameter_mm, center_mm=None, edge_tol_mm=2.0):
    """点选失败后的圆边吸附。

    判定顺序：
      1. 空间近接：点到某条圆边的最近距离 <= edge_tol_mm（兼容倒角/轻微坐标偏差）。
      2. 规格+圆心：半径≈螺纹大径/2（容差随规格 15%，夹在 1~3 mm，覆盖倒角大端），
         再按输入点/显式圆心到该圆圆心的距离取最近。
    同规格出现两个距离几乎并列的候选时不替用户猜，返回 ambiguous 让上层列候选。

    成功返回 {"edge","geom","distMm","via","pointMm","centerDistMm"}；
    歧义返回 {"ambiguous":True,"candidates":[(edge,geom),...]}；无候选返回 None。
    """
    edges = _all_circular_edges(doc)
    if not edges:
        return None

    x, y, z = point_mm
    rows = []
    for edge, geom in edges:
        dist, closest = _closest_on_edge_mm(
            edge, x, y, z, geom.get("centerMm"), geom["radiusMm"])
        center_dist = None
        ref = center_mm if center_mm is not None else None
        if ref is None and geom.get("centerMm"):
            ref = (x, y, z)  # 没显式圆心时，用输入点到圆心的距离
        if ref is not None and geom.get("centerMm"):
            c = geom["centerMm"]
            center_dist = math.sqrt(sum((ref[i] - c[i]) ** 2 for i in range(3)))
        rows.append({
            "edge": edge, "geom": geom, "dist": dist,
            "closest": closest, "centerDist": center_dist,
        })

    # 1) 空间近接
    near = [r for r in rows if r["dist"] is not None and r["dist"] <= edge_tol_mm]
    if near:
        near.sort(key=lambda r: r["dist"])
        r = near[0]
        return {
            "edge": r["edge"], "geom": r["geom"], "distMm": r["dist"],
            "via": "near_point", "pointMm": r["closest"],
            "centerDistMm": r["centerDist"],
        }

    # 2) 螺纹规格 + 圆心邻近
    if diameter_mm and diameter_mm > 0:
        nominal_r = diameter_mm / 2.0
        radius_tol = max(1.0, min(3.0, 0.15 * nominal_r))
        sized = [r for r in rows
                 if abs(r["geom"]["radiusMm"] - nominal_r) <= radius_tol]
        if sized:
            def key(r):
                if r["centerDist"] is not None:
                    return r["centerDist"]
                return r["dist"] if r["dist"] is not None else 1e18

            sized.sort(key=key)
            if len(sized) >= 2:
                d0, d1 = key(sized[0]), key(sized[1])
                if abs(d1 - d0) < 2.0 and d0 > edge_tol_mm:
                    return {
                        "ambiguous": True,
                        "candidates": [(r["edge"], r["geom"]) for r in sized[:8]],
                    }
            best = sized[0]
            point = best["closest"]
            if point is None and best["geom"].get("centerMm"):
                c = best["geom"]["centerMm"]
                rad = best["geom"]["radiusMm"]
                dx, dy, dz = x - c[0], y - c[1], z - c[2]
                length = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
                point = [
                    c[0] + rad * dx / length,
                    c[1] + rad * dy / length,
                    c[2] + rad * dz / length,
                ]
            return {
                "edge": best["edge"], "geom": best["geom"],
                "distMm": best["dist"], "via": "diameter_center",
                "pointMm": point, "centerDistMm": best["centerDist"],
            }
    return None


def cosmetic_thread(args):
    """给圆边加装饰螺纹线（牙线标注）。

    args:
      edge_point_mm: [x,y,z] 圆边上任一点（模型坐标 mm；给圆周点，别给圆心）。
        若传的是圆心，需同时给 size/diameter_mm 或 edge_center_mm，工具会按规格
        自动吸附到对应孔口圆边。
      edge_center_mm: 可选，孔口圆心 [x,y,z]（mm）。与 size 配合做圆心选边。
      standard:      GB（默认）/ ISO / ANSI Metric / ANSI Inch / BSI / DIN / JIS … 或枚举整数
      standard_type: 标准类型文字，默认 "机械螺纹"
      size:          尺寸标注，默认 "M12x1.75"（同时用来解析直径）
      diameter_mm:   螺纹大径（mm），缺省从 size 解析（M12x1.75 → 12）
      end_type:      through（默认）/ blind / blind_up_to_next / blind_2dia 或 0..3
      depth_mm:      blind 时的深度 mm，默认 0
      note:          标注文本，缺省同 size

    例：`{"op":"cosmetic_thread","edge_point_mm":[6.1,20,0],"size":"M12x1.75"}`
    回包带 name（装饰螺纹线N）、featureType（CosmeticThread）、实际传入的七元组、
    selectedEdge（实际命中的圆边圆心/半径/吸附方式，便于核验）。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)

    pt = args.get("edge_point_mm")
    if not (isinstance(pt, (list, tuple)) and len(pt) == 3):
        raise sw_com.SwError(
            "BAD_REQUEST：给 edge_point_mm:[x,y,z]（mm，圆边上一点或孔口圆心）")
    edge_mm = [float(pt[0]), float(pt[1]), float(pt[2])]
    px, py, pz = (v * MM for v in edge_mm)

    center_mm = args.get("edge_center_mm")
    if center_mm is not None:
        if not (isinstance(center_mm, (list, tuple)) and len(center_mm) == 3):
            raise sw_com.SwError(
                "BAD_REQUEST：edge_center_mm 必须是 [x,y,z]（mm），或直接省略")
        center_mm = [float(v) for v in center_mm]

    size = str(args.get("size") or "M12x1.75").strip()
    standard = _parse_standard(args.get("standard"))
    std_type = str(args.get("standard_type") or "机械螺纹")
    end_type = _parse_end(args.get("end_type"))
    depth_mm = float(args.get("depth_mm", 0.0) or 0.0)
    note = str(args.get("note") or size)

    dia_mm = args.get("diameter_mm")
    if dia_mm in (None, ""):
        dia_mm = _diameter_from_size(size)
    if dia_mm is None or float(dia_mm) <= 0:
        # 圆心吸附依赖直径；没有规格时无法从圆心判断是哪个孔。
        dia_mm = None
    else:
        dia_mm = float(dia_mm)
    dia_m = (dia_mm or 0.0) * MM

    doc.ClearSelection2(True)
    selected = False
    select_error = None
    try:
        selected = bool(doc.Extension.SelectByID2(
            "", "EDGE", px, py, pz, False, 0, sw_com.empty_dispatch(), 0))
    except Exception as exc:  # noqa: BLE001
        select_error = str(exc)[:160]
        log("装饰螺纹首次选边异常：%s" % select_error)

    matched = None
    selected_via = "exact_point"
    if not selected:
        try:
            matched = _match_thread_edge(
                doc, edge_mm, dia_mm, center_mm=center_mm)
        except Exception as exc:  # noqa: BLE001
            log("装饰螺纹圆边兜底匹配异常：%s" % exc)
            matched = None

        if matched and not matched.get("ambiguous") and matched.get("pointMm"):
            pmm = matched["pointMm"]
            try:
                selected = bool(doc.Extension.SelectByID2(
                    "", "EDGE", pmm[0] * MM, pmm[1] * MM, pmm[2] * MM,
                    False, 0, sw_com.empty_dispatch(), 0))
                if selected:
                    selected_via = matched.get("via") or "nearest_edge"
            except Exception as exc:  # noqa: BLE001
                log("装饰螺纹吸附后选边异常：%s" % exc)
                selected = False

    if not selected:
        # 兜底也没选中：把候选圆边枚举出来，让上层/用户能直接改传参。
        candidates = []
        if matched and matched.get("ambiguous"):
            candidates = matched.get("candidates") or []
        else:
            try:
                candidates = _all_circular_edges(doc)[:8]
            except Exception:  # noqa: BLE001
                candidates = []

        lines = []
        for edge, geom in candidates:
            c = geom.get("centerMm")
            cs = "(%g, %g, %g)" % (c[0], c[1], c[2]) if c else "?"
            kind = "完整圆" if geom.get("closed") else "圆弧"
            lines.append("  r=%g mm 圆心=%s（%s）" % (geom["radiusMm"], cs, kind))

        tip = (
            "NO_EDGE：在 (%.2f, %.2f, %.2f) mm 没选中装饰螺纹需要的圆边。"
            "装饰螺纹选孔口/轴端的圆周边，而不是圆心、圆柱面中部或草图线段。"
            % tuple(edge_mm)
        )
        if dia_mm is None and center_mm is None:
            tip += (
                "若传的是圆心坐标，请同时给 size（如 \"M12x1.75\"）或 diameter_mm，"
                "或改传圆周上一点 / edge_center_mm。"
            )
        else:
            tip += (
                "也可直接给圆周点（如孔口 r=6.1、圆心 y=20 → [6.1,20,0]），"
                "或用 edge_center_mm 明确孔心。"
            )
        if select_error:
            tip += " COM 选边报错：%s。" % select_error
        if lines:
            tip += "当前零件前 %d 条圆边：\n" % len(lines) + "\n".join(lines)
        else:
            tip += "当前实体没枚举到圆边（可能没有孔/轴、文档是工程图/草图，或实体被压缩）。"
        raise sw_com.SwError(tip)

    probe = matched
    if probe is None or probe.get("ambiguous"):
        try:
            probe = _match_thread_edge(doc, edge_mm, dia_mm, center_mm=center_mm)
        except Exception as exc:  # noqa: BLE001
            log("装饰螺纹失败前圆边探查异常：%s" % exc)
            probe = None

    def _circle_rows(rows, limit=5):
        out = []
        for edge, geom in (rows or [])[:limit]:
            c = geom.get("centerMm")
            out.append({
                "centerMm": [round(float(v), 3) for v in c] if c else None,
                "radiusMm": (round(float(geom["radiusMm"]), 4)
                             if geom.get("radiusMm") is not None else None),
                "closed": geom.get("closed"),
            })
        return out

    def _failure_message(reason, extra=None):
        bits = [
            "标准=%s(%s) 类型=%r 尺寸=%r 公称直径=%s 终止=%s 深度=%smm 选边方式=%s"
            % (args.get("standard") if args.get("standard") not in (None, "") else "GB(默认)",
               int(standard), std_type, size,
               ("Ø%g mm" % dia_mm) if dia_mm is not None else "未知",
               int(end_type), depth_mm, selected_via)
        ]
        probe_geom = (probe or {}).get("geom") if isinstance(probe, dict) else None
        if probe_geom:
            rows = _circle_rows([(None, probe_geom)], 1)
            row = rows[0]
            bits.append("选中点最近圆边 r=%s mm 圆心=%s closed=%s"
                        % (row.get("radiusMm"), row.get("centerMm"), row.get("closed")))
            if probe_geom.get("closed") is False:
                bits.append("该圆边不是完整整圆（常见于孔口被相交孔/槽/相贯线打断），"
                            "装饰螺纹要求完整圆周孔口边；请先修掉相交特征或改选其他孔口圆边")
        elif isinstance(probe, dict) and probe.get("ambiguous"):
            bits.append("附近有多条同规格候选圆边，未替用户猜边")
        try:
            near = _all_circular_edges(doc)
            if near:
                # 只列与输入点/圆心较近的候选，避免把整件圆边全倒出来
                def _dist(item):
                    _e, g = item
                    c = g.get("centerMm")
                    if c and center_mm:
                        return sum((float(c[i]) - float(center_mm[i])) ** 2 for i in range(3)) ** 0.5
                    if c:
                        return sum((float(c[i]) - edge_mm[i]) ** 2 for i in range(3)) ** 0.5
                    return 1e9
                cands = sorted(near, key=_dist)[:5]
                bits.append("最近候选圆边：" + "；".join(
                    "r=%s 圆心=%s closed=%s" % (
                        r.get("radiusMm"), r.get("centerMm"), r.get("closed"))
                    for r in _circle_rows(cands, 5)))
        except Exception:  # noqa: BLE001
            pass
        if extra:
            bits.append(extra)
        return "COSMETIC_THREAD_FAILED：" + reason + "；" + "；".join(bits)

    def _failure_data(reason):
        geom = (probe or {}).get("geom") if isinstance(probe, dict) else None
        data = {
            "reason": reason,
            "standard": int(standard),
            "standardType": std_type,
            "size": size,
            "diameterMm": round(dia_mm, 3) if dia_mm is not None else None,
            "endType": int(end_type),
            "depthMm": depth_mm,
            "selectedVia": selected_via,
            "selectedEdgeProbe": ({
                "centerMm": geom.get("centerMm"),
                "radiusMm": geom.get("radiusMm"),
                "closed": geom.get("closed"),
                "via": probe.get("via"),
            } if geom else None),
            "suggestedActions": [
                "确认选中边是完整整圆孔口；若孔口被相交孔/槽打断，先修掉相交特征或换孔位",
                "确认尺寸字符串与公称直径一致（如 size=\"M10x1.5\"、diameter_mm=10）",
            ],
        }
        return data

    feat = None
    try:
        feat = doc.FeatureManager.InsertCosmeticThread3(
            int(standard), std_type, size, dia_m, int(end_type), depth_mm * MM, note)
    except Exception as exc:  # noqa: BLE001
        err = sw_com.SwError(_failure_message(
            "InsertCosmeticThread3 抛错（%s）" % str(exc)[:160],
            "检查标准枚举/尺寸字符串/直径是否合法"))
        err.data = _failure_data("exception")
        raise err from exc
    if feat is None:
        err = sw_com.SwError(_failure_message("InsertCosmeticThread3 返回空"))
        err.data = _failure_data("api_returned_null")
        raise err

    name = ""
    kind = ""
    try:
        name = str(sw_com._value(feat, "Name") or "")
    except Exception as exc:  # noqa: BLE001
        log("装饰螺纹线读名字失败：%s" % exc)
    try:
        kind = str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception as exc:  # noqa: BLE001
        log("装饰螺纹线读类型失败：%s" % exc)

    selected_edge = {"via": selected_via}
    src = probe if isinstance(probe, dict) and not probe.get("ambiguous") else matched
    if src and not src.get("ambiguous"):
        g = src.get("geom") or {}
        selected_edge.update({
            "centerMm": g.get("centerMm"),
            "radiusMm": round(g["radiusMm"], 4) if g.get("radiusMm") is not None else None,
            "closed": g.get("closed"),
            "distanceMm": (round(src["distMm"], 4)
                           if src.get("distMm") is not None else None),
            "pointMm": ([round(v, 4) for v in src["pointMm"]]
                        if src.get("pointMm") else None),
        })

    return {
        "ok": True,
        "name": name,
        "featureType": kind,
        "standard": int(standard),
        "standardType": std_type,
        "size": size,
        "diameterMm": round(dia_mm, 3) if dia_mm is not None else None,
        "endType": int(end_type),
        "depthMm": depth_mm,
        "note": note,
        "edgePointMm": edge_mm,
        "edgeCenterMm": center_mm,
        "selectedEdge": selected_edge,
        "message": "已加装饰螺纹线 %s（%s %s，大径 Ø%g mm）；注解特征，体积/表面积不变；"
                   "在特征树「注解」文件夹下（顶层 Feature 链看不到，用 FeatureByName 找）"
                   % (name, std_type, size, dia_mm or 0.0),
    }
    # 2027-01-01 已进行优化 fp=c1ca1547


OPS = {
    "cosmetic_thread": cosmetic_thread,
}
