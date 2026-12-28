# -*- coding: utf-8 -*-
"""P5 离线回归：惯性张量、测量两点距离/整体统计/genus/截面、全量边面枚举。

运行：
  python scripts/regression_measure_p5.py
"""

import math
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
FEATURE = os.path.join(ROOT, "packages", "feature", "py")
for path in (CORE, FEATURE):
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401
import mesh_geom as mg  # noqa: E402
import ops_measure  # noqa: E402
import ref_analysis as ra  # noqa: E402
import sw_com  # noqa: E402
import sw_read  # noqa: E402
import ops_feature  # noqa: E402


def write_binary_stl(path, tris):
    with open(path, "wb") as fh:
        fh.write(b"sw-forge-p5-test".ljust(80, b"\0"))
        fh.write(struct.pack("<I", len(tris)))
        for tri in tris:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for p in tri:
                fh.write(struct.pack("<3f", float(p[0]), float(p[1]), float(p[2])))
            fh.write(struct.pack("<H", 0))


def cube_tris(size=20.0, height=10.0):
    x = y = size
    z = height
    v = [
        (0, 0, 0), (x, 0, 0), (x, y, 0), (0, y, 0),
        (0, 0, z), (x, 0, z), (x, y, z), (0, y, z),
    ]
    # 每面从外侧看逆时针
    faces = [
        (0, 2, 1), (0, 3, 2),          # bottom -z
        (4, 5, 6), (4, 6, 7),          # top +z
        (0, 1, 5), (0, 5, 4),          # y=0 -y
        (2, 3, 7), (2, 7, 6),          # y=x? y=20 +y
        (1, 2, 6), (1, 6, 5),          # x=20 +x
        (3, 0, 4), (3, 4, 7),          # x=0 -x
    ]
    return [[v[i] for i in f] for f in faces]


def ring_tris(outer=20.0, inner=5.0, height=10.0):
    """方框带方孔（闭合流形），底面 z=0 顶面 z=height。"""
    o = [(0, 0), (outer, 0), (outer, outer), (0, outer)]
    i = [(inner, inner), (outer - inner, inner), (outer - inner, outer - inner), (inner, outer - inner)]
    ob = [(p[0], p[1], 0.0) for p in o]
    ot = [(p[0], p[1], height) for p in o]
    ib = [(p[0], p[1], 0.0) for p in i]
    it = [(p[0], p[1], height) for p in i]
    tris = []
    for k in range(4):
        n = (k + 1) % 4
        # bottom (normal -z)
        tris.append([ob[k], ib[k], ob[n]])
        tris.append([ob[n], ib[k], ib[n]])
        # top (normal +z)
        tris.append([ot[k], ot[n], it[k]])
        tris.append([ot[n], it[n], it[k]])
        # outer wall (normal outward)
        tris.append([ob[k], ob[n], ot[n]])
        tris.append([ob[k], ot[n], ot[k]])
        # inner wall (normal into hole)
        tris.append([ib[k], it[k], ib[n]])
        tris.append([ib[n], it[k], it[n]])
    return tris


def torus_tris(major=10.0, minor=3.0, nu=24, nv=12):
    verts = []
    for iu in range(nu):
        u = 2 * math.pi * iu / nu
        for iv in range(nv):
            v = 2 * math.pi * iv / nv
            r = major + minor * math.cos(v)
            verts.append((r * math.cos(u), r * math.sin(u), minor * math.sin(v)))
    def vid(iu, iv):
        return (iu % nu) * nv + (iv % nv)
    tris = []
    for iu in range(nu):
        for iv in range(nv):
            a, b = vid(iu, iv), vid(iu + 1, iv)
            c, d = vid(iu + 1, iv + 1), vid(iu, iv + 1)
            tris.append([verts[a], verts[b], verts[c]])
            tris.append([verts[a], verts[c], verts[d]])
    return tris


def approx(a, b, tol=1e-3):
    return abs(float(a) - float(b)) <= tol


