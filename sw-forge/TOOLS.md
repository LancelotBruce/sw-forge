# 工具一览

2026-12-22 · sw-forge 八包 **108 个注册工具**（core 32 / feature 25 / surface 8 / mesh 13 / param 5 / drawing 21 / sheetmetal 1 / analysis 3）· 桥 **154 个 op**（46 个只有 op：`mesh_to_surface` 封存 + `ref_trace` / `ref_overlay` 纯图像 + `win_frame` 窗口控制〔12-21 加，K5〕 + `diag_tint` / `diag_clear` 诊断着色与清色〔12-26 加，面/体临时上色做分面校验、交付前扫描清材质覆盖并回读，走 `sw_op`〕 + `check_retention` 设计约束保留检查〔D8，12-22 加，只读遍历特征树/装配配合/外部参考，统计有效引用计数并列出失效配合、断链参考与错误特征，走 `sw_op`〕 + `doc_tree` 轻量特征树读取〔ForgeDock 动作监控左侧真实特征树，只遍历特征链不做几何诊断，走 `sw_op`〕 + `feat_delete` 删特征/草图、`feat_rename` 批量改特征/草图名、`sketch_cleanup` 清孤儿草图、`sketch_info` 草图回读、`feat_suppress` / `feat_unsuppress` 特征/草图压缩与解除压缩〔12-21 加，走 `sw_op` / `sw_feat`〕 + `feat_rib` 筋特征〔`InsertRib`，整草图/段选择、单双侧、拔模与材料侧翻转，12-26 加，走 `sw_op`〕 + `surf_planar` 平面区域、`surf_extrude` 曲面拉伸〔12-24 加，走 `sw_op`〕 + `template_reverse` 模板逆向〔12-25 待装转正，走 `sw_op`〕 + `combine` 实体布尔运算〔D4，12-21 加，add 合并 / subtract 差 / common 交，走 `sw_op`〕 + `verify_delivery` 交付证据链〔S4，12-22 加，回执哈希 + 可选关闭重开核验，走 `sw_op`〕 + `census` / `dev_new` / `dev_list` / `dev_close` / `dev_gate` / `journal` / `journal_mark` / `file_index` / `file_rename` / `file_folder` / `lookup_api` / `bug_report` / `study` / `ref_geometry` / `sketch_lengths`〔12-26 第二批入口瘦身：低频开发、日志、文件、运维能力从 JS 工具下沉为 opOnly，参数与功能不变，走 `sw_op` / `sw_call_tool`〕 + `selftest` / `health_check` / `recover` 自检、只读诊断与安全无损恢复〔D7/G3，12-22 加，走 `sw_op` / HTTP；配套 `scripts\doctor.py` 只读体检 S5〕 + `doc_delete` + `final_rebuild` + `body_isolate` + `clearance_scan` + `fit_audit` + `probe_fit` + `ray_fit` + `reverse_compare`）· 五包版本 **0.2.3** · 真机 SW2024 验收结论 · 28 条金样本全 PASS

> **工具改名（2026-12-26，第一批工具治理）**：只修正有歧义的 JS 工具名，op 名、参数与功能均不变，数量仍为 114 工具 / 137 op。`sw_feat_hole_wizard` → **`sw_feat_hole_simple`**（仅 front 平面简单圆孔）；`sw_feat_hole_toolbox` → **`sw_feat_hole_wizard`**（SolidWorks Toolbox 异型孔向导）；`sw_feat_hole_toolbox_table` → **`sw_feat_hole_wizard_table`**（GB 紧固件索引表）；`sw_forge_measure` → **`sw_forge_measure_mesh`**（离线 STL 网格测量；SW 质量属性仍用 `sw_forge_mass_properties`）。旧 JS 工具名不保留别名，MCP 仍走 op 名（`feat_hole` / `hole_wizard` / `hole_wizard_table` / `measure` / `inspect`）。

> **T14 视觉预检（2026-12-26）**：所有 op（含写 op 与 `plan:true`）可带可选控制字段 `capabilities:{vision:"yes"|"no"|"delegated", reviewer?, sw_bridge?, shell?}`，开工卡也可写 `capabilities` / `references`（图片或 PDF 输入）。缺省不阻塞老调用、不进 handler / `plan_digest`；输入含图片/PDF 时回包挂 `data.visionPreflight`。建模写 op 命中看图任务且 `vision=no` 时回 `NEEDS_VISION`（`blocked:true`/`retryable:false`，附 `data.visionPreflight`），纯文本模型停在索要尺寸表/委托 reviewer/`ref_trace` 视觉委托；`ref_trace` / `ref_overlay` / `reference_check` 允许 `vision=no` 作为离线视觉工具代看。`ref_trace` T6 plan 增 `dimension_ledger`（`exact`/`inferred`/`designer-choice`/`unsupported`）、`dimension_ledger_summary` 与 `marker_only`（`executed:false`）。不新增工具/op。

> **草图工具完善第 3+4 步（2026-12-24）**：`sketch` / `sketch_face` / `build` 的 `dimensions[]` 支持 `arc_end_condition`（`{"index":1,"condition":"min"}`，index 1=起点端/2=终点端，condition=`none`/`center`/`min`/`max` 或 `0..3`），建尺寸后调 `IDimension.SetArcEndCondition` 并回读 `GetArcEndCondition`（回包 `items[].arcEndCondition` 与顶层 `arcEndConditionApplied`）；`capture` 新增 `scope=viewport`（默认）/`window`（SolidWorks 主窗整窗）/`statusbar`（底部状态栏，`status_height` 默认 140，`settle_ms` 默认 300），整窗/状态栏模式不会进/退草图编辑态，用于验收右下角“完全定义/欠定义”。不新增工具/op。

> **草图工具完善第二批（2026-12-24）**：① 点级草图约束——`constraints[]` 的 `a`/`b` 除实体下标/`{index,seg}` 外，还支持点引用 `{"point": i}`（`GetSketchPoints2` 下标 0 起）、`{"point":[x,y]}`（草图局部 mm，容差 `tolerance_mm`/`tol` 默认 0.05）、`{"center_of": 实体引用}`（圆/弧圆心）、`{"endpoint_of": 实体引用, "which":"start"|"end"}`；新增 `coincident`（`sgCOINCIDENT`），配合 `fix` 可固定到点、`midpoint` 可做线段-点中点约束（`sgATMIDDLE`）。`sketch` / `sw_forge_sketch_face` / `sw_forge_build` 的草图步骤 schema 已同步（`build.js` 补 `arc_end_condition`）；回包 `constraints.editState` 与 `targets` 记录点解析方式。② 草图编辑态保护——`_apply_sketch_constraints` / `_apply_sketch_dimensions` 以及 `sketch_convert` / `sketch_offset` / `sketch_mirror` 在加约束/尺寸/操作前检查 `SketchManager.ActiveSketch`，丢失时自动按已知草图名或最后草图特征重进（回包 `editState.recovered`/`editGuard` 记录），找不到可重进草图则显式抛 `SKETCH_NOT_ACTIVE`，不再静默假装成功。`symmetric` 需三个对象，暂未开放。不新增工具/op。

> **M2 计划预检（2026-12-21 实机）**：写 op 派发点新增统一两步提交闸门（`packages/core/py/plan_gate.py`，由 `forge_server.run_op` 接入）。先给 `plan:true`：只跑文档守卫 + 开工卡预检 + 静态参数校验（`build` 检查 steps 非空/≤60/步 op/草图实体等），不改模型、不保存、不跑 handler/几何断言，返回 `plan_digest`（sha256：op + 规范化 args + 目标文档 ref/title/path/盘上 size+mtime_ns + M3 身份 `{processId, configuration, updateStamp}`）。再同一 op、同一 args（去掉 `plan`）加 `plan_digest` 提交；参数、步骤顺序或目标文档变化即 `PLAN_DIGEST_MISMATCH` 且不执行。`plan` 与 `plan_digest` 同给、读 op 带控制字段均 `BAD_REQUEST`；旧调用不带控制字段完全兼容。JS `sw_forge_build` 与 MCP `sw_build` 已加 `plan`/`plan_digest`，其余写 op 通过 `/op` 或 MCP `sw_op` 通用可用。不新增工具/op，契约计数不变（96 / 108 / 3 / 12）。

> **M3 目标身份绑定（2026-12-21 实机）**：`doc_guard.py` 在 K1 的 path+size/mtime 与 `own_user_doc` 之上新增 `{PID, configuration, update_stamp}` 身份层：首次写某文档时记录 COM 实际连接的 SW 实例 PID（`ISldWorks.GetProcessID`）、活动配置名、`IModelDoc2.GetUpdateStamp` 到 `$SW_FORGE_WORK\doc-bindings.json`；之后每次写前核对，任一字段变化即 `SW_INSTANCE_MISMATCH`（`blocked:true`/`retryable:false`）并拒绝执行，不自动改连前台或其他实例。确认写当前目标时给任意写 op 加控制字段 `rebind_doc:true`（仅写 op 合法，不进 handler/计划摘要）；写成功后自动刷新绑定（含 update_stamp），`dev_close` 关闭/删除测试件时清掉对应绑定。`status` 回包新增 `document.processId`、`document.configuration`、`document.updateStamp`（无文档时 `instance.processId`）；`plan_gate.doc_binder` / 预检回包 `docIdentity` 纳入三层身份。读不到身份字段回 `SW_DOCUMENT_STATE_UNAVAILABLE`。不新增工具/op，契约计数不变（96 / 108 / 3 / 12）。

> **M4 COM 批量标志 + 写时暂停刷新（2026-12-21 实机）**：`packages/core/py/sw_com.py` 新增 `command_batch` 与 `recover_stale_batch`，由 `forge_server.run_op` 在 handler 首次连接 SW 时自动进入（不新增工具/op 或参数）：同步 op 内把 `ISldWorks.CommandInProgress` 置 True 合并连续 COM 调用；写 op（`doc_guard.is_write`）同时把目标文档活动视图的 `IModelView.EnableGraphicsUpdate` 暂停，结束时恢复并把 `GraphicsRedraw2` 重绘；退出/异常均恢复并回读，失败报 `SW_COM_RESTORE_FAILED`。桥超时硬杀子进程来不及走 finally，因此设标志前先落 `$SW_FORGE_WORK\logs\com-batch-active.json`（`SW_FORGE_COM_BATCH_FILE` 可改），下一个子进程 `connect()` 时若原写入进程已死则补恢复并回读；已有外部 `CommandInProgress=True` 不抢。离线/文件生命周期/视口/运动/工程图 op 排除（`view`、`capture`、`section`、`save`、`export`、`new`、`open`、`close`、`drawing*`、`dwg_*` 等不批量）；`SW_FORGE_COM_BATCH=0`、`SW_FORGE_COM_PAUSE_GRAPHICS=0` 可分别关闭。SW2024 SP0.1 + Python 3.12 实机 A/B（临时件 80×60×5 底板 + 3 圆柱凸台，6 轮交替，同一 `run_op`）：`param_set` 改 4 个尺寸中位 2443.07→1812.32 ms（1.35×），`inspect{features:true}` 4652.83→521.75 ms（8.92×），体积一致（27015.9289 / 35811.6812 mm³）；写时视图刷新实测 True→False→True；异常 `feat_edit NOT_FOUND` 后标志/标记已清；5 s 预算强杀长 build 后 `CommandInProgress=True`+标记残留，下一次 `status` 新子进程连接时自动恢复为 False 并清标记。不新增工具/op，契约计数不变（96 / 108 / 3 / 12）。

> **本版口径（2026-12-20 续·草图补缺）**：新增 2 个 op——`sketch_convert`（转换实体引用，core 包 `py/ops_sketch.py`）与 `sketch_offset`（等距实体，同文件），并注册 JS 工具 `sw_forge_sketch_convert` / `sw_forge_sketch_offset`（core `lib/tools/sketch_extra.js`）。桥 op **89 → 91**，对外注册工具 **86 → 88**（core 50 → 52；feature JS 工具数不变，两个新 op 的工具挂 core 的 `sketch_extra.js`）。`sketch_mirror` 同日从 feature 迁回 core `py/ops_sketch.py`（core op 51 → 54、feature op 25 → 22，总数不变），只装 core 时三个草图工具不再缺 op。实机要点：`ISketchManager.ConvertEntities()` 在本机空转，真正生效的是 `SketchUseEdge3(Chain, InnerLoops)`——外环走 `(False, False)`、内环走 `(False, True)`（**True 只出内环**，不是文档说的外环+内环一起），没选中它也返回 True，判成功只能看段数增量；等距走 `SketchOffset2(Offset, BothDirections, Chain, CapEnds, MakeConstruction, AddDimensions)`，先选源草图段（`Select4`，类型 10），空选返回 False，闭合环正数=外扩、`MakeConstruction=1` 把**源图元**变构造线、新段插在 `GetSketchSegments` 列表前面。真机验收（测试件 `测试_测试_草图转换等距_01_01`，60×30×10 板 + Ø12 圆柱合并，前视面带内环）：`sketch_convert{face_point_mm:[20,0,5], faces:[[20,0,5]], loops:"all"}` 一步新建面上草图 `草图33` 并转入 5 段（4 line 60/30 + 1 ARC 37.699 = Ø12 圆）；`sketch_offset{+2mm}` 5 → 10 段（外环 60×30→64×34、圆 r6→r8，总长 217.699→463.965）；再 `-1mm` 10 → 20 段（总长 899.363，四条环各内缩 1）；`plane:"front"` + `edges:[[30,0,5],[0,15,5]]` → 2 段 90.0 mm；`both:true` +1.5 → 6 段 270.0；`cap:1, chain:false` → +3 段（两段 ARC 4.71 帽 + 1 线段）；错误路径 `NO_TARGET`/`NO_SKETCH`/`SELECT_FAILED`/`BAD_REQUEST` 齐全，且失败后都不残留草图编辑态/基准面、体积不变。

> **本版口径（2026-12-20 核对）**：以代码为准重新点过一遍——`packages/*/lib/**/*.js` 里 `name: 'sw_*'` 唯一值 **86** 个（core 50 / feature 22 / surface 6 / mesh 3 / param 5），`ops_*.py` 里 `@op` 装饰器与 `OPS` 字典合并正好 **89** 个。（**已被上方「草图补缺」更新**：加 `sketch_convert` / `sketch_offset` 后工具 88 / op 91，core 52；本段其余核对结论仍有效。）当晚补了 5 个此前只能 `sw_op` 裸调的 JS 工具：`sw_forge_axis` / `sw_forge_section`（core）、`sw_feat_dome` / `sw_feat_sweep_cut` / `sw_feat_cosmetic_thread`（feature），桥 op 数不变。此前"73 个工具（core 43 / feature 16）"的旧口径作废（该数与自身分节计数 25/16 也对不上，逐项无法复原）；能确认的漏登 6 个已补进下表：`sw_forge_dev_new` / `sw_forge_dev_list` / `sw_forge_dev_close` / `sw_forge_dev_gate`、`sw_feat_hole_wizard` / `sw_feat_hole_wizard_table`（2026-12-26 改名后的现名）。版本一侧五包 `package.json` 与 `forge_server.VERSION` 统一 **0.2.3**，`v0.1.5` 只作历史。

> **本版口径（2026-12-19 续）**：新增 2 个只走 Python 桥、未注册 JS 工具的**纯图像参考 op**——`ref_trace`（参考图阈值/背景分割 → 连通域 → Moore 描边 → 平滑抽稀 → 模型 mm 轮廓点 JSON）与 `ref_overlay`（SolidWorks 渲染图 vs 参考图 → 轮廓提取 → 包围盒对齐 → 三栏叠图 PNG + IoU/Dice/精度/比例差 JSON）。桥 op **87 → 89**；纯图像不碰 COM，依赖 Pillow（与 `shot.py` 同款，缺装报 `PIL_MISSING`）。实测：同图自比 `IoU=1.0000`；v5 vs v6 正视 `IoU=0.9372 / Dice=0.9676 / 比例差 1.33%`；HanaGiri 护手裁切 665×610 提取单轮廓 141 点、预览通过；`FILE_NOT_FOUND` / `SEED_NOT_FOREGROUND` 均按顶层 `code` 返回。草图图元另新增 `ellipse`（见 core CHANGELOG，op 数不变）；按参考图重建外形时禁止用高密度 `polyline` 点列拟合，改用 `line`/`circle`/`arc`/`spline`/`ellipse` 真实几何图元。

> **补注口径（2026-12-14）**：原先"只有 op、没注册 JS 工具"的 12 个入口全部补成工具——`sw_forge_capture` / `sw_forge_ref_geometry` / `sw_forge_sketch_lengths` / `sw_forge_sketch_mirror` / `sw_dwg_pick` / `sw_dwg_dimension` / `sw_dwg_dimensions` / `sw_gb_lookup` / `sw_dwg_check` / `sw_doc_material` / `sw_doc_materials`（core，11 个）+ `sw_feat_mirror`（feature）。工具 61 → **73**，core 32 → 43、feature 15 → 16。参数名与 op 对齐（`capture` 用 snake：`out_width` / `hide_refs` / `ref_kinds`；`materials` 的 `list_all` 也是 snake）。

> **本版口径（2026-12-13 续，并入 v0.1.5）**：新增 `sw_feat_project_curve`（两草图求交 / 草图投到面）与 `sw_feat_split_line`（草图轮廓投到面切面）。两草图求交已实测（`曲线1`/`RefCurve`）；分割线实测箱体顶面 6→7 面、体积 160000 mm³ 不变（`分割线1`/`PLine`）。草图到面模式的几何正确性未核。
>
> **薄壁拉伸（2026-12-13）**：`sw_forge_build` 的 `extrude` 步新增 `thin` / `thickness` / `thickness2` / `thin_type`（`one_direction` 单向 / `opposite` 反向 / `mid_plane` 中面 / `two_direction` 双向） / `cap_ends`。60×40 板深 20 壁厚 2 实测：8320 / 7680 / 8000 /（双向 2+1）12240 mm³，误差 0.000；`G27` 四档合计 36240 mm³ 入基线。<br>**薄壁切除（同日续）**：`cut` 步同样支持 `thin` / `thickness` / `thickness2` / `thin_type`，走 `FeatureCutThin2`（29 参、无 `Merge`、首参 `Sd` 必须 True）。60×40×20 基体顶面 30×20 矩形、壁厚 2、切深 10 实测切除量 2160 / 1840 / 2000 /（双向 2+1）3120 mm³，剩 45840 / 46160 / 46000 / 44880，误差 0.000；`G28` 单向向外剩 45840 mm³ 入基线。
> core 包工具数 26 → 32：`sw_doc_get_props` / `sw_doc_set_props` / `sw_dwg_bom` / `sw_dwg_read_bom` / `sw_dwg_sheet` / `sw_dwg_detail_view` 六个是 12-13 新增，旧文里的 55 已作废。

