# -*- coding: utf-8 -*-
"""ops_health —— D7 selftest / G3 health_check + recover（只读诊断与安全无损恢复）。

设计口径（优化清单 §6.2 阶段 3）：
- selftest：端到端自检（离线环境检查 + COM 连接 + 版本门禁 + 只读读文档/API 索引）。
- health_check：只读诊断，绝不改任何状态；发现遗留标志/模态错误框/图形刷新暂停项。
- recover：只恢复安全项 —— 仅当 M4 marker 的 owner 子进程已死（或显式 force）时，
  复位 CommandInProgress=False、恢复各打开文档 EnableGraphicsUpdate=True 并重绘；
  关闭可见的 SW 模态错误框（纯 Win32 WM_CLOSE，PostMessage 非阻塞）；回报前后状态。
  不保存、不关闭、不删除任何用户文档，不修改几何/特征。
- 三个 op 都在 sw_com._COM_BATCH_SKIP 内：不进入 M4 command_batch（避免自己改自己的标志）。
"""

from __future__ import annotations

import ctypes
import json
import os
import time

import capabilities
import health_checks
import paths
import sw_com
import recover_impl
import selftest_impl
import health_check_impl

OPS = {}


def op(func):
    OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
    return func


def _check_args(args, allowed, name):
    if args is None:
        return
    if not isinstance(args, dict):
        raise sw_com.SwError("BAD_REQUEST：%s 的 args 必须是对象" % name)
    unknown = sorted(str(k) for k in args.keys() if k not in allowed)
    if unknown:
        raise sw_com.SwError(
            "BAD_REQUEST：%s 不支持参数 %s（可用：%s）"
            % (name, ", ".join(unknown), ", ".join(sorted(allowed)) or "无")
        )


def _bool_arg(args, key, default):
    if key not in args or args.get(key) is None:
        return bool(default)
    value = args.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    raise sw_com.SwError("BAD_REQUEST：参数 %s 必须是布尔值" % key)


# ---------------------------------------------------------------- Win32 错误框（纯 ctypes）

def _pid_exe(pid):
    if os.name != "nt" or not pid:
        return ""
    try:
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        pass
    return ""


def list_sw_error_dialogs():
    """枚举可见的标准对话框（#32770），标题含 错误/Error，且属于 SLDWORKS.exe。"""
    if os.name != "nt":
        return []
    found = []
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
                                       wintypes.LPARAM]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(hwnd, cls, 64)
                if cls.value != "#32770":
                    return True
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                text = title.value or ""
                if not ("错误" in text or "error" in text.lower()):
                    return True
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                exe = _pid_exe(pid.value)
                if not exe.lower().endswith("sldworks.exe"):
                    return True
                found.append({
                    "hwnd": int(hwnd),
                    "title": text,
                    "pid": int(pid.value),
                    "exe": exe,
                })
            except Exception:  # noqa: BLE001
                pass
            return True

        user32.EnumWindows(enum_proc(_cb), 0)
    except Exception:  # noqa: BLE001
        return []
    return found


def _post_close_dialog(hwnd):
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        return bool(user32.PostMessageW(hwnd, 0x0010, 0, 0))
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- COM 只读快照

def _active_sw_direct():
    """只 attach 已运行的 SW，绝不 Dispatch 启动新实例、不调用 connect()/自动恢复。"""
    try:
        return sw_com.com_get_active_object(sw_com.PROGID), ""
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)


def _doc_graphics(doc):
    """返回 (title, docType, paused, readable)；只读属性，不做修改。"""
    title = ""
    dtype = ""
    try:
        title = sw_com.doc_title(doc) or ""
    except Exception:  # noqa: BLE001
        pass
    try:
        dtype = sw_com.DOC_TYPE_NAMES.get(sw_com._doc_type(doc), "")
    except Exception:  # noqa: BLE001
        pass
    try:
        view = sw_com._value(doc, "ActiveView")
    except Exception:  # noqa: BLE001
        return title, dtype, None, False
    if view is None:
        return title, dtype, None, False
    try:
        flag = bool(sw_com._value(view, "EnableGraphicsUpdate"))
        return title, dtype, (not flag), True
    except Exception:  # noqa: BLE001
        return title, dtype, None, False


