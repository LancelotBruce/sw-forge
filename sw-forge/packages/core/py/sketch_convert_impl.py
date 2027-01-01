# -*- coding: utf-8 -*-
"""sketch_convert 编排实现（从 ops_sketch.py 拆出，保持入口与行为不变）。"""


def _convert_options(args, _points, sw_com):
    """解析 faces/edges 点列表与 loops 模式并校验组合。"""
    faces = _points(args.get("faces"), "faces")
    edges = _points(args.get("edges"), "edges")
    loops = str(args.get("loops") or "outer").strip().lower()
    if loops not in ("outer", "inner", "all"):
        raise sw_com.SwError("BAD_REQUEST：loops 只认 outer / inner / all")
    if not faces and not edges:
        raise sw_com.SwError("BAD_REQUEST：faces 或 edges 至少给一个（[x,y,z] mm 点列表）")
    if loops == "inner" and not faces:
        raise sw_com.SwError("BAD_REQUEST：loops=inner 要配合 faces（边没有内外环之分）")
    return faces, edges, loops


def _start_convert_sketch(doc, sm, args, *, _enter_existing, _pt, _start_new_on_face,
                          _start_new_on_plane, sw_com):
    """按 sketch / face_point_mm / plane 优先级进入或新建草图。"""
    sketch_arg = str(args.get("sketch") or "").strip()
    face_pt = args.get("face_point_mm")
    plane_arg = str(args.get("plane") or "").strip()
    if sketch_arg:
        return _enter_existing(doc, sm, sketch_arg), True, False, ""
    if face_pt not in (None, ""):
        pt = _pt(face_pt, "face_point_mm")
        sketched = _start_new_on_face(doc, sm, pt, args.get("face_normal"))
        return sketched, False, True, "face@(%.2f, %.2f, %.2f)" % (pt[0], pt[1], pt[2])
    if plane_arg:
        sketched, pn = _start_new_on_plane(doc, sm, plane_arg)
        return sketched, False, True, pn
    raise sw_com.SwError(
        "NO_TARGET：当前不在草图编辑态。给 sketch（已有草图名）/ plane（front/top/right/基准面名）/ "
        "face_point_mm（实体面上开草图）之一起头")


def _convert_loops(doc, sm, sketched, guard, faces, edges, loops, *,
                   _guard_editing, _pick_edges, _pick_faces, _use_edge, sw_com):
    """按 outer/inner/all 逐趟选面/边并调用 SketchUseEdge3，返回回执列表。"""
    calls = []
    if loops in ("outer", "all"):
        sketched = _guard_editing(doc, sm, sketched, guard, "outer:select")
        doc.ClearSelection2(True)
        pf, mf = _pick_faces(doc, faces)
        pe, me = _pick_edges(doc, edges, start_appended=bool(pf))
        if not pf and not pe:
            raise sw_com.SwError(
                "SELECT_FAILED：faces/edges 一个点都没选中（面点要落在实体面上、边点要落在边附近；"
                "草图编辑态下面点选只对与草图面平行/正对的面实测有效，垂直于草图面的面请改给 edges 逐边选）")
        rv = _use_edge(sm, False, False)
        calls.append({"innerLoops": False, "rv": rv, "faces": pf, "edges": pe,
                      "missedFaces": mf, "missedEdges": me})

    if loops in ("inner", "all") and faces:
        # 只转内环：实测 InnerLoops=True 只出内环（外环要在上一趟已转），必须重新选面
        sketched = _guard_editing(doc, sm, sketched, guard, "inner:select")
        doc.ClearSelection2(True)
        pf, mf = _pick_faces(doc, faces)
        if pf:
            rv = _use_edge(sm, False, True)
            calls.append({"innerLoops": True, "rv": rv, "faces": pf, "missedFaces": mf})
        elif loops == "inner":
            raise sw_com.SwError(
                "SELECT_FAILED：faces 一个点都没选中（面点要落在实体面上；草图编辑态下只对与草图面平行/正对的面实测有效）")
    return sketched, calls


def run(args, *,
        _active_sketch, _discard_new, _enter_existing, _guard_editing,
        _last_feature_name, _leave_if_editing, _new_edit_guard, _pick_edges,
        _pick_faces, _points, _pt, _segments, _sketch_name, _start_new_on_face,
        _start_new_on_plane, _sw, _target_doc, _total_length_mm, _use_edge, sw_com,
    ):
    """sketch_convert 主体；依赖由 ops_sketch.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    sm = doc.SketchManager
    faces, edges, loops = _convert_options(args, _points, sw_com)

    active = _active_sketch(sm)
    was_editing = active is not None
    sketched = active
    entered = created = False
    created_on = ""
    last_before = _last_feature_name(doc)
    guard = _new_edit_guard("sketch_convert")

    try:
        if not was_editing:
            sketched, entered, created, created_on = _start_convert_sketch(
                doc, sm, args,
                _enter_existing=_enter_existing,
                _pt=_pt,
                _start_new_on_face=_start_new_on_face,
                _start_new_on_plane=_start_new_on_plane,
                sw_com=sw_com,
            )

        sketched = _guard_editing(doc, sm, sketched, guard, "start")
        before = len(_segments(sketched))
        sketched, calls = _convert_loops(
            doc, sm, sketched, guard, faces, edges, loops,
            _guard_editing=_guard_editing,
            _pick_edges=_pick_edges,
            _pick_faces=_pick_faces,
            _use_edge=_use_edge,
            sw_com=sw_com,
        )

        sketched = _guard_editing(doc, sm, sketched, guard, "afterUseEdge")
        after_segs = _segments(sketched)
        after = len(after_segs)
        added = after - before
        if added <= 0:
            raise sw_com.SwError(
                "CONVERT_EMPTY：SketchUseEdge3 返回 %s 但草图段数没变（%d）。常见原因：面/边点选偏了、"
                "loops=inner 但该面没有内环、或面与草图面不平行（草图态下点选不到）。"
                % ([c.get("rv") for c in calls], before))

        sk_name = _sketch_name(sketched, args.get("sketch"))
        keep_editing = was_editing if args.get("edit") is None else bool(args.get("edit"))
        if not keep_editing:
            _leave_if_editing(sm)
            if created:
                got = _last_feature_name(doc)
                if got and got != last_before:
                    sk_name = got

        first = calls[0] if calls else {}
        still = _active_sketch(sm) is not None
        return {
            "op": "sketch_convert",
            "sketch": sk_name,
            "loops": loops,
            "facesPicked": first.get("faces", 0),
            "edgesPicked": first.get("edges", 0),
            "missedFaces": first.get("missedFaces", []),
            "missedEdges": first.get("missedEdges", []),
            "calls": calls,
            "segmentsBefore": before,
            "segmentsAfter": after,
            "added": added,
            "lengthAfterMm": _total_length_mm(after_segs),
            "enteredSketch": entered,
            "createdSketch": created,
            "createdOn": created_on,
            "stillEditing": still,
            "editGuard": guard,
        }
    except Exception:
        if not was_editing:
            _leave_if_editing(sm)
            if created:
                _discard_new(doc, last_before)
        raise
