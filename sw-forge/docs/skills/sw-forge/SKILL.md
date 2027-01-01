---
name: sw-forge
description: 通过本地 MCP 连接器或本地 HTTP 桥驱动 SolidWorks 2025（建模、草图（含转换实体引用/等距）、特征、倒角、圆角、滚花、阵列、镜像、特征树核验、曲面、钣金、参数化、工程图、装配与配合、BOM、干涉、DFM、STL/STEP/IGES/Parasolid/ACIS/PDF/DXF·DWG/eDrawings/图片/原生副本导出、批量与多配置导出、轻量 Pack&Go、四视图看板、参考图对比）。用户要求实际用 SolidWorks 建模/出图/修改模型/检查模型，或查看 SW 当前文档状态时使用。首选 MCP 的 sw_* 工具；连接器没装才走 HTTP 桥。不含 SW 软件安装破解。
---

# sw-forge（豆包侧使用手册）

> 建模规范（条 1–13）见下文，本文件同时讲工具怎么用。
> 主文件只保留硬约束、工作流、路由与 op 索引；完整参数、失败回滚和坑位按需读 `references/`。
> 目录：`SW_FORGE_HOME` = 仓库 sw-forge 目录；`SW_FORGE_WORK` = 数据目录（默认 `%LOCALAPPDATA%\sw-forge`）；两者可写配置文件 `%APPDATA%\sw-forge\config.json`。
> 日志边界：实时监控/告警由 ForgeDock 客户端负责；Agent 不持续轮询，只在失败或需历史证据时按需查一次（`health_check` / `journal` / `GET /log?n=50`）。要一次看清近期故障，用只读 `journal {source:"faults", hours:24}`（可选 `op` / `code` / `tail` / `runs`），直接给按 op/错误码汇总、近期失败样本、构建步骤失败、桥异常与提示音/弹窗告警，不需要自己扫日志。

<!-- support-levels:start -->
> **支持等级（自动生成，源 `packages/core/py/support_levels.py`）**：工具 stable 91 / beta 17 / experimental 0 / deprecated 0 · op stable 121 / beta 32 / experimental 1 / deprecated 0 · 合计 stable 212 / beta 49 / experimental 1 / deprecated 0；非 stable 项调用成功回包追加 `warning`（不改变 `ok`/`data` 主结构）。
> 非 stable：`blender_convert`(beta)、`body_isolate`(beta)、`cad_to_mesh`(beta)、`clearance_scan`(beta)、`diag_clear`(beta)、`diag_tint`(beta)、`doc_delete`(beta)、`drawing_tech_requirements`(beta)、`dwg_balloon`(beta)、`feat_edit`(beta)、`feat_flex`(beta)、`feat_rib`(beta)、`feat_sweep_cut`(beta)、`final_rebuild`(beta)、`fit_audit`(beta)、`import_step`(beta)、`mesh_components`(beta)、`mesh_convert`(beta)、`mesh_repair`(beta)、`mesh_shape_compare`(beta)、`mesh_slice`(beta)、`mesh_to_surface`(experimental)、`mesh_tooth_profile`(beta)、`mesh_views`(beta)、`motion`(beta)、`probe_fit`(beta)、`ray_fit`(beta)、`ref_overlay`(beta)、`ref_trace`(beta)、`reference_check`(beta)、`reverse_compare`(beta)、`sw_blender_convert`(beta)、`sw_cad_to_mesh`(beta)、`sw_dwg_balloon`(beta)、`sw_dwg_tech_requirements`(beta)、`sw_feat_edit_feature`(beta)、`sw_feat_flex`(beta)、`sw_feat_sweep_cut`(beta)、`sw_forge_motion`(beta)、`sw_import_step`(beta)、`sw_mesh_components`(beta)、`sw_mesh_convert`(beta)、`sw_mesh_repair`(beta)、`sw_mesh_shape_compare`(beta)、`sw_mesh_slice`(beta)、`sw_mesh_tooth_profile`(beta)、`sw_mesh_views`(beta)、`sw_reference_check`(beta)、`template_reverse`(beta)、`win_frame`(beta)。
<!-- support-levels:end -->

## 通用操作规范与铁律

> 跨任务通用纪律；不替代本技能已有的建模规范（条 1–13）与工具铁律（1–9）。具体工具、路径和案例放对应 `references/`，不写进本节。规则冲突时优先级：**安全授权 > 正确性 > 完整性 > 效率**。

### 六条铁律

1. **先定完成与边界，再开始执行**
   - 开工前明确目标、验收口径、禁止项和“什么不算完成”。
   - 关键信息缺失先确认，不靠猜扩大范围；工具或权限不足先说明，不静默降级。
   - **硬门禁**：验收口径不清且无法合理假设时，不动手。
2. **事实以当前实测和回读为准**
   - 现状、对象、状态、结果都必须核实；历史记录、经验和摘要只能作参考。
   - 不知道就写“未知/未验证”，不编造、不补全、不美化。
   - **硬门禁**：关键事实无法核实，不基于猜测继续推进。
