# -*- coding: utf-8 -*-
"""离线回归：桥层短时预约 lease（/lease、/lease/release、/op leaseToken 拦截）。

不启动子进程、不连 SolidWorks：直接调 swd 的纯状态函数验证语义，
并静态确认 Handler 已接上 /lease、/lease/release 与 leaseToken。
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import time
import uuid

ROOT = pathlib.Path(__file__).resolve().parent.parent
SWD = ROOT / "tools" / "sw-forge-bridge" / "swd.py"


def load_swd():
    spec = importlib.util.spec_from_file_location("swd_under_test", str(SWD))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def expect(cond, msg=""):
    if not cond:
        raise AssertionError(msg or "expect failed")


def reset_lease(swd):
    with swd._JOB_LOCK:
        swd._LEASE.update(holder=None, token=None, createdAt=0.0, expiresAt=0.0)


def test_lease_semantics(swd):
    reset_lease(swd)
    expect(swd.lease_view().get("active") is False, swd.lease_view())

    # 1) 空闲时 A 拿到预约；view 不泄露 token
    a = swd.lease_acquire("golden-regression", ttl_sec=30, wait_sec=0)
    expect(a.get("ok") is True and len(a["data"]["token"]) >= 16, a)
    tok = a["data"]["token"]
    view = swd.lease_view()
    expect(view.get("active") is True and view.get("holder") == "golden-regression", view)
    expect("token" not in view, "lease_view 不能暴露 token")

    # 2) 别人拿不到；同 holder 重入幂等且延长
    b = swd.lease_acquire("other-session", ttl_sec=10, wait_sec=0)
    expect(b.get("ok") is False and b.get("code") == "BUSY" and b.get("lease") is True
           and b.get("leaseHolder") == "golden-regression", b)
    a2 = swd.lease_acquire("golden-regression", ttl_sec=60, wait_sec=0)
    expect(a2.get("ok") is True and a2["data"]["token"] == tok and a2["data"].get("reused") is True, a2)

    # 3) /op 没带 token 或 token 不对都被 lease 拦在派发前（不会创建 job/子进程）
    for bad in (None, "wrong-token"):
        r = swd.job_submit("status", {}, timeout=1, window=0, lease_token=bad)
        expect(r.get("ok") is False and r.get("code") == "BUSY" and r.get("lease") is True, r)
    expect(swd._ACTIVE["id"] is None, "被 lease 拒绝时不应创建活动 job")

    # 4) 释放必须持有者 token
    bad_rel = swd.lease_release("wrong-token")
    expect(bad_rel.get("ok") is False and bad_rel.get("code") == "LEASE_NOT_OWNED", bad_rel)
    expect(swd.lease_view().get("active") is True, "错 token 不应释放")
    rel = swd.lease_release(tok)
    expect(rel.get("ok") is True and rel["data"].get("released") is True, rel)
    expect(swd.lease_view().get("active") is False, "释放后应失效")

    # 5) 释放后别人可拿；过期自动失效
    c = swd.lease_acquire("other-session", ttl_sec=10, wait_sec=0)
    expect(c.get("ok") is True, c)
    with swd._JOB_LOCK:
        swd._LEASE["expiresAt"] = time.time() - 1
    expect(swd.lease_view().get("active") is False, "过期 lease 应视为无效")
    d = swd.lease_acquire("third-session", ttl_sec=10, wait_sec=0)
    expect(d.get("ok") is True and d["data"]["holder"] == "third-session", d)

    # 6) 有活动 job 时不给预约（不等时立即 BUSY）
    reset_lease(swd)
    fake = swd.Job("status", {}, 1)
    fake.startedAt = time.time()
    swd._JOBS[fake.id] = fake
    swd._ACTIVE["id"] = fake.id
    try:
        r = swd.lease_acquire("golden-regression", ttl_sec=10, wait_sec=0)
        expect(r.get("ok") is False and r.get("code") == "BUSY" and r.get("activeOp") == "status", r)
    finally:
        swd._JOBS.pop(fake.id, None)
        swd._ACTIVE["id"] = None
        reset_lease(swd)


def test_http_wiring():
    src = SWD.read_text(encoding="utf-8", errors="replace")
    expect('path == "/lease"' in src and 'path == "/lease/release"' in src, "缺 /lease 路由")
    expect("lease_token=body.get(\"leaseToken\")" in src, "/op 未透传 leaseToken")
    expect('"lease": lease_view()' in src, "/health 未暴露 lease 视图")
    expect("def lease_acquire(" in src and "def lease_release(" in src, "缺 lease 函数")


def main():
    swd = load_swd()
    test_lease_semantics(swd)
    test_http_wiring()
    print("PASS regression_bridge_lease (lease 获取/重入/拦截/释放/过期/活动 job 阻塞 + 路由接线)")


if __name__ == "__main__":
    main()