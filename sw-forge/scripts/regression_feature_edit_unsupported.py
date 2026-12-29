# -*- coding: utf-8 -*-
"""F10–F12 离线回归：镜像/分割线/投影曲线编辑不支持项必须给出删除重建指引。

用法（不需要 SolidWorks，不连接 COM）：
    python.exe scripts\\regression_feature_edit_unsupported.py

替身统一层改造（2026-12-30）：原来三个内联 Fake（FakeExt/FakeDoc/FakeFeat）
换成 `forge_fakes`，并把手写的"保存-替换-还原"换成 `fakes.patched(...)`。
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CORE_PY = ROOT / "packages" / "core" / "py"
FEATURE_PY = ROOT / "packages" / "feature" / "py"
for path in (str(CORE_PY), str(FEATURE_PY), str(HERE)):
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import forge_fakes as fakes  # noqa: E402
import ops_feature  # noqa: E402
import sw_com  # noqa: E402


KINDS = (
    ("MirrorFeature", "镜像"),
    ("Mirror", "镜像"),
    ("SplitLine", "分割线"),
    ("SplitLineFeature", "分割线"),
    ("ProjectionCurve", "投影曲线"),
    ("ProjectionCurveFeature", "投影曲线"),
)


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_helpers() -> None:
    for kind, label in KINDS:
        got_label, reason = ops_feature._edit_unsupported_reason(kind)
        expect(got_label == label, f"{kind} 标签不符: {got_label}")
        expect("非标量定义特征" in reason and "删除原特征后按新定义重建" in reason, f"{kind} 原因缺少重建指引: {reason}")
        expect(ops_feature._edit_unsupported_is_rebuild(kind) is True, f"{kind} 应标记 rebuild")
        expect(ops_feature._edit_match_strategy(kind) is None, f"{kind} 不应误匹配到已接入策略")
    # 非 rebuild 项不受影响（F7 后 Flex 改走 rebuild:True；用螺纹作对照）
    label, _ = ops_feature._edit_unsupported_reason("Thread")
    expect(label == "螺纹", "螺纹仍应登记为不支持")
    expect(ops_feature._edit_unsupported_is_rebuild("Thread") is False, "螺纹不应被标记为直接删除重建")


def test_feat_edit_branch() -> None:
    doc = fakes.part_doc(title="reg-part")
    for kind, label in KINDS:
        with fakes.patched(
            (ops_feature, {
                "_sw": lambda args: None,
                "_target_doc": lambda sw, args: doc,
                "_find_feature": lambda d, name, _kind=kind: fakes.Feature(name, kind=_kind),
            }),
            (sw_com, {
                "doc_title": lambda d: "reg-part",
                "_activate_doc": lambda d, title: None,
            }),
        ):
            try:
                ops_feature.feat_edit({"feature": f"test-{kind}", "scope": "current"})
            except sw_com.SwError as exc:
                message = str(exc)
                expect(message.startswith("EDIT_NOT_SUPPORTED："), f"{kind} 错误码不符: {message}")
                expect("非标量定义特征" in message and "请删除重建" in message and "删除原特征后按新定义重建" in message, f"{kind} 文案缺少重建指引: {message}")
                expect(label in message, f"{kind} 文案缺少特征标签 {label}: {message}")
            else:
                raise AssertionError(f"{kind} 应抛出 EDIT_NOT_SUPPORTED")


def main() -> int:
    test_helpers()
    test_feat_edit_branch()
    print("OK: F10–F12 feature edit unsupported regression passed (mirror/split_line/project_curve)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
