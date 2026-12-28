# -*- coding: utf-8 -*-
"""钣金入口（sheet_metal）：基体法兰 / 褶边 / 展平折叠 / 参数回读。

口径来自 2026-12-17 合页钣金模板拆解 + 临时件实测：

  · 基体法兰走 `IModelDoc2::InsertSheetMetalBaseFlange(Thickness, ThickenDir,
    Radius, ExtrudeDist1, ExtrudeDist2, FlipExtruDir, EndCondition1,
    EndCondition2, DirToUse)`——旧版 9 参、返回 Void；调用前先选中草图。
    `IFeatureManager::InsertSheetMetalBaseFlange2` 的 PCBA 对象参数在 late
    binding 下传 None 报「类型不匹配」，所以不用它。成功判据看特征树新增
    `SMBaseFlange`（并自动带出 `SheetMetal` 与 `FlatPattern` 两个特征）。
    实测模板值：Thickness=.004、ThickenDir=False（前视草图向 -Z 加厚）、
    Radius=.0007366、ExtrudeDist1=.02、ExtrudeDist2=.001、End1=End2=1、Dir=0。
  · 褶边走 `IModelDoc2::InsertSheetMetalHem(Type, Position, Reverse, DLength,
    DGap, DAngle, DRad, DMiterGap)`（8 参、返回 Void），调用前选中一条边：
    `SelectByID2("", "EDGE", x, y, z, ...)` 用边中点坐标最稳。Type 用
    swHemTypes_e：open=0 / closed=1 / teardrop=2 / rolled=3 / double=4；
    Position 用 swHemPositionTypes_e：inside=0 / outside=1。
  · 卷边（rolled）模板实测：Type=3、Position=inside、Length=10mm、Gap=10mm、
    Angle=300°、Radius=6mm、MiterGap=1mm、Reverse=False -> 贴边卷成
    内径 2×Radius、外径 2×(Radius+板厚) 的圆筒，合页就是靠它做出铰链节。
  · 展平/折叠走 `IModelDoc2::SetBendState(2/3)`：返回 0 成功；
    `GetBendState()` 实测 2=展平，1/3=折叠态（默认 1）。
  · 切除直接走既有 build/feature 的拉伸切除即可（对钣金件有效）。
"""

import math
import os
import re
import uuid

import sw_com
from sw_forge_runtime import _sw, _target_doc

OPS = {}

MM = 1000.0


def op(cls=None):
    def wrap(func):
        OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
        return func
    if callable(cls):
        return wrap(cls)
    return wrap


def _part_doc(sw, args):
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档；先 sw_forge_open/new 一个零件")
    try:
        dtype = sw_com._doc_type(doc)
    except Exception:  # noqa: BLE001
        dtype = 0
    if dtype != sw_com.SW_DOC_PART:
        raise sw_com.SwError(
            "BAD_REQUEST：钣金 op 只能用在零件文档上（当前是 %s）"
            % sw_com.DOC_TYPE_NAMES.get(dtype, "未知"))
    return doc


def _tree(doc):
    return [(str(name), str(kind), feat) for name, kind, feat in sw_com.tree_items(doc)]


def _snapshot(doc):
    out = {}
    try:
        box = sw_com.part_box_mm(doc)
        if box:
            out["bbox"] = box
    except Exception:  # noqa: BLE001
        pass
    try:
        mp = sw_com.mass_properties(doc)
        for key in ("volume_mm3", "surface_area_mm2", "mass_kg", "center_mm"):
            if key in mp:
                out[key] = mp[key]
    except Exception:  # noqa: BLE001
        pass
    try:
        out["bendState"] = int(sw_com._value(doc, "GetBendState"))
    except Exception:  # noqa: BLE001
        pass
    return out


def _get(obj, name, *args):
    try:
        return sw_com._value(obj, name, *args)
    except Exception:  # noqa: BLE001
        return None


def _def_props(feat, names):
    out = {}
    try:
        d = sw_com._value(feat, "GetDefinition")
    except Exception:  # noqa: BLE001
        d = None
    if d is None:
        return out
    for name in names:
        v = _get(d, name)
        if v is not None:
            out[name] = v
    return out


