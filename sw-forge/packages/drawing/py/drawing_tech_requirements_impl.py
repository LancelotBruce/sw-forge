# -*- coding: utf-8 -*-
"""drawing_tech_requirements 编排实现（从 ops_drawing.py 拆出，保持入口与行为不变）。"""


def _render_requirements(spec, drawing_tech_impl, sw_com):
    try:
        return drawing_tech_impl.render_technical_requirements(spec)
    except ValueError as exc:
        raise sw_com.SwError("BAD_REQUEST：%s" % exc) from exc


def _action_render(args, spec, drawing_tech_impl, sw_com):
    tpl = _render_requirements(spec, drawing_tech_impl, sw_com)
    return {"ok": True, "action": "render", "technicalRequirements": tpl,
            "status": tpl.get("status"), "issues": tpl.get("issues") or []}


def _action_list(drw, args, _tech_note_group, sw_com):
    notes = sw_com.drawing_collect_notes(drw)
    tech = _tech_note_group(notes, note_name=args.get("noteName"))
    return {"ok": True, "action": "list", "drawing": sw_com.doc_title(drw),
            "notes": notes, "count": len(notes),
            "technicalNotes": tech, "technicalCount": len(tech)}


def _delete_note_names(drw, targets, sw_com):
    removed, failed = [], []
    for name in targets:
        rr = sw_com.drawing_delete_note(drw, name)
        if rr.get("ok"):
            removed.append(name)
        else:
            failed.append({"name": name, "result": rr})
    return removed, failed


def _action_delete(drw, args, _tech_note_group, sw_com):
    want_name = str(args.get("noteName") or args.get("name") or "").strip()
    notes = sw_com.drawing_collect_notes(drw)
    if want_name:
        targets = [want_name]
    else:
        targets = [str(n.get("name") or "") for n in
                   _tech_note_group(notes, title="技术要求")]
    removed, failed = _delete_note_names(drw, targets, sw_com)
    if failed:
        err = sw_com.SwError(
            "TECH_NOTE_DELETE_FAILED：删除技术要求注释失败：%s"
            % "；".join("%s(%s)" % (f["name"], (f.get("result") or {}).get("error") or "未知")
                       for f in failed))
        err.data = {"action": "delete", "removed": removed, "failed": failed}
        raise err
    return {"ok": True, "action": "delete", "drawing": sw_com.doc_title(drw),
            "removed": removed, "removedCount": len(removed)}


def _action_check(drw, args, spec, _tech_note_group, drawing_tech_impl, sw_com):
    notes_arg = args.get("notes")
    if notes_arg is None:
        notes = sw_com.drawing_collect_notes(drw)
        target_name = str(args.get("noteName") or "").strip()
        if target_name:
            hit = _tech_note_group(notes, note_name=target_name)
        else:
            hit = _tech_note_group(notes, title="技术要求")
        if not hit:
            raise sw_com.SwError(
                "TECH_REQ_MISSING：当前图纸没有含“技术要求”的注释"
                "（可先 action=list 查看全部注释）")
        note = hit[0]
        if len(hit) > 1:
            actual = "\r\n".join(str(n.get("text") or "") for n in hit if str(n.get("text") or ""))
        else:
            actual = note.get("text")
        used_name = note.get("name")
    else:
        actual = notes_arg
        note = None
        used_name = None
    expected = args.get("expected")
    readback = None
    if expected is None and spec:
        tpl = _render_requirements(spec, drawing_tech_impl, sw_com)
        expected = [tpl["blockTitle"]] + list(tpl["numberedLines"])
    if expected is not None:
        readback = drawing_tech_impl.check_note_readback(expected, actual)
    req = args.get("required")
    req_check = drawing_tech_impl.check_technical_requirements(actual, req)
    return {
        "ok": True, "action": "check", "drawing": sw_com.doc_title(drw),
        "noteName": used_name,
        "readback": readback,
        "technicalRequirementsCheck": req_check,
        "status": (readback or req_check).get("status"),
        "issues": (req_check.get("issues") or []) + (
            (readback or {}).get("issues") or []),
    }


def _prepare_write_template(args, spec, drawing_tech_impl, sw_com):
    tpl = _render_requirements(spec, drawing_tech_impl, sw_com)
    if tpl.get("status") == "fail" and not bool(args.get("allowIncomplete", False)):
        err = sw_com.SwError(
            "TECH_REQ_TEMPLATE_INVALID：技术要求模板校验失败：%s"
            % "；".join(str(i.get("message") or i.get("code")) for i in (tpl.get("issues") or [])))
        err.data = {"template": spec.get("template") or "general",
                    "status": tpl.get("status"), "issues": tpl.get("issues") or [],
                    "hint": "补齐 required 字段或传 allowIncomplete=true 再写"}
        raise err
    numbered = list(tpl.get("numberedLines") or [])
    if not numbered and not bool(args.get("allowEmpty", False)):
        err = sw_com.SwError("TECH_REQ_EMPTY：技术要求模板渲染为空，拒绝写入空注释")
        err.data = {"template": spec.get("template") or "general",
                    "issues": tpl.get("issues") or [], "hint": "填字段或传 allowEmpty=true"}
        raise err
    expected_lines = [tpl.get("blockTitle") or "技术要求"] + numbered
    return tpl, expected_lines


def _parse_write_position(args, sw_com):
    position_mm = args.get("positionMm", args.get("position_mm"))
    if position_mm is None or len(position_mm) < 2:
        raise sw_com.SwError(
            "BAD_REQUEST：write 必须给 positionMm=[x,y]（技术要求文本块落点，图纸 mm）")
    return [float(position_mm[0]), float(position_mm[1])]


