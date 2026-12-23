# -*- coding: utf-8 -*-
"""bug_report —— 生成可邮件发送的本地 Bug 报告包（离线，不连接 SolidWorks）。

流程：收集当前环境/最近失败日志 -> 脱敏 -> 写 report.md / report.json / bundle.zip
-> 生成带固定收件人的草稿邮件 bug_report.eml（X-Unsent: 1，可由本机邮件客户端打开后发送）。

  action=create  新建一份报告并生成 .eml（可选 open_mail 打开默认邮件客户端）
  action=list    列出本地报告
  action=show    查看某份报告
  action=email   按已有报告重新生成 .eml（可补填 reporter_email）

收件人写死在 BUG_MAIL_TO_DEFAULT（可由本机配置 bug_mail_to 或测试环境变量
SW_FORGE_BUG_MAIL_TO 覆盖），工具入参不接受收件人、不会自动发信、不保存 SMTP 密码。
"""
from __future__ import annotations

import collections
import getpass
import json
import os
import platform
import re
import sys
import time
import urllib.request
import uuid
import zipfile
from email.message import EmailMessage
from email.policy import SMTP

import paths

OPS = {}

BUG_MAIL_TO_DEFAULT = "lancelotbruce@users.noreply.github.com"
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024
_DEFAULT_LOG_LINES = 80
_MAX_LOG_LINES = 500

_ALLOWED = {
    "action", "bugId", "id", "title", "description", "steps", "repro",
    "expected", "actual", "severity", "component", "op",
    "error_code", "errorCode", "error_message", "errorMessage",
    "reporter_email", "reporterEmail", "include_logs", "includeLogs",
    "log_lines", "logLines", "include_health", "includeHealth",
    "open_mail", "openMail", "limit", "include_report", "includeReport",
}


def op(func):
    OPS[func.__name__] = func
    return func


def _bad(message):
    import sw_com
    raise sw_com.SwError("BAD_REQUEST：" + message)


def _not_found(message):
    import sw_com
    raise sw_com.SwError("NOT_FOUND：" + message)


def _known_args(args):
    if args is None:
        return {}
    if not isinstance(args, dict):
        _bad("bug_report 的 args 必须是对象")
    unknown = sorted(str(k) for k in args if k not in _ALLOWED)
    if unknown:
        _bad("bug_report 不支持参数 %s（收件人固定，不能通过入参改地址）"
             % ", ".join(unknown))
    return args


def _bool(args, *keys, default=False):
    for key in keys:
        if key in args and args[key] is not None:
            raw = args[key]
            if isinstance(raw, bool):
                return raw
            if isinstance(raw, (int, float)) and raw in (0, 1):
                return bool(raw)
            text = str(raw).strip().lower()
            if text in ("1", "true", "yes", "on", "y"):
                return True
            if text in ("0", "false", "no", "off", "n", ""):
                return False
            _bad("参数 %s 必须是布尔值" % key)
    return default


def _first(args, *keys, default=""):
    for key in keys:
        if key in args and args[key] is not None:
            value = args[key]
            if isinstance(value, str):
                return value.strip()
            return str(value).strip()
    return default


