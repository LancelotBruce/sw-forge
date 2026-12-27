---
name: sw-forge
description: 通过本地 MCP 连接器或本地 HTTP 桥驱动 SolidWorks 2025（建模、草图（含转换实体引用/等距）、特征、倒角、圆角、滚花、阵列、镜像、特征树核验、曲面、钣金、参数化、工程图、装配与配合、BOM、干涉、DFM、STL/STEP/IGES/Parasolid/ACIS/PDF/DXF·DWG/eDrawings/图片/原生副本导出、批量与多配置导出、轻量 Pack&Go、四视图看板、参考图对比）。用户要求实际用 SolidWorks 建模/出图/修改模型/检查模型，或查看 SW 当前文档状态时使用。首选 MCP 的 sw_* 工具；连接器没装才走 HTTP 桥。不含 DSH 插件安装与 SW 软件安装破解。
---

# sw-forge（豆包侧使用手册）

> 建模规范（条 1–13）见下文，本文件同时讲工具怎么用。
> 主文件只保留硬约束、工作流、路由与 op 索引；完整参数、失败回滚和坑位按需读 `references/`。
> 目录：`SW_FORGE_HOME` = 仓库 sw-forge 目录；`SW_FORGE_WORK` = 数据目录（默认 `%LOCALAPPDATA%\sw-forge`）；两者可写配置文件 `%APPDATA%\sw-forge\config.json`。
> 日志边界：实时监控/告警由 ForgeDock 客户端负责；Agent 不持续轮询，只在失败或需历史证据时按需查一次（`health_check` / `journal` / `GET /log?n=50`）。

<!-- support-levels:start -->
> **支持等级（自动生成，源 `packages/core/py/support_levels.py`）**：工具 stable 90 / beta 13 / experimental 0 / deprecated 0 · op stable 120 / beta 21 / experimental 1 / deprecated 0 · 合计 stable 210 / beta 34 / experimental 1 / deprecated 0；非 stable 项调用成功回包追加 `warning`（不改变 `ok`/`data` 主结构）。
> 非 stable：`blender_convert`(beta)、`cad_to_mesh`(beta)、`diag_clear`(beta)、`diag_tint`(beta)、`feat_edit`(beta)、`feat_flex`(beta)、`feat_rib`(beta)、`feat_sweep_cut`(beta)、`import_step`(beta)、`mesh_components`(beta)、`mesh_convert`(beta)、`mesh_repair`(beta)、`mesh_shape_compare`(beta)、`mesh_slice`(beta)、`mesh_to_surface`(experimental)、`mesh_views`(beta)、`motion`(beta)、`ref_overlay`(beta)、`ref_trace`(beta)、`reference_check`(beta)、`sw_blender_convert`(beta)、`sw_cad_to_mesh`(beta)、`sw_feat_edit_feature`(beta)、`sw_feat_flex`(beta)、`sw_feat_sweep_cut`(beta)、`sw_import_step`(beta)、`sw_mesh_components`(beta)、`sw_mesh_convert`(beta)、`sw_mesh_repair`(beta)、`sw_mesh_shape_compare`(beta)、`sw_mesh_slice`(beta)、`sw_mesh_views`(beta)、`sw_reference_check`(beta)、`template_reverse`(beta)、`win_frame`(beta)。
<!-- support-levels:end -->

## 建模规范（条 1–13）

> 条文编号固定，SOP、报告、交付说明一律引用编号（如“条 8 未过”）。
> 分两层：**硬约束**是必须守住的底线（多由门禁/回读卡住）；**作业规范**用于减少返工，默认执行、可按任务裁剪（条 10–12 停手与报告仍应照做）。

### 硬约束（必须遵守）

