# -*- coding: utf-8 -*-
"""离线回归：T60 STL 多实体小间隙/一体成型逆向测量与配合审计工具。

覆盖：
* body_probe.body_manifest / overlap_pairs（Fake COM，模拟平板支架已插合三实体）
* isolated_bodies 隐藏同批 Body、退出恢复原隐藏态
* fit_circle_2d：整圆拟合 + 后支撑 R2.3 上下削平至总高 4.0 的圆弧+平边拟合
* audit_fits：滑动托板 Ø3.6 轴 vs 框架 Ø4 孔（间隙 0.2、插入 3.5、余 1.5、筋过盈 0.5）
  与后支撑 Ø4.6 削平轴 vs Ø5 孔（圆间隙 0.2、平边间隙 0.5、插入 6.0）
* reverse_compare：同件通过、缩放失败、特征不符失败
* clearance_scan：分离/接触/非预期干涉/设计允许过盈/超阈值，旋转扫掠碰撞与倒圆区域

运行：
  python scripts\regression_t60_body_probe.py
"""

import math
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for pkg in ("core", "mesh", "feature"):
    path = os.path.join(ROOT, "packages", pkg, "py")
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401
import numpy as np  # noqa: E402
import forge_fakes as fakes  # noqa: E402  统一替身层（scripts/ 已在 sys.path[0]）
import body_probe  # noqa: E402
import ops_body_probe  # noqa: E402


def write_binary_stl(path, tris):
    with open(path, "wb") as fh:
        fh.write(b"sw-forge t60 regression".ljust(80, b"\0"))
        fh.write(struct.pack("<I", len(tris)))
        for tri in tris:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for p in tri:
                fh.write(struct.pack("<3f", float(p[0]), float(p[1]), float(p[2])))
            fh.write(struct.pack("<H", 0))


def box_tris(x0, x1, y0, y1, z0, z1):
    v = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),  # bottom -z
        (4, 5, 6), (4, 6, 7),  # top +z
        (0, 1, 5), (0, 5, 4),  # front -y
        (1, 2, 6), (1, 6, 5),  # right +x
        (2, 3, 7), (2, 7, 6),  # back +y
        (3, 0, 4), (3, 4, 7),  # left -x
    ]
    return [[v[a], v[b], v[c]] for a, b, c in faces]


def make_box(path, x0, x1, y0, y1, z0, z1):
    write_binary_stl(path, box_tris(x0, x1, y0, y1, z0, z1))
    return path


# ---------------------------------------------------------------- Fake COM

def make_body(name, box_mm, volume_mm3, hidden=False):
    """实体替身：盒按毫米给（GetBodyBox 走米），体积按 mm³ 给（GetMassProperties 走 m³）。

    面数/顶点数固定给体块口径 12/8，与旧夹具一致；HideBody/IsHidden 走统一层实现。
    """
    return fakes.Body(name=name, box_mm=box_mm, volume_mm3=volume_mm3, hidden=hidden,
                      face_count=12, vertex_count=8)


def make_doc(bodies):
    return fakes.part_doc(title="T60", solid_bodies=len(bodies), planes=False, bodies=bodies)


