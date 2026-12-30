# -*- coding: utf-8 -*-
"""替身收敛门的自检：证明门在"该红的时候真会红"。

只测纯函数与 ast 判定，不写任何文件、不碰仓库状态。
"""
from __future__ import annotations

import ast
import sys

import regression_fake_consolidation as gate

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {name}")
    else:
        FAILS.append(name)
        print(f"  [FAIL] {name} {detail}")


def tree(src: str) -> ast.Module:
    return ast.parse(src)


print("门1 集合判定")
check("全部接线 → 无问题", gate._gate1_problems(["a.py"], {"a.py"}, {"a.py"}) == [])
check("空清单 → 报缺清单",
      gate._gate1_problems([], {"a.py"}, {"a.py"})[:1] == ["门1 缺清单：先跑 --register-unified 登记当前已接线脚本"])
missing = gate._gate1_problems(["a.py"], set(), {"a.py"})
check("登记但不再接线 → 红", len(missing) == 1 and "接线回退" in missing[0], str(missing))
ghost = gate._gate1_problems(["gone.py"], {"a.py"}, {"a.py"})
check("幽灵条目 → 红", len(ghost) == 1 and "幽灵条目" in ghost[0], str(ghost))
extra = gate._gate1_problems(["a.py"], {"a.py", "b.py"}, {"a.py", "b.py"})
check("未登记的新接线 → 不判红", extra == [], str(extra))

print("门1 接线判定（ast）")
check("import forge_fakes",
      gate._imports_unified(tree("import forge_fakes\n")))
check("from forge_fakes import expect（正则漏、ast 认）",
      gate._imports_unified(tree("from forge_fakes import expect\n")))
check("只在字符串里提到 → 不认",
      not gate._imports_unified(tree("MSG = 'import forge_fakes'\n")))
check("只在注释里提到 → 不认",
      not gate._imports_unified(tree("# import forge_fakes\nx = 1\n")))

print("门2 动态替身类判定")
hits = gate._dynamic_fake_classes(tree('FakeDoc = type("FakeDoc", (), {"x": 1})\n'))
check("type(\"FakeDoc\") → 命中", len(hits) == 1 and hits[0][1] == "FakeDoc", str(hits))
hits = gate._dynamic_fake_classes(tree('fake_pycom = type("fake_pycom", (), {"VT_I4": 2})\n'))
check("type(\"fake_pycom\") → 命中", len(hits) == 1, str(hits))
hits = gate._dynamic_fake_classes(tree('Mod = types.ModuleType("sw_document")\n'))
check("ModuleType 造假模块 → 不命中（只管替身类）", hits == [], str(hits))
hits = gate._dynamic_fake_classes(tree('points = type("PointList", (), {})\n'))
check("type(\"PointList\") 与替身无关 → 不命中", hits == [], str(hits))

print("门2 存量复核")
import os
dynamic_in_repo: list[str] = []
for name in gate._regression_files():
    path = os.path.join(gate.HERE, name)
    with open(path, encoding="utf-8") as fh:
        found = gate._dynamic_fake_classes(ast.parse(fh.read(), filename=path))
    if found:
        dynamic_in_repo.append(f"{name}:{found[0][0]}")
check("仓库内 regression_*.py 无动态替身类", dynamic_in_repo == [], str(dynamic_in_repo))

if FAILS:
    print(f"RESULT: FAIL {len(FAILS)} 项：{', '.join(FAILS)}")
    raise SystemExit(1)
print("RESULT: PASS 14 项门禁自检")
