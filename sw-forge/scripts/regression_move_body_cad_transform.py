# -*- coding: utf-8 -*-
"""cad_transform（feat_move_body）离线回归：参数校验 / 轴角→SW 欧拉角 / COM 调用映射。

用法（不需要 SolidWorks，不连接 COM）：
    D:\\Python\\python.exe scripts\\regression_move_body_cad_transform.py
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


def expect_error(fn, prefix: str) -> None:
    try:
        fn()
    except sw_com.SwError as exc:
        expect(str(exc).startswith(prefix), f"错误码不符，期望 {prefix}，实际 {exc}")
    else:
        raise AssertionError(f"应抛 {prefix}，实际没报错")


def _mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _rot_x(t):
    return [[1, 0, 0], [0, math.cos(t), -math.sin(t)], [0, math.sin(t), math.cos(t)]]


def _rot_y(t):
    return [[math.cos(t), 0, math.sin(t)], [0, 1, 0], [-math.sin(t), 0, math.cos(t)]]


def _rot_z(t):
    return [[math.cos(t), -math.sin(t), 0], [math.sin(t), math.cos(t), 0], [0, 0, 1]]


def _rodrigues(axis, angle):
    x, y, z = axis
    c = math.cos(angle)
    s = math.sin(angle)
    omc = 1.0 - c
    return [
        [c + x * x * omc, x * y * omc - z * s, x * z * omc + y * s],
        [y * x * omc + z * s, c + y * y * omc, y * z * omc - x * s],
        [z * x * omc - y * s, z * y * omc + x * s, c + z * z * omc],
    ]


def _max_diff(a, b):
    return max(abs(a[i][j] - b[i][j]) for i in range(3) for j in range(3))


def test_euler_mapping() -> None:
    cases = [
        ([0.0, 0.0, 1.0], 90.0),
        ([1.0, 0.0, 0.0], 90.0),
        ([0.0, 1.0, 0.0], 90.0),
        ([0.0, 1.0, 0.0], -90.0),  # 万向锁
        ([1 / math.sqrt(2), 1 / math.sqrt(2), 0.0], 90.0),
        ([1 / math.sqrt(3), -1 / math.sqrt(3), 1 / math.sqrt(3)], 37.5),
        ([-0.2, 0.9, 0.3872983346], -123.0),
        ([1 / math.sqrt(2), 0.0, 1 / math.sqrt(2)], 180.0),  # 万向锁 +180
    ]
    for raw_axis, deg in cases:
        axis = ops_feature._vec3_unit(raw_axis, "axis")
        rad = math.radians(deg)
        a, b, c = ops_feature._axis_angle_to_sw_rotation(axis, rad)
        reconstructed = _mat_mul(_mat_mul(_rot_x(c), _rot_y(b)), _rot_z(a))
        want = _rodrigues(axis, rad)
        diff = _max_diff(reconstructed, want)
        expect(diff < 1e-9, f"轴 {raw_axis} 角 {deg}° 欧拉分解偏差 {diff}")
    # SW2024 实机确认过的参数角色：RotAngleX=90° → 绕 +Z 右手 90°
    a, b, c = ops_feature._axis_angle_to_sw_rotation([0.0, 0.0, 1.0], math.radians(90))
    expect(abs(a - math.pi / 2) < 1e-9 and abs(b) < 1e-9 and abs(c) < 1e-9,
           f"绕 Z 90° 应映射为 a=90°,b=0,c=0，实际 {a},{b},{c}")


def test_parse() -> None:
    # 默认：全部实体、平移
    s = ops_feature._parse_move_body_request({"translate_mm": [10, 20, 30]}, 2)
    expect(s["action"] == "move" and s["copies"] == 1 and s["body_indices"] == [0, 1],
           f"默认解析不符: {s}")
    expect(s["mode"] == "translate" and s["translate_mm"] == [10.0, 20.0, 30.0],
           f"平移解析不符: {s}")

    # 选择实体去重 / 1 起编号
    s = ops_feature._parse_move_body_request(
        {"action": "copy", "copies": 2, "body_indices": [2, 1, 2], "translate_mm": [0, 0, 5]}, 3)
    expect(s["action"] == "copy" and s["copies"] == 2 and s["body_indices"] == [1, 0],
           f"选择/复制解析不符: {s}")

    # 旋转：默认轴 Z，pivot 省略
    s = ops_feature._parse_move_body_request({"angle_deg": 45}, 1)
    expect(s["mode"] == "rotate" and s["rotation"]["axis"] == [0.0, 0.0, 1.0]
           and s["rotation"]["angle_deg"] == 45.0 and s["rotation"]["pivot_mm"] is None,
           f"旋转解析不符: {s}")

    # 显式轴 + pivot
    s = ops_feature._parse_move_body_request(
        {"axis": [1, 1, 0], "angle_deg": -30, "pivot_mm": [0, 0, 0], "body_indices": [2]}, 2)
    expect(abs(s["rotation"]["axis"][0] - math.sqrt(0.5)) < 1e-9
           and s["rotation"]["pivot_mm"] == [0.0, 0.0, 0.0]
           and s["body_indices"] == [1], f"显式旋转解析不符: {s}")

    # 错误输入
    expect_error(lambda: ops_feature._parse_move_body_request({}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"translate_mm": [1, 0, 0], "angle_deg": 30}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request({"translate_mm": [0, 0, 0]}, 1),
                 "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request({"angle_deg": 0}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request({"axis": [1, 0, 0]}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"translate_mm": [1, 0, 0], "copies": 2}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"action": "copy", "copies": 0, "translate_mm": [1, 0, 0]}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"action": "copy", "copies": 101, "translate_mm": [1, 0, 0]}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"action": "copy", "copies": True, "translate_mm": [1, 0, 0]}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"action": "spin", "translate_mm": [1, 0, 0]}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"translate_mm": [1, 0, 0], "body_indices": []}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"translate_mm": [1, 0, 0], "body_indices": [2]}, 1), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_move_body_request(
        {"translate_mm": [1, 0, 0]}, 0), "NO_BODY")

    # feat_edit 对 MoveCopyBody 的明确不支持提示
    label, reason = ops_feature._edit_unsupported_reason("MoveCopyBody")
    expect(label == "移动/复制实体" and "feat_move_body" in reason,
           f"MoveCopyBody 编辑不支持指引不符: {label} / {reason}")
    expect(ops_feature._edit_unsupported_is_rebuild("MoveCopyBody") is True,
           "MoveCopyBody 应标记为删除重建")


class FakeBody:
    def __init__(self, box):
        self.box = box
        self.select_calls = []
        self.owner = None

    def Select(self, append, mark):
        self.select_calls.append((append, mark))
        if self.owner is not None:
            self.owner.selected_count = 1 if not append else self.owner.selected_count + 1
        return True

    def GetBodyBox(self):
        return list(self.box)


class FakeFeat:
    def __init__(self, name, kind):
        self.Name = name
        self.GetTypeName2 = kind


class FakeSelMgr:
    def __init__(self, doc):
        self.doc = doc

    def GetSelectedObjectCount2(self, _mark):
        return self.doc.selected_count


class FakeFM:
    def __init__(self, doc):
        self.doc = doc
        self.calls = []

    def GetFeatureCount(self, _flag):
        return self.doc.feature_count

    def InsertMoveCopyBody2(self, *args):
        self.calls.append(args)
        selected = self.doc.selected_count
        is_copy = bool(args[10])
        num_copies = int(args[11])
        if is_copy:
            self.doc.bodies.extend(FakeBody([0, 0, 0, 0.001, 0.001, 0.001]) for _ in range(selected * num_copies))
        self.doc.feature_count += 1
        self.doc.last_feat = FakeFeat("实体-移动/复制%d" % self.doc.feature_count, "MoveCopyBody")
        self.doc.selected_count = 0
        return self.doc.last_feat


class FakeExt:
    def __init__(self, doc):
        self.doc = doc

    @property
    def GetLastFeatureAdded(self):
        return self.doc.last_feat


class FakeDoc:
    def __init__(self, bodies):
        self.bodies = bodies
        for b in self.bodies:
            b.owner = self
        self.selected_count = 0
        self.feature_count = 20
        self.last_feat = None
        self.FeatureManager = FakeFM(self)
        self.SelectionManager = FakeSelMgr(self)
        self.Extension = FakeExt(self)

    def ClearSelection2(self, _flag):
        self.selected_count = 0

    def ForceRebuild3(self, _flag):
        return True

    def GetBodies2(self, _all, _visible):
        return list(self.bodies)


def _run_with_fake(args, bodies):
    doc = FakeDoc(bodies)
    snaps = [
        {"volume_mm3": 1000.0, "bbox": {"size_mm": [20.0, 5.0, 10.0]}, "center_mm": [10.0, 2.5, 5.0]},
        {"volume_mm3": 1000.0 * (1 + len(bodies) * (args.get("copies", 0) if args.get("action") == "copy" else 0)),
         "bbox": {"size_mm": [20.0, 5.0, 10.0]}, "center_mm": [11.0, 2.5, 5.0]},
    ]
    saved = {
        "_sw": ops_feature._sw,
        "_target_doc": ops_feature._target_doc,
        "_geom_snapshot": ops_feature._geom_snapshot,
    }
    try:
        ops_feature._sw = lambda _args: object()
        ops_feature._target_doc = lambda _sw, _args: doc
        seq = iter(snaps)
        ops_feature._geom_snapshot = lambda _doc: next(seq)
        return ops_feature.feat_move_body(args), doc
    finally:
        ops_feature._sw = saved["_sw"]
        ops_feature._target_doc = saved["_target_doc"]
        ops_feature._geom_snapshot = saved["_geom_snapshot"]


def test_handler_translate_and_copy() -> None:
    bodies = [FakeBody([0.0, 0.0, 0.0, 0.02, 0.005, 0.01])]
    out, doc = _run_with_fake({"translate_mm": [10, 20, 30]}, bodies)
    expect(out["ok"] and out["mode"] == "translate" and out["action"] == "move",
           f"平移回包不符: {out}")
    expect(len(doc.FeatureManager.calls) == 1, "应只调用一次 InsertMoveCopyBody2")
    args = doc.FeatureManager.calls[0]
    expect(abs(args[0] - 0.01) < 1e-12 and abs(args[1] - 0.02) < 1e-12 and abs(args[2] - 0.03) < 1e-12,
           f"平移应换算成米: {args}")
    expect(args[3] == 0.0 and args[7:10] == (0.0, 0.0, 0.0) and args[10] is False and args[11] == 1,
           f"平移调用参数不符: {args}")
    expect(bodies[0].select_calls == [(False, 1)], f"实体选择 mark 应为 1: {bodies[0].select_calls}")

    # 复制 2 份 + 指定第二个实体
    bodies = [FakeBody([0.0, 0.0, 0.0, 0.02, 0.005, 0.01]),
              FakeBody([0.03, 0.0, 0.0, 0.05, 0.005, 0.01])]
    out, doc = _run_with_fake(
        {"action": "copy", "copies": 2, "body_indices": [2], "translate_mm": [5, 0, 0]}, bodies)
    expect(out["action"] == "copy" and out["copies"] == 2
           and out["bodyCountBefore"] == 2 and out["bodyCountAfter"] == 4,
           f"复制回包不符: {out}")
    args = doc.FeatureManager.calls[0]
    expect(args[10] is True and args[11] == 2 and abs(args[0] - 0.005) < 1e-12,
           f"复制调用参数不符: {args}")
    expect(bodies[0].select_calls == [] and bodies[1].select_calls == [(False, 1)],
           "只应选择 body_indices 指定的第 2 个实体")


def test_handler_rotate_pivot_and_euler() -> None:
    bodies = [FakeBody([0.0, 0.0, 0.0, 0.02, 0.005, 0.01])]
    out, doc = _run_with_fake({"angle_deg": 90}, bodies)
    expect(out["ok"] and out["mode"] == "rotate" and out["rotation"]["pivotMm"] == [10.0, 2.5, 5.0],
           f"旋转回包不符: {out}")
    args = doc.FeatureManager.calls[0]
    expect(args[0:4] == (0.0, 0.0, 0.0, 0.0), f"旋转不应带平移: {args}")
    expect(abs(args[4] - 0.01) < 1e-12 and abs(args[5] - 0.0025) < 1e-12 and abs(args[6] - 0.005) < 1e-12,
           f"旋转中心应换算成米: {args}")
    expect(abs(args[7] - math.pi / 2) < 1e-9 and abs(args[8]) < 1e-9 and abs(args[9]) < 1e-9,
           f"绕 Z 轴旋转的 SW 欧拉角不符: {args}")
    expect(args[10] is False and args[11] == 1, f"旋转复制标志不符: {args}")

    # 绕 X 轴 + 显式 pivot
    bodies = [FakeBody([0.0, 0.0, 0.0, 0.02, 0.005, 0.01])]
    out, doc = _run_with_fake(
        {"axis": [1, 0, 0], "angle_deg": 90, "pivot_mm": [0, 0, 0]}, bodies)
    args = doc.FeatureManager.calls[0]
    expect(out["rotation"]["pivotMm"] == [0.0, 0.0, 0.0], f"显式 pivot 不符: {out}")
    expect(abs(args[9] - math.pi / 2) < 1e-9 and abs(args[7]) < 1e-9 and abs(args[8]) < 1e-9,
           f"绕 X 轴旋转应映射到 RotAngleZ: {args}")


def main() -> int:
    test_euler_mapping()
    test_parse()
    test_handler_translate_and_copy()
    test_handler_rotate_pivot_and_euler()
    print("OK: cad_transform (feat_move_body) offline regression passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())