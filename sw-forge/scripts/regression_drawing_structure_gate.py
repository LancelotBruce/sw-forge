# -*- coding: utf-8 -*-
"""离线回归：工程图结构数值门（快照 + 跨版本 diff）在无 SolidWorks 时可判。

为什么有这条（2026-12-30）：出图域此前零离线覆盖，`drawing_review` 只管"这一张图
本身对不对"，管不了"这次出图跟上次比有没有漂"。本脚本验的是那道门本身：
位移毫米容差、比例严格相等、尺寸数值容差、视图/尺寸增删配对、无名尺寸的回落配对、
以及"从 `build_report` 结果直接取快照"这条线的连通性。

口径：
  · 全部是纯数值真值，不需要替身、不需要 pywin32；
  · 位移容差默认 1.0 mm，判定用 `>`（正好 1.0 mm 不报），与参考实现的默认阈值同义；
  · 比例用严格相等（eps 1e-6），尺寸数值 eps 1e-6 mm。
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
DRAWING = os.path.join(ROOT, "packages", "drawing", "py")
for _path in (DRAWING, CORE, HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import drawing_review  # noqa: E402
import drawing_structure_diff as ds  # noqa: E402


def _views():
    return [
        {"name": "前视", "typeName": "section", "kind": "model",
         "positionMm": [100.0, 80.0, 0.0], "outlineMm": [60.0, 40.0, 140.0, 120.0],
         "scale": 0.5, "dimCount": 4, "annotationCount": 1},
        {"name": "俯视", "typeName": "projected", "kind": "model",
         "positionMm": [100.0, 180.0, 0.0], "outlineMm": [60.0, 160.0, 140.0, 200.0],
         "scale": 0.5, "dimCount": 3, "annotationCount": 0},
    ]


def _dims():
    return [
        {"name": "D1@草图1", "view": "前视", "valueMm": 40.0, "dimType": "linear", "textMm": 40.0},
        {"name": "", "view": "俯视", "valueMm": 12.5, "dimType": "linear", "textMm": 12.5},
    ]


def _snap(views=None, dims=None, sheet=None, label=""):
    return ds.snapshot(views=_views() if views is None else views,
                       dims=_dims() if dims is None else dims,
                       sheet=sheet if sheet is not None else
                       {"name": "图纸1", "sizeMm": [420.0, 297.0], "scale": 0.5},
                       label=label)


def test_identical_snapshots_pass():
    out = ds.diff_snapshots(_snap(), _snap())
    assert out["ok"] is True, out
    assert out["summary"].startswith("结构一致"), out["summary"]
    assert out["counts"]["viewsMoved"] == 0


def test_view_order_does_not_matter():
    flipped = list(reversed(_views()))
    out = ds.diff_snapshots(_snap(), _snap(views=flipped))
    assert out["ok"] is True, out


def test_view_moved_beyond_tolerance_is_caught():
    views = _views()
    views[0]["positionMm"] = [101.5, 80.0, 0.0]
    out = ds.diff_snapshots(_snap(), _snap(views=views))
    assert out["ok"] is False, out
    assert out["counts"]["viewsMoved"] == 1, out["counts"]
    entry = out["views"]["moved"][0]
    assert entry["name"] == "前视" and entry["dx"] == 1.5 and entry["dy"] == 0.0, entry


def test_view_moved_within_tolerance_is_allowed():
    views = _views()
    views[0]["positionMm"] = [100.4, 79.6, 0.0]
    out = ds.diff_snapshots(_snap(), _snap(views=views))
    assert out["ok"] is True, out["counts"]


def test_exact_tolerance_boundary_is_not_reported():
    views = _views()
    views[0]["positionMm"] = [101.0, 80.0, 0.0]
    out = ds.diff_snapshots(_snap(), _snap(views=views))
    assert out["ok"] is True, out["counts"]


def test_view_rescale_is_caught():
    views = _views()
    views[1]["scale"] = 0.25
    out = ds.diff_snapshots(_snap(), _snap(views=views))
    assert out["ok"] is False, out
    assert out["counts"]["viewsRescaled"] == 1, out["counts"]
    assert out["views"]["rescaled"][0]["before"] == 0.5


def test_view_added_and_removed_are_paired_by_name():
    views = _views()
    views[1] = dict(views[1], name="右视")
    out = ds.diff_snapshots(_snap(), _snap(views=views))
    assert out["views"]["added"] == ["右视"], out["views"]
    assert out["views"]["removed"] == ["俯视"], out["views"]


def test_dim_value_change_is_caught():
    dims = _dims()
    dims[0]["valueMm"] = 41.0
    out = ds.diff_snapshots(_snap(), _snap(dims=dims))
    assert out["ok"] is False, out
    entry = out["dims"]["valueChanged"][0]
    assert entry["name"] == "D1@草图1" and entry["deltaMm"] == 1.0, entry


def test_nameless_dim_falls_back_to_value_key():
    dims = _dims()
    dims[1]["valueMm"] = 13.0
    out = ds.diff_snapshots(_snap(), _snap(dims=dims))
    # 无名尺寸改了数值 → 旧键消失、新键出现，按增删报，不按数值变化报
    assert out["dims"]["valueChanged"] == [], out["dims"]
    assert out["counts"]["dimsAdded"] == 1 and out["counts"]["dimsRemoved"] == 1, out["counts"]


def test_sheet_scale_and_size_change():
    out = ds.diff_snapshots(_snap(), _snap(sheet={"name": "图纸1", "sizeMm": [297.0, 210.0],
                                                "scale": 0.25}))
    assert set(out["sheet"]) == {"scale", "sizeMm"}, out["sheet"]
    assert out["counts"]["sheetChanged"] == 2


def test_view_dim_count_change():
    views = _views()
    views[1]["dimCount"] = 5
    out = ds.diff_snapshots(_snap(), _snap(views=views))
    assert out["counts"]["viewDimCountChanged"] == 1, out["counts"]
    assert out["views"]["dimCountChanged"][0]["after"] == 5


def test_snapshot_from_report_connects():
    report = drawing_review.build_report(
        sheet={"name": "图纸1", "sizeMm": [420.0, 297.0], "scale": 0.5},
        views=_views(),
        dims=_dims(),
    )
    snap = ds.snapshot_from_report(report, dims=_dims(), label="基线")
    assert snap["schema"] == ds.SNAPSHOT_SCHEMA
    assert [v["name"] for v in snap["views"]] == ["前视", "俯视"], snap["views"]
    assert snap["sheet"]["sizeMm"] == [420.0, 297.0], snap["sheet"]
    assert len(snap["dims"]) == 2
    out = ds.diff_snapshots(snap, _snap(label="复跑"))
    assert out["ok"] is True, out["counts"]


def test_summary_lists_each_changed_class():
    views = _views()
    views[0]["positionMm"] = [105.0, 80.0, 0.0]
    views[0]["scale"] = 0.4
    dims = _dims()
    dims[0]["valueMm"] = 42.0
    out = ds.diff_snapshots(_snap(), _snap(views=views, dims=dims))
    text = out["summary"]
    for token in ("视图位移", "视图比例变化", "尺寸数值变化"):
        assert token in text, text


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()
