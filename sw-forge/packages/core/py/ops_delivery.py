# -*- coding: utf-8 -*-
"""
delivery —— 交付证据链：verify_delivery（S4 原生重开核验）与 delivery_audit（G5 审计）。

verify_delivery（写 op，需要 doc；会按需关闭并重开零件）：
  · 对比最近 save/export 回执与盘上 size/mtime/sha256；不符/缺失报 DELIVERY_STALE
  · reopen:true 时先记录保存前快照 → 关闭目标件 → OpenDoc6 重开 → 比对体积/bbox/
    实体数/特征数/特征错误/NeedsRebuild2/geometry_diag，输出结构化 receipt
  · 回执写日志目录 verify-receipts.json（SW_FORGE_VERIFY_RECEIPTS 可覆盖）

delivery_audit（纯离线读录制流水账，不连接 SolidWorks）：
  audit     审计最近/指定 run：几何/保存/导出/回读/看图 + fresh_verify（要求最后一次
            几何或导出之后有成功 verify_delivery，且盘上 sha256 仍与回执一致）
  affected  只返回失败/过期检查项（affectedChecks）与建议刷新调用
  retire    把指定 run 标记为「已退役/不纳入交付」（必须给 reason；不删除原文件）
  unretire  撤销退役标记（可恢复）

元数据写在日志目录的 sidecar retired-runs.json / verify-receipts.json，
不修改、不删除任何 run-*.jsonl 原文件。
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import time

import paths
import recorder
import sw_com
from sw_forge_runtime import _sw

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


def _norm_path(raw):
    return os.path.normcase(os.path.abspath(_expand(raw)))


def _verify_receipts_file():
    raw = os.environ.get("SW_FORGE_VERIFY_RECEIPTS", "").strip()
    if raw:
        return _expand(raw)
    return _expand(os.path.join(paths.logs_dir(), "verify-receipts.json"))


def _load_json(path, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else default
    except Exception:  # noqa: BLE001
        return default


def _store_verify_receipt(receipt):
    path = _verify_receipts_file()
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    data = _load_json(path, {})
    records = data.get("records") if isinstance(data.get("records"), dict) else {}
    target = str(receipt.get("path") or "")
    entry = dict(receipt)
    entry["receiptFile"] = path
    if target:
        records[_norm_path(target)] = entry
        if len(records) > 200:
            ordered = sorted(records.items(),
                             key=lambda item: str((item[1] or {}).get("verifiedAt") or ""))
            records = dict(ordered[-200:])
    payload = {
        "version": 1,
        "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "records": records,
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
    return path


def _disk_facts(path):
    st = os.stat(path)
    h = hashlib.sha256()
    with io.open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return {
        "path": os.path.abspath(path),
        "size": int(st.st_size),
        "mtime": int(st.st_mtime),
        "sha256": h.hexdigest(),
    }


def _latest_file_receipt(path):
    """在最近一个 run 里找指定路径最近一次成功的 save/export 回执。"""
    try:
        bundle = recorder.read()
    except Exception:  # noqa: BLE001
        return None
    want = _norm_path(path)
    for row in reversed(_normalize_records(bundle.get("records") or [])):
        if row.get("kind") != "op" or not row.get("ok"):
            continue
        op_name = str(row.get("op") or "")
        if op_name != "save" and not _is_export(op_name):
            continue
        res = row.get("res") if isinstance(row.get("res"), dict) else {}
        receipt = res.get("receipt") if isinstance(res.get("receipt"), dict) else None
        if not receipt:
            continue
        local = receipt.get("local_copy") or receipt.get("path") or res.get("path")
        if not local or _norm_path(local) != want:
            continue
        return {
            "receipt": dict(receipt),
            "seq": _seq_of(row),
            "op": op_name,
            "t": row.get("t") or "",
        }
    return None


def _summarize_diag(diag):
    if not isinstance(diag, dict):
        return None
    out = {}
    for key in ("ok", "skipped", "body_count", "face_count", "edge_count",
                "vertex_count", "axisymmetric_likely", "bent_likely", "reason"):
        if key in diag:
            out[key] = diag.get(key)
    return out


def _take_snapshot(sw, doc_ref, doc_obj, diag="auto"):
    import ops_doc
    data = ops_doc.inspect({"doc": doc_ref, "features": True, "diag": diag})
    if not isinstance(data, dict):
        raise sw_com.SwError("SNAPSHOT_FAILED：inspect 没返回数据")
    features = data.get("features") if isinstance(data.get("features"), list) else []
    fe = sw_com.feature_errors(doc_obj)
    snap = {
        "volume_mm3": data.get("volume_mm3"),
        "bbox": data.get("bbox"),
        "solidCount": data.get("solidCount"),
        "modelingFeatureCount": data.get("modelingFeatureCount"),
        "featureCount": len(features),
        "geometry_diag": _summarize_diag(data.get("geometry_diag")),
        "needsRebuild": sw_com.needs_rebuild(doc_obj),
        "featureErrorScan": {
            "ok": bool(fe.get("ok")),
            "errors": list(fe.get("errors") or [])[:20],
            "warnings": list(fe.get("warnings") or [])[:20],
            "error": fe.get("error") or "",
        },
    }
    return snap


def _check_row(check_id, ok, expected=None, actual=None, detail="", status=None):
    row = {
        "id": check_id,
        "ok": bool(ok),
        "status": status or ("fresh" if ok else "stale"),
    }
    if expected is not None:
        row["expected"] = expected
    if actual is not None:
        row["actual"] = actual
    if detail:
        row["detail"] = detail
    return row


def _bbox_tuple(box):
    if not isinstance(box, dict):
        return None
    vals = []
    for key in ("min_mm", "max_mm", "size_mm"):
        seq = box.get(key)
        if not isinstance(seq, (list, tuple)) or len(seq) < 3:
            return None
        try:
            vals.extend(float(v) for v in seq[:3])
        except (TypeError, ValueError):
            return None
    return vals


def _compare_snapshots(before, after, rel_tol, bbox_tol):
    checks = []

    def _num(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    bvol, avol = _num(before.get("volume_mm3")), _num(after.get("volume_mm3"))
    checks.append(_check_row("volume_positive", avol is not None and avol > 0,
                             ">0", after.get("volume_mm3")))
    if bvol is None or avol is None:
        checks.append(_check_row("volume_match", False, before.get("volume_mm3"),
                                 after.get("volume_mm3"), "体积缺失"))
    else:
        diff = abs(avol - bvol)
        ok = diff <= max(abs(bvol), 1.0) * rel_tol
        checks.append(_check_row("volume_match", ok, round(bvol, 6), round(avol, 6),
                                 "Δ=%.6f mm3（rel_tol=%g）" % (diff, rel_tol)))

    bbox_b, bbox_a = _bbox_tuple(before.get("bbox")), _bbox_tuple(after.get("bbox"))
    if bbox_b is None or bbox_a is None:
        checks.append(_check_row("bbox_match", False, before.get("bbox"),
                                 after.get("bbox"), "包围盒缺失"))
    else:
        diff = max(abs(x - y) for x, y in zip(bbox_b, bbox_a))
        checks.append(_check_row("bbox_match", diff <= bbox_tol, None, None,
                                 "最大差 %.6f mm（bbox_tol_mm=%g）" % (diff, bbox_tol)))

    for key in ("solidCount", "modelingFeatureCount", "featureCount"):
        bv, av = before.get(key), after.get(key)
        ok = bv is not None and av is not None and bv == av
        checks.append(_check_row(key + "_match", ok, bv, av))
    checks.append(_check_row("solid_count_positive",
                             isinstance(after.get("solidCount"), int)
                             and after.get("solidCount") > 0,
                             ">0", after.get("solidCount")))

    nr = after.get("needsRebuild")
    checks.append(_check_row("needs_rebuild_clear", nr is False, False, nr,
                             "" if nr is not None else "NeedsRebuild2 读不到"))

    fe = after.get("featureErrorScan") if isinstance(after.get("featureErrorScan"), dict) else {}
    fe_ok = bool(fe.get("ok")) and not fe.get("errors")
    detail = ""
    if not fe.get("ok"):
        detail = fe.get("error") or "特征错误码扫描失败"
    elif fe.get("errors"):
        detail = "错误特征: " + ", ".join(
            "%s(%s)" % (r.get("name"), r.get("code")) for r in fe["errors"][:6])
    checks.append(_check_row("feature_errors_clear", fe_ok, [], fe.get("errors") or [],
                             detail))

    bdiag, adiag = before.get("geometry_diag"), after.get("geometry_diag")
    if not isinstance(bdiag, dict) or not isinstance(adiag, dict):
        checks.append(_check_row("geometry_diag_match", False, bdiag, adiag,
                                 "geometry_diag 缺失"))
    elif bdiag.get("skipped") or adiag.get("skipped"):
        checks.append(_check_row("geometry_diag_match", True, bdiag, adiag,
                                 "拓扑自检 skipped（不据此判失败）"))
    else:
        same = (bool(bdiag.get("ok")) == bool(adiag.get("ok"))
                and bdiag.get("face_count") == adiag.get("face_count")
                and bdiag.get("body_count") == adiag.get("body_count"))
        checks.append(_check_row("geometry_diag_match", same, bdiag, adiag))
    return checks


def _raise_verify(receipt, code, message):
    receipt["ok"] = False
    receipt["verdict"] = "fail"
    receipt["code"] = code
    try:
        receipt["receiptFile"] = _store_verify_receipt(receipt)
    except Exception as exc:  # noqa: BLE001
        receipt["receiptFileError"] = "%s: %s" % (type(exc).__name__, exc)
    exc = sw_com.SwError("%s：%s" % (code, message))
    exc.data = receipt
    raise exc


def _return_verify(receipt):
    try:
        receipt["receiptFile"] = _store_verify_receipt(receipt)
    except Exception as exc:  # noqa: BLE001
        receipt["receiptFileError"] = "%s: %s" % (type(exc).__name__, exc)
    return receipt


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
                     "lastInspect": None, "lastView": None, "lastClose": None,
                     "lastVerify": None},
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
    last_verify_any = _last(lambda r: r.get("op") == "verify_delivery")
    last_verify_ok = None
    if last_verify_any and last_verify_any.get("ok"):
        vres = last_verify_any.get("res") if isinstance(last_verify_any.get("res"), dict) else {}
        if vres.get("verdict") in ("pass", "warn"):
            last_verify_ok = last_verify_any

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

    export_seq = _seq_of(last_export) if last_export else 0
    verify_anchor = max(geom_seq, export_seq)
    if verify_anchor:
        v_seq = _seq_of(last_verify_ok) if last_verify_ok else 0
        v_status = "fresh"
        v_detail = ""
        if last_verify_ok is None:
            if last_verify_any is not None:
                v_status = "stale"
                vlast = last_verify_any.get("res") if isinstance(last_verify_any.get("res"), dict) else {}
                v_detail = "最近一次 verify_delivery 未成功（%s）" % (
                    vlast.get("code") or last_verify_any.get("code") or "unknown")
            else:
                v_status = "missing"
                v_detail = "本 run 尚无 verify_delivery 记录"
        elif v_seq <= verify_anchor:
            v_status = "stale"
            v_detail = "核验 seq=%s 早于最近几何/导出 seq=%s" % (v_seq, verify_anchor)
        else:
            vres = last_verify_ok.get("res") if isinstance(last_verify_ok.get("res"), dict) else {}
            vpath = str(vres.get("path") or "")
            vsha = str(vres.get("sha256") or "").lower()
            if not vpath or not vsha:
                v_status = "stale"
                v_detail = "核验记录缺 path 或 sha256"
            else:
                try:
                    disk = _disk_facts(vpath)
                except OSError as exc:
                    v_status = "stale"
                    v_detail = "盘上文件读不到：%s" % exc
                else:
                    if disk["sha256"].lower() != vsha:
                        v_status = "stale"
                        v_detail = "盘上 sha256 与核验回执不一致（文件已被改动）"
                    elif vres.get("size") is not None and disk["size"] != vres.get("size"):
                        v_status = "stale"
                        v_detail = "盘上文件大小与核验回执不一致"
                    else:
                        v_detail = "sha256 与盘上一致"
        verify_check = {
            "id": "fresh_verify",
            "label": "原生重开/哈希核验晚于最近几何或导出且盘上哈希一致",
            "ok": v_status == "fresh",
            "status": v_status,
            "seq": _seq_of(last_verify_ok) if last_verify_ok else (
                _seq_of(last_verify_any) if last_verify_any else None),
            "op": "verify_delivery",
            "t": (last_verify_ok or last_verify_any or {}).get("t") or "",
            "detail": v_detail,
            "anchorSeq": verify_anchor,
            "refreshTool": "sw_op",
            "refreshOp": "verify_delivery",
            "refreshHint": "sw_op（op=verify_delivery，doc=<目标文档>，reopen=true）",
        }
        checks.append(verify_check)
        if not verify_check["ok"]:
            blockers.append({
                "code": "DELIVERY_STALE",
                "message": "最后一次几何/导出（seq=%s）之后缺少与盘上 sha256 一致的成功 verify_delivery：%s"
                           % (verify_anchor, v_detail),
                "seq": verify_anchor,
                "status": v_status,
                "refresh": verify_check["refreshHint"],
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
                    **({"detail": row["detail"]} if row.get("detail") else {}),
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
        "lastVerify": _brief(last_verify_any),
        "lastFailed": _brief(failed_ops[-1]) if failed_ops else None,
        "geomSeq": geom_seq,
        "verifyAnchorSeq": verify_anchor,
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
def verify_delivery(args):
    """交付证据核验（S4）：比对最近 save/export 回执与盘上 size/mtime/sha256；reopen=true 时关闭并重开零件，核验体积/bbox/特征/重建状态并写结构化回执。"""
    args = args or {}
    doc_ref = str(args.get("doc") or "").strip()
    if not doc_ref:
        raise sw_com.SwError("BAD_REQUEST：verify_delivery 必须给 doc（文档标题或全路径）")
    try:
        rel_tol = float(args.get("rel_tol", 1e-5))
        bbox_tol = float(args.get("bbox_tol_mm", 0.01))
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：rel_tol / bbox_tol_mm 必须是数字")
    if not (rel_tol > 0 and rel_tol <= 1):
        raise sw_com.SwError("BAD_REQUEST：rel_tol 需在 (0, 1]")
    if bbox_tol < 0:
        raise sw_com.SwError("BAD_REQUEST：bbox_tol_mm 不能为负")
    reopen = bool(args.get("reopen", False))
    keep_open = bool(args.get("keep_open", True))
    diag_arg = args.get("diag", "auto")

    sw = _sw(args)
    doc = sw_com.focus_doc(sw, doc_ref)
    title = sw_com.doc_title(doc) or ""
    doc_path = sw_com.doc_path(doc) or ""
    explicit = str(args.get("path") or "").strip()
    target_path = _expand(explicit) if explicit else (os.path.abspath(doc_path) if doc_path else "")
    receipt = {
        "ok": True,
        "path": target_path,
        "doc": title,
        "docPath": os.path.abspath(doc_path) if doc_path else "",
        "sha256": None,
        "size": None,
        "mtime": None,
        "reopened": False,
        "reopenRequested": reopen,
        "expected": {},
        "actual": {},
        "checks": [],
        "verdict": "pass",
        "rel_tol": rel_tol,
        "bbox_tol_mm": bbox_tol,
        "verifiedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if not target_path:
        checks = [_check_row("file_exists", False, True, False, "文档未保存，没有盘上文件")]
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_STALE", "目标文档没有落盘路径，先 save/export")
    if not os.path.isfile(target_path):
        receipt["actual"] = {"exists": False}
        receipt["checks"] = [_check_row("file_exists", False, True, False, "文件不存在")]
        _raise_verify(receipt, "DELIVERY_STALE", "文件不存在：%s" % target_path)
    try:
        facts = _disk_facts(target_path)
    except OSError as exc:
        receipt["checks"] = [_check_row("file_readable", False, True, False, str(exc))]
        _raise_verify(receipt, "DELIVERY_STALE", "读不了盘上文件：%s" % exc)
    receipt["path"] = facts["path"]
    receipt["sha256"] = facts["sha256"]
    receipt["size"] = facts["size"]
    receipt["mtime"] = facts["mtime"]
    receipt["actual"] = {"file": facts}

    lookup = _latest_file_receipt(facts["path"])
    if not lookup:
        receipt["checks"] = [_check_row("receipt_exists", False, True, False,
                                        "最近 run 里没有该路径的 save/export 回执")]
        _raise_verify(receipt, "DELIVERY_RECEIPT_MISSING",
                      "没有找到该路径的 save/export 回执；先保存/导出并保留 receipt")
    exp = lookup["receipt"]
    receipt["expected"] = {
        "receipt": {k: exp.get(k) for k in ("local_copy", "size", "mtime", "sha256",
                                            "sha256_skipped", "sha256_error") if k in exp},
        "receiptSeq": lookup["seq"],
        "receiptOp": lookup["op"],
        "receiptTime": lookup["t"],
    }
    checks = []
    exp_sha = exp.get("sha256")
    sha_ok = isinstance(exp_sha, str) and bool(exp_sha) \
        and exp_sha.strip().lower() == facts["sha256"].lower()
    checks.append(_check_row("sha256_match", sha_ok, exp_sha, facts["sha256"],
                             "" if exp_sha else "回执缺少 sha256，先 save/export hash=true"))
    size_ok = exp.get("size") == facts["size"]
    checks.append(_check_row("size_match", size_ok, exp.get("size"), facts["size"]))
    mtime_ok = exp.get("mtime") == facts["mtime"]
    checks.append(_check_row("mtime_match", mtime_ok, exp.get("mtime"), facts["mtime"]))
    receipt["checks"] = checks
    bad = [row for row in checks if not row["ok"]]
    if bad:
        detail = "；".join("%s(expected=%s actual=%s)%s" % (
            row["id"], row.get("expected"), row.get("actual"),
            (" " + row["detail"]) if row.get("detail") else "") for row in bad)
        _raise_verify(receipt, "DELIVERY_STALE", "盘上文件与回执不一致：%s" % detail)

    if not reopen:
        return _return_verify(receipt)

    if os.path.splitext(facts["path"])[1].lower() != ".sldprt":
        _raise_verify(receipt, "BAD_REQUEST", "reopen 一期只支持零件 .SLDPRT")
    if not doc_path or _norm_path(doc_path) != _norm_path(facts["path"]):
        _raise_verify(receipt, "BAD_REQUEST",
                      "reopen 只能核验当前打开的文档本身（显式 path 与 doc 路径不一致）")
    try:
        dirty = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty = True
    if dirty:
        checks.append(_check_row("saved_state", False, False, True,
                                 "文档有未保存改动；先 save 再 verify_delivery"))
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_STALE", "文档有未保存改动，拒绝关闭重开以免丢修改")

    prev_doc = sw_com.active_doc_or_none(sw)
    prev_path = ""
    try:
        prev_path = sw_com.doc_path(prev_doc) if prev_doc is not None else ""
    except Exception:  # noqa: BLE001
        prev_path = ""
    try:
        before = _take_snapshot(sw, doc_path, doc, diag_arg)
    except Exception as exc:  # noqa: BLE001
        checks.append(_check_row("snapshot_before", False, True, False, str(exc)))
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_REOPEN_FAILED", "关闭前快照失败：%s" % exc)
    receipt["expected"]["snapshot"] = before

    try:
        close_res = sw_com.close_document(sw, doc, discard=False)
    except Exception as exc:  # noqa: BLE001
        close_res = {"closed": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    if not close_res.get("closed"):
        checks.append(_check_row("close_before_reopen", False, True, False,
                                 str(close_res.get("error") or "close_document 未关闭")))
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_REOPEN_FAILED", "受控关闭目标文档失败")

    errs = warns = None
    reopened_doc = None
    try:
        reopened_doc, errs, warns = sw_com.open_document_by_path(
            sw, facts["path"], sw_com.SW_DOC_PART, 1)
    except Exception as exc:  # noqa: BLE001
        checks.append(_check_row("reopen", False, 0, None, str(exc)))
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_REOPEN_FAILED", "OpenDoc6 重开异常：%s" % exc)
    receipt["reopenErrors"] = errs
    receipt["reopenWarnings"] = warns
    reopen_ok = reopened_doc is not None and int(errs or 0) == 0
    checks.append(_check_row("reopen", reopen_ok, 0, errs,
                             "OpenDoc6 errors=%s warnings=%s" % (errs, warns)))
    if not reopen_ok:
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_REOPEN_FAILED",
                      "OpenDoc6 重开失败（errors=%s warnings=%s）" % (errs, warns))
    receipt["reopened"] = True
    sw_com._activate_doc(reopened_doc)

    try:
        after = _take_snapshot(sw, facts["path"], reopened_doc, diag_arg)
    except Exception as exc:  # noqa: BLE001
        checks.append(_check_row("snapshot_after", False, True, False, str(exc)))
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_REOPEN_FAILED", "重开后的 inspect 快照失败：%s" % exc)
    receipt["actual"]["snapshot"] = after
    checks.extend(_compare_snapshots(before, after, rel_tol, bbox_tol))
    if int(warns or 0) != 0:
        checks.append(_check_row("reopen_warnings", True, 0, warns,
                                 "OpenDoc6 返回非零警告码", status="warn"))
    receipt["checks"] = checks

    # 恢复打开状态：keep_open=true 保持重开后的文档；false 关闭它；若原先活动的是别的件则切回去。
    try:
        if keep_open:
            sw_com.focus_doc(sw, facts["path"])
            receipt["keptOpen"] = True
        else:
            closed_after = sw_com.close_document(sw, reopened_doc, discard=False)
            receipt["closedAfterVerify"] = bool(closed_after.get("closed"))
            receipt["keptOpen"] = False
        if prev_path and _norm_path(prev_path) != _norm_path(facts["path"]) \
                and os.path.isfile(prev_path):
            sw_com.focus_doc(sw, prev_path)
            receipt["activeRestored"] = True
    except Exception as exc:  # noqa: BLE001
        receipt["restoreWarning"] = "%s: %s" % (type(exc).__name__, exc)

    if any(row.get("status") == "warn" for row in checks):
        receipt["verdict"] = "warn"
    failed = [row for row in checks if not row["ok"]]
    if failed:
        detail = "；".join("%s(%s)" % (row["id"], row.get("detail") or
                                      "expected=%s actual=%s" % (row.get("expected"), row.get("actual")))
                           for row in failed)
        _raise_verify(receipt, "DELIVERY_GEOMETRY_MISMATCH", "重开核验未通过：%s" % detail)
    receipt["ok"] = True
    return _return_verify(receipt)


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