def test_manifest_and_isolate():
    b0 = make_body("后支撑架", [160, 150, 0, 185, 190, 6], 1200.0)
    b1 = make_body("主体框架", [0, 0, 0, 150, 120, 8], 8000.0)
    b2 = make_body("滑动托板", [60, 53, 0, 95, 80, 8], 900.0)
    doc = make_doc([b0, b1, b2])
    man = body_probe.body_manifest(doc)
    assert man["bodyCount"] == 3, man
    assert man["source"].startswith("GetBodies2"), man["source"]
    assert len(man["overlapPairs"]) == 1, man["overlapPairs"]
    pair = man["overlapPairs"][0]
    assert {pair["aName"], pair["bName"]} == {"主体框架", "滑动托板"}, pair
    assert pair["bboxOnly"] is True
    assert "疑似" not in man["summaryHint"] and "优先怀疑已插合/一体成型" in man["summaryHint"], man["summaryHint"]

    # 隔离第 1 个 Body，其它隐藏；退出后恢复
    with body_probe.isolated_bodies(doc, "主体框架") as iso:
        assert iso["selectedIndices"] == [1], iso
        assert [b.hidden for b in doc.bodies] == [True, False, True], [b.hidden for b in doc.bodies]
    assert [b.hidden for b in doc.bodies] == [False, False, False], [b.hidden for b in doc.bodies]
    assert iso["restored"] is True
    # 已有隐藏态不被破坏
    b2.hidden = True
    with body_probe.isolated_bodies(doc, [0, 1]) as iso2:
        assert iso2["selectedIndices"] == [0, 1]
        assert [b.hidden for b in doc.bodies] == [False, False, True]
    assert [b.hidden for b in doc.bodies] == [False, False, True]
    b2.hidden = False
    print("  manifest/isolate OK")


def test_fit_circle():
    # 纯圆 Ø10
    ang = np.linspace(0, 2 * math.pi, 36, endpoint=False)
    pts = np.column_stack([5.0 * np.cos(ang), 5.0 * np.sin(1.0 * ang)])
    fit = body_probe.fit_circle_2d(pts, flat_tol_mm=0.02)
    assert fit["shape"] == "circle", fit
    assert abs(fit["circle"]["diameterMm"] - 10.0) <= 0.01, fit
    assert fit["confidence"] >= 0.9, fit

    # 后支撑轴头：R2.3 圆被 z=0 与 z=4 两平面削平，总高 4.0；局部坐标 v 为上下方向
    r = 2.3
    half = 2.0
    pts2 = []
    for k in range(48):
        a = 2 * math.pi * k / 48
        y = r * math.sin(a)
        z = r * math.cos(a)
        # 只保留 |z|<=2.0 的圆弧部分（上下被削平）
        if abs(z) <= half + 1e-9:
            pts2.append((y, z))
    # 上下平边采样点
    chord_half = math.sqrt(r * r - half * half)
    for t in np.linspace(-chord_half, chord_half, 7):
        pts2.append((t, half))
        pts2.append((t, -half))
    fit2 = body_probe.fit_circle_2d(np.asarray(pts2), flat_tol_mm=0.02)
    assert fit2["shape"] == "arc_plus_flat", fit2
    assert abs(fit2["circle"]["diameterMm"] - 4.6) <= 0.03, fit2
    assert len(fit2["flats"]) == 2, fit2
    for f in fit2["flats"]:
        assert abs(f["distanceFromCenterMm"] - 2.0) <= 0.03, f
        assert abs(f["flatHeightFromOppositeMm"] - 4.0) <= 0.05, f
        assert abs(f["chordLengthMm"] - 2 * chord_half) <= 0.12, f
    assert fit2["confidence"] > 0.6, fit2
    print("  fit_circle2d OK (circle Ø%.3f, arc+flat Ø%.3f flats=%d)" % (
        fit["circle"]["diameterMm"], fit2["circle"]["diameterMm"], len(fit2["flats"])))


