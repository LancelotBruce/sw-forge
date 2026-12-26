# -*- coding: utf-8 -*-
"""P3 离线回归：BOM 语义补全（mode/top+parts、过滤、自定义属性、CSV 导出）。

运行：
  python scripts/regression_bom_p3.py
"""

import csv
import io
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import sw_com  # noqa: E402
import ops_assembly  # noqa: E402


class FakeCpm:
    def __init__(self, props):
        self.props = props or {}

    def list(self):
        return [
            {"name": name, "type": 30, "value": entry["value"]}
            for name, entry in self.props.items()
        ]

    def get(self, name, use_cached=False):
        entry = self.props[name]
        return {
            "code": 2,
            "found": True,
            "value": entry["value"],
            "resolved": entry.get("resolved", entry["value"]),
            "wasResolved": False,
            "linkTo": False,
        }


class FakeModel:
    def __init__(self, global_props=None, config_props=None):
        self.managers = {"": FakeCpm(global_props or {})}
        for cfg, props in (config_props or {}).items():
            self.managers[cfg] = FakeCpm(props)


class FakeComp:
    def __init__(self, name, path="", config="", fixed=False, suppressed=False,
                 excluded=False, envelope=False, model=None, children=None):
        self.Name2 = name
        self.GetPathName = path
        self.ReferencedConfiguration = config
        self.IsFixed = fixed
        self.IsSuppressed = suppressed
        self.ExcludeFromBOM = excluded
        self.IsEnvelope = envelope
        self.GetModelDoc2 = model
        self._children = list(children or [])

    def GetChildren(self):
        return list(self._children)


class FakeDoc:
    def __init__(self, title, comps, doc_type=2):
        self.title = title
        self.comps = list(comps)
        self.doc_type = doc_type

    def GetType(self):
        return self.doc_type

    def GetComponents(self, top_only=True):
        return list(self.comps)


class FakeSw:
    pass


def expect_error(code, fn):
    try:
        fn()
    except sw_com.SwError as exc:
        assert str(exc).startswith(code), (code, str(exc))
        return str(exc)
    raise AssertionError("expected SwError %s" % code)


def build_fixture():
    bolt_model = FakeModel(
        global_props={
            "PartNumber": {"value": "B-001"},
            "Material": {"value": "Steel"},
            "Note": {"value": "global"},
            "EmptyGlobal": {"value": ""},
        },
        config_props={
            "M6": {
                "Material": {"value": "Stainless"},
                "Description": {"value": 'M6 bolt, "compact"'},
                "Formula": {"value": '"SW-BOM"', "resolved": "M6x20"},
            },
            "M8": {
                "Material": {"value": "Titanium"},
                "Description": {"value": ""},
            },
        },
    )
    nut_model = FakeModel(global_props={"PartNumber": {"value": "N-1"}, "Material": {"value": "Copper"}})
    washer_model = FakeModel(global_props={"PartNumber": {"value": "W-1"}})

    nested_washer = FakeComp(
        "Washer-1", r"C:\data\washer.SLDPRT", "Default", model=washer_model
    )
    subsub = FakeComp(
        "SubSub-1", r"C:\data\subsub.SLDASM", "Default",
        children=[nested_washer],
    )
    nut = FakeComp("Nut-1", r"C:\data\nut.SLDPRT", "Default", model=nut_model)
    sub_children = [
        nut,
        FakeComp("Supp-1", r"C:\data\supp.SLDPRT", "Default", suppressed=True),
        FakeComp("Env-1", r"C:\data\env.SLDPRT", "Default", envelope=True),
        FakeComp("Excl-1", r"C:\data\excl.SLDPRT", "Default", excluded=True),
        subsub,
    ]
    sub = FakeComp("Sub-1", r"C:\data\sub.SLDASM", "Default", children=sub_children)
    suppressed_sub = FakeComp(
        "SuppAsm-1", r"C:\data\suppasm.SLDASM", "Default", suppressed=True,
        children=[FakeComp("HiddenChild-1", r"C:\data\hidden.SLDPRT", "Default")],
    )
    top = [
        FakeComp("Bolt-1", r"C:\data\bolt.SLDPRT", "M6", fixed=True, model=bolt_model),
        FakeComp("Bolt-2", r"C:\data\bolt.SLDPRT", "M6", model=bolt_model),
        FakeComp("Bolt-3", r"C:\data\bolt.SLDPRT", "M8", model=bolt_model),
        FakeComp("Bolt-4", r"C:\data\bolt.SLDPRT", "M6", model=bolt_model),
        sub,
        FakeComp("NoDoc-1", r"C:\data\nodoc.SLDPRT", "Default", model=None),
        FakeComp("SuppTop-1", r"C:\data\supptop.SLDPRT", "Default", suppressed=True),
        FakeComp("EnvTop-1", r"C:\data\envtop.SLDPRT", "Default", envelope=True),
        FakeComp("ExclTop-1", r"C:\data\excltop.SLDPRT", "Default", excluded=True),
        suppressed_sub,
    ]
    return FakeDoc("TestBom.SLDASM", top)