def _nums_to_mm(props, names):
    out = dict(props)
    for name in names:
        if isinstance(out.get(name), (int, float)):
            out[name] = round(float(out[name]) * MM, 4)
    return out


def _sheetmetal_info(doc):
    sm = None
    base = []
    hems = []
    flats = []
    for name, kind, feat in _tree(doc):
        if kind == "SheetMetal" and sm is None:
            sm = (name, feat)
        elif kind == "SMBaseFlange":
            d = _def_props(feat, (
                "Thickness", "BendRadius", "SymmetricThickness", "ReverseThickness",
                "ReverseDirection", "KFactor", "UseDefaultBendAllowance",
                "ReliefType", "UseDefaultBendRelief", "UseReliefRatio",
                "ReliefWidth", "ReliefDepth", "ReliefRatio",
            ))
            d = _nums_to_mm(d, ("Thickness", "BendRadius", "ReliefWidth", "ReliefDepth"))
            base.append({"name": name, "params": d})
        elif kind == "Hem":
            hems.append({"name": name, "params": _hem_info(feat)})
        elif kind == "FlatPattern":
            flats.append({"name": name})
    info = {
        "isSheetMetal": sm is not None,
        "sheetMetal": None,
        "baseFlanges": base,
        "hems": hems,
        "flatPatterns": flats,
    }
    if sm is not None:
        d = _def_props(sm[1], (
            "Thickness", "BendRadius", "BendAllowance", "BendAllowanceType",
            "KFactor", "AutoReliefType", "UseAutoRelief", "ReliefRatio",
            "BendTableFile", "UseMaterialSheetMetalParameters",
        ))
        d = _nums_to_mm(d, ("Thickness", "BendRadius", "BendAllowance"))
        info["sheetMetal"] = {"name": sm[0], "params": d}
    try:
        bodies = sw_com._value(doc, "GetBodies2", 0, True) or []
        info["bodyCount"] = len(list(bodies))
        info["bodyIsSheetMetal"] = bool(sw_com._value(list(bodies)[0], "IsSheetMetal")) if bodies else False
    except Exception:  # noqa: BLE001
        pass
    info.update(_snapshot(doc))
    return info


def _hem_info(feat):
    d = _def_props(feat, (
        "Type", "BendPosition", "Length", "GapDistance", "Angle", "Radius",
        "MiterGap", "ReverseDirection", "UseDefaultBendAllowance",
    ))
    d = _nums_to_mm(d, ("Length", "GapDistance", "Radius", "MiterGap"))
    if isinstance(d.get("Angle"), (int, float)):
        d["AngleDeg"] = round(math.degrees(float(d["Angle"])), 3)
        d.pop("Angle", None)
    count = _get(feat, "GetEdgesCount")
    if count is None:
        try:
            defn = sw_com._value(feat, "GetDefinition")
            count = _get(defn, "GetEdgesCount")
        except Exception:  # noqa: BLE001
            count = None
    if count is not None:
        d["edgesCount"] = int(count)
    return d


HEM_TYPES = {
    "open": 0, "开口": 0,
    "closed": 1, "闭合": 1, "闭环": 1,
    "teardrop": 2, "tear_drop": 2, "泪滴": 2,
    "rolled": 3, "roll": 3, "卷边": 3, "圆卷": 3,
    "double": 4, "双折": 4,
    "0": 0, "1": 1, "2": 2, "3": 3, "4": 4,
}
HEM_POSITIONS = {"inside": 0, "inside_dim": 0, "内": 0, "0": 0,
                 "outside": 1, "外": 1, "1": 1}

_FEATURE_CN = {
    "open": "开口", "closed": "闭合", "teardrop": "泪滴", "rolled": "卷边", "double": "双折",
}


