# -*- coding: utf-8 -*-
"""工程图图纸：列 / 新建 / 切换（dwg_sheet）。

口径来自 2026-12-13 联合探针（work\\probe_dwg_sheet.py / probe_dwg_final.py）：

  · `IDrawingDoc.NewSheet4` 是 **16 参**：Name, PaperSize, TemplateIn, Scale1, Scale2,
    FirstAngle, TemplateName, Width, Height, PropertyViewName,
    ZoneLeft/Right/Top/BottomMargin, ZoneRow, ZoneCol。
    少传一个就是 `-2147352561 非选择性的参数`（此前只传 3/5/6 参全失败的原因）。
  · `PaperSize` 用 swDwgPaperSizes_e（a4=6 / a4p=7 / a3=8 / a2=9 / a1=10 / a0=11），
    `TemplateIn` 用 swDwgTemplates_e（同号；Custom=12、None=13）。
    两者传同一个号、TemplateName 留空，就能拿到本机对应图幅的国标图纸格式。
  · **Scale1/Scale2 这两个参数不落到图纸比例**：A2 新图纸出来仍是模板默认 2:1。
    必须建完再 `ISheet.SetScale(scale, 1.0, False, False)`，实测才真的变成 1:1，
    且 `UseSheetScale=True` 的视图会跟着联动。
  · 新建后 SW 会自动切到新图纸（GetCurrentSheet 已指向它），但这里仍显式 ActivateSheet 一次。
  · `ISheet.GetProperties()` 返回 `[paperSize, templateIn, scale1, scale2, firstAngle, widthM, heightM]`。
"""

import os
import sys

# 桥运行态只把 packages/core/py 放上 sys.path；本包拆出的 impl 模块需显式补本目录。
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import sw_com
from sw_forge_runtime import _sw, _target_doc

OPS = {}


def op(cls=None):
    def wrap(func):
        OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
        return func
    if callable(cls):
        return wrap(cls)
    return wrap


# 纸张关键字 → (paperSize, templateIn, 宽mm, 高mm)
PAPERS = {
    "a4": (6, 6, 297.0, 210.0),
    "a4p": (7, 7, 210.0, 297.0),
    "a4v": (7, 7, 210.0, 297.0),
    "a3": (8, 8, 420.0, 297.0),
    "a2": (9, 9, 594.0, 420.0),
    "a1": (10, 10, 841.0, 594.0),
    "a0": (11, 11, 1189.0, 841.0),
}
PAPER_NAMES = {v[0]: k for k, v in PAPERS.items()}


