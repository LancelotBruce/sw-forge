# -*- coding: utf-8 -*-
"""开发进度视图里的“已优化”金框标记（ForgeDock 项目内只读工具）。

不在 Dock 侧另存说明；直接读取函数末尾的优化注释：

    # 2027-01-01 已进行优化 fp=340da3a0
    # 2027-01-01 已进行优化 fp=1a2b3c4d impl=packages/core/py/doc_save.py=9e8d7c6b deps=7f3a10bc

fp 是函数 AST 归一化后的 sha256 前 8 位；函数体后续被改动时 fp 会变，
标记自动失效；只有重新整理并更新日期与 fp 后才会重新显示金框。
若优化后的入口把主体委托到独立模块，必须在标记后用 `impl=仓库相对路径=xxxxxxxx`
附上该模块整体 AST 指纹（多个用逗号分隔）；委托模块改动同样会使标记失效。
入口通过 `impl.run(args, foo=foo, ...)` 注入依赖时，再追加 `deps=xxxxxxxx`：
取所有直接注入依赖的解析指纹（父文件 helper、导入的本地函数/常量、模块实际用到的
属性等）排序后的整体指纹；任一被注入 helper 改动都会使旧标记失效。
扫描同时做只读静态注入校验：wrapper 调用与 impl.run 签名是否一致、wrapper 注入名
是否都能在父文件解析、impl 是否引用了未定义且未注入的全局名。

dev_optimized(repo) 是本项目自己的只读诊断入口：返回已优化函数清单、
失效清单（指纹不匹配 / 委托模块失效 / 依赖指纹失效 / 标记不在函数末尾 / 缺 fp）
以及依赖静态检测汇总。扫描时另写本机扫描历史：连续 3 次跨天全量扫描无改动
转为稳定态；稳定后不按时间过期，时间到期只输出 reviewDue 提醒，不摘金标。
"""
from __future__ import annotations

import ast
import builtins
import datetime
import hashlib
import json
import os
import re
import symtable
import time
from pathlib import Path

SLIM_SYMBOL = "✂"
SLIM_LABEL = "已优化"
BETA_USAGE_THRESHOLD = 10
BETA_LABEL = "Beta"

MARKER_RE = re.compile(
    r"^#\s*(?P<date>\d{4}-\d{2}-\d{2})\s+已进行优化\s+fp=(?P<fp>[0-9a-fA-F]{8})"
    r"(?:\s+impl=(?P<impls>\S+))?"
    r"(?:\s+deps=(?P<deps>[0-9a-fA-F]{8}))?\s*$")
IMPL_RE = re.compile(r"^(?P<path>[^=,:\s]+)=(?P<fp>[0-9a-fA-F]{8})$")
MARKER_TEXT = "已进行优化"

# 少数工具优化的是辅助函数而不是 op 入口函数：工具叶名 -> (仓库相对路径, 函数名)
TARGET_OVERRIDES = {
    "sw_dwg_view": ("packages/core/py/sw_drawing.py", "_auto_layout_views"),
    "sw_dwg_annotate": ("packages/core/py/sw_drawing.py", "drawing_merge_diameter_annotations"),
    "sw_dwg_dimension": ("packages/core/py/sw_drawing_anno.py", "drawing_dimension"),
    "sw_feat_hole_table": ("packages/feature/py/ops_hole_std.py", "table"),
    "sw_feat_hole_wizard_table": ("packages/feature/py/ops_hole_wizard.py", "fastener_table"),
    "sw_feat_thread_table": ("packages/feature/py/ops_thread.py", "table"),
}

# ForgeDock 项目自己的节点（不算进 SW Forge 核心 op 契约）：显示名 -> (路径, 函数名)
DOCK_TARGETS = {
    "slimscan": ("apps/forge-dock/slim_marks.py", "dev_optimized"),
}

_MODULE_FP_CACHE: dict[tuple[str, int, int], str | None] = {}
_LOAD_CACHE: dict[tuple[str, int, int], tuple[str, ast.AST] | None] = {}


def function_fingerprint(node: ast.AST) -> str:
    """函数 AST 归一化指纹；不含行号与注释，任何代码改动都会变化。"""
    dumped = ast.dump(node, annotate_fields=True, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:8]


def module_fingerprint(tree: ast.AST) -> str:
    """委托模块整体 AST 归一化指纹；注释与行号不参与。"""
    cached = getattr(tree, "_slim_mod_fp", None)
    if cached:
        return cached
    dumped = ast.dump(tree, annotate_fields=True, include_attributes=False)
    fp = hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:8]
    try:
        setattr(tree, "_slim_mod_fp", fp)
    except Exception:
        pass
    return fp


