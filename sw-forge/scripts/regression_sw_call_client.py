# -*- coding: utf-8 -*-
"""scripts/sw_call.py 离线回归（不连 SolidWorks/真实桥）。

用本地临时 HTTP 服务模拟 /op、/job 与 /lease，覆盖：
  直返 ok、pending→/job 轮询（顶层与嵌套 data.jobId）、BUSY 按 retryAfterSec 重试后成功、
  BUSY 预算耗尽、job 等待超时带 jobId、桥不可达、.bridge-port 解析、CLI 单条/批处理停止/allow_fail、
  请求体 timeout/leaseToken、lease 申请/释放/占用冲突与 CLI --op-timeout/--lease-holder。

运行：
  python scripts/regression_sw_call_client.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sw_call  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeBridge:
    """线程化本地假桥，路由由 op 名决定；state 保留跨请求计数。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []
        self.posts = {}
        self.op_bodies = []
        self.jobs = {}
        self.job_polls = {}
        self.lease_holder = None
        self.lease_token = None
        self.lease_releases = []
        self.server = None
        self.thread = None
        self.url = None

    def __enter__(self):
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                parsed = urlparse(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
                if parsed.path == "/lease":
                    holder = body.get("holder")
                    with bridge.lock:
                        if (bridge.lease_holder and bridge.lease_holder != holder
                                and not body.get("waitSec")):
                            reply = {"ok": False, "code": "BUSY", "busy": True, "lease": True,
                                     "leaseHolder": bridge.lease_holder, "retryAfterSec": 1}
                        else:
                            if not bridge.lease_holder:
                                bridge.lease_holder = holder
                                bridge.lease_token = "tok-1"
                            reply = {"ok": True, "data": {
                                "holder": bridge.lease_holder, "token": bridge.lease_token,
                                "ttlSec": body.get("ttlSec"), "reused": False}}
                    return self._send(200, reply)
                if parsed.path == "/lease/release":
                    token = body.get("token")
                    with bridge.lock:
                        bridge.lease_releases.append(token)
                        if bridge.lease_token and token == bridge.lease_token:
                            bridge.lease_holder = None
                            bridge.lease_token = None
                            reply = {"ok": True, "data": {"released": True, "token": token}}
                        else:
                            reply = {"ok": False, "code": "LEASE_NOT_OWNED"}
                    return self._send(200, reply)
                if parsed.path != "/op":
                    return self._send(404, {"ok": False, "code": "NOT_FOUND"})
                op = body.get("op")
                args = body.get("args") or {}
                with bridge.lock:
                    bridge.requests.append((op, args))
                    bridge.op_bodies.append((op, body))
                    cnt = bridge.posts.get(op, 0) + 1
                    bridge.posts[op] = cnt
                if op == "echo":
                    return self._send(200, {"ok": True, "data": {"echo": args}})
                if op == "fail":
                    return self._send(200, {"ok": False, "code": "BAD_REQUEST", "message": "nope"})
                if op == "busy_once":
                    if cnt == 1:
                        return self._send(200, {"ok": False, "code": "BUSY", "busy": True,
                                                "retryAfterSec": 0.05})
                    return self._send(200, {"ok": True, "data": {"afterBusy": cnt - 1}})
                if op == "busy_always":
                    return self._send(200, {"ok": False, "code": "BUSY", "busy": True,
                                            "retryAfterSec": 0.03})
                if op == "pending":
                    bridge.jobs["job1"] = 0
                    return self._send(200, {"ok": True, "pending": True, "jobId": "job1", "data": None})
                if op == "nested_pending":
                    bridge.jobs["job2"] = 0
                    return self._send(200, {"ok": True, "data": {"jobId": "job2", "state": "running"}})
                if op == "poll_timeout":
                    bridge.jobs["job3"] = 0
                    return self._send(200, {"ok": True, "pending": True, "jobId": "job3", "data": None})
                return self._send(200, {"ok": False, "code": "UNKNOWN_OP", "message": str(op)})

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path != "/job":
                    return self._send(404, {"ok": False, "code": "NOT_FOUND"})
                q = parse_qs(parsed.query)
                jid = (q.get("jobId") or [""])[0]
                with bridge.lock:
                    bridge.requests.append(("__job__", {"jobId": jid}))
                    bridge.job_polls[jid] = bridge.job_polls.get(jid, 0) + 1
                    poll = bridge.job_polls[jid]
                if jid == "job1":
                    if poll < 2:
                        return self._send(200, {"ok": True, "data": {"state": "running"}})
                    return self._send(200, {"ok": True, "data": {
                        "state": "done", "result": {"ok": True, "data": {"polled": True, "polls": poll}}}})
                if jid == "job2":
                    return self._send(200, {"ok": True, "data": {
                        "state": "done", "result": {"ok": True, "data": {"nested": True}}}})
                if jid == "job3":
                    return self._send(200, {"ok": True, "data": {"state": "running"}})
                return self._send(200, {"ok": False, "code": "JOB_NOT_FOUND", "jobId": jid})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        return self

    def __exit__(self, *exc):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
        return False


def test_direct_echo():
    with FakeBridge() as fb:
        r = sw_call.call_op("echo", {"a": 1, "b": "中文"}, base_url=fb.url, max_wait=3)
        expect(r.get("ok") is True, r)
        expect(r["data"]["echo"] == {"a": 1, "b": "中文"}, r)


def test_pending_polled_to_result():
    with FakeBridge() as fb:
        r = sw_call.call_op("pending", {}, base_url=fb.url, max_wait=3, poll_wait=1,
                            poll_interval=0.01)
        expect(r.get("ok") is True and r["data"]["polled"] is True, r)
        expect(r["data"]["polls"] >= 2 and fb.job_polls.get("job1", 0) >= 2, (r, fb.job_polls))
        expect(len(fb.posts) == 1 and fb.posts.get("pending") == 1, "不应重复提交 pending op")
        path = fb.url + "/nope"
        bad = sw_call._http_json(path, timeout=2)
        expect(bad.get("ok") is False and (bad.get("httpStatus") == 404
                                           or bad.get("code") == "HTTP_404"), bad)


def test_nested_pending_polled():
    with FakeBridge() as fb:
        r = sw_call.call_op("nested_pending", {}, base_url=fb.url, max_wait=3,
                            poll_wait=1, poll_interval=0.01)
        expect(r.get("ok") is True and r["data"]["nested"] is True, r)


def test_busy_retried_then_ok():
    with FakeBridge() as fb:
        t0 = time.monotonic()
        r = sw_call.call_op("busy_once", {}, base_url=fb.url, max_wait=2, busy_sleep=0.05)
        dt = time.monotonic() - t0
        expect(r.get("ok") is True and r["data"]["afterBusy"] == 1, r)
        expect(fb.posts.get("busy_once") == 2, fb.posts)
        expect(dt >= 0.04, dt)


def test_busy_budget_timeout():
    with FakeBridge() as fb:
        r = sw_call.call_op("busy_always", {}, base_url=fb.url, max_wait=0.22, busy_sleep=0.05)
        expect(r.get("ok") is False and r.get("code") == "CLIENT_BUSY_TIMEOUT", r)
        expect(r.get("busyRetries", 0) >= 1 and r.get("lastBusy", {}).get("code") == "BUSY", r)
        # T32/T11：遇忙是“未提交可重试”，不与结果未知混淆
        expect(r.get("outcome") == "NOT_SUBMITTED" and r.get("submitted") is False, r)
        expect(r.get("retryable") is True and r.get("requires_outcome_check") is False, r)


def test_job_poll_timeout_returns_job_id():
    with FakeBridge() as fb:
        r = sw_call.call_op("poll_timeout", {}, base_url=fb.url, max_wait=0.2,
                            poll_wait=1, poll_interval=0.02)
        expect(r.get("ok") is False and r.get("code") == "CLIENT_WAIT_TIMEOUT", r)
        expect(r.get("jobId") == "job3", r)
        expect(fb.posts.get("poll_timeout") == 1, "等待超时后不得重发 op")


def test_bridge_unreachable():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    r = sw_call.call_op("status", {}, base_url="http://127.0.0.1:%d" % port, max_wait=2)
    expect(r.get("ok") is False and r.get("code") in ("BRIDGE_UNREACHABLE", "BRIDGE_TIMEOUT"), r)


def test_bridge_port_resolution_from_home():
    old_home = os.environ.get("SW_FORGE_HOME")
    old_url = os.environ.get("SW_FORGE_BRIDGE_URL")
    old_dir = os.environ.get("SW_FORGE_BRIDGE_DIR")
    try:
        os.environ.pop("SW_FORGE_BRIDGE_URL", None)
        os.environ.pop("SW_FORGE_BRIDGE_DIR", None)
        with tempfile.TemporaryDirectory() as td:
            bp = Path(td) / "tools" / "sw-forge-bridge" / ".bridge-port"
            bp.parent.mkdir(parents=True)
            bp.write_text("51234\n", encoding="utf-8")
            os.environ["SW_FORGE_HOME"] = td
            expect(sw_call.default_base_url() == "http://127.0.0.1:51234",
                   sw_call.default_base_url())
            os.environ["SW_FORGE_BRIDGE_URL"] = "http://127.0.0.1:60001/"
            expect(sw_call.default_base_url() == "http://127.0.0.1:60001",
                   sw_call.default_base_url())
    finally:
        for key, old in (("SW_FORGE_HOME", old_home), ("SW_FORGE_BRIDGE_URL", old_url),
                         ("SW_FORGE_BRIDGE_DIR", old_dir)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def test_cli_single_and_batch():
    with FakeBridge() as fb:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = sw_call.main(["--base-url", fb.url, "--op", "echo",
                                 "--args", '{"x":1}', "--max-chars", "0"])
        expect(code == 0 and '"echo": {"x": 1}' in buf.getvalue(), (code, buf.getvalue()))

        # 首项失败且未 allow_fail：停，不执行第二项
        payload = [{"op": "fail"}, {"op": "echo", "args": {"should": "not-run"}}]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump(payload, tf)
            p1 = tf.name
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = sw_call.main(["--base-url", fb.url, "--file", p1])
            expect(code == 1 and "=== 1 " not in buf.getvalue(), (code, buf.getvalue()))
            expect(("echo", {"should": "not-run"}) not in fb.requests, fb.requests)
        finally:
            os.unlink(p1)

        # allow_fail:true：失败项继续执行下一项，但整体仍退出 1
        payload = [{"op": "fail", "allow_fail": True},
                   {"op": "echo", "args": {"after": "fail-allowed"}}]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump(payload, tf)
            p2 = tf.name
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = sw_call.main(["--base-url", fb.url, "--file", p2])
            out = buf.getvalue()
            expect(code == 1 and "=== 1 echo ok=True" in out
                   and "fail-allowed" in out, (code, out))
        finally:
            os.unlink(p2)

        # 参数错误退出 2
        buf = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = sw_call.main(["--file", "/no/such/file.json"])
        expect(code == 2 and "参数/输入错误" in err.getvalue(), (code, err.getvalue()))


def test_op_timeout_and_lease_token_in_body():
    with FakeBridge() as fb:
        r = sw_call.call_op("echo", {"x": 1}, base_url=fb.url, max_wait=3,
                            op_timeout=1234, lease_token="tok-abc")
        expect(r.get("ok") is True, r)
        body = fb.op_bodies[-1][1]
        expect(body.get("timeout") == 1234 and body.get("leaseToken") == "tok-abc", body)
        # 未指定时不发送这两个扩展字段，保持旧行为
        sw_call.call_op("echo", {}, base_url=fb.url, max_wait=3)
        plain = fb.op_bodies[-1][1]
        expect("timeout" not in plain and "leaseToken" not in plain, plain)


def test_lease_helpers_and_conflict():
    with FakeBridge() as fb:
        with sw_call.lease("holder-a", ttl_sec=60, wait_sec=0, base_url=fb.url) as token:
            expect(token == "tok-1" and fb.lease_holder == "holder-a", (token, fb.lease_holder))
            r = sw_call.call_op("echo", {"leased": True}, base_url=fb.url, max_wait=3,
                                lease_token=token)
            expect(r.get("ok") is True, r)
            expect(fb.op_bodies[-1][1].get("leaseToken") == "tok-1", fb.op_bodies[-1])
            other = sw_call.lease_acquire("holder-b", ttl_sec=10, wait_sec=0, base_url=fb.url)
            expect(other.get("ok") is False and other.get("code") == "BUSY"
                   and other.get("leaseHolder") == "holder-a", other)
        expect(fb.lease_token is None and fb.lease_releases == ["tok-1"],
               (fb.lease_token, fb.lease_releases))
        # 无 lease 时 release 返回 LEASE_NOT_OWNED，不抛异常
        bad = sw_call.lease_release("tok-1", base_url=fb.url)
        expect(bad.get("ok") is False and bad.get("code") == "LEASE_NOT_OWNED", bad)


def test_cli_op_timeout_and_lease():
    with FakeBridge() as fb:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = sw_call.main(["--base-url", fb.url, "--op", "echo", "--args", '{"y":2}',
                                 "--op-timeout", "77", "--lease-holder", "cli-holder",
                                 "--lease-ttl", "60", "--max-chars", "0"])
        expect(code == 0, (code, buf.getvalue()))
        body = fb.op_bodies[-1][1]
        expect(body.get("timeout") == 77 and body.get("leaseToken") == "tok-1", body)
        expect(fb.lease_token is None and fb.lease_releases == ["tok-1"],
               (fb.lease_token, fb.lease_releases))


def main():
    tests = [
        test_direct_echo,
        test_pending_polled_to_result,
        test_nested_pending_polled,
        test_busy_retried_then_ok,
        test_busy_budget_timeout,
        test_job_poll_timeout_returns_job_id,
        test_bridge_unreachable,
        test_bridge_port_resolution_from_home,
        test_cli_single_and_batch,
        test_op_timeout_and_lease_token_in_body,
        test_lease_helpers_and_conflict,
        test_cli_op_timeout_and_lease,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("ALL PASS %d" % len(tests))


if __name__ == "__main__":
    main()
