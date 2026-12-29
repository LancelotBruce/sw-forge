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
