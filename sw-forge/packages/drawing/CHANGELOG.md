# sw-forge-drawing CHANGELOG

## [0.2.3] 2026-12-21

从 `sw-forge`（core）拆出独立工程图包，承接 14 个工具与对应 Python op，为后续工程图工具预留扩展位置。

- JS：`lib/tools/drawing.js`（标视图 / 标题栏 / 尺寸导入 / 剖视 / DXF 导出）、`drawing_dim.js`（拾取 / 建尺寸 / 管尺寸）、`dwg_detail.js`、`dwg_sheet.js`、`bom.js`、`gb.js`。
- Python：`ops_drawing.py`、`ops_bom.py`、`ops_detail.py`、`ops_sheet.py`、`ops_gb.py`、`gb_check.py`。
- 依赖：`sw-forge` 核心包提供唯一桥通道；`sw_dwg_view` 调用的 `drawing` op 仍留在 core 的 `ops_doc.py`，通过 `sw-forge.opDirs` 跨包调用。
- 包名：`sw-forge-drawing`，随全包统一版本 `0.2.3`。