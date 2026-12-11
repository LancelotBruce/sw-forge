# -*- coding: utf-8 -*-
"""
工程图增强：标题栏联动、模型尺寸自动导入、剖视图。

与 ops_doc.drawing（出四视图）配套，三个 op 都作用在**当前活动的工程图文档**上
（出图后活动文档就是图纸）。底层实机结论见 sw_com.py 工程图增强段注释。

  drawing_title    图纸比例复位 + 名称/代号/材料写入标题栏（图纸级/模型级双写）
  drawing_annotate InsertModelAnnotations4 导入已标记尺寸（可选先批量补标记）
  drawing_section  激活父视图画剖切线并生成剖视图（depth 必须贯穿、notAligned 自由落位）

约定：本文件只做参数解析与结果整理，COM 细节全在 sw_com.py；不跨包 import。
"""

import os
import re

import sw_com
from sw_forge_runtime import (
    _sw, _target_doc, _need, _abs_path, _extension_save_as, log,
)

OPS = {}

# DXF 实体类型行（组码 0），用于导出后确认"真有二维几何"而不是空文件。
_DXF_ENTITIES = (
    "LINE", "CIRCLE", "ARC", "SPLINE", "ELLIPSE", "DIMENSION",
    "TEXT", "MTEXT", "INSERT", "HATCH", "LWPOLYLINE", "POLYLINE",
)


def _count_dxf_entities(path):
    """best-effort 统计 DXF 文本里的图元数（DWG 二进制无法这样读）。"""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
    except OSError:
        return {}
    counts = {}
    for ent in _DXF_ENTITIES:
        n = len(re.findall(r"(?m)^\s*%s\s*$" % ent, txt))
        if n:
            counts[ent.lower()] = n
    counts["total"] = sum(v for k, v in counts.items() if k != "total")
    return counts


def op(cls=None):
    """注册装饰器（与 ops_doc 同款）。"""
    def wrap(func):
        OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
        return func
    if callable(cls):
        return wrap(cls)
    return wrap


def _model_path(args, drw):
    """显式 model 优先；否则尝试从图纸取引用模型路径（取不到返回 None）。"""
    model = str(args.get("model") or "").strip()
    if model:
        return _abs_path(model)
    try:
        path = sw_com.doc_path(drw)
        # 图纸自身路径不是模型；图纸引用模型用 GetModelPath（本机后期绑定可能缺失）
        getter = getattr(drw, "GetModelPath", None)
        if callable(getter):
            ref = getter()
            if ref:
                return _abs_path(str(ref))
    except Exception:  # noqa: BLE001
        pass
    return None


@op
def drawing_title(args):
    """复位图纸比例并写标题栏「名称/代号/材料」。

    args:
      name/code/material: 标题栏字段（gb_a4 真实链接名就是这三个；"图样名称"等不被引用）
      scale: 图纸比例，默认 1.0；传 null 跳过比例复位
      model: 模型文件路径（可选，用于模型级 $PRPSHEET 双写；不给则只写图纸级）
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    model_path = _model_path(args, drw)

    out = {"ok": True, "drawing": sw_com.doc_title(drw)}

    scale = args.get("scale", 1.0)
    if scale is not None:
        try:
            out["sheetScale"] = sw_com.drawing_set_sheet_scale(drw, float(scale))
        except Exception as exc:  # noqa: BLE001
            out["sheetScale"] = {"error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}

    if any(args.get(k) not in (None, "") for k in ("name", "code", "material")):
        out["titleLinks"] = sw_com.drawing_link_title(
            drw,
            name=args.get("name"),
            code=args.get("code"),
            material=args.get("material"),
            model_path=model_path,
            sw=sw,
        )
    return out


@op
def drawing_annotate(args):
    """把模型尺寸导入工程图（界面「模型项目」）。

    args:
      view: 入口视图名（如「工程图视图1」）。AllViews=true 时仍需先激活一个视图。
      allViews: 默认 true，一次性导入全部视图并去重。
      types: 标注类型位掩码，默认 32768=仅已标记为工程图的尺寸；
             8=全部尺寸（含未标记）。可按位或组合其他 swInsertAnnotation_e。
      eliminateDuplicates: 默认 true，SW2024 中 true=消除重复尺寸。
      markModel: 默认 false；true 时先遍历模型 DisplayDimension 把未标记尺寸补成
                 MarkedForDrawing（兜底，确保 32768 能导全）。
      model: markModel=true 时用于定位模型文档；不给则尝试当前活动模型。
      fixDiameterSymbols: 默认 true；本机 AutoDimension2 给圆生成的是带字面
                 <MOD-DIAM> 前缀的线性尺寸，PDF/界面不解析，导入后把前缀替换成
                 真实 Ø（局部 Arial 字体）。设 false 可关闭。
      diameterFont: 直径符号字体，默认 Arial（U+00D8 映射可靠）。
      mergeSameDia: 默认 false；true 时把同视图内同直径孔合并成 1 条 `N×Øx`
                    标注（删冗余尺寸 + 改前缀），回包带 merge 字段。
      diaToleranceMm: 合并判为同径的容差，默认 0.01 mm。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)

    model_doc = None
    if bool(args.get("markModel", False)) or bool(args.get("mergeSameDia", False)):
        # mergeSameDia 也要模型：图面同径仅 1 条时用模型同径数补回 N
        # （SW 自动去重后图面只剩 1 条裸 Ø 的场景）；图面 >=2 条时以图面
        # 为准，不被模型里的同径凸台/轴放大（G21 反例）。
        model_path = _model_path(args, drw)
        if model_path:
            model_doc = sw_com._find_open_model(sw, model_path)
        if model_doc is None:
            # 退而求其次：当前活动文档若是零件就用它
            cur = sw_com._value(sw, "ActiveDoc")
            if cur is not None and sw_com._doc_type(cur) == sw_com.SW_DOC_PART:
                model_doc = cur
        if model_doc is None and bool(args.get("markModel", False)):
            log("drawing_annotate: markModel=true 但没找到已打开的模型，跳过补标记")

    result = sw_com.drawing_import_dimensions(
        drw,
        view_name=args.get("view"),
        all_views=bool(args.get("allViews", True)),
        types=int(args.get("types", 32768)),
        eliminate_duplicates=bool(args.get("eliminateDuplicates", True)),
        model_doc=model_doc,
        mark_model=bool(args.get("markModel", False)),
    )
    result["ok"] = True
    result["drawing"] = sw_com.doc_title(drw)

    if bool(args.get("fixDiameterSymbols", True)):
        try:
            result["diameterSymbols"] = sw_com.drawing_normalize_diameter_symbols(
                drw, font_name=str(args.get("diameterFont") or "Arial"))
        except Exception as exc:  # noqa: BLE001
            result["diameterSymbols"] = {"error": "%s: %s" % (
                type(exc).__name__, str(exc)[:140])}

    if bool(args.get("mergeSameDia", False)):
        try:
            result["merge"] = sw_com.drawing_merge_diameter_annotations(
                drw, float(args.get("diaToleranceMm", 0.01)), model_doc=model_doc)
        except Exception as exc:  # noqa: BLE001
            result["merge"] = {"error": "%s: %s" % (
                type(exc).__name__, str(exc)[:140])}
    return result


