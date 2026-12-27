# -*- coding: utf-8 -*-
"""工程图入参契约（T45）与写前阻断判定（T41，纯规则、不依赖 COM）。

T45 现场证据（2026-12-26 圆盘提手座出图）：
  * ``views`` 传中文 ``前视/上视/右视/等轴测`` → ``BAD_REQUEST 不认识的视图``，
    报错只列英文键，模型得先猜一次才知道该怎么写；
  * ``model`` 传文档名 ``3D18-H04_v1`` → ``NO_FILE``，且路径显示成
    ``...\\packages\\core\\py\\3D18-H04_v1``（把文档名当相对路径拼在桥进程 cwd 下），
    用户误以为工具"跑去包目录找文件"。
本模块只做参数归一与候选路径生成，实际 COM 解析仍在 ops_document.drawing /
sw_drawing.drawing_from_model 里完成；放在 core/py 是为了离线回归能直接 import。
"""

from __future__ import annotations

import os
from fractions import Fraction
from typing import Any, Iterable

# 中文/别名 → DRAWING_VIEW_NAMES 的英文键。键统一先转小写、去首尾空白与开头的 "*"。
VIEW_ALIASES: dict[str, str] = {
    "front": "front", "前视": "front", "主视": "front", "正视": "front",
    "前视图": "front", "主视图": "front",
    "back": "back", "后视": "back", "后视图": "back",
    "left": "left", "左视": "left", "左视图": "left",
    "right": "right", "右视": "right", "右视图": "right",
    "top": "top", "上视": "top", "俯视": "top", "俯视图": "top", "顶视": "top",
    "bottom": "bottom", "下视": "bottom", "仰视": "bottom", "底视": "bottom",
    "iso": "iso", "等轴测": "iso", "轴测": "iso", "等轴测图": "iso",
    "isometric": "iso",
    "dimetric": "dimetric", "二等轴测": "dimetric",
    "trimetric": "trimetric", "三等轴测": "trimetric",
    "current": "current", "当前模型视图": "current", "当前视图": "current",
}
CANONICAL_VIEWS: tuple[str, ...] = (
    "front", "back", "left", "right", "top", "bottom",
    "iso", "dimetric", "trimetric", "current",
)

# 出图写盘策略：block=超限/压标题栏直接不给存盘（默认），suggest=照旧写盘只给建议，
# allow=完全不管（等价 2026-12 之前的行为）。
LAYOUT_POLICIES: tuple[str, ...] = ("block", "suggest", "allow")

_MODEL_EXTS: tuple[str, ...] = (".SLDPRT", ".SLDASM")


class DrawingParamError(ValueError):
    """入参不合法（由 op 层转成 BAD_REQUEST，保持回包 code 口径）。"""


def _alias_key(value: Any) -> str:
    text = str(value or "").strip().strip("\"'").lstrip("*").strip()
    return text.lower()


def normalize_views(views: Any) -> list[str]:
    """视图名归一：中文别名 / 大小写 / 前导 "*" 都收敛到英文键。

    字符串按逗号（含中文逗号）切分；``None``/空 → 默认四视图。未知键一次性报
    全部非法项，并同时给英文键与中文别名，避免"猜一次才知道"。
    """
    items: list[Any]
    if views is None or views == "" or views == []:
        items = ["front", "top", "right", "iso"]
    elif isinstance(views, str):
        items = [x for x in views.replace("，", ",").split(",") if x.strip()]
        if not items:
            items = ["front", "top", "right", "iso"]
    elif isinstance(views, (list, tuple)):
        items = list(views)
    else:
        raise DrawingParamError(
            "views 必须是数组或逗号分隔字符串，收到 %s" % type(views).__name__)

    out: list[str] = []
    unknown: list[str] = []
    for raw in items:
        key = _alias_key(raw)
        if not key:
            continue
        canon = VIEW_ALIASES.get(key)
        if canon is None:
            unknown.append(str(raw))
            continue
        if canon not in out:  # 去重保持顺序，重复视图 SW 侧会报同名冲突
            out.append(canon)
    if unknown:
        raise DrawingParamError(
            "不认识的视图 %s；可用英文键 %s，中文别名 %s"
            % ("、".join(unknown), " / ".join(CANONICAL_VIEWS),
               " / ".join(sorted(k for k in VIEW_ALIASES if not k.isascii()))))
    return out


