# -*- coding: utf-8 -*-
"""工程图尺寸文字规范化与合并标注规划（T42，纯规则、不依赖 COM）。

处理 SolidWorks 工程图里实机踩到的几种尺寸文本怪癖：
  - 字面 token ``<MOD-DIAM>`` / ``<MOD-RADIUS>`` 在 PDF/界面不解析；
  - 新建半径尺寸自带 ``TRUE R`` 前缀；
  - 螺纹标注被拼成 ``ØM8`` / ``3×ØM8``；
  - ``mergeSameDia`` 对带螺纹后缀（prefix=Ø, suffix=M8）的尺寸只改前缀，
    会得到不推荐的 ``3×ØM8``；本模块统一规划为 ``3×M8``。
"""
from __future__ import annotations

import re
from typing import Any

_MOD_DIAM_RE = re.compile(r"<MOD-DIAM>", re.I)
_MOD_RADIUS_RE = re.compile(r"<MOD-RADIUS>", re.I)
_MOD_TOKEN_RE = re.compile(r"<MOD-[A-Za-z0-9_-]+>", re.I)
_TRUE_R_RE = re.compile(r"\bTRUE\s+R\b", re.I)
_DIAM_THREAD_RE = re.compile(r"[ØΦ⌀]\s*M(?=\s*\d)", re.I)
_THREAD_SPEC_RE = re.compile(
    r"(?<![A-Za-z0-9])M\d+(?:\.\d+)?(?:\s*[×xX]\s*\d+(?:\.\d+)?)?", re.I)
_COUNT_PREFIX_RE = re.compile(r"^\d+\s*[×xX]\s*$")
_THREAD_FULL_RE = re.compile(
    r"^M\d+(?:\.\d+)?(?:\s*[×xX]\s*\d+(?:\.\d+)?)?$", re.I)


def normalize_dimension_text(text: Any) -> str:
    """把尺寸前缀/后缀/覆盖文字里的原始 token 与螺纹写法归一。"""
    if text is None:
        return ""
    s = str(text)
    s = _MOD_DIAM_RE.sub("Ø", s)
    s = _MOD_RADIUS_RE.sub("R", s)
    s = _TRUE_R_RE.sub("R", s)
    # ØM8 / 3×ØM8 是非标准写法：螺纹用 M8，不挂直径符号。
    s = _DIAM_THREAD_RE.sub("M", s)
    return s.strip()


def remaining_mod_tokens(text: Any) -> list[str]:
    """返回文字里仍残留的 ``<MOD-...>`` token（正常应为空）。"""
    return [m.group(0) for m in _MOD_TOKEN_RE.finditer(str(text or ""))]


def has_bad_dimension_text(text: Any) -> bool:
    """文字里是否还带原始 token / TRUE R / ØM 螺纹写法。"""
    s = str(text or "")
    if remaining_mod_tokens(s):
        return True
    if _TRUE_R_RE.search(s):
        return True
    return bool(_DIAM_THREAD_RE.search(s))


def find_thread_spec(*texts: Any) -> str | None:
    """从若干段尺寸文字里找螺纹规格（如 M8 / M8×1.25）；找不到返回 None。"""
    for text in texts:
        if not text:
            continue
        m = _THREAD_SPEC_RE.search(str(text))
        if m:
            return re.sub(r"\s+", "", m.group(0))
    return None


