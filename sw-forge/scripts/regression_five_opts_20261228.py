"""2026-12-28 五项优化离线回归（不连 SolidWorks）。

覆盖：
1. sketch_face 显式 coords 模式：坐标映射同时回模型/局部坐标、面心参考帧、op 透传 coords；
2. cut 朝料预检（SelectByRay）与零去料判定：完全朝空/单向朝空要拦，接口不可用要降级；
3. feat_delete with_sketch 源草图提示/一并删除；solid_box_mm 以实体为准；sketch_bounds 单列孤草图；
4. hole_wizard：positions 类型错误回显期望结构；tap through 省 thread_depth 按 depth_mm；非平面面提示改走辅助面；
5. T46 高清图约束账本模板已落文档。
"""
from __future__ import annotations

import copy
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "packages" / "core" / "py"
FEATURE = ROOT / "packages" / "feature" / "py"
for p in (str(CORE), str(FEATURE), str(ROOT / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._sw = lambda *a, **k: None
    rt._target_doc = lambda *a, **k: None
    rt._need = lambda *a, **k: None
    rt._abs_path = lambda p: p
    rt._extension_save_as = lambda *a, **k: None
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import sw_com  # noqa: E402
import sw_feature  # noqa: E402
import sw_read  # noqa: E402
import sw_sketch  # noqa: E402
import ops_sketch_datum  # noqa: E402
import ops_hole_wizard as hw  # noqa: E402
import ops_feature  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, *substrs):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        for sub in substrs:
            expect(sub in text, "error %r missing %r" % (text, sub))
        return exc
    raise AssertionError("expected exception containing %r" % (substrs,))


# ---------------------------------------------------------------- 1 sketch_face coords
def test_face_center_frame_and_coordinate_map():
    frame = sw_sketch._face_center_frame([10.0, 20.0, 30.0], [0.0, 0.0, 1.0])
    expect(frame["source"] == "face_center" and frame["origin_mm"] == [10.0, 20.0, 30.0],
           "面心帧源/原点不对: %r" % frame)
    expect(abs(sum(a * b for a, b in zip(frame["u"], frame["v"]))) < 1e-9, "u/v 应正交")
    expect(abs(sum(a * b for a, b in zip(frame["u"], frame["n"]))) < 1e-9, "u/n 应正交")
    expect(abs(sum(a * b for a, b in zip(frame["v"], frame["n"]))) < 1e-9, "v/n 应正交")

    ident = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]
    ents = [{"type": "rectangle", "corner": [10.0, 20.0], "opposite": [30.0, 40.0]}]
    proj = sw_sketch._project_entities_via_transform(ents, ident, coords="local")
    cmap = sw_sketch._coordinate_map(ents, proj, ident, "local", "local")
    expect(len(cmap) == 2, "应有两个点的坐标映射: %r" % cmap)
    expect(cmap[0]["input_kind"] == "local" and cmap[0]["input"] == [10.0, 20.0], "输入记录不对")
    expect(cmap[0]["sketch_local_mm"][:2] == [10.0, 20.0], "局部坐标回读不对")
    expect(cmap[0]["model_mm"][:2] == [10.0, 20.0], "模型坐标回读不对")

    # 3 元模型输入 + 平移矩阵（模型 z=10 平面前推为局部 z=0）
    mat = [1.0, 0.0, 0.0,
           0.0, 1.0, 0.0,
           0.0, 0.0, 1.0,
           0.0, 0.0, -0.01,  # 平移米：模型 z=10mm 面 → 局部 z=0
           1.0, 0.0, 0.0, 0.0]
    ents3 = [{"type": "rectangle", "corner": [10.0, 20.0, 10.0], "opposite": [30.0, 40.0, 10.0]}]
    proj3 = sw_sketch._project_entities_via_transform(ents3, mat, coords="model")
    cmap3 = sw_sketch._coordinate_map(ents3, proj3, mat, "model", "model")
    expect(len(cmap3) == 2, "3 元点应有两条映射: %r" % cmap3)
    expect(cmap3[0]["input_kind"] == "model" and cmap3[0]["input"] == [10.0, 20.0, 10.0],
           "模型输入记录不对: %r" % cmap3[0])
    expect(cmap3[0]["sketch_local_mm"] == [10.0, 20.0, 0.0], "局部坐标应为 [10,20,0]: %r" % cmap3[0])
    expect(cmap3[0]["model_mm"] == [10.0, 20.0, 10.0], "模型坐标还原不对: %r" % cmap3[0])


