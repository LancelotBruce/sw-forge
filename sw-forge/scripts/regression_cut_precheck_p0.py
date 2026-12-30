"""P0 回归：cut 朝料预检只提示不阻断 + 仅削边角/薄残留合法切除（离线，不连 SW）。

背景（2026-12-28 壳体_v4 实战）：草图点/形心样品射线可能全部落在实体外而判空，
但轮廓仍切到边角/薄小残留，是合法切除；默认预检不能硬拦 CUT_DIRECTION_EMPTY。
真正朝空的切除由切除后体积复核（CUT_ZERO_REMOVAL）回滚兜底。

覆盖：
1. 预检样品全朝空但实际切除去掉少量体积 -> extrude 成功，只提示 warning，不阻断；
2. 单向切除且请求方向判空 -> 只按请求方向试切一次，不自动换向；
3. 只按请求方向未生成特征 -> 报 CUT_DIRECTION_EMPTY，不落到反向/through_all 兜底；
4. 真朝空（体积不变）-> CUT_ZERO_REMOVAL 并回滚新建特征；
5. skip_cut_precheck=true 跳过采样提示但切除前体积照读，零去料回滚仍生效。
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
        self.ReverseDir = reverse
        self.FlipSideToCut = False


class _Feat:
    def __init__(self, name="切除1", reverse=False):
        self.Name = name
        self._reverse = reverse

    def GetTypeName2(self):
        return "Cut"

    def GetDefinition(self):
        return _Defn(self._reverse)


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
        # _cut_args 第 3 个元素是 Dir(reverse)
        self.calls.append((args[1], args[2]))
        return self.doc.do_cut(bool(args[2]))


class _Doc:
    """极简零件：vol_mm3 初始体积；do_cut 按脚本返回特征并改体积（或 None/不改）。"""

    def __init__(self, vol_mm3=1000.0, remove_mm3=0.0, cut_ok=True,
                 ray_hit=None, one_dir_ok=None):
        self.vol_m3 = vol_mm3 / 1.0e9
        self.remove_mm3 = float(remove_mm3)
        self.cut_ok = cut_ok
        self.one_dir_ok = one_dir_ok
        self.ray_hit = ray_hit or (lambda dx, dy, dz: False)
        self.ray_calls = []
        self.cleared = 0
        self.feat = _Feat()
        self.FeatureManager = _FM(self)
        self.Extension = _Ext(self)

    def GetMassProperties2(self, *a):
        return [0.0, 0.0, 0.0, self.vol_m3, 0.0, 0.0]

    def ClearSelection2(self, flag):
        self.cleared += 1

    def do_cut(self, reverse):
        if self.one_dir_ok is not None and bool(reverse) != bool(self.one_dir_ok):
            return None
        if not self.cut_ok:
            return None
        if self.remove_mm3:
            self.vol_m3 -= self.remove_mm3 / 1.0e9
        return self.feat


_FRAME = {
    "origin_mm": [0.0, 0.0, 10.0],
    "u": [1.0, 0.0, 0.0],
    "v": [0.0, 1.0, 0.0],
    "n": [0.0, 0.0, 1.0],
}


def _with_patches(fn):
    saved = {}
    names = ("_profile_spatial_frame", "sketch_outline_precheck", "rollback",
             "_require_part", "find_feature", "_clear_selection", "_select",
             "tree_items", "_select_profile_and_reference")
    for n in names:
        saved[n] = getattr(sw_feature, n, None)
    rolled = []
    sw_feature._profile_spatial_frame = lambda profile: dict(_FRAME)
    sw_feature.sketch_outline_precheck = lambda profile: None
    sw_feature._require_part = lambda doc, what: None
    sw_feature.find_feature = lambda doc, name: _Profile()
    sw_feature._clear_selection = lambda doc: None
    sw_feature._select = lambda *a, **k: True
    sw_feature.tree_items = lambda doc: []
    sw_feature._select_profile_and_reference = lambda doc, profile, ref: None
    sw_feature.rollback = lambda doc, seq: (rolled.extend(seq), list(seq))[1]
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


def test_edge_residual_cut_not_blocked():
    doc = _Doc(vol_mm3=1000.0, remove_mm3=2.5)  # 只削掉 2.5 mm³ 边角
    out = _with_patches(lambda rolled: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=2.0, end="blind",
        cut=True, one_way=True))
    expect(len(doc.FeatureManager.calls) == 1, "请求方向判空时应只试请求方向一次: %r" % doc.FeatureManager.calls)
    expect(doc.FeatureManager.calls[0][1] is False, "one_way 请求方向 reverse=False 不应换向: %r" % doc.FeatureManager.calls)
    expect(out["cutPrecheckPolicy"] == "warn", "默认策略应为 warn: %r" % out)
    mp = out.get("materialPrecheck") or {}
    expect(mp.get("performed") and mp.get("policy") == "warn" and mp.get("advisoryOnly") is True,
           "预检应记录 advisory 元数据: %r" % mp)
    expect(mp.get("requestedDirectionEmpty") is True and mp.get("anySideHasMaterial") is False,
           "样品应全朝空: %r" % mp)
    expect(out.get("zeroRemoval") is False and abs(out.get("volumeRemovedMm3", 0) - 2.5) < 1e-6,
           "体积复核应记录去料 2.5: %r" % out)
    warn = out.get("warning") or ""
    expect("边角/薄残留" in warn and "仅提示不阻断" in warn, "应给出只提示不阻断的 warning: %r" % warn)


def test_one_way_requested_empty_no_silent_flip():
    # 请求方向(+z)朝空、反向(-z)有料；请求方向没生成特征 -> 不得改试反向
    def hit(dx, dy, dz):
        return dz < 0

    # 请求方向 reverse=False 不生成特征；只有反向 reverse=True 才能切到料
    doc = _Doc(vol_mm3=1000.0, remove_mm3=50.0, ray_hit=hit, one_dir_ok=True)
    def call(rolled):
        try:
            sw_feature.extrude(doc, sketch_name="草图1", depth_mm=2.0, end="blind",
                               cut=True, one_way=True)
        except sw_feature.SwError as exc:
            return exc
        return None
    err = _with_patches(call)
    expect(err is not None and str(err).startswith("CUT_DIRECTION_EMPTY"), "空请求方向应报 CUT_DIRECTION_EMPTY: %r" % err)
    expect(len(doc.FeatureManager.calls) == 1 and doc.FeatureManager.calls[0][1] is False,
           "禁止自动换向试反向: %r" % doc.FeatureManager.calls)
    data = getattr(err, "data", {}) or {}
    expect(data.get("restrictedToRequestedDirection") is True, "err.data 应标 restricted: %r" % data)
    diag = data.get("diagnosis") or {}
    expect(diag.get("code") == "DIRECTION_LIKELY_REVERSED", "反向有料应判方向反: %r" % diag)
    expect(diag.get("oppositeHitCount", 0) > 0 and diag.get("requestedHitCount") == 0, diag)
    samples = data.get("samples") or []
    expect(len(samples) == 5 and all("pointMm" in s and s.get("requestedHit") is False
                                     and s.get("oppositeHit") is True for s in samples),
           "err.data 应回显采样点及双向命中: %r" % samples)
    expect("采样点" in str(err) and "DIRECTION_LIKELY_REVERSED" in str(err), str(err))


def test_empty_both_directions_diagnosed_as_sketch_outside():
    # 两个方向都打不到面：模拟内腔缺退让弧、孔圆落在壁外
    doc = _Doc(vol_mm3=1000.0, remove_mm3=0.0, cut_ok=False, ray_hit=lambda dx, dy, dz: False)
    def call(rolled):
        try:
            sw_feature.extrude(doc, sketch_name="草图1", depth_mm=2.0, end="blind",
                               cut=True, one_way=True)
        except sw_feature.SwError as exc:
            return exc
        return None
    err = _with_patches(call)
    expect(err is not None and str(err).startswith("CUT_DIRECTION_EMPTY"), "应报 CUT_DIRECTION_EMPTY: %r" % err)
    data = getattr(err, "data", {}) or {}
    diag = data.get("diagnosis") or {}
    expect(diag.get("code") == "SKETCH_OUTSIDE_MATERIAL_OR_CONTOUR_MISSING", diag)
    expect(diag.get("requestedHitCount") == 0 and diag.get("oppositeHitCount") == 0, diag)
    expect(len(diag.get("samplePoints") or []) == 5, diag)
    expect(any("退让弧" in a or "壁外" in a for a in (diag.get("likelyCauses") or [])), diag)
    expect("SKETCH_OUTSIDE_MATERIAL_OR_CONTOUR_MISSING" in str(err) and "退让弧" in str(err), str(err))


def test_true_empty_cut_rolled_back():
    doc = _Doc(vol_mm3=1000.0, remove_mm3=0.0)  # 体积不变 = 真没切到料
    rolled_names = []
    def call(rolled):
        try:
            sw_feature.extrude(doc, sketch_name="草图1", depth_mm=2.0, end="blind",
                               cut=True, one_way=True)
        except sw_feature.SwError as exc:
            rolled_names.extend(rolled)
            return exc
        return None
    err = _with_patches(call)
    expect(err is not None and str(err).startswith("CUT_ZERO_REMOVAL"), "零去料应报 CUT_ZERO_REMOVAL: %r" % err)
    expect(rolled_names == ["切除1"], "应回滚新建特征 切除1: %r" % rolled_names)
    expect(len(doc.FeatureManager.calls) == 1, "零去料场景只应尝试请求方向一次: %r" % doc.FeatureManager.calls)


def test_skip_precheck_still_guards_zero_removal():
    doc = _Doc(vol_mm3=1000.0, remove_mm3=0.0)
    rolled_names = []
    def call(rolled):
        try:
            sw_feature.extrude(doc, sketch_name="草图1", depth_mm=2.0, end="blind",
                               cut=True, one_way=True, skip_cut_precheck=True)
        except sw_feature.SwError as exc:
            rolled_names.extend(rolled)
            return exc
        return None
    err = _with_patches(call)
    expect(err is not None and str(err).startswith("CUT_ZERO_REMOVAL"), "skip 预检仍应拦住零去料: %r" % err)
    expect(doc.ray_calls == [], "skip_cut_precheck=true 不应调用 SelectByRay: %r" % doc.ray_calls)
    expect(rolled_names == ["切除1"], "skip 场景仍应回滚: %r" % rolled_names)


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("PASS", name)
    print("ALL PASS regression_cut_precheck_p0 (%d)" % len(tests))


if __name__ == "__main__":
    main()