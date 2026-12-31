# sw-forge-drawing CHANGELOG

## [未发布] 2026-12-31（T29 首版：尺寸链校核与技术要求模板纯离线内核）
- 新增 `packages/drawing/py/ops_drawing_tech.py`（L2 纯离线规则模块，零 COM，不注册新 op；schema `sw-forge.drawing-tech-template.v1`）：`general_tolerance_for_size`（GB/T 1804-2000 线性尺寸 f/m/c/v 查表）、`check_dimension_chain`（增/减环最坏情况合成、封闭环名义/公差包络、target 名义与最坏情况范围、未注公差回退 generalTolerance，否则报 `DIM_TOLERANCE_MISSING`）、`render_technical_requirements`（general/machining 预设、字段覆盖/清空、编号、必填项与重复检查）、`check_technical_requirements`（已有条目检查）、`check_note_readback`（期望文本 vs 工程图回读逐行比对）。
- 新增 `scripts/regression_drawing_tech_template_t29.py`（9 组离线回归 PASS）；`contract.py --check` OK（不新增 op，不改 `drawing_review`/`drawing_check` 与现有 op 契约）。
- 2026-12-31 补实机探针 `scripts/regression_drawing_tech_template_t29_live.py`：在 `T28_verify_A2.SLDDRW` 副本用 `InsertNote` 写入 5 行技术要求文本块（`DetailItem77`，位置 30/90 mm、字高 3 mm），插入后与保存重开回读均通过 `check_note_readback`（matched=true、missing/extra=0、orderMismatch=false）；回执见 `work\tests\T29_note_probe_01_result.json`。现有工程图 op 接入仍留后续；T29 状态保持待验收（暂不收尾）。

## [未发布] 2026-12-28（V3 工程图 P0–P2 实机验收：review 预算提前跳过 + 桥预算）
- `drawing_review.py`：`budget_skip_reason` 增 `estimated_ms`，新增 `_PHASE_ESTIMATE_MS`（modelDims 120s / titleBlock 15s），按「已用 + 预计」提前跳过慢阶段——实机默认预算原先进 `modelDims` 约 110s 后被桥 120s 超时杀掉；修复后默认 `drawing_review` 20.4s 返回 partial（仅跳过 modelDims，dims/titleBlock pass）。`ops_drawing.drawing_review` docstring 同步；`regression_drawing_review_g1.py` 新增提前跳过断言（10/10 PASS）。
- 桥预算表 `swd.py`：`drawing_dimension` 60→300s、新增 `drawing_review` 300s（实机全阶段 review 126.5s、批量建尺寸 27.5s）。
- 实机验收（SW2025 SP5.0，壳体_v3 副本）：单孔 H8 `fitOnly` Ø50 → +0.039/0 等效双边；`pointMm+radiusMm` 选孔建 3.3 尺寸；4 项批量 27.5s（3 成功 + 1 超差回滚继续，snapshot 5.4s/items 14.9s/readback 7.1s）；导出失败 `dirty/needsSave/hint/suspectedText` 生效；PID 失配提示重启并 `rebind_doc:true` 重绑成功；覆写 `Ø420 通孔 90°` 归一“直径420 通孔 90度”，PDF/DXF 均导出成功且原生 Ø 与中文回读正确。

