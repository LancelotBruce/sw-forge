# -*- coding: utf-8 -*-
"""工程图局部放大视图（dwg_detail_view）。

口径来自 2026-12-13 联合探针（work\\probe_dwg_detail.py / probe_dwg_final.py）：

  · `IDrawingDoc.CreateDetailViewAt4` 是 **12 参**：
    X, Y, Z, Style, Scale1, Scale2, LabelIn, Showtype, FullOutline, JaggedOutline,
    NoOutline, ShapeIntensity。（At3 只有 9 参、At2 只有 X/Y/Z）
  · 放大范围的圆必须先画好并选中：`ActivateView(父视图)` →
    `SketchManager.CreateCircleByRadius(0,0,0, r)`（**父视图的模型坐标**，单位 m）→
    `seg.Select2(False, 0)`，然后才调 CreateDetailViewAt4。
  · X/Y 是**新视图中心在图纸上的坐标**（mm→m），实测落点误差 ≤0.5 mm。
    Label 会进视图名：`局部视图 A (2 : 1)`。
  · **LabelIn 传空串不会自动编号**（得到 `局部视图  (2 : 1)`、label 为空），
    所以这里自己扫本图纸已有局部视图的 label，挑下一个没用过的字母。
  · Style 用 swDetViewStyle_e：standard=0 / broken=1 / leader=2 / noleader=3 / connected=4。
  · 回读：`IView.Type == 3`、`GetBaseView()` 指回父视图、`GetDetail().GetLabel()`。
"""

import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import sw_com
import view_rules
from sw_forge_runtime import _sw, _target_doc

OPS = {}


def op(cls=None):
    def wrap(func):
        OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
        return func
    if callable(cls):
        return wrap(cls)
    return wrap


STYLES = {
    "standard": 0, "broken": 1, "leader": 2, "noleader": 3, "connected": 4,
    "0": 0, "1": 1, "2": 2, "3": 3, "4": 4,
}
# 局部放大视图的 IView.Type
VIEW_TYPE_DETAIL = 3
# 顺序字母，跳过容易与数字混淆的 I / O
LETTERS = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in ("I", "O")]


def _drawing_doc(sw, args):
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档；先 sw_forge_open 一张 .SLDDRW")
    if sw_com._doc_type(doc) != sw_com.SW_DOC_DRAWING:
        raise sw_com.SwError(
            "BAD_REQUEST：局部放大视图只能建在工程图上（当前是 %s）"
            % sw_com.DOC_TYPE_NAMES.get(sw_com._doc_type(doc), "未知"))
    return doc


def _sheet_names(drw):
    try:
        return [str(x) for x in (sw_com._value(drw, "GetSheetNames") or [])]
    except Exception:  # noqa: BLE001
        return []


def _current_sheet(drw):
    """当前图纸名。两种绑定都兜（GetCurrentSheet 时而属性时而方法）。"""
    for getter in (lambda: sw_com._value(drw, "GetCurrentSheet"),
                   lambda: drw.GetCurrentSheet()):
        try:
            sh = getter()
        except Exception:  # noqa: BLE001
            continue
        if sh is None:
            continue
        for attr in ("GetName", "Name"):
            try:
                return str(sw_com._value(sh, attr))
            except Exception:  # noqa: BLE001
                continue
    return None