def _drawing_doc(sw, args):
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档；先 sw_forge_open 一张 .SLDDRW")
    if sw_com._doc_type(doc) != sw_com.SW_DOC_DRAWING:
        raise sw_com.SwError(
            "BAD_REQUEST：多图纸只对工程图有效（当前是 %s）"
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


def _sheet_brief(drw, name):
    item = {"name": name}
    try:
        sh = drw.Sheet(name)
    except Exception as exc:  # noqa: BLE001
        item["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
        return item
    props = None
    try:
        props = [float(x) for x in (sw_com._value(sh, "GetProperties") or [])]
    except Exception:  # noqa: BLE001
        props = None
    if props and len(props) >= 7:
        item["paper"] = PAPER_NAMES.get(int(round(props[0])), str(int(round(props[0]))))
        item["paperCode"] = int(round(props[0]))
        item["templateCode"] = int(round(props[1]))
        item["scale"] = round(float(props[2]) / float(props[3] or 1.0), 4)
        item["sizeMm"] = [round(props[5] * 1000.0, 1), round(props[6] * 1000.0, 1)]
        item["firstAngle"] = bool(props[4])
    else:
        for key in ("paper", "scale", "sizeMm"):
            item[key] = None
    try:
        item["formatName"] = str(sw_com._value(sh, "GetSheetFormatName"))
    except Exception:  # noqa: BLE001
        item["formatName"] = None
    try:
        item["viewCount"] = len(list(sw_com._value(sh, "GetViews") or []))
    except Exception:  # noqa: BLE001
        item["viewCount"] = None
    return item


def _next_sheet_name(names):
    idx = 1
    while True:
        cand = "图纸%d" % idx
        if cand not in names:
            return cand
        idx += 1


@op
def dwg_sheet(args):
    """工程图多图纸：list 列 / new 新建 / activate 切换。"""
    sw = _sw(args)
    drw = _drawing_doc(sw, args)
    action = str(args.get("action") or "list").strip().lower()
    if action not in ("list", "new", "activate"):
        raise sw_com.SwError(
            "BAD_REQUEST：不认识的 action %r。可用：list / new / activate" % args.get("action"))

    names = _sheet_names(drw)
    if action == "list":
        sheets = [_sheet_brief(drw, n) for n in names]
        return {"ok": True, "op": "dwg_sheet", "action": "list",
                "drawing": sw_com.doc_title(drw), "count": len(sheets),
                "current": _current_sheet(drw), "sheets": sheets}

    if action == "activate":
        want = str(args.get("name") or "").strip()
        if not want:
            raise sw_com.SwError("BAD_REQUEST：activate 要给 name")
        if want not in names:
            raise sw_com.SwError(
                "NO_SHEET：没有图纸 %r（现有：%s）" % (want, "、".join(names)))
        drw.ActivateSheet(want)
        return {"ok": True, "op": "dwg_sheet", "action": "activate",
                "drawing": sw_com.doc_title(drw), "current": _current_sheet(drw),
                "sheets": [_sheet_brief(drw, n) for n in names]}

    # ---- new
    want = str(args.get("name") or "").strip() or _next_sheet_name(names)
    if want in names:
        raise sw_com.SwError(
            "SHEET_EXISTS：已经有一张叫 %r 的图纸（现有：%s）。换个 name，"
            "或者先用 action=activate 切过去。" % (want, "、".join(names)))

    paper_key = str(args.get("paper") or "").strip().lower()
    if paper_key and paper_key not in PAPERS:
        raise sw_com.SwError(
            "BAD_REQUEST：不认识的 paper %r。可用：%s" % (args.get("paper"), " / ".join(PAPERS)))
    if not paper_key:
        # 不给就沿用第一张图纸的图幅
        base = _sheet_brief(drw, names[0]) if names else {}
        paper_key = base.get("paper") if base.get("paper") in PAPERS else "a4"
    paper_code, template_code, width_mm, height_mm = PAPERS[paper_key]

    scale = float(args.get("scale") or 1.0)
    if scale <= 0:
        raise sw_com.SwError("BAD_REQUEST：scale 必须 > 0")

    args16 = (want, paper_code, template_code, 1.0, 1.0, True, "",
              0.0, 0.0, "", 0.0, 0.0, 0.0, 0.0, 0, 0)
    ret = None
    try:
        ret = drw.NewSheet4(*args16)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "SHEET_FAILED：NewSheet4（16 参）失败：%s: %s"
            % (type(exc).__name__, str(exc)[:200])) from exc

    names_after = _sheet_names(drw)
    if want not in names_after:
        raise sw_com.SwError(
            "SHEET_FAILED：NewSheet4 返回 %r，但图纸列表里没有 %r（现有：%s）"
            % (ret, want, "、".join(names_after)))

    drw.ActivateSheet(want)
    scale_note = None
    try:
        sh = drw.Sheet(want)
        sh.SetScale(float(scale), 1.0, False, False)
    except Exception as exc:  # noqa: BLE001
        scale_note = "%s: %s" % (type(exc).__name__, str(exc)[:140])

    info = _sheet_brief(drw, want)
    if scale_note:
        info["scaleError"] = scale_note
    # NewSheet4 的 Scale1/Scale2 不生效，这里必须回读确认
    if info.get("scale") is not None and abs(float(info["scale"]) - scale) > 1e-6:
        info["scaleNote"] = ("SetScale 后回读 %s，与请求的 %s 不一致"
                            % (info.get("scale"), scale))
    return {
        "ok": True, "op": "dwg_sheet", "action": "new",
        "drawing": sw_com.doc_title(drw),
        "sheet": info,
        "current": _current_sheet(drw),
        "count": len(names_after),
        "sheets": [_sheet_brief(drw, n) for n in names_after],
        "requestedScale": scale,
    }
    # 2027-01-01 已进行优化 fp=29f8d0c5
