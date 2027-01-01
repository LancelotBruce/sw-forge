# -*- coding: utf-8 -*-
"""delivery_audit 编排实现（从 ops_delivery.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _apply_artifacts_gate, _attach_summary, _audit, _bad, _export_required,
        _gate_defer, _gate_present, _gate_status_payload, _load_retired, _retired_file,
        _save_retired, recorder, time,
    ):
    """delivery_audit 主体；依赖由 ops_delivery.py 入口注入以保持测试接缝。"""
    args = args or {}
    action = str(args.get("action") or "audit").strip().lower()
    if action not in ("audit", "affected", "retire", "unretire", "status", "present", "defer"):
        _bad("action 只认 audit/affected/retire/unretire/status/present/defer")
    if action == "status":
        return _gate_status_payload(args)
    if action == "present":
        return _gate_present(args)
    if action == "defer":
        return _gate_defer(args)
    run = str(args.get("run") or "").strip()
    doc = str(args.get("doc") or "").strip()
    want_summary = bool(args.get("summary", False))

    def _with_summary(result):
        if want_summary and isinstance(result, dict):
            _attach_summary(result, result.get("checks"), "delivery_audit")
        return result

    def _finish(result):
        if isinstance(result, dict):
            _apply_artifacts_gate(result, args)
        return _with_summary(result)

    if action == "audit":
        return _finish(_audit(run, doc, export_required=_export_required(args)))

    if action == "affected":
        result = _audit(run, doc, export_required=_export_required(args))
        result["action"] = "affected"
        result["affectedOnly"] = True
        return _finish(result)

    if action == "retire":
        reason = str(args.get("reason") or "").strip()
        if not reason:
            _bad("retire 必须给 reason（说明为什么退役，便于之后审计）")
        if not run:
            _bad("retire 必须给 run 标识（可用 recorder 的 run 名或子串）")
        try:
            item = recorder.pick_run(run)
        except recorder.IOException as exc:
            _bad(str(exc))
        resolved = item["run"]
        runs = _load_retired()
        entry = {
            "run": resolved,
            "reason": reason,
            "retiredAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "retiredBy": "delivery_audit",
        }
        runs[resolved] = entry
        _save_retired(runs)
        return {
            "ok": True,
            "action": "retire",
            "run": resolved,
            "retired": True,
            "reason": reason,
            "info": entry,
            "retiredFile": _retired_file(),
            "retiredRuns": sorted(runs.keys()),
            "note": "已写入退役元数据；原 run 文件保留，可用 unretire 撤销。",
        }

    # action == "unretire"
    if not run:
        _bad("unretire 必须给 run 标识（可用 recorder 的 run 名或子串）")
    runs = _load_retired()
    resolved = run
    try:
        item = recorder.pick_run(run)
        resolved = item["run"]
    except recorder.IOException:
        # 日志文件可能已被清理，但退役元数据仍可按名称撤销
        if run not in runs:
            _bad("找不到这个 run：%s，且退役列表中也没有" % run)
    removed = runs.pop(resolved, None)
    if removed is None:
        # 允许用子串撤销已退役的条目
        for key in list(runs.keys()):
            if run in key:
                resolved = key
                removed = runs.pop(key)
                break
    if removed is not None:
        _save_retired(runs)
    return {
        "ok": True,
        "action": "unretire",
        "run": resolved,
        "retired": False,
        "removed": removed is not None,
        "info": removed,
        "retiredFile": _retired_file(),
        "retiredRuns": sorted(runs.keys()),
        "note": "已撤销退役标记。" if removed is not None else "该 run 本来就没有退役标记。",
    }