def test_fit_audit():
    # 框架下位左右 Ø4 深 5：x64.8–69.8 / x84.8–89.8，中心 y53 z4
    # 滑动托板轴 Ø3.6：左 x66.3–70.3 / 右 x84.3–88.3，带防脱筋 Ø5.0（z 总高 5.0）
    features = [
        {"id": "frame_lower_L", "kind": "hole", "body": "框架", "centerMm": [64.8, 53, 4],
         "axis": "x", "diameterMm": 4.0, "rangeMm": [0, 5]},
        {"id": "frame_lower_R", "kind": "hole", "body": "框架", "centerMm": [84.8, 53, 4],
         "axis": "x", "diameterMm": 4.0, "rangeMm": [0, 5]},
        {"id": "slide_pin_L", "kind": "shaft", "body": "滑动托板", "centerMm": [66.3, 53, 4],
         "axis": "x", "diameterMm": 3.6, "rangeMm": [0, 4], "maxDiameterMm": 5.0},
        {"id": "slide_pin_R", "kind": "shaft", "body": "滑动托板", "centerMm": [84.3, 53, 4],
         "axis": "x", "diameterMm": 3.6, "rangeMm": [0, 4], "maxDiameterMm": 5.0},
        # 框架中位 Ø5 深 6：x29.3–35.3 / 119.3–125.3，中心 y94 z4
        {"id": "frame_mid_L", "kind": "hole", "body": "框架", "centerMm": [29.3, 94, 4],
         "axis": "x", "diameterMm": 5.0, "rangeMm": [0, 6]},
        # 后支撑轴头：Ø4.6 被削平总高 4.0，插入右中位孔 6mm
        {"id": "support_pin", "kind": "shaft", "body": "后支撑", "centerMm": [119.3, 94, 4],
         "axis": "x", "diameterMm": 4.6, "rangeMm": [0, 6], "flatHeightMm": 4.0},
        {"id": "frame_mid_R", "kind": "hole", "body": "框架", "centerMm": [119.3, 94, 4],
         "axis": "x", "diameterMm": 5.0, "rangeMm": [0, 6]},
    ]
    res = body_probe.audit_fits(features, require_insertion=True)
    assert res["pairCount"] == 3, res
    by_key = {(p["holeId"], p["shaftId"]): p for p in res["pairs"]}
    for key in (("frame_lower_L", "slide_pin_L"), ("frame_lower_R", "slide_pin_R")):
        p = by_key[key]
        assert abs(p["radialClearanceMm"] - 0.2) <= 1e-6, p
        assert abs(p["diametralClearanceMm"] - 0.4) <= 1e-6, p
        assert abs(p["insertionMm"] - 3.5) <= 1e-6, p
        assert abs(p["holeBottomRemainMm"] - 1.5) <= 1e-6, p
        assert abs(p["ribInterferenceMm"] - 0.5) <= 1e-6, p
        assert p["status"] == "interference", p
        assert p["interferenceRegions"][0]["type"] == "shaft_max_diameter", p
    sup = by_key[("frame_mid_R", "support_pin")]
    assert abs(sup["radialClearanceMm"] - 0.2) <= 1e-6, sup
    assert abs(sup["flatClearanceMm"] - 0.5) <= 1e-6, sup
    assert abs(sup["insertionMm"] - 6.0) <= 1e-6, sup
    assert sup["status"] == "clearance", sup
    assert res["summary"]["interferencePairs"] == 2
    assert res["summary"]["clearancePairs"] == 1
    # 允许 0.5 过盈时转 allowed
    res2 = body_probe.audit_fits(features, allow_interference=True, max_interference_mm=0.5)
    assert res2["summary"]["allowedInterferencePairs"] == 2, res2["summary"]
    # op 包装
    op_res = ops_body_probe.fit_audit({"features": features})
    assert op_res["ok"] and op_res["pairCount"] == 3 and "单边间隙 0.2" in op_res["summaryText"], op_res
    print("  fit_audit OK")


