# -*- coding: utf-8 -*-
"""F7 离线回归：弯曲（本机 GetTypeName2=Bending）编辑必须走显式删除重建指引。

用法（不需要 SolidWorks，不连接 COM）：
    D:\\Python\\python.exe scripts\\regression_flex_edit_f7.py
"""

from __future__ import annotations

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


KINDS = ("Bending", "Flex", "BendingFeature")


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_helpers() -> None:
    for kind in KINDS:
        expect(ops_feature._edit_match_strategy(kind) is None, f"{kind} 不应误匹配到已接入策略")
        got_label, reason = ops_feature._edit_unsupported_reason(kind)
        expect(got_label == "弯曲", f"{kind} 标签不符: {got_label}")
        expect("非标量定义特征" in reason and "删除原特征后用 feat_flex 按新定义重建" in reason,
               f"{kind} 原因缺少重建指引: {reason}")
        expect("Bending" in reason and "GetDefinition" in reason and "D1@弯曲N" in reason,
               f"{kind} 原因缺少字段探测结论: {reason}")
        expect(ops_feature._edit_unsupported_is_rebuild(kind) is True, f"{kind} 应标记 rebuild")
    # 其他非 rebuild 不支持项不受影响
    label, _ = ops_feature._edit_unsupported_reason("Thread")
    expect(label == "螺纹", f"螺纹仍应登记为不支持，实际: {label}")
    expect(ops_feature._edit_unsupported_is_rebuild("Thread") is False, "螺纹不应被标记为直接删除重建")


class FakeExt:
    GetLastFeatureAdded = None


class FakeDoc:
    Extension = FakeExt()


class FakeFeat:
    def __init__(self, kind: str):
        self.GetTypeName2 = kind


def test_feat_edit_branch() -> None:
    saved = {
        "_sw": ops_feature._sw,
        "_target_doc": ops_feature._target_doc,
        "_find_feature": ops_feature._find_feature,
        "doc_title": sw_com.doc_title,
        "_activate_doc": sw_com._activate_doc,
    }
    try:
        ops_feature._sw = lambda args: None
        ops_feature._target_doc = lambda sw, args: FakeDoc()
        sw_com.doc_title = lambda doc: "reg-part"
        sw_com._activate_doc = lambda doc, title: None
        for kind in KINDS:
            ops_feature._find_feature = lambda doc, name, _kind=kind: FakeFeat(_kind)
            for extra in ({}, {"angle_deg": 30}, {"depth": 10}):
                args = {"feature": f"test-{kind}", "scope": "current"}
                args.update(extra)
                try:
                    ops_feature.feat_edit(args)
                except sw_com.SwError as exc:
                    message = str(exc)
                    expect(message.startswith("EDIT_NOT_SUPPORTED："), f"{kind} 错误码不符: {message}")
                    expect("非标量定义特征" in message and "请删除重建" in message
                           and "删除原特征后用 feat_flex 按新定义重建" in message,
                           f"{kind} 文案缺少重建指引: {message}")
                    expect("弯曲" in message and kind in message, f"{kind} 文案缺少类型/标签: {message}")
                else:
                    raise AssertionError(f"{kind} 应抛出 EDIT_NOT_SUPPORTED（extra={extra}）")
    finally:
        ops_feature._sw = saved["_sw"]
        ops_feature._target_doc = saved["_target_doc"]
        ops_feature._find_feature = saved["_find_feature"]
        sw_com.doc_title = saved["doc_title"]
        sw_com._activate_doc = saved["_activate_doc"]


def main() -> int:
    test_helpers()
    test_feat_edit_branch()
    print("OK: F7 flex/Bending feature edit unsupported regression passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())