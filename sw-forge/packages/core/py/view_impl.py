# -*- coding: utf-8 -*-
"""view 编排实现（从 ops_view.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        Any, _TransientSection, _TransientTint, _attach_transient_fields, _diag_color_gate,
        _finalize_view_data, _section_spec, _sw, _target_doc, _tint_spec, contextlib, log,
        shot, sw_com, time,):
    """view 主体；依赖由 ops_view.py 入口注入以保持测试接缝。"""
    _t_start = time.perf_counter()
    timing: dict[str, Any] = {}

    def _mark(key, t0):
        timing[key] = round((time.perf_counter() - t0) * 1000.0, 1)

    _t = time.perf_counter()
    sw = _sw(args)
    doc = _target_doc(sw, args)
    dirty_before = None
    try:
        dirty_before = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_before = None

    # SW 里挂着对话框（文件打开框之类）时，切视角和 Zoomtofit 会被静默吞掉，
    # SaveBMP 截出来是上一帧的残留——一张"看着像但其实不是当前模型"的图比没图
    # 更坏，所以这里直接拒，而不是硬截。
    try:
        if bool(sw_com._value(sw, "CommandInProgress")):
            raise sw_com.SwError(
                "SW_BUSY：SolidWorks 正在等一个对话框或命令（CommandInProgress=true），"
                "这时候视角和 Zoomtofit 都不生效。先让用户把手上的对话框关掉再看图。"
            )
    except sw_com.SwError:
        raise
    except Exception:  # noqa: BLE001
        pass
    _mark("resolveMs", _t)

    _t = time.perf_counter()
    facts = {}
    try:
        facts = sw_com.geometry_snapshot(doc)
    except Exception as exc:  # noqa: BLE001
        log("view 取几何数字失败: %s" % exc)
    _mark("geometryMs", _t)

    # 看板图同样属于交付预览：与 capture 共用诊断着色门禁（条 13），带色默认拒出图。
    _t = time.perf_counter()
    gate = _diag_color_gate(doc, args, "view")
    _mark("gateMs", _t)
    section_spec = _section_spec(args, doc=doc, facts=facts)
    tint_spec = _tint_spec(args)

    _t = time.perf_counter()
    title = str(args.get("title") or "").strip()
    if not title:
        try:
            p = sw_com.doc_path(doc)
            title = "%s   %s" % (sw_com.doc_title(doc), p if p else "（未保存）")
        except Exception:  # noqa: BLE001
            title = ""

    # 2026-12-14 加：截图前清选择集 + 临时关参考几何，结束后原样还原。
    # 否则刚 `feat_pick` 选中的面会带高亮框、`基准面1/基准轴1` 也一起入镜，
    # 出图里凭空多出来的线与面得逐个解释（#4 手轮的等轴测就吃了这个）。
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    ref_before = {}
    ref_before_doc = {}
    try:
        ref_before = sw_com.set_ref_geometry(
            sw, {"planes": False, "sketches": False, "origins": False, "axes": False})
        # 文档级是另一套开关，全局关了文档里仍可能显示（见 set_ref_geometry_doc）
        ref_before_doc = sw_com.set_ref_geometry_doc(
            doc, {"planes": False, "sketches": False, "origins": False, "axes": False})
    except Exception as exc:  # noqa: BLE001
        log("view 隐藏参考几何失败: %s" % exc)
    _mark("prepMs", _t)

    _t = time.perf_counter()
    raw_path = str(args.get("path") or "").strip()
    auto_path = not raw_path
    section_session = None
    tint_session = None
    section_ctx = (_TransientSection(doc, section_spec, dirty_before)
                   if section_spec is not None else contextlib.nullcontext())
    tint_ctx = (_TransientTint(doc, tint_spec, args)
                if tint_spec is not None else contextlib.nullcontext())
    try:
        with section_ctx as section_session:
            with tint_ctx as tint_session:
                result = shot.look(
                    doc,
                    out_path=raw_path,
                    views=args.get("views"),
                    total_w=args.get("width") or 1400,
                    cols=args.get("cols") or 2,
                    app=sw,
                    title=title,
                    facts=facts,
                    quality=args.get("quality") or 88,
                    keep_bmp=bool(sw_com.arg(args, "keepBmp", False)),
                    annotate=bool(args.get("annotate", True)),
                )
        _mark("shotMs", _t)
        look_timing = result.pop("timing", None)
        _attach_transient_fields(result, section_session, tint_session)
    finally:
        _t_restore = time.perf_counter()
        if ref_before_doc:
            try:
                sw_com.restore_ref_geometry_doc(doc, ref_before_doc)
            except Exception as exc:  # noqa: BLE001
                log("view 还原文档级参考几何失败: %s" % exc)
        if ref_before:
            try:
                sw_com.restore_ref_geometry(sw, ref_before)
            except Exception as exc:  # noqa: BLE001
                log("view 还原参考几何失败: %s" % exc)
        _mark("restoreMs", _t_restore)
    _t = time.perf_counter()
    try:
        if sw_com._doc_type(doc) == sw_com.SW_DOC_PART:
            result["geometry_diag"] = sw_com.geometry_diag(
                doc, volume_mm3=facts.get("volume_mm3") if isinstance(facts, dict) else None)
    except Exception as exc:  # noqa: BLE001
        log("view geometry_diag 失败: %s" % exc)
        result["geometryDiagError"] = str(exc)
    _mark("geometryDiagMs", _t)
    _t = time.perf_counter()
    dirty_after = None
    try:
        dirty_after = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_after = None
    _mark("dirtyCheckMs", _t)
    dirty_fields = shot.dirty_state_fields(dirty_before, dirty_after, "view")
    result.update(dirty_fields)
    if dirty_fields.get("dirtyNotice"):
        notes = result.get("notes")
        if not isinstance(notes, list):
            notes = [] if notes in (None, "") else [str(notes)]
        if dirty_fields["dirtyNotice"] not in notes:
            notes.append(dirty_fields["dirtyNotice"])
        result["notes"] = notes
    timing["look"] = look_timing
    timing["totalMs"] = round((time.perf_counter() - _t_start) * 1000.0, 1)
    result["timing"] = timing
    result["viewConvention"] = shot.view_convention(args.get("views"))
    return _finalize_view_data(result, gate, tint_session)
