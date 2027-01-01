# -*- coding: utf-8 -*-
"""sketch_offset 编排实现（从 ops_sketch.py 拆出，保持入口与行为不变）。"""


def _offset_options(args, sw_com):
    """读取并校验等距参数，返回统一后的选项。"""
    dist_raw = args.get("distance", args.get("distance_mm"))
    if dist_raw in (None, ""):
        raise sw_com.SwError("BAD_REQUEST：缺少 distance（等距距离 mm）")
    try:
        distance = float(dist_raw)
    except Exception:
        raise sw_com.SwError("BAD_REQUEST：distance 要是数字（mm）")
    if abs(distance) < 1e-9:
        raise sw_com.SwError("BAD_REQUEST：distance 不能为 0")
    if bool(args.get("flip", False)):
        distance = -distance

    try:
        cap = int(args.get("cap", 0))
    except Exception:
        raise sw_com.SwError("BAD_REQUEST：cap 只认 0（不封口）/ 1（圆弧帽）/ 2（直线帽）")
    if cap not in (0, 1, 2):
        raise sw_com.SwError("BAD_REQUEST：cap 只认 0（不封口）/ 1（圆弧帽）/ 2（直线帽）")
    return {
        "distance": distance,
        "both": bool(args.get("both", False)),
        "chain": bool(args.get("chain", True)),
        "cap": cap,
        "make_const": bool(args.get("make_construction", False)),
        "add_dims": bool(args.get("add_dimensions", False)),
    }


def _select_offset_targets(args, segs, is_construction, sw_com):
    """按 segments 序号或全部非构造线挑出要等距的图元。"""
    wanted = args.get("segments")
    if not wanted:
        targets = [s for s in segs if not is_construction(s)]
    else:
        if not isinstance(wanted, (list, tuple)):
            raise sw_com.SwError("BAD_REQUEST：segments 要给 1 起的序号数组")
        idxs = []
        for item in wanted:
            if isinstance(item, int) or (isinstance(item, str) and item.strip().isdigit()):
                i = int(item)
                if not 1 <= i <= len(segs):
                    raise sw_com.SwError(
                        "BAD_REQUEST：segments 序号 %s 超出 1..%d" % (item, len(segs)))
                idxs.append(i)
            else:
                raise sw_com.SwError("BAD_REQUEST：segments 只认 1 起的序号（草图段没有稳定名字）")
        if not idxs:
            raise sw_com.SwError("BAD_REQUEST：segments 是空的")
        targets = [segs[i - 1] for i in idxs]
    if not targets:
        raise sw_com.SwError("NO_ENTITY：草图里只有构造线，没有可等距的图元（用 segments 指定序号）")
    return targets


def run(args, *,
        MM, _active_sketch, _enter_existing, _guard_editing, _is_construction,
        _last_feature_name, _leave_if_editing, _new_edit_guard, _segments, _select_seg,
        _sketch_name, _sw, _target_doc, _total_length_mm, sw_com, time,
    ):
    """sketch_offset 主体；依赖由 ops_sketch.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    sm = doc.SketchManager
    opts = _offset_options(args, sw_com)
    distance = opts["distance"]
    both = opts["both"]
    chain = opts["chain"]
    cap = opts["cap"]
    make_const = opts["make_const"]
    add_dims = opts["add_dims"]

    active = _active_sketch(sm)
    was_editing = active is not None
    sketched = active
    entered = False
    last_before = _last_feature_name(doc)
    guard = _new_edit_guard("sketch_offset")

    try:
        if not was_editing:
            name = str(args.get("sketch") or "").strip()
            if not name:
                raise sw_com.SwError("NO_TARGET：当前不在草图编辑态，给 sketch（草图名）")
            sketched = _enter_existing(doc, sm, name)
            entered = True

        sketched = _guard_editing(doc, sm, sketched, guard, "start")
        segs = _segments(sketched)
        if not segs:
            raise sw_com.SwError("NO_SKETCH：草图里没有图元，没东西可等距")

        targets = _select_offset_targets(args, segs, _is_construction, sw_com)
        sketched = _guard_editing(doc, sm, sketched, guard, "beforeSelect")
        doc.ClearSelection2(True)
        picked = sum(1 for s in targets if _select_seg(s, True))
        if picked <= 0:
            raise sw_com.SwError("SELECT_FAILED：要等距的图元一个都没选中")

        before = len(segs)
        len_before = _total_length_mm(segs)
        try:
            rv = bool(sm.SketchOffset2(distance * MM, both, chain, cap, int(make_const), add_dims))
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("COM_ERROR：SketchOffset2 调用失败（%s）" % exc)
        time.sleep(0.15)
        sketched = _guard_editing(doc, sm, sketched, guard, "afterOffset")
        after_segs = _segments(sketched)
        after = len(after_segs)
        added = after - before
        if added <= 0:
            raise sw_com.SwError(
                "OFFSET_EMPTY：SketchOffset2 返回 %s 但草图段数没变（%d）。%s"
                % (rv, before,
                   "可能距离过大导致退化/自交，或方向不对" if rv
                   else "SW 没接受这次选择集（空选时它也返回 False）"))

        sk_name = _sketch_name(sketched, args.get("sketch"))
        len_after = _total_length_mm(after_segs)
        keep_editing = was_editing if args.get("edit") is None else bool(args.get("edit"))
        if not keep_editing:
            _leave_if_editing(sm)
        still = _active_sketch(sm) is not None
        return {
            "op": "sketch_offset",
            "sketch": sk_name,
            "distance": round(distance, 4),
            "both": both,
            "chain": chain,
            "cap": cap,
            "makeConstruction": make_const,
            "addDimensions": add_dims,
            "sourceSegments": picked,
            "segmentsBefore": before,
            "segmentsAfter": after,
            "added": added,
            "lengthBeforeMm": len_before,
            "lengthAfterMm": len_after,
            "enteredSketch": entered,
            "stillEditing": still,
            "editGuard": guard,
        }
    except Exception:
        if not was_editing:
            _leave_if_editing(sm)
        raise