def _int(args, *keys, default=0, minimum=None, maximum=None):
    raw = None
    for key in keys:
        if key in args and args[key] not in (None, ""):
            raw = args[key]
            break
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        _bad("%s 必须是整数" % keys[0])
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _lines(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            text = str(item).strip()
            if text:
                out.append(text)
        return out
    text = str(value).strip()
    if not text:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def _bugs_dir():
    raw = os.environ.get("SW_FORGE_BUGS_DIR", "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return os.path.abspath(os.path.join(paths.work_dir(), "bugs"))


def _recipient():
    raw = os.environ.get("SW_FORGE_BUG_MAIL_TO", "").strip()
    if raw:
        return raw
    try:
        cfg = str(paths.config().get("bug_mail_to") or "").strip()
    except Exception:  # noqa: BLE001
        cfg = ""
    return cfg or BUG_MAIL_TO_DEFAULT


def _clean_email(raw, label="reporter_email"):
    text = str(raw or "").strip()
    if not text:
        return ""
    if (len(text) > 254 or any(ch in text for ch in "\r\n") or
            text.count("@") != 1 or re.search(r"\s", text)):
        _bad("%s 不是合法的邮箱地址：%r" % (label, text))
    local, domain = text.split("@", 1)
    if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        _bad("%s 不是合法的邮箱地址：%r" % (label, text))
    return text


def _app_version():
    try:
        pkg = os.path.join(paths.home_dir(), "package.json")
        with open(pkg, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return str(data.get("version") or "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def _redact(text):
    """报告/日志脱敏：本地路径、用户名、邮箱、token 等。"""
    if text is None:
        return ""
    s = str(text)
    # JSON 日志里的路径常被转义成双反斜杠；统一先折叠成可读的单反斜杠再脱敏。
    s = s.replace("\\\\", "\\")
    roots = [
        (paths.home_dir(), "<SW_FORGE_HOME>"),
        (paths.work_dir(), "<SW_FORGE_WORK>"),
        (paths.logs_dir(), "<SW_FORGE_LOGS>"),
    ]
    home = os.path.expanduser("~")
    if home and home not in ("~", "/"):
        roots.insert(0, (home, "<USER_HOME>"))
    for root, token in roots:
        if not root:
            continue
        try:
            s = re.sub(re.escape(root), token, s, flags=re.I)
        except re.error:
            pass
        try:
            s = re.sub(re.escape(root.replace("\\", "/")), token, s, flags=re.I)
        except re.error:
            pass
    # 剩余盘符路径 / UNC 路径统一收口，避免泄漏本机目录结构。
    s = re.sub(r"(?i)\b[A-Z]:\\[^\s\"'<>|，。；;]+", "<PATH>", s)
    s = re.sub(r"\\\\[^\s\"'<>|，。；;]+", "<PATH>", s)
    user = (os.environ.get("USERNAME") or getpass.getuser() or "").strip()
    if len(user) >= 2:
        s = re.sub(r"(?i)(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(user),
                   "<USER>", s)
    s = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer <REDACTED>", s)
    s = re.sub(
        r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|authorization)\b"
        r"\s*[:=]\s*[^\s,;\"'<>]+",
        r"\1=<REDACTED>",
        s,
    )
    s = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "<EMAIL>", s)
    return s


def _read_tail(path, lines):
    if lines <= 0:
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return list(collections.deque(fh, maxlen=lines))
    except OSError:
        return []


def _latest_logs(lines):
    folder = paths.logs_dir()
    if not os.path.isdir(folder):
        return []
    picked = []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    runs = sorted((n for n in names if n.startswith("run-") and n.endswith(".jsonl")),
                  key=lambda n: os.path.getmtime(os.path.join(folder, n)), reverse=True)
    bridges = sorted((n for n in names if n.startswith("bridge-events-") and n.endswith(".jsonl")),
                     key=lambda n: os.path.getmtime(os.path.join(folder, n)), reverse=True)
    for name in runs[:1] + ["forge_mcp.log", "sw-bridge-stderr.log"] + bridges[:1]:
        path = os.path.join(folder, name)
        if os.path.isfile(path) and path not in picked:
            picked.append(path)
    recent = []
    for path in picked:
        tail = _read_tail(path, lines)
        if tail:
            recent.append({
                "name": os.path.basename(path),
                "path": path,
                "tail": _redact("".join(tail)),
            })
    return recent


def _recent_errors(lines=400, max_runs=5):
    folder = paths.logs_dir()
    if not os.path.isdir(folder):
        return []
    try:
        runs = [os.path.join(folder, n) for n in os.listdir(folder)
                if n.startswith("run-") and n.endswith(".jsonl")]
    except OSError:
        return []
    if not runs:
        return []
    # 当前 bug_report 自己可能刚开了一个新 run，失败记录常在之前 1~2 个 run 里；
    # 取最近几个 run 按时间从旧到新拼接，再保留最近 10 条失败 op。
    newest = sorted(runs, key=lambda p: os.path.getmtime(p), reverse=True)[:max_runs]
    out = []
    for path in reversed(newest):
        for raw in _read_tail(path, lines):
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get("kind") != "op" or rec.get("ok") is not False:
                continue
            out.append({
                "seq": rec.get("seq"),
                "time": rec.get("t"),
                "op": rec.get("op"),
                "code": rec.get("code"),
                "message": _redact(rec.get("msg") or rec.get("message") or ""),
            })
    return out[-10:]


def _bridge_health(enabled):
    if not enabled:
        return None
    port = 0
    try:
        port = paths.bridge_port()
    except Exception:  # noqa: BLE001
        port = 0
    if not port:
        port = 47901
    url = "http://127.0.0.1:%d/health" % port
    try:
        with urllib.request.urlopen(url, timeout=1.0) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "url": "http://127.0.0.1:%d/health" % port,
                "error": type(exc).__name__}
    data = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(data, dict):
        return {"available": False, "url": url, "error": "bad health payload"}
    op = data.get("op") if isinstance(data.get("op"), dict) else {}
    return {
        "available": True,
        "url": url,
        "daemon": data.get("daemon"),
        "child": data.get("child"),
        "ready": data.get("ready"),
        "pid": data.get("pid"),
        "opCount": data.get("opCount"),
        "port": data.get("port"),
        "pendingCount": data.get("pendingCount"),
        "busyCount": data.get("busyCount"),
        "currentOp": op.get("name"),
        "uptimeSec": data.get("uptimeSec"),
        "pythonVersion": (data.get("paths") or {}).get("pythonVersion")
        if isinstance(data.get("paths"), dict) else None,
    }


def _environment():
    return {
        "swForgeVersion": _app_version(),
        "python": platform.python_version(),
        "os": platform.system(),
        "osRelease": platform.release(),
        "osVersion": _redact(platform.version()),
    }


def _new_bug_id():
    stem = "BUG-%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:4])
    return stem


def _safe_bug_dir(bug_id):
    text = str(bug_id or "").strip()
    if not text or text in (".", "..") or re.search(r"[^A-Za-z0-9._-]", text):
        _bad("bugId 非法：%r" % (bug_id,))
    return os.path.join(_bugs_dir(), text)


def _render_markdown(report):
    lines = [
        "# [SW-Forge Bug] %s" % report.get("title", "未命名问题"),
        "",
        "- **Bug ID**：%s" % report.get("bugId"),
        "- **创建时间**：%s" % report.get("createdAt"),
        "- **严重级别**：%s" % report.get("severity"),
        "- **组件 / op**：%s%s" % (
            report.get("component") or "-",
            (" / " + report.get("op")) if report.get("op") else ""),
        "- **错误码**：%s" % (report.get("errorCode") or "-"),
        "- **反馈人邮箱**：%s" % (report.get("reporterEmail") or "（请填写你的邮箱）"),
        "",
        "## 现象描述",
        report.get("description") or "（未填写）",
        "",
        "## 复现步骤",
    ]
    steps = report.get("stepsToReproduce") or []
    if steps:
        for i, step in enumerate(steps, 1):
            lines.append("%d. %s" % (i, step))
    else:
        lines.append("（未填写）")
    lines += [
        "",
        "## 预期结果",
        report.get("expected") or "（未填写）",
        "",
        "## 实际结果",
        report.get("actual") or "（未填写）",
        "",
        "## 错误信息",
        report.get("errorMessage") or "（未填写）",
        "",
        "## 环境",
        "- SW Forge：%s" % report["environment"].get("swForgeVersion"),
        "- Python：%s" % report["environment"].get("python"),
        "- OS：%s %s" % (report["environment"].get("os"),
                         report["environment"].get("osRelease")),
    ]
    health = report.get("bridgeHealth")
    if health:
        if health.get("available"):
            lines.append("- 桥 health：ready=%s / child=%s / opCount=%s / 当前 op=%s"
                         % (health.get("ready"), health.get("child"),
                            health.get("opCount"), health.get("currentOp")))
        else:
            lines.append("- 桥 health：不可用（%s）" % health.get("error"))
    errors = report.get("recentErrors") or []
    if errors:
        lines += ["", "## 最近失败记录"]
        for err in errors:
            lines.append("- #%s %s `%s` %s：%s" % (
                err.get("seq"), err.get("time") or "", err.get("op") or "-",
                err.get("code") or "-", err.get("message") or ""))
    lines += [
        "",
        "## 日志",
        "最近日志已脱敏并附在 `bundle.zip` 的 `logs/` 目录中。",
        "",
    ]
    return "\n".join(lines)


def _make_zip(path, report_json_bytes, report_md_bytes, logs, extra=None):
    extra = extra or {}
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("report.json", report_json_bytes)
        zf.writestr("report.md", report_md_bytes)
        for name, payload in extra.items():
            zf.writestr(name, payload)
        used = set()
        for item in logs:
            name = item["name"]
            stem, ext = os.path.splitext(name)
            candidate = name
            n = 2
            while candidate in used:
                candidate = "%s-%d%s" % (stem, n, ext)
                n += 1
            used.add(candidate)
            zf.writestr("logs/" + candidate, item["tail"].encode("utf-8"))


def _email_body(report):
    lines = [
        "你好，",
        "",
        "这是一份来自 SW Forge 的 bug 报告，请查收附件。",
        "",
        "Bug ID: %s" % report.get("bugId"),
        "标题: %s" % report.get("title"),
        "严重级别: %s" % report.get("severity"),
        "组件/op: %s%s" % (
            report.get("component") or "-",
            (" / " + report.get("op")) if report.get("op") else ""),
        "错误码: %s" % (report.get("errorCode") or "-"),
        "反馈人邮箱: %s" % (report.get("reporterEmail") or "（请在此填写你的邮箱，方便回复）"),
        "",
        "现象:",
        report.get("description") or "（未填写）",
        "",
    ]
    steps = report.get("stepsToReproduce") or []
    if steps:
        lines.append("复现步骤:")
        for i, step in enumerate(steps, 1):
            lines.append("%d. %s" % (i, step))
        lines.append("")
    lines += [
        "预期: %s" % (report.get("expected") or "（未填写）"),
        "实际: %s" % (report.get("actual") or "（未填写）"),
    ]
    if report.get("errorMessage"):
        lines += ["", "错误信息:", report.get("errorMessage")]
    env = report.get("environment") or {}
    lines += [
        "",
        "环境: SW Forge %s / Python %s / %s %s" % (
            env.get("swForgeVersion"), env.get("python"),
            env.get("os"), env.get("osRelease")),
        "",
        "详细报告与脱敏日志见附件 bundle.zip。",
        "",
    ]
    return "\n".join(lines)


def _build_eml(report, zip_path):
    recipient = _clean_email(_recipient(), "收件人")
    reporter = _clean_email(report.get("reporterEmail"), "reporter_email")
    subject = "[SW-Forge Bug] %s %s" % (report.get("bugId"), report.get("title") or "未命名问题")
    msg = EmailMessage(policy=SMTP)
    msg["To"] = recipient
    msg["Subject"] = subject
    msg["X-Unsent"] = "1"
    msg["X-SW-Forge-Bug"] = str(report.get("bugId") or "")
    if reporter:
        msg["Reply-To"] = reporter
    msg.set_content(_email_body(report), charset="utf-8")
    attachment_included = False
    attachment_bytes = 0
    if os.path.isfile(zip_path):
        data = open(zip_path, "rb").read()
        attachment_bytes = len(data)
        if attachment_bytes <= MAX_ATTACHMENT_BYTES:
            msg.add_attachment(
                data, maintype="application", subtype="zip",
                filename="bundle-%s.zip" % report.get("bugId"),
            )
            attachment_included = True
        else:
            msg.set_content(
                _email_body(report) +
                "\n附件 bundle.zip 超过 %.1f MB，请手动把 bundle.zip 作为附件发送。\n"
                % (MAX_ATTACHMENT_BYTES / (1024.0 * 1024.0)),
                charset="utf-8",
            )
    return msg.as_bytes(), {
        "to": recipient,
        "subject": subject,
        "reporterEmail": reporter,
        "attachmentIncluded": attachment_included,
        "attachmentBytes": attachment_bytes,
        "emlFile": "bug_report.eml",
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def _open_eml(path, open_mail):
    if not open_mail:
        return False, "未自动打开（open_mail=false）；可双击 .eml 或手动用邮件客户端打开"
    try:
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
            return True, "已调用系统默认程序打开 .eml"
        return False, "当前系统不支持 os.startfile，请手动打开 %s" % path
    except Exception as exc:  # noqa: BLE001
        return False, "打开 .eml 失败（%s: %s）；请手动打开 %s" % (
            type(exc).__name__, exc, path)


def _write_report(folder, report, logs, report_extra=None):
    os.makedirs(folder, exist_ok=True)
    report_md = _render_markdown(report)
    report_json = json.dumps(report, ensure_ascii=False, indent=2, default=str).encode("utf-8")
    report_md_path = os.path.join(folder, "report.md")
    report_json_path = os.path.join(folder, "report.json")
    with open(report_md_path, "wb") as fh:
        fh.write(report_md.encode("utf-8"))
    with open(report_json_path, "wb") as fh:
        fh.write(report_json)
    zip_path = os.path.join(folder, "bundle.zip")
    _make_zip(zip_path, report_json, report_md.encode("utf-8"), logs, report_extra)
    return report_md_path, report_json_path, zip_path


@op
def bug_report(args):
    """生成可邮件发送的本地 Bug 报告包（离线，不连 SolidWorks）。action=create/list/show/email；收件人固定、不自动发信。"""
    args = _known_args(args or {})
    action = str(args.get("action") or "create").strip().lower()
    if action not in ("create", "list", "show", "email"):
        _bad("action 只支持 create / list / show / email")

    if action == "list":
        limit = _int(args, "limit", default=20, minimum=1, maximum=200)
        root = _bugs_dir()
        rows = []
        if os.path.isdir(root):
            for name in os.listdir(root):
                folder = os.path.join(root, name)
                rj = os.path.join(folder, "report.json")
                if not os.path.isfile(rj):
                    continue
                try:
                    with open(rj, "r", encoding="utf-8") as fh:
                        r = json.load(fh)
                except Exception:  # noqa: BLE001
                    continue
                rows.append({
                    "bugId": r.get("bugId") or name,
                    "title": r.get("title"),
                    "createdAt": r.get("createdAt"),
                    "severity": r.get("severity"),
                    "op": r.get("op"),
                    "errorCode": r.get("errorCode"),
                    "dir": folder,
                    "emlPath": os.path.join(folder, "bug_report.eml"),
                })
        rows.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
        total = len(rows)
        return {
            "ok": True,
            "action": "list",
            "bugsDir": root,
            "total": total,
            "shown": min(limit, total),
            "bugs": rows[:limit],
        }

    if action == "show":
        bug_id = _first(args, "bugId", "id")
        if not bug_id:
            _bad("show 需要 bugId")
        folder = _safe_bug_dir(bug_id)
        rj = os.path.join(folder, "report.json")
        if not os.path.isfile(rj):
            _not_found("找不到 bug 报告：%s（目录 %s）" % (bug_id, folder))
        with open(rj, "r", encoding="utf-8") as fh:
            report = json.load(fh)
        mail = {}
        mj = os.path.join(folder, "mail.json")
        if os.path.isfile(mj):
            try:
                with open(mj, "r", encoding="utf-8") as fh:
                    mail = json.load(fh)
            except Exception:  # noqa: BLE001
                mail = {}
        files = {}
        for key, name in (("reportJson", "report.json"), ("reportMd", "report.md"),
                          ("bundleZip", "bundle.zip"), ("eml", "bug_report.eml")):
            p = os.path.join(folder, name)
            if os.path.isfile(p):
                files[key] = {"path": p, "bytes": os.path.getsize(p)}
        out = {
            "ok": True,
            "action": "show",
            "bugId": report.get("bugId") or bug_id,
            "dir": folder,
            "files": files,
            "mail": mail,
        }
        if _bool(args, "include_report", "includeReport", default=True):
            out["report"] = report
        return out

    if action == "email":
        bug_id = _first(args, "bugId", "id")
        if not bug_id:
            _bad("email 需要 bugId")
        folder = _safe_bug_dir(bug_id)
        rj = os.path.join(folder, "report.json")
        if not os.path.isfile(rj):
            _not_found("找不到 bug 报告：%s（目录 %s）" % (bug_id, folder))
        with open(rj, "r", encoding="utf-8") as fh:
            report = json.load(fh)
        if "reporter_email" in args or "reporterEmail" in args:
            reporter = _clean_email(_first(args, "reporter_email", "reporterEmail"))
            report["reporterEmail"] = reporter
            with open(rj, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
            # 同步重写 report.md；bundle.zip 保留首次生成的版本即可。
            with open(os.path.join(folder, "report.md"), "w", encoding="utf-8") as fh:
                fh.write(_render_markdown(report))
        zip_path = os.path.join(folder, "bundle.zip")
        eml_bytes, mail = _build_eml(report, zip_path)
        eml_path = os.path.join(folder, "bug_report.eml")
        with open(eml_path, "wb") as fh:
            fh.write(eml_bytes)
        mail["emlPath"] = eml_path
        with open(os.path.join(folder, "mail.json"), "w", encoding="utf-8") as fh:
            json.dump(mail, fh, ensure_ascii=False, indent=2)
        opened, open_note = _open_eml(eml_path, _bool(args, "open_mail", "openMail"))
        mail["opened"] = opened
        mail["openNote"] = open_note
        with open(os.path.join(folder, "mail.json"), "w", encoding="utf-8") as fh:
            json.dump(mail, fh, ensure_ascii=False, indent=2)
        return {
            "ok": True,
            "action": "email",
            "bugId": report.get("bugId") or bug_id,
            "dir": folder,
            "emlPath": eml_path,
            "mail": mail,
            "opened": opened,
            "openNote": open_note,
            "message": "已生成草稿邮件：%s（收件人固定为 %s%s）" % (
                eml_path, mail["to"],
                "；已附 bundle.zip" if mail["attachmentIncluded"] else "；附件未内嵌，请手动附上"),
        }

    # create
    reporter = _clean_email(_first(args, "reporter_email", "reporterEmail"))
    title = _first(args, "title", default="")
    description = _first(args, "description", default="")
    if not title:
        title = "未命名问题"
    bug_id = _new_bug_id()
    folder = _safe_bug_dir(bug_id)
    while os.path.exists(folder):
        bug_id = _new_bug_id()
        folder = _safe_bug_dir(bug_id)
    log_lines = _int(args, "log_lines", "logLines",
                     default=_DEFAULT_LOG_LINES, minimum=0, maximum=_MAX_LOG_LINES)
    include_logs = _bool(args, "include_logs", "includeLogs", default=True)
    logs = _latest_logs(log_lines) if include_logs and log_lines > 0 else []
    logs_public = [{"name": item["name"], "lines": len(item["tail"].splitlines())}
                   for item in logs]
    report = {
        "schema": "sw-forge-bug/1",
        "bugId": bug_id,
        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "title": _redact(title),
        "severity": _first(args, "severity", default="normal"),
        "component": _first(args, "component", default="core"),
        "op": _first(args, "op", default=""),
        "errorCode": _first(args, "error_code", "errorCode", default=""),
        "errorMessage": _redact(_first(args, "error_message", "errorMessage", default="")),
        "description": _redact(description),
        "stepsToReproduce": [_redact(s) for s in _lines(args.get("steps") if args.get("steps") is not None else args.get("repro"))],
        "expected": _redact(_first(args, "expected", default="")),
        "actual": _redact(_first(args, "actual", default="")),
        "reporterEmail": reporter,
        "environment": _environment(),
        "bridgeHealth": _bridge_health(_bool(args, "include_health", "includeHealth", default=True)),
        "recentErrors": _recent_errors(),
        "logs": logs_public,
    }
    report_md_path, report_json_path, zip_path = _write_report(folder, report, logs)
    eml_bytes, mail = _build_eml(report, zip_path)
    eml_path = os.path.join(folder, "bug_report.eml")
    with open(eml_path, "wb") as fh:
        fh.write(eml_bytes)
    opened, open_note = _open_eml(eml_path, _bool(args, "open_mail", "openMail"))
    mail["emlPath"] = eml_path
    mail["opened"] = opened
    mail["openNote"] = open_note
    with open(os.path.join(folder, "mail.json"), "w", encoding="utf-8") as fh:
        json.dump(mail, fh, ensure_ascii=False, indent=2)
    return {
        "ok": True,
        "action": "create",
        "bugId": bug_id,
        "dir": folder,
        "files": {
            "reportJson": report_json_path,
            "reportMd": report_md_path,
            "bundleZip": zip_path,
            "eml": eml_path,
        },
        "mail": mail,
        "opened": opened,
        "openNote": open_note,
        "message": "已生成 bug 报告 %s（收件人固定 %s；邮件草稿 %s）" % (
            bug_id, mail["to"], eml_path),
    }