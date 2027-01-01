# -*- coding: utf-8 -*-
"""ForgeDock 实时日志监控（只读源日志、增量、自带健康告警）。

监控七类本地日志 / 事件：
  sw_event   bridge-events-*.jsonl   SW 桥守护事件（子进程启停 / timeout / stalled / reload / daemon_error）
  sw_op      run-*.jsonl             op 流水账（成功 / 失败 / 错误码 / build step）
  sw_stderr  sw-bridge-stderr.log    SolidWorks 子进程 stderr
  sw_alert   SolidWorks 错误/警告弹窗、提示音与崩溃事件（窗口 / 系统事件 / 事件日志只读扫描）
  agent      forge_mcp.log           Agent MCP 工具调用与异常
  dock       forgedock-dock-life.jsonl  Dock 自身存活 + 日志同步记录（ForgeDock 自己追加）
  monitor    监控自身健康状态（日志目录 / 来源丢失 / 扫描失败 / 轮询失败）

设计边界：
  - 对 SW / 桥 / Agent 原始日志和窗口只读，不修改、不发送窗口消息、不重启桥、不碰 SolidWorks COM；
  - 仅向自有文件 forgedock-monitor-events.jsonl 追加派生事件（sw_alert / monitor），用于重启后回查；
  - 按 byte offset 增量 tail，处理截断/轮转/新 run 文件切换/半行/编码替换；
  - 首次启动只做 tail 基线，不补弹历史告警；之后新行按规则产生告警并去重冷却。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import sysmonitor

SOURCE_LABELS = {
    "sw_event": "SW 桥事件",
    "sw_op": "SW op",
    "sw_stderr": "SW stderr",
    "sw_alert": "SW 弹窗",
    "agent": "Agent MCP",
    "dock": "Dock 存活",
    "monitor": "监控自身",
}

PERSIST_FILENAME = "forgedock-monitor-events.jsonl"
PERSIST_TAIL_BYTES = 512 * 1024

LEVEL_LABELS = {
    "error": "错误",
    "guard": "已拦截",
    "warn": "警告",
    "info": "信息",
}

# doc_guard 的安全门禁：操作被拦下，确认/补充参数后重发即可成功，不算程序错误。
GUARD_CODES = {
    "DOC_REQUIRED",
    "DOC_AMBIGUOUS",
    "USER_DOC_UNCONFIRMED",
    "SW_INSTANCE_MISMATCH",
    "SW_DOCUMENT_STATE_UNAVAILABLE",
}

_ALERT_COOLDOWN_SEC = 60.0
_MCP_LINE_RE = re.compile(r"^(\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(.*)$")
_STDERR_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def _short(value, limit=360):
    text = "" if value is None else str(value)
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _is_guard_code(code):
    return str(code or "").strip().upper() in GUARD_CODES


def _guard_detail(op, code, raw_msg):
    return "op %s 已拦截（安全门禁，补充确认参数后可重发） · %s · %s" % (
        op, code, _short(raw_msg or "", 220))


_SW_ALERT_WARN_RE = re.compile(
    r"错误|失败|无法|不能|无效|冲突|未找到|不存在|不支持|中止|严重|警告|"
    r"重建(?:模型)?\s*(?:错误|失败)|无法重建|重建失败|重建错误|"
    r"\berror\b|\bwarning\b|\bfailed\b|\bfailure\b|\bcannot\b|\bunable\b|"
    r"\binvalid\b|\bconflict\b|rebuild\s+(?:error|fail)",
    re.I,
)
_SW_ALERT_ERROR_RE = re.compile(
    r"错误|失败|无法|不能|无效|中止|严重|重建失败|重建错误|"
    r"\berror\b|\bfailed\b|\bfailure\b|\bcannot\b|\bunable\b|\binvalid\b",
    re.I,
)
_SW_DIALOG_SKIP_CLASS_PREFIXES = (
    "tooltip", "combolbox", "ime", "sopy_", "sogou", "chrome_", "internet explorer_",
    "hwmwrapper", "media", ".net-broadcast", "progman", "shell_traywnd",
)
_SW_CHILD_SKIP_CLASS_PREFIXES = (
    "syslistview", "systreeview", "listbox", "combobox", "edit", "richedit",
)


def scan_solidworks_dialogs():
    """只读扫描 SolidWorks 进程可见的错误/警告弹窗（Windows）。

    通过窗口标题 + 关键子控件文本匹配报错关键词；普通文件对话框/面板不匹配关键词，不记录。
    优先识别对话框类窗口，跳过工具窗、属性面板与列表控件文本，减少误报。
    不发送消息、不点击、不改变 SolidWorks 状态。
    """
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    for name, args, restype in (
        ("GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        ("GetWindowTextLengthW", [wintypes.HWND], ctypes.c_int),
        ("GetWindowTextW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetClassNameW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("IsWindowVisible", [wintypes.HWND], wintypes.BOOL),
        ("EnumWindows", [enum_proc, wintypes.LPARAM], wintypes.BOOL),
        ("EnumChildWindows", [wintypes.HWND, enum_proc, wintypes.LPARAM], wintypes.BOOL),
        ("GetWindowLongW", [wintypes.HWND, ctypes.c_int], ctypes.c_long),
    ):
        fn = getattr(user32, name)
        fn.argtypes = args
        fn.restype = restype

    def window_text(hwnd):
        n = int(user32.GetWindowTextLengthW(hwnd) or 0)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 2)
        user32.GetWindowTextW(hwnd, buf, n + 2)
        return buf.value.strip()

    def window_class(hwnd):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return buf.value.strip()

    def window_pid(hwnd):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value or 0)

    tops = []

    def collect_top(hwnd, _lparam):
        try:
            title = window_text(hwnd)
            cls = window_class(hwnd)
            pid = window_pid(hwnd)
            if pid > 0:
                style = int(user32.GetWindowLongW(hwnd, -16)) & 0xFFFFFFFF
                exstyle = int(user32.GetWindowLongW(hwnd, -20)) & 0xFFFFFFFF
                tops.append((int(hwnd), pid, cls, title, bool(user32.IsWindowVisible(hwnd)), style, exstyle))
        except Exception:  # noqa: BLE001
            pass
        return True

    user32.EnumWindows(enum_proc(collect_top), 0)
    sw_pids = set()
    for hwnd, pid, cls, title, _visible, _style, _exstyle in tops:
        low_title = title.lower()
        if cls.lower().startswith("afx:") and (
            title.upper().startswith("SOLIDWORKS") or "sldworks" in low_title
        ):
            sw_pids.add(pid)
    if not sw_pids:
        return []

    out = []
    for hwnd, pid, cls, title, visible, style, exstyle in tops:
        if pid not in sw_pids or not visible:
            continue
        low_cls = cls.lower()
        if low_cls.startswith("afx:") and (
            title.upper().startswith("SOLIDWORKS") or "sldworks" in title.lower()
        ):
            continue  # SolidWorks 主窗口
        if any(low_cls.startswith(prefix) for prefix in _SW_DIALOG_SKIP_CLASS_PREFIXES):
            continue
        is_dialog_like = (
            low_cls in ("#32770",)
            or "dialog" in low_cls
            or bool(exstyle & 0x00000001)  # WS_EX_DLGMODALFRAME
        )
        # 工具窗/浮动面板默认跳过，除非它本身就是明确对话框类窗口。
        if (exstyle & 0x00000080) and not is_dialog_like:  # WS_EX_TOOLWINDOW
            continue
        parts = []
        if title:
            parts.append(title)

        def collect_child(child, _lparam):
            try:
                ccls = window_class(child).lower()
                if any(ccls.startswith(prefix) for prefix in _SW_CHILD_SKIP_CLASS_PREFIXES):
                    return True
                txt = window_text(child)
                if txt and len(txt) <= 600:  # 跳过属性面板里的长文本
                    parts.append(txt)
            except Exception:  # noqa: BLE001
                pass
            return True

        try:
            user32.EnumChildWindows(hwnd, enum_proc(collect_child), 0)
        except Exception:  # noqa: BLE001
            pass
        deduped = []
        seen = set()
        total = 0
        for part in parts:
            clean = " ".join(part.split())
            if clean and clean not in seen and total + len(clean) <= 1400:
                seen.add(clean)
                deduped.append(clean)
                total += len(clean)
        body = " | ".join(deduped)
        if not body or not _SW_ALERT_WARN_RE.search(body):
            continue
        out.append({
            "hwnd": hwnd,
            "pid": pid,
            "class": cls,
            "title": title or cls or "SolidWorks",
            "text": _short(body, 500),
        })
    return out


def scan_solidworks_crash_events(since_record_id=0, max_age_hours=48, limit=80):
    """只读查询 Windows Application 事件日志中的 SolidWorks 崩溃/卡死/WER 记录。

    仅返回 EventRecordID > since_record_id 的 SLDWORKS.exe 相关记录；不修改系统日志。
    """
    if os.name != "nt":
        return []
    import xml.etree.ElementTree as ET
    try:
        import win32evtlog
    except Exception:  # noqa: BLE001
        return []
    ns = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
    age_ms = max(1, int(max_age_hours)) * 3600 * 1000
    query = (
        "*[System[Provider[@Name='Application Error' or @Name='Application Hang' "
        "or @Name='Windows Error Reporting'] and TimeCreated[timediff(@SystemTime) <= %d]]]" % age_ms
    )
    try:
        handle = win32evtlog.EvtQuery(
            "Application",
            win32evtlog.EvtQueryChannelPath | win32evtlog.EvtQueryReverseDirection,
            query,
        )
    except Exception:  # noqa: BLE001
        return []
    out = []
    try:
        while len(out) < limit:
            try:
                batch = win32evtlog.EvtNext(handle, 64, 1000, 0)
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "winerror", None) == 259 or "No more data" in str(exc):
                    break
                break
            if not batch:
                break
            stop = False
            for rec in batch:
                try:
                    xml = win32evtlog.EvtRender(rec, win32evtlog.EvtRenderEventXml)
                except Exception:  # noqa: BLE001
                    continue
                if "sldworks.exe" not in str(xml).lower():
                    continue
                try:
                    root = ET.fromstring(xml)
                    sys_node = root.find("e:System", ns)
                    if sys_node is None:
                        continue
                    rid_text = sys_node.findtext("e:EventRecordID", default="0", namespaces=ns)
                    rid = int(rid_text or 0)
                    if rid <= int(since_record_id or 0):
                        stop = True
                        continue
                    prov_node = sys_node.find("e:Provider", ns)
                    provider = prov_node.get("Name", "") if prov_node is not None else ""
                    event_id = sys_node.findtext("e:EventID", default="", namespaces=ns)
                    tc = sys_node.find("e:TimeCreated", ns)
                    when = time.strftime("%Y-%m-%d %H:%M:%S")
                    if tc is not None and tc.get("SystemTime"):
                        try:
                            dt = datetime.fromisoformat(tc.get("SystemTime").replace("Z", "+00:00"))
                            when = dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
                        except Exception:  # noqa: BLE001
                            pass
                    data = []
                    for node in root.findall(".//e:EventData/e:Data", ns):
                        txt = (node.text or "").strip()
                        if txt:
                            data.append(txt)
                    detail = " | ".join(data[:8]) or "事件日志记录"
                    out.append({
                        "recordId": rid,
                        "t": when,
                        "provider": provider,
                        "eventId": str(event_id or ""),
                        "text": _short("%s（事件 %s，记录 %s）：%s" % (
                            provider or "Windows 事件日志", event_id or "?", rid, detail), 420),
                    })
                except Exception:  # noqa: BLE001
                    continue
            if stop:
                break
    finally:
        try:
            handle.Close()
        except Exception:  # noqa: BLE001
            pass
    out.sort(key=lambda x: int(x.get("recordId") or 0))
    return out[:limit]


def _process_exe_name(pid):
    """只读获取进程可执行文件名（小写 basename）；失败返回空串。"""
    if os.name != "nt" or not pid:
        return ""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    except Exception:  # noqa: BLE001
        pass
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass
    return ""


class SolidWorksSoundWatcher:
    """只读监听 Windows 系统提示音事件，只保留来源进程为 SLDWORKS.exe 的声音。

    SolidWorks 报错/警告伴随的系统提示音通常经 PlaySound / MCI 播放，会触发
    EVENT_SYSTEM_SOUND；这里在后台线程挂钩并把事件放进队列，由 LogMonitor 轮询取走。
    不录音、不读音频内容、不发送窗口消息。
    """

    def __init__(self, process_filter=None):
        self._filter = process_filter or (lambda pid: _process_exe_name(pid) == "sldworks.exe")
        self._lock = threading.Lock()
        self._events = deque(maxlen=120)
        self._thread = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._hook = 0
        self._callback = None
        self._error = ""

    @property
    def error(self):
        return self._error

    def start(self):
        if os.name != "nt":
            return True
        if self._thread and self._thread.is_alive():
            return True
        self._stop.clear()
        self._ready.clear()
        self._error = ""
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="ForgeDockSoundHook")
        self._thread.start()
        self._ready.wait(1.5)
        return self._error == ""

    def poll(self):
        with self._lock:
            items = list(self._events)
            self._events.clear()
            return items

    def stop(self):
        self._stop.set()

    def _run(self):
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            EVENT_SYSTEM_SOUND = 0x0001
            WINEVENT_OUTOFCONTEXT = 0x0000
            CALLBACK = ctypes.WINFUNCTYPE(
                None, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                ctypes.c_long, ctypes.c_long, ctypes.c_uint, ctypes.c_uint)
            user32.GetWindowThreadProcessId.argtypes = [
                wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
            user32.GetWindowTextLengthW.restype = ctypes.c_int
            user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetWindowTextW.restype = ctypes.c_int
            user32.SetWinEventHook.argtypes = [
                ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, CALLBACK,
                ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
            user32.SetWinEventHook.restype = ctypes.c_void_p

            def on_event(hook, event, hwnd, id_object, id_child, thread_id, time_ms):
                try:
                    pid_val = wintypes.DWORD(0)
                    if hwnd:
                        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid_val))
                    pid = int(pid_val.value or 0)
                    if not pid or not self._filter(pid):
                        return
                    title = ""
                    if hwnd:
                        n = int(user32.GetWindowTextLengthW(wintypes.HWND(hwnd)) or 0)
                        if n > 0:
                            buf = ctypes.create_unicode_buffer(n + 2)
                            user32.GetWindowTextW(wintypes.HWND(hwnd), buf, n + 2)
                            title = buf.value.strip()
                    with self._lock:
                        self._events.append({
                            "ts": time.time(), "pid": pid, "hwnd": int(hwnd or 0), "title": title,
                        })
                except Exception:  # noqa: BLE001
                    pass

            self._callback = CALLBACK(on_event)
            hook = user32.SetWinEventHook(
                EVENT_SYSTEM_SOUND, EVENT_SYSTEM_SOUND, None,
                self._callback, 0, 0, WINEVENT_OUTOFCONTEXT)
            if not hook:
                self._error = "SetWinEventHook(EVENT_SYSTEM_SOUND) 返回空句柄"
                self._ready.set()
                return
            self._hook = int(hook)
            self._ready.set()
            msg = wintypes.MSG()
            while not self._stop.is_set():
                while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, 1):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                time.sleep(0.05)
            try:
                user32.UnhookWinEvent(ctypes.c_void_p(hook))
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            self._error = "%s: %s" % (type(exc).__name__, exc)
            self._ready.set()


def _norm_time(raw, fallback=None):
    """统一成 YYYY-MM-DD HH:MM:SS（尽量保留原时间，不带毫秒）。"""
    text = str(raw or "").strip()
    if len(text) >= 19 and re.match(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", text):
        return text[:19].replace("T", " ")
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(fallback or time.time()))


def _event_epoch(raw, fallback=None):
    """带毫秒的日志时间 → epoch 秒；失败返回 fallback。"""
    text = str(raw or "").strip().replace("T", " ")
    if text:
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(text[:26], fmt).timestamp()
            except ValueError:
                continue
    if fallback is not None:
        try:
            return float(fallback)
        except (TypeError, ValueError):
            return None
    return None


def _fmt_event_ts(ts):
    """epoch 秒 → 带毫秒的本地时间字符串。"""
    try:
        value = float(ts)
    except (TypeError, ValueError):
        return ""
    total_ms = int(round(value * 1000.0))
    sec, millis = divmod(total_ms, 1000)
    base = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sec))
    return "%s.%03d" % (base, millis)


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
        max_events=3000,
        initial_tail_bytes=64 * 1024,
        max_read_bytes=512 * 1024,
        alert_cooldown=_ALERT_COOLDOWN_SEC,
        dialog_scanner=None,
        crash_scanner=None,
        crash_interval_sec=10.0,
        sound_provider=None,
        sound_watcher=None,
    ):
        self._lock = threading.RLock()
        self._logs_dir = Path(os.path.expandvars(os.path.expanduser(str(logs_dir)))).resolve() if logs_dir else None
        self._max_events = max(100, int(max_events))
        self._initial_tail_bytes = max(4096, int(initial_tail_bytes))
        self._max_read_bytes = max(8192, int(max_read_bytes))
        self._alert_cooldown = float(alert_cooldown)
        self._events = deque(maxlen=self._max_events)
        self._seq = 0
        # 按来源保存“当前文件 + 各文件游标”，切换新文件前可以先读完旧文件尾行。
        self._cursors = {}
        self._alert_seen = {}
        self._alert_event_seq = {}
        self._updated_events = {}
        self._removed_seqs = []
        self._op_error_seen = {}
        self._last_times = {}
        self._dialog_seen = set()
        self._persisted_dialog_keys = set()
        self._dialog_scanner = dialog_scanner or scan_solidworks_dialogs
        self._crash_scanner = crash_scanner or scan_solidworks_crash_events
        self._crash_interval = max(1.0, float(crash_interval_sec))
        self._crash_last_poll = 0.0
        self._crash_last_id = 0
        self._crash_baselined = False
        self._sound_provider = sound_provider
        self._sound_watcher = sound_watcher
        self._sound_started = sound_provider is not None
        self._pending_sounds = []
        self._recent_ops = deque(maxlen=80)
        self._recent_jobs = deque(maxlen=80)
        self._last_known_doc = ""
        self._last_dialog_ts = 0.0
        self._source_health = {}
        self._dir_reported_missing = False
        self._loaded_persisted = False
        self._poll_failure_active = False
        self._initialized = False
        self._device_provider = None
        self._last_error = ""
        self._last_poll_at = 0.0

    # ------------------------------------------------------------ public
    def set_device_provider(self, provider):
        """开发者模式资源监测：给操作/返回事件附带设备状态；关闭时传入 None。"""
        with self._lock:
            self._device_provider = provider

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

    def record_poll_failure(self, message):
        """主界面连续轮询失败时补一条「监控自身」错误，只报一次。"""
        with self._lock:
            if self._poll_failure_active:
                return None
            self._poll_failure_active = True
            return self._monitor_event_locked(
                "POLL_FAILED", "日志监控轮询失败：%s" % _short(message, 220),
                level="error", alert=True, alert_key="monitor:poll_failed",
            )

    def record_poll_recovered(self):
        with self._lock:
            if not self._poll_failure_active:
                return None
            self._poll_failure_active = False
            return self._monitor_event_locked(
                "POLL_RECOVERED", "日志监控轮询已恢复", level="info", alert=False,
            )

    def poll(self, initial=False):
        """读一轮增量日志。

        返回：
          initial         是否首轮基线
          initialEvents   首轮历史 tail + 持久化弹窗/监控事件（仅 initial=True 时）
          newEvents       本轮新增事件（非首轮）
          alerts          本轮新告警（已去重冷却；首轮仅监控自身异常可能告警）
          counts          当前缓存里的 error/guard/warn/info/total
          sources         各来源状态 {key: {label,path,exists,ok,error,state}}
          health          来源健康汇总 {total,ok,issues}
          logsDir         日志目录
          now             本轮时间戳
        """
        with self._lock:
            first = bool(initial) or not self._initialized
            self._last_poll_at = time.time()
            self._removed_seqs = []
            all_new = []
            alerts = []
            sources = {}
            folder_ok = bool(self._logs_dir and self._logs_dir.is_dir())
            loaded_persisted = []
            if folder_ok and not self._loaded_persisted:
                loaded_persisted = self._load_persisted_locked()
                if not first:
                    all_new.extend(loaded_persisted)
            if not folder_ok:
                if not self._dir_reported_missing:
                    self._dir_reported_missing = True
                    path_text = str(self._logs_dir) if self._logs_dir else "（未配置）"
                    self._push_health_locked(
                        all_new, alerts, "LOG_DIR_MISSING",
                        "日志目录不存在：%s；监控无法读取 SW/Agent 日志" % path_text,
                        alert=True, alert_key="monitor:log_dir_missing:%s" % path_text,
                    )
            elif self._dir_reported_missing:
                self._dir_reported_missing = False
                self._push_health_locked(
                    all_new, alerts, "LOG_DIR_RESTORED",
                    "日志目录已恢复：%s" % self._logs_dir, level="info", alert=False,
                )

            paths = self._discover_locked()
            for key in ("sw_op", "sw_event", "sw_stderr", "agent", "dock"):
                candidates = paths.get(key) or []
                target = candidates[-1] if candidates else None
                label = SOURCE_LABELS.get(key, key)
                status = {
                    "label": label,
                    "path": str(target) if target else "",
                    "exists": bool(target), "ok": True, "error": "", "state": "ok" if target else "never",
                }
                st = self._health_state(key)
                if not target:
                    if st.get("ever"):
                        st["missing"] = int(st.get("missing") or 0) + 1
                        status["state"] = "missing"
                        if st["missing"] >= 2:
                            if not st.get("reported_missing"):
                                st["reported_missing"] = True
                                self._push_health_locked(
                                    all_new, alerts, "SOURCE_LOST",
                                    "日志来源丢失：%s（%s 连续 2 轮不可用）" % (label, key),
                                    alert=True,
                                    alert_key="monitor:source_lost:%s" % key,
                                )
                            status["ok"] = False
                            status["error"] = "日志来源丢失"
                    sources[key] = status
                    continue
                st["ever"] = True
                st["missing"] = 0
                if st.get("reported_missing"):
                    st["reported_missing"] = False
                    self._push_health_locked(
                        all_new, alerts, "SOURCE_RESTORED",
                        "日志来源已恢复：%s（%s）" % (label, target.name),
                        level="info", alert=False,
                    )
                try:
                    events = self._read_source_locked(key, candidates, initial_mode=first)
                except Exception as exc:  # noqa: BLE001
                    err = "%s: %s" % (type(exc).__name__, exc)
                    status["ok"] = False
                    status["error"] = err
                    status["state"] = "error"
                    self._last_error = err
                    if st.get("reported_error") != err:
                        st["reported_error"] = err
                        self._push_health_locked(
                            all_new, alerts, "SOURCE_READ_ERROR",
                            "日志来源读取失败：%s（%s）· %s" % (label, target.name, err),
                            alert=True,
                            alert_key="monitor:source_read:%s:%s" % (key, _short(err, 60)),
                        )
                    sources[key] = status
                    continue
                if st.get("reported_error"):
                    st["reported_error"] = ""
                    self._push_health_locked(
                        all_new, alerts, "SOURCE_READ_RECOVERED",
                        "日志来源读取已恢复：%s（%s）" % (label, target.name),
                        level="info", alert=False,
                    )
                for ev in events:
                    all_new.append(ev)
                    if not first and ev.get("alert"):
                        alerts.append(ev)
                sources[key] = status

            # SolidWorks 弹窗监听：只读扫描窗口，不依赖桥/日志文件。
            dlg_health = self._health_state("dialog_scan")
            sw_alert_error = ""
            dialogs = []
            try:
                dialogs = self._dialog_scanner() or []
                if dlg_health.get("reported_error"):
                    dlg_health["reported_error"] = ""
                    self._push_health_locked(
                        all_new, alerts, "DIALOG_SCAN_RECOVERED",
                        "SolidWorks 弹窗扫描已恢复", level="info", alert=False,
                    )
                self._poll_dialogs_locked(dialogs, first=first, all_new=all_new, alerts=alerts)
            except Exception as exc:  # noqa: BLE001
                err = "%s: %s" % (type(exc).__name__, exc)
                sw_alert_error = "弹窗扫描失败：" + err
                if dlg_health.get("reported_error") != err:
                    dlg_health["reported_error"] = err
                    self._push_health_locked(
                        all_new, alerts, "DIALOG_SCAN_ERROR",
                        "SolidWorks 弹窗扫描失败：%s" % err,
                        alert=True, alert_key="monitor:dialog_scan:%s" % _short(err, 60),
                    )
            sound_error = self._poll_sounds_locked(
                first=first, all_new=all_new, alerts=alerts, dialog_active=bool(dialogs))
            if sound_error:
                sw_alert_error = (sw_alert_error + "；" if sw_alert_error else "") + sound_error
            crash_error = self._poll_crash_events_locked(first, all_new, alerts)
            if crash_error:
                sw_alert_error = (sw_alert_error + "；" if sw_alert_error else "") + crash_error
            sources["sw_alert"] = {
                "label": SOURCE_LABELS["sw_alert"],
                "path": "SolidWorks 错误/警告弹窗 + 提示音 + 崩溃事件（窗口 / 系统事件只读扫描）",
                "exists": os.name == "nt",
                "ok": not sw_alert_error,
                "error": sw_alert_error,
                "state": "error" if sw_alert_error else "ok",
            }
            self._initialized = True
            health = {"total": len(sources), "ok": 0, "issues": []}
            for key, item in sources.items():
                if item.get("ok") and item.get("state") not in ("missing", "error"):
                    health["ok"] += 1
                else:
                    health["issues"].append(item.get("label") or key)
            result = {
                "initial": first,
                "newEvents": [] if first else all_new,
                "updatedEvents": [] if first else list(self._updated_events.values()),
                "removedSeqs": [] if first else list(self._removed_seqs),
                "alerts": alerts,
                "counts": self._counts_locked(),
                "sources": sources,
                "health": health,
                "logsDir": str(self._logs_dir) if self._logs_dir else "",
                "logsDirExists": folder_ok,
                "now": self._last_poll_at,
                "error": self._last_error,
            }
            if first:
                ordered = sorted(self._events, key=lambda e: (e.get("t") or "", e.get("seq") or 0))
                self._events = deque(ordered, maxlen=self._max_events)
                result["initialEvents"] = list(self._events)
            else:
                result["initialEvents"] = []
            self._updated_events.clear()
            self._removed_seqs = []
            return result

    # ------------------------------------------------------------ internals
    def _reset_locked(self):
        self._cursors = {}
        self._events.clear()
        self._seq = 0
        self._alert_seen = {}
        self._alert_event_seq = {}
        self._updated_events = {}
        self._removed_seqs = []
        self._op_error_seen = {}
        self._last_times = {}
        self._dialog_seen = set()
        self._persisted_dialog_keys = set()
        self._crash_last_poll = 0.0
        self._crash_last_id = 0
        self._crash_baselined = False
        self._pending_sounds = []
        self._recent_ops.clear()
        self._recent_jobs.clear()
        self._last_known_doc = ""
        self._last_dialog_ts = 0.0
        self._source_health = {}
        self._dir_reported_missing = False
        self._loaded_persisted = False
        self._poll_failure_active = False
        self._initialized = False
        self._last_error = ""

    @staticmethod
    def _health_state_default():
        return {
            "ever": False, "missing": 0, "reported_missing": False,
            "reported_error": "",
        }

    def _health_state(self, key):
        state = self._source_health.get(key)
        if state is None:
            state = self._health_state_default()
            self._source_health[key] = state
        return state

    def _log_folders_locked(self):
        """返回要监视的日志目录：主日志目录 + 同机其他 sw-forge 工作目录。

        同一台机器可能同时运行 SW2024/2025 两套桥（例如默认 sw-forge 与
        sw-forge-2025/work），每套桥的 run-*.jsonl 都写在自己的 logs 目录里。
        只盯主目录会漏掉真正在干活的另一套桥，动作流就只剩空白或旧记录。
        """
        folders = []
        seen = set()

        def add(path):
            if not path:
                return
            try:
                p = Path(path).resolve()
            except Exception:  # noqa: BLE001
                return
            key = str(p).lower()
            if key in seen or not p.is_dir():
                return
            seen.add(key)
            folders.append(p)

        primary = self._logs_dir
        add(primary)
        local = os.environ.get("LOCALAPPDATA") or ""
        if primary and local:
            try:
                local_path = Path(local).resolve()
                under_local = primary.resolve().is_relative_to(local_path)
            except Exception:  # noqa: BLE001
                under_local = False
            if under_local:
                try:
                    for root in sorted(local_path.glob("sw-forge*")):
                        if root.is_dir():
                            add(root / "logs")
                            add(root / "work" / "logs")
                except Exception:  # noqa: BLE001
                    pass
        return folders

    def _discover_locked(self):
        out = {"sw_event": [], "sw_op": [], "sw_stderr": [], "agent": [], "dock": []}
        folders = self._log_folders_locked()
        if not folders:
            return out
        for key, pattern in (("sw_event", "bridge-events-*.jsonl"), ("sw_op", "run-*.jsonl")):
            files = []
            seen_paths = set()
            for folder in folders:
                try:
                    for p in folder.glob(pattern):
                        try:
                            if not p.is_file():
                                continue
                            pstr = str(Path(os.path.abspath(str(p))))
                            if pstr in seen_paths:
                                continue
                            seen_paths.add(pstr)
                            files.append((p.stat().st_mtime, p.name, p))
                        except OSError:
                            continue
                except Exception:  # noqa: BLE001
                    continue
            files.sort(key=lambda row: (row[0], row[1], str(row[2])))
            out[key] = [row[2] for row in files]
        for key, filename in (("sw_stderr", "sw-bridge-stderr.log"), ("agent", "forge_mcp.log")):
            files = []
            seen_paths = set()
            for folder in folders:
                p = folder / filename
                try:
                    if p.is_file():
                        pstr = str(Path(os.path.abspath(str(p))))
                        if pstr not in seen_paths:
                            seen_paths.add(pstr)
                            files.append((p.stat().st_mtime, folder.name, p))
                except OSError:
                    continue
            files.sort(key=lambda row: (row[0], row[1], str(row[2])))
            out[key] = [row[2] for row in files]
        # Dock 自身存活/日志同步文件固定写主日志目录，不参与跨工作目录合并。
        if self._logs_dir:
            try:
                dock_life = self._logs_dir / "forgedock-dock-life.jsonl"
                if dock_life.is_file():
                    out["dock"] = [dock_life]
            except OSError:
                pass
        return out

    @staticmethod
    def _file_identity(stat):
        return (getattr(stat, "st_dev", 0), getattr(stat, "st_ino", 0))

    def _read_source_locked(self, key, candidates, initial_mode=False):
        """读取一个来源；每个日志目录各跟踪自己的最新文件。

        各目录的桥进程独立轮转 run-*.jsonl，不能共用一个“当前文件”，否则
        两个工作目录交替写入时会来回切文件、重复读或漏读。这里按父目录分组，
        每个目录只追自己的最新文件；同目录出现新 run 文件时先把旧文件读到底，
        再从新文件开头读起，保证启动阶段的动作也不丢。
        """
        cur = self._cursors.setdefault(key, {"files": {}, "dir_active": {}})
        files = cur.setdefault("files", {})
        dir_active = cur.setdefault("dir_active", {})
        events = []

        latest_by_dir = {}
        for raw_path in candidates or []:
            try:
                path = Path(os.path.abspath(str(raw_path)))
            except Exception:  # noqa: BLE001
                path = Path(raw_path)
            # candidates 已按 (mtime, name) 升序，后出现的即该目录最新文件
            latest_by_dir[str(path.parent)] = path

        active_paths = set()
        for dir_key, target in latest_by_dir.items():
            pstr = str(target)
            active_paths.add(pstr)
            old_active = dir_active.get(dir_key)
            if old_active and old_active != pstr:
                old_path = Path(old_active)
                old_fc = files.get(old_active)
                if old_fc is not None and old_path.is_file():
                    try:
                        old_fc["tail"] = False
                        events.extend(self._read_file_locked(
                            key, old_path, old_fc, initial_mode=False))
                    except OSError:
                        pass
                events.append(self._make_event(
                    key, level="info", kind="rotate",
                    text="已切换日志文件：%s（旧文件已先补读到末尾）" % target.name,
                    raw="", new=not initial_mode, alert_candidate=False,
                ))
            fc = files.get(pstr)
            if fc is None:
                # 首轮只读每个目录最新文件的尾部做基线；之后新出现的文件从头读，
                # 这样新桥启动后立刻产生的动作不会被跳过。
                tail_first = bool(initial_mode and not old_active)
                fc = {"offset": 0, "file_id": None, "tail": tail_first}
                files[pstr] = fc
            if target.is_file():
                try:
                    events.extend(self._read_file_locked(
                        key, target, fc, initial_mode=initial_mode))
                except OSError:
                    continue
            dir_active[dir_key] = pstr

        # 只保留活跃文件与最近候选文件游标，避免长时间运行后无限增长。
        keep = set(active_paths)
        for p in (candidates or [])[-16:]:
            try:
                keep.add(str(Path(os.path.abspath(str(p)))))
            except Exception:  # noqa: BLE001
                keep.add(str(p))
        for pstr in list(files):
            if pstr not in keep:
                files.pop(pstr, None)
        valid_dirs = {
            str(Path(os.path.abspath(str(p))).parent)
            for p in (candidates or []) if Path(p).exists()
        }
        for d in list(dir_active):
            if d not in valid_dirs:
                dir_active.pop(d, None)
        return events

    def _read_file_locked(self, key, path, cur, initial_mode=False):
        path = Path(path)
        stat = path.stat()
        size = stat.st_size
        file_id = self._file_identity(stat)
        events = []
        rotated = False
        if cur.get("file_id") is None:
            cur["file_id"] = file_id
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
            cur["file_id"] = file_id
            if cur.get("tail"):
                cur["offset"] = size
                cur["tail"] = False
            return events

        # 首次遇到超大文件时只读尾部，避免启动瞬间读整份历史。
        if (not cur.get("tail") and start == 0 and (size - start) > self._max_read_bytes
                and initial_mode):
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
        if key == "dock":
            return self._parse_dock_life(line, new)
        return None

    def _parse_dock_life(self, line, new):
        try:
            rec = json.loads(line)
        except Exception:  # noqa: BLE001
            return self._make_event(
                "dock", level="warn", kind="raw", text=_short(line), raw=line, new=new)
        if not isinstance(rec, dict):
            return None
        kind = str(rec.get("kind") or "dock_event")
        t = _norm_time(rec.get("t"), rec.get("ts"))
        self._last_times["dock"] = t
        level = str(rec.get("level") or "info")
        if level not in LEVEL_LABELS:
            level = "info"
        code = str(rec.get("code") or kind.upper())
        text = _short(rec.get("text") or json.dumps(rec, ensure_ascii=False), 360)
        return self._make_event(
            "dock", level=level, kind=kind, text=text, raw=line, t=t,
            code=code, new=new, alert_candidate=False,
        )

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
        rec_path = str(rec.get("path") or "").strip()
        path_note = (" · 文件：" + _short(rec_path, 90)) if rec_path else ""
        if kind in ("job_submit", "job_end"):
            self._remember_job_locked(rec, kind, op, t)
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
        elif kind == "sw_crash":
            level, code, alert = "error", "SW_CRASH", True
            alert_key = "sw_crash:%s:%s" % (op or "sw", rec.get("detectedBy") or "?")
            why = ("COM RPC 不可用" if rec.get("detectedBy") == "rpc_unavailable"
                   else ("检测到 SW 未运行" if rec.get("detectedBy") == "sw_not_running"
                         else str(rec.get("detectedBy") or "未知")))
            bits = []
            cur = rec.get("currentStep") if isinstance(rec.get("currentStep"), dict) else None
            if cur and cur.get("index") is not None:
                bits.append("当前步 %s %s" % (cur.get("index"), cur.get("op") or "?"))
            completed = rec.get("completedSteps")
            if isinstance(completed, list) and completed:
                bits.append("已完成 %d 步" % len(completed))
            last_sig = str(rec.get("lastSignal") or "").strip()
            if last_sig:
                bits.append("最后输出：%s" % _short(last_sig, 100))
            tail = rec.get("tail")
            if isinstance(tail, list) and tail:
                tail_text = " | ".join(_short(x, 100) for x in tail[-2:])
                if tail_text:
                    bits.append("stderr尾：" + tail_text)
            detail = "检测到 SolidWorks 崩溃/失联（%s） · op %s · code %s%s" % (
                why, op or "?", rec.get("code") or "?", (" · " + " · ".join(bits)) if bits else "")
        elif kind in ("build_step_start", "build_step_done"):
            code = "BUILD_STEP"
            idx = rec.get("index")
            if kind == "build_step_start":
                detail = "build 第 %s 步开始 · %s · %s" % (
                    idx, rec.get("stepOp") or "?", _short(rec.get("line") or "", 180))
            else:
                el = rec.get("elapsedMs")
                detail = "build 第 %s 步完成 · %s %s%s" % (
                    idx, rec.get("stepOp") or "?", rec.get("name") or "",
                    (" · %sms" % el) if el is not None else "")
        elif kind == "timeout":
            level, code, alert = "error", "TIMEOUT", True
            alert_key = "timeout:%s" % op
            detail = "op %s 超时 · budget=%ss · source=%s%s" % (
                op, rec.get("budgetSec", "?"), rec.get("source", "?"), path_note)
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
            op_key = str(op or "").strip().lower()
            req_path = str(rec.get("requestedPath") or "").strip()
            act_path = str(rec.get("activePath") or "").strip()
            path_bits = ""
            if req_path:
                path_bits += " · 请求文件：" + _short(req_path, 80)
            if act_path:
                path_bits += " · 正在跑：" + _short(act_path, 80)
            detail = "桥忙：%s 被拒；当前在跑 %s（%.1fs）%s" % (
                op or "请求", rec.get("activeOp") or "?", float(rec.get("elapsedSec") or 0),
                path_bits)
            # 仅豁免 Dock 自己的特征树轮询（doc_tree）；其余请求被拒按工具失败记为错误。
            if op_key != "doc_tree":
                level, alert = "error", True
                alert_key = "busy:%s" % (op or "request")
                detail = "桥忙：%s 请求失败（被拒）；当前在跑 %s（%.1fs）%s" % (
                    op or "请求", rec.get("activeOp") or "?", float(rec.get("elapsedSec") or 0),
                    path_bits)
        elif kind == "pending":
            code = "PENDING"
            detail = "op %s 转后台 pending（已 %.1fs，窗口 %.0fs）" % (
                op, float(rec.get("elapsedSec") or 0), float(rec.get("windowSec") or 0))
        elif kind == "job_end":
            ok = rec.get("ok")
            code = str(rec.get("code") or "")
            ms = rec.get("ms")
            if ok is False:
                code = code or "OP_FAILED"
                if op == "doc_tree":
                    # Dock 自身特征树轮询是无打开文档/忙时的常态，不按工具失败告警
                    level, alert = "warn", False
                    detail = "内部轮询 op doc_tree 未完成（降噪，不告警）· %s · %s" % (
                        code, _short(rec.get("msg") or "", 180))
                elif _is_guard_code(code):
                    level, alert = "guard", False
                    detail = _guard_detail(op, code, rec.get("msg") or "")
                else:
                    level, alert = "error", True
                    alert_key = "op:%s:%s" % (op, code)
                    detail = "op %s 失败 · %s · %s%s" % (
                        op, code, _short(rec.get("msg") or "", 220), path_note)
            else:
                detail = "op %s 完成 · %sms%s" % (
                    op, ms if ms is not None else "?", path_note)
        elif kind == "job_merge":
            detail = "同路径 open 并入正在执行的 job %s%s" % (
                rec.get("job", "?"), path_note)
        elif kind == "job_submit":
            detail = "提交 op %s · budget=%ss · source=%s%s" % (
                op, rec.get("timeout", "?"), rec.get("budgetSource", "?"), path_note)
        elif kind == "op_request":
            keys = rec.get("argKeys") or []
            detail = "收到 op %s 请求%s%s" % (
                op or "?", (" · 参数键：" + "、".join(str(k) for k in keys[:8])) if keys else "",
                path_note)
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

    def _remember_op_locked(self, rec, t):
        op = str(rec.get("op") or "").strip()
        if not op:
            return
        end_ts = _event_epoch(rec.get("t"), None)
        if end_ts is None:
            end_ts = _event_epoch(t, self._last_poll_at or time.time())
        ms_val = rec.get("ms")
        try:
            ms = max(0.0, float(ms_val)) if ms_val is not None else None
        except (TypeError, ValueError):
            ms = None
        start_ts = end_ts - (ms / 1000.0 if ms is not None else 0.0)
        args = rec.get("args") if isinstance(rec.get("args"), dict) else {}
        doc_obj = rec.get("doc") if isinstance(rec.get("doc"), dict) else {}
        doc = str(
            rec.get("targetDocRef") or doc_obj.get("title") or args.get("doc") or ""
        ).strip()
        action = str(args.get("action") or args.get("mate_type") or "").strip()
        if doc:
            self._last_known_doc = doc
        self._recent_ops.append({
            "op": op,
            "action": action,
            "component": str(args.get("component") or "").strip(),
            "doc": doc,
            "startTs": start_ts,
            "endTs": end_ts,
            "ms": int(round(ms)) if ms is not None else None,
            "ok": rec.get("ok"),
            "code": str(rec.get("code") or ""),
            "run": str(rec.get("run") or ""),
        })
        cutoff = end_ts - 180.0
        while self._recent_ops and self._recent_ops[0].get("endTs", 0.0) < cutoff:
            self._recent_ops.popleft()

    def _remember_job_locked(self, rec, kind, op, t):
        job = str(rec.get("job") or "").strip()
        if not job:
            return
        ts = _event_epoch(rec.get("t"), rec.get("ts"))
        if ts is None:
            ts = _event_epoch(t, self._last_poll_at or time.time())
        entry = None
        for item in reversed(self._recent_jobs):
            if item.get("job") == job:
                entry = item
                break
        ms_val = rec.get("ms")
        try:
            ms = max(0.0, float(ms_val)) if ms_val is not None else None
        except (TypeError, ValueError):
            ms = None
        if kind == "job_submit":
            if entry is None:
                entry = {
                    "job": job, "op": op, "submitTs": ts,
                    "endTs": None, "ok": None, "ms": None,
                }
                self._recent_jobs.append(entry)
            elif op:
                entry["op"] = op
        elif kind == "job_end":
            if entry is None:
                entry = {
                    "job": job, "op": op,
                    "submitTs": ts - (ms / 1000.0 if ms is not None else 0.0),
                    "endTs": None, "ok": None, "ms": None,
                }
                self._recent_jobs.append(entry)
            entry["endTs"] = ts
            entry["ok"] = bool(rec.get("ok")) if rec.get("ok") is not None else None
            entry["ms"] = int(round(ms)) if ms is not None else None
            if op:
                entry["op"] = op
        cutoff = (ts or time.time()) - 180.0
        while self._recent_jobs:
            first = self._recent_jobs[0]
            last_ts = first.get("endTs") if first.get("endTs") is not None else first.get("submitTs")
            if last_ts is None or last_ts >= cutoff:
                break
            self._recent_jobs.popleft()

    def _job_for_op_locked(self, op, start_ts, end_ts):
        best = None
        best_dist = 1e18
        for job in self._recent_jobs:
            jst = job.get("submitTs")
            if jst is None:
                continue
            if op and job.get("op") and job.get("op") != op:
                continue
            jen = job.get("endTs")
            if jen is not None and jen < start_ts - 0.5:
                continue
            if jst > end_ts + 0.5:
                continue
            dist = abs(jst - start_ts)
            if dist < best_dist:
                best = job
                best_dist = dist
        return best

    def _sound_context_locked(self, ts):
        """提示音发生时刻的操作上下文：当前 op/job/文档/开始与已耗时 + 前后 5 秒 op。"""
        ops = list(self._recent_ops)
        jobs = list(self._recent_jobs)
        active_jobs = []
        for job in jobs:
            jst = job.get("submitTs")
            if jst is None:
                continue
            jen = job.get("endTs")
            if jst - 0.2 <= ts and (jen is None or jen + 0.2 >= ts):
                active_jobs.append(job)
        active_jobs.sort(key=lambda j: j.get("submitTs") or 0.0)
        job = active_jobs[-1] if active_jobs else None

        def contains(entry, pad=0.25):
            return entry["startTs"] - pad <= ts <= entry["endTs"] + pad

        candidates = [entry for entry in ops if contains(entry)]
        chosen = None
        if job is not None:
            job_end = job.get("endTs")
            same = [
                entry for entry in candidates
                if entry["op"] == job.get("op")
                and entry["endTs"] >= (job.get("submitTs") or 0.0) - 0.25
                and entry["startTs"] <= ((job_end if job_end is not None else ts + 10.0) + 0.25)
            ]
            if same:
                chosen = max(same, key=lambda entry: entry["endTs"])
        elif candidates:
            chosen = max(candidates, key=lambda entry: entry["endTs"])
        if chosen is None and job is None and ops:
            def distance(entry):
                if entry["startTs"] <= ts <= entry["endTs"]:
                    return 0.0
                return min(abs(ts - entry["startTs"]), abs(ts - entry["endTs"]))
            nearest = min(ops, key=distance)
            if distance(nearest) <= 5.0:
                chosen = nearest

        if job is None and chosen is not None:
            job = self._job_for_op_locked(chosen["op"], chosen["startTs"], chosen["endTs"])

        ctx = None
        if chosen is not None or job is not None:
            same_job = bool(
                job and (chosen is None or job.get("op") == chosen["op"])
            )
            op_name = ""
            if same_job:
                op_name = str(job.get("op") or "")
            elif chosen is not None:
                op_name = str(chosen.get("op") or "")
            elif job is not None:
                op_name = str(job.get("op") or "")
            start_ts = None
            if same_job and job is not None:
                start_ts = job.get("submitTs")
            if start_ts is None and chosen is not None:
                start_ts = chosen.get("startTs")
            if start_ts is None and job is not None:
                start_ts = job.get("submitTs")
            end_ts = chosen.get("endTs") if chosen is not None else None
            if end_ts is None and job is not None:
                end_ts = job.get("endTs")
            elapsed_ms = None
            if start_ts is not None:
                upto = ts if end_ts is None else min(ts, end_ts)
                elapsed_ms = max(0, int(round((upto - start_ts) * 1000.0)))
            matched_job = job if same_job else None
            if matched_job is None and chosen is not None:
                matched_job = self._job_for_op_locked(
                    chosen["op"], chosen["startTs"], chosen["endTs"])
            doc = (chosen.get("doc") if chosen is not None else "") or self._last_known_doc
            ok = chosen.get("ok") if chosen is not None else (
                job.get("ok") if job is not None and job.get("endTs") is not None else None
            )
            code = chosen.get("code") if chosen is not None else ""
            ctx = {
                "op": op_name,
                "action": str(chosen.get("action") or "") if chosen is not None else "",
                "component": str(chosen.get("component") or "") if chosen is not None else "",
                "doc": str(doc or ""),
                "jobId": str(matched_job.get("job") or "") if matched_job is not None else "",
                "startTime": _fmt_event_ts(start_ts) if start_ts is not None else "",
                "endTime": _fmt_event_ts(end_ts) if end_ts is not None else "",
                "elapsedMs": elapsed_ms,
                "running": bool(
                    start_ts is not None and (end_ts is None or ts < end_ts)
                ),
                "ok": ok,
                "code": str(code or ""),
            }

        nearby = []
        lo, hi = ts - 5.0, ts + 5.0
        for entry in ops:
            if entry["endTs"] < lo or entry["startTs"] > hi:
                continue
            if entry["startTs"] <= ts <= entry["endTs"]:
                delta = 0.0
            elif entry["endTs"] < ts:
                delta = entry["endTs"] - ts
            else:
                delta = entry["startTs"] - ts
            matched = self._job_for_op_locked(entry["op"], entry["startTs"], entry["endTs"])
            nearby.append({
                "op": entry["op"],
                "action": str(entry.get("action") or ""),
                "component": str(entry.get("component") or ""),
                "doc": str(entry.get("doc") or ""),
                "jobId": str(matched.get("job") or "") if matched is not None else "",
                "startTime": _fmt_event_ts(entry["startTs"]),
                "endTime": _fmt_event_ts(entry["endTs"]),
                "deltaSec": round(delta, 3),
                "ms": entry.get("ms"),
                "ok": entry.get("ok"),
                "code": str(entry.get("code") or ""),
            })
        if ctx and job is not None and not any(
            item["op"] == ctx.get("op") and item["jobId"] == ctx.get("jobId")
            for item in nearby
        ):
            jst = job.get("submitTs")
            jen = job.get("endTs")
            if jst is not None and jst <= hi and (jen is None or jen >= lo):
                if jst <= ts <= (jen if jen is not None else ts + 1.0):
                    delta = 0.0
                elif jen is not None and jen < ts:
                    delta = jen - ts
                else:
                    delta = jst - ts
                nearby.append({
                    "op": str(job.get("op") or ""),
                    "action": str(ctx.get("action") or ""),
                    "component": str(ctx.get("component") or ""),
                    "doc": str(ctx.get("doc") or ""),
                    "jobId": str(job.get("job") or ""),
                    "startTime": _fmt_event_ts(jst),
                    "endTime": _fmt_event_ts(jen) if jen is not None else "",
                    "deltaSec": round(delta, 3),
                    "ms": job.get("ms"),
                    "ok": job.get("ok"),
                    "code": str(ctx.get("code") or ""),
                })
        nearby.sort(key=lambda item: item.get("startTime") or "")
        return ctx, nearby[:12]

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
        if kind == "op":
            self._remember_op_locked(rec, t)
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
                code = code or "OP_FAILED"
                raw_msg = rec.get("msg") or rec.get("message") or ""
                if op == "doc_tree":
                    level, alert = "warn", False
                    detail = "内部轮询 op doc_tree 未完成（降噪，不告警）· %s · %s" % (
                        code, _short(raw_msg, 180))
                elif _is_guard_code(code):
                    level, alert = "guard", False
                    detail = _guard_detail(op, code, raw_msg)
                else:
                    level, alert = "error", True
                    alert_key = "op:%s:%s" % (op, code)
                    detail = "op %s 失败 · %s · %s" % (
                        op, code, _short(raw_msg, 220))
        elif kind == "step":
            ok = bool(rec.get("ok"))
            idx = rec.get("i", "?")
            step = rec.get("step")
            if isinstance(step, dict):
                step = step.get("op") or step.get("name") or json.dumps(step, ensure_ascii=False)
            feature = rec.get("feature") or ""
            level = "info" if ok else "warn"
            if not ok:
                alert = True
                alert_key = "build_step:%s:%s:%s" % (
                    op, idx, str(feature or step or "")[:60])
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
        elif re.search(r"(^|[\s\[\(])(error|fatal|critical|exception|failed)([\]:\)\s]|$)", low):
            level, kind, alert = "error", "stderr_error", True
            alert_key = "stderr:error:%s" % _short(text, 80)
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
        # forge_mcp.py 的全程调用记录：进入工具先写 START，结束/异常必写 END。
        m_start = re.search(
            r"tool_call START id=(\d+) tool=(\S+) target=(\S+) args=(.*)$", msg)
        if m_start:
            cid, tool, target, arg_text = m_start.groups()
            disp = target if target not in ("-", "") else tool
            detail = "Agent 启动工具 %s%s · 参数 %s" % (
                disp,
                ("（入口 %s）" % tool) if target not in ("-", "") and target != tool else "",
                _short(arg_text, 220),
            )
            return self._make_event(
                "agent", level="info", kind="mcp_start", text=detail, raw=line, t=t,
                op=(target if target not in ("-", "") else ""), new=new,
            )
        m_end = re.search(
            r"tool_call END id=(\d+) tool=(\S+) target=(\S+) ok=(\w+) code=(\S+) elapsed_ms=(\d+)",
            msg)
        if m_end:
            cid, tool, target, ok_word, code, ms = m_end.groups()
            ok = ok_word.lower() in ("true", "1", "yes", "ok")
            disp = target if target not in ("-", "") else tool
            level = "info"
            alert = False
            if not ok:
                if _is_guard_code(code):
                    level, alert = "guard", False
                else:
                    level, alert = "error", True
            detail = "Agent 工具 %s %s · code=%s · %sms" % (
                disp, "完成" if ok else "失败", code, ms)
            return self._make_event(
                "agent", level=level, kind="mcp_end", text=detail, raw=line, t=t,
                op=(target if target not in ("-", "") else ""), code="" if ok else code,
                new=new, alert_candidate=alert,
                alert_key="mcp_end:%s:%s" % (target, code),
            )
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
        elif re.match(r"^(error|fatal|critical|traceback|exception)\b", msg, re.I) or (
                "traceback (most recent call last)" in low):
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
        dialog_key="", crash_record_id=0, op_context=None, nearby_ops=None,
    ):
        now = time.time()
        ev = {
            "seq": self._seq + 1,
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
        if dialog_key:
            ev["dialogKey"] = dialog_key
        if crash_record_id:
            ev["crashRecordId"] = int(crash_record_id)
        if op_context is not None:
            ev["opContext"] = op_context
        if nearby_ops is not None:
            ev["nearbyOps"] = nearby_ops
        # 开发者模式：每一步操作和返回都附带当时的设备状态（SW 内存/CPU + 整机状态）。
        if new and self._device_provider is not None and source in ("sw_event", "sw_op", "agent"):
            try:
                snap = self._device_provider()
            except Exception:  # noqa: BLE001
                snap = None
            if isinstance(snap, dict):
                ev["device"] = snap
                brief = sysmonitor.format_device_brief(snap)
                if brief:
                    ev["deviceBrief"] = brief
                    ev["text"] = _short("%s · 设备 %s" % (ev["text"], brief), 560)
        if (source in ("sw_event", "sw_op") and ev["level"] in ("error", "guard")
                and kind in ("job_end", "op") and op and ev["code"]):
            # 同一次失败/拦截会同时写进 bridge-events(job_end) 和 run-*.jsonl(op)，
            # 两个来源只显示一条，避免日志面板每次都成对出现。
            key = (ev["t"][:19], op, ev["code"])
            prev = self._op_error_seen.get(key)
            self._op_error_seen[key] = (source, now, ev["seq"])
            if len(self._op_error_seen) > 800:
                self._op_error_seen = {
                    k: v for k, v in self._op_error_seen.items() if now - v[1] <= 15.0
                }
            if prev and prev[0] != source and (now - prev[1]) <= 10.0:
                if source == "sw_op" and prev[0] == "sw_event":
                    # sw_op 是动作流权威来源：保留它；若同一条 sw_event 还在缓存里，撤掉副本
                    prev_seq = prev[2] if len(prev) > 2 else None
                    if prev_seq:
                        self._removed_seqs.append(prev_seq)
                        self._events = deque(
                            (e for e in self._events if e.get("seq") != prev_seq),
                            maxlen=self._max_events,
                        )
                else:
                    return None
        if new and alert_candidate and ev["level"] in ("error", "warn"):
            key = alert_key or "%s|%s|%s" % (ev["code"], ev["op"], _short(ev["text"], 80))
            ev["alertKey"] = key
            last = self._alert_seen.get(key, 0.0)
            prev_seq = self._alert_event_seq.get(key)
            target = None
            if prev_seq and (now - last) < self._alert_cooldown:
                for old in self._events:
                    if old.get("seq") == prev_seq:
                        target = old
                        break
            if target is not None:
                # 连续同一故障：不新增告警行、不重复响铃，只把次数和最近时间合并回原告警行；
                # 告警级别/alert 标记保持原样，不降级。
                count = int(target.get("repeatCount") or 1) + 1
                base = target.get("baseText") or target.get("text") or ""
                last_t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
                target["baseText"] = base
                target["repeatCount"] = count
                target["lastT"] = last_t
                target["lastTs"] = now
                target["text"] = _short(
                    "%s · 连续 %d 次（最近 %s）" % (base, count, last_t[11:19]), 420)
                target["alert"] = True
                self._alert_seen[key] = now
                self._updated_events[target["seq"]] = dict(target)
                return None
            # 冷却期内原告警已被挤出缓存时找不到 target，也要保留新告警，不能吞掉。
            self._alert_seen[key] = now
            ev["alert"] = True
            self._alert_event_seq[key] = ev["seq"]
            if len(self._alert_seen) > 600:
                cutoff = now - max(3600.0, self._alert_cooldown * 10)
                self._alert_seen = {k: v for k, v in self._alert_seen.items() if v >= cutoff}
                self._alert_event_seq = {
                    k: v for k, v in self._alert_event_seq.items() if k in self._alert_seen
                }
        self._seq += 1
        self._events.append(ev)
        if new and (source in ("sw_alert", "monitor") or ev.get("level") == "error"):
            self._append_persist_locked(ev)
        if dialog_key:
            self._persisted_dialog_keys.add(dialog_key)
        return ev

    def _monitor_event_locked(self, code, text, *, level="error", alert=True, alert_key=""):
        return self._make_event(
            "monitor", level=level, kind=str(code).lower(), text=text, code=code,
            new=True, alert_candidate=alert,
            alert_key=alert_key or "monitor:%s" % code,
        )

    def _push_health_locked(self, all_new, alerts, code, text, *, level="error", alert=True, alert_key=""):
        ev = self._monitor_event_locked(code, text, level=level, alert=alert, alert_key=alert_key)
        if ev:
            all_new.append(ev)
            if ev.get("alert"):
                alerts.append(ev)
        return ev

    def _persist_path(self):
        if not self._logs_dir:
            return None
        return self._logs_dir / PERSIST_FILENAME

    def _append_persist_locked(self, ev):
        path = self._persist_path()
        if not path or not path.parent.is_dir():
            return
        try:
            rec = {
                "v": 1,
                "t": ev.get("t"),
                "ts": ev.get("ts"),
                "source": ev.get("source"),
                "level": ev.get("level"),
                "kind": ev.get("kind"),
                "op": ev.get("op"),
                "code": ev.get("code"),
                "text": ev.get("text"),
                "raw": ev.get("raw"),
            }
            if ev.get("dialogKey"):
                rec["dialogKey"] = ev["dialogKey"]
            if ev.get("crashRecordId"):
                rec["crashRecordId"] = ev["crashRecordId"]
            if ev.get("opContext"):
                rec["opContext"] = ev["opContext"]
            if ev.get("nearbyOps") is not None:
                rec["nearbyOps"] = ev["nearbyOps"]
            if isinstance(ev.get("device"), dict):
                rec["device"] = ev["device"]
            if ev.get("deviceBrief"):
                rec["deviceBrief"] = ev["deviceBrief"]
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            pass

    def _load_persisted_locked(self):
        """启动时回读 ForgeDock 自有事件文件（只读派生事件，不影响 SW 原日志）。"""
        self._loaded_persisted = True
        loaded = []
        path = self._persist_path()
        if not path or not path.is_file():
            return loaded
        try:
            size = path.stat().st_size
            start = max(0, size - PERSIST_TAIL_BYTES)
            with open(path, "rb") as fh:
                fh.seek(start)
                raw = fh.read()
            if start > 0:
                nl = raw.find(b"\n")
                raw = raw[nl + 1:] if nl >= 0 else b""
            lines = [ln for ln in raw.split(b"\n") if ln.strip()]
            records = []
            for raw_line in lines[-500:]:
                try:
                    rec = json.loads(raw_line.decode("utf-8", errors="replace"))
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(rec, dict) and (
                        rec.get("source") in ("sw_alert", "monitor")
                        or str(rec.get("level") or "") == "error"):
                    records.append(rec)
            for rec in records:
                source = str(rec.get("source"))
                level = str(rec.get("level") or "info")
                self._seq += 1
                ts_val = rec.get("ts")
                try:
                    ts_val = float(ts_val) if ts_val is not None else time.time()
                except Exception:  # noqa: BLE001
                    ts_val = time.time()
                ev = {
                    "seq": self._seq,
                    "t": _norm_time(rec.get("t"), ts_val),
                    "ts": ts_val,
                    "source": source,
                    "sourceLabel": SOURCE_LABELS.get(source, source),
                    "level": level if level in LEVEL_LABELS else "info",
                    "kind": str(rec.get("kind") or ""),
                    "op": str(rec.get("op") or ""),
                    "code": str(rec.get("code") or ""),
                    "text": _short(rec.get("text") or "", 420),
                    "raw": _short(rec.get("raw") or "", 1200),
                    "alert": False,
                    "persisted": True,
                }
                if rec.get("dialogKey"):
                    ev["dialogKey"] = str(rec["dialogKey"])
                    self._persisted_dialog_keys.add(str(rec["dialogKey"]))
                if rec.get("crashRecordId"):
                    try:
                        rid = int(rec["crashRecordId"])
                        ev["crashRecordId"] = rid
                        self._crash_last_id = max(self._crash_last_id, rid)
                    except Exception:  # noqa: BLE001
                        pass
                if isinstance(rec.get("opContext"), dict):
                    ev["opContext"] = rec["opContext"]
                if isinstance(rec.get("nearbyOps"), list):
                    ev["nearbyOps"] = rec["nearbyOps"]
                if isinstance(rec.get("device"), dict):
                    ev["device"] = rec["device"]
                if rec.get("deviceBrief"):
                    ev["deviceBrief"] = str(rec["deviceBrief"])
                self._events.append(ev)
                loaded.append(ev)
        except Exception:  # noqa: BLE001
            pass
        return loaded

    @staticmethod
    def _dialog_key(item):
        pid = int(item.get("pid") or 0)
        hwnd = int(item.get("hwnd") or 0)
        title = str(item.get("title") or "").strip()
        body = str(item.get("text") or "").strip()
        digest = hashlib.sha1((title + "\x1f" + body).encode("utf-8", errors="replace")).hexdigest()[:16]
        return "%d:%d:%s:%s" % (pid, hwnd, title[:60], digest)

    def _poll_dialogs_locked(self, dialogs, *, first, all_new, alerts):
        """把 SolidWorks 新出现（或启动时已存在）的错误/警告弹窗转成日志事件。"""
        active = {}
        for item in (dialogs or []):
            if not isinstance(item, dict):
                continue
            try:
                dk = self._dialog_key(item)
            except Exception:  # noqa: BLE001
                continue
            active[dk] = item
        if active:
            self._last_dialog_ts = time.time()
        if first:
            # 启动基线不弹历史告警；但当前仍挂着的报错弹窗要补记一条持久化记录。
            for dk, item in active.items():
                if dk in self._persisted_dialog_keys:
                    continue
                title = str(item.get("title") or "SolidWorks").strip()
                body = str(item.get("text") or "").strip()
                full = "%s：%s" % (title, body) if body and body != title else title
                level = "error" if _SW_ALERT_ERROR_RE.search(full) else "warn"
                kind = "sw_error_dialog_startup" if level == "error" else "sw_warning_dialog_startup"
                ev = self._make_event(
                    "sw_alert", level=level, kind=kind,
                    text="SolidWorks 弹窗（启动时已存在） · %s" % _short(full, 340),
                    raw="class=%s pid=%s hwnd=%s · %s" % (
                        item.get("class") or "", item.get("pid") or "",
                        item.get("hwnd") or "", body),
                    new=True, alert_candidate=False, dialog_key=dk,
                )
                if ev:
                    all_new.append(ev)
            self._dialog_seen = set(active)
            return
        for dk, item in active.items():
            if dk in self._dialog_seen:
                continue
            title = str(item.get("title") or "SolidWorks").strip()
            body = str(item.get("text") or "").strip()
            full = "%s：%s" % (title, body) if body and body != title else title
            level = "error" if _SW_ALERT_ERROR_RE.search(full) else "warn"
            kind = "sw_error_dialog" if level == "error" else "sw_warning_dialog"
            ev = self._make_event(
                "sw_alert", level=level, kind=kind,
                text="SolidWorks 弹窗 · %s" % _short(full, 360),
                raw="class=%s pid=%s hwnd=%s · %s" % (
                    item.get("class") or "", item.get("pid") or "",
                    item.get("hwnd") or "", body),
                new=True, alert_candidate=True,
                alert_key="sw_alert:%s:%s" % (title, _short(body, 80)),
                dialog_key=dk,
            )
            if ev:
                all_new.append(ev)
                if ev.get("alert"):
                    alerts.append(ev)
        self._dialog_seen = set(active)

    def _poll_sounds_locked(self, *, first, all_new, alerts, dialog_active):
        """把来源进程为 SLDWORKS.exe 的系统提示音转成事件；有可见弹窗时去重不重复告警。"""
        now = time.time()
        if dialog_active:
            self._last_dialog_ts = now
        sound_error = ""
        items = []
        if os.name == "nt" or self._sound_provider is not None:
            if not self._sound_started:
                if self._sound_watcher is None:
                    self._sound_watcher = SolidWorksSoundWatcher()
                try:
                    if not self._sound_watcher.start():
                        raise RuntimeError(self._sound_watcher.error or "启动失败")
                except Exception as exc:  # noqa: BLE001
                    sound_error = "提示音监听启动失败：%s: %s" % (type(exc).__name__, exc)
                else:
                    self._sound_started = True
            if not sound_error:
                try:
                    if self._sound_provider is not None:
                        items = self._sound_provider() or []
                    elif self._sound_watcher is not None:
                        items = self._sound_watcher.poll() or []
                except Exception as exc:  # noqa: BLE001
                    sound_error = "提示音监听读取失败：%s: %s" % (type(exc).__name__, exc)
        st = self._health_state("sound_hook")
        if sound_error:
            if st.get("reported_error") != sound_error:
                st["reported_error"] = sound_error
                self._push_health_locked(
                    all_new, alerts, "SOUND_HOOK_ERROR", sound_error,
                    alert=True, alert_key="monitor:sound_hook:%s" % _short(sound_error, 60),
                )
        elif st.get("reported_error"):
            st["reported_error"] = ""
            self._push_health_locked(
                all_new, alerts, "SOUND_HOOK_RECOVERED",
                "SolidWorks 提示音监听已恢复", level="info", alert=False,
            )
        if dialog_active or (now - self._last_dialog_ts) < 3.0:
            # 有可见弹窗时提示音通常与之对应，丢弃提示音事件避免重复告警。
            self._pending_sounds = []
            return sound_error
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                ts = float(item.get("ts") or now)
                pid = int(item.get("pid") or 0)
            except Exception:  # noqa: BLE001
                continue
            if pid <= 0:
                continue
            self._pending_sounds.append({
                "ts": ts, "pid": pid, "hwnd": int(item.get("hwnd") or 0),
                "title": str(item.get("title") or ""),
            })
        due = []
        keep = []
        for item in self._pending_sounds:
            if now - item["ts"] >= 1.5:
                due.append(item)
            else:
                keep.append(item)
        self._pending_sounds = keep
        due.sort(key=lambda p: p["ts"])
        last_by_pid = {}
        for item in due:
            pid = item["pid"]
            ts = item["ts"]
            if pid in last_by_pid and ts - last_by_pid[pid] < 2.0:
                continue
            last_by_pid[pid] = ts
            op_context, nearby_ops = self._sound_context_locked(ts)
            text = "SolidWorks 提示音（未检测到对应可见弹窗） · pid=%s" % pid
            if op_context:
                bits = []
                label = str(op_context.get("op") or "")
                if op_context.get("action"):
                    label += "/" + str(op_context["action"])
                if label:
                    bits.append("当前 op=%s" % label)
                if op_context.get("doc"):
                    bits.append("文档=%s" % _short(op_context["doc"], 36))
                if op_context.get("jobId"):
                    bits.append("job=%s" % op_context["jobId"])
                if op_context.get("startTime"):
                    bits.append("开始=%s" % str(op_context["startTime"]).split(" ")[-1])
                if op_context.get("elapsedMs") is not None:
                    bits.append("已耗时=%.2fs" % (float(op_context["elapsedMs"]) / 1000.0))
                if bits:
                    text += " · " + " · ".join(bits)
            extra = []
            for near in nearby_ops:
                same_job = bool(
                    op_context and near.get("jobId")
                    and near.get("jobId") == op_context.get("jobId")
                )
                same_op = bool(
                    op_context and near.get("op") == op_context.get("op")
                    and near.get("startTime") == op_context.get("startTime")
                )
                if same_job or same_op:
                    continue
                nlabel = str(near.get("op") or "")
                if near.get("action"):
                    nlabel += "/" + str(near["action"])
                mark = "✓" if near.get("ok") is True else ("✗" if near.get("ok") is False else "…")
                delta = near.get("deltaSec")
                delta_text = (" %+.1fs" % float(delta)) if isinstance(delta, (int, float)) else ""
                extra.append("%s%s%s" % (nlabel, delta_text, mark))
            if extra:
                text += " · 近5s: " + "、".join(extra[:4])
            ev = self._make_event(
                "sw_alert", level="warn", kind="sw_sound",
                text=text,
                op=str(op_context.get("op") or "") if op_context else "",
                raw=_short(json.dumps(item, ensure_ascii=False), 500),
                t=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)),
                new=True, alert_candidate=True, alert_key="sw_sound:%s" % pid,
                op_context=op_context, nearby_ops=nearby_ops,
            )
            if ev:
                all_new.append(ev)
                if ev.get("alert"):
                    alerts.append(ev)
        return sound_error

    def _poll_crash_events_locked(self, first, all_new, alerts):
        """按 10 秒节奏只读 Application 事件日志，捕获 SLDWORKS.exe 崩溃/卡死。"""
        now = time.time()
        if self._crash_baselined and (now - self._crash_last_poll) < self._crash_interval:
            return ""
        self._crash_last_poll = now
        st = self._health_state("crash_scan")
        try:
            records = self._crash_scanner(since_record_id=self._crash_last_id) or []
        except Exception as exc:  # noqa: BLE001
            err = "%s: %s" % (type(exc).__name__, exc)
            if st.get("reported_error") != err:
                st["reported_error"] = err
                self._push_health_locked(
                    all_new, alerts, "CRASH_SCAN_ERROR",
                    "SolidWorks 崩溃事件日志扫描失败：%s" % err,
                    alert=True, alert_key="monitor:crash_scan:%s" % _short(err, 60),
                )
            return "崩溃事件扫描失败：" + err
        if st.get("reported_error"):
            st["reported_error"] = ""
            self._push_health_locked(
                all_new, alerts, "CRASH_SCAN_RECOVERED",
                "SolidWorks 崩溃事件日志扫描已恢复", level="info", alert=False,
            )
        max_id = self._crash_last_id
        for rec in records:
            try:
                max_id = max(max_id, int(rec.get("recordId") or 0))
            except Exception:  # noqa: BLE001
                continue
        if not self._crash_baselined:
            self._crash_baselined = True
            self._crash_last_id = max_id
            return ""
        new_records = []
        for rec in records:
            try:
                rid = int(rec.get("recordId") or 0)
            except Exception:  # noqa: BLE001
                continue
            if rid > self._crash_last_id:
                new_records.append((rid, rec))
        new_records.sort(key=lambda row: row[0])
        for rid, rec in new_records:
            self._crash_last_id = max(self._crash_last_id, rid)
            provider = str(rec.get("provider") or "")
            event_id = str(rec.get("eventId") or "")
            ev = self._make_event(
                "sw_alert", level="error", kind="sw_crash",
                text="SolidWorks 崩溃/卡死事件 · %s" % _short(rec.get("text") or "", 360),
                raw=_short(json.dumps(rec, ensure_ascii=False), 1200),
                t=rec.get("t"), new=True, alert_candidate=True,
                alert_key="sw_crash:%s:%s:%s" % (provider, event_id, rid),
                crash_record_id=rid,
            )
            if ev:
                all_new.append(ev)
                if ev.get("alert"):
                    alerts.append(ev)
        return ""

    def _counts_locked(self):
        counts = {"error": 0, "guard": 0, "warn": 0, "info": 0, "total": len(self._events)}
        for ev in self._events:
            lvl = ev.get("level") or "info"
            counts[lvl] = counts.get(lvl, 0) + 1
        return counts