def _remove_existing_notes(drw, existing, args, sw_com):
    existing_names = [str(n.get("name") or "") for n in existing if n.get("name")]
    replaced = []
    if not bool(args.get("replaceExisting", False)):
        err = sw_com.SwError(
            "TECH_NOTE_EXISTS：已存在技术要求注释（%s）；若要覆盖请传 "
            "replaceExisting=true，或先用 action=delete 删除"
            % "、".join(existing_names))
        err.data = {"existing": existing_names,
                    "hint": "replaceExisting=true 或 action=delete(noteName)"}
        raise err
    replaced, failed = _delete_note_names(drw, existing_names, sw_com)
    if failed:
        err = sw_com.SwError(
            "TECH_NOTE_REPLACE_FAILED：写入前删除旧技术要求注释失败：%s"
            % "；".join("%s(%s)" % (f["name"], (f.get("result") or {}).get("error") or "未知")
                       for f in failed))
        err.data = {"replaced": replaced, "failed": failed}
        raise err
    return replaced


def _find_written_note(notes_after, created_name, existing):
    rec = None
    if created_name:
        rec = next((n for n in notes_after if n.get("name") == created_name), None)
    if rec is None:
        rec = next((n for n in notes_after
                    if "技术要求" in str(n.get("text") or "")
                    and n.get("name") not in {x.get("name") for x in existing}), None)
    return rec


def _rollback_created_note(drw, created_name, sw_com):
    rb = {"ok": False, "removed": False, "error": ""}
    if created_name:
        try:
            rb = sw_com.drawing_delete_note(drw, created_name)
        except Exception as exc:  # noqa: BLE001
            rb = {"ok": False, "removed": False, "error": str(exc)}
    return rb


def _raise_readback_mismatch(created, created_name, expected_lines, check, rb,
                             replaced, sw_com):
    err = sw_com.SwError(
        "TECH_NOTE_READBACK_MISMATCH：技术要求写入后回读不一致"
        "（缺少 %d 行 / 多出 %d 行 / 顺序不符=%s；%s）"
        % (len(check.get("missing") or []), len(check.get("extra") or []),
           check.get("orderMismatch"),
           "已删除新注释" if rb.get("ok") else
           ("回滚失败：%s" % (rb.get("error") or "请 action=delete 清理"))))
    err.data = {"createdName": created_name, "view": created.get("view"),
                "expectedLines": expected_lines, "actualLines": check.get("actualLines"),
                "readback": check, "rollback": rb, "replaced": replaced}
    raise err


def _action_write(drw, args, spec, _tech_note_group, drawing_tech_impl, sw_com):
    tpl, expected_lines = _prepare_write_template(
        args, spec, drawing_tech_impl, sw_com)
    block_text = "\r\n".join(expected_lines)
    position_mm = _parse_write_position(args, sw_com)
    char_height_mm = float(args.get("charHeightMm", args.get("char_height_mm", 3.0)) or 3.0)

    notes_before = sw_com.drawing_collect_notes(drw)
    note_name = str(args.get("noteName") or "").strip()
    existing = _tech_note_group(notes_before, title=str(tpl.get("blockTitle") or "技术要求"),
                                 note_name=note_name)
    replaced = []
    if existing:
        replaced = _remove_existing_notes(drw, existing, args, sw_com)

    created = sw_com.drawing_insert_note(
        drw, block_text, position_mm, char_height_mm=char_height_mm,
        view_name=str(args.get("view") or args.get("viewName") or ""))
    created_name = str(created.get("name") or "")
    notes_after = sw_com.drawing_collect_notes(drw)
    rec = _find_written_note(notes_after, created_name, existing)
    actual_text = (rec or {}).get("text") or ""
    check = drawing_tech_impl.check_note_readback(expected_lines, actual_text)
    if rec is None or not check.get("matched"):
        rb = _rollback_created_note(drw, created_name, sw_com)
        _raise_readback_mismatch(
            created, created_name, expected_lines, check, rb, replaced, sw_com)
    return {
        "ok": True,
        "action": "write",
        "drawing": sw_com.doc_title(drw),
        "name": created_name or (rec or {}).get("name"),
        "view": (rec or {}).get("view") or created.get("view"),
        "text": actual_text,
        "expectedLines": expected_lines,
        "readback": check,
        "matched": True,
        "template": tpl.get("template"),
        "templateStatus": tpl.get("status"),
        "issues": tpl.get("issues") or [],
        "positionMm": position_mm,
        "charHeightMm": char_height_mm,
        "replaced": replaced,
        "drawingNotesCount": len(notes_after),
    }


def run(args, *,
        _sw, _target_doc, _tech_note_group, _tech_spec_from_args, drawing_tech_impl, sw_com,):
    """drawing_tech_requirements 主体；依赖由 ops_drawing.py 入口注入以保持测试接缝。"""
    action = str(args.get("action") or "write").strip().lower()
    if action not in ("write", "render", "check", "list", "delete"):
        raise sw_com.SwError(
            "BAD_REQUEST：action 只认 write/render/check/list/delete（收到 %r）" % action)
    spec = _tech_spec_from_args(args)
    if action == "render":
        return _action_render(args, spec, drawing_tech_impl, sw_com)

    sw = _sw(args)
    drw = _target_doc(sw, args)

    if action == "list":
        return _action_list(drw, args, _tech_note_group, sw_com)
    if action == "delete":
        return _action_delete(drw, args, _tech_note_group, sw_com)
    if action == "check":
        return _action_check(
            drw, args, spec, _tech_note_group, drawing_tech_impl, sw_com)
    return _action_write(
        drw, args, spec, _tech_note_group, drawing_tech_impl, sw_com)
