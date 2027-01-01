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
        if lv == "beta":
            problems.append("support_levels.py：%s 手工登记 beta 已废弃；Beta 只由扫描工具按累计成功使用不足 10 次生成，请改 stable 或 experimental" % name)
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
BOUNDARY_CATS = ("l2ToCom", "shToCom", "shToL2", "l1ToBusinessSh", "l1DomainBusinessSh",
                 "l2SameLayer", "gwCrossLayer", "gwToSh")
BOUNDARY_LABELS = {
    "l2ToCom": "L2→COM",
    "shToCom": "SH→COM",
    "shToL2": "SH→L2",
    "l1ToBusinessSh": "L1底座→业务SH",
    "l1DomainBusinessSh": "L1域实现→业务SH",
    "l2SameLayer": "L2同层",
    "gwCrossLayer": "GW越层",
    "gwToSh": "GW→SH",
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
        if path.startswith(scripts_root) and stem not in ("forge_fakes", "forge_fakes_pytest"):
            lay = "T"
        elif stem.startswith("sw_"):
            lay = "L1"
        elif stem.startswith("ops_"):
            lay = "L2"
        elif stem.startswith("forge_") or stem == "forge_server":
            lay = "GW"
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


def _detail_key(entry):
    """把明细串 `rel:行号 模块` 拆成 (rel, 模块)。"""
    head, _, mod = entry.partition(" ")
    return head.rsplit(":", 1)[0], mod.strip()


def _site_path(site):
    """白名单的 site 允许带 `:行号`，但匹配只认路径——行号天天漂，登记不许跟着漂。"""
    site = str(site or "").strip()
    if ":" in site:
        return site.rsplit(":", 1)[0]
    return site


def scan_boundaries(repo, whitelist=()):
    """扫 import，统计边界穿透的处数与逐点明细（相对路径:行号）。

    whitelist 里的点从计数里摘掉——它们是**登记过的例外**，不是靠调高基线放行的。
    匹配口径是 `类别 + 文件 + 模块`，**不看行号**：站点行号只是给人看的位置提示。
    早先按 `路径:行号 模块` 整串匹配，别处插几行就整批判"白名单失效"（今天已经踩过两次），
    这种漂移会把真实违规淹掉。摘不掉的条目照样判失效，名单不会长毛。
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
            elif src == "SH" and tgt == "L2":
                cat = "shToL2"
            elif src == "L2" and tgt == "L2":
                cat = "l2SameLayer"
            elif src == "GW" and tgt in ("L1", "L2"):
                cat = "gwCrossLayer"
            elif src == "GW" and tgt == "SH":
                cat = "gwToSh"
            else:
                continue
            detail[cat].append("%s:%d %s" % (rel, lineno, mod))

    index = {}
    for item in whitelist or ():
        if not isinstance(item, dict):
            continue
        cat = item.get("cat")
        path = _site_path(item.get("site"))
        mod = str(item.get("mod") or "").strip()
        if cat in BOUNDARY_CATS and path:
            index[(cat, path, mod)] = item   # mod 为空 = 该文件上任意模块
    matched = set()
    used = set()
    if index:
        for cat in BOUNDARY_CATS:
            kept = []
            for entry in detail[cat]:
                path, mod = _detail_key(entry)
                hit = None
                if (cat, path, mod) in index:
                    hit = (cat, path, mod)
                elif (cat, path, "") in index:
                    hit = (cat, path, "")
                if hit is None:
                    kept.append(entry)
                    continue
                matched.add(hit)
                used.add(entry)
            detail[cat] = kept
    stale = sorted(
        ("%s %s（%s）" % (path, mod, BOUNDARY_LABELS[cat]) if mod else "%s（%s）" % (path, BOUNDARY_LABELS[cat]))
        for (cat, path, mod) in index if (cat, path, mod) not in matched)
    return {
        "counts": {cat: len(detail[cat]) for cat in BOUNDARY_CATS},
        "detail": detail,
        "whitelistUsed": sorted(used),
        "staleWhitelist": stale,
    }


def _boundary_path(repo):
    return os.path.join(repo, BOUNDARY_REL)


def _raw_whitelist(repo):
    """不论 counts 是否合法都先把白名单捞出来：adopt 写盘时绝不能把登记过的例外抹掉。

    返回 None 表示"文件在、但读不出来"——这跟"确实没有白名单"是两件事：
    把解析失败当空名单写盘，会一次性洗掉所有登记例外（今天真踩到一次）。
    """
    path = _boundary_path(repo)
    if not os.path.isfile(path):
        return []
    try:
        data = json.loads(read_text(path))
    except ValueError:
        return None
    wl = data.get("whitelist") or []
    return [w for w in wl if isinstance(w, dict)]


def load_boundary_base(repo):
    """读基线整份：counts + whitelist（白名单是登记过的例外，只许减少）。

    新增边界类别时旧基线缺该键：缺的按 0 记，并把缺的类别报进 `missingCats`
    （只许 adopt 补齐，不当退化、也不丢白名单）。
    """
    path = _boundary_path(repo)
    if not os.path.isfile(path):
        return None
    try:
        data = json.loads(read_text(path))
    except ValueError:
        return None
    raw = data.get("counts")
    if not isinstance(raw, dict):
        return None
    counts = {}
    missing = []
    for cat in BOUNDARY_CATS:
        if cat not in raw:
            missing.append(cat)
            counts[cat] = 0
            continue
        try:
            counts[cat] = int(raw[cat])
        except (TypeError, ValueError):
            return None
    wl = data.get("whitelist") or []
    return {"counts": counts, "whitelist": [w for w in wl if isinstance(w, dict)],
            "missingCats": missing}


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
    raw_wl = _raw_whitelist(repo)
    if raw_wl is None:
        problems.append("分层边界基线解析失败：白名单读不出来，拒绝写盘"
                        "（先修好 JSON 或从 git 恢复，别让 adopt 把登记例外洗成空名单）")
        return scan_boundaries(repo, ()), None
    whitelist = base["whitelist"] if base else raw_wl
    cur = scan_boundaries(repo, whitelist)
    for stale in cur["staleWhitelist"]:
        problems.append("边界白名单失效（该处 import 已不存在，删掉这条再跑）：%s" % stale)
    if base is None:
        if adopt:
            write_boundary(repo, cur["counts"], whitelist)
            return cur, "建立基线"
        problems.append("分层边界基线缺失：跑 python scripts/contract.py --boundary-adopt 建立一次基线")
        return cur, None
    missing = base["missingCats"]
    if missing:
        labels = "、".join(BOUNDARY_LABELS[c] for c in missing)
        if adopt:
            write_boundary(repo, cur["counts"], whitelist)
            return cur, "基线扩类（%s）" % labels
        problems.append("边界基线缺类别 %s：新增方向还没登记，跑 --boundary-adopt 补齐一次" % labels)
    if adopt:
        raised = [cat for cat in BOUNDARY_CATS
                  if cat not in missing and cur["counts"][cat] > base["counts"][cat]]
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
    zero = [cat for cat in BOUNDARY_ZERO_CATS if cur["counts"][cat] > 0]
    for cat in zero:
        problems.append("分层边界必须为 0（%s 当前 %d）：这 %d 类已经归零，"
                        "门已从\"不得上升\"改成硬失败"
                        % (BOUNDARY_LABELS[cat], cur["counts"][cat], len(BOUNDARY_ZERO_CATS)))
    if adopt and zero:
        problems.append("拒绝更新边界基线：%s 尚未归零，adopt 不能把它们写进基线"
                        % "、".join(BOUNDARY_LABELS[c] for c in zero))
        return cur, "拒绝上调"
    return cur, ("超出基线" if over else ("一致" if not zero else "必须为 0 未满足"))


# ---------------------------------------------------------------- 契约第三段：op 语义 + 领域不变量
OP_SEMANTICS_REL = os.path.join("packages", "core", "py", "op_semantics.py")
OP_SEMANTICS_BASE_REL = os.path.join("scripts", "data", "op_semantics_baseline.json")
INVARIANTS_REL = os.path.join("packages", "core", "py", "domain_invariants.py")

# 这七类已经归零，门从"不得上升"改成"必须为 0"；只剩 GW→SH（基线 14）是网关复用共享
# 工具的既成事实，仍走棘轮，只许降不许升。
BOUNDARY_ZERO_CATS = ("l2ToCom", "shToCom", "shToL2", "l1ToBusinessSh",
                      "l1DomainBusinessSh", "l2SameLayer", "gwCrossLayer")


def load_module(repo, rel, attr, tag, problems):
    """按键导入 packages 下的单表模块（纯标准库、无副作用）。"""
    path = os.path.join(repo, rel)
    if not os.path.isfile(path):
        problems.append("%s 不存在（%s）" % (os.path.basename(rel), rel))
        return None
    try:
        spec = importlib.util.spec_from_file_location("swforge_%s_contract" % tag, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001
        problems.append("%s 加载失败：%s" % (os.path.basename(rel), exc))
        return None
    table = getattr(module, attr, None)
    if not isinstance(table, dict) and attr != "INVARIANTS":
        problems.append("%s：%s 必须是非空 dict" % (os.path.basename(rel), attr))
        return None
    if attr == "INVARIANTS" and not isinstance(table, (list, tuple)):
        problems.append("%s：INVARIANTS 必须是数组" % os.path.basename(rel))
        return None
    return module


def _literal_strings(paths):
    """收集文件里出现过的字符串字面量（跳过 docstring）。

    用来核对"语义条目里的字段名是不是真的在实现里存在"，专门挡文档写不存在的参数。
    """
    out = set()
    for path in paths:
        if not os.path.isfile(path):
            continue
        try:
            tree = ast.parse(read_text(path))
        except Exception:  # noqa: BLE001
            continue
        docs = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                text = ast.get_docstring(node, clean=False)
                if text:
                    docs.add(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value not in docs:
                    out.add(node.value)
    return out


def validate_op_semantics(repo, module, contract, problems):
    """校验 op 语义单表：字段完整、取值受限、字段名在实现里存在、每域至少一条打样。"""
    ops = {o["name"]: o for o in contract.get("ops") or []}
    dom_map = {}
    for item in (contract.get("domains") or {}).get("items") or []:
        for n in item.get("ops") or []:
            dom_map[n] = item.get("name")
    entries = getattr(module, "OPS", {}) or {}
    fields = tuple(getattr(module, "ENTRY_FIELDS", ()) or ())
    pfields = tuple(getattr(module, "PARAM_FIELDS", ()) or ())
    rollback_ok = set(getattr(module, "ROLLBACK_VALUES", ()) or ())
    idem_ok = set(getattr(module, "IDEMPOTENT_VALUES", ()) or ())
    rows = []
    unknown = []
    lack_fields = []
    bad_values = []
    bad_params = []
    missing_literal = []
    for name in sorted(entries):
        entry = entries[name]
        if name not in ops:
            unknown.append(name)
            continue
        if not isinstance(entry, dict):
            lack_fields.append("%s（不是对象）" % name)
            continue
        lack = [f for f in fields if f not in entry]
        if lack:
            lack_fields.append("%s（缺 %s）" % (name, "/".join(lack)))
            continue
        summary = str(entry.get("summary") or "").strip()
        if len(summary) < 8:
            lack_fields.append("%s（summary 太短）" % name)
            continue
        if entry.get("rollback") not in rollback_ok:
            bad_values.append("%s.rollback=%r" % (name, entry.get("rollback")))
        if entry.get("idempotent") not in idem_ok:
            bad_values.append("%s.idempotent=%r" % (name, entry.get("idempotent")))
        params = entry.get("params")
        if not isinstance(params, list):
            bad_params.append("%s.params 必须是数组" % name)
            params = []
        for p in params:
            if not isinstance(p, dict):
                bad_params.append("%s.params 每项必须是对象" % name)
                continue
            lackp = [f for f in pfields if f not in p]
            if lackp:
                bad_params.append("%s.params[%r] 缺 %s" % (
                    name, p.get("name"), "/".join(lackp)))
            if not isinstance(p.get("required"), bool):
                bad_params.append("%s.params[%r].required 必须是 true/false" % (name, p.get("name")))
        returns = entry.get("returns")
        if not isinstance(returns, list):
            bad_params.append("%s.returns 必须是数组" % name)
            returns = []
        for pre in entry.get("preconditions") or []:
            if not isinstance(pre, str) or not pre.strip():
                bad_params.append("%s.preconditions 每项必须是非空字符串" % name)
                break
        for sfx in entry.get("sideEffects") or []:
            if not isinstance(sfx, str) or not sfx.strip():
                bad_params.append("%s.sideEffects 每项必须是非空字符串" % name)
                break
        # 字段名必须在实现里存在（本文件 → 同包目录；必须排除语义表自身，否则等于自证）
        opfile = os.path.join(repo, ops[name]["file"])
        self_table = os.path.normcase(os.path.join(repo, OP_SEMANTICS_REL))
        paths = [opfile] + [p for p in sorted(glob.glob(os.path.join(os.path.dirname(opfile), "*.py")))
                            if os.path.normcase(p) != self_table]
        lits = _literal_strings(paths)
        for label in [str(p.get("name")) for p in params if isinstance(p, dict)] + [str(r) for r in returns]:
            if label and label not in lits:
                missing_literal.append("%s.%s" % (name, label))
        rows.append({
            "op": name,
            "domain": dom_map.get(name) or "",
            "summary": summary,
            "paramCount": len(params),
            "returns": [str(r) for r in returns],
            "rollback": entry.get("rollback"),
            "idempotent": entry.get("idempotent"),
        })
    if unknown:
        problems.append("op 语义条目指向不存在的 op：%s" % "、".join(unknown))
    if lack_fields:
        problems.append("op 语义条目字段不全：%s" % "；".join(lack_fields))
    if bad_values:
        problems.append("op 语义取值越界（rollback 只许 op/manual/none，idempotent 只许 yes/no/conditional）：%s"
                        % "、".join(bad_values))
    if bad_params:
        problems.append("op 语义结构不对：%s" % "；".join(bad_params))
    if missing_literal:
        problems.append("op 语义里的字段名在实现里找不到（是不是改名了？）：%s" % "、".join(missing_literal))
    blank_domains = sorted({d for d in dom_map.values() if d} - {r["domain"] for r in rows if r["domain"]})
    if blank_domains:
        problems.append("能力域缺 op 语义打样：%s" % "、".join(blank_domains))
    return rows, missing_literal


def load_semantics_base(repo):
    path = os.path.join(repo, OP_SEMANTICS_BASE_REL)
    if not os.path.isfile(path):
        return None
    try:
        data = json.loads(read_text(path))
    except ValueError:
        return None
    covered = [str(x) for x in (data.get("covered") or [])]
    known = [str(x) for x in (data.get("knownOps") or [])]
    if not covered or not known:
        return None
    return {"covered": covered, "knownOps": known}


def write_semantics_base(repo, covered, known):
    path = os.path.join(repo, OP_SEMANTICS_BASE_REL)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {
        "schema": "sw-forge-op-semantics-baseline/1",
        "note": "op 语义切片棘轮：covered 只许增不许减；新增 op 必须带条目。"
                "更新基线跑 python scripts/contract.py --semantics-adopt。",
        "measured": "2026-12-30",
        "covered": sorted(covered),
        "knownOps": sorted(known),
    }
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def check_op_semantics_baseline(repo, all_ops, covered, problems, adopt=False):
    """op 语义切片棘轮：条目只许增、新增 op 必补条目、op 删了条目也要跟着删。"""
    base = load_semantics_base(repo)
    covered = set(covered)
    if base is None:
        if adopt:
            write_semantics_base(repo, covered, all_ops)
            return {"covered": len(covered), "known": len(all_ops), "newMissing": []}, "建立基线"
        problems.append("op 语义基线缺失：跑 python scripts/contract.py --semantics-adopt 建立一次")
        return None, None
    gone = sorted(set(base["covered"]) - covered)
    if gone:
        problems.append("op 语义覆盖回退（这些条目被删了，只许增不许减）：%s" % "、".join(gone))
    stale = sorted(set(base["covered"]) - set(all_ops))
    if stale:
        problems.append("op 语义基线失效（op 已删除，删掉对应条目再跑）：%s" % "、".join(stale))
    new_ops = sorted(set(all_ops) - set(base["knownOps"]))
    new_missing = [n for n in new_ops if n not in covered]
    if new_missing:
        problems.append("新增 op 缺语义条目：%s（在 op_semantics.py 补一条再跑）" % "、".join(new_missing))
    stats = {"covered": len(covered), "known": len(all_ops), "newMissing": new_missing}
    if adopt:
        if gone:
            problems.append("拒绝更新 op 语义基线：covered 只许增不许减")
            return stats, "拒绝上调"
        write_semantics_base(repo, covered, all_ops)
        return stats, "基线已更新"
    return stats, "一致" if not (gone or stale or new_missing) else "不一致"


SH_MAP_REL = os.path.join("packages", "core", "py", "sh_layer_map.py")


def validate_sh_map(repo, module, problems):
    """SH 层定性：每个共享模块必须有分类；业务件只许减少，不许借 SH 藏业务。"""
    _, layers = scan_layers(repo)
    stems = {stem for stem, lay in layers.items() if lay == "SH"}
    table = getattr(module, "SH_MODULES", {}) or {}
    cats = tuple(getattr(module, "CATEGORIES", ()) or ())
    baseline = int(getattr(module, "BUSINESS_BASELINE", 0) or 0)
    missing = sorted(stems - set(table))
    ghost = sorted(set(table) - stems)
    bad_cat = []
    thin = []
    counts = {c: 0 for c in cats}
    items = []
    for name in sorted(table):
        entry = table[name]
        if not isinstance(entry, dict):
            bad_cat.append("%s（不是对象）" % name)
            continue
        cat = entry.get("category")
        note = str(entry.get("note") or "").strip()
        if cat not in cats:
            bad_cat.append("%s（category=%r）" % (name, cat))
            continue
        counts[cat] += 1
        if cat == "business" and len(note) < 6:
            thin.append(name)
        items.append({"name": name, "category": cat, "note": note})
    if missing:
        problems.append("SH 模块未登记分类（新增共享件必须先定性，业务件应放 L2）：%s"
                        % "、".join(missing[:10]))
    if ghost:
        problems.append("SH 分类表有幽灵条目（模块已删除或改名，删掉这些行）：%s"
                        % "、".join(ghost[:10]))
    if bad_cat:
        problems.append("SH 分类取值非法（只许 %s）：%s"
                        % ("/".join(cats), "、".join(bad_cat[:10])))
    if thin:
        problems.append("SH 业务件缺一句话说明（≥6 字）：%s" % "、".join(thin[:10]))
    business = counts.get("business", 0)
    if business > baseline:
        problems.append("SH 业务件超出上限（%d > %d）：业务件应落 L2，SH 只许减少"
                        % (business, baseline))
    return items, counts, business, baseline, business < baseline


def check_whitelist_reasons(base):
    """白名单每条必须写清暂留原因或归位路线，否则等于随手加一行。"""
    bad = []
    for w in (base or {}).get("whitelist") or []:
        reason = str(w.get("reason") or "").strip()
        if len(reason) < 12 or ("暂留" not in reason and "路线" not in reason):
            bad.append("%s %s（reason=%r）" % (w.get("site"), w.get("mod"), reason))
    return bad


def evaluate_invariants(module, ctx, problems):
    """按 INVARIANTS 表逐条判定；不通过的要进 problems（门禁失败），不是只打个标记。"""
    items = []
    failed = []
    for entry in getattr(module, "INVARIANTS", ()) or ():
        if not isinstance(entry, dict):
            problems.append("domain_invariants.py：每条不变量必须是对象")
            continue
        cid = str(entry.get("id") or "").strip()
        checker = str(entry.get("checker") or "").strip()
        statement = str(entry.get("statement") or "").strip()
        domain = str(entry.get("domain") or "").strip()
        if not cid or not checker or not statement:
            problems.append("domain_invariants.py：条目缺 id/statement/checker")
            continue
        ok = True
        detail = "通过"
        if checker == "boundaryZero":
            bad = ["%s %d" % (BOUNDARY_LABELS[c], ctx["boundary"][c])
                   for c in BOUNDARY_ZERO_CATS if ctx["boundary"][c] > 0]
            ok = not bad
            detail = "通过" if ok else "未归零：" + "、".join(bad)
        elif checker == "domainUniqueness":
            ok = bool(ctx.get("domainsOk"))
            detail = "通过" if ok else "能力域有漏归/重归（见上方能力域报错）"
        elif checker == "whitelistReason":
            bad = check_whitelist_reasons(ctx.get("boundaryBase"))
            ok = not bad
            detail = "通过" if ok else "原因不足以判断暂留/归位：" + "；".join(bad[:5])
        elif checker == "opSemanticsFresh":
            stats = ctx.get("semStats") or {}
            bad = list(stats.get("newMissing") or [])
            ok = not bad
            detail = "通过" if ok else "新增 op 缺条目：" + "、".join(bad[:10])
        elif checker == "opSemanticsLiterals":
            bad = list(ctx.get("semMissing") or [])
            ok = not bad
            detail = "通过" if ok else "字段名在实现里找不到：" + "、".join(bad[:10])
        elif checker == "shLayerRegistered":
            ok = bool(ctx.get("shOk"))
            detail = "通过" if ok else "有共享模块未定性/业务件超上限（见上一条 SH 报错）"
        else:
            problems.append("domain_invariants.py：未知 checker %r（%s）" % (checker, cid))
            continue
        items.append({"id": cid, "domain": domain, "statement": statement,
                      "checker": checker, "status": "pass" if ok else "fail", "detail": detail})
        if not ok:
            failed.append("%s %s：%s" % (cid, statement, detail))
    for one in failed:
        problems.append("领域不变量未通过 %s" % one)
    return items


def main():
    ap = argparse.ArgumentParser(description="sw-forge 单一契约校验/同步")
    ap.add_argument("--repo", default=None, help="sw-forge 根目录（默认本脚本上一级）")
    ap.add_argument("--sync", action="store_true", help="写 contract.json 并改对三份文档里的计数")
    ap.add_argument("--check", action="store_true", help="只校验（默认）")
    ap.add_argument("--json", action="store_true", help="输出机器可读结果")
    ap.add_argument("--boundary-adopt", action="store_true",
                    help="把分层边界基线下调到当前值（只许收紧，不许放松）")
    ap.add_argument("--semantics-adopt", action="store_true",
                    help="更新 op 语义切片基线（covered 只许增不许减）")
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

    # 0.6) op 语义单表（S4）：切片推进，字段名必须能在实现里找到。
    semantics_mod = load_module(repo, OP_SEMANTICS_REL, "OPS", "op_semantics", problems)
    sem_rows, sem_missing = [], []
    sem_valid = False
    if semantics_mod is not None:
        before = len(problems)
        sem_rows, sem_missing = validate_op_semantics(repo, semantics_mod, contract, problems)
        sem_valid = len(problems) == before
        if sem_valid:
            covered = [r["op"] for r in sem_rows]
            total_ops = len(contract.get("ops") or [])
            contract["opSemantics"] = {
                "source": OP_SEMANTICS_REL.replace("\\", "/"),
                "counts": {"covered": len(covered), "opsTotal": total_ops,
                           "undocumented": max(total_ops - len(covered), 0)},
                "items": sem_rows,
            }
    semantics_ok = sem_valid
    all_op_names = sorted({o["name"] for o in contract.get("ops") or []})
    # 覆盖判定只看"条目实际存不存在"，不看条目本身是否校验通过，免得一处结构错连带报"全部回退"。
    entry_names = sorted(getattr(semantics_mod, "OPS", {}) or {}) if semantics_mod is not None else []
    sem_stats, sem_state = check_op_semantics_baseline(
        repo, all_op_names, entry_names, problems, adopt=args.semantics_adopt)

    # 0.75) SH 层定性：每个共享模块必须有分类；业务件只许减少。
    sh_mod = load_module(repo, SH_MAP_REL, "SH_MODULES", "sh_layer_map", problems)
    sh_ok = False
    sh_below = False
    if sh_mod is not None:
        before = len(problems)
        sh_items, sh_counts, sh_business, sh_base, sh_below = validate_sh_map(repo, sh_mod, problems)
        sh_ok = len(problems) == before
        if sh_ok:
            contract["shLayer"] = {
                "source": SH_MAP_REL.replace("\\", "/"),
                "counts": dict(sh_counts, businessBaseline=sh_base),
                "items": sh_items,
            }
        if sh_below:
            actions.append("SH 业务件已降到 %d（上限 %d），把 sh_layer_map.BUSINESS_BASELINE 调成 %d"
                           % (sh_business, sh_base, sh_business))

    # 0.7) 领域不变量（契约第三段第二半）：五条都可离线证伪，判不过即门禁失败。
    skill_install = check_skill_install(repo)
    boundary, boundary_state = check_boundary(repo, problems, adopt=args.boundary_adopt)
    inv_mod = load_module(repo, INVARIANTS_REL, "INVARIANTS", "domain_invariants", problems)
    if inv_mod is not None:
        inv_items = evaluate_invariants(inv_mod, {
            "boundary": boundary["counts"],
            "boundaryBase": load_boundary_base(repo),
            "domainsOk": domains_ok,
            "semStats": sem_stats or {},
            "semMissing": sem_missing,
            "shOk": sh_ok,
        }, problems)
        passed = sum(1 for x in inv_items if x["status"] == "pass")
        contract["invariants"] = {
            "source": INVARIANTS_REL.replace("\\", "/"),
            "counts": {"total": len(inv_items), "passed": passed,
                       "failed": len(inv_items) - passed},
            "items": inv_items,
        }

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
        if args.sync and support_ok and domains_ok and semantics_ok and sh_ok and inv_mod is not None:
            write_text(cpath, json.dumps(contract, ensure_ascii=False, indent=2) + "\n")
            actions.append("已写 contract.json（工具 %d / op %d / MCP %d / 只有 op %d）" % (
                contract["counts"]["tools"], contract["counts"]["ops"],
                contract["counts"]["mcpTools"], contract["counts"]["opOnly"]))
        elif not args.sync and not problems:
            # 只在这条是"唯一问题"时提示，避免别的门红了还附一条刷屏的提示。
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

    if args.json:
        print(json.dumps({
            "ok": not problems,
            "mode": ("semantics-adopt" if args.semantics_adopt else
                     "boundary-adopt" if args.boundary_adopt else ("sync" if args.sync else "check")),
            "repo": repo,
            "counts": contract["counts"],
            "support": contract.get("support"),
            "opOnly": contract["opOnly"],
            "mcpTools": contract["mcpTools"],
            "issues": issues,
            "skillInstall": skill_install,
            "opSemantics": contract.get("opSemantics"),
            "invariants": contract.get("invariants"),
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
        sem = contract.get("opSemantics")
        if sem:
            sc = sem["counts"]
            print("op 语义：%d 条 · 覆盖 %d/%d · 新增未覆盖 %d（%s）" % (
                sc["covered"], sc["covered"], sc["opsTotal"],
                len((sem_stats or {}).get("newMissing") or []), sem_state or ""))
        sh = contract.get("shLayer")
        if sh:
            shc = sh["counts"]
            print("SH 分层登记：%d 个 · 通用 %d / 业务 %d（上限 %d） / 数据 %d / 包初始化 %d" % (
                len(sh["items"]), shc.get("generic", 0), shc.get("business", 0),
                shc.get("businessBaseline", 0), shc.get("data", 0), shc.get("pkgInit", 0)))
        inv = contract.get("invariants")
        if inv:
            ic = inv["counts"]
            print("领域不变量：%d 条 · 通过 %d · 未通过 %d" % (
                ic["total"], ic["passed"], ic["failed"]))
            for one in inv["items"]:
                if one["status"] != "pass":
                    print("  [!!] %s %s：%s" % (one["id"], one["statement"], one["detail"]))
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