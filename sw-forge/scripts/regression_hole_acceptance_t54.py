# -*- coding: utf-8 -*-
"""T54 孔位/相贯验收离线回归（纯规则，不连 SolidWorks）。

覆盖：盲孔/通孔/相贯截断（中间弧、相邻面、相交圆柱、多面片无孔口弧）、
missing/partial/offset/半径偏差、期望清单多种写法与非法输入、汇总口径。
"""
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY_DIR = os.path.normpath(os.path.join(HERE, "..", "packages", "core", "py"))
if PY_DIR not in sys.path:
    sys.path.insert(0, PY_DIR)
import hole_acceptance as ha  # noqa: E402

TESTS = []


def test(name):
    def deco(fn):
        TESTS.append((name, fn))
        return fn
    return deco


def _edge(center, r, length, key=None, arc_start=None, arc_mid=None, arc_end=None, feature="孔1"):
    e = {
        "edgeKey": key or ("%s|%.3f|%.3f" % (tuple(round(v, 3) for v in center), r, length)),
        "curveType": "circle",
        "radiusMm": r,
        "centerMm": list(center),
        "lengthMm": length,
        "featureName": feature,
    }
    if arc_start:
        e["startMm"] = list(arc_start)
        e["midMm"] = list(arc_mid or arc_start)
        e["endMm"] = list(arc_end or arc_start)
    return e


def _cyl(x=0.0, y=0.0, z_top=10.0, axis=None, r=3.3, depth=6.0,
         coverage_deg=360.0, area=None, box=None, edges=None,
         faces=None, feature="孔1", axis_origin=None):
    cov_rad = math.radians(coverage_deg)
    if area is None:
        area = r * depth * cov_rad
    if box is None:
        box = [x - r, y - r, z_top - depth, x + r, y + r, z_top]
    return {
        "faceIndex": faces if faces is not None else 0,
        "featureName": feature,
        "axisOriginMm": axis_origin or [x, y, z_top],
        "axisDir": axis or [0, 0, -1],
        "radiusMm": r,
        "areaMm2": area,
        "boxMm": box,
        "edges": edges or [],
    }


def _obs(cyls):
    return {"ok": True, "bodyCount": 1, "faceCount": len(cyls) + 3,
            "cylinderFaceCount": len(cyls), "cylinders": cyls}


def _spec(**kw):
    base = {"name": "G", "axis": [0, 0, -1], "diameterMm": 6.6, "depthMm": 6.0,
            "positions": [[0, 0, 10]]}
    base.update(kw)
    return base


BASE_SPEC = _spec()


def _full_hole(x=0, y=0, z=10, depth=6, r=3.3, feature="孔1", fidx=0, skip_bottom=False):
    edges = [
        _edge([x, y, z], r, 2 * math.pi * r, key="top%d" % fidx, feature=feature),
    ]
    if not skip_bottom:
        edges.append(_edge([x, y, z - depth], r, 2 * math.pi * r, key="bot%d" % fidx, feature=feature))
    return _cyl(x=x, y=y, z_top=z, r=r, depth=depth, edges=edges, feature=feature, faces=fidx)


@test("01_blind_full_accepted")
def t01():
    res = ha.evaluate(BASE_SPEC, _obs([_full_hole()]))
    assert res["pass"] and res["accepted"] == 1, res
    h = res["holes"][0]
    assert h["status"] == "blind" and h["accepted"], h
    e = h["evidence"]
    assert e["observedDepthMm"] == 6.0 and e["angularCoverageDeg"] == 360.0
    assert e["topRimComplete"] and e["bottomRimComplete"]


