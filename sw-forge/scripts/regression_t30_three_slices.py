"""T30 第三批切片回归：闭合预检推广（revolve/extrude_thin）+ 筋材料侧预检 + 二次镜像预检。

离线，不连 SolidWorks。三个切片各一条主线：

1. ``sw_feature.contour_gate``：同一份轮廓闭合读数在四种场合的决策——
   实体拉伸式（block）、薄壁（warn，开口是常态）、旋转有中心线（warn，靠轴成面）、
   旋转确认无中心线（block）；``closed=None`` 一律 pass，读不到不冒充未闭合。
2. ``sw_feature.rib_material_precheck``：沿草图平面法向 ±n 从段中点打射线，
   报两侧有料事实；**只提示不阻断**（policy 恒 warn）。
3. ``ops_mirror.mirror_of_mirror_report``：目标特征已是 ``MirrorPattern`` /
   「镜向N」时判为二次镜像，供 ``MIRROR_OF_MIRROR`` 写前阻断。

用法：
    D:\\Python\\python.exe scripts\\regression_t30_three_slices.py
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "packages" / "core" / "py"
FEATURE = ROOT / "packages" / "feature" / "py"
for _p in (str(CORE), str(FEATURE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

if "sw_forge_runtime" not in sys.modules:
    _rt = types.ModuleType("sw_forge_runtime")
    _rt._sw = lambda *a, **k: None
    _rt._target_doc = lambda *a, **k: None
    _rt._need = lambda *a, **k: None
    _rt._abs_path = lambda p: p
    _rt._extension_save_as = lambda *a, **k: None
    _rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = _rt

import sw_feature  # noqa: E402
import ops_mirror  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


CLOSED = {"closed": True, "openEndpointCount": 0, "openEndpoints": []}
OPEN3 = {"closed": False, "openEndpointCount": 3,
         "openEndpoints": [[0, 0], [10, 0], [10, 10]]}
UNKNOWN = {"closed": None, "openEndpointCount": 0, "openEndpoints": []}


# ---------------------------------------------------------------- contour_gate

def test_contour_gate_closed_and_unknown_pass():
    for contour, note in ((CLOSED, "闭合"), (UNKNOWN, "读不到")):
        gate = sw_feature.contour_gate(contour, op="revolve")
        expect(gate["decision"] == "pass", "%s 应 pass，实际 %s" % (note, gate["decision"]))
        expect(gate["code"] == "", "%s 不应给错误码" % note)
    # 空轮廓（None/{}）等价于读不到
    gate = sw_feature.contour_gate({}, op="extrude")
    expect(gate["decision"] == "pass" and gate["closed"] is None, "空字典应按读不到处理")


def test_contour_gate_thin_is_warn():
    gate = sw_feature.contour_gate(OPEN3, thin=True, op="extrude_thin")
    expect(gate["decision"] == "warn", "薄壁开口应只警告")
    expect(gate["code"] == "CONTOUR_OPEN_THIN", "薄壁码不对：%s" % gate["code"])
    expect(gate["openEndpointCount"] == 3, "断口数应原样带出")
    # 薄壁切除同理
    gate2 = sw_feature.contour_gate(OPEN3, thin=True, op="cut_thin")
    expect(gate2["decision"] == "warn" and gate2["code"] == "CONTOUR_OPEN_THIN",
           "薄壁切除也应只警告")


def test_contour_gate_revolve_axis_dependent():
    with_axis = sw_feature.contour_gate(OPEN3, op="revolve", has_centerline=True)
    expect(with_axis["decision"] == "warn", "有中心线应只警告（半剖轮廓合法）")
    expect(with_axis["code"] == "CONTOUR_OPEN_AXIS_DEPENDENT",
           "有中心线码不对：%s" % with_axis["code"])
    unknown_axis = sw_feature.contour_gate(OPEN3, op="revolve", has_centerline=None)
    expect(unknown_axis["decision"] == "warn", "中心线状态未知应只警告")
    expect(unknown_axis["code"] == "CONTOUR_OPEN_AXIS_UNKNOWN",
           "未知码不对：%s" % unknown_axis["code"])


def test_contour_gate_revolve_without_axis_blocks():
    gate = sw_feature.contour_gate(OPEN3, op="revolve", has_centerline=False)
    expect(gate["decision"] == "block", "无中心线 + 开口应写前阻断")
    expect(gate["code"] == "CONTOUR_NOT_CLOSED", "阻断码不对：%s" % gate["code"])
    expect(gate["openEndpointCount"] == 3 and len(gate["openEndpoints"]) == 3,
           "阻断时应带断口坐标")


def test_contour_gate_extrude_still_blocks():
    # 实体拉伸的既有口径不变
    gate = sw_feature.contour_gate(OPEN3, op="extrude")
    expect(gate["decision"] == "block", "实体拉伸开口应阻断")
    gate_cut = sw_feature.contour_gate(OPEN3, op="cut")
    expect(gate_cut["decision"] == "block", "实体切除开口应阻断")
    # thin=True 优先于 op，实体拉伸加 thin（=薄壁拉伸）走警告
    gate_thin = sw_feature.contour_gate(OPEN3, thin=True, op="extrude")
    expect(gate_thin["decision"] == "warn", "thin 优先，应降级为警告")


# ---------------------------------------------------------------- rib 材料侧

FRAME = {"origin_mm": [0.0, 0.0, 0.0], "u": [1.0, 0.0, 0.0],
         "v": [0.0, 1.0, 0.0], "n": [0.0, 0.0, 1.0]}


def _fake_pack(segments):
    return {"centerlines": [], "profile": segments}


def _patch(segments, ray):
    """把段读数与射线探测换成假实现，返回 recover 函数。"""
    orig_pack = sw_feature._sketch_profile_segments_mm
    orig_ray = getattr(sw_feature, "_ray_hits_face", None)
    sw_feature._sketch_profile_segments_mm = lambda profile: _fake_pack(segments)
    sw_feature._ray_hits_face = ray

    def restore():
        sw_feature._sketch_profile_segments_mm = orig_pack
        if orig_ray is None:
            try:
                del sw_feature._ray_hits_face
            except AttributeError:
                pass
        else:
            sw_feature._ray_hits_face = orig_ray
    return restore


SEG = {"from": [0.0, 0.0], "to": [20.0, 0.0], "lengthMm": 20.0}


def test_rib_material_both_sides():
    restore = _patch([SEG], lambda doc, origin, direction, eps_mm=0.05: True)
    try:
        rep = sw_feature.rib_material_precheck(None, object(), FRAME)
    finally:
        restore()
    expect(rep["performed"] is True, "应给出可量结果")
    expect(rep["sidesWithMaterial"] == "both", "两侧都有料应为 both：%s" % rep["sidesWithMaterial"])
    expect(rep["segmentCount"] == 1 and rep["probedCount"] == 1, "段数/探测数不对")
    # 中点应是草图中点投到模型：局部 (10, 0) → 世界 (10, 0, 0)
    expect(rep["samples"][0]["mid"] == [10.0, 0.0, 0.0], "中点换算不对：%s" % rep["samples"][0]["mid"])
    expect(rep["samples"][0]["normal"] == [0.0, 0.0, 1.0], "法向不对")
    expect(rep["policy"] == "warn" and rep["advisoryOnly"] is True, "必须只提示不阻断")


def test_rib_material_single_side_and_none():
    # 只有 +n 侧有料
    restore = _patch([SEG], lambda doc, o, d, eps_mm=0.05: d[2] > 0)
    try:
        rep = sw_feature.rib_material_precheck(None, object(), FRAME)
    finally:
        restore()
    expect(rep["sidesWithMaterial"] == "plus", "应判 +n 侧：%s" % rep["sidesWithMaterial"])
    expect(rep["sidePlusHitCount"] == 1 and rep["sideMinusHitCount"] == 0, "命中计数不对")
    expect(any("reverse_thickness" in a for a in rep["advice"]), "单侧应给反向建议")

    # 只有 -n 侧有料
    restore = _patch([SEG], lambda doc, o, d, eps_mm=0.05: d[2] < 0)
    try:
        rep = sw_feature.rib_material_precheck(None, object(), FRAME)
    finally:
        restore()
    expect(rep["sidesWithMaterial"] == "minus", "应判 -n 侧：%s" % rep["sidesWithMaterial"])

    # 两侧都空：合法筋的常态，仍然只提示
    restore = _patch([SEG], lambda doc, o, d, eps_mm=0.05: False)
    try:
        rep = sw_feature.rib_material_precheck(None, object(), FRAME)
    finally:
        restore()
    expect(rep["sidesWithMaterial"] == "none", "两侧都空应判 none")
    expect(rep["anySideHasMaterial"] is False, "anySideHasMaterial 应为 False")
    expect(rep["policy"] == "warn", "两侧都空也不能升级成阻断")
    expect(any("reverse_material" in a for a in rep["advice"]), "应提示 reverse_material")


def test_rib_material_degrades_honestly():
    # 射线接口不可用 → performed False，不冒充"无料"
    restore = _patch([SEG], lambda doc, o, d, eps_mm=0.05: None)
    try:
        rep = sw_feature.rib_material_precheck(None, object(), FRAME)
    finally:
        restore()
    expect(rep["performed"] is False, "探测不可用应 performed=False")
    expect("SelectByRay" in (rep.get("reason") or ""), "reason 应说明接口不可用")

    # 没有轮廓段 → 同样降级
    restore = _patch([], lambda doc, o, d, eps_mm=0.05: True)
    try:
        rep = sw_feature.rib_material_precheck(None, object(), FRAME)
    finally:
        restore()
    expect(rep["performed"] is False and "0 段" in (rep.get("reason") or ""),
           "空段应给 reason：%s" % rep.get("reason"))

    # 缺 frame → 降级，不抛
    rep = sw_feature.rib_material_precheck(None, object(), None)
    expect(rep["performed"] is False, "缺 frame 应降级")


def test_rib_material_without_ray_interface():
    """本文件没有 _ray_hits_face 时要如实降级（跨提交自洽，不冒充"无料"）。"""
    restore = _patch([SEG], lambda doc, o, d, eps_mm=0.05: True)
    try:
        del sw_feature._ray_hits_face
        rep = sw_feature.rib_material_precheck(None, object(), FRAME)
    finally:
        restore()
    expect(rep["performed"] is False, "接口缺失应 performed=False")
    expect("_ray_hits_face" in (rep.get("reason") or ""),
           "reason 应点名缺哪个接口：%s" % rep.get("reason"))
    expect("sidesWithMaterial" not in rep, "降级时不能编造材料侧结论")


# ---------------------------------------------------------------- 二次镜像

def test_mirror_of_mirror_detects_type():
    rep = ops_mirror.mirror_of_mirror_report([
        {"name": "镜向1", "typeName": "MirrorPattern"}])
    expect(rep["isMirrorOfMirror"] is True, "MirrorPattern 应判二次镜像")
    expect(rep["mirrorTargets"][0]["typeName"] == "MirrorPattern", "命中项应回类型")
    expect(rep["checked"] == 1, "checked 计数不对")


def test_mirror_of_mirror_name_fallback():
    # 类型读不到时按名字兜底
    rep = ops_mirror.mirror_of_mirror_report([{"name": "镜向3", "typeName": ""}])
    expect(rep["isMirrorOfMirror"] is True, "「镜向3」应判二次镜像")
    rep2 = ops_mirror.mirror_of_mirror_report([{"name": "Mirror4", "typeName": ""}])
    expect(rep2["isMirrorOfMirror"] is True, "Mirror4 前缀应命中")


def test_mirror_of_mirror_normal_targets():
    rep = ops_mirror.mirror_of_mirror_report([
        {"name": "切除-拉伸1", "typeName": "Cut"},
        {"name": "凸台-拉伸1", "typeName": "Extrusion"},
    ])
    expect(rep["isMirrorOfMirror"] is False, "普通特征不应误判")
    expect(rep["mirrorTargets"] == [] and rep["checked"] == 2, "普通特征回包不对")


def test_mirror_of_mirror_mixed_and_empty():
    rep = ops_mirror.mirror_of_mirror_report([
        {"name": "凸台-拉伸1", "typeName": "Extrusion"},
        {"name": "镜向2", "typeName": "MirrorPattern"},
    ])
    expect(rep["isMirrorOfMirror"] is True, "混合列表里有镜像特征就要拦")
    expect(len(rep["mirrorTargets"]) == 1, "只应报命中项")
    # 空输入/非法项不抛
    empty = ops_mirror.mirror_of_mirror_report([])
    expect(empty["checked"] == 0 and empty["isMirrorOfMirror"] is False, "空输入应安全")
    junk = ops_mirror.mirror_of_mirror_report([None, "x", {"name": "镜向1"}])
    expect(junk["checked"] == 1 and junk["isMirrorOfMirror"] is True, "非法项应被跳过")


TESTS = [
    test_contour_gate_closed_and_unknown_pass,
    test_contour_gate_thin_is_warn,
    test_contour_gate_revolve_axis_dependent,
    test_contour_gate_revolve_without_axis_blocks,
    test_contour_gate_extrude_still_blocks,
    test_rib_material_both_sides,
    test_rib_material_single_side_and_none,
    test_rib_material_degrades_honestly,
    test_rib_material_without_ray_interface,
    test_mirror_of_mirror_detects_type,
    test_mirror_of_mirror_name_fallback,
    test_mirror_of_mirror_normal_targets,
    test_mirror_of_mirror_mixed_and_empty,
]


def main():
    failed = 0
    for fn in TESTS:
        try:
            fn()
            print("PASS %s" % fn.__name__)
        except AssertionError as exc:
            failed += 1
            print("FAIL %s: %s" % (fn.__name__, exc))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("ERROR %s: %s: %s" % (fn.__name__, type(exc).__name__, exc))
    total = len(TESTS)
    print("T30 three slices offline regression: %d/%d PASS" % (total - failed, total))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
