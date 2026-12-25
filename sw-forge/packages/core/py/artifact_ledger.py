# -*- coding: utf-8 -*-
"""T32 交付物文件级新鲜度基线（纯离线，不碰 COM）。

解决 G5 `delivery_audit` 的日志盲区：日志审计只能证明“有 save/export 回执的产物”，
无法识别执行前就躺在输出目录里的旧文件、手工拷贝/跨任务复用文件。本模块只做两件事：

  1. snapshot(roots, extensions, ...)：执行前/后对显式指定目录做只读快照，记录
     path/size/mtime_ns/sha256 与扫描完整性（complete / truncated / errors）；
  2. diff_artifacts(baseline, current, expected)：对期望交付物给出三态
     producedThisRun（true=本轮新增或内容变化 / false=旧文件未变化 / null=无法确认），
     并映射为 fail / warn / pass 门禁结果（false -> ARTIFACT_STALE，null -> warn 人工复核）。

约束：
  - 不删除、不改名、不移动、不写任何被扫描文件；只读；
  - 不默认全盘扫描，只扫调用方显式传入的 roots 与扩展名；
  - 跳过符号链接 / junction / Windows reparse point / 隐藏项（可选 include_hidden）；
  - 超大文件默认不哈希（标 hash_skipped，其新鲜度只会是 null，不会误判 true/false）；
  - 扫描不完整（无基线 / legacy / 不完整 / 截断 / 错误）一律判 null，不猜。
"""

from __future__ import annotations

import hashlib
import os

SCHEMA = "sw-forge.artifact-ledger.v1"
DIFF_SCHEMA = "sw-forge.artifact-freshness.v1"

DEFAULT_EXTENSIONS = (
    ".sldprt", ".sldasm", ".slddrw",
    ".step", ".stp", ".stl", ".iges", ".igs", ".3mf",
    ".pdf", ".dxf", ".dwg", ".svg",
    ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff",
    ".json",
)
DEFAULT_LIMIT = 5000
DEFAULT_MAX_HASH_BYTES = 512 * 1024 * 1024
HASH_CHUNK_BYTES = 1024 * 1024

_FILE_ATTR_HIDDEN = 0x2
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class ArtifactLedgerError(ValueError):
    """账本输入不合法；由调用方转成明确错误码。"""

    def __init__(self, code: str, message: str):
        super().__init__("%s：%s" % (code, message))
        self.code = code


