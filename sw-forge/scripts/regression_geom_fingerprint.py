# -*- coding: utf-8 -*-
"""T13 离线回归：空间几何指纹内核（纯计算，不连 SolidWorks）。

运行：
  python scripts/regression_geom_fingerprint.py

覆盖：
  - 规范化 JSON / 24 位稳定 hash（键顺序、浮点噪声、-0.0）
  - 形状指纹与刚体位姿、面/边枚举顺序解耦
  - 拓扑/尺寸/体积变化可区分
  - 位姿差与指纹 diff
  - 一对一容错匹配：门槛、增删、参数变化、对称歧义、非贪心指派
  - SW Transform2 矩阵转 Frame
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import geom_fingerprint as gf  # noqa: E402


def _near(a, b, tol=1e-6):
    return abs(float(a) - float(b)) <= tol


def _sample_facts():
    return {
        "volume_mm3": 1234.5,
        "surface_area_mm2": 678.9,
        "body_count": 1,
        "bbox": {"size_mm": [40.0, 20.0, 10.0]},
        "feature_count": 5,
        "last_feature": "凸台-拉伸1",
        "faces": [
            {"kind": "plane", "area_mm2": 800.0, "center_mm": [20, 10, 10],
             "normal": [0, 0, 1], "feature": "上视面"},
            {"kind": "cylinder", "area_mm2": 62.8, "radius_mm": 2.0,
             "center_mm": [5, 5, 0], "axis": [0, 0, 1]},
            {"kind": "cone", "area_mm2": 40.0, "radius_mm": 3.0,
             "half_angle_deg": 30.0, "center_mm": [10, 10, 0],
             "axis": [0, 0, 1]},
        ],
        "edges": [
            {"kind": "line", "length_mm": 40.0, "center_mm": [20, 0, 0]},
            {"kind": "circle", "length_mm": 12.56637, "radius_mm": 2.0,
             "center_mm": [5, 5, 0]},
        ],
    }


def _pose(origin=(0, 0, 0), u=(1, 0, 0), v=(0, 1, 0), n=(0, 0, 1)):
    return {"origin_mm": list(origin), "u": list(u), "v": list(v), "n": list(n)}


def test_canonical_hash_stable():
    a = gf.stable_hash({"b": [0.0, 2.0], "a": 1.0000001})
    b = gf.stable_hash({"a": 1.0, "b": [-0.0, 2.0000001]})
    assert a == b and len(a) == gf.HASH_LEN
    assert "1.0" in gf.canonical_json({"x": 1.0000001, "y": -0.0})
    assert '"y":0.0' in gf.canonical_json({"x": 1, "y": -0.0})


def test_shape_invariant_to_pose_and_order():
    base_facts = _sample_facts()
    base = gf.build_fingerprint(base_facts, pose=_pose())

    moved_facts = _sample_facts()
    moved_facts["volume_mm3"] = 1234.5000001
    moved_facts["surface_area_mm2"] = 678.9000001
    # 所有面/边整体换个位置、朝向，并反序；体积/面积只带浮点噪声
    moved_facts["faces"] = [
        {"kind": "cone", "area_mm2": 40.0, "radius_mm": 3.0,
         "half_angle_deg": 30.0, "center_mm": [14, -7, 3],
         "axis": [1, 0, 0]},
        {"kind": "cylinder", "area_mm2": 62.8, "radius_mm": 2.0,
         "center_mm": [9, -2, 3], "axis": [1, 0, 0]},
        {"kind": "plane", "area_mm2": 800.0, "center_mm": [24, -5, 13],
         "normal": [1, 0, 0]},
    ]
    moved_facts["edges"] = list(reversed(moved_facts["edges"]))
    moved_pose = _pose(origin=(5, 0, 2), u=(0, 1, 0), v=(-1, 0, 0), n=(0, 0, 1))
    moved = gf.build_fingerprint(moved_facts, pose=moved_pose)

    assert base["shapeHash"] == moved["shapeHash"]
    assert base["topologyHash"] == moved["topologyHash"]
    assert base["metricsHash"] == moved["metricsHash"]
    assert base["poseHash"] != moved["poseHash"]
    assert base["hasPose"] is True and moved["hasPose"] is True
    assert base["envelope"]["bboxSizeSortedMm"] == [40.0, 20.0, 10.0]


def test_geometry_change_detection():
    base = gf.build_fingerprint(_sample_facts())

    radius_changed = _sample_facts()
    radius_changed["faces"][1]["radius_mm"] = 5.5
    r = gf.build_fingerprint(radius_changed)
    assert r["shapeHash"] != base["shapeHash"]
    assert r["topologyHash"] != base["topologyHash"]
    assert r["metricsHash"] == base["metricsHash"]

    volume_changed = _sample_facts()
    volume_changed["volume_mm3"] += 100.0
    v = gf.build_fingerprint(volume_changed)
    assert v["shapeHash"] != base["shapeHash"]
    assert v["metricsHash"] != base["metricsHash"]
    assert v["topologyHash"] == base["topologyHash"]

    face_removed = _sample_facts()
    face_removed["faces"].pop()
    f = gf.build_fingerprint(face_removed)
    assert f["topologyHash"] != base["topologyHash"]
    assert f["metrics"]["face_count"] == 2


def test_diff_and_pose_delta():
    before = gf.build_fingerprint(_sample_facts(), pose=_pose())
    after_facts = _sample_facts()
    after_facts["volume_mm3"] += 100.0
    after_facts["surface_area_mm2"] += 10.0
    after_facts["bbox"] = {"size_mm": [42.0, 20.0, 10.0]}
    after_pose = _pose(origin=(3, 4, 0), u=(0, 1, 0), v=(-1, 0, 0), n=(0, 0, 1))
    after = gf.build_fingerprint(after_facts, pose=after_pose)

    diff = gf.diff_fingerprints(before, after)
    assert diff["changed"] is True
    assert diff["shapeChanged"] is True
    assert diff["metricsChanged"] is True
    assert diff["topologyChanged"] is False
    assert diff["poseChanged"] is True
    assert _near(diff["deltas"]["volume_mm3"], 100.0)
    assert _near(diff["deltas"]["surface_area_mm2"], 10.0)
    assert diff["deltas"]["bboxSizeSortedMm"] == [2.0, 0.0, 0.0]
    pd = diff["poseDelta"]
    assert _near(pd["translationMm"], 5.0)
    assert _near(pd["maxAxisAngleDeg"], 90.0)


def test_pose_transform16():
    mat = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.01, 0.02, 0.03, 1, 0, 0, 0]
    pose = gf.normalize_pose({"transform16": mat}, transform_kind="transform2")
    assert pose["origin_mm"] == [10.0, 20.0, 30.0]
    assert pose["u"] == [1.0, 0.0, 0.0]

    fp = gf.build_fingerprint(_sample_facts(), transform_kind="transform2")
    # facts 里没有 pose/transform 时不应伪造位姿
    assert fp["pose"] is None and fp["poseHash"] is None and fp["hasPose"] is False


def test_match_one_to_one_non_greedy():
    # 贪心陷阱：B->X 距离 0.4 最近，但会让 A 无匹配；最优是 A->X + B->Y。
    old = [
        {"id": "A", "kind": "cylinder", "center_mm": [0, 0, 0],
         "radius_mm": 2.0, "area_mm2": 20.0},
        {"id": "B", "kind": "cylinder", "center_mm": [1, 0, 0],
         "radius_mm": 2.0, "area_mm2": 20.0},
    ]
    new = [
        {"id": "X", "kind": "cylinder", "center_mm": [0.6, 0, 0],
         "radius_mm": 2.0, "area_mm2": 20.0},
        {"id": "Y", "kind": "cylinder", "center_mm": [1.4, 0, 0],
         "radius_mm": 2.0, "area_mm2": 20.0},
    ]
    out = gf.match_entities(old, new, max_distance_mm=0.7)
    pairs = {m["oldId"]: m["newId"] for m in out["matched"]}
    assert pairs == {"A": "X", "B": "Y"}
    assert out["unmatchedOld"] == [] and out["unmatchedNew"] == []
    assert out["hasAmbiguity"] is False


def test_match_unique_gate_and_changes():
    old = [
        {"id": "h1", "kind": "cylinder", "center_mm": [0, 0, 0],
         "axis": [0, 0, 1], "radius_mm": 2.0, "area_mm2": 31.4},
        {"id": "h2", "kind": "cylinder", "center_mm": [10, 0, 0],
         "axis": [0, 0, 1], "radius_mm": 2.0, "area_mm2": 31.4},
    ]
    new = [
        {"id": "n1", "kind": "cylinder", "center_mm": [0.05, 0, 0],
         "axis": [0, 0, 1], "radius_mm": 2.1, "area_mm2": 31.4},
        {"id": "n2", "kind": "cylinder", "center_mm": [10.05, 0, 0],
         "axis": [0, 0, 1], "radius_mm": 2.1, "area_mm2": 31.4},
        {"id": "n3", "kind": "cylinder", "center_mm": [20, 0, 0],
         "axis": [0, 0, 1], "radius_mm": 2.0, "area_mm2": 31.4},
    ]
    out = gf.match_entities(old, new, max_distance_mm=0.5, max_radius_mm=0.5)
    assert {m["oldId"]: m["newId"] for m in out["matched"]} == {"h1": "n1", "h2": "n2"}
    assert out["unmatchedNew"] == ["n3"]
    assert out["hasAmbiguity"] is False
    for m in out["matched"]:
        assert _near(m["distance_mm"], 0.05)
        assert _near(m["radiusDeltaMm"], 0.1)

    # 半径变化超过门槛：宁可不配，也不能硬配
    far_radius = [dict(new[0], radius_mm=3.0, area_mm2=31.4)]
    out2 = gf.match_entities([old[0]], far_radius, max_radius_mm=0.5)
    assert out2["matched"] == []
    assert out2["unmatchedOld"] == ["h1"] and out2["unmatchedNew"] == ["n1"]

    # 位置超门槛 / 类型不同同样不配
    out3 = gf.match_entities(
        [dict(old[0], center_mm=[0, 0, 0])],
        [dict(new[0], center_mm=[0.8, 0, 0])],
        max_distance_mm=0.5,
    )
    assert out3["matched"] == []
    out4 = gf.match_entities([old[0]], [dict(new[0], kind="plane")])
    assert out4["matched"] == []


def test_match_symmetric_ambiguity():
    old = [{"id": "hole", "kind": "cylinder", "center_mm": [0, 0, 0],
            "radius_mm": 2.0, "area_mm2": 12.5}]
    new = [
        {"id": "c1", "kind": "cylinder", "center_mm": [0.1, 0, 0],
         "radius_mm": 2.0, "area_mm2": 12.5},
        {"id": "c2", "kind": "cylinder", "center_mm": [-0.1, 0, 0],
         "radius_mm": 2.0, "area_mm2": 12.5},
    ]
    out = gf.match_entities(old, new, max_distance_mm=0.5, ambiguity_margin_mm=0.1)
    assert out["counts"]["matched"] == 1
    assert out["hasAmbiguity"] is True
    assert len(out["ambiguous"]) == 1
    rec = out["ambiguous"][0]
    assert rec["oldId"] == "hole"
    assert rec["alternativeId"] in ("c1", "c2")
    assert rec["alternativeId"] != rec["matchedId"]
    assert _near(rec["scoreMarginMm"], 0.0)

    # 两个候选都超差时全部不配
    none_out = gf.match_entities(old, [
        {"id": "x1", "kind": "cylinder", "center_mm": [2, 0, 0],
         "radius_mm": 2.0},
        {"id": "x2", "kind": "cylinder", "center_mm": [-2, 0, 0],
         "radius_mm": 2.0},
    ], max_distance_mm=0.5)
    assert none_out["matched"] == [] and none_out["unmatchedOld"] == ["hole"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_geom_fingerprint")