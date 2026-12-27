# -*- coding: utf-8 -*-
"""material/materials 失败透传 + 材料库自动解析 + plane 偏移自检离线回归。

不连 SolidWorks：
  - material 静默失败（SetMaterialPropertyName2 返回 False 或未改变）必须抛
    MATERIAL_NOT_IN_DB / MATERIAL_NOT_APPLIED，不能返回 ok:true；错误 data 带库内
    候选/可读诊断；
  - 材料名确实生效时正常返回 applied/changed；已是指定材料时 alreadySet=true；
  - 默认相对库名通过 SolidWorks 安装目录自动解析成真实 .sldmat；
  - materials 自动解析默认库并给 nameInDb/suggestions/availableDatabases；
  - plane_offset_problem 检测偏移前后原点沿法向位移是否为 0/不符；
  - ref_plane 检测到偏移不符必须回滚新建基准面并报 REF_PLANE_OFFSET_MISMATCH。

运行：
  D:\\Python\\python.exe scripts/regression_material_plane_guards.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("packages/core/py", "packages/feature/py"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._sw = lambda *a, **k: None
    rt._target_doc = lambda *a, **k: None
    rt._abs_path = lambda p: p
    rt._extension_save_as = lambda *a, **k: None
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import sw_com  # noqa: E402
import sw_datum  # noqa: E402
import sw_read  # noqa: E402
import ops_props  # noqa: E402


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


class FakeCfg:
    def __init__(self):
        self.Name = "默认"


class FakeCfgMgr:
    def __init__(self):
        self.ActiveConfiguration = FakeCfg()


_UNSET = object()


class FakeMaterialDoc:
    def __init__(self, name="", material_id="", apply=False, return_value=_UNSET):
        self.MaterialUserName = name
        self.MaterialIdName = material_id
        self.ConfigurationManager = FakeCfgMgr()
        self._apply = apply
        self._return_value = return_value

    def GetTitle(self):
        return "fake.SLDPRT"

    def SetMaterialPropertyName2(self, config, db, material):
        if self._apply:
            self.MaterialUserName = material
            self.MaterialIdName = "%s|%s|1" % (os.path.basename(db), material)
            return True if self._return_value is _UNSET else self._return_value
        if self._return_value is not _UNSET:
            return self._return_value
        return False


def make_sldmat(path, names):
    entries = "".join('<material name="%s"/>' % n for n in names)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="utf-8"?>'
                 "<swmaterial><materials>%s</materials></swmaterial>" % entries)


def test_material_silent_failure_raises_with_diagnostics():
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "test materials.sldmat")
        make_sldmat(db, ["AISI 1045 Steel, cold drawn", "0.6015 (EN-GJL-150)"])
        doc = FakeMaterialDoc()
        old_sw, old_target = ops_props._sw, ops_props._target_doc
        ops_props._sw = lambda args: None
        ops_props._target_doc = lambda sw, args: doc
        try:
            exc = expect_raises(
                lambda: ops_props.material({"name": "HT150", "database": db}),
                "MATERIAL_NOT_IN_DB")
            data = getattr(exc, "data", {}) or {}
            expect(data.get("changed") is False, "data.changed 应为 false")
            expect(data.get("applied") is False, "data.applied 应为 false")
            expect(data.get("nameInDb") is False, "data.nameInDb 应为 false")
            expect("库内 2 项" in str(exc), "错误应带库内材料数")
            expect(data.get("suggestions"), "data 应带相近候选")
        finally:
            ops_props._sw, ops_props._target_doc = old_sw, old_target


def test_material_applied_and_already_set():
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "test materials.sldmat")
        make_sldmat(db, ["AISI 1045 Steel, cold drawn"])
        old_sw, old_target = ops_props._sw, ops_props._target_doc
        ops_props._sw = lambda args: None
        try:
            doc = FakeMaterialDoc(apply=True)
            ops_props._target_doc = lambda sw, args: doc
            out = ops_props.material({
                "name": "AISI 1045 Steel, cold drawn", "database": db})
            expect(out.get("applied") is True and out.get("changed") is True,
                   "材料实际写入应 applied=true/changed=true")
            expect(out.get("databasePath") == os.path.abspath(db),
                   "databasePath 应回真实路径")

            # SW 的 SetMaterialPropertyName2 是 void 方法，成功也可能返回 None；
            # 只要写后回读变了，就必须判 applied=true，不能误报失败。
            void_doc = FakeMaterialDoc(apply=True, return_value=None)
            ops_props._target_doc = lambda sw, args: void_doc
            out_void = ops_props.material({
                "name": "AISI 1045 Steel, cold drawn", "database": db})
            expect(out_void.get("applied") is True
                   and out_void.get("changed") is True,
                   "apiReturn=None 但回读已变应 applied=true/changed=true")

            same = FakeMaterialDoc(
                name="AISI 1045 Steel, cold drawn",
                material_id="|AISI 1045 Steel, cold drawn|1",
                return_value=True)
            ops_props._target_doc = lambda sw, args: same
            out2 = ops_props.material({
                "name": "AISI 1045 Steel, cold drawn", "database": db})
            expect(out2.get("changed") is False and out2.get("alreadySet") is True,
                   "已是目标材料时应 alreadySet=true 且不报失败")
        finally:
            ops_props._sw, ops_props._target_doc = old_sw, old_target


def test_material_db_auto_resolve_and_materials_diag():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        exe_dir = root / "SOLIDWORKS"
        lang_dir = exe_dir / "lang" / "english" / "sldmaterials"
        lang_dir.mkdir(parents=True)
        make_sldmat(lang_dir / "solidworks materials.sldmat",
                    ["AISI 1045 Steel, cold drawn", "Gray Iron"])
        make_sldmat(lang_dir / "SolidWorks DIN Materials.sldmat",
                    ["0.6015 (EN-GJL-150)"])
        make_sldmat(lang_dir / "other.sldmat", ["Only Other"])
        old_find = sw_read._find_sw_exe
        old_pd = os.environ.get("ProgramData")
        sw_read._find_sw_exe = lambda: str(exe_dir / "SLDWORKS.exe")
        os.environ["ProgramData"] = str(root / "empty_programdata")
        try:
            dbs = sw_read.find_material_databases()
            expect(any(p.endswith("solidworks materials.sldmat") for p in dbs),
                   "应扫描到安装目录 lang/*/sldmaterials 下的库，实际=%r" % dbs)
            expect(dbs[0].endswith("solidworks materials.sldmat"),
                   "英文默认库应排最前，实际=%r" % dbs[:2])
            resolved = sw_read.resolve_material_db_path("solidworks materials.sldmat")
            expect(resolved and resolved.endswith("solidworks materials.sldmat"),
                   "相对默认库名应解析到真实路径，实际=%r" % resolved)
            stem_resolved = sw_read.resolve_material_db_path("SolidWorks DIN Materials")
            expect(stem_resolved and stem_resolved.endswith("SolidWorks DIN Materials.sldmat"),
                   "不带扩展名的库名也应解析到真实路径，实际=%r" % stem_resolved)
            expect(sw_read.resolve_material_db_path("missing.sldmat") == "",
                   "不存在库名应回空串")

            doc = FakeMaterialDoc()
            old_sw, old_target = ops_props._sw, ops_props._target_doc
            ops_props._sw = lambda args: None
            ops_props._target_doc = lambda sw, args: doc
            try:
                out = ops_props.materials({"requested": "HT150"})
                expect(out.get("databasePath", "").endswith(
                    "solidworks materials.sldmat"),
                    "materials 应自动解析默认库，实际=%r" % out.get("databasePath"))
                expect(out.get("materialCount") == 2,
                       "应解析出 2 条材料，实际=%r" % out.get("materialCount"))
                expect(out.get("nameInDb") is False, "HT150 不在测试库，nameInDb=false")
                others = out.get("otherDatabaseSuggestions") or []
                expect(any("EN-GJL-150" in str(o.get("name")) for o in others),
                       "应跨库给出 DIN 的 EN-GJL-150 候选，实际=%r" % others)
                expect(out.get("availableDatabases"),
                       "应列出 availableDatabases")
            finally:
                ops_props._sw, ops_props._target_doc = old_sw, old_target
        finally:
            sw_read._find_sw_exe = old_find
            if old_pd is None:
                os.environ.pop("ProgramData", None)
            else:
                os.environ["ProgramData"] = old_pd


def test_plane_offset_problem_pure():
    base = {"origin_mm": [0.0, 0.0, 0.0], "n": [1.0, 0.0, 0.0]}
    good = {"origin_mm": [-40.0, 0.0, 0.0], "n": [-1.0, 0.0, 0.0]}
    expect(sw_datum.plane_offset_problem(base, good, 40.0) is None,
           "原点沿法向移动 40mm 应通过")
    zero = {"origin_mm": [0.0, 0.0, 0.0], "n": [-1.0, 0.0, 0.0]}
    issue = sw_datum.plane_offset_problem(base, zero, 40.0)
    expect(issue and issue["actualAbsMm"] == 0.0 and issue["expectedAbsMm"] == 40.0,
           "原点未动应报偏移不符，实际=%r" % (issue,))
    wrong = {"origin_mm": [-12.0, 0.0, 0.0], "n": [-1.0, 0.0, 0.0]}
    issue2 = sw_datum.plane_offset_problem(base, wrong, 40.0)
    expect(issue2 and issue2["deltaMm"] == 28.0,
           "偏移 12 vs 请求 40 应报 delta=28，实际=%r" % (issue2,))
    expect(sw_datum.plane_offset_problem(None, good, 40.0) is None,
           "缺 base 坐标不能乱判失败")


class FakeRefFeat:
    Name = "基准面9"

    def GetTypeName2(self):
        return "RefPlane"


class FakeRefFm:
    def __init__(self):
        self.feat = FakeRefFeat()

    def InsertRefPlane(self, *args):
        return self.feat


class FakeRefDoc:
    def __init__(self):
        self.FeatureManager = FakeRefFm()


def test_ref_plane_mismatch_rolls_back():
    doc = FakeRefDoc()
    base_feat = object()
    new_feat = doc.FeatureManager.feat
    axes_map = {
        id(base_feat): {"origin_mm": [0.0, 0.0, 0.0],
                        "u": [0, 1, 0], "v": [0, 0, 1], "n": [1, 0, 0]},
        id(new_feat): {"origin_mm": [0.0, 0.0, 0.0],
                       "u": [0, 1, 0], "v": [0, 0, -1], "n": [-1, 0, 0]},
    }
    rolled = []
    cleared = []
    saved = {
        "_require_part": sw_datum._require_part,
        "_pick_plane": sw_datum._pick_plane,
        "select_plane": sw_datum.select_plane,
        "_clear_selection": sw_datum._clear_selection,
        "ref_plane_axes": sw_datum.ref_plane_axes,
        "rollback": sw_datum.rollback,
    }
    sw_datum._require_part = lambda *a, **k: None
    sw_datum._pick_plane = lambda d, on: ("前视基准面", base_feat)
    sw_datum.select_plane = lambda *a, **k: True
    sw_datum._clear_selection = lambda d: cleared.append(d)
    sw_datum.ref_plane_axes = lambda feat: axes_map.get(id(feat))
    sw_datum.rollback = lambda d, names: rolled.append(list(names))
    try:
        exc = expect_raises(
            lambda: sw_datum.ref_plane(doc, on="front", distance_mm=40.0, flip=True),
            "REF_PLANE_OFFSET_MISMATCH")
        expect(rolled == [["基准面9"]], "应回滚删除新建基准面，实际=%r" % rolled)
        data = getattr(exc, "data", {}) or {}
        expect(data.get("rolledBack") == "基准面9", "data 应标明已回滚的基准面")
        expect(data.get("actualAbsMm") == 0.0 and data.get("expectedAbsMm") == 40.0,
               "data 应带实测/请求距离，实际=%r" % data)
        expect("through_mm" in str(exc), "错误应提示改用 through_mm 路线")
    finally:
        for k, v in saved.items():
            setattr(sw_datum, k, v)


def main():
    test_material_silent_failure_raises_with_diagnostics()
    test_material_applied_and_already_set()
    test_material_db_auto_resolve_and_materials_diag()
    test_plane_offset_problem_pure()
    test_ref_plane_mismatch_rolls_back()
    print("PASS regression_material_plane_guards: material 静态失败透传 / "
          "默认库自动解析 / plane 偏移自检与回滚")


if __name__ == "__main__":
    main()