> **本版口径（2026-12-11，v0.1.5）**：新增 `dfm_review` / `dfm_profiles`（工艺自检，内置 4 档）、`hole_std` / `hole_table`（参数化标准孔，替代 HoleWizard5；`autoDimension` 默认开、GB/T 70.3 锥沉孔 `countersink`）、`thread` / `thread_table`（实体内外螺纹）、`sw_dwg_title` / `sw_dwg_annotate` / `sw_dwg_section` / `sw_dwg_export`（工程图标题栏/尺寸导入/剖视/DXF·DWG 导出）；`assembly` 的 mate 支持实体面。
> 金样本 `tests/golden` **28 条**（G01–G28，含 G27 薄壁拉伸四档、G28 薄壁切除四档）；`baseline.json` 28 条齐全，不再有"PASS 但没基线"的缺口。最近一次全量连跑是 12-11 的 19/19（209.2 s），G20–G27 为逐例/分组入的基线。
> **材料与截图（2026-12-13 续）**：新增 5 个只走 Python 桥、未注册 JS 工具的 op——`material`（指派材料）、`materials`（材料库诊断/近似名）、`capture`（宽幅单视角截图）、`ref_geometry`（参考几何显示开关）、`sketch_lengths`（草图段长求和，API 米 → ×1000 mm）。
> **工程图 2D 标注（2026-12-13 续）**：新增 3 个只走 Python 桥、未注册 JS 工具的 op——`drawing_pick`（视图内可见实体拾取）、`drawing_dimension`（同源双实体建尺寸 + 值自检回滚）、`drawing_dimensions`（列/删/移已有尺寸，含图纸视图）。详见 `packages/core/CHANGELOG.md` 的「工程图 2D 标注 P0」段与 G29。
> **国标文本核查（2026-12-13 续）**：再新增 2 个只走 Python 桥、未注册 JS 工具的 op——`gb_lookup`（GB/T 1800.2-2020 极限偏差 / GB/T 1095-2003 键槽剖面查表）、`drawing_check`（标注文本国标核查，ERROR/WARN/INFO 清单）。零第三方依赖（纯 `re`），不碰 SolidWorks。**只判文字层**：文字压线/线宽分层/粗糙度符号朝向不判——SW 导出的 PDF 上实测 `thick_lines=0`、`roughness_symbols_detected=0`、白底遮罩为 0，硬判一张图会吐 24 条假 ERROR。
> **国标离线审图全量落地（2026-12-26 T40 C/D 收口）**：提供矢量/位图审图模块，64 条规则码全部落地——纯文字/声明 20 类 + 离线矢量 41 条（PDF/DXF）+ 位图 4 条。`drawing_check` / `sw_dwg_check` 新增 `file`（与 `texts/keyway` 二选一）与 `tilesDir`：`file` 模式按后缀分发 `.pdf`（PyMuPDF）、`.dxf`（有 ezdxf 优先，否则内置纯标准库 ASCII DXF 读取器）、位图/扫描 PDF（Pillow+numpy+PyMuPDF）；缺可选依赖返回 `DEPENDENCY_MISSING`，不支持的格式返回 `UNSUPPORTED_FORMAT`。`PROJECTION_SYMBOL_ERROR` 本地补了标题栏第一角投影符号矢量几何检查（左小右大圆台 + 右侧同心圆）；纯标准库解析 TTF/TTC cmap 兜底 `FONT_GLYPH_MISSING`。不新增工具/op 计数。
> 桥 op **154 个**（2026-12-22 加 `selftest` / `health_check` / `recover` 等；完整口径以 `contract.json` 为准）。101 个注册工具与 140 个 op **不是一一对应**：工具层按包注册且名称与 op 不同名（`sw_forge_mass_properties` ↔ `inspect`、`sw_dwg_view` ↔ `drawing`）；39 个只有 op 的入口一律走 `sw_op` / `sw_call_tool` 兜底（名单见文首），其中 15 个开发/日志/文件/运维 op 为 2026-12-26 第二批入口瘦身从 JS 工具下沉。
>
> **单一契约（2026-12-21，K2）**：工具 / op / MCP 工具的唯一同源账本是仓库根 `contract.json`（由 `scripts\contract.py` 从代码扫描生成，纯标准库、任意 Python 3.9+ 可跑）：`ops`（137 个，名字/包/文件/摘要）、`tools`（99 个，名字/包/文件/调用的 op）、`mcpTools`（3 个）、`opOnly`（38 个）、`counts.byPackage`。`python scripts\contract.py --check` 校验契约与代码一致，并核对 README / TOOLS / SKILL 三份文档的计数、「只有 op」名单、TOOLS 工具清单覆盖与 SKILL op 覆盖；`--sync` 重写契约并把三份文档里的计数改对（名单缺新名字时如实报错不代写）。新增 op 只改 `ops_*.py` 一处再跑 `--sync`。

> **本版口径（2026-12-10）**：`pick` 选边重写为单次 `SelectByRay` + 选择集计数（旧的"92 条"是拿 True 累加、等于文档边数）；
> `param_set` 回包带上包围盒前后值；`feat_pick` 回包带上每条边的中点与长度；`dimension` 支持 `sketch` 指定草图；
> 文档级参数同时接受 camelCase 与 snake_case（`readOnly` / `read_only` 都行）；`param_equation` 已实测可用。

> **版本口径（2026-12-11 发布 v0.1.5）**：五包统一 `0.1.5`。0.1.4 之后的改动（`readOnly` 别名、`dimension.sketch`、`param_set` 包围盒回包、`feat_pick` 边明细、装配实体面、工程图四件、孔径标注闭环、GB/T 70.3 锥沉孔、DXF/DWG 导出）全部并入本版。四个扩展包的内部 peer 由 `^0.1.4` 改为 `workspace:*`（pnpm 离线可解析，`pnpm publish` 时自动转回实际版本），并新增 `pnpm-lock.yaml` / `pnpm-workspace.yaml`。
>
> **计数口径（2026-12-10 核）**：对外注册工具 **42 个**（core 19 / feature 9 / surface 6 / mesh 3 / param 5，`mesh_to_surface` 封存未注册）；桥合并的 op 是 **43 个**（core 19 含 `journal`/`journal_mark`、feature 9、surface 6、mesh 4、param 5）。两者不是一回事，验收判据看 43。



---


<!-- support-levels:start -->
> **支持等级（自动生成，源 `packages/core/py/support_levels.py`）**：工具 stable 91 / beta 17 / experimental 0 / deprecated 0 · op stable 121 / beta 32 / experimental 1 / deprecated 0 · 合计 stable 212 / beta 49 / experimental 1 / deprecated 0；非 stable 项调用成功回包追加 `warning`（不改变 `ok`/`data` 主结构）。
> 非 stable：`blender_convert`(beta)、`body_isolate`(beta)、`cad_to_mesh`(beta)、`clearance_scan`(beta)、`diag_clear`(beta)、`diag_tint`(beta)、`doc_delete`(beta)、`drawing_tech_requirements`(beta)、`dwg_balloon`(beta)、`feat_edit`(beta)、`feat_flex`(beta)、`feat_rib`(beta)、`feat_sweep_cut`(beta)、`final_rebuild`(beta)、`fit_audit`(beta)、`import_step`(beta)、`mesh_components`(beta)、`mesh_convert`(beta)、`mesh_repair`(beta)、`mesh_shape_compare`(beta)、`mesh_slice`(beta)、`mesh_to_surface`(experimental)、`mesh_tooth_profile`(beta)、`mesh_views`(beta)、`motion`(beta)、`probe_fit`(beta)、`ray_fit`(beta)、`ref_overlay`(beta)、`ref_trace`(beta)、`reference_check`(beta)、`reverse_compare`(beta)、`sw_blender_convert`(beta)、`sw_cad_to_mesh`(beta)、`sw_dwg_balloon`(beta)、`sw_dwg_tech_requirements`(beta)、`sw_feat_edit_feature`(beta)、`sw_feat_flex`(beta)、`sw_feat_sweep_cut`(beta)、`sw_forge_motion`(beta)、`sw_import_step`(beta)、`sw_mesh_components`(beta)、`sw_mesh_convert`(beta)、`sw_mesh_repair`(beta)、`sw_mesh_shape_compare`(beta)、`sw_mesh_slice`(beta)、`sw_mesh_tooth_profile`(beta)、`sw_mesh_views`(beta)、`sw_reference_check`(beta)、`template_reverse`(beta)、`win_frame`(beta)。
<!-- support-levels:end -->

## 工具清单

### core — `sw-forge`（30 个注册工具；另 15 个开发/日志/文件/运维 op 已下沉为 opOnly，见文首名单）

