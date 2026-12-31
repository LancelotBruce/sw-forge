# -*- coding: utf-8 -*-
"""verify_delivery 跨 run 找回 save/export 回执离线回归（不连 SolidWorks）。

覆盖：
  - 当前 run 命中优先，同 run 取最新一次成功 save；
  - 当前 run 没命中时回落最近历史 run（桥重载/异常终止后的场景）；
  - 多个历史 run 命中时取最新的那个 run；
  - lookback 上限生效，超出范围仍判缺失；
  - 失败 save 跳过，不遮蔽更早的成功回执；
  - 别的文档路径不误命中；
  - 某个历史 run 读失败时跳过，继续往前找。

    python.exe scripts\\regression_verify_receipt_recent_runs.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402

DOC = r"C:\tmp\receipt_lookback_test.SLDPRT"
OTHER = r"C:\tmp\receipt_lookback_other.SLDPRT"


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def save_row(seq, sha, path=DOC, ok=True, op="save"):
    row = {
        "kind": "op",
        "seq": seq,
        "t": "2026-12-26 14:00:%02d" % seq,
        "op": op,
        "ok": ok,
        "args": {"doc": path},
        "res": {
            "path": path,
            "receipt": {
                "local_copy": path,
                "size": 10,
                "mtime": 1,
                "sha256": sha,
            },
        },
    }
    if not ok:
        row["code"] = "SAVE_FAILED"
        row["res"] = {}
    return row


def run_lookup(runs, records_map, lookback=None):
    orig_runs = ops_delivery.recorder.runs
    orig_read = ops_delivery.recorder.read
    orig_lookback = ops_delivery._RECEIPT_LOOKBACK_RUNS
    try:
        ops_delivery.recorder.runs = lambda limit=10: list(runs)[:int(limit)]
        def fake_read(run=""):
            if run not in records_map:
                raise RuntimeError("cannot read run %s" % run)
            return {"run": run, "records": records_map[run]}
        ops_delivery.recorder.read = fake_read
        if lookback is not None:
            ops_delivery._RECEIPT_LOOKBACK_RUNS = lookback
        return ops_delivery._latest_file_receipt(DOC)
    finally:
        ops_delivery.recorder.runs = orig_runs
        ops_delivery.recorder.read = orig_read
        ops_delivery._RECEIPT_LOOKBACK_RUNS = orig_lookback


def test_current_run_latest_save():
    runs = [{"run": "run-new"}, {"run": "run-old"}]
    records = {
        "run-new": [save_row(3, "a" * 64), save_row(5, "b" * 64)],
        "run-old": [save_row(2, "c" * 64)],
    }
    got = run_lookup(runs, records)
    expect(got is not None, "当前 run 有 save 应命中")
    expect(got["run"] == "run-new" and got["seq"] == 5, got)
    expect(got["receipt"]["sha256"] == "b" * 64, got)


def test_fallback_to_previous_run():
    runs = [{"run": "run-new"}, {"run": "run-old"}]
    records = {
        "run-new": [{"kind": "op", "seq": 1, "op": "status", "ok": True, "res": {}}],
        "run-old": [save_row(4, "d" * 64)],
    }
    got = run_lookup(runs, records)
    expect(got is not None, "当前 run 无回执时应回落到上一 run")
    expect(got["run"] == "run-old" and got["seq"] == 4, got)
    expect(got["receipt"]["sha256"] == "d" * 64, got)


def test_newest_previous_run_wins():
    runs = [{"run": "run-new"}, {"run": "run-mid"}, {"run": "run-old"}]
    records = {
        "run-new": [],
        "run-mid": [save_row(4, "e" * 64)],
        "run-old": [save_row(4, "f" * 64)],
    }
    got = run_lookup(runs, records)
    expect(got is not None and got["run"] == "run-mid", got)
    expect(got["receipt"]["sha256"] == "e" * 64, got)


def test_lookback_limit():
    runs = [{"run": "run-new"}, {"run": "run-mid"}, {"run": "run-old"}]
    records = {
        "run-new": [],
        "run-mid": [],
        "run-old": [save_row(4, "9" * 64)],
    }
    expect(run_lookup(runs, records, lookback=2) is None,
           "lookback=2 不应扫到第 3 个 run")
    got = run_lookup(runs, records, lookback=3)
    expect(got is not None and got["run"] == "run-old", got)


def test_failed_save_skipped():
    runs = [{"run": "run-new"}, {"run": "run-old"}]
    records = {
        "run-new": [save_row(6, "1" * 64, ok=False)],
        "run-old": [save_row(4, "2" * 64)],
    }
    got = run_lookup(runs, records)
    expect(got is not None and got["run"] == "run-old", got)
    expect(got["receipt"]["sha256"] == "2" * 64, got)


def test_other_doc_ignored():
    runs = [{"run": "run-new"}, {"run": "run-old"}]
    records = {
        "run-new": [save_row(6, "3" * 64, path=OTHER)],
        "run-old": [save_row(4, "4" * 64, path=OTHER)],
    }
    expect(run_lookup(runs, records) is None, "别的文档回执不应命中")


def test_corrupt_previous_run_skipped():
    runs = [{"run": "run-new"}, {"run": "run-broken"}, {"run": "run-old"}]
    records = {
        "run-new": [],
        "run-old": [save_row(4, "5" * 64)],
    }
    got = run_lookup(runs, records)
    expect(got is not None and got["run"] == "run-old", got)
    expect(got["receipt"]["sha256"] == "5" * 64, got)


def test_wiring():
    src = (ROOT / "packages/core/py/ops_delivery.py").read_text(encoding="utf-8")
    src += (ROOT / "packages/core/py/delivery_verify_impl.py").read_text(encoding="utf-8")
    expect("recorder.runs(limit=limit)" in src, "_latest_file_receipt 未遍历最近 run")
    expect("_RECEIPT_LOOKBACK_RUNS = 10" in src, "缺少跨 run 回看上限")
    expect('"receiptRun": lookup.get("run")' in src, "verify 回执未记录来源 run")


def main():
    test_current_run_latest_save()
    test_fallback_to_previous_run()
    test_newest_previous_run_wins()
    test_lookback_limit()
    test_failed_save_skipped()
    test_other_doc_ignored()
    test_corrupt_previous_run_skipped()
    test_wiring()
    print("PASS regression_verify_receipt_recent_runs: 8 项（当前 run / 历史回落 / 取最新 / 上限 / 失败跳过 / 跨文档 / 断 run 跳过 / 接线）")


if __name__ == "__main__":
    main()