def test_reverse_compare(tmp):
    a = make_box(os.path.join(tmp, "a.stl"), 0, 10, 0, 20, 0, 5)
    b = make_box(os.path.join(tmp, "b.stl"), 0, 10, 0, 20, 0, 5)
    c = make_box(os.path.join(tmp, "c.stl"), 0, 10.2, 0, 20, 0, 5)
    r1 = ops_body_probe.reverse_compare({
        "source": {"path": a}, "target": {"path": b},
        "sections": [{"id": "z2", "axis": "z", "valueMm": 2.0}],
        "features": [{"name": "hole_d", "source": 4.0, "target": 4.0}],
    })
    assert r1["passed"] is True and r1["verdict"] == "pass", r1
    assert any(c["name"] == "volume" for c in r1["checks"])
    assert any(c["name"] == "section:z2" for c in r1["checks"])
    r2 = ops_body_probe.reverse_compare({"source": {"path": a}, "target": {"path": c}})
    assert r2["passed"] is False and r2["verdict"] == "fail", r2
    failed_names = [c["name"] for c in r2["failedChecks"]]
    assert "volume" in failed_names or "bbox" in failed_names, failed_names
    # 纯快照形态（源 Body 清单条目 + 目标测量值）
    r3 = ops_body_probe.reverse_compare({
        "source": {"name": "框架", "volumeMm3": 8000, "bboxMm": [0, 0, 0, 100, 80, 8]},
        "target": {"name": "框架_重建", "volumeMm3": 7990, "bboxMinMm": [0, 0, 0],
                   "bboxMaxMm": [100.2, 80, 8]},
        "features": [{"name": "hole_dia", "source": 4.0, "target": 4.3, "tolMm": 0.1}],
    })
    assert r3["passed"] is False, r3
    assert [c["name"] for c in r3["failedChecks"]] == ["feature:hole_dia"], r3["failedChecks"]
    # 截面快照缺面积字段时不应抛 TypeError，应按 areaCheck=false 判失败并保留形状对比
    snap_s = {"volumeMm3": 100, "bboxMm": [0, 0, 0, 10, 10, 5],
              "sections": [{"id": "z2", "bboxUvMm": [0, 0, 10, 10]}]}
    snap_t = {"volumeMm3": 100, "bboxMm": [0, 0, 0, 10, 10, 5],
              "sections": [{"id": "z2", "bboxUvMm": [0, 0, 10, 10]}]}
    r4 = ops_body_probe.reverse_compare({
        "source": snap_s, "target": snap_t,
        "sections": [{"id": "z2", "axis": "z", "valueMm": 2.0}],
    })
    sec4 = next(c for c in r4["checks"] if c["name"] == "section:z2")
    assert r4["passed"] is False and sec4["areaCheck"] is False and sec4["shapeCheck"] is True, r4
    print("  reverse_compare OK")


