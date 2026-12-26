# -*- coding: utf-8 -*-
"""P6 离线回归：inspect 异型孔巡检（孔型/规格/深度/螺纹/沉孔/孔位）+ 接线边界。

运行：
  python scripts/regression_inspect_holes_p6.py
"""

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import ops_document  # noqa: E402
import sw_com  # noqa: E402
import sw_read  # noqa: E402
import sw_sketch  # noqa: E402

PASS = 0


def ok(name):
    global PASS
    PASS += 1
    print("  PASS", name)


def approx(a, b, tol=1e-3):
    return abs(float(a) - float(b)) <= tol


class FakeMath:
    def __init__(self, mat):
        self.ArrayData = mat


class FakeSketch:
    def __init__(self, mat):
        self.ModelToSketchTransform = FakeMath(mat)


class FakePoint:
    def __init__(self, local_mm, sketch):
        self.X = local_mm[0] / 1000.0
        self.Y = local_mm[1] / 1000.0
        self.Z = local_mm[2] / 1000.0
        self._sketch = sketch

    def GetSketch(self):
        return self._sketch


class FakePointNoSketch:
    def __init__(self, local_mm):
        self.X = local_mm[0] / 1000.0
        self.Y = local_mm[1] / 1000.0
        self.Z = local_mm[2] / 1000.0


class FakeDef:
    def __init__(self, props=None, points=None):
        self.props = props or {}
        self.points = points or []

    def __getattr__(self, name):
        if name in self.props:
            return self.props[name]
        raise AttributeError(name)

    def GetSketchPoints(self):
        return tuple(self.points)


class FakeFeat:
    def __init__(self, name, type_name, next_feat=None, suppressed=False,
                 definition=None, definition_error=None):
        self.Name = name
        self._type = type_name
        self._next = next_feat
        self._suppressed = suppressed
        self._definition = definition
        self._definition_error = definition_error

    def GetTypeName2(self):
        return self._type

    def IsSuppressed(self):
        return self._suppressed

    def GetNextFeature(self):
        return self._next

    def GetDefinition(self):
        if self._definition_error:
            raise RuntimeError(self._definition_error)
        return self._definition


class FakeSketchFeat:
    def __init__(self, name, sketch, next_feat=None):
        self.Name = name
        self._sketch = sketch
        self._next = next_feat

    def GetTypeName2(self):
        return "ProfileFeature"

    def IsSuppressed(self):
        return False

    def GetNextFeature(self):
        return self._next

    def GetSpecificFeature2(self):
        return self._sketch


class FakeDoc:
    def __init__(self, first):
        self.FirstFeature = first


def chain(feats):
    for i in range(len(feats) - 1):
        feats[i]._next = feats[i + 1]
    return feats[0]


def def_props(**kw):
    base = {
        "Diameter": 0.0, "Depth": 0.0, "HoleDiameter": 0.0, "HoleDepth": 0.0,
        "ThruHoleDiameter": 0.0, "ThruHoleDepth": 0.0,
        "TapDrillDiameter": 0.0, "TapDrillDepth": 0.0,
        "ThruTapDrillDiameter": 0.0, "ThruTapDrillDepth": 0.0,
        "ThreadDepth": 0.0, "ThreadDiameter": 0.0,
        "CounterBoreDiameter": 0.0, "CounterBoreDepth": 0.0,
        "CounterSinkDiameter": 0.0, "CounterSinkAngle": 0.0,
        "Standard": "GB", "Standard2": 13, "FastenerType": "螺纹孔",
        "FastenerType2": 359, "Type": 46, "EndCondition": 0,
        "FastenerSize": "M6",
    }
    base.update(kw)
    return base


def test_transform():
    # 行向量约定 sketch = model*R + t；R 为绕 Z 旋转 90°，t 为米。
    mat = [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0,
           0.01, -0.02, 0.03, 1.0, 0.0, 0.0, 0.0]
    models = [[12.0, 34.0, 0.0], [-40.0, 5.0, 0.0]]
    locals_mm = sw_sketch._model_to_sketch_local(mat, models)
    back = sw_read._hole_sketch_to_model_mm(mat, locals_mm)
    for got, want in zip(back, models):
        for a, b in zip(got, want):
            if not approx(a, b):
                raise AssertionError("变换往返失败：%r -> %r" % (got, want))
    ok("孔位草图 ModelToSketchTransform 逆变换往返")


