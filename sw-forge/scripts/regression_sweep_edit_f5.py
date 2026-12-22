# -*- coding: utf-8 -*-
"""F5 离线回归：扫描/扫描切除（Sweep/SweepCut）ISweepFeatureData 编辑策略。

用法（不需要 SolidWorks，不连接 COM）：
    D:\\Python\\python.exe scripts\\regression_sweep_edit_f5.py
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
FEATURE_PY = ROOT / "packages" / "feature" / "py"
for path in (str(CORE_PY), str(FEATURE_PY)):
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import ops_feature  # noqa: E402
import sw_com  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_match_and_plan() -> None:
    for kind in ("Sweep", "SweepCut", "sweepcut"):
        st = ops_feature._edit_match_strategy(kind)
        expect(st is not None and st["key"] == "sweep", f"{kind} 应命中 sweep 策略")
    expect(ops_feature._edit_match_strategy("SurfSweep") is None, "曲面扫描不应误命中 Sweep 策略")
    label, reason = ops_feature._edit_unsupported_reason("SurfSweep")
    expect(label == "其他扫描" and "删除重建" in reason, f"SurfSweep 兜底不支持登记异常: {label}/{reason}")

    cur = {"circularProfile": True, "diameter_mm": 4.0,
           "twistControlType": 0, "twistAngleRad": 0.0, "twistAngleDeg": 0.0}
    chosen = {
        "diameter": ({"label": "圆形轮廓直径", "unit": "mm", "dim": "Sweep.CircularProfileDiameter"}, 6.0, "diameter_mm"),
        "twist_angle": ({"label": "扭转角度", "unit": "deg", "dim": "Sweep.TwistAngle"}, 45.0, "twist_angle_deg"),
    }
    target = ops_feature._sweep_plan(cur, chosen, "切除-扫描1")
    expect(abs(target["diameter_mm"] - 6.0) < 1e-9, "直径计划未生效")
    expect(int(target["twistControlType"]) == ops_feature.SWEEP_TWIST_CONSTANT,
           "非零扭转角应切到 ConstantTwistAlongPath(8)")
    expect(abs(target["twistAngleRad"] - math.radians(45.0)) < 1e-12, "扭转弧度换算异常")
    zero = ops_feature._sweep_plan(cur, {"twist_angle": ({"label": "扭转角度", "unit": "deg"}, 0.0, "twist")},
                                   "切除-扫描1")
    expect(int(zero["twistControlType"]) == 0 and abs(zero["twistAngleRad"]) < 1e-12,
           "扭转角归 0 应清回 TwistControlType=0")

    sketch_cur = dict(cur, circularProfile=False, diameter_mm=0.0)
    try:
        ops_feature._sweep_plan(sketch_cur, {"diameter": ({"label": "圆形轮廓直径", "unit": "mm"}, 6.0, "diameter")},
                                "扫描1")
    except sw_com.SwError as exc:
        expect(str(exc).startswith("EDIT_NOT_SUPPORTED：") and "CircularProfile=False" in str(exc),
               f"草图轮廓改直径拒绝文案异常: {exc}")
    else:
        raise AssertionError("草图轮廓扫描不应允许改 diameter")


class FakeDef:
    CircularProfile = True
    CircularProfileDiameter = 0.004  # 4 mm（米）
    TwistControlType = 0
    GetTwistAngle = 0.0


class FakeExt:
    GetLastFeatureAdded = None


class FakeDoc:
    Extension = FakeExt()


class FakeFeat:
    def __init__(self, kind: str, definition=None):
        self.GetTypeName2 = kind
        self._definition = definition or FakeDef()
        self.writes = []

    def GetDefinition(self):
        return self._definition

    def ModifyDefinition(self, d, doc, comp):
        self.writes.append((d, doc, comp))
        return True


def _with_fakes(fn):
    saved = {
        "_sw": ops_feature._sw,
        "_target_doc": ops_feature._target_doc,
        "_find_feature": ops_feature._find_feature,
        "doc_title": sw_com.doc_title,
        "_activate_doc": sw_com._activate_doc,
    }
    try:
        ops_feature._sw = lambda args: None
        ops_feature._target_doc = lambda sw, args: FakeDoc()
        sw_com.doc_title = lambda doc: "reg-sweep"
        sw_com._activate_doc = lambda doc, title: None
        return fn()
    finally:
        ops_feature._sw = saved["_sw"]
        ops_feature._target_doc = saved["_target_doc"]
        ops_feature._find_feature = saved["_find_feature"]
        sw_com.doc_title = saved["doc_title"]
        sw_com._activate_doc = saved["_activate_doc"]


def test_feat_edit_branch() -> None:
    def run():
        # scope=all 必须在碰 COM 前明确拒绝
        ops_feature._find_feature = lambda doc, name: FakeFeat("SweepCut")
        try:
            ops_feature.feat_edit({"feature": "切除-扫描1", "scope": "all", "twist_angle_deg": 45})
        except sw_com.SwError as exc:
            expect("仅支持 scope=current" in str(exc), f"scope 拒绝文案异常: {exc}")
        else:
            raise AssertionError("SweepCut 不应支持 scope=all")

        # 未知字段明确列出可改字段
        try:
            ops_feature.feat_edit({"feature": "切除-扫描1", "depth": 10})
        except sw_com.SwError as exc:
            msg = str(exc)
            expect("不支持参数 depth" in msg and "twist_angle" in msg and "circular_diameter_mm" in msg,
                   f"未知字段文案异常: {msg}")
        else:
            raise AssertionError("SweepCut 不应接受 depth")

        # dry_run：直径 4→6mm + 扭转 0→45° 应只读预演，且不调用 ModifyDefinition
        feat = FakeFeat("SweepCut")
        ops_feature._find_feature = lambda doc, name: feat
        res = ops_feature.feat_edit({"feature": "切除-扫描1", "dry_run": True,
                                     "diameter_mm": 6, "twist_angle_deg": 45})
        expect(res.get("ok") is True and res.get("dryRun") is True, "dry_run 回包异常")
        expect(len(feat.writes) == 0, "dry_run 不应调用 ModifyDefinition")
        after = res.get("sweepAfter") or {}
        expect(abs(after.get("diameterMm", 0) - 6.0) < 1e-9 and
               int(after.get("twistControlType", 0)) == ops_feature.SWEEP_TWIST_CONSTANT and
               abs(after.get("twistAngleDeg", 0) - 45.0) < 1e-6,
               f"dry_run 目标状态异常: {after}")
        expect(len(res.get("results") or []) == 2, "dry_run results 应有 2 项")

    _with_fakes(run)


def main() -> int:
    test_match_and_plan()
    test_feat_edit_branch()
    print("OK: F5 sweep/sweepcut feature edit regression passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())