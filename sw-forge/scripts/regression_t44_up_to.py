# -*- coding: utf-8 -*-
"""T44 拉伸终止条件（成形到下一面/到面/到体）离线契约与预检回归。

覆盖：
  - build_spec 接受/拒绝 up_to_* 参数组合；
  - FeatureExtrusion3 的终止条件枚举与双向 both_ends 参数；
  - 终止参考选择：面点（mark=1）、基准面、实体（mark=1）；
  - 写前阻断：无实体时 up_to_next、参考面在反方向、找不到目标体；
  - 写后回读成功/不一致回滚；
  - build 步骤透传新参数。

    python scripts/regression_t44_up_to.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import build_spec  # noqa: E402
import sw_feature  # noqa: E402
from sw_core import SwError  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, substr):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        expect(substr in str(exc), "error %r missing %r" % (str(exc), substr))
        return exc
    raise AssertionError("expected exception containing %r" % substr)


def bad_spec(case, substr=None):
    try:
        build_spec.validate_build_steps(case)
    except build_spec.BuildSpecError as exc:
        if substr:
            expect(substr in str(exc), "message %r missing %r" % (str(exc), substr))
        return
    raise AssertionError("expected BuildSpecError for %r" % (case,))


class FakeProfile:
    Name = "草图1"
    selects = []

    def Select2(self, append, mark):
        self.selects.append((append, mark))
        return True


class FakeBody:
    def __init__(self, name):
        self.Name = name
        self.selected = []

    def Select(self, append, mark):
        self.selected.append((append, mark))
        return True


class FakeExtension:
    def __init__(self, doc):
        self.doc = doc
        self.last = None

    def SelectByID2(self, name, kind, x, y, z, append, mark, callout, opt):
        self.doc.selections.append((name, kind, append, mark))
        if kind == "FACE":
            return self.doc.face_select_ok
        if kind == "PLANE":
            return name in self.doc.planes
        if kind == "SOLIDBODY":
            return any(b.Name == name for b in self.doc.bodies)
        return False

    def GetLastFeatureAdded(self):
        return self.last


class FakeFeature:
    def __init__(self, name="凸台-拉伸2"):
        self.Name = name

    def GetTypeName2(self):
        return "Extrusion"

    def GetDefinition(self):
        return object()


class FakeFM:
    def __init__(self, doc):
        self.doc = doc
        self.calls = []
        self.return_feature = True

    def FeatureExtrusion3(self, *args):
        self.calls.append(args)
        self.doc.last_args = args
        if not self.return_feature:
            return None
        feat = FakeFeature()
        self.doc.Extension.last = feat
        return feat

    def FeatureCut4(self, *args):
        self.calls.append(("cut", args))
        if not self.return_feature:
            return None
        feat = FakeFeature("切除-拉伸1")
        self.doc.Extension.last = feat
        return feat


class FakeDoc:
    def __init__(self, bodies=("实体1",), face_select_ok=True, planes=()):
        self.bodies = [FakeBody(n) for n in bodies]
        self.face_select_ok = face_select_ok
        self.planes = set(planes)
        self.selections = []
        self.cleared = 0
        self.last_args = None
        self.Extension = FakeExtension(self)
        self.FeatureManager = FakeFM(self)

    def ClearSelection2(self, *_a):
        self.cleared += 1
        return True

    def GetBodies2(self, kind, visible):
        return list(self.bodies) if kind == 0 else []


def with_patches(patches, fn):
    old = {name: getattr(sw_feature, name) for name in patches}
    try:
        for name, value in patches.items():
            setattr(sw_feature, name, value)
        return fn()
    finally:
        for name, value in old.items():
            setattr(sw_feature, name, value)


def run_extrude(doc, profile, end="blind", end_condition=None, end_ref=None,
                up_to=None, both_ends=False, reverse=False, cut=False,
                frame=None, readback=None, geom=None, rollback_log=None):
    rb = readback if readback is not None else {
        "available": True, "forward": {"code": 11, "name": "up_to_next"},
        "reverse": {"code": 11, "name": "up_to_next"}, "references": {},
    }
    g = geom if geom is not None else {
        "volume_mm3": 123.456, "surface_area_mm2": 78.9,
    }
    rb_log = rollback_log if rollback_log is not None else []

    def fake_snapshot(_doc):
        return dict(g)

    def fake_rollback(_doc, name):
        rb_log.append(name)
        return [name]

    return with_patches({
        "_require_part": lambda doc, what: None,
        "find_feature": lambda doc, name: profile,
        "tree_items": lambda doc: [("草图1", "ProfileFeature", profile)],
        "_profile_spatial_frame": lambda _p: frame,
        "_read_extrusion_end_info": lambda _f, *_a: rb,
        "geometry_snapshot": fake_snapshot,
        "_rollback_created_feature": fake_rollback,
    }, lambda: sw_feature.extrude(
        doc, sketch_name="草图1", depth_mm=10.0, end=end,
        end_condition=end_condition, end_ref=end_ref, up_to=up_to,
        both_ends=both_ends, reverse=reverse, cut=cut, merge=False,
    ))


def main():
    # --- 1. build_spec 契约 ---
    build_spec.validate_build_steps([
        {"op": "extrude", "end": "up_to_next", "both_ends": True},
        {"op": "extrude", "end": "up_to_face",
         "end_ref": {"point_mm": [10, 0, 20], "normal": [0, 0, 1]}},
        {"op": "extrude", "end": "up_to_face", "end_ref": {"plane": "基准面1"}},
        {"op": "extrude", "end": "up_to_face", "end_condition": "up_to_face",
         "up_to": "top"},
        {"op": "extrude", "end": "up_to_surface",
         "end_ref": {"face_point_mm": [10, 0, 20]}},
        {"op": "extrude", "end": "up_to_body", "end_ref": "实体1"},
        {"op": "extrude", "end": "up_to_body", "up_to": {"body": "实体1"}},
        {"op": "cut", "end": "up_to_body", "end_ref": {"index": 2}},
        {"op": "cut", "end": "up_to_next"},
        {"op": "extrude", "end_condition": "up_to_next"},
    ])
    bad_spec([{"op": "extrude", "end": "up_to_face"}], "需要 end_ref/up_to")
    bad_spec([{"op": "extrude", "end": "up_to_body"}], "需要 end_ref/up_to")
    bad_spec([{"op": "extrude", "end": "up_to_next", "end_ref": "top"}],
             "不需要 end_ref/up_to")
    bad_spec([{"op": "extrude", "end": "blind", "end_ref": "top"}],
             "只有 up_to_*")
    bad_spec([{"op": "extrude", "end": "up_to_face", "both_ends": True,
               "end_ref": "top"}], "both_ends")
    bad_spec([{"op": "extrude", "end": "up_to_next", "thin": True}], "thin=true")
    bad_spec([{"op": "extrude", "end": "up_to_face",
               "end_ref": {"point_mm": [1, 2]}}], "三个数字")
    bad_spec([{"op": "extrude", "end": "up_to_face",
               "end_ref": {"point_mm": [1, 2, 3], "normal": [0, 0, 0]}}],
             "零向量")
    bad_spec([{"op": "extrude", "end": "up_to_body",
               "end_ref": {"body": "实体1", "index": 1}}], "二选一")
    bad_spec([{"op": "extrude", "end": "up_to_body",
               "end_ref": {"index": 0}}], "从 1 起")
    bad_spec([{"op": "extrude", "end": "through_all",
               "end_condition": "up_to_next"}], "冲突")

    # --- 2. up_to_next 双向：Sd=False, T1=T2=11 ---
    doc = FakeDoc()
    profile = FakeProfile()
    out = run_extrude(doc, profile, end="up_to_next", both_ends=True)
    args = doc.last_args
    expect(args is not None, "FeatureExtrusion3 not called")
    expect(args[0] is False, "both_ends should set Sd=False: %r" % (args[0],))
    expect(args[3] == 11 and args[4] == 11, "T1/T2 should be 11: %r" % (args[3:5],))
    expect(out["endConditionVerified"] is True, out)
    expect(out["bothEnds"] is True and out["volume_mm3"] == 123.456, out)
    expect(profile.selects and profile.selects[-1] == (False, 0), profile.selects)

    # --- 3. up_to_face：按面点选 FACE mark=1 ---
    doc = FakeDoc()
    profile = FakeProfile()
    rb = {
        "available": True,
        "forward": {"code": 4, "name": "up_to_face"},
        "reverse": {"code": 0, "name": "blind"},
        "references": {
            "forward": {"referenceType": 2, "entity": {"type": "IFace2", "name": "面1"}},
            "reverse": {"referenceType": 0, "entity": None},
        },
    }
    out = run_extrude(
        doc, profile, end="up_to_face",
        end_ref={"point_mm": [10, 0, 20], "normal": [0, 0, 1]},
        frame={"origin_mm": [0, 0, 0], "n": [0, 0, 1]},
        readback=rb,
    )
    expect(any(k == "FACE" and a is True and m == 1
               for (_n, k, a, m) in doc.selections), doc.selections)
    expect(doc.last_args[3] == 4 and doc.last_args[0] is True, doc.last_args)
    expect(out["endReferenceVerified"] is True, out)

    # --- 4. 参考面在反方向：写前阻断，零特征调用 ---
    doc = FakeDoc()
    profile = FakeProfile()
    err = expect_raises(lambda: run_extrude(
        doc, profile, end="up_to_face",
        end_ref={"point_mm": [0, 0, -10], "normal": [0, 0, 1]},
        frame={"origin_mm": [0, 0, 0], "n": [0, 0, 1]},
    ), "END_CONDITION_UNRESOLVED")
    expect("不在拉伸方向前方" in str(err), str(err))
    expect(doc.FeatureManager.calls == [], doc.FeatureManager.calls)

    # --- 5. up_to_face 基准面名 ---
    doc = FakeDoc(planes={"前视基准面"})
    profile = FakeProfile()
    rb_plane = {
        "available": True,
        "forward": {"code": 4, "name": "up_to_face"},
        "reverse": {"code": 0, "name": "blind"},
        "references": {"forward": {"entity": {"type": "IRefPlane", "name": "前视基准面"}}},
    }
    with_patches({"_pick_plane": lambda d, n: ("前视基准面", None)}, lambda: run_extrude(
        doc, profile, end="up_to_face", end_ref={"plane": "front"}, readback=rb_plane))
    expect(any(k == "PLANE" and a is True and m == 1
               for (_n, k, a, m) in doc.selections), doc.selections)

    # --- 6. up_to_body：按实体名选 SOLIDBODY mark=1 ---
    doc = FakeDoc(bodies=("实体1", "实体2"))
    profile = FakeProfile()
    rb_body = {
        "available": True,
        "forward": {"code": 7, "name": "up_to_body"},
        "reverse": {"code": 0, "name": "blind"},
        "references": {"forward": {"entity": {"type": "IBody2", "name": "实体2"}}},
    }
    out = run_extrude(doc, profile, end="up_to_body", end_ref={"body": "实体2"},
                      readback=rb_body)
    expect(any(n == "实体2" and k == "SOLIDBODY" and a is True and m == 1
               for (n, k, a, m) in doc.selections), doc.selections)
    expect(doc.last_args[3] == 7, doc.last_args)
    expect(out["endReferenceVerified"] is True, out)

    # 序号选体
    doc = FakeDoc(bodies=("实体1", "实体2"))
    profile = FakeProfile()
    run_extrude(doc, profile, end="up_to_body", end_ref={"index": 2}, readback=rb_body)
    expect(doc.selections[-1][0] == "实体2" and doc.selections[-1][3] == 1, doc.selections)

    # 字符串实体名（兼容 end_ref/up_to 直给实体名）
    doc = FakeDoc(bodies=("实体1", "实体2"))
    profile = FakeProfile()
    out = run_extrude(doc, profile, end="up_to_body", end_ref="实体2", readback=rb_body)
    expect(any(n == "实体2" and k == "SOLIDBODY" and a is True and m == 1
               for (n, k, a, m) in doc.selections), doc.selections)
    expect(out["endReferenceVerified"] is True, out)

    # --- 7. 预检：无实体 up_to_next、目标体不存在、选不中面 ---
    doc = FakeDoc(bodies=())
    profile = FakeProfile()
    expect_raises(lambda: run_extrude(doc, profile, end="up_to_next"),
                  "END_CONDITION_UNRESOLVED")
    expect(doc.FeatureManager.calls == [], doc.FeatureManager.calls)

    doc = FakeDoc(bodies=("实体1",))
    profile = FakeProfile()
    expect_raises(lambda: run_extrude(
        doc, profile, end="up_to_body", end_ref={"body": "不存在"}), "找不到目标实体")
    expect(doc.FeatureManager.calls == [], doc.FeatureManager.calls)

    doc = FakeDoc(face_select_ok=False)
    profile = FakeProfile()
    expect_raises(lambda: run_extrude(
        doc, profile, end="up_to_face",
        end_ref={"point_mm": [10, 0, 20], "normal": [0, 0, 1]},
        readback={"available": True, "forward": {"code": 4}, "reverse": {"code": 0},
                  "references": {}}), "选不中终止面参考点")
    expect(doc.FeatureManager.calls == [], doc.FeatureManager.calls)

    # --- 8. FeatureExtrusion3 返回 None -> END_CONDITION_UNRESOLVED ---
    doc = FakeDoc()
    doc.FeatureManager.return_feature = False
    profile = FakeProfile()
    expect_raises(lambda: run_extrude(doc, profile, end="up_to_next"),
                  "END_CONDITION_UNRESOLVED")

    # --- 9. 写后回读不一致 -> 回滚并报 END_CONDITION_VERIFY_FAILED ---
    doc = FakeDoc()
    profile = FakeProfile()
    rb_bad = {
        "available": True,
        "forward": {"code": 0, "name": "blind"},
        "reverse": {"code": 0, "name": "blind"},
        "references": {},
    }
    rb_log = []
    expect_raises(lambda: run_extrude(
        doc, profile, end="up_to_next", both_ends=True,
        readback=rb_bad, rollback_log=rb_log), "END_CONDITION_VERIFY_FAILED")
    expect(rb_log == ["凸台-拉伸2"], rb_log)

    # 参考回读为空 -> 也判定未通过并回滚
    rb_null_ref = {
        "available": True,
        "forward": {"code": 4, "name": "up_to_face"},
        "reverse": {"code": 0, "name": "blind"},
        "references": {"forward": {"entity": None}, "reverse": {"entity": None}},
    }
    rb_log = []
    expect_raises(lambda: run_extrude(
        FakeDoc(), FakeProfile(), end="up_to_face",
        end_ref={"point_mm": [10, 0, 20], "normal": [0, 0, 1]},
        frame={"origin_mm": [0, 0, 0], "n": [0, 0, 1]},
        readback=rb_null_ref, rollback_log=rb_log), "END_CONDITION_VERIFY_FAILED")
    expect(rb_log == ["凸台-拉伸2"], rb_log)

    # --- 10. build 步骤透传新参数 ---
    captured = []

    class PlainDoc:
        def GetFeatureCount(self):
            return 0

        def GetBodies2(self, _k, _v):
            return []

    def fake_extrude(doc, **kwargs):
        captured.append(kwargs)
        return {"name": "凸台-拉伸2", "type": "Extrusion"}

    res = with_patches({
        "_require_part": lambda doc, what: None,
        "doc_title": lambda doc: "Fake.Part",
        "tree_items": lambda doc: [],
        "_precheck_build_sketch_refs": lambda doc, steps: ([], set(), False),
        "geometry_snapshot": lambda doc: {"volume_mm3": 1.0},
        "extrude": fake_extrude,
    }, lambda: sw_feature.build(PlainDoc(), [
        {"op": "extrude", "sketch": "草图1", "end_condition": "up_to_face",
         "end_ref": {"point_mm": [10, 0, 20]}, "both_ends": False},
        {"op": "extrude", "sketch": "草图1", "end": "up_to_next", "both_ends": True},
    ]))
    expect(res["ok"] is True, res)
    expect(captured[0]["end_condition"] == "up_to_face", captured[0])
    expect(captured[0]["end_ref"] == {"point_mm": [10, 0, 20]}, captured[0])
    expect(captured[1]["end"] == "up_to_next" and captured[1]["both_ends"] is True,
           captured[1])

    # --- 11. 别名 up_to_surface -> up_to_face ---
    doc = FakeDoc(planes={"front"})
    profile = FakeProfile()
    out = run_extrude(doc, profile, end="up_to_surface", end_ref={"plane": "front"},
                      frame=None, readback={
                          "available": True,
                          "forward": {"code": 4, "name": "up_to_face"},
                          "reverse": {"code": 0, "name": "blind"},
                          "references": {"forward": {"entity": {"type": "IRefPlane"}}},
                      })
    expect(out["end"] == "up_to_face", out)

    # --- 12. 回读参考必须先 AccessSelections，否则 IFace2 返回 None ---
    class FakeFace:
        def GetType(self):
            return 2

        def GetFaceId(self):
            return 0

    class FakeDef:
        def __init__(self):
            self.accessed = 0
            self.released = 0

        def AccessSelections(self, doc_arg, sel_arg):
            expect(doc_arg is not None, "AccessSelections 要带 doc")
            self.accessed += 1
            return True

        def ReleaseSelectionAccess(self):
            self.released += 1
            return None

        def GetEndCondition(self, forward):
            return 4 if forward else 0

        def GetEndConditionReference(self, forward, ref_type):
            return FakeFace() if forward else None

    class FakeDefFeature:
        def __init__(self, data):
            self.data = data

        def GetDefinition(self):
            return self.data

    fake_def = FakeDef()
    info = sw_feature._read_extrusion_end_info(FakeDefFeature(fake_def), object())
    expect(fake_def.accessed == 1 and fake_def.released == 1,
           "AccessSelections/ReleaseSelectionAccess 未成对: %r/%r" % (fake_def.accessed, fake_def.released))
    expect(info["forward"]["code"] == 4 and info["reverse"]["code"] == 0, info)
    ref_ent = info["references"]["forward"]["entity"]
    expect("referenceType" in info["references"]["forward"], info)
    expect(ref_ent and ref_ent.get("swType") == 2 and ref_ent.get("faceId") == 0, ref_ent)
    expect(info["references"]["reverse"]["entity"] is None, info)

    print("PASS regression_t44_up_to (50 checks)")


if __name__ == "__main__":
    main()