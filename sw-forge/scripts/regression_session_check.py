# -*- coding: utf-8 -*-
"""doctor --live 的 SW/桥 Windows SessionId 一致性检查离线回归（不连桥、不连 SW）。

    python scripts/regression_session_check.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import health_checks  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def with_patches(patches, fn):
    old = {name: getattr(health_checks, name) for name in patches}
    try:
        for name, value in patches.items():
            setattr(health_checks, name, value)
        return fn()
    finally:
        for name, value in old.items():
            setattr(health_checks, name, value)


def match(items, check_id):
    return [c for c in items if c.get("id") == check_id]


def case_session_mismatch_detected_on_status_failure():
    sessions = {8880: 1, 4321: 6}
    probes = {
        "_http_json": lambda url, payload=None, timeout=5.0: {
            "ok": True, "data": {"ready": True, "pid": 8880, "opCount": 140}},
        "_bridge_op": lambda port, op, args=None, timeout=20, window=12: {
            "ok": False, "code": "SW_NOT_RUNNING", "message": "SW 未运行"},
        "_windows_session_id": lambda pid: sessions.get(int(pid)),
        "_find_process_pids": lambda name: [4321] if name.lower() == "sldworks.exe" else [],
        "find_sw_exe": lambda: r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe",
    }
    checks = with_patches(probes, lambda: health_checks.probe_live_checks(port=47901))
    sess = match(checks, "sw_session")
    expect(len(sess) == 1, checks)
    expect(sess[0]["status"] == "fail" and sess[0]["code"] == "SW_SESSION_MISMATCH", sess[0])
    text = sess[0]["message"] + sess[0]["remediation"]
    expect("Session 1" in text and "Session 6" in text and "Start-Process" in text, sess[0])
    expect(any(c["id"] == "sw_live" and c["status"] == "fail" for c in checks), checks)


def case_same_session_ok():
    sessions = {8880: 1, 4321: 1}
    probes = {
        "_http_json": lambda url, payload=None, timeout=5.0: {
            "ok": True, "data": {"ready": True, "pid": 8880, "opCount": 140}},
        "_bridge_op": lambda port, op, args=None, timeout=20, window=12: {
            "ok": True, "data": {
                "sw": "运行中", "docCount": 1, "instance": {"processId": 4321},
                "hostVersion": {"allowed": True, "verified": True, "label": "SolidWorks 2025",
                                "rawRevision": "33.0", "major": 33},
            }},
        "_windows_session_id": lambda pid: sessions.get(int(pid)),
        "_find_process_pids": lambda name: [4321],
        "find_sw_exe": lambda: r"C:\Temp\SW\SLDWORKS.exe",
    }
    checks = with_patches(probes, lambda: health_checks.probe_live_checks(port=47901))
    sess = match(checks, "sw_session")
    expect(len(sess) == 1 and sess[0]["status"] == "ok", sess)
    expect(sess[0]["details"]["bridgeSessionId"] == 1, sess[0])
    expect(match(checks, "sw_live")[0]["status"] == "ok", checks)


def case_no_sw_process_no_noise():
    probes = {
        "_http_json": lambda url, payload=None, timeout=5.0: {
            "ok": True, "data": {"ready": True, "pid": 8880, "opCount": 140}},
        "_bridge_op": lambda port, op, args=None, timeout=20, window=12: {
            "ok": True, "data": {
                "sw": "未运行", "docCount": 0,
                "hostVersion": {"allowed": True, "verified": True, "label": "SolidWorks 2025",
                                "rawRevision": "33.0", "major": 33},
            }},
        "_windows_session_id": lambda pid: 1,
        "_find_process_pids": lambda name: [],
        "find_sw_exe": lambda: r"C:\Temp\SW\SLDWORKS.exe",
    }
    checks = with_patches(probes, lambda: health_checks.probe_live_checks(port=47901))
    expect(match(checks, "sw_live")[0]["status"] == "fail", checks)
    expect(match(checks, "sw_session") == [], checks)


def case_connected_sw_pid_from_status_even_if_tasklist_empty():
    sessions = {8880: 1, 4321: 6}
    probes = {
        "_http_json": lambda url, payload=None, timeout=5.0: {
            "ok": True, "data": {"ready": True, "pid": 8880, "opCount": 140}},
        "_bridge_op": lambda port, op, args=None, timeout=20, window=12: {
            "ok": True, "data": {
                "sw": "运行中", "docCount": 1, "instance": {"processId": 4321},
                "hostVersion": {"allowed": True, "verified": True, "label": "SolidWorks 2025",
                                "rawRevision": "33.0", "major": 33},
            }},
        "_windows_session_id": lambda pid: sessions.get(int(pid)),
        "_find_process_pids": lambda name: [],
        "find_sw_exe": lambda: r"C:\Temp\SW\SLDWORKS.exe",
    }
    checks = with_patches(probes, lambda: health_checks.probe_live_checks(port=47901))
    sess = match(checks, "sw_session")
    expect(len(sess) == 1 and sess[0]["code"] == "SW_SESSION_MISMATCH", sess)


def main():
    cases = [
        ("mismatch_detected_on_status_failure", case_session_mismatch_detected_on_status_failure),
        ("same_session_ok", case_same_session_ok),
        ("no_sw_process_no_noise", case_no_sw_process_no_noise),
        ("connected_pid_from_status_used", case_connected_sw_pid_from_status_even_if_tasklist_empty),
    ]
    for name, fn in cases:
        fn()
        print("  ok " + name)
    print("PASS regression_session_check (%d cases)" % len(cases))


if __name__ == "__main__":
    main()