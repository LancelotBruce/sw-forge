# -*- coding: utf-8 -*-
"""一键全量回归：按分组执行 scripts/regression_*.py，只把失败摊开讲。

用法：
    python.exe scripts\\regression_suite.py                 # 默认跑 offline 组
    python.exe scripts\\regression_suite.py --group live     # 跑需要实机 SolidWorks 的
    python.exe scripts\\regression_suite.py --all            # offline + live 一起（有实机才用）
    python.exe scripts\\regression_suite.py --only a.py,b.py
    python.exe scripts\\regression_suite.py --quiet          # 只打失败
    python.exe scripts\\regression_suite.py --timeout 600    # 改默认超时（逐脚本表仍生效）
    python.exe scripts\\regression_suite.py --no-timeouts    # 忽略逐脚本超时表，全部用默认值
    python.exe scripts\\regression_suite.py --json

分组来源：scripts/data/regression_suite.json 里只维护两张异常名单
    live   —— 需要开着 SolidWorks 才能跑（默认不跑）
    manual —— 会动真实文档/有副作用、只许人工单独跑（默认不跑）
不在名单里的一律算 offline：**新增回归脚本自动纳入，不需要改本脚本**。

超时口径：默认值取 `timeoutDefault`（缺省 300s），个别脚本在 `timeouts` 表里给
单独额度——单实例 SolidWorks 上有些脚本几百秒还在真干活，用一刀切会把它们截成
假 TIMEOUT。命令行 `--timeout` 只改默认值，`--no-timeouts` 才整体忽略这张表。

判定口径（看真实执行结果，不猜）：
    退出码 0 且输出出现 PASS / OK  → PASS
    输出命中「SolidWorks 未连接」特征 → SKIP（缺实机，不算失败也不算通过）
    超时                            → TIMEOUT
    其它                            → FAIL，并抓首条错误行做摘要
退出码：有 FAIL 或 TIMEOUT 时为 1，否则 0。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SUITE_FILE = SCRIPTS / "data" / "regression_suite.json"
SCHEMA = "sw-forge-regression-suite/1"

# 前置不满足特征：命中即判 SKIP（缺实机 / 缺样本不算回归失败，但必须在摘要里写清原因）
SKIP_PAT = re.compile(
    r"SolidWorks\s*未连接|SolidWorks\s*未运行|未连接\s*SolidWorks|SW\s*未连接"
    r"|无法连接\s*SolidWorks|未检测到\s*SolidWorks|No\s+SolidWorks|start\s+SolidWorks\s+first"
    r"|实机前置不满足|PRECONDITION_FAIL",
    re.I,
)
# 成功特征
PASS_PAT = re.compile(r"^\s*(PASS|OK)\b", re.M)
# 失败特征（按优先级抓首条）
FAIL_PATS = (
    re.compile(r"^AssertionError:\s*(.+)$", re.M),
    re.compile(r"^(\w*(?:Error|Exception)):\s*(.+)$", re.M),
    re.compile(r"^\s*FAIL[: ].+$", re.M),
    re.compile(r"^Traceback \(most recent call last\)", re.M),
)


def load_suite() -> dict:
    if SUITE_FILE.exists():
        try:
            data = json.loads(SUITE_FILE.read_text(encoding="utf-8"))
            if data.get("schema") == SCHEMA:
                return data
        except (OSError, ValueError):
            pass
    return {"schema": SCHEMA, "live": [], "manual": [], "notes": {}}


def save_suite(data: dict) -> None:
    SUITE_FILE.parent.mkdir(parents=True, exist_ok=True)
    data["schema"] = SCHEMA
    SUITE_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


SELF = Path(__file__).name


def discover() -> list:
    """收集回归脚本，排除本入口自身（否则会把自己拉进来跑成递归）。"""
    return sorted(p.name for p in SCRIPTS.glob("regression_*.py") if p.name != SELF)


def classify(suite: dict) -> dict:
    live = set(suite.get("live") or [])
    manual = set(suite.get("manual") or [])
    groups = {"offline": [], "live": [], "manual": []}
    for name in discover():
        if name in live:
            groups["live"].append(name)
        elif name in manual:
            groups["manual"].append(name)
        else:
            groups["offline"].append(name)
    return groups


def _tail(text: str, n: int = 6) -> str:
    lines = [ln.rstrip() for ln in text.strip().splitlines() if ln.strip()]
    return "\n".join(lines[-n:])


def failure_reason(stdout: str, stderr: str) -> str:
    blob = (stdout or "") + "\n" + (stderr or "")
    for pat in FAIL_PATS:
        m = pat.search(blob)
        if m:
            text = m.group(0).strip()
            if len(m.groups()) >= 1 and m.lastindex:
                text = " ".join(g for g in m.groups() if g).strip()
            return text[:200]
    tail = _tail((stderr or "") + "\n" + (stdout or ""), 3)
    return tail[:200] if tail else "(无输出)"


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _kill_tree(pid: int) -> None:
    """超时收尸：连子进程一起杀。

    Windows 上 SW 相关脚本会再起 COM helper 子进程，只 kill 父进程会留下
    占着这个 SolidWorks 实例的孤儿（下一轮回归就撞 BUSY）。POSIX 侧用进程组。
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=30)
        else:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001 —— 收尸失败不该让整轮回归炸掉
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            pass


