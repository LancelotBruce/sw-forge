# -*- coding: utf-8 -*-
"""离线回归：motion 插值线性/旋转马达 / 多组件采样 / 多组件校验 / 非激活算例列表 / AVI 失败口径。

不连 SolidWorks、不连桥，用内存替身验证 ops_motion.py 的通用能力：
  1. linear_motor 支持 profile_points / profile_csv 走 InterpolatedMotor+LoadSplineData，
     回读 GetInterpolatedValue 与 SplineData，回包含 driveMode/profilePointCount/建议时长；
  2. linear_motor 原有恒速路径不受影响；
  3. rotary_motor 支持 profile_points（deg）与 profile_csv（rad），回读角度换算与 rad CSV；
  4. rotary_motor 原有恒速路径不受影响；
  5. export_avi 遇到 SaveToAVI 恒 False 时如实回 saved:false + 提示，不抛异常；
  6. results 支持 all_components / components，一次采样多组件并区分运动/静止；
  7. validate 支持 moving_components / stationary_components，并自动激活目标算例后读马达；
  8. list 对非活动算例临时激活读取特征并恢复原活动算例，避免重开后误报 0 马达；
  9. set_config 支持 new_name 改名并回读校验。

用法：python -X utf8 scripts\\regression_motion_profile_sync.py
"""
from __future__ import annotations

import csv
import math
import os
import sys
import tempfile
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
import sw_com  # noqa: E402
import doc_guard  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeTransform:
    def __init__(self, angle_deg=0.0, x_mm=0.0, y_mm=0.0, z_mm=0.0):
        rad = math.radians(angle_deg)
        c, s = math.cos(rad), math.sin(rad)
        # 对齐 SolidWorks ITransform.ArrayData 的转置旋转块约定（世界旋转 = 块转置）。
        self.ArrayData = [
            c, s, 0.0,
            -s, c, 0.0,
            0.0, 0.0, 1.0,
            x_mm / 1000.0, y_mm / 1000.0, z_mm / 1000.0,
            1.0,
        ][:12]


class FakeComponent:
    def __init__(self, name, motion=None):
        self.name = name
        self.motion = motion or (lambda t: (0.0, 0.0, 0.0))

    @property
    def Transform2(self):
        angle, x, z = self.motion(self._time)
        return FakeTransform(angle, x, 0.0, z)

    def set_time(self, t):
        self._time = t


class FakeFeature:
    def __init__(self, name, type_name="AEMLinearMotor", type_id=77, definition=None):
        self.Name = name
        self._type_name = type_name
        self._type_id = type_id
        self._definition = definition
        self.modified_with = None

    def GetTypeName2(self):
        return self._type_name

    def GetType(self):
        return self._type_id

    def GetDefinition(self):
        return self._definition

    def ModifyDefinition(self, md, doc, comp=None):
        self._definition = md
        self.modified_with = (md, doc, comp)
        return True


class FakeResults:
    def __init__(self, out_of_date=False):
        self._out_of_date = out_of_date

    def IsOutOfDate(self):
        return self._out_of_date


class FakeProps:
    def __init__(self, frame_rate=30.0):
        self.frame_rate = frame_rate

    def GetFrameRate(self):
        return self.frame_rate

    def SetFrameRate(self, value):
        self.frame_rate = float(value)
        return True


class FakeMotorDef:
    def __init__(self, motor_type=77):
        self.DirectionReference = None
        self.RelativeComponent = None
        self.Location = None
        self.LoadReferences = None
        self.ReverseDirection = False
        self.Velocity = 0.0
        self.MotorType = int(motor_type)
        self.MotionType = 0
        self.DriveType = 0
        self.constant_value = None
        self.interpolated_args = None
        self.loaded_points = None
        self.spline_path = None
        self.distance_args = None
        self.oscillating_args = None

    def ConstantSpeedMotor(self, value):
        self.constant_value = float(value)
        self.MotionType = 0
        self.Velocity = float(value)

    def DistanceMotor(self, displacement, start_time, duration):
        self.distance_args = (float(displacement), float(start_time), float(duration))
        self.MotionType = 1
        self.DriveType = 0
        self.Velocity = 0.0

    def OscillatingMotor(self, displacement, frequency):
        self.oscillating_args = (float(displacement), float(frequency))
        self.MotionType = 2
        self.DriveType = 0
        self.Velocity = 0.0

    def InterpolatedMotor(self, drive_type, interpolation):
        self.interpolated_args = (int(drive_type), int(interpolation))
        self.DriveType = int(drive_type)

    def LoadSplineData(self, path):
        self.spline_path = path
        points = []
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.reader(handle):
                if row and row[0].strip() and not row[0].startswith("#"):
                    points.append((float(row[0]), float(row[1])))
        self.loaded_points = points
        return True

    def GetInterpolatedValue(self, t):
        if not self.loaded_points:
            return None
        pts = self.loaded_points
        if t <= pts[0][0]:
            return pts[0][1]
        if t >= pts[-1][0]:
            return pts[-1][1]
        for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
            if t0 <= t <= t1:
                if t1 == t0:
                    return v1
                return v0 + (v1 - v0) * (t - t0) / (t1 - t0)
        return None

    @property
    def SplineData(self):
        if not self.loaded_points:
            return None
        out = []
        for t, v in self.loaded_points:
            out.extend([t, v])
        return out


class FakeStudy:
    def __init__(self, mgr, name, duration=4.0):
        self.mgr = mgr
        self._name = name
        self.ghost_on_rename = False
        self.ghost_name = "旋转马达幽灵"
        self.StudyType = 1
        self.PlayMode = 1
        self.duration = float(duration)
        self.time = 0.0
        self.playing = False
        self.features = []
        self.props = FakeProps()
        self.results = FakeResults(False)
        self.null_create_with_feature = False
        self.null_create_without_feature = False

    @property
    def Name(self):
        return self._name

    @Name.setter
    def Name(self, value):
        old = getattr(self, "_name", None)
        self._name = value
        if old is not None and value != old and getattr(self, "ghost_on_rename", False):
            # 模拟 SW2025：删除同名算例后重建，CreateFeature 吞特征，直到算例改名才落树。
            self.ghost_on_rename = False
            self.features.append(FakeFeature(self.ghost_name, "AEMRotationalMotor", 78))

    def IsActive(self):
        return self.mgr.active is self

    def IsPlaying(self):
        return self.playing

    def GetTime(self):
        return self.time

    def SetTime(self, value):
        self.time = float(value)
        for comp in self.mgr.components:
            comp.set_time(self.time)

    def GetDuration(self):
        return self.duration

    def SetDuration(self, value):
        self.duration = float(value)
        return True

    def GetProperties(self, study_type=1):
        return self.props

    def GetMotionFeaturesCount(self):
        return len(self.features) if self.IsActive() else 0

    def GetMotionFeatures(self):
        return list(self.features) if self.IsActive() else []

    def GetNumOfExternalMotors(self):
        return sum(1 for f in self.features if "motor" in str(f._type_name).lower()) if self.IsActive() else 0

    def GetNumOfExternalForces(self):
        return 0

    def GetResults(self, study_type=1):
        return self.results

    def Stop(self):
        self.playing = False
        return True

    def Calculate(self):
        self.results = FakeResults(False)
        return True

    def CreateDefinition(self, def_type):
        expect(
            int(def_type) in (om.LINEAR_MOTOR, om.ROTARY_MOTOR),
            "测试只覆盖线性/旋转马达定义",
        )
        return FakeMotorDef(def_type)

    def CreateFeature(self, md):
        name = getattr(md, "_name_input", None)
        if int(getattr(md, "MotorType", 77)) == om.ROTARY_MOTOR:
            name = name or ("旋转马达%d" % (len(self.features) + 1))
            feature = FakeFeature(name, "AEMRotationalMotor", 78, definition=md)
        else:
            name = name or ("线性马达%d" % (len(self.features) + 1))
            feature = FakeFeature(name, "AEMLinearMotor", 77, definition=md)
        self.features.append(feature)
        if self.null_create_without_feature:
            self.features.pop()
            return None
        if self.null_create_with_feature:
            return None
        return feature


