# -*- coding: utf-8 -*-
"""drawing_section 编排实现（从 ops_drawing.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _attach_no_hatch_diagnosis, _find_section_object, _need, _section_label_matches, _sw,
        _target_doc, sw_com, view_rules,):
    """drawing_section 主体；依赖由 ops_drawing.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    drw = _target_doc(sw, args)
    action = str(args.get("action") or "create").strip().lower()
    if action in ("list", "ls"):
        rows = sw_com.drawing_list_sections(drw)
        return {
            "ok": True,
            "action": "list",
            "drawing": sw_com.doc_title(drw),
            "count": len(rows),
            "sections": rows,
        }
    if action in ("delete", "remove"):
        want_name = str(args.get("viewName") or args.get("name") or "").strip()
        label = str(args.get("label") or "").strip()
        rows = sw_com.drawing_list_sections(drw)
        targets = []
        if want_name:
            if not any(r.get("name") == want_name for r in rows):
                raise sw_com.SwError(
                    "NOT_SECTION_VIEW：%s 不是当前图纸里的剖视图（可用 action=list 查看）" % want_name)
            targets = [want_name]
        elif label:
            targets = [r["name"] for r in rows if _section_label_matches(r, label)]
        else:
            raise sw_com.SwError("BAD_REQUEST：delete 需要 label 或 viewName/name")
        removed, failed = [], []
        for name in targets:
            rb = sw_com.drawing_delete_view(drw, name)
            if rb.get("ok"):
                removed.append(name)
            else:
                failed.append({"name": name, "rollback": rb})
        if failed:
            err = sw_com.SwError(
                "SECTION_DELETE_FAILED：删除剖视失败：%s"
                % "；".join("%s(%s)" % (f["name"], (f.get("rollback") or {}).get("error") or "未知")
                           for f in failed))
            err.data = {"action": "delete", "removed": removed, "failed": failed}
            raise err
        return {
            "ok": True,
            "action": "delete",
            "drawing": sw_com.doc_title(drw),
            "removed": removed,
            "removedCount": len(removed),
        }

    parent_view = _need(args, "parentView")
    line = _need(args, "line")
    place = _need(args, "place")
    label = str(args.get("label") or "A").strip() or "A"
    auto_hatch = bool(args.get("autoHatch", True))
    allow_empty_hatch = bool(args.get("allowEmptyHatch", False))
    replace_existing = bool(args.get("replaceExisting", False))
    depth_mm = float(args.get("depthMm", 200.0))

    # 同 label 冲突保护：默认明确报错，不悄悄追加同名「剖面视图 A-A」。
    existing_sections = sw_com.drawing_list_sections(drw)
    same_label = [r for r in existing_sections if _section_label_matches(r, label)]
    replaced = []
    if same_label:
        existing_names = [str(r.get("name") or "") for r in same_label]
        if not replace_existing:
            err = sw_com.SwError(
                "SECTION_LABEL_EXISTS：label=%s 的剖视已存在（%s）；若要覆盖请传 "
                "replaceExisting=true，或先用 action=delete 删除旧剖视"
                % (label, "、".join(existing_names)))
            err.data = {"label": label, "existing": same_label,
                        "hint": "replaceExisting=true 或 action=delete(label/viewName)"}
            raise err
        failed = []
        for old_name in existing_names:
            rb = sw_com.drawing_delete_view(drw, old_name)
            if rb.get("ok"):
                replaced.append(old_name)
            else:
                failed.append({"name": old_name, "rollback": rb})
        if failed:
            err = sw_com.SwError(
                "SECTION_DELETE_FAILED：替换前删除旧剖视失败：%s"
                % "；".join("%s(%s)" % (f["name"], (f.get("rollback") or {}).get("error") or "未知")
                           for f in failed))
            err.data = {"label": label, "replaced": replaced, "failed": failed}
            raise err

    # T28 写前校验（#102 第①条）：剖切线端点必须落在父视图 outline 内，最多外延 4 mm。
    # 图纸点 ≈ 视图 Position + 模型点 × 视图比例，带旋转/裁剪时会偏，所以默认 warn 只告警。
    try:
        outline_mode = view_rules.normalize_mode(
            args.get("outlineGate", args.get("outline_gate")), default="warn")
    except ValueError as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s" % exc) from exc
    parent_info = None
    try:
        for item in (sw_com._drawing_views(drw) or []):
            if str(item.get("name") or "") == str(parent_view):
                parent_info = item
                break
    except Exception:  # noqa: BLE001
        parent_info = None
    outline_gate = view_rules.check_section_inside(
        line, parent_info or {}, outline_mode,
        margin_mm=float(args.get("outlineMarginMm", view_rules.DEFAULT_OUTLINE_MARGIN_MM)),
        model_center_mm=args.get("modelCenterMm"))
    if outline_gate["status"] == "fail":
        raise sw_com.SwError(
            "SECTION_OUTSIDE_PARENT_VIEW：%s。%s"
            % (outline_gate["detail"], outline_gate["advice"]))

    result = sw_com.drawing_create_section(
        drw,
        parent_view=str(parent_view),
        line_mm=line,
        place_mm=place,
        label=label,
        depth_mm=depth_mm,
        not_aligned=bool(args.get("notAligned", True)),
        reverse=bool(args.get("reverse", False)),
        auto_hatch=auto_hatch,
    )
    result["ok"] = True
    result["drawing"] = sw_com.doc_title(drw)
    result["outlineGate"] = outline_gate
    if replaced:
        result["replaced"] = replaced
    # T28 ③：建后回读（父子关系/label/位置/剖面线/可见几何），不一致只报不删视图
    try:
        obj = _find_section_object(drw, result.get("name"), label)
        if obj is not None:
            evidence = sw_com.read_derived_view(obj)
            result["verify"] = sw_com.verify_derived(
                {"kind": "section", "parentName": str(parent_view),
                 "label": label, "positionMm": place},
                evidence)
            result["verify"]["evidence"] = evidence
            if not result.get("name"):
                for nm, cand in (sw_com._view_objects_by_name(drw) or {}).items():
                    if cand is obj:
                        result["name"] = nm
                        break
        else:
            result["verify"] = {"status": "unknown", "ok": False,
                                "failures": ["建后找不到刚建的剖视图对象，未做回读"],
                                "checks": {}}
    except Exception as exc:  # noqa: BLE001
        result["verify"] = {"status": "unknown", "ok": False,
                            "failures": ["建后回读异常：%s" % exc], "checks": {}}
    _attach_no_hatch_diagnosis(result, depth_mm=depth_mm)

    # 2026-12-31 壳体_v5.1：合法 C1 倒角导致 hatch=0 时旧逻辑仍 ok=true；
    # 现在默认把「autoHatch 下回读 hatch=0」升级为可见失败并回滚新剖视。
    hatch_check = ((result.get("verify") or {}).get("checks") or {}).get("hatch") or {}
    hatch_zero = (hatch_check.get("ok") is False)
    if auto_hatch and hatch_zero:
        if allow_empty_hatch:
            result["emptyHatchAccepted"] = True
            result["warning"] = (
                "autoHatch=true 但回读剖面线为 0（hatch=0），已按 allowEmptyHatch=true 保留；"
                "交付前请先修倒角/圆角组合或剖切位置，否则同图重建可能失败")
        else:
            created_name = str(result.get("name") or "")
            rollback = sw_com.drawing_delete_view(drw, created_name) if created_name else {
                "ok": False, "removed": False,
                "error": "CREATE_NAME_MISSING：创建回执缺视图名，无法自动删除新剖视"}
            result["ok"] = False
            result["rollback"] = rollback
            diag = result.get("sectionDiagnosis") or {}
            msg = ("SECTION_NO_HATCH：剖视图 %s 回读剖面线为 0（hatch=0，autoHatch=true）"
                   % (created_name or "?"))
            if rollback.get("ok"):
                msg += "；已自动删除新剖视，图纸无残留"
            else:
                msg += ("；自动回滚失败：%s（请用 drawing_section action=delete label=%s 清理）"
                        % (rollback.get("error") or "未知", label))
            if diag.get("advice"):
                msg += "；" + str(diag["advice"])
            else:
                msg += "；请检查剖切是否穿材料、depthMm 是否足够，以及倒角/圆角组合"
            err = sw_com.SwError(msg)
            err.data = {
                "result": result,
                "verify": result.get("verify"),
                "sectionDiagnosis": diag or None,
                "rollback": rollback,
                "replaced": replaced,
                "createdName": created_name,
                "allowEmptyHatch": False,
            }
            raise err
    return result
