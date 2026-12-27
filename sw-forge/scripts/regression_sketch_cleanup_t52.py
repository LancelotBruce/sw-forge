# -*- coding: utf-8 -*-
"""T52 离线回归：草图失败路径不得残留半成品、不得把文档卡在草图编辑态（不连 SolidWorks）。

2026-12-28 现场（3D18-H04_v3 副本，T51 验收同件）：
  `build` 的 sketch 步传 `constraints:[{"type":"horizontal","segments":[99]}]`
  （段号写错字段、a/b 缺失）→ 解析走 `int(None)` 抛 `TypeError`；旧代码各步只
  `except SwError`，异常直接穿透——半成品 `草图21` 留在树里（27→28、
  `rollbackCheck.restored:false`），文档停在草图编辑态，之后同文档的草图 op 全被
  `COM_ERROR：草图没开始` 挡死。同一轮还发现 `sketch_on_face` 仍留着 T51 之前的
  盲删写法（`rollback(doc, leftover)`，3 处），会误删最后特征。

本脚本验证：
  - 引用解析对 None / 非整数 / 布尔值一律 `BAD_REQUEST`（不再抛 `TypeError`）；
  - 约束缺 a 时给 `BAD_REQUEST` 并提示段级引用要写在 a/b；
  - `_fail_sketch_stage` 对任意异常都「退草图态 + 只删本次自己的草图 + 归一化异常」，
    诊断（failedStage/cleanup）挂到异常 data 上；
  - 源码里不再有盲删写法，六个草图阶段 + 三个面上草图阶段都走统一收尾。

    python scripts/regression_sketch_cleanup_t52.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import sw_sketch  # noqa: E402
from sw_core import SwError  # noqa: E402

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


class FakeSM:
    """记录 InsertSketch 调用；ActiveSketch 给一个带名字的伪草图。"""

    def __init__(self):
        self.calls = []
        self.ActiveSketch = FakeSketch()

    def InsertSketch(self, flag=True):
        self.calls.append(bool(flag))
        return True


class FakeSketch:
    Name = "草图21"

    def GetName(self):
        return self.Name


def catch(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except Exception as exc:  # noqa: BLE001
        return exc
    return None


def test_ref_none_is_bad_request():
    segs = [[object(), object(), object(), object()]]
    exc = catch(sw_sketch._resolve_constraint_segment, segs, None, "constraints[0].a")
    expect(isinstance(exc, SwError), f"应是 SwError，实际 {exc!r}")
    expect(str(exc).startswith("BAD_REQUEST"), f"应 BAD_REQUEST，实际 {exc}")
    expect("segments" in str(exc), f"提示应提到 segments，实际 {exc}")


def test_ref_bool_and_text_are_bad_request():
    segs = [[object()]]
    for raw in (True, "abc", [1, 2]):
        exc = catch(sw_sketch._resolve_constraint_segment, segs, raw, "constraints[0].b")
        expect(isinstance(exc, SwError) and "BAD_REQUEST" in str(exc),
               f"{raw!r} 应 BAD_REQUEST，实际 {exc!r}")


def test_ref_dict_bad_fields_are_bad_request():
    segs = [[object()]]
    for raw in ({"seg": 0}, {"index": "x"}, {"index": 0, "seg": "y"}):
        exc = catch(sw_sketch._resolve_constraint_segment, segs, raw, "dimensions[0].a")
        expect(isinstance(exc, SwError) and "BAD_REQUEST" in str(exc),
               f"{raw!r} 应 BAD_REQUEST，实际 {exc!r}")


def test_out_of_range_still_bad_request():
    segs = [[object()]]
    exc = catch(sw_sketch._resolve_constraint_segment, segs, 5, "constraints[0].a")
    expect(isinstance(exc, SwError) and "不存在的实体下标" in str(exc), f"越界应报实体下标，实际 {exc!r}")
    exc = catch(sw_sketch._resolve_constraint_segment, segs, {"index": 0, "seg": 9}, "constraints[0].a")
    expect(isinstance(exc, SwError) and "越界" in str(exc), f"段号越界应报越界，实际 {exc!r}")


def test_constraint_missing_a_hints_segments():
    sm = FakeSM()
    doc = FakeDoc(None)
    segs = [[object(), object(), object(), object()]]
    exc = catch(sw_sketch._apply_sketch_constraints, doc, sm, segs,
                [{"type": "horizontal", "segments": [99]}], "草图21")
    expect(isinstance(exc, SwError), f"应是 SwError，实际 {exc!r}")
    expect(str(exc).startswith("BAD_REQUEST"), f"应 BAD_REQUEST，实际 {exc}")
    expect("constraints[0]" in str(exc) and "缺少 a" in str(exc), f"应指出缺 a，实际 {exc}")
    expect("segments" in str(exc), f"应提示 segments 写法，实际 {exc}")


def test_fail_stage_typeerror_is_cleaned_and_wrapped():
    # 现场场景：最后一个特征是基准面3，本次草图叫 草图21 → 不许删，异常要归一化
    doc = FakeDoc(FakeFeat("基准面3", "RefPlane"))
    sm = FakeSM()
    calls = []
    orig = sw_sketch.rollback
    sw_sketch.rollback = lambda d, names: calls.append(list(names))
    try:
        exc = catch(sw_sketch._fail_sketch_stage, doc, sm, "InsertSketch", "草图21",
                    "draw_entities", TypeError("int() argument must be ..."))
    finally:
        sw_sketch.rollback = orig
    expect(isinstance(exc, SwError), f"应归一化成 SwError，实际 {exc!r}")
    expect(str(exc).startswith("SKETCH_STEP_FAILED"), f"应报 SKETCH_STEP_FAILED，实际 {exc}")
    expect("TypeError" in str(exc), f"应保留原始异常类型，实际 {exc}")
    expect(sm.calls == [True], f"应先退出草图态，实际 InsertSketch 调用 {sm.calls!r}")
    expect(calls == [], f"不应删基准面，实际 {calls!r}")
    data = getattr(exc, "data", None) or {}
    expect(data.get("failedStage") == "draw_entities", f"应带 failedStage，实际 {data!r}")
    expect(data.get("cleanup", {}).get("reason") == "NAME_MISMATCH",
           f"cleanup 应为 NAME_MISMATCH 跳过，实际 {data!r}")


def test_fail_stage_sw_error_keeps_message_and_attaches_diag():
    doc = FakeDoc(FakeFeat("基准面3", "RefPlane"))
    sm = FakeSM()
    original = SwError("BAD_REQUEST：原始消息")
    exc = catch(sw_sketch._fail_sketch_stage, doc, sm, "InsertSketch", "草图21",
                "constraints", original)
    expect(exc is original, f"SwError 应原样复用，实际 {exc!r}")
    expect(str(exc) == "BAD_REQUEST：原始消息", f"消息不应被改写，实际 {exc}")
    data = getattr(exc, "data", None) or {}
    expect(data.get("failedStage") == "constraints", f"应带 failedStage，实际 {data!r}")


def test_fail_stage_deletes_own_sketch():
    doc = FakeDoc(FakeFeat("草图21", "ProfileFeature"))
    sm = FakeSM()
    calls = []
    orig = sw_sketch.rollback
    sw_sketch.rollback = lambda d, names: calls.append(list(names))
    try:
        exc = catch(sw_sketch._fail_sketch_stage, doc, sm, "InsertSketch", "草图21",
                    "draw_entities", TypeError("boom"))
    finally:
        sw_sketch.rollback = orig
    expect(calls == [["草图21"]], f"应删本次自己的草图，实际 {calls!r}")
    expect(getattr(exc, "data", {}).get("cleanup", {}).get("action") == "deleted",
           f"cleanup 应为 deleted，实际 {getattr(exc, 'data', None)!r}")


def test_source_uses_unified_cleanup():
    src = SKETCH_PY.read_text(encoding="utf-8")
    expect("rollback(doc, leftover)" not in src, "仍有盲删写法 rollback(doc, leftover)（sketch_face）")
    expect('rollback(doc, [str(_value(junk, "Name"))])' not in src, "仍有盲删写法（GetLastFeatureAdded）")
    # 六个 sketch 阶段 + 三个 sketch_face 阶段 + 定义处
    expect(src.count("_fail_sketch_stage(") == 10,
           "应有一处定义 + 九处调用，实际 %d" % src.count("_fail_sketch_stage("))
    for tag in ("project_entities", "draw_entities", "sketch_rotate", "constraints",
                "dimensions", "pattern", "sketch_face.draw_entities",
                "sketch_face.constraints", "sketch_face.dimensions"):
        expect('"%s"' % tag in src, f"缺少收尾阶段标签 {tag}")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"结果：{len(tests)} 项 ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
