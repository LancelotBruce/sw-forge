# -*- coding: utf-8 -*-
"""T26 离线回归：表面粗糙度符号与基准标签（不碰 SolidWorks、不连桥）。

覆盖：
  1. 参数归一化：Ra 文本、符号类型、基准标签、非法入参
  2. sw_com.drawing_roughness 假 COM：独立符号/挂边符号 add、list、delete、
     回读不一致回滚、位置失败回滚
  3. sw_com.drawing_datum 假 COM：A/B/C 标签 add、list、delete、
     标签回读不一致回滚、位置失败回滚

用法：
    D:\\Python\\python.exe scripts\\regression_annotation_t26.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "drawing" / "py"))
sys.path.insert(0, str(ROOT / "packages" / "core" / "py"))

import sw_com  # noqa: E402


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
class FakeAnnotation:
    def __init__(self, drw, name, kind, owner, pos_mm, attached_count):
        self.drw = drw
        self.name = name
        self.kind = kind
        self.owner = owner
        self.pos_mm = list(pos_mm)
        self.attached_count = int(attached_count)

    def GetName(self):
        return self.name

    def GetPosition(self):
        return (self.pos_mm[0] / 1000.0, self.pos_mm[1] / 1000.0, 0.0)

    def SetPosition(self, x, y, z):
        if self.drw.refuse_position:
            return False
        if self.kind == "datum":
            # SW2025 实测：挂接基准标签的 SetPosition 只推得动 X，Y 受边约束
            self.pos_mm[0] = float(x) * 1000.0
        else:
            self.pos_mm = [float(x) * 1000.0, float(y) * 1000.0]
        return True

    def GetAttachedEntityCount2(self):
        return self.attached_count

    def Select2(self, append, mark):
        self.drw.selected_ann = self
        return True


class FakeSFSymbol:
    def __init__(self, ann, sym_type, text, attached):
        self.ann = ann
        self.sym_type = int(sym_type)
        self.text = text
        self.attached = bool(attached)

    def GetAnnotation(self):
        return self.ann

    def GetSymbolType(self):
        return self.sym_type

    def GetSymbol(self):
        return self.sym_type

    def GetText(self, which):
        return self.text if int(which) == 5 else ""

    def IsAttached(self):
        return bool(self.ann.attached_count)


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
        if self.drw.corrupt_label_once:
            self.drw.corrupt_label_once = False
            self.label = "Z"
            return True
        self.label = str(label)
        return True

    def GetDisplayStyle(self):
        return self.style

    def GetNext(self):
        return None


class FakeView:
    def __init__(self, drw, name, vtype):
        self.drw = drw
        self.Name = name
        self.Type = vtype
        self.next = None
        self._sf = []
        self._datum = []

    def GetNextView(self):
        return self.next

    def GetOutline(self):
        return (0.0, 0.0, 0.297, 0.210)

    def GetSFSymbols(self):
        return tuple(self._sf)

    def GetSFSymbolCount(self):
        return len(self._sf)

    def GetDatumTags(self):
        return tuple(self._datum)

    def GetDatumTagCount(self):
        return len(self._datum)

    def GetFirstDatumTag(self):
        return self._datum[0] if self._datum else None


class FakeExt:
    def __init__(self, drw):
        self.drw = drw

    def InsertSurfaceFinishSymbol3(self, *args):
        expect(len(args) == 14, "InsertSurfaceFinishSymbol3 应有 14 个参数，实际 %d" % len(args))
        sym_type = int(args[0])
        leader_type = int(args[1])
        text = str(args[11])
        drw = self.drw
        drw._counter += 1
        name = "DetailItem%d" % drw._counter
        attached = bool(drw._selected_ent and leader_type == 1)
        view = drw.model_view if attached else drw.sheet_view
        ann = FakeAnnotation(drw, name, "sf", None, [0.0, 0.0],
                             attached_count=1 if attached else 0)
        text_val = text + "!" if drw.corrupt_text_once else text
        if drw.corrupt_text_once:
            drw.corrupt_text_once = False
        sym = FakeSFSymbol(ann, sym_type, text_val, attached)
        ann.owner = sym
        view._sf.append(sym)
        return sym


class FakeDrw:
    def __init__(self):
        self.sheet_view = FakeView(self, "图纸1", sw_com.VIEW_TYPE_SHEET)
        self.model_view = FakeView(self, "工程图视图1", 7)
        self.sheet_view.next = self.model_view
        self.Extension = FakeExt(self)
        self._counter = 0
        self._selected_ent = False
        self.selected_ann = None
        self.refuse_position = False
        self.corrupt_text_once = False
        self.corrupt_label_once = False

    def GetFirstView(self):
        return self.sheet_view

    def ClearSelection2(self, include_sketch_segments=True):
        self._selected_ent = False
        self.selected_ann = None
        return True

    def GraphicsRedraw2(self):
        return None

    def InsertDatumTag2(self):
        if not self._selected_ent:
            return None
        self._counter += 1
        name = "DetailItem%d" % self._counter
        ann = FakeAnnotation(self, name, "datum", None, [50.0, 60.0], 1)
        tag = FakeDatumTag(self, ann, "A")
        ann.owner = tag
        self.model_view._datum.append(tag)
        return tag

    def EditDelete(self):
        ann = self.selected_ann
        if ann is None:
            return
        for view in (self.sheet_view, self.model_view):
            for bucket in (view._sf, view._datum):
                bucket[:] = [item for item in bucket if item.ann is not ann]
        self.selected_ann = None


def with_fake(fn):
    orig_doc_type = sw_com._doc_type
    orig_activate = sw_com._dwg_activate_and_select_edge
    sw_com._doc_type = lambda _d: sw_com.SW_DOC_DRAWING

    def fake_activate(drw, view, target):
        drw._selected_ent = True
        return object(), {"ptsMm": [[10.0, 20.0], [30.0, 20.0]]}

    sw_com._dwg_activate_and_select_edge = fake_activate
    try:
        return fn(FakeDrw())
    finally:
        sw_com._doc_type = orig_doc_type
        sw_com._dwg_activate_and_select_edge = orig_activate


# ---------------------------------------------------------------- 归一化
def test_normalize():
    expect(sw_com._dwg_sf_text(3.2) == "Ra 3.2", "3.2 应写成 Ra 3.2")
    expect(sw_com._dwg_sf_text("1.6") == "Ra 1.6", "字符串 1.6 应写成 Ra 1.6")
    expect(sw_com._dwg_sf_text("Ra 0.8") == "Ra 0.8", "已有 Ra 前缀不应重复")
    expect(sw_com._dwg_sf_text(None, "Ra 6.3") == "Ra 6.3", "text 应优先")
    expect_raises(lambda: sw_com._dwg_sf_text(None), "ra")
    expect_raises(lambda: sw_com._dwg_sf_text(0), "> 0")
    expect_raises(lambda: sw_com._dwg_sf_text(True), "bool")

    expect(sw_com._dwg_sf_symbol_type("basic") == 0, "basic 应为 0")
    expect(sw_com._dwg_sf_symbol_type("machining") == 1, "machining 应为 1")
    expect(sw_com._dwg_sf_symbol_type("no_machining") == 2, "no_machining 应为 2")
    expect_raises(lambda: sw_com._dwg_sf_symbol_type("weird"), "symbolType")

    expect(sw_com._dwg_datum_label(None) == "A", "默认标签 A")
    expect(sw_com._dwg_datum_label("b") == "B", "标签应转大写")
    expect_raises(lambda: sw_com._dwg_datum_label("基准"), "基准标签")


# ---------------------------------------------------------------- 粗糙度
def test_roughness():
    def run(drw):
        # 独立符号
        r = sw_com.drawing_roughness(
            drw, action="add", ra=3.2, symbol_type="basic", position_mm=[80, 55])
        expect(r["ok"] and r["readbackVerified"], "独立粗糙度应写读通过：%s" % r)
        expect(r["item"]["text"] == "Ra 3.2", "文本应为 Ra 3.2：%s" % r["item"])
        expect(r["item"]["attached"] is False, "独立符号不应挂接")
        expect(r["item"]["positionMm"] == [80.0, 55.0],
               "位置应为 [80,55]：%s" % r["item"]["positionMm"])
        stand_name = r["name"]

        # 挂边符号（省略 positionMm → 边中点 + 12mm）
        r2 = sw_com.drawing_roughness(
            drw, action="add", ra=1.6, target={"type": "EDGE", "index": 0},
            view_name="工程图视图1")
        expect(r2["ok"] and r2["readbackVerified"], "挂边粗糙度应写读通过：%s" % r2)
        expect(r2["item"]["attached"] is True and r2["item"]["attachedCount"] == 1,
               "挂边符号应 attached=True：%s" % r2["item"])
        expect(r2["view"] == "工程图视图1", "应落在模型视图")
        expect(r2["positionMm"] == [32.0, 32.0],
               "默认落点应为 (20,20)+12=(32,32)：%s" % r2["positionMm"])
        attach_name = r2["name"]

        # 列表
        lst = sw_com.drawing_roughness(drw, action="list")
        expect(lst["count"] == 2 and len(lst["items"]) == 2,
               "列表应有 2 个符号：%s" % lst)
        expect(all("_ann" not in it and "_sf" not in it for it in lst["items"]),
               "列表出口不应带内部 COM 字段")
        expect(sw_com.drawing_roughness(drw, action="list", view_name="图纸1")["count"] == 1,
               "按视图过滤应只剩图纸1 的 1 个")

        # 回读不一致回滚
        drw.corrupt_text_once = True
        before = sw_com.drawing_roughness(drw, action="list")["count"]
        expect_raises(lambda: sw_com.drawing_roughness(
            drw, action="add", ra=6.3, position_mm=[90, 80]), "ANNOT_READBACK_MISMATCH")
        expect(sw_com.drawing_roughness(drw, action="list")["count"] == before,
               "回读失败应回滚，不留下新符号")

        # 位置失败回滚
        drw.refuse_position = True
        expect_raises(lambda: sw_com.drawing_roughness(
            drw, action="add", ra=6.3, position_mm=[90, 80]), "ANNOT_POSITION_FAILED")
        expect(sw_com.drawing_roughness(drw, action="list")["count"] == before,
               "SetPosition 失败应回滚")
        drw.refuse_position = False

        # 参数错误
        expect_raises(lambda: sw_com.drawing_roughness(drw, action="add", ra=3.2),
                      "positionMm")
        expect_raises(lambda: sw_com.drawing_roughness(drw, action="delete"),
                      "name")

        # 删除一个、再删不存在的
        d = sw_com.drawing_roughness(drw, action="delete", name=stand_name)
        expect(d["ok"] and d["deleted"] == [stand_name] and d["after"] == 1,
               "删除独立符号应成功并回到 1 个：%s" % d)
        d2 = sw_com.drawing_roughness(drw, action="delete", name="NO_SUCH_ANN")
        expect((not d2["ok"]) and d2["missing"] == ["NO_SUCH_ANN"],
               "删不存在的标注应报 missing：%s" % d2)
        d3 = sw_com.drawing_roughness(drw, action="delete", names=[attach_name])
        expect(d3["ok"] and d3["after"] == 0, "挂边符号也应可删：%s" % d3)

    with_fake(run)


# ---------------------------------------------------------------- 基准标签
def test_datum():
    def run(drw):
        names = []
        for label, pos in (("A", None), ("b", None), ("C", [40, 50])):
            kwargs = {}
            if pos is not None:
                kwargs["position_mm"] = pos
            r = sw_com.drawing_datum(
                drw, action="add", label=label, target={"type": "EDGE", "index": 1},
                view_name="工程图视图1", **kwargs)
            want = label.upper()
            expect(r["ok"] and r["readbackVerified"], "基准 %s 应写读通过：%s" % (want, r))
            expect(r["item"]["label"] == want and r["item"]["attached"] is True,
                   "基准标签回读不对：%s" % r["item"])
            if pos is not None:
                expect(r["positionMm"][0] == 40.0,
                       "基准 X 位置应推到 40：%s" % r["positionMm"])
            names.append(r["name"])

        lst = sw_com.drawing_datum(drw, action="list")
        expect(lst["count"] == 3, "应有 3 个基准标签：%s" % lst)
        expect([it["label"] for it in lst["items"]] == ["A", "B", "C"],
               "标签清单应为 A/B/C：%s" % [it["label"] for it in lst["items"]])
        expect(all(it["attached"] for it in lst["items"]), "三个基准都应挂接")

        # 标签回读不一致回滚
        drw.corrupt_label_once = True
        expect_raises(lambda: sw_com.drawing_datum(
            drw, action="add", label="D", target={"type": "EDGE", "index": 2},
            view_name="工程图视图1"), "ANNOT_READBACK_MISMATCH")
        expect(sw_com.drawing_datum(drw, action="list")["count"] == 3,
               "基准回读失败应回滚，数量保持 3")

        # 位置失败回滚
        drw.refuse_position = True
        expect_raises(lambda: sw_com.drawing_datum(
            drw, action="add", label="D", target={"type": "EDGE", "index": 2},
            view_name="工程图视图1", position_mm=[80, 100]), "ANNOT_POSITION_FAILED")
        expect(sw_com.drawing_datum(drw, action="list")["count"] == 3,
               "基准 SetPosition 失败应回滚")
        drw.refuse_position = False

        # 缺 target / 非法标签
        expect_raises(lambda: sw_com.drawing_datum(drw, action="add", label="A"),
                      "target")
        expect_raises(lambda: sw_com.drawing_datum(
            drw, action="add", label="基准", target={"type": "EDGE", "index": 0}),
            "基准标签")

        # 删除 B、C
        d = sw_com.drawing_datum(drw, action="delete", names=[names[1], names[2]])
        expect(d["ok"] and sorted(d["deleted"]) == sorted([names[1], names[2]])
               and d["after"] == 1, "批量删除基准应成功：%s" % d)
        d2 = sw_com.drawing_datum(drw, action="delete", names=[names[1]])
        expect((not d2["ok"]) and d2["missing"] == [names[1]],
               "重复删除应报 missing：%s" % d2)

    with_fake(run)


# ---------------------------------------------------------------- 非工程图拒绝
def test_doc_type_guard():
    old = sw_com._doc_type
    sw_com._doc_type = lambda _d: sw_com.SW_DOC_PART
    try:
        expect_raises(lambda: sw_com.drawing_roughness(object(), action="list"),
                      "只对工程图有效")
        expect_raises(lambda: sw_com.drawing_datum(object(), action="list"),
                      "只对工程图有效")
    finally:
        sw_com._doc_type = old


def main():
    tests = [test_normalize, test_roughness, test_datum, test_doc_type_guard]
    passed = 0
    for fn in tests:
        fn()
        passed += 1
        print("PASS", fn.__name__)
    print("T26 offline regression: %d/%d passed" % (passed, len(tests)))


if __name__ == "__main__":
    main()