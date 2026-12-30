# -*- coding: utf-8 -*-
"""替身收敛门：接线集合（硬门）+ 动态替身类 lint（硬门）+ 两份报告。

为什么长成这样
--------------
这套口径不是自己发明的，来自参考项目的三条实盘做法（2026-12-31 核对）：

1. **门看"事实是否一致"，不看"某个数是否变小"**。参考项目 `scripts/release_check.py`
   自称"发布前静态一致性门禁"，做法是逐文件比对，不是数个数。
2. **基线里的数字不许写死，必须能从源数据现算并自证一致**。参考项目
   `tests/test_eval_baseline.py::test_baseline_counts_derived_from_source` 原话：
   "计数必须与源数据一致：不允许在测试里写死数字"。
3. **它自己并不治理"各写各的替身"**（实测 216 个测试文件里 31 个仍自带 128 个本地
   Fake 类），所以"数假体"这条路它没走过；我们也不把计数当门。

于是本脚本的三趟职责：

* **门 1 · 接线集合**（硬）：`data/unified_scripts_baseline.json` 里登记的脚本集合
  必须 ⊆ 当前实际 import `forge_fakes` 的脚本集合。登记过又不接线 → 红；清单里有
  幽灵条目（文件不存在）→ 红；新脚本接线但没登记 → 只提示，不判红（只封退化、不封增量）。
* **门 2 · 动态替身类 lint**（硬）：禁止 `type("Fake...", ...)` 这种运行时造替身类。
  它绕开"未登记成员即抛错"的护栏，也让任何静态盘点失效。实测存量 0 处，落地即绿。
  注意：`SimpleNamespace` 不在此列——存量 14 处分布在 12 个脚本，禁它等于一次改 12 个脚本，
  超出这趟范围；它只在报告里单列。
* **报告 1 · ast 假体真值 + stray 成员重复**：只打印，不进退出码。stray = 本地 `Fake*`
  类的成员名与统一层同名成员有交集的类，用来找"还没迁干净"的脚本，靠人工 diff 消化。
* **报告 2 · regex 旁证趋势**：历史上那套"行首 `class Fake`"计数已降级为旁证
  （它漏数缩进类：regex 169 vs ast 188），只展示涨落，不再判红。

全量回归全绿那道门由 `scripts/regression_suite.py` 承担（它已经存在、失败退 1），
本脚本不再重复实现——两个脚本一起跑才是完整门禁。

用法：
    python.exe scripts\\regression_fake_consolidation.py              # 核对门 1/2，打印报告
    python.exe scripts\\regression_fake_consolidation.py --report     # 另列 stray 明细
    python.exe scripts\\regression_fake_consolidation.py --json       # 机器可读
    python.exe scripts\\regression_fake_consolidation.py --register-unified a.py b.py
                                                                     # 登记新接线脚本（会先校验）
"""

from __future__ import annotations

import ast
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SELF = os.path.basename(__file__)
UNIFIED_BASELINE = os.path.join(HERE, "data", "unified_scripts_baseline.json")
COUNT_BASELINE = os.path.join(HERE, "data", "fake_consolidation_baseline.json")
FAKES_MODULE = os.path.join(HERE, "forge_fakes.py")

SCHEMA_SET = "sw-forge.unified-scripts.v1"
SCHEMA_COUNT = "sw-forge.fake-consolidation.v1"

# 旁证口径（保留历史读数，不判红）
CLASS_FAKE = re.compile(r"^class Fake\w+", re.M)
DEF_EXPECT = re.compile(r"^def (expect|check|_expect)\(", re.M)


# ---------------------------------------------------------------- 源数据扫描


def _regression_files() -> list[str]:
    return sorted(
        name for name in os.listdir(HERE)
        if name.startswith("regression_") and name.endswith(".py") and name != SELF
    )


def _tree(path: str) -> ast.Module:
    with open(path, encoding="utf-8") as fh:
        return ast.parse(fh.read(), filename=path)


