# -*- coding: utf-8 -*-
"""
工程图增强：标题栏联动、模型尺寸自动导入、剖视图。

与 ops_document.drawing（出四视图）配套，三个 op 都作用在**当前活动的工程图文档**上
（出图后活动文档就是图纸）。底层实机结论见 sw_com.py 工程图增强段注释。

  drawing_title    图纸比例复位 + 名称/代号/材料写入标题栏（图纸级/模型级双写）
  drawing_annotate InsertModelAnnotations4 导入已标记尺寸（可选先批量补标记）
  drawing_section  激活父视图画剖切线并生成剖视图（depth 必须贯穿、notAligned 自由落位）
  drawing_review   只读图面自检（比例/越界/原始文本 token/模型尺寸导入状态）

约定：本文件只做参数解析与结果整理，COM 细节在 sw_com.py / drawing_review.py；不跨包 import。
"""

import os
import re
import sys
import tempfile

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import sw_com
import drawing_review as drawing_review_impl
import dxf_svg
import drawing_tech_template as drawing_tech_impl
import tolerance_spec
import view_rules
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


def _pdf_text_normalize(text):
    """PDF 抽取文字归一：Ø 落成 Θ/Φ/⌀、数字间 x/X、行内空格/拆行。

    保留行分隔符（每行内去空白），避免把相邻两条独立标注粘成
    ``3×M8M62×Ø11`` 后误判成重复 M8；同一标注行内拆开仍会拼回。
    """
    s = "" if text is None else str(text)
    s = (s.replace("Θ", "Ø").replace("Φ", "Ø")
         .replace("⌀", "Ø").replace("∅", "Ø"))
    lines = []
    for line in s.replace("\r", "\n").split("\n"):
        line = re.sub(r"(?<=\d)\s*[xX]\s*(?=\d|M)", "×", line)
        line = re.sub(r"\s+", "", line)
        if line:
            lines.append(line)
    return "\n".join(lines)


def _verify_merge_text_pdf(drw, merge):
    """T42：合并后导出临时 PDF，回读图面真实文字，确认 3×M8 等确实生效。

    只数尺寸条数无法发现 ``3×M8M8`` / ``3×ØM8``；这里独立给 textVerified
    （true/false/null）与 textErrors。若环境无 PDF 导出/PyMuPDF，textVerified
    保持 null（不可伪称已验证），不抛错打断已完成的合并。
    """
    if not isinstance(merge, dict) or not merge.get("groups"):
        return merge
    merge.setdefault("textErrors", [])
    pdf_path = os.path.join(
        tempfile.gettempdir(),
        "sw_forge_merge_%s.pdf" % os.getpid())
    try:
        result = _extension_save_as(drw, pdf_path)
        if not result.get("ok"):
            merge["textVerified"] = None
            merge["textVerify"] = {
                "source": "pdf", "available": False,
                "error": "PDF 导出失败（错误 %s / 警告 %s）"
                         % (result.get("errors"), result.get("warnings")),
            }
            return merge
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:  # noqa: BLE001
            try:
                import fitz  # type: ignore
            except Exception as exc:  # noqa: BLE001
                merge["textVerified"] = None
                merge["textVerify"] = {
                    "source": "pdf", "available": False,
                    "error": "缺少 PyMuPDF，无法回读 PDF 文字: %s"
                             % str(exc)[:100],
                }
                return merge
        doc = fitz.open(pdf_path)
        try:
            raw = "\n".join(page.get_text() for page in doc)
        finally:
            try:
                doc.close()
            except Exception:  # noqa: BLE001
                pass
        compact = _pdf_text_normalize(raw)
        missing = []
        bad = []
        for g in merge.get("groups") or []:
            expected = _pdf_text_normalize(g.get("text") or "")
            if not expected:
                continue
            if g.get("isThread"):
                pat = re.escape(expected) + r"(?![0-9A-Za-z×])"
            else:
                pat = re.escape(expected) + r"(?![0-9.])"
            if not re.search(pat, compact):
                missing.append(expected)
            spec = _pdf_text_normalize(g.get("threadSpec") or "")
            if g.get("isThread") and spec:
                candidates = [expected + spec]
                if spec in expected:
                    candidates.append(expected.replace(spec, "Ø" + spec))
                for cand in candidates:
                    if cand in compact and cand not in bad:
                        bad.append(cand)
        if missing or bad:
            merge["textVerified"] = False
            errs = ["PDF 未找到标注文字 %s" % m for m in missing]
            errs += ["PDF 出现异常标注文字 %s" % b for b in bad]
            merge["textErrors"] = list(merge.get("textErrors") or []) + errs
            merge["verified"] = False
        else:
            merge["textVerified"] = True
        merge["textVerify"] = {
            "source": "pdf", "available": True,
            "expected": [g.get("text") for g in merge.get("groups") or []],
            "missing": missing, "bad": bad,
        }
        return merge
    except Exception as exc:  # noqa: BLE001
        merge["textVerified"] = None
        merge["textVerify"] = {
            "source": "pdf", "available": False,
            "error": "%s: %s" % (type(exc).__name__, str(exc)[:140]),
        }
        return merge
    finally:
        for p in (pdf_path, pdf_path + ".bak"):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass


def op(cls=None):
    """注册装饰器（与文档类 op 同款）。"""
    def wrap(func):
        OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
        return func
    if callable(cls):
        return wrap(cls)
    return wrap


def _model_path(args, drw):
    """显式 model 优先；否则从图纸引用模型取路径（取不到返回 None）。

    实机 SW2025 后期绑定下 DrawingDoc.GetModelPath 不存在（抛
    ``<unknown>.GetModelPath``），旧 try/except 直接吞成 None，导致
    drawing_annotate 的 mergeSameDia 拿不到 model_doc、自动螺纹标注被
    误当光孔拼成 ``3×Ø7.8``。这里改用已验证的 drawing_referenced_model。
    """
    model = str(args.get("model") or "").strip()
    if model:
        return _abs_path(model)
    try:
        ref = sw_com.drawing_referenced_model(drw)
        if isinstance(ref, dict) and ref.get("path"):
            return _abs_path(str(ref["path"]))
    except Exception:  # noqa: BLE001
        pass
    return None


