# sw-forge 参考：工程图、国标与剖面

> 何时读：出工程图、标尺寸、明细表/多图纸/局部放大、国标查表、剖面显示前。
> 主入口与硬约束见 ../SKILL.md；本文件保留迁出的完整参数与坑位，不删细节。

## op 参数速查
- `drawing` — 出工程图（`model` `paper` `layout` `views` `scale` `save`）
- `section` — 剖面（`on`/`face_point_mm` `offset_mm` `rot_x_deg` `rot_y_deg` `reverse` `cap` `graphics_only` `zonal` `clear` `remove` `second` `third`）
**工程图 / 国标（14）**
- `drawing_title`（`name` `code` `material` `scale`）；`drawing_annotate`（`types` `view` `allViews` `mergeSameDia` `diaToleranceMm` `markModel`）
- `drawing_section`（`view` `depthMm` `label` `reverse` `autoHatch` `notAligned`）；`drawing_export`（`format` `path` `overwrite`）
- 2D 标注链：`drawing_pick`（`view` `boxMm` `stepMm` `types` `resolve`）→ `drawing_dimension`（`a` `b` `kind` `expect_mm` `tol_mm`）→ `drawing_dimensions`（`action`:list/delete/move）
- `dwg_bom` / `dwg_read_bom` / `dwg_sheet`（`action`:list/new/activate）/ `dwg_detail_view`（`sheet` `view` `centerMm` `radiusMm` `placeMm` `scale` `label`）
- `gb_lookup`（`zone`+`d` 或 `keywayD`）/ `drawing_check`（`texts` `material` `keyway` `sections` `datums`，零依赖只判文字层）
- `drawing_review`（`doc` `marginMm` `includeModelDims` `scaleTol` `limit`，只读图面自检：视图比例/越界/原始 token/模型尺寸导入状态）

### 工程图
- `drawing`：视图只认中文 `*前视/*上视/*右视/*等轴测`（英文名静默 None 且 0 s）；建完自动回图框（`viewFit`、`oversize`+`suggestedScale`）；`View.Position` 单位**米**，移完 `EditRebuild3` 再读 `GetOutline`。首次存盘可能很慢（>40 s 带 `slow:true`），二次毫秒级。
- 明细表/多图纸/局部放大：`dwg_bom`（`TopLevelOnly(2)` 出空表已拒绝）；BOM 归属靠 `GetSpecificFeature2().GetAnnotation().Owner`，已封装；`dwg_sheet {action:new}` 建完会 `SetScale`；`dwg_detail_view` 自动回压位置。锚点 `gb_a2` 落 (584,66)；新建图纸格式只有 (10,287)，回包 `anchorNote` 提示改 `useAnchorPoint=false` + `xMm/yMm`。多图纸后标题变「文件名 - 图纸N」，`doc` 传路径最稳。
- 2D 标注：`a`/`b` 传 `drawing_pick` 的行或 `{"index":3}`/`{"type":"EDGE","index":3}`（`kind=radius/diameter` 只给 `a`）；`expect_mm` 一定给（超 `tol_mm` 删刚建尺寸并抛 `DIM_VALUE_MISMATCH`）；两实体必须同源（`MIXED_ENTITY_SOURCE`）；同一条边选两次成不了垂直尺寸。坐标是列主序 3×4 + 比例。

### 剖面视图 `section`
- 显示态不是特征：体积/表面积/bbox 不变，判对错只有出图。
- `reverse=false`（默认）切掉基准面法向所指那一侧（可能切光整件，视需要加 `reverse:true`）。`on` 走基准面、`face_point_mm` 走实体平面；点在曲面上报 `NOT_PLANAR`。
- 剖完文档变脏：只看图就 `{"op":"section","args":{"remove":true}}` 再关。**别调 `GetFirstPlaneParameters()`**（一次即崩 SW）。
