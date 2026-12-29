# -*- coding: utf-8 -*-
"""T30 离线回归：空间位姿/方向内核 + sketch/plane/extrude/revolve 首批适配。

运行：
  python scripts/regression_spatial_t30.py

不连接 SolidWorks：
  - Frame 规范化、手性/正交校验、SW 变换矩阵转换
  - 方向描述解析、老 reverse/flip 语义折算、写后回读回执
  - 三点圆弧方向/扫角/优弧与退化拦截
  - 草图实体预检：闭合/断口/构造线忽略/坏圆弧报错
  - sw_com.sketch 写前坏圆弧阻断（不进入 COM）
  - sw_com.extrude / revolve 兜底换向显式回执（monkeypatch COM 层）
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import spatial  # noqa: E402
import sw_com  # noqa: E402


def _near(a, b, tol=1e-6):
    return abs(float(a) - float(b)) <= tol


def _vec_near(a, b, tol=1e-5):
    return len(a) == len(b) and all(_near(x, y, tol) for x, y in zip(a, b))


def test_frame_and_direction():
    f = spatial.make_frame([0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], source="unit")
    assert f["rightHanded"] is True and f["orthonormal"] is True
    assert _vec_near(f["n"], [0, 0, 1])

    # SW 上视草图实测矩阵：u=(1,0,0), v=(0,0,1), n=(0,-1,0), t=(0,25,0)mm
    mat = [1, 0, 0, 0, 0, 1, 0, -1, 0, 0, 0.025, 0, 1, 0, 0, 0]
    ff = spatial.frame_from_transform(mat)
    assert _vec_near(ff["u"], [1, 0, 0])
    assert _vec_near(ff["v"], [0, 0, 1])
    assert _vec_near(ff["n"], [0, -1, 0])
    assert _vec_near(ff["origin_mm"], [0, 25, 0])
    assert ff["rightHanded"] is True

    assert _vec_near(spatial.direction_vector("+n", f), [0, 0, 1])
    assert _vec_near(spatial.direction_vector("-n", f), [0, 0, -1])
    assert _vec_near(spatial.direction_vector("+u", f), [1, 0, 0])
    assert _vec_near(spatial.direction_vector("-v", f), [0, -1, 0])
    assert _vec_near(spatial.direction_vector("-y", f), [0, -1, 0])
    d = spatial.describe_direction({"vector": [3, 0, 4]})
    assert d["resolvedIn"] == "world" and _vec_near(d["vector"], [0.6, 0.0, 0.8])
    assert spatial.direction_vector(None, ff) == list(ff["n"])

    rep = spatial.compare_legacy_direction(False, True, None)
    assert rep["directionFlipped"] is True
    assert rep["direction"]["requested"]["resolvedIn"] == "sketch_normal"
    assert rep["direction"]["requested"]["vector"] is None
    assert rep["directionVerified"] is False

    rb = spatial.readback_direction(False, True, True, f)
    assert rb["directionFlipped"] is True and rb["directionVerified"] is True
    assert rb["readbackReverse"] is True and rb["readbackConsistent"] is True
    assert _vec_near(rb["direction"]["actual"]["vector"], [0, 0, -1])

    # 非法输入必须明确报错
    for fn in (
        lambda: spatial.make_frame([0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 0, 1]),
        lambda: spatial.make_frame([0, 0, 0], [0, 0, 0], [0, 1, 0]),
        lambda: spatial.direction_vector("+n", None),
        lambda: spatial.direction_vector("sideways", f),
        lambda: spatial.frame_from_transform([1, 2, 3]),
    ):
        try:
            fn()
        except spatial.SpatialError:
            pass
        else:
            raise AssertionError("expected SpatialError")


def test_arc_analysis():
    ccw = spatial.analyze_arc([1, 0], [0, 1], [-1, 0])
    assert ccw["direction"] == "ccw" and _near(ccw["sweepDeg"], 180)
    assert ccw["center_mm"] == [0.0, 0.0] and ccw["radius_mm"] == 1.0
    assert ccw["major"] is False

    cw = spatial.analyze_arc([1, 0], [0, -1], [-1, 0])
    assert cw["direction"] == "cw" and _near(cw["sweepDeg"], 180)

    small = spatial.analyze_arc([1, 0], [0.5, 0.8660254], [-0.5, 0.8660254])
    assert small["direction"] == "ccw" and _near(small["sweepDeg"], 120, 1e-3)

    major = spatial.analyze_arc([1, 0], [-0.5, -0.8660254], [0, -1])
    assert major["direction"] == "ccw" and _near(major["sweepDeg"], 270, 1e-3)
    assert major["major"] is True

    for pts in (([0, 0], [1, 0], [2, 0]), ([1, 1], [1, 1], [2, 2]), ([1, 0], [0, 1], [1, 0])):
        try:
            spatial.analyze_arc(*pts)
        except spatial.SpatialError as exc:
            assert exc.code == "ARC_DEGENERATE"
        else:
            raise AssertionError("expected ARC_DEGENERATE for %r" % (pts,))


def test_precheck_entities():
    rect = spatial.precheck_entities([{"type": "rectangle", "corner": [0, 0], "opposite": [10, 5]}])
    assert rect["ok"] is True and rect["contour"]["closed"] is True

    square = [
        {"type": "line", "from": [0, 0], "to": [10, 0]},
        {"type": "line", "from": [10, 0], "to": [10, 10]},
        {"type": "line", "from": [10, 10], "to": [0, 10]},
        {"type": "line", "from": [0, 10], "to": [0, 0]},
    ]
    ok = spatial.precheck_entities(square)
    assert ok["ok"] is True and ok["contour"]["closed"] is True
    assert ok["contour"]["openEndpointCount"] == 0

    open3 = square[:3]
    bad = spatial.precheck_entities(open3)
    assert bad["ok"] is True and bad["contour"]["closed"] is False
    assert bad["contour"]["openEndpointCount"] == 2
    assert bad["warnings"]

    arc_closed = spatial.precheck_entities([
        {"type": "line", "from": [1, 0], "to": [-1, 0]},
        {"type": "arc", "from": [-1, 0], "through": [0, 1], "to": [1, 0]},
        {"type": "centerline", "from": [0, -2], "to": [0, 2]},
    ])
    assert arc_closed["ok"] is True and arc_closed["arcCount"] == 1
    assert arc_closed["arcs"][0]["direction"] == "cw"
    assert arc_closed["contour"]["closed"] is True

    degenerate = spatial.precheck_entities([
        {"type": "arc", "from": [0, 0], "through": [1, 0], "to": [2, 0]},
    ])
    assert degenerate["ok"] is False
    assert "ARC_DEGENERATE" in degenerate["errors"][0] or "共线" in degenerate["errors"][0]


def test_sketch_precheck_blocks_before_com():
    old_require = sw_com._require_part
    try:
        sw_com._require_part = lambda doc, what: None
        try:
            sw_com.sketch(None, on="front", entities=[
                {"type": "arc", "from": [0, 0], "through": [1, 0], "to": [2, 0]},
            ])
        except sw_com.SwError as exc:
            assert str(exc).startswith("SPATIAL_PRECHECK_FAILED：")
        else:
            raise AssertionError("sketch 应在进入 COM 前拦截退化圆弧")
    finally:
        sw_com._require_part = old_require


class _Prop:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Def:
    def __init__(self, rev, flip_side=None):
        self.ReverseDir = rev
        if flip_side is not None:
            self.FlipSideToCut = flip_side


class _Feat:
    def __init__(self, name="拉伸1", type_name="Extrusion", reverse=True, def_ok=True,
                 flip_side=None):
        self.Name = name
        self._type = type_name
        self._reverse = reverse
        self._def_ok = def_ok
        self._flip_side = flip_side

    def GetTypeName2(self):
        return self._type

    def GetDefinition(self):
        if not self._def_ok:
            raise RuntimeError("no definition")
        return _Def(self._reverse, flip_side=self._flip_side)

    def GetSpecificFeature2(self):
        raise RuntimeError("no specific")


class _Extension:
    def __init__(self, feat):
        self._feat = feat

    def GetLastFeatureAdded(self):
        return self._feat


class _FM:
    def __init__(self, cut_impl=None, revolve_impl=None, extrude_impl=None):
        self._cut_impl = cut_impl
        self._revolve_impl = revolve_impl
        self._extrude_impl = extrude_impl
        self.calls = []

    def FeatureCut4(self, *args):
        self.calls.append(("cut", args))
        return self._cut_impl(*args) if self._cut_impl else None

    def FeatureExtrusion3(self, *args):
        self.calls.append(("extrude", args))
        return self._extrude_impl(*args) if self._extrude_impl else None

    def FeatureRevolve2(self, *args):
        self.calls.append(("revolve", args))
        return self._revolve_impl(*args) if self._revolve_impl else None


class _Doc:
    def __init__(self, fm, feat):
        self.FeatureManager = fm
        self.Extension = _Extension(feat)


def _with_fakes(doc, profile, fn):
    saved = {
        "_require_part": sw_com._require_part,
        "find_feature": sw_com.find_feature,
        "_select": sw_com._select,
        "_clear_selection": sw_com._clear_selection,
        "_pick_profile": sw_com._pick_profile,
        "_sketch_centerlines": sw_com._sketch_centerlines,
        "tree_items": sw_com.tree_items,
    }
    sw_com._require_part = lambda doc, what: None
    sw_com.find_feature = lambda d, name: profile
    sw_com._pick_profile = lambda d, name, what: profile
    sw_com._select = lambda *a, **k: True
    sw_com._clear_selection = lambda *a, **k: None
    sw_com._sketch_centerlines = lambda feat: []
    try:
        return fn()
    finally:
        for k, v in saved.items():
            setattr(sw_com, k, v)


def test_extrude_direction_receipt():
    # 切除：前几个配方落空，最后用了反向配方 -> 必须标记 directionFlipped
    feat = _Feat(name="切除1", type_name="Cut", reverse=True)
    calls = {"n": 0}

    def cut_impl(*args):
        # _cut_args 第 3 个元素是 Dir(reverse)；前两次返回 None，第三次(rev=true)成功
        calls["n"] += 1
        return feat if args[2] else None

    fm = _FM(cut_impl=cut_impl)
    doc = _Doc(fm, feat)
    profile = _Prop(Name="草图1")
    out = _with_fakes(doc, profile, lambda: sw_com.extrude(
        doc, sketch_name="草图1", depth_mm=5, end="through_all", cut=True, reverse=False, one_way=True))
    assert calls["n"] == 2
    assert out["reverse"] is False and out["actualReverse"] is True
    assert out["directionFlipped"] is True and out["directionVerified"] is True
    assert out["direction"]["requested"]["request"] == "+n"
    assert out["direction"]["actual"]["request"] == "-n"
    assert out["readbackConsistent"] is True
    assert "warning" in out

    # 普通拉伸：方向一致，不误报
    feat2 = _Feat(name="拉伸1", type_name="Extrusion", reverse=True)
    fm2 = _FM(extrude_impl=lambda *a: feat2)
    doc2 = _Doc(fm2, feat2)
    out2 = _with_fakes(doc2, profile, lambda: sw_com.extrude(
        doc2, sketch_name="草图1", depth_mm=10, end="blind", reverse=True))
    assert out2["directionFlipped"] is False and out2["directionVerified"] is True
    assert out2["direction"]["actual"]["request"] == "-n"

    # 回读不到定义时：不冒充已核验
    feat3 = _Feat(name="拉伸2", type_name="Extrusion", reverse=False, def_ok=False)
    fm3 = _FM(extrude_impl=lambda *a: feat3)
    doc3 = _Doc(fm3, feat3)
    out3 = _with_fakes(doc3, profile, lambda: sw_com.extrude(
        doc3, sketch_name="草图1", depth_mm=10, end="blind", reverse=False))
    assert out3["directionVerified"] is False and out3["readbackReverse"] is None


def test_cut_flip_side_receipt():
    profile = _Prop(Name="草图1")

    # flip_side=True 必须落到 FeatureCut4 第 2 个参数 Flip（args[1]），并回读 FlipSideToCut
    feat = _Feat(name="切除1", type_name="Cut", reverse=False, flip_side=True)
    fm = _FM(cut_impl=lambda *a: feat)
    doc = _Doc(fm, feat)
    out = _with_fakes(doc, profile, lambda: sw_com.extrude(
        doc, sketch_name="草图1", depth_mm=30, end="through_all_both",
        cut=True, flip_side=True))
    assert len(fm.calls) == 1 and fm.calls[0][0] == "cut"
    args = fm.calls[0][1]
    assert args[1] is True and args[2] is False  # Flip=True, Dir=False
    assert out["flipSide"] is True and out["requestedFlipSide"] is True
    assert out["actualFlipSide"] is True
    assert out["readbackFlipSide"] is True and out["flipSideVerified"] is True
    assert out["flipSideConsistent"] is True
    assert "warning" not in out
    assert "flip_side=True" in out["method"]

    # 默认 flip_side=False：Flip=False，回读 False 一致
    feat0 = _Feat(name="切除2", type_name="Cut", reverse=False, flip_side=False)
    fm0 = _FM(cut_impl=lambda *a: feat0)
    doc0 = _Doc(fm0, feat0)
    out0 = _with_fakes(doc0, profile, lambda: sw_com.extrude(
        doc0, sketch_name="草图1", depth_mm=10, end="blind", cut=True))
    assert fm0.calls[0][1][1] is False
    assert out0["actualFlipSide"] is False and out0["flipSideConsistent"] is True

    # 回读不一致：不静默，带 warning
    feat_bad = _Feat(name="切除3", type_name="Cut", reverse=False, flip_side=False)
    fm_bad = _FM(cut_impl=lambda *a: feat_bad)
    doc_bad = _Doc(fm_bad, feat_bad)
    out_bad = _with_fakes(doc_bad, profile, lambda: sw_com.extrude(
        doc_bad, sketch_name="草图1", depth_mm=10, end="blind", cut=True, flip_side=True))
    assert out_bad["readbackFlipSide"] is False
    assert out_bad["flipSideConsistent"] is False
    assert "反侧切除回读不一致" in out_bad.get("warning", "")

    # 定义读不到：不冒充已核验
    feat_none = _Feat(name="切除4", type_name="Cut", reverse=False, def_ok=False)
    fm_none = _FM(cut_impl=lambda *a: feat_none)
    doc_none = _Doc(fm_none, feat_none)
    out_none = _with_fakes(doc_none, profile, lambda: sw_com.extrude(
        doc_none, sketch_name="草图1", depth_mm=10, end="blind", cut=True, flip_side=True))
    assert out_none["readbackFlipSide"] is None and out_none["flipSideVerified"] is False
    assert out_none["flipSideConsistent"] is None
    assert "反侧切除回读不可用" in out_none.get("warning", "")

    # 非切除传 flip_side 必须写前拒绝，避免静默无效
    fm_rej = _FM(cut_impl=lambda *a: feat)
    doc_rej = _Doc(fm_rej, feat)
    try:
        _with_fakes(doc_rej, profile, lambda: sw_com.extrude(
            doc_rej, sketch_name="草图1", depth_mm=10, flip_side=True))
    except sw_com.SwError as exc:
        assert str(exc).startswith("BAD_REQUEST：flip_side 仅用于切除")
    else:
        raise AssertionError("非切除传 flip_side 应写前报错")
    assert len(fm_rej.calls) == 0


def test_revolve_direction_receipt():
    feat = _Feat(name="旋转1", type_name="Revolution", reverse=True)
    calls = {"n": 0}

    def revolve_impl(*args):
        # FeatureRevolve2 第 5 个参数是 ReverseDir
        calls["n"] += 1
        return feat if args[4] else None

    fm = _FM(revolve_impl=revolve_impl)
    doc = _Doc(fm, feat)
    profile = _Prop(Name="草图1")
    out = _with_fakes(doc, profile, lambda: sw_com.revolve(
        doc, sketch_name="草图1", angle_deg=90, flip=False))
    assert calls["n"] == 2
    assert out["flip"] is False and out["actualFlip"] is True
    assert out["directionFlipped"] is True and out["directionRelevant"] is True
    assert out["direction"]["requested"]["request"] == "+n"
    assert out["direction"]["actual"]["request"] == "-n"
    assert out["directionVerified"] is True


def test_model_to_sketch_and_assembly_pose():
    # 上视面偏移 25 mm 草图的 ModelToSketchTransform（列主序模型→草图）：
    # u=(1,0,0), v=(0,0,-1), n=(0,1,0), 原点 (0,0,25) mm
    mat = [1, 0, 0, 0, 0, 1, 0, -1, 0, 0, 0.025, 0, 1, 0, 0, 0]
    mf = spatial.frame_from_model_to_sketch(mat)
    assert _vec_near(mf["u"], [1, 0, 0])
    assert _vec_near(mf["v"], [0, 0, -1])
    assert _vec_near(mf["n"], [0, 1, 0])
    assert _vec_near(mf["origin_mm"], [0, 0, 25])
    assert mf["rightHanded"] is True

    # 装配 Transform2：行主序 world→local 旋转 + 平移米；组件实际旋转 +90°
    # 时 ArrayData 存其转置（行是局部轴在装配里的方向），局部 u 指向 +Y。
    pos = spatial.pose_from_transform2([
        0, 1, 0, -1, 0, 0, 0, 0, 1,
        0.01, 0.02, 0.03, 0, 0, 0, 1,
    ])
    assert _vec_near(pos["origin_mm"], [10, 20, 30])
    assert _vec_near(pos["u"], [0, 1, 0])
    assert _vec_near(pos["v"], [-1, 0, 0])
    assert _vec_near(pos["n"], [0, 0, 1])
    assert pos["rightHanded"] is True

    # 2026-12-30 实机探针：平板支架 v4 后支撑 12° 的原始 ArrayData
    support = spatial.pose_from_transform2([
        0.0, -0.9781476007338057, -0.20791169081775934,
        1.0, 0.0, 0.0,
        0.0, -0.20791169081775934, 0.9781476007338057,
        -0.0147, 0.2671566912640281, 0.03876090973550911,
        1.0, 0.0, 0.0, 0.0,
    ])
    assert _vec_near(support["origin_mm"], [-14.7, 267.1567, 38.7609], 1e-3)
    assert _vec_near(support["u"], [0.0, -0.978148, -0.207912], 1e-4)
    assert _vec_near(support["v"], [1.0, 0.0, 0.0], 1e-4)
    assert _vec_near(support["n"], [0.0, -0.207912, 0.978148], 1e-4)

    base = spatial.make_frame([0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1])
    delta = spatial.pose_delta(base, pos)
    assert _vec_near(delta["translationMm"], [10, 20, 30], 1e-4)
    assert _near(delta["rotationDeg"], 90.0, 1e-3)
    assert _vec_near(delta["rotationAxis"], [0, 0, 1], 1e-4)
    assert _vec_near(spatial.rotate_vector([1, 0, 0], [0, 0, 1], 90), [0, 1, 0], 1e-5)

    # Frame 的 u/v/n 输出只保留 6 位小数，120° 等非直角姿态截断后 self-delta
    # 曾因 trace 略小于 3 但旋转轴叉积为 0 而抛 ZERO_VECTOR；同姿态和纯平移都必须稳定。
    z120 = spatial.pose_from_transform2([
        -0.5, -0.866025, 0, 0.866025, -0.5, 0, 0, 0, 1,
        0.0, 0.0, 0.0, 0, 0, 0, 1,
    ])
    same = spatial.pose_delta(z120, z120)
    assert _near(same["rotationDeg"], 0.0)
    assert same["rotationAxis"] is None
    assert _near(same["translationDistanceMm"], 0.0)
    z120_shifted = spatial.pose_from_transform2([
        -0.5, -0.866025, 0, 0.866025, -0.5, 0, 0, 0, 1,
        0.01, 0.02, 0.03, 0, 0, 0, 1,
    ])
    shifted = spatial.pose_delta(z120, z120_shifted)
    assert _near(shifted["rotationDeg"], 0.0)
    assert shifted["rotationAxis"] is None
    assert _vec_near(shifted["translationMm"], [10, 20, 30], 1e-4)

    for raw in ([1, 2, 3], [1, 0, 0]):
        try:
            spatial.frame_from_model_to_sketch(raw)
        except spatial.SpatialError:
            pass
        else:
            raise AssertionError("expected SpatialError for bad ModelToSketchTransform")


def test_resolve_linear_direction():
    f = spatial.make_frame([0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1])
    rp = spatial.resolve_linear_direction("+n", f)
    assert rp["reverse"] is False and _near(rp["dot"], 1.0)
    rn = spatial.resolve_linear_direction("-n", f)
    assert rn["reverse"] is True and _near(rn["dot"], -1.0) and _vec_near(rn["vector"], [0, 0, -1])
    rw = spatial.resolve_linear_direction("-z", f)
    assert rw["reverse"] is True and rw["frameRelative"] is False
    rv = spatial.resolve_linear_direction([0, 0, -2], f)
    assert rv["reverse"] is True and _vec_near(rv["vector"], [0, 0, -1])

    for call, code in (
        (lambda: spatial.resolve_linear_direction("+u", f), "DIRECTION_IN_PLANE"),
        (lambda: spatial.resolve_linear_direction("+x", f), "DIRECTION_IN_PLANE"),
        (lambda: spatial.resolve_linear_direction("+n", None), "NO_FRAME"),
        (lambda: spatial.resolve_linear_direction("sideways", f), "BAD_DIRECTION"),
    ):
        try:
            call()
        except spatial.SpatialError as exc:
            assert exc.code == code, "got %s want %s" % (exc.code, code)
        else:
            raise AssertionError("expected %s" % code)

    rep = spatial.readback_direction(True, True, True, f)
    rep = spatial.apply_resolved_direction(rep, rn)
    assert rep["direction"]["requested"]["request"] == "-n"
    assert rep["direction"]["requested"]["resolvedReverse"] is True
    assert rep["direction"]["source"] == "canonical_direction"
    assert rep["directionFlipped"] is False


def test_extrude_blocks_open_contour_before_com():
    """T30：开放轮廓必须在调用 FeatureExtrusion3 前报 CONTOUR_NOT_CLOSED。"""
    mat = [1, 0, 0, 0, 0, 1, 0, -1, 0, 0, 0.025, 0, 1, 0, 0, 0]

    class _Seg:
        def __init__(self, a, b, construction=False):
            self._a = a
            self._b = b
            self.ConstructionGeometry = construction

        def GetStartPoint(self):
            return (self._a[0] / 1000.0, self._a[1] / 1000.0, 0.0)

        def GetEndPoint(self):
            return (self._b[0] / 1000.0, self._b[1] / 1000.0, 0.0)

    class _SpecificSketch:
        def __init__(self, m, segs):
            self.ModelToSketchTransform = _Prop(ArrayData=m)
            self._segs = segs

        def GetSketchSegments(self):
            return self._segs

    class _Profile(_SketchXform):
        def __init__(self, segs):
            super().__init__(mat)
            self._segs = segs

        def GetSpecificFeature2(self):
            return _SpecificSketch(self._mat, self._segs)

    open_profile = _Profile([
        _Seg((0, 0), (10, 0)),
        _Seg((10, 0), (10, 10)),
        _Seg((10, 10), (0, 10)),
    ])
    open_profile.Name = "草图1"
    feat = _Feat(name="拉伸1", type_name="Extrusion", reverse=True)
    fm = _FM(extrude_impl=lambda *a: feat)
    doc = _Doc(fm, feat)
    try:
        _with_fakes(doc, open_profile, lambda: sw_com.extrude(
            doc, sketch_name="草图1", depth_mm=10))
    except sw_com.SwError as exc:
        assert str(exc).startswith("CONTOUR_NOT_CLOSED："), str(exc)
        assert exc.data["contour"]["closed"] is False
        assert exc.data["contour"]["openEndpointCount"] == 2
        assert exc.data["precheck"] == "CONTOUR_NOT_CLOSED"
    else:
        raise AssertionError("开放轮廓应写前拦截")
    assert len(fm.calls) == 0

    # 闭合矩形 + 一条构造线（不参与轮廓）：放行，并回报 contourPrecheck
    closed_profile = _Profile([
        _Seg((0, 0), (10, 0)),
        _Seg((10, 0), (10, 10)),
        _Seg((10, 10), (0, 10)),
        _Seg((0, 10), (0, 0)),
        _Seg((0, 0), (5, 5), construction=True),
    ])
    closed_profile.Name = "草图2"
    fm2 = _FM(extrude_impl=lambda *a: feat)
    doc2 = _Doc(fm2, feat)
    out = _with_fakes(doc2, closed_profile, lambda: sw_com.extrude(
        doc2, sketch_name="草图2", depth_mm=10))
    assert len(fm2.calls) == 1
    assert out["contourPrecheck"]["closed"] is True
    assert out["contourPrecheck"]["constructionCount"] == 1


class _SketchXform:
    def __init__(self, mat):
        self._mat = mat

    def GetSpecificFeature2(self):
        return _Prop(ModelToSketchTransform=_Prop(ArrayData=self._mat))


def test_extrude_canonical_direction():
    mat = [1, 0, 0, 0, 0, 1, 0, -1, 0, 0, 0.025, 0, 1, 0, 0, 0]
    profile = _SketchXform(mat)
    profile.Name = "草图1"
    feat = _Feat(name="拉伸1", type_name="Extrusion", reverse=True)
    fm = _FM(extrude_impl=lambda *a: feat)
    doc = _Doc(fm, feat)
    # direction="-n" 相对草图法向 (0,1,0) → reverse=True，与写入一致
    out = _with_fakes(doc, profile, lambda: sw_com.extrude(
        doc, sketch_name="草图1", depth_mm=10, end="blind", direction="-n"))
    assert out["requestedReverse"] is True and out["actualReverse"] is True
    assert out["reverse"] is False  # 老字段保留输入值
    assert out["directionFlipped"] is False
    assert out["spatialFrame"]["n"] == [0.0, 1.0, 0.0]
    assert out["spatialFrame"]["origin_mm"] == [0.0, 0.0, 25.0]
    assert out["direction"]["requested"]["request"] == "-n"
    assert _vec_near(out["direction"]["requested"]["vector"], [0, -1, 0])
    assert _vec_near(out["direction"]["actual"]["vector"], [0, -1, 0])
    assert out["directionResolved"]["reverse"] is True

    # 世界轴方向：-y 等价 -n；+x 与法向垂直，必须在进 COM 前报错
    calls_before = len(fm.calls)
    try:
        _with_fakes(doc, profile, lambda: sw_com.extrude(
            doc, sketch_name="草图1", depth_mm=10, direction="+x"))
    except sw_com.SwError as exc:
        assert str(exc).startswith("DIRECTION_IN_PLANE：")
    else:
        raise AssertionError("垂直草图法向的方向应被写前拦截")
    assert len(fm.calls) == calls_before


def test_move_body_and_assembly_pose_adapters():
    feature_py = os.path.join(ROOT, "packages", "feature", "py")
    if feature_py not in sys.path:
        sys.path.append(feature_py)
    import forge_server  # noqa: F401  # 安装 sw_forge_runtime 别名
    import ops_assembly  # noqa: E402
    import ops_feature  # noqa: E402

    tr = ops_feature._move_body_pose_readback(
        {"center_mm": [0, 0, 0]}, {"center_mm": [10, 0, 0]},
        {"mode": "translate", "translate_mm": [10, 0, 0]}, False, 1, 1)
    assert tr["verified"] is True and _near(tr["readback"]["maxErrorMm"], 0.0)
    wrong = ops_feature._move_body_pose_readback(
        {"center_mm": [0, 0, 0]}, {"center_mm": [-10, 0, 0]},
        {"mode": "translate", "translate_mm": [10, 0, 0]}, False, 1, 1)
    assert wrong["verified"] is False and wrong["readback"]["maxErrorMm"] > 1

    rot = ops_feature._move_body_pose_readback(
        {"center_mm": [10, 0, 0]}, {"center_mm": [0, 10, 0]},
        {"mode": "rotate", "rotation": {"axis": [0, 0, 1], "angle_deg": 90, "pivot_mm": [0, 0, 0]}},
        False, 1, 1)
    assert rot["verified"] is True and _vec_near(rot["readback"]["expectedCenterDeltaMm"], [-10, 10, 0], 1e-3)
    # 非全选移动（多实体只动其中一个）无法用整件质心核对，应诚实返回 None
    assert ops_feature._move_body_pose_readback(
        {"center_mm": [0, 0, 0]}, {"center_mm": [5, 0, 0]},
        {"mode": "translate", "translate_mm": [10, 0, 0]}, False, 1, 2) is None

    p = ops_assembly._spatial_pose([1, 0, 0, 0, 1, 0, 0, 0, 1, 0.01, 0.02, 0.03, 0, 0, 0, 1])
    assert p and _vec_near(p["origin_mm"], [10, 20, 30])


def test_revolve_profile_precheck():
    axis = ([0, 0], [0, 10])
    # 单侧闭合轮廓贴着轴：允许
    touching = [
        {"from": [0, 0], "to": [0, 10]},       # 贴轴边
        {"from": [0, 10], "to": [5, 10]},
        {"from": [5, 10], "to": [5, 0]},
        {"from": [5, 0], "to": [0, 0]},
    ]
    rep = spatial.analyze_revolve_profile(touching, *axis)
    assert rep["ok"] is True and rep["available"] is True
    assert rep["profile"]["touchesAxis"] is True
    assert rep["profile"]["side"] == "negative"
    assert rep["profile"]["crossesAxis"] is False
    assert rep["profile"]["minDistanceToAxisMm"] == 0.0

    # 单段跨轴：必须报错
    cross = spatial.analyze_revolve_profile([
        {"from": [5, 5], "to": [-5, 5]},
    ], *axis)
    assert cross["ok"] is False and cross["profile"]["crossesAxis"] is True
    assert "跨过旋转轴" in cross["errors"][0]

    # 多段分别位于两侧（没有单段跨轴）也必须报错
    both = spatial.analyze_revolve_profile([
        {"from": [5, 0], "to": [5, 10]},
        {"from": [-5, 0], "to": [-5, 10]},
    ], *axis)
    assert both["ok"] is False and both["profile"]["side"] == "bothSides"
    assert any("两侧" in e for e in both["errors"])

    # 整圆跨轴 / 整圆单侧
    circle_cross = spatial.analyze_revolve_profile([
        {"center": [0, 5], "radius": 3},
    ], *axis)
    assert circle_cross["ok"] is False and circle_cross["profile"]["crossesAxis"] is True
    circle_ok = spatial.analyze_revolve_profile([
        {"center": [10, 5], "radius": 3},
    ], *axis)
    assert circle_ok["ok"] is True and circle_ok["profile"]["side"] == "negative"
    assert _near(circle_ok["profile"]["minDistanceToAxisMm"], 7.0)

    # 全部落在轴上：不能生成实体
    on_axis = spatial.analyze_revolve_profile([
        {"from": [0, 0], "to": [0, 10]},
    ], *axis)
    assert on_axis["ok"] is False and any("全部落在旋转轴上" in e for e in on_axis["errors"])

    # 多中心线：任意一条能通过就放行并标注 axisIndex
    multi = spatial.precheck_revolve(
        [{"center": [10, 5], "radius": 3}],
        [{"from": [0, 0], "to": [0, 10]}, {"from": [10, 0], "to": [10, 10]}],
    )
    assert multi["ok"] is True and multi["axisCount"] == 2 and multi["axisIndex"] == 0
    assert any("2 条中心线" in w for w in multi["warnings"])

    # 无中心线 / 退化轴：跳过预检，不冒充已检查
    none = spatial.precheck_revolve([{"from": [5, 0], "to": [5, 10]}], [])
    assert none["ok"] is True and none["available"] is False
    deg = spatial.precheck_revolve(
        [{"from": [5, 0], "to": [5, 10]}], [{"from": [0, 0], "to": [0, 0]}])
    assert deg["ok"] is True and deg["axisCount"] == 0
    try:
        spatial.analyze_revolve_profile([{"from": [5, 0], "to": [5, 10]}], [0, 0], [0, 0])
    except spatial.SpatialError as exc:
        assert exc.code == "REVOLVE_AXIS_DEGENERATE"
    else:
        raise AssertionError("expected REVOLVE_AXIS_DEGENERATE")


class _Seg:
    def __init__(self, start, end, construction=False, center=None):
        self._start = start
        self._end = end
        self.ConstructionGeometry = construction
        self._center = center

    def GetStartPoint2(self):
        return self._start

    def GetEndPoint2(self):
        return self._end

    def GetCenterPoint2(self):
        if self._center is None:
            raise RuntimeError("no center")
        return self._center

    def GetLength(self):
        raise RuntimeError("no length")


class _SegSketch:
    def __init__(self, segs):
        self._segs = segs

    def GetSketchSegments(self):
        return self._segs


class _SegProfile:
    Name = "旋转草图"

    def __init__(self, segs):
        self._sk = _SegSketch(segs)

    def GetSpecificFeature2(self):
        return self._sk


def test_revolve_precheck_blocks_before_com():
    crossing_profile = _SegProfile([
        _Seg((0, 0), (0, 0.01), construction=True),          # 中心线 y 轴
        _Seg((0.005, 0.005), (-0.005, 0.005)),               # 跨轴轮廓
    ])
    feat = _Feat(name="旋转1", type_name="Revolution", reverse=False)
    fm = _FM(revolve_impl=lambda *a: feat)
    doc = _Doc(fm, feat)
    try:
        _with_fakes(doc, crossing_profile, lambda: sw_com.revolve(doc, sketch_name="旋转草图", angle_deg=360))
    except sw_com.SwError as exc:
        assert str(exc).startswith("REVOLVE_PRECHECK_FAILED：")
        assert "跨过旋转轴" in str(exc)
    else:
        raise AssertionError("跨轴轮廓应在进入 SW 前被拦截")
    assert len(fm.calls) == 0

    # 合法单侧轮廓：通过预检并正常进入 FeatureRevolve2，回包带 revolvePrecheck
    valid_profile = _SegProfile([
        _Seg((0, 0), (0, 0.01), construction=True),
        _Seg((0, 0), (0.005, 0)),
        _Seg((0.005, 0), (0.005, 0.01)),
        _Seg((0.005, 0.01), (0, 0.01)),
    ])
    fm2 = _FM(revolve_impl=lambda *a: feat)
    doc2 = _Doc(fm2, feat)
    out = _with_fakes(doc2, valid_profile, lambda: sw_com.revolve(
        doc2, sketch_name="旋转草图", angle_deg=180))
    assert out["ok"] is True
    assert out["revolvePrecheck"]["ok"] is True
    assert out["revolvePrecheck"]["profile"]["side"] == "negative"
    assert out["revolvePrecheck"]["profile"]["touchesAxis"] is True
    assert len(fm2.calls) >= 1


def test_definition_reverse_uses_sw_property_name():
    # 2026-12-26 实机：SW 正式属性是 ReverseDirection；只写 ReverseDir 会静默读成 None。
    class _Def:
        ReverseDirection = True

    class _Feat:
        def GetDefinition(self):
            return _Def()

    assert sw_com._read_definition_reverse(_Feat()) is True


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_spatial_t30")