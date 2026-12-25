# -*- coding: utf-8 -*-
"""T15 逐特征重放对比与验收门（测试/夹具侧独立脚本）。

读入 template_facts(JSON) 与 replay_facts(JSON)，输出：
  - 体积/面积/bbox 差值、面/边差、草图数差；
  - L1（几何与结构粗验收）与 L2（细节复刻验收）逐项结论；
  - 可落盘的 JSON 报告。

不接入默认 op 体系；常规建模调用不加载本脚本。

用法：
  python scripts/replay_compare.py --template t.json --replay r.json --out report.json
  python scripts/replay_compare.py ... --require-l2
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

_THIS = Path(__file__).resolve()
if str(_THIS.parent) not in sys.path:
    sys.path.insert(0, str(_THIS.parent))
from replay_sync import hash_file  # noqa: E402

DEFAULT_THRESHOLDS = {
    "bbox_mm": 2.0,
    "volume_pct": 2.0,
    "area_pct": 2.0,
    "face_deviation_mm": 0.2,
    "overshoot_mm": 0.05,
    "key_dimension_mm": 0.2,
}


def _num(v):
    try:
        return float(v)
    except Exception:  # noqa: BLE001
        return None


def _check(checks, layer, cid, label, status, actual=None, expected=None,
           tolerance=None, detail=""):
    checks.append({
        "id": cid, "layer": layer, "label": label, "status": status,
        "actual": actual, "expected": expected, "tolerance": tolerance,
        "detail": detail,
    })


def _count_layer(checks, layer):
    sub = [c for c in checks if c["layer"] == layer]
    return {
        "pass": sum(1 for c in sub if c["status"] == "pass"),
        "fail": sum(1 for c in sub if c["status"] == "fail"),
        "unverified": sum(1 for c in sub if c["status"] == "unverified"),
        "total": len(sub),
    }


def compare_facts(template, replay, thresholds=None, confirmed_face_merge=False,
                  confirmed_edge_merge=False):
    """核心对比函数；纯离线，不改任何文档或输入文件。"""
    th = dict(DEFAULT_THRESHOLDS)
    if thresholds:
        th.update({k: v for k, v in thresholds.items() if v is not None})
    tdoc = template.get("doc") or {}
    rdoc = replay.get("doc") or {}
    tstr = template.get("structure") or {}
    rstr = replay.get("structure") or {}
    tl2 = template.get("l2") or {}
    rl2 = replay.get("l2") or {}
    checks = []

    # ---------- L1：单一实体/无坏文件夹/主特征序列/bbox/体积/面积/模板未改 ----------
    tsol = int(tdoc.get("solids", -1)) if tdoc.get("solids") is not None else None
    rsol = int(rdoc.get("solids", -1)) if rdoc.get("solids") is not None else None
    if tsol is None or rsol is None:
        _check(checks, "L1", "solid_count", "单一实体", "unverified", rsol, tsol)
    elif tsol == 1 and rsol == 1:
        _check(checks, "L1", "solid_count", "单一实体", "pass", rsol, 1)
    else:
        _check(checks, "L1", "solid_count", "单一实体", "fail", rsol, 1,
               detail="模板实体数=%s、重放实体数=%s，要求均为 1" % (tsol, rsol))

    tsurf, rsurf = tdoc.get("surface_bodies"), rdoc.get("surface_bodies")
    if tsurf is None or rsurf is None:
        _check(checks, "L1", "surface_bodies", "无残留曲面体", "unverified", rsurf, tsurf)
    elif int(tsurf) == 0 and int(rsurf) == 0:
        _check(checks, "L1", "surface_bodies", "无残留曲面体", "pass", rsurf, 0)
    else:
        _check(checks, "L1", "surface_bodies", "无残留曲面体", "fail", rsurf, 0,
               detail="模板曲面体=%s、重放曲面体=%s" % (tsurf, rsurf))

    rb = rdoc.get("rebuild_ok")
    if rb is None:
        _check(checks, "L1", "rebuild_ok", "重建通过", "unverified", rb, True)
    elif rb is True:
        _check(checks, "L1", "rebuild_ok", "重建通过", "pass", True, True)
    else:
        _check(checks, "L1", "rebuild_ok", "重建通过", "fail", rb, True)

    bad = rdoc.get("bad_folders")
    if bad is None:
        _check(checks, "L1", "no_bad_folders", "无派生/文件夹残留", "unverified",
               bad, [])
    elif len(bad) == 0:
        _check(checks, "L1", "no_bad_folders", "无派生/文件夹残留", "pass", [], [])
    else:
        _check(checks, "L1", "no_bad_folders", "无派生/文件夹残留", "fail",
               bad, [], detail="发现残留文件夹: %s" % bad)

    extra_docs = rdoc.get("extra_docs")
    if extra_docs is None:
        _check(checks, "L1", "no_extra_docs", "无多余打开文档", "unverified",
               extra_docs, [])
    elif len(extra_docs) == 0:
        _check(checks, "L1", "no_extra_docs", "无多余打开文档", "pass", [], [])
    else:
        _check(checks, "L1", "no_extra_docs", "无多余打开文档", "fail",
               extra_docs, [], detail="关闭/清理其他打开文档后再验收")

    ttypes = tstr.get("major_feature_types")
    rtypes = rstr.get("major_feature_types")
    if ttypes is None or rtypes is None:
        _check(checks, "L1", "major_feature_types", "主特征类型序列一致",
               "unverified", rtypes, ttypes)
    elif list(ttypes) == list(rtypes):
        _check(checks, "L1", "major_feature_types", "主特征类型序列一致",
               "pass", rtypes, ttypes)
    else:
        _check(checks, "L1", "major_feature_types", "主特征类型序列一致",
               "fail", rtypes, ttypes,
               detail="模板=%s；重放=%s" % (ttypes, rtypes))

    tbox = tdoc.get("bbox_mm") or {}
    rbox = rdoc.get("bbox_mm") or {}
    tmin, tmax = tbox.get("min"), tbox.get("max")
    rmin, rmax = rbox.get("min"), rbox.get("max")
    bbox_delta = None
    bbox_size_delta = None
    if tmin and tmax and rmin and rmax and len(tmin) == 3 and len(rmax) == 3:
        bbox_delta = [round(float(rmin[i]) - float(tmin[i]), 4) for i in range(3)] + \
                     [round(float(rmax[i]) - float(tmax[i]), 4) for i in range(3)]
        tsize = tbox.get("size") or [float(tmax[i]) - float(tmin[i]) for i in range(3)]
        rsize = rbox.get("size") or [float(rmax[i]) - float(rmin[i]) for i in range(3)]
        bbox_size_delta = [round(float(rsize[i]) - float(tsize[i]), 4) for i in range(3)]
        max_delta = max(abs(x) for x in bbox_delta)
        tol = float(th["bbox_mm"])
        _check(checks, "L1", "bbox_max_abs_delta_mm", "bbox 六边界最大偏差",
               "pass" if max_delta <= tol else "fail", round(max_delta, 4), tol,
               tol, "六边界差值(min3+max3)=%s；尺寸差=%s" % (bbox_delta, bbox_size_delta))
    else:
        _check(checks, "L1", "bbox_max_abs_delta_mm", "bbox 六边界最大偏差",
               "unverified", None, th["bbox_mm"], th["bbox_mm"])

    tvol, rvol = _num(tdoc.get("volume_mm3")), _num(rdoc.get("volume_mm3"))
    vol_delta = vol_pct = None
    if tvol is not None and rvol is not None and abs(tvol) > 1e-9:
        vol_delta = round(rvol - tvol, 3)
        vol_pct = round(abs(vol_delta) / abs(tvol) * 100.0, 4)
        tol = float(th["volume_pct"])
        _check(checks, "L1", "volume_pct", "体积相对误差",
               "pass" if vol_pct <= tol else "fail", vol_pct, tol, tol,
               "模板=%.3f，重放=%.3f，差=%.3f mm^3" % (tvol, rvol, vol_delta))
    else:
        _check(checks, "L1", "volume_pct", "体积相对误差", "unverified",
               rvol, tvol, th["volume_pct"])

    tarea, rarea = _num(tdoc.get("area_mm2")), _num(rdoc.get("area_mm2"))
    area_delta = area_pct = None
    if tarea is not None and rarea is not None and abs(tarea) > 1e-9:
        area_delta = round(rarea - tarea, 3)
        area_pct = round(abs(area_delta) / abs(tarea) * 100.0, 4)
        tol = float(th["area_pct"])
        _check(checks, "L1", "area_pct", "面积相对误差",
               "pass" if area_pct <= tol else "fail", area_pct, tol, tol,
               "模板=%.3f，重放=%.3f，差=%.3f mm^2" % (tarea, rarea, area_delta))
    else:
        _check(checks, "L1", "area_pct", "面积相对误差", "unverified",
               rarea, tarea, th["area_pct"])

    tsrc = template.get("source") or {}
    expected_sha = tsrc.get("sha256")
    actual_sha = replay.get("template_source_sha256")
    if not actual_sha:
        tpath = tsrc.get("path")
        if tpath and os.path.isfile(str(tpath)):
            actual_sha = hash_file(tpath)
    if not expected_sha or not actual_sha:
        _check(checks, "L1", "template_source_unchanged", "模板源文件未改动",
               "unverified", actual_sha, expected_sha)
    elif str(actual_sha).lower() == str(expected_sha).lower():
        _check(checks, "L1", "template_source_unchanged", "模板源文件未改动",
               "pass", actual_sha, expected_sha)
    else:
        _check(checks, "L1", "template_source_unchanged", "模板源文件未改动",
               "fail", actual_sha, expected_sha,
               detail="原模板文件哈希与探测时不一致，可能被覆盖/保存过")

    # ---------- L2：面/边/草图数/约束/尺寸/关键面偏差/中间外鼓 ----------
    tfaces, rfaces = tdoc.get("faces"), rdoc.get("faces")
    faces_delta = (int(rfaces) - int(tfaces)) if (tfaces is not None and rfaces is not None) else None
    if tfaces is None or rfaces is None:
        _check(checks, "L2", "faces_equal", "面数 1:1（或已确认合并映射）",
               "unverified", rfaces, tfaces)
    elif faces_delta == 0:
        _check(checks, "L2", "faces_equal", "面数 1:1（或已确认合并映射）",
               "pass", rfaces, tfaces)
    elif confirmed_face_merge and rstr.get("face_merge_map_valid") is True:
        _check(checks, "L2", "faces_equal", "面数 1:1（或已确认合并映射）",
               "pass", rfaces, tfaces, detail="已确认的合并映射生效")
    else:
        _check(checks, "L2", "faces_equal", "面数 1:1（或已确认合并映射）",
               "fail", rfaces, tfaces, detail="比模板 %+d 个面" % faces_delta)

    tedges, redges = tdoc.get("edges"), rdoc.get("edges")
    edges_delta = (int(redges) - int(tedges)) if (tedges is not None and redges is not None) else None
    if tedges is None or redges is None:
        _check(checks, "L2", "edges_equal", "边数 1:1（或已确认合并映射）",
               "unverified", redges, tedges)
    elif edges_delta == 0:
        _check(checks, "L2", "edges_equal", "边数 1:1（或已确认合并映射）",
               "pass", redges, tedges)
    elif confirmed_edge_merge and rstr.get("edge_merge_map_valid") is True:
        _check(checks, "L2", "edges_equal", "边数 1:1（或已确认合并映射）",
               "pass", redges, tedges, detail="已确认的合并映射生效")
    else:
        _check(checks, "L2", "edges_equal", "边数 1:1（或已确认合并映射）",
               "fail", redges, tedges, detail="比模板 %+d 条边" % edges_delta)

    fdev = _num(rl2.get("max_face_deviation_mm"))
    fdev_tol = float(th["face_deviation_mm"])
    if fdev is None:
        _check(checks, "L2", "max_face_deviation_mm", "关键面最大偏差",
               "unverified", None, fdev_tol, fdev_tol,
               "尚未提供面级偏差采样，不能算 L2 通过")
    else:
        _check(checks, "L2", "max_face_deviation_mm", "关键面最大偏差",
               "pass" if fdev <= fdev_tol else "fail", fdev, fdev_tol, fdev_tol)

    tsketches, rsketches = tstr.get("sketch_count"), rstr.get("sketch_count")
    if tsketches is None or rsketches is None:
        _check(checks, "L2", "sketch_count", "草图数量一致",
               "unverified", rsketches, tsketches)
    elif int(tsketches) == int(rsketches):
        _check(checks, "L2", "sketch_count", "草图数量一致",
               "pass", rsketches, tsketches)
    else:
        _check(checks, "L2", "sketch_count", "草图数量一致",
               "fail", rsketches, tsketches,
               detail="比模板 %+d 个草图" % (int(rsketches) - int(tsketches)))

    for key, label in (("constraint_count", "草图约束数量一致"),
                       ("driven_dimension_count", "驱动尺寸数量一致")):
        tv, rv = tl2.get(key), rl2.get(key)
        if tv is None or rv is None:
            _check(checks, "L2", key, label, "unverified", rv, tv,
                   detail="未采集到模板或重放的该项数据")
        elif int(tv) == int(rv):
            _check(checks, "L2", key, label, "pass", rv, tv)
        else:
            _check(checks, "L2", key, label, "fail", rv, tv)

    overshoot = _num(rl2.get("intermediate_overshoot_mm"))
    otol = float(th["overshoot_mm"])
    if overshoot is None:
        _check(checks, "L2", "intermediate_overshoot_mm", "中间曲面无外鼓",
               "unverified", None, otol, otol,
               "尚未提供中间面外鼓量，不能算 L2 通过")
    else:
        _check(checks, "L2", "intermediate_overshoot_mm", "中间曲面无外鼓",
               "pass" if overshoot <= otol else "fail", overshoot, otol, otol)

    tkeys = tl2.get("key_dimensions") or {}
    if tkeys:
        rkeys = rl2.get("key_dimensions") or {}
        ktol = float(th["key_dimension_mm"])
        worst = None
        missing = []
        for k, tv in tkeys.items():
            if k not in rkeys or _num(rkeys.get(k)) is None or _num(tv) is None:
                missing.append(k)
                continue
            diff = abs(_num(rkeys[k]) - _num(tv))
            worst = diff if worst is None else max(worst, diff)
        if missing or worst is None:
            _check(checks, "L2", "key_dimensions", "关键驱动尺寸一致",
                   "unverified", rkeys, tkeys, ktol,
                   "缺少关键尺寸: %s" % (missing or list(tkeys)))
        else:
            _check(checks, "L2", "key_dimensions", "关键驱动尺寸一致",
                   "pass" if worst <= ktol else "fail", round(worst, 4), ktol, ktol)

    s1 = _count_layer(checks, "L1")
    s2 = _count_layer(checks, "L2")
    l1_pass = s1["fail"] == 0 and s1["unverified"] == 0 and s1["total"] > 0
    l2_pass = s2["fail"] == 0 and s2["unverified"] == 0 and s2["total"] > 0
    verdict = {
        "L1": "PASS" if l1_pass else "FAIL",
        "L2": "PASS" if l2_pass else "FAIL",
        "overall": "PASS" if (l1_pass and l2_pass) else "FAIL",
    }
    report = {
        "schema_version": 1,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "template_name": template.get("name") or "",
        "replay_name": replay.get("name") or "",
        "thresholds": th,
        "verdict": verdict,
        "summary": {"L1": s1, "L2": s2},
        "deltas": {
            "bbox_min_max_delta_mm": bbox_delta,
            "bbox_size_delta_mm": bbox_size_delta,
            "volume_delta_mm3": vol_delta,
            "volume_pct": vol_pct,
            "area_delta_mm2": area_delta,
            "area_pct": area_pct,
            "faces_delta": faces_delta,
            "edges_delta": edges_delta,
            "sketches_delta": (int(rsketches) - int(tsketches))
                              if (tsketches is not None and rsketches is not None) else None,
        },
        "checks": checks,
    }
    return report


def summarize_sync_events(sync_events):
    """汇总 T17 rebuild_sync 日志，供联合报告与 A/B 对比使用。"""
    events = [e for e in (sync_events or []) if isinstance(e, dict)]
    elapsed = [int(e.get("elapsed_ms") or 0) for e in events]
    waits = [e.get("wait_ms") for e in events if e.get("wait_ms") is not None]
    slowest = None
    if events:
        idx = max(range(len(events)), key=lambda i: elapsed[i])
        slowest = {"step_id": events[idx].get("step_id", ""),
                   "elapsed_ms": elapsed[idx]}
    steps = []
    for e, ms in zip(events, elapsed):
        steps.append({
            "step_id": e.get("step_id", ""),
            "expected_type": e.get("expected_type"),
            "elapsed_ms": ms,
            "wait_ms": e.get("wait_ms"),
            "polls": int(e.get("polls") or 0),
            "tree_scanned": bool(e.get("tree_scanned")),
        })
    return {
        "sync_count": len(events),
        "sync_total_ms": sum(elapsed),
        "sync_wait_ms": sum(int(w) for w in waits) if waits else 0,
        "poll_total": sum(s["polls"] for s in steps),
        "tree_scans": sum(1 for s in steps if s["tree_scanned"]),
        "slowest_step": slowest,
        "steps": steps,
    }


def build_replay_report(template, replay, sync_events=None, checkpoint=None,
                        elapsed_s=None, wait_mode=None, thresholds=None,
                        confirmed_face_merge=False, confirmed_edge_merge=False,
                        extra=None):
    """把 T15 对比结论与 T17 同步/检查点执行信息合成一份联合报告。"""
    report = compare_facts(
        template, replay, thresholds=thresholds,
        confirmed_face_merge=confirmed_face_merge,
        confirmed_edge_merge=confirmed_edge_merge)
    if hasattr(checkpoint, "resume_info"):
        checkpoint = checkpoint.resume_info()
    execution = summarize_sync_events(sync_events)
    execution.update({
        "wait_mode": wait_mode,
        "elapsed_s": elapsed_s,
        "checkpoint": checkpoint or {},
    })
    if extra:
        execution["extra"] = dict(extra)
    report["execution"] = execution
    return report


def write_report(path, report):
    """原子写联合报告，避免中途失败留下半截 JSON。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))
    return str(path)


