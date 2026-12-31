# -*- coding: utf-8 -*-
"""离线回归：2027-01-01 日志故障四项修复（不连 SolidWorks、不起桥）。

覆盖：
  1. save 失败回滚复用「关文档→释放句柄→回滚→重开」健壮路径；
  2. 运动算例 calculate/validate/save 前统一复位 t=0；
  3. open 低内存预检、同路径 open 合并等待、超时/忙日志带 path、内存弹窗识别；
  4. doc_tree 监控降噪 + close ignoreMissing。
"""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
BRIDGE = os.path.join(ROOT, "tools", "sw-forge-bridge")
DOCK = os.path.join(ROOT, "apps", "forge-dock")
for p in (CORE, BRIDGE, DOCK):
    if p not in sys.path:
        sys.path.insert(0, p)

import forge_server as fs  # noqa: E402,F401
import ops_document  # noqa: E402
import ops_motion  # noqa: E402
import ops_save_guard  # noqa: E402
import sw_com  # noqa: E402
import sw_document  # noqa: E402
import sw_modal_watch  # noqa: E402
import swd  # noqa: E402


def _patch(obj, **changes):
    saved = {}
    for key, value in changes.items():
        saved[key] = getattr(obj, key)
        setattr(obj, key, value)
    return saved


def _restore(obj, saved):
    for key, value in saved.items():
        setattr(obj, key, value)


def _write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def test_fail_saved_closes_releases_rolls_back_and_reopens():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "locked.SLDASM")
        _write(target, b"ORIGINAL")
        fake_doc = object()
        calls = {"close": 0, "reopen": 0, "rollback": 0}
        real_rollback = ops_save_guard.rollback_target

        def flaky_rollback(recovery):
            calls["rollback"] += 1
            if calls["rollback"] == 1:
                return {"ok": False, "error": "WinError 32 文件被占用"}
            return real_rollback(recovery)

        def fake_save(doc, rebuilt=False):
            _write(target, b"BROKEN-BUT-SW-SAYS-OK")
            return {"ok": False, "error": "Save2 报成功但文档仍有未保存改动"}

        def fake_close(sw, doc, discard=False):
            calls["close"] += 1
            return {"closed": True, "title": "locked.SLDASM", "dirty": True, "error": ""}

        def fake_open(sw, path, doc_type, options):
            calls["reopen"] += 1
            return fake_doc, 0, 0

        guard_state = {"active": True, "mateCount": 0, "mates": [], "angles": {},
                       "components": [], "interferenceWanted": False}
        saved_doc = _patch(ops_document, _sw=lambda args: object(),
                           _target_doc=lambda sw, args: fake_doc,
                           _own_refresh=lambda sw: None)
        saved_guard = _patch(ops_save_guard,
                             capture=lambda doc, with_interference=False: guard_state,
                             rollback_target=flaky_rollback)
        saved_sw = _patch(sw_com,
                          doc_path=lambda doc: target,
                          save_in_place=fake_save,
                          close_document=fake_close,
                          open_document_by_path=fake_open,
                          _activate_doc=lambda doc: True,
                          _ensure_rebuilt_before_save=lambda doc: "",
                          _doc_type=lambda doc: sw_com.SW_DOC_ASSEMBLY)
        try:
            args = {"doc": "locked.SLDASM", "verify": True, "saveReferenced": False,
                    "resetMotionTime": False}
            try:
                ops_document.save(args)
            except sw_com.SwError as exc:
                msg = str(exc)
            else:
                raise AssertionError("save 应抛 SAVE_FAILED")
            assert msg.startswith("SAVE_FAILED"), msg
            assert "关闭文档" in msg and "回滚" in msg and "重开成功" in msg, msg
            assert calls["close"] == 1 and calls["reopen"] == 1, calls
            assert calls["rollback"] >= 2, calls
            assert _read(target) == b"ORIGINAL", _read(target)
        finally:
            _restore(ops_document, saved_doc)
            _restore(ops_save_guard, saved_guard)
            _restore(sw_com, saved_sw)


