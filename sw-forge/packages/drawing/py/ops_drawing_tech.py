# -*- coding: utf-8 -*-
"""兼容层：技术要求模板与尺寸链规则实现已迁至 drawing_tech_template.py。

保留本模块名为历史导入路径（T29 单测与旧脚本仍 `import ops_drawing_tech`）。
业务 L2 的 ops_drawing.py 不直接 import 本模块，避免同层 ops 互引。
"""
from drawing_tech_template import *  # noqa: F401,F403
from drawing_tech_template import (  # noqa: F401
    SCHEMA_VERSION,
    check_dimension_chain,
    check_note_readback,
    check_technical_requirements,
    general_tolerance_for_size,
    render_technical_requirements,
)
