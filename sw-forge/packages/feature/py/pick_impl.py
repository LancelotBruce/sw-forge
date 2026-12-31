# -*- coding: utf-8 -*-
"""feat_pick 编排实现（从 ops_feature.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _RAY_CONVENTION, _all_body_edges, _clear_selection, _edge_ray_tolerance, _find_face,
        _nearby_edge_candidates, _pick_edges_by_ray, _ray_direction_hint, _ray_top_tolerance,
        _select_face, _sw, _target_doc, sw_com,):
    """feat_pick 主体；依赖由 ops_feature.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    _clear_selection(doc)

    # 多面选择（2026-12-13 新增）：faces=[{point_mm,normal}, ...]。
    # 第一张不追加、其余 append，最后一次性交给抽壳/拔模这类"要移除多个面"的特征。
    # 旧的单面调用（point_mm / normal）行为完全不变；2026-12-25 T31 起按点到面
    # 最近距离 + 容差选面，回包附 distance_mm / closest_point_mm / candidates。
    many = args.get("faces")
    if isinstance(many, list) and many:
        picked = []
        for idx, spec in enumerate(many, start=1):
            if not isinstance(spec, dict):
                raise sw_com.SwError("BAD_REQUEST：faces 每一项必须是 {point_mm,normal}")
            tol = spec.get("tolerance_mm", args.get("tolerance_mm"))
            info, err = _find_face(doc, spec.get("point_mm"), spec.get("normal"), tolerance_mm=tol)
            if err:
                raise sw_com.SwError("第 %d 张面：%s" % (idx, err))
            face = info["face"] if isinstance(info, dict) else info
            if not _select_face(face, append=(idx > 1)):
                raise sw_com.SwError("SELECT_FAILED：第 %d 张面选不中" % idx)
            item = {
                "center_mm": info.get("center_mm") if isinstance(info, dict) else None,
                "area_mm2": info.get("area_mm2") if isinstance(info, dict) else None,
                "normal": info.get("normal") if isinstance(info, dict) else None,
            }
            if isinstance(info, dict):
                for key in ("surface_type", "distance_mm", "closest_point_mm",
                            "in_tolerance", "candidates"):
                    if info.get(key) is not None:
                        item[key] = info[key]
            picked.append(item)
        return {
            "ok": True,
            "op": "pick_faces",
            "selected": len(picked),
            "faces": picked,
            "message": "已选中 %d 张面" % len(picked),
        }

    point_mm = args.get("point_mm")
    normal = args.get("normal")
    origin_mm = args.get("origin_mm")
    direction_mm = args.get("direction_mm")

    # 多边选择（2026-12-16 新增）：edges=[{origin_mm,direction_mm,radius_mm}, ...]。
    # 第一条射线不追加、其余 append，最后一次性交给倒角/圆角这类"要作用在多个边"的特征。
    # 旧的单射线调用（origin_mm + direction_mm）行为不变。
    many_edges = args.get("edges")
    if isinstance(many_edges, list) and many_edges:
        edges = _all_body_edges(doc)
        if not edges:
            raise sw_com.SwError("NO_EDGE：活动文档里没有可枚举的边")
        _clear_selection(doc)
        picked = []
        edge_selections = []
        top_tol = _ray_top_tolerance(args, allow_radius_legacy=True, allow_tolerance=False)
        for idx, spec in enumerate(many_edges, start=1):
            if not isinstance(spec, dict):
                raise sw_com.SwError("BAD_REQUEST：edges 每一项必须是 {origin_mm,direction_mm}")
            tol = _edge_ray_tolerance(spec, default=0.5, top=top_tol)
            origin = spec.get("origin_mm")
            direction = spec.get("direction_mm")
            got = _pick_edges_by_ray(
                doc, edges, origin, direction,
                radius_mm=tol,
                append=(idx > 1))
            item = {
                "index": idx,
                "mode": "ray",
                "origin_mm": origin,
                "direction_mm": direction,
                "rayRadiusMm": round(tol, 4),
                "selectedCount": got["count"],
                "selected": got["edges"],
                "candidates": _nearby_edge_candidates(edges, origin, tol),
            }
            hint = _ray_direction_hint(item)
            if hint:
                item["directionHint"] = hint
            edge_selections.append(item)
            picked.extend(got["edges"])
        return {
            "ok": True,
            "op": "pick_edges",
            "selected": len(picked),
            "edges": picked,
            "edgeSelections": edge_selections,
            "rayConvention": _RAY_CONVENTION,
            "message": ("%d 条射线共选中 %d 条边" % (len(many_edges), len(picked)))
                       if picked else "射线没打中边",
        }

    if origin_mm and direction_mm:
        # 选边：射线
        try:
            bodies = doc.GetBodies2(-1, False) or []
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("GET_BODIES_FAILED：%s" % exc)
        edges = []
        for body in bodies:
            try:
                body_edges = body.GetEdges() or []
            except Exception:  # noqa: BLE001
                continue
            edges.extend(body_edges)
        if not edges:
            raise sw_com.SwError("NO_EDGE：活动文档里没有可枚举的边")
        ray_tol = _edge_ray_tolerance({}, default=0.5,
                                       top=_ray_top_tolerance(args, allow_radius_legacy=True,
                                                              allow_tolerance=False))
        picked = _pick_edges_by_ray(doc, edges, origin_mm, direction_mm,
                                    radius_mm=ray_tol)
        count = picked["count"]
        hint_item = {
            "index": 1, "mode": "ray", "origin_mm": origin_mm,
            "direction_mm": direction_mm, "rayRadiusMm": round(ray_tol, 4),
            "selectedCount": count, "selected": picked["edges"],
            "candidates": _nearby_edge_candidates(edges, origin_mm, ray_tol) if not count else [],
        }
        out = {
            "ok": True,
            "op": "pick_edge",
            "selected": count,
            "edges": picked["edges"],
            "origin_mm": origin_mm,
            "direction_mm": direction_mm,
            "rayRadiusMm": round(ray_tol, 4),
            "rayConvention": _RAY_CONVENTION,
            "candidates": _nearby_edge_candidates(edges, origin_mm, ray_tol) if not count else [],
            "message": ("射线选中 %d 条边" % count) if count else "射线没打中边",
        }
        hint = _ray_direction_hint(hint_item)
        if hint:
            out["directionHint"] = hint
        return out

    # 选面
    face_info, err = _find_face(doc, point_mm, normal, tolerance_mm=args.get("tolerance_mm"))
    if err:
        raise sw_com.SwError(err)
    face = face_info["face"] if isinstance(face_info, dict) else face_info
    if not _select_face(face):
        raise sw_com.SwError("SELECT_FAILED：面找到了但选不中")
    face_out = {
        "box_mm": face_info.get("box_mm") if isinstance(face_info, dict) else None,
        "center_mm": face_info.get("center_mm") if isinstance(face_info, dict) else None,
        "area_mm2": face_info.get("area_mm2") if isinstance(face_info, dict) else None,
        "normal": face_info.get("normal") if isinstance(face_info, dict) else None,
    }
    if isinstance(face_info, dict):
        for key in ("surface_type", "distance_mm", "closest_point_mm",
                    "in_tolerance", "candidates"):
            if face_info.get(key) is not None:
                face_out[key] = face_info[key]
    msg = "面已选中"
    if isinstance(face_info, dict) and point_mm is not None and face_info.get("distance_mm") is not None:
        msg = "面已选中（距给定点 %.3f mm）" % float(face_info["distance_mm"])
    return {
        "ok": True,
        "op": "pick_face",
        "face": face_out,
        "message": msg,
    }
