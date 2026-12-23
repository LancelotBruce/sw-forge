# -*- coding: utf-8 -*-
"""T1 齿轮运动配合 + 相位干涉检查离线回归：齿数解析 / 传动比方向 / 旋转向量 / 新增干涉判定。

用法（不需要 SolidWorks，不连接 COM）：
    D:\\Python\\python.exe scripts\\regression_gear_mate_t1.py
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import ops_assembly  # noqa: E402
import sw_com  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def expect_close(actual: float, want: float, tol: float, msg: str) -> None:
    if abs(float(actual) - float(want)) > tol:
        raise AssertionError(f"{msg}：期望 {want} ± {tol}，实际 {actual}")


def expect_error(fn, prefix: str) -> None:
    try:
        fn()
    except sw_com.SwError as exc:
        expect(str(exc).startswith(prefix), f"错误码不符，期望 {prefix}，实际 {exc}")
    else:
        raise AssertionError(f"应抛 {prefix}，实际没报错")


def _data(rot3x3=None, translation=None):
    r = rot3x3 or [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    t = translation or [0.0, 0.0, 0.0]
    out = [float(r[i][j]) for i in range(3) for j in range(3)] + [float(v) for v in t]
    return out + [1.0, 0.0, 0.0, 0.0]


def test_parse_teeth() -> None:
    expect(ops_assembly._parse_gear_teeth({"driver_teeth": 20, "driven_teeth": 40}) == (20.0, 40.0),
           "driver_teeth/driven_teeth 解析错误")
    expect(ops_assembly._parse_gear_teeth({"teeth_a": 20, "teeth_b": 40}) == (20.0, 40.0),
           "teeth_a/teeth_b 别名解析错误")
    expect(ops_assembly._parse_gear_teeth({"gear_numerator": "18", "gear_denominator": "36"}) == (18.0, 36.0),
           "gear_numerator/gear_denominator 别名解析错误")
    expect_error(lambda: ops_assembly._parse_gear_teeth({}), "BAD_REQUEST")
    expect_error(lambda: ops_assembly._parse_gear_teeth({"driver_teeth": 20}), "BAD_REQUEST")
    expect_error(lambda: ops_assembly._parse_gear_teeth({"driver_teeth": 0, "driven_teeth": 40}), "BAD_REQUEST")
    expect_error(lambda: ops_assembly._parse_gear_teeth({"driver_teeth": -1, "driven_teeth": 40}), "BAD_REQUEST")
    expect_error(lambda: ops_assembly._parse_gear_teeth({"driver_teeth": "x", "driven_teeth": 40}), "BAD_REQUEST")


def test_tooth_ratio_readback() -> None:
    # SW2024 实测：AddMate5 传 20/40，回读 IGearMateFeatureData 为 40/20（分子分母互换）
    expect(ops_assembly._gear_tooth_ratio_matches(20, 40, 40, 20), "应接受回读 40/20（实测方向）")
    expect(ops_assembly._gear_tooth_ratio_matches(20, 40, 20, 40), "应接受同向 20/40")
    expect(not ops_assembly._gear_tooth_ratio_matches(20, 40, 30, 40), "30/40 不匹配 20/40")
    expect(not ops_assembly._gear_tooth_ratio_matches(20, 40, 40, 0), "分母为 0 应判不匹配")


def test_expected_ratio() -> None:
    # entity0 驱动、entity1 从动：回读 num/den=40/20 => 运动比 -Den/Num = -0.5
    expect_close(ops_assembly._gear_expected_ratio(40, 20, False, 0, 1), -0.5, 1e-12, "反向标准齿轮")
    expect_close(ops_assembly._gear_expected_ratio(40, 20, True, 0, 1), 0.5, 1e-12, "Reverse=True 同向")
    # 驱动/从动互换时用倒数
    expect_close(ops_assembly._gear_expected_ratio(40, 20, False, 1, 0), -2.0, 1e-12, "entity1 驱动反向")
    expect_close(ops_assembly._gear_expected_ratio(40, 20, True, 1, 0), 2.0, 1e-12, "entity1 驱动同向")
    expect_error(lambda: ops_assembly._gear_expected_ratio(40, 20, False, 0, 0), "COM_ERROR")


def test_rotation_vector() -> None:
    ident = _data()
    rv0 = ops_assembly._rotation_vector_deg(ident, ident)
    expect_close(max(abs(v) for v in rv0), 0.0, 1e-9, "相同位姿旋转向量应为 0")

    plus15 = _data(ops_assembly._rot_axis_matrix((0.0, 0.0, 1.0), 15.0))
    rv = ops_assembly._rotation_vector_deg(ident, plus15)
    expect_close(rv[0], 0.0, 1e-9, "绕 Z +15° x 分量")
    expect_close(rv[1], 0.0, 1e-9, "绕 Z +15° y 分量")
    expect_close(rv[2], 15.0, 1e-9, "绕 Z +15° z 分量")

    minus30 = _data(ops_assembly._rot_axis_matrix((0.0, 0.0, 1.0), -30.0))
    rv = ops_assembly._rotation_vector_deg(ident, minus30)
    expect_close(rv[2], -30.0, 1e-9, "绕 Z -30° 带符号")

    axis = [1.0 / math.sqrt(3.0), -1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0)]
    arbitrary = _data(ops_assembly._rot_axis_matrix(axis, 37.5))
    rv = ops_assembly._rotation_vector_deg(ident, arbitrary)
    mag = math.sqrt(sum(v * v for v in rv))
    expect_close(mag, 37.5, 1e-8, "任意轴旋转角模长")
    dot = sum(rv[i] * axis[i] for i in range(3)) / max(mag, 1e-12)
    expect_close(dot, 1.0, 1e-7, "旋转向量方向应与旋转轴一致")

    # 齿轮实测场景：驱动 -15° 绕 Z、从动 +7.5° 绕 Z => 比值 -0.5
    d_now = _data(ops_assembly._rot_axis_matrix((0.0, 0.0, 1.0), -15.0))
    f_now = _data(ops_assembly._rot_axis_matrix((0.0, 0.0, 1.0), 7.5))
    rv_d = ops_assembly._rotation_vector_deg(ident, d_now)
    rv_f = ops_assembly._rotation_vector_deg(ident, f_now)
    turn_d = math.sqrt(sum(v * v for v in rv_d))
    axis_d = [v / turn_d for v in rv_d]
    turn_f = sum(rv_f[i] * axis_d[i] for i in range(3))
    expect_close(turn_d, 15.0, 1e-9, "驱动转角")
    expect_close(turn_f, -7.5, 1e-9, "从动带符号转角")
    expect_close(turn_f / turn_d, -0.5, 1e-9, "反向传动比")


def test_phase_angles() -> None:
    expect(ops_assembly._gear_phase_angles({"phases_deg": [0, 15, 30, 45]}) == [0.0, 15.0, 30.0, 45.0],
           "显式 phases_deg 解析错误")
    expect(ops_assembly._gear_phase_angles({}) == [0.0, 15.0, 30.0, 45.0, 60.0],
           "默认相位序列应为 0 + 15×1..4")
    expect(ops_assembly._gear_phase_angles({"step_deg": 10, "samples": 2}) == [0.0, 10.0, 20.0],
           "step_deg/samples 解析错误")
    expect(ops_assembly._gear_phase_angles({"step_deg": -20, "samples": 2}) == [0.0, -20.0, -40.0],
           "负步长应保留")
    expect_error(lambda: ops_assembly._gear_phase_angles({"phases_deg": []}), "BAD_REQUEST")
    expect_error(lambda: ops_assembly._gear_phase_angles({"phases_deg": list(range(25))}), "BAD_REQUEST")
    expect_error(lambda: ops_assembly._gear_phase_angles({"step_deg": 0}), "BAD_REQUEST")
    expect_error(lambda: ops_assembly._gear_phase_angles({"samples": 0}), "BAD_REQUEST")
    expect_error(lambda: ops_assembly._gear_phase_angles({"samples": 21}), "BAD_REQUEST")


def test_new_pairs() -> None:
    base = set()
    expect(ops_assembly._gear_pair_keys([
        {"components": ["b", "a"]}, {"components": []}, {"components": ["c"]}
    ]) == [("a", "b"), ("c",)], "pair key 应排序并跳过未命名行")
    # 基线 0、当前 1 对且组件名读不到 => 必须报新增（不能忽略）
    expect(ops_assembly._gear_new_pairs([], set(), 0, 1) == [["未命名干涉对(组件名读不到)"]],
           "未命名干涉对数量增加应判新增")
    # 基线 0、当前 1 对有名字
    expect(ops_assembly._gear_new_pairs([("a", "b")], set(), 0, 1) == [["a", "b"]],
           "有名字的新干涉对")
    # 基线 1 对 A，当前仍只有 A => 无新增
    expect(ops_assembly._gear_new_pairs([("a", "b")], {("a", "b")}, 1, 1) == [],
           "同类干涉对不应算新增")
    # 基线 1 对 A，当前变成 B（数量相同）=> 新增 B
    expect(ops_assembly._gear_new_pairs([("c", "d")], {("a", "b")}, 1, 1) == [["c", "d"]],
           "同数量但换了组件对也算新增")
    # 基线 1 对 A（有名字），当前 2 对但第二对没名字 => 补 1 个未命名新增
    got = ops_assembly._gear_new_pairs([("a", "b")], {("a", "b")}, 1, 2)
    expect(got == [["未命名干涉对(组件名读不到)"]], f"数量增量兜底不符：{got}")


def main() -> int:
    tests = [
        test_parse_teeth,
        test_tooth_ratio_readback,
        test_expected_ratio,
        test_rotation_vector,
        test_phase_angles,
        test_new_pairs,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("PASS：T1 齿轮配合离线回归 %d 组全部通过" % len(tests))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())