3. **先读后改，最小改动，可回滚**
   - 改动前先读现状并留可恢复基线。
   - 只改目标范围及必需的关联项；不碰无关对象和他人产物。
   - 一次只改一个可定位、可撤回的范围，不顺手扩大任务。
4. **异常先查状态，禁止盲目重试**
   - 报错、超时、状态异常时先回读实际效果：是否已生效、是否部分生效、是否被其他操作改动。
   - 确认后再选择续跑、回滚或修复；禁止原样重发整个操作。
   - **硬门禁**：同一故障在有限次数或时限内无法收敛，就停手汇报，不无限试错。
5. **调用成功不等于结果成功**
   - 关键结果必须用可观察、可复核的证据验证，不以工具回执、日志或口头判断代替。
   - 证据分四态：已实测验证、仅离线或推理、未验证、未执行。
   - 未验证的不能写成完成；未执行的不能写成不适用。
6. **变更闭环并守授权**
   - 每次有效变更走完：执行 → 回读验证 → 记录依据 → 同步相关记录。
   - 高风险、不可逆、超范围操作先确认；用户未确认的不当作同意。
   - 做不到就如实说明限制并给替代路径，不以降级交付冒充目标完成。

### 三张固定卡

- **开工卡**：目标 / 验收口径 / 边界与禁区 / 主要风险 / 回滚方式
- **异常卡**：停 → 查实际状态 → 定位 → 回滚或续跑或修复 → 复测；写明重试上限
- **收口卡**：逐条对照目标 / 回读最终状态 / 证据清单 / 未完成项 / 同步记录

### 验证分级

- 核心结果全验；关联项按风险抽查；不可逆或高风险项全验。
- 小任务可以简化流程和记录，但不能跳过核心验证。
- 验证方式随任务变化，核心标准不变：必须能回读、能对照、能复核。

### 规则升格与维护

- 个案教训先放案例或经验层，不直接升为铁律。
- 只有同时满足：**有实证、重复出现或后果严重、能转成可执行动作**，才升为铁律。
- 新增条款先合并去重，优先修订已有条款，不无限追加。
- 通用层不写具体工具、路径、项目编号和一次性案例。

### 记录与回填

- 重要记录修改前先备份；历史只增量追加或明确标注“更正”，不静默覆盖。
- 一处变更，多处口径一致；事实、判断、未验证项分开写。
- 只记录实际发生且可复核的内容，不写未经证实的结论。


## 建模规范（条 1–13）

> 条文编号固定，SOP、报告、交付说明一律引用编号（如“条 8 未过”）。
> 分两层：**硬约束**是必须守住的底线（多由门禁/回读卡住）；**作业规范**用于减少返工，默认执行、可按任务裁剪（条 10–12 停手与报告仍应照做）。

### 硬约束（必须遵守）

1. **判据前置**：建模前把验收判据写入开工卡 `work\cards\<文档名>.json`（必填 `part`/`solidCount`/`features`）：目标特征树（名称+顺序+依赖）、实体数、体积理论值与容差、包围盒、关键几何；缺卡拒 `NO_WORK_CARD`，实体数不符拒 `MULTI_SOLID_VIOLATION`。看图件另填 `drawingNominalMm`（图纸名义尺寸）与 `unbuiltItems`（未建项待复核）：回包 `data.card.drawingBboxCheck` 独立核对图纸名义尺寸 vs 模型 bbox，禁止用模型 bbox 反写图纸名义尺寸。
4. **特征纪律**：倒角/圆角/阵列/镜像用 `feat_chamfer`/`feat_fillet`/`feat_pattern`/`feat_mirror`，禁止用拉伸/旋转/扫描切除/放样冒充；标准孔/螺纹孔优先孔工具，简单通孔可用圆草图拉伸切除；非标准修形单独命名，不得占用“倒角/圆角”名称。**特征树尽量短**：同面、同方向、同深度、形状相近且仅位置不同的小特征合并到同一草图或一次阵列；跨面、跨深度或后续处理不同才拆开。
7. **干净基线与显式定位**：失败或放弃的尝试回滚到最近已验证保存态，不在残留中间态上叠加；按特征树结构定位对象，不靠特征/草图编号或工具回包名称。
8. **关键节点四项回读**：每个特征或每批原子 build 成功后回读特征树、实体数、体积、包围盒；任一项不符即该步失败并按条 7 回滚。回包不作最终依据，失败后须回读确认参数未被改动。**方向口径（cut/extrude）**：先看 `worldAxisDirection`/`faceNormal`/`materialSide`/`estimatedRemoval` 与 `actualDirectionSource`/`actualDirectionVerified`/`labelReliable`/`labelVsGeometry`；实际方向以 `geometryEvidence`（前后质量属性体积+质心反算，`source=geometry_volume`）或 `volumeRemovedMm3`/`volumeAddedMm3`+边/剖面回读为准；`labelVsGeometry=conflict` 或 `labelReliable=false` 时禁止只信 `direction.actual`/`reverse` 标签（`directionSemantics` 给完整字段定义）。
9. **单实体与交付**：要求单一实体时，每步布尔/扫描/放样后核实体数，多实体立即回滚；交付前逐条打勾判据、附特征工具声明、给四视图与特征树对照，例外写明差值/原因/可接受性；`sha256` 从 `save`/`export` 回执抄报。
13. **诊断着色仅用于校验**：特征、分面或内腔看不清时可临时给面/边/体分色辅助识读，但颜色只是诊断态，不得进入交付件。交付前清掉全部临时颜色/材质覆盖、恢复默认外观，重新抓图确认干净；带色截图只作内部对照，不得当成品图。诊断色拒拍拒交，Hole Wizard 白色孔壁等非调色板正式外观告警放行；`allow_diag_color`/`auto_clear_diag`/`verify_delivery` 门禁细则见 `references/delivery-verify.md`。

