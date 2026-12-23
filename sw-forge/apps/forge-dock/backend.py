# -*- coding: utf-8 -*-
"""ForgeDock backend helpers: config, bridge HTTP client, bug reports, logs.

No third-party dependencies here (only stdlib); the UI layer uses PySide6.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parents[1]
LAUNCHER_VERSION = "0.1.0"
GITHUB_REPO = "LancelotBruce/sw-forge"
RELEASES_URL = "https://github.com/%s/releases" % GITHUB_REPO
LATEST_RELEASE_URL = RELEASES_URL + "/latest"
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
    skill_dir = Path.home() / "Doubao" / "skills" / "sw-forge"
    bug_mail_to = (os.environ.get("SW_FORGE_BUG_MAIL_TO", "").strip()
                   or str(cfg.get("bug_mail_to") or "").strip()
                   or "lancelotbruce@users.noreply.github.com")
    return {
        "configPath": str(config_path()),
        "configExists": config_path().is_file(),
        "home": home,
        "work": work,
        "python": python,
        "swExe": sw_exe,
        "port": port,
        "logs": logs,
        "bugs": bugs,
        "bugMailTo": bug_mail_to,
        "skillDir": str(skill_dir),
        "skillInstalled": (skill_dir / "SKILL.md").is_file(),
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
        self.port = None
        self._last_error = last or "桥未运行"
        raise BridgeError("桥不可用（%s）" % self._last_error)

    def health(self, timeout: float = 1.0) -> dict | None:
        try:
            resp = self._request("GET", "/health", timeout=timeout)
        except BridgeError:
            return None
        if not isinstance(resp, dict) or not resp.get("ok"):
            return None
        data = resp.get("data")
        if not isinstance(data, dict) or data.get("daemon") != "up":
            return None
        return data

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


def start_bridge() -> tuple[int, str]:
    cfg = settings()
    script = Path(cfg["bridgeScript"])
    if not script.is_file():
        return 2, "找不到桥脚本：%s" % script
    env = os.environ.copy()
    env.setdefault("SW_FORGE_CONFIG", cfg["configPath"])
    cmd = [_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Up"]
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=45, creationflags=CREATE_NO_WINDOW)
    return proc.returncode, _decode(proc.stdout)


def stop_bridge() -> tuple[int, str]:
    cfg = settings()
    script = Path(cfg["bridgeScript"])
    if not script.is_file():
        return 2, "找不到桥脚本：%s" % script
    return run_powershell(script, ["-Down"], timeout=30)


def reload_bridge() -> tuple[bool, str]:
    client = BridgeClient()
    try:
        resp = client.reload()
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if isinstance(resp, dict) and resp.get("ok"):
        d = resp.get("data") or {}
        return True, "桥已重载：pid=%s opCount=%s（%s ms）" % (
            d.get("pid"), d.get("opCount"), d.get("waitedMs", "?"))
    return False, json.dumps(resp, ensure_ascii=False)


def solidworks_running() -> bool:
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
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()[-500:]
        except Exception:  # noqa: BLE001
            continue
        for line in lines:
            try:
                rec = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(rec, dict) or rec.get("kind") != "op" or rec.get("ok") is not False:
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
FORMSUBMIT_AJAX = "https://formsubmit.co/ajax/%s"


def _multipart_body(fields: dict, files: list[tuple[str, str, bytes, str]]):
    boundary = "----ForgeDockBoundary" + uuid.uuid4().hex
    chunks = []
    for key, value in fields.items():
        chunks.append(
            ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n" % (boundary, key)).encode("utf-8"))
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")
    for key, filename, data, content_type in files:
        chunks.append((
            "--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
            "Content-Type: %s\r\n\r\n" % (boundary, key, filename, content_type)).encode("utf-8"))
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(("--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(chunks), "multipart/form-data; boundary=%s" % boundary


def send_bug_via_relay(bug_dir: str, reporter_email: str = "") -> dict:
    """One-click send via FormSubmit relay; no mailbox password/auth code needed."""
    cfg = settings()
    to_addr = str(cfg.get("bugMailTo") or "").strip()
    if not _EMAIL_RE.match(to_addr):
        raise RuntimeError("Bug 报告收件人配置不正确：%r" % to_addr)
    folder = Path(bug_dir)
    report_md = folder / "report.md"
    bundle = folder / "bundle.zip"
    if not report_md.is_file() or not bundle.is_file():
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
    # Keep the web form readable; full details remain inside bundle.zip.
    if len(body) > 120000:
        body = body[:119000] + "\n\n...（正文过长已截断，完整报告见附件 bundle.zip）"
    fields = {
        "_subject": subject,
        "_captcha": "false",
        "_template": "box",
        "message": body,
        "source": "ForgeDock 0.1.0 一键上报",
    }
    reporter = str(reporter_email or "").strip()
    if reporter and _EMAIL_RE.match(reporter):
        fields["email"] = reporter
    files = [("attachment", "bundle.zip", bundle.read_bytes(), "application/zip")]
    payload, content_type = _multipart_body(fields, files)
    endpoint = FORMSUBMIT_AJAX % to_addr
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Type": content_type,
            "Accept": "application/json",
            "User-Agent": "ForgeDock/0.1.0 (SW Forge bug report)",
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
        "via": "formsubmit",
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
        [cfg["python"], "-c", code], input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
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
        [cfg["python"], "-c", code], input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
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


def sync_skill() -> tuple[int, str]:
    cfg = settings()
    script = Path(cfg["home"]) / "scripts" / "install-skill.ps1"
    if not script.is_file():
        return 2, "找不到技能同步脚本：%s" % script
    return run_powershell(script, [], timeout=60)


def mcp_config_text() -> str:
    cfg = settings()
    server = {
        "command": cfg["python"],
        "args": [cfg["mcpScript"]],
    }
    env = {}
    for key in ("SW_FORGE_CONFIG", "SW_FORGE_HOME", "SW_FORGE_WORK"):
        val = os.environ.get(key, "").strip()
        if val:
            env[key] = val
    if env:
        server["env"] = env
    return json.dumps({"mcpServers": {"sw-forge": server}}, ensure_ascii=False, indent=2)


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