@test("02_intersect_open_intermediate_arc")
def t02():
    # 半径3.3 深18 的孔：侧壁只有 200°，中间 z=160(距起点10) 有 180° 圆弧，无孔底
    depth = 18.0
    r = 3.3
    area = r * depth * math.radians(200.0)
    box = [-r, -r, 152, r, r, 170]
    edges = [
        _edge([0, 0, 170], r, math.pi * r, key="top180"),
        _edge([0, 0, 160], r, math.pi * r, key="mid180"),
    ]
    f1 = _cyl(z_top=170, depth=18, r=r, area=area / 2, box=box, edges=edges, feature="切除133", faces=10)
    f2 = dict(f1, faceIndex=11, featureName="切除99", edges=[])
    spec = _spec(depthMm=18.0, positions=[[0, 0, 170]])
    res = ha.evaluate(spec, _obs([f1, f2]))
    h = res["holes"][0]
    assert h["status"] == "intersect_open" and h["accepted"], h
    e = h["evidence"]
    assert e["intermediateArcPlanes"] and e["intermediateArcPlanes"][0]["axialMm"] == 10.0, e
    assert "切除133" in e["featureNames"]


@test("03_v4_like_fragmented_sidewall_is_intersect_not_missing")
def t03():
    # V4 类似：2 个面片，覆盖 311.9°，轴向只到 11.24mm，无任何孔口圆边（盒体范围给轴向）
    depth = 18.0
    r = 3.3
    area = r * depth * math.radians(311.9)
    box = [-r, -r, 158.758, r, r, 170]
    f1 = _cyl(z_top=170, depth=11.242, r=r, area=area / 2, box=box, edges=[], feature="切除133", faces=20)
    f2 = _cyl(z_top=170, depth=11.242, r=r, area=area / 2, box=box, edges=[], feature="切除91", faces=21)
    res = ha.evaluate(_spec(depthMm=18.0, positions=[[0, 0, 170]]), _obs([f1, f2]))
    h = res["holes"][0]
    assert h["status"] == "intersect_open" and h["accepted"], h
    e = h["evidence"]
    assert e["fragmentedSidewall"] is True and e["observedDepthMm"] == 11.242, e


@test("04_missing")
def t04():
    res = ha.evaluate(BASE_SPEC, _obs([]))
    h = res["holes"][0]
    assert h["status"] == "missing" and not h["accepted"] and not res["pass"], h


@test("05_partial_depth_insufficient_full_bottom")
def t05():
    # 完整圆柱但只钻了 4mm（底部有完整圆，在 t=4 而不是期望 6）
    f = _full_hole(depth=4.0)
    res = ha.evaluate(_spec(depthMm=6.0), _obs([f]))
    h = res["holes"][0]
    assert h["status"] == "partial" and h["reason"] == "depth_insufficient" and not h["accepted"], h
    assert not h["evidence"]["intermediateArcPlanes"], "完整圆底不应算相贯开口"


@test("06_partial_half_hole_not_intersect")
def t06():
    r, depth = 3.3, 6.0
    edges = [
        _edge([0, 0, 10], r, math.pi * r, key="top180"),
        _edge([0, 0, 4], r, math.pi * r, key="bot180"),
    ]
    f = _cyl(r=r, depth=depth, coverage_deg=180.0, edges=edges)
    res = ha.evaluate(BASE_SPEC, _obs([f]))
    h = res["holes"][0]
    assert h["status"] == "partial" and not h["accepted"], h
    assert h["reason"] in ("bottom_rim_incomplete", "sidewall_coverage_insufficient"), h["reason"]


@test("07_offset_axis")
def t07():
    f = _full_hole(x=1.5)
    res = ha.evaluate(BASE_SPEC, _obs([f]))
    h = res["holes"][0]
    assert h["status"] == "offset" and not h["accepted"], h
    assert abs(h["evidence"]["axisOffsetMm"] - 1.5) < 0.02, h["evidence"]["axisOffsetMm"]


@test("08_through")
def t08():
    f = _full_hole(depth=8.0)
    spec = _spec(depthMm=8.0, mode="through")
    res = ha.evaluate(spec, _obs([f]))
    h = res["holes"][0]
    assert h["status"] == "through" and h["accepted"], h
    assert h["expected"]["through"] is True