### 作业规范（默认执行，按任务裁剪）

2. **参考与尺寸**：有实物或教程先量关键比例；没有则写明“尺寸按比例自拟”及依据，不凭手感给数。
3. **特征树先规划**：先定每个特征的名称、顺序、依赖链、参数初值；名称与目标 1:1，每处顺序能说明依赖关系。
5. **基准面节制**：实体面上画草图用 `sketch_face`（`face_point_mm`+`face_normal`），能落在现有面/端面或复用已有基准面的不另建；确需悬空或特定角度平面才用 `plane`（建完会自动查重，与已有面重合则回滚新面并复用，回包 `reused:true`）；禁止为试探、读轴向、调试批量建面，不留废面；建模/交付前看 `inspect.treeHygiene` 的基准面数、复用率、孤草图与未引用参考几何告警。
6. **阶段保存**：每个特征或批次完成后及时 `save`；关键几何变更、交付前必须保存。保存门禁自动跑 `audit_feature_semantics`，出现 `FEATURE_SEMANTIC_VIOLATION` 必须用对应特征工具重建，不得传 `skip_feature_audit` 绕过。
10. **停手判定**：同一处连续两次修正无效、桥或 COM 报错无法绕过、几何结果明显错误且无可用手段纠正，任一命中即终止本轮。
11. **停手动作**：不再试第三条路、不换参数硬凑、不留半成品文档；保留最近一次已验证保存态。
12. **报告必写**：零件建模结束就写（成功、勉强可用、中途终止都算），存 `$SW_FORGE_WORK\reports\关于<零件名>的经验总结报告.md`（`reports` 不存在由执行者新建，不写入用户自己的项目目录）；五段：做到了什么 / 停在哪一步 / 根因判断 / 定论性做法 / 涉及的工具与参数；中途终止须写停点和保存态路径。

## 入口

### 首选：豆包自定义连接器（MCP）

`forge_mcp.py` 默认把全部 **154 个 op** 包成 **3 个 `sw_*` 工具**（发现网关；旧 8 入口仍可 `tools/call`，`SW_FORGE_MCP_DISCOVERY=full` 回退旧 8 工具直出）。STDIO 托管，不用端口；日志 `$SW_FORGE_WORK\logs\forge_mcp.log`。

| 工具 | 干什么 |
|---|---|
| `sw_search_tools` | 搜旧工具+全部 op（中英文关键词、`kind`/`pack`/`risk`/`limit`；deprecated 默认隐藏） |
| `sw_describe_tool` | 查用途/参数 schema/示例；未知名回 `UNKNOWN_TOOL`+候选 |
| `sw_call_tool` | 统一调用：`name`（旧工具名或任意 op）+ `arguments` |

旧 8 个直呼入口（默认不在 `tools/list`，仍可 `tools/call`）：
- `sw_status` 开工第一调（SW/文档/预算）；`sw_doc` `list/new/open/close/save/export/inspect`。
- `sw_build` 建模主入口（`steps[]`: sketch/plane/extrude/cut/revolve/loft/sweep；`atomic=true`；`plan:true`→`plan_digest`）。
- `sw_feat` 特征（圆角/倒角/抽壳/镜像/阵列/孔/编辑等）；`sw_param` 尺寸/方程/配置；`sw_measure` 实体数→体积→bbox→画面。
- `sw_view` `view`/`capture`；`args.section` 可选 true/`"auto"`/基准面名/对象（自动开剖→拍→关→还原视角）；`args.tint` 可选 true/`"faces"`/`"bodies"`/对象（拍前临时着色、拍后恢复正式外观）。
- `sw_op` 兜底：任意 op 名 + 参数，154 个全覆盖；写 op 同样认 `plan`/`plan_digest`。

### 兜底：本地 HTTP 桥

