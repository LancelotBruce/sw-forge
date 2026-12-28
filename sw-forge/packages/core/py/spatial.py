"""T30 空间位姿与方向统一内核（纯计算，不碰 COM）。

对外统一用 **Frame / 方向矢量** 表达“空间位置 + 朝向”，不再让每个特征
各自发明一套 reverse/flip 语义；对内由各适配器把老布尔参数折算成方向。

约定：
  * 长度单位统一 mm；方向矢量一律单位化。
  * Frame 由 origin_mm + 正交三轴 u/v/n 组成，局部点映射：
        model_mm = origin_mm + a*u + b*v + c*n
    `n` 是草图平面法向（拉伸/切除/旋转方向的参考轴）。
  * 方向字符串：`+n/-n/+u/-u/+v/-v` 相对 Frame，`+x/-x/+y/-y/+z/-z`
    相对模型世界坐标；也接受三元矢量（按世界方向理解）。
  * 老参数 `reverse` / `flip` 不改调用方式，适配器内部折算成 ±n，
    并在回包里同时给出 requestedDirection / actualDirection /
    directionFlipped，禁止静默反向。
"""

from __future__ import annotations

from math import acos, atan2, degrees, hypot, sqrt
from typing import Any

SCHEMA = "t30.v1"
_AXIS_KEYS = ("u", "v", "n")
_WORLD_AXES = {
    "+x": (1.0, 0.0, 0.0), "-x": (-1.0, 0.0, 0.0),
    "+y": (0.0, 1.0, 0.0), "-y": (0.0, -1.0, 0.0),
    "+z": (0.0, 0.0, 1.0), "-z": (0.0, 0.0, -1.0),
}


class SpatialError(ValueError):
    """空间位姿/方向输入不合法；由调用方转成 SwError 的明确错误码。"""

    def __init__(self, code: str, message: str):
        super().__init__("%s：%s" % (code, message))
        self.code = code
        self.message = message


def _round_vec(vec: list[float], ndigits: int = 6) -> list[float]:
    return [round(float(v), ndigits) for v in vec]


def _finite_vec(raw: Any, name: str, length: int = 3) -> list[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) < length:
        raise SpatialError("BAD_VECTOR", "%s 需要 %d 个数字，收到 %r" % (name, length, raw))
    try:
        vals = [float(v) for v in raw[:length]]
    except (TypeError, ValueError) as exc:
        raise SpatialError("BAD_VECTOR", "%s 含非数字：%r" % (name, raw)) from exc
    if any(v != v or v in (float("inf"), float("-inf")) for v in vals):
        raise SpatialError("BAD_VECTOR", "%s 含 NaN/Inf" % name)
    return vals


def vec_norm(vec: list[float]) -> float:
    return sqrt(sum(float(v) * float(v) for v in vec))


def vec_dot(a: list[float], b: list[float]) -> float:
    return sum(float(x) * float(y) for x, y in zip(a, b))


def vec_cross(a: list[float], b: list[float]) -> list[float]:
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def vec_unit(vec: list[float], name: str = "vector") -> list[float]:
    vals = _finite_vec(vec, name)
    length = vec_norm(vals)
    if length < 1e-12:
        raise SpatialError("ZERO_VECTOR", "%s 不能是零向量" % name)
    return [v / length for v in vals]


def make_frame(origin_mm: Any, u: Any, v: Any, n: Any = None,
               source: str = "unknown",
               convention: str = "model_mm = origin_mm + a*u + b*v + c*n") -> dict[str, Any]:
    """把位置与朝向规范化成一个可校验的 Frame。

    n 可省略，按 u×v 补成右手系；给了 n 就核对正交性与手性，不用“差不多”
    的矩阵蒙混过去（SW 实测值保留 6 位小数，容差 1e-3）。
    """
    origin = _finite_vec(origin_mm, "origin_mm")
    uu = vec_unit(u, "u")
    vv = vec_unit(v, "v")
    if abs(vec_dot(uu, vv)) > 1e-3:
        raise SpatialError("FRAME_NOT_ORTHOGONAL", "u 与 v 不垂直（dot=%.6f）" % vec_dot(uu, vv))
    if n is None:
        nn = vec_unit(vec_cross(uu, vv), "n")
    else:
        nn = vec_unit(n, "n")
    residual = max(
        abs(vec_dot(uu, vv)),
        abs(vec_dot(uu, nn)),
        abs(vec_dot(vv, nn)),
    )
    if residual > 1e-3:
        raise SpatialError("FRAME_NOT_ORTHOGONAL", "u/v/n 不正交（最大点积 %.6f）" % residual)
    handed = vec_dot(vec_cross(uu, vv), nn)
    return {
        "schema": SCHEMA,
        "origin_mm": _round_vec(origin),
        "u": _round_vec(uu),
        "v": _round_vec(vv),
        "n": _round_vec(nn),
        "rightHanded": handed > 0.0,
        "handedness": "right" if handed > 0.0 else "left",
        "orthonormal": True,
        "source": source,
        "convention": convention,
    }