@test("09_radius_mismatch_partial")
def t09():
    f = _full_hole(r=3.1)
    res = ha.evaluate(BASE_SPEC, _obs([f]))
    h = res["holes"][0]
    assert h["status"] == "partial" and h["reason"] == "radius_mismatch" and not h["accepted"], h


@test("10_intersect_open_cross_cylinder_only")
def t10():
    # 侧壁满、孔底只读到 180° 弧，另有非平行圆柱与孔轴相交
    f = _full_hole(skip_bottom=True, fidx=1)
    f["edges"].append(_edge([0, 0, 4], 3.3, math.pi * 3.3, key="bot180"))
    cross = {
        "faceIndex": 2, "featureName": "相交腔体", "axisOriginMm": [0, 0, 4],
        "axisDir": [0, 1, 0], "radiusMm": 3.0, "areaMm2": 80.0,
        "boxMm": [-3, 0, 1, 3, 10, 7], "edges": [],
    }
    res = ha.evaluate(BASE_SPEC, _obs([f, cross]))
    h = res["holes"][0]
    assert h["status"] == "intersect_open" and h["accepted"], h
    assert h["evidence"]["intersectedBy"], h["evidence"]
    assert any(x["feature"] == "相交腔体" for x in h["evidence"]["intersectedBy"])


@test("11_group_positions_and_ids")
def t11():
    raw = {"name": "M8", "axis": [0, 0, -1], "diameterMm": 6.6, "depthMm": 6.0,
           "positions": [[0, 0, 10], [10, 0, 10], [20, 0, 10]]}
    specs = ha.normalize_specs(raw)
    assert [s["id"] for s in specs] == ["M8#1", "M8#2", "M8#3"], specs
    obs = _obs([_full_hole(x=0), _full_hole(x=10, fidx=2)])
    res = ha.evaluate(raw, obs)
    assert res["total"] == 3 and res["accepted"] == 2, res["counts"]
    assert res["counts"]["missing"] == 1 and res["holes"][2]["status"] == "missing"


@test("12_group_holes_common_and_aliases")
def t12():
    raw = {
        "name": "H组",
        "axis": [0, 0, -1],
        "diameter_mm": 6.6,
        "depth_mm": 6.0,
        "holes": [
            {"name": "通", "start_mm": [0, 0, 10], "mode": "through"},
            {"name": "盲", "start_mm": [10, 0, 10], "diameterMm": 6.6},
        ],
    }
    specs = ha.normalize_specs(raw)
    assert len(specs) == 2 and specs[0]["through"] is True and specs[1]["through"] is False, specs
    assert specs[0]["id"] == "通" and specs[1]["id"] == "盲", specs
    assert specs[0]["axis"] == [0.0, 0.0, -1.0]


@test("13_normalize_rejects_bad_inputs")
def t13():
    bad = [
        {"diameterMm": 6.6, "depthMm": 6, "positions": [[0, 0, 10]]},  # 缺 axis
        {"axis": [0, 0, -1], "depthMm": 6, "positions": [[0, 0, 10]]},  # 缺直径
        {"axis": [0, 0, -1], "diameterMm": 6.6, "positions": [[0, 0, 10]]},  # 缺深度
        {"axis": [0, 0, -1], "diameterMm": 6.6, "depthMm": 6, "positions": [[0, 0]]},  # 2D 点
        {"axis": [0, 0, 0], "diameterMm": 6.6, "depthMm": 6, "start_mm": [0, 0, 10]},  # 零轴
        {"axis": [0, 0, -1], "diameterMm": -1, "depthMm": 6, "start_mm": [0, 0, 10]},
        {"axis": [0, 0, -1], "diameterMm": 6.6, "depthMm": 0, "start_mm": [0, 0, 10]},
    ]
    for i, raw in enumerate(bad):
        try:
            ha.normalize_specs(raw)
        except ValueError:
            continue
        raise AssertionError("case %d 应抛 ValueError: %r" % (i, raw))
    for raw in ("abc", 123, False):
        try:
            ha.normalize_specs(raw)
        except ValueError:
            continue
        raise AssertionError("非对象输入应抛 ValueError: %r" % (raw,))


