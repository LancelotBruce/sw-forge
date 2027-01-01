# -*- coding: utf-8 -*-
"""
装配 / 干涉 / BOM / 参数扫描 —— 核心包补的四个 op。

  assembly      装配文档的组件账与位姿：list / insert / fix / float / mate /
                gear_check / drive_angle / move / rotate / explode / replace / remove
  interference  干涉检查：重叠的组件对与重叠体积
  bom           物料明细：按"文件+配置"聚合数量
  study         参数扫描：一批尺寸变体跑一遍，读体积与包围盒，结束恢复原值

为什么放核心包而不是再开一个包：这四个 op 都只操作"当前活动文档"，
不需要单独的 python 进程。再开一个包就要再加一条 bundles 项、再重启一次
运行框架，收益不抵成本。

不在这里的：装配配合 v1 已进 `assembly` 的 `mate` 子动作（2026-12-10），
只支持"两个组件内基准面"（front/top/right 别名）；面/边等实体选择、
剖切配合、距离限制（limit mate）都还没做；**限位角度（limit_angle）2026-12-17 已补**：
`mate_type=limit_angle` + `min_angle_deg`/`max_angle_deg`（+ 可选 `angle_deg` 驱动初值）。

错误口径沿用 "CODE: 一句话"：
  WRONG_DOC_TYPE / FILE_NOT_FOUND / NO_ACTIVE_DOC / BAD_REQUEST /
  COM_NULL / COM_ERROR / TIMEOUT
"""

import csv
import hashlib
import io
import math
import os
import re
import tempfile
import time

import sw_com
import spatial
import selection_guard
from sw_forge_runtime import _target_doc, _need, _abs_path, log

MM = 1000.0  # SolidWorks 内部长度单位是米，对外一律 mm

# 文档类型
PART, ASSEMBLY, DRAWING = 1, 2, 3


# ------------------------------------------------------------ 共用

def _doc_kind(doc):
    try:
        return int(sw_com._doc_type(doc))
    except Exception:  # noqa: BLE001
        return 0


def _require_assembly(doc, what):
    kind = _doc_kind(doc)
    if kind != ASSEMBLY:
        raise sw_com.SwError(
            "WRONG_DOC_TYPE：%s 只作用于装配体，当前文档类型是 %s（1=零件 2=装配 3=工程图）"
            % (what, kind or "未知")
        )


def _components(doc, top_only=True):
    """组件列表。GetComponents(TopLevelOnly) 是最稳的一条路。"""
    try:
        raw = doc.GetComponents(bool(top_only))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：取组件列表失败（%s: %s）" % (type(exc).__name__, exc))
    return list(raw) if raw else []


def _comp_name(comp):
    for getter in ("Name2", "Name"):
        try:
            value = sw_com._value(comp, getter)
            if value:
                return str(value)
        except Exception:  # noqa: BLE001
            continue
    return "(无名)"


def _comp_info(comp):
    info = {"name": _comp_name(comp)}
    # 注意：本机 SW 把 GetPathName 暴露成**属性**，直接调用会 TypeError('str' object is not callable)，
    # 早先的版本用 comp.GetPathName() 取路径，异常被吞后 path 恒为空，BOM 全成了"虚拟件"。
    # 统一走 sw_com._value 的兼容访问。
    for key, getter in (("path", "GetPathName"), ("config", "ReferencedConfiguration")):
        try:
            info[key] = str(sw_com._value(comp, getter) or "")
        except Exception:  # noqa: BLE001
            info[key] = ""
    for key, getter in (("fixed", "IsFixed"), ("suppressed", "IsSuppressed")):
        try:
            info[key] = bool(sw_com._value(comp, getter))
        except Exception:  # noqa: BLE001
            info[key] = None
    if not info["path"]:
        info["note"] = "未落盘的虚拟件"
    return info


def _match_component(comps, wanted):
    """按 Name2 全名或"零件名"前缀找组件。返回 (命中, 未命中的名字)。"""
    hits, missing = [], []
    for name in wanted:
        key = str(name or "").strip()
        if not key:
            continue
        for comp in comps:
            full = _comp_name(comp)
            if full == key or full.split("-", 1)[0] == key:
                if comp not in hits:
                    hits.append(comp)
                break
        else:
            missing.append(key)
    return hits, missing


def _comp_position(comp):
    """组件平移（mm）。本机 ArrayData 实测：前 9 个是 3×3 旋转，第 10~12 个是平移（米）。"""
    try:
        data = [float(v) for v in sw_com._value(sw_com._value(comp, "Transform2"), "ArrayData")]
    except Exception:  # noqa: BLE001
        return None
    if len(data) < 12:
        return None
    return [round(v * MM, 2) for v in data[9:12]]


def _select_one(doc, comp):
    """只选这一个组件。Select4(Append, SelectData, ShowPopup) 的 SelectData 必须传空 DISPATCH。"""
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    empty = sw_com.empty_dispatch()
    # 实机发现某些组件（如内花键套筒_v4）Select4 全返回 False，但旧版
    # IComponent2.Select(False) 可选中并 FixComponent 成功；作为通用兜底补上。
    for call in (lambda: comp.Select4(False, empty, False),
                 lambda: comp.Select4(False, sw_com.empty_dispatch(), False),
                 lambda: comp.Select4(False, None, False),
                 lambda: comp.Select(False),
                 lambda: comp.Select2(False, 0),
                 lambda: comp.Select3(False, None)):
        try:
            if call():
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _snap(doc):
    """一组可比的数：体积、质量、包围盒尺寸。"""
    out = {}
    try:
        props = sw_com.mass_properties(doc)
        out["volumeMm3"] = round(props["volume_mm3"], 1)
        out["massKg"] = round(props["mass_kg"], 4)
        out["areaMm2"] = round(props["surface_area_mm2"], 1)
    except Exception as exc:  # noqa: BLE001
        out["massError"] = str(exc)
    box = sw_com.part_box_mm(doc)
    if box is not None:
        out["bboxMm"] = [round(v, 2) for v in box["size_mm"]]
    return out


def _raw_transform(comp):
    """读组件 Transform2 的 16 个 double（前 9 个行主序 3×3 旋转，9~11 平移米）。"""
    try:
        data = sw_com._value(sw_com._value(comp, "Transform2"), "ArrayData")
        vals = [float(v) for v in data]
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：读不到组件 Transform2（%s: %s）" % (type(exc).__name__, exc))
    if len(vals) < 12:
        raise sw_com.SwError("COM_ERROR：Transform2 只有 %d 个数，至少应有 12 个" % len(vals))
    return vals


def _spatial_pose(raw):
    """T30：Transform2 16 元 → 统一 Frame/Pose（失败返回 None，不冒充成功）。"""
    try:
        return spatial.pose_from_transform2(raw, source="assembly_transform2")
    except Exception:  # noqa: BLE001
        return None


def _max_diff(a, b, count=12):
    return max(abs(float(a[i]) - float(b[i])) for i in range(min(count, len(a), len(b))))


def _call0(obj, name):
    member = getattr(obj, name)
    if type(member).__name__ in ("method", "builtin_function_or_method"):
        return member()
    return member


def _call_args(obj, name, *args):
    member = getattr(obj, name)
    if not callable(member):
        raise sw_com.SwError("COM_ERROR：%s 的成员 %s 不是方法，不能传参" % (type(obj).__name__, name))
    return member(*args)


def _make_transform(sw, values):
    """用 MathUtility.CreateTransform 构造 MathTransform，并回读确认。"""
    utility = sw_com._value(sw, "GetMathUtility")
    if utility is None:
        raise sw_com.SwError("COM_ERROR：GetMathUtility 返回空，无法构造变换")
    try:
        utility._FlagAsMethod("CreateTransform")
    except Exception:  # noqa: BLE001
        pass
    payload = sw_com.com_array(values, "r8")
    errors = []
    xform = None
    for arg in (payload, tuple(float(v) for v in values)):
        try:
            xform = utility.CreateTransform(arg)
            if xform is not None:
                break
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s" % (type(exc).__name__, exc))
    if xform is None:
        raise sw_com.SwError("COM_ERROR：CreateTransform 失败（%s）" % ("; ".join(errors) or "返回空"))
    try:
        actual = [float(v) for v in _call0(xform, "ArrayData")]
        if len(actual) >= 12 and _max_diff(actual, values) > 1e-8:
            raise sw_com.SwError("COM_ERROR：CreateTransform 回读与请求不一致")
    except sw_com.SwError:
        raise
    except Exception:  # noqa: BLE001
        pass
    return xform


def _apply_transform(doc, comp, values, rotation_only=False):
    """把 16 个 double 的位姿写回组件。返回 (ok, method, detail)。

    rotation_only=True：只核对前 9 个旋转项。带配合件的 SetTransformAndSolve3
    会让求解器沿铰链轴重新算出平移（例如绕非原点轴旋转后组件原点平移改变），
    旧逻辑按全 12 项判失败、还会继续重试其余方法；旋转本身已经生效。此模式
    交给调用方再用实际旋转角和位姿回读核对结果。
    """
    xform = _make_transform(sw_com.connect(), values)
    attempts = (
        ("SetTransformAndSolve3", lambda: comp.SetTransformAndSolve3(xform, False)),
        ("SetTransformAndSolve2", lambda: comp.SetTransformAndSolve2(xform)),
        ("Transform2=", lambda: setattr(comp, "Transform2", xform)),
    )
    detail = []
    for label, fn in attempts:
        try:
            ret = fn()
            try:
                sw_com.rebuild(doc)
            except Exception:  # noqa: BLE001
                pass
            now = _raw_transform(comp)
            if rotation_only:
                diff = _max_diff(now[:9], values[:9], 9)
            else:
                diff = _max_diff(now, values)
            if diff <= 1e-6:
                return True, label, ret
            detail.append("%s 返回 %r，回读偏差 %.6g" % (label, ret, diff))
        except Exception as exc:  # noqa: BLE001
            detail.append("%s: %s: %s" % (label, type(exc).__name__, exc))
    return False, None, "; ".join(detail)


def _mat3_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _mat3_transpose(a):
    return [[a[j][i] for j in range(3)] for i in range(3)]


def _mat3_from_data(data):
    return [[float(data[0 + 3 * i + j]) for j in range(3)] for i in range(3)]