def _select_edge(doc, args):
    """选中一条边：优先 edge_point_mm（模型坐标 mm，边中点最稳），否则 edge_index。"""
    sw_com._clear_selection(doc)
    point = args.get("edge_point_mm", args.get("edge_mm"))
    if point is None and isinstance(args.get("edge"), dict):
        point = args["edge"].get("point_mm") or args["edge"].get("pointMm")
    if point is None and isinstance(args.get("edge"), (list, tuple)) and len(args["edge"]) == 3:
        point = args["edge"]
    if point is not None:
        try:
            x, y, z = [float(v) for v in point[:3]]
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：edge_point_mm 需要 [x, y, z]（mm）") from exc
        try:
            ok = bool(doc.Extension.SelectByID2(
                "", "EDGE", x / MM, y / MM, z / MM, False, 0, sw_com.empty_dispatch(), 0))
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "SELECT_FAILED：按坐标 %s mm 选边失败（%s: %s）"
                % ([x, y, z], type(exc).__name__, str(exc)[:120])) from exc
        if not ok:
            raise sw_com.SwError(
                "SELECT_FAILED：坐标 %s mm 没选中边。请传边中点坐标（模型坐标，mm），"
                "或改传 edge_index（0 起，按实体 GetEdges 顺序）。" % [x, y, z])
        return {"mode": "point_mm", "point_mm": [x, y, z], "selected": 1}

    if args.get("edge_index") is not None:
        try:
            idx = int(args["edge_index"])
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：edge_index 需要整数（0 起）") from exc
        bodies = list(sw_com._value(doc, "GetBodies2", 0, True) or [])
        if not bodies:
            raise sw_com.SwError("NO_BODY：零件里没有实体，选不到边")
        edges = list(sw_com._value(bodies[0], "GetEdges") or [])
        if idx < 0 or idx >= len(edges):
            raise sw_com.SwError(
                "BAD_REQUEST：edge_index=%d 越界（实体共 %d 条边，0..%d）"
                % (idx, len(edges), len(edges) - 1))
        edge = edges[idx]
        ok = False
        try:
            ok = bool(edge.Select2(False, 0))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            # 退化路线：拿端点中点当坐标再选一次（直边有效）
            try:
                v1 = sw_com._value(edge, "GetStartVertex")
                v2 = sw_com._value(edge, "GetEndVertex")
                p1 = sw_com._value(v1, "GetPoint") if v1 is not None else None
                p2 = sw_com._value(v2, "GetPoint") if v2 is not None else None
                if p1 and p2:
                    mid = [(float(p1[i]) + float(p2[i])) / 2.0 for i in range(3)]
                    ok = bool(doc.Extension.SelectByID2(
                        "", "EDGE", mid[0], mid[1], mid[2], False, 0,
                        sw_com.empty_dispatch(), 0))
                    if ok:
                        return {"mode": "edge_index", "edge_index": idx, "selected": 1}
            except Exception:  # noqa: BLE001
                pass
            raise sw_com.SwError(
                "SELECT_FAILED：选中第 %d 条边失败。改传 edge_point_mm（边中点模型坐标 mm）更稳。"
                % idx)
        return {"mode": "edge_index", "edge_index": idx, "selected": 1}

    raise sw_com.SwError(
        "BAD_REQUEST：hem 需要指定要卷的边：edge_point_mm:[x,y,z]（模型坐标 mm，边中点最稳）"
        " 或 edge_index:整数（0 起）。")