1. **判据前置**：建模前把验收判据写入开工卡 `work\cards\<文档名>.json`（必填 `part`/`solidCount`/`features`）：目标特征树（名称+顺序+依赖）、实体数、体积理论值与容差、包围盒、关键几何；缺卡拒 `NO_WORK_CARD`，实体数不符拒 `MULTI_SOLID_VIOLATION`。
4. **特征纪律**：倒角/圆角/阵列/镜像用 `feat_chamfer`/`feat_fillet`/`feat_pattern`/`feat_mirror`，禁止用拉伸/旋转/扫描切除/放样冒充；标准孔/螺纹孔优先孔工具，简单通孔可用圆草图拉伸切除；非标准修形单独命名，不得占用“倒角/圆角”名称。**特征树尽量短**：同面、同方向、同深度、形状相近且仅位置不同的小特征合并到同一草图或一次阵列；跨面、跨深度或后续处理不同才拆开。
7. **干净基线与显式定位**：失败或放弃的尝试回滚到最近已验证保存态，不在残留中间态上叠加；按特征树结构定位对象，不靠特征/草图编号或工具回包名称。
8. **关键节点四项回读**：每个特征或每批原子 build 成功后回读特征树、实体数、体积、包围盒；任一项不符即该步失败并按条 7 回滚。回包不作最终依据，失败后须回读确认参数未被改动。
9. **单实体与交付**：要求单一实体时，每步布尔/扫描/放样后核实体数，多实体立即回滚；交付前逐条打勾判据、附特征工具声明、给四视图与特征树对照，例外写明差值/原因/可接受性；`sha256` 从 `save`/`export` 回执抄报。
13. **诊断着色仅用于校验**：特征、分面或内腔看不清时可临时给面/边/体分色辅助识读，但颜色只是诊断态，不得进入交付件。交付前清掉全部临时颜色/材质覆盖、恢复默认外观，重新抓图确认干净；带色截图只作内部对照，不得当成品图。诊断色拒拍拒交，Hole Wizard 白色孔壁等非调色板正式外观告警放行；`allow_diag_color`/`auto_clear_diag`/`verify_delivery` 门禁细则见 `references/delivery-verify.md`。

### 作业规范（默认执行，按任务裁剪）

2. **参考与尺寸**：有实物或教程先量关键比例；没有则写明“尺寸按比例自拟”及依据，不凭手感给数。
3. **特征树先规划**：先定每个特征的名称、顺序、依赖链、参数初值；名称与目标 1:1，每处顺序能说明依赖关系。
5. **基准面节制**：实体面上画草图用 `sketch_face`（`face_point_mm`+`face_normal`），能落在现有面/端面或复用已有基准面的不另建；确需悬空或特定角度平面才用 `plane`；禁止为试探、读轴向、调试批量建面，不留废面。
6. **阶段保存**：每个特征或批次完成后及时 `save`；关键几何变更、交付前必须保存。保存门禁自动跑 `audit_feature_semantics`，出现 `FEATURE_SEMANTIC_VIOLATION` 必须用对应特征工具重建，不得传 `skip_feature_audit` 绕过。
10. **停手判定**：同一处连续两次修正无效、桥或 COM 报错无法绕过、几何结果明显错误且无可用手段纠正，任一命中即终止本轮。
11. **停手动作**：不再试第三条路、不换参数硬凑、不留半成品文档；保留最近一次已验证保存态。
12. **报告必写**：零件建模结束就写（成功、勉强可用、中途终止都算），存 `$SW_FORGE_WORK\reports\关于<零件名>的经验总结报告.md`（`reports` 不存在由执行者新建，不写入用户自己的项目目录）；五段：做到了什么 / 停在哪一步 / 根因判断 / 定论性做法 / 涉及的工具与参数；中途终止须写停点和保存态路径。

## 入口

### 首选：豆包自定义连接器（MCP）

`forge_mcp.py` 默认把全部 **142 个 op** 包成 **3 个 `sw_*` 工具**（3 个发现网关入口，工具列表更短；旧 8 个入口仍可直接 `tools/call` 直呼，`SW_FORGE_MCP_DISCOVERY=full` 可回退旧 8 工具直出）。客户端托管 STDIO，不用端口、不用自启；日志 `$SW_FORGE_WORK\logs\forge_mcp.log`（按需查询）。

| 工具 | 干什么 |
|---|---|
| `sw_search_tools` | 工具发现：用中英文关键词搜索 8 个旧 MCP 工具 + 全部 op（含离线工具），回 `name`/`kind`/`package`/`risk`/`support_level`/`description` 与调用提示；`limit` 1–30、`kind=all/tool/op`、`pack=<包>`、`risk=any/read/write`（先过滤再截断；deprecated 默认隐藏，精确名可查） |
| `sw_describe_tool` | 查看某个工具或 op 的用途与参数 schema / 调用示例（旧工具名、op 名、网关名都认），附 `pack`/`risk`/`support_level`；未知名字回 `UNKNOWN_TOOL` + 候选建议 |
| `sw_call_tool` | 统一调用：`name` 给旧 MCP 工具名或任意 op 名（如 `feat_fillet` / `file_index` / `delivery_audit`），`arguments` 传参数对象；旧工具名/op 名也可直接 `tools/call` 直呼 |