def _views(drw):
    """当前图纸的视图：name → {"obj", "type"}。"""
    out = []
    try:
        v = sw_com._value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while v is not None and guard < 120:
        guard += 1
        try:
            name = str(sw_com._value(v, "Name"))
        except Exception:  # noqa: BLE001
            name = ""
        if name and not name.startswith("图纸"):
            item = {"obj": v, "name": name}
            try:
                item["type"] = int(sw_com._value(v, "Type"))
            except Exception:  # noqa: BLE001
                item["type"] = None
            try:
                item["referenced"] = str(sw_com._value(v, "GetReferencedModelName") or "")
            except Exception:  # noqa: BLE001
                item["referenced"] = ""
            out.append(item)
        try:
            v = sw_com._value(v, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _model_views(views):
    """真正的模型视图（排除局部放大/剪裁等派生视图）。"""
    got = [v for v in views if v.get("referenced")]
    if got:
        return got
    return [v for v in views if v.get("type") not in (VIEW_TYPE_DETAIL,)]


def _detail_labels(drw):
    out = []
    for v in _views(drw):
        try:
            detail = sw_com._value(v["obj"], "GetDetail")
        except Exception:  # noqa: BLE001
            continue
        if detail is None:
            continue
        try:
            out.append(str(sw_com._value(detail, "GetLabel") or "").strip())
        except Exception:  # noqa: BLE001
            continue
    return out


def _next_label(drw):
    used = set(_detail_labels(drw))
    for c in LETTERS:
        if c not in used:
            return c
    raise sw_com.SwError(
        "LABEL_EXHAUSTED：这张图纸的局部放大视图已经把 A–Z（除 I/O）用完了，"
        "请显式传 label。")


def _outline_mm(view_obj):
    try:
        raw = sw_com._value(view_obj, "GetOutline") or []
        return [float(x) * 1000.0 for x in raw]
    except Exception:  # noqa: BLE001
        return None


def _pick_parent(drw, wanted):
    views = _views(drw)
    model = _model_views(views)
    if not model:
        raise sw_com.SwError(
            "NO_VIEW：这张图纸没有模型视图，局部放大必须挂在一个模型视图上"
            "（先用 sw_forge_drawing 投影主视图）。")
    key = str(wanted or "").strip()
    if not key:
        return model[0], views
    for v in views:
        if v["name"] == key:
            return v, views
    for v in views:
        if key.lower() in v["name"].lower():
            return v, views
    raise sw_com.SwError(
        "BAD_REQUEST：找不到视图 %r（当前：%s）" % (key, "、".join(v["name"] for v in views)))


def _style_code(raw):
    key = str(raw if raw is not None else "standard").strip().lower()
    if key not in STYLES:
        raise sw_com.SwError(
            "BAD_REQUEST：不认识的 style %r。可用：standard / broken / leader / noleader / connected"
            % raw)
    return STYLES[key]


def _set_position(view_obj, x_m, y_m):
    """把视图 Position 压到 (x_m, y_m)。tuple 会被错位解读，优先 VARIANT 数组。"""
    makers = []
    try:
        import pythoncom
        from win32com.client import VARIANT as _V
        makers.append(lambda: _V(pythoncom.VT_ARRAY | pythoncom.VT_R8, (x_m, y_m, 0.0)))
    except Exception:  # noqa: BLE001
        pass
    makers.append(lambda: [x_m, y_m, 0.0])
    for make in makers:
        try:
            value = make()
        except Exception:  # noqa: BLE001
            continue
        try:
            setattr(view_obj, "Position", value)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _view_brief(view_obj):
    info = {}
    for attr, key in (("Type", "type"), ("ScaleDecimal", "scale"), ("ScaleRatio", "scaleRatio")):
        try:
            val = sw_com._value(view_obj, attr)
            if isinstance(val, (list, tuple)):
                info[key] = [round(float(x), 4) for x in val]
            elif val is not None:
                info[key] = round(float(val), 4) if key != "type" else int(val)
        except Exception:  # noqa: BLE001
            pass
    try:
        info["name"] = str(sw_com._value(view_obj, "Name"))
    except Exception:  # noqa: BLE001
        pass
    try:
        raw = sw_com._value(view_obj, "Position") or []
        info["positionMm"] = [round(float(x) * 1000.0, 2) for x in raw]
    except Exception:  # noqa: BLE001
        pass
    try:
        base = sw_com._value(view_obj, "GetBaseView")
        info["baseView"] = str(sw_com._value(base, "Name")) if base is not None else None
    except Exception:  # noqa: BLE001
        info["baseView"] = None
    try:
        detail = sw_com._value(view_obj, "GetDetail")
        info["label"] = str(sw_com._value(detail, "GetLabel")) if detail is not None else None
    except Exception:  # noqa: BLE001
        info["label"] = None
    return info


@op
def dwg_detail_view(args):
    """在父视图上画放大圆并生成局部放大视图。"""
    sw = _sw(args)
    drw = _drawing_doc(sw, args)

    sheet = str(args.get("sheet") or "").strip()
    if sheet:
        names = _sheet_names(drw)
        if sheet not in names:
            raise sw_com.SwError("NO_SHEET：没有图纸 %r（现有：%s）" % (sheet, "、".join(names)))
        drw.ActivateSheet(sheet)
    sheet_now = _current_sheet(drw)

    parent, views_before = _pick_parent(drw, args.get("view"))
    before_names = {v["name"] for v in views_before}

    center = args.get("centerMm") or [0.0, 0.0]
    radius = float(args.get("radiusMm") if args.get("radiusMm") is not None else 10.0)
    if radius <= 0:
        raise sw_com.SwError("BAD_REQUEST：radiusMm 必须 > 0")
    cx, cy = float(center[0]), float(center[1])

    scale = float(args.get("scale") if args.get("scale") is not None else 2.0)
    if scale <= 0:
        raise sw_com.SwError("BAD_REQUEST：scale 必须 > 0")
    # T28 写前校验（#102 第②条）：局部放大比例必须严格大于父视图比例。
    # 默认 fail 硬拦；读不到父比例判 unknown 放行并告警，不冒充通过。
    try:
        scale_mode = view_rules.normalize_mode(
            args.get("scaleGate", args.get("scale_gate")), default="fail")
    except ValueError as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s" % exc) from exc
    try:
        parent_scale = sw_com._value(parent["obj"], "ScaleDecimal")
    except Exception:  # noqa: BLE001
        parent_scale = None
    scale_gate = view_rules.check_detail_scale(scale, parent_scale, scale_mode)
    if scale_gate["status"] == "fail":
        raise sw_com.SwError(
            "DETAIL_SCALE_NOT_GREATER：%s。%s" % (scale_gate["detail"], scale_gate["advice"]))
    style = _style_code(args.get("style"))
    label = str(args.get("label") or "").strip() or _next_label(drw)
    label_auto = not str(args.get("label") or "").strip()

    full_outline = bool(args.get("fullOutline", True))
    jagged = bool(args.get("jagged", False))
    no_outline = bool(args.get("noOutline", False))
    shape_intensity = int(args.get("shapeIntensity") if args.get("shapeIntensity") is not None else 1)

    place = args.get("placeMm")
    if place:
        px, py = float(place[0]), float(place[1])
    else:
        outline = _outline_mm(parent["obj"])
        if outline and len(outline) >= 4:
            px = outline[2] + 45.0
            py = (outline[1] + outline[3]) / 2.0
        else:
            px, py = 400.0, 300.0

    sw_com._clear_selection(drw)
    try:
        drw.ActivateView(parent["name"])
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "ACTIVATE_FAILED：切不到父视图 %r：%s" % (parent["name"], str(exc)[:150])) from exc

    seg = None
    try:
        seg = drw.SketchManager.CreateCircleByRadius(cx * sw_com.MM, cy * sw_com.MM, 0.0,
                                                    radius * sw_com.MM)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "DETAIL_CIRCLE_FAILED：放大圆没画出来（%s: %s）。"
            "坐标是父视图的模型坐标（mm），圆心要落在模型范围内。" % (type(exc).__name__, str(exc)[:150]))
    if seg is None:
        raise sw_com.SwError(
            "DETAIL_CIRCLE_FAILED：CreateCircleByRadius 返回空（父视图 %s，圆心 %s mm）"
            % (parent["name"], [cx, cy]))
    selected = False
    try:
        selected = bool(seg.Select2(False, 0))
    except Exception:  # noqa: BLE001
        selected = False
    if not selected:
        raise sw_com.SwError(
            "SELECT_FAILED：放大圆画出来了但选不中，CreateDetailViewAt4 需要先选中这个圆。")

    ret = sw_com._value(
        drw, "CreateDetailViewAt4",
        px * sw_com.MM, py * sw_com.MM, 0.0, int(style), float(scale), 1.0,
        str(label), 0, bool(full_outline), bool(jagged), bool(no_outline),
        int(shape_intensity))
    if ret is None:
        raise sw_com.SwError(
            "DETAIL_FAILED：CreateDetailViewAt4 返回 None（父视图 %s，标签 %s，比例 %s:1，落点 %s mm）。"
            "常见原因：放大圆没选中、圆与模型没相交、或落点压到别的视图。"
            % (parent["name"], label, scale, [px, py]))
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass

    views_after = _views(drw)
    new_ones = [v for v in views_after if v["name"] not in before_names]
    target_obj = new_ones[0]["obj"] if new_ones else ret

    # CreateDetailViewAt4 的落点会随放大圆在模型里的位置漂（实测偏 16–36 mm），
    # 所以建完统一把 Position 压回请求坐标，保证 sheet 上的位置可控。
    # 注意：直接赋 tuple 会被 gen_py 错位解读（实测写成 (0, py)），必须走 VT_ARRAY|VT_R8。
    repositioned = _set_position(target_obj, px * sw_com.MM, py * sw_com.MM)
    if repositioned:
        try:
            drw.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass

    info = _view_brief(target_obj)
    info["name"] = info.get("name") or (new_ones[0]["name"] if new_ones else None)
    info["repositioned"] = repositioned
    if info.get("type") is not None and int(info["type"]) != VIEW_TYPE_DETAIL:
        info["typeNote"] = "Type=%s（预期 3=局部放大视图）" % info.get("type")
    pos = info.get("positionMm")
    err = None
    if pos:
        err = [round(float(pos[0]) - px, 2), round(float(pos[1]) - py, 2)]
        info["positionErrorMm"] = err
    sw_com._clear_selection(drw)

    # T28 ③：建后回读（父子关系/label/位置/比例/局部圆），不一致只报不删视图
    verify = None
    try:
        evidence = sw_com.read_derived_view(target_obj)
        verify = sw_com.verify_derived(
            {"kind": "detail", "parentName": parent["name"],
             "label": info.get("label") or label, "positionMm": [px, py], "scale": scale},
            evidence)
        verify["evidence"] = evidence
    except Exception as exc:  # noqa: BLE001
        verify = {"status": "unknown", "ok": False,
                  "failures": ["建后回读异常：%s" % exc], "checks": {}}

    return {
        "ok": True,
        "op": "dwg_detail_view",
        "drawing": sw_com.doc_title(drw),
        "sheet": sheet_now,
        "parentView": parent["name"],
        "circle": {"centerMm": [cx, cy], "radiusMm": radius},
        "placeMm": [px, py],
        "style": style,
        "requestedScale": scale,
        "scaleGate": scale_gate,
        "label": info.get("label") or label,
        "labelAuto": label_auto,
        "view": info,
        "verify": verify,
        "newViews": [v["name"] for v in new_ones],
        "views": [v["name"] for v in views_after],
    }
