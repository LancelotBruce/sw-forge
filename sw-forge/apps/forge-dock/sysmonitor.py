# -*- coding: utf-8 -*-
"""ForgeDock 开发者模式：12 小时 SolidWorks / 整机资源监测。

只读采样，不连接 SolidWorks COM，不操作 SolidWorks：
  - SW 进程：工作集内存、私有提交内存、CPU 占用（占全部逻辑核心的百分比，等价任务管理器口径）
  - 整机：CPU 使用率、物理内存总量 / 可用 / 使用率
  - 采样默认每 2 秒一次，内存保留最近 12 小时，追加到 forge-dock-sysmon.jsonl
"""
from __future__ import annotations

import copy
import csv
import ctypes
import json
import os
import threading
import time
from collections import deque
from pathlib import Path

WINDOW_HOURS = 12.0
DEFAULT_INTERVAL_SEC = 2.0
STORAGE_FILENAME = "forge-dock-sysmon.jsonl"
LOCK_OWNER_LABEL = "ForgeDock 开发者模式"


def _mb(value, default=0.0):
    try:
        return round(float(value) / (1024.0 * 1024.0), 1)
    except (TypeError, ValueError):
        return default


def _round_or_none(value, digits=1):
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", ctypes.c_uint32),
        ("dwHighDateTime", ctypes.c_uint32),
    ]


class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _ft_int(value):
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


