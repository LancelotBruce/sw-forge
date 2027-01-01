# -*- coding: utf-8 -*-
"""离线回归：sw-bridge 单实例守卫（禁止同机起第二个桥并发操作 SolidWorks COM）。

不启动真实桥/不连 SolidWorks：
  1. 单实例文件锁同进程二次获取必须失败，关闭旧句柄后可重新获取；
  2. _bridge_on_port 能从 /health 认出本桥，空端口返回 None；
  3. 源码静态确认 main() 在 bind 前做已存在桥探测与文件锁，并记录 daemon_refused。
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
SWD = ROOT / "tools" / "sw-forge-bridge" / "swd.py"


def load_swd():
    spec = importlib.util.spec_from_file_location("swd_under_test_single", str(SWD))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def expect(cond, msg=""):
    if not cond:
        raise AssertionError(msg or "expect failed")


def test_lock(swd):
    old_dir = swd.EVENTS_DIR
    old_fh = swd._BRIDGE_LOCK_FH
    with tempfile.TemporaryDirectory(prefix="swd_lock_test_") as tmp:
        swd.EVENTS_DIR = pathlib.Path(tmp)
        swd._BRIDGE_LOCK_FH = None
        try:
            ok1, msg1 = swd._acquire_bridge_single_instance_lock()
            expect(ok1 is True, "第一次获取锁应成功：%s" % msg1)
            first_fh = swd._BRIDGE_LOCK_FH
            # 模拟另一个进程：模块全局归零后用新句柄再抢同一把锁
            swd._BRIDGE_LOCK_FH = None
            ok2, msg2 = swd._acquire_bridge_single_instance_lock()
            expect(ok2 is False, "第二个桥应被单实例锁拒绝")
            expect("sw-bridge" in msg2, "拒绝信息应说明已有桥：%s" % msg2)
            swd._BRIDGE_LOCK_FH = first_fh
            first_fh.close()
            swd._BRIDGE_LOCK_FH = None
            ok3, msg3 = swd._acquire_bridge_single_instance_lock()
            expect(ok3 is True, "旧桥退出释放锁后应可重新启动：%s" % msg3)
            swd._BRIDGE_LOCK_FH.close()
        finally:
            swd._BRIDGE_LOCK_FH = old_fh if old_fh is not None else None
            swd.EVENTS_DIR = old_dir


def test_health_probe(swd):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"ok": True, "data": {"daemon": "up", "port": self.server.server_port, "pid": 1234}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # noqa: D401
            return

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        hit = swd._bridge_on_port(port)
        expect(hit and hit.get("port") == port and hit.get("pid") == 1234, "未认出测试桥：%s" % hit)
    finally:
        srv.shutdown()
        srv.server_close()
    expect(swd._bridge_on_port(port, timeout=0.1) is None, "端口关闭后不应再认出桥")


def test_wiring():
    src = SWD.read_text(encoding="utf-8", errors="replace")
    expect("def _acquire_bridge_single_instance_lock(" in src, "缺单实例锁函数")
    expect("def _bridge_on_port(" in src and "def _existing_bridge_info(" in src, "缺已有桥探测函数")
    main_src = src[src.rfind("def main():"):]
    expect(main_src.index("_existing_bridge_info") < main_src.index("_bind(PORT_CANDIDATES)"),
           "main 必须先探测已有桥再 bind")
    expect(main_src.index("_acquire_bridge_single_instance_lock") < main_src.index("_bind(PORT_CANDIDATES)"),
           "main 必须先拿单实例锁再 bind")
    expect('event("daemon_refused"' in main_src and "return 3" in main_src, "拒绝启动需记事件并非零退出")


def main():
    swd = load_swd()
    test_lock(swd)
    test_health_probe(swd)
    test_wiring()
    print("PASS regression_bridge_single_instance (单实例锁/已有桥探测/启动接线)")


if __name__ == "__main__":
    main()
