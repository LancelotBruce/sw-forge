# -*- coding: utf-8 -*-
"""
delivery —— 交付证据链：verify_delivery（S4 原生重开核验）与 delivery_audit（G5 审计）。

verify_delivery（写 op，需要 doc；会按需关闭并重开零件）：
  · 对比最近 save/export 回执与盘上 size/mtime/sha256；不符/缺失报 DELIVERY_STALE
  · reopen:true 时先记录保存前快照 → 关闭目标件 → OpenDoc6 重开 → 零件比对体积/bbox/
    实体数/特征数/特征错误/NeedsRebuild2/geometry_diag；工程图 `.SLDDRW` 比对重开前后
    尺寸文字/数值/位置/视图清单并跑 drawing_review，写 drawingVerify 回执
  · 回执写日志目录 verify-receipts.json（SW_FORGE_VERIFY_RECEIPTS 可覆盖）

delivery_audit（纯离线读录制流水账，不连接 SolidWorks；P10 增交付门控动作）：
  audit     审计最近/指定 run：几何/保存/导出/回读/看图 + fresh_verify（要求最后一次
            几何或导出之后有成功 verify_delivery，且盘上 sha256 仍与回执一致）。
            支持可选 doc（标题或路径）按目标文档隔离：共享 run 中其他文档/无归属
            的失败放 scope.excludedFailedOps，不计入本件；SW_BUSY 等环境占用单列
            environmentBusyOps，不混入几何失败（view 占用降级 EVIDENCE_VIEW_BLOCKED）
  affected  只返回失败/过期检查项（affectedChecks）与建议刷新调用
  retire    把指定 run 标记为「已退役/不纳入交付」（必须给 reason；不删除原文件）
  unretire  撤销退役标记（可恢复）
  status    交付门控状态：presented（当前修订已交付）/ deferred（当前修订暂缓）/
            ready（门禁 pass/warn 且无 blocker）/ blocked；同时回审计摘要与回执新鲜度
  present   交付门控：仅当审计 verdict=pass/warn 且无 blockers 时放行；把盘上文件
            sha256/size、审计 run/verdict/warnings 写入门控回执并清除同修订 defer
  defer     声明当前修订暂不交付（reason 必填）；只对该修订生效，文件哈希变化即失效；
            不标记已交付/已验证

门控状态写在日志目录的 delivery-gate.json（SW_FORGE_DELIVERY_GATE 可覆盖），
retired-runs.json / verify-receipts.json 同为 sidecar，不修改/不删除 run-*.jsonl。
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import sys
import time

import artifact_ledger
import drawing_delivery
import paths
import recorder
import sketch_gate
import sw_com
import verification_summary as _vsum
from sw_forge_runtime import _sw

OPS = {}

_GEOM_EXACT = {
    "build", "sketch", "sketch_face", "plane", "axis", "dimension", "delete",
    "hole_wizard", "revolve", "extrude", "cut", "loft", "sweep",
    "param_set", "param_equation", "param_config",
    "mesh_import", "mesh_to_solid", "mesh_transform", "mesh_boolean",
}
_GEOM_PREFIXES = ("feat_", "surf_", "sm_", "dwg_")
_DRAWING_EDIT_EXACT = {
    "drawing_title", "drawing_annotate", "drawing_section", "drawing_dimension",
    "drawing_tolerance", "drawing_roughness", "drawing_datum", "drawing_gtol",
    "dwg_bom", "dwg_sheet", "dwg_detail_view", "dwg_balloon",
}
_EXPORT_EXACT = {"export", "drawing_export"}
_EXPORT_PREFIXES = ("dwg_export", "mesh_export", "sm_export")
_VIEW_OPS = {"view", "capture"}
_SELF_OPS = {"delivery_audit", "journal", "journal_mark"}
# 共享 SolidWorks 被占用/命令在跑：属于环境阻塞，不是本件几何失败。
_ENV_BUSY_CODES = {"SW_BUSY", "SW_COM_BUSY", "COM_BUSY", "BUSY"}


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


def _is_drawing_path(path):
    return os.path.splitext(str(path or ""))[1].lower() == ".slddrw"


def _row_path_hint(row):
    """从流水账行里尽量取路径线索（回执 path / args.doc / 文档快照 path）。"""
    row = row if isinstance(row, dict) else {}
    res = row.get("res") if isinstance(row.get("res"), dict) else {}
    receipt = res.get("receipt") if isinstance(res.get("receipt"), dict) else {}
    args = row.get("args") if isinstance(row.get("args"), dict) else {}
    doc_snap = row.get("doc") if isinstance(row.get("doc"), dict) else {}
    for cand in (res.get("path"), receipt.get("local_copy"), receipt.get("path"),
                 args.get("path"), args.get("doc"), doc_snap.get("path")):
        if isinstance(cand, str) and cand.strip():
            return cand.strip()
    return ""


def _drawing_verify_receipt_ok(receipt):
    """工程图回执是否包含“关闭重开 + 尺寸文字复核 + drawing_review”证据。"""
    if not isinstance(receipt, dict):
        return False, "缺少 verify_delivery 回执"
    reuse = receipt.get("reopenReuse") if isinstance(receipt.get("reopenReuse"), dict) else {}
    reopened = bool(receipt.get("reopened")) or (
        bool(receipt.get("reopenSkipped")) and bool(reuse.get("reopened")))
    if not reopened:
        return False, "工程图核验未执行关闭重开（需 verify_delivery reopen=true）"
    dv = receipt.get("drawingVerify")
    if not isinstance(dv, dict) or not dv.get("performed"):
        return False, "工程图重开回执缺少 drawingVerify 尺寸快照复核"
    if not dv.get("reviewPerformed"):
        return False, "工程图重开回执缺少 drawing_review 图面自检"
    if dv.get("status") not in ("pass", "warn"):
        return False, "工程图重开核验未通过（drawingVerify=%s）" % dv.get("status")
    return True, "工程图已关闭重开并复核尺寸文字（drawingVerify=%s）" % dv.get("status")


def _drawing_verify_options(args):
    """解析 verify_delivery 工程图分支的容差与 drawing_review 透传参数。"""
    def _num(keys, default, minimum=None, maximum=None, label=""):
        raw = None
        for key in keys:
            if key in args and args.get(key) is not None:
                raw = args.get(key)
                break
        if raw is None:
            return float(default)
        try:
            val = float(raw)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：%s 必须是数字" % label)
        if minimum is not None and val < minimum:
            raise sw_com.SwError("BAD_REQUEST：%s 不能小于 %s" % (label, minimum))
        if maximum is not None and val > maximum:
            raise sw_com.SwError("BAD_REQUEST：%s 不能大于 %s" % (label, maximum))
        return val

    def _bool(keys, default):
        for key in keys:
            if key in args and args.get(key) is not None:
                return bool(args.get(key))
        return bool(default)

    expected_views = args.get("drawingExpectViews", args.get("drawing_expect_views"))
    if isinstance(expected_views, str):
        expected_views = [x.strip() for x in expected_views.split(",") if x.strip()]
    if expected_views is not None and not isinstance(expected_views, (list, tuple)):
        raise sw_com.SwError("BAD_REQUEST：drawingExpectViews 必须是数组或逗号字符串")
    expected_view_count = args.get("drawingExpectViewCount", args.get("drawing_expect_view_count"))
    if expected_view_count is None and isinstance(expected_views, (list, tuple)):
        expected_view_count = len(expected_views)
    if expected_view_count is not None:
        try:
            expected_view_count = int(expected_view_count)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：drawingExpectViewCount 必须是整数")
    expect_title = args.get("drawingExpectTitle", args.get("drawing_expect_title"))
    if expect_title is not None and not isinstance(expect_title, dict):
        raise sw_com.SwError("BAD_REQUEST：drawingExpectTitle 必须是对象")
    limit = args.get("drawingReviewLimit", args.get("drawing_review_limit", 20))
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：drawingReviewLimit 必须是整数")
    review_kwargs = {
        "margin_mm": _num(("drawingMarginMm", "drawing_margin_mm",
                           "drawingReviewMarginMm", "drawing_review_margin_mm"),
                          4.0, minimum=0, label="drawingMarginMm"),
        "include_model_dims": _bool(("drawingReviewIncludeModelDims",
                                     "drawing_review_include_model_dims"), False),
        "budget_ms": _num(("drawingReviewBudgetMs", "drawing_review_budget_ms"),
                          60000, minimum=1000, label="drawingReviewBudgetMs"),
        "scale_tol": _num(("drawingScaleTol", "drawing_scale_tol",
                           "drawingReviewScaleTol", "drawing_review_scale_tol"),
                          0.0001, minimum=0, label="drawingScaleTol"),
        "limit": limit,
    }
    if expected_views is not None:
        review_kwargs["expected_views"] = list(expected_views)
    if expected_view_count is not None:
        review_kwargs["expected_view_count"] = expected_view_count
    if expect_title is not None:
        review_kwargs["expect_title"] = expect_title
    return {
        "valueTolMm": _num(("drawingValueTolMm", "drawing_value_tol_mm"), 0.001,
                           minimum=0, label="drawingValueTolMm"),
        "posTolMm": _num(("drawingPosTolMm", "drawing_pos_tol_mm"), 0.01,
                         minimum=0, label="drawingPosTolMm"),
        "reviewEnabled": _bool(("drawingReview", "drawing_review"), True),
        "reviewLimit": limit,
        "reviewKwargs": review_kwargs,
    }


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


def _verify_ms_since(t0):
    return round((time.perf_counter() - t0) * 1000.0, 1)


def _finalize_verify_timing(receipt):
    """给 verify 回执补 totalMs；去掉内部计时起点，避免写进回执文件。"""
    started = receipt.pop("_startedAtPerf", None)
    timing = receipt.get("timing") if isinstance(receipt.get("timing"), dict) else None
    if timing is not None and started is not None:
        timing["totalMs"] = _verify_ms_since(started)
    return timing


def _previous_verify_receipt(path):
    """读同路径上次 verify_delivery 回执（只用于 opt-in reuse_reopen_if_unchanged）。"""
    try:
        data = _load_json(_verify_receipts_file(), {})
        records = data.get("records") if isinstance(data, dict) else {}
        if not isinstance(records, dict):
            return None
        rec = records.get(_norm_path(path))
        return dict(rec) if isinstance(rec, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _reopen_reuse_decision(prev, facts):
    """判断能否复用上次 reopen 回执；返回 (bool, reason)。"""
    if not isinstance(prev, dict):
        return False, "no_previous_verify"
    if not prev.get("reopened"):
        return False, "previous_not_reopened"
    if not prev.get("ok") or prev.get("verdict") not in ("pass", "warn"):
        return False, "previous_verify_not_ok"
    if prev.get("sha256") != facts.get("sha256"):
        return False, "sha256_changed"
    if prev.get("size") != facts.get("size") or prev.get("mtime") != facts.get("mtime"):
        return False, "stat_changed"
    prev_path = str(prev.get("path") or "")
    if prev_path and _norm_path(prev_path) != _norm_path(facts.get("path") or ""):
        return False, "path_changed"
    if _is_drawing_path(facts.get("path")) or _is_drawing_path(prev_path):
        dv = prev.get("drawingVerify")
        if not isinstance(dv, dict) or not dv.get("performed"):
            return False, "previous_drawing_verify_missing"
        if not dv.get("reviewPerformed") or dv.get("status") not in ("pass", "warn"):
            return False, "previous_drawing_verify_not_ok"
    return True, "hash_unchanged"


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


_RECEIPT_LOOKBACK_RUNS = 10


def _receipt_from_records(records, want):
    for row in reversed(_normalize_records(records or [])):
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


def _latest_file_receipt(path):
    """在最近若干 run 里找指定路径最近一次成功的 save/export 回执。

    当前 run 没命中时继续往前查最近 _RECEIPT_LOOKBACK_RUNS 个 run（按修改时间
    倒序），这样桥热重载/异常终止后再次 verify 已保存文件不必重新 save。
    """
    want = _norm_path(path)
    limit = max(1, int(_RECEIPT_LOOKBACK_RUNS))
    try:
        recent = recorder.runs(limit=limit) or []
    except Exception:  # noqa: BLE001
        recent = []
    if recent:
        seen = set()
        for item in recent[:limit]:
            run = str((item or {}).get("run") or "")
            if run in seen:
                continue
            seen.add(run)
            try:
                bundle = recorder.read(run=run)
            except Exception:  # noqa: BLE001
                continue
            found = _receipt_from_records(bundle.get("records") or [], want)
            if found:
                found["run"] = str(bundle.get("run") or run)
                return found
        return None
    try:
        bundle = recorder.read()
    except Exception:  # noqa: BLE001
        return None
    found = _receipt_from_records(bundle.get("records") or [], want)
    if found:
        found["run"] = str(bundle.get("run") or "")
    return found


def _summarize_diag(diag):
    if not isinstance(diag, dict):
        return None
    out = {}
    for key in ("ok", "skipped", "partial", "complete", "mode", "topologyOnly",
                "body_count", "face_count", "scanned_face_count", "edge_count",
                "vertex_count", "axisymmetric_likely", "bent_likely", "reason"):
        if key in diag:
            out[key] = diag.get(key)
    return out


def _bodies(doc_obj, body_type):
    """零件实体/曲面体列表；读不到返回 None。"""
    for call in (
        lambda: doc_obj.GetBodies2(body_type, False),
        lambda: doc_obj.Extension.GetBodies2(body_type, False),
        lambda: doc_obj.GetBodies2(body_type, True),
    ):
        try:
            got = call()
            return [] if got is None else list(got)
        except Exception:  # noqa: BLE001
            continue
    return None


def _body_count(doc_obj, body_type):
    """零件实体/曲面体数量。body_type: 0=实体体，1=曲面体。读不到返回 -1。"""
    bodies = _bodies(doc_obj, body_type)
    return -1 if bodies is None else len(bodies)


def _bodies_bbox_mm(bodies):
    """曲面体/实体体 GetBodyBox（米）并集包围盒（mm）；读不全返回 None。"""
    if not bodies:
        return None
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for body in bodies:
        try:
            raw = sw_com._value(body, "GetBodyBox")
            vals = [float(v) for v in raw] if raw is not None else []
        except Exception:  # noqa: BLE001
            return None
        if len(vals) < 6:
            return None
        for i in range(3):
            lo[i] = min(lo[i], vals[i] * 1000.0)
            hi[i] = max(hi[i], vals[i + 3] * 1000.0)
    if not any(hi[i] > lo[i] for i in range(3)):
        return None
    return {"min_mm": lo, "max_mm": hi,
            "size_mm": [hi[i] - lo[i] for i in range(3)]}


def _surface_only(snap):
    """纯曲面件：没有实体体，但有曲面体。"""
    if not isinstance(snap, dict):
        return False
    solid = snap.get("solidCount")
    surface = snap.get("surfaceBodyCount")
    return (isinstance(solid, int) and solid == 0
            and isinstance(surface, int) and surface > 0)


def _take_snapshot(sw, doc_ref, doc_obj, diag="auto"):
    import ops_document
    # 快照只比对体积/bbox/实体数/特征计数/拓扑摘要；草图边界、异型孔巡检
    # 与树整洁明细不是快照字段，关掉可省掉每轮 verify 两次重复全量扫描。
    data = ops_document.inspect({
        "doc": doc_ref, "features": True, "diag": diag,
        "sketches": False, "holes": False,
    })
    if not isinstance(data, dict):
        raise sw_com.SwError("SNAPSHOT_FAILED：inspect 没返回数据")
    features = data.get("features") if isinstance(data.get("features"), list) else []
    fe = sw_com.feature_errors(doc_obj)
    surface_count = _body_count(doc_obj, 1)
    body_bbox = None
    if data.get("solidCount") == 0 and surface_count > 0:
        # 纯曲面件 GetPartBox 偶发与重开后不一致；补一份曲面体包围盒并集做旁证
        surface_bodies = _bodies(doc_obj, 1)
        if surface_bodies:
            body_bbox = _bodies_bbox_mm(surface_bodies)
    snap = {
        "volume_mm3": data.get("volume_mm3"),
        "bbox": data.get("bbox"),
        "bodyBBox": body_bbox,
        "solidCount": data.get("solidCount"),
        # 纯曲面件没有实体体积，solidCount=0 时靠曲面体数证明“不是空壳、重开后曲面还在”
        "surfaceBodyCount": surface_count,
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
    surface_only = _surface_only(before) and _surface_only(after)
    if surface_only:
        checks.append(_check_row("volume_positive", True, "不适用（纯曲面件）",
                                 after.get("volume_mm3"),
                                 "纯曲面件没有实体，跳过实体体积 >0 判据"))
        checks.append(_check_row("volume_match", True, before.get("volume_mm3"),
                                 after.get("volume_mm3"),
                                 "纯曲面件没有实体，跳过体积对比（改看曲面体数量）"))
    else:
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
        bbox_ok = diff <= bbox_tol
        bbox_detail = "最大差 %.6f mm（bbox_tol_mm=%g）" % (diff, bbox_tol)
        if not bbox_ok and surface_only:
            # GetPartBox 在纯曲面件上重开前后可能口径漂移；若曲面体并集包围盒一致，按一致通过
            bb_b, bb_a = _bbox_tuple(before.get("bodyBBox")), _bbox_tuple(after.get("bodyBBox"))
            if bb_b is not None and bb_a is not None:
                body_diff = max(abs(x - y) for x, y in zip(bb_b, bb_a))
                if body_diff <= bbox_tol:
                    bbox_ok = True
                    bbox_detail = (
                        "GetPartBox 最大差 %.6f mm（重开口径漂移）；"
                        "纯曲面件按曲面体包围盒并集核对一致，最大差 %.6f mm（bbox_tol_mm=%g）"
                        % (diff, body_diff, bbox_tol))
                else:
                    bbox_detail += "；曲面体包围盒并集最大差 %.6f mm" % body_diff
        checks.append(_check_row("bbox_match", bbox_ok, None, None, bbox_detail))

    keys = ["solidCount", "surfaceBodyCount", "modelingFeatureCount", "featureCount"]
    for key in keys:
        if key == "surfaceBodyCount" and key not in before and key not in after:
            continue
        bv, av = before.get(key), after.get(key)
        ok = bv is not None and av is not None and bv == av
        checks.append(_check_row(key + "_match", ok, bv, av))
    after_solid = after.get("solidCount")
    after_surface = after.get("surfaceBodyCount")
    if _surface_only(after):
        checks.append(_check_row("solid_count_positive", True, "不适用（纯曲面件）",
                                 after_solid, "纯曲面件没有实体，改查曲面体数量"))
        checks.append(_check_row("surface_count_positive",
                                 isinstance(after_surface, int) and after_surface > 0,
                                 ">0", after_surface))
    else:
        checks.append(_check_row("solid_count_positive",
                                 isinstance(after_solid, int) and after_solid > 0,
                                 ">0", after_solid))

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
    elif (bdiag.get("skipped") or adiag.get("skipped")
          or bdiag.get("partial") or adiag.get("partial")):
        # skipped / fast 模式时间预算截断（partial）：不据此判失败，但已有的
        # 实际 face_count / body_count 仍做一致性比对，几何若变了仍能抓到。
        same = True
        mismatch = []
        for key, label in (("face_count", "面数"), ("body_count", "实体数")):
            bv, av = bdiag.get(key), adiag.get(key)
            if bv is not None and av is not None and bv != av:
                same = False
                mismatch.append("%s %s→%s" % (label, bv, av))
        if same:
            detail = ("拓扑自检 partial（时间预算截断：before %s/%s 面，after %s/%s 面），"
                      "仅比对已知面数/实体数，不据此判失败"
                      % (bdiag.get("scanned_face_count"), bdiag.get("face_count"),
                         adiag.get("scanned_face_count"), adiag.get("face_count"))) \
                if (bdiag.get("partial") or adiag.get("partial")) \
                else "拓扑自检 skipped（不据此判失败）"
        else:
            detail = "拓扑自检 partial/skipped 下已知计数不一致：" + "，".join(mismatch)
        checks.append(_check_row("geometry_diag_match", same, bdiag, adiag, detail))
    else:
        same = (bool(bdiag.get("ok")) == bool(adiag.get("ok"))
                and bdiag.get("face_count") == adiag.get("face_count")
                and bdiag.get("body_count") == adiag.get("body_count"))
        counts_mode = (bdiag.get("mode") == "counts" or adiag.get("mode") == "counts")
        detail = ""
        if counts_mode:
            detail = ("拓扑计数模式：面数 %s→%s，实体数 %s→%s（未逐面校验面型/面积）"
                      % (bdiag.get("face_count"), adiag.get("face_count"),
                         bdiag.get("body_count"), adiag.get("body_count")))
        checks.append(_check_row("geometry_diag_match", same, bdiag, adiag, detail))
    return checks


def _check_diag_color(doc, receipt, checks, phase, allow_color_override):
    """verify_delivery 的诊断着色门禁（建模规范条 13）：带诊断状态/材质覆盖默认拒绝交付。

    既看 sidecar 诊断态，也全量扫描面/体材质覆盖；reopen 前后各查一次，确保内存和
    盘上重开的文件都干净。模型本身需要正式配色时用 allow_color_override=true 放行。
    """
    import ops_diag

    def _emit_diag_row(row, receipt_checks, receipt_obj):
        # memory / after_reopen 两阶段只保留一条 diag_color_clean 行，避免同一外观告警重复
        receipt_checks[:] = [c for c in receipt_checks
                             if c.get("id") != "diag_color_clean"]
        receipt_checks.append(row)
        receipt_obj["checks"] = receipt_checks

    def _diag_row(ok, expected, actual, detail, status="ok"):
        row = _check_row("diag_color_clean", ok, expected, actual,
                         detail, status=status) if status != "ok" else _check_row(
            "diag_color_clean", ok, expected, actual, detail)
        # 记录累计阶段，便于一眼看出这条是 memory+after_reopen 合并后的结果
        try:
            row["phases"] = list(gate.get("phases") or [phase])
        except Exception:  # noqa: BLE001
            pass
        return row

    try:
        st = ops_diag.color_state(doc)
    except Exception as exc:  # noqa: BLE001
        _emit_diag_row(_diag_row(False, True, False,
                                 "诊断着色状态扫描失败：%s" % exc),
                       checks, receipt)
        _raise_verify(receipt, "DIAG_COLOR_SCAN_FAILED",
                      "扫描诊断着色/材质覆盖失败：%s" % exc)
    gate = receipt.setdefault("diagColorGate", {
        "checked": True,
        "allowColorOverride": bool(allow_color_override),
        "phases": [],
    })
    phases = gate.setdefault("phases", [])
    if phase not in phases:
        phases.append(phase)
    override_details = list(st.get("overrideDetails") or [])
    diag_n = int(st.get("diagnosticCount") or 0)
    formal_n = int(st.get("formalCount") or 0)
    gate.update({
        "clean": bool(st.get("clean")),
        "skipped": bool(st.get("skipped")),
        "tintActive": bool(st.get("tintActive")),
        "overrideCount": int(st.get("overrideCount") or 0),
        "faceOverrides": list(st.get("faceOverrides") or [])[:20],
        "bodyOverrides": list(st.get("bodyOverrides") or [])[:20],
        "faceOverrideDetails": list(st.get("faceOverrideDetails") or [])[:20],
        "bodyOverrideDetails": list(st.get("bodyOverrideDetails") or [])[:20],
        "overrideDetails": override_details[:40],
        "diagnosticCount": diag_n,
        "formalCount": formal_n,
        "faceScanSkipped": bool(st.get("faceScanSkipped")),
        "faceScanSkipReason": st.get("faceScanSkipReason"),
        "faces": st.get("faces"),
        "faceScanLimit": st.get("faceScanLimit"),
    })
    if st.get("skipped"):
        _emit_diag_row(_diag_row(True, "clean", "skipped",
                                 st.get("reason") or "工程图跳过材质门禁"),
                       checks, receipt)
        return
    if st.get("scanError"):
        _emit_diag_row(_diag_row(False, True, False,
                                 "面/体材质覆盖扫描失败：%s" % st.get("scanError")),
                       checks, receipt)
        _raise_verify(receipt, "DIAG_COLOR_SCAN_FAILED",
                      "扫描面/体材质覆盖失败：%s" % st.get("scanError"))
    n = int(st.get("overrideCount") or 0)
    detail_text = ops_diag._format_override_details(override_details, limit=6)
    if st.get("tintActive"):
        detail = "诊断着色状态仍为 active（%d 个面/体带材质覆盖，阶段=%s；%s）" % (
            n, phase, detail_text)
        _emit_diag_row(_diag_row(False, 0, n, detail), checks, receipt)
        _raise_verify(
            receipt, "DIAG_TINT_ACTIVE",
            "当前文档仍有诊断着色（%s）。先 diag_clear 清色 → save 保存干净件 → 重新 verify_delivery；"
            "带诊断色不能交付。" % detail)
    if n:
        if diag_n > 0:
            if allow_color_override:
                _emit_diag_row(_diag_row(
                    True, "formal", diag_n,
                    "检测到 %d 个诊断来源覆盖，已按 allow_color_override=true 显式确认为正式外观"
                    "（阶段=%s；%s）" % (diag_n, phase, detail_text),
                    status="warn"), checks, receipt)
                receipt["verdict"] = "warn"
            else:
                detail = ("发现 %d 个面/体带材质覆盖（阶段=%s）：诊断来源 %d 个、非诊断正式外观 %d 个；"
                          "明细：%s" % (n, phase, diag_n, formal_n, detail_text))
                _emit_diag_row(_diag_row(False, 0, diag_n, detail), checks, receipt)
                _raise_verify(
                    receipt, "DIAG_COLOR_RESIDUE",
                    "当前文档仍有诊断来源材质覆盖（%s）。先 diag_clear 清色 → save → 重新 verify_delivery；"
                    "非调色板正式外观（如 Hole Wizard 白色孔壁）会自动按 formal 告警放行，"
                    "只有确认调色板同色覆盖确属正式配色时才传 allow_color_override=true。" % detail)
        elif formal_n > 0 or n > 0:
            _emit_diag_row(_diag_row(
                True, "formal", n,
                "检测到 %d 个非诊断外观覆盖（正式外观，如 Hole Wizard 白色孔壁；阶段=%s；%s），"
                "不阻断交付，仅告警" % (formal_n or n, phase, detail_text),
                status="warn"), checks, receipt)
            receipt["verdict"] = "warn"
    if not n:
        if st.get("faceScanSkipped"):
            detail = ("大网格跳过逐面材质覆盖扫描（%s；总面数=%s，上限=%s）："
                      "仅确认无体级覆盖、无诊断着色登记（阶段=%s）"
                      % (st.get("faceScanSkipReason") or "面数超限", st.get("faces"),
                         st.get("faceScanLimit"), phase))
            _emit_diag_row(_diag_row(True, 0, 0, detail, status="warn"),
                           checks, receipt)
            receipt["verdict"] = "warn"
        else:
            _emit_diag_row(_diag_row(True, 0, 0,
                                     "无诊断着色/材质覆盖（阶段=%s）" % phase),
                           checks, receipt)
    receipt["checks"] = checks


_SUMMARY_ADAPTERS = {}


def _attach_summary(payload, checks, source):
    """T33：把自身 verdict 与 checks 行聚合成统一四态与 completion_allowed。

    只加字段，不改 ok/verdict：顶层判定经对应适配器作必需检查，逐条 checks 作可选检查
    （可选失败降级 warn，缺证据转人工确认），保证 warn/缺证据时 completion_allowed=False。
    """
    adapter = _SUMMARY_ADAPTERS.get(source)
    items = []
    if adapter is not None:
        items.append(adapter(payload, required=True))
    items.extend(_vsum.adapt_result_rows(checks, source, required=False))
    try:
        payload["summary"] = _vsum.summarize({
            "checks": items,
            "sources": [source],
        })
    except Exception as exc:  # noqa: BLE001
        payload["summary"] = {
            "schema_version": getattr(_vsum, "SCHEMA", "sw-forge.verification-summary.v1"),
            "status": "blocked",
            "completion_allowed": False,
            "manual_review_required": True,
            "blockers": [{
                "id": source, "source": source, "status": "blocked",
                "code": "SUMMARY_FAILED",
                "message": "聚合验证结论失败：%s: %s" % (type(exc).__name__, exc),
            }],
            "warnings": [], "checks": [], "sources": [source],
            "rule": getattr(_vsum, "RULE", "blocked>fail>warn>pass"),
            "counts": {},
        }
    return payload["summary"]


_SUMMARY_ADAPTERS.update({
    "verify_delivery": _vsum.adapt_verify_delivery,
    "delivery_audit": _vsum.adapt_delivery_audit,
})


def _maybe_summary(receipt):
    """verify 回执在落盘/抛错前把 summary 补上（受 args.summary 控制）。"""
    source = receipt.pop("_summarySource", None)
    if source:
        _attach_summary(receipt, receipt.get("checks"), source)
    return receipt


def _raise_verify(receipt, code, message):
    _maybe_summary(receipt)
    receipt["ok"] = False
    receipt["verdict"] = "fail"
    receipt["code"] = code
    timing = _finalize_verify_timing(receipt)
    _t = time.perf_counter()
    try:
        receipt["receiptFile"] = _store_verify_receipt(receipt)
    except Exception as exc:  # noqa: BLE001
        receipt["receiptFileError"] = "%s: %s" % (type(exc).__name__, exc)
    if timing is not None:
        timing["persistMs"] = _verify_ms_since(_t)
    exc = sw_com.SwError("%s：%s" % (code, message))
    exc.data = receipt
    raise exc


def _return_verify(receipt):
    _maybe_summary(receipt)
    timing = _finalize_verify_timing(receipt)
    _t = time.perf_counter()
    try:
        receipt["receiptFile"] = _store_verify_receipt(receipt)
    except Exception as exc:  # noqa: BLE001
        receipt["receiptFileError"] = "%s: %s" % (type(exc).__name__, exc)
    if timing is not None:
        timing["persistMs"] = _verify_ms_since(_t)
    return receipt


def _is_geom(op_name):
    name = str(op_name or "")
    return (name in _GEOM_EXACT or name.startswith(_GEOM_PREFIXES)
            or name in _DRAWING_EDIT_EXACT)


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


def _doc_key_from_ref(ref):
    """把文档入参（全路径/裸文件名/标题）归一成同一把键，供跨记录归因。

    失败记录通常没有操作后的 doc 快照，args.doc 也常是裸文件名；
    成功记录则是完整路径。统一按文件名小写做键，二者才能互相对上。
    """
    text = str(ref or "").strip()
    if not text:
        return ""
    try:
        if os.path.isabs(text) or os.path.sep in text or "/" in text:
            return "name:" + os.path.basename(os.path.normpath(_expand(text))).lower()
    except Exception:  # noqa: BLE001
        pass
    name = text.replace("\\", "/").rstrip("/").split("/")[-1].strip()
    return ("name:" + name.lower()) if name else ""


def _row_doc_key(row):
    """一条 op 记录归属的文档键。

    优先级：录制时写入的 targetDocKey（派发前目标）→ args.doc → targetDoc 兜底
    → 成功后的 doc 快照（path 优先，title 兜底）。
    不能只依赖 doc 快照：共享桥上另一个会话切换活动文档后，操作后的快照可能张冠李戴。
    """
    row = row if isinstance(row, dict) else {}
    explicit = str(row.get("targetDocKey") or "").strip()
    if explicit:
        return explicit
    args = row.get("args") if isinstance(row.get("args"), dict) else {}
    ref = str(args.get("doc") or "").strip()
    if ref:
        key = _doc_key_from_ref(ref)
        if key:
            return key
    target = row.get("targetDoc") if isinstance(row.get("targetDoc"), dict) else {}
    if target:
        key = _doc_key_from_ref(target.get("path") or target.get("ref") or "")
        if key:
            return key
        title = str(target.get("title") or "").strip()
        if title:
            return "title:" + title.lower()
    doc = row.get("doc") if isinstance(row.get("doc"), dict) else {}
    path = str(doc.get("path") or "").strip()
    if path:
        key = _doc_key_from_ref(path)
        if key:
            return key
    title = str(doc.get("title") or "").strip()
    if title:
        return "title:" + title.lower()
    res = row.get("res") if isinstance(row.get("res"), dict) else {}
    for field in ("docPath", "doc"):
        key = _doc_key_from_ref(res.get(field) or "")
        if key:
            return key
    return ""


def _diag_row_key(row):
    """取一条录制记录对应的文档键（兼容旧调用名）。"""
    return _row_doc_key(row)


def _is_env_busy_row(row):
    return str((row or {}).get("code") or "").strip().upper() in _ENV_BUSY_CODES


def _resolve_audit_scope_key(ops, explicit_doc):
    """确定本次审计的目标文档键与来源；不能唯一确定时退回旧的整 run 口径。"""
    if str(explicit_doc or "").strip():
        return _doc_key_from_ref(explicit_doc), "explicit"
    for row in reversed(ops):
        if row.get("op") != "verify_delivery" or not row.get("ok"):
            continue
        res = row.get("res") if isinstance(row.get("res"), dict) else {}
        key = _row_doc_key(row) or _doc_key_from_ref(res.get("path") or "")
        if key:
            return key, "lastVerify"
    for row in reversed(ops):
        if row.get("op") != "save" or not row.get("ok"):
            continue
        key = _row_doc_key(row)
        if key:
            return key, "lastSave"
    keys = {key for key in (_row_doc_key(row) for row in ops) if key}
    if len(keys) == 1:
        return next(iter(keys)), "singleDoc"
    return "", ""


def _later_same_op_success(failed, ops):
    """同一文档上，失败 op 之后是否已有同名 op 成功重试（返回那条成功记录）。"""
    fseq = _seq_of(failed)
    fop = str(failed.get("op") or "")
    fkey = _row_doc_key(failed)
    if not fkey:
        return None
    for row in ops:
        if _seq_of(row) <= fseq or not row.get("ok"):
            continue
        if str(row.get("op") or "") != fop:
            continue
        if _row_doc_key(row) != fkey:
            continue
        return row
    return None


def _later_fresh_verify_success(failed, last_verify_ok, verify_anchor):
    """失败 op 之后是否已有晚于几何/导出锚点的成功 verify_delivery（最终态已验证）。"""
    if not last_verify_ok:
        return None
    vseq = _seq_of(last_verify_ok)
    if vseq <= _seq_of(failed) or vseq <= verify_anchor:
        return None
    fkey = _row_doc_key(failed)
    if not fkey or _row_doc_key(last_verify_ok) != fkey:
        return None
    return last_verify_ok


def _resolve_failed_ops(failed_ops, ops, last_verify_ok, verify_anchor):
    """区分「瞬态/已消解的失败」与「未消解的失败」。

    仅凭“曾经失败”永久阻断交付会把已重试成功的 verify_delivery/view 等误判成
    FAILED_OP_AFTER_GEOMETRY。消解条件（满足其一）：
      1) 同一文档上之后有同名 op 成功重试；
      2) 失败之后有成功且晚于几何/导出锚点的 verify_delivery（最终交付态已核验）。
    未消解的失败仍按原规则阻断/告警。
    """
    resolved = {}
    for row in failed_ops:
        by = _later_same_op_success(row, ops)
        if by is None:
            by = _later_fresh_verify_success(row, last_verify_ok, verify_anchor)
        if by is not None:
            resolved[id(row)] = by
    return resolved


def _doc_label_from_key(key):
    text = str(key or "")
    if text.startswith("path:"):
        return os.path.basename(text[5:])
    if text.startswith("title:"):
        return text[6:]
    if text.startswith("name:"):
        return text[5:]
    return text


def _diag_audit_state(ops):
    """离线审计本 run 的诊断着色流水：最后是 tint 未 clear 则阻断，带色看图只作记录。"""
    states = {}
    diagnostic_views = []
    any_diag = False
    for row in ops:
        op = str(row.get("op") or "")
        ok = bool(row.get("ok"))
        res = row.get("res") if isinstance(row.get("res"), dict) else {}
        key = _diag_row_key(row)
        pending_keys = {k for k, v in states.items() if v.get("pending")}
        if op == "diag_tint" and ok:
            any_diag = True
            st = states.setdefault(key, {})
            st.update({"pending": True, "lastTint": row})
        elif op == "diag_clear" and ok:
            any_diag = True
            st = states.setdefault(key, {})
            # 兼容旧记录：ok 的 diag_clear 且没返回 clean=false 即视为已清
            if res.get("clean") is not False:
                st.update({"pending": False, "lastClear": row})
        elif op in _VIEW_OPS and ok:
            is_diag = (res.get("diagnosticColor") is True or
                       res.get("colorGate") == "bypass_diagnostic")
            if not is_diag and not res.get("colorGate") and pending_keys:
                # 旧版本看板/截图没有门禁字段：若当时诊断态还挂着，就算带色图
                is_diag = (key in pending_keys) if key else bool(pending_keys)
            if is_diag:
                any_diag = True
                diagnostic_views.append(row)
    pending = [(k, v) for k, v in states.items() if v.get("pending")]
    return {
        "any": any_diag,
        "pending": pending,
        "states": states,
        "diagnosticViews": diagnostic_views,
    }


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
                     "lastInspect": None, "lastView": None, "lastDiagnosticView": None,
                     "lastClose": None, "lastVerify": None},
        "counts": {"records": 0, "ops": 0, "failedOps": 0, "steps": 0, "marks": 0},
        "retiredFile": _retired_file(),
        "note": reason or "还没有录制流水账；先用桥跑一次 op 或设 SW_FORGE_LOG=1。",
    }
    return info


def _pick_audit_run_by_doc(doc, limit=10):
    """共享桥上不指定 run 时，优先挑最近一个真正包含目标文档操作的 run。

    默认取最新 run 会被并行会话新建的空 run/别家 run 干扰：审计只看最新 run
    会报 AUDIT_SCOPE_NOT_FOUND 或误读。显式传 run 时仍完全按 run 走。
    """
    text = str(doc or "").strip()
    if not text:
        return ""
    name_key = _doc_key_from_ref(text)
    title_key = "title:" + text.lower()
    try:
        items = recorder.runs(max(1, int(limit or 10))) or []
    except Exception:  # noqa: BLE001
        return ""
    for item in items:
        rid = str(item.get("run") or "").strip() if isinstance(item, dict) else ""
        if not rid:
            continue
        try:
            bundle = recorder.read(run=rid)
        except Exception:  # noqa: BLE001
            continue
        for row in bundle.get("records") or []:
            if not isinstance(row, dict) or row.get("kind") != "op":
                continue
            if str(row.get("op") or "") in _SELF_OPS:
                continue
            key = _row_doc_key(row)
            if key and (key == name_key or key == title_key):
                return rid
    return ""


def _export_required(args):
    """T32/T11：调用方可声明 exportRequired:false（非导出任务），导出证据标 N/A。"""
    if not isinstance(args, dict):
        return True
    if "exportRequired" not in args and "export_required" not in args:
        return True
    raw = args.get("exportRequired", args.get("export_required"))
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return bool(raw)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("true", "1", "yes", "y", "on", "是", "需要"):
            return True
        if text in ("false", "0", "no", "n", "off", "否", "不需要"):
            return False
    _bad("exportRequired/export_required 只支持布尔值（true/false、1/0、yes/no）")


def _audit(run="", doc="", export_required=True):
    try:
        recent = recorder.runs(1)
    except Exception:  # noqa: BLE001
        recent = []
    if not recent:
        return _empty_result("audit", run=run)
    run_token = str(run or "").strip()
    if not run_token and str(doc or "").strip():
        run_token = _pick_audit_run_by_doc(doc)
    try:
        bundle = recorder.read(run=run_token) if run_token else recorder.read()
    except recorder.IOException as exc:
        _bad(str(exc))
    resolved = bundle.get("run") or ""
    raw_records = bundle.get("records") or []
    records = _normalize_records(raw_records)

    session = next((r for r in records if r.get("kind") == "session"), None)
    all_ops = [r for r in records
               if r.get("kind") == "op" and str(r.get("op") or "") not in _SELF_OPS]
    steps = [r for r in records if r.get("kind") == "step"]
    marks = [r for r in records if r.get("kind") == "mark"]

    scope_ref = str(doc or "").strip()
    scope_key, scope_source = _resolve_audit_scope_key(all_ops, scope_ref)
    if scope_key:
        ops = []
        excluded_ops = []
        for row in all_ops:
            if _row_doc_key(row) == scope_key:
                ops.append(row)
            else:
                excluded_ops.append(row)
    else:
        ops = list(all_ops)
        excluded_ops = []
    unattributed_ops = [row for row in excluded_ops if not _row_doc_key(row)]
    excluded_failed_ops = [row for row in excluded_ops if not row.get("ok")]
    scope_info = {
        "doc": scope_ref or _doc_label_from_key(scope_key),
        "docKey": scope_key,
        "source": scope_source,
        "mode": "doc" if scope_key else "run",
        "matchedOps": len(ops),
        "excludedOps": len(excluded_ops),
        "unattributedOps": len(unattributed_ops),
        "unattributedFailedOps": len([row for row in unattributed_ops if not row.get("ok")]),
        "excludedFailedOps": [
            {"seq": _seq_of(row), "op": row.get("op"), "code": row.get("code") or "",
             "docKey": _row_doc_key(row)}
            for row in excluded_failed_ops[:20]
        ],
    }
    diag_info = _diag_audit_state(ops)
    diag_view_seqs = {_seq_of(r) for r in diag_info["diagnosticViews"]}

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
    last_view = None
    last_diag_view = None
    for row in reversed(ops):
        if str(row.get("op") or "") not in _VIEW_OPS or not row.get("ok"):
            continue
        if _seq_of(row) in diag_view_seqs:
            if last_diag_view is None:
                last_diag_view = row
        elif last_view is None:
            last_view = row
        if last_view is not None and last_diag_view is not None:
            break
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
    export_seq = _seq_of(last_export) if last_export else 0
    verify_anchor = max(geom_seq, export_seq)
    drawing_scope = _is_drawing_path(scope_ref) or any(
        _is_drawing_path(_row_path_hint(r)) for r in ops)
    if drawing_scope and verify_anchor <= 0:
        # 工程图即使本 run 只有 open/save/verify，也必须走 fresh_verify；
        # 用最近 save 或最小锚点 1 保证 fresh_verify 检查不被跳过。
        verify_anchor = _seq_of(last_save) if last_save else 1
    failed_ops = [r for r in ops if not r.get("ok")]
    env_failed_ops = [r for r in failed_ops if _is_env_busy_row(r)]
    hard_failed_ops = [r for r in failed_ops if not _is_env_busy_row(r)]
    resolved_failed = _resolve_failed_ops(hard_failed_ops, ops, last_verify_ok, verify_anchor)
    unresolved_failed = [r for r in hard_failed_ops if id(r) not in resolved_failed]

    checks = []
    blockers = []
    warnings = []
    view_blocked = False
    view_blocked_rows = []
    if scope_key and scope_ref and not ops:
        blockers.append({
            "code": "AUDIT_SCOPE_NOT_FOUND",
            "message": "指定审计文档 %s 在本次 run 流水里没有匹配记录；请核对 doc 或 run。" % scope_ref,
            "doc": scope_ref,
            "docKey": scope_key,
        })
    if last_geom:
        save_check = _check("fresh_save", "保存晚于最近几何变更", "save",
                            last_save, geom_seq, "sw_forge_save", "save")
        export_check = _check("fresh_export", "导出回执晚于最近几何变更", "export",
                              last_export, geom_seq, "sw_forge_export", "export")
        if not export_required:
            export_check.update({
                "ok": True,
                "status": "not_required",
                "required": False,
                "detail": "调用方声明 exportRequired=false（非导出任务）；导出证据标 N/A，不要求 fresh_export",
                "refreshHint": "如需导出：执行 export 后重新审计，或改 exportRequired:true",
            })
        inspect_check = _check("fresh_inspect", "回读检查晚于最近几何变更", "inspect",
                               last_inspect, geom_seq, "sw_forge_mass_properties", "inspect")
        view_check = _check("fresh_view", "看图证据晚于最近几何变更", "view",
                            last_view, geom_seq, "sw_forge_view", "view")
        view_blocked_rows = [
            r for r in env_failed_ops
            if str(r.get("op") or "") in _VIEW_OPS and _seq_of(r) > geom_seq
        ]
        view_blocked = bool(view_blocked_rows and not view_check["ok"])
        if view_blocked:
            blocked_row = view_blocked_rows[-1]
            view_check["status"] = "blocked"
            view_check["blockedByEnvironment"] = True
            view_check["blockedBySeq"] = _seq_of(blocked_row)
            view_check["blockedByCode"] = blocked_row.get("code") or ""
            view_check["detail"] = (
                "最近一次看图尝试（seq=%s %s）被环境占用阻断（%s），未取到新图；"
                "这不是本件几何失败，待 SolidWorks 空闲后重试 view。"
                % (_seq_of(blocked_row), blocked_row.get("op"), blocked_row.get("code") or "")
            )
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
        if export_required and not export_check["ok"]:
            warnings.append({
                "code": "EVIDENCE_EXPORT_STALE",
                "message": "最后一次几何变更之后没有成功导出回执（非导出任务可传 exportRequired:false 标 N/A）。",
                "seq": geom_seq,
                "refresh": export_check["refreshHint"],
            })
        if not view_check["ok"]:
            if view_blocked:
                blocked_row = view_blocked_rows[-1]
                warnings.append({
                    "code": "EVIDENCE_VIEW_BLOCKED",
                    "message": "最后一次几何变更之后看图尝试（seq=%s %s）因 SolidWorks 环境占用（%s）未执行，"
                               "未取到新图；不属于本件几何失败，待空闲后重试 view。"
                               % (_seq_of(blocked_row), blocked_row.get("op"),
                                  blocked_row.get("code") or ""),
                    "seq": _seq_of(blocked_row),
                    "op": blocked_row.get("op"),
                    "environmentBusy": True,
                    "refresh": view_check["refreshHint"],
                })
            else:
                warnings.append({
                    "code": "EVIDENCE_VIEW_STALE",
                    "message": "最后一次几何变更之后没有成功看图证据。",
                    "seq": geom_seq,
                    "refresh": view_check["refreshHint"],
                })
        late_failed_all = [r for r in hard_failed_ops if _seq_of(r) > geom_seq]
        late_failed = [r for r in late_failed_all if id(r) not in resolved_failed]
        late_resolved = [
            {"seq": _seq_of(r), "op": r.get("op"),
             "resolvedBySeq": _seq_of(resolved_failed[id(r)]),
             "resolvedByOp": resolved_failed[id(r)].get("op")}
            for r in late_failed_all if id(r) in resolved_failed
        ]
        late_failed_check = {
            "id": "no_failed_after_geom",
            "label": "最近几何变更后无未消解的失败 op",
            "ok": not late_failed,
            "status": "fresh" if not late_failed else "stale",
            "seq": _seq_of(late_failed[-1]) if late_failed else None,
            "op": late_failed[-1].get("op") if late_failed else "",
            "t": late_failed[-1].get("t") if late_failed else "",
            "resolvedCount": len(late_resolved),
            "resolved": late_resolved,
            "refreshTool": "sw_forge_mass_properties",
            "refreshOp": "inspect",
            "refreshHint": "先修复失败 op，再 sw_forge_mass_properties（op=inspect）回读",
        }
        checks.append(late_failed_check)
        if late_failed:
            blockers.append({
                "code": "FAILED_OP_AFTER_GEOMETRY",
                "message": "最近几何变更之后有 %d 条未消解的失败 op：%s"
                           % (len(late_failed), ", ".join(
                               sorted({str(r.get("op")) for r in late_failed}))),
                "seq": _seq_of(late_failed[-1]),
                "ops": [r.get("op") for r in late_failed],
                "resolvedOps": [x.get("op") for x in late_resolved],
                "refresh": late_failed_check["refreshHint"],
            })
    else:
        if ops:
            warnings.append({
                "code": "NO_GEOMETRY_OPS",
                "message": "本 run 没有几何变更 op，只有读取/检查类调用。",
            })

    if unresolved_failed and not any(b.get("code") == "FAILED_OP_AFTER_GEOMETRY" for b in blockers):
        # 失败发生在几何变更之前/之后已保存且未重试成功，仍提示但不阻断最新交付
        warnings.append({
            "code": "FAILED_OPS_PRESENT",
            "message": "本 run 有 %d 条未消解的失败 op（%s）。"
                       % (len(unresolved_failed), ", ".join(
                           sorted({str(r.get("op")) for r in unresolved_failed}))),
            "ops": [r.get("op") for r in unresolved_failed],
        })

    # 诊断着色流水检查（建模规范条 13）：离线看最后一条 diag_tint 是否有关联的 diag_clear。
    if diag_info.get("any"):
        pending = diag_info.get("pending") or []
        tint_rows = [v.get("lastTint") for _k, v in pending if v.get("lastTint")]
        clear_rows = [v.get("lastClear") for v in diag_info["states"].values()
                      if v.get("lastClear")]
        last_tint_row = max(tint_rows, key=_seq_of) if tint_rows else None
        last_clear_row = max(clear_rows, key=_seq_of) if clear_rows else None
        ref_row = last_tint_row if pending else (last_clear_row or last_tint_row)
        diag_check = {
            "id": "diag_color_clean",
            "label": "诊断着色已清理（无未清理的 diag_tint）",
            "ok": not pending,
            "status": "fresh" if not pending else "stale",
            "seq": _seq_of(ref_row) if ref_row else None,
            "op": "diag_tint" if pending else "diag_clear",
            "t": (ref_row or {}).get("t") or "",
            "detail": ("有 %d 个文档最后仍是诊断着色未清（%s）" % (
                len(pending), ", ".join(
                    ((_doc_label_from_key(k)) or "当前文档") for k, _v in pending)))
                if pending else "最近诊断着色已由 diag_clear 清理",
            "refreshTool": "sw_op",
            "refreshOp": "diag_clear",
            "refreshHint": "sw_op（op=diag_clear，doc=<目标文档>）→ sw_forge_save（op=save）→ "
                           "sw_op（op=verify_delivery，doc=<目标文档>，reopen=true）",
        }
        checks.append(diag_check)
        if pending:
            blockers.append({
                "code": "DIAG_TINT_ACTIVE",
                "message": "录制流水账显示 diag_tint 之后没有成功的 diag_clear（%d 个文档）；"
                           "带诊断色不得交付。先 diag_clear 清色 → save → verify_delivery。"
                           % len(pending),
                "seq": _seq_of(last_tint_row) if last_tint_row else None,
                "op": "diag_tint",
                "refresh": diag_check["refreshHint"],
            })
        if last_diag_view and (last_view is None or
                               _seq_of(last_diag_view) > _seq_of(last_view)):
            warnings.append({
                "code": "VIEW_IS_DIAGNOSTIC",
                "message": "最近一次看图/截图证据是带诊断色图（seq=%s）；只能内部校验，不得当成品图交付。"
                           "先 diag_clear 清色，再重新 capture/view 取干净图。"
                           % _seq_of(last_diag_view),
                "seq": _seq_of(last_diag_view),
                "op": last_diag_view.get("op") or "capture",
                "refresh": "sw_forge_view（op=view 或 capture，不带 allow_diag_color）",
            })

    # 环境占用（如共享 SW 被其他会话/对话框占用）单列，不混入本件几何失败；
    # 已由 EVIDENCE_VIEW_BLOCKED 表达的 view 占用不重复告警。
    env_uncovered = [
        r for r in env_failed_ops
        if not (view_blocked and str(r.get("op") or "") in _VIEW_OPS)
    ]
    if env_uncovered:
        warnings.append({
            "code": "ENVIRONMENT_BUSY",
            "message": "SolidWorks 环境占用导致 %d 条 op 未执行（%s）；未计入本件几何失败，待空闲后重试。"
                       % (len(env_uncovered), ", ".join(
                           sorted({str(r.get("op")) for r in env_uncovered}))),
            "ops": [r.get("op") for r in env_uncovered],
            "codes": sorted({str(r.get("code") or "") for r in env_uncovered}),
            "environmentBusy": True,
        })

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
                        if _is_drawing_path(vpath):
                            dv_ok, dv_detail = _drawing_verify_receipt_ok(vres)
                            if not dv_ok:
                                v_status = "stale"
                                v_detail = dv_detail
                            else:
                                v_detail = "sha256 与盘上一致；" + dv_detail
        refresh_hint = "sw_op（op=verify_delivery，doc=<目标文档>，reopen=true）"
        if drawing_scope:
            refresh_hint = ("sw_op（op=verify_delivery，doc=<目标文档>，reopen=true）"
                            "——工程图会关闭重开并复核尺寸文字")
        verify_check = {
            "id": "fresh_verify",
            "label": "原生重开/哈希核验晚于最近几何或导出且盘上哈希一致（工程图需重开尺寸复核回执）",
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
            "refreshHint": refresh_hint,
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
        "lastDiagnosticView": _brief(last_diag_view) if last_diag_view else None,
        "lastFailed": _brief(failed_ops[-1]) if failed_ops else None,
        "resolvedFailedOps": [
            {"seq": _seq_of(r), "op": r.get("op"), "code": r.get("code") or "",
             "resolvedBySeq": _seq_of(resolved_failed[id(r)]),
             "resolvedByOp": resolved_failed[id(r)].get("op")}
            for r in failed_ops if id(r) in resolved_failed
        ],
        "unresolvedFailedOps": [
            {"seq": _seq_of(r), "op": r.get("op"), "code": r.get("code") or ""}
            for r in unresolved_failed
        ],
        "environmentBusyOps": [
            {"seq": _seq_of(r), "op": r.get("op"), "code": r.get("code") or ""}
            for r in env_failed_ops
        ],
        "geomSeq": geom_seq,
        "verifyAnchorSeq": verify_anchor,
    }
    return {
        "ok": True,
        "action": "audit",
        "run": resolved,
        "path": bundle.get("path") or "",
        "scope": scope_info,
        "retired": retired,
        "retiredInfo": retired_info or None,
        "exportRequired": bool(export_required),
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
            "resolvedFailedOps": len(resolved_failed),
            "unresolvedFailedOps": len(unresolved_failed),
            "environmentBusyOps": len(env_failed_ops),
            "excludedOps": len(excluded_ops),
            "unattributedOps": len(unattributed_ops),
            "steps": len(steps),
            "marks": len(marks),
        },
        "retiredFile": _retired_file(),
        "retiredRuns": sorted(retired_map.keys()),
        "note": "纯日志审计，未连接/未修改 SolidWorks 与源文件。",
    }


_PENDING_REVIEW_KEYS = (
    "pendingReviews", "pending_reviews",
    "drawingAmbiguities", "drawing_ambiguities",
    "openQuestions", "open_questions",
    "pendingReviewItems", "pending_review_items",
)


def _normalize_pending_reviews(args):
    """收集待人工/图纸复核项；强制保持 pending_manual_review，不许冒充已完成。"""
    found = False
    raw_items = []
    for key in _PENDING_REVIEW_KEYS:
        if key not in args or args.get(key) is None:
            continue
        found = True
        val = args.get(key)
        if isinstance(val, (list, tuple)):
            raw_items.extend(list(val))
        elif isinstance(val, dict):
            # 单个 dict 既可能是 {question,...}，也可能是 {items:[...]} 包一层
            if isinstance(val.get("items"), (list, tuple)):
                raw_items.extend(list(val.get("items")))
            else:
                raw_items.append(val)
        else:
            raw_items.append(val)
    items = []
    for idx, raw in enumerate(raw_items, 1):
        if isinstance(raw, str):
            raw = {"title": raw.strip(), "question": raw.strip()}
        if not isinstance(raw, dict):
            raise sw_com.SwError("BAD_REQUEST：pendingReviews[%d] 必须是字符串或对象" % (idx - 1))
        title = str(raw.get("title") or raw.get("item") or raw.get("name") or "").strip()
        question = str(raw.get("question") or raw.get("issue") or raw.get("description")
                       or title).strip()
        if not question:
            raise sw_com.SwError(
                "BAD_REQUEST：pendingReviews[%d] 缺少 question/title 描述（不能是空项）" % (idx - 1))
        item_id = str(raw.get("id") or ("R%d" % idx)).strip()
        items.append({
            "id": item_id,
            "title": title or question,
            "question": question,
            "drawingRef": str(raw.get("drawingRef") or raw.get("drawing_ref")
                              or raw.get("drawing") or "").strip(),
            "currentHandling": str(raw.get("currentHandling") or raw.get("current_handling")
                                   or raw.get("handling") or "").strip(),
            "impact": str(raw.get("impact") or "").strip(),
            "owner": str(raw.get("owner") or "").strip(),
            "notes": str(raw.get("notes") or "").strip(),
            # 无论调用方传什么状态，待复核项都不能被标成已解决/已完成
            "status": "pending_manual_review",
            "resolved": False,
        })
    return found, items


def _check_pending_reviews(args, receipt, checks):
    """把待人工/图纸复核项单独挂账；与几何通过/失败正交，但会阻止 completion_allowed。"""
    found, items = _normalize_pending_reviews(args)
    if not found:
        return
    receipt["pendingReviews"] = {
        "schema": "sw-forge.pending-reviews.v1",
        "count": len(items),
        "manualReviewRequired": bool(items),
        "completionAllowed": not items,
        "items": items,
        "note": ("待人工/图纸复核项：关闭前保持 pending_manual_review，不计入已完成；"
                 "交付汇报必须单列，不得把推断/简化写成已完成"),
    }
    if not items:
        checks.append(_check_row("pending_reviews", True, 0, 0,
                                 "已声明无待人工/图纸复核项", status="pass"))
        return
    detail = "待人工/图纸复核 %d 项（未完成）：%s" % (
        len(items), "；".join("%s %s" % (it["id"], it["question"]) for it in items))
    row = _check_row("pending_reviews", True, 0, len(items), detail, status="warn")
    row["manual_review_required"] = True
    row["pendingReviewCount"] = len(items)
    checks.append(row)


def _normalize_tree_hygiene_mode(args):
    raw = args.get("treeHygieneMode")
    if raw is None:
        raw = args.get("tree_hygiene_mode")
    mode = str(raw or "auto").strip().lower()
    if mode in ("warning",):
        mode = "warn"
    if mode in ("strict", "error"):
        mode = "fail"
    if mode in ("false", "0", "skip", "disabled"):
        mode = "off"
    if mode not in ("auto", "warn", "fail", "off"):
        raise sw_com.SwError(
            "BAD_REQUEST：treeHygieneMode 只接受 auto（默认）/warn/fail/off，收到 %r" % (raw,))
    return mode


def evaluate_tree_hygiene_gate(hygiene, mode="auto"):
    """把 inspect.treeHygiene / _tree_hygiene 的统计折成交付前门禁结论（纯函数）。

    auto（默认）：孤儿草图、未引用参考几何等“可立即清理”的硬问题判 fail；
                 仅自定义基准面/草图数超阈值（已引用、不能盲删）判 warn 并给重建清单。
    warn：所有问题降级为 warn 告警放行（V4 存量交付/历史复核用）。
    fail：任一阈值问题都判 fail（新件严格门禁）。
    off：跳过门禁，不加检查项、不改 verdict。
    """
    if mode in ("warning",):
        mode = "warn"
    if mode in ("strict", "error"):
        mode = "fail"
    if mode in ("false", "0", "skip", "disabled"):
        mode = "off"
    if mode not in ("auto", "warn", "fail", "off"):
        mode = "auto"
    if mode == "off":
        return {"mode": "off", "status": "off", "fail": False, "detail": "已按 treeHygieneMode=off 跳过"}
    issues = list((hygiene or {}).get("issues") or [])
    blocking = [x for x in issues if x.get("severity") == "blocking"]
    structural = [x for x in issues if x.get("severity") != "blocking"]
    if mode == "fail":
        status = "fail" if issues else "pass"
    elif mode == "warn":
        status = "warn" if issues else "pass"
    else:  # auto
        status = "fail" if blocking else ("warn" if structural else "pass")
    thresholds = (hygiene or {}).get("thresholds") or {}
    counts = {
        "customPlaneCount": (hygiene or {}).get("customPlaneCount"),
        "customPlaneLimit": thresholds.get("customPlanes"),
        "sketchCount": (hygiene or {}).get("sketchCount"),
        "sketchLimit": thresholds.get("sketches"),
        "orphanSketchCount": (hygiene or {}).get("orphanSketchCount"),
        "unusedReferenceGeometryCount": len((hygiene or {}).get("unusedReferenceGeometry") or []),
        "customPlaneReuseRate": (hygiene or {}).get("customPlaneReuseRate"),
    }
    detail = ("树整洁：自定义基准面 %s/%s，草图 %s/%s，孤儿草图 %s，未引用参考几何 %s（mode=%s）"
              % (counts["customPlaneCount"], counts["customPlaneLimit"],
                 counts["sketchCount"], counts["sketchLimit"],
                 counts["orphanSketchCount"], counts["unusedReferenceGeometryCount"], mode))
    if issues:
        detail += "；问题：" + "；".join(str(w) for w in (hygiene or {}).get("warnings") or [])
    cleanup_list = list((hygiene or {}).get("cleanupList") or [])
    rebuild_list = (hygiene or {}).get("rebuildList") or {}
    if cleanup_list:
        detail += "；可立即清理：" + "、".join(
            "%s(%s)" % (x.get("kind"), len(x.get("items") or [])) for x in cleanup_list)
    if rebuild_list.get("required"):
        refs = rebuild_list.get("referencedCustomPlanes") or []
        detail += ("；重建清单：自定义基准面超 %s 个（已引用 %d 个，禁止盲删，留待整洁重建）、"
                   "草图超 %s 个" % (rebuild_list.get("customPlaneExcess", 0), len(refs),
                                    rebuild_list.get("sketchExcess", 0)))
    return {
        "mode": mode,
        "status": status,
        "fail": status == "fail",
        "counts": counts,
        "blockingIssueCount": len(blocking),
        "structuralIssueCount": len(structural),
        "issues": issues,
        "cleanupList": cleanup_list,
        "rebuildList": rebuild_list,
        "detail": detail,
    }


def _read_tree_hygiene(doc):
    import ops_document
    feats = sw_com.list_features(doc)
    # 树整洁门禁只判 orphan 名单/计数，不需要每个草图的几何边界。
    sketch_bounds = sw_com.sketch_bounds(doc, include_bounds=False)
    return ops_document._tree_hygiene(doc, feats, sketch_bounds)


def _check_tree_hygiene(doc, args, receipt, checks):
    """交付前树整洁门禁（2026-12-29，建议第 5/6 项）。

    统计基准面/草图/孤儿草图/未引用参考几何；清理清单与重建清单分开列。
    默认 auto：孤儿/未引用等可立即清理问题阻断（TREE_HYGIENE_FAILED），
    已引用自定义基准面超阈值只告警并列入重建清单（不盲删）。
    """
    mode = _normalize_tree_hygiene_mode(args)
    if mode == "off":
        return
    if sw_com._doc_type(doc) != sw_com.SW_DOC_PART:
        return
    try:
        hygiene = _read_tree_hygiene(doc)
    except Exception as exc:  # noqa: BLE001
        detail = "树整洁检查读取失败：%s: %s" % (type(exc).__name__, exc)
        checks.append(_check_row("tree_hygiene", False, "pass", "error", detail, status="fail"))
        receipt["treeHygieneGate"] = {"mode": mode, "status": "error", "error": detail}
        receipt["checks"] = checks
        _raise_verify(receipt, "TREE_HYGIENE_CHECK_FAILED", detail)
    gate = evaluate_tree_hygiene_gate(hygiene, mode)
    receipt["treeHygiene"] = hygiene
    receipt["treeHygieneGate"] = gate
    if gate["status"] == "pass":
        checks.append(_check_row("tree_hygiene", True, "pass", "pass", gate["detail"], status="pass"))
        return
    if gate["status"] == "warn":
        checks.append(_check_row("tree_hygiene", True, "pass", "warn", gate["detail"], status="warn"))
        return
    checks.append(_check_row("tree_hygiene", False, "pass", "fail", gate["detail"], status="fail"))
    receipt["checks"] = checks
    receipt["refreshHint"] = ("先清孤儿草图/未引用参考几何（sketch_cleanup / feat_delete，分批回读 orphan=0）；"
                              "已引用自定义基准面/草图超阈值需整洁重建，存量件可显式 treeHygieneMode='warn'；"
                              "完成后 save 再 verify_delivery")
    _raise_verify(receipt, "TREE_HYGIENE_FAILED", "树整洁门禁未通过：" + gate["detail"])


def _normalize_sketch_gate_mode(args):
    raw = args.get("sketchGate", args.get("sketch_gate"))
    if raw is None:
        raw = args.get("sketchGateMode", args.get("sketch_gate_mode"))
    try:
        return sketch_gate.normalize_mode(raw, default="off")
    except ValueError as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s" % exc)


def _check_sketch_gate(doc, args, receipt, checks):
    """交付前草图门禁（T19 切片 A，2026-12-29）。

    判据见 `sketch_gate`：完全定义 + 无 Fix 关系 + 有驱动尺寸，三条同时成立。
    默认 off：不给参数不加检查项、不改 verdict，旧调用零影响；
    warn 只告警放行（存量件）；fail 阻断，读不到（unknown）也阻断——不冒充通过。
    """
    mode = _normalize_sketch_gate_mode(args)
    if mode == "off":
        return
    if sw_com._doc_type(doc) != sw_com.SW_DOC_PART:
        return
    try:
        health = sw_com.sketch_health(doc)
        gate = sketch_gate.evaluate(health.get("sketches"), mode)
    except Exception as exc:  # noqa: BLE001
        detail = "草图门禁读取失败：%s: %s" % (type(exc).__name__, exc)
        receipt["sketchGate"] = {"mode": mode, "status": "error", "error": detail}
        checks.append(_check_row("sketch_gate", False, "pass", "error", detail, status="fail"))
        receipt["checks"] = checks
        _raise_verify(receipt, "SKETCH_GATE_CHECK_FAILED", detail)
    receipt["sketchHealth"] = health
    receipt["sketchGate"] = gate
    if gate["status"] == "pass":
        checks.append(_check_row("sketch_gate", True, "pass", "pass", gate["detail"], status="pass"))
        return
    if gate["status"] == "warn":
        checks.append(_check_row("sketch_gate", True, "pass", "warn", gate["detail"], status="warn"))
        return
    checks.append(_check_row("sketch_gate", False, "pass", "fail", gate["detail"], status="fail"))
    receipt["checks"] = checks
    receipt["refreshHint"] = ("草图门禁未过：按 sketchGate.failed 补贯穿/尺寸使其完全定义、"
                              "把固定关系换成尺寸或配合、给轮廓至少一个驱动尺寸；"
                              "存量件可显式 sketchGate='warn'；完成后 save 再 verify_delivery")
    _raise_verify(receipt, "SKETCH_GATE_FAILED", "草图门禁未通过：" + gate["detail"])


def _check_hole_acceptance(doc, args, receipt, checks):
    """T54：verify_delivery 显式给期望孔清单时做孔位/相贯验收。

    兼容旧调用：未给 holeExpectations/expectedHoles 时不加检查项、不改 verdict。
    intersect_open 视为孔存在（需中间弧/相邻面/相交圆柱证据）；missing/partial/offset
    默认 fail 阻断，传 holeAcceptanceMode="warn" 可降级为 warn 供自查。
    """
    raw = None
    key = None
    for k in ("holeExpectations", "hole_expectations", "expectedHoles", "expected_holes"):
        if k in (args or {}) and args.get(k) not in (None, False, ""):
            raw = args.get(k)
            key = k
            break
    if raw is None:
        return
    import hole_acceptance
    mode = str(args.get("holeAcceptanceMode") or args.get("hole_acceptance_mode") or "fail").strip().lower()
    try:
        obs = sw_com.hole_observations(doc)
        result = hole_acceptance.evaluate(raw, obs)
    except ValueError as exc:
        raise sw_com.SwError("BAD_REQUEST：%s 非法：%s" % (key, exc))
    except Exception as exc:  # noqa: BLE001
        result = {"schema": hole_acceptance.SCHEMA, "ok": False, "pass": False,
                  "total": 0, "accepted": 0, "holes": [], "warnings": [],
                  "error": "%s: %s" % (type(exc).__name__, exc)}
    receipt["holeAcceptance"] = result
    counts = result.get("counts") or {}
    detail = ("%d/%d 孔通过（%s）" % (result.get("accepted") or 0, result.get("total") or 0,
                                   ", ".join("%s=%s" % (k, v) for k, v in counts.items() if v) or "无"))
    bad_ids = [h.get("id") for h in (result.get("holes") or []) if not h.get("accepted")]
    if bad_ids:
        detail += "；未通过: " + ", ".join(str(x) for x in bad_ids[:12])
    if result.get("ok") and result.get("pass"):
        checks.append(_check_row("hole_acceptance", True, "pass", "pass", detail, status="pass"))
        return
    if mode in ("warn", "warning"):
        checks.append(_check_row("hole_acceptance", True, "pass", "not_accepted", detail, status="warn"))
        return
    checks.append(_check_row("hole_acceptance", False, "pass", "not_accepted", detail, status="fail"))
    receipt["checks"] = checks
    _raise_verify(receipt, "HOLE_ACCEPTANCE_FAILED",
                  "孔位/相贯验收未通过：%s（%d/%d 通过）"
                  % (", ".join(str(x) for x in bad_ids[:12]) or result.get("error") or "unknown",
                     result.get("accepted") or 0, result.get("total") or 0))


@op
def verify_delivery(args):
    """交付证据核验（S4）：比对最近若干 run 的 save/export 回执与盘上 size/mtime/sha256；查诊断着色/材质覆盖门禁（reopen 前后各扫一次；诊断来源阻断，非诊断正式外观如 Hole Wizard 白色孔壁按 formal 告警放行；调色板同色但确认是正式配色时传 allow_color_override=true 豁免）；reopen=true 时关闭并重开零件 `.SLDPRT` 或工程图 `.SLDDRW`：零件核验体积/bbox/特征/重建状态；工程图核验重开前后尺寸快照（名称、valueMm、Prefix、Suffix、整条文字、textMm、视图清单/轮廓/比例）并运行 drawing_review，写 drawingVerify/drawingReview 回执（文字丢失、<MOD-...> 残留、数值/位置漂移、尺寸/视图增删或图面自检报错报 DELIVERY_DRAWING_MISMATCH；工程图可用 drawingValueTolMm/drawingPosTolMm/drawingReview/drawingReviewIncludeModelDims/drawingReviewBudgetMs/drawingMarginMm/drawingScaleTol/drawingExpectViews/drawingExpectViewCount/drawingExpectTitle/drawingReviewLimit 调整复核；reopen=false 的图纸回执不能通过 delivery_audit fresh_verify）。回执带 timing 分阶段耗时（focus/statHash/receiptLookup/memoryDiag/snapshotBefore/close/open/snapshotAfter/compare/drawingReview/afterDiag/restore/persist/total）；reopen=true 且 reuse_reopen_if_unchanged=true 时，若盘上 sha256/size/mtime 与上次成功 reopen 回执一致则复用该回执并标 reopenSkipped=true（工程图旧回执缺 drawingVerify 不复用；默认 false，完整重开）。inspect 拓扑自检默认 diag=counts（只统计体/面/边/顶点数量，不取 GetFaces、不逐面扫描；仍比对 face_count/body_count）；需要逐面拓扑自检传 diag=fast（5s 预算 partial）或 diag=true（全量），跳过传 diag=false。各阶段会向 stderr 输出 [verify_delivery] phase=... 供桥 progress 显示。"""
    args = args or {}
    doc_ref = str(args.get("doc") or "").strip()
    if not doc_ref:
        raise sw_com.SwError("BAD_REQUEST：verify_delivery 必须给 doc（文档标题或全路径）")
    _started = time.perf_counter()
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
    # 默认计数快照：verify 的 reopen 快照只需要面数/实体数等轻量拓扑一致性，
    # counts 只读体计数属性，不取 GetFaces、不逐面 COM 扫描；仍可显式传
    # diag=fast（5s 预算 partial）或 diag=true（全量逐面）做严格诊断。
    diag_arg = args.get("diag", "counts")
    reuse_reopen_if_unchanged = bool(args.get("reuse_reopen_if_unchanged", False))
    drawing_opts = _drawing_verify_options(args)

    _t_focus = time.perf_counter()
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
    receipt["_summarySource"] = "verify_delivery" if bool(args.get("summary", False)) else None
    timing = {"focusMs": _verify_ms_since(_t_focus)}
    receipt["timing"] = timing
    receipt["_startedAtPerf"] = _started
    batch_report = {
        "schema": "sw-forge.verify-batch.v1",
        "attempted": 0,
        "entered": 0,
        "nested": 0,
        "fallback": False,
        "skipped": [],
    }
    receipt["commandBatch"] = batch_report

    def _mark(key, t0):
        timing[key] = _verify_ms_since(t0)

    def _phase(name):
        # 任何一行 stderr 都会刷新桥的 progress_age_sec/lastSignal，
        # 这里输出阶段名与累计秒数，便于 /health、/job 看清卡在哪一步。
        try:
            print("[verify_delivery] phase=%s elapsed=%.1fs"
                  % (name, max(0.0, time.perf_counter() - _started)),
                  file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass

    def _run_readonly(phase_name, fn):
        # verify 本体在 _COM_BATCH_SKIP，但只读扫描段必须显式包 command_batch；
        # 回包 commandBatch 记录每段是否真正进了批量，fallback=true 时看 skipped[].reason
        #（最常见 com_in_progress：SW 被别的命令/对话框占着，批量原样跳过）。
        state = {}
        batch_report["attempted"] += 1
        try:
            with sw_com.command_batch(sw, op="verify_delivery", status=state):
                return fn()
        finally:
            if state.get("entered"):
                batch_report["entered"] += 1
                if state.get("mode") == "nested":
                    batch_report["nested"] += 1
            else:
                reason = state.get("reason") or "unknown"
                batch_report["fallback"] = True
                batch_report["skipped"].append({"phase": phase_name, "reason": reason})
                try:
                    print("[verify_delivery] batch=fallback phase=%s reason=%s"
                          % (phase_name, reason), file=sys.stderr, flush=True)
                except Exception:  # noqa: BLE001
                    pass

    _phase("focused")

    if not target_path:
        checks = [_check_row("file_exists", False, True, False, "文档未保存，没有盘上文件")]
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_STALE", "目标文档没有落盘路径，先 save/export")
    if not os.path.isfile(target_path):
        receipt["actual"] = {"exists": False}
        receipt["checks"] = [_check_row("file_exists", False, True, False, "文件不存在")]
        _raise_verify(receipt, "DELIVERY_STALE", "文件不存在：%s" % target_path)
    _t = time.perf_counter()
    try:
        facts = _disk_facts(target_path)
    except OSError as exc:
        receipt["checks"] = [_check_row("file_readable", False, True, False, str(exc))]
        _raise_verify(receipt, "DELIVERY_STALE", "读不了盘上文件：%s" % exc)
    _mark("statHashMs", _t)
    receipt["path"] = facts["path"]
    receipt["sha256"] = facts["sha256"]
    receipt["size"] = facts["size"]
    receipt["mtime"] = facts["mtime"]
    receipt["actual"] = {"file": facts}

    _t = time.perf_counter()
    lookup = _latest_file_receipt(facts["path"])
    _mark("receiptLookupMs", _t)
    if not lookup:
        receipt["checks"] = [_check_row("receipt_exists", False, True, False,
                                        "最近 %d 个 run 里没有该路径的 save/export 回执"
                                        % max(1, int(_RECEIPT_LOOKBACK_RUNS)))]
        _raise_verify(receipt, "DELIVERY_RECEIPT_MISSING",
                      "最近 %d 个 run 没有找到该路径的 save/export 回执；先保存/导出并保留 receipt"
                      % max(1, int(_RECEIPT_LOOKBACK_RUNS)))
    exp = lookup["receipt"]
    receipt["expected"] = {
        "receipt": {k: exp.get(k) for k in ("local_copy", "size", "mtime", "sha256",
                                            "sha256_skipped", "sha256_error") if k in exp},
        "receiptSeq": lookup["seq"],
        "receiptOp": lookup["op"],
        "receiptTime": lookup["t"],
        "receiptRun": lookup.get("run") or "",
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

    # 诊断着色门禁（条 13）：带诊断色/材质覆盖默认拒绝交付；reopen 前先在当前文档查一次，
    # reopen 后再对盘上重开的文档查一次，防止清理后没保存导致盘上仍带色。
    allow_color_override = bool(args.get("allow_color_override"))
    # verify 在 _COM_BATCH_SKIP（close/open 文档生命周期不能包批量），但只读扫描段
    # 不在 command_batch 内时，SW 每次 COM 调用都要走 UI/刷新路径：112 面件实测
    # memoryDiag 15–17s、treeHygiene 8–11s、snapshot 12–16s。只把只读阶段包进
    # command_batch 后各降到 <1s；close/open 仍在批量外单独执行，失败照常恢复标志。
    _phase("memoryDiag:start")
    _t = time.perf_counter()
    _run_readonly("memoryDiag", lambda: _check_diag_color(
        doc, receipt, checks, "memory", allow_color_override))
    _mark("memoryDiagMs", _t)
    _phase("memoryDiag")
    _t = time.perf_counter()
    _check_hole_acceptance(doc, args, receipt, checks)
    _mark("holeAcceptanceMs", _t)
    _t = time.perf_counter()
    _run_readonly("treeHygiene", lambda: _check_tree_hygiene(doc, args, receipt, checks))
    _mark("treeHygieneMs", _t)
    _phase("treeHygiene")
    _t = time.perf_counter()
    _check_sketch_gate(doc, args, receipt, checks)
    _mark("sketchGateMs", _t)
    _t = time.perf_counter()
    _check_pending_reviews(args, receipt, checks)
    _mark("pendingReviewsMs", _t)
    if any(row.get("status") == "warn" for row in checks):
        receipt["verdict"] = "warn"

    if not reopen:
        if _is_drawing_path(facts["path"]):
            receipt["drawingVerify"] = {
                "schema": drawing_delivery.SCHEMA,
                "performed": False,
                "reason": "reopen=false；工程图交付审计要求 verify_delivery reopen=true",
            }
        return _return_verify(receipt)

    ext = os.path.splitext(facts["path"])[1].lower()
    if ext not in (".sldprt", ".slddrw"):
        _raise_verify(receipt, "BAD_REQUEST", "reopen 只支持零件 .SLDPRT 或工程图 .SLDDRW")
    is_drawing = ext == ".slddrw"
    if not doc_path or _norm_path(doc_path) != _norm_path(facts["path"]):
        _raise_verify(receipt, "BAD_REQUEST",
                      "reopen 只能核验当前打开的文档本身（显式 path 与 doc 路径不一致）")
    try:
        dirty = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty = True
    if dirty:
        detail = ("文档有未保存改动；先 save 再 verify_delivery。"
                  "view/capture 出图已不置脏；此处仍是真实未保存改动，保存后再验")
        checks.append(_check_row("saved_state", False, False, True, detail))
        receipt["checks"] = checks
        receipt["refreshHint"] = "sw_forge_save（op=save）→ 重新 verify_delivery"
        _raise_verify(receipt, "DELIVERY_STALE",
                      "文档有未保存改动，拒绝关闭重开以免丢修改；先 save 再 verify_delivery"
                      "（view/capture 出图不应再把文档置脏，补一次 save 即可）")

    # opt-in 快速校验：只有显式传 reuse_reopen_if_unchanged 才可能跳过重开；
    # 必须同路径、哈希/size/mtime 全与上次成功 reopen 回执一致，默认行为不变。
    if reuse_reopen_if_unchanged:
        _t = time.perf_counter()
        prev_verify = _previous_verify_receipt(facts["path"])
        _mark("previousVerifyMs", _t)
        reusable, reuse_reason = _reopen_reuse_decision(prev_verify, facts)
        if reusable:
            receipt["reopened"] = False
            receipt["reopenSkipped"] = True
            receipt["reopenSkippedReason"] = reuse_reason
            receipt["reopenReuse"] = {
                "verifiedAt": prev_verify.get("verifiedAt") or "",
                "sha256": prev_verify.get("sha256"),
                "size": prev_verify.get("size"),
                "mtime": prev_verify.get("mtime"),
                "verdict": prev_verify.get("verdict"),
                "reopened": True,
                "receiptFile": prev_verify.get("receiptFile") or _verify_receipts_file(),
            }
            if is_drawing and isinstance(prev_verify.get("drawingVerify"), dict):
                dv = dict(prev_verify["drawingVerify"])
                dv["reused"] = True
                receipt["drawingVerify"] = dv
                receipt["reopenReuse"]["drawingVerify"] = {
                    "status": dv.get("status"),
                    "reviewStatus": dv.get("reviewStatus"),
                }
            checks.append(_check_row(
                "reopen_reused", True, facts["sha256"], prev_verify.get("sha256"),
                "盘上文件哈希/size/mtime 与上次成功 reopen 回执一致，按 reuse_reopen_if_unchanged "
                "复用该回执（上次核验 %s）；本次未重新关闭/重开，要重验几何传 "
                "reuse_reopen_if_unchanged=false"
                % (prev_verify.get("verifiedAt") or "?")))
            receipt["checks"] = checks
            if any(row.get("status") == "warn" for row in checks) \
                    or prev_verify.get("verdict") == "warn":
                receipt["verdict"] = "warn"
            return _return_verify(receipt)
        receipt["reopenReuseMiss"] = reuse_reason
        receipt["reopenReuseMissDetail"] = (
            "上次 reopen 回执不可复用（%s），已退回完整关闭重开核验" % reuse_reason)

    prev_doc = sw_com.active_doc_or_none(sw)
    prev_path = ""
    try:
        prev_path = sw_com.doc_path(prev_doc) if prev_doc is not None else ""
    except Exception:  # noqa: BLE001
        prev_path = ""
    _phase("snapshotBefore:start")
    _t = time.perf_counter()
    try:
        if is_drawing:
            before = _run_readonly("snapshotBefore", lambda: drawing_delivery.take_snapshot(doc))
        else:
            before = _run_readonly("snapshotBefore", lambda: _take_snapshot(
                sw, doc_path, doc, diag_arg))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check_row("snapshot_before", False, True, False, str(exc)))
        receipt["checks"] = checks
        code = "DELIVERY_DRAWING_MISMATCH" if is_drawing else "DELIVERY_REOPEN_FAILED"
        _raise_verify(receipt, code, "关闭前快照失败：%s" % exc)
    _mark("snapshotBeforeMs", _t)
    _phase("snapshotBefore")
    if is_drawing:
        receipt["expected"]["drawing"] = before
        if before.get("dimReadError") or before.get("viewReadError"):
            checks.append(_check_row(
                "drawing_snapshot_before", False, True, False,
                "；".join(x for x in (before.get("dimReadError"),
                                      before.get("viewReadError")) if x)))
        else:
            checks.append(_check_row(
                "drawing_snapshot_before", True, True, True,
                "关闭前 %d 条尺寸 / %d 个视图" % (
                    int(before.get("dimensionCount") or 0),
                    int(before.get("viewCount") or 0))))
    else:
        receipt["expected"]["snapshot"] = before

    _t = time.perf_counter()
    try:
        close_res = sw_com.close_document(sw, doc, discard=False)
    except Exception as exc:  # noqa: BLE001
        close_res = {"closed": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    _mark("closeMs", _t)
    _phase("close")
    if not close_res.get("closed"):
        checks.append(_check_row("close_before_reopen", False, True, False,
                                 str(close_res.get("error") or "close_document 未关闭")))
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_REOPEN_FAILED", "受控关闭目标文档失败")

    errs = warns = None
    reopened_doc = None
    _t = time.perf_counter()
    try:
        reopened_doc, errs, warns = sw_com.open_document_by_path(
            sw, facts["path"],
            sw_com.SW_DOC_DRAWING if is_drawing else sw_com.SW_DOC_PART, 1)
    except Exception as exc:  # noqa: BLE001
        checks.append(_check_row("reopen", False, 0, None, str(exc)))
        receipt["checks"] = checks
        _raise_verify(receipt, "DELIVERY_REOPEN_FAILED", "OpenDoc6 重开异常：%s" % exc)
    _mark("openMs", _t)
    _phase("open")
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
    _t = time.perf_counter()
    sw_com._activate_doc(reopened_doc)
    _mark("activateMs", _t)

    _phase("snapshotAfter:start")
    _t = time.perf_counter()
    try:
        if is_drawing:
            after = _run_readonly("snapshotAfter", lambda: drawing_delivery.take_snapshot(
                reopened_doc))
        else:
            after = _run_readonly("snapshotAfter", lambda: _take_snapshot(
                sw, facts["path"], reopened_doc, diag_arg))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check_row("snapshot_after", False, True, False, str(exc)))
        receipt["checks"] = checks
        code = "DELIVERY_DRAWING_MISMATCH" if is_drawing else "DELIVERY_REOPEN_FAILED"
        _raise_verify(receipt, code, "重开后的快照失败：%s" % exc)
    _mark("snapshotAfterMs", _t)
    _phase("snapshotAfter")
    _t = time.perf_counter()
    drawing_compare = None
    drawing_review_summary = None
    if is_drawing:
        receipt["actual"]["drawing"] = after
        if after.get("dimReadError") or after.get("viewReadError"):
            checks.append(_check_row(
                "drawing_snapshot_after", False, True, False,
                "；".join(x for x in (after.get("dimReadError"),
                                      after.get("viewReadError")) if x)))
        else:
            checks.append(_check_row(
                "drawing_snapshot_after", True, True, True,
                "重开后 %d 条尺寸 / %d 个视图" % (
                    int(after.get("dimensionCount") or 0),
                    int(after.get("viewCount") or 0))))
        drawing_compare = drawing_delivery.compare_snapshots(
            before, after,
            value_tol_mm=drawing_opts["valueTolMm"],
            pos_tol_mm=drawing_opts["posTolMm"])
        receipt["drawingCompare"] = drawing_compare
        checks.extend(drawing_compare.get("checks") or [])
        if drawing_opts["reviewEnabled"]:
            _t_review = time.perf_counter()
            try:
                raw_review = _run_readonly("drawingReview", lambda: drawing_delivery.run_drawing_review(
                    reopened_doc, **(drawing_opts["reviewKwargs"] or {})))
                drawing_review_summary = drawing_delivery.summarize_review(
                    raw_review, limit=drawing_opts["reviewLimit"])
            except Exception as exc:  # noqa: BLE001
                drawing_review_summary = {
                    "performed": True,
                    "schema": drawing_delivery.SCHEMA + ".review",
                    "status": "fail",
                    "passed": False,
                    "errors": 1,
                    "warnings": 0,
                    "infos": 0,
                    "error": "%s: %s" % (type(exc).__name__, exc),
                    "issueCodes": ["DRAWING_REVIEW_FAILED"],
                    "issues": [],
                    "issueCount": 1,
                }
            _mark("drawingReviewMs", _t_review)
            receipt["drawingReview"] = drawing_review_summary
            if drawing_review_summary.get("error"):
                checks.append(_check_row(
                    "drawing_review", False, "pass", "error",
                    str(drawing_review_summary.get("error")), status="fail"))
            else:
                r_errors = int(drawing_review_summary.get("errors") or 0)
                r_warnings = int(drawing_review_summary.get("warnings") or 0)
                if r_errors:
                    r_status = "fail"
                elif r_warnings or drawing_review_summary.get("status") == "warn":
                    r_status = "warn"
                else:
                    r_status = "pass"
                r_detail = "drawing_review status=%s errors=%s warnings=%s partial=%s" % (
                    drawing_review_summary.get("status"), r_errors, r_warnings,
                    drawing_review_summary.get("partial"))
                if drawing_review_summary.get("issueCodes"):
                    r_detail += "；codes=" + ",".join(drawing_review_summary["issueCodes"][:10])
                checks.append(_check_row(
                    "drawing_review", r_errors == 0, 0, r_errors, r_detail,
                    status=r_status))
        else:
            receipt["drawingReview"] = {
                "performed": False, "status": "skipped",
                "reason": "drawingReview=false，跳过图面自检；交付审计不接受此回执",
            }
            checks.append(_check_row(
                "drawing_review", True, "pass", "skipped",
                "drawingReview=false，跳过图面自检；交付审计不接受此回执",
                status="warn"))
    else:
        receipt["actual"]["snapshot"] = after
        checks.extend(_compare_snapshots(before, after, rel_tol, bbox_tol))
    _mark("compareMs", _t)
    if int(warns or 0) != 0:
        checks.append(_check_row("reopen_warnings", True, 0, warns,
                                 "OpenDoc6 返回非零警告码", status="warn"))
    receipt["checks"] = checks
    _t = time.perf_counter()
    _run_readonly("afterDiag", lambda: _check_diag_color(
        reopened_doc, receipt, checks, "after_reopen", allow_color_override))
    _mark("afterDiagMs", _t)
    _phase("afterDiag")

    if is_drawing:
        def _ck_ok(check_id):
            row = next((r for r in checks if r.get("id") == check_id), None)
            return bool(row and row.get("ok"))

        drawing_checks = [
            r for r in checks
            if str(r.get("id") or "").startswith("drawing_")
            or r.get("id") in ("snapshot_before", "snapshot_after")
        ]
        review_performed = bool(
            drawing_opts["reviewEnabled"]
            and isinstance(drawing_review_summary, dict)
            and drawing_review_summary.get("performed"))
        dv_failed = any(not r.get("ok") for r in drawing_checks) \
            or (isinstance(drawing_compare, dict) and not drawing_compare.get("passed"))
        dv_warn = any(r.get("status") == "warn" for r in drawing_checks)
        dv_status = "fail" if dv_failed else ("warn" if dv_warn else "pass")
        receipt["drawingVerify"] = {
            "schema": drawing_delivery.SCHEMA,
            "performed": True,
            "status": dv_status,
            "dimensionCountBefore": before.get("dimensionCount"),
            "dimensionCountAfter": after.get("dimensionCount"),
            "dimensionTextsMatch": _ck_ok("drawing_dimension_text_match"),
            "dimensionValuesMatch": _ck_ok("drawing_dimension_value_match"),
            "dimensionPositionsMatch": _ck_ok("drawing_dimension_position_match"),
            "rawTokenCount": len((drawing_compare or {}).get("rawTokenIssues") or []),
            "viewsMatch": _ck_ok("drawing_views_match"),
            "reviewPerformed": review_performed,
            "reviewStatus": (drawing_review_summary or {}).get("status"),
            "reviewErrors": (drawing_review_summary or {}).get("errors"),
            "reviewWarnings": (drawing_review_summary or {}).get("warnings"),
            "reviewPartial": bool((drawing_review_summary or {}).get("partial")),
        }

    # 恢复打开状态：keep_open=true 保持重开后的文档；false 关闭它；若原先活动的是别的件则切回去。
    _t = time.perf_counter()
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
    _mark("restoreMs", _t)

    if any(row.get("status") == "warn" for row in checks):
        receipt["verdict"] = "warn"
    failed = [row for row in checks if not row["ok"]]
    if failed:
        detail = "；".join("%s(%s)" % (row["id"], row.get("detail") or
                                      "expected=%s actual=%s" % (row.get("expected"), row.get("actual")))
                           for row in failed)
        if is_drawing:
            _raise_verify(receipt, "DELIVERY_DRAWING_MISMATCH",
                          "工程图重开核验未通过：%s" % detail)
        _raise_verify(receipt, "DELIVERY_GEOMETRY_MISMATCH", "重开核验未通过：%s" % detail)
    receipt["ok"] = True
    _phase("done")
    return _return_verify(receipt)
    # 2027-01-01 已进行优化 fp=e3524e91


# ---------------------------------------------------------------- P10 交付门控

_GATE_READY_VERDICTS = {"pass", "warn"}
_GATE_FILE_ENV = "SW_FORGE_DELIVERY_GATE"


def _gate_file():
    raw = os.environ.get(_GATE_FILE_ENV, "").strip()
    if raw:
        return _expand(raw)
    return _expand(os.path.join(paths.logs_dir(), "delivery-gate.json"))


def _gate_load():
    data = _load_json(_gate_file(), {})
    records = data.get("records") if isinstance(data.get("records"), dict) else {}
    return dict(records)


def _gate_save(records):
    path = _gate_file()
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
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


def _gate_sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _gate_snapshot(path):
    if not path or not os.path.isfile(path):
        return {"exists": False, "path": os.path.abspath(path) if path else "",
                "sha256": None, "size": None, "mtime": None}
    st = os.stat(path)
    return {
        "exists": True,
        "path": os.path.abspath(path),
        "sha256": _gate_sha256_file(path),
        "size": st.st_size,
        "mtime": int(st.st_mtime),
    }


def _gate_resolve_path(doc_ref, explicit_path=""):
    """离线解析交付目标文件：显式 path → 绝对路径 doc → verify 回执按标题/文件名唯一匹配。"""
    if explicit_path:
        return _expand(explicit_path)
    text = str(doc_ref or "").strip()
    if not text:
        return ""
    if os.path.isabs(text) or ("/" in text or "\\" in text):
        return _expand(text)
    data = _load_json(_verify_receipts_file(), {})
    records = data.get("records") if isinstance(data.get("records"), dict) else {}
    low = text.lower()
    matches = []
    for rec in records.values():
        if not isinstance(rec, dict):
            continue
        p = str(rec.get("path") or "").strip()
        if not p:
            continue
        title = str(rec.get("doc") or "").strip().lower()
        if low in (os.path.basename(p).lower(), p.lower(), title):
            cand = os.path.abspath(_expand(p))
            if _norm_path(cand) not in [_norm_path(x) for x in matches]:
                matches.append(cand)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        _bad("doc=%r 匹配到多个已核验文件（%s），请改传 path 或完整路径"
             % (doc_ref, "、".join(matches)))
    return ""


def _gate_key(path, doc_ref):
    if path:
        return _norm_path(path)
    text = str(doc_ref or "").strip()
    return "doc:" + text.lower() if text else ""


def _gate_revision(doc_ref, path, snap):
    if snap.get("exists"):
        return str(snap["sha256"])
    seed = "doc:" + (os.path.normcase(os.path.abspath(path)) if path else str(doc_ref or "").strip().lower())
    return "nosha:" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:20]


def _gate_inputs(args):
    args = args or {}
    doc_ref = str(args.get("doc") or "").strip()
    explicit = str(args.get("path") or "").strip()
    if not doc_ref and not explicit:
        _bad("交付门控必须给 doc（标题或路径）或 path")
    path = _gate_resolve_path(doc_ref, explicit)
    label = doc_ref or (os.path.basename(path) if path else "")
    snap = _gate_snapshot(path)
    revision = _gate_revision(label, path, snap)
    return doc_ref, path, label, snap, revision


def _gate_audit(args, label):
    run = str((args or {}).get("run") or "").strip()
    return _audit(run, label, export_required=_export_required(args))


def _gate_ready(audit):
    return (
        str((audit or {}).get("verdict") or "") in _GATE_READY_VERDICTS
        and not (audit or {}).get("blockers")
        and not bool((audit or {}).get("retired"))
    )


def _gate_status_payload(args):
    doc_ref, path, label, snap, revision = _gate_inputs(args)
    key = _gate_key(path, label)
    records = _gate_load()
    rec = records.get(key) if isinstance(records.get(key), dict) else {}
    receipt = rec.get("receipt") if isinstance(rec.get("receipt"), dict) else None
    defer = rec.get("defer") if isinstance(rec.get("defer"), dict) else None
    audit = _gate_audit(args, label)
    receipt_current = bool(
        receipt and snap.get("exists")
        and str(receipt.get("revision") or "") == revision
        and str(receipt.get("sha256") or "").lower() == str(snap.get("sha256") or "").lower()
    )
    defer_current = bool(defer and str(defer.get("revision") or "") == revision)
    if receipt_current:
        state = "presented"
    elif defer_current:
        state = "deferred"
    elif _gate_ready(audit):
        state = "ready"
    else:
        state = "blocked"
    return {
        "ok": True,
        "action": "status",
        "state": state,
        "gateVerdict": audit.get("verdict"),
        "ready": _gate_ready(audit),
        "doc": label,
        "path": path,
        "revision": revision,
        "revisionShort": revision[:12],
        "file": snap,
        "receipt": receipt,
        "receiptCurrent": receipt_current,
        "receiptStale": bool(receipt and not receipt_current),
        "defer": defer,
        "deferCurrent": defer_current,
        "deferStale": bool(defer and not defer_current),
        "blockers": audit.get("blockers") or [],
        "warnings": audit.get("warnings") or [],
        "affectedChecks": audit.get("affectedChecks") or [],
        "run": audit.get("run") or "",
        "gateFile": _gate_file(),
        "note": "离线门控状态；delivery_audit 的审计结论与盘上文件 sha256 共同决定是否可 present。",
    }


def _gate_present(args):
    doc_ref, path, label, snap, revision = _gate_inputs(args)
    if not path or not snap.get("exists"):
        raise sw_com.SwError(
            "DELIVERY_NO_FILE：交付目标还没有落盘文件（doc=%r，path=%r）；先 save/export 并完成 verify_delivery"
            % (doc_ref, path))
    audit = _gate_audit(args, label)
    ev = audit.get("evidence") if isinstance(audit.get("evidence"), dict) else {}
    last_v = ev.get("lastVerify") if isinstance(ev.get("lastVerify"), dict) else {}
    vres = last_v.get("res") if isinstance(last_v.get("res"), dict) else {}
    vpath = str(vres.get("path") or "").strip()
    if vpath and _norm_path(vpath) != _norm_path(path):
        err = sw_com.SwError(
            "DELIVERY_PATH_MISMATCH：审计核验的文件是 %s，与交付目标 %s 不一致；请对目标文件重新 verify_delivery"
            % (vpath, path))
        err.data = {"audit": audit, "path": path}
        raise err
    if not _gate_ready(audit):
        blockers = audit.get("blockers") or []
        brief = "；".join("%s %s" % (b.get("code") or "", b.get("message") or "")
                         for b in blockers[:4] if isinstance(b, dict))
        err = sw_com.SwError(
            "DELIVERY_GATE_BLOCKED：交付门禁未通过（verdict=%s，blockers=%d）%s"
            % (audit.get("verdict") or "?", len(blockers), ("：" + brief) if brief else ""))
        err.data = {
            "audit": audit,
            "path": path,
            "revision": revision,
            "blockers": blockers,
            "warnings": audit.get("warnings") or [],
            "affectedChecks": audit.get("affectedChecks") or [],
        }
        raise err
    key = _gate_key(path, label)
    records = _gate_load()
    rec = records.get(key) if isinstance(records.get(key), dict) else {}
    existing = rec.get("receipt") if isinstance(rec.get("receipt"), dict) else None
    already = bool(
        existing and str(existing.get("revision") or "") == revision
        and str(existing.get("sha256") or "").lower() == str(snap.get("sha256") or "").lower()
    )
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    receipt = {
        "schemaVersion": 1,
        "channel": "delivery_audit.present",
        "doc": label,
        "path": snap["path"],
        "revision": revision,
        "sha256": snap["sha256"],
        "size": snap["size"],
        "mtime": snap["mtime"],
        "presentedAt": (existing or {}).get("presentedAt") if already else now,
        "lastPresentedAt": now,
        "run": audit.get("run") or "",
        "verdict": audit.get("verdict") or "",
        "warnings": audit.get("warnings") or [],
        "blockers": [],
        "scope": audit.get("scope") or {},
        "note": str(args.get("note") or "").strip() or None,
    }
    rec["receipt"] = receipt
    if isinstance(rec.get("defer"), dict) and str(rec["defer"].get("revision") or "") == revision:
        rec.pop("defer", None)
    records[key] = rec
    _gate_save(records)
    return {
        "ok": True,
        "action": "present",
        "state": "presented",
        "alreadyPresented": already,
        "doc": label,
        "path": receipt["path"],
        "revision": revision,
        "revisionShort": revision[:12],
        "receipt": receipt,
        "gateVerdict": audit.get("verdict"),
        "warnings": audit.get("warnings") or [],
        "gateFile": _gate_file(),
        "message": "已通过交付门控并写入回执（%s，sha256=%s）" % (label, receipt["sha256"][:16]),
    }


def _gate_defer(args):
    args = args or {}
    reason = str(args.get("reason") or "").strip()
    if not reason:
        _bad("defer 必须给 reason（为什么当前修订暂不交付）")
    doc_ref, path, label, snap, revision = _gate_inputs(args)
    key = _gate_key(path, label)
    records = _gate_load()
    rec = records.get(key) if isinstance(records.get(key), dict) else {}
    existing = rec.get("receipt") if isinstance(rec.get("receipt"), dict) else None
    if existing and snap.get("exists") and str(existing.get("revision") or "") == revision:
        raise sw_com.SwError(
            "ALREADY_PRESENTED：当前修订已经交付（%s）；如需继续修改，改动并保存生成新修订后再 defer"
            % (existing.get("presentedAt") or "已存在回执"))
    defer = {
        "schemaVersion": 1,
        "doc": label,
        "path": snap.get("path") or path,
        "revision": revision,
        "sha256": snap.get("sha256"),
        "reason": reason,
        "deferredAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    rec["defer"] = defer
    records[key] = rec
    _gate_save(records)
    return {
        "ok": True,
        "action": "defer",
        "state": "deferred",
        "deferred": True,
        "doc": label,
        "path": defer.get("path") or "",
        "revision": revision,
        "revisionShort": revision[:12],
        "reason": reason,
        "defer": defer,
        "gateFile": _gate_file(),
        "message": "已声明当前修订暂不交付（%s）：%s" % (label, reason),
    }


def _artifacts_baseline(args):
    """读取 artifactsBaseline（snapshot() 回包对象，或基线 JSON 路径）；未给返回 None。"""
    raw = args.get("artifactsBaseline")
    path = str(args.get("artifactsBaselinePath") or "").strip()
    if raw in (None, "", False) and not path:
        return None
    if isinstance(raw, str) and not path:
        path = raw.strip()
    if raw in (None, "", False):
        resolved = _norm_path(path)
        if not resolved or not os.path.isfile(resolved):
            _bad("artifactsBaselinePath 指向的基线文件不存在：%s" % path)
        try:
            with io.open(resolved, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception as exc:  # noqa: BLE001
            _bad("读取 artifactsBaseline 失败：%s" % exc)
    if not isinstance(raw, dict):
        _bad("artifactsBaseline 必须是 artifact_ledger.snapshot() 回包对象（或改传 artifactsBaselinePath）")
    return raw


def _artifacts_expected(args):
    rows = args.get("expectedArtifacts")
    if rows in (None, "", False):
        return []
    if isinstance(rows, str):
        return [rows]
    if not isinstance(rows, list):
        _bad("expectedArtifacts 必须是路径字符串数组，元素也可为 {path, kind}")
    return rows


def _apply_artifacts_gate(result, args):
    """T32：可选 artifactsBaseline 让交付审计带上「文件级本轮新鲜度」。

    未传基线时行为完全不变；传了基线才把 artifact_ledger.diff_artifacts 结果写进
    artifacts 字段并追加 artifacts_freshness 检查项：false→ARTIFACT_STALE 阻断（verdict=fail），
    null→ARTIFACT_FRESHNESS_UNKNOWN 告警（verdict 至少 warn），全 true 才 pass。
    """
    baseline = _artifacts_baseline(args)
    if baseline is None:
        return result
    expected = _artifacts_expected(args)
    checks = result.setdefault("checks", [])
    try:
        current = artifact_ledger.snapshot(
            baseline.get("roots") or [],
            extensions=baseline.get("extensions"),
            limit=baseline.get("limit") or artifact_ledger.DEFAULT_LIMIT,
            include_hidden=bool(baseline.get("includeHidden") or baseline.get("include_hidden")),
        )
        diff = artifact_ledger.diff_artifacts(baseline, current, expected)
    except artifact_ledger.ArtifactLedgerError as exc:
        code = getattr(exc, "code", "") or "ARTIFACT_LEDGER_ERROR"
        checks.append({
            "id": "artifacts_freshness", "label": "交付物文件级新鲜度",
            "ok": False, "status": "fail", "expected": None, "actual": None,
            "detail": "%s: %s" % (code, exc), "code": code,
        })
        result.setdefault("blockers", []).append({
            "code": code, "message": "基线/期望清单无法用于新鲜度判定：%s" % exc,
        })
        result["verdict"] = "fail"
        result["artifacts"] = {"ok": False, "error": str(exc), "code": code}
        return result

    verdict = str(diff.get("verdict") or "warn")
    counts = diff.get("counts") or {}
    detail = "expected %d · current %d · stale %d · unknown %d · missing %d（基线 %s）" % (
        counts.get("expected", 0), counts.get("current", 0), counts.get("stale", 0),
        counts.get("unknown", 0), counts.get("missing", 0), diff.get("baseline_state"))
    checks.append({
        "id": "artifacts_freshness", "label": "交付物文件级新鲜度",
        "ok": verdict == "pass", "status": verdict,
        "expected": counts.get("expected", 0), "actual": counts.get("current", 0),
        "detail": detail,
    })
    result["artifacts"] = {
        "verdict": verdict,
        "baselineState": diff.get("baseline_state"),
        "currentComplete": diff.get("current_complete"),
        "counts": counts,
        "blockers": diff.get("blockers") or [],
        "warnings": diff.get("warnings") or [],
        "items": diff.get("artifacts") or [],
    }
    if verdict == "fail":
        result.setdefault("blockers", []).extend(diff.get("blockers") or [])
        result["verdict"] = "fail"
    elif verdict == "warn":
        result.setdefault("warnings", []).extend(diff.get("warnings") or [])
        if result.get("verdict") in (None, "pass"):
            result["verdict"] = "warn"
    return result


@op
def delivery_audit(args):
    """交付审计与证据新鲜度：audit/affected 审查最近或指定 run；retire/unretire 退役；P10 增 status/present/defer 交付门控状态机与回执。

    audit/affected 可选 artifactsBaseline（snapshot() 回包或 artifactsBaselinePath 基线 JSON）
    + expectedArtifacts，附加 T32 文件级本轮新鲜度（false→ARTIFACT_STALE 阻断，null→人工复核）。
    """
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
    # 2027-01-01 已进行优化 fp=1fbbf58d
