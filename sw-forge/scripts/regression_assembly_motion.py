# -*- coding: utf-8 -*-
"""装配/运动改动固定回归套件（P0 保存护栏 + 行星齿轮箱运动副）。

用法：
    python.exe -X utf8 scripts\\regression_assembly_motion.py
    python.exe -X utf8 scripts\\regression_assembly_motion.py --offline

默认顺序：
  1. regression_save_guard.py          离线：save 受控免重建 / 保存前后对账 / 回滚
  2. regression_save_precheck.py       离线：保存前预检与空输出/错误码拦截
  3. regression_motion_planetary.py    实机：行星齿轮箱 17 配合 / 4 gear / 重开复测
                                        （只操作副本，关闭 save:false，不改原装配）

退出码：0=全部通过；1=有失败；2=实机前置条件不满足（桥未起/源装配缺失）。
加 --offline 时跳过实机项，仅跑离线项。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
BRIDGE = os.environ.get("SW_FORGE_BRIDGE", "http://127.0.0.1:47901").rstrip("/")
PLANETARY_NAME = "行星齿轮箱_v1.SLDASM"


def _bridge_work_dir():
    """问运行中的桥它的工作根（/health.paths.workDir）：共享 work 不在仓旁，
    D 侧运行副本没有 work 目录，靠猜布局找不到样本。"""
    try:
        with urllib.request.urlopen(BRIDGE + "/health", timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        wd = ((data.get("data") or {}).get("paths") or {}).get("workDir")
        return Path(wd) if wd else None
    except Exception:  # noqa: BLE001
        return None


# 与 regression_motion_planetary.py / regression_assembly_planetary_live.py 同一口径：
# 原先这里写死旧沙箱路径 C:\Temp\sw-forge\work\out\...，样本实际在桥自报的 work/out，
# 于是恒 [BLOCKED] 实机前置不满足 —— 路径过期被当成前置缺失。
_SRC_CANDIDATES = []
if os.environ.get("SW_FORGE_PLANETARY_ASM"):
    _SRC_CANDIDATES.append(Path(os.environ["SW_FORGE_PLANETARY_ASM"]))
if os.environ.get("SW_FORGE_WORK"):
    _SRC_CANDIDATES.append(Path(os.environ["SW_FORGE_WORK"]) / "out" / PLANETARY_NAME)
_BW = _bridge_work_dir()
if _BW is not None:
    _SRC_CANDIDATES.append(_BW / "out" / PLANETARY_NAME)
_SRC_CANDIDATES += [
    ROOT / "work" / "out" / PLANETARY_NAME,
    ROOT.parents[1] / "work" / "out" / PLANETARY_NAME,
    Path(r"C:\Temp\sw-forge\work\out") / PLANETARY_NAME,
]
DEFAULT_SRC = next((p for p in _SRC_CANDIDATES if p.exists()), _SRC_CANDIDATES[0])


def bridge_ok(timeout=3.0):
    try:
        with urllib.request.urlopen(BRIDGE + "/health", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        return bool(data.get("ok")) and bool((data.get("data") or {}).get("ready"))
    except Exception:
        return False


def run_case(name, script, timeout):
    path = SCRIPTS / script
    if not path.exists():
        print(f"[FAIL] {name}: 脚本不存在 {path}")
        return False, 0.0
    print(f"\n=== [{name}] {script} ===", flush=True)
    t0 = time.perf_counter()
    try:
        rc = subprocess.run(
            [sys.executable, "-X", "utf8", str(path)],
            cwd=str(ROOT),
            timeout=timeout,
        ).returncode
    except subprocess.TimeoutExpired:
        print(f"[FAIL] {name}: 超时 {timeout}s")
        return False, time.perf_counter() - t0
    elapsed = time.perf_counter() - t0
    ok = rc == 0
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: rc={rc}, {elapsed:.1f}s", flush=True)
    return ok, elapsed


def main():
    ap = argparse.ArgumentParser(description="装配/运动固定回归套件")
    ap.add_argument("--offline", action="store_true", help="只跑离线回归，跳过需要桥+SW 的实机项")
    ap.add_argument("--src", default=str(DEFAULT_SRC), help="行星齿轮箱总装副本源路径（实机回归用）")
    ap.add_argument("--timeout", type=int, default=600, help="单项超时秒数（默认 600）")
    args = ap.parse_args()

    results = []
    offline_cases = [
        ("save_guard", "regression_save_guard.py"),
        ("save_precheck", "regression_save_precheck.py"),
        ("motion_profile_sync", "regression_motion_profile_sync.py"),
    ]
    for name, script in offline_cases:
        ok, elapsed = run_case(name, script, args.timeout)
        results.append((name, "offline", ok, elapsed))

    if args.offline:
        print("\n--offline：已跳过实机项 regression_motion_planetary.py")
    else:
        src = Path(args.src)
        if not src.exists():
            print(f"\n[BLOCKED] 实机回归源装配不存在：{src}")
            results.append(("motion_planetary", "live", None, 0.0))
        elif not bridge_ok():
            print(f"\n[BLOCKED] SW Forge 桥未就绪：{BRIDGE}/health（先起桥/打开 SolidWorks）")
            results.append(("motion_planetary", "live", None, 0.0))
        else:
            env_old = os.environ.get("SW_FORGE_PLANETARY_ASM")
            os.environ["SW_FORGE_PLANETARY_ASM"] = str(src)
            try:
                ok, elapsed = run_case("motion_planetary", "regression_motion_planetary.py", args.timeout)
            finally:
                if env_old is None:
                    os.environ.pop("SW_FORGE_PLANETARY_ASM", None)
                else:
                    os.environ["SW_FORGE_PLANETARY_ASM"] = env_old
            results.append(("motion_planetary", "live", ok, elapsed))

    print("\n=== 装配/运动固定回归汇总 ===")
    for name, kind, ok, elapsed in results:
        label = "SKIP" if ok is None else ("PASS" if ok else "FAIL")
        print(f"  [{label}] {name} ({kind}) {elapsed:.1f}s")
    if any(ok is None for _, _, ok, _ in results):
        print("结果：BLOCKED（实机前置不满足）")
        return 2
    if any(ok is False for _, _, ok, _ in results):
        print("结果：FAIL")
        return 1
    print("结果：PASS（装配/运动固定回归通过）")
    return 0


if __name__ == "__main__":
    sys.exit(main())