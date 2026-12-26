# -*- coding: utf-8 -*-
"""离线回归：T34 恢复建议接线（不连 SolidWorks、不起桥）。

校验两件事：
  1. `forge_server._attach_recovery` 只在失败回包上补 `recovery`，不覆盖已有字段、
     不改 ok/data，异常时静默跳过；开关 SW_FORGE_RECOVERY_HINTS=0 可整体关掉。
  2. 真正走 `run_op` 的三条失败路径（UNKNOWN_OP / POLICY_BLOCKED / SwError+PY_ERROR）
     都带上了 `recovery`，且原有 code/message/data/retryable 语义不变。

用法：
    D:\\Python\\python.exe scripts\\regression_recovery_wiring.py
"""

import json
import os
import sys
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server as fs  # noqa: E402
import recovery_policy as rp  # noqa: E402
import sw_com  # noqa: E402


def _patch(obj, **changes):
    saved = {}
    for key, value in changes.items():
        saved[key] = getattr(obj, key)
        setattr(obj, key, value)
    return saved


def _restore(obj, saved):
    for key, value in saved.items():
        setattr(obj, key, value)


class _Env(object):
    """临时改环境变量，退出时还原。"""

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


class Skip(Exception):
    pass


def test_success_reply_untouched():
    reply = {"ok": True, "data": {"x": 1}}
    out = fs._attach_recovery(dict(reply), "inspect")
    assert out == reply, out
    assert "recovery" not in out


def test_failure_kinds_mapped():
    cases = {
        "POLICY_BLOCKED": ("policy_blocked", "block", False),
        "OPERATION_TIMEOUT": ("user_action_required", "user_action", False),
        "BAD_REQUEST": ("invalid_argument", "replan", False),
        "SW_COM_BUSY": ("transient", "retry", True),
        "PY_ERROR": ("fatal", "fail", False),
        "SAVE_PRECHECK_FAILED": ("verification_failed", "replan", False),
    }
    for code, (kind, decision, retryable) in cases.items():
        reply = fs._attach_recovery({"ok": False, "code": code, "message": "x"}, "inspect")
        rec = reply.get("recovery")
        assert rec, (code, reply)
        assert rec["error_kind"] == kind, (code, rec)
        assert rec["decision"] == decision, (code, rec)
        assert rec["retryable"] is retryable, (code, rec)
        assert rec["schema_version"] == rp.SCHEMA
        json.dumps(reply, ensure_ascii=False)


def test_unknown_op_carries_capability_gap():
    reply = fs._attach_recovery({"ok": False, "code": "UNKNOWN_OP", "message": "x"}, "feat_gdt")
    gap = reply["recovery"].get("capability_gap")
    assert gap and gap["code"] == "CAPABILITY_GAP", reply
    assert gap["missing"] == "feat_gdt", gap
    assert gap["retryable"] is False, gap


def test_attempts_passthrough_and_existing_recovery_kept():
    out = fs._attach_recovery(
        {"ok": False, "code": "SW_COM_BUSY", "attempts": 2, "max_retries": 2}, "inspect")
    assert out["recovery"]["decision"] == "fail", out
    assert "TRANSIENT_RETRY_EXHAUSTED" in out["recovery"]["reasons"], out

    keep = {"ok": False, "code": "BAD_REQUEST", "recovery": {"decision": "custom"}}
    assert fs._attach_recovery(keep, "inspect")["recovery"] == {"decision": "custom"}


def test_switch_off_and_internal_failure_are_silent():
    with _Env(SW_FORGE_RECOVERY_HINTS="0"):
        reply = fs._attach_recovery({"ok": False, "code": "BAD_REQUEST"}, "inspect")
        assert "recovery" not in reply, reply
    with _Env(SW_FORGE_RECOVERY_HINTS=None):
        reply = fs._attach_recovery({"ok": False, "code": "BAD_REQUEST"}, "inspect")
        assert reply["recovery"]["decision"] == "replan", reply

    saved = _patch(rp, decide=lambda payload: (_ for _ in ()).throw(RuntimeError("boom")))
    try:
        with _Env(SW_FORGE_RECOVERY_HINTS=None):
            reply = fs._attach_recovery({"ok": False, "code": "BAD_REQUEST"}, "inspect")
        assert reply == {"ok": False, "code": "BAD_REQUEST"}, reply
    finally:
        _restore(rp, saved)

    saved = _patch(fs.support_levels, level=lambda name: (_ for _ in ()).throw(KeyError(name)))
    try:
        with _Env(SW_FORGE_RECOVERY_HINTS=None):
            reply = fs._attach_recovery({"ok": False, "code": "BAD_REQUEST"}, "nosuchop")
        assert reply["recovery"]["decision"] == "replan", reply
    finally:
        _restore(fs.support_levels, saved)


