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
    _check_args(args, set(), "selftest")
    started = time.perf_counter()
    checks = []
    # 模态错误框先查：有错误框时避免继续 COM 读取被阻塞
    dialogs = list_sw_error_dialogs()
    if dialogs:
        checks.append(health_checks._mk(
            "modal_dialogs", "fail", "SW_MODAL_DIALOG",
            "检测到 %d 个 SW 模态错误框：%s" % (len(dialogs), "；".join(d["title"] for d in dialogs)),
            "调用 recover {dismiss_dialogs:true} 关闭错误框后重试。",
            dialogs=dialogs,
        ))
    else:
        checks.append(health_checks._mk("modal_dialogs", "ok", "", "未发现 SW 模态错误框", ""))

    offline = health_checks.run_offline_checks()
    checks.extend(offline)

    # API 索引（lookup_api 依赖；安装副本可能不含 docs/，缺失只 warn）
    index_path = os.path.join(paths.home_dir(), "docs", "api-index.json")
    if not os.path.isfile(index_path):
        checks.append(health_checks._mk(
            "api_index", "warn", "API_INDEX_MISSING",
            "未找到 API 索引：%s（lookup_api 可能只能走类型库兜底）" % index_path,
            "从仓库同步 docs/api-index.json 到安装副本，或直接使用仓库版。",
            path=index_path, exists=False,
        ))
    else:
        try:
            with open(index_path, "r", encoding="utf-8") as fh:
                index = json.load(fh)
            count = len(index) if hasattr(index, "__len__") else 0
            checks.append(health_checks._mk(
                "api_index", "ok", "", "API 索引可读：%d KB / %d 项" % (
                    max(1, os.path.getsize(index_path) // 1024), count),
                "", path=index_path, count=count, exists=True,
            ))
        except Exception as exc:  # noqa: BLE001
            checks.append(health_checks._mk(
                "api_index", "fail", "API_INDEX_INVALID",
                "API 索引解析失败：%s（%s: %s）" % (index_path, type(exc).__name__, exc),
                "从仓库重新同步 docs/api-index.json。",
                path=index_path, exists=True,
            ))

    live = {"docOpen": None, "docCount": None, "swPid": None, "version": None}
    if dialogs:
        checks.append(health_checks._mk(
            "sw_connect", "fail", "SW_MODAL_DIALOG",
            "存在 SW 模态错误框，跳过 COM 连接自检",
            "先调用 recover 关闭错误框，再重跑 selftest。",
        ))
    else:
        sw = None
        try:
            sw = sw_com.connect()
            live["swPid"] = sw_com.sw_process_id(sw)
            checks.append(health_checks._mk(
                "sw_connect", "ok", "",
                "sw_com.connect() 成功（SW PID %s）" % (live["swPid"] or "?"),
                "", swPid=live["swPid"],
            ))
        except Exception as exc:  # noqa: BLE001
            code = str(exc).partition("：")[0] if isinstance(exc, sw_com.SwError) else "SW_SELFTEST_FAILED"
            checks.append(health_checks._mk(
                "sw_connect", "fail", code or "SW_ERROR",
                "自检连接失败：%s: %s" % (type(exc).__name__, exc),
                "确认 SolidWorks 2024 正常运行后重试；查看桥日志。",
            ))
        if sw is not None:
            info = None
            try:
                info = capabilities.ensure(sw)
            except sw_com.SwError as exc:
                code, _, message = str(exc).partition("：")
                checks.append(health_checks._mk(
                    "sw_version", "fail", code or "SW_HOST_VERSION_UNVERIFIED",
                    message or str(exc),
                    "使用已验收的 SolidWorks 2024（major 32），或确认兼容后更新 capabilities.py 白名单。",
                ))
            if info is not None:
                live["version"] = info
                st = "ok" if info.get("verified") else "warn"
                checks.append(health_checks._mk(
                    "sw_version", st, "" if st == "ok" else "SW_VERSION_UNVERIFIED_BYPASS",
                    "SW 版本 %s（Revision %s，major %s）" % (
                        info.get("label"), info.get("rawRevision") or "?", info.get("major")),
                    "" if st == "ok" else
                    "当前仅由 SW_FORGE_ALLOW_UNVERIFIED_SW=1 放行；长期使用请切回已验收 SW2024 或更新白名单。",
                    **_version_details(info),
                ))
            try:
                doc = sw_com._value(sw, "ActiveDoc")
                docs = sw_com.open_documents(sw)
                live["docOpen"] = doc is not None
                live["docCount"] = len(docs)
                if doc is None:
                    checks.append(health_checks._mk(
                        "sw_read", "ok", "",
                        "SW 已连接；当前无打开文档（selftest 按设计不自建文档）",
                        "", docOpen=False, docCount=len(docs),
                    ))
                else:
                    title = sw_com.doc_title(doc) or ""
                    dtype = sw_com.DOC_TYPE_NAMES.get(sw_com._doc_type(doc), "未知")
                    fcount = -1
                    try:
                        raw = sw_com._value(doc, "GetFeatureCount")
                        fcount = int(raw() if callable(raw) else raw)
                    except Exception:  # noqa: BLE001
                        pass
                    checks.append(health_checks._mk(
                        "sw_read", "ok", "",
                        "只读读取成功：活动文档「%s」（%s，特征 %s 个，共打开 %d 个文档）"
                        % (title, dtype, fcount if fcount >= 0 else "?", len(docs)),
                        "", docOpen=True, docTitle=title, docType=dtype,
                        featureCount=fcount, docCount=len(docs),
                    ))
                # M4 标志可读性（只读，不修改）
                flag, readable = sw_com._read_command_flag(sw)
                if readable and flag:
                    checks.append(health_checks._mk(
                        "com_flag", "warn", "SW_COM_COMMAND_IN_PROGRESS",
                        "CommandInProgress=True（selftest 自身不修改标志）",
                        "若刚有 op 超时/中断，调用 recover 并重查；不要并发发写 op。",
                        commandInProgress=True,
                    ))
                elif readable:
                    checks.append(health_checks._mk(
                        "com_flag", "ok", "", "CommandInProgress=False（可读）", "",
                        commandInProgress=False,
                    ))
                else:
                    checks.append(health_checks._mk(
                        "com_flag", "warn", "SW_COM_FLAG_UNREADABLE",
                        "读不到 CommandInProgress 标志",
                        "确认 SW 未处于模态对话框/忙状态，必要时调用 recover。",
                    ))
            except Exception as exc:  # noqa: BLE001
                checks.append(health_checks._mk(
                    "sw_read", "fail", "SW_READ_FAILED",
                    "只读读取文档状态失败：%s: %s" % (type(exc).__name__, exc),
                    "检查 SW 是否卡在模态框/忙碌；必要时先调用 recover 再重试。",
                ))

    summary = health_checks.summary(checks)
    return {
        "ok": summary["ok"],
        "passed": summary["ok"],
        "checks": checks,
        "summary": summary,
        "live": live,
        "elapsedMs": int((time.perf_counter() - started) * 1000),
        "note": "selftest 只做环境与只读探测，不打开/关闭/保存任何文档",
    }
    # 2027-01-01 已进行优化 fp=ec1e8558


# ---------------------------------------------------------------- G3 health_check

@op
def health_check(args):
    """只读诊断：离线环境 + SW 连接/版本/COM 标志/M4 marker/图形刷新/模态错误框。"""
    _check_args(args, set(), "health_check")
    started = time.perf_counter()
    checks = []
    diagnostics = {
        "model": health_checks.run_offline_checks(),
        "swRunning": False,
        "modalDialogs": [],
        "marker": None,
        "runtime": None,
        "graphicsPausedDocs": [],
    }
    dialogs = list_sw_error_dialogs()
    diagnostics["modalDialogs"] = dialogs
    if dialogs:
        checks.append(health_checks._mk(
            "modal_dialogs", "fail", "SW_MODAL_DIALOG",
            "检测到 %d 个 SW 模态错误框：%s" % (len(dialogs), "；".join(d["title"] for d in dialogs)),
            "调用 recover {dismiss_dialogs:true} 关闭 SW 错误框；若错误框反复出现需检查 SW 具体报错。",
            dialogs=dialogs,
        ))
    else:
        checks.append(health_checks._mk("modal_dialogs", "ok", "", "未发现 SW 模态错误框", ""))

    marker = _read_marker()
    diagnostics["marker"] = marker
    if not marker["exists"]:
        checks.append(health_checks._mk("batch_marker", "ok", "", "无 M4 遗留标记", "",
                                        path=marker["path"]))
    elif marker["stale"]:
        checks.append(health_checks._mk(
            "batch_marker", "warn", "STALE_BATCH_MARKER",
            "发现遗留 M4 标记（owner pid=%s 已退出%s）：%s"
            % (marker["ownerPid"], "，JSON 解析失败：%s" % marker["parseError"] if marker["parseError"] else "",
               marker["path"]),
            "调用 recover 安全恢复遗留 CommandInProgress/图形刷新并清理标记（先 dry_run 可预演）。",
            path=marker["path"], ownerPid=marker["ownerPid"], op=marker["data"].get("op"),
        ))
    else:
        checks.append(health_checks._mk(
            "batch_marker", "warn", "BATCH_MARKER_OWNER_ALIVE",
            "M4 标记存在且 owner pid=%s 仍存活（op=%s）；可能正有写 op 在执行"
            % (marker["ownerPid"], marker["data"].get("op")),
            "等当前 op 结束后复查；recover 不会碰仍存活 owner 的批量标志。",
            path=marker["path"], ownerPid=marker["ownerPid"], op=marker["data"].get("op"),
        ))

    if dialogs:
        checks.append(health_checks._mk(
            "sw_runtime", "fail", "SW_MODAL_DIALOG",
            "存在模态错误框，为避免 COM 阻塞未探测 SW 运行状态",
            "先调用 recover {dismiss_dialogs:true} 关闭错误框后再体检。",
        ))
    else:
        sw, err = _active_sw_direct()
        if sw is None:
            checks.append(health_checks._mk(
                "sw_runtime", "fail", "SW_NOT_RUNNING",
                "未连接到正在运行的 SolidWorks（%s）" % (err or "GetActiveObject 失败"),
                "手动打开 SolidWorks 2024 后重试；health_check 不会自动启动/关闭 SW。",
            ))
        else:
            diagnostics["swRunning"] = True
            try:
                snap = _runtime_snapshot(sw)
            except Exception as exc:  # noqa: BLE001
                snap = None
                checks.append(health_checks._mk(
                    "sw_runtime", "fail", "SW_HEALTH_READ_FAILED",
                    "读取 SW 状态失败：%s: %s" % (type(exc).__name__, exc),
                    "检查 SW 是否有模态框或忙碌；必要时调用 recover 后再查。",
                ))
            if snap is not None:
                diagnostics["runtime"] = snap
                diagnostics["graphicsPausedDocs"] = snap["graphicsPaused"]
                ver = snap.get("version") or {}
                if not ver:
                    checks.append(health_checks._mk(
                        "sw_version", "fail", "SW_HOST_VERSION_UNVERIFIED",
                        "读不到 SW RevisionNumber，无法判定版本门禁",
                        "确认 SolidWorks 已完全启动并响应 COM，再重试体检。",
                    ))
                elif ver.get("allowed"):
                    st = "ok" if ver.get("verified") else "warn"
                    checks.append(health_checks._mk(
                        "sw_version", st, "" if st == "ok" else "SW_VERSION_UNVERIFIED_BYPASS",
                        "SW 版本 %s（Revision %s，major %s）" % (
                            ver.get("label"), ver.get("rawRevision") or "?", ver.get("major")),
                        "" if st == "ok" else
                        "当前仅由 SW_FORGE_ALLOW_UNVERIFIED_SW=1 放行；长期使用请切回已验收 SW2024 或更新白名单。",
                        **_version_details(ver),
                    ))
                else:
                    checks.append(health_checks._mk(
                        "sw_version", "fail", ver.get("code") or "SW_HOST_VERSION_UNVERIFIED",
                        ver.get("message") or "SolidWorks 主机版本未验证",
                        "使用已验收的 SolidWorks 2024（major 32），或确认兼容后更新 capabilities.py 白名单。",
                        **_version_details(ver),
                    ))
                if not snap["commandReadable"]:
                    checks.append(health_checks._mk(
                        "com_state", "warn", "SW_COM_FLAG_UNREADABLE",
                        "读不到 CommandInProgress（SW PID %s，文档 %d 个）" % (snap["swPid"], snap["docCount"]),
                        "确认 SW 未卡在模态状态；可尝试 recover 后再查。",
                        **{k: snap.get(k) for k in ("swPid", "docCount", "activeDoc")},
                    ))
                elif snap["commandInProgress"]:
                    checks.append(health_checks._mk(
                        "com_state", "fail", "SW_COM_COMMAND_IN_PROGRESS",
                        "CommandInProgress=True（SW PID %s，文档 %d 个）"
                        % (snap["swPid"], snap["docCount"]),
                        "若没有其他 op 正在跑，调用 recover（owner 存活时需确认无并发后再用 force）；"
                        "recover 会复位标志并回读。",
                        **{k: snap.get(k) for k in ("swPid", "docCount", "activeDoc")},
                    ))
                else:
                    checks.append(health_checks._mk(
                        "com_state", "ok", "",
                        "CommandInProgress=False（SW PID %s，文档 %d 个）"
                        % (snap["swPid"], snap["docCount"]),
                        "", **{k: snap.get(k) for k in ("swPid", "docCount", "activeDoc")},
                    ))
                if snap["graphicsPaused"]:
                    checks.append(health_checks._mk(
                        "graphics_state", "warn", "SW_GRAPHICS_PAUSED",
                        "有 %d 个文档的活动视图 EnableGraphicsUpdate=False：%s"
                        % (len(snap["graphicsPaused"]), "；".join(snap["graphicsPaused"])),
                        "通常是上次 M4 写 op 中断遗留；调用 recover 恢复刷新并重绘。",
                        docs=snap["graphicsPaused"],
                    ))
                elif snap["graphicsUnreadable"]:
                    checks.append(health_checks._mk(
                        "graphics_state", "warn", "SW_GRAPHICS_UNREADABLE",
                        "有 %d 个文档读不到 ActiveView.EnableGraphicsUpdate：%s"
                        % (len(snap["graphicsUnreadable"]), "；".join(snap["graphicsUnreadable"])),
                        "确认这些文档未处于压缩/隐藏状态；必要时 recover 后再查。",
                        docs=snap["graphicsUnreadable"],
                    ))
                else:
                    checks.append(health_checks._mk(
                        "graphics_state", "ok", "",
                        "打开文档的活动视图刷新标志正常（文档 %d 个）" % snap["docCount"],
                        "",
                    ))

    summary = health_checks.summary(checks)
    return {
        "ok": summary["ok"],
        "passed": summary["ok"],
        "checks": checks,
        "summary": summary,
        "diagnostics": diagnostics,
        "elapsedMs": int((time.perf_counter() - started) * 1000),
        "note": "health_check 只读，不修改任何 SW 标志或文档；修复请调用 recover",
    }
    # 2027-01-01 已进行优化 fp=aac625fd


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
    _check_args(args, {"dry_run", "dismiss_dialogs", "force"}, "recover")
    started = time.perf_counter()
    dry_run = _bool_arg(args, "dry_run", False)
    dismiss_dialogs = _bool_arg(args, "dismiss_dialogs", True)
    force = _bool_arg(args, "force", False)

    actions = []
    warnings = []
    errors = []

    dialogs_before = list_sw_error_dialogs()
    dialogs_after = list(dialogs_before)
    dismissed = []
    if dialogs_before:
        if dismiss_dialogs and not dry_run:
            for d in dialogs_before:
                if _post_close_dialog(d.get("hwnd")):
                    actions.append("已请求关闭 SW 模态错误框：%s（hwnd=%s）"
                                   % (d.get("title"), d.get("hwnd")))
            time.sleep(0.3)
            dialogs_after = list_sw_error_dialogs()
            before_hwnds = {d.get("hwnd") for d in dialogs_before}
            after_hwnds = {d.get("hwnd") for d in dialogs_after}
            dismissed = [d for d in dialogs_before if d.get("hwnd") not in after_hwnds]
            if dialogs_after:
                warnings.append("仍有 %d 个 SW 模态错误框未关闭：%s"
                                % (len(dialogs_after), "；".join(d["title"] for d in dialogs_after)))
        elif dry_run:
            actions.append("将关闭 %d 个 SW 模态错误框：%s"
                           % (len(dialogs_before), "；".join(d["title"] for d in dialogs_before)))
        else:
            warnings.append("检测到 %d 个 SW 模态错误框但 dismiss_dialogs=false，未处理"
                            % len(dialogs_before))

    marker = _read_marker()
    before = {"marker": marker, "swRunning": False, "commandInProgress": None,
              "docs": [], "graphicsPausedDocs": [], "modalDialogs": dialogs_before}
    after = {"marker": marker, "swRunning": False, "commandInProgress": None,
             "docs": [], "graphicsPausedDocs": [], "modalDialogs": dialogs_after}
    result = {
        "ok": True,
        "dryRun": dry_run,
        "dismissDialogs": dismiss_dialogs,
        "force": force,
        "changed": False,
        "actions": actions,
        "warnings": warnings,
        "errors": errors,
        "dialogs": {"before": dialogs_before, "after": dialogs_after, "dismissed": dismissed},
        "before": before,
        "after": after,
        "elapsedMs": 0,
    }

    owner_alive = bool(marker["exists"] and marker["ownerAlive"])
    stale = bool(marker["exists"] and marker["stale"])
    can_flags = (not owner_alive) and (stale or force)
    marker_cleared = False

    if dialogs_after and not dry_run:
        # 仍有模态框：不做 COM 读取/恢复，避免挂起；保留现状
        warnings.append("存在未关闭的 SW 模态错误框，跳过 COM 标志检查/恢复（避免阻塞）")
        result["ok"] = True
        result["marker"] = {"exists": marker["exists"], "stale": marker["stale"],
                            "ownerAlive": marker["ownerAlive"], "cleared": False,
                            "path": marker["path"]}
        result["elapsedMs"] = int((time.perf_counter() - started) * 1000)
        return result

    sw, err = (None, "已存在未关闭的 SW 模态错误框") if dialogs_after else _active_sw_direct()
    if sw is None:
        before["swRunning"] = after["swRunning"] = False
        if dialogs_after:
            pass
        elif marker["exists"] and stale and not dry_run:
            if _clear_marker_if_possible():
                actions.append("SW 未运行，遗留 M4 标记已清理：%s" % marker["path"])
                marker_cleared = True
            else:
                warnings.append("SW 未运行；清理遗留 M4 标记失败：%s" % marker["path"])
        elif marker["exists"] and stale and dry_run:
            actions.append("将清理遗留 M4 标记（SW 未运行）：%s" % marker["path"])
        elif not marker["exists"]:
            warnings.append("未连接到正在运行的 SolidWorks（%s）" % (err or "GetActiveObject 失败"))
    else:
        before["swRunning"] = after["swRunning"] = True
        snap_before = _runtime_snapshot(sw)
        before["commandInProgress"] = snap_before["commandInProgress"]
        before["docs"] = snap_before["docs"]
        before["graphicsPausedDocs"] = snap_before["graphicsPaused"]

        # 1) 关闭模态框成功后再碰 COM；这里已经无 dialogs_after
        if owner_alive:
            warnings.append("M4 标记 owner pid=%s 仍存活（op=%s），不重置 CommandInProgress/图形刷新"
                            % (marker["ownerPid"], marker["data"].get("op")))
            if force:
                warnings.append("force=true 也不覆盖仍存活 owner 的批量标志；等当前 op 结束后再恢复")
        elif snap_before["commandInProgress"] is None:
            warnings.append("读不到 CommandInProgress，未改动")
        elif snap_before["commandInProgress"] is True:
            if can_flags:
                if dry_run:
                    actions.append("将复位 CommandInProgress=True → False 并回读")
                else:
                    try:
                        cur, ok = sw_com._set_command_flag(sw, False)
                        if not ok or cur is not False:
                            raise RuntimeError("CommandInProgress 回读为 %r（期望 False）" % (cur,))
                        actions.append("已复位 CommandInProgress=True → False（回读确认）")
                    except Exception as exc:  # noqa: BLE001
                        errors.append("CommandInProgress 复位失败：%s: %s" % (type(exc).__name__, exc))
                        warnings.append("CommandInProgress 恢复失败，保留 M4 标记以便重试")
            else:
                warnings.append("CommandInProgress=True，但无遗留 M4 标记（owner 存活或缺失）；"
                                "确认没有并发 op 后可传 force=true 复位")

        # 2) 恢复活动视图刷新
        docs_now = sw_com.open_documents(sw)
        for d in docs_now:
            title, dtype, paused, readable = _doc_graphics(d)
            if not readable:
                if _doc_graphics(d)[2] is None:
                    # 区分：没有 ActiveView / 读不到，只记录不硬改
                    warnings.append("文档「%s」读不到 ActiveView.EnableGraphicsUpdate，跳过恢复" % title)
                continue
            if not paused:
                continue
            if owner_alive or not can_flags:
                if not owner_alive:
                    warnings.append("文档「%s」图形刷新已暂停，但无遗留 M4 标记；"
                                    "确认无并发后可用 force=true 恢复" % title)
                continue
            if dry_run:
                actions.append("将恢复文档「%s」的 EnableGraphicsUpdate=True 并重绘" % title)
                continue
            try:
                view = sw_com._value(d, "ActiveView")
                if view is None:
                    warnings.append("文档「%s」没有 ActiveView，跳过图形刷新恢复" % title)
                    continue
                view.EnableGraphicsUpdate = True
                after_flag = bool(sw_com._value(view, "EnableGraphicsUpdate"))
                if not after_flag:
                    raise RuntimeError("EnableGraphicsUpdate 回读仍为 False")
                redraw_ok = True
                try:
                    rd = sw_com._value(d, "GraphicsRedraw2")
                    if callable(rd):
                        rd()
                except Exception as exc:  # noqa: BLE001
                    redraw_ok = False
                    warnings.append("文档「%s」置回 EnableGraphicsUpdate=True，但 GraphicsRedraw2 失败：%s"
                                    % (title, exc))
                actions.append("已恢复文档「%s」的 EnableGraphicsUpdate=True（回读确认%s）"
                               % (title, "，已重绘" if redraw_ok else "，重绘失败"))
            except Exception as exc:  # noqa: BLE001
                errors.append("文档「%s」图形刷新恢复失败：%s: %s"
                              % (title, type(exc).__name__, exc))

        # 3) 回读恢复后状态（dry_run 不改任何状态，不做“恢复后”失败判定）
        if not dry_run:
            snap_after = _runtime_snapshot(sw)
            after["commandInProgress"] = snap_after["commandInProgress"]
            after["docs"] = snap_after["docs"]
            after["graphicsPausedDocs"] = snap_after["graphicsPaused"]
            if snap_after["commandInProgress"] is True and can_flags:
                errors.append("恢复后 CommandInProgress 仍为 True")
            still_paused = snap_after["graphicsPaused"]
            if still_paused and can_flags:
                errors.append("恢复后仍有文档图形刷新暂停：%s" % "；".join(still_paused))
            elif still_paused and not can_flags:
                warnings.append("恢复后仍有文档图形刷新暂停（未满足恢复条件，未改动）：%s"
                                % "；".join(still_paused))

        # 4) 仅在无错误且无遗留暂停时清理遗留 M4 标记
        if marker["exists"] and stale:
            if dry_run:
                actions.append("将清理遗留 M4 标记：%s" % marker["path"])
            elif errors:
                warnings.append("恢复存在失败项，保留 M4 标记：%s" % marker["path"])
            else:
                if _clear_marker_if_possible():
                    actions.append("已清理遗留 M4 标记：%s" % marker["path"])
                    marker_cleared = True
                else:
                    warnings.append("清理遗留 M4 标记失败：%s" % marker["path"])

    # 最终 marker 状态
    final_marker = _read_marker() if not dry_run else marker
    after["marker"] = final_marker
    result["marker"] = {
        "exists": final_marker["exists"],
        "stale": final_marker["stale"],
        "ownerAlive": final_marker["ownerAlive"],
        "cleared": bool(marker_cleared),
        "path": final_marker["path"],
        "op": final_marker["data"].get("op"),
    }
    result["changed"] = (not dry_run) and (
        bool(dismissed) or marker_cleared or any(
            a.startswith("已") for a in actions
        )
    )
    result["ok"] = len(errors) == 0
    result["passed"] = result["ok"]
    result["elapsedMs"] = int((time.perf_counter() - started) * 1000)
    result["note"] = "recover 只关闭错误框/复位遗留标志/恢复刷新；不保存、不关闭、不删除文档，不改几何"
    return result
    # 2027-01-01 已进行优化 fp=8412dcc5
