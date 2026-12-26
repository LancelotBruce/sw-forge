# -*- coding: utf-8 -*-
"""build 多步参数静态校验（plan_gate 与 sw_feature.build 共用）。

对齐 packages/core/lib/tools/build.js 的 STEP 契约，并兼容 Python 后端已支持的别名。
只做结构 / 类型 / 枚举 / 必填校验，不连 SolidWorks、不改模型。
"""
from __future__ import annotations

import difflib
import math


class BuildSpecError(ValueError):
    """build 步骤静态校验失败，调用方转成 SwError BAD_REQUEST。"""


_OPS = {"sketch", "plane", "extrude", "cut", "revolve", "loft", "sweep"}
_END_VALUES = {"blind", "through_all", "mid_plane", "through_all_both"}
_THIN_TYPES = {"one_direction", "opposite", "mid_plane", "two_direction"}
_EXTRUDE_KEYS = {
    "op", "sketch", "depth", "end", "reverse", "flip_side", "flipSide", "flip",
    "direction", "merge", "draft", "draft_deg", "thin", "thickness", "thickness2",
    "thin_type", "cap_ends", "one_way", "cut",
}
_ALLOWED = {
    "sketch": {"op", "on", "coords", "entities", "constraints", "dimensions", "pattern",
               "rotate_deg", "rotateDeg"},
    "plane": {"op", "on", "distance", "flip", "curve", "point"},
    "extrude": _EXTRUDE_KEYS,
    "cut": _EXTRUDE_KEYS,
    "revolve": {"op", "sketch", "angle", "flip", "cut", "merge", "thin",
                "thickness", "thickness2", "thin_type"},
    "loft": {"op", "profiles", "sketch", "planes", "guides",
             "keep_tangency", "guide_influence"},
    "sweep": {"op", "profile", "sketch", "path", "twist",
              "twist_angle_deg", "twist_angle", "twist_deg"},
}


def _fail(msg):
    raise BuildSpecError(msg)