def _node_fp(node: ast.AST) -> str:
    cached = getattr(node, "_slim_node_fp", None)
    if cached:
        return cached
    fp = hashlib.sha256(
        ast.dump(node, annotate_fields=True, include_attributes=False).encode("utf-8")
    ).hexdigest()[:8]
    try:
        setattr(node, "_slim_node_fp", fp)
    except Exception:
        pass
    return fp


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
    loaded = _load_module(root / rel_path)
    if loaded is None:
        return None
    return module_fingerprint(loaded[1])


def _load_module(path: Path):
    try:
        st = path.stat()
        key = (str(path), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None
    if key in _LOAD_CACHE:
        return _LOAD_CACHE[key]
    try:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        value = (src, tree)
    except (OSError, SyntaxError, UnicodeDecodeError):
        value = None
    _LOAD_CACHE[key] = value
    return value


def _iter_top_stmts(stmts):
    for node in stmts:
        yield node
        if isinstance(node, ast.Try):
            for part in (node.body, node.orelse, node.finalbody):
                yield from _iter_top_stmts(part)
            for handler in node.handlers:
                yield from _iter_top_stmts(handler.body)
        elif isinstance(node, ast.If):
            yield from _iter_top_stmts(node.body)
            yield from _iter_top_stmts(node.orelse)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            yield from _iter_top_stmts(node.body)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            yield from _iter_top_stmts(node.body)
            yield from _iter_top_stmts(node.orelse)


def _target_names(target):
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from _target_names(elt)
    elif isinstance(target, ast.Starred):
        yield from _target_names(target.value)


def _module_bindings(tree: ast.AST):
    cached = getattr(tree, "_slim_bindings", None)
    if cached is not None:
        return cached
    bindings: dict[str, list[tuple]] = {}

    def add(name, kind, node, extra=None):
        bindings.setdefault(name, []).append((kind, node, extra))

    for node in _iter_top_stmts(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            add(node.name, "def", node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                for name in _target_names(target):
                    add(name, "assign", node)
        elif isinstance(node, ast.AnnAssign):
            for name in _target_names(node.target):
                add(name, "assign", node)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                module_name = alias.name if alias.asname else alias.name.split(".")[0]
                add(local, "module", node, module_name)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    continue
                add(alias.asname or alias.name, "from", node,
                    (node.module or "", alias.name, node.level))
    try:
        setattr(tree, "_slim_bindings", bindings)
    except Exception:
        pass
    return bindings


_PATH_CACHE: dict[tuple, Path | None] = {}
_BASES_CACHE: dict[str, tuple[int, list[str]]] = {}
_REL_CACHE: dict[tuple[str, str], str] = {}


def _root_bases(root: Path) -> list[Path]:
    key = str(root)
    try:
        packages_mtime = (root / "packages").stat().st_mtime_ns
    except OSError:
        packages_mtime = 0
    cached = _BASES_CACHE.get(key)
    if cached is not None and cached[0] == packages_mtime:
        return [Path(x) for x in cached[1]]
    bases = [root]
    bases.extend(sorted((root / "packages").glob("*/py")))
    bases.append(root / "apps" / "forge-dock")
    _BASES_CACHE[key] = (packages_mtime, [str(x) for x in bases])
    return bases


def _module_path_for(root: Path, parent_dir: Path | None, module_name: str, level: int = 0):
    if module_name == "sw_forge_runtime":
        p = root / "packages" / "core" / "py" / "forge_server.py"
        return p if p.is_file() else None
    key = (str(root), str(parent_dir) if parent_dir is not None else "", module_name, level)
    if key in _PATH_CACHE:
        hit = _PATH_CACHE[key]
        if hit is not None and hit.is_file():
            return hit
        _PATH_CACHE.pop(key, None)
    bases: list[Path] = []
    if level and level > 0:
        base = Path(parent_dir) if parent_dir is not None else None
        for _ in range(max(0, level - 1)):
            if base is not None:
                base = base.parent
        if base is not None:
            bases.append(base)
    else:
        if parent_dir is not None:
            bases.append(Path(parent_dir))
        bases.extend(_root_bases(root))
    if not module_name:
        return None
    parts = module_name.split(".")
    seen = set()
    found = None
    for base in bases:
        bkey = str(base)
        if bkey in seen:
            continue
        seen.add(bkey)
        p = Path(base).joinpath(*parts)
        f = p.with_suffix(".py")
        if f.is_file():
            found = f
            break
        init = p / "__init__.py"
        if init.is_file():
            found = init
            break
    if found is not None:
        _PATH_CACHE[key] = found
    return found


def _module_rel(root: Path, path: Path) -> str:
    rkey = str(root)
    pkey = str(path)
    hit = _REL_CACHE.get((rkey, pkey))
    if hit is not None:
        return hit
    try:
        rel = Path(os.path.relpath(pkey, rkey)).as_posix()
    except ValueError:
        rel = path.as_posix()
    _REL_CACHE[(rkey, pkey)] = rel
    return rel


def _all_module_attrs(tree: ast.AST) -> dict[str, set[str]]:
    cached = getattr(tree, "_slim_attrs_all", None)
    if cached is not None:
        return cached
    out: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        parts = []
        cur = node
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if isinstance(cur, ast.Name):
            out.setdefault(cur.id, set()).add(".".join(reversed(parts)))
    try:
        setattr(tree, "_slim_attrs_all", out)
    except Exception:
        pass
    return out


def _used_module_attrs(tree: ast.AST, root_name: str) -> list[str]:
    return sorted(_all_module_attrs(tree).get(root_name, ()))


def _impl_global_refs(src: str, filename: str):
    try:
        st = symtable.symtable(src, filename, "exec")
    except SyntaxError:
        return None
    run_tbl = None
    for child in st.get_children():
        if child.get_name() == "run" and child.get_type() == "function":
            run_tbl = child
            break
    if run_tbl is None:
        return None
    refs = set()

    def walk(tbl):
        for sym in tbl.get_symbols():
            if sym.is_global() and sym.is_referenced():
                refs.add(sym.get_name())
        for child in tbl.get_children():
            walk(child)

    walk(run_tbl)
    return refs


def _module_attrs_fp(root: Path, parent_dir, module_name: str, attrs, depth: int, stack) -> str:
    if depth <= 0:
        return "depth:" + module_name
    target = _module_path_for(root, parent_dir, module_name, 0)
    if target is None:
        return "external:%s:%s" % (module_name, ",".join(attrs or ()))
    loaded = _load_module(target)
    if loaded is None:
        return "unreadable:" + _module_rel(root, target)
    tree = loaded[1]
    rel = _module_rel(root, target)
    if not attrs:
        return "module:%s:%s" % (rel, module_fingerprint(tree))
    bindings = _module_bindings(tree)
    records = []
    for attr in attrs:
        head = attr.split(".")[0]
        fp = _resolve_symbol_fp(root, target, tree, bindings, head, (), depth - 1, stack)
        records.append("%s=%s" % (attr, fp))
    return "module:%s:%s" % (rel, "|".join(sorted(records)))


def _resolve_symbol_fp(root: Path, mod_path, tree, bindings, name: str, attrs,
                       depth: int, stack) -> str:
    mod_rel = _module_rel(root, mod_path) if mod_path is not None else ""
    key = (mod_rel, name, tuple(attrs or ()))
    if key in stack:
        return "cycle:" + name
    if depth <= 0:
        return "depth:" + name
    entries = bindings.get(name)
    if not entries:
        return "missing:" + name
    next_stack = set(stack)
    next_stack.add(key)
    parent_dir = Path(mod_path).parent if mod_path is not None else None
    out = []
    for kind, node, extra in entries:
        if kind in ("def", "assign"):
            out.append("%s:%s" % (kind, _node_fp(node)))
        elif kind == "module":
            stmt_fp = _node_fp(node)
            rec = _module_attrs_fp(root, parent_dir, extra, attrs, depth - 1, next_stack)
            out.append("module:%s:%s:%s" % (stmt_fp, extra, rec))
        elif kind == "from":
            module_name, imported, level = extra
            stmt_fp = _node_fp(node)
            target = _module_path_for(root, parent_dir, module_name, level)
            if target is None:
                out.append("from_external:%s:%s.%s" % (stmt_fp, module_name, imported))
                continue
            loaded = _load_module(target)
            if loaded is None:
                out.append("from_unreadable:%s:%s" % (stmt_fp, _module_rel(root, target)))
                continue
            sub_tree = loaded[1]
            sub_bindings = _module_bindings(sub_tree)
            sub_fp = _resolve_symbol_fp(root, target, sub_tree, sub_bindings, imported,
                                        (), depth - 1, next_stack)
            out.append("from:%s:%s:%s:%s" % (
                stmt_fp, _module_rel(root, target), imported, sub_fp))
    return "|".join(sorted(out))


def _analyze_dependencies(root: Path, parent_path: Path, parent_tree: ast.AST,
                          fn_node: ast.FunctionDef, impl_specs) -> dict:
    errors = []
    injections = []
    impl_trees = []
    stem_to_rel = {Path(rel).stem: rel for rel, _fp in impl_specs}
    for rel, _want in impl_specs:
        loaded = _load_module(root / rel)
        if loaded is None:
            errors.append({"reason": "impl_unreadable", "path": rel})
            continue
        impl_trees.append((rel, loaded[0], loaded[1]))
    module_calls = []
    for n in ast.walk(fn_node):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id in stem_to_rel):
            module_calls.append(n)
    if not module_calls:
        errors.append({"reason": "wrapper_call_invalid", "count": 0})
        return {"deps": None, "errors": errors, "injections": 0}
    run_calls = [n for n in module_calls if n.func.attr == "run"]
    if not run_calls:
        # 旧式拆分：wrapper 直接调用委托模块的具名函数（如 collect_sections / run_save），
        # 依赖由局部变量算好后按位置/关键字传入，不属于 run(args, kw=kw) 注入契约。
        for call in module_calls:
            rel = stem_to_rel[call.func.value.id]
            called = next((x for x in impl_trees if x[0] == rel), None)
            if called is None:
                continue
            bindings = _module_bindings(called[2])
            if call.func.attr not in bindings:
                errors.append({"reason": "impl_call_missing", "path": rel,
                               "name": call.func.attr})
        return {"deps": None, "errors": errors, "injections": 0}
    if len(run_calls) != 1:
        errors.append({"reason": "wrapper_call_invalid", "count": len(run_calls)})
        return {"deps": None, "errors": errors, "injections": 0}
    call = run_calls[0]
    called_rel = stem_to_rel[call.func.value.id]
    called = next((x for x in impl_trees if x[0] == called_rel), None)
    if len(call.args) != 1 or not (isinstance(call.args[0], ast.Name) and call.args[0].id == "args"):
        errors.append({"reason": "wrapper_args_mismatch"})
    if any(kw.arg is None for kw in call.keywords):
        errors.append({"reason": "bad_injection", "detail": "**kwargs not allowed"})
    kws = []
    for kw in call.keywords:
        if kw.arg is None:
            continue
        if not isinstance(kw.value, ast.Name):
            errors.append({"reason": "bad_injection", "name": kw.arg,
                           "detail": "wrapper must pass a simple global name"})
            value_name = kw.arg
        else:
            value_name = kw.value.id
        kws.append((kw.arg, kw.value, value_name))
    injections = len(kws)
    if called is not None:
        src, tree = called[1], called[2]
        run_node = next((n for n in tree.body
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                         and n.name == "run"), None)
        if run_node is None:
            errors.append({"reason": "impl_run_missing", "path": called_rel})
        else:
            pos = [a.arg for a in run_node.args.args]
            if pos != ["args"] or run_node.args.vararg or run_node.args.kwarg:
                errors.append({"reason": "impl_run_signature", "path": called_rel})
            kwonly = [a.arg for a in run_node.args.kwonlyargs]
            defaults = run_node.args.kw_defaults or []
            required = []
            for i, arg in enumerate(run_node.args.kwonlyargs):
                default = defaults[i] if i < len(defaults) else None
                if default is None:
                    required.append(arg.arg)
            provided = [name for name, _val, _vname in kws]
            missing = [name for name in required if name not in provided]
            extra = [name for name in provided if name not in set(kwonly)]
            if missing:
                errors.append({"reason": "missing_injection", "names": missing})
            if extra:
                errors.append({"reason": "extra_injection", "names": extra})
            refs = _impl_global_refs(src, called_rel)
            if refs is None:
                errors.append({"reason": "impl_run_missing", "path": called_rel})
            else:
                top_names = set(_module_bindings(tree).keys())
                top_names |= set(dir(builtins))
                top_names |= {"__name__", "__file__", "__doc__", "__package__", "__builtins__"}
                missing_globals = sorted(refs - top_names)
                if missing_globals:
                    errors.append({"reason": "impl_global_missing", "names": missing_globals})
    if kws:
        parent_bindings = _module_bindings(parent_tree)
        impl_tree_objs = [x[2] for x in impl_trees]
        records = []
        for name, _val, value_name in sorted(kws, key=lambda kv: kv[0]):
            entries = parent_bindings.get(value_name)
            if not entries:
                errors.append({"reason": "unresolved_wrapper_dependency", "name": name,
                               "binding": value_name})
                records.append([name, "unresolved"])
                continue
            attrs = set()
            for impl_tree in impl_tree_objs:
                attrs.update(_used_module_attrs(impl_tree, name))
            fp = _resolve_symbol_fp(root, parent_path, parent_tree, parent_bindings,
                                    value_name, tuple(sorted(attrs)), 5, set())
            records.append([name, fp])
        payload = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
        deps_fp = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
    else:
        deps_fp = None
    return {"deps": deps_fp, "errors": errors, "injections": injections}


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
    """解析单个文件，返回 optimized / invalid / dependencyChecked。"""
    p = Path(path)
    try:
        src = p.read_text(encoding="utf-8")
    except OSError:
        return {"optimized": {}, "invalid": [], "dependencyChecked": 0}
    root = _resolve_repo_root(p, repo_root)
    result = {"optimized": {}, "invalid": [], "dependencyChecked": 0}
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return result
    lines = src.splitlines()
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        block = _trailing_block(lines, node)
        marker_line = None
        if block:
            m_last = MARKER_RE.match(block[-1][1])
            if m_last:
                marker_line = block[-1][0]
                actual_fp = function_fingerprint(node)
                declared = m_last.group("fp").lower()
                impl_specs = _parse_impl_specs(m_last.group("impls"))
                declared_deps = (m_last.group("deps") or "").lower()
                base_row = {
                    "function": node.name,
                    "line": marker_line,
                    "date": m_last.group("date"),
                    "declaredFp": declared,
                    "actualFp": actual_fp,
                }
                if impl_specs is None or (declared_deps and not impl_specs):
                    result["invalid"].append({**base_row, "reason": "bad_marker"})
                elif declared != actual_fp:
                    result["invalid"].append({**base_row, "reason": "fingerprint_mismatch"})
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
                            **base_row,
                            "reason": reason,
                            "implFailures": failures,
                        })
                    else:
                        dep_info = {"deps": None, "errors": [], "injections": 0}
                        if impl_specs:
                            result["dependencyChecked"] += 1
                            dep_info = _analyze_dependencies(
                                root, p, tree, node, impl_specs)
                        if dep_info["errors"]:
                            result["invalid"].append({
                                **base_row,
                                "reason": "dependency_error",
                                "dependencyErrors": dep_info["errors"],
                                "actualDeps": dep_info["deps"] or "",
                            })
                        elif impl_specs and dep_info["deps"] and not declared_deps:
                            result["invalid"].append({
                                **base_row,
                                "reason": "deps_missing",
                                "actualDeps": dep_info["deps"],
                            })
                        elif declared_deps != (dep_info["deps"] or ""):
                            result["invalid"].append({
                                **base_row,
                                "reason": "deps_mismatch",
                                "declaredDeps": declared_deps,
                                "actualDeps": dep_info["deps"] or "",
                            })
                        else:
                            result["optimized"][node.name] = {
                                "date": m_last.group("date"),
                                "fp": declared,
                                "line": marker_line,
                                "impl": [{"path": r, "fp": f} for r, f in impl_specs],
                                "deps": declared_deps,
                                "injections": dep_info["injections"],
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
        actual_fp = function_fingerprint(node)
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


def usage_totals(usage) -> dict[str, int] | None:
    """把使用量快照/映射归一成 {规范工具名小写: 累计成功次数}；无法识别返回 None。"""
    if not isinstance(usage, dict):
        return None
    src = usage
    if "tools" not in src:
        windows = usage.get("windows")
        if isinstance(windows, dict) and isinstance(windows.get("all"), dict):
            src = windows["all"]
    rows = src.get("tools")
    if rows is None:
        # 已归一映射：{name: count} 或 {name: {"count": n}}
        if not src:
            return None
        if any(key in src for key in ("initialized", "total", "windows", "startedAt")):
            return None
        rows = src
    out: dict[str, int] = {}
    if isinstance(rows, dict):
        pairs = rows.items()
    elif isinstance(rows, list):
        pairs = ((row.get("name"), row.get("count")) for row in rows if isinstance(row, dict))
    else:
        return None
    for name, value in pairs:
        key = str(name or "").strip().lower()
        if not key:
            continue
        if isinstance(value, dict):
            value = value.get("count")
        try:
            count = max(0, int(value or 0))
        except (TypeError, ValueError):
            count = 0
        out[key] = out.get(key, 0) + count
    return out


def apply_beta_marks(packages_data: list, usage, threshold: int = BETA_USAGE_THRESHOLD) -> dict:
    """按累计成功使用次数标记低频工具：不足 threshold 次的技能叶写入 leaf["beta"]=True。"""
    summary = {"available": False, "threshold": int(threshold), "count": 0, "total": 0}
    totals = usage_totals(usage)
    leaves = []
    op_to_tool: dict[str, str] = {}
    for pkg in packages_data or []:
        for branch in pkg.get("branches") or []:
            for leaf in branch.get("leaves") or []:
                if not isinstance(leaf, dict):
                    continue
                leaves.append(leaf)
                name = str(leaf.get("name") or "").strip().lower()
                ops = leaf.get("ops") if isinstance(leaf.get("ops"), list) else []
                op = str(leaf.get("op") or "").strip().lower()
                names = [str(x).strip().lower() for x in ops if str(x).strip()]
                if op and op not in names:
                    names.append(op)
                if name and names and leaf.get("kind") != "op" and leaf.get("registered") is not False:
                    for op_name in names:
                        op_to_tool.setdefault(op_name, name)
    if totals is None:
        for pkg in packages_data or []:
            for branch in pkg.get("branches") or []:
                for leaf in branch.get("leaves") or []:
                    if isinstance(leaf, dict):
                        leaf.pop("beta", None)
                        leaf.pop("betaCount", None)
                        leaf.pop("betaReason", None)
        return summary
    summary["available"] = True
    for leaf in leaves:
        leaf.pop("beta", None)
        leaf.pop("betaCount", None)
        leaf.pop("betaReason", None)
        op = str(leaf.get("op") or "").strip().lower()
        ops = [str(x).strip().lower() for x in (leaf.get("ops") or []) if str(x).strip()]
        kind = str(leaf.get("kind") or "")
        if kind not in ("", "tool", "op") or leaf.get("heat") is False:
            continue
        name = str(leaf.get("name") or "").strip().lower()
        # 架构 L2 的 op 叶没有 op/ops 字段，叶名本身即 op 名；同样按所属工具用量判定。
        if not op and not ops and not (kind == "op" and name):
            continue
        candidates = []
        if name:
            candidates.append(name)
        op_names = ([op] + ops) if (op or ops) else [name]
        for op_name in op_names:
            if not op_name:
                continue
            mapped = op_to_tool.get(op_name)
            if mapped:
                candidates.append(mapped)
            candidates.append(op_name)
        key = next((item for item in candidates if item in totals), candidates[0] if candidates else "")
        count = max(0, int(totals.get(key, 0) or 0))
        summary["total"] += 1
        if count < int(threshold):
            leaf["beta"] = True
            leaf["betaCount"] = count
            leaf["betaReason"] = "累计成功使用不足%d次" % int(threshold)
            summary["count"] += 1
    return summary


def apply_tree_marks(packages_data: list, repo, ops: dict, usage=None) -> None:
    """扫描源码注释，给已优化工具叶写入 leaf["slim"]=True；有使用量时同时写 Beta 标记。"""
    if repo:
        root = Path(repo)
        file_cache: dict[str, dict[str, str]] = {}
        for pkg in packages_data or []:
            for branch in pkg.get("branches") or []:
                for leaf in branch.get("leaves") or []:
                    targets = _leaf_targets(leaf, ops)
                    for rel_path, func_name in targets:
                        if rel_path not in file_cache:
                            file_cache[rel_path] = _file_marks(root, rel_path)
                        if func_name in file_cache[rel_path]:
                            leaf["slim"] = True
                            break
    apply_beta_marks(packages_data, usage)


def _load_contract(repo: Path) -> dict:
    path = repo / "contract.json"
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


STABLE_SCAN_COUNT = 3
REVIEW_REMINDER_DAYS = 7
SCAN_STATE_NAME = "slim_marks_scan_state.json"


def _today() -> datetime.date:
    return datetime.date.today()


def _scan_state_path() -> Path:
    override = os.environ.get("SW_FORGE_SLIM_STATE", "").strip()
    if override:
        return Path(override)
    work = os.environ.get("SW_FORGE_WORK", "").strip()
    if not work:
        local = os.environ.get("LOCALAPPDATA") or (
            Path.home() / "AppData" / "Local")
        work = str(Path(local) / "sw-forge")
    return Path(work) / SCAN_STATE_NAME


def _load_scan_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "repos": {}}