@op
def drawing_title(args):
    """复位图纸比例并写标题栏「名称/代号/材料」。

    args:
      name/code/material: 标题栏字段（gb_a2/gb_a4 标题栏实际是 $PRPSHEET
        链接注释，值最终由 drawing_title_notes 直接写入 INote 并回读确认）
      scale: 图纸比例，默认 1.0；支持数值（0.5）或比例字符串（"1:2"/"2:1"，
        按 Sheet.SetScale 的分子/分母写入，标题栏不会再显示 "0.5,0.5"）
      model: 模型文件路径（可选，用于模型级属性双写；不给则只写图纸级+标题栏注释）
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    model_path = _model_path(args, drw)

    out = {"ok": True, "drawing": sw_com.doc_title(drw)}

    scale = args.get("scale", 1.0)
    if scale is not None:
        try:
            out["sheetScale"] = sw_com.drawing_set_sheet_scale(drw, scale)
        except Exception as exc:  # noqa: BLE001
            out["sheetScale"] = {"error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}

    if any(args.get(k) not in (None, "") for k in ("name", "code", "material")):
        links = sw_com.drawing_link_title(
            drw,
            name=args.get("name"),
            code=args.get("code"),
            material=args.get("material"),
            model_path=model_path,
            sw=sw,
        )
        out["titleLinks"] = links
        notes = links.get("notes") if isinstance(links, dict) else None
        out["titleApplied"] = bool(notes.get("verified")) if isinstance(notes, dict) else False
        if isinstance(notes, dict) and notes.get("unresolvedFields"):
            out["titleWarning"] = ("标题栏注释未找到或未回读成功：%s"
                                   % "、".join(notes.get("unresolvedFields") or []))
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
            _verify_merge_text_pdf(drw, result.get("merge"))
        except Exception as exc:  # noqa: BLE001
            result["merge"] = {"error": "%s: %s" % (
                type(exc).__name__, str(exc)[:140])}
    return result


@op
def drawing_pick(args):
    """拾取工程图视图里的可标注实体（为建尺寸准备选择器）。

    args:
      view: 视图名（如「工程图视图1」）；空=图纸里第一个模型视图。
      types: ["EDGE"] / ["EDGE","VERTEX"] / ["SKETCHSEG"]，默认 ["EDGE"]
             （type 码取自 swSelectType_e：1 边 / 2 面 / 3 顶点 / 10 草图段）。
      resolve: none（只给句柄）/ lazy（默认，只解前 resolveLimit 条）/ all。
      resolveLimit: lazy 模式解析上限，默认 48（端点解析 ≈121ms/条）。
      nearMm: [x, y] 图纸 mm，按"点到线段距离"排序并附 nearDistMm；
              给了它就会自动升级成 resolve=all（不解析就没有坐标）。
      tolMm: nearMm 的命中容差，默认 2.0 mm。
      direction: any / h / v，按图纸方向过滤（同样自动升级成 all）。
      minLengthMm / maxLengthMm: 按图纸长度过滤。

    回包 entities 里每条带 type/index/entityId；解析过的额外带
    ptsMm（图纸 mm 两端点）/lengthMm/dir/radiusMm/circle。
    真要用它建尺寸时，把 {"type":"EDGE","index":N} 喂给 drawing_dimension 即可。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    return sw_com.drawing_pick(
        drw,
        view_name=str(args.get("view") or ""),
        types=args.get("types") or ["EDGE"],
        resolve=str(args.get("resolve") or "lazy"),
        resolve_limit=int(args.get("resolveLimit", 48)),
        near_mm=args.get("nearMm") or args.get("near_mm"),
        tol_mm=float(args.get("tolMm", 2.0)),
        direction=str(args.get("direction") or "any"),
        min_length_mm=args.get("minLengthMm"),
        max_length_mm=args.get("maxLengthMm"),
    )


@op
def drawing_dimension(args):
    """在工程图视图上建一条**真驱动**尺寸（不是只读注释）。

    args:
      view: 目标模型视图名（不给则取第一个模型视图）。
      a: 实体选择器，{"type":"EDGE","index":N} 或 {"pointMm":[x,y]}。
      b: 第二条实体选择器（diameter/radius 不需要）。
      kind: auto（默认）/ horizontal / vertical / diameter / radius。
      textMm: 文字落点 [x, y]（图纸 mm）；不给取所选几何中点。
      offsetMm: 在默认落点上再叠的偏移 [dx, dy]。
      expectMm: 期望值（mm）；给了就回读 SystemValue×1000 自检，
                超差自动删掉刚建这条并报 DIM_VALUE_MISMATCH。
      tolMm: 期望容差，默认 0.05 mm。
      prefix / suffix: 可选，前缀/后缀文字（如 prefix="3×" 或 suffix="M8"）；
                不给则自动归一 <MOD-DIAM>→Ø、<MOD-RADIUS>→R、TRUE R→R、ØM8→M8。
      text: 可选，整条显示文字覆盖；不能与 prefix/suffix 同时给。
      fontName: 含 Ø/R 时局部文字字体，默认 Arial（不写文档全局字体）。
      items: 可选批量模式（数组），每项字段同单条 view/a/b/kind/textMm/offsetMm/
             expectMm/tolMm/prefix/suffix/text/fontName；整批复用视图/几何缓存与
             尺寸快照，只切换一次输入弹窗开关；默认单项失败继续并记入 failed，
             stopOnError=true 遇错即停。items 存在时忽略顶层 a/b（顶层 view/kind/
             tolMm/fontName 作为默认值）。

    内置闸门：建尺寸前把 swInputDimValOnCreate（=10）关掉（finally 恢复），
    选中态用 Select4 + GetSelectedObjectCount2 双校验，双实体必须同源，
    新尺寸按 FullName 差分锁定后再 SetPosition；T42 建完后自动归一符号并回读，
    文字写入失败会删掉刚建尺寸并报 DIM_TEXT_FAILED（回包带 dimensionText）。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    items = args.get("items")
    if items is not None:
        if not isinstance(items, list) or not items:
            raise sw_com.SwError("BAD_REQUEST：items 必须是非空数组")
        return sw_com.drawing_dimension_batch(
            drw,
            items,
            view_name=str(args.get("view") or ""),
            kind=str(args.get("kind") or "auto"),
            tol_mm=float(args.get("tolMm") if args.get("tolMm") is not None
                         else args.get("tol_mm", 0.05)),
            font_name=str(args.get("fontName") or args.get("font_name") or "Arial"),
            stop_on_error=bool(args.get("stopOnError") if args.get("stopOnError") is not None
                               else args.get("stop_on_error", False)),
            app=sw,
        )
    return sw_com.drawing_dimension(
        drw,
        a=args.get("a"),
        b=args.get("b"),
        kind=str(args.get("kind") or "auto"),
        text_mm=args.get("textMm") or args.get("text_mm"),
        # 2026-12-14 修：SKILL.md 与题面里写的是 snake_case（expect_mm / tol_mm），
        # 代码原来只认驼峰，传了 expect_mm 会被静默丢掉（回包 expectMm=null,
        # expectationApplied=false），自检等于没做。#4 手轮那 4 条尺寸全中这招。
        expect_mm=(args.get("expectMm") if args.get("expectMm") is not None
                   else args.get("expect_mm")),
        tol_mm=float(args.get("tolMm") if args.get("tolMm") is not None
                     else args.get("tol_mm", 0.05)),
        view_name=str(args.get("view") or ""),
        app=sw,
        offset_mm=args.get("offsetMm"),
        prefix=args.get("prefix"),
        suffix=args.get("suffix"),
        text=args.get("text"),
        font_name=str(args.get("fontName") or args.get("font_name") or "Arial"),
    )


@op
def drawing_dimensions(args):
    """工程图尺寸清单：list / delete / move / arrange（含图纸视图上的草图尺寸）。

    args:
      action: list（默认）/ delete / move / arrange
      view: 只处理这个视图里的尺寸（空=全图）
      name / names: delete/move 的目标尺寸名（FullName，如 "D1@图纸1"）
      positionMm: move 的新文字落点 [x, y]（图纸 mm）
      includeSheet: 默认 true（图纸视图 = 图纸本身上的尺寸，老口径会漏）
      withPosition: list 时是否回读文字落点，默认 true
      dryRun: arrange 时只算方案不改位置（默认 false）
      fontHeightMm / spacingMm / marginMm: arrange 文字框估算与边距
      avoidTitleBlock: arrange 时把右下标题栏预留区当硬障碍（默认 true）
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    return sw_com.drawing_dimensions(
        drw,
        action=str(args.get("action") or "list"),
        view_name=str(args.get("view") or ""),
        name=str(args.get("name") or ""),
        names=args.get("names"),
        position_mm=args.get("positionMm") or args.get("position_mm"),
        include_sheet=bool(args.get("includeSheet", True)),
        with_position=bool(args.get("withPosition", True)),
        dry_run=bool(args.get("dryRun", False)),
        font_height_mm=float(args.get("fontHeightMm", 3.5)),
        spacing_mm=float(args.get("spacingMm", 1.5)),
        margin_mm=float(args.get("marginMm", 5.0)),
        avoid_title_block=bool(args.get("avoidTitleBlock", True)),
    )


