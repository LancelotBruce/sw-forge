# -*- coding: utf-8 -*-
"""new 编排实现（从 ops_document.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _NEW_ARGS, _attach_name, _backup_target_path, _check_args, _doc_name,
        _doc_target_path, _forget_binding, _new_file_exists_error, _out_dir, _solid_count,
        _sw, os, sw_com,):
    """new 主体；依赖由 ops_document.py 入口注入以保持测试接缝。"""
    _check_args(args, _NEW_ARGS, "new")
    sw = _sw(args)
    kind = str(args.get("type") or "part").strip().lower()
    name = _doc_name(args)

    if name:
        folder = _out_dir(args)
        target = _doc_target_path(name, folder, kind)
        overwrite = bool(args.get("overwrite", False))
        backup_arg = args.get("backupPath")
        if backup_arg is None:
            backup_arg = args.get("backup_path")
        if os.path.exists(target):
            if os.path.isdir(target):
                raise sw_com.SwError("FILE_EXISTS：目标路径是目录，不是可写的零件文件：%s；未新建文档。" % target)
            if not overwrite:
                raise _new_file_exists_error(sw, target, kind)
            backup_path = _backup_target_path(target, backup_arg)
            if os.path.abspath(backup_path) == os.path.abspath(target):
                raise sw_com.SwError("BAD_REQUEST：backupPath 不能与目标文件路径相同：%s；原文件未动、未新建文档。" % target)
            if os.path.exists(backup_path):
                raise sw_com.SwError(
                    "FILE_EXISTS：备份路径已存在 %s；原文件未动、未新建文档，请换 backupPath 或先移走备份。" % backup_path)
            try:
                import shutil
                os.makedirs(os.path.dirname(backup_path) or ".", exist_ok=True)
                shutil.move(target, backup_path)
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError(
                    "BACKUP_FAILED：无法把已存在文件移到备份路径 %s（%s: %s）；"
                    "原文件未动、未新建文档、活动文档未变。"
                    % (backup_path, type(exc).__name__, exc))
        else:
            backup_path = None
        try:
            res = sw_com.new_document(sw, kind=kind, template=str(args.get("template") or ""))
            out = _attach_name(sw, res, name, folder, kind=kind)
        except Exception:
            # 覆盖前已把旧文件移走：本次新建/落盘失败时尽力把旧文件还原回原位
            if backup_path and os.path.exists(backup_path) and not os.path.exists(target):
                try:
                    import shutil
                    shutil.move(backup_path, target)
                except Exception:  # noqa: BLE001
                    pass
            raise
        if backup_path:
            out["backupPath"] = backup_path
            out["overwritten"] = True
        _forget_binding(out.get("path") or "")
        return out

    # 护栏：agent 循环里反复调 new 会在 SW 里堆出一排"零件N"空壳，关都关不完。
    # 当前文档若正是同类型、未保存、无实体的空壳，直接复用；要强制新建传 force=true。
    if not bool(args.get("force", False)):
        want = {"part": sw_com.SW_DOC_PART,
                "assembly": sw_com.SW_DOC_ASSEMBLY,
                "drawing": sw_com.SW_DOC_DRAWING}.get(kind)
        cur = getattr(sw, "ActiveDoc", None)
        if (want is not None and cur is not None
                and not sw_com.doc_path(cur)
                and sw_com._doc_type(cur) == want
                and _solid_count(cur) == 0):
            sw_com._clear_selection(cur)
            return {
                "ok": True,
                "reused": True,
                "kind": kind,
                "title": sw_com.doc_title(cur),
                "path": "",
                "type": sw_com.DOC_TYPE_NAMES.get(want, "未知"),
                "untitled": True,
                "note": "复用当前空白文档；要强制再建一个传 force=true",
            }

    return sw_com.new_document(sw, kind=kind, template=str(args.get("template") or ""))