def test_sketch_face_op_passes_coords():
    saved_sw = ops_sketch_datum._sw
    saved_doc = ops_sketch_datum._target_doc
    saved_point = sw_com._point
    saved_fn = sw_com.sketch_on_face
    seen = {}

    def fake_face(doc, **kw):
        seen.update(kw)
        return {"op": "sketch_face", "coords_mode": "model", "coordinate_map": []}

    try:
        ops_sketch_datum._sw = lambda args: object()
        ops_sketch_datum._target_doc = lambda sw, args: object()
        sw_com._point = lambda p: [float(v) for v in p]
        sw_com.sketch_on_face = fake_face
        out = ops_sketch_datum.sketch_face({
            "face_point_mm": [0, 0, 10], "face_normal": [0, 0, 1],
            "entities": [{"type": "rectangle", "corner": [1, 2], "opposite": [3, 4]}],
            "coords": "local",
        })
        expect(seen.get("coords") == "local", "op 未把 coords 透传给 sw_com.sketch_on_face: %r" % seen)
        expect(out["coords_mode"] == "model", "回包应保留新字段")
    finally:
        ops_sketch_datum._sw = saved_sw
        ops_sketch_datum._target_doc = saved_doc
        sw_com._point = saved_point
        sw_com.sketch_on_face = saved_fn


# ---------------------------------------------------------------- 2 cut precheck
class _Pt:
    def __init__(self, x_mm, y_mm):
        self.X = x_mm / 1000.0
        self.Y = y_mm / 1000.0


class _SketchObj:
    def __init__(self, pts):
        self._pts = [_Pt(x, y) for x, y in pts]

    def GetSketchPoints2(self):
        return self._pts


class _Profile:
    def __init__(self, pts):
        self._sk = _SketchObj(pts)

    def GetSpecificFeature2(self):
        return self._sk


class _Ext:
    def __init__(self, solid_z_range):
        self.zlo, self.zhi = solid_z_range
        self.calls = []

    def SelectByRay(self, ox, oy, oz, dx, dy, dz, radius, typ, append, mark, opt):
        z_mm = oz * 1000.0
        if dz > 0:
            hit = self.zlo <= z_mm <= self.zhi
        else:
            hit = self.zlo <= z_mm <= self.zhi
        self.calls.append((round(z_mm, 4), dz, hit))
        return hit


class _Doc:
    def __init__(self, ext=None):
        self.Extension = ext
        self.cleared = 0

    def ClearSelection2(self, flag):
        self.cleared += 1


def test_cut_material_precheck_directions():
    frame = {"origin_mm": [0.0, 0.0, 10.0], "u": [1.0, 0.0, 0.0],
             "v": [0.0, 1.0, 0.0], "n": [0.0, 0.0, 1.0]}
    profile = _Profile([(0, 0), (10, 0)])
    # 实体 z ∈ [0, 10]：从面往上(+n)朝空，向下(-n)朝料
    doc = _Doc(_Ext((0.0, 10.0)))
    res_up = sw_feature._cut_material_precheck(doc, profile, frame, False, True, False)
    expect(res_up["performed"] and res_up["materialAhead"] is False, "向上应判朝空: %r" % res_up)
    expect(res_up["anySideHasMaterial"] is True and res_up["requestedDirectionEmpty"] is True,
           "反向有料应记 anySideHasMaterial: %r" % res_up)
    expect(res_up["sampleCount"] == 3, "两个点+形心应为 3 个样品: %r" % res_up)

    res_down = sw_feature._cut_material_precheck(doc, profile, frame, True, True, False)
    expect(res_down["materialAhead"] is True and res_down["requestedDirectionEmpty"] is False,
           "reverse=True 朝 -n 应有料: %r" % res_down)

    # 完全朝空：实体在 z∈[20,30]
    doc_far = _Doc(_Ext((20.0, 30.0)))
    res_far = sw_feature._cut_material_precheck(doc_far, profile, frame, False, True, False)
    expect(res_far["performed"] and res_far["anySideHasMaterial"] is False, "应判两侧皆空: %r" % res_far)

    # flip_side 不做内样品预检
    res_flip = sw_feature._cut_material_precheck(doc, profile, frame, False, True, True)
    expect(res_flip["performed"] is False and "flip_side" in res_flip["reason"], "flip_side 应降级: %r" % res_flip)

    # 无 SelectByRay（旧 fake/接口不可用）→ 降级不阻断
    res_no = sw_feature._cut_material_precheck(_Doc(object()), profile, frame, False, True, False)
    expect(res_no["performed"] is False, "接口不可用应 performed=false: %r" % res_no)


