# -*- coding: utf-8 -*-
"""bug_report 编排实现（从 ops_bug.py 拆出，保持入口与行为不变）。"""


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
