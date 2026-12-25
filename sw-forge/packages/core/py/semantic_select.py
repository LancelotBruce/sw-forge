# -*- coding: utf-8 -*-
"""统一语义选择器（T16 基础层，2026-12-24）。

第一版聚焦曲面重建实际卡点：整草图以外，还能在同一张草图里选
  * 单个草图段（sketch_segment）
  * 草图轮廓/子闭环（sketch_contour）
  * SelectionManager 选择组（sketch_group，等价于界面上的“打开组<1>”）
  * 曲面体/边/面（surface_body / edge / face，按名字或点）
并保留旧调用方式：直接传字符串默认按特征/整草图选。

所有失败都抛 sw_com.SwError("SELECT_FAILED：……候选：……")，不静默。
"""
import math

import sw_com

DEFAULT_KINDS = ("feature", "sketch")
_KIND_ALIASES = {
    "feature": "feature",
    "sketch": "sketch",
    "profile": "sketch",
    "sketch_segment": "sketch_segment",
    "sketchsegment": "sketch_segment",
    "segment": "sketch_segment",
    "sketch_contour": "sketch_contour",
    "sketchcontour": "sketch_contour",
    "contour": "sketch_contour",
    "sketch_group": "sketch_group",
    "sketchgroup": "sketch_group",
    "group": "sketch_group",
    "selection_group": "sketch_group",
    "surface_body": "surface_body",
    "surfacebody": "surface_body",
    "body": "surface_body",
    "edge": "edge",
    "face": "face",
}
_SKETCH_FEATURE_TYPES = ("ProfileFeature", "3DProfileFeature")


def _val(obj, name, *args):
    return sw_com._value(obj, name, *args)


def _bool(obj, name, *args):
    try:
        return bool(_val(obj, name, *args))
    except Exception:  # noqa: BLE001
        return False


def _kind_of(sel):
    if isinstance(sel, str):
        return "", str(sel).strip()
    if not isinstance(sel, dict):
        raise sw_com.SwError("BAD_REQUEST：选择器必须是字符串或对象，收到 %r" % (type(sel).__name__,))
    kind = str(sel.get("kind") or sel.get("type") or "").strip().lower()
    kind = _KIND_ALIASES.get(kind, kind)
    if not kind:
        kind = "sketch_segment" if sel.get("segments") else "feature"
    return kind, sel


