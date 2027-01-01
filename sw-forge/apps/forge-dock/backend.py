# -*- coding: utf-8 -*-
"""ForgeDock backend helpers: config, bridge HTTP client, bug reports, logs.

No third-party dependencies here (only stdlib); the UI layer uses PySide6.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from monitor import GUARD_CODES

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parents[1]
INSTALL_ROOT = APP_DIR.parents[2]
LAUNCHER_VERSION = "0.1.4"
GITHUB_REPO = "LancelotBruce/sw-forge"
RELEASES_URL = "https://github.com/%s/releases" % GITHUB_REPO
LATEST_RELEASE_URL = RELEASES_URL + "/latest"
REPO_ARCHIVE_URL = "https://github.com/%s/archive/refs/heads/main.zip" % GITHUB_REPO
DEFAULT_DOWNLOAD_DIRNAME = "downloads"
DEFAULT_DOWNLOAD_REPO_NAME = "sw-forge"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class BridgeError(RuntimeError):
    pass


def _decode(data: bytes) -> str:
    if not data:
        return ""
    for enc in ("utf-8", "gbk", "mbcs"):
        try:
            return data.decode(enc)
        except Exception:  # noqa: BLE001
            continue
    return data.decode("utf-8", errors="replace")


def _run(cmd, timeout=60, cwd=None, env=None):
    proc = subprocess.run(
        cmd, cwd=str(cwd) if cwd else None, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=timeout, creationflags=CREATE_NO_WINDOW,
    )
    return proc.returncode, _decode(proc.stdout)


def config_path() -> Path:
    raw = os.environ.get("SW_FORGE_CONFIG", "").strip()
    if raw:
        return Path(os.path.expandvars(os.path.expanduser(raw)))
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "sw-forge" / "config.json"


def read_config() -> dict:
    path = config_path()
    try:
        if path.is_file():
            with open(path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                return raw
    except Exception:  # noqa: BLE001
        pass
    return {}


def _expected_sw_progid(sw_exe: str) -> str:
    """从安装目录名推断版本化 COM ProgID（仅用于环境页一致性提示）。"""
    match = re.search(r"(?:solidworks|sw)[\s_-]*(\d{4})", str(sw_exe or ""), re.IGNORECASE)
    if not match:
        return ""
    year = int(match.group(1))
    major = year - 1992
    if not 2010 <= year <= 2100:
        return ""
    return "SldWorks.Application.%d" % major


def _cfg_bool(cfg: dict, key: str, default: bool = True) -> bool:
    """配置里的布尔开关：接受 true/false 与 "1/0/on/off"，缺省回落到 default。"""
    raw = cfg.get(key)
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


_AGENT_SKILL_TARGETS = (
    ("doubao", "豆包", ("Doubao", "skills", "sw-forge")),
    ("workbuddy", "WorkBuddy", (".workbuddy", "skills", "sw-forge")),
)


def agent_skill_status(doubao_override: str = "") -> list[dict]:
    """各 Agent 宿主技能目录与安装状态；豆包沿用 SW_FORGE_SKILL_DIR / skill_dir 覆盖语义。"""
    home = Path.home()
    out: list[dict] = []
    for aid, label, parts in _AGENT_SKILL_TARGETS:
        override = bool(aid == "doubao" and doubao_override)
        path = Path(doubao_override) if override else home.joinpath(*parts)
        out.append({
            "id": aid,
            "label": label,
            "dir": str(path),
            "installed": (path / "SKILL.md").is_file(),
            "override": override,
        })
    return out


def settings() -> dict:
    cfg = read_config()
    home = (os.environ.get("SW_FORGE_HOME", "").strip()
            or str(cfg.get("home") or "").strip()
            or str(REPO_ROOT))
    work = (os.environ.get("SW_FORGE_WORK", "").strip()
            or str(cfg.get("work") or "").strip()
            or str(Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "sw-forge"))
    python = (os.environ.get("SW_FORGE_PYTHON", "").strip()
              or str(cfg.get("python") or "").strip()
              or sys.executable)
    sw_exe = os.environ.get("SW_EXE", "").strip() or str(cfg.get("sw_exe") or "").strip()
    sw_progid_env = os.environ.get("SW_PROGID", "").strip()
    sw_progid_cfg = str(cfg.get("sw_progid") or "").strip()
    sw_progid_explicit = bool(sw_progid_env or sw_progid_cfg)
    sw_progid = sw_progid_env or sw_progid_cfg or "SldWorks.Application"
    sw_progid_expected = _expected_sw_progid(sw_exe)
    logs = (os.environ.get("SW_FORGE_LOG_DIR", "").strip()
            or str(cfg.get("logs") or "").strip()
            or str(Path(work) / "logs"))
    bugs = (os.environ.get("SW_FORGE_BUGS_DIR", "").strip()
            or str(Path(work) / "bugs"))
    port = 0
    raw_port = os.environ.get("SW_BRIDGE_PORT", "").strip() or cfg.get("bridge_port")
    try:
        port = int(raw_port or 0)
    except (TypeError, ValueError):
        port = 0
    skill_dir_raw = (os.environ.get("SW_FORGE_SKILL_DIR", "").strip()
                     or str(cfg.get("skill_dir") or "").strip())
    skill_dir = Path(skill_dir_raw) if skill_dir_raw else (Path.home() / "Doubao" / "skills" / "sw-forge")
    skill_agents = agent_skill_status(skill_dir_raw)
    installed_skill_agents = [row["id"] for row in skill_agents if row["installed"]]
    bug_mail_to = (os.environ.get("SW_FORGE_BUG_MAIL_TO", "").strip()
                   or str(cfg.get("bug_mail_to") or "").strip()
                   or "lancelotbruce@users.noreply.github.com")
    github_client_id = (os.environ.get("SW_FORGE_GITHUB_CLIENT_ID", "").strip()
                        or str(cfg.get("github_client_id") or cfg.get("githubClientId") or "").strip())
    return {
        "configPath": str(config_path()),
        "configExists": config_path().is_file(),
        "home": home,
        "work": work,
        "python": python,
        "swExe": sw_exe,
        "swProgid": sw_progid,
        "swProgidExpected": sw_progid_expected,
        "swProgidExplicit": sw_progid_explicit,
        "port": port,
        "logs": logs,
        "bugs": bugs,
        "bugMailTo": bug_mail_to,
        "githubClientId": github_client_id,
        "skillDir": str(skill_dir),
        "skillInstalled": (skill_dir / "SKILL.md").is_file(),
        "skillAgents": skill_agents,
        "skillInstalledAgents": installed_skill_agents,
        "skillAutoSync": _cfg_bool(cfg, "skill_auto_sync", True),
        "skillDirExplicit": bool(skill_dir_raw),
        "mcpScript": str(Path(home) / "packages" / "core" / "py" / "forge_mcp.py"),
        "bridgeScript": str(Path(home) / "tools" / "sw-forge-bridge" / "sw.ps1"),
        "repoVersion": app_version(),
    }


def app_version() -> str:
    try:
        with open(REPO_ROOT / "package.json", "r", encoding="utf-8") as fh:
            return str(json.load(fh).get("version") or "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def _ps_exe() -> str:
    return shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"


def run_powershell(script: str, args: list[str] | None = None, timeout: int = 60) -> tuple[int, str]:
    cmd = [_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    cmd.extend(args or [])
    return _run(cmd, timeout=timeout, cwd=REPO_ROOT)


def _is_connect_refused(exc: Exception) -> bool:
    """只有明确“连接被拒绝”才允许重发非幂等 POST；超时/断开可能已执行过。"""
    if isinstance(exc, ConnectionRefusedError):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, ConnectionRefusedError):
        return True
    if isinstance(reason, OSError):
        code = getattr(reason, "errno", None)
        if code in (61, 111, 10061, 10064):
            return True
    return False


class BridgeClient:
    def __init__(self):
        self.port: int | None = None
        self._last_error: str = ""

    def _candidates(self) -> list[int]:
        cfg = settings()
        out: list[int] = []
        port_file = Path(cfg["home"]) / "tools" / "sw-forge-bridge" / ".bridge-port"
        try:
            if port_file.is_file():
                raw = port_file.read_text(encoding="utf-8", errors="ignore").strip()
                if raw.isdigit():
                    out.append(int(raw))
        except Exception:  # noqa: BLE001
            pass
        if cfg["port"]:
            out.append(int(cfg["port"]))
        base = cfg["port"] or 47901
        out.extend(range(base, base + 10))
        seen = set()
        uniq = []
        for p in out:
            if p not in seen:
                seen.add(p)
                uniq.append(p)
        return uniq

    def _url(self, port: int, path: str) -> str:
        return "http://127.0.0.1:%d%s" % (port, path)

    def _request_port(self, port: int, method: str, path: str, payload=None, timeout=5.0):
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(self._url(port, path), data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def _request(self, method: str, path: str, payload=None, timeout=5.0):
        cands = []
        if self.port:
            cands.append(self.port)
        for p in self._candidates():
            if p not in cands:
                cands.append(p)
        last = ""
        for port in cands:
            try:
                resp = self._request_port(port, method, path, payload, timeout=timeout)
                self.port = port
                self._last_error = ""
                return resp
            except Exception as exc:  # noqa: BLE001
                last = "%s: %s" % (type(exc).__name__, exc)
                if method != "GET" and not _is_connect_refused(exc):
                    # POST 可能已在桥端执行（超时/断连/HTTP 错误），绝不换端口重放。
                    self._last_error = last
                    raise BridgeError("桥请求失败（%s）" % self._last_error)
        self.port = None
        self._last_error = last or "桥未运行"
        raise BridgeError("桥不可用（%s）" % self._last_error)

    def health(self, timeout: float = 0.35) -> dict | None:
        cands = []
        if self.port:
            cands.append(self.port)
        cfg = settings()
        try:
            port_file = Path(cfg["home"]) / "tools" / "sw-forge-bridge" / ".bridge-port"
            if port_file.is_file():
                raw = port_file.read_text(encoding="utf-8", errors="ignore").strip()
                if raw.isdigit() and int(raw) not in cands:
                    cands.append(int(raw))
        except Exception:  # noqa: BLE001
            pass
        if cfg["port"] and int(cfg["port"]) not in cands:
            cands.append(int(cfg["port"]))
        base = int(cfg["port"] or 47901)
        if base not in cands:
            cands.append(base)
        last = ""
        for port in cands:
            try:
                resp = self._request_port(port, "GET", "/health", timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                last = "%s: %s" % (type(exc).__name__, exc)
                continue
            if not isinstance(resp, dict) or not resp.get("ok"):
                last = "health 响应无效"
                continue
            data = resp.get("data")
            if not isinstance(data, dict) or data.get("daemon") != "up":
                last = "桥守护进程未启动"
                continue
            self.port = port
            self._last_error = ""
            return data
        self.port = None
        self._last_error = last or "桥未运行"
        return None

    def get(self, path: str, timeout: float = 5.0):
        return self._request("GET", path, timeout=timeout)

    def post(self, path: str, payload=None, timeout: float = 30.0):
        return self._request("POST", path, payload or {}, timeout=timeout)

    def call_op(self, op: str, args: dict | None = None, timeout: float = 180.0) -> dict:
        resp = self.post("/op", {"op": op, "args": args or {}}, timeout=min(timeout, 60.0))
        if isinstance(resp, dict) and resp.get("pending"):
            jid = resp.get("jobId")
            if not jid:
                return resp
            deadline = time.time() + timeout
            while time.time() < deadline:
                wait = min(60, max(1, int(deadline - time.time())))
                q = urllib.parse.urlencode({"jobId": jid, "wait": wait})
                job = self.get("/job?" + q, timeout=timeout + 10)
                data = job.get("data") if isinstance(job, dict) else None
                if isinstance(data, dict) and data.get("result") is not None:
                    return data["result"]
                state = (data or {}).get("state") or (data or {}).get("status")
                if state in ("done", "error", "failed") or (isinstance(job, dict) and job.get("ok") is False):
                    return (data or {}).get("result") or job
            raise BridgeError("op %s 超时（job %s 仍在后台运行）" % (op, jid))
        return resp

    def reload(self, timeout: float = 40.0) -> dict:
        return self.post("/reload", {}, timeout=timeout)

    def log_text(self, n: int = 80) -> str:
        try:
            resp = self.get("/log?n=%d" % n, timeout=3)
            lines = (resp.get("data") or {}).get("lines") or []
            return "\n".join(str(x) for x in lines)
        except Exception as exc:  # noqa: BLE001
            return "（日志不可用：%s）" % exc


def _bridge_python(cfg: dict) -> Path:
    """选一个带 pywin32 的 python.exe；app 用 pythonw 启动时优先换成同目录 python.exe。"""
    raw = str(cfg.get("python") or sys.executable)
    py = Path(raw)
    if py.name.lower() == "pythonw.exe":
        cand = py.with_name("python.exe")
        if cand.is_file():
            py = cand
    return py


def _bridge_health_on_port(port: int, timeout: float = 0.35) -> dict | None:
    """只探测指定端口，避免 BridgeClient.health 在离线时逐个扫 10 个端口拖慢一键启动。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % int(port), timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(payload, dict) and payload.get("ok") and isinstance(data, dict) and data.get("daemon") == "up":
            return data
    except Exception:  # noqa: BLE001
        pass
    return None


