# -*- coding: utf-8 -*-
"""工程图派生视图写前校验（T28：局部放大比例 + 剖切端点落在父视图内）。

来源：`solidworks-automation-skill` `scripts/sw_drawing_views.py`（#102）的三条校验。
我方只吸收前两条**写前**校验（只看入参与视图回读值，不写 COM）：

  1. 局部放大视图比例必须**严格大于**父视图比例，否则拒绝；
  2. 剖切线端点必须落在父视图 outline 内，最多外延 4 mm。

第 3 条（建后 `ForceRebuild3` 再回读 parentName／切线／局部圆／位置）需要真实工程图，
本模块**不含**；按 `optimization-list` T28 口径记为未实机验证项。

口径：
  · 纯函数、零 COM。不 import 任何 sw_* 模块。
  · 剖视那条的坐标换算有两条路，按可靠性：
      1) 给 `model_center_mm`（模型 bbox 中心）→ 图纸点 = Position + (模型点 − 中心) × scale，
         这是**精确**解：实测视图 Position 就是模型 bbox 中心的图纸落点，视图 outline 中心 == Position；
      2) 没给 → 只算旧近似 Position + 模型点 × scale 供人看，**不参与越界判定**，
         回 `unknown` + `SECTION_GATE_APPROX` 放行（不冒充通过）。原因是实机证明模型坐标原点并不在 Position 上
         （合法剖切被误判越界 5.10 mm）；`GetSketch().ModelToSketchTransform` 那条也不通——
         它的平移量是 −Position，映射到草图局部系而非图纸系。
  · 比例那条是硬规则（SolidWorks 自身也要求局部放大比例大于父视图），默认 `fail`。
  · 父视图比例/outline 读不到时判 `unknown`：不冒充通过，也不硬拦，交给调用方告警。
"""

MODES = ("off", "warn", "fail")

# 失败码
DETAIL_SCALE_UNREADABLE = "VIEW_SCALE_UNREADABLE"
DETAIL_SCALE_NOT_GREATER = "DETAIL_SCALE_NOT_GREATER"
SECTION_OUTSIDE = "SECTION_OUTSIDE_PARENT_VIEW"
SECTION_UNREADABLE = "VIEW_OUTLINE_UNREADABLE"
SECTION_GATE_APPROX = "SECTION_GATE_APPROX_NO_CENTER"

# 剖切端点允许外延（mm），来自 #102 的实测口径
DEFAULT_OUTLINE_MARGIN_MM = 4.0
# 比例比较容差（比例是浮点，1:2 之类换算后会有尾差）
DEFAULT_SCALE_TOLERANCE = 1e-6

_ALIASES = {
    "off": "off", "none": "off", "skip": "off", "disabled": "off",
    "false": "off", "0": "off",
    "warn": "warn", "warning": "warn", "true": "warn", "1": "warn", "auto": "warn",
    "fail": "fail", "strict": "fail", "error": "fail", "on": "fail",
}


def normalize_mode(raw, default="warn"):
    """把 gate 参数收敛成 off/warn/fail。None/空串取 default，非法值抛 ValueError。"""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return "warn" if raw else "off"
    text = str(raw).strip().lower()
    if not text:
        return default
    if text not in _ALIASES:
        raise ValueError(
            "gate 只能用 off/warn/fail（也认 warning/strict/false/true 等别名），收到 %r" % raw)
    return _ALIASES[text]


def _num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # 排除 NaN


def _num3(value):
    """收成 2 或 3 个浮点的列表；不合法返回 None。"""
    if value is None:
        return None
    try:
        seq = [float(x) for x in value]
    except (TypeError, ValueError):
        return None
    if len(seq) not in (2, 3):
        return None
    if len(seq) == 2:
        seq.append(0.0)
    return seq


def _result(mode, status, code="", detail="", advice="", **extra):
    out = {
        "mode": mode,
        "status": status,
        "ok": status == "pass",
        "code": code,
        "detail": detail,
        "advice": advice,
    }
    out.update(extra)
    return out


