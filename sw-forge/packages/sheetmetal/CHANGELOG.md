# sw-forge-sheetmetal CHANGELOG

## [0.2.3] 2026-12-21

从 `sw-forge`（core）拆出独立钣金包，承接 `sw_forge_sheet_metal` 与对应 Python op，为后续钣金工具预留扩展位置。

- JS：`lib/tools/sheet_metal.js`。
- Python：`ops_sheetmetal.py`。
- 依赖：`sw-forge` 核心包提供唯一桥通道。
- 包名：`sw-forge-sheetmetal`，随全包统一版本 `0.2.3`。