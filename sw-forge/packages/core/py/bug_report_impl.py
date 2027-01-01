# -*- coding: utf-8 -*-
"""bug_report 编排实现（从 ops_bug.py 拆出，保持入口与行为不变）。"""


def _action_list(args, _int, _bugs_dir, json, os):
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


def _load_bug_folder(args, action, _first, _bad, _safe_bug_dir, os, _not_found, json):
    bug_id = _first(args, "bugId", "id")
    if not bug_id:
        _bad("%s 需要 bugId" % action)
    folder = _safe_bug_dir(bug_id)
    rj = os.path.join(folder, "report.json")
    if not os.path.isfile(rj):
        _not_found("找不到 bug 报告：%s（目录 %s）" % (bug_id, folder))
    with open(rj, "r", encoding="utf-8") as fh:
        report = json.load(fh)
    return bug_id, folder, rj, report


def _action_show(args, _first, _bad, _safe_bug_dir, os, _not_found, json, _bool):
    bug_id, folder, _, report = _load_bug_folder(
        args, "show", _first, _bad, _safe_bug_dir, os, _not_found, json)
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


def _update_reporter_email_if_requested(args, report, folder, rj, os, json,
                                        _first, _clean_email, _render_markdown):
    if "reporter_email" not in args and "reporterEmail" not in args:
        return
    reporter = _clean_email(_first(args, "reporter_email", "reporterEmail"))
    report["reporterEmail"] = reporter
    with open(rj, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
    # 同步重写 report.md；bundle.zip 保留首次生成的版本即可。
    with open(os.path.join(folder, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(_render_markdown(report))


def _action_email(args, _first, _bad, _safe_bug_dir, os, _not_found, json,
                  _clean_email, _render_markdown, _build_eml, _open_eml, _bool):
    bug_id, folder, rj, report = _load_bug_folder(
        args, "email", _first, _bad, _safe_bug_dir, os, _not_found, json)
    _update_reporter_email_if_requested(
        args, report, folder, rj, os, json, _first, _clean_email, _render_markdown)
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


def _allocate_bug_folder(_new_bug_id, _safe_bug_dir, os):
    bug_id = _new_bug_id()
    folder = _safe_bug_dir(bug_id)
    while os.path.exists(folder):
        bug_id = _new_bug_id()
        folder = _safe_bug_dir(bug_id)
    return bug_id, folder


def _collect_create_logs(args, _int, _bool, _DEFAULT_LOG_LINES, _MAX_LOG_LINES,
                         _latest_logs):
    log_lines = _int(args, "log_lines", "logLines",
                     default=_DEFAULT_LOG_LINES, minimum=0, maximum=_MAX_LOG_LINES)
    include_logs = _bool(args, "include_logs", "includeLogs", default=True)
    logs = _latest_logs(log_lines) if include_logs and log_lines > 0 else []
    logs_public = [{"name": item["name"], "lines": len(item["tail"].splitlines())}
                   for item in logs]
    return logs, logs_public


def _build_create_report(args, bug_id, reporter, title, description, logs_public,
                         _first, _redact, _lines, _environment, _bridge_health,
                         _bool, _recent_errors, time):
    return {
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


def _write_draft_mail(args, folder, report, zip_path, _build_eml, os, json,
                      _open_eml, _bool):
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
    return eml_path, mail, opened, open_note


def _action_create(args, _DEFAULT_LOG_LINES, _MAX_LOG_LINES, _bool, _bridge_health,
                   _build_eml, _clean_email, _environment, _first, _int, _latest_logs,
                   _lines, _new_bug_id, _open_eml, _recent_errors, _redact,
                   _safe_bug_dir, _write_report, json, os, time):
    reporter = _clean_email(_first(args, "reporter_email", "reporterEmail"))
    title = _first(args, "title", default="")
    description = _first(args, "description", default="")
    if not title:
        title = "未命名问题"
    bug_id, folder = _allocate_bug_folder(_new_bug_id, _safe_bug_dir, os)
    logs, logs_public = _collect_create_logs(
        args, _int, _bool, _DEFAULT_LOG_LINES, _MAX_LOG_LINES, _latest_logs)
    report = _build_create_report(
        args, bug_id, reporter, title, description, logs_public,
        _first, _redact, _lines, _environment, _bridge_health,
        _bool, _recent_errors, time)
    report_md_path, report_json_path, zip_path = _write_report(folder, report, logs)
    eml_path, mail, opened, open_note = _write_draft_mail(
        args, folder, report, zip_path, _build_eml, os, json, _open_eml, _bool)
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


def run(args, *,
        _DEFAULT_LOG_LINES, _MAX_LOG_LINES, _bad, _bool, _bridge_health, _bugs_dir,
        _build_eml, _clean_email, _environment, _first, _int, _known_args, _latest_logs,
        _lines, _new_bug_id, _not_found, _open_eml, _recent_errors, _redact,
        _render_markdown, _safe_bug_dir, _write_report, json, os, time,):
    """bug_report 主体；依赖由 ops_bug.py 入口注入以保持测试接缝。"""
    args = _known_args(args or {})
    action = str(args.get("action") or "create").strip().lower()
    if action not in ("create", "list", "show", "email"):
        _bad("action 只支持 create / list / show / email")

    if action == "list":
        return _action_list(args, _int, _bugs_dir, json, os)
    if action == "show":
        return _action_show(
            args, _first, _bad, _safe_bug_dir, os, _not_found, json, _bool)
    if action == "email":
        return _action_email(
            args, _first, _bad, _safe_bug_dir, os, _not_found, json,
            _clean_email, _render_markdown, _build_eml, _open_eml, _bool)

    # create
    return _action_create(
        args, _DEFAULT_LOG_LINES, _MAX_LOG_LINES, _bool, _bridge_health,
        _build_eml, _clean_email, _environment, _first, _int, _latest_logs,
        _lines, _new_bug_id, _open_eml, _recent_errors, _redact,
        _safe_bug_dir, _write_report, json, os, time)
