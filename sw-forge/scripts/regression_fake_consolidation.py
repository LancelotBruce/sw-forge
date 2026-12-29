# -*- coding: utf-8 -*-
"""替身收编棘轮门：只许下降，不许反弹。

背景
----
`scripts/regression_*.py` 各自手搓假体，2026-12-30 实测 42 个脚本共 197 个
`class Fake*` 定义（37 个文件以行首 `class Fake` 计）、74 个不同类名，另有
92 个脚本各写一份 `expect()`。统一层 `scripts/forge_fakes.py` 落地后，本脚本
把"还剩多少份自搓假体"变成可度量、可对账的数：

* `fake_defs` / `fake_files` / `expect_defs` 只许 ≤ 基线（棘轮只降）
* `unified_files`（引用 forge_fakes 的脚本数）只许 ≥ 基线（只升）

用法：
    python.exe scripts\\regression_fake_consolidation.py            # 核对
    python.exe scripts\\regression_fake_consolidation.py --update   # 改写基线
    python.exe scripts\\regression_fake_consolidation.py --json     # 机器可读
"""

from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASELINE = os.path.join(HERE, "data", "fake_consolidation_baseline.json")

CLASS_FAKE = re.compile(r"^class Fake\w+", re.M)
DEF_EXPECT = re.compile(r"^def (expect|check|_expect)\(", re.M)
REF_UNIFIED = re.compile(r"^\s*import forge_fakes", re.M)


def _scan() -> dict:
    files = sorted(
        name for name in os.listdir(HERE)
        if name.startswith("regression_") and name.endswith(".py")
    )
    fake_defs = 0
    fake_files = 0
    expect_defs = 0
    unified_files = 0
    detail = {}
    for name in files:
        if name == os.path.basename(__file__):
            continue
        with open(os.path.join(HERE, name), encoding="utf-8") as fh:
            text = fh.read()
        defs = len(CLASS_FAKE.findall(text))
        if defs:
            fake_files += 1
            detail[name] = defs
        fake_defs += defs
        if DEF_EXPECT.search(text):
            expect_defs += 1
        if REF_UNIFIED.search(text):
            unified_files += 1
    return {
        "scripts": len(files),
        "fake_defs": fake_defs,
        "fake_files": fake_files,
        "expect_defs": expect_defs,
        "unified_files": unified_files,
        "top_files": dict(sorted(detail.items(), key=lambda kv: -kv[1])[:10]),
    }


def _load_baseline() -> dict:
    if not os.path.isfile(BASELINE):
        return {}
    with open(BASELINE, encoding="utf-8") as fh:
        return json.load(fh)


def _write_baseline(metrics: dict) -> None:
    os.makedirs(os.path.dirname(BASELINE), exist_ok=True)
    payload = {
        "schema": "sw-forge.fake-consolidation.v1",
        "note": "棘轮基线：fake_defs/fake_files/expect_defs 只许下降，unified_files 只许上升",
        "metrics": {k: v for k, v in metrics.items() if k != "top_files"},
    }
    with open(BASELINE, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def main(argv: list[str]) -> int:
    metrics = _scan()
    if "--update" in argv:
        _write_baseline(metrics)
        print(f"基线已写入 {os.path.relpath(BASELINE, HERE)}")
        return 0
    if "--json" in argv:
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
        return 0

    base = _load_baseline().get("metrics", {})
    if not base:
        print("FAIL 缺基线：先跑一次 --update")
        return 1

    problems = []
    for key in ("fake_defs", "fake_files", "expect_defs"):
        if metrics[key] > base.get(key, metrics[key]):
            problems.append(f"{key} 反弹：{base.get(key)} → {metrics[key]}")
    if metrics["unified_files"] < base.get("unified_files", 0):
        problems.append(
            f"unified_files 回落：{base.get('unified_files')} → {metrics['unified_files']}"
        )

    print(
        "当前：脚本 {scripts} / 自搓假体 {fake_defs} 个（{fake_files} 文件）/ "
        "自带 expect {expect_defs} 份 / 引用统一层 {unified_files} 份".format(**metrics)
    )
    print(
        "基线：脚本 {s} / 自搓假体 {d} 个（{f} 文件）/ 自带 expect {e} 份 / "
        "引用统一层 {u} 份".format(
            s=base.get("scripts", "-"), d=base.get("fake_defs", "-"),
            f=base.get("fake_files", "-"), e=base.get("expect_defs", "-"),
            u=base.get("unified_files", "-"),
        )
    )
    if metrics["top_files"]:
        print("残留最多的 10 个脚本：")
        for name, count in metrics["top_files"].items():
            print(f"  {count:3d}  {name}")

    if problems:
        for item in problems:
            print(f"FAIL {item}")
        return 1
    print("OK 棘轮未反弹")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
