# -*- coding: utf-8 -*-
"""diag_tint 编排实现（从 ops_diag.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        PALETTE, _bad, _body_public, _body_read, _clear_all_overrides, _doc_key,
        _enumerate_bodies, _face_public, _face_read, _hex_to_rgb, _load_state, _mat_tuple,
        _resolve_color, _resolve_targets, _rgb_close, _save_state, _sw, _target_doc,
        _variant_doubles, sw_com, time,):
    """diag_tint 主体；依赖由 ops_diag.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_DOC：拿不到目标文档，无法诊断着色")
    include_hidden = bool(args.get("include_hidden"))
    bodies = _enumerate_bodies(doc, include_hidden=include_hidden)
    if not bodies:
        raise sw_com.SwError("NO_BODIES：当前文档没有%s实体/曲面体，无法诊断着色"
                             % ("隐藏或可见的" if include_hidden else "可见的"))

    default_tol = args.get("tolerance_mm", 0.5)
    try:
        default_tol = float(default_tol)
    except (TypeError, ValueError):
        _bad("tolerance_mm 必须是数字")

    targets_arg = args.get("targets")
    scope = ""
    jobs = []
    if targets_arg is not None:
        jobs = _resolve_targets(targets_arg, bodies, default_tol)
        mode = "explicit"
    else:
        scope = str(args.get("scope") or args.get("mode") or "").strip().lower()
        if scope in ("face", "faces"):
            scope = "faces"
            seq = 0
            for br in bodies:
                for fr in br["faces"]:
                    jobs.append({"kind": "face", "rec": fr,
                                 "color": _resolve_color(None, seq),
                                 "label": "", "matchedBy": "auto"})
                    seq += 1
            mode = "auto"
        elif scope in ("body", "bodies"):
            scope = "bodies"
            for seq, br in enumerate(bodies):
                jobs.append({"kind": "body", "rec": br,
                             "color": _resolve_color(None, seq),
                             "label": "", "matchedBy": "auto"})
            mode = "auto"
        else:
            _bad("需要 scope:\"faces\"|\"bodies\"，或给 targets:[...] 显式指定要着色的面/体")
    if not jobs:
        raise sw_com.SwError("NO_TARGETS：没有解析到任何要着色的面/体")

    clear_first = args.get("clear_first")
    clear_first = True if clear_first is None else bool(clear_first)
    cleared_before = None
    if clear_first:
        cleared_before = _clear_all_overrides(doc)

    # 先体后面：体色打底，面级覆盖再压上去。
    applied = []
    errors = []
    order_jobs = ([j for j in jobs if j["kind"] == "body"] +
                  [j for j in jobs if j["kind"] == "face"])
    for job in order_jobs:
        color_spec = job["color"]
        rgb = _hex_to_rgb(color_spec["color"])
        rec = job["rec"]
        entry = {}
        if job["kind"] == "face":
            rec = rec  # 面记录
            entry = _face_public(rec)
            try:
                rec["face"].SetMaterialPropertyValues2(_variant_doubles(_mat_tuple(rgb)), 1)
                vals, _has = _face_read(rec["face"])
                entry["verified"] = _rgb_close(vals, rgb)
            except Exception as exc:  # noqa: BLE001
                entry["verified"] = False
                errors.append("face #%d(%s): %s" % (rec["index"], rec["body_name"], exc))
        else:
            br = rec
            entry = _body_public(br)
            try:
                setattr(br["body"], "MaterialPropertyValues2",
                        _variant_doubles(_mat_tuple(rgb)))
                vals, _has = _body_read(br["body"])
                entry["verified"] = _rgb_close(vals, rgb)
            except Exception as exc:  # noqa: BLE001
                entry["verified"] = False
                errors.append("body #%d(%s): %s" % (br["body_index"], br["name"], exc))
        entry.update({
            "color": color_spec["color"],
            "colorName": color_spec["colorName"],
            "rgb": [round(v, 4) for v in rgb],
            "label": job.get("label") or "",
            "matchedBy": job.get("matchedBy") or "",
        })
        if job.get("point_mm") is not None:
            entry["point_mm"] = job["point_mm"]
        if job.get("distance_mm") is not None:
            entry["distance_mm"] = job["distance_mm"]
        applied.append(entry)

    try:
        sw_com._value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass

    key, title, path = _doc_key(doc)
    state_docs = _load_state()
    # 按应用顺序登记：与响应 targets 一致（体在前、面在后）
    state_docs[key] = {
        "doc": title,
        "path": path,
        "active": True,
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": mode,
        "scope": scope or None,
        "targets": applied,
    }
    try:
        state_path = _save_state(state_docs)
    except Exception as exc:  # noqa: BLE001
        state_path = None
        errors.append("state save: %s" % exc)

    unverified = [e for e in applied if not e.get("verified")]
    if errors and len(errors) >= len(applied):
        raise sw_com.SwError("DIAG_TINT_FAILED：着色未生效（%s）" % "；".join(errors[:4]))
    out = {
        "ok": True,
        "op": "diag_tint",
        "doc": title,
        "path": path,
        "mode": mode,
        "scope": scope or None,
        "applied": len(applied),
        "verifiedCount": len(applied) - len(unverified),
        "palette": [{"name": n, "hex": h} for n, h in PALETTE],
        "targets": applied,
        "clearedBefore": cleared_before,
        "active": True,
        "stateFile": state_path,
        "note": "诊断着色是临时显示态，只用于校验；交付前必须调用 diag_clear 清理并重新抓图。",
    }
    if unverified:
        out["warning"] = ("%d 个目标回读颜色与设定不一致，可能有残留或显示异常；"
                          "请用 diagnose/截图确认后再决定是否重试。" % len(unverified))
    if errors:
        out["errors"] = errors
    return out
