# sw-forge 参考：工程图、国标与剖面

> 何时读：出工程图、标尺寸、明细表/多图纸/局部放大、国标查表、剖面显示前。
> 主入口与硬约束见 ../SKILL.md；本文件保留迁出的完整参数与坑位，不删细节。

## op 参数速查
- `drawing` — 出工程图（`model` `paper` `layout` `views` `scale` `save` `name` `code` `material`；自动布局默认开：`autoLayout` `layoutMarginMm` `gapMm`；自动尺寸：`autoAnnotate` `annotateTypes` `markModel` `eliminateDuplicates`）
- `section` — 剖面（`on`/`face_point_mm` `offset_mm` `rot_x_deg` `rot_y_deg` `reverse` `cap` `graphics_only` `zonal` `clear` `remove` `second` `third`）
**工程图 / 国标（15）**
- `drawing_title`（`name` `code` `material` `scale`；回包 `titleLinks.notes` 为图面 INote 改写与回读，`titleApplied` 为最终确认）；`drawing_annotate`（`types` `view` `allViews` `mergeSameDia` `diaToleranceMm` `markModel`）
- `drawing_section`（`view` `depthMm` `label` `reverse` `autoHatch` `notAligned`）；`drawing_export`（`format`: dxf/dwg/pdf/svg，`path` `overwrite`；SVG 先导临时 DXF 再离线转矢量）
- 2D 标注链：`drawing_pick`（`view` `boxMm` `stepMm` `types` `resolve`）→ `drawing_dimension`（`a` `b` `kind` `expect_mm` `tol_mm`）→ `drawing_dimensions`（`action`:list/delete/move）→ `drawing_tolerance`（`action`:set/get/clear；`name` + `kind`:symmetric(±`value`)/bilateral/limit(`upper`+`lower`)/fit(`hole`+`shaft` 或 `fit`="H7/g6", `fitMode`:withTol/symbolOnly)/basic/clear；写后回读，fit 命中 GB/T 1800.2 时回包 `gb`）
- `dwg_bom` / `dwg_read_bom` / `dwg_sheet`（`action`:list/new/activate）/ `dwg_detail_view`（`sheet` `view` `centerMm` `radiusMm` `placeMm` `scale` `label`）
- `gb_lookup`（`zone`+`d` 或 `keywayD`）/ `drawing_check`（纯文本模式 `texts` `material` `keyway` `sections` `sectionViews` `datums` `gdtRefs`，零依赖；20 类规则：乱码/缺字占位、内联公差/偏差顺序、旧标准/连字符数量、孔/螺纹混写、尺寸语法、螺纹漏公差带、硬度写法、旧布氏代号、调质+高 HRC 矛盾、粗糙度句式歧义/附加参数单用/旧“其余”注法、GD&T 误加 Φ、盲螺孔底孔深度、剖切符号↔剖视图标题配对（仅传 `sectionViews` 时）、材料工艺、基准/剖视重名、GD&T 框格引用未声明基准（`gdtRefs` 与 `datums` 同给时）、键槽。**离线文件模式**：传 `file`（与 `texts/keyway` 二选一）+ 可选 `tilesDir`，按 `.pdf`/`.dxf`/位图分发，覆盖上游 64 条规则码——纯文字/声明 20 类 + 离线矢量 41 条 + 位图 4 条（`IMAGE_LOW_RESOLUTION` / `IMAGE_BLURRY_OR_LOW_CONTRAST` / `IMAGE_COLOR_OR_PHOTO_CAST` / `RASTER_INPUT_NEEDS_VISUAL_AUDIT`）；返回 `summary{errors,warnings,infos,passed,stats|pages}` 与 `issues`（含 `bbox_mm`）；PDF 需 PyMuPDF、位图需 Pillow+numpy、DXF 无 ezdxf 时走内置 ASCII DXF 兜底；缺依赖回 `DEPENDENCY_MISSING`。`PROJECTION_SYMBOL_ERROR` 为标题栏第一角投影符号的矢量几何检查（左小右大圆台 + 右侧同心圆）
- `drawing_review`（`doc` `marginMm` `includeModelDims` `scaleTol` `limit` `expectedViewCount` `expectedViews` `expectTitle`，只读图面自检：视图完整性/比例/越界/原始 token/模型尺寸导入状态/标题栏占位与期望字段；返回 `views` 与 `checks.viewList` 每视图清单：`name/type/typeName/kind/positionMm/centerMm/outlineMm/scale/scaleRatio/useSheetScale/orientation/annotationCount/dimCount`）

