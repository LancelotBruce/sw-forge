# 包与工具计数（开发用）

> 本文件由开发者维护，记录各能力包的工具数量、只有 op 清单与支持等级；对外介绍请看根 README.md。
> 计数由 `python scripts/contract.py --check` 校验，`--sync` 可自动改对。

| 包 | 域 | 前缀 | 工具 |
| --- | --- | --- | --- |
| sw-forge | 核心：文档、建模、检查、装配、材料、参考图与开发闸 | `sw_forge_` / `sw_gate_` / `sw_doc_` | 45 |
| sw-forge-feature | 圆角、倒角、抽壳、拔模、阵列、孔、螺纹 | `sw_feat_` | 24 |
| sw-forge-surface | 曲面 | `sw_surf_` | 8 |
| sw-forge-mesh | STL/多格式网格导入、转换与比对 | `sw_mesh_` | 10 |
| sw-forge-param | 尺寸、配置、方程式 | `sw_param_` | 5 |
| sw-forge-drawing | 工程图、明细表、国标查表 | `sw_dwg_` / `sw_gb_` | 18 |
| sw-forge-sheetmetal | 钣金（基体法兰、褶边、展平） | `sw_forge_sheet_metal` | 1 |
| sw-forge-analysis | DFM 工艺自检与分析校验 | `sw_forge_dfm_` | 3 |

共 **114 个注册工具 / 桥 137 个 op**（口径按 2026-12-22 代码实读 + 桥 `/health` 的 `opCount`；草图补缺 `sketch_convert` / `sketch_offset`、`win_frame` 与压缩/解除压缩 `feat_suppress` / `feat_unsuppress`、离线队列 D6 `file_index` / `file_rename`、D5 `undo` / `redo`、G5 `delivery_audit`、S4 `verify_delivery` 已计入）。离线队列同时落地：M1 MCP 发现网关（默认 `tools/list` 3 入口：`sw_search_tools`/`sw_describe_tool`/`sw_call_tool`，`SW_FORGE_MCP_DISCOVERY=full` 回退旧 8 工具）、M6 `capabilities.py` 版本门禁（默认只放行 SW2024 major 32，未验证回 `SW_HOST_VERSION_UNVERIFIED` + `blocked:true`/`retryable:false`）、M5 `lookup_api` 文档收口；M2 计划预检 + `plan_digest` 两步提交最小版（`packages/core/py/plan_gate.py` 写 op 统一闸门：`plan:true` 预检不改模型/不保存，原样带 `plan_digest` 提交，改参报 `PLAN_DIGEST_MISMATCH`；`sw_forge_build` / MCP `sw_build` 已带字段，其余写 op 走 `/op` / `sw_op`；SW2024 SP0.1 实机验收 + golden PASS）、M3 文档目标身份绑定（`doc_guard.py` 写前核对 PID / configuration / `update_stamp`，变化报 `SW_INSTANCE_MISMATCH`，确认当前目标加 `rebind_doc:true`；`status` 回 PID/配置/更新戳；SW2024 SP0.1 实机验收 + golden PASS）、M4 COM 批量标志与写时暂停刷新（`sw_com.command_batch`：op 内 `ISldWorks.CommandInProgress=True` 合并连续 COM 刷新，写 op 暂停 `IModelView.EnableGraphicsUpdate` 并在结束恢复重绘；异常/超时强杀后的陈旧标志由下一次连接自动恢复并回读；`SW_FORGE_COM_BATCH=0` / `SW_FORGE_COM_PAUSE_GRAPHICS=0` 可关；SW2024 SP0.1 A/B：`param_set` 2.44s→1.81s（1.35×）、`inspect` 4.65s→0.52s（8.92×），golden PASS）。
23 个 op 只有 op、没注册 JS 工具：`ref_trace` / `ref_overlay`（纯图像，故意不注册，走 `sw_op`）+ `check_retention`（D8 设计约束保留检查：只读遍历特征树/装配配合/外部参考，统计有效引用计数并列出失效配合、断链参考与错误特征，12-22 加，走 `sw_op`）+ `doc_tree`（轻量特征树读取：ForgeDock 动作监控左侧真实特征树，只遍历特征链不做几何诊断，12-25 加，走 `sw_op`）+ `mesh_to_surface`（版本不适配：保留 op 入口，未注册 JS 工具）+ `win_frame`（隐藏/恢复 SW 主框架，K5，走 `sw_op`）+ `diag_tint`（诊断着色：给面/体临时上色做分面校验并登记诊断态，12-26 加，走 `sw_op`）+ `diag_clear`（扫描全部面/体清掉临时材质覆盖并回读确认 clean，12-26 加，走 `sw_op`）+ `feat_delete` / `feat_rename` / `sketch_cleanup` / `sketch_info`（特征/草图清理、改名与草图回读）+ `feat_suppress` / `feat_unsuppress`（特征/草图压缩与解除压缩，12-21 加，走 `sw_op` / `sw_feat` 的 `suppress` / `unsuppress`）+ `surf_planar` / `surf_extrude`（平面区域与曲面拉伸，12-24 加，走 `sw_op`）+ `template_reverse`（模板逆向：特征树/草图段/驱动尺寸/基准面清单，弧段含转向与过点；断链派生重建，12-25 待装转正，走 `sw_op`）+ `motion`（Motion Study 运动算例：list/create/rotary_motor/linear_motor/calculate/results/validate/play/stop/export_avi，12-21 加，走 `sw_op`）+ `combine`（实体布尔运算：add 合并 / subtract 差 / common 交，D4，12-21 加，走 `sw_op`）+ `verify_delivery`（交付证据链：比对 save/export 回执并在 `reopen:true` 时关闭重开 `.sldprt` 核对哈希/体积/bbox/特征错误，S4，12-22 加，走 `sw_op`）+ `selftest` / `health_check` / `recover`（D7 端到端自检、G3 只读诊断与安全无损恢复：清遗留 CommandInProgress / 恢复图形刷新 / 关 SW 模态错误框，12-22 加，走 `sw_op` 或 HTTP `/op`；配套 `scripts\doctor.py` 只读体检 S5）。只装 core 就能跑；功能包按需装，没装的前缀不会出现在工具列表里。

