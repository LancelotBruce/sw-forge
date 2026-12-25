"""SolidWorks 显示开关、参考几何显示与剖面视图（sw_com 拆分模块）。"""
from __future__ import annotations

import atexit
import contextlib
import difflib
import json
import math
import os
import paths
import re
import spatial
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

try:  # pywin32 缺失时留给 _require_win32com 报可读的错
    import pythoncom
    import win32com.client
    from win32com.client import VARIANT
except Exception:  # noqa: BLE001
    pythoncom = None  # type: ignore[assignment]
    VARIANT = None  # type: ignore[assignment]

from sw_core import (
    MM,
    SwError,
    _clear_selection,
    _require_part_or_assembly,
    _value,
)
from sw_document import (
    is_dirty,
)
from sw_datum import (
    _pick_plane,
    select_plane,
)

VIEW_PREF_TOGGLES = {
    "axes": 4,
    "planes": 5,
    "origins": 6,
    "temp_axes": 7,
    "curves": 195,
    "sketches": 196,
}


def view_display_toggle(app, key: str, value: bool | None = None) -> bool:
    """读/写全局参考几何显示开关。value=None 只读；否则写入并回读。"""
    if key not in VIEW_PREF_TOGGLES:
        raise SwError(f"未知显示开关 {key!r}，可选：{sorted(VIEW_PREF_TOGGLES)}")
    pref = VIEW_PREF_TOGGLES[key]
    if value is None:
        return bool(_value(app, "GetUserPreferenceToggle", pref))
    _value(app, "SetUserPreferenceToggle", pref, bool(value))
    return bool(_value(app, "GetUserPreferenceToggle", pref))


def set_ref_geometry(app, hide: dict | None = None) -> dict[str, dict]:
    """批量设置参考几何显隐。hide={key: True隐藏/False显示}，返回每键 before/after。"""
    out: dict[str, dict] = {}
    for key, want in (hide or {}).items():
        if key not in VIEW_PREF_TOGGLES:
            continue
        before = view_display_toggle(app, key)
        after = view_display_toggle(app, key, bool(want)) if want is not None else before
        out[key] = {"before": before, "after": after}
    return out


def set_ref_geometry_doc(doc, hide: dict | None = None) -> dict[str, dict]:
    """文档级参考几何显示开关（和 app 级是**两套**）。

    2026-12-14 实测：全局 `app.GetUserPreferenceToggle(planes=5)` 已是 False，
    但同一文档 `doc.GetUserPreferenceToggle(5)` 仍是 True —— 只关全局的话
    `基准面1`/`基准轴1` 连名字一起留在截图上（手轮-键槽的等轴测图就是这样）。
    文档级写 False 立刻生效，且不改模型几何。
    """
    out: dict[str, dict] = {}
    for key, want in (hide or {}).items():
        if key not in VIEW_PREF_TOGGLES:
            continue
        pref = VIEW_PREF_TOGGLES[key]
        try:
            before = bool(_value(doc, "GetUserPreferenceToggle", pref))
        except Exception:  # noqa: BLE001
            continue
        try:
            _value(doc, "SetUserPreferenceToggle", pref, bool(want))
            after = bool(_value(doc, "GetUserPreferenceToggle", pref))
        except Exception:  # noqa: BLE001
            after = before
        out[key] = {"before": before, "after": after}
    return out


def restore_ref_geometry_doc(doc, old: dict | None) -> None:
    """按 set_ref_geometry_doc 记录还原（异常吞掉，别掩盖主流程）。"""
    for key, st in (old or {}).items():
        pref = VIEW_PREF_TOGGLES.get(key)
        if pref is None:
            continue
        try:
            _value(doc, "SetUserPreferenceToggle", pref, bool(st.get("before", True)))
        except Exception:  # noqa: BLE001
            pass


def restore_ref_geometry(app, old: dict | None) -> None:
    """按 set_ref_geometry 记录的 before 还原（异常吞掉，还原失败不应掩盖主流程）。"""
    for key, st in (old or {}).items():
        try:
            view_display_toggle(app, key, bool(st.get("before")))
        except Exception:  # noqa: BLE001
            pass