def test_hole_features():
    mat = [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0,
           0.01, -0.02, 0.03, 1.0, 0.0, 0.0, 0.0]
    sk1 = FakeSketch(mat)
    model_pts = [[12.0, 34.0, 0.0], [-40.0, 5.0, 0.0]]
    local_pts = sw_sketch._model_to_sketch_local(mat, model_pts)
    p1 = [FakePoint(p, sk1) for p in local_pts]

    tap_def = FakeDef(def_props(
        TapDrillDiameter=0.005, TapDrillDepth=0.015,
        ThreadDepth=0.012, ThreadDiameter=0.006,
        FastenerType="螺纹孔"), points=p1)
    tap = FakeFeat("异型孔1", "HoleWzd", definition=tap_def)

    cb_model = [70.0, 10.0, 20.0]
    cb_local = sw_sketch._model_to_sketch_local(mat, [cb_model])[0]
    cb_def = FakeDef(def_props(
        HoleDiameter=0.009, ThruHoleDiameter=0.009,
        CounterBoreDiameter=0.015, CounterBoreDepth=0.006,
        Type=0, EndCondition=1, FastenerSize="M8",
        FastenerType="柱形沉头孔"), points=[FakePointNoSketch(cb_local)])
    cb = FakeFeat("异型孔2", "HoleWzd", definition=cb_def)

    cs_model = [0.0, 25.0, 15.0]
    cs_local = sw_sketch._model_to_sketch_local(mat, [cs_model])[0]
    cs_def = FakeDef(def_props(
        HoleDiameter=0.006, HoleDepth=0.010,
        CounterSinkDiameter=0.012, CounterSinkAngle=math.radians(90.0),
        Type=1, EndCondition=0, FastenerSize="M6",
        FastenerType="锥形沉头孔"), points=[FakePoint(cs_local, sk1)])
    cs = FakeFeat("异型孔3", "HoleWzd", definition=cs_def)

    bad = FakeFeat("异型孔4", "HoleWzd", definition_error="定义读取失败")
    skip = FakeFeat("异型孔5", "HoleWzd", suppressed=True, definition_error="已压缩")

    feats = [
        FakeFeat("Origin", "OriginProfileFeature"),
        FakeSketchFeat("草图1", sk1),
        tap,
        FakeFeat("凸台-拉伸1", "Extrude"),
        FakeSketchFeat("草图2", sk1),
        cb,
        FakeSketchFeat("草图3", sk1),
        cs,
        FakeSketchFeat("草图4", sk1),
        bad,
        FakeSketchFeat("草图5", sk1),
        skip,
    ]
    doc = FakeDoc(chain(feats))
    rows = sw_read.hole_features(doc)
    if len(rows) != 5:
        raise AssertionError("孔特征数不对：%r" % len(rows))

    r0 = rows[0]
    expect_eq = [
        ("type", "tap"), ("size", "M6"), ("standard", "GB"),
        ("through", False), ("threaded", True), ("depthMm", 15.0),
        ("threadDepthMm", 12.0), ("threadDiameterMm", 6.0),
        ("counterbore", None), ("countersink", None),
        ("positionCount", 2), ("positionSpace", "model"), ("sketch", "草图1"),
        ("suppressed", False), ("endConditionName", "blind"),
    ]
    for key, want in expect_eq:
        if r0.get(key) != want:
            raise AssertionError("%s=%r，期望 %r" % (key, r0.get(key), want))
    if not approx(r0.get("diameterMm"), 5.0):
        raise AssertionError("tap 主孔直径不符：%r" % r0.get("diameterMm"))
    for got, want in zip(r0["positions"], model_pts):
        for a, b in zip(got, want):
            if not approx(a, b):
                raise AssertionError("tap 孔位模型坐标不符：%r vs %r" % (got, want))
    ok("盲孔/螺纹孔参数与两处孔位回读")

    r1 = rows[1]
    for key, want in (("type", "counterbore"), ("size", "M8"), ("through", True),
                      ("endConditionName", "through"), ("depthMm", None),
                      ("counterbore", {"diameterMm": 15.0, "depthMm": 6.0}),
                      ("countersink", None), ("positionCount", 1),
                      ("positionSpace", "model"), ("sketch", "草图2")):
        if r1.get(key) != want:
            raise AssertionError("counterbore %s=%r，期望 %r" % (key, r1.get(key), want))
    if not approx(r1.get("diameterMm"), 9.0):
        raise AssertionError("counterbore 主孔直径不符：%r" % r1.get("diameterMm"))
    for a, b in zip(r1["positions"][0], cb_model):
        if not approx(a, b):
            raise AssertionError("counterbore 孔位不符：%r vs %r" % (r1["positions"][0], cb_model))
    ok("通孔/柱形沉孔参数与孔位回读（点无 GetSketch 时用链接草图兜底）")

    r2 = rows[2]
    if r2.get("type") != "countersink" or r2.get("through") is not False:
        raise AssertionError("countersink 孔型/端条件不符：%r" % r2)
    if not approx(r2.get("depthMm"), 10.0):
        raise AssertionError("countersink 深度不符：%r" % r2.get("depthMm"))
    if r2.get("countersink") != {"diameterMm": 12.0, "angleDeg": 90.0}:
        raise AssertionError("countersink 参数不符：%r" % r2.get("countersink"))
    if not approx(r2["positions"][0][1], 25.0):
        raise AssertionError("countersink 孔位不符：%r" % r2["positions"])
    ok("盲孔/锥形沉孔参数与孔位回读")

    r3, r4 = rows[3], rows[4]
    if r3.get("type") != "unknown" or not r3.get("error") or r3.get("positions") != []:
        raise AssertionError("定义读取失败降级不符：%r" % r3)
    if r4.get("suppressed") is not True or r4.get("type") != "unknown":
        raise AssertionError("压缩孔读取降级不符：%r" % r4)
    ok("单个孔定义失败/压缩孔降级不拖垮整批")