def _action_base_flange(doc, args):
    existing = _tree(doc)
    if any(kind == "SheetMetal" for _n, kind, _f in existing) and not args.get("force"):
        raise sw_com.SwError(
            "ALREADY_SHEETMETAL：当前零件已是钣金件；再建基体法兰会多出一个钣金特征。"
            "要兼容旧件确需新建请传 force:true。")
    raw_t = args.get("thickness_mm", args.get("thickness"))
    if raw_t in (None, ""):
        raise sw_com.SwError("BAD_REQUEST：base_flange 需要 thickness_mm（板厚，mm）")
    try:
        thickness_mm = float(raw_t)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：thickness_mm 需要正数（mm）") from exc
    if thickness_mm <= 0:
        raise sw_com.SwError("BAD_REQUEST：thickness_mm 必须 > 0（收到 %s）" % thickness_mm)
    raw_r = args.get("radius_mm", args.get("bend_radius_mm"))
    try:
        radius_mm = float(raw_r) if raw_r not in (None, "") else thickness_mm
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：radius_mm 需要正数（mm）") from exc
    if radius_mm <= 0:
        raise sw_com.SwError("BAD_REQUEST：radius_mm 必须 > 0（收到 %s）" % radius_mm)

    sketches = [(n, f) for n, kind, f in existing if kind == "ProfileFeature"]
    wanted = str(args.get("sketch") or "").strip()
    if wanted:
        hit = [(n, f) for n, f in sketches if n.lower() == wanted.lower()]
        if not hit:
            raise sw_com.SwError(
                "NO_SKETCH：找不到草图 %r（现有：%s）"
                % (wanted, "、".join(n for n, _f in sketches) or "无"))
        sk_name, _sk_feat = hit[-1]
    else:
        if not sketches:
            raise sw_com.SwError(
                "NO_SKETCH：零件里没有草图。先画一个封闭轮廓草图（矩形/圆等），再调 base_flange。")
        sk_name = sketches[-1][0]

    thicken_dir = bool(args.get("thicken_dir", args.get("reverse", False)))
    ed1_mm = float(args.get("extrude_dist1_mm", 20.0) or 20.0)
    ed2_mm = float(args.get("extrude_dist2_mm", 1.0) or 1.0)
    flip_extrude = bool(args.get("flip_extrude_dir", False))
    end1 = int(args.get("end_condition1", 1))
    end2 = int(args.get("end_condition2", 1))
    dir_use = int(args.get("dir_to_use", 0))

    sw_com._clear_selection(doc)
    if not sw_com.select_by_id2(doc, sk_name, "SKETCH", False, 0):
        raise sw_com.SwError("SELECT_FAILED：选不中草图 %r" % sk_name)
    before = {name for name, _k, _f in existing}
    try:
        sw_com._value(
            doc, "InsertSheetMetalBaseFlange",
            thickness_mm / MM, thicken_dir, radius_mm / MM,
            ed1_mm / MM, ed2_mm / MM, flip_extrude, end1, end2, dir_use)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "BASE_FLANGE_FAILED：InsertSheetMetalBaseFlange 调用失败（%s: %s）"
            % (type(exc).__name__, str(exc)[:200])) from exc
    sw_com.rebuild(doc)
    sw_com._clear_selection(doc)

    after = _tree(doc)
    new = [{"name": n, "type": k} for n, k, _f in after
           if n not in before and k in ("SheetMetal", "SMBaseFlange", "FlatPattern")]
    base_feat = next((f for n, k, f in after if k == "SMBaseFlange" and n not in before), None)
    if base_feat is None:
        raise sw_com.SwError(
            "BASE_FLANGE_FAILED：草图 %r 没生成 SMBaseFlange 特征。"
            "常见原因：草图不是封闭轮廓（或只含构造线），或零件已有实体。" % sk_name)
    result = {
        "action": "base_flange",
        "sketch": sk_name,
        "feature": next((n for n, k, f in after if k == "SMBaseFlange" and n not in before), ""),
        "thicknessMm": thickness_mm,
        "radiusMm": radius_mm,
        "thickenDir": thicken_dir,
        "newFeatures": new,
    }
    result.update(_snapshot(doc))
    result["sheetMetalParams"] = (_sheetmetal_info(doc).get("sheetMetal") or {}).get("params", {})
    return result


