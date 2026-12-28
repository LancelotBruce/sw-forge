# -*- coding: utf-8 -*-
"""草图门禁三判据离线回归（T19 切片 A，2026-12-29）。

覆盖（不连 SolidWorks，全伪 COM）：
1. sketch_gate.normalize_mode：默认值、别名、非法值；
2. check_sketch：三条判据各自通过/失败码，读不到→unknown（不冒充通过），孤儿→warn；
3. evaluate：warn/fail/off 三种聚合，fail 下 unknown 也阻断；
4. sw_dimension.sketch_health：子特征链消费归属、HoleWzd 前置草图、Fix 关系码、
   驱动/参考尺寸计数、状态读不到、无 FeatureManager；
5. ops_delivery._check_sketch_gate：默认 off 不动作、warn 加 warn 检查项、
   fail 抛 SKETCH_GATE_FAILED 并写 refreshHint。

运行：
  D:\\Python\\python.exe scripts/regression_sketch_gate.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = str(ROOT / "packages" / "core" / "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402
import sketch_gate  # noqa: E402
import sw_com  # noqa: E402
import sw_dimension  # noqa: E402

PASS = 0


def ok(name):
    global PASS
    PASS += 1
    print("  PASS", name)


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ---------------------------------------------------------------- 伪 COM 夹具


class _Rel:
    def __init__(self, code):
        self.GetRelationType = code


class _RM:
    def __init__(self, rels):
        self._rels = list(rels)

    def GetRelations(self, idx):  # noqa: ARG002
        return list(self._rels)


class _Dim:
    def __init__(self, driven, is_reference=False):
        self.DrivenState = driven
        self.IsReference = is_reference


class _DD:
    def __init__(self, dim):
        self._dim = dim

    def GetDimension2(self, idx):
        return self._dim if idx == 0 else None


class _Sketch:
    def __init__(self, status, rel_codes=(), dims=()):
        self._status = status
        self._dds = [_DD(d) for d in dims]
        self.RelationManager = _RM([_Rel(c) for c in rel_codes])

    def GetConstrainedStatus(self):
        if isinstance(self._status, Exception):
            raise self._status
        return self._status


class _Feat:
    def __init__(self, name, type_name, sketch=None, subs=()):
        self.Name = name
        self.GetTypeName2 = type_name
        self._sketch = sketch
        self._subs = list(subs)
        self._dds = list(sketch._dds) if sketch is not None else []
        self._i = 0

    def GetSpecificFeature2(self):
        if self._sketch is None:
            raise RuntimeError("不是草图")
        return self._sketch

    def GetFirstSubFeature(self):
        self._i = 0
        return self._subs[0] if self._subs else None

    def GetNextSubFeature(self):
        self._i += 1
        return self._subs[self._i] if self._i < len(self._subs) else None

    def GetFirstDisplayDimension(self):
        return self._dds[0] if self._dds else None

    def GetNextDisplayDimension(self, dd):
        try:
            i = self._dds.index(dd) + 1
        except ValueError:
            return None
        return self._dds[i] if i < len(self._dds) else None


class _FM:
    def __init__(self, feats):
        self._feats = list(feats)

    def GetFeatures(self, top):  # noqa: ARG002
        return list(self._feats)


class _Doc:
    def __init__(self, feats, type_code=1):
        self.FeatureManager = _FM(feats)
        self._type = type_code

    def GetType(self):
        return self._type


def _sketch_feat(name, status, rel_codes=(), dims=()):
    return _Feat(name, "ProfileFeature", _Sketch(status, rel_codes, dims))


def _three_sketch_doc():
    """草1 合格；草2 有 Fix；草3 孤儿且无驱动尺寸。"""
    s1 = _sketch_feat("草图1", 3, rel_codes=(5,), dims=(_Dim(2),))
    s2 = _sketch_feat("草图2", 3, rel_codes=(17,), dims=(_Dim(2),))
    s3 = _sketch_feat("草图3", 2, rel_codes=(), dims=(_Dim(0, is_reference=True),))
    ext = _Feat("凸台-拉伸1", "Extrude", subs=(_Feat("草图1", "ProfileFeature"),))
    return _Doc([ext, s1, s2, s3])


def main():
    print("== 1. normalize_mode ==")
    expect(sketch_gate.normalize_mode(None) == "warn", "默认应为 warn")
    expect(sketch_gate.normalize_mode(None, default="off") == "off", "可指定默认 off")
    expect(sketch_gate.normalize_mode(False) == "off", "False 应归一 off")
    expect(sketch_gate.normalize_mode(True) == "warn", "True 应归一 warn")
    expect(sketch_gate.normalize_mode("strict") == "fail", "strict→fail")
    expect(sketch_gate.normalize_mode("warning") == "warn", "warning→warn")
    expect(sketch_gate.normalize_mode("skip") == "off", "skip→off")
    try:
        sketch_gate.normalize_mode("loud")
    except ValueError:
        ok("normalize_mode 别名与非法值")
    else:
        raise AssertionError("非法 mode 应抛 ValueError")

    print("== 2. check_sketch 三判据 ==")
    good = sketch_gate.check_sketch(
        {"name": "草图1", "constrainedStatus": 3, "fixRelationCount": 0,
         "drivingDimensionCount": 1})
    expect(good["status"] == "pass" and not good["codes"], "三条满足应 pass")

    under = sketch_gate.check_sketch(
        {"name": "草图2", "constrainedStatus": 2, "fixRelationCount": 0,
         "drivingDimensionCount": 1})
    expect(under["status"] == "fail"
           and sketch_gate.CODE_NOT_FULLY_DEFINED in under["codes"], "欠定义应 fail")
    ok("欠定义 → SKETCH_NOT_FULLY_DEFINED")

    for code in (17, 70, 74):
        fix = sketch_gate.check_sketch(
            {"name": "草图X", "constrainedStatus": 3, "fixRelationCount": 1,
             "drivingDimensionCount": 2})
        expect(fix["status"] == "fail"
               and sketch_gate.CODE_FAKE_DEFINED_BY_FIX in fix["codes"],
               "Fix(%s) 应判假完全定义" % code)
    ok("Fix 17/70/74 → SKETCH_FAKE_DEFINED_BY_FIX")

    nodrv = sketch_gate.check_sketch(
        {"name": "草图4", "constrainedStatus": 3, "fixRelationCount": 0,
         "drivingDimensionCount": 0, "dimensionCount": 1})
    expect(nodrv["status"] == "fail"
           and sketch_gate.CODE_NO_DRIVING_DIM in nodrv["codes"], "无驱动尺寸应 fail")
    ok("无驱动尺寸 → SKETCH_NO_DRIVING_DIM")

    blind = sketch_gate.check_sketch({"name": "草图5"})
    expect(blind["status"] == "unknown", "全读不到应 unknown 而不是 pass")
    expect(set(blind["codes"]) == set(sketch_gate.UNREADABLE_CODES), "应给三个读不到码")
    ok("读不到 → unknown（不冒充通过）")

    orphan = sketch_gate.check_sketch(
        {"name": "草图6", "constrainedStatus": 3, "fixRelationCount": 0,
         "drivingDimensionCount": 1, "orphan": True})
    expect(orphan["status"] == "warn"
           and sketch_gate.CODE_ORPHAN in orphan["warnings"], "孤儿只告警")
    ok("孤儿草图 → warn")

    print("== 3. evaluate 聚合 ==")
    rows = [
        {"name": "草图1", "constrainedStatus": 3, "fixRelationCount": 0,
         "drivingDimensionCount": 1},
        {"name": "草图2", "constrainedStatus": 3, "fixRelationCount": 1,
         "drivingDimensionCount": 1},
        {"name": "草图3", "constrainedStatus": None, "fixRelationCount": None,
         "drivingDimensionCount": None},
    ]
    warn = sketch_gate.evaluate(rows, "warn")
    expect(warn["status"] == "warn" and warn["fail"] is False, "warn 只告警")
    expect(warn["counts"]["fail"] == 1 and warn["counts"]["unknown"] == 1, "计数应分开")
    ok("warn 聚合（缺陷 1 / 读不到 1 / 放行）")

    strict = sketch_gate.evaluate(rows, "fail")
    expect(strict["status"] == "fail" and strict["fail"] is True, "fail 模式应阻断")
    expect(len(strict["unknown"]) == 1, "fail 模式下 unknown 也阻断并单列")
    ok("fail 聚合（unknown 也阻断）")

    off = sketch_gate.evaluate(rows, "off")
    expect(off["status"] == "off" and off["fail"] is False and off["counts"] == {}, "off 跳过")
    ok("off 跳过")

    print("== 4. sketch_health 伪 COM ==")
    health = sw_dimension.sketch_health(_three_sketch_doc())
    expect(health["readable"] is True and health["count"] == 3, "应读到 3 张草图")
    by_name = {s["name"]: s for s in health["sketches"]}
    expect(by_name["草图1"]["consumedBy"] == ["凸台-拉伸1"], "草图1 应归 凸台-拉伸1")
    expect(by_name["草图1"]["orphan"] is False, "草图1 非孤儿")
    expect(by_name["草图2"]["fixRelationCount"] == 1, "草图2 应有 1 个 Fix")
    expect(by_name["草图3"]["orphan"] is True, "草图3 应为孤儿")
    expect(by_name["草图3"]["drivingDimensionCount"] == 0
           and by_name["草图3"]["referenceDimensionCount"] == 1, "草图3 只有参考尺寸")
    ok("消费归属 / Fix 计数 / 驱动与参考尺寸")

    holepos = _sketch_feat("草图9", 3, dims=(_Dim(2),))
    hole = _Feat("异型孔向导1", "HoleWzd", subs=())
    health2 = sw_dimension.sketch_health(_Doc([holepos, hole]))
    expect(health2["sketches"][0]["consumedBy"] == ["异型孔向导1"], "孔位草图应归孔特征")
    ok("HoleWzd 前置草图视作已消费")

    bad_sketch = _sketch_feat("草图7", RuntimeError("COM 读不到"), dims=(_Dim(2),))
    health3 = sw_dimension.sketch_health(_Doc([bad_sketch]))
    item = health3["sketches"][0]
    expect(item["constrainedStatus"] is None and item["readErrors"], "状态读不到应置 None 并留痕")
    expect(sketch_gate.check_sketch(item)["status"] == "unknown", "只缺状态应判 unknown")
    ok("约束状态读不到 → None + readErrors")

    # 状态读不到但有确定缺陷（无驱动尺寸）时按确定缺陷判 fail，不因读不到就放行
    blind_nodim = _sketch_feat("草图8", RuntimeError("COM 读不到"))
    blind_item = sw_dimension.sketch_health(_Doc([blind_nodim]))["sketches"][0]
    expect(sketch_gate.check_sketch(blind_item)["status"] == "fail",
           "确定无驱动尺寸应压过 status 读不到，判 fail")
    ok("确定缺陷压过读不到 → fail")

    class _NoFM:
        def GetType(self):
            return 1

    broken = sw_dimension.sketch_health(_NoFM())
    expect(broken["readable"] is False and broken["error"], "无 FeatureManager 应 readable=false")
    ok("无 FeatureManager → readable=false")

    print("== 5. verify_delivery 接线 ==")
    ops_delivery._store_verify_receipt = lambda receipt: "test-skip"  # 不落盘
    doc = _three_sketch_doc()

    receipt, checks = {}, []
    ops_delivery._check_sketch_gate(doc, {}, receipt, checks)
    expect(receipt == {} and checks == [], "默认 off 不应改 receipt/checks")
    ok("默认 off 零影响")

    receipt, checks = {}, []
    ops_delivery._check_sketch_gate(doc, {"sketchGate": "warn"}, receipt, checks)
    expect(len(checks) == 1 and checks[0]["status"] == "warn", "warn 应加一条 warn 检查项")
    expect(receipt["sketchGate"]["status"] == "warn", "receipt 应带 sketchGate")
    expect(receipt["sketchHealth"]["count"] == 3, "receipt 应带 sketchHealth")
    ok("warn 模式加检查项")

    try:
        ops_delivery._check_sketch_gate(doc, {"sketchGateMode": "fail"}, {}, [])
    except sw_com.SwError as exc:
        expect(getattr(exc, "code", "") == "SKETCH_GATE_FAILED"
               or "SKETCH_GATE_FAILED" in str(exc), "应报 SKETCH_GATE_FAILED")
        expect("sketchGate" in exc.data and "refreshHint" in exc.data, "应带 sketchGate 与 refreshHint")
        ok("fail 模式阻断并给 refreshHint")
    else:
        raise AssertionError("fail 模式应抛错")

    try:
        ops_delivery._check_sketch_gate(doc, {"sketchGate": "loud"}, {}, [])
    except sw_com.SwError as exc:
        expect("BAD_REQUEST" in str(exc), "非法 mode 应报 BAD_REQUEST")
        ok("非法 mode → BAD_REQUEST")
    else:
        raise AssertionError("非法 mode 应抛错")

    print("\n草图门禁回归：%d 项 PASS" % PASS)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print("\nFAIL:", exc)
        sys.exit(1)
