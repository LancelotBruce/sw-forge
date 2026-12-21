# -*- coding: utf-8 -*-
"""
delivery_audit —— G5 交付审计 / 证据新鲜度（只读录制流水账，不连接 SolidWorks）。

动作：
  audit     审计最近/指定 run：找最后一次几何变更，检查其后的保存/导出/回读/看图证据
            是否新鲜、是否有失败 op，给出 verdict（pass/warn/fail/retired/empty）
  affected  只返回失败/过期检查项（affectedChecks）与建议刷新调用
  retire    把指定 run 标记为「已退役/不纳入交付」（必须给 reason；不删除原文件）
  unretire  撤销退役标记（可恢复）

元数据写在日志目录的 sidecar retired-runs.json（可用 SW_FORGE_RETIRED_RUNS 覆盖），
不修改、不删除任何 run-*.jsonl 原文件。
"""

from __future__ import annotations

import json
import os
import time

import paths
import recorder

OPS = {}

_GEOM_EXACT = {
    "build", "sketch", "sketch_face", "plane", "axis", "dimension", "delete",
    "hole_wizard", "revolve", "extrude", "cut", "loft", "sweep",
    "param_set", "param_equation", "param_config",
    "mesh_import", "mesh_to_solid", "mesh_transform", "mesh_boolean",
}
_GEOM_PREFIXES = ("feat_", "surf_", "sm_", "dwg_")
_EXPORT_EXACT = {"export"}
_EXPORT_PREFIXES = ("dwg_export", "mesh_export", "sm_export")
_VIEW_OPS = {"view", "capture"}
_SELF_OPS = {"delivery_audit", "journal", "journal_mark"}


def op(func):
    OPS[func.__name__] = func
    return func


def _bad(message):
    import sw_com
    raise sw_com.SwError("BAD_REQUEST：" + message)


def _expand(raw):
    return os.path.abspath(os.path.expanduser(os.path.expandvars(str(raw))))


def _retired_file():
    raw = os.environ.get("SW_FORGE_RETIRED_RUNS", "").strip()
    if raw:
        return _expand(raw)
    return _expand(os.path.join(paths.logs_dir(), "retired-runs.json"))


def _load_retired():
    path = _retired_file()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:  # noqa: BLE001
        return {}
    runs = data.get("runs") if isinstance(data, dict) else None
    if isinstance(runs, dict):
        return dict(runs)
    return {}


def _save_retired(runs):
    path = _retired_file()
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    payload = {
        "version": 1,
        "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "runs": runs,
    }
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _is_geom(op_name):
    name = str(op_name or "")
    return name in _GEOM_EXACT or name.startswith(_GEOM_PREFIXES)


def _is_export(op_name):
    name = str(op_name or "")
    return name in _EXPORT_EXACT or name.startswith(_EXPORT_PREFIXES)


def _brief(row):
    if not row:
        return None
    out = {
        "seq": row.get("seq"),
        "op": row.get("op"),
        "t": row.get("t") or "",
        "ok": bool(row.get("ok")),
    }
    if row.get("code"):
        out["code"] = row.get("code")
    if isinstance(row.get("res"), dict) and row["res"]:
        out["res"] = row["res"]
    doc = row.get("doc")
    if isinstance(doc, dict):
        if doc.get("title"):
            out["title"] = doc.get("title")
        if doc.get("path"):
            out["path"] = doc.get("path")
    return out


def _seq_of(row):
    try:
        return int(row.get("seq") or 0)
    except (TypeError, ValueError):
        return 0


def _normalize_records(records):
    out = []
    for index, row in enumerate(records or [], start=1):
        if not isinstance(row, dict):
            continue
        item = dict(row)
        if not _seq_of(item):
            item["seq"] = index
        out.append(item)
    return out


def _check(check_id, label, target, last, geom_seq, refresh_tool, refresh_op):
    """对比 target 记录是否晚于最后一次几何变更。"""
    target_seq = _seq_of(last) if last else 0
    if not last:
        status = "missing"
    elif geom_seq and target_seq > geom_seq:
        status = "fresh"
    else:
        status = "stale"
    return {
        "id": check_id,
        "label": label,
        "ok": status == "fresh",
        "status": status,
        "seq": target_seq or None,
        "op": (last or {}).get("op") or "",
        "t": (last or {}).get("t") or "",
        "refreshTool": refresh_tool,
        "refreshOp": refresh_op,
        "refreshHint": "%s（op=%s）" % (refresh_tool, refresh_op),
    }


