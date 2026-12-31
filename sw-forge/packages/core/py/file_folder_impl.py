# -*- coding: utf-8 -*-
"""file_folder 编排实现（从 ops_files.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _FOLDER_ALLOWED, _bad, _file_error, _folder_inventory, _folder_norm, _folder_root,
        _folder_under, _folder_win_lock, _parse_bool, _parse_exts, _parse_limit, os, uuid,):
    """file_folder 主体；依赖由 ops_files.py 入口注入以保持测试接缝。"""
    args = args or {}
    unknown = sorted(k for k in args if k not in _FOLDER_ALLOWED)
    if unknown:
        _bad("file_folder 不认识参数 %s（可用：%s）"
             % ("、".join(unknown), "、".join(sorted(_FOLDER_ALLOWED))))
    action = str(args.get("action") or "list").strip().lower()
    if action not in ("list", "create", "rename", "delete"):
        _bad("action 只认 list/create/rename/delete")
    root_abs = _folder_root(args)
    dry_run = _parse_bool(args.get("dryRun", args.get("dry_run")), False)

    if action == "list":
        rel = _folder_norm(args.get("path"), allow_empty=True)
        scope = _folder_under(root_abs, rel)
        if not os.path.exists(scope):
            _file_error("DIR_NOT_FOUND", "文件夹不存在：%s" % (rel or root_abs))
        if not os.path.isdir(scope):
            _bad("路径不是文件夹：%s" % (rel or root_abs))
        exts = _parse_exts(args.get("extensions"))
        include_hidden = _parse_bool(args.get("includeHidden"), False)
        limit = _parse_limit(args.get("limit"), 200)
        inv = _folder_inventory(scope, exts, include_hidden, limit)
        out = {
            "ok": True,
            "action": "list",
            "root": scope,
            "baseRoot": root_abs,
            "path": rel,
            "folders": inv["folders"],
            "folderCount": inv["folderCount"],
            "rootRow": inv["rootRow"],
            "totalFiles": inv["totalFiles"],
            "scannedDirs": inv["scannedDirs"],
            "truncated": inv["truncated"],
            "extensions": sorted(exts) if exts is not None else ["*"],
            "note": "只读列出本地真实目录；未改动任何文件或目录。",
        }
        return out

    rel = _folder_norm(args.get("path"), allow_empty=False)
    target = _folder_under(root_abs, rel)

    if action == "create":
        if os.path.exists(target):
            if os.path.isdir(target):
                return {
                    "ok": True, "action": "create", "root": root_abs, "path": rel,
                    "absPath": target, "created": False, "existed": True, "dryRun": dry_run,
                    "note": "文件夹已存在，未改动磁盘。",
                }
            _file_error("FILE_EXISTS", "目标路径已存在且不是文件夹：%s" % target)
        planned = {
            "ok": True, "action": "create", "root": root_abs, "path": rel,
            "absPath": target, "created": False, "existed": False, "dryRun": dry_run,
        }
        if dry_run:
            planned["note"] = "dryRun 预检通过，未改动磁盘。"
            return planned
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as exc:
            if _folder_win_lock(exc):
                _file_error("FILE_LOCKED", "创建文件夹被占用或没有权限：%s" % target)
            _file_error("CREATE_FAILED", "创建文件夹失败：%s（%s: %s）"
                        % (target, type(exc).__name__, exc))
        if not os.path.isdir(target):
            _file_error("CREATE_FAILED", "创建返回后目录仍不存在：%s" % target)
        planned.update({"created": True, "note": "已创建真实目录（含缺失的父目录）。"})
        return planned

    if action == "rename":
        to_rel = _folder_norm(args.get("to"), allow_empty=False)
        if to_rel == rel:
            _bad("path 与 to 相同：%s" % rel)
        to_target = _folder_under(root_abs, to_rel)
        if not os.path.exists(target):
            _file_error("DIR_NOT_FOUND", "源文件夹不存在：%s" % rel)
        if not os.path.isdir(target):
            _bad("path 必须是文件夹：%s" % rel)
        src_norm = os.path.normcase(os.path.abspath(target))
        dst_norm = os.path.normcase(os.path.abspath(to_target))
        if dst_norm.startswith(src_norm + os.sep):
            _bad("不能把文件夹移动到自身子目录：%s → %s" % (rel, to_rel))
        same_norm = src_norm == dst_norm
        case_only = same_norm and target != to_target
        if not case_only and os.path.exists(to_target):
            if os.path.isdir(to_target):
                _file_error("DIR_EXISTS", "目标文件夹已存在：%s" % to_rel)
            _file_error("FILE_EXISTS", "目标路径已存在且不是文件夹：%s" % to_target)
        parent = os.path.dirname(to_target)
        if not parent or not os.path.isdir(parent):
            _file_error("DIR_NOT_FOUND", "目标父目录不存在：%s（请先 create 父目录）"
                        % (os.path.dirname(to_rel) or root_abs))
        planned = {
            "ok": True, "action": "rename", "root": root_abs,
            "from": rel, "to": to_rel, "absFrom": target, "absTo": to_target,
            "renamed": False, "dryRun": dry_run, "caseOnly": case_only,
        }
        if dry_run:
            planned["note"] = "dryRun 预检通过，未改动磁盘。"
            return planned
        try:
            if case_only:
                tmp = os.path.join(parent, ".folder-rename-%s.tmp" % uuid.uuid4().hex[:12])
                if os.path.exists(tmp):
                    _file_error("RENAME_FAILED", "临时目录名冲突：%s" % tmp)
                os.rename(target, tmp)
                try:
                    os.rename(tmp, to_target)
                except Exception:
                    try:
                        os.rename(tmp, target)
                    except Exception:  # noqa: BLE001
                        pass
                    raise
            else:
                os.rename(target, to_target)
        except OSError as exc:
            if _folder_win_lock(exc):
                _file_error("FILE_LOCKED", "重命名文件夹失败：目录被占用或没有权限：%s" % target)
            _file_error("RENAME_FAILED", "重命名文件夹失败：%s → %s（%s: %s）"
                        % (target, to_target, type(exc).__name__, exc))
        if not os.path.isdir(to_target) or (not case_only and os.path.exists(target)):
            _file_error("RENAME_FAILED", "重命名返回后校验失败：%s → %s" % (target, to_target))
        planned.update({
            "renamed": True,
            "note": "已重命名/移动真实文件夹；目录内文件与文件内容未改动。索引如已缓存，请记得 refresh。",
        })
        return planned

    # action == "delete"
    if not os.path.exists(target):
        _file_error("DIR_NOT_FOUND", "文件夹不存在：%s" % rel)
    if not os.path.isdir(target):
        _bad("path 必须是文件夹：%s" % rel)
    if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(root_abs)):
        _bad("不能删除根目录：%s" % root_abs)
    try:
        names = sorted(os.listdir(target))
    except OSError as exc:
        if _folder_win_lock(exc):
            _file_error("FILE_LOCKED", "读取文件夹失败：%s" % target)
        _file_error("DELETE_FAILED", "读取文件夹失败：%s（%s: %s）"
                    % (target, type(exc).__name__, exc))
    if names:
        sample = "、".join(names[:5]) + ("…" if len(names) > 5 else "")
        _file_error("DIR_NOT_EMPTY", "文件夹非空，拒绝删除：%s（%d 项：%s）；请先移出/删除内容"
                    % (rel, len(names), sample))
    planned = {
        "ok": True, "action": "delete", "root": root_abs, "path": rel,
        "absPath": target, "deleted": False, "dryRun": dry_run,
    }
    if dry_run:
        planned["note"] = "dryRun 预检通过，未改动磁盘。"
        return planned
    try:
        os.rmdir(target)
    except OSError as exc:
        if _folder_win_lock(exc):
            _file_error("FILE_LOCKED", "删除文件夹失败：目录被占用或没有权限：%s" % target)
        _file_error("DELETE_FAILED", "删除文件夹失败：%s（%s: %s）"
                    % (target, type(exc).__name__, exc))
    planned.update({"deleted": True, "note": "已删除空文件夹。"})
    return planned