_SECTION_DISPID = {
    # 三个剖切面各自的六件套
    "FirstPlane": 1, "SecondPlane": 2, "ThirdPlane": 3,
    "FirstOffset": 4, "SecondOffset": 5, "ThirdOffset": 6,
    "FirstRotationX": 7, "SecondRotationX": 8, "ThirdRotationX": 9,
    "FirstRotationY": 10, "SecondRotationY": 11, "ThirdRotationY": 12,
    "FirstColor": 13, "SecondColor": 14, "ThirdColor": 15,
    "FirstReverseDirection": 16, "SecondReverseDirection": 17,
    "ThirdReverseDirection": 18,
    # 面板开关
    "ShowSectionCap": 19, "Redraw": 23, "KeepCapColor": 24,
    "GraphicsOnlySection": 25, "ZonalSection": 27, "SectionedZones": 28,
    "SelectiveSection": 29, "ExcludeSelectedItems": 30,
    "TransparentSection": 32, "SectionTransparentItemsTransparent": 33,
    "TransparencyValue": 34,
}


_SECTION_VT = {
    "FirstPlane": 9, "SecondPlane": 9, "ThirdPlane": 9,
    "FirstOffset": 5, "SecondOffset": 5, "ThirdOffset": 5,
    "FirstRotationX": 5, "SecondRotationX": 5, "ThirdRotationX": 5,
    "FirstRotationY": 5, "SecondRotationY": 5, "ThirdRotationY": 5,
    "FirstColor": 3, "SecondColor": 3, "ThirdColor": 3,
    "FirstReverseDirection": 11, "SecondReverseDirection": 11,
    "ThirdReverseDirection": 11,
    "ShowSectionCap": 11, "Redraw": 11, "KeepCapColor": 11,
    "GraphicsOnlySection": 11, "ZonalSection": 11, "SectionedZones": 3,
    "SelectiveSection": 11, "ExcludeSelectedItems": 11,
    "TransparentSection": 11, "SectionTransparentItemsTransparent": 11,
    "TransparencyValue": 5,
}


_SECTION_FACES = ("First", "Second", "Third")


def _sec_log(msg):
    """本段自带的日志：sw_com 里那个全局 log() 其实没定义（694 行是潜在 NameError），
    所以这里不借它，直接写 stderr —— 桥的 stderr 尾巴会收进去。"""
    try:
        sys.stderr.write("sw_forge section: %s\n" % msg)
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


def _mvm(doc):
    """拿 IModelViewManager（按 dispid 用，别按名字）。"""
    try:
        mv = doc.ModelViewManager
    except Exception as exc:  # noqa: BLE001
        raise SwError("COM_NULL：拿不到 ModelViewManager（%s）" % exc)
    if mv is None:
        raise SwError("COM_NULL：ModelViewManager 是空")
    return mv


def _sec_new_data(mv):
    """CreateSectionViewData()：dispid 23。返回裸 IDispatch。"""
    try:
        raw = _sec_ole(mv).InvokeTypes(23, 0, 1, (9, 0), ())
    except Exception as exc:  # noqa: BLE001
        raise SwError("SECTION_DATA_FAILED：CreateSectionViewData 失败（%s）" % exc)
    if raw is None:
        raise SwError("SECTION_DATA_FAILED：CreateSectionViewData 回了空")
    return raw


def _sec_ole(obj):
    """裸 PyIDispatch 本身就是 ole 对象（没有 ._oleobj_）；CDispatch 才要拆一层。"""
    return getattr(obj, "_oleobj_", obj)


def _sec_set(data, name, value):
    disp = _SECTION_DISPID[name]
    vt = _SECTION_VT[name]
    if vt == 11:
        value = bool(value)
    elif vt == 5:
        value = float(value)
    elif vt == 3:
        value = int(value)
    # argTypes 必须和实参个数对齐（pythoncom 会校验 size <= nargs，多了少了都报 TypeError）
    _sec_ole(data).InvokeTypes(disp, 0, 4, (0, 0), ((vt, 1),), value)


def _sec_get(data, name):
    disp = _SECTION_DISPID[name]
    vt = _SECTION_VT[name]
    return _sec_ole(data).InvokeTypes(disp, 0, 2, (vt, 0), ())