def _prepare_tolerance_spec(args, drw, sw):
    """归一化请求；单孔配合缺名义尺寸时先读尺寸当前值再查 GB 表。"""
    args_eff = dict(args)
    try:
        single_zone = tolerance_spec.single_zone_grade(args_eff)
        nominal_raw = args_eff.get("nominalMm", args_eff.get("nominal_mm"))
        if single_zone and nominal_raw in (None, ""):
            name = str(args_eff.get("name") or "").strip()
            if not name:
                raise ValueError("必须给 name（尺寸 FullName，可先用 sw_dwg_dimensions action=list 查）")
            probe = sw_com.drawing_tolerance(
                drw, action="get", name=name, spec={"action": "get", "name": name})
            if probe.get("dimValueMm") not in (None, "", 0):
                args_eff["nominalMm"] = probe["dimValueMm"]
        return tolerance_spec.normalize_request(args_eff)
    except ValueError as exc:
        raise sw_com.SwError("BAD_REQUEST：%s" % exc)


def _attach_tolerance_gb(result, spec, tol):
    """按单孔/配合结果补充 equivalent 与 GB 极限偏差信息。"""
    if spec.get("singleZone"):
        gb = spec.get("gbEquivalent") or {}
        result["equivalent"] = {
            "kind": "bilateral",
            "requestedFit": spec.get("singleZone"),
            "lowerMm": spec.get("minMm"),
            "upperMm": spec.get("maxMm"),
            "reason": "SW SetFitValues 需孔/轴成对；单孔按 GB/T 1800.2 查表转等效双边偏差",
        }
        result["gb"] = {
            "status": "ok",
            "std": gb.get("std"),
            "nominalMm": spec.get("nominalMm"),
            "hole": gb,
            "shaft": None,
            "singleZone": True,
            "zone": spec.get("singleZone"),
            "fit": spec.get("singleZone"),
        }
        return
    if not result.get("ok"):
        return
    if tol.get("type") in (8, 9) and tol.get("hole") and tol.get("shaft"):
        hole, shaft = tol["hole"], tol["shaft"]
    elif spec.get("kind") in ("fit", "fit_only"):
        hole, shaft = spec.get("hole"), spec.get("shaft")
    else:
        return
    result["gb"] = tolerance_spec.resolve_fit_gb(
        hole, shaft, spec.get("nominalMm") or result.get("dimValueMm"))


@op
def drawing_tolerance(args):
    """给工程图上的真实尺寸写/读尺寸公差或配合代号（IDimensionTolerance）。

    args:
      action: set（默认）/ get / clear
      name: 目标尺寸 FullName（先用 sw_dwg_dimensions action=list 查）
      kind: symmetric（±value）/ bilateral（upper+lower）/ limit（upper+lower）
            / fit（hole+shaft 或 fit="H7/g6"）/ basic / clear
      value: 对称公差 ±值（mm）
      upper / lower: 上/下偏差（mm，带符号；下偏差 <= 上偏差）
      hole / shaft: 配合代号（如 H7 / g6）；也可用 fit="H7/g6"
      fitOnly: 单孔公差带（如 "H8"），或只给 hole="H8" 不给 shaft；按 GB/T 1800.2
               查表转等效双边上下偏差写入，回包 equivalent/gb 标明等效关系
      fitMode: withTol（默认，swTolType=8 Fit with tolerance）/ symbolOnly（swTolType=7
               Fit，仅配合代号；SW2025 实测两者 PDF 图面均显示 H7/g6，孔轴偏差看回包/GB 表）
      nominalMm: 查 GB/T 1800.2 用的名义尺寸；省略取尺寸当前值（fit/单孔等效时）
      doc: 工程图文档；省略用活动文档

    写后强制回读，不一致会回滚并报 TOL_READBACK_MISMATCH。
    配合代号命中 GB/T 1800.2 表时，回包附 gb（孔/轴极限偏差与间隙/过盈范围）。
    单孔 H8 当前无原生“仅单代号”写法：写的是等效双边偏差，tolerance 回读为
    bilateral（上/下偏差），fitDisplay/requestedKind/equivalent 保留原请求语义。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    spec = _prepare_tolerance_spec(args, drw, sw)
    result = sw_com.drawing_tolerance(
        drw,
        action=spec["action"],
        name=spec["name"],
        spec=spec,
        nominal_mm=spec.get("nominalMm"),
    )
    tol = result.get("tolerance") or result.get("after") or {}
    _attach_tolerance_gb(result, spec, tol)
    return result
    # 2027-01-01 已进行优化 fp=d948f1d6



@op
def drawing_roughness(args):
    """表面粗糙度符号（ISFSymbol）：add / list / delete（原生符号，不盖文字）。

    args:
      action: add（默认）/ list / delete
      ra: 粗糙度值（μm，如 3.2 → "Ra 3.2"）
      text: 直接给粗糙度文本（如 "Ra 3.2"），优先于 ra
      symbolType: basic / machining（默认）/ no_machining
      target: 视图实体选择器 {"type":"EDGE","index":N}（先用 sw_dwg_pick）
              给了就挂到边上并带引线；不给 = 独立符号，必须给 positionMm
      positionMm: 符号标注位置 [x,y] 图纸 mm；挂接时省略默认落在边中点右上 12mm
      offsetMm: 挂接时在边中点上的偏移 [dx,dy]
      view: 目标视图名（省略 = 第一个模型视图/列表不过滤）
      name / names: delete 的标注名（action=list 返回）
      doc: 工程图文档；省略用活动文档
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    return sw_com.drawing_roughness(
        drw,
        action=str(args.get("action") or "add"),
        name=str(args.get("name") or ""),
        names=args.get("names"),
        ra=args.get("ra"),
        text=str(args.get("text") or ""),
        symbol_type=args.get("symbolType", args.get("symbol_type", "machining")),
        target=args.get("target"),
        view_name=str(args.get("view") or ""),
        position_mm=args.get("positionMm", args.get("position_mm")),
        offset_mm=args.get("offsetMm", args.get("offset_mm")),
    )


@op
def drawing_datum(args):
    """工程图基准标签（IDatumTag）：add / list / delete，支持 A/B/C 等标签。

    args:
      action: add（默认）/ list / delete
      label: 基准字母/代号（默认 A；1-4 位字母数字，如 A/B/C）
      target: 视图实体选择器 {"type":"EDGE","index":N}（add 必填）
      view: 目标视图名（省略 = 第一个模型视图）
      positionMm: 可选标注位置 [x,y] 图纸 mm（挂接标签实际落点以回读为准）
      displayStyle: 可选显示样式 square / round_gb；省略保持默认
      name / names: delete 的标注名（action=list 返回）
      doc: 工程图文档；省略用活动文档
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    return sw_com.drawing_datum(
        drw,
        action=str(args.get("action") or "add"),
        name=str(args.get("name") or ""),
        names=args.get("names"),
        label=args.get("label", "A"),
        target=args.get("target"),
        view_name=str(args.get("view") or ""),
        position_mm=args.get("positionMm", args.get("position_mm")),
        display_style=args.get("displayStyle", args.get("display_style")) or "",
    )


@op
def drawing_gtol(args):
    """工程图形位公差框（IGtol/GtolFrame XML）：add / list / delete。

    args:
      action: add（默认）/ list / delete
      characteristic: 公差特性（straightness/flatness/... 或中文名）
      tolerance: 公差值（如 0.015；必须显式给）
      diameter: 是否圆柱公差带（默认 false）
      datums: 顺序基准列表（如 ["A"]；形状公差不能给）
      materialCondition: 可选 M / L / S（仅带直径的位置度/直线度）
      target: 视图边实体选择器 {"type":"EDGE","index":N}（add 必填）
      positionMm: 标注位置 [x,y] 图纸 mm（add 挂边必填）
      view: 目标视图名（省略 = 第一个模型视图）
      name / names: delete 的标注名（action=list 返回）
      doc: 工程图文档；省略用活动文档
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    return sw_com.drawing_gtol(
        drw,
        action=str(args.get("action") or "add"),
        name=str(args.get("name") or ""),
        names=args.get("names"),
        characteristic=str(args.get("characteristic") or ""),
        tolerance=args.get("tolerance"),
        diameter=bool(args.get("diameter", False)),
        datums=args.get("datums"),
        material_condition=args.get("materialCondition", args.get("material_condition")),
        target=args.get("target"),
        view_name=str(args.get("view") or ""),
        position_mm=args.get("positionMm", args.get("position_mm")),
    )