def frame_from_transform(mat16: Any, source: str = "sw_transform") -> dict[str, Any]:
    """SW 16 元变换 → Frame（mm）。

    与 `sw_com.sketch` 现有 `axes` 同一取法：前 9 个数按行存放 u/v/n，
    9..11 为平移（米）；平移 ×1000 得 mm。SW 的 ModelToSketchTransform
    方向命名的历史坑不在这里猜，输出以 `sketch` 回包 `axes` 实测约定为准。
    """
    if not isinstance(mat16, (list, tuple)) or len(mat16) < 12:
        raise SpatialError("BAD_TRANSFORM", "需要至少 12 个数的变换矩阵")
    data = [float(x) for x in mat16[:12]]
    origin = [data[9] * 1000.0, data[10] * 1000.0, data[11] * 1000.0]
    return make_frame(origin, data[0:3], data[3:6], data[6:9], source=source)


def frame_from_model_to_sketch(mat16: Any, source: str = "sw_model_to_sketch") -> dict[str, Any]:
    """SW `ISketch.ModelToSketchTransform` 16 元 → 草图在模型里的 Frame（mm）。

    与 `frame_from_transform` 不是同一个约定，不能混用：
      * `ModelToSketchTransform` 是 模型→草图：`p_sketch = A·p_model + t`；
        前 9 个数按列主序存 A，后 3 个数是平移 t（米）。
      * 草图局部轴（x/y/z）在模型里的方向是 Aᵀ 的列，也就是 A 的三行：
            u = row0(A) = (d0, d3, d6)
            v = row1(A) = (d1, d4, d7)
            n = row2(A) = (d2, d5, d8)
      * 草图原点在模型里是 `-Aᵀ·t`（mm）。
    与 `sw_com._sketch_frames` 的模型→草图解释一致（2026-12-22 实机复核）。
    """
    if not isinstance(mat16, (list, tuple)) or len(mat16) < 12:
        raise SpatialError("BAD_TRANSFORM", "需要至少 12 个数的变换矩阵")
    d = [float(x) for x in mat16[:12]]
    a = [
        [d[0], d[3], d[6]],
        [d[1], d[4], d[7]],
        [d[2], d[5], d[8]],
    ]
    t_mm = [d[9] * 1000.0, d[10] * 1000.0, d[11] * 1000.0]
    origin = [-sum(a[i][k] * t_mm[i] for i in range(3)) for k in range(3)]
    return make_frame(
        origin, a[0], a[1], a[2], source=source,
        convention="model_mm = origin_mm + a*u + b*v + c*n (from SW ModelToSketchTransform)",
    )


def pose_from_transform2(mat16: Any, source: str = "sw_assembly_transform2") -> dict[str, Any]:
    """SW `IComponent2.Transform2` 16 元 → 装配世界 Frame（mm）。

    `ops_assembly._raw_transform` 的既有约定：前 9 个数是**行主序** 3×3 旋转 R，
    列向量左乘；9..11 是平移（米），`p_assembly = R·p_local + t`。
    因此组件局部轴在装配里的方向是 R 的三列：
        u = col0(R) = (d0, d3, d6)
        v = col1(R) = (d1, d4, d7)
        n = col2(R) = (d2, d5, d8)
    装配坐标（mm）= origin_mm + a*u + b*v + c*n。
    """
    if not isinstance(mat16, (list, tuple)) or len(mat16) < 12:
        raise SpatialError("BAD_TRANSFORM", "需要至少 12 个数的变换矩阵")
    d = [float(x) for x in mat16[:12]]
    r = [
        [d[0], d[1], d[2]],
        [d[3], d[4], d[5]],
        [d[6], d[7], d[8]],
    ]
    origin = [d[9] * 1000.0, d[10] * 1000.0, d[11] * 1000.0]
    return make_frame(
        origin, [r[0][0], r[1][0], r[2][0]], [r[0][1], r[1][1], r[2][1]],
        [r[0][2], r[1][2], r[2][2]], source=source,
        convention="assembly_mm = origin_mm + a*u + b*v + c*n (SW Transform2 row-major)",
    )


def _frame_rot_matrix(frame: dict[str, Any]) -> list[list[float]]:
    return [[float(frame[key][i]) for key in ("u", "v", "n")] for i in range(3)]