| 工具 | 能干什么 |
| --- | --- |
| `sw_forge_status` | 查桥、查 SW、查当前文档；带已开文档清单（配置/单位/材质/路径/更新摘要）与 SW 占用内存 |
| `sw_doc_units` | **文档单位读写（P1）**：内部 op `units`，走文档级 `GetUnits/SetUnits/GetAngularUnits/SetAngularUnits`；只读或写线性单位（mm/cm/m/in/ft/ft-in/angstrom/nm/micron/mil/uin）、角度单位（deg/deg_min/deg_min_sec/rad）、`decimals`/`angularDecimals`（0–8）、`linearFormat`（decimal/fraction）、`fractionDenominator`（1–256）、`roundToFraction`；写成功置脏，保存后持久化；不改 SW 全局单位设置 |
| `sw_forge_measure_mesh` | **离线 STL 网格测量（D3，2026-12-21；P5 扩展 2026-12-26）**：只读 STL（SolidWorks 文档先 `sw_forge_export` 导出 STL），不连 SW、不占实机窗口。`kind=angle` 测两方向/两直线/探针最近面法向的角度（angleDeg/acuteDeg/supplementDeg）、直线距离、公法线、交点；`kind=gap` 测两 STL 最接近距离与最近点对（每侧最多 2 万顶点，AABB 剪枝）；`kind=thickness` 测射线穿过 1~2 个实体的材质段/段间间隙/最薄壁厚（25 探针投票避开接缝漏交）；`kind=closest` 测点到 STL 表面最近点（≤5000 点）；`kind=distance` 测两点距离/分量差/中点；`kind=part` 测网格体积/表面积/质心/包围盒/水密/边界边/非流形边/壳体数/Euler 特征/genus；`kind=section` 测平面截面闭合环/孔心/孔距/面积/周长（`includeSvg` 可选 SVG）。结果带 `watertight` 与 `warnings`；几何内核 `mesh_geom.py` 只依赖 numpy；截面数据来自导出 STL 而非 SolidWorks 视图对象 |
| `sw_forge_library_part` | **本地标准件实体库（D9，2026-12-21）**：随包 99 规格 / 14 族 ISO/DIN 常用件（螺栓/螺钉/螺母/垫圈/挡圈/键/销/轴承/O 形圈/压缩弹簧/轴环），含 `fit`（装配/契约）与 `visual`（显示）双 LOD 的 STEP/STL + `part.json`。`op=list` 检索（family/package/query/lod/limit）；`op=get` 看参数、datums、bbox/体积、双 LOD 绝对路径与哈希；`op=import` 校验 SHA-256 后复制 STEP/STL 到 `$SW_FORGE_WORK/library_imports`（或 `outDir`），返回 `libraryRef`。不连 SW、不占实机窗口 |
| `sw_forge_undo` | **撤销（D5，2026-12-21）**：写操作，必带 `doc`；调 `IModelDoc2.EditUndo2(steps)`，`steps` 1–50，默认 1。返回执行前后快照（特征数/实体数/体积/包围盒/末端特征）与 `changed`、`changedFields`、`delta`、`geom`。SW 对空栈或超栈深静默返回：此时 `changed=false` 并带 `NO_CHANGE` warning，不假装成功。实机：切除→凸台逐级撤销、空栈检测通过 |
| `sw_forge_redo` | **重做（D5，2026-12-21）**：写操作，必带 `doc`；调 `IModelDoc2.EditRedo2(steps)`，`steps` 1–50。返回快照/`changed`/`delta`/`geom`；重做栈为空或超栈深时 `changed=false` + `NO_CHANGE` warning。实机：撤到底后逐级重做恢复切除体积 |
| `sw_forge_delivery_audit` | **交付审计 / 证据新鲜度 + 交付门控（G5/P10，2026-12-21 / 12-28）**：纯离线读录制流水账与盘上文件，不连 SW。`action=audit` 审计最近/指定 `run`，找最后一次几何变更并核对之后的 `save`/`export`/`inspect`/`view` 是否新鲜、最近是否有失败 op，给出 `verdict`（pass/warn/fail/retired/empty）与 `blockers`/`warnings`/`checks`/`affectedChecks`；`affected` 只看需刷新检查项；`retire` 必填 `reason`，把 run 记入日志目录 `retired-runs.json`（可用 `SW_FORGE_RETIRED_RUNS` 覆盖，不删除原 run 文件）；`unretire` 撤销退役；**P10 增 `status` / `present` / `defer`**：`doc`（或 `path`）指定目标文件，`status` 返回 `presented/deferred/ready/blocked` 与当前修订/回执新鲜度；`present` 仅当 `verdict=pass/warn` 且无 `blockers`（并核对审计核验路径与目标一致）时写回执 `delivery-gate.json`（`SW_FORGE_DELIVERY_GATE` 可覆盖，绑定 path/sha256/size/run/warnings，清同修订 defer）；`defer` 必填 `reason`，只对当前文件修订生效，改文件后自动失效；`summary=true` 仍可附四态聚合。建议失败项刷新调用随 `affectedChecks[].refreshHint` 返回 |
| `sw_forge_new` | 新建零件/装配/工程图（带文档预算守卫） |
| `sw_forge_open` | 打开已有文件，默认只读；打开后显式激活文档（`activated` 字段） |
| `sw_forge_build` | 多步建模：`sketch` / `extrude`（含 `thin` 薄壁） / `cut`（含 `thin` 薄壁切除） / **`revolve` / `loft` / `sweep`**，一次调用按顺序跑；失败自动回滚。`loft` 支持 `profiles` 显式草图和 `planes` 按基准面选轮廓（`front/top/right` 或基准面全名，回包 `pickedBy`/`planeMatches`）；实体平面草图用 `profiles`（`planes` 只认 RefPlane，配不上报 `LOFT_PROFILE_ON_FACE_UNSUPPORTED`）；轮廓之外最后一张草图在上视面会前置报 `LOFT_TRAILING_TOP_SKETCH`（不选对象/不改文档）。`revolve` 绕中心线出**实体**（此前只有曲面包的 revolve、只出曲面），2026-12-10 圆柱验收误差 0.0000% | **两步提交（M2，2026-12-21）**：先加 `plan:true` 只预检拿 `plan_digest`（不改模型、不保存），再同 steps/doc/atomic 加 `plan_digest` 提交；改动参数/顺序/目标文档即 `PLAN_DIGEST_MISMATCH`。扫掠路径可为草图，也可为曲线特征（螺旋线）：内部按 `SKETCH`→`REFERENCECURVES` 兜底，回包带 `pathKind`。`sweep` 步支持 `twist`（`true`/`false` 或扭转档位整数）与 `twist_angle_deg`（度；非 0 自动切 ConstantTwist=8），走 `IFeatureManager.InsertProtrusionSwept4` 20 参重载；回读 `TwistControlType`/`GetTwistAngle`，请求扭转但回读不符会删除新特征报 `SWEEP_FAILED`，非法 twist/角度在选对象前报 `BAD_REQUEST`。<br>**基准面 sketch 坐标对照（2026-12-11 实机 bbox 实测，非推导）**：<br>　front（z=0）：3D `[x,y,0]` → 本地 `(x,y)`；2D `[u,v]` → 模型落点 `(u,v,0)`（实测 20×40 矩形 → bbox 20×40×10）。<br>　top（y=0）：3D `[x,0,z]` → 本地 `(x,−z)`；2D `[u,v]` → 模型落点 `(u,0,+v)`（实测 20×40 → bbox 20×10×40）。<br>　right（x=0）：3D `[0,y,z]` → 本地 `(−z,y)`；2D `[u,v]` → 模型落点 `(0,u,+v)`（实测 u30/v50 → bbox 10×30×50）。<br>**新增两道纯计算校验**（命中 front/top/right 关键字才启用，基准面1/螺旋线轮廓面等自定义面跳过）：3D 点法向轴≠0 → `POINT_OFF_PLANE`（附平面名与正确写法），投影后零长边/零半径/闭合多段线点数<3 或共线 → `DEGENERATE_PROFILE`（附投影 2D 点）；开放多段线（`closed:false`）是合法图元，扫掠路径/构造线用它，只在零长时拦。校验前移到 `InsertSketch` 之前，报错时 SW 不残留草图模式与半成品草图。<br>**拉伸终止条件（T44，2026-12-27）**：`extrude` 步的 `end`/`end_condition` 新增 `up_to_next`（成形到下一面）、`up_to_face`（成形到面，兼容别名 `up_to_surface`）、`up_to_body`（成形到体）；`up_to_face`/`up_to_body` 用 `end_ref`（或别名 `up_to`）指定面点 `{point_mm,normal}`、基准面名或实体名/序号 `{body/body_name/index/body_index}`（1 起）；`up_to_next` 可加 `both_ends:true` 双向。写前预检参考可解性/反方向，写后回读 `endConditionReadback`/`endReferenceVerified`/`volume_mm3`，失败回滚并报 `END_CONDITION_UNRESOLVED` 或 `END_CONDITION_VERIFY_FAILED`；旧 blind/through_all/mid_plane/through_all_both 不变。<br>**失败口径（2026-12-28）**：`build` 任一步失败或原子回滚时由 `ops_document.build` 转成 `SwError` 透传，外层 `ok:false` + `code/message`，`data` 保留完整失败报告（`failedStep`/`created`/`rolled_back`/`rollbackCheck`/`error`）；`recorder` 的 step 行对回滚特征记 `ok:false`。
| `sw_forge_mass_properties` | 体积、面积、质量、重心、**惯性张量（3×3，kg·mm²，`moment_of_inertia_kg_mm2`；走 `IModelDocExtension.CreateMassProperty` + `IMassProperty.GetMomentOfInertia(0)`，失败给 `inertia_warning` 不抛）**、包围盒（尺寸+min/max 范围）、特征树、**异型孔巡检（2026-12-26 P6：`holes` 默认 true，读取 `HoleWzd` 的孔型/规格/标准/深度/螺纹深度/沉孔/孔位，顶层 `holeCount`/`holePositionCount`；`holes:false` 跳过；只读，无第二套孔创建入口，离线回归 8/8 PASS，实机未验收）**、拓扑/回转体自检（面型分布、柱锥轴共线、内环/环面计数；无视觉通道也能识别"弯钩被做成轴对称回转体"）。**2026-12-16 R1：`diag` 参数 auto（默认，面数≤150 或命中缓存才跑）/on 强制/off 跳过；`geometry_diag` 按模型签名缓存（命中带 `cached:true`），跳过时回 `skipped:true` 不算失败；强制跑期间刷进度、超时 300 s。** **2026-12-12 新增 `geometry_diag`，待实机验收**。**2026-12-11 会话内复测正常**：`features=true` 一次回出 `100000 mm³ / 16000 mm² / 0.1 kg / bbox 100×50×20 / min=[0,0,0] max=[100,50,20] / 重心 [50,25,10]` + 20 项特征；同轮 `sw_forge_build` 也直接回出体积/面积/质量/bbox。（此前 12-10 的"只回特征树/标题"回退本轮未复现，仍标待查） |
| `sw_forge_sketch_face` | 在实体面上建草图（配合 `build` 的 `cut` 开侧壁孔）；已注册，只差一次会话内验收。12-24 起 `dimensions[]` 支持 `arc_end_condition:{"index":1,"condition":"min"}`（index 1=起点端/2=终点端，condition=none/center/min/max 或 0..3） |
| `sw_forge_ref_plane` | **基准面**（内部 op plane），**五种**模式：① **偏移**——在 front/top/right 上偏移一个平行新面，`distance_mm` 非 0、`flip` 反向（实测 front +50 mm → 基准面1，loft 第二轮廓的唯一出路）；② **垂直曲线**——给 `curve` + `point`（曲线上的点 mm），过该点且垂直于曲线，**弹簧/螺纹的轮廓面靠它**。实测：Φ20/螺距 10/5 圈螺旋线起点 (10,0,0) → 基准面1，其上 Φ3 轮廓扫出 **V=2248.45**（理论 2248.61，比值 0.9999），法向与起点切向夹角 0.000°；③ **绕轴角度（2026-12-14 补）**——给 `axis`（基准轴名）+ `angle_deg`，把基础面绕轴转到任意方位，**"任意位置和角度画草图"就靠这条**。实测 `{"on":"top","axis":"基准轴1","angle_deg":30}` → 基准面法向 `(0.5,0.866,0)`，在其上画轴对齐 5×40 矩形（量回 5.0/40.0/5.0/40.0）后单向 `cut` 10.3，一次切出 60° 键槽（切除 486.44、V=283 212.7）。要点：`InsertRefPlane` 的引用靠 `SelectByID2` 的 **mark=0/1** 分约束槽，全用默认 0 会一律返回 None；角度模式是 `InsertRefPlane(16, ∠rad, 4, 0, …)`（16=Angle、4=Coincident），回包 `axes`{u,v,n} 从 `RefPlane.Transform` 实读（刚建的面要先重建一次才读得到）。**别再用旋转草图轮廓去凑斜件**：`SketchModifyRotate` 在带实体的件里会退化（60° → 1.05°），显式坐标的 4 条线也会被改形；④ **中点面 / 两侧对称（2026-12-14 补）**——`{"mid":[refA, refB]}`，两参考可写 `{"on":"top"}` / `{"face_point_mm":[x,y,z]}` / `{"plane":"基准面1"}` / `{"name":"面名"}`，代码自算 `c=(c1+c2)/2` 再用偏移面落到中间，**两参考不平行直接报 `NOT_PARALLEL`**（实测上表面 z=40 + 下表面 z=0 → 基准面 origin `(0,0,20)`；前视 + 基准面1(z=30) → `(0,0,15)`）；⑤ **平行过点 / 相切（2026-12-14 补）**——`{"parallel_to":ref, "through_mm":[x,y,z]}` 或 `{"tangent_to":ref, "at_mm":[x,y,z]}`（`at_mm` 要落在圆柱/圆面上），相切就是"平行过该点"，实测 `{"tangent_to":"top","at_mm":[0,8,0]}`（Ø16 孔）→ y=8、`{"tangent_to":"right","at_mm":[110,0,0]}`（R110 轮缘）→ x=110，即"平面到轴心的距离 = 半径"。另收 `{"refs":[{"on":"front","constraint":"perpendicular"},{"axis":"基准轴1"}]}` 作**垂直**别名（内部走 90° 角度面）。两条硬结论：**`InsertRefPlane` 的 `128=MidPlane` 与 `2=Perpendicular` 在 SW2024 上建不出正确面**（要么退化成与第一参考重合，要么 None，已试 ≥15 种组合），所以这两种一律"自己算几何 + `8=Distance` 偏移"；**负偏移必须 OR `256=OptionFlip`**（实测实体面上传负距离，面纹丝不动仍贴在原处） |
| `sw_forge_save` | 原地保存或另存（`overwrite` 显式控制）。**注意**：另存后文件被 SW 持锁，外部 `Get-FileHash` 读不了，要用共享读句柄或先 `close` 再读 |
| `sw_forge_close` | 先保存再关文档、回收内存；只关本桥动过的（归属簿落盘在 `logs\owned-docs.json`，跨子进程认得 `drawing` 建的工程图），`all`/`untitled`/`save`/`force` 控范围 |
| `sw_forge_export` | 单文件/批量/多配置导出与轻量 Pack&Go（内部 op `export`）。单文件：扩展名决定格式，支持 STL、STEP/STP、IGES/IGS、Parasolid（.x_t/.x_b）、ACIS（.sat）、PDF（工程图可给 `sheets=all/active`）、DXF/DWG、eDrawings（.eprt/.easm/.edrw）、图片（.jpg/.jpeg/.png/.tif/.tiff）、原生副本（.sldprt/.sldasm/.slddrw）；STL 可给 `quality=coarse/fine`（导出后恢复原设置）；旧 STL/STEP/PDF 无新参数行为不变。`mode=batch`：`sources` + `formats` + `output_dir`，支持 `configurations=true/"all"/[配置名]`（输出 `<stem>__<配置>.<ext>`）、`close_documents`、`overwrite`，逐个输出回报成功/失败不拖垮全部。`mode=pack_and_go`：`output_dir` 与 `include_drawings/include_simulation_results/include_toolbox_components/include_suppressed/flatten/fallback_policy`；原生 `GetPackAndGo` 优先，失败时按 `GetDependencies2` 暂存并明确标记 `backend=staged_dependencies` 需人工复核。OBJ/3MF/BREP/SVG 无原生 SaveAs 证据，明确报 `BAD_REQUEST` 不假支持。**P4 离线回归 PASS；实机未验收（2026-12-26）** |
| `sw_forge_view` | 四视角看板 PNG：藏实体拍纯背景做轮廓取景，2×2 拼板带体积/包围盒标注；回包另附拓扑/回转体自检文本（`geometry_diag.summary`，无视觉模型也能判"是否轴对称回转体"）。图内联依赖客户端 `attachments`，外部宿主通常只回本地路径；`vision_describe` 是客户端宿主能力，sw_forge 仓内未实现 |
| `sw_forge_dimension` | 草图尺寸：AutoDimension2 基准线法自动标基准尺寸（`created` 返回新尺寸名/值），再回读已有尺寸 + 算段长/X·Y 净间隙，可选 `expect_mm` 判定；`annotate=false` 纯只读；`sketch="草图2"` 指定标注哪张草图（留空取第一张）。**实测 120×80 矩形两个方向都出（`D1@草图1=120`、`D2@草图1=80`）**，但别默认次次两个方向都有（见 docs §5 #12） |
| `sw_forge_assembly` | 装配组件账、配合与位姿：`list` 列组件（名称/路径/配置/固定/压缩）、`insert` 插零件或子装配（x/y/z 是期望 mm，**SW 会自己对齐，实际位置看返回的 `atMm`**）、`fix`/`float` 固定/浮动、`mate` 建配合（`coincident`/`concentric`/`perpendicular`/`parallel`/`tangent`/`distance`/`angle`/`limit_angle`/`gear`/`lock`/`symmetric`；对象可写 `{component,plane}` 或 `{component,face}`。`limit_angle` 必填 `min_angle_deg`+`max_angle_deg`，可选 `angle_deg` 作初始驱动角，`flip` 即面板「翻转尺寸」，回包 `driving.param` 为 `D1@<配合名>`；**`gear` 齿轮运动配合**：a/b 各给圆柱面 `{face:{kind:"cylinder",radiusMm:...}}`，必填 `driver_teeth`/`driven_teeth`（或 `teeth_a`/`teeth_b`），`reverse`/`flip` 写 `IGearMateFeatureData.Reverse`；回读 `definition.{gearRatioNumerator,gearRatioDenominator,serializedRatio,reverse,entities}` 与 `expectedDrivenOverDriver`，**传 20/40 时 SW 回读分子/分母为 40/20，传动比按 `-Den/Num` 验证**；至少一个组件浮动，建失败/回读不符自动清掉新建坏特征）。**`gear_check` 相位干涉检查**：`phase_mate` 给现有角度配合名（写 `D1@<phase_mate>`），`phases_deg` 或 `step_deg`+`samples` 驱动若干相位，逐相位回读带符号转角核对齿数比（`ratio_tolerance` 默认 1%），并检查相对基线的新增干涉（组件名读不到时按干涉对数量增量兜底），结束恢复初始相位与位姿（`restore:false` 可跳过）。返回配合名与配合后两侧位置，配合数读不到报 null）。**位姿 2026-12-21 落地**：`move`（`component`+绝对 `x/y/z` 或相对 `dx/dy/dz` mm，回读残差）、`rotate`（`component`+`angle_deg`+`axis` x/y/z，绕组件原点右手法则）、`explode`（自动创建/显示爆炸视图，已有默认复用，`new_view`/`view`/`show`/`collapse`/`auto`）、`replace`（`component`+`path` 新件，`config`/`replace_all`/`reattach_mates`，回报位姿是否保持）、`remove`（`component`/`components` 移除组件）；move/rotate 遇固定件要求先 `float` |
| `sw_forge_motion` | **运动算例（Motion Study/装配动画，2026-12-29 归入 core 装配域）**：`list` 列算例；`create` 新建；`set_config` 配置时长（`duration`/`duration_seconds` 秒）、帧率（`frame_rate`/`fps`）、播放模式（`play_mode=normal/loop/reciprocate` 或 `loop:true/false`，写后回读校验）；`rotary_motor` 旋转马达（`rotor_component` + `rpm`，方向/位置/承载面取转子自身圆柱面，`rpm` 内部换算 rad/s）；`linear_motor` 线性马达；`calculate` 计算；`results` 采样 `Transform2` 位姿；`validate` 校验；`play`（可带 `calculate:true`+`from_start:true`）/`stop` 播放控制；`export_avi` 导出。SOLIDWORKS 本机 `SaveToAVI` 常返回 false，动画以运动算例内计算/播放为准 |
| `sw_forge_interference_detection` | 装配干涉检查：重叠组件对 + 重叠体积 mm³，`verdict` 直接给"无干涉/有 N 处"。体积随摆位变，不能反推零件尺寸 |
| `sw_forge_bill_of_materials` | 物料明细：`mode=top`（默认，只数顶层组件）/`parts`（递归展开子装配只计零件）；默认排除压缩、包络、从 BOM 排除件（`includeSuppressed`/`includeEnvelope`/`includeExcluded` 可保留）；`group_by=file/config`；`properties` 读组件自定义属性（配置特定覆盖文件全局）；`limit` 限制回包条目（CSV 仍全量）；`csv` 导出 UTF-8 BOM CSV（`overwrite` 控制覆盖），回包带路径/行数/sha256；`itemCount` 条目数、`instanceCount` 件数 |
| `sw_forge_axis` | **基准轴**（内部 op `axis`，2026-12-20 注册）：`refs` 给两个参考基准面（默认 `["top","right"]` → 沿 +Z 的「基准轴1」），回包带 `nameVerified`。配套 `sw_forge_ref_plane` 的角度模式（`on=top` + `axis=基准轴1` + `angle_deg`）。**别走"垂直于曲线的基准面"**——那条路建出来的是 3D 草图，`cut`/`extrude` 不接受 |
| `sw_forge_section` | **剖面视图**（内部 op `section`，2026-12-20 注册）：`on`（基准面）/`face_point_mm`（实体平面）二选一，加 `offset_mm`、`rot_x_deg`/`rot_y_deg`、`reverse`、`cap`/`cap_color`、`graphics_only`、`zonal`、`transparent`/`transparency`、`clear`（默认先删旧剖面）、`remove`（只删不建）。**剖面是显示状态不是特征**——体积/面数/bbox 不变，判对错只能 `sw_forge_view` 出图；剖完文档变脏，只看图就先 `remove` 再关件 |


### drawing — `sw-forge-drawing`（15 个：工程图 + 明细表 + 国标查表；2026-12-21 从 core 拆出）

| 工具 | 能干什么 |
| --- | --- |
| `sw_dwg_view` | **工程图**（内部 op `drawing`）：把已存盘的零件/装配投影成标准视图放进新图纸。`views` 默认 `["front","top","right","iso"]`（可选 back/left/bottom/dimetric/trimetric/current），`paper` = a4(默认)/a4p/a3/a2/a1/a0 或 .drwdot 全路径，`scale` 默认 1（1:1），`layout` 覆盖落位，`save` 给路径才落盘。**12-25 起**：不传 `layout` 默认按真实 `GetOutline` 自动排版并避让右下标题栏（`autoLayout:false` 退回旧落位，`layoutMarginMm`/`gapMm` 可调）；`name`/`code`/`material` 会直接改写标题栏 `$PRPSHEET` 注释并回读；`autoAnnotate:true` 可顺带导入模型尺寸并归一 Ø。实测：60×40×10 板 → A4 四视图整链 9 s（每个视图 0.16–0.23 s），存出的 .SLDDRW 97 KB。**三处硬坑**：① `CreateDrawViewFromModelView3` 只认本地化名（`*前视`/`*上视`/`*右视`/`*等轴测`），英文 `*Front` 一律 None 且耗时 0.00 s，py 侧做成"中文在前、英文兜底"候选链并记账 `attempts`；② 模板图纸比例是 2:1 且新视图默认"使用图纸比例"，直接写 `ScaleDecimal` 会被覆盖，必须先 `UseSheetScale=false` 再写，且要重新 `GetFirstView` 遍历拿真实对象（建视图返回的是临时 wrapper，对它赋值不落）；③ 模型必须先落盘（API 吃文件路径），没存盘报 `MODEL_NOT_SAVED`。已知限制：视图改成自定义 1:1 后，标题栏"比例"字段仍显示图纸比例 2:1（**12-11 已由 `sw_dwg_title` 走 `SetupSheet5` 复位解决**）。**12-14 新增落位兜底**：建完视图按 `GetOutline` 逐视图比对纸面自动平移回图框（回包 `viewFit[]` + 每视图 `fitMm`）；1:1 下真放不进时不硬塞，居中摆放并给 `oversize:true` + `suggestedScale`（手轮 Ø220 等轴测 A3 实测 0.971） |
| `sw_dwg_title` | **标题栏与图纸比例**：复位图纸比例（`scale` 默认 1，传 `null` 跳过）并写标题栏「名称/代号/材料」，可选 `model` 做模型级双写。**12-25 起**：直接改写标题栏 `$PRPSHEET` 链接注释并重建回读，回包 `titleApplied`/`titleLinks.notes.verified` 为 true 才算图面生效；未匹配字段回 `titleWarning`。G18 实测 `sheet=1.0`、`title={'名称':'沉孔板','代号':'G18-001','材料':'Q235'}` |
| `sw_dwg_annotate` | **模型尺寸导入**（界面「模型项目」）：`InsertModelAnnotations4`，`view` 入口视图、`allViews` 默认 true、`types` 位掩码（默认 32768=仅已标记，8=全部）、`eliminateDuplicates`、`markModel` 先把模型尺寸批量标记为用于工程图。新增 `mergeSameDia`（默认 false，true=同视图同径孔合并成一条 `N×Øx`：`SetText` 改前缀 + `GetAnnotation().Select2`+`EditDelete` 删冗余，回包带 `merge:{enabled,groups:[{dia,count,text,nSource,drawingCount,modelCount,leader}],removed,added,after,verified,skipped,errors}`；`nSource`="drawing" 表示 N 取图面条数、"model" 表示图面仅 1 条时由模型同径数补回；`verified` 三态：无可合并项且无错误为 null（并置 `skipped=true`）、合并后每径恰 1 条为 true、有错误或条数不为 1 为 false）、`diaToleranceMm`（默认 0.01）。G18 实测导入 3 条；G20 实测 `3×Ø6.6`+`2×Ø10`，每径全图 1 条；G21 反例（2 孔 + 1 同径凸台、markModel=false）验证 N 不被凸台放大 |
| `sw_dwg_tech_requirements` | **技术要求块（T29）**：`action`=write（默认）/render/check/list/delete；`template`=general/machining；按字段（generalTolerance/roughness/chamfer/fillet/heatTreatment 等）渲染编号文本，write 用 InsertNote 落位并逐行回读（不一致自动删新注释回滚），已有同块默认报 `TECH_NOTE_EXISTS`、`replaceExisting=true` 幂等替换；check 对照回读缺/多/顺序，list/delete 管理图面注释；实机待验证 |
| `sw_dwg_section` | **剖视图**：在父视图上画剖切线并生成剖视，`parentView`、`points`（父视图模型坐标两点）、`center`（图纸坐标）、`label`（默认 A → 「剖面视图 A-A」）、`depthMm`（默认 200）、`notAligned`。G18 实测 `total` 4→5、PDF 65,907 B |
| `sw_dwg_export` | 工程图导出：`format` 选 DXF / DWG / PDF / SVG，`view` 限定视图，`save` 给输出路径；SVG 先导临时 DXF 再离线转矢量；只导工程图不导模型 |
| `sw_dwg_pick` | 工程图视图内拾可标注实体（EDGE/VERTEX/FACE/SKETCHSEG），`nearMm` 就近排序、`direction` 按横竖过滤。回包 `{type,index}` 喂 `sw_dwg_dimension` |
| `sw_dwg_dimension` | 在视图上建一条真驱动尺寸：`a`/`b` 双实体（须同源）、`kind`=auto/horizontal/vertical/diameter/radius；给 `expectMm` 自检，超差自动删掉这条 |
| `sw_dwg_dimensions` | 尺寸清单：`action`=list/delete/move，`view` 限定视图，`includeSheet` 默认把图纸视图的草图尺寸也算上 |
| `sw_dwg_tolerance` | 尺寸公差/配合代号（IDimensionTolerance）：`action`=set/get/clear；`kind`=symmetric(±value)/bilateral/limit/fit/basic/clear，`fit` 支持 `H7/g6`；写后强制回读，不一致回滚；fit 附 GB/T 1800.2 极限偏差与间隙/过盈范围（SW2025 SP5.0 实机验收通过） |
| `sw_dwg_roughness` | 表面粗糙度符号（原生 ISFSymbol）：`action`=add/list/delete；`ra`→"Ra x.x" 或 `text`，`symbolType`=basic/machining/no_machining；给 `target`（sw_dwg_pick 的边）挂边带引线，否则独立且必须给 `positionMm`；写后回读文本/类型/挂接/位置，不一致自动回滚（SW2025 SP5.0 实机验收通过） |
| `sw_dwg_datum` | 基准标签（原生 IDatumTag）：`action`=add/list/delete；`label` 默认 A（A/B/C 等）；必须给 `target` 选视图边，写后回读标签与挂接状态，不一致自动回滚；挂接标签位置受边约束，落点以回读为准（SW2025 SP5.0 实机验收通过） |
| `sw_dwg_gtol` | 形位公差框（原生 IGtol，T27）：`action`=add/list/delete；`characteristic` 支持平面度/垂直度/平行度/位置度/同轴度/对称度/直线度/圆度/圆柱度/线面轮廓度/倾斜度/圆跳动/全跳动（中英文）；`tolerance`、可选 `diameter`（Ø 圆柱公差带）、`datums`（最多 3 个顺序基准）、`materialCondition`（M/L/S）；add 必须给 `target`（sw_dwg_pick 的 EDGE）与 `positionMm`，写后回读 GtolFrame XML、附着对象与位置，不一致自动回滚；当前支持单框、边目标，需要 SW2022+ 原生 ConvertFormat（SW2025 SP5.0 实机：平面度/垂直度+基准 A 的 add、list、delete 通过） |
| `sw_dwg_bom` | 装配体工程图插入 GB 明细表（默认仅零件、图纸锚点落标题栏上方，`sheet` 指定图纸，可 `autoBalloon` 自动球标） |
| `sw_dwg_read_bom` | 按特征树读回明细表表头与全部行（表头在底行也能正序读出，`sheet` 限定图纸） |
| `sw_dwg_sheet` | 图纸管理：`action=list/new/activate`，`paper` 选 a0–a4，新建后把图纸比例压到指定值 |
| `sw_dwg_detail_view` | 局部放大视图：在父视图画放大圆生成，`label` 省略自动 A/B/C 并跳过 I/O |
| `sw_gb_lookup` | 纯查表（不碰 SW）：`zone`+`d` 查公差带极限偏差（GB/T 1800.2-2020）；`keyway_d` 查平键键槽 b/h/t1/t2（GB/T 1095-2003） |
| `sw_dwg_check` | 国标审图（不碰 SW）：纯文本模式 20 类规则（乱码/旧标准号/尺寸语法与重复 Φ/螺纹孔写法/螺纹深度/材料与硬度/旧布氏代号/调质+高 HRC/偏差颠倒/粗糙度句式/GD&T 未声明基准/剖视配对/剖视字母撞基准/键槽）；传 `file` 时按离线文件审图覆盖全部 64 类规则（PDF/DXF/位图，支持 `tilesDir`）。 |
| `sw_dwg_review` | **图面自检报告（只读、无弹窗、不保存）**：检查视图完整性（`expectedViewCount`/`expectedViews` 缺项报 `VIEW_MISSING`）、视图比例是否一致、`GetOutline` 是否越过 4 mm 安全边/纸边、显示尺寸是否残留 `<MOD-DIAM>`/`<MOD-RADIUS>` 等原始 token、参考模型已标记尺寸是否已导入当前图纸、标题栏占位（`TITLE_PLACEHOLDER`）/未解析公式（`TITLE_LINK_UNRESOLVED`）/期望字段（`expectTitle`，缺报 `TITLE_FIELD_MISSING`）；返回分项 `checks`、`issues`、`summary` 与每视图清单 `views`（name/type/typeName/positionMm/scale/annotationCount/dimCount），不改图/不标尺寸 |

