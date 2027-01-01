# -*- coding: utf-8 -*-
"""布尔运算：合并 / 差 / 交（Combine）。D4

对应 SolidWorks「插入 → 特征 → 组合」：
  IFeatureManager.InsertCombineFeature(OperationType, MainBody, ToolVar) -> IFeature

**两套枚举别混**（2026-12-21 实机查证）：
  1. InsertCombineFeature 的 OperationType 吃的是 swBodyOperationType_e（不是下面那套 0/1/2！）：
       swBodyOperationType_e.SWBODYADD       = 15903  合并（MainBody 传 Nothing，所有实体都放 ToolVar）
       swBodyOperationType_e.SWBODYCUT       = 15902  差    （MainBody 传被减实体，ToolVar 传工具体）
       swBodyOperationType_e.SWBODYINTERSECT = 15901  交    （MainBody 传 Nothing，所有实体都放 ToolVar）
  2. ICombineBodiesFeatureData.OperationType（GetDefinition 后回读用）才是
     swCombineBodiesOperationType_e：Add=0 / Subtract=1 / Common=2。

本 op 只作用于零件文档里的实体（GetBodies2(swSolidBody, True)）：
  args:
    doc        必填，文档标题或全路径（写 op 守卫在 run_op 统一校验）
    operation  必填：add / subtract / common（也认 合并/差/交 等中文别名）
    main       主实体选择器（默认取体积最大的实体）：实体名 或 1 起始序号
    tools      工具体选择器列表（默认取除主实体外的全部实体）：元素同 main
    name       可选：给生成的组合特征改名

回包带前后实体数、前后文档体积、主/工具体描述，以及 data.geom 断言块。
"""

import math

import sw_com
from sw_forge_runtime import _sw, _target_doc, log


OP_TYPES = {
    "add": 0, "combine": 0, "join": 0, "merge": 0, "union": 0,
    "合并": 0, "添加": 0, "相加": 0, "加": 0,
    "swcombinebodiesoperationadd": 0, "0": 0,
    "subtract": 1, "sub": 1, "cut": 1, "difference": 1,
    "差": 1, "差集": 1, "减": 1, "减去": 1, "切除": 1,
    "swcombinebodiesoperationsubtract": 1, "1": 1,
    "common": 2, "intersect": 2, "intersection": 2, "and": 2,
    "交": 2, "交集": 2, "相交": 2,
    "swcombinebodiesoperationcommon": 2, "2": 2,
}
OP_LABELS = {0: "合并（Add）", 1: "差（Subtract）", 2: "交（Common）"}
OP_KEYS = {0: "add", 1: "subtract", 2: "common"}
# IFeatureManager.InsertCombineFeature 吃的是 swBodyOperationType_e，见文件头
BODY_OP_TYPES = {0: 15903, 1: 15902, 2: 15901}


def _op_type(args):
    raw = None
    for key in ("operation", "op_type", "combine_type", "mode"):
        if args.get(key) is not None:
            raw = args.get(key)
            break
    if raw is None:
        raise sw_com.SwError(
            "BAD_REQUEST：combine 必须给 operation（add 合并 / subtract 差 / common 交）")
    key = str(raw).strip().lower().replace(" ", "").replace("-", "")
    if key not in OP_TYPES:
        raise sw_com.SwError(
            "BAD_REQUEST：operation=%r 不识别（可用：add / subtract / common，或 合并/差/交）"
            % (raw,))
    return OP_TYPES[key]


def _body_volume_mm3(body):
    """IBody2.GetMassProperties(1.0) 的体检值（体积，mm^3）；读不到回 None。

    实机校验：2026-12-21 用 40×40×20 方块（32000 mm^3）对照确认取的是体积/质量
    同量纲项（密度传 1.0）；若读数明显大于包围盒体积（>1.05 倍）则视为不可信，
    只用包围盒体积做默认挑选依据。
    """
    try:
        raw = sw_com._value(body, "GetMassProperties", 1.0)
        vals = [float(x) for x in raw]
        if len(vals) >= 4:
            v = vals[3] * 1e9
            if v >= 0:
                return round(v, 3)
    except Exception:  # noqa: BLE001
        pass
    return None


