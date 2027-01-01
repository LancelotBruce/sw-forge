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
import combine_impl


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
    return combine_impl.run(
        args,
        BODY_OP_TYPES=BODY_OP_TYPES,
        OP_KEYS=OP_KEYS,
        OP_LABELS=OP_LABELS,
        _connectivity_error=_connectivity_error,
        _describe_bodies=_describe_bodies,
        _doc_volume=_doc_volume,
        _evaluate_connectivity=_evaluate_connectivity,
        _feature_count=_feature_count,
        _last_feature=_last_feature,
        _make_pair_checker=_make_pair_checker,
        _op_type=_op_type,
        _resolve_body=_resolve_body,
        _rollback_feature=_rollback_feature,
        _solid_bodies=_solid_bodies,
        _sw=_sw,
        _target_doc=_target_doc,
        _tool_variant=_tool_variant,
        log=log,
        sw_com=sw_com,
    )
    # 2027-01-01 已进行优化 fp=b2749bed impl=packages/core/py/combine_impl.py=86ab493f deps=bad7185c


OPS = {
    "combine": combine,
}