def test_save_resets_motion_to_start_before_saving():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "asm.SLDASM")
        _write(target, b"DATA")
        order = []
        fake_doc = object()
        saved_reset = _patch(ops_motion, reset_active_motion_to_start=lambda doc: (
            order.append("motion_reset") or
            {"changed": True, "timeBefore": 2.475, "timeAfter": 0.0, "atStart": True, "study": "S"}))
        saved_doc = _patch(ops_document, _sw=lambda args: object(),
                           _target_doc=lambda sw, args: fake_doc,
                           _receipt=lambda path, want_hash=False: {})
        saved_sw = _patch(sw_com,
                          doc_path=lambda doc: target,
                          _doc_type=lambda doc: sw_com.SW_DOC_ASSEMBLY,
                          save_in_place=lambda doc, rebuilt=False: (
                              order.append("save") or {"ok": True, "ms": 1}))
        try:
            out = ops_document.save({"doc": "asm.SLDASM", "verify": False,
                                     "saveReferenced": False})
            assert out["ok"] is True, out
            assert order == ["motion_reset", "save"], order
            assert out["motionReset"]["timeAfter"] == 0.0, out
            order.clear()
            out2 = ops_document.save({"doc": "asm.SLDASM", "verify": False,
                                      "saveReferenced": False, "resetMotionTime": False})
            assert out2["ok"] is True and "motionReset" not in out2, out2
            assert order == ["save"], order
        finally:
            _restore(ops_motion, saved_reset)
            _restore(ops_document, saved_doc)
            _restore(sw_com, saved_sw)


def test_motion_helper_really_sets_time_zero_and_stops():
    class FakeStudy:
        def __init__(self):
            self.time = 2.5
            self.playing = True
            self.stops = 0

        def GetTime(self):
            return self.time

        def SetTime(self, t):
            self.time = float(t)
            return True

        def IsPlaying(self):
            return self.playing

        def Stop(self):
            self.stops += 1
            self.playing = False
            return True

    study = FakeStudy()
    info = ops_motion._reset_to_start(study)
    assert study.time == 0.0 and study.playing is False and study.stops == 1, info
    assert info["changed"] is True and info["atStart"] is True, info
    assert info["timeBefore"] == 2.5 and info["timeAfter"] == 0.0, info


def test_open_low_memory_preflight_and_force_override():
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "big.sldprt")
        _write(path, b"x")
        fake_doc = object()
        opens = []

        class DummyWatch:
            def __init__(self, *a, **kw):
                self.events = []

            def start(self):
                return self

            def stop(self):
                return None

        saved_doc = _patch(ops_document, _sw=lambda args: object())
        saved_sw = _patch(sw_com,
                          system_available_mb=lambda: 100,
                          sw_memory_mb=lambda: 4321,
                          open_documents=lambda sw: [object(), object()],
                          open_document_by_path=lambda sw, p, dt, opt: (
                              opens.append((p, opt)) or (fake_doc, 0, 0)),
                          doc_title=lambda doc: "big",
                          _activate_doc=lambda doc: True)
        saved_watch = _patch(sw_modal_watch, MemoryWarningWatch=DummyWatch)
        try:
            try:
                ops_document.open({"path": path})
            except sw_com.SwError as exc:
                msg = str(exc)
            else:
                raise AssertionError("低内存应阻断 open")
            assert msg.startswith("MEMORY_PRESSURE"), msg
            assert "100 MB" in msg and "4321 MB" in msg and "2 个文档" in msg, msg
            assert opens == [], "预检阻断时不应调用 OpenDoc6"

            out = ops_document.open({"path": path, "force": True})
            assert out["ok"] is True, out
            assert len(opens) == 1, opens
            pf = out["memoryPreflight"]
            assert pf["availableMb"] == 100 and pf["thresholdMb"] == 768, pf
            assert pf["lowMemory"] is True and pf["blocked"] is False, pf

            out2 = ops_document.open({"path": path, "minFreeMemoryMb": 50})
            assert out2["ok"] is True and out2["memoryPreflight"]["lowMemory"] is False, out2
        finally:
            _restore(ops_document, saved_doc)
            _restore(sw_com, saved_sw)
            _restore(sw_modal_watch, saved_watch)


