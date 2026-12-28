# -*- coding: utf-8 -*-
"""真机验收证据包生成器（T35，零 COM，纯读 run 日志 + 盘上文件）。

把一次实机验收里**能机读**的证据自动填进验收记录骨架：
  - session 头：桥 pid / python / 契约版本 / op 数 / 运行目录；
  - op 统计：总数、失败数、失败码分布、耗时；
  - 交付回执：成功 save/export 的 path / bytes / receipt.sha256，并对盘上文件**重算 sha256** 比对
    （一致 / SHA_MISMATCH / FILE_MISSING，后者是 T32「新鲜度」同源检查）；
  - verify_delivery / journal_mark / 文档清单（标题、路径、末态 dirty、实体数）。
判断类字段（验收人、结论、task/acceptance status）统一留 `TODO`，不猜。

    D:\\Python\\python.exe scripts\\evidence_pack.py --run-log latest
    D:\\Python\\python.exe scripts\\evidence_pack.py --run-log <run-*.jsonl> --sw-version "SW2025 SP5.0" --out work\\reports\\ACC-xxx.md
    D:\\Python\\python.exe scripts\\evidence_pack.py --check      # 离线自检（3 夹具，不连 SW）
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCHEMA = "sw-forge.acceptance-evidence.v1"
REPO = Path(__file__).resolve().parents[1]
TODO = "TODO"


# ---------------------------------------------------------------- work 目录

def work_dir() -> Path:
    env = os.environ.get("SW_FORGE_WORK")
    if env and Path(env).is_dir():
        return Path(env)
    for c in (Path(r"E:\SW Forge\work"), Path(os.environ.get("LOCALAPPDATA", "")) / "sw-forge" / "work"):
        try:
            if c.is_dir():
                return c
        except OSError:
            pass
    return Path(os.environ.get("LOCALAPPDATA", ".")) / "sw-forge" / "work"


def latest_run_log(wdir: Path) -> Path | None:
    files = sorted(glob.glob(str(wdir / "logs" / "run-*.jsonl")), key=lambda p: os.path.getmtime(p))
    return Path(files[-1]) if files else None


# ---------------------------------------------------------------- 读日志

def read_run_log(path: Path) -> dict:
    """把 run jsonl 拆成 {session, ops[], marks[]}。坏行跳过并计数。"""
    session, ops, marks, bad = None, [], [], 0
    step_count = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            kind = row.get("kind")
            if kind == "session" and session is None:
                session = row
            elif kind == "op":
                ops.append(row)
            elif kind == "mark":
                marks.append(row)
            elif kind == "step":
                step_count += 1
    return {"session": session or {}, "ops": ops, "marks": marks, "stepCount": step_count, "badLines": bad}


def receipt_rows(ops: list) -> dict:
    """每个文档最后一次成功 save/export 的回执。"""
    out: dict[str, dict] = {}
    for row in ops:
        if row.get("op") not in ("save", "export") or not row.get("ok"):
            continue
        res = row.get("res") or {}
        doc = (row.get("doc") or {})
        path = res.get("path") or doc.get("path") or (row.get("args") or {}).get("doc")
        if not path:
            continue
        rec = res.get("receipt") or {}
        out[str(path)] = {
            "op": row.get("op"),
            "seq": row.get("seq"),
            "t": row.get("t"),
            "bytes": res.get("bytes", rec.get("size")),
            "sha256": rec.get("sha256"),
            "mtime": rec.get("mtime"),
        }
    return out


def sha256_of(path: str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def verify_receipts(recs: dict) -> list:
    """回执 vs 盘上文件三态：MATCH / SHA_MISMATCH / FILE_MISSING / NO_RECEIPT_SHA。"""
    rows = []
    for path, rec in recs.items():
        cur = sha256_of(path)
        if cur is None:
            verdict = "FILE_MISSING"
        elif not rec.get("sha256"):
            verdict = "NO_RECEIPT_SHA"
        elif cur.lower() == str(rec["sha256"]).lower():
            verdict = "MATCH"
        else:
            verdict = "SHA_MISMATCH"
        rows.append({"path": path, **rec, "diskSha256": cur, "verdict": verdict})
    return rows


# ---------------------------------------------------------------- 汇总

def summarize(run: dict) -> dict:
    ops = run["ops"]
    codes: dict[str, int] = {}
    fails = []
    total_ms = 0
    for row in ops:
        total_ms += int(row.get("ms") or 0)
        if row.get("ok") is False:
            code = row.get("code") or "UNKNOWN"
            codes[code] = codes.get(code, 0) + 1
            fails.append({"seq": row.get("seq"), "op": row.get("op"), "code": code,
                          "t": row.get("t"), "msg": (row.get("msg") or "")[:160]})
    docs = {}
    for row in ops:
        doc = row.get("doc") or {}
        path = doc.get("path")
        if path:
            docs[path] = {"title": doc.get("title"), "path": path,
                          "dirty": doc.get("dirty"), "solids": doc.get("solids"),
                          "lastSeen": row.get("t"), "lastOp": row.get("op")}
    vd = [r for r in ops if r.get("op") == "verify_delivery"]
    return {
        "opCount": len(ops),
        "failCount": len(fails),
        "failCodes": codes,
        "failures": fails,
        "totalMs": total_ms,
        "stepCount": run["stepCount"],
        "badLines": run["badLines"],
        "markCount": len(run["marks"]),
        "docs": sorted(docs.values(), key=lambda d: d["lastSeen"] or ""),
        "verifyDelivery": {
            "count": len(vd),
            "lastOk": (vd[-1].get("ok") if vd else None),
            "lastCode": (vd[-1].get("code") if vd else None),
            "lastSeq": (vd[-1].get("seq") if vd else None),
        },
        "firstT": (ops[0].get("t") if ops else None),
        "lastT": (ops[-1].get("t") if ops else None),
        "marks": [{"t": m.get("t"), "note": m.get("note")} for m in run["marks"]],
    }


def head_hash() -> str:
    try:
        out = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=20)
        return (out.stdout or "").strip() or TODO
    except Exception:
        return TODO


def rounds_from_marks(run: dict) -> list:
    """按 journal_mark 切轮次：mark 之前的 op 归上一轮。"""
    rounds = []
    marks = sorted([m for m in run["marks"] if m.get("seq")], key=lambda m: m["seq"])
    if not marks:
        return []
    bounds = [0] + [m["seq"] for m in marks] + [10 ** 9]
    labels = [{"note": "（开工前）", "t": None}] + marks
    for i, lab in enumerate(labels):
        lo, hi = bounds[i], bounds[i + 1]
        seg = [r for r in run["ops"] if lo <= int(r.get("seq") or 0) < hi]
        if not seg and i > 0:
            continue
        rounds.append({
            "mark": lab.get("note") or "",
            "t": lab.get("t"),
            "ops": len(seg),
            "fails": sum(1 for r in seg if r.get("ok") is False),
            "docs": sorted({str((r.get("doc") or {}).get("path")) for r in seg if (r.get("doc") or {}).get("path")}),
        })
    return rounds


# ---------------------------------------------------------------- 渲染

def render(ev: dict) -> str:
    s, summ = ev["run"], ev["summary"]
    L = []
    A = L.append
    A(f"# 真机验收记录 {ev['recordId']}")
    A("")
    A(f"> 由 `scripts/evidence_pack.py` 于 {ev['generatedAt']} 从 `{ev['runLog']}` 自动生成（零 COM）。")
    A("> **机读字段已填，判断类字段一律 `TODO`**：不许把 `task_status` 与 `acceptance_status` 互相冒充。")
    A("")
    A("## 0. 状态口径")
    A("")
    A("| 字段 | 值 |")
    A("|---|---|")
    A(f"| `task_status` | `{TODO}`（completed / blocked / failed / cancelled；人工复核未清写 blocked） |")
    A(f"| `acceptance_status` | `{TODO}`（passed / failed / partial / not_run） |")
    A(f"| `manual_review_required` | `{TODO}` |")
    A("")
    A("## 1. 基本信息")
    A("")
    A("| 项 | 值 |")
    A("|---|---|")
    A(f"| 记录编号 | `{ev['recordId']}` |")
    A(f"| 关联优化项 / 任务 | {ev['item'] or TODO} |")
    A(f"| 验收人 | {TODO} |")
    A(f"| 开始 / 结束时间 | {summ['firstT'] or TODO} / {summ['lastT'] or TODO} |")
    A(f"| 提交哈希（E 源码仓） | `{ev['head']}` |")
    A(f"| 运行副本版本 / 同步状态 | {ev['runtime'] or TODO} |")
    A(f"| 脚本 / 工具版本 | 契约 `{s.get('version') or TODO}` · op `{s.get('ops') if s.get('ops') is not None else TODO}` 个 |")
    A("")
    A("## 2. 环境快照")
    A("")
    A("| 项 | 值 |")
    A("|---|---|")
    A(f"| SolidWorks 版本 / SP / build | {ev['swVersion'] or TODO} |")
    A(f"| Python 版本 / 路径 | `{s.get('python') or TODO}` |")
    A("| 操作系统 | " + ev["osName"] + " |")
    A(f"| SW 桥 pid / opDir | `{s.get('pid')}` / `{s.get('cwd') or ''}` |")
    A(f"| 卡闸 / 权限模式 | {TODO} |")
    A(f"| 其他环境声明 | {TODO} |")
    A("")
    A("## 3. 前置检查")
    A("")
    A("- [ ] 无其他 SolidWorks 进程（附 `Get-Process SLDWORKS` 快照）")
    A("- [ ] 输出目录为本轮唯一新建、执行前不存在")
    A(f"- [ ] 已登记本轮自有文档清单（下表 {len(summ['docs'])} 项，来自 run 日志）")
    A("- [ ] 已记录本轮不触碰的既有文档/进程")
    A("- [ ] 无全局 `CloseAll`、无强杀未知进程计划")
    A("")
    A("| 项 | 值 |")
    A("|---|---|")
    A(f"| 输出目录（执行前不存在） | {ev['outDir'] or TODO} |")
    A(f"| run 日志路径 | `{ev['runLog']}` |")
    A(f"| SW 桥 pid（session 头） | `{s.get('pid')}` |")
    A("")
    A("**本轮文档清单（自动提取，末态来自日志最后一条）**")
    A("")
    A("| 文档标题 | 路径 | 末态 dirty | 实体数 | 最后 op |")
    A("|---|---|---|---|---|")
    for d in summ["docs"]:
        A(f"| {d['title'] or ''} | `{d['path']}` | {d['dirty']} | {d['solids']} | {d['lastOp']} |")
    if not summ["docs"]:
        A(f"| {TODO} | {TODO} | | | |")
    A("")
    A(f"## 4. 每轮执行记录（自动切分：journal_mark 共 {summ['markCount']} 条）")
    A("")
    A(f"run 总计 **{summ['opCount']} op / {summ['failCount']} 失败 / {summ['totalMs']} ms**"
      f"（`step` 记录 {summ['stepCount']} 条，坏行 {summ['badLines']} 条）。")
    A("")
    A("| 轮次 | mark / 时间 | op | 失败 | 涉及文档 | 预期 | 实际 | 结论 |")
    A("|---|---|---|---|---|---|---|---|")
    rounds = ev["rounds"]
    if rounds:
        for i, r in enumerate(rounds, 1):
            docs = "<br>".join(f"`{os.path.basename(x)}`" for x in r["docs"][:4]) or "—"
            A(f"| R{i} | {r['mark']} / {r['t'] or '—'} | {r['ops']} | {r['fails']} | {docs} | {TODO} | {TODO} | {TODO} |")
    else:
        A(f"| R1 | 无 journal_mark，整段按一轮 | {summ['opCount']} | {summ['failCount']} | — | {TODO} | {TODO} | {TODO} |")
    A("")
    if summ["failures"]:
        A("**失败明细（失败轮必须保留，不许只留成功轮）**")
        A("")
        A("| seq | op | code | 时间 | msg 摘要 |")
        A("|---|---|---|---|---|")
        for f in summ["failures"][:40]:
            A(f"| {f['seq']} | {f['op']} | `{f['code']}` | {f['t']} | {(f['msg'] or '').replace('|', '/')} |")
        if len(summ["failures"]) > 40:
            A(f"| … | | | | 另有 {len(summ['failures']) - 40} 条见 run 日志 |")
        A("")
    A("失败码分布：" + ("、".join(f"`{k}`×{v}" for k, v in sorted(summ["failCodes"].items(), key=lambda kv: -kv[1])) or "无"))
    A("")
    A("## 5. Artifact Ledger（T32）")
    A("")
    A(f"- 执行前后 baseline/current、`diff_artifacts` verdict：{TODO}")
    A(f"- 期望交付物清单（path / kind）：{TODO}")
    A("")
    A("## 6. 清理与失败保留")
    A("")
    A("- [ ] 只关闭本轮登记文档；不调用全局 CloseAll")
    A("- [ ] 不猜进程所有权、不强杀未知 SW/桥进程")
    A("- [ ] 核验清理后无残留窗口/进程（附快照）")
    A("- [ ] 失败轮保留 run 日志、回执与 sha256、截图/STEP、Ledger 快照、错误原文")
    A("")
    A(f"清理动作 / 清理后残留检查 / 失败保留路径：{TODO}")
    A("")
    A("## 7. 结论")
    A("")
    A("| 项 | 值 |")
    A("|---|---|")
    A(f"| `task_status` | {TODO} |")
    A(f"| `acceptance_status` | {TODO} |")
    A(f"| `manual_review_required` | {TODO} |")
    A(f"| 阻断项 / 警告 / 后续动作 | {TODO} |")
    A(f"| 记录人 / 复核人 | {TODO} |")
    A("")
    A("## 8. 接入离线评测汇总（T35）")
    A("")
    A("补用例 JSON 后跑：`D:\\Python\\python.exe scripts\\regression_eval_summary.py --input <cases.json> --output <report.json>`")
    A(f"- `verify_delivery` 出现次数：{summ['verifyDelivery']['count']}，最后一次 ok=`{summ['verifyDelivery']['lastOk']}`"
      f"、code=`{summ['verifyDelivery']['lastCode']}`；缺一次就补一次，别用旧回执冒充。")
    A("")
    A("## 9. 证据索引（自动重算 sha256）")
    A("")
    A("| 证据 | 路径 | 回执 sha256 | 盘上 sha256 | 判定 |")
    A("|---|---|---|---|---|")
    for r in ev["receipts"]:
        A(f"| {r['op']}#{r['seq']} | `{r['path']}` | `{(r['sha256'] or '—')[:16]}` | `{(r['diskSha256'] or '—')[:16]}` | `{r['verdict']}` |")
    if not ev["receipts"]:
        A(f"| {TODO} | 本轮无成功 save/export 回执 | — | — | `NO_RECEIPT` |")
    A(f"| run 日志 | `{ev['runLog']}` | — | — | 存在 |")
    A("")
    return "\n".join(L)


# ---------------------------------------------------------------- 自检

def _fake_run(dirpath: Path, rows: list) -> Path:
    p = dirpath / "run-20260101-000000-12345.jsonl"
    with open(p, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return p


def _sess() -> dict:
    return {"kind": "session", "python": "3.12.10", "version": "0.2.6-beta.1", "ops": 143,
            "pid": 999, "cwd": "X", "run": "20260101-000000-12345", "seq": 1, "t": "2026-01-01 00:00:00.000"}


def check() -> int:
    """3 个夹具：全成功 / 含失败与无 mark / sha 被改动。不连 SW。"""
    ok = True

    def expect(cond, msg):
        nonlocal ok
        if not cond:
            ok = False
            print(f"  FAIL {msg}")
        else:
            print(f"  pass {msg}")

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        # 夹具 1：全成功 + 回执一致 + 有 mark
        doc1 = tdp / "a.SLDPRT"
        doc1.write_bytes(b"hello-evidence-1")
        sha1 = sha256_of(str(doc1))
        rows1 = [
            _sess(),
            {"kind": "mark", "seq": 2, "note": "开工", "t": "2026-01-01 00:00:10", "run": "r"},
            {"kind": "op", "seq": 3, "op": "dev_new", "ok": True, "ms": 100, "res": {},
             "doc": {"title": "a.SLDPRT", "path": str(doc1), "dirty": True, "solids": 1},
             "t": "2026-01-01 00:00:11"},
            {"kind": "op", "seq": 4, "op": "save", "ok": True, "ms": 200,
             "res": {"path": str(doc1), "bytes": len(doc1.read_bytes()),
                     "receipt": {"sha256": sha1, "size": 15, "mtime": 1}},
             "doc": {"title": "a.SLDPRT", "path": str(doc1), "dirty": False, "solids": 1},
             "t": "2026-01-01 00:00:12"},
            {"kind": "op", "seq": 5, "op": "verify_delivery", "ok": True, "ms": 300, "res": {},
             "doc": {"title": "a.SLDPRT", "path": str(doc1), "dirty": False, "solids": 1},
             "t": "2026-01-01 00:00:22"},
        ]
        run1 = read_run_log(_fake_run(tdp, rows1))
        s1 = summarize(run1)
        r1 = verify_receipts(receipt_rows(run1["ops"]))
        expect(s1["opCount"] == 3 and s1["failCount"] == 0, "夹具1 op=3/失败=0")
        expect(s1["verifyDelivery"]["lastOk"] is True, "夹具1 verify_delivery 末次 ok")
        expect(len(r1) == 1 and r1[0]["verdict"] == "MATCH", "夹具1 回执 sha 与盘上一致")
        expect(len(rounds_from_marks(run1)) == 2, "夹具1 按 mark 切出 2 轮")

        # 夹具 2：有失败 + 无 mark + 坏行 + 文件被改（sha 不符）
        doc2 = tdp / "b.SLDPRT"
        doc2.write_bytes(b"changed-after-save")
        rows2 = [
            _sess(),
            {"kind": "op", "seq": 2, "op": "build", "ok": False, "ms": 50,
             "code": "BUILD_FAILED", "msg": "TypeError: bad", "res": {},
             "doc": {"title": "b.SLDPRT", "path": str(doc2), "dirty": True, "solids": 0},
             "t": "2026-01-01 00:01:00"},
            {"kind": "op", "seq": 3, "op": "save", "ok": True, "ms": 90,
             "res": {"path": str(doc2), "bytes": 10,
                     "receipt": {"sha256": "0" * 64, "size": 10}},
             "doc": {"title": "b.SLDPRT", "path": str(doc2), "dirty": False, "solids": 0},
             "t": "2026-01-01 00:01:05"},
            {"kind": "op", "seq": 4, "op": "export", "ok": True, "ms": 30,
             "res": {"path": str(tdp / "gone.step"), "bytes": 5, "receipt": {"sha256": "a" * 64}}},
        ]
        p2 = _fake_run(tdp, rows2)
        with open(p2, "a", encoding="utf-8") as fh:
            fh.write("{not json\n")
        run2 = read_run_log(p2)
        s2 = summarize(run2)
        r2 = {x["path"]: x["verdict"] for x in verify_receipts(receipt_rows(run2["ops"]))}
        expect(s2["failCount"] == 1 and s2["failCodes"].get("BUILD_FAILED") == 1, "夹具2 失败码统计")
        expect(s2["badLines"] == 1, "夹具2 坏行被跳过并计数")
        expect(r2.get(str(doc2)) == "SHA_MISMATCH", "夹具2 盘上文件改动判 SHA_MISMATCH")
        expect(r2.get(str(tdp / "gone.step")) == "FILE_MISSING", "夹具2 文件缺失判 FILE_MISSING")
        expect(rounds_from_marks(run2) == [], "夹具2 无 mark 返回空（渲染兜整段）")

        # 夹具 3：渲染不漏判断类字段，且必须留 TODO
        run3 = run1
        ev = {
            "schema": SCHEMA, "recordId": "ACC-20260101-01", "item": None, "outDir": None,
            "runLog": str(tdp / "run.jsonl"), "swVersion": None, "runtime": None,
            "osName": "Windows", "head": "abcdef1", "generatedAt": "2026-01-01 00:00",
            "run": run3["session"], "summary": summarize(run3),
            "receipts": verify_receipts(receipt_rows(run3["ops"])),
            "rounds": rounds_from_marks(run3),
        }
        md = render(ev)
        expect(md.count("TODO") >= 10, "夹具3 判断类字段留 TODO")
        expect("`task_status`" in md and "`acceptance_status`" in md, "夹具3 三态口径齐")
        expect("MATCH" in md, "夹具3 证据索引带判定")
    print("ALL PASS" if ok else "HAS FAILURES")
    return 0 if ok else 1


# ---------------------------------------------------------------- 主流程

def main() -> int:
    ap = argparse.ArgumentParser(description="真机验收证据包生成器（零 COM）")
    ap.add_argument("--run-log", default="latest", help="run-*.jsonl 路径，或 latest 取最新")
    ap.add_argument("--record-id", default=None, help="记录编号，默认 ACC-<run 日期>-<run 末段>")
    ap.add_argument("--item", default=None, help="关联优化项，如 T13/T30")
    ap.add_argument("--sw-version", default=None, help="SolidWorks 版本/SP，如 'SW2025 SP5.0'")
    ap.add_argument("--runtime", default=None, help="运行副本版本/同步状态")
    ap.add_argument("--out-dir", default=None, help="验收输出目录（执行前不存在）")
    ap.add_argument("--out", default=None, help="md 输出路径，默认 work\\reports\\<record-id>.md")
    ap.add_argument("--json", dest="json_out", default=None, help="JSON 输出路径")
    ap.add_argument("--check", action="store_true", help="离线自检")
    args = ap.parse_args()

    if args.check:
        return check()

    wdir = work_dir()
    if args.run_log == "latest":
        p = latest_run_log(wdir)
        if not p:
            print("找不到 run 日志（--run-log latest）")
            return 2
    else:
        p = Path(args.run_log)
    if not p.is_file():
        print(f"run 日志不存在：{p}")
        return 2

    run = read_run_log(p)
    summ = summarize(run)
    recs = receipt_rows(run["ops"])
    m = re.search(r"run-(\d{8})-(\d{6})-(\d+)", p.name)
    record_id = args.record_id or (f"ACC-{m.group(1)}-{m.group(3)}" if m else f"ACC-{time.strftime('%Y%m%d')}-01")
    ev = {
        "schema": SCHEMA,
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "recordId": record_id,
        "item": args.item,
        "runLog": str(p),
        "swVersion": args.sw_version,
        "runtime": args.runtime,
        "outDir": args.out_dir,
        "osName": f"{os.name} {sys.platform}",
        "head": head_hash(),
        "run": run["session"],
        "summary": summ,
        "receipts": verify_receipts(recs),
        "rounds": rounds_from_marks(run),
    }
    md = render(ev)
    out = Path(args.out) if args.out else (wdir / "reports" / f"{record_id}.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    jout = Path(args.json_out) if args.json_out else out.with_suffix(".json")
    jout.write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")

    bad = [r for r in ev["receipts"] if r["verdict"] != "MATCH"]
    print(f"记录：{record_id}")
    print(f"run：{summ['opCount']} op / {summ['failCount']} 失败 / {summ['totalMs']} ms"
          f" · verify_delivery {summ['verifyDelivery']['count']} 次（末次 ok={summ['verifyDelivery']['lastOk']}）")
    print(f"回执核验：{len(ev['receipts'])} 条，异常 {len(bad)} 条" + (f" → {[r['verdict'] for r in bad]}" if bad else ""))
    print(f"待填 TODO：{md.count('TODO')} 处（判断类字段，脚本不猜）")
    print(f"表格已写入：{out}")
    print(f"JSON 已写入：{jout}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