def test_mesh(tmp):
    cube_path = os.path.join(tmp, "cube.stl")
    ring_path = os.path.join(tmp, "ring.stl")
    torus_path = os.path.join(tmp, "torus.stl")
    open_path = os.path.join(tmp, "open.stl")
    write_binary_stl(cube_path, cube_tris())
    write_binary_stl(ring_path, ring_tris())
    write_binary_stl(torus_path, torus_tris())
    write_binary_stl(open_path, [[(0, 0, 0), (10, 0, 0), (0, 10, 0)]])

    # 整体统计：立方体
    part = ops_measure.measure({"kind": "part", "mesh": cube_path})
    assert part["watertight"] is True, part
    assert part["genus"] == 0, part
    assert part["shellCount"] == 1, part
    assert part["eulerCharacteristic"] == 2, part
    assert approx(part["volumeMm3"], 4000.0, 1e-2), part
    assert approx(part["surfaceAreaMm2"], 1600.0, 1e-2), part
    for got, want in zip(part["centroidMm"], (10, 10, 5)):
        assert approx(got, want, 1e-3), part

    # 整体统计：圆环面 genus=1
    torus = ops_measure.measure({"kind": "part", "mesh": torus_path})
    assert torus["watertight"] is True, torus
    assert torus["genus"] == 1, torus
    assert torus["eulerCharacteristic"] == 0, torus
    assert approx(torus["volumeMm3"], 2 * math.pi ** 2 * 10 * 9, 2 * math.pi ** 2 * 10 * 9 * 0.08), torus

    # 开放网格：水密 False，genus None
    opened = ops_measure.measure({"kind": "part", "mesh": open_path})
    assert opened["watertight"] is False, opened
    assert opened["genus"] is None, opened
    assert opened["boundaryEdgeCount"] == 3, opened
    assert opened["warnings"], opened

    # 两点距离
    dist = ops_measure.measure({"kind": "distance", "pointA": [0, 0, 0], "pointB": [3, 4, 12]})
    assert approx(dist["distanceMm"], 13.0), dist
    assert approx(dist["absoluteDeltaMm"][2], 12.0), dist
    assert approx(dist["midpointMm"][2], 6.0), dist
    # points 两点的别名
    dist2 = ops_measure.measure({"kind": "distance", "points": [[0, 0, 0], [0, 1, 0]]})
    assert approx(dist2["distanceMm"], 1.0), dist2

    # 截面：立方体 z=5 -> 单个 20×20 外环
    sec = ops_measure.measure({
        "kind": "section", "mesh": cube_path,
        "planePoint": [0, 0, 5], "planeNormal": [0, 0, 1], "includeSvg": True,
    })
    assert sec["watertight"] is True, sec
    assert sec["closedLoopCount"] == 1, sec
    assert sec["outerCount"] == 1 and sec["holeCount"] == 0, sec
    assert approx(sec["netAreaMm2"], 400.0, 1e-2), sec
    assert approx(sec["totalPerimeterMm"], 80.0, 1e-2), sec
    assert isinstance(sec.get("svg"), str) and sec["svg"].startswith("<svg"), sec.get("svg")
    assert "path" in sec["svg"], sec["svg"][:120]

    # 截面：带方孔的方框 z=5 -> 外环 400、孔 100、净面积 300、孔心 (10,10)
    sec2 = ops_measure.measure({
        "kind": "section", "mesh": ring_path,
        "planePoint": [0, 0, 5], "planeNormal": [0, 0, 1],
    })
    assert sec2["watertight"] is True, sec2
    assert sec2["closedLoopCount"] == 2, sec2
    assert sec2["outerCount"] == 1 and sec2["holeCount"] == 1, sec2
    assert approx(sec2["outerAreaMm2"], 400.0, 1e-2), sec2
    assert approx(sec2["holeAreaMm2"], 100.0, 1e-2), sec2
    assert approx(sec2["netAreaMm2"], 300.0, 1e-2), sec2
    hole = sec2["holes"][0]
    assert approx(hole["centerMm"][0], 10.0, 1e-2), hole
    assert approx(hole["centerMm"][1], 10.0, 1e-2), hole
    assert approx(hole["equivalentDiameterMm"], 2 * math.sqrt(100 / math.pi), 1e-2), hole
    assert "svg" not in sec2, "未请求 SVG 不应返回 svg"

    # 截面：两个带孔方框并排 -> 2 外环 + 2 孔 + 孔心孔距 30 mm
    two_rings = ring_tris() + [[(p[0] + 30, p[1], p[2]) for p in tri] for tri in ring_tris()]
    two_path = os.path.join(tmp, "two.stl")
    write_binary_stl(two_path, two_rings)
    sec3 = ops_measure.measure({
        "kind": "section", "mesh": two_path,
        "planePoint": [0, 0, 5], "planeNormal": [0, 0, 1],
    })
    assert sec3["holeCount"] == 2 and sec3["outerCount"] == 2, sec3
    assert len(sec3["holeCentersMm"]) == 2, sec3
    assert len(sec3["holeDistancesMm"]) == 1, sec3
    assert approx(sec3["holeDistancesMm"][0]["distanceMm"], 30.0, 1e-2), sec3["holeDistancesMm"]

    # 单 STL 多连通壳：measure 按 component / componentB 选件（part/section/gap/thickness/closest）
    one_part = ops_measure.measure({"kind": "part", "mesh": two_path, "component": 1})
    assert one_part["shellCount"] == 1 and one_part["componentIndex"] == 1, one_part
    assert approx(one_part["volumeMm3"], 3000.0, 1e-2), one_part
    assert approx(one_part["centroidMm"][0], 40.0, 1e-2), one_part
    sec_one = ops_measure.measure({
        "kind": "section", "mesh": two_path, "component": "shell1",
        "planePoint": [0, 0, 5], "planeNormal": [0, 0, 1],
    })
    assert sec_one["outerCount"] == 1 and sec_one["holeCount"] == 1, sec_one
    assert approx(sec_one["netAreaMm2"], 300.0, 1e-2), sec_one
    assert approx(sec_one["holes"][0]["centerMm"][0], 40.0, 1e-2), sec_one["holes"]
    gap_two = ops_measure.measure({
        "kind": "gap", "meshA": two_path, "meshB": two_path,
        "componentA": 0, "componentB": 1,
    })
    assert approx(gap_two["distanceMm"], 10.0, 1e-2), gap_two
    thick_one = ops_measure.measure({
        "kind": "thickness", "meshA": two_path, "component": 1,
        "from": [25, 10, 5], "direction": "+x",
    })
    assert len(thick_one["spans"]) == 2 and all(approx(s["thicknessMm"], 5.0, 1e-2) for s in thick_one["spans"]), thick_one
    close_one = ops_measure.measure({
        "kind": "closest", "mesh": two_path, "component": 1, "points": [[27, 10, 5]],
    })
    assert approx(close_one["minDistanceMm"], 3.0, 1e-2), close_one

    # 独立内腔壳体：20³ 外壳（+8000）内放反向绕序 10³ 内腔壳（-1000），
    # 体积应为外壳减内腔 = 7000，质心按有向体积矩偏移到 74/7。
    inner = [
        [[p[0] + 1.0, p[1] + 1.0, p[2] + 1.0] for p in tri]
        for tri in cube_tris(10.0, 10.0)
    ]
    cavity = cube_tris(20.0, 20.0) + [[tri[0], tri[2], tri[1]] for tri in inner]
    cavity_path = os.path.join(tmp, "cavity.stl")
    write_binary_stl(cavity_path, cavity)
    cavity_part = ops_measure.measure({"kind": "part", "mesh": cavity_path})
    assert cavity_part["watertight"] is True and cavity_part["shellCount"] == 2, cavity_part
    assert cavity_part["genus"] == 0, cavity_part
    assert approx(cavity_part["volumeMm3"], 7000.0, 1e-2), cavity_part
    assert approx(cavity_part["surfaceAreaMm2"], 3000.0, 1e-2), cavity_part
    for got in cavity_part["centroidMm"]:
        assert approx(got, 74.0 / 7.0, 1e-3), cavity_part
    cavity_stats = ra.mesh_stats(cavity)
    assert approx(cavity_stats["volumeMm3"], 7000.0, 1e-2), cavity_stats
    assert approx(cavity_stats["signedVolumeMm3"], 7000.0, 1e-2), cavity_stats

    # 两个分离实体仍按同向有向体积合计
    two_solids = cube_tris(10.0, 10.0) + [
        [[p[0] + 20.0, p[1], p[2]] for p in tri] for tri in cube_tris(10.0, 10.0)
    ]
    two_path = os.path.join(tmp, "two_solids.stl")
    write_binary_stl(two_path, two_solids)
    two_part = ops_measure.measure({"kind": "part", "mesh": two_path})
    assert approx(two_part["volumeMm3"], 2000.0, 1e-2), two_part

    # 平面无交点：返回空环并告警
    sec_empty = ops_measure.measure({
        "kind": "section", "mesh": cube_path,
        "planePoint": [0, 0, 99], "planeNormal": [0, 0, 1],
    })
    assert sec_empty["loopCount"] == 0 and sec_empty["warnings"], sec_empty

    # 统一内核交叉校验：mesh_slice 后端 slice_triangles 与 measure section 同源
    sl = ra.slice_triangles(ring_tris(), "z", 5.0)
    assert approx(sl["areaMm2"], sec2["netAreaMm2"], 1e-2), (sl, sec2)
    assert sl["closedLoopCount"] == sec2["closedLoopCount"], (sl, sec2)
    assert approx(sl["perimeterMm"], sec2["totalPerimeterMm"], 1e-2), (sl, sec2)
    # mesh_components 后端 mesh_stats 与 measure part 共用 part_stats 统计内核
    st = ra.mesh_stats(cube_tris())
    assert approx(st["volumeMm3"], part["volumeMm3"], 1e-2), (st, part)
    assert approx(st["areaMm2"], part["surfaceAreaMm2"], 1e-2), (st, part)
    assert st["watertight"] is part["watertight"], (st, part)

    return cube_path, ring_path