def _norm_roots(roots):
    if roots is None:
        raise ArtifactLedgerError("BAD_ROOTS", "roots 不能为空")
    if isinstance(roots, (str, bytes, os.PathLike)):
        raw = [roots]
    else:
        try:
            raw = list(roots)
        except TypeError:
            raise ArtifactLedgerError("BAD_ROOTS", "roots 必须是路径或路径列表")
    if not raw:
        raise ArtifactLedgerError("BAD_ROOTS", "roots 不能为空")
    out = []
    seen = set()
    for item in raw:
        text = os.fspath(item) if isinstance(item, os.PathLike) else str(item)
        text = text.strip()
        if not text:
            continue
        path = os.path.abspath(os.path.expanduser(os.path.expandvars(text)))
        key = os.path.normcase(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    if not out:
        raise ArtifactLedgerError("BAD_ROOTS", "roots 没有有效路径")
    return out


def _norm_extensions(extensions):
    if extensions is None:
        raw = list(DEFAULT_EXTENSIONS)
    elif isinstance(extensions, str):
        raw = [x.strip() for x in extensions.replace(";", ",").split(",") if x.strip()]
    else:
        try:
            raw = list(extensions)
        except TypeError:
            raise ArtifactLedgerError("BAD_EXTENSIONS", "extensions 必须是字符串或列表")
    out = []
    for item in raw:
        text = str(item).strip().lower()
        if not text:
            continue
        if text == "*":
            return ["*"]
        if not text.startswith("."):
            text = "." + text
        if text not in out:
            out.append(text)
    if not out:
        raise ArtifactLedgerError("BAD_EXTENSIONS", "extensions 不能为空")
    return out


def _norm_positive_int(value, name, default, allow_none=False):
    if value is None:
        if allow_none:
            return None
        value = default
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ArtifactLedgerError("BAD_%s" % name.upper(), "%s 必须是正整数" % name)
    return value


def _ext_matches(name, extensions):
    if extensions == ["*"]:
        return True
    return os.path.splitext(name)[1].lower() in extensions


def _is_reparse_or_link(path, st):
    try:
        if os.path.islink(path):
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None and isjunction(path):
            return True
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0) or 0
    if os.name == "nt" and (attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    return False


def _is_hidden(name, st):
    if name.startswith("."):
        return True
    attrs = getattr(st, "st_file_attributes", 0) or 0
    return bool(os.name == "nt" and (attrs & _FILE_ATTR_HIDDEN))


def _hash_file(path, max_hash_bytes):
    """返回 (sha256|None, skipped_reason|None, error|None)。"""
    try:
        if max_hash_bytes is not None:
            size = os.stat(path).st_size
            if size > max_hash_bytes:
                return None, "FILE_TOO_LARGE", None
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(HASH_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest(), None, None
    except OSError as exc:
        return None, None, str(exc)


def snapshot(roots, extensions=None, limit=DEFAULT_LIMIT, include_hidden=False,
             max_hash_bytes=DEFAULT_MAX_HASH_BYTES):
    """只读扫描 roots，生成可 JSON 序列化的交付物基线/当前快照。

    完整性口径：
      complete = (not truncated and not errors)
      - truncated：命中文件数超过 limit，只保留前 limit 个；
      - errors：根目录不存在/不是目录/是链接、stat 失败、目录遍历错误、哈希读失败；
      - 超大文件跳过哈希会写 hash_skipped=True 但不置 errors（其自身 sha256=None）。
    """
    root_list = _norm_roots(roots)
    exts = _norm_extensions(extensions)
    limit = _norm_positive_int(limit, "limit", DEFAULT_LIMIT)
    max_hash_bytes = _norm_positive_int(max_hash_bytes, "max_hash_bytes", DEFAULT_MAX_HASH_BYTES, allow_none=True)
    include_hidden = bool(include_hidden)

    entries = []
    errors = []
    seen = set()
    truncated = False
    skipped_links = 0
    skipped_hidden = 0
    stop = False

    def add_error(code, path, message):
        errors.append({"code": code, "path": path, "message": message})

    for root in root_list:
        if not os.path.exists(root):
            add_error("ROOT_MISSING", root, "根目录不存在")
            continue
        try:
            root_st = os.lstat(root)
        except OSError as exc:
            add_error("ROOT_STAT_FAILED", root, str(exc))
            continue
        if _is_reparse_or_link(root, root_st):
            add_error("ROOT_IS_LINK", root, "根目录是符号链接/junction/reparse point，拒绝越界扫描")
            continue
        if not os.path.isdir(root):
            add_error("ROOT_NOT_DIR", root, "根路径不是目录")
            continue

        def onerror(exc):
            add_error("WALK_ERROR", getattr(exc, "filename", None) or root, str(exc))

        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False, onerror=onerror):
            kept_dirs = []
            for name in sorted(dirnames):
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError as exc:
                    add_error("DIR_STAT_FAILED", full, str(exc))
                    continue
                if _is_reparse_or_link(full, st):
                    skipped_links += 1
                    continue
                if not include_hidden and _is_hidden(name, st):
                    skipped_hidden += 1
                    continue
                kept_dirs.append(name)
            dirnames[:] = kept_dirs

            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError as exc:
                    add_error("STAT_FAILED", full, str(exc))
                    continue
                if _is_reparse_or_link(full, st):
                    skipped_links += 1
                    continue
                if not include_hidden and _is_hidden(name, st):
                    skipped_hidden += 1
                    continue
                if not _ext_matches(name, exts):
                    continue
                path = os.path.abspath(full)
                key = os.path.normcase(path)
                if key in seen:
                    continue
                if len(entries) >= limit:
                    truncated = True
                    stop = True
                    break
                seen.add(key)
                sha, skipped_reason, hash_error = _hash_file(path, max_hash_bytes)
                entry = {
                    "path": path,
                    "root": root,
                    "rel": os.path.relpath(path, root),
                    "name": name,
                    "ext": os.path.splitext(name)[1].lower(),
                    "size": int(st.st_size),
                    "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                    "sha256": sha,
                    "hash_skipped": bool(skipped_reason),
                    "hash_skip_reason": skipped_reason,
                    "hash_error": hash_error,
                }
                if hash_error:
                    add_error("HASH_FAILED", path, hash_error)
                entries.append(entry)
            if stop:
                break
        if stop:
            break

    entries.sort(key=lambda row: os.path.normcase(row["path"]))
    complete = (not truncated) and (not errors)
    hashed = sum(1 for row in entries if row.get("sha256"))
    return {
        "schema_version": SCHEMA,
        "legacy": False,
        "roots": root_list,
        "extensions": exts,
        "include_hidden": include_hidden,
        "limit": limit,
        "max_hash_bytes": max_hash_bytes,
        "complete": complete,
        "truncated": truncated,
        "errors": errors,
        "counts": {
            "files": len(entries),
            "hashed": hashed,
            "unhashed": len(entries) - hashed,
            "errors": len(errors),
            "skipped_links": skipped_links,
            "skipped_hidden": skipped_hidden,
        },
        "entries": entries,
    }


def _normcase_path(path):
    return os.path.normcase(os.path.abspath(path))


def _resolve_expected_path(raw, current):
    text = os.fspath(raw) if isinstance(raw, os.PathLike) else str(raw)
    text = os.path.expanduser(os.path.expandvars(text.strip()))
    if not text:
        raise ArtifactLedgerError("BAD_EXPECTED", "expected 路径不能为空")
    if not os.path.isabs(text):
        roots = current.get("roots") if isinstance(current, dict) else None
        if isinstance(roots, list) and len(roots) == 1:
            text = os.path.join(str(roots[0]), text)
        else:
            text = os.path.abspath(text)
    return os.path.abspath(text)


def _normalize_expected(expected, current):
    if expected is None:
        return []
    if isinstance(expected, (str, bytes, os.PathLike, dict)):
        raw = [expected]
    else:
        try:
            raw = list(expected)
        except TypeError:
            raise ArtifactLedgerError("BAD_EXPECTED", "expected 必须是路径/对象/列表")
    out = []
    seen = set()
    for item in raw:
        kind = None
        if isinstance(item, dict):
            kind = item.get("kind")
            if "path" not in item:
                raise ArtifactLedgerError("BAD_EXPECTED", "expected 对象必须包含 path")
            path_raw = item["path"]
        else:
            path_raw = item
        path = _resolve_expected_path(path_raw, current)
        key = _normcase_path(path)
        if key in seen:
            continue
        seen.add(key)
        out.append({"path": path, "kind": kind})
    return out


def _index_entries(snapshot_obj):
    index = {}
    entries = snapshot_obj.get("entries")
    if not isinstance(entries, list):
        return index
    for row in entries:
        if not isinstance(row, dict) or not row.get("path"):
            continue
        key = _normcase_path(row["path"])
        if key not in index:
            index[key] = row
    return index


def _is_path_covered(path, roots):
    p = _normcase_path(path)
    for root in roots or []:
        if not root:
            continue
        r = _normcase_path(str(root))
        try:
            if os.path.commonpath([p, r]) == r:
                return True
        except ValueError:
            # 不同盘符/挂载点，视为不覆盖
            continue
    return False


def _baseline_coverage_ok(path, baseline):
    exts = baseline.get("extensions") if isinstance(baseline, dict) else None
    if not isinstance(exts, list) or not exts:
        return False
    suffix = os.path.splitext(str(path))[1].lower()
    if exts != ["*"] and suffix not in [str(x).lower() for x in exts]:
        return False
    return _is_path_covered(path, baseline.get("roots"))

def _baseline_state(baseline):
    if baseline is None:
        return "none"
    if not isinstance(baseline, dict):
        return "legacy"
    if baseline.get("legacy") is True:
        return "legacy"
    if baseline.get("schema_version") != SCHEMA:
        return "legacy"
    if baseline.get("complete") is not True or baseline.get("truncated") is True or baseline.get("errors"):
        return "incomplete"
    if not isinstance(baseline.get("entries"), list):
        return "legacy"
    return "ok"


def diff_artifacts(baseline, current, expected):
    """比较基线/当前快照与期望交付物，返回三态新鲜度与门禁结果。

    expected: 期望交付物列表，元素可为路径字符串或 {"path": "...", "kind": "..."}。
    baseline: snapshot() 结果；None/旧 schema/不完整/截断/有错误 -> 该交付物 null。
    current: snapshot() 结果（必须）。

    门禁映射：
      - 交付物缺失（当前快照完整但无该路径）：fail / ARTIFACT_MISSING；
      - producedThisRun == false：fail / ARTIFACT_STALE（旧文件复用或未变化）；
      - producedThisRun == null：warn / ARTIFACT_FRESHNESS_UNKNOWN + 人工复核；
      - 全部 true：pass；
      - 未给 expected：warn / NO_EXPECTED_ARTIFACTS + 人工复核。
    """
    if not isinstance(current, dict) or not isinstance(current.get("entries"), list):
        raise ArtifactLedgerError("BAD_CURRENT", "current 必须是 snapshot() 返回的对象")
    current_entries = _index_entries(current)
    current_complete = (
        current.get("complete") is True
        and current.get("truncated") is not True
        and not current.get("errors")
    )
    expected_list = _normalize_expected(expected, current)
    b_state = _baseline_state(baseline)
    baseline_entries = _index_entries(baseline) if b_state == "ok" else {}

    artifacts = []
    blockers = []
    warnings = []

    for exp in expected_list:
        path = exp["path"]
        kind = exp.get("kind")
        cur = current_entries.get(_normcase_path(path))
        record = {
            "path": path,
            "kind": kind,
            "exists": cur is not None,
            "producedThisRun": None,
            "status": "unknown",
            "reason": "",
            "sha256": cur.get("sha256") if cur else None,
            "baselineSha256": None,
            "size": cur.get("size") if cur else None,
            "mtime_ns": cur.get("mtime_ns") if cur else None,
        }

        if cur is None:
            if not current_complete:
                record["status"] = "unknown"
                record["reason"] = "CURRENT_INCOMPLETE"
                warnings.append({
                    "code": "ARTIFACT_FRESHNESS_UNKNOWN",
                    "path": path,
                    "reason": "CURRENT_INCOMPLETE",
                    "message": "当前快照不完整或被截断，无法确认交付物是否存在，需人工复核",
                })
            else:
                record["status"] = "missing"
                record["reason"] = "MISSING_IN_CURRENT"
                blockers.append({
                    "code": "ARTIFACT_MISSING",
                    "path": path,
                    "message": "期望交付物在当前快照中不存在",
                })
            artifacts.append(record)
            continue

        current_sha = cur.get("sha256")
        if not current_sha:
            record["status"] = "unknown"
            record["reason"] = "CURRENT_HASH_UNAVAILABLE"
            warnings.append({
                "code": "ARTIFACT_FRESHNESS_UNKNOWN",
                "path": path,
                "reason": "CURRENT_HASH_UNAVAILABLE",
                "message": "当前文件未完成哈希（超大/读失败），无法确认本轮新鲜度，需人工复核",
            })
            artifacts.append(record)
            continue

        if b_state == "none":
            record["reason"] = "NO_BASELINE"
        elif b_state == "legacy":
            record["reason"] = "LEGACY_BASELINE"
        elif b_state == "incomplete":
            record["reason"] = "BASELINE_INCOMPLETE"
        else:
            before = baseline_entries.get(_normcase_path(path))
            if before is not None:
                before_sha = before.get("sha256")
                record["baselineSha256"] = before_sha
                if not before_sha:
                    record["reason"] = "BASELINE_HASH_UNAVAILABLE"
                elif before_sha.lower() != current_sha.lower():
                    record["producedThisRun"] = True
                    record["status"] = "current"
                    record["reason"] = "HASH_CHANGED"
                else:
                    record["producedThisRun"] = False
                    record["status"] = "stale"
                    record["reason"] = "UNCHANGED"
            elif _baseline_coverage_ok(path, baseline):
                record["producedThisRun"] = True
                record["status"] = "current"
                record["reason"] = "NEW_FILE"
            else:
                record["reason"] = "NOT_COVERED_BY_BASELINE"

        if record["producedThisRun"] is False:
            blockers.append({
                "code": "ARTIFACT_STALE",
                "path": path,
                "message": "交付文件未变化或复用了旧文件（producedThisRun=false）",
            })
        elif record["producedThisRun"] is None and record["status"] != "missing":
            warnings.append({
                "code": "ARTIFACT_FRESHNESS_UNKNOWN",
                "path": path,
                "reason": record["reason"],
                "message": "无法确认本轮是否生成或更新该交付物，需人工复核",
            })
        artifacts.append(record)

    if not expected_list:
        warnings.append({
            "code": "NO_EXPECTED_ARTIFACTS",
            "message": "未提供期望交付物清单，无法判定本轮交付",
        })

    if blockers:
        verdict = "fail"
    elif warnings:
        verdict = "warn"
    else:
        verdict = "pass"
    manual_review_required = bool(blockers or warnings)
    counts = {
        "expected": len(expected_list),
        "current": sum(1 for row in artifacts if row["producedThisRun"] is True),
        "stale": sum(1 for row in artifacts if row["producedThisRun"] is False),
        "unknown": sum(1 for row in artifacts if row["producedThisRun"] is None and row["exists"]),
        "missing": sum(1 for row in artifacts if not row["exists"]),
    }
    return {
        "schema_version": DIFF_SCHEMA,
        "verdict": verdict,
        "manual_review_required": manual_review_required,
        "completion_allowed": (verdict == "pass" and not manual_review_required),
        "baseline_state": b_state,
        "current_complete": current_complete,
        "counts": counts,
        "blockers": blockers,
        "warnings": warnings,
        "artifacts": artifacts,
    }