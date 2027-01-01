# -*- coding: utf-8 -*-
"""assembly 编排实现（从 ops_assembly.py 拆出，保持入口与行为不变）。"""


def _action_list(doc, args, top_only, _components, _comp_info, _comp_position,
                 _list_mates, sw_com):
    comps = _components(doc, top_only=top_only)
    rows = []
    positions = {}
    for comp in comps:
        row = _comp_info(comp)
        pos = _comp_position(comp)
        row["positionMm"] = pos
        positions[row["name"]] = pos
        rows.append(row)
    mates, mate_errors = _list_mates(doc, comps)
    result = {
        "action": "list",
        "assembly": sw_com.doc_title(doc),
        "count": len(rows),
        "components": rows,
        "fixed": sum(1 for r in rows if r.get("fixed")),
        "suppressed": sum(1 for r in rows if r.get("suppressed")),
        "positionsMm": positions,
        "mates": mates,
        "mateCount": len(mates),
    }
    # 2026-12-31：装配体没有 GetPartBox，补组件世界包围盒并集（只读 GetBox）。
    if args.get("bbox", True):
        try:
            abox = sw_com.assembly_box_mm(
                doc, include_components=bool(args.get("component_bbox", False)))
            if abox is not None:
                result["bbox"] = abox
                result["bboxSource"] = "component_get_box"
                result["bboxTrust"] = "component_world_box"
            else:
                result["bboxError"] = "装配体组件 GetBox 全部返回空"
        except Exception as exc:  # noqa: BLE001
            result["bboxError"] = "%s: %s" % (type(exc).__name__, exc)
    if mate_errors:
        result["mateReadErrors"] = mate_errors
    return result


def _parse_insert_anchor(args, sw_com):
    anchor_raw = str(args.get("anchor") or "origin").strip().lower()
    if anchor_raw in ("part", "part_origin", "零件原点", "origin"):
        return "origin"
    if anchor_raw in ("center", "centroid", "质心", "包围盒中心"):
        return "centroid"
    raise sw_com.SwError(
        "BAD_REQUEST：anchor=%s 不认识（可选 origin 零件原点 / centroid SW 默认质心对齐）"
        % args.get("anchor")
    )


def _refresh_inserted_component(doc, comp, top_only, _components, _comp_name):
    fresh = comp
    for candidate in _components(doc, top_only=top_only):
        if _comp_name(candidate) == _comp_name(comp):
            fresh = candidate
            break
    return fresh


def _place_inserted_component(doc, fresh, anchor, x, y, z, requested_mm, MM,
                              sw_com, _raw_transform, _max_diff, _apply_transform,
                              _comp_name, _comp_position, _comp_info):
    """按 anchor 规则校正刚插入组件的位姿并组装组件信息。"""
    if anchor == "origin":
        # AddComponent5 在本机会把组件按质心自动对齐（传 0 却落到 -质心），
        # 与“x/y/z = 零件原点目标位置”的直觉相反。anchor=origin 时显式把
        # 组件平移改回请求坐标，保留插入时的旋转（通常就是单位阵）。
        current = _raw_transform(fresh)
        wanted = list(current)
        wanted[9], wanted[10], wanted[11] = x, y, z
        placed_by = None
        if _max_diff(current, wanted) > 1e-6:
            ok, placed_by, detail = _apply_transform(doc, fresh, wanted)
            now = _raw_transform(fresh)
            if not ok or _max_diff(now[9:12], wanted[9:12], 3) > 0.05 / MM:
                raise sw_com.SwError(
                    "INSERT_POSITION_FAILED：%s 已插入，但无法按 anchor=origin 落到请求位置 %s mm（实际 %s mm；%s）"
                    % (_comp_name(fresh), requested_mm, _comp_position(fresh), detail or "变换未生效")
                )
        info = _comp_info(fresh)
        info["atMm"] = _comp_position(fresh)
        info["requestedMm"] = requested_mm
        info["anchor"] = anchor
        if placed_by:
            info["placedBy"] = placed_by
        return info

    info = _comp_info(fresh)
    # 位置以读回来的变换为准，不回显请求值：AddComponent5 的定位会被
    # SW 的自动对齐修正（实测传 0 却落在 -质心 处），回显请求值等于撒谎。
    info["atMm"] = _comp_position(fresh)
    info["requestedMm"] = requested_mm
    info["anchor"] = anchor
    if info["atMm"] is None:
        info["positionNote"] = "读不到组件变换，位置未知；请在 SolidWorks 里确认"
    return info