@test("14_empty_expectations_warn_no_pass_crash")
def t14():
    res = ha.evaluate([], _obs([]))
    assert res["ok"] and res["total"] == 0 and res["accepted"] == 0
    assert "empty_expectations" in res["warnings"]
    assert res["pass"] is True


@test("15_observations_failed_reports_not_pass")
def t15():
    res = ha.evaluate(BASE_SPEC, {"ok": False, "error": "COM boom"})
    assert res["ok"] is False and res["pass"] is False and res["holes"] == []
    assert any("hole_observations_failed" in w for w in res["warnings"])


@test("16_opposite_semicircle_arcs_not_collapsed")
def t16():
    # 两段 180° 半圆（同端点、不同中点）应合计 360°，不能被去重压成 180°
    r, depth = 3.3, 6.0
    e1 = _edge([0, 0, 10], r, math.pi * r, key="a",
               arc_start=[r, 0, 10], arc_mid=[0, r, 10], arc_end=[-r, 0, 10])
    e2 = _edge([0, 0, 10], r, math.pi * r, key="b",
               arc_start=[r, 0, 10], arc_mid=[0, -r, 10], arc_end=[-r, 0, 10])
    b1 = _edge([0, 0, 4], r, 2 * math.pi * r, key="c")
    f = _cyl(r=r, depth=depth, edges=[e1, e2, b1])
    res = ha.evaluate(BASE_SPEC, _obs([f]))
    h = res["holes"][0]
    assert h["status"] == "blind" and h["accepted"], h
    assert h["evidence"]["topRimCoverageDeg"] >= 359.0, h["evidence"]


@test("17_v4_expected_10_summary_mixed")
def t17():
    # 纯汇总口径：10 个期望孔，9 个存在（6 相贯 + 3 盲），1 个真实 missing
    specs = _spec(positions=[[float(i * 10), 0, 10] for i in range(10)], depthMm=6.0)
    cyls = []
    for i in range(9):
        if i < 3:
            cyls.append(_full_hole(x=i * 10, z=10, depth=6, fidx=i))
        else:
            box = [i * 10 - 3.3, -3.3, 4, i * 10 + 3.3, 3.3, 10]
            for k in range(2):
                cyls.append(_cyl(
                    x=i * 10, z_top=10, depth=6,
                    area=3.3 * 6 * math.radians(220.0) / 2.0,
                    box=box, edges=[], feature="截断%d_%d" % (i, k), faces=10 + i * 2 + k))
    res = ha.evaluate(specs, _obs(cyls))
    assert res["total"] == 10 and res["accepted"] == 9 and res["notAccepted"] == 1, res["counts"]
    assert res["counts"]["blind"] == 3 and res["counts"]["intersect_open"] == 6, res["counts"]
    assert res["counts"]["missing"] == 1, res["counts"]


@test("18_depth_excess_is_partial")
def t18():
    f = _full_hole(depth=8.0)
    res = ha.evaluate(_spec(depthMm=6.0), _obs([f]))
    h = res["holes"][0]
    assert h["status"] == "partial" and h["reason"] == "depth_excess" and not h["accepted"], h


@test("19_partial_depth_short_ignores_cross_beyond_observed")
def t19():
    f = _full_hole(depth=4.0)
    cross = {
        "faceIndex": 2, "featureName": "远处相交体", "axisOriginMm": [0, 0, 5.0],
        "axisDir": [0, 1, 0], "radiusMm": 3.0, "areaMm2": 50.0,
        "boxMm": [-3, 0, 2, 3, 10, 8], "edges": [],
    }
    res = ha.evaluate(_spec(depthMm=6.0), _obs([f, cross]))
    h = res["holes"][0]
    assert h["status"] == "partial" and h["reason"] == "depth_insufficient", h
    assert not h["evidence"]["intersectedBy"], h["evidence"]["intersectedBy"]