## [未发布] 2026-12-28（V3 工程图 P2：drawing_dimension 批量建尺寸与缓存优化）
- `sw_drawing_anno.py` 新增 `drawing_dimension_batch`（`sw_com` 重导出）：`drawing_dimension` 支持 `items[]` 批量模式。整批只做 1 次尺寸快照 + 1 次回读，`swInputDimValOnCreate` 只切换一次，视图句柄/可见实体表/实体几何按视图缓存，文字格式按字体缓存；单条仍复用原校验/expectMm 回读/文字归一/失败回滚逻辑。默认单项失败继续并记入 `failed`，`stopOnError:true` 遇错即停；回包 `created[{index,name,valueMm,textMm,...}]/failed[{index,code,message,rolledBack}]/timings{snapshotMs,itemsMs,readbackMs,totalMs}`。
- `_dwg_target` 新增可选 `cache`（按视图缓存实体表/变换/几何）；顺手移除 `_dwg_dim_collect` 里未使用的 `drawing_views` 预扫，单条与列表路径也少一次全视图遍历。
- `ops_drawing.drawing_dimension` 识别 `items` 并转发 `stopOnError`/顶层 view/kind/tolMm/fontName 默认值；空/非数组 items 报 `BAD_REQUEST`。`sw_dwg_dimension` 工具 schema 增加 `items`/`stopOnError`，`a` 改为非必填（单条或 items 二选一），超时 120s→300s，批量文本输出成功/失败汇总与耗时拆分。
- 回归：`regression_t42_dim_text.py` 12/12（新增批量缓存用例：3 项请求只快照/回读各 1 次、实体表枚举 1 次、3 条边几何各 1 次、文字格式 1 次、输入弹窗开关 3 次、失败项回滚并继续、stopOnError 提前停）、`regression_p9_drawing_export.py` 7/7（新增 ops 批量转发/空数组校验）、`regression_drawing_review_g1.py` 10/10、`regression_tolerance_t25.py` 7/7 PASS；`contract.py --check` OK（工具 103 / op 143 不变）。

## [未发布] 2026-12-28（V3 工程图 P1：选孔提示固化、导出失败脏标、review 预算降级）
- `sw_drawing_anno.py` 的 `PICK_AMBIGUOUS` 文案补同径整圆/多孔写法：`{pointMm:[圆心x,圆心y], radiusMm:半径}`（`radiusMm` 容差 0.15 mm，取回包 `centerMm/radiusMm`）；`drawing_dim.js` 的 `sw_dwg_pick` 描述/输出（打印 `centerMm`）/footer 与 `sw_dwg_dimension` 的 `a` 参数描述同步。
- `drawing_export` 失败时 `SwError.data` 带 `{format,path,errors,warnings,dirty,needsSave:true,hint,suspectedText}`（dirty 读 `GetSaveFlag()`，异常保守 True）；`sw_dwg_export` 渲染 `dirty`/`needsSave`/`hint`/疑似标注，提醒修复后补 `save`。
- `drawing_review.py` 新增 `budget_skip_reason` 与 `budget_ms` 参数（ops 默认 80000，0=不限）：视图/尺寸主检查始终跑，超预算跳过慢阶段 `modelDims`/`titleBlock`，回传 `timing{elapsedMs,phasesMs,budgetMs,skippedPhases,partial}` 与 `summary.partial/skippedPhases`；`modelDims` 采集异常降级；`sw_dwg_review` schema 加 `budgetMs`、JS 超时 90s→180s、文本输出 partial/跳过阶段提示。
- 回归：`regression_t42_dim_text.py` 11/11（PICK_AMBIGUOUS 含 pointMm/radiusMm 断言）、`regression_drawing_review_g1.py` 10/10（超预算跳过 modelDims 的 partial 用例）、`regression_p9_drawing_export.py` 6/6（导出失败 dirty/needsSave/hint/suspectedText 用例）、`regression_tolerance_t25.py` 7/7 PASS；`contract.py --check` OK（不改工具/op 计数）。