@op
def drawing_review(args):
    """工程图图面自检（只读、无弹窗、不改图不保存）。

    args:
      doc: 目标图纸（名或路径）；留空用当前活动文档。
      marginMm: 视图离纸边的安全边，默认 4.0 mm（0=只按纸边判越界）。
      includeModelDims: 默认 true；只读扫描参考模型已标记/未标记尺寸，
                        对照当前图纸是否已导入（不改 MarkedForDrawing）。
      scaleTol: 视图比例一致性容差，默认 0.0001。
      limit: 问题里列出的尺寸名上限，默认 30。
      expectedViewCount / expectedViews: 期望模型视图数量/名称列表；用于出图验收，
                        比如四视图传 expectedViewCount=4，缺视图会报 VIEW_MISSING。
      expectTitle: {"name":"...","code":"...","material":"..."} 或中文键
                        {"名称":"...","代号":"...","材料":"..."}；给了就核对标题栏
                        注释里是否出现期望值，同时始终检测占位文字（图样名称/
                        图样代号/<未指定>）和未解析的 $PRP 链接。
      budgetMs: 总耗时预算 ms，默认 80000；按「已用+预计」提前跳过慢阶段
      （modelDims 预计 120s / titleBlock 预计 15s），避免进入 COM 后才被桥超时杀掉；
      0=不限（桥预算默认 300s，可用 args.budget_s 覆盖）。
                回包 timing.skippedPhases 与 summary.partial=true；0=不限预算。
                （视图/尺寸主检查始终执行；模型对照慢时可 includeModelDims=false 快检。）

    检查七类：视图数量/名称完整性、视图比例一致性与图纸比例对照、视图轮廓是否
    超出图框/纸张、尺寸文本是否残留 <MOD-DIAM>/<MOD-RADIUS> 等原始 token、
    模型已标记尺寸是否已导入、标题栏占位/期望字段、标题栏注释可读性。返回
    checks 分项 + issues + summary，可直接给 agent 做收尾自检。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    if sw_com._doc_type(drw) != sw_com.SW_DOC_DRAWING:
        raise sw_com.SwError(
            "BAD_REQUEST：drawing_review 只对工程图有效（当前是 %s）"
            % sw_com.DOC_TYPE_NAMES.get(sw_com._doc_type(drw), "未知"))
    expected_views = args.get("expectedViews", args.get("expected_views"))
    if isinstance(expected_views, str):
        expected_views = [x.strip() for x in expected_views.split(",") if x.strip()]
    exp_count = args.get("expectedViewCount", args.get("expected_view_count"))
    expect_title = args.get("expectTitle", args.get("expect_title"))
    if exp_count is None and isinstance(expected_views, (list, tuple)):
        exp_count = len(expected_views)
    budget_raw = args.get("budgetMs", args.get("budget_ms", 80000))
    try:
        budget_ms = float(budget_raw) if budget_raw is not None else 80000.0
    except (TypeError, ValueError):
        budget_ms = 80000.0
    return drawing_review_impl.review_drawing(
        drw,
        margin_mm=float(args.get("marginMm") if args.get("marginMm") is not None
                        else args.get("margin_mm", 4.0)),
        include_model_dims=bool(args.get("includeModelDims",
                                         args.get("include_model_dims", True))),
        scale_tol=float(args.get("scaleTol", 0.0001)),
        limit=int(args.get("limit", 30)),
        expected_views=expected_views if isinstance(expected_views, (list, tuple)) else None,
        expected_view_count=int(exp_count) if exp_count is not None else None,
        expect_title=expect_title if isinstance(expect_title, dict) else None,
        budget_ms=budget_ms,
    )


def _section_label_matches(row, label):
    """剖视记录是否属于给定 label（优先原生 label，其次名称兜底）。"""
    want = str(label or "").strip().upper()
    if not want:
        return False
    got = str((row or {}).get("label") or "").strip().upper()
    if got and got == want:
        return True
    name = str((row or {}).get("name") or "").upper()
    return ("剖面视图 %s-%s" % (want, want)) in name or ("SECTION %s-%s" % (want, want)) in name


def _find_section_object(drw, created_name, label):
    """建后按名称/父子与 label 找刚建的剖视图对象。"""
    views = sw_com._view_objects_by_name(drw) or {}
    obj = views.get(str(created_name or ""))
    if obj is not None:
        return obj
    for name, candidate in views.items():
        try:
            info = sw_com.read_derived_view(candidate)
        except Exception:  # noqa: BLE001
            continue
        if info.get("kind") == "section" and _section_label_matches({"name": name, **info}, label):
            return candidate
    return None


@op
def drawing_section(args):
    """在父视图上画剖切线并生成剖视图（含 list/delete 与安全回滚）。

    args:
      action: create（默认）/ list / delete。
      parentView: 父视图名（如「工程图视图1」），会先激活。
      line: 剖切线两端（父视图模型坐标 mm）：[[x1,y1],[x2,y2]] 或 [x1,y1,x2,y2]。
      place: 剖视图中心图纸坐标 [x,y] mm（notAligned=true 时生效）。
      label: 剖视标签，默认 "A"（生成「剖面视图 A-A」）。
      depthMm: 沿剖切方向贯穿深度，默认 200；必须大于模型该方向尺寸，传 0 会空剖。
      notAligned: 默认 true，自由放置到 place；false 则与父视图投影对齐（会忽略 place
                  并吸附到父视图投影位置，可能重叠）。
      reverse: 默认 false；true 翻转剖切方向。
      autoHatch: 默认 true，自动剖面线。
      replaceExisting: 默认 false；同 label 已存在剖视时默认报 SECTION_LABEL_EXISTS，
                       true 则先删除同名旧剖视再重建（幂等替换）。
      allowEmptyHatch: 默认 false；autoHatch=true 且回读 hatch=0 时默认删除新剖视并报
                       SECTION_NO_HATCH（可见失败/回滚），只有显式 true 才保留并回 warning。
      viewName / name: action=delete 时可直接指定要删的剖视图名；只给 label 则删同 label 的剖视。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)
    action = str(args.get("action") or "create").strip().lower()
    if action in ("list", "ls"):
        rows = sw_com.drawing_list_sections(drw)
        return {
            "ok": True,
            "action": "list",
            "drawing": sw_com.doc_title(drw),
            "count": len(rows),
            "sections": rows,
        }
    if action in ("delete", "remove"):
        want_name = str(args.get("viewName") or args.get("name") or "").strip()
        label = str(args.get("label") or "").strip()
        rows = sw_com.drawing_list_sections(drw)
        targets = []
        if want_name:
            if not any(r.get("name") == want_name for r in rows):
                raise sw_com.SwError(
                    "NOT_SECTION_VIEW：%s 不是当前图纸里的剖视图（可用 action=list 查看）" % want_name)
            targets = [want_name]
        elif label:
            targets = [r["name"] for r in rows if _section_label_matches(r, label)]
        else:
            raise sw_com.SwError("BAD_REQUEST：delete 需要 label 或 viewName/name")
        removed, failed = [], []
        for name in targets:
            rb = sw_com.drawing_delete_view(drw, name)
            if rb.get("ok"):
                removed.append(name)
            else:
                failed.append({"name": name, "rollback": rb})
        if failed:
            err = sw_com.SwError(
                "SECTION_DELETE_FAILED：删除剖视失败：%s"
                % "；".join("%s(%s)" % (f["name"], (f.get("rollback") or {}).get("error") or "未知")
                           for f in failed))
            err.data = {"action": "delete", "removed": removed, "failed": failed}
            raise err
        return {
            "ok": True,
            "action": "delete",
            "drawing": sw_com.doc_title(drw),
            "removed": removed,
            "removedCount": len(removed),
        }

    parent_view = _need(args, "parentView")
    line = _need(args, "line")
    place = _need(args, "place")
    label = str(args.get("label") or "A").strip() or "A"
    auto_hatch = bool(args.get("autoHatch", True))
    allow_empty_hatch = bool(args.get("allowEmptyHatch", False))
    replace_existing = bool(args.get("replaceExisting", False))
    depth_mm = float(args.get("depthMm", 200.0))

    # 同 label 冲突保护：默认明确报错，不悄悄追加同名「剖面视图 A-A」。
    existing_sections = sw_com.drawing_list_sections(drw)
    same_label = [r for r in existing_sections if _section_label_matches(r, label)]
    replaced = []
    if same_label:
        existing_names = [str(r.get("name") or "") for r in same_label]
        if not replace_existing:
            err = sw_com.SwError(
                "SECTION_LABEL_EXISTS：label=%s 的剖视已存在（%s）；若要覆盖请传 "
                "replaceExisting=true，或先用 action=delete 删除旧剖视"
                % (label, "、".join(existing_names)))
            err.data = {"label": label, "existing": same_label,
                        "hint": "replaceExisting=true 或 action=delete(label/viewName)"}
            raise err
        failed = []
        for old_name in existing_names:
            rb = sw_com.drawing_delete_view(drw, old_name)
            if rb.get("ok"):
                replaced.append(old_name)
            else:
                failed.append({"name": old_name, "rollback": rb})
        if failed:
            err = sw_com.SwError(
                "SECTION_DELETE_FAILED：替换前删除旧剖视失败：%s"
                % "；".join("%s(%s)" % (f["name"], (f.get("rollback") or {}).get("error") or "未知")
                           for f in failed))
            err.data = {"label": label, "replaced": replaced, "failed": failed}
            raise err

    # T28 写前校验（#102 第①条）：剖切线端点必须落在父视图 outline 内，最多外延 4 mm。
    # 图纸点 ≈ 视图 Position + 模型点 × 视图比例，带旋转/裁剪时会偏，所以默认 warn 只告警。
    try:
        outline_mode = view_rules.normalize_mode(
            args.get("outlineGate", args.get("outline_gate")), default="warn")
    except ValueError as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s" % exc) from exc
    parent_info = None
    try:
        for item in (sw_com._drawing_views(drw) or []):
            if str(item.get("name") or "") == str(parent_view):
                parent_info = item
                break
    except Exception:  # noqa: BLE001
        parent_info = None
    outline_gate = view_rules.check_section_inside(
        line, parent_info or {}, outline_mode,
        margin_mm=float(args.get("outlineMarginMm", view_rules.DEFAULT_OUTLINE_MARGIN_MM)),
        model_center_mm=args.get("modelCenterMm"))
    if outline_gate["status"] == "fail":
        raise sw_com.SwError(
            "SECTION_OUTSIDE_PARENT_VIEW：%s。%s"
            % (outline_gate["detail"], outline_gate["advice"]))

    result = sw_com.drawing_create_section(
        drw,
        parent_view=str(parent_view),
        line_mm=line,
        place_mm=place,
        label=label,
        depth_mm=depth_mm,
        not_aligned=bool(args.get("notAligned", True)),
        reverse=bool(args.get("reverse", False)),
        auto_hatch=auto_hatch,
    )
    result["ok"] = True
    result["drawing"] = sw_com.doc_title(drw)
    result["outlineGate"] = outline_gate
    if replaced:
        result["replaced"] = replaced
    # T28 ③：建后回读（父子关系/label/位置/剖面线/可见几何），不一致只报不删视图
    try:
        obj = _find_section_object(drw, result.get("name"), label)
        if obj is not None:
            evidence = sw_com.read_derived_view(obj)
            result["verify"] = sw_com.verify_derived(
                {"kind": "section", "parentName": str(parent_view),
                 "label": label, "positionMm": place},
                evidence)
            result["verify"]["evidence"] = evidence
            if not result.get("name"):
                for nm, cand in (sw_com._view_objects_by_name(drw) or {}).items():
                    if cand is obj:
                        result["name"] = nm
                        break
        else:
            result["verify"] = {"status": "unknown", "ok": False,
                                "failures": ["建后找不到刚建的剖视图对象，未做回读"],
                                "checks": {}}
    except Exception as exc:  # noqa: BLE001
        result["verify"] = {"status": "unknown", "ok": False,
                            "failures": ["建后回读异常：%s" % exc], "checks": {}}
    _attach_no_hatch_diagnosis(result, depth_mm=depth_mm)

    # 2026-12-31 壳体_v5.1：合法 C1 倒角导致 hatch=0 时旧逻辑仍 ok=true；
    # 现在默认把「autoHatch 下回读 hatch=0」升级为可见失败并回滚新剖视。
    hatch_check = ((result.get("verify") or {}).get("checks") or {}).get("hatch") or {}
    hatch_zero = (hatch_check.get("ok") is False)
    if auto_hatch and hatch_zero:
        if allow_empty_hatch:
            result["emptyHatchAccepted"] = True
            result["warning"] = (
                "autoHatch=true 但回读剖面线为 0（hatch=0），已按 allowEmptyHatch=true 保留；"
                "交付前请先修倒角/圆角组合或剖切位置，否则同图重建可能失败")
        else:
            created_name = str(result.get("name") or "")
            rollback = sw_com.drawing_delete_view(drw, created_name) if created_name else {
                "ok": False, "removed": False,
                "error": "CREATE_NAME_MISSING：创建回执缺视图名，无法自动删除新剖视"}
            result["ok"] = False
            result["rollback"] = rollback
            diag = result.get("sectionDiagnosis") or {}
            msg = ("SECTION_NO_HATCH：剖视图 %s 回读剖面线为 0（hatch=0，autoHatch=true）"
                   % (created_name or "?"))
            if rollback.get("ok"):
                msg += "；已自动删除新剖视，图纸无残留"
            else:
                msg += ("；自动回滚失败：%s（请用 drawing_section action=delete label=%s 清理）"
                        % (rollback.get("error") or "未知", label))
            if diag.get("advice"):
                msg += "；" + str(diag["advice"])
            else:
                msg += "；请检查剖切是否穿材料、depthMm 是否足够，以及倒角/圆角组合"
            err = sw_com.SwError(msg)
            err.data = {
                "result": result,
                "verify": result.get("verify"),
                "sectionDiagnosis": diag or None,
                "rollback": rollback,
                "replaced": replaced,
                "createdName": created_name,
                "allowEmptyHatch": False,
            }
            raise err
    return result
    # 2027-01-01 已进行优化 fp=801cecaa