def _action_hem(doc, args):
    before_tree = _tree(doc)
    if not any(k == "SheetMetal" for _n, k, _f in before_tree):
        raise sw_com.SwError(
            "SHEETMETAL_REQUIRED：当前零件还不是钣金件，先 action=base_flange 建基体法兰。")
    raw_type = args.get("hem_type", args.get("type", "open"))
    tkey = str(raw_type).strip().lower().replace("-", "_")
    if tkey not in HEM_TYPES:
        raise sw_com.SwError(
            "BAD_REQUEST：hem_type=%s 不支持（可选 open / closed / teardrop / rolled / double）"
            % raw_type)
    htype = HEM_TYPES[tkey]
    pos_key = str(args.get("position", args.get("hem_position", "inside"))).strip().lower()
    if pos_key not in HEM_POSITIONS:
        raise sw_com.SwError(
            "BAD_REQUEST：position=%s 不支持（可选 inside / outside）" % args.get("position"))
    position = HEM_POSITIONS[pos_key]
    reverse = bool(args.get("reverse", False))

    try:
        length_mm = float(args.get("length_mm", args.get("length", 10.0)))
        gap_mm = float(args.get("gap_mm", args.get("gap", 10.0)))
        default_angle = 300.0 if htype == 3 else 180.0
        angle_deg = float(args.get("angle_deg", args.get("angle", default_angle)))
        sminfo = _sheetmetal_info(doc)
        thickness = float(((sminfo.get("sheetMetal") or {}).get("params") or {}).get("Thickness", 1.0))
        raw_r = args.get("radius_mm", args.get("hem_radius_mm"))
        radius_mm = float(raw_r) if raw_r not in (None, "") else max(thickness, 0.1)
        miter_mm = float(args.get("miter_gap_mm", args.get("miter_gap", 1.0)))
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：hem 数值参数非法（%s）" % exc) from exc
    if radius_mm <= 0:
        raise sw_com.SwError("BAD_REQUEST：radius_mm 必须 > 0（收到 %s）" % radius_mm)
    if length_mm < 0 or gap_mm < 0 or miter_mm < 0:
        raise sw_com.SwError("BAD_REQUEST：length_mm / gap_mm / miter_gap_mm 不能为负")

    edge_info = _select_edge(doc, args)
    before_names = {n for n, _k, _f in before_tree}
    try:
        sw_com._value(
            doc, "InsertSheetMetalHem",
            htype, position, reverse, length_mm / MM, gap_mm / MM,
            math.radians(angle_deg), radius_mm / MM, miter_mm / MM)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "HEM_FAILED：InsertSheetMetalHem 调用失败（%s: %s）"
            % (type(exc).__name__, str(exc)[:200])) from exc
    sw_com.rebuild(doc)
    sw_com._clear_selection(doc)

    after = _tree(doc)
    hem_feats = [(n, f) for n, k, f in after if k == "Hem" and n not in before_names]
    if not hem_feats:
        raise sw_com.SwError(
            "HEM_FAILED：边选上了但没生成 Hem 特征。常见原因：选的不是钣金边线"
            "（应选板厚侧面的长边，如基体法兰右手边的长边中点），或参数组合无效。")
    hem_name, hem_feat = hem_feats[-1]
    params = _hem_info(hem_feat)
    result = {
        "action": "hem",
        "feature": hem_name,
        "type": tkey,
        "typeName": _FEATURE_CN.get(tkey, tkey),
        "position": "outside" if position == 1 else "inside",
        "reverse": reverse,
        "lengthMm": length_mm,
        "gapMm": gap_mm,
        "angleDeg": angle_deg,
        "radiusMm": radius_mm,
        "miterGapMm": miter_mm,
        "edge": edge_info,
        "definition": params,
        "newFeatures": [{"name": n, "type": k} for n, k, _f in after
                        if n not in before_names and k in ("Hem",)],
    }
    result.update(_snapshot(doc))
    return result


# ExportToDWG2 常量（swExportToDWG_e / 钣金导出选项，沿用 solidworks-automation-skill
# 的实机调用参数：ExportType=1 钣金展开，Alignment 为 12 个 double）。
SW_EXPORT_TO_DWG_SHEET_METAL = 1
SM_EXPORT_GEOMETRY = 1
SM_EXPORT_HIDDEN_EDGES = 2
SM_EXPORT_BEND_LINES = 4
SM_EXPORT_SKETCHES = 8
SM_EXPORT_MERGE_COPLANAR_FACES = 16
SM_EXPORT_BOUNDING_BOX = 2048

_DXF_ENTITIES = (
    "LINE", "CIRCLE", "ARC", "SPLINE", "ELLIPSE", "DIMENSION",
    "TEXT", "MTEXT", "INSERT", "HATCH", "LWPOLYLINE", "POLYLINE",
)


def _count_dxf_entities(path):
    """best-effort 统计展开 DXF 的图元数，用于确认不是空文件。"""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
    except OSError:
        return {}
    counts = {}
    for ent in _DXF_ENTITIES:
        n = len(re.findall(r"(?m)^\s*%s\s*$" % ent, txt))
        if n:
            counts[ent.lower()] = n
    counts["total"] = sum(v for k, v in counts.items() if k != "total")
    return counts


