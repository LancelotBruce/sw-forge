# -*- coding: utf-8 -*-
"""SolidWorks 保存时「Component documents must be saved」模态框看门狗。

背景（2026-12-29 实机）：
  保存总装工程图时，若引用的零部件在内存中仍有未保存改动，SW 的
  `Save2`/`SaveAs` 会弹出一个标准 #32770 模态框：
    Component documents must be saved
    One or more components used in this document have been modified...
    [Save All] [Cancel]
  COM 调用会在该模态框关闭前一直阻塞，桥的 `save` 因此停在 dispatched，
  表现成“卡死/无进度”。

本模块只做两件事，且只在保存调用期间启动：
  1. 用纯 ctypes Win32 枚举 SLDWORKS.exe 的可见 #32770 窗口；
  2. 仅当窗口文本命中“组件文档必须保存/Component documents must be saved”
     这一类保存提示时，点击「Save All / 全部保存」按钮。
不碰错误框、不碰另存为框、不碰任何其他按钮。
"""

from __future__ import annotations

import ctypes
import os
import threading
import time

_SLDWORKS_EXE = "sldworks.exe"
_BM_CLICK = 0x00F5

# 保存提示的识别关键词（小写比较；中英文都覆盖）
_PROMPT_MARKERS = (
    "component documents must be saved",
    "one or more components used in this document have been modified",
    "components must be saved",
    "组件文档必须保存",
    "零部件文档必须保存",
    "组件文件必须保存",
    "零部件文件必须保存",
    "一个或多个组件",  # 与“已修改/修改”一起出现时再判定
)
_SAVE_ALL_LABELS = (
    "save all",
    "saveall",
    "全部保存",
    "保存所有",
    "全部储存",
)


def _pid_exe(pid: int) -> str:
    if os.name != "nt" or not pid:
        return ""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        k32.QueryFullProcessImageNameW.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k32.OpenProcess(0x1000, 0, int(pid))
        if not handle:
            return ""
        try:
            size = ctypes.c_uint32(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _is_prompt_texts(texts) -> bool:
    """纯函数：根据窗口/子控件文本判断是否为“组件必须保存”提示。"""
    joined = " | ".join(str(t or "") for t in texts)
    low = joined.lower()
    if "component documents must be saved" in low:
        return True
    if "one or more components used in this document have been modified" in low:
        return True
    if any(k in joined for k in _PROMPT_MARKERS[:4]):
        return True
    if ("一个或多个组件" in joined or "一个或多个零部件" in joined) and \
            ("修改" in joined or "保存" in joined):
        return True
    return False


def _is_directui_save_prompt(title, save_all_button) -> bool:
    """纯函数：SolidWorks 2025 的 DirectUI 正文取不到文字时，用标题+按钮判定。"""
    return bool(save_all_button) and "SOLIDWORKS" in str(title or "").upper()


def _pick_save_all_button(controls):
    """controls: [{'hwnd','class','text'}]；返回 Save All 按钮项或 None。"""
    for item in controls or []:
        if str(item.get("class") or "").lower() != "button":
            continue
        text = str(item.get("text") or "").replace("&", "").strip().lower()
        if not text:
            continue
        for label in _SAVE_ALL_LABELS:
            if label in text:
                return item
    return None


def _read_controls(hwnd: int):
    """枚举某顶层窗口的所有子控件，返回 [{'hwnd','class','text'}]。"""
    out = []
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        EnumChildProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumChildWindows.argtypes = [wintypes.HWND, EnumChildProc, wintypes.LPARAM]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

        def _cb(child, _lp):
            try:
                cls = ctypes.create_unicode_buffer(128)
                txt = ctypes.create_unicode_buffer(1024)
                user32.GetClassNameW(child, cls, 128)
                user32.GetWindowTextW(child, txt, 1024)
                out.append({
                    "hwnd": int(child),
                    "class": cls.value,
                    "text": txt.value,
                })
            except Exception:  # noqa: BLE001
                pass
            return True

        user32.EnumChildWindows(hwnd, EnumChildProc(_cb), 0)
    except Exception:  # noqa: BLE001
        pass
    return out


def list_component_save_dialogs(pid: int | None = None, require_sldworks: bool = True):
    """列出当前可见的「Component documents must be saved」模态框。

    pid 给定时只匹配该进程；否则匹配任何 SLDWORKS.exe 进程。
    返回 [{'hwnd','pid','title','controls','saveAllButton'}]。
    """
    if os.name != "nt":
        return []
    found = []
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

        def _cb(hwnd, _lp):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(hwnd, cls, 64)
                if cls.value != "#32770":
                    return True
                win_id = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_id))
                if pid is not None and int(win_id.value) != int(pid):
                    return True
                if require_sldworks and pid is None:
                    exe = _pid_exe(win_id.value).lower()
                    if not exe.endswith(_SLDWORKS_EXE):
                        return True
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                controls = _read_controls(hwnd)
                texts = [title.value] + [c.get("text", "") for c in controls]
                save_all = _pick_save_all_button(controls)
                # 2026-12-29 实测：本机 SolidWorks 2025 的该提示框正文放在
                # DirectUIHWND 里，GetWindowText 取不到；但顶层标题为
                # "SOLIDWORKS" 且子控件里固定有 "&Save All" 按钮。保存期间
                # 见到 SOLIDWORKS 的 #32770 + Save All 按钮即可判定并点击。
                directui_prompt = _is_directui_save_prompt(title.value, save_all)
                if not (_is_prompt_texts(texts) or directui_prompt):
                    return True
                found.append({
                    "hwnd": int(hwnd),
                    "pid": int(win_id.value),
                    "title": title.value,
                    "controls": controls,
                    "saveAllButton": save_all,
                    "detectedBy": "text" if _is_prompt_texts(texts) else "directui_save_all",
                })
            except Exception:  # noqa: BLE001
                pass
            return True

        user32.EnumWindows(EnumProc(_cb), 0)
    except Exception:  # noqa: BLE001
        return []
    return found


