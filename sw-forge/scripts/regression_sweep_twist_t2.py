# -*- coding: utf-8 -*-
"""T2 离线回归：实体扫描凸台 twist / twist_angle_deg 透传、回读与失败清理。

用法（不需要 SolidWorks，不连接 COM）：
    D:\\Python\\python.exe scripts\\regression_sweep_twist_t2.py
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import sw_com  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_twist_options() -> None:
    expect(sw_com._sweep_twist_options(0, 0) == (0, 0.0), "默认应无扭转")
    expect(sw_com._sweep_twist_options(True, 45) == (8, 45.0), "True 应归一化为 8")
    expect(sw_com._sweep_twist_options(False, 0) == (0, 0.0), "False 应归一化为 0")
    expect(sw_com._sweep_twist_options(0, 90) == (8, 90.0), "只给非 0 角度应自动切 8")
    expect(sw_com._sweep_twist_options(8, -90) == (8, -90.0), "负角度应保留")
    expect(sw_com._sweep_twist_options("8", 0) == (8, 0.0), "字符串整数可解析")
    for bad, needle in [
        ((-1, 0), "twist 不能为负数"),
        (("bad", 0), "twist 必须是布尔或整数"),
        ((8, float("nan")), "不能是 NaN/Inf"),
        ((8, float("inf")), "不能是 NaN/Inf"),
        ((8, "bad"), "twist_angle_deg 必须是数字"),
    ]:
        try:
            sw_com._sweep_twist_options(*bad)
        except sw_com.SwError as exc:
            expect(str(exc).startswith("BAD_REQUEST：") and needle in str(exc),
                   f"非法参数文案异常: {bad} -> {exc}")
        else:
            raise AssertionError(f"非法参数应拒绝: {bad}")


class FakeDef:
    def __init__(self, ctrl=0, angle_rad=0.0):
        self.TwistControlType = ctrl
        self._angle = angle_rad

    def GetTwistAngle(self):
        return self._angle


class FakeFeat:
    def __init__(self, name="扫描1", kind="Sweep", ctrl=0, angle_rad=0.0):
        self.Name = name
        self._kind = kind
        self._def = FakeDef(ctrl, angle_rad)

    def GetTypeName2(self):
        return self._kind

    def GetDefinition(self):
        return self._def


class FakeExt:
    def __init__(self, doc):
        self._doc = doc
        self.last = None

    def GetLastFeatureAdded(self):
        return self.last


class FakeFM:
    def __init__(self, doc, fail=False, definition_override=None):
        self._doc = doc
        self.fail = fail
        self._definition_override = definition_override
        self.calls = []

    def InsertProtrusionSwept4(self, *args):
        self.calls.append(tuple(args))
        if self.fail:
            raise RuntimeError("FeatureManager call failed")
        ctrl = int(args[2] or 0)
        ang = float(args[15] or 0.0)
        feat = FakeFeat(ctrl=ctrl, angle_rad=ang)
        if self._definition_override is not None:
            feat._def = self._definition_override
        self._doc.Extension.last = feat
        return feat


class FakeDoc:
    def __init__(self, fm_fail=False, definition_override=None, legacy_ok=True):
        self.Extension = FakeExt(self)
        self.FeatureManager = FakeFM(self, fail=fm_fail, definition_override=definition_override)
        self.legacy_calls = []
        self._definition_override = definition_override
        self._legacy_ok = legacy_ok

    def InsertProtrusionSwept4(self, *args):
        self.legacy_calls.append(tuple(args))
        if not self._legacy_ok:
            return None
        feat = FakeFeat(ctrl=0, angle_rad=0.0)
        if self._definition_override is not None:
            feat._def = self._definition_override
        self.Extension.last = feat
        return feat


def _with_sweep_fakes(fn):
    saved = {
        "_require_part": sw_com._require_part,
        "select_by_id2": sw_com.select_by_id2,
        "_clear_selection": sw_com._clear_selection,
        "rollback": sw_com.rollback,
    }
    selected = []

    def fake_select(doc, name, kind, append=False, mark=0):
        selected.append((name, kind, append, mark))
        return True

    rollback_calls = []

    def fake_rollback(doc, names):
        rollback_calls.append(list(names))
        return list(names)

    sw_com._require_part = lambda doc, what: None
    sw_com.select_by_id2 = fake_select
    sw_com._clear_selection = lambda doc: None
    sw_com.rollback = fake_rollback
    try:
        return fn(selected, rollback_calls)
    finally:
        sw_com._require_part = saved["_require_part"]
        sw_com.select_by_id2 = saved["select_by_id2"]
        sw_com._clear_selection = saved["_clear_selection"]
        sw_com.rollback = saved["rollback"]


def test_sweep_twist_forward() -> None:
    def run(selected, _rollback_calls):
        doc = FakeDoc()
        res = sw_com.sweep(doc, "草图1", "草图2", twist=8, twist_angle_deg=90)
        expect(res["ok"] is True and res["twist"] == 8, f"返回扭转档异常: {res}")
        expect(abs(res["twistAngleDeg"] - 90.0) < 1e-9, "返回扭转角异常")
        expect(res["selectionMarks"] == {"profile": 1, "path": 4}, "优先选择槽位应为 (1,4)")
        expect(doc.FeatureManager.calls and len(doc.FeatureManager.calls[0]) == 20,
               "必须调用 20 参 FeatureManager.InsertProtrusionSwept4")
        args = doc.FeatureManager.calls[0]
        expect(args[2] == 8 and abs(args[15] - math.radians(90)) < 1e-12,
               f"扭转参数未落到正确参数位: {args}")
        expect(res["twistReadback"] == {"twistControlType": 8, "twistAngleDeg": 90.0},
               f"回读字段异常: {res.get('twistReadback')}")
        expect("扭转 90°" in res["message"], "消息应包含扭转角")
        expect(not doc.legacy_calls, "FeatureManager 成功时不应调用旧 11 参 API")

        doc0 = FakeDoc()
        r0 = sw_com.sweep(doc0, "草图1", "草图2")
        expect(r0["twist"] == 0 and r0["options"]["legacyApi"] is False, "无扭转默认路径异常")
        expect(len(doc0.FeatureManager.calls[0]) == 20, "无扭转也应走 20 参重载")

    _with_sweep_fakes(run)


def test_sweep_fallback_and_failure() -> None:
    def run(_selected, rollback_calls):
        # 无扭转且 FeatureManager 失败：允许旧 11 参兜底
        doc = FakeDoc(fm_fail=True)
        res = sw_com.sweep(doc, "草图1", "草图2")
        expect(res["options"]["legacyApi"] is True, "无扭转应回退旧 API")
        expect(doc.legacy_calls and len(doc.legacy_calls[0]) == 11,
               f"旧 API 应收到 11 参: {doc.legacy_calls}")
        expect(res["selectionMarks"] == {"profile": 0, "path": 0}, "旧 API 选择槽位应 (0,0)")

        # 有扭转且 FeatureManager 失败：禁止静默回退旧 API 假装修成功
        doc2 = FakeDoc(fm_fail=True)
        try:
            sw_com.sweep(doc2, "草图1", "草图2", twist=8, twist_angle_deg=90)
        except sw_com.SwError as exc:
            expect(str(exc).startswith("SWEEP_FAILED：") and "20 参" in str(exc),
                   f"扭转失败文案异常: {exc}")
        else:
            raise AssertionError("扭转请求下 FeatureManager 失败应抛错")
        expect(not doc2.legacy_calls, "扭转请求下不得回退旧 11 参 API")

        # 回读不一致：删除新建特征再报错
        bad_def = FakeDef(ctrl=0, angle_rad=0.0)
        doc3 = FakeDoc(definition_override=bad_def)
        try:
            sw_com.sweep(doc3, "草图1", "草图2", twist=8, twist_angle_deg=90)
        except sw_com.SwError as exc:
            expect("回读不一致" in str(exc) and "已删除新建特征" in str(exc),
                   f"回读不一致文案异常: {exc}")
        else:
            raise AssertionError("回读不一致应抛错")
        expect(rollback_calls and rollback_calls[-1] == ["扫描1"],
               f"回读不一致应回滚新建特征: {rollback_calls}")

    _with_sweep_fakes(run)


def test_build_step_passthrough() -> None:
    saved = {
        "_require_part": sw_com._require_part,
        "sweep": sw_com.sweep,
        "geometry_snapshot": sw_com.geometry_snapshot,
    }
    seen = []

    def fake_sweep(doc, **kwargs):
        seen.append(kwargs)
        return {"ok": True, "name": "扫描1", "newFeatures": ["扫描1"]}

    sw_com._require_part = lambda doc, what: None
    sw_com.sweep = fake_sweep
    sw_com.geometry_snapshot = lambda doc: {}
    try:
        res = sw_com.build(object(), [{
            "op": "sweep", "profile": "草图1", "path": "草图2",
            "twist": True, "twist_angle_deg": 45,
        }])
        expect(res["ok"] is True and len(seen) == 1, f"build sweep 回包异常: {res}")
        expect(seen[0]["twist"] is True and seen[0]["twist_angle_deg"] == 45,
               f"build 未把 twist 参数传给 sweep: {seen[0]}")
        seen.clear()
        sw_com.build(object(), [{
            "op": "sweep", "profile": "草图1", "path": "草图2",
            "twist_angle": 30,
        }])
        expect(seen[0]["twist_angle_deg"] == 30, "build 应兼容 twist_angle 别名")
    finally:
        sw_com._require_part = saved["_require_part"]
        sw_com.sweep = saved["sweep"]
        sw_com.geometry_snapshot = saved["geometry_snapshot"]


def main() -> int:
    test_twist_options()
    test_sweep_twist_forward()
    test_sweep_fallback_and_failure()
    test_build_step_passthrough()
    print("PASS：T2 扫掠凸台扭转离线回归 4 组全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())