def main():
    original = {
        "connect": ops_assembly.sw_com.connect,
        "target": ops_assembly._target_doc,
        "title": sw_com.doc_title,
        "manager": sw_com.custom_props_manager,
        "list": sw_com.custom_props_list,
        "get": sw_com.custom_prop_get,
    }
    tmpdir = tempfile.mkdtemp(prefix="bom_p3_")
    try:
        fixture = build_fixture()
        ops_assembly.sw_com.connect = lambda: FakeSw()
        ops_assembly._target_doc = lambda sw, args: fixture
        sw_com.doc_title = lambda doc: doc.title
        sw_com.custom_props_manager = lambda doc, config="": doc.managers.get(str(config or ""))
        sw_com.custom_props_list = lambda cpm: cpm.list()
        sw_com.custom_prop_get = lambda cpm, name, use_cached=False: cpm.get(name)

        # 1) 默认 top：按配置聚合、排除压缩/包络/排除件、固定数、属性配置覆盖全局
        r = ops_assembly.bom({})
        assert r["mode"] == "top" and r["groupBy"] == "file"
        assert r["itemCount"] == 3, r
        assert r["instanceCount"] == 6, r
        assert r["leftOut"] == 4, r
        assert r["filters"] == {"suppressed": 2, "envelope": 1, "excluded": 1}, r["filters"]
        files = {it["file"]: it for it in r["items"]}
        assert set(files) == {"bolt.SLDPRT", "sub.SLDASM", "nodoc.SLDPRT"}, files.keys()
        bolt = files["bolt.SLDPRT"]
        assert bolt["qty"] == 4 and bolt["fixed"] == 1, bolt
        assert bolt["properties"]["Material"] == "Stainless", bolt["properties"]
        assert bolt["properties"]["PartNumber"] == "B-001", bolt["properties"]
        assert bolt["properties"]["Formula"] == "M6x20", bolt["properties"]
        assert "EmptyGlobal" not in bolt["properties"], bolt["properties"]
        assert files["nodoc.SLDPRT"]["properties"] == {}
        assert "lightweight" in files["nodoc.SLDPRT"]["propertiesNote"]

        # 2) group_by=config：M6/M8 分开，M8 配置覆盖 Material、空 Description 不挡全局
        r = ops_assembly.bom({"group_by": "config", "mode": "top"})
        assert r["itemCount"] == 4, r
        bolt_rows = {it["config"]: it for it in r["items"] if it["file"] == "bolt.SLDPRT"}
        assert set(bolt_rows) == {"M6", "M8"}, bolt_rows
        assert bolt_rows["M6"]["qty"] == 3 and bolt_rows["M6"]["fixed"] == 1
        assert bolt_rows["M6"]["properties"]["Description"] == 'M6 bolt, "compact"'
        assert bolt_rows["M8"]["qty"] == 1
        assert bolt_rows["M8"]["properties"]["Material"] == "Titanium"

        # 3) parts 递归展开子装配只计零件，跳过的子装配不展开
        r = ops_assembly.bom({"mode": "parts", "group_by": "config"})
        assert r["mode"] == "parts"
        names = sorted(it["file"] for it in r["items"])
        assert names == ["bolt.SLDPRT", "bolt.SLDPRT", "nodoc.SLDPRT", "nut.SLDPRT", "washer.SLDPRT"], names
        assert r["itemCount"] == 5 and r["instanceCount"] == 7, r
        assert r["filters"] == {"suppressed": 3, "envelope": 2, "excluded": 2}, r["filters"]
        assert r["leftOut"] == 7
        assert not any(it["file"] == "hidden.SLDPRT" for it in r["items"])

        # 4) 旧参数 top=false 兼容为 parts
        r = ops_assembly.bom({"top": False})
        assert r["mode"] == "parts"
        assert r["instanceCount"] == 7

        # 5) properties 过滤；缺的列 CSV 留空；limit 只截回包
        r = ops_assembly.bom({
            "mode": "parts",
            "group_by": "config",
            "properties": ["PartNumber", "Material", "Formula", "Missing"],
            "limit": 2,
        })
        assert r["truncated"] is True and r["returnedCount"] == 2 and r["itemCount"] == 5
        assert r["columns"] == ["PartNumber", "Material", "Formula", "Missing"], r["columns"]
        bolt_item = [it for it in r["items"] if it["file"] == "bolt.SLDPRT"][0]
        assert bolt_item["properties"]["PartNumber"] == "B-001"
        assert "Missing" not in bolt_item["properties"]

        # 6) includeExcluded 开关
        r = ops_assembly.bom({"mode": "top", "includeExcluded": True})
        assert any(it["file"] == "excltop.SLDPRT" for it in r["items"]), r["items"]
        assert r["filters"]["excluded"] == 0

        # 7) CSV 全量导出、UTF-8 BOM、转义、sha256；不受 limit 影响
        target = os.path.join(tmpdir, "bom.csv")
        r = ops_assembly.bom({
            "mode": "parts",
            "group_by": "config",
            "properties": ["PartNumber", "Material", "Formula", "Missing"],
            "limit": 1,
            "csv": target,
            "overwrite": False,
        })
        assert r["truncated"] is True
        assert r["csv"]["rows"] == 5, r["csv"]
        assert r["csv"]["bytes"] == os.path.getsize(target)
        assert len(r["csv"]["sha256"]) == 64
        with io.open(target, "rb") as fh:
            raw = fh.read()
        assert raw.startswith(b"\xef\xbb\xbf"), raw[:6]
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        assert rows[0] == [
            "Item", "File", "Configuration", "Quantity", "Fixed", "Path",
            "PartNumber", "Material", "Formula", "Missing",
        ], rows[0]
        assert len(rows) == 6, rows
        bolt_csv = [row for row in rows[1:] if row[1] == "bolt.SLDPRT" and row[2] == "M6"][0]
        assert bolt_csv[6] == "B-001" and bolt_csv[7] == "Stainless", bolt_csv
        assert bolt_csv[9] == "", bolt_csv

        # 8) 已存在不覆盖 / overwrite=true / 非 csv 后缀
        expect_error("FILE_EXISTS", lambda: ops_assembly.bom({"csv": target}))
        r = ops_assembly.bom({"mode": "top", "csv": target, "overwrite": True})
        assert r["csv"]["rows"] == 3 and os.path.exists(target)
        expect_error("BAD_REQUEST", lambda: ops_assembly.bom({"csv": os.path.join(tmpdir, "bom.txt")}))

        # 9) 错误路径
        expect_error("BAD_REQUEST", lambda: ops_assembly.bom({"mode": "bad"}))
        expect_error("BAD_REQUEST", lambda: ops_assembly.bom({"limit": 0}))
        expect_error("BAD_REQUEST", lambda: ops_assembly.bom({"properties": 123}))
        old_doc = ops_assembly._target_doc
        ops_assembly._target_doc = lambda sw, args: FakeDoc("part.SLDPRT", [], doc_type=1)
        try:
            expect_error("WRONG_DOC_TYPE", lambda: ops_assembly.bom({}))
        finally:
            ops_assembly._target_doc = old_doc
        print("PASS regression_bom_p3")
    finally:
        ops_assembly.sw_com.connect = original["connect"]
        ops_assembly._target_doc = original["target"]
        sw_com.doc_title = original["title"]
        sw_com.custom_props_manager = original["manager"]
        sw_com.custom_props_list = original["list"]
        sw_com.custom_prop_get = original["get"]
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()