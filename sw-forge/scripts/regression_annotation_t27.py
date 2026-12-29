# -*- coding: utf-8 -*-
"""T27 离线回归：原形位公差框（GtolFrame XML）与基准样式（不碰 SolidWorks/桥）。

覆盖：
  1. GtolFrame XML：平面度、垂直度+基准、位置度+直径+材料条件、非法参数
  2. drawing_gtol：add / list / delete、空白占位框清理、XML/附着/位置回读、
     失败自动回滚
  3. drawing_datum：displayStyle=square / round_gb 写入与回读

用法：
    python.exe scripts\\regression_annotation_t27.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "drawing" / "py"))
sys.path.insert(0, str(ROOT / "packages" / "core" / "py"))

import sw_com  # noqa: E402
import sw_drawing_anno as anno  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, msg_part, exc_type=sw_com.SwError):
    try:
        fn()
    except exc_type as exc:
        expect(msg_part in str(exc), "异常文案应含 %r，实际 %r" % (msg_part, str(exc)))
        return
    raise AssertionError("应抛 %s（含 %r），但没有抛" % (exc_type.__name__, msg_part))


# ---------------------------------------------------------------- 假 COM 对象
class FakeApp:
    def IsSame(self, a, b):
        return 1 if a is b else 0


class FakeSelectData:
    View = None


class FakeSelectionManager:
    def __init__(self, drw):
        self.drw = drw

    def CreateSelectData(self):
        return FakeSelectData()

    def GetSelectedObjectCount2(self, _mark):
        return 1 if self.drw._selected_ent is not None else 0


class FakeEnt:
    def __init__(self, drw):
        self.drw = drw

    def Select4(self, append, data):
        self.drw._selected_ent = self
        return True


class FakeAnnotation:
    def __init__(self, drw, name, kind, owner, pos_mm, attached_ent):
        self.drw = drw
        self.name = name
        self.kind = kind
        self.owner = owner
        self.pos_mm = list(pos_mm)
        self.attached_ent = attached_ent

    def GetName(self):
        return self.name

    def GetPosition(self):
        return (self.pos_mm[0] / 1000.0, self.pos_mm[1] / 1000.0, 0.0)

    def SetPosition(self, x, y, z):
        if self.drw.refuse_position:
            return False
        self.pos_mm = [float(x) * 1000.0, float(y) * 1000.0]
        return True

    def GetAttachedEntityCount2(self):
        return 1 if self.attached_ent is not None else 0

    def GetAttachedEntityCount3(self):
        return 1 if self.attached_ent is not None else 0

    def GetAttachedEntities3(self):
        if self.attached_ent is None:
            return ()
        if self.drw.attach_wrong_once:
            self.drw.attach_wrong_once = False
            return (object(),)
        return (self.attached_ent,)

    def Select2(self, append, mark):
        self.drw.selected_ann = self
        return True


class FakeFrame:
    def __init__(self, drw, corrupt_once=False):
        self.drw = drw
        self.xml = ""
        self.corrupt_once = bool(corrupt_once)

    def SetSymbolXml(self, xml):
        self.xml = str(xml)
        return True

    def GetSymbolXml(self):
        if self.corrupt_once:
            self.corrupt_once = False
            return self.xml.replace("0.015", "0.02")
        return self.xml


class FakeGtol:
    def __init__(self, drw, ann, placeholder_frames=0, corrupt_first=False):
        self.drw = drw
        self.ann = ann
        self.frames = [FakeFrame(drw) for _ in range(placeholder_frames)]
        self.format = 1
        self.corrupt_first = bool(corrupt_first)
        self.legacy_texts = []

    def GetAnnotation(self):
        return self.ann

    def CanConvertFormat(self):
        return True

    def ConvertFormat(self):
        self.format = 2
        return 0

    def GetFormat(self):
        return self.format

    def AddFrame(self):
        self.frames.append(FakeFrame(self.drw, corrupt_once=self.corrupt_first))
        self.corrupt_first = False
        return True

    def GetFrameCount(self):
        return len(self.frames)

    def GetFrame(self, index):
        i = int(index) - 1
        if i < 0 or i >= len(self.frames):
            return None
        return self.frames[i]

    def DeleteFrame(self, index):
        i = int(index) - 1
        if i < 0 or i >= len(self.frames):
            return False
        del self.frames[i]
        return True

    def GetTextCount(self):
        return len(self.legacy_texts)

    def GetTextAtIndex(self, index):
        i = int(index)
        return self.legacy_texts[i] if 0 <= i < len(self.legacy_texts) else ""


class FakeDatumTag:
    def __init__(self, drw, ann, label="A", style=2):
        self.drw = drw
        self.ann = ann
        self.label = label
        self.style = style

    def GetAnnotation(self):
        return self.ann

    def GetLabel(self):
        return self.label

    def SetLabel(self, label):
        self.label = str(label)
        return True

    def GetDisplayStyle(self):
        return self.style

    def SetDisplayStyle(self, flag, style):
        self.style = int(style)
        return True

    def GetNext(self):
        return None


class FakeView:
    def __init__(self, drw, name, vtype):
        self.drw = drw
        self.Name = name
        self.Type = vtype
        self.next = None
        self._gtol = []
        self._datum = []

    def GetNextView(self):
        return self.next

    def GetOutline(self):
        return (0.0, 0.0, 0.297, 0.210)

    def GetGTols(self):
        return tuple(self._gtol)

    def GetDatumTags(self):
        return tuple(self._datum)

    def GetDatumTagCount(self):
        return len(self._datum)

    def GetFirstDatumTag(self):
        return self._datum[0] if self._datum else None


class FakeDrw:
    def __init__(self, placeholder_frames=0):
        self.sheet_view = FakeView(self, "图纸1", sw_com.VIEW_TYPE_SHEET)
        self.model_view = FakeView(self, "工程图视图1", 7)
        self.sheet_view.next = self.model_view
        self.SelectionManager = FakeSelectionManager(self)
        self.edge_obj = FakeEnt(self)
        self._counter = 0
        self._selected_ent = None
        self.selected_ann = None
        self.refuse_position = False
        self.corrupt_xml_once = False
        self.attach_wrong_once = False
        self.placeholder_frames = int(placeholder_frames)

    def GetFirstView(self):
        return self.sheet_view

    def GetActiveDrawingView(self):
        return self.model_view

    @property
    def ActiveDrawingView(self):
        return self.model_view

    def ActivateView(self, name):
        return True

    def ClearSelection2(self, include_sketch_segments=True):
        self._selected_ent = None
        self.selected_ann = None
        return True

    def GraphicsRedraw2(self):
        return None

    def InsertGtol(self):
        self._counter += 1
        name = "DetailItem%d" % self._counter
        target = self._selected_ent
        ann = FakeAnnotation(self, name, "gtol", None, [50.0, 60.0], target)
        sym = FakeGtol(self, ann, placeholder_frames=self.placeholder_frames,
                       corrupt_first=self.corrupt_xml_once)
        self.corrupt_xml_once = False
        ann.owner = sym
        self.model_view._gtol.append(sym)
        return sym

    def InsertDatumTag2(self):
        if self._selected_ent is None:
            return None
        self._counter += 1
        name = "DetailItem%d" % self._counter
        ann = FakeAnnotation(self, name, "datum", None, [50.0, 60.0],
                             self._selected_ent)
        tag = FakeDatumTag(self, ann, "A")
        ann.owner = tag
        self.model_view._datum.append(tag)
        return tag

    def EditDelete(self):
        ann = self.selected_ann
        if ann is None:
            return
        for view in (self.sheet_view, self.model_view):
            for bucket in (view._gtol, view._datum):
                bucket[:] = [item for item in bucket if item.ann is not ann]
        self.selected_ann = None


def with_fake(fn, placeholder_frames=0):
    orig = {
        "doc_type": anno._doc_type,
        "view_find": anno._view_find,
        "dwg_target": anno._dwg_target,
        "dwg_app": anno._dwg_app,
    }
    fake_app = FakeApp()
    anno._doc_type = lambda _d: sw_com.SW_DOC_DRAWING
    anno._view_find = lambda drw, name: drw.model_view
    anno._dwg_target = lambda view, target, drw=None, **kw: (
        drw.edge_obj, {"ptsMm": [[10.0, 20.0], [30.0, 20.0]]})
    anno._dwg_app = lambda app=None: fake_app if app is None else app
    try:
        return fn(FakeDrw(placeholder_frames=placeholder_frames))
    finally:
        sw_com._doc_type = orig["doc_type"]  # noqa: SLF001
        anno._doc_type = orig["doc_type"]
        anno._view_find = orig["view_find"]
        anno._dwg_target = orig["dwg_target"]
        anno._dwg_app = orig["dwg_app"]


# ---------------------------------------------------------------- XML
def test_xml():
    xml = anno._dwg_gtol_build_xml("flatness", 0.015, False, [])
    expect("IGTOL-FLAT" in xml and "0.015" in xml, "平面度 XML 不对：%s" % xml)
    expect(xml.count("<DatumCompartment>") == 3, "应有 3 个空基准格：%s" % xml)

    xml2 = anno._dwg_gtol_build_xml("垂直度", "0.018", False, ["a"])
    expect("IGTOL-PERP" in xml2 and "<DatumLetter>A</DatumLetter>" in xml2,
           "垂直度 XML 不对：%s" % xml2)

    xml3 = anno._dwg_gtol_build_xml("position", "0.5", True, ["A", "B"], "M")
    expect("<PrimaryRangeSymbol>phi</PrimaryRangeSymbol>" in xml3
           and "MaximumMaterialCondition" in xml3
           and "<DatumLetter>B</DatumLetter>" in xml3,
           "位置度 XML 不对：%s" % xml3)

    expect_raises(lambda: anno._dwg_gtol_build_xml("flatness", 0.015, False, ["A"]),
                  "形状公差不能引用基准")
    expect_raises(lambda: anno._dwg_gtol_build_xml("perpendicularity", 0.015, False, []),
                  "必须显式提供基准")
    expect_raises(lambda: anno._dwg_gtol_build_xml("flatness", 0.015, True, []),
                  "不支持圆柱公差带")
    expect_raises(lambda: anno._dwg_gtol_build_xml("flatness", 0, False, []),
                  "有限正数")
    expect_raises(lambda: anno._dwg_gtol_build_xml("flatness", 0.015, False, ["A", "A"]),
                  "不得重复")
    expect_raises(lambda: anno._dwg_gtol_build_xml("weird", 0.015, False, []),
                  "不支持的形位公差特性")


# ---------------------------------------------------------------- 形位公差框
def test_gtol():
    def run(drw):
        # 平面度 + 空白占位框清理
        r = sw_com.drawing_gtol(
            drw, action="add", characteristic="flatness", tolerance=0.015,
            target={"type": "EDGE", "index": 0}, view_name="工程图视图1",
            position_mm=[100, 120])
        expect(r["ok"] and r["readbackVerified"], "平面度框应写读通过：%s" % r)
        expect(r["item"]["frameCount"] == 1 and r["item"]["format"] == 2,
               "GTol 应只剩 1 个 XML 框：%s" % r["item"])
        expect(r["item"]["text"] == "平面度 0.015", "文本摘要不对：%s" % r["item"])
        expect(r["item"]["attached"] is True
               and r["attachment"]["targetSame"] is True,
               "应挂接到目标边：%s" % r["attachment"])
        expect(r["positionMm"] == [100.0, 120.0], "位置回读不对：%s" % r["positionMm"])
        first_name = r["name"]

        # 垂直度 + 基准 A
        r2 = sw_com.drawing_gtol(
            drw, action="add", characteristic="perpendicularity", tolerance="0.018",
            datums=["A"], target={"type": "EDGE", "index": 1},
            view_name="工程图视图1", position_mm=[110, 130])
        expect(r2["ok"] and r2["readbackVerified"], "垂直度框应写读通过：%s" % r2)
        expect("垂直度 0.018" in r2["item"]["text"]
               and "基准 A" in r2["item"]["text"],
               "垂直度摘要不对：%s" % r2["item"]["text"])
        second_name = r2["name"]

        lst = sw_com.drawing_gtol(drw, action="list")
        expect(lst["count"] == 2 and len(lst["items"]) == 2,
               "列表应有 2 个公差框：%s" % lst)
        expect(all("_ann" not in it and "_gtol" not in it for it in lst["items"]),
               "列表出口不应带内部 COM 字段")

        # XML 回读不一致 → 回滚
        before = sw_com.drawing_gtol(drw, action="list")["count"]
        drw.corrupt_xml_once = True
        expect_raises(lambda: sw_com.drawing_gtol(
            drw, action="add", characteristic="flatness", tolerance=0.015,
            target={"type": "EDGE", "index": 0}, view_name="工程图视图1",
            position_mm=[100, 150]), "ANNOT_READBACK_MISMATCH")
        expect(sw_com.drawing_gtol(drw, action="list")["count"] == before,
               "XML 回读失败应回滚")

        # 附着对象不一致 → 回滚
        drw.attach_wrong_once = True
        expect_raises(lambda: sw_com.drawing_gtol(
            drw, action="add", characteristic="flatness", tolerance=0.015,
            target={"type": "EDGE", "index": 0}, view_name="工程图视图1",
            position_mm=[100, 150]), "ANNOT_READBACK_MISMATCH")
        expect(sw_com.drawing_gtol(drw, action="list")["count"] == before,
               "附着不一致应回滚")

        # SetPosition 失败 → 回滚
        drw.refuse_position = True
        expect_raises(lambda: sw_com.drawing_gtol(
            drw, action="add", characteristic="flatness", tolerance=0.015,
            target={"type": "EDGE", "index": 0}, view_name="工程图视图1",
            position_mm=[100, 150]), "ANNOT_POSITION_FAILED")
        expect(sw_com.drawing_gtol(drw, action="list")["count"] == before,
               "SetPosition 失败应回滚")
        drw.refuse_position = False

        # 参数检查
        expect_raises(lambda: sw_com.drawing_gtol(
            drw, action="add", characteristic="flatness", tolerance=0.015),
            "target")
        expect_raises(lambda: sw_com.drawing_gtol(
            drw, action="add", characteristic="flatness", tolerance=0.015,
            target={"type": "EDGE", "index": 0}, view_name="工程图视图1"),
            "positionMm")

        # 删除
        d = sw_com.drawing_gtol(drw, action="delete", names=[first_name, second_name])
        expect(d["ok"] and sorted(d["deleted"]) == sorted([first_name, second_name])
               and d["after"] == 0, "批量删除公差框应成功：%s" % d)
        d2 = sw_com.drawing_gtol(drw, action="delete", name=first_name)
        expect((not d2["ok"]) and d2["missing"] == [first_name],
               "重复删除应报 missing：%s" % d2)

    with_fake(run, placeholder_frames=1)


# ---------------------------------------------------------------- 基准样式
def test_datum_style():
    def run(drw):
        r = sw_com.drawing_datum(
            drw, action="add", label="A", target={"type": "EDGE", "index": 0},
            view_name="工程图视图1", display_style="square")
        expect(r["ok"] and r["item"]["displayStyle"] == 1
               and r["item"]["displayStyleName"] == "square",
               "square 样式回读不对：%s" % r)
        r2 = sw_com.drawing_datum(
            drw, action="add", label="B", target={"type": "EDGE", "index": 1},
            view_name="工程图视图1", display_style="round_gb")
        expect(r2["ok"] and r2["item"]["displayStyle"] == 2
               and r2["item"]["displayStyleName"] == "round_gb",
               "round_gb 样式回读不对：%s" % r2)
        expect_raises(lambda: sw_com.drawing_datum(
            drw, action="add", label="C", target={"type": "EDGE", "index": 1},
            display_style="weird"), "displayStyle")

    with_fake(run)


# ---------------------------------------------------------------- 旧式 GTol 文本回读
def test_legacy_gtol_list():
    def run(drw):
        ann = FakeAnnotation(drw, "DetailItem65", "gtol", None, [360.0, 275.0], None)
        sym = FakeGtol(drw, ann)
        sym.legacy_texts = ["<GTOL-FLAT>", "0.015"]
        ann.owner = sym
        drw.sheet_view._gtol.append(sym)
        lst = sw_com.drawing_gtol(drw, action="list")
        item = next(it for it in lst["items"] if it["name"] == "DetailItem65")
        expect(item["format"] == 1 and item["text"] == "<GTOL-FLAT> 0.015"
               and item["legacyTexts"] == ["<GTOL-FLAT>", "0.015"],
               "旧式 GTol 应读出文本段：%s" % item)

    with_fake(run)


# ---------------------------------------------------------------- 非工程图
def test_doc_type_guard():
    old = anno._doc_type
    anno._doc_type = lambda _d: sw_com.SW_DOC_PART
    try:
        expect_raises(lambda: sw_com.drawing_gtol(object(), action="list"),
                      "只对工程图有效")
    finally:
        anno._doc_type = old


def main():
    tests = [test_xml, test_gtol, test_datum_style, test_legacy_gtol_list, test_doc_type_guard]
    passed = 0
    for fn in tests:
        fn()
        passed += 1
        print("PASS", fn.__name__)
    print("T27 offline regression: %d/%d passed" % (passed, len(tests)))


if __name__ == "__main__":
    main()