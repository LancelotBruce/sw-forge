# -*- coding: utf-8 -*-
"""
capabilities —— SolidWorks 主机版本门禁（M6，离线逻辑 + 入口判定）。

已验收基线：SolidWorks 2024（RevisionNumber 主版本 32，本机 SP0.1）与
SolidWorks 2025（主版本 33，本机 SP5.0）。
入口在 `forge_server._sw()` 每次连接后判定；未列入已验收主版本时直接抛
`SW_HOST_VERSION_UNVERIFIED`（run_op 会补 blocked=true / retryable=false），
不执行任何写文档 op。

可调项（环境变量）：
  SW_FORGE_VERIFIED_SW_MAJORS  逗号分隔的主版本白名单，默认 "32,33"（SW2024/SW2025）
  SW_FORGE_ALLOW_UNVERIFIED_SW=1  显式放行未验证版本（单次试验用，不建议长期开）
"""

from __future__ import annotations

import os
import re

DEFAULT_VERIFIED_MAJORS = (32, 33)
_YEAR_BASE = 1992  # SW2024 = 32
_VERSION_LABELS = {
    26: "SolidWorks 2018",
    27: "SolidWorks 2019",
    28: "SolidWorks 2020",
    29: "SolidWorks 2021",
    30: "SolidWorks 2022",
    31: "SolidWorks 2023",
    32: "SolidWorks 2024",
    33: "SolidWorks 2025",
}

_LAST = {"checked": False, "raw": "", "result": None}


def allow_unverified() -> bool:
    return str(os.environ.get("SW_FORGE_ALLOW_UNVERIFIED_SW", "")).strip().lower() in (
        "1", "true", "yes", "on"
    )


def verified_majors() -> tuple:
    raw = str(os.environ.get("SW_FORGE_VERIFIED_SW_MAJORS", "")).strip()
    if not raw:
        return DEFAULT_VERIFIED_MAJORS
    out = []
    for piece in raw.split(","):
        piece = piece.strip()
        if not piece:
            continue
        try:
            value = int(piece)
        except ValueError:
            continue
        if value >= 2000:
            value -= _YEAR_BASE
        if value > 0 and value not in out:
            out.append(value)
    return tuple(out) or DEFAULT_VERIFIED_MAJORS


def parse_major(raw):
    """把 RevisionNumber 归一成主版本整数（SW2024 -> 32）。

    兼容 "32.0.0" / "32" / 2024 / 33.1 等返回形态；读不出返回 None。
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        value = raw
    else:
        text = str(raw).strip()
        if not text:
            return None
        match = re.match(r"^(?:SW)?\s*(\d+(?:\.\d+)*)", text, re.I)
        if not match:
            return None
        value = int(float(match.group(1).split(".")[0]))
    if value >= 2000:
        value -= _YEAR_BASE
    if 1 <= value <= 99:
        return value
    return None


def label_of(major):
    if major is None:
        return "未知版本"
    return _VERSION_LABELS.get(major, "SolidWorks 主版本 %s" % major)


def evaluate(raw):
    """纯函数：判定某个 RevisionNumber 是否在已验收白名单内。"""
    major = parse_major(raw)
    verified = sorted(verified_majors())
    label = label_of(major)
    allowed = major is not None and major in verified
    out = {
        "code": "" if allowed else "SW_HOST_VERSION_UNVERIFIED",
        "verified": bool(allowed),
        "allowed": bool(allowed or allow_unverified()),
        "bypass": allow_unverified(),
        "rawRevision": "" if raw is None else str(raw),
        "major": major,
        "label": label,
        "verifiedMajors": verified,
        "verifiedLabels": [label_of(m) for m in verified],
        "testedBaseline": "SolidWorks 2024 SP0.1 (major 32) / SolidWorks 2025 SP5.0 (major 33)",
    }
    if not allowed:
        out["message"] = (
            "SolidWorks 主机版本未验证：读到 %s（%s），已验收主版本为 %s。"
            "如确认兼容，可设 SW_FORGE_ALLOW_UNVERIFIED_SW=1 放行；"
            "长期使用请在 capabilities.py 把该主版本加入已验收白名单。"
            % (out["rawRevision"] or "空", label, ", ".join(str(m) for m in verified))
        )
    return out


def _read_revision(sw):
    try:
        attr = getattr(sw, "RevisionNumber")
        return attr() if callable(attr) else attr
    except Exception:  # noqa: BLE001
        return None


def ensure(sw):
    """入口门禁：通过返回判定 info；未验证抛 SW_HOST_VERSION_UNVERIFIED。"""
    raw = _read_revision(sw)
    info = evaluate(raw)
    _LAST.update({"checked": True, "raw": raw, "result": info})
    if info["allowed"]:
        return info
    import sw_com
    raise sw_com.SwError("%s：%s" % (info["code"], info["message"]))


def describe():
    """给状态/诊断/测试看的策略快照（不连 SW）。"""
    verified = sorted(verified_majors())
    return {
        "verifiedMajors": verified,
        "verifiedLabels": [label_of(m) for m in verified],
        "allowUnverified": allow_unverified(),
        "testedBaseline": "SolidWorks 2024 SP0.1 (major 32) / SolidWorks 2025 SP5.0 (major 33)",
    }


def last():
    return dict(_LAST)