def _sec_color(value):
    """颜色：'#RRGGBB' / 'RRGGBB' / [r,g,b] / 0xBBGGRR 整数 → SW 的 COLORREF。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        if len(value) < 3:
            raise SwError("BAD_REQUEST：颜色数组要 3 个数 [r,g,b]")
        r, g, b = [max(0, min(255, int(v))) for v in value[:3]]
        return (b << 16) | (g << 8) | r
    if isinstance(value, int):
        return value
    s = str(value).strip().lstrip("#")
    if len(s) != 6:
        raise SwError("BAD_REQUEST：颜色要 '#RRGGBB' 六位十六进制，收到 %r" % value)
    r = int(s[0:2], 16)
    g = int(s[2:4], 16)
    b = int(s[4:6], 16)
    return (b << 16) | (g << 8) | r


def _face_is_planar(face):
    """面是不是平面：True / False / None(读不出来)。

    实测（SW2024 + 本机 pythoncom）：选中集里拿到的 face 是**没有类型信息的
    CDispatch**，`face.GetSurface()` 按方法调会「找不到成员」，但 `face.GetSurface`
    当**属性**读就正常；拿到的 ISurface 上 `IsPlane` / `Identity` 同样是属性
    （`surf.IsPlane()` 会报 'bool' object is not callable）。
    Identity：4001=平面 4002=圆柱 —— 平面这条路读不出来时用它兜底。
    """
    surf = None
    for getter in (lambda: _value(face, "GetSurface"),
                   lambda: _value(face, "GetSurface")):
        try:
            surf = getter()
            if surf is not None:
                break
        except Exception:  # noqa: BLE001
            continue
    if surf is None:
        return None
    try:
        v = _value(surf, "IsPlane")
        if isinstance(v, bool):
            return v
    except Exception:  # noqa: BLE001
        pass
    try:
        ident = _value(surf, "Identity")
        if ident is not None:
            return int(ident) == 4001
    except Exception:  # noqa: BLE001
        pass
    return None


def _face_plane(face):
    """平面面 → (normal, point_m, area_mm2)；不是平面返回 None。

    ISurface 上这些全是**属性**（PlaneParams / Identity / IsPlane），
    平面面的 PlaneParams 前 3 个数是法向、后 3 个是面上一点（实测：
    顶面 = (0,1,0, 0,0.06,0)）。非平面面这几个数是垃圾，所以先看 Identity
    （4001=平面）。
    """
    try:
        surf = _value(face, "GetSurface")
        ident = _value(surf, "Identity")
    except Exception:  # noqa: BLE001
        return None
    try:
        if int(ident) != 4001:
            return None
    except Exception:  # noqa: BLE001
        return None
    try:
        pp = [float(v) for v in _value(surf, "PlaneParams")]
    except Exception:  # noqa: BLE001
        return None
    if len(pp) < 6:
        return None
    area = None
    try:
        area = round(float(_value(face, "GetArea")) * 1e6, 3)
    except Exception:  # noqa: BLE001
        area = None
    return pp[0:3], pp[3:6], area


def _face_box_m(face):
    """面的包围盒（米）：(xmin,ymin,zmin,xmax,ymax,zmax)，读不到返回 None。"""
    try:
        box = [float(v) for v in _value(face, "GetBox")]
    except Exception:  # noqa: BLE001
        return None
    return box if len(box) >= 6 else None


def _planar_face_at(doc, point_mm, tol_mm: float = 0.05):
    """找"这个点落在哪张平面面上"——**不看当前视角**，只按几何判。

    为什么不用 `SelectByID2("", "FACE", x,y,z)`：那玩意是按**屏幕投影**选面的，
    同样的模型点，换一个视角就选到别的面（实测：点上在顶面，前视下选回来的是
    圆柱侧面，Identity=4002）。判"任意面"必须离线算：
      面是平面 && |n·(P-P0)| <= 容差 && 点落在面包围盒里（放容差）
    多张面都中时取离得最近的那张。
    返回 (face, {"normal","point_mm","area_mm2"}) 或 None。
    """
    pt = [float(v) * MM for v in point_mm[:3]]
    tol = max(float(tol_mm), 0.001) * MM
    best = None
    try:
        bodies = doc.GetBodies2(0, True) or []
    except Exception:  # noqa: BLE001
        bodies = []
    for body in bodies:
        try:
            faces = body.GetFaces() or []
        except Exception:  # noqa: BLE001
            continue
        for face in faces:
            plane = _face_plane(face)
            if plane is None:
                continue
            n, p0, area = plane
            d = abs(sum((pt[i] - p0[i]) * n[i] for i in range(3)))
            if d > tol:
                continue
            box = _face_box_m(face)
            if box is not None:
                inside = (box[0] - tol <= pt[0] <= box[3] + tol
                          and box[1] - tol <= pt[1] <= box[4] + tol
                          and box[2] - tol <= pt[2] <= box[5] + tol)
                if not inside:
                    continue
            if best is None or d < best[0]:
                best = (d, face, {
                    "kind": "face",
                    "face_point_mm": [round(float(v), 4) for v in point_mm[:3]],
                    "normal": [round(v, 5) for v in n],
                    "plane_point_mm": [round(v / MM, 4) for v in p0],
                    "area_mm2": area,
                    "planar": True,
                    "offsetMm": round(d / MM, 4),
                })
    if best is None:
        return None
    return best[1], best[2]


def _section_plane_object(doc, args):
    """解析第一剖切面的对象：基准面名 / 实体平面。

    返回 (obj, desc)。`face_point_mm` 优先（"任意面"就靠它）。
    """
    pt = args.get("face_point_mm") or args.get("face_at") or args.get("at_mm")
    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
        hit = _planar_face_at(doc, pt)
        if hit is None:
            raise SwError(
                "NOT_PLANAR：(%s) 这个点没落在任何平面面上。"
                "要么点在曲面上（圆柱/孔壁/球面），要么根本不在实体上。"
                "换一个平面上的点，或用 on=前视/上视/右视/基准面N。"
                % ", ".join("%.2f" % float(v) for v in pt[:3]))
        return hit[0], hit[1]

    on = str(args.get("on") or args.get("plane") or "front").strip()
    name, feat = _pick_plane(doc, on)
    _clear_selection(doc)
    if not select_plane(doc, name, feat):
        raise SwError("SELECT_FAILED：选不中基准面 %r" % name)
    try:
        obj = doc.SelectionManager.GetSelectedObject6(1, -1)
    except Exception:  # noqa: BLE001
        obj = None
    if obj is None:
        raise SwError("SELECT_FAILED：选中了 %r 但取不到对象" % name)
    return obj, {"kind": "plane", "name": name}


def _section_fill(data, prefix, spec):
    """给第 N 个剖切面填参数（prefix = First / Second / Third）。"""
    if spec.get("plane_obj") is not None:
        _sec_set(data, "%sPlane" % prefix, spec["plane_obj"])
    if spec.get("offset_m") is not None:
        _sec_set(data, "%sOffset" % prefix, float(spec["offset_m"]))
    if spec.get("rot_x_rad") is not None:
        _sec_set(data, "%sRotationX" % prefix, float(spec["rot_x_rad"]))
    if spec.get("rot_y_rad") is not None:
        _sec_set(data, "%sRotationY" % prefix, float(spec["rot_y_rad"]))
    if spec.get("reverse") is not None:
        _sec_set(data, "%sReverseDirection" % prefix, bool(spec["reverse"]))
    if spec.get("color") is not None:
        _sec_set(data, "%sColor" % prefix, int(spec["color"]))


def section_view(doc, args=None) -> dict[str, Any]:
    """剖面视图：任意基准面/任意平面 + 偏移 + 双轴旋转，看内部。

    参数（全部可选）：
      on            基准面：front/top/right 或 `基准面1` 这类名字（默认 front）
      face_point_mm 直接在实体平面上剖：[x,y,z]（mm），优先于 on —— "任意面"
      offset_mm     沿法向偏移（mm，默认 0）
      rot_x_deg     绕面内 X 轴转（度，默认 0）
      rot_y_deg     绕面内 Y 轴转（度，默认 0）
      reverse       反向：默认切掉法向所指那一侧
      cap           显示剖面盖（默认 true）
      cap_color     盖色 '#RRGGBB' / [r,g,b]
      keep_cap_color 保留顶盖颜色
      graphics_only 仅限图形的剖面
      zonal         分区剖
      transparent   剖切剩余部分半透明
      transparency  透明度 0~1（配合 transparent）
      clear         先把已有剖面视图删掉（默认 true，等同"改一个而不是叠一个"）
      remove        只删不建
      second/third  第二/第三个剖切面，字段同上（plane_obj 内部用）

    返回：实际生效的参数回读 + 一句"这是显示状态、别拿体积当证据"的提示。
    """
    args = args or {}
    _require_part_or_assembly(doc)
    mv = _mvm(doc)

    removed = False
    if args.get("remove"):
        removed = _sec_call_remove(mv)
        _redraw(doc)
        return {"ok": True, "removed": removed, "created": False,
                "note": "已删除剖面视图" if removed else "本来就没有剖面视图（removed=false 不是失败）"}

    if bool(args.get("clear", True)):
        try:
            removed = _sec_call_remove(mv)
        except Exception as exc:  # noqa: BLE001
            _sec_log("删旧剖面失败（可能本来就没有）: %s" % exc)
            removed = False

    plane_obj, plane_desc = _section_plane_object(doc, args)

    data = _sec_new_data(mv)

    spec_main = {
        "plane_obj": plane_obj,
        "offset_m": float(args.get("offset_mm") or 0.0) * MM,
        "rot_x_rad": math.radians(float(args.get("rot_x_deg") or 0.0)),
        "rot_y_rad": math.radians(float(args.get("rot_y_deg") or 0.0)),
        "reverse": bool(args.get("reverse", False)),
        "color": _sec_color(args.get("cap_color")),
    }
    _section_fill(data, "First", spec_main)

    # 面板开关
    _sec_set(data, "ShowSectionCap", bool(args.get("cap", True)))
    if args.get("keep_cap_color") is not None:
        _sec_set(data, "KeepCapColor", bool(args.get("keep_cap_color")))
    if args.get("graphics_only") is not None:
        _sec_set(data, "GraphicsOnlySection", bool(args.get("graphics_only")))
    if args.get("zonal") is not None:
        _sec_set(data, "ZonalSection", bool(args.get("zonal")))
    if args.get("transparent") is not None:
        _sec_set(data, "TransparentSection", bool(args.get("transparent")))
        if args.get("transparency") is not None:
            _sec_set(data, "TransparencyValue",
                     max(0.0, min(1.0, float(args.get("transparency")))))

    extra = []
    for prefix, argname in (("Second", "second"), ("Third", "third")):
        spec = args.get(argname)
        if not isinstance(spec, dict):
            continue
        sub_args = dict(spec)
        if sub_args.get("face_point_mm") or sub_args.get("on") or sub_args.get("plane"):
            obj2, desc2 = _section_plane_object(doc, sub_args)
            extra.append({argname: desc2})
        else:
            obj2 = None
        _section_fill(data, prefix, {
            "plane_obj": obj2,
            "offset_m": None if sub_args.get("offset_mm") is None
            else float(sub_args["offset_mm"]) * MM,
            "rot_x_rad": None if sub_args.get("rot_x_deg") is None
            else math.radians(float(sub_args["rot_x_deg"])),
            "rot_y_rad": None if sub_args.get("rot_y_deg") is None
            else math.radians(float(sub_args["rot_y_deg"])),
            "reverse": sub_args.get("reverse"),
            "color": _sec_color(sub_args.get("cap_color")) if sub_args.get("cap_color") else None,
        })

    _sec_set(data, "Redraw", True)
    created = _sec_call_create(mv, data)
    _redraw(doc)
    dirty_before = None
    try:
        dirty_before = is_dirty(doc)
    except Exception:  # noqa: BLE001
        pass

    if not created:
        raise SwError("SECTION_FAILED：CreateSectionView 回了 False"
                      "（基准面/面是否真的选中了？这个件有没有实体？）")

    return {
        "ok": True,
        "created": True,
        "removed": removed,
        "plane": plane_desc,
        "offsetMm": round(float(args.get("offset_mm") or 0.0), 4),
        "rotXDeg": round(float(args.get("rot_x_deg") or 0.0), 4),
        "rotYDeg": round(float(args.get("rot_y_deg") or 0.0), 4),
        "reverse": bool(args.get("reverse", False)),
        "cap": bool(args.get("cap", True)),
        "capColor": args.get("cap_color"),
        "extraFaces": extra,
        "dirty": dirty_before,
        "note": ("剖面是显示状态不是特征：inspect 的体积/面数/包围盒不会变，"
                 "要证据就 view/capture 出图（SaveBMP 会带剖切）。"
                 "reverse=false 切掉基准面法向所指一侧。"
                 "另外它会把这个文档标脏（dirty=true），关件时会问要不要保存——"
                 "纯看图不想留痕就看完 section {remove:true} 再关。")
    }


def _sec_call_create(mv, data) -> bool:
    try:
        return bool(_sec_ole(mv).InvokeTypes(21, 0, 1, (11, 0), ((9, 1),), data))
    except Exception as exc:  # noqa: BLE001
        raise SwError("SECTION_FAILED：CreateSectionView 异常（%s）" % exc)


def _sec_call_remove(mv) -> bool:
    """删剖面视图：True=删掉了，False=本来就没什么可删（实测语义，不是失败）。

    早先按 bool(None)=False 记，把"本来就没有"误读成"删失败"，看过图才确认：
    有剖面时回 True、无剖面时回 False，真假值本身就代表"删掉了没有"。
    """
    try:
        r = _sec_ole(mv).InvokeTypes(22, 0, 1, (11, 0), ())
    except Exception as exc:  # noqa: BLE001
        _sec_log("RemoveSectionView 异常: %s" % exc)
        return False
    return True if r is None else bool(r)


def _redraw(doc):
    for call in (lambda: doc.GraphicsRedraw2(),
                 lambda: _value(doc, "GraphicsRedraw2")):
        try:
            call()
            return True
        except Exception:  # noqa: BLE001
            continue
    return False