def _attach_no_hatch_diagnosis(result, depth_mm):
    """剖视回读 hatch=0 时给可执行的诊断，不静默、不改图纸。

    2026-12-30 实机定论（T28 遗留①）：hatch=0 不是"SW 生成了但读不到"，而是
    剖面线块数是真实渲染结果；同图 EditRebuild3/ForceRebuild3 也会返回 False，
    ops_save_guard 于是报 REBUILD_FAILED。常见根因是空剖视（剖切线落在凸台外形外 /
    深度不足 / 只切到中空腔），但**不是唯一根因**：2026-12-31 壳体_v5.1 实测剖切
    明显穿过材料、visibleEdges 正常，仍因新加倒角/圆角组合（Ø210 顶外圆边 C1 与其
    它倒角共存）导致 hatch=0，改该处倒角为 C2 后恢复。所以诊断必须同时提示两类原因，
    不能让调用方只反复挪剖切线。
    """
    verify = result.get("verify") or {}
    checks = verify.get("checks") or {}
    hatch = checks.get("hatch") or {}
    if not hatch or hatch.get("ok"):
        return
    ev = verify.get("evidence") or {}
    edges = ev.get("visibleEdges")
    causes = []
    if edges is None:
        causes.append("连可见边都没读到：剖切线整体落在模型之外，剖视是空壳")
    elif edges:
        causes.append("视图有 %s 条可见边但 0 块剖面线：可能剖切平面从实体旁边过去了"
                      "（剖切线落在凸台/外形轮廓之外，或只切到空腔）" % edges)
        causes.append("剖切确实穿材料时，也可能是倒角/圆角等修饰特征组合触发 SW 剖视"
                      "计算异常（壳体_v5.1 实测：Ø210 顶外圆边 C1 与其它倒角共存即 "
                      "hatch=0，该边改为 C2 后恢复），与剖切位置无关")
    else:
        causes.append("视图可见边 0：父视图或剖切方向本身没指对")
    causes.append("depthMm=%s 不够深，剖切只穿透了前面的凸台没进主体" % depth_mm)
    result["sectionDiagnosis"] = {
        "code": "SECTION_NO_HATCH",
        "ok": False,
        "detail": str(hatch.get("detail") or ""),
        "likelyCauses": causes,
        "advice": ("先核对剖切线和深度：用 inspect 的 bbox 核对剖切线的模型坐标是否真的穿过主体"
                   "（不是只看纸面位置），再把 depthMm 设成大于主体该方向尺寸；若确认穿材料、"
                   "深度足够且 visibleEdges 正常仍 hatch=0，转而排查新加的倒角/圆角：逐组压缩"
                   "或分批重建定位触发边，在图纸未注公差允许范围内试改该处倒角宽度（如 C1→C2）"
                   "或拆分/合并修饰特征，确认 hatch>0 且重建通过后再保存。剖切落点不穿材料或"
                   "修改后仍 hatch=0 时不要保存，否则同图重建会返回 False 并被 ops_save_guard "
                   "判 REBUILD_FAILED。"),
    }