## [未发布] 2026-12-28（V3 工程图 P0：文本 PDF 安全 + 单孔 H8 等效）
- `sw_dwg_tolerance` / `drawing_tolerance` 支持单孔公差带：`fitOnly:"H8"`、只给 `hole:"H8"` 不传 `shaft`、或 `fit:"H8"` 单代号；省略 `nominalMm` 时先按尺寸当前值读取，再查 GB/T 1800.2 转等效双边上下偏差写入（Ø30 +0.033/0、Ø40/Ø50 +0.039/0、Ø145 +0.063/0），回包 `equivalent` 与 `gb.singleZone` 标明等效关系；`sw_dwg_tolerance` 工具 schema 增 `fitOnly`。
- `drawing_dimension` 的 `text` 整条覆写自动把字面 `Ø/Φ/⌀/∅`、`°` 与 `%%c/%%d` 转中文“直径/度”，避免 SW 原生 PDF 导出 `EXPORT_FAILED` error 1；回包 `dimensionText.pdfSafeReplacements` 记录替换次数。
- `drawing_export` PDF 失败时调用 `drawing_pdf_text_risks` 扫描高风险文字，在 `EXPORT_FAILED` 文案里直接列出疑似标注名/字段/建议文本；保守规则不误报原生 `Ø` / `3×Ø` prefix。
- `sw_dwg_dimension` 工具 schema 补 `prefix/suffix/text`（此前 Python op 支持但 MCP schema 未暴露）。
- 回归：`regression_t42_dim_text.py` 11/11、`regression_tolerance_t25.py` 7/7、`regression_p9_drawing_export.py` 5/5 PASS；`contract.py --check` OK（不改工具/op 计数）。

## [未发布] 2026-12-28（T40 自审 golden 闭环：自生成 PDF/DXF 样例 + 批注图）
- 新增离线回归 `scripts/regression_gb_golden.py`（37/37 PASS，`--keep` 落样到 `work\gb-golden`）：用 pymupdf 手绘 A3 合规基线 + 10 个故意违规 PDF 变体（旧标准粗糙度、文字倒置、出框、缺中心线、粗细线比、文字重叠、非国标字体、乱码 `□`、第一角投影反向、封闭尺寸链），再用零依赖手写 ASCII DXF 造 1 基线 + 8 变体（单图层、零长度线、重复线、文字倒置、旧标准粗糙度、缺 Ra、缺中心线层、文字重叠）；基线断言 0 error/0 issue，违规变体断言“命中预期码 + 无额外误报”，并断言两份批注 PNG 真的画出彩色框（彩色像素计数）。语义必然共存的连带码（单图层必然缺中心线层）走 `ALLOW_EXTRA` 白名单，不按误报处理。
- 修 `gb_vector_audit.render_dxf_audit_overlay` 硬依赖 `ezdxf`：此前没装 ezdxf 时批注图直接抛 `AttributeError`，与“零依赖兜底”承诺不符；现与 `audit_dxf` 共用 `_open_dxf_doc()`（ezdxf 优先、缺失回落 `gb_dxf_reader`），并补 `_polyline_pts()` 兼容 ezdxf `vertices` 与零依赖 `dxf.points`。
- 补 DXF 问题的 `bbox_mm`：`DXF_ZERO_LENGTH`/`DXF_DUPLICATE_LINE`/`DXF_SINGLE_LAYER` 此前 `bbox_mm=None`，批注图无框可画（出图只有原图）；现在分别给首个零长点、首组重复线坐标、全图几何范围。
- 样例 PDF 用 `doc.subset_fonts()` + `garbage=3,deflate=True` 保存：单个样例从 ~10 MB（整份仿宋嵌入）降到 ~10 KB，22 个样例合计 338 KB，回归更快也不占工作区。
- 回归：`regression_gb_golden.py` 37/37、`regression_gb_vector_audit.py` 6/6 PASS；`contract.py --check` OK（103 工具 / 142 op，未新增工具/op）。
- **排版模板参考（T40 最后一项，同日收口）**：新增 `docs/skills/sw-forge/references/drawing-layout-gb.md`——把工程图标注排版铁律整理成「版面/尺寸链/孔螺纹键槽/GD&T/表面结构/典型件」六段判定口径 + 现行国标 vs 废止对照 + 出图前 12 项勾选（T27–T29 直接用）+「谁能自动判、谁只能人工」分层；并给 `gb_tables.py`/`gb_templates.py` 取舍结论（`lookup_iso_tol`/`lookup_keyway` 已等价、齿轮参数表自洽校验归 T29、`draw_*` 绘图不搬）；SKILL.md 路由表加一行指向该文档。**T40 至此关闭**（64/64 规则 + 自审 golden + 排版模板参考，全部离线可复跑）。

