# -*- coding: utf-8 -*-
"""离线回归：motion 运动负载（gravity / force / torque / spring / damper / contact / loads / set_load / delete_load）。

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
        self.Name2 = name
        self.Name = name


class FakeEndpoint:
    def __init__(self, name):
        self.name = name

    def GetType(self):
        return 2

    def GetFaceId(self):
        return 1

    def GetSurface(self):
        raise RuntimeError("fake no surface")


class FakeDef:
    def __init__(self, def_type):
        self._def_type = int(def_type)
        self._kind = {74: "gravity", 75: "force", 76: "torque", 81: "spring", 83: "damper", 85: "contact"}.get(self._def_type, "other")
        self.endpoints = None
        if self._kind == "gravity":
            self.Axis = 2
            self.ReverseDirection = True
            self.Strength = 9.80665
        elif self._kind == "spring":
            self.Type = 0
            self.SpringConstant = 1.0
            self.FreeLength = 0.0
            self.CoilDiameter = 0.1
            self.WireDiameter = 0.005
            self.NumberOfCoils = 5
            self.ReverseDirection = False
            self.HasDamper = False
            self.DampingConstant = -1.0
        elif self._kind == "damper":
            self.Type = 0
            self.DampingConstant = 0.0
            self.ExponentOfDamperForceExpression = 1
        elif self._kind == "torque":
            self.ForceType = 1
            self.ActionType = 0
            self.ForceFunctionType = 0
            self.FunctionConstantValue = 0.0
            self.ActionLocation = None
            self.ActionDirection = None
            self.ReferenceComponent = None
            self.ReverseDirection = False
        elif self._kind == "force":
            self.ForceType = 0
            self.ActionType = 0
            self.ForceFunctionType = 0
            self.FunctionConstantValue = 0.0
            self.ActionLocation = None
            self.ActionDirection = None
            self.ReferenceComponent = None
            self.ReverseDirection = False
        elif self._kind == "contact":
            self._contact_components = None
            self.FrictionOption = 1
            self.StaticFrictionCoefficient = 0.0
            self.DynamicFrictionCoefficient = 0.0
            self.StaticFrictionVelocity = 0.0
            self.DynamicFrictionVelocity = 0.0
            self.UseRestitutionCoefficient = False
            self.RestitutionCoefficient = 0.5
            self.SpecifyMaterial = True
            self.Stiffness = 0.0
            self.Penetration = 0.0
            self.MaxDamping = 0.0
            self.Exponent = 1.0
        else:
            self.ForceType = 1 if self._def_type == 76 else 0
            self.ActionType = 0
            self.ForceFunctionType = 0
            self.FunctionConstantValue = 0.0
            self.ActionLocation = None
            self.ActionDirection = None
            self.ReferenceComponent = None
            self.ReverseDirection = False

    def SetEndPoints(self, ref1, ref2):
        self.endpoints = (ref1, ref2)

    def GetEndPoints(self, out1, out2, type1, type2):
        if not self.endpoints:
            return False
        out1.value = self.endpoints[0]
        out2.value = self.endpoints[1]
        type1.value = 2
        type2.value = 2
        return True

    def MaterialID(self, index):
        return 17

    @property
    def ContactComponents(self):
        return tuple(self._contact_components) if self._contact_components is not None else None

    @ContactComponents.setter
    def ContactComponents(self, value):
        # 模拟 SW2025 实测：setter 为并集语义，只增不减。
        cur = list(self._contact_components or [])
        for item in (value or []):
            if item not in cur:
                cur.append(item)
        self._contact_components = cur


class FakeFeature:
    def __init__(self, name, type_name, definition=None):
        self._name = name
        self._type_name = type_name
        self.definition = definition
        self.study = None
        self._selected = False
        self.modify_count = 0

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

    def ModifyDefinition(self, md, doc, opts):
        self.definition = md
        self.modify_count += 1
        return True

    def Select2(self, append, mark):
        self._selected = True
        if self.study is not None:
            self.study.mgr.selected = self
        return True


class FakeDoc:
    def __init__(self, mgr):
        self.mgr = mgr

    def ClearSelection2(self, all_flag=True):
        self.mgr.selected = None
        return True

    def EditDelete(self):
        feat = self.mgr.selected
        if feat is None:
            return None
        for study in self.mgr.studies:
            if feat in study.features:
                study.features.remove(feat)
                self.mgr.deleted.append(feat.Name)
        self.mgr.selected = None
        return None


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
        expect(int(def_type) in (74, 75, 76, 81, 83, 85),
               "测试只覆盖重力/力/扭矩/弹簧/阻尼/接触定义，收到 %s" % def_type)
        return FakeDef(def_type)

    def CreateFeature(self, md):
        prev = self.features[-1] if self.features else None
        if md._kind == "gravity":
            name = "引力"
            type_name = "AEMGravity"
        elif md._kind == "force":
            name = "力%d" % (sum(1 for f in self.features if f._type_name == "AEMLinearForce") + 1)
            type_name = "AEMLinearForce"
        elif md._kind == "spring":
            name = "线性弹簧%d" % (sum(1 for f in self.features if f._type_name == "AEMLinearSpring") + 1)
            type_name = "AEMLinearSpring"
        elif md._kind == "damper":
            name = "阻尼%d" % (sum(1 for f in self.features if f._type_name == "AEMLinearDamper") + 1)
            type_name = "AEMLinearDamper"
        elif md._kind == "contact":
            name = "实体接触%d" % (sum(1 for f in self.features if f._type_name == "AEM3DContact") + 1)
            type_name = "AEM3DContact"
        else:
            name = "力矩%d" % (sum(1 for f in self.features if f._type_name == "AEMTorque") + 1)
            type_name = "AEMTorque"
        feature = FakeFeature(name, type_name, definition=md)
        feature.study = self
        self.features.append(feature)
        if self.return_previous and prev is not None:
            return prev
        return feature


class FakeManager:
    def __init__(self):
        self.studies = []
        self.active = None
        self.components = [FakeComp("滑块-1"), FakeComp("基准块-1")]
        self.com_array_calls = []
        self.selected = None
        self.deleted = []


def install_fakes(study_type=4, extra_components=()):
    mgr = FakeManager()
    study = FakeStudy(mgr, "负载测试算例", study_type=study_type)
    mgr.studies = [study]
    mgr.active = study
    mgr.components = [FakeComp("滑块-1"), FakeComp("基准块-1")] + [FakeComp(n) for n in extra_components]
    fake_doc = FakeDoc(mgr)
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
    om._target_doc = lambda sw, args: fake_doc
    om._ensure_motion_typelib = lambda: "fake-swmotionstudy.tlb"
    def fake_com_array(objs, kind="dispatch"):
        mgr.com_array_calls.append({"kind": kind, "count": len(objs), "items": tuple(objs)})
        return tuple(objs)
    om.sw_com.com_array = fake_com_array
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
        FakeFeature("线性弹簧1", "AEMLinearSpring", FakeDef(81)),
        FakeFeature("线性阻尼1", "AEMLinearDamper", FakeDef(83)),
        FakeFeature("实体接触1", "AEM3DContact", FakeDef(85)),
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
    expect(row["loads"][3]["definition"]["SpringConstant"] == 1.0, "弹簧定义回读缺 SpringConstant")
    expect(row["loads"][4]["definition"]["ExponentOfDamperForceExpression"] == 1.0, "阻尼定义回读缺指数")
    expect(row["loads"][5]["definition"]["FrictionOption"] == 1, "接触定义回读缺 FrictionOption")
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


def test_spring_write_readback_and_endpoints():
    mgr, study, face_calls = install_fakes()
    out = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "spring",
        "component": "滑块-1", "component2": "基准块-1",
        "spring_constant_n_per_m": 2000, "free_length_mm": 20,
    })
    expect(out["action"] == "spring" and out["loadTypeName"] == "AEMLinearSpring", "spring 类型不对：%s" % out)
    expect(out["springConstantNPerM"] == 2000.0 and out["freeLengthMm"] == 20.0, "弹簧输出数值不对")
    expect(out["springConstantNPerMm"] == 2.0 and out["freeLengthM"] == 0.02, "弹簧换算不对")
    expect(out["coilDiameterMm"] == 10.0 and out["wireDiameterMm"] == 1.0 and out["numberOfCoils"] == 5,
           "弹簧默认线圈参数不对：%s" % out)
    expect(out["hasDamper"] is False and out["dampingNsPerM"] is None, "弹簧默认不应启用内置阻尼")
    md = study.features[0].definition
    expect(md._def_type == 81 and md.Type == 0, "弹簧定义类型应为 81/Type=0")
    expect(abs(md.SpringConstant - 2000.0) < 1e-9, "SpringConstant 未写入")
    expect(abs(md.FreeLength - 0.02) < 1e-12, "FreeLength 应按 m 写入")
    expect(abs(md.CoilDiameter - 0.01) < 1e-12 and abs(md.WireDiameter - 0.001) < 1e-12, "线圈/线径 m 写入不对")
    expect(md.NumberOfCoils == 5 and md.ReverseDirection is False and md.HasDamper is False, "弹簧其他字段不对")
    expect(md.endpoints == (("corr", "滑块-1", "滑块-1:弹簧端点1参考面"),
                            ("corr", "基准块-1", "基准块-1:弹簧端点2参考面")),
           "弹簧端点绑定不对：%s" % (md.endpoints,))
    c1 = [c for c in face_calls if c["label"] == "弹簧端点1参考面"][0]
    c2 = [c for c in face_calls if c["label"] == "弹簧端点2参考面"][0]
    expect(c1["comp"] == "滑块-1" and c1["spec"] == {"kind": "plane", "pick": "max_z"}, "端点1默认面不对：%s" % c1)
    expect(c2["comp"] == "基准块-1" and c2["spec"] == {"kind": "plane", "pick": "min_z"}, "端点2默认面不对：%s" % c2)

    out2 = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "spring",
        "component": "滑块-1", "component2": "基准块-1",
        "spring_constant_n_per_mm": 2, "free_length_m": 0.03,
        "coil_diameter_mm": 12, "wire_diameter_mm": 1.5, "number_of_coils": 7,
        "damping_constant": 50, "reverse": True,
    })
    md2 = study.features[1].definition
    expect(abs(md2.SpringConstant - 2000.0) < 1e-9 and abs(md2.FreeLength - 0.03) < 1e-12, "spring 别名换算不对")
    expect(abs(md2.CoilDiameter - 0.012) < 1e-12 and abs(md2.WireDiameter - 0.0015) < 1e-12, "线圈别名换算不对")
    expect(md2.NumberOfCoils == 7 and md2.HasDamper is True and abs(md2.DampingConstant - 50.0) < 1e-9,
           "弹簧内置阻尼写入不对")
    expect(md2.ReverseDirection is True and out2["reverse"] is True, "弹簧 reverse 未写入")
    expect(out2["hasDamper"] is True and out2["dampingNsPerM"] == 50.0, "弹簧内置阻尼输出不对")
    for bad in (
        {"spring_constant_n_per_m": 0},
        {"spring_constant_n_per_m": 1000, "free_length_mm": -1},
        {"spring_constant_n_per_m": 1000, "coil_diameter_mm": 1, "wire_diameter_mm": 1},
        {"spring_constant_n_per_m": 1000, "number_of_coils": 2.5},
        {"spring_constant_n_per_m": 1000, "has_damper": True},
    ):
        try:
            om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "spring",
                       "component": "滑块-1", "component2": "基准块-1", **bad})
            raise AssertionError("应拒绝非法参数：%s" % bad)
        except sw_com.SwError as exc:
            expect("BAD_REQUEST" in str(exc), "错误码不对：%s" % exc)
    print("PASS spring-write-readback-and-endpoints")


def test_damper_write_readback_and_endpoints():
    mgr, study, face_calls = install_fakes()
    out = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "damper",
        "component": "滑块-1", "component2": "基准块-1",
        "damping_ns_per_m": 50,
    })
    expect(out["action"] == "damper" and out["loadTypeName"] == "AEMLinearDamper", "damper 类型不对：%s" % out)
    expect(out["dampingNsPerM"] == 50.0 and out["exponent"] == 1.0 and out["units"] == "N*s/m", "阻尼输出不对")
    md = study.features[0].definition
    expect(md._def_type == 83 and md.Type == 0, "阻尼定义类型应为 83/Type=0")
    expect(abs(md.DampingConstant - 50.0) < 1e-9, "阻尼系数未写入")
    expect(md.ExponentOfDamperForceExpression == 1, "阻尼指数默认应为 1：%r" % md.ExponentOfDamperForceExpression)
    expect(md.endpoints == (("corr", "滑块-1", "滑块-1:阻尼端点1参考面"),
                            ("corr", "基准块-1", "基准块-1:阻尼端点2参考面")),
           "阻尼端点绑定不对：%s" % (md.endpoints,))
    c1 = [c for c in face_calls if c["label"] == "阻尼端点1参考面"][0]
    c2 = [c for c in face_calls if c["label"] == "阻尼端点2参考面"][0]
    expect(c1["spec"] == {"kind": "plane", "pick": "max_z"} and c2["spec"] == {"kind": "plane", "pick": "min_z"},
           "阻尼默认端点面不对")

    out2 = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "damper",
        "component": "滑块-1", "component2": "基准块-1",
        "damping_constant_ns_per_m": 12.5, "exponent": 2,
        "end1_face": {"kind": "cylinder", "pick": "max_radius"},
        "end2_face": {"kind": "plane", "pick": "first"},
    })
    md2 = study.features[1].definition
    expect(abs(md2.DampingConstant - 12.5) < 1e-9 and md2.ExponentOfDamperForceExpression == 2, "阻尼别名/指数不对")
    expect(out2["exponent"] == 2.0, "阻尼指数输出不对")
    for bad in ({"damping_ns_per_m": 0}, {"damping_ns_per_m": 10, "exponent": 0}, {"damping_ns_per_m": 10, "exponent": 1.5}):
        try:
            om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "damper",
                       "component": "滑块-1", "component2": "基准块-1", **bad})
            raise AssertionError("应拒绝非法阻尼参数：%s" % bad)
        except sw_com.SwError as exc:
            expect("BAD_REQUEST" in str(exc), "错误码不对：%s" % exc)
    try:
        om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "damper", "component": "滑块-1", "damping_ns_per_m": 10})
        raise AssertionError("缺少 component2 应拒绝")
    except sw_com.SwError as exc:
        expect("BAD_REQUEST" in str(exc), "错误码不对：%s" % exc)
    print("PASS damper-write-readback-and-endpoints")


def test_contact_write_readback_and_validation():
    mgr, study, _ = install_fakes()
    out = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "contact",
        "components": ["滑块-1", "基准块-1"],
    })
    expect(out["action"] == "contact" and out["loadTypeName"] == "AEM3DContact", "contact 类型不对：%s" % out)
    expect(out["components"] == ["滑块-1", "基准块-1"] and out["contactComponentCount"] == 2, "接触组件不对：%s" % out)
    expect(out["frictionOption"] == 1 and out["frictionOptionName"] == "full", "默认摩擦模式应为 full：%s" % out)
    expect(out["staticFrictionCoefficient"] == 0.3 and out["dynamicFrictionCoefficient"] == 0.25, "默认摩擦系数不对")
    expect(out["staticFrictionVelocity"] == 0.001 and out["dynamicFrictionVelocity"] == 0.001, "默认摩擦速度不对")
    expect(out["useRestitutionCoefficient"] is False and out["restitutionCoefficient"] is None, "默认不应启用恢复系数")
    expect(out["specifyMaterial"] is True and out["customMaterial"] is None, "默认应使用材料参数")
    md = study.features[0].definition
    expect(md._def_type == 85, "接触定义类型应为 85")
    expect(md.ContactComponents == (mgr.components[0], mgr.components[1]),
           "ContactComponents 未按组件对象数组写入：%s" % (md.ContactComponents,))
    expect(mgr.com_array_calls and mgr.com_array_calls[0]["kind"] == "dispatch",
           "ContactComponents 应使用 com_array(..., 'dispatch')：%s" % mgr.com_array_calls)
    expect(md.FrictionOption == 1 and abs(md.StaticFrictionCoefficient - 0.3) < 1e-9
           and abs(md.DynamicFrictionCoefficient - 0.25) < 1e-9, "接触摩擦字段写入不对")
    expect(md.UseRestitutionCoefficient is False and md.SpecifyMaterial is True, "接触布尔字段写入不对")

    out2 = om.motion({
        "doc": "FakeLoadsAsm.SLDASM", "action": "contact",
        "component": "滑块-1", "component2": "基准块-1",
        "friction_option": "dynamic", "static_friction": 0.5, "dynamic_friction": 0.2,
        "static_friction_velocity": 0.002, "dynamic_friction_velocity": 0.003,
        "restitution": 0.2,
        "stiffness": 1000000, "penetration": 0.0001,
        "max_damping": 10, "contact_exponent": 1.5,
        "load_name": "接触改名",
    })
    expect(out2["frictionOption"] == 2 and out2["frictionOptionName"] == "dynamic", "摩擦模式 dynamic 不对：%s" % out2)
    expect(out2["useRestitutionCoefficient"] is True and out2["restitutionCoefficient"] == 0.2,
           "restitution 应自动启用：%s" % out2)
    expect(out2["specifyMaterial"] is False, "提供自定义接触参数时应自动 specify_material=false")
    expect(out2["customMaterial"] == {
        "Stiffness": 1000000.0, "Penetration": 0.0001, "MaxDamping": 10.0, "Exponent": 1.5,
    }, "自定义接触材料输出不对：%s" % out2["customMaterial"])
    expect(out2["loadName"] == "接触改名", "contact 改名回显不对")
    md2 = study.features[1].definition
    expect(md2.ContactComponents == (mgr.components[0], mgr.components[1]), "component+component2 简写未绑定")
    expect(md2.FrictionOption == 2 and abs(md2.StaticFrictionCoefficient - 0.5) < 1e-9
           and abs(md2.DynamicFrictionCoefficient - 0.2) < 1e-9, "自定义摩擦系数写入不对")
    expect(md2.UseRestitutionCoefficient is True and abs(md2.RestitutionCoefficient - 0.2) < 1e-9, "恢复系数未写入")
    expect(md2.SpecifyMaterial is False and abs(md2.Stiffness - 1000000) < 1e-6
           and abs(md2.Penetration - 0.0001) < 1e-12 and abs(md2.MaxDamping - 10) < 1e-9
           and abs(md2.Exponent - 1.5) < 1e-9, "自定义接触材料字段写入不对")

    bad_cases = [
        {"components": []},
        {"components": ["滑块-1", "滑块-1"]},
        {"friction_option": "bogus"},
        {"static_friction": -1},
        {"restitution": 1.5},
        {"stiffness": -1, "specify_material": False},
        {"contact_exponent": 0, "specify_material": False},
        {"stiffness": 100, "specify_material": True},
    ]
    for bad in bad_cases:
        args = {"doc": "FakeLoadsAsm.SLDASM", "action": "contact"}
        if "components" not in bad:
            args["components"] = ["滑块-1", "基准块-1"]
        args.update(bad)
        try:
            om.motion(args)
            raise AssertionError("应拒绝非法接触参数：%s" % bad)
        except sw_com.SwError as exc:
            expect("BAD_REQUEST" in str(exc), "错误码不对：%s" % exc)
    try:
        om.motion({"doc": "FakeLoadsAsm.SLDASM", "action": "contact"})
        raise AssertionError("缺少 components 应拒绝")
    except sw_com.SwError as exc:
        expect("BAD_REQUEST" in str(exc), "错误码不对：%s" % exc)
    print("PASS contact-write-readback-and-validation")


def test_set_load_modifies_and_renames():
    mgr, study, _ = install_fakes()
    doc = {"doc": "FakeLoadsAsm.SLDASM"}
    om.motion({**doc, "action": "gravity"})  # 引力
    out = om.motion({
        **doc, "action": "set_load", "load_name": "引力",
        "strength": 4.903325, "gravity_axis": "+x", "new_name": "重力新",
    })
    expect(out["action"] == "set_load" and out["loadKind"] == "gravity", "set_load 返回不对：%s" % out)
    expect(out["loadName"] == "重力新" and out["previousName"] == "引力", "重力改名未生效：%s" % out)
    expect(out["after"]["Axis"] == 0 and out["after"]["ReverseDirection"] is False, "重力方向修改回读不对：%s" % out["after"])
    expect(abs(out["after"]["Strength"] - 4.903325) < 1e-9, "重力强度修改未回读")
    expect("strength" in out["fieldsChanged"] and "name" in out["fieldsChanged"], "fieldsChanged 不对：%s" % out["fieldsChanged"])
    expect(study.features[0].modify_count == 1, "应调用一次 ModifyDefinition")

    om.motion({**doc, "action": "force", "component": "滑块-1", "force_n": 10.0, "load_name": "压力"})
    out = om.motion({**doc, "action": "set_load", "load_name": "压力", "force_n": -5.0})
    expect(out["after"]["FunctionConstantValue"] == 5.0 and out["after"]["ReverseDirection"] is True, "恒力负值更新不对：%s" % out)
    out = om.motion({**doc, "action": "set_load", "load_name": "压力", "reverse": False})
    expect(out["after"]["ReverseDirection"] is False and out["after"]["FunctionConstantValue"] == 5.0, "只改 reverse 应保留数值")
    out = om.motion({
        **doc, "action": "set_load", "load_name": "压力",
        "component": "基准块-1", "force_n": 3.0,
    })
    expect(out["component"] == "基准块-1", "恒力改组件输出不对：%s" % out)
    md_force = study.features[1].definition
    expect(md_force.ReferenceComponent is mgr.components[1], "恒力 ReferenceComponent 未更新")
    expect(md_force.ActionLocation[1] == "基准块-1" and md_force.ActionDirection == md_force.ActionLocation, "恒力作用面/方向未更新")

    om.motion({**doc, "action": "spring", "component": "滑块-1", "component2": "基准块-1", "spring_constant_n_per_m": 2000, "free_length_mm": 20, "load_name": "弹簧"})
    out = om.motion({
        **doc, "action": "set_load", "load_name": "弹簧",
        "spring_constant_n_per_m": 3000, "free_length_mm": 25, "number_of_coils": 7,
        "reverse": True, "has_damper": True, "damping_ns_per_m": 10,
    })
    md_spring = study.features[2].definition
    expect(abs(md_spring.SpringConstant - 3000) < 1e-9 and abs(md_spring.FreeLength - 0.025) < 1e-12, "弹簧参数更新不对")
    expect(md_spring.NumberOfCoils == 7 and md_spring.ReverseDirection is True, "弹簧圈数/反向更新不对")
    expect(md_spring.HasDamper is True and abs(md_spring.DampingConstant - 10) < 1e-9, "弹簧内阻尼更新不对")
    expect(md_spring.endpoints is not None, "弹簧端点应已绑定")
    try:
        om.motion({**doc, "action": "set_load", "load_name": "弹簧", "component": "滑块-1"})
        raise AssertionError("spring 只给单端组件应拒绝")
    except sw_com.SwError as exc:
        expect("BAD_REQUEST" in str(exc), "错误码不对：%s" % exc)
    out = om.motion({
        **doc, "action": "set_load", "load_name": "弹簧",
        "component": "滑块-1", "component2": "基准块-1",
    })
    expect("endpoints" in out["fieldsChanged"], "弹簧端点应标记更新")

    om.motion({**doc, "action": "damper", "component": "滑块-1", "component2": "基准块-1", "damping_ns_per_m": 50, "load_name": "阻尼"})
    out = om.motion({**doc, "action": "set_load", "load_name": "阻尼", "damping_ns_per_m": 80, "exponent": 2})
    md_damper = study.features[3].definition
    expect(abs(md_damper.DampingConstant - 80) < 1e-9 and float(md_damper.ExponentOfDamperForceExpression) == 2.0, "阻尼参数更新不对")

    om.motion({**doc, "action": "contact", "components": ["滑块-1", "基准块-1"], "load_name": "接触"})
    out = om.motion({
        **doc, "action": "set_load", "load_name": "接触",
        "friction_option": "dynamic", "static_friction": 0.4, "restitution": 0.1,
    })
    md_contact = study.features[4].definition
    expect(md_contact.FrictionOption == 2 and abs(md_contact.StaticFrictionCoefficient - 0.4) < 1e-9, "接触摩擦更新不对")
    expect(md_contact.UseRestitutionCoefficient is True and abs(md_contact.RestitutionCoefficient - 0.1) < 1e-9, "接触恢复系数更新不对")
    out = om.motion({**doc, "action": "set_load", "load_name": "接触", "stiffness": 1000000, "max_damping": 10})
    expect(md_contact.SpecifyMaterial is False and abs(md_contact.Stiffness - 1000000) < 1e-6, "接触自定义材料更新不对：%s" % out["after"])

    def expect_err(args, needle):
        try:
            om.motion({**doc, **args})
            raise AssertionError("应报错：%s" % args)
        except sw_com.SwError as exc:
            expect(needle in str(exc), "期望 %s，实际 %s" % (needle, exc))

    expect_err({"action": "set_load", "strength": 1}, "LOAD_NAME_REQUIRED")
    expect_err({"action": "set_load", "load_name": "不存在", "strength": 1}, "LOAD_NOT_FOUND")
    expect_err({"action": "set_load", "load_name": "压力", "load_kind": "gravity", "strength": 1}, "LOAD_KIND_MISMATCH")
    expect_err({"action": "set_load", "load_name": "压力"}, "BAD_REQUEST")
    expect_err({"action": "set_load", "load_name": "压力", "new_name": "重力新"}, "LOAD_NAME_EXISTS")
    expect_err({"action": "set_load", "load_name": "接触", "use_restitution": False, "restitution": 0.2}, "BAD_REQUEST")
    expect_err({"action": "set_load", "load_name": "阻尼", "exponent": 1.5}, "BAD_REQUEST")
    print("PASS set-load-modifies-and-renames")


def test_set_load_contact_recreate_and_endpoint_readback():
    mgr, study, _ = install_fakes(extra_components=["滑块-3"])
    doc = {"doc": "FakeLoadsAsm.SLDASM"}
    om.motion({**doc, "action": "contact", "components": ["滑块-1", "基准块-1"], "load_name": "接触"})
    old_feature = study.features[0]
    old_def = old_feature.definition
    out = om.motion({
        **doc, "action": "set_load", "load_name": "接触",
        "components": ["滑块-1", "滑块-3"], "new_name": "接触新",
    })
    expect(out["recreated"] is True and out["contactRecreate"] is not None, "组件替换应走重建：%s" % out)
    expect(out["loadName"] == "接触新" and out["previousName"] == "接触", "重建后改名不对：%s" % out)
    expect(out["after"]["contactComponents"] == ["滑块-1", "滑块-3"],
           "重建后组件回读不对：%s" % out["after"].get("contactComponents"))
    expect(out["after"]["contactComponentCount"] == 2, "重建后组件数量不对")
    names = [f.Name for f in study.features if f.GetTypeName() == "AEM3DContact"]
    expect(names == ["接触新"], "应只剩重建并改名后的接触特征：%s" % names)
    expect(study.features[0].definition is not old_def, "重建应产生新定义对象")
    expect(old_def.ContactComponents == (mgr.components[0], mgr.components[1]),
           "旧定义不应被先写入（应保留旧组件，避免 setter 并集改坏）")
    expect(old_feature.modify_count == 0, "旧特征不应被 ModifyDefinition 改过（应在设置前判定重建）")

    out2 = om.motion({
        **doc, "action": "set_load", "load_name": "接触新",
        "components": ["滑块-3", "滑块-1"], "friction_option": "dynamic",
    })
    expect(out2["recreated"] is False and out2["fieldsChanged"] == ["friction_option"],
           "同集合顺序不同不应重建或标组件变更：%s" % out2)
    expect(out2["after"]["contactComponents"] == ["滑块-1", "滑块-3"], "同集合回读不应变化")
    expect(study.features[0].modify_count == 1, "重建后的新特征应仅被 out2 的摩擦更新修改一次")

    out3 = om.motion({
        **doc, "action": "set_load", "load_name": "接触新",
        "components": ["滑块-1", "滑块-3", "基准块-1"],
    })
    expect(out3["recreated"] is False and out3["after"]["contactComponentCount"] == 3,
           "纯新增组件应走并集路径：%s" % out3)
    expect(set(out3["after"]["contactComponents"]) == {"滑块-1", "滑块-3", "基准块-1"},
           "新增后组件集合不对：%s" % out3["after"].get("contactComponents"))
    print("PASS set-load-contact-recreate-and-endpoint-readback")


def test_delete_load_removes_and_verifies():
    mgr, study, _ = install_fakes()
    doc = {"doc": "FakeLoadsAsm.SLDASM"}
    om.motion({**doc, "action": "gravity", "load_name": "重力A"})
    om.motion({**doc, "action": "force", "component": "滑块-1", "force_n": 5.0, "load_name": "力B"})
    try:
        om.motion({**doc, "action": "delete_load"})
        raise AssertionError("多个负载未指定名称应报错")
    except sw_com.SwError as exc:
        expect("LOAD_NAME_REQUIRED" in str(exc), "错误码不对：%s" % exc)
    try:
        om.motion({**doc, "action": "delete_load", "load_name": "力B", "load_kind": "gravity"})
        raise AssertionError("类型不匹配应报错")
    except sw_com.SwError as exc:
        expect("LOAD_KIND_MISMATCH" in str(exc), "错误码不对：%s" % exc)
    out = om.motion({**doc, "action": "delete_load", "load_name": "力B", "load_kind": "force"})
    expect(out["deleted"] is True and out["loadName"] == "力B" and out["loadKind"] == "force", "删除输出不对：%s" % out)
    expect(out["featureCountBefore"] == 2 and out["featureCountAfter"] == 1, "删除前后计数不对：%s" % out)
    expect(out["remainingLoads"] == [{"name": "重力A", "kind": "gravity", "typeName": "AEMGravity"}], "剩余负载不对：%s" % out["remainingLoads"])
    expect(mgr.deleted == ["力B"] and mgr.selected is None, "应通过 Select2+EditDelete 删除并清理选择")
    try:
        om.motion({**doc, "action": "delete_load", "load_name": "力B"})
        raise AssertionError("重复删除应报错")
    except sw_com.SwError as exc:
        expect("LOAD_NOT_FOUND" in str(exc), "错误码不对：%s" % exc)
    out = om.motion({**doc, "action": "delete_load"})
    expect(out["deleted"] is True and out["loadName"] == "重力A" and out["featureCountAfter"] == 0, "唯一负载默认删除不对：%s" % out)
    print("PASS delete-load-removes-and-verifies")


def test_bind_ops_and_renamed_feature_list():
    expect(ml._om() is om, "_om 应绑定到当前 ops_motion 实例")
    fake_bridge = types.SimpleNamespace(_TLB={"path": "bridge-module"})
    old_bridge = sys.modules.get("swforge_ops_motion")
    sys.modules["swforge_ops_motion"] = fake_bridge
    try:
        expect(ml._om() is fake_bridge, "桥按 swforge_ops_motion 加载时应优先使用桥模块实例")
    finally:
        if old_bridge is None:
            sys.modules.pop("swforge_ops_motion", None)
        else:
            sys.modules["swforge_ops_motion"] = old_bridge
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
        test_spring_write_readback_and_endpoints,
        test_damper_write_readback_and_endpoints,
        test_contact_write_readback_and_validation,
        test_set_load_modifies_and_renames,
        test_set_load_contact_recreate_and_endpoint_readback,
        test_delete_load_removes_and_verifies,
        test_bind_ops_and_renamed_feature_list,
    ]
    for fn in tests:
        fn()
    print("ALL PASS (%d tests)" % len(tests))


if __name__ == "__main__":
    main()
