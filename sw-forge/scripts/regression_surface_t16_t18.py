# -*- coding: utf-8 -*-
"""T16/T18 离线回归：统一语义选择器 + 填充参数 + 边界曲面封装。

不连 SolidWorks：
    D:\\Python\\python.exe scripts\\regression_surface_t16_t18.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py", "packages/surface/py"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import sw_com  # noqa: E402
import semantic_select as ss  # noqa: E402
import ops_surface as ops  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakePoint(tuple):
    pass


class FakeSegment:
    def __init__(self, name, stype=0, start=(0.02, 0.0, 0.0), end=(0.04, 0.0, 0.0), radius=0.0):
        self._name = name
        self._type = stype
        self._start = point3(start)
        self._end = point3(end)
        self._radius = radius
        self.selected = []
        self._sm = None

    def GetName(self):
        return self._name

    def GetType(self):
        return self._type

    def GetStartPoint(self):
        return FakePoint(self._start)

    def GetEndPoint(self):
        return FakePoint(self._end)

    def GetRadius(self):
        return self._radius

    def Select2(self, append, mark):
        self.selected.append((bool(append), int(mark)))
        if self._sm is not None:
            if not append:
                self._sm.items = []
            self._sm.items.append((self._name, "SKETCHSEGMENT", int(mark), 24))
        return True


def point3(raw):
    vals = list(raw)
    while len(vals) < 3:
        vals.append(0.0)
    return tuple(float(v) for v in vals[:3])


class FakeContour:
    def __init__(self, segments, closed=True):
        self._segments = list(segments)
        self._closed = bool(closed)

    def IsClosed(self):
        return self._closed

    def GetSketchSegmentsCount(self):
        return len(self._segments)

    def GetSketchSegments(self):
        return tuple(self._segments)


class FakeSketch:
    def __init__(self, segments, contours=None, matrix=None):
        self._segments = list(segments)
        self._contours = list(contours) if contours is not None else []
        self.ModelToSketchTransform = FakeTransform(matrix)

    def GetSketchSegments(self):
        return tuple(self._segments)

    def GetSketchContours(self):
        return tuple(self._contours)


class FakeTransform:
    def __init__(self, data=None):
        # 模型→草图：平移 z=-50mm 表示草图在模型 z=+50mm 的偏移面上
        self.ArrayData = list(data) if data is not None else [
            1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, -0.05, 0.0, 0.0, 0.0, 1.0,
        ]


class FakeFeature:
    def __init__(self, name, ftype="Fake", sketch=None, selected=None):
        self.Name = name
        self._type = ftype
        self._sketch = sketch
        self._selected = selected if selected is not None else []
        self._sm = None
        self.next = None

    def GetTypeName2(self):
        return self._type

    def GetSpecificFeature2(self):
        return self._sketch

    def GetNextFeature(self):
        return self.next

    def Select2(self, append, mark):
        self._selected.append((bool(append), int(mark)))
        if self._sm is not None:
            if not append:
                self._sm.items = []
            self._sm.items.append((self.Name, "FEATURE", int(mark), 22))
        return True


class FakeSelectionManager:
    def __init__(self, doc):
        self.doc = doc
        self.EnableContourSelection = False
        self.items = []  # (name, kind, mark, type)

    def GetSelectedObjectCount2(self, _mark):
        return len(self.items)

    def GetSelectedObjectType3(self, index, _mark):
        return self.items[index - 1][3] if 0 < index <= len(self.items) else 0

    def GetSelectedObjectMark(self, index, _mark=None):
        return self.items[index - 1][2] if 0 < index <= len(self.items) else -1

    def SetSelectedObjectMark(self, index, mark, action):
        if not (0 < index <= len(self.items)):
            return False
        name, kind, _old, typ = self.items[index - 1]
        self.items[index - 1] = (name, kind, int(mark) if int(action) in (0, 1) else 0, typ)
        return True

    def AddSelectionListObject(self, _obj, _callout):
        self.items.append(("obj", "OBJECT", 0, 51))
        return True


class FakeExtension:
    def __init__(self, doc):
        self.doc = doc
        self.calls = []
        self.last_feature_added = None

    def GetLastFeatureAdded(self):
        return self.last_feature_added

    def SelectByID2(self, name, kind, x, y, z, append, mark, callout, option):
        self.calls.append({
            "name": str(name), "kind": str(kind),
            "x": float(x), "y": float(y), "z": float(z),
            "append": bool(append), "mark": int(mark),
        })
        sm = self.doc.SelectionManager
        if not append:
            sm.items = []
        if kind == "SELOBJGROUP":
            # SW2024 实机：只有所选草图段都是 mark=1、且成组也传 mark=1 才成功，
            # 生成 type=155 的选择组对象（保留其它非草图段选择）；成组后可用
            # SetSelectedObjectMark 改到目标 mark（引导线用 2）。
            segs = [it for it in sm.items if it[3] == 24 and it[2] == 1]
            others = [it for it in sm.items if not (it[3] == 24 and it[2] == 1)]
            if segs and int(mark) == 1:
                seg_names = [it[0] for it in segs]
                sm.items = others + [("|".join(seg_names), "SELOBJGROUP", 1, 155)]
                return True
            return False
        if kind == "SKETCHCONTOUR":
            sm.items.append((str(name), kind, int(mark), 120))
            return True
        if kind == "EXTSKETCHSEGMENT":
            sm.items.append((str(name), kind, int(mark), 24))
            return True
        if kind in ("SURFACEBODY", "SURFACEBODYFEATURE"):
            if str(name) in self.doc.body_names:
                sm.items.append((str(name), kind, int(mark), 75 if kind == "SURFACEBODY" else 25))
                return True
            return False
        if kind in ("EDGE", "FACE"):
            if self.doc.edge_points is None or (x, y, z) in self.doc.edge_points:
                sm.items.append(("", kind, int(mark), 51 if kind == "EDGE" else 2))
                return True
            return False
        # 通用特征选择
        sm.items.append((str(name), kind, int(mark), 9 if kind == "SKETCH" else 0))
        return kind in ("SKETCH", "PLANE")


class FakeFillFM:
    def __init__(self):
        self.calls = []

    def InsertFillSurface2(self, resolution, options, v1, v2, v3, v4):
        self.calls.append(("InsertFillSurface2", int(resolution), int(options)))
        return FakeFeature("曲面填充1", "FillRefSurface")


class FakeNetBlendFM:
    def __init__(self):
        self.calls = []

    def SetNetBlendCurveData(self, direction, index, tangency, draft, tangent_len, apply_all):
        self.calls.append(("SetNetBlendCurveData", direction, index, tangency, round(float(draft), 6),
                           float(tangent_len), bool(apply_all)))

    def SetNetBlendDirectionData(self, direction, influence, trim, closed, split):
        self.calls.append(("SetNetBlendDirectionData", direction, influence, trim, bool(closed), bool(split)))

    def InsertNetBlend2(self, *args):
        self.calls.append(("InsertNetBlend2",) + tuple(args))
        return FakeFeature("边界-曲面1", "NetBlend")


class FakeDoc:
    def __init__(self, features=None, body_names=None, edge_points=None):
        self.SelectionManager = FakeSelectionManager(self)
        self.Extension = FakeExtension(self)
        self.FeatureManager = None
        self.body_names = list(body_names or [])
        self.edge_points = edge_points
        self._features = list(features or [])
        for i, feat in enumerate(self._features):
            if i + 1 < len(self._features):
                feat.next = self._features[i + 1]
        if self._features:
            self.Extension.last_feature_added = self._features[-1]
        self.first_feature = self._features[0] if self._features else None

    @property
    def FirstFeature(self):
        return self.first_feature

    def FeatureByName(self, name):
        for feat in self._features:
            if feat.Name == name:
                return feat
        return None

    def GetFeatureCount(self):
        return len(self._features)

    def GetBodies2(self, kind, visible_only=True):
        if kind != 1:
            return () if kind == 0 else ()
        return tuple(FakeBody(n) for n in self.body_names)

    def ClearSelection2(self, _flag=True):
        self.SelectionManager.items = []
        return True

    def InsertLoftRefSurface2(self, *args):
        self.loft_calls = getattr(self, "loft_calls", [])
        self.loft_calls.append(tuple(args))
        return None


class FakeBody:
    def __init__(self, name):
        self.Name = name


def make_sketch_doc():
    seg_line = FakeSegment("直线1", 0, (0.02, 0.0, 0.0), (0.04, 0.02, 0.0))
    seg_arc = FakeSegment("圆弧1", 1, (0.0, 0.02, 0.0), (0.0, -0.02, 0.0), 0.04)
    contour = FakeContour([seg_arc], closed=True)
    sk = FakeSketch([seg_line, seg_arc], [contour])
    feat = FakeFeature("草图1", "ProfileFeature", sketch=sk)
    doc = FakeDoc(features=[feat])
    feat._sm = doc.SelectionManager
    seg_line._sm = doc.SelectionManager
    seg_arc._sm = doc.SelectionManager
    return doc, seg_line, seg_arc


def test_semantic_select():
    doc, seg_line, seg_arc = make_sketch_doc()

    # 1) 草图轮廓：点经 ModelToSketch 反变换落到 z=+50mm 的模型平面
    doc.SelectionManager.items = []
    info = ss.select(doc, {"kind": "sketch_contour", "sketch": "草图1", "index": 1}, mark=1)
    expect(info["via"] == "SKETCHCONTOUR" and info["closed"], "轮廓选择失败: %r" % (info,))
    call = doc.Extension.calls[-1]
    expect(call["kind"] == "SKETCHCONTOUR" and call["mark"] == 1, "轮廓 mark/type 不对: %r" % call)
    expect(abs(call["z"] - 0.05) < 1e-9, "偏移草图轮廓点变换错误: %r" % call)
    expect(doc.SelectionManager.EnableContourSelection is False, "EnableContourSelection 未复位")

    # 2) 草图段：按 段名@草图名 + EXTSKETCHSEGMENT 选
    doc.SelectionManager.items = []
    info = ss.select(doc, {"kind": "sketch_segment", "sketch": "草图1", "name": "直线1"}, mark=1)
    expect(info["via"] == "EXTSKETCHSEGMENT" and info["label"] == "直线1@草图1", "草图段选择失败: %r" % info)
    call = doc.Extension.calls[-1]
    expect(call["name"] == "直线1@草图1" and call["kind"] == "EXTSKETCHSEGMENT", "草图段全名错误: %r" % call)
    expect(doc.SelectionManager.items[-1][1] == "EXTSKETCHSEGMENT", "草图段未进入选择集")

    # 3) 选择组：先选段，再 SELOBJGROUP 合并
    doc.SelectionManager.items = []
    info = ss.select(doc, {"kind": "sketch_group", "sketch": "草图1",
                           "segments": ["直线1", "圆弧1"], "name": "打开组<1>"}, mark=1)
    expect(info["via"] == "SELOBJGROUP" and info["segments"] == ["直线1", "圆弧1"], "选择组失败: %r" % info)
    expect(doc.SelectionManager.GetSelectedObjectCount2(-1) == 1, "选择组未合并成 1 个对象")
    group_call = doc.Extension.calls[-1]
    expect(group_call["name"] == "Unknown" and group_call["kind"] == "SELOBJGROUP", "选择组成组调用错误: %r" % group_call)
    expect(group_call["mark"] == 1, "选择组成组应固定用 mark=1: %r" % group_call)
    expect(doc.SelectionManager.items[-1][3] == 155 and doc.SelectionManager.items[-1][2] == 1,
           "选择组未生成 type=155/mark=1 对象: %r" % (doc.SelectionManager.items,))

    # 3b) 选择组改 mark=2（引导线场景）：段仍以 mark=1 成组，再 SetSelectedObjectMark 改 2
    doc.SelectionManager.items = []
    info = ss.select(doc, {"kind": "sketch_group", "sketch": "草图1",
                           "segments": ["直线1", "圆弧1"], "name": "引导组"}, mark=2)
    expect(info["via"] == "SELOBJGROUP" and info["mark"] == 2, "引导选择组 mark 失败: %r" % info)
    expect(seg_line.selected[-2] == (False, 1) and seg_arc.selected[-1] == (True, 1),
           "成组前草图段应按 mark=1 选中: line=%r arc=%r" % (seg_line.selected, seg_arc.selected))
    expect(doc.SelectionManager.items[-1][3] == 155 and doc.SelectionManager.items[-1][2] == 2,
           "选择组应改到 mark=2: %r" % (doc.SelectionManager.items,))

    # 4) 错误回包要列候选（草图片段名）
    doc.SelectionManager.items = []
    try:
        ss.select(doc, {"kind": "sketch_segment", "sketch": "草图1", "name": "不存在段"}, mark=1)
        raise AssertionError("应当失败")
    except sw_com.SwError as exc:
        msg = str(exc)
        expect("SELECT_FAILED" in msg and "直线1" in msg and "圆弧1" in msg, "错误缺候选段: %s" % msg)

    # 5) 整特征字符串仍走旧语义
    doc.SelectionManager.items = []
    info = ss.select(doc, "草图1", mark=1, default_kind="sketch")
    expect(info["kind"] == "sketch" and info["via"] == "FEATURE", "字符串旧语义回退失败: %r" % info)

    # 6) 面 / 曲面体 / 边：覆盖模板圆顶面、镜向对象、填充边界的统一选择器
    doc2 = FakeDoc(body_names=["曲面-放样2"], edge_points={(0.0, 0.0, 0.0)})
    info = ss.select(doc2, {"kind": "surface_body", "name": "曲面-放样2"}, mark=1)
    expect(info["kind"] == "surface_body" and info["via"] == "SURFACE_BODY", "曲面体选择失败: %r" % info)
    doc2.SelectionManager.items = []
    info = ss.select(doc2, {"kind": "face", "point": [0, 0, 0]}, mark=1)
    expect(info["kind"] == "face" and info["via"] == "FACE", "按点选面失败: %r" % info)
    doc2.SelectionManager.items = []
    info = ss.select(doc2, {"kind": "edge", "point": [0, 0, 0]}, mark=1)
    expect(info["kind"] == "edge" and info["via"] == "EDGE", "按点选边失败: %r" % info)
    try:
        ss.select(doc2, {"kind": "surface_body", "name": "不存在体"}, mark=1)
        raise AssertionError("不存在的曲面体应失败")
    except sw_com.SwError as exc:
        expect("SELECT_FAILED" in str(exc) and "曲面-放样2" in str(exc), "曲面体失败缺候选: %s" % exc)


def with_ops_fakes(doc, report_name="FakeFeature"):
    orig = (ops._sw, ops._target_doc, ops._report, ops._new_feature_or_fail)
    ops._sw = lambda args: object()
    ops._target_doc = lambda sw, args: doc
    ops._report = lambda doc, feat, note="": {
        "ok": True, "feature": getattr(feat, "Name", report_name), "note": note,
    }
    ops._new_feature_or_fail = lambda *a, **k: FakeFeature(report_name)
    return orig


def restore_ops(orig):
    ops._sw, ops._target_doc, ops._report, ops._new_feature_or_fail = orig


def test_fill():
    doc, _seg_line, _seg_arc = make_sketch_doc()
    doc.FeatureManager = FakeFillFM()
    orig = with_ops_fakes(doc, "曲面填充1")
    try:
        out = ops.surf_fill({
            "boundaries": [{"kind": "sketch_contour", "sketch": "草图1", "index": 1}],
            "resolution": 2,
            "options": 1,
        })
        expect(out["ok"], "fill 回包异常: %r" % out)
        fm = doc.FeatureManager
        expect(fm.calls == [("InsertFillSurface2", 2, 1)], "InsertFillSurface2 参数错误: %r" % fm.calls)
        contour_call = [c for c in doc.Extension.calls if c["kind"] == "SKETCHCONTOUR"][-1]
        expect(contour_call["mark"] == 1, "默认边界 mark 应为 1: %r" % contour_call)

        # 旧 resolution=32 兼容成 3；布尔开关合成 options；curvature=tangent → mark 513
        doc.FeatureManager = FakeFillFM()
        doc.SelectionManager.items = []
        out = ops.surf_fill({
            "boundaries": ["草图1"], "resolution": 32,
            "tryToFormSolid": True, "mergeResult": True, "curvature": "tangent",
        })
        expect(doc.FeatureManager.calls == [("InsertFillSurface2", 3, 6)],
               "旧参数/布尔开关合成错误: %r" % doc.FeatureManager.calls)
        feat = doc.FeatureByName("草图1")
        expect(feat._selected and feat._selected[-1][1] == 513, "tangent 边界 mark 应为 513: %r" % (feat._selected,))

        for bad in ({"resolution": 4}, {"options": -1}, {"curvature": "nope"}):
            try:
                ops.surf_fill(dict({"boundaries": ["草图1"]}, **bad))
                raise AssertionError("应当拒绝 bad args: %r" % bad)
            except sw_com.SwError as exc:
                expect("BAD_REQUEST" in str(exc), "拒绝原因错误: %s" % exc)
    finally:
        restore_ops(orig)


def test_net_blend():
    doc = FakeDoc(body_names=["曲面-基准面1", "曲面-基准面2"], edge_points={(0.0, 0.0, 0.05)})
    doc.FeatureManager = FakeNetBlendFM()
    orig = with_ops_fakes(doc, "边界-曲面1")
    try:
        out = ops.surf_net_blend({
            "direction1": [
                {"kind": "surface_body", "name": "曲面-基准面1", "point": [0, 0, 0]},
                {"kind": "surface_body", "name": "曲面-基准面2", "point": [0, 0, 50]},
            ],
            "direction2": [
                {"kind": "edge", "point": [0, 0, 50]},
            ],
            "createSolid": False,
        })
        expect(out["ok"], "net_blend 回包异常: %r" % out)
        fm = doc.FeatureManager
        curve_calls = [c for c in fm.calls if c[0] == "SetNetBlendCurveData"]
        expect(curve_calls == [
            ("SetNetBlendCurveData", 0, 0, 0, 0.0, 1.0, True),
            ("SetNetBlendCurveData", 0, 1, 0, 0.0, 1.0, True),
            ("SetNetBlendCurveData", 1, 0, 0, 0.0, 1.0, True),
        ], "曲线数据调用错误: %r" % curve_calls)
        dir_calls = [c for c in fm.calls if c[0] == "SetNetBlendDirectionData"]
        expect(dir_calls == [
            ("SetNetBlendDirectionData", 0, 32, 0, False, False),
            ("SetNetBlendDirectionData", 1, 32, 0, False, False),
        ], "方向数据调用错误: %r" % dir_calls)
        select_calls = [c for c in doc.Extension.calls if c["kind"] in ("SURFACEBODY", "EDGE")]
        expect([c["mark"] for c in select_calls] == [8193, 16385, 8194],
               "边界曲面 mark 序列错误: %r" % select_calls)
        blend_calls = [c for c in fm.calls if c[0] == "InsertNetBlend2"]
        expect(len(blend_calls) == 1 and len(blend_calls[0]) == 22, "InsertNetBlend2 参数个数错误: %r" % blend_calls)
        args = blend_calls[0][1:]
        expect(args[0] == 2 and args[1] == 2 and args[2] == 1, "Type/N1/N2 参数错误: %r" % (args,))
        expect(args[6] is False and args[7] is False and args[8] is True, "Merge/Scope/AutoSelect 默认错误: %r" % (args,))
        expect(args[19] is True and args[20] is False, "ForceNonRational/CreateSolid 默认错误: %r" % (args,))

        # 草图选择器必须在校验层就拒绝，不进入 InsertNetBlend2（防崩溃）
        doc.FeatureManager = FakeNetBlendFM()
        try:
            ops.surf_net_blend({"direction1": [{"kind": "sketch_segment", "sketch": "草图1", "name": "圆弧1"}]})
            raise AssertionError("sketch_segment 应被拒绝")
        except sw_com.SwError as exc:
            expect("BAD_REQUEST" in str(exc) and "只开放" in str(exc), "拒绝文案不对: %s" % exc)
        expect(doc.FeatureManager.calls == [], "拒绝前不应调用 SW API")

        # 方向超过 3 条也拒绝
        try:
            ops.surf_net_blend({"direction1": [
                {"kind": "surface_body", "name": "a"}, {"kind": "surface_body", "name": "b"},
                {"kind": "surface_body", "name": "c"}, {"kind": "surface_body", "name": "d"},
            ]})
            raise AssertionError("超过 3 条应被拒绝")
        except sw_com.SwError as exc:
            expect("BAD_REQUEST" in str(exc), "超限拒绝原因不对: %s" % exc)
    finally:
        restore_ops(orig)


def test_surf_loft_guides():
    line = FakeSegment("直线1", 0, (0.02, 0.0, 0.0), (0.04, 0.02, 0.0))
    arc = FakeSegment("圆弧1", 1, (0.0, 0.02, 0.0), (0.0, -0.02, 0.0), 0.04)
    sk1 = FakeSketch([line, arc], [FakeContour([arc], closed=True)])
    sk2 = FakeSketch([FakeSegment("圆弧2", 1, (0.0, 0.0, 0.02), (0.0, 0.0, -0.02), 0.02)])
    f1 = FakeFeature("草图1", "ProfileFeature", sketch=sk1)
    f2 = FakeFeature("草图2", "ProfileFeature", sketch=sk2)
    doc = FakeDoc(features=[f1, f2])
    f1._sm = doc.SelectionManager
    f2._sm = doc.SelectionManager
    line._sm = doc.SelectionManager
    arc._sm = doc.SelectionManager
    orig = with_ops_fakes(doc, "曲面-放样1")
    try:
        out = ops.surf_loft({
            "profiles": ["草图1", "草图2"],
            "guides": [{"kind": "sketch_group", "sketch": "草图1",
                        "segments": ["直线1", "圆弧1"], "name": "引导组"}],
        })
        expect(out["ok"], "surf_loft 回包异常: %r" % out)
        expect(getattr(doc, "loft_calls", []) == [(False, True, True, 1.0, 0, 0)],
               "InsertLoftRefSurface2 参数错误: %r" % getattr(doc, "loft_calls", None))
        items = doc.SelectionManager.items
        expect(len(items) == 3, "应保留 2 个轮廓 + 1 个引导选择组: %r" % (items,))
        expect([(it[1], it[2], it[3]) for it in items] ==
               [("FEATURE", 1, 22), ("FEATURE", 1, 22), ("SELOBJGROUP", 2, 155)],
               "轮廓 mark=1 + 引导选择组 mark=2 不对: %r" % (items,))
        group_calls = [c for c in doc.Extension.calls if c["kind"] == "SELOBJGROUP"]
        expect(group_calls and group_calls[-1]["mark"] == 1, "引导成组应先按 mark=1 成组: %r" % group_calls)
        expect(line.selected[-1] == (True, 1) and arc.selected[-1] == (True, 1),
               "引导段应追加选择且 mark=1: line=%r arc=%r" % (line.selected, arc.selected))

        # 引导线选不中必须抛 SELECT_FAILED 并列候选，不能静默退化成无引导
        before = len(getattr(doc, "loft_calls", []))
        try:
            ops.surf_loft({
                "profiles": ["草图1", "草图2"],
                "guides": [{"kind": "sketch_segment", "sketch": "草图1", "name": "不存在段"}],
            })
            raise AssertionError("错误引导线应失败")
        except sw_com.SwError as exc:
            expect("SELECT_FAILED" in str(exc) and "直线1" in str(exc), "引导线失败缺候选: %s" % exc)
        expect(len(getattr(doc, "loft_calls", [])) == before, "引导线失败后不应调用 InsertLoftRefSurface2")
    finally:
        restore_ops(orig)


def main():
    test_semantic_select()
    test_fill()
    test_net_blend()
    test_surf_loft_guides()
    print("PASS  regression_surface_t16_t18: T16 语义选择器 / surf_fill 参数 / surf_net_blend / surf_loft 引导线 mark=2")


if __name__ == "__main__":
    main()