### sheetmetal — `sw-forge-sheetmetal`（1 个：位置已留，后续钣金工具落这里；2026-12-21 从 core 拆出）

| 工具 | 能干什么 |
| --- | --- |
| `sw_forge_sheet_metal` | 钣金：`info` 读板厚/折弯半径/K/基体法兰/褶边/展平态；`base_flange` 从封闭草图建基体法兰（`thickness_mm` 必填，`radius_mm` 默认=板厚，`reverse` 反向加厚）；`hem` 沿边建褶边（`hem_type` open/closed/teardrop/rolled/double，`position` inside/outside，`length_mm`/`gap_mm`/`angle_deg`/`radius_mm`/`miter_gap_mm`；选边给 `edge_point_mm:[x,y,z]` 边中点模型坐标或 `edge_index`；合页卷边用 rolled+inside+300°）；`flatten`/`fold` 展平或折回；`flatten` 可带 `exportDxf`（及 `overwrite`/`includeBendLines`/`includeSketches`/`includeHiddenEdges`/`mergeCoplanarFaces`/`includeBoundingBox`/`alignment`）导出 2D 展开 DXF（零件须已保存） |

### analysis — `sw-forge-analysis`（3 个：DFM 自检 + 通用参考核验；2026-12-21 从 core 拆出）

| 工具 | 能干什么 |
| --- | --- |
| `sw_forge_dfm_review` | **工艺自检**：给壁厚、成型空间、悬垂角、孔径、折弯、割缝等阈值，返回 pass/warning/fail 清单。包络优先用 B-Rep 证据（文件 SHA-256 绑定，要求 `backend=solidworks_brep`、`producedThisRun=true`），未落盘时降级为参数估算。内置 9 档：`fdm-bambu-x1c` / `fdm-generic` / `sla-generic` / `cnc-3axis` / `edm-generic` / `turning-generic` / `sheet-metal-generic` / `laser-cutting-generic` / `injection-molding-generic`；支持 machining / sheet_metal / laser_cutting / 3d_printing / injection_molding / edm / turning。阈值检查由可插拔 JSON 规则包驱动（内置 `cnc` / `printability` / `sheet2d` / `edm` / `turning` 均为 active），可用 `rule_packs` 传自定义包。**顶层 `status` 恒为 `review_required` 或 `blocked`**，全 pass 也不给制造认证（设计如此）。G05 同款件 0.28 s |
| `sw_forge_dfm_profiles` | 列出内置工艺档位（尺寸包络、最小壁厚、悬垂角、支持材料、阈值指纹）与内置 DFM 规则包摘要，纯文件读取，不碰 SW |
| `sw_reference_check` | **通用参考核验**（离线，不碰 SW）：`target` 网格（STL/3MF/OBJ/PLY/OFF/GLB/glTF）+ `references` 任意参考集合；按后缀识别 mesh / image / drawing / document / cad。网格参考自动比对三视图轮廓 IoU、高度场差值（平均/P95/最大/超容忍差面积）、包围盒尺寸差，输出差异三联图与 JSON 报告；图片、工程图/PDF/DXF、CAD 原生、文档统一登记 `unverified` 并写明复核方式。阈值全部软配置在 `policy.thresholds`（`iouMin` / `heightP95MaxMm` / `bboxDeltaMaxMm`），不填只出量化证据（`status=info`），默认不阻断；`blocking` 仅作报告字段。默认报告落 `$SW_FORGE_WORK/ref_check/<时间戳>/` |

### 纯图像参考 op（只走 Python 桥，未注册 JS 工具）

| op | 能干什么 |
| --- | --- |
| `ref_trace` | 参考图 → 轮廓 mm 点（可直接喂 `build` 的 `polyline`）+ 参数化基元 + 识图计划。`crop`、`mode=threshold|bg|turn|turning|revolve`、`turn`（true 等价 mode=turn）、`bore_mm`（T8 轴向通孔直径 mm，可选）、`threshold`/`polarity`、`bg_tol`/`bg_color`、`component=largest|seed|all`（`seed_px`）、`min_area`、`connectivity`、`scale`（数字 / `{mm_per_px}` / `{p1_px,p2_px,length_mm}` 标定）、`span`（两点标定别名：同结构或 `[x1,y1,x2,y2,length_mm]`，与 `scale` 互斥）、`quad`+`face_size_mm`（原图四角透视校正到正视图，与 `crop`/`scale`/`span`/`seed_px` 互斥）、`origin_px`、`flip_y`、`offset_mm`、`mirror_x`、`smooth`/`smooth_passes`、`max_points`、`tolerance_px`（基元拟合门槛，默认 1.8px）、`patterns`（默认 false；true 时对同父轮廓同径圆孔做 2×2 矩形孔组/圆周均布孔组 opt-in 推断，不删除原孔）、`pattern_tol_mm`（孔组容差 mm，默认自适应 max(0.2, 2.5px_mm)）、`report_out`（T9 可选，写诊断报告 JSON：`{source_sha256, calibration, plan, features, assumptions, warnings}`，绑定源图 sha256；`out` 仍只写点列）；回包 `features[]`（`circle/slot/rect` 含圆角 `r` / `poly`，`role=outer|hole`，带 `fit:{rms_px,max_px}`，孔洞挂 `parent_id`；patterns=true 时匹配孔带 `pattern`/`pattern_id`/`pattern_index`/`pattern_of`）、`contour_roles[]`、`calibration`（`mode=quad|span|scale|none` / `quad_px` / `face_size_mm` / `mm_per_px` / `rectified_size_px` / `pixel_space`）、`pixel_space`、`plan`（T6 `sw-forge.ref-plan.v1`：source sha256/params source/assumptions/unknowns/features）、`patterns`（仅 patterns=true：`grid` 含 `kind/nx/ny/dx/dy/angle/d/hole_ids/max_error_mm`；`polar` 含 `kind/count/radius/start/start_deg/d/hole_ids/max_error_mm`）、T8 `section_mm`/`turning`（仅 mode=turn：单个水平对称实心侧影逐列求半径 → `section_mm:[[x_mm,r_mm],...]`（x 居中、y 半径、轴向排序；`bore_mm` 时两端补 bore/2）+ `turning:{axis:"x", symmetry_max_px, symmetry_mean_px, bore_mm, length_mm, max_radius_mm, min_radius_mm, columns, axis_center_px}`；`features[0].type=revolve_section`；不对称/列不连续/内孔/通孔过大报 BAD_REQUEST；与 patterns 互斥），保留旧 `points_mm`/`points_px`/`contours` 兼容；`out` 写单轮廓平面点列（`all` 为嵌套列表），`plan_out` 写完整 plan JSON，`report_out` 写诊断报告 JSON（含 `warnings`），`preview_out` 写诊断叠图 PNG（T9：外轮廓/孔按 role 分色、叠加圆/矩形/槽/多边形拟合基元、每个特征中心标 `id` 与 `rms/max` 像素误差、标题栏标轮廓数/特征数/点数；`ref_trace` 负责逐特征拟合，`ref_overlay` 负责整体三栏对照与 IoU/Dice） |
| `ref_overlay` | 渲染图 vs 参考图叠图：各自支持 `crop`/`flip`/`rotate`/`mode`/`threshold`/`polarity`/`bg_tol`、`keep=largest|all`；`fit=stretch|contain|cover` 对齐；输出三栏 PNG（参考轮廓 / 模型对齐 / 黄重合·红仅参考·绿仅模型）与 `iou`/`dice`/`precision`/`recall`/`aspect_diff_pct`/`scale_aniso_pct`；`report_out` 落 JSON |

### 窗口控制 op（只走 Python 桥，未注册 JS 工具，2026-12-21 加，K5）

| op | 能干什么 |
| --- | --- |
| `win_frame` | 隐藏/恢复 SOLIDWORKS 主框架（Win32 `ShowWindow`，不走 COM）。`action`：`status`（默认）看主框架 可见/最小化/标题/矩形；`hide` 藏起来并置「粘住」档（之后每个 op 收尾若 SW 又把主框架显示回来会自动再按回去——实测 `dev_new` 会）；`show` 按隐藏前状态放回（原来最小化就仍最小化，默认不抢前台；`activate:true` 才拉前台/最大化）。隐藏期间建件/建模/`view` 截图照常；`dev_gate`/`dev_new`/`dev_close` 不依赖窗口句柄。状态文件 `%TEMP%\sw-forge-frame-state.json` |

### 特征/草图清理、回读与压缩 op（只走 Python 桥，未注册 JS 工具，2026-12-21 加）

> 来由：前端盖 ZXZSB-002 建模收尾——`sketch_face` 成功、后续 `build` 失败留下孤儿草图（草图17/19）没有正规删除口；排查回转/刀体失败时又没法回读草图中心线位置与轮廓端点。`feat_delete` 在 `ops_feature.py`（另一路并行加），`sketch_cleanup` / `sketch_info` 在 `packages/feature/py/ops_aux.py`。同日晚补 `feat_suppress` / `feat_unsuppress`（也在 `ops_feature.py`），用于非破坏、可逆地隔离失败特征或切换简化模型。

| op | 能干什么 |
| --- | --- |
| `feat_delete` | 按名删特征/草图（`names` 列表或单个、`dry_run` 只查不删）。删除走 `sw_com.rollback`（每步回读特征树，真没了才记 `removed`）；回 `removed` / `blocked`（在却没删掉）/ `missing` / `featureCountBefore|After|Delta` / `volumeBeforeMm3` / `volumeMm3` / `volumeDeltaMm3`；名字一个都不存在 → `NOT_FOUND`。**P10 扩删实体**：`body_indices`（1 基编号）或 `bodies`/`body_names`/`body`（实体 Name 精确匹配，`bodies`/`body` 兼容编号）走 `FeatureManager.InsertDeleteBody2(False)`，删后回读实体数必须=前值-选中数，回 `removedBodies`/`bodyCountBefore|After`/`bodyNamesAfter`/`feature`/体积对比；不能与 `names` 混用、不能一次删光全部实体（`ALL_BODIES_SELECTED`）。`feat_` 前缀 → 走 doc_guard（`doc` 必填） |
| `feat_suppress` / `feat_unsuppress` | 压缩 / 解除压缩特征或草图（`names` 或 `name`，字符串或数组，去重、最多 50；`scope` 默认 `current`，也支持 `all`、配置名字符串或配置名数组，兼容参数名 `configuration`；`dry_run` 只回读不改）。用 `Feature.SetSuppression2` 按配置写入，写入后用 `IsSuppressed2(2,...)` 逐配置回读；回 `op` / `dryRun` / `scope` / `configurations` / `activeConfiguration` / `results`（requested/name/type/before/after/already/changed/ok/error）/ `changed` / `already` / `failed` / `missing` / `rolledBack` / `rollbackFailed` / `featureCountBefore|After` / `volumeBeforeMm3` / `volumeMm3` / `volumeDeltaMm3` / `solidCountBefore|solidCount` / `rebuildErrorsBefore|rebuildErrors` / `message`。文件夹/系统节点（`实体`、`原点` 等）→ `BAD_REQUEST`；已处于目标状态记入 `already`；任一目标实际修改失败则按配置恢复 `before` 并回 `rolledBack`。`feat_` 前缀 → 走 doc_guard（`doc` 必填）。`inspect features:true` 的特征条目带 `suppressed`，顶层带 `suppressedCount` |
| `sketch_cleanup` | 清掉**未被任何特征消耗**的孤儿草图（`sketch_face` 成功但 `build` 失败留下的那类）。`doc` 必填（不在 doc_guard 写名单里，op 自己拦）；`dry_run:true` 只列不删。判据：`FeatureManager.GetFeatures(True)` 列顶层，顶层草图名不在任何顶层特征的子特征链（`GetFirstSubFeature` → `GetNextSubFeature`，60 步护栏）里即孤儿；删除走 `sw_com.rollback`，回 `sketchCount` / `consumedCount` / `orphans` / `deleted` / `remaining` / `volumeBeforeMm3` / `volumeAfterMm3` / `volumeDeltaMm3`。只支持零件 |
| `sketch_info` | 只读回读一张草图：图元清单 + 约束状态 + 几何关系 + 尺寸清单。`sketch` 名必填、`doc` 可省。每段 `from`/`to`（mm）、`lengthMm`、`construction`（构造线/中心线）、`rawType`（`GetType` 原值）、`kind`（circle/arc/line/other，靠 `GetRadius`+`IsCircle` 推断）、`radiusMm`、`centerMm`；整体 `segmentCount` / `constructionCount` / `lengthMm` / `centerlines` / `bboxMm`（圆弧按 圆心±R 补全，整圆起=终不缩水）。12-24 扩展：`constrainedStatus` / `constrainedStatusName` / `constrainedStatusLabel` / `fullyConstrained`（3=完全定义）、`relationCount` / `relations[]` / `relationSummary`（类型码+友好名+实体几何描述）、`dimensionCount` / `dimensions[]` / `dimensionSummary`（名称/值 mm/类型/驱动状态/弧端条件）；`statusNote` 说明为内存实时回读、未保存重开。**坐标是草图局部 mm**（未做 ModelToSketch 反变换——反变换要进编辑态拿 ActiveSketch，只读 op 不碰编辑态） |

### surface — `sw-forge-surface`（8 个，全过）

| 工具 | 能干什么 |
| --- | --- |
| `sw_surf_revolve` | 草图绕中心线转出曲面 |
| `sw_surf_sweep` | 轮廓沿路径扫出曲面（支持圆形轮廓） |
| `sw_surf_loft` | 多轮廓放样（圆轮廓最稳；T16 支持整草图/子轮廓/草图段/SelectionManager 选择组） |
| `sw_surf_fill` | 闭合边界补面（T18 开放分辨率 1–3、Options 位掩码、曲率控制边界与约束曲线） |
| `sw_surf_net_blend` | 边界曲面 NetBlend（T18；支持官方方向 mark；当前开放曲面体/边/面选择器，草图曲线/整圆路径实机曾触发崩溃暂未开放） |
| `sw_surf_knit` | 缝合曲面，可缝成实体 |
| `sw_surf_thicken` | 曲面加厚成实体（12-10 夜打通；`thickness` 传**毫米**，`direction` side1=向内/side2/both） |
| `sw_surf_trim` | 曲面标准剪裁（12-25 添加）：传 `tool`（草图/平面/曲线/曲面体）或只传相交曲面体 `bodies` 自动生成 3D 交叉曲线；默认 Surface Split Options = Split all + Natural、Remove selections；Remove/Keep selections 需传 `points`（落在要选中剪裁片上的 `[x,y,z]` mm 模型坐标点，Remove 选待移除片，Keep 选保留片），回读剪裁定义与面积/曲面体数 |

