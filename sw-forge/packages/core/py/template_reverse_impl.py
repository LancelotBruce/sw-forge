# -*- coding: utf-8 -*-
"""template_reverse 编排实现（从 ops_template.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _SRC_EXT, _SW_INSERT_BREAK_LINK, _SW_INSERT_SOLIDS, _compare, _extract_manifest,
        _file_receipt, _force_close, _safe, _stats, _sw, io, json, os, shutil, sw_com,
        tempfile,):
    """template_reverse 主体；依赖由 ops_template.py 入口注入以保持测试接缝。"""
    src_arg = args.get("source") or args.get("template") or args.get("path") or ""
    if not str(src_arg).strip():
        raise sw_com.SwError("BAD_REQUEST：template_reverse 需要 source（.SLDPRT / .SLDPRTDOT 路径）")
    source = os.path.abspath(os.path.expanduser(str(src_arg)))
    if not os.path.isfile(source):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % source)
    if os.path.splitext(source)[1].lower() not in _SRC_EXT:
        raise sw_com.SwError("BAD_REQUEST：source 只支持 .SLDPRT / .SLDPRTDOT，收到 %s" % source)

    mode = str(args.get("mode") or "rebuild").strip().lower()
    if mode not in ("extract", "rebuild"):
        raise sw_com.SwError("BAD_REQUEST：mode 只支持 extract / rebuild")
    out = ""
    if mode == "rebuild":
        out_arg = str(args.get("out") or "").strip()
        if not out_arg:
            out_arg = os.path.splitext(source)[0] + "_rebuilt.SLDPRT"
        if not os.path.splitext(out_arg)[1]:
            out_arg += ".SLDPRT"
        out = os.path.abspath(os.path.expanduser(out_arg))
        if os.path.splitext(out)[1].lower() != ".sldprt":
            raise sw_com.SwError("BAD_REQUEST：out 必须是 .SLDPRT（当前 SW2024 直接另存 .SLDPRTDOT 不受支持）")
        if os.path.normcase(out) == os.path.normcase(source):
            raise sw_com.SwError("BAD_REQUEST：out 不能等于 source，拒绝覆盖源文件")
        if os.path.exists(out) and not bool(args.get("overwrite", False)):
            raise sw_com.SwError(
                "FILE_EXISTS：目标已存在 %s；确认覆盖请传 overwrite=true" % out)

    tol_mm = float(args.get("tolMm", 0.01))
    tol_rel = float(args.get("tolRel", 1e-6))
    include_manifest = bool(args.get("includeManifest", True))
    manifest_out = str(args.get("manifestOut") or "").strip()
    if mode == "rebuild" and not manifest_out and bool(args.get("writeManifest", True)):
        manifest_out = os.path.splitext(out)[0] + ".manifest.json"
    if manifest_out:
        manifest_out = os.path.abspath(os.path.expanduser(manifest_out))

    app = _sw(args)
    active0 = app.ActiveDoc
    active_title0 = str(sw_com.doc_title(active0) or "") if active0 is not None else ""
    tmpdir = tempfile.mkdtemp(prefix="sw_template_reverse_")
    work_copy = os.path.join(tmpdir, "source_copy.SLDPRT")

    src_title = new_title = out_title = None
    result = {
        "ok": False,
        "op": "template_reverse",
        "mode": mode,
        "source": {"path": source, "file": _file_receipt(source)},
        "originalActive": active_title0,
    }

    try:
        shutil.copy2(source, work_copy)

        # 1) 只读打开临时副本，提取完整逆向清单（源文件不动）
        opened, errs, warns = sw_com.open_document_by_path(app, work_copy, 1, options=3)
        if opened is None:
            raise sw_com.SwError("OPEN_FAILED：无法打开源副本（errors=%s warnings=%s）" % (errs, warns))
        src_doc = sw_com.focus_doc(app, work_copy)
        src_title = str(sw_com.doc_title(src_doc) or "")
        manifest = _extract_manifest(src_doc, source, work_copy)
        try:
            manifest["swRevision"] = str(sw_com._value(app, "RevisionNumber"))
        except Exception:  # noqa: BLE001
            pass
        baseline = manifest.get("stats") or {}
        result["summary"] = manifest.get("summary")
        result["baseline"] = baseline
        if include_manifest:
            result["manifest"] = manifest
        _force_close(app, src_title, src_doc)
        src_title = None
        if active_title0:
            _safe(lambda: sw_com.focus_doc(app, active_title0))

        if mode == "extract":
            result["ok"] = True
            result["note"] = "只读逆向清单模式：已提取特征树/草图段/驱动尺寸/基准面；未创建重建件。"
            if manifest_out:
                os.makedirs(os.path.dirname(manifest_out), exist_ok=True)
                with io.open(manifest_out, "w", encoding="utf-8") as fh:
                    json.dump(manifest, fh, ensure_ascii=False, indent=2)
                result["manifestOut"] = _file_receipt(manifest_out)
            return result

        # 2) 重建：用断链接派生把源特征树与实体重新实例化到独立新零件
        new_info = sw_com.new_document(app, "part")
        new_title = str(new_info.get("title") or "")
        new_doc = sw_com.focus_doc(app, new_title)
        new_doc = app.ActiveDoc
        opts = _SW_INSERT_SOLIDS | _SW_INSERT_BREAK_LINK
        feat = _safe(lambda: sw_com._value(new_doc, "InsertPart2", work_copy, opts))
        if feat is None:
            raise sw_com.SwError("REBUILD_FAILED：InsertPart2 未能创建重建特征")
        result["insert"] = {
            "api": "IPartDoc.InsertPart2",
            "options": opts,
            "optionsMeaning": ["swInsertPartImportSolids", "swInsertPartBreakLink"],
            "featureName": str(_safe(lambda: getattr(feat, "Name", ""), "") or ""),
        }
        rebuilt_forced = bool(_safe(lambda: new_doc.ForceRebuild3(False), False))
        result["newDocRebuild"] = rebuilt_forced
        pre_save_stats = _stats(new_doc)
        if not pre_save_stats.get("solidCount"):
            raise sw_com.SwError("REBUILD_FAILED：重建新零件没有实体")

        save_res = sw_com.save_as(new_doc, out, backup=True)
        result["save"] = save_res
        if not save_res.get("ok"):
            raise sw_com.SwError("SAVE_FAILED：%s" % (save_res.get("error") or save_res))
        _force_close(app, new_title, new_doc)
        new_title = None
        if active_title0:
            _safe(lambda: sw_com.focus_doc(app, active_title0))

        # 3) 删除临时源副本后再打开目标件，证明目标独立、无外部链接依赖
        shutil.rmtree(tmpdir, ignore_errors=True)
        tmpdir = None
        reopened, rerrs, rwarns = sw_com.open_document_by_path(app, out, 1, options=3)
        if reopened is None:
            raise sw_com.SwError("REOPEN_FAILED：保存后无法重新打开 %s（errors=%s warnings=%s）"
                                 % (out, rerrs, rwarns))
        out_doc = sw_com.focus_doc(app, out)
        out_title = str(sw_com.doc_title(out_doc) or "")
        out_rebuild_ok = bool(_safe(lambda: out_doc.ForceRebuild3(False), False))
        out_manifest = _extract_manifest(out_doc, out, "")
        rebuilt_stats = out_manifest.get("stats") or {}
        _force_close(app, out_title, out_doc)
        out_title = None
        if active_title0:
            _safe(lambda: sw_com.focus_doc(app, active_title0))

        compare = _compare(baseline, rebuilt_stats, manifest, out_manifest,
                           tol_mm=tol_mm, tol_rel=tol_rel)
        result["rebuilt"] = rebuilt_stats
        result["rebuiltManifest"] = out_manifest if include_manifest else {
            "summary": out_manifest.get("summary")}
        result["reopen"] = {
            "ok": True, "openErrors": rerrs, "openWarnings": rwarns,
            "forceRebuild": out_rebuild_ok,
            "tempSourceDeletedBeforeReopen": True,
        }
        result["compare"] = compare
        result["out"] = _file_receipt(out)

        if manifest_out:
            os.makedirs(os.path.dirname(manifest_out), exist_ok=True)
            payload = {
                "kind": "sw_forge.reverse_rebuild_report/v1",
                "source": result["source"],
                "out": result["out"],
                "mode": "derived_part_break_link_rebuild",
                "insert": result["insert"],
                "baseline": baseline,
                "rebuilt": rebuilt_stats,
                "compare": compare,
                "manifest": manifest,
                "rebuiltManifest": out_manifest,
            }
            with io.open(manifest_out, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            result["manifestOut"] = _file_receipt(manifest_out)

        result["ok"] = bool(compare.get("ok")) and out_rebuild_ok
        result["note"] = (
            "断链接派生重建：新零件保留原特征树与全部草图驱动尺寸，几何与源件逐项核验；"
            "几何级等价重建，不修改源模板，且已删除临时源副本后重新打开验证独立性。")
        return result
    finally:
        for title, doc in ((out_title, None), (new_title, None), (src_title, None)):
            if title:
                _force_close(app, title, doc)
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if active_title0:
            _safe(lambda: sw_com.focus_doc(app, active_title0))
        try:
            result["activeAfter"] = str(sw_com.doc_title(app.ActiveDoc) or "")
        except Exception:  # noqa: BLE001
            pass