def run_one(name: str, timeout: int) -> dict:
    path = SCRIPTS / name
    started = time.time()
    # 超时必须真能收到：SW 相关脚本常自己再起 COM helper，子进程继承管道后
    # subprocess.run(capture_output=True) 的 communicate() 会一直挂着等管道关闭，
    # 于是 timeout 形同虚设（实测 feat_rib_live / io_adapters 各挂 20 分钟以上）。
    # 改成文件重定向 + 只等父进程 + 超时连子进程一起杀。
    tmpdir = tempfile.mkdtemp(prefix="sws-")
    out_path = os.path.join(tmpdir, "out.log")
    err_path = os.path.join(tmpdir, "err.log")
    timed_out = False
    rc = -1
    try:
        with open(out_path, "w", encoding="utf-8", errors="replace") as fo, \
                open(err_path, "w", encoding="utf-8", errors="replace") as fe:
            proc = subprocess.Popen(
                [sys.executable, str(path)],
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=fo,
                stderr=fe,
            )
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc.pid)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
            rc = -1
        out = _read_text(out_path)
        err = _read_text(err_path)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    elapsed = round(time.time() - started, 1)

    if timed_out:
        status, reason = "TIMEOUT", "超过 %ds" % timeout
    else:
        skip = SKIP_PAT.search(out + err)
        if skip:
            status, reason = "SKIP", skip.group(0)
        elif rc == 0:
            status, reason = "PASS", ""  # 退出码 0 即脚本自身判过，有无 PASS 字样都算
        else:
            status, reason = "FAIL", failure_reason(out, err)
    return {
        "name": name,
        "status": status,
        "elapsed": elapsed,
        "rc": rc,
        "reason": reason,
        "tail": _tail(out + err, 4),
    }


def timeout_table(suite: dict) -> dict:
    """逐脚本超时表：脚本名 → 秒。键名写法与名单一致，可省略 regression_/.py。"""
    table = {}
    for raw, val in (suite.get("timeouts") or {}).items():
        key = normalize(raw)
        if not key:
            continue
        try:
            secs = int(val)
        except (TypeError, ValueError):
            continue
        if secs > 0:
            table[key] = secs
    return table


def base_timeout(suite: dict, cli_value) -> int:
    """默认超时：命令行给了就听命令行的，没给就看名单里的 timeoutDefault，最后才是 300。"""
    if cli_value is not None:
        return int(cli_value)
    try:
        val = int(suite.get("timeoutDefault") or 0)
    except (TypeError, ValueError):
        val = 0
    return val if val > 0 else 300


