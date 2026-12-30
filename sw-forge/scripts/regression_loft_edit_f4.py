# -*- coding: utf-8 -*-
"""F4 离线回归：放样（本机 GetTypeName2=Blend）编辑必须走显式删除重建指引。

用法（不需要 SolidWorks，不连接 COM）：
    python.exe scripts\\regression_loft_edit_f4.py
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
import forge_fakes as fakes  # noqa: E402  统一替身层（scripts/ 已在 sys.path[0]）
import ops_feature  # noqa: E402
import sw_com  # noqa: E402

expect = fakes.expect

KINDS = ("Blend", "Loft", "BlendFeature")


def test_helpers() -> None:
    for kind in KINDS:
        expect(ops_feature._edit_match_strategy(kind) is None, f"{kind} 不应误匹配到已接入策略")
        got_label, reason = ops_feature._edit_unsupported_reason(kind)
        expect(got_label == "放样", f"{kind} 标签不符: {got_label}")
        expect("非标量定义特征" in reason and "删除原特征后按新定义重建" in reason,
               f"{kind} 原因缺少重建指引: {reason}")
        expect("ILoftFeatureData" in reason, f"{kind} 原因缺少字段探测结论: {reason}")
        expect(ops_feature._edit_unsupported_is_rebuild(kind) is True, f"{kind} 应标记 rebuild")
    # 其他非 rebuild 不支持项不受影响（F7 后 Flex 改走 rebuild:True；用螺纹作对照）
    label, _ = ops_feature._edit_unsupported_reason("Thread")
    expect(label == "螺纹", f"螺纹仍应登记为不支持，实际: {label}")
    expect(ops_feature._edit_unsupported_is_rebuild("Thread") is False, "螺纹不应被标记为直接删除重建")


def test_feat_edit_branch() -> None:
    # 替身来自 forge_fakes：空件 Extension.GetLastFeatureAdded 由 part_doc 默认给出，
    # 特征类型走 Feature.GetTypeName2（动态派发口径的属性），patch 用 fakes.patched 统一还原。
    doc = fakes.part_doc(title="reg-part", box_mm=(0.0, 0.0, 0.0, 40.0, 20.0, 10.0))
    for kind in KINDS:
        feature = fakes.Feature(name="test-%s" % kind, kind=kind)
        with fakes.patched(
            (ops_feature, {
                "_sw": lambda args: None,
                "_target_doc": lambda sw, args: doc,
                "_find_feature": lambda d, name, _f=feature: _f,
            }),
            (sw_com, {"doc_title": lambda d: "reg-part",
                      "_activate_doc": lambda d, title: None}),
        ):
            for extra in ({}, {"depth": 10}):
                args = {"feature": "test-%s" % kind, "scope": "current"}
                args.update(extra)
                try:
                    ops_feature.feat_edit(args)
                except sw_com.SwError as exc:
                    message = str(exc)
                    expect(message.startswith("EDIT_NOT_SUPPORTED："), f"{kind} 错误码不符: {message}")
                    expect("非标量定义特征" in message and "请删除重建" in message
                           and "删除原特征后按新定义重建" in message,
                           f"{kind} 文案缺少重建指引: {message}")
                    expect("放样" in message and kind in message, f"{kind} 文案缺少类型/标签: {message}")
                else:
                    raise AssertionError(f"{kind} 应抛出 EDIT_NOT_SUPPORTED（extra={extra}）")


def main() -> int:
    test_helpers()
    test_feat_edit_branch()
    print("OK: F4 loft/Blend feature edit unsupported regression passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())