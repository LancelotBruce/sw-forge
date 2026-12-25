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
    def __init__(self, rev):
        self.ReverseDir = rev


class _Feat:
    def __init__(self, name="拉伸1", type_name="Extrusion", reverse=True, def_ok=True):
        self.Name = name
        self._type = type_name
        self._reverse = reverse
        self._def_ok = def_ok

    def GetTypeName2(self):
        return self._type

    def GetDefinition(self):
        if not self._def_ok:
            raise RuntimeError("no definition")
        return _Def(self._reverse)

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


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_spatial_t30")