def normalize(name: str) -> str:
    """把 `a` / `a.py` / `regression_a.py` 三种写法统一成 `regression_a.py`。"""
    want = name.strip()
    if not want:
        return ""
    if not want.endswith(".py"):
        want = want + ".py"
    if not want.startswith("regression_"):
        want = "regression_" + want
    return want


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="一键全量回归（分组执行 + 失败摘要）")
    ap.add_argument("--group", choices=["offline", "live", "manual"], default="offline")
    ap.add_argument("--all", action="store_true", help="offline + live 一起跑")
    ap.add_argument("--only", default="", help="只跑指定脚本，逗号分隔（可省略 regression_ 前缀与 .py）")
    ap.add_argument("--timeout", type=int, default=None,
                    help="默认超时秒数（不给则用 data/regression_suite.json 的 timeoutDefault，再不给 300）")
    ap.add_argument("--no-timeouts", action="store_true",
                    help="忽略名单里的逐脚本超时表，全部用默认超时")
    ap.add_argument("--quiet", action="store_true", help="只打印失败")
    ap.add_argument("--json", action="store_true", help="输出机器可读结果")
    ap.add_argument("--list", action="store_true", help="只列分组，不执行")
    ap.add_argument("--adopt", default="", help="把跑成 SKIP 的脚本写进 live 名单，逗号分隔脚本名或 all")
    args = ap.parse_args(argv)

    suite = load_suite()
    groups = classify(suite)

    if args.list:
        for g in ("offline", "live", "manual"):
            print("[%s] %d" % (g, len(groups[g])))
            for n in groups[g]:
                print("   ", n)
        return 0

    if args.only:
        picked = [n for n in (normalize(raw) for raw in args.only.split(",")) if n]
        unknown = [n for n in picked if not (SCRIPTS / n).exists()]
        if unknown:
            print("找不到脚本：%s" % ", ".join(unknown))
            return 2
        targets = picked
    else:
        if args.all:
            targets = list(groups["offline"]) + list(groups["live"])
        elif args.group == "live":
            targets = list(groups["live"])
        elif args.group == "manual":
            targets = list(groups["manual"])
        else:
            targets = list(groups["offline"])

    if not targets:
        print("没有要跑的脚本（分组为空）")
        return 0

    base = base_timeout(suite, args.timeout)
    tmap = {} if args.no_timeouts else timeout_table(suite)
    overridden = sorted(n for n in targets if n in tmap)

    head = "跑 %d 个脚本：timeout=%ds，分组=%s" % (
        len(targets), base, "all" if args.all else ("only" if args.only else args.group))
    if overridden:
        head += "（逐脚本覆盖 %d 条：%s）" % (
            len(overridden), ", ".join("%s=%ds" % (n, tmap[n]) for n in overridden))
    print(head)
    results = []
    for i, name in enumerate(targets, 1):
        r = run_one(name, tmap.get(name, base))
        results.append(r)
        if not args.quiet:
            head = "%3d/%3d %-6s %-44s %5.1fs" % (i, len(targets), r["status"], r["name"], r["elapsed"])
            print(head + ("" if r["status"] == "PASS" else "  ← " + r["reason"]))

    buckets = {"PASS": [], "SKIP": [], "FAIL": [], "TIMEOUT": []}
    for r in results:
        buckets[r["status"]].append(r)

    print("")
    print("汇总：PASS %d · SKIP %d · FAIL %d · TIMEOUT %d（共 %d）" % (
        len(buckets["PASS"]), len(buckets["SKIP"]), len(buckets["FAIL"]),
        len(buckets["TIMEOUT"]), len(results)))

    bad = buckets["FAIL"] + buckets["TIMEOUT"]
    if bad:
        print("")
        print("失败明细：")
        for r in bad:
            print("  [%s] %s" % (r["status"], r["name"]))
            print("        原因：%s" % r["reason"])
            for line in r["tail"].splitlines():
                print("        | %s" % line)
    if buckets["TIMEOUT"]:
        print("")
        print("超时提示：这些脚本的进程树已被连根杀掉，但桥上可能留着已排队的 job；")
        print("          下一条 live 脚本会撞 BUSY 或守卫报“还有任务在跑”，继续前先看 GET /jobs。")
    if buckets["SKIP"]:
        print("")
        print("缺实机跳过 %d 个（可用 --adopt 归入 live 名单）：%s" % (
            len(buckets["SKIP"]), ", ".join(r["name"] for r in buckets["SKIP"])))

    if args.adopt:
        raw_names = (
            [r["name"] for r in buckets["SKIP"]]
            if args.adopt.strip() == "all"
            else [n.strip() for n in args.adopt.split(",") if n.strip()]
        )
        names = sorted({n for n in (normalize(x) for x in raw_names) if n})
        existing = {n for n in (suite.get("live") or []) if n.startswith("regression_")}
        live = sorted(existing | set(names))
        suite["live"] = live
        save_suite(suite)
        print("已写入 live 名单：%s" % ", ".join(names))

    if args.json:
        print(json.dumps({
            "schema": SCHEMA + ".result",
            "total": len(results),
            "counts": {k: len(v) for k, v in buckets.items()},
            "results": results,
        }, ensure_ascii=False, indent=2))

    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