def parse_scale(value: Any) -> float:
    """比例归一：``0.5`` / ``"1:2"`` / ``"2:1"`` / ``"1/2"`` / 全角冒号斜杠 → float。

    ops_document.drawing 与 drawing_title 共用同一套解析，避免两处漂移；非法值报
    DrawingParamError（由 op 层转 BAD_REQUEST）。``None``/空串回 1.0。
    """
    if value is None:
        return 1.0
    if isinstance(value, bool):
        raise DrawingParamError(
            "scale 必须是正数或图纸比例字符串（如 1:2），收到布尔值")
    if isinstance(value, (int, float)):
        scale = float(value)
    elif isinstance(value, str):
        text = value.strip().replace("：", ":").replace("／", "/")
        if not text:
            return 1.0
        try:
            if ":" in text:
                num, den = text.split(":", 1)
                scale = float(num) / float(den)
            elif "/" in text:
                num, den = text.split("/", 1)
                scale = float(num) / float(den)
            else:
                scale = float(text)
        except (TypeError, ValueError, ZeroDivisionError):
            raise DrawingParamError(
                "scale 无法识别 %r；请传正数（如 0.5）或图纸比例字符串"
                "（如 \"1:2\" / \"2:1\"）" % (value,))
    else:
        raise DrawingParamError(
            "scale 必须是正数或图纸比例字符串（如 1:2），收到 %s"
            % type(value).__name__)
    if not (scale > 0) or scale in (float("inf"), float("-inf")):
        raise DrawingParamError(
            "scale 必须是有限正数（如 0.5 或 \"1:2\"），收到 %r" % (value,))
    return scale


def scale_ratio(scale: float) -> tuple[int, int, str]:
    """小数比例 → 图纸比例的整数分子/分母（``Sheet.SetScale(Numerator, Denominator)``）。

    现场 bug：``drawing_set_sheet_scale`` 曾把 ``(scale, scale)`` 传给 SetScale，
    1:2 就变成 ``0.5,0.5``，PDF 标题栏“比例”格原样显示 ``0.5,0.5``。SetScale 要的是
    分子/分母，这里按常用 GB 比例优先、再按 ``limit_denominator`` 兜底。
    """
    import drawing_layout_fit as fit  # 同目录，延迟导入避免环

    value = float(scale)
    frac = Fraction(value).limit_denominator(1000)
    num, den = frac.numerator, frac.denominator
    label = None
    for cand, cand_label in fit.PREFERRED_SCALES:
        if abs(value - cand) <= 1e-4:
            label = cand_label
            break
    if label is None:
        if den == 1:
            label = "%d:1" % num
        elif num == 1:
            label = "1:%d" % den
        else:
            label = "%d:%d" % (num, den)
    return num, den, label


def parse_layout_policy(value: Any) -> str:
    """写盘策略归一；未知值直接报错，避免拼错时静默退回"照写"。"""
    if value is None or str(value).strip() == "":
        return "block"
    key = str(value).strip().lower()
    if key not in LAYOUT_POLICIES:
        raise DrawingParamError(
            "layoutPolicy 只支持 %s，收到 %r"
            % (" / ".join(LAYOUT_POLICIES), value))
    return key


def _with_ext(stem: str) -> list[str]:
    root, ext = os.path.splitext(stem)
    if ext:
        return [stem]
    return [stem + e for e in _MODEL_EXTS] + [stem + e.lower() for e in _MODEL_EXTS]


def model_candidates(name: str, search_dirs: Iterable[str] = ()) -> list[str]:
    """文档名/相对路径 → 有序候选绝对路径（不判存在，exists 由调用方注入）。

    顺序：原样（绝对路径优先）→ 自动补 .SLDPRT/.SLDASM → 在给定搜索目录下按同名 /
    同 stem 拼接。绝对路径但不在文件系统里时只回它自己，避免悄悄换成别处的同名件。
    """
    text = str(name or "").strip().strip("\"'")
    if not text:
        return []
    text = os.path.expandvars(os.path.expanduser(text))
    out: list[str] = []

    def push(path: str) -> None:
        try:
            abs_path = os.path.abspath(path)
        except Exception:  # noqa: BLE001
            return
        if abs_path not in out:
            out.append(abs_path)

    if os.path.isabs(text):
        push(text)
        for cand in _with_ext(text):
            push(cand)
        return out

    push(text)
    for cand in _with_ext(text):
        push(cand)
    for base in search_dirs:
        base_text = str(base or "").strip()
        if not base_text:
            continue
        for cand in _with_ext(os.path.join(base_text, text)):
            push(cand)
        # 文档名常常不带扩展名，而磁盘上文件名是 <stem>.SLDPRT
        stem = os.path.splitext(os.path.basename(text))[0]
        for cand in _with_ext(os.path.join(base_text, stem)):
            push(cand)
    return out