class FakeManager:
    def __init__(self, studies, components):
        self.studies = studies
        self.components = components
        self.active = None

    def study(self, name):
        for study in self.studies:
            if study.Name == name:
                return study
        raise KeyError(name)


def install_fakes():
    om._TLB.update({"loaded": True, "path": "fake-swmotionstudy.tlb", "error": None})
    components = [
        FakeComponent("轴1", lambda t: (20.0 * t, 0.0, 2.0 * t)),
        FakeComponent("轴2", lambda t: (20.0 * t, 0.0, 2.0 * t)),
        FakeComponent("套筒", lambda t: (0.0, 0.0, 0.0)),
    ]
    study = FakeStudy(FakeManager([], components), "纹路往复运动", duration=2.0)
    study.mgr.studies = [study]
    study.mgr.active = study
    study.features = [FakeFeature("主轴旋转", "AEMRotationalMotor", 78)]

    mgr = study.mgr
    om._manager = lambda doc: mgr
    om._study_names = lambda m: [s.Name for s in m.studies]
    om._study_by_name = lambda m, name: m.study(name)
    om._pick_study = lambda m, args: (
        m.study(args["study"]) if args.get("study") else (m.active or m.studies[0]),
        [s.Name for s in m.studies],
    )
    om._activate = lambda s: setattr(s.mgr, "active", s)
    om._resolve_component = lambda doc, name, label: (
        next(c for c in mgr.components if c.name == name), name
    )
    om._asm._components = lambda doc, top_only=True: mgr.components
    om._asm._comp_name = lambda comp: comp.name
    om._corresponding = lambda comp, face, label: face
    om._face_from_args = lambda comp, spec, radius, default_kind=None, label="": ({}, {"kind": default_kind or "face"})
    om._set_load_references = lambda md, refs: (setattr(md, "LoadReferences", refs), "variant_dispatch")[1]
    om.sw_com.doc_title = lambda doc: "FakeMotionAsm.SLDASM"
    om._ensure_motion_addin = lambda sw=None, path_override=None: {
        "attempted": True,
        "path": path_override or "fake-cmotionsw.dll",
        "returnCode": 0,
        "error": None,
    }
    om.time.sleep = lambda seconds: None
    return mgr


def test_profile_points_linear_motor():
    install_fakes()
    old_work = os.environ.get("SW_FORGE_WORK")
    temp_dir = tempfile.mkdtemp(prefix="sw_forge_motion_test_")
    os.environ["SW_FORGE_WORK"] = temp_dir
    try:
        out = om._action_linear_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "moving_component": "轴1",
                "direction_component": "套筒",
                "profile_points": [[0.0, 0.0], [1.0, -10.0], [2.0, 0.0]],
                "profile_units": "mm",
                "motor_name": "轴向往复",
            },
        )
        expect(out.get("driveMode") == "interpolated", "未走插值马达：%s" % out)
        expect(out.get("driveTypeName") == "displacement", "drive_type 默认应为 displacement")
        expect(out.get("interpolation") == "akima", "interpolation 默认应为 akima")
        expect(out.get("profilePointCount") == 3, "数据点数不对：%s" % out.get("profilePointCount"))
        expect(out.get("profileTimeRangeSeconds") == [0.0, 2.0], "时间范围不对")
        expect(out.get("suggestedDurationSeconds") == 2.0, "建议时长不对")
        expect(out.get("profileUnits") == "mm", "profileUnits 应回显 mm")
        expect(out.get("profileGeneratedCsv") is True, "profile_points 应生成临时 CSV")
        expect(os.path.isfile(out.get("profileCsv") or ""), "生成的 profileCsv 不存在")
        samples = out.get("interpolationSamples") or []
        expect(len(samples) == 3, "插值回读样本数不对：%s" % samples)
        expect(abs(samples[1]["valueMm"] - (-10.0)) < 1e-3, "中点位移应为 -10mm：%s" % samples[1])
        expect(out.get("splineDataPointCount") == 3, "SplineData 回读点数不对：%s" % out.get("splineDataPointCount"))
        expect(out.get("motorName") == "轴向往复", "马达名称未写入")
        expect(out.get("study", {}).get("motorCount", 0) >= 2, "算例马达数未增加：%s" % out.get("study"))
        print("PASS profile-points-linear-motor")
    finally:
        if old_work is None:
            os.environ.pop("SW_FORGE_WORK", None)
        else:
            os.environ["SW_FORGE_WORK"] = old_work
        for root, _dirs, files in os.walk(temp_dir):
            for fn in files:
                try:
                    os.unlink(os.path.join(root, fn))
                except OSError:
                    pass
        try:
            os.rmdir(temp_dir)
        except OSError:
            pass


def test_profile_csv_linear_motor():
    install_fakes()
    temp_dir = tempfile.mkdtemp(prefix="sw_forge_motion_csv_")
    csv_path = os.path.join(temp_dir, "profile.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time_s", "displacement_mm"])
        writer.writerow([0.0, 0.0])
        writer.writerow([1.5, -25.0])
        writer.writerow([3.0, 0.0])
    try:
        out = om._action_linear_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "moving_component": "轴1",
                "direction_component": "套筒",
                "profile_csv": csv_path,
                "profile_csv_units": "mm",
                "drive_type": "displacement",
                "interpolation": "cubic",
            },
        )
        expect(out.get("driveMode") == "interpolated", "CSV 未走插值马达")
        expect(out.get("interpolation") == "cubic", "interpolation=cubic 未生效")
        expect(out.get("profilePointCount") == 3, "CSV 点数不对")
        expect(out.get("profileTimeRangeSeconds") == [0.0, 3.0], "CSV 时间范围不对")
        expect(out.get("profileUnits") == "mm", "CSV 单位换算标记不对")
        expect(out.get("profileGeneratedCsv") is True, "mm CSV 应转换为 m 临时 CSV")
        samples = out.get("interpolationSamples") or []
        expect(abs(samples[1]["valueMm"] - (-25.0)) < 1e-3, "CSV 中点位移应为 -25mm：%s" % samples[1])
        with open(out.get("profileCsv") or "", "r", encoding="utf-8") as handle:
            rows = [row for row in csv.reader(handle) if row]
        expect(abs(float(rows[1][1]) - (-0.025)) < 1e-9, "生成的 m CSV 未换算：%s" % rows[1])
        print("PASS profile-csv-linear-motor")
    finally:
        for root, _dirs, files in os.walk(temp_dir):
            for fn in files:
                try:
                    os.unlink(os.path.join(root, fn))
                except OSError:
                    pass
        try:
            os.rmdir(temp_dir)
        except OSError:
            pass


def test_constant_linear_motor_unchanged():
    install_fakes()
    out = om._action_linear_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "moving_component": "轴1",
            "direction_component": "套筒",
            "velocity": 10.0,
            "motor_name": "恒速直线",
        },
    )
    expect(out.get("driveMode") == "constant", "恒速路径 driveMode 应为 constant")
    expect(out.get("velocity") == 10.0, "恒速 velocity 回显不对")
    expect("profileCsv" not in out, "恒速路径不应生成 profileCsv")
    print("PASS constant-linear-motor-unchanged")