def _action_insert(doc, sw, args, top_only, MM, _abs_path, _need, os, sw_com,
                   _ensure_loaded, _insert, _components, _comp_name,
                   _comp_info, _comp_position, _raw_transform, _max_diff,
                   _apply_transform):
    path = _abs_path(_need(args, "path"))
    if not os.path.exists(path):
        raise sw_com.SwError("FILE_NOT_FOUND：%s 不存在" % path)
    # AddComponent5 的 X/Y/Z 是 SolidWorks 内部单位（米），不是 mm。
    # 2026-12-09 实测踩坑：按 mm*1000 传，组件被扔到 50 公里外，
    # 干涉检查自然报 0，看起来像"算法不灵"。
    x = float(args.get("x") or 0.0) / MM
    y = float(args.get("y") or 0.0) / MM
    z = float(args.get("z") or 0.0) / MM
    config = str(args.get("config") or "")
    anchor = _parse_insert_anchor(args, sw_com)
    # AddComponent5 只对"本次会话已加载过"的文件有效：文件在磁盘上但没被 SW
    # 打开时，它静默返回 None、一个组件都不插；AddComponent 则返回 False。
    # 2026-12-10 实测（同一份 100×100×20 零件：未打开→None/count 0；
    # 先 open 再插→成功 count 1）。所以插入前先静默载入，插完把活动文档
    # 拉回装配、关掉自己开的那份。
    loaded, opened_now = _ensure_loaded(sw, path)
    if loaded is None:
        raise sw_com.SwError("OPEN_FAILED：SW 载入 %s 失败，无法插入" % path)
    try:
        comp = _insert(doc, path, x, y, z, config)
    finally:
        if opened_now:
            try:
                sw_com.close_document(sw, loaded, discard=True)
            except Exception:  # noqa: BLE001
                pass
        # 插入会把活动文档切到刚载入的零件上，拉回装配再返回
        try:
            sw_com._activate_doc(doc)
        except Exception:  # noqa: BLE001
            pass
    if comp is None:
        raise sw_com.SwError("COM_ERROR：插入 %s 失败（AddComponent5 与 InsertComponents2 都没返回组件）" % path)
    # 刚插入的那个对象 GetPathName 可能是空的（对象还没完全绑定），
    # 从组件列表里按名字重取一次，保证返回的 path/config 是真的。
    fresh = _refresh_inserted_component(
        doc, comp, top_only, _components, _comp_name)
    requested_mm = [round(x * MM, 2), round(y * MM, 2), round(z * MM, 2)]
    info = _place_inserted_component(
        doc, fresh, anchor, x, y, z, requested_mm, MM, sw_com,
        _raw_transform, _max_diff, _apply_transform, _comp_name,
        _comp_position, _comp_info)
    return {
        "action": "insert",
        "component": info,
        "anchor": anchor,
        "count": len(_components(doc, top_only=top_only)),
    }


def _resolve_fix_targets(args, comps, _match_component, _comp_name, sw_com):
    # 兼容组件清单 components，也接受单数组件 component/name，避免误传单数键时静默作用到全部组件。
    wanted = args.get("components")
    single = args.get("component") or args.get("name")
    if wanted is None and single:
        wanted = single
    elif wanted is not None and single:
        first = list(wanted) if isinstance(wanted, (list, tuple)) else [wanted]
        extra = list(single) if isinstance(single, (list, tuple)) else [single]
        wanted = first + extra
    if wanted:
        if isinstance(wanted, str):
            wanted = [wanted]
        hits, missing = _match_component(comps, wanted)
        if missing:
            raise sw_com.SwError(
                "BAD_REQUEST：找不到组件 %s（当前：%s）"
                % (", ".join(missing), ", ".join(_comp_name(c) for c in comps) or "无")
            )
        return hits
    return comps


def _action_fix_float(doc, args, action, top_only, sw_com, _components,
                      _match_component, _comp_name, _select_one):
    comps = _components(doc, top_only=top_only)
    hits = _resolve_fix_targets(args, comps, _match_component, _comp_name, sw_com)
    done, skipped = [], []
    for comp in hits:
        if not _select_one(doc, comp):
            skipped.append({"name": _comp_name(comp), "why": "选不中"})
            continue
        try:
            if action == "fix":
                doc.FixComponent()
            else:
                doc.UnfixComponent()
            done.append(_comp_name(comp))
        except Exception as exc:  # noqa: BLE001
            skipped.append({"name": _comp_name(comp), "why": "%s: %s" % (type(exc).__name__, exc)})
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    return {
        "action": action,
        "changed": done,
        "skipped": skipped,
        "count": len(done),
    }


def run(args, *,
        MM, _abs_path, _apply_transform, _comp_info, _comp_name, _comp_position, _components,
        _drive_angle, _ensure_loaded, _explode, _gear_check, _insert, _list_mates,
        _match_component, _mate, _max_diff, _move, _need, _raw_transform, _remove, _replace,
        _require_assembly, _rotate, _select_one, _target_doc, os, sw_com,):
    """assembly 主体；依赖由 ops_assembly.py 入口注入以保持测试接缝。"""
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档；先 sw_forge_new type=assembly 或 sw_forge_open 一个 .sldasm")
    _require_assembly(doc, "装配操作")

    action = str(args.get("action") or "list").strip().lower()
    top_only = bool(args.get("top", True))

    if action in ("list", "status"):
        return _action_list(
            doc, args, top_only, _components, _comp_info, _comp_position,
            _list_mates, sw_com)

    if action == "insert":
        return _action_insert(
            doc, sw, args, top_only, MM, _abs_path, _need, os, sw_com,
            _ensure_loaded, _insert, _components, _comp_name, _comp_info,
            _comp_position, _raw_transform, _max_diff, _apply_transform)

    if action in ("fix", "float"):
        return _action_fix_float(
            doc, args, action, top_only, sw_com, _components,
            _match_component, _comp_name, _select_one)

    if action == "mate":
        return _mate(doc, args)

    if action == "gear_check":
        return _gear_check(doc, args)

    if action == "drive_angle":
        return _drive_angle(doc, args)

    if action == "move":
        return _move(doc, args)

    if action == "rotate":
        return _rotate(doc, args)

    if action == "explode":
        return _explode(doc, args)

    if action == "replace":
        return _replace(doc, sw, args)

    if action == "remove":
        return _remove(doc, args)

    raise sw_com.SwError(
        "BAD_REQUEST：action=%s 不认识（可选 list / insert / fix / float / mate / gear_check / drive_angle / move / rotate / explode / replace / remove）" % action
    )