class _RunOpEnv(object):
    """把 run_op 的守卫/录制/批量标志替换成空实现，只留派发与错误映射。"""

    def __init__(self, read_only=False):
        self.read_only = read_only
        self.saved = []

    def __enter__(self):
        self.saved.append((fs.doc_guard, _patch(fs.doc_guard,
                                               read_only=lambda: self.read_only,
                                               needed=lambda op, args: False,
                                               last_doc=lambda: None,
                                               last_identity=lambda: None,
                                               begin_read_display=lambda op, args: {},
                                               after_read_display=lambda ctx: None)))
        self.saved.append((fs, _patch(fs,
                                      record_event=lambda *a, **k: None,
                                      _sw=lambda args: object(),
                                      _own_snapshot=lambda args: None)))
        self.saved.append((fs.sw_com, _patch(fs.sw_com,
                                            begin_op_batch=lambda *a, **k: None,
                                            end_op_batch=lambda *a, **k: None)))
        self.saved.append((fs.work_card, _patch(fs.work_card,
                                               begin=lambda *a, **k: {"card": None},
                                               end=lambda ctx, reply: None)))
        self.saved.append((fs.geom_assert, _patch(fs.geom_assert,
                                                 begin=lambda *a, **k: None,
                                                 end=lambda ctx, reply: None)))
        fake_frame = SimpleNamespace(sticky_rehide=lambda: None)
        self._frame_saved = {k: v for k, v in sys.modules.items() if k == "ops_frame"}
        sys.modules["ops_frame"] = fake_frame
        return self

    def __exit__(self, *exc):
        for obj, saved in reversed(self.saved):
            _restore(obj, saved)
        if self._frame_saved:
            sys.modules.update(self._frame_saved)
        else:
            sys.modules.pop("ops_frame", None)
        return False


def test_run_op_unknown_op_is_annotated():
    with _Env(SW_FORGE_RECOVERY_HINTS=None), _RunOpEnv():
        reply = fs.run_op({}, "no_such_op", {})
    assert reply["code"] == "UNKNOWN_OP", reply
    assert reply["recovery"]["decision"] == "replan", reply
    assert reply["recovery"]["capability_gap"]["missing"] == "no_such_op", reply


def test_run_op_sw_error_and_py_error_are_annotated():
    def boom_bad_request(args):
        raise sw_com.SwError("BAD_REQUEST：缺 doc")

    def boom_with_data(args):
        err = sw_com.SwError("SAVE_PRECHECK_FAILED：特征有错误")
        err.data = {"blockers": ["FEATURE_ERRORS：1 个特征有错误"]}
        raise err

    def boom_py(args):
        raise RuntimeError("kaboom")

    with _Env(SW_FORGE_RECOVERY_HINTS=None), _RunOpEnv():
        r1 = fs.run_op({"inspect": boom_bad_request}, "inspect", {})
        r2 = fs.run_op({"save": boom_with_data}, "save", {})
        r3 = fs.run_op({"inspect": boom_py}, "inspect", {})

    assert r1["code"] == "BAD_REQUEST" and r1["message"] == "缺 doc", r1
    assert r1["recovery"]["error_kind"] == "invalid_argument", r1

    assert r2["code"] == "SAVE_PRECHECK_FAILED", r2
    assert r2["data"]["blockers"], r2
    assert r2["recovery"]["decision"] == "replan", r2

    assert r3["code"] == "PY_ERROR" and "kaboom" in r3["message"], r3
    assert r3["recovery"]["decision"] == "fail", r3


def test_run_op_read_only_block_is_annotated():
    called = {"n": 0}

    def handler(args):
        called["n"] += 1
        return {"ok": True}

    with _Env(SW_FORGE_RECOVERY_HINTS=None), _RunOpEnv(read_only=True):
        reply = fs.run_op({"save": handler}, "save", {"doc": "A"})
    assert reply["code"] == "POLICY_BLOCKED" and reply["blocked"] is True, reply
    assert reply["reason"] == "READ_ONLY_MODE", reply
    assert reply["recovery"]["decision"] == "block", reply
    assert called["n"] == 0, "只读模式不得派发写 op"


def test_success_path_has_no_recovery():
    with _Env(SW_FORGE_RECOVERY_HINTS=None), _RunOpEnv():
        reply = fs.run_op({"inspect": lambda args: {"ok": True, "value": 1}}, "inspect", {})
    assert reply["ok"] is True and reply["data"]["value"] == 1, reply
    assert "recovery" not in reply, reply


def test_mcp_failure_payload_keeps_recovery():
    try:
        import forge_mcp as fm
    except Exception as exc:  # noqa: BLE001
        raise Skip("forge_mcp 不可导入（%s），本机不验 MCP 透传" % exc)
    reply = {"ok": False, "code": "BAD_REQUEST", "message": "缺 doc",
             "recovery": {"decision": "replan"}, "retryable": False}
    saved = _patch(fm.fs, run_op=lambda ops, op, payload: reply)
    try:
        out = fm._run_op_payload("sw_x", "save", {})
    finally:
        _restore(fm.fs, saved)
    text = out["content"][0]["text"]
    body = json.loads(text)
    assert body["recovery"]["decision"] == "replan", body
    assert body["retryable"] is False and body["op"] == "save", body
    assert out["isError"] is True, out


def main():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        try:
            fn()
        except Skip as exc:
            print("SKIP", fn.__name__, "—", exc)
            continue
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()