def test_cut_zero_removal_rolls_back():
    # 直接驱动 extrude 的零去料分支：体积前后不变 → CUT_ZERO_REMOVAL 并回滚
    from regression_spatial_t30 import _Feat, _FM, _Doc as _Doc30, _Extension, _Prop

    frame_feat = _Feat(name="切除1", type_name="Cut", reverse=False)
    fm = _FM(cut_impl=lambda *a: frame_feat)

    class _DocZero(_Doc30):
        def GetMassProperties2(self, *a):
            return [0.0, 0.0, 0.0, 1.0e-5, 1.0e-3, 0.078]  # 恒定体积 10000 mm³，模拟零去料

    doc = _DocZero(fm, frame_feat)
    profile = _Prop(Name="草图1")
    saved = {}
    names = ["_require_part", "find_feature", "_select", "_clear_selection", "_pick_profile",
             "_sketch_centerlines"]
    for n in names:
        saved[n] = getattr(sw_com, n)
    saved_rollback = sw_feature.rollback
    rolled = []

    def fake_rollback(d, names):
        rolled.extend(names)
        return list(names)

    try:
        sw_com._require_part = lambda d, what: None
        sw_com.find_feature = lambda d, name: profile
        sw_com._select = lambda *a, **k: True
        sw_com._clear_selection = lambda *a, **k: None
        sw_com._pick_profile = lambda d, name, what: profile
        sw_com._sketch_centerlines = lambda feat: []
        sw_com.tree_items = lambda d: []
        sw_feature.rollback = fake_rollback
        err = expect_raises(
            lambda: sw_feature.extrude(doc, sketch_name="草图1", depth_mm=10, end="blind",
                                       cut=True, one_way=True),
            "CUT_ZERO_REMOVAL", "已回滚新建特征", "切除1")
        expect("体积未减少" in str(err), "错误应说明体积未减少: %r" % err)
        expect(rolled == ["切除1"], "应回滚新建特征: %r" % rolled)
        data = getattr(err, "data", {}) or {}
        expect(data.get("volumeBeforeMm3") == 10000.0 and data.get("volumeAfterMm3") == 10000.0,
               "err.data 应带前后体积: %r" % data)
    finally:
        for n, v in saved.items():
            setattr(sw_com, n, v)
        sw_feature.rollback = saved_rollback


# ---------------------------------------------------------------- 3 solid bbox / orphan sketch / delete with_sketch
class _Body:
    def __init__(self, box_m):
        self._box = box_m

    def GetBodyBox(self):
        return self._box


class _FeatRow:
    def __init__(self, name, type_name, subs=None, sketch=None):
        self.Name = name
        self._type = type_name
        self._subs = subs or []
        self._sketch = sketch

    def GetTypeName2(self):
        return self._type

    def GetFirstSubFeature(self):
        return self._subs[0] if self._subs else None

    def GetNextSubFeature(self):
        return None

    def GetSpecificFeature2(self):
        return self._sketch


class _CircleSeg:
    def __init__(self, cx, cy, r):
        self._cx, self._cy, self._r = cx, cy, r

    def IsCircle(self):
        return True

    def GetCenterPoint(self):
        return (self._cx / 1000.0, self._cy / 1000.0, 0.0)

    def GetRadius(self):
        return self._r / 1000.0


class _SketchData:
    def __init__(self, pts_mm, circles=None):
        self.ModelToSketchTransform = type("M", (), {"ArrayData": [
            1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]})()
        self._pts = [_Pt(x, y) for x, y in pts_mm]
        self._circles = circles or []

    def GetSketchPoints2(self):
        return self._pts

    def GetSketchSegments(self):
        return [_CircleSeg(cx, cy, r) for cx, cy, r in self._circles]


