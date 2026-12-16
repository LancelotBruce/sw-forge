# -*- coding: utf-8 -*-
"""
回放：录制下来的流水账怎么读出来。

  journal       读一个 run 的时间线（可按 tail / since / 只看某个 op 收窄），
                同时给出按"段落"汇总的结果（每一轮新建到关闭做了多少事）
  journal_mark  在当前 run 里打一个人工标记（"从这里开始做杯子"）

录制本身不在这里：它钉在 forge_server 的 op 派发点上（py/recorder.py），
所以哪怕 agent 忘了开录，流水账也在。这两个 op 只负责"事后看"。

为什么不把读法做成一条命令完事：回放有两种问法——
  · "刚才这几步干了什么" → 时间线，按条读；
  · "这一轮建了几个件、几步、存哪了、关了没" → 段落汇总。
两种口径差得远，硬塞进一个字段会让模型每次都得自己剥。
"""

import glob
import json
import os

import recorder
from sw_forge_runtime import _need


OPS = {}


def op(func):
    OPS[func.__name__] = func
    return func


def _empty_run_payload(args, error: str):
    """没录制文件时的回包：不抛错，让模型知道"还没记录"而不是"工具坏了"。"""
    return {
        "ok": True,
        "run": "",
        "path": "",
        "bytes": 0,
        "total": 0,
        "records": [],
        "summary": {"segments": [], "records": 0},
        "runs": [],
        "notes": [error],
        "logDir": recorder.log_dir(),
        "enabled": recorder.enabled(),
    }


def _int_or(value, default: int) -> int:
    """journal 的数值参数：模型偶尔传字符串/空值/乱填，一律回落默认，不让读日志本身报错。"""
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _events_dir() -> str:
    raw = str(os.environ.get("SW_BRIDGE_EVENT_DIR", "")).strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else recorder.log_dir()


def _bridge_events(args):
    """桥层事件（swd daemon 写的 logs/bridge-events-*.jsonl）：提交/结束/BUSY/pending/
    reload/看门狗/子进程启停。只读、不归录制管，所以不受 SW_FORGE_LOG=0 影响。"""
    tail = max(0, _int_or(args.get("tail"), 40))
    kind = args.get("kind") if isinstance(args.get("kind"), str) else ""
    day = args.get("day") if isinstance(args.get("day"), str) else ""
    kind, day = kind.strip(), day.strip()
    kinds = {k.strip() for k in kind.split(",") if k.strip()}
    folder = _events_dir()
    if day:
        files = [os.path.join(folder, "bridge-events-%s.jsonl" % day)]
    else:
        files = sorted(glob.glob(os.path.join(folder, "bridge-events-*.jsonl")))[-7:]
    files = [f for f in files if os.path.isfile(f)]
    total, matched, records = 0, 0, []
    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue          # 半行/坏行跳过，和流水账一个口径
                    if not isinstance(rec, dict):
                        continue
                    total += 1
                    if kinds and rec.get("kind") not in kinds:
                        continue
                    matched += 1
                    records.append(rec)
        except OSError:
            continue
    for i, r in enumerate(records, 1):
        r["seq"] = i
    if tail > 0:
        records = records[-tail:]
    notes = []
    if not files:
        notes.append("还没有桥层事件文件（%s）——桥守护进程需是带事件落盘的新版本" % folder)
    return {"ok": True, "source": "bridge", "dir": folder, "files": len(files),
            "total": total, "matched": matched, "records": records, "notes": notes}


@op
def journal(args):
    """读流水账。默认给最近一个 run 的最后 40 条；source=bridge 读桥层事件。"""
    if str(args.get("source") or "").strip().lower() == "bridge":
        return _bridge_events(args)
    tail = max(0, _int_or(args.get("tail"), 40))
    since = max(0, _int_or(args.get("since"), 0))
    only = str(args.get("only") or "").strip()
    run = str(args.get("run") or "").strip()

    if not recorder.enabled():
        return _empty_run_payload(args, "录制被关了（环境变量 SW_FORGE_LOG=0）")
    try:
        data = recorder.read(run=run, tail=tail, since=since, only=only)
    except recorder.IOException as exc:
        return _empty_run_payload(args, str(exc))
    data["logDir"] = recorder.log_dir()
    data["enabled"] = True
    return data


@op
def journal_mark(args):
    """在流水账里插一条标记，方便之后回看"这一段是在干什么"。"""
    note = str(_need(args, "note")).strip()
    if not recorder.enabled():
        return {"ok": True, "enabled": False, "notes": ["录制被关了（SW_FORGE_LOG=0），标记没落地"]}
    result = recorder.record_mark(note, {"op": "journal_mark"})
    result["enabled"] = True
    result["logDir"] = recorder.log_dir()
    return result
