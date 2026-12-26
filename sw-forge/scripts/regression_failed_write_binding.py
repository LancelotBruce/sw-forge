# -*- coding: utf-8 -*-
"""离线回归：写 op 失败但自身带脏 update_stamp 时，不应误拦下一次 save。

复现 2026-12-26 17:15:38 日志：feat_fillet 失败（FILLET_FAILED）后
update_stamp 150→152，紧接着 save 被 SW_INSTANCE_MISMATCH 拦下。

覆盖：
1. 写前绑定与本次校验身份一致，handler 失败后只吸收 updateStamp；
2. PID / configuration 变化仍不吸收，下一次写仍被拦；
3. 写前闸门拦截（未派发 handler）不刷新绑定；
4. forge_server.run_op 接线：handler 失败调 after_failed_op，闸门失败只清 pending。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "packages" / "core" / "py"
sys.path.insert(0, str(CORE))

import doc_guard  # noqa: E402
import forge_server as fs  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg=""):
    if not cond:
        raise AssertionError(msg or "expect failed")


def _patch(obj, **changes):
    saved = {}
    for key, value in changes.items():
        saved[key] = getattr(obj, key)
        setattr(obj, key, value)
    return saved


def _restore(obj, saved):
    for key, value in saved.items():
        setattr(obj, key, value)


class _Env:
    def __init__(self, **values):
        self.values = values
        self.saved = {}

    def __enter__(self):
        for key, value in self.values.items():
            self.saved[key] = os.environ.get(key)
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return False


def test_doc_guard_failed_write():
    fake_sw = object()
    fake_doc = object()
    state = {"processId": 4321, "configuration": "默认", "updateStamp": 150}

    saved = {
        "_reject_ambiguous": doc_guard._reject_ambiguous,
        "focus_doc": doc_guard.sw_com.focus_doc,
        "doc_title": doc_guard.sw_com.doc_title,
        "doc_path": doc_guard.sw_com.doc_path,
        "_capture_identity": doc_guard._capture_identity,
        "_bind_set": doc_guard._bind_set,
        "_BINDS": doc_guard._BINDS,
        "_UNTITLED_BINDS": dict(doc_guard._UNTITLED_BINDS),
    }
    try:
        doc_guard._reject_ambiguous = lambda sw, name: None
        doc_guard.sw_com.focus_doc = lambda sw, name: fake_doc
        doc_guard.sw_com.doc_title = lambda doc: "BindFailTest.Part"
        doc_guard.sw_com.doc_path = lambda doc: ""
        doc_guard._capture_identity = lambda sw, doc: dict(state)
        doc_guard._BINDS["data"] = {}
        doc_guard._UNTITLED_BINDS.clear()
        doc_guard.clear_pending()

        # 1. 首次写绑定 150；模拟 fillet 失败后 SW 自身把 stamp 推到 152。
        expect(doc_guard.check(fake_sw, "feat_fillet", {"doc": "BindFailTest.Part"}) == "")
        expect(doc_guard._bind_get("", "BindFailTest.Part")["updateStamp"] == 150)
        state["updateStamp"] = 152
        doc_guard.after_failed_op("feat_fillet", {"doc": "BindFailTest.Part"})
        bind = doc_guard._bind_get("", "BindFailTest.Part")
        expect(bind["updateStamp"] == 152, bind)
        expect(bind["processId"] == 4321 and bind["configuration"] == "默认", bind)
        # 下一次 save 的写前校验必须直接通过，而不是 SW_INSTANCE_MISMATCH。
        expect(doc_guard.check(fake_sw, "save", {"doc": "BindFailTest.Part"}) == "")

        # 2. handler 中换了实例：失败后也不能吸收，下一次仍要拦。
        state["processId"] = 9999
        state["updateStamp"] = 154
        doc_guard.after_failed_op("feat_fillet", {"doc": "BindFailTest.Part"})
        bind = doc_guard._bind_get("", "BindFailTest.Part")
        expect(bind["processId"] == 4321 and bind["updateStamp"] == 152, bind)
        err = None
        try:
            doc_guard.check(fake_sw, "save", {"doc": "BindFailTest.Part"})
        except sw_com.SwError as exc:
            err = exc
        expect(err is not None and str(err).startswith("SW_INSTANCE_MISMATCH"), str(err))
        # 模拟写前闸门拒绝：forge_server 只 clear_pending，不得刷新绑定。
        doc_guard.clear_pending()
        bind = doc_guard._bind_get("", "BindFailTest.Part")
        expect(bind["processId"] == 4321 and bind["updateStamp"] == 152, bind)

        # 3. 配置切换同样不吸收。
        state["processId"] = 4321
        state["configuration"] = "压缩"
        state["updateStamp"] = 156
        doc_guard.check(fake_sw, "feat_fillet", {"doc": "BindFailTest.Part"}, rebind=True)
        state["configuration"] = "配置2"
        state["updateStamp"] = 158
        doc_guard.after_failed_op("feat_fillet", {"doc": "BindFailTest.Part"})
        bind = doc_guard._bind_get("", "BindFailTest.Part")
        expect(bind["configuration"] == "压缩" and bind["updateStamp"] == 156, bind)
    finally:
        doc_guard._reject_ambiguous = saved["_reject_ambiguous"]
        doc_guard.sw_com.focus_doc = saved["focus_doc"]
        doc_guard.sw_com.doc_title = saved["doc_title"]
        doc_guard.sw_com.doc_path = saved["doc_path"]
        doc_guard._capture_identity = saved["_capture_identity"]
        doc_guard._bind_set = saved["_bind_set"]
        doc_guard._BINDS = saved["_BINDS"]
        doc_guard._UNTITLED_BINDS.clear()
        doc_guard._UNTITLED_BINDS.update(saved["_UNTITLED_BINDS"])
        doc_guard.clear_pending()


def test_forge_server_wiring():
    calls = {"failed": [], "clear": 0, "after": []}

    def handler_fail(args):
        raise sw_com.SwError("FILLET_FAILED：FeatureFillet3 返回空")

    def handler_ok(args):
        return {"ok": True, "value": 1}

    gate_fail = {"on": False}

    def work_begin(op, args, doc):
        if gate_fail["on"]:
            raise sw_com.SwError("NO_WORK_CARD：测试闸门")
        return {"card": None}

    fake_frame = SimpleNamespace(sticky_rehide=lambda: None)
    saved = []
    saved.append((fs.doc_guard, _patch(
        fs.doc_guard,
        read_only=lambda: False,
        needed=lambda op, args: False,
        last_doc=lambda: None,
        last_identity=lambda: None,
        begin_read_display=lambda op, args: None,
        after_read_display=lambda ctx: None,
        after_op=lambda op, args: calls["after"].append(op),
        after_failed_op=lambda op, args: calls["failed"].append(op),
        clear_pending=lambda: calls.__setitem__("clear", calls["clear"] + 1),
    )))
    saved.append((fs, _patch(
        fs,
        record_event=lambda *a, **k: None,
        _sw=lambda args: object(),
        _own_snapshot=lambda args: None,
    )))
    saved.append((fs.sw_com, _patch(
        fs.sw_com,
        begin_op_batch=lambda *a, **k: None,
        end_op_batch=lambda *a, **k: None,
    )))
    saved.append((fs.work_card, _patch(
        fs.work_card,
        begin=work_begin,
        end=lambda ctx, reply: None,
    )))
    saved.append((fs.geom_assert, _patch(
        fs.geom_assert,
        begin=lambda *a, **k: None,
        end=lambda ctx, reply: None,
    )))
    saved.append((fs.vision_gate, _patch(
        fs.vision_gate,
        split_capabilities=lambda args: (args, None),
        is_active=lambda ctx: False,
    )))
    saved.append((fs.support_levels, _patch(
        fs.support_levels,
        apply_warning=lambda reply, op: None,
    )))
    frame_saved = {k: v for k, v in sys.modules.items() if k == "ops_frame"}
    sys.modules["ops_frame"] = fake_frame
    try:
        reply = fs.run_op({"feat_fillet": handler_fail}, "feat_fillet", {"doc": "A"})
        expect(reply["ok"] is False and reply["code"] == "FILLET_FAILED", reply)
        expect(calls["failed"] == ["feat_fillet"], calls)
        expect(calls["clear"] == 0, calls)

        calls["failed"].clear()
        gate_fail["on"] = True
        reply = fs.run_op({"feat_fillet": handler_ok}, "feat_fillet", {"doc": "A"})
        expect(reply["ok"] is False and reply["code"] == "NO_WORK_CARD", reply)
        expect(calls["failed"] == [] and calls["clear"] == 1, calls)

        gate_fail["on"] = False
        reply = fs.run_op({"feat_fillet": handler_ok}, "feat_fillet", {"doc": "A"})
        expect(reply["ok"] is True and reply["data"]["value"] == 1, reply)
        expect(calls["after"] == ["feat_fillet"], calls)
    finally:
        for obj, patch in reversed(saved):
            _restore(obj, patch)
        if frame_saved:
            sys.modules.update(frame_saved)
        else:
            sys.modules.pop("ops_frame", None)


def main():
    with tempfile.TemporaryDirectory(prefix="swforge-bind-") as tmp:
        bind_file = os.path.join(tmp, "doc-bindings.json")
        with _Env(
            SW_FORGE_DOC_GUARD=None,
            SW_FORGE_DOC_BINDINGS=bind_file,
            SW_FORGE_RECOVERY_HINTS="0",
        ):
            test_doc_guard_failed_write()
            test_forge_server_wiring()
    print("PASS regression_failed_write_binding (failed op stamp + wiring)")


if __name__ == "__main__":
    main()