### mesh — `sw-forge-mesh`（13 个：3 个原有 + 10 个逆向/多格式适配；`mesh_to_surface` 封存未注册）

| 工具 | 能干什么 |
| --- | --- |
| `sw_mesh_import` | 打开 STL（SW2024 导入 0 体属正常行为） |
| `sw_mesh_info` | 纯 Python 解 STL：三角面数、包围盒 |
| `sw_mesh_compare` | 网格包围盒 vs 实体包围盒对比 |
| `sw_mesh_components` | 离线拆 STL / 3MF 组件（支持 Bambu/Orca production 扩展多文件与矩阵变换，读取对象名）：面数、顶点、包围盒、尺寸、面积、体积、水密；多组件给 `component` 可选单个。单 STL 要质心/边界边/非流形边/壳体/Euler/genus 深拓扑统计用 `sw_forge_measure_mesh kind=part`（同一统计内核） |
| `sw_mesh_slice` | 离线 X/Y/Z 轴对齐平面批量切片：闭合轮廓环、环数、面积、周长、UV 包围盒；`outPng` 输出切片轮廓拼图。任意平面单截面/孔分类/孔心孔距/SVG 用 `sw_forge_measure_mesh kind=section`（同一截面内核） |
| `sw_mesh_tooth_profile` | 离线齿形/齿廓参数识别：在齿宽中部（或 `sliceZMm`/`zRatio`/`value` 指定位置）切垂直轴线截面，取闭合环按质心转极坐标 r(θ)；FFT 求齿数 N/角周期，扇区中位数取齿顶/齿根直径，r(θ) 中位数（齿厚=齿槽宽）反推分度圆与模数候选；按 14.5°/20°/25° 拟合渐开线输出残差最小的压力角、拟合误差与候选表；沿轴向扫齿段用 5 层截面相位解缠反算螺旋角（直齿 0°，不可测为 null）。非齿轮/非渐开线返回 `recognized:false` 与原因（不抛错、不硬给结果）；不测变位系数/齿距累积误差 |
| `sw_mesh_views` | 离线三视图轮廓渲染（top/front/right）→ PNG + 各视图面积/范围，用于人工或视觉核对 |
| `sw_mesh_shape_compare` | 离线两件网格形状对比：三视图轮廓 IoU、缺失/多余面积、高度场差值（平均/P95/最大/超阈值面积）、包围盒尺寸差；参考为多组件 3MF 时自动逐个比对取最佳；`outPng` 输出差异三联图 |
| `sw_mesh_convert` | 离线多格式转换：STL/3MF/OBJ/PLY/OFF/GLB/glTF → `.stl`（合并网格）或 `.3mf`（保留对象名/多组件，mm）；写后自动回读校验面数与包围盒并返回 bytes/sha256；`unitScale`/`glbUnit` 控制单位换算，已存在目标需 `overwrite:true` |
| `sw_cad_to_mesh` | 外来 CAD 中转：STEP/STP/IGS/IGES → `.stl`（走 SolidWorks `GetImportFileData + LoadFile4` 导入临时零件，导出后立即关闭），写后离线回读校验面数/包围盒并返回 bytes/sha256；STEP 已实机验证，IGES 同路径待样本 |
| `sw_import_step` | STEP/STP/IGS/IGES 可编辑导入：经 SolidWorks `GetImportFileData + LoadFile4`（临时关 3D Interconnect、多实体作零件数据，结束恢复偏好）导入为可编辑零件，校验零件类型/实体数（可 `expectSolids` 严格校验），另存 `.sldprt` 并回读实体/特征/体积快照与 bytes/sha256；默认关闭临时文档，`keepOpen:true` 保留继续建模；实机验收待补验 |
| `sw_mesh_repair` | 离线网格修复（3D 打印前处理）：顶点焊接去重、删重复/退化面、法线统一朝外（奇嵌套内腔壳反向）、按最大边数补洞、流形内部边折叠减面；输出 `.stl`/`.3mf` 并回读，报告修复前后 facets/points/水密/边界边/非流形边/壳体/体积/面积/bbox 与 changes；不依赖 SolidWorks |
| `sw_blender_convert` | 可选 Blender 适配器：BLEND/FBX/DAE/USD/USDZ/GLB/glTF/OBJ/PLY/STL 互转；后台执行 Blender（可用 `SW_FORGE_BLENDER`/`BLENDER_EXE` 指定），输出通用网格时离线回读校验，未装 Blender 报 `BLENDER_NOT_FOUND` |
| `sw_mesh_to_surface` | **版本不适配（保留 op 入口，未注册 JS 工具）**：SW2024 的 `SurfaceFromMesh` 恒 errcode=-1，限定 SW2022 及以下 |

### feature — `sw-forge-feature`（25 个：全部可用；2026-12-14 补 `sw_feat_mirror`，2026-12-16 补 `sw_feat_hole_wizard` / `sw_feat_hole_wizard_table`，2026-12-20 补 `sw_feat_dome` / `sw_feat_sweep_cut` / `sw_feat_cosmetic_thread`，2026-12-21 起 `sw_feat_edit_feature` 升级为统一编辑入口，2026-12-25 补只读 `sw_feat_probe`，2026-12-26 P5 补全量枚举 `sw_feat_list_edges`）

| 工具 | 能干什么 |
| --- | --- |
| `sw_feat_probe` | **只读模型空间点探针**（内部 op `probe`）：给 `point_mm` 查所在/最近的面、边、顶点，返回最近点 `closest_point_mm`、距离 `distance_mm`、类型（平面/圆柱/圆锥/球/环/自由曲面或直线/圆/其他）、法向/面积、圆柱轴过点/轴向/半径/直径、边长度/圆心/端点、所属特征，以及 `nearest` 最近候选。`kind=auto/face/edge/vertex`、`tolerance_mm`（默认 0.5）可调。不改选择集、不改模型 |
| `sw_feat_list_edges` | **只读全量边/面枚举**（内部 op `list_edges`，P5 新增）：`kind=edges`（默认）/`faces`/`both`，也可用 `include_faces`；逐条返回边序号、所在体/边序号、长度、曲线类型、圆/弧半径直径与圆心、起终点/中点、直线方向、所属特征；面返回类型、法向、面积、中心/包围盒、曲面几何与所属特征；支持 `body_index`、`limit`（仅截断列表，总数与 truncated 完整返回）。不改选择集、不改模型 |
| `sw_feat_pick` | 选面（法向/最近点）或选边（射线 `SelectByRay`，一次一条射线，回包 `edges` 给每条命中边的中点 `mid_mm` 与长度 `len_mm`）。**2026-12-25 T31**：点选面改为 `GetClosestPointOn` 判“点是否落在面内/到面最近距离 ≤ `tolerance_mm`（默认 0.5）”，不再只按面中心距离；未命中报 `NO_FACE_AT_POINT` 并列出最近候选（距离/类型/面积/法向/特征），成功回包附 `distance_mm`/`closest_point_mm`/`candidates`。**2026-12-10 已修**：射线选边不再逐边重复打同一射线；计数跟几何走，对着边中点打射线实测 72 发 72 中、每条恰好 1 条。射线只认边，不打穿面 |
| `sw_feat_fillet` | 圆角，Options=2（SW2024 实测必填） |
| `sw_feat_chamfer` | 倒角，ChamferType=1（SW2024 实测必填） |
| `sw_feat_shell` | 抽壳，IModelDoc2.InsertFeatureShell |
| `sw_feat_draft` | 拔模（**内部 op 名 `feat_draft`**）：`angle_deg` 角、`neutral` 中性面（六向，默认 bottom，也可 `{"point_mm":[x,y,z],"normal":[nx,ny,nz]}` 定点选——同方向有多张面时必须用这个，六向别名只按面积取最大）、`faces`（默认 `vertical` 全部竖直侧面，也可 `all` 或方向别名）。配方固定为"中性面 `Select2(False, mark=1)` + 侧面 `Select2(True, mark=2)` → `InsertMultiFaceDraft(rad, flip, False, prop_type, False, False)`"。**选完面之后不要读特征树**，否则 `tree_items` 阻塞 100 s+；体积/bbox 都在调用成功后读。`NO_FACE` 报错会列出最大的 6 张面（法向+面积）。实测 60×40×10 板、底面中性 10°：4 面出斜面，V 24000→25804.72 mm³，bbox 63.53×43.53×10（单边外扩 1.7633 = 10·tan10°，吻合） |
| `sw_feat_pattern` | 线性阵列 FeatureLinearPattern4 / 圆周阵列 FeatureCircularPattern4；方向/轴自动推导，`feature` 指定母特征；圆周另可给 `features:[…]` 把拉伸+拔模这类组合一起阵列（2026-12-14）；圆周 `body_pattern`（默认 auto）自动识别未合并独立实体并按实体阵列（轴 mark=1 + 母实体 mark=256），合并凸台/切除/圆角保持特征阵列，回包 `bodyPattern`/`bodySeeds`（2026-12-27，`ecf2fcc`） |
| `sw_feat_hole_simple` | **简单圆孔**（内部 op `feat_hole`，仅支持 front 平面的草图圆 + 切除；不是异型孔向导）。实体面上开孔走 `sw_forge_sketch_face` 建面草图 + `sw_forge_build` 的 `cut`，已在侧壁 Ø8 上实测成立。标准件/沉孔走 `sw_feat_hole_wizard`，自研参数化标准孔走 `sw_feat_hole_std` |
| `sw_feat_hole_std` | **参数化标准孔**（GB/T 70.1 柱沉 / GB/T 70.3 锥沉）：`type=counterbore`（柱形沉孔，内六角圆柱头）/ `countersink`（90° 锥沉，`cs_dia_mm`/`cs_angle_deg`/`cs_depth_mm`，锥深缺省按几何自动推算）/ `through`（光面通孔），M3–M12，`fit=close/medium/loose` 按 GB/T 5277 定通孔径，`positions` 一次给多个点；默认 `autoDimension=true` 给孔草图补直径驱动尺寸（工程图可直接导入 Ø）——**N 个孔只多 2 个切除特征**（通孔一张草图一次贯通、沉孔第二张草图一次定深）。走自研几何等效路线；**2026-12-16 起 Toolbox 已在本机接通**（`swtoolbox.dll` 随 SW 启动加载，界面里的异型孔向导可用、GB 库齐全），`HoleWizard5` 的 19 参封装仍待索引测绘，孔类 op 继续用这个 |
| `sw_feat_hole_table` | 查内置孔规格表：M3–M12 的三档通径、沉孔径、沉孔深，纯数据 |
| `sw_feat_helix` | 螺旋线/涡状线（**内部 op 名 `feat_helix`**）：`diameter_mm`+`plane` 自动画圆，或直接给 `sketch`；`height_mm`/`pitch_mm`/`revolutions` 按 `height_type`（0 高+螺距 / 1 高+圈数 / 2 螺距+圈数）取两个。回包给 `heightMm`/`pitchMm`/`revolutions`/`partBoxMm`/`startPointMm`（起点模型坐标，直接喂 `sw_forge_ref_plane` 的 `point`）。曲线件读不了质量属性，验收看包围盒；`feat.GetDefinition()` 可读 `IHelixFeatureData`（2026-12-21 F8 实测），高度/螺距/圈数编辑走它 + `ModifyDefinition` | ✅ op 级已验证（`螺旋线/涡状线1`、`Helix`，h=50/32 与包围盒 Z 向吻合；起点回读 (10,0,0)） |
| `sw_feat_thread` | **实体内外螺纹**（不依赖 Toolbox）：`mode=external` 自带毛坯圆柱再切螺旋牙槽（螺栓/丝杆）、`internal` 先打底孔再切（螺母/螺纹孔）；`fit_clearance_mm` 默认 0.15——外缩 d−cl、内放 d1+cl，两件总间隙正好 = cl，面向 3D 打印配合。M10×1.5 实测外螺纹 +0.26%、内螺纹 +0.02%（相对解析值），槽底宽 <0.35 mm 会被 SW 拒切 |
| `sw_feat_thread_table` | 查内置实体螺纹表（GB/T 197）：d / d2 / d1 / d3 / P，纯数据 |
| `sw_feat_edit_feature` | **统一编辑已有特征**（按类型分派编辑策略）：圆角 `radius`（别名 `radius_mm`）、倒角 `width`（`width_mm`）、拉伸/切除 `depth`（`depth_mm`）、抽壳 `thickness`（`thickness_mm`），单位 mm；旋转 `angle`（`angle_deg`），单位度，范围 (0, 360]，写 `D1@旋转名`；拔模 `angle`（`angle_deg`），单位度，范围 (0, 90)，写 `D1@拔模名`，仅改拔模角（中性面/方向/拔模面需重建，传 `neutral`/`flip`/`faces`/`prop_type` 会明确 `BAD_REQUEST`）；圆顶 `height`（`height_mm`），单位 mm，写 `D1@圆顶名`，仅改圆顶高度（反向/椭圆/目标面需重建，传 `reverse`/`elliptic`/`face_point_mm`/`face_normal` 会明确 `BAD_REQUEST`）；螺旋线/涡状线 `height`/`height_mm`（mm）、`pitch`/`pitch_mm`（mm）、`revolutions`/`revolution`/`rev`/`turns`（圈，>0，可小数），走 `IHelixFeatureData` + `ModifyDefinition`（Helix 只有起始角类 D7，没有高度/螺距/圈数 D 尺寸）；涡状线无高度、只改 `pitch`/`revolutions`；螺旋线仅支持 `scope=current`，单改当前模式派生量会切换定义方式并保留一个既有量（0→2 改高度保螺距、1→0 改螺距保圈数、2→0 改圈数保螺距）；线性阵列 `count`/`instances`（整数≥2，写 `D1@阵列名`）与 `spacing_mm`/`spacing`（mm，写 `D3@阵列名`）；圆周阵列 `count`/`instances`（整数≥2，写 `D1@阵列名`）与 `total_angle_deg`/`angle_deg`/`angle`（度，(0,360]，写 `D3@阵列名`；等分模式下为总角度；阵列方向/轴/翻转/等分/几何图案/母特征需重建，传 `axis`/`flip`/`equal_spacing` 等会明确 `BAD_REQUEST`）；异型孔向导 `HoleWzd`（走 `IWizardHoleFeatureData2` + `ModifyDefinition`，支持 `size`（规格，`ChangeStandard`）/`diameter`（主孔/底孔径）/`depth`（盲孔深）/`thread_depth`（螺纹深）/`counterbore_diameter`/`counterbore_depth`/`countersink_diameter`/`countersink_angle` 及 `*_mm`/`_deg` 别名，仅支持 `scope=current`；改规格可能被 SW 重命名特征，回包带 `featureAfter` 与改名提示；SW 可能限制 `thread_depth` 可写上限，写后回读不一致会回滚报 `EDIT_FAILED`；仅改螺纹深度不改变实体孔形时 `geometryChanged=false` + `definitionChanged=true` + warning）；扫描/扫描切除 `Sweep`/`SweepCut` 支持 `diameter`/`diameter_mm`/`circular_diameter_mm`/`circular_diameter`（仅圆形轮廓 `CircularProfile=True` 的扫描切除，草图轮廓改直径明确拒绝）与 `twist_angle`/`twist_angle_deg`/`twist_deg`/`twist`（度，非 0 自动切 `TwistControlType=8`，归 0 清回 0），走 `ISweepFeatureData` + `ModifyDefinition`，仅 scope=current）；钣金基体法兰 `SMBaseFlange` 支持 `thickness`/`thickness_mm`（mm，走 `IBaseFlangeFeatureData`+`ModifyDefinition`，仅 scope=current；只支持基体法兰特征本身，外层 `SheetMetal` 文件夹特征拒绝）；旋转曲面 `RevolvRefSurf` 支持 `angle`/`angle_deg`（度，(0,360]，走 `ISurfRevolveFeatureData`+`ModifyDefinition`，仅 scope=current；用曲面体包围盒/面数/面积签名判断 `geometryChanged`，体积可不变，回包附 `geometrySignatureBefore/After`）。`scope`=current（默认）/all/配置名（螺旋线/异型孔/基体法兰/旋转曲面仅 current）；`dry_run=true` 只预演。普通特征走已验证的 `IDimension.SetSystemValue3` 正路，螺旋线走 `IHelixFeatureData` + `ModifyDefinition`；写后回读定义/`SystemValue` + `EditRebuild3` + whatsWrong/体积校验，失败自动恢复旧值并重建；未接入类型明确报 `EDIT_NOT_SUPPORTED`（不冒充成功；放样本机类型 `Blend` 与弯曲本机类型 `Bending` 均已登记 `rebuild:True`，返回“非标量定义特征，请删除原特征后按新定义重建”；`Bending` 的 `GetDefinition`/`GetSpecificFeature2` 为空，`D1@弯曲N`/`D2@弯曲N` 可写回读但不驱动几何）。回包带 `geometryChanged`（普通特征按体积/包围盒/质心对比，螺旋线另计参数是否变化以免保高度改螺距时包围盒不变误报），未变时带 `warning`，并回 `centerBeforeMm`/`centerAfterMm`。 |
| `sw_feat_project_curve` | 投影曲线：`sketch` + `sketch2`（两草图求交出 3D 曲线，扫掠路径常用）或 `sketch` + `face_point_mm`（草图投到面）。走 `IModelDoc2.InsertProjectedSketch2(Reverse)`（API 文档标 Obsolete，SW2024 COM 仍可调）。**2026-12-13 实测**：特征名「曲线1」、类型 `RefCurve`（不是 ProjectedCurve，按类型判成功会误报）；两张草图被占用后不能再拿去投影第二次，要新建草图 |
| `sw_feat_split_line` | 分割线（投影型）：`sketch` + `faces[{point_mm,normal}]`，把草图轮廓投到面上切面。`InsertSplitLineProject(IsDirectional, FlipDir)`；Mark 配方 = 草图 4 / 面 1。**2026-12-13 实测**：箱体顶面 6 面→7 面、体积 160000 mm³ 不变；面用 `face.Select2(True,1)` 选不上，必须退回 `Extension.SelectByRay(..., mark=1)` |
| `sw_feat_flex` | **Flex 弯曲/扭曲/锥削/伸展**（2026-12-17，内部 op 名 `feat_flex`）：走 `FeatureManager.InsertFlexFeature`（17 参，须先 `body.Select(False,1)`）。`type`=bend(0)/taper(1)/twist(2)/stretch(3)（**与 API 文档的 1/2 写反**）、`angle_deg` 度（内部转弧度）、`bend_axis`（红 X）/`twist_axis`（蓝 Z，兼修剪面法向）、`pivot_mm`（缺省 bbox 中心）、`left_trim_mm`/`right_trim_mm`（修剪面到三重轴原点距离，mm；缺省 = `GetExtremePoint(±tan)` 的精确极值——**不能用 bbox 算**，bbox 虚胖 0.0002mm，trim 差 0.0001 就可能出体积 0 坏壳）、`hard_edges`。实测：80×5×1000 直条 twist 180°→V 405442.22 bbox 109.34×93.16×1000；再 bend 360°（bend_axis [0,-1,0]）→ V 405453.66 bbox 363.12×80.85×383.03（= 莫比乌斯模板逐位一致）。回包 `warning` 非空 = 体积 0 坏壳。没有改已有 Flex 参数的 API；`feat_edit` 对 `Bending` 明确返回 `EDIT_NOT_SUPPORTED` + 删除重建指引（无 `GetDefinition`/专用数据对象，`D1/D2` 不驱动几何），改参数只能删除后用本工具重建 |
| `sw_feat_move_body` | **零件级移动/复制实体**（内部 op `feat_move_body`，对应 SW「移动/复制实体」`MoveCopyBody`，2026-12-23 接入）：先按 `body_indices`（1 起，省略=全部实体）`body.Select(append, mark=1)`，再走 `FeatureManager.InsertMoveCopyBody2`。`action=move`（默认）/`copy`，`copies` 为新增副本数（1–100，默认 1，副本按变换整数倍累积）；`translate_mm=[dx,dy,dz]` 与旋转 `angle_deg`+`axis`（默认 `[0,0,1]`）+`pivot_mm`（省略=所选实体包围盒中心）**二选一**（SW 单特征不能同时平移+旋转，同时给会报 `BAD_REQUEST`）。**SW2024 SP0.1 实测坑**：API 参数名 `RotAngleX/Y/Z` 与实际轴不一致——分别实际绕 **+Z / +Y / +X** 右手旋转，且合成顺序 `R = Rx(c)·Ry(b)·Rz(a)`；实现已按 Rodrigues → `Rx(c)Ry(b)Rz(a)` 分解（含万向锁）并实测任意轴 `[1,1,0]` 90° 绕原点与解析一致。`MoveCopyBody` 不支持 `feat_edit`（返回删除再调用本工具的指引）。回包带 `bodyCountBefore/After`、`centerBefore/AfterMm`、`bboxBefore/AfterMm`、`volumeMm3`、`warning` |
| `sw_feat_hole_wizard` | **Toolbox 真异型孔向导**（内部 op `hole_wizard`，`engine=toolbox-wizard`）：`type=counterbore` 柱沉（GB/T 70.1）/ `countersink` 锥沉 90° / `hole` 普通孔 / **`tap` M 螺纹孔（GB 359，装饰螺纹）** / **`pipetap` Rc 锥管螺纹（GB 360，装饰螺纹，size 如 `Rc3/8` 自动归一为 `3/8`）**；`fastener` 默认 361/362/**356**/359/360（普通孔可选 355 钻孔大小 `Øx.x` / 357 螺纹钻孔 / 708 暗销孔；`size=6.6` 自动归一 `Ø6.6`）。**2026-12-22 起柱/锥沉/普通孔的 `through`/`through_both`/`blind` 全部走真 HoleWzd**（钻尖角：柱/锥沉 Value5、普通孔 Value2，blind/through_both 传 118°；`fit` close/medium/loose 写 Value4/Value1；显式 `cb_dia_mm`/`cb_depth_mm`/`cs_angle_deg` 覆盖标准值）；`through_both` 只支持沉孔/普孔。**2026-12-21 起 tap/pipetap 的 blind/through 走真 HoleWzd**：`depth_mm` 是底孔深、`thread_depth_mm` 是螺纹深，盲孔必须 `depth_mm > thread_depth_mm`（相等会触发 SW2024 坏分支，参数层直接拒）；默认 `fallback=false`，校验不过报 `WIZARD_VERIFY_FAILED` 而非普通切除顶替，且不支持 `force_geometry`。回包 `feature` / `sketch`（HoleWzd 与顶层孔位草图，可 `feat_rename` 改名）以及 `threadProps`、普通孔另回 `throughDiaMm`。校验不过或向导建坏时按 `fallback`（默认 true）降级几何等效并在 `notes` 说明；`force_geometry=true` 仍可直接跳过 Toolbox。建成后的 HoleWzd 可用 `sw_feat_edit_feature` 改 size/孔径/深度/螺纹深度/沉头字段（仅 scope=current；规格变更可能重命名，回包 `featureAfter`） |
| `sw_feat_hole_wizard_table` | 查异型孔向导用的 GB 紧固件索引表（柱沉 361 / 锥沉 362 / 普通孔默认 356、可选 355/357/708 / tap 359 / pipetap 360 等），纯数据 |
| `sw_feat_dome` | **圆顶**（内部 op `feat_dome`，2026-12-20 注册）：`face_point_mm`(+可选 `face_normal`) 选面、`height_mm` 必填 >0、`reverse` 反向、`elliptic` 椭圆圆顶。**选面必须 mark=1**（tool 已处理；mark=0 会静默空转，不报错、体积不变），判成功靠回包 `featureCountBefore/After` 与体积变化 |
| `sw_feat_sweep_cut` | **扫掠切除**（内部 op `feat_sweep_cut`，2026-12-20 注册）：`profile`（草图名）或 `profile_type=circular`+`circular_diameter_mm`，`path` 给草图或「螺旋线/涡状线N」（名字含螺旋线自动走 `REFERENCECURVES`），可选 `thin`+`thickness_mm`/`thin_type`、`merge_smooth`、`start_matching`/`end_matching`、`guides`（mark=8）、`twist`+`twist_angle_deg`。回包 `removed_mm3`（≤0 抛 `SWEEP_CUT_EMPTY`）。实体轮廓本机不可用（`SWEEP_CUT_NO_SOLID_PROFILE`）；扭转时路径草图必须过主轴 |
| `sw_feat_cosmetic_thread` | **装饰螺纹线**（内部 op `cosmetic_thread`，2026-12-20 注册）：`edge_point_mm` 边中点 + `size`（如 `M12x1.75`），可选 `standard`/`standard_type`/`end_type`/`depth_mm`/`diameter_mm`/`note`。纯注解：体积/表面积不变，只给工程图一段螺纹标注；要真螺纹用 `sw_feat_thread` |