def check_detail_scale(requested_scale, parent_scale, mode="fail",
                       tolerance=DEFAULT_SCALE_TOLERANCE):
    """局部放大视图比例必须严格大于父视图比例。

    requested_scale：本次请求的放大比例（如 2.0）；
    parent_scale：父视图的 ScaleDecimal（1.0=1:1，0.5=1:2）。
    """
    mode = normalize_mode(mode, default="fail")
    req = _num(requested_scale)
    par = _num(parent_scale)
    info = {"requestedScale": req, "parentScale": par}
    if mode == "off":
        return _result(mode, "pass", "", "已关闭局部放大比例校验", **info)
    if req is None or req <= 0:
        return _result(mode, "fail", "BAD_REQUEST",
                       "请求比例必须 > 0（收到 %r）" % (requested_scale,),
                       "改传正数比例，如 scale=2 表示 2:1", **info)
    if par is None or par <= 0:
        return _result(mode, "unknown", DETAIL_SCALE_UNREADABLE,
                       "读不到父视图比例（ScaleDecimal=%r），无法判断局部放大是否真的放大"
                       % (parent_scale,),
                       "确认父视图未损坏；需要严格把关时先 inspect 看 view.scale",
                       **info)
    info["ratio"] = round(req / par, 4)
    if req > par + tolerance:
        return _result(mode, "pass", "",
                       "局部放大 %.4g > 父视图 %.4g（放大约 %.2f 倍）" % (req, par, req / par),
                       **info)
    return _result(mode, "fail", DETAIL_SCALE_NOT_GREATER,
                   "局部放大比例 %.4g 必须严格大于父视图比例 %.4g，否则局部视图不会真的放大"
                   % (req, par),
                   "把 scale 调到大于 %.4g（常用 2×/4×），或先改父视图比例再放大" % par,
                   **info)


def transform_from_array_data(transform):
    """把 `IMathTransform.ArrayData`（16 元）收成可用的浮点表；不合法返回 None。

    SolidWorks 布局：[0..8] 3×3 旋转（列主序，`transform[3*axis + index]` 是第 axis
    轴在第 index 方向的分量）、[9..11] 平移（**米**）、[12] 缩放，其余不用。
    """
    try:
        seq = [float(x) for x in (transform or [])]
    except (TypeError, ValueError):
        return None
    return seq if len(seq) >= 13 else None


def map_point_mm(point_mm, transform):
    """模型点（mm）→ 图纸点（mm）：p' = (R·p_m · scale + T) × 1000。失败返回 None。

    与 `solidworks-automation-skill` `scripts/sw_drawing_views.py` 的 `_mapped_point`
    同语义：入参模型坐标是毫米，先除以 1000 进米制再套变换，出来乘回毫米。
    """
    m = transform_from_array_data(transform)
    if m is None:
        return None
    try:
        x = float(point_mm[0]) / 1000.0
        y = float(point_mm[1]) / 1000.0
        z = (float(point_mm[2]) / 1000.0) if len(point_mm) > 2 else 0.0
    except (TypeError, ValueError, IndexError):
        return None
    out = []
    for index in range(3):
        total = 0.0
        for axis, value in enumerate((x, y, z)):
            total += value * m[3 * axis + index]
        out.append((total * m[12] + m[9 + index]) * 1000.0)
    return out


def _line_points(line_mm):
    """把 [[x1,y1],[x2,y2]] 或 [x1,y1,x2,y2] 归一成 ((x1,y1),(x2,y2))；不合法返回 None。"""
    if line_mm is None:
        return None
    try:
        seq = list(line_mm)
    except TypeError:
        return None
    if len(seq) == 2:
        try:
            p1 = (float(seq[0][0]), float(seq[0][1]))
            p2 = (float(seq[1][0]), float(seq[1][1]))
        except (TypeError, ValueError, IndexError):
            return None
        return p1, p2
    if len(seq) >= 4:
        try:
            return (float(seq[0]), float(seq[1])), (float(seq[2]), float(seq[3]))
        except (TypeError, ValueError):
            return None
    return None


