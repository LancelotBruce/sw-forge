# sw-forge 参考：排障、核心 op 与结果判读

> 何时读：回包失败/超时/文件锁/掉线、准备撤销重做或运动算例，或需要 status/new/open/build/inspect/view/capture 等核心 op 的完整参数时。
> 主入口与硬约束见 ../SKILL.md；本文件保留迁出的完整参数与坑位，不删细节。

## 核心 op 参数速查
- `lookup_api` — 离线查证 SolidWorks API 签名/枚举常量（op `lookup_api`，opOnly）：`interface`+`member` 精确查，`query` 英文/中文任务词搜候选（多候选不猜），不连 SW、不占实机窗口
**查证（ops_lookup，1）**
**撤销 / 重做（ops_history，2）**
- `undo` — 撤销建模步骤（工具 `sw_forge_undo`，D5，写操作必带 `doc`）：`steps` 1–50 默认 1；调 `IModelDoc2.EditUndo2(steps)`，返回前后快照（特征数/实体数/体积/包围盒/末端特征）、`changed`、`delta`、`geom`。空栈或非建模操作 SW 静默返回：`changed=false` + `NO_CHANGE` warning
- `redo` — 重做已撤销步骤（工具 `sw_forge_redo`，D5，写操作必带 `doc`）：`steps` 1–50；调 `IModelDoc2.EditRedo2(steps)`，返回快照与 `changed`/`delta`/`geom`；空栈时 `changed=false` + `NO_CHANGE` warning
- `status` / `census` — 状态 / 只读清点（文档数、空壳、未保存、分布）；文档明细含配置/单位/材质/路径/更新摘要（`updateStamp`、`dirty`、`fileMtime`、`fileSize`），单项失败降级为 `*Error`
- `new` — `type` `template` `name` `dir` `force`；`open` — `path` `lightweight` `readOnly`（默认可写）
- `close` — `doc` `all` `untitled` `save` `force`；`save` — `doc` `path` `overwrite`；`export` — STL/STEP/PDF
- `build` — 多步建模（`steps` `atomic`；`sweep` 步可带 `twist`/`twist_angle_deg`；M2 两步提交 `plan:true` 预检拿 `plan_digest` → 同 args 带 `plan_digest` 提交；显式 `sketch`/`profiles`/`path` 名在写入前预检，缺失回 `SKETCH_NOT_FOUND` 并带 `availableSketches`/`suggestedSketches`/`sketchRefError`，省略 `sketch` 仍取最新草图）；`inspect` — 质量属性/bbox/特征树/拓扑自检（`features` `diag`:auto/on/off，带 `timing`；顶层另带配置/单位/材质/路径/更新摘要 `updateStamp`/`dirty`/`fileMtime`/`fileSize`；`holes` 默认 true，只读异型孔 `HoleWzd` 清单 `holes[]` + `holeCount`/`holePositionCount`，含孔型/规格/深度/螺纹深度/沉孔/孔位，`holes:false` 可跳过）
- `view` — 四标准视角拼看板（`views` `path` 可省，省则自动落默认 shots 目录并回 `autoPath`；`width` `quality` `annotate` `title` `cols`，带剖切；回包 `timing` 分阶段耗时，含 `resolveMs`/`geometryMs`/`gateMs`/`prepMs`/`shotMs`/`restoreMs`/`geometryDiagMs`/`dirtyCheckMs`/`totalMs`，`timing.look.views[]` 有逐视角 `captureMs`/`cellMs` 与 `composeMs`）
- `section` — 剖面（`on`/`face_point_mm` `offset_mm` `rot_x_deg` `rot_y_deg` `reverse` `cap` `graphics_only` `zonal` `clear` `remove` `second` `third`）
- `capture` — 单视角截图（`view` `path`/`autoPath` `width` `out_width` `out_height` `hide_refs` `ref_kinds`；特写加 `zoom_features`；检查外观用 `bg`=dark/mid/light/#RRGGBB + `inspection:true`，拍完自动还原；结束恢复原选择集并回 `selectionRestored`，回包带 `dirty`/`documentDirty`/`dirtyBefore`/`dirtyAfter`/`needsSave`）
**其它**
- 装配/BOM/日志：`assembly` `interference` `bom` `study`；`motion`（运动算例：`action`=list/create/rotary_motor/linear_motor/calculate/results/validate/play/stop/export_avi，必带 `doc`）；`journal`（`run` `since` `tail` `only` / `source` `kind`；`source:"faults"` 只读故障诊断，参数 `hours` `op` `code` `tail` `runs`，回 `summary` / `failures` / `stepFailures` / `bridgeIssues` / `recentAlerts` / `dock`）`journal_mark`；`dfm_review`（支持 machining / sheet_metal / laser_cutting / 3d_printing / injection_molding / edm / turning，可传 `rule_packs` 自定义 JSON 规则包，报告回 `rulePacks` / `effectiveRules`）`dfm_profiles`（返回 9 个内置档位与规则包摘要）
  - `assembly action=mate`：对象 `{component,plane|face}`；**face 谓词 `kind/radiusMm/axis/normal/pointMm/centerMm/allowAnti/horizontal/pick` 全部用组件局部坐标（mm），组件被翻转/旋转后要按局部坐标换算**（圆柱 `pointMm` 取轴线上的任意点，如行星架 r=3.0 销取局部 z=12；平面 `pointMm` 取平面上任意一点；均按到轴线/平面的距离 ≤0.1 mm 判定）；`mate` 回包 `faceMatches.a/b` 回显实际命中面（类型/半径/轴点/中心）、`candidateCount`/`ambiguous`/`candidates`。普通 mate 建完后做后置校验（配合数 +1、类型/引用组件、固定件/非目标件位移旋转、平面距离/平行度、已满足目标却跳解），不满足会删本次新配合、恢复快照并报 `MATE_POSTCHECK_FAILED`（`data.rollback` 给删除与恢复结果，`data.suggestions` 提示重试 align/flip），绝不 `ok:true` 后落盘；`type` 含 `angle`、限位 `limit_angle`（需 `min_angle_deg`/`max_angle_deg`，可选 `angle_deg`，`flip`=翻转尺寸）与齿轮运动配合 `gear`（a/b 必须各给圆柱面 `{face:{kind:"cylinder",radiusMm:...}}`，必填 `driver_teeth`/`driven_teeth` 或 `teeth_a`/`teeth_b`，`reverse`/`flip` 写 `IGearMateFeatureData.Reverse`；至少一个组件可动，a/b 同组件/非圆柱面/双固定会在建配合前拒绝，回读齿数比/Reverse/引用组件不符会删掉新建坏特征再报 `MATE_FAILED`）。**SW2024 实测**：`AddMate5(kind=10)` 传 `(driver=20, driven=40)` 回读 `GearRatioNumerator=40 / GearRatioDenominator=20`（方向互换，拒绝按字面比值硬判），standard `Reverse=False` 时 entity0→entity1 运动比为 `-Den/Num=-0.5`，`Reverse=True` 为 `+0.5`。
  - `assembly action=list`：除组件账外返回每组件 `positionMm`、顶层 `positionsMm` 映射与 `mates[]`（含 name/type/featureType/entities/suppressed），读不到时 `mateReadErrors`；`move`/`rotate` 的零位移/零角度直接回当前 `Transform2`（`noop:true`），不再走 `pose_delta`。`interference` 结束恢复原位姿及原选择集，回包带 `poseRestore`、`selectionRestored`、`dirty`。
  - `close`/`sw_forge_close`：实际参数只有 `doc/all/untitled/save/saveAs/outDir/force/launch`（没有 `discard`；丢弃改动用 `save:false`）。**脏文档必须显式传 `save`**：`save:true` 保存后关，`save:false` 丢弃改动直接关；未传 `save` 的脏文档拒绝关闭并报 `SAVE_REQUIRED`，不再静默落盘未验证状态。
  - `assembly action=gear_check`：`phase_mate` 必填，给现有角度配合名（写它的驱动尺寸 `D1@<phase_mate>`，不要直接改组件 Transform，直接改位姿不触发齿轮联动）；`phases_deg` 是绝对驱动角（度，最多 24 个），省略按 `[0, step, 2*step, ... samples*step]`（`step_deg` 默认 15，`samples` 默认 4）；`driver_component`/`driven_component` 省略时按齿轮配合 entity0/entity1 取。逐相位重读 `Parameter` 对象写值并 rebuild（复用旧的 `Parameter` 句柄可能静默不更新），从 `Transform2` 算带符号旋转向量核对运动比（`ratio_tolerance` 默认 0.01），同时跑干涉检查：相对基线新增组件对判失败，**late-bound 下干涉行 `components` 可能为空，此时按干涉对数量增量兜底**；结束恢复初始相位并核对两轮位姿漂移（`restore:false` 跳过）。齿轮推进 `D1` 正角度时驱动轮转角符号可能与直观相反（探针里 +15° 使 A 转 -15°），所以比值按实测带符号转角计算，不靠相位符号猜。
  - **齿轮配合定位坑（SW2024 late binding）**：同一装配里先建角度配合再建齿轮配合时，`MateGroup` 的 `GetFirstSubFeature/GetNextFeature` 只列出角度配合，`tree_items` 看不到 `MateGearDim`；但 `SelectByID2("<配合名>","MATE")` 能选中并 `GetDefinition` 回读。工具先查树，再按默认名 `齿轮配合N`/`GearMateN`/`Gear MateN` 探测；用户改过名且自动探测不到时显式传 `gear_mate`。干涉检查会污染同文档后续 `Select2` 选择状态，`gear_check` 应在建完所有配合后调用，检查后不要在同一个文档里紧接着建新配合。
  - `assembly` 位姿 5 个 action（均只作用于装配体，必带 `doc`）：`move`（`component` + 绝对 `x/y/z` 或相对 `dx/dy/dz` mm，固定件先 `float`；`dx:0` 之类零位移直接回当前位姿）/ `rotate`（`component` + `angle_deg`，`axis`=x/y/z/-x/-y/-z 默认 z，绕组件原点、装配坐标系右手法则；0°/360° 直接回当前位姿）/ `explode`（自动创建并显示爆炸视图；已有默认复用，`new_view:true` 强制新建，`show:false`/`collapse:true` 收拢，`view` 指定视图，`auto` 默认 true）/ `replace`（`component` + `path` 新件路径，`config`/`replace_all`/`reattach_mates`，校验位姿保持）/ `remove`（`component` 或 `components[]` 删组件，`EditDelete` 失败退 `DeleteSelection2(0)`）
