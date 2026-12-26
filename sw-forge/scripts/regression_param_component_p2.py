# -*- coding: utf-8 -*-
"""P2 离线回归：装配上下文尺寸读写（param_list / param_set 的 component 维度）。

运行：
  python scripts/regression_param_component_p2.py

覆盖：
  - 组件解析：Name2 / 零件名前缀 / 文件名 / 完整路径、跨子装配扁平清单兜底、歧义拒绝
  - 组件零件按 ReferencedConfiguration 读尺寸（不是文档活动配置）
  - param_set 默认 scope=current 写组件引用配置，逐配置回读，不改其他配置
  - 组件操作后活动窗口还原回装配体
  - save=true 保存目标零件（不是装配体）；save 失败整批回滚并保留 save 证据
  - 单文档旧路径（不带 component）保持原行为
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
PARAM = os.path.join(ROOT, "packages", "param", "py")
for path in (CORE, PARAM):
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401  # 建立 sw_forge_runtime
import sw_com  # noqa: E402
import ops_param  # noqa: E402


class FakeCfg:
    def __init__(self, name):
        self.Name = name


class FakeExtension:
    def GetWhatsWrongCount(self):
        return 0


class FakeEquationMgr:
    def GetCount(self):
        return 0


class FakeFeature:
    def __init__(self, doc, name, kind="ProfileFeature"):
        self.doc = doc
        self.Name = name
        self.kind = kind
        self.next = None

    def GetTypeName2(self):
        return self.kind

    def GetNextFeature(self):
        return self.next

    def GetFirstDisplayDimension(self):
        return None


class FakeDim:
    def __init__(self, name, values_mm, doc):
        self.FullName = name
        self.values_si = {cfg: float(mm) / 1000.0 for cfg, mm in values_mm.items()}
        self.doc = doc
        self.set_calls = []

    def GetSystemValue2(self, cfg):
        return self.values_si.get(cfg)

    @property
    def SystemValue(self):
        return self.values_si.get(self.doc.active, 0.0)

    def SetSystemValue3(self, value_si, which, variant=None):
        # 真实写入由测试替身 sw_com.write_dim_config_si 接管；这里只留兜底
        self.set_calls.append((float(value_si), which))
        return 0


class FakeDoc:
    def __init__(self, title, path, doc_type=1, configs=None, active="", components=None):
        self.title = title
        self.path = path
        self.kind = doc_type
        self.configs = list(configs or ["默认"])
        self.active = active or self.configs[0]
        self.components = list(components or [])
        self.all_components = list(self.components)
        self.features = []
        self.params = {}
        self.Extension = FakeExtension()
        self.rebuilds = 0
        self.read_only = False

    def add_sketch(self, name, dim_values_mm):
        feat = FakeFeature(self, name, "ProfileFeature")
        if self.features:
            self.features[-1].next = feat
        self.features.append(feat)
        stem = os.path.splitext(self.title)[0]
        for idx, (short_name, values) in enumerate(dim_values_mm.items(), start=1):
            full = "%s@%s@%s.Part" % (short_name, name, stem)
            dim = FakeDim(full, values, self)
            self.params[full] = dim
            self.params[short_name] = dim
            self.params[short_name + "@" + name] = dim
        return feat

    def GetTitle(self):
        return self.title

    def GetPathName(self):
        return self.path

    def GetType(self):
        return self.kind

    def GetConfigurationNames(self):
        return list(self.configs)

    def GetActiveConfiguration(self):
        return FakeCfg(self.active)

    def FirstFeature(self):
        return self.features[0] if self.features else None

    def Parameter(self, name):
        return self.params.get(str(name))

    def GetEquationMgr(self):
        return FakeEquationMgr()

    def EditRebuild3(self):
        self.rebuilds += 1
        return 0

    def GetComponents(self, top_only=True):
        return list(self.components if top_only else self.all_components)


class FakeComp:
    def __init__(self, name2, path, cfg, model=None, suppressed=False, resolved_model=None):
        self.name2 = name2
        self.path = path
        self.cfg = cfg
        self.model = model
        self.suppressed = suppressed
        self.resolved_model = resolved_model
        self.resolve_states = []

    def Name2(self):
        return self.name2

    def GetPathName(self):
        return self.path

    def ReferencedConfiguration(self):
        return self.cfg

    def IsSuppressed(self):
        return self.suppressed

    def GetModelDoc2(self):
        return self.model

    def SetSuppression2(self, state):
        self.resolve_states.append(state)
        if self.model is None and self.resolved_model is not None:
            self.model = self.resolved_model
        return 0


class FakeSw:
    def __init__(self, active_doc):
        self.ActiveDoc = active_doc


CURRENT = {"sw": None, "saved": [], "save_res": {"ok": True, "ms": 3}}


def fake_activate(doc, title=None):
    if CURRENT["sw"] is not None:
        CURRENT["sw"].ActiveDoc = doc
    return True


def fake_write(dim, value_si, config_name="", which=None, config_names=None):
    dim.values_si[config_name] = float(value_si)
    return 0


def fake_save(doc):
    CURRENT["saved"].append(doc)
    result = CURRENT["save_res"]
    if callable(result):
        return result(doc)
    return dict(result)


ops_param._sw = lambda args: CURRENT["sw"]
ops_param._target_doc = lambda sw, args: sw.ActiveDoc
sw_com._activate_doc = fake_activate
sw_com.write_dim_config_si = fake_write
sw_com.part_box_mm = lambda doc: {"size_mm": [10.0, 20.0, 30.0]}
sw_com.is_read_only = lambda doc: bool(getattr(doc, "read_only", False))
sw_com.save_in_place = fake_save


def make_part(title, path, configs, active, dims_mm, doc_type=1):
    doc = FakeDoc(title, path, doc_type=doc_type, configs=configs, active=active)
    doc.add_sketch("Sketch1", dims_mm)
    return doc


def expect_error(fn, code):
    try:
        fn()
    except sw_com.SwError as exc:
        text = str(exc)
        assert code in text, "期望 %s，实际：%s" % (code, text)
        return text
    raise AssertionError("应抛 %s 但成功了" % code)


def main():
    with tempfile.TemporaryDirectory() as td:
        asm_path = os.path.join(td, "Asm.SLDASM")
        base_path = os.path.join(td, "Base.SLDPRT")
        bolt_path = os.path.join(td, "Bolt.SLDPRT")
        with open(base_path, "wb") as f:
            f.write(b"base-sldprt")

        base = make_part("Base.SLDPRT", base_path, ["默认", "CfgB"], "默认",
                         {"D1": {"默认": 100.0, "CfgB": 200.0}})
        bolt = make_part("Bolt.SLDPRT", bolt_path, ["默认", "长杆"], "默认",
                         {"D1": {"默认": 30.0, "长杆": 60.0}})
        comp_base = FakeComp("Base-1@Asm", base_path, "CfgB", model=base)
        comp_bolt = FakeComp("Bolt-1@Asm", bolt_path, "默认", model=bolt)
        asm = FakeDoc("Asm.SLDASM", asm_path, doc_type=2,
                      components=[comp_base, comp_bolt])
        # 模拟 GetComponents(False) 的扁平清单（顶层 + 子装配内组件）
        nested_part = make_part("Nested.SLDPRT", os.path.join(td, "Nested.SLDPRT"),
                                ["默认"], "默认", {"D1": {"默认": 9.0}})
        comp_nested = FakeComp("Nested-1@Sub-1@Asm", os.path.join(td, "Nested.SLDPRT"),
                               "默认", model=nested_part)
        asm.all_components = [comp_base, comp_bolt, comp_nested]

        sw = FakeSw(asm)
        CURRENT["sw"] = sw
        CURRENT["saved"].clear()

        # 1) 单文档旧路径不带 component：读活动配置值
        sw.ActiveDoc = base
        res = ops_param.param_list({})
        assert res["doc"] == "Base.SLDPRT"
        assert "component" not in res and res["docPath"] == base_path
        assert abs(res["dimensions"][0]["valueMm"] - 100.0) < 1e-6, res

        # 2) 组件解析 + 按 ReferencedConfiguration=CfgB 读值；读完还原装配体活动窗口
        sw.ActiveDoc = asm
        res = ops_param.param_list({"component": "Base"})
        assert res["doc"] == "Base.SLDPRT"
        assert res["assembly"]["title"] == "Asm.SLDASM"
        assert res["component"]["name"] == "Base-1@Asm"
        assert res["component"]["configuration"] == "CfgB"
        assert res["configuration"] == "CfgB"
        assert abs(res["dimensions"][0]["valueMm"] - 200.0) < 1e-6, res
        assert sw.ActiveDoc is asm

        # 文件名 / 完整路径匹配
        for key in ("Base-1@Asm", "Base.SLDPRT", base_path):
            sw.ActiveDoc = asm
            res = ops_param.param_list({"component": key})
            assert res["component"]["name"] == "Base-1@Asm", key
            assert abs(res["dimensions"][0]["valueMm"] - 200.0) < 1e-6

        # 子装配扁平清单兜底
        sw.ActiveDoc = asm
        res = ops_param.param_list({"component": "Nested"})
        assert res["component"]["name"] == "Nested-1@Sub-1@Asm"

        # 3) 歧义 / 找不到 / 非装配 / 未加载 拒绝
        amb = FakeDoc("Amb.SLDASM", os.path.join(td, "Amb.SLDASM"), doc_type=2,
                      components=[
                          FakeComp("Part-1@Amb", bolt_path, "默认", model=bolt),
                          FakeComp("Part-2@Amb", bolt_path, "默认", model=bolt),
                      ])
        sw.ActiveDoc = amb
        expect_error(lambda: ops_param.param_list({"component": "Part"}), "COMPONENT_AMBIGUOUS")
        expect_error(lambda: ops_param.param_list({"component": "不存在"}), "找不到组件")
        sw.ActiveDoc = base
        expect_error(lambda: ops_param.param_list({"component": "Base"}), "WRONG_DOC_TYPE")
        ghost = FakeDoc("Ghost.SLDASM", os.path.join(td, "Ghost.SLDASM"), doc_type=2,
                        components=[FakeComp("Ghost-1@Ghost", bolt_path, "默认", model=None)])
        sw.ActiveDoc = ghost
        expect_error(lambda: ops_param.param_list({"component": "Ghost"}), "COMPONENT_NOT_RESOLVED")
        # 轻化组件：GetModelDoc2 为空，允许 SetSuppression2 解析一次
        lod_cfg = FakeComp("Lod-1@Lod", bolt_path, "默认", model=None, resolved_model=bolt)
        lod_asm = FakeDoc("Lod.SLDASM", os.path.join(td, "Lod.SLDASM"), doc_type=2,
                          components=[lod_cfg])
        sw.ActiveDoc = lod_asm
        res = ops_param.param_list({"component": "Lod"})
        assert res["doc"] == "Bolt.SLDPRT" and lod_cfg.resolve_states == [2]
        suppressed = FakeDoc("Sup.SLDASM", os.path.join(td, "Sup.SLDASM"), doc_type=2,
                             components=[FakeComp("Sup-1@Sup", bolt_path, "默认", model=bolt,
                                                  suppressed=True)])
        sw.ActiveDoc = suppressed
        expect_error(lambda: ops_param.param_list({"component": "Sup"}), "COMPONENT_SUPPRESSED")

        # 4) param_set 组件模式：默认写组件引用配置 CfgB，不动活动配置“默认”
        base.params["D1@Sketch1@Base.Part"].values_si = {"默认": 0.1, "CfgB": 0.2}
        sw.ActiveDoc = asm
        res = ops_param.param_set({
            "component": "Base",
            "values": [{"name": "D1@Sketch1@Base.Part", "value": 150}],
        })
        assert res["ok"] is True, res
        assert res["changed"] == 1
        assert res["component"]["name"] == "Base-1@Asm"
        assert res["configsAffected"] == ["CfgB"]
        assert res["touchesActive"] is False
        assert res["boxBeforeMm"] is None and res["boxAfterMm"] is None
        assert res["results"][0]["perConfig"][0]["config"] == "CfgB"
        assert abs(res["results"][0]["perConfig"][0]["beforeMm"] - 200.0) < 1e-6
        assert abs(res["results"][0]["perConfig"][0]["afterMm"] - 150.0) < 1e-6
        si = base.params["D1@Sketch1@Base.Part"].values_si
        assert abs(si["CfgB"] * 1000.0 - 150.0) < 1e-6
        assert abs(si["默认"] * 1000.0 - 100.0) < 1e-6
        assert sw.ActiveDoc is asm
        assert CURRENT["saved"] == []

        # 5) save=true 保存的是目标零件，不是装配体
        sw.ActiveDoc = asm
        res = ops_param.param_set({
            "component": "Base",
            "values": [{"name": "D1@Sketch1@Base.Part", "value": 160}],
            "save": True,
        })
        assert res["ok"] is True, res
        assert res["save"]["requested"] is True and res["save"]["ok"] is True
        assert res["save"]["path"] == base_path
        assert res["save"]["bytes"] == len(b"base-sldprt")
        assert CURRENT["saved"] == [base], [d.title for d in CURRENT["saved"]]
        assert sw.ActiveDoc is asm

        # 6) save 失败：回滚内存尺寸并保留 save 证据；活动窗口仍还原
        CURRENT["saved"].clear()
        CURRENT["save_res"] = {"ok": False, "error": "磁盘写入失败"}
        base.params["D1@Sketch1@Base.Part"].values_si = {"默认": 0.1, "CfgB": 0.2}
        sw.ActiveDoc = asm
        res = ops_param.param_set({
            "component": "Base",
            "values": [{"name": "D1@Sketch1@Base.Part", "value": 170}],
            "save": True,
        })
        assert res["ok"] is False, res
        assert res["changed"] == 0
        assert res["rolledBack"] is True
        assert res["stage"] == "save"
        assert "保存目标文档失败" in res["failure"]["error"]
        assert res["save"]["ok"] is False and res["save"]["error"] == "磁盘写入失败"
        assert res["results"][0]["rolledBack"] is True
        assert abs(res["results"][0]["afterMm"] - 200.0) < 1e-6
        si = base.params["D1@Sketch1@Base.Part"].values_si
        assert abs(si["CfgB"] * 1000.0 - 200.0) < 1e-6
        assert sw.ActiveDoc is asm
        CURRENT["save_res"] = {"ok": True, "ms": 3}

        # 7) save=true 但目标文档未命名/无路径：写前拒绝，不改模型
        saved_path = base.path
        base.path = ""
        before_si = dict(base.params["D1@Sketch1@Base.Part"].values_si)
        expect_error(lambda: ops_param.param_set({
            "component": "Base",
            "values": [{"name": "D1@Sketch1@Base.Part", "value": 180}],
            "save": True,
        }), "SAVE_AS_REQUIRED")
        assert base.params["D1@Sketch1@Base.Part"].values_si == before_si
        base.path = saved_path

        # 8) 单文档旧路径写活动配置，保存同样支持
        sw.ActiveDoc = base
        res = ops_param.param_set({
            "values": [{"name": "D1@Sketch1@Base.Part", "value": 111}],
            "save": True,
        })
        assert res["ok"] is True, res
        assert res["configsAffected"] == ["默认"]
        assert res["touchesActive"] is True
        assert "component" not in res
        assert res["boxBeforeMm"] == [10.0, 20.0, 30.0]
        assert res["save"]["ok"] is True
        assert sw.ActiveDoc is base
        assert abs(base.params["D1@Sketch1@Base.Part"].values_si["默认"] * 1000.0 - 111.0) < 1e-6

    print("PASS regression_param_component_p2")


if __name__ == "__main__":
    main()