def _pdf_export_failure_scan(drw):
    """SW 原生 PDF 失败时扫描疑似不兼容的尺寸文字，返回 (hint, risks)。"""
    try:
        risks = sw_com.drawing_pdf_text_risks(drw, limit=8)
    except Exception:  # noqa: BLE001
        risks = []
    hint = ""
    if risks:
        parts = []
        for r in risks[:5]:
            txt = str(r.get("text") or "").replace("\n", "\\n")
            parts.append("%s[%s]=%r→建议 %r"
                         % (r.get("name"), r.get("field"), txt[:100],
                            str(r.get("suggested") or "")[:100]))
        hint = ("；疑似不兼容文字标注：" + "；".join(parts)
                + "。字面 Ø/° 或 %%c/%%d 可能使 SW 原生 PDF 报 error 1，"
                  "请把文本覆写改为中文“直径/度”后重试（修复后图纸为 dirty，需再 save）")
    else:
        hint = ("；未扫描到明显文字风险；若仍失败，请检查尺寸文本覆写中的字面 Ø/° "
                "并改用中文“直径/度”（修复后需 save）")
    return hint, risks


def _finalize_export_dirty(drw, out, args):
    """导出后回读脏标记，并支持 saveAfterExport 一键保存（T32/T42 交付闭环）。"""
    dirty = None
    try:
        dirty = bool(drw.GetSaveFlag())
    except Exception:  # noqa: BLE001
        dirty = None
    out["dirtyAfterExport"] = dirty
    out["needsSave"] = bool(dirty) if dirty is not None else None
    if bool(args.get("saveAfterExport", False)):
        try:
            save_res = sw_com.save_in_place(drw)
        except Exception as exc:  # noqa: BLE001
            err = sw_com.SwError(
                "SAVE_AFTER_EXPORT_FAILED：导出成功但源图保存异常：%s" % exc)
            err.data = {"export": out, "error": "%s: %s" % (type(exc).__name__, exc)}
            raise err
        out["saveAfterExport"] = save_res
        saved_ok = bool((save_res or {}).get("ok"))
        out["savedAfterExport"] = saved_ok
        dirty2 = (save_res or {}).get("dirty")
        if dirty2 is None:
            try:
                dirty2 = bool(drw.GetSaveFlag())
            except Exception:  # noqa: BLE001
                dirty2 = None
        out["dirtyAfterSave"] = dirty2
        out["needsSave"] = bool(dirty2) if dirty2 is not None else (not saved_ok)
        if not saved_ok:
            err = sw_com.SwError(
                "SAVE_AFTER_EXPORT_FAILED：导出成功但源图保存失败：%s"
                % ((save_res or {}).get("error") or "未知"))
            err.data = {"export": out, "save": save_res}
            raise err
    elif dirty:
        out["hint"] = ("导出后图纸为 dirty/needsSave=true；交付前请执行 save"
                       "（或导出时传 saveAfterExport=true），再重新 verify_delivery")
    return out


@op
def drawing_export(args):
    """把当前工程图导出为 DXF / DWG / PDF / SVG（外协下料 / 矢量预览）。

    args:
      path: 目标全路径，扩展名决定格式（.dxf/.dwg/.pdf/.svg）。
      format: 可选 dxf/dwg/pdf/svg；不给则按 path 扩展名推断。
      overwrite: 默认 true（覆盖旧文件；SaveAs 内部另有备份回滚）。
      saveAfterExport: 默认 false；true 时导出成功后立刻 save_in_place 源图，
                       回包带 savedAfterExport / dirtyAfterSave / needsSave。
      doc: 目标图纸，留空用当前活动文档。

    DXF 是文本格式，额外回传 entities（LINE/CIRCLE/ARC/DIMENSION 等计数），
    用于确认导出的是带几何的图纸而不是空壳；DWG 为二进制，只回字节数。
    SVG 走「SW 先导出临时 DXF → 离线 dxf_svg 转矢量」，不改变原生
    SaveAs 白名单；返回 svg（primitives/bbox/sourceTotal）与源 DXF 图元计数。
    导出后固定回传 dirtyAfterExport / needsSave，避免导出置脏导致
    verify_delivery 报 DELIVERY_STALE。
    """
    sw = _sw(args)
    drw = _target_doc(sw, args)

    path = str(args.get("path") or "").strip()
    if not path:
        raise sw_com.SwError("BAD_REQUEST：导出必须给 path（.dxf/.dwg/.pdf/.svg）")
    path = _abs_path(path)

    fmt = str(args.get("format") or "").strip().lower()
    if not fmt:
        ext = os.path.splitext(path)[1].lstrip(".").lower()
        fmt = {"dxf": "dxf", "dwg": "dwg", "pdf": "pdf", "svg": "svg"}.get(ext, ext)
    if fmt not in ("dxf", "dwg", "pdf", "svg"):
        raise sw_com.SwError(
            "BAD_REQUEST：format 只支持 dxf/dwg/pdf/svg，收到 %r" % fmt)

    want_ext = "." + fmt
    if os.path.splitext(path)[1].lower() != want_ext:
        path = os.path.splitext(path)[0] + want_ext

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.exists(path) and not bool(args.get("overwrite", True)):
        raise sw_com.SwError(
            "FILE_EXISTS：目标已存在 %s（overwrite=true 可覆盖）" % path)

    if fmt == "svg":
        fd, dxf_tmp = tempfile.mkstemp(prefix="sw_forge_svg_", suffix=".dxf",
                                       dir=parent or None)
        os.close(fd)
        try:
            result = _extension_save_as(drw, dxf_tmp)
            if not result.get("ok"):
                raise sw_com.SwError(
                    "EXPORT_FAILED：SVG 前置导出 DXF 失败（错误 %s / 警告 %s）"
                    % (result.get("errors"), result.get("warnings")))
            entities = _count_dxf_entities(dxf_tmp)
            conv = dxf_svg.dxf_to_svg(dxf_tmp, path)
            if not conv.get("ok"):
                raise sw_com.SwError(conv.get("error") or "EXPORT_FAILED：DXF 转 SVG 失败")
            out = {
                "ok": True,
                "drawing": sw_com.doc_title(drw),
                "path": path,
                "format": "svg",
                "bytes": conv.get("bytes") or (
                    os.path.getsize(path) if os.path.exists(path) else 0),
                "entities": entities,
                "svg": {
                    "primitives": conv.get("primitives", 0),
                    "texts": conv.get("texts", 0),
                    "sourceTotal": conv.get("sourceTotal", 0),
                    "skipped": conv.get("skipped", {}),
                    "bbox": conv.get("bbox"),
                    "sizeMm": conv.get("sizeMm"),
                },
            }
            return _finalize_export_dirty(drw, out, args)
        finally:
            try:
                if os.path.exists(dxf_tmp):
                    os.remove(dxf_tmp)
            except OSError:
                pass

    result = _extension_save_as(drw, path)
    if not result.get("ok"):
        extra, risks = ("", [])
        if fmt == "pdf":
            extra, risks = _pdf_export_failure_scan(drw)
        err = sw_com.SwError(
            "EXPORT_FAILED：导出 %s 失败（错误 %s / 警告 %s）%s"
            % (path, result.get("errors"), result.get("warnings"), extra))
        dirty = True
        try:
            dirty = bool(drw.GetSaveFlag())
        except Exception:  # noqa: BLE001
            pass
        err.data = {
            "format": fmt,
            "path": path,
            "errors": result.get("errors"),
            "warnings": result.get("warnings"),
            "dirty": dirty,
            "needsSave": True,
            "hint": "导出失败后图纸可能为 dirty=true；修复文字或重出成功后请再执行 save，确认磁盘源文件与导出件一致。",
            "suspectedText": risks[:8] if fmt == "pdf" else [],
        }
        raise err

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
    return _finalize_export_dirty(drw, out, args)
    # 2027-01-01 已进行优化 fp=9e205b2c


