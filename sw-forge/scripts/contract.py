#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sw-forge 单一契约：工具 / op / MCP 工具 的唯一同源账本。

用法（在 sw-forge 目录下，任意 Python 3.9+，纯标准库）：
    python scripts/contract.py            # 校验（只读）：contract.json 与代码一致、三份文档计数/名单一致
    python scripts/contract.py --sync     # 生成 contract.json，并把 PACKAGES / TOOLS / SKILL 里的计数改对
    python scripts/contract.py --json     # 输出机器可读结果（可与 --check / --sync 组合）
    python scripts/contract.py --repo DIR # 指向别的 sw-forge 根（测试用）
    python scripts/contract.py --boundary-adopt  # 把分层边界基线下调到当前值（只许收紧，不许放松）

数据来源（全部代码实读，不手写）：
    op      = packages/<包>/py/ops_*.py 里 @op 装饰的函数 + 模块级 OPS = {...} 字典
    JS 工具 = packages/<包>/lib/**/*.js 里 defineTool({ name: 'sw_...', ... }) 块
              （块内 call('op') 字面量 = 该工具调用的 op；目前每个工具恰好 1 个 op）
    MCP 工具= packages/core/py/forge_mcp.py 的 TOOLS 列表里的 sw_* 名称

新增一个 op 只改代码一处：写好 @op → 跑 `python scripts/contract.py --sync`。
若新 op 没注册 JS 工具，还需在 SKILL.md「op 速查」和 PACKAGES/TOOLS 的「只有 op」句里补名字
（--sync 不会替你编描述，缺了会直接报出来，退出码 1）。
"""
import argparse
import ast
import glob
import importlib.util
import json
import os
import re
import sys

PKGS = ["core", "feature", "surface", "mesh", "param", "drawing", "sheetmetal", "analysis"]
SCHEMA = "sw-forge-contract/1"
CONTRACT_REL = "contract.json"
PACKAGES_REL = os.path.join("docs", "PACKAGES.md")
TOOLS_REL = "TOOLS.md"
SKILL_REL = os.path.join("docs", "skills", "sw-forge", "SKILL.md")
MCP_PY_REL = os.path.join("packages", "core", "py", "forge_mcp.py")
SUPPORT_REL = os.path.join("packages", "core", "py", "support_levels.py")
DOMAINS_REL = os.path.join("packages", "core", "py", "capability_domains.py")
SUPPORT_LEVELS = ("stable", "beta", "experimental", "planned", "deprecated")
SUPPORT_START = "<!-- support-levels:start -->"
SUPPORT_END = "<!-- support-levels:end -->"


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


# ---------------------------------------------------------------- 支持等级（S2）

def load_support_module(repo, problems):
    """加载并校验 packages/core/py/support_levels.py（纯标准库、无副作用）。"""
    path = os.path.join(repo, SUPPORT_REL)
    if not os.path.isfile(path):
        problems.append("support_levels.py 不存在（%s）" % SUPPORT_REL)
        return None
    try:
        spec = importlib.util.spec_from_file_location("swforge_support_levels_contract", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001
        problems.append("support_levels.py 加载/表内校验失败：%s" % exc)
        return None
    table = getattr(module, "SUPPORT", None)
    if not isinstance(table, dict) or not table:
        problems.append("support_levels.py：SUPPORT 必须是非空 dict")
        return None
    return module


def validate_support_entries(table, registered, problems):
    """校验支持等级表：结构与登记集合精确一一对应（每个 tool/op 恰好一条）。"""
    table = table if isinstance(table, dict) else {}
    keys = set(table)
    registered = set(registered)
    missing = sorted(registered - keys)
    extra = sorted(keys - registered)
    if missing:
        problems.append("support_levels.py：缺登记 %d 项：%s" % (
            len(missing), "、".join(missing[:20]) + ("…" if len(missing) > 20 else "")))
    if extra:
        problems.append("support_levels.py：多出未注册 %d 项：%s" % (
            len(extra), "、".join(extra[:20]) + ("…" if len(extra) > 20 else "")))
    for name in sorted(keys):
        entry = table.get(name)
        if not isinstance(name, str) or not name:
            problems.append("support_levels.py：非法键 %r" % (name,))
            continue
        if not isinstance(entry, dict):
            problems.append("support_levels.py：%s 的值必须是对象" % name)
            continue
        lv = entry.get("level")
        if lv not in SUPPORT_LEVELS:
            problems.append("support_levels.py：%s level=%r 不在 %s" % (
                name, lv, "/".join(SUPPORT_LEVELS)))
            continue
        if lv != "stable" and not str(entry.get("reason") or "").strip():
            problems.append("support_levels.py：%s（%s）缺 reason" % (name, lv))
        if lv == "deprecated":
            if not str(entry.get("since") or "").strip():
                problems.append("support_levels.py：%s deprecated 缺 since" % name)
            repl = str(entry.get("replacement") or "").strip()
            if not repl:
                problems.append("support_levels.py：%s deprecated 缺 replacement" % name)
            elif repl == name or repl not in registered:
                problems.append("support_levels.py：%s replacement=%s 未指向现存 tool/op" % (name, repl))


def attach_support(contract, table):
    """把支持等级写进 contract（每条 tool/op 的 support 字段 + 顶层摘要）。"""
    counts = {
        "tools": {lv: 0 for lv in SUPPORT_LEVELS},
        "ops": {lv: 0 for lv in SUPPORT_LEVELS},
        "total": {lv: 0 for lv in SUPPORT_LEVELS},
    }
    non_stable = {}
    for section, key in (("tools", "tools"), ("ops", "ops")):
        for item in contract.get(section) or []:
            entry = table.get(item.get("name")) or {"level": "stable"}
            slot = dict(entry)
            item["support"] = slot
            lv = slot.get("level")
            if lv in counts[key]:
                counts[key][lv] += 1
                counts["total"][lv] += 1
            if lv != "stable":
                non_stable[item["name"]] = slot
    contract["support"] = {
        "source": SUPPORT_REL.replace("\\", "/"),
        "levels": list(SUPPORT_LEVELS),
        "counts": counts,
        "nonStable": {k: non_stable[k] for k in sorted(non_stable)},
    }
    return contract


def support_summary_block(contract):
    sup = contract.get("support") or {}
    counts = sup.get("counts") or {}
    t = counts.get("tools") or {}
    o = counts.get("ops") or {}
    total = counts.get("total") or {}

    def fmt(d):
        return " / ".join("%s %d" % (lv, d.get(lv, 0)) for lv in SUPPORT_LEVELS if d.get(lv, 0) or lv in ("stable", "beta", "experimental", "deprecated"))

    lines = [
        SUPPORT_START,
        "> **支持等级（自动生成，源 `packages/core/py/support_levels.py`）**："
        "工具 %s · op %s · 合计 %s；非 stable 项调用成功回包追加 `warning`（不改变 `ok`/`data` 主结构）。" % (
            fmt(t), fmt(o), fmt(total)),
    ]
    non = sup.get("nonStable") or {}
    if non:
        lines.append("> 非 stable：%s。" % "、".join("`%s`(%s)" % (k, v.get("level")) for k, v in non.items()))
    lines.append(SUPPORT_END)
    return "\n".join(lines)


# ---------------------------------------------------------------- 能力域 → 后端（S3）

def load_domains_module(repo, problems):
    """加载 packages/core/py/capability_domains.py（纯标准库、无副作用）。"""
    path = os.path.join(repo, DOMAINS_REL)
    if not os.path.isfile(path):
        problems.append("capability_domains.py 不存在（%s）" % DOMAINS_REL)
        return None
    try:
        spec = importlib.util.spec_from_file_location("swforge_capability_domains_contract", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001
        problems.append("capability_domains.py 加载失败：%s" % exc)
        return None
    domains = getattr(module, "DOMAINS", None)
    if not isinstance(domains, dict) or not domains:
        problems.append("capability_domains.py：DOMAINS 必须是非空 dict")
        return None
    return module


def attach_domains(contract, module, problems):
    """把「能力域 → 后端」写进 contract，并强制每个 op 恰好归一个域。

    后端不是手写的：域的 ops 拿去反查 `ops_*.py` 的实际位置，得出所属包与文件。
    """
    domains = module.DOMAINS
    order = list(getattr(module, "DOMAIN_ORDER", ()) or ()) or list(domains)
    stray = [n for n in order if n not in domains]
    if stray:
        problems.append("capability_domains.py：DOMAIN_ORDER 里有未定义的能力域：%s" % "、".join(stray))
    ops = {o["name"]: o for o in contract.get("ops") or []}
    owner = {}
    rows = []
    for name in order:
        spec = domains.get(name)
        if spec is None:
            continue
        if not isinstance(spec, dict):
            problems.append("capability_domains.py：%s 的值必须是对象" % name)
            continue
        names = spec.get("ops")
        if not isinstance(names, list) or not names:
            problems.append("capability_domains.py：%s 的 ops 必须是非空数组" % name)
            continue
        unknown = [n for n in names if n not in ops]
        if unknown:
            problems.append("capability_domains.py：%s 点了不存在的 op：%s" % (name, "、".join(unknown)))
        dup = [n for n in names if n in owner]
        if dup:
            problems.append("capability_domains.py：op 重复归属：%s" % "、".join(
                "%s（%s 与 %s）" % (n, owner[n], name) for n in dup))
        for n in names:
            if n in ops:
                owner.setdefault(n, name)
        kept = [n for n in names if n in ops]
        rows.append({
            "name": name,
            "desc": str(spec.get("desc") or "").strip(),
            "opCount": len(kept),
            "packages": sorted({ops[n]["package"] for n in kept}),
            "files": sorted({ops[n]["file"] for n in kept}),
            "ops": kept,
        })
    uncovered = sorted(set(ops) - set(owner))
    if uncovered:
        problems.append("能力域未覆盖 %d 个 op：%s" % (
            len(uncovered), "、".join(uncovered[:20]) + ("…" if len(uncovered) > 20 else "")))
    contract["domains"] = {
        "source": DOMAINS_REL.replace("\\", "/"),
        "counts": {"domains": len(rows), "opsCovered": len(owner), "opsTotal": len(ops)},
        "items": rows,
    }


def check_or_sync_support_block(repo, rel, contract, sync, problems):
    path = os.path.join(repo, rel)
    if not os.path.isfile(path):
        return
    text = read_text(path)
    block = support_summary_block(contract)
    label = rel.replace("\\", "/")
    starts = [m.start() for m in re.finditer(re.escape(SUPPORT_START), text)]
    ends = [m.start() for m in re.finditer(re.escape(SUPPORT_END), text)]
    if len(starts) == 1 and len(ends) == 1 and starts[0] < ends[0]:
        end_pos = ends[0] + len(SUPPORT_END)
        new = text[:starts[0]] + block + text[end_pos:]
        if new != text:
            if sync:
                write_text(path, new)
            else:
                problems.append("%s：支持等级摘要与 support_levels.py 不一致（跑 --sync）" % label)
        return
    if starts or ends:
        problems.append("%s：支持等级摘要标记不成对/重复（start=%d end=%d）" % (label, len(starts), len(ends)))
        return
    if not sync:
        problems.append("%s：缺支持等级摘要标记（%s ... %s）" % (label, SUPPORT_START, SUPPORT_END))
        return
    # 首次插入：放在第一个二级标题之前（TOOLS 可能紧贴文首口径行）。
    m = re.search(r"^## ", text, flags=re.M)
    pos = m.start() if m else len(text)
    prefix = text[:pos].rstrip("\n")
    suffix = text[pos:]
    new = prefix + "\n\n" + block + ("\n\n" + suffix if suffix else "\n")
    write_text(path, new)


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


# ---------------------------------------------------------------- PACKAGES（docs/PACKAGES.md）

PKG_TABLE_RE = re.compile(
    r"^(\|\s*sw-forge(?P<suffix>-[a-z]+)?\s*\|.*\|\s*)(?P<n>\d+)(\s*\|\s*)$", re.M)
PKG_TOTAL_RE = r"共 \*\*(\d+) 个注册工具 / 桥 (\d+) 个 op\*\*"
PKG_OPONLY_RE = r"(\d+) 个 op 只有 op、没注册 JS 工具：([^\n]*)"


def check_or_sync_packages(repo, contract, sync, problems):
    path = os.path.join(repo, PACKAGES_REL)
    if not os.path.isfile(path):
        problems.append("docs/PACKAGES.md 不存在")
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

    new = PKG_TABLE_RE.sub(repl_table, text)
    if new != text:
        if sync:
            text = new
        else:
            problems.append("docs/PACKAGES.md：工具表每包数量与代码不一致")

    new, changed = sub_once(text, PKG_TOTAL_RE, r"共 **%d 个注册工具 / 桥 %d 个 op**" % (tools_n, ops_n),
                            "docs/PACKAGES.md 总计数", problems)
    if changed:
        if sync:
            text = new
        else:
            problems.append("docs/PACKAGES.md：总计数与代码不一致（应为 %d 工具 / %d op）" % (tools_n, ops_n))

    ms = list(re.finditer(PKG_OPONLY_RE, text))
    if len(ms) != 1:
        problems.append("docs/PACKAGES.md：『N 个 op 只有 op』句命中 %d 处（应 1 处）" % len(ms))
    else:
        m = ms[0]
        n_old = m.group(1)
        names_part = m.group(2)
        missing = [n for n in op_only if ("`%s`" % n) not in names_part]
        if missing:
            if sync:
                docmap = {o["name"]: (o.get("doc") or "新增 op").rstrip("。；") for o in contract["ops"]}
                marker = "。只装 core"
                pos = names_part.find(marker)
                if pos < 0:
                    problems.append("docs/PACKAGES.md：『只有 op』句找不到『。只装 core』插入点，缺名字 %s"
                                    % "、".join(missing))
                else:
                    add = " + ".join("`%s`（%s，走 `sw_op`）" % (n, docmap.get(n) or "新增 op")
                                     for n in missing)
                    new_names = names_part[:pos] + " + " + add + names_part[pos:]
                    new_seg = "%d 个 op 只有 op、没注册 JS 工具：%s" % (len(op_only), new_names)
                    text = text[:m.start()] + new_seg + text[m.end():]
            else:
                problems.append("docs/PACKAGES.md：『只有 op』句缺名字 %s（请补说明）" % "、".join(missing))
        if n_old != str(len(op_only)) and not (sync and missing):
            if sync:
                text = text[:m.start(1)] + str(len(op_only)) + text[m.end(1):]
            else:
                problems.append("docs/PACKAGES.md：『只有 op』数量 %s ≠ %d" % (n_old, len(op_only)))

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
        names_part = m.group(4)
        missing = [n for n in op_only if ("`%s`" % n) not in names_part]
        if missing:
            if sync:
                add = " + ".join("`%s`" % n for n in missing)
                names_part = (names_part.rstrip() + " + " + add) if names_part.strip() else add
            else:
                problems.append("TOOLS.md：文首『只有 op』缺名字 %s（请补说明）" % "、".join(missing))
        want = "**%d 个注册工具**（%s）· 桥 **%d 个 op**（%d 个只有 op：%s）" % (
            tools_n, pkgs_str, ops_n, len(op_only), names_part)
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

    # 新增 op 自动补进对应能力包速查行（只追加名字并更新行首计数，不编描述）。
    for pkg in PKGS:
        expected = [o["name"] for o in contract["ops"] if o["package"] == pkg]
        pattern = re.compile(r"^- \*\*%s（(\d+)）\*\*：([^\n]*)$" % re.escape(pkg), re.M)
        ms = list(pattern.finditer(text))
        if len(ms) != 1:
            problems.append("SKILL.md：%s 速查行命中 %d 处（应 1 处）" % (pkg, len(ms)))
            continue
        m = ms[0]
        old_n = m.group(1)
        body = m.group(2)
        missing = [n for n in expected if ("`%s`" % n) not in body]
        if missing:
            if sync:
                body = body.rstrip() + " " + " ".join("`%s`" % n for n in missing)
            else:
                problems.append("SKILL.md：%s 速查行缺 %d 个 op：%s"
                                % (pkg, len(missing), "、".join(missing)))
        if old_n != str(len(expected)):
            if sync:
                new_line = "- **%s（%d）**：%s" % (pkg, len(expected), body)
                text = text[:m.start()] + new_line + text[m.end():]
            elif not missing:
                problems.append("SKILL.md：%s 速查行计数 %s ≠ %d" % (pkg, old_n, len(expected)))
        elif sync and missing:
            new_line = "- **%s（%d）**：%s" % (pkg, len(expected), body)
            text = text[:m.start()] + new_line + text[m.end():]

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

def check_skill_install(repo):
    """装机副本（豆包技能目录）与仓库 docs/skills/sw-forge 的一致性；只告警，不进 problems。"""
    import hashlib

    def _sha(p):
        with open(p, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()

    def _rels(root):
        out = []
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if name == "NOTES-internals.md":
                    continue
                out.append(os.path.relpath(os.path.join(dirpath, name), root))
        return sorted(out)

    src_dir = os.path.join(repo, os.path.dirname(SKILL_REL))
    target = (os.environ.get("SW_FORGE_SKILL_DIR", "").strip()
              or os.path.join(os.path.expanduser("~"), "Doubao", "skills", "sw-forge"))
    if not os.path.isdir(src_dir):
        return {"target": target, "status": "norepo", "stale": [], "extra": []}
    if not os.path.isdir(target):
        return {"target": target, "status": "missing", "stale": [], "extra": []}
    src_files = _rels(src_dir)
    stale = []
    for rel in src_files:
        tp = os.path.join(target, rel)
        if not os.path.isfile(tp):
            stale.append(rel)
        elif _sha(os.path.join(src_dir, rel)) != _sha(tp):
            stale.append(rel)
    have = set(src_files)
    extra = [rel for rel in _rels(target) if rel not in have]
    status = "stale" if (stale or extra) else "consistent"
    return {"target": target, "status": status, "stale": stale, "extra": extra}


# ---------------------------------------------------------------- 分层边界（棘轮门）
#
# 口径（2026-12-30 实测，见 docs/优化清单-规划明细与规范.md §10）：
#   L1 = sw_*、L2 = ops_*、GW = forge_*/forge_server、SH = packages 内其余模块、T = scripts/*
# 五类穿透只许降不许升；基线存 scripts/data/layer_boundary_baseline.json。

COM_MODULES = {"win32com", "pythoncom", "comtypes", "pywintypes"}
BUSINESS_SH = {"drawing_dim_text", "drawing_layout_fit", "sketch_gate",
               "drawing_params", "drawing_dim_layout", "build_spec"}
# L1 里混着的域实现文件：是图纸/特征语义实现，不是 COM 封装。单独计数、只许减少，
# 不许新增（新增业务文件必须落 L2）。清单本身也是棘轮，见 §10.7。
L1_DOMAIN_FILES = {"sw_drawing", "sw_drawing_anno", "sw_feature"}
BOUNDARY_REL = os.path.join("scripts", "data", "layer_boundary_baseline.json")
BOUNDARY_CATS = ("l2ToCom", "shToCom", "l1ToBusinessSh", "l1DomainBusinessSh",
                 "l2SameLayer", "gwCrossLayer")
BOUNDARY_LABELS = {
    "l2ToCom": "L2→COM",
    "shToCom": "SH→COM",
    "l1ToBusinessSh": "L1底座→业务SH",
    "l1DomainBusinessSh": "L1域实现→业务SH",
    "l2SameLayer": "L2同层",
    "gwCrossLayer": "GW越层",
}


def scan_layers(repo):
    """按文件名前缀归层：返回 (全部 py 文件, {stem: layer})。"""
    files = []
    for base in ("packages", "scripts"):
        for dirpath, dirs, names in os.walk(os.path.join(repo, base)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in sorted(names):
                if name.endswith(".py"):
                    files.append(os.path.join(dirpath, name))
    layers = {}
    scripts_root = os.path.join(repo, "scripts") + os.sep
    for path in files:
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem.startswith("sw_"):
            lay = "L1"
        elif stem.startswith("ops_"):
            lay = "L2"
        elif stem.startswith("forge_") or stem == "forge_server":
            lay = "GW"
        elif path.startswith(scripts_root):
            lay = "T"
        else:
            lay = "SH"
        layers.setdefault(stem, lay)
    return files, layers


def _import_sites(path):
    """返回 [(行号, 顶层模块名)]；语法/编码问题按"无 import"处理。"""
    try:
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=path)
    except (SyntaxError, UnicodeDecodeError):
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append((node.lineno, alias.name.split(".")[0]))
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            out.append((node.lineno, node.module.split(".")[0]))
    return out


def scan_boundaries(repo, whitelist=()):
    """扫 import，统计边界穿透的处数与逐点明细（相对路径:行号）。

    whitelist 里的点（`site` + 可选 `mod` + `cat`）从计数里摘掉——它们是**登记过的例外**，
    不是靠调高基线放行的。摘不掉的白名单条目会被判为失效，避免名单长毛。
    """
    files, layers = scan_layers(repo)
    detail = {cat: [] for cat in BOUNDARY_CATS}
    for path in files:
        stem = os.path.splitext(os.path.basename(path))[0]
        src = layers.get(stem, "SH")
        if src not in ("L1", "L2", "GW", "SH"):
            continue
        rel = os.path.relpath(path, repo).replace("\\", "/")
        for lineno, mod in _import_sites(path):
            tgt = layers.get(mod)
            if src == "L2" and mod in COM_MODULES:
                cat = "l2ToCom"
            elif src == "SH" and mod in COM_MODULES:
                cat = "shToCom"
            elif src == "L1" and mod in BUSINESS_SH:
                cat = ("l1DomainBusinessSh" if stem in L1_DOMAIN_FILES
                       else "l1ToBusinessSh")
            elif src == "L2" and tgt == "L2":
                cat = "l2SameLayer"
            elif src == "GW" and tgt in ("L1", "L2"):
                cat = "gwCrossLayer"
            else:
                continue
            detail[cat].append("%s:%d %s" % (rel, lineno, mod))

    keys = {}
    for item in whitelist or ():
        if not isinstance(item, dict):
            continue
        cat = item.get("cat")
        site = str(item.get("site") or "").strip()
        mod = str(item.get("mod") or "").strip()
        if cat in BOUNDARY_CATS and site:
            keys["%s %s" % (site, mod) if mod else site] = item
    used = set()
    if keys:
        for cat in BOUNDARY_CATS:
            kept = []
            for entry in detail[cat]:
                if entry in keys:
                    used.add(entry)
                else:
                    kept.append(entry)
            detail[cat] = kept
    return {
        "counts": {cat: len(detail[cat]) for cat in BOUNDARY_CATS},
        "detail": detail,
        "whitelistUsed": sorted(used),
        "staleWhitelist": sorted(set(keys) - used),
    }


def load_boundary_base(repo):
    """读基线整份：counts + whitelist（白名单是登记过的例外，只许减少）。"""
    path = os.path.join(repo, BOUNDARY_REL)
    if not os.path.isfile(path):
        return None
    try:
        data = json.loads(read_text(path))
    except ValueError:
        return None
    counts = data.get("counts") or {}
    try:
        counts = {cat: int(counts[cat]) for cat in BOUNDARY_CATS}
    except (KeyError, TypeError, ValueError):
        return None
    wl = data.get("whitelist") or []
    return {"counts": counts, "whitelist": [w for w in wl if isinstance(w, dict)]}


def load_boundary(repo):
    base = load_boundary_base(repo)
    return None if base is None else base["counts"]


def write_boundary(repo, counts, whitelist=None):
    path = os.path.join(repo, BOUNDARY_REL)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {
        "schema": "sw-forge-layer-boundary/1",
        "note": "分层边界棘轮基线：只许降不许升；下调时跑 python scripts/contract.py "
                "--boundary-adopt（只许收紧）。whitelist 是登记过的例外，条目失效会报错。",
        "measured": "2026-12-30",
        "counts": {cat: counts[cat] for cat in BOUNDARY_CATS},
    }
    if whitelist:
        data["whitelist"] = whitelist
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def check_boundary(repo, problems, adopt=False):
    """基线缺失→建/报错；adopt 只许下调；校验模式超基线即 problem（白名单先摘）。"""
    base = load_boundary_base(repo)
    whitelist = base["whitelist"] if base else []
    cur = scan_boundaries(repo, whitelist)
    for stale in cur["staleWhitelist"]:
        problems.append("边界白名单失效（该处 import 已不存在，删掉这条再跑）：%s" % stale)
    if base is None:
        if adopt:
            write_boundary(repo, cur["counts"], whitelist)
            return cur, "建立基线"
        problems.append("分层边界基线缺失：跑 python scripts/contract.py --boundary-adopt 建立一次基线")
        return cur, None
    if adopt:
        raised = [cat for cat in BOUNDARY_CATS if cur["counts"][cat] > base["counts"][cat]]
        if raised:
            problems.append("拒绝上调边界基线（%s 当前值大于基线）：边界只能收紧不能放松"
                            % "、".join(BOUNDARY_LABELS[c] for c in raised))
            return cur, "拒绝上调"
        write_boundary(repo, cur["counts"], whitelist)
        return cur, "基线已下调"
    over = [cat for cat in BOUNDARY_CATS if cur["counts"][cat] > base["counts"][cat]]
    for cat in over:
        problems.append("分层边界退化 %s：%d > 基线 %d（明细见 --json 的 boundary 段）"
                        % (BOUNDARY_LABELS[cat], cur["counts"][cat], base["counts"][cat]))
    return cur, ("超出基线" if over else "一致")


def main():
    ap = argparse.ArgumentParser(description="sw-forge 单一契约校验/同步")
    ap.add_argument("--repo", default=None, help="sw-forge 根目录（默认本脚本上一级）")
    ap.add_argument("--sync", action="store_true", help="写 contract.json 并改对三份文档里的计数")
    ap.add_argument("--check", action="store_true", help="只校验（默认）")
    ap.add_argument("--json", action="store_true", help="输出机器可读结果")
    ap.add_argument("--boundary-adopt", action="store_true",
                    help="把分层边界基线下调到当前值（只许收紧，不许放松）")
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

    # 0) 支持等级单表（S2）：覆盖全部已注册 tool/op，结构/覆盖/替代项都在这里强制校验。
    support_mod = load_support_module(repo, problems)
    support_ok = support_mod is not None
    if support_ok:
        table = support_mod.SUPPORT
        registered = {t["name"] for t in contract["tools"]} | {o["name"] for o in contract["ops"]}
        before = len(problems)
        validate_support_entries(table, registered, problems)
        if len(problems) != before:
            support_ok = False
        else:
            attach_support(contract, table)

    # 0.5) 能力域单表（S3）：每个 op 恰好归一个域，后端由 op 反查，漏归/重归当场红。
    domains_mod = load_domains_module(repo, problems)
    domains_ok = domains_mod is not None
    if domains_ok:
        before = len(problems)
        attach_domains(contract, domains_mod, problems)
        if len(problems) != before:
            domains_ok = False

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
        if args.sync and support_ok and domains_ok:
            write_text(cpath, json.dumps(contract, ensure_ascii=False, indent=2) + "\n")
            actions.append("已写 contract.json（工具 %d / op %d / MCP %d / 只有 op %d）" % (
                contract["counts"]["tools"], contract["counts"]["ops"],
                contract["counts"]["mcpTools"], contract["counts"]["opOnly"]))
        elif not args.sync:
            if old is None:
                problems.append("contract.json 不存在或不完整（跑一次 python scripts/contract.py --sync）")
            else:
                problems.append("contract.json 与代码扫描结果不一致（跑 python scripts/contract.py --sync）")

    # 2) 三份文档
    check_or_sync_packages(repo, contract, args.sync, problems)
    check_or_sync_tools(repo, contract, args.sync, problems)
    checks = {}
    check_or_sync_skill(repo, contract, checks, args.sync, problems)
    check_skill_coverage(contract, checks, problems)
    if support_ok:
        for rel in (PACKAGES_REL, TOOLS_REL, SKILL_REL):
            check_or_sync_support_block(repo, rel, contract, args.sync, problems)

    skill_install = check_skill_install(repo)
    boundary, boundary_state = check_boundary(repo, problems, adopt=args.boundary_adopt)

    if args.json:
        print(json.dumps({
            "ok": not problems,
            "mode": "boundary-adopt" if args.boundary_adopt else ("sync" if args.sync else "check"),
            "repo": repo,
            "counts": contract["counts"],
            "support": contract.get("support"),
            "opOnly": contract["opOnly"],
            "mcpTools": contract["mcpTools"],
            "issues": issues,
            "skillInstall": skill_install,
            "boundary": dict(boundary, baseline=boundary_state),
            "problems": problems,
            "actions": actions,
        }, ensure_ascii=False, indent=2))
    else:
        c = contract["counts"]
        pk = " / ".join("%s %d" % (p, c["byPackage"][p]["tools"]) for p in PKGS)
        print("扫描：工具 %d（%s）· op %d · MCP 工具 %d · 只有 op %d（%s）" % (
            c["tools"], pk, c["ops"], c["mcpTools"], c["opOnly"], ", ".join(contract["opOnly"])))
        sup = contract.get("support")
        if sup:
            t = sup["counts"]["tools"]
            o = sup["counts"]["ops"]
            print("支持等级：工具 %s · op %s · 非 stable %d 项" % (
                " / ".join("%s %d" % (lv, t.get(lv, 0)) for lv in SUPPORT_LEVELS if t.get(lv, 0)),
                " / ".join("%s %d" % (lv, o.get(lv, 0)) for lv in SUPPORT_LEVELS if o.get(lv, 0)),
                len(sup.get("nonStable") or {})))
        dom = contract.get("domains")
        if dom:
            dc = dom["counts"]
            print("能力域：%d 个 · op 覆盖 %d/%d" % (dc["domains"], dc["opsCovered"], dc["opsTotal"]))
        bc = boundary["counts"]
        print("分层边界：%s（%s）" % (
            " · ".join("%s %d" % (BOUNDARY_LABELS[cat], bc[cat]) for cat in BOUNDARY_CATS),
            boundary_state or "未建基线"))
        for a in actions:
            print("  [写] " + a)
        if problems:
            print("发现 %d 个问题：" % len(problems))
            for p in problems:
                print("  [!!] " + p)
            print("结果：不一致（%s）" % ("sync 后仍有需手补的项" if args.sync else "跑 --sync 可自动修计数/契约"))
        else:
            si = skill_install
            if si["status"] == "consistent":
                print("装机副本：一致（%s）" % si["target"])
            elif si["status"] == "missing":
                print("装机副本：未安装（%s）" % si["target"])
            elif si["status"] == "stale":
                print("装机副本：落后（%s）· [warn] SKILL_STALE" % si["target"])
                for rel in si["stale"]:
                    print("    需同步 " + rel.replace(os.sep, "/"))
                for rel in si["extra"]:
                    print("    多余 " + rel.replace(os.sep, "/"))
                print("    修法：pwsh -NoProfile -File scripts/install-skill.ps1")
            print("契约 contract.json / docs/PACKAGES.md / TOOLS.md / SKILL.md：一致")
            print("结果：OK")

    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())