## [未发布] 2026-12-28（T42 实机复验：候选降噪）
- 实机复验（`测试_画图验收_01`，由 `3D18-H04_v3` 复制）发现候选里混入基准面偏移 55/785.398、圆周阵列周长 6283.19、圆角 R10/R4：这些不是“该标没标”的图面尺寸。`_collect_model_dims` 现按宿主特征跳过参考几何（`RefPlane/RefAxis/Origin/...`）、圆角/倒角、阵列/镜像驱动参数，结果记在 `modelDims.skipped{reference,fillet,pattern}` 与 `skippedNote`，`checks.missingDims` 候选只留真需要标注的项。
- 回归：`scripts/regression_t42_missing_dims.py` 5/5 PASS（新增 `_non_drawing_host_reason` 用例）。

## [未发布] 2026-12-28（T42：drawing_review 缺标候选清单）
- `drawing_review` 新增 `checks.missingDims`：把模型侧清单（`_collect_model_dims` 现同时返回 `holesMm` 圆柱面按直径计数与 `threads` CosmeticThread 规格计数）与图面尺寸文字（`texts` + `valueMm`）做差集，输出 `candidates[{kind:hole|thread|dimension,label,valueMm,count,dimName,feature,marked,priority,reason,suggest}]` 与 `total/truncated/toleranceMm/drawingTokens`；有缺项时附 `MISSING_DIM_CANDIDATES` WARN（不升 ERROR，`summary.passed` 不受影响）。
- 纯规则实现在 `packages/core/py/drawing_missing_dims.py`：`tokenize_texts` 识别 `Ø/R/M` 与裸数字（`3×M8` 取数量 3、`4xM8` 也认），`missing_candidates` 先报孔/螺纹（priority 1）再报模型尺寸（已标记 priority 2、未标记 3），M8 螺纹孔壁不再重复报 `3×Ø8`；候选里的 `suggest` 只给 `drawing_pick`+`drawing_dimension` 的建议形状，**不自动补标**。
- `ops_drawing.drawing_title` 的 `scale` 改收数值或 `"1:2"` 字符串（走 `sw_com.drawing_set_sheet_scale` 的整数分子/分母修复，见 core CHANGELOG）。
- 回归：新增 `scripts/regression_t42_missing_dims.py` 5/5 PASS；`regression_t42_dim_text.py` 10/10、`regression_drawing_review_g1.py` 9/9、`regression_p9_drawing_export.py` 5/5 全 PASS。**实机验收：通过**（2026-12-28：A2/1:1 实机图纸上 `holesMm`/`threads` 正常读出，候选 12 条里 5 条是驱动参数，降噪到 7 条；跳过计数经 `checks.missingDims.skipped{reference:2,fillet:2,pattern:3}` + `skippedNote` 对调用方可见（`f8ef0c3`），此前只存在于内部 `modelDims`、对外不可见）。

## [未发布] 2026-12-26（P9：工程图视图清单与 SVG 导出）
- `drawing_review` 顶层新增 `views`、`checks.viewList`：逐视图输出 `name/type/typeName/kind/positionMm/centerMm/outlineMm/scale/scaleRatio/useSheetScale/orientation/annotationCount/dimCount`；`sw_dwg_review` 文本同步打印视图清单；纯离线 `build_report` 兼容旧输入（缺 `positionMm` 时从 `centerMm` 回退）。
- `drawing_export` / `sw_dwg_export` 新增 `svg` 格式：SW `SaveAs` 先导临时 DXF，再由新增纯标准库 `dxf_svg.py` 转独立 SVG（支持 LINE/CIRCLE/ARC/LWPOLYLINE 凸度/SPLINE/ELLIPSE/SOLID/TEXT/MTEXT/HATCH 边界/INSERT/DIMENSION 块展开，自动包围盒与 mm 尺寸）；临时 DXF 用后清理，不改变 `sw_document.save_as` 原生白名单。
- 扩展 `gb_dxf_reader.py`：补 CIRCLE/ARC/ELLIPSE/SPLINE/POLYLINE/SOLID 几何属性与 DIMENSION 块名，保持原审图调用兼容。
- 离线回归 `scripts/regression_p9_drawing_export.py` 5/5 PASS、`regression_drawing_review_g1.py` 8/8 PASS；实机导出 SVG/视图书签字段待 SolidWorks 空闲补验。

