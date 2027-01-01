# -*- coding: utf-8 -*-
"""
D6 文档 / 模型组织（不连接 SolidWorks，不占用实机窗口）。

file_index（只读）：
  list     实时扫描目录，列出 SolidWorks 文档与常用模型文件
  search   同 list，按 query 过滤文件名/相对路径（子串，大小写不敏感）
  refresh  按当前目录状态写入 JSON 索引（默认 $SW_FORGE_WORK/doc-index.json）
  index    读取已有 JSON 索引，按 query/extensions/limit 过滤

file_rename（文件级重命名）：
  对磁盘上的单个文件做同目录改名或同卷移动；默认不覆盖已有目标，
  支持 dryRun 预检、overwrite 覆盖、newName 同目录改名；不改文件内容。

file_folder（本地文件夹组织，D6 剩余项）：
  按本地真实目录组织模型（不是 studio 的 .folders.json 元数据）：
  list 列文件夹树与 CAD 文件计数，create 创建真实目录（可建多级），
  rename 同根内改名/移动目录，delete 只删空目录（非空拒绝）；
  root 默认 $SW_FORGE_WORK，path/to 为 root 下相对路径，拒绝越界路径。
  移动模型文件仍用 file_rename；本 op 不连接 SolidWorks。

只读工具 file_index 绝不改名/移动任何文件；唯一写盘是 refresh 原子写索引文件。
file_index 同时承担原 cad_docs 的“文档库清单”角色，但边界明确：它是文件系统级
索引，只返回路径/后缀/类型/大小/mtime，不连 SolidWorks、不解析 SLDPRT/SLDASM/
SLDDRW 内部计量；文档内的单位/材质/配置/路径/更新摘要请走 status / inspect / units
（需要该文档已打开）。
file_folder 只改真实目录本身，不改目录内文件内容。
默认扫描根 = $SW_FORGE_WORK；默认后缀 = .sldprt/.sldasm/.slddrw/.step/.stp/
.stl/.igs/.iges/.3mf/.dxf/.dwg 等。extensions 传 ["*"] 可扫全部文件。
"""

from __future__ import annotations

import json
import os
import time
import uuid

import paths

OPS = {}

DEFAULT_EXTS = (
    "sldprt", "sldasm", "slddrw", "slddrt", "drwdot", "prtdot", "asmdot", "sldlfp",
    "step", "stp", "stl", "igs", "iges", "3mf", "dxf", "dwg",
)
_SKIP_DIRS = {".git", ".svn", "node_modules", "__pycache__", ".venv", "venv"}
_MAX_LIMIT = 5000
_DEFAULT_LIMIT = 200
_MAX_VISITED = 50000
_FILE_INDEX_BOUNDARY = (
    "文件系统级索引（路径/后缀/类型/大小/mtime），不连 SW、不解析 SolidWorks 文档内部元数据；"
    "cad_docs 的文档库清单角色由 file_index 承担，文档内部单位/材质/配置/更新摘要走 status / inspect / units。"
)


def op(func):
    OPS[func.__name__] = func
    return func


def _bad(message):
    import sw_com
    raise sw_com.SwError("BAD_REQUEST：" + message)


def _expand(raw):
    return os.path.abspath(os.path.expanduser(os.path.expandvars(str(raw))))


def _index_file(args=None):
    args = args or {}
    raw = str(args.get("indexFile") or os.environ.get("SW_FORGE_DOC_INDEX", "")).strip()
    if raw:
        return _expand(raw)
    return _expand(os.path.join(paths.work_dir(), "doc-index.json"))


def _parse_bool(value, default):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _parse_limit(value, default, cap=_MAX_LIMIT):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(1, min(cap, n))


def _parse_exts(value):
    """None = 全部后缀；否则返回小写后缀集合（不含点）。"""
    if value is None or value == "":
        return set(DEFAULT_EXTS)
    if isinstance(value, str):
        pieces = [p.strip() for p in value.replace(";", ",").split(",")]
    elif isinstance(value, (list, tuple)):
        pieces = [str(p).strip() for p in value]
    else:
        pieces = [str(value).strip()]
    cleaned = []
    for piece in pieces:
        if not piece:
            continue
        low = piece.lower()
        if low in ("*", "all", "any"):
            return None
        cleaned.append(low.lstrip("."))
    return set(cleaned) if cleaned else set(DEFAULT_EXTS)


