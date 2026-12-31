# -*- coding: utf-8 -*-
"""离线回归：工程图剖视安全（label 冲突/替换/hatch=0 回滚/删除）与导出交付闭环。

壳体_v5.1 实战暴露：
  - 重复 drawing_section(label="A") 会悄悄追加同名「剖面视图 A-A」，旧剖视仍在；
  - 合法 C1 倒角导致下游剖视 hatch=0，但 drawing_section 仍 ok=true；
  - drawing_export 后文档置脏，verify_delivery 报 DELIVERY_STALE；
  - review summary.views 只数模型视图，与 list_views 含图纸的条数口径不同。

用法：
    python.exe scripts\\regression_v51_drawing_safety.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
DRAWING_PY = ROOT / "packages" / "drawing" / "py"
for path in (CORE_PY, DRAWING_PY):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import forge_server  # noqa: E402,F401
import sw_com  # noqa: E402
import ops_drawing  # noqa: E402
import drawing_review  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _SecOwner:
    def __init__(self, label):
        self.label = label

    def GetLabel(self):
        return self.label


class _FakeView:
    def __init__(self, name, vtype=6, label="", parent=None, hatch=4,
                 edges=20, pos=(0.1, 0.1, 0.0)):
        self.Name = name
        self.Type = vtype
        self.Position = pos
        self.ScaleRatio = (1.0, 1.0)
        self.label = label
        self.parent = parent
        self.hatch = hatch
        self.edges = edges
        self.next = None

    def GetBaseView(self):
        return self.parent

    def GetSection(self):
        return _SecOwner(self.label) if self.Type == 2 else None

    def GetFaceHatchCount(self):
        return self.hatch

    def GetVisibleComponents(self):
        return (object(),)

    def GetVisibleEntityCount2(self, comp, flag):
        return self.edges

    def GetNextView(self):
        return self.next


class _FakeExt:
    def __init__(self, doc):
        self.doc = doc

    def SelectByID2(self, name, typ, x, y, z, append, mark, callout, sel):
        self.doc.sel_arg = (name, typ, append, mark)
        ok = any(v.Name == name for v in self.doc.views)
        if ok:
            self.doc.sel_name = name
        return ok


class _FakeDrw:
    def __init__(self):
        self.views = []
        self.dirty = True
        self.Extension = _FakeExt(self)
        self.sel_name = None

    def _wire(self):
        for i, v in enumerate(self.views):
            v.next = self.views[i + 1] if i + 1 < len(self.views) else None

    def add(self, view):
        self.views.append(view)
        self._wire()
        return view

    def GetFirstView(self):
        self._wire()
        return self.views[0] if self.views else None

    def GetTitle(self):
        return "壳体_v5.1假图.SLDDRW"

    def ClearSelection2(self, flag):
        self.sel_name = None
        return True

    def EditDelete(self):
        if self.sel_name:
            self.views = [v for v in self.views if v.Name != self.sel_name]
            self._wire()
            self.sel_name = None
            return True
        return False

    def GetSaveFlag(self):
        return self.dirty


def _patch(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    return old


def _restore(obj, old):
    for k, v in old.items():
        setattr(obj, k, v)


def _base_create_doc(hatch_for_new=4):
    doc = _FakeDrw()
    parent = doc.add(_FakeView("工程图视图1"))
    old = doc.add(_FakeView("剖面视图 A-A", vtype=2, label="A", parent=parent, hatch=4))
    created = {}

    def fake_create(drw, **kw):
        created.update(kw)
        v = drw.add(_FakeView("剖面视图 %s-%s" % (kw["label"], kw["label"]),
                              vtype=2, label=kw["label"], parent=parent,
                              hatch=hatch_for_new))
        return {"name": v.Name, "label": kw["label"], "depthMm": kw["depth_mm"],
                "options": 0, "positionMm": [kw["place_mm"][0], kw["place_mm"][1]],
                "outlineMm": [0, 0, 10, 10]}

    return doc, old, created, fake_create


def test_section_label_conflict_and_replace():
    doc, old, created, fake_create = _base_create_doc()
    old_view_rows = [{"name": "工程图视图1", "outlineMm": [0, 0, 100, 100],
                      "positionMm": [50, 50, 0], "scale": 1.0}]
    patched = _patch(ops_drawing, _sw=lambda a: object(), _target_doc=lambda sw, a: doc)
    patched.update(_patch(sw_com, drawing_create_section=fake_create,
                          _drawing_views=lambda drw, include_sheet=True: old_view_rows,
                          doc_title=lambda drw: "壳体_v5.1假图.SLDDRW"))
    try:
        base = {"parentView": "工程图视图1", "line": [[0, 0], [70, 0]],
                "place": [200, 100], "modelCenterMm": [0, 0, 0],
                "outlineGate": "off"}
        err = None
        try:
            ops_drawing.drawing_section(dict(base, label="A"))
        except sw_com.SwError as exc:
            err = exc
        expect(err is not None and "SECTION_LABEL_EXISTS" in str(err),
               "同 label 不带 replaceExisting 应报 SECTION_LABEL_EXISTS：%r" % err)
        expect(not created, "冲突时不应调用 drawing_create_section：%s" % created)
        expect(any(v.Name == old.Name for v in doc.views), "旧剖视应保留")

        res = ops_drawing.drawing_section(dict(base, label="A", replaceExisting=True))
        expect(res.get("ok") is True and res.get("replaced") == ["剖面视图 A-A"],
               "replaceExisting 应回 replaced：%s" % res)
        expect(len([v for v in doc.views if v.Type == 2 and v.label == "A"]) == 1,
               "替换后同 label 剖视应只有 1 个：%s" % [v.Name for v in doc.views])
        listed = ops_drawing.drawing_section({"action": "list"})
        expect(listed.get("count") == 1 and listed["sections"][0]["label"] == "A",
               "action=list 应列出 1 个 A 剖视：%s" % listed)
        deleted = ops_drawing.drawing_section({"action": "delete", "label": "A"})
        expect(deleted.get("removed") == ["剖面视图 A-A"], "delete 应删掉 A：%s" % deleted)
        expect(not [v for v in doc.views if v.Type == 2], "删除后不应残留剖视")
    finally:
        _restore(ops_drawing, patched)
        _restore(sw_com, {k: patched[k] for k in (
            "drawing_create_section", "_drawing_views", "doc_title")})


def test_hatch_zero_rolls_back_and_allow_keeps():
    doc, _old, _created, fake_create = _base_create_doc(hatch_for_new=0)
    patched = _patch(ops_drawing, _sw=lambda a: object(), _target_doc=lambda sw, a: doc)
    patched.update(_patch(sw_com, drawing_create_section=fake_create,
                          _drawing_views=lambda drw, include_sheet=True: [],
                          doc_title=lambda drw: "壳体_v5.1假图.SLDDRW"))
    try:
        base = {"parentView": "工程图视图1", "line": [[0, 0], [70, 0]],
                "place": [200, 100], "outlineGate": "off", "label": "B"}
        err = None
        try:
            ops_drawing.drawing_section(dict(base))
        except sw_com.SwError as exc:
            err = exc
        expect(err is not None and "SECTION_NO_HATCH" in str(err),
               "hatch=0 应抛 SECTION_NO_HATCH：%r" % err)
        data = getattr(err, "data", None) or {}
        expect((data.get("rollback") or {}).get("ok") is True,
               "应自动回滚删除新剖视：%s" % data.get("rollback"))
        expect(not any(v.Name == "剖面视图 B-B" for v in doc.views),
               "回滚后不应残留 B 剖视：%s" % [v.Name for v in doc.views])
        expect((data.get("sectionDiagnosis") or {}).get("code") == "SECTION_NO_HATCH",
               "data 应带 sectionDiagnosis：%s" % data.get("sectionDiagnosis"))
        expect("自动删除" in str(err), "错误消息应说明已自动删除：%s" % str(err))

        kept = ops_drawing.drawing_section(dict(base, label="C", allowEmptyHatch=True))
        expect(kept.get("ok") is True and kept.get("emptyHatchAccepted") is True,
               "allowEmptyHatch=true 应保留并标记：%s" % kept)
        expect(kept.get("warning") and any(v.Name == "剖面视图 C-C" for v in doc.views),
               "保留时应给 warning 且视图存在：%s" % kept)
    finally:
        _restore(ops_drawing, patched)
        _restore(sw_com, {k: patched[k] for k in (
            "drawing_create_section", "_drawing_views", "doc_title")})


def test_export_dirty_flags_and_save_after_export():
    doc = _FakeDrw()
    doc.dirty = True

    def fake_save(drw, target, rebuilt=False):
        Path(target).write_text("0\nSECTION\n2\nENTITIES\n0\nLINE\n0\nENDSEC\n0\nEOF\n",
                                encoding="utf-8")
        return {"ok": True, "bytes": Path(target).stat().st_size, "errors": 0, "warnings": 0}

    def fake_save_in_place(drw):
        drw.dirty = False
        return {"ok": True, "dirty": False, "error": ""}

    old = _patch(ops_drawing, _sw=lambda a: object(), _target_doc=lambda sw, a: doc,
                 _extension_save_as=fake_save)
    old.update(_patch(sw_com, doc_title=lambda d: "壳体_v5.1假图.SLDDRW",
                      save_in_place=fake_save_in_place))
    try:
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "a.dxf")
            r1 = ops_drawing.drawing_export({"path": p1})
            expect(r1.get("dirtyAfterExport") is True and r1.get("needsSave") is True,
                   "导出后应报 dirtyAfterExport/needsSave：%s" % r1)
            expect("saveAfterExport=true" in str(r1.get("hint") or ""),
                   "dirty 时应提示 saveAfterExport 或 save：%s" % r1.get("hint"))
            p2 = os.path.join(td, "b.dxf")
            r2 = ops_drawing.drawing_export({"path": p2, "saveAfterExport": True})
            expect(r2.get("savedAfterExport") is True and r2.get("needsSave") is False,
                   "saveAfterExport=true 应保存并清脏标记：%s" % r2)
            expect(r2.get("dirtyAfterSave") is False, "应回 dirtyAfterSave=false：%s" % r2)
    finally:
        _restore(ops_drawing, old)
        _restore(sw_com, {k: old[k] for k in ("doc_title", "save_in_place")})


def test_review_summary_counts_sheet():
    views = [
        {"name": "图纸1", "type": 1, "typeName": "sheet", "kind": "sheet",
         "outlineMm": [0, 0, 594, 420], "positionMm": [0, 0, 0], "scale": 1.0},
        {"name": "工程图视图1", "type": 6, "typeName": "standard", "kind": "model",
         "outlineMm": [20, 20, 120, 100], "positionMm": [100, 100, 0], "scale": 0.5},
        {"name": "剖面视图 A-A", "type": 2, "typeName": "section", "kind": "section",
         "outlineMm": [200, 20, 280, 100], "positionMm": [250, 60, 0], "scale": 0.5},
    ]
    rep = drawing_review.build_report(
        sheet={"name": "图纸1", "sizeMm": [594, 420], "scale": 0.5},
        views=views, dims=[],
        model_dims={"available": False, "scanned": 0, "dimensions": []})
    s = rep["summary"]
    expect(s.get("modelViews") == 2 and s.get("sheetViews") == 1 and s.get("totalViews") == 3,
           "review 汇总应区分模型/图纸/总数：%s" % s)
    expect(s.get("views") == 2 and s.get("viewsIncludesSheet") is True,
           "summary.views 仍为模型视图数并标明含图纸：%s" % s)
    expect(rep["checks"]["viewList"]["count"] == 3,
           "viewList.count 应含图纸共 3 项：%s" % rep["checks"]["viewList"])


def main():
    tests = [
        test_section_label_conflict_and_replace,
        test_hatch_zero_rolls_back_and_allow_keeps,
        test_export_dirty_flags_and_save_after_export,
        test_review_summary_counts_sheet,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("PASS 工程图剖视安全替换/回滚与导出交付闭环")


if __name__ == "__main__":
    main()
