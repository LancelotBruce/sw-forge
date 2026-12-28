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

import datetime
import glob
import json
import os

import paths
import recorder
from sw_forge_runtime import _need


OPS = {}
_GUARD_CODES = {
    "DOC_REQUIRED", "DOC_AMBIGUOUS", "USER_DOC_UNCONFIRMED",
    "SW_INSTANCE_MISMATCH", "SW_DOCUMENT_STATE_UNAVAILABLE",
}
_BRIDGE_ISSUE_KINDS = {
    "busy", "pending", "timeout", "bad_request", "reload_denied", "stalled",
}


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


def _parse_ts(value, fallback=0.0):
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return float(fallback or 0.0)
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.datetime.fromisoformat(text.replace("T", " ")).timestamp()
    except ValueError:
        return float(fallback or 0.0)


def _iter_jsonl(path, max_bytes=4 * 1024 * 1024):
    """只读逐行 JSONL；超大文件只读尾部，坏行跳过。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    try:
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec
    except OSError:
        return


def _clip_message(value, limit=300):
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _faults(args):
    """只读故障诊断：汇总近期失败 op / 构建步骤 / 桥异常 / 弹窗提示音告警。"""
    now = datetime.datetime.now().timestamp()
    hours = _int_or(args.get("hours"), 24)
    if hours <= 0:
        hours = 24
    hours = min(hours, 24 * 30)
    tail = max(1, min(_int_or(args.get("tail"), 20), 200))
    max_runs = max(1, min(_int_or(args.get("runs"), 30), 200))
    op_filter = str(args.get("op") or "").strip().lower()
    code_filter = str(args.get("code") or "").strip().upper()
    cutoff = now - hours * 3600.0
    folder = _events_dir()
    notes = []
    if not os.path.isdir(folder):
        return {
            "ok": True, "source": "faults", "readOnly": True,
            "generatedAt": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "logDir": folder, "window": {"hours": hours}, "summary": {},
            "failures": [], "stepFailures": [], "bridgeIssues": [],
            "recentAlerts": [], "dock": {"available": False}, "notes": ["日志目录不存在：" + folder],
        }

    runs = []
    try:
        runs = [os.path.join(folder, n) for n in os.listdir(folder)
                if n.startswith("run-") and n.endswith(".jsonl")]
    except OSError:
        runs = []
    runs.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    picked_runs = []
    for path in runs[:max_runs]:
        try:
            if os.path.getmtime(path) < cutoff - 3600:
                continue
        except OSError:
            continue
        picked_runs.append(path)

    op_calls = 0
    fail_total = 0
    guard_total = 0
    step_total = 0
    excluded_doc_tree = 0
    fail_by_op = {}
    fail_by_code = {}
    failures = []
    step_failures = []

    def bump(table, key, ts, extra):
        row = table.get(key)
        if row is None:
            row = {"count": 0, "lastTs": ts, "last": "", "code": "", "message": ""}
            table[key] = row
        row["count"] += 1
        if ts >= row.get("lastTs", 0):
            row["lastTs"] = ts
            row["last"] = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
            row["code"] = extra.get("code") or row.get("code") or ""
            row["message"] = extra.get("message") or row.get("message") or ""

    for path in picked_runs:
        run_name = os.path.splitext(os.path.basename(path))[0]
        try:
            file_mtime = os.path.getmtime(path)
        except OSError:
            file_mtime = now
        for rec in _iter_jsonl(path):
            kind = str(rec.get("kind") or "")
            if kind not in ("op", "step"):
                continue
            ts = _parse_ts(rec.get("t") or rec.get("ts"), file_mtime)
            if ts < cutoff:
                continue
            op = str(rec.get("op") or "")
            if op.lower() == "doc_tree":
                if kind == "op" and rec.get("ok") is not True:
                    excluded_doc_tree += 1
                continue
            if op_filter and op.lower() != op_filter:
                continue
            if kind == "op":
                op_calls += 1
            ok = rec.get("ok")
            if ok is True:
                continue
            code = str(rec.get("code") or "").strip().upper()
            if code_filter and code != code_filter:
                continue
            msg = _clip_message(rec.get("msg") or rec.get("message") or "")
            guard = code in _GUARD_CODES
            if kind == "op":
                if guard:
                    guard_total += 1
                else:
                    fail_total += 1
                item = {
                    "time": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
                    "ts": ts, "run": run_name, "op": op, "code": code or "OP_FAILED",
                    "guard": guard, "message": msg,
                }
                failures.append(item)
                bump(fail_by_op, op, ts, {"code": item["code"], "message": msg})
                bump(fail_by_code, item["code"], ts, {"message": msg})
            else:
                step_total += 1
                step = rec.get("step")
                if isinstance(step, dict):
                    step = step.get("op") or step.get("name") or json.dumps(step, ensure_ascii=False)
                item = {
                    "time": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
                    "ts": ts, "run": run_name, "op": op, "index": rec.get("i"),
                    "step": _clip_message(step, 120),
                    "feature": str(rec.get("feature") or ""),
                    "message": "构建步骤未落特征树",
                }
                step_failures.append(item)
                row = fail_by_op.get(op)
                if row is None:
                    row = {"count": 0, "lastTs": 0, "last": "", "code": "", "message": "",
                           "stepCount": 0}
                    fail_by_op[op] = row
                row["stepCount"] = int(row.get("stepCount") or 0) + 1
                if ts >= row.get("lastTs", 0):
                    row["lastTs"] = ts
                    row["last"] = item["time"]
                    row["message"] = row.get("message") or item["message"]

    failures.sort(key=lambda x: x.get("ts") or 0, reverse=True)
    step_failures.sort(key=lambda x: x.get("ts") or 0, reverse=True)
    by_op = []
    for op, row in fail_by_op.items():
        by_op.append({
            "op": op, "count": row["count"], "stepCount": int(row.get("stepCount") or 0),
            "last": row.get("last") or "", "code": row.get("code") or "",
            "message": row.get("message") or "",
        })
    by_op.sort(key=lambda x: (-x["count"], -x.get("stepCount", 0), x["op"]))
    by_code = []
    for code, row in fail_by_code.items():
        by_code.append({"code": code, "count": row["count"], "last": row.get("last") or ""})
    by_code.sort(key=lambda x: (-x["count"], x["code"]))

    # 桥层事件（只读）：只看基础设施类异常，不把正常 BAD_REQUEST 参数错和 op 失败重复计。
    bridge_counts = {}
    bridge_issues = []
    bridge_files = []
    try:
        bridge_files = sorted(
            (os.path.join(folder, n) for n in os.listdir(folder)
             if n.startswith("bridge-events-") and n.endswith(".jsonl")),
            key=lambda p: os.path.getmtime(p), reverse=True)[:7]
    except OSError:
        bridge_files = []
    issue_kinds = set(_BRIDGE_ISSUE_KINDS)
    for path in bridge_files:
        for rec in _iter_jsonl(path):
            ts = _parse_ts(rec.get("t") or rec.get("ts"), 0.0)
            if ts < cutoff:
                continue
            kind = str(rec.get("kind") or "")
            if kind == "child_exit" and rec.get("expected") is False:
                kind = "child_died"
            if kind not in issue_kinds and kind != "child_died":
                continue
            op = str(rec.get("op") or "")
            if op_filter and op.lower() != op_filter:
                continue
            code_filter_ok = (not code_filter) or kind.upper() == code_filter
            if not code_filter_ok:
                continue
            bridge_counts[kind] = bridge_counts.get(kind, 0) + 1
            detail = ""
            if rec.get("message"):
                detail = _clip_message(rec.get("message"), 240)
            elif kind == "busy":
                detail = "activeOp=%s activeJob=%s elapsed=%ss" % (
                    rec.get("activeOp") or "?", rec.get("activeJob") or "?",
                    rec.get("elapsedSec"))
            elif kind == "pending":
                detail = "job=%s elapsed=%ss" % (rec.get("job") or "?", rec.get("elapsedSec"))
            elif kind == "timeout":
                detail = "budget=%ss elapsed=%ss" % (
                    rec.get("budgetSec"), rec.get("elapsedSec"))
            elif kind == "child_died":
                detail = "childPid=%s returncode=%s" % (
                    rec.get("childPid"), rec.get("returncode"))
            elif kind == "reload_denied":
                detail = "job=%s elapsed=%ss" % (rec.get("job") or "?", rec.get("elapsedSec"))
            elif kind == "stalled":
                detail = "budget/elapsed=%s/%s" % (
                    rec.get("budgetSec"), rec.get("elapsedSec"))
            item = {
                "time": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
                if ts else str(rec.get("t") or ""),
                "ts": ts, "kind": kind, "op": op, "detail": detail,
            }
            if code_filter and kind != "child_died":
                item["code"] = code_filter
            bridge_issues.append(item)
    bridge_issues.sort(key=lambda x: x.get("ts") or 0, reverse=True)

    # ForgeDock 持久化的告警（提示音/弹窗）只读汇总。
    alerts = []
    alert_counts = {}
    alert_path = os.path.join(folder, "forgedock-monitor-events.jsonl")
    if os.path.isfile(alert_path):
        for rec in _iter_jsonl(alert_path, max_bytes=2 * 1024 * 1024):
            level = str(rec.get("level") or "").lower()
            if level not in ("warn", "error", "guard"):
                continue
            ts = _parse_ts(rec.get("ts") or rec.get("t"), 0.0)
            if ts < cutoff:
                continue
            kind = str(rec.get("kind") or "alert")
            text = _clip_message(rec.get("text") or "", 200)
            if op_filter and op_filter not in text.lower():
                continue
            alert_counts[kind] = alert_counts.get(kind, 0) + 1
            alerts.append({
                "time": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
                if ts else str(rec.get("t") or ""),
                "ts": ts, "level": level, "kind": kind, "text": text,
            })
    alerts.sort(key=lambda x: x.get("ts") or 0, reverse=True)

    # ForgeDock 累计失败统计（只读快照，可能尚未开启开发者模式而为 0）。
    dock = {"available": False}
    candidates = [
        os.path.join(paths.work_dir(), "forge-dock-usage.json"),
        os.path.join(os.path.dirname(folder), "forge-dock-usage.json"),
    ]
    for usage_path in candidates:
        if not os.path.isfile(usage_path):
            continue
        try:
            with open(usage_path, "r", encoding="utf-8", errors="replace") as fh:
                usage = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(usage, dict):
            continue
        fs = usage.get("failures")
        if isinstance(fs, dict):
            fs = [dict(v, name=k) for k, v in fs.items() if isinstance(v, dict)]
        elif not isinstance(fs, list):
            fs = []
        rows = []
        for row in fs:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "")
            if op_filter and name.lower() != op_filter:
                continue
            rows.append({
                "name": name, "count": int(row.get("count") or 0),
                "last": row.get("last") or "", "code": row.get("code") or "",
                "message": _clip_message(row.get("msg") or row.get("message") or "", 160),
            })
        rows.sort(key=lambda x: -x["count"])
        codes = usage.get("errorCodes")
        if codes is None:
            codes = usage.get("failureCodes")
        if isinstance(codes, dict):
            codes = [{"code": k, "count": int((v or {}).get("count") or 0)
                      if isinstance(v, dict) else int(v or 0),
                      "last": (v or {}).get("last") if isinstance(v, dict) else ""}
                     for k, v in codes.items()]
        elif not isinstance(codes, list):
            codes = []
        dock_fail_total = usage.get("failTotal")
        if dock_fail_total is None:
            dock_fail_total = sum(int(x.get("count") or 0) for x in rows)
        dock = {
            "available": True, "path": usage_path,
            "startedAt": usage.get("failureStartedAt") or usage.get("startedAt") or "",
            "updatedAt": usage.get("updatedAt") or "",
            "failTotal": int(dock_fail_total or 0),
            "failures": rows[:12],
            "errorCodes": codes[:12],
        }
        break

    summary = {
        "opCalls": op_calls,
        "failures": fail_total,
        "guarded": guard_total,
        "stepFailures": step_total,
        "excludedDocTree": excluded_doc_tree,
        "byOp": by_op,
        "byCode": by_code,
        "bridge": bridge_counts,
        "alerts": alert_counts,
        "alertsTotal": sum(alert_counts.values()),
    }
    if not picked_runs:
        notes.append("窗口 %.1fh 内没有新的 run 日志文件" % hours)
    if fail_total == 0 and guard_total == 0 and step_total == 0:
        notes.append("窗口 %.1fh 内未发现失败 op / 拦截 / 构建步骤失败" % hours)
    if excluded_doc_tree:
        notes.append("已排除 doc_tree 读取失败 %d 次（只读轮询噪音，不计故障）" % excluded_doc_tree)
    return {
        "ok": True,
        "source": "faults",
        "readOnly": True,
        "generatedAt": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "logDir": folder,
        "window": {
            "hours": hours,
            "since": datetime.datetime.fromtimestamp(cutoff).strftime("%Y-%m-%d %H:%M:%S"),
            "runsScanned": len(picked_runs),
            "runsAvailable": len(runs),
        },
        "summary": summary,
        "failures": failures[:tail],
        "stepFailures": step_failures[:tail],
        "bridgeIssues": bridge_issues[:tail],
        "recentAlerts": alerts[:tail],
        "dock": dock,
        "notes": notes,
    }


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
    """读流水账。默认给最近一个 run 的最后 40 条；source=bridge 读桥层事件；source=faults 只读汇总近期失败/拦截/桥异常/弹窗提示音告警。"""
    source = str(args.get("source") or "").strip().lower()
    if source in ("faults", "failures", "failure", "fault", "diagnose", "diag"):
        return _faults(args)
    if source == "bridge":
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