def _bridge_port_hint(cfg: dict) -> int:
    port_file = Path(cfg["home"]) / "tools" / "sw-forge-bridge" / ".bridge-port"
    try:
        raw = port_file.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.isdigit():
            return int(raw)
    except Exception:  # noqa: BLE001
        pass
    try:
        return int(cfg.get("port") or 0) or 47901
    except (TypeError, ValueError):
        return 47901


def start_bridge() -> tuple[int, str]:
    cfg = settings()
    hint_port = _bridge_port_hint(cfg)
    health = _bridge_health_on_port(hint_port)
    if health:
        return 0, "本地桥已在运行：http://127.0.0.1:%s" % (health.get("port") or hint_port)

    daemon = Path(cfg["home"]) / "tools" / "sw-forge-bridge" / "swd.py"
    if not daemon.is_file():
        script = Path(cfg["bridgeScript"])
        if not script.is_file():
            return 2, "找不到桥脚本：%s" % script
        # 旧工具包没有 swd.py 时退回原脚本入口
        env = os.environ.copy()
        env.setdefault("SW_FORGE_CONFIG", cfg["configPath"])
        cmd = [_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Up"]
        proc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=45,
                              creationflags=CREATE_NO_WINDOW)
        if proc.returncode != 0:
            return proc.returncode, "启动本地桥失败（exit %s）" % proc.returncode
        health = _bridge_health_on_port(_bridge_port_hint(cfg), timeout=1.5)
        if health:
            return 0, "本地桥已启动：http://127.0.0.1:%s" % (health.get("port") or "?")
        return 0, "已请求启动本地桥，请稍后刷新状态"

    py = _bridge_python(cfg)
    if not py.is_file():
        return 2, "找不到 Python：%s" % py
    env = os.environ.copy()
    env.setdefault("SW_FORGE_CONFIG", cfg["configPath"])
    env.setdefault("SW_FORGE_HOME", cfg["home"])
    env.setdefault("SW_FORGE_WORK", cfg["work"])
    flags = CREATE_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        proc = subprocess.Popen(
            [str(py), str(daemon)], cwd=str(daemon.parent), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags, close_fds=True,
        )
    except Exception as exc:  # noqa: BLE001
        return 1, "启动本地桥失败：%s" % exc

    # 直接拉起 swd.py；守护进程自己写 .bridge-port，轮询该端口即可（通常 2 秒内就绪）。
    deadline = time.time() + 10.0
    while time.time() < deadline:
        time.sleep(0.2)
        if proc.poll() is not None:
            return 1, "本地桥进程已退出（exit %s）" % proc.returncode
        port = _bridge_port_hint(cfg)
        health = _bridge_health_on_port(port, timeout=0.3)
        if health:
            return 0, "本地桥已启动：http://127.0.0.1:%s" % (health.get("port") or port)
    return 1, "已拉起本地桥进程，但 10 秒内未检测到 /health"


