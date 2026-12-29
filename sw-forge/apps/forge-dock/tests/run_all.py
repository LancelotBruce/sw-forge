# -*- coding: utf-8 -*-
"""跑 apps/forge-dock/tests 下的全部 test_*.py，逐个独立进程执行并汇总。

用法：D:\\Python\\python.exe apps\\forge-dock\\tests\\run_all.py
退出码：全通过 0，否则 1。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def main() -> int:
    files = sorted(p for p in HERE.glob("test_*.py"))
    if not files:
        print("NO TESTS")
        return 0
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    failed = []
    for path in files:
        print("=" * 8, path.name)
        proc = subprocess.run([sys.executable, str(path)], cwd=str(ROOT), env=env,
                              capture_output=True, text=True, errors="replace")
        out = (proc.stdout or "") + (proc.stderr or "")
        for line in out.rstrip().splitlines():
            print("   ", line)
        if proc.returncode != 0:
            failed.append(path.name)
    print("RESULT:", "PASS" if not failed else "FAIL " + ", ".join(failed))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
