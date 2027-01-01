# -*- coding: utf-8 -*-
"""sketch_mirror 编排实现（从 ops_sketch.py 拆出，保持入口与行为不变）。"""


def _mirror_axis(args, segs, constructions, _seg_name, sw_com):
    """解析 about：默认第一条构造线，或按 1 起序号/名称指定镜像线。"""
    about = args.get("about")
    if about in (None, ""):
        line = constructions[0]
        return line, "第 %d 条构造线（默认）" % (segs.index(line) + 1)
    if isinstance(about, int) or (isinstance(about, str) and about.isdigit()):
        idx = int(about) - 1
        if idx < 0 or idx >= len(segs):
            raise sw_com.SwError(
                "BAD_REQUEST：about 序号 %s 超出草图实体范围 1..%d" % (about, len(segs)))
        return segs[idx], "第 %s 条" % about
    picked = [s for s in segs if str(_seg_name(s)) == str(about)]
    if not picked:
        raise sw_com.SwError("NO_MIRROR_LINE：找不到名为 %r 的草图实体" % about)
    return picked[0], str(about)


def _mirror_targets(args, segs, _is_construction, _seg_name, sw_com):
    """解析 entities：按序号/名称匹配目标，缺省取全部非构造线。"""
    wanted = args.get("entities")
    if wanted:
        targets = []
        for item in list(wanted):
            if isinstance(item, int) or (isinstance(item, str) and item.isdigit()):
                idx = int(item) - 1
                if 0 <= idx < len(segs):
                    targets.append(segs[idx])
            else:
                for s in segs:
                    if str(_seg_name(s)) == str(item):
                        targets.append(s)
                        break
        if not targets:
            raise sw_com.SwError("BAD_REQUEST：entities 一个都没匹配上草图实体")
    else:
        targets = [s for s in segs if not _is_construction(s)]
    if not targets:
        raise sw_com.SwError("NO_ENTITY：草图里只有构造线，没有可镜像的图元")
    return targets


def run(args, *,
        _active_sketch, _enter_existing, _guard_editing, _is_construction,
        _new_edit_guard, _seg_name, _segments, _select_seg, _sketch_name, _sw,
        _target_doc, sw_com,
    ):
    """sketch_mirror 主体；依赖由 ops_sketch.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    sm = doc.SketchManager
    sk = _active_sketch(sm)
    sketch_name = str(args.get("sketch") or "").strip()
    entered = False
    if sk is None:
        if not sketch_name:
            raise sw_com.SwError(
                "NO_SKETCH：当前不在草图编辑状态，给 sketch 参数指定草图名")
        sk = _enter_existing(doc, sm, sketch_name)
        entered = True
    guard = _new_edit_guard("sketch_mirror")
    sk = _guard_editing(doc, sm, sk, guard, "start")
    sketch_name = _sketch_name(sk, sketch_name)

    segs = _segments(sk)
    if not segs:
        raise sw_com.SwError("NO_SKETCH：草图里没有图元")
    constructions = [s for s in segs if _is_construction(s)]
    if not constructions:
        raise sw_com.SwError(
            "NO_MIRROR_LINE：草图里没有构造线/中心线，镜像需要一条轴线")

    line, line_tag = _mirror_axis(args, segs, constructions, _seg_name, sw_com)
    targets = _mirror_targets(args, segs, _is_construction, _seg_name, sw_com)

    sk = _guard_editing(doc, sm, sk, guard, "beforeMirror")
    doc.ClearSelection2(True)
    picked = sum(1 for s in targets if _select_seg(s, True))
    if not _select_seg(line, True):
        raise sw_com.SwError("SELECT_FAILED：镜像线没选中（%s）" % line_tag)
    if picked <= 0:
        raise sw_com.SwError("SELECT_FAILED：要镜像的图元一个都没选中")

    before = len(segs)
    doc.SketchMirror()  # 零参数，靠选择集
    sk = _guard_editing(doc, sm, sk, guard, "afterMirror")
    after = len(_segments(sk))

    if not bool(args.get("edit", True)):
        doc.SketchManager.InsertSketch(True)  # 退出草图

    return {
        "sketch": _sketch_name(sk, sketch_name or "活动草图"),
        "mirrorAbout": line_tag,
        "mirroredEntities": picked,
        "segmentsBefore": before,
        "segmentsAfter": after,
        "added": after - before,
        "enteredSketch": entered,
        "stillEditing": bool(sw_com._value(doc.SketchManager, "ActiveSketch")),
        "editGuard": guard,
    }