### 工程图
- `drawing`：视图只认中文 `*前视/*上视/*右视/*等轴测`（英文名静默 None 且 0 s）；`View.Position` 单位**米**，移完 `EditRebuild3` 再读 `GetOutline`。首次存盘可能很慢（>40 s 带 `slow:true`），二次毫秒级。
- **自动布局（默认开）**：不传 `layout` 且 `autoLayout` 不是 false 时，按真实 `GetOutline` 排四标准视图（front/top 同中心 X、front/right 同中心 Y、iso 在右），右下预留标题栏区，再走 `_fit_views_in_sheet` 兜底。回包 `autoLayout{mode,paperMm,marginMm,gapMm,titleBlockReserveMm,blockMm,views,movedCount,overflow,overlapsTitleBlock,warnings}`；传 `layout` 或 `autoLayout:false` 走旧落位。`layoutMarginMm` 默认 10，`gapMm` 默认 12。
- **标题栏**：gb 模板标题栏是 `GetFirstView().GetNotes` 里的 `$PRPSHEET` 链接注释（`图样名称/图样代号/材质 <未指定>`），`Sheet.TitleBlock` 在 SW2024 返回 None。`drawing`/`drawing_title` 现在直接改写匹配的 `INote.SetText` 并重建重绘后按注释名回读，回包 `titleLinks.notes{available,values,changed,already,matchedFields,unresolvedFields,verified}`，`titleApplied`/`verified` 为 true 才算图面生效；只写属性不保证图面刷新。`drawing` op 调 `drawing_link_title(write_model=False)`，不写已打开参考模型的属性，避免参考件变脏后保存工程图触发“必须保存零部件文档”模态框；`drawing_title` op 仍默认双写模型级属性。
- **自动标注（可选）**：`autoAnnotate:true` 先按 `autoAnnotate` 的模型引用调 `InsertModelAnnotations4`（`annotateTypes` 默认 32768 仅已标记，`markModel` 默认 true，`eliminateDuplicates` 默认 true），再 `drawing_normalize_diameter_symbols` 把 Ø 符号归一；回包 `annotate{inserted,diameterSymbols,...}`，失败收进 `annotate.error` 不吞掉已建好的视图。
- `drawing_title`：同时写图纸级/已打开模型属性，但**图面是否生效看 `titleApplied`/`titleLinks.notes.verified`**；有未匹配字段回 `titleWarning`。
- `drawing_review` 新增 `checks.viewCompleteness`（传 `expectedViewCount`/`expectedViews` 时缺视图报 `VIEW_MISSING`）与 `checks.titleBlock`（占位报 `TITLE_PLACEHOLDER`、公式原样曝光报 `TITLE_LINK_UNRESOLVED`、`expectTitle` 不符报 `TITLE_FIELD_MISSING`；不传期望且无标题栏数据时 skipped）。
- **P9 视图清单 / SVG**：`drawing_review` 顶层 `views`（及 `checks.viewList`）逐项给 `name/type/typeName/kind/positionMm/centerMm/outlineMm/scale/scaleRatio/useSheetScale/orientation/annotationCount/dimCount`；`annotationCount` 取 `IView.GetAnnotationCount()`，缺该接口时退回 `GetAnnotations` 长度。`drawing_export` 新增 `svg`：SW `SaveAs` 先导临时 DXF，再由 `dxf_svg.py` 纯离线转 SVG（保留 LINE/CIRCLE/ARC/多段线凸度/椭圆/样条/文字/块展开，HATCH 仅边界）；原生 SaveAs 白名单未改。
- `save`：`doc_config` 对无配置的工程图回退用 `图纸:<当前图纸名>` 作为文档身份，`op=save` 不再被 `SW_DOCUMENT_STATE_UNAVAILABLE` 误拦。
- 明细表/多图纸/局部放大：`dwg_bom`（`TopLevelOnly(2)` 出空表已拒绝）；BOM 归属靠 `GetSpecificFeature2().GetAnnotation().Owner`，已封装；`dwg_sheet {action:new}` 建完会 `SetScale`；`dwg_detail_view` 自动回压位置。锚点 `gb_a2` 落 (584,66)；新建图纸格式只有 (10,287)，回包 `anchorNote` 提示改 `useAnchorPoint=false` + `xMm/yMm`。多图纸后标题变「文件名 - 图纸N」，`doc` 传路径最稳。
- 2D 标注：`a`/`b` 传 `drawing_pick` 的行或 `{"index":3}`/`{"type":"EDGE","index":3}`（`kind=radius/diameter` 只给 `a`）；`expect_mm` 一定给（超 `tol_mm` 删刚建尺寸并抛 `DIM_VALUE_MISMATCH`）；两实体必须同源（`MIXED_ENTITY_SOURCE`）；同一条边选两次成不了垂直尺寸。坐标是列主序 3×4 + 比例。

