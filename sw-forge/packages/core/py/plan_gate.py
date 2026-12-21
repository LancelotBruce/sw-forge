# -*- coding: utf-8 -*-
"""M2 最小版：写操作预检 + plan_digest 两步提交。

为什么要这层：批量建模/写操作一旦由模型拼好参数就直接执行，中途偷改一个
尺寸、换顺序或换目标文档，调用方只能事后从体积/特征树对账才发现。这里把
「先预检拿摘要，再原样提交」做成派发点上的统一闸门，不改各 op 的内部实现。

最小版口径（2026-12-21）：
- 仅对 doc_guard 判定为写操作的 op 生效；显式 `plan: true` 进入预检，
  不改模型、不保存、不跑开工卡/几何断言，只做参数/文档闸门校验并返回
  `plan_digest`。
- 提交时在**同一 op、同一 args** 的基础上加 `plan_digest`（去掉 plan:true）；
  digest 覆盖 op、规范化 args、目标文档身份（title/path/盘上 size+mtime，
  以及 M3 的 `{processId, configuration, updateStamp}`）。
  参数、顺序或目标变了即 `PLAN_DIGEST_MISMATCH`，不进入 handler。
- 不改变老调用方式：既不带 plan 也不带 plan_digest 时完全走原路径。
- 不带 plan_digest 的写请求仍按原行为执行（可继续用 op 自带的 dry_run）。
"""

import hashlib
import hmac
import json
import os

import sw_com


_PLAN_KEYS = ("plan", "plan_digest")
_BUILD_OPS = {"sketch", "plane", "extrude", "cut", "revolve", "loft", "sweep"}


def _bad(message):
    raise sw_com.SwError("BAD_REQUEST：%s" % message)


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n", ""):
        return False
    _bad("plan 必须是布尔值（true/false）")


def split_args(args):
    """拆出预检控制字段，返回 (clean_args, plan_flag, digest_in)。"""
    raw = args or {}
    if not isinstance(raw, dict):
        _bad("args 必须是对象")
    clean = dict(raw)
    plan_flag = _parse_bool(clean.pop("plan", False))
    digest_in = clean.pop("plan_digest", None)
    if digest_in is not None:
        digest_in = str(digest_in).strip()
        if not digest_in:
            _bad("plan_digest 不能为空字符串")
    if plan_flag and digest_in:
        _bad("plan 与 plan_digest 不能同时给：先 plan=true 预检，再带 plan_digest 提交并去掉 plan")
    return clean, plan_flag, digest_in


def doc_binder(args, doc, identity=None):
    """绑定目标身份：doc 参数 + 解析后的标题/路径 + 盘上指纹 + M3 实例/配置/更新戳。"""
    out = {"ref": str((args or {}).get("doc") or "").strip()}
    if doc is None:
        return out
    try:
        title = str(sw_com.doc_title(doc) or "").strip()
        if title:
            out["title"] = title
    except Exception:  # noqa: BLE001
        pass
    try:
        path = str(sw_com.doc_path(doc) or "").strip()
        if path:
            out["path"] = path
            try:
                st = os.stat(path)
                out["file"] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
            except OSError:
                out["file"] = None
    except Exception:  # noqa: BLE001
        pass
    if isinstance(identity, dict) and identity:
        out["identity"] = {
            "processId": identity.get("processId"),
            "configuration": identity.get("configuration"),
            "updateStamp": identity.get("updateStamp"),
        }
    return out


def compute_digest(op, args, binder):
    """对 op + 规范化 args + 目标身份求 sha256（精确原样提交，10 与 10.0 不算同值）。"""
    payload = {"v": 1, "op": str(op), "args": args or {}, "doc": binder or {}}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _validate_build(args):
    steps = args.get("steps")
    if not isinstance(steps, list) or not steps:
        _bad("build 预检：steps 必须是非空数组")
    if len(steps) > 60:
        _bad("build 预检：一次最多 60 步")
    names = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            _bad("build 预检：第 %d 步不是对象" % index)
        name = str(step.get("op", "")).strip().lower()
        if name not in _BUILD_OPS:
            _bad("build 预检：第 %d 步 op=%r 不支持（只认 sketch/plane/extrude/cut/revolve/loft/sweep）"
                 % (index, name))
        if name == "sketch":
            entities = step.get("entities")
            if not isinstance(entities, list) or not entities:
                _bad("build 预检：第 %d 步 sketch 的 entities 必须是非空数组" % index)
        elif name in ("extrude", "cut", "revolve"):
            if not str(step.get("sketch") or "").strip():
                _bad("build 预检：第 %d 步 %s 缺 sketch 草图名" % (index, name))
        names.append(name)
    return {"steps": len(steps), "stepOps": names}


def preflight(op, args, binder):
    """只读预检：返回计划摘要与 digest；不调用 handler，不改模型/磁盘。"""
    if not str((args or {}).get("doc") or "").strip():
        _bad("plan 预检要求显式给 doc（写操作必须绑定目标文档）")
    checks = {"docGuard": True, "staticArgs": True}
    summary = {"op": op}
    if op == "build":
        summary.update(_validate_build(args))
        checks["buildSteps"] = True
    digest = compute_digest(op, args, binder)
    doc_label = str(binder.get("title") or binder.get("ref") or "")
    return {
        "ok": True,
        "plan": True,
        "planOnly": True,
        "op": op,
        "doc": doc_label,
        "docPath": binder.get("path") or "",
        "docFingerprint": binder.get("file"),
        "docIdentity": binder.get("identity"),
        "plan_digest": digest,
        "digestAlgo": "sha256",
        "checks": checks,
        "summary": summary,
        "note": ("预检通过，未改动模型/未保存。提交时用同一 op 与完全相同的 args，"
                 "另加 plan_digest=%s，并去掉 plan:true。" % digest),
    }


def verify(op, args, binder, digest_in):
    expected = compute_digest(op, args, binder)
    if not hmac.compare_digest(expected, str(digest_in or "").strip()):
        raise sw_com.SwError(
            "PLAN_DIGEST_MISMATCH：plan_digest 失配——参数、步骤顺序或目标文档与预检时不一致，"
            "本次未执行。请重新用 plan:true 预检拿新摘要，再原样提交。")
    return expected