def _is_num(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _suggest_field(name, allowed):
    """给误写字段一个最近合法字段提示（如 depth_mm → depth）。"""
    fields = sorted(allowed - {"op"})
    if not fields:
        return ""
    # 先做单位后缀降级，避免 depth_mm 被模糊匹配到 draft 等无关字段
    base = name.strip()
    for suffix in ("_mm", "_deg", "_degrees"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
            break
    if base in allowed and base != "op":
        return base
    matches = difflib.get_close_matches(name, fields, n=1, cutoff=0.6)
    if matches:
        return matches[0]
    return ""


def _unknown_fields_message(op, unknown, allowed):
    parts = []
    has_suggestion = False
    for name in unknown:
        tip = _suggest_field(name, allowed)
        if tip:
            parts.append("%s（是否想写 %s？）" % (name, tip))
            has_suggestion = True
        else:
            parts.append(name)
    msg = "含有不支持的字段：%s" % "、".join(parts)
    if not has_suggestion:
        msg += "；%s 支持字段：%s" % (op, ", ".join(sorted(allowed - {"op"})))
    return msg


def _opt_str(step, key, idx, *, allow_empty=True):
    if key not in step or step.get(key) is None:
        return
    val = step.get(key)
    if not isinstance(val, str):
        _fail("第 %d 步 %s 必须是字符串" % (idx, key))
    if not allow_empty and not val.strip():
        _fail("第 %d 步 %s 不能为空字符串" % (idx, key))


def _opt_bool(step, key, idx):
    if key not in step or step.get(key) is None:
        return
    if not isinstance(step.get(key), bool):
        _fail("第 %d 步 %s 必须是布尔值 true/false" % (idx, key))


def _opt_num(step, key, idx):
    if key not in step or step.get(key) is None:
        return
    if not _is_num(step.get(key)):
        _fail("第 %d 步 %s 必须是有限数字（收到 %r）" % (idx, key, step.get(key)))


def _opt_str_list(step, key, idx):
    if key not in step or step.get(key) is None:
        return
    val = step.get(key)
    if not isinstance(val, list):
        _fail("第 %d 步 %s 必须是字符串数组" % (idx, key))
    for i, item in enumerate(val, start=1):
        if not isinstance(item, str):
            _fail("第 %d 步 %s[%d] 必须是字符串" % (idx, key, i))


def _validate_sketch(step, idx):
    _opt_str(step, "on", idx, allow_empty=False)
    if step.get("coords") is not None:
        _opt_str(step, "coords", idx, allow_empty=False)
        mode = str(step.get("coords")).strip().lower()
        if mode not in ("auto", "local", "model"):
            _fail("第 %d 步 sketch 的 coords=%r 不支持（只支持 auto/local/model："
                  "local=2元草图局部[u,v]，model=3元模型[x,y,z] mm，auto=旧兼容）"
                  % (idx, step.get("coords")))
    entities = step.get("entities")
    if not isinstance(entities, list) or not entities:
        _fail("第 %d 步 sketch 的 entities 必须是非空数组" % idx)
    for i, entity in enumerate(entities, start=1):
        if not isinstance(entity, dict):
            _fail("第 %d 步 sketch 的 entities[%d] 必须是对象" % (idx, i))
        kind = entity.get("type")
        if not isinstance(kind, str) or not kind.strip():
            _fail("第 %d 步 sketch 的 entities[%d] 缺 type" % (idx, i))
    for key in ("constraints", "dimensions"):
        if key not in step or step.get(key) is None:
            continue
        val = step.get(key)
        if not isinstance(val, list):
            _fail("第 %d 步 sketch 的 %s 必须是数组" % (idx, key))
        for i, item in enumerate(val, start=1):
            if not isinstance(item, dict):
                _fail("第 %d 步 sketch 的 %s[%d] 必须是对象" % (idx, key, i))
    if step.get("pattern") is not None and not isinstance(step.get("pattern"), dict):
        _fail("第 %d 步 sketch 的 pattern 必须是对象" % idx)
    for key in ("rotate_deg", "rotateDeg"):
        _opt_num(step, key, idx)


def _validate_plane(step, idx):
    _opt_bool(step, "flip", idx)
    curve = step.get("curve")
    if curve is not None:
        _opt_str(step, "curve", idx, allow_empty=False)
        point = step.get("point")
        if (not isinstance(point, (list, tuple)) or len(point) != 3
                or not all(_is_num(x) for x in point)):
            _fail("第 %d 步 plane 带 curve 时必须给 point=[x,y,z] 三个数字" % idx)
    else:
        _opt_str(step, "on", idx, allow_empty=False)
        _opt_num(step, "distance", idx)
        if step.get("distance") is not None and abs(float(step.get("distance"))) <= 1e-12:
            _fail("第 %d 步 plane 的 distance 不能为 0" % idx)


def _validate_extrude(step, idx, op):
    _opt_str(step, "sketch", idx, allow_empty=True)
    _opt_num(step, "depth", idx)
    if step.get("end") is not None:
        _opt_str(step, "end", idx, allow_empty=False)
        if str(step.get("end")).strip().lower() not in _END_VALUES:
            _fail("第 %d 步 %s 的 end=%r 不支持（blind/through_all/mid_plane/through_all_both）"
                  % (idx, op, step.get("end")))
    for key in ("reverse", "merge", "thin", "cap_ends", "one_way", "cut",
                "flip_side", "flipSide", "flip"):
        _opt_bool(step, key, idx)
    if step.get("thin_type") is not None:
        _opt_str(step, "thin_type", idx, allow_empty=False)
        if str(step.get("thin_type")).strip().lower() not in _THIN_TYPES:
            _fail("第 %d 步 %s 的 thin_type=%r 不支持（one_direction/opposite/mid_plane/two_direction）"
                  % (idx, op, step.get("thin_type")))
    for key in ("thickness", "thickness2", "draft", "draft_deg"):
        _opt_num(step, key, idx)
    if step.get("direction") is not None:
        val = step.get("direction")
        if isinstance(val, str):
            if not val.strip():
                _fail("第 %d 步 %s 的 direction 不能为空字符串" % (idx, op))
        elif not (isinstance(val, (list, tuple)) and len(val) == 3
                  and all(_is_num(x) for x in val)):
            _fail("第 %d 步 %s 的 direction 必须是字符串或 [x,y,z] 三个数字" % (idx, op))


def _validate_revolve(step, idx):
    _opt_str(step, "sketch", idx, allow_empty=True)
    _opt_num(step, "angle", idx)
    if step.get("angle") is not None:
        angle = float(step.get("angle"))
        if not (0.0 < angle <= 360.0):
            _fail("第 %d 步 revolve 的 angle 必须在 (0, 360] 度之间" % idx)
    for key in ("flip", "cut", "merge", "thin"):
        _opt_bool(step, key, idx)
    for key in ("thickness", "thickness2"):
        _opt_num(step, key, idx)
    if step.get("thin_type") is not None:
        _opt_str(step, "thin_type", idx, allow_empty=False)
        if str(step.get("thin_type")).strip().lower() not in _THIN_TYPES:
            _fail("第 %d 步 revolve 的 thin_type=%r 不支持（one_direction/opposite/mid_plane/two_direction）"
                  % (idx, step.get("thin_type")))


def _validate_loft(step, idx):
    _opt_str(step, "sketch", idx, allow_empty=True)
    for key in ("profiles", "planes", "guides"):
        _opt_str_list(step, key, idx)
    _opt_bool(step, "keep_tangency", idx)
    if step.get("guide_influence") is not None:
        val = step.get("guide_influence")
        if not _is_int(val) or val not in (0, 1, 2):
            _fail("第 %d 步 loft 的 guide_influence 只能是整数 0/1/2" % idx)


def _validate_sweep(step, idx):
    for key in ("profile", "sketch", "path"):
        _opt_str(step, key, idx, allow_empty=True)
    if step.get("twist") is not None:
        val = step.get("twist")
        if not (isinstance(val, bool) or _is_int(val)):
            _fail("第 %d 步 sweep 的 twist 必须是布尔值或整数" % idx)
    for key in ("twist_angle_deg", "twist_angle", "twist_deg"):
        _opt_num(step, key, idx)


def validate_build_steps(steps):
    """校验 build 的 steps，返回 {"steps": N, "stepOps": [...]}。"""
    if not isinstance(steps, list) or not steps:
        _fail("steps 必须是非空数组")
    if len(steps) > 60:
        _fail("一次最多 60 步")
    ops = []
    for idx, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            _fail("第 %d 步不是对象" % idx)
        op = step.get("op")
        if not isinstance(op, str) or not op.strip():
            _fail("第 %d 步缺 op" % idx)
        op = op.strip().lower()
        if op not in _OPS:
            _fail("第 %d 步 op=%r 不支持（只认 sketch/plane/extrude/cut/revolve/loft/sweep）"
                  % (idx, step.get("op")))
        unknown = sorted(set(step) - _ALLOWED[op])
        if unknown:
            _fail("第 %d 步 %s %s" % (
                idx, op, _unknown_fields_message(op, unknown, _ALLOWED[op])))
        if op == "sketch":
            _validate_sketch(step, idx)
        elif op == "plane":
            _validate_plane(step, idx)
        elif op in ("extrude", "cut"):
            _validate_extrude(step, idx, op)
        elif op == "revolve":
            _validate_revolve(step, idx)
        elif op == "loft":
            _validate_loft(step, idx)
        elif op == "sweep":
            _validate_sweep(step, idx)
        ops.append(op)
    return {"steps": len(steps), "stepOps": ops}