def stop_bridge() -> tuple[int, str]:
    cfg = settings()
    script = Path(cfg["bridgeScript"])
    if not script.is_file():
        return 2, "找不到桥脚本：%s" % script
    return run_powershell(script, ["-Down"], timeout=30)


def reload_bridge(sync_after: bool = True) -> tuple[bool, str]:
    client = BridgeClient()
    try:
        resp = client.reload()
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if not (isinstance(resp, dict) and resp.get("ok")):
        return False, json.dumps(resp, ensure_ascii=False)
    d = resp.get("data") or {}
    msg = "桥已重载：pid=%s opCount=%s（%s ms）" % (
        d.get("pid"), d.get("opCount"), d.get("waitedMs", "?"))
    if sync_after and _cfg_bool(read_config(), "skill_auto_sync", True):
        msg += "；" + _skill_sync_after_reload()
    return True, msg


def solidworks_running() -> bool:
    # Windows 优先用 Toolhelp 快照直接枚举进程（毫秒级）；tasklist 子进程在部分机器上要 1 秒左右，
    # 且每 5 秒调用一次会明显拖慢 Dock。非 Windows 或 API 失败时回退 tasklist。
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            kernel32.Process32FirstW.restype = wintypes.BOOL
            kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            kernel32.Process32NextW.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
            if handle and handle != ctypes.c_void_p(-1).value:
                try:
                    entry = _PROCESSENTRY32W()
                    entry.dwSize = ctypes.sizeof(entry)
                    ok = kernel32.Process32FirstW(handle, ctypes.byref(entry))
                    while ok:
                        if entry.szExeFile.lower() == "sldworks.exe":
                            return True
                        ok = kernel32.Process32NextW(handle, ctypes.byref(entry))
                    return False
                finally:
                    kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass
    try:
        code, out = _run(["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/NH"], timeout=5)
        return code == 0 and "SLDWORKS.EXE" in out.upper()
    except Exception:  # noqa: BLE001
        return False


def open_sw() -> tuple[bool, str]:
    cfg = settings()
    exe = cfg["swExe"]
    if not exe:
        return False, "配置里没有 sw_exe，请先在 %s 里填写 SolidWorks 路径" % cfg["configPath"]
    if not Path(exe).is_file():
        return False, "sw_exe 不存在：%s" % exe
    try:
        os.startfile(exe)  # type: ignore[attr-defined]
        return True, "已启动 SolidWorks：%s" % exe
    except Exception as exc:  # noqa: BLE001
        return False, "启动 SolidWorks 失败：%s" % exc


def open_path(path: str | Path) -> tuple[bool, str]:
    p = Path(path)
    if not p.exists():
        return False, "路径不存在：%s" % p
    try:
        os.startfile(str(p))  # type: ignore[attr-defined]
        return True, "已打开：%s" % p
    except Exception as exc:  # noqa: BLE001
        return False, "打开失败：%s" % exc


def contract_ops() -> list[dict]:
    try:
        with open(REPO_ROOT / "contract.json", "r", encoding="utf-8") as fh:
            data = json.load(fh)
        ops = data.get("ops") or []
        return [o for o in ops if isinstance(o, dict) and o.get("name")]
    except Exception:  # noqa: BLE001
        return []


def _read_tail_lines(path: Path, limit: int = 500, block_size: int = 65536) -> list[str]:
    """从文件尾按块反向读取最近 limit 行，避免每次轮询把整份 run 日志读入内存。"""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        pos = fh.tell()
        chunks = []
        newlines = 0
        while pos > 0 and newlines <= limit:
            read_size = min(block_size, pos)
            pos -= read_size
            fh.seek(pos)
            data = fh.read(read_size)
            chunks.append(data)
            newlines += data.count(b"\n")
    raw = b"".join(reversed(chunks))
    lines = raw.splitlines()
    if pos > 0 and lines:
        lines = lines[1:]
    return [line.decode("utf-8", errors="replace") for line in lines[-limit:]]


def recent_failures(limit: int = 15) -> list[dict]:
    cfg = settings()
    logs = Path(cfg["logs"])
    if not logs.is_dir():
        return []
    try:
        files = sorted((p for p in logs.glob("run-*.jsonl") if p.is_file()),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:5]
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for path in reversed(files):
        try:
            lines = _read_tail_lines(path, 500)
        except Exception:  # noqa: BLE001
            continue
        for line in lines:
            try:
                rec = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(rec, dict) or rec.get("kind") != "op" or rec.get("ok") is not False:
                continue
            # 安全门禁拦截不是失败：补参数确认后可重发，不进入「最近失败 op」。
            if str(rec.get("code") or "").strip().upper() in GUARD_CODES:
                continue
            rows.append({
                "time": rec.get("t") or "",
                "op": rec.get("op") or "",
                "code": rec.get("code") or "",
                "message": rec.get("msg") or rec.get("message") or "",
                "run": path.stem.replace("run-", ""),
            })
    # 新记录在前
    rows.reverse()
    return rows[:limit]


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
FLOWFORM_ENDPOINT = "https://flowform.to/%s"