### param — `sw-forge-param`（5 个，全部可用）

| 工具 | 能干什么 |
| --- | --- |
| `sw_param_list` | 列出全部尺寸名：特征级走 `GetFirstDisplayDimension` 链（`GetNextDisplayDimension` 遍历），草图特征再补 `D1..Dn@{草图名}` 探测（`source: feature/sketch`）。改外形长宽前先看这里有没有草图尺寸。装配体可加 `component`（Name2 全名 / 零件名前缀 / 文件名 / 完整路径）读目标组件零件，尺寸按组件引用配置 `ReferencedConfiguration` 读取；回包带 `component` / `assembly` / `configuration` |
| `sw_param_check` | 校验尺寸 |
| `sw_param_set` | 改尺寸值（只认 `sw_param_list` 里出现的名字）；`scope=all`/配置名逐配置 `SET_SPECIFIC` 写入 + `GetSystemValue2` 回读，失败整批回滚；回包带 `perConfig`、`rolledBack`/`rollbackFailed`、`boxBeforeMm`/`boxAfterMm`（仅动到活动配置时）。装配体加 `component` 改目标组件零件（默认 `scope=current` 写组件引用配置），`save=true` 校验通过后原地保存目标零件（不保存装配体）；保存失败同样回滚 |
| `sw_param_config` | 配置管理 |
| `sw_param_equation` | 方程式：`list` / `add` / `delete`。实测可用，`Add2(-1, '"D1@草图2" = "D1@草图1" + 10', True)` 返回 ≥0 即成功，重建后从动尺寸会跟着走 |

> **改外形尺寸的固定两步**：草图是坐标直画的，默认**没有驱动尺寸**，所以 `sw_param_set` 改不动 120/130 这类轮廓尺寸。正确顺序是
> `sw_forge_dimension`（AutoDimension2 基准线法，生成 `D1@草图1`）→ 从 `created` 拿真名 → `sw_param_set` 改值 → 重建。
> 实测常能一次标出两个方向（D1 长、D2 宽），但没有保证，缺的方向仍需界面手工补（docs §5 #12）。
> 多草图零件（主体 + 法兰）要给每张草图分别标：`sketch` 参数指定名字，否则永远只标到第一张。
> 另一条同样要紧：改尺寸后想两边一起长，光有对称约束不够，得让**每张**相关草图都参数化并用方程式联动
> （仪表盒底壳的实测：只加对称 → 140，只加方程 → 150，见 docs 补记 2026-12-10）。

---

## 2026-12-20 补注（草图补缺 2 个：转换实体引用 + 等距实体）

op 已在 core 包 `packages/core/py/ops_sketch.py`（`sketch_convert` / `sketch_offset` / `sketch_mirror` 同文件），JS 工具挂在 core `lib/tools/sketch_extra.js`；参数名与 op 一一对齐。

| 工具 | op | 能干什么 |
| --- | --- | --- |
| `sw_forge_sketch_convert` | sketch_convert | **转换实体引用**（`SketchUseEdge3`；`ConvertEntities` 本机空转）。`faces`=[面上一点 mm] 转面边界、`edges`=[边附近一点 mm] 射线选边逐条转；`loops`=outer（默认，面→外边界/所选边）/ inner（面→只内环）/ all（先外环后内环，两次调用）。不在编辑态时用 `sketch`（已有草图名，含被拉伸消耗的草图）/ `plane`（front/top/right/基准面真名开新草图）/ `face_point_mm`(+可选 `face_normal`，直接在实体面上开新草图，不建基准面) 起头；`edit` 缺省还原调用前编辑态（原不在编辑就退出，草图留树）。回包 `sketch` `facesPicked` `edgesPicked` `missedFaces`/`missedEdges` `calls` `segmentsBefore/After` `added` `lengthAfterMm` `createdSketch/createdOn` `stillEditing`。判成功看 `added>0`（没选中时也返回 True）。草图态下点选面只对与草图面平行/正对的面实测有效，垂直于草图面的面请改给 `edges` 逐边选 |
| `sw_forge_sketch_offset` | sketch_offset | **等距实体**（`SketchOffset2`）：先选源草图段再等距。`distance` mm（可负；闭合环正数=外扩，反了取负或 `flip:true`）；`both` 双向（默认 false）；`chain` 默认 true（选一段带整条连通环）；`cap` 开放链端帽 0 不封口（默认）/ 1 圆弧帽（每端 ARC，弧长 π·d/2）/ 2 直线帽（长 d）；`make_construction:true` 把**源图元**变构造线（产物仍是普通线）；`add_dimensions` 默认 false；`segments`=1 起序号（缺省=全部非构造线图元）；`sketch` 给草图名（不在编辑态时按名进入）；`edit` 缺省还原调用前编辑态。回包 `sourceSegments` `segmentsBefore/After` `added` `lengthBeforeMm/lengthAfterMm` `enteredSketch` `stillEditing`。判成功看 `added>0`（空选时 SketchOffset2 返回 False 且不建段）；新段插在 `GetSketchSegments` 列表**前面**，别按序号认新旧 |

---

## 2026-12-14 补注（7 个仍留 core/feature；另 5 个工程图/国标工具见上方 drawing 包）

这些工具的 op 早就通了，只是没注册成 JS 工具；参数名与 op 一一对齐，别再另造一套。

| 工具 | op | 能干什么 |
| --- | --- | --- |
| `sw_forge_capture` | capture | 单视角截图（长件/工程图用）：`view`，`path` 可省（省则自动落到 outDir 并回 `autoPath`），`width`/`height` 控渲染、`out_width`/`out_height` 控画布、`zoom_out`/`margin_rounds` 留边、`crop` 按轮廓裁、`hide_refs` 临时藏参考几何（拍完自动还原）；`scope=viewport`（默认）/`window` 整窗/`statusbar` 底部状态栏（`status_height` 默认 140、`settle_ms` 默认 300） |
| `sw_forge_sketch_mirror` | sketch_mirror | 草图实体镜像（零参 `SketchMirror`，全靠选择集）：`about` 指镜像线（序号/名，缺省第一条构造线），`entities` 指要镜像的图元，`edit` 默认留在草图 |
| `sw_doc_material` | material | 指派材料：`name` + 可选 `database`；回包 `changed` 为 false 说明名字在库里不存在 |
| `sw_doc_materials` | materials | 材料诊断：当前材料、解析 `.sldmat` 清单（默认前 30，`list_all` 全量）、按 `requested` 给相近候选 |
| `sw_feat_mirror` | feat_mirror | 绕基准面镜像实体（实体 +1、不自动合并）：`about` 镜像面、`body` 实体名或序号、`scope` 默认 0 |

> 四个包各自一个 `lib/tools/*.js`：`capture.js`（capture+ref_geometry）、`sketch_extra.js`（四个草图类：lengths / mirror / convert / offset）、`drawing_dim.js`（三个工程图尺寸类）、`gb.js`（两个国标类）、`material.js`（两个材料类）；`sw_feat_mirror` 挂在 feature 的 `feature.js` 里。

---

## 验收状态

- **108 个注册**（口径以根目录 `contract.json` 为准，2026-12-22 起由 `scripts\contract.py` 校验）：core 32 / feature 25 / surface 8 / mesh 13 / param 5 / drawing 21 / sheetmetal 1 / analysis 3；桥 154 个 op，只有 `ref_trace` / `ref_overlay`（纯图像）、封存的 `mesh_to_surface`、`win_frame`（K5 窗口控制）、`feat_delete` / `feat_rename` / `sketch_cleanup` / `sketch_info`（12-21 清理/改名/回读四件，只走 Python 桥）、`feat_suppress` / `feat_unsuppress`（12-21 压缩/解除压缩两件，只走 Python 桥）、`combine`、`verify_delivery`（S4 交付证据核验，12-22 加，只走 `sw_op`）、`selftest` / `health_check` / `recover`（D7/G3 自检、只读诊断与安全无损恢复，12-22 加，只走 `sw_op` / HTTP；配套 `scripts\doctor.py` S5）没有 JS 工具。`feat_edit` 已升级为统一编辑入口（圆角/倒角/拉伸切除/抽壳/旋转/拔模/圆顶/螺旋线/线性阵列/圆周阵列/异型孔向导/扫描/扫描切除/钣金基体法兰厚度/旋转曲面角度；未接入类型明确报 `EDIT_NOT_SUPPORTED`，放样 `Blend`、弯曲 `Bending` 与镜像/分割线/投影曲线走显式删除重建）。`capture` / `sketch_mirror` / 工程图 / 国标 / 材料 / `feat_mirror` 等已注册；`ref_geometry` / `sketch_lengths`、`dev_*` 四件、`sw_gate_census`、`sw_forge_lookup_api`、文件组织/日志/bug 上报/study 共 15 个原 JS 工具已于 2026-12-26 第二批治理下沉为 opOnly；`sw_feat_hole_wizard(_table)` 只做过调用冒烟。质量属性在 G01–G19 全量回归中稳定回读。
- **2026-12-26 P2 装配上下文尺寸读写（`param_list` / `param_set` 的 `component`、`save`，提交 `7ebbdaf`）**：离线回归 `regression_param_component_p2.py` PASS；**实机验收：未验收**（开发时 SolidWorks 正被另一会话占用，待空闲后补验）。
- **2026-12-26 P3 BOM 完整语义与导出（`bom` / `sw_forge_bill_of_materials`）**：离线回归 `regression_bom_p3.py` PASS；**实机验收：未验收**（待 SolidWorks 空闲后补验）。
- **2026-12-21 特征/草图压缩与解除压缩（`feat_suppress` / `feat_unsuppress`，只走 Python 桥 / MCP `sw_feat` 的 `suppress` / `unsuppress`）**：
  - API 语义（SW2024 SP0.1 实测）：`Feature.IsSuppressed` 是 bool 属性（加括号会 `TypeError`）；`IsSuppressed2(2, None)` 返回与 `GetConfigurationNames` 对齐的 tuple；`SetSuppression2(state, cfgOpt, cfgNames)` 中 `state` 0=压缩/1=解除，`cfgOpt` 1=仅活动配置、2=全部配置、3=指定配置（`cfgNames` 必须是 `VARIANT(VT_ARRAY|VT_BSTR, [names])`，传 Python list/tuple 或 `VT_VARIANT` 会返回 True 但静默无效）。
  - 系统节点保护：文件夹/原点不在 `tree_items`，改用 `list_features` 建索引识别；`实体(SolidBodyFolder)`、`原点(OriginProfileFeature)` 等直接 `BAD_REQUEST`。
  - 实测（临时零件 `零件124`，两配置 `SuppCfg` / `默认`，体积 22000 mm³）：压缩 `凸台-拉伸3` → `after:true` / `changed` / 体积 19200（Δ−2800）；`inspect` → `suppressedCount:1`；解除恢复 22000 / `suppressedCount:0`。`scope:"all"` 两配置同时压缩；随后 `scope:"默认"` 仅解除该配置（活动配置 `SuppCfg` 仍压缩，体积不变）；`scope:["默认"]` 指定配置数组可用。`dry_run:true` 只报 `wouldChange` 不改件；已处于目标状态记入 `already`；混合不存在名字 → 合法项处理、`missing` 列出不存在项；不带 `doc` → `DOC_REQUIRED`。失败回滚路径已于 12-22 实机验证（临时件 80×60×10 方块 + Ø10 通孔，V=47214.6018 mm³、特征 22 / 实体 1）：`feat_suppress {names:["切除-拉伸1","前视基准面"],scope:"current"}` 中 `前视基准面(RefPlane)` 失败，回包 `data.ok=false`、`failed=[前视基准面]`、`rolledBack=["切除-拉伸1"]`、`rollbackFailed=[]`；回滚后 `inspect` 体积/特征数/实体数/`suppressedCount=0` 与动作前一致，`切除-拉伸1`/`前视基准面` 均 `suppressed=false`；测试件与开工卡已删。