class _WindowsCollector:
    """通过 Win32 API 读取 SolidWorks 进程与整机状态（不触碰 COM）。"""

    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_READ = 0x0010
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TH32CS_SNAPPROCESS = 0x00000002

    def __init__(self):
        self._prev_proc = {}
        self._prev_sys = None
        self._logical_cpus = max(1, int(os.cpu_count() or 1))
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        try:
            self._psapi = ctypes.WinDLL("psapi", use_last_error=True)
        except OSError:
            self._psapi = ctypes.WinDLL("kernel32", use_last_error=True)
        self._setup_prototypes()

    def _setup_prototypes(self):
        k32 = self._k32
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = ctypes.c_int
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = ctypes.c_int
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        k32.GetProcessTimes.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
        ]
        k32.GetProcessTimes.restype = ctypes.c_int
        k32.GetSystemTimes.argtypes = [
            ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
        ]
        k32.GetSystemTimes.restype = ctypes.c_int

        psapi = self._psapi
        fn = getattr(psapi, "GetProcessMemoryInfo", None) or getattr(k32, "K32GetProcessMemoryInfo", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
            fn.restype = ctypes.c_int
        self._get_process_memory = fn

        # GlobalMemoryStatusEx 在 kernel32
        k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
        k32.GlobalMemoryStatusEx.restype = ctypes.c_int

    def _sw_pids(self):
        pids = []
        snap = self._k32.CreateToolhelp32Snapshot(self.TH32CS_SNAPPROCESS, 0)
        if not snap or int(snap) == -1:
            return pids
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = self._k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if str(entry.szExeFile or "").lower() == "sldworks.exe":
                    pid = int(entry.th32ProcessID)
                    if pid > 0:
                        pids.append(pid)
                ok = self._k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            self._k32.CloseHandle(snap)
        return sorted(set(pids))

    def _process_info(self, pid):
        access = (self.PROCESS_QUERY_LIMITED_INFORMATION
                  | self.PROCESS_QUERY_INFORMATION | self.PROCESS_VM_READ)
        handle = self._k32.OpenProcess(access, 0, int(pid))
        if not handle:
            handle = self._k32.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
        if not handle:
            return None
        try:
            creation, exit_t, kernel_t, user_t = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            ok_times = bool(self._k32.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exit_t),
                ctypes.byref(kernel_t), ctypes.byref(user_t)))
            cpu_100ns = None
            if ok_times:
                cpu_100ns = _ft_int(kernel_t) + _ft_int(user_t)
            mem = None
            if self._get_process_memory is not None:
                counters = _PROCESS_MEMORY_COUNTERS_EX()
                counters.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS_EX)
                ok_mem = bool(self._get_process_memory(
                    handle, ctypes.byref(counters), counters.cb))
                if ok_mem:
                    mem = {
                        "workingSet": int(counters.WorkingSetSize),
                        "private": int(counters.PrivateUsage),
                    }
            return {"cpu100": cpu_100ns, "mem": mem}
        finally:
            self._k32.CloseHandle(handle)

    def _collect_device(self):
        now = time.monotonic()
        cpu_pct = None
        idle_t, kernel_t, user_t = _FILETIME(), _FILETIME(), _FILETIME()
        if self._k32.GetSystemTimes(
                ctypes.byref(idle_t), ctypes.byref(kernel_t), ctypes.byref(user_t)):
            idle = _ft_int(idle_t)
            kernel = _ft_int(kernel_t)
            user = _ft_int(user_t)
            if self._prev_sys is not None:
                i0, k0, u0, t0 = self._prev_sys
                dt = now - t0
                total = (kernel - k0) + (user - u0)
                if dt >= 0.05 and total > 0:
                    idle_delta = max(0, idle - i0)
                    busy = max(0, total - idle_delta)
                    cpu_pct = max(0.0, min(100.0, 100.0 * busy / total))
            self._prev_sys = (idle, kernel, user, now)

        mem_total = 0
        mem_avail = 0
        mem_used_pct = None
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if self._k32.GlobalMemoryStatusEx(ctypes.byref(status)):
            mem_total = _mb(status.ullTotalPhys)
            mem_avail = _mb(status.ullAvailPhys)
            if status.ullTotalPhys:
                mem_used_pct = 100.0 * (1.0 - status.ullAvailPhys / float(status.ullTotalPhys))
            else:
                mem_used_pct = float(status.dwMemoryLoad)
        return {
            "cpuPct": _round_or_none(cpu_pct),
            "memTotalMB": mem_total,
            "memAvailMB": mem_avail,
            "memUsedPct": _round_or_none(mem_used_pct),
            "logicalCpus": self._logical_cpus,
        }

    def collect(self):
        now = time.monotonic()
        pids = self._sw_pids()
        sw_infos = []
        cores_total = None
        cpu_ready = False
        for pid in pids:
            info = self._process_info(pid)
            if not info:
                continue
            sw_infos.append((pid, info))
            prev = self._prev_proc.get(pid)
            if prev is not None and info["cpu100"] is not None:
                d_cpu = max(0, int(info["cpu100"]) - int(prev[0]))
                dt = now - float(prev[1])
                if dt >= 0.05:
                    cores = (d_cpu / 1e7) / dt
                    cores_total = (cores_total or 0.0) + cores
                    cpu_ready = True
        self._prev_proc = {
            pid: (info["cpu100"], now)
            for pid, info in sw_infos if info.get("cpu100") is not None
        }
        if not sw_infos:
            return {
                "sw": {
                    "running": False, "pid": 0, "pids": [], "processCount": 0,
                    "memMB": 0.0, "privateMB": 0.0,
                    "cpuPct": None, "cores": None,
                },
                "device": self._collect_device(),
            }
        working_total = 0
        private_total = 0
        for _pid, info in sw_infos:
            mem = info.get("mem") or {}
            working_total += int(mem.get("workingSet") or 0)
            private_total += int(mem.get("private") or 0)
        cores = cores_total if cpu_ready else None
        cpu_pct = (cores / self._logical_cpus * 100.0) if cores is not None else None
        primary_pid = max(sw_infos, key=lambda row: int((row[1].get("mem") or {}).get("workingSet") or 0))[0]
        return {
            "sw": {
                "running": True,
                "pid": int(primary_pid),
                "pids": [int(pid) for pid, _ in sw_infos],
                "processCount": len(sw_infos),
                "memMB": _mb(working_total),
                "privateMB": _mb(private_total),
                "cpuPct": _round_or_none(cpu_pct),
                "cores": _round_or_none(cores, 2),
            },
            "device": self._collect_device(),
        }


def _sample_t(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))


def _copy_sample(sample):
    try:
        return copy.deepcopy(sample)
    except Exception:  # noqa: BLE001
        return dict(sample or {})