def _alignment_variant(alignment):
    """ExportToDWG2 的 12 元素 double 对齐数组（COM VARIANT）。"""
    values = tuple(alignment) if alignment is not None else (0.0,) * 12
    if len(values) != 12:
        raise sw_com.SwError(
            "BAD_REQUEST：alignment 必须是 12 个数值（收到 %d 个）" % len(values))
    try:
        nums = tuple(float(v) for v in values)
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：alignment 只能包含数值") from exc
    pythoncom = getattr(sw_com, "pythoncom", None)
    variant = getattr(sw_com, "VARIANT", None)
    if pythoncom is None or variant is None:
        return nums
    return variant(pythoncom.VT_ARRAY | pythoncom.VT_R8, nums)


def _export_flat_pattern_dxf(doc, args, raw_path, label="flatten"):
    """钣金展平后导出 2D flat pattern DXF（ExportToDWG2 原生展开几何+折弯线）。"""
    path = os.path.abspath(os.path.expanduser(str(raw_path or "").strip()))
    if not path:
        raise sw_com.SwError("BAD_REQUEST：exportDxf 需要输出 .dxf 路径")
    if os.path.splitext(path)[1].lower() != ".dxf":
        raise sw_com.SwError(
            "BAD_REQUEST：exportDxf 需要 .dxf 扩展名（收到 %s）" % path)
    try:
        model_path = str(sw_com._value(doc, "GetPathName") or "")
    except Exception:  # noqa: BLE001
        model_path = ""
    if not model_path:
        raise sw_com.SwError(
            "SAVE_REQUIRED：导出展开 DXF 前必须先保存钣金零件（GetPathName 为空）")

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.exists(path) and not bool(args.get("overwrite", True)):
        raise sw_com.SwError(
            "FILE_EXISTS：目标已存在 %s（overwrite=true 可覆盖）" % path)

    options = SM_EXPORT_GEOMETRY
    include_bend = bool(args.get("includeBendLines", True))
    include_sketch = bool(args.get("includeSketches", False))
    include_hidden = bool(args.get("includeHiddenEdges", False))
    merge_coplanar = bool(args.get("mergeCoplanarFaces", False))
    include_bbox = bool(args.get("includeBoundingBox", False))
    if include_bend:
        options |= SM_EXPORT_BEND_LINES
    if include_sketch:
        options |= SM_EXPORT_SKETCHES
    if include_hidden:
        options |= SM_EXPORT_HIDDEN_EDGES
    if merge_coplanar:
        options |= SM_EXPORT_MERGE_COPLANAR_FACES
    if include_bbox:
        options |= SM_EXPORT_BOUNDING_BOX
    alignment = list(args.get("alignment") or [0.0] * 12)
    align_arg = _alignment_variant(alignment)

    bak = ""
    existed = os.path.exists(path)
    if existed:
        bak = path + ".export-backup-" + uuid.uuid4().hex[:12]
        try:
            os.rename(path, bak)
        except OSError as exc:
            raise sw_com.SwError(
                "FILE_LOCKED：目标文件不可替换 %s（%s）" % (path, exc)) from exc

    def rollback():
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
        if bak and os.path.exists(bak):
            try:
                os.rename(bak, path)
            except OSError:
                pass

    try:
        rc = sw_com._value(
            doc, "ExportToDWG2",
            path,                       # OutputPath
            model_path,                 # ModelPath（已保存的零件）
            SW_EXPORT_TO_DWG_SHEET_METAL,
            True,                       # IncludeHidden?（沿用参考调用 True）
            align_arg,                  # 12 double alignment
            False,                      # IncludeSketch?（选项位控制）
            False,
            int(options),
            None,
        )
    except Exception as exc:  # noqa: BLE001
        rollback()
        raise sw_com.SwError(
            "EXPORT_FAILED：ExportToDWG2 调用失败（%s: %s）"
            % (type(exc).__name__, str(exc)[:200])) from exc

    exists = os.path.exists(path)
    size = os.path.getsize(path) if exists else 0
    if not rc or not exists or size <= 0:
        rollback()
        raise sw_com.SwError(
            "EXPORT_FAILED：钣金展开 DXF 未生成（rc=%r, exists=%s, bytes=%d）。"
            "请确认零件已保存且当前为展平态（flatten），目标路径可写。"
            % (rc, exists, size))
    if bak and os.path.exists(bak):
        try:
            os.remove(bak)
        except OSError:
            pass
    entities = _count_dxf_entities(path)
    return {
        "ok": True,
        "path": path,
        "bytes": size,
        "label": label,
        "exportType": SW_EXPORT_TO_DWG_SHEET_METAL,
        "options": options,
        "includeBendLines": include_bend,
        "includeSketches": include_sketch,
        "includeHiddenEdges": include_hidden,
        "mergeCoplanarFaces": merge_coplanar,
        "includeBoundingBox": include_bbox,
        "alignment": list(alignment),
        "entities": entities,
    }


