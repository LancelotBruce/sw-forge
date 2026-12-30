# -*- coding: utf-8 -*-
"""build 全步静态预检 + 非 SwError 异常回滚离线回归（不连 SolidWorks）。

覆盖：
  - build_spec 全字段/类型/枚举/嵌套校验，所有 op 的合法步骤可通过；
  - plan_gate.preflight 拒绝第 2 步坏字段，且不会调用 handler / 建特征；
  - sw_feature.build 遇到非 SwError 异常也回滚已建特征，返回 failedStep /
    rolled_back / rollbackResidual / rollbackCheck；
  - 回滚残留会如实报告，回滚自身异常不覆盖主错误；
  - atomic=false 不回滚；正常 build 回包字段保持兼容。

    python scripts/regression_build_preflight_rollback.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import build_spec  # noqa: E402
import plan_gate  # noqa: E402
import forge_fakes as fakes  # noqa: E402  统一替身层（scripts/ 已在 sys.path[0]）
import sw_feature  # noqa: E402
from sw_core import SwError  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, substr):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        expect(substr in str(exc), f"error message {str(exc)!r} missing {substr!r}")
        return exc
    raise AssertionError(f"expected exception containing {substr!r}")


def bad_spec(case):
    try:
        build_spec.validate_build_steps(case)
    except build_spec.BuildSpecError:
        return
    raise AssertionError(f"expected BuildSpecError for {case!r}")


VALID_STEPS = [
    {"op": "sketch", "on": "front", "entities": [{"type": "circle", "r": 5}]},
    {"op": "plane", "on": "front", "distance": 20, "flip": True},
    {"op": "plane", "curve": "Curve1", "point": [1, 2, 3]},
    {"op": "extrude", "depth": 10, "end": "blind", "draft": 2},
    {"op": "cut", "sketch": "Sketch1", "end": "through_all_both",
     "flipSide": True, "one_way": True},
    {"op": "extrude", "depth": 3, "thin": True, "thickness": 1,
     "thickness2": 2, "thin_type": "two_direction"},
    {"op": "revolve", "angle": 360, "thin": True, "thickness": 1},
    {"op": "loft", "profiles": ["Sketch1", "Sketch2"], "guides": ["Guide1"],
     "keep_tangency": True, "guide_influence": 2},
    {"op": "sweep", "profile": "Sketch1", "path": "Path1", "twist": 8,
     "twist_angle_deg": 90},
    {"op": "sketch", "entities": [{"type": "line", "a": [0, 0], "b": [1, 1]}],
     "constraints": [{"type": "horizontal", "a": 0}], "dimensions": [],
     "pattern": {"cols": 2, "rows": 1, "dx": 10}, "rotateDeg": 45},
]


def sketch_step(doc, **kwargs):
    """替身 sketch 步：往树里塞一个草图特征再回落包（不依赖 add_feature 的返回值真假）。"""
    name = kwargs.get("name") or "Sketch1"
    fakes.add_feature(doc, name, "ProfileFeature")
    return {"name": name, "type": "sketch"}


def make_doc():
    """统一替身零件：空树但入口可读（planes=False），实体数走 solid_bodies。

    这样 build 写前预检不会把"读不到树"和"空树"混为一谈；特征树改动统一用
    fakes.add_feature / has_feature / drop_feature / feature_names 按名字口径操作。
    """
    return fakes.part_doc(title="Fake.Part", box_mm=(0.0, 0.0, 0.0, 120.0, 80.0, 40.0),
                          solid_bodies=0, planes=False)


def with_patches(patches, fn):
    old = {name: getattr(sw_feature, name) for name in patches}
    try:
        for name, value in patches.items():
            setattr(sw_feature, name, value)
        return fn()
    finally:
        for name, value in old.items():
            setattr(sw_feature, name, value)


def main():
    summary = build_spec.validate_build_steps(VALID_STEPS)
    expect(summary["steps"] == len(VALID_STEPS), summary)
    expect(summary["stepOps"][0] == "sketch" and summary["stepOps"][-1] == "sketch", summary)

    bad_spec([])
    bad_spec([{"op": "sketch", "entities": [{"type": "circle"}]}] * 61)
    bad_spec([{"op": "unknown"}])
    bad_spec(["not-dict"])
    bad_spec([{"op": "sketch", "entities": []}])
    bad_spec([{"op": "sketch", "entities": [{"r": 5}]}])
    bad_spec([{"op": "sketch", "entities": [{"type": "circle"}], "constraints": {}}])
    bad_spec([{"op": "sketch", "entities": [{"type": "circle"}], "foo": 1}])
    bad_spec([{"op": "plane", "on": "front", "distance": 0}])
    bad_spec([{"op": "plane", "curve": "Curve1"}])
    bad_spec([{"op": "plane", "curve": "Curve1", "point": [1, 2]}])
    bad_spec([{"op": "extrude", "depth": "10"}])
    bad_spec([{"op": "extrude", "depth": True}])
    bad_spec([{"op": "extrude", "end": "sideways"}])
    bad_spec([{"op": "extrude", "thin_type": "weird"}])
    bad_spec([{"op": "extrude", "flip_side": "yes"}])
    bad_spec([{"op": "extrude", "direction": [1, 2]}])
    bad_spec([{"op": "cut", "foo": 1}])
    bad_spec([{"op": "revolve", "angle": 0}])
    bad_spec([{"op": "revolve", "angle": 361}])
    bad_spec([{"op": "loft", "profiles": "Sketch1"}])
    bad_spec([{"op": "loft", "guide_influence": 3}])
    bad_spec([{"op": "sweep", "twist": "8"}])
    bad_spec([{"op": "sweep", "twist_angle_deg": "90"}])

    # 省略 sketch 是合法用法：取最后一张草图（与 build.js / 后端一致）。
    build_spec.validate_build_steps([
        {"op": "sketch", "entities": [{"type": "circle"}]},
        {"op": "extrude", "depth": 10},
    ])

    good_plan = plan_gate.preflight(
        "build", {"doc": "Fake.Part", "steps": VALID_STEPS}, {"title": "Fake.Part"})
    expect(good_plan["plan"] is True and good_plan["summary"]["steps"] == len(VALID_STEPS),
           good_plan)
    expect(good_plan["checks"].get("buildSteps") is True, good_plan)

    bad_steps = [
        {"op": "sketch", "entities": [{"type": "circle"}]},
        {"op": "extrude", "depth": 10, "foo": 1},
    ]
    expect_raises(
        lambda: plan_gate.preflight("build", {"doc": "Fake.Part", "steps": bad_steps},
                                    {"title": "Fake.Part"}),
        "build 预检：第 2 步 extrude 含有不支持的字段：foo",
    )

    # 典型误写 depth_mm：必须报错并给出最近合法字段 depth，不能静默走默认值。
    try:
        build_spec.validate_build_steps([{"op": "extrude", "depth_mm": 12}])
    except build_spec.BuildSpecError as exc:
        msg = str(exc)
        expect("depth_mm" in msg and "是否想写 depth？" in msg, msg)
    else:
        raise AssertionError("depth_mm should be rejected")
    expect_raises(
        lambda: plan_gate.preflight(
            "build", {"doc": "Fake.Part", "steps": [{"op": "extrude", "depth_mm": 12}]},
            {"title": "Fake.Part"}),
        "是否想写 depth？",
    )

    doc = make_doc()
    calls = {"sketch": 0}

    def fake_sketch(doc, **kwargs):
        calls["sketch"] += 1
        name = f"Sketch{calls['sketch']}"
        fakes.add_feature(doc, name, "ProfileFeature")
        return {"name": name, "type": "sketch"}

    # 预检失败必须在任何建模调用之前发生。
    no_rollback = {"called": False}
    with_patches({
        "_require_part": lambda doc, what: None,
        "sketch": fake_sketch,
        "rollback": lambda doc, names: no_rollback.__setitem__("called", True) or [],
    }, lambda: expect_raises(
        lambda: sw_feature.build(doc, bad_steps), "BAD_REQUEST"))
    expect(calls["sketch"] == 0, f"validation ran too late: {calls}")
    expect(not no_rollback["called"], "rollback should not run when preflight rejects")

    # --- P2：build 草图名写前预检（缺失名提前拦下，不写不带回滚） ---
    pre_doc = make_doc()
    pre_doc.feature_nodes = [("草图1", "ProfileFeature"), ("草图3", "ProfileFeature"), ("草图5", "ProfileFeature")]
    pre_calls = {"extrude": 0, "rollback": 0}

    def pre_tree(doc):
        return [(n, k, None) for n, k in getattr(doc, "feature_nodes", [])]

    def pre_extrude(doc, **kwargs):
        pre_calls["extrude"] += 1
        return {"name": "Boss1", "type": "extrude"}

    pre = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "tree_items": pre_tree,
        "extrude": pre_extrude,
        "rollback": lambda doc, names: pre_calls.__setitem__("rollback", pre_calls["rollback"] + 1) or [],
    }, lambda: sw_feature.build(pre_doc, [
        {"op": "extrude", "depth": 10, "sketch": "草图4"},
    ]))
    expect(pre["ok"] is False and pre["precheck"] is True, pre)
    expect("SKETCH_NOT_FOUND" in pre["error"], pre)
    expect("最接近：草图5" in pre["error"], pre)
    expect("可用草图：草图1、草图3、草图5" in pre["error"], pre)
    expect("省略 sketch" in pre["error"], pre)
    expect(pre["failedStep"] == {"index": 1, "op": "extrude"}, pre)
    expect(pre["availableSketches"] == ["草图1", "草图3", "草图5"], pre)
    expect(pre["suggestedSketches"][0] == "草图5", pre)
    expect(pre["created"] == [] and pre_calls["extrude"] == 0 and pre_calls["rollback"] == 0, pre_calls)

    # 省略 sketch 仍取最新草图（草图5），不被预检误伤。
    omit_doc = make_doc()
    omit_doc.feature_nodes = [("草图1", "ProfileFeature"), ("草图5", "ProfileFeature")]
    omit_calls = []
    omit = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "geometry_snapshot": lambda doc: {"volume_mm3": 7.5},
        "tree_items": pre_tree,
        "extrude": lambda doc, **kw: (omit_calls.append(kw.get("sketch_name")) or
                                      {"name": "Boss1", "type": "extrude"}),
        "rollback": lambda doc, names: [],
    }, lambda: sw_feature.build(omit_doc, [{"op": "extrude", "depth": 10}]))
    expect(omit["ok"] is True, omit)
    expect(omit_calls == [""], omit_calls)

    # 同批前面有 sketch 步：真实生成 草图5 后，下一步显式写 草图4 才被拦（带可用/最近提示），并正常回滚。
    rt_doc = make_doc()
    rt_doc.feature_nodes = [("草图1", "ProfileFeature")]
    rt_rb = []

    def rt_sketch(doc, **kwargs):
        doc.feature_nodes.append(("草图5", "ProfileFeature"))
        return {"name": "草图5", "type": "sketch"}

    def rt_rollback(doc, names):
        rt_rb.append(list(names))
        for name in list(names):
            doc.feature_nodes = [x for x in doc.feature_nodes if x[0] != name]
        return list(names)

    rt = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "geometry_snapshot": lambda doc: {"volume_mm3": 0.0},
        "tree_items": pre_tree,
        "sketch": rt_sketch,
        "extrude": pre_extrude,
        "rollback": rt_rollback,
    }, lambda: sw_feature.build(rt_doc, [
        {"op": "sketch", "entities": [{"type": "circle"}]},
        {"op": "extrude", "depth": 10, "sketch": "草图4"},
    ]))
    expect(rt["ok"] is False and rt.get("sketchRefError") is True, rt)
    expect("最接近：草图5" in rt["error"] and "可用草图：草图1、草图5" in rt["error"], rt)
    expect(rt["failedStep"] == {"index": 2, "op": "extrude"}, rt)
    expect(rt_rb == [["草图5"]], rt_rb)
    expect(pre_calls["extrude"] == 0, "runtime 预检失败不应进入 extrude")
    # 特征树瞬间读取失败：不把正常 build 误拦，留给对应 op 自己解析。
    tr_doc = make_doc()
    tr = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "geometry_snapshot": lambda doc: {"volume_mm3": 1.0},
        "tree_items": lambda doc: (_ for _ in ()).throw(RuntimeError("tree busy")),
        "extrude": lambda doc, **kw: {"name": "Boss1", "type": "extrude"},
        "rollback": lambda doc, names: [],
    }, lambda: sw_feature.build(tr_doc, [
        {"op": "extrude", "depth": 10, "sketch": "草图4"},
    ]))
    expect(tr["ok"] is True, "树读取失败应跳过预检而不是误拦正常 build: %r" % (tr,))
    # 正常 build 兼容：省略 sketch 用默认草图；回包字段保持。
    success_calls = {"extrude": 0}

    def fake_extrude_ok(doc, **kwargs):
        success_calls["extrude"] += 1
        fakes.add_feature(doc, "Boss1")
        doc.solid_bodies = 1
        return {"name": "Boss1", "type": "extrude", "depth": kwargs.get("depth_mm")}

    ok_doc = make_doc()
    calls["sketch"] = 0
    ok = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "geometry_snapshot": lambda doc: {"volume_mm3": 7.5},
        "sketch": fake_sketch,
        "extrude": fake_extrude_ok,
        "rollback": lambda doc, names: [],
    }, lambda: sw_feature.build(ok_doc, [
        {"op": "sketch", "entities": [{"type": "circle"}]},
        {"op": "extrude", "depth": 10},
    ]))
    expect(ok["ok"] is True and ok["doc"] == "Fake.Part", ok)
    expect(ok["newFeatures"] == ["Sketch1", "Boss1"], ok)
    expect([c.get("step") for c in ok["created"]] == [1, 2], ok)
    expect(ok["volume_mm3"] == 7.5 and "failedStep" not in ok, ok)

    # 第 3 步非 SwError 异常：前两步已建特征要回滚，回包给足审计字段。
    rb_calls = []

    def fake_rollback(doc, names):
        rb_calls.append(list(names))
        removed = []
        for name in reversed(names):
            if fakes.drop_feature(doc, name):
                removed.append(name)
        doc.solid_bodies = 0
        return removed

    fail_doc = make_doc()
    calls["sketch"] = 0
    ext_calls = {"n": 0}

    def fake_extrude_fail_second(doc, **kwargs):
        ext_calls["n"] += 1
        if ext_calls["n"] == 1:
            fakes.add_feature(doc, "Boss1")
            doc.solid_bodies = 1
            return {"name": "Boss1", "type": "extrude"}
        raise TypeError("模拟非 SwError 参数异常")

    fail = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "geometry_snapshot": lambda doc: {"volume_mm3": 0.0},
        "sketch": fake_sketch,
        "extrude": fake_extrude_fail_second,
        "rollback": fake_rollback,
        "find_feature": lambda doc, name: {"name": name} if fakes.has_feature(doc, name) else None,
    }, lambda: sw_feature.build(fail_doc, [
        {"op": "sketch", "entities": [{"type": "circle"}]},
        {"op": "extrude", "depth": 10},
        {"op": "extrude", "depth": 5},
    ]))
    expect(fail["ok"] is False, fail)
    expect("BUILD_FAILED：TypeError:" in fail["error"], fail)
    expect(fail["errorType"] == "TypeError", fail)
    expect(fail["failedStep"] == {"index": 3, "op": "extrude"}, fail)
    expect(rb_calls == [["Sketch1", "Boss1"]], rb_calls)
    expect(set(fail["rolled_back"]) == {"Sketch1", "Boss1"}, fail)
    expect(fail["rollbackResidual"] == [], fail)
    expect(fail["rollbackCheck"]["before"] == {"features": 0, "solids": 0}, fail)
    expect(fail["rollbackCheck"]["after"] == {"features": 0, "solids": 0}, fail)
    expect(fail["rollbackCheck"]["restored"] is True, fail)
    expect("回滚后回读" in fail["geometryNote"], fail)

    # 回滚残留/回滚异常：不覆盖主错误，rollbackResidual 如实报。
    residual_doc = make_doc()
    call_n = {"n": 0}

    def fake_extrude_once_then_fail(doc, **kwargs):
        call_n["n"] += 1
        if call_n["n"] == 1:
            fakes.add_feature(doc, "Boss1")
            return {"name": "Boss1", "type": "extrude"}
        raise ValueError("second step broke")

    def leaky_rollback(doc, names):
        raise RuntimeError("delete failed")

    leak = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "geometry_snapshot": lambda doc: {"volume_mm3": 0.0},
        "sketch": sketch_step,
        "extrude": fake_extrude_once_then_fail,
        "rollback": leaky_rollback,
        "find_feature": lambda doc, name: {"name": name} if fakes.has_feature(doc, name) else None,
    }, lambda: sw_feature.build(residual_doc, [
        {"op": "sketch", "entities": [{"type": "circle"}]},
        {"op": "extrude", "depth": 10},
        {"op": "extrude", "depth": 5},
    ]))
    expect(leak["ok"] is False and "BUILD_FAILED：ValueError" in leak["error"], leak)
    expect("rollbackError" in leak and "delete failed" in leak["rollbackError"], leak)
    expect(leak["rolled_back"] == [], leak)
    expect(set(leak["rollbackResidual"]) == {"Sketch1", "Boss1"}, leak)
    expect(leak["rollbackCheck"]["restored"] is False, leak)

    # atomic=false：不回滚，但同样给出 failedStep。
    no_atomic_doc = make_doc()
    call_n2 = {"n": 0}

    def fake_extrude_once_then_fail2(doc, **kwargs):
        call_n2["n"] += 1
        if call_n2["n"] == 1:
            fakes.add_feature(doc, "Boss1")
            return {"name": "Boss1", "type": "extrude"}
        raise RuntimeError("keep partial")

    no_atomic = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "geometry_snapshot": lambda doc: {"volume_mm3": 0.0},
        "sketch": sketch_step,
        "extrude": fake_extrude_once_then_fail2,
        "rollback": lambda doc, names: no_rollback.__setitem__("called", True) or [],
    }, lambda: sw_feature.build(no_atomic_doc, [
        {"op": "sketch", "entities": [{"type": "circle"}]},
        {"op": "extrude", "depth": 10},
        {"op": "extrude", "depth": 5},
    ], atomic=False))
    expect(no_atomic["ok"] is False and no_atomic["failedStep"]["index"] == 3, no_atomic)
    expect("rolled_back" not in no_atomic and "rollbackCheck" not in no_atomic, no_atomic)
    expect(not no_rollback["called"], "atomic=false must not call rollback")
    expect(set(fakes.feature_names(no_atomic_doc)) == {"Sketch1", "Boss1"}, fakes.feature_names(no_atomic_doc))

    # SwError 保持原文，不被 BUILD_FAILED 前缀包裹。
    sw_doc = make_doc()

    def fake_extrude_sw_error(doc, **kwargs):
        raise SwError("COM_ERROR：模拟 COM 失败")

    sw_fail = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "geometry_snapshot": lambda doc: {"volume_mm3": 0.0},
        "sketch": lambda doc, **kw: {"name": "Sketch1", "type": "sketch"},
        "extrude": fake_extrude_sw_error,
        "rollback": lambda doc, names: [],
        "find_feature": lambda doc, name: None,
    }, lambda: sw_feature.build(sw_doc, [
        {"op": "sketch", "entities": [{"type": "circle"}]},
        {"op": "extrude", "depth": 10},
    ]))
    expect(sw_fail["error"] == "COM_ERROR：模拟 COM 失败", sw_fail)
    expect(sw_fail["errorType"] == "SwError" and sw_fail["failedStep"]["index"] == 2, sw_fail)

    # ops_document.build：内层 ok:false 必须转 SwError 透传外层失败，失败报告留在 data。
    import forge_server  # noqa: F401  # 注册 sw_forge_runtime 别名（forge_server 自身）
    import ops_document
    import recorder

    orig_sw = ops_document._sw
    orig_target = ops_document._target_doc
    orig_build = ops_document.sw_com.build
    try:
        ops_document._sw = lambda args: object()
        ops_document._target_doc = lambda sw, args: object()
        bad_report = {
            "ok": False,
            "error": "COM_ERROR：模拟拉伸失败",
            "failedStep": {"index": 2, "op": "extrude"},
            "created": [{"step": 1, "name": "Sketch1"}],
            "rolled_back": ["Sketch1"],
        }
        ops_document.sw_com.build = lambda doc, steps, atomic=True: dict(bad_report)
        exc = expect_raises(
            lambda: ops_document.build({
                "doc": "Fake",
                "steps": [{"op": "sketch"}, {"op": "extrude"}],
            }),
            "COM_ERROR：模拟拉伸失败",
        )
        expect(isinstance(exc, SwError), type(exc))
        expect(exc.data == bad_report, exc.data)

        good_report = {"ok": True, "created": [{"step": 1, "name": "Sketch2"}]}
        ops_document.sw_com.build = lambda doc, steps, atomic=True: dict(good_report)
        expect(ops_document.build({"doc": "Fake", "steps": [{"op": "sketch"}]}) == good_report,
               "build 成功结果不应被改写")
    finally:
        ops_document._sw = orig_sw
        ops_document._target_doc = orig_target
        ops_document.sw_com.build = orig_build

    # recorder：失败 build 的 step 行不能把已被原子回滚的草图记成 ok:true。
    writes = []
    orig_write = recorder._write
    recorder._write = lambda obj: writes.append(obj) or True
    try:
        recorder.record_op(
            "build",
            {"doc": "Fake.Part", "steps": [
                {"op": "sketch", "on": "front"},
                {"op": "extrude", "depth": 8},
            ]},
            {
                "ok": False,
                "code": "COM_ERROR",
                "message": "模拟拉伸失败",
                "data": {
                    "ok": False,
                    "error": "COM_ERROR：模拟拉伸失败",
                    "created": [{"step": 1, "name": "Sketch1"}],
                    "rolled_back": ["Sketch1"],
                },
            },
            time.perf_counter(),
        )
    finally:
        recorder._write = orig_write
    steps = [x for x in writes if x.get("kind") == "step"]
    expect(len(steps) == 2, steps)
    expect(all(s["ok"] is False for s in steps), steps)
    expect(steps[0]["feature"] == "Sketch1", steps[0])
    ops_rows = [x for x in writes if x.get("kind") == "op"]
    expect(len(ops_rows) == 1 and ops_rows[0]["ok"] is False
           and ops_rows[0]["code"] == "COM_ERROR", ops_rows)

    print("PASS regression_build_preflight_rollback (validation + preflight + 5 build cases + bridge/report/log mapping)")


if __name__ == "__main__":
    main()