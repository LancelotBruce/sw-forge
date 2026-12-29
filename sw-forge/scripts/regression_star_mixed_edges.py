# -*- coding: utf-8 -*-
"""五角星框_v2 直线边 + 圆弧边混合多边圆角/倒角固定回归样本（离线，不连 SW）。

样本：正五角星框 10×10mm 拉伸 2mm、向内等距 2mm 切除；
  - 顶面周边 40 条混合边（30 直线 + 10 圆弧）圆角 R0.2 → 圆角3；
  - 底面周边 40 条混合边（30 直线 + 10 圆弧）倒角 0.2×45° → 倒角2。
回归断言：STL 三角面数、水密性、欧拉/环柄数（星形框单孔 genus=1）、
网格体积与包围盒、相对 v1 的体积变化、底面倒角带法向（nz≈-0.707）与面积、
顶面圆角带法向分布范围。

运行：
  python scripts\\regression_star_mixed_edges.py
"""
from __future__ import annotations

import collections
import json
import math
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "scripts" / "replay_fixtures" / "star_v2"


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def close(a, b, tol):
    return abs(a - b) <= tol


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def load_stl(path):
    data = path.read_bytes()
    expect(len(data) >= 84, "STL 文件过短")
    n = struct.unpack_from("<I", data, 80)[0]
    expect(len(data) == 84 + n * 50, "STL 不是标准二进制 STL 或长度不符")
    tris = []
    off = 84
    for _ in range(n):
        vals = struct.unpack_from("<12fH", data, off)
        off += 50
        pts = [(vals[3], vals[4], vals[5]),
               (vals[6], vals[7], vals[8]),
               (vals[9], vals[10], vals[11])]
        tris.append((pts, (vals[0], vals[1], vals[2])))
    return data, tris


