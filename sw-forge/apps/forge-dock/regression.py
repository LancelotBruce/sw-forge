# -*- coding: utf-8 -*-
"""ForgeDock：把失败动作归档成可复放的回归用例。

只写 Dock 工作目录下的 ``regression-cases/<CASE-id>.json``，不调用 SW Forge、
不自动重放写操作；文件保留 op / args / 错误码 / 原始日志，供之后人工或回归脚本读取。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path


CASE_DIR_NAME = "regression-cases"


def _clip(value, limit=1200):
    text = str(value or "")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _raw_dict(action: dict) -> dict:
    raw = action.get("raw") if isinstance(action, dict) else {}
    return raw if isinstance(raw, dict) else {}


def build_case(action: dict) -> dict:
    """从 Dock 动作对象提取稳定、可序列化的回归用例。"""
    action = action if isinstance(action, dict) else {}
    raw = _raw_dict(action)
    op = str(raw.get("op") or action.get("_op") or action.get("action") or "").strip()
    if op.startswith("build:"):
        op = str(raw.get("op") or "build")
    args = raw.get("args")
    if not isinstance(args, dict):
        args = {}
    code = str(raw.get("code") or action.get("code") or "").strip()
    msg = str(raw.get("msg") or raw.get("message") or action.get("message") or "").strip()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    case_id = "CASE-%s-%s" % (stamp, uuid.uuid4().hex[:4])
    try:
        raw_json = json.loads(json.dumps(raw, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001
        raw_json = {"raw": _clip(raw)}
    return {
        "version": 1,
        "id": case_id,
        "savedAt": now,
        "origin": "ForgeDock failed action",
        "tool": str(action.get("tool") or "").strip(),
        "op": op,
        "action": str(action.get("action") or "").strip(),
        "status": str(action.get("status") or "").strip(),
        "statusLabel": str(action.get("statusLabel") or "").strip(),
        "time": str(action.get("time") or "").strip(),
        "doc": str(action.get("doc") or "").strip(),
        "args": json.loads(json.dumps(args, ensure_ascii=False, default=str)),
        "error": {
            "code": code,
            "message": _clip(msg, 800),
        },
        "summary": _clip(action.get("summary") or "", 500),
        "raw": raw_json,
        "replay": {
            "mode": "manual",
            "note": "样例只归档，不自动执行；写操作需先确认文档与参数，再由人工或回归脚本显式重放。",
        },
    }


def save_failed_action(action: dict, work_dir) -> dict:
    """把失败动作写入工作目录下的回归用例文件。"""
    folder = Path(work_dir) / CASE_DIR_NAME
    folder.mkdir(parents=True, exist_ok=True)
    case = build_case(action)
    path = folder / ("%s.json" % case["id"])
    payload = json.dumps(case, ensure_ascii=False, indent=2) + "\n"
    path.write_text(payload, encoding="utf-8")
    return {
        "ok": True,
        "id": case["id"],
        "path": str(path),
        "dir": str(folder),
        "op": case.get("op") or "",
        "code": (case.get("error") or {}).get("code") or "",
    }


def list_cases(work_dir) -> list[dict]:
    """列出已归档用例（按文件名倒序，只读）。"""
    folder = Path(work_dir) / CASE_DIR_NAME
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.glob("CASE-*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict):
            out.append({
                "id": str(data.get("id") or path.stem),
                "path": str(path),
                "tool": str(data.get("tool") or ""),
                "op": str(data.get("op") or ""),
                "code": str((data.get("error") or {}).get("code") or ""),
                "savedAt": str(data.get("savedAt") or ""),
            })
    return out