- 开发闸 4：`dev_new` `dev_list` `dev_close` `dev_gate`

## 文档守卫与计划预检
2. **写操作一律显式带 `doc`**（代码强制）：`NewDocument` 出来的不一定是 `ActiveDoc`，别的会话一次 `status`/`capture` 就能把活动文档切走。`sketch_face`/`build`/`feat_*`/`hole_*`/`thread`/`surf_*`/`section`/`dimension`/`plane`/`axis`/`material`/`set_props`/`units`/`sheet_metal`/`assembly`/`param_*`/`combine`/`verify_delivery`/`save` 全给 `doc`（标题或路径），永不假设"活动文档是我那件"。
   - 四道闸（`packages/core/py/doc_guard.py`，派发点统一执行）：不带 `doc` → `DOC_REQUIRED`；裸名匹配多个已打开文档 → `DOC_AMBIGUOUS`（要全路径，别猜）；目标是 `SW_FORGE_WORK` 之外的件且盘上指纹（size+mtime）与上次确认不同 → `USER_DOC_UNCONFIRMED`，确认为同一件再加 `own_user_doc:true` 重发；目标身份（COM 当前 SW 实例 PID / 活动 configuration / `update_stamp`）与上次绑定不一致 → `SW_INSTANCE_MISMATCH`（常见于独立进程 `sw_com.rollback`/`sw_com.save` 改了同一件使 `update_stamp` 变化，或强杀/重启 SW 后重开同件导致 PID 变化；不自动改连前台或别的实例；确认目标无误后加 `rebind_doc:true` 重发，写成功后自动刷新绑定）。
   - 排查期可 `SW_FORGE_DOC_GUARD=off`；确认账本 `$SW_FORGE_WORK\doc-acks.json`（`SW_FORGE_DOC_ACKS` 可改），身份绑定账本 `$SW_FORGE_WORK\doc-bindings.json`（`SW_FORGE_DOC_BINDINGS` 可改）；读不到身份字段回 `SW_DOCUMENT_STATE_UNAVAILABLE`。
   - 计划两步提交（M2）：任意写 op 加 `plan:true` 先预检拿 `plan_digest`（文档守卫 + 开工卡预检 + 静态参数校验，不改模型/不保存），再同一 op、同一 args 去掉 `plan` 加 `plan_digest` 提交；参数、步骤顺序或目标文档（含 PID/configuration/update_stamp 身份）改动即 `PLAN_DIGEST_MISMATCH` 不执行。`plan` 与 `plan_digest` 不能同给，读 op 不能带；旧调用不带控制字段完全兼容。JS `sw_forge_build` / MCP `sw_build` 已带 `plan`/`plan_digest`，其余写 op 通过 `sw_op` / `/op` 通用可用。

