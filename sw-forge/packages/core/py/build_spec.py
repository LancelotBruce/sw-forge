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
_END_VALUES = {
    "blind", "through_all", "mid_plane", "through_all_both",
    "up_to_next", "up_to_face", "up_to_body",
}
_UP_TO_ENDS = {"up_to_next", "up_to_face", "up_to_body"}
_THIN_TYPES = {"one_direction", "opposite", "mid_plane", "two_direction"}
_EXTRUDE_KEYS = {
    "op", "sketch", "depth", "end", "end_condition", "end_ref", "up_to", "both_ends",
    "reverse", "flip_side", "flipSide", "flip",
    "direction", "merge", "draft", "draft_deg", "thin", "thickness", "thickness2",
    "thin_type", "cap_ends", "one_way", "cut", "skip_cut_precheck",
    "allow_hole_collision",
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


def _vec3_ok(val):
    return (isinstance(val, (list, tuple)) and len(val) == 3
            and all(_is_num(x) for x in val))


def _validate_end_ref_shape(end, ref, idx, op):
    if end == "up_to_next":
        if ref is not None:
            _fail("第 %d 步 %s 的 up_to_next 自动找下一面，不需要 end_ref/up_to" % (idx, op))
        return
    if ref is None:
        if end == "up_to_face":
            _fail("第 %d 步 %s 的 up_to_face 需要 end_ref/up_to"
                  "（{point_mm:[x,y,z]} 或 plane 基准面名）" % (idx, op))
        _fail("第 %d 步 %s 的 up_to_body 需要 end_ref/up_to"
              "（实体名或 {body|body_name|index|body_index}）" % (idx, op))
    if isinstance(ref, str):
        if not ref.strip():
            _fail("第 %d 步 %s 的 end_ref/up_to 不能为空字符串" % (idx, op))
        return
    if not isinstance(ref, dict):
        _fail("第 %d 步 %s 的 end_ref/up_to 必须是字符串或对象" % (idx, op))
    if end == "up_to_face":
        has_plane = ref.get("plane") is not None
        point_key = next((k for k in ("point_mm", "face_point_mm")
                          if ref.get(k) is not None), None)
        if has_plane and point_key:
            _fail("第 %d 步 %s 的 end_ref 不能同时给 plane 和 point_mm" % (idx, op))
        if has_plane:
            if not isinstance(ref.get("plane"), str) or not ref["plane"].strip():
                _fail("第 %d 步 %s 的 end_ref.plane 必须是非空基准面名" % (idx, op))
            return
        if not point_key:
            _fail("第 %d 步 %s 的 up_to_face end_ref 需要 point_mm/face_point_mm 或 plane"
                  % (idx, op))
        if not _vec3_ok(ref.get(point_key)):
            _fail("第 %d 步 %s 的 end_ref.%s 必须是 [x,y,z] 三个数字" % (idx, op, point_key))
        normal_key = next((k for k in ("normal", "face_normal")
                           if ref.get(k) is not None), None)
        if normal_key:
            if not _vec3_ok(ref.get(normal_key)):
                _fail("第 %d 步 %s 的 end_ref.%s 必须是 [nx,ny,nz] 三个数字"
                      % (idx, op, normal_key))
            if sum(float(x) * float(x) for x in ref[normal_key]) <= 1e-12:
                _fail("第 %d 步 %s 的 end_ref.%s 不能是零向量" % (idx, op, normal_key))
        return
    # up_to_body
    if "plane" in ref or any(k in ref for k in ("point_mm", "face_point_mm")):
        _fail("第 %d 步 %s 的 up_to_body end_ref 要给实体名或序号，不能给面/基准面字段"
              % (idx, op))
    name_key = next((k for k in ("body", "body_name") if ref.get(k) is not None), None)
    idx_key = next((k for k in ("index", "body_index") if ref.get(k) is not None), None)
    if name_key and idx_key:
        _fail("第 %d 步 %s 的 up_to_body end_ref 实体名与序号二选一" % (idx, op))
    if name_key:
        if not isinstance(ref.get(name_key), str) or not ref[name_key].strip():
            _fail("第 %d 步 %s 的 end_ref.%s 必须是非空字符串" % (idx, op, name_key))
        return
    if idx_key:
        if not _is_int(ref.get(idx_key)) or int(ref[idx_key]) < 1:
            _fail("第 %d 步 %s 的 end_ref.%s 必须是从 1 起的整数" % (idx, op, idx_key))
        return
    _fail("第 %d 步 %s 的 up_to_body end_ref 需要 body/body_name 或 index/body_index"
          % (idx, op))


def _validate_extrude(step, idx, op):
    _opt_str(step, "sketch", idx, allow_empty=True)
    _opt_num(step, "depth", idx)
    raw_end = step.get("end")
    raw_cond = step.get("end_condition")
    if raw_end is not None:
        _opt_str(step, "end", idx, allow_empty=False)
    if raw_cond is not None:
        _opt_str(step, "end_condition", idx, allow_empty=False)
    end = None
    if raw_end is not None or raw_cond is not None:
        end = str(raw_end if raw_end is not None else raw_cond).strip().lower()
        if end == "up_to_surface":
            end = "up_to_face"
        cond_name = None
        if raw_cond is not None:
            cond_name = str(raw_cond).strip().lower()
            if cond_name == "up_to_surface":
                cond_name = "up_to_face"
        end_name = str(raw_end).strip().lower() if raw_end is not None else None
        if end_name == "up_to_surface":
            end_name = "up_to_face"
        if end_name is not None and cond_name is not None and end_name not in ("blind", "") and end_name != cond_name:
            _fail("第 %d 步 %s 的 end=%r 与 end_condition=%r 冲突" % (idx, op, raw_end, raw_cond))
        if end not in _END_VALUES:
            _fail("第 %d 步 %s 的 end=%r 不支持（blind/through_all/mid_plane/"
                  "through_all_both/up_to_next/up_to_face/up_to_body）"
                  % (idx, op, raw_end if raw_end is not None else raw_cond))
    else:
        end = "blind"
    for key in ("reverse", "merge", "thin", "cap_ends", "one_way", "cut",
                "flip_side", "flipSide", "flip", "both_ends", "skip_cut_precheck",
                "allow_hole_collision"):
        _opt_bool(step, key, idx)
    ref = step.get("end_ref")
    up_to = step.get("up_to")
    if ref is not None and up_to is not None and ref != up_to:
        _fail("第 %d 步 %s 的 end_ref 与 up_to 是同一参数的两个名字，不能给不同值" % (idx, op))
    if end in _UP_TO_ENDS:
        if step.get("thin") is True:
            _fail("第 %d 步 %s 的 thin=true 暂不支持 up_to_* 终止条件" % (idx, op))
        if step.get("both_ends") is True and end != "up_to_next":
            _fail("第 %d 步 %s 的 both_ends 目前只支持 end=up_to_next" % (idx, op))
        _validate_end_ref_shape(end, ref if ref is not None else up_to, idx, op)
    else:
        if ref is not None or up_to is not None:
            _fail("第 %d 步 %s 只有 up_to_* 终止条件才允许 end_ref/up_to" % (idx, op))
        if step.get("both_ends") is True:
            _fail("第 %d 步 %s 的 both_ends 目前只支持 end=up_to_next" % (idx, op))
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