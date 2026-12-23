# -*- coding: utf-8 -*-
"""ForgeDock 实时日志监控（只读、增量）。

监控四类本地日志：
  sw_event   bridge-events-*.jsonl   SW 桥守护事件（子进程启停 / timeout / stalled / reload / daemon_error）
  sw_op      run-*.jsonl             op 流水账（成功 / 失败 / 错误码 / build step）
  sw_stderr  sw-bridge-stderr.log    SolidWorks 子进程 stderr
  agent      forge_mcp.log           Agent MCP 工具调用与异常

设计边界：
  - 只读文件，不写日志、不重启桥、不碰 SolidWorks COM；
  - 按 byte offset 增量 tail，处理截断/轮转/半行/编码替换；
  - 首次启动只做 tail 基线，不补弹历史告警；之后新行按规则产生告警并去重冷却。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

SOURCE_LABELS = {
    "sw_event": "SW 桥事件",
    "sw_op": "SW op",
    "sw_stderr": "SW stderr",
    "agent": "Agent MCP",
}

LEVEL_LABELS = {
    "error": "错误",
    "warn": "警告",
    "info": "信息",
}

_ALERT_COOLDOWN_SEC = 60.0
_MCP_LINE_RE = re.compile(r"^(\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(.*)$")
_STDERR_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def _short(value, limit=360):
    text = "" if value is None else str(value)
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _norm_time(raw, fallback=None):
    """统一成 YYYY-MM-DD HH:MM:SS（尽量保留原时间，不带毫秒）。"""
    text = str(raw or "").strip()
    if len(text) >= 19 and re.match(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", text):
        return text[:19].replace("T", " ")
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(fallback or time.time()))


def _mcp_time(raw):
    """把 MCP 日志的 MM-DD HH:MM:SS 补成 YYYY-MM-DD HH:MM:SS。"""
    text = str(raw or "").strip()
    year = int(time.strftime("%Y"))
    try:
        dt = datetime.strptime("%04d-%s" % (year, text), "%Y-%m-%d %H:%M:%S")
        if dt.timestamp() > time.time() + 86400:
            dt = dt.replace(year=year - 1)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:  # noqa: BLE001
        return time.strftime("%Y-%m-%d %H:%M:%S")


class LogMonitor:
    def __init__(
        self,
        logs_dir=None,
        max_events=1500,
        initial_tail_bytes=64 * 1024,
        max_read_bytes=512 * 1024,
        alert_cooldown=_ALERT_COOLDOWN_SEC,
    ):
        self._lock = threading.RLock()
        self._logs_dir = Path(os.path.expandvars(os.path.expanduser(str(logs_dir)))).resolve() if logs_dir else None
        self._max_events = max(100, int(max_events))
        self._initial_tail_bytes = max(4096, int(initial_tail_bytes))
        self._max_read_bytes = max(8192, int(max_read_bytes))
        self._alert_cooldown = float(alert_cooldown)
        self._events = deque(maxlen=self._max_events)
        self._seq = 0
        self._cursors = {}
        self._alert_seen = {}
        self._op_error_seen = {}
        self._last_times = {}
        self._initialized = False
        self._last_error = ""
        self._last_poll_at = 0.0

    # ------------------------------------------------------------ public
    def set_logs_dir(self, logs_dir):
        if not logs_dir:
            return
        try:
            path = Path(os.path.expandvars(os.path.expanduser(str(logs_dir)))).resolve()
        except Exception:  # noqa: BLE001
            return
        with self._lock:
            if self._logs_dir != path:
                self._logs_dir = path
                self._reset_locked()

    def reset(self):
        with self._lock:
            self._reset_locked()

    def poll(self, initial=False):
        """读一轮增量日志。

        返回：
          initial         是否首轮基线
          initialEvents   首轮历史 tail（仅 initial=True 时）
          newEvents       本轮新增事件（非首轮）
          alerts          本轮新告警（已去重冷却，仅非首轮）
          counts          当前缓存里的 error/warn/info/total
          sources         各来源状态 {key: {label,path,exists,ok,error}}
          logsDir         日志目录
          now             本轮时间戳
        """
        with self._lock:
            first = bool(initial) or not self._initialized
            self._last_poll_at = time.time()
            paths = self._discover_locked()
            all_new = []
            alerts = []
            sources = {}
            for key in ("sw_event", "sw_op", "sw_stderr", "agent"):
                path = paths.get(key)
                label = SOURCE_LABELS.get(key, key)
                status = {"label": label, "path": str(path) if path else "", "exists": bool(path), "ok": True, "error": ""}
                if not path:
                    sources[key] = status
                    self._cursors.pop(key, None)
                    continue
                try:
                    events = self._read_source_locked(key, path, initial_mode=first)
                except Exception as exc:  # noqa: BLE001
                    status["ok"] = False
                    status["error"] = "%s: %s" % (type(exc).__name__, exc)
                    self._last_error = status["error"]
                    sources[key] = status
                    continue
                for ev in events:
                    all_new.append(ev)
                    if not first and ev.get("alert"):
                        alerts.append(ev)
                sources[key] = status
            self._initialized = True
            result = {
                "initial": first,
                "newEvents": [] if first else all_new,
                "alerts": alerts,
                "counts": self._counts_locked(),
                "sources": sources,
                "logsDir": str(self._logs_dir) if self._logs_dir else "",
                "logsDirExists": bool(self._logs_dir and self._logs_dir.is_dir()),
                "now": self._last_poll_at,
                "error": self._last_error,
            }
            if first:
                ordered = sorted(self._events, key=lambda e: (e.get("t") or "", e.get("seq") or 0))
                self._events = deque(ordered, maxlen=self._max_events)
                result["initialEvents"] = list(self._events)
            else:
                result["initialEvents"] = []
            return result

    # ------------------------------------------------------------ internals
    def _reset_locked(self):
        self._cursors = {}
        self._events.clear()
        self._seq = 0
        self._alert_seen = {}
        self._op_error_seen = {}
        self._last_times = {}
        self._initialized = False
        self._last_error = ""

    def _discover_locked(self):
        out = {"sw_event": None, "sw_op": None, "sw_stderr": None, "agent": None}
        folder = self._logs_dir
        if not folder or not folder.is_dir():
            return out
        try:
            event_files = sorted(folder.glob("bridge-events-*.jsonl"), key=lambda p: p.name)
            if event_files:
                out["sw_event"] = event_files[-1]
        except Exception:  # noqa: BLE001
            pass
        try:
            run_files = [p for p in folder.glob("run-*.jsonl") if p.is_file()]
            run_files.sort(key=lambda p: (p.stat().st_mtime, p.name))
            if run_files:
                out["sw_op"] = run_files[-1]
        except Exception:  # noqa: BLE001
            pass
        stderr_path = folder / "sw-bridge-stderr.log"
        if stderr_path.is_file():
            out["sw_stderr"] = stderr_path
        mcp_path = folder / "forge_mcp.log"
        if mcp_path.is_file():
            out["agent"] = mcp_path
        return out

    def _file_identity(self, stat):
        return (getattr(stat, "st_dev", 0), getattr(stat, "st_ino", 0))

    def _read_source_locked(self, key, path, initial_mode=False):
        path = Path(path)
        stat = path.stat()
        size = stat.st_size
        file_id = self._file_identity(stat)
        cur = self._cursors.get(key)
        events = []
        rotated = False
        if not cur or cur.get("path") != str(path):
            cur = {"path": str(path), "offset": 0, "file_id": file_id, "tail": initial_mode}
            self._cursors[key] = cur
        elif cur.get("file_id") and file_id != cur.get("file_id"):
            rotated = True
        elif size < int(cur.get("offset") or 0):
            rotated = True

        if rotated:
            cur["offset"] = 0
            cur["file_id"] = file_id
            cur["tail"] = False
            events.append(self._make_event(
                key, level="info", kind="rotate",
                text="日志文件已轮转或截断，已从头读取：%s" % path.name,
                raw="", new=not initial_mode, alert_candidate=False,
            ))

        if cur.get("tail"):
            start = max(0, size - self._initial_tail_bytes)
            read_tail = True
        else:
            start = max(0, int(cur.get("offset") or 0))
            if start > size:
                start = size
            read_tail = False

        if size <= start:
            cur["offset"] = size if not cur.get("tail") else cur.get("offset", size)
            cur["file_id"] = file_id
            if cur.get("tail"):
                cur["offset"] = size
                cur["tail"] = False
            return events

        # 首次遇到超大文件时只读尾部，避免启动瞬间读整份历史。
        if not cur.get("tail") and start == 0 and (size - start) > self._max_read_bytes:
            start = max(0, size - self._initial_tail_bytes)
            read_tail = True

        with open(path, "rb") as fh:
            fh.seek(start)
            raw = fh.read(min(self._max_read_bytes, size - start))
        if not raw:
            cur["offset"] = start
            cur["file_id"] = file_id
            cur["tail"] = False
            return events

        base = start
        if read_tail and start > 0:
            nl = raw.find(b"\n")
            if nl < 0:
                cur["offset"] = start
                cur["file_id"] = file_id
                cur["tail"] = False
                return events
            base = start + nl + 1
            raw = raw[nl + 1:]

        lines = raw.split(b"\n")
        if raw.endswith(b"\n"):
            complete = lines[:-1]
            next_offset = base + len(raw)
        else:
            complete = lines[:-1]
            # 最后半行不消费，下一轮从该行起点重读，避免拆坏 JSON。
            next_offset = base + len(raw) - len(lines[-1])
        cur["offset"] = next_offset
        cur["file_id"] = file_id
        cur["tail"] = False

        if initial_mode:
            complete = complete[-220:]
        for raw_line in complete:
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            ev = self._parse_line(key, text, new=not initial_mode)
            if ev:
                events.append(ev)
        return events

    def _parse_line(self, key, line, new=True):
        if key == "sw_event":
            return self._parse_bridge_event(line, new)
        if key == "sw_op":
            return self._parse_run_record(line, new)
        if key == "sw_stderr":
            return self._parse_stderr(line, new)
        if key == "agent":
            return self._parse_mcp(line, new)
        return None

    def _parse_bridge_event(self, line, new):
        try:
            rec = json.loads(line)
        except Exception:  # noqa: BLE001
            return self._make_event("sw_event", level="warn", kind="raw", text=_short(line), raw=line, new=new)
        if not isinstance(rec, dict):
            return None
        kind = str(rec.get("kind") or "event")
        t = _norm_time(rec.get("t"), rec.get("ts"))
        self._last_times["sw_event"] = t
        op = str(rec.get("op") or rec.get("activeOp") or "")
        code = ""
        level = "info"
        alert = False
        alert_key = ""
        detail = ""
        if kind == "child_exit":
            rc = rec.get("returncode")
            pid = rec.get("childPid")
            expected = bool(rec.get("expected"))
            tail = rec.get("tail") or []
            tail_text = " | ".join(_short(x, 140) for x in tail[-2:]) if isinstance(tail, list) else ""
            if expected:
                detail = "SW 子进程退出（预期）pid=%s rc=%s" % (pid, rc)
            else:
                level, code, alert = "error", "CHILD_EXIT", True
                alert_key = "child_exit:%s:%s" % (pid, rc)
                detail = "SW 子进程异常退出 pid=%s rc=%s%s" % (
                    pid, rc, (" · " + tail_text) if tail_text else "")
        elif kind == "daemon_error":
            level, code, alert = "error", "DAEMON_ERROR", True
            alert_key = "daemon_error:%s" % _short(rec.get("message") or rec.get("route"), 80)
            detail = "桥守护错误：%s" % _short(rec.get("message") or rec.get("msg"), 260)
        elif kind == "timeout":
            level, code, alert = "error", "TIMEOUT", True
            alert_key = "timeout:%s" % op
            detail = "op %s 超时 · budget=%ss · source=%s" % (
                op, rec.get("budgetSec", "?"), rec.get("source", "?"))
        elif kind == "stalled":
            level, code, alert = "warn", "STALLED", True
            alert_key = "stalled:%s" % op
            detail = "op %s 已 %.0fs 无输出，可能卡在 COM" % (op, float(rec.get("elapsedSec") or 0))
        elif kind == "reload_denied":
            level, code, alert = "warn", "RELOAD_DENIED", True
            alert_key = "reload_denied:%s" % op
            detail = "重载被拒：op %s 仍在运行（%.1fs），未强行重载" % (
                op, float(rec.get("elapsedSec") or 0))
        elif kind == "bad_request":
            level, code, alert = "warn", "BAD_REQUEST", True
            alert_key = "bad_request:%s:%s" % (rec.get("route", ""), _short(rec.get("message"), 60))
            detail = "桥收到非法请求：%s %s · %s" % (
                rec.get("method", "?"), rec.get("route", "?"), _short(rec.get("message"), 180))
        elif kind == "busy":
            code = "BUSY"
            detail = "桥忙：%s 被拒；当前在跑 %s（%.1fs）" % (
                op or "请求", rec.get("activeOp") or "?", float(rec.get("elapsedSec") or 0))
        elif kind == "pending":
            code = "PENDING"
            detail = "op %s 转后台 pending（已 %.1fs，窗口 %.0fs）" % (
                op, float(rec.get("elapsedSec") or 0), float(rec.get("windowSec") or 0))
        elif kind == "job_end":
            ok = rec.get("ok")
            code = str(rec.get("code") or "")
            ms = rec.get("ms")
            if ok is False:
                level, alert = "error", True
                code = code or "OP_FAILED"
                alert_key = "op:%s:%s" % (op, code)
                detail = "op %s 失败 · %s · %s" % (
                    op, code, _short(rec.get("msg") or "", 220))
            else:
                detail = "op %s 完成 · %sms" % (op, ms if ms is not None else "?")
        elif kind == "job_submit":
            detail = "提交 op %s · budget=%ss · source=%s" % (
                op, rec.get("timeout", "?"), rec.get("budgetSource", "?"))
        elif kind == "child_spawn":
            detail = "SW 子进程启动 pid=%s" % rec.get("childPid", "?")
        elif kind == "child_ready":
            detail = "SW 子进程就绪 pid=%s · %s ops · %sms" % (
                rec.get("childPid", "?"), rec.get("opCount", "?"), rec.get("ms", "?"))
        elif kind in ("daemon_start", "daemon_stop", "reload"):
            extra = ""
            if kind == "reload":
                extra = " · force=%s" % bool(rec.get("force"))
            detail = "桥%s%s" % ({"daemon_start": "启动", "daemon_stop": "停止", "reload": "重载"}[kind], extra)
        else:
            detail = "%s %s" % (kind, _short(json.dumps(rec, ensure_ascii=False), 260))
        return self._make_event(
            "sw_event", level=level, kind=kind, text=detail, raw=line, t=t,
            op=op, code=code, new=new, alert_candidate=alert, alert_key=alert_key,
        )

    def _parse_run_record(self, line, new):
        try:
            rec = json.loads(line)
        except Exception:  # noqa: BLE001
            return self._make_event("sw_op", level="warn", kind="raw", text=_short(line), raw=line, new=new)
        if not isinstance(rec, dict):
            return None
        kind = str(rec.get("kind") or "op")
        t = _norm_time(rec.get("t"))
        self._last_times["sw_op"] = t
        op = str(rec.get("op") or "")
        code = str(rec.get("code") or "")
        level = "info"
        alert = False
        alert_key = ""
        if kind == "session":
            detail = "新 run %s · SW Forge %s · %s ops · pid %s" % (
                rec.get("run", "?"), rec.get("version", "?"), rec.get("ops", "?"), rec.get("pid", "?"))
        elif kind == "op":
            ok = bool(rec.get("ok"))
            ms = rec.get("ms")
            if ok:
                extra = self._brief_extra(rec.get("res"))
                detail = "op %s 成功 · %sms%s" % (op, ms if ms is not None else "?", extra)
            else:
                level, alert = "error", True
                code = code or "OP_FAILED"
                alert_key = "op:%s:%s" % (op, code)
                detail = "op %s 失败 · %s · %s" % (
                    op, code, _short(rec.get("msg") or rec.get("message") or "", 220))
        elif kind == "step":
            ok = bool(rec.get("ok"))
            idx = rec.get("i", "?")
            step = rec.get("step")
            if isinstance(step, dict):
                step = step.get("op") or step.get("name") or json.dumps(step, ensure_ascii=False)
            feature = rec.get("feature") or ""
            level = "info" if ok else "warn"
            detail = "build[%s] %s%s%s" % (
                idx, _short(step, 90), (" → " + str(feature)) if feature else "",
                "" if ok else "（未落特征树）")
        elif kind == "mark":
            detail = "标记：%s" % _short(rec.get("note") or "", 240)
        else:
            detail = "%s %s" % (kind, _short(json.dumps(rec, ensure_ascii=False), 260))
        return self._make_event(
            "sw_op", level=level, kind=kind, text=detail, raw=line, t=t,
            op=op, code=code, new=new, alert_candidate=alert, alert_key=alert_key,
        )

    @staticmethod
    def _brief_extra(res):
        if not isinstance(res, dict):
            return ""
        bits = []
        for key in ("title", "path", "volume", "closed"):
            val = res.get(key)
            if isinstance(val, list):
                val = ",".join(str(x) for x in val[:2])
            if val not in (None, ""):
                bits.append("%s=%s" % (key, _short(val, 60)))
        return (" · " + " ".join(bits[:2])) if bits else ""

    def _parse_stderr(self, line, new):
        text = line.strip()
        if not text:
            return None
        m = _STDERR_TIME_RE.match(text)
        if not m and text.startswith("====="):
            m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", text[:100])
        if m:
            t = _norm_time(m.group(1))
            self._last_times["sw_stderr"] = t
        else:
            t = self._last_times.get("sw_stderr") or time.strftime("%Y-%m-%d %H:%M:%S")
        level = "info"
        kind = "stderr"
        alert = False
        alert_key = ""
        low = text.lower()
        if text.startswith("====="):
            kind = "banner"
        elif "traceback (most recent call last)" in low:
            level, kind, alert = "error", "traceback", True
            alert_key = "stderr:traceback:%s" % _short(text, 80)
        elif "com error" in low or "未捕获" in text:
            level, kind, alert = "error", "com_error", True
            alert_key = "stderr:com:%s" % _short(text, 80)
        elif any(tok in low for tok in (" error", "error:", "exception", "failed")):
            level = "warn"
        return self._make_event(
            "sw_stderr", level=level, kind=kind, text=_short(text, 360), raw=line, t=t,
            new=new, alert_candidate=alert, alert_key=alert_key,
        )

    def _parse_mcp(self, line, new):
        text = line.strip()
        if not text:
            return None
        m = _MCP_LINE_RE.match(text)
        if m:
            t = _mcp_time(m.group(1))
            self._last_times["agent"] = t
            msg = m.group(2).strip()
        else:
            t = self._last_times.get("agent") or time.strftime("%Y-%m-%d %H:%M:%S")
            msg = text
        op = ""
        m_op = re.search(r"\bop=([A-Za-z0-9_]+)", msg)
        if m_op:
            op = m_op.group(1)
        level = "info"
        kind = "mcp"
        alert = False
        alert_key = ""
        low = msg.lower()
        if "tools/call" in msg or "tools/call" in low:
            m_call = re.search(r"tools/call\s+(\S+)\s*->\s*op=(\S+)\s+ok=(\w+)\s+(\d+)ms", msg)
            if m_call:
                call_name, op, ok_word, ms = m_call.groups()
                kind = "mcp_call"
                op = op if op != "-" else ""
                if ok_word.lower() in ("false", "0", "no"):
                    level, alert = "error", True
                    alert_key = "mcp:%s:false" % (op or call_name)
                msg = "Agent 调用 %s → op=%s · ok=%s · %sms" % (call_name, op or "-", ok_word, ms)
            else:
                kind = "mcp_call"
                if re.search(r"\bok=(false|0|no)\b", msg, re.I):
                    level, alert = "error", True
                    alert_key = "mcp:%s:false" % (op or _short(msg, 60))
        elif "另一个实例正在用" in msg:
            level, kind, alert = "warn", "mcp_secondary", True
            alert_key = "mcp:secondary"
        elif "处理异常" in msg or "收到的不是 json" in low or "取锁失败" in msg:
            level, kind, alert = "error", "mcp_error", True
            alert_key = "mcp:error:%s" % _short(msg, 80)
        elif any(tok in low for tok in ("error", "exception", "traceback", "失败")):
            level = "warn"
        return self._make_event(
            "agent", level=level, kind=kind, text=_short(msg, 360), raw=line, t=t,
            op=op, new=new, alert_candidate=alert, alert_key=alert_key,
        )

    def _make_event(
        self, source, *, level="info", kind="", text="", raw="", t=None,
        op="", code="", new=True, alert_candidate=False, alert_key="",
    ):
        now = time.time()
        self._seq += 1
        ev = {
            "seq": self._seq,
            "t": _norm_time(t, now) if t else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "ts": now,
            "source": source,
            "sourceLabel": SOURCE_LABELS.get(source, source),
            "level": level if level in LEVEL_LABELS else "info",
            "kind": kind,
            "op": op or "",
            "code": code or "",
            "text": _short(text, 420),
            "raw": _short(raw, 1200),
            "alert": False,
        }
        if (source in ("sw_event", "sw_op") and ev["level"] == "error"
                and kind in ("job_end", "op") and op and ev["code"]):
            # 同一次失败会同时写进 bridge-events(job_end) 和 run-*.jsonl(op)，
            # 两个来源只显示一条，避免日志面板每次都成对刷红。
            key = (ev["t"][:19], op, ev["code"])
            prev = self._op_error_seen.get(key)
            self._op_error_seen[key] = (source, now)
            if len(self._op_error_seen) > 800:
                self._op_error_seen = {
                    k: v for k, v in self._op_error_seen.items() if now - v[1] <= 15.0
                }
            if prev and prev[0] != source and (now - prev[1]) <= 10.0:
                return None
        if new and alert_candidate and ev["level"] in ("error", "warn"):
            key = alert_key or "%s|%s|%s" % (ev["code"], ev["op"], _short(ev["text"], 80))
            last = self._alert_seen.get(key, 0.0)
            if now - last >= self._alert_cooldown:
                self._alert_seen[key] = now
                ev["alert"] = True
                if len(self._alert_seen) > 600:
                    cutoff = now - max(3600.0, self._alert_cooldown * 10)
                    self._alert_seen = {k: v for k, v in self._alert_seen.items() if v >= cutoff}
        self._events.append(ev)
        return ev

    def _counts_locked(self):
        counts = {"error": 0, "warn": 0, "info": 0, "total": len(self._events)}
        for ev in self._events:
            lvl = ev.get("level") or "info"
            counts[lvl] = counts.get(lvl, 0) + 1
        return counts