#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sw-forge 覆盖度报表（S2，只读）。

输出：
  1. 支持等级覆盖：工具 / op 各等级数量与非 stable 清单（源 support_levels.py + contract 扫描）
  2. 分包覆盖：每包工具数 / op 数 / 仅 op 数 / 支持等级分布
  3. COM 调用文本近似：按 ops_*.py 源码里的 sw_com. 引用与离线 op 名单估算
     —— 这是文本近似，不是 SolidWorks API 类型库精确覆盖率。

用法：
    python scripts/coverage_report.py            # 人类可读 Markdown 表
    python scripts/coverage_report.py --json     # 机器可读 JSON
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import contract as ct  # noqa: E402

OFFLINE_OPS = {
    "file_index", "file_rename", "file_folder", "delivery_audit", "library_part", "lookup_api",
    "journal", "journal_mark", "measure", "ref_trace", "ref_overlay",
}


def build_report(repo):
    contract, issues = ct.build_contract(repo)
    problems = []
    mod = ct.load_support_module(repo, problems)
    if mod is None:
        raise RuntimeError("；".join(problems))
    registered = {t["name"] for t in contract["tools"]} | {o["name"] for o in contract["ops"]}
    ct.validate_support_entries(mod.SUPPORT, registered, problems)
    if problems:
        raise RuntimeError("；".join(problems))
    ct.attach_support(contract, mod.SUPPORT)

    by_pkg = {}
    for pkg in ct.PKGS:
        tools = [t for t in contract["tools"] if t["package"] == pkg]
        ops = [o for o in contract["ops"] if o["package"] == pkg]
        op_names = {o["name"] for o in ops}
        tool_ops = {op for t in tools for op in t.get("ops", [])}
        lv_ops = {lv: 0 for lv in ct.SUPPORT_LEVELS}
        lv_tools = {lv: 0 for lv in ct.SUPPORT_LEVELS}
        for o in ops:
            lv_ops[o["support"]["level"]] += 1
        for t in tools:
            lv_tools[t["support"]["level"]] += 1
        py_dir = os.path.join(repo, "packages", pkg, "py")
        com_refs = 0
        files = 0
        if os.path.isdir(py_dir):
            for fn in sorted(os.listdir(py_dir)):
                if fn.startswith("ops_") and fn.endswith(".py"):
                    files += 1
                    with open(os.path.join(py_dir, fn), encoding="utf-8") as fh:
                        com_refs += len(re.findall(r"\bsw_com\.", fh.read()))
        offline = sorted(op_names & OFFLINE_OPS)
        by_pkg[pkg] = {
            "tools": len(tools),
            "ops": len(ops),
            "opOnly": len(op_names - tool_ops),
            "offlineOps": offline,
            "onlineOps": len(op_names - OFFLINE_OPS),
            "supportTools": lv_tools,
            "supportOps": lv_ops,
            "opsFiles": files,
            "swComRefs": com_refs,
        }
    sup = contract["support"]
    return {
        "ok": True,
        "repo": repo,
        "counts": contract["counts"],
        "supportCounts": sup["counts"],
        "nonStable": sup["nonStable"],
        "byPackage": by_pkg,
        "issues": issues,
        "comCoverageNote": "文本近似：按 ops_*.py 源码中 sw_com. 引用数与离线 op 名单估算，不代表 SolidWorks API 类型库精确覆盖率",
    }


def render_markdown(report):
    sc = report["supportCounts"]
    lines = [
        "# sw-forge 覆盖度报表（只读）",
        "",
        "| 维度 | 数量 | 说明 |",
        "| --- | --- | --- |",
        "| 注册工具 | %d | 支持等级：%s |" % (
            sum(sc["tools"].values()),
            " / ".join("%s %d" % (lv, sc["tools"].get(lv, 0)) for lv in ct.SUPPORT_LEVELS if sc["tools"].get(lv, 0))),
        "| 桥 op | %d | 支持等级：%s |" % (
            sum(sc["ops"].values()),
            " / ".join("%s %d" % (lv, sc["ops"].get(lv, 0)) for lv in ct.SUPPORT_LEVELS if sc["ops"].get(lv, 0))),
        "| 仅 op（无 JS 工具） | %d | 见 contract.json opOnly |" % report["counts"]["opOnly"],
    ]
    lines += ["", "## 支持等级非 stable 项", ""]
    if report["nonStable"]:
        lines += ["| 名称 | 等级 | 原因 | 替代 |", "| --- | --- | --- | --- |"]
        for name, ent in report["nonStable"].items():
            lines.append("| `%s` | %s | %s | %s |" % (
                name, ent.get("level"), str(ent.get("reason") or "").replace("|", "\\|"),
                ent.get("replacement") or "—"))
    else:
        lines.append("（无）")
    lines += [
        "", "## 分包覆盖", "",
        "| 包 | 工具 | op | 仅 op | 离线 op | 支持等级（op） | 源码 sw_com. 引用（近似） |",
        "| --- | ---: | ---: | ---: | ---: | --- | ---: |",
    ]
    for pkg in ct.PKGS:
        p = report["byPackage"][pkg]
        lvs = " / ".join("%s %d" % (lv, p["supportOps"].get(lv, 0))
                         for lv in ct.SUPPORT_LEVELS if p["supportOps"].get(lv, 0)) or "—"
        lines.append("| %s | %d | %d | %d | %d | %s | %d |" % (
            pkg, p["tools"], p["ops"], p["opOnly"], len(p["offlineOps"]), lvs, p["swComRefs"]))
    lines += ["", "> **COM 覆盖口径**：" + report["comCoverageNote"] + "。", ""]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="sw-forge 覆盖度报表（只读）")
    ap.add_argument("--repo", default=os.path.abspath(os.path.join(HERE, "..")))
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = ap.parse_args()
    try:
        report = build_report(os.path.abspath(args.repo))
    except Exception as exc:  # noqa: BLE001
        print("覆盖度报表失败：%s" % exc, file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())