随时可复核（改完代码跑一下，文档对不上会直接告警）：`python scripts\contract.py --check`——唯一同源账本是根目录 `contract.json`（从代码扫描生成：工具→op 映射、op 摘要与所在文件、MCP 工具、只有 op 名单、支持等级），同时核对本表、下文「只有 op」句和 TOOLS.md / SKILL.md 的计数、清单覆盖与支持等级摘要；`python scripts\coverage_report.py` 输出只读覆盖度报表（支持等级分布 + 分包统计 + COM 引用文本近似，非类型库精确覆盖率）。新增 op 只改 `ops_*.py` 一处，并在 `packages/core/py/support_levels.py` 登记等级，再跑 `python scripts\contract.py --sync` 重写契约并把三份文档计数改对。旧的 `pwsh -NoProfile -File scripts\count-tools.ps1`（加 `-Json` 出机器可读结果）仍在，按代码实读 + 桥 `/ops` 现场对账。异形孔向导改动另跑 `node scripts\smoke-hole-toolbox.mjs`（工具层，不连 SW）和 `python scripts\regression_hole_wizard.py`（实机：M6/Rc3/8 真向导、等深保护、改名预检、`sketch_cleanup` 不误报孔位草图）。


<!-- support-levels:start -->
> **支持等级（自动生成，源 `packages/core/py/support_levels.py`）**：工具 stable 103 / beta 11 / experimental 0 / deprecated 0 · op stable 118 / beta 18 / experimental 1 / deprecated 0 · 合计 stable 221 / beta 29 / experimental 1 / deprecated 0；非 stable 项调用成功回包追加 `warning`（不改变 `ok`/`data` 主结构）。
> 非 stable：`blender_convert`(beta)、`cad_to_mesh`(beta)、`diag_clear`(beta)、`diag_tint`(beta)、`feat_edit`(beta)、`feat_flex`(beta)、`feat_sweep_cut`(beta)、`mesh_components`(beta)、`mesh_convert`(beta)、`mesh_shape_compare`(beta)、`mesh_slice`(beta)、`mesh_to_surface`(experimental)、`mesh_views`(beta)、`motion`(beta)、`ref_overlay`(beta)、`ref_trace`(beta)、`reference_check`(beta)、`sw_blender_convert`(beta)、`sw_cad_to_mesh`(beta)、`sw_feat_edit_feature`(beta)、`sw_feat_flex`(beta)、`sw_feat_sweep_cut`(beta)、`sw_mesh_components`(beta)、`sw_mesh_convert`(beta)、`sw_mesh_shape_compare`(beta)、`sw_mesh_slice`(beta)、`sw_mesh_views`(beta)、`sw_reference_check`(beta)、`template_reverse`(beta)、`win_frame`(beta)。
<!-- support-levels:end -->