def _rot_axis_matrix(axis, angle_deg):
    """右手法则绕单位轴旋转（行主序 3×3，列向量左乘）。"""
    x, y, z = axis
    rad = math.radians(float(angle_deg))
    c, s = math.cos(rad), math.sin(rad)
    t = 1.0 - c
    return [
        [t * x * x + c, t * x * y - s * z, t * x * z + s * y],
        [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
        [t * x * z - s * y, t * y * z + s * x, t * z * z + c],
    ]


def _parse_axis(value):
    if isinstance(value, str):
        key = value.strip().lower()
        mapping = {
            "x": (1.0, 0.0, 0.0), "+x": (1.0, 0.0, 0.0),
            "y": (0.0, 1.0, 0.0), "+y": (0.0, 1.0, 0.0),
            "z": (0.0, 0.0, 1.0), "+z": (0.0, 0.0, 1.0),
            "-x": (-1.0, 0.0, 0.0), "-y": (0.0, -1.0, 0.0), "-z": (0.0, 0.0, -1.0),
        }
        if key in mapping:
            return mapping[key]
        raise sw_com.SwError("BAD_REQUEST：axis=%s 不认识（可选 x / y / z 或 [x,y,z]）" % value)
    if isinstance(value, (list, tuple)) and len(value) == 3:
        vec = [float(v) for v in value]
        norm = math.sqrt(sum(v * v for v in vec))
        if norm <= 1e-12:
            raise sw_com.SwError("BAD_REQUEST：axis 不能是零向量")
        return tuple(v / norm for v in vec)
    if value is None:
        return (0.0, 0.0, 1.0)
    raise sw_com.SwError("BAD_REQUEST：axis 应是 x / y / z 或 [x,y,z]")


def _signed_rotation_angle(old_data, new_data, axis):
    """回读相对 old 绕 axis 的带符号旋转角，归一化到 [0, 360)。"""
    r_old = _mat3_from_data(old_data)
    r_new = _mat3_from_data(new_data)
    delta = _mat3_mul(r_new, _mat3_transpose(r_old))
    tr = delta[0][0] + delta[1][1] + delta[2][2]
    cos_v = max(-1.0, min(1.0, (tr - 1.0) / 2.0))
    skew = [delta[2][1] - delta[1][2], delta[0][2] - delta[2][0], delta[1][0] - delta[0][1]]
    sin_v = sum(skew[i] * axis[i] for i in range(3)) / 2.0
    deg = math.degrees(math.atan2(sin_v, cos_v))
    return round(deg % 360.0, 4)


def _rotation_delta_deg(a, b):
    """两个旋转矩阵之间的无符号夹角（度，0~180）。"""
    ra = _mat3_from_data(a)
    rb = _mat3_from_data(b)
    delta = _mat3_mul(rb, _mat3_transpose(ra))
    tr = delta[0][0] + delta[1][1] + delta[2][2]
    return round(math.degrees(math.acos(max(-1.0, min(1.0, (tr - 1.0) / 2.0)))), 4)


def _one_component(doc, args, key="component", top_only=True):
    wanted = args.get(key)
    if wanted is None or (isinstance(wanted, str) and not wanted.strip()):
        raise sw_com.SwError("BAD_REQUEST：缺少 %s（组件名，Name2 全名或零件名前缀）" % key)
    if not isinstance(wanted, str):
        raise sw_com.SwError("BAD_REQUEST：%s 只接受一个组件名字符串" % key)
    comps = _components(doc, top_only=top_only)
    hits, missing = _match_component(comps, [wanted])
    if missing or not hits:
        raise sw_com.SwError(
            "BAD_REQUEST：找不到组件 %s（当前：%s）"
            % (wanted, ", ".join(_comp_name(c) for c in comps) or "无")
        )
    return hits[0], comps


def _comp_is_fixed(comp):
    try:
        return bool(sw_com._value(comp, "IsFixed"))
    except Exception:  # noqa: BLE001
        return None


def _ensure_movable(comp, action_label):
    fixed = _comp_is_fixed(comp)
    if fixed:
        raise sw_com.SwError(
            "BAD_REQUEST：组件 %s 是固定件，%s 不会偷偷改约束；先 assembly action=float components=[\"%s\"]"
            % (_comp_name(comp), action_label, _comp_name(comp))
        )


def _exploded_views(doc):
    for name in ("GetExplodedViewNames", "GetExplodedViewNames2"):
        try:
            raw = _call0(doc, name)
        except Exception:  # noqa: BLE001
            continue
        if raw is not None:
            if isinstance(raw, (list, tuple)):
                return [str(x) for x in raw if x is not None]
            try:
                return [str(x) for x in raw if x is not None]
            except Exception:  # noqa: BLE001
                pass
    return []


def _exploded_count(doc):
    try:
        return int(_call0(doc, "GetExplodedViewCount"))
    except Exception:  # noqa: BLE001
        return None


def _is_exploded(doc):
    try:
        return bool(_call0(doc, "IsExploded"))
    except Exception:  # noqa: BLE001
        return None


def _positions(doc):
    return [{"name": _comp_name(c), "atMm": _comp_position(c)} for c in _components(doc, top_only=True)]


# ------------------------------------------------------------ assembly

def _move(doc, args):
    comp, _ = _one_component(doc, args, top_only=bool(args.get("top", True)))
    old = _raw_transform(comp)
    old_mm = [v * MM for v in old[9:12]]
    abs_keys = ("x", "y", "z")
    delta_keys = ("dx", "dy", "dz")
    has_abs = any(args.get(k) is not None for k in abs_keys)
    has_delta = any(args.get(k) is not None for k in delta_keys)
    if not has_abs and not has_delta:
        raise sw_com.SwError("BAD_REQUEST：move 至少给 x/y/z（绝对目标 mm）或 dx/dy/dz（相对位移 mm）")
    values = list(old)
    if has_abs:
        for idx, key in enumerate(abs_keys):
            if args.get(key) is not None:
                values[9 + idx] = float(args.get(key)) / MM
        mode = "absolute"
    else:
        for idx, key in enumerate(delta_keys):
            if args.get(key) is not None:
                values[9 + idx] = old[9 + idx] + float(args.get(key)) / MM
        mode = "relative"
    wanted_mm = [v * MM for v in values[9:12]]
    if _max_diff(values, old) <= 1e-12:
        pose = _spatial_pose(old)
        return {
            "action": "move",
            "component": _comp_info(comp),
            "mode": mode,
            "noop": True,
            "previousMm": [round(v, 2) for v in old_mm],
            "requestedMm": [round(v, 2) for v in wanted_mm],
            "atMm": [round(v, 2) for v in old_mm],
            "residualMm": [0.0, 0.0, 0.0],
            "transform2": [round(float(v), 12) for v in old],
            "spatialPose": pose,
            "poseVerified": True,
            "appliedBy": "noop",
            "snapshot": _snap(doc),
        }
    _ensure_movable(comp, "move")
    ok, method, detail = _apply_transform(doc, comp, values)
    now = _raw_transform(comp)
    actual_mm = [v * MM for v in now[9:12]]
    residual = [actual_mm[i] - wanted_mm[i] for i in range(3)]
    if not ok or max(abs(v) for v in residual) > 0.05:
        raise sw_com.SwError(
            "COM_ERROR：移动 %s 失败或回读不符（目标 %s mm，实际 %s mm，%s）"
            % (_comp_name(comp), [round(v, 2) for v in wanted_mm],
               [round(v, 2) for v in actual_mm], detail or "位移未生效")
        )
    pose_before = _spatial_pose(old)
    pose_after = _spatial_pose(now)
    pose_delta = (spatial.pose_delta(pose_before, pose_after)
                  if pose_before and pose_after else None)
    rotation_drift = None if pose_delta is None else pose_delta.get("rotationDeg")
    pose_verified = bool(pose_delta is not None and rotation_drift is not None
                         and rotation_drift <= 0.1)
    result = {
        "action": "move",
        "component": _comp_info(comp),
        "mode": mode,
        "previousMm": [round(v, 2) for v in old_mm],
        "requestedMm": [round(v, 2) for v in wanted_mm],
        "atMm": [round(v, 2) for v in actual_mm],
        "residualMm": [round(v, 4) for v in residual],
        "spatialPoseBefore": pose_before,
        "spatialPoseAfter": pose_after,
        "spatialDelta": pose_delta,
        "poseVerified": pose_verified,
        "appliedBy": method,
        "snapshot": _snap(doc),
    }
    if pose_delta is not None and not pose_verified:
        result["warning"] = "平移回读伴随 %.3f° 旋转漂移，请核对该组件约束（poseVerified=false）" % rotation_drift
    return result


def _rotate(doc, args):
    comp, _ = _one_component(doc, args, top_only=bool(args.get("top", True)))
    if args.get("angle_deg") is None:
        raise sw_com.SwError("BAD_REQUEST：rotate 需要 angle_deg（角度，右手法则，逆时针为正）")
    angle = float(args.get("angle_deg"))
    if not math.isfinite(angle):
        raise sw_com.SwError("BAD_REQUEST：angle_deg 不是有限数值")
    axis = _parse_axis(args.get("axis"))
    old = _raw_transform(comp)
    pos_old = [round(v * MM, 2) for v in old[9:12]]
    if abs(angle % 360.0) <= 1e-9:
        pose = _spatial_pose(old)
        return {
            "action": "rotate",
            "component": _comp_info(comp),
            "axis": [round(v, 6) for v in axis],
            "requestedDeg": round(angle, 4),
            "actualDeg": 0.0,
            "residualDeg": 0.0,
            "noop": True,
            "atMm": pos_old,
            "transform2": [round(float(v), 12) for v in old],
            "spatialPose": pose,
            "poseVerified": True,
            "appliedBy": "noop",
            "snapshot": _snap(doc),
        }
    _ensure_movable(comp, "rotate")
    r_old = _mat3_from_data(old)
    r_delta = _rot_axis_matrix(axis, angle)
    r_new = _mat3_mul(r_delta, r_old)
    values = list(old)
    for i in range(3):
        for j in range(3):
            values[3 * i + j] = r_new[i][j]
    ok, method, detail = _apply_transform(doc, comp, values, rotation_only=True)
    now = _raw_transform(comp)
    actual_deg = _signed_rotation_angle(old, now, axis)
    expected = round(angle % 360.0, 4)
    err = abs(((actual_deg - expected + 180.0) % 360.0) - 180.0)
    pos_before = [round(v * MM, 2) for v in old[9:12]]
    pos_after = [round(v * MM, 2) for v in now[9:12]]
    translation_drift = [round((now[9 + i] - old[9 + i]) * MM, 3) for i in range(3)]
    repositioned = _max_diff(now[9:12], old[9:12], 3) > 0.05 / MM
    if not ok or err > 0.2:
        raise sw_com.SwError(
            "COM_ERROR：旋转 %s 失败或回读不符（请求 %.2f°，回读 %.2f°，位置 %s→%s mm，%s）"
            % (_comp_name(comp), angle, actual_deg, pos_before, pos_after, detail or "变换未生效")
        )
    pose_before = _spatial_pose(old)
    pose_after = _spatial_pose(now)
    pose_delta = (spatial.pose_delta(pose_before, pose_after)
                  if pose_before and pose_after else None)
    result = {
        "action": "rotate",
        "component": _comp_info(comp),
        "axis": [round(v, 6) for v in axis],
        "requestedDeg": round(angle, 4),
        "actualDeg": actual_deg,
        "residualDeg": round(err, 4),
        "atMm": pos_after,
        "spatialPoseBefore": pose_before,
        "spatialPoseAfter": pose_after,
        "spatialDelta": pose_delta,
        "poseVerified": bool(pose_delta is not None and err <= 0.2),
        "appliedBy": method,
        "snapshot": _snap(doc),
    }
    if repositioned:
        # 带配合的机构绕非原点轴旋转时，SetTransformAndSolve3 会由求解器重算平移；
        # 这不是失败，但必须显式说明，避免调用方把位移当成组件飞了。
        result["repositionedBySolver"] = True
        result["translationAdjustedMm"] = translation_drift
        result["note"] = "旋转已生效；带配合组件的位置由求解器沿约束重新计算，位置变化 %s mm" % translation_drift
    return result


def _limit_angle_bounds(feature):
    """从限位角度配合读 (min_deg, max_deg, def)（拿不到返回 None）。"""
    if feature is None:
        return None
    try:
        d = sw_com._value(feature, "GetDefinition")
        if d is None:
            return None
        lo = math.degrees(float(sw_com._value(d, "MinimumAngle")))
        hi = math.degrees(float(sw_com._value(d, "MaximumAngle")))
        if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
            return None
        return lo, hi, d
    except Exception:  # noqa: BLE001
        return None


def _drive_angle(doc, args):
    """驱动角度配合/限位角度配合的 D1；越界给出明确 applied/clamped/rejected 状态。

    旧行为：直接写 D1@LimitAngle1 超限（如上限 85° 写 100°）时 SW 静默不接受，
    回读仍停在旧值，调用方以为写成功或以为被夹到 85°。这里在写前读限位定义：
      · clamp=true（默认）：超限在 Python 侧钳到 [min,max]，回包 status=clamped；
      · clamp=false：直接返回 OUT_OF_RANGE，不写；
      · 写后回读与目标差 >0.05°：恢复旧值并报 DRIVE_REJECTED，不假装成功。
    """
    raw = str(args.get("mate") or args.get("param") or args.get("dimension") or "").strip()
    if not raw:
        raise sw_com.SwError(
            "BAD_REQUEST：drive_angle 需要 mate（限位角度配合名，如 LimitAngle1，或 D1@LimitAngle1）"
        )
    low = raw.lower()
    if low.startswith("d1@"):
        param_name = raw
        mate_name = raw[3:]
    elif "@" in raw:
        param_name = raw
        mate_name = raw.split("@", 1)[1]
    else:
        mate_name = raw
        param_name = "D1@" + raw
    # 去掉可能带的文档后缀 D1@LimitAngle1@装配.Assembly → 配合名 LimitAngle1
    if "@" in mate_name:
        mate_name = mate_name.split("@", 1)[0]
    if args.get("angle_deg") is None:
        raise sw_com.SwError("BAD_REQUEST：drive_angle 需要 angle_deg（度）")
    requested = float(args.get("angle_deg"))
    if not math.isfinite(requested):
        raise sw_com.SwError("BAD_REQUEST：angle_deg 不是有限数值")
    clamp_raw = args.get("clamp", True)
    if isinstance(clamp_raw, str):
        clamp = clamp_raw.strip().lower() not in ("0", "false", "no", "off", "")
    else:
        clamp = bool(clamp_raw)

    param = _param(doc, param_name)
    prev_deg = None
    try:
        prev_deg = round(math.degrees(float(sw_com._value(param, "SystemValue"))), 4)
    except Exception:  # noqa: BLE001
        prev_deg = None

    feature = _mate_feature_any_by_name(doc, mate_name)
    bounds = _limit_angle_bounds(feature)
    min_deg = max_deg = None
    if bounds is not None:
        min_deg, max_deg, _defn = bounds
        if requested < min_deg - 1e-6 or requested > max_deg + 1e-6:
            if not clamp:
                raise sw_com.SwError(
                    "OUT_OF_RANGE：请求 %.3f° 超出限位角度配合 %s 的范围 %.3f° ~ %.3f°，未写入；"
                    "需要钳制请用 clamp=true（默认）" % (requested, mate_name, min_deg, max_deg)
                )
            target_deg = min(max(requested, min_deg), max_deg)
            clamped = True
        else:
            target_deg = requested
            clamped = False
    else:
        target_deg = requested
        clamped = False

    try:
        param.SystemValue = math.radians(target_deg)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：写驱动尺寸 %s 失败（%s）" % (param_name, exc))
    sw_com.rebuild(doc)
    read_deg = None
    try:
        read_deg = round(math.degrees(float(sw_com._value(param, "SystemValue"))), 4)
    except Exception:  # noqa: BLE001
        read_deg = None
    if read_deg is None or abs(read_deg - target_deg) > 0.05:
        # 不把 SW 静默拒绝伪装成成功：能恢复就恢复旧值。
        restored = False
        if prev_deg is not None:
            try:
                param.SystemValue = math.radians(prev_deg)
                sw_com.rebuild(doc)
                restored = True
            except Exception:  # noqa: BLE001
                restored = False
        raise sw_com.SwError(
            "DRIVE_REJECTED：请求 %.3f°，目标 %.3f°，回读 %s°；SW 未接受该驱动值%s"
            % (requested, target_deg, read_deg, "（已恢复旧值 %.3f°）" % prev_deg if restored else "")
        )

    status = "clamped" if clamped else "applied"
    result = {
        "action": "drive_angle",
        "mate": mate_name,
        "param": param_name,
        "requestedDeg": round(requested, 4),
        "targetDeg": round(target_deg, 4),
        "appliedDeg": read_deg,
        "previousDeg": prev_deg,
        "clamped": clamped,
        "status": status,
        "accepted": True,
        "minDeg": round(min_deg, 4) if min_deg is not None else None,
        "maxDeg": round(max_deg, 4) if max_deg is not None else None,
        "boundsRead": bounds is not None,
        "snapshot": _snap(doc),
    }
    if clamped:
        result["note"] = "请求 %.3f° 超出限位 [%.3f°, %.3f°]，已钳制为 %.3f°" % (
            requested, min_deg, max_deg, target_deg)
    return result


def _explode(doc, args):
    view_wanted = str(args.get("view") or "").strip()
    want_show = bool(args.get("show", True))
    if args.get("collapse") is not None:
        want_show = not bool(args.get("collapse"))
    prefer_new = bool(args.get("new_view", False))
    prefer_auto = bool(args.get("auto", True))
    positions_before = _positions(doc)
    views_before = _exploded_views(doc)
    count_before = _exploded_count(doc)
    if view_wanted and view_wanted not in views_before:
        raise sw_com.SwError(
            "BAD_REQUEST：找不到爆炸视图 %s（当前：%s）"
            % (view_wanted, ", ".join(views_before) or "无")
        )
    target = view_wanted
    created = False
    reused = False
    method = ""
    errors = []
    if not target and not views_before:
        need_create = True
    elif not target and prefer_new:
        need_create = True
    elif not target and views_before:
        need_create = False
        target = views_before[-1]
        reused = True
    else:
        need_create = False
    if need_create:
        methods = [("AutoExplode", "AutoExplode"), ("CreateExplodedView", "CreateExplodedView")]
        if not prefer_auto:
            methods.reverse()
        for label, name in methods:
            try:
                ret = _call0(doc, name)
                names_now = _exploded_views(doc)
                count_now = _exploded_count(doc)
                grew = names_now or (count_before is not None and count_now is not None and count_now > count_before)
                if grew:
                    created = True
                    method = name
                    if not target and names_now:
                        target = names_now[-1]
                    break
                errors.append("%s→%r" % (name, ret))
            except Exception as exc:  # noqa: BLE001
                errors.append("%s: %s: %s" % (name, type(exc).__name__, exc))
        if not created:
            raise sw_com.SwError("COM_ERROR：创建爆炸视图失败（%s）" % ("; ".join(errors) or "无可用方法"))
    views_after = _exploded_views(doc)
    count_after = _exploded_count(doc)
    if not target and views_after:
        target = views_after[-1]
    shown = False
    show_error = None
    if target or created:
        try:
            _call_args(doc, "ShowExploded2", bool(want_show), target or "")
            shown = bool(want_show)
        except Exception as exc:  # noqa: BLE001
            show_error = "ShowExploded2: %s: %s" % (type(exc).__name__, exc)
            try:
                _call_args(doc, "ShowExploded", bool(want_show))
                shown = bool(want_show)
            except Exception as exc2:  # noqa: BLE001
                show_error += "; ShowExploded: %s: %s" % (type(exc2).__name__, exc2)
    try:
        sw_com.rebuild(doc)
    except Exception:  # noqa: BLE001
        pass
    is_exploded = _is_exploded(doc)
    if show_error and want_show:
        raise sw_com.SwError("COM_ERROR：爆炸视图已%s，但显示失败（%s）" % ("创建" if created else "存在", show_error))
    return {
        "action": "explode",
        "assembly": sw_com.doc_title(doc),
        "created": created,
        "reused": reused,
        "method": method,
        "view": target,
        "viewsBefore": views_before,
        "viewsAfter": views_after,
        "countBefore": count_before,
        "countAfter": count_after,
        "showRequested": bool(want_show),
        "shown": shown if shown else (bool(want_show) and is_exploded is True),
        "isExploded": is_exploded,
        "showError": show_error,
        "attempts": errors,
        "positionsBeforeMm": positions_before,
        "positionsAfterMm": _positions(doc),
    }


def _replace(doc, sw, args):
    comp, comps_before = _one_component(doc, args, top_only=bool(args.get("top", True)))
    old_info = _comp_info(comp)
    old_name = old_info["name"]
    old_path = old_info.get("path") or ""
    new_path = _abs_path(_need(args, "path"))
    if not os.path.exists(new_path):
        raise sw_com.SwError("FILE_NOT_FOUND：%s 不存在" % new_path)
    if not new_path.lower().endswith((".sldprt", ".sldasm")):
        raise sw_com.SwError("BAD_REQUEST：替换目标必须是 .SLDPRT 或 .SLDASM（收到 %s）" % new_path)
    if old_path and os.path.normcase(os.path.abspath(old_path)) == os.path.normcase(new_path):
        raise sw_com.SwError("BAD_REQUEST：新文件与当前组件是同一个文件：%s" % new_path)
    replacement_config = str(args.get("config") or "")
    replace_all = bool(args.get("replace_all", False))
    reattach = bool(args.get("reattach_mates", True))
    use_config_choice = 1 if replacement_config else 0  # swReplaceComponentsConfiguration_e
    old_raw = _raw_transform(comp)
    names_before = [_comp_name(c) for c in comps_before]
    count_before = len(comps_before)
    if not _select_one(doc, comp):
        raise sw_com.SwError("COM_ERROR：选不中要替换的组件 %s" % old_name)
    loaded, opened_now = _ensure_loaded(sw, new_path)
    if loaded is None:
        raise sw_com.SwError("OPEN_FAILED：SW 载入替换件 %s 失败" % new_path)
    returned = None
    call_error = None
    try:
        try:
            returned = doc.ReplaceComponents2(new_path, replacement_config, replace_all, use_config_choice, reattach)
        except Exception as exc:  # noqa: BLE001
            call_error = "%s: %s" % (type(exc).__name__, exc)
    finally:
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
        if opened_now:
            try:
                sw_com.close_document(sw, loaded, discard=True)
            except Exception:  # noqa: BLE001
                pass
        try:
            sw_com._activate_doc(doc)
        except Exception:  # noqa: BLE001
            pass
    try:
        sw_com.rebuild(doc)
    except Exception:  # noqa: BLE001
        pass
    comps_after = _components(doc, top_only=bool(args.get("top", True)))
    after_names = [_comp_name(c) for c in comps_after]
    new_names = [n for n in after_names if n not in names_before]
    new_comps = [c for c in comps_after if _comp_name(c) in new_names]
    if not new_comps:
        norm_new = os.path.normcase(new_path)
        new_comps = [c for c in comps_after if os.path.normcase(str(_comp_info(c).get("path") or "")) == norm_new]
    new_rows = []
    preserved = None
    drift_mm = None
    rot_drift_deg = None
    restored_by = None
    for nc in new_comps:
        raw = _raw_transform(nc)
        drift_mm = round(max(abs(raw[9 + i] - old_raw[9 + i]) * MM for i in range(3)), 4)
        rot_drift_deg = _rotation_delta_deg(old_raw, raw)
        if drift_mm > 0.05 or rot_drift_deg > 0.2:
            ok, how, detail = _apply_transform(doc, nc, old_raw)
            try:
                sw_com.rebuild(doc)
            except Exception:  # noqa: BLE001
                pass
            raw2 = _raw_transform(nc)
            drift_mm = round(max(abs(raw2[9 + i] - old_raw[9 + i]) * MM for i in range(3)), 4)
            rot_drift_deg = _rotation_delta_deg(old_raw, raw2)
            if ok and drift_mm <= 0.05 and rot_drift_deg <= 0.2:
                restored_by = how
            else:
                new_rows.append({"restoreError": detail})
        info = _comp_info(nc)
        info["atMm"] = _comp_position(nc)
        new_rows.append(info)
    preserved = bool(new_rows) and drift_mm is not None and drift_mm <= 0.05 and rot_drift_deg <= 0.2
    old_still_there = old_name in after_names
    if not new_rows or (old_still_there and not new_names):
        raise sw_com.SwError(
            "COM_ERROR：替换 %s 失败（ReplaceComponents2 返回 %r%s；当前组件：%s）"
            % (old_name, returned, ("；" + call_error) if call_error else "", ", ".join(after_names) or "无")
        )
    return {
        "action": "replace",
        "oldComponent": old_info,
        "newComponents": new_rows,
        "replacedCount": len(new_rows),
        "returned": returned,
        "callError": call_error,
        "replaceAll": replace_all,
        "reattachMates": reattach,
        "countBefore": count_before,
        "countAfter": len(comps_after),
        "componentsAfter": after_names,
        "positionPreserved": preserved,
        "positionDriftMm": drift_mm,
        "rotationDriftDeg": rot_drift_deg,
        "restoredBy": restored_by,
        "snapshot": _snap(doc),
    }


def _remove(doc, args):
    top_only = bool(args.get("top", True))
    names = []
    if args.get("component"):
        if isinstance(args.get("component"), str):
            names = [args.get("component")]
        else:
            names = [str(x) for x in args.get("component") if x]
    if args.get("components"):
        if isinstance(args.get("components"), str):
            names.extend([args.get("components")])
        else:
            names.extend([str(x) for x in args.get("components") if x])
    if not names:
        raise sw_com.SwError("BAD_REQUEST：remove 需要 component 或 components（要移除的组件名）")
    comps_before = _components(doc, top_only=top_only)
    hits, missing = _match_component(comps_before, names)
    if missing:
        raise sw_com.SwError(
            "BAD_REQUEST：找不到组件 %s（当前：%s）"
            % (", ".join(missing), ", ".join(_comp_name(c) for c in comps_before) or "无")
        )
    target_names = [_comp_name(c) for c in hits]
    count_before = len(comps_before)
    removed, failed = [], []
    for name in target_names:
        comps_now = _components(doc, top_only=top_only)
        row_hits, _ = _match_component(comps_now, [name])
        if not row_hits:
            failed.append({"name": name, "why": "组件已不在列表中"})
            continue
        comp = row_hits[0]
        if not _select_one(doc, comp):
            failed.append({"name": name, "why": "选不中"})
            continue
        detail = []
        try:
            ret = doc.EditDelete()
            detail.append("EditDelete=%r" % (ret,))
        except Exception as exc:  # noqa: BLE001
            detail.append("EditDelete: %s: %s" % (type(exc).__name__, exc))
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
        try:
            sw_com.rebuild(doc)
        except Exception:  # noqa: BLE001
            pass
        after_names = [_comp_name(c) for c in _components(doc, top_only=top_only)]
        if name in after_names:
            row_hits, _ = _match_component(_components(doc, top_only=top_only), [name])
            if row_hits and _select_one(doc, row_hits[0]):
                try:
                    ext = doc.Extension
                    ret2 = _call_args(ext, "DeleteSelection2", 0)  # swDelete_SelectedComponents
                    detail.append("DeleteSelection2=%r" % (ret2,))
                except Exception as exc:  # noqa: BLE001
                    detail.append("DeleteSelection2: %s: %s" % (type(exc).__name__, exc))
                try:
                    doc.ClearSelection2(True)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    sw_com.rebuild(doc)
                except Exception:  # noqa: BLE001
                    pass
                after_names = [_comp_name(c) for c in _components(doc, top_only=top_only)]
        if name not in after_names:
            removed.append(name)
        else:
            failed.append({"name": name, "why": "; ".join(detail) or "删除后组件仍在"})
    if not removed:
        raise sw_com.SwError(
            "COM_ERROR：移除失败（%s）" % "; ".join("%s(%s)" % (f["name"], f["why"]) for f in failed)
        )
    comps_after = _components(doc, top_only=top_only)
    return {
        "action": "remove",
        "removed": removed,
        "failed": failed,
        "countBefore": count_before,
        "countAfter": len(comps_after),
        "remaining": [_comp_name(c) for c in comps_after],
        "snapshot": _snap(doc),
    }


def assembly(args):
    """装配体组件账与位姿：list / insert / fix / float / mate / gear_check / drive_angle / move / rotate / explode / replace / remove。"""
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档；先 sw_forge_new type=assembly 或 sw_forge_open 一个 .sldasm")
    _require_assembly(doc, "装配操作")

    action = str(args.get("action") or "list").strip().lower()
    top_only = bool(args.get("top", True))

    if action in ("list", "status"):
        comps = _components(doc, top_only=top_only)
        rows = []
        positions = {}
        for comp in comps:
            row = _comp_info(comp)
            pos = _comp_position(comp)
            row["positionMm"] = pos
            positions[row["name"]] = pos
            rows.append(row)
        mates, mate_errors = _list_mates(doc, comps)
        result = {
            "action": "list",
            "assembly": sw_com.doc_title(doc),
            "count": len(rows),
            "components": rows,
            "fixed": sum(1 for r in rows if r.get("fixed")),
            "suppressed": sum(1 for r in rows if r.get("suppressed")),
            "positionsMm": positions,
            "mates": mates,
            "mateCount": len(mates),
        }
        # 2026-12-31：装配体没有 GetPartBox，补组件世界包围盒并集（只读 GetBox）。
        if args.get("bbox", True):
            try:
                abox = sw_com.assembly_box_mm(
                    doc, include_components=bool(args.get("component_bbox", False)))
                if abox is not None:
                    result["bbox"] = abox
                    result["bboxSource"] = "component_get_box"
                    result["bboxTrust"] = "component_world_box"
                else:
                    result["bboxError"] = "装配体组件 GetBox 全部返回空"
            except Exception as exc:  # noqa: BLE001
                result["bboxError"] = "%s: %s" % (type(exc).__name__, exc)
        if mate_errors:
            result["mateReadErrors"] = mate_errors
        return result

    if action == "insert":
        path = _abs_path(_need(args, "path"))
        if not os.path.exists(path):
            raise sw_com.SwError("FILE_NOT_FOUND：%s 不存在" % path)
        # AddComponent5 的 X/Y/Z 是 SolidWorks 内部单位（米），不是 mm。
        # 2026-12-09 实测踩坑：按 mm*1000 传，组件被扔到 50 公里外，
        # 干涉检查自然报 0，看起来像"算法不灵"。
        x = float(args.get("x") or 0.0) / MM
        y = float(args.get("y") or 0.0) / MM
        z = float(args.get("z") or 0.0) / MM
        config = str(args.get("config") or "")
        anchor_raw = str(args.get("anchor") or "origin").strip().lower()
        if anchor_raw in ("part", "part_origin", "零件原点", "origin"):
            anchor = "origin"
        elif anchor_raw in ("center", "centroid", "质心", "包围盒中心"):
            anchor = "centroid"
        else:
            raise sw_com.SwError(
                "BAD_REQUEST：anchor=%s 不认识（可选 origin 零件原点 / centroid SW 默认质心对齐）"
                % args.get("anchor")
            )
        # AddComponent5 只对"本次会话已加载过"的文件有效：文件在磁盘上但没被 SW
        # 打开时，它静默返回 None、一个组件都不插；AddComponent 则返回 False。
        # 2026-12-10 实测（同一份 100×100×20 零件：未打开→None/count 0；
        # 先 open 再插→成功 count 1）。所以插入前先静默载入，插完把活动文档
        # 拉回装配、关掉自己开的那份。
        loaded, opened_now = _ensure_loaded(sw, path)
        if loaded is None:
            raise sw_com.SwError("OPEN_FAILED：SW 载入 %s 失败，无法插入" % path)
        try:
            comp = _insert(doc, path, x, y, z, config)
        finally:
            if opened_now:
                try:
                    sw_com.close_document(sw, loaded, discard=True)
                except Exception:  # noqa: BLE001
                    pass
            # 插入会把活动文档切到刚载入的零件上，拉回装配再返回
            try:
                sw_com._activate_doc(doc)
            except Exception:  # noqa: BLE001
                pass
        if comp is None:
            raise sw_com.SwError("COM_ERROR：插入 %s 失败（AddComponent5 与 InsertComponents2 都没返回组件）" % path)
        # 刚插入的那个对象 GetPathName 可能是空的（对象还没完全绑定），
        # 从组件列表里按名字重取一次，保证返回的 path/config 是真的。
        fresh = comp
        for candidate in _components(doc, top_only=top_only):
            if _comp_name(candidate) == _comp_name(comp):
                fresh = candidate
                break
        requested_mm = [round(x * MM, 2), round(y * MM, 2), round(z * MM, 2)]
        if anchor == "origin":
            # AddComponent5 在本机会把组件按质心自动对齐（传 0 却落到 -质心），
            # 与“x/y/z = 零件原点目标位置”的直觉相反。anchor=origin 时显式把
            # 组件平移改回请求坐标，保留插入时的旋转（通常就是单位阵）。
            current = _raw_transform(fresh)
            wanted = list(current)
            wanted[9], wanted[10], wanted[11] = x, y, z
            placed_by = None
            if _max_diff(current, wanted) > 1e-6:
                ok, placed_by, detail = _apply_transform(doc, fresh, wanted)
                now = _raw_transform(fresh)
                if not ok or _max_diff(now[9:12], wanted[9:12], 3) > 0.05 / MM:
                    raise sw_com.SwError(
                        "INSERT_POSITION_FAILED：%s 已插入，但无法按 anchor=origin 落到请求位置 %s mm（实际 %s mm；%s）"
                        % (_comp_name(fresh), requested_mm, _comp_position(fresh), detail or "变换未生效")
                    )
            info = _comp_info(fresh)
            info["atMm"] = _comp_position(fresh)
            info["requestedMm"] = requested_mm
            info["anchor"] = anchor
            if placed_by:
                info["placedBy"] = placed_by
        else:
            info = _comp_info(fresh)
            # 位置以读回来的变换为准，不回显请求值：AddComponent5 的定位会被
            # SW 的自动对齐修正（实测传 0 却落在 -质心 处），回显请求值等于撒谎。
            info["atMm"] = _comp_position(fresh)
            info["requestedMm"] = requested_mm
            info["anchor"] = anchor
            if info["atMm"] is None:
                info["positionNote"] = "读不到组件变换，位置未知；请在 SolidWorks 里确认"
        return {
            "action": "insert",
            "component": info,
            "anchor": anchor,
            "count": len(_components(doc, top_only=top_only)),
        }

    if action in ("fix", "float"):
        # 兼容组件清单 components，也接受单数组件 component/name，避免误传单数键时静默作用到全部组件。
        wanted = args.get("components")
        single = args.get("component") or args.get("name")
        if wanted is None and single:
            wanted = single
        elif wanted is not None and single:
            first = list(wanted) if isinstance(wanted, (list, tuple)) else [wanted]
            extra = list(single) if isinstance(single, (list, tuple)) else [single]
            wanted = first + extra
        comps = _components(doc, top_only=top_only)
        if wanted:
            if isinstance(wanted, str):
                wanted = [wanted]
            hits, missing = _match_component(comps, wanted)
            if missing:
                raise sw_com.SwError(
                    "BAD_REQUEST：找不到组件 %s（当前：%s）"
                    % (", ".join(missing), ", ".join(_comp_name(c) for c in comps) or "无")
                )
        else:
            hits = comps
        done, skipped = [], []
        for comp in hits:
            if not _select_one(doc, comp):
                skipped.append({"name": _comp_name(comp), "why": "选不中"})
                continue
            try:
                if action == "fix":
                    doc.FixComponent()
                else:
                    doc.UnfixComponent()
                done.append(_comp_name(comp))
            except Exception as exc:  # noqa: BLE001
                skipped.append({"name": _comp_name(comp), "why": "%s: %s" % (type(exc).__name__, exc)})
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
        return {
            "action": action,
            "changed": done,
            "skipped": skipped,
            "count": len(done),
        }

    if action == "mate":
        return _mate(doc, args)

    if action == "gear_check":
        return _gear_check(doc, args)

    if action == "drive_angle":
        return _drive_angle(doc, args)

    if action == "move":
        return _move(doc, args)

    if action == "rotate":
        return _rotate(doc, args)

    if action == "explode":
        return _explode(doc, args)

    if action == "replace":
        return _replace(doc, sw, args)

    if action == "remove":
        return _remove(doc, args)

    raise sw_com.SwError(
        "BAD_REQUEST：action=%s 不认识（可选 list / insert / fix / float / mate / gear_check / drive_angle / move / rotate / explode / replace / remove）" % action
    )
    # 2027-01-01 已进行优化 fp=65fe9a04


# ------------------------------------------------------------ mate

# swMateType_e：2027-01-01 用本机 swconst.dll 反射核对过，不再凭文档抄。
# 关键更正：lock 是 swMateLOCK = 16；7 是 swMateUNKNOWN。
# 2026-12 之前把 lock 写成 7，AddMate5 因此恒返回 None，被误判成“本机不支持 lock”。
MATE_TYPES = {
    "coincident": 0, "concentric": 1, "perpendicular": 2, "parallel": 3,
    "tangent": 4, "distance": 5, "angle": 6, "lock": 16, "symmetric": 8,
}
# swMateAlign_e：closest=2, aligned=0, anti=1
MATE_ALIGNS = {"closest": 2, "aligned": 0, "anti": 1, "anti_aligned": 1,
               "anti-aligned": 1, "反向": 1}
MATE_ERRORS = {
    0: "成功", 1: "未知错误", 2: "实体类型不支持", 3: "配合类型不支持",
    4: "对齐方式不支持", 5: "选择无效", 6: "过约束", 7: "几何冲突",
}
# 中文模板只有三个基准面；bottom/back/left 靠方向反着用同一个面
PLANE_ALIAS = {
    "front": "front", "前视": "front", "前视基准面": "front",
    "top": "top", "上视": "top", "上视基准面": "top",
    "right": "right", "右视": "right", "右视基准面": "right",
    "bottom": "top", "下视": "top", "下视基准面": "top",
    "back": "front", "后视": "front", "后视基准面": "front",
    "left": "right", "左视": "right", "左视基准面": "right",
}
PLANE_CN = {"front": "前视基准面", "top": "上视基准面", "right": "右视基准面"}


def _assembly_stem(doc):
    """装配体在 SelectByID2 里用"标题去掉扩展名"作后缀（不是文件名，也不带 .sldasm）。"""
    title = str(sw_com.doc_title(doc) or "")
    return os.path.splitext(title)[0] or title


def _plane_name(comp, plane):
    """组件内基准面的中文名。默认模板就是三张，别名不够时原样返回让 SW 去判。"""
    alias = str(plane or "front").strip()
    key = PLANE_ALIAS.get(alias.lower(), PLANE_ALIAS.get(alias, None))
    if key:
        return PLANE_CN[key]
    return alias


def _plane_ref(doc, comp, plane):
    """`前视基准面@Part1-1@装配体1` —— SolidWorks 的组件内实体引用格式。"""
    return "%s@%s@%s" % (_plane_name(comp, plane), _comp_name(comp), _assembly_stem(doc))


def _empty_callout():
    """SelectByID2 的 Callout 入参：必须是**空 DISPATCH**。

    配方与实测矩阵已收敛到 `sw_com.empty_dispatch()`（同一份文档上逐个试：
    None / pythoncom.Empty / VARIANT(VT_EMPTY) / VARIANT(VT_NULL) 全部
    -2147352571「类型不匹配」subcode 8；只有 VARIANT(VT_DISPATCH, None) 通）。
    这里只做转发，不在本地再建一份缓存，免得两处配方日后漂移。
    """
    return sw_com.empty_dispatch()


def _selection_count(doc):
    try:
        return int(sw_com._value(sw_com._value(doc, "SelectionManager"),
                                 "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        return -1


# ------------------------------------------------------------ 实体面选择
#
# 2026-12-11 实机摸出来的硬约束，改这段前先读：
#  1. `Component2.GetBodies2(BodyType)` 只吃 **1 个**参数（不是 IPartDoc 那版
#     的 BodyType + VisibleOnly），多传一个立刻 -2147352562「无效的参数数目」。
#  2. Face2 是 RTTI=0 的双接口对象，pywin32 的 CDispatch 调 GetSurface /
#     GetNextFace / Select2 会报 -2147352573「找不到成员」。必须自己按名字取
#     dispid 再 IDispatch::Invoke；Invoke 回来的是**裸 PyIDispatch**，要再
#     Dispatch() 包一层，之后 Surface 的属性才能直接读。
#  3. `face.Select2(append, mark)` 的 **mark 必须给 0**，非 0 静默返回 False。
#  4. **干涉检查会污染选择状态**：同一文档里跑过 interference 之后再 Select2
#     全部返回 False。"先查干涉再建配合"的顺序不成立，得各自单独跑。
#  5. PlaneParams 的法向是曲面参数化法向，侧面基准点的 z 可能和顶面一样。
#     找水平端面必须先用 |nz|≈1 过滤，再比高度，不能直接按 point.z 取极值。

_FACE_CACHE = {}


def _as_dispatch(obj):
    """IDispatch::Invoke 的返回值是裸 PyIDispatch，包回 CDispatch 才能按名字调。"""
    return sw_com.com_unwrap_dispatch(obj)


def _olectl(obj):
    ole = getattr(obj, "_oleobj_", None)
    if ole is None and type(obj).__name__ == "PyIDispatch":
        ole = obj
    return ole


def _face_call(face, name, *args):
    """Face2 / IEntity 的方法与属性统一入口（绕开 pywin32 的成员解析）。"""
    ole = _olectl(face)
    if ole is None:
        raise sw_com.SwError("COM_NULL：面对象没有 IDispatch（%s）" % type(face).__name__)
    try:
        dispid = ole.GetIDsOfNames(name)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：面接口没有成员 %s（%s）" % (name, exc))
    return sw_com.com_invoke_dispatch(ole, dispid, *args)


def _face_geometry(face):
    """把面读成 {kind, radiusMm, axis, normal, pointMm}（零件坐标系、mm）。"""
    surf = _face_call(face, "GetSurface")
    info = {"kind": "other"}
    if surf is None:
        return info
    try:
        if surf.IsCylinder:
            p = surf.CylinderParams
            return {
                "kind": "cylinder",
                "pointMm": [round(float(v) * MM, 4) for v in p[0:3]],
                "axis": [round(float(v), 6) for v in p[3:6]],
                "radiusMm": round(float(p[6]) * MM, 4),
            }
    except Exception:  # noqa: BLE001
        pass
    try:
        if surf.IsPlane:
            p = surf.PlaneParams
            return {
                "kind": "plane",
                "normal": [round(float(v), 6) for v in p[0:3]],
                "pointMm": [round(float(v) * MM, 4) for v in p[3:6]],
            }
    except Exception:  # noqa: BLE001
        pass
    try:
        if surf.IsSphere:
            p = surf.SphereParams
            return {
                "kind": "sphere",
                "centerMm": [round(float(v) * MM, 4) for v in p[0:3]],
                "radiusMm": round(float(p[3]) * MM, 4),
            }
    except Exception:  # noqa: BLE001
        pass
    try:
        if surf.IsTorus:
            p = surf.TorusParams
            return {
                "kind": "torus",
                "centerMm": [round(float(v) * MM, 4) for v in p[0:3]],
                "axis": [round(float(v), 6) for v in p[3:6]],
                "majorMm": round(float(p[6]) * MM, 4),
                "minorMm": round(float(p[7]) * MM, 4),
                "radiusMm": round(float(p[7]) * MM, 4),
            }
    except Exception:  # noqa: BLE001
        pass
    return info


def _component_faces(comp, cache=True):
    """组件内所有实体面。命中缓存直接复用——重复枚举会让上一批 face 指针失效。"""
    key = id(comp)
    if cache and key in _FACE_CACHE:
        return _FACE_CACHE[key]
    try:
        bodies = comp.GetBodies2(0)
    except Exception:  # noqa: BLE001
        bodies = comp.GetBodies(0)
    faces = []
    for body in (bodies or ()):
        face = body.GetFirstFace()
        guard = 0
        while face is not None and guard < 2000:
            guard += 1
            faces.append(face)
            face = _face_call(face, "GetNextFace")
    if cache:
        _FACE_CACHE[key] = faces
    return faces


def _direction_match(got, want, tol=0.02):
    """方向向量比较，允许反向（圆柱轴朝哪头无所谓）。"""
    if not want:
        return True
    want = [float(x) for x in want]
    norm = math.sqrt(sum(v * v for v in want)) or 1.0
    want = [v / norm for v in want]
    got = [float(x) for x in got] or [0.0, 0.0, 0.0]
    same = all(abs(a - b) < tol for a, b in zip(got, want))
    anti = all(abs(a + b) < tol for a, b in zip(got, want))
    return same or anti


def _face_summary(geo):
    """把 _face_geometry 的结果压成回执用的精简面信息。"""
    out = {"kind": geo.get("kind")}
    for key in ("radiusMm", "axis", "pointMm", "normal", "centerMm",
                "majorMm", "minorMm"):
        if geo.get(key) is not None:
            out[key] = geo[key]
    return out


def _match_faces(comp, spec, with_meta=False):
    """按几何谓词在组件里挑一个面。

    spec 可用键（都可省）：
      kind         cylinder / plane / sphere / torus
      radiusMm     圆柱或球半径；环面按 minor 半径匹配，容差 0.05
      majorMm      环面 major 半径，容差 0.05
      minorMm      环面 minor 半径，容差 0.05
      axis         圆柱/环面轴向 [x,y,z]
      normal       平面法向 [x,y,z]
      pointMm      轴线上的点 / 平面上的点 [x,y,z]（到轴线或平面距离 ≤0.1 mm；
                   圆柱按到无限长轴线的垂距算，平面按到平面的法向距离算）
      centerMm     球/环面中心 [x,y,z]（容差 0.1 mm）
      allowAnti    false 时轴/法向只接受同向（默认 true，允许反向）
      horizontal   true 只认 |nz|≈1 的平面（找端面用，别拿侧面凑数）
      pick         first / min_z / max_z / min_radius / max_radius

    这些谓词全部按**组件局部坐标系（mm）**过滤；组件在装配体里被旋转/翻转后，
    请先用组件自身几何或装配前局部坐标换算，不要直接填装配体世界坐标。
    with_meta=True 时返回 (face, geo, meta)，meta 含候选数/歧义列表。
    """
    spec = spec or {}
    kind = str(spec.get("kind") or "").strip().lower()
    radius = spec.get("radiusMm", spec.get("radius_mm"))
    major = spec.get("majorMm", spec.get("major_mm"))
    minor = spec.get("minorMm", spec.get("minor_mm"))
    horizontal = bool(spec.get("horizontal", False))
    axis = spec.get("axis")
    normal = spec.get("normal")
    point = spec.get("pointMm", spec.get("point_mm"))
    center = spec.get("centerMm", spec.get("center_mm"))
    allow_anti = spec.get("allowAnti", spec.get("allow_anti", True))
    pick = str(spec.get("pick") or "first").strip().lower()

    def _dir(got, want, anti_ok):
        if anti_ok:
            return _direction_match(got, want)
        g = [float(x) for x in (got or [0.0, 0.0, 0.0])]
        w = [float(x) for x in want]
        nw = math.sqrt(sum(v * v for v in w)) or 1.0
        w = [v / nw for v in w]
        return all(abs(a - b) < 0.02 for a, b in zip(g, w))

    def _near(got, want, tol=0.1):
        if not got or len(got) < 3:
            return False
        return all(abs(float(a) - float(b)) <= tol for a, b in zip(got[:3], want[:3]))

    def _point_ok(geo, want, tol=0.1):
        """点位置谓词：圆柱按到轴线垂距、平面按到平面法向距离，其余退化为点近邻。"""
        if not want or len(want) < 3:
            return False
        p = [float(v) for v in want[:3]]
        kind = geo.get("kind")
        if kind == "plane" and geo.get("pointMm") and geo.get("normal"):
            base = geo["pointMm"]
            n = [float(v) for v in geo["normal"]]
            nlen = math.sqrt(sum(v * v for v in n)) or 1.0
            dist = abs(sum((p[i] - float(base[i])) * n[i] / nlen for i in range(3)))
            return dist <= tol
        if kind == "cylinder" and geo.get("pointMm") and geo.get("axis"):
            base = geo["pointMm"]
            ax = [float(v) for v in geo["axis"]]
            alen = math.sqrt(sum(v * v for v in ax)) or 1.0
            ax = [v / alen for v in ax]
            v = [p[i] - float(base[i]) for i in range(3)]
            proj = sum(v[i] * ax[i] for i in range(3))
            perp = [v[i] - proj * ax[i] for i in range(3)]
            return math.sqrt(sum(x * x for x in perp)) <= tol
        return _near(geo.get("pointMm"), p, tol)

    rows = []
    for face in _component_faces(comp):
        geo = _face_geometry(face)
        if kind and geo.get("kind") != kind:
            continue
        if radius is not None:
            if geo.get("kind") not in ("cylinder", "sphere", "torus"):
                continue
            got_r = geo.get("radiusMm")
            if got_r is None:
                got_r = geo.get("minorMm")
            if got_r is None or abs(float(got_r) - float(radius)) > 0.05:
                continue
        if major is not None:
            if geo.get("kind") != "torus" or abs(float(geo.get("majorMm") or 0) - float(major)) > 0.05:
                continue
        if minor is not None:
            if geo.get("kind") != "torus" or abs(float(geo.get("minorMm") or 0) - float(minor)) > 0.05:
                continue
        if horizontal and geo.get("kind") == "plane" and abs(geo["normal"][2]) < 0.99:
            continue
        if axis and not _dir(geo.get("axis") or [], axis, bool(allow_anti)):
            continue
        if normal and not _dir(geo.get("normal") or [], normal, bool(allow_anti)):
            continue
        if point is not None and not _point_ok(geo, point, 0.1):
            continue
        if center is not None and not _near(geo.get("centerMm"), center, 0.1):
            continue
        rows.append((face, geo))

    if not rows:
        raise sw_com.SwError(
            "FACE_NOT_FOUND：组件 %s 里没有符合 %s 的面（枚举到 %d 个）"
            % (_comp_name(comp), spec, len(_component_faces(comp)))
        )
    if len(rows) == 1 or pick == "first":
        chosen = rows[0]
    elif pick == "min_z":
        chosen = min(rows, key=lambda t: t[1]["pointMm"][2])
    elif pick == "max_z":
        chosen = max(rows, key=lambda t: t[1]["pointMm"][2])
    elif pick == "min_radius":
        chosen = min(rows, key=lambda t: t[1].get("radiusMm") or 0)
    elif pick == "max_radius":
        chosen = max(rows, key=lambda t: t[1].get("radiusMm") or 0)
    else:
        raise sw_com.SwError(
            "BAD_REQUEST：pick=%s 不支持（first/min_z/max_z/min_radius/max_radius）" % pick)
    if not with_meta:
        return chosen
    meta = {
        "candidateCount": len(rows),
        "ambiguous": len(rows) > 1,
        "matched": _face_summary(chosen[1]),
        "candidates": [_face_summary(row[1]) for row in rows[:8]],
        "candidatesTruncated": len(rows) > 8,
    }
    return chosen[0], chosen[1], meta


def _select_face(face, append):
    """选中组件内的实体面。mark 必须给 0，非 0 会静默返回 False。"""
    return bool(_face_call(face, "Select2", bool(append), 0))


def _drop_face_cache():
    _FACE_CACHE.clear()


# ------------------------------------------------------------ 齿轮配合辅助

GEAR_MATE_KIND = 10  # swMateType_e.swMateGEAR（SW2024 实测 AddMate5 kind=10）


def _parse_gear_teeth(args):
    """读齿轮配合的两个齿数：driver_teeth/driven_teeth，兼容 teeth_a/teeth_b。"""
    def pick(*keys):
        for key in keys:
            if key in args and args.get(key) is not None:
                return args.get(key)
        return None
    raw_a = pick("driver_teeth", "teeth_a", "a_teeth", "gear_numerator")
    raw_b = pick("driven_teeth", "teeth_b", "b_teeth", "gear_denominator")
    if raw_a is None or raw_b is None:
        raise sw_com.SwError(
            "BAD_REQUEST：gear 配合需要 driver_teeth 与 driven_teeth（或 teeth_a / teeth_b），"
            '例如 {"type":"gear","driver_teeth":20,"driven_teeth":40,...}'
        )
    try:
        ta, tb = float(raw_a), float(raw_b)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：齿数必须是正数（收到 driver=%r driven=%r）" % (raw_a, raw_b))
    if not (math.isfinite(ta) and math.isfinite(tb)) or ta <= 0 or tb <= 0:
        raise sw_com.SwError("BAD_REQUEST：齿数必须是有限正数（收到 driver=%r driven=%r）" % (raw_a, raw_b))
    return ta, tb


def _gear_tooth_ratio_matches(teeth_a, teeth_b, numerator, denominator):
    """AddMate5 回读的 IGearMateFeatureData 分子/分母方向会反过来，两种顺序都认。"""
    try:
        num, den = float(numerator), float(denominator)
        ta, tb = float(teeth_a), float(teeth_b)
    except (TypeError, ValueError):
        return False
    if min(num, den, ta, tb) <= 0:
        return False
    got = num / den
    for want in (ta / tb, tb / ta):
        if abs(got - want) <= 1e-6 * max(1.0, abs(want)):
            return True
    return False


def _rotation_vector_deg(old_data, new_data):
    """从前后 Transform2 的旋转矩阵算世界系旋转向量（度，方向=右手定则轴）。

    返回 [rx, ry, rz]：范数是旋转角（度），方向是旋转轴。用于把驱动轴和从动轴的
    转角投影到同一根轴上，从而同时核对传动比大小与正反方向。接近 0° 返回全 0。
    """
    r_old = _mat3_from_data(old_data)
    r_new = _mat3_from_data(new_data)
    delta = _mat3_mul(r_new, _mat3_transpose(r_old))
    tr = delta[0][0] + delta[1][1] + delta[2][2]
    cos_v = max(-1.0, min(1.0, (tr - 1.0) / 2.0))
    angle = math.acos(cos_v)
    if angle < 1e-10:
        return [0.0, 0.0, 0.0]
    skew = [
        delta[2][1] - delta[1][2],
        delta[0][2] - delta[2][0],
        delta[1][0] - delta[0][1],
    ]
    sin_v = 0.5 * math.sqrt(sum(v * v for v in skew))
    if sin_v > 1e-8:
        norm = math.sqrt(sum(v * v for v in skew))
        axis = [v / norm for v in skew]
        deg = math.degrees(angle)
        return [deg * axis[0], deg * axis[1], deg * axis[2]]
    # 接近 180°：用 (R + I)/2 = uu^T 取最大对角列当轴（相位检查一般到不了 180°）
    diag = [(delta[i][i] + 1.0) / 2.0 for i in range(3)]
    k = max(range(3), key=lambda i: diag[i])
    col = [(delta[i][k] + (1.0 if i == k else 0.0)) / 2.0 for i in range(3)]
    norm = math.sqrt(sum(v * v for v in col))
    if norm <= 1e-12:
        return [0.0, 0.0, 0.0]
    axis = [v / norm for v in col]
    deg = math.degrees(angle)
    return [deg * axis[0], deg * axis[1], deg * axis[2]]


def _gear_phase_angles(args):
    """齿轮相位检查的驱动角度列表（度）。phase 是驱动配合 D1 的绝对角度。

    - phases_deg 给了就用给的列表（最多 24 个）；
    - 否则用 [0, step, 2*step, ... samples*step]，step_deg 默认 15，samples 默认 4。
    """
    raw = args.get("phases_deg")
    if raw is not None:
        if not isinstance(raw, (list, tuple)) or not raw:
            raise sw_com.SwError("BAD_REQUEST：phases_deg 必须是非空数组（单位度），如 [0, 15, 30, 45]")
        if len(raw) > 24:
            raise sw_com.SwError("BAD_REQUEST：phases_deg 最多 24 个相位（收到 %d 个）" % len(raw))
        phases = []
        for i, v in enumerate(raw):
            try:
                f = float(v)
            except (TypeError, ValueError):
                raise sw_com.SwError("BAD_REQUEST：phases_deg[%d]=%r 不是数字" % (i, v))
            if not math.isfinite(f):
                raise sw_com.SwError("BAD_REQUEST：phases_deg[%d] 不是有限数字" % i)
            phases.append(f)
        if max(abs(p) for p in phases) > 36000.0:
            raise sw_com.SwError("BAD_REQUEST：phases_deg 超出 ±36000° 范围")
        return phases
    try:
        step = float(args.get("step_deg", 15.0))
        samples = int(args.get("samples", 4))
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：step_deg 必须是数字，samples 必须是整数")
    if not math.isfinite(step) or abs(step) < 1e-9:
        raise sw_com.SwError("BAD_REQUEST：step_deg 不能为 0（否则各相位相同，测不出传动比）")
    if samples < 1 or samples > 20:
        raise sw_com.SwError("BAD_REQUEST：samples 要在 1..20 之间（收到 %d）" % samples)
    if abs(step) * samples > 36000.0:
        raise sw_com.SwError("BAD_REQUEST：step_deg × samples 超出 ±36000° 范围")
    return [0.0] + [step * i for i in range(1, samples + 1)]


def _gear_expected_ratio(num, den, reverse, driver_index, driven_index):
    """按回读定义算从动/驱动运动比（带符号）。

    2026-12-23 SW2024 实测：AddMate5 传 (teethA=20, teethB=40) 后
    IGearMateFeatureData 回读 Numerator=40 / Denominator=20（方向互换），
    entity0 为驱动时实际 driven/driver = -Den/Num = -0.5（反向）。
    Reverse=True（AddMate5 Flip=True）时方向取正。若驱动换成 entity1，则比值取倒数。
    """
    if {int(driver_index), int(driven_index)} != {0, 1}:
        raise sw_com.SwError("COM_ERROR：齿轮配合实体索引异常（driver=%s driven=%s）" % (driver_index, driven_index))
    num, den = float(num), float(den)
    if min(num, den) <= 0:
        raise sw_com.SwError("COM_ERROR：齿轮比非正（num=%s den=%s）" % (num, den))
    ratio_mag = (den / num) if int(driver_index) == 0 else (num / den)
    return ratio_mag * (1.0 if reverse else -1.0)


def _gear_mate_info(feature):
    """回读 MateGearDim 的齿数比、Reverse 与两个引用组件。"""
    info = {
        "feature": str(sw_com._value(feature, "Name") or ""),
        "type": str(sw_com._value(feature, "GetTypeName2") or ""),
        "readBack": False,
        "numerator": None,
        "denominator": None,
        "ratio": None,
        "reverse": None,
        "entities": [],
        "error": None,
    }
    try:
        d = sw_com._value(feature, "GetDefinition")
        if d is None:
            info["error"] = "GetDefinition 返回空"
        else:
            num = float(sw_com._value(d, "GearRatioNumerator"))
            den = float(sw_com._value(d, "GearRatioDenominator"))
            info["numerator"] = num
            info["denominator"] = den
            info["ratio"] = round(num / den, 6) if den else None
            info["reverse"] = bool(sw_com._value(d, "Reverse"))
            info["readBack"] = True
    except Exception as exc:  # noqa: BLE001
        info["error"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        sf = sw_com._value(feature, "GetSpecificFeature2")
        if sf is not None:
            cnt = int(sw_com._value(sf, "GetMateEntityCount") or 0)
            ents = []
            for i in range(cnt):
                try:
                    ent = sw_com._value(sf, "MateEntity", i)
                except Exception:  # noqa: BLE001
                    ent = sf.MateEntity(i)
                comp = sw_com._value(ent, "ReferenceComponent") if ent is not None else None
                ents.append(_comp_name(comp) if comp is not None else None)
            info["entities"] = ents
    except Exception as exc:  # noqa: BLE001
        info["entityError"] = "%s: %s" % (type(exc).__name__, exc)
    return info


def _delete_feature_quiet(doc, feature):
    """尽力删掉刚建出来的坏配合，避免失败后留下脏特征。返回 (ok, detail)。"""
    if feature is None:
        return False, "feature=None"
    detail = []
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    try:
        ok = sw_com._value(feature, "Select2", True, 0)
        if not ok:
            return False, "Select2 返回 False"
    except Exception as exc:  # noqa: BLE001
        return False, "Select2: %s: %s" % (type(exc).__name__, exc)
    for name in ("EditDelete", "DeleteSelection2"):
        try:
            if name == "DeleteSelection2":
                sw_com._value(sw_com._value(doc, "Extension"), name, 0)
            else:
                sw_com._value(doc, name)
            sw_com.rebuild(doc)
            try:
                doc.ClearSelection2(True)
            except Exception:  # noqa: BLE001
                pass
            return True, name
        except Exception as exc:  # noqa: BLE001
            detail.append("%s: %s" % (name, exc))
    return False, "; ".join(detail)


def _mate_feature_any_by_name(doc, name):
    """按名字取任意类型的配合特征（MATE 类型）。tree_items 对隐藏的机械配合
    （如 MateGearDim / 限位角度）不完整，SelectByID2(name, "MATE") +
    GetSelectedObject6 能拿回并验证类型。"""
    if not name:
        return None
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    try:
        ok = sw_com._value(
            sw_com._value(doc, "Extension"), "SelectByID2",
            name, "MATE", 0.0, 0.0, 0.0, False, 0, sw_com.empty_dispatch(), 0)
        if not ok:
            return None
        sm = sw_com._value(doc, "SelectionManager")
        obj = sw_com._value(sm, "GetSelectedObject6", 1, -1)
        if obj is not None:
            return obj
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
    return None


def _mate_feature_by_name(doc, name):
    """按名字取 MateGearDim 齿轮配合特征。"""
    obj = _mate_feature_any_by_name(doc, name)
    if obj is not None and str(sw_com._value(obj, "GetTypeName2") or "") == "MateGearDim":
        return obj
    return None


def _find_gear_mate_feature(doc, name=None):
    """找 MateGearDim；name 为空时返回全部候选 [(name, feature)]。

    2026-12-23 实测：同一装配里先建角度配合再建齿轮配合时，MateGroup 的
    GetFirstSubFeature/GetNextFeature 只列出角度1，树遍历看不到齿轮配合，
    但 SelectByID2("齿轮配合1","MATE") 能选中并回读。因此先查树，再按 SW 默认
    命名（齿轮配合N / GearMateN / Gear MateN）探测；用户改名后请显式传 gear_mate。
    """
    items = sw_com.tree_items(doc)
    found = [(n, feat) for n, tp, feat in items if tp == "MateGearDim"]
    if name is not None:
        for n, feat in found:
            if n == name:
                return [(n, feat)]
        feat = _mate_feature_by_name(doc, name)
        return [(name, feat)] if feat is not None else []
    if not found:
        seen = set()
        for fmt in ("齿轮配合%d", "GearMate%d", "Gear Mate%d"):
            for i in range(1, 21):
                candidate = fmt % i
                if candidate in seen:
                    continue
                feat = _mate_feature_by_name(doc, candidate)
                if feat is None:
                    break
                found.append((candidate, feat))
                seen.add(candidate)
    return found


def _feature_label(obj):
    if obj is None:
        return ""
    for key in ("Name", "Name2"):
        try:
            val = sw_com._value(obj, key)
            if val:
                return str(val)
        except Exception:  # noqa: BLE001
            continue
    return ""


def _feature_type_name(obj):
    if obj is None:
        return ""
    try:
        return str(sw_com._value(obj, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        try:
            return str(sw_com._value(obj, "GetTypeName") or "")
        except Exception:  # noqa: BLE001
            return ""


def _mate_type_key(type_name):
    """把 SolidWorks 配合特征类型名归一成 mate_type。未知时返回空串。"""
    low = str(type_name or "").strip().lower()
    if not low:
        return ""
    if "gear" in low:
        return "gear"
    if "limit" in low and "angle" in low:
        return "limit_angle"
    if "concentric" in low:
        return "concentric"
    if "perpendicular" in low:
        return "perpendicular"
    if "parallel" in low:
        return "parallel"
    if "tangent" in low:
        return "tangent"
    if "distance" in low:
        return "distance"
    if "angle" in low:
        return "angle"
    if "lock" in low:
        return "lock"
    if "symmetric" in low:
        return "symmetric"
    if "coincident" in low:
        return "coincident"
    return ""


def _mate_entity_rows(mate_obj):
    """尽力回读配合引用的实体/组件；读不到返回空列表并由调用方标注。"""
    if mate_obj is None:
        return [], False
    targets = [mate_obj]
    try:
        specific = sw_com._value(mate_obj, "GetSpecificFeature2")
        if specific is not None:
            targets.insert(0, specific)
    except Exception:  # noqa: BLE001
        pass
    for holder in targets:
        try:
            cnt = int(sw_com._value(holder, "GetMateEntityCount") or 0)
        except Exception:  # noqa: BLE001
            continue
        if cnt <= 0:
            continue
        rows = []
        for idx in range(min(cnt, 64)):
            try:
                ent = sw_com._value(holder, "MateEntity", idx)
            except Exception:  # noqa: BLE001
                try:
                    ent = holder.MateEntity(idx)
                except Exception:  # noqa: BLE001
                    ent = None
            if ent is None:
                continue
            comp = None
            ref = None
            try:
                comp = sw_com._value(ent, "ReferenceComponent")
            except Exception:  # noqa: BLE001
                pass
            try:
                ref = sw_com._value(ent, "Reference")
            except Exception:  # noqa: BLE001
                pass
            rows.append({
                "component": _comp_name(comp) if comp is not None else None,
                "referenceType": _feature_type_name(ref) or None,
            })
        if rows:
            return rows, True
    return [], False


def _mate_record(mate_obj):
    entities, readable = _mate_entity_rows(mate_obj)
    tp = _feature_type_name(mate_obj)
    return {
        "name": _feature_label(mate_obj) or "(未命名)",
        "type": _mate_type_key(tp) or tp or "unknown",
        "featureType": tp or None,
        "entities": entities,
        "entitiesReadable": readable,
    }


def _list_mates(doc, comps):
    """列顶层组件引用的全部配合（去重）。读不到的组件记录在 errors。"""
    rows, seen, errors = [], set(), []
    for comp in comps:
        try:
            raw = sw_com._value(comp, "GetMates")
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s: %s" % (_comp_name(comp), type(exc).__name__, exc))
            continue
        for mate in (raw or []):
            if mate is None:
                continue
            label = _feature_label(mate) or "(未命名)"
            if label in seen:
                continue
            seen.add(label)
            row = _mate_record(mate)
            try:
                row["suppressed"] = bool(sw_com._value(mate, "IsSuppressed"))
            except Exception:  # noqa: BLE001
                row["suppressed"] = None
            rows.append(row)
    return rows, errors


def _pose_snapshot_simple(comps):
    state = []
    for comp in comps:
        try:
            values = _raw_transform(comp)
        except Exception:  # noqa: BLE001
            continue
        state.append({
            "comp": comp,
            "name": _comp_name(comp),
            "values": values,
            "fixed": _comp_is_fixed(comp),
        })
    return state


def _plane_key(plane):
    """默认基准面别名归一成 front/top/right；非默认面或名字不认识返回空串。"""
    raw = str(plane or "").strip()
    key = raw.lower()
    if key in PLANE_ALIAS:
        return PLANE_ALIAS[key]
    for alias, canon in PLANE_ALIAS.items():
        if alias and alias == raw:
            return canon
    return ""


def _local_plane_normal(plane_key):
    return {"front": [0.0, 0.0, 1.0],
            "top": [0.0, 1.0, 0.0],
            "right": [1.0, 0.0, 0.0]}.get(plane_key)


def _world_plane(raw, plane_key):
    """把组件默认基准面换算到装配体坐标：返回 (原点 mm, 单位法向)。

    统一走 `spatial.pose_from_transform2`（2026-12-30 实机探针：ArrayData 前 9 数
    是行主序 world→local 旋转，组件局部轴取 R 的三行；局部点 p_world=Rᵀp_local+t）。
    """
    local = _local_plane_normal(plane_key)
    if local is None:
        return None
    frame = spatial.pose_from_transform2(raw, source="assembly_world_plane")
    normal = [
        sum(float(frame[key][i]) * float(local[j])
            for j, key in enumerate(("u", "v", "n")))
        for i in range(3)
    ]
    norm = math.sqrt(sum(v * v for v in normal)) or 1.0
    normal = [v / norm for v in normal]
    point = [float(frame["origin_mm"][i]) for i in range(3)]
    return point, normal


def _plane_relation(raw_a, plane_a, raw_b, plane_b):
    wa = _world_plane(raw_a, plane_a)
    wb = _world_plane(raw_b, plane_b)
    if wa is None or wb is None:
        return None
    pa, na = wa
    pb, nb = wb
    dot_n = abs(sum(na[i] * nb[i] for i in range(3)))
    dot_n = max(0.0, min(1.0, dot_n))
    parallel_deg = round(math.degrees(math.acos(dot_n)), 4)
    delta = [pb[i] - pa[i] for i in range(3)]
    distance = abs(sum(delta[i] * na[i] for i in range(3)))
    return {"parallelDeg": parallel_deg, "distanceMm": round(distance, 4)}


def _mate_pose_deltas(before_state, after_state):
    before_by_name = {e["name"]: e["values"] for e in before_state}
    deltas = {}
    for ent in after_state:
        name = ent["name"]
        old = before_by_name.get(name)
        if old is None:
            continue
        now = ent["values"]
        dxyz = [(now[9 + i] - old[9 + i]) * MM for i in range(3)]
        try:
            rot_deg = _rotation_delta_deg(old, now)
        except Exception:  # noqa: BLE001
            rot_deg = None
        deltas[name] = {
            "translationMm": round(math.sqrt(sum(v * v for v in dxyz)), 4),
            "deltaMm": [round(v, 4) for v in dxyz],
            "rotationDeg": rot_deg,
            "fromMm": [round(old[9 + i] * MM, 3) for i in range(3)],
            "toMm": [round(now[9 + i] * MM, 3) for i in range(3)],
        }
    return deltas


def _mate_postcheck(mtype, chosen, side_plane_keys, pose_before, pose_after,
                    mate_obj, mates_before, mates_after, distance_mm):
    """普通 mate 的后置校验。只校验可证伪的硬条件，不做猜测性判错。

    2026-12-30：把 movedComponents/poseDelta 独立列出来，并区分
      - mate_failure：配合数/类型/实体/固定件移动/平面几何/跳解等硬错误（可回滚）；
      - solver_rearranged_free_components：非目标未约束自由件被求解器重排（警告，不回滚，
        调用方应根据 movedComponents 补约束后再继续）。
    """
    issues = []
    target_names = {_comp_name(comp) for comp, _sel in chosen}
    deltas = _mate_pose_deltas(pose_before, pose_after)
    fixed_by_name = {e["name"]: e.get("fixed") for e in pose_before}
    moved_components = []
    for name, delta in deltas.items():
        trans = float(delta.get("translationMm") or 0.0)
        rot = delta.get("rotationDeg")
        rot_ok = isinstance(rot, (int, float)) and float(rot) > 0.05
        if trans <= 0.05 and not rot_ok:
            continue
        role = ("fixed" if fixed_by_name.get(name) is True
                else ("target" if name in target_names else "nonTargetFree"))
        moved_components.append({
            "component": name,
            "role": role,
            "translationMm": delta.get("translationMm"),
            "rotationDeg": rot,
            "deltaMm": delta.get("deltaMm"),
            "fromMm": delta.get("fromMm"),
            "toMm": delta.get("toMm"),
            "expected": bool(role == "target"),
        })
    moved_components.sort(key=lambda row: (-float(row.get("translationMm") or 0.0),
                                           -float(row.get("rotationDeg") or 0.0)))

    if mates_before is not None and mates_after is not None:
        if mates_after != mates_before + 1:
            issues.append({
                "code": "MATE_COUNT",
                "message": "配合数没有恰好 +1（%s→%s）" % (mates_before, mates_after),
            })

    tp = _feature_type_name(mate_obj)
    got_type = _mate_type_key(tp)
    if got_type and got_type != mtype:
        issues.append({
            "code": "MATE_TYPE",
            "message": "新建配合类型是 %s（%s），不是请求的 %s" % (got_type, tp, mtype),
        })

    entities, entities_readable = _mate_entity_rows(mate_obj)
    ent_names = [row.get("component") for row in entities if row.get("component")]
    if entities_readable and ent_names:
        missing = []
        for target in target_names:
            if not any(name == target or name.split("-", 1)[0] == target.split("-", 1)[0]
                       for name in ent_names):
                missing.append(target)
        if missing:
            issues.append({
                "code": "MATE_ENTITIES",
                "message": "新配合引用组件 %s 未包含目标组件 %s"
                           % (ent_names, sorted(target_names)),
            })
        extra = [name for name in ent_names
                 if not any(name == target or name.split("-", 1)[0] == target.split("-", 1)[0]
                            for target in target_names)]
        if extra:
            issues.append({
                "code": "MATE_ENTITIES_EXTRA",
                "message": "新配合引用了非目标组件 %s" % extra,
            })

    for name, delta in deltas.items():
        moved = delta["translationMm"] > 0.05
        rotated = delta["rotationDeg"] is not None and delta["rotationDeg"] > 0.05
        if name in target_names:
            if fixed_by_name.get(name) is True and (moved or rotated):
                issues.append({
                    "code": "MATE_FIXED_MOVED",
                    "message": "固定目标组件 %s 在配合后被移动/旋转（Δ=%s mm, %s°）"
                               % (name, delta["translationMm"], delta["rotationDeg"]),
                })
        elif moved or rotated:
            issues.append({
                "code": "MATE_NON_TARGET_MOVED",
                "severity": "warning",
                "category": "solver_rearranged_free_components",
                "message": "非目标未约束自由件 %s 被配合求解重排（Δ=%s mm, %s°）；配合本身已建成，"
                           "请按 movedComponents 回读位姿并补约束/限位后再继续"
                           % (name, delta["translationMm"], delta["rotationDeg"]),
                "component": name,
                "translationMm": delta["translationMm"],
                "rotationDeg": delta["rotationDeg"],
            })

    before_map = {e["name"]: e["values"] for e in pose_before}
    after_map = {e["name"]: e["values"] for e in pose_after}
    name_a = _comp_name(chosen[0][0])
    name_b = _comp_name(chosen[1][0])
    geometry_check = None
    if (mtype in ("distance", "coincident") and side_plane_keys
            and side_plane_keys[0] and side_plane_keys[1]
            and name_a in before_map and name_b in before_map
            and name_a in after_map and name_b in after_map):
        before_rel = _plane_relation(before_map[name_a], side_plane_keys[0],
                                     before_map[name_b], side_plane_keys[1])
        after_rel = _plane_relation(after_map[name_a], side_plane_keys[0],
                                    after_map[name_b], side_plane_keys[1])
        if before_rel and after_rel:
            want_dist = abs(float(distance_mm)) if mtype == "distance" else 0.0
            geometry_check = {
                "before": before_rel,
                "after": after_rel,
                "expectedDistanceMm": round(want_dist, 4),
            }
            if after_rel["parallelDeg"] > 0.2:
                issues.append({
                    "code": "MATE_PLANES_NOT_PARALLEL",
                    "message": "配合后两基准面不平行（%s°）" % after_rel["parallelDeg"],
                })
            if abs(after_rel["distanceMm"] - want_dist) > 0.1:
                issues.append({
                    "code": "MATE_DISTANCE_MISMATCH",
                    "message": "配合后平面距离 %.4f mm，不是请求的 %.4f mm"
                               % (after_rel["distanceMm"], want_dist),
                })
            before_ok = (before_rel["parallelDeg"] <= 0.2
                         and abs(before_rel["distanceMm"] - want_dist) <= 0.1)
            if before_ok:
                moved_targets = []
                for target in sorted(target_names):
                    delta = deltas.get(target)
                    if not delta:
                        continue
                    if (delta["translationMm"] > 0.5
                            or (delta["rotationDeg"] is not None and delta["rotationDeg"] > 0.2)):
                        moved_targets.append({
                            "component": target,
                            "translationMm": delta["translationMm"],
                            "rotationDeg": delta["rotationDeg"],
                        })
                if moved_targets:
                    issues.append({
                        "code": "MATE_ALREADY_SATISFIED_BUT_JUMPED",
                        "message": "配合前几何已满足目标，但求解器把目标组件移到另一解（%s）；"
                                   "请检查 align/flip 或约束顺序" % moved_targets,
                    })

    blocking_issues = [item for item in issues if item.get("severity", "error") == "error"]
    free_rearranged = [row["component"] for row in moved_components if row["role"] == "nonTargetFree"]
    classification = (
        "mate_failure" if blocking_issues
        else ("solver_rearranged_free_components" if free_rearranged else "ok")
    )
    return {
        "ok": not blocking_issues,
        "blocking": bool(blocking_issues),
        "classification": classification,
        "issues": issues,
        "blockingIssues": blocking_issues,
        "warnings": [item for item in issues if item.get("severity") == "warning"],
        "mateType": got_type or tp or None,
        "mateEntities": entities,
        "mateEntitiesReadable": entities_readable,
        "poseDeltas": deltas,
        "poseDelta": deltas,
        "movedComponents": moved_components,
        "solverRearrangedFreeComponents": free_rearranged,
        "geometry": geometry_check,
        "targets": sorted(target_names),
    }


def _lock_two_components(doc, args):
    """lock 的两个组件：收 a/b（或 first/second）里的 component 名并解析成 IComponent2。"""
    sides = []
    for key in ("a", "b", "first", "second"):
        if key in args and isinstance(args[key], dict):
            sides.append(args[key])
    if len(sides) < 2:
        raise sw_com.SwError(
            "BAD_REQUEST：lock 需要 a 与 b 两个组件，例如 "
            "{type:'lock', a:{component:'Part1-1'}, b:{component:'Part2-1'}}"
        )
    comps = _components(doc, top_only=True)
    if not comps:
        raise sw_com.SwError("NO_COMPONENT：装配体里还没有组件（先 action=insert 插两个零件）")
    names = [_comp_name(c) for c in comps]
    chosen = []
    for side in sides[:2]:
        wanted = str(side.get("component") or side.get("name") or "").strip()
        hit, _missing = _match_component(comps, [wanted]) if wanted else ([], [])
        if not hit:
            raise sw_com.SwError(
                "BAD_REQUEST：找不到组件 %r（当前：%s）" % (wanted, ", ".join(names))
            )
        chosen.append(hit[0])
    name_a, name_b = _comp_name(chosen[0]), _comp_name(chosen[1])
    if name_a == name_b:
        raise sw_com.SwError("BAD_REQUEST：a 与 b 指向同一个组件，lock 至少需要两个组件")
    return chosen, name_a, name_b


def _mate_feature_error(mate_obj):
    """回读配合特征的错误码：IFeature.GetErrorCode2(out warning)。

    late binding 下 out bool 未必回填，按三种返回形态收：tuple / int / None。
    code=0 才是干净；code 非 0 且 warning=False 是重建错误，warning=True 只是警告。
    2027-01-01 首版：只报事实，不据此回滚（回滚仍以后置校验为准）。
    """
    raw = None
    detail = ""
    for args in ((sw_com._byref_bool(),), ()):
        try:
            raw = sw_com._value(mate_obj, "GetErrorCode2", *args)
        except Exception as exc:  # noqa: BLE001
            detail = "%s: %s" % (type(exc).__name__, exc)
            continue
        if raw is not None:
            break
    if raw is None:
        return {"readable": False, "code": None, "warning": None, "detail": detail or "GetErrorCode2 返回空"}
    code = None
    warning = None
    if isinstance(raw, (tuple, list)):
        nums = [v for v in raw if isinstance(v, (int, bool))]
        if nums:
            code = int(nums[0])
        if len(nums) > 1:
            warning = bool(nums[1])
    elif isinstance(raw, (int, bool)):
        code = int(raw)
    if code is None:
        return {"readable": False, "code": None, "warning": warning,
                "detail": "GetErrorCode2 返回 %r（out bool 未回填）" % (raw,)}
    detail = "无错误"
    if code != 0:
        detail = "重建错误 %d（%s）" % (code, "警告级" if warning else "错误级")
    return {"readable": True, "code": code, "warning": bool(warning), "detail": detail}


def _create_lock_mate(doc, args):
    """lock 配合入口：优先原生 swMateLOCK(16)，失败再按 lock_mode 决定是否退回三向基准面。

    历史：2026-12 因为把 lock 传成 7（实际是 swMateUNKNOWN），AddMate5 恒返回 None，
    于是用 front/top/right 三向 coincident 做等价实现。2027-01-01 用本机 swconst.dll
    反射确认 lock=16、并在参考仓（solidworks-mcp-soheil）里看到原生 lock 走得通，
    因此改成“原生优先、平面兜底”。
    lock_mode: auto（默认，原生失败退平面）/ native（只走原生，失败即报错）/ planes（直接走平面）
    """
    mode = str(args.get("lock_mode") or args.get("lockMode") or "auto").strip().lower()
    if mode not in ("auto", "native", "planes"):
        raise sw_com.SwError("BAD_REQUEST：lock_mode 只支持 auto / native / planes（收到 %r）" % mode)
    if mode != "planes":
        try:
            return _create_native_lock_mate(doc, args)
        except sw_com.SwError as exc:
            if mode == "native":
                raise
            native_fail = {
                "code": str(getattr(exc, "code", "") or (exc.args[0] if exc.args else "")),
                "message": str(exc),
            }
            res = _create_lock_mate_by_planes(doc, args)
            res["attempts"] = ["native-lock(16): failed: %s" % native_fail["code"], "plane-coincident: 3 steps ok"]
            res["rigidGroup"]["note"] = (
                "原生 swMateLOCK(16) 未建成（%s），已退回三向基准面重合刚性组；"
                "组件坐标系按锚点对齐，不保留任意初始相对位姿" % native_fail["code"]
            )
            res["nativeAttempt"] = native_fail
            return res
    return _create_lock_mate_by_planes(doc, args)


def _create_native_lock_mate(doc, args):
    """原生 lock 配合：选中两个 COMPONENT 后 AddMate5(swMateLOCK=16)。

    判据三层：mate 对象非空 → 配合数 +1 → GetErrorCode2 == 0（读不到就如实标未读）。
    失败会清选择并把失败事实抛给上层（auto 模式上层会退平面兜底）。
    """
    chosen, name_a, name_b = _lock_two_components(doc, args)
    align_key = str(args.get("lock_align") or args.get("align") or "closest").strip().lower()
    if align_key not in MATE_ALIGNS:
        raise sw_com.SwError(
            "BAD_REQUEST：lock_align=%s 不支持（可用 aligned / anti / closest）" % align_key
        )
    align = MATE_ALIGNS[align_key]
    flip = bool(args.get("flip", False))
    pose_before = _pose_snapshot_simple(_components(doc, top_only=True))
    mates_before = _mate_count(doc)
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    empty = sw_com.empty_dispatch()
    if not _select_one(doc, chosen[0]):
        raise sw_com.SwError("SELECT_FAILED：选不中组件 %s" % name_a)
    append_ok = False
    for call in (lambda: chosen[1].Select4(True, empty, False),
                 lambda: chosen[1].Select4(True, sw_com.empty_dispatch(), False),
                 lambda: chosen[1].Select2(True, 0),
                 lambda: chosen[1].Select(True)):
        try:
            if call():
                append_ok = True
                break
        except Exception:  # noqa: BLE001
            continue
    if not append_ok:
        raise sw_com.SwError("SELECT_FAILED：选不中第二个组件 %s（lock 需要同时选中两个组件）" % name_b)
    payload = (MATE_TYPES["lock"], align, flip,
               0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
               False, False, 0, sw_com._byref_int(0))
    try:
        raw = sw_com._value(doc, "AddMate5", *payload)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：原生 lock AddMate5(16) 抛错（%s: %s）" % (type(exc).__name__, exc))
    mate_obj = raw[0] if isinstance(raw, (tuple, list)) and raw else raw
    mates_after = _mate_count(doc)
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    if mate_obj is None or mate_obj is False:
        raise sw_com.SwError(
            "MATE_FAILED：原生 lock 没建成（配合数 %s→%s）。常见原因：两件都固定、"
            "或两件是同一实例的不同配置" % (mates_before, mates_after)
        )
    if mates_after == mates_before:
        raise sw_com.SwError(
            "MATE_FAILED：AddMate5(16) 返回了对象但配合数没变（%s→%s），按未建成处理"
            % (mates_before, mates_after)
        )
    feature_error = _mate_feature_error(mate_obj)
    mate_name = ""
    try:
        mate_name = str(sw_com._value(mate_obj, "Name"))
    except Exception:  # noqa: BLE001
        mate_name = ""
    pose_after = _pose_snapshot_simple(_components(doc, top_only=True))
    deltas = _mate_pose_deltas(pose_before, pose_after)
    fixed_by_name = {e["name"]: e.get("fixed") for e in pose_before}
    moved = []
    for name, delta in deltas.items():
        trans = float(delta.get("translationMm") or 0.0)
        rot = delta.get("rotationDeg")
        if trans <= 0.05 and not (isinstance(rot, (int, float)) and float(rot) > 0.05):
            continue
        moved.append({
            "component": name,
            "role": "fixed" if fixed_by_name.get(name) is True else "target",
            "translationMm": delta.get("translationMm"),
            "rotationDeg": rot,
            "deltaMm": delta.get("deltaMm"),
            "fromMm": delta.get("fromMm"),
            "toMm": delta.get("toMm"),
            "expected": fixed_by_name.get(name) is not True,
        })
    moved.sort(key=lambda row: (-float(row.get("translationMm") or 0.0),
                                -float(row.get("rotationDeg") or 0.0)))
    warnings = []
    if feature_error.get("readable") and feature_error.get("code") not in (0, None):
        warnings.append("featureError=%s（%s）" % (feature_error.get("code"), feature_error.get("detail")))
    return {
        "action": "mate",
        "assembly": sw_com.doc_title(doc),
        "type": "lock",
        "align": align_key,
        "flip": flip,
        "distance_mm": 0.0,
        "angle_deg": 0.0,
        "selection": ["%s × %s（原生 lock / swMateLOCK=16）" % (name_a, name_b)],
        "selectedCount": 2,
        "mate": mate_name or "(未命名)",
        "error": -1,
        "errorName": "原生 lock 已建成（swMateLOCK=16；out errorStatus 在 late binding 下不可读）",
        "featureError": feature_error,
        "matesBefore": mates_before,
        "matesAfter": mates_after,
        "componentsAfterMm": {side: _comp_position(comp) for side, comp in (("a", chosen[0]), ("b", chosen[1]))},
        "faceMatches": {"a": {"component": name_a, "source": "component"}, "b": {"component": name_b, "source": "component"}},
        "posesBeforeMm": {e["name"]: [round(e["values"][9 + i] * MM, 2) for i in range(3)] for e in pose_before},
        "posesAfterMm": {e["name"]: [round(e["values"][9 + i] * MM, 2) for i in range(3)] for e in pose_after},
        "postCheck": {
            "ok": True,
            "classification": "ok",
            "issues": [],
            "blocking": False,
            "blockingIssues": [],
            "warnings": warnings,
            "steps": [{"mate": mate_name, "matesBefore": mates_before, "matesAfter": mates_after,
                       "featureError": feature_error}],
        },
        "movedComponents": moved,
        "poseDelta": deltas,
        "solveGuard": {
            "classification": "ok",
            "blocking": False,
            "issues": [],
            "blockingIssues": [],
            "warnings": warnings,
            "solverRearrangedFreeComponents": [],
            "note": "原生产 lock 已建成：保留两件当前相对位姿并完全锁死；比三向基准面重合更贴合“刚性组”语义",
        },
        "attempts": ["native-lock(swMateLOCK=16): ok"],
        "snapshot": _snap(doc),
        "rigidGroup": {
            "mode": "native_lock",
            "nativeLock": True,
            "mateCount": 1,
            "mates": [{"mate": mate_name}],
            "align": align_key,
            "note": "原生 swMateLOCK（16）；两件相对位姿由 lock 保持，不强制按基准面重新对齐",
        },
    }


def _create_lock_mate_by_planes(doc, args):
    """平面兜底：用三向默认基准面重合等价实现 lock。

    只在原生 lock 失败（或 lock_mode=planes）时使用。它会把两件坐标系按基准面对齐，
    不保留任意初始相对位姿，且三个重合会过度约束，运动演示前应优先用原生 lock。
    """
    chosen, name_a, name_b = _lock_two_components(doc, args)
    comps = _components(doc, top_only=True)
    raw_planes = args.get("lock_planes", args.get("planes"))
    if raw_planes is None:
        plane_raw = ["front", "top", "right"]
    elif isinstance(raw_planes, str):
        plane_raw = [p for p in re.split(r"[,/\s]+", raw_planes) if p]
    elif isinstance(raw_planes, (list, tuple)):
        plane_raw = list(raw_planes)
    else:
        raise sw_com.SwError("BAD_REQUEST：lock_planes 需要数组或逗号分隔的基准面名")
    planes = []
    for raw in plane_raw:
        key = _plane_key(raw)
        if not key:
            raise sw_com.SwError(
                "BAD_REQUEST：lock_planes 只支持默认基准面 front/top/right（收到 %r）" % raw
            )
        if key not in planes:
            planes.append(key)
    if len(planes) != 3 or set(planes) != {"front", "top", "right"}:
        raise sw_com.SwError(
            "BAD_REQUEST：lock 需要恰好三个互不相同的默认基准面（front/top/right），当前 %s；"
            "三向重合才能完全锁死平移与旋转" % planes
        )
    align_key = str(args.get("lock_align") or args.get("align") or "aligned").strip().lower()
    if align_key not in MATE_ALIGNS:
        raise sw_com.SwError(
            "BAD_REQUEST：lock_align=%s 不支持（可用 aligned / anti / closest）" % align_key
        )

    pose_before = _pose_snapshot_simple(comps)
    mates_before = _mate_count(doc)
    created = []
    step_results = []
    try:
        for plane in planes:
            sub_args = {
                "type": "coincident",
                "a": {"component": name_a, "plane": plane},
                "b": {"component": name_b, "plane": plane},
                "align": align_key,
            }
            res = _mate(doc, sub_args)
            mate_name = str(res.get("mate") or "")
            created.append({"plane": plane, "mate": mate_name})
            step_results.append({
                "plane": plane,
                "mate": mate_name,
                "matesBefore": res.get("matesBefore"),
                "matesAfter": res.get("matesAfter"),
                "postCheckOk": (res.get("postCheck") or {}).get("ok"),
            })
    except Exception as exc:  # noqa: BLE001
        rollback_rows = []
        for item in reversed(created):
            feat = _mate_feature_any_by_name(doc, item["mate"]) if item["mate"] else None
            if feat is None:
                rollback_rows.append({"plane": item["plane"], "mate": item["mate"],
                                      "deleted": False, "detail": "未找到已建配合特征"})
                continue
            ok, detail = _delete_feature_quiet(doc, feat)
            rollback_rows.append({"plane": item["plane"], "mate": item["mate"],
                                  "deleted": bool(ok), "detail": detail})
        pose_restore = _restore_pose_state(doc, {
            "components": [{"comp": e["comp"], "name": e["name"], "values": e["values"]}
                           for e in pose_before],
            "params": [],
        })
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
        orig_code = ""
        if isinstance(exc, sw_com.SwError):
            orig_code = str(getattr(exc, "code", "") or (exc.args[0] if exc.args else ""))
        err = sw_com.SwError(
            "MATE_FAILED：lock 刚性组第 %d/%d 个基准面重合失败（%s）；"
            "已回滚 %d 个已建配合，位姿恢复=%s。%s。"
            "lock 在本机由 front/top/right 三向基准面重合等价实现；"
            "目标件须先 float，也可改用逐对 coincident/距离配合显式锁定"
            % (len(created) + 1, len(planes), orig_code,
               len(created), "成功" if pose_restore.get("ok") else "未完全成功",
               "若目标为固定件请先 action=float")
        )
        err.data = {
            "code": "MATE_FAILED",
            "mateType": "lock",
            "rigidGroup": True,
            "planes": planes,
            "failedStep": len(created) + 1,
            "failedPlane": planes[len(created)] if len(created) < len(planes) else None,
            "matesCreated": created,
            "rollback": {
                "deleted": rollback_rows,
                "poseRestore": pose_restore,
            },
            "stepResults": step_results,
            "suggestions": [
                "目标组件若为固定件，先 action=float 再建 lock",
                "可改用逐对 mate type=coincident（front/top/right）或显式距离/角度配合",
                "若组件坐标系不一致，先确认需要对齐默认基准面还是保留当前相对位姿",
            ],
        }
        if isinstance(exc, sw_com.SwError):
            # 保留原始异常类，但把信息换成可操作版本
            raise err from exc
        raise err

    pose_after = _pose_snapshot_simple(comps)
    deltas = _mate_pose_deltas(pose_before, pose_after)
    fixed_by_name = {e["name"]: e.get("fixed") for e in pose_before}
    moved = []
    for name, delta in deltas.items():
        trans = float(delta.get("translationMm") or 0.0)
        rot = delta.get("rotationDeg")
        if trans <= 0.05 and not (isinstance(rot, (int, float)) and float(rot) > 0.05):
            continue
        moved.append({
            "component": name,
            "role": "fixed" if fixed_by_name.get(name) is True else "target",
            "translationMm": delta.get("translationMm"),
            "rotationDeg": rot,
            "deltaMm": delta.get("deltaMm"),
            "fromMm": delta.get("fromMm"),
            "toMm": delta.get("toMm"),
            "expected": fixed_by_name.get(name) is not True,
        })
    moved.sort(key=lambda row: (-float(row.get("translationMm") or 0.0),
                                -float(row.get("rotationDeg") or 0.0)))
    mates_after = _mate_count(doc)
    after = {"a": _comp_position(chosen[0]), "b": _comp_position(chosen[1])}
    poses_before_mm = {
        e["name"]: [round(e["values"][9 + i] * MM, 2) for i in range(3)]
        for e in pose_before
    }
    poses_after_mm = {
        e["name"]: [round(e["values"][9 + i] * MM, 2) for i in range(3)]
        for e in pose_after
    }
    return {
        "action": "mate",
        "assembly": sw_com.doc_title(doc),
        "type": "lock",
        "align": align_key,
        "flip": False,
        "distance_mm": 0.0,
        "angle_deg": 0.0,
        "selection": [
            "%s × %s（%s 三向基准面重合）" % (name_a, name_b, "/".join(planes))
        ],
        "selectedCount": 6,
        "mate": "刚性组(%d个配合)" % len(created),
        "error": -1,
        "errorName": "三向基准面重合刚性组已建成（非原生 lock）",
        "matesBefore": mates_before,
        "matesAfter": mates_after,
        "componentsAfterMm": after,
        "faceMatches": {
            "a": {"component": name_a, "source": "plane", "planes": planes},
            "b": {"component": name_b, "source": "plane", "planes": planes},
        },
        "posesBeforeMm": poses_before_mm,
        "posesAfterMm": poses_after_mm,
        "postCheck": {
            "ok": True,
            "classification": "ok",
            "issues": [],
            "blocking": False,
            "blockingIssues": [],
            "warnings": [],
            "steps": step_results,
        },
        "movedComponents": moved,
        "poseDelta": deltas,
        "solveGuard": {
            "classification": "ok",
            "blocking": False,
            "issues": [],
            "blockingIssues": [],
            "warnings": [],
            "solverRearrangedFreeComponents": [],
            "note": "已通过三向基准面重合锁成刚性组；按基准面对齐，不保留任意初始相对位姿",
        },
        "attempts": ["lock-plane-coincident: 3 steps all ok"],
        "snapshot": _snap(doc),
        "rigidGroup": {
            "mode": "plane_coincident_lock",
            "nativeLock": False,
            "planes": planes,
            "align": align_key,
            "mateCount": len(created),
            "mates": created,
            "note": "本机 AddMate5(kind=7) 返回 None，lock 以 front/top/right 三向基准面重合等价实现；"
                    "组件坐标系会按锚点对齐，不保留任意初始相对位姿",
        },
    }


def _mate(doc, args):
    """在两个组件之间建配合：基准面/实体面配合 + 齿轮运动配合。

    a / b 两种写法都收：
      {"component": "Part1-1", "plane": "front"}
      {"component": "Part1-1", "face": {"kind": "cylinder", "radiusMm": 25}}
    参数形状照已验证的 AddMate5（14 个位置入参 + 1 个 out errorStatus）。
    mate_type=gear 时额外需要 driver_teeth / driven_teeth（或 teeth_a / teeth_b），
    a/b 必须是两个组件的圆柱面；reverse 等价 AddMate5 的 Flip（回读 IGearMateFeatureData.Reverse）。
    """
    mtype = str(args.get("type") or args.get("mate_type") or "coincident").strip().lower().replace("-", "_")
    if mtype in ("limitangle", "angle_limit"):
        mtype = "limit_angle"
    if mtype in ("gear_mate", "gear_ratio", "gearmate"):
        mtype = "gear"
    if mtype not in MATE_TYPES and mtype not in ("limit_angle", "gear"):
        raise sw_com.SwError(
            "BAD_REQUEST：type=%s 不支持（可选 %s / limit_angle / gear）"
            % (mtype, " / ".join(sorted(MATE_TYPES)))
        )
    if mtype == "lock":
        return _create_lock_mate(doc, args)
    gear_teeth = _parse_gear_teeth(args) if mtype == "gear" else None
    align_key = str(args.get("align") or "closest").strip().lower()
    align = MATE_ALIGNS.get(align_key, 2)
    flip = bool(args.get("flip", False))
    # 当前约定：AddMate5 第 3 参（Flip）恒 false，翻转走 align=anti(1)。
    # 齿轮配合例外：AddMate5 的 Flip 直接对应 IGearMateFeatureData.Reverse；
    # 用 reverse 或 flip 指定，不再改写成 align=anti。
    if mtype == "gear":
        reverse = args.get("reverse")
        gear_flip = bool(reverse) if reverse is not None else flip
        flip = gear_flip
    else:
        gear_flip = False
        if flip and args.get("align") is None:
            align = MATE_ALIGNS["anti"]
            align_key = "anti"
    if mtype == "gear" and args.get("align") is None:
        align = MATE_ALIGNS["closest"]
        align_key = "closest"
    distance_mm = float(args.get("distance_mm", args.get("distance", 0.0)) or 0.0)
    angle_given = ("angle_deg" in args) or ("angle" in args)
    angle_deg = float(args.get("angle_deg", args.get("angle", 0.0)) or 0.0)
    min_deg = max_deg = 0.0
    if mtype == "distance" and abs(distance_mm) == 0.0 and not args.get("distance_mm"):
        distance_mm = 0.0  # 0 mm 贴合也是合法配合（等价 coincident），不拦
    if mtype == "angle" and angle_deg == 0.0:
        raise sw_com.SwError("BAD_REQUEST：angle 配合需要 angle_deg（度）")
    if mtype == "limit_angle":
        mn = args.get("min_angle_deg", args.get("min_angle"))
        mx = args.get("max_angle_deg", args.get("max_angle"))
        if mn is None or mx is None:
            raise sw_com.SwError(
                "BAD_REQUEST：limit_angle 需要 min_angle_deg 与 max_angle_deg（度），"
                "例如 {type:'limit_angle', a:{component:'页板B-1',plane:'right'}, "
                "b:{component:'页板A-1',plane:'right'}, min_angle_deg:0, max_angle_deg:180, "
                "angle_deg:90, flip:true}。a/b 顺序与 flip 决定角度从哪一侧起算"
            )
        min_deg, max_deg = float(mn), float(mx)
        if not (max_deg > min_deg):
            raise sw_com.SwError("BAD_REQUEST：limit_angle 需 max_angle_deg > min_angle_deg（收到 %.3f..%.3f）" % (min_deg, max_deg))

    sides = []
    for key in ("a", "b", "first", "second"):
        if key in args and isinstance(args[key], dict):
            sides.append(args[key])
    if len(sides) < 2:
        raise sw_com.SwError(
            "BAD_REQUEST：mate 需要 a 与 b 两个对象，各写 "
            '{"component":"Part1-1","plane":"front"}'
        )
    comps = _components(doc, top_only=True)
    if not comps:
        raise sw_com.SwError("NO_COMPONENT：装配体里还没有组件（先 action=insert 插两个零件）")
    names = [_comp_name(c) for c in comps]
    chosen = []
    side_plane_keys = []
    for side in sides[:2]:
        wanted = str(side.get("component") or side.get("name") or "").strip()
        hit, _missing = _match_component(comps, [wanted]) if wanted else ([], [])
        if not hit:
            raise sw_com.SwError(
                "BAD_REQUEST：找不到组件 %r（当前：%s）" % (wanted, ", ".join(names))
            )
        # side 里给的是 {"face": {...}} 就走实体面，给 plane 才走基准面。
        if isinstance(side.get("face"), dict):
            if mtype == "gear" and str(side["face"].get("kind") or "").strip().lower() != "cylinder":
                raise sw_com.SwError(
                    "BAD_REQUEST：gear 配合的 a/b 只接受圆柱面"
                    '（face:{"kind":"cylinder","radiusMm":25}）；平面基准面不能建齿轮配合'
                )
            chosen.append((hit[0], ("face", side["face"])))
            side_plane_keys.append(None)
        else:
            if mtype == "gear":
                raise sw_com.SwError(
                    "BAD_REQUEST：gear 配合的 a/b 需要各给一个圆柱面 face 对象"
                    '（如 {"component":"gearA-1","face":{"kind":"cylinder","radiusMm":25}}），不能用 plane'
                )
            plane_raw = str(side.get("plane") or "front")
            chosen.append((hit[0], ("plane", plane_raw)))
            side_plane_keys.append(_plane_key(plane_raw))
    if _comp_name(chosen[0][0]) == _comp_name(chosen[1][0]):
        raise sw_com.SwError("BAD_REQUEST：a 与 b 指向同一个组件，配合至少需要两个组件")
    if mtype == "gear":
        fixed_flags = [_comp_is_fixed(comp) for comp, _sel in chosen]
        if all(flag is True for flag in fixed_flags):
            raise sw_com.SwError(
                "BAD_REQUEST：gear 配合需要至少一个可动组件；a=%s、b=%s 都是固定件。"
                "先 action=float 释放其中一个再建配合（失败前不会创建任何配合）"
                % (_comp_name(chosen[0][0]), _comp_name(chosen[1][0]))
            )

    # 选两个基准面：第一个不 append，第二个 append。
    # Callout 必须是**空 DISPATCH**：2026-12-10 实测 None / pythoncom.Empty /
    # VARIANT(VT_EMPTY) / VARIANT(VT_NULL) 全部报 -2147352571（参数 8 类型不匹配），
    # 只有 VARIANT(VT_DISPATCH, None) 返回 True——和 sw_com 注释 10 里 SaveAs 的
    # ExportData 是同一个坑。清选择用 doc.ClearSelection2：装配文档下拿到的
    # SelectionManager 在 late binding 里不暴露 ClearSelection2。
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    refs = []
    face_matches = {}
    _drop_face_cache()  # 每次建配合前重扫，配合求解后几何会变，旧 face 指针不可靠
    for index, (comp, sel) in enumerate(chosen):
        side_key = "a" if index == 0 else "b"
        if sel[0] == "face":
            face, geo, face_meta = _match_faces(comp, sel[1], with_meta=True)
            face_matches[side_key] = {
                "component": _comp_name(comp),
                "source": "face",
                "matched": face_meta["matched"],
                "candidateCount": face_meta["candidateCount"],
                "ambiguous": face_meta["ambiguous"],
                "candidates": face_meta["candidates"],
                "candidatesTruncated": face_meta["candidatesTruncated"],
                "selector": sel[1],
            }
            if mtype == "gear" and geo.get("kind") != "cylinder":
                try:
                    doc.ClearSelection2(True)
                except Exception:  # noqa: BLE001
                    pass
                raise sw_com.SwError(
                    "BAD_REQUEST：gear 配合需要圆柱面，但 %s 命中的是 %s 面（%s）"
                    % (_comp_name(comp), geo.get("kind") or "未知", geo)
                )
            ok = _select_face(face, index > 0)
            if geo.get("kind") == "cylinder":
                refs.append("%s 圆柱面 r=%.2f" % (_comp_name(comp), geo["radiusMm"]))
            elif geo.get("kind") == "plane":
                refs.append("%s 平面 z=%.2f" % (_comp_name(comp), geo["pointMm"][2]))
            elif geo.get("kind") == "sphere":
                refs.append("%s 球面 r=%.2f" % (_comp_name(comp), geo["radiusMm"]))
            elif geo.get("kind") == "torus":
                refs.append("%s 环面 major=%.2f minor=%.2f" % (
                    _comp_name(comp), geo.get("majorMm", 0), geo.get("minorMm", 0)))
            else:
                refs.append("%s %s面" % (_comp_name(comp), geo.get("kind") or "未知"))
            if not ok:
                raise sw_com.SwError(
                    "SELECT_FAILED：选不中组件 %s 的面（%s）。常见原因：这一批面"
                    "来自更早一次枚举（已失效），或文档刚跑过干涉检查"
                    % (_comp_name(comp), geo)
                )
            continue
        ref = _plane_ref(doc, comp, sel[1])
        face_matches[side_key] = {
            "component": _comp_name(comp),
            "source": "plane",
            "plane": ref,
            "planeKey": _plane_key(sel[1]),
        }
        refs.append(ref)
        ok = False
        try:
            ok = bool(doc.Extension.SelectByID2(ref, "PLANE", 0.0, 0.0, 0.0,
                                                index > 0, 0, _empty_callout(), 0))
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "COM_ERROR：选 %s 失败（%s: %s）" % (ref, type(exc).__name__, exc)
            )
        if not ok:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中基准面 %r。组件内基准面的名字是"
                "「前视基准面/上视基准面/右视基准面」，传 front/top/right 即可；"
                "如果这个组件不是默认模板或改了名，先 action=list 看组件名。" % ref
            )
    selected = _selection_count(doc)
    mates_before = _mate_count(doc)

    if mtype == "gear":
        res = _create_gear_mate(doc, chosen, refs, selected, mates_before,
                                align, align_key, gear_flip, gear_teeth, comps)
        res["faceMatches"] = face_matches
        return res

    if mtype == "limit_angle":
        pose_before_limit = _pose_snapshot_simple(comps)
        res = _create_limit_angle_mate(doc, chosen, refs, selected, mates_before,
                                       align, align_key, flip, min_deg, max_deg,
                                       angle_deg, angle_given)
        pose_after_limit = _pose_snapshot_simple(comps)
        deltas_limit = _mate_pose_deltas(pose_before_limit, pose_after_limit)
        target_names_limit = {_comp_name(comp) for comp, _sel in chosen}
        fixed_limit = {e["name"]: e.get("fixed") for e in pose_before_limit}
        moved_limit = []
        for name, delta in deltas_limit.items():
            trans = float(delta.get("translationMm") or 0.0)
            rot = delta.get("rotationDeg")
            if trans <= 0.05 and not (isinstance(rot, (int, float)) and float(rot) > 0.05):
                continue
            moved_limit.append({
                "component": name,
                "role": ("fixed" if fixed_limit.get(name) is True
                         else ("target" if name in target_names_limit else "nonTargetFree")),
                "translationMm": delta.get("translationMm"),
                "rotationDeg": rot,
                "deltaMm": delta.get("deltaMm"),
                "fromMm": delta.get("fromMm"),
                "toMm": delta.get("toMm"),
                "expected": name in target_names_limit,
            })
        moved_limit.sort(key=lambda row: (-float(row.get("translationMm") or 0.0),
                                          -float(row.get("rotationDeg") or 0.0)))
        free_limit = [r["component"] for r in moved_limit if r["role"] == "nonTargetFree"]
        res["faceMatches"] = face_matches
        res["poseDelta"] = deltas_limit
        res["poseDeltas"] = deltas_limit
        res["movedComponents"] = moved_limit
        res["solverGuard"] = {
            "classification": "solver_rearranged_free_components" if free_limit else "ok",
            "blocking": False,
            "solverRearrangedFreeComponents": free_limit,
            "note": ("求解器重排了未约束自由件 %s；限位角度配合本身已建成，请按 movedComponents 回读并补约束" % free_limit)
                    if free_limit else "无未约束自由件被重排",
        }
        return res

    strike = (MATE_TYPES[mtype], align, False,
              distance_mm / MM, distance_mm / MM, distance_mm / MM,
              0.0, 0.0,
              math.radians(angle_deg), math.radians(angle_deg), math.radians(angle_deg),
              False, False, 0)
    # 普通 AddMate5 事务：先快照全部顶层组件位姿与配合数，建完做后置校验；
    # 明显不对（配合数没 +1、固定件/非目标件被挪、两平面距离/平行度不符、
    # 或本来已满足却把目标件弹到另一解）就删掉本次新配合并恢复快照，绝不 ok:true。
    pose_before = _pose_snapshot_simple(comps)
    attempts = []
    mate_obj = None
    # 14 个位置入参：type, align, flip, 三个 distance,
    # 两个 0, 三个 angle, 两个 False, 一个 0；第 15 个是 out errorStatus，必须 byref。
    payload = strike + (sw_com._byref_int(0),)
    try:
        raw = sw_com._value(doc, "AddMate5", *payload)
    except Exception as exc:  # noqa: BLE001
        _restore_pose_state(doc, {
            "components": [{"comp": e["comp"], "name": e["name"], "values": e["values"]}
                           for e in pose_before],
            "params": [],
        })
        raise sw_com.SwError(
            "COM_ERROR：AddMate5 失败（%s: %s）。组件可能已被固定在同一位置，"
            "或这两个基准面的法向已经共面" % (type(exc).__name__, exc)
        )
    if isinstance(raw, (tuple, list)):
        mate_obj = raw[0] if raw else None
    else:
        mate_obj = raw
    if mate_obj is not None:
        attempts.append("doc-15: ok")

    mates_after = _mate_count(doc)
    _drop_face_cache()  # 配合已求解、组件位姿变了，这一批 face 指针作废
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    if mate_obj is None or mate_obj is False:
        pose_restore = _restore_pose_state(doc, {
            "components": [{"comp": e["comp"], "name": e["name"], "values": e["values"]}
                           for e in pose_before],
            "params": [],
        })
        err = sw_com.SwError(
            "MATE_FAILED：%s 配合没建成（选中 %s 个对象，配合数 %s→%s）。"
            "常见原因：两个基准面互相平行但翻转要求不同（试 flip=true）、"
            "组件已被固定、或选中的不是基准面%s"
            % (mtype, selected, mates_before, mates_after,
               "" if pose_restore.get("ok") else "；位姿回滚未完全成功")
        )
        err.data = {
            "code": "MATE_FAILED",
            "mateType": mtype,
            "matesBefore": mates_before,
            "matesAfter": mates_after,
            "poseRestore": pose_restore,
            "faceMatches": face_matches,
        }
        raise err
    error = -1  # out errorStatus 在 pywin32 late binding 下不回填，只以 mate 对象是否存在判定
    mate_name = ""
    try:
        mate_name = str(sw_com._value(mate_obj, "Name"))
    except Exception:  # noqa: BLE001
        mate_name = ""
    # 2027-01-01 补：AddMate5 的 out errorStatus 读不到，但 IFeature.GetErrorCode2 能读到
    # 重建错误码（0=干净、非 0 且 warning=False 是错误级）。只作事实上报 + 警告，
    # 回滚仍以后置校验为准，避免把“用户就是要的过定义配合”直接判失败。
    feature_error = _mate_feature_error(mate_obj)
    pose_after = _pose_snapshot_simple(comps)
    postcheck = _mate_postcheck(
        mtype, chosen, side_plane_keys, pose_before, pose_after,
        mate_obj, mates_before, mates_after, distance_mm,
    )
    if feature_error.get("readable") and feature_error.get("code") not in (0, None):
        feature_error["note"] = "配合已建成但特征带错误码；装配可能过定义，请检查 solverGuard/movedComponents"
        postcheck.setdefault("warnings", []).append(
            "featureError=%s（%s）" % (feature_error.get("code"), feature_error.get("detail"))
        )
    if not postcheck["ok"]:
        delete_ok, delete_detail = _delete_feature_quiet(doc, mate_obj)
        if not delete_ok and mate_name:
            feat = _mate_feature_any_by_name(doc, mate_name)
            if feat is not None:
                delete_ok, delete_detail = _delete_feature_quiet(doc, feat)
        pose_restore = _restore_pose_state(doc, {
            "components": [{"comp": e["comp"], "name": e["name"], "values": e["values"]}
                           for e in pose_before],
            "params": [],
        })
        issues_text = "；".join(
            "%s: %s" % (item.get("code"), item.get("message"))
            for item in (postcheck.get("blockingIssues") or postcheck["issues"])
        )
        err = sw_com.SwError(
            "MATE_POSTCHECK_FAILED：%s 配合后置校验未通过（%s）。%s"
            % (mtype, issues_text,
               "已删除本次新配合并恢复位姿快照"
               if delete_ok and pose_restore.get("ok")
               else "回滚未完全成功，请立即检查装配体状态")
        )
        err.data = {
            "code": "MATE_POSTCHECK_FAILED",
            "mateType": mtype,
            "mate": mate_name or "(未命名)",
            "matesBefore": mates_before,
            "matesAfter": mates_after,
            "classification": postcheck.get("classification"),
            "movedComponents": postcheck.get("movedComponents"),
            "poseDelta": postcheck.get("poseDeltas"),
            "postCheck": postcheck,
            "faceMatches": face_matches,
            "rollback": {
                "mateDeleted": delete_ok,
                "deleteDetail": delete_detail,
                "poseRestore": pose_restore,
            },
            "suggestions": [
                "检查 a/b 顺序与平面朝向，必要时重试 align=aligned/anti 或 flip=true",
                "若配合前几何已满足目标，先确认组件约束顺序，避免求解器弹到另一侧解",
            ],
        }
        raise err
    after = {}
    for side, (comp, _sel) in zip(("a", "b"), chosen):
        after[side] = _comp_position(comp)
    poses_before_mm = {
        e["name"]: [round(e["values"][9 + i] * MM, 2) for i in range(3)]
        for e in pose_before
    }
    poses_after_mm = {
        e["name"]: [round(e["values"][9 + i] * MM, 2) for i in range(3)]
        for e in pose_after
    }
    return {
        "action": "mate",
        "assembly": sw_com.doc_title(doc),
        "type": mtype,
        "align": align_key,
        "flip": flip,
        "distance_mm": distance_mm,
        "angle_deg": angle_deg,
        "selection": refs,
        "selectedCount": selected,
        "mate": mate_name or "(未命名)",
        "error": error,
        "errorName": "mate 对象已返回（out errorStatus 在 late binding 下不可读，不代表失败）",
        "featureError": feature_error,
        "matesBefore": mates_before,
        "matesAfter": mates_after,
        "componentsAfterMm": after,
        "faceMatches": face_matches,
        "posesBeforeMm": poses_before_mm,
        "posesAfterMm": poses_after_mm,
        "postCheck": postcheck,
        "movedComponents": postcheck.get("movedComponents"),
        "poseDelta": postcheck.get("poseDeltas"),
        "solveGuard": {
            "classification": postcheck.get("classification"),
            "blocking": bool(postcheck.get("blocking")),
            "issues": postcheck.get("issues"),
            "blockingIssues": postcheck.get("blockingIssues"),
            "warnings": postcheck.get("warnings"),
            "solverRearrangedFreeComponents": postcheck.get("solverRearrangedFreeComponents"),
            "note": (
                "配合已建成；求解器重排了未约束自由件 %s，请按 movedComponents/poseDelta 回读位姿并补角度限位/轴向约束后再继续"
                % postcheck.get("solverRearrangedFreeComponents")
                if postcheck.get("solverRearrangedFreeComponents")
                else ("配合已建成，未发现自由件被重排"
                      if postcheck.get("ok") else "配合后置校验存在硬错误，已回滚本次配合")
            ),
        },
        "attempts": attempts,
        "snapshot": _snap(doc),
    }


def _create_limit_angle_mate(doc, chosen, refs, selected, mates_before,
                             align, align_key, flip, min_deg, max_deg,
                             angle_deg, angle_given):
    """限位角度配合（MateLimitPlanarAngleDim）—— CreateMateData(6) 路线。

    2026-12-17 #9 合页实测：
      · AddMate5 建不出限位；IAngleMateFeatureData 带 MinimumAngle/MaximumAngle。
      · 流程：doc.CreateMateData(6) → 填 EntitiesToMate → MinimumAngle /
        MaximumAngle / Angle / FlipDimension / MateAlignment → doc.CreateMate(md)
        → 驱动尺寸 D1@<配合名> 设初值并重建。
      · EntitiesToMate 必须是 VARIANT(VT_ARRAY|VT_DISPATCH, [pyIDispatch,…])：
        传 Python list/tuple 会被静默吞成 None（CreateMate 建出空配合或失败）。
      · CreateMate 不吃 md.Angle：建完 SW 自己把 D1 解成 0 并按当前姿态落位；
        要给初始角必须事后写 D1@<mateName>（弧度）再重建。
      · 限位由 SW 自己钳制：D1 写越界值会被夹回 [MinimumAngle, MaximumAngle]。
      · 方向：MateAlignment（aligned=0 / anti=1 / closest=2）与 a/b 顺序一起
        决定驱动角朝哪边张开；FlipDimension 即面板「翻转尺寸」。实测合页：
        a=页板B 右视面、b=页板A 右视面、flip=true（等价 align=anti）、
        min 0 / max 180 时，D1=0 → 180° 全开，D1=180 → 0° 闭合。
    """
    sm = sw_com._value(doc, "SelectionManager")
    objs = []
    for i in (1, 2):
        try:
            o = sw_com._value(sm, "GetSelectedObject6", i, -1)
        except Exception:  # noqa: BLE001
            o = None
        if o is None:
            raise sw_com.SwError("SELECT_FAILED：取不到第 %d 个选中对象（两对象都要先选中）" % i)
        objs.append(o)
    try:
        md = sw_com._value(doc, "CreateMateData", MATE_TYPES["angle"])
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：CreateMateData 失败（%s: %s）" % (type(exc).__name__, exc))
    if md is None:
        raise sw_com.SwError("COM_NULL：CreateMateData 返回空（当前文档可能不是装配体）")
    clamped_angle = min(max(angle_deg, min_deg), max_deg) if angle_given else 0.0
    try:
        md.EntitiesToMate = sw_com.com_array([objs[0]._oleobj_, objs[1]._oleobj_], "dispatch")
        md.MinimumAngle = math.radians(min_deg)
        md.MaximumAngle = math.radians(max_deg)
        md.Angle = math.radians(clamped_angle)
        md.FlipDimension = bool(flip)
        md.MateAlignment = int(align)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：设置限位角度配合参数失败（%s: %s）" % (type(exc).__name__, exc))
    try:
        mate_obj = sw_com._value(doc, "CreateMate", md)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：CreateMate 失败（%s: %s）" % (type(exc).__name__, exc))
    if mate_obj is None or mate_obj is False:
        raise sw_com.SwError(
            "MATE_FAILED：limit_angle 配合没建成（选中 %d 个对象）。"
            "常见原因：组件已固定/过约束、或两对象不是平面/基准面" % selected
        )
    mate_name = ""
    try:
        mate_name = str(sw_com._value(mate_obj, "Name") or "")
    except Exception:  # noqa: BLE001
        mate_name = ""
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    _drop_face_cache()
    sw_com.rebuild(doc)

    driving = {
        "param": ("D1@" + mate_name) if mate_name else "",
        "requestedDeg": angle_deg if angle_given else None,
        "targetDeg": clamped_angle if angle_given else None,
        "angleDeg": None,
        "clamped": False,
        "status": "default" if not angle_given else "pending",
    }
    if angle_given and mate_name:
        try:
            p = sw_com._value(doc, "Parameter", "D1@" + mate_name)
        except Exception:  # noqa: BLE001
            p = None
        if p is None:
            raise sw_com.SwError(
                "COM_NULL：建出了 %s 但取不到驱动尺寸 D1@%s" % (mate_name, mate_name)
            )
        try:
            p.SystemValue = math.radians(clamped_angle)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("COM_ERROR：写驱动尺寸 D1@%s 失败（%s）" % (mate_name, exc))
        sw_com.rebuild(doc)
        try:
            read_deg = round(math.degrees(float(sw_com._value(p, "SystemValue"))), 3)
        except Exception:  # noqa: BLE001
            read_deg = None
        driving["angleDeg"] = read_deg
        driving["clamped"] = abs(clamped_angle - angle_deg) > 1e-9
        driving["status"] = "clamped" if driving["clamped"] else "applied"
        driving["readbackOk"] = (
            read_deg is not None and abs(read_deg - clamped_angle) <= 0.25
        )
        if not driving["readbackOk"]:
            driving["status"] = "rejected"
            driving["note"] = (
                "请求 %.3f°，目标 %.3f°，SW 回读 %s°；驱动值可能未被限位配合接受"
                % (angle_deg, clamped_angle, read_deg)
            )

    definition = {}
    try:
        d = sw_com._value(mate_obj, "GetDefinition")
        if d is not None:
            definition = {
                "minimumAngleDeg": round(math.degrees(float(sw_com._value(d, "MinimumAngle"))), 3),
                "maximumAngleDeg": round(math.degrees(float(sw_com._value(d, "MaximumAngle"))), 3),
                "angleDeg": round(math.degrees(float(sw_com._value(d, "Angle"))), 3),
                "flipDimension": bool(sw_com._value(d, "FlipDimension")),
                "mateAlignment": sw_com._value(d, "MateAlignment"),
            }
    except Exception:  # noqa: BLE001
        pass

    after = {}
    for side, (comp, _sel) in zip(("a", "b"), chosen):
        after[side] = _comp_position(comp)
    reported_angle = driving["angleDeg"] if driving["angleDeg"] is not None else (
        clamped_angle if angle_given else 0.0)
    return {
        "action": "mate",
        "assembly": sw_com.doc_title(doc),
        "type": "limit_angle",
        "align": align_key,
        "flip": flip,
        "distance_mm": 0.0,
        "min_angle_deg": min_deg,
        "max_angle_deg": max_deg,
        "angle_deg": reported_angle,
        "driving": driving,
        "definition": definition,
        "selection": refs,
        "selectedCount": selected,
        "mate": mate_name or "(未命名)",
        "error": -1,
        "errorName": "限位角度配合由 CreateMate 返回对象判定成功；SW 自动把驱动值夹在限位区间内",
        "matesBefore": mates_before,
        "matesAfter": _mate_count(doc),
        "componentsAfterMm": after,
        "attempts": ["CreateMateData(6)+CreateMate"],
        "snapshot": _snap(doc),
    }


def _create_gear_mate(doc, chosen, refs, selected, mates_before,
                      align, align_key, gear_flip, gear_teeth, comps):
    """齿轮运动配合（MateGearDim）：AddMate5 kind=10 + 回读 IGearMateFeatureData。

    SW2024 SP0.1 实测（2026-12-23）：
      · AddMate5 第 7/8 参传 driver_teeth / driven_teeth；建完要 EditRebuild/rebuild。
      · 回读 GetDefinition() as IGearMateFeatureData：GearRatioNumerator /
        GearRatioDenominator 与入参方向相反（传 20/40 回读 40/20），Reverse 即
        AddMate5 的 Flip。NativeAudit 同样允许分子分母互换，这里按比例核对。
      · 失败清理：只删除本次 AddMate5 返回/确认新增的特征对象，配合失败后恢复
        位姿快照；禁止按名字重新查询或删除历史配合（树遍历可能看不到隐藏的
        MateGearDim，按名筛选会误删前一个齿轮配合）。
      · 瞬时 MATE_FAILED（AddMate5 返回空、未生成 MateGearDim、回读暂时失败）
        自动重试，每次失败都先清理本次新特征并回滚位姿，最多 3 次尝试；
        成功和失败回包都带 matesBefore / matesAfter 与 attempts。
    """
    teeth_a, teeth_b = gear_teeth
    max_attempts = 3
    # tree_items 对隐藏的齿轮配合不完整，只用它做名字基线会漏掉历史 MateGearDim；
    # 先并上组件 GetMates 的完整配合名，避免把历史齿轮配合误判为本次新建。
    before_names = set(n for n, _tp, _f in sw_com.tree_items(doc))
    try:
        before_rows, _before_errs = _list_mates(doc, comps)
        for row in before_rows:
            nm = row.get("name") if isinstance(row, dict) else None
            if nm:
                before_names.add(str(nm))
    except Exception:  # noqa: BLE001
        pass
    strike = (
        GEAR_MATE_KIND, int(align), bool(gear_flip),
        0.0, 0.0, 0.0,
        float(teeth_a), float(teeth_b),
        0.0, 0.0, 0.0,
        False, False, 0,
    )
    payload = strike + (sw_com._byref_int(0),)
    pose_before = _pose_snapshot_simple(comps)
    pose_snapshot_state = {
        "components": [
            {"comp": ent["comp"], "name": ent["name"], "values": ent["values"]}
            for ent in pose_before
        ],
        "params": [],
    }

    def _feat_meta(feat):
        if feat is None or feat is False:
            return "", "", False
        try:
            nm = str(sw_com._value(feat, "Name") or "")
        except Exception:  # noqa: BLE001
            nm = ""
        try:
            tp = str(sw_com._value(feat, "GetTypeName2") or "")
        except Exception:  # noqa: BLE001
            tp = ""
        return nm, tp, True

    attempts = []
    attempt_details = []
    final_reason = None
    final_rollback = None
    attempts_run = 0
    call_error = None

    for attempt in range(1, max_attempts + 1):
        attempts_run = attempt
        call_error = None
        if attempt > 1:
            # 上轮失败清理过选择集和面缓存，重试前按同两个圆柱面重新选中。
            try:
                try:
                    doc.ClearSelection2(True)
                except Exception:  # noqa: BLE001
                    pass
                _drop_face_cache()
                for index, (comp, sel) in enumerate(chosen):
                    face, geo, _face_meta = _match_faces(comp, sel[1], with_meta=True)
                    if geo.get("kind") != "cylinder":
                        raise sw_com.SwError(
                            "BAD_REQUEST：gear 配合需要圆柱面，但 %s 命中的是 %s 面"
                            % (_comp_name(comp), geo.get("kind") or "未知")
                        )
                    if not _select_face(face, index > 0):
                        raise sw_com.SwError(
                            "SELECT_FAILED：重试前选不中组件 %s 的圆柱面（%s）"
                            % (_comp_name(comp), refs[index] if index < len(refs) else "")
                        )
            except Exception as exc:  # noqa: BLE001
                final_reason = "重试前重选圆柱面失败：%s: %s" % (type(exc).__name__, exc)
                final_rollback = {
                    "mateDeleted": None,
                    "deleteDetail": "未执行（本轮未调用 AddMate5）",
                    "poseRestore": {"ok": True, "note": "本轮未改动，沿用上一轮回滚结果"},
                    "countRestored": True,
                }
                attempts.append("attempt %d/%d: reselect failed: %s" % (attempt, max_attempts, final_reason))
                attempt_details.append({
                    "attempt": attempt,
                    "maxAttempts": max_attempts,
                    "ok": False,
                    "stage": "reselect",
                    "reason": final_reason,
                })
                break

        raw = None
        try:
            raw = sw_com._value(doc, "AddMate5", *payload)
        except Exception as exc:  # noqa: BLE001
            call_error = "%s: %s" % (type(exc).__name__, exc)
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
        _drop_face_cache()
        try:
            sw_com.rebuild(doc)
        except Exception:  # noqa: BLE001
            pass

        returned_feature = raw[0] if isinstance(raw, (tuple, list)) and raw else raw
        if returned_feature is False:
            returned_feature = None
        candidates = []
        if returned_feature is not None:
            candidates.append(("AddMate5", returned_feature))
        try:
            last = sw_com._value(sw_com._value(doc, "Extension"), "GetLastFeatureAdded")
        except Exception:  # noqa: BLE001
            last = None
        if last is not None and last is not returned_feature:
            candidates.append(("GetLastFeatureAdded", last))

        feature = None
        feature_name = ""
        feature_type = ""
        bad_feature = None
        bad_name = ""
        bad_type = ""
        for source, cand in candidates:
            cn, ct, ok_obj = _feat_meta(cand)
            if not ok_obj:
                continue
            # AddMate5 返回对象必须是新名字（或无名）才算本次新建；GetLastFeatureAdded
            # 必须带新名字。命中历史名字一律不接管、更不删除。
            is_new = (not cn or cn not in before_names) if source == "AddMate5" else bool(cn and cn not in before_names)
            if not is_new:
                continue
            if ct == "MateGearDim" and feature is None:
                feature, feature_name, feature_type = cand, cn, ct
            elif ct != "MateGearDim" and bad_feature is None:
                bad_feature, bad_name, bad_type = cand, cn, ct

        if feature is None:
            reason_parts = []
            if call_error:
                reason_parts.append("AddMate5 异常 %s" % call_error)
            elif raw is None:
                reason_parts.append("AddMate5 返回空")
            else:
                reason_parts.append("AddMate5 未返回/最后特征也不是新的 MateGearDim 特征")
            if bad_feature is not None:
                reason_parts.append("新特征 %r 类型为 %r" % (bad_name or "", bad_type or ""))
            reason = "；".join(reason_parts)
            cleanup_notes = []
            cleanup_ok = True
            if bad_feature is not None and (not bad_name or bad_name not in before_names):
                del_ok, del_detail = _delete_feature_quiet(doc, bad_feature)
                cleanup_notes.append({
                    "feature": bad_name or "(未命名)",
                    "type": bad_type or "",
                    "deleted": bool(del_ok),
                    "detail": str(del_detail),
                })
                if not del_ok:
                    cleanup_ok = False
            mates_after_attempt = _mate_count(doc)
            # 只按对象清理；若配合数变了却拿不到新对象，不能按名字回查（会误删历史
            # 隐藏 MateGearDim），直接停止重试并让调用方检查装配体。
            unidentifiable_new_mate = (
                mates_before is not None and mates_after_attempt is not None
                and mates_after_attempt != mates_before
            )
            if unidentifiable_new_mate:
                cleanup_ok = False
                reason += "；配合数 %s→%s 但未识别到本次新特征对象，未按名清理，停止重试" % (
                    mates_before, mates_after_attempt)
            pose_restore = _restore_pose_state(doc, pose_snapshot_state)
            try:
                doc.ClearSelection2(True)
            except Exception:  # noqa: BLE001
                pass
            _drop_face_cache()
            mate_count_after_rollback = _mate_count(doc)
            count_restored = (
                mate_count_after_rollback is None or mates_before is None
                or mate_count_after_rollback == mates_before
            )
            final_reason = reason
            final_rollback = {
                "mateDeleted": bool(cleanup_notes) and all(x["deleted"] for x in cleanup_notes) if cleanup_notes else None,
                "deleteDetail": cleanup_notes or "无新特征可删",
                "cleanupOk": bool(cleanup_ok),
                "poseRestore": pose_restore,
                "matesAfterAttempt": mates_after_attempt,
                "matesAfterRollback": mate_count_after_rollback,
                "countRestored": bool(count_restored),
            }
            retryable = bool(cleanup_ok and pose_restore.get("ok") and count_restored)
            attempts.append("attempt %d/%d: %s%s" % (
                attempt, max_attempts, reason,
                "" if retryable else "（清理/回滚未完全成功，停止重试）"))
            attempt_details.append({
                "attempt": attempt,
                "maxAttempts": max_attempts,
                "ok": False,
                "stage": "create",
                "reason": reason,
                "callError": call_error,
                "cleanup": cleanup_notes,
                "rollback": final_rollback,
            })
            if attempt >= max_attempts or not retryable:
                break
            time.sleep(0.15)
            continue

        # 新特征对象已确认；后续所有清理只作用于这个对象，绝不按名字回查删除。
        info = _gear_mate_info(feature)
        problems = []
        if not info.get("readBack"):
            problems.append("齿数比/Reverse 回读失败（%s）" % (info.get("error") or "未知"))
        if info.get("readBack") and not _gear_tooth_ratio_matches(
                teeth_a, teeth_b, info.get("numerator"), info.get("denominator")):
            problems.append(
                "回读齿数比不一致（请求 driver/driven=%.6g/%.6g，回读 num/den=%s/%s）"
                % (teeth_a, teeth_b, info.get("numerator"), info.get("denominator"))
            )
        # 2026-12-29 行星齿轮箱实机：SW2024 对齿轮配合的两圆柱面定向很敏感。同为 -z 的齿顶/齿根圆柱面
        # 或同为孔面，AddMate5 的 Flip / 回读 Reverse 才与入参一致；一个 +z 一个 -z 时 SW 会自动反转
        # （请求 false 回读 true、请求 true 回读 false）。Reverse 是 SW 求解后的真实方向，不能因它与
        # 请求值不同就删掉有效配合；以回读为准，并把请求值/不一致原因回传，由调用方核对转向。
        reverse_notes = []
        if bool(info.get("reverse")) != bool(gear_flip):
            reverse_notes.append(
                "Reverse 与请求不同（请求 %s，回读 %s；通常因两圆柱面轴向相反被 SW 自动翻转，以回读为准）"
                % (gear_flip, info.get("reverse")))
        if len(info.get("entities") or []) < 2 or any(not x for x in info.get("entities")[:2]):
            problems.append("两个引用组件回读不完整（entities=%r）" % (info.get("entities"),))

        if problems:
            reason = "回读校验失败：%s" % "；".join(problems)
            del_ok, del_detail = _delete_feature_quiet(doc, feature)
            cleanup_notes = [{
                "feature": feature_name or "(未命名)",
                "type": feature_type or "MateGearDim",
                "deleted": bool(del_ok),
                "detail": str(del_detail),
            }]
            mates_after_attempt = _mate_count(doc)
            pose_restore = _restore_pose_state(doc, pose_snapshot_state)
            try:
                doc.ClearSelection2(True)
            except Exception:  # noqa: BLE001
                pass
            _drop_face_cache()
            mate_count_after_rollback = _mate_count(doc)
            count_restored = (
                mate_count_after_rollback is None or mates_before is None
                or mate_count_after_rollback == mates_before
            )
            cleanup_ok = bool(del_ok)
            final_reason = reason
            final_rollback = {
                "mateDeleted": bool(del_ok),
                "deleteDetail": del_detail,
                "feature": feature_name or "(未命名)",
                "cleanup": cleanup_notes,
                "cleanupOk": bool(cleanup_ok),
                "poseRestore": pose_restore,
                "matesAfterAttempt": mates_after_attempt,
                "matesAfterRollback": mate_count_after_rollback,
                "countRestored": bool(count_restored),
            }
            retryable = bool(cleanup_ok and pose_restore.get("ok") and count_restored)
            attempts.append("attempt %d/%d: %s%s" % (
                attempt, max_attempts, reason,
                "" if retryable else "（清理/回滚未完全成功，停止重试）"))
            attempt_details.append({
                "attempt": attempt,
                "maxAttempts": max_attempts,
                "ok": False,
                "stage": "validate",
                "reason": reason,
                "feature": feature_name or "(未命名)",
                "cleanup": cleanup_notes,
                "rollback": final_rollback,
                "definition": info,
            })
            if attempt >= max_attempts or not retryable:
                break
            time.sleep(0.15)
            continue

        # 成功：回读通过，记录本次实际配合数与尝试轨迹后返回。
        after = {}
        for side, (comp, _sel) in zip(("a", "b"), chosen):
            after[side] = _comp_position(comp)
        mates_after = _mate_count(doc)
        definition = {
            "gearRatioNumerator": info["numerator"],
            "gearRatioDenominator": info["denominator"],
            "serializedRatio": info["ratio"],
            "reverse": info["reverse"],
            "entities": info["entities"],
            "readBack": True,
        }
        expected = None
        try:
            expected = _gear_expected_ratio(
                info["numerator"], info["denominator"], info["reverse"], 0, 1)
        except Exception:  # noqa: BLE001
            expected = None
        attempts.append("attempt %d/%d: AddMate5(kind=10, num=%.6g, den=%.6g) -> ok" % (
            attempt, max_attempts, teeth_a, teeth_b))
        attempt_details.append({
            "attempt": attempt,
            "maxAttempts": max_attempts,
            "ok": True,
            "stage": "done",
            "feature": feature_name or "(未命名)",
            "matesBefore": mates_before,
            "matesAfter": mates_after,
        })
        return {
            "action": "mate",
            "assembly": sw_com.doc_title(doc),
            "type": "gear",
            "align": align_key,
            "flip": bool(gear_flip),
            "reverse": bool(info["reverse"]),
            "reverseRequested": bool(gear_flip),
            "reverseNotes": reverse_notes,
            "distance_mm": 0.0,
            "angle_deg": 0.0,
            "driver_teeth": teeth_a,
            "driven_teeth": teeth_b,
            "requestedTeethRatio": round(teeth_a / teeth_b, 6),
            "toothRatioMatches": True,
            "definition": definition,
            "expectedDrivenOverDriver": round(expected, 6) if expected is not None else None,
            "selection": refs,
            "selectedCount": selected,
            "mate": feature_name or "(未命名)",
            "error": -1,
            "errorName": "MateGearDim 已回读；out errorStatus 在 late binding 下不可读，不代表失败",
            "matesBefore": mates_before,
            "matesAfter": mates_after,
            "componentsAfterMm": after,
            "attempts": attempts,
            "attemptDetails": attempt_details,
            "retryCount": max(0, len(attempts) - 1),
            "snapshot": _snap(doc),
        }

    err_mates_after = _mate_count(doc)
    last_rollback = final_rollback or {}
    rollback_ok = bool(
        last_rollback.get("cleanupOk", True)
        and last_rollback.get("countRestored", False)
        and isinstance(last_rollback.get("poseRestore"), dict)
        and last_rollback.get("poseRestore", {}).get("ok")
    )
    err = sw_com.SwError(
        "MATE_FAILED：gear 配合没建成（尝试 %d/%d 次；选中 %d 个对象；配合数 %s→%s；"
        "最近失败：%s；%s）"
        % (attempts_run or len(attempts), max_attempts, selected,
           mates_before, err_mates_after, final_reason or "未知",
           "本次新特征已清理并回滚位姿快照" if rollback_ok
           else "清理/回滚未完全成功，请立即检查装配体并不要保存")
    )
    err.data = {
        "code": "MATE_FAILED",
        "mateType": "gear",
        "matesBefore": mates_before,
        "matesAfter": err_mates_after,
        "selectedCount": selected,
        "selection": refs,
        "attempts": attempts,
        "attemptDetails": attempt_details,
        "lastFailure": final_reason,
        "rollback": final_rollback,
        "rollbackOk": rollback_ok,
    }
    raise err


def _mate_count(doc):
    """配合数。优先 doc.GetMates；本机 late binding 不可见时，退回到逐组件
    GetMates 的去重列表（_list_mates）。仍读不到返回 None，不返回 -1 假装是数字。"""
    try:
        return len(list(sw_com._value(doc, "GetMates") or []))
    except Exception:  # noqa: BLE001
        pass
    try:
        comps = _components(doc, top_only=True)
        rows, _errors = _list_mates(doc, comps)
        return len(rows)
    except Exception:  # noqa: BLE001
        return None


def _ensure_loaded(sw, path):
    """确保 path 已在 SW 会话里加载。返回 (doc 或 None, 是否由本次打开)。"""
    low = path.lower()
    for d in sw_com.open_documents(sw):
        try:
            if str(sw_com.doc_path(d) or "").lower() == low:
                return d, False
        except Exception:  # noqa: BLE001
            continue
    if low.endswith(".sldprt"):
        doc_type = sw_com.SW_DOC_PART
    elif low.endswith(".sldasm"):
        doc_type = sw_com.SW_DOC_ASSEMBLY
    else:
        return None, False
    # 1 = swOpenDocOptions_Silent：不弹窗、不改当前活动文档的视觉焦点。
    # 2026-12-13：必须走 sw_com.open_document_by_path —— 本机 gen_py 早期绑定下
    # OpenDoc6 的 Errors/Warnings 传 _byref_int 的 VARIANT 直接
    # `TypeError: int() argument ... not 'VARIANT'`，等于 G17 装配插不进件。
    try:
        doc, _errs, _warns = sw_com.open_document_by_path(sw, path, doc_type, 1)
    except Exception as exc:  # noqa: BLE001
        log("OpenDoc6 载入 %s 失败：%s: %s" % (path, type(exc).__name__, exc))
        return None, False
    return doc, bool(doc is not None)


def _insert(doc, path, x, y, z, config):
    """插入已有零件/子装配。AddComponent5 是 2013 以后的正式接口。"""
    try:
        comp = doc.AddComponent5(path, 0, config, False, "", x, y, z)
        if comp is not None:
            return comp
    except Exception as exc:  # noqa: BLE001
        log("AddComponent5 失败（%s: %s），退 InsertComponents2" % (type(exc).__name__, exc))
    try:
        ok = doc.InsertComponents2(path, x, y, z)
        if ok:
            comps = _components(doc, top_only=True)
            for comp in comps:
                try:
                    if str(comp.GetPathName() or "").lower() == path.lower():
                        return comp
                except Exception:  # noqa: BLE001
                    continue
    except Exception as exc:  # noqa: BLE001
        log("InsertComponents2 也失败：%s: %s" % (type(exc).__name__, exc))
    return None


# ------------------------------------------------------------ interference

def _interferences(mgr):
    """取干涉结果。

    late-bound 下 `mgr.GetInterferences` 会被解析成属性并返回 None，
    所以三种方式都试：调用式、属性式、按 dispid 直接 Invoke。
    """
    ole = getattr(mgr, "_oleobj_", None)
    calls = [lambda: mgr.GetInterferences(), lambda: mgr.GetInterferences]
    if ole is not None:
        calls.append(lambda: sw_com.com_invoke(ole, 1))
    for call in calls:
        try:
            value = call()
        except Exception:  # noqa: BLE001
            continue
        if value is None:
            continue
        try:
            return list(value)
        except TypeError:
            return [value]
    return None


def _interference_count(mgr):
    """干涉个数（dispid 2）。取不到返回 None。"""
    ole = getattr(mgr, "_oleobj_", None)
    if ole is None:
        return None
    try:
        return int(sw_com.com_invoke(ole, 2, propget=True))
    except Exception:  # noqa: BLE001
        return None


def interference(args):
    """干涉检查：返回重叠组件对与重叠体积（mm³）。"""
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档")
    return _interference_on_doc(doc, args)


def _limit_angle_dimensions(doc, limit=40):
    """探测限位角度配合的 D1 驱动尺寸（用于干涉/只读重建前后保位姿）。"""
    found, seen = [], set()
    for i in range(1, limit + 1):
        for fmt in ("LimitAngle%d", "限制角度配合%d", "限位角度配合%d"):
            name = fmt % i
            if name in seen:
                continue
            try:
                p = doc.Parameter("D1@" + name)
            except Exception:  # noqa: BLE001
                p = None
            if p is not None:
                seen.add(name)
                found.append((name, p))
                break
    return found


def _snapshot_pose_state(doc):
    """干涉检查前记录顶层组件位姿 + 限位角度驱动值。

    干涉检测在部分欠/半约束机构上会触发 SW 重新求解：组件位姿跳到限位区间
    内另一个合法姿态，同时限位角度 D1 也跟着变。只读检查不该把装配体弄跑，
    所以检查完按这份快照恢复（含 D1，否则只复位组件、下次重建又漂回去）。
    """
    comps = []
    for comp in _components(doc, top_only=True):
        try:
            comps.append({"comp": comp, "name": _comp_name(comp), "values": _raw_transform(comp)})
        except Exception:  # noqa: BLE001
            continue
    params = []
    for name, param in _limit_angle_dimensions(doc):
        try:
            params.append({
                "name": name,
                "param": param,
                "rad": float(sw_com._value(param, "SystemValue")),
            })
        except Exception:  # noqa: BLE001
            continue
    return {"components": comps, "params": params}


def _restore_pose_state(doc, state):
    """把组件位姿和限位角度驱动值恢复到快照；返回是否成功及恢复明细。"""
    comps = state.get("components") or []
    params = state.get("params") or []
    restored_comps, restored_params, failed = [], [], []
    for _pass in range(2):
        for ent in params:
            try:
                now = float(sw_com._value(ent["param"], "SystemValue"))
                if abs(now - ent["rad"]) > 1e-9:
                    ent["param"].SystemValue = ent["rad"]
                    if ent["name"] not in restored_params:
                        restored_params.append(ent["name"])
            except Exception as exc:  # noqa: BLE001
                failed.append({"kind": "param", "name": ent["name"], "error": str(exc)})
        for ent in comps:
            try:
                now = _raw_transform(ent["comp"])
                if _max_diff(now, ent["values"]) > 1e-6:
                    _ok, _method, _detail = _apply_transform(doc, ent["comp"], ent["values"])
                    after = _raw_transform(ent["comp"])
                    if _max_diff(after, ent["values"]) <= 1e-5 and ent["name"] not in restored_comps:
                        restored_comps.append(ent["name"])
            except Exception as exc:  # noqa: BLE001
                failed.append({"kind": "component", "name": ent["name"], "error": str(exc)})
        bad = []
        for ent in comps:
            try:
                if _max_diff(_raw_transform(ent["comp"]), ent["values"]) > 1e-5:
                    bad.append({"kind": "component", "name": ent["name"],
                                "error": "恢复后位姿仍与检查前不一致"})
            except Exception as exc:  # noqa: BLE001
                bad.append({"kind": "component", "name": ent["name"], "error": str(exc)})
        for ent in params:
            try:
                if abs(float(sw_com._value(ent["param"], "SystemValue")) - ent["rad"]) > 1e-9:
                    bad.append({"kind": "param", "name": ent["name"],
                                "error": "恢复后角度仍与检查前不一致"})
            except Exception as exc:  # noqa: BLE001
                bad.append({"kind": "param", "name": ent["name"], "error": str(exc)})
        if not bad:
            return {
                "ok": True,
                "componentsChecked": len(comps),
                "componentsRestored": restored_comps,
                "limitAnglesChecked": len(params),
                "limitAnglesRestored": restored_params,
                "failed": [],
            }
        failed.extend(bad)
    return {
        "ok": False,
        "componentsChecked": len(comps),
        "componentsRestored": restored_comps,
        "limitAnglesChecked": len(params),
        "limitAnglesRestored": restored_params,
        "failed": failed,
    }


def _interference_component_names(item):
    """取干涉对的两个组件名。

    IInterference 的 get_Components 属性（dispid=3）在 late-bound COM 下
    会直接返回两个 Component2 元组；旧的 GetComponents2()/GetComponents()
    在 CDispatch 上会报 <unknown>.GetComponents2。按属性优先、方法兜底。
    """
    names = []
    comps = None
    try:
        comps = sw_com._value(item, "Components")
    except Exception:  # noqa: BLE001
        comps = None
    if comps is None:
        for name in ("GetComponents2", "GetComponents"):
            try:
                comps = sw_com._value(item, name)
                if comps is not None:
                    break
            except Exception:  # noqa: BLE001
                continue
    for comp in (comps or []):
        names.append(_comp_name(comp))
    return names


def _interference_on_doc(doc, args):
    """对指定装配文档执行干涉检查（interference 与 gear_check 共用）。"""
    _require_assembly(doc, "干涉检查")

    try:
        mgr = sw_com._value(doc, "InterferenceDetectionManager")
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_NULL：取不到 InterferenceDetectionManager（%s: %s）" % (type(exc).__name__, exc))
    if mgr is None:
        raise sw_com.SwError("COM_NULL：InterferenceDetectionManager 为空（装配文档才提供）")

    # 选项按名字设，设不上的忽略：不同版本属性集合有差异，不能让一项失败拖垮整次检查
    # TreatSubAssembliesAsComponents 是 2027-01-01 补的（参考 solidworks-mcp-soheil 的
    # VERIFIED recipe：子装配按组件参与检测，否则子装配内部干涉会被整块跳过）。
    options = {
        "TreatCoincidenceAsInterference": bool(args.get("coincident", False)),
        "TreatSubAssembliesAsComponents": True,
        "IncludeMultibodyPartInterferences": True,
        "MakeInterferenceVolumes": False,
        "ShowOnlyInterferencesInSelectedComponents": False,
    }
    applied, ignored = [], []
    for name, value in options.items():
        try:
            setattr(mgr, name, value)
            applied.append(name)
        except Exception:  # noqa: BLE001
            ignored.append(name)

    pose_state = _snapshot_pose_state(doc)
    sel_guard = selection_guard.SelectionGuard(doc)
    # 轻化/未解析件会被 IDM 跳过 → 结果可能假“无干涉”，先照实点名。
    lightweight = []
    unresolved = []
    for comp in (_components(doc, top_only=True) or []):
        name = _comp_name(comp)
        flag = None
        for attr in ("IsLightWeight", "IsLightweight"):
            try:
                flag = bool(sw_com._value(comp, attr))
                break
            except Exception:  # noqa: BLE001
                continue
        if flag:
            lightweight.append(name)
        try:
            if sw_com._value(comp, "GetModelDoc2") is None:
                unresolved.append(name)
        except Exception:  # noqa: BLE001
            pass
    try:
        dirty_before = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_before = None
    started = time.perf_counter()
    raw = None
    check_error = None
    # 2027-01-01：顺序坑——manager 取到之后再改选项，GetInterferences 仍按“取 manager
    # 那一刻”的选项作答，只有 GetInterferenceCount 会按新选项重算。所以先读 count，
    # 再取列表，最后拿两者对账（参考仓 solidworks-mcp-soheil 的现场记录：
    # 相切立方体先 0 干涉，改选项后 count=1）。
    count_first = None
    try:
        count_first = _interference_count(mgr)
    except Exception:  # noqa: BLE001
        count_first = None
    try:
        raw = _interferences(mgr)
    except Exception as exc:  # noqa: BLE001
        check_error = "COM_ERROR：干涉检查失败（%s: %s）" % (type(exc).__name__, exc)
    elapsed = time.perf_counter() - started
    pose_restore = _restore_pose_state(doc, pose_state)
    sel_restore = sel_guard.restore()
    if check_error:
        raise sw_com.SwError(check_error)

    if raw is None:
        # 拿不到结果数组时，用计数兜底：0 就是真的没有干涉，
        # 大于 0 说明有货但取不到详情，如实报，别假装"无干涉"。
        count = _interference_count(mgr)
        if count == 0:
            raw = []
        else:
            raise sw_com.SwError(
                "COM_NULL：干涉检测报 %s 处重叠，但取不到详情数组（late-bound 下 GetInterferences 返回空）"
                % count
            )

    rows = []
    limit = int(args.get("limit") or 200)
    for item in (raw or []):
        if len(rows) >= limit:
            break
        row = {}
        try:
            row["volumeMm3"] = round(float(sw_com._value(item, "Volume")) * 1e9, 3)
        except Exception:  # noqa: BLE001
            row["volumeMm3"] = None
        row["components"] = _interference_component_names(item)
        rows.append(row)

    total = 0.0
    for row in rows:
        total += row.get("volumeMm3") or 0.0
    try:
        dirty_after = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_after = None

    result = {
        "assembly": sw_com.doc_title(doc),
        "pairs": rows,
        "count": len(rows),
        "countReported": count_first,
        "totalVolumeMm3": round(total, 3),
        "seconds": round(elapsed, 2),
        "optionsApplied": applied,
        "optionsIgnored": ignored,
        "lightweightComponents": lightweight,
        "unresolvedComponents": unresolved,
        "poseRestore": pose_restore,
        "selectionRestore": sel_restore,
        "selectionRestored": bool(sel_restore.get("ok")),
        "dirty": dirty_after,
        "documentDirty": dirty_after,
        "dirtyBefore": dirty_before,
        "dirtyAfter": dirty_after,
        "verdict": "无干涉" if not rows else "有 %d 处干涉" % len(rows),
    }
    warnings = []
    if count_first is not None and count_first != len(rows):
        warnings.append(
            "干涉计数与详情不一致：GetInterferenceCount=%s，取到 %d 条详情（选项在取 manager 后改过时"
            "列表可能仍按旧选项作答，可重跑一次或用 countReported 作准）" % (count_first, len(rows))
        )
    if lightweight:
        warnings.append("有轻化件（%s）可能被干涉检测跳过，要准数请先还原/解除轻化再查" % ", ".join(lightweight))
    if unresolved:
        warnings.append("有未解析/压缩件（%s），其几何未参与干涉检测" % ", ".join(unresolved))
    if not pose_restore.get("ok", True):
        warnings.append("干涉检查后恢复原位姿/限位角度失败；装配体可能被求解器移动，请检查组件位置")
    if not sel_restore.get("ok", True):
        warnings.append("干涉检查后恢复原选择集失败，已清空选择集，请重新建立选择")
    if dirty_before is False and dirty_after is True:
        warnings.append("干涉检查把文档从干净变成未保存（dirty=true）")
    if warnings:
        result["warning"] = "；".join(warnings)
    return result


# ------------------------------------------------------------ 齿轮相位干涉检查

def _gear_pair_keys(rows):
    keys = []
    for row in rows or []:
        names = tuple(sorted(str(c) for c in (row.get("components") or [])))
        if names:
            keys.append(names)
    return keys


def _gear_new_pairs(keys_now, baseline_keys, baseline_count, count_now):
    """相对基线的新增干涉对；组件名缺失时用干涉对数量增量兜底。"""
    new_keys = [list(k) for k in keys_now if k not in baseline_keys]
    if count_now is None:
        count_now = len(keys_now)
    if baseline_count is None:
        baseline_count = len(baseline_keys)
    if count_now > baseline_count and len(new_keys) < (count_now - baseline_count):
        for _ in range(count_now - baseline_count - len(new_keys)):
            new_keys.append(["未命名干涉对(组件名读不到)"])
    return new_keys


def _gear_check(doc, args):
    """驱动相位角并检查齿轮传动比与新增干涉。

    phase_mate 是现有角度配合（通常建在 fixed 基准与驱动齿轮之间）的特征名；
    phases_deg 是驱动尺寸 D1@<phase_mate> 的绝对角度（度），默认
    [0, step, 2*step, ... samples*step]（step=15，samples=4）。
    检查期间反复写参数并重建，逐相位读两轮转角、算传动比、跑干涉检查，
    最后恢复初始相位与初始位姿。干涉检查会污染选择状态，所以必须在建完配合后再调用。
    """
    phase_raw = str(args.get("phase_mate") or "").strip()
    if not phase_raw:
        raise sw_com.SwError(
            "BAD_REQUEST：gear_check 需要 phase_mate（角度配合特征名，如 '角度1'）"
        )
    phase_mate = phase_raw[3:] if phase_raw.lower().startswith("d1@") else phase_raw
    param_name = "D1@" + phase_mate

    items = sw_com.tree_items(doc)
    phase_exists = any(n == phase_mate for n, _tp, _feat in items)
    known_mates = ["%s(%s)" % (n, tp) for n, tp, _feat in items
                   if tp in ("MatePlanarAngleDim", "MateLimitPlanarAngleDim", "MateGearDim")
                   or "Angle" in str(tp) or "配合" in str(n)]
    if not phase_exists:
        # 本机 tree_items 有时只暴露 MateGroup/不列出单个配合；退回到逐组件
        # GetMates 的配合清单核对（与 assembly list 同源），不把已建好的角度配合误判为不存在。
        try:
            comps = _components(doc, top_only=True)
            rows, _errs = _list_mates(doc, comps)
            for row in rows:
                label = "%s(%s)" % (row.get("name"), row.get("featureType"))
                if row.get("name") == phase_mate:
                    phase_exists = True
                if row.get("name") not in [k.split("(", 1)[0] for k in known_mates]:
                    known_mates.append(label)
        except Exception:  # noqa: BLE001
            pass
    if not phase_exists:
        raise sw_com.SwError(
            "BAD_REQUEST：找不到相位驱动配合 %r（当前配合/相关特征：%s）。"
            "gear_check 需要先用 action=mate mate_type=angle 建一个角度配合，"
            "再用它的特征名作为 phase_mate" % (phase_mate, ", ".join(known_mates) or "无")
        )
    try:
        _param(doc, param_name)
    except sw_com.SwError:
        raise sw_com.SwError(
            "BAD_REQUEST：配合 %s 存在，但取不到驱动尺寸 %s；"
            "当前可能是非驱动角度配合或尺寸名不同，先用 sw_param_list 核对" % (phase_mate, param_name)
        )

    gear_name = str(args.get("gear_mate") or "").strip()
    if gear_name:
        gear_hits = _find_gear_mate_feature(doc, gear_name)
        if not gear_hits:
            all_gears = [n for n, _f in _find_gear_mate_feature(doc)]
            raise sw_com.SwError(
                "BAD_REQUEST：找不到名为 %r 的 MateGearDim 齿轮配合（当前齿轮配合：%s）"
                % (gear_name, ", ".join(all_gears) or "无")
            )
        gear_name, gear_feature = gear_hits[0]
    else:
        all_gears = _find_gear_mate_feature(doc)
        if not all_gears:
            raise sw_com.SwError(
                "BAD_REQUEST：装配体里没有 MateGearDim 齿轮配合；"
                "先 action=mate mate_type=gear 建齿轮配合（a/b 给两个圆柱面 + driver_teeth/driven_teeth）"
            )
        if len(all_gears) > 1:
            raise sw_com.SwError(
                "BAD_REQUEST：装配体里有多个齿轮配合（%s），请用 gear_mate 指定一个"
                % ", ".join(n for n, _f in all_gears)
            )
        gear_name, gear_feature = all_gears[0]

    info = _gear_mate_info(gear_feature)
    if not info.get("readBack") or info.get("numerator") is None or info.get("denominator") is None:
        raise sw_com.SwError(
            "GEAR_MATE_UNREADABLE：齿轮配合 %s 的 IGearMateFeatureData 读不到（%s）"
            % (gear_name, info.get("error") or "未知")
        )
    entities = info.get("entities") or []
    if len(entities) < 2 or not entities[0] or not entities[1]:
        raise sw_com.SwError(
            "GEAR_MATE_UNREADABLE：齿轮配合 %s 的两个引用组件回读不完整（entities=%r）"
            % (gear_name, entities)
        )

    comps = _components(doc, top_only=True)
    comp_by_name = {_comp_name(c): c for c in comps}

    def _resolve_role(value, role, default_index):
        if value is not None and str(value).strip():
            hits, missing = _match_component(comps, [str(value)])
            if missing or not hits:
                raise sw_com.SwError(
                    "BAD_REQUEST：找不到 %s 组件 %r（当前：%s）"
                    % (role, value, ", ".join(_comp_name(c) for c in comps) or "无")
                )
            name = _comp_name(hits[0])
            idx = None
            for i, e in enumerate(entities[:2]):
                if e == name:
                    idx = i
                    break
            if idx is None:
                for i, e in enumerate(entities[:2]):
                    if e and e.split("-", 1)[0] == name.split("-", 1)[0]:
                        idx = i
                        break
            if idx is None:
                raise sw_com.SwError(
                    "BAD_REQUEST：%s=%s 不在齿轮配合 %s 的引用组件里（引用：%s）"
                    % (role, name, gear_name, " / ".join(entities[:2]))
                )
            return name, idx
        idx = default_index
        name = entities[idx]
        if name not in comp_by_name:
            hits, _missing = _match_component(comps, [name])
            if not hits:
                raise sw_com.SwError(
                    "GEAR_MATE_UNREADABLE：齿轮配合引用的 %s（%s）在当前组件列表里找不到"
                    % (role, name)
                )
            name = _comp_name(hits[0])
        return name, idx

    driver_arg = args.get("driver_component")
    driven_arg = args.get("driven_component")
    if driver_arg is not None and str(driver_arg).strip():
        driver_name, driver_index = _resolve_role(driver_arg, "driver_component", 0)
    else:
        driver_name, driver_index = _resolve_role(None, "driver_component", 0)
    if driven_arg is not None and str(driven_arg).strip():
        driven_name, driven_index = _resolve_role(driven_arg, "driven_component", 1 - driver_index)
    else:
        driven_name, driven_index = _resolve_role(None, "driven_component", 1 - driver_index)
    if driver_index == driven_index:
        raise sw_com.SwError(
            "BAD_REQUEST：driver_component 与 driven_component 指向同一个齿轮配合实体（index=%d）"
            % driver_index
        )

    expected_ratio = _gear_expected_ratio(
        info["numerator"], info["denominator"], info["reverse"], driver_index, driven_index)
    try:
        ratio_tol = float(args.get("ratio_tolerance", args.get("ratio_tol", 0.01)))
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：ratio_tolerance 必须是正数（默认 0.01，即 1%）")
    if not math.isfinite(ratio_tol) or ratio_tol <= 0:
        raise sw_com.SwError("BAD_REQUEST：ratio_tolerance 必须是有限正数（默认 0.01）")
    phases = _gear_phase_angles(args)
    restore = args.get("restore", True) is not False
    limit = int(args.get("limit") or 200)
    coincident = bool(args.get("coincident", False))
    inter_args = {"limit": limit, "coincident": coincident}

    driver_comp = comp_by_name.get(driver_name)
    driven_comp = comp_by_name.get(driven_name)
    if driver_comp is None or driven_comp is None:
        raise sw_com.SwError("COM_ERROR：取不到驱动/从动组件对象")
    p0 = _param(doc, param_name)
    initial_rad = float(sw_com._value(p0, "SystemValue"))
    baseline_phase_deg = round(math.degrees(initial_rad), 4)
    initial_driver = _raw_transform(driver_comp)
    initial_driven = _raw_transform(driven_comp)

    def _find_comp_now(name):
        for c in _components(doc, top_only=True):
            if _comp_name(c) == name:
                return c
        return None

    baseline_inter = None
    baseline_keys = set()
    try:
        baseline_inter = _interference_on_doc(doc, inter_args)
        baseline_keys = set(_gear_pair_keys(baseline_inter.get("pairs")))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "COM_ERROR：基线位姿干涉检查失败（%s: %s）" % (type(exc).__name__, exc)
        )

    samples = []
    issues = []
    any_nonzero_motion = False
    fatal = None
    try:
        for phase in phases:
            p = _param(doc, param_name)
            p.SystemValue = math.radians(float(phase))
            sw_com.rebuild(doc)
            p_read = _param(doc, param_name)
            try:
                readback_rad = float(sw_com._value(p_read, "SystemValue"))
                readback_deg = round(math.degrees(readback_rad), 4)
            except Exception:  # noqa: BLE001
                readback_deg = None
            cd = _find_comp_now(driver_name) or driver_comp
            cf = _find_comp_now(driven_name) or driven_comp
            cur_driver = _raw_transform(cd)
            cur_driven = _raw_transform(cf)
            rv_driver = _rotation_vector_deg(initial_driver, cur_driver)
            rv_driven = _rotation_vector_deg(initial_driven, cur_driven)
            driver_turn = math.sqrt(sum(v * v for v in rv_driver))
            if driver_turn > 1e-5:
                axis = [v / driver_turn for v in rv_driver]
                driven_turn = sum(rv_driven[i] * axis[i] for i in range(3))
                ratio = driven_turn / driver_turn
                ratio_ok = abs(ratio - expected_ratio) <= ratio_tol * max(abs(expected_ratio), 1e-9)
                any_nonzero_motion = True
            else:
                driven_turn = 0.0
                ratio = None
                is_baseline = abs(float(phase) - baseline_phase_deg) <= 1e-6
                ratio_ok = None if is_baseline else False
                if ratio_ok is False:
                    issues.append(
                        "相位 %.3f° 驱动件没转动（driverTurn=%.4f°），无法验证传动比"
                        % (float(phase), driver_turn)
                    )
            try:
                inter = _interference_on_doc(doc, inter_args)
            except Exception as exc:  # noqa: BLE001
                fatal = sw_com.SwError(
                    "COM_ERROR：相位 %.3f° 干涉检查失败（%s: %s）"
                    % (float(phase), type(exc).__name__, exc)
                )
                break
            keys_now = _gear_pair_keys(inter.get("pairs"))
            count_now = inter.get("count")
            if count_now is None:
                count_now = len(keys_now)
            baseline_count = baseline_inter.get("count")
            if baseline_count is None:
                baseline_count = len(baseline_keys)
            # late-bound 下 GetComponents2 可能拿不到组件名（pairs 里 components=[]），
            # 这时用干涉对数量的增量兜底，不能把真实新增干涉当成"无新增"。
            new_keys = _gear_new_pairs(keys_now, baseline_keys, baseline_count, count_now)
            if new_keys:
                issues.append(
                    "相位 %.3f° 新增 %d 对干涉：%s"
                    % (float(phase), len(new_keys), "; ".join("×".join(k) for k in new_keys))
                )
            if ratio_ok is False and ratio is not None:
                issues.append(
                    "相位 %.3f° 传动比超差：实测 %.6f，期望 %.6f（容差 %.2f%%）"
                    % (float(phase), ratio, expected_ratio, ratio_tol * 100.0)
                )
            sample_ok = (ratio_ok is not False) and not new_keys
            samples.append({
                "phaseDeg": float(phase),
                "paramDeg": readback_deg,
                "driverTurnDeg": round(driver_turn, 4),
                "drivenTurnDeg": round(driven_turn, 4),
                "ratio": round(ratio, 6) if ratio is not None else None,
                "ratioOk": ratio_ok,
                "ratioError": round(ratio - expected_ratio, 6) if ratio is not None else None,
                "interferenceCount": inter.get("count"),
                "newPairs": new_keys,
                "interferencePairs": inter.get("pairs"),
                "ok": bool(sample_ok),
            })
    except Exception as exc:  # noqa: BLE001
        fatal = exc

    restore_result = {"ok": True, "skipped": not restore}
    if restore:
        try:
            pr = _param(doc, param_name)
            pr.SystemValue = initial_rad
            sw_com.rebuild(doc)
            back_rad = float(sw_com._value(_param(doc, param_name), "SystemValue"))
            back_driver = _raw_transform(_find_comp_now(driver_name) or driver_comp)
            back_driven = _raw_transform(_find_comp_now(driven_name) or driven_comp)
            drift_driver = round(_max_diff(initial_driver, back_driver, 12), 9)
            drift_driven = round(_max_diff(initial_driven, back_driven, 12), 9)
            pose_tol = 1e-5
            ok_restore = (
                abs(back_rad - initial_rad) <= 1e-6
                and drift_driver <= pose_tol and drift_driven <= pose_tol
            )
            restore_result = {
                "ok": bool(ok_restore),
                "requestedPhaseDeg": baseline_phase_deg,
                "readbackPhaseDeg": round(math.degrees(back_rad), 4),
                "driverPoseDrift": drift_driver,
                "drivenPoseDrift": drift_driven,
                "driverPoseRestored": drift_driver <= pose_tol,
                "drivenPoseRestored": drift_driven <= pose_tol,
            }
            if not ok_restore:
                issues.append(
                    "恢复初始相位失败（回读 %.4f°，drift driver=%.2g / driven=%.2g）"
                    % (math.degrees(back_rad), drift_driver, drift_driven)
                )
        except Exception as exc:  # noqa: BLE001
            restore_result = {
                "ok": False,
                "error": "%s: %s" % (type(exc).__name__, exc),
            }
            issues.append("恢复初始相位异常：%s" % restore_result["error"])

    if fatal is not None:
        if isinstance(fatal, sw_com.SwError):
            raise fatal
        raise sw_com.SwError("COM_ERROR：gear_check 执行异常（%s: %s）" % (type(fatal).__name__, fatal))

    if not any_nonzero_motion:
        issues.append("所有相位下驱动件都没有转动（至少需要一个非零相位驱动角才能验证传动比）")
    passed = bool(not issues and restore_result.get("ok") is True and all(s.get("ok") for s in samples))
    return {
        "action": "gear_check",
        "assembly": sw_com.doc_title(doc),
        "gearMate": gear_name,
        "gearDefinition": {
            "numerator": info["numerator"],
            "denominator": info["denominator"],
            "serializedRatio": info["ratio"],
            "reverse": info["reverse"],
            "entities": entities[:2],
            "readBack": info["readBack"],
        },
        "phaseMate": phase_mate,
        "driverComponent": driver_name,
        "drivenComponent": driven_name,
        "driverEntityIndex": driver_index,
        "drivenEntityIndex": driven_index,
        "expectedRatio": round(expected_ratio, 6),
        "ratioTolerance": ratio_tol,
        "baseline": {
            "phaseDeg": baseline_phase_deg,
            "interferenceCount": baseline_inter.get("count"),
            "pairs": baseline_inter.get("pairs"),
        },
        "samples": samples,
        "restored": restore_result,
        "passed": passed,
        "issues": issues,
        "verdict": "通过" if passed else "未通过（%d 项问题）" % len(issues),
        "note": "phases_deg 是相位驱动尺寸 D1@phase_mate 的绝对角度（度）；"
                "传动比 = 从动轮带符号转角 / 驱动轮带符号转角；干涉按相对基线新增的组件对判定；"
                "检查结束已恢复初始相位（除非 restore=false）。干涉检查会污染选择状态，"
                "后续如需再建配合请新建/重开装配，不要在同文档紧接着 Select2。",
    }


# ------------------------------------------------------------ bom

def _bom_flag(comp, name):
    try:
        return bool(sw_com._value(comp, name))
    except Exception:  # noqa: BLE001
        return None


def _bom_suppressed(comp):
    flag = _bom_flag(comp, "IsSuppressed")
    if flag is not None:
        return flag
    try:
        return int(sw_com._value(comp, "GetSuppression")) == 0
    except Exception:  # noqa: BLE001
        return False


def _bom_children(comp):
    try:
        raw = sw_com._value(comp, "GetChildren")
    except Exception:  # noqa: BLE001
        return []
    return list(raw) if raw else []


def _bom_prop_value(cpm, name, raw):
    try:
        got = sw_com.custom_prop_get(cpm, name)
    except Exception:  # noqa: BLE001
        return raw
    if got and got.get("found"):
        resolved = got.get("resolved")
        if resolved not in (None, ""):
            return str(resolved)
    return raw


def _bom_properties(comp, config, wanted):
    """读组件自定义属性：配置特定值优先，回退文件级全局值。"""
    props = {}
    notes = []
    try:
        model = sw_com._value(comp, "GetModelDoc2")
    except Exception as exc:  # noqa: BLE001
        model = None
        notes.append("GetModelDoc2 失败：%s" % exc)
    if model is None:
        return props, "not loaded (lightweight); resolve it to read properties"
    wanted_cf = {str(w).casefold(): str(w) for w in wanted}
    scopes = [str(config or "")]
    if str(config or ""):
        scopes.append("")
    seen = set()
    for scope in scopes:
        try:
            cpm = sw_com.custom_props_manager(model, scope)
        except Exception as exc:  # noqa: BLE001
            notes.append("属性管理器(%s)失败：%s" % (scope or "全局", exc))
            continue
        if cpm is None:
            continue
        try:
            rows = sw_com.custom_props_list(cpm)
        except Exception as exc:  # noqa: BLE001
            notes.append("枚举属性(%s)失败：%s" % (scope or "全局", exc))
            continue
        for row in rows:
            name = str(row.get("name") or "")
            if not name:
                continue
            key_cf = name.casefold()
            if key_cf in seen:
                continue
            if wanted_cf and key_cf not in wanted_cf:
                continue
            raw = row.get("value")
            raw = "" if raw is None else str(raw)
            if not wanted_cf and raw.strip() == "":
                continue
            key = wanted_cf[key_cf] if wanted_cf else name
            props[key] = _bom_prop_value(cpm, name, raw)
            seen.add(key_cf)
    return props, ("；".join(notes) if notes else None)


def _bom_prop_get(props, column):
    if not isinstance(props, dict):
        return ""
    if column in props:
        return str(props.get(column) or "")
    cf = str(column).casefold()
    for key, value in props.items():
        if str(key).casefold() == cf:
            return "" if value is None else str(value)
    return ""


def _bom_csv_receipt(path, rows, columns):
    size = os.path.getsize(path)
    digest = hashlib.sha256()
    with io.open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return {
        "path": path,
        "local_copy": path,
        "rows": rows,
        "columns": len(columns),
        "bytes": size,
        "size": size,
        "sha256": digest.hexdigest(),
    }


def _bom_write_csv(target, rows, columns, overwrite=False):
    target = _abs_path(target)
    if not str(target).lower().endswith(".csv"):
        raise sw_com.SwError("BAD_REQUEST：csv 必须指向 .csv 文件")
    if os.path.exists(target) and not overwrite:
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % target)
    parent = os.path.dirname(target) or "."
    os.makedirs(parent, exist_ok=True)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".bom-", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, lineterminator="\r\n")
            writer.writerow(["Item", "File", "Configuration", "Quantity", "Fixed", "Path"] + list(columns))
            for index, row in enumerate(rows, 1):
                line = [
                    index,
                    row["file"],
                    row["config"],
                    row["qty"],
                    row.get("fixed", 0),
                    row.get("path") or "",
                ]
                line.extend(_bom_prop_get(row.get("properties"), col) for col in columns)
                writer.writerow(line)
        os.replace(tmp, target)
        tmp = None
    except sw_com.SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("WRITE_FAILED：写 BOM CSV 失败（%s: %s）" % (type(exc).__name__, exc))
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    if not os.path.exists(target):
        raise sw_com.SwError("WRITE_FAILED：CSV 未生成：%s" % target)
    return _bom_csv_receipt(target, len(rows), columns)


def bom(args):
    """物料明细：支持 parts/top、排除压缩/包络/从 BOM 排除件、自定义属性与 CSV 导出。"""
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档")
    _require_assembly(doc, "BOM")
    mode_raw = args.get("mode")
    if mode_raw is None or str(mode_raw).strip() == "":
        mode = "parts" if args.get("top") is False else "top"
    else:
        mode = str(mode_raw).strip().lower()
    if mode not in ("parts", "top"):
        raise sw_com.SwError("BAD_REQUEST：mode 只能是 top 或 parts")
    group_by = str(args.get("group_by") or "file").strip().lower()
    if group_by not in ("file", "config"):
        raise sw_com.SwError("BAD_REQUEST：group_by 只能是 file 或 config")
    try:
        limit = int(args.get("limit") if args.get("limit") is not None else 1000)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：limit 必须是 1~5000 的整数")
    if limit < 1 or limit > 5000:
        raise sw_com.SwError("BAD_REQUEST：limit 必须在 1~5000 之间（收到 %d）" % limit)
    raw_props = args.get("properties")
    if raw_props is None:
        wanted = []
    elif isinstance(raw_props, str):
        wanted = [p.strip() for p in raw_props.split(",") if p.strip()]
    elif isinstance(raw_props, (list, tuple)):
        wanted = [str(p).strip() for p in raw_props if str(p).strip()]
    else:
        raise sw_com.SwError("BAD_REQUEST：properties 必须是属性名数组或逗号分隔字符串")
    dedup = []
    seen_wanted = set()
    for name in wanted:
        cf = name.casefold()
        if cf not in seen_wanted:
            dedup.append(name)
            seen_wanted.add(cf)
    wanted = dedup
    include_excluded = bool(args.get("includeExcluded", args.get("include_excluded", False)))
    include_suppressed = bool(args.get("includeSuppressed", args.get("include_suppressed", False)))
    include_envelope = bool(args.get("includeEnvelope", args.get("include_envelope", False)))
    overwrite = bool(args.get("overwrite", False))

    filters = {"suppressed": 0, "envelope": 0, "excluded": 0}
    index, rows = {}, []
    prop_cache = {}

    def add_component(comp):
        info = _comp_info(comp)
        key = (
            (info["path"] or info["name"]).casefold(),
            info["config"].casefold() if group_by == "config" else "",
        )
        if key not in index:
            row = {
                "path": info["path"],
                "file": os.path.basename(info["path"]) if info["path"] else info["name"],
                "config": info["config"],
                "qty": 0,
                "fixed": 0,
                "properties": {},
            }
            index[key] = row
            rows.append(row)
        row = index[key]
        row["qty"] += 1
        if info.get("fixed"):
            row["fixed"] += 1
        cache_key = ((info["path"] or info["name"]).casefold(), info["config"].casefold())
        if cache_key not in prop_cache:
            prop_cache[cache_key] = _bom_properties(comp, info["config"], wanted)
        props, note = prop_cache[cache_key]
        for prop_name, prop_value in props.items():
            row["properties"].setdefault(prop_name, prop_value)
        if note and not row.get("propertiesNote"):
            row["propertiesNote"] = note

    def walk(comp, depth=0):
        if depth > 32:
            return
        if not include_suppressed and _bom_suppressed(comp):
            filters["suppressed"] += 1
            return
        if not include_excluded and _bom_flag(comp, "ExcludeFromBOM"):
            filters["excluded"] += 1
            return
        if not include_envelope and _bom_flag(comp, "IsEnvelope"):
            filters["envelope"] += 1
            return
        info = _comp_info(comp)
        path_lower = str(info.get("path") or "").lower()
        is_part = path_lower.endswith(".sldprt")
        if mode == "parts" and not is_part:
            for child in _bom_children(comp):
                walk(child, depth + 1)
            return
        add_component(comp)

    for comp in _components(doc, top_only=True):
        walk(comp, 0)

    rows.sort(key=lambda r: (str(r["file"]).casefold(), str(r["config"]).casefold(), str(r["path"]).casefold()))
    for idx, row in enumerate(rows, 1):
        row["item"] = idx
    columns = list(wanted)
    if not columns:
        seen_cols = set()
        for row in rows:
            for name in (row.get("properties") or {}):
                cf = str(name).casefold()
                if cf not in seen_cols:
                    columns.append(str(name))
                    seen_cols.add(cf)
    items = []
    for row in rows[:limit]:
        item = dict(row)
        item["properties"] = dict(row.get("properties") or {})
        items.append(item)
    result = {
        "assembly": sw_com.doc_title(doc),
        "mode": mode,
        "groupBy": group_by,
        "itemCount": len(rows),
        "returnedCount": len(items),
        "instanceCount": sum(r["qty"] for r in rows),
        "leftOut": sum(filters.values()),
        "filters": filters,
        "columns": columns,
        "items": items,
        "truncated": len(rows) > len(items),
        "note": "mode=parts 递归展开子装配只计零件，mode=top 只数顶层组件；压缩/包络/从 BOM 排除默认不计"
                "（可用 includeSuppressed/includeEnvelope/includeExcluded 保留）；quantity 是实例数；"
                "自定义属性配置特定值优先于文件全局值；CSV 导出全量行，不受 limit 截断。",
    }
    csv_arg = args.get("csv")
    if csv_arg is not None and str(csv_arg).strip():
        result["csv"] = _bom_write_csv(str(csv_arg), rows, columns, overwrite=overwrite)
    return result
    # 2027-01-01 已进行优化 fp=85a0a880


# ------------------------------------------------------------ study

def _param(doc, full_name):
    """按 FullName 取尺寸参数。FullName 形如 D1@Sketch1 / D2@凸台-拉伸1。"""
    name = str(full_name or "").strip()
    if not name:
        raise sw_com.SwError("BAD_REQUEST：尺寸名不能为空")
    for call in (lambda: doc.Parameter(name), lambda: doc.GetParameter(name)):
        try:
            param = call()
        except Exception:  # noqa: BLE001
            param = None
        if param is not None:
            return param
    raise sw_com.SwError(
        "BAD_REQUEST：找不到尺寸 %s（先用 sw_param_list 取全名，中文模板里是 D1@草图1 这种写法）" % name
    )


def study(args):
    """参数扫描：每个变体设一组尺寸、重建、读体积/包围盒，最后恢复原值。"""
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档")

    variants = args.get("variants")
    if not isinstance(variants, list) or not variants:
        raise sw_com.SwError(
            'BAD_REQUEST：variants 至少要有一个，形如 [{"label":"t=10","dims":{"D1@Sketch1":10}}]'
        )
    if len(variants) > 50:
        raise sw_com.SwError("BAD_REQUEST：variants 最多 50 个（收到 %d）" % len(variants))

    restore = args.get("restore", True) is not False
    originals = {}
    rows = []
    started_all = time.perf_counter()

    for index, variant in enumerate(variants):
        if not isinstance(variant, dict):
            raise sw_com.SwError("BAD_REQUEST：第 %d 个变体不是对象" % (index + 1))
        dims = variant.get("dims")
        if not isinstance(dims, dict) or not dims:
            raise sw_com.SwError("BAD_REQUEST：第 %d 个变体缺少 dims（尺寸全名 → mm 值）" % (index + 1))
        label = str(variant.get("label") or ("变体%d" % (index + 1)))
        started = time.perf_counter()
        written = {}
        for name, value in dims.items():
            param = _param(doc, name)
            if name not in originals:
                try:
                    originals[name] = float(param.SystemValue)
                except Exception:  # noqa: BLE001
                    originals[name] = None
            param.SystemValue = float(value) / MM
            try:
                written[name] = round(float(param.SystemValue) * MM, 4)
            except Exception:  # noqa: BLE001
                written[name] = None
        rebuild_ok = sw_com.rebuild(doc)
        snap = _snap(doc)
        rows.append({
            "label": label,
            "dims": written,
            "rebuild": rebuild_ok,
            "seconds": round(time.perf_counter() - started, 2),
            **snap,
        })

    restored = None
    if restore:
        for name, value in originals.items():
            if value is None:
                continue
            try:
                _param(doc, name).SystemValue = value
            except Exception as exc:  # noqa: BLE001
                log("恢复 %s 失败：%s" % (name, exc))
        sw_com.rebuild(doc)
        restored = _snap(doc)

    return {
        "document": sw_com.doc_title(doc),
        "variants": rows,
        "count": len(rows),
        "seconds": round(time.perf_counter() - started_all, 2),
        "restored": restored,
        "note": "每个变体的 dims 是写的值；恢复后的 volumeMm3 应与扫描前一致，对不上就是没恢复干净。",
    }


OPS = {
    "assembly": assembly,
    "interference": interference,
    "bom": bom,
    "study": study,
}