def check_section_inside(line_mm, view, mode="warn", margin_mm=DEFAULT_OUTLINE_MARGIN_MM,
                         model_center_mm=None, transform=None):
    """剖切线两端是否落在父视图 outline 内（允许外延 margin_mm）。

    view：`sw_com._drawing_views()` 的单项，需要 name/outlineMm/positionMm/scale。
    model_center_mm：模型 bbox 中心（mm，2 或 3 元）。给了就是精确判定。
      剖切线是 2D 且不知道对应哪两个模型轴，故 (x,y)/(x,z)/(y,z) 三对都算，取越界最小者，
      回包 `axes` 说明最后用了哪两个轴。
    transform：父视图 `GetSketch().ModelToSketchTransform.ArrayData`（16 元）。
      实机证明它的平移量是 −Position、映射到草图局部系而非图纸系，**不参与判定**；
      传进来只记 `transformSeen` 便于诊断。
    """
    mode = normalize_mode(mode, default="warn")
    margin = _num(margin_mm)
    if margin is None or margin < 0:
        margin = DEFAULT_OUTLINE_MARGIN_MM
    view = view or {}
    name = str(view.get("name") or "")
    points = _line_points(line_mm)
    info = {"view": name, "marginMm": margin, "lineMm": None, "paperMm": None,
            "transformSeen": bool(transform)}
    if points:
        info["lineMm"] = [list(points[0]), list(points[1])]
    if mode == "off":
        return _result(mode, "pass", "", "已关闭剖切端点范围校验", **info)
    if points is None:
        return _result(mode, "fail", "BAD_REQUEST",
                       "剖切线端点格式不对（要 [[x1,y1],[x2,y2]] 或 [x1,y1,x2,y2]）",
                       "坐标是父视图的模型坐标（mm）", **info)

    outline = view.get("outlineMm") or []
    position = view.get("positionMm") or []
    scale = _num(view.get("scale"))
    if len(outline) < 4 or len(position) < 2 or scale is None or scale <= 0:
        missing = []
        if len(outline) < 4:
            missing.append("outlineMm")
        if len(position) < 2:
            missing.append("positionMm")
        if scale is None or scale <= 0:
            missing.append("scale")
        return _result(mode, "unknown", SECTION_UNREADABLE,
                       "读不到父视图 %s，无法判断剖切线是否越界" % "、".join(missing),
                       "先确认父视图存在且未损坏；需要时用 view 回读该视图 outline",
                       **info)
    try:
        ox1, oy1, ox2, oy2 = (float(outline[i]) * 1.0 for i in range(4))
        vx, vy = float(position[0]), float(position[1])
    except (TypeError, ValueError):
        return _result(mode, "unknown", SECTION_UNREADABLE,
                       "父视图 outline/position 含非数值，无法换算", "", **info)
    # outline 可能是 (x1<x2, y1<y2) 也可能反过来，先归正
    left, right = min(ox1, ox2), max(ox1, ox2)
    bottom, top = min(oy1, oy2), max(oy1, oy2)

    # 换算策略（按可靠性排序）：
    # 1) 给了模型 bbox 中心 → 图纸点 = Position + (模型点 - 中心) × scale；
    #    Position 实测就是"模型 bbox 中心在图纸上的落点"（视图 outline 中心 == Position），
    #    这是精确解。剖切线是 2D，不知道对应哪两个模型轴，故三对轴都算，取越界最小者。
    # 2) 都没有 → 旧近似 Position + 模型点 × scale 只用来**提示**，不参与判定：
    #    实机证明模型坐标原点并不落在 Position 上，用它判越界会把合法剖切误判成越界
    #    （实测 5.10 mm，矩阵路径同样不通：ModelToSketchTransform 的平移量是 −Position，
    #    映射到的是草图局部系而不是图纸系）。
    center = _num3(model_center_mm)
    info["mapping"] = "exact" if center else "approx-note-only"
    info["modelCenterMm"] = [round(v, 3) for v in center] if center else None

    def _paper_of(pairs, cx, cy):
        out_pts, over_worst, over_pt = [], 0.0, None
        for (mx, my) in points:
            px = vx + (mx - cx) * scale
            py = vy + (my - cy) * scale
            out_pts.append([round(px, 3), round(py, 3)])
            over = max(0.0, max(left - px, px - right, bottom - py, py - top))
            if over > over_worst:
                over_worst, over_pt = over, [round(px, 3), round(py, 3)]
        return out_pts, over_worst, over_pt

    if center:
        c = [center[0], center[1], center[2] if len(center) > 2 else 0.0]
        best = None
        for ia, ib in ((0, 1), (0, 2), (1, 2)):
            pts, over_w, over_p = _paper_of(points, c[ia], c[ib])
            if best is None or over_w < best[1]:
                best = (pts, over_w, over_p, (ia, ib))
        paper, worst, worst_point, (ia, ib) = best
        info["axes"] = ["xyz"[ia], "xyz"[ib]]
        info["method"] = "model_center"
    else:
        paper = []
        for (mx, my) in points:
            paper.append([round(vx + mx * scale, 3), round(vy + my * scale, 3)])
        worst, worst_point = 0.0, None
        info["method"] = "position_plus_scale_approx"
    info["paperMm"] = paper
    info["viewBoxMm"] = [round(left, 3), round(bottom, 3), round(right, 3), round(top, 3)]
    info["maxOverMm"] = round(worst, 3)
    if not center:
        return _result(mode, "unknown", SECTION_GATE_APPROX,
                       "没拿到模型 bbox 中心，剖切越界判定跳过（只给近似落点）："
                       "近似式以视图 Position 当模型原点，会误判；要真正拦越界请传 centerMm",
                       "传 modelCenterMm（模型 bbox 中心，mm，可从 inspect 的 bbox 取），"
                       "或换 outlineGate=\"off\" 显式关闭",
                       **info)
    if worst <= margin + 1e-9:
        note = "剖切线两端都在父视图 %s 范围内" % (name or "?")
        if worst > 0:
            note += "（外延 %.2f mm，在 %.1f mm 容差内）" % (worst, margin)
        return _result(mode, "pass", "", note, **info)
    info["overPointMm"] = worst_point
    detail = ("剖切线端点越出父视图 %s outline %.2f mm，超过允许外延 %.1f mm"
              % (name or "?", worst, margin))
    advice = ("把剖切端点收回视图轮廓内，或换投影方向/比例让目标落在父视图上；"
              "确认父视图确实覆盖剖切区域")
    status = "fail" if mode == "fail" else "warn"
    return _result(mode, status, SECTION_OUTSIDE, detail, advice, **info)
