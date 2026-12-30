# -*- coding: utf-8 -*-
"""阶段 4 离线回归：dev_close/close 文案 + HT150 材料别名（不连 SolidWorks）。

覆盖：
  - dev_close 传 save/force 等 close 参数：BAD_REQUEST 文案给可直接复制的 close 写法；
  - close 拒 discard 文案说明 dev_close 没有 save 参数；脏文档未传 save 报 SAVE_REQUIRED 并给示例；
  - material {name:"HT150"} 自动映射 DIN `0.6015 (EN-GJL-150)` 并切换库、回 aliasApplied；
  - material {name:"HT-150"}/{name:"EN-GJL-150"} 同样命中；显式 DIN 库也命中；
  - material {name:"HT150", database:<默认库>} 不改写用户指定的库，按原路径报 MATERIAL_NOT_IN_DB；
  - materials {requested:"HT150"} 回 alias 提示。

运行：
  python scripts/regression_stage4_close_material.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "packages/core/py", ROOT / "packages/feature/py"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import forge_server  # noqa: F401,E402
import ops_dev  # noqa: E402
import ops_document  # noqa: E402
import ops_props  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeCfg:
    Name = "默认"


class FakeCfgMgr:
    ActiveConfiguration = FakeCfg()


class FakeMaterialDoc:
    def __init__(self, name="", material_id="", apply=True):
        self.MaterialUserName = name
        self.MaterialIdName = material_id
        self.ConfigurationManager = FakeCfgMgr()
        self._apply = apply
        self.calls = []

    def GetTitle(self):
        return "测试_材料别名.SLDPRT"

    def SetMaterialPropertyName2(self, config, db, material):
        self.calls.append((config, db, material))
        if not self._apply:
            return False
        self.MaterialUserName = material
        self.MaterialIdName = "%s|%s|1" % (os.path.basename(db), material)
        return True


def test_dev_close_save_wording():
    err = None
    try:
        ops_dev.dev_close({"doc": "壳体_v5", "save": False})
    except sw_com.SwError as exc:
        err = exc
    text = str(err)
    expect(err is not None and text.startswith("BAD_REQUEST"), text)
    for s in ("没有 save 参数", 'close {doc:"壳体_v5", save:true}',
              'close {doc:"壳体_v5", save:false}', 'dev_close {doc:"壳体_v5", delete:true}'):
        expect(s in text, "dev_close 文案缺少 %r: %s" % (s, text))

    err2 = None
    try:
        ops_dev.dev_close({"doc": "壳体_v5", "force": True})
    except sw_com.SwError as exc:
        err2 = exc
    text2 = str(err2)
    expect(err2 is not None and text2.startswith("BAD_REQUEST") and "force" in text2
           and "close {doc:\"壳体_v5\"" in text2, text2)


def test_close_wording():
    err = None
    try:
        ops_document.close({"doc": "壳体_v5", "discard": True})
    except sw_com.SwError as exc:
        err = exc
    text = str(err)
    expect(err is not None and text.startswith("BAD_REQUEST"), text)
    expect("dev_close" in text and "没有 save 参数" in text
           and 'close {doc:"标题", save:false}' in text, text)

    # 脏文档未传 save -> SAVE_REQUIRED 带具体示例
    saved = {}
    for mod, mp in {
        ops_document: {"_sw": lambda args: object(), "_own_refresh": lambda sw: None},
        sw_com: {
            "open_documents": lambda sw: [FakeMaterialDoc()],
            "doc_title": lambda doc: "壳体_v5",
            "doc_path": lambda doc: "E:/tmp/壳体_v5.SLDPRT",
            "is_dirty": lambda doc: True,
            "sw_memory_mb": lambda: 100.0,
        },
    }.items():
        saved[mod] = {k: getattr(mod, k) for k in mp}
        for k, v in mp.items():
            setattr(mod, k, v)
    saved_mine = ops_document._own_mine
    ops_document._own_mine = lambda sw, doc: True
    try:
        err2 = None
        try:
            ops_document.close({"doc": "壳体_v5"})
        except sw_com.SwError as exc:
            err2 = exc
    finally:
        ops_document._own_mine = saved_mine
        for mod, mp in saved.items():
            for k, v in mp.items():
                setattr(mod, k, v)
    text2 = str(err2)
    expect(err2 is not None and text2.startswith("SAVE_REQUIRED"), text2)
    for s in ('close {doc:"壳体_v5", save:true}', 'close {doc:"壳体_v5", save:false}',
              'dev_close {doc:"壳体_v5", delete:true}', "没有 save 参数"):
        expect(s in text2, "SAVE_REQUIRED 文案缺少 %r: %s" % (s, text2))


class _AliasHarness:
    def __init__(self, doc):
        self.doc = doc
        self.saved = {}

    def __enter__(self):
        default_db = "D:/SW/lang/english/sldmaterials/solidworks materials.sldmat"
        din_db = "D:/SW/lang/english/sldmaterials/SolidWorks DIN Materials.sldmat"
        self.paths = {"": default_db, "solidworks materials.sldmat": default_db,
                      "SolidWorks DIN Materials": din_db, "SolidWorks DIN Materials.sldmat": din_db}
        self.names = {
            default_db: ["AISI 1045 Steel, cold drawn", "Gray Iron"],
            din_db: ["0.6015 (EN-GJL-150)"],
        }
        def resolve(db=""):
            return self.paths.get(str(db or "").strip(), "")
        def parse(path):
            return list(self.names.get(path, []))
        self.saved = {
            "ops_sw": ops_props._sw, "ops_target": ops_props._target_doc,
            "resolve": sw_com.resolve_material_db_path, "parse": sw_com.parse_material_names,
            "find_dbs": sw_com.find_material_databases,
            "find_across": sw_com.find_material_across_databases,
            "suggest": sw_com.suggest_material_names,
        }
        ops_props._sw = lambda args: None
        ops_props._target_doc = lambda sw, args: self.doc
        sw_com.resolve_material_db_path = resolve
        sw_com.parse_material_names = parse
        sw_com.find_material_databases = lambda: [default_db, din_db]
        sw_com.find_material_across_databases = lambda material, exclude_path="", limit=8: [
            {"database": "SolidWorks DIN Materials.sldmat", "path": din_db,
             "name": "0.6015 (EN-GJL-150)", "score": 0.8, "reason": "test"}
        ]
        sw_com.suggest_material_names = lambda q, names, limit=4: []
        return self

    def __exit__(self, *exc):
        ops_props._sw = self.saved["ops_sw"]
        ops_props._target_doc = self.saved["ops_target"]
        sw_com.resolve_material_db_path = self.saved["resolve"]
        sw_com.parse_material_names = self.saved["parse"]
        sw_com.find_material_databases = self.saved["find_dbs"]
        sw_com.find_material_across_databases = self.saved["find_across"]
        sw_com.suggest_material_names = self.saved["suggest"]


def test_ht150_alias_auto_maps_to_din():
    for alias_name in ("HT150", "HT-150", "EN-GJL-150", "0.6015"):
        doc = FakeMaterialDoc()
        with _AliasHarness(doc):
            out = ops_props.material({"name": alias_name})
        expect(out.get("applied") is True and out.get("changed") is True, (alias_name, out))
        expect(out.get("after") == "0.6015 (EN-GJL-150)", (alias_name, out))
        expect(out.get("requested") == alias_name, (alias_name, out))
        aa = out.get("aliasApplied") or {}
        expect(aa.get("mappedTo") == "0.6015 (EN-GJL-150)"
               and aa.get("database") == "SolidWorks DIN Materials"
               and "HT150" in aa.get("reason", ""), (alias_name, aa))
        expect(doc.calls and doc.calls[-1][1] == "SolidWorks DIN Materials"
               and doc.calls[-1][2] == "0.6015 (EN-GJL-150)", (alias_name, doc.calls))


def test_ht150_alias_with_explicit_din_database():
    doc = FakeMaterialDoc()
    with _AliasHarness(doc):
        out = ops_props.material({"name": "HT150", "database": "SolidWorks DIN Materials"})
    expect(out.get("applied") is True and out.get("after") == "0.6015 (EN-GJL-150)", out)
    expect(out.get("aliasApplied", {}).get("mappedTo") == "0.6015 (EN-GJL-150)", out)


def test_ht150_wrong_explicit_database_not_rewritten():
    doc = FakeMaterialDoc(apply=False)
    with _AliasHarness(doc):
        err = None
        try:
            ops_props.material({"name": "HT150", "database": "solidworks materials.sldmat"})
        except sw_com.SwError as exc:
            err = exc
    expect(err is not None and str(err).startswith("MATERIAL_NOT_IN_DB"), str(err))
    data = getattr(err, "data", {}) or {}
    expect(data.get("requested") == "HT150" and data.get("database") == "solidworks materials.sldmat", data)
    expect(doc.calls and all(c[2] == "HT150" for c in doc.calls), doc.calls)


def test_materials_reports_ht150_alias_hint():
    doc = FakeMaterialDoc()
    with _AliasHarness(doc):
        out = ops_props.materials({"requested": "HT150"})
    alias = out.get("alias") or {}
    expect(alias.get("mappedTo") == "0.6015 (EN-GJL-150)", out)
    expect(alias.get("database") == "SolidWorks DIN Materials", alias)
    expect("HT150" in alias.get("reason", ""), alias)
    expect(out.get("nameInDb") is False and out.get("otherDatabaseSuggestions"), out)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_stage4_close_material")