def test_profile_points_rotary_motor_deg():
    install_fakes()
    old_work = os.environ.get("SW_FORGE_WORK")
    temp_dir = tempfile.mkdtemp(prefix="sw_forge_motion_rotary_")
    os.environ["SW_FORGE_WORK"] = temp_dir
    try:
        out = om._action_rotary_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "rotor_component": "轴1",
                "shaft_component": "套筒",
                "profile_points": [[0.0, 0.0], [1.0, 90.0], [2.0, 0.0]],
                "profile_units": "deg",
                "motor_name": "旋转往复",
            },
        )
        expect(out.get("driveMode") == "interpolated", "旋转 profile_points 未走插值马达：%s" % out)
        expect(out.get("profileQuantity") == "angular", "profileQuantity 应为 angular")
        expect(out.get("motorTypeName") == "AEMRotationalMotor", "马达类型应为旋转：%s" % out.get("motorTypeName"))
        expect(out.get("rpm") == 0.0, "插值模式不应回恒定 rpm")
        expect(out.get("profileUnits") == "deg", "profileUnits 应回显 deg")
        expect(out.get("profilePointCount") == 3, "数据点数不对")
        expect(out.get("profileTimeRangeSeconds") == [0.0, 2.0], "时间范围不对")
        expect(out.get("suggestedDurationSeconds") == 2.0, "建议时长不对")
        expect(out.get("profileGeneratedCsv") is True, "profile_points 应生成 rad 临时 CSV")
        expect(out.get("profileEndpointsDeg") == [[0.0, 0.0], [2.0, 0.0]], "角度端点不对：%s" % out.get("profileEndpointsDeg"))
        samples = out.get("interpolationSamples") or []
        expect(len(samples) == 3, "旋转插值回读样本数不对：%s" % samples)
        expect(abs(samples[1]["valueDeg"] - 90.0) < 1e-3, "中点角度应为 90°：%s" % samples[1])
        expect(abs(samples[1]["valueRad"] - math.pi / 2) < 1e-6, "中点弧度应为 π/2：%s" % samples[1])
        with open(out.get("profileCsv") or "", "r", encoding="utf-8") as handle:
            rows = [row for row in csv.reader(handle) if row]
        expect(abs(float(rows[1][1]) - math.pi / 2) < 1e-6, "生成的 rad CSV 未换算：%s" % rows[1])
        expect(out.get("motorName") == "旋转往复", "马达名称未写入")
        print("PASS profile-points-rotary-motor-deg")
    finally:
        if old_work is None:
            os.environ.pop("SW_FORGE_WORK", None)
        else:
            os.environ["SW_FORGE_WORK"] = old_work
        for root, _dirs, files in os.walk(temp_dir):
            for fn in files:
                try:
                    os.unlink(os.path.join(root, fn))
                except OSError:
                    pass
        try:
            os.rmdir(temp_dir)
        except OSError:
            pass


def test_profile_csv_rotary_motor_rad():
    install_fakes()
    temp_dir = tempfile.mkdtemp(prefix="sw_forge_motion_rotary_csv_")
    csv_path = os.path.join(temp_dir, "angle.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time_s", "angle_rad"])
        writer.writerow([0.0, 0.0])
        writer.writerow([1.5, -math.pi / 2])
        writer.writerow([3.0, 0.0])
    try:
        out = om._action_rotary_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "rotor_component": "轴1",
                "profile_csv": csv_path,
                "drive_type": "displacement",
                "interpolation": "cubic",
            },
        )
        expect(out.get("driveMode") == "interpolated", "旋转 CSV 未走插值马达")
        expect(out.get("interpolation") == "cubic", "interpolation=cubic 未生效")
        expect(out.get("profileUnits") == "rad", "旋转 CSV 默认单位应为 rad")
        expect(out.get("profileGeneratedCsv") is True, "带表头 CSV 应规范化为纯数值临时 CSV")
        expect(out.get("profilePointCount") == 3, "旋转 CSV 点数不对")
        samples = out.get("interpolationSamples") or []
        expect(abs(samples[1]["valueDeg"] - (-90.0)) < 1e-3, "CSV 中点角度应为 -90°：%s" % samples[1])
        print("PASS profile-csv-rotary-motor-rad")
    finally:
        for root, _dirs, files in os.walk(temp_dir):
            for fn in files:
                try:
                    os.unlink(os.path.join(root, fn))
                except OSError:
                    pass
        try:
            os.rmdir(temp_dir)
        except OSError:
            pass


def test_constant_rotary_motor_unchanged():
    install_fakes()
    out = om._action_rotary_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "rotor_component": "轴1",
            "rpm": 60.0,
            "reverse": True,
            "motor_name": "主轴旋转",
        },
    )
    expect(out.get("driveMode") == "constant", "恒速旋转 driveMode 应为 constant")
    expect(out.get("rpm") == 60.0, "rpm 回显不对")
    expect(abs(out.get("speedRadPerSec") - 2 * math.pi) < 1e-6, "60rpm 应换算为 2π rad/s")
    expect("profileCsv" not in out, "恒速旋转不应生成 profileCsv")
    print("PASS constant-rotary-motor-unchanged")


def test_export_avi_false_reports_without_raising():
    mgr = install_fakes()
    study = mgr.studies[0]
    mgr.CreateAVIParameter = lambda: types.SimpleNamespace()
    study.SaveToAVI = lambda path, params: False
    temp_dir = tempfile.mkdtemp(prefix="sw_forge_motion_avi_")
    avi_path = os.path.join(temp_dir, "out.avi")
    try:
        out = om._action_export_avi(
            object(),
            {"doc": "FakeMotionAsm.SLDASM", "study": "纹路往复运动", "path": avi_path},
        )
        expect(out.get("saved") is False, "SaveToAVI=False 应如实回 saved:false")
        expect(out.get("exists") is False, "未产出文件时 exists 应为 false")
        expect("快速返回 False" in (out.get("message") or ""), "应带本机恒 False 的提示：%s" % out)
        expect(not os.path.exists(avi_path), "测试不应真的产出 AVI")
        print("PASS export-avi-false-reports-without-raising")
    finally:
        if os.path.exists(avi_path):
            try:
                os.unlink(avi_path)
            except OSError:
                pass
        try:
            os.rmdir(temp_dir)
        except OSError:
            pass


def test_create_feature_null_but_inserted_feature_is_adopted():
    mgr = install_fakes()
    study = mgr.studies[0]
    study.null_create_with_feature = True
    out = om._action_rotary_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "rotor_component": "轴1",
            "motor_name": "回读接管马达",
            "rpm": 60.0,
        },
    )
    expect(out.get("createReturnedNull") is True, "应标记 CreateFeature 返回空：%s" % out)
    expect(out.get("adoptedCreatedFeature") is True, "应标记已接管实际创建的特征：%s" % out)
    expect(out.get("motorName") == "回读接管马达", "接管后应能改名并回读：%s" % out)
    expect(len(study.features) == 2 and study.features[-1].Name == "回读接管马达", "特征数/名称不对")
    expect(out.get("featureCountAfter") == 2, "featureCountAfter 应回读为 2：%s" % out.get("featureCountAfter"))
    print("PASS create-feature-null-adopts-existing-feature")


