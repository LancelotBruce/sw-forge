#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""doctor.py —— sw-forge 只读环境体检（S5）。

用法：
  py -3 scripts/doctor.py            # 离线体检（Python/pywin32/SW 安装/COM/配置/工作目录/模板）
  py -3 scripts/doctor.py --live     # 追加探测本地桥 /health 与 SW 运行状态/版本门禁
  py -3 scripts/doctor.py --json     # 机器可读输出 {ok, checks:[{id,status,code,message,remediation}], summary,...}
  py -3 scripts/doctor.py --live --json --port 47901

退出码：0 = 无 fail（允许 warn）；1 = 至少一项 fail；2 = 参数/运行异常。
只读承诺：不打开、不关闭、不删除任何 SolidWorks 文档，不写工作目录，不启动/关闭 SW。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_PY_DIR = os.path.join(os.path.dirname(_HERE), "packages", "core", "py")
if _PY_DIR not in sys.path:
    sys.path.insert(0, _PY_DIR)

import health_checks  # noqa: E402


def _print_human(result):
    mode = "live（含桥/SW 实时探测）" if result.get("live") else "offline（离线）"
    print("sw-forge doctor — %s" % mode)
    for c in result.get("checks", []):
        st = str(c.get("status", "")).upper()
        mark = {"OK": "[OK]  ", "WARN": "[WARN]", "FAIL": "[FAIL]"}.get(st, "[????]")
        line = "%s %-18s %s" % (mark, c.get("id", "?"), c.get("message", ""))
        print(line)
        if st in ("WARN", "FAIL") and c.get("code"):
            print("        code: %s" % c.get("code"))
        if st in ("WARN", "FAIL") and c.get("remediation"):
            print("        fix : %s" % c.get("remediation"))
    counts = (result.get("summary") or {}).get("counts") or {}
    print("-" * 72)
    print("结果：%s | ok=%s warn=%s fail=%s | %.2fs" % (
        "PASS" if result.get("ok") else "FAIL",
        counts.get("ok", 0), counts.get("warn", 0), counts.get("fail", 0),
        (result.get("elapsedMs") or 0) / 1000.0,
    ))
    rems = (result.get("summary") or {}).get("remediations") or []
    if rems:
        print("待处理建议：")
        for r in rems:
            print("  - %s%s：%s" % (r.get("id"), ("（%s）" % r.get("code")) if r.get("code") else "",
                                     r.get("remediation")))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="sw-forge 只读环境体检（不打开/关闭/清理任何 SW 文档，不写工作目录）"
    )
    parser.add_argument("--live", action="store_true",
                        help="追加探测本地桥 /health 与 SolidWorks 运行状态/版本门禁")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="输出 JSON（ok/checks/summary）")
    parser.add_argument("--port", type=int, default=0,
                        help="桥端口（默认读 SW_BRIDGE_PORT / config / .bridge-port / 47901）")
    ns = parser.parse_args(argv)

    started = time.perf_counter()
    try:
        checks = health_checks.run_all(live=bool(ns.live), port=(ns.port or None))
        summary = health_checks.summary(checks)
        result = {
            "ok": summary["ok"],
            "passed": summary["ok"],
            "live": bool(ns.live),
            "port": (ns.port or health_checks.resolve_bridge_port()) if ns.live else None,
            "checks": checks,
            "summary": summary,
            "elapsedMs": int((time.perf_counter() - started) * 1000),
            "note": "只读体检：不打开/不关闭/不清理任何 SW 文档，不写工作目录",
        }
    except Exception as exc:  # noqa: BLE001
        result = {
            "ok": False,
            "passed": False,
            "live": bool(ns.live),
            "checks": [],
            "summary": {"ok": False, "status": "fail", "counts": {"ok": 0, "warn": 0, "fail": 1, "total": 1},
                        "remediations": [{"id": "doctor", "code": "DOCTOR_CRASH",
                                          "remediation": "查看异常信息并修复脚本/环境。"}]},
            "error": "%s: %s" % (type(exc).__name__, exc),
            "elapsedMs": int((time.perf_counter() - started) * 1000),
        }
        if ns.as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print("doctor 执行异常：%s: %s" % (type(exc).__name__, exc))
        return 2

    if ns.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_human(result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())