# ============================================================ 技术要求（T29 模板 op）

_TECH_SPEC_KEYS = (
    "template", "generalTolerance", "roughness", "edges", "chamfer", "fillet",
    "heatTreatment", "surfaceTreatment", "hardness", "material", "custom",
    "required", "numbering", "start",
)


def _tech_spec_from_args(args):
    spec = dict(args.get("spec") or {}) if isinstance(args.get("spec"), dict) else {}
    for key in _TECH_SPEC_KEYS:
        if key in args and args.get(key) is not None:
            spec[key] = args.get(key)
    return spec


def _tech_notes_filter(notes, title="技术要求", note_name=""):
    want_name = str(note_name or "").strip()
    if want_name:
        return [n for n in notes if str(n.get("name") or "") == want_name]
    out = []
    for n in notes:
        text = str(n.get("text") or "")
        if title in text:
            out.append(n)
    return out


_TECH_NUMBERED_RE = re.compile(r"^\s*\d+\s*[.、．)）]")


def _tech_note_pos(note):
    pos = note.get("positionMm")
    try:
        if isinstance(pos, (list, tuple)) and len(pos) >= 2:
            return [float(pos[0]), float(pos[1])]
    except (TypeError, ValueError):
        pass
    return None


def _tech_note_group(notes, title="技术要求", note_name="", x_tol=60.0, y_span=160.0):
    """收集技术要求块的全部注释。

    旧图（如 壳体_v5.1）常把“技术要求”标题和编号条目写成多条单行注释：
    标题 [432,237]、1. 行 [432,229]、2. 行 [432,221]。只按“文本含技术要求”
    会只扫到标题，导致 check 把正常块判成缺行、replace/delete 只删标题残留旧条目。
    这里无 noteName 时以标题注释为锚点，把它同视图内邻近的编号注释并入同块。
    """
    want_name = str(note_name or "").strip()
    if want_name:
        return _tech_notes_filter(notes, note_name=want_name)
    title_notes = _tech_notes_filter(notes, title=title)
    if not title_notes:
        return []
    group = []
    seen = set()
    for anchor in title_notes:
        anchor_key = (str(anchor.get("name") or ""), str(anchor.get("view") or ""))
        if anchor_key in seen:
            continue
        block = [anchor]
        seen.add(anchor_key)
        view = str(anchor.get("view") or "")
        pos0 = _tech_note_pos(anchor)
        for n in notes:
            key = (str(n.get("name") or ""), str(n.get("view") or ""))
            if key in seen or key == anchor_key:
                continue
            text = str(n.get("text") or "")
            if title in text:
                continue
            if not _TECH_NUMBERED_RE.match(text):
                continue
            if view and str(n.get("view") or "") != view:
                continue
            pos = _tech_note_pos(n)
            if pos0 and pos:
                dx = abs(pos[0] - pos0[0])
                dy = pos0[1] - pos[1]
                if dx > x_tol or dy < -5.0 or dy > y_span:
                    continue
            block.append(n)
            seen.add(key)
        group.extend(block)
    return group


def _delete_tech_notes(drw, names):
    removed, failed = [], []
    for name in names:
        rr = sw_com.drawing_delete_note(drw, name)
        if rr.get("ok"):
            removed.append(name)
        else:
            failed.append({"name": name, "result": rr})
    return removed, failed