def test_create_feature_null_renamed_study_reveals_ghost_feature():
    mgr = install_fakes()
    study = mgr.studies[0]
    study.null_create_without_feature = True
    study.ghost_on_rename = True
    out = om._action_rotary_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "rotor_component": "轴1",
            "motor_name": "改名唤醒马达",
            "rpm": 60.0,
        },
    )
    expect(out.get("createReturnedNull") is True, "应标记 CreateFeature 返回空：%s" % out)
    expect(out.get("adoptedCreatedFeature") is True, "改名唤醒后应接管幽灵马达：%s" % out)
    expect(out.get("studyRenamedTo") == "纹路往复运动_rebirth", "应回传新算例名：%s" % out)
    expect(out.get("motorName") == "改名唤醒马达", "接管后应能改名并回读：%s" % out)
    expect(study.Name == "纹路往复运动_rebirth", "算例名应保留改名唤醒后的实际值")
    expect(len(study.features) == 2 and study.features[-1].Name == "改名唤醒马达", "特征数/名称不对")
    print("PASS create-feature-null-rename-reveals-ghost")


def test_create_feature_null_without_feature_still_fails():
    mgr = install_fakes()
    study = mgr.studies[0]
    study.null_create_without_feature = True
    failed = False
    try:
        om._action_rotary_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "study": "纹路往复运动",
                "rotor_component": "轴1",
                "motor_name": "不应创建成功",
                "rpm": 60.0,
            },
        )
    except om.sw_com.SwError as exc:
        failed = "MOTOR_CREATE_FAILED" in str(exc)
    expect(failed, "CreateFeature 返回空且特征未新增时应报 MOTOR_CREATE_FAILED")
    expect(len(study.features) == 1, "负例不应新增特征")
    print("PASS create-feature-null-no-feature-fails")


def test_results_multi_components():
    mgr = install_fakes()
    out = om._action_results(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "all_components": True,
            "times": [0.0, 1.0, 2.0],
        },
    )
    evidence = out.get("componentsEvidence") or []
    expect(len(evidence) == 3, "应采样 3 个组件：%s" % len(evidence))
    by_name = {item["component"]: item for item in evidence}
    expect(by_name["轴1"]["moved"] is True, "轴1 应判定运动")
    expect(by_name["轴2"]["moved"] is True, "轴2 应判定运动")
    expect(by_name["套筒"]["moved"] is False, "套筒 应判定静止")
    expect(abs(by_name["轴1"]["maxTranslationMm"] - 4.0) < 0.01, "轴1 最大位移应为 4mm")
    expect(abs(by_name["轴1"]["maxRotationDeg"] - 40.0) < 0.1, "轴1 最大转角应为 40°")
    expect(out.get("evidence", {}).get("mode") == "multi", "多组件 evidence 聚合标记不对")
    expect("轴1" in (out.get("evidence", {}).get("movedComponents") or []), "movedComponents 缺轴1")
    expect("套筒" in (out.get("evidence", {}).get("stationaryComponents") or []), "stationaryComponents 缺套筒")
    expect(mgr.active is mgr.studies[0], "采样后应保持/恢复原活动算例")
    print("PASS results-multi-components")


def test_validate_multi_and_inactive_activation():
    mgr = install_fakes()
    # 模拟重开后算例非活动、但特征实际仍在
    mgr.active = None
    out = om._action_validate(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "moving_components": ["轴1", "轴2"],
            "stationary_components": ["套筒"],
            "require_results": False,
            "times": [0.0, 1.0, 2.0],
        },
    )
    expect(out.get("status") == "pass", "多组件校验应通过：%s" % out.get("issues"))
    check_ids = {c["id"]: c["passed"] for c in out.get("checks") or []}
    expect(check_ids.get("motor-count") is True, "非激活算例自动激活后应读到马达，check=%s" % check_ids)
    expect(check_ids.get("motion-evidence:轴1") is True, "轴1 运动检查未通过")
    expect(check_ids.get("motion-evidence:轴2") is True, "轴2 运动检查未通过")
    expect(check_ids.get("stationary:套筒") is True, "套筒静止检查未通过")
    expect(len(out.get("componentsEvidence") or []) == 3, "validate 应回多组件采样明细")

    # 负例：把轴2改为静止，应失败
    bad_comp = FakeComponent("轴2", lambda t: (0.0, 0.0, 0.0))
    for idx, comp in enumerate(mgr.components):
        if comp.name == "轴2":
            mgr.components[idx] = bad_comp
    out_bad = om._action_validate(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "moving_components": ["轴1", "轴2"],
            "stationary_components": ["套筒"],
            "require_results": False,
            "times": [0.0, 1.0, 2.0],
        },
    )
    expect(out_bad.get("status") == "fail", "轴2 静止时校验应失败")
    check_ids_bad = {c["id"]: c["passed"] for c in out_bad.get("checks") or []}
    expect(check_ids_bad.get("motion-evidence:轴2") is False, "轴2 应报运动证据失败")
    print("PASS validate-multi-components")


def test_list_activates_inactive_and_restores():
    install_fakes()
    mgr = om._manager(object())
    first = mgr.studies[0]
    second = FakeStudy(mgr, "纹路往复运动_2", duration=3.0)
    second.features = [FakeFeature("往复马达", "AEMLinearMotor", 77)]
    mgr.studies.append(second)
    mgr.active = first
    out = om._action_list(object(), {})
    expect(out.get("studyCount") == 2, "应列出 2 个算例")
    rows = {row["name"]: row for row in out.get("studies") or []}
    expect(rows["纹路往复运动_2"]["motorCount"] >= 1, "非活动算例应临时激活后读到马达：%s" % rows["纹路往复运动_2"])
    expect(rows["纹路往复运动_2"].get("activatedForRead") is True, "非活动算例应标记 activatedForRead")
    expect(mgr.active is first, "list 结束后应恢复原活动算例")
    print("PASS list-activates-inactive-and-restores")


def test_list_ensures_motion_addin_and_retries_zero_counts():
    mgr = install_fakes()
    addin_calls = []
    om._ensure_motion_addin = lambda sw=None, path_override=None: (
        addin_calls.append(path_override),
        {"attempted": True, "path": path_override or "fake-cmotionsw.dll", "returnCode": 0, "error": None},
    )[1]

    class FlakyStudy(FakeStudy):
        def __init__(self, manager, name, duration=4.0):
            super().__init__(manager, name, duration=duration)
            self._zero_pending = True

        def GetMotionFeaturesCount(self):
            if self._zero_pending:
                return 0
            return super().GetMotionFeaturesCount()

        def GetMotionFeatures(self):
            if self._zero_pending:
                self._zero_pending = False
                return []
            return super().GetMotionFeatures()

    study = FlakyStudy(mgr, "重开兜底算例", duration=2.0)
    study.features = [FakeFeature("旋转马达", "AEMRotationalMotor", 78)]
    mgr.studies = [study]
    mgr.active = study
    out = om._action_list(object(), {"motion_addin_path": "fake-cmotionsw.dll"})
    expect(addin_calls == ["fake-cmotionsw.dll"], "list 应先调用 _ensure_motion_addin 并透传路径：%s" % addin_calls)
    expect(out.get("motionAddinLoaded") is True, "应回显 motionAddinLoaded=True：%s" % out.get("motionAddin"))
    row = out["studies"][0]
    expect(row.get("featureCount") == 1, "首次 0 计数应重读恢复为 1：%s" % row)
    expect(row.get("motorCount") == 1, "重读后应识别 1 个马达：%s" % row)
    expect(row.get("featureCountRecoveredByRetry") is True, "应标记 featureCountRecoveredByRetry")
    print("PASS list-ensures-motion-addin-and-retries-zero-counts")


def test_set_config_rename():
    mgr = install_fakes()
    study = mgr.studies[0]
    # 用 Name setter 同步 mgr.studies 查找
    out = om._action_set_config(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "new_name": "纹路往复运动_重命名",
        },
    )
    expect(out.get("applied", {}).get("name") == "纹路往复运动_重命名", "改名未回显")
    expect(out.get("study", {}).get("name") == "纹路往复运动_重命名", "summary 名称未更新")
    expect(study.Name == "纹路往复运动_重命名", "算例对象名称未更新")
    print("PASS set-config-rename")


