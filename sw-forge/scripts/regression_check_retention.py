# -*- coding: utf-8 -*-
"""D8 离线回归：check_retention 只读引用体检（正常/断链/失效配合/baseline）。

用法（不需要 SolidWorks，不连接 COM）：
    D:\\Python\\python.exe scripts\\regression_check_retention.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import ops_retention  # noqa: E402
import sw_com  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


class FakeFeature:
    def __init__(self, name, kind="ProfileFeature", suppressed=False, parents=None, children=None):
        self.Name = name
        self._type = kind
        self.IsSuppressed = suppressed
        self._parents = tuple(parents or ())
        self._children = tuple(children or ())
        self._next = None
        self.code = 0
        self.is_warning = False

    def GetTypeName2(self):
        return self._type

    def GetParents(self):
        return self._parents

    def GetChildren(self):
        return self._children

    def GetNextFeature(self):
        return self._next

    def GetErrorCode2(self, _flag=False):
        return (self.code, self.is_warning)


class FakeEntity:
    def __init__(self, comp=None, ref=True):
        self.ReferenceComponent = comp
        self.Reference = object() if ref else None


class FakeMate(FakeFeature):
    def __init__(self, name, kind="MateCoincident", code=0, is_warning=False,
                 suppressed=False, entities=None):
        super().__init__(name, kind, suppressed=suppressed)
        self.code = code
        self.is_warning = is_warning
        self._entities = list(entities if entities is not None else [FakeEntity(object()), FakeEntity(object())])

    def GetMateEntityCount(self):
        return len(self._entities)

    def MateEntity(self, idx):
        return self._entities[idx]


class FakeComponent:
    def __init__(self, name, mates=None):
        self.Name = name
        self._mates = tuple(mates or [])

    def GetMates(self):
        return self._mates


class FakeExt:
    def __init__(self, whats_rows=None, reported=None):
        self._rows = list(whats_rows or [])
        self._reported = len(self._rows) if reported is None else reported

    def GetWhatsWrongCount(self):
        return self._reported

    def GetWhatsWrong(self, feats, codes, warns):
        feats.value = tuple(r[0] for r in self._rows) if self._rows else None
        codes.value = tuple(r[1] for r in self._rows) if self._rows else None
        warns.value = tuple(r[2] for r in self._rows) if self._rows else None
        return True


class FakeDoc:
    def __init__(self, title="fake", kind=1, features=None, ext_rows=None,
                 ext_columns=None, components=None, ferr=None):
        self._title = title
        self._kind = kind
        self.FirstFeature = features[0] if features else None
        self.Extension = FakeExt(ext_rows or [])
        self._ext_columns = ext_columns
        self._components = tuple(components or [])
        self._ferr = ferr or {"ok": True, "errors": [], "warnings": [], "error": ""}

    def GetTitle(self):
        return self._title

    def GetType(self):
        return self._kind

    def GetComponents(self, _top=True):
        return self._components

    def ListExternalFileReferences2(self, *refs):
        cols = self._ext_columns
        if cols is None:
            return
        for i, slot in enumerate(refs):
            slot.value = tuple(cols[i]) if i < len(cols) else None

    def ListExternalFileReferencesCount(self, _use_rules=False):
        return 0


def chain(features):
    for a, b in zip(features, features[1:]):
        a._next = b
    return features


def run_with(doc, args=None):
    saved = {
        "connect": sw_com.connect,
        "_target_doc": ops_retention._target_doc,
        "feature_errors": sw_com.feature_errors,
        "byref": sw_com._byref_variant,
    }
    try:
        sw_com.connect = lambda: object()
        ops_retention._target_doc = lambda sw, a: doc
        sw_com.feature_errors = lambda d: d._ferr
        sw_com._byref_variant = lambda: SimpleNamespace(value=None)
        return ops_retention.check_retention(args or {})
    finally:
        sw_com.connect = saved["connect"]
        ops_retention._target_doc = saved["_target_doc"]
        sw_com.feature_errors = saved["feature_errors"]
        sw_com._byref_variant = saved["byref"]


def test_normal_part():
    plane = FakeFeature("前视基准面", "RefPlane")
    sketch = FakeFeature("草图1", "ProfileFeature", parents=[plane])
    boss = FakeFeature("凸台-拉伸1", "Extrusion", parents=[sketch, plane])
    doc = FakeDoc(title="normal.SLDPRT", features=chain([plane, sketch, boss]))
    r = run_with(doc)
    expect(r["ok"] is True, f"正常零件不应报错: {r}")
    expect(r["brokenRefs"] == [] and r["brokenMates"] == [] and r["errorFeatures"] == [], "正常零件清单应为空")
    expect(r["counts"]["featureRefs"] == 3, f"父级引用计数不符: {r['counts']}")
    expect(r["beforeCount"] == r["afterCount"] == r["counts"]["validTotal"] == 3, "计数/before/after 不符")
    expect(r["deltaCount"] == 0 and r["baselineUsed"] is False, "无 baseline 时 delta 应为 0")
    expect(r["snapshot"]["validTotal"] == 3, "snapshot 应保留有效总数")
    # 压缩特征不参与有效引用
    boss.IsSuppressed = True
    r2 = run_with(doc)
    expect(r2["counts"]["featureRefs"] == 1, f"压缩特征应排除引用边: {r2['counts']}")


def test_external_refs():
    feat = FakeFeature("导入零件1", "Stock")
    with tempfile.TemporaryDirectory() as tmp:
        ok_path = os.path.join(tmp, "base.SLDPRT")
        with open(ok_path, "w", encoding="utf-8") as fh:
            fh.write("x")
        # 正常外部参考（InContext=3，文件存在）
        cols = ([ok_path], [""], ["导入零件1"], ["实体"], [3], ["实体 ← base"], [""])
        doc = FakeDoc(title="ext_ok.SLDPRT", features=chain([feat]), ext_columns=cols)
        r = run_with(doc)
        expect(r["ok"] is True and r["brokenRefs"] == [], f"正常外部参考不应报错: {r}")
        expect(r["counts"]["externalRefs"] == 1 and r["counts"]["externalRefTotal"] == 1, "外部参考计数不符")

        # 断链外部参考（文件缺失 + OutOfContext=4）
        missing = os.path.join(tmp, "missing.SLDPRT")
        cols = ([missing], [""], ["导入零件1"], ["实体"], [4], ["实体 ← missing"], [""])
        doc2 = FakeDoc(title="ext_bad.SLDPRT", features=chain([feat]), ext_columns=cols)
        r2 = run_with(doc2)
        expect(r2["ok"] is False, f"断链外部参考应令 ok=false: {r2}")
        expect(len(r2["brokenRefs"]) == 1, f"应列出 1 条断链: {r2['brokenRefs']}")
        row = r2["brokenRefs"][0]
        expect(row["name"] == "导入零件1" and row["kind"] == "external_ref", f"来源特征名不符: {row}")
        expect("外部文件缺失" in row["reason"] and "OutOfContext" in row["reason"], f"原因不完整: {row}")
        expect(r2["counts"]["externalRefs"] == 0, "断链不应计入有效外部参考")

        # Dangling=5 也按断链处理
        cols = ([ok_path], [""], ["草图9"], ["实体"], [5], ["x"], [""])
        doc3 = FakeDoc(title="ext_dangling.SLDPRT", features=chain([feat]), ext_columns=cols)
        r3 = run_with(doc3)
        expect(r3["ok"] is False and r3["brokenRefs"][0]["name"] == "草图9", f"Dangling 应计入断链: {r3}")
        expect("Dangling" in r3["brokenRefs"][0]["reason"], "Dangling 原因缺失")


def test_mates():
    c1 = FakeComponent("P-1", [])
    good = FakeMate("重合1", code=0, entities=[FakeEntity(c1), FakeEntity(c1)])
    c1._mates = (good,)
    doc = FakeDoc(title="asm_ok.SLDASM", kind=2, components=[c1])
    r = run_with(doc)
    expect(r["ok"] is True and r["brokenMates"] == [], f"正常配合不应报错: {r}")
    expect(r["counts"]["mates"] == 1 and r["counts"]["mateTotal"] == 1, "正常配合计数不符")

    bad = FakeMate("距离1", "MateDistanceDim", code=1, is_warning=False,
                   entities=[FakeEntity(c1), FakeEntity(None, ref=False)])
    warn = FakeMate("重合2", code=1, is_warning=True)
    sup = FakeMate("重合3", code=9, suppressed=True)
    c2 = FakeComponent("P-2", [bad, warn, sup])
    doc2 = FakeDoc(title="asm_bad.SLDASM", kind=2, components=[c2])
    r2 = run_with(doc2)
    names = [m["name"] for m in r2["brokenMates"]]
    expect(r2["ok"] is False, "失效配合应令 ok=false")
    expect("距离1" in names and "重合2" in names, f"失效配合应列出: {names}")
    expect("重合3" not in names, "压缩配合不应报失效")
    expect(r2["counts"]["suppressedMates"] == 1, "压缩配合计数不符")
    bad_row = [m for m in r2["brokenMates"] if m["name"] == "距离1"][0]
    expect(bad_row["severity"] == "error", "距离1 应为 error")
    expect(any("缺少引用组件" in x for x in bad_row["issues"]), f"实体问题未记录: {bad_row}")
    expect(any("缺少参考实体" in x for x in bad_row["issues"]), "缺少参考实体未记录")
    ef = {x["name"]: x for x in r2["errorFeatures"]}
    expect(ef["距离1"]["severity"] == "error" and ef["重合2"]["severity"] == "warning", f"errorFeatures 严重度不符: {ef}")
    expect(not any("重合3" in x["name"] for x in r2["brokenMates"]), "压缩配合不应进入 errorFeatures/失效")


def test_whats_wrong_fallback_and_baseline():
    # Component2.GetMates 没有返回配合时，用 GetWhatsWrong 兜底定位 Mate* 特征
    mate_feat = FakeFeature("距离9", "MateDistanceDim")
    doc = FakeDoc(title="asm_fallback.SLDASM", kind=2,
                  ext_rows=[(mate_feat, 51, False)],
                  components=[FakeComponent("P-1", [])])
    r = run_with(doc)
    expect(r["ok"] is False and len(r["brokenMates"]) == 1, f"whatsWrong 兜底失败: {r}")
    expect(r["brokenMates"][0]["name"] == "距离9", "whatsWrong 配合名不符")
    expect(r["brokenMates"][0]["type"] == "MateDistanceDim", "whatsWrong 类型不符")

    # baseline：正常快照 -> 断链后新增 brokenRefs
    missing = os.path.join(tempfile.gettempdir(), "_definitely_not_exists_d8_.SLDPRT")
    plane = FakeFeature("前视基准面", "RefPlane")
    sketch = FakeFeature("草图1", parents=[plane])
    boss = FakeFeature("凸台-拉伸1", parents=[sketch, plane])
    normal = FakeDoc(title="base.SLDPRT", features=chain([plane, sketch, boss]))
    base = run_with(normal)
    expect(base["beforeCount"] == base["afterCount"] == 3, "基线计数不符")
    cols = ([missing], [""], ["导入零件1"], ["实体"], [4], ["x"], [""])
    broken = FakeDoc(title="base.SLDPRT", features=chain([plane, sketch, boss]), ext_columns=cols)
    after = run_with(broken, {"baseline": base})
    expect(after["baselineUsed"] is True, "应标记 baselineUsed")
    expect(after["beforeCount"] == 3 and after["afterCount"] == 3, f"before/after 计数不符: {after}")
    expect(after["newBrokenRefs"] == ["导入零件1"], f"新增断链未标出: {after['newBrokenRefs']}")
    # 传完整桥回包（含 data 包装）也应识别
    after2 = run_with(broken, {"baseline": {"ok": True, "data": base}})
    expect(after2["beforeCount"] == 3 and after2["newBrokenRefs"] == ["导入零件1"], "data 包装 baseline 识别失败")
    # 整数/列表 baseline
    as_int = run_with(normal, {"baseline": 7})
    expect(as_int["beforeCount"] == 7 and as_int["afterCount"] == 3 and as_int["deltaCount"] == -4, "整数 baseline 失败")
    as_list = run_with(normal, {"baseline": ["a", "b"]})
    expect(as_list["beforeCount"] == 2, "列表 baseline 失败")


def test_args_and_execution():
    plane = FakeFeature("前视基准面", "RefPlane")
    doc = FakeDoc(title="args.SLDPRT", features=chain([plane]))
    for bad in ({"xyz": 1}, {"limit": 0}, {"limit": 9999}, {"limit": True}, {"baseline": True},
                {"baseline": {"foo": "bar"}}):
        try:
            run_with(doc, bad)
        except sw_com.SwError as exc:
            expect(str(exc).startswith("BAD_REQUEST："), f"应回 BAD_REQUEST: {bad} -> {exc}")
        else:
            raise AssertionError(f"应拒绝参数 {bad}")

    # 无活动文档
    saved = ops_retention._target_doc
    try:
        sw_com.connect = lambda: object()
        ops_retention._target_doc = lambda sw, a: None
        try:
            ops_retention.check_retention({})
        except sw_com.SwError as exc:
            expect(str(exc).startswith("NO_ACTIVE_DOC："), f"应回 NO_ACTIVE_DOC: {exc}")
        else:
            raise AssertionError("无文档应抛 NO_ACTIVE_DOC")
    finally:
        ops_retention._target_doc = saved

    expect("check_retention" in ops_retention.OPS, "OPS 未注册 check_retention")


def main() -> int:
    test_normal_part()
    test_external_refs()
    test_mates()
    test_whats_wrong_fallback_and_baseline()
    test_args_and_execution()
    print("OK: D8 check_retention regression passed (normal/external refs/mates/baseline/args)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())