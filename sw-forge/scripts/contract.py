#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sw-forge 单一契约：工具 / op / MCP 工具 的唯一同源账本。

用法（在 sw-forge 目录下，任意 Python 3.9+，纯标准库）：
    python scripts/contract.py            # 校验（只读）：contract.json 与代码一致、三份文档计数/名单一致
    python scripts/contract.py --sync     # 生成 contract.json，并把 README / TOOLS / SKILL 里的计数改对
    python scripts/contract.py --json     # 输出机器可读结果（可与 --check / --sync 组合）
    python scripts/contract.py --repo DIR # 指向别的 sw-forge 根（测试用）

数据来源（全部代码实读，不手写）：
    op      = packages/<包>/py/ops_*.py 里 @op 装饰的函数 + 模块级 OPS = {...} 字典
    JS 工具 = packages/<包>/lib/**/*.js 里 defineTool({ name: 'sw_...', ... }) 块
              （块内 call('op') 字面量 = 该工具调用的 op；目前每个工具恰好 1 个 op）
    MCP 工具= packages/core/py/forge_mcp.py 的 TOOLS 列表里的 sw_* 名称

新增一个 op 只改代码一处：写好 @op → 跑 `python scripts/contract.py --sync`。
若新 op 没注册 JS 工具，还需在 SKILL.md「op 速查」和 README/TOOLS 的「只有 op」句里补名字
（--sync 不会替你编描述，缺了会直接报出来，退出码 1）。
"""
import argparse
import ast
import glob
import json
import os
import re
import sys

PKGS = ["core", "feature", "surface", "mesh", "param", "drawing", "sheetmetal", "analysis"]
SCHEMA = "sw-forge-contract/1"
CONTRACT_REL = "contract.json"
README_REL = "README.md"
TOOLS_REL = "TOOLS.md"
SKILL_REL = os.path.join("docs", "skills", "sw-forge", "SKILL.md")
MCP_PY_REL = os.path.join("packages", "core", "py", "forge_mcp.py")


# ---------------------------------------------------------------- 扫描

def scan_ops(repo):
    ops = []
    for pkg in PKGS:
        pattern = os.path.join(repo, "packages", pkg, "py", "ops_*.py")
        for path in sorted(glob.glob(pattern)):
            rel = os.path.relpath(path, repo).replace("\\", "/")
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src, filename=path)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    decs = []
                    for d in node.decorator_list:
                        if isinstance(d, ast.Name):
                            decs.append(d.id)
                        elif isinstance(d, ast.Attribute):
                            decs.append(d.attr)
                    if "op" in decs:
                        doc = (ast.get_docstring(node) or "").strip().splitlines()
                        summary = " ".join(doc[0].split())[:160] if doc else ""
                        ops.append({
                            "name": node.name,
                            "package": pkg,
                            "file": rel,
                            "doc": summary,
                        })
                elif isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name) and t.id == "OPS" and isinstance(node.value, ast.Dict):
                            for k, v in zip(node.value.keys, node.value.values):
                                if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
                                    continue
                                fn = v.id if isinstance(v, ast.Name) else getattr(v, "attr", None)
                                doc = ""
                                if isinstance(fn, str):
                                    for n2 in tree.body:
                                        if isinstance(n2, (ast.FunctionDef, ast.AsyncFunctionDef)) and n2.name == fn:
                                            d2 = (ast.get_docstring(n2) or "").strip().splitlines()
                                            doc = " ".join(d2[0].split())[:160] if d2 else ""
                                            break
                                ops.append({
                                    "name": k.value,
                                    "package": pkg,
                                    "file": rel,
                                    "doc": doc,
                                })
    # 去重检查（同名 op 会在桥里互相覆盖，属于错误）
    seen = {}
    dup = []
    for o in ops:
        if o["name"] in seen:
            dup.append(o["name"])
        seen[o["name"]] = True
    ops.sort(key=lambda x: x["name"])
    return ops, sorted(set(dup))


def scan_tools(repo):
    tools = []
    for pkg in PKGS:
        pattern = os.path.join(repo, "packages", pkg, "lib", "**", "*.js")
        for path in sorted(glob.glob(pattern, recursive=True)):
            rel = os.path.relpath(path, repo).replace("\\", "/")
            with open(path, encoding="utf-8") as f:
                src = f.read()
            if "defineTool({" not in src:
                continue
            for chunk in src.split("defineTool({")[1:]:
                m = re.search(r"name:\s*['\"](sw_[a-z0-9_]+)['\"]", chunk[:400])
                if not m:
                    continue
                called = sorted(set(re.findall(r"call\(\s*['\"]([a-z][a-z0-9_]*)['\"]", chunk)))
                tools.append({
                    "name": m.group(1),
                    "package": pkg,
                    "file": rel,
                    "ops": called,
                })
    seen = {}
    dup = []
    for t in tools:
        if t["name"] in seen:
            dup.append(t["name"])
        seen[t["name"]] = True
    tools.sort(key=lambda x: x["name"])
    return tools, sorted(set(dup))


def scan_mcp_tools(repo):
    path = os.path.join(repo, MCP_PY_REL)
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"^TOOLS\s*=\s*\[(.*?)^\]", src, flags=re.S | re.M)
    body = m.group(1) if m else src
    names = re.findall(r"\"name\"\s*:\s*\"(sw_[a-z0-9_]+)\"", body)
    out = []
    for n in names:
        if n not in out:
            out.append(n)
    return out


def build_contract(repo):
    ops, dup_ops = scan_ops(repo)
    tools, dup_tools = scan_tools(repo)
    mcp_tools = scan_mcp_tools(repo)

    op_names = {o["name"] for o in ops}
    tool_ops = {c for t in tools for c in t["ops"]}
    op_only = sorted(op_names - tool_ops)
    dangling = sorted(tool_ops - op_names)
    no_op_tools = sorted(t["name"] for t in tools if not t["ops"])
    multi_op_tools = sorted(t["name"] for t in tools if len(t["ops"]) > 1)

    by_pkg = {}
    for pkg in PKGS:
        by_pkg[pkg] = {
            "tools": sum(1 for t in tools if t["package"] == pkg),
            "ops": sum(1 for o in ops if o["package"] == pkg),
        }

    contract = {
        "schema": SCHEMA,
        "note": "由 scripts/contract.py 从代码扫描生成，勿手改；改 op/工具后跑 python scripts/contract.py --sync",
        "counts": {
            "tools": len(tools),
            "ops": len(ops),
            "mcpTools": len(mcp_tools),
            "opOnly": len(op_only),
            "byPackage": by_pkg,
        },
        "opOnly": op_only,
        "mcpTools": mcp_tools,
        "tools": tools,
        "ops": ops,
    }
    issues = {
        "dupOps": dup_ops,
        "dupTools": dup_tools,
        "danglingToolOps": dangling,
        "noOpTools": no_op_tools,
        "multiOpTools": multi_op_tools,
    }
    return contract, issues


# ---------------------------------------------------------------- 文档读写

def read_text(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def sub_once(text, pattern, repl, label, problems, flags=0):
    """做一次正则替换；恰好命中 1 处才动手，命中 0/多处记问题。"""
    ms = list(re.finditer(pattern, text, flags))
    if len(ms) != 1:
        problems.append("%s：模式命中 %d 处（应 1 处），未改" % (label, len(ms)))
        return text, False
    new = text[:ms[0].start()] + ms[0].expand(repl) + text[ms[0].end():]
    return new, new != text


# ---------------------------------------------------------------- README

README_TABLE_RE = re.compile(
    r"^(\|\s*sw-forge(?P<suffix>-[a-z]+)?\s*\|.*\|\s*)(?P<n>\d+)(\s*\|\s*)$", re.M)
README_TOTAL_RE = r"共 \*\*(\d+) 个注册工具 / 桥 (\d+) 个 op\*\*"
README_OPONLY_RE = r"(\d+) 个 op 只有 op、没注册 JS 工具：([^\n]*)"


def check_or_sync_readme(repo, contract, sync, problems):
    path = os.path.join(repo, README_REL)
    if not os.path.isfile(path):
        problems.append("README.md 不存在")
        return
    text = read_text(path)
    tools_n = contract["counts"]["tools"]
    ops_n = contract["counts"]["ops"]
    op_only = contract["opOnly"]
    by_pkg = contract["counts"]["byPackage"]

    def repl_table(m):
        pkg = "core" if not m.group("suffix") else m.group("suffix")[1:]
        n = by_pkg.get(pkg, {}).get("tools")
        if n is None:
            return m.group(0)
        return m.group(1) + str(n) + m.group(4)

    new = README_TABLE_RE.sub(repl_table, text)
    if new != text:
        if sync:
            text = new
        else:
            problems.append("README.md：工具表每包数量与代码不一致")

    new, changed = sub_once(text, README_TOTAL_RE, r"共 **%d 个注册工具 / 桥 %d 个 op**" % (tools_n, ops_n),
                            "README.md 总计数", problems)
    if changed:
        if sync:
            text = new
        else:
            problems.append("README.md：总计数与代码不一致（应为 %d 工具 / %d op）" % (tools_n, ops_n))

    ms = list(re.finditer(README_OPONLY_RE, text))
    if len(ms) != 1:
        problems.append("README.md：『N 个 op 只有 op』句命中 %d 处（应 1 处）" % len(ms))
    else:
        m = ms[0]
        n_old = m.group(1)
        names_part = m.group(2)
        missing = [n for n in op_only if ("`%s`" % n) not in names_part]
        if missing:
            problems.append("README.md：『只有 op』句缺名字 %s（请补说明）" % "、".join(missing))
        if n_old != str(len(op_only)):
            if sync and not missing:
                text = text[:m.start(1)] + str(len(op_only)) + text[m.end(1):]
            elif not sync:
                problems.append("README.md：『只有 op』数量 %s ≠ %d" % (n_old, len(op_only)))

    if sync:
        write_text(path, text)


# ---------------------------------------------------------------- TOOLS

TOOLS_HEAD_RE = (r"\*\*(\d+) 个注册工具\*\*（[^）]*）"
                 r"· 桥 \*\*(\d+) 个 op\*\*（(\d+) 个只有 op：([^）]*)）")
TOOLS_OPCOUNT_RE = r"桥 op \*\*(\d+) 个\*\*"
TOOLS_ACCEPT_RE = (r"- \*\*(\d+) 个注册\*\*（[^）]*）：([^；]*)；"
                   r"桥 (\d+) 个 op")


def check_or_sync_tools(repo, contract, sync, problems):
    path = os.path.join(repo, TOOLS_REL)
    if not os.path.isfile(path):
        problems.append("TOOLS.md 不存在")
        return
    text = read_text(path)
    tools_n = contract["counts"]["tools"]
    ops_n = contract["counts"]["ops"]
    op_only = contract["opOnly"]
    by_pkg = contract["counts"]["byPackage"]
    pkgs_str = " / ".join("%s %d" % (p, by_pkg[p]["tools"]) for p in PKGS)

    ms = list(re.finditer(TOOLS_HEAD_RE, text))
    if len(ms) != 1:
        problems.append("TOOLS.md：文首口径行命中 %d 处（应 1 处）" % len(ms))
    else:
        m = ms[0]
        missing = [n for n in op_only if ("`%s`" % n) not in m.group(4)]
        if missing:
            problems.append("TOOLS.md：文首『只有 op』缺名字 %s（请补说明）" % "、".join(missing))
        want = "**%d 个注册工具**（%s）· 桥 **%d 个 op**（%d 个只有 op：%s）" % (
            tools_n, pkgs_str, ops_n, len(op_only), m.group(4))
        if m.group(0) != want:
            if sync:
                text = text[:m.start()] + want + text[m.end():]
            else:
                problems.append("TOOLS.md：文首口径行与代码不一致（应为 %d 工具 / %d op）" % (tools_n, ops_n))

    # 「桥 op **N 个**」在文首口径行（已同步）之外出现一次；要求等于当前 op 数
    ms2 = list(re.finditer(TOOLS_OPCOUNT_RE, text))
    if not ms2:
        problems.append("TOOLS.md：找不到『桥 op **N 个**』")
    else:
        for m in ms2:
            if m.group(1) == str(ops_n):
                continue
            if sync:
                text = text[:m.start(1)] + str(ops_n) + text[m.end(1):]
            else:
                problems.append("TOOLS.md：『桥 op **%s 个**』与代码不一致（应为 %d）" % (m.group(1), ops_n))

    ms3 = list(re.finditer(TOOLS_ACCEPT_RE, text))
    if len(ms3) != 1:
        problems.append("TOOLS.md：验收状态计数句命中 %d 处（应 1 处）" % len(ms3))
    else:
        m = ms3[0]
        if m.group(1) != str(tools_n) or m.group(3) != str(ops_n) or m.group(2) != pkgs_str:
            if sync:
                seg = m.group(0)
                seg = seg.replace("**%s 个注册**" % m.group(1), "**%d 个注册**" % tools_n, 1)
                seg = seg.replace("）：%s；" % m.group(2), "）：%s；" % pkgs_str, 1)
                seg = re.sub(r"桥 \d+ 个 op", "桥 %d 个 op" % ops_n, seg, count=1)
                text = text[:m.start()] + seg + text[m.end():]
            else:
                problems.append("TOOLS.md：验收状态计数 %s 工具 / %s op 与代码不一致（应为 %d / %d）"
                                % (m.group(1), m.group(3), tools_n, ops_n))

    missing_tools = [t["name"] for t in contract["tools"] if ("`%s`" % t["name"]) not in text]
    if missing_tools:
        problems.append("TOOLS.md：工具清单缺 %d 个工具：%s" % (len(missing_tools), "、".join(missing_tools)))

    if sync:
        write_text(path, text)


# ---------------------------------------------------------------- SKILL

SKILL_MCP_RE = r"把全部 \*\*(\d+) 个 op\*\* 包成 \*\*(\d+) 个 `sw_\*` 工具\*\*"
SKILL_FALLBACK_RE = r"兜底：任意 op 名 \+ 参数，(\d+) 个全覆盖"
SKILL_HEAD_RE = r"^## op 速查（(\d+) 个）"


def check_or_sync_skill(repo, contract, checks, sync, problems):
    path = os.path.join(repo, SKILL_REL)
    if not os.path.isfile(path):
        problems.append("docs/skills/sw-forge/SKILL.md 不存在")
        return
    text = read_text(path)
    ops_n = contract["counts"]["ops"]
    mcp_n = contract["counts"]["mcpTools"]

    def want_sub(pattern, repl, label, flags=0):
        nonlocal text
        ms = list(re.finditer(pattern, text, flags))
        if len(ms) != 1:
            problems.append("SKILL.md：%s 命中 %d 处（应 1 处）" % (label, len(ms)))
            return
        m = ms[0]
        new_seg = m.expand(repl)
        if m.group(0) != new_seg:
            if sync:
                text = text[:m.start()] + new_seg + text[m.end():]
            else:
                problems.append("SKILL.md：%s 与代码不一致（应为 %s）" % (label, new_seg))

    want_sub(SKILL_MCP_RE, r"把全部 **%d 个 op** 包成 **%d 个 `sw_*` 工具**" % (ops_n, mcp_n),
             "MCP 包装计数")
    want_sub(SKILL_FALLBACK_RE, r"兜底：任意 op 名 + 参数，%d 个全覆盖" % ops_n, "sw_op 全覆盖计数")
    want_sub(SKILL_HEAD_RE, r"## op 速查（%d 个）" % ops_n, "op 速查标题", re.M)

    checks["skillText"] = text
    if sync:
        write_text(path, text)


def check_skill_coverage(contract, checks, problems):
    text = checks.get("skillText")
    if text is None:
        return
    missing_ops = [o["name"] for o in contract["ops"] if ("`%s`" % o["name"]) not in text]
    if missing_ops:
        problems.append("SKILL.md：op 速查缺 %d 个 op：%s" % (len(missing_ops), "、".join(missing_ops)))
    missing_mcp = [t for t in contract["mcpTools"] if ("`%s`" % t) not in text]
    if missing_mcp:
        problems.append("SKILL.md：MCP 工具表缺：%s" % "、".join(missing_mcp))


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser(description="sw-forge 单一契约校验/同步")
    ap.add_argument("--repo", default=None, help="sw-forge 根目录（默认本脚本上一级）")
    ap.add_argument("--sync", action="store_true", help="写 contract.json 并改对三份文档里的计数")
    ap.add_argument("--check", action="store_true", help="只校验（默认）")
    ap.add_argument("--json", action="store_true", help="输出机器可读结果")
    args = ap.parse_args()
    if args.sync and args.check:
        ap.error("--sync 与 --check 二选一")

    repo = os.path.abspath(args.repo or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    contract, issues = build_contract(repo)
    problems = []
    actions = []

    for k in ("dupOps", "dupTools", "danglingToolOps", "noOpTools", "multiOpTools"):
        if issues[k]:
            problems.append("%s：%s" % (k, "、".join(issues[k])))

    # 1) contract.json
    cpath = os.path.join(repo, CONTRACT_REL)
    old = None
    if os.path.isfile(cpath):
        try:
            old = json.loads(read_text(cpath))
        except Exception as e:  # noqa: BLE001
            old = None
            if not args.sync:
                problems.append("contract.json 解析失败：%s" % e)
    if old != contract:
        if args.sync:
            write_text(cpath, json.dumps(contract, ensure_ascii=False, indent=2) + "\n")
            actions.append("已写 contract.json（工具 %d / op %d / MCP %d / 只有 op %d）" % (
                contract["counts"]["tools"], contract["counts"]["ops"],
                contract["counts"]["mcpTools"], contract["counts"]["opOnly"]))
        else:
            if old is None:
                problems.append("contract.json 不存在或不完整（跑一次 python scripts/contract.py --sync）")
            else:
                problems.append("contract.json 与代码扫描结果不一致（跑 python scripts/contract.py --sync）")

    # 2) 三份文档
    check_or_sync_readme(repo, contract, args.sync, problems)
    check_or_sync_tools(repo, contract, args.sync, problems)
    checks = {}
    check_or_sync_skill(repo, contract, checks, args.sync, problems)
    check_skill_coverage(contract, checks, problems)

    if args.json:
        print(json.dumps({
            "ok": not problems,
            "mode": "sync" if args.sync else "check",
            "repo": repo,
            "counts": contract["counts"],
            "opOnly": contract["opOnly"],
            "mcpTools": contract["mcpTools"],
            "issues": issues,
            "problems": problems,
            "actions": actions,
        }, ensure_ascii=False, indent=2))
    else:
        c = contract["counts"]
        pk = " / ".join("%s %d" % (p, c["byPackage"][p]["tools"]) for p in PKGS)
        print("扫描：工具 %d（%s）· op %d · MCP 工具 %d · 只有 op %d（%s）" % (
            c["tools"], pk, c["ops"], c["mcpTools"], c["opOnly"], ", ".join(contract["opOnly"])))
        for a in actions:
            print("  [写] " + a)
        if problems:
            print("发现 %d 个问题：" % len(problems))
            for p in problems:
                print("  [!!] " + p)
            print("结果：不一致（%s）" % ("sync 后仍有需手补的项" if args.sync else "跑 --sync 可自动修计数/契约"))
        else:
            print("契约 contract.json / README.md / TOOLS.md / SKILL.md：一致")
            print("结果：OK")

    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())