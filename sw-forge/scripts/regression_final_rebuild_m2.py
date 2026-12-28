# -*- coding: utf-8 -*-
"""离线回归：M2 重建脚手架（facts 纯数据 → 规则识别 → 发射调用 → 面覆盖率）。

不连接 SolidWorks；发射器用假模块验证调用序列与参数。
运行：
  python scripts/regression_final_rebuild_m2.py
"""

import contextlib
import copy
import math
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE_PY = os.path.join(ROOT, "packages", "core", "py")
if CORE_PY not in sys.path:
    sys.path.insert(0, CORE_PY)

import sw_rebuild as rb  # noqa: E402

PASS = 0


def check(name, cond, detail=""):
    global PASS
    if not cond:
        raise AssertionError("%s 失败：%s" % (name, detail))
    PASS += 1
    print("  PASS  %s" % name)


def _line(a, b):
    n = math.dist(a, b)
    return {
        "curveType": "line", "lengthMm": round(n, 4),
        "startMm": list(a), "endMm": list(b),
        "midMm": [(a[i] + b[i]) / 2.0 for i in range(3)],
        "centerMm": None, "radiusMm": None, "closed": False, "samplesMm": [],
    }


def _circle(center, r, normal_axis=2):
    c = list(center)
    if normal_axis == 2:
        edge_pt = [c[0] + r, c[1], c[2]]
    elif normal_axis == 1:
        edge_pt = [c[0], c[1], c[2] + r]
    else:
        edge_pt = [c[0], c[1] + r, c[2]]
    return {
        "curveType": "circle", "lengthMm": round(2 * math.pi * r, 4),
        "startMm": edge_pt, "endMm": edge_pt, "midMm": edge_pt,
        "centerMm": c, "radiusMm": r, "closed": True, "samplesMm": [],
    }


def _face(fid, stype, params, area, box, loops, normal=None, center=None):
    return {
        "faceId": fid, "bodyIndex": 0, "surfaceType": stype, "params": params,
        "normal": normal, "areaMm2": area, "boxMm": box,
        "centerMm": center or [(box[0] + box[3]) / 2.0, (box[1] + box[4]) / 2.0,
                               (box[2] + box[5]) / 2.0],
        "loops": loops,
    }


def _rect_loop(loop_id, z, x0=0.0, x1=20.0, y0=0.0, y1=10.0, reverse=False):
    pts = [[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]]
    if reverse:
        pts = list(reversed(pts))
    edges = [_line(pts[i], pts[(i + 1) % 4]) for i in range(4)]
    return {"loopId": loop_id, "isOuter": True, "edges": edges}


