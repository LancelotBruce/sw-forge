# -*- coding: utf-8 -*-
"""T46 看图账本统计：把 run 日志的机读事实与手写案例账本合并，算返工率/漏看率/体积偏差。

纯离线，不连 SolidWorks，不新增 op/工具。口径见 docs/优化清单-规划明细与规范.md §7.2。

用法：
  python scripts/image_review_ledger.py                      # 自动扫 work\\logs\\run-*.jsonl，打印表
  python scripts/image_review_ledger.py --cases <cases.json>  # 合并手写案例账本
  python scripts/image_review_ledger.py --out <report.md> --json <report.json>
  python scripts/image_review_ledger.py --since 2026-12-27    # 只统计之后的 run
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import glob
import json
import os
import re
import sys

SCHEMA = "sw-forge.image-review-ledger.v1"
CASES_SCHEMA = "sw-forge.image-review-cases.v1"

# 只读 op：不改几何，不计入返工口径
READ_ONLY_OPS = {
    "status", "inspect", "mass_properties", "doc_tree", "probe", "measure",
    "list_edges", "list_faces", "view", "capture", "section", "sketch_info",
    "sketch_list", "feature_info", "material", "materials", "driving_dimensions",
    "drawing", "drawing_check", "drawing_review", "drawing_pick", "drawing_dimensions",
    "drawing_annotation", "drawing_referenced_model", "drawing_export", "drawing_scale",
    "verify_delivery", "delivery_audit", "ref_trace", "health", "doctor",
}
# 删除类 op：返工信号
DELETE_OPS = {"feat_delete", "sketch_delete", "doc_delete", "cad_delete"}


def _norm_args(args):
    """去掉与"同一次调用"无关的键，便于判定重试。"""
    if not isinstance(args, dict):
        return ""
    skip = {"doc", "path", "out", "overwrite", "rebind_doc", "run", "note", "reason"}
    keep = {k: v for k, v in args.items() if k not in skip}
    return json.dumps(keep, ensure_ascii=False, sort_keys=True, default=str)


def _is_geom(op):
    if op in READ_ONLY_OPS:
        return False
    return op.startswith(("feat_", "sketch_", "build", "combine", "hole_wizard",
                          "cad_", "plane", "datum_"))


def load_runs(log_dir, since=None):
    """返回 [{run, t, op, ok, code, doc, args, geom}]，按时间排序。"""
    rows = []
    for path in sorted(glob.glob(os.path.join(log_dir, "run-*.jsonl")), key=os.path.getmtime):
        run_id = os.path.basename(path)[4:-6]
        stamp = None
        m = re.match(r"(\d{8})-(\d{6})", run_id)
        if m:
            try:
                stamp = dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
            except ValueError:
                stamp = None
        if since and stamp and stamp < since:
            continue
        for line in open(path, encoding="utf-8", errors="ignore"):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("kind") != "op":
                continue
            doc = ((rec.get("doc") or {}).get("path")) or rec.get("targetDocRef") or ""
            rows.append({
                "run": run_id,
                "seq": rec.get("seq") or 0,
                "t": rec.get("t") or "",
                "op": rec.get("op") or "",
                "ok": rec.get("ok") is True,
                "code": rec.get("code") or "",
                "doc": doc,
                "docKey": os.path.basename(doc).lower() if doc else "",
                "args": rec.get("args") or {},
                "geom": _is_geom(rec.get("op") or ""),
            })
    rows.sort(key=lambda r: (r["run"], r["seq"]))
    return rows


def stat_by_doc(rows):
    """按文档归集：操作数、失败、可消解失败、几何修改、删除、保存后几何、四视图。"""
    per = collections.defaultdict(lambda: {
        "doc": "", "ops": 0, "fails": 0, "resolvedFails": 0, "codes": collections.Counter(),
        "geomOps": 0, "deletes": 0, "postSaveGeomOps": 0, "fourViewOps": 0,
        "verifies": 0, "saves": 0, "lastRun": "",
    })
    for r in rows:
        key = r["docKey"] or "?"
        st = per[key]
        st["doc"] = r["doc"] or st["doc"]
        st["lastRun"] = r["run"]
        st["ops"] += 1
        if r["op"] == "save":
            st["saves"] += 1
        if r["op"] == "verify_delivery":
            st["verifies"] += 1
        if r["geom"]:
            st["geomOps"] += 1
            if st["saves"]:
                st["postSaveGeomOps"] += 1
        if r["op"] in DELETE_OPS:
            st["deletes"] += 1
        if r["op"] == "view":
            views = r["args"].get("views") or []
            if len(set(views)) >= 3:
                st["fourViewOps"] += 1
        if not r["ok"]:
            st["fails"] += 1
            st["codes"][r["code"] or "UNKNOWN"] += 1

    # 可消解失败：同 run 内同 op、同参数后续成功 → 属入参/口径类，预检可拦
    seen_ok = set()
    for r in rows:
        if not r["ok"]:
            continue
        seen_ok.add((r["run"], r["op"], _norm_args(r["args"])))
    for r in rows:
        if r["ok"]:
            continue
        if (r["run"], r["op"], _norm_args(r["args"])) in seen_ok:
            per[r["docKey"] or "?"]["resolvedFails"] += 1
    return per


def build_report(cases, stats, log_dir, since):
    items = []
    # 有手工案例的按案例出行；没有案例的文档只在 extras 里列日志事实
    for case in cases:
        key = str(case.get("doc", "")).lower()
        st = stats.get(key) or {}
        vols = case.get("volumes") or []
        last = vols[-1]["mm3"] if vols else None
        ref = case.get("refVolumeMm3")
        dev = case.get("devPct")
        if dev is None and ref and last:
            dev = (last - ref) / ref * 100.0
        ledger_items = case.get("ledgerItems")
        missed = case.get("missedAfterBuild")
        miss_rate = (missed / ledger_items * 100.0) if ledger_items and missed is not None else None
        fails = st.get("fails")
        item = {
            "id": case.get("id") or key,
            "doc": case.get("doc"),
            "part": case.get("part"),
            "process": case.get("process") or "ledger",
            "reworkRounds": case.get("reworkRounds"),
            "reworkSource": case.get("reworkSource") or ("manual" if case.get("reworkRounds") is not None else "unknown"),
            "volumes": vols,
            "refVolumeMm3": ref,
            "lastVolumeMm3": last,
            "volumeDevPct": None if dev is None else round(dev, 3),
            "ledgerItems": ledger_items,
            "missedAfterBuild": missed,
            "missedRatePct": None if miss_rate is None else round(miss_rate, 1),
            "log": {
                "matched": bool(st),
                "ops": st.get("ops"),
                "fails": fails,
                "failRatePct": (round(fails / st["ops"] * 100.0, 1)
                                if st.get("ops") and fails is not None else None),
                "resolvedFails": st.get("resolvedFails"),
                "avoidableFailPct": (round(st["resolvedFails"] / fails * 100.0, 1)
                                     if fails else None),
                "topCodes": st.get("codes", collections.Counter()).most_common(3),
                "geomOps": st.get("geomOps"),
                "deletes": st.get("deletes"),
                "postSaveGeomOps": st.get("postSaveGeomOps"),
                "fourViewOps": st.get("fourViewOps"),
                "saves": st.get("saves"),
                "verifies": st.get("verifies"),
            },
            "notes": case.get("notes") or "",
        }
        items.append(item)

    matched = {i["doc"].lower() for i in items if i.get("doc")}
    extras = []
    for key, st in sorted(stats.items(), key=lambda kv: -kv[1]["ops"]):
        if key in matched or key == "?":
            continue
        extras.append({
            "doc": st["doc"] or key, "ops": st["ops"], "fails": st["fails"],
            "geomOps": st["geomOps"], "fourViewOps": st["fourViewOps"],
            "verifies": st["verifies"],
        })

    def _agg(field):
        vals = [i[field] for i in items if i.get(field) is not None]
        return round(sum(vals) / len(vals), 2) if vals else None

    baseline = [i for i in items if i["process"] == "baseline"]
    ledgered = [i for i in items if i["process"] != "baseline"]
    return {
        "schema_version": SCHEMA,
        "generatedAt": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "static",
        "logDir": log_dir,
        "since": since.strftime("%Y-%m-%d") if since else None,
        "counts": {
            "cases": len(items),
            "baseline": len(baseline),
            "ledger": len(ledgered),
            "logOnlyDocs": len(extras),
            "runsOps": sum(st["ops"] for st in stats.values()),
        },
        "metrics": {
            "reworkRoundsAvg": _agg("reworkRounds"),
            "reworkRoundsAvgLedger": (round(sum(i["reworkRounds"] for i in ledgered
                                               if i.get("reworkRounds") is not None) /
                                           max(1, sum(1 for i in ledgered
                                                      if i.get("reworkRounds") is not None)), 2)
                                      if any(i.get("reworkRounds") is not None for i in ledgered) else None),
            "missedRatePctAvg": _agg("missedRatePct"),
            "volumeDevPctAvg": _agg("volumeDevPct"),
            "volumeDevAbsPctAvg": (round(sum(abs(i["volumeDevPct"]) for i in items
                                             if i.get("volumeDevPct") is not None) /
                                         max(1, sum(1 for i in items if i.get("volumeDevPct") is not None)), 3)
                                   if any(i.get("volumeDevPct") is not None for i in items) else None),
            "avoidableFailPctAvg": (round(sum(i["log"]["avoidableFailPct"] for i in items
                                              if i["log"].get("avoidableFailPct") is not None) /
                                          max(1, sum(1 for i in items
                                                     if i["log"].get("avoidableFailPct") is not None)), 1)
                                    if any(i["log"].get("avoidableFailPct") is not None for i in items) else None),
        },
        "cases": items,
        "logOnlyDocs": extras,
    }


def _fmt(v, suffix=""):
    if v is None:
        return "—"
    if isinstance(v, float):
        return ("%.3f" % v).rstrip("0").rstrip(".") + suffix
    return str(v) + suffix


def render_markdown(rep):
    out = []
    out.append("# T46 看图账本统计（%s）" % rep["generatedAt"])
    out.append("")
    out.append("口径：返工轮次与漏看为手工账本字段；失败率/可消解失败/四视图来自 run 日志机读。"
               "可消解 = 同 run 内同 op 同参数后续成功，属入参/口径类，预检可拦。")
    out.append("")
    head = ("| 案例 | 流程 | 返工轮 | 终态体积 mm³ | 参考体积 | 体积偏差 | 账本项 | 建后新发现 | "
            "漏看率 | 日志 op | 失败 | 可消解失败 | 四视图 |")
    out.append(head)
    out.append("|" + "---|" * 13)
    for c in rep["cases"]:
        lg = c["log"]
        out.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            c["id"], c["process"], _fmt(c["reworkRounds"]), _fmt(c["lastVolumeMm3"]),
            _fmt(c["refVolumeMm3"]), _fmt(c["volumeDevPct"], "%"),
            _fmt(c["ledgerItems"]), _fmt(c["missedAfterBuild"]), _fmt(c["missedRatePct"], "%"),
            _fmt(lg.get("ops")), _fmt(lg.get("fails")), _fmt(lg.get("avoidableFailPct"), "%"),
            _fmt(lg.get("fourViewOps")),
        ))
    m = rep["metrics"]
    out.append("")
    out.append("汇总：返工轮均值 %s（账本组 %s）· 漏看率均值 %s · 体积偏差均值 %s（绝对值 %s）· 可消解失败占比均值 %s" % (
        _fmt(m["reworkRoundsAvg"]), _fmt(m["reworkRoundsAvgLedger"]), _fmt(m["missedRatePctAvg"], "%"),
        _fmt(m["volumeDevPctAvg"], "%"), _fmt(m["volumeDevAbsPctAvg"], "%"),
        _fmt(m["avoidableFailPctAvg"], "%"),
    ))
    if rep["logOnlyDocs"]:
        out.append("")
        out.append("## 只有日志、未登记账本的文档（不参与漏看/返工均值）")
        out.append("")
        out.append("| 文档 | op | 失败 | 几何修改 | 四视图 | verify |")
        out.append("|---|---|---|---|---|---|")
        for d in rep["logOnlyDocs"][:20]:
            out.append("| %s | %s | %s | %s | %s | %s |" % (
                d["doc"], d["ops"], d["fails"], d["geomOps"], d["fourViewOps"], d["verifies"]))
    out.append("")
    return "\n".join(out)


def default_work_dir():
    """优先级：SW_FORGE_WORK → C:/Temp/sw-forge/work → %LOCALAPPDATA%/sw-forge/work。"""
    for cand in (os.environ.get("SW_FORGE_WORK"), r"C:\Temp\sw-forge\work",
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "sw-forge", "work")):
        if cand and os.path.isdir(os.path.join(cand, "logs")):
            return cand
    return r"C:\Temp\sw-forge\work"


def main(argv=None):
    ap = argparse.ArgumentParser(description="T46 看图账本统计（离线）")
    ap.add_argument("--logs", default=os.path.join(default_work_dir(), "logs"))
    ap.add_argument("--cases", default=None)
    ap.add_argument("--since", default=None, help="YYYY-MM-DD，只统计该日及之后的 run")
    ap.add_argument("--out", default=None)
    ap.add_argument("--json", dest="json_out", default=None)
    args = ap.parse_args(argv)

    since = None
    if args.since:
        since = dt.datetime.strptime(args.since, "%Y-%m-%d")
    cases = []
    if args.cases:
        doc = json.load(open(args.cases, encoding="utf-8"))
        if doc.get("schema_version") != CASES_SCHEMA:
            print("BAD_CASES_SCHEMA：期望 %s，实际 %s" % (CASES_SCHEMA, doc.get("schema_version")))
            return 2
        cases = doc.get("cases") or []

    rows = load_runs(args.logs, since)
    stats = stat_by_doc(rows)
    rep = build_report(cases, stats, args.logs, since)

    md = render_markdown(rep)
    print(md)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(rep, fh, ensure_ascii=False, indent=2)
        print("\n报告已写入：%s" % args.json_out)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(md + "\n")
        print("表格已写入：%s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