- **尺寸公差（T25，SW2025 SP5.0 实机验收）**：`sw_dwg_dimensions` 先拿 FullName，再 `sw_dwg_tolerance`。底层是 `dd.GetDimension2(0).Tolerance`（`IDimensionTolerance`）：`Type` 用 `swTolType_e`（0 none / 1 basic / 2 bilateral / 3 limit / 4 symmetric / 7 fit（swTolFIT，仅配合代号）/ 8 fitWithTol / 9 fitOnly）；上下偏差 `SetValues2(min_m, max_m, 1, "")` 单位**米**，回读 `GetMinValue/GetMaxValue` ×1000 为 mm；配合写 `SetFitValues(HoleFit, ShaftFit)`，回读 `GetHoleFitValue/GetShaftFitValue`（7/8/9 均可回读）。`fitMode=symbolOnly` 走 type 7（实机 SW2025 普通尺寸 PDF 显示 H7/g6；type 9 的“仅配合公差数值”在图面可能为空，仅供读取兼容），默认 withTol 走 type 8；SW2025 实测两者图面显示 H7/g6，孔轴极限偏差以回包 `gb` / 回读为准。写后必须回读（不一致回滚）；实机已复核 PDF 导出四类公差都在、移动尺寸后公差别名跟随。
- **粗糙度与基准（T26，SW2025 SP5.0 实机验收）**：`sw_dwg_roughness` 建/读/删原生 `ISFSymbol`：`ra` 给数字或 "Ra x.x" → `InsertSurfaceFinishSymbol3`，**LocX/LocY 实测常落原点**，创建后必须用 `Annotation.SetPosition(x_m, y_m, 0)` 摆位；先选视图边再以 `LeaderType=1` 插入则 `IsAttached=True`、`attachedCount=1`，不给 `target`（不选边）则独立落在当前 `图纸1`，必须给 `positionMm`；写后回读文本（`GetText(5)`）/符号类型（`GetSymbolType`）/挂接状态/位置，不一致或 SetPosition 失败自动删除刚建符号回滚。`sw_dwg_datum` 建/读/删原生 `IDatumTag`：先选视图边再 `InsertDatumTag2()`（默认 A，`SetLabel` 改 A/B/C，**用 GetLabel 回读，DatumTag 没有 GetText**）；`positionMm` 对挂接标签受边约束（竖边只推 X、横边只改 Y），实际落点以回包 `positionMm` 为准。删除统一用 `IAnnotation.Select2(False, 0)` 选中后 `EditDelete()`。实机验收：独立/挂边粗糙度、A/B/C 基准均回读通过；PDF 可见；移动 `工程图视图1` (+10,+5)mm 时挂在该视图的粗糙度与基准同量跟随、图纸1 独立符号与另一视图基准不动；删符号/基准后清单与 PDF 同步消失。

### 剖面视图 `section`
- 显示态不是特征：体积/表面积/bbox 不变，判对错只有出图。
- `reverse=false`（默认）切掉基准面法向所指那一侧（可能切光整件，视需要加 `reverse:true`）。`on` 走基准面、`face_point_mm` 走实体平面；点在曲面上报 `NOT_PLANAR`。
- 剖完文档变脏：只看图就 `{"op":"section","args":{"remove":true}}` 再关。**别调 `GetFirstPlaneParameters()`**（一次即崩 SW）。
