# -*- coding: utf-8 -*-
"""list_edges 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def _list_edges_options(args, _list_bool, sw_com):
    """解析 kind/include_faces/body_index/limit/persist 开关。"""
    raw_kind = str(args.get("kind") or "edges").strip().lower()
    if raw_kind not in ("edge", "edges", "face", "faces", "both", "all"):
        raise sw_com.SwError("BAD_REQUEST：kind 只能是 edges/faces/both（收到 %r）" % raw_kind)
    want_edges = raw_kind in ("edge", "edges", "both", "all")
    want_faces = raw_kind in ("face", "faces", "both", "all")
    if _list_bool(args.get("include_faces"), False) or _list_bool(args.get("faces"), False):
        want_faces = True
    if not want_edges and not want_faces:
        want_edges = True

    body_filter = args.get("body_index")
    if body_filter in (None, ""):
        body_idx = None
    else:
        try:
            body_idx = int(body_filter)
        except Exception:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：body_index 必须是整数")
    limit = 0
    if args.get("limit") not in (None, ""):
        try:
            limit = int(args.get("limit"))
        except Exception:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：limit 必须是整数")
        if limit < 0:
            raise sw_com.SwError("BAD_REQUEST：limit 不能为负")
    want_persist = _list_bool(
        args.get("include_persist_ref", args.get("includePersistRef")), False)
    return want_edges, want_faces, body_idx, limit, want_persist


def _edge_info(doc, edge, ei, bi, index, want_persist, *,
               _edge_persist_ref_bytes, _encode_persist_ref, _enrich_edge_info, math):
    """整理单条边的枚举信息、持久引用与直线方向。"""
    info = {
        "kind": "edge",
        "index": index,
        "body_index": bi,
        "edge_index": ei,
    }
    _enrich_edge_info(edge, info)
    if want_persist:
        pref = _encode_persist_ref(_edge_persist_ref_bytes(doc, edge))
        if pref:
            info["persist_ref"] = pref
    if info.get("curve_type") == "line" and info.get("start_mm") and info.get("end_mm"):
        d = [info["end_mm"][i] - info["start_mm"][i] for i in range(3)]
        n = math.sqrt(sum(v * v for v in d))
        if n > 1e-12:
            info["direction"] = [round(v / n, 6) for v in d]
    return info


def run(args, *,
        _edge_persist_ref_bytes, _encode_persist_ref, _enrich_edge_info,
        _enrich_face_info, _list_bool, _probe_bodies, _sw, _target_doc, math, sw_com,
    ):
    """list_edges 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    want_edges, want_faces, body_idx, limit, want_persist = _list_edges_options(
        args, _list_bool, sw_com)
    bodies = _probe_bodies(doc)
    edges_out, faces_out, errors = [], [], []
    for bi, body in enumerate(bodies):
        if body_idx is not None and bi != body_idx:
            continue
        if want_edges:
            try:
                edges = list(sw_com._value(body, "GetEdges") or [])
            except Exception as exc:  # noqa: BLE001
                edges = []
                errors.append("体 %d 读取边线失败：%s" % (bi, exc))
            for ei, edge in enumerate(edges):
                edges_out.append(_edge_info(
                    doc, edge, ei, bi, len(edges_out), want_persist,
                    _edge_persist_ref_bytes=_edge_persist_ref_bytes,
                    _encode_persist_ref=_encode_persist_ref,
                    _enrich_edge_info=_enrich_edge_info,
                    math=math,
                ))
        if want_faces:
            try:
                faces = list(sw_com._value(body, "GetFaces") or [])
            except Exception as exc:  # noqa: BLE001
                faces = []
                errors.append("体 %d 读取面失败：%s" % (bi, exc))
            for fi, face in enumerate(faces):
                info = {
                    "kind": "face",
                    "index": len(faces_out),
                    "body_index": bi,
                    "face_index": fi,
                }
                _enrich_face_info(face, info)
                faces_out.append(info)
    out = {
        "ok": True,
        "op": "list_edges",
        "bodyCount": len(bodies),
        "edgeCount": len(edges_out),
        "faceCount": len(faces_out),
        "edges": edges_out[:limit] if limit else edges_out,
        "faces": faces_out[:limit] if limit else faces_out,
    }
    if limit:
        out["truncated"] = bool(len(edges_out) > limit or len(faces_out) > limit)
    if errors:
        out["errors"] = errors
    if not bodies:
        out["note"] = "活动文档没有可枚举的实体（确认是零件且有实体）"
    elif want_edges and not edges_out:
        out["note"] = "实体上没有可枚举的边线"
    return out