class _SketchFeat(_FeatRow):
    def __init__(self, name, pts_mm, circles=None):
        super().__init__(name, "ProfileFeature",
                         sketch=_SketchData(pts_mm, circles))


def test_solid_box_and_sketch_bounds():
    class _DocB:
        def GetBodies2(self, typ, visible):
            return [
                _Body([0.0, 0.0, 0.0, 0.010, 0.020, 0.030]),
                _Body([-0.005, 0.0, 0.0, 0.005, 0.010, 0.010]),
            ]

    box = sw_read.solid_box_mm(_DocB())
    expect(box is not None and box["source"] == "solid_bodies" and box["bodyCount"] == 2, "实体盒来源不对")
    expect(box["min_mm"] == [-5.0, 0.0, 0.0] and box["max_mm"] == [10.0, 20.0, 30.0],
           "实体盒并集不对: %r" % box)
    expect(box["size_mm"] == [15.0, 20.0, 30.0], "实体盒尺寸不对: %r" % box)

    sk1 = _SketchFeat("草图1", [(0, 0), (20, 0)], circles=[(50, 0, 5)])
    sub = _FeatRow("草图1", "ProfileFeature")
    ext = _FeatRow("拉伸1", "Extrusion", subs=[sub])
    sk2 = _SketchFeat("草图2", [(100, 100), (110, 110)])  # 孤草图，把旧 bbox 撑大

    class _Fm:
        def GetFeatures(self, top):
            return [sk1, ext, sk2]

    class _DocS:
        FeatureManager = _Fm()

    sb = sw_read.sketch_bounds(_DocS())
    expect(sb["readable"] and sb["count"] == 2, "草图清单数量不对: %r" % sb)
    expect(sb["orphanSketches"] == ["草图2"], "应识别 草图2 为孤草图: %r" % sb["orphanSketches"])
    s1 = sb["sketches"][0]
    expect(s1["name"] == "草图1" and s1["orphan"] is False, "草图1 应为已消耗: %r" % s1)
    expect(s1["min_mm"][0] == 0.0 and s1["max_mm"][0] == 55.0,
           "圆中心±半径应计入草图占用范围: %r" % s1)
    s2 = sb["sketches"][1]
    expect(s2["min_mm"][:2] == [100.0, 100.0] and s2["max_mm"][:2] == [110.0, 110.0],
           "孤草图范围不对: %r" % s2)


def test_feat_delete_with_sketch():
    # 直接测源草图提示 helper + with_sketch 删除序列/回包
    sk = _FeatRow("草图5", "ProfileFeature")
    feat = _FeatRow("凸台-拉伸9", "Extrusion", subs=[sk])
    tree = {"凸台-拉伸9": feat, "草图5": sk}

    saved = {n: getattr(ops_feature, n) for n in
             ("_sw", "_target_doc", "_find_feature", "_feature_count", "_geom_snapshot", "_clear_selection")}
    saved_rollback = sw_com.rollback
    removed_calls = []

    def fake_find(doc, name):
        return tree.get(name)

    def fake_fc(doc):
        return len(tree)

    def fake_geom(doc):
        return {"volume_mm3": 1000.0, "solidCount": 1}

    def fake_rollback(doc, seq):
        removed_calls.extend(seq)
        removed = []
        # reversed 顺序执行：父特征先删并级联带走草图
        for name in reversed(seq):
            if name not in tree:
                continue
            if name == "凸台-拉伸9":
                tree.pop(name, None)
                tree.pop("草图5", None)
                removed.append(name)
            else:
                tree.pop(name, None)
                removed.append(name)
        return removed

    try:
        ops_feature._sw = lambda a: object()
        ops_feature._target_doc = lambda sw, a: object()
        ops_feature._find_feature = fake_find
        ops_feature._feature_count = fake_fc
        ops_feature._geom_snapshot = fake_geom
        ops_feature._clear_selection = lambda d: None
        sw_com.rollback = fake_rollback

        dry = ops_feature.feat_delete({"names": ["凸台-拉伸9"], "dry_run": True})
        expect(dry["sourceSketchHints"] == [{"feature": "凸台-拉伸9", "sourceSketches": ["草图5"]}],
               "dry_run 应给源草图提示: %r" % dry)
        expect(dry["withSketch"] is False and dry["sourceSketches"] == ["草图5"], "dry_run 字段不对")

        out = ops_feature.feat_delete({"names": ["凸台-拉伸9"], "with_sketch": True})
        expect(out["withSketch"] is True and out["removedSourceSketches"] == ["草图5"],
               "应报告源草图已删: %r" % out)
        expect(out["sourceSketchesRemaining"] == [], "源草图不应残留: %r" % out)
        expect(removed_calls == ["凸台-拉伸9"],
               "逐特征短批应先删父特征（源草图被级联带走，不单独再删）: %r" % removed_calls)
        expect(any(r.get("name") == "凸台-拉伸9" and r.get("removed") for r in out.get("results", [])),
               "逐项结果应记录父特征已删: %r" % out.get("results"))
    finally:
        for n, v in saved.items():
            setattr(ops_feature, n, v)
        sw_com.rollback = saved_rollback