def click_button(hwnd: int) -> bool:
    """非阻塞 PostMessage BM_CLICK 到按钮句柄。"""
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                        wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        return bool(user32.PostMessageW(int(hwnd), _BM_CLICK, 0, 0))
    except Exception:  # noqa: BLE001
        return False


_MEMORY_MARKERS = (
    "critically low on memory",
    "running critically low on memory",
    "内存严重不足",
    "系统内存严重不足",
)
_MEMORY_OK_LABELS = ("ok", "确定", "确认", "关闭", "close")


def is_memory_warning_texts(texts) -> bool:
    """纯函数：是否命中 SolidWorks「系统内存严重不足」提示框。"""
    joined = " | ".join(str(t or "") for t in texts)
    low = joined.lower()
    return any(marker.lower() in low for marker in _MEMORY_MARKERS)


def _pick_memory_ok_button(controls):
    for item in controls or []:
        if str(item.get("class") or "").lower() != "button":
            continue
        text = str(item.get("text") or "").replace("&", "").strip().lower()
        if text and any(label in text for label in _MEMORY_OK_LABELS):
            return item
    for item in controls or []:
        if str(item.get("class") or "").lower() == "button" and str(item.get("text") or "").strip():
            return item
    return None


def list_memory_warning_dialogs(pid: int | None = None, require_sldworks: bool = True):
    """列出当前可见的 SolidWorks「内存严重不足」警告框。"""
    if os.name != "nt":
        return []
    found = []
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

        def _cb(hwnd, _lp):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(hwnd, cls, 64)
                if cls.value != "#32770":
                    return True
                win_id = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_id))
                if pid is not None and int(win_id.value) != int(pid):
                    return True
                if require_sldworks and pid is None:
                    if not _pid_exe(win_id.value).lower().endswith(_SLDWORKS_EXE):
                        return True
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                controls = _read_controls(hwnd)
                texts = [title.value] + [c.get("text", "") for c in controls]
                if not is_memory_warning_texts(texts):
                    return True
                found.append({
                    "hwnd": int(hwnd),
                    "pid": int(win_id.value),
                    "title": title.value,
                    "controls": controls,
                    "okButton": _pick_memory_ok_button(controls),
                })
            except Exception:  # noqa: BLE001
                pass
            return True

        user32.EnumWindows(EnumProc(_cb), 0)
    except Exception:  # noqa: BLE001
        return []
    return found


