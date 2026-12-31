# -*- coding: utf-8 -*-
"""section 编排实现（从 ops_view.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _sw, _target_doc, sw_com,):
    """section 主体；依赖由 ops_view.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    return sw_com.section_view(doc, args)
