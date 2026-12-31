# -*- coding: utf-8 -*-
"""开发进度视图里的“已优化”金框标记（ForgeDock 项目内只读工具）。

不在 Dock 侧另存说明；直接读取函数末尾的优化注释：

    # 2027-01-01 已进行优化 fp=340da3a0
    # 2027-01-01 已进行优化 fp=1a2b3c4d impl=packages/core/py/doc_save.py=9e8d7c6b

fp 是函数 AST 归一化后的 sha256 前 8 位；函数体后续被改动时 fp 会变，
标记自动失效；只有重新整理并更新日期与 fp 后才会重新显示金框。
若优化后的入口把主体委托到独立模块，必须在标记后用 `impl=仓库相对路径=xxxxxxxx`
附上该模块整体 AST 指纹（多个用逗号分隔）；委托模块改动同样会使标记失效。

dev_optimized(repo) 是本项目自己的只读诊断入口：返回已优化函数清单，
也返回失效清单（指纹不匹配 / 委托模块失效 / 标记不在函数末尾 / 缺 fp）。
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import time
from pathlib import Path

SLIM_SYMBOL = "✂"
SLIM_LABEL = "已优化"

MARKER_RE = re.compile(
    r"^#\s*(?P<date>\d{4}-\d{2}-\d{2})\s+已进行优化\s+fp=(?P<fp>[0-9a-fA-F]{8})"
    r"(?:\s+impl=(?P<impls>\S+))?\s*$")
IMPL_RE = re.compile(r"^(?P<path>[^=,:\s]+)=(?P<fp>[0-9a-fA-F]{8})$")
MARKER_TEXT = "已进行优化"

# 少数工具优化的是辅助函数而不是 op 入口函数：工具叶名 -> (仓库相对路径, 函数名)
TARGET_OVERRIDES = {
    "sw_dwg_view": ("packages/core/py/sw_drawing.py", "_auto_layout_views"),
    "sw_dwg_annotate": ("packages/core/py/sw_drawing.py", "drawing_merge_diameter_annotations"),
    "sw_dwg_dimension": ("packages/core/py/sw_drawing_anno.py", "drawing_dimension"),
}

# ForgeDock 项目自己的节点（不算进 SW Forge 核心 op 契约）：显示名 -> (路径, 函数名)
DOCK_TARGETS = {
    "已优化指纹扫描": ("apps/forge-dock/slim_marks.py", "dev_optimized"),
}

_CACHE: dict[tuple, dict] = {}
_MODULE_FP_CACHE: dict[tuple[str, int, int], str | None] = {}


def function_fingerprint(node: ast.AST) -> str:
    """函数 AST 归一化指纹；不含行号与注释，任何代码改动都会变化。"""
    dumped = ast.dump(node, annotate_fields=True, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:8]


def module_fingerprint(tree: ast.AST) -> str:
    """委托模块整体 AST 归一化指纹；注释与行号不参与。"""
    dumped = ast.dump(tree, annotate_fields=True, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:8]


def _parse_impl_specs(raw: str | None):
    if not raw:
        return []
    specs = []
    for part in raw.split(","):
        m = IMPL_RE.match(part)
        if not m:
            return None
        specs.append((m.group("path").replace("\\", "/"), m.group("fp").lower()))
    return specs


def _resolve_repo_root(path: Path, repo_root):
    if repo_root is not None:
        return Path(repo_root)
    cur = path.resolve().parent
    while True:
        if (cur / "contract.json").is_file():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def _module_fp(root: Path | None, rel_path: str) -> str | None:
    if root is None:
        return None
    target = root / rel_path
    try:
        st = target.stat()
        key = (str(target), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None
    if key in _MODULE_FP_CACHE:
        return _MODULE_FP_CACHE[key]
    try:
        tree = ast.parse(target.read_text(encoding="utf-8"))
        value = module_fingerprint(tree)
    except (OSError, SyntaxError, UnicodeDecodeError):
        value = None
    _MODULE_FP_CACHE[key] = value
    return value


def _trailing_block(lines: list[str], node: ast.FunctionDef) -> list[tuple[int, str]]:
    """返回函数最后一条语句之后、函数体缩进内的末尾注释块 [(1-based 行号, 内容)]。"""
    i = node.end_lineno or 0
    body_col = node.body[0].col_offset if node.body else node.col_offset + 4
    block: list[tuple[int, str]] = []
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            i += 1
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if stripped.startswith("#") and indent >= body_col:
            block.append((i + 1, stripped))
            i += 1
            continue
        break
    return block


def _marker_after_node(lines: list[str], node: ast.FunctionDef, source_end: int):
    """兼容旧接口：读取函数末尾注释块中最后一条标记。

    只认紧跟在函数末尾注释块中的最后一条；若补丁追加在标记之后，
    AST 的 end_lineno 会向后移动，原标记不再处于函数末尾，自然读不到。
    """
    block = _trailing_block(lines, node)
    if not block:
        return None
    _line_no, stripped = block[-1]
    m = MARKER_RE.match(stripped)
    if not m:
        return None
    return m.group("date"), m.group("fp").lower(), _line_no


def _inspect_file(path: str | Path, repo_root=None) -> dict:
    """解析单个文件，返回 {"optimized": {...}, "invalid": [...]}。"""
    p = Path(path)
    try:
        st = p.stat()
        src = p.read_text(encoding="utf-8")
    except OSError:
        return {"optimized": {}, "invalid": []}
    root = _resolve_repo_root(p, repo_root)
    # 委托模块变化不会改入口文件的 mtime，缓存键必须把 impl 目标文件状态算进去。
    impl_sig = []
    for mm in re.finditer(r"已进行优化[^\n]*?\bimpl=([^\s]+)", src):
        for part in mm.group(1).split(","):
            im = IMPL_RE.match(part)
            if not im:
                continue
            rel = im.group("path").replace("\\", "/")
            target = (root / rel) if root is not None else None
            try:
                st2 = target.stat()
                impl_sig.append((rel, int(st2.st_mtime_ns), int(st2.st_size)))
            except OSError:
                impl_sig.append((rel, 0, 0))
    key = (str(p), int(st.st_mtime_ns), int(st.st_size), str(root or ""), tuple(impl_sig))
    hit = _CACHE.get(key)
    if hit is not None:
        return hit
    result = {"optimized": {}, "invalid": []}
    try:
        tree = ast.parse(src)
    except SyntaxError:
        _CACHE[key] = result
        return result
    lines = src.splitlines()
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        actual_fp = function_fingerprint(node)
        block = _trailing_block(lines, node)
        marker_line = None
        if block:
            m_last = MARKER_RE.match(block[-1][1])
            if m_last:
                marker_line = block[-1][0]
                declared = m_last.group("fp").lower()
                impl_specs = _parse_impl_specs(m_last.group("impls"))
                if impl_specs is None:
                    result["invalid"].append({
                        "function": node.name,
                        "line": marker_line,
                        "date": m_last.group("date"),
                        "declaredFp": declared,
                        "actualFp": actual_fp,
                        "reason": "bad_marker",
                    })
                elif declared != actual_fp:
                    result["invalid"].append({
                        "function": node.name,
                        "line": marker_line,
                        "date": m_last.group("date"),
                        "declaredFp": declared,
                        "actualFp": actual_fp,
                        "reason": "fingerprint_mismatch",
                    })
                else:
                    failures = []
                    for rel_path, want_fp in impl_specs:
                        got_fp = _module_fp(root, rel_path)
                        if got_fp is None:
                            failures.append({
                                "path": rel_path, "declaredFp": want_fp,
                                "actualFp": "", "reason": "impl_missing",
                            })
                        elif got_fp != want_fp:
                            failures.append({
                                "path": rel_path, "declaredFp": want_fp,
                                "actualFp": got_fp, "reason": "impl_mismatch",
                            })
                    if failures:
                        reason = "impl_mismatch" if any(
                            f["reason"] == "impl_mismatch" for f in failures
                        ) else "impl_missing"
                        result["invalid"].append({
                            "function": node.name,
                            "line": marker_line,
                            "date": m_last.group("date"),
                            "declaredFp": declared,
                            "actualFp": actual_fp,
                            "reason": reason,
                            "implFailures": failures,
                        })
                    else:
                        result["optimized"][node.name] = {
                            "date": m_last.group("date"),
                            "fp": declared,
                            "line": marker_line,
                            "impl": [{"path": r, "fp": f} for r, f in impl_specs],
                        }
                continue

        # 未通过末尾校验：在函数体与末尾注释块里找残留的优化注释，给出失效原因。
        start = node.lineno or 1
        end = node.end_lineno or start
        candidates: list[tuple[int, str]] = []
        for line_no in range(start, end + 1):
            stripped = lines[line_no - 1].strip()
            if stripped.startswith("#") and MARKER_TEXT in stripped:
                candidates.append((line_no, stripped))
        candidates.extend((ln, s) for ln, s in block if MARKER_TEXT in s)
        if not candidates:
            continue
        line_no, stripped = candidates[-1]
        m = MARKER_RE.match(stripped) if stripped.startswith("#") else None
        if m:
            declared = m.group("fp").lower()
            result["invalid"].append({
                "function": node.name,
                "line": line_no,
                "date": m.group("date"),
                "declaredFp": declared,
                "actualFp": actual_fp,
                "reason": "not_at_end",
            })
        else:
            result["invalid"].append({
                "function": node.name,
                "line": line_no,
                "date": "",
                "declaredFp": "",
                "actualFp": actual_fp,
                "reason": "bad_marker",
            })
    _CACHE[key] = result
    return result


def scan_file(path: str | Path, repo_root=None) -> dict[str, str]:
    """返回 {函数名: 优化日期}，只收录“末尾注释 + 入口/委托指纹匹配”的函数。"""
    detail = _inspect_file(path, repo_root=repo_root)
    return {name: meta["date"] for name, meta in detail["optimized"].items()}


def _file_marks(repo: Path, rel_path: str) -> dict[str, str]:
    return scan_file(repo / rel_path, repo_root=repo)


def _leaf_targets(leaf: dict, ops: dict):
    name = str(leaf.get("name") or "")
    if name in TARGET_OVERRIDES:
        return [TARGET_OVERRIDES[name]]
    if name in DOCK_TARGETS:
        return [DOCK_TARGETS[name]]
    op = str(leaf.get("op") or "").strip()
    if not op:
        return []
    meta = ops.get(op) or {}
    rel_path = str(meta.get("file") or "").replace("\\", "/")
    if not rel_path:
        return []
    return [(rel_path, op)]


def apply_tree_marks(packages_data: list, repo, ops: dict) -> None:
    """扫描源码注释，给已优化工具叶写入 leaf["slim"]=True。"""
    if not repo:
        return
    root = Path(repo)
    for pkg in packages_data or []:
        for branch in pkg.get("branches") or []:
            for leaf in branch.get("leaves") or []:
                targets = _leaf_targets(leaf, ops)
                for rel_path, func_name in targets:
                    marks = _file_marks(root, rel_path)
                    if func_name in marks:
                        leaf["slim"] = True
                        break


def _load_contract(repo: Path) -> dict:
    path = repo / "contract.json"
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def dev_optimized(repo: str | Path) -> dict:
    """ForgeDock 已优化指纹读取工具（只读）。

    整理规则：
    - 只认函数末尾注释块的最后一条：`# YYYY-MM-DD 已进行优化 fp=xxxxxxxx`；
      入口把主体拆到独立模块时，追加 ` impl=仓库相对路径=xxxxxxxx[,...]`，
      impl 取委托模块整体 AST 归一化指纹，模块任何代码改动都会使旧标记失效。
    - fp 是函数 AST 归一化后的 sha256 前 8 位；函数体、文档或委托模块改动后指纹变化，旧标记自动失效。
    - 失效原因分五类：fingerprint_mismatch（入口指纹不匹配）、impl_mismatch（委托模块指纹不匹配）、
      impl_missing（委托模块找不到或无法解析）、not_at_end（标记不在末尾）、bad_marker（缺合法 fp）。
    - 扫描范围：contract.json 里的 op/工具目标 + Dock 自己的目标；不修改任何文件。

    实机用途：
    - 供 Dock 开发进度/架构视图判断哪些工具应显示金色「✂ 已优化」标记。
    - 通过本地只读接口 GET /api/optimized 返回已优化清单、失效清单与原因。
    - 开发时发现补丁污染了旧优化标记，重新整理后需更新日期和 fp 才能恢复金框。
    """
    root = Path(repo)
    try:
        contract = _load_contract(root)
    except (OSError, ValueError) as exc:
        return {"ok": False, "owner": "forge-dock",
                "error": "读取 contract.json 失败：%s: %s" % (type(exc).__name__, exc)}

    tools = contract.get("tools") or []
    ops = contract.get("ops") or []
    tool_by_op: dict[str, str] = {}
    for tool in tools:
        tool_name = str(tool.get("name") or "")
        for op_name in tool.get("ops") or []:
            key = str(op_name or "").strip()
            if key and key not in tool_by_op:
                tool_by_op[key] = tool_name

    # (仓库相对路径, 函数名) -> {"tool": 工具名, "op": op 名}
    targets: dict[tuple[str, str], dict] = {}
    for op in ops:
        op_name = str(op.get("name") or "").strip()
        rel_path = str(op.get("file") or "").replace("\\", "/")
        if not op_name or not rel_path:
            continue
        targets[(rel_path, op_name)] = {
            "tool": tool_by_op.get(op_name, ""),
            "op": op_name,
        }
    for tool_name, (rel_path, func_name) in {**TARGET_OVERRIDES, **DOCK_TARGETS}.items():
        key = (rel_path, func_name)
        meta = targets.get(key, {"tool": tool_name, "op": ""})
        meta["tool"] = tool_name
        targets[key] = meta

    files = sorted({rel for rel, _fn in targets})
    optimized: list[dict] = []
    invalid: list[dict] = []
    for rel_path in files:
        detail = _inspect_file(root / rel_path, repo_root=root)
        for func_name, meta in detail["optimized"].items():
            target = targets.get((rel_path, func_name), {})
            optimized.append({
                "tool": target.get("tool", ""),
                "op": target.get("op", ""),
                "file": rel_path,
                "function": func_name,
                "date": meta.get("date", ""),
                "fp": meta.get("fp", ""),
                "line": meta.get("line", 0),
                "impl": meta.get("impl", []),
            })
        for bad in detail["invalid"]:
            target = targets.get((rel_path, bad.get("function", "")), {})
            row = dict(bad)
            row.update({
                "tool": target.get("tool", ""),
                "op": target.get("op", ""),
                "file": rel_path,
            })
            invalid.append(row)

    optimized.sort(key=lambda x: (x["file"], x["function"]))
    invalid.sort(key=lambda x: (x["file"], x["function"]))
    return {
        "ok": True,
        "owner": "forge-dock",
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "repo": str(root),
        "counts": {
            "files": len(files),
            "optimized": len(optimized),
            "invalid": len(invalid),
        },
        "optimized": optimized,
        "invalid": invalid,
    }
    # 2027-01-01 已进行优化 fp=340da3a0