- **2026-12-21 清理/回读三件（`feat_delete` / `sketch_cleanup` / `sketch_info`，只走 Python 桥）**：
  - `feat_delete`（`ops_feature.py`）：经 `sw_com.rollback` 删（每步回读树，真没了才记 `removed`），回 `removed`/`blocked`/`missing`/特征数与体积前后对比；名字一个不在 → `NOT_FOUND`；`dry_run` 只报在不在。
  - `sketch_cleanup`（`ops_aux.py`）：`FeatureManager.GetFeatures(True)` 列顶层 + 子特征链（`GetFirstSubFeature`→`GetNextSubFeature`）判已消耗；孤儿 = 顶层草图不在任何子特征链里。`doc` 必填；`dry_run` 先看；删除走 `sw_com.rollback`，回 `orphans`/`deleted`/`remaining` + 体积对比。
  - `sketch_info`（`ops_aux.py`）：只读回读草图图元（`from`/`to`/`lengthMm`/`construction`/`rawType`/`kind`/`radiusMm`/`centerMm` + `centerlines`/`bboxMm`），坐标为草图局部 mm（未做 ModelToSketch 反变换）。2026-12-24 扩展约束状态/几何关系/尺寸清单（`constrainedStatus`、`relationCount`/`relations[]`/`relationSummary`、`dimensionCount`/`dimensions[]`/`dimensionSummary`）；钩形草图实测 `constrainedStatus=3`、22 条关系、9 个尺寸，欠定义反例 `零件15/草图1` 为 2 欠定义、19 条关系、8 个尺寸。
  - 实测（2026-12-21，SW2024 SP0.1，走桥 `/op`）：`sketch_info{草图13}`（前端盖主孔回转草图）→ 11 段、constructionCount=1、中心线认出 `[0,5]→[0,-70]`；`sketch_info{草图20}` → circle r7.5 圆心 `[0,-49]`、bbox `[-7.5,-56.5,7.5,-41.5]`；`sketch_cleanup{doc:"前端盖_v1.SLDPRT", dry_run:true}` → 24 草图 / 24 已消耗 / `orphans:[]`；写路径在 dev 件 `测试_孤儿清扫测试_01`（40×20×8 板 6400 mm³ + 多余顶面草图）：dry → `orphans:["草图2"]` → 真删 → 体积不变、再调幂等 → `dev_close delete:true` 已清。错误路径：不带 doc → `BAD_REQUEST`；`sketch_info` 指向实体特征 → `BAD_REQUEST：…不是草图（类型 ICE）`；草图不存在 → `NOT_FOUND` 列可选名。
- **2026-12-20 草图补缺 2 个已真机验收**（测试件 `测试_测试_草图转换等距_01_01`，60×30×10 板 + Ø12 圆柱合并成一体，实跑后已删；走桥 `/op` 入口 `swj.SW`）：
  - `sketch_convert` → 面点 `[20,0,5]` + `loops:"all"` + `face_point_mm:[20,0,5]`：一步新建面上草图 `草图33`（`createdSketch:true` `createdOn:"face@(20.00, 0.00, 5.00)"`），0 → 5 段（4 line 30/60 + 1 ARC 37.699，长 217.699），`edit:true` 时 `stillEditing:true`；`plane:"front"` + `edges:[[30,0,5],[0,15,5]]` → 新建 `草图34`、2 段 90.0 mm、缺省退出（`stillEditing:false`）；
  - `sketch_offset` → 编辑态续跑 `+2mm`（`edit:false`）：5 → 10 段（+5：外环 64×34、圆 r8 长 50.265），总长 217.699 → 463.965；按名进入 `-1mm`：10 → 20 段（+10，总长 899.363）；`both:true +1.5` → 2 → 6 段（270.0）；`cap:1, chain:false, segments:[1]` → +3 段（2 段 ARC 4.71 + 1 line）；`make_construction:true` → 源段 `ConstructionGeometry=true`、产物普通线；
  - 错误路径 `NO_TARGET` / `NO_SKETCH` / `SELECT_FAILED` / `BAD_REQUEST`（序号越界、distance=0、loops=inner 无 faces）均按顶层 `code` 返回，失败后 `ActiveSketch=None`、基准面仍 3 张、体积恒 18678.584 mm³。
  - 备注：JS 工具改动要进已安装副本（宿主 `node_modules`）需先跑 `scripts\diff-installed.ps1 -InstallRoot <宿主目录> -Apply`；桥直接读仓库，op 立即可用。
- **2026-12-20 新增 5 个已真机验收**（测试件 `测试_工具补齐_01`，80×80×10 方块为基准，实跑后已删）：
  - `sw_forge_axis` → `基准轴1`，`nameVerified:true`；
  - `sw_forge_section` → `on:top` + `offset_mm:5` + `reverse:true` 出图与关剖面后同一视角对照，厚度切开、体积/bbox 不变；`{remove:true}` 秒回并清掉脏显示态；
  - `sw_feat_dome` → `圆顶1`（`Dome`），特征数 23→24，体积 65608.495→66044.157（+435.66，球冠量级对得上）；
  - `sw_feat_cosmetic_thread` → `装饰螺纹线1`（`CosmeticThread`，GB 13 / 机械螺纹 / M12x1.75），体积不变；
  - `sw_feat_sweep_cut` → `切除-扫描1`（`SweepCut`，profile mark=1 / path mark=4），切掉 **141.372 mm³**，与理论 π·1.5²·40/2=141.37 吻合。
  - 同批修掉两处真机才暴露的问题：`geom.js` 误 import `common.js` 不存在的 `round`（会让整个 core 包加载失败）；`sketch_face` 把单位法向又除了一次 `MM`，回包 `[0,1000,0]` 且法向核验失效（现在 `[0,1,0]`）。
- **踩过的坑（2026-12-20）**：宿主/面板会自己发 `capture`/`status`，把活动文档切成用户正在改的件。`sketch_face` / `build` 不显式给 `doc` 就打到那个件上（当时在 `阐释者-v8` 上误加了一刀凸台+一张草图）。**凡是不属于当前 op 的文档，一律显式传 `doc`（标题或路径）；发现误改先删特征再核对体积**（本次用日志里 12-19 的 `1050367.1` 做基准，删完回读 1050367.125、实体数 20 复原）。
- **golden 主链回归已落地（2026-12-20）**：`scripts\golden-regression.ps1` + 基线 `scripts\golden-baseline.json`，一条命令跑 6 条最常摸的 op，约 25 s：
  | 步 | op | 体积 mm³ | 理论 |
  |---|---|---|---|
  | S1 基体 80×160×10 | `build`(sketch+extrude) | 128000.0000 | 128000 |
  | S2 Ø16 通孔 through_all | `build`(sketch+cut) | 125989.3807 | −π·8²·10 |
  | S3 孔线性阵列 ×3 spacing 20 沿 z | `feat_pattern` | 121968.1421 | −2×2010.619 |
  | S4 四条竖边 R3 | `feat_fillet` | 121890.8853 | −4×19.3142 |
  | S5 关于右视面镜像 | `feat_mirror` | 243781.7706 | ×2（x=0 面，镜像体不重叠） |
  | S6 剖面 on/remove | `section` | 243781.7706 | 显示态不动几何 |

  每步都拿理论与实测对差（`Emerge` 列），连跑两次全 0.00、PASS；`-Record` 重录基线，默认模式按 0.05 mm³ 容差比体积 + bbox 精确比 + 尾部特征名漂移提醒。配方刻意设计成"每步体积都能用公式整除"（偏置基体让镜像体积精确翻倍），所以基线不是"上次跑出来的数"，而是能解释的数。
  - 写脚本时被逼出来的一个真坑：`feat_fillet` 的射线若从边中点沿 **+z** 打，会穿过整个零件命中**对侧同一条边**，4 条竖边只圆到 2 条、体积只减一半（38.63 vs 77.26）。射线必须**从板外朝内**给（`origin_mm` 放到 z=±85，方向指向零件）。
- **异形孔向导回归已落地（2026-12-21）**：`python.exe scripts\regression_hole_wizard.py`（实机，约 30–60 s；临时空白件不保存关闭）
  - 80×40×30 方块（96000 mm³）→ `tap M6 blind depth15/thread12` `engine=toolbox-wizard`、`dV=-304.356`、`threadProps.Type=46`；`pipetap Rc3/8 blind depth15/thread14` `dV=-3043.666`、`Type=37`；
  - 底孔深 == 螺纹深（14/14）→ `BAD_REQUEST` 文案带“必须大于”，树节点/体积不动；
  - `feat_rename` 混合合法+非法名字 → 整单 `BAD_REQUEST` 且报错带 `建议→坏-名字`，合法那条也不会先改；4 条合法改名后体积 Δ=0；
  - `sketch_cleanup dry_run` → `sketchCount=3 consumedCount=3 orphans=[]`（HoleWzd 顶层孔位草图不再误报）；终检 `92651.978 mm³` / 1 实体 / 2 个 HoleWzd；
  - 工具层静态冒烟：`node scripts\smoke-hole-toolbox.mjs`（schema 枚举 `tap/pipetap`、`thread_depth_mm` 透传、螺纹输出渲染、table 枚举），已并入 `package.json` 的 `npm run check`。
- **写操作文档守卫 K1 已落地（2026-12-20）**：`packages/core/py/doc_guard.py`，挂在 `run_op` 这一处派发点（91 个 op 统一生效，不散进各 op）。三道闸：
  | 闸 | 触发条件 | 回包 code |
  |---|---|---|
  | 1 | 写 op 不带 `doc` | `DOC_REQUIRED` |
  | 2 | `doc` 裸名同时匹配多个已打开文档 | `DOC_AMBIGUOUS`（列候选，要全路径） |
  | 3 | 目标在 `SW_FORGE_WORK` 之外、且 size+mtime 与上次确认不同 | `USER_DOC_UNCONFIRMED`（加 `own_user_doc:true` 确认） |

  写 op 口径：`_WRITE_EXACT` 列了 `build/sketch_face/sketch_convert/sketch_offset/sketch_mirror/dimension/plane/axis/section/save/material/set_props/sheet_metal/assembly/param_set/param_equation/param_config/cosmetic_thread`，前缀 `feat_/hole_/thread/surf_`；`drawing_*` 第一版不列（误伤成本高于收益）。
  实机验收（2026-12-20 23:0x，SW2024 SP0.1）：
  - `plane` / `feat_fillet` 不带 doc → `DOC_REQUIRED`，156/160 ms 拒掉，未碰 COM；
  - 外部件（`tmp-guard\user_like.SLDPRT`）写 → `USER_DOC_UNCONFIRMED`（1.4–1.7 s，含激活）；带 `own_user_doc:true` → 通过并真建基准面（15.9 s）；再写不带确认 → 直接通过（9.5 s，指纹命中）；
  - 手工改 mtime 模拟外部改动 → 重新 `USER_DOC_UNCONFIRMED`，绑定校验闭环成立；
  - `save` 成功后自动刷新指纹（`after_op`），不会自己拦自己；
  - 6 链 golden 回归 PASS，主链 6 步体积/bbox `Emerge` 全 0.00，未见误伤。
  - 未能实机构造：`DOC_AMBIGUOUS`——SW2024 对同名件第二次 `open` 直接回 65536（已在打开），未保存的工程图没有路径、stem 参与不了匹配。该闸按 G26「图纸 vs 同名装配体」的真实历史保留为防御，逻辑走单测口径（`_reject_ambiguous`）而非实机。
  - 排查开关：`SW_FORGE_DOC_GUARD=off`；账本 `$SW_FORGE_WORK\doc-acks.json`（`SW_FORGE_DOC_ACKS` 可覆盖）。
- **每 op 几何断言 K6 最小版已落地（2026-12-20）**：`packages/core/py/geom_assert.py`，与文档守卫同挂 `run_op`，写 op 前后各取一次**特征数 + 实体数**（不取体积——千面件要 100+ s，日常每步承担不起）。结果写进 `data.geom`：`{features:[前,后], solids:[前,后], delta:{features,solids}, ok, ms, probe_ms}`；不通过时同时给 `data.warning`。**只报告不抛错**，理由同 `progress_stalled`：误杀会把能跑的路堵死，先攒数据。
  期望增特征的 op：`feat_`（除 `feat_pick`/`feat_edit`）、`hole_`、`thread`、`surf_`（除 `surf_stitch`）、`plane`、`axis`；`build` 不在内（可能只跑草图步）。
  实机验收（SW2024 SP0.1，2026-12-20 23:1x）：
  | 用例 | geom | 说明 |
  |---|---|---|
  | `build` 80×80×10 板 | 特征 18→20、实体 0→1、`ok:true` | 草图1 + 凸台-拉伸1 |
  | `feat_fillet` R3 一条竖边 | 特征 20→21、实体 1→1、`ok:true` | 1.4 s |
  | `feat_shell` 壁厚 100（板厚 10） | 特征 21→21、`ok:false` + `warning` | **回 `ok:true` 的老毛病被当场点名**，这是本项最大收益 |
  | `plane` 空件 | 特征 18→19、`probe_ms:61` | 两次快照纯开销 61 ms，占该 op 1.37 s 的 4.4% |

  6 链 golden 回归复跑 PASS（`Emerge` 全 0.00），六步耗时与加断言前同档（5.9/4.8/4.0/3.2/4.4/2.1 s），未见额外开销。开关 `SW_FORGE_GEOM_ASSERT=off`。
- **按 op 的超时预算 K3 已落地（2026-12-20）**：`tools/sw-forge-bridge/swd.py`。不再所有 op 共用 `SW_BRIDGE_TIMEOUT=900`，改成六档 **60/120/180/300/600/900**，单 op 取值口径 `max(实测 max, 2×p95)` 向上取档、不低于 60。依据是 303 份 `run-*.jsonl`（10748 行）按 op 统计的 p50/p90/p95/max，全表见 `docs/K3-op-budget-baseline-20261220.md`。
  解析优先级：**显式 `timeout` > `args.budget_s` > op 表 > 前缀表 > 900**。`args.budget_s` 是桥层参数，解析后从 args 摘掉不下发；`SW_BRIDGE_BUDGET=off` 把整表拉平回 900。
  | 档 | 代表 op | 依据 |
  |---|---|---|
  | 60 s | `status` `census` `plane` `axis` `section` `sketch_*` | p95 全部 < 6 s |
  | 120 s | `feat_fillet` `feat_pattern` `feat_mirror` `drawing` `dev_new` | max 54–74 s |
  | 180 s | `open` `build` `feat_pick`、前缀 `feat_/hole_/thread/surf_` | max 121–136 s |
  | 300 s | `inspect` `capture` `feat_chamfer` `interference` | max 133–266 s（`feat_chamfer` p95 149.7 / max 243.4） |
  | 600 s | `save` `assembly` | `save` max 420.7 s——误杀等于"正式件没存上" |

  `TIMEOUT` 回包重写了，现在带 `budget_s` / `budget_source`（table/args/explicit/default/table_off）/ `elapsed_s` / `progress_age_sec` / 该 op 的实测 `p95, max`，并给一条二选一的 hint：最后 30 秒内还有输出→"像在干活，带 `budget_s=N` 重发"；早就静默→"先 `/log?n=50` 再决定"。新增 `GET /budgets`（整表）与 `GET /budgets?op=x`（单查），`/health` 的 `op` 段加了 `budgetSec`/`budgetSource`。
  实机验收：`build` 8 步 + `budget_s=5` → 5.0 s 回 `TIMEOUT`（`budget_source:"args"`、`progress_age_sec:1.2`）；杀进程后下一次 `status` 2 s 内自动重连，**SW 里文档与实体仍在**；6 链 golden 复跑 PASS（5091/4728/3220/2895/4315/1964 ms，无一步触顶）。**注意：改的是 daemon，`/reload` 不生效，必须 `sw.ps1 -Down` + `-Up` 重启桥。**
- **交付回执 K4 + 调用侧错误提示 R6 已落地（2026-12-20）**：改 `packages/core/py/ops_doc.py`（`save`/`export` 回包 + 两个前置闸）与 `sw_com.focus_doc`。
  | 改动 | 内容 |
  |---|---|
  | `save`/`export` 回包加 `receipt` | `{local_copy, size, mtime, sha256}`；`hash=false` 可跳过，超 `SHA256_MAX_MB=512` 自动跳过并标 `sha256_skipped:true`；原地保存另带 `ms` |
  | 锁预检（R6） | 另存/导出到已存在目标前用写方式试开一次，被别的进程独占直接回 `FILE_LOCKED`；目标就是本文档自己的路径时跳过（SW 自己持句柄属正常） |
  | `DOC_NOT_OPEN` 带清单（R6） | 回包附「当前打开 N 个：…」，最多列 6 个，不用再猜 doc 该传什么 |

  实机验收（SW2024 SP0.1，`测试_receipt_01` 80×80×10）：
  | 用例 | 结果 |
  |---|---|
  | `export` STEP | `size 15762`、`sha256 4fc22b1b…`，与 PowerShell `Get-FileHash` **完全一致** |
  | `export` STL | `size 684`、`sha256 55254fea…`，与 `Get-FileHash` 一致 |
  | `export hash=false` | `sha256:null` + `sha256_skipped:true` |
  | `save` 原地（21 特征） | `bytes 82043`、`ms 580`、`receipt.sha256 219a5ee0…`；**关件后** `Get-FileHash` 复核一致 |
  | 独占锁住 .step 再 export `overwrite:true` | **`FILE_LOCKED` 292 ms 返回**（以前要等 404 s 长尾才 `SAVE_FAILED`） |
  | 解锁后同路径 overwrite | 正常，`sha256 f842aa9f…` 更新 |
  | `plane` 带不存在的 doc | `DOC_NOT_OPEN：没有打开名为 '没这个件' 的文档；当前打开 1 个：测试_receipt_01.SLDPRT` |

  6 链 golden 复跑 PASS（4084/4448/2650/2480/3919/1855 ms）。踩坑记录：本模块有 `def open(args)`（打开文档的 op），**模块级定义把内置 `open` 遮住了**，helper 里必须用 `io.open`，否则 `TypeError: open() takes 1 positional argument`。