class SystemMonitor:
    """滚动 12 小时采样器：内存 deque + JSONL 文件持久化。"""

    def __init__(self, path=None, *, window_hours=WINDOW_HOURS,
                 interval_sec=DEFAULT_INTERVAL_SEC, collector=None, now_fn=None):
        self._path = Path(path) if path else None
        self._window_hours = max(0.1, float(window_hours))
        self._window_sec = self._window_hours * 3600.0
        self._interval_sec = max(0.2, float(interval_sec))
        self._max_samples = int(self._window_sec / self._interval_sec) + 120
        self._collector = collector or self._collect_default
        self._now_fn = now_fn or time.time
        self._lock = threading.RLock()
        self._samples = deque(maxlen=self._max_samples)
        self._current = None
        self._loaded = False
        self._last_error = ""
        self._append_since_compact = 0
        self._windows = None

    @property
    def path(self):
        return self._path

    @property
    def window_hours(self):
        return self._window_hours

    @property
    def interval_sec(self):
        return self._interval_sec

    @property
    def last_error(self):
        with self._lock:
            return self._last_error

    def _collect_default(self):
        if os.name != "nt":
            return {
                "sw": {"running": False, "pid": 0, "pids": [], "processCount": 0,
                       "memMB": 0.0, "privateMB": 0.0, "cpuPct": None, "cores": None},
                "device": {"cpuPct": None, "memTotalMB": 0.0, "memAvailMB": 0.0,
                           "memUsedPct": None, "logicalCpus": os.cpu_count() or 1},
            }
        if self._windows is None:
            self._windows = _WindowsCollector()
        return self._windows.collect()

    def _prune_locked(self, now):
        cutoff = float(now) - self._window_sec
        removed = 0
        while self._samples and float(self._samples[0].get("ts") or 0.0) < cutoff:
            self._samples.popleft()
            removed += 1
        return removed

    def load(self):
        """读取最近 12 小时历史；开发者模式关闭时不会调用。"""
        with self._lock:
            self._loaded = True
            now = float(self._now_fn())
            cutoff = now - self._window_sec
            records = []
            if self._path and self._path.is_file():
                try:
                    size = self._path.stat().st_size
                    max_bytes = 12 * 1024 * 1024
                    with open(self._path, "rb") as fh:
                        if size > max_bytes:
                            fh.seek(size - max_bytes)
                            raw = fh.read()
                            nl = raw.find(b"\n")
                            raw = raw[nl + 1:] if nl >= 0 else raw
                        else:
                            raw = fh.read()
                    for raw_line in raw.split(b"\n"):
                        if not raw_line.strip():
                            continue
                        try:
                            rec = json.loads(raw_line.decode("utf-8", errors="replace"))
                        except Exception:  # noqa: BLE001
                            continue
                        if not isinstance(rec, dict):
                            continue
                        try:
                            ts = float(rec.get("ts"))
                        except (TypeError, ValueError):
                            continue
                        if ts < cutoff or not isinstance(rec.get("sw"), dict):
                            continue
                        rec["ts"] = ts
                        rec.setdefault("t", _sample_t(ts))
                        records.append(rec)
                except Exception as exc:  # noqa: BLE001
                    self._last_error = "读取资源历史失败：%s: %s" % (type(exc).__name__, exc)
            records.sort(key=lambda r: float(r.get("ts") or 0.0))
            if records:
                self._samples = deque(records[-self._max_samples:], maxlen=self._max_samples)
                self._current = _copy_sample(records[-1])
            else:
                self._samples.clear()
            return len(self._samples)

    def _append_locked(self, rec):
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            self._append_since_compact += 1
            # 周期性把滚动窗口外的老记录从文件里清掉，避免长期运行文件无限增长。
            if self._append_since_compact >= 300:
                self._append_since_compact = 0
                try:
                    if self._path.stat().st_size > self._max_samples * 220:
                        self._compact_locked()
                except OSError:
                    pass
        except Exception as exc:  # noqa: BLE001
            self._last_error = "写入资源历史失败：%s: %s" % (type(exc).__name__, exc)

    def _compact_locked(self):
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                for row in list(self._samples):
                    fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            os.replace(tmp, self._path)
        except Exception as exc:  # noqa: BLE001
            self._last_error = "整理资源历史失败：%s: %s" % (type(exc).__name__, exc)

    def sample(self, record=True):
        """采一次并返回记录；record=False 用于事件附带快照，不追加历史。"""
        with self._lock:
            now = float(self._now_fn())
            try:
                raw = self._collector() or {}
                if not isinstance(raw, dict):
                    raw = {}
                rec = _copy_sample(raw)
                rec["ts"] = now
                rec["t"] = _sample_t(now)
                rec.setdefault("sw", {})
                rec.setdefault("device", {})
                self._last_error = ""
            except Exception as exc:  # noqa: BLE001
                self._last_error = "%s: %s" % (type(exc).__name__, exc)
                rec = {
                    "ts": now,
                    "t": _sample_t(now),
                    "sw": {"running": False, "pid": 0, "pids": [], "processCount": 0,
                           "memMB": 0.0, "privateMB": 0.0, "cpuPct": None, "cores": None},
                    "device": {},
                    "error": self._last_error,
                }
            self._current = _copy_sample(rec)
            if record:
                self._prune_locked(now)
                self._samples.append(_copy_sample(rec))
                self._append_locked(rec)
            return _copy_sample(rec)

    def snapshot(self, max_age=0.5):
        """给日志事件附带设备状态用；复用最近一次采样，太旧才临时采一次（不入历史）。"""
        with self._lock:
            now = float(self._now_fn())
            cur = self._current
            if isinstance(cur, dict):
                try:
                    if now - float(cur.get("ts") or 0.0) <= max(0.05, float(max_age)):
                        return _copy_sample(cur)
                except (TypeError, ValueError):
                    pass
        return self.sample(record=False)

    def history(self, now=None):
        with self._lock:
            now = float(self._now_fn() if now is None else now)
            self._prune_locked(now)
            return [_copy_sample(row) for row in self._samples]

    def clear(self):
        with self._lock:
            self._samples.clear()
            self._current = None
            self._append_since_compact = 0
            if self._path:
                try:
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    self._path.write_text("", encoding="utf-8")
                except Exception as exc:  # noqa: BLE001
                    self._last_error = "清空资源历史失败：%s: %s" % (type(exc).__name__, exc)

    def summary(self, now=None):
        with self._lock:
            now = float(self._now_fn() if now is None else now)
            self._prune_locked(now)
            rows = list(self._samples)
        base = {
            "count": 0, "runningCount": 0,
            "windowStart": "", "windowEnd": "",
            "current": None, "swRunning": False,
            "peakMemMB": None, "peakMemAt": "",
            "peakPrivateMB": None, "peakPrivateAt": "",
            "peakCpuPct": None, "peakCpuAt": "", "avgCpuPct": None,
            "peakCores": None, "peakCoresAt": "",
        }
        if not rows:
            return base
        base["count"] = len(rows)
        base["windowStart"] = rows[0].get("t") or ""
        base["windowEnd"] = rows[-1].get("t") or ""
        last = rows[-1]
        base["current"] = _copy_sample(last)
        base["swRunning"] = bool((last.get("sw") or {}).get("running"))
        running = [r for r in rows if (r.get("sw") or {}).get("running")]
        base["runningCount"] = len(running)
        if running:
            def best(key):
                vals = [(r, (r.get("sw") or {}).get(key)) for r in running]
                vals = [(r, v) for r, v in vals if isinstance(v, (int, float))]
                if not vals:
                    return None, None
                r, v = max(vals, key=lambda item: item[1])
                return v, r
            mem, mem_row = best("memMB")
            priv, priv_row = best("privateMB")
            cores, cores_row = best("cores")
            cpu, cpu_row = best("cpuPct")
            cpu_vals = [float((r.get("sw") or {}).get("cpuPct")) for r in running
                        if isinstance((r.get("sw") or {}).get("cpuPct"), (int, float))]
            base["peakMemMB"] = mem
            base["peakMemAt"] = (mem_row or {}).get("t") or ""
            base["peakPrivateMB"] = priv
            base["peakPrivateAt"] = (priv_row or {}).get("t") or ""
            base["peakCores"] = cores
            base["peakCoresAt"] = (cores_row or {}).get("t") or ""
            base["peakCpuPct"] = cpu
            base["peakCpuAt"] = (cpu_row or {}).get("t") or ""
            base["avgCpuPct"] = round(sum(cpu_vals) / len(cpu_vals), 1) if cpu_vals else None
        return base

    def export_csv(self, path):
        rows = self.history()
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        header = [
            "时间", "SW运行", "SW进程PID", "SW内存MB", "SW私有内存MB",
            "SW CPU%", "SW占用核数", "整机CPU%", "整机内存使用%", "整机可用内存MB",
        ]
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            for row in rows:
                sw = row.get("sw") or {}
                dev = row.get("device") or {}
                writer.writerow([
                    row.get("t") or "", 1 if sw.get("running") else 0,
                    sw.get("pid") or "", sw.get("memMB") or "",
                    sw.get("privateMB") or "", sw.get("cpuPct") if sw.get("cpuPct") is not None else "",
                    sw.get("cores") if sw.get("cores") is not None else "",
                    dev.get("cpuPct") if dev.get("cpuPct") is not None else "",
                    dev.get("memUsedPct") if dev.get("memUsedPct") is not None else "",
                    dev.get("memAvailMB") or "",
                ])
        return str(out)