def test_mass_inertia():
    class FakeExt:
        def CreateMassProperty(self):
            class MP:
                def GetMomentOfInertia(self, option):
                    assert option == 0
                    return [1.0, 0.0, 0.0, 0.0, 2.0, 0.0, 0.0, 0.0, 3.0]
            return MP()

    class FakeDoc:
        Extension = FakeExt()

        def GetMassProperties2(self, status=0):
            # center(m), area(m2), volume(m3)? 对齐现有 mass_properties 解析：vals[3]=体积, vals[4]=面积, vals[5]=质量
            return [0.01, 0.02, 0.03, 1e-5, 6e-3, 0.01]

    doc = FakeDoc()
    got = sw_read.mass_properties(doc, include_inertia=True)
    assert approx(got["volume_mm3"], 10000.0), got
    assert approx(got["mass_kg"], 0.01), got
    assert got["moment_of_inertia_kg_mm2"][0][0] == 1_000_000.0, got
    assert got["moment_of_inertia_kg_mm2"][1][1] == 2_000_000.0, got
    assert got["moment_of_inertia_kg_mm2"][2][2] == 3_000_000.0, got
    assert "inertia_warning" not in got, got

    # 默认不读惯性（旧调用字段不变）
    plain = sw_read.mass_properties(doc)
    assert "moment_of_inertia_kg_mm2" not in plain, plain

    # 失败路径：不抛，保留基础字段并给 warning
    class BrokenExt:
        def CreateMassProperty(self):
            raise RuntimeError("boom")

    class BrokenDoc(FakeDoc):
        Extension = BrokenExt()

    broken = sw_read.mass_properties(BrokenDoc(), include_inertia=True)
    assert broken["moment_of_inertia_kg_mm2"] is None, broken
    assert "boom" in broken["inertia_warning"], broken


