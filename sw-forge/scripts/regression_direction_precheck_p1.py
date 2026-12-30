"""P1 回归：cut/extrude 方向预检（世界轴/法向/实际方向/材料侧/预估去料范围+写前阻断）。

离线，不连 SolidWorks。覆盖：
1. direction 与草图法向斜交 -> DIRECTION_CONFLICT（不走到 COM）；
2. reverse=true 与 direction='-n' 矛盾 -> DIRECTION_CONFLICT；
3. 正常盲切 -> 回包含 directionPrecheck/世界轴/面法向/实际方向/材料侧/预估去料；
4. 整圈轮廓 + through_all -> CUT_FULL_SECTION_RISK，写前不调用 FeatureCut4；
5. 整圈轮廓 + 单向请求朝空且反向有料 -> CUT_FULL_SECTION_RISK；
6. skip_cut_precheck=true 跳过整圈贯穿预检，体积复核照常；
7. 普通小轮廓 + 贯穿 -> 不触发整圈风险（仅提示/回执）。
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "packages" / "core" / "py"
FEATURE = ROOT / "packages" / "feature" / "py"
for p in (str(CORE), str(FEATURE)):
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

import sw_feature  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _Pt:
    def __init__(self, x_mm, y_mm):
        self.X = x_mm / 1000.0
        self.Y = y_mm / 1000.0


class _Sketch:
    def __init__(self, pts):
        self._pts = [_Pt(x, y) for x, y in pts]

    def GetSketchPoints2(self):
        return self._pts


class _Profile:
    Name = "草图1"

    def __init__(self, pts=((0, 0), (10, 0), (10, 10), (0, 10))):
        self._sk = _Sketch(pts)

    def GetSpecificFeature2(self):
        return self._sk


class _Defn:
    def __init__(self, reverse):
        self.ReverseDirection = reverse
        self.FlipSideToCut = False


class _Feat:
    def __init__(self, name="切除1", reverse=False):
        self.Name = name
        self._reverse = reverse

    def GetTypeName2(self):
        return "Cut"

    def GetDefinition(self):
        return _Defn(self._reverse)


class _Body:
    def __init__(self, lo_mm, hi_mm):
        self._box = [lo_mm[0] / 1000.0, lo_mm[1] / 1000.0, lo_mm[2] / 1000.0,
                     hi_mm[0] / 1000.0, hi_mm[1] / 1000.0, hi_mm[2] / 1000.0]

    def GetBodyBox(self):
        return list(self._box)


class _Ext:
    def __init__(self, doc):
        self.doc = doc

    def GetLastFeatureAdded(self):
        return self.doc.feat

    def SelectByRay(self, ox, oy, oz, dx, dy, dz, radius, typ, append, mark, opt):
        self.doc.ray_calls.append((round(oz * 1000.0, 4), round(dz, 3)))
        return self.doc.ray_hit(dx, dy, dz)


class _FM:
    def __init__(self, doc):
        self.doc = doc
        self.calls = []

    def FeatureCut4(self, *args):
        self.calls.append((args[1], args[2]))
        return self.doc.do_cut(bool(args[2]))

    def FeatureExtrusion3(self, *args):
        self.calls.append(("extrude",))
        return self.doc.do_extrude()


class _Doc:
    def __init__(self, vol_mm3=1000.0, remove_mm3=10.0, body_box=None,
                 ray_hit=None, one_dir_ok=None, center_before_mm=None,
                 removed_center_mm=None, added_center_mm=None,
                 removed_center_by_reverse=None):
        self.vol_m3 = vol_mm3 / 1.0e9
        self.initial_vol_m3 = self.vol_m3
        self.remove_mm3 = float(remove_mm3)
        self.one_dir_ok = one_dir_ok
        self.ray_hit = ray_hit or (lambda dx, dy, dz: dz > 0)
        self.ray_calls = []
        self.feat = _Feat()
        self.FeatureManager = _FM(self)
        self.Extension = _Ext(self)
        self._bodies = [_Body(body_box[0], body_box[1])] if body_box else []
        self.center_mm = list(center_before_mm) if center_before_mm is not None else [0.0, 0.0, 0.0]
        self.initial_center_mm = list(self.center_mm)
        self.removed_center_mm = list(removed_center_mm) if removed_center_mm is not None else None
        self.removed_center_by_reverse = dict(removed_center_by_reverse or {})
        self.added_center_mm = list(added_center_mm) if added_center_mm is not None else None

    def GetBodies2(self, typ, visible):
        return list(self._bodies)

    def GetMassProperties2(self, *a):
        return [self.center_mm[0] / 1000.0, self.center_mm[1] / 1000.0,
                self.center_mm[2] / 1000.0, self.vol_m3, 0.0, 0.0]

    def ClearSelection2(self, flag):
        pass

    def on_rollback(self, seq):
        self.vol_m3 = self.initial_vol_m3
        self.center_mm = list(self.initial_center_mm)

    def do_cut(self, reverse):
        if self.one_dir_ok is not None and bool(reverse) != bool(self.one_dir_ok):
            return None
        vb = self.vol_m3 * 1.0e9
        va = vb - self.remove_mm3
        removed_center = self.removed_center_by_reverse.get(bool(reverse), self.removed_center_mm)
        if removed_center is not None and va > 0:
            self.center_mm = [
                (vb * self.center_mm[i] - self.remove_mm3 * removed_center[i]) / va
                for i in range(3)
            ]
        self.vol_m3 -= self.remove_mm3 / 1.0e9
        return self.feat

    def do_extrude(self):
        vb = self.vol_m3 * 1.0e9
        va = vb + 10.0
        if self.added_center_mm is not None:
            self.center_mm = [
                (vb * self.center_mm[i] + self.added_center_mm[i] * 10.0) / va
                for i in range(3)
            ]
        self.vol_m3 += 10.0 / 1.0e9
        return _Feat("拉伸1")


_FRAME = {
    "origin_mm": [0.0, 0.0, 0.0],
    "u": [1.0, 0.0, 0.0],
    "v": [0.0, 1.0, 0.0],
    "n": [0.0, 0.0, 1.0],
    "source": "test",
}


def _with_patches(fn, frame=None, profile=None):
    saved = {}
    names = ("_profile_spatial_frame", "sketch_outline_precheck", "rollback",
             "_require_part", "find_feature", "_clear_selection", "_select",
             "tree_items", "_select_profile_and_reference")
    for n in names:
        saved[n] = getattr(sw_feature, n, None)
    rolled = []
    prof = profile if profile is not None else _Profile()
    sw_feature._profile_spatial_frame = lambda p: dict(frame or _FRAME)
    sw_feature.sketch_outline_precheck = lambda p: None
    sw_feature._require_part = lambda doc, what: None
    sw_feature.find_feature = lambda doc, name: prof
    sw_feature._clear_selection = lambda doc: None
    sw_feature._select = lambda *a, **k: True
    sw_feature.tree_items = lambda doc: []
    sw_feature._select_profile_and_reference = lambda doc, profile, ref: None
    def _fake_rollback(doc, seq):
        rolled.extend(seq)
        cb = getattr(doc, "on_rollback", None)
        if callable(cb):
            cb(seq)
        return list(seq)
    sw_feature.rollback = _fake_rollback
    try:
        return fn(rolled)
    finally:
        for n, v in saved.items():
            if v is None:
                try:
                    delattr(sw_feature, n)
                except AttributeError:
                    pass
            else:
                setattr(sw_feature, n, v)


def test_direction_oblique_conflict():
    doc = _Doc()
    err = _with_patches(lambda rolled: _capture(
        lambda: sw_feature.extrude(doc, sketch_name="草图1", depth_mm=5.0,
                                   end="blind", cut=True, direction=[1.0, 0.0, 1.0])))
    expect(err is not None and str(err).startswith("DIRECTION_CONFLICT"),
           "斜交 direction 应报 DIRECTION_CONFLICT: %r" % err)
    expect("不共线" in str(err), "错误应说明不共线: %r" % str(err))
    expect(doc.FeatureManager.calls == [] and doc.ray_calls == [],
           "方向冲突应写前阻断，不调 COM/射线: calls=%r rays=%r"
           % (doc.FeatureManager.calls, doc.ray_calls))


def test_reverse_direction_conflict():
    err = None
    try:
        sw_feature._resolve_spatial_direction(True, "+n", dict(_FRAME), "+n")
    except sw_feature.SwError as exc:
        err = exc
    expect(err is not None and str(err).startswith("DIRECTION_CONFLICT"),
           "reverse=true + direction='+n' 应报 DIRECTION_CONFLICT: %r" % err)
    # 与法向一致且不矛盾的调用仍正常
    rev, resolved = sw_feature._resolve_spatial_direction(False, "-n", dict(_FRAME), "+n")
    expect(rev is True and resolved is not None, "direction='-n' 应解析为 reverse=true: %r %r" % (rev, resolved))
    rev2, resolved2 = sw_feature._resolve_spatial_direction(True, "-n", dict(_FRAME), "+n")
    expect(rev2 is True and resolved2 is not None, "reverse=true + direction='-n' 方向一致应放行: %r %r" % (rev2, resolved2))


def test_extrude_direction_precheck_receipt():
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]))
    out = _with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=5.0, end="blind", cut=False, reverse=False))
    expect(out.get("op") == "extrude", "应为 extrude 回包: %r" % out.get("op"))
    dp = out.get("directionPrecheck") or {}
    expect(dp.get("schema") == "p1.direction.v1" and dp.get("available") is True
           and dp.get("cut") is False and dp.get("materialSide") == "notApplicable",
           "extrude 方向回执异常: %r" % dp)
    expect(out.get("worldAxisDirection") == "+z" and out.get("faceNormal", {}).get("axis") == "+z"
           and out.get("actualDirection", {}).get("axis") == "+z",
           "extrude 顶层方向字段异常: %r" % {k: out.get(k) for k in (
               "worldAxisDirection", "faceNormal", "actualDirection")})
    est = out.get("estimatedRemoval") or {}
    expect(est.get("available") and est.get("volumeUpperBoundMm3") == 500.0
           and est.get("sweepAlongN", {}).get("tMaxMm") == 5.0,
           "extrude 预估范围异常: %r" % est)


def test_direction_precheck_receipt_on_cut():
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]))
    out = _with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=2.0, end="blind",
        cut=True, one_way=True))
    expect("directionPrecheck" in out, "回包应包含 directionPrecheck: %r" % sorted(out))
    dp = out["directionPrecheck"]
    expect(dp.get("schema") == "p1.direction.v1" and dp.get("available") is True,
           "directionPrecheck schema/available 异常: %r" % dp)
    expect(dp["actual"]["axis"] == "+z" and dp["actualWorldAxis"] == "+z",
           "世界轴应为 +z: %r / %r" % (dp["actual"], dp.get("actualWorldAxis")))
    expect(dp["faceNormal"]["axis"] == "+z" and dp["sketchNormal"]["axis"] == "+z",
           "法向应为 +z: %r" % dp.get("faceNormal"))
    expect(dp["materialSide"] == "requested", "材料侧应为 requested: %r" % dp["materialSide"])
    expect(out["worldAxisDirection"] == "+z" and out["faceNormal"]["axis"] == "+z"
           and out["actualDirection"]["axis"] == "+z" and out["materialSide"] == "requested",
           "顶层方向字段未落地: %r" % {k: out.get(k) for k in (
               "worldAxisDirection", "faceNormal", "actualDirection", "materialSide")})
    est = out.get("estimatedRemoval") or {}
    expect(est.get("available") and est.get("estimateOnly") is True
           and est.get("volumeUpperBoundMm3") == 200.0
           and est.get("boundsMinMm") == [0.0, 0.0, 0.0]
           and est.get("boundsMaxMm") == [10.0, 10.0, 2.0],
           "预估去料范围/体积上界异常: %r" % est)


def test_direction_conflict_retries_opposite_reverse_and_succeeds():
    # 请求 direction='-n'（-z）；首试 COM reverse=True 却切到 +z（质心 z=+35），
    # 写后几何发现冲突后回滚并按同一请求方向修正 reverse=False，重试切到 -z（质心 -5）。
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]), remove_mm3=10.0,
               center_before_mm=[0, 0, 25], ray_hit=lambda dx, dy, dz: True,
               removed_center_by_reverse={True: [0, 0, 35], False: [0, 0, -5]})
    out = _with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=2.0, end="blind", cut=True,
        direction="-n"))
    retry = out.get("directionRetry") or {}
    expect(retry.get("attempted") is True and retry.get("accepted") is True
           and retry.get("firstRolledBack") is True,
           "显式 direction 写后冲突应按同一请求方向自动修正 COM reverse: %r" % retry)
    expect(len(doc.FeatureManager.calls) == 2,
           "应为首试 + reverse 修正重试两次 FeatureCut4: %r" % (doc.FeatureManager.calls,))
    expect(out.get("actualWorldAxis") == "-z"
           and out.get("directionFlipped") is False
           and out.get("directionSummary", {}).get("autoRetried") is True
           and out.get("directionSummary", {}).get("requestedVsGeometry") == "consistent",
           "重试成功后实际方向应回到请求的 -z、标记 autoRetried 且不再误报方向翻转: %r" % {
               k: out.get(k) for k in ("actualWorldAxis", "directionFlipped", "directionSummary")})


def test_direction_conflict_both_attempts_fail_with_actionable_error():
    # 两次 reverse 都切到 +z（首试与重试同向），最终必须回滚并报错给出可执行的 direction 建议。
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]), remove_mm3=10.0,
               center_before_mm=[0, 0, 25], ray_hit=lambda dx, dy, dz: True,
               removed_center_by_reverse={True: [0, 0, 35], False: [0, 0, 35]})
    err = _with_patches(lambda rolled: _capture(
        lambda: sw_feature.extrude(doc, sketch_name="草图1", depth_mm=2.0,
                                   end="blind", cut=True, direction="-n")))
    expect(err is not None and str(err).startswith("CUT_DIRECTION_GEOMETRY_CONFLICT"),
           "两次几何冲突应报 CUT_DIRECTION_GEOMETRY_CONFLICT: %r" % err)
    data = getattr(err, "data", {}) or {}
    expect(data.get("suggestedDirectionWorldAxis") == "+z"
           and data.get("suggestedDirectionVector") == [0.0, 0.0, 1.0]
           and any("去掉 direction" in x for x in (data.get("suggestedActions") or [])),
           "失败回执应给建议 direction/去掉 direction: %r" % data)
    retry = data.get("directionRetry") or {}
    expect(retry.get("attempted") is True and retry.get("accepted") is False
           and len(doc.FeatureManager.calls) == 2,
           "失败回执应保留两次尝试记录并全部回滚: %r / calls=%r"
           % (retry, doc.FeatureManager.calls))


def test_cut_geometry_evidence_conflicts_with_label():
    # 标签沿 +z（reverse=False），但去料重心在草图平面 -z 侧：几何证据应判 -z 并标冲突。
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]), remove_mm3=10.0,
               center_before_mm=[0, 0, 25], removed_center_mm=[0, 0, -5])
    out = _with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=2.0, end="blind", cut=True, one_way=True))
    ge = out.get("geometryEvidence") or {}
    dp = out.get("directionPrecheck") or {}
    expect(ge.get("available") is True and ge.get("source") == "geometry_volume"
           and abs(ge.get("projectionAlongNormalMm", 0) + 5.0) < 1e-6,
           "去料重心投影应为 -5 mm: %r" % ge)
    expect(out.get("actualDirectionSource") == "geometry_volume"
           and out.get("actualDirectionVerified") is True
           and out.get("actualDirection", {}).get("axis") == "-z"
           and out.get("worldAxisDirection") == "-z",
           "几何实际方向应覆盖标签为 -z: %r" % {k: out.get(k) for k in (
               "actualDirectionSource", "actualDirectionVerified",
               "actualDirection", "worldAxisDirection")})
    expect(dp.get("actual", {}).get("axis") == "-z"
           and out.get("labelDirection", {}).get("axis") == "+z"
           and out.get("labelReliable") is False
           and out.get("labelVsGeometry") == "conflict",
           "标签 +z 与几何 -z 应标记 conflict/labelReliable=false: %r" % {
               k: out.get(k) for k in ("labelDirection", "labelReliable", "labelVsGeometry")})
    expect("冲突" in (out.get("warning") or ""), "冲突应写入 warning: %r" % out.get("warning"))
    est = out.get("estimatedRemoval") or {}
    expect(est.get("boundsMinMm") == [0.0, 0.0, -2.0]
           and est.get("boundsMaxMm") == [10.0, 10.0, 0.0],
           "预估去料范围应按几何实际 -z 侧重算: %r" % est)


def test_extrude_geometry_evidence_added_centroid():
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]), center_before_mm=[0, 0, 25],
               added_center_mm=[0, 0, 35])
    out = _with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=5.0, end="blind", cut=False, reverse=False))
    ge = out.get("geometryEvidence") or {}
    expect(ge.get("available") is True and ge.get("source") == "geometry_volume"
           and abs(ge.get("projectionAlongNormalMm", 0) - 35.0) < 1e-6
           and ge.get("axis") == "+z" and ge.get("addedCentroidMm") == [0.0, 0.0, 35.0],
           "增料重心应给 +z/35mm: %r" % ge)
    expect(out.get("volumeAddedMm3") == 10.0
           and out.get("actualDirectionSource") == "geometry_volume"
           and out.get("labelReliable") is True
           and out.get("labelVsGeometry") == "consistent",
           "extrude 几何证据/体积增量/标签一致性异常: %r" % {
               k: out.get(k) for k in ("volumeAddedMm3", "actualDirectionSource",
                                       "labelReliable", "labelVsGeometry")})


def test_direction_geometry_symmetric_is_unverified():
    before = {"volumeMm3": 1000.0, "centerMm": [0.0, 0.0, 25.0]}
    # 移除 10 mm³ 重心在 z=0 -> 新重心 z=25000/990；对称/重心落草图平面时应不猜方向。
    after = {"volumeMm3": 990.0, "centerMm": [0.0, 0.0, 25000.0 / 990.0]}
    ev = sw_feature._direction_geometry_evidence(before, after, _FRAME, True)
    expect(ev.get("available") is False and ev.get("symmetric") is True
           and ev.get("verified") is False,
           "对称切除/重心落平面应回 available=false: %r" % ev)


def test_full_section_through_blocks_before_com():
    # 轮廓 0..120 覆盖实体截面 0..100，through_all 会整圈切穿
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]))
    big = _Profile(((0, 0), (120, 0), (120, 120), (0, 120)))
    err = _with_patches(lambda rolled: _capture(
        lambda: sw_feature.extrude(doc, sketch_name="草图1", depth_mm=10.0,
                                   end="through_all", cut=True)), profile=big)
    expect(err is not None and str(err).startswith("CUT_FULL_SECTION_RISK"),
           "整圈贯穿应报 CUT_FULL_SECTION_RISK: %r" % err)
    expect(doc.FeatureManager.calls == [], "整圈贯穿应写前阻断，不得调 FeatureCut4: %r"
           % doc.FeatureManager.calls)
    data = getattr(err, "data", {}) or {}
    expect(data.get("precheck") == "CUT_FULL_SECTION_RISK"
           and data.get("fullSection", {}).get("blocked") is True,
           "err.data 应带 fullSection 阻断详情: %r" % data)
    reasons = "；".join((data.get("fullSection") or {}).get("reasons") or [])
    expect("整圈" in reasons and "贯穿" in reasons, "应说明整圈贯穿风险: %r" % reasons)


def _capture(fn):
    try:
        fn()
    except sw_feature.SwError as exc:
        return exc
    return None


def test_full_section_single_empty_blocks():
    # 请求方向 +z 朝空、反向 -z 有料；单向整圈轮廓 -> 阻止 SW 兜底换向
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]),
               ray_hit=lambda dx, dy, dz: dz < 0)
    big = _Profile(((0, 0), (120, 0), (120, 120), (0, 120)))
    err = _with_patches(lambda rolled: _capture(
        lambda: sw_feature.extrude(doc, sketch_name="草图1", depth_mm=2.0,
                                   end="blind", cut=True, one_way=True)), profile=big)
    expect(err is not None and str(err).startswith("CUT_FULL_SECTION_RISK"),
           "整圈单向朝空应报 CUT_FULL_SECTION_RISK: %r" % err)
    expect(doc.FeatureManager.calls == [], "应写前阻断不调用 COM: %r" % doc.FeatureManager.calls)
    reasons = "；".join(((getattr(err, "data", {}) or {}).get("fullSection") or {}).get("reasons") or [])
    expect("朝空" in reasons and "整圈" in reasons, "应说明单向朝空整圈换向风险: %r" % reasons)


def test_skip_cut_precheck_skips_full_section_guard():
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]), remove_mm3=25.0)
    big = _Profile(((0, 0), (120, 0), (120, 120), (0, 120)))
    out = _with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=10.0, end="through_all",
        cut=True, skip_cut_precheck=True), profile=big)
    expect(out["cutPrecheckPolicy"] == "skipped", "skip 策略应标记 skipped: %r" % out.get("cutPrecheckPolicy"))
    expect(doc.FeatureManager.calls and doc.ray_calls == [],
           "skip 应跳过预检并正常生成切除: calls=%r rays=%r" % (doc.FeatureManager.calls, doc.ray_calls))
    expect(out.get("zeroRemoval") is False and abs(out.get("volumeRemovedMm3", 0) - 25.0) < 1e-6,
           "skip 后仍应做体积复核: %r" % out)
    expect(out.get("directionPrecheck", {}).get("available") is True
           and out.get("worldAxisDirection") == "+z",
           "skip 也应有方向回执: %r" % out.get("directionPrecheck"))


def test_small_profile_through_not_blocked():
    doc = _Doc(body_box=([0, 0, 0], [100, 100, 50]), remove_mm3=30.0)
    out = _with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=10.0, end="through_all", cut=True))
    expect(len(doc.FeatureManager.calls) == 1, "小轮廓贯穿不应被整圈阻断: %r" % doc.FeatureManager.calls)
    guard = out.get("fullSectionGuard") or {}
    expect(guard.get("checked") is True and guard.get("blocked") is False
           and guard.get("metrics", {}).get("fullFootprint") is False,
           "小轮廓 fullFootprint 应为 False: %r" % guard)


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("PASS", name)
    print("ALL PASS regression_direction_precheck_p1 (%d)" % len(tests))


if __name__ == "__main__":
    main()