# -*- coding: utf-8 -*-
"""离线回归：motion 运动负载（gravity / force / torque / loads）。

不连 SolidWorks、不连桥，用内存替身验证：
  1. gravity 默认 Axis=2 / ReverseDirection=True / Strength=9.80665 -> -Z；
     gravity_axis 符号与 reverse 叠加翻转正确；
  2. force/torque 写入 ActionLocation / ActionDirection / ReferenceComponent /
     ActionType / ForceFunctionType / FunctionConstantValue / ReverseDirection，
     创建前回读校验通过，面统一走对应面；
  3. force 支持独立方向参考组件/面，负值输入转为反向；
  4. CreateFeature 返回旧特征（探针实机怪癖）时仍按特征差集接管新特征并标记；
  5. load_name 改名回读；
  6. loads 按 typeName 分类（typeId 恒 102、GetNumOfExternalForces 恒 0），
     六类负载与马达区分；
  7. StudyType!=4 明确拒绝；force_n=0 明确拒绝。

用法：python -X utf8 scripts\\regression_motion_loads.py
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._target_doc = lambda *a, **k: None
    rt._need = lambda *a, **k: None
    rt._abs_path = lambda p: str(p)
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import ops_motion as om  # noqa: E402
import motion_loads as ml  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeFace:
    def __init__(self, name):
        self.name = name


class FakeComp:
    def __init__(self, name):
        self.name = name


class FakeDef:
    def __init__(self, def_type):
        self._def_type = int(def_type)
        self._kind = {74: "gravity", 75: "force", 76: "torque"}.get(self._def_type, "other")
        if self._kind == "gravity":
            self.Axis = 2
            self.ReverseDirection = True
            self.Strength = 9.80665
        else:
            self.ForceType = 1 if self._def_type == 76 else 0
            self.ActionType = 0
            self.ForceFunctionType = 0
            self.FunctionConstantValue = 0.0
            self.ActionLocation = None
            self.ActionDirection = None
            self.ReferenceComponent = None
            self.ReverseDirection = False


class FakeFeature:
    def __init__(self, name, type_name, definition=None):
        self._name = name
        self._type_name = type_name
        self.definition = definition

    @property
    def Name(self):
        return self._name

    @Name.setter
    def Name(self, value):
        self._name = str(value)

    def GetTypeName2(self):
        return self._type_name

    def GetTypeName(self):
        return self._type_name

    def GetType(self):
        return 102

    def GetDefinition(self):
        return self.definition


class FakeResults:
    def __init__(self, out_of_date=False):
        self._out_of_date = out_of_date

    def IsOutOfDate(self):
        return self._out_of_date


class FakeProps:
    def GetFrameRate(self):
        return 30.0


class FakeStudy:
    def __init__(self, mgr, name="负载测试算例", study_type=4):
        self.mgr = mgr
        self._name = name
        self.StudyType = int(study_type)
        self.PlayMode = 1
        self.time = 0.0
        self.playing = False
        self.duration = 2.0
        self.features = []
        self.return_previous = False
        self.props = FakeProps()
        self.results = FakeResults(False)

    @property
    def Name(self):
        return self._name

    @Name.setter
    def Name(self, value):
        self._name = str(value)

    def IsActive(self):
        return self.mgr.active is self

    def IsPlaying(self):
        return self.playing

    def GetTime(self):
        return self.time

    def SetTime(self, value):
        self.time = float(value)

    def GetDuration(self):
        return self.duration

    def GetProperties(self, study_type=1):
        return self.props

    def GetMotionFeaturesCount(self):
        return len(self.features) if self.IsActive() else 0

    def GetMotionFeatures(self):
        return list(self.features) if self.IsActive() else []

    def GetNumOfExternalMotors(self):
        return 0

    def GetNumOfExternalForces(self):
        return 0

    def GetResults(self, study_type=1):
        return self.results

    def Stop(self):
        self.playing = False
        return True

    def CreateDefinition(self, def_type):
        expect(int(def_type) in (74, 75, 76), "测试只覆盖重力/力/扭矩定义，收到 %s" % def_type)
        return FakeDef(def_type)

    def CreateFeature(self, md):
        prev = self.features[-1] if self.features else None
        if md._kind == "gravity":
            name = "引力"
            type_name = "AEMGravity"
        elif md._kind == "force":
            name = "力%d" % (sum(1 for f in self.features if f._type_name == "AEMLinearForce") + 1)
            type_name = "AEMLinearForce"
        else:
            name = "力矩%d" % (sum(1 for f in self.features if f._type_name == "AEMTorque") + 1)
            type_name = "AEMTorque"
        feature = FakeFeature(name, type_name, definition=md)
        self.features.append(feature)
        if self.return_previous and prev is not None:
            return prev
        return feature


class FakeManager:
    def __init__(self):
        self.studies = []
        self.active = None
        self.components = [FakeComp("滑块-1"), FakeComp("基准块-1")]


def install_fakes(study_type=4):
    mgr = FakeManager()
    study = FakeStudy(mgr, "负载测试算例", study_type=study_type)
    mgr.studies = [study]
    mgr.active = study
    comps = {c.name: c for c in mgr.components}
    face_calls = []

    om._TLB.update({"loaded": True, "path": "fake-swmotionstudy.tlb", "error": None})
    om._manager = lambda doc: mgr
    om._pick_study = lambda m, args: (
        m.study(args["study"]) if args.get("study") else (m.active or m.studies[0]),
        [s.Name for s in m.studies],
    )
    mgr.study = lambda name: next(s for s in mgr.studies if s.Name == name)
    om._study_names = lambda m: [s.Name for s in m.studies]
    om._study_by_name = lambda m, name: m.study(name)
    om._activate = lambda s: setattr(s.mgr, "active", s) or False
    om._resolve_component = lambda doc, name, role="component": (comps[name], name)
    om._component_face_count = lambda comp: 2

    def fake_face_from_args(comp, face_spec=None, radius_mm=None, default_kind="cylinder", label="面"):
        face_calls.append({
            "comp": comp.name, "spec": face_spec, "radiusMm": radius_mm,
            "defaultKind": default_kind, "label": label,
        })
        return FakeFace("%s:%s" % (comp.name, label)), {"kind": default_kind, "label": label}

    om._face_from_args = fake_face_from_args
    om._corresponding = lambda comp, face, label: ("corr", comp.name, face.name)
    om._ensure_motion_addin = lambda sw=None, path_override=None: {
        "attempted": True,
        "path": path_override or "fake-cmotionsw.dll",
        "returnCode": 0,
        "error": None,
    }
    om._asm._component_faces = lambda comp: [object(), object()]
    om.sw_com.doc_title = lambda doc: "FakeLoadsAsm.SLDASM"
    om.sw_com.connect = lambda: object()
    om.sw_com._doc_type = lambda doc: 2
    om._target_doc = lambda sw, args: object()
    om._ensure_motion_typelib = lambda: "fake-swmotionstudy.tlb"
    om.time.sleep = lambda seconds: None
    return mgr, study, face_calls


def test_gravity_default_and_flip():
    mgr, study, _ = install_fakes()
    out = om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "gravity"})
    expect(out["action"] == "gravity", "action 不对")
    expect(out["gravityAxis"] == "-z", "默认应为 -z：%s" % out)
    expect(out["reverse"] is True, "默认有效反向应为 True：%s" % out)
    expect(out["axisIndex"] == 2, "默认 Axis 应为 2")
    expect(abs(out["strength"] - 9.80665) < 1e-9, "默认强度不对")
    expect(out["loadName"] == "引力" and out["loadTypeName"] == "AEMGravity", "特征汇总不对：%s" % out)
    md = study.features[0].definition
    expect(md.Axis == 2 and md.ReverseDirection is True, "原生默认写入不对：%s" % md.__dict__)
    expect(abs(md.Strength - 9.80665) < 1e-9, "Strength 未写入")
    expect(out["study"]["loadFeatureCount"] == 1, "summary loadFeatureCount 应为 1")
    expect(out["study"]["loadCounts"]["gravity"] == 1, "summary loadCounts 不对")
    expect(out["study"]["externalForceCount"] == 0, "原生 externalForceCount 仍应为 0")
    expect(out["timeReset"]["atStart"] is True, "默认应把时间归零")

    out2 = om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "gravity", "gravity_axis": "x", "reverse": True, "strength": 9.8})
    expect(out2["gravityAxis"] == "-x" and out2["axisIndex"] == 0, "x+reverse 应为 -x：%s" % out2)
    md2 = study.features[1].definition
    expect(md2.Axis == 0 and md2.ReverseDirection is True, "x 方向写入不对")
    out3 = om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "gravity", "gravity_axis": "-z", "reverse": True})
    expect(out3["gravityAxis"] == "+z" and out3["reverse"] is False, "双翻转应为 +z：%s" % out3)
    print("PASS gravity-default-and-flip")


def test_force_and_torque_write_readback():
    mgr, study, face_calls = install_fakes()
    out = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "force",
        "component": "滑块-1", "force_n": 10.0, "load_name": "下压10N",
    })
    expect(out["forceN"] == 10.0 and out["units"] == "N", "恒力输出不对：%s" % out)
    expect(out["component"] == "滑块-1", "组件回显不对")
    expect(out["loadName"] == "下压10N", "改名未生效")
    expect(out["reverse"] is False, "默认不反向")
    md = study.features[0].definition
    expect(md.ActionType == 0 and md.ForceFunctionType == 0, "力类型写入不对")
    expect(abs(md.FunctionConstantValue - 10.0) < 1e-9, "FunctionConstantValue 不对")
    expect(md.ReverseDirection is False, "ReverseDirection 不对")
    expect(md.ActionLocation is not None and md.ActionDirection is not None, "ActionLocation/ActionDirection 未绑定")
    expect(md.ReferenceComponent is study.mgr.components[0], "ReferenceComponent 未绑定")
    expect(md.ActionLocation == md.ActionDirection, "默认力方向应与载荷面相同")
    calls = [c for c in face_calls if c["comp"] == "滑块-1"]
    expect(calls and calls[0]["defaultKind"] == "plane", "force 默认面应为平面：%s" % calls)

    out2 = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "force",
        "component": "滑块-1", "force_n": -5.0,
        "direction_component": "基准块-1",
    })
    expect(out2["forceN"] == 5.0 and out2["reverse"] is True, "负值应取绝对值并反向：%s" % out2)
    md2 = study.features[1].definition
    expect(abs(md2.FunctionConstantValue - 5.0) < 1e-9 and md2.ReverseDirection is True, "负值写入不对")
    expect(md2.ActionLocation != md2.ActionDirection, "独立方向参考面应写到 ActionDirection")

    out3 = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "torque",
        "component": "滑块-1", "torque_nm": 0.5,
    })
    expect(out3["torqueNm"] == 0.5 and out3["units"] == "N*m", "扭矩输出不对：%s" % out3)
    md3 = study.features[2].definition
    expect(md3.ForceType == 1, "扭矩 ForceType 应为 1")
    expect(abs(md3.FunctionConstantValue - 0.5) < 1e-9, "扭矩值不对")
    expect(md3.ActionLocation is not None and md3.ActionDirection is not None, "扭矩面/方向未绑定")
    calls = [c for c in face_calls if c["label"] == "扭矩作用面"]
    expect(calls and calls[0]["defaultKind"] == "cylinder", "torque 默认面应为圆柱面：%s" % calls)
    print("PASS force-torque-write-readback")


def test_create_return_previous_is_handled():
    mgr, study, _ = install_fakes()
    study.return_previous = True
    om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "gravity"})
    out = om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "force", "component": "滑块-1", "force_n": 2.0})
    expect(out["createReturnedMismatch"] is True, "返回旧特征时应标记 createReturnedMismatch：%s" % out)
    expect(out["loadName"] == "力1" and out["loadTypeName"] == "AEMLinearForce", "应接管新特征：%s" % out)
    expect(out["featureCountAfter"] == 2, "特征数应增到 2")
    print("PASS create-return-previous-is-handled")


def test_loads_classifies_all_types():
    mgr, study, _ = install_fakes()
    study.features = [
        FakeFeature("引力", "AEMGravity", FakeDef(74)),
        FakeFeature("力1", "AEMLinearForce", FakeDef(75)),
        FakeFeature("力矩1", "AEMTorque", FakeDef(76)),
        FakeFeature("线性弹簧1", "AEMLinearSpring", None),
        FakeFeature("线性阻尼1", "AEMLinearDamper", None),
        FakeFeature("实体接触1", "AEM3DContact", None),
        FakeFeature("旋转马达1", "AEMRotationalMotor", None),
    ]
    out = om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "loads"})
    expect(out["action"] == "loads" and out["studyCount"] == 1, "loads 返回不对")
    expect(out["totalLoadFeatureCount"] == 6, "六类负载应计 6：%s" % out)
    expect(out["totalLoadCounts"] == {
        "gravity": 1, "force": 1, "torque": 1, "spring": 1, "damper": 1, "contact": 1,
    }, "分类计数不对：%s" % out["totalLoadCounts"])
    row = out["studies"][0]
    expect(row["loadFeatureCount"] == 6, "单算例 loadFeatureCount 应为 6")
    expect(row["externalForceCount"] == 0, "原生 force 计数仍为 0")
    expect(len(row["loads"]) == 6, "loads 行数应为 6")
    expect([f["name"] for f in row["otherMotionFeatures"]] == ["旋转马达1"], "马达应归入 otherMotionFeatures")
    expect(row["loads"][0]["definition"]["Axis"] == 2, "重力定义回读缺 Axis")
    expect(row["loads"][1]["definition"]["FunctionConstantValue"] == 0.0, "力定义回读缺常量值")
    print("PASS loads-classifies-all-types")


def test_rejects_wrong_study_type_and_zero_value():
    mgr, study, _ = install_fakes(study_type=2)
    try:
        om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "gravity"})
        raise AssertionError("StudyType=2 应拒绝")
    except sw_com.SwError as exc:
        expect("STUDY_TYPE_UNSUPPORTED" in str(exc), "错误码不对：%s" % exc)
    mgr, study, _ = install_fakes(study_type=4)
    try:
        om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "force", "component": "滑块-1", "force_n": 0})
        raise AssertionError("force_n=0 应拒绝")
    except sw_com.SwError as exc:
        expect("BAD_REQUEST" in str(exc), "错误码不对：%s" % exc)
    print("PASS rejects-wrong-study-type-and-zero-value")


def test_bind_ops_and_renamed_feature_list():
    expect(ml._om() is om, "_om 应绑定到当前 ops_motion 实例")
    mgr, study, _ = install_fakes()
    out = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "gravity", "load_name": "重力改名",
    })
    expect(out["loadName"] == "重力改名", "改名回显不对：%s" % out)
    expect(out["features"] and out["features"][0]["name"] == "重力改名",
           "features 列表应使用改名后的名称：%s" % out.get("features"))
    print("PASS bind-ops-and-renamed-feature-list")


def main():
    tests = [
        test_gravity_default_and_flip,
        test_force_and_torque_write_readback,
        test_create_return_previous_is_handled,
        test_loads_classifies_all_types,
        test_rejects_wrong_study_type_and_zero_value,
        test_bind_ops_and_renamed_feature_list,
    ]
    for fn in tests:
        fn()
    print("ALL PASS (%d tests)" % len(tests))


if __name__ == "__main__":
    main()