def _plate_facts(blind=False):
    x0, x1, y0, y1, z0, z1 = 0.0, 20.0, 0.0, 10.0, 0.0, 5.0
    r = 2.0
    cx, cy = 10.0, 5.0
    cap_area = (x1 - x0) * (y1 - y0) - math.pi * r * r
    faces = []
    lo_min = _rect_loop("F0L0", z0)
    lo_max = _rect_loop("F1L0", z1, reverse=True)
    loops_min = [lo_min]
    loops_max = [lo_max]
    if blind:
        loops_min.append({"loopId": "F0L1", "isOuter": False,
                          "edges": [_circle([cx, cy, z0], r)]})
    else:
        loops_min.append({"loopId": "F0L1", "isOuter": False,
                          "edges": [_circle([cx, cy, z0], r)]})
        loops_max.append({"loopId": "F1L1", "isOuter": False,
                          "edges": [_circle([cx, cy, z1], r)]})
    faces.append(_face(
        "F0", "plane",
        {"normal": [0.0, 0.0, -1.0], "pointMm": [x0, y0, z0]},
        cap_area, [x0, y0, z0, x1, y1, z0],
        loops_min, normal=[0.0, 0.0, -1.0], center=[cx, cy, z0]))
    faces.append(_face(
        "F1", "plane",
        {"normal": [0.0, 0.0, 1.0], "pointMm": [x0, y0, z1]},
        cap_area, [x0, y0, z1, x1, y1, z1],
        loops_max, normal=[0.0, 0.0, 1.0], center=[cx, cy, z1]))
    side_specs = [
        ("F2", "plane", {"normal": [-1.0, 0.0, 0.0], "pointMm": [x0, 0.0, 0.0]},
         [x0, y0, z0, x0, y1, z1], [-1.0, 0.0, 0.0]),
        ("F3", "plane", {"normal": [1.0, 0.0, 0.0], "pointMm": [x1, 0.0, 0.0]},
         [x1, y0, z0, x1, y1, z1], [1.0, 0.0, 0.0]),
        ("F4", "plane", {"normal": [0.0, -1.0, 0.0], "pointMm": [0.0, y0, 0.0]},
         [x0, y0, z0, x1, y0, z1], [0.0, -1.0, 0.0]),
        ("F5", "plane", {"normal": [0.0, 1.0, 0.0], "pointMm": [0.0, y1, 0.0]},
         [x0, y1, z0, x1, y1, z1], [0.0, 1.0, 0.0]),
    ]
    side_area = (x1 - x0) * (z1 - z0) if True else 0.0
    for fid, st, params, box, normal in side_specs:
        area = (y1 - y0) * (z1 - z0) if abs(normal[0]) > 0.5 else (x1 - x0) * (z1 - z0)
        faces.append(_face(fid, st, params, area, box,
                           [{"loopId": fid + "L0", "isOuter": True, "edges": []}],
                           normal=normal))
    cyl_z1 = 3.0 if blind else z1
    faces.append(_face(
        "F6", "cylinder",
        {"originMm": [cx, cy, z0], "axis": [0.0, 0.0, 1.0], "radiusMm": r},
        2 * math.pi * r * (cyl_z1 - z0), [cx - r, cy - r, z0, cx + r, cy + r, cyl_z1],
        [{"loopId": "F6L0", "isOuter": True, "edges": []}],
        normal=[0.0, 0.0, 1.0], center=[cx, cy, z0]))
    if blind:
        faces.append(_face(
            "F7", "plane",
            {"normal": [0.0, 0.0, 1.0], "pointMm": [cx, cy, 3.0]},
            math.pi * r * r, [cx - r, cy - r, 3.0, cx + r, cy + r, 3.0],
            [{"loopId": "F7L0", "isOuter": True, "edges": [_circle([cx, cy, 3.0], r)]}],
            normal=[0.0, 0.0, 1.0], center=[cx, cy, 3.0]))
    facts = {
        "schema": rb.FACTS_SCHEMA, "ok": True, "bodyCount": 1,
        "faceCount": len(faces), "edgeCount": 0, "faces": faces, "edges": [],
        "boundsMm": {"minMm": [x0, y0, z0], "maxMm": [x1, y1, z1]},
        "warnings": [],
    }
    facts["factsDigest"] = rb.digest_facts(facts)
    return facts