## [未发布] 2026-12-26（T40 第五批：C/D 类离线矢量与位图全量本地适配，64/64 收口）

- 新增离线审图模块：
  - `gb_vector_audit.py`：矢量 PDF / DXF 审图引擎，覆盖 C 类 41 条规则的本地实现；复用 `gb_check.lookup_iso_tol`；可选依赖 PyMuPDF/ezdxf/Pillow，缺失时按需报错；
  - `gb_image_audit.py`：位图 / 扫描件 PDF 离线审图，覆盖 D 类 4 条规则（低分辨率、模糊/低对比、彩色/拍照偏色、位图需视觉复核）；
  - `gb_common.py`：共享图幅表、线段裁剪、字体探测与 DXF 块展开；
  - `gb_dxf_reader.py`：零依赖 ASCII DXF 读取器，供无 ezdxf 环境兜底（LINE/TEXT/MTEXT/LWPOLYLINE/CIRCLE/ARC/ELLIPSE/HATCH/DIMENSION/INSERT 块展开）。
- 本地补强：`PROJECTION_SYMBOL_ERROR` 实现标题栏第一角投影符号矢量几何检查（左小右大圆台 + 右侧同心圆，反向/镜像报 ERROR）；`FONT_GLYPH_MISSING` 增加纯标准库 TTF/TTC cmap（format 4/12）兜底；`TEXT_OVERLAP` 等 PDF 碰撞检测与离线审图口径一致。
- `ops_gb.py` / `gb.js`：`drawing_check` / `sw_dwg_check` 新增可选 `file`（与 `texts/keyway` 二选一）与 `tilesDir`，按 `.pdf/.dxf/位图` 分发；缺文件 `FILE_NOT_FOUND`、格式不支持 `UNSUPPORTED_FORMAT`、缺依赖 `DEPENDENCY_MISSING`、与文本参数混传 `BAD_REQUEST`；文件模式返回统一 `summary/issues` 结构并由 JS 格式化。不新增工具/op，计数仍 101 工具 / 140 op。
- 新增离线回归 `scripts/regression_gb_vector_audit.py`（6/6 PASS）：64 规则码实现覆盖、字体 cmap 兜底、PDF 投影符号正反例、DXF 兜底读取、位图 D 类 4 规则、`drawing_check` 文件模式错误分支；并复跑 `regression_gb_check.py` 9/9 PASS。
- 至此 64 条规则码（A 类 19 + 本地 `HARDNESS_NOTATION`、B 类 0、C 类 41、D 类 4）全部在本地离线落地。

## [未发布] 2026-12-26（T40 第四批：GD&T 未声明基准，纯文字/声明层收口）

- `gb_check.py`：纯文字/声明规则 19 类 → 20 类，补入最后一个纯文字/声明规则 `GDT_UNDEFINED_DATUM`（WARN）：新增可选 `gdtRefs`（公差框格基准引用，`["A"]` / `["A-B"]`），与 `datums` 同时明确传入时逐项核对，引用未声明基准报 WARN；`datums` 显式给 `[]` 表示图面无基准，缺任一输入保持沉默；非纯基准引用条目跳过不猜。
- `ops_gb.py` / `gb.js`：`drawing_check` / `sw_dwg_check` 透传 `gdtRefs`，并保留 `datums` 未传与显式空列表的语义区别。不新增工具/op，契约计数不变。
- 至此 64 项中 A/B 纯文字/声明项全部落地：20 类函数 = 19 个既有规则码 + 本地 `HARDNESS_NOTATION`，B 类清零；C 类 41 离线矢量、D 类 4 仅位图留白名单。离线回归 `scripts/regression_gb_check.py` 9/9 PASS；`regression_tolerance_t25.py` 6/6 PASS、`contract.py --check` OK。

