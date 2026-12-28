# -*- coding: utf-8 -*-
"""P0/P1 装配后置校验离线回归（不需要 SolidWorks）。

覆盖：
  - _mate_postcheck：成功、已满足却跳解、非目标移动、固定目标移动、类型/数量错误
  - _list_mates：跨组件去重
  - _mate_count：doc.GetMates 不可见时回退到逐组件 GetMates
  - _plane_relation：平行/距离计算

用法：
    D:\\Python\\python.exe scripts\\regression_assembly_postcheck_p0.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import forge_server  # noqa: F401  # 安装 sw_forge_runtime 别名
import ops_assembly  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeComp:
    def __init__(self, name):
        self.Name2 = name
        self.IsSuppressed = False
        self.mates = []

    def GetMates(self):
        return list(self.mates)


class FakeEnt:
    def __init__(self, comp_name):
        self.ReferenceComponent = FakeComp(comp_name) if comp_name else None
        self.Reference = None


class FakeSpecific:
    def __init__(self, comp_names):
        self._names = list(comp_names)

    def GetMateEntityCount(self):
        return len(self._names)

    def MateEntity(self, idx):
        return FakeEnt(self._names[idx])


class FakeMate:
    def __init__(self, type_name="MateDistance", name="距离1", comp_names=("A-1", "B-1")):
        self.Name = name
        self._type = type_name
        self._specific = FakeSpecific(comp_names)

    def GetTypeName2(self):
        return self._type

    def GetSpecificFeature2(self):
        return self._specific

    def IsSuppressed(self):
        return False


class FakeDoc:
    def __init__(self, comps):
        self._comps = comps

    def GetComponents(self, top_only=True):
        return list(self._comps)

    def GetMates(self):
        raise sw_com.SwError("COM_ERROR：GetMates 在本机不可见")


def _data(angle_deg=0.0, tx_mm=0.0):
    rot = ops_assembly._rot_axis_matrix((0.0, 0.0, 1.0), angle_deg)
    flat = [float(rot[i][j]) for i in range(3) for j in range(3)]
    flat += [float(tx_mm) / 1000.0, 0.0, 0.0]
    return flat + [1.0, 0.0, 0.0, 0.0]


def _pose(name, data, fixed=False):
    return {"name": name, "values": data, "fixed": fixed}


def _chosen():
    return [(FakeComp("A-1"), ("plane", "right")), (FakeComp("B-1"), ("plane", "right"))]


def _postcheck(mtype="distance", before=None, after=None, mate=None, mates_before=1,
               mates_after=2, distance_mm=15.0, chosen=None):
    chosen = chosen or _chosen()
    before = before or [_pose("A-1", _data(), True), _pose("B-1", _data(tx_mm=20.0))]
    after = after or [_pose("A-1", _data(), True), _pose("B-1", _data(tx_mm=15.0))]
    mate = mate or FakeMate()
    return ops_assembly._mate_postcheck(
        mtype, chosen, ["right", "right"], before, after, mate,
        mates_before, mates_after, distance_mm,
    )


def _codes(result):
    return {item.get("code") for item in (result.get("issues") or [])}


def test_postcheck_success():
    r = _postcheck()
    expect(r["ok"] is True, "正常 20→15mm 应收敛通过：%s" % r)
    expect(abs(r["geometry"]["after"]["distanceMm"] - 15.0) < 1e-3,
           "配合后距离应约 15mm：%s" % r["geometry"])
    expect(r["mateEntitiesReadable"] is True, "实体回读应可读")
    expect([e["component"] for e in r["mateEntities"]] == ["A-1", "B-1"],
           "实体组件名不对：%s" % r["mateEntities"])


def test_postcheck_already_satisfied_jump():
    # 配合前已满足 15mm、平面平行；求解器把 B 转了 0.3°（未平移）=> 不平行 + 已满足却跳解
    before = [_pose("A-1", _data(), True), _pose("B-1", _data(tx_mm=15.0))]
    after = [_pose("A-1", _data(), True), _pose("B-1", _data(angle_deg=0.3, tx_mm=15.0))]
    r = _postcheck(before=before, after=after)
    expect(r["ok"] is False, "旋转 0.3° 应判失败：%s" % r)
    expect({"MATE_PLANES_NOT_PARALLEL", "MATE_ALREADY_SATISFIED_BUT_JUMPED"} <= _codes(r),
           "应同时报不平行与跳解：%s" % _codes(r))


def test_postcheck_non_target_moved():
    before = [_pose("A-1", _data(), True), _pose("B-1", _data(tx_mm=20.0)),
              _pose("C-1", _data(tx_mm=5.0))]
    after = [_pose("A-1", _data(), True), _pose("B-1", _data(tx_mm=15.0)),
             _pose("C-1", _data(tx_mm=5.2))]
    r = _postcheck(before=before, after=after)
    expect("MATE_NON_TARGET_MOVED" in _codes(r), "非目标件移动应报 MATE_NON_TARGET_MOVED：%s" % r)


def test_postcheck_fixed_target_moved():
    before = [_pose("A-1", _data(), True), _pose("B-1", _data(tx_mm=20.0))]
    after = [_pose("A-1", _data(tx_mm=-0.1), True), _pose("B-1", _data(tx_mm=15.0))]
    r = _postcheck(before=before, after=after)
    expect("MATE_FIXED_MOVED" in _codes(r), "固定件移动应报 MATE_FIXED_MOVED：%s" % r)


def test_postcheck_type_and_count():
    r = _postcheck(mate=FakeMate(type_name="MateAngle"))
    expect("MATE_TYPE" in _codes(r), "类型不符应报 MATE_TYPE：%s" % _codes(r))
    r = _postcheck(mates_before=1, mates_after=3)
    expect("MATE_COUNT" in _codes(r), "配合数未 +1 应报 MATE_COUNT：%s" % _codes(r))


def test_postcheck_entities_mismatch():
    r = _postcheck(mate=FakeMate(comp_names=("A-1", "C-1")))
    codes = _codes(r)
    expect("MATE_ENTITIES" in codes and "MATE_ENTITIES_EXTRA" in codes,
           "实体引用缺目标/多非目标应报错：%s" % codes)


def test_list_mates_dedupe():
    shared = FakeMate(name="距离1", comp_names=("A-1", "B-1"))
    extra = FakeMate(type_name="MateCoincident", name="重合1", comp_names=("B-1", "C-1"))
    ca, cb = FakeComp("A-1"), FakeComp("B-1")
    ca.mates = [shared]
    cb.mates = [shared, extra]
    rows, errors = ops_assembly._list_mates(FakeDoc([ca, cb]), [ca, cb])
    expect(not errors, "不应有读取错误：%s" % errors)
    expect([r["name"] for r in rows] == ["距离1", "重合1"],
           "跨组件应去重且保序：%s" % [r["name"] for r in rows])
    expect(rows[0]["type"] == "distance" and rows[1]["type"] == "coincident",
           "配合类型归一错误：%s" % rows)


def test_mate_count_fallback():
    m1 = FakeMate(name="距离1", comp_names=("A-1", "B-1"))
    m2 = FakeMate(type_name="MateCoincident", name="重合1", comp_names=("A-1", "B-1"))
    ca, cb = FakeComp("A-1"), FakeComp("B-1")
    ca.mates = [m1]
    cb.mates = [m1, m2]
    doc = FakeDoc([ca, cb])
    expect(ops_assembly._mate_count(doc) == 2,
           "doc.GetMates 不可见时应回退逐组件去重计数为 2")


def test_plane_relation():
    rel = ops_assembly._plane_relation(_data(tx_mm=15.0), "right", _data(), "right")
    expect(abs(rel["parallelDeg"]) < 1e-6, "平行度应 0：%s" % rel)
    expect(abs(rel["distanceMm"] - 15.0) < 1e-3, "距离应 15mm：%s" % rel)
    rel_tilt = ops_assembly._plane_relation(_data(angle_deg=0.3, tx_mm=15.0), "right", _data(), "right")
    expect(abs(rel_tilt["parallelDeg"] - 0.3) < 1e-3, "0.3° 倾斜应可读出：%s" % rel_tilt)


def main():
    tests = [
        test_postcheck_success,
        test_postcheck_already_satisfied_jump,
        test_postcheck_non_target_moved,
        test_postcheck_fixed_target_moved,
        test_postcheck_type_and_count,
        test_postcheck_entities_mismatch,
        test_list_mates_dedupe,
        test_mate_count_fallback,
        test_plane_relation,
    ]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS regression_assembly_postcheck_p0 (%d tests)" % len(tests))


if __name__ == "__main__":
    main()