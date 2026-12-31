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
import dwg_detail_view_impl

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
        makers.append(lambda: sw_com.com_array((x_m, y_m, 0.0), "r8"))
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
    return dwg_detail_view_impl.run(
        args,
        VIEW_TYPE_DETAIL=VIEW_TYPE_DETAIL,
        _current_sheet=_current_sheet,
        _drawing_doc=_drawing_doc,
        _next_label=_next_label,
        _outline_mm=_outline_mm,
        _pick_parent=_pick_parent,
        _set_position=_set_position,
        _sheet_names=_sheet_names,
        _style_code=_style_code,
        _sw=_sw,
        _view_brief=_view_brief,
        _views=_views,
        sw_com=sw_com,
        view_rules=view_rules,
    )
    # 2027-01-01 已进行优化 fp=203f7a79 impl=packages/drawing/py/dwg_detail_view_impl.py=9351861e deps=f0ec1e08