# ---------------------------------------------------------------- formatting
def format_device_brief(snap):
    """一行短状态（追加到日志事件和动作行）。"""
    if not isinstance(snap, dict):
        return ""
    sw = snap.get("sw") or {}
    dev = snap.get("device") or {}
    if sw.get("running"):
        # 主指标用私有提交内存（PrivateUsage），工作集可能被系统修剪而骤降。
        mem = sw.get("privateMB")
        if not isinstance(mem, (int, float)):
            mem = sw.get("memMB")
        cpu = sw.get("cpuPct")
        mem_text = ("%.0f MB" % float(mem)) if isinstance(mem, (int, float)) else "—"
        parts = ["SW %s" % mem_text]
        if isinstance(cpu, (int, float)):
            parts.append("CPU %.1f%%" % float(cpu))
    else:
        parts = ["SW 未运行"]
    if isinstance(dev.get("memAvailMB"), (int, float)) and dev.get("memTotalMB"):
        parts.append("整机可用 %.1f GB" % (float(dev["memAvailMB"]) / 1024.0))
    if isinstance(dev.get("cpuPct"), (int, float)):
        parts.append("整机CPU %.1f%%" % float(dev["cpuPct"]))
    return " · ".join(parts)


def format_device_summary(snap):
    """完整设备状态（日志/动作详情）。"""
    if not isinstance(snap, dict):
        return "—"
    sw = snap.get("sw") or {}
    dev = snap.get("device") or {}
    lines = []
    if sw.get("running"):
        bits = []
        bits.append("SW 运行中")
        if sw.get("pid"):
            bits.append("pid %s" % sw.get("pid"))
        if isinstance(sw.get("privateMB"), (int, float)):
            bits.append("私有内存 %.1f MB" % float(sw["privateMB"]))
        if isinstance(sw.get("memMB"), (int, float)):
            bits.append("工作集 %.1f MB" % float(sw["memMB"]))
        if isinstance(sw.get("cpuPct"), (int, float)):
            cpu_text = "CPU %.1f%%" % float(sw["cpuPct"])
            if isinstance(sw.get("cores"), (int, float)):
                cpu_text += "（约 %.2f 核）" % float(sw["cores"])
            bits.append(cpu_text)
        lines.append(" · ".join(bits))
    else:
        lines.append("SW 未运行")
    dbits = []
    if isinstance(dev.get("cpuPct"), (int, float)):
        dbits.append("整机 CPU %.1f%%" % float(dev["cpuPct"]))
    if isinstance(dev.get("memUsedPct"), (int, float)):
        mem_text = "内存使用 %.1f%%" % float(dev["memUsedPct"])
        if isinstance(dev.get("memAvailMB"), (int, float)) and isinstance(dev.get("memTotalMB"), (int, float)):
            mem_text += "（可用 %.1f / %.1f GB）" % (
                float(dev["memAvailMB"]) / 1024.0, float(dev["memTotalMB"]) / 1024.0)
        dbits.append(mem_text)
    elif isinstance(dev.get("memAvailMB"), (int, float)):
        dbits.append("可用内存 %.1f GB" % (float(dev["memAvailMB"]) / 1024.0))
    if dbits:
        lines.append(" · ".join(dbits))
    if snap.get("error"):
        lines.append("采样异常：%s" % snap.get("error"))
    return "；".join(lines)


def format_device_line(snap):
    if not isinstance(snap, dict):
        return "—"
    t = str(snap.get("t") or "")
    short_t = t[11:19] if len(t) >= 19 else t
    text = format_device_summary(snap)
    return ("[%s] %s" % (short_t, text)) if short_t else text
