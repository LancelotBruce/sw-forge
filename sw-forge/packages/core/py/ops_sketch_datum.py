# -*- coding: utf-8 -*-
"""基准、草图与参考几何 op：dimension / plane / axis / sketch_face / ref_geometry / sketch_lengths。

从 ops_doc.py 按职责拆出；对外 op 名与参数保持不变。
"""

import sw_com
from sw_forge_runtime import _need, _sw, _target_doc
from doc_helpers import make_op_registry

OPS, op = make_op_registry()

# 2026-12-31（FloW 实战）：SW 标准基准面固定约定，随 plane 回包回显，避免把
# front/top 的投影面猜反（本机实测 top=XZ/+Y、front=XY/+Z、right=YZ/+X）。
STANDARD_PLANE_AXES = {
    "front": {"plane": "XY", "normal": [0.0, 0.0, 1.0], "inPlane": ["X", "Y"]},
    "top": {"plane": "XZ", "normal": [0.0, 1.0, 0.0], "inPlane": ["X", "Z"]},
    "right": {"plane": "YZ", "normal": [1.0, 0.0, 0.0], "inPlane": ["Y", "Z"]},
}
PLANE_CONVENTION_NOTE = (
    "SW 标准基准面约定：front=XY（法向 +Z）、top=XZ（法向 +Y）、right=YZ（法向 +X）；"
    "偏移/旋转后的基准面以回包 axes 里的实测 u/v/n 为准"
)


@op
def dimension(args):
    """2.2 尺寸：AutoDimension2 基准线法标注 + 回读 + 净间距核对（可 annotate=false 纯读）。"""
    doc = _target_doc(_sw(args), args)
    seg_a = _need(args, "seg_a")
    seg_b = _need(args, "seg_b")
    expect = args.get("expect_mm")
    return sw_com.dimension(
        doc, seg_a, seg_b,
        expect_mm=float(expect) if expect is not None else None,
        annotate=bool(args.get("annotate", True)),
        sketch=str(args.get("sketch") or "").strip() or None,
    )

