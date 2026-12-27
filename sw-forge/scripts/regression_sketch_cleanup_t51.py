# -*- coding: utf-8 -*-
"""T51 离线回归：草图失败清理不得误删既有基准面（不连 SolidWorks）。

2026-12-28 现场（3D18-H04_v3 副本，复现两次）：`build` 的 sketch 步传坏参时，
草图实体还没进树，`Extension.GetLastFeatureAdded` 返回的是刚选中的**基准面**，
旧的盲删清理把它当半成品草图 `rollback` 掉——用户既有基准面被删，
`rollbackCheck` 43→42、`restored:false`。

本脚本验证 `sw_sketch._rollback_sketch_if_ours` 的两道护栏：
  - 名字必须等于本次 `ActiveSketch` 名（`NAME_MISMATCH` 跳过）；
  - `GetTypeName2` 必须含 profile/sketch/草图（`NOT_SKETCH` 跳过，读不到类型也跳过）；
  - 只有两验都过才真删；空名字直接不动作；
  - 源码里不再存在盲删写法（`rollback(doc, [str(_value(junk, "Name"))])`）。

    python scripts/regression_sketch_cleanup_t51.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import sw_sketch  # noqa: E402

SKETCH_PY = ROOT / "packages/core/py/sw_sketch.py"


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeFeat:
    """伪特征：Name 是属性、GetTypeName2 是方法（与 COM 一致，_value 才能正确取值）。"""

    def __init__(self, name, type_name="ProfileFeature", raise_type=False):
        self.Name = name
        self._type_name = type_name
        self._raise_type = raise_type

    def GetTypeName2(self):
        if self._raise_type:
            raise RuntimeError("COM 读类型失败")
        return self._type_name


class FakeExt:
    def __init__(self, feat):
        self._feat = feat

    def GetLastFeatureAdded(self):
        return self._feat


class FakeDoc:
    def __init__(self, feat):
        self.Extension = FakeExt(feat)


def with_rollback_spy(feat, sketch_name, what="unit"):
    calls = []
    orig = sw_sketch.rollback
    sw_sketch.rollback = lambda doc, names: calls.append(list(names))
    try:
        diag = sw_sketch._rollback_sketch_if_ours(FakeDoc(feat), sketch_name, what=what)
    finally:
        sw_sketch.rollback = orig
    return diag, calls


def test_plane_mismatch_is_not_deleted():
    # 现场 bug 场景：最后一个特征是“基准面3”，本次草图叫“草图7”
    diag, calls = with_rollback_spy(FakeFeat("基准面3", "RefPlane"), "草图7", "draw_entities")
    expect(calls == [], f"不应调用 rollback，实际 {calls!r}")
    expect(diag and diag["action"] == "skip", f"应跳过，实际 {diag!r}")
    expect(diag["reason"] == "NAME_MISMATCH", f"原因应为 NAME_MISMATCH，实际 {diag!r}")
    expect(diag["lastFeature"] == "基准面3", f"应回传最后特征名，实际 {diag!r}")


def test_same_name_wrong_type_is_not_deleted():
    # 名字撞上但类型不是草图（防御：别只信名字）
    diag, calls = with_rollback_spy(FakeFeat("草图7", "RefPlane"), "草图7")
    expect(calls == [], f"不应调用 rollback，实际 {calls!r}")
    expect(diag["action"] == "skip" and diag["reason"] == "NOT_SKETCH", f"应 NOT_SKETCH，实际 {diag!r}")
    expect(diag["typeName"] == "RefPlane", f"应回传类型，实际 {diag!r}")


def test_type_read_failure_is_not_deleted():
    # 读不到类型时按“不是草图”处理，宁可留半成品也不误删
    diag, calls = with_rollback_spy(FakeFeat("草图7", raise_type=True), "草图7")
    expect(calls == [], f"不应调用 rollback，实际 {calls!r}")
    expect(diag["action"] == "skip" and diag["reason"] == "NOT_SKETCH", f"应 NOT_SKETCH，实际 {diag!r}")


def test_own_sketch_is_deleted():
    for tname in ("ProfileFeature", "Sketch"):
        diag, calls = with_rollback_spy(FakeFeat("草图7", tname), "草图7")
        expect(calls == [["草图7"]], f"{tname} 应真删，实际 {calls!r}")
        expect(diag["action"] == "deleted", f"应 deleted，实际 {diag!r}")


def test_empty_name_is_noop():
    diag, calls = with_rollback_spy(FakeFeat("基准面3", "RefPlane"), "")
    expect(diag is None, f"空名字应返回 None，实际 {diag!r}")
    expect(calls == [], f"不应调用 rollback，实际 {calls!r}")


def test_no_feature_added_is_noop():
    diag, calls = with_rollback_spy(None, "草图7")
    expect(diag is None, f"没取到特征应返回 None，实际 {diag!r}")
    expect(calls == [], f"不应调用 rollback，实际 {calls!r}")


def test_source_has_no_blind_cleanup():
    src = SKETCH_PY.read_text(encoding="utf-8")
    expect('rollback(doc, [str(_value(junk, "Name"))])' not in src,
           "源码里仍有盲删写法 rollback(doc, [str(_value(junk, \"Name\"))])")
    # T52 起失败收尾统一走 _fail_sketch_stage（内部调守卫），所以守卫生成点收缩为
    # 「定义 + 一处调用」；判据改成：无盲删 + 收尾点齐全（见 regression_sketch_cleanup_t52.py）。
    expect("rollback(doc, leftover)" not in src,
           "源码里仍有盲删写法 rollback(doc, leftover)")
    expect(src.count("_rollback_sketch_if_ours(") == 2,
           "应有一处定义 + 一处调用（经 _fail_sketch_stage），实际 %d"
           % src.count("_rollback_sketch_if_ours("))
    expect(src.count("_fail_sketch_stage(") == 10,
           "应有一处定义 + 九处阶段收尾调用，实际 %d" % src.count("_fail_sketch_stage("))


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"结果：{len(tests)} 项 ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