def send_bug_via_relay(bug_dir: str, reporter_email: str = "") -> dict:
    """One-click send via FlowForm relay; no mailbox password/auth code needed."""
    cfg = settings()
    to_addr = str(cfg.get("bugMailTo") or "").strip()
    if not _EMAIL_RE.match(to_addr):
        raise RuntimeError("Bug 报告收件人配置不正确：%r" % to_addr)
    folder = Path(bug_dir)
    report_md = folder / "report.md"
    if not report_md.is_file():
        raise RuntimeError("报告文件不完整：%s" % folder)
    mail = {}
    mail_json = folder / "mail.json"
    if mail_json.is_file():
        try:
            mail = json.loads(mail_json.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            mail = {}
    subject = str(mail.get("subject") or "SW Forge Bug Report")
    body = report_md.read_text(encoding="utf-8", errors="replace")
    body = ("【发送通道说明】本邮件经 FlowForm 表单中转发送，仅包含报告正文，不随邮件发送附件；"
            "bundle.zip（含脱敏日志）保留在反馈人本机的 Bug 报告目录中。\n\n" + body)
    if len(body) > 100000:
        body = body[:99000] + "\n\n...（正文过长已截断，完整报告保存在本机 Bug 报告目录）"
    fields = {
        "name": "ForgeDock 一键上报",
        "message": body,
        "_subject": subject,
        "_gotcha": "",
        "source": "ForgeDock %s 一键上报" % LAUNCHER_VERSION,
    }
    reporter = str(reporter_email or "").strip()
    if reporter and _EMAIL_RE.match(reporter):
        fields["email"] = reporter
    payload = json.dumps(fields, ensure_ascii=False).encode("utf-8")
    endpoint = FLOWFORM_ENDPOINT % urllib.parse.quote(to_addr, safe="@")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "ForgeDock/%s (SW Forge bug report)" % LAUNCHER_VERSION,
        },
        method="POST",
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError("一键发送失败（HTTP %s）：%s" % (exc.code, detail)) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError("一键发送失败（网络）：%s" % exc) from exc
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        data = {"success": "true" if 200 <= status < 300 else "false", "message": raw[:500]}
    ok = data.get("success") is True or str(data.get("success", "")).lower() == "true"
    message = str(data.get("message") or "").strip()
    if not ok:
        raise RuntimeError("一键发送被服务拒绝：%s" % (message or raw[:500]))
    return {
        "ok": True,
        "via": "flowform",
        "to": to_addr,
        "subject": subject,
        "message": message,
        "seconds": round(time.time() - t0, 2),
    }


def list_bugs() -> list[dict]:
    cfg = settings()
    root = Path(cfg["bugs"])
    if not root.is_dir():
        return []
    out = []
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        rj = folder / "report.json"
        if not rj.is_file():
            continue
        try:
            with open(rj, "r", encoding="utf-8") as fh:
                rep = json.load(fh)
        except Exception:  # noqa: BLE001
            continue
        out.append({
            "bugId": rep.get("bugId") or folder.name,
            "title": rep.get("title") or "（无标题）",
            "createdAt": rep.get("createdAt") or "",
            "severity": rep.get("severity") or "normal",
            "op": rep.get("op") or "",
            "errorCode": rep.get("errorCode") or "",
            "dir": str(folder),
            "emlPath": str(folder / "bug_report.eml"),
            "reportPath": str(rj),
        })
    out.sort(key=lambda r: str(r.get("createdAt") or ""), reverse=True)
    return out