def test_set_motor_reverse_rpm_and_rename():
    mgr = install_fakes()
    study = mgr.studies[0]
    md = FakeMotorDef(om.ROTARY_MOTOR)
    md.Velocity = 2.0 * math.pi
    md.ReverseDirection = True
    feature = study.features[0]
    feature._definition = md
    study.SetTime(0.7)
    out = om._action_set_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "主轴旋转",
            "reverse": False,
            "rpm": 30.0,
            "new_name": "主轴顺时针",
        },
    )
    expect(out.get("changed") is True, "set_motor 应标记 changed：%s" % out)
    expect(out.get("fieldsChanged") == ["reverse", "velocity", "name"], "字段列表不对：%s" % out.get("fieldsChanged"))
    expect(out.get("motorName") == "主轴顺时针", "改名未回读：%s" % out.get("motorName"))
    expect(out.get("reverse") is False, "reverse 回读不对：%s" % out.get("reverse"))
    expect(abs(out.get("after", {}).get("velocity", 0.0) - math.pi) < 1e-4, "30 rpm 应写为 π rad/s：%s" % out.get("after"))
    expect(abs(out.get("after", {}).get("rpm", 0.0) - 30.0) < 1e-3, "rpm 换算回读不对：%s" % out.get("after"))
    expect(out.get("timeAfter") == 0.0, "set_motor 默认应把算例时间归零：%s" % out.get("timeAfter"))
    expect(feature.modified_with is not None, "应走 IFeature.ModifyDefinition 写回")
    expect(study.features[0].Name == "主轴顺时针", "特征名未更新")
    print("PASS set-motor-reverse-rpm-rename")


def test_results_rotation_vector_signed():
    install_fakes()
    mgr = om._manager(object())
    mgr.components[0].motion = lambda t: (20.0 * t, 0.0, 0.0)
    out = om._action_results(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "component": "轴1",
            "times": [0.0, 0.5],
        },
    )
    samples = out["evidence"]["samples"]
    expect(abs(samples[1]["rotationFromStartDeg"] - 10.0) < 1e-2, "正转角度不对：%s" % samples[1])
    expect(abs(samples[1]["rotationVectorDeg"][2] - 10.0) < 1e-2, "正转旋转向量 Z 应为 +10：%s" % samples[1])
    expect(abs(out["evidence"]["maxRotationVectorDeg"][2] - 10.0) < 1e-2, "maxRotationVectorDeg 未写回")
    install_fakes()
    mgr = om._manager(object())
    mgr.components[0].motion = lambda t: (-20.0 * t, 0.0, 0.0)
    out = om._action_results(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "component": "轴1",
            "times": [0.0, 0.5],
        },
    )
    samples = out["evidence"]["samples"]
    expect(abs(samples[1]["rotationFromStartDeg"] - 10.0) < 1e-2, "反转绝对角应仍为 10°：%s" % samples[1])
    expect(abs(samples[1]["rotationVectorDeg"][2] - (-10.0)) < 1e-2, "反转旋转向量 Z 应为 -10：%s" % samples[1])
    print("PASS results-rotation-vector-signed")


def test_select_one_fallback_component_select():
    class FakeDoc:
        def ClearSelection2(self, _value):
            return True

    class FakeComp:
        def Select4(self, *_args):
            return False

        def Select(self, append):
            return append is False

    expect(om._asm._select_one(FakeDoc(), FakeComp()) is True, "Select4 全失败时应回退 IComponent2.Select(False)")
    print("PASS select-one-fallback-component-select")


def test_build_profiles_generic_segments():
    temp_dir = tempfile.mkdtemp(prefix="sw_forge_motion_profiles_")
    out = om._action_build_profiles({
        "out_dir": temp_dir,
        "duration_s": 2.0,
        "dt_s": 0.5,
        "up_s": 1.0,
        "hold_end_s": 0.0,
        "down_s": 1.0,
        "hold_start_s": 0.0,
        "radius_mm": 10.0,
        "segments": [
            {"name": "S1", "zStartMm": 0.0, "zEndMm": -20.0, "thetaStartDeg": 0.0, "thetaEndDeg": -216.0},
            {"name": "S2", "zStartMm": -20.0, "zEndMm": 0.0, "thetaStartDeg": -216.0, "thetaEndDeg": 0.0},
        ],
        "check_times": [0.0, 1.0, 2.0],
    })
    expect(out.get("points") == 5, "build_profiles 点数不对：%s" % out.get("points"))
    expect(out.get("zRangeMm") == [-20.0, 0.0], "z 范围不对：%s" % out.get("zRangeMm"))
    expect(out.get("thetaRangeDeg") == [-216.0, 0.0], "角度范围不对：%s" % out.get("thetaRangeDeg"))
    expect(os.path.isfile(out.get("rotaryCsv")), "旋转 CSV 未生成")
    expect(os.path.isfile(out.get("linearCsv")), "线性 CSV 未生成")
    expect(os.path.isfile(out.get("expectedJson")), "expected JSON 未生成")
    with open(out["linearCsv"], encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    expect(len(rows) == 5, "线性 CSV 行数不对：%d" % len(rows))
    expect(abs(float(rows[0][1])) < 1e-9, "线性起点应为 0")
    expect(abs(float(rows[1][1]) - (-0.02)) < 1e-9, "线性半程应为 -0.02 m：%s" % rows[1])
    expect(abs(float(rows[-1][1])) < 1e-9, "线性终点应回到 0")
    print("PASS build-profiles-generic-segments")


def test_capture_helpers_and_export_video_reuse_frames():
    times, fps = om._capture_frame_times({"fps": 10.0, "start_time": 0.0, "end_time": 1.0}, 1.0, None)
    expect(fps == 10.0 and len(times) == 11, "capture 时间轴不对：%s / %s" % (times, fps))
    expect(times[0] == 0.0 and abs(times[-1] - 1.0) < 1e-6, "capture 起止时间不对")
    pattern = om._motion_frame_pattern("frame_%04d.png")
    expect(pattern == "frame_%04d.png", "pattern 规范化不对：%s" % pattern)
    expect(om._motion_named_view("iso") == ("*Isometric", 7), "iso 视角映射不对")
    expect(om._motion_named_view("front") == ("*Front", 1), "front 视角映射不对")
    try:
        om._motion_frame_pattern("frame.png")
        raise AssertionError("无占位符 pattern 应报错")
    except Exception as exc:  # noqa: BLE001
        expect("pattern" in str(exc), "pattern 报错信息不对：%s" % exc)

    temp_dir = tempfile.mkdtemp(prefix="sw_forge_export_video_")
    frames_dir = os.path.join(temp_dir, "frames")
    os.makedirs(frames_dir)
    for idx in range(2):
        with open(os.path.join(frames_dir, "frame_%04d.png" % idx), "wb") as handle:
            handle.write(b"fake-png")
    ffmpeg_path = os.path.join(temp_dir, "fake-ffmpeg.exe")
    with open(ffmpeg_path, "wb") as handle:
        handle.write(b"fake")
    output = os.path.join(temp_dir, "out.mp4")
    old_encode = om._encode_frames_to_mp4

    def fake_encode(frames_dir_arg, pattern_arg, fps_arg, output_arg, ffmpeg_arg, **kwargs):
        with open(output_arg, "wb") as handle:
            handle.write(b"fake-mp4")
        return {
            "output": output_arg,
            "sizeBytes": 8,
            "elapsedSeconds": 0.01,
            "frameCount": 2,
            "command": [ffmpeg_arg, "-i", pattern_arg],
        }

    om._encode_frames_to_mp4 = fake_encode
    try:
        install_fakes()
        out = om._action_export_video(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "study": "纹路往复运动",
                "frames_dir": frames_dir,
                "pattern": "frame_%04d.png",
                "output": output,
                "ffmpeg": ffmpeg_path,
                "overwrite": True,
                "fps": 25,
            },
        )
        expect(out.get("captured") is False, "已有帧时不应重新抓帧：%s" % out)
        expect(out.get("frameCount") == 2, "复用帧数不对：%s" % out.get("frameCount"))
        expect(out.get("output") == output and os.path.isfile(output), "输出 MP4 不存在")
    finally:
        om._encode_frames_to_mp4 = old_encode
    print("PASS capture-helpers-and-export-video-reuse-frames")