def test_inspect_wiring():
    saved = {}
    names = [
        ("ops_document._sw", ops_document._sw),
        ("ops_document._target_doc", ops_document._target_doc),
        ("ops_document._solid_count", ops_document._solid_count),
        ("sw_com._doc_type", sw_com._doc_type),
        ("sw_com.doc_title", sw_com.doc_title),
        ("sw_com.doc_path", sw_com.doc_path),
        ("sw_com.active_doc_or_none", sw_com.active_doc_or_none),
        ("sw_com.doc_summary", sw_com.doc_summary),
        ("sw_com.geometry_snapshot", sw_com.geometry_snapshot),
        ("sw_com.list_features", sw_com.list_features),
        ("sw_com.hole_features", sw_com.hole_features),
    ]
    for name, val in names:
        saved[name] = val
    calls = {"holes": 0}

    def fake_holes(doc):
        calls["holes"] += 1
        return [{
            "name": "异型孔1", "type": "tap", "size": "M6", "diameterMm": 5.0,
            "depthMm": 15.0, "threadDepthMm": 12.0, "positions": [[0, 0, 0], [10, 0, 0]],
            "positionCount": 2, "positionSpace": "model",
        }]

    try:
        ops_document._sw = lambda args: object()
        ops_document._target_doc = lambda sw, args: object()
        ops_document._solid_count = lambda doc: 1
        sw_com._doc_type = lambda doc: sw_com.SW_DOC_PART
        sw_com.doc_title = lambda doc: "测试孔件"
        sw_com.doc_path = lambda doc: ""
        sw_com.active_doc_or_none = lambda sw: None
        sw_com.doc_summary = lambda doc: {}
        sw_com.geometry_snapshot = lambda doc, include_inertia=False: {"volume_mm3": 1000.0}
        sw_com.list_features = lambda doc: [{"name": "异型孔1", "type": "HoleWzd", "suppressed": False}]
        sw_com.hole_features = fake_holes

        r = ops_document.inspect({"features": True, "diag": "off"})
        if r.get("holeCount") != 1 or r.get("holePositionCount") != 2:
            raise AssertionError("inspect 孔计数不符：%r" % r)
        if not isinstance(r.get("holes"), list) or r["holes"][0].get("type") != "tap":
            raise AssertionError("inspect 未带孔清单：%r" % r)
        if "holesMs" not in (r.get("timing") or {}):
            raise AssertionError("inspect timing 缺 holesMs：%r" % r.get("timing"))
        ok("inspect 回包接入 holes/holeCount/holePositionCount/timing")

        before = calls["holes"]
        r2 = ops_document.inspect({"features": True, "diag": "off", "holes": False})
        if "holes" in r2 or "holeCount" in r2 or calls["holes"] != before:
            raise AssertionError("holes=false 仍读孔或回孔字段：%r" % r2)
        ok("holes=false 跳过孔巡检且不回 holes 字段")

        try:
            ops_document.inspect({"features": True, "diag": "off", "holes": "maybe"})
        except sw_com.SwError as exc:
            if not str(exc).startswith("BAD_REQUEST"):
                raise AssertionError("holes 非法值错误码不符：%s" % exc)
        else:
            raise AssertionError("holes=maybe 应报 BAD_REQUEST")
        ok("holes 非法布尔值拒绝")
    finally:
        for name, val in saved.items():
            parts = name.split(".", 1)
            mod = ops_document if parts[0] == "ops_document" else sw_com
            setattr(mod, parts[1], val)


def main():
    print("== P6 离线：inspect 异型孔巡检 ==")
    test_transform()
    test_hole_features()
    test_inspect_wiring()
    print("ALL PASS (%d)" % PASS)


if __name__ == "__main__":
    main()