@test("20_verify_delivery_hole_check_pass_fail_warn")
def t20():
    import types
    if "sw_forge_runtime" not in sys.modules:
        stub = types.ModuleType("sw_forge_runtime")
        stub._sw = lambda args: None  # 离线导入 ops_delivery 的占位，不调用 COM
        sys.modules["sw_forge_runtime"] = stub
    import ops_delivery as od
    orig_obs = od.sw_com.hole_observations
    orig_raise = od._raise_verify
    try:
        od.sw_com.hole_observations = lambda doc: _obs([_full_hole()])
        checks, receipt = [], {}
        od._check_hole_acceptance(object(), {"holeExpectations": BASE_SPEC}, receipt, checks)
        assert receipt["holeAcceptance"]["pass"] is True, receipt
        assert checks and checks[-1]["id"] == "hole_acceptance" and checks[-1]["status"] == "pass", checks

        od.sw_com.hole_observations = lambda doc: _obs([])

        def fake_raise(rec, code, msg):
            rec["checks"] = rec.get("checks")
            raise RuntimeError("%s:%s" % (code, msg))
        od._raise_verify = fake_raise
        checks, receipt = [], {}
        try:
            od._check_hole_acceptance(object(), {"holeExpectations": BASE_SPEC}, receipt, checks)
            raise AssertionError("fail mode 应抛 HOLE_ACCEPTANCE_FAILED")
        except RuntimeError as exc:
            assert "HOLE_ACCEPTANCE_FAILED" in str(exc), str(exc)
        assert checks and checks[-1]["ok"] is False and checks[-1]["status"] == "fail", checks
        assert receipt["holeAcceptance"]["pass"] is False

        checks, receipt = [], {}
        od._check_hole_acceptance(object(), {"holeExpectations": BASE_SPEC,
                                             "holeAcceptanceMode": "warn"}, receipt, checks)
        assert checks and checks[-1]["ok"] is True and checks[-1]["status"] == "warn", checks

        checks, receipt = [], {}
        od._check_hole_acceptance(object(), {}, receipt, checks)
        assert checks == [] and "holeAcceptance" not in receipt
    finally:
        od.sw_com.hole_observations = orig_obs
        od._raise_verify = orig_raise


@test("21_verify_delivery_bad_expectations_is_bad_request")
def t21():
    import types
    if "sw_forge_runtime" not in sys.modules:
        stub = types.ModuleType("sw_forge_runtime")
        stub._sw = lambda args: None
        sys.modules["sw_forge_runtime"] = stub
    import ops_delivery as od
    try:
        od._check_hole_acceptance(object(), {"holeExpectations": {"diameterMm": 6.6, "depthMm": 6,
                                                                  "positions": [[0, 0, 10]]}}, {}, [])
        raise AssertionError("非法 holeExpectations 应抛 SwError")
    except Exception as exc:  # noqa: BLE001
        assert "BAD_REQUEST" in str(exc), str(exc)


# ---- 采集路径等价（mock COM）：按需采集只许少调 COM，不许改验收结论 --------------------------
# hole_observations(specs=...) 先按轴线/直径/box 粗筛圆柱面，再只对候选面采 edges/area。
# 下面用假 COM 对象（不连 SolidWorks，只实现实际会碰的方法）验证：结构、候选面细节、
# evaluate 结果与全量采集一致；非候选面不采 edges/area；关键 COM 调用次数下降。

MM = 0.001
_CALLS = {}


def _bump(name):
    _CALLS[name] = _CALLS.get(name, 0) + 1


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Surf:
    def __init__(self, kind, params=()):
        self.IsPlane = kind == "plane"
        self.IsCylinder = kind == "cylinder"
        self.IsCone = kind == "cone"
        self.IsSphere = kind == "sphere"
        self.IsTorus = kind == "torus"
        self.CylinderParams = params