## [未发布] 2026-12-26（T40 第三批：乱码与剖视配对）

- `gb_check.py`：纯文字/声明规则 17 类 → 19 类，补入剩余可离线做的 2 类：
  - `GARBLED_TEXT`（ERROR）：文本含 `\ufffd` 或非“数字前”的 `□` 占位符（`□ 5` 不报）。
  - `SECTION_UNPAIRED_LABEL`：新增可选 `sectionViews`（剖视图标题如 `A—A`），明确传入时与 `sections`（剖切符号字母）双向配对——只有剖切符号缺标题为 WARN，只有剖视图标题缺剖切符号为 ERROR；不传 `sectionViews` 保持沉默，兼容既有调用。
- `ops_gb.py` / `gb.js`：`drawing_check` / `sw_dwg_check` 透传 `sectionViews`；`sections` 语义明确为剖切符号字母（兼容旧传 `A—A`）。不新增工具/op，契约计数不变。
- 离线回归 `scripts/regression_gb_check.py` 8/8 PASS；`regression_tolerance_t25.py` 6/6 PASS、`contract.py --check` OK。

## [未发布] 2026-12-26（T40 第二批纯文字规则补缺）

- `gb_check.py`：纯文字规则 14 类 → 17 类，补入另 3 类不依赖几何的规则：`TOLERANCE_ORDER_ERROR`（内联括号上下偏差颠倒，ERROR；与 ISO 查表值不符互斥，避免叠加 WARN）、`ROUGHNESS_EXTRA_PARAM_ALONE`（Rsm/Rmr(c) 缺 Ra/Rz 等高度参数）、`ROUGHNESS_OLD_STANDARD`（“其余”仅在与粗糙度线索同现时判定，避免误伤“其余倒角”）。
- 新增/更新离线回归 `scripts/regression_gb_check.py` 7/7 PASS；不新增工具/op，仍零第三方依赖、不碰 SolidWorks。

## [未发布] 2026-12-26（T40 第一批纯文字规则补缺）

- `gb_check.py`：纯文字规则 9 类 → 14 类，补入其中不依赖几何的 5 类：旧布氏硬度代号（`HARDNESS_SYMBOL_OUTDATED`，HBw/HBS/裸 HB）、调质 + 高 HRC 矛盾（`HEAT_TREAT_CONFLICT`）、未注倒角/粗糙度主语歧义（`ROUGHNESS_NOTE_AMBIGUOUS`）、非圆柱/非空间轴线公差带误加 Φ（`GDT_INVALID_DIAMETER_PREFIX`）、盲螺孔底孔深 ≤ 有效螺纹深（`THREAD_DEPTH_CONFLICT`，同一字符串内）。
- 同批扩展 `DIM_SYNTAX_ERROR`（重复 Φ、`Φ…×Φ`、非法 `RS8`/`RR8` 前缀、裸 `+0`/`-0`，保留小数数量与旧 `check_decimal_qty` 兼容名）和 `check_outdated`（补 GB/T 1182-2008、连字符数量注法 `4-Φ7`）。
- 新增离线回归 `scripts/regression_gb_check.py` 6/6 PASS；既有 `regression_tolerance_t25.py` 6/6 PASS、`contract.py --check` OK。不新增工具/op，仍零第三方依赖、不碰 SolidWorks。

## [未发布] 2026-12-25（T26 表面粗糙度与基准标注 · SW2025 SP5.0 实机验收通过）

