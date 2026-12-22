# -*- coding: utf-8 -*-
"""Q5 离线回归：放样前置检查（上视尾草图雷区 + 实体平面按面选不支持）。

不需要 SolidWorks，不连接 COM：
    D:\\Python\\python.exe scripts\\regression_loft_q5.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import sw_com  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


class FakeRef:
    def GetTypeName2(self):
        return "RefPlane"


class FakeFace:
    def __init__(self, normal):
        self.Normal = tuple(float(v) for v in normal)


class FakeSketchObject:
    def __init__(self, kind, normal=None):
        self._kind = kind
        self._normal = normal

    def GetReferenceEntity(self, entity_type):
        entity_type.value = 4 if self._kind == "refplane" else (2 if self._kind == "face" else 0)
        if self._kind == "refplane":
            return FakeRef()
        if self._kind == "face":
            return FakeFace(self._normal or (0.0, 0.0, 1.0))
        return None


class FakeSketchFeature:
    def __init__(self, name, kind="refplane", normal=None, suppressed=False):
        self.Name = name
        self._kind = kind
        self._normal = normal
        self._suppressed = bool(suppressed)

    @property
    def IsSuppressed(self):
        return self._suppressed

    def GetTypeName2(self):
        return "ProfileFeature"

    def GetSpecificFeature2(self):
        return FakeSketchObject(self._kind, self._normal)


class FakeRefPlane:
    def __init__(self, name, axes):
        self.Name = name
        self.axes = axes

    def GetTypeName2(self):
        return "RefPlane"


class FakeFeature:
    def __init__(self, name="放样1"):
        self.Name = name


class FakeFM:
    def __init__(self):
        self.calls = 0

    def InsertProtrusionBlend2(self, *args):
        self.calls += 1
        return FakeFeature()


class FakeDoc:
    def __init__(self):
        self.FeatureManager = FakeFM()
        self.SelectionManager = SimpleNamespace()

    def GetType(self):
        return 1

    def ClearSelection2(self, _flag=True):
        return True


FRAMES: dict[str, list[dict]] = {}
SELECTED: dict[str, list[str]] = {"calls": [], "count": 0}


def fake_frames(feat):
    return FRAMES.get(getattr(feat, "Name", ""), [])


def fake_tree_items(_doc):
    return TREE


def fake_ref_plane_axes(feat):
    return getattr(feat, "axes", None)


def fake_select(_doc, name, _kind, append=False, mark=0):
    if append:
        SELECTED["calls"].append(name)
        SELECTED["count"] += 1
    else:
        SELECTED["calls"] = [name]
        SELECTED["count"] = 1
    return True


def fake_selection_count(_doc):
    return SELECTED["count"]


def fake_loft_sketch_entries(_doc):
    return [(name, feat) for name, kind, feat in TREE
            if kind == "ProfileFeature" and not getattr(feat, "IsSuppressed", False)]


def frame(normal, origin):
    return {"n": [float(v) for v in normal], "origin_mm": [float(v) for v in origin]}


TREE: list = []


def with_patches(fn):
    saved = {
        "_byref_int": sw_com._byref_int,
        "_sketch_frames": sw_com._sketch_frames,
        "_loft_sketch_entries": sw_com._loft_sketch_entries,
        "tree_items": sw_com.tree_items,
        "ref_plane_axes": sw_com.ref_plane_axes,
        "select_by_id2": sw_com.select_by_id2,
        "_selection_count": sw_com._selection_count,
    }
    sw_com._byref_int = lambda value=0: SimpleNamespace(value=int(value))
    sw_com._sketch_frames = fake_frames
    sw_com._loft_sketch_entries = fake_loft_sketch_entries
    sw_com.tree_items = fake_tree_items
    sw_com.ref_plane_axes = fake_ref_plane_axes
    sw_com.select_by_id2 = fake_select
    sw_com._selection_count = fake_selection_count
    try:
        return fn()
    finally:
        for key, value in saved.items():
            setattr(sw_com, key, value)


def reset_tracking():
    SELECTED["calls"] = []
    SELECTED["count"] = 0
    FRAMES.clear()


def test_helpers() -> None:
    def run() -> None:
        refplane = FakeSketchFeature("草图1", "refplane")
        info = sw_com._sketch_reference_info(refplane)
        expect(info["kind"] == "refplane" and info["type"] == "RefPlane",
               f"RefPlane 识别失败: {info}")

        face = FakeSketchFeature("草图2", "face", normal=(0.0, 2.0, 0.0))
        info = sw_com._sketch_reference_info(face)
        expect(info["kind"] == "planar_face", f"实体平面识别失败: {info}")
        expect(abs(info["normal"][1] - 1.0) < 1e-9, f"平面法向未归一: {info}")

        reset_tracking()
        FRAMES["草图1"] = [frame((0, 0, 1), (0, 0, 0))]
        FRAMES["草图2"] = [frame((0, 0, 1), (0, 0, 50))]
        FRAMES["草图3"] = [frame((0, 1, 0), (0, 0, 0))]
        entries = [("草图1", FakeSketchFeature("草图1")),
                   ("草图2", FakeSketchFeature("草图2")),
                   ("草图3", FakeSketchFeature("草图3"))]
        hit = sw_com._loft_preflight_trailing_top(entries, ["草图1", "草图2"])
        expect(hit is not None and hit["sketch"] == "草图3", f"上视尾草图应被拦: {hit}")
        expect(sw_com._loft_preflight_trailing_top(entries[:2], ["草图1", "草图2"]) is None,
               "最后一张是轮廓草图时不应拦")
        front_entries = entries[:2] + [("草图3", FakeSketchFeature("草图3"))]
        FRAMES["草图3"] = [frame((0, 0, 1), (0, 0, 0))]
        expect(sw_com._loft_preflight_trailing_top(front_entries, ["草图1", "草图2"]) is None,
               "前视尾草图不应误拦")
        top_first = [("草图3", FakeSketchFeature("草图3")), entries[0], entries[1]]
        expect(sw_com._loft_preflight_trailing_top(top_first, ["草图1", "草图2"]) is None,
               "上视草图在轮廓之前时不应误拦")
        FRAMES["草图3"] = [frame((0, 1, 0), (0, 0, 0))]
        expect(sw_com._loft_preflight_trailing_top(
            [entries[0], entries[2]], ["草图1"]) is not None,
            "最后草图在轮廓之外且在上视面时应拦")

    with_patches(run)


def test_sketch_frame_math() -> None:
    """ModelToSketchTransform 只能按模型→草图解释，不能把平移 t 当原点。"""

    class _Mat:
        def __init__(self, data):
            self.ArrayData = data

    class _Sk:
        def __init__(self, data):
            self.ModelToSketchTransform = _Mat(data)

    class _Feat:
        def __init__(self, data):
            self._sk = _Sk(data)

        def GetSpecificFeature2(self):
            return self._sk

    def check(raw, exp_n, exp_o, label):
        frames = sw_com._sketch_frames(_Feat(raw))
        expect(len(frames) == 1, f"{label}: 应只返回 1 个真解释，实际 {frames}")
        fr = frames[0]
        expect(all(abs(a - b) < 1e-6 for a, b in zip(fr["n"], exp_n)),
               f"{label}: 法向不符 {fr}")
        expect(all(abs(a - b) < 1e-6 for a, b in zip(fr["origin_mm"], exp_o)),
               f"{label}: 原点不符 {fr}，应为 {exp_o}")

    # SW2024 实测：front 偏移 30
    check([1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, -0.03, 1, 0, 0, 0],
          [0, 0, 1], [0, 0, 30], "front+30")
    # SW2024 实测：top 偏移 25
    check([1, 0, 0, 0, 0, 1, 0, -1, 0, 0, 0, -0.025, 1, 0, 0, 0],
          [0, 1, 0], [0, 25, 0], "top+25")
    # SW2024 实测：实体上视面 y=15
    check([1, 0, 0, 0, 0, 1, 0, -1, 0, 0, 0, -0.015, 1, 0, 0, 0],
          [0, 1, 0], [0, 15, 0], "face y=15")


def test_plane_match_success() -> None:
    reset_tracking()
    global TREE
    front = FakeRefPlane("前视基准面", {"n": [0, 0, 1], "origin_mm": [0, 0, 0]})
    base = FakeRefPlane("基准面1", {"n": [0, 0, 1], "origin_mm": [0, 0, 50]})
    s1 = FakeSketchFeature("草图1")
    s2 = FakeSketchFeature("草图2")
    TREE = [("前视基准面", "RefPlane", front), ("基准面1", "RefPlane", base),
            ("草图1", "ProfileFeature", s1), ("草图2", "ProfileFeature", s2)]
    FRAMES["草图1"] = [frame((0, 0, 1), (0, 0, 0))]
    FRAMES["草图2"] = [frame((0, 0, 1), (0, 0, 50))]

    def run():
        doc = FakeDoc()
        result = sw_com.loft(doc, planes=["front", "基准面1"])
        expect(result["pickedBy"] == "plane-match", f"pickedBy 不符: {result}")
        expect([m["sketch"] for m in result["planeMatches"]] == ["草图1", "草图2"],
               f"planeMatches 不符: {result}")
        expect(doc.FeatureManager.calls == 1, "应只调用一次 InsertProtrusionBlend2")
        expect(SELECTED["calls"] == ["草图1", "草图2"], f"选择顺序不符: {SELECTED}")

    with_patches(run)


def test_trailing_top_blocked_before_selection() -> None:
    reset_tracking()
    global TREE
    front = FakeRefPlane("前视基准面", {"n": [0, 0, 1], "origin_mm": [0, 0, 0]})
    base = FakeRefPlane("基准面1", {"n": [0, 0, 1], "origin_mm": [0, 0, 50]})
    s1 = FakeSketchFeature("草图1")
    s2 = FakeSketchFeature("草图2")
    s3 = FakeSketchFeature("草图3")
    TREE = [("前视基准面", "RefPlane", front), ("基准面1", "RefPlane", base),
            ("草图1", "ProfileFeature", s1), ("草图2", "ProfileFeature", s2),
            ("草图3", "ProfileFeature", s3)]
    FRAMES["草图1"] = [frame((0, 0, 1), (0, 0, 0))]
    FRAMES["草图2"] = [frame((0, 0, 1), (0, 0, 50))]
    FRAMES["草图3"] = [frame((0, 1, 0), (0, 0, 0))]

    def run():
        doc = FakeDoc()
        try:
            sw_com.loft(doc, profiles=["草图1", "草图2"])
        except sw_com.SwError as exc:
            msg = str(exc)
            expect(msg.startswith("LOFT_TRAILING_TOP_SKETCH："), f"错误码不符: {msg}")
            expect("草图3" in msg and "上视面" in msg and "之前" in msg and "profiles" in msg,
                   f"修复提示不全: {msg}")
        else:
            raise AssertionError("上视尾草图应在前置检查被拦")
        expect(doc.FeatureManager.calls == 0, "被拦时不应调用放样")
        expect(SELECTED["calls"] == [], f"被拦时不应先选对象: {SELECTED}")

    with_patches(run)


def test_trailing_top_before_contours_allowed() -> None:
    reset_tracking()
    global TREE
    front = FakeRefPlane("前视基准面", {"n": [0, 0, 1], "origin_mm": [0, 0, 0]})
    s_top = FakeSketchFeature("草图1")
    s_front = FakeSketchFeature("草图2")
    s_base = FakeSketchFeature("草图3")
    TREE = [("前视基准面", "RefPlane", front),
            ("草图1", "ProfileFeature", s_top),
            ("草图2", "ProfileFeature", s_front),
            ("草图3", "ProfileFeature", s_base)]
    FRAMES["草图1"] = [frame((0, 1, 0), (0, 0, 0))]
    FRAMES["草图2"] = [frame((0, 0, 1), (0, 0, 0))]
    FRAMES["草图3"] = [frame((0, 0, 1), (0, 0, 30))]

    def run():
        doc = FakeDoc()
        result = sw_com.loft(doc, profiles=["草图2", "草图3"])
        expect(result["pickedBy"] == "explicit", f"pickedBy 不符: {result}")
        expect(doc.FeatureManager.calls == 1, "上视草图在前时应允许放样")

    with_patches(run)


def test_face_plane_blocked_with_hint() -> None:
    reset_tracking()
    global TREE
    front = FakeRefPlane("前视基准面", {"n": [0, 0, 1], "origin_mm": [0, 0, 0]})
    base = FakeRefPlane("基准面1", {"n": [0, 0, 1], "origin_mm": [0, 0, 50]})
    face = FakeSketchFeature("草图1", "face", normal=(0, 0, 1))
    s2 = FakeSketchFeature("草图2")
    TREE = [("前视基准面", "RefPlane", front), ("基准面1", "RefPlane", base),
            ("草图1", "ProfileFeature", face), ("草图2", "ProfileFeature", s2)]
    FRAMES["草图1"] = [frame((0, 0, 1), (0, 0, 20))]
    FRAMES["草图2"] = [frame((0, 0, 1), (0, 0, 50))]

    def run():
        doc = FakeDoc()
        try:
            sw_com.loft(doc, planes=["front", "基准面1"])
        except sw_com.SwError as exc:
            msg = str(exc)
            expect(msg.startswith("LOFT_PROFILE_ON_FACE_UNSUPPORTED："), f"错误码不符: {msg}")
            expect("草图1" in msg and "PlanarFace" in msg and "profiles" in msg and "基准面" in msg,
                   f"实体平面提示不全: {msg}")
        else:
            raise AssertionError("实体平面草图按面选应被清楚拒绝")
        expect(doc.FeatureManager.calls == 0, "被拦时不应调用放样")
        expect(SELECTED["calls"] == [], "被拦时不应先选对象")

    with_patches(run)


def test_not_on_plane_lists_face_sketches() -> None:
    reset_tracking()
    global TREE
    front = FakeRefPlane("前视基准面", {"n": [0, 0, 1], "origin_mm": [0, 0, 0]})
    base = FakeRefPlane("基准面1", {"n": [0, 0, 1], "origin_mm": [0, 0, 50]})
    face = FakeSketchFeature("草图1", "face", normal=(0, 1, 0))
    s2 = FakeSketchFeature("草图2")
    TREE = [("前视基准面", "RefPlane", front), ("基准面1", "RefPlane", base),
            ("草图1", "ProfileFeature", face), ("草图2", "ProfileFeature", s2)]
    FRAMES["草图1"] = [frame((0, 1, 0), (0, 0, 0))]
    FRAMES["草图2"] = [frame((0, 0, 1), (0, 0, 50))]

    def run():
        doc = FakeDoc()
        try:
            sw_com.loft(doc, planes=["front", "基准面1"])
        except sw_com.SwError as exc:
            msg = str(exc)
            expect(msg.startswith("LOFT_PROFILE_NOT_ON_PLANE："), f"错误码不符: {msg}")
            expect("实体平面" in msg and "草图1" in msg and "profiles" in msg,
                   f"未列出实体平面草图提示: {msg}")
        else:
            raise AssertionError("没有匹配草图应报错")

    with_patches(run)


def main() -> int:
    test_helpers()
    test_sketch_frame_math()
    test_plane_match_success()
    test_trailing_top_blocked_before_selection()
    test_trailing_top_before_contours_allowed()
    test_face_plane_blocked_with_hint()
    test_not_on_plane_lists_face_sketches()
    print("OK: Q5 loft preflight regression passed (top-trailing / planar-face / plane-match)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())