def test_set_config_motion_analysis_skips_frame_rate():
    mgr = install_fakes()
    study = mgr.studies[0]
    study.StudyType = om.STUDY_TYPE_MOTION_ANALYSIS

    class ExplodingProps(FakeProps):
        def SetFrameRate(self, value):
            raise AssertionError("Motion Analysis 不应调用 SetFrameRate")

    study.props = ExplodingProps()
    out = om._action_set_config(
        object(),
        {"doc": "FakeMotionAsm.SLDASM", "study": study.Name, "frame_rate": 25},
    )
    expect(out.get("changed") is False, "只有被忽略的 frame_rate 时 changed 应为 False：%s" % out)
    expect(out.get("frameRateIgnored") is True, "应标记 frameRateIgnored")
    expect(out.get("requestedFrameRate") == 25, "应回显请求帧率")
    expect(any("SetFrameRate 不可用" in w for w in (out.get("warnings") or [])), "缺少 Motion Analysis 帧率提示")
    out2 = om._action_set_config(
        object(),
        {"doc": "FakeMotionAsm.SLDASM", "study": study.Name, "duration": 5.0, "frame_rate": 30},
    )
    expect(out2.get("applied", {}).get("durationSeconds") == 5.0, "duration 应正常写入")
    expect("frameRate" not in (out2.get("applied") or {}), "Motion Analysis 不应写入 frameRate")
    expect(study.duration == 5.0, "SetDuration 应实际生效")
    print("PASS set-config-motion-analysis-skips-frame-rate")


def test_find_ffmpeg_config_and_signed_translation():
    temp_dir = tempfile.mkdtemp(prefix="sw_forge_ffmpeg_cfg_")
    fake_ffmpeg = os.path.join(temp_dir, "ffmpeg.exe")
    with open(fake_ffmpeg, "wb") as handle:
        handle.write(b"fake")
    old_cfg = om.paths.config
    old_encode = om._encode_frames_to_mp4
    try:
        om.paths.config = lambda: {"ffmpeg": fake_ffmpeg}
        expect(om._find_ffmpeg({}) == fake_ffmpeg, "config.json 的 ffmpeg 未被发现")
        install_fakes()
        mgr = om._manager(object())
        mgr.components[0].motion = lambda t: (0.0, 0.0, -2.0 * t)
        out = om._action_results(
            object(),
            {"doc": "FakeMotionAsm.SLDASM", "study": mgr.studies[0].Name, "component": "轴1", "times": [0.0, 0.5]},
        )
        vec = out["evidence"]["samples"][1].get("translationVectorMm")
        expect(vec is not None, "results 样本缺少带符号 translationVectorMm")
        expect(abs(vec[2] - (-1.0)) < 1e-3, "负向位移应给出 z=-1mm：%s" % vec)
        print("PASS find-ffmpeg-config-and-signed-translation")
    finally:
        om.paths.config = old_cfg
        om._encode_frames_to_mp4 = old_encode
        try:
            os.unlink(fake_ffmpeg)
        except OSError:
            pass
        try:
            os.rmdir(temp_dir)
        except OSError:
            pass


def test_linear_motor_high_face_direction_hint_and_offline_guard():
    mgr = install_fakes()
    old_faces = om._asm._component_faces
    om._asm._component_faces = lambda comp: [object()] * (250 if comp.name == "套筒" else 8)
    try:
        out = om._action_linear_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "moving_component": "轴1",
                "direction_component": "套筒",
                "velocity": 10.0,
                "motor_name": "高面数方向参考测试",
            },
        )
        expect(out.get("directionFaceCount") == 250, "应回读方向参考件面数：%s" % out.get("directionFaceCount"))
        expect(out.get("movingFaceCount") == 8, "应回读运动件面数：%s" % out.get("movingFaceCount"))
        expect("performanceHint" in out and "低面数运动件" in out["performanceHint"], "缺少高面数方向参考提示：%s" % out)
        expect(doc_guard.is_write("motion", {"action": "build_profiles"}) is False, "build_profiles 应豁免写守卫")
        expect(doc_guard.is_write("motion", {"action": "profiles"}) is False, "profiles 别名应豁免写守卫")
        expect(doc_guard.is_write("motion", {"action": "calculate"}) is True, "calculate 仍应是写动作")
        print("PASS linear-motor-high-face-hint-and-offline-guard")
    finally:
        om._asm._component_faces = old_faces