def plan_dimension_text(current_prefix: Any = "", current_suffix: Any = "",
                        current_all: Any = "", prefix: Any = None,
                        suffix: Any = None, text: Any = None) -> dict[str, Any]:
    """规划一次尺寸文字写入（返回目标值与需调用的 SetText 操作）。

    - ``prefix`` / ``suffix``：显式给就覆盖，不给则把当前值自动归一；
    - ``text``：整条显示文字覆盖（SetText(0)），不能与 prefix/suffix 同时用；
    - 自动归一总是生效：``<MOD-DIAM>``→Ø、``<MOD-RADIUS>``→R、``TRUE R``→R、
      ``ØM8``→M8。
    - 显式 prefix/suffix 归一后若恰好组成完整螺纹标注（如 ``3×`` + ``M8`` /
      ``M8×1.25``），改用整条覆盖 SetText(0)：SW2025 新建尺寸实测分开写
      prefix/suffix 不能稳定得到 ``3×M8``，而整条覆盖可。触发条件限定为
      「计数× + M 规格」且显式给了 prefix/suffix，避免见 M 就把已有自动孔
      标注（原生会追加 M8）重复写成 ``3×M8M8``。
    """
    if text is not None and (prefix is not None or suffix is not None):
        raise ValueError("text 不能与 prefix/suffix 同时给")
    cur_prefix = "" if current_prefix is None else str(current_prefix)
    cur_suffix = "" if current_suffix is None else str(current_suffix)
    cur_all = "" if current_all is None else str(current_all)
    ops: list[dict[str, Any]] = []

    if text is not None:
        target_all = normalize_dimension_text(text)
        if target_all != cur_all:
            ops.append({"which": 0, "field": "all", "value": target_all})
        return {
            "prefix": cur_prefix,
            "suffix": cur_suffix,
            "all": target_all,
            "textOverride": True,
            "normalized": True,
            "operations": ops,
            "changed": [op["field"] for op in ops],
        }

    target_prefix = (normalize_dimension_text(prefix) if prefix is not None
                     else normalize_dimension_text(cur_prefix))
    target_suffix = (normalize_dimension_text(suffix) if suffix is not None
                     else normalize_dimension_text(cur_suffix))
    # 跨字段边界也要归一：prefix="Ø" + suffix="M8" 拼起来是 ØM8，
    # 应改成 prefix=""（或 3×）+ suffix="M8"；3×Ø + M8 → 3×M8。
    if target_prefix and target_suffix:
        m_boundary = re.search(r"[ØΦ⌀]\s*$", target_prefix)
        if m_boundary and re.match(r"M\s*\d", target_suffix):
            target_prefix = target_prefix[:m_boundary.start()].rstrip()

    explicit_parts = prefix is not None or suffix is not None
    if (explicit_parts
            and _COUNT_PREFIX_RE.match(target_prefix)
            and _THREAD_FULL_RE.match(target_suffix)
            and not (cur_prefix == target_prefix
                     and cur_suffix == target_suffix)):
        target_all = normalize_dimension_text(
            _join_callout(target_prefix, target_suffix))
        if target_all != cur_all:
            ops.append({"which": 0, "field": "all", "value": target_all})
        return {
            "prefix": target_prefix,
            "suffix": target_suffix,
            "all": target_all,
            "textOverride": True,
            "normalized": True,
            "operations": ops,
            "changed": [op["field"] for op in ops],
        }

    if target_prefix != cur_prefix:
        ops.append({"which": 1, "field": "prefix", "value": target_prefix})
    if target_suffix != cur_suffix:
        ops.append({"which": 2, "field": "suffix", "value": target_suffix})
    return {
        "prefix": target_prefix,
        "suffix": target_suffix,
        "all": None,
        "textOverride": False,
        "normalized": bool(ops),
        "operations": ops,
        "changed": [op["field"] for op in ops],
    }


def _join_callout(prefix: str, suffix: str) -> str:
    if not suffix:
        return prefix
    if prefix.endswith(("×", "x", "X", "-", "+")) or suffix.startswith(
            ("M", "m", "×", "x", "X", "-", "+", "±")):
        return prefix + suffix
    return prefix + " " + suffix


def plan_merge_callout(n: int, dia_mm: float, prefix: Any = "",
                       suffix: Any = "", thread_spec: str | None = None,
                       thread_callout: bool = False) -> dict[str, Any]:
    """规划同径孔合并后的前缀/后缀/显示文字。

    螺纹组（原尺寸前缀/后缀里能识别出 M8 等螺纹规格）输出 ``3×M8``，不再
    拼成 ``3×ØM8``；普通光孔仍输出 ``3×Ø6.6``。

    ``thread_callout=True`` 表示这是 SW 自动孔标注：它会在前缀之后原生追加
    螺纹规格，所以只写 ``prefix="3×"``、``suffix=""``，图面最终由 SW 显示
    ``3×M8``；``text`` 仅作为期望图面文字供回读校验，不能拿去 SetText(0)
    （实机那样会变成 ``3×M8M8``）。
    """
    n = int(n)
    cur_prefix = "" if prefix is None else str(prefix)
    cur_suffix = "" if suffix is None else str(suffix)
    spec = thread_spec or find_thread_spec(cur_suffix, cur_prefix)
    norm_prefix = normalize_dimension_text(cur_prefix)
    norm_suffix = normalize_dimension_text(cur_suffix)
    if spec:
        spec = re.sub(r"\s+", "", str(spec))
        if thread_callout:
            new_prefix = "%d×" % n
            new_suffix = norm_suffix
            text = _join_callout(new_prefix, spec if not norm_suffix else norm_suffix)
        elif spec.lower() in norm_suffix.lower():
            new_prefix = "%d×" % n
            new_suffix = norm_suffix
            text = _join_callout(new_prefix, new_suffix)
        else:
            new_prefix = ("%d×%s" % (n, spec)).replace("Ø", "")
            new_suffix = norm_suffix
            text = _join_callout(new_prefix, new_suffix)
        return {
            "thread": True,
            "threadSpec": spec,
            "threadCallout": bool(thread_callout),
            "prefix": new_prefix,
            "suffix": new_suffix,
            "text": text,
            "normalized": (new_prefix != cur_prefix or new_suffix != cur_suffix),
        }

    new_prefix = "%d×Ø" % n
    new_suffix = norm_suffix
    dia_text = "%g" % float(dia_mm)
    text = new_prefix + dia_text + ((" " + new_suffix) if new_suffix else "")
    return {
        "thread": False,
        "threadSpec": None,
        "threadCallout": False,
        "prefix": new_prefix,
        "suffix": new_suffix,
        "text": text,
        "normalized": (new_prefix != cur_prefix or new_suffix != cur_suffix),
    }