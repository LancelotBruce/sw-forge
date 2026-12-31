# -*- coding: utf-8 -*-
"""doc_delete 编排实现（从 ops_document.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        OWNED, _NATIVE_DOC_EXTS, _abs_path, _file_locked, _norm_win_path, _receipt, os,
        sw_com, time,):
    """doc_delete 主体；依赖由 ops_document.py 入口注入以保持测试接缝。"""
    args = args or {}
    if args.get("confirm") is not True:
        preview = {
            "required": "confirm=true",
            "note": "永久删除不可恢复：请先向用户确认，再显式传 confirm=true。",
            "path": str(args.get("path") or ""),
            "doc": str(args.get("doc") or ""),
        }
        err = sw_com.SwError(
            "CONFIRM_REQUIRED：永久删除建模文档必须显式传 confirm=true（布尔值），调用前先向用户确认")
        err.data = preview
        raise err

    doc_ref = str(args.get("doc") or "").strip()
    path_ref = str(args.get("path") or "").strip()
    if not doc_ref and not path_ref:
        raise sw_com.SwError("BAD_REQUEST：doc_delete 必须给 path 或 doc")

    running = False
    sw = None
    opened = []
    st = sw_com.get_status()
    running = bool(getattr(st, "running", False))
    if running:
        try:
            sw = sw_com.connect()
            opened = list(sw_com.open_documents(sw) or [])
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "DOC_DELETE_UNAVAILABLE：SolidWorks 在运行但读取打开文档失败（%s）；"
                "无法确认目标未打开，保守拒绝删除" % exc) from exc

    def _info(doc):
        try:
            return str(sw_com.doc_title(doc) or ""), str(sw_com.doc_path(doc) or "")
        except Exception:  # noqa: BLE001
            return "", ""

    path = ""
    if path_ref:
        path = _abs_path(path_ref)
    elif doc_ref:
        if os.path.isabs(doc_ref) or ("/" in doc_ref or "\\" in doc_ref):
            path = _abs_path(doc_ref)
        else:
            low = doc_ref.lower()
            matches = []
            for doc in opened:
                title, p = _info(doc)
                if low in (title.lower(), p.lower(), os.path.basename(p).lower()):
                    matches.append((doc, title, p))
            if len(matches) == 1:
                title, p = matches[0][1], matches[0][2]
                if not p:
                    raise sw_com.SwError(
                        "DOC_UNSAVED：文档 %r 还没有保存路径，不能永久删除；先保存或关闭" % title)
                path = _abs_path(p)
            elif len(matches) > 1:
                raise sw_com.SwError(
                    "DOC_AMBIGUOUS：标题 %r 匹配到多个打开文档（%s）；请改传完整 path"
                    % (doc_ref, "、".join(p or t for _d, t, p in matches)))
            else:
                raise sw_com.SwError(
                    "DOC_NOT_OPEN：SolidWorks 当前没有打开名为 %r 的文档；"
                    "永久删除请直接传已保存文件的完整 path" % doc_ref)

    path = os.path.abspath(path)
    ext = os.path.splitext(path)[1].lower()
    if ext not in _NATIVE_DOC_EXTS:
        raise sw_com.SwError(
            "UNSUPPORTED_FILE_TYPE：doc_delete 只永久删除 SolidWorks 原生文档（.sldprt/.sldasm/.slddrw），"
            "收到 %r" % ext)
    if not os.path.isfile(path):
        raise sw_com.SwError("FILE_NOT_FOUND：文档不存在或不是文件：%s" % path)

    target_doc = None
    target_info = None
    norm_target = _norm_win_path(path)
    for doc in opened:
        title, p = _info(doc)
        if p and _norm_win_path(p) == norm_target:
            target_doc = doc
            target_info = (doc, title, p)
            break

    closed_info = None
    if target_doc is not None:
        try:
            dirty = bool(sw_com.is_dirty(target_doc))
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "DOC_STATE_UNAVAILABLE：读不到目标文档脏状态（%s）；拒绝删除" % exc) from exc
        if dirty:
            raise sw_com.SwError(
                "DOC_DIRTY：文档已修改未保存，拒绝永久删除（%s）；先保存或明确关闭并放弃修改后再删"
                % path)
        if not bool(args.get("close", False)):
            raise sw_com.SwError(
                "DOC_OPEN：目标文档仍打开（%s）；先 close {doc, save:true} 关闭，"
                "或显式传 close=true（仅已保存文档）再删" % path)
        result = sw_com.close_document(sw, target_doc, discard=False)
        if not result.get("closed"):
            raise sw_com.SwError(
                "DOC_CLOSE_FAILED：关闭目标文档失败（%s）；未删除文件" % (result.get("error") or "未知原因"))
        OWNED.pop(os.path.normcase(os.path.abspath(result.get("path") or path)), None)
        closed_info = {
            "title": result.get("title") or target_info[1],
            "path": result.get("path") or path,
            "dirty": result.get("dirty"),
        }
        # 关闭后回读确认目标不再打开（SW 句柄释放有延迟，给一次短等；仍打开则保守拒绝）
        try:
            time.sleep(0.5)
            still = []
            for doc in sw_com.open_documents(sw) or []:
                _t, p = _info(doc)
                if p and _norm_win_path(p) == norm_target:
                    still.append(p)
            if still:
                raise sw_com.SwError(
                    "DOC_STILL_OPEN：已调用关闭但目标仍在打开列表（%s）；未删除文件" % path)
        except sw_com.SwError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "DOC_CLOSE_VERIFY_FAILED：关闭后无法回读打开列表（%s）；未删除文件" % exc) from exc

    if _file_locked(path):
        raise sw_com.SwError(
            "FILE_LOCKED：目标文件仍被占用（%s）；等 SolidWorks/其他进程释放句柄后再删" % path)

    receipt = _receipt(path, True)
    if not receipt.get("sha256"):
        raise sw_com.SwError(
            "DELETE_RECEIPT_FAILED：删除前读不到文件哈希（%s）；未删除文件"
            % (receipt.get("sha256_error") or "未知原因"))
    if bool(args.get("dry_run", False)):
        return {
            "ok": True,
            "op": "doc_delete",
            "dryRun": True,
            "deleted": False,
            "path": path,
            "sha256": receipt.get("sha256"),
            "size": receipt.get("size"),
            "closed": closed_info,
            "message": "预检通过（未删除）：%s（%s bytes，sha256=%s）"
                       % (path, receipt.get("size"), str(receipt.get("sha256"))[:16]),
        }
    try:
        os.remove(path)
    except OSError as exc:
        raise sw_com.SwError("DELETE_FAILED：永久删除失败（%s）：%s" % (path, exc)) from exc
    if os.path.exists(path):
        raise sw_com.SwError("DELETE_FAILED：删除后文件仍存在：%s" % path)

    remaining = []
    if running:
        try:
            remaining = list(sw_com.open_titles(sw) or [])
        except Exception:  # noqa: BLE001
            remaining = []
    return {
        "ok": True,
        "op": "doc_delete",
        "deleted": True,
        "path": path,
        "sha256": receipt.get("sha256"),
        "size": receipt.get("size"),
        "closed": closed_info,
        "remainingOpen": remaining,
        "message": "已永久删除：%s（删前 sha256=%s）"
                   % (path, str(receipt.get("sha256"))[:16]),
    }
