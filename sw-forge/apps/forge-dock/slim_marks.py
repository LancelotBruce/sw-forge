# -*- coding: utf-8 -*-
"""开发进度视图里的“已优化”标记。

只做展示层标注，不影响 op 注册、参数或返回结构。
"""
from __future__ import annotations

SLIM_SYMBOL = "✂"
SLIM_LABEL = "已优化"

# 工具叶名称 -> 优化说明（同文件内拆私有辅助函数，对外行为不变）
# 只保留“纯内部整理、未新增功能”的工具；有功能更新的工具回到未优化状态，不打金框。
SLIMMED_TOOLS = {
    "sw_dwg_annotate": "drawing_merge_diameter_annotations 拆出显示尺寸收集与分组辅助函数",
    "sw_dwg_view": "_auto_layout_views 拆出标准视图排版与网格排版辅助函数",
}


def mark_leaf(leaf: dict) -> dict:
    """给已优化的工具叶补上展示标记。"""
    note = SLIMMED_TOOLS.get(str(leaf.get("name") or ""))
    if note:
        leaf["slim"] = note
    return leaf
