# -*- coding: utf-8 -*-
"""ForgeDock 自身存活与日志同步记录。

用途：
  - 每 5 秒原子更新工作目录下的 forge-dock-alive.json（当前是否存活、pid、启动时间、
    最后存活时间、日志同步轮次/新增事件/来源健康、桥与 SW 状态）；
  - 向日志目录下的 forgedock-dock-life.jsonl 追加启动、正常退出、上次非正常退出提醒、
    以及每 60 秒一条的「存活 + 日志同步」摘要（供 ForgeDock 日志页「Dock 存活」来源回看）。

边界：
  - 只写 ForgeDock 自有文件，不改 SW / 桥 / Agent 日志；
  - 写入失败时静默跳过，不影响主界面。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

ALIVE_FILENAME = "forge-dock-alive.json"
LIFE_LOG_FILENAME = "forgedock-dock-life.jsonl"
HEARTBEAT_LOG_INTERVAL = 60.0
MAX_LOG_BYTES = 4 * 1024 * 1024


def _iso_time(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _fmt_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return "%02d:%02d:%02d" % (hours, minutes, secs)
    return "%02d:%02d" % (minutes, secs)


class DockLife:
    def __init__(self, alive_path, life_log_path, *, version="", pid=None, started_at=None):
        self.alive_path = Path(alive_path)
        self.life_log_path = Path(life_log_path)
        self.version = str(version or "")
        self.pid = int(pid if pid is not None else os.getpid())
        self.started_at = float(started_at if started_at is not None else time.time())
        self.last_sync_at = ""
        self.last_sync_ts = 0.0
        self.sync_rounds = 0
        self.sync_new_events = 0
        self.sync_errors = 0
        self.sync_fail_streak = 0
        self.sources_ok = 0
        self.sources_total = 0
        self.monitor_ready = False
        self.last_error = ""
        self.bridge_online = False
        self.sw_running = False
        self._last_beat_log = 0.0
        self._stopped = False

    # ------------------------------------------------------------ state file
    def _read_previous(self):
        try:
            if self.alive_path.is_file():
                raw = json.loads(self.alive_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
        except Exception:  # noqa: BLE001
            pass
        return {}

    def _write_alive(self, now: float, alive: bool, *, stop_reason: str = "", stop_ts: float = 0.0):
        payload = {
            "version": 1,
            "alive": bool(alive),
            "pid": self.pid,
            "launcherVersion": self.version,
            "startedAt": _iso_time(self.started_at),
            "startedAtTs": self.started_at,
            "updatedAt": _iso_time(now),
            "updatedAtTs": now,
            "uptimeSec": round(max(0.0, now - self.started_at), 1),
            "monitorReady": bool(self.monitor_ready),
            "lastSyncAt": self.last_sync_at,
            "lastSyncTs": self.last_sync_ts,
            "syncHealthy": bool(
                alive and self.monitor_ready and self.last_sync_ts
                and (now - self.last_sync_ts) <= 15.0 and self.sync_fail_streak == 0),
            "syncRounds": self.sync_rounds,
            "syncNewEvents": self.sync_new_events,
            "syncErrors": self.sync_errors,
            "sourcesOk": self.sources_ok,
            "sourcesTotal": self.sources_total,
            "lastError": self.last_error,
            "bridgeOnline": bool(self.bridge_online),
            "swRunning": bool(self.sw_running),
        }
        if not alive:
            payload["stoppedAt"] = _iso_time(stop_ts or now)
            payload["stoppedAtTs"] = float(stop_ts or now)
            payload["stopReason"] = str(stop_reason or "")
        try:
            self.alive_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.alive_path.with_suffix(self.alive_path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.alive_path)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ life log
    def _rotate_if_needed(self):
        try:
            if not self.life_log_path.is_file():
                return
            if self.life_log_path.stat().st_size < MAX_LOG_BYTES:
                return
            backup = self.life_log_path.with_name(self.life_log_path.name + ".1")
            try:
                backup.unlink()
            except FileNotFoundError:
                pass
            os.replace(self.life_log_path, backup)
        except OSError:
            pass

    def _append(self, kind: str, text: str, *, level: str = "info", code: str = "", extra=None):
        now = time.time()
        try:
            self.life_log_path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed()
            rec = {
                "v": 1,
                "t": _iso_time(now),
                "ts": now,
                "kind": kind,
                "level": level,
                "code": code or kind.upper(),
                "text": str(text),
            }
            if isinstance(extra, dict):
                rec.update(extra)
            with open(self.life_log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ public
    def start(self):
        """启动时调用：写存活状态并追加启动记录；上次未正常退出时补一条警告。"""
        now = time.time()
        prev = self._read_previous()
        self._stopped = False
        self._write_alive(now, True)
        ver = (" · ForgeDock %s" % self.version) if self.version else ""
        self._append("dock_start", "Dock 启动 · pid=%d%s" % (self.pid, ver), code="DOCK_START")
        if prev.get("alive") is True:
            last_at = str(prev.get("updatedAt") or "").strip() or "未知时间"
            prev_pid = prev.get("pid") or "?"
            self._append(
                "dock_prev_abnormal",
                "检测到上次 Dock 非正常退出：最后存活 %s · pid=%s（未写入正常退出记录）" % (last_at, prev_pid),
                level="warn", code="DOCK_PREV_ABNORMAL",
                extra={"prevPid": prev_pid, "prevLastAlive": last_at},
            )
        return prev

    def note_sync(self, result: dict, new_count: int = 0):
        """记录一轮成功的日志监控轮询/同步。"""
        now = time.time()
        self.last_sync_at = _iso_time(now)
        self.last_sync_ts = now
        self.sync_rounds += 1
        self.sync_new_events += max(0, int(new_count or 0))
        self.sync_fail_streak = 0
        self.monitor_ready = True
        health = result.get("health") if isinstance(result, dict) else {}
        health = health if isinstance(health, dict) else {}
        self.sources_total = int(health.get("total") or 0)
        self.sources_ok = int(health.get("ok") or 0)
        self.last_error = ""

    def note_error(self, message: str):
        """记录一轮日志监控轮询/同步失败。"""
        now = time.time()
        self.last_sync_at = _iso_time(now)
        self.last_sync_ts = now
        self.sync_rounds += 1
        self.sync_errors += 1
        self.sync_fail_streak += 1
        self.last_error = str(message or "").strip()[:240]

    def heartbeat(self, *, log_summary: bool = False, bridge_online=None, sw_running=None):
        """更新存活状态文件；按 60 秒节流追加一条存活 + 日志同步摘要。"""
        if bridge_online is not None:
            self.bridge_online = bool(bridge_online)
        if sw_running is not None:
            self.sw_running = bool(sw_running)
        now = time.time()
        if self._stopped:
            return
        self._write_alive(now, True)
        if not log_summary or not self.monitor_ready:
            return
        if self._last_beat_log and (now - self._last_beat_log) < HEARTBEAT_LOG_INTERVAL:
            return
        self._last_beat_log = now
        uptime = _fmt_duration(now - self.started_at)
        sync_age = (now - self.last_sync_ts) if self.last_sync_ts else 0.0
        sync_stalled = self.last_sync_ts and sync_age > 15.0
        if self.sync_fail_streak or sync_stalled:
            bits = []
            if self.sync_fail_streak:
                bits.append("最近连续失败 %d 次" % self.sync_fail_streak)
            if sync_stalled:
                bits.append("已 %.0f 秒无成功同步" % sync_age)
            if self.last_error:
                bits.append(self.last_error)
            level, kind, code = "warn", "dock_sync_error", "DOCK_SYNC_ERROR"
            text = "Dock 存活 · pid=%d · 已运行 %s · 日志同步异常：%s · 轮询 %d 轮 / 新增 %d 条 / 来源 %d/%d 正常" % (
                self.pid, uptime, "；".join(bits), self.sync_rounds,
                self.sync_new_events, self.sources_ok, self.sources_total)
        else:
            level, kind, code = "info", "dock_sync", "DOCK_SYNC"
            text = "Dock 存活 · pid=%d · 已运行 %s · 日志同步 %d 轮 / 新增 %d 条 · 来源 %d/%d 正常" % (
                self.pid, uptime, self.sync_rounds, self.sync_new_events,
                self.sources_ok, self.sources_total)
        self._append(
            kind, text, level=level, code=code,
            extra={
                "pid": self.pid,
                "uptimeSec": round(max(0.0, now - self.started_at), 1),
                "syncRounds": self.sync_rounds,
                "syncNewEvents": self.sync_new_events,
                "syncErrors": self.sync_errors,
                "sourcesOk": self.sources_ok,
                "sourcesTotal": self.sources_total,
            },
        )

    def stop(self, reason: str = "正常退出"):
        if self._stopped:
            return
        self._stopped = True
        now = time.time()
        self._write_alive(now, False, stop_reason=reason, stop_ts=now)
        self._append(
            "dock_stop",
            "Dock 正常退出 · pid=%d · 原因：%s" % (self.pid, reason),
            level="info", code="DOCK_STOP",
            extra={"pid": self.pid, "reason": str(reason or "")},
        )