def _kind_of(ext):
    if ext == "sldprt" or ext.endswith("prtdot"):
        return "part"
    if ext == "sldasm" or ext.endswith("asmdot"):
        return "assembly"
    if ext in ("slddrw", "slddrt", "drwdot") or ext.endswith("drwdot"):
        return "drawing"
    if ext in ("step", "stp", "igs", "iges"):
        return "exchange"
    if ext in ("stl", "3mf"):
        return "mesh"
    if ext in ("dxf", "dwg"):
        return "cad2d"
    return "other"


def _iso_time(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _scan(root, query, exts, limit, recursive=True, include_hidden=False,
          include_dirs=False):
    if not os.path.exists(root):
        _bad("扫描根目录不存在：%s" % root)
    if not os.path.isdir(root):
        _bad("扫描根不是目录：%s" % root)
    query_low = str(query or "").strip().lower()
    entries = []
    matched = 0
    scanned = 0
    visited_dirs = 0
    visited_cap = False
    root_depth = root.rstrip(os.sep).count(os.sep)

    for current, dirnames, filenames in os.walk(root, followlinks=False):
        depth = current.rstrip(os.sep).count(os.sep) - root_depth
        if not recursive or depth >= 12:
            dirnames[:] = []
        else:
            kept = []
            for d in sorted(dirnames):
                if d in _SKIP_DIRS:
                    continue
                if not include_hidden and d.startswith("."):
                    continue
                kept.append(d)
            dirnames[:] = kept
        visited_dirs += 1
        if visited_dirs > _MAX_VISITED:
            visited_cap = True
            break

        names = list(sorted(filenames))
        if include_dirs:
            names = list(sorted(dirnames)) + names
        for name in names:
            full = os.path.join(current, name)
            if include_dirs and os.path.isdir(full):
                ext = ""
                kind = "directory"
            else:
                if not os.path.isfile(full):
                    continue
                if not include_hidden and name.startswith("."):
                    continue
                ext = os.path.splitext(name)[1].lower().lstrip(".")
                if exts is not None and ext not in exts:
                    continue
                kind = _kind_of(ext)
            scanned += 1
            rel = os.path.relpath(full, root).replace("\\", "/")
            if query_low and query_low not in name.lower() and query_low not in rel.lower():
                continue
            matched += 1
            if len(entries) >= limit:
                continue
            try:
                st = os.stat(full)
                size = int(st.st_size)
                mtime = _iso_time(st.st_mtime)
            except OSError:
                size = None
                mtime = ""
            entries.append({
                "path": full,
                "rel": rel,
                "name": name,
                "ext": ext,
                "kind": kind,
                "size": size,
                "mtime": mtime,
            })

    return {
        "root": root,
        "query": str(query or ""),
        "total": matched,
        "shown": len(entries),
        "scanned": scanned,
        "truncated": bool(matched > len(entries) or visited_cap),
        "visitedCap": visited_cap,
        "entries": entries,
    }


def _by_kind(entries):
    counts = {}
    for row in entries:
        key = row.get("kind") or "other"
        counts[key] = counts.get(key, 0) + 1
    return counts


def _atomic_json(path, payload):
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _resolve_root(args):
    raw = str(args.get("root") or "").strip()
    if not raw:
        return _expand(paths.work_dir())
    return _expand(raw)


@op
def file_index(args):
    """只读文档/模型组织：列出、检索或索引 SolidWorks 零件/装配/工程图与 STEP/STL/IGES/3MF/DXF/DWG 文件（list/search/refresh/index）。"""
    args = args or {}
    action = str(args.get("action") or "list").strip().lower()
    if action not in ("list", "search", "refresh", "index"):
        _bad("action 只认 list/search/refresh/index")

    exts = _parse_exts(args.get("extensions"))
    query = str(args.get("query") or "").strip()
    recursive = _parse_bool(args.get("recursive"), True)
    include_hidden = _parse_bool(args.get("includeHidden"), False)
    include_dirs = _parse_bool(args.get("includeDirs"), False)
    index_file = _index_file(args)
    limit_default = 5000 if action == "refresh" else _DEFAULT_LIMIT
    limit = _parse_limit(args.get("limit"), limit_default)

    if action in ("list", "search"):
        root = _resolve_root(args)
        if action == "search" and not query:
            _bad("search 必须给 query（可按文件名/相对路径子串检索）")
        res = _scan(root, query, exts, limit, recursive, include_hidden, include_dirs)
        return {
            "ok": True,
            "action": action,
            "root": root,
            "query": query,
            "total": res["total"],
            "shown": res["shown"],
            "scanned": res["scanned"],
            "truncated": res["truncated"],
            "byKind": _by_kind(res["entries"]),
            "entries": res["entries"],
            "indexFile": index_file,
            "metadataScope": "filesystem",
            "metadataBoundary": _FILE_INDEX_BOUNDARY,
            "note": "只读扫描；未修改/移动任何文件。仅文件系统元数据，不含 SW 文档内部单位/材质/配置。",
        }

    if action == "refresh":
        root = _resolve_root(args)
        index_limit = _parse_limit(args.get("limit"), _MAX_LIMIT)
        res = _scan(root, "", exts, index_limit, recursive, include_hidden, include_dirs)
        payload = {
            "version": 1,
            "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "generatedTs": time.time(),
            "metadataScope": "filesystem",
            "metadataBoundary": _FILE_INDEX_BOUNDARY,
            "root": root,
            "recursive": recursive,
            "includeHidden": include_hidden,
            "includeDirs": include_dirs,
            "extensions": sorted(exts) if exts is not None else ["*"],
            "count": len(res["entries"]),
            "totalMatched": res["total"],
            "truncated": res["truncated"],
            "byKind": _by_kind(res["entries"]),
            "entries": res["entries"],
        }
        _atomic_json(index_file, payload)
        shown_entries = res["entries"] if (not query) else [
            row for row in res["entries"]
            if query.lower() in row["name"].lower() or query.lower() in row["rel"].lower()
        ]
        shown_limit = _parse_limit(args.get("show"), _DEFAULT_LIMIT)
        shown = shown_entries[:shown_limit]
        return {
            "ok": True,
            "action": "refresh",
            "root": root,
            "indexFile": index_file,
            "generatedAt": payload["generatedAt"],
            "count": payload["count"],
            "total": res["total"],
            "shown": len(shown),
            "scanned": res["scanned"],
            "truncated": res["truncated"],
            "byKind": payload["byKind"],
            "entries": shown,
            "metadataScope": "filesystem",
            "metadataBoundary": _FILE_INDEX_BOUNDARY,
            "note": "索引已原子写入；源文件未改动。仅文件系统元数据，不含 SW 文档内部单位/材质/配置。",
        }

    # action == "index"
    if not os.path.isfile(index_file):
        return {
            "ok": True,
            "action": "index",
            "indexFile": index_file,
            "exists": False,
            "root": _resolve_root(args),
            "query": query,
            "total": 0,
            "shown": 0,
            "byKind": {},
            "entries": [],
            "metadataScope": "filesystem",
            "metadataBoundary": _FILE_INDEX_BOUNDARY,
            "note": "索引尚不存在，请先调用 action=refresh。",
        }
    try:
        with open(index_file, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        _bad("索引文件读取/解析失败：%s（%s），请重新 refresh" % (index_file, exc))
    rows = payload.get("entries")
    if not isinstance(rows, list):
        _bad("索引文件结构异常：缺少 entries 数组，请重新 refresh")
    q = query.lower()
    matched = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if exts is not None and str(row.get("ext") or "").lower() not in exts:
            continue
        if q:
            hay = (str(row.get("name") or "") + " " + str(row.get("rel") or "")).lower()
            if q not in hay:
                continue
        matched.append(row)
    shown = matched[:limit]
    return {
        "ok": True,
        "action": "index",
        "indexFile": index_file,
        "exists": True,
        "root": payload.get("root") or _resolve_root(args),
        "generatedAt": payload.get("generatedAt") or "",
        "query": query,
        "total": len(matched),
        "shown": len(shown),
        "storedCount": payload.get("count"),
        "truncated": len(matched) > len(shown) or bool(payload.get("truncated")),
        "byKind": _by_kind(shown),
        "entries": shown,
        "metadataScope": "filesystem",
        "metadataBoundary": _FILE_INDEX_BOUNDARY,
        "note": "只读读取索引；源文件未改动。仅文件系统元数据，不含 SW 文档内部单位/材质/配置。",
    }


_RENAME_ALLOWED = {
    "source", "path", "src", "from",
    "target", "to", "dest", "destination", "newName", "new_name",
    "overwrite", "dryRun", "dry_run",
}


def _file_error(code, message):
    import sw_com
    raise sw_com.SwError(code + "：" + message)


def _first_arg(args, keys):
    for key in keys:
        value = args.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _stamp(path):
    st = os.stat(path)
    mtime_ns = getattr(st, "st_mtime_ns", None)
    if mtime_ns is None:
        mtime_ns = int(st.st_mtime * 1e9)
    return {
        "path": path,
        "name": os.path.basename(path),
        "dir": os.path.dirname(path),
        "ext": os.path.splitext(path)[1].lower().lstrip("."),
        "sizeBytes": int(st.st_size),
        "mtime": _iso_time(st.st_mtime),
        "mtimeNs": int(mtime_ns),
    }


@op
def file_rename(args):
    """D6 文件级重命名/同卷移动（纯离线，不连 SW）：默认不覆盖，支持 newName 同目录改名、dryRun 预检、overwrite 覆盖。"""
    args = args or {}
    unknown = sorted(k for k in args if k not in _RENAME_ALLOWED)
    if unknown:
        _bad("file_rename 不认识参数 %s（可用：%s）"
             % ("、".join(unknown), "、".join(sorted(_RENAME_ALLOWED))))

    raw_source = _first_arg(args, ("source", "path", "src", "from"))
    if not raw_source:
        _bad("缺少 source（源文件路径；兼容 path/src/from）")
    raw_target = _first_arg(args, ("target", "to", "dest", "destination"))
    raw_new = _first_arg(args, ("newName", "new_name"))
    if raw_target and raw_new:
        _bad("target 与 newName 只能给一个（newName 表示同目录改名）")

    source = _expand(raw_source)
    if not os.path.exists(source):
        _file_error("FILE_NOT_FOUND", "源文件不存在：%s" % source)
    if os.path.isdir(source):
        _bad("source 必须是文件，不能是目录：%s" % source)
    if not os.path.isfile(source):
        _bad("source 不是普通文件：%s" % source)

    if raw_new:
        if any(ch in raw_new for ch in ("/", "\\")) or raw_new in (".", ".."):
            _bad("newName 只能是文件名，不能带路径分隔符；要换目录请用 target")
        if raw_new in (".", "..") or raw_new.strip() == "":
            _bad("newName 不能为空或 . / ..")
        target = _expand(os.path.join(os.path.dirname(source), raw_new))
    elif raw_target:
        target = _expand(raw_target)
    else:
        _bad("缺少 target 或 newName（target 支持同卷移动/改名；newName 表示同目录改名）")

    parent = os.path.dirname(target)
    if not parent or not os.path.isdir(parent):
        _file_error("DIR_NOT_FOUND", "目标目录不存在：%s" % (parent or target))
    if not os.path.basename(target) or os.path.basename(target).strip() == "":
        _bad("目标路径缺少文件名：%s" % target)
    if target.endswith(("/", "\\")):
        _bad("target 必须是文件路径，不能是目录：%s" % target)

    overwrite = _parse_bool(args.get("overwrite"), False)
    dry_run = _parse_bool(args.get("dryRun", args.get("dry_run")), False)
    same_norm = os.path.normcase(os.path.normpath(source)) == os.path.normcase(os.path.normpath(target))
    if same_norm and source == target:
        _bad("源路径与目标路径相同：%s" % source)
    case_only = same_norm and source != target

    if not case_only and os.path.exists(target):
        if os.path.isdir(target):
            _file_error("TARGET_IS_DIR", "目标路径是目录，不能当文件覆盖：%s" % target)
        if not overwrite:
            _file_error("FILE_EXISTS",
                        "目标已存在：%s（改名不允许静默覆盖；确认覆盖请传 overwrite:true）" % target)

    before = _stamp(source)
    planned = {
        "ok": True,
        "action": "rename",
        "source": source,
        "target": target,
        "sameDir": os.path.normcase(parent) == os.path.normcase(os.path.dirname(source)),
        "caseOnly": case_only,
        "overwrite": overwrite,
        "dryRun": dry_run,
        "renamed": False,
        "before": before,
    }
    if dry_run:
        planned["note"] = "dryRun 预检通过，未改动磁盘。"
        return planned

    try:
        if case_only:
            # Windows 大小写不敏感：直接 rename 可能撞到自身；经同目录临时名两步改，失败回滚。
            tmp = os.path.join(parent, ".file-rename-%s.tmp" % uuid.uuid4().hex[:12])
            if os.path.exists(tmp):
                _file_error("RENAME_FAILED", "临时文件名冲突：%s" % tmp)
            os.rename(source, tmp)
            try:
                os.rename(tmp, target)
            except Exception:
                try:
                    os.rename(tmp, source)
                except Exception:  # noqa: BLE001
                    pass
                raise
        elif overwrite and os.path.exists(target):
            os.replace(source, target)
        else:
            os.rename(source, target)
    except OSError as exc:
        winerr = getattr(exc, "winerror", None)
        if winerr in (32, 33) or getattr(exc, "errno", None) in (13, 16):
            _file_error("FILE_LOCKED",
                        "文件被占用或没有权限：%s（SolidWorks 可能仍打开该件，关闭后再试）"
                        % (source if os.path.exists(source) else target))
        if getattr(exc, "errno", None) == 18:
            _file_error("CROSS_DEVICE", "不支持跨磁盘卷重命名（请在同一卷内改名/移动）：%s → %s"
                        % (source, target))
        _file_error("RENAME_FAILED", "重命名失败：%s → %s（%s: %s）"
                    % (source, target, type(exc).__name__, exc))

    if not os.path.exists(target):
        _file_error("RENAME_FAILED", "重命名返回后目标仍不存在：%s" % target)
    after = _stamp(target)
    source_still = False if case_only else os.path.exists(source)
    planned.update({
        "renamed": True,
        "after": after,
        "sourceStillExists": source_still,
        "contentUnchanged": before["sizeBytes"] == after["sizeBytes"],
        "note": "已重命名磁盘文件；若 SolidWorks 中仍打开旧件，请关闭后重新打开新路径。索引如已缓存，请记得 refresh。",
    })
    return planned


_FOLDER_ALLOWED = {
    "action", "root", "path", "to",
    "dryRun", "dry_run", "extensions", "includeHidden", "limit",
}
_BAD_WIN_CHARS = set('<>:"|?*')


def _folder_norm(raw, allow_empty=False):
    """把 root 下相对文件夹路径规范成 a/b/c；拒绝绝对路径、..、盘符与 Windows 非法字符。"""
    if raw is None:
        s = ""
    else:
        s = str(raw).strip().replace("\\", "/")
    if not s:
        if allow_empty:
            return ""
        _bad("缺少 path（文件夹相对路径，例如 设计/零件）")
    if os.path.isabs(s) or s.startswith("/") or (len(s) >= 2 and s[1] == ":"):
        _bad("path 必须是 root 下的相对路径，不能是绝对路径或盘符路径：%s" % raw)
    parts = []
    for raw_seg in s.split("/"):
        seg = raw_seg.strip()
        if not seg:
            continue
        if seg in (".", ".."):
            _bad("文件夹路径不能包含 . 或 ..：%s" % raw)
        if any(ch in _BAD_WIN_CHARS or ord(ch) < 32 for ch in seg):
            _bad("文件夹名含 Windows 非法字符：%s" % seg)
        if seg.endswith("."):
            _bad("文件夹名不能以点结尾：%s" % seg)
        if len(seg) > 80:
            _bad("文件夹名太长（每段最多 80 字）：%s" % seg)
        parts.append(seg)
    if not parts:
        _bad("文件夹路径为空")
    rel = "/".join(parts)
    if len(rel) > 240:
        _bad("文件夹路径太长（最多 240 字）：%s" % rel)
    return rel


def _folder_root(args):
    return _resolve_root(args)


def _folder_under(root_abs, rel, require_inside=True):
    target = root_abs if not rel else _expand(os.path.join(root_abs, *rel.split("/")))
    if require_inside:
        root_norm = os.path.normcase(os.path.abspath(root_abs))
        target_norm = os.path.normcase(os.path.abspath(target))
        try:
            common = os.path.commonpath([root_norm, target_norm])
        except ValueError:
            _bad("路径不在 root 内：%s" % rel)
        if common != root_norm:
            _bad("路径越出 root：%s" % rel)
    return target


def _folder_win_lock(exc):
    winerr = getattr(exc, "winerror", None)
    return winerr in (32, 33) or getattr(exc, "errno", None) in (13, 16)


def _folder_inventory(root_abs, exts, include_hidden, limit):
    if not os.path.exists(root_abs):
        _file_error("DIR_NOT_FOUND", "根目录不存在：%s" % root_abs)
    if not os.path.isdir(root_abs):
        _bad("根路径不是目录：%s" % root_abs)
    direct = {"": 0}
    scanned_dirs = 0
    visited_cap = False
    root_depth = root_abs.rstrip(os.sep).count(os.sep)
    for current, dirnames, filenames in os.walk(root_abs, followlinks=False):
        depth = current.rstrip(os.sep).count(os.sep) - root_depth
        if depth >= 12:
            dirnames[:] = []
        else:
            kept = []
            for d in sorted(dirnames):
                if d in _SKIP_DIRS:
                    continue
                if not include_hidden and d.startswith("."):
                    continue
                kept.append(d)
            dirnames[:] = kept
        scanned_dirs += 1
        if scanned_dirs > _MAX_VISITED:
            visited_cap = True
            break
        rel = "" if current == root_abs else os.path.relpath(current, root_abs).replace("\\", "/")
        direct.setdefault(rel, 0)
        for name in sorted(filenames):
            if not include_hidden and name.startswith("."):
                continue
            full = os.path.join(current, name)
            if not os.path.isfile(full):
                continue
            ext = os.path.splitext(name)[1].lower().lstrip(".")
            if exts is not None and ext not in exts:
                continue
            direct[rel] = direct.get(rel, 0) + 1
    total = dict(direct)
    for rel in sorted(direct.keys(), key=lambda x: x.count("/"), reverse=True):
        if not rel:
            continue
        parent = os.path.dirname(rel).replace("\\", "/")
        total[parent] = total.get(parent, 0) + total.get(rel, 0)
    all_folders = []
    for rel in sorted(k for k in direct if k):
        parent = os.path.dirname(rel).replace("\\", "/")
        all_folders.append({
            "path": rel,
            "name": rel.split("/")[-1],
            "parent": parent,
            "directFiles": int(direct.get(rel, 0)),
            "totalFiles": int(total.get(rel, 0)),
        })
    rows = all_folders[:limit]
    return {
        "root": root_abs,
        "folders": rows,
        "folderCount": len(all_folders),
        "rootRow": {
            "path": "",
            "name": os.path.basename(root_abs.rstrip(os.sep)),
            "directFiles": int(direct.get("", 0)),
            "totalFiles": int(total.get("", 0)),
        },
        "totalFiles": int(total.get("", 0)),
        "scannedDirs": scanned_dirs,
        "truncated": bool(len(all_folders) > len(rows) or visited_cap),
        "visitedCap": visited_cap,
    }


@op
def file_folder(args):
    """D6 本地文件夹组织（纯离线，不连 SW）：list/create/rename/delete 真实目录，root 默认 $SW_FORGE_WORK，delete 只删空目录。"""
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
    # 2027-01-01 已进行优化 fp=43bcd9e3
