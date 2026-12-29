# -*- coding: utf-8 -*-
"""ForgeDock 操作列表模型（ActionListModel）增量信号回归。

固定增量刷新契约：整表替换只发一次 rowsInserted；尾部追加只插入；
滑窗裁剪只删首行；原地改值只发 dataChanged；乱序/过滤才 modelReset。
这套契约就是列表不重建 item 的下限，回退成全量刷新会在这里立刻暴露。
不连 SolidWorks，默认 offscreen 运行。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[3]
APPS = ROOT / "apps" / "forge-dock"
if str(APPS) not in sys.path:
    sys.path.insert(0, str(APPS))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import main as dockmain  # noqa: E402

APP = QApplication.instance() or QApplication([])


class Sig:
    """记录模型的四类增量信号次数。"""

    def __init__(self, model):
        self.ins = self.rem = self.rst = self.chg = 0
        model.rowsInserted.connect(lambda *a: setattr(self, "ins", self.ins + 1))
        model.rowsRemoved.connect(lambda *a: setattr(self, "rem", self.rem + 1))
        model.modelReset.connect(lambda: setattr(self, "rst", self.rst + 1))
        model.dataChanged.connect(lambda *a: setattr(self, "chg", self.chg + 1))

    def reset(self):
        self.ins = self.rem = self.rst = self.chg = 0

    def as_dict(self):
        return {"ins": self.ins, "rem": self.rem, "rst": self.rst, "chg": self.chg}


def _act(i, status="ok", label="成功", title=None):
    title = title or ("t%d" % i)
    return {
        "id": "seq:%d" % i, "time": "2026-12-29 18:00:%02d" % (i % 60), "doc": "",
        "action": "inspect", "tool": "sw_forge_mass_properties", "title": title,
        "summary": "", "features": [], "status": status, "statusLabel": label,
        "durationMs": 12, "category": "read", "readOnly": True, "raw": {}, "message": "",
    }


def _new_model():
    return dockmain.ActionListModel(lambda a: "%s | %s" % (a.get("tool"), a.get("statusLabel")))


def test_initial_batch_is_single_insert():
    model = _new_model()
    sig = Sig(model)
    acts = [_act(i) for i in range(1, 5)]
    model.set_actions(acts)
    assert model.rowCount() == 4, model.rowCount()
    assert sig.as_dict() == {"ins": 1, "rem": 0, "rst": 0, "chg": 0}, sig.as_dict()


def test_append_only_inserts():
    model = _new_model()
    acts = [_act(i) for i in range(1, 5)]
    model.set_actions(acts)
    sig = Sig(model)
    model.set_actions(acts + [_act(5)])
    assert model.rowCount() == 5, model.rowCount()
    assert sig.ins == 1 and sig.rst == 0, sig.as_dict()


def test_sliding_window_removes_front_only():
    model = _new_model()
    acts = [_act(i) for i in range(1, 5)]
    model.set_actions(acts)
    sig = Sig(model)
    model.set_actions(acts[1:] + [_act(5), _act(6)])
    assert model.rowCount() == 5, model.rowCount()
    assert sig.rem == 1 and sig.ins == 1 and sig.rst == 0, sig.as_dict()


def test_in_place_change_emits_data_changed():
    model = _new_model()
    acts = [_act(i) for i in range(1, 5)]
    model.set_actions(acts)
    sig = Sig(model)
    failed = _act(3, status="failed", label="失败")
    model.set_actions([acts[0], acts[1], failed, acts[3]])
    assert sig.chg >= 1 and sig.rst == 0 and sig.ins == 0 and sig.rem == 0, sig.as_dict()
    text = model.data(model.index(2, 0), Qt.DisplayRole)
    assert "失败" in (text or ""), text


def test_invisible_change_stays_silent():
    """id 与可见签名都没变（只改 durationMs 这类不进文本/提示的字段）时不该刷新。"""
    model = _new_model()
    acts = [_act(i) for i in range(1, 5)]
    model.set_actions(acts)
    sig = Sig(model)
    model.set_actions([dict(a, durationMs=999) for a in acts])
    assert sig.as_dict() == {"ins": 0, "rem": 0, "rst": 0, "chg": 0}, sig.as_dict()
    assert model.rowCount() == 4, model.rowCount()


def test_reorder_or_filter_resets():
    model = _new_model()
    model.set_actions([_act(i) for i in range(1, 5)])
    sig = Sig(model)
    model.set_actions([_act(99)])
    assert model.rowCount() == 1, model.rowCount()
    assert sig.rst == 1 or (sig.ins >= 1 and sig.rem >= 1), sig.as_dict()
    model.clear()
    assert model.rowCount() == 0, model.rowCount()


def test_rows_removed_signal_on_shrink():
    model = _new_model()
    acts = [_act(i) for i in range(1, 5)]
    model.set_actions(acts)
    sig = Sig(model)
    model.set_actions(acts[:3])
    assert model.rowCount() == 3, model.rowCount()
    assert sig.rem == 1 and sig.rst == 0, sig.as_dict()


CASES = [
    ("initial batch is single insert", test_initial_batch_is_single_insert),
    ("append only inserts", test_append_only_inserts),
    ("sliding window removes front only", test_sliding_window_removes_front_only),
    ("in-place change emits dataChanged", test_in_place_change_emits_data_changed),
    ("invisible change stays silent", test_invisible_change_stays_silent),
    ("reorder or filter resets", test_reorder_or_filter_resets),
    ("shrink emits rowsRemoved", test_rows_removed_signal_on_shrink),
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
