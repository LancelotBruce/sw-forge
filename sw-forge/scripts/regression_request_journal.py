# -*- coding: utf-8 -*-
"""P0 离线回归：写请求幂等账本 + 超时未知不重发 + status 查询（纯离线）。

运行：
  python scripts/regression_request_journal.py

覆盖：
  - request_id 校验 / 自动生成 / 指纹规范化（忽略 request_id/plan/rebind/hash）
  - 内存与 SQLite 持久账本：RUNNING -> SUCCEEDED 重放、FAILED 禁重发、
    异参 REQUEST_CONFLICT、遗留 RUNNING 按死 PID 归并为 UNKNOWN
  - forge_server.run_op：同 ID 成功重放不重复执行 handler；异参冲突；
    失败后同 ID REQUEST_NOT_RETRYABLE；成功回包带 request_id
  - 读 op 不进账本；status 带 request_id 查账本
"""

import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import request_journal as rj  # noqa: E402
import forge_server as fs  # noqa: E402
import sw_com  # noqa: E402
import doc_guard  # noqa: E402
import work_card  # noqa: E402
import geom_assert  # noqa: E402


def test_validation_and_fingerprint():
    assert rj.normalize_request_id(None) == ""
    assert rj.normalize_request_id("  ") == ""
    assert rj.normalize_request_id(" req-1 ") == "req-1"
    assert rj.normalize_request_id(123) == "123"
    for bad in (True, "bad id", "a" * 201, {"x": 1}):
        try:
            rj.normalize_request_id(bad)
        except rj.JournalError as exc:
            assert exc.code == "BAD_REQUEST", exc.code
        else:
            raise AssertionError("非法 request_id 未拒绝: %r" % (bad,))

    a = {"doc": "A", "feature": "F1", "value": 2, "request_id": "req-a",
         "plan": True, "rebind_doc": True, "hash": True}
    b = {"value": 2, "feature": "F1", "doc": "A"}
    assert rj.fingerprint("feat_edit", a) == rj.fingerprint("feat_edit", b)
    assert rj.fingerprint("feat_edit", a) != rj.fingerprint("feat_edit", {"doc": "B", "feature": "F1", "value": 2})
    try:
        rj.fingerprint("x", {"bad": float("nan")})
    except rj.JournalError as exc:
        assert exc.code == "BAD_REQUEST"
    else:
        raise AssertionError("NaN 参数应被指纹拒绝")


def test_memory_state_machine():
    j = rj.OperationJournal(path=None)
    first = j.begin("req-1", "save", {"doc": "A"},)
    assert first["action"] == "run" and first["request_id"] == "req-1"
    # 运行中同 ID 不可重试
    try:
        j.begin("req-1", "save", {"doc": "A"})
    except rj.JournalError as exc:
        assert exc.code == "REQUEST_NOT_RETRYABLE"
        assert exc.details["state"] == "RUNNING"
    else:
        raise AssertionError("RUNNING 应拒绝重发")

    j.finish("req-1", ok=False, error_code="SAVE_FAILED", error_message="disk")
    assert j.lookup("req-1")["state"] == "FAILED"
    try:
        j.begin("req-1", "save", {"doc": "A"})
    except rj.JournalError as exc:
        assert exc.code == "REQUEST_NOT_RETRYABLE"
        assert exc.details["state"] == "FAILED"
    else:
        raise AssertionError("FAILED 应拒绝重发")

    # 已最终失败后，同 ID 异参先报冲突
    try:
        j.begin("req-1", "save", {"doc": "B"})
    except rj.JournalError as exc:
        assert exc.code == "REQUEST_CONFLICT"
    else:
        raise AssertionError("异参应报 REQUEST_CONFLICT")

    # 成功可重放
    j2 = rj.OperationJournal(path=None)
    j2.begin("req-2", "save", {"doc": "A"})
    j2.finish("req-2", reply={"ok": True, "data": {"n": 7}}, ok=True)
    replay = j2.begin("req-2", "save", {"doc": "A"})
    assert replay["action"] == "replay"
    assert replay["reply"] == {"ok": True, "data": {"n": 7}}
    assert j2.lookup("req-2")["replay_available"] is True

    # 未给 ID 时自动生成
    auto = j2.begin("", "export", {"doc": "A"})
    assert auto["action"] == "run" and auto["request_id"].startswith("req-")


def test_sqlite_persistence_and_stale_running():
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "requests.sqlite3")
        j = rj.OperationJournal(path)
        j.begin("req-sql", "save", {"doc": "A"})
        j.finish("req-sql", reply={"ok": True, "data": {"n": 9}}, ok=True)
        assert os.path.isfile(path)
        j2 = rj.OperationJournal(path)
        replay = j2.begin("req-sql", "save", {"doc": "A"})
        assert replay["action"] == "replay" and replay["reply"]["data"]["n"] == 9

        # 模拟上一个进程写完 RUNNING 后被超时杀掉：owner_pid 换成不存在的 PID
        j2.begin("req-stale", "feat_extrude", {"doc": "A"})
        conn = sqlite3.connect(path)
        row = conn.execute("SELECT payload FROM operations WHERE request_id=?",
                           ("req-stale",)).fetchone()
        rec = json.loads(row[0])
        rec["owner_pid"] = 99999999
        conn.execute("UPDATE operations SET payload=? WHERE request_id=?",
                     (json.dumps(rec, ensure_ascii=False), "req-stale"))
        conn.commit()
        conn.close()

        j3 = rj.OperationJournal(path)
        status = j3.lookup("req-stale")
        assert status["state"] == "UNKNOWN", status
        assert status["replay_available"] is False
        try:
            j3.begin("req-stale", "feat_extrude", {"doc": "A"})
        except rj.JournalError as exc:
            assert exc.code == "REQUEST_NOT_RETRYABLE"
            assert exc.details["state"] == "UNKNOWN"
        else:
            raise AssertionError("UNKNOWN 应拒绝重发")


