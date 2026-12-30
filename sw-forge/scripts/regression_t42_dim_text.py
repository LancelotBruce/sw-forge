# -*- coding: utf-8 -*-
"""T42 离线回归：尺寸文字归一/prefix/suffix/text、螺纹合并、Annotation 删除回退。

不连接 SolidWorks，用内存假 COM 对象验证逻辑与回读。

用法：
    python.exe scripts\\regression_t42_dim_text.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import drawing_dim_text as dt  # noqa: E402
import sw_drawing as sw_dwg  # noqa: E402
import sw_drawing_anno as anno  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_normalize_tokens() -> None:
    expect(dt.normalize_dimension_text("<MOD-DIAM>120") == "Ø120", "直径 token 归一")
    expect(dt.normalize_dimension_text("<MOD-RADIUS>16") == "R16", "半径 token 归一")
    expect(dt.normalize_dimension_text("TRUE R") == "R", "TRUE R 归一")
    expect(dt.normalize_dimension_text("True  R") == "R", "大小写/空格 TRUE R 归一")
    expect(dt.normalize_dimension_text("ØM8") == "M8", "ØM8 归一为 M8")
    expect(dt.normalize_dimension_text("3×ØM8") == "3×M8", "3×ØM8 归一为 3×M8")
    expect(not dt.has_bad_dimension_text("R16"), "干净文字不应判脏")
    expect(dt.has_bad_dimension_text("<MOD-DIAM>"), "残留 token 应判脏")
    expect(dt.has_bad_dimension_text("TRUE R"), "TRUE R 应判脏")
    expect(dt.has_bad_dimension_text("3×ØM8"), "ØM 螺纹应判脏")
    expect(dt.has_native_symbol_prefix("<MOD-DIAM>")
           and dt.has_native_symbol_prefix("2×<MOD-RADIUS>")
           and not dt.has_native_symbol_prefix("Ø60"),
           "应识别前缀里的原生直径/半径 token")
    expect(dt.build_symbol_override("Ø", 60.0, "") == "Ø60"
           and dt.build_symbol_override("Ø", 20.0, "H7") == "Ø20H7"
           and dt.build_symbol_override("R", 10.0, "") == "R10",
           "原生 token 归一后应拼成可持久化的整条覆写文字")
    expect(dt.format_dimension_value_mm(6.6) == "6.6"
           and dt.format_dimension_value_mm(19.99999) == "20",
           "尺寸数值格式化应去尾零并四舍五入")


def test_plan_dimension_text() -> None:
    p = dt.plan_dimension_text(current_prefix="TRUE R", current_suffix="")
    expect(p["prefix"] == "R", f"应自动把 TRUE R 改成 R：{p}")
    expect(p["changed"] == ["prefix"], "应只改 prefix")
    p = dt.plan_dimension_text(current_prefix="<MOD-DIAM>", current_suffix="")
    expect(p["prefix"] == "Ø" and p["changed"] == ["prefix"], "应改 <MOD-DIAM>")
    p = dt.plan_dimension_text(current_prefix="Ø", current_suffix="",
                               prefix="3×", suffix="M8")
    expect(p["prefix"] == "3×" and p["suffix"] == "M8"
           and p["textOverride"] and p["all"] == "3×M8",
           f"显式 3× + M8 应下沉为整条 3×M8 覆盖：{p}")
    p = dt.plan_dimension_text(current_prefix="Ø", current_suffix="M8")
    expect(p["prefix"] == "" and p["suffix"] == "M8"
           and not p["textOverride"],
           f"已有 Ø + M8 自动归一应只清 Ø（不覆盖）是：{p}")
    expect(p["changed"] == ["prefix"], f"应只清掉 prefix 的 Ø：{p}")
    p = dt.plan_dimension_text(prefix="3×Ø", suffix="M8")
    expect(p["prefix"] == "3×" and p["suffix"] == "M8"
           and p["textOverride"] and p["all"] == "3×M8",
           f"显式 3×Ø + M8 应归一为整条 3×M8 覆盖：{p}")
    # 触发条件必须窄：不是完整计数×+M规格组合时仍走 prefix/suffix
    p = dt.plan_dimension_text(prefix="R", suffix="M8")
    expect(not p["textOverride"] and p["prefix"] == "R" and p["suffix"] == "M8",
           f"非计数×+M 组合不应整条覆盖：{p}")
    p = dt.plan_dimension_text(current_prefix="", current_suffix="", current_all="",
                               text="3×ØM8")
    expect(p["all"] == "3×M8" and p["textOverride"], f"text 覆盖应归一：{p}")
    try:
        dt.plan_dimension_text(prefix="3×", text="3×M8")
    except ValueError:
        pass
    else:
        raise AssertionError("text 与 prefix 同时给应报错")


def test_merge_callout_plan() -> None:
    thread_suffix = dt.plan_merge_callout(3, 7.8, prefix="Ø", suffix="M8")
    expect(thread_suffix["text"] == "3×M8", f"suffix 螺纹应输出 3×M8：{thread_suffix}")
    expect(thread_suffix["prefix"] == "3×" and thread_suffix["suffix"] == "M8",
           "应保留 suffix M8、只改前缀为 3×")
    expect(thread_suffix["thread"] and not dt.has_bad_dimension_text(
        thread_suffix["prefix"] + thread_suffix["suffix"]), "螺纹文字不应带 ØM")
    thread_prefix = dt.plan_merge_callout(3, 7.8, prefix="ØM8", suffix="")
    expect(thread_prefix["text"] == "3×M8", f"prefix 螺纹应输出 3×M8：{thread_prefix}")
    thread_pitch = dt.plan_merge_callout(4, 7.8, prefix="Ø", suffix="M8×1.25")
    expect(thread_pitch["text"] == "4×M8×1.25", f"带螺距应保留：{thread_pitch}")
    plain = dt.plan_merge_callout(3, 6.6, prefix="Ø", suffix="")
    expect(plain["text"] == "3×Ø6.6" and not plain["thread"],
           f"光孔仍为 3×Ø6.6：{plain}")
    # 自动孔标注：SW 原生追加 M8，只能写 prefix=3×、suffix 留空
    auto = dt.plan_merge_callout(3, 7.8, prefix="Ø", suffix="",
                                 thread_spec="M8", thread_callout=True)
    expect(auto["prefix"] == "3×" and auto["suffix"] == ""
           and auto["text"] == "3×M8" and auto["threadCallout"],
           f"自动孔标注应只改前缀 3×、期望显示 3×M8：{auto}")


class FakeDD:
    def __init__(self, prefix="", suffix="", all_text="", name="D1@草图1", value=7.8):
        self.prefix = prefix
        self.suffix = suffix
        self.name = name
        self.value = value
        self.format_called = False
        self.set_fail = False
        self.ann = None

    def GetText(self, which):
        # 实机 SW2025：swDimensionTextAll(0) 只用于 SetText，GetText(0) 恒为 ''。
        if int(which) == 1:
            return self.prefix
        if int(which) == 2:
            return self.suffix
        return ""

    def SetText(self, which, value):
        if self.set_fail:
            raise RuntimeError("SetText failed")
        if int(which) == 1:
            self.prefix = value
        elif int(which) == 2:
            self.suffix = value
        else:
            # 实机 SetText(0, ...) 把整条覆盖写进 Prefix 并清空 Suffix。
            self.prefix = value
            self.suffix = ""
        return True

    def SetTextFormat(self, which, tf):
        self.format_called = True
        return True

    def GetDimension2(self, idx):
        return FakeDim(self.value * 0.001, self.name)

    def GetAnnotation(self):
        return self.ann

    @property
    def display(self):
        return self.prefix + self.suffix


class FakeDim:
    def __init__(self, value_m, full_name="D1@草图1"):
        self.SystemValue = value_m
        self.FullName = full_name


class ReopenDD(FakeDD):
    """模拟 SW 保存重开：前缀只写 Ø 时原生直径 token 会被重新拼回。"""

    def __init__(self, name="D1@草图1", prefix="", suffix="", value=7.8,
                 native="<MOD-DIAM>"):
        super().__init__(prefix=prefix or native, suffix=suffix,
                         all_text="", name=name, value=value)
        self.native = native
        self.full_override = False

    def SetText(self, which, value):
        if self.set_fail:
            raise RuntimeError("SetText failed")
        which = int(which)
        if which == 0:
            self.full_override = True
            self.prefix = value
            self.suffix = ""
        elif which == 1:
            self.full_override = False
            self.prefix = value
        elif which == 2:
            self.suffix = value
        return True

    def reopen(self):
        if not self.full_override:
            if self.prefix:
                if self.native not in self.prefix:
                    self.prefix = self.prefix + self.native
            else:
                self.prefix = self.native
        return self


class FakeAnn:
    def __init__(self, drw, dd):
        self.drw = drw
        self.dd = dd
        self.selected = False

    def Select2(self, flag, opt):
        self.selected = True
        self.drw.selected = self.dd
        return True


class FakeView:
    def __init__(self, dds):
        self.dds = dds

    @property
    def Name(self):
        return "工程图视图1"

    @property
    def Type(self):
        return 6

    def GetDisplayDimensionCount(self):
        return len(self.dds)

    def GetDisplayDimensions(self):
        return list(self.dds)

    def GetNextView(self):
        return None


class FakeExt:
    def DeleteSelection2(self, opt):
        return False


class FakeDRW:
    def __init__(self, dds):
        self.view = FakeView(dds)
        self.selected = None
        self.deleted = []
        self.Extension = FakeExt()

    def GetFirstView(self):
        return self.view

    def ClearSelection2(self, flag):
        self.selected = None
        return True

    def EditDelete(self):
        if self.selected in self.view.dds:
            self.view.dds.remove(self.selected)
            self.deleted.append(self.selected.name)
        return True

    def EditRebuild3(self):
        return True

    def GraphicsRedraw2(self):
        return True


def make_dim_dd(name, prefix="", suffix="", value=7.8):
    return FakeDD(prefix=prefix, suffix=suffix, all_text="", name=name, value=value)


def attach_anns(drw):
    for dd in drw.view.dds:
        dd.ann = FakeAnn(drw, dd)


def test_apply_dimension_text() -> None:
    dd = FakeDD(prefix="TRUE R")
    info = anno.apply_dimension_text_to_dd(dd)
    expect(dd.prefix == "R", f"TRUE R 应改成 R：{dd.prefix}")
    expect(info["normalized"] and info["changed"] == ["prefix"], f"回包不对：{info}")
    dd2 = FakeDD(prefix="<MOD-DIAM>", value=60)
    info2 = anno.apply_dimension_text_to_dd(dd2)
    expect(dd2.prefix == "Ø60" and dd2.suffix == ""
           and info2["textOverride"] and info2["persistenceGuarded"]
           and info2["all"] == "Ø60",
           f"<MOD-DIAM> 应改整条覆写 Ø60 防止重开复发：{dd2.prefix!r} {info2}")
    dd3 = FakeDD(prefix="Ø", suffix="")
    info3 = anno.apply_dimension_text_to_dd(dd3, prefix="3×", suffix="M8")
    expect(dd3.prefix == "3×M8" and dd3.suffix == ""
           and info3["all"] == "3×M8" and info3["textOverride"],
           "显式 3× + M8 应走规则层整条覆盖并回读 3×M8")
    dd4 = FakeDD(prefix="Ø", suffix="M8")
    info4 = anno.apply_dimension_text_to_dd(dd4, text="3×ØM8")
    expect(dd4.prefix == "3×M8" and dd4.suffix == "" and info4["all"] == "3×M8"
           and info4["textOverride"], "text 覆盖经 prefix 回读应归一为 3×M8")
    bad = FakeDD(prefix="<MOD-DIAM>")
    bad.SetText = lambda which, value: True  # 假成功但不落值
    try:
        anno.apply_dimension_text_to_dd(bad)
    except RuntimeError:
        pass
    else:
        raise AssertionError("SetText 假成功导致回读仍脏，应报错")
    bad2 = FakeDD(prefix="Ø")
    bad2.SetText = lambda which, value: True  # 旧值干净但也没写进去
    try:
        anno.apply_dimension_text_to_dd(bad2, prefix="3×")
    except RuntimeError:
        pass
    else:
        raise AssertionError("SetText 假成功导致回读与目标不一致，应报错")
    bad3 = FakeDD(prefix="3×", suffix="M8")
    bad3.SetText = lambda which, value: True  # 整条覆盖没写进去，prefix/suffix 仍拼成目标
    try:
        anno.apply_dimension_text_to_dd(bad3, text="3×M8")
    except RuntimeError:
        pass
    else:
        raise AssertionError("text 覆盖假成功时不能靠旧 prefix+suffix 拼接误判通过")


def test_native_token_persistence_guard() -> None:
    # 对照：只写 Prefix(1,"Ø")，重开后 SW 会自动拼回 <MOD-DIAM>，告警复发。
    naive = ReopenDD(name="RD5", value=60)
    naive.SetText(1, "Ø")
    naive.reopen()
    expect(dt.has_bad_dimension_text(naive.display),
           f"测试桩应能模拟重开复发：{naive.display!r}")

    # 自动归一 <MOD-DIAM>：改为整条覆写 SetText(0,"Ø60")，重开后保持。
    dd = ReopenDD(name="RD5", value=60)
    info = anno.apply_dimension_text_to_dd(dd)
    expect(info["textOverride"] and info["persistenceGuarded"]
           and info["linkedToModel"] is False and info["all"] == "Ø60",
           f"原生 token 应自动转持久化整条覆写：{info}")
    expect(dd.prefix == "Ø60" and dd.suffix == "",
           f"写后回读应为 Ø60：{dd.prefix!r}/{dd.suffix!r}")
    dd.reopen()
    expect(dd.prefix == "Ø60" and not dt.has_bad_dimension_text(dd.display),
           f"重开后应保持 Ø60 且无 raw token：{dd.display!r}")

    # 带 Suffix H7：整条覆写必须把 H7 并进文字，重开后不能丢。
    dd2 = ReopenDD(name="RD7", suffix="H7", value=20)
    info2 = anno.apply_dimension_text_to_dd(dd2)
    expect(info2["all"] == "Ø20H7" and dd2.prefix == "Ø20H7"
           and dd2.suffix == "",
           f"RD7 应覆写为 Ø20H7 并清空 suffix：{info2} / {dd2.prefix!r}/{dd2.suffix!r}")
    dd2.reopen()
    expect(dd2.prefix == "Ø20H7" and not dt.has_bad_dimension_text(dd2.display),
           f"RD7 重开后应保持 Ø20H7：{dd2.display!r}")

    # annotate 的旧归一入口也必须走持久化路径。
    dd3 = ReopenDD(name="RD6", value=35)
    drw = FakeDRW([dd3])
    out = sw_dwg.drawing_normalize_diameter_symbols(drw)
    expect(out["count"] == 1 and out["fixed"][0].get("textOverride") is True
           and out["fixed"][0].get("persistenceGuarded") is True
           and out["fixed"][0].get("new") == "Ø35",
           f"drawing_normalize_diameter_symbols 应走整条覆写：{out}")
    dd3.reopen()
    expect(dd3.prefix == "Ø35" and not dt.has_bad_dimension_text(dd3.display),
           f"legacy 归一重开后应保持 Ø35：{dd3.display!r}")

    # 读不到尺寸值时不允许静默退回前缀写法。
    class NoDimDD(FakeDD):
        def GetDimension2(self, idx):
            return None

    nod = NoDimDD(prefix="<MOD-DIAM>")
    try:
        anno.apply_dimension_text_to_dd(nod)
    except RuntimeError as exc:
        expect("TEXT_OVERRIDE_UNAVAILABLE" in str(exc),
               f"应报 TEXT_OVERRIDE_UNAVAILABLE：{exc}")
    else:
        raise AssertionError("读不到尺寸值时不应退回 SetText(1,'Ø')")


def test_merge_thread_and_plain() -> None:
    # 3 条螺纹：prefix=Ø, suffix=M8 → 保留 3×M8，不出现 3×ØM8
    thread_dds = [make_dim_dd("D%d@孔螺纹线%d" % (i, i), prefix="Ø", suffix="M8")
                  for i in (1, 2, 3)]
    drw = FakeDRW(thread_dds)
    attach_anns(drw)
    out = sw_dwg.drawing_merge_diameter_annotations(drw)
    expect(out["verified"] is True and not out["errors"], f"螺纹合并应 verified：{out}")
    g = out["groups"][0]
    expect(g["text"] == "3×M8" and g["isThread"] and g["prefix"] == "3×"
           and g["suffix"] == "M8", f"螺纹组合应 3×M8：{g}")
    expect(out["removed"] == 2 and len(thread_dds) == 1, "应删掉 2 条冗余")
    remain = thread_dds[0]
    expect(remain.prefix == "3×" and remain.suffix == "M8"
           and not dt.has_bad_dimension_text(remain.display),
           f"保留尺寸显示应为 3×M8：{remain.display}")

    # 2 条光孔：prefix=Ø, suffix="" → 3×Ø6.6 逻辑仍保留（n=2）
    plain_dds = [make_dim_dd("D%d@草图1" % i, prefix="Ø", suffix="", value=6.6)
                 for i in (1, 2)]
    drw2 = FakeDRW(plain_dds)
    attach_anns(drw2)
    out2 = sw_dwg.drawing_merge_diameter_annotations(drw2)
    g2 = out2["groups"][0]
    expect(g2["text"] == "2×Ø6.6" and not g2["isThread"], f"光孔仍应 N×Ø：{g2}")
    expect(plain_dds[0].prefix == "2×Ø" and len(drw2.view.dds) == 1,
           "光孔保留条前缀应为 2×Ø 且仅剩 1 条")

    # 原生 <MOD-DIAM> 光孔合并：不能只写 2×Ø，必须整条覆写 2×Ø11 才能扛重开。
    token_dds = [ReopenDD(name="D%d@草图1" % i, value=11) for i in (1, 2)]
    drw3 = FakeDRW(token_dds)
    attach_anns(drw3)
    out3 = sw_dwg.drawing_merge_diameter_annotations(drw3)
    lead3 = token_dds[0]
    expect(out3["verified"] is True and not out3["errors"]
           and lead3.prefix == "2×Ø11" and lead3.suffix == "",
           f"原生 token 光孔合并应整条覆写 2×Ø11：{out3} / {lead3.prefix!r}")
    lead3.reopen()
    expect(lead3.prefix == "2×Ø11"
           and not dt.has_bad_dimension_text(lead3.display),
           f"合并后的 2×Ø11 重开不能带回 token：{lead3.display!r}")


class FakeThreadDef:
    def __init__(self, callout, dia_m):
        self.ThreadCallout = callout
        self.Diameter = dia_m


class FakeFeat:
    def __init__(self, name, kind, subs=None, next_sub=None, nxt=None,
                 thread_def=None):
        self.Name = name
        self._kind = kind
        self._subs = list(subs or [])
        self._next_sub = next_sub
        self._next = nxt
        self._def = thread_def

    def GetTypeName2(self):
        return self._kind

    def GetFirstSubFeature(self):
        return self._subs[0] if self._subs else None

    def GetNextSubFeature(self):
        return self._next_sub

    def GetNextFeature(self):
        return self._next

    def GetDefinition(self):
        if self._def is None:
            raise RuntimeError("<unknown>.GetDefinition")
        return self._def

    def GetFirstDisplayDimension(self):
        return None


class FakeModel:
    def __init__(self, first):
        self.FirstFeature = first

    def GetBodies2(self, kind, visible):
        return []

    def ClearSelection2(self, flag):
        return True


def test_merge_thread_auto_callout_from_model() -> None:
    t1 = FakeFeat("孔螺纹线1", "CosmeticThread",
                  thread_def=FakeThreadDef("M8 Tapped Hole", 0.0078))
    t2 = FakeFeat("孔螺纹线2", "CosmeticThread",
                  thread_def=FakeThreadDef("M8 Tapped Hole", 0.0078))
    t3 = FakeFeat("孔螺纹线3", "CosmeticThread",
                  thread_def=FakeThreadDef("M8 Tapped Hole", 0.0078))
    t1._next_sub, t2._next_sub = t2, t3
    top = FakeFeat("M8 Tapped Hole1", "HoleWzd", subs=[t1])
    model = FakeModel(top)
    dds = [FakeDD(prefix="Ø", suffix="",
                  name="D1@孔螺纹线%d@Fake.Part" % i, value=7.8)
           for i in (1, 2, 3)]
    drw = FakeDRW(dds)
    attach_anns(drw)
    out = sw_dwg.drawing_merge_diameter_annotations(drw, model_doc=model)
    expect(out["verified"] is True and not out["errors"], f"应通过条数校验：{out}")
    expect(out["textVerified"] is None and not out["textErrors"],
           "离线无 PDF 时 textVerified 应为 None，不能伪装已验证")
    g = out["groups"][0]
    expect(g["isThread"] and g["threadSpec"] == "M8"
           and g["threadCallout"] is True and g["prefix"] == "3×"
           and g["suffix"] == "" and g["text"] == "3×M8",
           f"自动孔标注应只改前缀为 3×、期望 3×M8：{g}")
    expect(g["modelCount"] == 3 and g["modelCountSource"] == "cosmeticThread",
           f"螺纹公称计数应来自 CosmeticThread：{g}")
    remain = dds[0]
    expect(remain.prefix == "3×" and remain.suffix == "",
           f"自动孔标注不能把 M8 再写回 suffix（会 3×M8M8）：{remain.prefix!r}/{remain.suffix!r}")


def test_merge_thread_auto_callout_polluted_and_single() -> None:
    """实机暴露：导入前缀已带 3×M8、单条 M6 前缀=Ø，都必须归一。"""
    t1 = FakeFeat("孔螺纹线1", "CosmeticThread",
                  thread_def=FakeThreadDef("M8 Tapped Hole", 0.0078))
    t2 = FakeFeat("孔螺纹线2", "CosmeticThread",
                  thread_def=FakeThreadDef("M8 Tapped Hole", 0.0078))
    t3 = FakeFeat("孔螺纹线3", "CosmeticThread",
                  thread_def=FakeThreadDef("M8 Tapped Hole", 0.0078))
    t4 = FakeFeat("孔螺纹线4", "CosmeticThread",
                  thread_def=FakeThreadDef("M6 Tapped Hole", 0.0060))
    t1._next_sub, t2._next_sub, t3._next_sub = t2, t3, t4
    top = FakeFeat("M8 Tapped Hole1", "HoleWzd", subs=[t1])
    model = FakeModel(top)
    dds = [
        FakeDD(prefix="3×M8", suffix="", name="D2@孔螺纹线1@Fake.Part", value=7.8),
        FakeDD(prefix="Ø", suffix="", name="D2@孔螺纹线2@Fake.Part", value=7.8),
        FakeDD(prefix="Ø", suffix="", name="D2@孔螺纹线3@Fake.Part", value=7.8),
        FakeDD(prefix="Ø", suffix="", name="D2@孔螺纹线4@Fake.Part", value=6.0),
    ]
    drw = FakeDRW(dds)
    attach_anns(drw)
    out = sw_dwg.drawing_merge_diameter_annotations(drw, model_doc=model)
    expect(out["verified"] is True and not out["errors"], f"应通过条数校验：{out}")
    g_by_dia = {g["dia"]: g for g in out["groups"]}
    g8, g6 = g_by_dia[7.8], g_by_dia[6.0]
    expect(g8["threadCallout"] is True and g8["prefix"] == "3×"
           and g8["suffix"] == "" and g8["text"] == "3×M8",
           f"已带 3×M8 的自动孔标注也必须只留 3× 前缀：{g8}")
    expect(g6["threadCallout"] is True and g6.get("normalizedOnly") is True
           and g6["prefix"] == "" and g6["text"] == "M6",
           f"单条 M6 自动孔标注应清掉 Ø 前缀：{g6}")
    remain = [d for d in dds if d.name in ("D2@孔螺纹线1@Fake.Part", "D2@孔螺纹线4@Fake.Part")]
    expect(len(remain) == 2 and remain[0].prefix == "3×" and remain[0].suffix == ""
           and remain[1].prefix == "" and remain[1].suffix == "",
           f"图面最终应只有 3× + 原生 M8 与原生 M6：{[(d.prefix, d.suffix) for d in remain]}")


def test_legacy_normalize_path() -> None:
    dd = make_dim_dd("D1@草图1", prefix="Ø", suffix="M8")
    drw = FakeDRW([dd])
    out = sw_dwg.drawing_normalize_diameter_symbols(drw)
    expect(out["count"] == 1 and len(out["fixed"]) == 1, f"应修 1 条：{out}")
    expect(dd.prefix == "" and dd.suffix == "M8" and dd.display == "M8",
           f"annotate 归一后应显示 M8：{dd.display}")
    expect(out["fixed"][0]["old"] == "ØM8" and out["fixed"][0]["new"] == "M8",
           f"fixed 记录应可读：{out['fixed'][0]}")
    dd2 = make_dim_dd("D2@草图1", prefix="TRUE R", suffix="")
    drw2 = FakeDRW([dd2])
    out2 = sw_dwg.drawing_normalize_diameter_symbols(drw2)
    expect(dd2.prefix == "R" and out2["count"] == 1,
           f"annotate 也归一 TRUE R：{dd2.prefix} / {out2}")


def test_delete_fallback_annotation() -> None:
    dd = make_dim_dd("D2@孔螺纹线2")
    drw = FakeDRW([dd])
    drw.selected = None
    dd.ann = FakeAnn(drw, dd)
    old_select = anno.select_by_id2
    old_collect = anno._dwg_dim_collect
    try:
        anno.select_by_id2 = lambda *a, **k: False
        anno._dwg_dim_collect = lambda drw_, include_sheet=True, with_position=True: (
            [{"name": dd.name, "dd": dd}] if drw_.view.dds else [])
        ok = anno._delete_dim_by_name(drw, dd.name)
        expect(ok and not drw.view.dds, "SelectByID2 失败时应走 Annotation.Select2+EditDelete")
        expect(drw.deleted == [dd.name], f"应调用 EditDelete 删掉目标：{drw.deleted}")
    finally:
        anno.select_by_id2 = old_select
        anno._dwg_dim_collect = old_collect


def test_pick_index_cache_and_view_activation() -> None:
    # 2026-12-26 实机回归：pick 先在未激活视图读到旧边表，随后 dimension
    # 激活视图边表重排→index 全错位。pick 必须激活视图，并按指纹追回同一条边。
    class FakeEnt:
        def __init__(self, eid, geom):
            self.GetID = eid
            self.geom = geom

    class FakeView:
        Name = "工程图视图1"
        ScaleDecimal = 1.0

    class FakeDrw:
        def __init__(self):
            self.GetPathName = "C:/tmp/pick_index_test.SLDDRW"
            self.GetTitle = "pick_index_test"
            self.active = "工程图视图2"

        @property
        def ActiveDrawingView(self):
            return type("AV", (), {"Name": self.active})()

        def ActivateView(self, name):
            self.active = name
            return True

    old = {
        "view_find": anno._view_find,
        "view_meta": anno._view_meta,
        "outline": anno._view_outline_mm,
        "xform": anno._view_transform,
        "visible": anno._visible_entities,
        "entity_id": anno._entity_id,
        "entity_geom": anno._entity_geom,
        "cache": dict(anno._PICK_INDEX_CACHE),
        "order": list(anno._PICK_INDEX_CACHE_ORDER),
    }
    g1 = {"entityType": 1, "ptsMm": [[0, 0], [10, 0]], "modelPtsMm": [[0, 0, 0], [10, 0, 0]],
          "lengthMm": 10.0, "dir": "h", "circle": False}
    g2 = {"entityType": 1, "ptsMm": [[0, 5], [10, 5]], "modelPtsMm": [[0, 5, 0], [10, 5, 0]],
          "lengthMm": 10.0, "dir": "h", "circle": False}
    e_a, e_b = FakeEnt(0, g1), FakeEnt(0, g2)  # 实机 GetID 全为 0
    current = {"ents": [e_a, e_b], "seen_active": []}
    drw = FakeDrw()
    view = FakeView()
    try:
        anno._view_find = lambda drw_, name: view
        anno._view_meta = lambda v: ("工程图视图1", 7)
        anno._view_outline_mm = lambda v: [0, 0, 10, 10]
        anno._view_transform = lambda v: None
        anno._visible_entities = lambda v, kind: (current["seen_active"].append(drw.active)
                                                  or list(current["ents"]))
        anno._entity_id = lambda ent: ent.GetID
        anno._entity_geom = lambda ent, xf, scale=1.0: dict(ent.geom)
        anno._PICK_INDEX_CACHE.clear()
        anno._PICK_INDEX_CACHE_ORDER.clear()

        out = anno.drawing_pick(drw, view_name="工程图视图1", types=["EDGE"],
                                resolve="all")
        expect(drw.active == "工程图视图1" and current["seen_active"]
               and current["seen_active"][0] == "工程图视图1"
               and out.get("viewActivated") is True,
               "drawing_pick 必须先激活目标视图再读可见实体")
        # 模拟视图激活/重建后边表重排：index 0 换到了 [e_b, e_a] 的 index 1
        current["ents"] = [e_b, e_a]
        ent, geo = anno._dwg_target(view, {"type": "EDGE", "index": 0}, drw=drw)
        expect(geo["ptsMm"][0] == [0, 0] and geo["ptsMm"][1] == [10, 0],
               "边表重排且 entityId 全为 0 时，index 仍应按几何签名追回同一条边")
        # 缓存边彻底消失时必须报 PICK_STALE，不能静默换另一条边
        current["ents"] = [e_b]
        try:
            anno._dwg_target(view, {"type": "EDGE", "index": 0}, drw=drw)
        except Exception as exc:
            expect("PICK_STALE" in str(exc), f"应报 PICK_STALE：{exc}")
        else:
            raise AssertionError("缓存边已消失时不应静默选当前 index 0")
        # 两条同几何边（同径整圆/重复边）应报 PICK_AMBIGUOUS，并提示 pointMm+radiusMm 写法
        current["ents"] = [e_a, e_a]
        try:
            anno._dwg_target(view, {"type": "EDGE", "index": 0}, drw=drw)
        except Exception as exc:
            msg = str(exc)
            expect("PICK_AMBIGUOUS" in msg and "pointMm" in msg and "radiusMm" in msg,
                   f"PICK_AMBIGUOUS 应带同径孔选孔提示：{msg}")
        else:
            raise AssertionError("两条同几何边应报 PICK_AMBIGUOUS")
    finally:
        anno._view_find = old["view_find"]
        anno._view_meta = old["view_meta"]
        anno._view_outline_mm = old["outline"]
        anno._view_transform = old["xform"]
        anno._visible_entities = old["visible"]
        anno._entity_id = old["entity_id"]
        anno._entity_geom = old["entity_geom"]
        anno._PICK_INDEX_CACHE.clear()
        anno._PICK_INDEX_CACHE.update(old["cache"])
        anno._PICK_INDEX_CACHE_ORDER[:] = old["order"]


def test_pdf_safe_override_text() -> None:
    raw = "4×Ø9 通孔\n4×Ø14 沉孔深6\nPCD70 45°均布"
    safe = "4×直径9 通孔\n4×直径14 沉孔深6\nPCD70 45度均布"
    expect(dt.normalize_override_text(raw) == safe,
           f"整条覆写应把字面 Ø/° 转中文：{dt.normalize_override_text(raw)!r}")
    expect(dt.normalize_override_text("%%c9 通孔 %%d") == "直径9 通孔 度",
           "%%c/%%d 应转中文，不能原样留")
    reps = dt.override_text_replacements(raw)
    expect(any(r["from"] == "Ø/Φ/⌀/∅" and r["count"] == 2 for r in reps)
           and any(r["from"] == "°" and r["count"] == 1 for r in reps),
           f"应报告替换次数：{reps}")
    plan = dt.plan_dimension_text(text=raw)
    expect(plan["all"] == safe and plan.get("pdfSafeReplacements"),
           f"text 模式应安全归一：{plan}")
    expect(dt.pdf_text_field_risks("Ø210") and dt.pdf_text_field_risks(raw),
           "Ø210/多行 Ø 应判高风险")
    expect(not dt.pdf_text_field_risks("Ø") and not dt.pdf_text_field_risks("3×Ø"),
           "原生 prefix 单个 Ø / 3×Ø 不应误报")
    dd = FakeDD(prefix="Ø", suffix="")
    info = anno.apply_dimension_text_to_dd(dd, text=raw)
    expect(dd.prefix == safe and info.get("all") == safe,
           f"实写应落安全文字：{dd.prefix!r}")
    expect(info.get("pdfSafeReplacements"), "回包应带替换说明")
    old_collect = anno._dwg_dim_collect
    try:
        anno._dwg_dim_collect = lambda *a, **k: [
            {"name": "RD3@工程图视图3", "view": "工程图视图3",
             "dd": FakeDD(prefix=raw, suffix="")}]
        risks = anno.drawing_pdf_text_risks(object())
        expect(len(risks) == 1 and risks[0]["name"] == "RD3@工程图视图3"
               and risks[0]["suggested"] == safe,
               f"导出失败诊断应定位标注：{risks}")
    finally:
        anno._dwg_dim_collect = old_collect


def test_dimension_batch_reuses_cache() -> None:
    """P2：batch 只做 1 次快照 + 1 次回读，实体/几何按视图缓存，单项失败继续并回滚。"""
    class BAnn:
        def __init__(self):
            self.pos = None

        def SetPosition(self, x, y, z):
            self.pos = (x, y, z)
            return True

    class BDim:
        def __init__(self, val, name):
            self.SystemValue = val * 0.001
            self.FullName = name

    class BDD:
        def __init__(self, name, val):
            self.name = name
            self.val = val
            self.prefix = ""
            self.suffix = ""
            self.ann = BAnn()

        def GetText(self, which):
            if int(which) == 1:
                return self.prefix
            if int(which) == 2:
                return self.suffix
            return ""

        def SetText(self, which, value):
            if int(which) == 1:
                self.prefix = value
            elif int(which) == 2:
                self.suffix = value
            else:
                self.prefix = value
                self.suffix = ""
            return True

        def SetTextFormat(self, which, tf):
            return True

        def GetDimension2(self, idx):
            return BDim(self.val, self.name)

        def GetAnnotation(self):
            return self.ann

    class BView:
        Name = "工程图视图1"
        ScaleDecimal = 1.0

    class BEnt:
        def __init__(self, geom):
            self.geom = geom

    class BDrw:
        def __init__(self):
            self.dims = [BDD("D0@图纸1", 5.0)]
            self.values = [10.0, 99.0, 30.0]
            self.seq = 0
            self.active = "工程图视图1"

        @property
        def ActiveDrawingView(self):
            return type("AV", (), {"Name": self.active})()

        def ActivateView(self, name):
            self.active = name
            return True

        def ClearSelection2(self, flag):
            return True

        def AddDiameterDimension2(self, x, y, z):
            self.seq += 1
            val = self.values.pop(0) if self.values else 1.0
            dd = BDD(f"D{self.seq}@图纸1", val)
            self.dims.append(dd)
            return dd

    drw = BDrw()
    view = BView()
    ents = [
        BEnt({"entityType": 1, "ptsMm": [[0, 0], [50, 0]], "centerMm": [25, 0]}),
        BEnt({"entityType": 1, "ptsMm": [[0, 10], [45, 10]], "centerMm": [22.5, 10]}),
        BEnt({"entityType": 1, "ptsMm": [[0, 20], [40, 20]], "centerMm": [20, 20]}),
    ]
    calls = {"collect": 0, "visible": 0, "geom": 0, "pref": [], "fmt": 0, "del": 0}

    def fake_collect(drw_, include_sheet=True, with_position=True):
        calls["collect"] += 1
        out = []
        for dd in drw_.dims:
            out.append({
                "name": dd.name,
                "view": "工程图视图1",
                "valueMm": dd.val,
                "textMm": [round(dd.ann.pos[0] * 1000, 4), round(dd.ann.pos[1] * 1000, 4)]
                if with_position and dd.ann.pos else None,
                "dd": dd,
            })
        return out

    def fake_del(drw_, name):
        calls["del"] += 1
        before = len(drw_.dims)
        drw_.dims[:] = [d for d in drw_.dims if d.name != name]
        return len(drw_.dims) < before

    old = {
        "view_find": anno._view_find,
        "view_meta": anno._view_meta,
        "outline": anno._view_outline_mm,
        "xform": anno._view_transform,
        "visible": anno._visible_entities,
        "entity_geom": anno._entity_geom,
        "collect": anno._dwg_dim_collect,
        "app": anno._dwg_app,
        "pref": anno._pref_toggle,
        "select": anno._select_entity,
        "count": anno._selection_count,
        "types": anno._selection_types,
        "fmt": anno._dimension_text_format,
        "del": anno._delete_dim_by_name,
    }
    try:
        anno._view_find = lambda drw_, name: view
        anno._view_meta = lambda v: ("工程图视图1", 7)
        anno._view_outline_mm = lambda v: [0, 0, 100, 100]
        anno._view_transform = lambda v: None
        anno._visible_entities = lambda v, kind: (calls.__setitem__("visible", calls["visible"] + 1) or list(ents))
        anno._entity_geom = lambda ent, xf, scale=1.0: (
            calls.__setitem__("geom", calls["geom"] + 1) or dict(ent.geom))
        anno._dwg_dim_collect = fake_collect
        anno._dwg_app = lambda app=None: app or object()
        anno._pref_toggle = lambda app, code, value=None: (calls["pref"].append(value) or True)
        anno._select_entity = lambda ent, append=False, view=None: True
        anno._selection_count = lambda doc: 1
        anno._selection_types = lambda doc: [1]
        anno._dimension_text_format = lambda drw_, font: (calls.__setitem__("fmt", calls["fmt"] + 1) or None)
        anno._delete_dim_by_name = fake_del

        out = anno.drawing_dimension_batch(
            drw,
            [
                {"a": {"pointMm": [25, 0]}, "expectMm": 10, "textMm": [120, 80]},
                {"a": {"pointMm": [22.5, 10]}, "expectMm": 20, "textMm": [130, 90]},
                {"a": {"pointMm": [20, 20]}, "expectMm": 30, "textMm": [140, 100],
                 "prefix": "3×", "suffix": "M8"},
            ],
            kind="diameter", app=object(),
        )
        expect(out["batch"] is True and out["count"] == 3, f"批量回包不对：{out}")
        expect(out["createdCount"] == 2 and out["failedCount"] == 1 and not out["allSucceeded"],
               f"3 项中应 2 成功 1 失败：{out}")
        expect([r["name"] for r in out["created"]] == ["D1@图纸1", "D3@图纸1"],
               f"成功项/顺序不对：{out['created']}")
        expect(out["created"][0]["textMm"] == [120.0, 80.0], f"回读位置不对：{out['created'][0]}")
        expect(out["created"][1]["dimensionText"].get("all") == "3×M8",
               f"批量项文字覆写应生效：{out['created'][1].get('dimensionText')}")
        f0 = out["failed"][0]
        expect(f0["index"] == 1 and f0["code"] == "DIM_VALUE_MISMATCH" and f0["rolledBack"],
               f"失败项应记索引/错误码/已回滚：{f0}")
        expect(calls["collect"] == 2, f"整批应只快照+回读各 1 次，实际 {calls['collect']} 次")
        expect(calls["visible"] == 1, f"同视图实体表应复用，实际枚举 {calls['visible']} 次")
        expect(calls["geom"] == 3, f"3 条边几何应各解析 1 次，实际 {calls['geom']} 次")
        expect(calls["fmt"] == 1, f"文字格式应只取 1 次，实际 {calls['fmt']} 次")
        expect(len(calls["pref"]) == 3 and calls["pref"][1] is False,
               f"输入弹窗开关应整批只切一次并恢复：{calls['pref']}")
        expect(calls["del"] == 1, f"应只回滚失败那条：del={calls['del']}")

        # stopOnError=true：第 1 项失败即停，不再处理后续 items
        calls["del"] = 0
        out2 = anno.drawing_dimension_batch(
            drw, [{"a": {"pointMm": [25, 0]}, "expectMm": 999},
                  {"a": {"pointMm": [20, 20]}, "expectMm": 30}],
            kind="diameter", stop_on_error=True, app=object())
        expect(out2["stoppedEarly"] and out2["failedCount"] == 1 and out2["createdCount"] == 0,
               f"stopOnError 应立即停：{out2}")
    finally:
        anno._view_find = old["view_find"]
        anno._view_meta = old["view_meta"]
        anno._view_outline_mm = old["outline"]
        anno._view_transform = old["xform"]
        anno._visible_entities = old["visible"]
        anno._entity_geom = old["entity_geom"]
        anno._dwg_dim_collect = old["collect"]
        anno._dwg_app = old["app"]
        anno._pref_toggle = old["pref"]
        anno._select_entity = old["select"]
        anno._selection_count = old["count"]
        anno._selection_types = old["types"]
        anno._dimension_text_format = old["fmt"]
        anno._delete_dim_by_name = old["del"]


def test_dwg_dim_collect_runs() -> None:
    """_dwg_dim_collect 真实路径可运行（实机曾因误删 view_cache 报 NameError）。"""
    class Ann:
        def GetPosition(self):
            return (0.12, 0.08, 0.0)

    class Dim:
        FullName = "D1@V1.Drawing"
        SystemValue = 0.05

        def GetType(self):
            return 0

    class DD:
        def GetDimension2(self, idx):
            return Dim()

        def GetAnnotation(self):
            return Ann()

    class View:
        def GetDisplayDimensions(self):
            return [DD()]

        def GetNextView(self):
            return None

    class Drw:
        def GetFirstView(self):
            return View()

    old_meta = anno._view_meta
    try:
        anno._view_meta = lambda v: ("工程图视图1", 7)
        recs = anno._dwg_dim_collect(Drw(), include_sheet=True, with_position=True)
        expect(len(recs) == 1 and recs[0]["name"] == "D1@V1.Drawing"
               and recs[0]["valueMm"] == 50.0 and recs[0]["textMm"] == [120.0, 80.0],
               f"_dwg_dim_collect 回读不对：{recs}")
    finally:
        anno._view_meta = old_meta


def main() -> None:
    tests = [
        test_normalize_tokens,
        test_plan_dimension_text,
        test_pdf_safe_override_text,
        test_merge_callout_plan,
        test_apply_dimension_text,
        test_native_token_persistence_guard,
        test_pick_index_cache_and_view_activation,
        test_merge_thread_and_plain,
        test_merge_thread_auto_callout_from_model,
        test_merge_thread_auto_callout_polluted_and_single,
        test_legacy_normalize_path,
        test_delete_fallback_annotation,
        test_dimension_batch_reuses_cache,
        test_dwg_dim_collect_runs,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print(f"T42 dim text offline regression: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()
