# -*- coding: utf-8 -*-
"""capture 编排实现（从 ops_view.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _TransientSection, _TransientTint, _abs_path, _append_note, _as_int,
        _attach_transient_fields, _capture_phase, _diag_color_gate, _finalize_view_data,
        _out_dir, _safe_stem, _section_spec, _solid_face_total, _sw, _target_doc, _tint_spec,
        contextlib, os, selection_guard, shot, sw_com, time,):
    """capture 主体；依赖由 ops_view.py 入口注入以保持测试接缝。"""
    _started = time.perf_counter()
    _capture_phase("start", _started)
    sw = _sw(args)
    doc = _target_doc(sw, args)
    # T11：view 参数走与 view op 相同的枚举/别名校验，非法值 BAD_REQUEST + 允许列表。
    view = shot.normalize_view(args.get("view"))
    sel_guard = selection_guard.SelectionGuard(doc)
    try:
        dirty_before_capture = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_before_capture = None
    scope = str(args.get("scope") or args.get("capture_scope") or "viewport").strip().lower()
    if scope in ("whole", "full", "screen"):
        scope = "window"
    if scope in ("status", "status_bar"):
        scope = "statusbar"
    if scope not in ("viewport", "window", "statusbar"):
        raise sw_com.SwError("BAD_REQUEST：scope 只支持 viewport/window/statusbar")
    # 诊断着色门禁（条 13）：诊断色拒拍；非诊断调色板正式外观自动告警放行；
# 内部校验图显式 allow_diag_color=true，临时色可 auto_clear_diag=true 先清再拍，
# 调色板同色但确属正式配色传 allow_color_override=true。
    gate = None
    if scope != "statusbar":
        _capture_phase("diag_gate_start", _started)
        gate = _diag_color_gate(doc, args, "capture")
        _capture_phase("diag_gate_done", _started)
    section_spec = _section_spec(args, doc=doc)
    tint_spec = _tint_spec(args)
    dirty_before_section = None
    if section_spec is not None or tint_spec is not None:
        try:
            dirty_before_section = bool(sw_com.is_dirty(doc))
        except Exception:  # noqa: BLE001
            dirty_before_section = None
    out = str(args.get("path") or "").strip()
    auto_path = not out
    if auto_path:
        # 2026-12-16：不给路径不再报 BAD_REQUEST（生产流水里光这一条就废了 5 次调用）。
        # 默认落到 outDir：<文档标题>-<视角/范围>-<时间戳>.png，返回里带 path，够复用了。
        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            stem = _safe_stem(sw_com.doc_title(doc)) or "capture"
        except Exception:  # noqa: BLE001
            stem = "capture"
        label = view if scope == "viewport" else scope
        out = os.path.join(_out_dir(args), "%s-%s-%s.png" % (stem, _safe_stem(label) or "view", stamp))
    out = _abs_path(out)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    if scope != "viewport":
        notes = []
        section_session = None
        tint_session = None
        section_ctx = (_TransientSection(doc, section_spec, dirty_before_section)
                       if section_spec is not None else contextlib.nullcontext())
        tint_ctx = (_TransientTint(doc, tint_spec, args)
                    if tint_spec is not None else contextlib.nullcontext())
        with section_ctx as section_session:
            with tint_ctx as tint_session:
                data = shot.capture_window(
                    doc, out, app=sw, scope=scope,
                    status_height=_as_int(args, "status_height", 140),
                    settle_ms=_as_int(args, "settle_ms", 300),
                    notes=notes,
                )
        data["op"] = "capture"
        data["doc"] = sw_com.doc_title(doc)
        data["scope"] = scope
        if auto_path:
            data["autoPath"] = True
            data["note"] = "没给 path，自动落到 %s（下次想固定位置就传 path）" % out
        _attach_transient_fields(data, section_session, tint_session)
        sel_restore = sel_guard.restore()
        data["selectionRestore"] = sel_restore
        data["selectionRestored"] = bool(sel_restore.get("ok"))
        try:
            dirty_after = bool(sw_com.is_dirty(doc))
        except Exception:  # noqa: BLE001
            dirty_after = None
        dirty_fields = shot.dirty_state_fields(
            dirty_before_capture, dirty_after, "capture")
        data.update(dirty_fields)
        data["dirty"] = dirty_after
        if dirty_fields.get("dirtyNotice"):
            _append_note(data, dirty_fields["dirtyNotice"])
        if not sel_restore.get("ok", True):
            _append_note(data, "capture 后恢复原选择集失败，已清空选择集")
        return _finalize_view_data(data, gate, tint_session)

    width = _as_int(args, "width", 2400)
    height = _as_int(args, "height", 1000)
    # 2026-12-13 改默认：out_* 不传就跟 width/height 一致。
    # 原来写死 2200x760，只要传了 width/height 就会得到一张四周大留白的画布
    # （三通管那张 2200x760，主体只占 (639,273)-(1167,705)）。
    out_w = _as_int(args, "out_width", width)
    out_h = _as_int(args, "out_height", height)
    zoom_raw = args.get("zoom_features")
    if zoom_raw in (None, "", []):
        zoom_raw = args.get("zoom_feature")
    if isinstance(zoom_raw, str):
        zoom_features = [p.strip() for p in zoom_raw.replace("，", ",").split(",") if p.strip()]
    elif isinstance(zoom_raw, (list, tuple)):
        zoom_features = [str(p).strip() for p in zoom_raw if str(p).strip()]
    else:
        zoom_features = []
    if zoom_features:
        # 特写：ViewZoomToSelection 本身贴得很紧，缺省再退 3 档给出呼吸空间；
        # 不用轮廓贴边自动退档（周边零件延伸出画面是特写的正常现象，且每轮
        # 重新 SaveBMP 测量很慢）。
        zoom_out = _as_int(args, "zoom_out", 3)
        margin_rounds = _as_int(args, "margin_rounds", 0)
    else:
        zoom_out = _as_int(args, "zoom_out", 2)
        margin_rounds = _as_int(args, "margin_rounds", 4)
    crop = bool(args.get("crop", True))
    hide_refs = bool(args.get("hide_refs", True))
    bg = args.get("bg")
    if bg is not None:
        bg = str(bg).strip() or None
    inspection = bool(args.get("inspection", False))
    kinds_raw = str(args.get("ref_kinds") or "planes,sketches,origins,axes")
    ref_kinds = [k.strip() for k in kinds_raw.replace("，", ",").split(",") if k.strip()]

    notes = []
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass

    # 大网格降级（2026-12-31 FloW 162k 面导入件 capture 300 s 超时）：
    # 面数超阈值时不做换背景量轮廓/多轮退档，只拍 1 张降分辨率整帧。
    mesh_faces = _solid_face_total(doc)
    try:
        mesh_face_limit = int(args.get("mesh_face_limit") or 30000)
    except Exception:  # noqa: BLE001
        mesh_face_limit = 30000
    force_full = bool(args.get("force_full", False))
    fast_mesh = bool(mesh_faces > 0 and mesh_faces >= mesh_face_limit and not force_full)
    degrade_reason = ""
    req_w, req_h = width, height
    if fast_mesh:
        scale = min(1.0, 1200.0 / float(max(width, height, 1)))
        width = max(320, int(round(width * scale)))
        height = max(240, int(round(height * scale)))
        margin_rounds = 0
        degrade_reason = "实体面数 %d ≥ 阈值 %d（降级抓拍，如需全量传 force_full=true）" % (
            mesh_faces, mesh_face_limit)
        notes.append("大网格降级：%s；渲染 %dx%d → %dx%d，跳过轮廓测量/贴边退档"
                     % (degrade_reason, req_w, req_h, width, height))

    section_session = None
    tint_session = None
    section_ctx = (_TransientSection(doc, section_spec, dirty_before_section)
                   if section_spec is not None else contextlib.nullcontext())
    tint_ctx = (_TransientTint(doc, tint_spec, args)
                if tint_spec is not None else contextlib.nullcontext())
    _capture_phase("capture_single_start", _started)
    with section_ctx as section_session:
        with tint_ctx as tint_session:
            data = shot.capture_single(
                doc, view, out, app=sw,
                width=width, height=height, out_width=out_w, out_height=out_h,
                zoom_out=zoom_out, margin_rounds=margin_rounds, crop=crop,
                hide_refs=hide_refs, ref_kinds=ref_kinds, notes=notes,
                zoom_features=zoom_features, bg=bg, inspection=inspection,
                fast_mesh=fast_mesh, degrade_reason=degrade_reason,
            )
            if zoom_features:
                try:
                    doc.ViewZoomtofit2()
                except Exception:  # noqa: BLE001
                    pass
    _capture_phase("capture_single_done", _started)
    data["op"] = "capture"
    data["doc"] = sw_com.doc_title(doc)
    data["meshFaces"] = mesh_faces
    data["meshFaceLimit"] = mesh_face_limit
    data["captureDegraded"] = fast_mesh
    data["degraded"] = bool(data.get("degraded") or fast_mesh)
    if fast_mesh:
        data["degradeReason"] = degrade_reason
        data["requestedRenderSize"] = [req_w, req_h]
    data["view"] = view
    data["viewConvention"] = shot.view_convention(view)
    if auto_path:
        data["autoPath"] = True
        data["note"] = "没给 path，自动落到 %s（下次想固定位置就传 path）" % out
    _attach_transient_fields(data, section_session, tint_session)
    sel_restore = sel_guard.restore()
    data["selectionRestore"] = sel_restore
    data["selectionRestored"] = bool(sel_restore.get("ok"))
    try:
        dirty_after = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_after = None
    dirty_fields = shot.dirty_state_fields(
        dirty_before_capture, dirty_after, "capture")
    data.update(dirty_fields)
    data["dirty"] = dirty_after
    if dirty_fields.get("dirtyNotice"):
        _append_note(data, dirty_fields["dirtyNotice"])
    if not sel_restore.get("ok", True):
        _append_note(data, "capture 后恢复原选择集失败，已清空选择集")
    return _finalize_view_data(data, gate, tint_session)