def test_run_op_integration():
    saved = {
        "sw": fs._sw,
        "needed": doc_guard.needed,
        "last_doc": doc_guard.last_doc,
        "last_identity": doc_guard.last_identity,
        "after_op": doc_guard.after_op,
        "card_begin": work_card.begin,
        "card_end": work_card.end,
        "vision": fs._vision_preflight,
        "geom_begin": geom_assert.begin,
        "geom_end": geom_assert.end,
        "begin_batch": sw_com.begin_op_batch,
        "end_batch": sw_com.end_op_batch,
        "record": fs.record_event,
        "own_claim": fs._own_claim,
    }

    calls = {"n": 0}
    fail_once = {"fail": False}

    def handler(args):
        calls["n"] += 1
        if fail_once["fail"]:
            fail_once["fail"] = False
            raise sw_com.SwError("SAVE_FAILED：模拟失败")
        return {"doc": args.get("doc"), "count": calls["n"]}

    ops = {"save": handler, "read_thing": lambda args: {"seen": dict(args)}}

    old_env = os.environ.get("SW_FORGE_LOG")
    os.environ["SW_FORGE_LOG"] = "0"
    try:
        fs._sw = lambda args=None: object()
        doc_guard.needed = lambda *a, **k: False
        doc_guard.last_doc = lambda: None
        doc_guard.last_identity = lambda: None
        doc_guard.after_op = lambda *a, **k: None
        work_card.begin = lambda *a, **k: {"card": None}
        work_card.end = lambda *a, **k: None
        fs._vision_preflight = lambda *a, **k: None
        geom_assert.begin = lambda *a, **k: None
        geom_assert.end = lambda *a, **k: None
        sw_com.begin_op_batch = lambda *a, **k: None
        sw_com.end_op_batch = lambda *a, **k: None
        fs.record_event = lambda *a, **k: None
        fs._own_claim = lambda *a, **k: None
        rj.reset_journal(None)

        # 1) 正常写一次
        r1 = fs.run_op(ops, "save", {"doc": "A", "request_id": "req-op-1"})
        assert r1["ok"] is True and r1["data"]["count"] == 1
        assert r1["request_id"] == "req-op-1" and "idempotent_replay" not in r1
        # 2) 同 ID 同参重放：不执行第二次 handler
        r2 = fs.run_op(ops, "save", {"doc": "A", "request_id": "req-op-1"})
        assert r2["ok"] is True and r2["idempotent_replay"] is True
        assert r2["data"]["count"] == 1 and calls["n"] == 1
        # 3) 同 ID 异参冲突
        r3 = fs.run_op(ops, "save", {"doc": "B", "request_id": "req-op-1"})
        assert r3["ok"] is False and r3["code"] == "REQUEST_CONFLICT"
        assert r3["retryable"] is False and r3["blocked"] is True
        assert r3["request_id"] == "req-op-1"
        # 4) handler 抛错 -> FAILED；同 ID 再发不可重试
        fail_once["fail"] = True
        r4 = fs.run_op(ops, "save", {"doc": "C", "request_id": "req-op-2"})
        assert r4["ok"] is False and r4["code"] == "SAVE_FAILED"
        assert r4["request_id"] == "req-op-2"
        r5 = fs.run_op(ops, "save", {"doc": "C", "request_id": "req-op-2"})
        assert r5["ok"] is False and r5["code"] == "REQUEST_NOT_RETRYABLE"
        assert r5["request_id"] == "req-op-2"
        assert calls["n"] == 2
        # 5) 读 op 不建账本；request_id 不进 handler
        r6 = fs.run_op(ops, "read_thing", {"x": 1, "request_id": "req-read"})
        assert r6["ok"] is True and r6["data"]["seen"] == {"x": 1}
        assert rj.get_journal().lookup("req-read")["state"] == "NOT_FOUND"
        # 6) 不传 request_id 的写 op 也自动落账并回传 ID
        r7 = fs.run_op(ops, "save", {"doc": "D"})
        assert r7["ok"] is True and r7["request_id"].startswith("req-")
        assert rj.get_journal().lookup(r7["request_id"])["state"] == "SUCCEEDED"
    finally:
        fs._sw = saved["sw"]
        doc_guard.needed = saved["needed"]
        doc_guard.last_doc = saved["last_doc"]
        doc_guard.last_identity = saved["last_identity"]
        doc_guard.after_op = saved["after_op"]
        work_card.begin = saved["card_begin"]
        work_card.end = saved["card_end"]
        fs._vision_preflight = saved["vision"]
        geom_assert.begin = saved["geom_begin"]
        geom_assert.end = saved["geom_end"]
        sw_com.begin_op_batch = saved["begin_batch"]
        sw_com.end_op_batch = saved["end_batch"]
        fs.record_event = saved["record"]
        fs._own_claim = saved["own_claim"]
        if old_env is None:
            os.environ.pop("SW_FORGE_LOG", None)
        else:
            os.environ["SW_FORGE_LOG"] = old_env
        rj.reset_journal(None)


def test_status_op_reads_journal():
    import ops_document
    rj.reset_journal(None)
    rj.get_journal().begin("req-status", "save", {"doc": "A"})
    rj.get_journal().finish("req-status", reply={"ok": True, "data": {}}, ok=True)
    data = ops_document.status({"request_id": "req-status"})
    assert data["request"]["request_id"] == "req-status"
    assert data["request"]["state"] == "SUCCEEDED"
    assert data["request"]["replay_available"] is True
    assert "request" not in ops_document.status({})
    rj.reset_journal(None)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()