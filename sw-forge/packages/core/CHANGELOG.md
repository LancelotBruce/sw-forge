## [0.2.6] 2027-01-01（正式发版：Motion 动作扩展、优化扫描规则与脱敏收口）

- 根 workspace `package.json`、八包 `package.json`、`forge_server.VERSION` 与 README 徽章统一 `0.2.6`，打正式 tag `v0.2.6`；当前计数为 **108 个 MCP 工具 / 154 个后端操作**（core 32 / feature 25 / surface 8 / mesh 13 / param 5 / drawing 21 / sheetmetal 1 / analysis 3）。
- 汇总 `v0.2.6-beta.2` 之后的改动：Motion 动作算例新增重力 / 力 / 力矩 / 线性弹簧 / 阻尼 / 3D 接触与载荷增删，旋转 / 线性 / 振荡马达配置、Motion Analysis 采样与 MP4 导出；工程图技术要求模板 T29、T64 原生审计、evidence_pack、image_measure / image_review_ledger；工具代码继续瘦身并清掉多处 `*_impl.py` 委托层。
- ForgeDock 升级至 **0.1.4**：架构分层视图、12 小时 SolidWorks 资源监测（私有内存主 / 工作集辅 / CPU 右轴）、桥活动呼吸状态、Agent 并排布局与部署复制、WorkBuddy / Codex 工作站教程、失败计数与日志监控增强；开发者模式已优化标记改金色描边，`slimscan` 规则补齐依赖指纹、静态注入检查、连续 3 次跨天扫描稳定判定与成功使用次数不足 10 次自动 Beta 标记。
- 发版前脱敏：移除 `ops_motion.py` 的本机 SolidWorks 盘符路径、回归脚本中的本机示例路径，文档路径改为通用占位，归一化 `SKILL.md` 换行并通过 lite 脱敏包禁用词扫描。

## [0.2.6-beta.2] 2026-12-31（beta 预发布）

- 预发布打包：包含 `v0.2.6-beta.1` 之后的改动（ForgeDock 架构树与特征树忙态修复、FloW 实战缺口统一推进、发版前统一脱敏与工具计数同步等）；仍标注“未验收/未实机/待补验”的条目按 beta 口径先行提供。正式版 `0.2.6` 待补验后发布。

## [未发布] 2026-12-31（T65 首版：稳定契约名与中文展示名分层，纯离线）
- 新增 `packages/core/py/display_names.py`（schema `sw-forge.display-names.v1`，纯离线零 COM，SH generic）与同目录只读映射 `display_names.json`：按 `kind/key/language` 解析展示名，`displayName` 只做展示，契约键、文件名、路径、manifest 键、选择器、哈希保持稳定 ASCII 原值。
- 提供 `load_catalog`、`resolve_display_name`、`annotate_record(s)`、`contract_fingerprint`、`is_contract_identifier`、`normalize_language`；zh/en 切换时展示名变化、契约指纹一致；映射文件缺失/损坏/schema 不符/语言不支持/键缺失/非 ASCII 契约键均回退英文并带明确 `fallbackReason`/`note`，不抛异常。
- 新增 `scripts/regression_display_names_t65.py`（8 组离线回归 PASS）；`sh_layer_map.py` 登记 `display_names`（generic），contract.json 同步为 SH 57 / 通用 27，`contract.py --check` OK；未改任何现有 op 契约与真实特征名读取。
- 未做：报告/日志/UI 消费方接入（当前仅有纯离线映射与 annotate/fingerprint 能力），T65 记为待验收（离线 PASS）。

## [未发布] 2026-12-31（T63 首版：原生模板缓存内核与离线回归）
- 新增 `packages/core/py/template_cache.py`（schema `sw-forge.native-template-cache.v1`，纯离线零 COM，SH generic）：参数指纹支持 mm/deg 单位归一、默认值补齐、键排序与数字规范化，按 schemaVersion/family/paramsHash/generatorVersion/swVersion/language 分键；槽位 `<root>/<family>/<key>/manifest.json` + 模板文件，manifest 记录 files[{name,sha256,size}]/totalBytes/metrics/dependencies；临时目录写入校验后原子换入、同键安全替换；manifest/文件 size/hash/版本/语言异常均 miss 并回传 fallbackReason；LRU（maxEntries+maxBytes）；装配依赖集合核对；copy_hit 复制后哈希复核与失败清理；统一 cacheHit/cacheKey/fallbackReason 回包。
- 新增 `scripts/regression_template_cache_t63.py`（6 组离线回归 PASS）；`sh_layer_map.py` 登记 `template_cache`（generic），contract.json 同步；`contract.py --check` OK。
- 未做：窄族生成 op 接入、opt-in templateCache 参数、真实 SLDPRT/SLDASM 模板与 ReplaceReferencedDocument 重指、冷热耗时与 verify_delivery 实机复测；T63 状态为进行中。

## [未发布] 2026-12-30（T42 延伸：verify_delivery 支持工程图 `.SLDDRW` 关闭重开复核）

- 新增 `packages/core/py/drawing_delivery.py`（工程图交付重开辅助，schema `sw-forge.drawing-verify.v1`）：`take_snapshot` 采集当前图纸尺寸（名称/`valueMm`/`dimType`/`Prefix`/`Suffix`/`GetText(0)` 整条文字/`textMm` + `<MOD-...>` token）与视图清单/轮廓/比例；`compare_snapshots` 纯函数比对重开前后快照，输出 `drawing_dimension_count_match`/`names_match`/`text_match`/`value_match`/`position_match`/`raw_tokens_absent`/`drawing_views_match`；`run_drawing_review` 重开后调用 `drawing_review.review_drawing`，`summarize_review` 压成回执摘要。
- `ops_delivery.verify_delivery` 的 `reopen:true` 从仅 `.SLDPRT` 扩到 `.SLDPRT`/`.SLDDRW`：工程图分支关闭→`OpenDoc6(SW_DOC_DRAWING)` 重开→前后快照比对→`drawing_review`（默认 `include_model_dims=false`）→写 `drawingVerify`/`drawingReview`/`drawingCompare`；文字丢失、`<MOD-...>` 残留、数值/位置漂移、尺寸/视图增删或图面自检报错抛 `DELIVERY_DRAWING_MISMATCH`；新增 `drawingValueTolMm`/`drawingPosTolMm`/`drawingReview`/`drawingReviewIncludeModelDims`/`drawingReviewBudgetMs`/`drawingMarginMm`/`drawingScaleTol`/`drawingExpectViews`/`drawingExpectViewCount`/`drawingExpectTitle`/`drawingReviewLimit`；`reopen:false` 图纸回执标 `drawingVerify.performed:false`。`reuse_reopen_if_unchanged` 对缺 `drawingVerify` 或 review 未执行的工程图旧回执拒绝复用。
- `ops_delivery.delivery_audit`：`drawing_*` 写 op 计入几何锚点、`drawing_export` 计入导出锚点；工程图即使本 run 只有 open/save/verify 也强制生成 `fresh_verify`；`.SLDDRW` 的 `fresh_verify` 要求 `reopened:true`（或同哈希重开复用）+ `drawingVerify.performed/reviewPerformed/status=pass|warn`，否则 `DELIVERY_STALE` 并提示 `verify_delivery reopen=true`。
- 新增离线回归 `scripts/regression_verify_drawing_reopen.py`：快照比对（文字/数值/位置/尺寸增删/视图/`<MOD-DIAM>`）、工程图重开成功与失败（`DELIVERY_DRAWING_MISMATCH`、`SW_DOC_DRAWING`、`drawingVerify`）、审计对 `.SLDDRW` 的四种回执状态、同哈希复用判定、录制摘要保留 `drawingVerify`，全部 PASS；`regression_verify_timing_reuse.py`、`regression_delivery_audit_scope.py`、`regression_delivery_audit_transient.py`、`regression_p10_delivery_cleanup.py` 与 `contract.py --check` 均 PASS。**实机验收（2026-12-30，SW2025 SP5.0，副本 `T42_draw_reopen_01.SLDDRW`）：`save→verify_delivery(reopen=true)` 返回 `verdict=pass/reopened=true`，12 条尺寸、3 个视图前后一致、`drawing_review` 0 error / 0 warning，耗时约 13–16 s；`delivery_audit` 的 `fresh_verify` 放行（`drawingVerify=pass`），仅余本 run 无几何变更的 `NO_GEOMETRY_OPS` 告警。**
- 实机暴露并修复：`recorder._brief_result` 对 `verify_delivery` 的 run 摘要漏保留 `drawingVerify`/`reopenSkipped`/`reopenReuse`，导致 `delivery_audit` 从 run 日志读不到工程图重开回执而恒报 `DELIVERY_STALE`（“工程图重开回执缺少 drawingVerify 尺寸快照复核”）；摘要键补齐，回归新增 `test_recorder_keeps_drawing_verify_summary` 防复发。文档已同步 `references/delivery-verify.md` 与 SKILL.md。
- 共享桥并发修复：`ops_delivery._audit` 在未显式传 `run` 且给了 `doc` 时，改为在最近 10 个 run 中挑最近一个真正包含目标文档操作的 run（`_pick_audit_run_by_doc`），避免并行会话新建的空 run/别家 run 抢占导致 `AUDIT_SCOPE_NOT_FOUND`/`DELIVERY_STALE`；显式 `run` 仍完全按 run 走。`regression_delivery_audit_scope.py` 新增 `test_audit_without_run_picks_matching_doc_run`，实机复测不传 `run` 的 `delivery_audit {action:"audit",doc:"T42_draw_reopen_01.SLDDRW"}` 正确选中本 run 并 `fresh_verify=fresh`（`verdict=warn`，仅 `NO_GEOMETRY_OPS`）。

## [未发布] 2026-12-30（T42：原生直径 token 归一跳整条覆写，防保存重开复发）

- 实机根因（油泵盖_v3 项③）：`Section View A-A` 的 RD5/RD6/RD7 前缀含 `<MOD-DIAM>`；`SetText(1,"Ø")` 内存回读正常，但 `Save3→CloseDoc→OpenDoc` 后 SW 自动拼成 `Ø<MOD-DIAM>`，`drawing_review` 的 `RAW_MOD_TAG` 告警复发；整条覆写 `SetText(0,"Ø60"/"Ø35"/"Ø20H7")` 重开保持。
- `drawing_dim_text.py` 新增 `has_native_symbol_prefix`、`format_dimension_value_mm`、`build_symbol_override`（纯规则）。
- `sw_drawing_anno.apply_dimension_text_to_dd`：自动归一遇到当前前缀含 `<MOD-DIAM>`/`<MOD-RADIUS>` 时，不再只写 Prefix，改为读取 `IDimension.SystemValue×1000` 并整条覆写 `SetText(0, prefix + 数值 + suffix)`（如 `Ø60`、`Ø20H7`，Suffix 并入并清空）；回包增 `persistenceGuarded`/`linkedToModel`/`overriddenValueMm`。读不到尺寸值时抛 `TEXT_OVERRIDE_UNAVAILABLE`，不静默退回 Prefix 写法。显式 `text` 覆写仍走原有 PDF 安全归一。
- `sw_drawing.drawing_normalize_diameter_symbols` 与 `drawing_merge_diameter_annotations` 的普通光孔合并路径在原生 token 前缀时复用 `apply_dimension_text_to_dd` 的持久化整条覆写（如 `2×Ø11`）；自动孔标注 `3×`+SW 原生追加 M8 路径保持原逻辑。
- 离线回归：`regression_t42_dim_text.py` 新增 `test_native_token_persistence_guard` 与原生 token 光孔合并用例，共 **14/14 PASS**；相关 `regression_drawing_review_g1.py` 10/10、`regression_p9_drawing_export.py` 7/7、`regression_t45_drawing_params.py` 6/6、`regression_t42_dim_layout.py` 8/8、`regression_t42_missing_dims.py` 5/5 PASS。**实机验收：未做（待下次 SW 窗口实机复测）**。

## [未发布] 2026-12-30（命名纪律：接口差异文档与回归脚本改成一手描述）
- 该章原文件名与脚本名用的是口语化外号，不符合项目命名纪律，统一改成直白名称：文档 `references/com-interfaces.md`、脚本 `scripts/regression_com_interfaces.py`、实机结论数据 `scripts/data/com_interfaces_live.json`、报告 schema `sw-forge.com-interfaces-report.v1` / `sw-forge.com-interfaces-live.v1`、报告落盘 `work/logs/com_interfaces_report.json`。
- 正文按上下文改词：连接器页现象改述为"客户端行为"，接口层面改述为"底层差异 / 接口差异"，工程图文字类改述为"尺寸文本异常"。
- 引用点同步：`docs/skills/sw-forge/SKILL.md`（场景路由表）、`scripts/build-public-skill.py`（重写表与 references 白名单）、`docs/skills/sw-forge/NOTES-internals.md`、`scripts/regression_readonly_batch_policy.py`、`packages/core/py/drawing_dim_text.py` 注释。
- 校验：`regression_com_interfaces.py` 静态跑通（补探针 0 · 待实测 0 · 已覆盖 10 · 不适用 2）；`build-public-skill.py --check` 通过；`scripts/install-skill.ps1` 已同步装机副本（新增新名文档、删除旧名文档）；`contract.py --check` OK。

## [未发布] 2026-12-29（T59：`feat_pattern` 方向边失效兜底 + T36：变更影响与人工复核包）
- T59 修复 `packages/feature/py/ops_feature.py`：线性阵列选方向边前若缓存 IEdge 失效（选完种子后 `Select2` 回 False），按三条路重取——①持久引用：`GetPersistReference3(obj)` **单参数返回值**形态（SW2025 SP5.0 实测返 455 字节 Byte 数组；旧的双参数 byref 写法报 `DISP_E_BADPARAMCOUNT -2147352562`，保留为老版本兼容分支）→ `GetObjectByPersistReference3(ref, err)`；②端点坐标重枚举：遍历实体边按两端点 ±1 μm 判同一条边再选；③都失败才抛 `SELECT_FAILED：选不中方向直边（缓存边、持久引用重取、端点坐标重枚举三条路都失败）`。回包新增 `directionEdgeSource`（`cached`/`persist`/`reenum`）作为可观测证据。
- 新增 `scripts/regression_pattern_direction_edge.py`：伪 COM 离线回归 **17 项 PASS**（端点顺序不敏感、超容差不判同、cached 只选一次、persist 路线、byref 兼容路线、reenum 路线不误选同长邻边、三条路全失败不调阵列、种子选不中仍报原错）。
- 新增 `packages/core/py/change_impact.py`（T36，纯规则、零 COM、schema `t36.change-impact.v1`）：把"这一刀改完哪些东西过期了"算清楚并出人工复核包，**不自动重特征、不自动通过门禁**。孔按"面箱中心 XY + 直径"稳定编号 `H1..Hn`（面顺序不影响编号），两阶段一对一匹配（原地 ≤0.01 mm → 迁移 ≤25 mm 且直径不符加罚 5 mm），输出 `matched/added/removed/resized/moved/ambiguous`、`affectedHoleIds`、`affectedDimensions`（`D:H1`/`POS:H1`/`HOLE:H2`）、交付物状态 `stale`（附 `staleReasons`）与 `fresh`、中文 `reviewItems` 清单、`gates` 恒 `{autoRegenerate:false, autoApprove:false}`。圆柱面按面片法向判凹凸：法向取 `Face.GetTessNorms`（SW2025 上表现为**属性**、返回 tuple，不能加括号调用），顶点取 `GetTessTriangles(False)`（模型单位 mm；传 True 返回米且只有 0.1 mm 粒度，方向会被量化噪声吃掉），每三角形 **9 个浮点、不含法向**；法向与径向点积均值实测孔面 ≈ −1.0、外凸圆角面 ≈ +1.0，故 ≤ −0.5 判内凹、≥ +0.5 判外凸、中间算未知。外凸（圆角/圆柱凸台）不当孔，凹凸未知按孔计入并记 warning。
- 新增 `scripts/regression_change_impact.py`：**53 项 PASS**（无变化、Ø8→Ø10 保号、孔位移 5 mm、加孔/删孔、面顺序不影响编号、近邻歧义、通配依赖、纯位姿变化、门禁恒 False、圆角不冒充孔、凹凸未知提示；末 18 项为 rebuild-facts 桥接与孔轴向分桶用例）。
- 新增 `change_impact.from_rebuild_facts()`（提交 `36c5289`）：把 `final_rebuild` 的 facts（`sw-forge.rebuild-facts.v1`，由 `sw_rebuild.extract_facts` 产出）映射成本模块认的几何事实——`surfaceType→kind`、`params.radiusMm→radius_mm`、`centerMm→center_mm`、`areaMm2→area_mm2`、`faceId→id`，面积按面求和补 `surface_area_mm2`、`boundsMm→bbox`，`concave` 由采集侧以 `{faceId: bool}` 传入。**接线进 `final_rebuild` verify 前有三条缺口**（孔轴向、孔心口径、`concave`），前两条见下一条已补；`concave` 仍无生产来源；另 `extract_facts` 默认 `max_faces=600` 会先挡住高面数件。价值证据：现有 verify 的 `_compare_radii` 是"排序半径列表比对"，同一对样本里孔平移 12 mm 它回 `ok:true`，桥接后 holeId 口径回 `POS:H1`。
- `change_impact.from_rebuild_facts()` 补两项缺口（本轮改动）：①**孔轴向分桶**——新增 `cylinder_axis_key(params)` 按 `params.axis` 归 `x`/`y`/`z`/`oblique`，`only_axis` 参数只保留该轴圆柱面（其余轴向孔不污染本次判定，跳过数写进 `warnings`），多向孔件不传 `only_axis` 时明确报「须按轴分组各调一次」，斜孔归 `oblique` 且不参与轴判定、非法值抛 `ValueError`；②**孔心口径**——圆柱面优先用 `params.originMm`（轴线点，沉孔/缺口孔仍落在孔轴上），读不到才回退面箱中心并记 warning。回归 53 项全过。仍留缺口：`concave` 无生产来源、`extract_facts` 默认 600 面上限。
- 夹具 `scripts/regression_deep_fingerprint.py` 增 `--impact`（每案附 T36 复核包，不参与 pass 判定）与 `--probe-t59`（重建打断缓存边后验证兜底重取）；`deep_snapshot` 面事实增 `concave`。
- 实机（SW2025 SP5.0）：`--probe-t59` 通过（持久引用 455 字节、回取 `err=0` 且可选中，`directionEdgeSource=persist`）；`--impact` 全量 **10/10 PASS、每例 `attempts=1`**，复核包逐案对得上：C02 圆角两个外凸圆柱面被正确跳过（不再误报孔）、C04 加孔 → `H2`、C05 线性阵列 → `H2/H3`、C06 镜像 → `H2`、C08 抑制与 C09 删除 → `H1` 移除、C10 移体 25 mm → `POS:H1`；`contract.py --check` OK（105 工具 / 145 op 不变，本轮不加 op）。

## [未发布] 2026-12-29（T13：深度指纹实机夹具 `regression_deep_fingerprint.py`）
- 新增 `scripts/regression_deep_fingerprint.py`（原名带 `war/战争` 字样，已按项目命名纪律改为 `deep_fingerprint`）（零生产改动，只跑夹具）：进程内直连 COM、用与宿主同一张 op 表直调 handler，`deep_snapshot(doc)` = 质量属性（V/S）+ 实体包围盒 + 每面 kind/radius/area/box 中心 + 每边曲线参数/长度/端点，喂 `geom_fingerprint.build_fingerprint` 得 `shapeHash`/`topologyHash`/`metricsHash`/`poseHash`；位姿口径 = 实体包围盒中心 + 全局三轴，故刚体位移只动 `poseHash`。
- 10 个代表写操作 opt-in 深度指纹：`build`/`feat_fillet`/`feat_chamfer`/`feat_hole`/`feat_pattern`/`feat_mirror`/`feat_edit`/`feat_suppress`/`feat_delete`/`feat_move_body`；断言层 `diff_fingerprints` + `match_entities` + 12 个 `check_*`。
- 重试纪律：仅当失败码 ∈ `{SELECT_FAILED}` 且实测体积与快照前一致（写前失败、件上零改动）才重发，最多 3 次；几何一变一律不重试，`attempts/failedCodes` 入报告。
- 实机（SW2025 SP5.0，2026-12-29）：**10/10 PASS**，每例 `attempts=1`；同轮 shallow 11–61 ms / deep 0.03–28 s（中位约 4 s），默认 `geom_assert` 轻量快照与生产 `sw_op`/MCP 未改；`contract.py --check` OK（105 工具 / 145 op）。派生缺陷另立 T59（`feat_pattern` 方向边 `Select2` 偶发 `SELECT_FAILED`）。

## [未发布] 2026-12-29（装配域动画工具化：`sw_forge_motion` + motion `set_config` + 旋转马达实机修复）
- 新增 `packages/core/lib/tools/motion.js`（`makeMotionTools`，在 `packages/core/index.js` 与装配工具并列注册，暂归 core 装配域、不单开 motion 包）：JS 工具 `sw_forge_motion` 覆盖 `list/create/set_config/rotary_motor/linear_motor/calculate/results/validate/play/stop/export_avi`，文本回包显示时长/帧率/播放模式/马达数/结果是否过期。
- `ops_motion.py` 新增 `set_config`（时长 `duration`/`duration_seconds`、帧率 `frame_rate`/`fps`、播放模式 `play_mode=normal|loop|reciprocate` 或 `loop:true|false`；写后回读校验，不一致报 `SET_CONFIG_FAILED`）；`_summary` 增 `playMode`/`playModeName`（枚举来自本机 `swconst.tlb`：1 Normal / 2 Loop / 3 Reciprocate）；`play` 增可选 `calculate:true` 与 `from_start:true`，重开文档后可先重算再 `SetTime(0)` 播放。
- 修复旋转马达实机问题：`_set_load_references` 优先 `VT_ARRAY|VT_DISPATCH` 并写后回读非空；`_create_motor` 增 `location_ref`，仅当提供 `relative_component` 时设 `RelativeComponent`；`_action_rotary_motor` 的方向/位置/承载面统一取转子自身圆柱面（`rotor_face`/`rotor_radius_mm` 默认最大圆柱），不再要求旧 `shaft_component`/`shaft_radius_mm`；本机 SW2025 `ConstantSpeedMotor` 按 rad/s 生效，`rpm` 换算 `rpm * pi / 30` 写入并回包 `speedRadPerSec`。
- 实机（SW2025 SP5.0，行星齿轮箱）：`运动算例 1` 经 `SetDuration(12)`、`SetFrameRate(30)`、`PlayMode=2` 配置后循环播放，跨过 12s 时间回卷；`contract.py --check` OK（105 工具 / 145 op）。`sw_forge_motion` 标 beta（线性马达/AVI 导出未全量验收）。

## [未发布] 2026-12-29（P0/T57/T11：save 受控免重建 + 装配保存前后状态对账/回滚）
- `save` 新增参数：`rebuild`（默认 true；`false`=受控免重建，跳过 `EditRebuild3`，原地用 `Save2(1)` 静默保存，与 `precheck=true` 不兼容）；`verify`（默认 true；装配体保存前后对账配合数/名称/类型/引用、角度配合 D1、组件位姿，变化报 `SAVE_STATE_CHANGED`，未写盘即中止并恢复内存，已写盘则回滚原文件并恢复内存）；`verify_interference` / `interference_tol_mm3`（默认关闭；附加干涉基线与复测，数量变化或总体积增加超过容差则失败回滚）。
- 新增 `packages/core/py/save_guard.py`：装配状态快照/比较/恢复与文件备份/回滚；`sw_document.save_in_place_no_rebuild` 负责受控免重建保存（只读/未命名/`NeedsRebuild2=True` 前置拦截，回读脏标记/文件大小）。`document.js` 的 `sw_forge_save` schema 与文字回包同步新参数、`状态校验通过` 摘要。
- 实机（SW2025 SP5.0，行星齿轮箱测试副本）：`rebuild:false` 保存成功（7 组件/17 配合/LimitAngle1=0°，保留 `guard` 摘要）；`verify_interference:true` 6° 与 0° 保存前后干涉基线一致通过（0° 2 处）；正常重建保存路径亦通过（当前副本未复现 75.83° 跳支路，失败分支由离线回归覆盖）；`golden-regression.ps1` 6 步 PASS、`contract.py --check` OK。
- 回归：新增 `scripts/regression_save_guard.py` 8 项 PASS（配合/角度/位姿/干涉差异、免重建 Save2(1)、重建后跳支路未写盘拦截并恢复、写盘后失败文件+内存回滚、save-as 新目标回滚）；`regression_save_precheck.py` 6 项 PASS。

## [未发布] 2026-12-28（V3 工程图 P0–P2 实机验收：_dwg_dim_collect 修复）
- `sw_drawing_anno._dwg_dim_collect` 恢复 P2 误删的 `view_cache: dict[str, Any] = {}` 初始化——实机 `drawing_dimensions list` 曾报 `NameError: name 'view_cache' is not defined`；修复后实机 5 个模型视图 16 条尺寸正常回读。
- 回归：`regression_t42_dim_text.py` 新增 `test_dwg_dim_collect_runs`（真实 `_dwg_dim_collect` 路径），13/13 PASS；`contract.py --check` OK（工具 103 / op 143 不变）。

## [未发布] 2026-12-28（V3 工程图 P1：重启 rebind 提示与选孔/超时收口）
- `doc_guard.py` 身份失配若含 `processId` 变化，报错明确提示“检测到 SolidWorks 进程 PID 已变化（常见于强杀/重启 SW 后重开目标）…加 `rebind_doc:true` 重发”，不再误导为外部独立进程改档；`forge_server.py` 的 `SW_INSTANCE_MISMATCH` retry hint 与 `document.js` 的 `rebind_doc` 参数描述同步补“SW 重启后重开同件”。
- 技能文档 `references/com-interfaces.md`、`references/troubleshooting.md` 补重启 PID 变化触发重绑说明；`references/drawing.md` 补 `drawing_pick` 同径孔 `radiusMm` 写法、`drawing_review` `budgetMs/partial`、导出失败 dirty 提示。
- 回归：`regression_binding_rebind_hint.py` 新增 PID 变化场景（含 `PID/重启/rebind_doc:true` 且不含“外部独立进程”）PASS；`regression_t42_dim_text.py` 11/11、`contract.py --check` OK。

## [未发布] 2026-12-28（V3 工程图 P0：文本覆写 PDF 安全归一 + 风险诊断）
- `drawing_dim_text.py` 新增 `normalize_override_text` / `override_text_replacements` / `pdf_text_field_risks`：`plan_dimension_text(text=...)` 整条覆写把字面 `Ø/Φ/⌀/∅`、`°` 与 `%%c/%%d` 转中文“直径/度”，并回传替换说明；`prefix/suffix` 的原生 `Ø` 不转，避免破坏自动尺寸符号。
- `sw_drawing_anno.py` 新增 `drawing_pdf_text_risks`（`sw_com` 重导出）：扫描各尺寸 `GetText(0/1/2)`，仅对高风险字段（`Ø9`、多行 Ø/°、`%%c/%%d`）报候选；`apply_dimension_text_to_dd` 回包增 `pdfSafeReplacements`。
- `tolerance_spec.py` 支持单孔公差带归一（`fitOnly`/单 `hole`/单 `fit`）查 GB/T 1800.2 转 `bilateral`，保留 `singleZone/requestedKind/gbEquivalent`；`ops_drawing.drawing_tolerance` 省略 `nominalMm` 时从尺寸当前值读取并回传 `equivalent`/`gb.singleZone`。
- 回归：`regression_t42_dim_text.py` 11/11、`regression_tolerance_t25.py` 7/7、`regression_p9_drawing_export.py` 5/5 PASS；`contract.py --check` OK。

## [未发布] 2026-12-28（T35：真机验收证据包生成器 evidence_pack）

- 新增 `scripts/evidence_pack.py`（纯离线，零 COM，无新 op）：读 run `jsonl` 出真机验收记录骨架（md + `sw-forge.acceptance-evidence.v1` JSON）。自动填 `session` 头（桥 pid / python / 契约版本 / op 数 / opDir）、`git rev-parse --short HEAD`、op 与失败统计（失败码直方图 + 失败明细，含 `msg` 摘要）、按 `journal_mark` 切分的轮次表、文档清单末态（`dirty`/`solids`）、`verify_delivery` 次数与末次 `ok`/`code`、证据索引。
- 证据索引对每个文档最后一次成功 `save`/`export` 的 `res.receipt.sha256` **重算盘上 sha256 比对**，出 `MATCH` / `SHA_MISMATCH`（save 后又被改）/ `FILE_MISSING`（导出件没落盘）/ `NO_RECEIPT_SHA` 四种判定，与 T32 新鲜度同源。
- 判断类字段（验收人、预期/实际、`task_status`/`acceptance_status`/`manual_review_required`、结论）一律留 `TODO`，脚本不猜；无 mark 时整段按一轮渲染，坏行跳过并计数。
- 新增 `docs/skills/sw-forge/references/acceptance-evidence.md`：把 `C:\Temp\sw-forge\docs\真机验收记录模板.md` 收进技能包（此前模板只在仓外、SKILL 无引用，分发即丢），补状态三口径、必留证据清单、脚本用法与常见错法；SKILL 决策路由与标准工作流第 5 步接线。
- 离线自检 `--check` 3 夹具 12 项 PASS（全成功 / 含失败+坏行+`SHA_MISMATCH`+`FILE_MISSING` / 渲染留 10 处以上 `TODO` 且三态口径齐）。
# 版本记录

## [未发布] 2026-12-28（T11：`regression_com_interfaces.py --live` 实机探针实装并闭环）

- `scripts/regression_com_interfaces.py` 的 `--live` 从「打印 LIVE_SKIPPED」改为真实探针：经桥 `dev_new`→`build`（Ø12 圆草图 + 拉伸 20）→`cosmetic_thread`（M12x1.75/GB/through）造出「装饰螺纹线1」，再以独立进程直连 COM 执行 `FeatureByName` → `Select2(False,0)` → `SelectionManager.GetSelectedObjectCount2(-1)` → `ClearSelection2`，并把顶层 `FirstFeature→GetNextFeature` 链一并枚举做对照；结束 `close save:false` + `doc_delete confirm:true` 断言无残留，前后各打一条 `journal_mark`。
- 实机结论（SW2025 SP5.0，build 33.5.0）：顶层链 20 项不含该注解特征；`FeatureByName` 取到 `CosmeticThread`；`Select2` 回 True，选择集 1 → 清空后 0。对照项 `feature_by_name_select2` 由「补探针」改判为**已覆盖**（静态统计 已覆盖 10 · 不适用 2 · 补探针 0），`com-interfaces.md` 表格与统计同步回填。
- 探针顺带落定一条新行为：动态派发下**无参方法在取属性时即已调用**（`GetTitle`/`FirstFeature`/`GetNextFeature`/`GetTypeName2`），补 `()` 会报 `-2147352573 找不到成员`；带参方法才需要调用。脚本用 `_com_get()` 只取值不调用规避。
- 未修待评估：`dev_close {doc, delete:true}` 对本次 `dev_new` 建出的件回「既不在草稿账本里也没开着」，收尾只能 `close` + `doc_delete`；dev 账本与实效文档不一致，建议单列观察项。

## [未发布] 2026-12-28（P10：交付门控 present/defer 状态机与回执 + doc_delete 永久删文档）

- `ops_delivery.py` 增 P10 交付门控：`delivery_audit` 新增 `action=status/present/defer`（不新增工具/op）。`status` 按目标文档/路径解析盘上文件并返回 `state=presented/deferred/ready/blocked`、当前修订 `sha256`、审计 verdict/blockers/warnings 与回执/defer 新鲜度；`present` 仅当审计 `verdict=pass/warn` 且无 blockers、目标文件存在且与审计 `lastVerify` 路径一致时写回执（绑定 path/revision/sha256/size/mtime/run/verdict/warnings，清同修订 defer）；`defer` 必填 `reason`、只对当前修订生效、不标记已交付，文件改动后自动失效；状态存日志目录 `delivery-gate.json`（`SW_FORGE_DELIVERY_GATE` 可覆盖），同修订重复 present 幂等、已交付同修订 defer 抛 `ALREADY_PRESENTED`、未过门禁抛 `DELIVERY_GATE_BLOCKED`、路径不符抛 `DELIVERY_PATH_MISMATCH`。`lib/tools/audit.js` 同步 actions/schema 与文字回包。
- `ops_document.py` 新增只有 op 的 `doc_delete`（beta，`doc_guard` 外但独立严格保护）：`confirm` 必须严格布尔 `true`；仅删 `.sldprt/.sldasm/.slddrw`；SW 在跑时先读打开列表，拒绝脏文档 `DOC_DIRTY`、未保存 `DOC_UNSAVED`、同名多开 `DOC_AMBIGUOUS`、仍打开且未传 `close:true` 的 `DOC_OPEN`；`close:true` 仅关闭已保存非脏件并回读确认已关（`discard=False`、清 `OWNED`）；删前探锁 `FILE_LOCKED` 并生成 sha256/size 回执，删后核对文件消失；SW 未运行可不连 COM 直接删已关闭文件；`dry_run` 仅预检。`sw_core._COM_BATCH_SKIP` 加入 `doc_delete`；`support_levels.py` 登记 `doc_delete` beta（0.2.7，实机打开关闭路径待验收）；`contract.py --sync` 同步 103 工具 / 143 op / 只有 op 40。
- 离线回归：新增 `scripts/regression_p10_delivery_cleanup.py` 覆盖门控 ready→present→修订过期→defer→新修订 present 清 defer/已交付拒绝 defer/路径不一致/无盘文件/无日志 blocked，以及 doc_delete 的 confirm/类型/锁/脏/仍打开/关闭后删/关闭回读仍开/未保存/重名标题/空参数；`regression_delivery_audit_scope.py`、`regression_delivery_audit_transient.py`、`regression_delivery_audit_diag.py`、`regression_verification_summary.py` 均 PASS。**实机验收：未验收**（`status/present/defer` 为离线门控，已由离线回归覆盖；`doc_delete` 关闭真实打开文档路径待 SW 窗口空档验收）。

## [0.2.6-beta.1] 2026-12-28（beta 预发布）
- 预发布打包：包含 `v0.2.5` 之后记录为 `[未发布]` 的改动；其中仍标注“未验收/未实机/待补验”的条目按 beta 口径先行提供，不视为正式版验收结论。正式版 `0.2.6` 待补验后发布。

## [未发布] 2026-12-28（T46：参考图量测/标定脚本 image_measure）

- 新增 `scripts/image_measure.py`（纯离线，Pillow，无 COM、无新 op）：`--span x1,y1,x2,y2 --span-mm <已知长度>` 两点标定得 px/mm；`--dist`、`--diameter`、`--pcd`、`--angle` 按像素坐标量距离/直径/分布圆/夹角；`--scan V:x,y0,y1` 或 `H:x0,y,x1` 在一条扫描线上按灰度阈值找暗像素段（量外径、壁厚、槽宽）；`--preview` 出标注 PNG、`--json` 出结果（`sw-forge.image-measure.v1`）。
- 缺标定时像素值照报、毫米为 null 并给 `NO_CALIBRATION`，不猜；标定点给不全/两点重合/扫描轴向非法一律 `BAD_REQUEST`（退出码 2）。
- 离线回归 `scripts/regression_image_measure.py` 15 项 PASS（合成图真值：200px=50mm、Ø80px=20mm、PCD120px=30mm、90°、扫描段、四类参数错误）。
- 新增 `--ink any|black`（默认 `any`）：`black` 下彩色像素按透明处理，既不认成暗线也不打断暗段，用于带红网格/彩色标注叠加层的参考图。
- 实图标定（2026-12-28，`work\reports\T46实图标定-2026-12-28.md`）：整页 `壳体_13届_B3i.jpg`（3200×1440）主视图以 73 标定得 **2.6966 px/mm**，106 反算 106.064（+0.06%）、117 反算 116.885（−0.10%），三路互证极差 0.16%；裁剪图 `main_grid.png` 得 5.3984 = 2.697×2（2 倍放大 crop），与整页自洽。实战记的 2.65 比实测低 1.76%、俯视图 2.708 高 0.42%，建议后续统一记 2.698。

## [未发布] 2026-12-28（T46：看图账本指标脚本——返工轮/体积偏差/失败可消解占比）

- 新增 `scripts/image_review_ledger.py`（纯离线，不连 SW，无新 op）：按目标文档把 run 日志的机读事实（op 数、失败与错误码、几何修改、删除、保存后几何、四视图次数、verify 次数）与手写案例账本（返工轮次、终态体积序列、参考偏差）合并，输出 JSON（`sw-forge.image-review-ledger.v1`）与 Markdown 汇总表；`--since YYYY-MM-DD` 可切基线，`--out`/`--json` 落盘。
- 口径：失败按「同 run 内同 op 同参数后续成功」判为**可消解**（入参/口径类，预检可拦），其余为未消解；四视图只认 ≥3 个不同视角的 `view`；账本项与建后新发现未逐条清点的一律留空，脚本不推算、不编造均值。
- 案例账本 `work\refs\看图账本-cases.json`（`sw-forge.image-review-cases.v1`）登记 5 例：3D18-H04 v1（基线）/v2/v3、壳体_v2/v3。
- 首轮实测：返工轮均值 0.8（账本组 0.75，v3 0 轮）；体积偏差绝对值均值 2.547%（v1 +3.07% → v2 +3.06% → v3 −1.51%）；失败可消解占比 69.8%（壳体_v2 64.7%、壳体_v3 75%）；漏看率不报（未清点、基线 n=1）。报告 `work\reports\T46看图账本-2026-12-28.md`。
- 离线回归 `scripts/regression_image_review_ledger.py` 12 项 PASS（临时 run 日志造样本，覆盖计数、错误码、可消解判定、四视图阈值、devPct 优先与参考体积推算、空案例不编均值、since 过滤）。
- `docs/skills/sw-forge/SKILL.md` 看图建模章补第 7 条：收尾用该脚本记账量效果，不靠印象。

## [未发布] 2026-12-28（T11：COM 双接口 / 底层差异静态对照脚本 + 结论回填）

- 新增 `scripts/regression_com_interfaces.py`：默认离线扫描 `packages/**/*.py`（97 个源文件），按 6 组 12 项既有接口差异假设逐条核对，逐条判「已覆盖 / 不适用 / 补探针 / 待实测」并给证据（文件:行）+ 可选 JSON 报告（`--out`，schema `sw-forge.com-interfaces-report.v1`）。组合类用法（如 A 取到对象后立刻 B）只认同窗口内同时出现，注释类事实可退一步按同文件旁注判，两种情况在 `reason` 里分开写。
- `--live` 模式明确打印 `LIVE_SKIPPED`（需要 SolidWorks 空闲窗口 + 临时零件/装配/截图），不静默假装跑过；本轮 SW 被出图任务占用，只跑静态。
- 静态结论：**已覆盖 9 · 不适用 2 · 补探针 1 · 待实测 0**。不适用两条是本仓不用 `FeatureExtrusion2`（走 `InsertProtrusion*`）与不用 `IMathTransform.ComposeTransform`（走 `spatial.Frame`/`SetTransform`）。唯一补探针是「`FeatureByName` 取到对象后立刻 `Select2`」：本仓只有取对象与分别选面/边，没有该组合，注解类特征（装饰螺纹线在「注解」文件夹）若需选中要补此路径。
- 结论回填 `docs/skills/sw-forge/references/com-interfaces.md` 末尾「T11 双接口 / 底层差异静态对照」表；报告落在 `work/logs/com_interfaces_report.json`。未改 `sw_com` 默认动态派发路线、未引入 makepy 早绑定路线、未新增工具/op。

## [未发布] 2026-12-28（T32：交付审计接上文件级本轮新鲜度 artifactsBaseline，补日志盲区）

- `ops_delivery.py`：新增 `import artifact_ledger`、`_artifacts_baseline()`、`_artifacts_expected()`、`_apply_artifacts_gate()`；`delivery_audit` 的 `audit`/`affected` 新增可选 `artifactsBaseline`（`artifact_ledger.snapshot()` 原样回包）/`artifactsBaselinePath`（基线 JSON 路径）/`expectedArtifacts`（期望交付物路径或 `{path,kind}` 列表）。**不传基线时回包与旧版逐字段一致**。
- 传基线时：按基线 `roots`/`extensions`/`limit` 重扫一次目录 → `artifact_ledger.diff_artifacts` → 回包新增 `artifacts`（`verdict`/`baselineState`/`currentComplete`/`counts`/`blockers`/`warnings`/`items`）并追加 `artifacts_freshness` 检查项。门禁：旧文件复用或内容未变（`producedThisRun=false`）→ `ARTIFACT_STALE` 进 blockers、`verdict=fail`；期望交付物不在当前快照 → `ARTIFACT_MISSING` 阻断；只能判 `null`（无基线/旧 schema/基线不完整/截断/哈希未完成/未被基线 roots 覆盖）→ `ARTIFACT_FRESHNESS_UNKNOWN` 告警、`verdict` 至少 `warn`；全部 `true` 才 `pass`。未给 `expectedArtifacts` 只回 `NO_EXPECTED_ARTIFACTS` 提醒，不阻断。
- 基线非法（非 dict、路径不存在、读失败、`expectedArtifacts` 非数组）一律 `BAD_REQUEST`，不静默降级成“没传基线”；账本抛错时回 `ARTIFACT_LEDGER_ERROR` 并置 `verdict=fail`。
- 与 T33 协同：`summary=true` 时 `artifacts_freshness` 作为可选检查进聚合，阻断项同样让 `completion_allowed=false`。
- 回归：新增 `scripts/regression_delivery_audit_artifacts.py` 7 项（不传基线字段不变 / 旧文件 `ARTIFACT_STALE` + 缺失 `ARTIFACT_MISSING` 阻断 / 新增与改内容 pass / 不完整基线 warn 不阻断 / 路径基线 + 无期望只提醒 / 非法基线 `BAD_REQUEST` / `summary` 能看到该行且 `completion_allowed=false`）全 PASS。

## [未发布] 2026-12-28（T33：交付门禁统一汇总接进 verify_delivery / delivery_audit，缺证据不再被顶层 pass 掩盖）

- `verification_summary.py` 新增 `adapt_result_rows(rows, source, required=True)`：把 op 自带 `checks`（`id/ok/status/detail`）映射成聚合器检查项——`ok` 缺失或状态属 `missing/stale/retired/empty/unknown/blocked/not_verified/unverified/skipped` → `blocked`（`CHECK_EVIDENCE_MISSING`）；`status=warn` → `warn` + `manual_review_required`（`CHECK_WARNING`）；`ok=false` 或 `fail` → `fail`（`CHECK_FAILED`）；其余 `pass`；非 list → `INVALID_CHECKS`、元素非 dict → `INVALID_CHECK`。新增 `_SOFT_MISSING={missing,stale}`：**可选**检查（`required=False`）缺证据时降级为 `warn` + 人工确认，不阻断。
- `ops_delivery.py`：新增 `import verification_summary as _vsum`、`_SUMMARY_ADAPTERS`、`_attach_summary()`、`_maybe_summary()`。`verify_delivery` 与 `delivery_audit` 新增 `summary` 入参（默认 false；不传则回包与旧版逐字段一致）。`summary=true` 时回包附 `summary`（`schema=sw-forge.verification-summary.v1`，含 `status`/`counts`/`blockers`/`warnings`/`manual_review_required`/**`completion_allowed`**）。
- 聚合口径：顶层自判（`verdict`）经 `adapt_verify_delivery` / `adapt_delivery_audit` 作**必需**检查，逐条 `checks` 作**可选**检查——顶层 `pass` 但存在失败/缺证据的检查项时，`summary.status` 不会回 `pass`，`completion_allowed=false`，避免“顶层 ok 掩盖子项失败”；`ok`/`verdict` 语义与取值完全未改。
- 实测（本机真实录制日志，无 SW）：`delivery_audit({"action":"audit"})` → `verdict=warn`、6 checks、无 `summary`；加 `summary:true` → `summary.status=warn`、`completion_allowed=false`、`manual_review_required=true`、7 项（5 pass + 2 warn，`fresh_export`/`CHECK_EVIDENCE_MISSING`），顶层 `ok=true`/`verdict=warn` 未变。`verify_delivery` 侧用构造回执验通 `_maybe_summary`（`summary.status=pass`、`completion_allowed=true`、内部键 `_summarySource` 不落盘）。
- 回归：`scripts/regression_verification_summary.py` 新增 `test_adapt_result_rows_mapping`、`test_ops_summary_wiring`（默认不新增字段 / warn 不外溢成 pass / 顶层 fail 压过可选 warn / `empty` → `blocked`+`DELIVERY_AUDIT_EMPTY` / `verify_delivery` 回执路径），共 12 项全 PASS。`scripts/contract.py --check` 通过（加参数不改工具/op 计数）。

## [未发布] 2026-12-28（壳体_v2 实战优化：material 静默失败透传 + 默认材料库解析 + plane 偏移自检）
- `sw_read` 新增 `find_material_databases()` / `resolve_material_db_path()` / `find_material_across_databases()`：按 SLDWORKS.exe 所在目录扫 `lang/*/sldmaterials/*.sldmat` 及 `%ProgramData%/SOLIDWORKS/*/Custom Materials`（英文默认库排最前），把默认相对库名 `solidworks materials.sldmat` 解析成真实路径（也接受不带 `.sldmat` 的库名，如 `SolidWorks DIN Materials`）；跨库候选带来源库名（现场 HT150 不在默认英文库，DIN 库命中的是 `0.6015 (EN-GJL-150)`）。
- `sw_read.set_material` 回包新增 `applied`/`alreadySet`/`databasePath`；静默失败时解析默认/指定库并回 `nameInDb`/`suggestions`/`otherDatabaseSuggestions`/`availableDatabases`。
- `ops_props.material`：`applied`/`alreadySet` 都为 false 时不再返回成功，按库内是否存在抛 `MATERIAL_NOT_IN_DB` / `MATERIAL_NOT_APPLIED`，错误 `data` 保留完整诊断与候选；`ops_props.materials` 自动解析默认库、列出 `availableDatabases`，目标不在当前库时给 `otherDatabaseSuggestions`。
- `sw_datum` 新增 `plane_offset_problem()`；`ref_plane` 建偏移面后比对基点/新点沿基面法向位移与请求距离（容差 max(0.05mm, 0.1%)），不符就 `rollback` 删除新面并抛 `REF_PLANE_OFFSET_MISMATCH`（`data` 带 expected/actual/delta/原点/法向），提示改用 `parallel_to`+`through_mm`。
- 离线回归：新增 `scripts/regression_material_plane_guards.py` 5 组（静默失败抛错/实际生效与已设置/安装目录自动解析与跨库候选/plane 纯函数/ref_plane 不符回滚）PASS；未改工具/op 数量。**实机验收：通过（2026-12-28，SW2025 SP5.0，测试件 `测试_优化验证_01.SLDPRT` 关后 discard+delete）**——①`plane on=top distance_mm=15` 回读 `axes.origin_mm=[0,15,0]`、`n=[0,1,0]`，偏移自检未误报；②`material HT150` 明确回 `ok:false / MATERIAL_NOT_IN_DB`（不再静默成功），错误带 DIN 库跨库候选 `0.6015 (EN-GJL-150)`；③`materials database="SolidWorks DIN Materials"` 不带扩展名也能解析到真实 `.sldmat` 并给出候选；④`material name="0.6015 (EN-GJL-150)" database="SolidWorks DIN Materials"` 生效：`changed=true/applied=true/after="0.6015 (EN-GJL-150)"`；⑤`hole_wizard` 旧别名 `face_normal_mm` 被接受并在 `notes` 提示标准写法，标准 `face_normal` 打 M4 通孔实测体积 -318.086mm³、解析 318.086mm³、ratio=1.0。`feat_fillet` 长度筛选见 `packages/feature/CHANGELOG.md`。

## [未发布] 2026-12-28（T52：草图失败路径统一收尾，非 SwError 异常不再残留半成品、不再卡草图编辑态）

- `sw_sketch`：新增 `_attach_exc_diag(exc, diag)` 与 `_fail_sketch_stage(doc, sm, sketch_io_key, sketch_name, what, exc, code=None, message=None)`。收尾顺序固定：容错 `InsertSketch(True)` 退草图 → `_rollback_sketch_if_ours` 只删本次自己的草图 → `SwError` 原样复用、其余包成 `SKETCH_STEP_FAILED`；`{failedStage, cleanup}` 挂到异常 `.data`，`sw_feature.build` 会把它搬进失败回包 `errorData`。
- `sketch()` 六处阶段收尾（`project_entities`/`draw_entities`/`sketch_rotate`/`constraints`/`dimensions`/`pattern`）由 `except SwError` 改为 `except Exception` 并转交助手；`sketch_on_face()` 三处遗留盲删（`rollback(doc, leftover)`，画实体/约束/尺寸失败）同样转交助手——T51 的静态检查只拦了 `rollback(doc, [str(_value(junk, "Name"))])` 一种写法，故此前漏网。
- 入参校验：`_resolve_constraint_segment` 对 `None`、布尔、dict 缺 `index`、index/seg 非整数、非 dict 非数字一律 `BAD_REQUEST`（提示段级引用写在 a/b，不是 segments）；`_apply_sketch_constraints` 补“缺 `a` → `BAD_REQUEST`”；`_sketch_pattern` 的 `skip`/`count_x`/`count_y`/`count` 解析改 `BAD_REQUEST`，不再抛 `TypeError`/`ValueError`。
- 现场：`3D18-H04_v3` 副本上 `build` sketch 步传 `constraints:[{"type":"horizontal","segments":[99]}]`（段号写错字段、a 缺失）→ 旧版 `BUILD_FAILED：TypeError: int() argument must be ...`、`rollbackCheck` 42→43、`restored:false`，树里残留 `草图21`，同文档后续草图 op 全报 `COM_ERROR：草图没开始`。
- 回归：新增 `scripts/regression_sketch_cleanup_t52.py` **9 项**（引用解析四类坏输入、约束缺 a 提示、`_fail_sketch_stage` 对 TypeError 的归一化与清理、SwError 原样复用并挂诊断、自己的草图纸真删、源码无盲删且九处收尾齐全）；`regression_sketch_cleanup_t51.py` 静态断言同步放宽为“无盲删 + 守卫 2 处 + 收尾 10 处”**7 项** PASS；`regression_build_preflight_rollback.py` PASS；`contract.py --check` OK（103 工具 / 142 op 不变）。
- **实机验收：通过（2026-12-28，SW2025 SP5.0）**——v3 副本（树 25 项）：①坏段号 `segments:[99]` 与 ②缺 `a` 的 `vertical` 均回 `BAD_REQUEST`、`created:[]`、`rollbackCheck` `40→40 restored:true`、`errorData{failedStage:"constraints",cleanup.action:"deleted"}`、树仍 25；③紧接合法 sketch 一次成功（`草图19`、25→26），文档未卡草图编辑态；④`sketch_face` 坏段号/缺 a/越界下标三类 `BAD_REQUEST` 且只删自己的 `草图24/25/26`、树保持 26，随后合法 `sketch_face` 成功（`草图27`、26→27）；⑤画实体阶段失败时 `cleanup` 为 `skip/NAME_MISMATCH`，既有 `草图19` 未被误删。测试件 `dev_close delete:true` 丢弃。遗留：`segments[]` 仍是静默忽略的未知字段；`sketch_face` 成功回包仍无 `cleanup` 字段。

## [未发布] 2026-12-28（T51：草图失败清理不再盲删既有基准面）

- `sw_sketch`：新增 `_rollback_sketch_if_ours(doc, sketch_name, what=...)` 守卫，替换六处失败清理（投影失败、画实体失败、旋转失败、约束失败、尺寸失败、阵列失败）的盲删写法。删前两验：①特征名必须等于本次 `ActiveSketch` 名；②`GetTypeName2` 需含 profile/sketch/草图。任一不符、或类型读不到，一律跳过并返回 `skip/NAME_MISMATCH|NOT_SKETCH` 诊断，不再 `rollback`。
- 现场：`3D18-H04_v3` 副本上 `build` 的 sketch 步传坏参（`rectangle` 只给 `corner` 未给 `opposite`）时，草图还没进树，`Extension.GetLastFeatureAdded` 返回刚选中的基准面，旧清理把它当半成品草图删掉——`rollbackCheck` 43→42、`restored:false`、`doc_tree` 少一个基准面，两次复现。
- 回归：新增 `scripts/regression_sketch_cleanup_t51.py` 7 项（基准面名字不符跳过 / 名字撞上但类型非草图跳过 / 读不到类型跳过 / 自己的草图纸正常删 / 空名字与无特征不动作 / 源码不再含盲删写法），离线 ALL PASS；`regression_build_preflight_rollback.py`、`contract.py --check`（103 工具 / 142 op）仍 OK。
- **实机验收：通过（2026-12-28，SW2025 SP5.0）**——v3 副本（`测试_T51_验收_01.SLDPRT`）建 `基准面3`（顶层 25→26）后跑坏参 `build`（`rectangle` 仅给 `corner`）：`ok:false`/`BAD_REQUEST`/`created:[]`、`failedStep {index:1,op:"sketch"}`、`rollbackCheck` `41→41 restored:true`、`doc_tree` 仍 26 且 `基准面3` 仍在、无新增无删除（修复前同用例是 43→42 且基准面被删）；同一件合法草图仍能一次建成（`草图18`、`contour.closed=true`、26→27）；实体类型非法/尺寸下标越界两类坏参亦写前拒绝、零残留。测试件验收后 `dev_close delete:true` 丢弃。遗留：失败回包未透出 `cleanup` 诊断（`cleanup:null`）；越界段号抛未捕获 `TypeError` 的残留问题另立 T52。

## [未发布] 2026-12-28（T30：草图位姿口径修正 + 轮廓闭合写前阻断；T50：combine 连通性预检，`85e86d9`）
- `sw_sketch`：`sketch` 与 `sketch_face` 回包的 `spatialFrame` 改用 `spatial.frame_from_model_to_sketch`。`ModelToSketchTransform` 是模型→草图矩阵（前 9 数按列主序存 A，草图局部轴 = Aᵀ 的行，原点 = -Aᵀ·t），原先走按行主序读 u/v/n 的 `frame_from_transform`，导致旋转/斜置基准面上 `spatialFrame` 相对 `plane` 回读的 `axes` 呈 3×3 转置（`3D18-H04_v3` 基准面2 现场：u=[0,-1,0]/v=[0.7071,0,0.7071]/n=[-0.7071,0,0.7071] 被读成 u=[0,0.7071,-0.7071]/v=[-1,0,0]/n=[0,0.7071,0.7071]，`coords:"model"` 画 V 腹板被投歪、8 段轮廓开口）。
- `sw_sketch.sketch_outline_precheck(profile)`（新增）：读取已建草图特征的**原始端点**（米→mm，不经 `sketch_info` 的 3 位小数显示舍入），跳过构造线/中心线，整圆与首尾重合样条按闭合图元计，复用 `spatial.precheck_entities` 输出 `contour{closed,openEndpointCount,openEndpoints,segmentCount,...}`；读取失败只记"预检不可用"，不冒充已闭合/未闭合。
- `sw_feature.extrude`（含 `cut=true`，`build` 的拉伸/切除步走同一函数）：进 COM 前消费该预检，`contour.closed=false` 直接抛 `CONTOUR_NOT_CLOSED`（消息带断口数与前 8 个开放端点，`data` 带 `precheck/contour/outlinePrecheck`），不再落成 `FeatureExtrusion3`/`FeatureCut4` 的 `COM_NULL`；预检读取异常时降级放行，保持原有行为。**覆盖范围**：目前只有拉伸/切除接，`revolve`、`extrude_thin` 与扫掠/放样未接（开口轮廓在这几条路仍会落到 COM 层报错）。
- `ops_combine`：新增写前连通性预检 `_evaluate_connectivity`。用 early-bound `IModeler.CheckInterference(CoincidentInterference=false)` 判"正体积重叠"（pywin32 直接 CDispatch 调会报"非选择性的参数"，必须按 `{83A33D31-27C5-11CE-BFD4-00400513BB57}` 生成类型库包装），bbox 先做粗筛（分离即判无重叠、省一次 COM）。`add` 要求参与实体连成**一个**连通分量；`subtract`/`common` 要求每个工具体与主实体正体积重叠。不满足时零改动抛 `BODIES_NOT_INTERSECTING`，`data.connectivity` 给出分量清单、`missingOverlaps`、最小跨分量 bbox 间隙 `minCrossComponentBboxGapMm` 与 `closestCrossPair`；`IModeler` 不可用或个别实体对判不了（`unknownPairs`）时降级放行，成功回包保留 `connectivityPrecheck` 并在 `warning` 写明降级原因。**没有跳过开关**：预检每次必跑，"仅面接触/零体积重叠"的合法 `add` 会被拦下，这是待实机确认的口径。
- 回归：`scripts/regression_spatial_t30.py` 扩到 **15 项**（新增 `test_extrude_blocks_open_contour_before_com`）；新增 `scripts/regression_combine_preflight_t50.py` **3 项**（不连通/仅相切/正常重叠）。E 仓与 D 运行副本两侧均 ALL PASS，`contract.py --check` OK（103 工具 / 142 op 不变）。**实机验收：未验收**——待跑四个用例：45° 旋转面 `spatialFrame` 与 `axes` 一致、8 段开口轮廓 `CONTOUR_NOT_CLOSED` + 草图回滚、两圆柱 `flip_side=true` 反侧切除、`combine` 不相交拦截。

## [未发布] 2026-12-28（build 失败透传：不再把内层 ok:false 包成外层 ok:true）
- `ops_document.build`：`sw_feature.build` 返回 `ok:false`（步骤失败但已回滚）时转成 `sw_com.SwError`（保留 `CODE：说明`），由 `forge_server.run_op` 正常回外层 `ok:false` + `code/message`；完整失败报告（`failedStep`/`created`/`rolled_back`/`rollbackCheck`/`error` 等）挂在 `data` 返回。此前 handler 直接返回字典，外层无条件包成 `{"ok":true,"data":{...ok:false...}}`，导致建模失败被当成功。
- `recorder.record_op`：`build` 展开 step 行时读取 `data.rolled_back`，被原子回滚的特征不再记 `ok:true`（此前只按 `data.created` 里有无名字判断）。ForgeDock 的 step 动作因此能正确显示为回滚状态。
- 文档同步：`docs/skills/sw-forge/SKILL.md` 铁律 7、`NOTES-internals.md`、`TOOLS.md` 的 `build` 失败口径改为外层 `ok:false`；`sw_feature.build` 内部仍返回失败报告（供直接调用/离线回归）。JS 工具 `build.js` 收到顶层失败走 catch，回错误文本带 code。
- 回归：`scripts/regression_build_preflight_rollback.py` 增补 `ops_document.build` 抛 `SwError` + `exc.data` 保留报告、成功结果不改写、`recorder` 失败 build step 记 `ok:false` 三组离线断言。

## [未发布] 2026-12-28（T41：drawing 自动切幅/降比例重出）
- `drawing` op 新增 `autoSwitchPaper`（默认 false）：被 `layoutPolicy=block` 拦下时，按守卫建议先 `close_document(discard=True)` 清掉那张没存盘的脏图纸，再用 `paperSuggestion.key` 和/或 `scaleSuggestion.scale` 重出一次（最多一次），回包带 `autoSwitchPaper{from,to,reason,discarded}`；重出仍超限则照常回 `DRAWING_LAYOUT_OVERFLOW`，`data.autoSwitchPaper` 说明已试过。显式传 `layout` 坐标时该开关自动禁用。
- 判定本身仍是纯规则 `drawing_params.auto_switch_target`（没建议就不猜幅面）；`ops_document` 只负责关旧文档 + 重出。
- 回归：`scripts/regression_t45_drawing_params.py` 6/6 PASS（新增自动切幅目标用例）。**实机验收：通过**（2026-12-28：A3/1:1 被 `layoutPolicy=block` 拦下后 `autoSwitchPaper:true` 自动清掉未存盘的脏图纸（`discarded{closed:true,title:"Draw5 - 图纸1"}`）并按建议重出到 A2 成功落盘；首次实机暴露“幅面建议已声明 `fitsAtCurrentScale:true` 却仍跟比例建议多缩一档”的缺陷，已在 `drawing_params.auto_switch_target` 修为保留原比例（`7b0f6f7`），复验 A2 + `1:1` 正常）。

## [未发布] 2026-12-28（T42：缺标候选清单内核）
- 新增 `packages/core/py/drawing_missing_dims.py`（纯规则、无 COM）：`tokenize_texts` 从图面尺寸文字里抽裸数字/`Ø`/`R`/`M` 规格（`3×M8` 计 3 处），`missing_candidates` 把模型清单（`modelDims` 值+标记状态、`holesMm` 圆柱面按直径计数、`threads` 装饰螺纹规格计数）与图面已有值做容差差集（默认 0.1 mm），输出带 `priority/reason/suggest` 的候选；M8 螺纹孔壁（Ø8）不再重复报孔；`limit` 截断并给 `truncated`。
- `sw_com` 导出 `_model_cosmetic_threads`（原先只在 `sw_drawing` 内部用），供 `drawing_review` 读螺纹规格做差集；只读调用，不改任何标记状态。
- 回归：`scripts/regression_t42_missing_dims.py` 5/5 PASS（tokenize、孔/螺纹/模型尺寸候选、M8 孔壁去重、优先级排序、limit 截断、跳过驱动参数、`build_report` 接线与 WARN 不升 ERROR）。**实机验收：通过**（2026-12-28：真实件读到 `holesMm`（Ø20×16、Ø8×16、Ø50×18、Ø2×4、Ø42×6、Ø10×8）与模型尺寸清单，候选 12 条里混进基准面偏移/阵列周长/圆角 R 等驱动参数，降噪后 7 条（`f7b5f5d`）；跳过计数已透到 `checks.missingDims.skipped{reference:2,fillet:2,pattern:3}` + `skippedNote`（`f8ef0c3`）。孔候选含外圆柱凸台噪声，已在 `note` 里写明要人工筛）。

## [未发布] 2026-12-28（T45/T41：drawing 入参契约与布局写前阻断，纯离线改动）
- 新增 `packages/core/py/drawing_params.py`（纯规则、无 COM）：`VIEW_ALIASES` 把中英文视图名/大小写/前导 `*` 统一收敛到 `front/back/left/right/top/bottom/iso/dimetric/trimetric/current`；`normalize_views` 支持数组或中英文逗号分隔字符串、去空白去重，非法键一次性报出可用英文键与中文别名；`parse_layout_policy` 归一 `block/suggest/allow`（拼错直接报错，不静默退回照写）；`model_candidates`/`pick_existing` 生成并择优"文档名 → 候选绝对路径"（自动补 `.SLDPRT/.SLDASM`、按搜索目录拼接、展开环境变量）；`guard_verdict` 把 `drawing_layout_fit` 的 `needsAdjustment` 建议转成阻断令（建议算不出来时明确不阻断）。
- `drawing` op（`ops_document.py`）：`views` 改为先经 `drawing_params.normalize_views` 归一（现场传 `前视/上视/右视/等轴测` 曾直接 `BAD_REQUEST 不认识的视图`）；`model` 改为"已打开文档（按文件名/文档标题，忽略扩展名）→ 绝对路径与补扩展名 → `save` 目录/新增 `modelDirs`/工作区 `out|tests`/cwd 同名"依次解析，`NO_FILE` 回包列实际尝试过的候选，不再把文档名拼成 `packages/core/py/xxx` 这种误导路径；新增 `layoutPolicy`（默认 `block`）与 `allowLayoutOverflow` 简写。
- `sw_drawing.drawing_from_model` 新增 `layout_guard` 回调：在 `save_path` 落盘**之前**调用（建目录之前），返回 `{"blocked": true}` 时跳过 `os.makedirs` 与 `saver`，回包照常带 `layoutBlocked`、`saved=None`。`drawing` op 把该结果转成 `DRAWING_LAYOUT_OVERFLOW` 失败回包，`data` 带 `paperSuggestion`（如 A3→A2）/`scaleSuggestion`/`requiredContentMm`/`availableMm`/`layoutAdvice`/`hint`（含 `layoutPolicy:"suggest"`、`allowLayoutOverflow:true` 放行写法）。
- 比例：新增 `drawing_params.parse_scale`（数值 / `"1:2"` / `"2:1"` / `"1/2"` / 全角冒号斜杠，`None` 回落 1.0）与 `scale_ratio`（GB 常用比例优先、其余 `limit_denominator(1000)` 折整数比）。`sw_drawing.drawing_set_sheet_scale` 修 `SetScale` 入参：以前传 `(scale, scale)`，1:2 变成 `0.5,0.5`，PDF 标题栏比例格就显示 `0.5,0.5`；现在传 `(1,2)` 这类整数分子/分母，回包带 `numerator/denominator/label/requested`。`ops_document._parse_drawing_scale` 与 `drawing_title` 的 `scale` 共用同一解析，`drawing_title` 也支持比例字符串。
- 文档：`docs/skills/sw-forge/references/drawing.md` 写明视图中英文双写法、`model` 解析顺序、`layoutPolicy` 写前阻断语义与放行方式、被拦后图纸仍是脏文档需 `close({save:false})`。
- 回归：新增 `scripts/regression_t45_drawing_params.py` 5/5 PASS（视图别名/大小写/去重/非法键报错文本、策略归一、候选路径与择优、A3 超限阻断与 suggest/allow/正常布局/建议异常不阻断、比例解析与整数比）；既有 `scripts/regression_t41_layout_fit.py` 4/4 PASS；`contract.py --check` OK（103 工具 / 142 op 不变）。**实机验收：通过**（2026-12-28，`3D18-H04_v3` 的 tests 副本：`views:["前视","上视","右视","等轴测"]` 建出 4 视图、`sheetScale{1,2,label:"1:2"}`；导出的 PDF 首页文本含 `1:2`、不含 `0.5,0.5`；A3/1:1 `layoutPolicy=block` 回 `DRAWING_LAYOUT_OVERFLOW`（537.6×225.8 远超可用 400×277）且磁盘确认无文件，回包含 A2/1:2 建议）。

## [未发布] 2026-12-27（T44：extrude / build 拉伸终止条件补全 `up_to_next` / `up_to_face` / `up_to_body`，`0c95313` + `090e43b` + `b6b6006` + `8d67fd6`）
- 参数：`extrude` / `build extrude` 新增 `end`/`end_condition` 取值 `up_to_next`（成形到下一面，`swEndCondUpToNext=11`）、`up_to_face`（成形到面，`swEndCondUpToSurface=4`，兼容别名 `up_to_surface`）、`up_to_body`（成形到体，`swEndCondUpToBody=7`）。`up_to_face` 参考支持面点 `{point_mm/face_point_mm:[x,y,z], normal/face_normal:[nx,ny,nz]}`、基准面名或 `{plane:名}`；`up_to_body` 支持实体名字符串或 `{body/body_name}`、`{index/body_index}`（1 起）。`up_to_next` 支持 `both_ends:true` 双向（`Sd=False, T1=T2=11`）；`thin=true` 与 `up_to_*` 互斥写前拒绝。`build_spec.py` / `build.js` schema 同步。
- 写前预检：`up_to_next` 无实体、`up_to_face` 选不中面/参考面在拉伸反方向（面点带法向且与草图法向平行时按投影拦截）、`up_to_body` 找不到目标体/非法参考名，均零特征调用并报 `END_CONDITION_UNRESOLVED` 或 `BAD_REQUEST`；面点带法向且反向为 `END_CONDITION_UNRESOLVED：参考面不在拉伸方向前方`。
- 写后回读与回滚：回读 `IExtrudeFeatureData2.GetEndCondition` / `GetEndConditionReference`，成功回包新增 `bothEnds` / `endRef` / `endConditionReadback` / `endConditionVerified` / `endReferenceVerified` / `volume_mm3` 等；端条件不一致、`up_to_face`/`up_to_body` 参考回读为空或体积不可读时删除新特征并报 `END_CONDITION_VERIFY_FAILED`。
- COM 坑：`GetEndConditionReference` 读取 UpToSurface 面参考前必须先 `AccessSelections(doc, empty_dispatch())`，否则 `ReferenceType` 有值但返回实体为 `None`；读完 `ReleaseSelectionAccess()`。面参考在晚绑定对象上 `Name`/`GetTypeName2` 不可用，改读 `IEntity.GetType()`（面=2）和 `GetFaceId()`；实体参考可读 `Name`。
- 回归：新增 `scripts/regression_t44_up_to.py` 50 checks PASS（含回读必须 `AccessSelections`、字符串实体名）；D 运行副本 `regression_t44_up_to.py` 50 PASS、`regression_build_preflight_rollback.py` PASS、`golden-regression.ps1` 6 步全 PASS。实机 SW2025 SP5.0 无头/测试件 `测试_T44终止条件_01.SLDPRT`（已删除）验证：基体 32000 mm³；z=10 偏移面 20×20 向 -Z `up_to_next` → 36000（+4000，回读 11/0）；z=30 面 4×4 向 -Z `up_to_face` 面点 `[0,0,20]` → 37160（+160，回读 code 4、参考 `swType_2/faceId 0`）；2×2 从 z=40 到基准面3 z=30 → 37200（+40，参考 `RefPlane 基准面3`）；z=50 2×2 `up_to_next both_ends` 跨 z=40/z=60 两表面 → 41200→41280（+80，回读 11/11、实体 2→1）；`up_to_body` 按名 z=80→90 凸台-拉伸11 → 45320（+40，回读 code 7、目标实体可读），按序号 `index:2` z=75→80 → 45340（+20）；反向面预检、无下一面、非法实体名均零残留（体积保持 45340）；普通 `blind depth:2` → 45342（+2）。**未实机覆盖**：`cut` 的 `up_to_*` 路径、斜交面/跨实体参考、3D18-H04 角梁改用 `up_to_next` 的重建验证；本地 commit 未 push。

## [未发布] 2026-12-26（T32：delivery_audit 共享 run 并发误报隔离）
- 归属隔离：`recorder.record_op` 在 op 记录新增 `targetDocKey`（优先 `args.doc` 归一成 `name:<文件名小写>`，失败行也保留；无 `args.doc` 的失败行尽力回读活动文档记入 `targetDoc` 兜底），`targetDocRef` 保留原始引用；成功行不再只靠操作后 `doc` 快照归因。
- 审计隔离：`delivery_audit`（audit/affected）新增可选 `doc`（标题/路径/裸文件名）；`_audit` 先解析目标文档键（显式 doc → 最近成功 verify_delivery → 最近成功 save → 单文档回退），把 `ops` 切成目标文档与 external/unattributed；`last_geom/save/export/inspect/view/verify`、`failed_ops`、`diag_tint`、`verify_anchor` 全部只在目标文档切片上计算，其他文档失败只进 `scope.excludedFailedOps`，无归属失败只计数不扣本件；显式 doc 在本 run 无记录时阻断 `AUDIT_SCOPE_NOT_FOUND`。`_diag_row_key` 改用同一 `_row_doc_key`（`targetDocKey` → `args.doc` → `targetDoc` → `doc.path/title`），裸文件名与全路径同键，自身失败后同名 op 重试成功可正确消解。
- 环境占用分流：`SW_BUSY`/`SW_COM_BUSY`/`COM_BUSY`/`BUSY` 归 `environmentBusyOps`，不计入 `FAILED_OPS_PRESENT`/`FAILED_OP_AFTER_GEOMETRY`；最近看图尝试被占用阻断时 `fresh_view` 标 `status=blocked` 并告警 `EVIDENCE_VIEW_BLOCKED`（不谎称 fresh，也不冒充几何失败），其他环境占用未覆盖时单独告警 `ENVIRONMENT_BUSY`。真实目标文档失败仍按原规则阻断/告警。
- 回归：新增 `scripts/regression_delivery_audit_scope.py` 6/6 PASS（跨文档/无归属隔离、targetDocKey 重试消解、他件真实失败单独审计仍检出、diag_tint 按文档隔离、scope 未命中阻断、录制失败行归属/args.doc 优先）；既有 `regression_delivery_audit_transient.py` 4/4、`regression_delivery_audit_diag.py` 3/3、`regression_verify_receipt_recent_runs.py` 8/8、`regression_verify_surface.py`、`regression_verification_summary.py` 10/10 全部 PASS；`contract.py --check` OK（103 工具 / 142 op 不变）。真实共享 run `20261226-170506-39972` 离线重放：按 `锥形玻璃壶_v1.SLDPRT` 审计 verdict=warn、blockers=[]，`drawing_dimension` 两条失败进外部/无归属，本件 `feat_fillet`(52→68)/`save`(53→58) 已消解，`view SW_BUSY` 降级 `EVIDENCE_VIEW_BLOCKED`，仅保留真实缺证据的 `EVIDENCE_EXPORT_STALE`。**实机验收：未验收**（`delivery_audit` 纯离线，待运行副本同步/reload 后经桥复核）。

## [未发布] 2026-12-26（P9：工程图视图清单、SVG 与钣金展平 DXF 的公共 COM 支撑）
- `sw_drawing.drawing_views()` 补每视图清单字段：`positionMm`（3 维 mm，`centerMm` 保留前两维兼容）、`scaleRatio`/`useSheetScale`/`orientation` 与 `annotationCount`（`IView.GetAnnotationCount()`，缺接口时退回 `GetAnnotations` 长度）；`drawing_review` 顶层 `views` 与 `checks.viewList` 逐项输出，兼容旧字段与旧报告结构。
- 离线回归 `scripts/regression_p9_drawing_export.py` 5/5 PASS（含假 IView 字段、review 报告清单、DXF→SVG、dwg_export SVG、钣金 flatten 导出）；实机验收待 SolidWorks 空闲补验，本地 commit 未 push。

## [未发布] 2026-12-26（T34：失败回包结构化恢复建议）
- `forge_server.run_op` 三个失败出口（`UNKNOWN_OP` 早退、`POLICY_BLOCKED` 只读闸早退、`SwError`/`PY_ERROR` 主异常）统一经 `_attach_recovery` 补 `recovery` 字段，内容由 `recovery_policy.decide` 产出：`schema_version/error_kind/decision/retryable/max_retries/reasons`，能力缺口时附 `capability_gap`。**只给建议，不自动重试/换路/重规划**；成功回包、已带 `recovery` 的回包原样不动，策略内部异常一律吞掉只记 stderr，绝不改 `code`/`message`/`data`/`retryable` 既有语义。`SW_FORGE_RECOVERY_HINTS=0` 整体关闭（默认开）。
- `recovery_policy` 码表补齐保存/文档类：`SAVE_PRECHECK_FAILED`/`EMPTY_OUTPUT`/`REBUILD_FAILED`/`REBUILD_PENDING`/`FEATURE_ERRORS`/`VERIFICATION_UNAVAILABLE`/`NO_VALID_SOLID` 归 `verification_failed → replan`（改完再存，不是致命失败）；`DOC_REQUIRED`/`DOC_AMBIGUOUS`/`DOC_NOT_OPEN`/`DOC_TARGET_REQUIRED` 与 `FILE_EXISTS`/`FILE_LOCKED` 归 `invalid_argument → replan`（补 doc / 换路径）。`UNKNOWN_OP` 等能力码额外把 op 名作为 `capability_gap.missing` 回报。
- 离线回归：新增 `scripts/regression_recovery_wiring.py` 9/9 PASS（成功回包不动、6 类码映射、`capability_gap.missing`、`attempts` 透传与重试耗尽、已有 `recovery` 保留、开关关闭、策略/等级查表抛异常时静默、`run_op` 四条真实路径 UNKNOWN_OP / SwError+data / PY_ERROR / READ_ONLY 拦截 + 写 op 不派发）；`scripts/regression_recovery_policy.py` 10/10 PASS（新增保存族 replan 断言）。文档同步 `references/troubleshooting.md`“结果判读与错误恢复”。**实机验收：不需要**（纯回包字段，不碰 COM/建模路径）；D 运行副本未同步。

## [未发布] 2026-12-26（P7：STEP/IGES 可编辑导入 + 网格修复）
- 新增 `import_step` op（mesh 包）与 JS 工具 `sw_import_step`：按已验证的 STEP/IGES 导入流程口径，经 `GetImportFileData + LoadFile4` 将 STEP/STP/IGS/IGES 导入为可编辑零件并另存 `.sldprt`。`sw_document.import_foreign_document(..., editable=True)` 临时关闭 `swMultiCAD_Enable3DInterconnect(691)`、设 `swImportMultBodyAsPartData(220)=True`、`swImportNeutralAssemblyStructureMapping(579)=2` 且 `IImportStepData.MapConfigurationData=False`，`finally` 恢复偏好；旧 `cad_to_mesh` 路径默认 `editable=False` 行为不变。
- `import_step` 校验导入结果为零件且 `solidBodies>0`（支持 `expectSolids`，不符报 `CAD_IMPORT_COUNT_MISMATCH` 且不保存），保存后核对文档路径并返回 `bodyCount/solidBodies/surfaceBodies/bodyNames/featureCount/features/geometry_snapshot` 与 bytes/sha256 回执；默认关闭临时文档（保存失败按 `discard=True` 关闭，成功后常规关闭失败会强制关闭已落盘文档并告警），`keepOpen=true` 保留继续建模。目标 `.sldprt` 已存在默认 `FILE_EXISTS`，`overwrite=true` 才覆盖。
- 新增 `mesh_repair` op（mesh 包）与 JS 工具 `sw_mesh_repair`，内核 `packages/core/py/mesh_repair.py`：按 `weldTolMm` 焊接顶点；删退化/零面积面和重复三角面；按共享边统一法线朝向，闭合壳有向体积朝外，嵌套奇层内腔壳反向（中空件体积保持外壳减内腔）；`fillHoles` 按最大边界边数补洞（3 边直接补面、≥4 边中心扇形）；`targetFacets` 流形内部边折叠减面（link condition + 法线不翻转检查；目标不可达如实 `decimateTargetReached:false` 并告警）。输出 `.stl`/`.3mf` 并写后回读校验面数/包围盒（不一致报 `EXPORT_VERIFY_FAILED`）；回包 `before`/`after` 按 `mesh_geom.part_stats` 口径给 facets/points/watertight/boundaryEdges/nonManifoldEdges/shells/genus/volumeMm3/surfaceAreaMm2/bbox，`changes` 与逐组件 `components[]` 列变更。
- 文档/契约同步：`TOOLS.md`、`docs/skills/sw-forge/SKILL.md`、`references/reverse.md`（新增 mesh_repair 口径与典型用法）、`support_levels.py`（4 个新入口 beta）、`contract.json` 重同步为 103 工具 / 142 op；`packages/core/README.md` 网格包工具数改 12。
- 离线回归 `scripts/regression_mesh_p7.py` 8/8 PASS（立方体去重/翻转/4 边补洞、全反向法线、嵌套内腔 9000→7000、`fillHoles` 超限跳过、528→100 球减面水密、op STL/3MF 写后回读与错误码、可编辑导入偏好开关与 finally 恢复、mock `import_step` 实体校验/`expectSolids` 不符中止/`keepOpen`/错误码）；`py_compile`、`node --check`、`scripts/check-syntax.mjs` 155/155 通过。**实机验收：未验收**（SolidWorks STEP/IGES 可编辑导入的真实偏好切换、实体/特征回读与保存，以及真实打印切片器复核待 SW/打印机空闲补验；本地 commit 未 push，D 运行副本未同步）。

## [未发布] 2026-12-26（P2/P3：build 草图名预检、绑定失配提示、view/verify 耗时与快速复用）
- `build` 显式草图名写前预检：`extrude/cut/revolve/loft` 的 `sketch`/`profiles` 与 `sweep` 的 `profile`/`path` 在写入前核对；首步前缺名直接回 `SKETCH_NOT_FOUND`（`precheck:true`/`modelUntouched:true`、`availableSketches`、`suggestedSketches`、最接近名称提示），不再先写后回滚；同一批前面有 sketch 步时用 SW 实际生成名在下一步前核对；省略 `sketch` 仍取最新草图。`extrude`/`_pick_profile` 的直接缺名错误同步带候选与省略提示。
- `doc_guard` 的 `SW_INSTANCE_MISMATCH` 文案明确：独立进程 `sw_com.rollback`/`sw_com.save` 改文档会使 `update_stamp` 变化；确认目标无误后加 `rebind_doc:true` 重发并自动刷新绑定。排障/COM 文档同步。
- 性能观测：`view` 回包新增 `timing` 分阶段耗时（`resolveMs`/`geometryMs`/`gateMs`/`prepMs`/`shotMs`/`restoreMs`/`geometryDiagMs`/`dirtyCheckMs`/`totalMs`，`timing.look` 含逐视角 `captureMs`/`cellMs`、`composeMs`/`shadowMs`）；`verify_delivery` 回执新增 `timing`（`focusMs`/`statHashMs`/`receiptLookupMs`/`memoryDiagMs`/`snapshotBeforeMs`/`closeMs`/`openMs`/`snapshotAfterMs`/`compareMs`/`afterDiagMs`/`restoreMs`/`persistMs`/`totalMs`）。
- opt-in 快速校验：`verify_delivery` 新增 `reuse_reopen_if_unchanged`（默认 false，不改默认验证结论）；`reopen:true` 且同路径 sha256/size/mtime 与上次成功 reopen 回执一致时跳过重开，回 `reopenSkipped:true`/`reopenReuse`/`reopen_reused` 检查；哈希变化或旧回执不可复用自动退回完整重开并记 `reopenReuseMiss`。
- 离线回归：`regression_build_preflight_rollback.py` 补 3 例；新增 `regression_binding_rebind_hint.py`、`regression_verify_timing_reuse.py` 均 PASS；既有 verify/view/diag 回归 PASS。**未实机验收**：SolidWorks 实机 build 缺名预检、view/verify timing 与同哈希复用待 SW 空闲补验；本地 commit 未 push，D 运行副本未同步。
## [未发布] 2026-12-26（P6：inspect 异型孔巡检）
- `sw_read.hole_features(doc)` 接入 `inspect`：按特征树读取 `HoleWzd` 的 `IWizardHoleFeatureData2`，返回 `holes[]`（`name/type/size/standard/diameterMm/depthMm/threadDepthMm/threadDiameterMm/counterbore/countersink/positions/positionCount/positionSpace/sketch/suppressed` 等），顶层新增 `holeCount` / `holePositionCount`；单孔定义读取失败按条目降级 `error`，不拖垮整份回包。
- 孔位优先取 `GetSketchPoints()` 并用链接孔位草图的 `ModelToSketchTransform` 反算回模型 mm（与 `sw_datum._sketch_to_model` 同一行向量布局）；无变换时明确标 `positionSpace:"sketch-local"`。只读，不新增工具/op/创建入口，保留 `hole_wizard` 创建链。
- `sw_forge_mass_properties` 新增可选参数 `holes`（默认 true，`holes:false` 跳过且不回 `holes` 字段）；摘要输出孔型/规格/深度/螺纹深/沉孔/孔位。MCP `sw_measure` 描述同步。
- 离线回归 `scripts/regression_inspect_holes_p6.py` 8/8 PASS（变换往返、三类孔参数与孔位、无 `GetSketch` 兜底、单孔失败/压缩降级、inspect 接线、`holes:false`、非法值 BAD_REQUEST）；`contract.py --check` OK（101 工具 / 140 op 不变）。
- **未验收**（截至 2026-12-26）：离线回归与 `py_compile` / `node --check` 通过；SolidWorks 实机异型孔回读与孔位坐标验收待 SW 空闲后补验（本地 commit 未 push，D 运行副本未同步）。

## [未发布] 2026-12-26（草图 coords 语义 + 诊断色/正式外观分类）

- `sketch` / `build` 的 sketch 步新增 `coords: "auto"|"local"|"model"`（默认 auto）：`local` 把 2 元 `[u,v]` 或 `[u,v,0]` 一律按草图局部坐标落点（3 元须 z≈0，否则 `BAD_REQUEST`）；`model` 只收 3 元模型坐标 `[x,y,z]` mm；`auto` 兼容旧行为，但对自定义基准面 3 元点按 `RefPlane.Transform` 平面方程（容差 0.05mm）写前预检，不在面上报 `POINT_OFF_PLANE` 并附 `spatialFrame`（避免把局部 `[a,b,0]` 误当模型点投飞/`COM_NULL`）。回包新增 `coordsMode`/`coordsRequested`/`coordsPointCounts`；校验在选基准面/`InsertSketch` 之前完成（零 COM）；`build_spec` 与 `build.js` schema 同步。
- 诊断着色门禁按来源分类：sidecar active 或 RGB 命中 `diag_tint` 固定调色板归 `diagnostic`（仍阻断），非调色板覆盖（如 Hole Wizard 白色孔壁 `#FFFFFF`、模型正式配色）归 `formal`（自动告警放行）。`color_state` 新增 `faceOverrideDetails`/`bodyOverrideDetails`/`overrideDetails`（面序号、体名、中心、面积、`color`/`rgb`/`source`/`sourceReason`/`diagnostic`，白色标 `likelyFeatureAppearance`）与 `diagnosticCount`/`formalCount`。
- `verify_delivery`：诊断来源回 `DIAG_TINT_ACTIVE`/`DIAG_COLOR_RESIDUE`；formal-only 记 `diag_color_clean` 为 `warn`、`verdict=warn`，回执 `diagColorGate` 带逐项明细；`allow_color_override=true` 保留为调色板同色正式外观的显式豁免。`capture`/`view`/`color_gate` 对 formal-only 自动 `bypass_formal` 并留告警；`diag_clear` 回包新增 `persistenceNote` 提示正式外观 save/rebuild 会恢复、不要反复清。同步 `sketch-datum.md`/`delivery-verify.md`/`SKILL.md`/`forge_mcp.py`/`ops_view.py` 文案。
- 离线回归 `scripts/regression_sketch_coords_contract.py`、`scripts/regression_diag_color_classify.py` PASS；相关 `regression_delivery_audit_diag.py`/`regression_verify_surface.py`/`regression_spatial_t30.py`/`regression_verify_receipt_recent_runs.py` 均 PASS。实机验收：未验收（本轮为离线契约/门禁改动，待空闲用圆盘提手座复验）。

## [未发布] 2026-12-26（P5 内核去重与技能库同步）

- 统一切片内核：`ref_analysis.slice_triangles` 改为调用 `mesh_geom.section_mesh`（新增可选 `merge_tol` 与 `segmentCount`/`mergeTolMm` 回包字段）；`mesh_slice` 与 `measure kind=section` 共用同一实现，原轴对齐多值/多组件/PNG 接口与旧字段保持不变。
- 统一统计内核：`ref_analysis.mesh_stats` 改为基于 `mesh_geom.part_stats`；`mesh_components` / `mesh_views` 与 `measure kind=part` 共用同一套体积/表面积/包围盒/水密/拓扑统计。
- 技能库同步：`references/delivery-verify.md` 的 `measure` 由“四合一”补全为 7 类 kind（补 `distance`/`part`/`section`）并写清与 `mesh_components`/`mesh_slice`/`inspect` 的边界；`references/reverse.md` 与 `TOOLS.md` 同步边界说明。
- 回归：`scripts/regression_measure_p5.py` 增加两套内核交叉校验，`regression_measure_p5.py` 与 `regression_ref_tools.py` 均 PASS。
- 修正体积/质心：`part_stats` 改为全网格有向四面体求和（外壳正、独立内腔壳负），不再逐壳体取 `abs` 相加；中空件恢复“外壳体积减内腔体积”，并补独立内腔壳体与双分离实体回归用例。

## [未发布] 2026-12-26（verify_delivery 跨 run 回执查找）

- `verify_delivery` 的回执查找从“最近一个 run”扩展为“最近 10 个 run”：先查当前/最近 run，未命中时按修改时间从新到旧继续回看；同 run 内取该路径最后一次成功的 `save`/`export` 回执。桥热重载或异常终止后再次核验已保存文件，无需先重新 `save`。
- 核验回执 `expected` 新增 `receiptRun` 记录回执来源 run；缺失报错与 `receipt_exists` detail 明确说明已查最近 10 个 run。
- 离线回归 `scripts/regression_verify_receipt_recent_runs.py` PASS：覆盖当前 run 命中、历史 run 回落、多 run 取最新、回看上限、失败 save 跳过、跨文档忽略、损坏 run 跳过与源码接线。
- 已用真实日志验证：当前最新 run 无 save 时，可从上一 run（`20261226-141933-37728`）找回 `两圆柱相交_30_v1.SLDPRT` 的保存回执。

## [未发布] 2026-12-26（P5：质量属性与测量数据补全）

- `sw_read.mass_properties(doc, include_inertia=True)` / `inspect`（`sw_forge_mass_properties`）补惯性张量：走 `IModelDocExtension.CreateMassProperty()` + `IMassProperty.GetMomentOfInertia(0)`，返回 `moment_of_inertia_kg_mm2`（3×3，kg·mm²，SI 值 ×1e6）；读取失败写 `inertia_warning`、字段置 None，不破坏体积/质量/质心等旧字段。默认 `include_inertia=False`，其他 op 调用 `mass_properties` 保持原开销；只有 `inspect` 传 True。
- `measure`（`sw_forge_measure_mesh`）新增三种 kind，全部离线只读 STL、不连 SolidWorks：
  - `distance`：`pointA`/`pointB`（或 `points` 两点）返回 `distanceMm`、`deltaMm`、`absoluteDeltaMm`、`midpointMm`。
  - `part`：返回 `volumeMm3`、`surfaceAreaMm2`、`centroidMm`、`bbox`、`watertight`、`boundaryEdgeCount`、`nonManifoldEdgeCount`、`shellCount`、`eulerCharacteristic`、`genus`（仅水密闭曲面定义；开放网格给 None + warning）。
  - `section`：平面截 STL 返回闭合环/开放链、外环/孔分类、`outerAreaMm2`/`holeAreaMm2`/`netAreaMm2`、`perimeterMm`、`holes`（孔心/等效直径）、`holeCentersMm`、`holeDistancesMm`（孔心两两距离）、`pointsMm`；`includeSvg=true` 返回 `svg` 字符串。平面共面三角面/不水密/开放链均显式写入 `warnings`，不用假数据补齐；截面几何来自导出 STL，`section` 显示视图 op 保持原样。
- `mesh_geom.py` 新增 `topology_stats` / `part_stats` / `section_mesh`：焊接顶点边计数水密判定、壳体连通分量、Euler 特征与总 genus、按壳体有向体积求和/质心、平面求交线段图追踪闭合环与嵌套孔分类、可选 SVG。
- 离线回归 `scripts/regression_measure_p5.py` PASS；`py_compile` / `node --check` 通过。实机验收：未验收（SolidWorks 被其他会话占用；惯性 API 实机量纲/坐标、截面导出 STL 联调待空闲补验）。

## [未发布] 2026-12-26（P4：导出格式补全、批量/多配置导出与轻量 Pack&Go）

- `export`（`sw_forge_export`）扩展为三种模式，不新增工具/op（仍 100 工具 / 138 op）：
  - `single`：按扩展名白名单导出 STL、STEP/STP、IGES/IGS、Parasolid（`.x_t`/`.x_b`）、ACIS（`.sat`）、PDF、DXF/DWG、eDrawings（`.eprt`/`.easm`/`.edrw`）、图片（`.jpg`/`.jpeg`/`.png`/`.tif`/`.tiff`）、原生副本（`.sldprt`/`.sldasm`/`.slddrw`）。旧 `.stl`/`.step`/`.pdf` 无新参数时保留原 `SaveAs Options=1` 行为；带 `quality=coarse|fine` 的 STL 会临时写 `swSTLQuality(78)` 并在 `finally` 恢复原值；工程图 PDF 支持 `sheets=all|active`（`GetExportFileData(1)` + `SetSheets`，未传时维持旧默认）。新格式与批量导出走 `SaveAs Options=3 (Silent|SaveCopy)`，不改变源文档路径。
  - `batch`：`sources` + `formats` + `output_dir`，可给 `configurations=true/"all"/[配置名]` 导出多配置（输出 `<stem>__<配置>.<ext>`，逐配置 `ShowConfiguration2` 并恢复原配置）、`stl_quality`/`quality`、`sheets`、`overwrite`、`close_documents`；逐个输出记录成功/失败与回执，单点失败不拖垮全部，尺寸/时间戳检测本轮真实产物，重复输出路径先拦截（`DUPLICATE_OUTPUT`），只关闭本轮新打开的源文档并恢复原活动文档。
  - `pack_and_go`：`output_dir` + `include_drawings/include_simulation_results/include_toolbox_components/include_suppressed/flatten/fallback_policy`；原生 `IModelDocExtension.GetPackAndGo` + `SavePackAndGo` 优先（含 byref Dispatch 兜底），原生不可用/状态码非零/未产出时按 `GetDependencies2` 生成依赖暂存包（保留相对目录或 `flatten`、写 `pack-and-go-manifest.json` 与逐文件 sha256），明确返回 `backend=staged_dependencies`、`manualReviewRequired=true` 与 limitations，绝不冒充原生；`fallback_policy=blocked` 时严格失败；非空目录未 `overwrite` 报 `FILE_EXISTS`。
- `packages/core/py/export_pack.py` 新增纯校验/批量/Pack&Go 实现；`sw_document.save_as` 增加可选 `options`（默认 1）与 `export_data`（默认空 DISPATCH），旧调用行为不变。
- 格式边界按 SolidWorks 原生 SaveAs 能力与实测结果确定：上述扩展名已验证；OBJ/3MF/BREP/SVG 没有原生 SaveAs 证据，统一报 `BAD_REQUEST` 并提示改用 STL/STEP，不用改名假支持。`sw_dwg_export` 原有 DXF/DWG/PDF 行为不变；工程图其他格式与批量走 `sw_forge_export`。
- 同步 JS schema/输出、`TOOLS.md`、`packages/core/README.md`、`NOTES-internals.md`、`contract.json` 的 `export` 摘要。
- 离线回归 `scripts/regression_export_p4.py` PASS：覆盖格式白名单/拒绝 OBJ 等、单文件旧行为与 STL 精度恢复/PDF sheets、多配置批量导出与失败隔离/重复输出拦截、Pack&Go 原生成功与失败回退/过滤/非空目录保护/blocked 策略。

### 实机验收
- **未验收**（截至 2026-12-26）：离线回归与 `py_compile` / `node --check` 通过；SolidWorks 当前被其他会话占用，实机 IGES/Parasolid/ACIS/eDrawings/图片导出、PDF sheets、多配置/批量与原生 Pack&Go 待空闲后补验。

## [未发布] 2026-12-26（P3：BOM 完整语义与导出）

- `bom`（`sw_forge_bill_of_materials`）新增 `mode=top|parts`：`top` 只数顶层组件（默认，兼容旧行为）；`parts` 递归展开子装配只计零件，子装配被跳过时整棵子树不计；旧参数 `top=false` 仍兼容映射 `parts`。
- 默认排除压缩（`IsSuppressed`/`GetSuppression`）、包络（`IsEnvelope`）、从 BOM 排除（`ExcludeFromBOM`）组件，回包带 `leftOut` 与 `filters` 分类计数；`includeSuppressed` / `includeEnvelope` / `includeExcluded` 可保留对应组件。
- 新增 `properties`（属性名数组，缺省收集所有非空属性）：从组件 `GetModelDoc2` 读自定义属性，配置特定值优先于文件全局值，公式取求值结果；轻化/未加载件返回空属性与 `propertiesNote`；条目带 `properties`，回包 `columns` 给出列名。
- 新增 `csv` 导出：UTF-8 BOM、RFC 4180 转义、列头 `Item,File,Configuration,Quantity,Fixed,Path` + 属性列，全量导出不受 `limit` 截断；目标已存在且 `overwrite=false` 报 `FILE_EXISTS`，非 `.csv` 报 `BAD_REQUEST`；回包 `csv{path,rows,bytes,sha256,...}`。`limit` 仅截断回包条目（1~5000，默认 1000，回包带 `returnedCount`/`truncated`）。
- JS schema/输出、`TOOLS.md`、`packages/core/README.md`、`NOTES-internals.md`、`contract.json` 的 `bom` 摘要同步；不新增工具/op。
- 离线回归 `scripts/regression_bom_p3.py` PASS：覆盖 top/parts 递归、三类过滤、属性配置覆盖与公式求值、轻化提示、`limit` 截断、CSV 转义/BOM 头/覆盖保护/回执及错误路径。

### 实机验收
- **未验收**（截至 2026-12-26）：离线回归与 `py_compile` / `node --check` 通过；实机装配 BOM 与 CSV 导出待 SolidWorks 空闲后补验。

## [未发布] 2026-12-26（P1：文档单位与摘要信息补齐）

- 新增 core `units` op / JS 工具 `sw_doc_units`（工具 100 / op 138）：走**文档级** `IModelDoc2.GetUnits/SetUnits/GetAngularUnits/SetAngularUnits`，读写线性单位（mm/cm/m/in/ft/ft-in/angstrom/nm/micron/mil/uin）、角度单位（deg/deg_min/deg_min_sec/rad）、小数位（0–8）、线性显示格式（decimal/fraction）、分数分母与舍入；返回 `before`/`after`/`units`（含原始元组）、`changed`/`dirty`/`needsSave`。写前全量校验、写后逐字段回读不一致自动回滚；改动后调 `SetSaveFlag` 置脏，避免 SW 单位设置不置脏导致 `close(save=true)` 丢改动。不使用 ISldWorks 偏好项，不改全局系统设置。
- `sw_document.py` 新增 `read_units` / `parse_units_args` / `set_units` / `doc_file_info`；`sw_read.py` 新增 `doc_summary(doc)`（配置/单位/材质/路径/`updateStamp`/`dirty`/`readOnly`/`fileMtime`/`fileSize`，单项失败降级 `*Error`）；`doc_guard.is_write` 识别 `units` 的 setter 字段为写、无 setter 为只读；写 op 无 `doc` 仍回 `DOC_REQUIRED`。
- `status`/`census`/`inspect` Python 回包与 `sw_forge_status` / `sw_forge_mass_properties` JS 摘要补齐单位、材质、配置、路径、更新信息；`file_index` 明确承担原 `cad_docs` 的文档库清单角色并给出 `metadataScope:"filesystem"` / `metadataBoundary`（只做文件系统级索引，不解析 SW 文档内部计量；内部摘要走 `status`/`inspect`/`units`）。
- 同步 `support_levels.py`、`contract.json`、`TOOLS.md`、`docs/PACKAGES.md`、`docs/skills/sw-forge/SKILL.md`、`references/delivery-verify.md`、`references/troubleshooting.md`、`apps/forge-dock/skilltree.py`。新增 `scripts/regression_units_p1.py`：离线参数/边界 + SW2025 实机草稿件读写/分数格式/非法参数/置脏保存/重开持久化/inspect/status 共 15 项 PASS；另经 `run_op` 端到端验证写无 doc 被 `DOC_REQUIRED` 拦截、带 doc 写入成功且 `geom.ok=true`。`contract.py --check` OK；`check-syntax.mjs` 148/148 通过。

## [未发布] 2026-12-26（T30 切片：切除反侧切除 `flip_side` + 回读）

- `packages/core/py/sw_feature.py`：`_cut_args` 新增 `flip_side` 并写入 `FeatureCut4` 第 2 个参数 `Flip`（反侧切除/保留侧切换，对应 `IExtrudeFeatureData2.FlipSideToCut`）；新增 `_read_definition_flip_side` 写后回读（读不到返回 `null`，不猜）。`extrude(..., flip_side=False)` / `build` 的 `extrude`/`cut` 步（支持 `flip_side`，cut 步兼容 `flip` 别名）透传该参数；非切除传 `flip_side` 写前报 `BAD_REQUEST`。回包新增 `flipSide/requestedFlipSide/actualFlipSide/readbackFlipSide/flipSideVerified/flipSideConsistent`，回读不一致或请求 true 却读不到定义时带 warning；原有方向 warning 改为合并输出不互相覆盖。
- `packages/core/lib/tools/build.js`：步骤 schema 新增 `flip_side` 说明（与 `reverse` 的 Dir 区别）；`flip` 说明补充 cut 步别名。
- 离线回归 `scripts/regression_spatial_t30.py` 新增 `test_cut_flip_side_receipt`（`FeatureCut4` args[1] 落位、默认 false、回读一致/不一致/不可用、非切除写前拒绝），全部 PASS。不改工具/op 数量。
- 文档：`docs/skills/sw-forge/NOTES-internals.md` 补 `flip_side` 用法与两圆柱相交示例。

## [未发布] 2026-12-26（`sw_com.py` 拆分：10 个职责模块 + 兼容门面）

- 将 `packages/core/py/sw_com.py`（13,221 行 / 571 KB）拆为 `sw_core.py`（784）、`sw_document.py`（1,137）、`sw_read.py`（1,142）、`sw_datum.py`（951）、`sw_sketch.py`（2,300）、`sw_dimension.py`（534）、`sw_feature.py`（2,197）、`sw_view.py`（567）、`sw_drawing.py`（2,029）、`sw_drawing_anno.py`（1,851），全部低于 3000 行；`sw_com.py`（521 行）保留为兼容门面，显式 re-export 全部 335 函数 / 2 类 / 86 常量，并以 ModuleType 子类在 `sw_com.X = fake` 时同步持有同名全局的子模块，保证既有 `sw_com.<attr>` 调用与 monkeypatch 回归透明。
- 去除同名重复的死定义 `_selection_count`（保留实际生效的 11277 版本并移入 `sw_core.py`）；依赖方向无环：`sw_core → sw_document → sw_read → sw_datum → sw_sketch → sw_dimension → sw_feature`，`sw_datum → sw_view`，`sw_dimension → sw_drawing → sw_drawing_anno`。
- 新增 `scripts/snapshot_sw_com.py` 与 `scripts/sw_com_snapshot_baseline.json`：`--static` 静态 API 快照 + `--live` 17 条桥 `/op` 分段配方；实机（SW2025）拆分前后 live 均 PASS，拆分后 `--static` PASS。
- 不改包边界/工具名/op 名/参数/MCP/桥接口：99 工具 / 137 op / 3 MCP / 38 opOnly 不变。`contract.py --check`、`check-syntax.mjs` 148/148、`smoke-hole-toolbox.mjs`、相关 monkeypatch/离线回归均 PASS；ForgeDock 技能树 `classificationIssues=[]`；运行副本 reload 返回 `ready:true, opCount:137`，重载后 live 快照与 `regression_hole_wizard` 实机 PASS。拆分约定归档到 `docs/CONVENTIONS.md` 第 1.2 节。

## [未发布] 2026-12-26（T33/T34/T35：验证汇总、恢复建议、评测口径离线件）

- **T33** 新增 `packages/core/py/verification_summary.py`：纯离线聚合 `blocked > fail > warn > pass`；required fail/blocked 覆盖顶层 pass，optional fail 降为 warn；未知/空/缺失来源/执行异常→blocked；`completion_allowed = status==pass and not manual_review_required`；提供 `verify_delivery` / `delivery_audit` / `dfm_review` 只读适配，以及 T32 `artifact_ledger.diff_artifacts` 的 `adapt_artifact_freshness` 适配。离线回归 `scripts/regression_verification_summary.py` 10 项 PASS（含 T32 联动）；未改现有验证器与工具/op。
- **T34** 新增 `packages/core/py/recovery_policy.py`：纯离线错误分类与决策建议（retry / fallback / replan / user_action / block / fail），输出固定 `CAPABILITY_GAP`；policy_blocked 永不 retry/fallback，未知错误默认 fail，重试上限默认 2；`scripts/regression_recovery_policy.py` 8 项 PASS（50+ 表驱动用例）。不改 `sw_op` 返回语义、不自动重试/降级。
- **T35** 新增 `packages/core/py/eval_summary.py`、`scripts/regression_eval_summary.py`（5 项 PASS，含 0 泄漏/1 泄漏夹具与 nominal 分母隔离）、`scripts/regression_eval_fault_injection.py`（8 项 PASS / 10 个注入用例，假成功检测率 1.0、逃逸率 0）；新增真机验收记录模板 `C:\Temp\sw-forge\docs\真机验收记录模板.md` 与 T13/T30 离线回归报告 `C:\Temp\sw-forge\docs\评测汇总-T13-T30-2026-12-26.json`（21 个 nominal，首通率 1.0，robustness 分母 0）。不改生产 `sw_op` / MCP。

## [未发布] 2026-12-26（阶段 A：core 内部模块拆分，`ops_doc.py` 拆为 4 个 ops 模块 + `doc_helpers`）

- 拆分 `packages/core/py/ops_doc.py`（1,906 行 / 24 op）：共享辅助提取到 `doc_helpers.py`；op 按职责拆到 `ops_document.py`（11 个：`status` / `new` / `open` / `close` / `census` / `build` / `doc_tree` / `inspect` / `save` / `export` / `drawing`）、`ops_props.py`（4 个：`get_props` / `set_props` / `material` / `materials`）、`ops_view.py`（3 个：`view` / `section` / `capture`）、`ops_sketch_datum.py`（6 个：`dimension` / `plane` / `axis` / `sketch_face` / `ref_geometry` / `sketch_lengths`）；各模块通过 `make_op_registry()` 导出独立 `OPS`，原 `ops_doc.py` 删除。
- 同步 `ops_dev.py`（改引 `doc_helpers`）、`ops_delivery.py` 与 `scripts/regression_verify_surface.py`（改引 `ops_document`）；`drawing` op 继续由 core 加载，保持 `sw_dwg_view` 兼容；更新 `contract.json`、core README、`NOTES-internals.md` 及相关注释；拆分约定归档到 `docs/CONVENTIONS.md` 第 1 节。
- 不改包边界/工具名/op 名/参数/接口：99 工具 / 137 op / 3 MCP / 38 opOnly 不变，core 60 op 名字集合与参数零变化。`contract.py --check`、`check-syntax.mjs` 134/134、`smoke-hole-toolbox.mjs`、`regression_bug_report.py`、`regression_verify_surface.py` 均通过；运行副本已同步，桥 reload 后 `ready:true, opCount:137`，ForgeDock 重启正常。

## [未发布] 2026-12-26（T32：交付物文件级新鲜度基线）

- 新增 `packages/core/py/artifact_ledger.py`（纯离线，不碰 COM，无生产依赖变更）：补 G5 `delivery_audit` 的日志盲区。`snapshot(roots, extensions=None, limit=5000, include_hidden=False, max_hash_bytes=512MB)` 对显式指定目录做只读扫描，记录 `schema_version="sw-forge.artifact-ledger.v1"`、`entries[{path,root,rel,name,ext,size,mtime_ns,sha256,hash_skipped,...}]`、`complete`、`truncated`、`errors`；跳过链接/junction/reparse point 与隐藏项，超大文件只标 `hash_skipped` 不哈希。
- `diff_artifacts(baseline, current, expected)` 输出三态 `producedThisRun`（同路径哈希变化/完整基线覆盖的新文件 → `true`；同路径同哈希 → `false`；无基线 / legacy / 不完整 / 截断 / 无哈希 / 未被 roots+extensions 覆盖 → `null`）与门禁结果：`false` → `ARTIFACT_STALE` fail，缺失 → `ARTIFACT_MISSING` fail，`null` → `ARTIFACT_FRESHNESS_UNKNOWN` warn + 人工复核，全部 `true` 才 `pass`/`completion_allowed=true`。未改现有 `sw_op` / `delivery_audit` / `verify_delivery` 行为，不新增工具/op，不改变契约计数。
- 新增离线回归 `scripts/regression_artifact_ledger.py`：8 项 PASS（schema/排序/只读/隐藏项、三态与门禁、无基线、legacy/不完整/截断基线、当前快照截断与缺失、超大跳过哈希、roots/extensions 覆盖边界、根目录错误与空 expected）。实机集成验收留待后续评估接入。

## [未发布] 2026-12-26（T13：空间几何指纹内核原型）

- 新增 `packages/core/py/geom_fingerprint.py`（`t13.v1`，纯计算，不碰 COM）：在两级指纹思路基础上重构为三层——刚体不变/面边顺序无关的 `shapeHash`（`topologyHash` + `metricsHash`；只收体积/面积/实体数与面/边内禀描述子，剥掉中心/法向/轴向/特征名/历史）、独立 Frame `poseHash`（复用 `spatial`，支持 SW `transform16`）、Hungarian 一对一容错匹配 `match_entities`（位置/角度/尺寸硬门槛，未匹配虚拟列，仅在换候选仍可行时报 `ambiguous`）；`diff_fingerprints` 输出哈希变化、数值 delta 与位姿差。
- 新增离线回归 `scripts/regression_geom_fingerprint.py`：8 项 PASS（hash 稳定、形状对位姿/顺序不变、几何变化区分、diff/位姿差、Transform2→Frame、非贪心一对一、门槛/增删/改半径、对称歧义）。不改 `geom_assert.py` 默认轻量快照，不新增工具/op、无生产依赖变更；实机夹具 `scripts/regression_deep_fingerprint.py`（`deep_snapshot(doc)` + 10 个代表写操作）待下一步。

## [未发布] 2026-12-26（第二批工具治理：入口瘦身，15 个低频工具下沉 opOnly）

- 为降低顶层工具暴露负担，将 15 个开发/日志/文件/运维类 JS 工具下沉为 opOnly（不删 op、不拆 core 包）：`sw_forge_dev_new/list/close/gate` → `dev_new/dev_list/dev_close/dev_gate`；`sw_forge_bug_report` → `bug_report`；`sw_forge_log` / `sw_forge_log_mark` → `journal` / `journal_mark`；`sw_forge_file_index/file_rename/file_folder` → `file_index/file_rename/file_folder`；`sw_forge_lookup_api` → `lookup_api`；`sw_gate_census` → `census`；`sw_forge_design_study` → `study`；`sw_forge_ref_geometry` → `ref_geometry`；`sw_forge_sketch_lengths` → `sketch_lengths`。
- 删除 `packages/core/lib/tools/{dev,bug,gate,log,lookup,files}.js`，并从 `assembly.js` / `capture.js` / `sketch_extra.js` 移除对应 defineTool；`core/index.js` 注册与 GUIDE 同步。
- 同步 `packages/core/py/support_levels.py`、`contract.json`、`apps/forge-dock/skilltree.py`、`TOOLS.md`、`docs/PACKAGES.md`、`packages/core/README.md`、`NOTES-internals.md`、`references/delivery-verify.md`、`references/troubleshooting.md`。
- 计数：工具 114 → 99（core 45 → 30，opOnly 23 → 38），op 137、MCP 3 不变。旧 JS 工具名不保留别名；MCP/桥仍可按 op 名调用。

## [未发布] 2026-12-26（第一批工具治理：消除命名歧义）

- JS 工具改名（只改工具名与说明，op 名/参数/功能不变，数量仍为 114 工具 / 137 op）：`sw_forge_measure` → `sw_forge_measure_mesh`（明确是离线 STL 网格测量；SW 质量属性对应 `sw_forge_mass_properties` / op `inspect`）。同步 `support_levels.py`、ForgeDock 技能树、`TOOLS.md`、core README / 库说明、`delivery-verify.md`、`library.js` / `ops_library.py` 提示文案。
- 修正 `ops_delivery.py` 交付核验的 `refreshTool` / `refreshHint` 误指向 `sw_forge_measure`（op=inspect）的问题，改为 `sw_forge_mass_properties`；`ops_doc.py` 注释里的旧简单孔工具名同步为 `sw_feat_hole_simple`。
- 旧 JS 工具名不保留兼容别名；MCP 侧继续使用 op 名（`measure` / `inspect`），不受影响。

## [未发布] 2026-12-26（T30：空间位姿与方向统一切片）

- 新增 `packages/core/py/spatial.py`（`t30.v1`，纯计算）：统一 Frame（`origin_mm + 正交 u/v/n`，校验正交/手性）与方向描述（`+n/-n/+u/-u/+v/-v`、世界轴/三元矢量）；提供 SW 16 元变换/`axes` → `spatialFrame`；老 `reverse`/`flip` 折算为 `direction {requested, actual, flipped}`；写后回读引擎 `readback_direction`；三点圆弧解析 `analyze_arc`（ccw/cw、扫角、优弧、退化报错）与草图写前预检 `precheck_entities`（圆弧参数、非构造轮廓闭合/断口）。
- `packages/core/py/sw_com.py`：`sketch` / `sketch_face` 在进入草图前拦截退化圆弧与非法圆弧参数（`SPATIAL_PRECHECK_FAILED`，不进 COM），回包新增 `spatialPrecheck` 与 `spatialFrame`；`ref_plane` / 偏移辅助路径 / `ref_plane_angle` / `ref_plane_multi` 回包新增 `spatialFrame`；`extrude`（含 cut 多配方兜底）、`revolve`、`extrude_thin` 回包新增 `direction`、`directionFlipped`、`directionVerified`、`directionSource`、`readbackReverse`、`readbackConsistent`，兜底换向/回读不一致时带 `warning`；旧字段 `reverse`/`flip` 与回包字段保持兼容。`build` 的 `created[]` 自动透传这些字段，`packages/core/lib/tools/build.js` 在文本结果中显式打印方向换向/告警。
- 离线回归：新增 `scripts/regression_spatial_t30.py`（Frame/方向、圆弧方向/扫角、闭合/断口/退化、sketch 写前阻断、extrude/revolve 兜底换向与回读回执），PASS；`contract.py --check` OK；`check-syntax.mjs` 133/133 OK；`regression_ref_tools.py` PASS。未新增工具/op，契约计数仍 113 工具 / 133 op / 3 MCP / 20 op-only。
- **T30 第二批（同日）**：`spatial.py` 补 `frame_from_model_to_sketch`（`ISketch.ModelToSketchTransform` 列主序模型→草图 → 草图 Frame）、`pose_from_transform2`（装配 `IComponent2.Transform2` 行主序 → 世界 Pose）、`pose_delta`、`rotate_vector`、`resolve_linear_direction`/`apply_resolved_direction`。`extrude`/`cut`/`extrude_thin`（含 `build` 步骤与 `build.js` schema）新增统一 `direction`（`+n/-n/+u/-u/+v/-v`、世界轴或三元矢量；优先于 `reverse`；与草图法向垂直写前报 `DIRECTION_IN_PLANE`，缺 Frame 报 `NO_FRAME`）；回包新增 `spatialFrame`、`requestedReverse`、`directionInput`/`directionResolved`。`revolve` 回包补 `spatialFrame`。`feat_move_body` 回包新增 `spatial`（平移/旋转请求 + 几何中心回读核对，仅单实体/全选时给 `verified`，否则如实 `null`，偏差 >0.05mm 带 warning）；装配 `move`/`rotate` 回包新增 `spatialPoseBefore/After`、`spatialDelta`、`poseVerified`。`scripts/regression_spatial_t30.py` 扩到 11 项（新增 ModelToSketch/Transform2 Pose、direction 解析与写前阻断、move_body/装配适配），PASS。
- **T30 第三批（同日）**：`spatial.py` 新增 `analyze_revolve_profile`（单根中心线 2D 侧别判定：跨轴、分布在轴两侧、整圆跨轴、全落轴上写前报错；贴轴合法，圆弧包围圆跨轴但两端同侧给 warning）与 `precheck_revolve`（多中心线逐条验证，任一通过即放行并标注 `axisIndex/axisCount`，全部失败才阻断；无中心线诚实 `available:false`）。`sw_com.py` 新增 `_sketch_profile_segments_mm`（读草图段局部 2D mm，分离构造中心线与轮廓段）与 `_precheck_revolve_sketch`；`revolve` 在进入 COM 前拦截 `REVOLVE_PRECHECK_FAILED`，合法草图回包新增 `revolvePrecheck {ok, available, axis, profile, segments, errors, warnings}`。`scripts/regression_spatial_t30.py` 扩到 13 项（旋转轮廓侧别/跨轴/整圆/多中心线/预检阻断不进入 COM），PASS。
- **T30 实机验收首轮（2026-12-26，SW2025 SP5.0）**：实机发现 `_read_definition_reverse` 读错属性名（SW 正式属性为 `ReverseDirection`，旧代码读 `ReverseDir`，导致 `readbackReverse=null`、`directionVerified=false`）；已修正并保留 `ReverseDir` 兜底，离线回归扩到 14 项并 PASS。实机通过：`extrude direction="-n"` 几何落在 Z=-10..0 且 `directionVerified=true` / `readbackConsistent=true`；`direction="+x"` 写前报 `DIRECTION_IN_PLANE` 并回滚草图；旋转轮廓跨轴写前报 `REVOLVE_PRECHECK_FAILED` 并回滚；合法单侧 180° 旋转 `flip=true` 回读一致、体积与半圆环理论值吻合；`feat_move_body` 全实体 +5mm 平移 `spatial.verified=true`、`maxErrorMm=0.0`。装配 `move/rotate` 的 Pose 实机验收与 T30 后续切片未完成。

## [未发布] 2026-12-26（T14：模型能力预检与纯文本诚实降级）

- 新增 `packages/core/py/vision_gate.py`：所有 op 可带可选控制字段 `capabilities`（`vision:"yes"|"no"|"delegated"`，可选 `sw_bridge`/`shell`/`reviewer`）；`split_capabilities` 在 `forge_server.run_op` 写入前剥离，不进 handler / `plan_digest`，缺省不阻塞老调用。输入含图片/PDF 时回包挂 `data.visionPreflight`；建模写 op 命中看图任务且 `vision=no` 回 `NEEDS_VISION`（`blocked:true`/`retryable:false`，带 `data.visionPreflight`）；`ref_trace`/`ref_overlay`/`reference_check` 作为离线视觉工具允许 `vision=no` 委托代看。
- `packages/core/py/work_card.py`：开工卡可选 `capabilities`（校验，值非法写问题）与 `references`（图片/PDF 参考数组）；`forge_server._vision_preflight` 在读/写与 `plan:true` 分支统一接入 `visionPreflight`；`_NON_RETRYABLE_HINTS` 补 `NEEDS_VISION` 说明。
- `packages/core/py/ops_ref.py`：`_build_ref_plan` 的 T6 `sw-forge.ref-plan.v1` 扩展 `dimension_ledger`（分类 `exact`/`inferred`/`designer-choice`/`unsupported`，含标定参数、像素拟合特征、opt-in 孔组、未知项）、`dimension_ledger_summary` 四类计数与 `marker_only` 未执行项（`status:"marker_only"`、`executed:false`），不另起 schema。
- 文档：新增 `docs/skills/sw-forge/references/vision-preflight.md`；`SKILL.md` 增“识图与纯文本降级（T14）”入口与路由；`references/sketch-datum.md` 加指针；`TOOLS.md` 补说明。`scripts/regression_ref_tools.py` 增 T14 用例（yes/no/delegated、缺省兼容、开工卡内嵌、真实 `run_op` 回包、四类账本与 marker-only、`NEEDS_VISION` 阻断），离线 PASS。

## [0.2.5] 2026-12-26（发版：SolidWorks 2025 适配与日志监控动作视图）

- 八包、根 workspace `package.json`、`forge_server.VERSION` 与 README 徽章统一 `0.2.4` → **`0.2.5`**，打 tag `v0.2.5`。
- 汇总 2026-12-24～26 的核心改动：适配 SolidWorks 2025（版本门禁放行 major 33）；工程图新增尺寸公差与配合标注（T25）、表面粗糙度与基准标注（T26）；新增独立只读空间点探针 `sw_feat_probe` 并优化 `feat_pick`（T31）；ForgeDock 日志监控新增「AI 动作 + 真实特征树」联动视图、特征树折叠、动作标题显示技能工具名、工具调用入口先落日志与告警归因；技能树分类整理；README 重写为 2025 功能、部署、特色与开发状态说明。

## [未发布] 2026-12-24（T16/T18：统一语义选择器 `semantic_select.py` + support_levels 补登记）

- 新增 `packages/core/py/semantic_select.py`：统一语义选择器基础层，支持整特征/整草图、`sketch_segment`（`EXTSKETCHSEGMENT` 段名@草图名 + 点选）、`sketch_contour`（`SKETCHCONTOUR`，1 基轮廓序号，按 `ModelToSketchTransform` 反变换模型点，开放轮廓可退化选择组）、`sketch_group`（逐段 `Select2` 后 `SELECTBYID2("Unknown","SELOBJGROUP")` 成组）、`surface_body`/`edge`/`face`（按名或模型点 mm）；失败报 `SELECT_FAILED` 并附候选特征/草图段/轮廓；`describe_selection` 回读选择对象类型/mark。`allow_seg_fallback` 可在边界曲面路径禁用 `SketchSegment.Select2` 回退（避免高 mark 走错路径）。
- `packages/core/py/support_levels.py`：补登记 `surf_net_blend` / `sw_surf_net_blend`（stable），同时补上既有 `surf_extrude` / `surf_planar`（stable）以消除契约校验缺口。
- 离线回归 `scripts/regression_surface_t16_t18.py` 覆盖选择器、填充参数与边界曲面调用；实机 T16/T18 见 `packages/surface/CHANGELOG.md`。


> **版本口径（2026-12-17）**：本次把工作区积压的 2026-12-16～17 改动统一随 **0.2.2** 入库；五个子包的 `package.json`、根 workspace `package.json` 与 `forge_server.VERSION` 全部统一为 `0.2.2`（此前 `0.1.5` / `0.1.9` 口径作废）。

## [未发布] 2026-12-24（工具完善第二批：点级草图约束 + 草图编辑态保护）

- `packages/core/py/sw_com.py`：
  - `CONSTRAINT_TOKENS` 补 `coincident: "sgCOINCIDENT"`；`_apply_sketch_constraints` 的 `a`/`b` 改由 `_resolve_constraint_target` 解析，既支持原来的实体下标/`{index,seg}`，也支持点级引用：`{"point": i}`（`GetSketchPoints2` 0 起下标）、`{"point":[x,y]}`（草图局部 mm，按 `_find_sketch_point_near` 容差匹配，默认 0.05mm，可配 `tolerance_mm`/`tol`）、`{"center_of": 实体引用}`（`GetCenterPoint2`）、`{"endpoint_of": 实体引用, "which":"start"|"end"}`（`GetStartPoint2`/`GetEndPoint2`）。`_SINGLE_SEGMENT_CONSTRAINTS` 仍为 horizontal/vertical/fix，`fix` 可接收点引用；`midpoint` 走 `sgATMIDDLE`（a 线段 + b 点引用）。回包每条附 `targets`/`targetKinds`（点索引、点坐标、解析方式）与 `editState`；`symmetric` 需三对象，暂不开放。
  - 新增 `_sketch_object_name`、`_sketch_point_xyz_mm`、`_sketch_points`、`_find_sketch_point_near`、`_point_from_segment_feature`、`_resolve_constraint_target`、`_ensure_sketch_editing`。`_ensure_sketch_editing` 在 `SketchManager.ActiveSketch` 为空时依次用 `Extension.GetLastFeatureAdded`（类型为草图）→ 按草图名 `SelectByID2("SKETCH")` → `tree_items` 回退重进，重进成功回包标 `recovered:true`/`via`，失败抛 `SKETCH_NOT_ACTIVE`（不静默继续）。
  - `_apply_sketch_constraints` 与 `_apply_sketch_dimensions` 在预校验参数后、每条约束/尺寸前调用 `_ensure_sketch_editing`；尺寸重进失败在 `try` 外直接抛 `SKETCH_NOT_ACTIVE`，不会被单条失败吞掉。`sketch` / `sketch_on_face` 捕获当前草图名传入两个 helper，回包分别带 `constraints.editState` / `dimensions.editState`。
- `packages/core/py/ops_sketch.py`：新增 `_ensure_editing` / `_new_edit_guard` / `_guard_editing`；`sketch_convert`、`sketch_offset`、`sketch_mirror` 在进入后、选面/选边前、核心调用后读段前检查 `ActiveSketch`，丢失时按已知草图名 `_enter_existing` 重进并在回包 `editGuard{recovered,recoveredAt,sketch}` 记录，重进失败抛 `SKETCH_NOT_ACTIVE`（mirror 改用 `_enter_existing` 进入已有草图，不再手写树扫描）。
- `packages/core/lib/tools/sketch.js` + `build.js`：约束 `enum` 补 `coincident`/`midpoint`，`a`/`b` schema 增加点引用对象（`point` 整数/坐标、`tolerance_mm`/`tol`、`center_of`、`endpoint_of`+`which`）；`build.js` 的 `DIMENSION` 补 `arc_end_condition` 并与 `sketch.js` 同步说明；`sketch.js` 增加 `SKETCH_CONSTRAINT_REF`，`build.js` 增加 `POINT_REF`/`CONSTRAINT_REF`/`ARC_END_CONDITION`。
- 实机验收（SW2024 SP0.1，临时件）：`coincident` 用 `endpoint_of` 选两点 → 第二线起点从 (30,10) 移到 (20,0)；`midpoint` 选线 3 + `center_of` 圆 2 → 圆心从 (100,20) 移到线段中点 (20,40)，新增关系类型 12；`fix` 用坐标 `{"point":[40,-30],"tolerance_mm":0.1}` 与下标 `{"point":0}` 均接受并生成类型 17；同草图 `radius` 尺寸正常创建并改值 10→12。编辑态保护：结束草图后直接调 `_apply_sketch_constraints` / `_apply_sketch_dimensions`，均自动重进 `草图1`（`recovered:true`、`via:"lastFeature"`）并成功施加 `horizontal` / 长度尺寸；不存在的草图名抛 `SKETCH_NOT_ACTIVE`。`TOOLS.md` 与 `docs/skills/sw-forge/references/sketch-datum.md` 同步。不新增工具/op，计数不变。

## [未发布] 2026-12-24（工具完善第 3+4 步：尺寸弧端条件 + `capture` 整窗/状态栏截图）

- `packages/core/py/sw_com.py`：`_apply_sketch_dimensions` 的每条尺寸新增可选 `arc_end_condition`（也认 `arcEndCondition`），规范写法 `{"index":1,"condition":"min"}`：`index` 认 `1`/`start` 与 `2`/`end`，`condition` 认 `none`/`center`/`min`/`max` 或 `0..3`，也支持 `{start:"min"}`/`{end:"center"}` 单端写法；非法值在碰 SolidWorks 前报 `BAD_REQUEST`。建完尺寸后调用 `IDimension.SetArcEndCondition(index, code)` 并立即用 `GetArcEndCondition(1/2)` 回读，结果写入每条 `items[].arcEndCondition`（`index`/`requested`/`condition`/`returnCode`/`readback`/`readbackNames`/`ok`），顶层汇总 `arcEndConditionApplied`。`sketch` / `sketch_face` / `build` 的 sketch 步共用该链路，因此重建含圆弧尺寸的草图不必再手写 `Parameter("D2@草图1").SetArcEndCondition(1,2)`。
- `packages/core/py/shot.py`：新增 `capture_window(doc, out_path, scope="window"|"statusbar", status_height=140, settle_ms=300)`：激活目标文档 → 枚举标题含 `SOLIDWORKS` 的可见主窗（优先标题含目标文档名）→ 置前 → 用逻辑虚拟屏与 `ImageGrab(all_screens=True)` 实际图像尺寸的比值换算 DPI 缩放 → 裁整窗或底部状态栏。返回 `window{hwnd,title,titleMatched,logicalRect,physicalRect,scale,activated}` 与 `statusbar{top,height}`。
- `packages/core/py/ops_doc.py` + `packages/core/lib/tools/capture.js`：`capture` 新增 `scope=viewport`（默认，原渲染抓拍不变）/ `window`（SolidWorks 主窗整窗）/ `statusbar`（底部状态栏，可配 `status_height`、`settle_ms`）；`path` 自动命名按范围落 `<文档>-window-<时间>.png` / `<文档>-statusbar-<时间>.png`。`scope=window/statusbar` 不进入或退出草图编辑态。
- `packages/core/lib/tools/sketch.js`：`sw_forge_sketch_face` 的 `dimensions[]` schema 补 `arc_end_condition`（`index` 1/2 或 start/end，`condition` none/center/min/max 或 0..3），回显行附回读结果。
- 实机验收（SW2024 SP0.1，桥 `/reload` 后）：临时草图 `line + arc` 施加 `horizontal` 尺寸并带 `arc_end_condition:{"index":1,"condition":"min"}` → `arcEndConditionApplied=1`、`returnCode=0`、回读 `[2,0]` / `["min","none"]`、`ok=true`；`capture{scope:"window"}` 得 3200×1904 整窗 PNG（`scale=[2.0,2.0]`、`titleMatched=true`），`capture{scope:"statusbar"}` 得 3200×140 状态栏裁图，肉眼可见右下角“欠定义 在编辑 零件”。不新增工具/op，计数不变。

## [未发布] 2026-12-24（修复草图 `equal` 约束无效 + 草图只读回读枚举修复）

- `packages/core/py/sw_com.py`：`CONSTRAINT_TOKENS["equal"]` 由 `sgEQUAL` 改为 **`sgSAMELENGTH`**。此前名字错误被 SolidWorks 静默忽略，草图等长约束不会新增关系；实机临时件验证：两条线 190/200mm 应用 `equal` 后生成关系类型 `14`，长度变为 190/190。
- `packages/core/py/sw_com.py`：新增 `iter_display_dimensions(feat)`，按 `IFeature.GetNextDisplayDimension(当前 DisplayDimension)` 遍历特征显示尺寸；修复 `_display_dims` 原先依赖 `DisplayDimension.GetNext3()`（本机 SW2024 返回空）导致每个特征只回读到第一个尺寸的问题——钩形草图实测从 1 个恢复为完整 **9 个**（D1..D9）。
- `packages/core/py/sw_com.py`：补充只读枚举映射 `SKETCH_RELATION_TYPE_NAMES` / `SKETCH_CONSTRAINED_STATUS_NAMES` / `SKETCH_CONSTRAINED_STATUS_LABELS` / `SKETCH_DIMENSION_TYPE_NAMES` / `SKETCH_ARC_END_CONDITIONS` / `SKETCH_RELATION_ENTITY_TYPE_NAMES` / `DIMENSION_DRIVEN_STATE_NAMES`（按本机 `swconst.tlb` 枚举核对）。

## [未发布] 2026-12-24（T9：`ref_trace` 拟合诊断叠图与 report_out）

- `packages/core/py/ops_ref.py`：`preview_out` 诊断增强——外轮廓/孔按 `role` 分色，叠加拟合基元轮廓（`circle` / 含圆角的 `rect` / `slot` / `poly`），在每个特征中心标 `id` 与 `rms/max` 像素误差，标题栏标轮廓数/特征数/总点数；新增 `_model_to_preview_px`（mm 模型坐标逆变换回裁切/缩放后的工作图像素，兼容 `mirror_x`/`offset`/`origin_px`/`flip_y`/`crop`/`max_side`）与 `_primitive_outline_mm`。
- 新增可选 `report_out`：写诊断报告 JSON `{source_sha256, calibration, plan, features, assumptions, warnings}`，绑定源图 sha256；平面模式 `warnings` 记录 `patterns=true` 无孔组退化与 `poly` 拟合超出 `tolerance_px` 兜底；`mode=turn` 同样支持 `report_out`。`out` 仍只写点列；不重写 `ref_overlay`（三栏对照/IoU/Dice 职责不变，文档说明分工：`ref_trace` 逐特征拟合、`ref_overlay` 整体叠图）。
- `scripts/regression_ref_tools.py`：新增 T9 回归——Pillow 画带 2 圆孔 + 1 长圆槽板件，断言 `features` 含 `rect/slot/circle` 且均带 `fit`、`out` 仍为纯点列、`report_out` 字段齐全且 `source_sha256/calibration/plan/features/assumptions` 与回包一致、预览 PNG 保留分色像素、旧 `preview_out` 调用不破（`report_out=None`）、`patterns=true` 退化写入 `warnings`；`mode=turn` 的 `report_out` 同步断言；PASS。
- `TOOLS.md` 同步 `report_out`、`preview_out` 增强与 `ref_trace`/`ref_overlay` 分工；不新增工具/op，计数保持 **108 工具 / 125 op / 3 MCP / 17 op-only / 8 包**。验收：`python scripts/regression_ref_tools.py` PASS；`py_compile`、`scripts/contract.py --check` OK。

## [未发布] 2026-12-24（T8：`ref_trace` 回转侧影 mode=turn → 回转截面）

- `packages/core/py/ops_ref.py`：新增 `mode:"turn"`（别名 `turning`/`revolve`，或 `turn:true`）与可选 `bore_mm`；与 `patterns` 互斥。仅取最大前景连通域（`component` 在 turn 分支按 largest 处理）：
  - 校验单个实心侧影：内部孔洞、空列/竖向不连续（遮挡/凹入）、上下不关于水平轴对称（阈值 `max<=max(3, h*2%)`、`mean<=max(1, h*0.5%)`）均报 `BAD_REQUEST`；
  - 逐列取上下边界求半径 `radius=(h-top-bottom)/2`，按恒定半径段边界生成阶梯折线（`x=i-w/2` 轴向居中）并做 RDP 抽稀（≤200 点），输出 `section_mm:[[x_mm,r_mm],...]`（y=0 为中心轴，半径为正，按 x 排序）；
  - `bore_mm` 非空且 `<` 最小外径时写入 `plan.params.Bore`（`source:"given"`），section 两端补 `[首x, bore/2]`/`[末x, bore/2]`；不给按实心并写入 assumptions；
  - 回包新增 `section_mm`、`turning:{axis:"x", symmetry_max_px, symmetry_mean_px, bore_mm, length_mm, max_radius_mm, min_radius_mm, columns, axis_center_px}`；`features=[{type:"revolve_section", points:section_mm, ...}]`；`plan.features` 同步并带 `plan.turning`；`out` 写 section JSON，`plan_out` 写 plan，`preview_out` 画中心轴+截面预览。
  - 平面模式（threshold/bg）路径完全不变。
- `scripts/regression_ref_tools.py`：新增 T8 回归——Pillow 画 3 段阶梯轴（半径约 6/4.5/3 mm，长 36 mm，0.1 mm/px），断言 `section_mm` 阶梯端点/半径误差 ≤0.2 mm、`turning` 轴与对称性、`features[0].type=revolve_section`、`out`/`plan_out`；`turn:true` 等价；`bore_mm=4` 两端补 `[-18,2]`/`[18,2]` 且 `plan.params.Bore source=given`；不对称、内孔、通孔过大、与 `patterns` 并用均报 `BAD_REQUEST`；PASS。
- `TOOLS.md` 同步 `mode=turn`/`turn`/`bore_mm`/`section_mm`/`turning`；不新增工具/op，计数保持 **108 工具 / 125 op / 3 MCP / 17 op-only / 8 包**。验收：`python scripts/regression_ref_tools.py` PASS；`py_compile`、`scripts/contract.py --check` OK。

## [未发布] 2026-12-24（T7：`ref_trace` 孔组 patterns 推断）

- `packages/core/py/ops_ref.py`：新增 opt-in `patterns`（默认 false）与可选 `pattern_tol_mm`（默认自适应 `max(0.2, 2.5*px_mm)` mm）。对同一父轮廓内 `role=hole` 且 `type=circle` 的同径孔分桶：
  - `grid`：4 个同径孔构成轴对齐或旋转的 2×2 矩形孔组（校验四角/直角/中心对称，记录 `nx/ny/dx/dy/angle/max_error_mm`）；
  - `polar`：≥3 个同径孔近似圆周均布（复数向量法拟合圆心/节圆半径/首孔角，记录 `count/radius/start/start_deg/max_error_mm`）；
  - 位于父轮廓中心的同径孔不计入孔组推断；未命中的孔与超差孔组保持独立，**绝不删除或吸收原 `features[]` 孔**。
- 回包仅在 `patterns=true` 时新增 `patterns[]`（含 `kind/d/hole_ids/max_error_mm`）及匹配孔的 `pattern/pattern_id/pattern_index/pattern_of`；`plan` 同步带 `patterns` 与 `patterns=true` 假设说明；不传 `patterns` 时字段与旧版完全一致。
- `scripts/regression_ref_tools.py`：新增 T7 回归——4 孔板 → `grid`（110×80 mm，d≈12 mm）、6 孔法兰 → `polar`（count=6，radius≈55 mm，start≈0）、扰动一孔超差 → `patterns=[]` 且 4 孔全部保留独立、不传 `patterns` 不出现新字段；PASS。
- `TOOLS.md` 同步 `patterns`/`pattern_tol_mm` 与回包字段；不新增工具/op，计数保持 **108 工具 / 125 op / 3 MCP / 17 op-only / 8 包**。验收：`python scripts/regression_ref_tools.py` PASS；`py_compile`、`scripts/contract.py --check` OK。

## [未发布] 2026-12-24（T5+T6：`ref_trace` 透视校正/尺度标定 + 识图计划中间层）

- `packages/core/py/ops_ref.py`（T5）：新增 `span` 两点标定别名（支持 `{p1_px,p2_px,length_mm}` 与 `[x1,y1,x2,y2,length_mm]`，与 `scale` 互斥）；`_parse_scale_details` 统一解析并返回 `mm_per_px/mode/anchor_mm/note`。新增 `quad`（左上/右上/右下/左下四角）+ `face_size_mm`：校验角点在原图内、凸四边形/顺序、面积 >400 px²、宽高为正且比例 <60；纯 Python 解 8×8 单应矩阵，Pillow `PERSPECTIVE` + BICUBIC 校正到 1800 px 长边（四面留 100 px 边），`mm_per_px=max(W,H)/1800`；与 `crop`/`scale`/`span`/`seed_px` 互斥。
- 回包新增 `calibration:{mode:"quad"|"span"|"scale"|"none", quad_px, face_size_mm, mm_per_px, rectified_size_px, pixel_space:"rectified"|"original"}` 与顶层 `pixel_space`；`quad` 模式 `points_px`/`bbox_px` 为校正画布像素，`origin_px` 按校正画布坐标解释。旧无 `quad` 路径几何输出不变。
- `packages/core/py/ops_ref.py`（T6）：新增 `_build_ref_plan` 与回包 `plan`：`schema:"sw-forge.ref-plan.v1"`、`version:1`、`units:"mm"`、`mode:"reference"|"dimensioned"`、`source:{image,sha256,size_px,crop_px}`、`calibration`、`params`（`Scale` 带 `given|assumed` 来源；有参考锚点时加 `Ref`）、`assumptions`（默认 1 mm/px、分割阈值/极性、平滑/抽稀参数、quad 像素空间）、`unknowns`（厚度/背面/孔深/材料）、`features`（复用 T4 结果）。新增可选 `plan_out` 写完整 plan JSON；原 `out` 仍只写轮廓点列。
- `scripts/regression_ref_tools.py`：新增 T5/T6 回归——Pillow 1200×900 梯形 `quad` 校正后 100×60 mm 轮廓宽高误差 ≤0.5 mm、`calibration` 字段完整；`span` 五元数组标定 0.5 mm/px 后 200×100 px 矩形→100×50 mm；无标定默认 `reference` + `Scale assumed` + 假设/厚度 unknown；倒序/非凸/缺 `face_size_mm`/与 `crop`/`scale` 并用均报 `BAD_REQUEST`；`plan_out` JSON 与源图 sha256 校验；PASS。
- `TOOLS.md` 同步 `span`/`quad`/`face_size_mm`/`plan_out`/`calibration`/`pixel_space`/`plan`；不新增工具/op，计数保持 **108 工具 / 125 op / 3 MCP / 17 op-only / 8 包**。验收：`python scripts/regression_ref_tools.py` PASS；`py_compile`、`scripts/contract.py --check` OK。

## [未发布] 2026-12-24（T4：`ref_trace` 参数化轮廓拟合 + 内孔层级）

- `packages/core/py/ops_ref.py`：`ref_trace` 新增纯 Python 轮廓拟合与孔洞层级，不引入 OpenCV/Shapely。拟合顺序 `circle → slot → rect（含圆角 r 搜索）→ poly`，每项带 `fit:{rms_px,max_px}`；误差门槛由 `tolerance_px`（默认 1.8px）控制，复用 `_moore_boundary` / `_smooth_circular` 与最小面积外接矩形/凸包/圆角矩形 SDF 残差。孔洞在所选连通域 bbox 内取反做连通域，保留不触 bbox 边界的内部孔。
- 返回兼容旧字段 `points_mm` / `points_px` / `contours` / `out` / `preview_out`；新增 `features[]`（`id, role=outer|hole, parent_id, contour_id, type, x, y, w, h, d, r, angle, length, width, points, fit`，模型 mm）与 `contour_roles[]`（与 `features` 一一对应）、`feature_count` / `hole_count` / `tolerance_px`。`rect` 角度归一到 `(-45°,45°]`，`slot` 输出长轴 `angle`。
- `scripts/regression_ref_tools.py`：新增 `ref_trace` 离线回归（Pillow 动态画圆/矩形/圆角矩形/长圆槽/L 形多边形/带圆+方两孔的板件），断言基元类型、尺寸误差 ≤1px、孔洞 `role=hole` 与 `parent_id`、旧字段与 `out`/`preview_out` 兼容；PASS。
- `TOOLS.md` 同步 `ref_trace` 新参数与返回；不新增工具/op，计数保持 **108 工具 / 125 op / 3 MCP / 17 op-only / 8 包**。验收：`python scripts/regression_ref_tools.py` PASS；`scripts/contract.py --check` OK。
## [0.2.4] 2026-12-24（发版：12-21～12-24 未发布内容收口 + ForgeDock Agent 探针与切换）

- 八包、根 workspace `package.json` 与 `forge_server.VERSION` 统一 `0.2.3` → **`0.2.4`**，打 tag `v0.2.4`。
- 汇总 2026-12-21～12-24 的未发布改动：ForgeDock 新增 Agent 占用探针与切换页（注册心跳 + 进程扫描 + 锁 PID，支持切换与关闭连接）；ForgeDock 日志复盘修复；SW 端齿轮配合 `gear` / `gear_check`、扫描凸台 `twist`、STL 逆向反馈与草图局部轴显式化等。
- 发行包由 GitHub Actions `Release` 工作流从 tag `v0.2.4` 重新构建，包含完整 zip、稳定别名 zip、八个 npm tgz 与 SHA256SUMS.txt。

## [未发布] 2026-12-23（PhoneStands 逆向反馈：装配配合与只读检查修复）

- `packages/core/py/ops_assembly.py`：`assembly insert` 新增 `anchor:"origin"`（默认）按零件原点落到 `x/y/z`，校正 SolidWorks `AddComponent5` 自动按质心对齐导致传 0 落在 `-质心` 的问题；仍保留 `anchor:"centroid"` 走旧行为。回包 `component.atMm/requestedMm/anchor/placedBy` 如实反映实际位置。
- `ops_assembly.py`：`_apply_transform` 增加 `rotation_only` 校验；`assembly rotate` 对带配合件的成功判定改为只核旋转矩阵（残差 ≤0.2°），求解器沿约束重算的平移以 `repositionedBySolver/translationAdjustedMm/note` 透明回传，不再误报 `COM_ERROR：回读不符`。
- `ops_assembly.py`：`interference` 改从 `IInterference.Components` 属性取干涉对组件名（late-bound 下 `GetComponents2()/GetComponents()` 报 `<unknown>`），`pairs[].components` 恢复可用；干涉检查前快照顶层组件位姿与限位角度驱动值，检查后恢复并回传 `poseRestore`，避免只读检查触发半约束机构漂移。
- 新增 `assembly action=drive_angle`（`mate` + `angle_deg`，`clamp` 默认 true）：读取限位角度配合的 `MinimumAngle/MaximumAngle`，越界时钳制并返回 `status:"clamped"`；`clamp:false` 返回 `OUT_OF_RANGE` 不写入；写后回读与目标差 >0.05° 时恢复旧值并报 `DRIVE_REJECTED`，不再静默停在旧值。`mate_type=limit_angle` 创建回包同步 `driving.status/readbackOk`。
- `packages/core/py/shot.py`：`parse_quality` 接受 60~95 数值或 `low/medium/high` 预设（`high→95`、`medium→88`、`low→72`），修复 `view quality:"high"` 报 `int("high")`；`packages/core/lib/tools/inspect.js` 同步 `quality` 参数。
- `packages/core/py/work_card.py`：`save` 在仅草图阶段（0 实体、卡写 `solidCount>=1`）允许中间保存并标注 `intermediate:true`，不再误报 `MULTI_SOLID_VIOLATION`（`export` 与多实体冲突仍拒）。
- `packages/core/py/sw_com.py`：`select_plane` 在 `RefPlane.Select2` 回 False 时回退 `SelectByID2(name,"PLANE")`；实测窗口/命令状态偶发让特征对象选择失败，之前会误报 `选不中基准面 '上视基准面'`，现在按名字可选中。
- `packages/core/lib/tools/assembly.js`、`document.js`：schema 同步 `anchor/clamp/mate/drive_angle` 与 `rebind_doc/own_user_doc/plan/plan_digest/hash` 透传字段。未新增工具/op，计数不变。
- 验收：`py_compile`/`check-syntax.mjs`；`golden-regression.ps1` PASS。SW2024 实机：临时装配体 `insert anchor=origin` 实测落在请求 `[10,20,30]` mm；同心+右视重合的铰链件 `rotate 30°` 成功且回读 30°，求解器平移重算透明回传；干涉对组件名 `["PhoneStands_M_底座-1","PhoneStands_M_靠背-1"]` 正常；限位 `LimitAngle1` 请求 100°→`clamped` 85°、`clamp:false`→`OUT_OF_RANGE`；`quality:"high"` 出图成功。位姿快照恢复在 PhoneStands 上实测从 45° 漂移恢复到 0° 平铺。交付装配体文件 hash 未改动，临时测试件/开工卡已清理。

## [未发布] 2026-12-23（ForgeDock 日志复盘：帮助入口 / 路径归一 / 显示戳误拦 / 混合 op 守卫）

- `packages/core/py/sw_com.py`：`focus_doc` 路径匹配前归一化目标与已打开文档路径（合并重复分隔符、统一正反斜杠、`normpath`、大小写不敏感），修复 `C:\Temp\out\\PhoneStands...` 这类重复反斜杠明明文档已打开却报 `DOC_NOT_OPEN`。
- `packages/core/py/forge_server.py`：`op` 为 `--help` / `-h` / `help` 时返回用法信息，不再记 `UNKNOWN_OP`；`tools/sw-forge-bridge/sw.ps1` 增加 `--help/-h/help` 用法输出。
- `packages/core/py/doc_guard.py`：`is_write(op,args)` 支持按参数细分：`assembly` 的 `list/status/gear_check` 视为只读；`sketch_cleanup` 纳入写操作（`dry_run:true` 时只读，默认会删草图必须走写守卫）；`sketch_cleanup` 写删不再绕过身份绑定。
- `packages/core/py/forge_server.py`：非写 op 带 `rebind_doc` 时仅校验布尔格式并剥离（`export` 等只读导出不再报 `BAD_REQUEST`）；`plan/plan_digest` 仍只允许写 op。`doc_guard.begin_read_display/after_read_display` 记录 `capture/view` 前后的 `updateStamp`：若截前绑定仍匹配、只是视角/显示导致 stamp +2，则自动刷新绑定，避免截图后下一次写操作误报 `SW_INSTANCE_MISMATCH`；外部改动仍按原规则拦截。
- `apps/forge-dock/monitor.py`：同一次失败同时写入桥事件 `job_end` 与 op 流水账时，日志面板按 `(时间秒, op, code)` 只显示一条，不再成对刷红。
- 验收：`py_compile`、`contract.py --check` OK、`golden-regression.ps1` PASS；实机验证 `--help` 返回 usage、重复分隔符路径 `inspect` 成功、`export + rebind_doc` 成功、`assembly action=status` 只读成功、`sketch_cleanup` 读/写分支均成功、`capture` 后 `update_stamp 200→202` 绑定自动刷新且下一次 `save` 不带 `rebind_doc` 成功；`monitor` 合成双日志去重后仅 1 条。

## [未发布] 2026-12-23（T2：实体扫描凸台扭转参数 `twist` / `twist_angle_deg`）

- `packages/core/py/sw_com.py`：新增 `_sweep_twist_options(twist, twist_angle_deg)` 统一归一化（`True→8`、`False→0`，非 0 角度自动切 8，负数/非数字/NaN/Inf 报 `BAD_REQUEST`）；`sweep()` 改走 `IFeatureManager.InsertProtrusionSwept4` 20 参重载（`TwistCtrlOption` / `TwistAngle` 弧度），选择槽位先 `(1,4)` 再 `(0,0)`，无扭转时保留旧 11 参回退；创建后回读 `TwistControlType`/`GetTwistAngle`，不符即删新建特征报 `SWEEP_FAILED`；回包新增 `twist`/`twistAngleDeg`/`twistAngleRad`/`twistReadback`/`selectionMarks`。`build` 的 `sweep` 步透传 `twist`/`twist_angle_deg`（兼容 `twist_angle`/`twist_deg` 别名）；`sweep_cut` 同步改用 `_sweep_twist_options`，修复此前 `twist=true` 变成整数 1 的问题。
- `packages/feature/py/ops_feature.py`：`feat_sweep_cut` 改透传原始 `twist` 由 `sw_com._sweep_twist_options` 统一归一化；`packages/core/lib/tools/build.js`：`sweep` 步骤 schema 增加 `twist`（boolean/int）与 `twist_angle_deg`。`TOOLS.md`、`SKILL.md`、`references/troubleshooting.md`、`references/feature-edit.md`、`contract.json` 已同步；不新增工具/op，计数保持 **100 工具 / 117 op / 3 MCP / 17 只有 op**。
- 验收：新增离线回归 `scripts/regression_sweep_twist_t2.py`（4 组：参数归一化/20 参正向调用与回读/旧重载回退与失败回滚/`build` 步骤透传）PASS；`regression_sweep_edit_f5.py` PASS；`check-syntax.mjs`、`contract.py --check`、`/reload` 后 `golden-regression.ps1` 六链 PASS。**SW2024 SP0.1 实机**：12×4 矩形沿 Z 60 直线扫掠，无扭转体积 2880 mm³、bbox 12×4×60；`twist=8, 90°` 体积 2879.9444、bbox 12.7066×12.7708×60；`45°/180°/-90°` 几何与回读均随动。桥端到端 `build`（两张草图+sweep `twist:true, 90°`）成功，回读 `twistControlType=8`、`twistAngleDeg=90`；`feat_edit` 改 90°→45° 几何随动（bbox 12.7330×11.3424×60.3620）且回读 `45°`；非法 `twist=-1` 时 `atomic` 回滚新建草图 3，体积回到改前值。版本号未抬，仍按未发布记录。

## [未发布] 2026-12-23（STL 逆向反馈：草图局部轴显式化 + 网格导入限制字段）

- `sw_com.sketch()` 回包新增 `axes {origin_mm,u,v,n,convention,input2d}`：用 `_sketch_to_model` 把草图局部 +u/+v/+n 翻成模型方向，局部 `(a,b)` → 模型 = `origin_mm + a*u + b*v`；`input2d` 区分标准面（2D 按模型平面坐标）与自定义/偏移面（2D 按草图局部 u,v 直落）。`ref_plane()` 额外回 `axes`（`RefPlane.Transform` 的 u/v/n/origin_mm）。实测上视偏移面 v=(0,0,-1)、右视偏移面 u=(0,0,-1)，可提前发现镜像。SW2024 实机探针（上视基准面 + 上视偏移 30）：草图回包轴与拉伸后包围盒完全一致；探针件/开工卡已清。
- `packages/mesh/py/ops_mesh.py`：`mesh_import` 成功回包新增 `importForm`（`MacroFeature` / `MeshBody`）与 `meshPostProcessAvailable`；`LoadFile4` 失败错误码 1 补提示“同一 STL 可能已在 SW 中打开，先关掉原导入文档再重试”。同步更新 `docs/skills/sw-forge/references/sketch-datum.md`。实机验证：`mesh_import` 返回 `importForm=MacroFeature`、`meshPostProcessAvailable=false`，无网格体时提示仍保留。
- 未改工具/op 计数（仍 100 工具 / 117 op / 3 MCP / 17 只有 op）；版本号未抬。

## [未发布] 2026-12-23（T1：齿轮运动配合 + 相位干涉检查）

- `packages/core/py/ops_assembly.py`：`sw_forge_assembly` 的 `mate` 新增 `mate_type=gear`（SW2024 `AddMate5(kind=10)`）：a/b 必须是两组件圆柱面，必填 `driver_teeth`/`driven_teeth`（兼容 `teeth_a`/`teeth_b` 等别名）；`reverse`（等价 `flip`）写入 `AddMate5` Flip / `IGearMateFeatureData.Reverse`。建完立即 rebuild，经 `GetLastFeatureAdded`/`SelectByID2("齿轮配合N","MATE")` 回读 `IGearMateFeatureData` 的 `GearRatioNumerator`/`GearRatioDenominator`/`Reverse` 与两个引用组件；齿数比允许回读分子分母互换校验（实测传 `20/40` 回读 `40/20`），双固定/同组件/非圆柱面在创建前拒绝，回读不符或非 `MateGearDim` 时删除新建坏特征并报 `MATE_FAILED`。
- 新增 `assembly action=gear_check`：用现有角度配合 `phase_mate` 的 `D1@<phase_mate>` 驱动若干相位（`phases_deg` 或 `step_deg`+`samples`，默认 `0,15,30,45,60°`），逐相位重新取 `Parameter` 写角度并 rebuild，从 `Transform2` 算带符号旋转向量核对齿数比（`ratio_tolerance` 默认 1%，支持 `driver_component`/`driven_component` 指定，按 entity 顺序算期望比值），同时复用重构后的 `_interference_on_doc` 检查相对基线新增干涉（组件名在 late-bound 下缺失时按干涉对数量增量兜底），结束恢复初始相位并核对两轮位姿漂移（`restore:false` 可跳过）。干涉检查会污染同文档后续 `Select2` 选择状态，需在全部配合建完后调用。
- `packages/core/lib/tools/assembly.js`：schema/输出同步 `gear` mate 与 `gear_check` action，新增 `driver_teeth`/`driven_teeth`/`teeth_a`/`teeth_b`/`reverse`/`gear_mate`/`phase_mate`/`phases_deg`/`step_deg`/`samples`/`driver_component`/`driven_component`/`ratio_tolerance`/`restore`/`coincident`/`limit`。`TOOLS.md`、`SKILL.md` 高频坑、`references/troubleshooting.md`、`contract.json` 已同步；不新增工具/op，计数保持 **100 工具 / 117 op / 3 MCP / 17 只有 op**。
- 验收：新增离线回归 `scripts/regression_gear_mate_t1.py`（6 组：齿数解析/回读方向/期望比值/旋转向量/相位序列/新增干涉兜底）PASS；`check-syntax.mjs`、`contract.py --check`、`golden-regression.ps1` 六链与桥 `/reload` 后 HTTP `gear_check` PASS。**SW2024 SP0.1 实机**：两圆盘 r25/r50、20:40 齿轮配合建成 `齿轮配合1`/`MateGearDim`，回读 `num/den=40/20`、`entities=[gearA-1,gearB-1]`；角度配合驱动相位 `0/15/30/45°` 实测传动比稳定 `-0.5`（Reverse=False）/`+0.5`（Reverse=True），轨迹恢复初始相位且位姿漂移 `0.0`；保存重开后自动定位隐藏 `齿轮配合1` 并 `gear_check` 通过；带凸耳相位件在 `30°/45°` 与固定挡块新增干涉被判未通过且恢复相位；双固定/非圆柱面/缺齿数失败均不残留 `MateGearDim`。版本号未抬，仍按未发布记录。

## [未发布] 2026-12-23（Bug 上报包：离线 `bug_report` / `sw_forge_bug_report`，`.eml` 草稿 + 脱敏 zip）

- 新增 `packages/core/py/ops_bug.py`（op `bug_report`，core 包，offline，stable）与 `packages/core/lib/tools/bug.js`（工具 `sw_forge_bug_report`，stable，已注册进 core `index.js` 与 guide）；`forge_mcp._OFFLINE_OPS` 加入 `bug_report`，`support_levels.py` 登记两条 stable，契约同步为 **100 工具 / 117 op / 3 MCP / 17 只有 op**（core 45 工具 / 56 op）。
- `action=create` 收集标题/描述/复现步骤/预期/实际/严重级别/组件/op/错误码/错误信息/`reporterEmail`，附环境（版本/Python/OS）、桥 `/health`（1 s 超时，失败不挡报告）、最近 5 个 run 的失败 op 摘要、最近日志脱敏尾部；落 `$SW_FORGE_WORK\bugs\<bugId>\`：`report.md`、`report.json`、`bundle.zip`（`logs/` 放脱敏日志）、`bug_report.eml`、`mail.json`。`list`/`show` 查历史，`email` 可重出 `.eml` 或补填反馈人邮箱。
- 邮件是草稿不是自动发信：`.eml` 带 `X-Unsent:1`，由使用者本机邮件客户端打开确认后发出；收件人写死常量 `BUG_MAIL_TO_DEFAULT`（当前 `lancelotbruce@users.noreply.github.com`，本机可配置 `bug_mail_to` 或测试环境变量 `SW_FORGE_BUG_MAIL_TO` 覆盖，**入参不接受 `to`/`recipient`**）；`reporterEmail` 可选，填了写入正文与 `Reply-To`，不填正文留填写位；客户端不保存 SMTP 凭据。`open_mail` 仅调系统默认程序打开，失败只回提示。
- 脱敏覆盖 JSON 转义路径、盘符/UNC 路径、用户目录与用户名、邮箱、`token`/`password`/`secret`/`api_key`/`authorization` 与 `Bearer`；日志默认每文件尾部 80 行（`log_lines` 0–500），附件超过 15 MB 不内嵌并提示手动附。
- 验收：`scripts/regression_bug_report.py` 离线 9 组断言 PASS（create/固定收件人/脱敏/.eml 结构/list/show/email/无邮箱/非法邮箱/入参改收件人被拒）；`check-syntax.mjs` 122/122；`contract.py --check` OK；桥 `/reload` 后 `opCount=117`，HTTP 实测 `create`/`list`/`show`/`email` 通过，联调测试目录已清理；`golden-regression.ps1` 六链 PASS。未做真实外部电脑与真实邮件收发验证；版本仍 0.2.3，不抬版本号。

## [未发布] 2026-12-22（保存前强制重建，避免关闭/保存弹「重建并保存」模态框卡死）

- `sw_com.save_in_place` / `save_as` 保存前统一走 `_ensure_rebuilt_before_save(doc)`：**无条件先 `EditRebuild3`**（不依赖 `NeedsRebuild2`，实机失败薄壁切除后 `NeedsRebuild2=False` 但直接 `Save2` 仍弹模态框挂住），若重建失败或重建后仍待重建则返回 `REBUILD_FAILED` / `NEEDS_REBUILD` 并中止保存。另 `close_document(discard=False)` 遇到脏文档直接返回 `SAVE_BEFORE_CLOSE_REQUIRED`，不触发 CloseDoc 自动保存。**SW2024 实机**：失败薄壁切除后 `dirty=True / NeedsRebuild2=False`，`save_in_place` 379ms 成功落盘（旧行为挂死 >300s），随后关闭成功、无残留文档。

## [未发布] 2026-12-22（Q5：`loft` 垂直面矩形交互 / 实体面草图 / 上视尾草图前置检查）

- **`_sketch_frames()` 方向定死为模型→草图**（修正 R6-2 的双解释误配）：`ModelToSketchTransform.ArrayData` 前 9 个数列主序 3×3 `A`、后 3 个平移 `t`，草图原点在模型里=`-Aᵀ·t`、模型法向=`A` 第三行。实机 SW2024 复核：front 偏移 30 / top 偏移 25 / right 偏移 20 与实体上视面 y=15 的草图分别算出 (0,0,30)/(0,25,0)/(20,0,0)/(0,15,0)，与 `RefPlane.Transform.ArrayData` / 实体面 `Normal` 一致。旧实现多返回“草图→模型”假原点，曾让 y=15 的实体面草图 gap=0 误配到上视基准面 y=0；已删除假解释。
- **实体面草图放样实测可用**：`ISketch.GetReferenceEntity(byref)` 识别实体平面（LEntityType=2、`Normal` 可读、无 `GetTypeName2`），其 `ModelToSketchTransform` 仍可读。显式 `profiles` 直接放样成功：60×30×20 方块顶面 y=15 Ø12 → 基准面1(y=25) Ø6，体积 36659.633 = 36000 + 659.734 理论（误差 0.015%）。`planes` 只按 RefPlane 名单索引，不能直接按实体面选；同法向实体面草图偏移 >0.2 mm 配不上时抛 `LOFT_PROFILE_ON_FACE_UNSUPPORTED`，文案给出草图名/法向/偏移并提示改用 `profiles` 或建重合基准面（原“PlanarFace 无 Transform 故不支持”只针对 `IRefPlane.Transform`，结论作废）。
- **上视尾草图雷区前置检查**：`loft` 在清选择/放样前扫顶层未压缩草图（只走顶层 `GetNextFeature`，不递归子特征，毫秒级），若轮廓之外最后一张草图法向为 ±Y（上视方向），直接抛 `LOFT_TRAILING_TOP_SKETCH`，文案点明“挪到轮廓之前建 / 改前视或右视 / 只传 profiles 也绕不过”，不选对象、不重建、不改文档；上视草图建在轮廓之前正常放样（实机体积 6534.280）。
- **混合轮廓按面选实测通过**：前视 40×20 矩形 + 基准面1(z=40) Ø16 圆，`planes=["front","基准面1"]` → 单实体、`planeMatches` 两项 `normalDot=1.0 / gapMm=0.0`、体积 18780.880 mm³；垂直面矩形交互目标达成。
- 新增离线回归 `scripts/regression_loft_q5.py`（ModelToSketchTransform 三组真值、上视尾草图拦截/不误拦、实体面 `planes` 专用错误码、planes 成功路径）；PASS。`check-syntax.mjs` 119/119，`contract.py --check` 计数不变（96 工具 / 113 op / 3 MCP / 17 只有 op）。不新增工具/op，版本仍 0.2.3。

## [未发布] 2026-12-22（D8：`check_retention` 设计约束保留检查，只读 op）

- 新增 `packages/core/py/ops_retention.py` 注册只有 op 的 `check_retention`（core 54 op，走 `sw_op` / HTTP `/op`；必填/可选 `doc`，可选 `baseline`、`limit`；不改文档、不重建、不保存）。
- 口径：有效引用计数 = 未压缩特征的父级依赖边 + 健康外部文件引用 + 未压缩健康配合；遍历 `FirstFeature/GetNextFeature`、`GetParents` 统计特征树依赖；`ListExternalFileReferences2` 读取外部参考（状态 Broken/OutOfContext/Dangling 或磁盘文件缺失计入 `brokenRefs`）；装配遍历 `Component2.GetMates` 读配合错误码与配合实体 `ReferenceComponent`/`Reference` 是否丢失，并用 `Extension.GetWhatsWrong` 补齐配合/错误特征与来源特征名；`errorFeatures` 合并 `GetErrorCode2` 与 `GetWhatsWrong`（保留 code/codes、severity、sources）。
- 返回 `{ok, beforeCount, afterCount, deltaCount, counts, brokenMates[], brokenRefs[], errorFeatures[], newBrokenMates[], newBrokenRefs[], snapshot, warnings}`；无 `baseline` 时 `beforeCount=afterCount=当前有效总数`；传上次返回（整包或 `snapshot`、`baseline` 整数或引用名列表）时 `beforeCount` 取上次数并给出新增失效项；`data.ok` 仅在无失效配合/断链/错误特征时为 true（顶层 op `ok` 仍表示检查执行成功）。
- 离线回归 `scripts/regression_check_retention.py` 覆盖正常零件/装配、外部引用断链（缺失 + OutOfContext/Dangling）、失效配合与实体引用丢失、压缩配合忽略、`GetWhatsWrong` 兜底、baseline（整包/snapshot/整数/列表）、参数校验；PASS。
- 实机（SW2024 SP0.1）：正常零件（草图+拉伸）`ok=true / validTotal=4 / featureRefs=4`；正常装配 `ok=true / mates=1`；加冲突距离配合后 `ok=false / before=4 after=3 delta=-1 / brokenMates=[重合1(warn), 距离1(error)] / newBrokenMates=[重合1,距离1]`；外部引用文件缺失重开后 `ok=false / brokenRefs=[测试_retention_probe_01]`（OutOfContext + exists=false）。`contract.py --check` OK（96 工具 / 113 op / 3 MCP / 17 只有 op；op stable 105 / beta 7 / experimental 1），`check-syntax.mjs` 118/118。

## [未发布] 2026-12-22（G2+F10–F12+Q7：DFM JSON 规则包、特征编辑重建指引、发版纪律文档）

- **G2**：DFM 阈值检查改为可插拔 JSON 规则包（`packages/analysis/py/dfm/dfm_rules.py` + `rules/*.json`，active 包 `cnc`/`printability`/`sheet2d`，reserved 包 `edm`/`turning`）；`dfm_review` / `dfm_profiles` 支持 `rule_packs` 并返回 `rulePacks` / `effectiveRules`；JS 工具 schema 与文本输出同步；新增离线回归 `scripts/regression_dfm_rules.py` PASS。顶层 `status` 仍恒为 `review_required` / `blocked`。
- **F10–F12**：`feat_edit` 对镜像、分割线、投影曲线明确返回 `EDIT_NOT_SUPPORTED` + “非标量定义特征，请删除原特征后按新定义重建”；新增离线回归 `scripts/regression_feature_edit_unsupported.py` PASS。
- **Q7**：新增 `docs/RELEASE.md` 发版与版本号收口纪律，并在 `docs/CONVENTIONS.md` 第 7 节链接；平时只写 CHANGELOG `[未发布]`，不抬根/8 包 `package.json` 与 `forge_server.VERSION`。
- 验收：`contract.py --check` OK（96 工具 / 112 op / 3 MCP / 16 只有 op），`check-syntax.mjs` 118/118；本批无 SolidWorks 实机改动。

## [未发布] 2026-12-22（D7+S5+G3：selftest 端到端自检 + doctor.py 只读体检 + health_check/recover）

新增 `packages/core/py/health_checks.py`（纯标准库共享体检：Python 3.9+/64 位、pywin32、SLDWORKS.exe 位置与 PE 版本解析、`SldWorks.Application` COM ProgID、config.json、工作目录可写性、模板目录/文件计数；`--live` 时只用 HTTP 读桥 `/health` 与 `/op status`，不打开/关闭/清理任何 SW 文档、不写工作目录）与 `packages/core/py/ops_health.py`（3 个只有 op、stable 登记、加入 `_COM_BATCH_SKIP`）：`selftest`（离线体检 + COM 连接/版本门禁 + 只读文档读取 + `lookup_api` 索引 + CommandInProgress 可读性，当前无文档时不强建文档）、`health_check`（只读诊断：模态错误框、M4 marker stale/owner 存活、SW 版本门禁、CommandInProgress、各打开文档 `EnableGraphicsUpdate` 暂停项与 ActivityView，附 `before` 诊断与统一 `{checks:[{id,status,code,message,remediation}],summary}`）、`recover`（安全无损恢复：`dry_run` / `dismiss_dialogs` / `force`；仅当 M4 marker owner 子进程已退出或显式 `force` 才复位遗留 `CommandInProgress`、恢复所有打开文档 `EnableGraphicsUpdate=True` 并 `GraphicsRedraw2` 重绘；通过纯 Win32 `EnumWindows` + `QueryFullProcessImageNameW` 只关闭属于 `SLDWORKS.exe` 的可见 `#32770` 错误框；回报 before/after/actions/warnings/errors，失败保留 marker；不保存/不关闭/不删除文档、不改几何；owner 仍存活时 `force` 也不覆盖其批量标志）。`scripts/doctor.py` 支持 `--json` / `--live` / `--port`，退出码 0/1/2；`ops_doc.status` 追加只读 `hostVersion`（供 doctor --live 与诊断复用）。`sw_com.py` 新增 `_set_command_flag`（设置后短暂重试+回读，修掉外部置 True 后首次置 False 回读滞后的误报）并用于 command_batch / recover_stale_batch。`recorder.record_op` 对 `health_check/recover/selftest` 跳过收尾 `_doc_facts` 连接，保证 health_check 不触发 M4 自动恢复、真实只读。契约同步为 **96 工具 / 112 op / 3 MCP / 16 只有 op**（core 53 op；支持等级 op stable 104 / beta 7 / experimental 1，非 stable 仍 11）；README/TOOLS/SKILL/contract.json 已同步。验收：离线 doctor 7/7 ok（1.37s），故障场景错模板/不可写工作区均 fail+remediation；`--live` 10/10 ok（桥 112 op + SW 版本 32）；`selftest` 13/13 ok（475ms）、`health_check` 5/5 ok（无文档）；FakeSW 单测覆盖 dry_run/恢复/二次幂等/force 无 marker/owner 存活跳过/参数校验；SW2024 实机模拟 `CommandInProgress=True`+死子进程 marker：health_check 只读报 `com_state:SW_COM_COMMAND_IN_PROGRESS` + `batch_marker:STALE_BATCH_MARKER` 且检查后 flag/marker 未变，recover dry_run 不改，recover 实跑复位 False 并清 marker，复核 flag=False/marker 不存在；golden 六链 PASS；临时脚本已删。

## [未发布] 2026-12-22（S2+S6：工具支持等级单表 + 覆盖度报表 + 发现网关 pack/risk 过滤）

新增 `packages/core/py/support_levels.py`：`stable / beta / experimental / planned / deprecated` 五级单表，覆盖全部 96 工具 + 109 op（205 条，导入时校验结构；非 stable 必填 reason，deprecated 必填 since 且 replacement 必须指向表内现存项）。当前 non-stable 11 项：beta 10（`feat_edit`/`sw_feat_edit_feature`、`feat_flex`/`sw_feat_flex`、`feat_sweep_cut`/`sw_feat_sweep_cut`、`motion`、`win_frame`、`ref_trace`、`ref_overlay`）+ experimental 1（`mesh_to_surface`）。`scripts/contract.py` 读取单表并把 `support` 写入 `contract.json`（每条 tool/op + 顶层计数/非 stable 摘要），`--check` 强制全覆盖/无多余/原因/替代项校验，`--sync` 同步到 README / TOOLS / SKILL 的 `<!-- support-levels:... -->` 摘要块；新增只读 `scripts/coverage_report.py` 输出分包支持等级覆盖与 COM 引用文本近似（明确声明非类型库精确覆盖率）。`forge_server.run_op` 对非 stable op 成功回包非破坏性追加 `warning`（顶层 + `data.warning`，不改变 `ok`/`data` 主结构；失败回包不追加），`forge_mcp._run_op_payload` 保留该 warning。`forge_mcp.py` 的 `_catalog()` 为每项加 `package`/`risk`（复用 `doc_guard.is_write`）/`offline`/`support_level`；`sw_search_tools` 新增 `pack`（8 包）与 `risk`（any/read/write）过滤，先过滤再截断，deprecated 默认隐藏但精确按名可查；`sw_describe_tool` 附 `pack`/`package`/`risk`/`support_level`/`support` 详情。离线验收：结构错误（缺 reason/since/replacement/悬空替代）均报错、96+109 覆盖校验缺/多均失败、非 stable stub 回包含 warning、stable/失败不追加、risk=read 不返回写项、pack=feature 只回 feature、默认精确名顺序不变、deprecated 隐藏/精确名可查、MCP 回包保留 warning 全 PASS；不新增工具/op，契约仍 96 工具 / 109 op / 3 MCP / 13 op-only。

## [未发布] 2026-12-22（S1：短 `SKILL.md` + `references/` 按需分层）

`docs\skills\sw-forge\SKILL.md` 从 48,951 B 压到 14,984 B（≤16 KB 目标），只保留入口、铁律、标准工作流、场景路由、109 op 紧凑索引与高频坑速记；把完整 op 参数、失败回滚、实机坑迁入 `docs\skills\sw-forge\references\` 6 个主题文件：`sketch-datum.md` / `feature-edit.md` / `drawing.md` / `delivery-verify.md` / `troubleshooting.md` / `com-interfaces.md`（旧主文件技术条目逐条核对保留，`NOTES-internals.md` 仍不装机）。`scripts\install-skill.ps1` 改为目录同步：主 `SKILL.md` + `references\*.md` 逐文件 SHA-256 对比、复制复核并清理目标目录多余 references；`-DryRun` 可预览。`contract.py --check` OK（96 工具 / 109 op / 3 MCP / 13 op-only），装机副本哈希一致。不新增工具/op。

## [未发布] 2026-12-22（S4：`verify_delivery` 交付证据链 + `delivery_audit fresh_verify`）

新增只有 op 的 `verify_delivery`（`packages/core/py/ops_delivery.py`，走 `sw_op` / HTTP `/op`，写 op 必带 `doc`，仅零件）：`path` 省略时取当前文档并在最近 run 找该路径 save/export 回执；先比对盘上 size/mtime/sha256，与回执不符抛 `DELIVERY_STALE`、无回执抛 `DELIVERY_RECEIPT_MISSING`；`reopen:true` 先保存快照再关闭并 `OpenDoc6` 重开 `.sldprt`，比对体积/bbox/实体数/建模特征数/特征总数/`NeedsRebuild2`/`GetErrorCode2`/`geometry_diag`，不符抛 `DELIVERY_GEOMETRY_MISMATCH`（`exc.data` 仍带 receipt），核验回执写 `$SW_FORGE_WORK/logs/verify-receipts.json`（`SW_FORGE_VERIFY_RECEIPTS` 可覆盖）；`keep_open:false` 可在核验后关闭重开件，文档脏时拒绝关闭重开。`sw_com.py` 新增 `needs_rebuild` / `feature_errors`，`verify_delivery` 列入 COM 批量排除与 `doc_guard` 写 op；`recorder` 保留 save/export receipt 与 verify 摘要；`forge_server` 失败回包透传 `SwError.data`。`delivery_audit` 新增 `fresh_verify`：锚点 `max(最后几何 seq, 最后导出 seq)`，要求其后有成功且 verdict 为 pass/warn 的 `verify_delivery`，盘上文件仍存在且 size/sha256 与核验回执一致，否则追加 `DELIVERY_STALE` blocker。**SW2024 SP0.1 实机**：40×30×10 方块 `save hash=true` 后 `verify_delivery reopen:true`（26.8 s，超 25 s 回 pending 后轮询 `/job`）verdict pass、全部 checks fresh、`delivery_audit fresh_verify=fresh`；关闭后在文件尾追加 1 字节 → `delivery_audit` fail + `DELIVERY_STALE`，`verify_delivery reopen:false` 抛 `DELIVERY_STALE`；恢复原字节后 PASS；改几何未存 → audit 报 `GEOMETRY_UNSAVED + DELIVERY_STALE`，重新保存并 `reopen:true keep_open:false` 恢复 pass。离线 stub 单测 13 项 PASS；golden 六链 PASS、`contract.py --check` OK、语法 114/114。不新增注册工具（96 工具 / 109 op / 3 MCP / 13 只有 op）。

## [未发布] 2026-12-22（Q13：`param_set` 多配置逐配置读写/回滚共用 helper）

`packages/core/py/sw_com.py` 新增配置常量 `SW_SET_THIS_CONFIG=1` / `SW_SET_ALL_CONFIGS=2` / `SW_SET_SPECIFIC_CONFIG=3` 与共用 helper：`doc_configs(doc)`、`config_variant(name)`、`read_dim_config_si(dim, config_name, active_name)`（优先 `GetSystemValue2`，活动配置为空时回退 `SystemValue`）、`write_dim_config_si(dim, value_si, config_name, which, config_names)`（指定配置走 `SET_SPECIFIC_CONFIG=3`）。`packages/feature/py/ops_feature.py`（Q9）与 `packages/param/py/ops_param.py`（Q13）统一改走这四个 helper，消除两处各写一套配置读写的漂移；不新增工具/op，契约计数不变（96 / 108 / 3 / 12）。`param_set` 侧修复与实机验收见 `packages/param/CHANGELOG.md` 顶部与 `docs/skills/sw-forge/NOTES-internals.md`。

## [未发布] 2026-12-22（Q3：`hole_wizard` 真向导补齐普通孔 / 柱锥沉盲孔 / 两侧贯通）

`packages/feature/py/ops_hole_wizard.py` 收口 Q3：柱/锥沉/普通孔的 `through` / `through_both` / `blind` 全部走真 `HoleWzd`（`engine=toolbox-wizard`），不再对 `type=hole`、沉孔盲孔、`through_both` 强制几何等效。根因是 `HoleWizard5` 的 `Value1..Value12` 未传钻尖角（柱/锥沉 Value5、普通孔 Value2）：`blind`/`through_both` 须显式传 118°（弧度），`through` 保持 0；`fit` 写入 Value4（柱/锥沉）或 Value1（普通孔）；显式 `cb_dia_mm`/`cb_depth_mm`/`cs_angle_deg` 传对应值，否则 0 交 Toolbox 查表。`type=hole` 默认紧固件改 356（螺钉间隙，size=M6）；355/708 是直径规格表只认 `Øx.x`（新增归一 6.6/Ø6.60→Ø6.6，给 M6 报 `BAD_REQUEST` 并提示默认 356）；357 仍为 M 规格；`force_geometry=true` 与 `fallback` 回落保留。SW2024 SP0.1 实机：120×80×20 方块 13 个 `type×end` 组合（柱沉/锥沉 M8、hole 356/357/355）全部 `engine=toolbox-wizard`、最终 `HoleWzd=13`/单实体/体积 177311.078 mm³，覆盖 `fit`/沉头显式值/非法 355+M6/`force_geometry` 用例全通过；新增 `scripts/regression_hole_wizard_q3.py` 实机回归 PASS（18 次调用、17 HoleWzd + 1 几何回落、最终体积 172339.930 mm³，临时件/开工卡自动清理）；`/reload` 后 golden 六链 PASS、`contract.py --check` OK、语法 114/114；不新增工具/op（96 / 108 / 3 / 12）。细节与实机数据见 `packages/feature/CHANGELOG.md` 顶部 Q3 条目。

## [未发布] 2026-12-22（Q1：文档预算守卫真机拦截验收，无代码改动）

SW2024 SP0.1 实机（`/reload` 复位连续计数；用户当前 2 个吊钩文档保留未关闭）：连续裸 `new` ×10 → #1 新建空白件、#2 复用同空白件成功，#3–#10 全回 `DOC_BUDGET_REPEAT_NEW`，`#3` 的 `_reclaim` 自动收回 1 个未保存空白件，docCount 维持 2；命名 `new {name}` ×10 → 仅 `Q1_New_01`/`Q1_New_02` 成功（docCount 2→4），其余 8 次同码拒绝。`_reclaim` 先存后关实测：未命名件 `零件57` 建 20×10×5 实体（solids=1, dirty=true）+ 强制 `new` 得 `零件58`，第 3 次 `new` 被拦后自动落盘 `work\out\零件57-20261222-002056.SLDPRT`（61068 B）再关闭两件，回包含“已自动收回 2 个…先存了 1 个”。连续 `open` 30 个临时副本（基线 2 个用户文档）：23 成功、第 24 个起 `DOC_BUDGET_TOTAL`（当前 25/上限 25，`force` 同拒）共 7 拒，总数锁定 25，空基线等价第 26 个被拒。测试副本/回收件/卡片/归属条目均已清，最终 docCount=2；无代码变更，文档计数同步优化清单（待做 23 / 已完成 45，Q1 移入 5.3）。

## [未发布] 2026-12-21（R6-2：`loft` 可按基准面选轮廓 + 上视草图雷区）

`packages/core/py/sw_com.py` 的 `loft` 新增 `planes`（build 步骤字段 `planes`，JS 侧 `sw_forge_build` 的 `planes` 已加 schema）：给一串基准面（`front/top/right` 短键或「基准面1」这类全名），按面自动挑**落在该面上**的草图，顺序即放样顺序；优先级 `profiles` > `planes` > 最后两张。判定靠新增 `_sketch_frames()` 读 `ProfileFeature.GetSpecificFeature2 → ISketch.ModelToSketchTransform.ArrayData`（不用进草图），`_plane_by_key()` 在**一次** `tree_items()` 结果里按名字/短键找 RefPlane，`ref_plane_axes()` 取面法向与原点；匹配条件：|法向点积| ≥ 0.9999 且草图原点沿面法向的距离 ≤ 0.2 mm。回包新增 `pickedBy:"plane-match"` 与 `planeMatches[{plane, sketch, normalDot, gapMm}]`；失败码 `LOFT_PLANE_NOT_FOUND` / `LOFT_PLANE_NO_AXES` / `LOFT_PROFILE_NOT_ON_PLANE` / `LOFT_PROFILE_DUPLICATE` / `LOFT_PROFILE_UNREADABLE` 都把树里草图与面法向列出来。`ModelToSketchTransform` 的**方向约定没定死**（名字是 model→sketch，但实测偏移面按字面算出的原点是负的），所以 `_sketch_frames` 同时返回两种解释，匹配时都试。

同时修掉一个把几何错误伪装成"轮廓不合格"的坑：放样前用 `_selection_count()`（`SelectionManager.GetSelectedObjectCount2(-1)`）核对选择集点数必须等于轮廓数，不等就重选再核，仍不等报 `SELECT_FAILED` 并说明"刚建完的草图还挂着"；`InsertProtrusionBlend2` 回 None 时先 `EditRebuild3` 重选重试一次（回包带 `retriedAfterRebuild`），仍失败才报 `LOFT_FAILED`，文案里带选择集点数与已知雷区。

实机验收（SW2024 SP0.1，测试件 `测试_probe_loft_*`，卡片体积 4900.885 / 6534.51 mm³，容差 2~3%）：①前视 Ø20 + 基准面1(z=30) Ø8 按面选 → `planeMatches` 两项 `normalDot=1.0`、`gapMm=0.0`，体积 **4900.585**；②同一件里另建上视 Ø10 诱饵草图（插在最后），`planes=["front","基准面1"]` 仍只选 `草图1/草图2`；③上视 Ø20 + 上视偏移 40 的 Ø8 按面选 → 体积 **6534.280**（沿 Y 方向同样成立）；④同件上视草图插在**最后**时，显式 profiles 也会 `LOFT_FAILED`（选择集确实是 2 个、重建重试无效），把该草图挪到轮廓之前建则正常——已写进报错文案。未做：草图落在**实体平面**上（`PlanarFace` 无 `Transform`，按面选不支持，报错里说明）；矩形轮廓混合放样仍未验（对应优化清单 Q5）。不新增工具/op，契约计数不变（96 / 108 / 3 / 12）；golden 六链 PASS，`contract.py --check` OK。

## [未发布] 2026-12-21（M4：`ISldWorks.CommandInProgress` 批量标志 + 写时暂停图形刷新）

`packages/core/py/sw_com.py` 新增线程本地 `command_batch(sw, doc=None, pause_graphics=False, op="")`、`recover_stale_batch(sw)`、`begin_op_batch` / `end_op_batch`、`com_batch_enabled` / `com_pause_graphics_enabled`、`batch_applicable`；`connect()` 统一收口到 `_finish_connect`（首次取到 SW 实例后先清陈旧标记，再进入 handler 预登记批量）。批内把 `ISldWorks.CommandInProgress` 置 True（若外部已为 True 则不抢、不覆盖）；写 op 同时把目标文档 `ActiveView.EnableGraphicsUpdate` 置 False，结束时恢复调 `GraphicsRedraw2()` 重绘；若进入前视图已由外部暂停则不接管不恢复。正常/异常退出均恢复并回读，恢复失败抛 `SW_COM_RESTORE_FAILED`、进入失败抛 `SW_COM_BATCH_FAILED`（`forge_server._NON_RETRYABLE_HINTS` 已加提示）。桥超时硬杀子进程来不及走 finally：进入批量前原子写 `$SW_FORGE_WORK\logs\com-batch-active.json`（`SW_FORGE_COM_BATCH_FILE` 可覆盖，含 version/childPid/swPid/op/started），正常退出删除；恢复失败保留；下一个子进程 `connect()` 时若 marker 写入进程 pid 已死则回读并把遗留 `CommandInProgress=True` 复位后删 marker，写入进程仍活着则跳过。默认开启，`SW_FORGE_COM_BATCH=0` 关闭批量、`SW_FORGE_COM_PAUSE_GRAPHICS=0` 关闭写时暂停；离线/文件生命周期/视口/运动/工程图等 op 排除（`new/open/close/dev_new/dev_close/save/export/mesh_import/view/capture/section/ref_geometry/motion/win_frame/drawing*/dwg_*` 与 `_COM_BATCH_SKIP` 清单），其余 `status`/`inspect`/`census`/`param_*`/`build`/`feat_*` 等走批量。`forge_server.run_op` 写分支 `begin_op_batch(op, doc=_plan_doc, pause_graphics=True)`、读分支 `begin_op_batch(op, doc=None, pause_graphics=False)`，`try/finally: end_op_batch()`。不新增工具/op，契约计数不变（96 / 108 / 3 / 12）。验收（SW2024 SP0.1 + Python 3.12）：离线 FakeSW 单测覆盖开关/回读、异常恢复、外部占用不抢、恢复失败抛 `SW_COM_RESTORE_FAILED` 并留 marker、后续 `recover_stale_batch` 清掉、嵌套共享；重载后 golden 六链 PASS；真实 A/B（临时件 80×60×5 底板 + 3 个 φ16 凸台，单实体体积 27015.9289/35811.6812 mm³，6 轮交替）：`param_set`（改 4 个拉伸深度）中位 2443.07→1812.32 ms（1.35×），`inspect{features:true}` 4652.83→521.75 ms（8.92×），每次 op 后 `CommandInProgress=False` 且无 marker；真实图形刷新探针 `EnableGraphicsUpdate` `True→False→True`；异常 `feat_edit` 不存在特征回 `NOT_FOUND` 后标志/标记已清；5 s 预算强杀 24 组草图+拉伸 `build` 后 `CommandInProgress=True`+marker 残留，下一次 `status` 新子进程 pid 49792 连接时自动恢复为 False 并删 marker。临时测试件/卡片/脚本已清，`doc-bindings.json` 为空，SW 最终 `CommandInProgress=False`、无 marker。

## [未发布] 2026-12-21（M3：目标身份绑定 PID / configuration / update_stamp）

新增写操作目标身份层（`packages/core/py/doc_guard.py`）：在 K1 的 path+size/mtime 指纹与 `own_user_doc` 之外，首次写某文档时把当前 COM 实例 PID（`ISldWorks.GetProcessID`，新增 `sw_com.sw_process_id`）、活动配置名（`doc_config`）、更新戳（`IModelDoc2.GetUpdateStamp`，新增 `sw_com.doc_update_stamp`）绑定到 `$SW_FORGE_WORK\doc-bindings.json`（`SW_FORGE_DOC_BINDINGS` 可改；未命名件按标题存进程内存）；之后每次写前核对，任一字段变化抛 `SW_INSTANCE_MISMATCH`（`blocked:true` / `retryable:false`），不自动改连前台或其他实例。确认写当前目标可在写 op 加控制字段 `rebind_doc:true`（由 `doc_guard.split_args` 在 handler 前剥离，仅写 op 合法，不进 handler/plan_digest）；写成功后 `after_op` 刷新绑定与盘上指纹，`dev_close` 关闭/删除测试件时调用 `doc_guard.forget(path)` 清绑定。`sw_com.get_status()` / `status` 回包新增 `document.processId` / `document.configuration` / `document.updateStamp`（无文档时 `instance.processId`）；`plan_gate.doc_binder` 纳入 `identity`，预检回包新增 `docIdentity`，预检后模型被更新提交旧摘要报 `PLAN_DIGEST_MISMATCH`；新增非重试提示 `SW_INSTANCE_MISMATCH` / `SW_DOCUMENT_STATE_UNAVAILABLE`。不新增工具/op，契约不变（96 工具 / 108 op / 3 MCP / 12 只有 op）。实机验收（SW2024 SP0.1，临时件 `测试_M3身份绑定_01`）：`status` 显示 processId=39504 / configuration=默认 / updateStamp=140；首次 build 成功绑定 updateStamp=142，后续写不再误拦；外部 `ShowConfiguration2("默认")` 切配置后写 op 被 `SW_INSTANCE_MISMATCH` 拦截（configuration 绑定=Cfg2 当前=默认），`rebind_doc:true` 重绑成功；外部直接改尺寸令 update_stamp 142→144 后写 op 被 `SW_INSTANCE_MISMATCH` 拦截（update_stamp 绑定=142 当前=144）；账本模拟 PID 漂移 99999→39504 经 `/reload` 后同样拦截并可重绑；`plan:true` 预检带 identity，模型写后 update_stamp 146→148 提交旧 digest 报 `PLAN_DIGEST_MISMATCH`；测试件/卡片已删，golden 六链 PASS、`contract.py --check` OK、语法 114/114。

## [未发布] 2026-12-21（M2：写 op 计划预检 + `plan_digest` 两步提交最小版）

新增 `packages/core/py/plan_gate.py`，由 `forge_server.run_op` 的写操作派发点统一接入（仅 `doc_guard.is_write(op)`）：显式 `plan:true` 只跑文档守卫 + `work_card.begin` 预检 + 静态参数校验（`build` 校验 steps 非空/≤60/步 op/草图非空与草图名），不调用 handler、不保存、不触发几何断言与成功后的 `doc_guard.after_op` / 归属簿记账；返回 `{plan:true, plan_digest, doc, docFingerprint, docIdentity, checks, summary}`。`plan_digest` 为 sha256（op + 规范化 args + 目标文档 ref/title/path/盘上 size+mtime_ns + M3 身份 `{processId, configuration, updateStamp}`），提交时同一 op/同 args（去掉 plan）加 `plan_digest`，参数、步骤顺序或目标变化即 `PLAN_DIGEST_MISMATCH` 且不执行；`plan` 与 `plan_digest` 同给、读 op 带控制字段均 `BAD_REQUEST`；不带控制字段的旧调用完全走原路径。`recorder.py` 计划预检/计划闸门拒绝不展开 `build` 的 step 行，并在 op 摘要中记 `plan/planDigest` 前缀。`forge_mcp.py` 的 `sw_build` schema/映射与 `packages/core/lib/tools/build.js` 的 `sw_forge_build` 增加 `plan`/`plan_digest` 并渲染预检结果；其余写 op 通过 `/op` / `sw_op` 通用可用。不新增工具/op，契约计数不变（96 工具 / 108 op / 3 MCP / 12 只有 op）。实机验收（SW2024 SP0.1，临时件 `测试_测试_M2计划预检_01_01`）：预检前后 solids=0 / modelingFeatureCount=4 / sketches=0 / 文件 size=41290 / mtime 完全不变；原样提交成功 solids 0→1、modelingFeatureCount 4→5、sketch 0→1、文件 size/mtime 不变；depth=20 预检后改 depth=21 提交被拒 `PLAN_DIGEST_MISMATCH` 且体积仍 785.398 mm³，同 digest 按 depth=20 提交成功体积 1570.796 mm³；缺开工卡时预检提前 `NO_WORK_CARD`；`feat_edit` 经统一闸门 `plan:true` 预检返回 digest 且体积不变；测试件与卡片已删；重载后 golden 六链 PASS、`contract.py --check` OK、语法 114/114。

## [未发布] 2026-12-21（F9：`sw_feat` MCP 描述同步异型孔向导编辑）

`packages/core/py/forge_mcp.py` 的 `sw_feat` 描述补 `edit` 对异型孔向导（`HoleWzd`：`size`/`diameter`/`depth`/`thread_depth`/`counterbore_*`/`countersink_*`，走 `IWizardHoleFeatureData2`+`ModifyDefinition`，仅 scope=current，规格变更可能重命名返回 `featureAfter`，`thread_depth` 可能被 SW 限幅并回读失败回滚）的字段与限制；不新增工具/op，契约计数仍 96 工具 / 108 op / 3 MCP / 12 只有 op。实现与实机验收见 `packages/feature/CHANGELOG.md` 顶部 F9 条目。

## [未发布] 2026-12-21（F8：`sw_feat` MCP 描述同步螺旋线编辑）

`packages/core/py/forge_mcp.py` 的 `sw_feat` 描述补 `edit` 对螺旋线/涡状线（`Helix`：`height`/`height_mm`、`pitch`/`pitch_mm`、`revolutions`/`revolution`/`rev`/`turns`，走 `HelixFeatureData`+`ModifyDefinition`，涡状线无高度，仅 `scope=current`）的字段与限制；不新增工具/op，契约计数仍 96 工具 / 108 op / 3 MCP / 12 只有 op。实现与实机验收见 `packages/feature/CHANGELOG.md` 顶部 F8 条目。

## [未发布] 2026-12-21（D5 撤销/重做 + D6 文件级重命名）

- **D5 撤销/重做**：新增 `packages/core/py/ops_history.py`（op `undo`/`redo`）与 `packages/core/lib/tools/history.js`（`sw_forge_undo`/`sw_forge_redo`），接入 `doc_guard._WRITE_EXACT`（必带 `doc`，在线程外写 op 同样经过开工卡/几何快照记录，但不强制新建特征）。`steps` 只收 1–50 整数；调 `IModelDoc2.EditUndo2(Int32)` / `EditRedo2(Int32)`，回执行前后快照（特征数/实体数/体积/面积/重心/包围盒/末端特征）、`changed`/`changedFields`/`delta` 与 `geom`。SW2024 SP0.1 实测：空栈或超栈深不抛异常、返回 None，故 `changed=false` 时附 `NO_CHANGE` warning，不假装成功；实机 40×30×10 凸台 + Ø10 深 4 切除（22 特征 11685.84 mm³）undo 1 → 21 特征 12000 mm³，undo 2 → 19 特征 0 实体，空栈再 undo changed=false，redo 对称恢复；缺 doc 报 `DOC_REQUIRED`，steps 0/51/非整数报 `BAD_REQUEST`。
- **D6 文件级重命名**：`packages/core/py/ops_files.py` 新增离线 op `file_rename`，`packages/core/lib/tools/files.js` 新增 `sw_forge_file_rename`；`source`+`target` 或 `source`+`newName`，默认拒绝覆盖已有目标（`overwrite:true` 才覆盖），`dryRun` 只预检，拒绝目录源、目标目录不存在、未知参数；错误码 `FILE_NOT_FOUND`/`FILE_EXISTS`/`DIR_NOT_FOUND`/`FILE_LOCKED`/`CROSS_DEVICE`/`RENAME_FAILED`。实机：SW 打开测试件时改名被拒 `FILE_LOCKED`，关闭后改名成功（66523 B、mtime 不变、旧路径消失、`file_index search` 立即可见、重新打开体积 4800 mm³ 与特征树一致）；另验证覆盖、大小写改名、防覆盖与 dryRun。
- 契约同步：工具 96（core 43）/ op 108 / MCP 3 / 只有 op 12；`contract.py --check`、`node scripts/check-syntax.mjs`、golden 六链通过；临时测试件与开工卡已清理。

## [未发布] 2026-12-21（F6：`sw_feat` MCP 描述同步圆顶编辑）

`packages/core/py/forge_mcp.py` 的 `sw_feat` 描述补 `edit` 对圆顶（`Dome`：`height`/`height_mm`，mm，写 D1）的字段及“仅改圆顶高度，反向/椭圆/目标面需重建”限制；不新增工具/op，契约计数仍 93 工具 / 105 op / 3 MCP / 12 只有 op。实现与实机验收见 `packages/feature/CHANGELOG.md` 顶部 F6 条目。

## [未发布] 2026-12-21（F2：`sw_feat` MCP 描述同步阵列编辑）

`packages/core/py/forge_mcp.py` 的 `sw_feat` 描述补 `edit` 对线性阵列（`LPattern`：`count`/`instances`、`spacing_mm`/`spacing`）与圆周阵列（`CirPattern`：`count`/`instances`、`total_angle_deg`/`angle_deg`/`angle`）的字段及“方向/轴/翻转/等分/几何图案需重建”限制；不新增工具/op，契约计数仍 93 工具 / 105 op / 3 MCP / 12 只有 op。实现与实机验收见 `packages/feature/CHANGELOG.md` 顶部 F2 条目。

## [未发布] 2026-12-21（F1：`sw_feat` MCP 描述同步拔模编辑）

`packages/core/py/forge_mcp.py` 的 `sw_feat` 描述补 `edit` 对 `Draft` 的 `angle/angle_deg`（度，范围 (0,90)，仅改拔模角，方向/中性面需重建）；不新增工具/op，契约计数仍 93 工具 / 105 op / 3 MCP / 12 只有 op。实现与实机验收见 `packages/feature/CHANGELOG.md` 顶部 F1 条目。

## [未发布] 2026-12-21（D4：实体布尔运算 op `combine`）

新增 core `packages/core/py/ops_combine.py`（`OPS={"combine": combine}`，只有 op、未注册 JS 工具，走 `sw_op`/HTTP `/op`，必带 `doc`，仅零件），并接入写守卫 `doc_guard` 与几何断言 `geom_assert`（`work_card` 的 `combine` 登记已写入工作区并行文件，随该队列提交）。契约同步：op 与只有 op 各 +1（工具数与 MCP 入口数不变，以 `contract.py --sync` 为准）。

- **接口**：`operation`=add 合并 / subtract 差 / common 交（兼容 `merge/union/cut/intersect` 及中文别名）；`main` 主实体选择器（实体名或 1 起始序号，缺省取体积最大实体）；`tools` 工具体选择器数组（缺省取除主实体外全部实体）；可选 `name` 改组合特征名。回包 `feature`/`featureType`/`mainBody`/`toolBodies`/`bodyCountBefore`/`After`/`bodiesAfter`/`volumeBefore`/`After`/`Delta`/`featureCountBefore`/`After`/`created`/`geom`。错误码：`BAD_REQUEST`（缺/非法 operation、tools 为空或含主实体、主实体不存在/重名）、`NEED_MULTI_BODY`（不足 2 实体）、`NO_SOLID_BODY`、`WRONG_DOC_TYPE`、`COMBINE_EMPTY`、`COMBINE_FAILED`。
- **实机 API 结论（SW2024 SP0.1）**：`IFeatureManager.InsertCombineFeature(OperationType, MainBody, ToolVar)` 首参是 **`swBodyOperationType_e`**（`SWBODYADD=15903` / `SWBODYCUT=15902` / `SWBODYINTERSECT=15901`），不是 `swCombineBodiesOperationType_e`（Add=0/Subtract=1/Common=2 仅用于 `ICombineBodiesFeatureData` 回读）。Add/Common 的 `MainBody` 传空 DISPATCH（`sw_com.empty_dispatch()`，Python `None` 会被早期绑定拒为类型不匹配），主实体+全部工具体放进 `ToolVar`；Subtract 的 `MainBody` 传主实体 IBody2，`ToolVar` 只放工具体；`ToolVar` 有效形态为 `VARIANT(VT_ARRAY|VT_DISPATCH, [body._oleobj_, ...])`。`IBody2.GetMassProperties(1.0)[3] × 1e9` 为实体体积 mm³。
- **实机坑与回滚**：Subtract 工具体与主实体完全不相交时，SW 仍会建出 `CombineBodies` 并把工具体直接吃掉（总容积减少工具体积、实体数 -1，主实体本身体积不变），已按结果实体体积检测并 `EditDelete` 回滚特征、抛 `COMBINE_EMPTY`；Common 不相交时 `InsertCombineFeature` 返回 None、不建特征，抛 `COMBINE_FAILED` 且文档无改动（几何/特征数保持）。
- **实机验收（SW2024 SP0.1，桥 `/op`，4 件临时多实体件）**：
  - Add：3 个 40×40×20 方块 96000 mm³ → 不传 main/tools 默认合并为 1 实体 64000 mm³，bbox 60×20×60，`组合1`/`CombineBodies`，geom `features=+1/solids=-2`；单实体再调报 `NEED_MULTI_BODY`。
  - Subtract/Common：3 实体 48000+32000+8000=88000 → subtract main `凸台-拉伸1` tools[`凸台-拉伸2`] 得 `组合1:24000`+`凸台-拉伸3:8000`（总 32000），再 common main `组合1` tools[`凸台-拉伸3`] 得 `组合2:8000`（总量 8000）；多工具体 subtract main `凸台-拉伸1` tools[`凸台-拉伸2`,`凸台-拉伸3`] + `name:"布尔_差"` → 实体 4→2、总 104000→24000，改名生效。参数错误分支 `BAD_REQUEST` / `BODY_NOT_FOUND`（含实体清单）均通过。
  - 空结果：不相交 subtract 四件 32000+8000=40000 → `COMBINE_EMPTY` 且回滚成功（`inspect` 仍 2 实体 / 40000 mm³、`modelingFeatureCount` 还原）；不相交 common → `COMBINE_FAILED` 且文档保持 2 实体 / 40000 mm³ / `modelingFeatureCount=6`。
- 重载后 `golden-regression.ps1 -ResetGate` 六步全 PASS，`contract.py --check` OK；测试件与开工卡已关闭删除。

## [未发布] 2026-12-21（D1：装配位姿 `assembly` 扩 `move` / `rotate` / `explode` / `replace` / `remove`）

不新增工具/op，`sw_forge_assembly` 扩 5 个 action（`packages/core/py/ops_assembly.py` + `lib/tools/assembly.js`），契约只同步 `assembly` 描述。`move`/`rotate` 默认只动浮动件，固定件要求先 `float`；`explode` 默认 `AutoExplode` 新建并显示，已有视图默认复用；`replace` 校验位姿保持；`remove` 支持单个与批量。

- **实机验收（SW2024 SP0.1，桥 `/op`，4 件临时装配：固定底座 + 浮动滑块/销钉/盖板）**：
  - `move` 相对 `dx:10,dy:-5,dz:3`：`40,0,15 → 50,-5,18`，残差 `0,0,0`；绝对 `x:45 → 45,-5,18`；固定底座被拒 `BAD_REQUEST`；`float` 后移动、`fix` 恢复通过。
  - `rotate`：z +90° 回读 `actualDeg=90 residual=0`；x +30° 回读 30°；y −45° 回读 `315°`（等价 −45°，残差 0），位置不变；均由 `SetTransformAndSolve3` 生效。
  - `explode`：`AutoExplode` 创建 `爆炸视图1`（count 0→1，`isExploded:true`），销钉 z `10→54.2`、底座 z `-5→83.39`；`show:false` 复用视图收拢，位置还原、`isExploded:false`；不存在的 `view` 回 `BAD_REQUEST`。
  - `replace`：盖板→销钉、滑块→盖板均 `countBefore=countAfter=4`、`positionPreserved:true`、位姿偏差 `0mm/0deg`，新件落在原位（`60,0,15` / `45,-5,18`）；替换成当前同文件回 `BAD_REQUEST`。
  - `remove`：单个 `4→3`；批量两个 `3→1`；不存在的组件回 `BAD_REQUEST`。
- **实机修 bug**：`IComponent2.Select4(Append, SelectData, ShowPopup)` 的 `SelectData` 必须传空 DISPATCH；`_select_one` 原先传 `None` 导致 `replace`/`remove`（及 `fix`/`float`）选不中组件，改用 `sw_com.empty_dispatch()` 后通过。
- 测试装配/零件与临时开工卡已关闭删除清理。

## [未发布] 2026-12-21（离线队列：M5 收口 / M1 工具发现网关 / D6 只读文件索引 / M6 版本门禁 / G5 交付审计）

本轮全部离线完成，**未启动或连接 SolidWorks**。契约同步：工具 **93**（core 40）/ op **104** / MCP 发现入口 **3**（`SW_FORGE_MCP_DISCOVERY=full` 可回退旧 8 工具直出）/ 只有 op **11**（不变）；`contract.py --check` OK、`check-syntax.mjs` 110/110 通过。

- **M5 收口**：`lookup_api` / `sw_forge_lookup_api`（D7 离线 API 查证）此前已落地，本轮只把优化清单状态收口；D7 的 `selftest` 仍需实机窗口。
- **M1 工具发现网关（`forge_mcp.py`）**：默认 `tools/list` 只暴露 `sw_search_tools` / `sw_describe_tool` / `sw_call_tool`；检索覆盖 8 个旧 MCP 工具 + 全部 104 个 op（中英文关键词、`kind=all/tool/op`、`limit` 1–30）；`sw_describe_tool` 回参数 schema / op 说明；`sw_call_tool` 可路由旧工具（经 `_map_tool`）与任意 op（经 `fs.run_op`），也支持直接 `tools/call` 直呼旧工具名/op 名；未知名字回结构化 `UNKNOWN_TOOL` + 候选建议；网关递归调用被拒。旧 8 工具保留 `LEGACY_TOOLS`，`SW_FORGE_MCP_DISCOVERY=full` 回退原列表。
- **D6 只读文档/模型索引**：新增 `ops_files.py`（op `file_index`）与 `lib/tools/files.js`（`sw_forge_file_index`）。`action=list/search/refresh/index`：默认扫 `$SW_FORGE_WORK` 与常用 CAD 后缀，支持 `root`/`query`/`extensions`（`["*"]` 全扫）/`limit`/`recursive`/`includeHidden`/`includeDirs`/`indexFile`；`refresh` 原子写 `$SW_FORGE_WORK/doc-index.json`（`SW_FORGE_DOC_INDEX` 可覆盖）；只读，不改名不移动源文件、不连 SW。
- **M6 capabilities 版本门禁**：新增 `capabilities.py`。`forge_server._sw()` 每次连接后读 `RevisionNumber` 并归一主版本（SW2024=32）；默认只放行已验收 `32`（本机 SW2024 SP0.1），其余版本抛 `SW_HOST_VERSION_UNVERIFIED`；`run_op` 对该错误补 `blocked:true`、`retryable:false`、`retry_hint`，并在 MCP 回包透传。可调项：`SW_FORGE_VERIFIED_SW_MAJORS`（逗号白名单）、`SW_FORGE_ALLOW_UNVERIFIED_SW=1`（显式放行）。
- **G5 交付审计/证据新鲜度**：新增 `ops_delivery.py`（op `delivery_audit`）与 `lib/tools/audit.js`（`sw_forge_delivery_audit`）。`action=audit` 读取最近/指定 run 流水账，以最后一次几何变更 op 为基准检查 save/export/inspect/view 证据是否新鲜、近期失败 op，输出 verdict（pass/warn/fail/retired/empty）、`blockers`/`warnings`/`checks`/`affectedChecks` 与 `refreshHint`；`affected` 只回待刷新项；`retire` 必填 `reason`，写日志目录 `retired-runs.json`（`SW_FORGE_RETIRED_RUNS` 可覆盖，不删原 run 文件），`unretire` 可恢复。纯日志审计，不连 SW。
- **离线验收**：`_offline_queue_accept.py` 全部 PASS（M6 假 SW 31 拦截/32 放行/环境变量放行；D6 过滤/隐藏/搜索/refresh/index/源文件 untouched/缺根 BAD_REQUEST；G5 未保存 fail、证据齐 pass、几何后失败 fail、退役/撤销/原文件保留、run_op 集成；M1 3/8 模式切换、中英文检索 `圆角`/`fillet`/`交付审计`、describe、未知候选、递归拒绝、离线 op 直调）；`_offline_queue_tools.mjs` JS 渲染 PASS。

## [未发布] 2026-12-21（D9：本地标准件实体库 `library_part` / `sw_forge_library_part`）

新增 core `packages/core/py/ops_library.py`（离线 op，不连 SW、不占实机窗口）与 `packages/core/lib/tools/library.js`，并随包附带 `packages/core/library/`（99 规格 / 14 族，20 MB 内；遵循 Apache-2.0，许可在 `library/licenses/`）。契约同步：工具 **91**（本轮累计 +2，D9 落地后 90 → 91；core 38）/ op **102**（累计 +2；D9 后 101 → 102）/ MCP **8** / 只有 op **11**（不变）。

- **内容**：ISO/DIN 常用紧固件、轴承、O 形圈、挡圈、键、销、弹簧、轴环；每规格含 `fit`（装配/契约 LOD）与 `visual`（显示 LOD，部分 alias-fit）两档 STEP/STL + `part.json`（datums/bbox/体积/生成信息）。未搬 harness 其余 11 件项目/版本线工具。
- **三个子操作**：`op=list` 按 family/package/query/lod 检索（query 同时匹配 id、规格、标准号、中文族名、标签、参数，支持 "内六角 M5"）；`op=get` 返回参数、datums、bbox/体积、双 LOD 绝对路径/哈希/存在性；`op=import` 校验目录 SHA-256 后把 STEP/STL 复制到 `$SW_FORGE_WORK/library_imports`（或 `outDir`），返回 `path`/`sha256`/`verified`/`libraryRef`，重复导入同内容标 `reused:true`。
- **边界**：import 只做离线复制与校验，不自动开 SW；STEP 交给 `sw_forge_open` / `sw_forge_assembly`，STL 可直接喂 `sw_forge_measure` 或 `mesh_import`。`packages/core/package.json` 的 files 增加 `library/`。
- **离线验收（未启动 SolidWorks）**：99 个规格 `get` 全部双 LOD 文件存在；`list family=iso4762` 7 条、`query="内六角 M5"` 命中 `iso4762.M5x16`；`import iso4762.M5x16 fit step` 产出 9695 字节、SHA-256 校验通过，二次导入 `reused:true`；非法 specId 回 `BAD_REQUEST` + 相近候选。

## [未发布] 2026-12-21（D3：统一测量 op `measure` / `sw_forge_measure`）

新增 core `packages/core/py/mesh_geom.py`（纯 numpy STL 几何内核）、`packages/core/py/ops_measure.py` 与 `packages/core/lib/tools/measure.js`，对应缺口表 D3 测量补全。契约同步：工具 **90**（+1，core 37）/ op **101**（+1）/ MCP **8** / 只有 op **11**；随后 D9 补到 91 / 102。

- **四类测量一个入口**：`kind=angle`（方向/两点/探针最近面法向；输出 angleDeg/acuteDeg/supplementDeg、直线距离、公法线、交点、平行/垂直/共面）；`kind=gap`（两 STL 最近对，沿用 `mesh-vertex-exact` 与 AABB 剪枝，支持 `poseA`/`poseB` 四元数位姿）；`kind=thickness`（射线穿过 1~2 实体，输出材质段/间隙/最薄壁厚/是否起点在实体内；沿用 25 探针投票 + 交叉聚类，处理射线落在接缝/顶点上的漏交）；`kind=closest`（批量点到网格表面精确最近点，≤5000 点；只给两网格时等价于最近对）。
- **离线与依赖**：只读 STL、不连 SolidWorks、不占实机窗口；SW 文档先用 `export` 导 STL。不引入 trimesh/scipy，仅依赖本机已有 numpy；`mesh_geom.py` 自带二进制/ASCII STL 解析、点到三角形精确最近点、射线求交、三方向奇偶点包含、1e-5mm 焊接边计数水密判定。
- **离线验收（未启动 SolidWorks）**：10mm 立方体与间距 3mm 的第二块体 → `gap=3.0mm`、`pointA=[10,0,0]`、`pointB=[13,0,0]`、watertight 均 true；`closest` 外部点 `[20,0,10]→[10,0,10]` 距 10mm、`[-5,5,5]→[0,5,5]` 距 5mm；`angle` 方向 [1,0,0]/[0,1,0] 得 90°，探针得最近面法向 90°；`thickness` 穿过单块厚 10mm、穿过两块得两段 10mm+间隙 3mm（`thinnestSpanMm=10`、`probeAgreement=1`）；单块从内部起点得 10mm（`fromInsideSolid=true`）；接缝射线仍得 10mm（nudged 0）。

## [未发布] 2026-12-21（D7：离线 API 查证 `lookup_api` / `sw_forge_lookup_api`）

新增 core `packages/core/py/ops_lookup.py`（只读 op，不连 SW、不占实机窗口）与 `packages/core/lib/tools/lookup.js`（工具 `sw_forge_lookup_api`），对应缺口表 D7 的 API 查询能力（可直接落地）。`selftest` 需跑 SW 实机链路，仍在 D 队列里等窗口批量验收。契约同步：工具 **89** / op **100**（+1）/ MCP **8** / 只有 op **11**（不变）。

- **纯离线、零新依赖**：读 `docs/api-index.json`（SW2024，1012 接口 / 16319 方法），并回退扫描本机 SolidWorks 安装目录 `*.tlb`（`sldworks.tlb`、`swmotionstudy.tlb`、`swconst.tlb`、`swpublished.tlb`、`SWRoutingLib.tlb`、`swdimxpert.tlb`、`swcommands.tlb`）；不发网络请求、不自动装依赖。
- **查询方式**：`interface`+`member` 精确查（含枚举常量值，如 `swEndConditions_e.swEndCondBlind = 0`）；只给 `interface` 列成员（`limit` 截断并报总数）；只给 `member` 跨接口查同名；`query` 支持英文/中文任务词（内置常用机械别名，如「合并实体」→ `IFeatureManager.InsertCombineFeature`、「运动算例」→ `IMotionStudyManager.CreateMotionStudy`、「拉伸切除」→ `IFeatureManager.FeatureCut`）；多候选标 `ambiguous`，不猜。
- **边界如实标注**：返回 `runtime_verified: false` 并提示"签名有定义 ≠ 本机实测可调"，本机偏差仍以 `docs/SW2024-API-MAP.md` 为准；索引与类型库都找不到时返回 `found:false` + 相近建议，不编造签名。
- **离线验收（未启动 SolidWorks）**：`IFeatureManager.InsertCombineFeature`（索引）、`IMotionStudyManager.CreateMotionStudy`（`swmotionstudy.tlb`）、`swEndConditions_e.swEndCondBlind=0`（`swconst.tlb`）均精确命中；无 `docs/api-index.json` 时仅靠本机 tlb 可查精确签名并搜 `motion study`（115 候选）；无索引无 tlb 返回 `found:false` + 说明；空参数/非法接口名/超长 query 均回 `BAD_REQUEST`。`scripts/contract.py --check` OK；`scripts/check-syntax.mjs` 99/99 通过。

## [未发布] 2026-12-21（D2：Motion Study 运动算例 op `motion`）

新增 core `packages/core/py/ops_motion.py`（只有 op，走 `sw_op` / HTTP `/op`，必带 `doc`，仅装配体），并加入 `doc_guard._WRITE_EXACT`。契约同步：工具 **88** / op **99**（+1）/ MCP **8** / 只有 op **11**（+1）。

- **动作**：`list` / `create` / `rotary_motor` / `linear_motor` / `calculate` / `results` / `validate` / `play` / `stop` / `export_avi`。
- **实机验收（SW2024 SP0.1，桥 `/op`）**：测试装配体上 `create` 新建 `D2验收算例`（4.0 s）→ `rotary_motor` 建 `D2旋转马达`（`AEMRotationalMotor`，60 rpm，`LoadReferences` tuple）→ `calculate`（0.435 s）→ `results` 采样转子 Transform2：0/0.5/1.0 s = 0°/81.127°/162.253° → `validate {component, require_motion:true}` **status=pass**（8 项 checks 全过）；`play`→`playing:true`、`stop`→`playing:false`。另建 `D2线性验收` 算例，`linear_motor` 建 `D2线性马达`（`AEMLinearMotor`，velocity=10）→ `calculate`（0.344 s）→ `results` 采样位移 0/5000/10000/20000 mm（0/0.5/1/2 s，即 10000 mm/s，内部按 m/s 计）。
- **本机 SP0.1 限制（如实回报，不伪造）**：`GetAngularVelocity` / `GetEulerAngles` / `GetCMPosition` 等结果向量全 0；运动证据改用组件 `Transform2` 采样。`SaveToAVI` 快速返回 False 且不产文件，`export_avi` 回 `saved:false` + `message`（参数已应用，耗时 ~0.075 s）。
- **巡检/校验**：`list` 回报 studyType/duration/active/playing/motorFeatureCount/reportedMotorCount/resultsAvailable/resultsOutOfDate；马达计数以 `GetMotionFeatures` 中 `typeName` 含 `motor` 为准（本机 `GetNumOfExternalMotors` 恒 0，不可靠）。`validate` 支持 `min_duration_seconds` / `min_motors` / `expected_study_type` / `require_results` / `require_motion` / `component`，输出 `status`、`checks`、`issues`、`summary`、`evidence`。
- **回归/契约**：`/reload` 后六链 golden **PASS**；`contract.py --sync` 后 `--check` **OK**（README / TOOLS / SKILL 已补 `motion` 说明）。三件测试件已 `dev_close delete:true`，临时探针已清。

## [未发布] 2026-12-21（Q8：logs 目录清理策略落地）

`$SW_FORGE_WORK\logs` 原样只增不删（仅 run 单文件 6 MB 换分片）。现明确四类日志的保留策略并落地 `run-*.jsonl` 自动清理：

- **`run-*.jsonl`（recorder）**：每次开新 run 调 `_prune_runs`——mtime 超过 `SW_FORGE_LOG_KEEP_DAYS`（默认 30 天）的删除；剩余总量超过 `SW_FORGE_LOG_MAX_MB`（默认 100 MB）时从最旧开始删到上限内；当前 run 永不删；只匹配 `run-*.jsonl`，不动 `bridge-events-*` / `stderr` / `forge_mcp.log` / `owned-docs.json`。清理异常吞掉，不影响录制。
- **`bridge-events-YYYYMMDD.jsonl`（swd）**：维持既有 30 天保留（`EVENT_KEEP_DAYS`）。
- **`forge_mcp.log`（forge_mcp）**：维持既有 8 MB 轮转 `.1.log`。
- **`sw-bridge-stderr.log`（swd）**：保留最近内容不自动删（排障主线，量小；`/log?n=` 只读内存尾巴）；超过 50 MB 可手工清空，本次不改守护进程本体（避免要求 `-Down/-Up`）。
- 离线验收：临时目录放 40 天前 `run-*`、未到期两个 700 KB `run-*` 与 40 天前 `bridge-events-*`，设 `SW_FORGE_LOG_MAX_MB=1`、当前 run 受保护 → 删 2 个（旧 1 + 超量最旧 1），保留当前 run 与 `bridge-events-*`，`freedBytes=701000`，PASS。

## [未发布] 2026-12-21（R6：BUSY 回包语义 / loft 取轮廓可解释 / 回滚后几何口径）

吊钩建模（`吊钩-v10.SLDPRT`，8 特征 1:1）收尾时按"工具侧优化清单"落的第二批，全部是**回包与失败语义**，不动几何：

- **`loft` 取轮廓不再不可见（`sw_com.loft`）**：不给 `profiles` 时仍是"取树里最后两张草图"，但回包新增 `pickedBy`（`explicit` / `tail-of-tree`）与 `candidates`（当时树里的**全部**草图名），`message` 带口径；`LOFT_FAILED` 文案追加取轮廓方式与全部草图清单；"树里不足两张"的报错从"至少要两张草图"改成带实际张数与名单。实测（Ø20→Ø8、高 30 的圆台）：`pickedBy=tail-of-tree`、`candidates=[草图1, 草图2]`、体积 **4900.585**（理论 π·30·(100+40+16)/3 = **4900.885**，差 0.3 mm³）。
- **`build` 失败的体积口径写明（`sw_com.build`）**：`atomic=True` 回滚后再读几何，`volume_mm3` 是**回到调用前**的值；回包新增 `geometryNote` 明确列出已删除的特征名，避免把回滚后的体积当成"失败步的中间状态"去对账。
- 配套（桥本体，需 `sw -Down/-Up` 才生效）：`BUSY` 回包不再让调用方误追别人的 job，见 `tools/sw-forge-bridge/swd.py` 同批改动。
- 回归：六链金样本 **PASS**（128000.00 / 125989.38 / 121968.14 / 121890.89 / 243781.77 / 243781.77，S6b 剖面撤销体积不变，容差 0.05 mm³）；`contract.py --check` OK（工具 88 / op 98 / MCP 8 / 只有 op 10，无新增）。
- 遗留（本轮未动）：`loft` 仍不支持"按基准面/平面指定哪张轮廓"，只能显式给草图名或靠 tail 规则；`_edge_span_mm` 对闭合边（圆）按设计返回 `None`，所以边回执里 `mid_mm/len_mm` 会是 null。

## [未发布] 2026-12-21（回转轴兜底 + 材料/计数回包纠偏 + 切除失败现场提示 + 压缩状态回读）

前端盖 v1 收尾阶段暴露的四类"工具侧"问题，全部在 `sw_com.py`（另 `ops_doc.py` / `swd.py` 各一处）。几何本身没改，改的是失败可解释性。同日晚补特征/草图压缩能力（`feat_suppress` / `feat_unsuppress` 在 feature 包）。

- **压缩状态进入 `inspect` 与 MCP / 几何断言（2026-12-21）**：`sw_com.list_features` 每个特征条目新增 `suppressed`（`IsSuppressed` 回读，bool 或 None）；`ops_doc.inspect` 增加顶层 `suppressedCount`；`geom_assert._ADD_EXEMPT` 加入 `feat_suppress` / `feat_unsuppress`（压缩只切换 suppression 状态，特征数/实体数可不变，不能按"必须新增特征"判失败）；`forge_mcp.py` 的 `sw_feat` 枚举/描述与 `_FEAT_OP` 映射增加 `suppress` / `unsuppress`（映射到 `feat_suppress` / `feat_unsuppress`），`sw_op` 描述去掉过时的"完整 77 个"硬编码。实测（临时件 `零件124`）：压缩后 `inspect` 体积 22000 → 19200、`suppressedCount:1`、目标特征 `suppressed:true`；解除后恢复 22000 / `suppressedCount:0`。
- **特征统一编辑入口（feature 包，2026-12-21）**：`forge_mcp.py` 的 `sw_feat` 描述同步 `edit` 新口径（圆角 radius / 倒角 width / 拉伸切除 depth / 抽壳 thickness / 旋转 angle·angle_deg，`scope`/`dry_run`，写后回读+失败恢复）；`_FEAT_OP` 的 `edit → feat_edit` 映射与枚举不变，无新增 MCP 工具/op/JS 工具（计数仍 88/98/8/10）。实现与实机验收见 feature CHANGELOG 顶部条目。
- **`revolve` 多配方兜底（`sw_com.py`）**：原来只选草图就调 `FeatureRevolve2`、轴靠 SW 自动推断、360° 只试一个方向。现在按 `plans` 顺序试四组配方：`(原方向, 不用轴)` → `(原方向, 显式选中心线作轴)` → 360° 时补 `(反向, 不用轴)` → `(反向, 用轴)`。新增 `_sketch_centerlines(profile_feature)`（`GetSpecificFeature2` → `GetSketchSegments` → `ConstructionGeometry=True` 过滤）与 `_centerline_brief()`；用轴时按中心线图元 `Select4(True, …)` 追加选中。`REVOLVE_FAILED` 文案改为带"试过 N 个配方 / 找到 M 条中心线（端点摘要）"。
- **消融结论（推翻了"偏心中心线必然失败"的假设）**：右视面画偏心中心线（轴 y=10、不过原点）+ 单侧矩形 `y∈[20,30] z∈[10,30]`，五种选择配方（只选草图 / 草图+中心线 append / 草图 mark4 + 中心线 / 只选草图 reverse / 中心线先选）**全部成功**，体积均精确 18849.56 mm³。故本次只做"追加 fallback"，不替换已被 24 条链验证过的主路径。
- **`read_material` 的 `after` 显示 `"texture"`**：刚赋完材质 SW 会把 `MaterialUserName` 回成 `texture/<default>/default/none` 占位值；现在识别该占位（含 `texture/` 前缀 / `none` 尾）即视为未刷新，回落到 `MaterialIdName` 拆名。实测 `material {name:"灰铸铁"}` → `after:"灰铸铁"`、`materialIdAfter:"solidworks materials|灰铸铁|12"`。
- **`inspect features:true` 计数口径拆分（`ops_doc.inspect`，`sw_com` 同名汇总同步补）**：原来"特征数"把 16 个文件夹/原点节点也算进去（前端盖 68），与 `feature_names`（57）对不上。新增 `treeNodeCount` / `sketchCount` / `folderCount` / `originCount` / `modelingFeatureCount`；文件夹按 `TypeName2` 以 `Folder` 结尾识别（FavoriteFolder / SolidBodyFolder / MaterialFolder…，没有统一的 `FtrFolder`），原点按 `OriginProfileFeature` 或名"原点"。实测前端盖 `tree=66 sketch=24 folder=13 origin=1 modeling=28`。
- **`cut` / `extrude` 失败现场提示**：新增 `_cyl_face_inventory()`（面数 >1200 直接跳过，不拖慢主流程）与 `_cut_failure_hint()`；`COM_NULL` 文案在原"常见原因"后追加"｜现场："——件包围盒尺寸 + 圆柱面直径清单一览 + 两条自查口径（轮廓是否整体落在某个 Ø 内 = 落在已有孔口；刀底是否与面/圆柱壁近相切 = 零厚度）。只报事实，不替用户下根因结论。
- **`journal_mark` 偶回 `null`**：本轮实测**未复现**（回包正常带 `run` / `seq`）。仍在 `tools/sw-forge-bridge/swd.py` 的 `do_POST` `/op` 分支加兜底：`if not isinstance(reply, dict): reply = {"ok": True, "data": reply}`。注意 `swd.py` 是守护进程本体，`/reload` 只重启子进程，该兜底要等守护进程重启才生效。**12-22 复查（Q11 关闭）**：守护进程已于 12-22 01:11:53 重启（pid 35448）；`journal_mark` 连续 13 次 + 并发 12 次全部 HTTP 200 / JSON 对象，**0 次 null**：17 次成功回包带 `run=20261222-011154-35448` / `seq`，8 次并发正常回 `BUSY` 对象（单实例串行，非 null），兜底确认生效。
- **`geom_assert` 豁免 `feat_rename`（`geom_assert.py`）**：改名只写 `Feature.Name`、不动几何，特征数/体积前后恒等；此前 `feat_` 前缀默认被当作"必须新增一个特征"，前端盖 V2 每步 rename 都回 `geom.ok=false` +「特征数没增（N→N）」误报（回包 `renamed/failed` 本身是对的）。现把 `feat_rename` 加入 `_ADD_EXEMPT`（与 `feat_delete` 同列）。
- 实测（SW2024 SP0.1，走桥 `/op`）：`build` 内 `sketch(right)+revolve(360)` → 体积 18849.5559 / 1 实体；六链金样本回归 **PASS**（S1 128000.00 / S2 125989.38 / S3 121968.14 / S4 121890.89 / S5 243781.77 / S6 243781.77，S6b 剖面撤销体积不变，容差 0.05 mm³）；开放轮廓切槽强制失败 → 报错带 `｜现场：件包围盒 40.0×20.0×10.0 mm；1 个圆柱面，直径(mm) 前几个：10；…`，且失败后体积/实体数/树节点数均回滚原样（8000 mm³ / 1 / 20）。
- 遗留：`revolve` 的 F4 原始场景（右视面 7.5×8 小截面回转切、中心线在 z=49、merge 进已有实体）仍未复现，上表"四配方"只做保险，根因待后续单独追。

## [0.2.3] 2026-12-20（发版：对外分发路径通用化 + 草图 op 归属修复）

五包版本 0.2.2 → **0.2.3**（`package.json` / `forge_server.VERSION` 同步），打 tag `v0.2.3`。本版包含以下两项（含同日分次提交的完整记录）：

### 跨包归属修复：草图 3 个 op 迁回 core

- 问题：core 的 `lib/tools/sketch_extra.js` 注册了 `sw_forge_sketch_convert` / `sw_forge_sketch_offset` / `sw_forge_sketch_mirror`，但对应 op 在 feature 包（`ops_sketch.py`、`ops_mirror.py`）；只装 core 时工具出现、调用即 `UNKNOWN_OP`，与 README「只装 core 就能跑」矛盾。
- 修复：`packages/feature/py/ops_sketch.py` 整体迁到 `packages/core/py/ops_sketch.py`；`sketch_mirror` 从 `feature/py/ops_mirror.py` 摘出并入 core `ops_sketch.py`（补 `_seg_name` 小工具，复用该文件已有的 `_segments/_select_seg/_is_construction/_sketch_name`）；feature `ops_mirror.py` 只保留 `feat_mirror`。
- 口径变化：op 归属 core 51 → **54**、feature 25 → **22**（总 op 仍 91，JS 工具仍 88：core 52 / feature 22）；SKILL.md、TOOLS.md 同步，装机 SKILL.md 已重装。
- 验证：`py_compile` 通过；离线 `swd.scan_ops()` 复核 91 个 op（`ops_sketch.py` 在 core，feature `ops_mirror.py` 仅 `feat_mirror`）；`node scripts/check-syntax.mjs` 80/80。未动正在跑业务的桥，下次空窗 reload 后生效。

### 对外分发去本机路径：统一路径配置 + 安装器

- 新增 `packages/core/py/paths.py`：所有运行期目录从 `SW_FORGE_HOME`（代码根）与 `SW_FORGE_WORK`（数据根，默认 `%LOCALAPPDATA%\sw-forge`）派生；支持配置文件 `%APPDATA%\sw-forge\config.json`（`SW_FORGE_CONFIG` 可改路径），键 `home/work/python/sw_exe/bridge_port` 及 `out/shots/logs/tests/reclaim` 单项覆盖；优先级 **单项环境变量 > 配置 > `SW_FORGE_WORK` 派生 > 平台默认**。
- 接入统一路径：`forge_server.py`（去掉硬编码 `SW_EXE`，改 `paths.sw_exe()`；回收目录走 `paths.reclaim_dir()`）、`forge_mcp.py`（同上 + 日志走 `paths.mcp_log()`）、`ops_doc.py`、`recorder.py`、`shot.py`、`inspect.js`（截图默认目录读环境变量/配置）、`swd.py`（日志/workDir + health.paths 增加 `workDir`/`configFile`，并给子进程传递 `SW_FORGE_WORK`）、`sw.ps1`（读配置 `python`/`bridge_port`）。
- 模板目录不再写死盘符：`ops_bom.py` 的 GB 明细表模板按 `SW_FORGE_BOM_TEMPLATE_DIR` → 安装目录 `lang\chinese-simplified` → ProgramData 自动找；`sw_com.drawing_template_dir()` 同理（`SW_FORGE_DRAWING_TEMPLATE_DIR` 优先）。
- 新增 `scripts/install.ps1`（UTF-8 BOM）：写配置、生成 `%SW_FORGE_WORK%\bin\sw.cmd` 与 `sw-forge-mcp.cmd`、校验 `pywin32`、可选 `-SetEnv` 写用户环境变量与 PATH、同步 SKILL.md、起桥并 `/health` 自检；`dump-sw-api.ps1` 的 interop 目录改自动探测，`-OutDir` 默认相对仓库。
- 文档去本机路径：根 README 新增「安装与通用化设置」并更新快速开始；`sw-forge/README.md`、`TOOLS.md`、各包 README、`SKILL.md`、`SW2024-API-MAP.md` 改 `$SW_FORGE_WORK` / `<本仓库路径>` 口径；`packages/core/README.md` 旧计数 26/13 同步为 52/22。
- 验证：`py_compile`（含 `-W error`）、`node scripts/check-syntax.mjs` 80/80；本机以 `install.ps1 -WorkDir <旧数据目录> -Python ...` 写配置并生成启动器，重启桥后 `health.paths.workDir` 正确、`ops=91`、`status`/`dev_list` 只读冒烟通过；`sw_com.drawing_template_dir()` / `ops_bom._bom_template_dir()` 实测均命中。

## [0.2.2] 2026-12-20（`sketch_extra.js` 补两个草图工具：转换实体引用 + 等距实体）

- `packages/core/lib/tools/sketch_extra.js` 新增 `sw_forge_sketch_convert`（op `sketch_convert`，实现在 feature 包 `py/ops_sketch.py`）与 `sw_forge_sketch_offset`（op `sketch_offset`，同文件）。core 工具 50 → **52**，对外注册 86 → **88**，桥 op 89 → **91**（工具挂 core、op 归 feature，与 `sketch_mirror` 同先例）。
- 参数与 op 一一对齐。convert：`faces` `edges` `loops`(outer/inner/all) `sketch` `plane` `face_point_mm` `face_normal` `edit` `doc`；offset：`sketch` `distance` `flip` `both` `chain` `cap` `make_construction` `add_dimensions` `segments` `edit` `doc`。
- 文本回包：convert 报选中面/边数、未命中点数、段数前后与 `+added`、新建于哪、是否仍在编辑态；offset 报源图元条数、段数与总长前后、是否仍在编辑态。
- 验证：Node stub `call` 冒烟（`makeSketchExtraTools` → 四个工具名齐全、两新工具 execute 的 payload 映射与文案正确）；真机验收数字见 `packages/feature/CHANGELOG.md` 同日条目与 `TOOLS.md` 2026-12-20 补注（测试件 `测试_测试_草图转换等距_01_01`，验收后已删）。
- 备注：未执行 `scripts\diff-installed.ps1 -Apply`——已安装副本（`C:\Temp\tools\profiles\desktop\node_modules`）仍是旧快照（比仓库少 39 处），宿主工具目录暂看不到这两个新工具；桥直接读仓库，两个 op 已立即可用。

## [0.2.2] 2026-12-20（`axis` / `section` 注册成 JS 工具 + 面上草图法向单位修复）

- 新增 `packages/core/lib/tools/geom.js`：`sw_forge_axis`（内部 op `axis`，默认 top×right → 沿 +Z 的「基准轴1」，回包 `nameVerified`）与 `sw_forge_section`（内部 op `section`，基准面/实体面 + 偏移 + 面内双轴旋转 + `cap`/`zonal`/`transparent`/`clear`/`remove`，参数走白名单过滤再下发，避免 `undefined` 变 COM 参数）。core 工具 48 → 50。
- `sw_com.py`：`_sketch_face_core` 里 `Face.Normal` 被误按长度除以 `MM`（×1000），导致回包 `[0,1000,0]`、`dot` 恒大于阈值、法向核验形同失效。改为保留单位向量，回包恢复 `[0,1,0]`。
- 实机验收（测试件 `测试_工具补齐_01`，80×80×10 方块）：`axis` → `基准轴1`/`nameVerified:true`；`section on:top offset 5 reverse` 开/关两张同视角对照图（厚度被切开、体积与 bbox 不变），`remove` 秒回；`sketch_face` 顶面 Ø16 + 拉伸 8 → 体积 65608.495（=64000+π·8²·8）、bbox 80×18×80；法向修复后同一路径回包 `face_normal=[0,1,0]`。
- 坑：冒烟用的 stub `call` 才暴露出 `geom.js` 误 import `common.js` 里不存在的 `round`（core 的 `common.js` 只有 `textOnly`/`withImage`/`failure`/`verifyBlock`），`check-syntax` 查不出来但会让整个包加载失败——已在文件内自带 `round`。

## [0.2.2] 2026-12-19（草图新增 `ellipse` 图元，op 仍 89）
- `sw_com.py`：`build` 草图新增 `ellipse`（`center` + `major_radius`/`minor_radius`/`rotation_deg`，或 `center` + `major_point` + `minor_point`）；SW2024 动态派发下 `CreateEllipse2` 不存在，改走 9 参 `CreateEllipse(中心, 长轴端点, 短轴端点)`（三组为草图局部绝对坐标）。同步补进投影变换字段列表与退化校验（长短轴非零且不共线）。
- 实机验证：dev 测试件用 line / circle / arc+line / 闭合 spline / ellipse 五类图元各拉一个垫块，`inspect` 5 solids，正视 capture 五形正确；随后 v7 阐释者护手 10 个草图审计 polyline=0（仅直线/圆弧/圆/闭合样条）。

## [0.2.2] 2026-12-19（纯图像参考工具 op：ref_trace / ref_overlay）

背景：阐释者 v3–v6 建模反复临时写 `gv*_raster.py` / `gv*_trace.py` 做“参考图裁切→阈值→连通域→描边→平滑→点列”，又手工拼 v4/v5/v6 看板靠肉眼比对称，工具能力没有沉淀。本次把两条链路固化为 `packages/core/py/ops_ref.py`（桥 op **87 → 89**，只走 Python 桥、未注册 JS 工具；纯图像不碰 COM，依赖 Pillow，缺装报 `PIL_MISSING`）：

- **`ref_trace`**：参考图 → 模型 mm 轮廓点。支持 `crop`、`mode=threshold|bg`、`threshold`/`polarity`、`bg_tol`/`bg_color`、`component=largest|seed|all`（`seed_px` 用原图像素坐标）、`min_area`、`connectivity=4|8`；`scale` 支持数字 / `{mm_per_px}` / `{p1_px,p2_px,length_mm}` 已知长度标定；`origin_px`/`flip_y`/`offset_mm`/`mirror_x` 映射到模型坐标；`smooth`/`smooth_passes`/`max_points`/`round_dp` 抽稀平滑；`out` 写可直接喂 `build` 的平面点列（单轮廓 `[[x,y],...]`，`all` 为嵌套列表），`preview_out` 写描边预览 PNG。连通域实现用 4/8 邻域栈式 BFS；边界沿用已在护手 v5 验证过的 Moore 追踪。
- **`ref_overlay`**：SolidWorks 渲染图 vs 参考图 → 三栏对照板 PNG + 指标 JSON。两图各自支持 `crop`/`flip`/`rotate`（90 倍数）/`mode=threshold|bg`/`threshold`/`polarity`/`bg_tol`/`bg_color`/`keep=largest|all`；默认 `mode=threshold`、`polarity=dark`、`threshold=180`（SolidWorks `capture` 视图内常有浅灰渐变背景矩形，`bg` 容差模式易把它当轮廓，故暗色轮廓更稳；亮物体白底可显式切 `bg`）；`fit=stretch|contain|cover` 对齐到参考包围盒，计算 `iou`/`dice`/`precision`/`recall`/`area_ratio`/`aspect_diff_pct`/`scale_aniso_pct`，`report_out` 落 JSON，`out` 输出「参考轮廓 / 模型对齐 / 叠图（黄=重合 红=仅参考 绿=仅模型）」三栏 PNG。
- **实机验收（桥 `/reload` 后 opCount=89；不新开 SW 文档）**：
  - `ref_trace`：`eluc_v6_front_hi.png` 护手裁切 `[900,700,1600,1320]` + `threshold=100,dark` 最大连通域 → 92535 px / 121 点 / 预览描边正确；`component=seed` + `max_side=350` + 已知 400px=40mm 标定（`scale=0.1`）+ `mirror_x` → 61 点，`out` JSON 为 `[[x,y],...]` 可直接入 `build`；HanaGiri 护手 `ref_hanagiri_rot.png` 裁切 `[90,50,755,660]` → 单轮廓 141 点；错误路径 `FILE_NOT_FOUND`（缺图）、`BAD_REQUEST`（seed/crop 越界）、`SEED_NOT_FOREGROUND` 均返回顶层 `code`。
  - `ref_overlay`：同图自比 `IoU=1.0000 / Dice=1.0000 / 比例差 0.00%`；v5 vs v6 全剑正视 `IoU=0.9372 / Dice=0.9676 / precision=0.9587 / recall=0.9766 / 比例差 1.33%`（暴露出 v5/v6 轮廓宽度 135 vs 137px 的 1.5% 差异，叠图三栏目视正确）；`model_flip=x` 自比 IoU 0.2866、两侧同翻回 1.0000；`fit=contain` 自比 1.0000；缺参考图返回 `FILE_NOT_FOUND`。单次耗时约 1.4 s（2400×2800 → 900 边）。
- 坑：`ref_overlay` 默认 `bg` 容差把 SolidWorks capture 的浅灰背景矩形并进前景（实测 IoU 自比仅 0.8539）→ 默认改 `threshold/dark` 并把共用 `threshold/polarity/bg_tol` 作为两图统一缺省，自比恢复 1.0000；`ref_trace` 开 `max_side` 时 `points_px` 仍按原图坐标输出、mm 换算用 `lx/scale_ratio + crop_origin`，避免裁切+缩放后点列整体漂移。
- 文档：`TOOLS.md` 增补纯图像参考 op 两行与 2026-12-19 口径；本条目记录验收数字。

## [0.2.2] 2026-12-17（镜像特征档 + 扫掠选择 mark + 曲面补强 + 装饰螺纹线模块化）

- `feat_mirror` 新增特征镜像档：传 `feature`/`features` 时把指定特征镜像（`geom_pattern` 控制几何体阵列、`merge` 控制合并实体），未传则保持几何体镜像；`about` 支持实体平面 `{face_point_mm:[x,y,z]}`；新增过质心预检（不过质心抛 `SUSPECT_PLANE`，`force`/`centroid_tol_mm` 可放行），镜像后体积没变自动回滚并抛 `MIRROR_EMPTY`。
- `feat_sweep_cut`：改按 SW 认的选择槽位「轮廓 mark=1、路径 mark=4、引导线 mark=8」选取，失败自动回退旧 (0,0) 兜底；路径选择新增 `REFCURVE`（投影曲线特征）；回包新增 `selectionMarks`。
- 曲面：`surf_sweep` 有 twist 时 `TwistCtrlOption=8`（0 会让扭转不生效）；`surf_stitch` 用特征树计数前后对比判定是否真缝合，未新增特征抛 `SEW_NO_BODY`。
- 新增 `packages/feature/py/ops_cosmetic.py`：装饰螺纹线 `cosmetic_thread` 模块化（`InsertCosmeticThread3`、`SelectByID2` Callout 用空 VT_DISPATCH、纯注解不改体积）。
- 本页以上所有 `[0.2.2]` 条目（`sheet_metal`、`limit_angle`、`dev_gate` 等）同属本次 0.2.2 版本。

## [0.2.2] 2026-12-17（钣金工具 `sheet_metal`：基体法兰 / 褶边 / 展平折叠 / 参数回读）

背景：用户给了 `out\合页\合页钣金模板.SLDPRT`（单零件钣金合页），要求把钣金建模能力接进 sw-forge，工具激活即可（模板尺寸是随手画的，不复刻）。只读拆解 + 临时件验证后落盘：

- 新增 `packages\core\py\ops_sheetmetal.py`（op `sheet_metal`，第 87 个 op）：
  - `base_flange`：选草图（缺省最后一个 `ProfileFeature`），走 `IModelDoc2::InsertSheetMetalBaseFlange(Thickness, ThickenDir, Radius, Dist1, Dist2, FlipExtrudeDir, End1, End2, DirUse)` 旧 9 参（`FeatureManager.InsertSheetMetalBaseFlange2` 的 PCBA 参数在 late binding 下报类型不匹配，不用）；成功判据为特征树新增 `SMBaseFlange`（附带 `SheetMetal` + `FlatPattern`）。
  - `hem`：优先 `edge_point_mm:[x,y,z]`（模型坐标 mm，边中点最稳）`SelectByID2("", "EDGE", ...)` 选边，或 `edge_index`（实体 GetEdges 序号）。`InsertSheetMetalHem(Type, Position, Reverse, Length, Gap, Angle_rad, Radius, MiterGap)` 8 参：open=0 / closed=1 / teardrop=2 / rolled=3 / double=4，inside=0 / outside=1。卷边配方（模板实测）：rolled+inside、Length 10、Gap 10、Angle 300°、Radius 6、MiterGap 1 → 外径 2×(R+板厚) 的圆筒，合页铰链节即此结构。
  - `flatten` / `fold`：`SetBendState(2)` / `SetBendState(3)`，返回 0 成功；`GetBendState()` 2=展平，1/3=折叠态。
  - `info`：回读 SheetMetal 参数（Thickness/BendRadius/KFactor/BendTableFile 等）、SMBaseFlange 参数、Hem 定义（含 AngleDeg/edgesCount）、FlatPattern、实体 IsSheetMetal、bendState、bbox/体积。
  - 铰链节之间的豁口用普通 `build`/`cut` 拉伸切除即可，对钣金件有效；不另设 op。
- 新增 JS 工具 `sw_forge_sheet_metal`（`packages\core\lib\tools\sheet_metal.js`），已在 `packages\core\index.js` 注册并写入 GUIDE；`TOOLS.md`、`SKILL.md`（仓库版 + 豆包装机版）、`NOTES-internals.md` 同步。
- 实测：`/reload` 后 `opCount=87`；只读打开 `合页钣金模板.SLDPRT` 调 `sheet_metal {action:"info"}` 正确回读 `钣金6`（板厚 4、折弯半径 0.7366、K 0.5）、`基体-法兰1`、`褶边1`（Type=3 rolled、300°、R6、Length/Gap 10）、`平板型式6`、`bodyIsSheetMetal=true`。未再新开临时件。

## [0.2.2] 2026-12-17（装配配合补 `limit_angle` 限位角度配合）

背景：合页（#9）装配需要 0–180° 开合限位。用户在 `合页.SLDASM` 手工建了 `LimitAngle1` 当样板；实测限位配合不能走 `AddMate5`，要走 `IAngleMateFeatureData`：

- `ops_assembly._mate` 新增 `mate_type=limit_angle`（别名 `limitangle` / `angle_limit`），必填 `min_angle_deg` / `max_angle_deg`（>`max>min` 校验），可选 `angle_deg` 初始驱动角（越界自动钳到区间内并回 `driving.clamped`），`flip` 即 `FlipDimension`（未显式给 align 时沿用旧约定取 anti），`align` 映射 `MateAlignment`。
- 新增 `_create_limit_angle_mate`：`doc.CreateMateData(6)` → `VARIANT(VT_ARRAY|VT_DISPATCH,[o1._oleobj_,o2._oleobj_])` 塞 `EntitiesToMate`（Python list/tuple 会被静默吞空）→ 写 `MinimumAngle/MaximumAngle/Angle/FlipDimension/MateAlignment` → `doc.CreateMate(md)`（返回 `MateLimitPlanarAngleDim`）→ 重建 → 可选写 `Parameter("D1@"+mateName).SystemValue`（弧度）再重建。回包新增 `driving{param,requestedDeg,angleDeg,clamped}` 与 `definition{minimumAngleDeg,maximumAngleDeg,angleDeg,flipDimension,mateAlignment}`。
- 实测（合页副本）：`a=合页-页板B-1/right`、`b=合页-页板A-1/right`、`min 0/max 180/angle_deg 90/flip:true` → 建成 `LimitAngle2`，回读 definition 全一致、`D1@LimitAngle2=90°`；原型实拨 0/45/90/135/180° 对应页板 B −180/−135/−90/−45/0°，越界（200°/−30°）静默夹到 180°。
- `lib/tools/assembly.js`：`mate_type` enum 加 `limit_angle`，新增 `min_angle_deg`/`max_angle_deg` 参数，输出追加“限位角度 x°~y°（驱动尺寸 D1@…）/当前驱动角…”
- 文档：TOOLS.md、`SKILL.md`（仓库与装机两份同步）、`docs/skills/sw-forge/NOTES-internals.md` 追加内幕。

## [0.2.2] 2026-12-17（试验预算闸 dev_gate：dev_new 进门就过闸，遏制测试件无休止浪费）

背景（用户点名）：8 字形莫比乌斯环调参一晚，`dev_new` 连开 **26** 个测试件（twist 86/88/90/92 各一件、B2 86~94 各一件、LIFT 0/0.9/2.0 又各一件、再加 A1/A2/B1only/半A/半B 探针…），SW 里堆到 27 个文档、`work\tests` 留下 27 个文件。原来的文档预算守卫（`forge_server.run_op`）**只拦 `new/open/mesh_import`，`dev_new` 完全绕过它**；而且它数的是「此刻开着的文档数」，「建一件→测完关掉→再建一件」的循环永远不触发。

- **`ops_dev.dev_new` 接入试验预算闸**（账本 `work\tests\_ledger.json`，同一目录固定文件）：
  1. `purpose` 必填（一句话：这一件验什么，≤160 字），缺了 `BAD_REQUEST`；
  2. 窗口预算：每窗口默认最多新建 **4** 件（`SW_FORGE_TEST_BUDGET`），超了 `TEST_BUDGET`，回包列本窗口已建清单（stem + purpose）+ 三条出路（同件退特征改参数复验 / 先量数值再定参数 / `dev_gate reset` 或 `force`）；
  3. `force:true` 越过预算必须附 `why`（`TEST_FORCE_WHY`），每窗口最多 **2** 次（`SW_FORGE_TEST_FORCE`），超了 `TEST_FORCE_CAP`；
  4. 还开着的测试件 ≥ **4**（`SW_FORGE_TEST_OPEN_LIMIT`）→ `TEST_OPEN_PILE`；tests 目录遗留 `测试_*.SLDPRT` ≥ **12**（`SW_FORGE_TEST_PILE`）→ `TEST_PILE`；
  5. 窗口 30 分钟无动作自动开新窗（`SW_FORGE_TEST_IDLE_MIN`）；回包带 `gate:{window,used,budget,remain,forceLeft}`。
- **新增 op `dev_gate`**（JS 工具 `sw_forge_dev_gate`）：`{}` 看现状（allowNext / blockers / windowParts / openTests / diskCount）；`{reset:true, note:"…"}` 手动开新窗（note 必填）。
- **`dev_close` 补 `stale:true`**：不配 doc，一次删掉 tests 目录里当前没开着的全部 `测试_*.SLDPRT`（只删测试目录）；关/删成功后回写账本条目的 `closed/deleted`。
- `dev_list` 增加 `gate:{used,budget,remain}`。
- `lib/tools/dev.js`：`sw_forge_dev_new` 参数补 `name/purpose/index/force/why`，`sw_forge_dev_close` 补 `delete/stale`，新增 `sw_forge_dev_gate`。
- 实机验证（桥 reload 后）：`dev_gate {}` 看窗口 → `dev_new` 不带 purpose 被 `BAD_REQUEST` 拦 → 带 purpose 建 1 件记账成功 → `dev_close delete:true` 删文件并回写账本 → `dev_gate` 显示 used=1/4、remain=3。

## [0.2.2] 2026-12-16（建件即命名 + 关件必须点名：一次误关 3 个文档换来的两条闸）

背景（当天实撞）：收尾想关一个测试草稿，写成 `close {"title":"零件6","save":false,"force":true}`。`close` 的正名是 `doc`，`title` 被**静默忽略** → 落到"没点名"分支 → 按"关掉本桥建的全部"执行；再叠 `save:false` 就成了丢改动全关。日志：

```
close args={title:零件6} ok=true ms=5133
  res.closed = [百岁山瓶v3.SLDPRT, 滚花螺母_v4.SLDPRT, 零件6]   ← 别人正在测的活件被一起关掉
```

根子是两件事：**参数名写错不报错反而变成更危险的默认动作**；**文档没名字（零件1/零件6）时认不出谁是谁**。改法两条一起落：

- **参数白名单**（`ops_doc._check_args`）：不在白名单里的参数名直接 `BAD_REQUEST：close 不认识参数 title（可用：…）`，不再"听不懂就当没传"。`close / new / dev_new / dev_close` 已接。
- **关件必须点名**：`close` 只认 `doc`（标题或路径）；不点名且没 `all:true`（或 `untitled:true`）→ `NEED_TARGET` 并列出当前打开的文档。以前 `close {}` 等于"关全部"，现在必须显式 `all:true`。
- **建件即命名**：
  - `new {name:"滚花螺母_v5"}` → 新建后立刻 `SaveAs` 到 `out\滚花螺母_v5.SLDPRT`，回包带 `name/path/named:true`；存不上就把这个没名字的壳关掉，不留在 SW 里；
  - `dev_new {name:"圆周阵列"}` → `work\tests\测试_圆周阵列_01.SLDPRT`，**不给 name 直接报错**，不再产「零件N」；编号自动续（`_01`、`_02`…），复现用 `index` 钉住；旧编号取目录里已有 `测试_<方向>_NN` 的最大值 +1；
  - `dev_close` 补 `delete:true`：关掉后连文件一起删，**只删 `work\tests` 里的**，别处一律 `NOT_TEST`；`dev_list` 增加 `tests/testCount/testDir` 三栏。
- 重名不覆盖：目标已存在直接 `FILE_EXISTS`，要新版本换号。
- **离线验证**（打桩，不连 SW，7 项全过）：① `close{title:…}` → `BAD_REQUEST` 且一个文档都没关；② `close{}` → `NEED_TARGET` 并列出 2 个文档；③ `close{doc:…}` 只关那一个（`close_document` 调用记录只有它）；④ `dev_new{}` → `BAD_REQUEST：必须带名字`；⑤ `dev_new{name:"关件安全"}` → `测试_关件安全_01.SLDPRT` 落 `work\tests`；⑥ `new{name:"滚花螺母_v5"}` → `滚花螺母_v5.SLDPRT` 落 `out`；⑦ `dev_close{doc:百岁山瓶v3, delete:true}` → `NOT_TEST` 且未动它。
- 实机待窗口：桥被子进程占用时会 `409 JOB_RUNNING`，拒绝 reload 以免杀掉别人在跑的 op；本条的 SaveAs 实机验收排在下一个空闲窗口。

## [0.2.2] 2026-12-16（inspect 变快：判"要不要跑拓扑自检"不再先付最贵的代价）

背景：`inspect` 是流水里调用最多的 op（405 次），总耗时 5228 s，其中**只占 90 次的 >10 s 调用吃掉 4498 s（86%）**，最慢一次 266 s。分段打点定位到：`geometry_diag` 为了数面先 `body.GetFaces` 取整个面数组，而这正是最贵的一步。

- **实测（滚花螺母_v4，1749 面）**：`GetFaces` 29–45 s；而 `GetFaceCount` 15.5 ms、`GetEdgeCount` 2.8 ms、`GetVertexCount` 12 ms，**数出来的值完全一致**（1749 / 4688 / 2940）。边/顶点原来也是取数组 `GetEdges/GetVertices`，同样数分钟级。
- 改法：`geometry_diag` 判定与统计全部改走计数属性，**只有真要逐面扫时才取面数组**；没有计数属性时保留取数组的兜底。跳过分支也带 `timings.countMs`。
- 回包新增分阶段耗时：`inspect.data.timing = {snapshotMs, featuresMs, diagMs}`；`geometry_diag.timings = {countMs, facesMs, scanMs}`。以后慢在哪一段直接看数，不用猜。
- 实机验收：
  - 轻化冷开 + 立刻 `inspect`（滚花螺母_v4）→ **3.0 s**（快照 54 ms / 特征树 2169 ms / diag 97 ms，其中数面 `countMs=10.4`），`geometry_diag.skipped=true, face_count=1749`；改前同件流水记录 169 s。
  - 正确性 A/B（Ø30×10 圆柱 + 2.6 宽通槽 + 圆周 60 份，确定性件）：改前/改后 `geometry_diag` 逐字段一致——实体 1 / 面 62 / 边 180 / 顶点 120 / 平面面积 1660.3 mm² / 体积 4528.032 mm³。
  - 62 面小件分段：`countMs 14 / facesMs 2545 / scanMs 9865`（逐面约 160 ms），说明 `>150 面跳过` 这条线本身是合理的，坑只在"为跳过而取数组"。

## [0.2.2] 2026-12-16（归属簿落盘：跨进程认得自己建的文档，垃圾件能关了）

背景：生产流水 6999 条记录里 `close` 失败 20 次，其中 **11 次 `NOT_MINE`**，消息全是「工程图3/4/6 - 图纸1 不是本桥新建/打开的文档，不能自动关」——`drawing` 建的工程图永远认不回来，关不掉，越堆越多（正是用户点名的"垃圾零件关不掉"）。根因两条：

- 归属簿 `OWNED` 只在内存里，桥**每个 job 都新起一个子进程**，上一轮建的文档下一轮就成了"不是本桥的"；
- 登记只认"op 结束时**活动文档**"，而 `drawing` 建完工程图后焦点会切回模型，工程图从来没被登记过。

改法（`forge_server.py`）：

- **账本落盘**：`$SW_FORGE_OWNED_FILE`（默认 `$SW_FORGE_LOG_DIR\owned-docs.json`，格式 `{version, seq, docs:{key:entry}}`）。`_own_load()` 在模块导入时读回，`_own_add/_own_refresh` 变更后按 `(条数, seq)` 指纹去重写盘（临时文件 + `os.replace` 原子替换）；坏文件/写失败只记一笔 stderr，绝不挡住 op。
- **增量认领**：新增 `_own_snapshot/_own_claim`，派发前后对比打开的文档集合，**新出现的全部认领**（`drawing` 建的工程图也能认），没有新文档时再兜底登记活动文档（`save` 改路径、`build` 落在已有件上）。
- **认领名单**：`new/open/save/build/mesh_import` → 增加 `drawing`、`dev_new`（`_OWN_OPS`，只这一处定义）。
- **账本自洁**：条目带 `last`，超过 `_OWN_TTL_DAYS`(14) 天没再出现的读盘时丢掉；条数上限 `_OWN_LIMIT`(400) 按 `seq` 留最新；`_own_refresh` 把已关闭的划掉并回写。`close` 关完立刻对账回写（`untitled:<标题>` 键没有路径兜底，留着会被 SW 复用的同名新件误认）。认不出来的仍然不关（保守方向不变）。
- 隔离单测 13 项全过：`drawing` 认领、落盘格式、跨进程读回认人、未登记件不认、对账回写、TTL 过期丢弃、坏账本静默、400 条上限与"留最新"。
- 实机（SW2024，桥 `sw` 端口 47901）：`dev_new` → 账本落 `logs\owned-docs.json`（`untitled:零件1`）→ `POST /reload {force:true}` 换子进程 → `close {doc:"零件1"}` **成功关闭**（修复前此路径必 `NOT_MINE`）；`capture {"view":"iso"}` 不给 path 直接出 `out\零件1-iso-<时间戳>.png`（16 KB，`autoPath:true`）。

## [0.2.2] 2026-12-16（`capture` 不给 path 也能拍）

背景：生产流水里 `capture` 有 5 次 `BAD_REQUEST：capture 需要 path`——工具要求一个模型记不住、也不影响结果的必填项。

- `ops_doc.capture`：`path` 改为可选，不给就自动落到 `outDir`（默认 `C:\Temp\internal\work\out`）下的 `<文档标题>-<视角>-<时间戳>.png`，返回里带 `autoPath:true` 和一句 note；给了 path 行为完全不变。

## [0.2.2] 2026-12-16（桥层事件落盘：`sw_forge_log source=bridge`）

背景：子进程的流水账只记"op 干了什么"；桥自己对请求做的事（BUSY 拒绝、pending 回执、看门狗 stalled、reload、子进程启停与意外死亡、超时）以前只在内存 `/health`、`/jobs` 里，桥一重启就清零，事后查不了"为什么被拒/子进程为什么死"。

- **`swd.py` 桥层事件流水**：落盘 `logs/bridge-events-YYYYMMDD.jsonl`（按天分文件，自动清理 30 天前；写入失败静默吞掉，不影响转发）。事件：`daemon_start/daemon_stop`、`child_spawn`、`child_ready`（带 op 数/启动耗时）、`child_exit`（pid/rc/预期原因或 `died` 意外/最后 4 行 stderr）、`job_submit`、`job_end`（ok/code/ms/失败消息）、`busy`、`pending`、`stalled`（每个 op 只记一次）、`reload` / `reload_denied`、`bad_request`、`daemon_error`。
- **HTTP 接口**：新增 `GET /events?tail=&kind=&day=`；`GET /health` 的 `paths` 增加 `eventsDir` / `eventsFile`；`sw events` 可直接看。
- **工具侧**：`sw_forge_log` 新增 `source=bridge`（配合 `tail` / `kind`），仍是一个工具、一个 `journal` op——`journal {"source":"bridge"}` 读桥层事件，不增加 op 总数；`source` 省略行为不变。
- 隔离单测：写入/按 kind 过滤/`tail` 非数字与 `kind` 非字符串回落/无文件时回空带提示。

## [0.2.2] 2026-12-16（日志流水账可靠性加固）

背景：流水账是建模复盘与优化的唯一底账，逐项修掉几处会在长期使用中咬人的隐患。

- **`runs()` 只认录制文件**：旧实现把日志目录里所有 `*.jsonl` 都当 run（同目录有 `o1-live-*.jsonl` 采样、`*.oldlogs.jsonl` 备份），journal 不传 run 时可能挑错文件。现在按 `run-<8位日期>-<6位时间>-<pid>[-bN].jsonl` 严格匹配、按 base 归组；`pick_run` / `journal` 只会拿到真正的 run。
- **分片续记修正**：单文件超 6 MB 换 `-b1/-b2/…` 分片，run 标识（`RUN["base"]`）与 `seq` 跨分片延续不变；`read()` 把同 run 全部分片按序拼起来读，`summary` 仍基于整 run；`runs()` 的 `bytes` 是各分片之和。旧实现用时间秒数命名分片（同秒会撞名）且分片后 run id 漂移。
- **写入串行化**：`_write()` 加进程内可重入锁；MCP HTTP 模式（ThreadingHTTPServer）并发请求同时记 op 时，seq 递增、换分片、写行不会互相插花。8 线程 ×50 条并发 + 强制轮转实测 401 条跨 12 分片 seq 连续无重号。
- **写入原子性与失败可见**：`_write()` 成功才递增 `seq`，失败记下 `last_error` 并返回 False；`journal_mark` 写入失败时回 `{ok:false, error}`（`sw_forge_log_mark` 会提示“标记没写上”），不再假装成功。
- **读日志自身不报错**：`journal` 的 `tail/since` 传字符串或乱填一律回落默认；缺 run 的提示照旧；`read()` 只读一次文件（之前读两遍，可能前后不一致）；坏行/半行跳过、缺分片容忍。
- **时间戳单次取时**：`_now()` 只调一次 `time.time()`，消除跨秒时毫秒位错位。
- **MCP 侧也带头行**：`forge_mcp.py` 抢到单实例锁后调 `recorder.start_session()`，MCP 进程的 run 也有 `session` 首行（之前只有桥子进程有，MCP 侧 6 个 run 缺头行；`--list-tools` 与被拒的重复进程不开空 run）。
- **未知 op 也入账**：`forge_server.run_op` 的 `UNKNOWN_OP` 分支补 `record_event`，子命令误当 op 提交（如 `up`）也能在流水账里查到。
- **桥 stderr 日志逐行 flush**（`swd.py _pump_stderr`）：之前只 write 不 flush，`sw-bridge-stderr.log` 要等缓冲满或子进程退出才更新（文件 mtime 滞后数分钟）；现在逐行刷盘（需重启桥守护进程生效，`/reload` 只换子进程）。
- 隔离单测通过：`start_session` 头行、mark、6 次分片轮转、`seq` 连续、`runs()` 过滤 `o1-live-*.jsonl`/`.oldlogs.jsonl`、同 run 分片合并、`tail` 子集与整 run `total`、半行容忍、写失败 `ok:false`。

## [0.2.2] 2026-12-16（R1：`inspect` 拓扑自检缓存 + 面数闸门 + 进度）

背景：o1 生产日志里 `inspect` 56 次占总耗时 45%（中位 11.9 s、p90 181.8 s、最大 517.6 s，2 次 `CHILD_DEAD`），
根因是每次 `inspect` 都逐面/环/边/顶点走 COM 跑 `geometry_diag`，同样的几何在"每建一步就 inspect"的循环里反复算。

- `sw_com.geometry_diag`：新增 `force` / `cache_key` / `volume_mm3` / `features` 参数；签名缓存 `_DIAG_CACHE`（上限 12 条，签名=标题|路径|落盘 mtime/size|特征树|体积）；非 force 且面数 > `DIAG_AUTO_FACE_LIMIT`(150) 直接返回 `{ok:false, skipped:true, face_count, reason, hint:"diag=true"}`；逐面循环每 ~2 秒向 stderr 打 `inspect diag: 面 i/N`（桥计为进展信号）。
- `ops_doc.inspect`：先取 `features` 再跑 diag，把 volume/features 传进缓存签名；新增 `diag` 参数（`"auto"` 默认 / `"on"`/`true` 强制 / `"off"`/`false` 跳过）；`diag=false` 时回 `{ok:false, skipped:true, reason:"diag=false"}`。`view` 调 diag 时同样传体积。
- `lib/tools/inspect.js`：`sw_forge_mass_properties` 新增 `diag`(auto/on/off)，`timeoutMs` 60 s → 300 s，输出加"已跳过/缓存命中"提示。
- 实机（百岁山瓶v2，223 面）：auto 跳过、仅剩快照 ~5–20 s；`diag:true` 强制 139.5 s 完成；同参二调命中缓存 `cached:true`，5.1 s。（进度行按 2 s 刷 stderr，桥 `_pump_stderr → _sig` 计为进展信号。）
- 流水账增强：`recorder._brief_result` 对 `inspect`/`view` 记下 `res.diag`（skipped/cached/ran）与 `res.faces`，`sw_forge_log` 时间线直接显示 `diag skipped(223面)`；`index.js` GUIDE、`log.js` 工具说明和 `SKILL.md` 提示每轮开工/收尾各调一次 `sw_forge_log_mark`；顺手修 `SKILL.md` 里 `journal_mark` 参数名（`label` → 实际是 `note`）。

## [0.2.2] 2026-12-16（草稿文档守卫：探针临时零件不再留垃圾）

背景：写 HoleWizard5 探针时反复 `NewDocument` 建板、跑完不关，SW 里堆了 16 个「零件N」未保存文档，被用户点名。

`sw_com.py` 新增（探针/调试脚本用，桥的 `new` 预算守卫不变）：
- `with sw_com.scratch_part(sw) as doc:` —— 退出/异常自动 `close_document(discard=True)`；
- `new_scratch_part(sw)` / `close_scratch_part(sw, doc)` / `sweep_scratch_docs(sw)`；
- 同时在开的草稿上限默认 2（`SW_FORGE_SCRATCH_LIMIT`），超限先关最老的；
- 账本 `%TEMP%\sw-forge-scratch\open.json`，atexit 兜底全关；进程被硬杀后下一进程调 `sweep_scratch_docs` 收尾；
- 只认草稿入口建的文档，不碰用户自己开的件。

实测（5 项全过）：with 正常退出关；with 异常退出关；连建 3 个只留 2 个；sweep 全清；子进程 `os._exit` 硬退后下一进程扫掉残留。

### 升级为 SW Forge 开发工具：`dev_*` op + `sw_forge_dev_*` 工具（op 78 → 83 含 feature 包新增）
- 新增 `packages/core/py/ops_dev.py`：`dev_new`（建草稿并登记，受草稿上限约束）、`dev_list`（账本 + 还开着的未命名文档）、`dev_close`（关指定草稿或 `all:true` 全清；不在账本里的回 `NOT_SCRATCH`，不碰用户文档）。
- 新增 `packages/core/lib/tools/dev.js`：`sw_forge_dev_new` / `sw_forge_dev_list` / `sw_forge_dev_close`，在 `index.js` 注册并写进 systemPrompt GUIDE。
- 草稿上限改为**按进程计**：`new_scratch_part` 只清本进程最老的草稿；`sweep_scratch_docs(sw, pid=...)`；atexit 只收本进程登记的草稿（桥的常驻进程和探针进程互不影响）。
- 桥实测：dev_new ×3 只留 `零件68/69`（零件67 被自动关）；dev_close all 全清；dev_close `百岁山瓶.SLDPRT` 回 `NOT_SCRATCH`；dev_list 显示账本 0 条、未命名文档空。

## [0.1.8] 2026-12-15（修 `axis` 回包名字写死；op 仍 77）

### 修：`axis` 的 `name` 之前恒为 `"基准轴1"`
`insert_axis()` 里把返回值写死成 `"基准轴1"`，因为 `InsertAxis2` 只回 bool。
但第二根轴 SW 实际命名 `基准轴2`，调用方拿这个假名去 `plane(axis=...)` 会**绕错轴**，
且不报错。

实测代价（#5 镂空球径向钻孔）：第二根轴（前视×上视，X 轴）回包仍是 `基准轴1`，
`plane {"on":"top","axis":"基准轴1","angle_deg":66.42}` 实际绕 Y 轴转了水平面，
偏移出的"切平面"与球面不相交，`FeatureCut4` 四种组合全 `COM_NULL`。

现在改成：`InsertAxis2` 之后读 `Extension.GetLastFeatureAdded` 取真实名字
（兜底遍历树取最后一个 `RefAxis`），回包多一个 `nameVerified` 字段；
两根轴实测分别回 `基准轴1` / `基准轴2`，`nameVerified: true`。

### 同轮踩到、未改（记录在案）
- **`inspect` 在带阵列的件上会跑 30 s+**，且偶发回空包（`data` 里没有
  `volume_mm3`）。写脚本时必须判空重试，不能把 0 当成"模型崩了"。
- **`feat_shell` 在没有实体时也回 `ok:true`**（空文档照样"抽壳成功"），
  靠体积差才能判真伪。

## [0.1.7] 2026-12-15（新增 `section`：任意面剖面视图，op 76 → 77）

### 新增 `section`（剖面视图 / 图形剖切）
对应 SW「视图 > 显示 > 剖面视图」面板。`on`（基准面）/`face_point_mm`（实体平面）
+ `offset_mm` + `rot_x_deg`/`rot_y_deg` + `reverse` + `cap`/`cap_color` +
`graphics_only`/`zonal`/`transparent` + `second`/`third` 第二三剖切面，
`clear`（默认删旧建新）/`remove`（只删）。

底层是 `IModelViewManager.CreateSectionView(ISectionViewData)`，
`sw_com._SECTION_DISPID` 里按 dispid 读写全部属性。

### 实测（本机 SW2024 SP0.1）
| 用例 | 结果 |
|---|---|
| 前视基准面剖 Ø40×60 圆柱 | ✅ 图上是半个圆柱，孔被剖成半槽，剖面盖呈灰面 |
| 上视 + `offset_mm:30` + `reverse` | ✅ 前视图量出 40×30，切在 30 mm 处 |
| 上视 + `rot_x_deg:30` | ✅ 斜切，底口明显翘起（任意角度成立） |
| 弹垫 v12 前视剖 / 斜剖 | ✅ 线圈被剖成月牙，盖面可见 |
| `face_point_mm` 顶面（y=60） | ✅ 回包里带法向 (0,1,0)、面上点、面积 1143.54 mm² |
| 孔壁点 / 实体外点 | ✅ 抛 `NOT_PLANAR`，说清"点在曲面或不在实体上" |
| `remove` | ✅ 有剖面→`removed:true`；本来没有→`false`（不是失败） |

### 三条踩出来的硬约束
- **剖面是显示状态不是特征**：`inspect` 的体积/面数/包围盒一点不变
  （弹垫 v12 剖前剖后都是 1455.4 mm³ / 10 面 / 27.3×27.2×8.2）。
  唯一的证据是出图——`view`/`capture` 的 `SaveBMP` **会带剖切**。
- **`doc.ModelViewManager` 没有类型信息**：按名字查成员一律「找不到成员」，
  只能按 dispid 调（23/21/22）。`ISectionViewData` 的属性也是 `InvokeTypes` 直接读写，
  且 `argTypes` 必须与实参个数对齐（`()` + 1 个实参会报 TypeError）。
- **`GetFirstPlaneParameters()` 会让 SW 崩**（RPC 失败、进程消失，实测两次）。
  `GetDynamicCenterTransform` 只回 None。要读数只能靠截图。
- **`SelectByID2("", "FACE", x,y,z)` 是按屏幕投影选面**，与点是否真在面上无关：
  同一个模型点在前视下选回来的是圆柱侧面。所以 `face_point_mm` 改成离线判：
  面 `Identity==4001` + `|n·(P-P0)|<=0.05 mm` + 面包围盒包含点，多张命中取最近。
  （`ISurface.PlaneParams` 前 3 个数是法向、后 3 个是面上一点，实测顶面
  =(0,1,0, 0,0.06,0)。）
- **方向语义**：`reverse=false` 切掉基准面**法向所指**那一侧。拿上视剖 y∈[0,60] 的件，
  默认整件被切光（图上一片空白只剩原点）——不是失败，是方向反了。
- **副作用**：剖完文档 `dirty=true`，关件会问保存。纯看图不想留痕就 `remove` 再关。

### 配套
- MCP `sw_view` 加 `action` 参数：`view`（默认）/ `section`。
- SKILL 增「剖面视图 section」一节，面板字段 ↔ 参数对照表 + 上面五条约束。

## [0.1.6] 2026-12-15（`feat_sweep_cut` 按「切除-扫描」面板全参数化）

### 改动
- `feat_sweep_cut` 从 6 参数扩到面板全量：`profile_type`（sketch / circular / solid）、
  `circular_diameter_mm`、`guides`（mark=4）、`merge_smooth`、`start_matching` /
  `end_matching`、`twist` / `twist_angle_deg`、`keep_tangency`、`advanced_smoothing`、
  `alignment`、`path_align`、`propagate`、`feat_scope`、`auto_select`、`direction`。
  22 个 API 位全部对上（顺序用 makepy 生成的包装逐名核对过）。
- 回包新增 `removed_mm3`（切掉多少料）与 `options`（实际生效的档位），
  能一眼看出"特征建出来了但没切到料"。

### 实测（本机 SW2024 SP0.1，Ø40×60 圆柱 + 螺旋路径）
| 面板档位 | 结果 |
|---|---|
| 草图轮廓（垂直路径的 3D 草图楔形块） | ✅ `切除-扫描1` / `SweepCut`，−696.911 mm³ |
| 圆形轮廓 Ø3 | ✅ −549.731 mm³（3 圈螺旋油槽） |
| 薄壁特征（圆形轮廓 + 1.00 mm 同款档位，实测 0.5 mm） | ✅ 特征名 `切除-扫描-薄件1`，−429.648 mm³（与实心档不同量，确认生效） |
| 实体轮廓（SOLIDBODY） | ❌ SW 静默失败 |
| 扭转控制（TwistCtrlOption 1/2 + 45°/720°） | ⚠️ 参数落到位但几何零变化 |
| 合并平滑的面 / 起始·结束相切 / 对齐 / 传播 | ➖ 参数透传成功，几何上无可观测差异（拓扑类选项） |
| 引导线 | ➖ 参数已按 mark=4 选入，未构造喂得上的引导线做验证 |

- **实体轮廓这一档不要用**：`SelectByID2(body,'SOLIDBODY')` 是成功的
  （`SelectionManager.GetSelectedObjectType3` 回 **76 = swSelSOLIDBODIES**），
  但 `InsertCutSwept5` 一律不建特征、体积不变。已试：mark 0/1/4 三种组合、
  `BODYFEATURE` 选择、`UseFeatScope`/`UseAutoSelect` 四种组合、螺旋路径与草图路径、
  体相交与体不接触——全失败。现在 op 会直接抛 `SWEEP_CUT_NO_SOLID_PROFILE`，
  并提示改用草图轮廓或圆形轮廓，不再让人误以为是自己轮廓画错。
- **扭转控制同理**：`TwistAngle` 按弧度传入（类型库 `(5,1)` = VT_R8），
  45° 与 720° 切掉量完全相同 → SW 在切除扫描上忽略这一档。要用扭转，
  等以后走扫掠**凸台**再验。

### 空切保护
- 调用后 `removed <= 1e-6` 抛 `SWEEP_CUT_EMPTY`。这次"刀在实体外"的用例实测
  仍切到了料（螺旋半径给大了照样会穿进实体），所以这条守的是"轮廓落在材料外侧"
  这类真空切，不是所有不接触都会被它能抓到。

## [0.1.5] 续 · 2026-12-15（axis + feat_sweep_cut）

### 新增 `axis`（建基准轴）
- 症状：`plane` 的角度模式要求 `axis`（如 `基准轴1`），但**新零件里一根轴都没有**，
  `SelectByID2('基准轴1','AXIS')` 直接 `COM_ERROR：选不中基准轴`；而"任意角度下刀"
  又只有绕轴转面这一条稳路。
- 改法：`insert_axis(doc, refs=["top","right"])` —— 选中两张基准面（mark 0/1）后
  `InsertAxis2(True)`。返回里 `name` 固定写 `基准轴1`（`InsertAxis2` 只回 bool，
  拿不到对象；新件第一根必然是这个名）。
- 实测：`{"op":"axis"}` → 之后 `{"op":"plane","on":"top","axis":"基准轴1","angle_deg":169.4}`
  → `n=(-0.184,-0.983,0)`、`v=(-0.983,0.184,0)`、`u=(0,0,1)`，
  即"含第 θ 度半径线、且含 Z 轴"的竖直面，法向正好是该角度的切向。
- **角度语义**：面里含的是**第 θ 度那条半径方向**（不是法向）。要法向对准 φ 的切向，
  θ 就取 φ 本身。`angle_deg=0` 会被拒（`BAD_REQUEST：角度不能为 0`），用 0.5 代替。

### 新增 `feat_sweep_cut`（扫掠切除 / 扫掠刀体减料）
- 补的是"切面要随螺旋扭转"的缺口：平面 `cut` 永远直纹，弹簧垫圈端头斜剪、
  螺纹收尾、螺旋油槽都做不了。
- API：`IFeatureManager::InsertCutSwept5`（22 参，2024 tlb 实读；`InsertSweptCut`
  这个名字**不存在**）。**方法在 IFeatureManager 上**，`doc.InsertCutSwept5`
  报 `AttributeError`，必须 `doc.FeatureManager.InsertCutSwept5`。
- 22 参固定填法：`True, False, 0, False, False, 0, 0, IsThinBody, th1(m), th2(m),
  ThinType, 0, True, True, 0.0, False, False, False, False, False, 0.0, 0`。
- 判成功：先记调用前的 `GetLastFeatureAdded` 名字，调用后**名字没变就算失败**
  （扫掠类失败时 `GetLastFeatureAdded` 回上一特征，单看类型名会假阳性）。
- 实测：#8 弹簧垫圈终点端，0.03 圈短螺旋（`plane` 沿 front 偏移出起点高度 +
  `start_angle_deg` 给起始角）当刀路，楔形轮廓 4 线，`切除-扫描1` / `SweepCut`，
  体积 1 479.513 → 1 471.030（−8.483）。

### 两条连带坑
- **`plane(curve, point)` 建出来的是 3D 草图面**：`sketch` 能画、`sweep` 能吃，
  但 `extrude`/`cut` 不认 3D 草图当轮廓 → `FeatureCut4` 四种组合全 `COM_NULL`。
  要在这种面上切除，必须先 `axis` + 角度面，或者改走 `feat_sweep_cut`。
- **`feat_helix` 回包的 `startPointMm` 不认 `start_angle_deg`**：给了起始角，
  回包起点仍是角度 0 的位置。要给轮廓面定位，起点得自己按
  `(R cosφ, R sinφ, z)` 算，别用回包值。

格式大致照 Keep a Changelog，版本号用语义化：补丁号修 bug，次版本号加工具，主版本号改协议。

**版本纪律：版本号跟着验收走，不跟着改代码的节奏走。** 凡是尚未在真实会话里验收过的改动，
一律并进当前未发布的那个版本，不另开新号；修掉自己上一轮引入的 bug，也不单独立版本。
只有用户实际用过一轮、确认这批可以了，才抬号。

> **版本口径（2026-12-11）**：五包统一 `0.1.5`（此前 `0.1.4` 口径作废）。
> 12-10 与 12-11 的改动（参数写法兼容、`dimension.sketch`、DFM、工程图四件、装配实体面、孔径标注闭环、DXF/DWG 导出）全部并入 `[0.1.5]`。
> 此前过程号 core `0.3.0` / feature `0.4.0` / surface·mesh·param `0.2.0` 只作历史。
>
> **计数口径（2026-12-11 发布 0.1.5 时）**：本包注册 **26 个工具**；桥合并五包共 **54 个 op**（含 `journal` / `journal_mark`），对外注册工具 **53 个**（`mesh_to_surface` 封存未注册）。下文 0.1.3 段里的"36 op / 35 工具 / core 12"是当时的快照，已作废。
>
> **当前口径（2026-12-14 代码实读，补注后）**：本包 **43 个工具**、桥合并五包 **74 个 op**、对外注册工具 **73 个**（core 43 / feature 16 / surface 6 / mesh 3 / param 5）。73 与 74 差 1，只差封存未注册的 `mesh_to_surface`。12 个"只有 op"的入口（`capture`/`ref_geometry`/`sketch_lengths`/`sketch_mirror`/`material`/`materials`/`drawing_pick`/`drawing_dimension`/`drawing_dimensions`/`gb_lookup`/`drawing_check`/`feat_mirror`）已于当日补成工具。**上面 12-13 与 12-11 的数字只作历史，别再引用。**

---

## [0.1.5] 续 · 2026-12-15（草图实体统一关推理：`_draw_entities` 包 AddToDB）

### 修复

`sketch` 画的所有图元现在都在 `AddToDB=True` 下创建，SW 的草图推理不再参与。

- **现象**（弹簧垫圈端切）：同一份脚本重跑，端切切除量在 142.870 与 184.337 之间跳；
  换坐标后更极端——`FeatureCut4` 四种组合（single×Dir）全返回 None，报 `COM_NULL`
  "草图没有封闭轮廓"。
- **判据链**：先用长度探针定位。上视面画 `(40,0)→(50,0)` 量出 10.000、
  `(0,40)→(0,50)` 量出 10.000、`(-50,0)→(-40,0)` 量出 10.000，**只有贴着扫掠体的
  `(12,0)→(22,0)` 量出 9.337**（期望 10）。四点对比说明：模型远处的坐标是准的，
  靠近实体就被吸走。端切轮廓贴着零件，于是 4 条边的段长被改成
  `3.675 / 1.998 / 0.95 / 3.379`（期望 `3.5 / 2.6 / 1.3 / 3.406`），轮廓变形后切不到料。
- **真因**：`CreateLine` 等图元创建时 SW 默认开推理，会把新端点吸附到已有实体的边/顶点。
  这跟 `arc` 当初被吸成 90° 是同一个坑，但 `arc` 里只对它自己那一段加了 `AddToDB`，
  其余图元仍然裸露。
- **改法**：`_draw_entities` 拆成 `_draw_entities_raw`（原实现不动）+ 薄包装，
  包装里存旧值、设 `AddToDB=True`、`finally` 还原。所有实体类型（line/rectangle/
  circle/arc/spline/polyline/point）一次性覆盖，`arc` 内层再设一次也不冲突。
- **验收**：关推理后探针 `(12,0)→(22,0)` = 10.000，端切轮廓 8 段全部对上解析
  （`3.5 / 2.6 / 1.3 / 3.406` 与 `3.5 / 3.966 / 1.3 / 3.3`）；弹簧垫圈两端各切一刀
  （17.107 / 17.117 mm³），连跑两轮读数逐位相同：V=2 191.483、S=2 001.254。

### 连带发现（未修，留档）

- **`GetBodyBox` / `Face2.GetBox` 对螺旋扫掠体会给虚胖的包围盒**：同一件的三角化
  5 316 个顶点，半径恒为 13.550（内 8.100），X、Y 都是 ±13.550，按 30° 分箱的最大半径
  全 13.55；而 `GetBodyBox` 报 Y ±14.252（差 0.70）、X ±13.580（差 0.03）。
  即 Y 向 28.50 是**包围盒估虚**，不是几何缺陷——以后核对薄壁回转/螺旋件不能只信 bbox。
- `build` 的步骤级 `ok` 与最外层 `ok` 不同源：`cut` 失败时外层仍 `ok:true`，
  要看 `data.ok`。这条和 `sweep` 的假阳性同源，未修。

---

## [0.1.5] 续 · 2026-12-14（补注 12 个"只有 op"的入口为正式工具）

### 新增

工具 61 → **73**（core 32 → 43、feature 15 → 16），与桥 74 个 op 只差封存的 `mesh_to_surface`。

- `packages/core/lib/tools/capture.js`：`sw_forge_capture`（capture）、`sw_forge_ref_geometry`（ref_geometry）
- `packages/core/lib/tools/sketch_extra.js`：`sw_forge_sketch_lengths`（sketch_lengths，带 `segDetail`）、
  `sw_forge_sketch_mirror`（sketch_mirror）
- `packages/core/lib/tools/drawing_dim.js`：`sw_dwg_pick` / `sw_dwg_dimension` / `sw_dwg_dimensions`
  （对应 drawing_pick / drawing_dimension / drawing_dimensions）
- `packages/core/lib/tools/gb.js`：`sw_gb_lookup`（gb_lookup）、`sw_dwg_check`（drawing_check）
- `packages/core/lib/tools/material.js`：`sw_doc_material`（material）、`sw_doc_materials`（materials）
- `packages/feature/lib/tools/feature.js` 追加 `sw_feat_mirror`（feat_mirror）
- `packages/core/index.js` / `packages/feature/index.js` 接线 + GUIDE 补名

### 约定

- **参数名不许自造**：`capture` 的 `out_width` / `out_height` / `zoom_out` / `margin_rounds` /
  `hide_refs` / `ref_kinds`，`materials` 的 `list_all` 全是 **snake_case**——op 侧只认这些键，
  写驼峰会被静默丢掉（`registry.withAliases` 的驼峰→蛇形补丁只补反方向）。
- 工程图三件按固定顺序用：`sw_dwg_pick` 拿 `{type,index}` → 喂 `sw_dwg_dimension` 的 `a`/`b` →
  `sw_dwg_dimensions` 看清单/挪位置。跳过 pick 猜 index，选中态会静默失败。
- `sw_dwg_check` / `sw_gb_lookup` 是纯文本/纯查表，**不需要 SW 在跑**；判不了的项（压线、线宽、
  粗糙度朝向）一律不判。

### 验收

- JS 侧冒烟（`work/smoke_tools.mjs`，不连 SW、不经宿主）：27 个工具构造成功、名字无冲突、
  每个参数都有 description、17 个渲染分支全部出得了文本。
- 真机逐工具打一轮**还没做**——需要重启宿主让新工具进列表后再过一遍（`feat_mirror` 与
  `drawing_dimension` 最值得先打，它们有"选择集/自检回滚"这类易错点）。

### 修复

**`arc` 的 `through` 被丢、实建弧恒 90°**（2026-12-14，三层坑逐层挖出）：

- **现象**：弦长 10 的弧，矢高 0.5 / 1 / 3 全建成同一个弧，弧长 11.1070 = 弦长 × 1.1107
  （半径被钉成 弦长/√2、扫掠恒 90°），`through` 只在 180° 以上才影响翻向。
- **坑一**：`Create3PointArc(from, to, through)` 第三点无效。
- **坑二**：类型库里 `CreateArc(P1,P2,P3,Dir)` 是**旧 4 参签名**（4 个 VARIANT 数组），按 10 个
  浮点传会错位；`CreateArc2` 在 SW2024 动态派发里**根本不存在**（按名
  `AttributeError: <unknown>.CreateArc2`、按 dispid 66063「找不到成员」），
  `gencache.EnsureDispatch` / `GetTypeInfo` 也都不可用。
- **坑三（真因）**：10 参 `CreateArc(XC,YC,ZC, XS,YS,ZS, XE,YE,ZE, Direction)` 本来就是对的，
  错的是 **SW 草图推理在退出草图时把弧终点吸附成「起点−90°」**（弦长 10、矢高 3 的 123.9°
  弧没事，87.2° 弧被改成 90°）。
- **改法**（`packages/core/py/sw_com.py`）：新增 `_circumcircle_mm`（离线解外接圆心）与
  `_arc_ccw`（`through` 在 from→to 的逆时针段内则 +1，否则 −1），`CreateArc` 前后
  try/finally 切 `SketchManager.AddToDB = True` 关推理，建不出来才兜底退回 `Create3PointArc`。
- **验收**：`work/probe_arc_sweep.py` 七档扫掠角 60 / 80 / 87.2 / 90 / 100 / 120 / 150°
  弧长误差全 ≤0.0005%、实建 R 与解析一致、端点一个不动；逆时针弧（10,0→0,0 过 5,3）
  12.2500 对解析 12.2495。
- **连带结论（改写 #3 波纹管的判断）**：弧被改形时 v3-a 是 30 面、体积 +2.97%；弧修准后同一张
  草图（4 波 × 3 弧 + 草图线性阵列 4）重跑 → **24 面**、V=30 437.751（解析 30 437.587，
  +0.0005%）、bbox 66.00。**相切同圆的两段弧会并成一张回转面**（3 个波谷各并内外一对，
  省 6 面）——此前"相切不减面"的结论建立在曲率不连续的错误弧上，作废。

**`sweep` 沿螺旋线只扫 0.5 圈：选路径时先试 `SKETCH`，命中螺旋线的父草图（2026-12-14）**：

- **现象**：Φ21.65 / p=2.6667 / 1.5 圈的螺旋线，扫掠只出 0.5 圈 —— V=744.249（应为
  2 225.707 的 33.4%），且 bbox Z 从 8.0 涨到 13.7。
- **判据链（逐项排除）**：0.5 圈 100%（741.965 / 741.938）、1.0 圈 0.15%、1.5 圈 33.4%；
  螺距 p=4.0 / 6.0 / 8.0 分别 33.6% / 33.9% / 34.2%（**排除"相邻圈自交"**）；
  左旋 33.33% / 右旋 33.44%（**排除旋向**）；直接用 COM 调
  `InsertProtrusionSwept4`，Propagate × Alignment × TwistCtrlOption 六组组合**全部 100%**
  （**排除参数**）。
- **真因**：`sweep()` 里 `for kind in ("SKETCH", "REFERENCECURVES")` —— 螺旋线用 `SKETCH`
  **也能选中**，但选中的是它的父草图（建螺旋线时那条圆），于是"沿路径扫掠"实际沿圆走，
  绕半圈就回头。
- **改法**：路径名含「螺旋线」或 `helix` 时把顺序反过来，优先 `REFERENCECURVES`；
  其余情况保持原顺序（普通草图仍走 SKETCH）。
- **验收**：#8 弹簧垫圈直出 2 225.707（解析 2 225.815，−0.005%）、bboxZ 8.01。
- **连带发现（未修）**：`GetLastFeatureAdded` 在扫掠失败时会返回**上一个**特征，于是
  "没建出来"仍报 `ok:true` 并回带旧体积（三段拼接时段 2 假阳性，回的是段 1 的 741.347）。
  判扫掠成功要同时核对 `created[0].name` 是不是新名字。

---

## [0.1.5] 续 · 2026-12-14（角度基准面 / 草图旋转 / 逐段端点 / 基准面补齐）

### 新增（续 · 同日晚 · 补齐基准面余下两块）

- **`plane` 的中点面 / 两侧对称**：`{"mid":[refA, refB]}`。参考可写 `{"on":"front|top|right"}`、
  `{"face_point_mm":[x,y,z]}`、`{"plane":"基准面1"}`、`{"name":"面名"}`。代码把每张面写成
  `x·n = c` 后取 `c=(c1+c2)/2`，再用 `8=Distance` 从第一参考偏移落到中间；不平行直接
  `NOT_PARALLEL`。实测：上表面 z=40 + 下表面 z=0 → origin `(0,0,20)`；前视 + 基准面1(z=30) → `(0,0,15)`。
- **`plane` 的平行过点 / 相切**：`{"parallel_to":ref,"through_mm":[x,y,z]}`、`{"tangent_to":ref,"at_mm":[x,y,z]}`
  （相切 = 平行过该圆柱面上的点，即"平面到轴心距离 = 半径"）。实测 Ø16 孔 `[0,8,0]` → y=8、
  n=(0,1,0)；R110 轮缘 `[110,0,0]` → x=110、n=(1,0,0)。
- **`plane` 的 `{"refs":[...]}` + `constraint`**：`perpendicular` 作"绕轴 90°"的角度面别名，
  `parallel` 走平行过点，`coincident` / `distance` / `angle` / `tangent` 也认。

### 修的坑（全是实测撞出来的）

- **`InsertRefPlane` 的 `128=MidPlane` 与 `2=Perpendicular` 在 SW2024 上不可用**：第一/第二/第三
  约束槽、mark 0/1 与 1/2、`136=8|128`、单面/双面/标准面/实体面共 ≥15 组，能建出面的都
  **退化成与第一参考重合**（期望 z=15 得 z=0/40），其余返回 `None`。结论：这两种约束必须自己算几何。
- **负偏移必须 OR `256=OptionFlip`**：`InsertRefPlane(8, -0.02, …)` 在实体面上不生效，
  建出的面仍贴原处；改 `8|256` + 正距离才对。
- **`_sketch_face_core` 返回的是 dict 不是 face 对象**：`info["face"]` 取面，直接当 face 用会
  `'dict' object has no attribute 'Normal'`。
- **垂直（绕轴 90°）要求轴落在基准面内**：上视 + Z 轴 90° 成立（n=(1,0,0)），
  前视 + Z 轴 90°/89° 全 `REF_PLANE_FAILED`（轴垂直于面时旋转等价面内自转，SW 判无变化）。
  报错文案已把这条写进去。

### 验收（op 级，HTTP 47901）

- 中点面 `{"mid":[{"face_point_mm":[0,0,40]},{"face_point_mm":[0,0,0]}]}` → `基准面18` origin `(0,0,20)`；
  非平行两参考 → `NOT_PARALLEL`（n1·n2=0.0000）。
- 平行过点 `{"parallel_to":"front","through_mm":[0,0,15]}` → origin `(0,0,15)`；
  相切 `{"tangent_to":"top","at_mm":[0,8,0]}` → origin `(0,8,0)`。
- 测试面已回滚、测试空件 零件6/7/8 已关闭，`手轮-键槽.SLDPRT` 树回到
  旋转2 → 基准面3 → 草图7 → 切除-拉伸2，V=283 212.725、dirty=false。

### 新增
- **`plane` 的第三种模式：绕轴角度基准面**（`axis` + `angle_deg`，可 `flip`）。
  走 `InsertRefPlane(16, ∠rad, 4, 0.0, 0, 0.0)`（16=Angle、4=Coincident），
  引用选择必须 mark 错开（基础面 0、基准轴 1）。回包带 `axes`{u,v,n}，从
  `RefPlane.GetSpecificFeature2.Transform.ArrayData` 实读——**列主序 3×3**，第三列就是法向；
  刚建的面第一次读常为 None，代码里补一次 `ForceRebuild3` 重读。
  **验收**：手轮件 `{"on":"top","axis":"基准轴1","angle_deg":30}` → `基准面3`，
  `axes.n = (0.5, 0.866, 0)`（就是 60° 径向）；在其上画轴对齐 5×40 矩形
  （`sketch_lengths` 量回 **5.0 / 40.0 / 5.0 / 40.0** = 90.0 mm）→
  `cut` 单向 10.3 + reverse → 切除 **486.44**、V=**283 212.725**、2 209.1 g、
  面 19、实体 1；面级复核槽底 200.00 mm²（n=(0.5,0.866,0)，半径 10.3）、
  两侧壁各 108.03 mm²（→ t2=2.3）、孔面 1 807.2、端面各 1 596.3。
  这条路径顺带把"斜件只能靠旋转草图"的死路绕开了。
- **`sketch` 新增 `rotate_deg`**（画完图元后选全部草图段绕草图原点转 `math.radians(角度)`，
  `SketchModifyRotate` 是 **3 个参数** CenterX / CenterY / Angle）。空白件实测 `rotate_deg:60`
  → bbox 5.98×5.358、V=82.5，转对了；**但带实体的件里退化成 1.05°**
  （同样代码切出 5.19×2.3 的歪槽，槽底仍在原方向）。回包字段 `rotateDeg`，失败抛
  `SKETCH_ROTATE_FAILED` 并退出草图 + 回滚。**定位：诊断/空白件可用，斜件别再依赖它。**
- **`sketch_lengths` 每张草图新增 `segDetail`**（逐段长度），用来识别"轮廓被 SW 改形"：
  同一份 60° 矩形在空白件是 5/3.3/5/3.3，在实体件被改成 4.596/4.98/5.329/7.093。
  端点暂为 null（`SketchSegment` 端点读取在 pywin32 下不稳）。

---

## [0.1.5] 续 · 2026-12-14（自定义基准面草图投影 + 工程图落位 / 自检 / 慢存盘）

### 修复
- **`sketch` 在自定义基准面（`基准面1` 这类）上的投影是错的分支**：`_project_entities`
  只认 front/top/right，`基准面1` 落到 front 分支取 (x, y)，3D 点全被压成一条线。
  #4 手轮实测：四点 x 都相同 → 矩形塌成 2 条 12 mm 边（`sketch_lengths` 报 24 mm），
  退出草图看着有轮廓、拉伸报 `COM_NULL`。
  修法：新增 `_project_entities_via_transform(entities, mat16)`，`sketch()` 里非标准面
  把 `projected` 先置 `None` 当标记，`InsertSketch` 之后拿 `ModelToSketchTransform`
  再换算（复用 `_model_to_sketch_local`，2 维输入原样透传）；拿不到变换报
  `SKETCH_TRANSFORM_FAILED` 并退出草图，换算抛错则退出 + 回滚半成品。
  **验收**：新建零件 → `plane` 前视偏移 30 → `build` 在 `基准面1` 上画 40×20 三点矩形
  → `sketch_lengths` 4 段 / 120.0 mm（原来只会报 2 段 / 24 mm）→ 中面拉伸 5 mm
  → V=4 000.000 mm³、bbox 40×20×5、面数正常。
- **`drawing_dimension` 的 `expect_mm` / `tol_mm` 参数名不匹配**：op 只读 `expectMm` /
  `tolMm`，而 SKILL.md 与实际调用写的是 snake_case，传了被静默丢掉
  （回包 `expectMm:null`、`expectationApplied:false`），自检等于没做。
  现在两个键都收。**验收**（在手轮工程图 `工程图视图2` 的 R90 弧上）：
  `expect_mm:90` → `valueMm:90.0` / `diff 0.0` / `expectationApplied:true`；
  `expect_mm:100` → `DIM_VALUE_MISMATCH`，回包写明"实测 90 期望 100 差 10 > 0.5，
  已删除刚建这条（rolledBack=True）"，图面回到 4 条尺寸。

### 新增
- **`drawing` 落位后自动回图框**：`_fit_views_in_sheet()` 按 `IView.GetOutline`
  （图纸 mm）逐视图比对纸面，越界就按需平移（纸边留 4 mm），结尾 `EditRebuild3` +
  二次回读真实轮廓，回包新增 `viewFit:[{view,outlineMm,movedMm,outlinePredictedMm,
  outlineAfterMm}]`，每个视图的 `views[i].fitMm` 也带位移。
  1:1 下真放不进（例：Ø220 手轮等轴测轮廓 196×298 > A3 可用 289）不硬塞，改为**居中摆放**
  并给 `oversize:true` + `suggestedScale`（实测 0.971）。
  **验收**：A3 + 前视/等轴测默认落位 → 前视 x 从 −10.94 平移到 4.0、等轴测识别 oversize
  并居中；`viewObjects.outlineMm` 与新回字号一致。
  踩过两个坑写进注释：`View.Position` 单位是**米**（传 mm 会把视图挪到 119.94 m，
  `GetOutline` 回读变成 119824）；移完立刻 `GetOutline` 读到的是位置本身，必须重建后再读。
- **`save`（原地保存）回包带 `ms` + 慢存盘提示**：工程图首次存盘要整图重建，
  #4 手轮实测 **212 706 ms**（期间 SW 主线程不响应任何 op，调用方 120 s 前台超时后
  容易误判"还在跑"）。`save_in_place` 现在计 `ms`，超 40 s 追加 `slow:true` +
  `hint`"很慢但正常：工程图/大件首次存盘要整图重建…已落盘并清掉脏标记"；
  同一份再存只要 374 ms（无重建），说明慢只在首次。
- **`view` 出图前清选择集 + 临时隐藏参考几何**（`planes/sketches/origins/axes`），
  截完按 `before` 原样还原。原来 `feat_pick` 刚选过的面会带高亮框、
  `基准面1/基准轴1` 一起入镜，出图上多出来的线和面得逐个解释。
  **验收**：手轮 `view`（iso，1200 px）出图正常，`ref_geometry status` 前后一致。

### 续：参考几何两级开关（2026-12-14 二次修）
- **`capture`/`view` 只关全局开关不够**：`app.GetUserPreferenceToggle(planes=5)` 已是 False 时，
  同一文档 `doc.GetUserPreferenceToggle(5)` 仍可能 True —— 只关全局的话 `基准面1` 的橙框和
  `基准轴1` 的名字照样进画面（手轮-键槽的等轴测图就是漏在这层）。
  新增 `set_ref_geometry_doc(doc, …)` / `restore_ref_geometry_doc(doc, …)`，`capture_single`
  与 `view` 现在**两级都关、两级都还原**。
- **已知副作用**：文档级开关改了又还原，SW 仍把文档标脏；`SetSaveFlag(False)` 报
  「无效的参数数目」、`SetSaveFlag()` 与 `ClearUndoList()` 都不清标记（2026-12-14 探针实测）。
  `capture` 回包会追加 `notes`：截图把文档标脏了、要干净落盘再 save 一次（零件 0.35 s）。
  所以出图顺序应是「先拍完所有视角，最后 save 一次」。

### 续：另存失败的提示（2026-12-14）
- `save` 带 `path`（SaveAs）失败时，回包原来只有「错误 None / 警告 None」，看不出是文件锁。
  SW 关闭过的文档**不释放文件句柄**（实测：close 后 `Remove-Item` 仍报被 SLDWORKS.exe 占用，
  等 6 s 依旧），SaveAs 到同名目标就静默失败。现在目标已存在时补一句
  「目标已存在且可能仍被 SW 占用，重启 SW 或换新文件名再存」。
  绕法（实测有效）：关掉文档 → 杀 SLDWORKS → 重启 → 打开源件 → SaveAs 到该名 → 建模。

---

## [0.1.5] 续 · 2026-12-13（`sketch` 新增过点样条实体 `spline`）

### 新增
- `sketch` 步骤的 `entities` 支持 `{"type":"spline","points":[[x,y,z],...],"closed":false}`，
  过点样条，落在 `sw_com._draw_entities`。
- **只能用 `ISketchManager.CreateSpline2(points, closed)`**：一参的 `CreateSpline` 在本机 pywin32
  动态派发下抛 `TypeError: 'NoneType' object is not callable`（可选参没被编组），`CreateSpline2`
  回正常 `SketchSegment`。
- 端点坐标与其他段完全相同时 SW 自动推断重合，可直接构成闭合轮廓（与 polyline 同理）。

### 实机结果（SW2024 SP0.1，波纹管 #3）
- 外母线样条 101 点 + 两道端面直线 + 内母线样条 → 旋转 360°：体积 30 189.20 mm³
  （解析 30 185.97，+0.009%，样条在波峰过冲 0.03 mm），面数 **4**、`build` 9 s、`inspect` 5 s。
- 同样的几何用 646 段 polyline 做：体积 30 185.94 更准，但 **638 面**、`build` 136 s、`inspect` 78 s，
  渲染出现明显竖条纹。结论：回转类薄壁件优先样条，公差严的场合再加点加密。

### 续：4 种样条全部接进 `sketch`（2026-12-14）

| 实体 type | 底层方法 | 参数 | 实机验证 |
|---|---|---|---|
| `spline` | `CreateSpline2(PointData, SimulateNaturalEnds)` | `points` `simulate_natural_ends` | 波纹管母线（101 点）→ V=30 189.20 |
| `spline_eq` | `CreateEquationSpline(YExpr, X0, X1, IsAngle, Rot, XOff, YOff, LockS, LockE)` | `y` `x0` `x1` … | `20+5*sin(x/10)` 0→60 拉伸：12 019.684（解析 12 019.915，−0.002%） |
| `spline_eq3` | `CreateEquationSpline2(X,Y,Z, T0, T1, …)` | `x` `y` `z` `t0` `t1` … | `10cos t / 10sin t` 半圆 + 弦线拉伸：1 570.596（解析 1 570.796，−0.013%） |
| `spline3` | `CreateSpline3(PointData, Surfs, Direction, NaturalEnds, Status)` | `points` `direction` | 3D 草图里 1 段 ✓ |

- **`spline3` 只能在 3D 草图里用**：`sketch` 步新增 `on:"3d"`（走 `Insert3DSketch`）。二维草图里调它不报错但什么都不生成。
- **`CreateSpline3` 的 Status 必须是 `VARIANT(VT_BYREF|VT_VARIANT, VARIANT(VT_I4,0))`**，传 `BYREF|I4`／裸 int／None 全报
  「类型不匹配（参数 5）」。
- **`spline_eq3` 单条首尾重合的参数样条不算闭合轮廓**（`CreateEquationSpline2` 没有 closed 参数），
  拉伸会拿到空实体；要么补一条直线/弦，要么拆两段。
- 3D 草图退出后 `GetTypeName2` 是 `3DSketch`（不是 `ProfileFeature`），原判据会误报「没拿到新草图特征」，已放宽为
  类型名含 `Sketch`/`Profile`。

### 续：草图阵列（`sketch` 的 `pattern`）+ 薄壁旋转（2026-12-14）

**`pattern`（草图阵列，与 `feat_pattern` 的特征阵列不是一回事）**

| 类型 | 底层方法 | 参数（mm / 度） | 实机验证 |
|---|---|---|---|
| `linear` | `CreateLinearSketchStepAndRepeat(NumX, NumY, SpacingX, SpacingY, AngleX, AngleY, DeleteInstances(BSTR), 5×BOOL)` | `count_x` `count_y` `spacing_x` `spacing_y` `seeds` | 60×20 板 + 3×Ø6 间距 10 → **11 151.770**（解析 11 151.770，0.000%） |
| `circular` | `RotateOrCopy3DAboutVector(Copy, NumCopies, KeepRelations, BaseX/Y/Z, 0,0,1, Angle)` | `count` `angle` `spacing_deg` `center` | Ø80 盘 + 4×Ø8@R25，4×90° → **48 254.863**（解析 48 254.863，0.000%） |

- 间距/半径传**米**（代码里 `* MM`），角度传弧度；`seeds` 是 entity 下标，默认用除 `centerline` 外的全部图元。
- **`DeleteInstances` 是 BSTR**（`"2,3"` 这种要跳过的实例序号），不是布尔——传 True/False 会被当怪字符串。
- **`CreateCircularSketchStepAndRepeat` 的圆弧中心不由选择集决定**：三组消融（只选种子／先选中心点后选种子／反过来）
  结果一模一样，中心恒落在「种子 + `ArcRadius`·(+X)」——Ø8 孔在 (25,0) 的件被绕到 (50,0)，孔全跑出实体外。
  它的 `PatternSpacing` 还是 R8 = **相邻夹角（弧度）**，传 `True` 等于 1 rad≈57°，看着像"不等距"。
  **该 API 已弃用**，圆周改走 `RotateOrCopy3DAboutVector`：绕任意基点/轴复制 count-1 份，位置与解析值完全一致。
- 草图阵列做完要**回读段数**（`ActiveSketch.GetSketchSegments`）：段数没涨说明 SW 把阵列吃掉了，`SKETCH_PATTERN_FAILED`。

**`revolve` 的薄壁（`thin` / `thickness` / `thickness2` / `thin_type`）**

- 走 `FeatureRevolve2` 的 `IsThin`(第 3 参) + `ThinType`(第 15) + `ThinThickness1/2`(16/17)，枚举与拉伸同一套 `THIN_TYPES`。
- 实测 Ø60 h50 竖线、t=1.5 三种档位，**全部与解析值一致**：`one_direction` 14 490.6（向外）、`opposite` 13 783.7（向内）、
  `mid_plane` 14 137.2。
- **薄壁长在哪一侧取决于轮廓走向**，不是档位名本身：竖线 (30,0)→(30,50) 时 `opposite` 向内；波纹管那种沿 +Z 走的母线
  换成 `one_direction` 才向内。挑档前先想清楚轮廓的走向和法向。
- 薄壁厚度是**沿法向**量的：斜面处径向壁厚 = `t/cosθ`（32° 斜面 1.5 → 1.64）。算体积解析值时按
  `ri = ro − t/cosθ` 积 `π(ro²−ri²)`，按 `ro − t` 算会偏 7%。

---

## [0.1.5] 续 · 2026-12-13（`cut` 单向开关 / `open` 默认可写 / `capture` 画布跟随）

### 修复
- **`cut` 的盲切是双向的**：老配方 `FeatureCut4(Sd=False, T1=T2=blind, D1=D2=depth)` 等于从草图两侧各切 depth。
  三通管支管内孔那一刀因此把主管下半壁一起打穿，体积少 8 264 mm³。
  新增 `build` 步键 **`one_way:true`**：切除优先 `Sd=True` 单向，失败再退双向。
  **注意方向**：单向切仍由 `reverse` 决定，而 cut 的默认方向与拉伸相反——同一张前视草图，拉伸走 +Z，
  盲切默认走 −Z，要朝 +Z 必须 `reverse:true`（三通管实测：不加 reverse 只切掉对面 8 260 mm³）。
- `extrude`/`cut` 回包的 `method` 文案只打了循环变量 `rev`，不反映真正下发的 `rev or reverse`，
  会把成功的 `reverse:true` 记成 `reverse=False`。已改为打实际值。
- `open` 的 `readOnly` 默认由 `true` 改 `false`：原默认导致「另存 → close → open」拿回只读文档，
  后续 build/save 静默失败（三通管那次撞上了）。
- `capture` 的 `out_width/out_height` 默认改为跟随 `width/height`；原写死 2200×760，
  传了 width/height 也会拿到一张四周大留白的画布（实测主体只占 (639,273)-(1167,705)）。

### 实机验证（SW2024 SP0.1，2026-12-13）
- 三通管回归：外圆两步 + 主管内孔切 130 + 支管内孔 `cut 70 one_way=true reverse=true`
  → 体积 **77 186.294 mm³**，与解析值 `30780π−19512`（77 186.2）一致，差 0.09。
  这一版**不再需要偏移基准面**绕方向。

---

## [0.1.5] 续 · 2026-12-13（国标文本核查：`gb_lookup` / `drawing_check`，零第三方依赖）

新增两个只吃字符串的 op，落在 `gb_check.py`（纯 `re`，不 import `sw_com`）：

- `gb_lookup`：GB/T 1800.2-2020 极限偏差（孔 H6~H11 / JS6~JS11，轴 h5~h11、js5~js11、f7/f8、g6、k5/k6/k7、m6/n6，≤315 mm）+ GB/T 1095-2003 键槽剖面（b/h/t1/t2）。
- `drawing_check`：9 条文字层规则——内联公差值不符、已换版标准号/旧镀覆代号、孔与螺纹公差混写、小数当数量、螺纹漏公差带、硬度写法、材料牌号与铸件工艺矛盾、基准与剖切字母重名、键槽尺寸不合表。

**为什么只做文字层，不做几何审图**：拿本机三张 SW 导出 PDF（六角扳手 A4 / g18 / g29）实测，几何规则在 SW 产物上判不准——`white_masks` 全为 0（SW 不画白底遮罩，压线只能硬判，g18 一张吐 7 条）、`thick_lines` 全为 0（线宽分层整套失效）、`roughness_symbols_detected` 全为 0（45° V 形靠几何找，SW 的符号对象认不出），`OUT_OF_BORDER` 在标题栏分格上每张假报 24–25 条。硬接只会把真问题淹掉。

**验证（离线 34 项全 PASS）**：查表数值独立核对 13 组（18H11=+0.110/0、25js6=±0.0065、25k6=+0.015/+0.002、25n6=+0.028/+0.015、25f7=-0.020/-0.041、25g6=-0.007/-0.020、25H7=+0.021/0、30H8=+0.033/0、31H8=+0.039/0、10f7=-0.013/-0.028、12k6=+0.012/+0.001、50JS9=±0.031）；键槽 4 组；14 条规则正反样本；4 条组合规则；三张真实图纸文字层 **ERROR 0**（56/70/55 条文本）；`ops_gb.py` 按 bridge 的 `load_ops` 方式装载并直调两个 op 通过。

规则与表按现行 GB/T 标准数值逐条核对，均由本仓离线实现。

---

## [0.1.5] 续 · 2026-12-13（装配 `_ensure_loaded` 补上 gen_py 绑定修复）

`ops_doc.open` 在 12-13 已经改走 `sw_com.open_document_by_path()`，但装配插件的
`_ensure_loaded()`（`AddComponent5` 之前强制载入子件的那一步）还在手搓
`sw.OpenDoc6(path, type, 1, "", _byref_int(0), _byref_int(0))`。本机 gen_py 早期绑定下
它必抛 `TypeError: int() argument ... not 'VARIANT'`，而 `_ensure_loaded` 把这异常吞成
`None`，外层只能报 `OPEN_FAILED`——G17 装配用例因此插不进件。现改为同样走
`open_document_by_path`（plain 六参先试、VARIANT byref 兜底）。

---

## [0.1.5] 续 · 2026-12-13（工程图 2D 标注 P0：`drawing_pick` / `drawing_dimension` / `drawing_dimensions`，G29 落地）

工程图侧终于有了对标建模端 `_pick_by_ray` + 特征树自检的那套闭环：先拾取、再同源建尺寸、建完回读自检、最后按名管理。

- **`drawing_pick`（op）**：`IView.GetVisibleEntities2(空DISPATCH, type)` 直取视图内可见实体
  （`EDGE`/`VERTEX`/`SKETCHSEGMENT`），按 `GetOutline()` 盒过滤、可选 `boxMm` 子框，
  `resolve="all"` 才解析端点（懒解析）。36 边全解析 ≈1.8 s、只收句柄 ≈170 ms。
- **`drawing_dimension`（op）**：同源双实体建 `horizontal`/`vertical`/`diameter`/`radius`/`auto`
  驱动尺寸，`expect_mm`+`tol_mm` 建完立刻回读 `GetDimension2(0).SystemValue`，
  偏差超限就删掉刚建这条并报 `DIM_VALUE_MISMATCH`（回滚已验证）。
- **`drawing_dimensions`（op）**：`list`/`delete`/`move`。枚举走 `IView.GetDisplayDimensions()`
  返回的 tuple，**包含 `GetFirstView()` 那张图纸视图本身**，每条带 `view`/`viewKind` 归属。
- **`sw_com` 2D 底座**：`_view_transform`/`_mt_map`/`_view_outline_mm`/`_visible_entities`/
  `_entity_geom`/`_select_entity`/`_selection_count`/`_select_by_point`/`_delete_dim_by_name` 等，
  常量按本机 DLL 反射取。

四个硬坑（都是本轮实测撞出来的）：

1. **`swInputDimValOnCreate` 真值是 10，不是 12**。12 是 `swXTAssemSaveFormat`，写成 12 会把装配保存格式改掉。关掉它（`SetUserPreferenceToggle(10, False)`）后 `Add*Dimension2` 不再弹模态框。
2. **网格 `SelectByID2` 盲扫不可用**：≈11 ms/点且大半不中，736 点 6 分钟跑不完。`GetVisibleEntities2` 首参必须 `VARIANT(VT_DISPATCH, None)`，传 `None` 直接 `DISP_E_TYPEMISMATCH`。
3. **`ModelToViewTransform.ArrayData` 是列主序 3×4 + 比例**：`[0..2]`=x轴、`[3..5]`=y轴、`[6..8]`=z轴、`[9..11]`=平移(米)、`[12]`=比例。按行主序 4×4 读会把 60 mm 边读成 20 mm。
4. **`GetFirstDisplayDimension`/`GetNext3/4/5`/`Annotation.GetNext3` 本机全 MISSING**，只有 `GetDisplayDimensions()`(tuple) 可靠；且**图纸草图上的尺寸挂在图纸视图（`IView.Type==1`）**，`drawing_collect_dimension_values` 按中文名跳过「图纸」所以永远读不到（G18/G20 的口径没动）。

G29 断言：拾取 6 边且端点全落盒内、`bottom=60/left=40/right=40/arcRadius=10`、错 `expect_mm` 必回滚到 0 条、正式 H60/V40/R10、`move` 落点 ±0.5 mm、`finalList.count==3`、PDF ≥5 KB。

---

## [0.1.5] 续 · 2026-12-13（薄壁切除 `cut{thin}`，G28 落地）

薄壁拉伸（`extrude{thin}`，G27）之后把同一套四档语义接到切除上：

- **`_cut_thin_args()`（新增）**：`IFeatureManager.FeatureCutThin2` 的 29 个位置
  参数，顺序照 2026-12-13 TLB 转储。与 `FeatureExtrusionThin2` 的 30 参**唯一结构
  差异是没有 `Merge`**（T1/T2 之后直接 OffsetReverse1）。
- **首参 `Sd` 必须 True**：这是本轮最贵的坑。传 False（= 两侧都切）且 T2=blind、
  D2=0 时 SW 直接返回 `None`，四档全灭，看起来像"薄壁切除不支持"。改成单向建
  一件、再 `ModifyDefinition` 提类型，四档立刻都对。
- **`extrude_thin(..., cut=False)`**：新增 `cut` 形参，一个函数覆盖拉伸/切除两条
  路线（建件方法、参数表、默认 typeName `CutThin`、回包 `op` 分 `cut_thin` 与
  `extrude_thin`）。提交与回读链路不变：`AccessSelections(doc, empty_dispatch())`
  → `ThinWallType` / `SetWallThickness` → `ModifyDefinition(defn, doc, empty_dispatch())`
  → 回读类型/壁厚，不符抛 `THIN_APPLY_FAILED`。
- **`build()` 放行 `cut + thin`**：`thin: true` 的 `cut` 步不再报"本版还没做"，
  五个键（`thickness` / `thickness2` / `thin_type` / `cap_ends` / `draft`）与拉伸共用。
  `build.js` 里 `thin` 的描述从"extrude 专用、薄壁切除暂不支持"改成两用。
- **实机验收（60×40×20 基体，顶面 30×20 矩形，壁厚 2，切深 10）**：切除量
  2160（单向向外）/ 1840（反向向内）/ 2000（中面）/ 3120（双向 2+1），剩
  45840 / 46160 / 46000 / 44880，与解析解 Δ=0.000，四档方向与薄壁拉伸完全一致
  （`work\build_cut_thin_check.py`，4/4 走真实 `build()`）。
- **G28**：`tests/golden` 新增 `G28_thin_cut_types`（单向向外、剩 45840 mm³，
  相对误差 ≤0.01%），连跑两遍 PASS（15–16 s/例），基线 27 → 28 条。

---

## [0.1.5] 续 · 2026-12-13（保存 / 激活 / 文档集 / 基准面 四道静默失败闸门）

金箍一体建模那次卡死与踩坑的收尾，全部属"API 返回成功但事没做成"类，故都做成
显式判据或前置闸门：

- **`save_in_place` 前置闸门（B1）**：`doc_path(doc) == ''`（从未保存）时直接返回
  `SAVE_AS_REQUIRED`，不再走到 `Save2`。此前在未命名件上调用会弹模态「另存为」
  并把脚本挂死 20 分钟以上（关对话框不是解法，那个框不受 `WM_CLOSE/IDCANCEL`
  控制、子控件枚举为 0）。
- **公共 `save_as(doc, path, backup=True)`（B2）**：直连 COM 侧原本没有可靠的另存
  能力（`doc.SaveAs3(path, 0, 2)` 恒返回 0、不写盘）。现统一走
  `Extension.SaveAs(path, 0, 1(Silent), VT_DISPATCH None, errs, warns)`，errs/warns
  用 `VT_BYREF|VT_I4`；非同文件覆盖保留 12-08 的原子重命名备份 / 失败回滚。
  `forge_server._extension_save_as` 改为纯委托，两份实现合一。
- **`_activate_doc_by_name` 回读校验（B3）**：新增 `_active_matches()`，每次
  `ActivateDoc3/2` 之后回读 `ActiveDoc` 比对；候选序列 原名 → 裸名（剥「 - 图纸N」）
  → 绝对路径 → **从 `FirstDocument` 链反查出的全路径**（本机只认全路径）。
  不存在的名字诚实返回 `False`，不再"返回 True 但活动位没动"。
- **`open_documents` 坏 dispatch 兜底（B4）**：集合里会混进不是文档对象的项，
  对它就抛 `AttributeError: GetDocuments.GetBodies2`。现以"读得到标题"当健康判据，
  发现坏项整份换成新增的 `_open_documents_via_chain()`（`FirstDocument`→`GetNext`，
  guard 500）。`focus_doc` 吃这个函数，顺带变稳。
- **`plane_on_curve` 返回 `helperSketch`（B7）**：那张放约束点的 3D 草图是基准面的
  强依赖，删它会**级联删掉基准面 → 轮廓草图 → 扫描实体**。返回值与 `message`
  都点名它，docstring 补第 5 条。
- **文档订正（B6）**：`docs/SW2024-API-MAP.md` 开头加「⚠ 本机实测偏差」表，
  标注 `InsertProtrusionSwept4` 本机只吃 11 参（无 `CircularProfile` 通道）、
  `InsertMirrorFeature2` 任意 mark 组合恒 `None`、`CreateEllipse*` 不存在、
  `CreateSpline` 自交静默返回 `None`、端面圆角半径必须 < 管半径、外观与参考几何
  隐藏通道失效。

验收：离线 stub 16 项 PASS（分支逻辑）；真机 `verify_fixes_1213.py` 9 项 PASS
（B1 0.01s 秒回、B2 落盘/同源覆盖、B3 标题激活 0.25s + 不存在件 1.41s False）、
`verify_b4b7_1213.py` 6 项 PASS（B4 与链式遍历一致、B7 `helperSketch=3D草图1`
且在特征树里）。

---

## [0.1.5] 续 · 2026-12-13（材料指派/诊断、宽幅截图、参考几何开关、草图段长）

五个新 op 只挂在 Python 桥侧，未注册 JS 工具（注册工具仍 61 个，桥 op 64 → 69）：

- **`material`**：`IPartDoc.SetMaterialPropertyName2` 指派材料。全路径库名未命中时
  自动改用 basename 再试一次；仍未生效时回包带 `nameInDb` 与 `suggestions`
  （`suggest_material_names`：子串优先 → `difflib` 相似度 → 牌号数字兜底，
  故中文「45钢」能对上库里的 `AISI 1045`）。SW2024 类型库已无
  `LoadMaterialDatabase`，外部 `.sldmat` 只能放进材料目录后重启 SW。
- **`materials`**：诊断。读当前材料 + 解析 `.sldmat` 材料名（`<material name>` 与
  子元素 `<name>` 两种写法都收，UTF-8/UTF-16 由 ET 按 BOM 识别），按 `requested`
  给近似候选；默认只回前 30 条（`list_all=true` 全量）。
- **`capture`**：单视角宽幅截图，输出比例可自定义（长件不再被固定 4:3 格子裁掉右端）。
  `ViewZoomtofit2` → 固定退 `zoom_out` 档 → 量到贴边再自动补退（`margin_rounds`），
  返回 `clipped` / `box` / `zoomRounds` 供调用方判断是否还要再退。`crop` 按轮廓裁剪，
  `hide_refs` 用全局显示开关临时隐藏参考几何并在 `finally` 还原。
- **`ref_geometry`**：读/写全局显示开关 `axes=4 / planes=5 / origins=6 / temp_axes=7 /
  curves=195 / sketches=196`（`swUserPreferenceToggle_e`，SW2024 tlb 实测），
  `action=status|hide|show|set`；异常中断后可手动恢复显示。
- **`sketch_lengths`**：枚举顶层 2D/3D 草图，逐段 `GetLength` 求和。**API 单位是米，
  对外统一 ×1000 出 mm**；扫描路径的展开长度可与体积/截面积反推值互核。

已知边界：SW2024 tlb 已无 `EditHide` / `EditShow`，按名隐藏单个参考面没有自动化接口；
`capture` 只能走全局开关，仍入镜的边线属文档级显示，需在特征树手动隐藏（回包 `notes` 里会说明）。

---

## [0.1.5] 续 · 2026-12-13（薄壁拉伸 `extrude{thin}`，G27 落地）

薄壁四档一次打通，`sw_forge_build` 的 `extrude` 步新增 `thin` / `thickness` /
`thickness2` / `thin_type` / `cap_ends` 五个键（不新增工具，core 仍 32 个注册工具）：

- **新增 `sw_com.extrude_thin()`**：先 `FeatureExtrusionThin2`（30 参，`Sd` 起手、
  `Thk1/Thk2` 在第 19/20 位、`T0/StartOffset/FlipStartOffset` 收尾）出一件单向薄壁，
  再走 `GetDefinition → ThinWallType / SetWallThickness → ModifyDefinition` 把类型
  一次改到位；最后回读 `ThinWallType` 与两个壁厚，没落地就抛 `THIN_APPLY_FAILED`，
  不把单向件当双向件交出去。
- **四档枚举对号（60×40 板、深 20、壁厚 2，双向 2+1）**：单向 `8320`（外形 64×44）、
  反向 `7680`（60×40）、中面 `8000`（62×42）、双向 `12240`（64×44），实测四例
  `Δ=0.000`；`build_thin_check.py` 4/4 对号。
- **根因不是 `ThinWallType`，是空 `Component` 参数**：`AccessSelections` 与
  `IFeature::ModifyDefinition` 的第三参必须给 `VARIANT(VT_DISPATCH, None)`
  （`sw_com.empty_dispatch()`）；传 Python `None` 一律 `DISP_E_TYPEMISMATCH
  (-2147352571)`，此前"四档全失败"就是被这一步卡住，`ThinWallType` 赋值本身一直是成功的。
- **`SetWallThickness(False, 0)` 是空操作**（0 = 不改），非双向档的 `Thk2` 回读会是
  默认 1.0，属正常，校验只在真给了两侧厚度时才比 `Thk2`。
- **金样本 +1**：`G27_thin_wall_types`（四块互不相交、合计 `36240 mm³`，
  bbox `304×44×20`），基线 `Δ=+0.0000%`；基线表 26 → 27 例。

---

## [0.1.5] 续 · 2026-12-13（多图纸 `sw_dwg_sheet` / 局部放大 `sw_dwg_detail_view` / BOM 跨图纸）

工程图底座一次补齐（core 包 45 → 47 个工具）：

- `sw_dwg_sheet`：`action=list|new|activate`。`new` 走 `NewSheet4` 的 **16 参**签名
  （Name, PaperSize, TemplateIn, Scale1, Scale2, FirstAngle, TemplateName, Width,
  Height, PropertyViewName, 四边 Zone 边距, ZoneRow, ZoneCol；少传就是「非选择性的
  参数」）。`paper` 关键字 a4/a4p/a3/a2/a1/a0 映射 `swDwgPaperSizes_e`
  （A4=6/A4V=7/A3=8/A2=9/A1=10/A0=11/UserDefined=12）。**NewSheet4 的 Scale1/Scale2
  不落到图纸比例**，建完必须 `Sheet.SetScale(scale, 1.0, False, False)` 再回读校验
  （不一致给 `scaleNote`）。同名图纸直接抛 `SHEET_EXISTS`（COM 静默失败看不见）。
  `split` 不指定 paper 时沿用第一张图纸的图幅。返回 `sheet{paper,paperCode,
  templateCode,scale,sizeMm,firstAngle,formatName,viewCount}` / `current` / `sheets[]`。
- `sw_dwg_bom` 增 `sheet`：先 `ActivateSheet(sheet)` 再插表，回包带 `sheet`（取
  `table annotation` 的 Owner 名，`GetCurrentSheet` 有时读不到）与实测 `positionMm`；
  落点不是 `(584,66)±2` 时给 `anchorNote`（新图纸的"图纸格式2"只有一个定位点，
  A3 实测落在 (10, 287) mm，`AnchorType=4` 被忽略）。
- `sw_dwg_read_bom` 增 `sheet` 过滤：`GetAnnotation().Owner`（OwnerType=1 即 ISheet）
  → `GetName()` 判定归属，每张表新增 `sheet` 字段，过滤掉的进 `skipped`。
  **BOM 归属图纸的三条死路**：`Sheet` 子树没有 BomFeat（BomFeat 全挂文档顶层）、
  `ISheet.GetBomTable()` 是死 CDispatch、`IView.GetTableAnnotations()` 不含 BOM。
- `sw_dwg_detail_view`：`CreateDetailViewAt4` **12 参**（X, Y, Z, Style, Scale1,
  Scale2, LabelIn, Showtype, FullOutline, JaggedOutline, NoOutline, ShapeIntensity）。
  画圆配方：`ActivateSheet` → `ActivateView(父视图)` →
  `SketchManager.CreateCircleByRadius(0,0,0,r)`（父视图模型坐标，m）→ `seg.Select2`
  → `CreateDetailViewAt4`。`LabelIn` 传空串**不会**自动编号（名字变 `局部视图  (2 : 1)`），
  所以工具自己扫已有 `GetDetail().GetLabel()` 分配下一个大写字母（跳过 I/O）。
  `style` 映射 standard=0 / broken=1 / leader=2 / noleader=3 / connected=4。
  `CreateDetailViewAt4` 的落点会随放大圆在模型里的位置漂 16–36 mm，建完统一把
  `View.Position` 压回请求坐标——**必须用 `VARIANT(VT_ARRAY|VT_R8, (x,y,0))`**，
  直接赋 tuple 会被错位解读成 `(0, py)`。压完实测误差 0.00 mm。
- `sw_com.focus_doc`：工程图标题是「文件名 - 图纸N」，切图纸后会变，旧标题直接
  `DOC_NOT_OPEN`。现在把 ` - 图纸N` 剥掉再多比一轮，并把裸名加进 `ActivateDoc3` 候选。

## [0.1.5] 续 · 2026-12-13（BOM 明细表 `sw_dwg_bom` / `sw_dwg_read_bom`）

在装配体工程图上插 GB 明细表、并把表读成结构化数据（core 包 43 → 45 个工具）：

- `sw_dwg_bom`：`InsertBomTable4` 十参（少一个就是「非选择性的参数」）。默认
  `bomType=parts`、`useAnchorPoint=true`、`anchor=bottom_right`、模板
  `C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\lang\chinese-simplified\gb-bom-material.sldbomtbt`。
  锚点由图纸格式决定：`gb_a2` 的锚点在 (584.0, 66.0) mm（A2=594×420），
  即右下角标题栏正上方；`UseAnchorPoint=true` 时 X/Y 被忽略，AnchorType 1/2/3/4
  落点完全相同（该格式只定义了一个锚点）。显式坐标时 X/Y 是表格左下角。
  `autoBalloon=true` 时先数该图纸的 BomFeat 数量，>1 直接拒绝（多表时 SW 只给一个
  文本为 `*` 的球标），==1 才用 `SelectByID2(视图名,"DRAWINGVIEW",...)` 选中视图后
  调 `AutoBalloon5(Layout=1)`（本机 `View.Select2` 不可用）。
- `sw_dwg_read_bom`：走特征树 `BomFeat → GetSpecificFeature2 → GetTableAnnotations →
  Text2(r,c,True)`。`View.GetBomTable()` 恒为 None、`Sheet.GetBomTable()` 拿不到行列，
  这两条路都不可用。GB 模板**表头在最后一行**、数据自下而上，读的时候按序号升序正过来；
  返回 `headers / rows / items / headerRow / columns`，其中「材料」列同时给
  `材料` 与 `material` 双键（该列底层绑的是英文 `Material`）。
- `BomType=TopLevelOnly(2)` 在本机产出空表（RowCount=1、GetComponentsCount=0，两张图纸
  各复现一次），所以显式传 `top` 直接报 `BOM_TYPE_EMPTY`，不插空表。

## [0.1.5] 续 · 2026-12-13（`open` / `_activate_doc` 的同一处 gen_py 绑定缺陷）

`ops_doc.open` 一直把 `_byref_int(0)` 传给 `OpenDoc6` 的 Errors/Warnings，
本机 gen_py 早期绑定下必抛 `TypeError: int() argument ... not 'VARIANT'` ——
`open` op 在实机上等于不可用。现在抽出 `sw_com.open_document_by_path()`：
plain `(path, type, options, "", 0, 0)` 先试、VARIANT byref 兜底，返回 `(doc, errs, warns)`。

顺带 `_activate_doc` 也换成委托 `focus_doc`（按"标题 → 全路径 → 文件名"三个候选各试一轮
并回读 `ActiveDoc` 校验）。原来只按标题试一次，工程图标题是「xxx - 图纸1」时切不过去，
open 回包里的 `activated` 因此长期是 False。

## [0.1.5] 续 · 2026-12-13（自定义属性读写 `sw_doc_get_props` / `sw_doc_set_props`）

新增两个工具，按读写拆开（避免单工具参数过载）：

- `sw_doc_get_props`：`doc?` / `names?` / `model?`（`"self"|"drawing"`，后者取首个有效视图的
  `ReferencedDocument`）/ `config?`（默认全局 `""`）/ `resolved?`（默认 true）/ `includeEmpty?`
  （默认 false，过滤模板预置空键）。每项返回 `{name, type, value, resolved_value, isLink}`，
  `isLink = (value != resolved_value) or value.startswith('"SW-')`（不依赖 `wasResolved`，
  实测未求值时它也返 True）。数值属性会被 SW 规范化成 `"12.500000"`，故两边都能解析成
  数字时按数值比，免得每个数值属性都被标成链接。
- `sw_doc_set_props`：`props?`（str→30 文本、int→3 数字、float→5 双精度，`SW-…@…` 未包
  双引号时自动补并回 `note`）/ `propsTyped?`（强类型入口）/ `delete?` / `config?` /
  `overwrite?`（默认 true → `Add3` 的 `swCustomPropertyReplaceValue`）。逐条回执
  `{name, action, ok, code, error?}`，`Add3`/`Delete2` 必须为 0 才算成功（1=值型或类型被拒，
  2=已存在且 overwrite=0，均不抛异常）。

读侧统一走 `Get6(name, False, VT_BYREF|VT_BSTR, VT_BYREF|VT_BSTR, VT_BYREF|VT_BOOL, VT_BYREF|VT_BOOL)`
（动态绑定）；gen_py 早期绑定（`OpenDoc6` 返回的 doc）用 plain 六参拿元组，`_get_prop_6` 两种都兜。
`Get5` 在本机两套绑定下都没有可用参组，不再尝试。

公式求值的生死线是引号：裸 `SW-Mass@x.SLDPRT` 读回来还是表达式本身，带引号才求值成 `"0.187"`。

**同时修掉一个一直存在的激活缺陷**：`focus_doc` 原来只用 `ActivateDoc3(cand, False, 0, VARIANT)`
切活动位，本机 gen_py 早期绑定下这句必抛 `TypeError`，又被 `except` 吞掉 —— 结果"目标已在
活动位时看起来正常，真需要切换时必然报 `ACTIVATE_FAILED`"。现抽出 `_activate_doc_by_name`，
plain `ActivateDoc3/2(..., 0, 0)` 先试、VARIANT 兜底，实测 `零件26` / `零件36` / `紧箍咒.SLDPRT`
互切均成功。

## [0.1.5] 续 · 2026-12-13（`_pick_by_ray` 支持 Mark 参数）

分割线的面必须带 `Mark=1` 才选得上，而 `_pick_by_ray` 原先把 Mark 写死成 0。
现在签名加了 `mark: int = 0`（默认值不变，其余调用方无需改），第 10 参透传给
`Extension.SelectByRay`。实测依据：feature 包的 `feat_split_line` 在箱体顶面上
`face.Select2(True,1)` 返回 False，改走 `SelectByRay(..., mark=1)` 后成功，
面数 6→7、体积不变。

## [0.1.5] 续 · 2026-12-12（`rollback` 假删除修复）

- 症状：回包 `removed` 里列着 `草图2` / `草图5`，特征树里它们还在。`EditDelete` 在"没真选中"时
  不抛异常，只弹「无任何一个所选的实体可被删除」并空跑，旧实现把它当成功。
- 修法：`rollback()` 每步删完**回读特征树**，`find_feature(name) is None` 才记进 `removed`；
  删前 `_select` 失败直接跳过，删后 `_clear_selection`。返回值的语义因此变成"确实删掉的"，
  调用方据 `set(names) - set(removed)` 仍能拿到残留名单。
- 实机来源：2026-12-12「紧箍咒」建模，清多余草图/曲线时连踩两次。
  可靠手搓姿势：`feat.Select2(False,0)` → `EditDelete()` → 回读树确认。

## [0.1.5] - 2026-12-11（装配实体面 + 工程图 + 孔径标注 + DXF/DWG）

### 拓扑/回转体自检 geometry_diag（2026-12-12，待实机验收）
- 起因：挂钩自由建模把 J 形弯钩旋转成轴对称回转体；外部模型视觉通道关闭，`view` 只回路径与体积，agent 无法自检形状，"看不到就不敢改"。
- `sw_com.geometry_diag(doc)`：只读遍历实体面，输出面型计数/面积（plane/cylinder/cone/sphere/torus/freeform）、柱锥轴聚类（方向平行+轴线共线，容差 `max(1mm,0.5%×bbox)`；圆锥按本机 8 值 `ConeParams` 取 r1+半角，无 r2）、端面孔口（仅平面内环；柱/锥面边界环单列 `all_inner_loops`，不冒充孔数）/环面数、回转与自由曲面面积占比；`axisymmetric_likely`（柱锥面≥2、单轴组、回转面积≥45%、freeform<25%）给条件式告警，`bent_likely`（多轴组或 freeform≥25%）仅作信息项。失败不抛，非零件返回 skipped。2026-12-12 实机（挂钩坏件）：5 面=1 平面/2 柱/2 锥、回转面积 99%、单轴组、端面孔口 1，`axisymmetric_likely=true` 告警命中；fake-COM 四场景（回转体/弯曲件/平板带孔/反向轴）通过。
- `inspect`（`sw_forge_mass_properties`）与 `view`（`sw_forge_view`）都接入：Python 回包新增 `geometry_diag`，JS 把 `summary` 逐行拼进文本；`view` 出图链路不变。
- 设计草稿：`C:\Temp\internal\assets\plans\geometry-diag-回转体自检-2026-12-12.md`。未改 golden baseline（golden 不调 inspect/view op）。

### 同径孔合并标注（2026-12-12，G20）
- `drawing_annotate` 新增 `mergeSameDia`（默认 false，保持 G17/G18 零变化）/`diaToleranceMm`（默认 0.01）：同视图同径孔合并成一条 `N×Øx`，走 `SetText` 改前缀 + `GetAnnotation().Select2`+`EditDelete` 删冗余，不重导、不改 types/eliminateDuplicates 语义。N 取 max(图面条数, 模型同径圆柱面数)——同一草图多圆/阵列孔被 SW 自动去重成 1 条裸 Ø 时，数量从模型补齐。回包带 `merge:{enabled,groups:[{dia,count,drawingCount,modelCount,text}],removed,added,leader,after,verified,errors}`：`after` 是删除重建后重新数的全图尺寸，`verified` 为每径恰剩 1 条且无错误，`errors` 收 `Select2`/`EditDelete`/`SetText` 失败（不再静默吞）。G20 实测 `3×Ø6.6`+`2×Ø10`、每径全图 1 条、`verified:true`、PDF 82 KB。

### 孔径标注闭环与 DXF/DWG 导出（2026-12-11，G18/G19）
- **根因一：孔草图无驱动直径**。`hole_std` 用 `CreateCircle` 按圆心+圆周点画圆，几何完全定义但没有直径尺寸，`InsertModelAnnotations4` 导不出 Ø6.6/Ø11。新增 `sw_com.sketch_dimension_circles`：进草图 `AutoDimension2`（纯圆无需基准线，rv=0）→ 回读 → 置 `MarkedForDrawing`，幂等（已有匹配直径即不重复生成）。
- **根因二：假直径符号**。本机 `AutoDimension2` 给圆生成的是 `IDimension.GetType()=0` 的线性尺寸 + 字面前缀 `<MOD-DIAM>`，SW/PDF 不解析、原样画成 ASCII。新增 `drawing_normalize_diameter_symbols`：把前缀替换为真实 `Ø`（U+00D8），并仅对这些尺寸局部应用 Arial（汉仪长仿宋对 U+00D8 映射异常；不写全局偏好，避免标题栏/其他文字缺字）。
- `drawing_collect_dimension_values` 改用 `IView.GetDisplayDimensions()` 数组枚举（`GetFirstDisplayDimension` 链本机对多数视图为空）。
- `drawing_annotate` 新增 `fixDiameterSymbols`（默认 true）/`diameterFont`；JS `sw_dwg_annotate` 同步。
- **DXF/DWG 导出**：新增 `drawing_export`（对外工具 `sw_dwg_export`），按扩展名 `ModelDocExtension.SaveAs` 无人值守导出，DXF 回传 LINE/CIRCLE/ARC/DIMENSION 计数。G18 实测 DXF≈99KB（178 LINE/6 CIRCLE/6 ARC/15 DIMENSION）、DWG≈52KB（AC1015）。
- 金样本：G18 断言图纸尺寸含 6.6/11、PDF 无 `<MOD-DIAM>`、DXF/DWG 非空且 DXF 几何图元≥10；G13/G14/G19 断言孔草图直径标注回传成功。

### 新增（`assembly` 的 mate 支持实体面，2026-12-11）
`mate` 的 a / b 现在除了 `plane`（组件内基准面）还能写 `face`，按几何谓词在组件里挑实体面：

```json
{"component": "bolt-1", "face": {"kind": "cylinder", "radiusMm": 5.0}}
{"component": "plate-1", "face": {"kind": "plane", "horizontal": true, "pick": "max_z"}}
```

- 谓词：`kind`(cylinder/plane) / `radiusMm`(容差 0.05) / `axis` / `normal`（方向允许反向）/
  `horizontal`(只认 |nz|≈1) / `pick`(first/min_z/max_z/min_radius/max_radius)。
- 同轴心配圆柱面，面重合配水平端面。找端面时 `horizontal: true` 必须给——
  `PlaneParams` 的法向是曲面参数化法向，侧面的基准点 z 可能和顶面一样，只按
  `point.z` 取极值会把侧面当顶面（这个坑在 P4 探针里踩过一次）。
- `_FACE_CACHE` 按组件缓存面对象：重复枚举会让上一批 face 指针失效；
  每次建配合前 `_drop_face_cache()` 重扫，配合求解后再清一次。

**三条 COM 硬约束（都是实机踩出来的，改这段前必读）**：

1. `Component2.GetBodies2(BodyType)` 只吃 **1 个**参数（不是 `IPartDoc` 那版的
   BodyType + VisibleOnly），多传一个立刻 -2147352562「无效的参数数目」。
2. `Face2` 是 RTTI=0 的双接口对象，pywin32 的 CDispatch 调 `GetSurface` /
   `GetNextFace` / `Select2` 一律 -2147352573「找不到成员」。必须自己取 dispid 再
   `IDispatch::Invoke`；Invoke 回来的是**裸 PyIDispatch**，要再 `Dispatch()` 包一层，
   之后 `CylinderParams`(7 元组) / `PlaneParams`(6 元组) 才能直接属性读。
3. `face.Select2(append, mark)` 的 **mark 必须给 0**，非 0 静默返回 False。

**另一个行为陷阱**：同一文档里跑过 `interference` 之后再 `face.Select2` 会全部返回
False（选择状态被干涉检查污染）。所以"先查干涉建配合"的顺序不成立，负样本和正样本
必须分在两个装配里做——G17 就是这么排的。

### 新增（G17 装配金样本）
`G17_assembly_bolt_plate`：轴 Ø10×20 + 环板 外Ø30/内Ø10.5×20（两个同心圆一次拉伸，
避开打孔时再走一遍面选择）。断言五条：两个配合都落树、选面数各为 2、端面间隙 0.000、
板被从 (20,0,30) 拉回轴线、装配后干涉 0；另带负样本（板偏 8 mm 应报 1 处 ~1374 mm³）。
实测 12.2 s 单例；12-11 加入 G18 后全量 **18/18 PASS、187.0 s**。

### 新增（工程图标题栏 / 尺寸导入 / 剖视，2026-12-11）
三个 op 与对应工具，`sw_com.py` 增 340 行支撑：

- `drawing_title` → `sw_dwg_title`：`SetupSheet5` 复位图纸比例（`scale` 默认 1，`null` 跳过），
  再写标题栏「名称/代号/材料」；`model` 可选做模型级双写。
- `drawing_annotate` → `sw_dwg_annotate`：`InsertModelAnnotations4` 把模型尺寸导入视图，
  `types` 位掩码（默认 32768=仅已标记，8=全部）、`eliminateDuplicates`、`markModel` 先批量标记。
- `drawing_section` → `sw_dwg_section`：在父视图画剖切线（父视图模型坐标两点）生成剖视，
  `label` 默认 A →「剖面视图 A-A」，`depthMm` 默认 200。

`sw_dwg_view` 同时补 `name`/`code`/`material` 三个透传参数（建视图时就填标题栏）。
G18 一次跑通：`views=4 total=5 scale=[1,1,1,1] sheet=1.0 annot=3 sec=剖面视图 A-A
pdf=65907B title={'名称':'沉孔板','代号':'G18-001','材料':'Q235'}`。

**长限制解除**：此前"视图改 1:1 后标题栏比例仍显示图纸比例 2:1"的死结，根因是
`Sheet.SetScale` 两参/三参都报「非选择性的参数」；正确入口是 `SetupSheet5`，改完 `sheet=1.0`。

### 修正
- `g17` builder 里 `NewDocument` 出来的零件文档不一定是 ActiveDoc（会话遗留文档会抢活动位），
  `sketch` 的 SelectByID2 因此选不中基准面——统一在建模前 `_activate_doc`。
- 存盘后文档标题会变成文件名，`CloseDoc` 要重新取标题，否则遗留文档。

---

## [0.1.5] 续 · 2026-12-10（重启后验收 + 参数写法兼容）
### 新增（DFM 工艺自检，2026-12-10）
`sw_forge_dfm_review` / `sw_forge_dfm_profiles` 两个工具，桥侧 op `dfm_review` / `dfm_profiles`。
DFM 引擎内置在 `py/dfm/`（纯标准库、零 COM），
只加了一层"SolidWorks 实测 → NeutralCadDocument"的组装器。

- **包络优先走 B-Rep 证据**：`GetPartBox` + `.SLDPRT` 文件 SHA-256 绑定，文档未落盘时降级为参数估算，
  并在报告 `limitations` 里标明——不把参数估算冒充实体测量。
- **内置 4 个工艺档**：`fdm-bambu-x1c` / `fdm-generic` / `sla-generic` / `cnc-3axis`，
  每档都带 `sha256` 指纹；多档按能力交集合并（最小要求取严、最大能力取小）。
- **性能坑**：自动孔识别原本走 `sw_com.tree_items`，11 个特征花 **156 s**（DFM 整体 227 s）。
  改用 `FeatureManager.GetFeatures(True)` 读顶层同一棵树只要 **0.28 s**——切除/异型孔本就是顶层特征。
  实测 DFM 单次 227 s → **0.28 s**。
- **实机验收**（G05 同款件 40×40×20 + Φ10 通孔，V=30429.204）：
  合规参数 10 项全 pass；故意越界（壁厚 0.5 / 成型 20³ / 悬垂 60°）触发 1 fail + 4 fail，
  `status` 恒为 `review_required`——它给风险清单，不给制造认证。
- **孔直径仍是声明优先**：特征名里带 Φ 才认，几何反算留给异型孔向导那一层。

### 修复（`tree_items` 特征树遍历成环，2026-12-10 夜）
给 G12 计时时抓到的：一个只有 9 个特征的零件，单次 `tree_items` 要 **61.77 s**，抽壳后
**90.86 s**。所有走 `find_feature` 的 op（拉伸/切除/圆角…）都被这个固定开销拖着，G12 里一个
Ø2 切孔单独耗 **117 s**。
- **病根**：SW 的父子链会**回指**——`凸台-拉伸1` 的子链是 `草图1`，而 `草图1.GetNextFeature`
  又回到顶层的凸台，`walk(sub)` 因此一层层自套（实测递归深 **139 层**），一路撞满函数里
  4000 节点的预算；预算耗尽，于是每次调用都固定烧满 80 s 左右。
- **修法**：`walk` 里用 `_feature_key` 维护 visited，重复节点跳过但继续走同层兄弟；输出的
  收集顺序改成"先父后子"，保住树的时序（`抽壳1` 仍排在 `凸台-拉伸1` 之后，不是跑到前面去）。
- **实测**：同一零件 `tree_items` 61.77 s → **0.60 s**，`find_feature` 61.4 s → **0.38 s**；
  G12 单例 118.6 s → **6.7 s**；G01–G12 全量 **62.8 s**。
- DFM 那边此前为绕开这个坑改用 `FeatureManager.GetFeatures(True)`（见上），**保持不动**——
  它本来就只需要顶层特征，少一层递归更稳。

### 新增（金样本 G12：DFM 薄壁/小孔护栏，2026-12-10 夜）
`tests/golden/run_golden.py` 增加 `kind="dfm"` 与 `check_dfm`，用例 **G12**：
60×40×20 盒 → 顶面开口抽壳 **1.2**（真薄壁，体积 7283.712）→ front 面 **Ø2 通孔**（穿 1.2 底壁，
体积落到 7279.942）。
- **断言**：`status=review_required`；5 条 fail 必须都在（`machining_min_wall`、
  `profile_minimum_wall`、`profile_minimum_drill`、`profile_tool_inventory`、
  `profile_internal_corner_tooling`）；`missingInputs` 为空（`material` 升必填后，缺料该在
  Schema 层就被挡）；`holesUsed == holesDeclared`；体积 7279.942（tol 0.5%）与 bbox 60×40×20。
- baseline 里 pin 的是 `fail_ids` **子集**断言：以后新增检查项不会误报，删掉既有检查才会红。

### 修复（圆角/倒角/抽壳三个"标了 ✅ 其实调不通"的函数，2026-12-10）
金样本 G09/G10 逼出来的：`sw_com.fillet` / `chamfer` / `shell` 之前一次都没在实机上成功过，
错误被 `except: break` 吞成"一条边都没选中"。四处错一起修：
- **调用对象错**：`SelectionManager.SelectByRay` 在本机后期绑定下直接 AttributeError，
  能工作的是 `Extension.SelectByRay`；参数是 **11 参**（…, Radius, TypeWanted, Append, Mark, Option），
  旧实现按 13 参调。抽壳同理：选面走 `Extension.SelectByRay(TypeWanted=2)`，
  `InsertFeatureShell` 是 **IModelDoc2 的方法**，不在 `FeatureManager` 上。
- **射线起点不能落在实体内部**：起点在体内时 SW 返回离它最近的任意一条边——实测 4 条竖边
  里第一条命中了对角那条，圆角只倒出 3 条（V=31678.097，真值 31570.796）。改成从包围盒中心
  的反方向偏出实体 5 mm 再射回来，4 条各中一条。
- `FeatureFillet3` 的 RadiusCount/Radius 传 `(n, 数组)` 报 -2147352571「类型不匹配」，
  传 0 让 SW 用当前选择集才对；`FeatureManager.FeatureChamfer` 本机不存在，只有 `InsertFeatureChamfer`。
- 新增 `_pick_by_ray`（外部射入的拾取射线）、`_picked_objects`（读选择集）、`_body_center_mm`。

实测（40×40×20 盒，全部 0.0000%）：4 竖棱 r5 圆角 → 31570.796327（理论 32000−4×(25−π·25/4)×20）；
4 竖棱 2 mm×45° 倒角 → 31840.000；顶面开口抽壳 2 mm → 8672.000（理论 32000−36×36×18）；
封闭抽壳 2 mm → 11264.000。

### 新增（工程图 sw_dwg_view，2026-12-10）
- 新 op `drawing` + 工具 `sw_dwg_view`（core 19→20 个工具，桥 43→44 op，对外 42→43）。
  把已存盘的零件/装配投影成标准视图放进新图纸：`views` 默认 front/top/right/iso，
  `paper` 支持 a4/a4p/a3/a2/a1/a0 或 .drwdot 全路径，`scale` 默认 1:1，`layout` 可覆盖落位，
  `save` 给路径才落盘。回包带 `views`（每个视图用了哪个候选名、落位、耗时）与
  `viewObjects`（pos/outline/scale），失败时 `attempts` 是完整尝试链。
- **视图名只有本地化名能用**：中文版 SW2024 上 `*前视`/`*上视`/`*右视`/`*等轴测`
  各 0.16–0.23 s 成功；英文 `*Front`/`*Top`/`*Right`/`*Isometric` **一律返回 None 且耗时 0.00 s**
  （不是拒绝，是根本没查找）。候选链因此做成"本地化名在前、英文兜底"，
  `DRAWING_VIEW_NAMES` 覆盖 front/back/left/right/top/bottom/iso/dimetric/trimetric/current。
- **比例要两步**：模板图纸比例是 2:1，新视图默认 `UseSheetScale=True`，此时 `ScaleDecimal`
  是派生值，直接写会被覆盖回 2.0。必须 `UseSheetScale=False` 再写 `ScaleDecimal`。
  另有两坑：`View.SetScale(...)` 在本机后期绑定下 AttributeError（只能属性赋值）；
  `CreateDrawViewFromModelView3` 返回的是临时 wrapper，对它赋值不落，要重新
  `GetFirstView` 遍历拿真实对象按名字回填。
- 视图枚举不能用 `GetViews`（返回 tuple 的 tuple，取 `.Name` 报 AttributeError），
  改走 `GetFirstView → GetNextView` 链，链头第一个是"图纸N"本身要跳过。
- 建模板走 `NewDocument(gb_a4.drwdot, 0,0,0)`，typeId=3，不需要 `NewDrawing2`。
- 实测（`probe_dwg3`，60×40×10 板 → A4）：整链 9.1 s，四视图全中中文名，
  outline 分别为 68.4×48.4 / 68.4×18.4 / 18.4×48.4 / 57.9×69.6 mm，
  三视图 X/Y 对齐、四视图全在图框内，存出 .SLDDRW 97 KB。
- 已知限制：视图改成自定义 1:1 后，标题栏"比例"字段仍显示图纸比例（2:1）；
  `Sheet.SetScale` 三参/两参都报"非选择性的参数"，`sheet.ScaleDecimal` 不可见，
  要改图纸比例得走 `SetupSheet5`（未做）。暂时按"视图比例正确、标题栏字段待修"记录。

### 变更（扫掠路径支持曲线特征，2026-12-10）
- `sw_com.sweep()` 的路径不再限定草图：先按 `SKETCH` 选，选不上再按 `REFERENCECURVES` 选，
  回包新增 `pathKind`。螺旋线这类曲线特征现在能直接当扫掠路径。
- 实测：profile 草图 r=2 @(10,0) + 螺旋线（r=10 / 高 50 / 螺距 10 / 5 圈）→ `扫描1`（`Sweep`），
  `pathKind=REFERENCECURVES`；整段 12.7 s，其中扫掠本身 **1.7 s**。
- **性能**：原来 entry 里两次 `tree_items` + 一次 `feature_names` 会把单次扫掠拖到 **300 s**
  （螺旋线在场时读树极贵）。改成"名字没给全才读一次树、成功后直接问 `GetLastFeatureAdded`"，
  同一场景降到 12.7 s。
- **几何前提**：轮廓平面要垂直于路径起点。非垂直时 SW 会把轮廓投影到法平面，体积按 cosθ 缩水——
  实测 626.5714 mm³，理论 π·2²·5·√((2π·10)²+10²)=3997.53 mm³，乘 cos(θ)=0.1567 得 626.4，
  与实测吻合（差 0.03%）。→ 已解决，见下面"垂直曲线基准面"。

### 新增（垂直曲线基准面，2026-12-10）
- `sw_com.plane_on_curve(doc, curve, point_mm)`：过曲线上一点、**垂直于**该曲线的基准面。
  走的是 `InsertRefPlane(2 Perpendicular, 0, 4 Coincident, 0)`，先开一张 3D 草图放一个点
  （`EXTSKETCHPOINT`）当"曲线上的点"。op 层仍叫 `plane`（`sw_forge_ref_plane`），
  给 `curve` + `point` 就走这条路，计数口径不变（当时 42 工具 / 43 op，现 52 / 53）。
- **破案关键：`SelectByID2` 的 mark 就是约束槽位序号 0/1/2。** 两个引用都用默认 mark 0 时，
  SW 认为引用全挤在第 1 槽，一律返回 None（耗时 0.1 s）；mark 改对后一次成功。
  单引用（只给曲线）无论怎么配 `OptionOriginOnCurve(512)` 都建不出来——曲线自身定不出面。
  三点定面同理：三个点 mark 0/1/2 + `(4,0,4,0,4,0)` 立刻出 `基准面1`。
- 约束常量表从 `swconst.tlb` 直接 dump（`platform` 里 Python + `pythoncom.LoadTypeLib`）：
  1 Parallel / 2 Perp / 4 Coincident / 8 Distance / 16 Angle / 32 Tangent / 64 Project /
  128 MidPlane / 256 Flip / 512 OriginOnCurve / 1024 ProjectToNearest。
- 实测（新零件，ops 层）：`feat_helix`（Φ20 / 高 50 / 螺距 10 / 5 圈）→ `plane_on_curve`
  过起点 (10,0,0) → `基准面1`；其上画 Φ3 圆 → `sweep` → `扫描1`，
  **V = 2248.450 mm³（理论 π·1.5²·318.119 = 2248.610，比值 0.9999）**；草图原点回读 (10,0,0)，
  平面法向与起点切向夹角 **0.000°**。整链（含建螺旋线）51 s，其中平面 1.3 s、轮廓草图 0.05 s、扫掠 0.5 s。

### 修复（螺旋线在场时读树阻塞，2026-12-10）
- `_pick_plane` 不再调 `tree_items`：front/top/right 走新的 `base_plane_feats`（只走顶层链、
  凑够 3 个 RefPlane 就停），基准面**名字**直接交给 `select_plane` 用 `SelectByID2(name,"PLANE")` 选，
  完全不读树。
- `sketch()` 去掉进入前的 `feature_names` 与退出后的树差集，改用 `GetLastFeatureAdded`；
  `ref_plane()` 的 `newFeatures` 也改用它。
- 效果：**螺旋线之后再开草图 278 s → 0.05 s**；偏移基准面 6.9 s → 0.6 s；放样回归 V=24870.06 不变（理论 24870.94）。
- `_model_to_sketch_local` 的矩阵布局改正：`MathTransform.ArrayData` 是
  `[0..8]` 3×3 旋转（行主序）+ `[9..11]` 平移（米）+ `[12..15]` 尾巴；旧代码按 4 列切成 4×4，
  读到的行不正交、还把平移当成 1 米加到 X 上。同布局新增 `_sketch_to_model` / `_sketch_normal`，
  `sketch()` 回包带 `transform` 与 `originMm`。
- 备注：`GetPartBox` / `GetBodyBox` 对这条螺旋扫掠件给 26.094×26.094×52.963 mm，
  数值扫描的管状体真值是 23×23×52.963（Z 完全吻合，XY 各多 3.09）—— 曲面件的 box 偏松，
  判断体积/形状以质量属性为准。

### 修复（extrude/revolve/loft/hole/build 也去掉了整树差集，2026-12-10）
- 上一段只清了 `sketch` / `ref_plane` / `sketch_on_face`，`extrude()` 里还留着
  `before = set(feature_names(doc))` + 尾部 `created = [n for n in feature_names(doc) if n not in before]`，
  两次整树读就是"盒子拉伸 158 s"和"通孔切除 >350 s"的真因（当时误判成 SW 重建慢）。
- 改法统一：删 `before`，成功后 `doc.Extension.GetLastFeatureAdded` 取名字（再 `GetTypeName2` 校验类型）；
  `revolve` / `loft` / `hole` 的 `newFeatures` 改为回包自身名字；`build()` 的 `newFeatures`
  直接由各步 `created[i]["name"]` 汇总。`ops` 层参数与回包字段全不变（当时 42 工具 / 43 op，现 52 / 53）。
- 实测（`probe_sketch_face_regress.py`，零件20，40×40×20 盒子 + 顶面 Φ10 通孔）：
  盒子拉伸 **161.1 s → 4.2 s**（其中拉伸本身 1.5 s）；通孔切除仍在 **89 s** 但已确认是
  `FeatureCut4` 自身的四次方向试错 + 重建，不再是读树。
- **通孔数值一次吻合**：V = 30429.204 mm³，理论 32000 − π·5²·20 = 30429.204，比值 **1.0000**。
  这也是 `sketch_on_face` 坐标改写（`_model_to_sketch_local` 矩阵布局 + `_sketch_to_model`）的首次
  实机切除验收——此前只在实测矩阵上做过已知答案往返。面内圆心落在盒顶面正中 (0,0,20)，
  法向朝外，through_all 照常切透。
- 顺手改掉 `ref_plane` docstring 里"`before` 必须在选中之前取"的旧纪律（已不适用），
  换成"要新特征名一律走 `GetLastFeatureAdded`"。


### 修复（草图坐标与选择后读树，2026-12-10）
- **2 维草图坐标按"草图平面内 (u, v)"解释**，不再当模型 (x, y)：`_project_entities` 里
  `top` → `[u, -v, 0]`、`right` → `[-v, u, 0]`、`front` 保持 `[u, v, 0]`。
  旧实现在 top 面只取 `(x, -z)`，2 维点的第二分量被当法向丢掉，两点投影后重合 → 零长度 →
  SW 判空草图直接丢弃，回包报 `COM_ERROR：草图退出后特征树里没看到新草图`。这也是"同一文档第二张草图建不出来"
  与 top/right 面矩形退化的真因；3 维输入仍按模型坐标，语义不变。
  实测：新建零件先画 front 圆 r=10（`草图1`，segments=1）再画 top 线 `[0,0]→[0,50]`（`草图2`，segments=1），
  两张草图都进树，**16.2 s 跑完**。
- **`sweep` / `loft` 的 `before` 读树挪到"选对象之前"**：原实现在选完轮廓/路径后才 `feature_names(doc)`，
  与拔模同源的阻塞（选完 N 个对象后读特征树会长时间不返回），`InsertProtrusionSwept4` 根本没机会发出。
  实测修复后：front 圆 r=10 + top 线 50 → `扫描1`，**V=15707.963268 mm³**（解析 π·10²·50=15707.963268），
  单次 sweep 调用耗时 **183.9 s**（SW 真在算，`Responding=True`、CPU 每 2 分钟涨 ~114 s）。

### 新增
- `sw_com.arg(args, key, default)`：参数读取兼容 camelCase 与 snake_case。几何参数一直是 snake_case
  （`point_mm`），文档级参数却是 camelCase（`readOnly` / `outDir` / `saveAs` / `keepBmp`），调用方混写时
  被 schema 或本层静默丢弃、回落到默认值——复测里 `read_only=false` 就是这样变成"强制只读"的。
  已覆盖 `readOnly` / `outDir` / `saveAs` / `keepBmp` / `maxNewDocs` / `modelType` / `revType` /
  `circularProfile` / `formSolid`。

### 新增（2026-12-10 第二次增补：实体旋转 / 放样 / 扫掠）
- `sw_forge_build` 的 `steps` 从 3 种 op 扩到 6 种：新增 `revolve` / `loft` / `sweep`。
  此前这三种只有 `surface` 包提供、且**只出曲面**；实体版按已验证的参数形状实现：
  - `revolve` → `FeatureRevolve2`（20 参）：`SingleDir, IsSolid, IsThin, IsCut, ReverseDir, BothDirSameEntity,
    Dir1Type, Dir2Type, Dir1Angle(弧度), Dir2Angle, OffsetReverse1/2, OffsetDistance1/2, ThinType,
    ThinThickness1/2, Merge, UseFeatScope, UseAutoSelect`。角度小于 360 时正反各试一次，谁成立记谁。
  - `loft` → `InsertProtrusionBlend2`（18 参）；`sweep` → `InsertProtrusionSwept4`（11 参），
    扫完用 `GetTypeName2()=="Sweep"` 核对——SW 失败时不一定返回 None，可能建出别的东西。
  - STEP schema 新增 `angle` / `flip` / `profiles` / `profile` / `path`，op enum 同步扩到 6 个。
- 实机验收（2026-12-10）：front 面 25×20 矩形 + Y 向中心线，`revolve` 360° → 特征 `旋转1`，
  **V=39269.908 mm³，解析值 π·25²·20=39269.908，误差 0.0000%**；收尾关闭自建未命名文档，活动文档回到用户原件。
- **未自证**：`loft` 需要异面轮廓，本版没有"建偏移基准面"的工具，两条平行草图凑不出来，只落了代码与错误提示；
  `sweep` 的路径必须从轮廓平面出发，最小验证还没排上。这两者在真机上**尚未跑通，别当已验收**。

### 新增（2026-12-10 第三次增补：装配配合 mate）
- `sw_forge_assembly` 新增 `action="mate"`（与 list/insert/fix/float 同级），v1 只支持**两个组件内基准面**：
  - 参数：`{mate_type, a:{component,plane}, b:{component,plane}, distance_mm, angle_deg, flip, align}`
    （工具层写 `mate_type`，因为 JSON Schema 的 `type` 是关键字；py 层同时认 `type`）。
  - 组件内基准面引用名 = `<基准面名>@<组件Name2>@<装配体标题去扩展名>`，如 `右视基准面@Part1-1@装配体1`；
    中文模板名 `前视/上视/右视基准面`，别名 `front/top/right`（另有 bottom→top、back→front、left→right）。
  - `AddMate5` 按 **14 个位置入参 + 1 个 out errorStatus**：
    `(mateType, align, Flip, distance×3, 0, 0, angle×3, False, False, 0, byref)`；
    `swMateType_e` coincident=0…symmetric=8；`swMateAlign_e` aligned=0/anti=1/closest=2。
    `flip=true` 时走 align=anti，第 3 参（Flip）恒 False（按当前实现约定）。
- **两个必须记住的 COM 坑（2026-12-10 实测，逐个形状消融）**：
  1. `SelectByID2` 的 `Callout` 必须是 **`VARIANT(VT_DISPATCH, None)`**。
     `None` / `pythoncom.Empty` / `VARIANT(VT_EMPTY)` / `VARIANT(VT_NULL)` 全部报
     `-2147352571 类型不匹配`（subcode 8）。与 `SaveAs` 的 `ExportData` 是同一个坑。
  2. `AddMate5` 的 out `errorStatus` 必须 byref（`VARIANT(VT_BYREF|VT_I4, 0)`），
     少了它报"非选择性的参数"，传普通 int 报类型不匹配（subcode 15）。
     pywin32 下这个 byref 回填拿不到，**只能以 mate 对象是否为 None 判定成败**。
  3. 装配文档上 `doc.SelectionManager` 在 late binding 里不暴露 `ClearSelection2`、`doc.GetMates` /
     `doc.GetAssembly` 也取不到——清选择用 `doc.ClearSelection2`，`AddMate5` 直接调 `doc` 即可
     （不必拿 AssemblyDoc），配合数无法读，只能报 `null`。
- 实机验收（2026-12-10，`tests\scripts\probe\probe_mate.py`）：两块 60×40×10 板，A 在原点、B 沿 +X 偏 100 mm
  （干涉 0）→ 两板「右视基准面」coincident → 特征 **`重合1`**，选中 2 个基准面，
  **B 从 x=70 被拉到 x=-30（位移 100 mm）**，两板完全重合。
  观察：配合把两板拉到完全重合后，`interference` 报 0 处——配合件之间的"完全重合"被 SW 当
  coincident 而非干涉，属 SW 行为，不是 mate 失败。
- **v1 边界**：只认基准面，不认实体面/边/点；没有"按距离限制"(limit mate)、没有剖切配合、
  没有对称配合的选择语义；同组件自配会被挡（至少两个组件）。

### 修复（2026-12-10 第四次增补：SelectByID2 的 Callout 形状 + 曲面选体）

**Callout 形状之争，实测结论是"两类 API 相反"**
- `Extension.SelectByID2` 的 `Callout` **只吃** `VARIANT(VT_DISPATCH, None)`。
  `None` / `pythoncom.Empty` / `VT_EMPTY` / `VT_NULL` 全部 `-2147352571「类型不匹配」`，subcode 恒为 8。
  新增 `sw_com.empty_dispatch()`（缓存这个 VARIANT）与 `sw_com.select_by_id2(doc, name, kind, append, mark)`：
  成败**不抛异常**，返回布尔。
- `Extension.SelectByRay` 的 `Callout` 正相反，**只吃 `VT_EMPTY`**（`VT_DISPATCH` 同样 subcode 11 类型不匹配）。
  两类都是 11 参：`(px,py,pz, dx,dy,dz, radius, type, append, mark, callout)`。
- 因此 `core` 的 `loft` / `sweep` 里三处 `..., None, 0)` 是**从写下那天就不可能成功**，不是"没排验证"：
  已全部改走 `select_by_id2`。surface 包 `_select` 同改。

**曲面选体：拿不到 body 句柄，只能按"曲面体特征"名选**
- `tree_items` 改为递归 `GetFirstSubFeature`（新增 `_feature_key` 去重、4000 节点预算）。
  效果：能多列出「注释 / 环境光源 / Configuration Table」等子节点，但**「曲面-旋转1」仍然不在树里**——
  `FirstFeature` 顶层 19 项没有它，「曲面实体」「实体」两个文件夹的子链也为空，`FeatureByName` 也查不到。
- 这台机器的晚绑定确实坏了：`GetBodies2(0/1, True/False)` 恒 `None`；`GetSelectedObject6` 返回的
  CDispatch 上任何方法都不可调用（`<unknown>.Name`）；`gencache.EnsureDispatch` 报
  "This COM object can not automate the makepy process"。
- **唯一可用通道**：`SelectByID2(name, "SURFACEBODYFEATURE")` → **COM 返回 False，但 `GetSelectedObjectCount2` = 1、type = 25**。
  所以选体的成败只能看选择集计数，"返回 False"不能当失败。`ops_surface._select_bodies` 已按此重写：
  名字来源改为「显式 `bodies`」→「同文档上一次 `surf_*` 建的曲面名」（`_LAST_SURFACE` 缓存）。
- `_report` 的 `bodies` 不再是 `len(_sheet_bodies(doc))`——那个函数把 `SurfaceBodyFolder`（名字里含
  "Surface"）当成了一个曲面体，所以**每次都报 `bodies: 1`**。改为"按名字能不能选中"来判，并附 `featureCount`。
- **加厚 / 缝合仍是断口**（加厚已于 12-10 夜打通，见本节末条）：`FeatureBossThicken` 参数个数 7 已用逐个数消融确认（1~6 报「非选择性的参数」，
  8+ 报「无效的参数数目」），`InsertSewRefSurface` 是 5；两者都在"选中 1 个对象"后返回 `None`——
  因为选择集里只有"曲面体特征"，不是曲面体/面。已排除的路径：`SURFACEBODY` / `SOLIDBODY` /
  `BODYFEATURE` / `REFSURFACE`（count 全 0）、坐标选面 `SelectByID2("", "FACE", x,y,z,...)`、`GetFace` 系列（无句柄）。
  两个 op 现在抛**明确错误码** `THICKEN_NO_BODY` / `SEW_NO_BODY`，不再报误导性的"曲面体一个都没选上"。

### 实测（2026-12-10 第四次增补）
- `tests\scripts\probe\probe_surface.py`：front 面 25×20 矩形 + Y 向中心线 → `surf_revolve` 360°
  → `feature: 曲面-旋转1`、`bodies: 1`（按名字选中）、`areaMm2: null`（曲面无质量属性，正常）。
  `surf_thicken` → `THICKEN_NO_BODY`（已知限制，非回归）。总判定 PASS。
- `tests\scripts\probe\probe_dir.py` 结论：`pywin32` 动态分发的 `dir()` 返回 0 个方法，无法反射枚举 API，
  参数个数只能靠"逐个数消融"试出来（本轮对 `FeatureBossThicken` / `InsertSewRefSurface` /
  `SelectByRay` 都用了这个方法）。

### 修复（2026-12-10 第五次增补：选择层配方收敛）
- **空 Callout 的配方从三处收成一处**：`ops_assembly._empty_callout()` 与
  `ops_feature._null_dispatch()` 现在都直接转发 `sw_com.empty_dispatch()`，各自不再建本地缓存。
  此前同一份"必须是空 DISPATCH"的结论在三个文件里各写一遍，谁改了谁没改全靠记性；`surface` 包当年
  就是漏改的那个（用 `VT_EMPTY` 还写着"已验证"）。
- 顺手清掉 `ops_feature.py` 里因此不再使用的 `import pythoncom` / `from win32com.client import VARIANT`。

### 实测（2026-12-10 第五次增补）
- `_select_face(face, append)`（feature 包）旧实现把 `append` 写死成 `False`，多面特征（拔模这类）逐次
  选择会把前一张面覆盖掉。改成透传后，在同一块 60×40×10 板上连续选两面：
  `append=False` → 选择计数 **1**，第二面 `append=True` → 计数 **2**，`ClearSelection2(True)` 后归 **0**。
  说明追加语义在 face 对象上确实生效（不是只对 `SelectByID2` 有效）。

### 修复

- `open` 回包补 `op: "open"`，与其它 op 对齐（此前调用方读 `op` 拿到 null）。
- `registry.defineTool` 给每个 camelCase 参数自动补一个 snake 别名（`readOnly` → `read_only`），并在
  `execute` 前折算回原名；五个包各自一份 registry 都补了。

### 实测
- 装机副本直连：`open(read_only=False)` → `readOnly=False`、`is_read_only=False`；`dimension` rv=0；
  `param_set` 120→140 读回 140。

### 修复（2026-12-10 第六次增补：`surf_thicken` 打通，三层根因）
- **选择层**：`SelectByID2(name, "SURFACEBODY")` 才是选曲面体的正确类型（ret=True / count=1 / type=75）。
  前一条把 `SURFACEBODY` 判成"count 全 0"是 Callout 传了 `None`/`VT_EMPTY` 造成的假阴性；
  `empty_dispatch()` 修好后这条路一直可用，只是当时没人回头复测。
- **单位层**：`FeatureBossThicken` 的 Thickness 收**米**，`surface` 包直接把毫米塞进去（3.0 = 3 米），
  SW 不报错、只返 None。改 `thickness * sw_com.MM`。
- **参数层**：`FillVolume` 必须 `False`，`True` 时同样静默返 None。3 个条件缺一不可。
- **状态层**：`save` 另存会改文档标题，`surface` 按标题缓存的曲面名记忆随即失效（revolve → save → thicken
  直接 `NO_SURFACE_BODY`）。`_surface_names` 现在查不到就走 `GetBodies2(1, True)` 现场枚举。
- 签名本身（7 参）已从 `sldworks.tlb` 直接核对，`IFeatureManager.FeatureBossThicken` 参数名
  `Thickness/Direction/FaceIndex/FillVolume/Merge/UseFeatScope/UseAutoSelect`，不必再"逐个数消融"。

### 实测（2026-12-10 第六次增补）
- 标定件：R10×45 圆柱曲面加厚 3 mm → 7,209.96 mm³（解析 π(10²−7²)·45 = 7,209.6，误差 0.005%），
  确认 `side1` = 向内。
- 交付件：漏斗接管曲面回转体 → 1 实体、0 曲面体、bbox 60×45×60、体积 20,551.35 mm³。
- 附带踩坑：探针里调用过 `gencache.EnsureModule` 生成 SW 类型库包装后，晚绑定被早绑定顶替，
  `OpenDoc6` 立刻报 `int() argument ... not 'VARIANT'`。清掉 `%TEMP%\gen_py\3.12\<GUID>.py` 与
  `dicts.dat` 即恢复 —— **不要给 SW 主接口跑 makepy**。

## [0.1.4] - 2026-12-09

补齐装配四件：`assembly` / `interference` / `bom` / `study`（按装配能力缺口清单补齐）。
python 层已在本机 SW2024 实机跑通；**客户端会话内尚未验收**，装好后要在真实会话里调一次再抬正。

### 新增

- **`assembly`**：`action=list / insert / fix / float`。insert 走 `AddComponent5`，
  失败退 `InsertComponents2`；`fix`/`float` 走"选中组件 → FixComponent/UnfixComponent"。
  **没有 mate**：跨组件选面的配合单独排期（见 `C:\Temp\internal\assets\plans\`）。
- **`interference`**：`InterferenceDetectionManager`。late-bound 下 `GetInterferences` 会被
  解析成属性返回 None，改为"调用式 / 属性式 / dispid 直调"三路兜底；拿不到数组时用
  dispid 2 的计数兜底，计数 >0 而取不到详情就报 `COM_NULL`，不假装"无干涉"。
- **`bom`**：顶层组件按"文件+配置"聚合，压缩件不计。
- **`study`**：≤50 个尺寸变体，逐个设 `SystemValue` → 重建 → 读体积/包围盒，结束恢复原值并回读核对。

### 修复（都来自这次实机踩坑）

- **`AddComponent5` 的 X/Y/Z 是米，不是 mm**：早先按 `mm*1000` 传，组件被扔到 50 km 外，
  `interference` 报 0，看起来像"算法不灵"。现按 `mm/1000` 传；同时**不回显请求位置**，
  改为读回 `Transform2.ArrayData[9:12]` 的真实平移——实测 SW 会自己对齐，请求 0 也可能落在
  `-质心` 处，回显请求值等于撒谎。
- **组件 `GetPathName` 在本机是属性**：`comp.GetPathName()` 抛 `TypeError('str' object is not
  callable)`，异常被吞后 `path` 恒为空，BOM 全成了"未落盘的虚拟件"。统一走 `sw_com._value`。
- **`Transform2.ArrayData` 布局**：前 9 个数是 3×3 旋转，第 10~12 个是平移（米），尾巴 4 个
  `(1,0,0,0)`；不是标准 4×4 行主序，按 12~15 取会永远是 0。
- **`EditRebuild3` 是属性不是方法**：`doc.EditRebuild3()` 直接 TypeError，重建一律走 `sw_com.rebuild`。

### 修复（2026-12-10：insert 必须先让 SW 载入目标文件）

- **`AddComponent5` 对"磁盘上有、会话里没打开"的文件静默失败**：返回 None、一个组件都不插；
  `AddComponent` 返回 False；`InsertComponents2` 在本机 `IModelDoc2` 上根本不存在（AttributeError）。
  同一份 100×100×20 零件，未打开时 count=0，先 `OpenDoc6(Silent)` 再插则 count=1。
  现 `insert` 前走 `_ensure_loaded`（遍历打开的文档比路径，缺则静默载入），插完把活动文档
  拉回装配、关掉自己开的那份。**这条只有在"零件未打开"时才暴露**，所以 12-09 直连测试没撞上。
- 连带修正：载入后 SW 的自动对齐变得可预测——两块 100×100×20 板按 x=0 / x=50 插入，
  干涉体积正好 **100000 mm³**（= 50×100×20 的解析值），此前"摆位不可控、体积没法标定"的说法作废。

### 已知未修

- 插入的**绝对位置**仍由 SW 决定（请求 0 可能落在 `-50,-10,-50`，请求 50 落在 `0,-10,-50`）；
  相对间距基本保住了，但精确摆位仍要等 mate，或先在 SW 里手动配合。
- 干涉结果的 `components` 列表恒为空（`IInterference.GetComponents2` 在本机取不到），
  只能报体积，报不出"是哪两个零件"。

---

## [0.1.3] - 2026-12-09

dimension 升级为可标注（AutoDimension2 基准线法，一次 1 个尺寸）+ 五个重复 op 摘除 + 桥超时自愈。

### 修复（2026-12-09 第三轮：草图尺寸参数化，直连实机）

- **`_display_dims` 的 `limit=12` 会把新尺寸截掉**：仪表盒底壳光特征尺寸就 9 个，标注出来的
  `D1@草图1` 排在后面直接被切，`created` 判空 → 工具谎报"没有新增尺寸（已标注过）"。
  上限提到 512 并按 FullName 去重。
- **`dimension` 的 created 少报**：`D2@草图1=80` 本来就标出来了，但显示尺寸链读不到它。
  现在读完之后按 `D1..D4@{草图}` 补一轮 `doc.Parameter` 探测，两个方向都能报出来
  （"一次只出 1 个基准尺寸"这条旧结论在 120×80 矩形上不成立，实测两个都出）。
- **跨文档串味**：进/出草图会把活动文档切走，`GetFirstDisplayDimension` 会返回**别的零件**
  的尺寸，created 里凭空多出 9 条 `@AssemblySmokeB.Part`。新增 `_own_dims()` 按 FullName
  后缀认领（`@<零件名>.Part`），`_activate_doc()` 在读之前把目标文档拉回前台。
- `_display_dims` 与 `dimension` 都过一遍 `_own_dims`，回包里的尺寸清单只剩本文档的。
- **`ActivateDoc3` 一直没生效**：签名是 `(String Name, Boolean, Int32, Int32&)`，旧代码按
  `(doc, 0)` 传，静默 False。多文档并存时"open 后激活"等于空转，进/出草图一回来活动文档
  就跳走。`_activate_doc()` 改为按标题激活 + 回读校验，`ops_doc.open` 也改走它。
- **`sw_param_set` 加跨文档防线**：名字后缀 `@<零件名>.Part` 跟目标文档不符的直接拒写——
  本次实机就误写了一次别的零件（AssemblySmokeA 的拉伸深度 45→140，未保存即丢弃）。
- 实测（2026-12-09 23:47 直连）：`D1@草图1=120`、`D2@草图1=80` 两个方向都标得出来，
  `param_set` 改 140 读回 140；改宽后 bbox 145×90×45（模型缺对称约束、法兰独立草图不跟）。

### 修复（客户端八步自检暴露，2026-12-09 第二轮）

- **`dimension` 的流水账摘要为空**：`recorder._brief_result` 只对 `build/new/open/save/close/inspect/view` 提取字段，`dimension` 落到 `res:null`，日志里看不出"到底标出了什么"。已加 `dimension` / `sketch_face` 分支，落 `created`、`measured`（4 个长度）、`expect`、`pass`、`matched`、`mark.ok+rv`、`sketch`。
- **`sw_forge_view` 整条回包失败**：`inspect.js` 直接读 `ctx.attachments`，而 `index.js` 只 inject 了 `tools` / `systemPrompt`，框架代理抛 `cannot get property "attachments" without inject`——图片已落盘，回包却只剩这条错误。已补 `attachments` 注入 + `resolveAttachments()` 容错探测，取不到服务就退回"只回路径"，不再打挂整条工具。
- **`sw_forge_close({})` 空转**：默认姿势是"只关未落盘"，`save` 之后文档有了 path 就被跳过，`close({})` 回"没有需要关的文档"——刚存完想释放内存却关不掉。默认改为"关本桥建的全部（含已保存）"，`untitled:true` 保留旧保守姿势。

- **`sw_feat_pattern(circular)` 把"每份角度"当"总角度"传（静默失败，2026-12-09 齿轮汇报）**：`FeatureCircularPattern4` 第 2 参 Angle 是**总角度**，旧实现直接塞 `spacing_mm`，齿轮 40 份传 9° 就只把 40 份挤进 9° 扇形里，工具却照样回报"40 份、9°"成功。修法：`spacing_mm` 语义定为**每份角度**，`total_angle = 每份 × count`，另开 `total_angle_deg` 直接给总角度；`equal_spacing=false` 才按每份角度原样传（非等距时 SW 收的是间距）。回包补 `totalAngleDeg` / `anglePassedDeg` / `instances:null` / `instancesVerified:false`，message 改成"每份 X°、总角度 Y°…份数未实测，请用体积/包围盒复核"——`GetInstancesCount` 一族 getter 在本机晚绑定下全部抛 `<unknown>.X`，没法自证。core `sw_com.pattern()` 的同类隐患一起修（2054 行改用总角度、兜底不再回显请求值），该 op 已从 `ops_doc` 摘注册，属预防。
- **齿廓跟"已有盘"合并时 `FeatureExtrusion3` 会静默回空（2026-12-09 实测）**：同一条 m4/z40 渐开线闭轮廓，作为第二个特征叠加到 Ø150 盘上时，SW 直接回 `COM_NULL`（不报错、不生成特征）；换姿态（0° / ±15° / 45°）、改齿根圈半径都救不回来。成活的顺序是：**齿先做（首特征，不需要 merge）→ 盘再 merge → 阵列放最后**。
- **圆周阵列自动造的轴可能是 Y 轴（2026-12-09 修复，feature 包）**：`_ensure_ref_axis` 旧实现插完轴后取 `axes[0]`——**树里第一根** RefAxis。文档里只要残留过上次试错留下的轴，就会拿到那根旧轴；阵列照样 `ok:true`，齿却绕水平轴翻成"轮圈"（bbox 172×150×172）。两处改法：①只认本次新建的那根（before/after 名字差集）；②优先建真正的 Z 轴（右视基准面 × 上视基准面 = YZ∩XZ），"从圆柱面造轴"降为回退。实测：空件无残留轴 → 自动建 `基准轴1`（Z），4×90° 后 V=357953.067、bbox 150×150×30；预置一根 Y 轴（前视×右视）再阵列 → 无视旧轴、新建 `基准轴2`（Z），bbox 仍 150×150×30。
- **实机复验（齿轮 m=4 z=40 pa=20°，2026-12-09）**：齿厚按 `sigma(r)=half_s+inv(alpha_p)-inv(alpha_r)` 递减（实测 根圆 8.145 / 分度圆 6.283 / 齿顶圆 3.043 mm）→ 齿（首特征）→ 盘 Ø150×20 merge → 40 份 9°（轴向 = 右视×上视）。成品 `C:\Temp\CAD\渐开线直齿轮-m4-z40.SLDPRT`，V=398674.563、bbox 168×168×20，关掉重开复核一致。齿根圈取 r=70 让齿与盘有真交集，比理论 398067.43 多 607 mm³（0.15%，埋盘内不可见）。

### 口径

- **op 计数**：桥合并五包共 **36 个 op**（core 14，含 `journal`/`journal_mark`；feature 7、surface 6、mesh 4、param 5），对外注册工具 **35 个**（`mesh_to_surface` 封存未注册）。"core 12" 只是 `ops_doc.py` 的业务 op 数，不是桥总数。

### 新增

**草图尺寸（`sw_forge_dimension`，工具名同 op `dimension`）**

- **自动标注（新）**：`AutoDimension2` 基准线法——竖线 `Select3(append=False, Mark=2)`、横线 `Select3(append=True, Mark=4)`，再 `AutoDimension2(1,1,-1,1,-1)`；`rv=0` 时返回 `created`（本次新建的尺寸，如 `D1@草图1 = 40 mm`）与 `mark`（`return_code` / `code` / `baseline`）
- 参数 `annotate=false` 则只读核对；标注失败自动回落只读路径，不假成功
- 核对部分：段长 `a_len_mm` / `b_len_mm`、净间隙 `x_gap_mm` / `y_gap_mm`、回读已有 `dims`、可选 `expect_mm`（±0.05 mm）判 `pass` / `matched`
- 新增辅助：`_display_dims`（遍历特征树收尺寸）、`_empty_callout`（`VT_DISPATCH` 空值）、`_match_segment`（两端点都对上）、`_autodimension_baseline`（先选中草图特征再进草编 → 选基准线 → 标注 → 退草编）

**限制（已写进工具说明）**：一次调用只稳定产出 1 个基准尺寸，第二方向二次调用被 SW 判"已完成"跳过；要第二个方向需宏或界面手工。

### 变更

- `hole / pattern / fillet / chamfer / shell` 五个 op 从 `ops_doc.py` 摘除 `@op` 注册（实现仍留 `sw_com`，需要时加回装饰器即可）。这五个与 feature 包 `sw_feat_hole / sw_feat_pattern / sw_feat_fillet / sw_feat_chamfer / sw_feat_shell`（0.4.0 已实机验收）重复，core 这份从未进过 客户端会话。core op 17→12，桥总 op 14（含 log 2），对外统一走 feature 包
- `sw_com.dimension` 签名加 `annotate`，返回体加 `created / mark`；`ops_doc.dimension` 透传

### 修复

- `lib/bridge.js`：`request` 超时原来只 `pending.delete(id)` + reject，不杀子进程——那个 op 还堵在 COM 里，Python 主循环不再读 stdin，后续请求全滞在管道，桥等于永久报废直到重启客户端。现在超时即 `close()`：杀进程 + 把在途请求全按 `BRIDGE_RESET` 拒掉，下一次 `request` 自动起新桥
- `sw_com._watchdog_dialogs`：由 `ISldWorks.GetUserWindowWindows()` + `win.Close()`（走 COM，SW 主线程被模态框卡住时自身也会卡）改为纯 Win32 `EnumWindows + GetClassNameW/GetWindowTextW + PostMessage(WM_CLOSE)`，只动类名 `#32770` 且标题带"错误/Error"的框，避免误关主窗口

### 实测记录（SW 2024 SP0.1，无人值守）

| 路径 | 结果 |
|---|---|
| `doc.AddDimension2`（退出草图 / 草编态） | 选择被 `InsertSketch` 清空，0.0s 返回 None |
| `SketchManager.AddAlongX/YDimension`（草编态 + 两段 Select2） | 锁死主线程，无弹框，connect 无响应，只能强杀 SLDWORKS |
| `ISketch.AutoDimension`（不带基准线 Mark） | 同上，锁死 |
| **`ISketch.AutoDimension2` + 竖线 mark=2 / 横线 mark=4** | **rv=0，0.03–0.1s 生成 `D1@草图1 = 40.0`，不锁死（现方案）** |
| 参数矩阵：选 4 段 / `Scheme(2,2)` / 含 0 的 Scheme | rv=12 / 出 0.0 值 / rv=1，均不可用；**只有 Scheme(1,1) + 1 竖 1 横成功** |
| 全链路（直连 / 桥） | 直连 2.92s、桥 2.59s 生成 `created`；只读回退 1.26s；体积 8000、bbox 40×20×10 |
| 第二方向：换另一对基准线再调 | rv=0 但不新增（SW 判"已完成自动标注"跳过）；换两条水平线（都 mark=4）→ rv=12 |
| 宏通道 `RunMacro2`（试过但未采纳） | 0.04s 起跑、宏能进草编，但 SWBasic 内 `ActiveSketch`/`GetSketchSegments` 报"运行时错误 13 类型不匹配"；错误框只能给「结束」发 `BM_CLICK` 才退。结论：不依赖宏 |

---

## [0.3.0] - 2026-12-07

文档生命周期闭环（关文档 + 归属簿 + 先存后关）+ 连续新建拦截 + "改已有模型优先"的引导层。

三个起因。其一，真机事故：测试会话 10 分钟堆出 12 个文档，全是"新建后马上建模"的实体件，
0.2.0 的两档口径（空壳 ≥3、总数 ≥25）全放行——每轮都 build 出实体，空壳档永远不触发，
总数又凑不到 25。其二，`assets/plans/sw-forge-文档生命周期-分析.md` 的结论：
工具链里**根本没有"关文档"这个动作**，一次建模 = 一个文档，`save` 只是给文档起了名、
不释放内存，于是文档只增不减，一停一个零件约 1.6 GB。守卫只会拒绝、不会回收，
而拒绝文案让 agent "先关文档"——agent 手里却没有关的工具。其三，关文档也不能随便关：
用户的建模习惯是"改完就存、存了才关"，不存就关等于把刚做的活丢掉。

### 新增

**关文档（`sw_forge_close`，第 10 个工具 / 第 10 个 op）**

- 默认**先保存、再关闭**，三步，任一步失败就放弃关闭：
  1. `GetSaveFlag()` 判有没有未保存改动
  2. 已命名 → `Save2(0)` 原地存；未命名 → `Extension.SaveAs` 存到 `saveAs` / `outDir`（带时间戳）
  3. 回读 `GetSaveFlag()` 确认已转 `False`，再 `CloseDoc(现读标题)`
- 「存不上就不关」是硬语义：`_save_before_close` 失败时文档留在打开状态，
  在 `failed[]` 里给"没保存，所以没关：<原因>"，绝不继续往下关
- 未命名文档的落盘目标：`saveAs` 参数 > `outDir` / `<清洗标题>-<时间戳>.SLDPRT`；
  标题按 Windows 非法字符清洗；目标已存在报 `FILE_EXISTS`，不覆盖
- 参数 `save`（默认 true）/ `saveAs` / `outDir` / `doc` / `all` / `untitled` / `force`；
  只有显式 `save:false` 才走丢弃路径
- 返回每个 closed 项带 `saved` 与 `savedPath`；另有 `failed` / `remaining` /
  `memoryMb{before,after,freed}`，关完 `sleep 1.5` 再回读（SW 释放内存有 1~2 秒延迟）
- **标题必须现读**：`SaveAs` 之后标题会变，拿旧标题调 `CloseDoc` 是静默空操作，不报错也不关
- **`IModelDoc2.Close()` 会打死 SLDWORKS，已封**。只能用 `ISldWorks.CloseDoc(title)`；
  `swDoNotPromptSaveDoc` 在本机 SW2024 的 `swUserPreference*_e` 里根本不存在
  （771 + 611 + 217 项逐项扫过），"临时关弹框开关"这条路走不通——只能自己先把内容存好

**归属簿（`OWNED`）与自动回收（`_reclaim`）**

- `OWNED` 记录本桥 `new` / `open` / `save` / `build` 过的文档：标题、路径、创建序号、最后动它的 op。
  有路径用 `normcase(abspath)` 做键，无路径用 `untitled:<标题>`；`SaveAs` 之后键从
  `untitled:` 迁到路径（实测走通）
- 安全性靠归属簿而不是靠猜：不带参数时只关"本桥建的 + 未落盘"的；点名关别人的要
  `force: true`，否则报 `NOT_MINE`。落盘的、用户手开的一律不碰
- `_reclaim()` 只在守卫触线时被调用，**先存后关**：回收前判 `_doc_solid_count > 0` 或 dirty，
  有内容就先 `_auto_save_untitled()` 落盘，存成功才关；真正的空壳（零实体、无改动）
  只清内存、不产文件。存不上就跳过它，不关
- 落盘目录 `$SW_FORGE_RECLAIM_DIR`（默认 `C:\Temp\internal\work\out`）；
  日志报"关掉了 X, Y；先存了 N 个"
- 守卫 `_guard_new` 触线时**先尝试自收再判定**：空壳档若收完低于上限就直接放行；
  拒绝文案给出可执行下一步（"直接在它上面接着 build / save 再 close"），并带"已自动收回 N 个"

**信息层**

- `sw_forge_status` / `sw_gate_census` 增加文档面板：`documents[]`（title / path / type / solids /
  dirty / mine / op）、`docCount`、`mine`、`memoryMb`（`GetProcessMemoryInfo` 读 `PrivateUsage`）
- `status` 把 census 包在 try 里，失败只加 `censusError` 不让 status 整体挂

**守卫第三档：连续新建（`DOC_BUDGET_REPEAT_NEW`）**

- 会话级计数：连续 `new` 成功 ≥2 次后，下一次 `new` 直接拒绝（第 3 个起拦；
  `sw_forge_new` 的 `maxNewDocs` 参数可调，默认 2）
- `open` / `save` 成功即复位——"打开原模型改"正是要引导的路径，open 一次不该罚下一次 new
- 拒绝消息点名活动文档，提示 open 那个文件接着改或先 save；`force=true` 单次豁免
- 计数存桥进程内存，重启即复位；SW 侧未保存文档不受影响（总数档继续兜底）

**引导层（治本）**

- GUIDE 新增"建模原则：改已有模型优先"段：`sw_forge_open` 打开已有文件增量修改，
  `sw_forge_new` 只用于确实需要全新零件
- GUIDE 的造零件顺序改为 `new → build → inspect → save → close`，并写明"一个零件约 1.6 GB"
- `sw_forge_new` 描述同步改写；`sw_gate_census` 增加 `active`（活动文档标题）
- `sw_forge_build` 的 `sketch` 参数描述去掉 `"Sketch1"` 误导——中文模板的草图叫「草图1」，
  不传最省事

### 修复

- **`Save2` 返回的是错误码不是布尔**：`0` 才是成功。原来的 `save` op 写
  `bool(_value(doc, "Save2", 0))`，成功时 rc=0 被当成 `False`，于是**每次原地保存都误报
  `SAVE_FAILED`**。抽出 `sw_com.save_in_place()` 统一处理：先看 rc，再回读脏标记，
  两道都过才算成功。这个 bug 只在成功路径上出错，测失败分支永远发现不了
- `sw_com.close_document()` 增加 `discard` 参数，让"存过再关"的调用方可以不清脏标记

### 修复

**`draft_deg` 静默空操作（真机建模杯子时暴露）**

- `FeatureExtrusion3` 的第 8 个参数 `Dchk1`（"draft outward" 开关）原先恒传 `False`，
  SW 只在它为 True 时才应用 `DraftAngle1`——于是 `draft_deg` 传什么都等于没传。
  真机对照实测：八棱柱 R30 拉伸 90mm，带 6.34° draft 与不带 draft 的体积完全相同
  （都是 407293.5），三个独立文档几何一模一样
- `_extrusion_args` / `_cut_args` 改为 `dchk1 = draft_deg != 0.0`。修复后正角度
  （远离草图方向收窄）与负角度（远离草图方向放宽，即"上宽下窄"）都真正生效：
  R30 拉伸 90mm，-6.34° 体积 274019.5（xz±32.84），-12.7° 体积 343662.2（xz±39.82）
- 杯子建模（杯身上宽下窄八棱锥台 + 同心同角拔模内腔）借此落地：杯口外接圆 R40、
  底 R30、径向壁厚 4.33mm 全程均匀、底板 4mm；把手为 right 面半圆环（外 R25 内 R15）
  沿 x 拉伸 40mm 穿过杯身侧面

**`reverse` 仍是空操作 + `Dang1` 单位错（2026-12-08 建正八面体时暴露）**

0.3.0 那次只修了 `Dchk1`，`reverse` 与拔模角单位这两个坑还在，且都只在"需要真方向/真角度"
时才现形——建八面体正好两个都要：

- `FeatureExtrusion3` 的方向参数是 **`Dir`（第 3 位）**，不是 `Flip`（第 2 位）。单变量消融
  （front 菱形截面 d=35、blind 35mm）：`Flip=F` 与 `Flip=T` 的体积、z 范围**完全相同**
  （85750 mm³、[0,35]）；把 `Dir` 换 True 才变成 [-35,0]。`_extrusion_args` / `_cut_args`
  里 `reverse` 一直填在 `Flip` 位上，所以 0.1.0 起 `reverse` 传什么都没用
- `Dang1` 要**弧度**。原先直接把 `draft_deg` 传进去，45° 被当成 45 弧度。同一消融里
  45° 拔模得到 V=20211.47、z 到 24.75（正好在内切半径收成尖顶）——看着"生效了"，
  其实是错锥，正是这种"错得很像对的"最容易过关
- 两处都改为 `math.radians(draft_deg)` 与 `single, False, reverse`。回归（公开 API `sw.extrude`）：
  `reverse=False` → z[0,35]；`reverse=True` → z[-35,0]（体积同为 85750）；
  `draft=0` → 85750，`draft=10` → 66144.42（拔模真收窄了）

**正八面体作为这套参数的端到端验收**

d=35 的正八面体用"front 菱形草图 + mid_plane 拉伸 2d + 拔模 atan(1/√2)=35.264390°"一次成型：

| 量 | 实测 | 理论 | 偏差 |
|---|---|---|---|
| 体积 | 57166.6667 mm³ | (4/3)d³ = 57166.6667 | -0.00000% |
| 表面积 | 8487.0490 mm² | 2√3·a²（a=d√2=49.4975） | -0.00000% |
| bbox | [-35,-35,-35] → [35,35,35] | 各向 ±d | 命中 |

存盘 62677 bytes，`C:\Temp\internal\tests\samples\octa\octahedron.SLDPRT`。**关掉内存文档后从磁盘
`OpenDoc6` 重开，体积/表面积/bbox 三项仍是上表数值**——几何在文件里，不只在内存。

### 2026-12-08 定论：历史"关空件后真件消失"是连错 pid，不是 `CloseDoc` 连坐

受控消融：双实例（8052/1968）下同进程 `GetActiveObject('SldWorks.Application')` 永远绑最近启动的实例——新起 pid=26628 后 `connect()` 仍返回旧实例 pid=1968 的文档集；在正确 pid 下关一个 v==0 空件后其它真件仍 `same_document=True`、文档数仅 4→3，只少目标空件。`sw_com.py` 顶部注释第 11 条已据此改写：旧"CloseDoc 连坐同进程其它文档"为误判，第 12 条给出多实例 pid 切换判据。脚本开头必须打印 pid 与 ROT 全部 `SolidWorks_PID_*`，拿到"文档数 0"先怀疑连错实例而非文档丢失。

### 决策记录：为什么一开始写成"清脏标记后丢弃"
最初的实现是 `SetSaveFlag()` 清脏标记 → `CloseDoc`，理由是"不弹框、能腾内存"。
它确实做到了这两点（实测在空壳与实体件上都不弹框，单次 292 ~ 356 ms），
但代价是把没存的活静默丢掉，而且守卫回收会把刚 build 完、还没落盘的实体件直接关掉。
用户一句「肯定要自动保存的。保存了再关。人的建模思路也是这样的」把这层点破了。
教训记在 `lessons/2026-12-07-文档生命周期闭环.md`：**"清干净再关"和"存好再关"是两回事**，
只解决前者，等于把丢数据的风险藏起来了。

### 验证

- 离线：3 个 py `py_compile`、5 个 js `node --check` 全过；
  连续新建拦截单测（默认上限 2、`maxNewDocs` 覆盖、非法值退回默认）、open/save 复位语义
- 生命周期闭环（`trash/lifecycle.jsonl`，七步）：
  `new` → `build`（front 矩形 40×30，extrude 10，不传 sketch）→ 体积
  **11999.999999999998 mm³**、表面积 **3799.9999999999995 mm²**、bbox
  `[-20,-15,0] → [20,15,10]` → `save`（67846 bytes）→ 标题变 `lifecycle-test.SLDPRT`
  且归属键迁移成功 → `close {"all":true}` 关掉它 → **内存 3102 → 2867 MB，回收 235 MB** →
  `status` 确认 docCount 2、mine 0
- 先存后关三态（`trash/closetest.jsonl`，9 条请求走真实 op 派发）：
  - **已命名 + dirty**：`save_in_place` 前 dirty=True、90366 B → 后 dirty=False、mtime 变；
    随后 `close` 返回 `saved:true` / 原路径，内存 2654 → 2492 MB（回收 162 MB）
  - **未命名 + dirty**：`close {outDir}` → 落盘 `零件8-20261207-033347.SLDPRT`
    （**68353 B**），`saved:true`，回收 51 MB
  - **`save:false`**：`saved:false`，out 目录**文件数不增**（1 → 1），回收 143 MB
- 守卫回收（`trash/reclaimtest.jsonl`）：连建两个实体件后第 3 次 `new` 被拒
  `DOC_BUDGET_REPEAT_NEW`，日志 `守卫回收（连续新建超限）：关掉了 零件10-…, 零件11-…；先存了 2 个`，
  两个文件落在 `reclaimed/`（67951 B / 67305 B），SW 里只剩用户自己的 零件1
- 负向：归属簿为空的新进程里 `close` 不带参数返回"没有需要关的文档"，
  未触碰 `mine:false` 的两个文档——归属闸生效
- 跨越进程的负向：另起 Python 进程去关上一个进程建的文档，必然 `NOT_MINE`。
  归属簿是进程内内存态，这是刻意的安全边界，不是 bug
- 真机工具链：`sw_forge_new` → `sw_forge_build`（9584 ms，体积核对一致）→ 落盘后关闭，
  文件 68063 B，`saved:true`

### 同日追加：`view` 改成"四视角看板"（未验收，仍在 0.3.0 名下）

起因：选择层和特征工具还没落地，图和体积是目前唯一能判断"做对了没"的证据，而原来的
`view` 只出一张 **BMP**、视角取决于用户屏幕当时停在哪。客户端视觉链（`vision_describe`）
只吃 png/jpeg/webp/gif，BMP 直接被拒——这就是"看图看不了"的根因。

**新模块 `py/shot.py`（不进 `OPS` 表，`shot` 不是 `ops_*` 前缀）**
视角表 → `ShowNamedView2` → `SaveBMP` 抓图 → 量轮廓、贴边就退档 → 按轮廓裁背景、
等比摆进格子 → 拼一张四格看板（标题 + 每格视角名 + 底部体积/表面积/包围盒）。
`view` op 只剩薄封装，并在最前面加了 `SW_BUSY` 守卫。

**三个真机坑（都在这台机器上实测，别再踩）**

1. `ShowNamedView2` 的 Name 必须给 `"*Top"` / `"*Isometric"` 这种官方名字；只传 `ViewId`、
   名字留空时视角"差一步"，俯视图里还留着一点透视。
2. `ViewZoomtofit2` **不可靠**：返回成功，`Scale2` 几乎不动（1.5433 → 1.5656），模型照样
   溢出画面右侧和底部。同理"量 fill → 折算 `Scale2`"的闭路也收敛不了：front 视角
   `Scale2=1.0` 时 fill=0.417，把 `Scale2` 调到 0.8/0.6/0.45/0.33 后**完全量不到轮廓**。
3. `ViewZoomout`/`ViewZoomin` 是有效的（6 次 Zoomout 把 `Scale2` 从 1.0 压到 0.335，
   每档≈0.833），但 `ShowNamedView2` 会把 `Scale2` 复位成 1.0，所以顺序必须"先切视角、再取景"。

**于是取景改走"两张图相减"**：同一视角先拍一张有零件的，再把实体 `HideBody`
藏起来拍一张纯背景的，两张相减剩下的就是零件——背景渐变、白面白底、落影全部
自动抵消（实测背景区差值 ≤6，实体区 P98=52、P99=66，阈值取 18 稳得很）。
量到的轮廓既能判"占画面多少"，也能直接裁。取景的调节只有两个动作：
占比超出 [0.40, 0.72] 就按"一档 = 视野 1.2 倍"算该缩几拍，轮廓贴到画面边缘
就退一档重来（最多四轮）；最后按轮廓裁掉背景、等比缩进格子居中摆放。

顺带记两条没用的路，别再试：
- `ISwScene.FloorShadows`（`GetActiveConfiguration → GetScene`）**关得掉、
  但画面不变**——实测开关前后 SaveBMP 的 md5 一模一样，所以落影只能靠裁剪躲，
  不能靠关掉。
- "按行取背景色再逐点比较"也不成立：SW 背景是**球面渐变**，同一行左右两端
  和中间差 30 以上，这种判据会把半张图当成零件。

**同时改的 Node 侧**：`sw_forge_view` 扩 `views/width/cols/annotate`，默认落
`C:\Temp\internal\work\shots\look-<stamp>.png`，`mediaType` 从 `image/bmp` 改成 png/jpeg，
返回文本追加一行"要文字结论再调 `vision_describe(paths:[...])`"；GUIDE 增 3 行。

**已验证（Python 层，真机 SW 2024 SP0.1）**

- 纯 PIL 单测：`parse_views` 中文别名/去重/未知视角报 `BAD_REQUEST`；`_compose` 中文不裁头切脚
- 板件（120×80×10 拉伸 + Ø10 通孔切除）四视角：体积 **95214.6 mm³**、表面积 **23357 mm²**、
  bbox **120×10×80**，与手算一致；出图 **7.4 s**、1400×1216
- 圆柱（Ø40×60 拉伸）六视角 3 列：体积 **75398.2 mm³**（= π·20²·60），bbox **40×60×40**；
  出图 **19.3 s**、1600×945（每视角多拍一张纯背景，慢在这一步）
- 两张样图逐格看过：零件完整、居中、无落影干扰、无透视残留；四格/六格的抬头
  另起一条，不再压在零件上

**未验证**：`sw_forge_view`（Node → Python → 拼图 → 附件）还没在 真实会话里跑过；
已装副本尚未同步本轮代码。这两步要等重启客户端 后由实机会话确认。

### 同日追加：录制（流水账 + 回放，未验收，仍在 0.3.0 名下）

起因：用户要"把插件工作时的每一步都记录下来，从新建第一个零件开始，到完成建模后保存退出"。
判据不止一条，所以录制不是"打点给别人看"，而是**自带读法**：事后得能回答
"这一轮建了几个件、几步、体积多少、存哪了、关了没"，也得出事时回放到具体那一步。

**录制钉在 op 派发点，不挂在某个工具上（`py/recorder.py` + `py/ops_log.py`）**

- `forge_server.main()` 起进程时开一个 run，头一行 `session`（版本 / Python / op 数 / pid / cwd）
- 主循环在 `record_event(op, args, reply, started)` 处无条件记一条 —— agent 忘了"开录"也照样有账，
  因为根本没有"开录"这个动作。关掉只有一条路：env `SW_FORGE_LOG=0`
- 回放两个 op：`journal`（`run` 子串 / `tail` / `since` / `only`）与 `journal_mark`（人工标记）
- `journal` 的回包同时带 `summary.segments`：每段从 `new`/`open` 起，到 `close` 或 run 结束，
  含 ops / steps / errors / saved / closed / volume / memFirst→memLast

**三条口径（都是踩过才知道的）**

1. **`build` 必须展开**：它一个 op 里藏了 N 个草图/拉伸，模型"做了几步"是按 step 算的。
   展开成 1 条 op + N 条 step，step 上带 SW 回读的特征名（`草图1` / `凸台-拉伸1`），
   来源是 `sw_com.build()` 返回的 `created[]`（按 `step` 序号对上）
2. **被拦下的请求也要留痕**：`record_event` 放在守卫之后、回包已成形之后，
   所以 `DOC_BUDGET_REPEAT_NEW` / `SW_BUSY` 这类失败同样占一行（`ok:false` + `code` + `msg`）。
   "为什么被拦"本身就是复盘材料，只记成功的账等于把事故现场也一起删了
3. **`journal` 记自己会变成"我读了 40 次"**：读流水账的两个 op 不写自己的 op 行；
   `journal_mark` 的正文由 `record_mark` 写成 `mark` 行（带当时的文档快照），不重复记 op 行

**其它落地细节**

- 文件 `run-<YYYYmmdd-HHMMSS>-<pid>.jsonl`，目录 `$SW_FORGE_LOG_DIR`（默认 `C:\Temp\internal\work\logs`）；
  单文件超 6 MB 换 `-b<n>` 续记，`seq` 延续不重置
- 入参裁剪：`entities` / `points` / `contour` 等大数组只留 `{n, kinds}`；字符串截 120，
  但 `path` / `saveAs` / `doc` 这类路径键放宽到 300（截了就没法复现）
- `mem`（SW 进程内存）只在里程碑 op（`new/open/save/close/build/inspect/export/view`）上读：
  它是跨进程查询，每个 op 都读会把 1 ms 的 op 拖成 20 ms
- `doc` 快照是每条 op 后现读的（title / path / dirty / solids）；**`close` 成功时只记
  `{open: N}`**——关完那一刻 `ActiveDoc` 可能还指着刚关掉的那个，记标题会张冠李戴
- 所有录制异常一律吞掉并写 stderr：记录坏了不该把正事搞挂

**Node 侧**：`sw_forge_log`（`view=timeline|summary`、`tail/since/only/run`）与
`sw_forge_log_mark`；时间线的 op 行是 `#seq 时间 op 耗时 结果`，build 的 step 缩进成
`└ 1. 草图 front 1 个图元（rectangle） → 草图1`；汇总按段列"几步 / 体积 / 存 / 关没关 / 内存"。
GUIDE 增 1 行（"每步都自动有流水账，不用手动开录"）。

**已验证（Python 层 + Node 渲染，真机 SW 2024 SP0.1，跑三轮）**

- 端到端 17 行一份账：`new`(1.8 s) → `build`(6.9 s) → `mark` → `inspect` → 失败一步 → `view`(4.2 s)
  → `save`(452 ms) → 被拒的 `new` → `close`，每行都对得上
- `build` 成功那步：体积 **48000.0 mm³**、bbox **60×40×20**、特征 `草图1` / `凸台-拉伸1`，
  与 60×40×20 手算一致；step 展开 2 行，特征名与 SW 特征树一致
- 故意失败（圆草图 + `depth:-30`）：op 行 `ok:true` + `回滚 草图2`，step 2 行
  `feature:"" ok:false`——**原子回滚下"整体成功、单步没落地"能被分开看见**
- 守卫拦截（第 3 次连续 `new`）：`DOC_BUDGET_REPEAT_NEW` 与自动回收（关掉 `零件39`）
  两件事都在账上；同一次被拒的请求 `ok:false` 有 `code`/`msg`
- `close all:true save:false`：`res.closed=["零件40"]`、`doc.{open:2}`，标题对、剩下的数对
- `journal_mark` 回包带真实 `seq`（#6）与 run id；`journal only=build` 只回 build 相关行

**修掉的三个自伤 bug（都是这轮真机暴露的）**

1. `ensure_run()` 把"文件还没被创建"当成"超限换文件"，刚出生的 run 直接带上 `-b17843` 后缀
2. `close` 的 `res.closed` 原本整段塞了 ops 的字典列表，Node 渲染会变 `[object Object]`；
   现在取标题列表 + `savedPath`
3. 汇总把 `status` 也当段头，于是冒出"体积 0 mm³、仍开着"的假件；段头改认 `new`/`open`，
   没有它们时由 `build/save/close/export/mesh_import/view` 起段

**未验证**：`sw_forge_log` / `sw_forge_log_mark` 只在 Python 层与 Node 渲染函数上跑过
（`makeLogTools` 用假 `call` 喂真 JSONL），**没进 真实会话**；6 MB 换文件的分支没实测；
已装副本尚未同步本轮代码。

---

## [0.2.0] - 2026-12-06

文档预算守卫（"数零件"）+ 只读清点工具。起因是实机上 agent 循环里反复调 `new`，
SolidWorks 里堆出一排"零件 1、零件 2……"空壳（实测 9 → 41），而 `open` 装配又连带
载入全部子件（OpenDoc6 的正常语义）。守卫拦在 op 派发之前，人用 `sw_gate_census` 看现状。

### 新增

**工具（9 个）**

| 工具 | 干什么 |
| --- | --- |
| `sw_gate_census` | 只读清点：文档总数、未保存空壳清单、有实体未保存、按类型分布、最近一次 op 耗时。不出判定、不阻断 |

**守卫（`new` / `open` 派发前无条件执行）**

- 三个口径：`total`（全部文档数）、`blanks`（未保存且零实体的空壳）、`unsaved`（有实体未保存）
- 判定两档，不做"警告放行"：`blanks ≥ 3` → `DOC_BUDGET_BLANK`；`total ≥ 25` → `DOC_BUDGET_TOTAL`。
  拒绝时返回结构化错误：当前实际数、上限、怎么办（先 build/save 或关文档；`force=true` 单次豁免）
- 阈值走环境变量：`SW_FORGE_DOC_BUDGET`（默认 25）、`SW_FORGE_BLANK_BUDGET`（默认 3）
- 只拦截 `new` / `open`：其余 op 都不增加文档数

**参数**

- `sw_forge_new` / `sw_forge_open` 增加 `force`（跳过守卫，单次豁免）
- `sw_forge_open` 增加 `lightweight`（`swOpenDocOptions_LoadLightweight`=32，装配子件轻化载入，不占独立窗口；默认关）

### 修复

- 守卫的 `SwError` 曾在主循环 try 块之外：拒绝时直接把进程炸穿（真机首测逮到，
  违反"拒绝时不抛裸异常"）。已挪进 try，转成结构化错误回包
- `sw_com.py` 矩形草图改四条 `CreateLine` 画：原 `CreateCornerRectangle` 在 top/right
  面静默失败（草图退出后特征树里没新草图），且投影坐标退化会让对边重合、拉不出体
- `ops_doc.py` 的 `open`：OpenDoc6 对已打开的文档只返回不激活，活动文档留在原地时，
  后续 `build`/`export` 会静默打到别的文档上且无报错。现打开后显式 `ActivateDoc3`，
  返回加 `activated: true`（标题+路径比对同文档，wrapper 身份不可靠）
- `sw_com.py` 的 `build`：每步进 SW 前往 stderr 打 `step i: op sketch`——草图步骤
  偶发阻塞（未复现），真卡住时从日志最后一格就知道是哪一步

### 验证

- 离线单测 21 项全过（假 SW 对象）：三口径计数、空壳/总数两档拒绝、`force` 豁免、
  环境变量阈值（含非法值退回默认）、`census` op 带 lastOp
- 真机（SW 2024 实跑，39 个打开文档/31 个空壳）：`census` 只读清点返回真实数据；
  `new` 被拒 `DOC_BUDGET_BLANK`、`open` 被拒 `DOC_BUDGET_TOTAL`，均结构化回包、
  不出弹窗、被拒后进程仍响应下一条请求
- "连续 `new` 十次总数不超过 2" / "连续 `open` 三十个第 26 个被拒"两条完整验收
  需要干净会话——真机当时正开着 39 个文档（守卫按设计拒绝一切 new/open），
  留到用户清完会话再跑
- 全量验收（Python 层直连，L0→L5 五级）：22 个 op 通过——core 8/8（新建闭环
  60×40×8 板体积 19200 mm³ 回读自洽、STEP/BMP 生成）、surface 6/6（回转需
  中心线、放样轮廓用圆）、param 5/5（`param_equation` 语法待对齐）；mesh 2 过
  + 1 部分（`mesh_import` 导入 0 体属 SW2024 正常行为）+ 1 封存（`mesh_to_surface`
  限定 SW2022 及以下）。无超时无弹窗

### 已知限制

- 草图步骤偶发阻塞（真机验收 L3 单次 30s 超时，同序列前几轮正常，未复现）。
  不加重试——重试只会把问题埋得更深；`build` 的 stderr step 日志是定位手段
- `param_equation` 的 `Add2` 拒绝方程式语法（带引号/不带引号均被拒），待对齐
  SW 方程式语法后重测
- 截图路径仍写死 `C:\Temp\internal\work\shots\`，后续改成配置项

### 决策记录

**2026-12-06 为什么守卫放在派发之前、无条件执行。**
gate 原本定位是"出判定"（干涉/几何/属性），但循环中的 agent 不会主动调检查工具——
它正卡在某个环节重试，眼里只有"下一步该调什么"。做成待调用的 `sw_gate_census` 等于没有防护，
所以守卫必须放在 op 派发之前。

**2026-12-06 为什么只拒绝、不自动回收空壳。**
空壳的 `GetSaveFlag` 是 True，`NewDocument` 之后 SW 就标记成已修改；这种状态下调
`CloseDoc` 会弹"是否保存"，Python 进程直接挂住，比不回收更糟。安全回收需要先关
`swUserPreferenceToggle_e.swDoNotPromptSaveDoc` 再恢复——本机能否用、关掉后会不会
静默丢弃用户手工开的未保存文档，都还没验。验证通过之前，宁可返回明确错误。

> **2026-12-07 更正：这条理由的两半都是错的。**
> ①空壳的 `GetSaveFlag` 实测是 **False**（有实体未保存 / 已保存后又改才是 True）；
> ②`swDoNotPromptSaveDoc` 在本机 SW2024 **根本不存在**，`swUserPreferenceToggle_e`(771) +
> `IntegerValue_e`(611) + `DoubleValue_e`(217) 逐项扫过，四个 tlb 里搜 DoNotPrompt / NoPrompt
> 只命中三项无关项。真正可行的是 `SetSaveFlag()` 清脏标记后 `sw.CloseDoc(现读标题)`——
> 空壳与实体件都不弹框，单次 292~356 ms。0.3.0 已按这条路实现 `sw_forge_close` +
> `_reclaim()`。当时的顾虑没验就写成了设计前提，用了两个版本，记在这里作教训。

**2026-12-06 为什么 `open` 的守卫按"打开前总数 + 1"估算。**
不按装配子件数估算——那不可控，一个装配就能吃掉十几个配额。轻量化由调用方显式
传 `lightweight` 决定，不替它做主。

## [0.1.1] - 2026-12-06

SW2024 实机联调：本包 8 个工具各跑一轮，修了四类问题。

### 修复

- `sw_com.py`：模型空间下算出的草图点没投影到草图局部 2D，实体与 Cut 会落在错位置
- `ops_doc.py`：`OpenDoc6` 漏传 `Configuration`，打开多配置文档时取到错误配置
- `forge_server.py`：保存到当前文档时先移除文档，触发 `WinError 32`（文件被占用）
- `document.js`：`sw_forge_save` 增加 `overwrite` 参数

## [0.1.0] - 2026-12-06

> **修订（同日）：拆包。**
> 这个包从"一个包干所有事"退成系列里的核心包，独占 Python 通道；
> 另外三个功能包（`sw-forge-surface` / `-mesh` / `-param`）各带 4~6 个工具，
> 通过本包发 op，不自起进程。**八个工具没变，变的是包的边界和通道归属。**

第一个可用版本。**功能做减法**：只做最基础、缺了就干不了活的那八样。曲面、放样、扫描、加厚全部推后。

### 新增

**工具（8 个）**

| 工具 | 干什么 |
| --- | --- |
| `sw_forge_status` | 查桥、查 SW、查当前文档 |
| `sw_forge_new` | 新建零件/装配/工程图 |
| `sw_forge_open` | 打开已有文件（默认只读） |
| `sw_forge_build` | 草图 + 拉伸 + 切除，一次多步 |
| `sw_forge_inspect` | 体积、面积、重心、包围盒、特征树 |
| `sw_forge_save` | 原地保存或另存 |
| `sw_forge_export` | STL / STEP / PDF 导出 |
| `sw_forge_view` | 截图（SaveBMP，无需可见窗口） |

**架构**

- `lib/registry.js`：工具注册表。取代旧版 755→1210 行的 `call_tool` if/elif 链，每个工具自己 `defineTool()` 声明，`index.js` 只遍历。重名在启动时就炸。
- `lib/bridge-singleton.js`：桥的单例，挂在 `globalThis[Symbol.for('sw-forge.bridge')]` 上。功能包不 import 本包代码，认这三个 Symbol 就行——即使两个包被装成两份 node_modules，拿到的仍是同一个桥。同时负责收集各包登记的 `py/` 目录。
- `lib/bridge.js`：Node ↔ Python 一行 JSON 通道。带超时、取消、进程退出清理，Python 的 stdout 被污染时记警告而不是崩。启动时现取一次 `opPathProvider()` 的结果塞进 `SW_FORGE_OP_PATH`——做成回调是因为功能包可能在核心包之后才 apply。
- `py/forge_server.py`：主循环 + op 自动发现。扫自己目录和 `SW_FORGE_OP_PATH` 里的每个 `ops_*.py`，合并 `OPS` 字典。一个包加载失败只记 stderr，不拖垮整个桥。
- `py/ops_doc.py`：八个 op 的实现，统一错误口径（`CODE：一句话`）。
- `py/sw_com.py`：经过实机验证的 COM 层，943 行，含连线、模板、草图、拉伸、质量属性、特征树等已验证函数。不重写，因为那些坑已经踩平了。

**API 地基（不是工具，是目录）**

SW 2024 的 COM 面是 **1012 个接口、16,319 个方法**（只算接口上声明的方法，不含继承）。
这个量级不可能、也不该全包成工具——绝大多数是查询和设置，包成工具只会把上下文撑爆。
0.1.0 先把这层摸清登记，工具按需从里面挑：

| 产物 | 体量 | 用途 |
| --- | --- | --- |
| `scripts/dump-sw-api.ps1` | — | 反射 `api\redist` 下的 interop DLL，重跑即刷新，只读不连 SW |
| `docs/api-index.json` | 1.4 MB | 1012 个接口的每个方法：名字、返回值、完整参数签名。机读，写工具前查参数不用猜 |
| `docs/SW2024-API-MAP.md` | 142 KB | 人读版：命名规律、能力分域索引、曲面专节、11 个核心接口的几何方法全签名 |

`SW2024-API-MAP.md` 里几个能直接用的事实：

- 有 **27 组**接口是多世代的（`IBody`/`IBody2`、`IModelDoc`/`IModelDoc2`……），新代码一律取最高号。
- `FeatureData` 类接口 **342 个**，是"参数口袋"不是特征——曲面工具将来全靠 `GetDefinition`/`ModifyDefinition` 两步式。
- 曲面相关方法 **473 个**，散在 **65 个**接口，主体在 `IFeatureManager`（47）、`IModeler`（45）、`IBody2`（41）、`IModelDoc2`（38）。0.2.0 就从这 473 个里挑。

**默认值上的取舍**

- 打开文件默认只读。要改模型必须显式 `readOnly: false`。
- 导出目标已存在时默认拒绝覆盖。
- 建模中途失败默认回滚（`atomic: true`），零件回到调用前的状态。
- 新建的文档没有路径时，保存会明确报错，而不是静默失败。

### 验证

- 6 个 JS 文件 `node --check` 全过。
- Python 单进程往返：`status` 返回 `{"bridge":"ok","python":"3.12.10","notes":"pywin32 可用"}`。
- Node 起 Python 端到端：通过。
- 八个 op 中 `build` / `inspect` / `save` / `export` / `view` **未在真机 SolidWorks 上跑过**——本轮 SW 未启动。下一步就是逐项实机验。
- API 全量导出在 pwsh 7.6.4 上跑通：1012 接口 / 16,319 方法 / 1.4 MB JSON，`ConvertFrom-Json` 回读校验一致。
- 拆包后重跑冒烟：核心包单独起 → 8 个 op；带上三个功能包的 `py/` 目录 → **23 个 op 全被自动发现**（8 + 6 + 4 + 5），Python 3.12.10。
- 全部 24 个 JS 文件 `node --check` 通过，6 个 Python 文件 `py_compile` 通过。

### 已知问题

- `dump-sw-api.ps1` 带中文，仅在 pwsh 7 上能直接跑。用 `powershell.exe`（5.1）跑会因 UTF-8 无 BOM 被按 GBK 解码，报一堆 `Unexpected token`。要么用 pwsh，要么给文件加 BOM。

- 只实现 `sketch / extrude / cut` 三种步骤。圆角、倒角、抽壳、阵列由 feature 包负责，不重复造。
- 曲面能力为零。`surface.js` 的接口草稿在 `trash/surface-0.2.0-待续.js`。
- `sw_forge_view` 依赖 `ctx.attachments` 才能把图送进对话；没有该服务时只返回本地路径。
- 截图默认落 `C:\Temp\internal\work\shots\`，这个路径写死在 `lib/tools/inspect.js`，后续应改成配置项。

---

## [0.4.0] - 计划中

> 原 0.2.0 规划中；守卫与清点工具占了 0.2.0，关文档那块占了 0.3.0，本节顺延。

主题：选择层 + 实体特征（详见 `assets/plans/sw-forge-feature-0.3.0-设计草稿.md`，
文件名里的版本号是写作当时的编号，内容对应本版本）。

- `sw_forge_measure`（点/面/边距离、夹角、圆弧半径、间隙）与 `sw_forge_close` 在 core 收口
- 新包 `sw-forge-feature`：`sw_feat_pick` / `fillet` / `chamfer` / `shell` / `pattern` /
  `hole` / `edit`，实现选择层（`SelectByRay` 打边、`find_face` 按法向+最近点选面）
- 特征树编辑与参数回读（和 param 包划清：结构性编辑归本包，数值读写归 param）
- 截图路径从写死改成配置项

曲面、网格、参数各自在独立包里走版本号，不占本包的版本。

---

## 决策记录

**2026-12-06 为什么 0.1.0 不做曲面。**
起因是「先有个能跑的东西」。曲面 API 多、参数杂、失败模式难判，一上手就做曲面，等于在没验证过链路的情况下堆复杂度。先把八样基础功能做实，链路稳了再往上加。

**2026-12-06 为什么复用 `sw_com.py` 而不是重写。**
那份代码里有 34 条实机校准记录（`Save2` 而非 `Save3`、`HoleWizard5` 要选草图点、圆周阵列 `Spacing` 是弧度、审批超时压到 45 秒对齐客户端的 60 秒上限……）。重写等于把这些坑再踩一遍，没有任何收益。

**2026-12-06 为什么用注册表而不是继续 if/elif。**
旧版 21 个工具已经铺了 455 行 if/elif。按 0.2.0、0.3.0 的规划还会加十来个，不改结构必然打架。

**2026-12-06 为什么工具名前缀是 `sw_forge_` 而不是 `sw_`。**
工具统一使用 `sw_forge_*` 前缀，避免与其他插件或旧入口撞名，也一眼能看出归属。

**2026-12-06 为什么拆成四个包。**
三条约束：单个包的工具在 4~8 个时模型调用最稳，超过 12 个开始选错；工具该按"接口簇 + 失败模式"分组，曲面那 473 个方法走 `FeatureData` 两步式，和拉伸切除完全不同；装配能力由核心装配模块承接，不再单开包。所以四包：core（文档与 IO）、surface、mesh、param，预留第五个 assembly 位。

**2026-12-06 为什么通道只由核心包起，而不是每个包自带进程。**
SolidWorks 单实例，而"当前选中了什么面、什么边"是**全局状态**。各包各起一个 Python 进程，一个包刚选好的面会被另一个包的选择覆盖——圆角加到错的边上，而且返回值看不出来。所以核心包独占进程，功能包只发 op 名。桥的单例用 `Symbol.for` 挂 `globalThis`，功能包不需要 import 核心包代码，复制两份也能共享。