def _mat3_mul_local(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def pose_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """两个 Frame/Pose 的相对变化：平移 mm + 旋转角/轴（用于位姿回读核对）。"""
    translation = [float(after["origin_mm"][i]) - float(before["origin_mm"][i]) for i in range(3)]
    rb = _frame_rot_matrix(before)
    ra = _frame_rot_matrix(after)
    rbt = [[rb[j][i] for j in range(3)] for i in range(3)]  # R_before^T
    rel = _mat3_mul_local(ra, rbt)
    trace = rel[0][0] + rel[1][1] + rel[2][2]
    cos_theta = max(-1.0, min(1.0, (trace - 1.0) / 2.0))
    raw = [rel[2][1] - rel[1][2], rel[0][2] - rel[2][0], rel[1][0] - rel[0][1]]
    # Frame 里的 u/v/n 对外保留 6 位小数，截断后不再严格正交；同姿态自比较时
    # R·R^T 可能略偏离 I，让 acos(trace) 算出 0.04° 级假旋转，但反对称部分仍为 0。
    # 因此角度用 atan2(sin, cos)，旋转轴直接按 raw 模长归一；sin≈0 且 cos>0 判无旋转。
    sin_theta = vec_norm(raw) / 2.0
    axis: list[float] | None = None
    if sin_theta > 1e-6:
        angle = degrees(atan2(sin_theta, cos_theta))
        axis = _round_vec([v / (2.0 * sin_theta) for v in raw])
    elif cos_theta < 0.0:
        angle = 180.0
    else:
        angle = 0.0
    return {
        "schema": SCHEMA,
        "translationMm": _round_vec(translation, 4),
        "translationDistanceMm": round(vec_norm(translation), 4),
        "rotationDeg": round(angle, 4),
        "rotationAxis": axis,
    }


def frame_from_axes(axes: Any, source: str = "sw_axes") -> dict[str, Any] | None:
    """把已有回包里的 `axes` 字典升级成标准 `spatialFrame`。"""
    if not isinstance(axes, dict):
        return None
    if not all(k in axes for k in ("origin_mm", "u", "v", "n")):
        return None
    try:
        return make_frame(axes["origin_mm"], axes["u"], axes["v"], axes["n"],
                          source=str(axes.get("source") or source))
    except SpatialError:
        return None


def direction_vector(spec: Any, frame: dict[str, Any] | None = None) -> list[float]:
    """方向描述 → 世界坐标单位矢量。

    spec=None 默认 +n（需要 frame；否则 +Z）。
    字符串：`+n/-n/+u/-u/+v/-v`（相对 frame）或 `+x/-x/+y/-y/+z/-z`（世界轴）。
    也接受 dict `{axis:"+n"}` / `{vector:[...]}` 与三元数组。
    """
    if spec is None:
        if frame is not None:
            return list(frame["n"])
        return [0.0, 0.0, 1.0]
    if isinstance(spec, dict):
        if spec.get("axis") is not None:
            return direction_vector(spec.get("axis"), frame)
        if spec.get("vector") is not None:
            return vec_unit(spec.get("vector"), "direction.vector")
        raise SpatialError("BAD_DIRECTION", "方向对象需要 axis 或 vector")
    if isinstance(spec, (list, tuple)):
        return vec_unit(list(spec), "direction")
    if not isinstance(spec, str):
        raise SpatialError("BAD_DIRECTION", "不支持的方向描述：%r" % (spec,))
    key = spec.strip().lower().replace(" ", "")
    aliases = {
        "normal": "+n", "n": "+n", "+n": "+n",
        "reverse": "-n", "reversed": "-n", "-n": "-n",
        "+u": "+u", "-u": "-u", "+v": "+v", "-v": "-v",
    }
    key = aliases.get(key, key)
    if key in _WORLD_AXES:
        return list(_WORLD_AXES[key])
    if key.startswith(("+", "-")) and key[1:] in _AXIS_KEYS:
        if frame is None:
            raise SpatialError("NO_FRAME", "方向 %r 相对 Frame，需要先提供 spatialFrame" % spec)
        sign = 1.0 if key[0] == "+" else -1.0
        return [sign * float(x) for x in frame[key[1:]]]
    raise SpatialError(
        "BAD_DIRECTION",
        "不认识的方向 %r（可用 +n/-n/+u/-u/+v/-v/+x/-x/+y/-y/+z/-z 或三元矢量）" % (spec,),
    )


def describe_direction(spec: Any, frame: dict[str, Any] | None = None) -> dict[str, Any]:
    """方向描述 → 可回读的结构（保留原描述、解析后矢量、是否相对 Frame）。"""
    vec = direction_vector(spec, frame)
    raw = "+n" if spec is None else spec
    relative = False
    if isinstance(spec, str):
        key = spec.strip().lower().replace(" ", "")
        key = {"normal": "+n", "n": "+n", "reverse": "-n", "reversed": "-n"}.get(key, key)
        relative = key.startswith(("+", "-")) and key[1:] in _AXIS_KEYS
    return {
        "request": raw,
        "vector": _round_vec(vec),
        "frameRelative": relative or spec is None,
        "resolvedIn": "frame" if (relative or spec is None) else "world",
    }


def direction_from_reverse(reverse: bool, frame: dict[str, Any] | None = None,
                           base_axis: str = "+n") -> dict[str, Any]:
    """把老布尔 reverse/flip 折算成方向。

    无 Frame 时不伪造世界矢量：`vector` 留 None，只声明相对草图法向
    (`resolvedIn="sketch_normal"`, `request="+n"/"-n"`)。
    """
    request = ("-" if reverse else "+") + base_axis.lstrip("+-")
    if frame is None:
        return {
            "request": request,
            "vector": None,
            "frameRelative": True,
            "resolvedIn": "sketch_normal",
        }
    base = direction_vector(base_axis, frame)
    vec = [-v for v in base] if reverse else base
    return {
        "request": request,
        "vector": _round_vec(vec),
        "frameRelative": True,
        "resolvedIn": "frame",
    }


def rotate_vector(vec: Any, axis: Any, angle_deg: float) -> list[float]:
    """绕单位轴右手旋转矢量（ Rodrigues，纯计算，用于位姿回读核对）。"""
    v = _finite_vec(vec, "vector")
    k = vec_unit(axis, "axis")
    rad = float(angle_deg) * 3.141592653589793 / 180.0
    # 用 math 的 sin/cos，避免依赖调用方精度
    from math import cos, sin
    c, s = cos(rad), sin(rad)
    dot = vec_dot(k, v)
    cross = vec_cross(k, v)
    return [round(v[i] * c + cross[i] * s + k[i] * dot * (1.0 - c), 6) for i in range(3)]


def resolve_linear_direction(spec: Any, frame: dict[str, Any] | None = None,
                             base_axis: str = "+n") -> dict[str, Any]:
    """把线性拉伸/切除的统一 direction 请求解析成老 `reverse` 布尔值。

    `base_axis` 是正方向参考轴（默认草图法向 +n）。方向矢量与参考轴垂直时
    无法判定朝哪边拉伸/切除，直接抛 `DIRECTION_IN_PLANE`，不替调用方猜。
    """
    vec = direction_vector(spec, frame)
    if frame is None:
        if isinstance(spec, str) and spec.strip().lower().replace(" ", "").lstrip("+-") in _AXIS_KEYS:
            raise SpatialError("NO_FRAME", "方向 %r 相对 Frame，需要先提供 spatialFrame" % (spec,))
        base = direction_vector(base_axis, None) if base_axis.lstrip("+-") in ("x", "y", "z") else [0.0, 0.0, 1.0]
    else:
        base = direction_vector(base_axis, frame)
    dot = vec_dot(vec, base)
    if abs(dot) < 1e-6:
        raise SpatialError(
            "DIRECTION_IN_PLANE",
            "方向 %r 与参考轴 %s 垂直（dot=%.6f），无法确定线性拉伸/切除朝向" % (spec, base_axis, dot),
        )
    desc = describe_direction(spec, frame)
    return {
        "schema": SCHEMA,
        "request": desc["request"],
        "vector": desc["vector"],
        "baseAxis": base_axis,
        "baseVector": _round_vec(base),
        "dot": round(dot, 6),
        "reverse": dot < 0.0,
        "frameRelative": desc["frameRelative"],
        "resolvedIn": desc["resolvedIn"],
    }


def apply_resolved_direction(report: dict[str, Any], resolved: dict[str, Any] | None) -> dict[str, Any]:
    """把统一 direction 请求并入 readback_direction 的 direction.requested。"""
    if resolved is None:
        return report
    req = dict(report["direction"]["requested"])
    req.update({
        "request": resolved["request"],
        "vector": resolved["vector"],
        "frameRelative": resolved["frameRelative"],
        "resolvedIn": resolved["resolvedIn"],
        "resolvedReverse": bool(resolved["reverse"]),
        "dot": resolved["dot"],
        "baseAxis": resolved["baseAxis"],
    })
    report = dict(report)
    report["direction"] = dict(report["direction"])
    report["direction"]["requested"] = req
    report["direction"]["source"] = "canonical_direction"
    return report


def compare_legacy_direction(requested_reverse: bool, actual_reverse: bool,
                             frame: dict[str, Any] | None = None,
                             base_axis: str = "+n",
                             verified: bool = False,
                             source: str = "write_arguments") -> dict[str, Any]:
    """老布尔参数 → 统一方向回执。

    只要实际写入的方向与请求方向相反，`directionFlipped=True`；旧调用方
    读 `reverse` 的行为不变，T30 调用方看 `direction` 即可发现静默反向。
    `verified=True` 只在确实从特征定义回读到方向时传，否则如实写 False。
    """
    req_flag = bool(requested_reverse)
    act_flag = bool(actual_reverse)
    flipped = req_flag != act_flag
    out = {
        "schema": SCHEMA,
        "direction": {
            "requested": direction_from_reverse(req_flag, frame, base_axis),
            "actual": direction_from_reverse(act_flag, frame, base_axis),
            "flipped": flipped,
            "reversed": flipped,
        },
        "directionFlipped": flipped,
        "directionVerified": bool(verified),
        "directionSource": source,
    }
    if frame is not None:
        out["spatialFrame"] = frame
    return out


def readback_direction(requested_reverse: bool, actual_reverse: bool,
                       readback_reverse: bool | None,
                       frame: dict[str, Any] | None = None,
                       base_axis: str = "+n",
                       source: str = "feature_definition") -> dict[str, Any]:
    """写后回读方向：特征定义能读就核对；读不到就保留写参方向但不冒充已核验。"""
    effective_rev = bool(readback_reverse) if readback_reverse is not None else bool(actual_reverse)
    out = compare_legacy_direction(
        requested_reverse, effective_rev, frame, base_axis,
        verified=readback_reverse is not None, source=source,
    )
    out["writeReverse"] = bool(actual_reverse)
    out["readbackReverse"] = None if readback_reverse is None else bool(readback_reverse)
    out["readbackConsistent"] = (
        None if readback_reverse is None else bool(actual_reverse) == bool(readback_reverse)
    )
    return out


# ---------------------------------------------------------------------------
# 草图预检：圆弧方向/扫角 + 轮廓闭合
# ---------------------------------------------------------------------------

def _pt2(raw: Any, name: str) -> list[float]:
    return _finite_vec(raw, name, 2)


def analyze_arc(from_pt: Any, through_pt: Any, to_pt: Any) -> dict[str, Any]:
    """三点圆弧解析：圆心/半径/方向（ccw/cw）/扫角/是否优弧。

    与 SW `CreateArc` 的 from→through→to 语义一一对应：through 落在
    逆时针 from→to 的弧上就是 ccw，否则 cw。退化（共线、重合）明确报错，
    调用方应在进入草图前拦住，不把坏图元丢给 SW。
    """
    a = _pt2(from_pt, "arc.from")
    b = _pt2(through_pt, "arc.through")
    c = _pt2(to_pt, "arc.to")
    d = 2.0 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
    if abs(d) < 1e-9:
        raise SpatialError(
            "ARC_DEGENERATE",
            "圆弧三点共线/重合，无法确定圆弧：from=%s through=%s to=%s" % (a, b, c),
        )
    a2 = a[0] * a[0] + a[1] * a[1]
    b2 = b[0] * b[0] + b[1] * b[1]
    c2 = c[0] * c[0] + c[1] * c[1]
    cx = (a2 * (b[1] - c[1]) + b2 * (c[1] - a[1]) + c2 * (a[1] - b[1])) / d
    cy = (a2 * (c[0] - b[0]) + b2 * (a[0] - c[0]) + c2 * (b[0] - a[0])) / d
    radius = hypot(a[0] - cx, a[1] - cy)
    if radius < 1e-9:
        raise SpatialError("ARC_DEGENERATE", "圆弧半径为 0")

    def ang(p: list[float]) -> float:
        return (degrees(atan2(p[1] - cy, p[0] - cx)) + 360.0) % 360.0

    start = ang(a)
    thru = ang(b)
    end = ang(c)
    ccw_thru = (thru - start) % 360.0
    ccw_end = (end - start) % 360.0
    if ccw_end < 1e-9:
        raise SpatialError("ARC_DEGENERATE", "圆弧起点与终点重合，应改用 circle 或给非零扫角")
    if ccw_thru < 1e-9 or ccw_thru > ccw_end + 1e-7:
        is_ccw = False
        sweep = 360.0 - ccw_end
    else:
        is_ccw = True
        sweep = ccw_end
    return {
        "center_mm": [round(cx, 6), round(cy, 6)],
        "radius_mm": round(radius, 6),
        "direction": "ccw" if is_ccw else "cw",
        "ccw": is_ccw,
        "sweepDeg": round(sweep, 6),
        "major": sweep > 180.0 + 1e-6,
        "startDeg": round(start, 6),
        "throughDeg": round(thru, 6),
        "endDeg": round(end, 6),
    }


def _point_key(raw: Any, tol_digits: int = 6) -> tuple[float, ...] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    try:
        return tuple(round(float(v), tol_digits) for v in raw[:2])
    except (TypeError, ValueError):
        return None


def precheck_entities(entities: Any) -> dict[str, Any]:
    """草图实体写前预检：参数合法性 + 圆弧方向/扫角 + 非构造轮廓闭合。

    - 圆弧三点退化直接进 `errors`（调用方据此阻断）；
    - `contour.closed` 只统计 line/arc/open polyline 等轮廓段；构造线
      (`centerline`/`construction`)、圆、矩形等自带闭合的图元不破坏判定；
    - 开放轮廓本身不是错（旋转薄壁/扫掠路径可以开放），所以不放进 errors，
      只如实报 `closed:false` 与断口坐标，由下游按用途决定。
    """
    if entities is None:
        entities = []
    if not isinstance(entities, (list, tuple)):
        raise SpatialError("BAD_ENTITIES", "entities 必须是数组")
    arcs: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    endpoints: list[tuple[tuple[float, ...], tuple[float, ...]]] = []
    closed_primitives = 0
    checked = 0
    for idx, raw in enumerate(entities):
        if not isinstance(raw, dict):
            errors.append("entities[%d] 不是对象" % idx)
            continue
        kind = str(raw.get("type", "")).strip().lower()
        checked += 1
        is_construction = kind == "centerline" or bool(raw.get("construction"))
        if kind == "arc" and not is_construction:
            try:
                info = analyze_arc(raw.get("from"), raw.get("through"), raw.get("to"))
                arcs.append({"index": idx, **info})
                a = _point_key(raw.get("from"))
                b = _point_key(raw.get("to"))
                if a is not None and b is not None:
                    endpoints.append((a, b))
            except SpatialError as exc:
                errors.append("entities[%d].arc: %s" % (idx, exc.message))
        elif kind == "line" and not is_construction:
            a = _point_key(raw.get("from"))
            b = _point_key(raw.get("to"))
            if a is None or b is None:
                errors.append("entities[%d].line 缺少 from/to" % idx)
            else:
                endpoints.append((a, b))
        elif kind == "polyline" and not is_construction:
            pts = raw.get("points") or []
            if not isinstance(pts, (list, tuple)) or len(pts) < 2:
                errors.append("entities[%d].polyline 至少要两个点" % idx)
                continue
            closed = bool(raw.get("closed", True))
            if closed:
                closed_primitives += 1
            else:
                for i in range(len(pts) - 1):
                    a = _point_key(pts[i])
                    b = _point_key(pts[i + 1])
                    if a is not None and b is not None:
                        endpoints.append((a, b))
        elif kind == "spline" and not is_construction:
            pts = raw.get("points") or []
            if len(pts) >= 2:
                a, b = _point_key(pts[0]), _point_key(pts[-1])
                if a is not None and b is not None:
                    if a == b:
                        closed_primitives += 1
                    else:
                        endpoints.append((a, b))
        elif kind in ("rectangle", "circle", "ellipse") and not is_construction:
            closed_primitives += 1

    # 端点配对：每个顶点度数应为偶数；未配对的点就是轮廓断口。
    degree: dict[tuple[float, ...], int] = {}
    for a, b in endpoints:
        degree[a] = degree.get(a, 0) + 1
        degree[b] = degree.get(b, 0) + 1
    open_points = [list(p) for p, n in degree.items() if n % 2 == 1]
    if endpoints:
        closed: bool | None = len(open_points) == 0
    elif closed_primitives:
        closed = True
    else:
        closed = None
    if closed is False:
        warnings.append("轮廓未闭合：发现 %d 个断口" % len(open_points))
    return {
        "schema": SCHEMA,
        "ok": not errors,
        "checked": checked,
        "arcCount": len(arcs),
        "arcs": arcs,
        "contour": {
            "closed": closed,
            "openEndpointCount": len(open_points),
            "openEndpoints": open_points[:12],
            "closedPrimitives": closed_primitives,
            "openSegments": len(endpoints),
        },
        "errors": errors,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 旋转轮廓写前预检：中心线侧别 / 跨轴
# ---------------------------------------------------------------------------

def _seg_xy(raw: Any) -> list[float] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    try:
        return [float(raw[0]), float(raw[1])]
    except (TypeError, ValueError):
        return None


def analyze_revolve_profile(profile_segments: Any, axis_start: Any, axis_end: Any,
                            tol_mm: float = 1e-6) -> dict[str, Any]:
    """绕单根中心线做旋转轮廓写前预检（草图局部 2D mm）。

    轮廓必须整体位于旋转轴同一侧，允许贴着轴（贴轴边/端点合法，例如圆柱
    的母线）；以下情况在进入 SW 前报错：
      * 某段两端跨到轴两侧；
      * 多段轮廓分布到轴两侧；
      * 圆/圆弧的整圆跨轴且未落在单侧（完整圆圆心到轴距离 < 半径）。
    只做 2D 侧别判定，不判断闭合/自交（闭合由 precheck_entities 负责）。
    """
    a = _seg_xy(axis_start)
    b = _seg_xy(axis_end)
    if a is None or b is None:
        raise SpatialError("REVOLVE_AXIS_DEGENERATE", "中心线端点缺失或不是二维坐标")
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = hypot(dx, dy)
    if length < 1e-9:
        raise SpatialError("REVOLVE_AXIS_DEGENERATE", "中心线长度为 0，不能作为旋转轴")
    ux, uy = dx / length, dy / length
    tol = max(float(tol_mm), 1e-9)

    def signed_offset(p: list[float]) -> float:
        return (p[0] - a[0]) * (-uy) + (p[1] - a[1]) * ux

    errors: list[str] = []
    warnings: list[str] = []
    segment_reports: list[dict[str, Any]] = []
    sides: set[str] = set()
    touches = False
    crosses = False
    min_dist: float | None = None
    max_dist: float | None = None
    analyzed = 0
    segments = profile_segments if isinstance(profile_segments, (list, tuple)) else []

    for idx, raw in enumerate(segments):
        if not isinstance(raw, dict):
            warnings.append("轮廓段 #%d 不是对象，已跳过" % idx)
            continue
        p1 = _seg_xy(raw.get("from"))
        p2 = _seg_xy(raw.get("to"))
        center = _seg_xy(raw.get("center"))
        radius_raw = raw.get("radius")
        radius = None
        if isinstance(radius_raw, (int, float)):
            radius = abs(float(radius_raw))

        # 整圆：没有两个不同端点，但有圆心 + 半径（或弧长换算半径）
        full_circle = False
        if center is not None:
            if radius is None and p1 is not None:
                radius = hypot(p1[0] - center[0], p1[1] - center[1])
            if radius is None and isinstance(raw.get("lengthMm"), (int, float)):
                length_mm = float(raw["lengthMm"])
                if length_mm > 0:
                    radius = length_mm / (2.0 * 3.141592653589793)
            same_end = (p1 is not None and p2 is not None
                        and hypot(p1[0] - p2[0], p1[1] - p2[1]) <= tol)
            if radius is not None and radius > tol and (p1 is None or p2 is None or same_end):
                full_circle = True

        if full_circle and center is not None and radius is not None:
            d = signed_offset(center)
            ad = abs(d)
            side = "onAxis" if ad <= tol else ("positive" if d > 0 else "negative")
            item: dict[str, Any] = {
                "index": idx, "kind": "circle", "centerOffsetMm": round(d, 6),
                "radiusMm": round(radius, 6), "side": side,
            }
            analyzed += 1
            lo = max(0.0, ad - radius)
            hi = ad + radius
            min_dist = lo if min_dist is None else min(min_dist, lo)
            max_dist = hi if max_dist is None else max(max_dist, hi)
            if ad < radius - tol:
                crosses = True
                errors.append(
                    "轮廓段 #%d（圆）跨过旋转轴：圆心距轴 %.4g mm < 半径 %.4g mm"
                    % (idx, ad, radius))
                item["side"] = "crossAxis"
            elif abs(ad - radius) <= tol:
                touches = True
                item["touchesAxis"] = True
            if item["side"] != "crossAxis":
                sides.add(item["side"])
            segment_reports.append(item)
            continue

        if p1 is None or p2 is None:
            warnings.append("轮廓段 #%d 缺少端点坐标，已跳过" % idx)
            continue
        s1, s2 = signed_offset(p1), signed_offset(p2)
        analyzed += 1
        dmin = min(abs(s1), abs(s2))
        dmax = max(abs(s1), abs(s2))
        min_dist = dmin if min_dist is None else min(min_dist, dmin)
        max_dist = dmax if max_dist is None else max(max_dist, dmax)
        item = {
            "index": idx,
            "fromOffsetMm": round(s1, 6),
            "toOffsetMm": round(s2, 6),
        }
        opposite = (s1 > tol and s2 < -tol) or (s1 < -tol and s2 > tol)
        if opposite:
            crosses = True
            item["side"] = "crossAxis"
            errors.append(
                "轮廓段 #%d 跨过旋转轴：起点偏移 %+.4g mm、终点偏移 %+.4g mm"
                % (idx, s1, s2))
        elif abs(s1) <= tol and abs(s2) <= tol:
            item["side"] = "onAxis"
            touches = True
            sides.add("onAxis")
        elif abs(s1) <= tol or abs(s2) <= tol:
            touches = True
            sign = s1 if abs(s1) > tol else s2
            item["side"] = "positive" if sign > 0 else "negative"
            item["touchesAxis"] = True
            sides.add(item["side"])
        else:
            item["side"] = "positive" if s1 > 0 else "negative"
            sides.add(item["side"])

        # 圆弧包围圆跨轴但两端同侧：不直接判死，提示人工确认
        if ("center" in raw and center is not None and radius is None
                and p1 is not None and "from" in raw):
            radius = hypot(p1[0] - center[0], p1[1] - center[1])
            if radius > tol and abs(signed_offset(center)) < radius - tol and not opposite:
                warnings.append(
                    "轮廓段 #%d（圆弧）包围圆跨轴但两端同侧，侧别需人工确认" % idx)
        segment_reports.append(item)

    positive = "positive" in sides
    negative = "negative" in sides
    both_sides = positive and negative
    if both_sides:
        crosses = True
        errors.append("轮廓同时分布在旋转轴两侧（正侧与负侧都有几何）")
    if analyzed == 0:
        return {
            "schema": SCHEMA,
            "ok": True,
            "available": False,
            "axis": {
                "start": _round_vec(a, 6), "end": _round_vec(b, 6),
                "direction": [round(ux, 6), round(uy, 6)], "lengthMm": round(length, 6),
            },
            "profile": {"segmentCount": len(segments), "analyzed": 0,
                        "side": None, "crossesAxis": False, "touchesAxis": False,
                        "minDistanceToAxisMm": None, "maxDistanceToAxisMm": None},
            "segments": [],
            "errors": [],
            "warnings": warnings + ["草图没有可分析的非构造轮廓段，跳过旋转轮廓侧别预检"],
        }
    if sides <= {"onAxis"} and not crosses:
        errors.append("轮廓全部落在旋转轴上，无法绕轴生成实体")
    all_sides = sides - {"onAxis"}
    if not all_sides:
        side_summary = "onAxis"
    elif len(all_sides) == 1:
        side_summary = next(iter(all_sides))
    else:
        side_summary = "bothSides"
    return {
        "schema": SCHEMA,
        "ok": not errors,
        "available": True,
        "axis": {
            "start": _round_vec(a, 6), "end": _round_vec(b, 6),
            "direction": [round(ux, 6), round(uy, 6)], "lengthMm": round(length, 6),
        },
        "profile": {
            "segmentCount": len(segments),
            "analyzed": analyzed,
            "side": side_summary,
            "crossesAxis": crosses,
            "touchesAxis": touches,
            "minDistanceToAxisMm": None if min_dist is None else round(min_dist, 6),
            "maxDistanceToAxisMm": None if max_dist is None else round(max_dist, 6),
        },
        "segments": segment_reports,
        "errors": errors,
        "warnings": warnings,
    }


def precheck_revolve(profile_segments: Any, centerlines: Any,
                     tol_mm: float = 1e-6) -> dict[str, Any]:
    """草图旋转预检入口：从候选中心线里逐条验证轮廓侧别。

    单中心线：直接给出侧别报告；多中心线：任一中心线通过即 ok（并记录
    axisIndex/axisCount），全部失败才阻断，避免把可用草图误杀。
    """
    cls = centerlines if isinstance(centerlines, (list, tuple)) else []
    valid: list[tuple[int, list[float], list[float]]] = []
    for idx, cl in enumerate(cls):
        if not isinstance(cl, dict):
            continue
        a = _seg_xy(cl.get("from"))
        b = _seg_xy(cl.get("to"))
        if a is not None and b is not None and hypot(b[0] - a[0], b[1] - a[1]) > 1e-9:
            valid.append((idx, a, b))
    if not valid:
        return {
            "schema": SCHEMA, "ok": True, "available": False,
            "axisCount": 0, "errors": [],
            "warnings": ["草图中未找到可用中心线（构造线段），跳过旋转轮廓侧别预检"],
        }
    reports = []
    for axis_idx, a, b in valid:
        try:
            rep = analyze_revolve_profile(profile_segments, a, b, tol_mm=tol_mm)
        except SpatialError as exc:
            rep = {
                "schema": SCHEMA, "ok": False, "available": False,
                "axis": {"start": a, "end": b},
                "profile": {"segmentCount": len(profile_segments or []), "analyzed": 0,
                            "side": None, "crossesAxis": False, "touchesAxis": False,
                            "minDistanceToAxisMm": None, "maxDistanceToAxisMm": None},
                "segments": [],
                "errors": ["%s：%s" % (exc.code, exc.message)], "warnings": [],
            }
        rep = dict(rep)
        rep["axisCount"] = len(valid)
        rep["axisIndex"] = axis_idx
        reports.append(rep)
    passing = [r for r in reports if r.get("ok")]
    if passing:
        chosen = dict(passing[0])
        if len(valid) > 1:
            chosen["warnings"] = list(chosen.get("warnings") or []) + [
                "发现 %d 条中心线，按第 %d 条预检通过" % (len(valid), chosen["axisIndex"])]
        return chosen
    first = dict(reports[0])
    first["ok"] = False
    first["errors"] = [
        "第 %d 条中心线：%s" % (r.get("axisIndex"), "；".join(r.get("errors") or ["预检失败"]))
        for r in reports
    ]
    first["axisResults"] = reports
    return first