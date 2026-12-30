# -*- coding: utf-8 -*-
"""离线回归：save 受控免重建 + 装配保存前后状态对账/回滚（不连 SolidWorks）。"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server as fs  # noqa: E402,F401
import ops_document  # noqa: E402
import ops_save_guard  # noqa: E402
import sw_com  # noqa: E402
import sw_document  # noqa: E402


def _patch(obj, **changes):
    saved = {}
    for key, value in changes.items():
        saved[key] = getattr(obj, key)
        setattr(obj, key, value)
    return saved


def _restore(obj, saved):
    for key, value in saved.items():
        setattr(obj, key, value)


def _identity_values(tx=0.0, ty=0.0, tz=0.0, rotate_z_deg=0.0):
    import math
    c, s = math.cos(math.radians(rotate_z_deg)), math.sin(math.radians(rotate_z_deg))
    return [c, -s, 0.0, s, c, 0.0, 0.0, 0.0, 1.0,
            tx / 1000.0, ty / 1000.0, tz / 1000.0, 0.0, 0.0, 0.0, 1.0]


def _state(**kw):
    comp = {"name": "太阳轮", "positionMm": [0.0, 0.0, 0.0], "fixed": False,
            "values": _identity_values()}
    out = {
        "active": True,
        "mateCount": 2,
        "mates": [
            {"name": "同心1", "type": "concentric", "suppressed": False, "entities": ["太阳轮", "齿圈"]},
            {"name": "LimitAngle1", "type": "limit_angle", "suppressed": False,
             "entities": ["太阳轮", "行星架"]},
        ],
        "angles": {"LimitAngle1": 0.0},
        "components": [comp],
        "interferenceWanted": False,
        "interference": None,
        "notes": [],
    }
    out.update(kw)
    return out


def test_compare_detects_mate_angle_and_pose_changes():
    base = _state()
    same = _state()
    ok = ops_save_guard.compare(base, same)
    assert ok["ok"] is True, ok

    small = _state(angles={"LimitAngle1": 0.005},
                   components=[{"name": "太阳轮", "positionMm": [0.005, 0, 0], "fixed": False,
                                "values": _identity_values(tx=0.005, rotate_z_deg=0.005)}])
    assert ops_save_guard.compare(base, small)["ok"] is True

    bad = _state(
        mateCount=1,
        mates=[{"name": "LimitAngle1", "type": "limit_angle", "suppressed": False,
                "entities": ["太阳轮", "行星架"]}],
        angles={"LimitAngle1": 75.8277},
        components=[{"name": "太阳轮", "positionMm": [240.0, 0, 0], "fixed": True,
                     "values": _identity_values(tx=240.0, rotate_z_deg=90.0)}],
    )
    cmp = ops_save_guard.compare(base, bad)
    assert cmp["ok"] is False
    ch = cmp["changes"]
    assert ch["mateCount"] == {"before": 2, "after": 1}, ch
    assert "同心1" in ch["matesRemoved"]
    assert ch["anglesChanged"][0]["name"] == "LimitAngle1"
    assert ch["componentsMoved"][0]["translationMm"] == 240.0
    assert ch["componentsMoved"][0]["rotationDeg"] == 90.0
    assert ch["componentsFixedChanged"][0]["name"] == "太阳轮"
    assert "配合数" in cmp["summary"] and "角度变化" in cmp["summary"]


def test_compare_interference_baseline():
    base = _state(interferenceWanted=True,
                  interference={"count": 2, "totalVolumeMm3": 0.206})
    good = _state(interferenceWanted=True,
                  interference={"count": 2, "totalVolumeMm3": 0.216})
    assert ops_save_guard.compare(base, good)["ok"] is True

    worse = _state(interferenceWanted=True,
                   interference={"count": 4, "totalVolumeMm3": 3.227})
    cmp = ops_save_guard.compare(base, worse)
    assert cmp["ok"] is False and "interference" in cmp["changes"], cmp

    fewer = _state(interferenceWanted=True,
                   interference={"count": 1, "totalVolumeMm3": 0.1})
    assert ops_save_guard.compare(base, fewer)["ok"] is False

    missing = _state(interferenceWanted=True, interference={"error": "boom"})
    assert ops_save_guard.compare(base, missing)["ok"] is False
    # 恢复复核阶段不应因未再跑干涉而误报
    assert ops_save_guard.compare(base, _state(), check_interference=False)["ok"] is True


def test_save_in_place_no_rebuild_skips_edit_rebuild_and_uses_save2_1():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "x.SLDASM")
        with open(target, "wb") as fh:
            fh.write(b"fake")
        calls = {"save2": [], "rebuild": 0}
        saved = _patch(sw_document,
                       is_read_only=lambda doc: False,
                       doc_path=lambda doc: target,
                       is_dirty=lambda doc: False,
                       needs_rebuild=lambda doc: False,
                       _ensure_rebuilt_before_save=lambda doc: calls.__setitem__("rebuild", calls["rebuild"] + 1) or "",
                       _value=lambda doc, name, *args: calls["save2"].append((name, args)) or 0)
        try:
            res = sw_document.save_in_place_no_rebuild(object())
            assert res["ok"] is True and res["bytes"] == 4, res
            assert calls["save2"] == [("Save2", (1,))], calls
            assert calls["rebuild"] == 0
            saved2 = _patch(sw_document, needs_rebuild=lambda doc: True)
            try:
                res2 = sw_document.save_in_place_no_rebuild(object())
                assert res2["ok"] is False and res2["error"].startswith("NEEDS_REBUILD"), res2
                assert len(calls["save2"]) == 1, "待重建时不应调用 Save2"
            finally:
                _restore(sw_document, saved2)
        finally:
            _restore(sw_document, saved)


def test_save_rebuild_false_calls_no_rebuild_path_and_rejects_precheck():
    calls = {"no_rebuild": 0, "save_in_place": 0, "capture": 0}
    saved_pre = _patch(ops_document,
                       _sw=lambda args: object(),
                       _target_doc=lambda sw, args: object(),
                       _receipt=lambda path, want_hash=False: {})
    saved_guard = _patch(ops_save_guard,
                         capture=lambda doc, with_interference=False: calls.__setitem__("capture", calls["capture"] + 1) or {"active": False})
    saved_sw = _patch(sw_com,
                      doc_path=lambda doc: os.path.join(tempfile.gettempdir(), "x.SLDASM"),
                      save_in_place=lambda doc, rebuilt=False: calls.__setitem__("save_in_place", calls["save_in_place"] + 1) or {"ok": True},
                      save_in_place_no_rebuild=lambda doc: calls.__setitem__("no_rebuild", calls["no_rebuild"] + 1) or {"ok": True, "ms": 1})
    saved_os = _patch(ops_document.os.path, getsize=lambda p: 10)
    try:
        out = ops_document.save({"doc": "A", "rebuild": False, "verify": False})
        assert out["ok"] is True and out["rebuildSkipped"] is True, out
        assert calls["no_rebuild"] == 1 and calls["save_in_place"] == 0
        assert calls["capture"] == 0, "verify=false 时不应抓状态"
        try:
            ops_document.save({"doc": "A", "rebuild": False, "precheck": True, "verify": False})
        except sw_com.SwError as exc:
            assert str(exc).startswith("BAD_REQUEST"), exc
        else:
            raise AssertionError("rebuild=false 与 precheck=true 应报 BAD_REQUEST")
        try:
            ops_document.save({"doc": "A", "verify": False, "verify_interference": True})
        except sw_com.SwError as exc:
            assert str(exc).startswith("BAD_REQUEST"), exc
        else:
            raise AssertionError("verify_interference=true 而 verify=false 应报 BAD_REQUEST")
    finally:
        _patch(ops_document, **saved_pre)
        _restore(ops_save_guard, saved_guard)
        _restore(sw_com, saved_sw)
        _restore(ops_document.os.path, saved_os)


def test_ops_save_guard_rebuild_jump_blocks_before_write_and_restores():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "x.SLDASM")
        with open(target, "wb") as fh:
            fh.write(b"old-good")
        good = _state()
        bad = _state(angles={"LimitAngle1": 75.8277},
                     components=[{"name": "太阳轮", "positionMm": [240.0, 0, 0], "fixed": False,
                                  "values": _identity_values(tx=240.0)}])
        states = iter([good, bad, good])
        calls = {"save": 0, "restore": 0, "capture": 0}

        def fake_capture(doc, with_interference=False):
            calls["capture"] += 1
            return next(states)

        def fake_restore(doc, state):
            calls["restore"] += 1
            return {"ok": True, "componentsRestored": ["太阳轮"], "failed": []}

        saved_pre = _patch(ops_document,
                           _sw=lambda args: object(),
                           _target_doc=lambda sw, args: object(),
                           _receipt=lambda path, want_hash=False: {})
        saved_guard = _patch(ops_save_guard,
                             capture=fake_capture,
                             restore=fake_restore)
        saved_sw = _patch(sw_com,
                          doc_path=lambda doc: target,
                          _ensure_rebuilt_before_save=lambda doc: "",
                          save_in_place=lambda doc, rebuilt=False: calls.__setitem__("save", calls["save"] + 1) or {"ok": True})
        try:
            try:
                ops_document.save({"doc": "A"})
            except sw_com.SwError as exc:
                assert str(exc).startswith("SAVE_STATE_CHANGED"), exc
                data = getattr(exc, "data", {})
                assert data.get("stage") == "rebuild" and data.get("saved") is False, data
                assert data.get("restoreVerified") is True, data
                assert "LimitAngle1" in data.get("changes", {}).get("anglesChanged", [{}])[0].get("name", "")
            else:
                raise AssertionError("重建跳支路应被校验拦下")
            assert calls["save"] == 0, "未写盘前就应中止"
            assert calls["restore"] == 1
            with open(target, "rb") as fh:
                assert fh.read() == b"old-good"
            leftovers = [n for n in os.listdir(td) if ".__ops_save_guard_" in n]
            assert not leftovers, leftovers
        finally:
            _patch(ops_document, **saved_pre)
            _restore(ops_save_guard, saved_guard)
            _restore(sw_com, saved_sw)


def test_ops_save_guard_post_save_jump_rolls_back_file_and_memory():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "x.SLDASM")
        with open(target, "wb") as fh:
            fh.write(b"old-good")
        good = _state()
        bad = _state(mateCount=16, angles={"LimitAngle1": 75.8277})
        states = iter([good, good, bad, good])
        calls = {"restore": 0}

        def fake_capture(doc, with_interference=False):
            return next(states)

        def fake_restore(doc, state):
            calls["restore"] += 1
            return {"ok": True, "componentsRestored": [], "failed": []}

        def fake_save(doc, rebuilt=False):
            with open(target, "wb") as fh:
                fh.write(b"bad-written")
            return {"ok": True, "ms": 3}

        saved_pre = _patch(ops_document,
                           _sw=lambda args: object(),
                           _target_doc=lambda sw, args: object(),
                           _receipt=lambda path, want_hash=False: {})
        saved_guard = _patch(ops_save_guard, capture=fake_capture, restore=fake_restore)
        saved_sw = _patch(sw_com,
                          doc_path=lambda doc: target,
                          _ensure_rebuilt_before_save=lambda doc: "",
                          save_in_place=fake_save)
        try:
            try:
                ops_document.save({"doc": "A"})
            except sw_com.SwError as exc:
                assert str(exc).startswith("SAVE_STATE_CHANGED"), exc
                data = getattr(exc, "data", {})
                assert data.get("stage") == "save" and data.get("saved") is False, data
                assert data.get("fileRollback", {}).get("ok") is True, data
                assert data.get("restoreVerified") is True, data
            else:
                raise AssertionError("写盘后状态变化应被拦下并回滚")
            assert calls["restore"] == 1
            with open(target, "rb") as fh:
                assert fh.read() == b"old-good", "磁盘文件应回滚到保存前"
            leftovers = [n for n in os.listdir(td) if ".__ops_save_guard_" in n]
            assert not leftovers, leftovers
        finally:
            _patch(ops_document, **saved_pre)
            _restore(ops_save_guard, saved_guard)
            _restore(sw_com, saved_sw)


def test_ops_save_guard_success_reports_summary_and_cleans_backup():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "x.SLDASM")
        with open(target, "wb") as fh:
            fh.write(b"old-good")
        good = _state()
        states = iter([good, good])

        def fake_save(doc, rebuilt=False):
            with open(target, "wb") as fh:
                fh.write(b"new-good")
            return {"ok": True, "ms": 5}

        saved_pre = _patch(ops_document,
                           _sw=lambda args: object(),
                           _target_doc=lambda sw, args: object(),
                           _receipt=lambda path, want_hash=False: {})
        saved_guard = _patch(ops_save_guard, capture=lambda doc, with_interference=False: next(states))
        saved_sw = _patch(sw_com,
                          doc_path=lambda doc: target,
                          _ensure_rebuilt_before_save=lambda doc: "",
                          save_in_place=fake_save,
                          save_in_place_no_rebuild=fake_save)
        try:
            out = ops_document.save({"doc": "A", "rebuild": False})
            assert out["ok"] is True and out["rebuildSkipped"] is True, out
            assert out["guard"]["checked"] is True and out["guard"]["mateCount"] == 2, out
            with open(target, "rb") as fh:
                assert fh.read() == b"new-good"
            leftovers = [n for n in os.listdir(td) if ".__ops_save_guard_" in n]
            assert not leftovers, leftovers
        finally:
            _patch(ops_document, **saved_pre)
            _restore(ops_save_guard, saved_guard)
            _restore(sw_com, saved_sw)


def test_save_as_rebuild_false_guard_success_and_new_target_rollback():
    with tempfile.TemporaryDirectory() as td:
        good = _state()

        def fake_save_as(doc, target, rebuilt=False):
            with open(target, "wb") as fh:
                fh.write(b"new-copy")
            return {"ok": True, "bytes": 8, "errors": 0, "warnings": 0}

        saved_pre = _patch(ops_document,
                           _sw=lambda args: object(),
                           _target_doc=lambda sw, args: object(),
                           _receipt=lambda path, want_hash=False: {},
                           _extension_save_as=fake_save_as)
        saved_guard = _patch(ops_save_guard,
                             capture=lambda doc, with_interference=False: next(states))
        saved_sw = _patch(sw_com, doc_path=lambda doc: "")
        # 第一次成功
        target_ok = os.path.join(td, "copy.SLDASM")
        states = iter([good, good])
        try:
            out = ops_document.save({"doc": "A", "path": target_ok, "rebuild": False})
            assert out["ok"] is True and out["rebuildSkipped"] is True, out
            assert out["guard"]["checked"] is True, out
            with open(target_ok, "rb") as fh:
                assert fh.read() == b"new-copy"
        finally:
            _patch(ops_document, **saved_pre)
            _restore(ops_save_guard, saved_guard)
            _restore(sw_com, saved_sw)
        # 第二次：写盘后状态变化，新目标原本不存在，应删掉本轮副本
        target_bad = os.path.join(td, "copy_bad.SLDASM")
        states2 = iter([good, _state(angles={"LimitAngle1": 75.8277}), good])
        saved_pre = _patch(ops_document,
                           _sw=lambda args: object(),
                           _target_doc=lambda sw, args: object(),
                           _receipt=lambda path, want_hash=False: {},
                           _extension_save_as=fake_save_as)
        saved_guard = _patch(ops_save_guard,
                             capture=lambda doc, with_interference=False: next(states2),
                             restore=lambda doc, state: {"ok": True})
        saved_sw = _patch(sw_com, doc_path=lambda doc: "")
        try:
            try:
                ops_document.save({"doc": "A", "path": target_bad, "rebuild": False})
            except sw_com.SwError as exc:
                assert str(exc).startswith("SAVE_STATE_CHANGED"), exc
                rb = getattr(exc, "data", {}).get("fileRollback", {})
                assert rb.get("ok") is True and rb.get("action") == "removed_new_file", rb
            else:
                raise AssertionError("save-as 写盘后状态变化应被拦下并删除新目标")
            assert not os.path.exists(target_bad), "原本不存在的新目标应被回滚删除"
        finally:
            _patch(ops_document, **saved_pre)
            _restore(ops_save_guard, saved_guard)
            _restore(sw_com, saved_sw)


def test_ops_save_guard_post_save_rollback_releases_sw_lock_and_reopens():
    """写盘后校验失败且 SW 占着原文件：应关闭文档 -> 重试回滚 -> 静默重开。"""
    import shutil
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "x.SLDASM")
        with open(target, "wb") as fh:
            fh.write(b"old-good")
        good = _state()
        bad = _state(mateCount=16, angles={"LimitAngle1": 75.8277})
        states = iter([good, good, bad, good])
        locked = {"on": False}
        calls = {"close": 0, "open": 0, "discard": None, "options": None}
        target_key = os.path.normcase(os.path.abspath(target))
        real_replace = os.replace
        real_copy2 = shutil.copy2

        def fake_replace(src, dst):
            if locked["on"] and os.path.normcase(os.path.abspath(dst)) == target_key:
                raise PermissionError(13, "拒绝访问", src)
            return real_replace(src, dst)

        def fake_copy2(src, dst, *args, **kwargs):
            if locked["on"] and os.path.normcase(os.path.abspath(dst)) == target_key:
                raise PermissionError(13, "拒绝访问", dst)
            return real_copy2(src, dst, *args, **kwargs)

        def fake_save(doc, rebuilt=False):
            with open(target, "wb") as fh:
                fh.write(b"bad-written")
            locked["on"] = True
            return {"ok": True, "ms": 3}

        def fake_close(sw, doc, discard=True):
            calls["close"] += 1
            calls["discard"] = discard
            locked["on"] = False
            return {"closed": True, "title": "x.SLDASM", "path": target,
                    "dirty": False, "error": ""}

        def fake_open(sw, path, doc_type, options):
            calls["open"] += 1
            calls["open_path"] = path
            calls["doc_type"] = doc_type
            calls["options"] = options
            return object(), 0, 0

        saved_pre = _patch(ops_document,
                           _sw=lambda args: object(),
                           _target_doc=lambda sw, args: object(),
                           _receipt=lambda path, want_hash=False: {})
        saved_guard = _patch(ops_save_guard,
                             capture=lambda doc, with_interference=False: next(states),
                             restore=lambda doc, state: {"ok": True})
        saved_sw = _patch(sw_com,
                          doc_path=lambda doc: target,
                          doc_title=lambda doc: "x.SLDASM",
                          _doc_type=lambda doc: sw_com.SW_DOC_ASSEMBLY,
                          _ensure_rebuilt_before_save=lambda doc: "",
                          save_in_place=fake_save,
                          close_document=fake_close,
                          open_document_by_path=fake_open,
                          _activate_doc=lambda doc: True)
        saved_os = _patch(os, replace=fake_replace)
        saved_shutil = _patch(shutil, copy2=fake_copy2)
        try:
            try:
                ops_document.save({"doc": "A"})
            except sw_com.SwError as exc:
                assert str(exc).startswith("SAVE_STATE_CHANGED"), exc
                data = getattr(exc, "data", {})
                rb = data.get("fileRollback", {})
                assert rb.get("ok") is True, rb
                assert rb.get("release", {}).get("closed") is True, rb
                assert rb.get("reopen", {}).get("opened") is True, rb
                assert "关闭并重开" in str(exc), str(exc)
            else:
                raise AssertionError("写盘后状态变化应被拦下并回滚")
            assert calls["close"] == 1 and calls["discard"] is True, calls
            assert calls["open"] == 1, calls
            assert calls["open_path"] == target and calls["options"] == 1, calls
            assert calls["doc_type"] == sw_com.SW_DOC_ASSEMBLY, calls
            with open(target, "rb") as fh:
                assert fh.read() == b"old-good", "解锁后磁盘文件应回滚到保存前"
            leftovers = [n for n in os.listdir(td) if ".__ops_save_guard_" in n]
            assert not leftovers, leftovers
        finally:
            _patch(ops_document, **saved_pre)
            _restore(ops_save_guard, saved_guard)
            _restore(sw_com, saved_sw)
            _restore(os, saved_os)
            _restore(shutil, saved_shutil)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()