def _body_info(index, body):
    name = ""
    try:
        name = str(sw_com._value(body, "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    visible = None
    try:
        visible = bool(sw_com._value(body, "Visible"))
    except Exception:  # noqa: BLE001
        visible = None
    bbox_mm = None
    bbox_vol = None
    center_mm = None
    try:
        bb = list(sw_com._value(body, "GetBodyBox") or [])
        if len(bb) >= 6:
            lo = [float(x) / sw_com.MM for x in bb[:3]]
            hi = [float(x) / sw_com.MM for x in bb[3:6]]
            bbox_mm = {
                "min": [round(v, 3) for v in lo],
                "max": [round(v, 3) for v in hi],
                "size": [round(hi[i] - lo[i], 3) for i in range(3)],
            }
            bbox_vol = 1.0
            for i in range(3):
                bbox_vol *= max(0.0, hi[i] - lo[i])
            bbox_vol = round(bbox_vol, 3)
            center_mm = [round((lo[i] + hi[i]) / 2.0, 3) for i in range(3)]
    except Exception:  # noqa: BLE001
        pass
    vol = _body_volume_mm3(body)
    if vol is not None and bbox_vol is not None and bbox_vol > 0 and vol > bbox_vol * 1.05:
        vol = None
    return {
        "index": index,
        "name": name,
        "volumeMm3": vol,
        "bboxVolumeMm3": bbox_vol,
        "bboxMm": bbox_mm,
        "bboxCenterMm": center_mm,
        "visible": visible,
        "_body": body,
    }


_MODELER_TYPELIB_GUID = "{83A33D31-27C5-11CE-BFD4-00400513BB57}"


def _body_brief(b):
    return {k: v for k, v in b.items() if k != "_body"}


def _body_volume_mm3_raw(body):
    vals = [float(x) for x in (sw_com._value(body, "GetMassProperties", 1.0) or [])]
    if len(vals) >= 4:
        return vals[3] * 1e9
    return 0.0


def _bbox_pair_relation(a, b):
    """两实体包围盒关系：分离时返回空隙；无 bbox 返回 None。"""
    am = a.get("bboxMm") or {}
    bm = b.get("bboxMm") or {}
    if not am.get("min") or not am.get("max") or not bm.get("min") or not bm.get("max"):
        return None
    gaps = []
    for i in range(3):
        gaps.append(max(
            0.0,
            float(am["min"][i]) - float(bm["max"][i]),
            float(bm["min"][i]) - float(am["max"][i]),
        ))
    gap = math.sqrt(sum(g * g for g in gaps))
    return {"bboxOverlaps": gap <= 1e-6, "bboxGapMm": round(gap, 3)}


def _typed_modeler(sw):
    """取得可调用 CheckInterference 的 early-bound IModeler。

    pywin32 直接 CDispatch 调 CheckInterference 会因 byref 输出参数报
    “非选择性的参数”；用生成的类型库包装可正常拿到
    (interferes, faces1, faces2, intersectedBodies)。失败则返回 (None, 原因)。
    """
    try:
        mod = sw_com.com_ensure_typelib_module(_MODELER_TYPELIB_GUID, 0, 32, 0)
        if mod is None or not hasattr(mod, "IModeler"):
            return None, "generated typelib has no IModeler"
        raw = sw_com._value(sw, "GetModeler")
        if raw is None:
            return None, "GetModeler returned None"
        ole = getattr(raw, "_oleobj_", None)
        if ole is None:
            return None, "GetModeler result has no _oleobj_"
        return mod.IModeler(ole), None
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)


def _make_pair_checker(sw):
    """返回 pair_checker(a, b)：先 bbox 快速排除，再 IModeler.CheckInterference。

    只用正体积重叠（CoincidentInterference=False）：仅点/边/面相切不算相交。
    返回 available=False 表示本次无法判定，调用方应降级放行而不是误拦截。
    """
    modeler, modeler_err = _typed_modeler(sw)

    def check(a, b):
        rel = _bbox_pair_relation(a, b)
        if rel is not None and not rel["bboxOverlaps"]:
            return {
                "available": True,
                "interferes": False,
                "method": "bbox_separated",
                "bboxGapMm": rel["bboxGapMm"],
            }
        if modeler is None:
            return {
                "available": False,
                "error": modeler_err or "IModeler unavailable",
                "bboxGapMm": rel.get("bboxGapMm") if rel else None,
            }
        try:
            res = modeler.CheckInterference(a["_body"], b["_body"], False)
            if not isinstance(res, (tuple, list)) or len(res) < 4:
                return {"available": False, "error": "unexpected CheckInterference result: %r" % (res,)}
            flag = bool(res[0])
            bodies = list(res[3] or [])
            vols = []
            for ib in bodies:
                try:
                    v = _body_volume_mm3_raw(ib)
                    if v > 0:
                        vols.append(v)
                except Exception:  # noqa: BLE001
                    pass
            positive = bool(flag)
            if flag and bodies and vols:
                positive = any(v > 1e-6 for v in vols)
            return {
                "available": True,
                "interferes": positive,
                "method": "IModeler.CheckInterference",
                "coincidentInterference": False,
                "intersectionBodyCount": len(bodies),
                "intersectionVolumeMm3": round(sum(vols), 6) if vols else None,
                "bboxGapMm": rel.get("bboxGapMm") if rel else None,
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": "%s: %s" % (type(exc).__name__, exc)}

    return check


def _evaluate_connectivity(payload, operation, main, tools, pair_checker):
    """纯逻辑：根据两两正体积重叠判定 combine 是否有连通/相交前提。

    operation: 0 add / 1 subtract / 2 common。
    - add：参与实体按“正体积重叠”连边，必须只有一个连通分量；
    - subtract/common：每个工具体都必须与主实体正体积重叠。
    返回可 JSON 序列化报告，不修改文档。
    """
    n = len(payload)
    idx_of = {id(x): i for i, x in enumerate(payload)}
    main_i = idx_of[id(main)]

    def comps(union_parent):
        def find(i):
            while union_parent[i] != i:
                union_parent[i] = union_parent[union_parent[i]]
                i = union_parent[i]
            return i
        groups = {}
        for i in range(n):
            groups.setdefault(find(i), []).append(payload[i])
        return list(groups.values())

    positive = []
    unknown = []
    contact_only = []
    checked = 0
    bbox_rejected = 0
    if operation == 0:
        parent = list(range(n))
        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        for i in range(n):
            for j in range(i + 1, n):
                checked += 1
                r = pair_checker(payload[i], payload[j])
                if not r.get("available", True):
                    unknown.append({
                        "a": payload[i]["index"], "b": payload[j]["index"],
                        "error": r.get("error"),
                    })
                    continue
                if r.get("method") == "bbox_separated":
                    bbox_rejected += 1
                    continue
                if r.get("interferes"):
                    positive.append({
                        "a": payload[i]["index"], "b": payload[j]["index"],
                        "method": r.get("method"),
                        "intersectionVolumeMm3": r.get("intersectionVolumeMm3"),
                    })
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[rj] = ri
                else:
                    rel = _bbox_pair_relation(payload[i], payload[j])
                    gap = rel.get("bboxGapMm") if rel else None
                    if gap is not None and gap <= 1e-3:
                        contact_only.append({
                            "a": payload[i]["index"], "aName": payload[i].get("name"),
                            "b": payload[j]["index"], "bName": payload[j].get("name"),
                            "bboxGapMm": gap,
                            "method": r.get("method"),
                            "relation": "bbox_touching_or_overlapping_without_positive_volume",
                        })
        report = {
            "code": "CONNECTIVITY_PRECHECK",
            "operation": OP_KEYS.get(operation, str(operation)),
            "method": "IModeler.CheckInterference(CoincidentInterference=false)+bbox",
            "payloadCount": n,
            "pairsChecked": checked,
            "bboxRejectedPairs": bbox_rejected,
            "positiveOverlapPairs": positive,
            "zeroThicknessContactPairs": contact_only,
            "unknownPairs": unknown,
            "performed": len(unknown) == 0,
        }
        if unknown:
            report["ok"] = None
            report["warning"] = "部分实体对无法判定正体积重叠，已降级放行预检"
            return report
        groups = comps(parent)
        # 稳定顺序：组按最小实体序号，组内也按序号
        groups = [sorted(g, key=lambda x: x["index"]) for g in groups]
        groups.sort(key=lambda g: g[0]["index"])
        report["componentCount"] = len(groups)
        if len(groups) > 1:
            report["ok"] = False
            report["reason"] = "BODIES_NOT_INTERSECTING"
            report["components"] = [[_body_brief(x) for x in g] for g in groups]
            # 给出跨分量的最小 bbox 间隙，便于定位哪两块没搭上
            best = None
            for i in range(n):
                for j in range(i + 1, n):
                    if find(i) == find(j):
                        continue
                    rel = _bbox_pair_relation(payload[i], payload[j])
                    if not rel:
                        continue
                    cand = (rel["bboxGapMm"], payload[i]["index"], payload[j]["index"])
                    if best is None or cand < best:
                        best = cand
            if best is not None:
                report["minCrossComponentBboxGapMm"] = best[0]
                report["closestCrossPair"] = {"a": best[1], "b": best[2], "bboxGapMm": best[0]}
            return report
        report["ok"] = True
        return report

    # subtract / common：主实体 ↔ 每个工具体
    missing = []
    for t in tools:
        checked += 1
        r = pair_checker(main, t)
        if not r.get("available", True):
            unknown.append({"main": main["index"], "tool": t["index"], "error": r.get("error")})
            continue
        if r.get("method") == "bbox_separated":
            # bbox 分离也作为明确“无正体积重叠”的缺失证据
            pass
        if r.get("interferes"):
            positive.append({
                "a": main["index"], "b": t["index"],
                "method": r.get("method"),
                "intersectionVolumeMm3": r.get("intersectionVolumeMm3"),
            })
        else:
            gap = r.get("bboxGapMm")
            contact = gap is not None and float(gap) <= 1e-3
            missing.append({
                "main": main["index"], "tool": t["index"], "toolIndex": t["index"],
                "toolName": t.get("name"),
                "method": r.get("method"),
                "bboxGapMm": gap,
                "contactOnly": bool(contact),
                "toolBody": _body_brief(t),
            })
            if contact:
                contact_only.append({
                    "a": main["index"], "aName": main.get("name"),
                    "b": t["index"], "bName": t.get("name"),
                    "bboxGapMm": gap,
                    "method": r.get("method"),
                    "relation": "bbox_touching_or_overlapping_without_positive_volume",
                })
    report = {
        "code": "CONNECTIVITY_PRECHECK",
        "operation": OP_KEYS.get(operation, str(operation)),
        "method": "IModeler.CheckInterference(CoincidentInterference=false)+bbox",
        "payloadCount": n,
        "pairsChecked": checked,
        "bboxRejectedPairs": sum(1 for m in missing if m.get("method") == "bbox_separated"),
        "positiveOverlapPairs": positive,
        "missingOverlaps": missing,
        "zeroThicknessContactPairs": contact_only,
        "performed": len(unknown) == 0 or bool(missing),
    }
    if missing:
        report["ok"] = False
        report["reason"] = "BODIES_NOT_INTERSECTING"
        return report
    if unknown:
        report["ok"] = None
        report["performed"] = False
        report["warning"] = "部分实体对无法判定正体积重叠，已降级放行预检"
        return report
    report["ok"] = True
    return report


def _connectivity_error(operation, report):
    label = OP_LABELS.get(operation, str(operation))
    if operation == 0:
        lines = ["BODIES_NOT_INTERSECTING：combine %s 的 %d 个参与实体没有连成一个实体（检测到 %d 个连通分量，需要正体积重叠）。"
                 % (label, report.get("payloadCount", 0), report.get("componentCount", 0))]
        for gi, group in enumerate(report.get("components") or [], 1):
            lines.append("分量%d：%s" % (
                gi,
                "、".join("#%s %s" % (b.get("index"), b.get("name") or "?") for b in group),
            ))
        cp = report.get("closestCrossPair")
        if cp:
            lines.append("最近跨分量包围盒间隙：%s mm（#%s ↔ #%s）" % (
                cp.get("bboxGapMm"), cp.get("a"), cp.get("b")))
        contacts = report.get("zeroThicknessContactPairs") or []
        if contacts:
            lines.append(
                "检测到 %d 对零厚度贴合/仅共面接触（bbox 间隙≈0，但无正体积重叠），"
                "例如 #%s ↔ #%s；combine add 不会把仅贴合的实体合并。"
                "请让工具体实际伸入主实体形成正体积交叠（加长/偏移/改轮廓），"
                "或在同一拉伸特征内合并建立；本工具不会自动放宽容差。"
                % (len(contacts), contacts[0].get("a"), contacts[0].get("b")))
        lines.append("排查方向：角梁是否真正搭到 V 腹板/眼环、拉伸长度/方向是否漏接；未调用 InsertCombineFeature，模型未改动。")
        msg = " ".join(lines)
    else:
        miss = report.get("missingOverlaps") or []
        desc = []
        for m in miss[:8]:
            gap = m.get("bboxGapMm")
            desc.append("#%s %s（bbox间隙 %s mm，%s%s）" % (
                m.get("tool"), m.get("toolName") or "?", gap if gap is not None else "未知",
                m.get("method"), "，零厚度贴合/仅接触" if m.get("contactOnly") else ""))
        lines = [
            "BODIES_NOT_INTERSECTING：combine %s 有 %d 个工具体与主实体 #%s 没有正体积重叠：%s。"
            % (label, len(miss), (miss[0].get("main") if miss else "?"), "；".join(desc)),
            "未调用 InsertCombineFeature，模型未改动；请检查工具体位置/拉伸方向是否真正穿过主实体。",
        ]
        contacts = report.get("zeroThicknessContactPairs") or []
        if contacts:
            lines.append(
                "其中 %d 对为零厚度贴合/仅共面接触（bbox 间隙≈0 但无正体积重叠）；"
                "请让工具体伸入主实体形成正体积交叠（加长/偏移/改轮廓）或在同一特征内建体，"
                "combine 不会把仅贴合实体自动合并。" % len(contacts))
        msg = " ".join(lines)
    err = sw_com.SwError(msg)
    err.data = {
        "code": "BODIES_NOT_INTERSECTING",
        "precheck": True,
        "operation": OP_KEYS.get(operation, str(operation)),
        "connectivity": report,
    }
    return err


def _solid_bodies(doc):
    bodies = []
    errors = []
    for label, call in (
        ("doc.GetBodies2", lambda: sw_com._value(doc, "GetBodies2", 0, True)),
        ("doc.GetBodies2(all)", lambda: sw_com._value(doc, "GetBodies2", 0, False)),
        ("ext.GetBodies2", lambda: sw_com._value(doc.Extension, "GetBodies2", 0, True)),
    ):
        try:
            raw = call()
            bodies = list(raw or [])
            if bodies:
                break
        except Exception as exc:  # noqa: BLE001
            errors.append("%s:%s" % (label, exc))
    if not bodies:
        raise sw_com.SwError(
            "NO_SOLID_BODY：文档里没有可用的实体（GetBodies2 返回空；%s）"
            % ("; ".join(errors) or "可能当前不是零件或只有曲面/草图"))
    out = []
    for i, b in enumerate(bodies, 1):
        if b is None:
            continue
        out.append(_body_info(i, b))
    if not out:
        raise sw_com.SwError("NO_SOLID_BODY：实体列表为空")
    return out


def _selector_key(sel):
    if isinstance(sel, bool):
        raise sw_com.SwError("BAD_REQUEST：实体选择器不能是布尔值")
    if isinstance(sel, int):
        return ("index", sel)
    if isinstance(sel, str):
        s = sel.strip()
        if not s:
            raise sw_com.SwError("BAD_REQUEST：实体选择器不能是空字符串")
        if s.startswith("#") and s[1:].isdigit():
            return ("index", int(s[1:]))
        if s.isdigit():
            # 纯数字按名字优先；找不到再按序号兜底（在 resolve 里处理）
            return ("auto_digit", int(s), s)
        return ("name", s)
    if isinstance(sel, dict):
        if sel.get("index") is not None:
            try:
                return ("index", int(sel["index"]))
            except Exception:  # noqa: BLE001
                pass
        if sel.get("name") is not None:
            return _selector_key(str(sel["name"]))
        if sel.get("body") is not None:
            return _selector_key(sel["body"])
    raise sw_com.SwError(
        "BAD_REQUEST：实体选择器必须是实体名或 1 起始序号（收到 %r）" % (sel,))


def _resolve_body(infos, sel):
    key = _selector_key(sel)
    if key[0] == "index":
        idx = key[1]
        for info in infos:
            if info["index"] == idx:
                return info
        raise sw_com.SwError(
            "BODY_NOT_FOUND：实体序号 %s 不存在（现有：%s）"
            % (idx, _describe_bodies(infos)))
    if key[0] == "name":
        name = key[1]
        exact = [x for x in infos if x["name"] == name]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise sw_com.SwError(
                "BODY_AMBIGUOUS：实体名 %r 有 %d 个同名实体，请改用序号（现有：%s）"
                % (name, len(exact), _describe_bodies(infos)))
        ci = [x for x in infos if x["name"].lower() == name.lower()]
        if len(ci) == 1:
            return ci[0]
        if len(ci) > 1:
            raise sw_com.SwError(
                "BODY_AMBIGUOUS：实体名 %r 大小写不敏感匹配到多个，请改用序号（现有：%s）"
                % (name, _describe_bodies(infos)))
        raise sw_com.SwError(
            "BODY_NOT_FOUND：找不到实体 %r（现有：%s）"
            % (name, _describe_bodies(infos)))
    if key[0] == "auto_digit":
        idx, name = key[1], key[2]
        for info in infos:
            if info["name"] == name:
                return info
        for info in infos:
            if info["index"] == idx:
                return info
    raise sw_com.SwError("BODY_NOT_FOUND：实体选择器 %r 无法解析" % (sel,))


def _describe_bodies(infos):
    parts = []
    for x in infos:
        vol = x.get("volumeMm3")
        if vol is None:
            vol = x.get("bboxVolumeMm3")
        vol_s = "?" if vol is None else ("%.1f mm³" % vol)
        parts.append("#%d %s(%s)" % (x["index"], x["name"] or "?", vol_s))
    return "；".join(parts)


def _last_feature(doc):
    try:
        ext = sw_com._value(doc, "Extension")
        feat = sw_com._value(ext, "GetLastFeatureAdded")
    except Exception:  # noqa: BLE001
        return "", "", None
    if feat is None:
        return "", "", None
    try:
        name = str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        name = ""
    try:
        kind = str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        kind = ""
    return name, kind, feat


def _feature_count(doc):
    try:
        return int(sw_com._value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        return None


def _doc_volume(doc):
    try:
        return round(float(sw_com.mass_properties(doc).get("volume_mm3") or 0.0), 3)
    except Exception:  # noqa: BLE001
        return None


def _rollback_feature(doc, feat, name):
    before = _feature_count(doc)
    try:
        sw_com._clear_selection(doc)
        ok_sel = False
        if feat is not None:
            ok_sel = bool(sw_com._value(feat, "Select2", False, 0))
        if not ok_sel and name:
            ok_sel = bool(sw_com._value(
                doc.Extension, "SelectByID2", name, "BODYFEATURE",
                0.0, 0.0, 0.0, False, 0, None, 0))
        if ok_sel:
            sw_com._value(doc, "EditDelete")
        sw_com._clear_selection(doc)
        try:
            sw_com.rebuild(doc)
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        log("combine 回滚特征失败：%s" % exc)
        return False
    after = _feature_count(doc)
    if before is not None and after is not None:
        return after < before
    return False


def _tool_variant(tools):
    """ToolVar 需要 VARIANT 的 dispatch 数组；单实体也先试数组。"""
    return sw_com.com_array([t["_body"]._oleobj_ for t in tools], "dispatch")


def combine(args):
    """布尔运算（合并 / 差 / 交）。"""
    args = args or {}
    operation = _op_type(args)
    sw = _sw(args)
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有目标文档；先打开或新建零件")
    try:
        dtype = int(sw_com._doc_type(doc) or 0)
    except Exception:  # noqa: BLE001
        dtype = -1
    if dtype in (2, 3):
        raise sw_com.SwError(
            "WRONG_DOC_TYPE：combine 只作用于零件文档（当前类型 %s：2=装配 3=工程图）"
            % dtype)

    infos = _solid_bodies(doc)
    if len(infos) < 2:
        raise sw_com.SwError(
            "NEED_MULTI_BODY：布尔运算至少需要 2 个实体，当前只有 1 个（%s）。"
            "先用不合并的拉伸/阵列等建出多实体" % _describe_bodies(infos))

    main_sel = args.get("main")
    if main_sel is None:
        main_sel = args.get("main_body")
    if main_sel is None:
        # 默认主实体：优先真实体积，读不到用包围盒体积；并列取序号最小的
        def heuristic(x):
            v = x.get("volumeMm3")
            if v is None:
                v = x.get("bboxVolumeMm3") or 0.0
            return (float(v), -x["index"])
        main = max(infos, key=heuristic)
    else:
        main = _resolve_body(infos, main_sel)

    tools_raw = args.get("tools")
    if tools_raw is None:
        tools_raw = args.get("tool_bodies")
    if tools_raw is None:
        tools_raw = args.get("tool")
    if tools_raw is None:
        tools = [x for x in infos if x["index"] != main["index"]]
    else:
        if not isinstance(tools_raw, (list, tuple)):
            tools_raw = [tools_raw]
        if not tools_raw:
            raise sw_com.SwError("BAD_REQUEST：tools 不能为空（至少给 1 个工具体）")
        tools = []
        for sel in tools_raw:
            t = _resolve_body(infos, sel)
            if t["index"] == main["index"]:
                raise sw_com.SwError(
                    "BAD_REQUEST：主实体不能同时出现在 tools 里（%s）" % t["name"])
            if all(t["index"] != old["index"] for old in tools):
                tools.append(t)
    if not tools:
        raise sw_com.SwError("NEED_TOOL_BODY：没有可用的工具体（文档里只有 1 个实体）")

    # T50：写前连通性/相交预检（零改动）。Add 需全体按正体积重叠连通；
    # Subtract/Common 需每个工具体与主实体正体积重叠。IModeler 不可用或
    # 个别实体对无法判定时降级放行，不破坏原有 combine 路径。
    connectivity = None
    try:
        connectivity = _evaluate_connectivity(
            [main] + tools, operation, main, tools, _make_pair_checker(sw))
    except Exception as exc:  # noqa: BLE001
        connectivity = {
            "code": "CONNECTIVITY_PRECHECK",
            "performed": False,
            "warning": "连通性预检异常，已降级放行：%s: %s" % (type(exc).__name__, exc),
        }
    if connectivity.get("performed") and connectivity.get("ok") is False:
        log("combine 连通性预检拦截：%s" % connectivity.get("reason"))
        raise _connectivity_error(operation, connectivity)

    # 选实体前去掉残留选择集
    try:
        sw_com._clear_selection(doc)
    except Exception:  # noqa: BLE001
        pass

    before_feat_count = _feature_count(doc)
    before_volume = _doc_volume(doc)
    before_body_count = len(infos)
    last_name0, last_kind0, _ = _last_feature(doc)

    fm = sw_com._value(doc, "FeatureManager")
    if fm is None:
        raise sw_com.SwError("COM_NULL：取不到 FeatureManager")
    main_body = main["_body"]
    tool_dicts = tools

    attempts = []
    feat_result = None
    call_error = None
    made = False
    body_op = BODY_OP_TYPES[operation]
    # Add/Common：MainBody=Nothing，全部参与实体都要进 ToolVar；
    # Subtract：MainBody=被减实体，ToolVar 只放工具体。
    if operation == 1:
        main_arg = main_body
        payload = tool_dicts
    else:
        main_arg = None
        payload = [main] + tool_dicts

    def _try(label, m_arg, tool_arg):
        nonlocal feat_result, call_error, made
        try:
            res = sw_com._value(fm, "InsertCombineFeature", body_op, m_arg, tool_arg)
            attempts.append("%s->%s" % (label, type(res).__name__ if res is not None else "None"))
            if res is not None:
                feat_result = res
                made = True
                return True
            # 有些包装返回 None/False 但特征树其实已经多了特征
            cur = _feature_count(doc)
            if cur is not None and before_feat_count is not None and cur > before_feat_count:
                made = True
                return True
        except Exception as exc:  # noqa: BLE001
            call_error = exc
            attempts.append("%s!%s: %s" % (label, type(exc).__name__, exc))
        return False

    candidates = []
    # MainBody 参数是 typed IDispatch：Add/Common 需要传 Nothing，pywin32 早期绑定对
    # Python None 会报「类型不匹配」（-2147352571），先试空 DISPATCH 的 VARIANT。
    if operation == 1:
        main_args = [("main_body", main_body)]
    else:
        main_args = [("null_dispatch", sw_com.empty_dispatch()), ("py_none", None)]
    for m_label, m_arg in main_args:
        # 1) 官方 Object ToolVar 口径：VT_ARRAY|VT_DISPATCH
        try:
            candidates.append(("%s+dispatch_array" % m_label, m_arg, _tool_variant(payload)))
        except Exception as exc:  # noqa: BLE001
            attempts.append("%s+dispatch_array_build:%s" % (m_label, exc))
        # 2) 只有一个参与实体（Subtract 单个工具体）时，某些版本也接受直接传 IBody2
        if len(payload) == 1:
            candidates.append(("%s+single_body" % m_label, m_arg, payload[0]["_body"]))
        # 3) 兜底：Python list（pywin32 在部分接口会自动转 SAFEARRAY）
        candidates.append(("%s+py_list" % m_label, m_arg, [t["_body"] for t in payload]))

    for label, m_arg, tool_arg in candidates:
        if _try(label, m_arg, tool_arg):
            break

    # 4) 选择集兜底：官方 Remarks 也支持 SelectByID2 选实体（主实体 mark=1 / 工具体 mark=2），
    #    再 InsertCombineFeature(OperationType, Nothing, 空数组)。Add/Common 例子里全部用 mark=2。
    if not made:
        try:
            sw_com._clear_selection(doc)
            if operation == 1:
                ok_any = sw_com.select_by_id2(doc, main["name"], "SOLIDBODY", False, 1)
                for t in tool_dicts:
                    ok_any = sw_com.select_by_id2(doc, t["name"], "SOLIDBODY", bool(ok_any), 2) or ok_any
            else:
                ok_any = False
                for t in payload:
                    ok_any = sw_com.select_by_id2(doc, t["name"], "SOLIDBODY", bool(ok_any), 2) or ok_any
            attempts.append("select_by_id2->%s" % ("ok" if ok_any else "false"))
            sel_mains = [("sel_null_dispatch", sw_com.empty_dispatch()),
                         ("sel_py_none", None)]
            try:
                empty_arr = sw_com.com_array([], "dispatch")
            except Exception:  # noqa: BLE001
                empty_arr = ()
            sel_tools = [("none", None), ("empty_array", empty_arr),
                         ("empty_tuple", ()), ("empty_list", [])]
            for sm_label, sm_arg in sel_mains:
                for st_label, t_arg in sel_tools:
                    if _try("%s+%s" % (sm_label, st_label), sm_arg, t_arg):
                        break
                if made:
                    break
        except Exception as exc:  # noqa: BLE001
            attempts.append("select_path!%s: %s" % (type(exc).__name__, exc))
        try:
            sw_com._clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass

    try:
        sw_com.rebuild(doc)
    except Exception:  # noqa: BLE001
        pass

    after_name, after_kind, after_feat = _last_feature(doc)
    after_feat_count = _feature_count(doc)
    created = False
    if after_feat_count is not None and before_feat_count is not None:
        created = after_feat_count > before_feat_count
    elif after_name and (after_name != last_name0 or "combine" in after_kind.lower()):
        created = True

    if feat_result is None and after_name:
        # 有些包装返回 None/False 但特征树确实多了一个 Combine 特征
        if after_name != last_name0 or "combine" in after_kind.lower():
            try:
                feat_result = after_feat
            except Exception:  # noqa: BLE001
                pass

    if not created:
        raise sw_com.SwError(
            "COMBINE_FAILED：InsertCombineFeature 未建出特征（operation=%s，主实体=%s，工具体=%s；"
            "调用记录：%s%s）"
            % (OP_LABELS.get(operation), main["name"], [t["name"] for t in tools],
               " | ".join(attempts),
               ("；最后异常：%s" % call_error) if call_error else ""))

    # 生成后的实体与体积
    feat_obj = feat_result or after_feat
    feat_name = after_name
    feat_kind = after_kind
    if feat_obj is not None:
        try:
            feat_name = str(sw_com._value(feat_obj, "Name") or feat_name)
            feat_kind = str(sw_com._value(feat_obj, "GetTypeName2") or feat_kind)
        except Exception:  # noqa: BLE001
            pass

    after_volume = _doc_volume(doc)
    after_infos = []
    try:
        after_infos = _solid_bodies(doc)
    except Exception as exc:  # noqa: BLE001
        log("combine 回读实体失败：%s" % exc)
    after_body_count = len(after_infos) if after_infos else None

    tol = 1e-3
    d_vol = None
    if before_volume is not None and after_volume is not None:
        d_vol = round(after_volume - before_volume, 3)

    # 几何变化自检（空操作 / 把整件切光 → 回滚并报错）
    no_change = False
    if d_vol is not None and after_body_count is not None:
        no_change = (abs(d_vol) <= tol and after_body_count == before_body_count)
    elif d_vol is not None:
        no_change = abs(d_vol) <= tol
    empty_result = (after_body_count == 0) or (
        after_volume is not None and after_volume <= tol)
    empty_reason = None
    if empty_result:
        empty_reason = "结果为空（实体数 %s，体积 %s）" % (after_body_count, after_volume)
    elif no_change:
        empty_reason = "几何没有变化（体积差 %s，实体数 %s→%s）" % (
            d_vol, before_body_count, after_body_count)

    # Subtract 实机坑（2026-12-21）：工具体与主实体完全不相交时，SW 仍会建出
    # CombineBodies 并把工具体直接吃掉（总体积少了工具体那份、实体数 -1），
    # 看起来像"切掉了"，实际主实体一点没少。判据看结果实体（名字=组合特征名）
    # 的体积有没有低于主实体原体积；没少就是空减，回滚。
    if operation == 1 and not empty_result and not no_change:
        mvol = main.get("volumeMm3")
        res_body = None
        for x in after_infos:
            if feat_name and x.get("name") == feat_name:
                res_body = x
                break
        if res_body is not None:
            rvol = res_body.get("volumeMm3")
            if mvol is not None and rvol is not None and \
                    float(rvol) >= float(mvol) - max(tol, float(mvol) * 1e-9):
                empty_result = True
                empty_reason = (
                    "主实体体积未减少（%.3f → %.3f mm³，工具体 %.3f mm³ 与主实体不相交，"
                    "SW 只是把工具体吃掉了）"
                    % (float(mvol), float(rvol), float(tools[0].get("volumeMm3") or 0.0)))

    if empty_result or no_change:
        rolled = _rollback_feature(doc, feat_obj, feat_name)
        if not empty_reason:
            empty_reason = "几何没有变化（体积差 %s，实体数 %s→%s）" % (
                d_vol, before_body_count, after_body_count)
        raise sw_com.SwError(
            "COMBINE_EMPTY：%s，已回滚特征 %s=%s（主实体=%s，工具体=%s，需要确保工具体与主实体相交/接触）"
            % (empty_reason, feat_name or "?", "成功" if rolled else "未确认",
               main["name"], [t["name"] for t in tools]))

    # 音量范围警告（只报告不拦）
    warnings = []
    main_vol = main.get("volumeMm3")
    tool_vols = [t.get("volumeMm3") for t in tools]
    if main_vol is not None and all(v is not None for v in tool_vols) and after_volume is not None:
        sum_v = float(main_vol) + sum(float(v) for v in tool_vols)
        if operation == 0:
            if after_volume + 1e-2 < max([float(main_vol)] + [float(v) for v in tool_vols]):
                warnings.append("Add 后体积 %.3f 小于最大输入体积，结果可疑" % after_volume)
            if after_volume > sum_v + 1e-2:
                warnings.append("Add 后体积 %.3f 大于各输入体积之和 %.3f，结果可疑"
                                % (after_volume, sum_v))
        elif operation == 1:
            if after_volume > float(main_vol) + 1e-2:
                warnings.append("Subtract 后体积 %.3f 大于主实体原体积 %.3f，结果可疑"
                                % (after_volume, float(main_vol)))
        elif operation == 2:
            cap = min([float(main_vol)] + [float(v) for v in tool_vols])
            if after_volume > cap + 1e-2:
                warnings.append("Common 后体积 %.3f 大于输入最小体积 %.3f，结果可疑"
                                % (after_volume, cap))

    # 可选改名
    renamed = None
    new_name = args.get("name")
    if new_name:
        try:
            feat_obj.Name = str(new_name)
            renamed = str(sw_com._value(feat_obj, "Name") or "")
            if renamed:
                feat_name = renamed
        except Exception as exc:  # noqa: BLE001
            warnings.append("特征改名失败：%s" % exc)

    out = {
        "ok": True,
        "op": "combine",
        "operation": OP_KEYS.get(operation, str(operation)),
        "operationLabel": OP_LABELS.get(operation),
        "operationType": operation,
        "feature": feat_name,
        "featureType": feat_kind,
        "mainBody": {k: v for k, v in main.items() if k != "_body"},
        "toolBodies": [{k: v for k, v in t.items() if k != "_body"} for t in tools],
        "bodyCountBefore": before_body_count,
        "bodyCountAfter": after_body_count,
        "bodiesAfter": [{k: v for k, v in x.items() if k != "_body"} for x in after_infos],
        "volumeBeforeMm3": before_volume,
        "volumeAfterMm3": after_volume,
        "volumeDeltaMm3": d_vol,
        "featureCountBefore": before_feat_count,
        "featureCountAfter": after_feat_count,
        "created": created,
        "message": "%s 完成：%s（%s），实体 %s→%s，体积 %s→%s mm³"
                   % (OP_LABELS.get(operation), feat_name or "?", feat_kind or "?",
                      before_body_count, after_body_count, before_volume, after_volume),
    }
    if renamed is not None:
        out["renamed"] = renamed
    if connectivity is not None:
        out["connectivityPrecheck"] = connectivity
    if warnings:
        out["warning"] = "；".join(warnings)
        out["warnings"] = warnings
    return out
    # 2027-01-01 已进行优化 fp=ed0b3b11


OPS = {
    "combine": combine,
}
