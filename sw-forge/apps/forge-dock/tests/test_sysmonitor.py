# -*- coding: utf-8 -*-
"""开发者模式 12 小时资源监测（sysmonitor + 日志事件设备状态）离线回归。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[3]
APPS = ROOT / "apps" / "forge-dock"
if str(APPS) not in sys.path:
    sys.path.insert(0, str(APPS))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import actions as action_log  # noqa: E402
import main as dockmain  # noqa: E402
import monitor as log_monitor  # noqa: E402
import sysmonitor  # noqa: E402

APP = QApplication.instance() or QApplication([])


def _snap(t="2027-01-01 07:00:00", ts=1000.0, mem=307.3, private=611.8,
          cpu=5.0, cores=1.0, running=True, avail=12000.0, total=32000.0,
          dev_cpu=20.0):
    return {
        "t": t, "ts": ts,
        "sw": {
            "running": running, "pid": 42088 if running else 0,
            "pids": [42088] if running else [], "processCount": 1 if running else 0,
            "memMB": mem if running else 0.0,
            "privateMB": private if running else 0.0,
            "cpuPct": cpu if running else None,
            "cores": cores if running else None,
        },
        "device": {
            "cpuPct": dev_cpu, "memTotalMB": total, "memAvailMB": avail,
            "memUsedPct": round(100.0 * (1.0 - avail / total), 1), "logicalCpus": 20,
        },
    }


def test_sample_summary_export_and_rolling_prune():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / sysmonitor.STORAGE_FILENAME
        state = {"now": 1_800_000_000.0, "i": 0}
        values = [(300.0, 10.0), (600.0, 30.0), (400.0, 20.0)]

        def collector():
            i = min(state["i"], len(values) - 1)
            mem, cpu = values[i]
            state["i"] += 1
            return _snap(mem=mem, cpu=cpu, private=mem + 100, cores=cpu / 10.0)

        mon = sysmonitor.SystemMonitor(
            path, window_hours=12.0, interval_sec=2.0,
            collector=collector, now_fn=lambda: state["now"])
        for _ in range(3):
            state["now"] += 2.0
            row = mon.sample()
            assert row["sw"]["running"] is True
        assert len(mon.history()) == 3
        summary = mon.summary()
        assert summary["count"] == 3, summary
        assert summary["peakMemMB"] == 600.0, summary
        assert summary["peakCpuPct"] == 30.0, summary
        assert summary["avgCpuPct"] == 20.0, summary
        assert summary["runningCount"] == 3

        bundle = sysmonitor.format_device_brief(mon.history()[-1])
        # 主指标是私有提交内存（500 MB），不再用可能被修剪的工作集（400 MB）。
        assert "SW 500 MB" in bundle and "CPU 20.0%" in bundle, bundle
        full = sysmonitor.format_device_summary(mon.history()[-1])
        assert "SW 运行中" in full and "整机 CPU" in full, full

        csv_path = mon.export_csv(Path(td) / "out.csv")
        text = Path(csv_path).read_text(encoding="utf-8-sig")
        assert "SW内存MB" in text and len(text.strip().splitlines()) == 4, text

        # 跨过 12 小时窗口：旧样本应从内存和回读里滚掉。
        state["now"] += 13 * 3600.0
        state["i"] = 0
        mon.sample()
        rows = mon.history()
        assert len(rows) == 1, len(rows)
        mon2 = sysmonitor.SystemMonitor(
            path, window_hours=12.0, interval_sec=2.0,
            collector=collector, now_fn=lambda: state["now"])
        assert mon2.load() == 1
        assert len(mon2.history()) == 1
        mon2.clear()
        assert len(mon2.history()) == 0
        assert path.read_text(encoding="utf-8") == ""


def test_real_windows_collector_smoke():
    with tempfile.TemporaryDirectory() as td:
        mon = sysmonitor.SystemMonitor(Path(td) / "real.jsonl")
        first = mon.sample()
        assert isinstance(first.get("sw"), dict)
        assert "running" in first["sw"]
        assert isinstance(first.get("device"), dict)
        assert first["device"].get("memTotalMB", 0) > 0
        assert first["device"].get("logicalCpus", 0) >= 1
        time.sleep(0.12)
        second = mon.sample()
        assert second["device"].get("cpuPct") is not None
        if second["sw"].get("running"):
            assert second["sw"].get("memMB", 0) > 0
            assert second["sw"].get("cpuPct") is not None


def test_log_monitor_device_snapshots_only_new_events():
    mon = log_monitor.LogMonitor(max_events=20)
    snap = _snap()
    mon.set_device_provider(lambda: snap)
    ev = mon._make_event("sw_op", level="info", kind="op", text="op inspect 成功", new=True)
    assert isinstance(ev.get("device"), dict), ev
    assert "设备 SW 612 MB" in ev.get("text", ""), ev.get("text")
    assert ev.get("deviceBrief")

    old = mon._make_event("sw_op", level="info", kind="op", text="旧日志", new=False)
    assert "device" not in old, old

    mon.set_device_provider(None)
    plain = mon._make_event("sw_op", level="info", kind="op", text="op inspect 成功", new=True)
    assert "device" not in plain and "设备 " not in plain.get("text", ""), plain


def test_action_stream_pairs_start_and_return_device_state():
    d1 = _snap(t="2027-01-01 07:00:00", ts=100.0, mem=300.0, private=400.0, cpu=5.0)
    d2 = _snap(t="2027-01-01 07:00:02", ts=102.0, mem=420.0, private=520.0, cpu=8.0)
    events = [
        {"seq": 1, "source": "sw_event", "t": "2027-01-01 07:00:00", "ts": 100.0,
         "level": "info", "kind": "job_submit", "op": "inspect", "device": d1,
         "raw": json.dumps({"t": "2027-01-01 07:00:00.000", "op": "inspect",
                            "job": "j1", "timeout": 30})},
        {"seq": 2, "source": "sw_event", "t": "2027-01-01 07:00:02", "ts": 102.0,
         "level": "info", "kind": "job_end", "op": "inspect", "device": d2,
         "raw": json.dumps({"t": "2027-01-01 07:00:02.000", "op": "inspect",
                            "job": "j1", "ok": True, "ms": 2000})},
        {"seq": 3, "source": "sw_op", "t": "2027-01-01 07:00:02", "ts": 102.0,
         "level": "info", "kind": "op", "op": "inspect", "device": d2,
         "raw": json.dumps({"kind": "op", "t": "2027-01-01 07:00:02.000",
                            "op": "inspect", "ok": True, "ms": 2000,
                            "args": {}, "res": {}})},
    ]
    acts, _un = action_log.translate_events_with_meta(events)
    assert len(acts) == 1, acts
    act = acts[0]
    assert act.get("action") == "inspect", act
    assert (act.get("deviceStart") or {}).get("sw", {}).get("privateMB") == 400.0, act
    assert (act.get("deviceEnd") or {}).get("sw", {}).get("privateMB") == 520.0, act
    brief = dockmain._format_action_device_brief(act)
    assert "400MB→520MB" in brief and "5.0%→8.0%" in brief, brief
    detail = dockmain.ForgeDockWindow._action_detail_text(act)
    assert "开始：" in detail and "返回：" in detail, detail
    lines = dockmain.ForgeDockWindow._log_event_detail_text(events[1])
    assert any("设备状态" in line and "SW 运行中" in line for line in lines), lines


def test_chart_paint_smoke():
    chart = dockmain.SysResourceChart()
    chart.resize(720, 300)
    now = time.time()
    chart.set_samples([
        _snap(t="", ts=now - 20.0, mem=300.0, private=500.0, cpu=2.0),
        _snap(t="", ts=now - 10.0, mem=23.7, private=611.8, cpu=12.0),
        _snap(t="", ts=now - 1.0, mem=450.0, cpu=6.0),
    ])
    pix = QPixmap(720, 300)
    pix.fill(Qt.black)
    chart.render(pix)
    assert not pix.isNull()


def test_private_memory_primary_with_mem_fallback():
    full = sysmonitor.format_device_summary(_snap(mem=23.7, private=611.8))
    assert "私有内存 611.8 MB" in full and "工作集 23.7 MB" in full, full
    brief = sysmonitor.format_device_brief(_snap(mem=23.7, private=611.8))
    assert "SW 612 MB" in brief, brief
    # 老样本没有 privateMB 时回退到 memMB，不丢显示。
    legacy = _snap(mem=307.3)
    legacy["sw"].pop("privateMB", None)
    assert "SW 307 MB" in sysmonitor.format_device_brief(legacy)
    act = {"deviceEnd": legacy}
    assert dockmain._format_action_device_brief(act).startswith("SW 307MB"), act


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("ALL PASS", len(tests))