def _action_bend_state(doc, args, target_state, label):
    if not any(k == "SheetMetal" for _n, k, _f in _tree(doc)):
        raise sw_com.SwError(
            "SHEETMETAL_REQUIRED：当前零件还不是钣金件，先 action=base_flange 建基体法兰。")
    try:
        before = int(sw_com._value(doc, "GetBendState"))
    except Exception:  # noqa: BLE001
        before = None
    raw = args.get("returned")  # 保留参数名占位，避免误用；实际返回值另记
    del raw
    try:
        ret = sw_com._value(doc, "SetBendState", int(target_state))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "%s_FAILED：SetBendState(%s) 调用失败（%s: %s）"
            % (label.upper(), target_state, type(exc).__name__, str(exc)[:160])) from exc
    sw_com.rebuild(doc)
    try:
        after = int(sw_com._value(doc, "GetBendState"))
    except Exception:  # noqa: BLE001
        after = None
    if ret not in (0, None):
        raise sw_com.SwError(
            "%s_FAILED：SetBendState(%s) 返回 %r（非 0；当前状态 %r）"
            % (label.upper(), target_state, ret, after))
    result = {
        "action": label,
        "setBendState": int(target_state),
        "returnCode": ret,
        "bendStateBefore": before,
        "bendStateAfter": after,
        "flattened": after == 2,
    }
    raw_dxf = (args.get("exportDxf") or args.get("dxfPath") or args.get("dxf_path")
               or args.get("dxf"))
    if raw_dxf and target_state == 2:
        result["dxf"] = _export_flat_pattern_dxf(doc, args, raw_dxf, label=label)
    result.update(_snapshot(doc))
    return result


@op
def sheet_metal(args):
    """钣金操作总入口。

    action:
      info        读钣金参数（默认）
      base_flange 由草图生成基体法兰：{sketch?, thickness_mm, radius_mm?, reverse?}
      hem         选一条边建褶边：{hem_type, position?, reverse?, length_mm?,
                  gap_mm?, angle_deg?, radius_mm?, miter_gap_mm?,
                  edge_point_mm:[x,y,z] | edge_index}
      flatten     展平（SetBendState 2）；传 exportDxf 可同时导出 2D 展开 DXF：
                  {exportDxf:"C:/Temp/out/flat.dxf", overwrite?, includeBendLines?,
                   includeSketches?, includeHiddenEdges?, mergeCoplanarFaces?,
                   includeBoundingBox?, alignment?[12]}
      fold        折叠（SetBendState 3）
    """
    args = args or {}
    sw = _sw(args)
    doc = _part_doc(sw, args)
    action = str(args.get("action") or "info").strip().lower().replace("-", "_")
    action = {
        "base": "base_flange", "baseflange": "base_flange", "base_flange": "base_flange",
        "hem": "hem", "rolled_hem": "hem", "edge_hem": "hem",
        "flatten": "flatten", "flat": "flatten", "unfold": "flatten", "展平": "flatten",
        "fold": "fold", "refold": "fold", "折叠": "fold",
        "info": "info", "status": "info",
    }.get(action)
    if action is None:
        raise sw_com.SwError(
            "BAD_REQUEST：sheet_metal action=%r 不支持（可选 info / base_flange / hem / flatten / fold）"
            % args.get("action"))
    if action == "info":
        info = _sheetmetal_info(doc)
        info["action"] = "info"
        info["doc"] = sw_com.doc_title(doc)
        return info
    if action == "base_flange":
        return _action_base_flange(doc, args)
    if action == "hem":
        return _action_hem(doc, args)
    if action == "flatten":
        return _action_bend_state(doc, args, 2, "flatten")
    return _action_bend_state(doc, args, 3, "fold")