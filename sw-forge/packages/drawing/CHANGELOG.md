# sw-forge-drawing CHANGELOG

## [未发布] 2026-12-25（工程图出图四项优化）

- `core/py/sw_com.py`：`doc_config()` 对无配置的工程图回退 `图纸:<当前图纸名>`，修复 `save` 被 `SW_DOCUMENT_STATE_UNAVAILABLE` 误拦；新增 `drawing_title_notes()` / `_title_field_of_note()`，按 `$PRPSHEET` 链接与占位文本匹配标题栏注释并逐个 `INote.SetText`，重建重绘后回读确认；`drawing_from_model()` 新增 `auto_layout`（默认按真实轮廓自动排版并避让右下标题栏）、`auto_annotate`/`annotate_types`/`mark_model`/`eliminate_duplicates`（出图后直接导入模型尺寸并归一 Ø 符号）；`drawing_link_title` 新增 `write_model`，`drawing` op 默认不写模型级属性，避免参考零件变脏后保存工程图弹出“必须保存零部件文档”模态框。
- 实机验收（SW2024 SP0.1，船锚 A2/1:5）：自动布局 `mode=standard`、四视图无溢出、等轴测单独上移避开标题栏；标题栏 4 处 `$PRPSHEET` 注释从占位改为 `双钩船锚 / ANCHOR-T16T18 / 材质 未指定`，`notes.verified=true`；`drawing_review` 视图完整性/标题栏均 `pass`；工程图原地 `save` 1.5 s 成功；参考零件保持 `dirty=false`。
- `core/py/ops_doc.py`：`drawing` op 透传 `autoLayout/layoutMarginMm/gapMm/autoAnnotate/annotateTypes/markModel/eliminateDuplicates`，并修复 `title` 未透传、`code/material` 漏传。
- `drawing/py/ops_drawing.py` + `drawing_review.py`：`drawing_title` 回包 `titleApplied/titleWarning` 与 `titleLinks.notes`；`drawing_review` 新增 `viewCompleteness`（`expectedViewCount`/`expectedViews` → `VIEW_MISSING`）与 `titleBlock`（占位 `TITLE_PLACEHOLDER`、未解析公式 `TITLE_LINK_UNRESOLVED`、期望字段不符/缺失 `TITLE_FIELD_MISSING`）。
- JS 工具 `sw_dwg_view` / `sw_dwg_title` / `sw_dwg_review` schema、描述与文本输出同步更新。
- 离线回归 `scripts/regression_drawing_review_g1.py` 扩到 8/8 PASS。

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