- 新增 op `drawing_roughness` / `drawing_datum` 与 JS 工具 `sw_dwg_roughness` / `sw_dwg_datum`：
  - `sw_dwg_roughness`：`action=add/list/delete`；`ra`（如 `3.2` → `"Ra 3.2"`）或 `text`，`symbolType=basic/machining/no_machining`；给 `target`（`sw_dwg_pick` 的边选择器）时挂边并带引线，不给时建独立符号并必须给 `positionMm`；写后回读文本/类型/挂接/位置，不一致或 `SetPosition` 失败自动回滚并报 `ANNOT_READBACK_MISMATCH` / `ANNOT_POSITION_FAILED`。
  - `sw_dwg_datum`：`action=add/list/delete`；`label` 默认 `A`，支持 A/B/C 等 1-4 位字母数字；必须给 `target` 选视图边，`InsertDatumTag2()` 后 `SetLabel` 并回读 `GetLabel`；`positionMm` 可选（挂接标签受边约束，实际落点以回包为准）。
  - 删除统一用 `IAnnotation.Select2(False, 0)` + `EditDelete()`；列表出口剥离内部 COM 引用。
- `packages/core/py/sw_com.py`：实机校准 `InsertSurfaceFinishSymbol3`（LocX/LocY 常落原点，必须 `Annotation.SetPosition` 摆位）、`InsertDatumTag2`、`ISFSymbol.GetText(5)`、`IDatumTag.GetLabel/SetLabel`、挂接符号/基准随视图移动、`Annotation.SetPosition` 对基准标签的边约束。
- SW2025 SP5.0 实机验收（本机 SW2024 已软封）：独立 Ra 3.2（basic）、挂边 Ra 1.6（machining）、默认落点 Ra 0.8（machining）与基准 A/B/C 创建/清单回读通过；PDF 文本与图面可见；移动 `工程图视图1` (+10,+5)mm 时挂接粗糙度与基准同量跟随，图纸1 独立符号与另一视图基准不动；删除挂接符号与基准后清单数量 3→2、PDF 同步消失。
- 离线回归 `scripts/regression_annotation_t26.py` 4/4 PASS；支持等级 `drawing_roughness` / `drawing_datum` / `sw_dwg_roughness` / `sw_dwg_datum` 升 stable。

## [未发布] 2026-12-25（T25 尺寸公差与配合标注 · SW2025 SP5.0 实机验收通过）

- 新增 op `drawing_tolerance` 与 JS 工具 `sw_dwg_tolerance`：给工程图已有尺寸对象写/读/清除公差（`IDimensionTolerance`）：`symmetric`（±value）/ `bilateral` / `limit` / `fit`（H7/g6，可 `fitMode=symbolOnly`）/ `basic` / `clear`；写后强制回读，不一致尝试恢复原公差并报 `TOL_READBACK_MISMATCH`。
- 新增纯函数模块 `packages/drawing/py/tolerance_spec.py`：入参归一化 + GB/T 1800.2 配合极限偏差/间隙过盈范围（复用 `gb_check.lookup_iso_tol`，查不到不猜）。
- `packages/core/py/sw_com.py`：新增 `drawing_tolerance()`，按 FullName 定位尺寸，读写 `dim.Tolerance`；上下偏差内部按米写入、回包按 mm。
- SW2025 SP5.0 实机验收（本机 SW2024 已软封）：对称/双向/极限/配合写入回读、basic/clear、PDF 导出不丢（对称/双向/极限/配合四类及右侧视图均在）、`drawing_dimensions move` 移动 120 尺寸后 `±0.05` 同点跟随；发现 `swTolFITTOLONLY(9)` 在普通尺寸 PDF 中不显示 H7/g6，已把 `fitMode=symbolOnly` 改走 `swTolFIT(7)` 并补 type=7 回读（PDF 恢复显示 H7/g6）。
- 离线回归 `scripts/regression_tolerance_t25.py` 6/6 PASS；支持等级 `drawing_tolerance` / `sw_dwg_tolerance` 升 stable。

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