仅回环 `http://127.0.0.1:<端口>`（默认 47901，见 `$SW_FORGE_HOME\tools\sw-forge-bridge\.bridge-port`）；CLI `sw` 或 `sw.ps1 -Up/-Reload`，别用 `pwsh -File sw.ps1 <op>` 连续调用。
- 长 op 回 `pending:true`+`jobId` → `GET /job?jobId=…&wait=N` 取 `data.result`；先判 `pending` 再判 `ok`。**超时/绑定恢复固定顺序**：① `TIMEOUT`/`OPERATION_TIMEOUT` 先看 `status`（桥/文档/`progress_age_sec`），build 超时回包看 `completedSteps`/`createdFeatures`/`inProgressStep`；② **回读实际效果再决定**：建模/清理类先 `inspect.treeHygiene`（孤儿草图、基准面、未引用参考几何）+ `status`，单 op 用 `inspect`/`list_edges` 等；批量看 `results[]`/`partial`/`stoppedEarly`/`remaining[]`，超时回包不等于没执行；③ 确认目标仍是同一件、且因外部 COM/重启出现 `SW_INSTANCE_MISMATCH` 后，带 `rebind_doc:true` **只续跑剩余**，禁止盲重发整批/原请求；④ 清理收尾回读 `orphanSketches=[]`。**复杂看图件单批 ≤8 步**，每批及时 `save`；共享 SolidWorks 必须串行，写操作一律带 `doc`；超时后先回读已建部分再拆批续跑。`save` 可带 `precheck:true`（失败 `SAVE_PRECHECK_FAILED`）。细节见 `references/com-interfaces.md`、`references/troubleshooting.md`。
- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 连接器页「重新启动」；仍报清 `%TEMP%\sw_forge_mcp.lock` 的遗留 `python forge_mcp.py`。连接器页按钮不刷新是客户端差异。完整 PowerShell 示例与桥异常处理见 `references/com-interfaces.md`。

## 铁律（硬性）