def _stepped_shaft_facts():
    # 下段 R5 z0..10，上段 R3 z10..20
    faces = [
        _face("F0", "plane", {"normal": [0.0, 0.0, -1.0], "pointMm": [0.0, 0.0, 0.0]},
              math.pi * 25, [-5, -5, 0, 5, 5, 0],
              [{"loopId": "F0L0", "isOuter": True, "edges": [_circle([0, 0, 0], 5.0)]}],
              normal=[0.0, 0.0, -1.0], center=[0, 0, 0]),
        _face("F1", "plane", {"normal": [0.0, 0.0, 1.0], "pointMm": [0.0, 0.0, 10.0]},
              math.pi * (25 - 9), [-5, -5, 10, 5, 5, 10],
              [{"loopId": "F1L0", "isOuter": True, "edges": [_circle([0, 0, 10], 5.0)]},
               {"loopId": "F1L1", "isOuter": False, "edges": [_circle([0, 0, 10], 3.0)]}],
              normal=[0.0, 0.0, 1.0], center=[0, 0, 10]),
        _face("F2", "plane", {"normal": [0.0, 0.0, 1.0], "pointMm": [0.0, 0.0, 20.0]},
              math.pi * 9, [-3, -3, 20, 3, 3, 20],
              [{"loopId": "F2L0", "isOuter": True, "edges": [_circle([0, 0, 20], 3.0)]}],
              normal=[0.0, 0.0, 1.0], center=[0, 0, 20]),
        _face("F3", "cylinder",
              {"originMm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "radiusMm": 5.0},
              2 * math.pi * 5 * 10, [-5, -5, 0, 5, 5, 10],
              [{"loopId": "F3L0", "isOuter": True, "edges": []}],
              normal=[1.0, 0.0, 0.0], center=[0, 0, 5]),
        _face("F4", "cylinder",
              {"originMm": [0.0, 0.0, 10.0], "axis": [0.0, 0.0, 1.0], "radiusMm": 3.0},
              2 * math.pi * 3 * 10, [-3, -3, 10, 3, 3, 20],
              [{"loopId": "F4L0", "isOuter": True, "edges": []}],
              normal=[1.0, 0.0, 0.0], center=[0, 0, 15]),
    ]
    facts = {
        "schema": rb.FACTS_SCHEMA, "ok": True, "bodyCount": 1,
        "faceCount": len(faces), "edgeCount": 0, "faces": faces, "edges": [],
        "boundsMm": {"minMm": [-5, -5, 0], "maxMm": [5, 5, 20]},
        "warnings": [],
    }
    facts["factsDigest"] = rb.digest_facts(facts)
    return facts


def test_prismatic():
    plan = rb.recognize(_plate_facts(blind=False))
    check("通孔板识别就绪", plan["status"] == "ready" and plan["kind"] == "prismatic", plan)
    check("通孔板两个特征", len(plan["features"]) == 2)
    base, cut = plan["features"]
    check("基础拉伸平面/方向/深度", base["planeRef"]["base"] == "front"
          and abs(base["planeRef"]["offsetMm"]) < 1e-6
          and abs(base["depthMm"] - 5.0) < 1e-6
          and base["direction"] == [0.0, 0.0, 1.0])
    check("基础轮廓 4 条线", len(base["profile"]["outer"]) == 4
          and all(e["type"] == "line" for e in base["profile"]["outer"]))
    check("通孔切除参数", cut["throughAll"] is True and cut["depthMm"] == 5.0
          and cut["planeRef"]["kind"] == "face"
          and cut["profile"]["inner"][0][0]["diameter"] == 4.0)
    return plan


def test_blind_hole():
    plan = rb.recognize(_plate_facts(blind=True))
    check("盲孔板识别就绪", plan["status"] == "ready", plan)
    cut = plan["features"][1]
    check("盲孔不通切且深度=3", cut["throughAll"] is False
          and abs(cut["depthMm"] - 3.0) < 0.02, cut)


def test_revolve():
    plan = rb.recognize(_stepped_shaft_facts())
    check("台阶轴识别为回转体", plan["status"] == "ready" and plan["kind"] == "revolved", plan)
    feat = plan["features"][0]
    ents = feat["profile"]["outer"]
    check("回转轮廓含中心线", any(e["type"] == "centerline" for e in ents))
    check("回转轮廓闭合线数足够", len([e for e in ents if e["type"] == "line"]) >= 6)
    check("回转基准面", feat["planeRef"]["base"] == "right")


def test_unsupported():
    f = _plate_facts()
    f["faces"].append(_face("FX", "freeform", {}, 1.0, [0, 0, 0, 1, 1, 1], []))
    plan = rb.recognize(f)
    check("不支持面型返回 unsupported", plan["status"] == "unsupported"
          and any(x["code"] == "UNSUPPORTED_SURFACE" for x in plan["unsupported"]), plan)
    f2 = _plate_facts()
    f2["bodyCount"] = 2
    plan2 = rb.recognize(f2)
    check("多实体返回 unsupported", plan2["status"] == "unsupported"
          and plan2["unsupported"][0]["code"] == "MULTI_BODY_UNSUPPORTED", plan2)


def test_loop_reorder():
    """实机 GetLoops 返回的边顺序/方向不保证一致：乱序+反向边也必须能串成闭合链。"""
    facts = copy.deepcopy(_plate_facts())
    cap = facts["faces"][0]
    outer = [l for l in cap["loops"] if l.get("isOuter")][0]
    edges = outer["edges"]
    def flip(e):
        out = dict(e)
        out["startMm"], out["endMm"] = e["endMm"], e["startMm"]
        return out
    outer["edges"] = [edges[2], flip(edges[0]), edges[3], edges[1]]
    plan = rb.recognize(facts)
    check("乱序/反向轮廓边仍识别就绪", plan.get("status") == "ready", plan.get("unsupported"))
    base = [f for f in plan.get("features") or [] if f.get("role") == "base"]
    check("乱序轮廓发射基础拉伸", len(base) == 1 and len(base[0]["profile"]["outer"]) == 4, base)


def test_coverage():
    facts = _plate_facts()
    sigs = rb.compact_face_signatures(facts)
    same = rb.face_coverage(sigs, sigs)
    check("同件面覆盖率 1.0", same["ok"] is True
          and same["sourceCoverage"] == 1.0 and same["candidateCoverage"] == 1.0, same)
    changed = copy.deepcopy(sigs)
    for s in changed:
        if s["surfaceType"] == "cylinder":
            s["params"]["radiusMm"] = 2.5
    bad = rb.face_coverage(sigs, changed)
    check("圆柱半径变化被覆盖率抓住", bad["ok"] is False
          and bad["sourceCoverage"] < 0.995, bad)


def test_emitter_calls():
    import sw_document
    import sw_feature
    import sw_datum
    import sw_sketch
    calls = []
    orig = {k: sys.modules.get(k) for k in ("sw_document", "sw_feature", "sw_datum", "sw_sketch")}
    fake_doc_mod = types.ModuleType("sw_document")
    @contextlib.contextmanager
    def scratch_part(sw, kind="part", template=""):
        calls.append(("scratch_part", kind))
        yield object()
    def save_as(doc, path, backup=True, **kw):
        calls.append(("save_as", path))
        with open(path, "wb") as fh:
            fh.write(b"fake-sldprt")
        return {"ok": True, "path": path}
    fake_doc_mod.scratch_part = scratch_part
    fake_doc_mod.save_as = save_as
    fake_feat_mod = types.ModuleType("sw_feature")
    def extrude(doc, **kw):
        calls.append(("extrude", kw.get("cut"), kw.get("end"), kw.get("one_way"), kw.get("direction")))
        return {"name": "F%d" % len(calls)}
    def revolve(doc, **kw):
        calls.append(("revolve", kw.get("angle_deg"), kw.get("cut")))
        return {"name": "R%d" % len(calls)}
    fake_feat_mod.extrude = extrude
    fake_feat_mod.revolve = revolve
    fake_datum_mod = types.ModuleType("sw_datum")
    fake_datum_mod.ref_plane = lambda doc, **kw: {"name": "基准面1", **kw}
    fake_sketch_mod = types.ModuleType("sw_sketch")
    fake_sketch_mod.sketch = lambda doc, **kw: {"name": "Sketch%d" % len(calls), **kw}
    fake_sketch_mod.sketch_on_face = lambda doc, **kw: {"name": "SketchFace%d" % len(calls), **kw}
    sys.modules.update({
        "sw_document": fake_doc_mod, "sw_feature": fake_feat_mod,
        "sw_datum": fake_datum_mod, "sw_sketch": fake_sketch_mod,
    })
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.SLDPRT")
            res = rb.emit_rebuild_plan(object(), rb.recognize(_plate_facts()), out)
            check("发射器产出记录", res["ok"] is True and res["featureCount"] == 2
                  and os.path.isfile(out))
            check("发射器先生成草图再拉伸/切除", calls[0][0] == "scratch_part"
                  and calls[1][0] == "extrude" and calls[1][1] is False
                  and calls[2][0] == "extrude" and calls[2][1] is True
                  and calls[2][2] == "through_all" and calls[2][3] is True
                  and calls[2][4] == [0.0, 0.0, 1.0], calls)
            check("发射器保存到目标", calls[-1] == ("save_as", out), calls)
    finally:
        for k, v in orig.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def main():
    test_prismatic()
    test_blind_hole()
    test_revolve()
    test_unsupported()
    test_loop_reorder()
    test_coverage()
    test_emitter_calls()
    print("PASS: M2 重建脚手架（%d 项离线回归）" % PASS)


if __name__ == "__main__":
    main()