# -*- coding: utf-8 -*-
"""T25 离线回归：尺寸公差/配合标注（不碰 SolidWorks、不连桥）。

覆盖：
  1. 请求归一化：对称 / 双向 / 极限 / 配合（含 H7/g6 简写）/ 基本 / 清除 / 非法入参
  2. GB/T 1800.2 查表与间隙范围（H7/g6 @ Ø30）
  3. sw_com.drawing_tolerance 用假 COM 对象走通：写入→回读、清除、失败回滚、回读不一致回滚

用法：
    D:\\Python\\python.exe scripts\\regression_tolerance_t25.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "drawing" / "py"))
sys.path.insert(0, str(ROOT / "packages" / "core" / "py"))

import tolerance_spec as ts  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, msg_part, exc_type=ValueError):
    try:
        fn()
    except exc_type as exc:
        expect(msg_part in str(exc), "异常文案应含 %r，实际 %r" % (msg_part, str(exc)))
        return
    raise AssertionError("应抛 %s（含 %r），但没有抛" % (exc_type.__name__, msg_part))


# ---------------------------------------------------------------- 假 COM 对象
class FakeTol:
    def __init__(self, dim):
        self.dim = dim
        self.Type = 0
        self.FitType = 0
        self._min = 0.0
        self._max = 0.0
        self._hole = ""
        self._shaft = ""
        self.refuse_fit = False
        self.corrupt_values = False

    def GetMinValue(self):
        return self._min

    def GetMaxValue(self):
        return self._max

    def SetValues2(self, min_value, max_value, which, config_names):
        if self.corrupt_values:
            self._min, self._max = min_value + 0.001, max_value + 0.001
            self.corrupt_values = False  # 只坏第一次写入，方便验证回滚真的写回原值
        else:
            self._min, self._max = float(min_value), float(max_value)
        return True

    def SetValues(self, min_value, max_value):
        return self.SetValues2(min_value, max_value, 1, "")

    def GetHoleFitValue(self):
        return self._hole

    def GetShaftFitValue(self):
        return self._shaft

    def SetFitValues(self, hole, shaft):
        if self.refuse_fit:
            return False
        self._hole, self._shaft = str(hole), str(shaft)
        return True


class FakeDim:
    def __init__(self, name="D1@工程图视图1", value_mm=30.0):
        self.FullName = name
        self.SystemValue = value_mm / 1000.0
        self.Tolerance = FakeTol(self)

    def GetType(self):
        return 6  # swDiameterDimension


class FakeDD:
    def __init__(self, dim):
        self._dim = dim

    def GetDimension2(self, index):
        return self._dim if index == 0 else None


class FakeDrw:
    def __init__(self, dim):
        self.redraws = 0
        self._dim = dim

    def GraphicsRedraw2(self):
        self.redraws += 1


def make_drawing():
    dim = FakeDim()
    drw = FakeDrw(dim)
    rec = {"name": dim.FullName, "view": "工程图视图1", "valueMm": 30.0,
           "dd": FakeDD(dim)}
    return drw, dim, [rec]


def with_fake(recs, fn):
    """临时替换 _doc_type / _dwg_dim_collect，避免碰任何真实 COM。"""
    orig_doc_type = sw_com._doc_type
    orig_collect = sw_com._dwg_dim_collect
    sw_com._doc_type = lambda _d: sw_com.SW_DOC_DRAWING
    sw_com._dwg_dim_collect = lambda *a, **kw: recs
    try:
        return fn()
    finally:
        sw_com._doc_type = orig_doc_type
        sw_com._dwg_dim_collect = orig_collect


# ---------------------------------------------------------------- 归一化
def test_normalize():
    spec = ts.normalize_request({"name": "D1@图纸1", "kind": "symmetric", "value": 0.05})
    expect(spec["tolType"] == 4 and spec["minMm"] == -0.05 and spec["maxMm"] == 0.05,
           "对称公差应转 ±value：%s" % spec)

    spec = ts.normalize_request({"name": "D1@图纸1", "kind": "bilateral",
                                 "upper": 0.05, "lower": -0.02})
    expect(spec["tolType"] == 2 and spec["maxMm"] == 0.05 and spec["minMm"] == -0.02,
           "双向公差上下偏差应保留：%s" % spec)

    spec = ts.normalize_request({"name": "D1@图纸1", "kind": "limit",
                                 "upper": 0.0, "lower": -0.03})
    expect(spec["tolType"] == 3 and spec["maxMm"] == 0.0 and spec["minMm"] == -0.03,
           "极限公差应转 type=3：%s" % spec)

    spec = ts.normalize_request({"name": "D1@图纸1", "kind": "fit", "fit": "Φ30H7/g6"})
    expect(spec["tolType"] == 8 and spec["hole"] == "H7" and spec["shaft"] == "g6",
           "配合简写应拆出 H7/g6：%s" % spec)

    spec = ts.normalize_request({"name": "D1@图纸1", "kind": "fit", "hole": "H7",
                                 "shaft": "g6", "fitMode": "symbolOnly"})
    expect(spec["tolType"] == 7 and spec["fitMode"] == "symbolOnly",
           "仅代号配合应为 type=7（swTolFIT）：%s" % spec)

    spec = ts.normalize_request({"name": "D1@图纸1", "kind": "basic"})
    expect(spec["tolType"] == 1, "basic 应为 type=1")

    spec = ts.normalize_request({"name": "D1@图纸1", "action": "clear"})
    expect(spec["action"] == "clear" and spec["tolType"] == 0, "clear 应为 type=0")

    expect_raises(lambda: ts.normalize_request({"kind": "symmetric", "value": 0.1}),
                  "name")
    expect_raises(lambda: ts.normalize_request({"name": "D1", "kind": "symmetric",
                                                "value": -0.1}), "不能为负")
    expect_raises(lambda: ts.normalize_request({"name": "D1", "kind": "bilateral",
                                                "upper": -0.02, "lower": 0.05}),
                  "下偏差不能大于上偏差")
    expect_raises(lambda: ts.normalize_request({"name": "D1", "kind": "fit",
                                                "fit": "H7g6"}), "孔/轴")
    expect_raises(lambda: ts.normalize_request({"name": "D1", "kind": "fit",
                                                "hole": "H7", "shaft": "g6",
                                                "nominalMm": 0}), "必须 > 0")


def test_single_hole():
    """P0：单孔 H8 入口，按 GB 表转等效双边偏差。"""
    spec = ts.normalize_request({"name": "D1", "fitOnly": "H8", "nominalMm": 30})
    expect(spec["kind"] == "bilateral" and spec["tolType"] == 2
           and spec["minMm"] == 0.0 and spec["maxMm"] == 0.033
           and spec["singleZone"] == "H8" and spec["equivalent"] == "bilateral",
           "fitOnly H8@30 应转 +0.033/0 双边：%s" % spec)
    spec2 = ts.normalize_request({"name": "D1", "hole": "H8", "nominalMm": 50})
    expect(spec2["maxMm"] == 0.039, "hole H8@50 应取 39 µm：%s" % spec2)
    spec3 = ts.normalize_request({"name": "D1", "kind": "fit_only",
                                  "fit": "H8", "nominalMm": 145})
    expect(spec3["maxMm"] == 0.063, "fit H8@145 应取 63 µm：%s" % spec3)
    gb = spec3["gbEquivalent"]
    expect(gb["zone"] == "H8" and gb["upper_mm"] == 0.063
           and gb["lower_mm"] == 0.0, "回包应带 GB 等效值：%s" % gb)
    spec4 = ts.normalize_request({"name": "D1", "fit": "H8", "nominalMm": 40})
    expect(spec4["singleZone"] == "H8" and spec4["maxMm"] == 0.039,
           "不带 kind 的 fit=H8 也应走单孔等效：%s" % spec4)
    expect_raises(lambda: ts.normalize_request({"name": "D1", "fitOnly": "H8"}),
                  "nominalMm")
    expect_raises(lambda: ts.normalize_request({"name": "D1", "fitOnly": "H99",
                                                "nominalMm": 30}), "查表失败")
    # 单孔等效实际走双边写入并可强制回读
    drw, dim, recs = make_drawing()

    def run():
        spec = ts.normalize_request({"name": dim.FullName, "fitOnly": "H8",
                                     "nominalMm": 30})
        r = sw_com.drawing_tolerance(drw, "set", dim.FullName, spec)
        expect(r["after"]["type"] == 2 and r["after"]["maxMm"] == 0.033
               and r["after"]["minMm"] == 0.0 and r["readbackVerified"],
               "单孔 H8 等效写入回读不对：%s" % r)

    with_fake(recs, run)


# ---------------------------------------------------------------- GB 查表
def test_gb_lookup():
    gb = ts.resolve_fit_gb("H7", "g6", 30.0)
    expect(gb["status"] == "ok", "H7/g6 @30 应在表内：%s" % gb)
    expect(gb["hole"]["upper_mm"] == 0.021 and gb["hole"]["lower_mm"] == 0.0,
           "Ø30H7 应为 +0.021/0")
    expect(gb["shaft"]["upper_mm"] == -0.007 and gb["shaft"]["lower_mm"] == -0.02,
           "Ø30g6 应为 -0.007/-0.020")
    expect(gb["fitClass"] == "clearance", "H7/g6 应为间隙配合")
    expect(gb["clearanceMinMm"] == 0.007 and gb["clearanceMaxMm"] == 0.041,
           "间隙范围应为 +0.007~+0.041：%s" % gb)

    expect(ts.resolve_fit_gb("H7", "g6", None)["status"] == "NO_NOMINAL",
           "没名义尺寸应报 NO_NOMINAL")
    expect(ts.resolve_fit_gb("H20", "g6", 30)["status"] == "NOT_IN_TABLE",
           "表外公差带应报 NOT_IN_TABLE")
    expect(ts.resolve_fit_gb("H7", "g6", 500)["status"] == "NOT_IN_TABLE",
           "超出 315 mm 应报 NOT_IN_TABLE")


# ---------------------------------------------------------------- 写入/回读
def test_set_get_clear():
    drw, dim, recs = make_drawing()

    def run():
        # 对称 ±0.05
        spec = ts.normalize_request({"name": dim.FullName, "kind": "symmetric", "value": 0.05})
        r = sw_com.drawing_tolerance(drw, "set", dim.FullName, spec)
        expect(r["ok"] and r["readbackVerified"], "对称公差应写读通过：%s" % r)
        expect(r["after"]["type"] == 4 and r["after"]["minMm"] == -0.05
               and r["after"]["maxMm"] == 0.05, "对称回读不对：%s" % r["after"])

        # 读取
        g = sw_com.drawing_tolerance(drw, "get", dim.FullName)
        expect(g["ok"] and g["tolerance"]["typeName"] == "symmetric",
               "get 应回读对称公差：%s" % g)

        # 双向 +0.05/-0.02
        spec = ts.normalize_request({"name": dim.FullName, "kind": "bilateral",
                                     "upper": 0.05, "lower": -0.02})
        r = sw_com.drawing_tolerance(drw, "set", dim.FullName, spec)
        expect(r["after"]["type"] == 2 and r["after"]["maxMm"] == 0.05
               and r["after"]["minMm"] == -0.02, "双向回读不对：%s" % r["after"])

        # 极限 0/-0.03
        spec = ts.normalize_request({"name": dim.FullName, "kind": "limit",
                                     "upper": 0.0, "lower": -0.03})
        r = sw_com.drawing_tolerance(drw, "set", dim.FullName, spec)
        expect(r["after"]["type"] == 3 and r["after"]["maxMm"] == 0.0
               and r["after"]["minMm"] == -0.03, "极限回读不对：%s" % r["after"])

        # 配合 H7/g6（带偏差值）+ 仅代号
        spec = ts.normalize_request({"name": dim.FullName, "kind": "fit", "fit": "H7/g6"})
        r = sw_com.drawing_tolerance(drw, "set", dim.FullName, spec)
        expect(r["after"]["type"] == 8 and r["after"]["fit"] == "H7/g6",
               "配合回读不对：%s" % r["after"])
        spec = ts.normalize_request({"name": dim.FullName, "kind": "fit", "hole": "H7",
                                     "shaft": "g6", "fitMode": "symbolOnly"})
        r = sw_com.drawing_tolerance(drw, "set", dim.FullName, spec)
        expect(r["after"]["type"] == 7 and r["after"]["fit"] == "H7/g6",
               "仅代号配合回读不对：%s" % r["after"])
        g = sw_com.drawing_tolerance(drw, "get", dim.FullName)
        expect(g["tolerance"]["type"] == 7 and g["tolerance"]["hole"] == "H7",
               "get 配合应回读孔/轴：%s" % g)

        # 基本 / 清除
        r = sw_com.drawing_tolerance(drw, "set", dim.FullName,
                                     ts.normalize_request({"name": dim.FullName, "kind": "basic"}))
        expect(r["after"]["type"] == 1, "basic 回读不对：%s" % r["after"])
        r = sw_com.drawing_tolerance(drw, "clear", dim.FullName)
        expect(r["after"]["type"] == 0 and r["after"]["typeName"] == "none",
               "clear 后应为无公差：%s" % r["after"])
        expect(drw.redraws >= 6, "每次写入后都应重绘")

    with_fake(recs, run)


def test_set_failed_rollback():
    drw, dim, recs = make_drawing()

    def run():
        spec = ts.normalize_request({"name": dim.FullName, "kind": "symmetric", "value": 0.05})
        sw_com.drawing_tolerance(drw, "set", dim.FullName, spec)
        dim.Tolerance.refuse_fit = True
        fit_spec = ts.normalize_request({"name": dim.FullName, "kind": "fit", "fit": "H7/g6"})
        expect_raises(
            lambda: sw_com.drawing_tolerance(drw, "set", dim.FullName, fit_spec),
            "TOL_SET_FAILED", sw_com.SwError)
        st = sw_com.drawing_tolerance(drw, "get", dim.FullName)["tolerance"]
        expect(st["type"] == 4 and st["minMm"] == -0.05 and st["maxMm"] == 0.05,
               "写入失败后应恢复原对称公差：%s" % st)

    with_fake(recs, run)


def test_readback_mismatch_rollback():
    drw, dim, recs = make_drawing()

    def run():
        spec = ts.normalize_request({"name": dim.FullName, "kind": "bilateral",
                                     "upper": 0.05, "lower": -0.02})
        sw_com.drawing_tolerance(drw, "set", dim.FullName, spec)
        dim.Tolerance.corrupt_values = True
        sym = ts.normalize_request({"name": dim.FullName, "kind": "symmetric", "value": 0.1})
        expect_raises(
            lambda: sw_com.drawing_tolerance(drw, "set", dim.FullName, sym),
            "TOL_READBACK_MISMATCH", sw_com.SwError)
        st = sw_com.drawing_tolerance(drw, "get", dim.FullName)["tolerance"]
        expect(st["type"] == 2 and st["maxMm"] == 0.05 and st["minMm"] == -0.02,
               "回读不一致后应恢复原双向公差：%s" % st)

    with_fake(recs, run)


def test_missing_dim():
    drw, dim, recs = make_drawing()

    def run():
        expect_raises(
            lambda: sw_com.drawing_tolerance(drw, "get", "D999@图纸1"),
            "DIM_NOT_FOUND", sw_com.SwError)

    with_fake(recs, run)


def main():
    tests = [
        ("normalize", test_normalize),
        ("single_hole", test_single_hole),
        ("gb_lookup", test_gb_lookup),
        ("set_get_clear", test_set_get_clear),
        ("set_failed_rollback", test_set_failed_rollback),
        ("readback_mismatch_rollback", test_readback_mismatch_rollback),
        ("missing_dim", test_missing_dim),
    ]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS  %s" % name)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL  %s: %s" % (name, exc))
    print("\n%d/%d PASS" % (len(tests) - failed, len(tests)))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()