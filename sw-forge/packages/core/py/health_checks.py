# -*- coding: utf-8 -*-
"""health_checks —— sw-forge 只读环境体检（S5 doctor.py / D7 selftest / G3 health_check 共用）。

纯标准库 + paths/capabilities；不打开、不关闭、不清理、不写入任何 SolidWorks 文档，
也不在工作目录里创建探测文件。Windows 专属探测（注册表/版本信息/COM）在其它平台
降级为 warn，不抛异常。

统一检查项形状：
    {id, status, code, message, remediation}
status = "ok" | "warn" | "fail"；remediation 仅 warn/fail 时给出可执行动作。
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import sys

import capabilities
import paths

_IS_WIN = os.name == "nt"


def _mk(check_id, status, code="", message="", remediation="", **details):
    out = {
        "id": check_id,
        "status": status,
        "code": code,
        "message": message,
        "remediation": remediation,
    }
    if details:
        out["details"] = details
    return out


def _config(paths_module=paths):
    try:
        return paths_module.config()
    except Exception:  # noqa: BLE001
        return {}


# ---------------------------------------------------------------- SolidWorks 位置/版本

def _registry_sw_candidates():
    """从注册表读 SLDWORKS.exe 候选：App Paths + SolidWorks 版本键 Setup。"""
    if not _IS_WIN:
        return []
    out = []
    try:
        import winreg
    except Exception:  # noqa: BLE001
        return out
    for root, sub in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\SLDWORKS.exe"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\SLDWORKS.exe"),
    ):
        try:
            with winreg.OpenKey(root, sub) as key:
                value, _ = winreg.QueryValueEx(key, None)
                if value:
                    out.append(str(value).strip('"'))
        except OSError:
            pass
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for base in (r"SOFTWARE\SolidWorks", r"SOFTWARE\WOW6432Node\SolidWorks"):
            try:
                with winreg.OpenKey(root, base) as key:
                    count = winreg.QueryInfoKey(key)[0]
                    for i in range(count):
                        name = winreg.EnumKey(key, i)
                        for leaf, value_name in (
                            (name + r"\Setup", "SolidWorks Folder"),
                            (name + r"\Setup", "SolidWorks Exe"),
                        ):
                            try:
                                with winreg.OpenKey(key, leaf) as setup:
                                    value, _ = winreg.QueryValueEx(setup, value_name)
                                    if not value:
                                        continue
                                    text = str(value)
                                    if text.lower().endswith(".exe"):
                                        out.append(text)
                                    else:
                                        out.append(os.path.join(text, "SLDWORKS.exe"))
                            except OSError:
                                pass
            except OSError:
                pass
    return out


def _sw_exe_candidates():
    cfg = _config()
    out = []
    env_exe = os.environ.get("SW_EXE", "").strip()
    if env_exe:
        out.append(os.path.expanduser(os.path.expandvars(env_exe)))
    import paths as _p
    try:
        cfg_exe = _p.sw_exe()
    except Exception:  # noqa: BLE001
        cfg_exe = ""
    if cfg_exe:
        out.append(cfg_exe)
    out.extend(_registry_sw_candidates())
    for drive in ("C:", "D:", "E:", "F:"):
        for base in (
            rf"{drive}\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe",
            rf"{drive}\SolidWorks\SOLIDWORKS\SLDWORKS.exe",
            rf"{drive}\solidworks2024\SOLIDWORKS\SLDWORKS.exe",
            rf"{drive}\SW\SOLIDWORKS\SLDWORKS.exe",
        ):
            out.append(base)
    seen = set()
    uniq = []
    for p in out:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return uniq


def find_sw_exe():
    for path in _sw_exe_candidates():
        if path and os.path.isfile(path):
            return os.path.abspath(path)
    return ""


def file_version(path):
    """读 Windows PE 的 ProductVersion/FileVersion（不依赖 pywin32）。"""
    if not path or not os.path.isfile(path) or not _IS_WIN:
        return {"productVersion": "", "fileVersion": ""}
    try:
        from ctypes import wintypes

        class _VSFixed(ctypes.Structure):
            _fields_ = [
                ("dwSignature", ctypes.c_uint32),
                ("dwStrucVersion", ctypes.c_uint32),
                ("dwFileVersionMS", ctypes.c_uint32),
                ("dwFileVersionLS", ctypes.c_uint32),
                ("dwProductVersionMS", ctypes.c_uint32),
                ("dwProductVersionLS", ctypes.c_uint32),
                ("dwFileFlagsMask", ctypes.c_uint32),
                ("dwFileFlags", ctypes.c_uint32),
                ("dwFileOS", ctypes.c_uint32),
                ("dwFileType", ctypes.c_uint32),
                ("dwFileSubtype", ctypes.c_uint32),
                ("dwFileDateMS", ctypes.c_uint32),
                ("dwFileDateLS", ctypes.c_uint32),
            ]

        ver = ctypes.WinDLL("version", use_last_error=True)
        ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        ver.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
        ver.GetFileVersionInfoW.restype = wintypes.BOOL
        ver.VerQueryValueW.argtypes = [
            wintypes.LPCVOID, wintypes.LPCWSTR,
            ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.UINT),
        ]
        ver.VerQueryValueW.restype = wintypes.BOOL

        size = int(ver.GetFileVersionInfoSizeW(path, None))
        if size <= 0:
            return {"productVersion": "", "fileVersion": ""}
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return {"productVersion": "", "fileVersion": ""}
        ptr = wintypes.LPVOID()
        length = wintypes.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return {"productVersion": "", "fileVersion": ""}
        if not ptr.value or length.value < ctypes.sizeof(_VSFixed):
            return {"productVersion": "", "fileVersion": ""}
        info = ctypes.cast(ptr, ctypes.POINTER(_VSFixed)).contents

        def _fmt(ms, ls):
            return "%d.%d.%d.%d" % (
                (ms >> 16) & 0xFFFF, ms & 0xFFFF,
                (ls >> 16) & 0xFFFF, ls & 0xFFFF,
            )
        return {
            "productVersion": _fmt(info.dwProductVersionMS, info.dwProductVersionLS),
            "fileVersion": _fmt(info.dwFileVersionMS, info.dwFileVersionLS),
        }
    except Exception:  # noqa: BLE001
        return {"productVersion": "", "fileVersion": ""}


# ---------------------------------------------------------------- 单项检查

def check_python():
    ver = sys.version_info
    bits = 64 if sys.maxsize > 2 ** 32 else 32
    exe = sys.executable or "python"
    msg = "Python %d.%d.%d（%d 位）· %s" % (ver.major, ver.minor, ver.micro, bits, exe)
    if (ver.major, ver.minor) < (3, 9):
        return _mk(
            "python", "fail", "PYTHON_TOO_OLD", msg,
            "安装 Python 3.10+（建议 3.12 64 位）并用该解释器运行 sw-forge 桥。",
            version=platform.python_version(), bits=bits, executable=exe,
        )
    if bits != 64:
        return _mk(
            "python", "fail", "PYTHON_ARCH_32", msg,
            "SolidWorks COM 需要 64 位 Python；请安装/改用 64 位解释器。",
            version=platform.python_version(), bits=bits, executable=exe,
        )
    return _mk("python", "ok", "", msg, "", version=platform.python_version(), bits=bits, executable=exe)


def check_pywin32():
    try:
        import win32com.client  # noqa: F401
        import pythoncom  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return _mk(
            "pywin32", "fail", "PYWIN32_MISSING",
            "缺少 pywin32（%s）" % (type(exc).__name__,),
            "用装了 pywin32 的解释器运行桥（如 D:\\Python\\python.exe），或执行："
            "%s -m pip install pywin32" % (sys.executable or "python"),
        )
    return _mk("pywin32", "ok", "", "pywin32（pythoncom / win32com）可用", "")


def check_solidworks_install():
    exe = find_sw_exe()
    if not exe:
        return _mk(
            "solidworks_install", "fail", "SW_EXE_NOT_FOUND",
            "未找到 SLDWORKS.exe（已查环境变量 SW_EXE、配置 sw_exe、注册表与常见安装目录）",
            "确认已安装 SolidWorks；或在 %APPDATA%\\sw-forge\\config.json 设置 \"sw_exe\"，"
            "或设置环境变量 SW_EXE 指向 SLDWORKS.exe。",
        )
    vers = file_version(exe)
    raw = vers.get("fileVersion") or vers.get("productVersion") or ""
    major = capabilities.parse_major(raw)
    label = capabilities.label_of(major) if major else "版本未知"
    info = capabilities.evaluate(raw) if raw else None
    details = {"exe": exe, **vers, "major": major, "label": label}
    if info is not None and not info.get("verified"):
        return _mk(
            "solidworks_install", "warn", "SW_VERSION_UNVERIFIED",
            "找到 %s（%s，%s），不在已验收主版本 %s 内"
            % (exe, raw, label, info.get("verifiedMajors")),
            "优先使用已验收的 SolidWorks 2024（major 32）；确认兼容可设 "
            "SW_FORGE_ALLOW_UNVERIFIED_SW=1 或更新 capabilities.py 白名单。",
            **details,
        )
    return _mk(
        "solidworks_install", "ok", "",
        "找到 %s（%s，%s）" % (exe, raw or "版本未知", label),
        "", **details,
    )


def check_com_registration():
    if not _IS_WIN:
        return _mk("com_progid", "warn", "NOT_WINDOWS",
                   "非 Windows 平台，跳过 COM ProgID 注册检查",
                   "在装有 SolidWorks 的 Windows 主机上运行。")
    try:
        import winreg
    except Exception as exc:  # noqa: BLE001
        return _mk("com_progid", "fail", "WINREG_UNAVAILABLE",
                   "无法导入 winreg：%s" % exc,
                   "使用 Windows 官方 Python 运行体检。")
    progid = paths.sw_progid()
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + r"\CLSID") as key:
            clsid, _ = winreg.QueryValueEx(key, None)
    except OSError as exc:
        return _mk(
            "com_progid", "fail", "COM_NOT_REGISTERED",
            "COM ProgID %s 未注册（%s）" % (progid, exc),
            "重新运行 SolidWorks 安装修复，或确认 %s 的 CLSID 已注册；"
            "必要时以管理员身份注册 COM 组件。" % progid,
            progid=progid,
        )
    clsid = str(clsid or "").strip()
    if not clsid:
        return _mk(
            "com_progid", "fail", "COM_NOT_REGISTERED",
            "%s\\CLSID 为空" % progid,
            "重新运行 SolidWorks 安装修复/注册 COM。",
            progid=progid,
        )
    return _mk(
        "com_progid", "ok", "",
        "COM ProgID %s 已注册（CLSID %s）" % (progid, clsid),
        "", clsid=clsid, progid=progid,
    )


def check_config_file():
    path = paths.config_file()
    if not os.path.isfile(path):
        return _mk(
            "config", "ok", "",
            "未找到配置文件（可选，将使用默认值）：%s" % path,
            "", path=path, exists=False,
        )
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        return _mk(
            "config", "fail", "CONFIG_INVALID",
            "配置文件无法解析：%s（%s: %s）" % (path, type(exc).__name__, exc),
            "修正或删除该 JSON 文件；可用键：home、work、python、sw_exe、sw_progid、bridge_port、out/shots/logs/tests/reclaim。",
            path=path, exists=True,
        )
    if not isinstance(data, dict):
        return _mk(
            "config", "fail", "CONFIG_INVALID",
            "配置文件顶层必须是 JSON 对象：%s" % path,
            "把配置改为 {\"key\": \"value\"} 形式的 JSON 对象。",
            path=path, exists=True,
        )
    return _mk(
        "config", "ok", "",
        "配置文件可读且 JSON 合法：%s（%d 个键）" % (path, len(data)),
        "", path=path, exists=True, keys=sorted(str(k) for k in data.keys()),
    )


def check_work_dir():
    work = paths.work_dir()
    if os.path.exists(work):
        if not os.path.isdir(work):
            return _mk(
                "work_dir", "fail", "WORK_DIR_NOT_DIR",
                "工作目录路径不是目录：%s" % work,
                "修改 SW_FORGE_WORK 或配置 work 指向一个可写目录。",
                path=work, exists=True,
            )
        if not os.access(work, os.W_OK):
            return _mk(
                "work_dir", "fail", "WORK_DIR_NOT_WRITABLE",
                "工作目录不可写：%s" % work,
                "修正目录权限，或修改 SW_FORGE_WORK / 配置 work 指向可写目录。",
                path=work, exists=True,
            )
        return _mk(
            "work_dir", "ok", "",
            "工作目录存在且可写：%s" % work,
            "", path=work, exists=True,
        )
    # 不存在时只检查最近已存在祖先目录的可写性，绝不创建任何目录/探测文件
    parent = work
    while parent and not os.path.exists(parent):
        nxt = os.path.dirname(parent)
        if nxt == parent:
            break
        parent = nxt
    if parent and os.path.isdir(parent) and os.access(parent, os.W_OK):
        return _mk(
            "work_dir", "ok", "",
            "工作目录尚未创建，父目录可写（首次写入时自动创建）：%s" % work,
            "", path=work, exists=False, parent=parent,
        )
    return _mk(
        "work_dir", "fail", "WORK_DIR_NOT_WRITABLE",
        "工作目录不存在且父目录不可写：%s（最近存在：%s）" % (work, parent or "无"),
        "设置 SW_FORGE_WORK / 配置 work 到可写目录，或修正父目录权限。",
        path=work, exists=False, parent=parent,
    )


def _template_file_counts(directory):
    part = drawing = assembly = 0
    try:
        for root, _dirs, files in os.walk(directory):
            for name in files:
                low = name.lower()
                if low.endswith(".prtdot"):
                    part += 1
                elif low.endswith(".drwdot"):
                    drawing += 1
                elif low.endswith(".asmdot"):
                    assembly += 1
    except OSError:
        pass
    return {"partTemplates": part, "drawingTemplates": drawing, "assemblyTemplates": assembly}


def _auto_template_dirs():
    roots = []
    pd = os.environ.get("ProgramData") or r"C:\ProgramData"
    roots.append(os.path.join(pd, "SOLIDWORKS"))
    roots.append(r"C:\Users\Public\Documents\SOLIDWORKS")
    found = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for cur, dirs, _files in os.walk(root):
            if os.path.basename(cur).lower() == "templates":
                found.append(cur)
                dirs[:] = []
                continue
            # 限制搜索深度，避免扫整个用户文档目录
            rel = os.path.relpath(cur, root)
            depth = 0 if rel == "." else len(rel.split(os.sep))
            if depth >= 3:
                dirs[:] = []
    return found


def check_templates():
    cfg = _config()
    explicit = ""
    source = ""
    env_dir = os.environ.get("SW_FORGE_DRAWING_TEMPLATE_DIR", "").strip()
    if env_dir:
        explicit, source = env_dir, "env:SW_FORGE_DRAWING_TEMPLATE_DIR"
    else:
        for key in ("templates", "templateDir", "drawingTemplateDir"):
            val = cfg.get(key)
            if isinstance(val, str) and val.strip():
                explicit, source = val.strip(), "config:%s" % key
                break
    if explicit:
        path = os.path.abspath(os.path.expanduser(os.path.expandvars(explicit)))
        if not os.path.isdir(path):
            return _mk(
                "templates", "fail", "TEMPLATE_DIR_MISSING",
                "显式模板目录不存在：%s（来源 %s）" % (path, source),
                "修正配置/环境变量，或删除该覆盖让程序自动探测 SolidWorks 模板目录。",
                source=source, path=path,
            )
        counts = _template_file_counts(path)
        total = sum(counts.values())
        if total <= 0:
            return _mk(
                "templates", "warn", "TEMPLATE_FILES_MISSING",
                "模板目录存在但没有 .prtdot/.drwdot/.asmdot 文件：%s" % path,
                "在 SolidWorks 选项里确认默认模板目录，或放入零件/工程图模板。",
                source=source, path=path, **counts,
            )
        return _mk(
            "templates", "ok", "",
            "模板目录可用：%s（零件 %d / 工程图 %d / 装配 %d）"
            % (path, counts["partTemplates"], counts["drawingTemplates"], counts["assemblyTemplates"]),
            "", source=source, path=path, **counts,
        )
    dirs = _auto_template_dirs()
    best = None
    for d in dirs:
        counts = _template_file_counts(d)
        if sum(counts.values()) > 0:
            best = (d, counts)
            break
    if best:
        d, counts = best
        return _mk(
            "templates", "ok", "",
            "模板目录可用：%s（零件 %d / 工程图 %d / 装配 %d）"
            % (d, counts["partTemplates"], counts["drawingTemplates"], counts["assemblyTemplates"]),
            "", source="auto", path=d, **counts,
        )
    if dirs:
        return _mk(
            "templates", "warn", "TEMPLATE_FILES_MISSING",
            "找到模板目录但里面没有模板文件：%s" % "；".join(dirs),
            "在 SolidWorks 选项里确认默认模板目录，或放入零件/工程图模板；"
            "也可设置 SW_FORGE_DRAWING_TEMPLATE_DIR 指定目录。",
            source="auto", dirs=dirs,
        )
    return _mk(
        "templates", "fail", "TEMPLATE_DIR_MISSING",
        "未找到 SolidWorks 模板目录（已查 ProgramData\\SOLIDWORKS 与公共文档\\SOLIDWORKS）",
        "在 SolidWorks 里设置默认模板目录，或设置 SW_FORGE_DRAWING_TEMPLATE_DIR 指向模板目录。",
        source="auto",
    )


def run_offline_checks():
    return [
        check_python(),
        check_pywin32(),
        check_solidworks_install(),
        check_com_registration(),
        check_config_file(),
        check_work_dir(),
        check_templates(),
    ]


# ---------------------------------------------------------------- 实时探测（doctor --live）

def resolve_bridge_port():
    env_port = os.environ.get("SW_BRIDGE_PORT", "").strip()
    if env_port.isdigit():
        return int(env_port)
    cfg = _config()
    cfg_port = cfg.get("bridge_port")
    try:
        if cfg_port is not None and str(cfg_port).isdigit():
            return int(str(cfg_port))
    except Exception:  # noqa: BLE001
        pass
    port_file = os.path.join(paths.home_dir(), "tools", "sw-forge-bridge", ".bridge-port")
    try:
        with open(port_file, "r", encoding="utf-8") as fh:
            raw = fh.read().strip()
        if raw.isdigit():
            return int(raw)
    except OSError:
        pass
    return 47901


def _http_json(url, payload=None, timeout=5.0):
    import urllib.request

    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _windows_session_id(pid):
    """只读查询 Windows 进程 SessionId；非 Windows/失败返回 None。"""
    if not _IS_WIN or not pid:
        return None
    try:
        sid = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.ProcessIdToSessionId(int(pid), ctypes.byref(sid))
        return int(sid.value) if ok else None
    except Exception:  # noqa: BLE001
        return None


def _find_process_pids(image_name):
    """按可执行文件名枚举 PID（只读 tasklist；失败返回空列表）。"""
    if not _IS_WIN or not image_name:
        return []
    import csv
    import io
    import subprocess

    out = []
    try:
        cp = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq %s" % image_name, "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="ignore", timeout=5.0,
        )
        for row in csv.reader(io.StringIO(cp.stdout or "")):
            if len(row) >= 2 and row[0].strip().lower() == image_name.lower():
                pid_text = row[1].strip()
                if pid_text.isdigit():
                    out.append(int(pid_text))
    except Exception:  # noqa: BLE001
        return []
    return sorted(set(out))


def _probe_sw_session(bridge_pid, status_data, port):
    """检测桥进程与 SolidWorks 进程是否在同一 Windows 登录会话。

    不同 SessionId 时 COM 往往连不上/桥误报 SW_NOT_RUNNING，且很难从普通日志看出；
    这里只读对比，不启动/关闭任何进程。拿不到会话信息时返回 None（不制造噪音）。
    """
    bridge_sid = _windows_session_id(bridge_pid)
    if bridge_sid is None:
        return None
    sw_pids = []
    inst = (status_data or {}).get("instance") or {}
    pid = inst.get("processId")
    if isinstance(pid, int) and pid > 0:
        sw_pids.append(pid)
    sw_pids.extend(_find_process_pids("SLDWORKS.exe"))
    sw_pids = sorted(set(sw_pids))
    if not sw_pids:
        return None
    pairs = [(p, _windows_session_id(p)) for p in sw_pids]
    known = [(p, sid) for p, sid in pairs if sid is not None]
    if not known:
        return None
    mismatched = [(p, sid) for p, sid in known if sid != bridge_sid]
    if mismatched:
        sw_desc = ", ".join("pid=%s(Session %s)" % (p, sid) for p, sid in known)
        exe = find_sw_exe() or r"<SolidWorks安装目录>\SOLIDWORKS\SLDWORKS.exe"
        remediation = (
            "桥与 SolidWorks 不在同一个 Windows 会话：桥 pid=%s 在 Session %s，%s。"
            "COM 会连不上或桥误判 SW_NOT_RUNNING。请先关闭其它会话里的 SOLIDWORKS，"
            "然后在桥所在会话的 PowerShell 执行：Start-Process '%s'（不要用 computer_use_tool 启动，"
            "它可能落到另一个 SessionId）。"
            % (bridge_pid, bridge_sid, sw_desc, exe)
        )
        return _mk(
            "sw_session", "fail", "SW_SESSION_MISMATCH",
            "SolidWorks 与桥不在同一 Windows 会话（桥 Session %s：%s）" % (bridge_sid, sw_desc),
            remediation, port=port, bridgePid=bridge_pid, bridgeSessionId=bridge_sid,
            swProcesses=[{"pid": p, "sessionId": sid} for p, sid in known],
        )
    sw_desc = ", ".join("pid=%s" % p for p, _ in known)
    return _mk(
        "sw_session", "ok", "",
        "桥与 SolidWorks 处于同一 Windows 会话（SessionId=%s，SW %s）" % (bridge_sid, sw_desc),
        "", port=port, bridgePid=bridge_pid, bridgeSessionId=bridge_sid,
        swProcesses=[{"pid": p, "sessionId": sid} for p, sid in known],
    )


def _bridge_op(port, op_name, args=None, timeout=20, window=12):
    base = "http://127.0.0.1:%d" % port
    payload = {"op": op_name, "args": args or {}, "timeout": timeout, "window": window}
    first = _http_json(base + "/op", payload, timeout=float(window) + 3)
    if not first.get("pending"):
        return first
    jid = first.get("jobId")
    if not jid:
        return first
    import urllib.parse
    for _ in range(3):
        job = _http_json(base + "/job?jobId=%s&wait=5" % urllib.parse.quote(str(jid)), None, timeout=8)
        view = job.get("data") or {}
        if view.get("state") == "done":
            return view.get("result") or {}
    return {"ok": False, "code": "BRIDGE_JOB_PENDING", "message": "桥 status 探测超时（job %s）" % jid}


def probe_live_checks(port=None):
    """通过本地桥做只读探测：GET /health → POST /op status（不打开/关闭任何文档）。"""
    port = int(port or resolve_bridge_port())
    base = "http://127.0.0.1:%d" % port
    checks = []
    try:
        health = _http_json(base + "/health", None, timeout=4.0)
    except Exception as exc:  # noqa: BLE001
        msg = "桥不可达（http://127.0.0.1:%d：%s）" % (port, exc)
        checks.append(_mk("bridge", "fail", "BRIDGE_UNREACHABLE", msg,
                          "启动本地桥（sw.ps1 -Up）或确认端口/服务状态。", port=port))
        checks.append(_mk("sw_live", "fail", "BRIDGE_UNREACHABLE",
                          "桥不可达，未做 SolidWorks 实时探测", "先修复桥连接后重试。", port=port))
        return checks
    hdata = health.get("data") or {}
    if not health.get("ok") or not hdata.get("ready"):
        code = "BRIDGE_NOT_READY"
        checks.append(_mk("bridge", "fail", code,
                          "桥进程在线但未就绪（pid=%s ready=%s）" % (hdata.get("pid"), hdata.get("ready")),
                          "查看桥日志或执行 POST /reload 后重试；避免并发 op 占用。", port=port))
        checks.append(_mk("sw_live", "fail", code, "桥未就绪，未做 SolidWorks 实时探测",
                          "先让桥 ready 后重试。", port=port))
        return checks
    checks.append(_mk(
        "bridge", "ok", "",
        "桥在线：pid=%s ready=true opCount=%s（端口 %d）"
        % (hdata.get("pid"), hdata.get("opCount"), port),
        "", port=port, pid=hdata.get("pid"), opCount=hdata.get("opCount"),
    ))
    try:
        reply = _bridge_op(port, "status", {}, timeout=20, window=12)
    except Exception as exc:  # noqa: BLE001
        checks.append(_mk("sw_live", "fail", "BRIDGE_STATUS_FAILED",
                          "桥 status 探测失败：%s: %s" % (type(exc).__name__, exc),
                          "检查桥日志；确认 SolidWorks 正常运行后重试。", port=port))
        return checks
    if not reply.get("ok"):
        checks.append(_mk("sw_live", "fail", reply.get("code") or "BRIDGE_STATUS_FAILED",
                          "桥 status 探测失败：%s" % reply.get("message", reply),
                          "按桥错误码处理后重试；不要强杀用户文档。", port=port))
        sess = _probe_sw_session(hdata.get("pid"), {}, port)
        if sess:
            checks.append(sess)
        return checks
    data = reply.get("data") or {}
    sw_text = str(data.get("sw") or "")
    # 注意不能写成 `"运行" in sw_text`：中文“未运行”也包含“运行”，会把未连接误判为运行中。
    sw_connected = ("运行中" in sw_text) and not any(
        neg in sw_text for neg in ("未运行", "未连接", "未启动"))
    if not sw_connected:
        checks.append(_mk("sw_live", "fail", "SW_NOT_RUNNING",
                          "SolidWorks 未连接（status: %s；%s）" % (sw_text, data.get("notes", "")),
                          "先看同次体检的 sw_session（会话不一致会误报未运行）；"
                          "若会话不一致，请在桥所在会话的 PowerShell 用 Start-Process 启动 SLDWORKS.exe，"
                          "不要用 computer_use_tool 启动；体检本身不会自动启动/关闭 SW。", port=port))
    else:
        checks.append(_mk(
            "sw_live", "ok", "",
            "SolidWorks 运行中；已打开文档 %s 个（只读探测，未改文档）" % data.get("docCount", 0),
            "", port=port, docCount=data.get("docCount", 0), processId=(data.get("instance") or {}).get("processId"),
        ))
    sess = _probe_sw_session(hdata.get("pid"), data, port)
    if sess:
        checks.append(sess)
    hv = data.get("hostVersion")
    if isinstance(hv, dict):
        if hv.get("allowed"):
            status = "ok" if hv.get("verified") else "warn"
            checks.append(_mk(
                "sw_version", status, "" if status == "ok" else "SW_VERSION_UNVERIFIED_BYPASS",
                "SW 版本：%s（Revision %s，major %s）"
                % (hv.get("label"), hv.get("rawRevision") or "?", hv.get("major")),
                "" if status == "ok" else
                "当前版本不在已验收白名单，仅因 SW_FORGE_ALLOW_UNVERIFIED_SW=1 放行；"
                "长期使用请使用 SW2024 或更新 capabilities.py 白名单。",
                **{k: hv.get(k) for k in ("rawRevision", "major", "label", "verifiedMajors", "bypass")},
            ))
        else:
            checks.append(_mk(
                "sw_version", "fail", hv.get("code") or "SW_HOST_VERSION_UNVERIFIED",
                hv.get("message") or "SolidWorks 主版本未验证",
                "使用已验收的 SolidWorks 2024（major 32），或确认兼容后更新 capabilities.py 白名单。",
                **{k: hv.get(k) for k in ("rawRevision", "major", "label", "verifiedMajors")},
            ))
    else:
        checks.append(_mk(
            "sw_version", "warn", "SW_VERSION_UNKNOWN",
            "桥 status 未返回 hostVersion（旧版桥或版本门禁信息不可用）",
            "重载/更新桥到当前版本后重试；确认 SW 版本为 2024（major 32）。",
        ))
    return checks


def summary(checks):
    counts = {"ok": 0, "warn": 0, "fail": 0, "total": len(checks)}
    for c in checks:
        st = c.get("status")
        if st in counts:
            counts[st] += 1
    return {
        "ok": counts["fail"] == 0,
        "status": "ok" if counts["fail"] == 0 and counts["warn"] == 0 else
                  ("warn" if counts["fail"] == 0 else "fail"),
        "counts": counts,
        "remediations": [
            {"id": c.get("id"), "code": c.get("code"), "remediation": c.get("remediation")}
            for c in checks if c.get("status") in ("warn", "fail") and c.get("remediation")
        ],
    }


def run_all(live=False, port=None):
    checks = run_offline_checks()
    if live:
        checks.extend(probe_live_checks(port=port))
    return checks