def _imports_unified(tree: ast.Module) -> bool:
    """AST 判"是否接线"。比正则准：能认出 `from forge_fakes import expect`。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == "forge_fakes" for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "") == "forge_fakes":
                return True
    return False


def _dynamic_fake_classes(tree: ast.Module) -> list[tuple[int, str]]:
    """找 `X = type("Fake...", (), {...})` 这类运行时造替身类。"""
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                and value.func.id == "type"):
            continue
        cls_name = ""
        if value.args and isinstance(value.args[0], ast.Constant) and isinstance(value.args[0].value, str):
            cls_name = value.args[0].value
        targets = getattr(node, "targets", None) or [getattr(node, "target", None)]
        target_names = [t.id for t in targets if isinstance(t, ast.Name)]
        if cls_name.lower().startswith("fake") or any(
            name.lower().startswith("fake") for name in target_names
        ):
            hits.append((node.lineno, cls_name or ",".join(target_names) or "<未命名>"))
    return hits


def _class_members(body: list[ast.stmt]) -> set[str]:
    members: set[str] = set()
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            members.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = getattr(node, "targets", None) or [getattr(node, "target", None)]
            for target in targets:
                if isinstance(target, ast.Name):
                    members.add(target.id)
    return members


def _fake_classes(tree: ast.Module) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name.startswith("Fake"):
            out[node.name] = _class_members(node.body)
    return out


def _unified_members() -> dict[str, set[str]]:
    """统一层里各替身类的成员名集合（含 Surface/Edge 这类不带 Fake 前缀的类）。"""
    out: dict[str, set[str]] = {}
    for node in _tree(FAKES_MODULE).body:
        if isinstance(node, ast.ClassDef):
            out[node.name] = _class_members(node.body)
    return out


def _scan() -> dict:
    files = _regression_files()
    wired: list[str] = []
    dynamic_hits: list[str] = []
    stray: dict[str, dict[str, list[str]]] = {}
    ast_fake_total = 0
    counts = {"scripts": len(files), "fake_defs": 0, "fake_files": 0,
              "expect_defs": 0, "unified_files": 0}
    detail: dict[str, int] = {}

    unified = _unified_members()
    unified_member_union: set[str] = set()
    for members in unified.values():
        unified_member_union |= members

    for name in files:
        path = os.path.join(HERE, name)
        tree = _tree(path)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()

        if _imports_unified(tree):
            wired.append(name)

        for line, cls_name in _dynamic_fake_classes(tree):
            dynamic_hits.append(f"{name}:{line} {cls_name}")

        fake_classes = _fake_classes(tree)
        ast_fake_total += len(fake_classes)
        overlaps: dict[str, list[str]] = {}
        for cls_name, members in fake_classes.items():
            shared = sorted(members & unified_member_union)
            if shared:
                overlaps[cls_name] = shared
        if overlaps:
            stray[name] = overlaps

        # 旁证：历史 regex 口径，原样保留
        defs = len(CLASS_FAKE.findall(text))
        if defs:
            counts["fake_files"] += 1
            detail[name] = defs
        counts["fake_defs"] += defs
        if DEF_EXPECT.search(text):
            counts["expect_defs"] += 1
        if re.search(r"^\s*import forge_fakes", text, re.M):
            counts["unified_files"] += 1

    counts["top_files"] = dict(sorted(detail.items(), key=lambda kv: -kv[1])[:10])
    return {
        "wired": wired,
        "dynamic_hits": dynamic_hits,
        "ast_fake_total": ast_fake_total,
        "stray_files": len(stray),
        "stray_classes": sum(len(v) for v in stray.values()),
        "stray": stray,
        "counts": counts,
    }


# ---------------------------------------------------------------- 基线读写


def _load_json(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def _registered() -> list[str]:
    return list(_load_json(UNIFIED_BASELINE).get("registered", []))


def _gate1_problems(registered: list[str], wired: set[str], on_disk: set[str]) -> list[str]:
    """门 1 判定（纯函数，便于自检）：登记集合必须 ⊆ 实际接线集合，且不得有幽灵条目。"""
    problems: list[str] = []
    if not registered:
        return ["门1 缺清单：先跑 --register-unified 登记当前已接线脚本"]
    for name in registered:
        if name not in on_disk:
            problems.append(f"门1 幽灵条目（文件不存在）：{name}")
        elif name not in wired:
            problems.append(f"门1 接线回退：{name} 登记过但不再 import forge_fakes")
    return problems


def _register_unified(names: list[str]) -> int:
    """登记新接线脚本：先校验真实存在且确实 import 了统一层，再写入清单。"""
    current = set(_scan()["wired"])
    bad = []
    for name in names:
        if not os.path.isfile(os.path.join(HERE, name)):
            bad.append((name, "文件不存在"))
        elif name not in current:
            bad.append((name, "没有 import forge_fakes"))
    if bad:
        for name, why in bad:
            print(f"FAIL 拒绝登记 {name}：{why}")
        return 1
    merged = sorted(set(_registered()) | set(names))
    _write_json(UNIFIED_BASELINE, {
        "schema": SCHEMA_SET,
        "note": "已接线清单（集合语义）。门只校验 registered ⊆ 当前实际接线集合；登记新脚本用 --register-unified",
        "registered": merged,
    })
    print(f"已登记 {len(names)} 个，清单现有 {len(merged)} 个")
    return 0


# ---------------------------------------------------------------- 主线


def main(argv: list[str]) -> int:
    if "--register-unified" in argv:
        idx = argv.index("--register-unified")
        return _register_unified([a for a in argv[idx + 1:] if not a.startswith("--")])

    scan = _scan()
    if "--json" in argv:
        print(json.dumps(scan, ensure_ascii=False, indent=2))
        return 0

    problems: list[str] = []

    # 门 1：接线集合
    registered = _registered()
    wired = set(scan["wired"])
    on_disk = {name for name in _regression_files()}
    problems.extend(_gate1_problems(registered, wired, on_disk))
    if registered:
        unregistered = sorted(wired - set(registered))
        print(f"门1 接线集合：登记 {len(registered)} / 实际 {len(wired)}")
        if unregistered:
            print(f"      新接线未登记（不判红，迁移完记得登记）：{', '.join(unregistered)}")

    # 门 2：动态替身类
    if scan["dynamic_hits"]:
        for hit in scan["dynamic_hits"]:
            problems.append(f"门2 动态造替身类：{hit}")
        print(f"门2 动态替身类：{len(scan['dynamic_hits'])} 处（判红）")
    else:
        print("门2 动态替身类：0 处")

    # 报告 1：ast 真值 + stray
    print(f"报告 ast 假体类真值：{scan['ast_fake_total']} 个")
    print(f"报告 stray 成员重复：{scan['stray_files']} 个文件 / {scan['stray_classes']} 个类"
          f"（只报告，不判红）")
    if "--report" in argv and scan["stray"]:
        for name, classes in sorted(scan["stray"].items(),
                                    key=lambda kv: -len(kv[1]))[:20]:
            members = sum(len(v) for v in classes.values())
            print(f"  {members:3d} 成员  {name}")

    # 报告 2：regex 旁证趋势
    counts = scan["counts"]
    base_counts = _load_json(COUNT_BASELINE).get("metrics", {})
    print(
        "旁证（regex 口径，不判红）：脚本 {scripts} / 自搓假体 {fake_defs} 个（{fake_files} 文件）"
        " / 自带 expect {expect_defs} 份 / 引用统一层 {unified_files} 份".format(**counts)
    )
    if base_counts:
        print(
            "      历史基线：{d} / {f} 文件 / {e} 份 / {u} 份".format(
                d=base_counts.get("fake_defs", "-"), f=base_counts.get("fake_files", "-"),
                e=base_counts.get("expect_defs", "-"), u=base_counts.get("unified_files", "-"),
            )
        )

    if problems:
        for item in problems:
            print(f"FAIL {item}")
        print("门禁结果：FAIL")
        return 1
    print("门禁结果：PASS（门1 接线集合 + 门2 动态替身类）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