class MemoryWarningWatch:
    """在 open 等可能触发内存警告的 COM 调用期间，自动确认 SW 内存不足弹窗。"""

    def __init__(self, pid: int | None = None, poll_sec: float = 0.25,
                 auto_click: bool = True, max_attempts_per_hwnd: int = 3):
        self.pid = pid
        self.poll_sec = max(0.05, float(poll_sec))
        self.auto_click = bool(auto_click)
        self.max_attempts_per_hwnd = max(1, int(max_attempts_per_hwnd))
        self.events: list[dict] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._clicked: dict[int, int] = {}
        self._last_click: dict[int, float] = {}
        self._seen: set[int] = set()

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sw-memory-warning-watch",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False

    def _run(self):
        while not self._stop.is_set():
            try:
                dialogs = list_memory_warning_dialogs(pid=self.pid)
            except Exception:  # noqa: BLE001
                dialogs = []
            for dlg in dialogs:
                hwnd = int(dlg.get("hwnd") or 0)
                btn = dlg.get("okButton") or {}
                btn_hwnd = int(btn.get("hwnd") or 0)
                attempts = self._clicked.get(hwnd, 0)
                now = time.time()
                can_retry = (now - self._last_click.get(hwnd, 0.0)) >= 1.5
                if self.auto_click and btn_hwnd and attempts < self.max_attempts_per_hwnd and can_retry:
                    if click_button(btn_hwnd):
                        self._clicked[hwnd] = attempts + 1
                        self._last_click[hwnd] = now
                        self._seen.add(hwnd)
                        self.events.append({
                            "kind": "memory_low_warning",
                            "hwnd": hwnd,
                            "title": dlg.get("title") or "",
                            "buttonText": btn.get("text") or "",
                            "clicked": True,
                            "attempt": attempts + 1,
                            "ms": int(now * 1000),
                        })
                elif hwnd not in self._seen:
                    self._seen.add(hwnd)
                    self.events.append({
                        "kind": "memory_low_warning",
                        "hwnd": hwnd,
                        "title": dlg.get("title") or "",
                        "buttonText": btn.get("text") or "",
                        "clicked": False,
                        "ms": int(now * 1000),
                    })
            self._stop.wait(self.poll_sec)


class ComponentSaveWatch:
    """上下文管理器：在保存 COM 调用期间监视并点掉「组件必须保存」框。

    用法：
        with ComponentSaveWatch(pid=sw_pid) as watch:
            rc = doc.Save2(0)
        if watch.events:
            ...  # 可写回回包
    """

    def __init__(self, pid: int | None = None, poll_sec: float = 0.25,
                 auto_click: bool = True, max_attempts_per_hwnd: int = 3):
        self.pid = pid
        self.poll_sec = max(0.05, float(poll_sec))
        self.auto_click = bool(auto_click)
        self.max_attempts_per_hwnd = max(1, int(max_attempts_per_hwnd))
        self.events: list[dict] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._clicked: dict[int, int] = {}
        self._last_click: dict[int, float] = {}
        self._seen: set[int] = set()

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sw-save-modal-watch",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False

    def _run(self):
        while not self._stop.is_set():
            try:
                dialogs = list_component_save_dialogs(pid=self.pid)
            except Exception:  # noqa: BLE001
                dialogs = []
            for dlg in dialogs:
                hwnd = int(dlg.get("hwnd") or 0)
                btn = dlg.get("saveAllButton") or {}
                btn_hwnd = int(btn.get("hwnd") or 0)
                attempts = self._clicked.get(hwnd, 0)
                now = time.time()
                can_retry = (now - self._last_click.get(hwnd, 0.0)) >= 1.5
                if self.auto_click and btn_hwnd and attempts < self.max_attempts_per_hwnd and can_retry:
                    if click_button(btn_hwnd):
                        self._clicked[hwnd] = attempts + 1
                        self._last_click[hwnd] = now
                        self._seen.add(hwnd)
                        self.events.append({
                            "hwnd": hwnd,
                            "title": dlg.get("title") or "",
                            "buttonText": btn.get("text") or "",
                            "clicked": True,
                            "buttonHwnd": btn_hwnd,
                            "attempt": attempts + 1,
                            "ms": int(now * 1000),
                        })
                elif hwnd not in self._seen:
                    self._seen.add(hwnd)
                    self.events.append({
                        "hwnd": hwnd,
                        "title": dlg.get("title") or "",
                        "buttonText": btn.get("text") or "",
                        "clicked": False,
                        "ms": int(now * 1000),
                    })
            self._stop.wait(self.poll_sec)