class _Curve:
    def __init__(self, circle, center_mm, radius_mm):
        self.IsCircle = circle
        self.IsLine = not circle
        self.CircleParams = ((center_mm[0] * MM, center_mm[1] * MM, center_mm[2] * MM,
                              0.0, 0.0, 1.0, radius_mm * MM) if circle else ())

    def GetLength(self, lo, hi):
        _bump("Curve.GetLength")
        return 2 * math.pi * self.CircleParams[6] if self.IsCircle else 0.02

    def Evaluate2(self, u, v):
        _bump("Curve.Evaluate2")
        c = self.CircleParams
        return (c[0], c[1], c[2])


class _Vertex:
    def __init__(self, p_mm):
        self._p = p_mm

    def GetPoint(self):
        _bump("Vertex.GetPoint")
        return (self._p[0] * MM, self._p[1] * MM, self._p[2] * MM)


class _Loop:
    def __init__(self, face):
        self._face = face

    def GetFace(self):
        return self._face


class _CoEdge:
    def __init__(self, face):
        self._face = face

    def GetLoop(self):
        _bump("CoEdge.GetLoop")
        return _Loop(self._face)


class _Edge:
    def __init__(self, circle, z_mm, center_mm, r_mm, adj=None):
        self._circle = circle
        self._center = (center_mm[0], center_mm[1], z_mm)
        self._r = r_mm
        self._adj = adj or []

    def GetCurveParams3(self):
        _bump("Edge.GetCurveParams3")
        return _Obj(UMinValue=0.0, UMaxValue=6.283 if self._circle else 1.0)

    def GetCurve(self):
        _bump("Edge.GetCurve")
        return _Curve(self._circle, self._center, self._r)

    def GetStartVertex(self):
        _bump("Edge.GetStartVertex")
        p = self._center
        return _Vertex((p[0] + self._r, p[1], p[2]) if self._circle else p)

    def GetEndVertex(self):
        _bump("Edge.GetEndVertex")
        p = self._center
        return _Vertex((p[0] - self._r, p[1], p[2]) if self._circle else p)

    def GetCoEdges(self):
        _bump("Edge.GetCoEdges")
        return [_CoEdge(f) for f in self._adj]


class _Face:
    def __init__(self, kind, params=None, feature="F", box_m=None, area_m2=None, edges=None):
        self._surf = _Surf(kind, params)
        self._feat = _Obj(Name=feature)
        self._box_m = box_m or [0.0] * 6
        self._area_m2 = 0.01 if area_m2 is None else area_m2
        self._edges = edges or []

    def GetSurface(self):
        _bump("Face.GetSurface")
        return self._surf

    def GetFeature(self):
        _bump("Face.GetFeature")
        return self._feat

    def GetBox(self):
        _bump("Face.GetBox")
        return self._box_m

    def GetArea(self):
        _bump("Face.GetArea")
        return self._area_m2

    def GetEdges(self):
        _bump("Face.GetEdges")
        return self._edges


class _Body:
    def __init__(self, faces):
        self._faces = faces

    def GetFaces(self):
        return self._faces


class _Doc:
    def __init__(self, bodies):
        self._bodies = bodies

    def GetBodies2(self, *args):
        return self._bodies


def _mock_cyl_face(x_mm, y_mm, r_mm, ztop_mm, depth_mm, feature="孔1"):
    """轴沿 -Z、中心 (x,y)、顶面 z=ztop 的圆柱孔面；带上下圆边 + 一条接缝直边。"""
    adj = [_Face("plane", box_m=[0, 0, 0, 0.01, 0.01, 0.001], feature="端面")]
    edges = [
        _Edge(True, ztop_mm, (x_mm, y_mm), r_mm, adj),
        _Edge(True, ztop_mm - depth_mm, (x_mm, y_mm), r_mm, adj),
        _Edge(False, ztop_mm, (x_mm, y_mm), r_mm, []),
    ]
    params = (x_mm * MM, y_mm * MM, ztop_mm * MM, 0.0, 0.0, -1.0, r_mm * MM)
    box_m = [(x_mm - r_mm) * MM, (y_mm - r_mm) * MM, (ztop_mm - depth_mm) * MM,
             (x_mm + r_mm) * MM, (y_mm + r_mm) * MM, ztop_mm * MM]
    return _Face("cylinder", params=params, feature=feature, box_m=box_m,
                 area_m2=(2 * math.pi * r_mm * depth_mm) * 1e-6, edges=edges)


