# -*- coding: utf-8 -*-
"""T36 离线回归：变更影响分析与复核包（纯规则，不连 SolidWorks）。

运行：
  python scripts/regression_change_impact.py

覆盖（用 T13 实机夹具的真实数值当样本：100×60×20 板 + Ø8 通孔）：
  - 无变化：changed=False、无理由、复核清单只有"不需要复核"
  - 直径 Ø8→Ø10：holeId 不变、affectedDimensions 含 D:H1、依赖它的交付物 stale
  - 孔位移动 5 mm：POS:H1、without 依赖不误标
  - 加孔 / 删孔：HOLE:Hx、孔号按坐标稳定（顺序无关）
  - 对称歧义：两个近邻孔配对时给 ambiguous + 复核项
  - 通配依赖 "*"：只有形状变了才 stale，纯刚体位移不 stale
  - 门禁恒为 False（不自动重特征、不自动通过）
  - 缺半径/中心的圆柱面不冒充孔，进 warnings
  - 桥接 `final_rebuild` 的 rebuild-facts（另一套字段名）：映射、面积求和、bbox、
    原位改径保号、新增孔、孔位移 12 mm（现有排序半径口径会漏）、圆角跳过/未知提示
  - rebuild-facts 的孔轴向分桶（`params.axis` → x/y/z/oblique）：多向孔件按 only_axis 分组、
    侧孔不冒充、斜孔不参与轴判定、孔心优先取轴线点（沉孔/缺口孔）、非法 only_axis 报错
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import change_impact as ci  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print("%s %s%s" % ("PASS" if ok else "FAIL", name, ("：" + detail) if detail else ""))
    return ok


def plate(holes, *, thickness=20.0, dx=0.0):
    """100×60×{t} 板；holes=[(cx, cy, dia)]，孔轴沿 Z。dx 用来整体平移（刚体位移）。"""
    x0, x1 = -50.0 + dx, 50.0 + dx
    y0, y1 = -30.0, 30.0
    faces = [
        {"id": "f_top", "kind": "plane", "area_mm2": 6000.0,
         "center_mm": [dx, 0.0, thickness]},
        {"id": "f_bottom", "kind": "plane", "area_mm2": 6000.0,
         "center_mm": [dx, 0.0, 0.0]},
        {"id": "f_left", "kind": "plane", "area_mm2": 1200.0,
         "center_mm": [x0, 0.0, thickness / 2.0]},
        {"id": "f_right", "kind": "plane", "area_mm2": 1200.0,
         "center_mm": [x1, 0.0, thickness / 2.0]},
        {"id": "f_front", "kind": "plane", "area_mm2": 2000.0,
         "center_mm": [dx, y0, thickness / 2.0]},
        {"id": "f_back", "kind": "plane", "area_mm2": 2000.0,
         "center_mm": [dx, y1, thickness / 2.0]},
    ]
    for i, (cx, cy, dia) in enumerate(holes):
        faces.append({
            "id": "cyl%d" % i, "kind": "cylinder",
            "area_mm2": round(3.141592653589793 * dia * thickness, 4),
            "radius_mm": round(dia / 2.0, 4),
            "center_mm": [cx + dx, cy, thickness / 2.0],
            "concave": True,
        })
    edges = [
        {"id": "e_x", "kind": "line", "length_mm": 100.0},
        {"id": "e_y", "kind": "line", "length_mm": 60.0},
        {"id": "e_z", "kind": "line", "length_mm": thickness},
    ]
    volume = 100.0 * 60.0 * thickness
    for _cx, _cy, dia in holes:
        volume -= 3.141592653589793 * (dia / 2.0) ** 2 * thickness
    return {
        "volume_mm3": round(volume, 3),
        "surface_area_mm2": 1000.0,
        "body_count": 1,
        "bbox": {"min_mm": [x0, y0, 0.0], "max_mm": [x1, y1, thickness],
                 "size_mm": [100.0, 60.0, thickness]},
        "faces": faces,
        "edges": edges,
        "feature_count": 22,
    }


def _center(facts):
    """按 T13 口径把实体包围盒中心当零件位姿（零件无真 pose）。"""
    box = facts["bbox"]
    return {"origin_mm": [round((box["min_mm"][i] + box["max_mm"][i]) / 2.0, 4) for i in range(3)],
            "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0], "n": [0.0, 0.0, 1.0]}


def main():
    base = plate([(-30.0, 0.0, 8.0)])

    # 1) 无变化
    r = ci.analyze(base, base)
    check("无变化→changed False", r["changed"] is False, str(r["changed"]))
    check("无变化→无理由", r["reasons"] == [], str(r["reasons"]))
    check("无变化→复核清单只一条", r["reviewItems"] == ["无变化：不需要复核"], str(r["reviewItems"]))
    check("无变化→孔保持 H1", [h["holeId"] for h in r["holes"]["after"]] == ["H1"],
          str([h["holeId"] for h in r["holes"]["after"]]))

    # 2) 直径 Ø8→Ø10
    after = plate([(-30.0, 0.0, 10.0)])
    r = ci.analyze(base, after, artifacts=[
        {"name": "壳体_v4 图纸", "dependsOn": ["D:H1"]},
        {"name": "无关的装配说明", "dependsOn": ["H9"]},
    ])
    check("直径变化→HOLES_RESIZED", "HOLES_RESIZED" in r["reasons"], str(r["reasons"]))
    check("直径变化→孔号不变 H1", r["holes"]["resized"][0]["holeId"] == "H1",
          str(r["holes"]["resized"]))
    check("直径变化→Ø8→Ø10", (r["holes"]["resized"][0]["fromMm"],
                              r["holes"]["resized"][0]["toMm"]) == (8.0, 10.0),
          str(r["holes"]["resized"][0]))
    check("直径变化→affectedDimensions 含 D:H1", "D:H1" in r["affectedDimensions"],
          str(r["affectedDimensions"]))
    arts = {a["name"]: a for a in r["artifacts"]}
    check("依赖 D:H1 的交付物 stale",
          arts["壳体_v4 图纸"]["status"] == "stale",
          str(arts["壳体_v4 图纸"]))
    check("不依赖的交付物 fresh", arts["无关的装配说明"]["status"] == "fresh",
          str(arts["无关的装配说明"]))

    # 3) 孔位移 5 mm
    moved = plate([(-25.0, 0.0, 8.0)])
    r = ci.analyze(base, moved)
    check("孔位移→HOLES_MOVED", "HOLES_MOVED" in r["reasons"], str(r["reasons"]))
    check("孔位移→POS:H1", "POS:H1" in r["affectedDimensions"], str(r["affectedDimensions"]))
    check("孔位移→孔号仍是 H1", r["holes"]["moved"][0]["holeId"] == "H1",
          str(r["holes"]["moved"]))
    check("孔位移→位移量 5.0", abs(r["holes"]["moved"][0]["deltaMm"] - 5.0) < 1e-6,
          str(r["holes"]["moved"][0]))

    # 4) 加孔 / 删孔
    added = plate([(-30.0, 0.0, 8.0), (20.0, 0.0, 6.0)])
    r = ci.analyze(base, added)
    check("加孔→HOLES_ADDED", "HOLES_ADDED" in r["reasons"], str(r["reasons"]))
    check("加孔→新孔号 H2", r["holes"]["added"] == ["H2"], str(r["holes"]["added"]))
    check("加孔→HOLE:H2", "HOLE:H2" in r["affectedDimensions"], str(r["affectedDimensions"]))
    r = ci.analyze(added, base)
    check("删孔→HOLES_REMOVED", "HOLES_REMOVED" in r["reasons"], str(r["reasons"]))
    check("删孔→HOLE:H2", "HOLE:H2" in r["affectedDimensions"], str(r["affectedDimensions"]))

    # 5) 孔号稳定：面顺序打乱后编号不变
    shuffled = plate([(-30.0, 0.0, 8.0), (20.0, 0.0, 6.0)])
    shuffled["faces"] = list(reversed(shuffled["faces"]))
    h1, _ = ci.holes_from_facts(added)
    h2, _ = ci.holes_from_facts(shuffled)
    check("面顺序不影响孔号", [(h["holeId"], h["centerMm"][0]) for h in h1] ==
          [(h["holeId"], h["centerMm"][0]) for h in h2],
          "%s vs %s" % ([h["holeId"] for h in h1], [h["holeId"] for h in h2]))

    # 6) 对称歧义：一个新孔两个候选同径孔，分数差在 margin 内
    amb_before = plate([(0.0, 0.0, 8.0)])
    amb_after = plate([(0.05, 0.0, 8.0), (0.12, 0.0, 8.0)])
    r = ci.analyze(amb_before, amb_after)
    check("近邻孔→MATCH_AMBIGUOUS", "MATCH_AMBIGUOUS" in r["reasons"], str(r["reasons"]))
    check("近邻孔→复核项提示人工确认",
          any("歧义" in s for s in r["reviewItems"]), str(r["reviewItems"]))

    # 7) 通配依赖：形状变才 stale；纯刚体位移不 stale
    r = ci.analyze(base, after, artifacts=[{"name": "全部交付物", "dependsOn": ["*"]}])
    check("通配依赖+形状变→stale", r["artifacts"][0]["status"] == "stale",
          str(r["artifacts"][0]))
    r = ci.analyze(base, plate([(-30.0, 0.0, 8.0)], dx=5.0),
                   artifacts=[{"name": "全部交付物", "dependsOn": ["*"]}],
                   before_pose=_center(base), after_pose=_center(
                       plate([(-30.0, 0.0, 8.0)], dx=5.0)))
    check("通配依赖+纯位移→stale（整体几何依赖）",
          r["artifacts"][0]["status"] == "stale", str(r["artifacts"][0]))
    check("纯位移→POSE_CHANGED", "POSE_CHANGED" in r["reasons"], str(r["reasons"]))
    check("纯位移→形状身份不变", "SHAPE_CHANGED" not in r["reasons"], str(r["reasons"]))
    r = ci.analyze(base, base, artifacts=[{"name": "全部交付物", "dependsOn": ["*"]}],
                   before_pose=_center(base), after_pose=_center(base))
    check("无变化→通配依赖仍 fresh", r["artifacts"][0]["status"] == "fresh", str(r["artifacts"][0]))

    # 8) 门禁恒 False
    r = ci.analyze(base, after)
    check("门禁不自动重特征", r["gates"]["autoRegenerate"] is False, str(r["gates"]))
    check("门禁不自动通过", r["gates"]["autoApprove"] is False, str(r["gates"]))

    # 9) 读不到半径的圆柱面不冒充孔
    broken = plate([(-30.0, 0.0, 8.0)])
    broken["faces"].append({"id": "cyl_bad", "kind": "cylinder", "radius_mm": None,
                            "center_mm": [1.0, 1.0, 1.0]})
    holes, warns = ci.holes_from_facts(broken)
    check("缺半径的圆柱不计孔", len(holes) == 1, str([h["holeId"] for h in holes]))
    check("缺半径的圆柱进 warnings", any("cyl_bad" in w for w in warns), str(warns))

    # 10) 外凸圆柱面（圆角/凸台）不当孔；凹凸未知按孔计入并提示
    filleted = plate([(-30.0, 0.0, 8.0)])
    filleted["faces"].append({"id": "fillet_r5", "kind": "cylinder", "radius_mm": 5.0,
                              "center_mm": [50.0, 30.0, 10.0], "concave": False})
    holes, warns = ci.holes_from_facts(filleted)
    check("外凸圆柱（圆角）不计孔", len(holes) == 1 and holes[0]["diaMm"] == 8.0,
          str([(h["holeId"], h["diaMm"]) for h in holes]))
    check("跳过外凸圆柱有说明", any("外凸圆柱面" in w for w in warns), str(warns))

    unknown = plate([(-30.0, 0.0, 8.0)])
    unknown["faces"].append({"id": "cyl_no_tess", "kind": "cylinder", "radius_mm": 4.0,
                             "center_mm": [10.0, 10.0, 10.0]})
    holes, warns = ci.holes_from_facts(unknown)
    check("凹凸未知仍按孔计入", len(holes) == 2, str([h["holeId"] for h in holes]))
    check("凹凸未知进 warnings", any("凹凸未知" in w for w in warns), str(warns))

    # 11) 桥接 final_rebuild 的 facts（sw-forge.rebuild-facts.v1）——字段是另一套命名
    def rebuild_like(holes, *, dx=0.0, fillet=True, thickness=20.0):
        """按 sw_rebuild.extract_facts 的真实字段造一份 rebuild-facts。"""
        faces = []
        planes = [(0.0, 0.0, thickness, 6000.0), (0.0, 0.0, 0.0, 6000.0),
                  (-50.0, 0.0, thickness / 2.0, 1200.0), (50.0, 0.0, thickness / 2.0, 1200.0),
                  (0.0, -30.0, thickness / 2.0, 2000.0), (0.0, 30.0, thickness / 2.0, 2000.0)]
        for i, (cx, cy, cz, area) in enumerate(planes):
            faces.append({"faceId": "Fp%d" % i, "surfaceType": "plane",
                          "params": {"normal": [0, 0, 1], "pointMm": [cx + dx, cy, cz]},
                          "areaMm2": area,
                          "boxMm": [cx + dx - 50, cy - 30, cz, cx + dx + 50, cy + 30, cz],
                          "centerMm": [cx + dx, cy, cz]})
        for i, (cx, cy, dia) in enumerate(holes):
            r = dia / 2.0
            faces.append({"faceId": "Fc%d" % i, "surfaceType": "cylinder",
                          "params": {"originMm": [cx + dx, cy, 0.0], "axis": [0, 0, 1],
                                     "radiusMm": r},
                          "areaMm2": round(3.141592653589793 * dia * thickness, 4),
                          "boxMm": [cx + dx - r, cy - r, 0.0, cx + dx + r, cy + r, thickness],
                          "centerMm": [cx + dx, cy, thickness / 2.0]})
        if fillet:
            faces.append({"faceId": "Ff0", "surfaceType": "cylinder",
                          "params": {"originMm": [45.0, 25.0, 0.0], "axis": [0, 0, 1],
                                     "radiusMm": 5.0},
                          "areaMm2": 235.6,
                          "boxMm": [40.0, 20.0, 0.0, 50.0, 30.0, thickness],
                          "centerMm": [45.0, 25.0, thickness / 2.0]})
        edges = [{"edgeKey": "ek_x", "curveType": "line", "lengthMm": 100.0},
                 {"edgeKey": "ek_y", "curveType": "line", "lengthMm": 60.0},
                 {"edgeKey": "ek_z", "curveType": "line", "lengthMm": thickness}]
        return {"schema": "sw-forge.rebuild-facts.v1", "ok": True, "bodyCount": 1,
                "faceCount": len(faces), "edgeCount": len(edges),
                "faces": faces, "edges": edges, "warnings": [],
                "boundsMm": {"minMm": [-50.0 + dx, -30.0, 0.0],
                             "maxMm": [50.0 + dx, 30.0, thickness]}}

    rb_before = rebuild_like([(-30.0, 0.0, 8.0)])
    rb_after = rebuild_like([(-30.0, 0.0, 8.6), (10.0, 0.0, 10.0)])
    mapped = ci.from_rebuild_facts(rb_before, concave_by_face={"Ff0": False})
    cyl = [f for f in mapped["faces"] if f["kind"] == "cylinder"]
    check("桥接→surfaceType 映射成 kind/半径/中心",
          len(cyl) == 2 and any(abs(f["radius_mm"] - 4.0) < 1e-9 and
                                f["center_mm"][0] == -30.0 for f in cyl),
          str([(f["id"], f["radius_mm"], f["center_mm"][0]) for f in cyl]))
    check("桥接→面积按面求和", abs((mapped["surface_area_mm2"] or 0.0)
                                   - (6000 * 2 + 1200 * 2 + 2000 * 2 + 502.65 + 235.6)) < 0.1,
          str(mapped["surface_area_mm2"]))
    check("桥接→boundsMm 转 bbox", mapped.get("bbox", {}).get("min_mm", [None])[0] == -50.0,
          str(mapped.get("bbox")))

    conc = {"Ff0": False}
    rb_map_b = ci.from_rebuild_facts(rb_before, concave_by_face=conc)
    rb_map_a = ci.from_rebuild_facts(rb_after, concave_by_face=conc)
    r = ci.analyze(rb_map_b, rb_map_a)
    check("桥接→原位改径保号 H1 + D:H1",
          r["holes"]["resized"] and r["holes"]["resized"][0]["holeId"] == "H1"
          and "D:H1" in r["affectedDimensions"],
          str(r["affectedDimensions"]))
    check("桥接→新增孔 H2 + HOLE:H2", r["holes"]["added"] == ["H2"]
          and "HOLE:H2" in r["affectedDimensions"], str(r["affectedDimensions"]))

    rb_moved = rebuild_like([(-18.0, 0.0, 8.0)])
    r = ci.analyze(rb_map_b, ci.from_rebuild_facts(rb_moved, concave_by_face=conc))
    check("桥接→孔位移 12 mm 出 POS:H1（半径口径会漏）",
          "POS:H1" in r["affectedDimensions"], str(r["affectedDimensions"]))

    holes, warns = ci.holes_from_facts(rb_map_b)
    check("桥接→圆角按 concave False 跳过，只留 1 个孔",
          len(holes) == 1 and holes[0]["diaMm"] == 8.0, str([h["diaMm"] for h in holes]))
    check("桥接→跳圆角有说明", any("外凸圆柱面" in w for w in warns), str(warns))

    rb_no_conc = ci.from_rebuild_facts(rb_before)
    holes, warns = ci.holes_from_facts(rb_no_conc)
    check("桥接→不给 concave 时圆角按孔计入并提示",
          len(holes) == 2 and any("凹凸未知" in w for w in warns),
          "%s / %s" % ([h["diaMm"] for h in holes], warns))

    # 12) 多向孔：轴分桶（params.axis）与孔心口径（轴线点优先）
    def _cyl(fid, origin, axis, r, thickness=20.0, center=None):
        return {"faceId": fid, "surfaceType": "cylinder",
                "params": {"originMm": list(origin), "axis": list(axis), "radiusMm": r},
                "areaMm2": round(6.283185307 * r * thickness, 4),
                "boxMm": [origin[0] - r, origin[1] - r, 0.0, origin[0] + r, origin[1] + r,
                          thickness],
                "centerMm": list(center) if center else list(origin)}

    multi = rebuild_like([], fillet=False)
    multi["faces"].append(_cyl("Fz0", [-30.0, 0.0, 0.0], [0, 0, 1], 4.0))
    multi["faces"].append(_cyl("Fx0", [0.0, 10.0, 10.0], [1, 0, 0], 3.0))
    plain = ci.from_rebuild_facts(multi)
    check("轴分桶→按 params.axis 计数", plain["cylinderAxisCounts"] == {"z": 1, "x": 1},
          str(plain["cylinderAxisCounts"]))
    check("轴分桶→多向孔件给 warnings",
          any("多个孔轴向" in w for w in plain["warnings"]), str(plain["warnings"]))
    z_only = ci.from_rebuild_facts(multi, only_axis="z")
    hz, wz = ci.holes_from_facts(z_only)
    check("only_axis=z→只判 Z 孔（侧孔不冒充）",
          len(hz) == 1 and hz[0]["diaMm"] == 8.0, str([h["diaMm"] for h in hz]))
    check("only_axis=z→跳过其它轴有说明",
          any("跳过 1 个其它轴向" in w for w in z_only["warnings"]), str(z_only["warnings"]))
    x_only = ci.from_rebuild_facts(multi, only_axis="x")
    hx, _ = ci.holes_from_facts(x_only, axis="x")
    check("only_axis=x→只判 X 孔", len(hx) == 1 and hx[0]["diaMm"] == 6.0,
          str([h["diaMm"] for h in hx]))

    gap = rebuild_like([], fillet=False)
    gap["faces"].append(_cyl("Fg0", [-30.0, 0.0, 0.0], [0, 0, 1], 4.0,
                             center=[-27.0, 0.0, 10.0]))
    hg, _ = ci.holes_from_facts(ci.from_rebuild_facts(gap))
    check("缺口孔→孔心取轴线点而非面箱中心", abs(hg[0]["centerMm"][0] + 30.0) < 1e-9,
          str(hg[0]["centerMm"]))

    ob = rebuild_like([], fillet=False)
    ob["faces"].append(_cyl("Fo0", [10.0, 10.0, 0.0], [0.7071, 0.0, 0.7071], 3.0))
    mob = ci.from_rebuild_facts(ob)
    check("斜孔→归 oblique 且不参与轴判定",
          mob["cylinderAxisCounts"] == {"oblique": 1}
          and any("非正交" in w for w in mob["warnings"]),
          "%s / %s" % (mob["cylinderAxisCounts"], mob["warnings"]))
    ob_z = ci.from_rebuild_facts(ob, only_axis="z")
    check("斜孔→only_axis=z 时被跳过", ob_z["cylinderAxisCounts"] == {"oblique": 1}
          and any("跳过 1 个其它轴向" in w for w in ob_z["warnings"]),
          str(ob_z["warnings"]))
    try:
        ci.from_rebuild_facts(ob, only_axis="w")
        bad_axis_raised = False
    except ValueError:
        bad_axis_raised = True
    check("only_axis 非法值→ValueError", bad_axis_raised)

    failed = [r for r in RESULTS if not r[1]]
    print()
    print("汇总：%d/%d PASS" % (len(RESULTS) - len(failed), len(RESULTS)))
    if failed:
        for name, _ok, detail in failed:
            print("  FAIL %s %s" % (name, detail))
        return 1
    print("ALL PASS regression_change_impact")
    return 0


if __name__ == "__main__":
    sys.exit(main())
