# -*- coding: utf-8 -*-
"""离线回归：SMBaseFlange 厚度 / RevolvRefSurf 角度接入 feat_edit。

用法（不需要 SolidWorks，不连接 COM）：
    D:\\Python\\python.exe scripts\\regression_sheetmetal_surface_edit.py
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
FEATURE_PY = ROOT / "packages" / "feature" / "py"
for path in (str(CORE_PY), str(FEATURE_PY)):
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import ops_feature  # noqa: E402
import sw_com  # noqa: E402
from ops_feature import MM  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_match_and_unsupported() -> None:
    st = ops_feature._edit_match_strategy("SMBaseFlange")
    expect(st is not None and st["key"] == "base_flange", f"SMBaseFlange 应命中 base_flange: {st}")
    st = ops_feature._edit_match_strategy("RevolvRefSurf")
    expect(st is not None and st["key"] == "surface_revolve",
           f"RevolvRefSurf 应命中 surface_revolve（不能被 revolve 抢走）: {st}")
    st = ops_feature._edit_match_strategy("Revolution")
    expect(st is not None and st["key"] == "revolve", "普通旋转仍应命中 revolve")

    label, reason = ops_feature._edit_unsupported_reason("EdgeFlange")
    expect(label == "钣金特征" and "仅基体法兰" in reason,
           f"其他钣金兜底文案异常: {label}/{reason}")
    label, reason = ops_feature._edit_unsupported_reason("SurfExtend")
    expect(label == "曲面特征" and "仅旋转曲面" in reason,
           f"其他曲面兜底文案异常: {label}/{reason}")


class FakeExt:
    GetLastFeatureAdded = None
    GetWhatsWrongCount = 0


class FakeBody:
    def __init__(self, doc):
        self.doc = doc

    def GetBodyBox(self):
        if self.doc.surface_angle is None:
            return []
        zmax = 0.02 if self.doc.surface_angle > math.pi else 0.0
        return (-0.02, -0.02, 0.0, 0.02, 0.02, zmax)

    def GetFaces(self):
        return [FakeFace(self.doc)]


class FakeFace:
    def __init__(self, doc):
        self.doc = doc

    def GetArea(self):
        return float(self.doc.surface_angle or 0.0) * 0.0001


class FakeDoc:
    def __init__(self, *, base=False, surface=False):
        self.Extension = FakeExt()
        self.thickness_mm = 2.0 if base else 0.0
        self.surface_angle = math.radians(300.0) if surface else None
        self.volume = 12000.0 if base else 0.0
        self.box = {"size_mm": [100.0, 60.0, 2.0] if base else [40.0, 40.0, 40.0]}
        self.modify_calls = 0

    def GetBodies2(self, kind, visible):
        if kind == 1 and self.surface_angle is not None:
            return [FakeBody(self)]
        return []

    def EditRebuild3(self):
        return True


class FakeBaseDef:
    def __init__(self, feat):
        self.feat = feat
        self.Thickness = feat.doc.thickness_mm * MM
        self.released = False

    def AccessSelections(self, doc, comp):
        return True

    def ReleaseSelectionAccess(self):
        self.released = True


class FakeSurfaceDef:
    def __init__(self, feat):
        self.feat = feat
        self.angle = feat.doc.surface_angle
        self.released = False

    def AccessSelections(self, doc, comp):
        return True

    def ReleaseSelectionAccess(self):
        self.released = True

    def GetRevolutionAngle(self, forward):
        return self.angle if forward else 0.0

    def SetRevolutionAngle(self, forward, angle):
        if forward:
            self.angle = angle


class FakeFeat:
    def __init__(self, kind: str, doc: FakeDoc, *, fail_first_modify=False):
        self.GetTypeName2 = kind
        self.doc = doc
        self.fail_first_modify = fail_first_modify
        self.modify_calls = 0
        self.def_access_calls = 0

    def GetDefinition(self):
        self.def_access_calls += 1
        if self.GetTypeName2 == "SMBaseFlange":
            return FakeBaseDef(self)
        return FakeSurfaceDef(self)

    def ModifyDefinition(self, d, doc, comp):
        self.modify_calls += 1
        if self.fail_first_modify:
            self.fail_first_modify = False
            return False
        if self.GetTypeName2 == "SMBaseFlange":
            self.doc.thickness_mm = float(d.Thickness) / MM
            self.doc.volume = 100.0 * 60.0 * self.doc.thickness_mm
            self.doc.box = {"size_mm": [100.0, 60.0, self.doc.thickness_mm]}
        else:
            self.doc.surface_angle = float(d.angle)
        return True


def _with_fakes(doc: FakeDoc, feat: FakeFeat, fn):
    saved = {
        "_sw": ops_feature._sw,
        "_target_doc": ops_feature._target_doc,
        "_find_feature": ops_feature._find_feature,
        "_edit_volume": ops_feature._edit_volume,
        "_edit_center": ops_feature._edit_center,
        "_part_box_mm": ops_feature._part_box_mm,
        "_edit_whats_wrong": ops_feature._edit_whats_wrong,
        "_edit_feature_error": ops_feature._edit_feature_error,
        "_edit_active_config": ops_feature._edit_active_config,
        "doc_title": sw_com.doc_title,
        "_activate_doc": sw_com._activate_doc,
    }
    try:
        ops_feature._sw = lambda args: None
        ops_feature._target_doc = lambda sw, args: doc
        ops_feature._find_feature = lambda d, name: feat
        ops_feature._edit_volume = lambda d: d.volume
        ops_feature._edit_center = lambda d: None
        ops_feature._part_box_mm = lambda d: d.box
        ops_feature._edit_whats_wrong = lambda d: 0
        ops_feature._edit_feature_error = lambda f: 0
        ops_feature._edit_active_config = lambda d: "默认"
        sw_com.doc_title = lambda d: "reg-sheet-surface"
        sw_com._activate_doc = lambda d, title: None
        return fn()
    finally:
        ops_feature._sw = saved["_sw"]
        ops_feature._target_doc = saved["_target_doc"]
        ops_feature._find_feature = saved["_find_feature"]
        ops_feature._edit_volume = saved["_edit_volume"]
        ops_feature._edit_center = saved["_edit_center"]
        ops_feature._part_box_mm = saved["_part_box_mm"]
        ops_feature._edit_whats_wrong = saved["_edit_whats_wrong"]
        ops_feature._edit_feature_error = saved["_edit_feature_error"]
        ops_feature._edit_active_config = saved["_edit_active_config"]
        sw_com.doc_title = saved["doc_title"]
        sw_com._activate_doc = saved["_activate_doc"]


def test_base_flange() -> None:
    doc = FakeDoc(base=True)
    feat = FakeFeat("SMBaseFlange", doc)

    def run():
        try:
            ops_feature.feat_edit({"feature": "基体-法兰1", "scope": "all", "thickness_mm": 3})
        except sw_com.SwError as exc:
            expect("仅支持 scope=current" in str(exc), f"基体法兰 scope 拒绝文案异常: {exc}")
        else:
            raise AssertionError("SMBaseFlange 不应支持 scope=all")
        expect(feat.modify_calls == 0 and doc.thickness_mm == 2.0, "scope 拒绝前不应改几何")

        try:
            ops_feature.feat_edit({"feature": "基体-法兰1", "angle": 30})
        except sw_com.SwError as exc:
            msg = str(exc)
            expect("不支持参数 angle" in msg and "thickness" in msg and "thickness_mm" in msg,
                   f"基体法兰未知字段文案异常: {msg}")
        else:
            raise AssertionError("SMBaseFlange 不应接受 angle")

        dry = ops_feature.feat_edit({"feature": "基体-法兰1", "dry_run": True,
                                     "thickness_mm": 3})
        expect(dry.get("ok") is True and dry.get("dryRun") is True, "基体法兰 dry_run 回包异常")
        expect(dry.get("definitionAfter", {}).get("thicknessMm") == 3.0,
               f"基体法兰 dry_run 目标异常: {dry.get('definitionAfter')}")
        expect(feat.modify_calls == 0 and doc.thickness_mm == 2.0, "dry_run 不应写入")

        res = ops_feature.feat_edit({"feature": "基体-法兰1", "thickness": 3})
        expect(res.get("ok") is True and res.get("strategy") == "base_flange", "基体法兰编辑回包异常")
        expect(res.get("definitionChanged") is True, "基体法兰应标记 definitionChanged")
        expect(res.get("geometryChanged") is True, "基体法兰厚度变化应标记 geometryChanged")
        expect(abs(res.get("volumeBeforeMm3", 0) - 12000.0) < 1e-6 and
               abs(res.get("volumeAfterMm3", 0) - 18000.0) < 1e-6,
               f"基体法兰体积变化异常: {res.get('volumeBeforeMm3')} -> {res.get('volumeAfterMm3')}")
        expect(doc.thickness_mm == 3.0 and res.get("definitionAfter", {}).get("thicknessMm") == 3.0,
               "基体法兰写后定义/文档厚度异常")

        # ModifyDefinition 首次失败 → 回滚应恢复旧值并明确报已恢复
        doc2 = FakeDoc(base=True)
        feat2 = FakeFeat("SMBaseFlange", doc2, fail_first_modify=True)
        ops_feature._target_doc = lambda sw, args: doc2
        ops_feature._find_feature = lambda d, name: feat2
        try:
            ops_feature.feat_edit({"feature": "基体-法兰1", "thickness_mm": 3})
        except sw_com.SwError as exc:
            msg = str(exc)
            expect("EDIT_FAILED" in msg and "ModifyDefinition 返回 False" in msg and "已恢复旧值=是" in msg,
                   f"基体法兰回滚文案异常: {msg}")
        else:
            raise AssertionError("基体法兰 ModifyDefinition=False 不应成功")
        expect(abs(doc2.thickness_mm - 2.0) < 1e-9, f"基体法兰回滚未恢复厚度: {doc2.thickness_mm}")

    _with_fakes(doc, feat, run)


def test_surface_revolve() -> None:
    doc = FakeDoc(surface=True)
    feat = FakeFeat("RevolvRefSurf", doc)

    def run():
        try:
            ops_feature.feat_edit({"feature": "曲面-旋转1", "scope": "all", "angle_deg": 180})
        except sw_com.SwError as exc:
            expect("仅支持 scope=current" in str(exc), f"旋转曲面 scope 拒绝文案异常: {exc}")
        else:
            raise AssertionError("RevolvRefSurf 不应支持 scope=all")
        expect(feat.modify_calls == 0, "旋转曲面 scope 拒绝前不应写入")

        try:
            ops_feature.feat_edit({"feature": "曲面-旋转1", "thickness": 3})
        except sw_com.SwError as exc:
            msg = str(exc)
            expect("不支持参数 thickness" in msg and "angle" in msg and "angle_deg" in msg,
                   f"旋转曲面未知字段文案异常: {msg}")
        else:
            raise AssertionError("RevolvRefSurf 不应接受 thickness")

        dry = ops_feature.feat_edit({"feature": "曲面-旋转1", "dry_run": True,
                                     "angle": 180})
        expect(dry.get("ok") is True and dry.get("dryRun") is True, "旋转曲面 dry_run 回包异常")
        expect(abs(dry.get("definitionAfter", {}).get("angleDeg", 0) - 180.0) < 1e-6,
               f"旋转曲面 dry_run 目标异常: {dry.get('definitionAfter')}")
        expect(feat.modify_calls == 0, "旋转曲面 dry_run 不应写入")

        res = ops_feature.feat_edit({"feature": "曲面-旋转1", "angle_deg": 180})
        expect(res.get("ok") is True and res.get("strategy") == "surface_revolve", "旋转曲面编辑回包异常")
        expect(res.get("definitionChanged") is True, "旋转曲面应标记 definitionChanged")
        expect(res.get("geometryChanged") is True, "旋转曲面角度变化应由曲面签名检出 geometryChanged")
        expect(abs(res.get("definitionAfter", {}).get("angleDeg", 0) - 180.0) < 1e-6,
               f"旋转曲面写后角度异常: {res.get('definitionAfter')}")
        expect(res.get("geometrySignatureBefore") != res.get("geometrySignatureAfter"),
               "旋转曲面 geometrySignature 应变化")
        expect(abs(math.degrees(doc.surface_angle) - 180.0) < 1e-6,
               f"旋转曲面文档角度未更新: {doc.surface_angle}")

    _with_fakes(doc, feat, run)


def main() -> int:
    test_match_and_unsupported()
    test_base_flange()
    test_surface_revolve()
    print("OK: sheet metal base flange / surface revolve feature edit regression passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())