@op
def drawing_section(args):
    """在父视图上画剖切线并生成剖视图。

    args:
      parentView: 父视图名（如「工程图视图1」），会先激活。
      line: 剖切线两端（父视图模型坐标 mm）：[[x1,y1],[x2,y2]] 或 [x1,y1,x2,y2]。
      place: 剖视图中心图纸坐标 [x,y] mm（notAligned=true 时生效）。
      label: 剖视标签，默认 "A"（生成「剖面视图 A-A」）。
      depthMm: 沿剖切方向贯穿深度，默认 200；必须大于模型该方向尺寸，传 0 会空剖。
      notAligned: 默认 true，自由放置到 place；false 则与父视图投影对齐（会忽略 place
                  并吸附到父视图投影位置，可能重叠）。
      reverse: 默认 false；true 翻转剖切方向。
      autoHatch: 默认 true，自动剖面线。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    parent_view = _need(args, "parentView")
    line = _need(args, "line")
    place = _need(args, "place")

    result = sw_com.drawing_create_section(
        drw,
        parent_view=str(parent_view),
        line_mm=line,
        place_mm=place,
        label=str(args.get("label") or "A"),
        depth_mm=float(args.get("depthMm", 200.0)),
        not_aligned=bool(args.get("notAligned", True)),
        reverse=bool(args.get("reverse", False)),
        auto_hatch=bool(args.get("autoHatch", True)),
    )
    result["ok"] = True
    result["drawing"] = sw_com.doc_title(drw)
    return result


@op
def drawing_export(args):
    """把当前工程图导出为 DXF / DWG / PDF（激光切割、线切割外协下料）。

    args:
      path: 目标全路径，扩展名决定格式（.dxf/.dwg/.pdf）。
      format: 可选 dxf/dwg/pdf；不给则按 path 扩展名推断。
      overwrite: 默认 true（覆盖旧文件；SaveAs 内部另有备份回滚）。
      doc: 目标图纸，留空用当前活动文档。

    DXF 是文本格式，额外回传 entities（LINE/CIRCLE/ARC/DIMENSION 等计数），
    用于确认导出的是带几何的图纸而不是空壳；DWG 为二进制，只回字节数。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)

    path = str(args.get("path") or "").strip()
    if not path:
        raise sw_com.SwError("BAD_REQUEST：导出必须给 path（.dxf/.dwg/.pdf）")
    path = _abs_path(path)

    fmt = str(args.get("format") or "").strip().lower()
    if not fmt:
        ext = os.path.splitext(path)[1].lstrip(".").lower()
        fmt = {"dxf": "dxf", "dwg": "dwg", "pdf": "pdf"}.get(ext, ext)
    if fmt not in ("dxf", "dwg", "pdf"):
        raise sw_com.SwError(
            "BAD_REQUEST：format 只支持 dxf/dwg/pdf，收到 %r" % fmt)

    want_ext = "." + fmt
    if os.path.splitext(path)[1].lower() != want_ext:
        path = os.path.splitext(path)[0] + want_ext

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.exists(path) and not bool(args.get("overwrite", True)):
        raise sw_com.SwError(
            "FILE_EXISTS：目标已存在 %s（overwrite=true 可覆盖）" % path)

    result = _extension_save_as(drw, path)
    if not result.get("ok"):
        raise sw_com.SwError(
            "EXPORT_FAILED：导出 %s 失败（错误 %s / 警告 %s）"
            % (path, result.get("errors"), result.get("warnings")))

    out = {
        "ok": True,
        "drawing": sw_com.doc_title(drw),
        "path": path,
        "format": fmt,
        "bytes": result.get("bytes") or (
            os.path.getsize(path) if os.path.exists(path) else 0),
    }
    if fmt == "dxf":
        out["entities"] = _count_dxf_entities(path)
    return out