def pick_existing(candidates: Iterable[str], exists=None) -> str | None:
    """按顺序取第一个真实存在的候选（exists 可注入，便于离线回归）。"""
    check = exists or os.path.isfile
    for path in candidates:
        try:
            if check(path):
                return path
        except Exception:  # noqa: BLE001
            continue
    return None


def guard_verdict(result: dict[str, Any], policy: str = "block") -> dict[str, Any] | None:
    """写盘前判定：把 ``drawing_layout_fit.advise_drawing_result`` 的建议转成阻断令。

    只在 policy=block 且确有超限/压标题栏时返回 ``{"blocked": True, ...}``；
    suggest/allow 或布局正常返回 None。建议本身失败（模块异常）时不阻断——
    保护性判定不能反过来把正常出图拦死。
    """
    if policy != "block" or not isinstance(result, dict):
        return None
    import drawing_layout_fit as fit  # 同目录，延迟导入避免环

    try:
        advice = fit.advise_drawing_result(result)
    except Exception as exc:  # noqa: BLE001
        return {"blocked": False, "error": "%s: %s" % (type(exc).__name__,
                                                      str(exc)[:160])}
    if not isinstance(advice, dict) or advice.get("status") != "needsAdjustment":
        return None
    paper = advice.get("paperSuggestion") or {}
    scale = advice.get("scaleSuggestion") or {}
    tips: list[str] = []
    if paper.get("key"):
        tips.append("改 paper=%s" % paper["key"])
    if scale.get("label"):
        tips.append("或缩小比例到 %s（scale=\"%s\"）" % (scale["label"], scale["label"]))
    return {
        "blocked": True,
        "code": "DRAWING_LAYOUT_OVERFLOW",
        "requiredContentMm": advice.get("requiredContentMm"),
        "availableMm": advice.get("availableMm"),
        "paperSuggestion": advice.get("paperSuggestion"),
        "scaleSuggestion": advice.get("scaleSuggestion"),
        "messages": advice.get("messages") or [],
        "advice": advice,
        "hint": ("；".join(tips) + "；确认要按当前幅面出图请传 "
                 "layoutPolicy=\"suggest\"（或 allowLayoutOverflow=true）") if tips
                else ("确认要按当前幅面出图请传 layoutPolicy=\"suggest\""
                      "（或 allowLayoutOverflow=true）"),
    }


def auto_switch_target(blocked, paper, scale):
    """T41：按守卫给的建议算出"该换到哪"；没建议就返回 None（不自动重出）。

    **换幅面优先、比例只在必要时降**：幅面建议若写明"当前比例就能放下"
    （``fitsAtCurrentScale`` 不为 False），就保留原比例，不跟着比例建议再缩一档
    （实机踩过：A3/1:1 → A2/1:1 本已够，却又缩成 A2/1:2，白丢一半幅面）。
    只有幅面换不动时才落比例建议。幅面和比例都动不了时返回 None。
    """
    if not isinstance(blocked, dict) or not blocked.get("blocked"):
        return None
    psug = blocked.get("paperSuggestion") or {}
    ssug = blocked.get("scaleSuggestion") or {}
    psug = psug if isinstance(psug, dict) else {}
    ssug = ssug if isinstance(ssug, dict) else {}
    next_paper = psug.get("key")
    paper_keeps_scale = bool(next_paper) and psug.get(
        "fitsAtCurrentScale", True) is not False
    next_scale = None if paper_keeps_scale else ssug.get("scale")
    if not next_paper and next_scale is None:
        return None
    return {
        "from": {"paper": paper, "scale": scale},
        "to": {"paper": next_paper or paper,
               "scale": next_scale if next_scale is not None else scale,
               "paperLabel": psug.get("label"),
               "scaleLabel": None if paper_keeps_scale else ssug.get("label")},
        "reason": "；".join(str(x) for x in (blocked.get("messages") or []) if x),
        "discarded": None,
    }