def test_distance_and_oscillating_motors():
    mgr = install_fakes()
    out = om._action_rotary_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "rotor_component": "轴1",
            "shaft_component": "套筒",
            "motion_mode": "distance",
            "displacement_deg": 90.0,
            "start_time": 0.5,
            "move_duration": 2.0,
            "reverse": True,
            "motor_name": "旋转距离",
        },
    )
    expect(out.get("driveMode") == "distance", "旋转距离模式 driveMode 不对：%s" % out.get("driveMode"))
    expect(out.get("motionType") == 1 and out.get("motionTypeName") == "step", "旋转距离 MotionType 应为 step：%s" % out)
    expect(abs(out.get("displacementDeg") - 90.0) < 1e-6, "旋转距离回显角度不对：%s" % out.get("displacementDeg"))
    expect(abs(out.get("displacementRad") - math.pi / 2) < 1e-9, "旋转距离应换算为 rad：%s" % out.get("displacementRad"))
    expect(out.get("startTimeSeconds") == 0.5 and out.get("durationSeconds") == 2.0, "distance 时间参数回显不对：%s" % out)
    expect(out.get("rpm") == 0.0 and out.get("speedRadPerSec") == 0.0, "距离模式不应回恒速 rpm")
    expect(out.get("nativeMethod") == "DistanceMotor", "应标记 nativeMethod=DistanceMotor")
    md = mgr.studies[0].features[-1].GetDefinition()
    expect(md.distance_args is not None, "未调用 DistanceMotor")
    expect(abs(md.distance_args[0] - math.pi / 2) < 1e-9 and md.distance_args[1] == 0.5 and md.distance_args[2] == 2.0,
           "DistanceMotor 入参单位/顺序不对：%s" % (md.distance_args,))
    expect(md.ReverseDirection is True, "reverse 未写入 md")
    print("PASS distance-rotary-motor")

    mgr = install_fakes()
    out = om._action_linear_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "moving_component": "轴1",
            "direction_component": "套筒",
            "motion_mode": "distance",
            "displacement_mm": 50.0,
            "move_duration": 2.0,
            "motor_name": "线性距离",
        },
    )
    expect(out.get("driveMode") == "distance", "线性距离模式 driveMode 不对")
    expect(out.get("motionType") == 1 and out.get("motionTypeName") == "step", "线性距离 MotionType 应为 step")
    expect(out.get("displacementMm") == 50.0 and abs(out.get("displacementM") - 0.05) < 1e-9, "线性距离 mm→m 换算不对：%s" % out)
    expect(out.get("velocity") == 0.0, "距离模式不应回恒速 velocity")
    expect(out.get("startTimeSeconds") == 0.0 and out.get("durationSeconds") == 2.0, "线性 distance 时间参数不对")
    md = mgr.studies[0].features[-1].GetDefinition()
    expect(md.distance_args is not None and abs(md.distance_args[0] - 0.05) < 1e-9,
           "线性 DistanceMotor 应传 0.05 m：%s" % (md.distance_args,))
    print("PASS distance-linear-motor")

    mgr = install_fakes()
    out = om._action_linear_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "moving_component": "轴1",
            "direction_component": "套筒",
            "motion_mode": "oscillating",
            "displacement_mm": 25.0,
            "frequency_hz": 0.5,
            "motor_name": "线性振荡",
        },
    )
    expect(out.get("driveMode") == "oscillating", "线性振荡 driveMode 不对")
    expect(out.get("motionType") == 2 and out.get("motionTypeName") == "harmonic", "线性振荡 MotionType 应为 harmonic")
    expect(out.get("displacementMm") == 25.0 and abs(out.get("displacementM") - 0.025) < 1e-9, "线性振荡 mm→m 换算不对")
    expect(out.get("frequencyHz") == 0.5, "振荡频率回显不对")
    expect(out.get("nativePhaseShiftSupported") is False, "应明确原生振荡无相位 API")
    expect(out.get("oscillationWaveform") == "0_to_displacement_to_0", "应标记实测波形")
    md = mgr.studies[0].features[-1].GetDefinition()
    expect(md.oscillating_args is not None and abs(md.oscillating_args[0] - 0.025) < 1e-9 and md.oscillating_args[1] == 0.5,
           "OscillatingMotor 入参不对：%s" % (md.oscillating_args,))
    print("PASS oscillating-linear-motor")

    mgr = install_fakes()
    out = om._action_rotary_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "rotor_component": "轴1",
            "shaft_component": "套筒",
            "motion_mode": "oscillating",
            "displacement_deg": 45.0,
            "frequency_hz": 0.5,
            "motor_name": "旋转振荡",
        },
    )
    expect(out.get("driveMode") == "oscillating" and out.get("motionType") == 2, "旋转振荡模式/类型不对")
    expect(abs(out.get("displacementRad") - math.pi / 4) < 1e-9, "旋转振荡应换算 rad：%s" % out.get("displacementRad"))
    expect(out.get("frequencyHz") == 0.5, "旋转振荡频率不对")
    md = mgr.studies[0].features[-1].GetDefinition()
    expect(md.oscillating_args is not None and abs(md.oscillating_args[0] - math.pi / 4) < 1e-9 and md.oscillating_args[1] == 0.5,
           "旋转 OscillatingMotor 入参不对：%s" % (md.oscillating_args,))
    try:
        om._action_rotary_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "rotor_component": "轴1",
                "shaft_component": "套筒",
                "motion_mode": "oscillating",
                "displacement_deg": 45.0,
                "frequency_hz": 0.5,
                "phase_shift_deg": 90.0,
            },
        )
        expect(False, "非零 phase_shift_deg 应明确报错")
    except om.sw_com.SwError as exc:
        expect("UNSUPPORTED_OPTION" in str(exc) and "相位" in str(exc), "相位报错信息不够明确：%s" % exc)
    try:
        om._action_linear_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "moving_component": "轴1",
                "direction_component": "套筒",
                "motion_mode": "distance",
                "profile_points": [[0, 0], [1, 10]],
                "displacement_mm": 10,
            },
        )
        expect(False, "motion_mode 与 profile 冲突应报错")
    except om.sw_com.SwError as exc:
        expect("冲突" in str(exc), "profile 冲突报错不够明确：%s" % exc)
    print("PASS oscillating-rotary-motor-and-guards")


