# sw-forge-sheetmetal CHANGELOG

## [未发布] 2026-12-26（P9：flatten 导出 2D 展开 DXF）
- `ops_sheetmetal.py`：`sheet_metal action=flatten` 新增可选 `exportDxf`（别名 `dxfPath`/`dxf_path`/`dxf`），展平后经 SolidWorks `ExportToDWG2(ExportType=1 钣金展开)` 输出 2D flat pattern DXF；支持 `overwrite`、`includeBendLines`（默认 true）、`includeSketches`、`includeHiddenEdges`、`mergeCoplanarFaces`、`includeBoundingBox`、`alignment[12]`，返回 `dxf{path,bytes,options,entities,...}`。未保存零件报 `SAVE_REQUIRED`，非 `.dxf` 报 `BAD_REQUEST`，导出失败/为空自动回滚旧文件并报 `EXPORT_FAILED`；`fold` 不执行导出。
- `sheet_metal.js` schema/文本同步 `exportDxf` 等参数与 DXF 图元统计；离线回归 `scripts/regression_p9_drawing_export.py` 5/5 PASS；实机 `ExportToDWG2` 展开 DXF 待 SolidWorks 空闲补验。

## [0.2.3] 2026-12-21

从 `sw-forge`（core）拆出独立钣金包，承接 `sw_forge_sheet_metal` 与对应 Python op，为后续钣金工具预留扩展位置。

- JS：`lib/tools/sheet_metal.js`。
- Python：`ops_sheetmetal.py`。
- 依赖：`sw-forge` 核心包提供唯一桥通道。
- 包名：`sw-forge-sheetmetal`，随全包统一版本 `0.2.3`。