def analyze(tris):
    area = 0.0
    volume = 0.0
    parent = {}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    def vid(p):
        return tuple(round(v, 5) for v in p)

    undirected = collections.Counter()
    directed = collections.Counter()
    bands = {
        "bottom": {"n": 0, "area": 0.0, "nzmin": 9.0, "nzmax": -9.0, "zmin": 9.0, "zmax": -9.0},
        "chamfer": {"n": 0, "area": 0.0, "nzmin": 9.0, "nzmax": -9.0, "zmin": 9.0, "zmax": -9.0},
        "top_fillet": {"n": 0, "area": 0.0, "nzmin": 9.0, "nzmax": -9.0, "zmin": 9.0, "zmax": -9.0},
        "top": {"n": 0, "area": 0.0, "nzmin": 9.0, "nzmax": -9.0, "zmin": 9.0, "zmax": -9.0},
        "vertical": {"n": 0, "area": 0.0},
    }
    for pts, nrm in tris:
        a, b, c = pts
        cr = cross(sub(b, a), sub(c, a))
        ar = 0.5 * math.sqrt(sum(v * v for v in cr))
        area += ar
        volume += (a[0] * (b[1] * c[2] - b[2] * c[1])
                   + a[1] * (b[2] * c[0] - b[0] * c[2])
                   + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
        ids = [vid(p) for p in pts]
        for x in ids:
            parent.setdefault(x, x)
        union(ids[0], ids[1])
        union(ids[1], ids[2])
        for i in range(3):
            u, v = ids[i], ids[(i + 1) % 3]
            undirected[tuple(sorted((u, v)))] += 1
            directed[(u, v)] += 1
        nz = (cr[2] / (2.0 * ar)) if ar > 0 else nrm[2]
        zs = [p[2] for p in pts]
        zmin, zmax = min(zs), max(zs)
        if nz < -0.95:
            k = "bottom"
        elif -0.9 < nz < -0.5:
            k = "chamfer"
        elif abs(nz) <= 0.05:
            k = "vertical"
        elif 0.05 < nz < 0.95:
            k = "top_fillet"
        elif nz >= 0.95:
            k = "top"
        else:
            k = None
        if k:
            bands[k]["n"] += 1
            bands[k]["area"] += ar
            if "nzmin" in bands[k]:
                bands[k]["nzmin"] = min(bands[k]["nzmin"], nz)
                bands[k]["nzmax"] = max(bands[k]["nzmax"], nz)
                bands[k]["zmin"] = min(bands[k]["zmin"], zmin)
                bands[k]["zmax"] = max(bands[k]["zmax"], zmax)

    comps = len({find(x) for x in parent})
    V, E, F = len(parent), len(undirected), len(tris)
    chi = V - E + F
    genus = (2 * comps - chi) / 2.0
    bad = sum(1 for cnt in undirected.values() if cnt != 2)
    nonman = sum(1 for cnt in undirected.values() if cnt > 2)
    orient_bad = sum(1 for (u, v), cnt in directed.items()
                     if cnt != 1 or directed.get((v, u), 0) != 1)
    bmin = [min(p[i] for pts, _ in tris for p in pts) for i in range(3)]
    bmax = [max(p[i] for pts, _ in tris for p in pts) for i in range(3)]
    return {
        "triangles": F, "vertices": V, "edges": E,
        "components": comps, "chi": chi, "genus": genus,
        "watertight": bad == 0 and orient_bad == 0,
        "badEdges": bad, "nonManifoldEdges": nonman, "orientBadEdges": orient_bad,
        "areaMm2": area, "volumeMm3": volume,
        "bboxMin": bmin, "bboxMax": bmax,
        "size": [bmax[i] - bmin[i] for i in range(3)],
        "bands": bands,
    }


def main():
    exp = json.loads((FIX / "expected.json").read_text(encoding="utf-8"))
    card = json.loads((FIX / "star_v2_card.json").read_text(encoding="utf-8"))
    v1card = json.loads((FIX / "star_v1_card.json").read_text(encoding="utf-8"))
    stl_path = FIX / "star_v2.stl"
    data, tris = load_stl(stl_path)
    a = analyze(tris)
    e = exp["stl"]

    expect(len(data) == exp["stl"]["bytes"] == 146084, "STL 字节数应保持 %d" % e["bytes"])
    expect(a["triangles"] == e["triangles"] == 2920, "三角面数应为 %d，实际 %d" % (e["triangles"], a["triangles"]))
    expect(a["vertices"] == e["vertices"] and a["edges"] == e["edges"],
           "顶点/边数应为 %d/%d，实际 %d/%d" % (e["vertices"], e["edges"], a["vertices"], a["edges"]))
    expect(a["components"] == 1, "应只有 1 个连通壳")
    expect(a["chi"] == 0 and a["genus"] == 1.0, "星形框通孔 χ=0、genus=1，实际 χ=%d genus=%s" % (a["chi"], a["genus"]))
    expect(a["watertight"] and a["badEdges"] == 0 and a["nonManifoldEdges"] == 0 and a["orientBadEdges"] == 0,
           "STL 必须水密、无非流形边、朝向一致，实际=%r" % a)
    expect(close(a["areaMm2"], e["areaMm2"], 0.02), "STL 表面积应≈%.4f，实际 %.4f" % (e["areaMm2"], a["areaMm2"]))
    expect(close(a["volumeMm3"], e["volumeMm3"], 0.05), "STL 网格体积应≈%.4f，实际 %.4f" % (e["volumeMm3"], a["volumeMm3"]))
    for i in range(3):
        expect(close(a["size"][i], exp["card"]["bboxMm"][i], 0.01),
               "STL 包围盒尺寸[%d] 应≈%.3f，实际 %.3f" % (i, exp["card"]["bboxMm"][i], a["size"][i]))

    ch = a["bands"]["chamfer"]
    ec = e["bottomChamferBand"]
    expect(ch["n"] == 220, "底面倒角带应 220 个三角面，实际 %d" % ch["n"])
    expect(close(ch["area"], ec["areaMm2"], 0.02), "底面倒角带面积应≈%.4f，实际 %.4f" % (ec["areaMm2"], ch["area"]))
    expect(-0.7072 < ch["nzmin"] <= ch["nzmax"] < -0.7059,
           "底面倒角带法向应≈-0.707（45°倒角），实际 %.4f..%.4f" % (ch["nzmin"], ch["nzmax"]))
    expect(close(ch["zmin"], 0.0, 1e-4) and close(ch["zmax"], 0.2, 0.01),
           "底面倒角带高度应 0..0.2，实际 %.4f..%.4f" % (ch["zmin"], ch["zmax"]))

    tf = a["bands"]["top_fillet"]
    et = e["topFilletBand"]
    expect(tf["n"] > 1000 and close(tf["area"], et["areaMm2"], 0.3),
           "顶面圆角带应有过渡法向簇与面积≈%.3f，实际 n=%d area=%.3f" % (et["areaMm2"], tf["n"], tf["area"]))
    expect(0.05 < tf["nzmin"] <= tf["nzmax"] < 0.95 and tf["zmin"] >= 1.79 and tf["zmax"] <= 2.0,
           "顶面圆角带范围异常：nz %.3f..%.3f z %.3f..%.3f" % (tf["nzmin"], tf["nzmax"], tf["zmin"], tf["zmax"]))
    for k in ("bottom", "top", "vertical"):
        expect(a["bands"][k]["n"] > 0, "缺少 %s 面片" % k)

    # 开工卡：特征列表与体积/包围盒契约
    expect(card["features"] == exp["card"]["features"], "v2 开工卡特征列表应与样本契约一致")
    expect(len(card["features"]) == 8 and len(v1card["features"]) == 6,
           "v2 应比 v1 多出顶/底混合边 圆角3/倒角2 两个特征")
    expect(card["features"][-2:] == ["圆角3", "倒角2"], "最后两个特征应为混合边 圆角3/倒角2")
    expect(close(card["volumeMm3"], exp["card"]["volumeMm3"], 1e-6), "v2 卡体积应与契约一致")
    expect(close(v1card["volumeMm3"], exp["v1Card"]["volumeMm3"], 1e-6), "v1 卡体积应与契约一致")
    delta = card["volumeMm3"] - v1card["volumeMm3"]
    expect(close(delta, exp["volumeDelta"], 0.002),
           "v2-v1 体积变化应≈%.6f（删料），实际 %.6f" % (exp["volumeDelta"], delta))
    expect(a["volumeMm3"] < v1card["volumeMm3"],
           "倒角/圆角后网格体积应小于 v1（305.954362），实际 %.4f" % a["volumeMm3"])
    expect(card["solidCount"] == 1, "成品应为单实体")

    print("PASS regression_star_mixed_edges: 五角星框_v2 水密/genus=1 / 体积与卡一致 / "
          "混合边圆角3+倒角2 / 底面倒角带 220 面 nz≈-0.707 面积 41.399mm²")


if __name__ == "__main__":
    main()