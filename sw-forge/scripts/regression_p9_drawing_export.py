# -*- coding: utf-8 -*-
"""P9 离线回归：工程图视图清单、DXF→SVG 导出、钣金展平 2D DXF。

不连接 SolidWorks、不碰主桌面；全部用内存假对象/临时目录验证：
    D:\\Python\\python.exe scripts\\regression_p9_drawing_export.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
DRAWING_PY = ROOT / "packages" / "drawing" / "py"
SHEETMETAL_PY = ROOT / "packages" / "sheetmetal" / "py"
for path in (CORE_PY, DRAWING_PY, SHEETMETAL_PY):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import sw_com  # noqa: E402
import drawing_review  # noqa: E402
import ops_drawing  # noqa: E402
import dxf_svg  # noqa: E402
import ops_sheetmetal  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


@contextmanager
def patched(obj, **attrs):
    old = {name: getattr(obj, name) for name in attrs}
    try:
        for name, value in attrs.items():
            setattr(obj, name, value)
        yield
    finally:
        for name, value in old.items():
            setattr(obj, name, value)


def _make_dxf() -> str:
    """构造含常见图元 + BLOCK/INSERT + DIMENSION 引用块的最小 ASCII DXF。"""
    pairs = []

    def add(code, value):
        pairs.append((str(code), str(value)))

    def section(name):
        add(0, "SECTION")
        add(2, name)

    def endsec():
        add(0, "ENDSEC")

    section("BLOCKS")
    add(0, "BLOCK")
    add(8, "0")
    add(2, "TITLE_BLOCK")
    add(10, 0)
    add(20, 0)
    add(30, 0)
    add(0, "LINE")
    add(8, "0")
    add(10, 0)
    add(20, 0)
    add(11, 0)
    add(21, 10)
    add(0, "ENDBLK")
    add(0, "BLOCK")
    add(8, "0")
    add(2, "*D1")
    add(10, 0)
    add(20, 0)
    add(30, 0)
    add(0, "LINE")
    add(8, "0")
    add(10, 70)
    add(20, 10)
    add(11, 90)
    add(21, 10)
    add(0, "ENDBLK")
    endsec()

    section("ENTITIES")
    add(0, "LINE")
    add(8, "0")
    add(10, 0)
    add(20, 0)
    add(11, 100)
    add(21, 0)
    add(0, "LINE")
    add(8, "0")
    add(10, 100)
    add(20, 0)
    add(11, 100)
    add(21, 50)

    add(0, "CIRCLE")
    add(8, "0")
    add(10, 50)
    add(20, 25)
    add(40, 10)

    add(0, "ARC")
    add(8, "0")
    add(10, 20)
    add(20, 20)
    add(40, 5)
    add(50, 0)
    add(51, 90)

    add(0, "LWPOLYLINE")
    add(8, "0")
    add(90, 4)
    add(70, 1)
    for x, y, b in ((60, 10, 0), (90, 10, 0.5), (90, 40, 0), (60, 40, 0)):
        add(10, x)
        add(20, y)
        add(42, b)

    add(0, "ELLIPSE")
    add(8, "0")
    add(10, 30)
    add(20, 35)
    add(11, 10)
    add(21, 0)
    add(40, 0.5)
    add(41, 0)
    add(42, 6.283185307179586)

    add(0, "SPLINE")
    add(8, "0")
    add(70, 0)
    add(71, 3)
    add(72, 8)
    add(73, 4)
    for k in (0, 0, 0, 0, 1, 1, 1, 1):
        add(40, k)
    for x, y in ((0, 50), (10, 55), (20, 45), (30, 50)):
        add(10, x)
        add(20, y)

    add(0, "TEXT")
    add(8, "0")
    add(10, 5)
    add(20, 45)
    add(40, 3.5)
    add(1, "P9-SVG-测试")

    add(0, "INSERT")
    add(8, "0")
    add(2, "TITLE_BLOCK")
    add(10, 80)
    add(20, 20)
    add(41, 1)
    add(42, 1)
    add(50, 0)

    add(0, "DIMENSION")
    add(8, "0")
    add(2, "*D1")
    add(10, 70)
    add(20, 10)
    add(1, "")

    endsec()
    add(0, "EOF")
    return "\n".join(part for pair in pairs for part in pair) + "\n"


# ------------------------------------------------------------ 视图清单

class _FakeModelView:
    def __init__(self, name, nxt=None):
        self.Name = name
        self.Type = 6  # swDrawingViewTypes_e.standard
        self.Position = (0.105, 0.160, 0.0)
        self.ScaleDecimal = 0.5
        self.ScaleRatio = (1.0, 2.0)
        self.UseSheetScale = False
        self.next = nxt

    def GetOutline(self):
        return (0.01, 0.02, 0.05, 0.06)

    def GetOrientationName(self):
        return "front"

    def GetAnnotationCount(self):
        return 7

    def GetDisplayDimensionCount(self):
        return 3

    def GetNextView(self):
        return self.next


class _FakeSheetView:
    def __init__(self, nxt=None):
        self.Name = "图纸1"
        self.Type = 1  # sheet
        self.Position = (0.0, 0.0, 0.0)
        self.ScaleDecimal = 1.0
        self.ScaleRatio = (1.0, 1.0)
        self.UseSheetScale = True
        self.next = nxt

    def GetOutline(self):
        return (0.0, 0.0, 0.297, 0.210)

    def GetAnnotations(self):
        return [1, 2]

    def GetDisplayDimensionCount(self):
        return 0

    def GetNextView(self):
        return self.next


class _FakeDrawingDoc:
    def __init__(self, first):
        self._first = first

    def GetFirstView(self):
        return self._first


def test_drawing_views_fields() -> None:
    model = _FakeModelView("工程图视图1")
    sheet = _FakeSheetView(model)
    rows = sw_com.drawing_views(_FakeDrawingDoc(sheet), include_sheet=True)
    expect(len(rows) == 2, f"应返回图纸+模型 2 个视图：{rows}")
    by_name = {r["name"]: r for r in rows}
    m = by_name["工程图视图1"]
    expect(m["kind"] == "model" and m["type"] == 6, f"模型视图类型错误：{m}")
    expect(m["typeName"] == "standard", f"typeName 应为 standard：{m}")
    expect(m["positionMm"] == [105.0, 160.0, 0.0], f"positionMm 应为 3 维 mm：{m}")
    expect(m["centerMm"] == [105.0, 160.0], f"centerMm 兼容应保留前两维：{m}")
    expect(m["outlineMm"] == [10.0, 20.0, 50.0, 60.0], f"outlineMm 单位错误：{m}")
    expect(abs(m["scale"] - 0.5) < 1e-9, f"scale 错误：{m}")
    expect(m["scaleRatio"] == [1.0, 2.0], f"scaleRatio 错误：{m}")
    expect(m["useSheetScale"] is False, f"useSheetScale 错误：{m}")
    expect(m["orientation"] == "front", f"orientation 错误：{m}")
    expect(m["annotationCount"] == 7, f"annotationCount 应来自 GetAnnotationCount：{m}")
    expect(m["dimCount"] == 3, f"dimCount 错误：{m}")

    s = by_name["图纸1"]
    expect(s["kind"] == "sheet", f"图纸类型错误：{s}")
    expect(s["annotationCount"] == 2, f"缺 GetAnnotationCount 应回退 GetAnnotations 长度：{s}")
    expect(s["useSheetScale"] is True, "图纸 useSheetScale 应为 true")

    no_sheet = sw_com.drawing_views(_FakeDrawingDoc(sheet), include_sheet=False)
    expect([r["name"] for r in no_sheet] == ["工程图视图1"], "include_sheet=False 应过滤图纸")


def test_review_view_list() -> None:
    sheet = {"name": "图纸1", "drawing": "P9测试图", "sizeMm": [297.0, 210.0], "scale": 1.0}
    raw_views = [
        {"name": "图纸1", "type": 1, "typeName": "sheet", "kind": "sheet",
         "positionMm": [0.0, 0.0, 0.0], "outlineMm": [0.0, 0.0, 297.0, 210.0],
         "scale": 1.0, "annotationCount": 5, "dimCount": 0},
        {"name": "工程图视图1", "type": 6, "typeName": "standard", "kind": "model",
         "centerMm": [105.0, 160.0], "outlineMm": [20.0, 20.0, 120.0, 100.0],
         "scale": 1.0, "annotationCount": 4, "dimCount": 2},
    ]
    with patched(
        drawing_review,
        _current_sheet_info=lambda drw: sheet,
        _collect_drawing_dims=lambda drw: [],
        _collect_model_dims=lambda drw: {
            "available": False, "note": "mock", "scanned": 0, "dimensions": []},
        _collect_title_block=lambda drw, vals=None: {"available": False, "notes": []},
    ), patched(sw_com, drawing_views=lambda drw, include_sheet=True: raw_views):
        report = drawing_review.review_drawing(object(), include_model_dims=False)

    expect(report["ok"] is True, "review 应 ok")
    expect(len(report["views"]) == 2, f"report.views 应有 2 项：{report.get('views')}")
    model = next(v for v in report["views"] if v["kind"] == "model")
    expect(model["name"] == "工程图视图1", "视图名应保留")
    expect(model["positionMm"] == [105.0, 160.0], "缺 positionMm 时应从 centerMm 回退")
    expect(model["centerMm"] == [105.0, 160.0], "centerMm 应输出")
    expect(model["scale"] == 1.0, "scale 应输出")
    expect(model["annotationCount"] == 4, "annotationCount 应输出")
    expect(model["dimCount"] == 2, "dimCount 应输出")
    expect(model["typeName"] == "standard", "typeName 应输出")
    vl = report["checks"]["viewList"]
    expect(vl["count"] == 2 and vl["modelCount"] == 1, f"viewList 计数错误：{vl}")


# ------------------------------------------------------------ DXF → SVG / dwg_export

def test_dxf_to_svg() -> None:
    sample = _make_dxf()
    with tempfile.TemporaryDirectory(prefix="p9_svg_") as td:
        dxf_path = Path(td) / "sample.dxf"
        svg_path = Path(td) / "sample.svg"
        dxf_path.write_text(sample, encoding="utf-8")
        res = dxf_svg.dxf_to_svg(str(dxf_path), str(svg_path))
        expect(res["ok"] is True, f"dxf_to_svg 应成功：{res}")
        expect(svg_path.is_file() and res["bytes"] > 0, "SVG 文件应落盘")
        expect(res["sourceTotal"] >= 10, f"应解析到图元：{res}")
        expect(res["primitives"] >= 8, f"SVG 图元偏少：{res}")
        expect(res["texts"] == 1, f"应渲染 1 条 TEXT：{res}")
        txt = svg_path.read_text(encoding="utf-8")
        expect(txt.startswith("<?xml"), "SVG 应以 XML 声明开头")
        expect("<svg " in txt and "</svg>" in txt, "SVG 根节点缺失")
        expect("<polyline " in txt and "<text " in txt, "SVG 应含折线与文字")
        expect("P9-SVG-测试" in txt, "TEXT 内容应写入 SVG")
        expect("viewBox=" in txt and "mm\"" in txt, "SVG 应带 mm 尺寸与 viewBox")
        expect(res["skipped"].get("DIMENSION", 0) == 0, f"DIMENSION 块应展开：{res['skipped']}")

        # 空 DXF 明确失败，不产出空 SVG
        empty = Path(td) / "empty.dxf"
        empty.write_text("0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n", encoding="utf-8")
        bad = dxf_svg.dxf_to_svg(str(empty), str(Path(td) / "empty.svg"))
        expect(bad["ok"] is False and "EMPTY_DXF" in bad["error"], f"空 DXF 应拒绝：{bad}")
        expect(not (Path(td) / "empty.svg").exists(), "失败不应留下 SVG")

        # 缺文件
        missing = dxf_svg.dxf_to_svg(str(Path(td) / "no.dxf"), str(Path(td) / "no.svg"))
        expect(missing["ok"] is False and "DXF_NOT_FOUND" in missing["error"], "缺文件应报错")


class _FakeExportDoc:
    title = "P9测试图"


def test_drawing_export_svg_and_compat() -> None:
    sample = _make_dxf()

    def fake_save(drw, target, rebuilt=False):
        Path(target).write_text(sample, encoding="utf-8")
        return {"ok": True, "bytes": Path(target).stat().st_size,
                "errors": 0, "warnings": 0}

    with tempfile.TemporaryDirectory(prefix="p9_export_") as td:
        tmp = Path(td)
        saved_calls = []
        with patched(
            ops_drawing,
            _sw=lambda args: None,
            _target_doc=lambda sw, args: _FakeExportDoc(),
            _extension_save_as=fake_save,
        ), patched(sw_com, doc_title=lambda doc: "P9测试图"):
            svg_out = tmp / "sheet"
            res = ops_drawing.drawing_export({"path": str(svg_out), "format": "svg"})
            expect(res["ok"] is True and res["format"] == "svg", f"SVG 导出失败：{res}")
            expect(Path(res["path"]).suffix.lower() == ".svg", f"应按 format 补 .svg：{res}")
            expect(Path(res["path"]).is_file() and res["bytes"] > 0, "SVG 应落盘")
            expect(res["svg"]["primitives"] >= 8, f"SVG 统计异常：{res['svg']}")
            expect(res["svg"]["sourceTotal"] >= 10, f"源 DXF 统计异常：{res['svg']}")
            expect(res["entities"]["total"] >= 8, f"源 DXF 图元统计异常：{res['entities']}")
            expect(len(list(tmp.glob("sw_forge_svg_*.dxf"))) == 0, "临时 DXF 应清理")
            res2 = ops_drawing.drawing_export({"path": str(tmp / "auto.svg")})
            expect(res2["format"] == "svg" and Path(res2["path"]).is_file(),
                   f"按扩展名推断 SVG 失败：{res2}")

            # DXF 旧路径兼容
            dxf_out = tmp / "keep.dxf"
            res3 = ops_drawing.drawing_export({"path": str(dxf_out)})
            expect(res3["format"] == "dxf" and "entities" in res3, f"DXF 兼容失败：{res3}")
            expect(res3["entities"]["total"] >= 8, f"DXF 图元统计错误：{res3}")
            expect(dxf_out.is_file(), "DXF 应落盘")

            # overwrite=false 保护
            protected = tmp / "protected.svg"
            protected.write_text("OLD", encoding="utf-8")
            raised = False
            try:
                ops_drawing.drawing_export({"path": str(protected), "overwrite": False})
            except sw_com.SwError as exc:
                raised = "FILE_EXISTS" in str(exc)
            expect(raised, "overwrite=false 应报 FILE_EXISTS")
            expect(protected.read_text(encoding="utf-8") == "OLD", "不应覆盖已有文件")

            # 不支持格式
            raised = False
            try:
                ops_drawing.drawing_export({"path": str(tmp / "x.step"), "format": "step"})
            except sw_com.SwError as exc:
                raised = "BAD_REQUEST" in str(exc)
            expect(raised, "不支持的 format 应报 BAD_REQUEST")


# ------------------------------------------------------------ sheet_metal flatten DXF

class _FakeSheetMetalDoc:
    def __init__(self, model_path="", mode="ok"):
        self.model_path = model_path
        self.mode = mode
        self.bend_state = 3
        self.export_calls = []

    def GetBendState(self):
        return self.bend_state

    def SetBendState(self, state):
        self.bend_state = int(state)
        return 0

    def GetPathName(self):
        return self.model_path

    def ExportToDWG2(self, *args):
        self.export_calls.append(args)
        if self.mode == "false":
            return False
        if self.mode == "raise":
            raise RuntimeError("mock ExportToDWG2 failure")
        Path(args[0]).write_text(_make_dxf(), encoding="utf-8")
        return True


def _run_flatten(doc, args):
    """走完整 sheet_metal op 路由，但屏蔽 SolidWorks/产物快照读取。"""
    with patched(ops_sheetmetal, _sw=lambda a: None, _part_doc=lambda sw, a: doc), \
            patched(ops_sheetmetal, _tree=lambda d: [("钣金1", "SheetMetal", None),
                                                      ("平板型式1", "FlatPattern", None)],
                    _snapshot=lambda d: {"bendState": d.bend_state}), \
            patched(sw_com, rebuild=lambda d: True, pythoncom=None, VARIANT=None):
        return ops_sheetmetal.sheet_metal(args)


def test_sheetmetal_flatten_dxf() -> None:
    sample = _make_dxf()
    with tempfile.TemporaryDirectory(prefix="p9_sm_") as td:
        tmp = Path(td)
        model_path = str(tmp / "bracket.sldprt")
        doc = _FakeSheetMetalDoc(model_path=model_path)
        out = tmp / "flat.dxf"
        res = _run_flatten(doc, {"action": "flatten", "exportDxf": str(out)})
        expect(res.get("flattened") is True and res.get("bendStateAfter") == 2,
               f"flatten 状态异常：{res}")
        expect(res["action"] == "flatten", "action 应保持 flatten")
        dxf = res.get("dxf") or {}
        expect(dxf.get("ok") is True, f"展开 DXF 结果缺失：{res}")
        expect(dxf["path"] == str(out), f"DXF 路径错误：{dxf}")
        expect(out.is_file() and dxf["bytes"] > 0, "展开 DXF 应落盘")
        expect(dxf["exportType"] == 1, "ExportType 应为钣金展开=1")
        expect(dxf["options"] == 5, f"默认 options 应为几何+折弯线=5：{dxf['options']}")
        expect(dxf["includeBendLines"] is True, "默认应含折弯线")
        expect(dxf["entities"]["total"] >= 8, f"展开 DXF 图元统计错误：{dxf['entities']}")
        expect(len(doc.export_calls) == 1, "应调用一次 ExportToDWG2")
        call = doc.export_calls[0]
        expect(len(call) == 9, f"ExportToDWG2 应传 9 个参数：{call}")
        expect(call[0] == str(out) and call[1] == model_path, f"路径参数错误：{call[:2]}")
        expect(call[2] == 1, "ExportType 参数应为 1")
        expect(call[4] == (0.0,) * 12, f"alignment 应传 12 个 0：{call[4]}")
        expect(call[7] == 5, f"options 参数应为 5：{call[7]}")

        # 选项位掩码 + overwrite 覆盖
        old = tmp / "flat_options.dxf"
        old.write_text("OLD", encoding="utf-8")
        doc2 = _FakeSheetMetalDoc(model_path=model_path)
        res2 = _run_flatten(doc2, {
            "action": "flatten", "exportDxf": str(old),
            "includeBendLines": False, "includeSketches": True,
            "includeHiddenEdges": False, "mergeCoplanarFaces": True,
            "includeBoundingBox": True, "overwrite": True,
        })
        # 1(geometry) | 8(sketches) | 16(merge) | 2048(bbox) = 2073
        expect(res2["dxf"]["options"] == 2073, f"options 位掩码错误：{res2['dxf']['options']}")
        expect(res2["dxf"]["includeBendLines"] is False, "includeBendLines 应为 false")
        expect(old.read_text(encoding="utf-8").startswith("0\nSECTION"), "应覆盖旧文件")

        # overwrite=false 保护
        protected = tmp / "protected.dxf"
        protected.write_text("KEEP", encoding="utf-8")
        doc3 = _FakeSheetMetalDoc(model_path=model_path)
        raised = False
        try:
            _run_flatten(doc3, {"action": "flatten", "exportDxf": str(protected),
                                "overwrite": False})
        except sw_com.SwError as exc:
            raised = "FILE_EXISTS" in str(exc)
        expect(raised, "overwrite=false 应报 FILE_EXISTS")
        expect(protected.read_text(encoding="utf-8") == "KEEP", "保护文件不应被改")
        expect(not doc3.export_calls, "保护失败时不应调用导出")

        # 导出失败回滚旧文件
        rollback = tmp / "rollback.dxf"
        rollback.write_text("OLD-CONTENT", encoding="utf-8")
        doc4 = _FakeSheetMetalDoc(model_path=model_path, mode="false")
        raised = False
        try:
            _run_flatten(doc4, {"action": "flatten", "exportDxf": str(rollback)})
        except sw_com.SwError as exc:
            raised = "EXPORT_FAILED" in str(exc)
        expect(raised, "ExportToDWG2 返回 False 应报 EXPORT_FAILED")
        expect(rollback.read_text(encoding="utf-8") == "OLD-CONTENT", "失败应回滚旧文件")
        expect(not list(tmp.glob("rollback.dxf.export-backup-*")), "备份文件应清理")

        # 未保存零件
        unsaved = _FakeSheetMetalDoc(model_path="")
        raised = False
        try:
            _run_flatten(unsaved, {"action": "flatten",
                                   "exportDxf": str(tmp / "unsaved.dxf")})
        except sw_com.SwError as exc:
            raised = "SAVE_REQUIRED" in str(exc)
        expect(raised, "未保存零件应报 SAVE_REQUIRED")

        # 非 .dxf 扩展名
        doc5 = _FakeSheetMetalDoc(model_path=model_path)
        raised = False
        try:
            _run_flatten(doc5, {"action": "flatten",
                                "exportDxf": str(tmp / "bad.dwg")})
        except sw_com.SwError as exc:
            raised = "BAD_REQUEST" in str(exc)
        expect(raised, "非 .dxf 路径应报 BAD_REQUEST")

        # 不传 exportDxf 时保持旧行为（不产生 dxf 字段、不调用导出）
        doc6 = _FakeSheetMetalDoc(model_path="")
        res6 = _run_flatten(doc6, {"action": "flatten"})
        expect("dxf" not in res6, f"不应凭空产生 dxf 字段：{res6}")
        expect(not doc6.export_calls, "未请求导出时不应调用 ExportToDWG2")
        expect(res6["flattened"] is True, "无导出也应正常展平")

        # fold 不执行导出
        doc7 = _FakeSheetMetalDoc(model_path=model_path)
        res7 = _run_flatten(doc7, {"action": "fold", "exportDxf": str(tmp / "fold.dxf")})
        expect(res7["flattened"] is False and "dxf" not in res7, "fold 不应导出")
        expect(not doc7.export_calls, "fold 不应调用 ExportToDWG2")


def test_export_failure_dirty_data() -> None:
    """PDF 导出失败：SwError.data 带 dirty/needsSave/hint/疑似标注；JS 可展示。"""
    class FakeDrw:
        def GetSaveFlag(self):
            return True

    risk = [{"name": "RD3@工程图视图3", "view": "工程图视图3", "field": "prefix",
             "text": "4×Ø9 通孔", "suggested": "4×直径9 通孔"}]
    with tempfile.TemporaryDirectory() as td, patched(
            ops_drawing, _sw=lambda args: object(), _target_doc=lambda sw, args: FakeDrw(),
            _abs_path=lambda p: p,
            _extension_save_as=lambda drw, path: {"ok": False, "errors": 1, "warnings": 0}), \
            patched(sw_com, doc_title=lambda drw: "测试图",
                    drawing_pdf_text_risks=lambda drw, limit=8: risk):
        err = None
        try:
            ops_drawing.drawing_export({"path": os.path.join(td, "fail.pdf"), "doc": "图"})
        except sw_com.SwError as exc:
            err = exc
        expect(err is not None, "导出失败应抛 EXPORT_FAILED")
        expect("EXPORT_FAILED" in str(err) and "RD3@工程图视图3" in str(err), str(err))
        d = getattr(err, "data", None) or {}
        expect(d.get("dirty") is True and d.get("needsSave") is True,
               f"失败回包 data 应带 dirty/needsSave：{d}")
        expect(d.get("hint") and "save" in d["hint"], f"应提示补 save：{d}")
        expect(d.get("suspectedText") and d["suspectedText"][0]["name"] == "RD3@工程图视图3",
               f"应带疑似标注：{d}")


def test_drawing_dimension_batch_forwarding() -> None:
    """ops.drawing_dimension 的 items 批量入口正确转发并校验空数组。"""
    captured = {}

    def fake_batch(drw, items, **kw):
        captured.update(kw)
        return {"ok": True, "batch": True, "count": len(items), "items": items}

    with patched(ops_drawing, _sw=lambda args: object(),
                 _target_doc=lambda sw, args: object()), \
            patched(sw_com, drawing_dimension_batch=fake_batch):
        r = ops_drawing.drawing_dimension({
            "doc": "图", "items": [{"a": {"pointMm": [1, 2]}, "expectMm": 10}],
            "view": "工程图视图1", "kind": "diameter", "tolMm": 0.1,
            "fontName": "Arial", "stopOnError": True,
        })
        expect(r.get("batch") is True and r.get("count") == 1, f"应走批量回包：{r}")
        expect(captured.get("view_name") == "工程图视图1"
               and captured.get("kind") == "diameter"
               and abs(captured.get("tol_mm") - 0.1) < 1e-9
               and captured.get("font_name") == "Arial"
               and captured.get("stop_on_error") is True,
               f"批量默认参数转发不对：{captured}")
        err = None
        try:
            ops_drawing.drawing_dimension({"doc": "图", "items": []})
        except sw_com.SwError as exc:
            err = exc
        expect(err is not None and "BAD_REQUEST" in str(err), "空 items 应报 BAD_REQUEST")


def main() -> None:
    tests = [
        test_drawing_views_fields,
        test_review_view_list,
        test_dxf_to_svg,
        test_drawing_export_svg_and_compat,
        test_export_failure_dirty_data,
        test_drawing_dimension_batch_forwarding,
        test_sheetmetal_flatten_dxf,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print(f"P9 drawing/sheetmetal offline regression: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()