旧 8 个直呼入口（默认不在 `tools/list`，但仍可直接 `tools/call`，或用 `SW_FORGE_MCP_DISCOVERY=full` 直出）：

| 工具 | 干什么 |
|---|---|
| `sw_status` | 开工第一调：SW 在不在、pid、开着哪些文档、预算余量 |
| `sw_doc` | `action=list/new/open/close/save/export/inspect`（new 只建空白零件） |
| `sw_build` | 建模主入口：`steps[]` 只认 sketch/plane/extrude/cut/revolve/loft/sweep；extrude/cut 可带 `thin`；`sweep` 可带 `twist`/`twist_angle_deg`；`atomic=true` 失败回滚；两步提交先 `plan:true` 预检拿 `plan_digest`，再原样带 `plan_digest` 提交 |
| `sw_feat` | `op=fillet/chamfer/shell/mirror/pattern/helix/hole/hole_wizard/draft/edit/project_curve/pick/split_line/sweep_cut/axis/flex/suppress/unsuppress`；其余特征走 `sw_op` |
| `sw_param` | `action=dimension/list/set/equation/config/check` |
| `sw_view` | `action=view`（看板）/ `capture`（单视角抓拍，可带 `zoom_features`）/ `section`（剖面是显示态不是特征）；`view`/`capture` 的 `args.section` 可选 true/`"auto"`/基准面名/对象（`"auto"` 取包围盒最短轴过中点自动剖切），自动开剖面→拍照→关闭剖面→恢复调用前视角/平移/缩放；`args.tint` 可选 true/`"faces"`/`"bodies"`/对象，拍前临时特征着色、拍完自动恢复原正式外观，回包 `section`/`tint` 给出 applied/restored |
| `sw_measure` | `action=props/inspect/census`；验证顺序：实体数 → 体积 → bbox → 画面 |
| `sw_op` | 兜底：任意 op 名 + 参数，142 个全覆盖；写 op 同样认 `plan`/`plan_digest` 两步提交 |

### 兜底：本地 HTTP 桥

地址 `http://127.0.0.1:<端口>`（仅回环，默认 47901；实际端口见 `$SW_FORGE_HOME\tools\sw-forge-bridge\.bridge-port`）；CLI `sw`（`%SW_FORGE_WORK%\bin\sw.cmd`，或 `sw.ps1 -Up` / `sw.ps1 -Reload`）。**别**用 `pwsh -File sw.ps1 <op>` 做连续调用（每进程多 1.5 s）。
- 长 op 的 `/op` 回包是受理包 `{"ok":true,"pending":true,"jobId":"…","data":null}` → `GET /job?jobId=…&wait=N` 取 `data.result`；先判 `pending` 再判 `ok`。
- 超时默认 900 s；长任务（`study`、装配重建）请求体加 `"timeout":1800`。进度看 `GET /health` 的 `op` 块；`progress_stalled=true` 只告警不杀。
- **超时不可盲重试**：超时回 `OPERATION_TIMEOUT`（`retryable:false`、`outcome:"UNKNOWN_OR_RUNNING"`、`requires_outcome_check:true`）；先用 `status`/`inspect` 确认模型或文件状态，不要直接换新请求重发。
- **保存前验证**：`save` 可带 `precheck:true`（或 `strict:true`）：保存前重建并检查特征错误/实体/曲面体/体积，不通过回 `SAVE_PRECHECK_FAILED` 且不写盘；默认关闭。
- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 连接器页「重新启动」；仍报清 `%TEMP%\sw_forge_mcp.lock` 的遗留 `python forge_mcp.py`。连接器页按钮不刷新是客户端怪癖。完整 PowerShell 示例与桥异常处理见 `references/com-quirks.md`。

## 铁律（硬性）