def test_clearance_scan(tmp):
    a = make_box(os.path.join(tmp, "ca.stl"), 0, 10, 0, 10, 0, 10)
    b_far = make_box(os.path.join(tmp, "cb_far.stl"), 20, 30, 0, 10, 0, 10)
    b_touch = make_box(os.path.join(tmp, "cb_touch.stl"), 10, 20, 0, 10, 0, 10)
    b_over = make_box(os.path.join(tmp, "cb_over.stl"), 9, 19, 0, 10, 0, 10)
    r_far = ops_body_probe.clearance_scan({
        "parts": [{"name": "A", "path": a}, {"name": "B", "path": b_far}],
    })
    assert r_far["pairs"][0]["status"] == "clearance", r_far
    assert abs(r_far["minClearanceMm"] - 10.0) < 0.5, r_far
    r_touch = ops_body_probe.clearance_scan({
        "parts": [{"name": "A", "path": a}, {"name": "B", "path": b_touch}],
    })
    assert r_touch["pairs"][0]["status"] == "contact", r_touch
    r_over = ops_body_probe.clearance_scan({
        "parts": [{"name": "A", "path": a}, {"name": "B", "path": b_over}],
    })
    assert r_over["pairs"][0]["status"] == "unexpected_interference", r_over
    assert r_over["pairs"][0]["penetrates"] is True, r_over
    assert 0.5 <= r_over["pairs"][0]["penetrationApproxMm"] <= 1.5, r_over["pairs"][0]
    assert len(r_over["needsFilletZones"]) >= 1, r_over["needsFilletZones"]
    r_allow = ops_body_probe.clearance_scan({
        "parts": [{"name": "A", "path": a}, {"name": "B", "path": b_over}],
        "allowedInterference": [{"a": "A", "b": "B", "maxInterferenceMm": 1.5, "reason": "卡扣设计过盈"}],
    })
    assert r_allow["pairs"][0]["status"] == "allowed_interference", r_allow
    r_allow_low = ops_body_probe.clearance_scan({
        "parts": [{"name": "A", "path": a}, {"name": "B", "path": b_over}],
        "allowedInterference": [{"a": "A", "b": "B", "maxInterferenceMm": 0.5, "reason": "阈值不足"}],
    })
    assert r_allow_low["pairs"][0]["status"] == "unexpected_interference", r_allow_low

    # 旋转扫掠：A 在 x=5..15, y=-5..5；B 在 x=-3..3, y=6..12；绕 z 轴转 0→60°
    arm = make_box(os.path.join(tmp, "arm.stl"), 5, 15, -5, 5, 0, 4)
    blocker = make_box(os.path.join(tmp, "blocker.stl"), -3, 3, 6, 12, 0, 4)
    r_motion = ops_body_probe.clearance_scan({
        "parts": [{"name": "arm", "path": arm}, {"name": "blocker", "path": blocker}],
        "motions": [{
            "part": "arm", "against": ["blocker"], "axisPointMm": [0, 0, 0],
            "axis": "z", "startDeg": 0, "endDeg": 60, "stepDeg": 15,
        }],
    })
    sweep = r_motion["motionSweeps"][0]
    assert sweep["collides"] is True, sweep
    assert sweep["firstCollisionAngleDeg"] is not None and sweep["firstCollisionAngleDeg"] > 0, sweep
    assert sweep["collisionZones"], sweep
    assert sweep["stepCount"] == 5, sweep
    assert sweep["motionCollisionSamples"] == 256, sweep
    assert sweep["penetrationRangeMm"][1] > 0, sweep

    # 旋转扫掠复用 allowedInterference：设计过盈不再计入碰撞/倒圆区域
    r_motion_allow = ops_body_probe.clearance_scan({
        "parts": [{"name": "arm", "path": arm}, {"name": "blocker", "path": blocker}],
        "allowedInterference": [{"a": "arm", "b": "blocker", "maxInterferenceMm": 20.0,
                                 "reason": "设计允许"}],
        "motionCollisionSamples": 64,
        "motions": [{
            "part": "arm", "against": ["blocker"], "axisPointMm": [0, 0, 0],
            "axis": "z", "startDeg": 0, "endDeg": 60, "stepDeg": 15,
        }],
    })
    sweep_allow = r_motion_allow["motionSweeps"][0]
    assert sweep_allow["collides"] is False, sweep_allow
    assert sweep_allow["unexpectedCollisionCount"] == 0, sweep_allow
    assert sweep_allow["allowedCollisionCount"] > 0, sweep_allow
    assert sweep_allow["allowedCollisionAnglesDeg"], sweep_allow
    assert sweep_allow["collisionZones"] == [], sweep_allow
    assert sweep_allow["penetrationRangeMm"] == [0.0, 0.0], sweep_allow
    assert sweep_allow["allowedPenetrationRangeMm"][1] > 0, sweep_allow
    assert sweep_allow["motionCollisionSamples"] == 64, sweep_allow
    assert any(s["allowedCollisions"] > 0 for s in sweep_allow["steps"]), sweep_allow
    print("  clearance_scan OK (sweep first collision at %s°)" % sweep["firstCollisionAngleDeg"])


def main():
    print("T60 body_probe 离线回归：")
    test_manifest_and_isolate()
    test_fit_circle()
    test_fit_audit()
    with tempfile.TemporaryDirectory(prefix="sw_forge_t60_") as tmp:
        test_reverse_compare(tmp)
        test_clearance_scan(tmp)
    print("ALL OK")


if __name__ == "__main__":
    main()