def _runtime_snapshot(sw):
    """只读收集 COM 侧状态；不修改任何标志。"""
    snap = {
        "swPid": None,
        "docCount": 0,
        "activeDoc": None,
        "commandInProgress": None,
        "commandReadable": False,
        "docs": [],
        "graphicsPaused": [],
        "graphicsUnreadable": [],
        "revision": None,
        "version": None,
    }
    try:
        snap["swPid"] = sw_com.sw_process_id(sw)
    except Exception:  # noqa: BLE001
        pass
    flag, readable = sw_com._read_command_flag(sw)
    snap["commandInProgress"] = flag
    snap["commandReadable"] = bool(readable)
    try:
        active = sw_com._value(sw, "ActiveDoc")
        if active is not None:
            title, dtype, _paused, _ok = _doc_graphics(active)
            snap["activeDoc"] = {"title": title, "type": dtype}
    except Exception:  # noqa: BLE001
        pass
    try:
        docs = sw_com.open_documents(sw)
    except Exception:  # noqa: BLE001
        docs = []
    snap["docCount"] = len(docs)
    for d in docs:
        title, dtype, paused, readable_g = _doc_graphics(d)
        item = {"title": title, "type": dtype, "graphicsPaused": paused, "graphicsReadable": readable_g}
        snap["docs"].append(item)
        if not readable_g:
            snap["graphicsUnreadable"].append(title)
        elif paused:
            snap["graphicsPaused"].append(title)
    try:
        raw = capabilities._read_revision(sw)
        snap["revision"] = "" if raw is None else str(raw)
        snap["version"] = capabilities.evaluate(raw)
    except Exception:  # noqa: BLE001
        pass
    return snap


def _read_marker():
    path = sw_com._com_batch_marker_file()
    info = {"path": path, "exists": os.path.isfile(path), "data": {}, "parseError": None,
            "ownerPid": None, "ownerAlive": False, "stale": False}
    if not info["exists"]:
        return info
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            info["data"] = raw
    except Exception as exc:  # noqa: BLE001
        info["parseError"] = "%s: %s" % (type(exc).__name__, exc)
    owner = info["data"].get("childPid")
    try:
        owner_pid = int(owner) if owner is not None else None
    except Exception:  # noqa: BLE001
        owner_pid = None
    info["ownerPid"] = owner_pid
    info["ownerAlive"] = bool(owner_pid and owner_pid != os.getpid() and sw_com._pid_alive(owner_pid))
    # 与 M4 recover_stale_batch 口径一致：owner 已死（或当前 pid/无 owner）视为遗留标记
    info["stale"] = not info["ownerAlive"]
    return info


def _merge_offline(checks, summary=None):
    return list(checks)


def _version_details(info):
    if not isinstance(info, dict):
        return {}
    return {k: info.get(k) for k in (
        "rawRevision", "major", "label", "verified", "verifiedMajors",
        "verifiedLabels", "bypass", "allowed", "testedBaseline",
    ) if k in info}


# ---------------------------------------------------------------- D7 selftest

@op
def selftest(args):
    """端到端自检：离线环境 + SW COM 连接/版本门禁 + 只读文档读取。不改文档。"""
    return selftest_impl.run(
        args,
        _check_args=_check_args,
        _version_details=_version_details,
        capabilities=capabilities,
        health_checks=health_checks,
        json=json,
        list_sw_error_dialogs=list_sw_error_dialogs,
        os=os,
        paths=paths,
        sw_com=sw_com,
        time=time,
    )
    # 2027-01-01 已进行优化 fp=2fd45c3c impl=packages/core/py/selftest_impl.py=c22be8b1 deps=3db315d2


# ---------------------------------------------------------------- G3 health_check

@op
def health_check(args):
    """只读诊断：离线环境 + SW 连接/版本/COM 标志/M4 marker/图形刷新/模态错误框。"""
    return health_check_impl.run(
        args,
        _active_sw_direct=_active_sw_direct,
        _check_args=_check_args,
        _read_marker=_read_marker,
        _runtime_snapshot=_runtime_snapshot,
        _version_details=_version_details,
        health_checks=health_checks,
        list_sw_error_dialogs=list_sw_error_dialogs,
        time=time,
    )
    # 2027-01-01 已进行优化 fp=679dd776 impl=packages/core/py/health_check_impl.py=eab59ec8 deps=3d4c405b


# ---------------------------------------------------------------- G3 recover

def _clear_marker_if_possible():
    try:
        os.remove(sw_com._com_batch_marker_file())
        return True
    except FileNotFoundError:
        return False
    except Exception:  # noqa: BLE001
        return False


@op
def recover(args):
    """安全无损恢复：关 SW 模态错误框、清遗留 CommandInProgress、恢复图形刷新。

    参数（全部可选）：
      dry_run:true           只报告将做什么，不改任何状态（默认 false）
      dismiss_dialogs:false  不关闭 SW 模态错误框（默认 true）
      force:true             无 marker / marker owner 仍存活时也强制清标志（默认 false；
                             永远不碰仍存活 owner 的 M4 标记）
    不保存/不关闭/不删除文档，不改几何。
    """
    return recover_impl.run(
        args,
        _active_sw_direct=_active_sw_direct,
        _bool_arg=_bool_arg,
        _check_args=_check_args,
        _clear_marker_if_possible=_clear_marker_if_possible,
        _doc_graphics=_doc_graphics,
        _post_close_dialog=_post_close_dialog,
        _read_marker=_read_marker,
        _runtime_snapshot=_runtime_snapshot,
        list_sw_error_dialogs=list_sw_error_dialogs,
        sw_com=sw_com,
        time=time,
    )
    # 2027-01-01 已进行优化 fp=c642997b impl=packages/core/py/recover_impl.py=cc432c36 deps=1c4e2fbe