def _mock_scene():
    """1 个目标孔（z=170 深 18）+ 1 个同轴远孔（z=20，应被粗筛排除）+ 40 个无关孔 + 30 个平面。"""
    faces = [_mock_cyl_face(0, 0, 3.3, 170, 18, "切除133"),
             _mock_cyl_face(0, 0, 3.3, 20, 18, "远处孔")]
    faces += [_mock_cyl_face(100 + i * 10, 50, 3.3, 20, 18, "无关孔%d" % i) for i in range(40)]
    faces += [_Face("plane", feature="平面%d" % i) for i in range(30)]
    return _Doc([_Body(faces)])


_MOCK_SPEC = {"name": "V4-10xM8", "axis": [0, 0, -1], "diameterMm": 6.6,
              "depthMm": 18, "positions": [[0, 0, 170]]}


def _collect_pair():
    import sw_read
    specs = ha.normalize_specs(_MOCK_SPEC)
    doc = _mock_scene()
    _CALLS.clear()
    full = sw_read.hole_observations(doc)
    full_calls = dict(_CALLS)
    _CALLS.clear()
    focused = sw_read.hole_observations(doc, specs=specs)
    focus_calls = dict(_CALLS)
    return specs, full, focused, full_calls, focus_calls


@test("22_lazy_collection_matches_full_structure_and_evaluate")
def t22():
    specs, full, focused, _fc, _gc = _collect_pair()
    assert full["faceCount"] == focused["faceCount"], (full["faceCount"], focused["faceCount"])
    assert full["cylinderFaceCount"] == focused["cylinderFaceCount"] == 42, (
        full["cylinderFaceCount"], focused["cylinderFaceCount"])
    assert len(full["cylinders"]) == len(focused["cylinders"])
    target_full = [c for c in full["cylinders"] if c["featureName"] == "切除133"][0]
    target_focus = [c for c in focused["cylinders"] if c["featureName"] == "切除133"][0]
    assert target_full == target_focus, (target_full, target_focus)
    assert len(target_focus["edges"]) == 3 and target_focus["areaMm2"] is not None, target_focus
    res_full = ha.evaluate(specs, full)
    res_focus = ha.evaluate(specs, focused)
    assert res_full == res_focus, (res_full, res_focus)
    assert res_full["pass"] is True and res_full["accepted"] == 1, res_full


@test("23_lazy_collection_prunes_non_candidates_and_cuts_com_calls")
def t23():
    _specs, _full, focused, full_calls, focus_calls = _collect_pair()
    far = [c for c in focused["cylinders"] if c["featureName"] == "无关孔0"][0]
    assert far["edges"] == [] and far["areaMm2"] is None, far
    assert far["axisOriginMm"] and far["radiusMm"] == 3.3 and far["boxMm"], far
    for key in ("Edge.GetCurve", "Edge.GetCurveParams3", "Face.GetEdges", "Face.GetArea",
                "Face.GetFeature", "Edge.GetCoEdges", "CoEdge.GetLoop"):
        assert focus_calls.get(key, 0) < full_calls.get(key, 0), (key, full_calls, focus_calls)


def main():
    ok = bad = 0
    for name, fn in TESTS:
        try:
            fn()
            print("PASS", name)
            ok += 1
        except Exception as exc:  # noqa: BLE001
            print("FAIL", name, ":", type(exc).__name__, exc)
            bad += 1
    print("TOTAL", ok + bad, "PASS", ok, "FAIL", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())