> 操作层硬约束；建模判据与交付验收以「建模规范」为准。编号固定（下游引用铁律 2/8）。
1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局）。这个 SW 不只你在用：面板、宿主、别的会话也会发 `status`/`capture`，会改活动文档、也会让你排到 `BUSY`，不是桥故障。
2. **写操作显式带 `doc`**（代码强制；草图/建模/特征/孔/曲面/剖切/尺寸/基准/材质/单位/钣金/装配/布尔/交付/保存等全部写 op 都不得省）：四道闸 `DOC_REQUIRED`→`DOC_AMBIGUOUS`→`USER_DOC_UNCONFIRMED`（`own_user_doc:true`）→`SW_INSTANCE_MISMATCH`（`rebind_doc:true`），排查期可 `SW_FORGE_DOC_GUARD=off`；写 op 支持 `plan:true` 两步预检，改参/换序/换目标回 `PLAN_DIGEST_MISMATCH`。细则见 `references/troubleshooting.md`。
3. **建件即命名**：`new`/`dev_new` 当场 SaveAs 落盘；测试件落 `tests\测试_<方向>_<NN>.SLDPRT`，正式件 `名字_v<N>.SLDPRT` 落 `out\`；重名回 `FILE_EXISTS` 换号。
4. **关件必须点名**：`close` 只认 `doc`（或 `all:true`）；`delete:true` 只删 `$SW_FORGE_WORK\tests`，别处回 `NOT_TEST`。
5. **临时零件只走 `dev_*`**，不许裸 `new`；`dev_new` 要 `purpose`，受试验预算闸（每窗 4 件/强开 2 次/遗留上限），被拦按提示 `dev_gate`，细则见 `references/troubleshooting.md`。
6. **参数不确定就查源码/schema**：`Grep` 该 op 的 `args.get("…")` 或 `sw_describe_tool`；`capture` 的 `out_width/out_height/hide_refs/ref_kinds`、`materials.list_all` 只认 snake_case，`build` 步骤键是 `op`。
7. **结果判读**：看 `{ok,data,ms}` 或 `{ok:false,code,message}`，出错先 `code` 再 `message`；`build` 内层失败外层直接 `ok:false`（`data` 带 `failedStep`/`rolled_back` 等）；写 op 看 `data.geom`，`geom.ok:false` 去 `inspect`；`FILE_LOCKED` 不重试；`SW_NOT_RUNNING`/`CHILD_DEAD` 按 `retryable`/`retry_hint`；**超时/结果未知先 `status` + `inspect.treeHygiene`/`inspect` 回读实际效果，确认目标后带 `rebind_doc:true` 只续跑剩余，禁止盲重发整批**；`view`/`capture` 视角统一只认 9 个合法值，非法值返回 `BAD_REQUEST` + 允许列表；非导出任务 `delivery_audit`/`present` 可传 `exportRequired:false` 把导出证据标 N/A；客户端遇忙 `CLIENT_BUSY_TIMEOUT` 带 `retryable:true`/`outcome:NOT_SUBMITTED`（未提交、可重试，与结果未知区分）；`save`/`export` 回执留 `sha256`；当前 `card_gate=on`。详见 `references/troubleshooting.md`、`references/delivery-verify.md`。
8. **改代码后**：改 `packages\core\py\*.py` → `POST /reload`（或 `sw.ps1 -Reload`），下一次 op 自动重建子进程。**改桥本体 `tools\sw-forge-bridge\swd.py` 不归 reload 管**，必须 `sw.ps1 -Down` 再 `-Up`。`reload` 前看 `health.op.name`：有 job 在跑会回 409，不要 force、不要连发。reload 后先跑 `pwsh -NoProfile -File scripts\golden-regression.ps1`（六条链约 25 s），PASS 再继续。新 op 往 `ops_*.py` 加 `@op` 后跑 `python scripts\contract.py --sync`（`--check` 应回 OK）。细则见 `references/com-interfaces.md`。
9. **每轮任务开工/收尾各打一条 `journal_mark {note:"…"}`**。

## 识图与纯文本降级（T14）

- 含图片/PDF 先声明 `capabilities:{vision:"yes"|"no"|"delegated", reviewer?, sw_bridge?, shell?}`（可写进开工卡；不传不阻塞老任务）。
- `vision=no` 不能直接看图：停在识图步骤，索要尺寸表/特征清单，或委托 reviewer / 调 `ref_trace` 生成尺寸账本；不得凭文件名或猜测建模（写 op 回 `NEEDS_VISION`）。`ref_trace`/`ref_overlay`/`reference_check` 可代看；未执行项只能记 `marker_only`（`executed:false`），不得写成已完成。详见 `references/vision-preflight.md`。

## 看图建模的约束账本（T46）

看图难在二维↔三维对应，不在“字看不清”；截图只给思路，定形靠数值回测。
1. 先落四条账本：参数/关键截面、参考体积与表面积、颜色面对应、待验证假设/不确定项，猜测不写成已知。
2. 二维投影 ≠ 三维截面：斜置/被截断构件按真实截断关系建模，不按顶视投影画胖（实例见 `references/vision-preflight.md`）。
3. 建完强制回测：`view` 四视图 + `mass_properties`/bbox/关键面面积同视角对照；背景调色与特征调色并用（轮廓/遮挡/高光用背景或 `inspection`，特征/分面/内腔用 `diag_tint`）；内腔/壁厚/台阶用 `view`/`capture` 的 `section`（先试 `"auto"`，需方向再给基准面名；自动开、拍、关并还原），特征对照用 `tint:true`/`"faces"`/`"bodies"`/对象（拍后自动恢复）；别只看外形和总表面积。
4. 工程图不靠肉眼：`drawing_review`（含 `checks.missingDims`）+ PDF/文字回读 + `drawing_check file` 先出报告再判。
5. 不先上通用视觉模型：先用 3–5 道题量返工/漏看/体积偏差是否真下降。
6. 高清图判读按 `references/vision-preflight.md` 的 T46 约束账本模板逐项记账：关键孔位定位尺寸、投影视图比例、像素标定值 `px_per_mm`、图上尺寸来源（标注>同视图比例换算>估算-inferred）；`inferred` 行必须回测后才可标 `confirmed`。
7. 图上的尺寸不靠眼估：`python scripts\image_measure.py --image <参考图> --span x1,y1,x2,y2 --span-mm <已知尺寸>` 先两点标定出 px/mm，再 `--dist/--diameter/--pcd/--angle` 量孔距/外径/分布圆/夹角，`--scan V:x,y0,y1`（竖线）或 `H:x0,y,x1`（横线）在一行上找暗像素段量外径与壁厚；`--preview` 出标注图、`--json` 出结果；参考图带红网格/彩色标注叠加层时加 `--ink black`（彩色像素按透明处理，既不认成暗线也不打断暗段）；账本里 `source` 写「像素换算」并把标定用的尺寸一起记。整页图纸主视图实测 2.698 px/mm（73/106/117 三路互证），裁剪放大图按实际放大倍数另算。没标定时脚本只报 px 并给 `NO_CALIBRATION`，不折算毫米。
8. 效果用数据量，不靠印象：收尾跑 `python scripts\image_review_ledger.py --cases <看图账本-cases.json>`，把本次案例的返工轮次/终态体积/参考偏差写进 cases JSON（字段见 `work\refs\看图账本-cases.json`），脚本自动从 run 日志补 op 数、失败、可消解失败、四视图次数，输出汇总表。只在有来源的数字上填，账本项与建后新发现没逐条清点就留空，别估。

## 标准工作流

1. `status` 看 SW/文档/预算 → 新建或打开；临时件 `dev_new`（先确认开工卡/窗口）。
2. 不确定先 `plan:true`；从草图/草图面/基准开始，改尺寸用 `feat_edit`/`param_set`。
3. 失败看 `code`/`rollback`/`geom`，用 `inspect` 核实体数、体积、bbox、特征。
4. `save {doc, hash:true}` 或 `export` 拿回执，`sha256` 记交付报告。
5. 交付前 `verify_delivery {doc, reopen:true}` + `delivery_audit {action:"audit", doc:"<目标>"}`（工程图 `.SLDDRW` 同样走 `reopen:true`：重开后自动比对尺寸文字/位置并跑 `drawing_review`，审计要求 `drawingVerify` 重开回执，只有 `reopen:false` 的图纸回执会被 `DELIVERY_STALE` 拦下）；占用阻塞（`EVIDENCE_VIEW_BLOCKED`/`ENVIRONMENT_BUSY`）待空闲补 view，有 blocker 按 `affectedChecks[].refreshHint` 刷新；通过后 `delivery_audit {action:"present", doc:"<目标>"}` 写门控回执；当前修订暂不交用 `action:"defer", reason:"…"`（文件修订变化即失效）；看图件补四视图与回测数字；草图门禁按需开 `verify_delivery {sketchGate:"warn"|"fail"}`（默认 `off`，三判据=完全定义+无 Fix 关系+至少 1 个驱动尺寸，`fail` 不过报 `SKETCH_GATE_FAILED`、读不到报 `SKETCH_GATE_CHECK_FAILED` 也阻断，不自动补全约束，详见 `references/delivery-verify.md`）；图纸歧义/简化未建项（如 Ø50 孔深白区、未注小孔口 C1）用 `verify_delivery {pendingReviews:[...]}` 单列为待人工/图纸复核（`pendingReviews.items` 恒 `pending_manual_review`、`verdict=warn`，summary `completion_allowed=false`），不得写成已完成，汇报须单独列出；实机验收另出证据包 `python scripts\evidence_pack.py --run-log latest`（机读字段自动填、判断类留 TODO），按 `references/acceptance-evidence.md` 补全再判。
6. 收尾：关/删临时件（永久删建模文档 `doc_delete {path, confirm:true}`，已打开且干净的件须先关闭或显式 `close:true`）、查临时卡；`journal_mark` 记结果；重载遵守铁律 8。

## 建模思路选择（通用软引导）

- 先观察后选路：按图纸和现有几何列出候选建模思路及依据，不凭文件名、印象或单一标签直接锁定流程。
- 先取证再执行：优先用现有工具读状态、几何和预检信息；按主思路先做最小可验证步骤，回读关键几何、特征树、实体数、体积、包围盒，证据不符就调整。
- 以工具能力为边界：自动流程只用于其当前明确支持的范围；超出边界时改走等效手工流程，不硬套、不默认降级。
- 失败即换路：主思路不成立时试备选；仍不收敛则按停手规则收口，保留最近已验证状态，不盲目重试、不凑参数。
- 可复用件优先查库或沿用既有资源，不重复建模。
- 收尾在报告/记录中顺手写明实际路线、换路原因和验证结果，供后续复用。

## 决策路由（按需读 references）

| 场景 | 读哪个文件 |
|---|---|
| 草图/草图面/基准面轴/参考图描轮廓/`sketch_convert` 等 | `references/sketch-datum.md` |
| 参考图/PDF 识图、纯文本看图、`capabilities`、尺寸账本/marker-only | `references/vision-preflight.md` |
| `feat_edit`/阵列/镜像/孔/螺纹/弯曲/扫掠/压缩/钣金/布尔/曲面/网格/参数编辑 | `references/feature-edit.md` |
| 工程图、2D 标注、BOM/多图纸/局部放大、国标查表、剖面视图 | `references/drawing.md` |
| 国标排版/注法铁律、出图前勾选清单、`gb_tables`/`gb_templates` 取舍 | `references/drawing-layout-gb.md` |
| 保存/导出回执、`verify_delivery`、`delivery_audit`（audit/status/present/defer）、`fresh_verify`、`doc_delete` 永久删文档、开工卡、离线测量/标准件/索引 | `references/delivery-verify.md` |
| 实机验收证据包、状态三口径、回执 sha256 核验、失败轮留档 | `references/acceptance-evidence.md` |
| 报错/超时/文件锁/掉线/预算、核心 op 参数、撤销重做、运动算例、截图保存、`inspect` 缓存 | `references/troubleshooting.md` |
| 逆向拆件/切片/三视图、`mesh_*` 离线网格、`reference_check`、逆向先工具后脚本 | `references/reverse.md` |
| 定稿重建草稿 `final_rebuild`（草稿瘦身为定稿：`plan`/`rebuild`/`verify`/`apply`）；逆向开工前先按 `references/reverse.md`「逆向开工闸门」判定是否走本流程并留档 | `references/final-rebuild.md` |
| MCP/HTTP 桥入口、reload/重启桥、COM 批量、`win_frame`、底层 API 雷区 | `references/com-interfaces.md` |

## op 速查（154 个）

> 所有 op 可用 `sw_op`/`sw_call_tool`；写 op 认 `plan`/`plan_digest`；参数细节查上表对应 reference。

- **core（63）**：文档/视图/属性 `status` `census` `new` `open` `close` `save` `export` `inspect` `view` `capture` `section` `drawing` `get_props` `set_props` `material` `materials` `units` `ref_geometry`；诊断 `diag_tint` `diag_clear`；只读检查 `check_retention`；ForgeDock 特征树读取 `doc_tree`；建模 `build` `sketch_face` `sketch_convert` `sketch_offset` `sketch_mirror` `sketch_lengths` `dimension` `plane` `axis` `combine`；装配/运动/日志 `assembly` `interference` `bom` `study` `motion` `journal` `journal_mark`；离线/证据 `file_index` `file_rename` `file_folder` `measure` `library_part` `lookup_api` `ref_trace` `ref_overlay` `delivery_audit` `verify_delivery` `bug_report` `template_reverse`；自检/恢复 `selftest` `health_check` `recover`；撤销/窗口/开发闸 `undo` `redo` `win_frame` `dev_new` `dev_list` `dev_close` `dev_gate` `doc_delete` `final_rebuild`
- **feature（32）**：`probe` `list_edges` `feat_pick` `feat_fillet` `feat_chamfer` `feat_shell` `feat_draft` `feat_edit` `feat_mirror` `feat_pattern` `feat_rib` `feat_helix` `feat_sweep_cut` `feat_dome` `feat_flex` `feat_move_body` `feat_project_curve` `feat_split_line` `feat_hole` `hole_std` `hole_table` `hole_wizard` `hole_wizard_table` `thread` `thread_table` `cosmetic_thread` `feat_delete` `feat_rename` `sketch_cleanup` `sketch_info` `feat_suppress` `feat_unsuppress`
- **drawing（20）**：`drawing_title` `drawing_annotate` `drawing_section` `drawing_export` `drawing_pick` `drawing_dimension` `drawing_dimensions` `drawing_tolerance` `drawing_roughness` `drawing_datum` `dwg_bom` `dwg_read_bom` `dwg_sheet` `dwg_detail_view` `gb_lookup` `drawing_check` `drawing_review` `dwg_balloon` `drawing_gtol` `drawing_tech_requirements`
- **surface（10）**：`surf_revolve` `surf_sweep` `surf_loft` `surf_fill` `surf_net_blend` `surf_stitch` `surf_thicken` `surf_planar` `surf_extrude` `surf_trim`
- **mesh（20）**：`mesh_import` `mesh_info` `mesh_compare` `mesh_to_surface` `mesh_components` `mesh_slice` `mesh_views` `mesh_shape_compare` `mesh_convert` `mesh_repair` `cad_to_mesh` `import_step` `blender_convert`（休眠软标记） `mesh_tooth_profile` `body_isolate` `clearance_scan` `fit_audit` `probe_fit` `ray_fit` `reverse_compare`
- **param（5）**：`param_list` `param_set` `param_config` `param_equation` `param_check`（后四项带 `dormant` 软标记）
- **sheetmetal（1）**：`sheet_metal`（休眠）
- **analysis（3）**：`dfm_review` `dfm_profiles` `reference_check`（休眠软标记）

## 高频坑速记（一行一条）

- 草图：`spline_eq3` 首尾重合不算闭合；参考图重建禁高密度 `polyline`；两轮廓别放一张草图；`sketch_convert` 只看 `added>0`；`plane` 负偏移要 `flip:true`，轴落在基准面内；偏移面先读 `axes`；`plane` 若回 `reused:true` 说明复用已有面（`newFeatures:[]`），别再按新面名建草图。
- 特征：`feat_dome` 选面 mark=1；`feat_shell` 查 `Shell`；`feat_flex` 枚举与文档相反且无改参 API；`feat_move_body` 平移/旋转须分两次；`feat_split_line` 要投影构造线传 `includeConstruction:true`。
- 切除/阵列/放样/镜像：`cut` 默认双向（单向 `one_way:true`+方向，穿壁孔 `through_all_both`）；圆周阵列先查 Z 轴，`PATTERN_PRECONDITION` 别重试；`loft` 优先 `profiles`，引导线每条单独草图；镜像分体/特征两档，`geom_pattern` 规则见 `references/feature-edit.md`。
- 扫掠/孔：实体轮廓扫掠切除不可用，改草图轮廓；扭转只走 20 参 `InsertProtrusionSwept4` 并回读；盲孔给 118° 钻尖角，底孔深 > 螺纹深。
- 剖视/着色：`section` 是显示态，单独调完 `remove:true`；出图用 `view`/`capture` 的 `section`（先试 `"auto"`）+ `tint:true`/`"faces"`/`"bodies"`/对象，自动开拍关并恢复；**禁调 `GetFirstPlaneParameters()`**。详见 `references/drawing.md`。
- 工程图：视图名中英文均可；`View.Position` 米；首次存盘可能 >40s；看 `titleApplied`/`titleLinks.notes.verified`；`drawing_review` 可传 `expectedViewCount`/`expectedViews`/`expectTitle`。详见 `references/drawing.md`。
- 交付/运行：`verify_delivery reopen:true` 零件与工程图 `.SLDDRW` 都支持（工程图重开比对尺寸文字/位置 + `drawing_review`，`drawingVerify` 进回执并由 `delivery_audit` 强制要求；耗时随面数/COM 冷热波动（112 面件 counts 快照 + 只读阶段 `command_batch` 后内部约 12.5 s / 墙钟约 16 s，默认 `diag:"counts"` 只统计面/边/顶点数；仍可传 `fast`/`true` 做逐面 partial/全量诊断），回执 `commandBatch` 看 `fallback`/`skipped[].reason`（`com_in_progress`=SW 被别的命令占着，耗时回到 15s 级先查它；实机 golden 被并发打断时脚本会按 `-BusyWaitSec`（默认 120s）等空闲并拿桥 `/lease` 独占窗口（`/health.lease` 看谁占着，lease 生效时别人的 `/op` 回 `BUSY:lease:true`）；`status` 遇 BUSY 是桥被占用，不是 SW 未连接。`_COM_BATCH_SKIP` 内或绕过 `run_op` 的只读 COM 扫描也必须显式包 `command_batch`，close/open/save 留在批量外），超 25 s 回 `pending` 按 jobId 轮询；改字节即 `DELIVERY_STALE`；交付门控 `delivery_audit action=status/present/defer`（回执写 `delivery-gate.json`，仅 pass/warn 且无 blocker 可 present，改文件即过期为 stale）；`feat_delete` 删实体用 `bodies`/`body_indices` 且不能与 `names` 混用；`doc_delete` 永久删文档必须 `confirm=true` 且拒绝脏/仍打开（或 `close:true` 关干净件）；被占用名另存会静默 `SAVE_FAILED`；`inspect diag:auto` >150 面跳过非失败；`units` 写后要 `save`；COM 批量自动开启，强杀遗留由 `status` 恢复。详见 `references/delivery-verify.md`、`references/troubleshooting.md`、`references/com-interfaces.md`。
- 运动/装配：`sw_forge_motion`（归 core 装配域）只作用装配体，证据以 `Transform2` 为准，`SaveToAVI` 恒 false；`set_config` 配时长/帧率/`play_mode=normal|loop|reciprocate`；`rotary_motor` 方向/位置/承载面取转子自身圆柱面，`rpm` 由 op 换算 rad/s 写入 `ConstantSpeedMotor`，也支持 `profile_csv/profile_points` 插值旋转（离线+实机已验证 0→15→30→15→0° 往复与重开重算）；`set_motor` 改已有马达转向/转速/改名并回读（改前默认归零）；`results` 的 `rotationVectorDeg` 是带符号旋转向量（+Z 顺时针为 Z 负），`rotationFromStartDeg` 仅为无符号幅值；Motion Analysis 需先显式 `LoadAddIn cmotionsw.dll`，`create` 可带 `analysis:true` 或用 `set_study_type` 切 `StudyType=4`；Motion Analysis 下 `set_config frame_rate` 报 `SetFrameRate` 不存在，op 已自动跳过并回 `frameRateIgnored/warnings`，只写 `duration/play_mode` 并把帧率作为 `results`/`capture_frames` 的采样网格；`SetTime` 会把 Motion Analysis 视口复位成极小端视图，导出动画不要边 `SetTime` 边截图，改用 `capture_frames` 按结果矩阵回放 `SetTransformAndSolve3` 并固定相机抓帧，再 `export_video` 调 ffmpeg 编码 H.264 MP4（找不到 ffmpeg 时会报 `FFMPEG_NOT_FOUND`；按显式 `ffmpeg` > 环境变量 `SW_FORGE_FFMPEG` > `%APPDATA%\sw-forge\config.json` 的 `"ffmpeg"` > PATH 查找）；双轴同步（如螺纹轴旋转+轴向进给）可用 `build_profiles`（分段 z/theta 轨迹→旋转 rad 与线性 m 两列 CSV + expected JSON；纯离线 action 已豁免 doc 门禁/geom 探测，无需 doc）；`results` 样本新增带符号 `translationVectorMm` 便于矩阵验收；线性马达方向参考面若用高面数件匹配会极慢/超时，优先用低面数运动件自身端面作 `direction_component`、高面数件放 `relative_component`（方向参考件超 200 面或远高于运动件时 `linear_motor` 回 `performanceHint`）；`assembly action=mate type=lock` 以三向基准面重合等价实现刚性组（原生 AddMate5(kind=7) 不可用；离线+实机已验证 3 配合落盘与回读）；`assembly fix/float` 同时支持 `components[]` 与单数 `component`，`Select4` 失败回退 `IComponent2.Select(False)`；多段实体合新刚体用 `InsertPart2(path,1)` 纯实体导入 + `combine add`（`1|512` 断链派生会重建失败/保存卡弹窗）；重开文档后 `play calculate:true from_start:true`；**逆向先工具后脚本**（拆件→切片/`measure kind=section`→齿形识别/参考核验，工具未覆盖才写脚本并引用回执）；先搭完配合再 `gear_check`（干涉污染 `Select2`），隐藏 `MateGearDim` 用 `SelectByID2(name,"MATE")` 或 `gear_mate`；行星齿轮系 **4 gear 足够**（勿强求 6 gear、勿给行星架加限位防支路），**reverse 以实际驱动方向为准**，**运动副保存用 `save rebuild:false`（内部 `Save2(1)` 免重建）**，**干涉后关闭重开并带 `rebind_doc:true`**。详见 `references/reverse.md`「行星齿轮系运动副示例」。
- 多实体/一体成型 STL（T60，部分实机验证 2026-12-30：`probe_fit/ray_fit` 圆拟合与量级自检、`sketch_face` NO_FACE 诊断、`cut` 显式 direction 阻断/回滚/`directionSummary` 已在 SW2025 实测；mate 回包字段离线回归 PASS，`fit_audit`/`reverse_compare`/`clearance_scan` 实机待补）：`mesh_import`/`status` 回包看 `bodies[]`/`overlapPairs[]`；先 `body_isolate` 或 `probe_fit`/`ray_fit` 带 `bodyFilter` 隔离再量孔径/轴径/削平，`fit_audit` 算间隙/插入/过盈，重建后 `reverse_compare` 做体积/bbox/截面/孔轴门禁，折叠装配用 `clearance_scan` 查扫掠碰撞与倒圆区域。详见 `references/reverse.md`「多实体/一体成型 STL」。