def _plane_create(args):
    """基准面。四种模式：
    创建后查重：若与已有基准面坐标系重合，回滚新面并复用已有面（回包 reused:true）。

    ── 偏移模式（默认）────────────────────────────────────────────
    在标准基准面上偏移出一个平行新基准面。
    用途：loft 的两张轮廓必须不共面，但只有 front/top/right 三个标准面时，
    第二张轮廓没地方画。先在 front 前 offset 50 mm 建一张面，再 `sketch(on="基准面1")`。

    ── 角度模式（给 axis + angle_deg）──────────────────────────────
    绕一条基准轴把基准面转到任意方位——**"任意位置和角度新建草图"就靠它**。
    参数：on（基础基准面，默认 top）、axis（基准轴名，如 基准轴1）、
    angle_deg（绕轴角度，可为负）、flip（取反）。
    典型用法：`{"op":"plane","on":"top","axis":"基准轴1","angle_deg":30}`
    → 得到法向 (0.5,0.866,0) 的面，在其上画轴对齐矩形即可斜切 60° 键槽。
    回包带 `axes`（面内 u/v 与法向 n，从 RefPlane.Transform 实读）。

    ── 多参考模式（给 refs）────────────────────────────────────────
    对应 SW 对话框的第一/二/三参考，约束可选 parallel/perpendicular/coincident/
    distance/angle/tangent/project/**midplane**。**中点面就靠这条**：
    `{"refs":[{"on":"front","constraint":"midplane"},{"on":"基准面1","constraint":"coincident"}]}`
    （两个参考的 mark 自动按 0/1 错开；中点面要求两张参考面严格平行）。

    ── 垂直曲线模式（给 curve + point）──────────────────────────────
    过曲线上一点、垂直于该曲线——弹簧/螺纹的轮廓面。扫掠吃曲线时轮廓面不垂直，
    SW 会把轮廓投影到法平面，体积按 cosθ 缩水（实测 626.57 vs 理论 3997.53）；
    换成这张面后同一套轮廓 V=2248.45 / 理论 2248.61。
    参数：curve（曲线特征名，螺旋线这类）、point（曲线上一点，mm）；
    `flip` 在这条路上无效。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    # 中点面 / 平行过点 / 相切过点：三条都按几何算（x·n=c 求差值），只走最稳的 8=Distance。
    mid = args.get("mid")
    if isinstance(mid, list) and len(mid) == 2:
        return sw_com.ref_plane_midplane(doc, mid[0], mid[1])
    tangent_to = args.get("tangent_to")
    parallel_to = args.get("parallel_to")
    if tangent_to or parallel_to:
        base = tangent_to or parallel_to
        if not isinstance(base, dict):
            base = {"on": str(base)}
        pt = args.get("through_mm") or args.get("at_mm") or args.get("point")
        return sw_com.ref_plane_through(
            doc, base, pt, mode=("tangent" if tangent_to else "parallel"))
    refs = args.get("refs")
    if isinstance(refs, list) and len(refs) == 2:
        kinds = [str(r.get("constraint") or "").strip().lower() for r in refs if isinstance(r, dict)]
        if len(kinds) == 2 and all(k in ("midplane", "mid", "中点", "两侧对称") for k in kinds):
            return sw_com.ref_plane_midplane(doc, refs[0], refs[1])
        # 垂直：靠"绕轴转 90°"实现（SW 的 2=Perpendicular 约束槽在 SW2024 上实测总退化成
        # 与第一参考重合的面，详见 sw_com.ref_plane_multi 备注）。
        if (kinds and kinds[0] in ("perpendicular", "垂直")
                and isinstance(refs[1], dict) and refs[1].get("axis")):
            return sw_com.ref_plane_angle(
                doc,
                on=str(refs[0].get("on") or "top"),
                axis=str(refs[1]["axis"]),
                angle_deg=90.0,
                flip=bool(refs[1].get("flip", False)),
            )
    if isinstance(refs, list) and refs:
        return sw_com.ref_plane_multi(doc, refs, flip=bool(args.get("flip", False)))
    curve = str(args.get("curve") or "").strip()
    if curve:
        return sw_com.plane_on_curve(doc, curve=curve, point_mm=args.get("point"))
    axis = str(args.get("axis") or "").strip()
    angle_raw = args.get("angle_deg", args.get("angle"))
    if axis and angle_raw is not None:
        return sw_com.ref_plane_angle(
            doc,
            on=str(args.get("on") or "top"),
            axis=axis,
            angle_deg=float(angle_raw),
            flip=bool(args.get("flip", False)),
        )
    distance = args.get("distance_mm", args.get("distance", 50.0))
    return sw_com.ref_plane(
        doc,
        on=str(args.get("on") or "front"),
        distance_mm=float(distance),
        flip=bool(args.get("flip", False)),
    )


@op
def plane(args):
    """基准面。四种模式：

    创建后查重：若与已有基准面坐标系重合，回滚新面并复用已有面（回包 reused:true）。
    回包附 standardPlaneAxes（front=XY/+Z、top=XZ/+Y、right=YZ/+X）与 coordinateConvention 说明。
    """
    doc = _target_doc(_sw(args), args)
    result = _plane_create(args)
    try:
        result = sw_com.reuse_coplanar_plane(doc, result)
    except Exception as exc:  # noqa: BLE001
        if isinstance(result, dict):
            result["reuseCheckError"] = "%s: %s" % (type(exc).__name__, exc)
    if isinstance(result, dict):
        result.setdefault("standardPlaneAxes", STANDARD_PLANE_AXES)
        result.setdefault("coordinateConvention", PLANE_CONVENTION_NOTE)
    return result


plane.__doc__ = _plane_create.__doc__


@op
def axis(args):
    """建基准轴：两个基准面求交（默认 上视 × 右视 → 沿 +Z 的 基准轴1）。

    配套 `plane` 的角度模式用：
      axis  →  `{"op":"plane","on":"top","axis":"基准轴1","angle_deg":169.4}`
    得到法向沿 ±Y 的竖直面（面内含半径方向与 Z 轴），在其上画楔形轮廓即可
    沿径向-轴向平面斜切。

    为什么不走"垂直于曲线的基准面"：那条路上桥建出来的是 **3D 草图**，
    而 `cut`/`extrude` 不接受 3D 草图当轮廓，表现为 `FeatureCut4` 四次全
    `COM_NULL`（不是轮廓画错，是草图类型不对）。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    return sw_com.insert_axis(doc, refs=args.get("refs"))

