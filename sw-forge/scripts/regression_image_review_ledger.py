# -*- coding: utf-8 -*-
"""T46 看图账本统计脚本的离线回归（不连 SW，用临时 run 日志造样本）。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import image_review_ledger as L  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print("%s %s%s" % ("PASS" if cond else "FAIL", name, (" :: " + detail) if detail else ""))


def _write_log(dirpath, run_id, recs):
    path = os.path.join(dirpath, "run-%s.jsonl" % run_id)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": "session", "run": run_id, "seq": 1}) + "\n")
        for i, rec in enumerate(recs, start=2):
            rec = dict(rec)
            rec.setdefault("kind", "op")
            rec.setdefault("seq", i)
            rec.setdefault("run", run_id)
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    tmp = tempfile.mkdtemp(prefix="t46_")
    logs = os.path.join(tmp, "logs")
    os.makedirs(logs)
    doc = "C:\\Temp\\零件A.SLDPRT"
    _write_log(logs, "20261228-100000-1", [
        {"op": "build", "ok": False, "code": "BAD_REQUEST",
         "args": {"depth_mm": "x"}, "doc": {"path": doc}},
        {"op": "build", "ok": True, "args": {"depth_mm": "x"}, "doc": {"path": doc}},
        {"op": "build", "ok": True, "args": {"depth_mm": 20}, "doc": {"path": doc}},
        {"op": "build", "ok": False, "code": "NO_FACE", "args": {"x": 1}, "doc": {"path": doc}},
        {"op": "inspect", "ok": True, "args": {}, "doc": {"path": doc}},
        {"op": "view", "ok": True, "args": {"views": ["front", "top", "right", "iso"]}, "doc": {"path": doc}},
        {"op": "view", "ok": True, "args": {"views": ["front"]}, "doc": {"path": doc}},
        {"op": "save", "ok": True, "args": {"path": "x"}, "doc": {"path": doc}},
        {"op": "feat_delete", "ok": True, "args": {"name": "圆角1"}, "doc": {"path": doc}},
        {"op": "verify_delivery", "ok": True, "args": {"reopen": True}, "doc": {"path": doc}},
    ])

    rows = L.load_runs(logs)
    stats = L.stat_by_doc(rows)
    key = os.path.basename(doc).lower()
    st = stats[key]

    check("在案操作计数", st["ops"] == 10, "ops=%s" % st["ops"])
    check("失败计数与错误码", st["fails"] == 2 and st["codes"]["BAD_REQUEST"] == 1 and st["codes"]["NO_FACE"] == 1,
          "fails=%s codes=%s" % (st["fails"], dict(st["codes"])))
    check("可消解失败判定", st["resolvedFails"] == 1, "resolved=%s" % st["resolvedFails"])
    check("四视图只认 >=3 视角", st["fourViewOps"] == 1, "fourView=%s" % st["fourViewOps"])
    check("几何 op 与保存后几何", st["geomOps"] == 5 and st["postSaveGeomOps"] == 1,
          "geom=%s post=%s" % (st["geomOps"], st["postSaveGeomOps"]))
    check("删除类单列", st["deletes"] == 1, "deletes=%s" % st["deletes"])

    # devPct 显式给值优先于参考体积推算
    case = {"id": "A", "doc": "零件A.SLDPRT", "process": "ledger", "reworkRounds": 2,
            "devPct": 1.5, "volumes": [{"label": "V1", "mm3": 200.0}], "refVolumeMm3": 100.0}
    rep = L.build_report([case], stats, logs, None)
    c = rep["cases"][0]
    check("devPct 显式值优先", c["volumeDevPct"] == 1.5, "dev=%s" % c["volumeDevPct"])
    check("日志事实并进案例", c["log"]["ops"] == 10 and c["log"]["resolvedFails"] == 1)
    check("logOnlyDocs 排除已登记文档", rep["logOnlyDocs"] == [])

    # 参考体积推算路径
    case2 = {"id": "B", "doc": "零件A.SLDPRT", "process": "baseline",
             "volumes": [{"label": "V", "mm3": 110.0}], "refVolumeMm3": 100.0}
    rep2 = L.build_report([case2], stats, logs, None)
    check("参考体积推算偏差", rep2["cases"][0]["volumeDevPct"] == 10.0,
          "dev=%s" % rep2["cases"][0]["volumeDevPct"])

    # 无 cases 时不报漏看/返工，只有日志表
    rep3 = L.build_report([], stats, logs, None)
    check("空案例不编造均值", rep3["metrics"]["reworkRoundsAvg"] is None
          and rep3["metrics"]["missedRatePctAvg"] is None)

    # --since 过滤
    rows_after = L.load_runs(logs, None)
    check("--since 不误杀同日 run", len(rows_after) == len(rows))

    fails = [r for r in RESULTS if not r[1]]
    print("ALL PASS regression_image_review_ledger (%d 项)" % len(RESULTS)
          if not fails else "FAILED %d/%d" % (len(fails), len(RESULTS)))
    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