def _save_scan_state(path: Path, data: dict) -> str:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, path)
        return ""
    except OSError as exc:
        return "%s: %s" % (type(exc).__name__, exc)


def _mark_signature(meta: dict) -> str:
    impl = ",".join("%s=%s" % (item.get("path", ""), item.get("fp", ""))
                    for item in meta.get("impl") or [])
    return "|".join((
        str(meta.get("fp", "")),
        str(meta.get("deps", "")),
        impl,
    ))


def _apply_scan_stability(root: Path, optimized: list[dict],
                          invalid: list[dict]) -> dict:
    """写入扫描历史：连续 3 次跨天扫描无改动转稳定；时间到期只提醒不摘标。"""
    path = _scan_state_path()
    state = _load_scan_state(path)
    repos = state.setdefault("repos", {})
    if not isinstance(repos, dict):
        repos = {}
        state["repos"] = repos
    repo_key = os.path.normcase(str(root.resolve()))
    entries = repos.get(repo_key)
    if not isinstance(entries, dict):
        entries = {}
        repos[repo_key] = entries

    today = _today()
    today_s = today.isoformat()
    seen_keys: set[str] = set()
    stable_count = 0
    observing_count = 0

    for row in optimized:
        key = "%s::%s" % (row.get("file", ""), row.get("function", ""))
        seen_keys.add(key)
        sig = _mark_signature(row)
        entry = entries.get(key)
        if not isinstance(entry, dict) or entry.get("sig") != sig:
            entry = {"sig": sig, "dates": [], "stable": False,
                     "stableDate": "", "lastSeen": ""}
        dates = [str(d) for d in entry.get("dates") or [] if str(d)]
        review_due = False
        last_seen = str(entry.get("lastSeen") or "")
        if last_seen:
            try:
                gap = (today - datetime.date.fromisoformat(last_seen)).days
                review_due = gap > REVIEW_REMINDER_DAYS
            except ValueError:
                review_due = False
        if today_s not in dates:
            dates.append(today_s)
        dates = sorted(set(dates))
        stable = bool(entry.get("stable")) or len(dates) >= STABLE_SCAN_COUNT
        stable_date = str(entry.get("stableDate") or "")
        if stable and not stable_date:
            stable_date = dates[STABLE_SCAN_COUNT - 1]
        entry.update({
            "sig": sig,
            "dates": dates,
            "stable": stable,
            "stableDate": stable_date,
            "lastSeen": today_s,
        })
        entries[key] = entry
        row["state"] = "stable" if stable else "observing"
        row["scanCount"] = len(dates)
        row["scanDates"] = dates
        row["stableDate"] = stable_date
        row["reviewDue"] = review_due
        if stable:
            stable_count += 1
        else:
            observing_count += 1

    for bad in invalid:
        key = "%s::%s" % (bad.get("file", ""), bad.get("function", ""))
        entries.pop(key, None)
        seen_keys.discard(key)

    # 已不存在的标记同步清掉，避免同一函数删除重加后继承旧观察记录。
    for key in list(entries):
        if key not in seen_keys and "::" in key:
            entries.pop(key, None)

    error = _save_scan_state(path, state)
    summary = {
        "rule": "连续%d次跨天全量扫描无改动判定稳定；稳定后不按时间过期，时间到期只作复核提醒" % STABLE_SCAN_COUNT,
        "window": STABLE_SCAN_COUNT,
        "reviewReminderDays": REVIEW_REMINDER_DAYS,
        "reviewDue": sum(1 for row in optimized if row.get("reviewDue")),
        "stable": stable_count,
        "observing": observing_count,
    }
    if error:
        summary["stateError"] = error
    return summary


