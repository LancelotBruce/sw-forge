# -*- coding: utf-8 -*-
"""离线回归：motion 插值线性马达 / 多组件采样 / 多组件校验 / 非激活算例列表。

不连 SolidWorks、不连桥，用内存替身验证 ops_motion.py 的通用能力：
  1. linear_motor 支持 profile_points / profile_csv 走 InterpolatedMotor+LoadSplineData，
     回读 GetInterpolatedValue 与 SplineData，回包含 driveMode/profilePointCount/建议时长；
  2. linear_motor 原有恒速路径不受影响；
  3. results 支持 all_components / components，一次采样多组件并区分运动/静止；
  4. validate 支持 moving_components / stationary_components，并自动激活目标算例后读马达；
  5. list 对非活动算例临时激活读取特征并恢复原活动算例，避免重开后误报 0 马达；
  6. set_config 支持 new_name 改名并回读校验。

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


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeTransform:
    def __init__(self, angle_deg=0.0, x_mm=0.0, y_mm=0.0, z_mm=0.0):
        rad = math.radians(angle_deg)
        c, s = math.cos(rad), math.sin(rad)
        self.ArrayData = [
            c, -s, 0.0,
            s, c, 0.0,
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
    def __init__(self, name, type_name="AEMLinearMotor", type_id=77):
        self.Name = name
        self._type_name = type_name
        self._type_id = type_id

    def GetTypeName2(self):
        return self._type_name

    def GetType(self):
        return self._type_id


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
    def __init__(self):
        self.DirectionReference = None
        self.RelativeComponent = None
        self.Location = None
        self.LoadReferences = None
        self.ReverseDirection = False
        self.Velocity = 0.0
        self.MotorType = 77
        self.MotionType = 0
        self.DriveType = 0
        self.constant_value = None
        self.interpolated_args = None
        self.loaded_points = None
        self.spline_path = None

    def ConstantSpeedMotor(self, value):
        self.constant_value = float(value)
        self.Velocity = float(value)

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
        self.Name = name
        self.StudyType = 1
        self.PlayMode = 1
        self.duration = float(duration)
        self.time = 0.0
        self.playing = False
        self.features = []
        self.props = FakeProps()
        self.results = FakeResults(False)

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
        expect(int(def_type) == om.LINEAR_MOTOR, "测试只覆盖线性马达定义")
        return FakeMotorDef()

    def CreateFeature(self, md):
        name = getattr(md, "_name_input", None) or ("线性马达%d" % (len(self.features) + 1))
        feature = FakeFeature(name, "AEMLinearMotor", 77)
        self.features.append(feature)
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


def main():
    tests = [
        test_profile_points_linear_motor,
        test_profile_csv_linear_motor,
        test_constant_linear_motor_unchanged,
        test_results_multi_components,
        test_validate_multi_and_inactive_activation,
        test_list_activates_inactive_and_restores,
        test_set_config_rename,
    ]
    for test in tests:
        test()
    print("ALL PASS: motion profile/sync offline regression")
    return 0


if __name__ == "__main__":
    sys.exit(main())