def test_list_edges():
    class Vec:
        def __init__(self, vals):
            self.vals = vals

        def __iter__(self):
            return iter(self.vals)

    class FakeVertex:
        def __init__(self, p):
            self.p = p

        def GetPoint(self):
            return tuple(self.p)

    class FakeCurve:
        def IsLine(self):
            return True

        def IsCircle(self):
            return False

        def GetLength(self, lo, hi):
            return 0.02  # 20 mm in meters

    class FakeEdge:
        def __init__(self, a, b):
            self.a, self.b = a, b

        def GetStartVertex(self):
            return FakeVertex(self.a)

        def GetEndVertex(self):
            return FakeVertex(self.b)

        def GetCurveParams3(self):
            return None

        def GetCurve(self):
            return FakeCurve()

        def GetCoEdges(self):
            return []

    class FakeFace:
        def __init__(self, area, normal):
            self.area = area
            self.normal = normal

        def GetBox(self):
            return (-0.01, -0.01, -0.01, 0.01, 0.01, 0.01)

        def GetArea(self):
            return self.area

        def GetFeature(self):
            return None

        def Normal(self):
            return self.normal

        def GetSurface(self):
            normal = self.normal

            class Surf:
                Identity = 4001

                def IsPlane(self):
                    return True

                def IsCylinder(self):
                    return False

                def IsCone(self):
                    return False

                def IsSphere(self):
                    return False

                def IsTorus(self):
                    return False

                def PlaneParams(self):
                    return (0, 0, 0, normal[0], normal[1], normal[2])

            return Surf()

    class FakeBody:
        def __init__(self):
            self.edges = [FakeEdge((0, 0, 0), (0.02, 0, 0)), FakeEdge((0, 0, 0), (0, 0.01, 0))]
            self.faces = [FakeFace(0.04, (0, 0, 1))]

        def GetEdges(self):
            return self.edges

        def GetFaces(self):
            return self.faces

    class FakeDoc:
        def __init__(self):
            self.bodies = [FakeBody()]

        def GetBodies2(self, body_type, visible):
            return self.bodies

    orig_sw = ops_feature._sw
    orig_target = ops_feature._target_doc
    try:
        ops_feature._sw = lambda args: object()
        ops_feature._target_doc = lambda sw, args: FakeDoc()
        got = ops_feature.list_edges({"kind": "both"})
    finally:
        ops_feature._sw = orig_sw
        ops_feature._target_doc = orig_target
    assert got["edgeCount"] == 2, got
    assert got["faceCount"] == 1, got
    e0 = got["edges"][0]
    assert e0["kind"] == "edge" and e0["body_index"] == 0 and e0["edge_index"] == 0, e0
    assert e0["curve_type"] == "line", e0
    assert e0["start_mm"] == [0.0, 0.0, 0.0], e0
    assert e0["end_mm"] == [20.0, 0.0, 0.0], e0
    assert approx(e0["direction"][0], 1.0), e0
    f0 = got["faces"][0]
    assert f0["kind"] == "face" and f0["surface_type"] == "plane", f0
    assert approx(f0["area_mm2"], 40000.0, 1e-2), f0
    assert got["bodyCount"] == 1, got
    # limit / body_index / 非法 kind
    ops_feature._sw = lambda args: object()
    ops_feature._target_doc = lambda sw, args: FakeDoc()
    try:
        limited = ops_feature.list_edges({"kind": "both", "limit": 1})
        assert len(limited["edges"]) == 1 and len(limited["faces"]) == 1 and limited["truncated"] is True, limited
        only = ops_feature.list_edges({"kind": "faces"})
        assert only["edgeCount"] == 0 and only["faceCount"] == 1, only
        try:
            ops_feature.list_edges({"kind": "bad"})
            raise AssertionError("应拒绝非法 kind")
        except sw_com.SwError:
            pass
    finally:
        ops_feature._sw = orig_sw
        ops_feature._target_doc = orig_target


def main():
    with tempfile.TemporaryDirectory(prefix="sw-forge-p5-") as tmp:
        test_mesh(tmp)
    test_mass_inertia()
    test_list_edges()
    print("regression_measure_p5 PASS")


if __name__ == "__main__":
    main()