def test_close_ignore_missing():
    saved_doc = _patch(ops_document, _sw=lambda args: object(),
                       _own_refresh=lambda sw: None)
    saved_sw = _patch(sw_com, open_documents=lambda sw: [], sw_memory_mb=lambda: 100)
    try:
        try:
            ops_document.close({"doc": "not_open.SLDPRT", "save": False})
        except sw_com.SwError as exc:
            assert str(exc).startswith("DOC_NOT_OPEN"), exc
        else:
            raise AssertionError("默认仍应报 DOC_NOT_OPEN")
        out = ops_document.close({"doc": "not_open.SLDPRT", "ignoreMissing": True})
        assert out["ok"] is True and out["skipped"] == 1 and out["ignoredMissing"] is True, out
        assert out["closed"] == [] and "ignoreMissing" in out["note"], out
        out2 = ops_document.close({"doc": "not_open.SLDPRT", "ignore_missing": True})
        assert out2["ok"] is True and out2["ignoredMissing"] is True, out2
    finally:
        _restore(ops_document, saved_doc)
        _restore(sw_com, saved_sw)


def test_memory_warning_dialog_recognizer_and_button_picker():
    assert sw_modal_watch.is_memory_warning_texts(
        ["SolidWorks", "WARNING! Your system is running critically low on memory. Close some documents."]) is True
    assert sw_modal_watch.is_memory_warning_texts(["SolidWorks", "系统内存严重不足，请关闭部分文档"]) is True
    assert sw_modal_watch.is_memory_warning_texts(
        ["Component documents must be saved", "One or more components modified"]) is False
    controls = [{"class": "Button", "text": "取消"}, {"class": "Button", "text": "&OK", "hwnd": 7}]
    btn = sw_modal_watch._pick_memory_ok_button(controls)
    assert btn and btn["hwnd"] == 7, btn


def test_swd_path_logging_and_same_path_open_merge():
    events = []
    saved_event = _patch(swd, event=lambda kind, **fields: events.append((kind, fields)))
    saved_op_view = _patch(swd, _op_view=lambda: {"progress_age_sec": 1.0})
    try:
        assert swd._arg_path({"path": "  C:\\work\\A.SLDASM  "}) == "C:\\work\\A.SLDASM"
        assert swd._same_open_target(
            {"path": "C:/work/A.SLDASM"}, {"path": os.path.join("c:\\work", "a.sldasm")}) is True
        assert swd._same_open_target(
            {"path": "C:/work/A.SLDASM"}, {"path": "C:/work/B.SLDASM"}) is False

        child = object.__new__(swd.Child)
        out = child._timeout_reply("open", 180, "table", time.time() - 5.0,
                                   args={"path": "C:/work/BIG.SLDASM"})
        assert out["path"] == "C:/work/BIG.SLDASM", out
        timeout_evt = [e for e in events if e[0] == "timeout"][-1][1]
        assert timeout_evt.get("path") == "C:/work/BIG.SLDASM", timeout_evt

        # 构造一个正在跑的同路径 open
        fake = swd.Job("open", {"path": "C:/work/BIG.SLDASM"}, 120)
        fake.startedAt = time.time() - 10
        with swd._JOB_LOCK:
            swd._JOBS[fake.id] = fake
            swd._ACTIVE["id"] = fake.id
        try:
            # 另一个路径仍 BUSY，且带 requestedPath/activePath
            busy = swd.job_submit("open", {"path": "C:/work/OTHER.SLDASM"},
                                  timeout=20, window=0.05)
            assert busy["ok"] is False and busy["code"] == "BUSY", busy
            assert busy.get("requestedPath") == "C:/work/OTHER.SLDASM", busy
            assert busy.get("activePath") == "C:/work/BIG.SLDASM", busy

            # 同路径 open 并入等待，不新建 job
            same = swd.job_submit("open", {"path": "c:\\work\\big.sldasm"},
                                  timeout=20, window=0.05)
            assert same.get("ok") is True and same.get("pending") is True, same
            assert same.get("sharedJob") is True and same["jobId"] == fake.id, same
            assert len(swd._JOBS) == 1, list(swd._JOBS)
            assert any(e[0] == "job_merge" for e in events), events

            # 原 job 完成后，同路径请求直接拿到它的结果
            fake.reply = {"ok": True, "path": "C:/work/BIG.SLDASM"}
            fake.finishedAt = time.time()
            fake.done.set()
            with swd._JOB_LOCK:
                swd._ACTIVE["id"] = None
        finally:
            with swd._JOB_LOCK:
                swd._JOBS.pop(fake.id, None)
                swd._ACTIVE["id"] = None
    finally:
        _restore(swd, saved_event)
        _restore(swd, saved_op_view)