## 临时件与试验预算
3. **建件即命名**：`new {name:"滚花螺母_v5"}` / `dev_new {name,purpose}` 当场 SaveAs 落盘——测试件落 `$SW_FORGE_WORK\tests\测试_<方向>_<NN>.SLDPRT`（`index` 可钉号），正式件 `名字_v<N>.SLDPRT` 落 `$SW_FORGE_WORK\out\`；重名回 `FILE_EXISTS`，换号。
4. **关件必须点名**：`close` 只认 `doc`；不点名且无 `all:true` → `NEED_TARGET`；白名单外参数名 → `BAD_REQUEST`。`delete:true` 只删 `$SW_FORGE_WORK\tests` 里的，别处 `NOT_TEST`。
5. **临时零件只走 `dev_*`**，不许裸 `new`。`dev_new` 过「试验预算闸」：`purpose` 必填（≤160 字）；每窗默认 4 件（`SW_FORGE_TEST_BUDGET`），超了 `TEST_BUDGET`；`force:true` 必附 `why`，每窗 2 次（`TEST_FORCE_CAP`）；开着 ≥4 件 `TEST_OPEN_PILE`；tests 遗留 ≥12 件 `TEST_PILE`；窗口 30 分钟闲置自动重开；账本 `$SW_FORGE_WORK\tests\_ledger.json`。被拦时按提示 `dev_gate {reset:true,note:"这一窗验什么"}`。
   - 相关 op：`dev_new` / `dev_list`（测试件、草稿、空壳、预算余量）/ `dev_close`（`doc,delete,stale,all`；`stale:true` 清掉没开着的 `测试_*.SLDPRT`）/ `dev_gate`（看 `allowNext`/`blockers`）。
   - 调参扫值：先量后算 → 同一件改参数 → 增开新件才记账。
   - Python 探针：`with sw_com.scratch_part(sw) as doc:`（进程级上限 `SW_FORGE_SCRATCH_LIMIT`=2，账本 `%TEMP%\sw-forge-scratch\open.json`；遗留由 `dev_list`/`sweep_scratch_docs` 清）。

## 结果判读与错误恢复
   - **日志只按需查**：实时监控/告警由 ForgeDock 客户端负责；Agent 不持续轮询、不另起后台监控，只在失败/超时或需要历史证据时查一次 `GET /log?n=50` / `journal` / `health_check`。要一次看近期故障全貌，用只读 `journal {source:"faults", hours:24}`（可加 `op` / `code` / `tail` / `runs`），别自己逐行扫 run 日志。
   - **按 op 定预算**：`status` 60 s、`build` 180 s、`inspect`/`feat_chamfer` 300 s、`save`/`assembly` 600 s（`GET /budgets?op=<op>`）。到点杀子进程，下次请求自动重启，文档与实体不丢。`TIMEOUT` 后先 `status` 看文档还在不在：`progress_age_sec` 小说明还在干活，件大就带 `args.budget_s` 重发；大说明真卡，按需 `GET /log?n=50` 查一次再决定 `/reload`。
   - **`FILE_LOCKED` 不可重试**：目标被别的进程占着时立即回，别带 `overwrite:true` 反复试——换文件名或先关占用程序。`DOC_NOT_OPEN` 会附当前打开清单。
   - **`view` 的 `views` 只有 9 个合法值**：`iso/front/back/left/right/top/bottom/trimetric/dimetric`（中英文别名都认）；`section`/`剖面`/`detail` 会 `BAD_REQUEST`（剖面用 op `section`，局部放大用 `drawing` 落位）。
   - **掉线别慌**：`SW_NOT_RUNNING`/`CHILD_DEAD` 带 `retryable:true` 与 `retry_hint`——前者重开 SW，后者原样重发（自动重拉子进程），都不用重启桥、不用改参数。`jobs.active` 看当下有没有在跑。
   - **`build` 外层失败透传**：任一步失败或原子回滚时外层直接 `ok:false`（`code`/`message` 为真实失败原因，`data` 保留 `failedStep`/`created`/`rolled_back`/`rollbackCheck` 等失败报告），只有全步成功才 `ok:true`；成批成功仍需看 `data.created`/`data.rolled_back` 确认每步落树。
   - **参数名严格**：`capture` 的 `out_width/out_height/hide_refs/ref_kinds`、`materials.list_all` 只认 snake_case（驼峰静默丢）；`build` 步骤键是 `op` 不是 `step`。参数不确定先 `Grep` 对应 op 函数里的 `args.get("…")` 或 `sw_describe_tool`。
   - **失败回包带 `recovery`**（T34，默认开，`SW_FORGE_RECOVERY_HINTS=0` 可关）：`{schema_version, error_kind, decision, retryable, max_retries, reasons}`，`decision` 只会是 `retry/fallback/replan/user_action/block/fail`，**只是建议，桥不会自动重发**。`POLICY_BLOCKED`/文档预算类恒 `block`；`TIMEOUT`/`OPERATION_TIMEOUT` 恒 `user_action`（先 `status`/`inspect` 确认再决定）；`BAD_REQUEST`/`DOC_REQUIRED`/`FILE_LOCKED` 是 `replan`（改参数或换路径）；`SW_COM_BUSY`/`CHILD_DEAD` 在 `max_retries` 内是 `retry`；能力缺口（`UNKNOWN_OP`/`NEEDS_VISION`/planned 等级）除 `replan` 外还附 `capability_gap`（`missing` 指缺哪个 op 或 `support_level:<等级>`）。保存类 `SAVE_PRECHECK_FAILED`/`EMPTY_OUTPUT`/`REBUILD_FAILED` 判 `replan`，不是"别再试"。
   - **写 op 回包带 `data.geom`**：`{features:[前,后],solids:[前,后],delta,ok,ms,probe_ms}`。`ok:false` = "op 说成功但特征树/实体数没按预期变"，同时带 `data.warning`。见 `geom.ok:false` 就别信 op 自己的 ok，去 `inspect`。开销 30–60 ms/op，`SW_FORGE_GEOM_ASSERT=off` 可关。
   - 扫描/阵列成功但体积没变会带 `warning` 或抛 `SWEEP_CUT_EMPTY`/`PATTERN_FAILED`/`MIRROR_EMPTY`/`NO_EDGE`。`check` 类 op 已有的自检别关（如 `drawing_dimension` 的 `expect_mm`）。
   - **`CONTOUR_NOT_CLOSED` 不是新故障，是闭合预检拦下的输入问题（T30，`85e86d9`）**：`extrude`/`cut`（含 `build` 的拉伸/切除步）写前读草图原始端点判闭合，不闭合直接回该错，`data` 带 `precheck/contour`（`openEndpointCount`/`openEndpoints` 前 8 个）。修法是把弧端点按圆心+设计半径归一化后重画，别用 `sketch_info` 的 3 位小数端点直接反写。覆盖范围目前只有拉伸/切除，`revolve`/`extrude_thin`/扫掠/放样仍可能落到 `COM_NULL`。
   - **`BODIES_NOT_INTERSECTING` 是 `combine` 写前连通性预检（T50，`85e86d9`）**：`add` 要全部实体连成一个连通分量，`subtract`/`common` 要每个工具体与主实体有正体积重叠；不满足时零改动报错，`data.connectivity` 给 `components`、`missingOverlaps`、`minCrossComponentBboxGapMm`、`closestCrossPair`。**没有跳过开关**，靠加长/加厚让零件产生正体积搭接来修。预检用 `IModeler.CheckInterference`，机器上取不到 early-bound 类型库时会降级放行，回包 `connectivityPrecheck.warning` 会写明。

### 运动算例 `motion`
- 只作用于装配体，必带 `doc`；`action`：`list`（巡检全部算例）/ `create`（`study`、`duration` 默认 4s）/ `rotary_motor`（`shaft_component`+`shaft_radius_mm` 或 `shaft_face`、`rotor_component`+`rotor_radius_mm` 或 `rotor_face` 默认最大圆柱、`rpm` 默认 60、`motor_name`）/ `linear_motor`（`moving_component`、`direction_component`、可选 `direction_face`/`load_face`、`velocity` 默认 10、`motor_name`）/ `calculate`（`play` 默认 false）/ `results`（可给 `component` + `times`，采样 Transform2 转角与位移）/ `validate`（`expected_study_type`、`min_duration_seconds`、`min_motors`、`require_results`、`require_motion`、`component`）/ `play` / `stop` / `export_avi`（`path`，本机 SP0.1 的 `SaveToAVI` 恒回 `saved:false`）。
- 本机实测：旋转马达 `AEMRotationalMotor`、线性马达 `AEMLinearMotor` 均可建并 `Calculate`；线性 `velocity=10` 实测位移 10000 mm/s（内部按 m/s 计）。结果采样以组件 `Transform2` 为准；`GetAngularVelocity`/`GetEulerAngles`/`GetCMPosition` 在本机 SP0.1 常全 0，不能单独当运动证据。未指定 `study` 时要求唯一或活动算例，多算例时必须点名。

### 撤销/重做 `undo` / `redo` 与文件重命名 `file_rename`
- `undo`/`redo` 是写操作，必须显式带 `doc`；`steps` 1–50，默认 1。SW2024 的 `EditUndo2`/`EditRedo2` 按 SolidWorks 自己的事务步进（一次只撤一个特征，依赖草图可能连带撤掉），空栈或超栈深**不抛异常、返回 None**，所以回包用前后快照给 `changed`；`changed=false` 时附 `NO_CHANGE` warning，不要把空栈当成功回退。
- 实机实测（40×30×10 凸台 + Ø10 深 4 切除）：撤销 1 步 → 特征 22→21、体积 11685.84→12000；再撤 1 步 → 19 特征、0 实体；空栈再撤 changed=false；重做对称恢复。不要用 `ClearUndoList` 清用户历史。
- `file_rename` 是纯离线磁盘动作，不连 SW：`source` + `target`（同卷改路径/换目录）或 `source` + `newName`（同目录改名），默认拒绝覆盖已有目标（`overwrite:true` 才覆盖），`dryRun:true` 只预检。SolidWorks 正开着目标件时 Windows 会拒绝改名并回 `FILE_LOCKED`；先在 SW 中关闭该件，再改名，之后按新路径打开。改名后若曾 `file_index refresh`，索引需再 refresh。
- `file_folder` 同样是纯离线真实目录操作：`root` 默认 `$SW_FORGE_WORK`，`path`/`to` 为 root 下相对路径；`create`/`rename`/`delete` 都可先 `dryRun:true` 预检。`delete` 只删空目录，非空回 `DIR_NOT_EMPTY` 并列出样本；目标已存在回 `DIR_EXISTS`，父目录不存在回 `DIR_NOT_FOUND`；越出 root / 绝对路径 / `..` / Windows 非法字符回 `BAD_REQUEST`。它不写 `.folders.json`，也不移动目录内文件；移动文件用 `file_rename`。

### 显示 / 截图 / 保存
- 整件图分辨率不足以判毫米级细节，要看局部就传 `zoom_features`（一个或多个特征名）；回包看 `zoomMode/zoomFeatures/zoomMissing/box`，出图后视角自动回 ZoomToFit。未命中自动退回 `ViewZoomtofit2` 并报 `zoomMissing`。
- `verify_delivery` 回执带 `timing` 分阶段耗时（`statHashMs`/`receiptLookupMs`/`memoryDiagMs`/`snapshotBeforeMs`/`closeMs`/`openMs`/`snapshotAfterMs`/`compareMs`/`afterDiagMs`/`restoreMs`/`persistMs`/`totalMs`）；`reopen:true` 加 `reuse_reopen_if_unchanged:true` 时，若盘上 sha256/size/mtime 与上次成功 reopen 回执一致则跳过重开并回 `reopenSkipped:true`/`reopenReuse`，默认 false 不改验证结论。`view` 出的是看板图（PNG/JPG）；视角名只是候选（`*Top` 可能上下颠倒、`*Isometric` 可能不自洽）→ 拿 bbox 主轴核对。出图前清选择集、关参考几何（改文档级显示会标脏，先拍完再 save）。
- 另存到「被 SW 占用过」的文件名会静默 `SAVE_FAILED`（先 `close doc=副本 save:false force:true` 再存；仍不行才关件杀 SW 重开）。
- `inspect`：`diag:auto`（默认，面数 >150 跳过并标 `skipped:true`，不是失败）；`diag:on` 强制跑（千面件极慢）；带缓存（同件二调 `cached:true`）；`features:false` 省 2.2 s；`holes:false` 跳过异型孔巡检（默认 true，`holes[]` 中 `positions` 为模型 mm；若标 `positionSpace:"sketch-local"` 则是拿不到草图变换时的局部坐标）；`timing` 分阶段定位慢在哪。千面件别逐步 `inspect`，用每刀 `removed_mm3` 求和验账。
- stdout 只许 JSON（调试打 `file=sys.stderr`）。

### Bug 上报包 `bug_report`（opOnly）
- 纯离线，不连 SolidWorks、不自动发信、不保存 SMTP 密码。`action=create` 收集 `title`/`description`/`steps`/`expected`/`actual`/`severity`/`component`/`op`/`errorCode`/`errorMessage`/`reporterEmail`，附环境、桥 `/health`（1 s 超时，不挡报告）、最近失败 op 与脱敏日志尾部。
- 产物落在 `$SW_FORGE_WORK\bugs\<bugId>\`：`report.md`、`report.json`、`bundle.zip`（脱敏日志在 `logs/`）、`bug_report.eml`、`mail.json`。日志里的盘符/UNC 路径、用户名、邮箱、`token`/`password`/`secret`/`api_key`/`Authorization`/`Bearer` 都会替换为 `<PATH>`/`<USER>`/`<EMAIL>`/`<REDACTED>`。
- `.eml` 带 `X-Unsent:1`，Outlook 等邮件客户端会当未发送草稿打开；收件人硬编码为 `BUG_MAIL_TO_DEFAULT`（当前 `lancelotbruce@users.noreply.github.com`，本机可用配置 `bug_mail_to` 或测试环境变量 `SW_FORGE_BUG_MAIL_TO` 覆盖，**工具入参不接受收件人**）。使用者自己的发件地址由邮箱客户端带出；`reporterEmail` 可选，填了会写进正文与 `Reply-To`，不填则正文留一行让使用者补填。
- 外部电脑没有配置 SMTP 也能用：先 `create` 生成 `.eml` 和 `bundle.zip`，再在邮件客户端打开 `.eml` 确认后发送；`openMail:true` 可尝试调系统默认邮件客户端打开（失败只回 `opened:false` 与提示，不影响报告生成）。`list` / `show` 查历史，`email` 可按已有报告重出 `.eml`（可补填 `reporter_email`）。