def test_set_motor_extended_drives():
    # 旋转 distance：修改位移/起始/时长，reverse 未传时保持原值
    mgr = install_fakes()
    study = mgr.studies[0]
    md = FakeMotorDef(om.ROTARY_MOTOR)
    md.MotionType = 1
    md.DriveType = 0
    md.distance_args = (math.pi / 2.0, 0.5, 2.0)
    md.ReverseDirection = True
    study.features[0]._definition = md
    out = om._action_set_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "主轴旋转",
            "motion_mode": "distance",
            "displacement_deg": 180.0,
            "start_time": 0.25,
            "move_duration": 3.0,
        },
    )
    expect(out.get("fieldsChanged") == ["drive"], "distance 修改字段列表不对：%s" % out.get("fieldsChanged"))
    expect(out.get("driveMode") == "distance" and out.get("motionType") == 1, "distance 模式回读不对：%s" % out)
    expect(out.get("nativeMethod") == "DistanceMotor", "distance nativeMethod 不对")
    expect(abs(out.get("displacementDeg") - 180.0) < 1e-6 and out.get("startTimeSeconds") == 0.25 and out.get("durationSeconds") == 3.0,
           "distance 回显参数不对：%s" % out)
    expect(md.distance_args is not None and abs(md.distance_args[0] - math.pi) < 1e-9
           and md.distance_args[1] == 0.25 and md.distance_args[2] == 3.0,
           "DistanceMotor 重写入参不对：%s" % (md.distance_args,))
    expect(md.ReverseDirection is True, "未传 reverse 时应保留原反向")
    expect(out.get("driveParamReadbackSupported") is False, "应明确数值参数不可回读")
    print("PASS set-motor-distance-update")

    # 缺少完整参数时必须明确报错，不能静默保留旧值
    for missing_key, patch, needle in [
        ("displacement_deg", {"displacement_deg": None}, "displacement"),
        ("start_time", {"start_time": None}, "start_time"),
        ("move_duration", {"move_duration": None}, "move_duration"),
    ]:
        mgr = install_fakes()
        study = mgr.studies[0]
        md = FakeMotorDef(om.ROTARY_MOTOR)
        md.MotionType = 1
        study.features[0]._definition = md
        payload = {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "主轴旋转",
            "motion_mode": "distance",
            "displacement_deg": 90.0,
            "start_time": 0.0,
            "move_duration": 2.0,
        }
        payload.pop(missing_key)
        try:
            om._action_set_motor(object(), payload)
            expect(False, "缺少 %s 应报错" % missing_key)
        except om.sw_com.SwError as exc:
            expect(needle in str(exc), "缺少 %s 报错信息不明确：%s" % (missing_key, exc))
    print("PASS set-motor-distance-requires-full-params")

    # 旋转 oscillating：修改位移与频率
    mgr = install_fakes()
    study = mgr.studies[0]
    md = FakeMotorDef(om.ROTARY_MOTOR)
    md.MotionType = 2
    md.oscillating_args = (math.pi / 4.0, 0.5)
    study.features[0]._definition = md
    out = om._action_set_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "主轴旋转",
            "displacement_deg": 30.0,
            "frequency_hz": 1.0,
        },
    )
    expect(out.get("fieldsChanged") == ["drive"], "oscillating 修改字段列表不对：%s" % out.get("fieldsChanged"))
    expect(out.get("driveMode") == "oscillating" and out.get("motionType") == 2, "oscillating 模式回读不对")
    expect(out.get("nativeMethod") == "OscillatingMotor" and abs(out.get("frequencyHz") - 1.0) < 1e-9,
           "oscillating 回显参数不对：%s" % out)
    expect(md.oscillating_args is not None and abs(md.oscillating_args[0] - math.pi / 6.0) < 1e-9
           and md.oscillating_args[1] == 1.0,
           "OscillatingMotor 重写入参不对：%s" % (md.oscillating_args,))
    print("PASS set-motor-oscillating-update")

    # 线性 oscillating：mm -> m
    mgr = install_fakes()
    study = mgr.studies[0]
    linear = FakeFeature("直线往复", "AEMLinearMotor", 77)
    md = FakeMotorDef(om.LINEAR_MOTOR)
    md.MotionType = 2
    md.oscillating_args = (0.025, 0.5)
    linear._definition = md
    study.features.append(linear)
    out = om._action_set_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "直线往复",
            "displacement_mm": 30.0,
            "frequency_hz": 0.75,
        },
    )
    expect(out.get("isRotary") is False and out.get("driveMode") == "oscillating", "线性振荡识别不对：%s" % out)
    expect(md.oscillating_args is not None and abs(md.oscillating_args[0] - 0.03) < 1e-9
           and md.oscillating_args[1] == 0.75,
           "线性 OscillatingMotor 单位换算不对：%s" % (md.oscillating_args,))
    expect(out.get("displacementMm") == 30.0 and abs(out.get("displacementM") - 0.03) < 1e-9,
           "线性位移回显不对：%s" % out)
    print("PASS set-motor-linear-oscillating-update")

    # 仅改 reverse/new_name 不应要求重传位移/时间/频率
    mgr = install_fakes()
    study = mgr.studies[0]
    md = FakeMotorDef(om.ROTARY_MOTOR)
    md.MotionType = 1
    md.distance_args = (math.pi / 2.0, 0.5, 2.0)
    study.features[0]._definition = md
    out = om._action_set_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "主轴旋转",
            "reverse": False,
            "new_name": "距离马达改名",
        },
    )
    expect(out.get("fieldsChanged") == ["reverse", "name"], "仅 reverse/name 字段列表不对：%s" % out.get("fieldsChanged"))
    expect(md.distance_args == (math.pi / 2.0, 0.5, 2.0), "仅改名/反向不应重写驱动参数")
    print("PASS set-motor-reverse-name-keeps-drive")

    # 模式切换：constant -> distance -> oscillating -> constant
    mgr = install_fakes()
    study = mgr.studies[0]
    md = FakeMotorDef(om.ROTARY_MOTOR)
    study.features[0]._definition = md
    out = om._action_set_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "主轴旋转",
            "motion_mode": "distance",
            "displacement_deg": 45.0,
            "start_time": 0.0,
            "move_duration": 1.5,
        },
    )
    expect(out.get("previousDriveMode") == "constant" and out.get("driveMode") == "distance",
           "constant->distance 模式切换不对：%s" % out)
    expect(md.distance_args is not None and abs(md.distance_args[0] - math.pi / 4.0) < 1e-9,
           "constant->distance 未写入 DistanceMotor")
    out = om._action_set_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "主轴旋转",
            "motion_mode": "oscillating",
            "displacement_deg": 20.0,
            "frequency_hz": 0.25,
        },
    )
    expect(out.get("previousDriveMode") == "distance" and out.get("driveMode") == "oscillating",
           "distance->oscillating 模式切换不对")
    expect(md.oscillating_args is not None and abs(md.oscillating_args[0] - math.radians(20.0)) < 1e-9,
           "distance->oscillating 未写入 OscillatingMotor：%s" % (md.oscillating_args,))
    out = om._action_set_motor(
        object(),
        {
            "doc": "FakeMotionAsm.SLDASM",
            "study": "纹路往复运动",
            "motor_name": "主轴旋转",
            "motion_mode": "constant",
            "rpm": 30.0,
        },
    )
    expect(out.get("driveMode") == "constant" and out.get("motionType") == 0, "oscillating->constant 切换不对：%s" % out)
    expect(out.get("fieldsChanged") == ["drive", "velocity"], "切换恒速字段列表不对：%s" % out.get("fieldsChanged"))
    expect(md.constant_value is not None and abs(md.constant_value - math.pi) < 1e-9,
           "切换恒速速度不对：%s" % md.constant_value)
    print("PASS set-motor-mode-switch")

    # 守卫：旧 distance 直接写 rpm 仍拒绝，需显式 motion_mode=constant；模式参数冲突明确报错
    mgr = install_fakes()
    study = mgr.studies[0]
    md = FakeMotorDef(om.ROTARY_MOTOR)
    md.MotionType = 1
    study.features[0]._definition = md
    try:
        om._action_set_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "study": "纹路往复运动",
                "motor_name": "主轴旋转",
                "rpm": 30.0,
            },
        )
        expect(False, "distance 马达未传 motion_mode 直接写 rpm 应拒绝")
    except om.sw_com.SwError as exc:
        expect("MOTOR_MODE_UNSUPPORTED" in str(exc) and "motion_mode=constant" in str(exc),
               "distance 写 rpm 报错信息不明确：%s" % exc)
    try:
        om._action_set_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "study": "纹路往复运动",
                "motor_name": "主轴旋转",
                "motion_mode": "constant",
                "reverse": True,
            },
        )
        expect(False, "切换 constant 未给速度应报错")
    except om.sw_com.SwError as exc:
        expect("rpm" in str(exc) or "velocity" in str(exc), "切换 constant 缺速度报错不明确：%s" % exc)
    try:
        om._action_set_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "study": "纹路往复运动",
                "motor_name": "主轴旋转",
                "motion_mode": "distance",
                "displacement_deg": 45.0,
                "start_time": 0.0,
                "move_duration": 1.0,
                "frequency_hz": 0.5,
            },
        )
        expect(False, "distance 混传 frequency 应报错")
    except om.sw_com.SwError as exc:
        expect("frequency" in str(exc), "distance 混传 frequency 报错不明确：%s" % exc)
    try:
        om._action_set_motor(
            object(),
            {
                "doc": "FakeMotionAsm.SLDASM",
                "study": "纹路往复运动",
                "motor_name": "主轴旋转",
                "motion_mode": "interpolated",
                "profile_points": [[0, 0], [1, 10]],
            },
        )
        expect(False, "set_motor 切换到 interpolated 应报错")
    except om.sw_com.SwError as exc:
        expect("interpolated" in str(exc), "interpolated 报错不明确：%s" % exc)
    print("PASS set-motor-guards")


def main():
    tests = [
        test_profile_points_linear_motor,
        test_profile_csv_linear_motor,
        test_constant_linear_motor_unchanged,
        test_profile_points_rotary_motor_deg,
        test_profile_csv_rotary_motor_rad,
        test_constant_rotary_motor_unchanged,
        test_export_avi_false_reports_without_raising,
        test_create_feature_null_but_inserted_feature_is_adopted,
        test_create_feature_null_renamed_study_reveals_ghost_feature,
        test_create_feature_null_without_feature_still_fails,
        test_results_multi_components,
        test_validate_multi_and_inactive_activation,
        test_list_activates_inactive_and_restores,
        test_list_ensures_motion_addin_and_retries_zero_counts,
        test_set_config_rename,
        test_set_motor_reverse_rpm_and_rename,
        test_results_rotation_vector_signed,
        test_select_one_fallback_component_select,
        test_build_profiles_generic_segments,
        test_capture_helpers_and_export_video_reuse_frames,
        test_set_config_motion_analysis_skips_frame_rate,
        test_find_ffmpeg_config_and_signed_translation,
        test_linear_motor_high_face_direction_hint_and_offline_guard,
        test_distance_and_oscillating_motors,
        test_set_motor_extended_drives,
    ]
    for test in tests:
        test()
    print("ALL PASS: motion profile/sync offline regression")
    return 0


if __name__ == "__main__":
    sys.exit(main())