def test_monitor_downgrades_doc_tree_failures_only():
    import monitor
    with tempfile.TemporaryDirectory() as td:
        mon = monitor.LogMonitor(td, dialog_scanner=lambda: [],
                                 crash_scanner=lambda: [], sound_provider=lambda: [])
        run_rec = {"t": "2027-01-01 01:00:00", "kind": "op", "op": "doc_tree",
                   "ok": False, "code": "NO_OPEN_DOC", "msg": "没有打开的文档", "ms": 12}
        ev = mon._parse_run_record(json.dumps(run_rec, ensure_ascii=False), True)
        assert ev is not None and ev["level"] == "warn" and not ev.get("alert"), ev
        run_rec2 = dict(run_rec, op="login")
        ev2 = mon._parse_run_record(json.dumps(run_rec2, ensure_ascii=False), True)
        assert ev2 is not None and ev2["level"] == "error" and ev2.get("alert") is True, ev2
        bridge_rec = {"t": "2027-01-01 01:00:00", "kind": "job_end", "job": "j1",
                      "op": "doc_tree", "ok": False, "code": "NO_OPEN_DOC",
                      "msg": "没有打开的文档", "ms": 8}
        ev3 = mon._parse_bridge_event(json.dumps(bridge_rec, ensure_ascii=False), True)
        assert ev3 is not None and ev3["level"] == "warn" and not ev3.get("alert"), ev3
        bridge_rec2 = dict(bridge_rec, op="close", code="DOC_NOT_OPEN")
        ev4 = mon._parse_bridge_event(json.dumps(bridge_rec2, ensure_ascii=False), True)
        assert ev4 is not None and ev4["level"] == "error" and ev4.get("alert") is True, ev4
        timeout_rec = {"t": "2027-01-01 01:00:00", "kind": "timeout", "op": "open",
                       "path": "C:/work/BIG.SLDASM", "budgetSec": 180, "source": "table"}
        ev5 = mon._parse_bridge_event(json.dumps(timeout_rec, ensure_ascii=False), True)
        assert ev5 is not None and "BIG.SLDASM" in ev5["text"], ev5
        req_rec = {"t": "2027-01-01 01:00:00", "kind": "job_submit", "job": "j2",
                   "op": "open", "path": "C:/work/BIG.SLDASM", "timeout": 180,
                   "budgetSource": "table"}
        ev6 = mon._parse_bridge_event(json.dumps(req_rec, ensure_ascii=False), True)
        assert ev6 is not None and "BIG.SLDASM" in ev6["text"], ev6


def test_system_available_mb_readable():
    val = sw_document.system_available_mb()
    assert val is None or (isinstance(val, int) and val >= 0), val


def main():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()
