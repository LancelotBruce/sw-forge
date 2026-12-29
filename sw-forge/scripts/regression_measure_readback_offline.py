# -*- coding: utf-8 -*-
"""离线回归：测量读数（包围盒 / 实体盒 / 草图长度 / 草图范围 / 角度）在无 SolidWorks 环境可判。

为什么有这条（2026-12-30）：建模链路绿通之后，测量这一域仍然是"只有网格那一侧有
回归（`regression_measure_p5`），COM 读数一侧全靠实机"。本脚本把 COM 读数链在替身
上跑起来，并把 `measure` op 里此前零覆盖的 `angle` 分支补上（p5 只测了 part/section/
gap/thickness/closest/distance）。

口径：
  · COM 侧验的是读数契约与单位（米 vs 毫米）、紧盒/包络的判定路径、孤草图判据；
    替身的 `ITransform` 用单位阵，只有**前视基准面**严格等于真实几何。
  · `angle` 侧是纯数值真值：垂直 90°、平行 0° + 垂距 5 mm、异面最短距离 5 mm。
"""

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
for _path in (CORE, HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import forge_server  # noqa: E402,F401
import forge_fakes as fakes  # noqa: E402
import ops_measure  # noqa: E402
import sw_feature  # noqa: E402
import sw_read  # noqa: E402
import sw_sketch  # noqa: E402

BOX = (0.0, 0.0, 0.0, 40.0, 20.0, 10.0)


def _rect_entities():
    return [
        {"type": "line", "from": [0, 0], "to": [40, 0]},
        {"type": "line", "from": [40, 0], "to": [40, 20]},
        {"type": "line", "from": [40, 20], "to": [0, 20]},
        {"type": "line", "from": [0, 20], "to": [0, 0]},
    ]


def _part(**kw):
    kw.setdefault("title", "MeasurePart")
    kw.setdefault("box_mm", BOX)
    return fakes.part_doc(**kw)


def _block():
    doc = _part()
    sk = sw_sketch.sketch(doc, on="front", entities=_rect_entities())
    sw_feature.extrude(doc, sketch_name=sk["name"], depth_mm=10)
    return doc


# ---------------------------------------------------------------- 包围盒
def test_part_box_mm_is_millimetres():
    doc = _block()
    box = sw_read.part_box_mm(doc)
    assert box["min_mm"] == [0.0, 0.0, 0.0], box
    assert box["max_mm"] == [40.0, 20.0, 10.0], box
    assert box["size_mm"] == [40.0, 20.0, 10.0], box
    # 真实 API：GetPartBox(True) 米、(False) 毫米 —— 读数层取的是毫米那条
    assert doc.calls.count("GetPartBox") >= 1


def test_solid_box_prefers_tight_extreme_points():
    doc = _block()
    box = sw_read.solid_box_mm(doc)
    assert box is not None, "有实体就该给出实体盒"
    assert box["source"] == "solid_bodies" and box["bodyCount"] == 1, box
    assert box["method"] == "extreme_points" and box["trust"] == "tight", box
    assert box["size_mm"] == [40.0, 20.0, 10.0], box
    assert box["envelopeInflated"] is False, box
    assert box["envelopeMm"]["size_mm"] == [40.0, 20.0, 10.0], box


def test_solid_box_none_without_solid_bodies():
    doc = _part(solid_bodies=0)
    assert sw_read.solid_box_mm(doc) is None


def test_body_box_and_extreme_point_are_metres():
    doc = _block()
    body = doc.GetBodies2(0, False)[0]
    raw = body.GetBodyBox()
    assert all(abs(v) < 1.0 for v in raw), raw          # 米：最大值 0.04，不是 40
    assert abs(raw[3] - 0.04) < 1e-12 and abs(raw[5] - 0.01) < 1e-12, raw
    ok, x, y, z = body.GetExtremePoint(1.0, 0.0, 0.0)
    assert ok is True and abs(x - 0.04) < 1e-12, (ok, x, y, z)
    ok2, x2, _y2, _z2 = body.GetExtremePoint(-1.0, 0.0, 0.0)
    assert ok2 is True and abs(x2) < 1e-12, (ok2, x2)


# ---------------------------------------------------------------- 草图读数
def test_sketch_lengths_total_perimeter():
    doc = _block()
    rows = sw_read.sketch_lengths(doc)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["name"] == "草图1" and row["segments"] == 4, row
    assert [d["len"] for d in row["segDetail"]] == [40.0, 20.0, 40.0, 20.0], row
    assert abs(row["length_mm"] - 120.0) < 1e-9, row


def test_sketch_bounds_reports_extent_on_front_plane():
    doc = _block()
    out = sw_read.sketch_bounds(doc)
    assert out["readable"] is True and out["count"] == 1, out
    row = out["sketches"][0]
    assert row["name"] == "草图1" and row["orphan"] is False, row
    assert row["min_mm"] == [0.0, 0.0, 0.0], row
    assert row["max_mm"] == [40.0, 20.0, 0.0], row
    assert row["size_mm"] == [40.0, 20.0, 0.0], row
    assert row["boundsSource"] == "sketch_geometry", row
    assert out["orphanSketches"] == [], out


def test_sketch_bounds_skips_geometry_when_asked():
    doc = _block()
    out = sw_read.sketch_bounds(doc, include_bounds=False)
    assert out["readable"] is True and out["count"] == 1, out
    row = out["sketches"][0]
    assert row["min_mm"] is None and row["boundsSource"] is None, row


def test_unconsumed_sketch_is_reported_as_orphan():
    doc = _block()
    sw_sketch.sketch(doc, on="front", entities=_rect_entities())  # 画了不拉伸
    out = sw_read.sketch_bounds(doc)
    assert out["count"] == 2, out
    flags = {row["name"]: row["orphan"] for row in out["sketches"]}
    assert flags == {"草图1": False, "草图2": True}, flags
    assert out["orphanSketches"] == ["草图2"], out


def test_consumed_sketch_is_linked_as_subfeature():
    doc = _block()
    ext = sw_read.find_feature(doc, "凸台-拉伸1")
    sub = ext.GetFirstSubFeature()
    assert sub is not None and sub.Name == "草图1", (sub and sub.Name)
    assert sub.GetNextSubFeature() is None


# ---------------------------------------------------------------- 角度（measure op）
def test_angle_perpendicular_lines():
    out = ops_measure.measure({
        "kind": "angle",
        "aOrigin": [0, 0, 0], "aDir": [1, 0, 0],
        "bOrigin": [10, 0, 0], "bDir": [0, 1, 0],
    })
    assert out["kind"] == "angle", out
    assert abs(out["angleDeg"] - 90.0) < 1e-6, out
    assert out["perpendicular"] is True and out["parallel"] is False, out
    assert abs(out["lineDistanceMm"]) < 1e-9, out   # 两条直线相交


def test_angle_parallel_lines_distance():
    out = ops_measure.measure({
        "kind": "angle",
        "aOrigin": [0, 0, 0], "aDir": [1, 0, 0],
        "bOrigin": [0, 5, 0], "bDir": [1, 0, 0],
    })
    assert out["parallel"] is True, out
    assert abs(out["acuteDeg"]) < 1e-9, out
    assert abs(out["lineDistanceMm"] - 5.0) < 1e-9, out


def test_angle_skew_lines_shortest_distance():
    out = ops_measure.measure({
        "kind": "angle",
        "aOrigin": [0, 0, 0], "aDir": [1, 0, 0],
        "bOrigin": [0, 5, 0], "bDir": [0, 0, 1],
    })
    assert abs(out["angleDeg"] - 90.0) < 1e-6, out
    assert abs(out["lineDistanceMm"] - 5.0) < 1e-9, out


def test_angle_points_form_matches_direction_form():
    by_points = ops_measure.measure({
        "kind": "angle",
        "aPoints": [[0, 0, 0], [2, 0, 0]],
        "bPoints": [[0, 0, 0], [0, 0, 3]],
    })
    by_dirs = ops_measure.measure({
        "kind": "angle",
        "aOrigin": [0, 0, 0], "aDir": [1, 0, 0],
        "bOrigin": [0, 0, 0], "bDir": [0, 0, 1],
    })
    assert by_points["aSource"] == "aPoints", by_points
    assert abs(by_points["angleDeg"] - by_dirs["angleDeg"]) < 1e-9
    assert by_points["aDir"] == by_dirs["aDir"] == [1.0, 0.0, 0.0], (by_points, by_dirs)


def test_angle_single_direction_is_flaged_as_anchored():
    out = ops_measure.measure({"kind": "angle", "aDir": [1, 0, 0], "bDir": [0, 1, 0]})
    assert out["anchoredAtOrigin"] is True, out
    joined = " ".join(out["warnings"])
    assert "锚在原点" in joined, out


def test_angle_rejects_degenerate_input():
    for args in ({"kind": "angle", "aDir": [0, 0, 0], "bDir": [0, 1, 0]},
                 {"kind": "angle", "aPoints": [[1, 1, 1], [1, 1, 1]], "bDir": [0, 1, 0]}):
        try:
            ops_measure.measure(args)
        except Exception as exc:  # noqa: BLE001
            assert "重合" in str(exc) or "非零" in str(exc), str(exc)
        else:
            raise AssertionError("零向量/重合点必须报错：%r" % (args,))


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()