@op
def sketch_face(args):
    """在实体面上画草图（0.5.0 新增，对应补齐清单 2.1）。

    与 sw_forge_build 的 sketch 步骤不同：那个只能在 front/top/right 三个基准面上
    画，这个能在任意实体面上画——孔位、筋位、回转面都靠它。

    坐标转换用 ISketch.ModelToSketchTransform（行主序旋转+平移），SW 草图 API 只收
    草图局部坐标，不转换的话 top 面上 [x,0,z] 的点会全挤成一条线、草图被 SW 静默丢弃。

    coords（2026-12-28）：
      auto（默认） 2 元点按草图局部 [u,v]；3 元点按模型 [x,y,z] mm（写前校平面）
      local        所有点按草图局部 [u,v]/[u,v,0]，原样落草图
      model        所有点必须是 3 元模型坐标 [x,y,z] mm，写前校落在该实体面内
    回包同给 coords_mode、coordinate_map（每点的 input / sketch_local_mm / model_mm）；
    spatialFrame.origin_mm 是实际草图原点，面心另见 face_center_mm / face_frame.origin_mm。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    point = args.get("face_point_mm")
    normal = args.get("face_normal")
    if point is not None:
        sw_com._point(point)  # 只校验格式（_point 会换成米，这里要的是 mm 原值）
    if normal is not None:
        sw_com._point(normal)
    return sw_com.sketch_on_face(
        doc,
        point_mm=point,
        normal=normal,
        entities=args.get("entities") or [],
        constraints=args.get("constraints") or None,
        dimensions=args.get("dimensions") or None,
        coords=args.get("coords"),
    )
    # 2027-01-01 已进行优化 fp=b2e264e6

@op
def ref_geometry(args):
    """读/写参考几何显示开关：planes/sketches/origins/axes/curves/temp_axes。

    action=status（默认）只回当前值；hide/show 按 kinds 批量设置；
    action=set 时可用 planes=true/false 这类显式键。capture 会临时隐藏并自动还原，
    本 op 用于手动查看或在异常中断后恢复显示。
    """
    sw = _sw(args)
    action = str(args.get("action") or "status").strip().lower()
    kinds = args.get("kinds")
    if isinstance(kinds, str):
        kinds = [k.strip() for k in kinds.replace("，", ",").split(",") if k.strip()]
    if not kinds:
        kinds = list(sw_com.VIEW_PREF_TOGGLES.keys())

    result = {"action": action, "toggles": {}}
    if action == "status":
        for key in kinds:
            if key in sw_com.VIEW_PREF_TOGGLES:
                result["toggles"][key] = sw_com.view_display_toggle(sw, key)
        return result

    if action in ("hide", "show", "set"):
        want = {}
        for key in kinds:
            if key not in sw_com.VIEW_PREF_TOGGLES:
                continue
            if action == "hide":
                want[key] = False
            elif action == "show":
                want[key] = True
            elif key in args:
                want[key] = bool(args[key])
        result["changed"] = sw_com.set_ref_geometry(sw, want)
        try:
            doc = _target_doc(sw, args)
            sw_com._value(doc, "GraphicsRedraw2")
        except Exception:  # noqa: BLE001
            pass
        return result

    raise sw_com.SwError("BAD_REQUEST：action 只支持 status/hide/show/set")

@op
def sketch_lengths(args):
    """枚举草图段长求和（mm），用于扫描路径展开长度自检。

    可传 name（或 sketch）只看某一个草图；不传则列出全部 2D/3D 草图。
    扫描件的展开长度≈路径草图各段之和（直线+圆弧），可与体积/截面积反推值核对。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    name = str(args.get("name") or args.get("sketch") or "").strip()
    items = sw_com.sketch_lengths(doc, name)
    total = sum(i["length_mm"] for i in items if i.get("length_mm") is not None)
    return {
        "op": "sketch_lengths",
        "doc": sw_com.doc_title(doc),
        "sketches": items,
        "total_mm": round(total, 4),
    }