@op
def drawing_tech_requirements(args):
    """工程图技术要求块：T29 模板渲染 → InsertNote 写入 → 回读逐行闭环。

    args:
      action: write（默认）/ render / check / list / delete。
      spec: 技术要求对象（template/generalTolerance/roughness/edges/chamfer/fillet/
            heatTreatment/surfaceTreatment/hardness/material/custom/required/
            numbering/start），也可把这些键直接放在顶层。
      positionMm: write 时文本块落点 [x,y]（图纸 mm，必填）；position_mm 同义。
      charHeightMm: 注释字高 mm，默认 3.0。
      view: write 时激活的模型视图名（省略取第一个模型视图）。
      noteName: 指定注释名（write 查旧/delete 精确删；省略按文本含“技术要求”匹配）。
      replaceExisting: write 时已有同块则先删旧再写，默认 false（报 TECH_NOTE_EXISTS）。
      allowIncomplete: 模板 required 校验 fail 仍允许写入，默认 false。
      allowEmpty: 模板为空仍允许写入，默认 false。
      notes: check 时直接给文本（字符串/字符串数组）；省略则从当前工程图回读。
      expected: check 时显式期望文本；省略则用 spec 渲染结果。
      required: check 时必填字段数组，默认 ["generalTolerance","roughness"]。
    """
    action = str(args.get("action") or "write").strip().lower()
    if action not in ("write", "render", "check", "list", "delete"):
        raise sw_com.SwError(
            "BAD_REQUEST：action 只认 write/render/check/list/delete（收到 %r）" % action)
    spec = _tech_spec_from_args(args)
    if action == "render":
        try:
            tpl = drawing_tech_impl.render_technical_requirements(spec)
        except ValueError as exc:
            raise sw_com.SwError("BAD_REQUEST：%s" % exc) from exc
        return {"ok": True, "action": "render", "technicalRequirements": tpl,
                "status": tpl.get("status"), "issues": tpl.get("issues") or []}

    sw = _sw(args)
    drw = _target_doc(sw, args)

    if action == "list":
        notes = sw_com.drawing_collect_notes(drw)
        tech = _tech_note_group(notes, note_name=args.get("noteName"))
        return {"ok": True, "action": "list", "drawing": sw_com.doc_title(drw),
                "notes": notes, "count": len(notes),
                "technicalNotes": tech, "technicalCount": len(tech)}

    if action == "delete":
        want_name = str(args.get("noteName") or args.get("name") or "").strip()
        notes = sw_com.drawing_collect_notes(drw)
        if want_name:
            targets = [want_name]
        else:
            targets = [str(n.get("name") or "") for n in
                       _tech_note_group(notes, title="技术要求")]
        removed, failed = _delete_tech_notes(drw, targets)
        if failed:
            err = sw_com.SwError(
                "TECH_NOTE_DELETE_FAILED：删除技术要求注释失败：%s"
                % "；".join("%s(%s)" % (f["name"], (f.get("result") or {}).get("error") or "未知")
                           for f in failed))
            err.data = {"action": "delete", "removed": removed, "failed": failed}
            raise err
        return {"ok": True, "action": "delete", "drawing": sw_com.doc_title(drw),
                "removed": removed, "removedCount": len(removed)}

    if action == "check":
        notes_arg = args.get("notes")
        if notes_arg is None:
            notes = sw_com.drawing_collect_notes(drw)
            target_name = str(args.get("noteName") or "").strip()
            if target_name:
                hit = _tech_note_group(notes, note_name=target_name)
            else:
                hit = _tech_note_group(notes, title="技术要求")
            if not hit:
                raise sw_com.SwError(
                    "TECH_REQ_MISSING：当前图纸没有含“技术要求”的注释"
                    "（可先 action=list 查看全部注释）")
            note = hit[0]
            if len(hit) > 1:
                actual = "\r\n".join(str(n.get("text") or "") for n in hit if str(n.get("text") or ""))
            else:
                actual = note.get("text")
            used_name = note.get("name")
        else:
            actual = notes_arg
            note = None
            used_name = None
        expected = args.get("expected")
        readback = None
        if expected is None and spec:
            try:
                tpl = drawing_tech_impl.render_technical_requirements(spec)
            except ValueError as exc:
                raise sw_com.SwError("BAD_REQUEST：%s" % exc) from exc
            expected = [tpl["blockTitle"]] + list(tpl["numberedLines"])
        if expected is not None:
            readback = drawing_tech_impl.check_note_readback(expected, actual)
        req = args.get("required")
        req_check = drawing_tech_impl.check_technical_requirements(actual, req)
        return {
            "ok": True, "action": "check", "drawing": sw_com.doc_title(drw),
            "noteName": used_name,
            "readback": readback,
            "technicalRequirementsCheck": req_check,
            "status": (readback or req_check).get("status"),
            "issues": (req_check.get("issues") or []) + (
                (readback or {}).get("issues") or []),
        }

    # ---------------- write ----------------
    try:
        tpl = drawing_tech_impl.render_technical_requirements(spec)
    except ValueError as exc:
        raise sw_com.SwError("BAD_REQUEST：%s" % exc) from exc
    if tpl.get("status") == "fail" and not bool(args.get("allowIncomplete", False)):
        err = sw_com.SwError(
            "TECH_REQ_TEMPLATE_INVALID：技术要求模板校验失败：%s"
            % "；".join(str(i.get("message") or i.get("code")) for i in (tpl.get("issues") or [])))
        err.data = {"template": spec.get("template") or "general",
                    "status": tpl.get("status"), "issues": tpl.get("issues") or [],
                    "hint": "补齐 required 字段或传 allowIncomplete=true 再写"}
        raise err
    numbered = list(tpl.get("numberedLines") or [])
    if not numbered and not bool(args.get("allowEmpty", False)):
        err = sw_com.SwError("TECH_REQ_EMPTY：技术要求模板渲染为空，拒绝写入空注释")
        err.data = {"template": spec.get("template") or "general",
                    "issues": tpl.get("issues") or [], "hint": "填字段或传 allowEmpty=true"}
        raise err
    expected_lines = [tpl.get("blockTitle") or "技术要求"] + numbered
    block_text = "\r\n".join(expected_lines)
    position_mm = args.get("positionMm", args.get("position_mm"))
    if position_mm is None or len(position_mm) < 2:
        raise sw_com.SwError(
            "BAD_REQUEST：write 必须给 positionMm=[x,y]（技术要求文本块落点，图纸 mm）")
    position_mm = [float(position_mm[0]), float(position_mm[1])]
    char_height_mm = float(args.get("charHeightMm", args.get("char_height_mm", 3.0)) or 3.0)

    notes_before = sw_com.drawing_collect_notes(drw)
    note_name = str(args.get("noteName") or "").strip()
    existing = _tech_note_group(notes_before, title=str(tpl.get("blockTitle") or "技术要求"),
                                 note_name=note_name)
    replaced = []
    if existing:
        existing_names = [str(n.get("name") or "") for n in existing if n.get("name")]
        if not bool(args.get("replaceExisting", False)):
            err = sw_com.SwError(
                "TECH_NOTE_EXISTS：已存在技术要求注释（%s）；若要覆盖请传 "
                "replaceExisting=true，或先用 action=delete 删除"
                % "、".join(existing_names))
            err.data = {"existing": existing_names,
                        "hint": "replaceExisting=true 或 action=delete(noteName)"}
            raise err
        replaced, failed = _delete_tech_notes(drw, existing_names)
        if failed:
            err = sw_com.SwError(
                "TECH_NOTE_REPLACE_FAILED：写入前删除旧技术要求注释失败：%s"
                % "；".join("%s(%s)" % (f["name"], (f.get("result") or {}).get("error") or "未知")
                           for f in failed))
            err.data = {"replaced": replaced, "failed": failed}
            raise err

    created = sw_com.drawing_insert_note(
        drw, block_text, position_mm, char_height_mm=char_height_mm,
        view_name=str(args.get("view") or args.get("viewName") or ""))
    created_name = str(created.get("name") or "")
    notes_after = sw_com.drawing_collect_notes(drw)
    rec = None
    if created_name:
        rec = next((n for n in notes_after if n.get("name") == created_name), None)
    if rec is None:
        rec = next((n for n in notes_after
                    if "技术要求" in str(n.get("text") or "")
                    and n.get("name") not in {x.get("name") for x in existing}), None)
    actual_text = (rec or {}).get("text") or ""
    check = drawing_tech_impl.check_note_readback(expected_lines, actual_text)
    if rec is None or not check.get("matched"):
        rb = {"ok": False, "removed": False, "error": ""}
        if created_name:
            try:
                rb = sw_com.drawing_delete_note(drw, created_name)
            except Exception as exc:  # noqa: BLE001
                rb = {"ok": False, "removed": False, "error": str(exc)}
        err = sw_com.SwError(
            "TECH_NOTE_READBACK_MISMATCH：技术要求写入后回读不一致"
            "（缺少 %d 行 / 多出 %d 行 / 顺序不符=%s；%s）"
            % (len(check.get("missing") or []), len(check.get("extra") or []),
               check.get("orderMismatch"),
               "已删除新注释" if rb.get("ok") else
               ("回滚失败：%s" % (rb.get("error") or "请 action=delete 清理"))))
        err.data = {"createdName": created_name, "view": created.get("view"),
                    "expectedLines": expected_lines, "actualLines": check.get("actualLines"),
                    "readback": check, "rollback": rb, "replaced": replaced}
        raise err
    return {
        "ok": True,
        "action": "write",
        "drawing": sw_com.doc_title(drw),
        "name": created_name or (rec or {}).get("name"),
        "view": (rec or {}).get("view") or created.get("view"),
        "text": actual_text,
        "expectedLines": expected_lines,
        "readback": check,
        "matched": True,
        "template": tpl.get("template"),
        "templateStatus": tpl.get("status"),
        "issues": tpl.get("issues") or [],
        "positionMm": position_mm,
        "charHeightMm": char_height_mm,
        "replaced": replaced,
        "drawingNotesCount": len(notes_after),
    }
    # 2027-01-01 已进行优化 fp=b56ece9c