- **阵列预检 R2 + 扫掠切除预检 R4 + `view` 枚举收尾 R6 已落地（2026-12-20）**：改 `packages/feature/py/ops_feature.py`、`packages/core/py/sw_com.py`、`packages/core/py/shot.py`。
  | 改动 | 内容 |
  |---|---|
  | 圆周阵列参数预检（R2） | 动 COM 之前先算 `π·外径/count`：`count ≥ 8` 且每份弧长 < 0.3 mm 时直接回 `PATTERN_PRECONDITION`（附建议 count 上限）。阈值只定在"必然自相交"这一档，宁可漏报也不误杀 |
  | 重试自适应（R2） | 首次回空且耗时 ≥ 3000 ms（几何问题）不再重试；只在"秒回"（状态/选择集问题）时才重试到默认 3 次 |
  | 母特征名兜底（R2） | `找不到种子特征 X` 改成带候选：列特征树里可当母特征的实体特征（排除 `*Folder` 节点/基准面/原点/草图），最多 8 个 |
  | 实体轮廓前置拒（R4） | `profile_type=solid` 在本机 100% 静默失败，原来要跑完整轮两套 mark 才报；现在进 COM 前直接回 `SWEEP_CUT_NO_SOLID_PROFILE` 并给替代路径 |
  | 扫掠失败给候选（R4） | `SWEEP_CUT_FAILED` 附「当前件里可用的候选：草图 …；曲线 …」，同名副本 `草图1<2>` 只留一个、各最多 5 个；失败原因从一句话扩成三因清单 |
  | `view` 合法枚举（R6） | 未知视角的 `BAD_REQUEST` 列全 10 个合法值；传 `section`/`剖面`/`detail` 这类时额外点明「剖面用 op `section`，局部放大用 `drawing` 的视图落位」 |

  实机验收（`测试_R2R4_01` Ø10×10 圆柱，SW2024 SP0.1；测试件已删）：
  | 用例 | 结果 |
  |---|---|
  | `feat_sweep_cut profile_type=solid` | `SWEEP_CUT_NO_SOLID_PROFILE` **668 ms**（原来要跑两套 mark 才回） |
  | Ø10 排 120 份（每份弧长 0.262 mm） | `PATTERN_PRECONDITION` 712 ms，给出「count 建议 ≤ 104」 |
  | 种子名写错 `凸台-拉伸9` | `NOT_FOUND`，候选只剩 `凸台-拉伸1`（首版混进 7 个 `*Folder` 节点，已按类型过滤） |
  | 开口折线轮廓 × 螺旋路径 | `SWEEP_CUT_FAILED` 2.8 s，候选「草图 草图1、草图2、草图3；曲线 螺旋线/涡状线1」 |
  | `view views=["iso","section"]` | `BAD_REQUEST` 644 ms，列 10 个合法值 + 指出剖面要用 op `section` |

  6 链 golden 复跑 PASS（5444/3834/3545/3109/4775/1822 ms）。
  **踩坑**：`sketch` 不是独立 op（只有 `sketch_face`/`sketch_convert`/… 这些），单独加一张草图要走 `build` 的 step；`InsertCutSwept5` 失败时会在件里留一张空草图（本次留下 `草图2<2>`…`<5>`），同一件上反复试扫掠会让特征树越来越乱。
- **镜像空壳快速回滚 R3 已落地（2026-12-21）**：改 `packages/feature/py/ops_mirror.py`（新增 `_top_features` / `_last_feature` / `_delete_feature_fast`，`_ref_planes` 改走顶层链，`feat_mirror_feature` 主体改用新读数）。
  | 改动 | 内容 |
  |---|---|
  | 不再扫树 | 顶层链遍历（`FirstFeature→GetNextFeature`，23 个顶层节点）这台机实测 0.9–1.0 s/趟，`tree_items` 递归全树 1.8–2.6 s/趟。原来一次 `feat_mirror` 要扫 3 趟 + 回滚 `sw_com.rollback`（`find_feature` 递归扫树两次）再 2 趟。现在基准面走 `_top_features`；"建没建出镜向特征"改看 `GetLastFeatureAdded` 名字变没变（5–20 ms） |
  | 空壳直删 | 失败回滚换 `_delete_feature_fast`：直接用 `GetLastFeatureAdded` 返回的特征对象 `Select2 → EditDelete`，`GetFeatureCount` 前后回读校验，约 104 ms（原来 4277 ms） |
  | 失败路径少扫一趟 | `mirrorFeatures` 全件列表只在成功回包里列（失败路径不再为它多走一趟顶层链） |
  | 回包/日志带 `timing` | 成功回包带 `timing` 分项毫秒：`resolveAboutMs/massMs/insertMs/lastMs/mass1Ms/verifyMs/topMs/rollbackMs/totalMs`；失败写 stderr `MIRROR_EMPTY_TIMING`，文案附「判空+回滚 N ms」 |

  实机验收（SW2024 SP0.1；`测试_R3_01`–`05` 与 `测试_镜像R3_01` 均 `close save:false` 后删除）：
  | 用例 | 改前 | 改后 |
  |---|---|---|
  | 建出空壳→回滚（`测试_R3_05` 60×40×10 板+孔(45,0)，`geom_pattern:false`） | `MIRROR_EMPTY` **12367 ms**（回滚 4277 ms） | `MIRROR_EMPTY` **1787 ms**（内部：判空 11 ms、回滚 104 ms、挑基准面 675 ms） |
  | 重复镜像（`测试_R3_01` 已有镜向1 后再镜像，没建出特征） | 6974–7402 ms | **729 ms**（内部 235 ms），树里 镜向1 不动、体积不变 |
  | 成功特征镜像（`测试_镜像R3_01` about=right 切除-拉伸1） | — | `ok:true`，ΔV=-502.655，`newMirrors:["镜向1"]`，1199 ms（内部 581 ms） |
  | 镜像面不过质心（about=top 不 force） | `SUSPECT_PLANE` | 977 ms，候选「前视基准面、右视基准面」 |
  | about 传实体面 `{face_point_mm:[30,5,0]}` | — | `MIRROR_EMPTY` 385 ms，树里无残留空壳 |

  6 链 golden 复跑 PASS（2516/3560/1275/1543/2555/1651 ms；S5 实体镜像 4775 → 2555 ms）。
  **踩坑**：① 顶层链 23 个节点里十几个是系统文件夹（Favorite/History/SolidBodyFolder…），`GetNextFeature` 单次 20–25 ms 是大头；② `GetLastFeatureAdded` 在 SW 没建出特征时返回**旧特征**不是 None，判"建没建出"必须比对前后名字变没变；③ `_top_features` 里 `GetTypeName2` 给的是 `RefPlane`/`MirrorPattern`/`ProfileFeature`/`ICE` 这类英文类型名。
- **桥稳定性 R5 已落地（2026-12-21）**：改 `packages/core/py/forge_server.py`（`_RETRYABLE_HINTS` + `run_op` 的 `SwError` 分支）与 `tools/sw-forge-bridge/swd.py`（`_CHILD_DEAD_HINT`、`Child.call` 两处 `CHILD_DEAD` 回包、`Child.health()`）。
  | 改动 | 内容 |
  |---|---|
  | 掉线错误带 `retryable` | `SW_NOT_RUNNING` / `CHILD_DEAD` 回包多 `retryable:true` + 一句 `retry_hint`（"把 SW 重新打开后原样重发本条即可" / "下一次请求会自动重启子进程，SW 里文档不丢；原样重发本条即可"）。`TIMEOUT` 故意不标（真超时，看 K3 的 `progress_age_sec`/`budget_s`） |
  | `/health` 顶层补计数 | `pendingCount` / `busyCount`，与 `jobs.counters.pending/busy` 同源（**累计**值，daemon 重启清零）；实时有没有在跑看 `jobs.active` |
  | 自动重连（本来就通，本轮核实） | `sw_com.connect()` 每次 op 都重新 `GetActiveObject`，没有缓存 COM 指针；子进程死了下一个请求 `ensure()` 直接重拉 |
  | 裸子命令直通（12-16 已修，本轮复测） | `up/down/reload/log/events/health/ops/jobs/job` 在 `sw.ps1` 里 switch 直通，不再当 op 派发；`sw health` 正常出 JSON |

  实机验收（SW2024 SP0.1；`测试_R5稳定_01` 已 `dev_close delete:true` 删）：
  | 用例 | 结果 |
  |---|---|
  | build 跑到第 1 步时 `Stop-Process` 杀子进程 | 回包 `CHILD_DEAD` + `retryable:true` + `retry_hint`，**583 ms**（桥侧 829 ms） |
  | 杀完立刻发下一条 `status` | ok=True，自动重拉新子进程（pid 45988 → 45832），docCount=1 |
  | `window:0.001` 连发两条 `status` | 第 1 条 `pending:true`+jobId（`d9e6da52` → done/ok）；第 2 条 `BUSY`；`/health` 顶层 `pendingCount=1`、`busyCount=1`，与 `jobs.counters` 一致 |
  | 离线 stub 抛 `SwError("SW_NOT_RUNNING：…")` 调 `run_op` | 回 `retryable:true` + `retry_hint`；`BAD_REQUEST` 不带这两键（SW 在跑没杀，`SW_NOT_RUNNING` 只做了离线映射验证） |

  6 链 golden 复跑 PASS（2537/2485/1217/1127/1097/960 ms）。
  **踩坑**：改 `swd.py` 必须 `sw.ps1 -Down` 再 `-Up`（`/reload` 不管 daemon）；`-Up` 后 child 懒加载，首个请求才起。
- **SW 主框架隐藏 K5 已落地（2026-12-21）**：新增 `packages/core/py/ops_frame.py`（op `win_frame`；1 个 op，未注册 JS 工具 → 走 `sw_op` / HTTP），`forge_server.run_op` 收尾加 `ops_frame.sticky_rehide()` 钩子。桥 op 91 → **92**。
  | 改动 | 内容 |
  |---|---|
  | 隐藏/恢复 | `win_frame {action}`：`status` / `hide`（`ShowWindow(SW_HIDE)`）/ `show`（按隐藏前状态：原来最小化 → `SW_SHOWMINNOACTIVE`；非最小化 → `SW_SHOWNA` 不抢前台；`activate:true` 才 `SW_SHOW`+`SetForegroundWindow`） |
  | 认主框架 | 顶层窗口 + 进程映像 `SLDWORKS.EXE` + 类名 `Afx:` 开头 + 还原矩形 ≥600×400（滤掉 hotWnd 等 Afx 小窗和 `Internet Explorer_Hidden`）→ 本机唯一命中 hwnd 266994 |
  | 粘住 | 实测 `dev_new`（NewDocument）会把隐藏的主框架**重新显示成最小化**；`hide` 写 sticky → `run_op` 收尾 `sticky_rehide()` 再按回去；`show` 清 sticky。没开隐藏时只读一个小 json；实测 `status` 94 → 103 ms、`dev_new` 1234 ms（影响在 10 ms 级） |
  | 与 `gate.window` 门禁 | 闸只认 `_ledger.json` + COM 文档列表，不依赖任何窗口句柄：隐藏状态下 `dev_gate`/`dev_new`/`dev_close` 全正常（见下表） |
  | 截图 | 隐藏期间 `view` 走 SW 自己的 SaveBMP 照常出图（3 视角 PNG 112,814 B，图核过：板+孔清晰，非黑非空） |

  实机验收（SW2024 SP0.1；`测试_K5隐藏_01..03`、`测试_K5粘住_01`、`测试_golden_01` 均 `dev_close delete:true` 或脚本自删；截图 `work\shots\k5_hidden_test.png` 已删）：
  | 用例 | 结果 |
  |---|---|
  | 基线：SW 最小化在后台 → `dev_new`；SW 可见非最小化在后台 → `dev_new` | 前台窗口都没变成 SW（没抢焦点），SW 状态也没被改动（今天这两种情形没复现出「抢前台」；工具本身不依赖是否抢过） |
  | `win_frame {action:"status"}` | ok，139 ms，hwnd 266994，`normalRect [-28,56,1572,1008]`，title `SOLIDWORKS Premium 2024 SP0.1` |
  | `hide` | changed=true，~55 ms；复查 SLDWORKS 可见顶层窗口 0 个，前台仍非 SW；再 `hide` → changed=false「主框架本来就是隐藏的」 |
  | 隐藏中 `status` / `build`（80×60×8 板 + Ø5 通孔）/ `inspect` | ok（94 / 2001 / 476 ms，体积 37771.68 mm³ 与解析一致 80·60·8−π·25·8） |
  | 隐藏中 `view` iso+front+top | ok 5622 ms，PNG 112,814 B / 1400×1220，三格 fill 0.813 |
  | 隐藏中 `dev_gate` / `dev_new` / `dev_close` | ok（59 / 1438 / 全 True），docCount 3→0，`测试_K5隐藏_*` 盘上无残留 |
  | 隐藏中 `dev_new` 之后主框架是否仍隐藏 | 加 sticky 前：**重新变可见（最小化）**；加钩子后：`vis=False` 保持隐藏 |
  | 隐藏中 golden 六链 | PASS，全程 SW 保持隐藏：928/919/257/266/266/183 ms（比可见时 2537/2485/1217/1127/1097/960 ms 还快，省了重绘） |
  | `show`（藏前是最小化） | changed=true 53 ms，`vis=True iconic=True`，前台仍非 SW；再 `show` → changed=false「本来就可见」 |
  | 非最小化 hide → show | hide 60 ms → show 52 ms（changed=true），`vis=True iconic=False`，前台全程非 SW（没抢焦点） |
  | 参数校验 | `action:"bogus"` → `BAD_REQUEST`（列合法值）；未知参数 `foo` → `BAD_REQUEST` |

  边界（诚实标注）：① 只在桥的 Python（`python`，带 pywin32）下可用，缺 pywin32 回 `WIN32_UNAVAILABLE`；② 没注册 JS 工具（注册工具仍 88 个），走 `sw_op` / `sw win_frame '{"action":"hide"}'`；③ 隐藏后用户看不见 SW 窗口（要不被它晃眼就 hide，想看就 show）；④ 隐藏态下 `save`/`export`/工程图/装配没单独测，只测了上表这些；⑤ 12-14 报告里「建件时 SW 抢前台」今天两种基线都没复现（前台是豆包/别的程序），所以「K5 能防抢焦点」是靠 ShowWindow 语义保证的，不是靠复现实验。
  **踩坑**：① `ops_*.py` 里 `SwError` 在 `sw_com` 不在 `forge_server`——写成 `from forge_server import SwError` 会让整个 op 文件加载失败（日志 `加载 … 失败`，op 数少 1，别忽略）；② 恢复不能用 `SW_SHOW` 一把梭（会把最小化的 SW 拉回窗口并激活），要按隐藏前 `IsIconic` 分流；③ 隐藏状态是进程外文件 `%TEMP%\sw-forge-frame-state.json`，别手动删它——删了 sticky 就丢了，SW 会重新露出来（`show` 仍可用，只是按「非最小化」恢复）。
- **工程图 2D 标注 G29 PASS**（2026-12-13，单跑 45 s）：拾取 6 边（36 边全解析 1.8 s）、H60/V40/R10 三条驱动尺寸、错 `expect_mm` 回滚到 0 条、`move` 落点跟随、`finalList.count==3`、PDF 61.5 KB。
- **12-11 全量金样本 19/19 PASS**（`tests/golden`，209.2 s、0 ERR、无遗留文档）：G12 DFM 薄壁小孔、G13/G14 标准孔、G15/G16 实体内外螺纹 M10、G17 沉头螺栓装配（配合 同心1/重合1、端面缝 0.000、负样本 1374 mm³ 可检出）、G18 剖视+标注+标题栏（`total=5`、`sheet=1.0`、annot 13、PDF 84,135 B、DXF 101,722 B / DWG 52,542 B）、G19 GB/T 70.3 锥沉孔（V=45457.836，与解析一致）
- 2026-12-10 复验（装机副本直连）：`open(read_only=false)` 生效、`dimension` rv=0 出 `D1@草图1=120`/`D2@草图1=80`、`param_set` 改 140 读回 140 且包围盒 130→145、`feat_pick` 射线 72/72 命中、90 条边、`param_equation` 加式成功并驱动从动尺寸
- 仪表盒底壳验收 **6/6 全过**（2026-12-10 第二轮）：`草图1`(120×80) + `草图2`(130×90) 各标尺寸，加方程 `"D1@草图2" = "D1@草图1" + 10`，改 `D1@草图1` 120→140 后法兰自动跟到 150，bbox **150×90×45**、体积 108,509.8 mm³、特征树 33 项、重建零错误。交付件 `assets\gear\仪表盒底壳-参数化150.SLDPRT`
- **方程语法的坑**：`Add2` 要求式子里的尺寸名带英文双引号；写成命名方程（如 `长度 = 140`，名字不带引号）会 `EQUATION_FAILED` / 返 -1。通道一直是通的，是语法问题
- feature 0.4.0 真机（2026-12-08）：6 个工具逐个过；测试板 100×80×10，圆角 R5→79082.41736886602 mm³、倒角 W2→79650.66666666669 mm³、2 mm 抽壳→21616.10543605146 mm³、圆周 4 份/线性 3 份阵列成功、4×Ø8 贯通孔成功
- L0→L5 五级全过：新建闭环 60×40×8 板体积 19200 mm³ 回读自洽，STEP/BMP/PDF 生成，装配层级与 94 特征可读
- 生命周期闭环（0.3.0 新增）：40×30×10 板体积 12000 mm³ → save 67846 bytes → close
  → 内存 3102 → 2867 MB（回收 235 MB），归属键随 SaveAs 迁移成功
- 先保存再关闭（0.3.0）：已命名 dirty 原地存（dirty True→False、mtime 变）；
  未命名 dirty 自动落盘 68353 B；`save:false` 时确实不写盘（out 目录文件数 1→1）；
  守卫回收前先落盘，日志 `先存了 2 个`，两文件 67951 B / 67305 B
- 无超时无弹窗
- 录制闭环（0.3.0 追加，Python + Node 渲染层）：一份 17 行的账覆盖
  `new → build → mark → inspect → 失败一步 → view → save → 被拦的 new → close`；
  build 体积/bbox/特征名与手算一致；原子回滚时"整体成功、单步没落地"能分开看见；
  `close` 记 `closed:["零件40"]` + `{open:2}`；录制默认常开，`SW_FORGE_LOG=0` 才关

## 优化项与待办

所有优化项目、需求与验收待办统一维护在内部优化清单中（M / F / Q 系列及历史 O / R / K 项），本文不再单独维护「未竟目标」清单。