def _print_report(report):
    print("L1=%s  L2=%s  overall=%s" % (
        report["verdict"]["L1"], report["verdict"]["L2"], report["verdict"]["overall"]))
    d = report["deltas"]
    print("差值: bbox六边界=%s mm | 尺寸=%s mm | 体积=%s (%s%%) | 面积=%s (%s%%) | 面=%+d | 边=%+d | 草图=%+d" % (
        d.get("bbox_min_max_delta_mm"), d.get("bbox_size_delta_mm"),
        d.get("volume_delta_mm3"), d.get("volume_pct"),
        d.get("area_delta_mm2"), d.get("area_pct"),
        d.get("faces_delta") or 0, d.get("edges_delta") or 0, d.get("sketches_delta") or 0))
    for c in report["checks"]:
        if c["status"] != "pass":
            print("  [%s] %s %s: actual=%s expected=%s %s" % (
                c["status"].upper(), c["layer"], c["label"], c["actual"],
                c["expected"], c.get("detail") or ""))


def main(argv=None):
    ap = argparse.ArgumentParser(description="T15 逐特征重放对比与验收门")
    ap.add_argument("--template", required=True, help="template_facts JSON")
    ap.add_argument("--replay", required=True, help="replay_facts JSON")
    ap.add_argument("--out", default="", help="输出报告 JSON 路径")
    ap.add_argument("--require-l2", action="store_true", help="L2 不过也返回非零")
    ap.add_argument("--confirmed-face-merge", action="store_true")
    ap.add_argument("--confirmed-edge-merge", action="store_true")
    ap.add_argument("--bbox-mm", type=float, default=None)
    ap.add_argument("--volume-pct", type=float, default=None)
    ap.add_argument("--area-pct", type=float, default=None)
    ap.add_argument("--face-dev-mm", type=float, default=None)
    ap.add_argument("--overshoot-mm", type=float, default=None)
    ap.add_argument("--key-dim-mm", type=float, default=None)
    ap.add_argument("--sync-log", default="", help="T17 同步日志 JSON（对象数组，或含 sync 数组的对象）")
    ap.add_argument("--checkpoint", default="", help="T17 检查点 resume_info JSON")
    ap.add_argument("--elapsed-s", type=float, default=None, help="重放总耗时（秒）")
    ap.add_argument("--wait-mode", default="", help="等待模式标签，如 sync / legacy")
    args = ap.parse_args(argv)
    template = json.loads(Path(args.template).read_text(encoding="utf-8-sig"))
    replay = json.loads(Path(args.replay).read_text(encoding="utf-8-sig"))
    thresholds = {
        "bbox_mm": args.bbox_mm, "volume_pct": args.volume_pct,
        "area_pct": args.area_pct, "face_deviation_mm": args.face_dev_mm,
        "overshoot_mm": args.overshoot_mm, "key_dimension_mm": args.key_dim_mm,
    }
    if args.sync_log or args.checkpoint or args.elapsed_s is not None or args.wait_mode:
        sync_events = []
        if args.sync_log:
            raw = json.loads(Path(args.sync_log).read_text(encoding="utf-8-sig"))
            sync_events = raw.get("sync", []) if isinstance(raw, dict) else raw
        checkpoint = {}
        if args.checkpoint:
            checkpoint = json.loads(Path(args.checkpoint).read_text(encoding="utf-8-sig"))
        report = build_replay_report(
            template, replay, sync_events=sync_events, checkpoint=checkpoint,
            elapsed_s=args.elapsed_s, wait_mode=args.wait_mode or None,
            thresholds=thresholds,
            confirmed_face_merge=args.confirmed_face_merge,
            confirmed_edge_merge=args.confirmed_edge_merge)
    else:
        report = compare_facts(template, replay, thresholds=thresholds,
                               confirmed_face_merge=args.confirmed_face_merge,
                               confirmed_edge_merge=args.confirmed_edge_merge)
    if args.out:
        write_report(args.out, report)
    _print_report(report)
    ok = report["verdict"]["L1"] == "PASS"
    if args.require_l2:
        ok = ok and report["verdict"]["L2"] == "PASS"
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())