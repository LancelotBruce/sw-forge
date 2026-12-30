# -*- coding: utf-8 -*-
"""ForgeDock 特征树桥接忙/失败态与重试退避回归。

背景：SolidWorks 已打开 STL 零件，但桥接被另一次 capture 占用时，doc_tree
会返回 BUSY。此时不能把“未打开零件”当成当前状态，也不能每 150ms 连发重试。
不连 SolidWorks，默认 offscreen 运行。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[3]
APPS = ROOT / "apps" / "forge-dock"
if str(APPS) not in sys.path:
    sys.path.insert(0, str(APPS))

from PySide6.QtWidgets import QApplication  # noqa: E402

import main as dockmain  # noqa: E402

APP = QApplication.instance() or QApplication([])


class FakeLabel:
    def __init__(self, text=""):
        self._text = text

    def text(self):
        return self._text

    def setText(self, text):
        self._text = str(text)


class FakeTree:
    def __init__(self):
        self.cleared = 0

    def blockSignals(self, _flag):
        pass

    def clear(self):
        self.cleared += 1


class FakeTimer:
    def __init__(self):
        self.started_ms = None
        self.active = False
        self.starts = 0
        self.stops = 0

    def start(self, ms):
        self.started_ms = int(ms)
        self.active = True
        self.starts += 1

    def stop(self):
        self.stops += 1
        self.active = False

    def isActive(self):
        return self.active


def _stub(title="未打开零件", data=None):
    obj = dockmain.ForgeDockWindow.__new__(dockmain.ForgeDockWindow)
    obj.ft_title = FakeLabel(title)
    obj.ft_sub = FakeLabel("")
    obj.ft_tree = FakeTree()
    obj._feature_tree_data = dict(data or {})
    obj._feature_tree_last_ok = 0.0
    obj._feature_tree_loading = False
    obj._ft_retry_not_before = 0.0
    obj._ft_retry_delay = 0.0
    obj._ft_refresh_timer = FakeTimer()
    obj._ft_item_by_key = {}
    obj._ft_keys_by_name = {}
    obj._ft_expanded_keys = set()
    return obj


def test_busy_preserves_known_doc_and_title():
    data = {
        "title": "FloW_Impossible_Thread_Single_Color_PIP_20261024",
        "docType": "零件",
        "count": 5,
        "active": True,
        "nodes": [],
    }
    obj = _stub(data["title"], data)
    obj._on_feature_tree_failed("BUSY", "忙", {
        "ok": False, "code": "BUSY", "busy": True,
        "activeOp": "capture", "elapsedSec": 281.2, "retryAfterSec": 5,
    })
    assert obj.ft_title.text() == data["title"], obj.ft_title.text()
    assert "桥接忙" in obj.ft_sub.text(), obj.ft_sub.text()
    assert "capture" in obj.ft_sub.text(), obj.ft_sub.text()
    assert "281" in obj.ft_sub.text(), obj.ft_sub.text()
    assert obj.ft_tree.cleared == 0
    assert obj._ft_retry_not_before > time.monotonic() + 4.0
    assert obj._ft_refresh_timer.started_ms >= 5000, obj._ft_refresh_timer.started_ms


def test_busy_without_known_doc_never_says_no_part():
    obj = _stub("未打开零件", {})
    obj._on_feature_tree_failed("BUSY", "读取失败", {
        "ok": False, "code": "BUSY", "busy": True,
        "activeOp": "capture", "elapsedSec": 12, "retryAfterSec": 3,
    })
    assert obj.ft_title.text() != "未打开零件", obj.ft_title.text()
    assert "桥接忙" in obj.ft_title.text(), obj.ft_title.text()
    assert "capture" in obj.ft_sub.text(), obj.ft_sub.text()


def test_no_doc_still_clears_to_no_part():
    data = {"title": "part1", "nodes": [{"name": "前视基准面"}]}
    obj = _stub("part1", data)
    obj._on_feature_tree_failed("NO_DOC", "SolidWorks 没有活动文档")
    assert obj.ft_title.text() == "未打开零件", obj.ft_title.text()
    assert "没有活动文档" in obj.ft_sub.text(), obj.ft_sub.text()
    assert obj._feature_tree_data == {}
    assert obj.ft_tree.cleared == 1


def test_backoff_blocks_request_storm_and_does_not_shorten_timer():
    called = []

    class FakeClient:
        def call_op(self, *args, **kwargs):
            called.append((args, kwargs))
            return {"ok": False, "code": "BUSY", "busy": True, "activeOp": "capture"}

    obj = _stub("未打开零件", {})
    obj.client = FakeClient()
    obj._ft_retry_delay = 10.0
    obj._ft_retry_not_before = time.monotonic() + 10.0

    for _ in range(20):
        obj.refresh_feature_tree()
    assert called == [], called
    assert obj._ft_refresh_timer.started_ms >= 9000, obj._ft_refresh_timer.started_ms
    first_ms = obj._ft_refresh_timer.started_ms
    starts = obj._ft_refresh_timer.starts
    for _ in range(20):
        obj._schedule_feature_tree_refresh(700)
    assert obj._ft_refresh_timer.starts == starts, obj._ft_refresh_timer.starts
    assert obj._ft_refresh_timer.started_ms == first_ms, obj._ft_refresh_timer.started_ms
    assert called == [], called


def test_manual_refresh_bypasses_backoff_once():
    called = []

    class FakeClient:
        def call_op(self, *args, **kwargs):
            called.append((args, kwargs))
            return {
                "ok": True,
                "data": {"title": "part1", "docType": "零件", "count": 1,
                         "active": True, "nodes": []},
            }

    obj = _stub("桥接忙，稍后刷新", {})
    obj.client = FakeClient()
    obj._render_feature_tree = lambda: None
    obj.run_async = lambda work, done, failed: done(work())
    obj._ft_retry_delay = 10.0
    obj._ft_retry_not_before = time.monotonic() + 10.0

    obj.refresh_feature_tree(manual=True)
    assert len(called) == 1, called
    assert obj._ft_retry_not_before == 0.0
    assert obj._ft_refresh_timer.stops == 1


CASES = [
    ("busy preserves known doc title", test_busy_preserves_known_doc_and_title),
    ("busy without known doc never says no part", test_busy_without_known_doc_never_says_no_part),
    ("NO_DOC still clears to no part", test_no_doc_still_clears_to_no_part),
    ("backoff blocks storm and keeps timer", test_backoff_blocks_request_storm_and_does_not_shorten_timer),
    ("manual refresh bypasses backoff once", test_manual_refresh_bypasses_backoff_once),
]


def main():
    ok = bad = 0
    for name, fn in CASES:
        try:
            fn()
            print("PASS", name)
            ok += 1
        except Exception as exc:  # noqa: BLE001
            print("FAIL", name, ":", type(exc).__name__, exc)
            bad += 1
    print("TOTAL", ok + bad, "PASS", ok, "FAIL", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
