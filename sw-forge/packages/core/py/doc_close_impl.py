# -*- coding: utf-8 -*-
"""close 编排实现（从 ops_document.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        OWNED, _bool_arg, _check_args, _forget_binding, _own_mine, _own_refresh,
        _save_before_close, _sw, os, sw_com, time,):
    """close 主体；依赖由 ops_document.py 入口注入以保持测试接缝。"""
    if "title" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：close 用 doc 定位文档，不接受 title（历史上 title 被忽略并"
            "导致误关全部文档，已刻意拒绝）。请改传 doc=「文档标题或完整路径」。")
    if "delete" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：close 只关闭文档、不删除磁盘文件。清理测试件请用 "
            "dev_close {doc=「标题」, delete=true}（仅允许删测试目录内文件）；"
            "保留改动后关闭用 close {doc, save:true}，丢弃改动用 close {doc, save:false}。")
    if "discard" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：close 不接受 discard（discard 是内部关闭参数名，dev_close 也固定丢弃不保存、没有 save 参数）。"
            "丢弃改动请传 save:false，例如 close {doc:\"标题\", save:false}；保存后关闭请传 save:true。")
    _check_args(args, {"doc", "all", "untitled", "save", "saveAs", "outDir",
                       "force", "launch", "ignoreMissing", "ignore_missing"}, "close")
    ignore_missing = _bool_arg(args, "ignoreMissing", False) or _bool_arg(args, "ignore_missing", False)
    sw = _sw(args)
    _own_refresh(sw)

    before_mb = sw_com.sw_memory_mb()
    explicit_save = "save" in args
    want_save = bool(args.get("save")) if explicit_save else False
    targets = []

    if args.get("doc"):
        want = str(args["doc"]).strip().lower()
        for doc in sw_com.open_documents(sw):
            title = sw_com.doc_title(doc)
            path = sw_com.doc_path(doc)
            if want in (title.lower(), path.lower()) or os.path.basename(path).lower() == want:
                targets.append(doc)
        if not targets:
            if ignore_missing:
                return {
                    "ok": True,
                    "closed": [],
                    "skipped": 1,
                    "missing": str(args["doc"]),
                    "ignoredMissing": True,
                    "note": "文档 %r 未打开，按 ignoreMissing=true 跳过（不算失败）" % str(args["doc"]),
                    "memoryMb": {"before": before_mb, "after": sw_com.sw_memory_mb()},
                }
            raise sw_com.SwError("DOC_NOT_OPEN：没有打开名为 %r 的文档" % str(args["doc"]))
        # 显式点名才允许关不是本桥建的（仍然 require force，避免手滑）
        for doc in targets:
            if not _own_mine(sw, doc) and not bool(args.get("force", False)):
                raise sw_com.SwError(
                    "NOT_MINE：%r 不是本桥新建/打开的文档，不能自动关。"
                    "要关用户自己开的件，请让他手动关，或传 force=true 明确表示知道。"
                    % sw_com.doc_title(doc)
                )
    else:
        # 不点名就必须明说"关全部/只关未落盘"，否则报错并列出当前文档。
        only_untitled = bool(args.get("untitled", False))
        if not only_untitled and not bool(args.get("all", False)):
            opened = []
            for doc in sw_com.open_documents(sw):
                try:
                    opened.append(sw_com.doc_title(doc) or "(无标题)")
                except Exception:  # noqa: BLE001
                    continue
            raise sw_com.SwError(
                "NEED_TARGET：close 要指明关哪个——doc=<标题或路径>；"
                "真要关掉全部请显式 all=true。当前打开：%s"
                % ("、".join(opened) if opened else "（无）")
            )
        for doc in sw_com.open_documents(sw):
            if not _own_mine(sw, doc):
                continue
            if only_untitled and sw_com.doc_path(doc):
                continue
            targets.append(doc)

    if not targets:
        return {
            "ok": True,
            "closed": [],
            "skipped": 0,
            "note": "没有需要关的文档（本桥当前没有%s文档）"
                    % ("未命名的" if not args.get("all") else ""),
            "memoryMb": {"before": before_mb, "after": sw_com.sw_memory_mb()},
        }

    if not explicit_save:
        dirty_titles = []
        for doc in targets:
            try:
                if sw_com.is_dirty(doc):
                    dirty_titles.append(sw_com.doc_title(doc) or "(无标题)")
            except Exception:  # noqa: BLE001
                continue
        if dirty_titles:
            _hint_title = dirty_titles[0]
            raise sw_com.SwError(
                "SAVE_REQUIRED：close 不会对脏文档静默落盘（%s 有未保存改动）。"
                "要保存后关闭请显式传 save:true：close {doc:\"%s\", save:true}；"
                "要丢弃改动请传 save:false：close {doc:\"%s\", save:false}；"
                "非本桥创建的文档再加 force:true；仅清理测试目录测试件可用 dev_close {doc:\"%s\", delete:true}"
                "（dev_close 固定丢弃不保存，也没有 save 参数）。"
                % ("、".join(dirty_titles), _hint_title, _hint_title, _hint_title)
            )

    closed, failed = [], []
    for doc in targets:
        try:
            title_hint = sw_com.doc_title(doc)
        except Exception:  # noqa: BLE001
            title_hint = ""

        saved_info = {"saved": False, "savedPath": "", "error": ""}
        if want_save:
            saved_info = _save_before_close(sw, doc, args)
            if not saved_info["saved"]:
                # 存不上就不关：这是用户明确要的语义（保存了再关）。
                failed.append({
                    "title": title_hint,
                    "error": "没保存，所以没关：%s" % (saved_info["error"] or "未知原因"),
                })
                continue

        # 已经存过（脏标记为 False），关的时候不要再 SetSaveFlag 覆盖语义；
        # 只有显式 save=false 才走丢弃路径。
        discard = not want_save
        result = sw_com.close_document(sw, doc, discard=discard)
        if result["closed"]:
            # 用关闭那一刻现读的标题核对，不能用缓存的
            closed.append({
                "title": result["title"],
                "path": result["path"],
                "dirty": result["dirty"],
                "saved": saved_info["saved"],
                "savedPath": saved_info["savedPath"],
            })
            key = "untitled:" + result["title"]
            OWNED.pop(key, None)
            if result["path"]:
                OWNED.pop(os.path.normcase(os.path.abspath(result["path"])), None)
                _forget_binding(result["path"])
        else:
            failed.append({
                "title": title_hint,
                "error": result.get("error") or "未知原因",
            })

    # 核对：回读还开着的标题。SW 释放内存有 1~2 秒延迟，稍等再测。
    time.sleep(1.5)
    remaining = sw_com.open_titles(sw)
    # 关完立刻对账回写盘：`untitled:<标题>` 这种键留在账本里，下次 SW 复用同名
    # 新件就会被误认成"本桥建的"（标题键没路径兜底，会串）。
    try:
        _own_refresh(sw)
    except Exception:  # noqa: BLE001
        pass
    after_mb = sw_com.sw_memory_mb()
    freed = None
    if before_mb is not None and after_mb is not None:
        freed = before_mb - after_mb

    data = {
        "ok": not failed,
        "closed": closed,
        "failed": failed,
        "remaining": remaining,
        "memoryMb": {"before": before_mb, "after": after_mb, "freed": freed},
    }
    if failed:
        data["error"] = "有 %d 个文档没关掉（见 failed）" % len(failed)
    return data
