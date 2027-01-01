# -*- coding: utf-8 -*-
"""离线静态检查：非批量区 op 的只读 COM 批量规则（P2）。

规则（与 references/com-interfaces.md 一致）：
  凡 `sw_core.batch_applicable(op) == False` 的 op（在 `_COM_BATCH_SKIP` 或
  `drawing*/dwg_*` 前缀内），如果其 handler 直接调用只读重扫描 helper，
  必须自己（或调用的同模块 helper）显式包 `sw_com.command_batch`，否则
  SW 每次 COM 调用都会走 UI/刷新慢路径。已知必须保留即时刷新的视口/截图类 op
  列在 ALLOW 中并写明理由。

同时校验 verify_delivery 的 5 个只读阶段仍经 _run_readonly 包 command_batch。
扫描器带自举例：构造一个“非批量 op 直接调 _take_snapshot 未包批量”的假源码，
必须被报出来，防止扫描器本身失效。
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "core" / "py"))
import sw_core  # noqa: E402

# 只读重扫描 / 逐面逐边 COM 读取的特征名（直调即视为慢路径风险）
HEAVY = {
    "list_features", "sketch_bounds", "_read_tree_hygiene", "_take_snapshot",
    "_scan_overrides", "_probe_overrides", "_tree_hygiene", "geometry_diag",
    "GetFaces", "GetEdges", "GetMaterialPropertyValues2", "GetBox", "GetArea",
    "GetFeatureByID", "GetFeatures", "GetVertices", "GetPersistReference3",
    "GetFirstFeature", "GetNextFeature",
}

# 非批量区里已知合规的例外（不是漏包批量，而是必须保持即时刷新/UI 路径）
ALLOW = {
    "view": "视口/截图类必须保留即时图形刷新；不走只读扫描批量（diag 另受 budget 限制）",
}

VERIFY_PHASES = ("memoryDiag", "treeHygiene", "snapshotBefore", "snapshotAfter", "afterDiag")


def cname(node):
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _op_name(node):
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name) and dec.id == "op":
            return node.name
        if isinstance(dec, ast.Call) and cname(dec.func) == "op":
            if dec.args and isinstance(dec.args[0], ast.Constant):
                return dec.args[0].value
            return node.name
    return None


def _direct_calls(node):
    return {cname(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)}


def scan_module(tree):
    """返回 [(op, hits)]：非批量 op 直调 HEAVY 且 handler/同模块 helper 不含 command_batch。"""
    funcs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    out = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        opname = _op_name(node)
        if not opname or opname in ALLOW or sw_core.batch_applicable(opname):
            continue
        calls = _direct_calls(node)
        hits = sorted(calls & HEAVY)
        if not hits:
            continue
        wrapped = "command_batch" in calls
        if not wrapped:
            for nm in calls:
                if nm in funcs and "command_batch" in _direct_calls(funcs[nm]):
                    wrapped = True
        if not wrapped:
            out.append((opname, hits))
    return out


def test_scanner_self():
    bad_src = """
@op
def save(args):
    x = _take_snapshot(sw, args.get("doc"))
    return {"ok": True, "data": x}

@op
def not_in_skip(args):
    state = {}
    with sw_com.command_batch(sw, op="not_in_skip", status=state):
        return _take_snapshot(sw, args.get("doc"))
"""
    tree = ast.parse(bad_src)
    # save 在 _COM_BATCH_SKIP 内且没包批量 -> 必须命中；not_in_skip 走自动批量 -> 跳过扫描
    rows = scan_module(tree)
    expect(any(op == "save" and "_take_snapshot" in hits for op, hits in rows),
           "自举例未报出未包批量的跳过 op：%r" % (rows,))
    expect(not any(op == "not_in_skip" for op, _ in rows), rows)


def expect(cond, msg=""):
    if not cond:
        raise AssertionError(msg or "expect failed")


def test_real_packages():
    violations = []
    scanned_ops = 0
    for path in sorted((ROOT / "packages").glob("*/py/ops_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                opname = _op_name(node)
                if opname and not sw_core.batch_applicable(opname):
                    scanned_ops += 1
        for op, hits in scan_module(tree):
            violations.append("%s:%s hits=%s" % (path.name, op, ",".join(hits)))
    expect(not violations, "非批量 op 直调只读重扫描未包 command_batch：\n  " + "\n  ".join(violations))
    expect(scanned_ops >= 20, "扫描到的非批量 op 太少：%d" % scanned_ops)
    return scanned_ops


def test_verify_stages_wrapped():
    src = (ROOT / "packages" / "core" / "py" / "ops_delivery.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    funcs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    v = funcs.get("verify_delivery")
    expect(v is not None, "缺 verify_delivery 主体")
    nested = {n.name: n for n in v.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    run = nested.get("_run_readonly")
    expect(run is not None, "verify_delivery 内缺 _run_readonly")
    expect("command_batch" in _direct_calls(run), "_run_readonly 未包 command_batch")
    v_text = ast.get_source_segment(src, v) or ""
    for phase in VERIFY_PHASES:
        expect(('"%s"' % phase) in v_text, "verify_delivery 缺阶段 %s" % phase)
    calls = [c for c in ast.walk(v) if isinstance(c, ast.Call) and cname(c.func) == "_run_readonly"]
    expect(len(calls) >= 5, "verify_delivery 未对 5 个阶段统一走 _run_readonly（%d）" % len(calls))


def main():
    test_scanner_self()
    n = test_real_packages()
    test_verify_stages_wrapped()
    print("PASS regression_readonly_batch_policy (扫描非批量 op %d 个，无未包批量的只读重扫描；verify 5 阶段均走 _run_readonly)" % n)


if __name__ == "__main__":
    main()