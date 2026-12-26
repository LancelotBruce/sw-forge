# -*- coding: utf-8 -*-
"""SW_FORGE_READ_ONLY 服务端只读总闸离线回归（不连 SolidWorks）。

覆盖：
  - doc_guard.read_only() 环境变量解析（默认关，1/true/yes/on 开）；
  - SW_FORGE_READ_ONLY=1 时 risk=write 的 op 在连 SW / 派发 / 取快照前被拦，
    返回结构化 POLICY_BLOCKED + reason=READ_ONLY_MODE + blocked/retryable；
  - 只读 op 仍放行，handler 正常执行；
  - 默认关闭时不拦截 export 等原本不被 doc_guard.is_write 管的 op。

    python scripts/regression_read_only_gate.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import doc_guard  # noqa: E402
import forge_server  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class EnvPatch:
    def __init__(self, value):
        self.value = value
        self.old = None
        self.had = False

    def __enter__(self):
        self.had = "SW_FORGE_READ_ONLY" in os.environ
        self.old = os.environ.get("SW_FORGE_READ_ONLY")
        if self.value is None:
            os.environ.pop("SW_FORGE_READ_ONLY", None)
        else:
            os.environ["SW_FORGE_READ_ONLY"] = str(self.value)
        return self

    def __exit__(self, *exc):
        if self.had:
            os.environ["SW_FORGE_READ_ONLY"] = self.old
        else:
            os.environ.pop("SW_FORGE_READ_ONLY", None)


def main():
    for raw in ("1", "true", "TRUE", "yes", "on", " On "):
        with EnvPatch(raw):
            expect(doc_guard.read_only() is True, f"read_only({raw!r}) 应为 True")
    for raw in (None, "", "0", "off", "false", "no"):
        with EnvPatch(raw):
            expect(doc_guard.read_only() is False, f"read_only({raw!r}) 应为 False")

    events = []
    old_record = forge_server.record_event
    old_sw = forge_server._sw
    forge_server.record_event = lambda op, args, reply, t0: events.append((op, dict(reply)))
    forge_server._sw = lambda args: (_ for _ in ()).throw(AssertionError("只读总闸不应连接 SW"))
    try:
        called = []

        def handler(args):
            called.append(args)
            return {"ok": True, "echo": args}

        with EnvPatch("1"):
            # 原先被 discovery 误标只读的产物写 op，以及普通写 op，一律拦截。
            for op, args in (
                ("export", {"doc": "x", "path": "C:/tmp/out.step"}),
                ("drawing", {"doc": "x"}),
                ("bom", {"doc": "x"}),
                ("build", {"doc": "x", "steps": [{"op": "sketch", "entities": [{"type": "circle"}]}]}),
                ("units", {"doc": "x", "linear": "mm"}),
                ("view", {"doc": "x", "out": "C:/tmp/v.png"}),
            ):
                called.clear()
                reply = forge_server.run_op({op: handler}, op, args)
                expect(called == [], f"{op} 在只读模式下不应调用 handler")
                expect(reply["ok"] is False, reply)
                expect(reply["code"] == "POLICY_BLOCKED", reply)
                expect(reply["reason"] == "READ_ONLY_MODE", reply)
                expect("READ_ONLY_MODE" in reply["message"], reply)
                expect(reply["blocked"] is True and reply["retryable"] is False, reply)
                expect(reply["retry_hint"], reply)
            expect([e[0] for e in events] == [
                "export", "drawing", "bom", "build", "units", "view"
            ], f"拦截事件未完整记账: {events}")

            # 纯读 op 放行；handler 正常返回。
            called.clear()
            ok = forge_server.run_op({"gb_lookup": handler}, "gb_lookup", {"query": "m6"})
            expect(ok.get("ok") is True, ok)
            expect(len(called) == 1, f"只读 op 未执行 handler: {called}")

            # units 无 setter 仍是只读，允许。
            called.clear()
            u = forge_server.run_op({"units": handler}, "units", {"doc": "x"})
            expect(u.get("ok") is True and len(called) == 1, u)

        # 默认关闭：export 不被 read_only 拦截，handler 正常执行。
        called.clear()
        events.clear()
        with EnvPatch(None):
            got = forge_server.run_op({"export": handler}, "export", {"doc": "x"})
        expect(got.get("ok") is True and len(called) == 1, got)
        expect(all(e[1].get("code") != "POLICY_BLOCKED" for e in events), events)
    finally:
        forge_server.record_event = old_record
        forge_server._sw = old_sw

    print("PASS regression_read_only_gate (env + 6 blocked write ops + 2 read ops + default off)")


if __name__ == "__main__":
    main()