def _feature_name(feat):
    try:
        return str(_val(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        return ""


def _feature_type(feat):
    try:
        return str(_val(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        return ""


def _all_features(doc, limit=400):
    out = []
    try:
        feat = _val(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        feat = None
    guard = 0
    while feat is not None and guard < limit:
        guard += 1
        out.append(feat)
        try:
            feat = _val(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _candidate_features(doc):
    names = []
    for feat in _all_features(doc):
        name = _feature_name(feat)
        kind = _feature_type(feat)
        if name:
            names.append(name if not kind else "%s(%s)" % (name, kind))
    return names[:40]


def _find_sketch_feature(doc, sketch_name):
    name = str(sketch_name or "").strip()
    if not name:
        raise sw_com.SwError("SELECT_FAILED：sketch 不能为空；候选特征：%s" % "、".join(_candidate_features(doc)))
    feat = sw_com.find_feature(doc, name)
    if feat is None:
        raise sw_com.SwError(
            "SELECT_FAILED：找不到草图 %s；候选特征：%s" % (name, "、".join(_candidate_features(doc))))
    kind = _feature_type(feat)
    if kind and kind not in _SKETCH_FEATURE_TYPES:
        raise sw_com.SwError(
            "SELECT_FAILED：%s 不是草图（类型 %s）；候选特征：%s"
            % (name, kind, "、".join(_candidate_features(doc))))
    return feat


def _sketch_object(doc, sketch_name):
    feat = _find_sketch_feature(doc, sketch_name)
    try:
        sketch = _val(feat, "GetSpecificFeature2")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("SELECT_FAILED：读不到草图 %s 的对象（%s）" % (sketch_name, exc)) from exc
    if sketch is None:
        raise sw_com.SwError("SELECT_FAILED：草图 %s 的 GetSpecificFeature2 为空" % sketch_name)
    return feat, sketch


def _sketch_segments(sketch):
    try:
        return list(_val(sketch, "GetSketchSegments") or [])
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("SELECT_FAILED：枚举草图段失败（%s）" % exc) from exc


def _sketch_contours(sketch):
    try:
        return list(_val(sketch, "GetSketchContours") or [])
    except Exception:  # noqa: BLE001
        return []


def _seg_name(seg):
    try:
        return str(_val(seg, "GetName") or "")
    except Exception:  # noqa: BLE001
        return ""


def _seg_type(seg):
    try:
        return int(_val(seg, "GetType"))
    except Exception:  # noqa: BLE001
        return -1


def _point_raw(obj):
    """把 API 返回的 tuple / MathPoint 统一成米制 [x,y,z]。"""
    if obj is None:
        return None
    try:
        if isinstance(obj, (tuple, list)):
            vals = [float(v) for v in list(obj)[:3]]
        else:
            vals = [float(_val(obj, "X")), float(_val(obj, "Y")), float(_val(obj, "Z"))]
    except Exception:  # noqa: BLE001
        return None
    return vals if len(vals) == 3 else None


def _seg_point_mm(seg):
    """取一个靠近/落在草图段上的点（草图坐标，mm）。"""
    start = _point_raw(_val(seg, "GetStartPoint"))
    end = _point_raw(_val(seg, "GetEndPoint"))
    if start is None and end is None:
        return None
    if start is None:
        start = end
    if end is None:
        end = start
    if _seg_type(seg) == 0:  # 直线取中点
        pt = [(start[i] + end[i]) * 0.5 for i in range(3)]
    else:  # 圆弧/圆/样条：起点就在曲线上
        pt = start
    return [pt[0] / sw_com.MM, pt[1] / sw_com.MM, pt[2] / sw_com.MM]


def _sketch_to_model_raw(feat, pt_mm):
    """草图坐标(mm) → 模型坐标(米)。ModelToSketchTransform 是模型→草图。"""
    try:
        sketch = _val(feat, "GetSpecificFeature2")
        mat = _val(sketch, "ModelToSketchTransform")
        data = [float(v) for v in (_val(mat, "ArrayData") or [])]
    except Exception:  # noqa: BLE001
        data = []
    if len(data) < 12:
        return [float(pt_mm[0]) * sw_com.MM, float(pt_mm[1]) * sw_com.MM, float(pt_mm[2]) * sw_com.MM]
    a = [[data[0], data[3], data[6]],
         [data[1], data[4], data[7]],
         [data[2], data[5], data[8]]]
    t = [data[9], data[10], data[11]]
    p = [float(pt_mm[0]) * sw_com.MM, float(pt_mm[1]) * sw_com.MM, float(pt_mm[2]) * sw_com.MM]
    # p_sketch = A * p_model + t；A 正交，p_model = A^T * (p_sketch - t)
    return [sum(a[r][c] * (p[r] - t[r]) for r in range(3)) for c in range(3)]


def _select_count(doc):
    try:
        return int(_val(doc.SelectionManager, "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _selection_mark(doc, index):
    """读第 index（1 基）个已选对象的 mark；兼容 1 参/2 参签名。"""
    sm = doc.SelectionManager
    for args in ((int(index),), (int(index), -1)):
        try:
            return int(_val(sm, "GetSelectedObjectMark", *args))
        except Exception:  # noqa: BLE001
            continue
    return -1


def _retag_selection_item(doc, index, mark):
    """把已选对象改到指定 mark；SW2024 的 SetSelectedObjectMark 正常返回 True。"""
    sm = doc.SelectionManager
    for action in (0, 1, 2):
        try:
            _val(sm, "SetSelectedObjectMark", int(index), int(mark), int(action))
        except Exception:  # noqa: BLE001
            continue
        if _selection_mark(doc, index) == int(mark):
            return True
    return False


def _select_id(doc, name, kind, x, y, z, append, mark):
    try:
        return bool(doc.Extension.SelectByID2(
            str(name), str(kind), float(x), float(y), float(z),
            bool(append), int(mark), sw_com.empty_dispatch(), 0))
    except Exception:  # noqa: BLE001
        return False


def _segments_brief(sketch, limit=30):
    out = []
    for seg in _sketch_segments(sketch)[:limit]:
        name = _seg_name(seg)
        if name:
            out.append("%s(type=%s)" % (name, _seg_type(seg)))
    return out


def _contours_brief(sketch, limit=20):
    out = []
    for idx, contour in enumerate(_sketch_contours(sketch)[:limit], start=1):
        closed = _bool(contour, "IsClosed")
        try:
            count = int(_val(contour, "GetSketchSegmentsCount") or 0)
        except Exception:  # noqa: BLE001
            count = 0
        out.append("#%d(%s,%d段)" % (idx, "闭" if closed else "开", count))
    return out


def contour_segment_names(doc, sketch_name, index):
    """按 1 基索引读取草图子轮廓包含的段名（供需要选择组的 op 转换）。

    2026-12-25 SW2025 实机：圆形轮廓扫描的路径框是「闭合组」，底层要
    SELOBJGROUP 生成的选择组（type=155）；多轮廓草图里 IContour.Select
    （type=96）虽然 SelectionManager 显示选中的是目标段，但
    InsertSweepSurface3 会静默用第一个轮廓。此处只做只读拆名，
    由调用方交给 sketch_group 选择器成组。
    """
    sketch_name = str(sketch_name or "").strip()
    feat, sketch = _sketch_object(doc, sketch_name)
    contours = _sketch_contours(sketch)
    if not contours:
        raise sw_com.SwError(
            "SELECT_FAILED：草图 %s 没有可用轮廓；候选段：%s"
            % (sketch_name, "、".join(_segments_brief(sketch))))
    try:
        idx = int(index)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：sketch_contour.index 必须是 1 基整数") from exc
    if idx < 1 or idx > len(contours):
        raise sw_com.SwError(
            "SELECT_FAILED：草图 %s 只有 %d 个子轮廓，索引 %d 越界；候选轮廓：%s"
            % (sketch_name, len(contours), idx, "、".join(_contours_brief(sketch))))
    contour = contours[idx - 1]
    try:
        csegs = list(_val(contour, "GetSketchSegments") or [])
    except Exception:  # noqa: BLE001
        csegs = []
    names = [_seg_name(s) for s in csegs if _seg_name(s)]
    if not names:
        raise sw_com.SwError(
            "SELECT_FAILED：草图 %s 子轮廓 #%d 没有可读段；候选段：%s"
            % (sketch_name, idx, "、".join(_segments_brief(sketch))))
    return names


def _select_feature(doc, name, mark, append):
    feat = sw_com.find_feature(doc, name)
    if feat is not None:
        try:
            if bool(feat.Select2(bool(append), int(mark))):
                return True, "FEATURE"
        except Exception:  # noqa: BLE001
            pass
    for kind in ("SKETCH", "PLANE", "REFERENCECURVES"):
        if _select_id(doc, name, kind, 0.0, 0.0, 0.0, append, mark):
            return True, kind
    return False, ""


def _candidate_segments_cache(segments):
    return ["%s(type=%s)" % (_seg_name(s), _seg_type(s)) for s in segments[:30]]


def _select_segment_by_id(doc, sketch_name, seg, append, mark):
    name = _seg_name(seg)
    if not name:
        return False
    full = "%s@%s" % (name, sketch_name)
    pt = _seg_point_mm(seg)
    if pt is None:
        return False
    feat = _find_sketch_feature(doc, sketch_name)
    x, y, z = _sketch_to_model_raw(feat, pt)
    return _select_id(doc, full, "EXTSKETCHSEGMENT", x, y, z, append, mark)


def _prime_contour_selection(doc, contour, mark=1):
    """让 SelectionManager 先认一次轮廓段组，再选 IContour。

    SW2024 SP0.1 实机（2026-12-25）：新画的草图第一次直接
    IContour.Select(False, mark) 选出的类型 96 对象交给 InsertFillSurface2
    会返回空特征（虽然同时会生成 草图N<x> 派生草图）；先把这张轮廓的段
    用 Select2 + SELOBJGROUP 成组、清选择，再 IContour.Select，填充曲面
    才稳定成功。仅作为 sketch_contour 选择前的预热，不改几何。
    """
    try:
        csegs = list(_val(contour, "GetSketchSegments") or [])
        if not csegs:
            return False
        sw_com._clear_selection(doc)
        # 实机（2026-12-25）：SELOBJGROUP 只在“段 mark=1 + 成组 mark=1”时返回 True，
        # 传 2/4 会失败并留下未成组段；这里固定用 mark=1 预热即可。
        for i, seg in enumerate(csegs):
            try:
                seg.Select2(i > 0, 1)
            except Exception:  # noqa: BLE001
                pass
        _select_id(doc, "Unknown", "SELOBJGROUP", 0.0, 0.0, 0.0, True, 1)
        sw_com._clear_selection(doc)
        return True
    except Exception:  # noqa: BLE001
        try:
            sw_com._clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass
        return False


def _edge_endpoints_m(edge):
    try:
        pr = _val(edge, "GetCurveParams2")
        return ([float(pr[0]), float(pr[1]), float(pr[2])],
                [float(pr[3]), float(pr[4]), float(pr[5])])
    except Exception:  # noqa: BLE001
        return None


def _point_segment_dist_m(p, a, b):
    ab = [b[i] - a[i] for i in range(3)]
    den = sum(v * v for v in ab)
    if den <= 1e-18:
        return math.sqrt(sum((p[i] - a[i]) ** 2 for i in range(3)))
    t = sum((p[i] - a[i]) * ab[i] for i in range(3)) / den
    t = max(0.0, min(1.0, t))
    q = [a[i] + t * ab[i] for i in range(3)]
    return math.sqrt(sum((p[i] - q[i]) ** 2 for i in range(3)))


def _edge_polyline_m(edge, samples=24):
    """取边真实曲线上的采样点（米）；圆弧按弦长近似误差 <0.1 mm。"""
    ep = _edge_endpoints_m(edge)
    if not ep:
        return None
    try:
        pr = _val(edge, "GetCurveParams2")
        t0, t1 = float(pr[6]), float(pr[7])
        curve = _val(edge, "GetCurve")
        pts = []
        for i in range(samples + 1):
            t = t0 + (t1 - t0) * i / float(samples)
            q = _val(curve, "Evaluate2", t, 0)
            pts.append([float(q[0]), float(q[1]), float(q[2])])
        if len(pts) >= 2 and all(math.isfinite(v) for p in pts for v in p):
            return pts
    except Exception:  # noqa: BLE001
        pass
    return [ep[0], ep[1]]


def _point_polyline_dist_m(p, pts):
    return min(_point_segment_dist_m(p, pts[i], pts[i + 1])
               for i in range(len(pts) - 1))


def _nearest_edges_by_point(doc, point_m, limit=4):
    """按点到真实曲线的距离返回最近的若干条边（升序）。

    2026-12-26：边界曲面在复杂曲面件上偶发按点选边失手，报“候选edge：（无）”
    没有任何可救信息。这里同时保留最近距离和曲线中点坐标，失败时能把候选边
    打出来，便于调用方校正点或判断是不是激活/枚举闪烁。
    """
    best = []
    seq = 0
    for typ in (1, 0):
        try:
            bodies = _val(doc, "GetBodies2", typ, True) or []
        except Exception:  # noqa: BLE001
            bodies = []
        for body in bodies:
            try:
                edges = _val(body, "GetEdges") or []
            except Exception:  # noqa: BLE001
                edges = []
            for edge in edges:
                pts = _edge_polyline_m(edge)
                if not pts:
                    continue
                d = _point_polyline_dist_m(point_m, pts)
                seq += 1
                best.append((d, seq, edge, pts))
                if len(best) > max(1, int(limit)):
                    best.sort(key=lambda row: (row[0], row[1]))
                    best = best[:max(1, int(limit))]
    best.sort(key=lambda row: (row[0], row[1]))
    return best[:max(1, int(limit))]


def _edge_candidates_brief(cands):
    out = []
    for dist, _seq, _edge, pts in cands:
        mid = pts[len(pts) // 2]
        out.append("距%.2fmm@[%.1f,%.1f,%.1f]mm" % (
            dist / sw_com.MM,
            mid[0] / sw_com.MM, mid[1] / sw_com.MM, mid[2] / sw_com.MM))
    return "、".join(out) if out else "（无）"


def _find_edge_by_point(doc, point_m, tol_mm=0.8):
    """按点找边：用真实曲线采样点距离（不能用首尾弦，圆弧中点在弦外）。"""
    tol = tol_mm * sw_com.MM
    cands = _nearest_edges_by_point(doc, point_m, limit=1)
    if cands and cands[0][0] <= tol:
        return cands[0][2]
    return None


def _select_edge_direct(doc, edge, mark, append):
    try:
        sm = doc.SelectionManager
        sd = _val(sm, "CreateSelectData")
        if sd is None:
            return False
        sd.Mark = int(mark or 0)
        return bool(_val(edge, "Select4", bool(append), sd))
    except Exception:  # noqa: BLE001
        return False


def select(doc, selector, mark=0, append=False, default_kind="feature",
           allow_id_fallback=True, allow_group_fallback=True,
           allow_seg_fallback=True):
    """按统一语义选择器选中一个对象，返回 dict；失败抛 SwError。"""
    if doc is None:
        raise sw_com.SwError("BAD_REQUEST：select 需要显式 doc")
    kind, raw = _kind_of(selector)
    if kind in ("", "auto"):
        kind = str(default_kind or "feature")
    if isinstance(raw, str):
        name = raw
        if kind in ("sketch_segment", "sketch_contour", "sketch_group") and "@" in name:
            seg_name, sketch_name = name.split("@", 1)
            raw = {"kind": kind, "name": seg_name, "sketch": sketch_name}
        else:
            raw = {"kind": kind, "name": name}
    if not isinstance(raw, dict):
        raise sw_com.SwError("BAD_REQUEST：选择器必须可解析为对象")

    if kind in ("feature", "sketch"):
        name = str(raw.get("name") or "").strip()
        ok, via = _select_feature(doc, name, mark, append)
        if not ok:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中特征 %s（mark=%s）；候选特征：%s"
                % (name, mark, "、".join(_candidate_features(doc))))
        return {"kind": kind, "name": name, "mark": int(mark), "via": via,
                "label": name}

    if kind == "sketch_segment":
        full = str(raw.get("name") or "").strip()
        sketch_name = str(raw.get("sketch") or "").strip()
        if not sketch_name and "@" in full:
            full, sketch_name = full.split("@", 1)
        feat, sketch = _sketch_object(doc, sketch_name)
        segments = _sketch_segments(sketch)
        seg = _find_segment_simple(doc, sketch_name, segments, full)
        seg_name = _seg_name(seg)
        ok = False
        via = ""
        if allow_id_fallback:
            ok = _select_segment_by_id(doc, sketch_name, seg, append, mark)
            via = "EXTSKETCHSEGMENT" if ok else ""
        if not ok and allow_seg_fallback:
            try:
                ok = bool(seg.Select2(bool(append), int(mark)))
                via = "SketchSegment.Select2" if ok else ""
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中草图段 %s@%s（mark=%s）；候选段：%s"
                % (seg_name, sketch_name, mark, "、".join(_candidate_segments_cache(segments))))
        return {"kind": kind, "name": seg_name, "sketch": sketch_name,
                "mark": int(mark), "via": via,
                "label": "%s@%s" % (seg_name, sketch_name)}

    if kind == "sketch_group":
        sketch_name = str(raw.get("sketch") or "").strip()
        if not sketch_name:
            raise sw_com.SwError("BAD_REQUEST：sketch_group 需要 sketch 名")
        feat, sketch = _sketch_object(doc, sketch_name)
        segments = _sketch_segments(sketch)
        wanted = raw.get("segments") or raw.get("names") or []
        if isinstance(wanted, str):
            wanted = [wanted]
        if not wanted:
            raise sw_com.SwError(
                "BAD_REQUEST：sketch_group 需要 segments 数组；候选段：%s"
                % "、".join(_candidate_segments_cache(segments)))
        picked = []
        # SW2024 SP0.1 实机：SELOBJGROUP 只有在“段先按 mark=1 选中、成组也传 mark=1”
        # 时才成功（返回 True，并生成 type=155 的选择组对象）；若段或成组直接传 2/4
        # 会返回 False 甚至把 SW 留在脏选择集。成组后用 SetSelectedObjectMark 改到
        # 目标 mark，就能把选择组作为引导线（mark=2）使用。
        for idx, item in enumerate(wanted):
            seg = _find_segment_simple(doc, sketch_name, segments, item)
            try:
                ok = bool(seg.Select2(bool(append) if idx == 0 else True, 1))
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                raise sw_com.SwError(
                    "SELECT_FAILED：选择组里选不中段 %s@%s（mark=1）；候选段：%s"
                    % (item, sketch_name, "、".join(_candidate_segments_cache(segments))))
            picked.append(_seg_name(seg))
        ok = _select_id(doc, "Unknown", "SELOBJGROUP", 0.0, 0.0, 0.0, True, 1)
        if not ok:
            raise sw_com.SwError(
                "SELECT_FAILED：段已选但 SELOBJGROUP 成组失败（草图 %s，段 %s，成组 mark=1）"
                % (sketch_name, "、".join(picked)))
        group_index = _select_count(doc)
        target_mark = int(mark)
        if group_index > 0 and target_mark and target_mark != 1:
            if not _retag_selection_item(doc, group_index, target_mark):
                raise sw_com.SwError(
                    "SELECT_FAILED：选择组已成组但改 mark 失败（草图 %s，段 %s，目标 mark=%s）"
                    % (sketch_name, "、".join(picked), mark))
        return {"kind": kind, "name": str(raw.get("name") or ""),
                "sketch": sketch_name, "segments": picked,
                "mark": target_mark, "via": "SELOBJGROUP",
                "label": "%s[%s]" % (raw.get("name") or "选择组", "、".join(picked))}

    if kind == "sketch_contour":
        sketch_name = str(raw.get("sketch") or "").strip()
        feat, sketch = _sketch_object(doc, sketch_name)
        contours = _sketch_contours(sketch)
        if not contours:
            raise sw_com.SwError(
                "SELECT_FAILED：草图 %s 没有可用轮廓；候选段：%s"
                % (sketch_name, "、".join(_segments_brief(sketch))))
        idx = raw.get("index", raw.get("contour", 1))
        try:
            idx = int(idx)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：sketch_contour.index 必须是 1 基整数") from exc
        if idx < 1 or idx > len(contours):
            raise sw_com.SwError(
                "SELECT_FAILED：草图 %s 只有 %d 个子轮廓，索引 %d 越界；候选轮廓：%s"
                % (sketch_name, len(contours), idx, "、".join(_contours_brief(sketch))))
        contour = contours[idx - 1]
        csegs = []
        try:
            csegs = list(_val(contour, "GetSketchSegments") or [])
        except Exception:  # noqa: BLE001
            csegs = []
        if raw.get("point") is not None:
            point_mm = [float(v) for v in list(raw.get("point"))[:3]]
            if len(point_mm) < 2:
                raise sw_com.SwError("BAD_REQUEST：sketch_contour.point 至少给 [x,y] mm")
            while len(point_mm) < 3:
                point_mm.append(0.0)
        else:
            if not csegs:
                raise sw_com.SwError("SELECT_FAILED：草图 %s 子轮廓 #%d 没有可读段" % (sketch_name, idx))
            point_mm = _seg_point_mm(csegs[0])
        x, y, z = _sketch_to_model_raw(feat, point_mm)
        ok = False
        via = ""
        # IContour.Select(append, mark) 在 SW2024 实机可用（选择类型 96），
        # 比 SelectByID2("SKETCHCONTOUR") 稳，优先走它。
        try:
            if not append:
                _prime_contour_selection(doc, contour, mark)
            if bool(contour.Select(bool(append), int(mark))):
                ok = True
                via = "CONTOUR.SELECT"
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            try:
                doc.SelectionManager.EnableContourSelection = True
                ok = _select_id(doc, sketch_name, "SKETCHCONTOUR", x, y, z, append, mark)
                if ok:
                    via = "SKETCHCONTOUR"
            finally:
                try:
                    doc.SelectionManager.EnableContourSelection = False
                except Exception:  # noqa: BLE001
                    pass
        if ok:
            return {"kind": kind, "sketch": sketch_name, "index": idx,
                    "closed": _bool(contour, "IsClosed"),
                    "mark": int(mark), "via": via,
                    "label": "%s#轮廓%d" % (sketch_name, idx)}
        if allow_group_fallback and csegs:
            # 开放轮廓不能直接走 SKETCHCONTOUR 时，退化为同 mark 的选择组
            names = [_seg_name(s) for s in csegs if _seg_name(s)]
            group_sel = {"kind": "sketch_group", "sketch": sketch_name,
                         "segments": names, "name": "轮廓%d" % idx}
            return select(doc, group_sel, mark=mark, append=append,
                          default_kind="sketch_group", allow_id_fallback=False,
                          allow_group_fallback=False)
        raise sw_com.SwError(
            "SELECT_FAILED：选不中草图 %s 子轮廓 #%d（点 %s mm，mark=%s）；"
            "候选轮廓：%s；候选段：%s"
            % (sketch_name, idx, point_mm, mark, "、".join(_contours_brief(sketch)),
               "、".join(_segments_brief(sketch))))

    if kind in ("surface_body", "edge", "face"):
        name = str(raw.get("name") or "").strip()
        point = raw.get("point")
        if kind in ("edge", "face") and not name and point is None:
            raise sw_com.SwError(
                "BAD_REQUEST：%s 选择器需要 name 或 point [x,y,z] mm（边/面通常按点选）" % kind)
        if point is not None:
            vals = [float(v) for v in list(point)[:3]]
            while len(vals) < 3:
                vals.append(0.0)
            x, y, z = [v * sw_com.MM for v in vals]
        else:
            x = y = z = 0.0
        kind_map = {"surface_body": ("SURFACEBODY", "SURFACEBODYFEATURE"),
                    "edge": ("EDGE",), "face": ("FACE",)}
        before_count = _select_count(doc)
        ok = False
        via = kind.upper()
        # 按点选边优先走几何匹配 + Edge.Select4：SelectByID2 走视口拾取，遮挡/投影
        # 重叠时可能返回 True 却选到别的边或重复选中（2026-12-25 实机踩到）。
        if kind == "edge" and point is not None:
            edge = _find_edge_by_point(doc, [x, y, z])
            direct_ok = False
            if edge is not None:
                direct_ok = _select_edge_direct(doc, edge, mark, append)
            if direct_ok:
                ok = _select_count(doc) > before_count if append else _select_count(doc) >= 1
                if ok:
                    via = "EDGE.Select4"
            if not direct_ok:
                # 刚做过镜像/删除面的曲面件偶发枚举不到边；重新激活后最多再扫一次。
                try:
                    sw_com._activate_doc(doc)
                except Exception:  # noqa: BLE001
                    pass
                edge = _find_edge_by_point(doc, [x, y, z])
                if edge is not None and _select_edge_direct(doc, edge, mark, append):
                    ok = _select_count(doc) > before_count if append else _select_count(doc) >= 1
                    if ok:
                        via = "EDGE.Select4.recheck"
        if not ok:
            for api_kind in kind_map[kind]:
                ok = _select_id(doc, name, api_kind, x, y, z, append, mark)
                if ok:
                    break
        # 有些版本返回 False 但选择集计数已变，用计数兜底
        if not ok and _select_count(doc) > before_count:
            ok = True
        if not ok:
            cand = []
            cand_text = ""
            if kind == "surface_body":
                try:
                    for body in (_val(doc, "GetBodies2", 1, True) or []):
                        try:
                            cand.append(str(_val(body, "Name")))
                        except Exception:  # noqa: BLE001
                            pass
                except Exception:  # noqa: BLE001
                    pass
            elif kind == "edge" and point is not None:
                try:
                    cand_text = _edge_candidates_brief(
                        _nearest_edges_by_point(doc, [x, y, z], limit=3))
                except Exception:  # noqa: BLE001
                    cand_text = ""
            raise sw_com.SwError(
                "SELECT_FAILED：选不中 %s%s（mark=%s）；候选%s：%s"
                % (kind, (" %s" % name) if name else "", mark, kind,
                   cand_text or ("、".join(cand) if cand else "（无）")))
        return {"kind": kind, "name": name or kind, "mark": int(mark),
                "via": via, "label": name or kind}

    raise sw_com.SwError(
        "BAD_REQUEST：不支持的选择器类型 %s；可用 feature/sketch/sketch_segment/"
        "sketch_contour/sketch_group/surface_body/edge/face" % kind)


def _find_segment_simple(doc, sketch_name, segments, needle):
    needle = str(needle or "").strip()
    if "@" in needle:
        needle = needle.split("@", 1)[0]
    if not needle:
        raise sw_com.SwError(
            "SELECT_FAILED：草图 %s 的段名不能为空；候选段：%s"
            % (sketch_name, "、".join(_candidate_segments_cache(segments))))
    for seg in segments:
        if _seg_name(seg) == needle:
            return seg
    low = needle.lower()
    for seg in segments:
        if _seg_name(seg).strip().lower() == low:
            return seg
    raise sw_com.SwError(
        "SELECT_FAILED：草图 %s 找不到段 %s；候选段：%s"
        % (sketch_name, needle, "、".join(_candidate_segments_cache(segments))))


def label_of(selector):
    if isinstance(selector, str):
        return selector
    if isinstance(selector, dict):
        kind = str(selector.get("kind") or selector.get("type") or "feature")
        if kind == "sketch_group":
            return "%s[%s]" % (selector.get("name") or "选择组",
                               "、".join(str(s) for s in (selector.get("segments") or [])))
        if kind == "sketch_contour":
            return "%s#轮廓%s" % (selector.get("sketch") or "?", selector.get("index", 1))
        if kind == "sketch_segment":
            n = selector.get("name") or ""
            s = selector.get("sketch") or ""
            return ("%s@%s" % (n, s)) if s and "@" not in str(n) else str(n)
        return str(selector.get("name") or kind)
    return str(selector)


def describe_selection(doc):
    """回读当前选择集（数量/类型/mark），排查选择问题时放进回包。"""
    try:
        sm = doc.SelectionManager
        count = int(_val(sm, "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        return {"count": -1, "items": []}
    items = []
    for i in range(1, count + 1):
        item = {"index": i}
        for key, call in (("type", ("GetSelectedObjectType3", i, -1)),
                          ("mark", ("GetSelectedObjectMark", i))):
            try:
                item[key] = _val(sm, *call)
            except Exception:  # noqa: BLE001
                if key == "mark":
                    item[key] = _selection_mark(doc, i)
        items.append(item)
    return {"count": count, "items": items}