# sw-forge-drawing CHANGELOG

## [0.2.3] 续 · 2026-12-22（G1 图面自检报告）

- 新增只读 op `drawing_review` 与工具 `sw_dwg_review`：不改图、不弹窗、不保存，检查视图比例一致性、视图轮廓越界（4 mm 安全边/纸边）、尺寸文本残留 `<MOD-DIAM>`/`<MOD-RADIUS>` 等原始 token、参考模型已标记/未标记尺寸与当前图纸导入状态。
- 新增 `py/drawing_review.py`：纯规则 `build_report` 可离线回归，COM 读取集中在 `review_drawing`（只用 Getter，读失败降级为 skipped/unavailable）。
- 离线回归 `scripts/regression_drawing_review_g1.py` 6/6 PASS。

## [0.2.3] 2026-12-21

从 `sw-forge`（core）拆出独立工程图包，承接 14 个工具与对应 Python op，为后续工程图工具预留扩展位置。

- JS：`lib/tools/drawing.js`（标视图 / 标题栏 / 尺寸导入 / 剖视 / DXF 导出）、`drawing_dim.js`（拾取 / 建尺寸 / 管尺寸）、`dwg_detail.js`、`dwg_sheet.js`、`bom.js`、`gb.js`。
- Python：`ops_drawing.py`、`ops_bom.py`、`ops_detail.py`、`ops_sheet.py`、`ops_gb.py`、`gb_check.py`。
- 依赖：`sw-forge` 核心包提供唯一桥通道；`sw_dwg_view` 调用的 `drawing` op 仍留在 core 的 `ops_doc.py`，通过 `sw-forge.opDirs` 跨包调用。
- 包名：`sw-forge-drawing`，随全包统一版本 `0.2.3`。