def generate_bug_report(payload: dict) -> dict:
    """Run the offline bug_report op in a fresh process so local config is read live."""
    cfg = settings()
    py_dir = Path(cfg["home"]) / "packages" / "core" / "py"
    code = (
        "import sys, json\n"
        "sys.path.insert(0, %r)\n"
        "import ops_bug\n"
        "print(json.dumps(ops_bug.bug_report(json.loads(sys.stdin.read())), ensure_ascii=False))\n"
    ) % str(py_dir)
    env = os.environ.copy()
    env.setdefault("SW_FORGE_CONFIG", cfg["configPath"])
    proc = subprocess.run(
        [str(_bridge_python(cfg)), "-c", code], input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        cwd=str(REPO_ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=60, creationflags=CREATE_NO_WINDOW,
    )
    out = _decode(proc.stdout).strip()
    err = _decode(proc.stderr).strip()
    if proc.returncode != 0:
        raise RuntimeError(err or out or "bug_report 子进程失败")
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                return data
            except Exception:  # noqa: BLE001
                continue
    raise RuntimeError("无法解析 bug_report 返回：%s" % out[:400])


def refresh_bug_mail(bug_dir: str) -> dict:
    """Regenerate .eml for an existing report using the latest local mail config."""
    eml = Path(bug_dir) / "bug_report.eml"
    if not eml.is_file():
        raise RuntimeError("找不到邮件草稿：%s" % eml)
    cfg = settings()
    py_dir = Path(cfg["home"]) / "packages" / "core" / "py"
    payload = {"action": "email", "bugId": Path(bug_dir).name}
    code = (
        "import sys, json\n"
        "sys.path.insert(0, %r)\n"
        "import ops_bug\n"
        "print(json.dumps(ops_bug.bug_report(json.loads(sys.stdin.read())), ensure_ascii=False))\n"
    ) % str(py_dir)
    env = os.environ.copy()
    env.setdefault("SW_FORGE_CONFIG", cfg["configPath"])
    proc = subprocess.run(
        [str(_bridge_python(cfg)), "-c", code], input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        cwd=str(REPO_ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=30, creationflags=CREATE_NO_WINDOW,
    )
    out = _decode(proc.stdout).strip()
    err = _decode(proc.stderr).strip()
    if proc.returncode != 0:
        raise RuntimeError(err or out or "重新生成邮件草稿失败")
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:  # noqa: BLE001
                continue
    raise RuntimeError("无法解析邮件草稿返回：%s" % out[:400])


def sync_skill(target: str | None = None) -> tuple[int, str]:
    cfg = settings()
    script = Path(cfg["home"]) / "scripts" / "install-skill.ps1"
    if not script.is_file():
        return 2, "找不到技能同步脚本：%s" % script
    dst = target or cfg["skillDir"]
    return run_powershell(script, ["-Target", dst], timeout=60)


def sync_skill_all() -> tuple[int, str]:
    """把 docs/skills/sw-forge 同步到已登记的全部宿主技能目录（豆包、WorkBuddy…）。"""
    cfg = settings()
    chunks: list[str] = []
    ok = True
    for row in cfg.get("skillAgents") or []:
        code, out = sync_skill(row.get("dir"))
        chunks.append("[%s] %s -> code %s" % (row.get("label") or row.get("id"), row.get("dir"), code))
        if out.strip():
            chunks.append(out.strip())
        if code != 0:
            ok = False
    return (0 if ok else 1), "\n".join(chunks)


def _skill_sync_after_reload() -> str:
    """reload 成功后顺手把 docs/skills/sw-forge 同步到技能目录，并回报差异。"""
    try:
        code, out = sync_skill()
    except Exception as exc:  # noqa: BLE001
        return "技能同步异常：%s" % exc
    if code != 0:
        tail = [ln.strip() for ln in out.splitlines() if ln.strip()][-1:]
        return "技能同步失败（code %s）：%s" % (code, tail[0] if tail else out[:120])
    if "一致，不用动" in out:
        return "技能同步：一致，不用动"
    done = [ln.strip() for ln in out.splitlines() if ln.startswith("已同步")]
    if done:
        return "技能同步：" + done[0]
    n = sum(1 for ln in out.splitlines() if "需同步" in ln)
    return "技能同步：已更新 %d 个文件" % n


def mcp_config_text(agent: str = "") -> str:
    """生成可粘贴进各宿主的 MCP 配置；agent 非空时写入 SW_FORGE_AGENT 便于心跳识别。"""
    cfg = settings()
    server = {
        "command": str(_bridge_python(cfg)),
        "args": [cfg["mcpScript"]],
    }
    env = {}
    for key in ("SW_FORGE_CONFIG", "SW_FORGE_HOME", "SW_FORGE_WORK"):
        val = os.environ.get(key, "").strip()
        if val:
            env[key] = val
    env.setdefault("SW_FORGE_HOME", str(cfg.get("home") or ""))
    env.setdefault("SW_FORGE_WORK", str(cfg.get("work") or ""))
    env["SW_FORGE_PYTHON"] = str(cfg.get("python") or "")
    aid = str(agent or "").strip().lower()
    if aid:
        env["SW_FORGE_AGENT"] = aid
    env = {k: v for k, v in env.items() if v}
    if env:
        server["env"] = env
    return json.dumps({"mcpServers": {"sw-forge": server}}, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- Agent MCP presence / switching

_AGENT_ORDER = ("codex", "doubao", "workbuddy", "cursor", "claude")
_AGENT_LABELS = {
    "codex": "Codex",
    "doubao": "豆包",
    "workbuddy": "WorkBuddy",
    "cursor": "Cursor",
    "claude": "Claude",
    "unknown": "未知 Agent",
}
_HOST_SIGNATURES = (
    ("codex", "codex"),
    ("doubao", "doubao"),
    ("workbuddy", "workbuddy"),
    ("cursor", "cursor"),
    ("claude", "claude"),
)
_HOST_EXCLUDE = ("service", "sandbox", "quota", "update", "crash", "setup", "uninstall")


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def agent_presence_dir(cfg: dict | None = None) -> Path:
    cfg = cfg or settings()
    return Path(cfg.get("work") or tempfile.gettempdir()) / "agents"


def mcp_lock_path() -> Path:
    raw = os.environ.get("SW_FORGE_MCP_LOCK", "").strip()
    return Path(raw) if raw else Path(tempfile.gettempdir()) / "sw_forge_mcp.lock"


def read_lock_pid() -> int:
    path = mcp_lock_path()
    try:
        if path.is_file():
            raw = path.read_text(encoding="utf-8", errors="ignore").strip()
            if raw:
                pid = int(raw.split()[0])
                return pid if _pid_alive(pid) else 0
    except Exception:  # noqa: BLE001
        pass
    return 0


def _read_switch_request(cfg: dict | None = None) -> dict:
    path = agent_presence_dir(cfg) / "switch-request.json"
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                if not (data.get("desiredAgent") or data.get("hold")):
                    return {}
                stamp = float(data.get("heldAt") or data.get("requestedAt") or 0)
                if stamp and time.time() - stamp > 180:
                    return {}
                return data
    except Exception:  # noqa: BLE001
        pass
    return {}


def _write_switch_request(agent_id: str, cfg: dict | None = None, hold: bool = False) -> None:
    path = agent_presence_dir(cfg) / "switch-request.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    now = time.time()
    payload = {
        "version": 1,
        "desiredAgent": str(agent_id or ""),
        "requestedAt": now,
        "requestedBy": "ForgeDock",
    }
    if hold:
        payload["hold"] = True
        payload["heldAt"] = now
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _write_switch_hold(cfg: dict | None = None) -> None:
    """写冻结标记：断开占用后、用户选定目标前，阻止其他 secondary 自动抢锁。"""
    path = agent_presence_dir(cfg) / "switch-request.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    now = time.time()
    payload = {
        "version": 1,
        "hold": True,
        "desiredAgent": "",
        "heldAt": now,
        "requestedAt": now,
        "requestedBy": "ForgeDock",
        "reason": "disconnect",
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _clear_switch_request(cfg: dict | None = None) -> None:
    path = agent_presence_dir(cfg) / "switch-request.json"
    try:
        if path.is_file():
            path.unlink()
    except Exception:  # noqa: BLE001
        pass


def _configured_records(cfg: dict | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    root = agent_presence_dir(cfg)
    if not root.is_dir():
        return out
    for path in sorted(root.glob("configured-*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, dict):
            continue
        aid = str(data.get("agent") or path.stem[len("configured-"):]).strip().lower()
        if aid:
            out[aid] = data
    return out


def _configured_agents(cfg: dict | None = None) -> list[str]:
    return list(_configured_records(cfg).keys())


def _read_last_agent(cfg: dict | None = None) -> str:
    path = agent_presence_dir(cfg) / "last-agent.json"
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict) and data.get("agent"):
                return str(data.get("agent")).strip().lower()
    except Exception:  # noqa: BLE001
        pass
    records = _configured_records(cfg)
    if not records:
        return ""
    latest = max(records.items(), key=lambda kv: float((kv[1] or {}).get("lastConnectedAt") or 0))
    return latest[0]


def _write_last_agent(agent_id: str, cfg: dict | None = None) -> None:
    aid = str(agent_id or "").strip().lower()
    if not aid:
        return
    path = agent_presence_dir(cfg) / "last-agent.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        payload = {"version": 1, "agent": aid, "updatedAt": time.time()}
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        pass


def _scan_processes_fast_windows() -> dict[int, dict]:
    """Windows 快速进程扫描：Toolhelp 枚举进程名/父子关系，只对 Python 进程读命令行。

    原先每次用 PowerShell + Get-CimInstance 拉全部进程命令行，实测 6-8 秒/次；
    这里只对可能运行 forge_mcp.py 的 Python 进程用 psutil 读命令行，通常 40ms 内。
    """
    import ctypes
    from ctypes import wintypes

    try:
        import psutil
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("psutil unavailable") from exc

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if not handle or handle == ctypes.c_void_p(-1).value:
        raise OSError("CreateToolhelp32Snapshot failed")
    procs: dict[int, dict] = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = kernel32.Process32FirstW(handle, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            if pid > 0:
                procs[pid] = {
                    "ProcessId": pid,
                    "ParentProcessId": int(entry.th32ParentProcessID),
                    "Name": str(entry.szExeFile or ""),
                    "CommandLine": "",
                }
            ok = kernel32.Process32NextW(handle, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(handle)
    if not procs:
        raise OSError("empty process snapshot")
    for pid, row in procs.items():
        name = row["Name"].lower()
        if "python" not in name and "pypy" not in name:
            continue
        try:
            row["CommandLine"] = " ".join(psutil.Process(pid).cmdline())
        except Exception:  # noqa: BLE001
            continue
    return procs


def _scan_processes_ps() -> dict[int, dict]:
    script = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "$ProgressPreference='SilentlyContinue'; "
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
        "ConvertTo-Json -Compress"
    )
    try:
        code, out = _run([_ps_exe(), "-NoProfile", "-NonInteractive", "-Command", script], timeout=10)
    except Exception:  # noqa: BLE001
        return {}
    if code != 0 or not out.strip():
        return {}
    try:
        data = json.loads(out.strip())
    except Exception:  # noqa: BLE001
        return {}
    rows = data if isinstance(data, list) else [data]
    procs: dict[int, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            pid = int(row.get("ProcessId") or 0)
        except (TypeError, ValueError):
            continue
        if pid > 0:
            procs[pid] = row
    return procs


def _scan_processes() -> dict[int, dict]:
    if os.name == "nt":
        try:
            rows = _scan_processes_fast_windows()
            if rows:
                return rows
        except Exception:  # noqa: BLE001
            pass
    return _scan_processes_ps()


def _infer_agent_from_chain(pid: int, procs: dict[int, dict]) -> tuple[str, str]:
    cur = int(pid)
    seen = set()
    for _ in range(8):
        if cur in seen:
            break
        seen.add(cur)
        row = procs.get(cur) or {}
        name = str(row.get("Name") or "").lower()
        if "codex" in name:
            return "codex", _AGENT_LABELS["codex"]
        if "doubao" in name:
            return "doubao", _AGENT_LABELS["doubao"]
        if "cursor" in name:
            return "cursor", _AGENT_LABELS["cursor"]
        if "claude" in name:
            return "claude", _AGENT_LABELS["claude"]
        if "workbuddy" in name:
            return "workbuddy", _AGENT_LABELS["workbuddy"]
        try:
            parent = int(row.get("ParentProcessId") or 0)
        except (TypeError, ValueError):
            parent = 0
        if parent <= 0 or parent == cur:
            break
        cur = parent
    return "unknown", _AGENT_LABELS["unknown"]


def _read_presence_files(cfg: dict) -> dict[int, dict]:
    root = agent_presence_dir(cfg)
    out: dict[int, dict] = {}
    if not root.is_dir():
        return out
    for path in root.glob("pid-*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, dict):
            continue
        try:
            pid = int(data.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if pid > 0 and _pid_alive(pid):
            out[pid] = data
    return out


def _host_online_agents(procs: dict[int, dict]) -> dict[str, list[int]]:
    """按进程名识别在线的 Agent 宿主；排除服务/沙箱/配额等后台进程。"""
    hits: dict[str, list[int]] = {}
    for pid, row in procs.items():
        name = str(row.get("Name") or "").strip().lower()
        if not name or any(bad in name for bad in _HOST_EXCLUDE):
            continue
        for aid, key in _HOST_SIGNATURES:
            if key in name:
                hits.setdefault(aid, []).append(pid)
                break
    return hits


def agent_snapshot() -> dict:
    """扫描 Agent 在线/占用状态：进程扫描 + 连接器注册心跳探针 + 配置历史。"""
    cfg = settings()
    procs = _scan_processes()
    lock_pid = read_lock_pid()
    presence = _read_presence_files(cfg)
    configured_map = _configured_records(cfg)
    configured_ids = list(configured_map.keys())
    last_agent = _read_last_agent(cfg)
    host_pids = _host_online_agents(procs)
    try:
        sw_online = bool(solidworks_running())
    except Exception:  # noqa: BLE001
        sw_online = False

    mcp_pids: set[int] = set()
    for pid, row in procs.items():
        cmd = str(row.get("CommandLine") or "")
        if "forge_mcp.py" in cmd and "--list-tools" not in cmd:
            mcp_pids.add(pid)
    for pid in presence:
        if _pid_alive(pid):
            mcp_pids.add(pid)
    if lock_pid and _pid_alive(lock_pid):
        mcp_pids.add(lock_pid)

    processes = []
    groups: dict[str, dict] = {}
    for pid in sorted(mcp_pids):
        row = procs.get(pid) or {}
        pres = presence.get(pid) or {}
        if pres.get("agent"):
            aid = str(pres.get("agent") or "").strip().lower() or "unknown"
            label = str(pres.get("agentLabel") or "").strip() or _AGENT_LABELS.get(aid, aid)
        else:
            aid, label = _infer_agent_from_chain(pid, procs)
        role = "primary" if pid == lock_pid else "secondary"
        probe = "注册心跳 + 进程扫描" if pres else "进程扫描"
        rec = {
            "pid": pid,
            "parentPid": row.get("ParentProcessId"),
            "name": row.get("Name") or "",
            "agent": aid,
            "agentLabel": label,
            "role": role,
            "probe": probe,
            "updatedAt": pres.get("updatedAt"),
            "startedAt": pres.get("startedAt"),
        }
        processes.append(rec)
        group = groups.setdefault(aid, {
            "id": aid, "label": label, "connected": True, "primary": False,
            "pids": [], "processes": [], "probe": probe,
            "hostOnline": aid in host_pids,
        })
        group["pids"].append(pid)
        group["processes"].append(rec)
        if role == "primary":
            group["primary"] = True
            group["probe"] = probe

    # 宿主在线但没接 MCP 的 Agent 也要显示为「未配置 / 待接入」
    for aid, hpids in host_pids.items():
        if aid in groups:
            continue
        groups[aid] = {
            "id": aid, "label": _AGENT_LABELS.get(aid, aid), "connected": False,
            "primary": False, "pids": [], "processes": [], "probe": "宿主进程扫描",
            "hostOnline": True,
        }

    # 曾连接过但现在没有 MCP 进程的 Agent：显示「已配置·未连接」
    for aid, rec in configured_map.items():
        if aid in groups:
            continue
        groups[aid] = {
            "id": aid,
            "label": str(rec.get("agentLabel") or "").strip() or _AGENT_LABELS.get(aid, aid),
            "connected": False, "primary": False, "pids": [], "processes": [],
            "probe": "配置历史", "hostOnline": aid in host_pids,
        }

    agents = sorted(
        groups.values(),
        key=lambda g: (_AGENT_ORDER.index(g["id"]) if g["id"] in _AGENT_ORDER else 99, g["label"].lower()),
    )
    for agent in agents:
        aid = agent["id"]
        agent["configured"] = aid in configured_map
        agent["lastConnected"] = bool(last_agent and aid == last_agent)
        agent["hostOnline"] = bool(agent.get("hostOnline") or aid in host_pids)
        if agent.get("primary"):
            agent["state"] = "占用中"
        elif agent.get("pids"):
            agent["state"] = "待命"
        elif agent["configured"]:
            agent["state"] = "已配置·未连接"
        else:
            agent["state"] = "未配置"

    host_agents = [
        {"id": aid, "label": _AGENT_LABELS.get(aid, aid),
         "online": aid in host_pids, "pids": list(host_pids.get(aid) or [])}
        for aid in _AGENT_ORDER
    ]
    primary_group = next((a for a in agents if a["primary"]), None)
    return {
        "ok": True,
        "generatedAt": time.strftime("%H:%M:%S"),
        "lockPid": lock_pid,
        "primaryAgent": (primary_group or {}).get("id") or "",
        "primaryLabel": (primary_group or {}).get("label") or "",
        "agents": agents,
        "processes": processes,
        "switchRequest": _read_switch_request(cfg),
        "solidworksRunning": sw_online,
        "hostAgents": host_agents,
        "lastAgent": last_agent,
        "configuredAgents": configured_ids,
    }


def _terminate_pid(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            code, _ = _run(["taskkill", "/PID", str(int(pid)), "/F"], timeout=8)
            return code == 0
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(int(pid), 15)
        return True
    except OSError:
        return False


def _wait_for_promotion(target_pids: set[int], timeout: float = 6.0) -> int:
    deadline = time.time() + timeout
    while time.time() < deadline:
        pid = read_lock_pid()
        if pid and pid in target_pids:
            return pid
        time.sleep(0.25)
    return 0


def disconnect_current() -> dict:
    """第一步「断开连接」：写 hold 冻结其他 secondary，再终止当前 primary 释放锁。"""
    snap = agent_snapshot()
    current_pid = int(snap.get("lockPid") or 0)
    if not current_pid:
        return {
            "ok": True,
            "message": "当前没有 Agent 占用，可直接选择要切换到的 Agent。",
            "snapshot": snap,
        }
    label = snap.get("primaryLabel") or "当前 Agent"
    _write_switch_hold()
    if not _terminate_pid(current_pid):
        _clear_switch_request()
        return {"ok": False, "error": "无法关闭当前占用进程 PID %d。" % current_pid, "snapshot": snap}
    deadline = time.time() + 2.0
    while time.time() < deadline:
        if not read_lock_pid():
            break
        time.sleep(0.15)
    time.sleep(0.25)
    after = agent_snapshot()
    return {
        "ok": True,
        "message": "已断开 %s（PID %d），占用已释放；请选择要切换到的 Agent。" % (label, current_pid),
        "snapshot": after,
    }


def ensure_default_owner() -> dict:
    """锁空闲时按「上次连接」历史引导默认 Agent 接管。"""
    snap = agent_snapshot()
    if snap.get("lockPid"):
        return {
            "ok": True,
            "changed": False,
            "message": "当前已由 %s 占用。" % (snap.get("primaryLabel") or "?"),
            "snapshot": snap,
        }
    last = str(snap.get("lastAgent") or "").strip().lower()
    if not last:
        return {"ok": False, "changed": False, "error": "还没有历史连接记录，无法恢复默认 Agent。", "snapshot": snap}
    target = next((a for a in snap.get("agents") or [] if a.get("id") == last), None)
    label = (target or {}).get("label") or _AGENT_LABELS.get(last, last)
    target_pids = {int(p) for p in ((target or {}).get("pids") or [])}
    if not target or not target_pids:
        return {
            "ok": False,
            "changed": False,
            "error": "上次连接的 %s 当前没有待命的 MCP 进程，无法自动恢复。" % label,
            "snapshot": snap,
        }
    _write_switch_request(last)
    promoted = _wait_for_promotion(target_pids, timeout=6.0)
    _clear_switch_request()
    time.sleep(0.35)
    after = agent_snapshot()
    if promoted:
        return {
            "ok": True,
            "changed": True,
            "pid": promoted,
            "message": "已恢复上次连接：%s（PID %d）。" % (label, promoted),
            "snapshot": after,
        }
    return {
        "ok": False,
        "changed": False,
        "error": "%s 未在超时内接管；请手动点击「切换给 %s」。" % (label, label),
        "snapshot": after,
    }


def switch_to_agent(agent_id: str) -> dict:
    """把 SW Forge 单实例占用切给指定 Agent：写切换请求，必要时终止当前 primary，等待目标接管。"""
    aid = str(agent_id or "").strip().lower()
    snap = agent_snapshot()
    target = next((a for a in snap.get("agents") or [] if a.get("id") == aid), None)
    if not target:
        return {"ok": False, "error": "目标 Agent 当前未连接：请先在目标 Agent 中启用 SW Forge 连接器。", "snapshot": snap}
    label = target.get("label") or aid
    if target.get("primary"):
        _write_last_agent(aid)
        return {"ok": True, "message": "当前已由 %s 占用。" % label, "snapshot": snap}
    target_pids = {int(p) for p in (target.get("pids") or [])}
    if not target_pids:
        return {
            "ok": False,
            "error": "目标 Agent 当前没有待命的 MCP 进程：请先在其宿主中启用 SW Forge 连接器。",
            "snapshot": snap,
        }
    current_pid = int(snap.get("lockPid") or 0)
    _write_switch_request(aid)
    if current_pid:
        if not _terminate_pid(current_pid):
            _clear_switch_request()
            return {"ok": False, "error": "无法关闭当前占用进程 PID %d。" % current_pid, "snapshot": snap}
    promoted_pid = _wait_for_promotion(target_pids, timeout=6.0)
    _clear_switch_request()
    time.sleep(0.35)
    after = agent_snapshot()
    if promoted_pid:
        _write_last_agent(aid)
        return {
            "ok": True,
            "message": "已切换到 %s（PID %d）。" % (label, promoted_pid),
            "snapshot": after,
        }
    return {
        "ok": False,
        "error": "已释放当前占用，但 %s 未在超时内接管；请确认该连接器仍在运行。" % label,
        "snapshot": after,
    }


def stop_agent(agent_id: str) -> dict:
    """关闭某个 Agent 的所有 SW Forge MCP 连接进程。"""
    aid = str(agent_id or "").strip().lower()
    snap = agent_snapshot()
    target = next((a for a in snap.get("agents") or [] if a.get("id") == aid), None)
    if not target:
        return {"ok": False, "error": "该 Agent 当前没有已连接的 SW Forge MCP 进程。", "snapshot": snap}
    label = target.get("label") or aid
    pids = [int(p) for p in (target.get("pids") or []) if int(p) > 0]
    killed = [pid for pid in pids if _terminate_pid(pid)]
    if _read_switch_request().get("desiredAgent") == aid:
        _clear_switch_request()
    time.sleep(0.35)
    after = agent_snapshot()
    if len(killed) == len(pids):
        return {"ok": True, "message": "已关闭 %s 的 %d 个 MCP 进程。" % (label, len(killed)), "snapshot": after}
    return {
        "ok": bool(killed),
        "message": "已关闭 %s 的 %d/%d 个 MCP 进程。" % (label, len(killed), len(pids)),
        "error": "" if killed else "未能关闭 %s 的 MCP 进程。" % label,
        "snapshot": after,
    }


def _version_tuple(version: str) -> tuple:
    nums = [int(x) for x in re.findall(r"\d+", str(version or ""))]
    return tuple(nums) if nums else (0,)


def check_latest_release(timeout: float = 12.0) -> dict:
    """Query the repository's GitHub Releases page (redirects to /releases/tag/<tag>).

    Avoids the unauthenticated GitHub API rate limit; falls back to the release
    page itself when the repository has no published release yet.
    """
    current = app_version()
    req = urllib.request.Request(
        LATEST_RELEASE_URL,
        headers={"User-Agent": "ForgeDock/%s" % LAUNCHER_VERSION, "Accept": "text/html"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = resp.geturl() or LATEST_RELEASE_URL
            html = _decode(resp.read(400000))
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": str(exc),
            "currentVersion": current,
            "releasesUrl": RELEASES_URL,
            "url": RELEASES_URL,
            "hasUpdate": False,
        }
    tag = ""
    m = re.search(r"/releases/tag/([^/?#]+)", final_url)
    if m:
        tag = urllib.parse.unquote(m.group(1))
    if not tag:
        m = re.search(r"<title>\s*Release\s+([^\s—<]+)", html)
        if m:
            tag = m.group(1)
    latest_version = tag.lstrip("vV") if tag else ""
    has_update = bool(latest_version and _version_tuple(latest_version) > _version_tuple(current))
    return {
        "ok": bool(tag),
        "tag": tag,
        "version": latest_version,
        "currentVersion": current,
        "hasUpdate": has_update,
        "url": final_url if tag else RELEASES_URL,
        "releasesUrl": RELEASES_URL,
        "error": "" if tag else "仓库暂未发布 Release",
    }


def pretty_json(obj) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False, indent=2)
    except Exception:  # noqa: BLE001
        return str(obj)


def default_download_dir() -> Path:
    """默认下载目录：Dock 安装目录下的「downloads」文件夹。"""
    return INSTALL_ROOT / DEFAULT_DOWNLOAD_DIRNAME


def normalize_download_dir(raw: str | Path | None = None) -> Path:
    text = str(raw or "").strip()
    if not text:
        return default_download_dir()
    path = Path(os.path.expandvars(os.path.expanduser(text)))
    return path


def repo_download_target(download_dir: str | Path | None = None) -> Path:
    """仓库内容解压后的目标目录（<下载路径>/sw-forge）。"""
    return normalize_download_dir(download_dir) / DEFAULT_DOWNLOAD_REPO_NAME


def read_repo_version(repo_dir: str | Path) -> str:
    """读取指定仓库目录 package.json 里的版本号（兼容仓库根与内部 sw-forge 包根）。"""
    root = Path(repo_dir)
    candidates = [root / "package.json", root / DEFAULT_DOWNLOAD_REPO_NAME / "package.json"]
    for p in candidates:
        try:
            with open(p, "r", encoding="utf-8") as fh:
                version = str(json.load(fh).get("version") or "")
                if version:
                    return version
        except Exception:  # noqa: BLE001
            continue
    return "unknown"


def download_repository(download_dir: str | Path | None = None,
                        overwrite: bool = False,
                        timeout: float = 120.0,
                        progress=None) -> dict:
    """从 GitHub 下载 main 分支源码 ZIP，自动解压到下载路径下的 sw-forge 文件夹。

    progress 可选回调：接收 dict(stage, percent, text)，percent 为 0-100 或 None。
    """
    def emit(stage: str, percent, text: str):
        if progress is None:
            return
        try:
            progress({"stage": stage, "percent": percent, "text": text})
        except Exception:  # noqa: BLE001
            pass

    dest = normalize_download_dir(download_dir).expanduser().resolve()
    if dest.exists() and not dest.is_dir():
        raise RuntimeError("下载路径不是文件夹：%s" % dest)
    dest.mkdir(parents=True, exist_ok=True)

    target = dest / DEFAULT_DOWNLOAD_REPO_NAME
    if target.exists() and not overwrite:
        raise FileExistsError("目标目录已存在：%s" % target)

    staging_root = Path(tempfile.mkdtemp(prefix=".forge-dock-download-", dir=str(dest)))
    zip_path = staging_root / "repository.zip"
    try:
        emit("download", 0, "正在连接 GitHub…")
        req = urllib.request.Request(
            REPO_ARCHIVE_URL,
            headers={"User-Agent": "ForgeDock/%s" % LAUNCHER_VERSION, "Accept": "application/zip"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(zip_path, "wb") as out:
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except Exception:  # noqa: BLE001
                total = 0
            downloaded = 0
            last_emit = 0.0
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if now - last_emit >= 0.12:
                    if total > 0:
                        pct = int(downloaded * 80 / total)
                        pct = max(0, min(80, pct))
                        text = "正在下载仓库内容：%.1f / %.1f MB（%d%%）" % (
                            downloaded / 1048576.0, total / 1048576.0, int(downloaded * 100 / total))
                    else:
                        pct = None
                        text = "正在下载仓库内容：%.1f MB" % (downloaded / 1048576.0)
                    emit("download", pct, text)
                    last_emit = now
        size = zip_path.stat().st_size
        if size <= 0:
            raise RuntimeError("下载到的仓库压缩包为空")
        emit("download", 80, "下载完成，准备自动解压…")

        extract_dir = staging_root / "extract"
        extract_dir.mkdir()
        root = extract_dir.resolve()
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            for info in infos:
                candidate = (extract_dir / info.filename).resolve()
                if candidate != root and root not in candidate.parents:
                    raise RuntimeError("压缩包包含非法路径：%s" % info.filename)
            total_entries = len(infos) or 1
            step = max(1, total_entries // 100)
            for idx, info in enumerate(infos, 1):
                zf.extract(info, extract_dir)
                if idx == total_entries or idx % step == 0:
                    pct = 80 + int(idx * 18 / total_entries)
                    emit("extract", min(98, pct), "正在自动解压：%d / %d 个文件" % (idx, total_entries))

        emit("extract", 99, "正在整理仓库目录…")
        entries = [p for p in extract_dir.iterdir() if p.is_dir()]
        src = entries[0] if len(entries) == 1 else extract_dir
        if target.exists():
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        shutil.move(str(src), str(target))
        file_count = sum(1 for p in target.rglob("*") if p.is_file())
        version = read_repo_version(target)
        emit("done", 100, "下载并解压完成%s" % ((" · v%s" % version) if version != "unknown" else ""))
        return {
            "ok": True,
            "path": str(target),
            "downloadDir": str(dest),
            "version": version,
            "files": file_count,
            "bytes": size,
            "url": REPO_ARCHIVE_URL,
        }
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
