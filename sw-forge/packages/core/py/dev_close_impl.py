# -*- coding: utf-8 -*-
"""dev_close 编排实现（从 ops_dev.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _forget_binding, _mark_ledger_closed, _open_test_docs, _sw, _tests_on_disk,
        doc_helpers, os, sw_com,):
    """dev_close 主体；依赖由 ops_dev.py 入口注入以保持测试接缝。"""
    _target_hint = str(args.get("doc") or args.get("title") or "标题").strip() or "标题"
    if "save" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：dev_close 是测试件的丢弃式清理，关闭时固定丢弃未保存改动，"
            "因此没有 save 参数（收到 save=%r）。它只认本桥测试目录里的测试件/草稿。"
            "要保存后关闭请用 close {doc:\"%s\", save:true}；"
            "要丢弃未保存改动直接关闭正式件请用 close {doc:\"%s\", save:false}"
            "（非本桥创建的文档再加 force:true）；仅删除测试件才用 dev_close {doc:\"%s\", delete:true}。"
            % (args.get("save"), _target_hint, _target_hint, _target_hint))
    if any(k in args for k in ("force", "outDir", "saveAs")):
        _bad = next(k for k in ("force", "outDir", "saveAs") if k in args)
        raise sw_com.SwError(
            "BAD_REQUEST：dev_close 只做测试目录内测试件的丢弃式清理，不接受 %s（%s 是 close 的参数）。"
            "正式件关闭请用 close {doc:\"%s\", save:true|false, force:true}（要保留改动传 save:true）；"
            "仅删除测试件用 dev_close {doc:\"%s\", delete:true}。"
            % (_bad, _bad, _target_hint, _target_hint))
    doc_helpers._check_args(args, {"doc", "title", "all", "delete", "stale", "launch"}, "dev_close")
    sw = _sw(args)
    title = str(args.get("doc") or args.get("title") or "").strip()
    close_all = bool(args.get("all", False)) or not title
    want_delete = bool(args.get("delete", False))
    folder = doc_helpers._tests_dir(args)

    if bool(args.get("stale", False)) and not title:
        live = {base.lower() for _, base in _open_test_docs(sw, folder)}
        removed, failed = [], []
        for fn in _tests_on_disk(folder):
            if fn.lower() in live:
                continue
            try:
                fp = os.path.join(folder, fn)
                os.remove(fp)
                _forget_binding(fp)
                removed.append(fn)
                _mark_ledger_closed(folder, stem=os.path.splitext(fn)[0], deleted=True)
            except OSError as exc:  # noqa: PERF203
                failed.append({"title": fn, "error": str(exc)})
        return {"ok": True, "closed": [], "failed": failed, "deleted": removed,
                "note": "删掉 %d 个未打开的测试件文件；还开着的 %d 个没动" % (len(removed), len(live))}

    if close_all:
        res = sw_com.sweep_scratch_docs(sw)
        return {"ok": True, "closed": res.get("closed", []), "failed": res.get("failed", [])}

    items = sw_com._scratch_reconcile(sw)
    live = sw_com._scratch_live(sw)
    doc = live.get(title)
    if doc is None and not any(it.get("title") == title for it in items):
        # 命名测试件不在草稿账本里（已落盘就不算草稿）：按标题/路径找现场文档
        low = title.lower()
        for cand in sw_com.open_documents(sw):
            cand_title = sw_com.doc_title(cand)
            cand_path = sw_com.doc_path(cand) or ""
            if low in (cand_title.lower(), cand_path.lower()) or \
                    os.path.basename(cand_path).lower() == low:
                doc = cand
                title = cand_title
                break
        if doc is None:
            return {"ok": True, "closed": [], "failed": [],
                    "note": "%s 既不在草稿账本里也没开着" % title}
    if doc is None:
        return {"ok": True, "closed": [], "failed": [], "note": "%s 已不在打开列表里" % title}

    path = ""
    try:
        path = sw_com.doc_path(doc) or ""
    except Exception:  # noqa: BLE001
        path = ""
    in_tests = bool(path) and path.lower().startswith(folder.lower())
    if want_delete and path and not in_tests:
        raise sw_com.SwError(
            "NOT_TEST：%s 不在测试目录（%s）里，dev_close 不删它" % (path, folder))

    res = sw_com.close_document(sw, doc, discard=True)
    closed = [title] if res.get("closed") else []
    failed = [] if res.get("closed") else [{"title": title, "error": res.get("error") or "未关闭"}]
    deleted = ""
    if closed and want_delete and in_tests and os.path.isfile(path):
        try:
            os.remove(path)
            deleted = path
        except OSError as exc:  # noqa: PERF203
            failed.append({"title": title, "error": "关了但删文件失败：%s" % exc})
    if closed and in_tests:
        _forget_binding(path)
        _mark_ledger_closed(folder, title=title, stem=os.path.splitext(os.path.basename(path))[0],
                            deleted=bool(deleted))
    return {"ok": True, "closed": closed, "failed": failed, "deleted": deleted}
