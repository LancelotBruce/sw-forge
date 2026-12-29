# -*- coding: utf-8 -*-
"""`forge_fakes` 的 pytest 入口（预留，不引入依赖）。

约定：`forge_fakes` 本身零第三方依赖，任何脚本都能直接 `import`。本模块只在
真的装了 pytest 时才注册夹具；没装时它是个空壳，导入不报错，也不会拖慢任何
`python scripts\\xxx.py` 调用。

将来要 pytest 化，只需要在测试目录放一个 `conftest.py`：

    from forge_fakes_pytest import *  # noqa: F401,F403

即可获得 `forge_part_doc` / `forge_drawing_doc` / `forge_sw` 三个夹具，
以及 `pytest.raises` 之外的 `fakes.expect` 断言口径（保持两套跑法语义一致）。
"""

from __future__ import annotations

import forge_fakes as fakes

try:  # pragma: no cover - 没有 pytest 时走空壳分支
    import pytest
except ImportError:  # pragma: no cover
    pytest = None


FIXTURE_NAMES = ("forge_part_doc", "forge_drawing_doc", "forge_sw")

if pytest is not None:  # pragma: no cover - 仅在 pytest 环境执行

    @pytest.fixture
    def forge_part_doc():
        """带几何的零件文档：包围盒 40×20×10 mm、1 个实体、体积 1234.5 mm³。"""
        return fakes.part_doc(title="Part1", box_mm=(0, 0, 0, 40, 20, 10),
                              solid_bodies=1, volume_mm3=1234.5)

    @pytest.fixture
    def forge_drawing_doc():
        """A2 图纸文档：一张 420×297 mm 的图纸、一个标准视图。"""
        doc = fakes.drawing_doc(title="Drawing1")
        doc.views.append(fakes.View(name="Drawing View1", edge_count=45))
        return doc

    @pytest.fixture
    def forge_sw(forge_part_doc):
        """SolidWorks 应用替身，预置一个零件文档并置为活动文档。"""
        return fakes.Sw(documents=[forge_part_doc])


def fixtures_available() -> bool:
    """给自检脚本判断当前环境是否能跑 pytest 夹具用。"""
    return pytest is not None