> 只列操作层硬约束与入口判读；建模判据、交付验收以「建模规范」为准。编号固定（下游引用铁律 2/8）。
1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局）。这个 SW 不只你在用：面板、宿主、别的会话也会发 `status`/`capture`，会改活动文档、也会让你排到 `BUSY`，不是桥故障。
2. **写操作一律显式带 `doc`**（代码强制）：`sketch_face`/`build`/`feat_*`/`hole_*`/`thread`/`surf_*`/`section`/`dimension`/`plane`/`axis`/`material`/`set_props`/`units`/`sheet_metal`/`assembly`/`param_*`/`combine`/`verify_delivery`/`save` 全给 `doc`（标题或路径），永不假设“活动文档是我那件”。四道闸：`DOC_REQUIRED` → `DOC_AMBIGUOUS`（给全路径）→ `USER_DOC_UNCONFIRMED`（确认同一件加 `own_user_doc:true`）→ `SW_INSTANCE_MISMATCH`（PID/configuration/update_stamp 变了——常见于独立进程 `sw_com.rollback`/`save` 改了同一件，确认当前目标无误后加 `rebind_doc:true` 重发并自动刷新绑定；不自动改连）。排查期可 `SW_FORGE_DOC_GUARD=off`。任意写 op 支持 `plan:true` 两步预检拿 `plan_digest`，同 op/同 args 去 `plan` 带 `plan_digest` 提交；改参/换序/换目标回 `PLAN_DIGEST_MISMATCH`。细则见 `references/troubleshooting.md`。
3. **建件即命名**：`new {name:"滚花螺母_v5"}` / `dev_new {name,purpose}` 当场 SaveAs 落盘——测试件落 `$SW_FORGE_WORK\tests\测试_<方向>_<NN>.SLDPRT`（`index` 可钉号），正式件 `名字_v<N>.SLDPRT` 落 `$SW_FORGE_WORK\out\`；重名回 `FILE_EXISTS`，换号。
4. **关件必须点名**：`close` 只认 `doc`；不点名且无 `all:true` → `NEED_TARGET`；白名单外参数名 → `BAD_REQUEST`。`delete:true` 只删 `$SW_FORGE_WORK\tests` 里的，别处 `NOT_TEST`。
5. **临时零件只走 `dev_*`**，不许裸 `new`。`dev_new` 过试验预算闸：`purpose` 必填（≤160 字）；每窗默认 4 件、`force:true` 须附 `why` 且每窗 2 次；开着 ≥4 件 `TEST_OPEN_PILE`、tests 遗留 ≥12 件 `TEST_PILE`；被拦按提示 `dev_gate {reset:true,note:"这一窗验什么"}`。调参扫值先量后算、同一件改参数；Python 探针用 `sw_com.scratch_part(sw)`。细则见 `references/troubleshooting.md`。
6. **参数不确定就查源码/工具 schema**：`Grep` 该 op 函数里的 `args.get("…")`（op 名 = 函数名）或 `sw_describe_tool`。`capture` 的 `out_width/out_height/hide_refs/ref_kinds`、`materials.list_all` 只认 snake_case（驼峰静默丢）；`build` 步骤键是 `op` 不是 `step`。
7. **结果判读**：回包 `{ok,data,ms}` 或 `{ok:false,code,message,ms}`；`build` 任一步失败或原子回滚时外层直接 `ok:false`（`code`/`message` 为真实失败原因，`data` 保留 `failedStep`/`created`/`rolled_back`/`rollbackCheck` 等失败报告），只有全步成功才 `ok:true`；成批成功仍需看 `data.created`/`data.rolled_back` 确认每步落树。出错先看 `code` 再 `message`，别原样重试；`FILE_LOCKED` 不可重试；`SW_NOT_RUNNING`/`CHILD_DEAD` 按 `retryable`/`retry_hint` 处理；`view` 的 `views` 只有 `iso/front/back/left/right/top/bottom/trimetric/dimetric` 9 个合法值。写 op 回包带 `data.geom`，`geom.ok:false` 去 `inspect` 复核；`save`/`export` 回执留 `sha256`，交付与四视图按条 9，复验流程见标准工作流 5。当前开工卡 `card_gate=on`，几何写 op/save 前需有开工卡。完整错误恢复、预算、开工卡见 `references/troubleshooting.md` 与 `references/delivery-verify.md`。
8. **改代码后**：改 `packages\core\py\*.py` → `POST /reload`（或 `sw.ps1 -Reload`），下一次 op 自动重建子进程。**改桥本体 `tools\sw-forge-bridge\swd.py` 不归 reload 管**，必须 `sw.ps1 -Down` 再 `-Up`。`reload` 前看 `health.op.name`：有 job 在跑会回 409，不要 force、不要连发。reload 后先跑 `pwsh -NoProfile -File scripts\golden-regression.ps1`（六条链约 25 s），PASS 再继续。新 op 往 `ops_*.py` 加 `@op` 后跑 `python scripts\contract.py --sync`（`--check` 应回 OK）。细则见 `references/com-quirks.md`。
9. **每轮任务开工/收尾各打一条 `journal_mark {note:"…"}`**。

## 识图与纯文本降级（T14）

- 输入含图片 / PDF 时，先声明运行时能否看图：任意 op 或开工卡可带可选 `capabilities:{vision:"yes"|"no"|"delegated", reviewer?, sw_bridge?, shell?}`；不传不阻塞老任务。
- **纯文本模型不能直接看图**：收到“看这张图建模”且 `vision=no` 时停在识图步骤，索要尺寸表 / 特征清单，或委托能看图的 reviewer，或调用 `ref_trace` 生成 plan / 尺寸账本；不得凭文件名、图注或猜测直接建模（写 op 会回 `NEEDS_VISION`）。
- `ref_trace` / `ref_overlay` / `reference_check` 是离线视觉工具，纯文本模型可把图片交给它们代看（`capabilities.vision=no` 时回 `visionPreflight.status="delegated"`，不拦截）。
- `ref_trace` 的 plan 带 `dimension_ledger`（`exact` / `inferred` / `designer-choice` / `unsupported`）、`dimension_ledger_summary` 与 `marker_only`；未执行的切除 / 倒角 / 槽只能标 `marker_only`（`executed:false`），不得写成已完成。
- 细节与标准停手话术见 `references/vision-preflight.md`。

## 看图建模的约束账本（T46）

看图难在二维↔三维对应，不在“字看不清”；截图只能给思路，定形必须靠数值回测。

1. **看图先落约束账本**再动手：参数/关键截面、参考体积与表面积、颜色面对应关系、待验证假设与不确定项，四条分开写，不把猜测写成已知。
2. **二维投影 ≠ 三维截面**：角梁按顶视投影画成等长矩形块会做胖（实测单梁 5829 mm³ vs 教程轮廓 3719 mm³，高估 57%），斜置/被截断的构件必须按真实截断关系（如眼环外圆柱截断）建模。
3. **建完强制回测**：`view` 四视图 + `mass_properties`/bbox/关键面面积回读，同视角与参考图对照；对照时背景调色与特征调色并用：背景/`inspection` 解决轮廓、遮挡、高光反差，`diag_tint` 面/体分色区分特征、分面、内腔，两者不二选一、不分先后；只看外形与总表面积会漏内壁/内腔问题（内壁凸起实测体积只差 9.2 mm³ 却是另一处 2.5 L 级差异的干扰项）；内腔/壁厚/内部台阶用 `view`/`capture` 的 `section` 参数出剖视图（先试 `section:"auto"`，需要指定方向再给基准面名，工具自动开、拍、关并恢复视角）；特征分面/内腔对照用 `tint:true`（或 `tint:"faces"`/`"bodies"`/targets 对象）让工具临时上色并拍后自动恢复，不要只靠外观图猜。
4. **工程图不靠肉眼**：`drawing_review`（含 `checks.missingDims` 缺标候选）+ PDF/文字回读 + `drawing_check file`，先出报告再判。
5. **不先上通用视觉模型**：先用 3–5 道题量返工次数/漏看尺寸/体积偏差是否真下降，再决定是否投入。

## 标准工作流

1. `status` 看 SW/文档/预算 → 新建或打开目标；临时件用 `dev_new`（先确认开工卡/试验窗口）。
2. 写前不确定先 `plan:true` 预检；几何从草图/草图面/基准开始，改尺寸/特征用 `feat_edit` 或 `param_set`。
3. 每步失败先看 `code`/`rollback`/`geom`，用 `inspect`（质量属性/bbox/特征树，按需 `features`/`diag`）确认实体数、体积、bbox、特征。
4. `save {doc, hash:true}` 或 `export` 拿回执（`sha256` 记入交付报告）。
5. 交付前：`verify_delivery {doc, reopen:true}`（非重开场景用 `reopen:false`/`path`）+ `delivery_audit {action:"audit", doc:"<目标文档>"}`（共享桥必须带 doc 隔离其他会话记录；`EVIDENCE_VIEW_BLOCKED`/`ENVIRONMENT_BUSY` 为占用阻塞，待空闲补 view；有 blocker 按 `affectedChecks[].refreshHint` 刷新后重验）；看图建模件另按「看图建模的约束账本」补齐四视图对照与 `mass_properties`/bbox/关键面面积回测数字。
6. 收尾：关闭/删除临时件、检查临时卡；`journal_mark` 记结果；需要新会话/重载时遵守铁律 8。

## 决策路由（按需读 references）

| 场景 | 读哪个文件 |
|---|---|
| 画/改草图、选草图面、建基准面/轴、参考图描轮廓、`sketch_convert`/`sketch_offset`/`sketch_mirror` | `references/sketch-datum.md` |
| 参考图 / PDF 识图、纯文本模型看图任务、`capabilities` 预检、尺寸账本 / marker-only | `references/vision-preflight.md` |
| `feat_edit`/阵列/镜像/孔/螺纹/弯曲/扫掠/压缩/钣金/布尔/曲面/网格/参数编辑，或失败回滚/空结果 | `references/feature-edit.md` |
| 工程图、2D 标注、BOM/多图纸/局部放大、国标查表、剖面视图 | `references/drawing.md` |
| 保存/导出回执、`verify_delivery`、`delivery_audit`、`fresh_verify`、开工卡、离线 `measure`/`library_part`/`file_index`、版本门禁 | `references/delivery-verify.md` |
| 报错/超时/文件锁/掉线/预算、核心 op 参数、撤销重做、运动算例、显示截图保存、`inspect` 缓存、Bug 上报包 `bug_report` | `references/troubleshooting.md` |
| 逆向拆件/切片/三视图、`mesh_*` 离线网格工具、通用参考核验 `reference_check`（任意参考集、软阈值、unverified 清单） | `references/reverse.md` |
| MCP/HTTP 桥入口、reload/重启桥、COM 批量刷新、`win_frame`、底层 API 雷区 | `references/com-quirks.md` |

## op 速查（142 个）

> 所有 op 都可用 `sw_op`/`sw_call_tool` 调用；写 op 认 `plan`/`plan_digest`。参数细节与坑位查上表对应 reference。

- **core（61）**：文档/视图/属性 `status` `census` `new` `open` `close` `save` `export` `inspect` `view` `capture` `section` `drawing` `get_props` `set_props` `material` `materials` `units` `ref_geometry`；诊断着色 `diag_tint` `diag_clear`（条 13：临时上色校验、交付前清色回读，详见 `references/delivery-verify.md`）；只读保留检查 `check_retention`；ForgeDock 特征树读取 `doc_tree`；建模/草图/布尔 `build` `sketch_face` `sketch_convert` `sketch_offset` `sketch_mirror` `sketch_lengths` `dimension` `plane` `axis` `combine`；装配/运动/日志 `assembly` `interference` `bom` `study` `motion` `journal` `journal_mark`；离线/证据 `file_index` `file_rename` `file_folder` `measure` `library_part` `lookup_api` `ref_trace` `ref_overlay` `delivery_audit` `verify_delivery` `bug_report` `template_reverse`（模板逆向）；自检/健康/恢复 `selftest` `health_check` `recover`；撤销/窗口/开发闸 `undo` `redo` `win_frame` `dev_new` `dev_list` `dev_close` `dev_gate`
- **feature（32）**：`probe` `list_edges` `feat_pick` `feat_fillet` `feat_chamfer` `feat_shell` `feat_draft` `feat_edit` `feat_mirror` `feat_pattern` `feat_rib` `feat_helix` `feat_sweep_cut` `feat_dome` `feat_flex` `feat_move_body` `feat_project_curve` `feat_split_line` `feat_hole` `hole_std` `hole_table` `hole_wizard` `hole_wizard_table` `thread` `thread_table` `cosmetic_thread` `feat_delete` `feat_rename` `sketch_cleanup` `sketch_info` `feat_suppress` `feat_unsuppress`
- **drawing（17）**：`drawing_title` `drawing_annotate` `drawing_section` `drawing_export` `drawing_pick` `drawing_dimension` `drawing_dimensions` `drawing_tolerance` `drawing_roughness` `drawing_datum` `dwg_bom` `dwg_read_bom` `dwg_sheet` `dwg_detail_view` `gb_lookup` `drawing_check` `drawing_review`
- **surface（10）**：`surf_revolve` `surf_sweep` `surf_loft`（支持语义选择器/选择组）`surf_fill`（开放 Options/分辨率/曲率控制）`surf_net_blend`（边界曲面）`surf_stitch` `surf_thicken` `surf_planar` `surf_extrude` `surf_trim`（标准剪裁，支持相交曲面自动 3D 交叉曲线、Remove/Keep selections 用 `points` 点坐标选片，默认 Split all + Natural）
- **mesh（13）**：`mesh_import` `mesh_info` `mesh_compare` `mesh_to_surface`（版本不适配）；离线逆向 `mesh_components` `mesh_slice` `mesh_views` `mesh_shape_compare` `mesh_convert`（多格式转 STL/3MF，写后回读）`mesh_repair`（去重/法线/补洞/减面，修复前后报告）；外部适配 `cad_to_mesh`（STEP/IGES→STL）`import_step`（STEP/IGES→可编辑 SLDPRT，校验实体数）`blender_convert`（BLEND/FBX 等经 Blender 互转）。2026-12-28 日志审计真实建模调用 0 次，MCP 发现结果带 `dormant` 软标记，非网格/转格式任务不用优先调。
- **param（5）**：`param_list` `param_set` `param_config` `param_equation` `param_check`（`param_set` 多配置逐配置回读，失败整批回滚，见 `results[].perConfig`/`rolledBack`/`rollbackFailed`；两者支持装配体 `component` 维度，读/写目标组件零件并按组件引用配置，`param_set` 可加 `save=true` 保存目标零件）。2026-12-28 日志审计除 `param_list` 外真实调用 0 次，后四项带 `dormant` 软标记/实验性。
- **sheetmetal（1）**：`sheet_metal`（休眠：2026-12-28 日志审计真实建模调用 0 次，等钣金任务再启用）
- **analysis（3）**：`dfm_review` `dfm_profiles` `reference_check`（通用参考核验，参考集可含网格/图片/图纸/文档/CAD，阈值软配置默认不阻断；整包 2026-12-28 日志审计真实建模调用 0 次，MCP 发现带 `dormant` 软标记）。

## 高频坑速记（一行一条）

- 草图实体 12 种，`spline_eq3` 首尾重合不算闭合；按参考图重建禁止高密度 `polyline` 拟合；两个轮廓别放一张草图。
- `sketch_convert` 没选中也返回 True，判成功只看 `added>0`；`plane` 负偏移必须 `flip:true`；轴必须落在基准面内。
- `feat_dome` 选面 mark=1；`feat_shell` 回 ok 恒真，查 `Shell`；`feat_flex` 枚举 0/1/2/3 与文档相反且没有改参数 API。
- `feat_move_body` 旋转参数名 `RotAngleX/Y/Z` 实测分别绕 +Z/+Y/+X（合成 `Rx·Ry·Rz`）；单特征不能同时平移+旋转，需分两次调用；`feat_edit` 对 `MoveCopyBody` 返回删除重建。
- `feat_split_line` 默认遵循 SolidWorks 规则忽略构造几何；教程草图把要参与投影的圆弧/直线画成了构造线时，传 `includeConstruction:true`（会把普通构造段转普通几何，中心线保持构造；回包看 `promotedConstructionSegments`）。
- 曲面 T16/T18（2026-12-25）：`surf_loft` 支持整草图/子轮廓/草图段/SelectionManager 选择组；引导线 mark=2，选择组先段 mark=1 成组再 `SetSelectedObjectMark` 改 mark（同草图只建一次组）；`surf_fill` 开放 resolution 1–3/options/curvature/constraintCurves（模板侧填充 resolution=1、optimizeSurface=True）；`surf_net_blend` 只开放 surface_body/edge/face（草图整圆直调 InsertNetBlend2 会让 SW2024 SP0.1 崩溃，入口已拒绝）；2026-12-26 起 `surf_net_blend` 默认 `retries:1`（0–2）吸收选边/特征回读抖动，选边失败报最近边距离与中点，特征失败先延迟复查树避免重复插入。
- `template_reverse` 草图弧段新增 `rotationDir`(+1 逆时针/-1 顺时针)/`mid_mm`/`sweepDeg`/`isCircle`：半圆、优弧按 `mid_mm` 定鼓向，别按弧长猜；`feat_mirror` 传 `body_type:"surface"`（默认 auto 也会自动识别）可镜像曲面体，回 `bodyType`/`surfaceAreaBeforeMm2`/`surfaceAreaAfterMm2`。
- `cut` 盲切默认双向，单向要 `one_way:true`+方向；穿壁孔用 `through_all_both`；`feat_pattern` 圆周先查 Z 轴，`PATTERN_PRECONDITION` 别重试。
- `loft` 可选轮廓：`profiles` 显式最稳；`planes` 按基准面名单匹配（`LOFT_PROFILE_ON_FACE_UNSUPPORTED` 时实体面草图改用 `profiles`）；轮廓外最后一张草图在上视面会前置报 `LOFT_TRAILING_TOP_SKETCH`（挪到轮廓前或改前视/右视）。
- `loft` 带引导线：`guides:["草图A","草图B"]`（每条引导链必须单独一张草图、两端都要落在首尾轮廓上；整张草图里塞两条链 SW 回 None）。给了 guides 自动 `keep_tangency=true`（否则碎成 20+ 面）并给轮廓打 mark=1；`guide_influence` 0/1 一致、2 明显变瘦。
- `feat_mirror` 分两档：不带 `feature/features` = 体镜像（可给 `bodies` 列表一次镜像多个同类型体，回 `sources`）；带 `feature/features` = 特征镜像并合并（等价源件「镜向N」）。特征镜像 `geom_pattern` 省略时自动：含圆顶/放样/边界/扫描 → false，其余 → true（勾了几何体阵列会重解走样，零件15 实测镜像圆顶 5580.13 vs 5270.73）。
- `feat_dome` 选面靠 `SelectByID2("FACE")`（按当前视角拾取，mark=1）；目标面背对镜头时 op 会自动切标准视图重试（回包 `viewSwitchedTo` 记切到哪个视图）；`select_face_with_view_retry` 也给镜像面按点选面用。
- `feat_sweep_cut` 实体轮廓本机不可用（`SWEEP_CUT_NO_SOLID_PROFILE`）；失败 `GetLastFeatureAdded` 可能是旧特征，核对新特征名。
- 扫掠扭转只能用 `IFeatureManager.InsertProtrusionSwept4` 20 参（`TwistCtrlOption` 第 3 参、`TwistAngle` 第 16 参弧度）；旧的 `IModelDoc2.InsertProtrusionSwept4` 11 参无扭转位。选择槽位先试 `(1,4)`，再退 `(0,0)`；请求扭转但回读不符会删新特征报 `SWEEP_FAILED`。
- 柱/锥沉盲孔须给 118° 钻尖角（Value5/Value2）；`type=hole` 默认 356，355/708 的 `size` 要 `Øx.x`；盲孔底孔深必须 > 螺纹深。
- `drawing` 视图只认中文 `*前视/*上视/*右视/*等轴测`；`View.Position` 单位米；出图首次存盘可能 >40 s。默认自动排版并避让标题栏（`autoLayout:false` 或传 `layout` 走旧落位）；标题栏看 `titleLinks.notes.verified`/`titleApplied` 回读；`autoAnnotate:true` 可选顺带导入尺寸；`drawing_review` 传 `expectedViewCount`/`expectedViews`/`expectTitle` 验收视图完整性与标题栏占位/期望字段，并回每视图清单（positionMm/scale/annotationCount）；`drawing_export` 支持 dxf/dwg/pdf/svg（SVG 离线转矢量）。
- `section` 是显示态不是特征；单独调它看完要 `remove:true`；想直接出带剖面的图用 `view`/`capture` 的 `section` 参数（`section:"auto"` 按最短轴过中点自动剖，或给基准面名/对象；自动开→拍→关并恢复视角）；`tint:true`/`"faces"`/`"bodies"`/对象在 `view`/`capture` 里临时特征着色并拍后自动恢复正式外观，带 tint 的图只作内部对照；**别调 `GetFirstPlaneParameters()`**（崩 SW）。
- `verify_delivery reopen:true` 实机约 26–27 s，超 25 s 会回 `pending`，按 jobId 轮询，不要重复提交；改任意字节 `delivery_audit` 报 `DELIVERY_STALE`。
- 另存到被 SW 占用过的文件名会静默 `SAVE_FAILED`；`inspect diag:auto` 面数 >150 跳过不是失败；千面件别逐步 `inspect`。
- `motion` 只作用于装配体，运动证据以 `Transform2` 为准；本机 `SaveToAVI` 恒回 false。
- 齿轮配合 `assembly action=mate mate_type=gear`：a/b 必须是圆柱面 + `driver_teeth`/`driven_teeth`，至少一个组件可动；SW 回读分子/分母方向与入参相反，传动比要按 `IGearMateFeatureData` 定义与 entity 顺序核对。直接改组件 `Transform2` 不触发齿轮联动，相位检查用 `assembly action=gear_check` 写角度配合的 `D1@<phase_mate>`；先搭配合再 `gear_check`（干涉会污染后续 `Select2`），隐藏的 `MateGearDim` 用 `SelectByID2(name,"MATE")` 或显式 `gear_mate` 定位。
- 单位读写走 `units`（文档级 GetUnits/SetUnits/GetAngularUnits/SetAngularUnits）：SW API 内部恒用米/弧度，单位只影响显示与工程图；写成功会置脏，须 `save` 才持久化。别用 ISldWorks 偏好项改系统全局单位。
- COM 批量刷新自动开启；强杀后遗留 marker 由下一次 `status` 自动恢复；`SW_COM_RESTORE_FAILED`/`SW_COM_BATCH_FAILED` 不可重试。