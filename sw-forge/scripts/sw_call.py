# -*- coding: utf-8 -*-
"""SW Forge 本地 HTTP 桥同步调用器（脚本 / Agent 自动化用，零第三方依赖）。

解决两类反复出现的脚本问题：
  1. 长 op 的 /op 回包是受理包（pending + jobId），需要自己轮询 /job?wait=N 并取 data.result；
  2. 共享 SolidWorks 被其他会话占用时 /op 回 BUSY，需要按 retryAfterSec 等待重试，
     但超时后不能重复提交同一长任务。

用法（Python 3.8+，仅标准库）：
  from sw_call import call_op
  r = call_op("status")
  r = call_op("save", {"doc": "D:/x.SLDPRT", "hash": True}, max_wait=240)

命令行：
  python scripts/sw_call.py --op status
  python scripts/sw_call.py --op save --args '{"doc":"D:/x.SLDPRT","hash":true}'
  python scripts/sw_call.py --file payload.json
  echo '{"op":"status"}' | python scripts/sw_call.py
  payload 可为单个 {"op","args"} 或列表；列表项可带 "allow_fail": true 继续后续项。

端口解析顺序：--base-url / SW_FORGE_BRIDGE_URL → SW_FORGE_HOME/tools/sw-forge-bridge/.bridge-port
→ 仓库 tools/sw-forge-bridge/.bridge-port → http://127.0.0.1:47901。
退出码：0 全部 ok；1 至少一个 op ok=false（含 BUSY/等待超时/桥不可达）；2 参数或输入错误。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_PORT = 47901
BUSY_CODES = ("BUSY", "INSTANCE_BUSY")


def _clean_base_url(url):
    return str(url).strip().rstrip("/")


def default_base_url():
    """按约定顺序解析桥地址；找不到端口文件时回默认 47901。"""
    env = os.environ.get("SW_FORGE_BRIDGE_URL", "").strip()
    if env:
        return _clean_base_url(env)
    candidates = []
    for key in ("SW_FORGE_HOME", "SW_FORGE_BRIDGE_DIR"):
        val = os.environ.get(key, "").strip()
        if not val:
            continue
        p = Path(val)
        candidates.append(p / ".bridge-port" if key == "SW_FORGE_BRIDGE_DIR"
                          else p / "tools" / "sw-forge-bridge" / ".bridge-port")
    here = Path(__file__).resolve()
    candidates.append(here.parents[1] / "tools" / "sw-forge-bridge" / ".bridge-port")
    candidates.append(here.parent / "tools" / "sw-forge-bridge" / ".bridge-port")
    for cand in candidates:
        try:
            if not cand.is_file():
                continue
            port = cand.read_text(encoding="utf-8").strip().split()[0]
            if port.isdigit() and 1 <= int(port) <= 65535:
                return "http://127.0.0.1:%d" % int(port)
        except Exception:
            continue
    return "http://127.0.0.1:%d" % DEFAULT_PORT


def _http_json(url, method="GET", body=None, timeout=60.0, opener=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                parsed.setdefault("httpStatus", exc.code)
                return parsed
        except Exception:
            pass
        return {"ok": False, "code": "HTTP_%s" % exc.code,
                "message": "桥返回 HTTP %s: %s" % (exc.code, raw[:300] or exc.reason)}
    except Exception as exc:  # URLError / socket.timeout / ConnectionError
        reason = getattr(exc, "reason", None) or exc
        code = "BRIDGE_TIMEOUT" if "timed out" in str(reason).lower() else "BRIDGE_UNREACHABLE"
        return {"ok": False, "code": code,
                "message": "无法访问 SW Forge 桥 %s: %s" % (url, reason)}
    try:
        return json.loads(raw)
    except Exception:
        return {"ok": False, "code": "BRIDGE_BAD_JSON",
                "message": "桥返回非 JSON: %s" % raw[:300]}


def _poll_job(base_url, job_id, deadline, *, poll_wait=30, http_timeout=90.0,
              opener=None, monotonic=time.monotonic, sleep=time.sleep,
              poll_interval=0.05):
    """轮询 /job 直到终态并返回 data.result；超时返回带 jobId 的错误，不重发 op。"""
    path = "/job?jobId=%s&wait=%d" % (urllib.parse.quote(str(job_id)),
                                      max(0, int(poll_wait)))
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return {"ok": False, "code": "CLIENT_WAIT_TIMEOUT", "jobId": job_id,
                    "message": "等待 job 超时；结果未知，请用 jobId 查询/回读，禁止重发原 op"}
        resp = _http_json(base_url + path, "GET", None,
                          timeout=max(1.0, min(http_timeout, remaining + 1.0)),
                          opener=opener)
        if resp.get("code") in ("BRIDGE_UNREACHABLE", "BRIDGE_TIMEOUT", "BRIDGE_BAD_JSON"):
            return resp
        data = resp.get("data", resp)
        if not isinstance(data, dict):
            data = resp
        state = data.get("state") or data.get("status") or resp.get("state")
        if state not in ("running", "pending"):
            if "result" in data and data.get("result") is not None:
                return data["result"]
            if "result" in resp and resp.get("result") is not None:
                return resp["result"]
            if resp.get("ok") is False:
                return resp
            if state:
                return resp
        # 服务端短轮询（fake/旧桥）时避免空转
        if remaining <= poll_interval:
            return {"ok": False, "code": "CLIENT_WAIT_TIMEOUT", "jobId": job_id,
                    "message": "等待 job 超时；结果未知，请用 jobId 查询/回读，禁止重发原 op"}
        sleep(poll_interval)


def call_op(op, args=None, *, max_wait=240.0, base_url=None, http_timeout=300.0,
            poll_wait=30, busy_sleep=5.0, opener=None, monotonic=time.monotonic,
            sleep=time.sleep, poll_interval=0.05):
    """同步执行一个桥 op：自动处理 pending→/job 与 BUSY 等待重试。

    返回桥的最终回包 dict（{ok, data, ms} 或 {ok:false, code, message}）。
    - pending：轮询 job 到终态，返回 data.result；
    - BUSY/INSTANCE_BUSY：按回包 retryAfterSec（缺省 busy_sleep）等待，预算内重试；
      预算耗尽返回 CLIENT_BUSY_TIMEOUT（带 lastBusy，不冒充桥错误）；
    - 请求超时/未知：直接返回 BRIDGE_TIMEOUT / BRIDGE_UNREACHABLE，不重发。
    """
    base = _clean_base_url(base_url or default_base_url())
    max_wait = float(max_wait)
    t0 = monotonic()
    deadline = t0 + max(0.0, max_wait)
    busy = 0
    last_busy = None
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        resp = _http_json(
            base + "/op", "POST", {"op": op, "args": args or {}},
            timeout=max(1.0, min(float(http_timeout), remaining + 1.0)),
            opener=opener,
        )
        if resp.get("pending") and resp.get("jobId"):
            return _poll_job(
                base, resp["jobId"], deadline, poll_wait=poll_wait,
                http_timeout=http_timeout, opener=opener, monotonic=monotonic,
                sleep=sleep, poll_interval=poll_interval)
        data = resp.get("data")
        if (resp.get("ok") and isinstance(data, dict) and data.get("jobId")
                and data.get("state") in ("running", "pending")):
            return _poll_job(
                base, data["jobId"], deadline, poll_wait=poll_wait,
                http_timeout=http_timeout, opener=opener, monotonic=monotonic,
                sleep=sleep, poll_interval=poll_interval)
        if (resp.get("code") in BUSY_CODES or resp.get("busy") is True) and resp.get("ok") is not True:
            busy += 1
            last_busy = resp
            retry_after = resp.get("retryAfterSec")
            try:
                delay = float(retry_after) if retry_after is not None else float(busy_sleep)
            except (TypeError, ValueError):
                delay = float(busy_sleep)
            delay = max(0.0, min(delay, deadline - monotonic()))
            if delay <= 0:
                break
            sleep(delay)
            continue
        return resp
    if busy:
        return {"ok": False, "code": "CLIENT_BUSY_TIMEOUT",
                "busyRetries": busy, "lastBusy": last_busy,
                "message": "等待桥空闲超时（%ss，重试 %d 次）；未提交新请求，请稍后用 status/job 回读"
                           % (int(max_wait), busy)}
    return {"ok": False, "code": "CLIENT_WAIT_TIMEOUT",
            "message": "等待桥响应超时（%ss）" % int(max_wait)}


def _load_payload(args):
    if args.file:
        with open(args.file, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    if args.op:
        payload_args = json.loads(args.args) if args.args else {}
        if not isinstance(payload_args, dict):
            raise ValueError("--args 必须是 JSON 对象")
        return {"op": args.op, "args": payload_args}
    if not sys.stdin.isatty():
        text = sys.stdin.read().strip()
        if text:
            return json.loads(text)
    raise ValueError("需要 --op/--args、--file 或标准输入 JSON")


def _normalize_items(payload):
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and "ops" in payload and "op" not in payload:
        items = payload["ops"]
    else:
        items = [payload]
    if not isinstance(items, list) or not items:
        raise ValueError("payload 必须是非空 op 对象或数组")
    for i, item in enumerate(items):
        if not isinstance(item, dict) or not item.get("op"):
            raise ValueError("第 %d 项缺 op 字段" % i)
    return items


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="SW Forge 桥同步调用器：自动处理 pending/job 与 BUSY 重试（不重发未知结果）")
    parser.add_argument("--op", help="单个 op 名（与 --args 搭配）")
    parser.add_argument("--args", default="{}", help="op 参数 JSON 对象，默认 {}")
    parser.add_argument("--file", help="JSON 文件：{op,args[,allow_fail]} 或数组")
    parser.add_argument("--base-url", help="桥地址，如 http://127.0.0.1:47901")
    parser.add_argument("--max-wait", type=float, default=240.0, help="单个 op 总等待预算（秒），默认 240")
    parser.add_argument("--http-timeout", type=float, default=300.0, help="单次 HTTP 请求超时（秒）")
    parser.add_argument("--poll-wait", type=int, default=30, help="/job 长轮询 wait 秒，默认 30")
    parser.add_argument("--busy-sleep", type=float, default=5.0, help="BUSY 未给 retryAfterSec 时的等待秒数")
    parser.add_argument("--continue-on-error", action="store_true",
                        help="批处理遇失败继续（默认首项失败即停，allow_fail:true 的项总是继续）")
    parser.add_argument("--max-chars", type=int, default=6000,
                        help="每项输出 JSON 最多字符数，0=完整输出；默认 6000")
    parser.add_argument("--quiet", action="store_true", help="只输出 JSON，不输出 === 标题行")
    cli = parser.parse_args(argv)
    try:
        payload = _load_payload(cli)
        items = _normalize_items(payload)
    except Exception as exc:
        sys.stderr.write("参数/输入错误: %s\n" % exc)
        return 2

    base = _clean_base_url(cli.base_url or default_base_url())
    all_ok = True
    failed = 0
    for i, item in enumerate(items):
        op_name = item["op"]
        res = call_op(op_name, item.get("args") or {}, max_wait=cli.max_wait,
                      base_url=base, http_timeout=cli.http_timeout,
                      poll_wait=cli.poll_wait, busy_sleep=cli.busy_sleep)
        ok = bool(res.get("ok"))
        if not ok:
            all_ok = False
            failed += 1
        if not cli.quiet:
            print("=== %d %s ok=%s code=%s" % (i, op_name, ok, res.get("code")))
        text = json.dumps(res, ensure_ascii=False)
        if cli.max_chars and len(text) > cli.max_chars:
            text = text[:cli.max_chars] + " …[truncated %d chars]" % (len(text) - cli.max_chars)
        print(text)
        sys.stdout.flush()
        if not ok and not item.get("allow_fail") and not cli.continue_on_error:
            break
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