# ---------------------------------------------------------------- 4 hole_wizard contract
def test_hole_wizard_contract():
    expect_raises(lambda: hw._pt3("0,0,10", "positions[0]"), "BAD_REQUEST", "positions 期望", "str")
    expect_raises(lambda: hw._pt3({"x": 1}, "positions[0]"), "BAD_REQUEST", "positions 期望", "dict")
    expect_raises(lambda: hw._pt3([1, "a", 3], "positions[0]"), "BAD_REQUEST", "非数字")
    expect_raises(lambda: hw._pt3([1, 2], "positions[0]"), "BAD_REQUEST", "需要 3 个数字")
    expect(hw._pt3([1, 2, 3], "positions[0]") == [1.0, 2.0, 3.0], "合法点应通过")
    # 顶层 dict/str/数字：不能拆成键/字符逐个 _pt3
    expect_raises(lambda: hw._parse_positions({"x": 0, "y": 0, "z": 10}),
                  "BAD_REQUEST", "positions 类型错误", "dict", "positions 期望")
    expect_raises(lambda: hw._parse_positions("0,0,10"), "BAD_REQUEST", "positions 类型错误", "str")
    expect(hw._parse_positions([1, 2, 3]) == [[1.0, 2.0, 3.0]], "单点应被包成数组")
    expect(hw._parse_positions([[1, 2, 3], [4, 5, 6]]) == [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
           "点数组应逐个解析")

    cfg = hw._resolve({"type": "tap", "size": "M6", "end": "through", "depth_mm": 20})
    expect(cfg["thread_depth_auto"] is True and cfg["thread_depth_mm"] == 20.0,
           "through 未给 thread_depth 应按 depth_mm: %r" % cfg)
    cfg0 = hw._resolve({"type": "tap", "size": "M6", "end": "through", "thread_depth_mm": 0})
    expect(cfg0["thread_depth_auto"] is True and cfg0["thread_depth_mm"] == 0.0,
           "through thread_depth=0 应标 auto: %r" % cfg0)
    expect_raises(lambda: hw._resolve({"type": "tap", "size": "M6", "end": "blind", "depth_mm": 20}),
                  "BAD_REQUEST", "thread_depth_mm")
    cfg_explicit = hw._resolve({"type": "tap", "size": "M6", "end": "through", "depth_mm": 20,
                                "thread_depth_mm": 12})
    expect(cfg_explicit["thread_depth_auto"] is False and cfg_explicit["thread_depth_mm"] == 12.0,
           "显式 thread_depth 不应改写: %r" % cfg_explicit)

    # 非平面面：直接报 NON_PLANAR_FACE，并提示辅助面+圆草图+cut
    saved = {"_sw": hw._sw, "_target_doc": hw._target_doc, "_resolve": hw._resolve}
    saved_core = getattr(sw_com, "_sketch_face_core", None)
    try:
        hw._sw = lambda a: object()
        hw._target_doc = lambda sw, a: object()
        hw._resolve = lambda a: {"kind": "hole", "end": "through", "depth_mm": 0.0,
                                 "thread_depth_mm": 0.0, "thread_depth_auto": False}

        def fake_core(doc, point, normal):
            raise sw_com.SwError("NO_FACE：按当前点/法向匹配到的 1 个面都不是平面，不能在面上画草图")

        sw_com._sketch_face_core = fake_core
        expect_raises(lambda: hw.hole_wizard({"positions": [[0, 0] + [10]], "face_point_mm": [0, 0, 10]}),
                      "NON_PLANAR_FACE", "仅支持平面", "辅助面", "圆草图", "cut")
    finally:
        for k, v in saved.items():
            setattr(hw, k, v)
        if saved_core is not None:
            sw_com._sketch_face_core = saved_core


def test_hole_wizard_nearest_face_nonplanar_precheck():
    # 圆柱内壁点 + 同法向端平面共存：真实最近点为非平面时，写前直接 NON_PLANAR_FACE
    class _Face:
        def __init__(self, nm):
            self.nm = nm

    class _Body:
        def GetFaces(self):
            return [cyl, side]

    class _Doc:
        def GetBodies2(self, *a):
            return [_Body()]

    cyl, side = _Face("cyl"), _Face("side")
    doc = _Doc()
    saved_cp = hw._face_closest_point_mm
    saved_plane = sw_com._face_plane
    saved = {"_sw": hw._sw, "_target_doc": hw._target_doc, "_resolve": hw._resolve,
             "_nearest_face_planarity_mm": hw._nearest_face_planarity_mm}
    try:
        hw._face_closest_point_mm = lambda face, p: [2.5, 10.0, 0.0] if face is cyl else [30.0, 10.0, 0.0]
        sw_com._face_plane = lambda face: None if face is cyl else ([(1, 0, 0)], [0, 0, 0], 1.0)
        near = hw._nearest_face_planarity_mm(doc, [2.5, 10.0, 0.0])
        expect(near["planar"] is False and near["distanceMm"] == 0.0,
               "最近面是圆柱应判非平面: %r" % near)
        # 点在平面时最近面是平面，不误报
        hw._face_closest_point_mm = lambda face, p: [0.0, 0.0, 0.0] if face is side else [20.0, 0.0, 0.0]
        near_planar = hw._nearest_face_planarity_mm(doc, [0.0, 0.0, 0.0])
        expect(near_planar["planar"] is True, "最近面是平面不应误报: %r" % near_planar)

        hw._sw = lambda a: object()
        hw._target_doc = lambda sw, a: object()
        hw._resolve = lambda a: {"kind": "hole", "end": "through", "depth_mm": 0.0,
                                 "thread_depth_mm": 0.0, "thread_depth_auto": False}
        hw._nearest_face_planarity_mm = lambda d, p: {"planar": False, "distanceMm": 0.0,
                                                      "closestPointMm": [2.5, 10.0, 0.0]}
        expect_raises(lambda: hw.hole_wizard({"positions": [[2.5, 10.0, 0.0]],
                                              "face_point_mm": [2.5, 10.0, 0.0],
                                              "face_normal": [-1, 0, 0]}),
                      "NON_PLANAR_FACE", "仅支持平面", "最近点 [2.5, 10, 0]", "辅助面")
    finally:
        hw._face_closest_point_mm = saved_cp
        sw_com._face_plane = saved_plane
        for k, v in saved.items():
            setattr(hw, k, v)


# ---------------------------------------------------------------- 5 T46 template docs
def test_t46_ledger_template_docs():
    vision = (ROOT / "docs" / "skills" / "sw-forge" / "references" / "vision-preflight.md").read_text(encoding="utf-8")
    skill = (ROOT / "docs" / "skills" / "sw-forge" / "SKILL.md").read_text(encoding="utf-8")
    for token in ("T46 高清图判读约束账本模板", "px_per_mm", "view_scale", "locating_dimensions",
                  "drawing_value", "source", "inferred", "PCD50", "4×Ø14", "4×Ø9", "confirm"):
        expect(token in vision, "vision-preflight.md 缺 T46 模板要素 %r" % token)
    expect("T46 约束账本模板" in skill and "px_per_mm" in skill, "SKILL.md 缺模板指引")


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("PASS", name)
    print("ALL PASS regression_five_opts_20261228 (%d)" % len(tests))


if __name__ == "__main__":
    main()