def _empty_result(action, run="", reason=""):
    info = {
        "ok": True,
        "action": action,
        "run": "",
        "path": "",
        "retired": False,
        "verdict": "empty",
        "blockers": [],
        "warnings": [],
        "checks": [],
        "affectedChecks": [],
        "evidence": {"lastGeom": None, "lastSave": None, "lastExport": None,
                     "lastInspect": None, "lastView": None, "lastClose": None},
        "counts": {"records": 0, "ops": 0, "failedOps": 0, "steps": 0, "marks": 0},
        "retiredFile": _retired_file(),
        "note": reason or "还没有录制流水账；先用桥跑一次 op 或设 SW_FORGE_LOG=1。",
    }
    return info


def _audit(run=""):
    try:
        recent = recorder.runs(1)
    except Exception:  # noqa: BLE001
        recent = []
    if not recent:
        return _empty_result("audit", run=run)
    try:
        bundle = recorder.read(run=run) if str(run or "").strip() else recorder.read()
    except recorder.IOException as exc:
        _bad(str(exc))
    resolved = bundle.get("run") or ""
    raw_records = bundle.get("records") or []
    records = _normalize_records(raw_records)

    session = next((r for r in records if r.get("kind") == "session"), None)
    ops = [r for r in records
           if r.get("kind") == "op" and str(r.get("op") or "") not in _SELF_OPS]
    steps = [r for r in records if r.get("kind") == "step"]
    marks = [r for r in records if r.get("kind") == "mark"]

    def _last(pred):
        for row in reversed(ops):
            if pred(row):
                return row
        return None

    ok_ops = [r for r in ops if r.get("ok")]
    last_geom = None
    for row in reversed(ok_ops):
        if _is_geom(row.get("op")):
            last_geom = row
            break
    last_save = _last(lambda r: r.get("op") == "save" and r.get("ok"))
    last_export = _last(lambda r: _is_export(r.get("op")) and r.get("ok"))
    last_inspect = _last(lambda r: r.get("op") == "inspect" and r.get("ok"))
    last_view = _last(lambda r: str(r.get("op") or "") in _VIEW_OPS and r.get("ok"))
    last_close = _last(lambda r: r.get("op") == "close" and r.get("ok"))
    last_file_evidence = None
    for row in reversed(ok_ops):
        if row.get("op") == "save" or _is_export(row.get("op")):
            last_file_evidence = row
            break

    geom_seq = _seq_of(last_geom) if last_geom else 0
    failed_ops = [r for r in ops if not r.get("ok")]

    checks = []
    blockers = []
    warnings = []
    if last_geom:
        save_check = _check("fresh_save", "保存晚于最近几何变更", "save",
                            last_save, geom_seq, "sw_forge_save", "save")
        export_check = _check("fresh_export", "导出回执晚于最近几何变更", "export",
                              last_export, geom_seq, "sw_forge_export", "export")
        inspect_check = _check("fresh_inspect", "回读检查晚于最近几何变更", "inspect",
                               last_inspect, geom_seq, "sw_forge_measure", "inspect")
        view_check = _check("fresh_view", "看图证据晚于最近几何变更", "view",
                            last_view, geom_seq, "sw_forge_view", "view")
        checks.extend([save_check, export_check, inspect_check, view_check])
        if not save_check["ok"]:
            blockers.append({
                "code": "GEOMETRY_UNSAVED",
                "message": "最后一次几何变更（seq=%s %s）之后没有成功保存；当前交付无落盘证据。"
                           % (geom_seq, last_geom.get("op")),
                "seq": geom_seq,
                "op": last_geom.get("op"),
                "refresh": save_check["refreshHint"],
            })
        if not inspect_check["ok"]:
            warnings.append({
                "code": "EVIDENCE_INSPECT_STALE",
                "message": "最后一次几何变更之后没有成功 inspect 回读。",
                "seq": geom_seq,
                "refresh": inspect_check["refreshHint"],
            })
        if not export_check["ok"]:
            warnings.append({
                "code": "EVIDENCE_EXPORT_STALE",
                "message": "最后一次几何变更之后没有成功导出回执（如不需要导出可忽略）。",
                "seq": geom_seq,
                "refresh": export_check["refreshHint"],
            })
        if not view_check["ok"]:
            warnings.append({
                "code": "EVIDENCE_VIEW_STALE",
                "message": "最后一次几何变更之后没有成功看图证据。",
                "seq": geom_seq,
                "refresh": view_check["refreshHint"],
            })
        late_failed = [r for r in failed_ops if _seq_of(r) > geom_seq]
        late_failed_check = {
            "id": "no_failed_after_geom",
            "label": "最近几何变更后无失败 op",
            "ok": not late_failed,
            "status": "fresh" if not late_failed else "stale",
            "seq": _seq_of(late_failed[-1]) if late_failed else None,
            "op": late_failed[-1].get("op") if late_failed else "",
            "t": late_failed[-1].get("t") if late_failed else "",
            "refreshTool": "sw_forge_measure",
            "refreshOp": "inspect",
            "refreshHint": "先修复失败 op，再 sw_forge_measure（op=inspect）回读",
        }
        checks.append(late_failed_check)
        if late_failed:
            blockers.append({
                "code": "FAILED_OP_AFTER_GEOMETRY",
                "message": "最近几何变更之后有 %d 条失败 op：%s"
                           % (len(late_failed), ", ".join(
                               sorted({str(r.get("op")) for r in late_failed}))),
                "seq": _seq_of(late_failed[-1]),
                "ops": [r.get("op") for r in late_failed],
                "refresh": late_failed_check["refreshHint"],
            })
    else:
        if ops:
            warnings.append({
                "code": "NO_GEOMETRY_OPS",
                "message": "本 run 没有几何变更 op，只有读取/检查类调用。",
            })

    if failed_ops and not any(b.get("code") == "FAILED_OP_AFTER_GEOMETRY" for b in blockers):
        # 失败发生在几何变更之前/之后已保存，仍提示但不阻断最新交付
        warnings.append({
            "code": "FAILED_OPS_PRESENT",
            "message": "本 run 有 %d 条失败 op（%s）。"
                       % (len(failed_ops), ", ".join(
                           sorted({str(r.get("op")) for r in failed_ops}))),
            "ops": [r.get("op") for r in failed_ops],
        })

    retired_map = _load_retired()
    retired_info = retired_map.get(resolved)
    retired = bool(retired_info)
    if retired:
        verdict = "retired"
    elif not records:
        verdict = "empty"
    elif blockers:
        verdict = "fail"
    elif warnings:
        verdict = "warn"
    else:
        verdict = "pass"

    affected = []
    if not retired:
        for row in checks:
            if not row["ok"]:
                affected.append({
                    "id": row["id"],
                    "label": row["label"],
                    "status": row["status"],
                    "seq": row.get("seq"),
                    "refreshTool": row["refreshTool"],
                    "refreshOp": row["refreshOp"],
                    "refreshHint": row["refreshHint"],
                })

    evidence = {
        "sessionVersion": (session or {}).get("version") if session else None,
        "lastGeom": _brief(last_geom),
        "lastSave": _brief(last_save),
        "lastExport": _brief(last_export),
        "lastFileEvidence": _brief(last_file_evidence),
        "lastInspect": _brief(last_inspect),
        "lastView": _brief(last_view),
        "lastClose": _brief(last_close),
        "lastFailed": _brief(failed_ops[-1]) if failed_ops else None,
        "geomSeq": geom_seq,
    }
    return {
        "ok": True,
        "action": "audit",
        "run": resolved,
        "path": bundle.get("path") or "",
        "retired": retired,
        "retiredInfo": retired_info or None,
        "verdict": verdict,
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
        "affectedChecks": affected,
        "evidence": evidence,
        "counts": {
            "records": len(records),
            "ops": len(ops),
            "failedOps": len(failed_ops),
            "steps": len(steps),
            "marks": len(marks),
        },
        "retiredFile": _retired_file(),
        "retiredRuns": sorted(retired_map.keys()),
        "note": "纯日志审计，未连接/未修改 SolidWorks 与源文件。",
    }


@op
def delivery_audit(args):
    """交付审计与证据新鲜度：审计最近/指定 run 的几何变更、保存、导出、回读、看图证据与失败项；支持退役/撤销退役。"""
    args = args or {}
    action = str(args.get("action") or "audit").strip().lower()
    if action not in ("audit", "affected", "retire", "unretire"):
        _bad("action 只认 audit/affected/retire/unretire")
    run = str(args.get("run") or "").strip()

    if action == "audit":
        return _audit(run)

    if action == "affected":
        result = _audit(run)
        result["action"] = "affected"
        result["affectedOnly"] = True
        return result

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