def dev_optimized(repo: str | Path, usage=None) -> dict:
    """ForgeDock 已优化指纹读取工具（只读）。

    整理规则：
    - 只认函数末尾注释块的最后一条：`# YYYY-MM-DD 已进行优化 fp=xxxxxxxx`；
      入口把主体拆到独立模块时，追加 ` impl=仓库相对路径=xxxxxxxx[,...]`，
      impl 取委托模块整体 AST 归一化指纹，模块任何代码改动都会使旧标记失效。
      入口再以 `impl.run(args, dep=dep, ...)` 注入依赖时，再追加 ` deps=xxxxxxxx`：
      deps 取所有注入依赖的解析指纹（父文件 helper、导入的本地函数/常量、模块实际用到的属性）
      按名排序后的整体指纹；任一被注入 helper 改动也会使旧标记失效。
    - fp 是函数 AST 归一化后的 sha256 前 8 位；函数体、文档、委托模块或注入依赖改动后指纹变化，旧标记自动失效。
    - 失效原因：fingerprint_mismatch（入口指纹不匹配）、impl_mismatch（委托模块指纹不匹配）、
      impl_missing（委托模块找不到或无法解析）、deps_missing（缺少 deps 指纹）、
      deps_mismatch（依赖指纹不匹配）、dependency_error（静态注入校验失败，含 wrapper 调用/签名、
      wrapper 依赖无法解析、impl 引用未定义未注入全局名）、not_at_end（标记不在末尾）、bad_marker（缺合法 fp）。
    - 扫描源码只读，不改源码；另把扫描历史写入本机状态文件，用于稳定态判定。
      连续 3 次跨天全量扫描无改动且全部通过时转为 stable，稳定后不按时间过期；
      距离上次扫描超过 7 天只在本次标记 reviewDue 提醒，不摘金标、不判失效。
      状态文件位置优先 SW_FORGE_SLIM_STATE，其次 SW_FORGE_WORK，默认
      %LOCALAPPDATA%/sw-forge/slim_marks_scan_state.json。
    实机用途：
    - 供 Dock 开发进度/架构视图判断哪些工具应显示金色「✂ 已优化」标记。
    - 通过本地只读接口 GET /api/optimized 返回已优化清单、失效清单与原因。
    - 传入 usage 快照时，按累计成功使用次数不足 10 次标记 Beta 工具（不修改支持等级）。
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
    dependency_checked = 0
    for rel_path in files:
        detail = _inspect_file(root / rel_path, repo_root=root)
        dependency_checked += int(detail.get("dependencyChecked", 0))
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
                "deps": meta.get("deps", ""),
                "injections": meta.get("injections", 0),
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
    stability = _apply_scan_stability(root, optimized, invalid)
    dep_reasons = {"deps_mismatch", "deps_missing", "dependency_error"}
    dep_errors = [row for row in invalid if row.get("reason") in dep_reasons]
    totals = usage_totals(usage)
    beta_tools: list[dict] = []
    beta_ops: list[dict] = []
    if totals is not None:
        for tool in tools:
            name = str(tool.get("name") or "").strip()
            if not name:
                continue
            count = max(0, int(totals.get(name.lower(), 0) or 0))
            if count < BETA_USAGE_THRESHOLD:
                beta_tools.append({"name": name, "count": count})
        for op_name in contract.get("opOnly") or []:
            name = str(op_name or "").strip()
            if not name:
                continue
            count = max(0, int(totals.get(name.lower(), 0) or 0))
            if count < BETA_USAGE_THRESHOLD:
                beta_ops.append({"name": name, "count": count, "kind": "opOnly"})
        beta_tools.sort(key=lambda row: (row["count"], row["name"].lower()))
        beta_ops.sort(key=lambda row: (row["count"], row["name"].lower()))
    beta_items = beta_tools + beta_ops
    beta_summary = {
        "threshold": BETA_USAGE_THRESHOLD,
        "available": totals is not None,
        "count": len(beta_items),
        "tools": beta_tools,
        "opOnly": beta_ops,
    }
    return {
        "ok": True,
        "owner": "forge-dock",
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "repo": str(root),
        "counts": {
            "files": len(files),
            "optimized": len(optimized),
            "invalid": len(invalid),
            "stable": stability.get("stable", 0),
            "observing": stability.get("observing", 0),
            "beta": len(beta_items),
        },
        "stability": stability,
        "dependencyCheck": {
            "checked": dependency_checked,
            "failed": len(dep_errors),
            "errors": dep_errors,
        },
        "beta": beta_summary,
        "optimized": optimized,
        "invalid": invalid,
    }
    # 2027-01-01 已进行优化 fp=d0bbf482


def check_dependencies(repo: str | Path) -> dict:
    """只读静态依赖检测入口：校验所有入口的注入签名、全局依赖与 deps 指纹。"""
    res = dev_optimized(repo)
    if not res.get("ok"):
        return res
    check = res.get("dependencyCheck") or {}
    return {
        "ok": int(check.get("failed", 0)) == 0,
        "owner": "forge-dock",
        "generatedAt": res.get("generatedAt", ""),
        "repo": res.get("repo", ""),
        "checked": check.get("checked", 0),
        "failed": check.get("failed", 0),
        "errors": check.get("errors", []),
    }
