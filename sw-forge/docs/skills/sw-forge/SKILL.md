---
name: sw-forge
description: 通过本地 MCP 连接器或本地 HTTP 桥驱动 SolidWorks 2024（建模、草图（含转换实体引用/等距）、特征、倒角、圆角、滚花、阵列、镜像、特征树核验、曲面、钣金、参数化、工程图、装配与配合、BOM、干涉、DFM、STL/STEP/PDF/DXF·DWG 导出、四视图看板、参考图对比）。用户要求实际用 SolidWorks 建模/出图/修改模型/检查模型，或查看 SW 当前文档状态时使用。首选 MCP 的 sw_* 工具；连接器没装才走 HTTP 桥。不含 DSH 插件安装与 SW 软件安装破解。
---

# sw-forge（豆包侧使用手册）

> 建模规范（条 1–12）已随 system prompt 每轮注入，条文源文件 `D:\DSH-MODELING\AGENTS.md`，本文件只讲工具怎么用。
> 实现内幕、参数个数、设计取舍见 `docs/skills/sw-forge/NOTES-internals.md`（不在装机件里）。
> 目录：`SW_FORGE_HOME` = 仓库 sw-forge 目录；`SW_FORGE_WORK` = 数据目录（默认 `%LOCALAPPDATA%\sw-forge`）；两者可写配置文件 `%APPDATA%\sw-forge\config.json`。

## 入口

### 首选：豆包自定义连接器（MCP）

`forge_mcp.py` 默认把全部 **109 个 op** 包成 **3 个 `sw_*` 工具**（3 个发现网关入口，工具列表更短；旧 8 个入口仍可直接 `tools/call` 直呼，`SW_FORGE_MCP_DISCOVERY=full` 可回退旧 8 工具直出）。客户端托管 STDIO，不用端口、不用自启。
配置：命令填本机 Python 绝对路径，参数填 `$SW_FORGE_HOME\packages\core\py\forge_mcp.py`，或直接填安装器生成的 `sw-forge-mcp.cmd`；日志 `$SW_FORGE_WORK\logs\forge_mcp.log`。

| 工具 | 干什么 |
|---|---|
| `sw_search_tools` | 工具发现：用中英文关键词搜索 8 个旧 MCP 工具 + 全部 op（含离线工具），回 `name`/`kind`/`description` 与调用提示；`limit` 1–30、`kind=all/tool/op` |
| `sw_describe_tool` | 查看某个工具或 op 的用途与参数 schema / 调用示例（旧工具名、op 名、网关名都认）；未知名字回 `UNKNOWN_TOOL` + 候选建议 |
| `sw_call_tool` | 统一调用：`name` 给旧 MCP 工具名或任意 op 名（如 `feat_fillet` / `file_index` / `delivery_audit`），`arguments` 传参数对象；旧工具名/op 名也可直接 `tools/call` 直呼 |

旧 8 个直呼入口（默认不在 `tools/list`，但仍可直接 `tools/call`，或用 `SW_FORGE_MCP_DISCOVERY=full` 直出）：

| 工具 | 干什么 |
|---|---|
| `sw_status` | 开工第一调：SW 在不在、pid、开着哪些文档、预算余量 |
| `sw_doc` | `action=list/new/open/close/save/export/inspect`（new 只建空白零件） |
| `sw_build` | 建模主入口：`steps[]` 只认 sketch/plane/extrude/cut/revolve/loft/sweep；extrude/cut 可带 `thin`；`atomic=true` 失败回滚；两步提交先 `plan:true` 预检拿 `plan_digest`，再原样带 `plan_digest` 提交 |
| `sw_feat` | `op=fillet/chamfer/shell/mirror/pattern/helix/hole/hole_wizard/draft/edit/project_curve/pick/split_line/sweep_cut/axis/flex/suppress/unsuppress`；其余特征走 `sw_op` |
| `sw_param` | `action=dimension/list/set/equation/config/check` |
| `sw_view` | `action=view`（看板）/ `capture`（单视角抓拍，可带 `zoom_features`）/ `section`（剖面是显示态不是特征） |
| `sw_measure` | `action=props/inspect/census`；验证顺序：实体数 → 体积 → bbox → 画面 |
| `sw_op` | 兜底：任意 op 名 + 参数，109 个全覆盖；写 op 同样认 `plan`/`plan_digest` 两步提交 |

- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 连接器页「重新启动」，别再开一个；仍报就清掉 `%TEMP%\sw_forge_mcp.lock` 里遗留的 `python forge_mcp.py` 再重启。
- 连接器页按钮点了不刷新、红标「运行失败」是客户端怪癖：请求其实已发出，点「重新启动」即恢复。

### 兜底：本地 HTTP 桥

地址 `http://127.0.0.1:<端口>`（仅回环，默认 47901，实际端口见 `$SW_FORGE_HOME\tools\sw-forge-bridge\.bridge-port`）；能力代码 `$SW_FORGE_HOME\packages\core\py`；桥本体 `$SW_FORGE_HOME\tools\sw-forge-bridge\swd.py`；CLI `sw`（`%SW_FORGE_WORK%\bin\sw.cmd`，或 `& pwsh -NoProfile -File "$env:SW_FORGE_HOME\tools\sw-forge-bridge\sw.ps1" -Up`；`sw health` / `sw ops` / `sw reload`）。**别**用 `pwsh -File sw.ps1 <op>` 做连续调用（每进程多 1.5 s）。

```powershell
function SW {
  param([string]$Op, [string]$ArgsJson = '{}')
  $bytes = [Text.Encoding]::UTF8.GetBytes((@{ op = $Op; args = ($ArgsJson | ConvertFrom-Json) } | ConvertTo-Json -Depth 20 -Compress))
  Invoke-RestMethod -Uri 'http://127.0.0.1:47901/op' -Method Post -Body $bytes -ContentType 'application/json; charset=utf-8'
}
SW 'census'
SW 'view' '{"views":["front","top","right","iso"],"path":"E:\\Temp\\v.png"}'
```

- 进度看 `GET /health` 的 `op` 块（`name/reqId/elapsedSec/progress_age_sec/signalCount/progress_stalled`），别轮询 `/op` 猜。`progress_stalled=true` 只是报告（默认 180 s 无输出，`SW_BRIDGE_NO_PROGRESS_SEC` 可调），不杀不超时。
- **长 op 的 `/op` 回包是受理包** `{"ok":true,"pending":true,"jobId":"…","data":null}` → `GET /job?jobId=…&wait=N` 取 `data.result`。调用方先判 `pending` 再判 `ok`，否则会把"受理"当"完成"。
- 超时默认 900 s；长任务（`study`、装配重建）请求体加 `"timeout":1800`。

## 铁律（硬性）

1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局，并发会让圆角加错边）。这个 SW 不只你在用：面板、宿主、别的会话都会发 `status`/`capture`，会改活动文档、也会让你排到 `BUSY`，不是桥故障。
2. **写操作一律显式带 `doc`**（代码强制）：`NewDocument` 出来的不一定是 `ActiveDoc`，别的会话一次 `status`/`capture` 就能把活动文档切走。`sketch_face`/`build`/`feat_*`/`hole_*`/`thread`/`surf_*`/`section`/`dimension`/`plane`/`axis`/`material`/`set_props`/`sheet_metal`/`assembly`/`param_*`/`combine`/`verify_delivery`/`save` 全给 `doc`（标题或路径），永不假设"活动文档是我那件"。
   - 四道闸（`packages/core/py/doc_guard.py`，派发点统一执行）：不带 `doc` → `DOC_REQUIRED`；裸名匹配多个已打开文档 → `DOC_AMBIGUOUS`（要全路径，别猜）；目标是 `SW_FORGE_WORK` 之外的件且盘上指纹（size+mtime）与上次确认不同 → `USER_DOC_UNCONFIRMED`，确认为同一件再加 `own_user_doc:true` 重发；目标身份（COM 当前 SW 实例 PID / 活动 configuration / `update_stamp`）与上次绑定不一致 → `SW_INSTANCE_MISMATCH`（不自动改连前台或别的实例；确认写当前目标加 `rebind_doc:true` 重发，写成功后自动刷新绑定）。
   - 排查期可 `SW_FORGE_DOC_GUARD=off`；确认账本 `$SW_FORGE_WORK\doc-acks.json`（`SW_FORGE_DOC_ACKS` 可改），身份绑定账本 `$SW_FORGE_WORK\doc-bindings.json`（`SW_FORGE_DOC_BINDINGS` 可改）；读不到身份字段回 `SW_DOCUMENT_STATE_UNAVAILABLE`。
   - 计划两步提交（M2）：任意写 op 加 `plan:true` 先预检拿 `plan_digest`（文档守卫 + 开工卡预检 + 静态参数校验，不改模型/不保存），再同一 op、同一 args 去掉 `plan` 加 `plan_digest` 提交；参数、步骤顺序或目标文档（含 PID/configuration/update_stamp 身份）改动即 `PLAN_DIGEST_MISMATCH` 不执行。`plan` 与 `plan_digest` 不能同给，读 op 不能带；旧调用不带控制字段完全兼容。JS `sw_forge_build` / MCP `sw_build` 已带 `plan`/`plan_digest`，其余写 op 通过 `sw_op` / `/op` 通用可用。
3. **建件即命名**：`new {name:"滚花螺母_v5"}` / `dev_new {name,purpose}` 当场 SaveAs 落盘——测试件落 `$SW_FORGE_WORK\tests\测试_<方向>_<NN>.SLDPRT`（`index` 可钉号），正式件 `名字_v<N>.SLDPRT` 落 `$SW_FORGE_WORK\out\`；重名回 `FILE_EXISTS`，换号。
4. **关件必须点名**：`close` 只认 `doc`；不点名且无 `all:true` → `NEED_TARGET`；白名单外参数名 → `BAD_REQUEST`。`delete:true` 只删 `$SW_FORGE_WORK\tests` 里的，别处 `NOT_TEST`。
5. **临时零件只走 `dev_*`**，不许裸 `new`。`dev_new` 过「试验预算闸」：`purpose` 必填（≤160 字）；每窗默认 4 件（`SW_FORGE_TEST_BUDGET`），超了 `TEST_BUDGET`；`force:true` 必附 `why`，每窗 2 次（`TEST_FORCE_CAP`）；开着 ≥4 件 `TEST_OPEN_PILE`；tests 遗留 ≥12 件 `TEST_PILE`；窗口 30 分钟闲置自动重开；账本 `$SW_FORGE_WORK\tests\_ledger.json`。被拦时按提示 `dev_gate {reset:true,note:"这一窗验什么"}`。
   - 相关 op：`dev_new` / `dev_list`（测试件、草稿、空壳、预算余量）/ `dev_close`（`doc,delete,stale,all`；`stale:true` 清掉没开着的 `测试_*.SLDPRT`）/ `dev_gate`（看 `allowNext`/`blockers`）。
   - 调参扫值：先量后算 → 同一件改参数 → 增开新件才记账。
   - Python 探针：`with sw_com.scratch_part(sw) as doc:`（进程级上限 `SW_FORGE_SCRATCH_LIMIT`=2，账本 `%TEMP%\sw-forge-scratch\open.json`；遗留由 `dev_list`/`sweep_scratch_docs` 清）。
6. **参数不确定就查源码**：`Grep` 该 op 函数里的 `args.get("…")`（op 名 = 函数名）。`capture` 的 `out_width/out_height/hide_refs/ref_kinds`、`materials.list_all` 只认 snake_case（驼峰静默丢）。`build` 步骤键是 `op` 不是 `step`。
7. **结果判读**：回包 `{ok,data,ms}` 或 `{ok:false,code,message,ms}`；`build` 步骤级失败外层仍 `ok:true`，看 `data.ok`/`created`。出错先看 `code` 再 `message`，别原样重试。
   - **按 op 定预算**：`status` 60 s、`build` 180 s、`inspect`/`feat_chamfer` 300 s、`save`/`assembly` 600 s（`GET /budgets?op=<op>`）。到点杀子进程，下次请求自动重启，文档与实体不丢。`TIMEOUT` 后先 `status` 看文档还在不在：`progress_age_sec` 小说明还在干活，件大就带 `args.budget_s` 重发；大说明真卡，`GET /log?n=50` 再决定 `/reload`。
   - **交付要有回执**：`save`/`export` 回包带 `receipt={local_copy,size,mtime,sha256}`，交付时把 `sha256` 一起报。`hash=false` 可关；>512 MB 跳过并标 `sha256_skipped`。
   - **`FILE_LOCKED` 不可重试**：目标被别的进程占着时立即回，别带 `overwrite:true` 反复试——换文件名或先关占用程序。`DOC_NOT_OPEN` 会附当前打开清单。
   - **`view` 的 `views` 只有 9 个合法值**：`iso/front/back/left/right/top/bottom/trimetric/dimetric`（中英文别名都认）；`section`/`剖面`/`detail` 会 `BAD_REQUEST`（剖面用 op `section`，局部放大用 `drawing` 落位）。
   - **SW 窗口碍事就 `win_frame`**（只走 op）：`{action:"hide"}` 藏主框架（粘住，`dev_new` 后会再藏）、`{action:"show"}` 按原状态放回、`{action:"status"}` 查现状。`view`/`capture` 用 SaveBMP，不受隐藏影响。
   - **掉线别慌**：`SW_NOT_RUNNING`/`CHILD_DEAD` 带 `retryable:true` 与 `retry_hint`——前者重开 SW，后者原样重发（自动重拉子进程），都不用重启桥、不用改参数。`jobs.active` 看当下有没有在跑。
   - **COM 批量刷新（M4，自动）**：`run_op` 在 handler 内自动置 `ISldWorks.CommandInProgress=True` 合并刷新，写 op 同时暂停 `IModelView.EnableGraphicsUpdate` 并在退出恢复重绘；无需调用方加参数。外部已占用标志/已暂停视图时不抢。正常/异常退出自动恢复并回读；`SW_COM_RESTORE_FAILED` / `SW_COM_BATCH_FAILED` 不可重试。桥超时强杀子进程后标志可能遗留 True，下一个子进程 `connect()` 会按 `$SW_FORGE_WORK\logs\com-batch-active.json`（`SW_FORGE_COM_BATCH_FILE` 可改）自动恢复并回读，`status` 即可触发；排查开关 `SW_FORGE_COM_BATCH=0` / `SW_FORGE_COM_PAUSE_GRAPHICS=0`。文件生命周期/视口/运动/工程图 op 不进批量。
   - **写 op 回包带 `data.geom`**：`{features:[前,后],solids:[前,后],delta,ok,ms,probe_ms}`。`ok:false` = "op 说成功但特征树/实体数没按预期变"，同时带 `data.warning`。见 `geom.ok:false` 就别信 op 自己的 ok，去 `inspect`。开销 30–60 ms/op，`SW_FORGE_GEOM_ASSERT=off` 可关。
   - 扫描/阵列成功但体积没变会带 `warning` 或抛 `SWEEP_CUT_EMPTY`/`PATTERN_FAILED`/`MIRROR_EMPTY`/`NO_EDGE`。`check` 类 op 已有的自检别关（如 `drawing_dimension` 的 `expect_mm`）。
   - **开工卡回执**：每次几何写 op / save 的回包带 `data.card`（`mode`/`card`/`part`/`expectSolids`/`actualSolids`/`softMissing`）。`mode=warn` 只是提醒，缺卡也照常执行；`mode=on` 时缺卡回 `NO_WORK_CARD`、实体数与卡不符回 `MULTI_SOLID_VIOLATION`（save 在写盘前就拒）。卡文件 `$SW_FORGE_WORK\cards\<文档名>.json`，必填 `part`/`solidCount`/`features`；开关 `SW_FORGE_CARD_GATE`（off/warn/on，默 warn）。持久设置写 `%APPDATA%\sw-forge\config.json` 的 `card_gate`（swd 起子进程时转成该环境变量，环境变量已设时优先）；当前 `card_gate=on`。装配体无 Part 的实体口径（`geom.solids=-1`）不参与实体数比对。
8. **改代码后**：改 `packages\core\py\*.py` → `POST /reload`（或 `sw.ps1 -Reload`），下一次 op 自动重建子进程。**改桥本体 `tools\sw-forge-bridge\swd.py` 不归 reload 管**，必须 `sw.ps1 -Down` 再 `-Up`。`reload` 前看 `health.op.name`：有 job 在跑会回 409，不要 force、不要连发。reload 后先跑 `pwsh -NoProfile -File scripts\golden-regression.ps1`（六条链约 25 s），PASS 再继续。stderr 落 `$SW_FORGE_WORK\logs\sw-bridge-stderr.log`；桥层事件 `journal source=bridge`。新 op 往 `ops_*.py` 加 `@op` 函数，`/ops` 自动扫出；加完跑 `python scripts\contract.py --sync` 同步计数（`--check` 应回 OK）。
9. 每轮任务开工/收尾各打一条 `journal_mark {note:"…"}`。
10. **基准面节制**：已有零件的实体面上画草图优先 `sketch_face`（`face_point_mm`+`face_normal`，不新增基准面）；孔位/凹槽/凸台等能落在现有平面或端面上的，不要在基准面上重画。确需悬空或特定角度平面才用 `plane`，并复用已有基准面；禁止为试探、读轴向、调试观察批量建面，工作件不留无用基准面。
11. **特征语义规范**：倒角用 `feat_chamfer`、圆角用 `feat_fillet`、阵列/镜像用 `feat_pattern`/`feat_mirror`；禁止用旋转切除、扫描切除、放样冒充标准特征。简单通孔允许圆草图拉伸切除，标准孔/螺纹孔优先孔工具。非标准修形须单独命名并注明用途，不得占用"倒角/圆角"名称。保存/导出前自动跑 `audit_feature_semantics`，违规回 `FEATURE_SEMANTIC_VIOLATION`，不得用 `skip_feature_audit` 绕过。

## op 速查（109 个）

**查证（ops_lookup，1）**
- `lookup_api` — 离线查证 SolidWorks API 签名/枚举常量（工具 `sw_forge_lookup_api`）：`interface`+`member` 精确查，`query` 英文/中文任务词搜候选（多候选不猜），不连 SW、不占实机窗口

**测量（ops_measure，1）**
- `measure` — 离线 STL 测量四合一（工具 `sw_forge_measure`，不连 SW、不占实机窗口）：`kind=angle`（`aDir`/`bDir`、`aPoints`/`bPoints` 或 `aProbe`/`bProbe` + `meshA`/`meshB` 最近面法向，返回 angleDeg/acuteDeg/supplementDeg/直线距离/公法线/交点）；`kind=gap`（`meshA`+`meshB` 两网格最近距离与 pointA/pointB）；`kind=thickness`（`from`+`direction` + 1~2 个网格，返回材质段/间隙/最薄壁厚，25 探针投票）；`kind=closest`（`mesh`+`point`/`points` 点到网格最近点）。SolidWorks 文档先 `sw_forge_export` 出 STL；不水密网格会带 warnings

**标准件（ops_library，1）**
- `library_part` — 本地标准件实体库 99 规格/14 族（工具 `sw_forge_library_part`）：`op=list` 按 family/query 检索；`op=get` 看参数/datums/bbox/双 LOD 路径；`op=import` 校验 SHA-256 后复制 STEP/STL 到工作目录（默认 `$SW_FORGE_WORK/library_imports`，可给 `outDir`/`part`/`format=step|stl`/`lod=fit|visual`），不连 SW、不占实机窗口

**离线文档索引 / 文件重命名 / 交付审计（core，3）**
- `file_index` — 只读文档/模型组织（工具 `sw_forge_file_index`，D6）：`action=list/search/refresh/index`，`root`、`query`、`extensions`（`["*"]` 全扫）、`limit`、`recursive`、`includeHidden`、`includeDirs`、`indexFile`；`refresh` 原子写默认 `$SW_FORGE_WORK/doc-index.json`，不改名不移动源文件，不连 SW
- `file_rename` — 文件级重命名/同卷移动（工具 `sw_forge_file_rename`，D6，纯离线）：`source` + `target` 或 `source` + `newName`；`overwrite` 默认 false（不静默覆盖），`dryRun` 只预检；返回改名前后路径/大小/`renamed`/`contentUnchanged`/`sourceStillExists`。文件被 SW 占用时报 `FILE_LOCKED`，关闭后再试；目标已存在报 `FILE_EXISTS`
- `delivery_audit` — 交付审计 / 证据新鲜度（工具 `sw_forge_delivery_audit`，G5）：`action=audit/affected/retire/unretire`、`run`、`reason`（retire 必填）；纯读录制流水账，检查最后一次几何变更后的 save/export/inspect/view 是否新鲜、近期失败 op 与 verdict，**S4 起含 `fresh_verify`**（最后几何/导出之后须有成功 `verify_delivery`，且盘上 size/sha256 与核验回执一致，否则 `DELIVERY_STALE`）；退役元数据写日志目录 `retired-runs.json`（不删除原 run），不连 SW

**交付证据链（core，1）**
- `verify_delivery` — 交付证据核验（S4，只有 op 走 `sw_op`，写 op 必带 `doc`，仅零件）：`path`（省略=当前文档，须在最近 run 找到该路径 save/export 回执）、`reopen`（默认 false；true 时关闭并重开 `.sldprt`）、`keep_open`（默认 true）、`rel_tol`、`bbox_tol_mm`、`diag`。先比对盘上 size/mtime/sha256 与回执（不符 `DELIVERY_STALE`，无回执 `DELIVERY_RECEIPT_MISSING`）；重开时文档脏会拒绝，重开后比对体积/bbox/实体数/建模特征数/特征总数/待重建/特征错误/geometry_diag，不符 `DELIVERY_GEOMETRY_MISMATCH`，并写 `$SW_FORGE_WORK/logs/verify-receipts.json`。实机重开约 26–27 s，超 25 s 窗口会回 `pending`，按 jobId 轮询 `/job` 取结果，不要重复提交

**撤销 / 重做（ops_history，2）**
- `undo` — 撤销建模步骤（工具 `sw_forge_undo`，D5，写操作必带 `doc`）：`steps` 1–50 默认 1；调 `IModelDoc2.EditUndo2(steps)`，返回前后快照（特征数/实体数/体积/包围盒/末端特征）、`changed`、`delta`、`geom`。空栈或非建模操作 SW 静默返回：`changed=false` + `NO_CHANGE` warning
- `redo` — 重做已撤销步骤（工具 `sw_forge_redo`，D5，写操作必带 `doc`）：`steps` 1–50；调 `IModelDoc2.EditRedo2(steps)`，返回快照与 `changed`/`delta`/`geom`；空栈时 `changed=false` + `NO_CHANGE` warning

**文档 / 视图 / 材料（ops_doc，23）**
- `status` / `census` — 状态 / 只读清点（文档数、空壳、未保存、分布）
- `new` — `type` `template` `name` `dir` `force`；`open` — `path` `lightweight` `readOnly`（默认可写）
- `close` — `doc` `all` `untitled` `save` `force`；`save` — `doc` `path` `overwrite`；`export` — STL/STEP/PDF
- `build` — 多步建模（`steps` `atomic`；M2 两步提交 `plan:true` 预检拿 `plan_digest` → 同 args 带 `plan_digest` 提交）；`inspect` — 质量属性/bbox/特征树/拓扑自检（`features` `diag`:auto/on/off，带 `timing`）
- `view` — 四标准视角拼看板（`views` `path` `width` `quality` `annotate` `title` `cols`，带剖切）
- `section` — 剖面（`on`/`face_point_mm` `offset_mm` `rot_x_deg` `rot_y_deg` `reverse` `cap` `graphics_only` `zonal` `clear` `remove` `second` `third`）
- `capture` — 单视角截图（`view` `path`/`autoPath` `width` `out_width` `out_height` `hide_refs` `ref_kinds`；特写加 `zoom_features`；检查外观用 `bg`=dark/mid/light/#RRGGBB + `inspection:true`，拍完自动还原）
- `dimension` — 草图驱动尺寸（`sketch` `annotate` `expect_mm`）
- `plane` — 基准面（`on` `distance_mm` `axis` `angle_deg` `flip` `mid` `parallel_to` `tangent_to` `through_mm` `at_mm` `curve` `point`）
- `axis` — 基准轴（`refs`）；`sketch_face` — 面上开草图（`face_point_mm` `face_normal` `entities` `constraints` `dimensions`）
- `sketch_lengths` — 草图段长求和 mm（`name`）
- `material` — 指派材料（`name` `database` `config`）；`materials` — 材料诊断（`database` `requested` `list_all`）
- `ref_geometry` — 参考几何显示开关（`action`:status/hide/show/set、`kinds`…）
- `get_props` / `set_props` — 读写自定义属性（`doc` `props`；存盘前写）
- `drawing` — 出工程图（`model` `paper` `layout` `views` `scale` `save`）

**纯图像参考（2，不碰 COM，依赖 Pillow）**
- `ref_trace` — 参考图→轮廓 mm 点（`image` `crop` `mode` `threshold` `polarity` `bg_tol` `component` `seed_px` `min_area` `connectivity` `scale` `origin_px` `flip_y` `offset_mm` `mirror_x` `smooth` `smooth_passes` `max_points` `out` `preview_out`）；`out` 单轮廓写 `[[x,y],…]` 可直接喂 `build`
- `ref_overlay` — 渲染图 vs 参考图三栏叠图 + 指标（`model` `ref` `out` `report_out`，各自 `*_crop`/`*_flip`/`*_rotate`/`*_mode`，`fit`:stretch/contain/cover；回 `iou` `dice` `precision` `recall` `aspect_diff_pct` `scale_aniso_pct`）

**窗口（1，Win32，不碰 COM）**
- `win_frame` — 隐藏/恢复 SW 主框架（`action`:status/hide/show，`show` 可带 `activate`）；状态文件 `%TEMP%\sw-forge-frame-state.json`

**工程图 / 国标（13）**
- `drawing_title`（`name` `code` `material` `scale`）；`drawing_annotate`（`types` `view` `allViews` `mergeSameDia` `diaToleranceMm` `markModel`）
- `drawing_section`（`view` `depthMm` `label` `reverse` `autoHatch` `notAligned`）；`drawing_export`（`format` `path` `overwrite`）
- 2D 标注链：`drawing_pick`（`view` `boxMm` `stepMm` `types` `resolve`）→ `drawing_dimension`（`a` `b` `kind` `expect_mm` `tol_mm`）→ `drawing_dimensions`（`action`:list/delete/move）
- `dwg_bom` / `dwg_read_bom` / `dwg_sheet`（`action`:list/new/activate）/ `dwg_detail_view`（`sheet` `view` `centerMm` `radiusMm` `placeMm` `scale` `label`）
- `gb_lookup`（`zone`+`d` 或 `keywayD`）/ `drawing_check`（`texts` `material` `keyway` `sections` `datums`，零依赖只判文字层）

**草图补缺（core，3）**
- `sketch_convert` — 转换实体引用（`faces` 面点 / `edges` 边点、`loops`:outer/inner/all、起头 `sketch`|`plane`|`face_point_mm`(+`face_normal`)、`edit`）；`sketch_offset` — 等距实体（`sketch` `distance` `flip` `both` `chain` `cap` `make_construction` `add_dimensions` `segments` `edit`）；`sketch_mirror` — 草图实体镜像（`about` `entities` `edit`）

**布尔运算（core，1）**
- `combine` — 实体布尔运算（D4，只有 op 走 `sw_op`，必带 `doc`，仅零件）：`operation`=add 合并 / subtract 差 / common 交（也认中文别名）；`main` 主实体（实体名或 1 起始序号，缺省取体积最大）、`tools` 工具体数组（缺省取其余全部实体）、`name` 可选改名。实机要点：`InsertCombineFeature` 首参吃 `swBodyOperationType_e`（Add=15903 / Subtract=15902 / Common=15901）；Add/Common 的 `MainBody` 须传空 DISPATCH、所有参与实体都放 `ToolVar`，Subtract 主实体走 `MainBody`、`ToolVar` 只放工具体。**坑**：Subtract 工具体与主实体完全不相交时 SW 仍建特征并把工具体吃掉但不减主实体 → op 按结果实体体积检测并回滚抛 `COMBINE_EMPTY`；Common 空交不建特征抛 `COMBINE_FAILED`（均无残留）。回包含前后实体数/体积、`bodiesAfter` 与 `geom` 断言。

**特征（feature，22）**
- `feat_pick` — 选面/边（`faces`[{point_mm,normal}] / `edges`[{origin_mm,direction_mm,radius_mm}]）
- `feat_fillet` / `feat_chamfer` — 倒圆/倒角（可直接吃 `edges[]`）；`feat_shell` `feat_draft`
- `feat_edit` — 编辑已有特征（`feature` + 至少一个：圆角 `radius`、倒角 `width`、拉伸/切除 `depth`、抽壳 `thickness`、旋转 `angle`；拔模 `angle`/`angle_deg`，单位度，范围 (0,90)，仅改拔模角，方向/中性面/拔模面需重建；圆顶 `height`/`height_mm`，单位 mm，仅改圆顶高度，反向/椭圆/目标面需重建；螺旋线/涡状线 `height`/`height_mm`、`pitch`/`pitch_mm`（mm）、`revolutions`/`revolution`/`rev`/`turns`（圈，>0），走 HelixFeatureData+ModifyDefinition，涡状线无高度只改 pitch/revolutions，仅支持 scope=current，单改派生量会切定义方式并保留一个既有量）；线性阵列 `count`/`instances`（整数≥2）+ `spacing_mm`/`spacing`；圆周阵列 `count`/`instances`（整数≥2）+ `total_angle_deg`/`angle_deg`/`angle`（度，(0,360]；等分模式下为总角度；方向/轴/翻转/等分/几何图案需重建）；异型孔向导 `HoleWzd` `size`（规格，走 ChangeStandard）/`diameter`/`depth`/`thread_depth`/`counterbore_diameter`/`counterbore_depth`/`countersink_diameter`/`countersink_angle`（及 `*_mm`/`_deg` 别名），走 `IWizardHoleFeatureData2`+`ModifyDefinition`，仅支持 `scope=current`，规格变更可能重命名特征并回 `featureAfter`，SW 可能限制 `thread_depth` 上限、回读不一致会回滚报 `EDIT_FAILED`）；`scope`=current/all/配置名（螺旋线/异型孔仅 current）、`dry_run`；写后回读+重建校验，失败恢复旧值；未接入类型报 `EDIT_NOT_SUPPORTED`；回包 `geometryChanged` 普通特征按体积/包围盒/质心，螺旋线另看参数变化，仅改螺纹深度等不改变实体孔形时另带 `definitionChanged:true`）
- `feat_mirror` — 镜像（`about`：别名/面名/{face_point_mm}，带预检）；`feat_pattern` — 线性/圆周（`feature` `features` `axis`…）
- `feat_helix`；`feat_sweep_cut` — 扫掠切除；`feat_dome` — 圆顶（`face_point_mm` `face_normal` `height_mm` `reverse` `elliptic`）
- `feat_flex` — 弯曲/锥削/扭曲/伸展（`type` `angle_deg` `bend_axis` `twist_axis` `pivot_mm` `left_trim_mm` `right_trim_mm`）
- `feat_project_curve`（`sketch`+`sketch2` 求交 / `face_point_mm`+`normal` 投面）；`feat_split_line`（`sketch` `faces`）
- 孔：`feat_hole`（`positions` `diameter_mm` `end` `depth_mm`）、`hole_std`（`type` `size` `fit` `positions`）、`hole_table`、`hole_wizard`（`type` `size` `end` `positions`）、`hole_wizard_table`
- 螺纹：`thread` / `thread_table` / `cosmetic_thread`（`edge_point_mm` `size` `standard` `standard_type` `end_type` `depth_mm` `note`）
- 清理/回读/改名：`feat_delete`（`names` `dry_run`；回 `removed`/`blocked`/`missing` 与前后特征数体积）；`feat_rename`（`renames:[{from,to}]`，名字不能含 `/ \ : ? * " < > |`；HoleWzd 顶层孔位草图也能改）；`sketch_cleanup`（清孤儿草图，`dry_run` 先看；HoleWzd 孔位草图已识别为被消耗）；`sketch_info`（只读回读草图图元：`sketch` → 每段 `from`/`to`/`lengthMm`/`construction`/`kind`/`radiusMm`/`centerMm` + `centerlines`/`bboxMm`，草图局部 mm）
- 压缩/解除：`feat_suppress` / `feat_unsuppress`（`names`/`name`、`scope` 默认 current 也支持 all/配置名/数组、`dry_run`；`doc` 必填；写后 `IsSuppressed2` 逐配置回读；文件夹/原点拒绝；失败按配置恢复 `before` 并回 `rolledBack`）；`inspect features:true` 每项带 `suppressed`，顶层带 `suppressedCount`

**钣金（1）**
- `sheet_metal` — `action`：`info` / `base_flange`（`sketch?` + `thickness_mm` 必填 + `radius_mm?` 默认=板厚，`reverse`，草图须封闭轮廓）/ `hem`（`hem_type` open/closed/teardrop/rolled/double、`position` inside/outside、`length_mm` `gap_mm` `angle_deg` `radius_mm` `miter_gap_mm`，选边用 `edge_point_mm` 或 `edge_index`）/ `flatten` / `fold`。铰链节豁口用普通 `cut`

**其它**
- 装配/BOM/日志：`assembly` `interference` `bom` `study`；`motion`（运动算例：`action`=list/create/rotary_motor/linear_motor/calculate/results/validate/play/stop/export_avi，必带 `doc`）；`journal`（`run` `since` `tail` `only` / `source` `kind`）`journal_mark`；`dfm_review` `dfm_profiles`
  - `assembly action=mate`：对象 `{component,plane|face}`；`type` 含 `angle` 与限位 `limit_angle`（需 `min_angle_deg`/`max_angle_deg`，可选 `angle_deg`，`flip`=翻转尺寸）
  - `assembly` 位姿 5 个 action（均只作用于装配体，必带 `doc`）：`move`（`component` + 绝对 `x/y/z` 或相对 `dx/dy/dz` mm，固定件先 `float`）/ `rotate`（`component` + `angle_deg`，`axis`=x/y/z/-x/-y/-z 默认 z，绕组件原点、装配坐标系右手法则）/ `explode`（自动创建并显示爆炸视图；已有默认复用，`new_view:true` 强制新建，`show:false`/`collapse:true` 收拢，`view` 指定视图，`auto` 默认 true）/ `replace`（`component` + `path` 新件路径，`config`/`replace_all`/`reattach_mates`，校验位姿保持）/ `remove`（`component` 或 `components[]` 删组件，`EditDelete` 失败退 `DeleteSelection2(0)`）
- 曲面 6：`surf_revolve` `surf_sweep` `surf_loft` `surf_fill` `surf_stitch` `surf_thicken`
- 网格 4：`mesh_import` `mesh_info` `mesh_compare` `mesh_to_surface`（封存不可用）
- 参数 5：`param_list` `param_set` `param_config` `param_equation` `param_check`（`param_set` 的 `scope=all`/配置名逐配置写入+回读，失败整批回滚；回包看 `results[].perConfig`、`rolledBack`、`rollbackFailed`）
- 开发闸 4：`dev_new` `dev_list` `dev_close` `dev_gate`

## 主题速查与坑

### 草图
- 实体 12 种：`line` `centerline` `rectangle` `circle` `arc` `ellipse` `polyline` `point` + `spline`（过点，`simulate_natural_ends`）、`spline_eq`（y=f(x)）、`spline_eq3`（首尾重合不算闭合轮廓，要补弦或拆两段）、`spline3`（只配 `on:"3d"`）。`ellipse` 写法 `{"type":"ellipse","center":[x,y],"major_radius":a,"minor_radius":b,"rotation_deg":θ}` 或 `center`+`major_point`+`minor_point`（SW2024 走 9 参 `CreateEllipse`）。
- 按参考图重建外形禁止用高密度 `polyline` 拟合：直边用 `line`、圆弧用 `arc`/`circle`、自由曲线用低控制点 `spline`、椭圆用 `ellipse`。样条会过冲，bbox 大千分之几。
- `sketch` 已统一关推理（`AddToDB`），弧走 10 参 `CreateArc`。`build` 的 `sketch` 步只认 front/top/right；已有零件的实体面上画草图一律优先 `sketch_face`；仅悬空自定义基准面才用 `sketch {on:"基准面N"}`，读不到报 `SKETCH_TRANSFORM_FAILED`。
- 别在草图里转图形（带实体件里会改形）：斜的靠 `plane` 建角度面再画轴对齐图形；`angle_deg=0` 会被拒，用 0.5。
- 草图阵列：`sketch` 步加 `pattern`，线性 `{"type":"linear","count_x":4,"spacing_x":20,"seeds":[2]}`，圆周 `{"type":"circular","count":4,"angle":360,"center":[0,0,0]}`；段数没涨抛 `SKETCH_PATTERN_FAILED`。
- 两个轮廓别放一张草图（`cut` 切不动，拆两张）。`FeatBox`/`Face2.GetBox` 对螺旋扫掠体虚胖，核对用 `GetTessTriangles`。
- **转换实体引用 / 等距**：`ISketchManager.ConvertEntities()` 本机空转，走 `sketch_convert`（内部 `SketchUseEdge3`）。`loops:"outer"` 默认外环、`"inner"` 只转内环、`"all"` 外+内（两次调用）；**没选中也返回 True，判成功只看 `added>0`**。草图态里 `SelectByID2 FACE` 只对与草图面平行/正对的面有效，垂直面改给 `edges`。等距：闭合环正数=外扩、负数内缩；`cap` 0 不封口/1 圆弧帽/2 直线帽；`make_construction` 是把源图元变构造线；新段插在列表前面，别按序号认新旧。

### 基准面 / 基准轴
- `axis {refs:["top","right"]}` → `基准轴1`（+Z），`nameVerified` 实读；`plane(axis=…)` 必须用真名。
- `plane` 常用组合：`mid:[{on:"top"},{face_point_mm:[0,0,0]}]` 中面；`parallel_to`+`through_mm` 过点平行；`tangent_to`+`at_mm` 相切；两参考不平行报 `NOT_PARALLEL`。**负偏移必须给 `flip:true`**，否则面贴原地。
- 绕轴转的轴必须落在基准面内：上视+Z 轴 90° 可成（n=(1,0,0)）；前视+Z 轴 90°/89° 一律 `REF_PLANE_FAILED`。
- `plane(curve, point)` 建的是 3D 草图面：`sketch`/`sweep` 能吃，`extrude`/`cut` 不认（改走角度面或 `feat_sweep_cut`）。

### 特征 / 阵列 / 镜像
- `feat_dome`：**选面必须 mark=1**，mark=0 静默空转（不报错、体积不变）；返回恒 Void，靠特征树前后差 + `Dome` 类型自证。圆顶会替代原平面，后续在其上切槽要画在独立基准面。
- `feat_flex`：枚举 0=bend 1=taper 2=twist 3=stretch（文档写反），`Angle` 弧度（参数收度）；`bend_axis`/`twist_axis` 须正交；先 `body.Select(False,1)`；`left/right_trim_mm` 是修剪面到 pivot 的精确距离（缺省用 `GetExtremePoint`），bend 360° 对 trim 极敏感，差 0.001 就出体积 0 的坏壳（`warning` 非空）；`GetPartBox` 虚胖不能算 trim。Flex 没有改参数 API，要改只能删了重建。
- 薄壁：`extrude`/`cut` 步加 `thin:true` `thickness` `thickness2` `thin_type`（one_direction/opposite/mid_plane/two_direction）`cap_ends`。**切除首参 `Sd` 必须 True**（one_direction）；改完类型要回读。壁长在哪侧由轮廓走向决定。
- `cut` 盲切默认**双向**：要单向必须 `one_way:true` 且自己给方向（cut 默认朝 −Z，与拉伸相反，要 +Z 加 `reverse:true`）。面上草图法向朝外，穿壁孔一律 `end:"through_all_both"`。键槽内边别与孔壁相切（让进 0.01 mm）。
- `feat_pattern`：线性方向给 `axis`（`x`/`y`/`z` 或三分量向量，默认 x）；圆周 `axis` 传参考轴名，留空自动建 Z 轴（Z 轴可被特征消耗，先查树）；`direction_name` 已废弃（仅兼容保留，不再传给 SW）；带修饰特征要写 `features:[…]`。圆周会从干净选择集重试（`attempts` 默认 3，回包 `patternAttempts`）：第 2/3 次才成 → 上一步留了脏选择集；次次 3 s+ 才空 → 几何自相交；母特征已阵过一次 → 三次全空但每次仅 120–180 ms。
  - `PATTERN_PRECONDITION`：按 `π·外接圆直径/count` 算每份弧长，`count≥8` 且弧长 < 0.3 mm 直接拒 → **参数本身不成立**，降 count、缩窄截面或改线性/镜像，别重试。
  - 母特征名打错回 `NOT_FOUND` 并列出可用实体特征，照清单抄名字。
- `feat_mirror`：`about` 不过质心抛 `SUSPECT_PLANE` 并给候选（`force:true` 或 `centroid_tol_mm`）；体积没变自动回滚抛 `MIRROR_EMPTY`；回包带 `volumeBeforeMm3/AfterMm3/DeltaMm3`、`newMirrors`。
- 多边：`feat_fillet`/`feat_chamfer` 吃 `edges:[{origin_mm,direction_mm,radius_mm}]`，一轮只出一个特征；没中抛 `NO_EDGE`。**射线必须从零件外朝内打**（从边中点沿 +z 会穿过整件命中对侧同一条边）。`feat_shell` 回 ok 恒真，判成功看 `inspect` 有无 `Shell`。`feat_draft` 的 `neutral` 可点选 `{point_mm,normal}`；`NO_FACE` 列最大 6 张面。

### 扫掠切除 / 螺旋 / 扭转
- `feat_sweep_cut`：`profile`（草图名）或 `profile_type:"circular"`+`circular_diameter_mm`；`path` 给草图或 `螺旋线/涡状线N`（含「螺旋线」自动走 `REFERENCECURVES`）；可选 `thin`+`thickness_mm`/`thin_type`、`merge_smooth`、`start_matching`/`end_matching`、`guides`（mark=8）、`twist`+`twist_angle_deg`。回包 `removed_mm3`（≤0 抛 `SWEEP_CUT_EMPTY`）。mark：(1,4) 失败退回 (0,0)；轮廓 mark=1、路径 mark=4。
- **实体轮廓本机不可用**（`InsertCutSwept5` 不建特征）→ 进 COM 之前就抛 `SWEEP_CUT_NO_SOLID_PROFILE`。改用草图轮廓：把实体截面边用 `sketch_convert` 投到草图再当 `profile`。
- `SWEEP_CUT_FAILED` 会列候选与三因（轮廓没闭合 / 轮廓不在路径起点或平面不垂直 / 路径断开或穿轮廓自相交）。失败会在件里留空草图，反复试会让特征树变乱。
- 扭转：路径草图必须**过主轴**（画在右视基准面上的竖线）；偏轴切线怎么扭都是直槽。判据：两端模型坐标落在主轴线上。
- 扫掠失败 `GetLastFeatureAdded` 会给旧特征（假阳性）→ 核对 `created[0].name` 是新名。`feat_helix` 的 `startPointMm` 不认 `start_angle_deg`，起点恒在 0°。

### 孔
- `hole` / `hole_std`（国标沉孔 `counterbore` GB/T 70.1、`countersink` GB/T 70.3 90°、`through`；`size=M3–M12`、`fit`）：多 `positions` 时通孔一张草图、沉孔一张草图，共 2 个切除特征。
- `hole_wizard`：五类孔（`counterbore` / `countersink` / `hole` / `tap` / `pipetap`）的 `through` / `through_both` / `blind` **全部走真 HoleWzd 向导**（`engine=toolbox-wizard`）；`through_both` 仅沉孔/普孔支持，`tap`/`pipetap` 仍只支持 `blind/through`。`type=hole` 默认紧固件 **356**（螺钉间隙，`size=M6`）；`355`（钻孔大小）/ `708`（暗销孔）的 `size` 必须 `Øx.x`（`6.6` / `Ø6.60` 自动归一为 `Ø6.6`，给 `M6` 报 `BAD_REQUEST`），`357`（螺纹钻孔）用 `M6`。柱/锥沉/普通孔可用 `fit`（`close/medium/loose`）以及显式 `cb_dia_mm`/`cb_depth_mm`/`cs_angle_deg` 覆盖标准值。`fallback` 默认 `true`，校验不过或建坏才回落几何等效（`engine=geometry-forced`）。`type=tap`（GB 螺纹孔）与 `pipetap`（锥管螺纹）支持 `end=blind/through` 真向导：`size`（M6 或 `Rc3/8`）、`depth_mm`、`thread_depth_mm`、`positions`/`face_point_mm`/`face_normal`、`fallback:false`；**盲孔底孔深必须 > 螺纹深**（相等触发 SW2024 坏分支）。回包看 `engine=toolbox-wizard`、`threadProps`、`feature`/`sketch` 名（均可用 `feat_rename` 改中文名）。**底层坑：柱/锥沉的钻尖角在 `HoleWizard5` Value5、普通孔在 Value2；`blind`/`through_both` 必须传 118°（弧度），`through` 保持 0，否则会切出与尺寸无关的恒定大块；`fit` 写 Value4（柱/锥沉）或 Value1（普通孔）。**建成后的 `HoleWzd` 统一用 `feat_edit` 编辑（`size`/`diameter`/`depth`/`thread_depth`/沉头字段，仅 `scope=current`；走 `IWizardHoleFeatureData2`+`ModifyDefinition`；改规格可能被重命名，回包带 `featureAfter`）。
- Toolbox 在不在：`(Get-Process SLDWORKS).Modules | ? ModuleName -match 'swtoolbox|swbrowser'`；`sw.GetAddInObject` 假阴性不可信；SW 启动 60–150 s。
- `cosmetic_thread`：`{"op":"cosmetic_thread","edge_point_mm":[6.1,20,0],"size":"M12x1.75"}` → 装饰螺纹线，体积/表面积不变。

### 工程图
- `drawing`：视图只认中文 `*前视/*上视/*右视/*等轴测`（英文名静默 None 且 0 s）；建完自动回图框（`viewFit`、`oversize`+`suggestedScale`）；`View.Position` 单位**米**，移完 `EditRebuild3` 再读 `GetOutline`。首次存盘可能很慢（>40 s 带 `slow:true`），二次毫秒级。
- 明细表/多图纸/局部放大：`dwg_bom`（`TopLevelOnly(2)` 出空表已拒绝）；BOM 归属靠 `GetSpecificFeature2().GetAnnotation().Owner`，已封装；`dwg_sheet {action:new}` 建完会 `SetScale`；`dwg_detail_view` 自动回压位置。锚点 `gb_a2` 落 (584,66)；新建图纸格式只有 (10,287)，回包 `anchorNote` 提示改 `useAnchorPoint=false` + `xMm/yMm`。多图纸后标题变「文件名 - 图纸N」，`doc` 传路径最稳。
- 2D 标注：`a`/`b` 传 `drawing_pick` 的行或 `{"index":3}`/`{"type":"EDGE","index":3}`（`kind=radius/diameter` 只给 `a`）；`expect_mm` 一定给（超 `tol_mm` 删刚建尺寸并抛 `DIM_VALUE_MISMATCH`）；两实体必须同源（`MIXED_ENTITY_SOURCE`）；同一条边选两次成不了垂直尺寸。坐标是列主序 3×4 + 比例。

### 剖面视图 `section`
- 显示态不是特征：体积/表面积/bbox 不变，判对错只有出图。
- `reverse=false`（默认）切掉基准面法向所指那一侧（可能切光整件，视需要加 `reverse:true`）。`on` 走基准面、`face_point_mm` 走实体平面；点在曲面上报 `NOT_PLANAR`。
- 剖完文档变脏：只看图就 `{"op":"section","args":{"remove":true}}` 再关。**别调 `GetFirstPlaneParameters()`**（一次即崩 SW）。

### 运动算例 `motion`
- 只作用于装配体，必带 `doc`；`action`：`list`（巡检全部算例）/ `create`（`study`、`duration` 默认 4s）/ `rotary_motor`（`shaft_component`+`shaft_radius_mm` 或 `shaft_face`、`rotor_component`+`rotor_radius_mm` 或 `rotor_face` 默认最大圆柱、`rpm` 默认 60、`motor_name`）/ `linear_motor`（`moving_component`、`direction_component`、可选 `direction_face`/`load_face`、`velocity` 默认 10、`motor_name`）/ `calculate`（`play` 默认 false）/ `results`（可给 `component` + `times`，采样 Transform2 转角与位移）/ `validate`（`expected_study_type`、`min_duration_seconds`、`min_motors`、`require_results`、`require_motion`、`component`）/ `play` / `stop` / `export_avi`（`path`，本机 SP0.1 的 `SaveToAVI` 恒回 `saved:false`）。
- 本机实测：旋转马达 `AEMRotationalMotor`、线性马达 `AEMLinearMotor` 均可建并 `Calculate`；线性 `velocity=10` 实测位移 10000 mm/s（内部按 m/s 计）。结果采样以组件 `Transform2` 为准；`GetAngularVelocity`/`GetEulerAngles`/`GetCMPosition` 在本机 SP0.1 常全 0，不能单独当运动证据。未指定 `study` 时要求唯一或活动算例，多算例时必须点名。

### 撤销/重做 `undo` / `redo` 与文件重命名 `file_rename`
- `undo`/`redo` 是写操作，必须显式带 `doc`；`steps` 1–50，默认 1。SW2024 的 `EditUndo2`/`EditRedo2` 按 SolidWorks 自己的事务步进（一次只撤一个特征，依赖草图可能连带撤掉），空栈或超栈深**不抛异常、返回 None**，所以回包用前后快照给 `changed`；`changed=false` 时附 `NO_CHANGE` warning，不要把空栈当成功回退。
- 实机实测（40×30×10 凸台 + Ø10 深 4 切除）：撤销 1 步 → 特征 22→21、体积 11685.84→12000；再撤 1 步 → 19 特征、0 实体；空栈再撤 changed=false；重做对称恢复。不要用 `ClearUndoList` 清用户历史。
- `file_rename` 是纯离线磁盘动作，不连 SW：`source` + `target`（同卷改路径/换目录）或 `source` + `newName`（同目录改名），默认拒绝覆盖已有目标（`overwrite:true` 才覆盖），`dryRun:true` 只预检。SolidWorks 正开着目标件时 Windows 会拒绝改名并回 `FILE_LOCKED`；先在 SW 中关闭该件，再改名，之后按新路径打开。改名后若曾 `file_index refresh`，索引需再 refresh。

### 离线测量 `measure` / 标准件库 `library_part` / 文件索引 `file_index` / 交付审计 `delivery_audit`
- 这些工具**只读文件/流水账、不连 SW、不占实机窗口**：`sw_forge_measure` 只吃 STL（SW 文档先 `sw_forge_export` 导 STL），`sw_forge_library_part` 只读随包标准件库；`sw_forge_file_index` 只读扫描目录/索引；`sw_forge_delivery_audit` 只读 `$SW_FORGE_WORK\logs` 的 run 流水账。
- `measure`：`kind=angle` 支持 `aDir`/`bDir`、`aPoints`/`bPoints`、`aProbe`/`bProbe`（+`meshA`/`meshB` 取最近三角面法向）；只给方向不给 origin 时直线锚在原点，回包 `anchoredAtOrigin`/warnings 会提醒。`kind=gap` 给 `meshA`+`meshB`（可选 `poseA`/`poseB` 四元数位姿）；`kind=thickness` 给 `from`+`direction`（`"+x"`/`"-x"`/向量）+ 1~2 网格，射线落在接缝/顶点时 25 探针投票会把命中线挪到微米级偏移并报 `nudgedMm`/`probeAgreement`；`kind=closest` 给 `mesh`+`points`（≤5000 点）或两网格。别忽视 `watertight=false` 与 warnings。
- `library_part`：99 规格/14 族 ISO/DIN 常用件。`op=list`（`family`/`query`/`limit`）→ `op=get`（看 `params`/`datums`/`bboxMm`/`volumeMm3`/`lods`）→ `op=import`（`specId`、`lod=fit|visual`、`format=step|stl`、可选 `part`/`outDir`；校验 SHA-256 后复制到 `$SW_FORGE_WORK/library_imports` 并回 `path`/`libraryRef`）。import 不自动开 SW：STEP 交给 `sw_forge_open`/`sw_forge_assembly`，STL 可直接给 `sw_forge_measure` 或 `mesh_import`。装配/检查默认用 `fit`，`visual` 只做显示（可能 `mode=alias-fit`）。
- `file_index`：默认扫 `$SW_FORGE_WORK` 与常用 CAD 后缀；`list/search` 实时只读扫描，`refresh` 把索引原子写到 `$SW_FORGE_WORK\doc-index.json`（可 `indexFile` / `SW_FORGE_DOC_INDEX`），`index` 查缓存索引。`extensions:["*"]` 可扫全部文件；隐藏目录默认跳过，`includeHidden:true` 才进；不修改/改名/移动源文件。
- `delivery_audit`：交付前跑 `action=audit`（默认最近 run，或给 `run` 子串）：以最后一次几何变更 op 为基准，检查其后 `save`（缺失/过期会阻断 `GEOMETRY_UNSAVED`）、`export`、`inspect`、`view` 是否新鲜、近期失败 op（`FAILED_OP_AFTER_GEOMETRY`）；S4 起 `fresh_verify` 以 `max(最后几何 seq, 最后导出 seq)` 为锚点，要求之后有成功且 verdict 为 pass/warn 的 `verify_delivery`，且盘上文件仍存在、size 一致、sha256 与核验回执一致，缺失/过早/哈希不符追加 `DELIVERY_STALE` blocker 并给 `verify_delivery` refreshHint；`affected` 只回需刷新的检查项与 `refreshHint`；`retire` 必须给 `reason`，只写 sidecar 元数据不删原文件，`unretire` 可恢复。
- `verify_delivery`：交付前生成可复核证据。`save hash=true`（或 export）拿回执后调用：`verify_delivery {doc, reopen:true}` 会关闭重开 `.sldprt`，比对待重建/特征错误/体积/bbox/实体与特征数，结果写入 `$SW_FORGE_WORK/logs/verify-receipts.json`；`reopen:false` 只核盘上文件与回执，不关文档。文档有未保存修改时拒绝关闭重开（先 `save`）。
- **版本门禁（M6）**：`forge_server._sw()` 连上后读 `RevisionNumber` 主版本，默认只放行已验收 `32`（SW2024 SP0.1）；其他版本回 `SW_HOST_VERSION_UNVERIFIED`（`blocked:true`、`retryable:false`、带 `retry_hint`）。确认兼容可临时设 `SW_FORGE_ALLOW_UNVERIFIED_SW=1`，长期支持改 `capabilities.py` 白名单或 `SW_FORGE_VERIFIED_SW_MAJORS`。

### COM 批量标志与写时暂停刷新（M4）

- 同步 op 自动用 `ISldWorks.CommandInProgress` 合并连续 COM 更新；写 op 期间暂停 `IModelView.EnableGraphicsUpdate`，结束/异常恢复并 `GraphicsRedraw2` 重绘。调用方无需传参，也没有新增工具/op。
- 排除清单：离线/文件生命周期/视口截图/剖面/运动/工程图等（如 `new`、`open`、`close`、`save`、`export`、`view`、`capture`、`motion`、`drawing*`、`dwg_*`）不批量；`status`、`inspect`、`census`、`param_*`、`build`、`feat_*` 等走批量。
- 超时遗留：桥硬杀子进程未走 `finally` 时，`$SW_FORGE_WORK\logs\com-batch-active.json` 保留；下一次子进程连接（任何 op，如 `status`）若写入 pid 已死，会把 `CommandInProgress` 复位为 False 并删 marker。若写入进程还活着则不碰。
- 排障开关：`SW_FORGE_COM_BATCH=0` 关批量、`SW_FORGE_COM_PAUSE_GRAPHICS=0` 只关写时暂停图形、`SW_FORGE_COM_BATCH_FILE` 改 marker 路径；恢复失败 `SW_COM_RESTORE_FAILED` / 进入失败 `SW_COM_BATCH_FAILED`，不自动重试。
- 实机 A/B（SW2024 SP0.1）：`param_set` 改 4 个尺寸中位 2.44→1.81 s（1.35×），`inspect{features:true}` 4.65→0.52 s（8.92×）；异常与 5 s 超时强杀后均自动恢复并回读 `CommandInProgress=False`。

### 显示 / 截图 / 保存
- 整件图分辨率不足以判毫米级细节，要看局部就传 `zoom_features`（一个或多个特征名）；回包看 `zoomMode/zoomFeatures/zoomMissing/box`，出图后视角自动回 ZoomToFit。未命中自动退回 `ViewZoomtofit2` 并报 `zoomMissing`。
- `view` 出的是看板图（PNG/JPG）；视角名只是候选（`*Top` 可能上下颠倒、`*Isometric` 可能不自洽）→ 拿 bbox 主轴核对。出图前清选择集、关参考几何（改文档级显示会标脏，先拍完再 save）。
- 另存到「被 SW 占用过」的文件名会静默 `SAVE_FAILED`（先 `close doc=副本 save:false force:true` 再存；仍不行才关件杀 SW 重开）。
- `inspect`：`diag:auto`（默认，面数 >150 跳过并标 `skipped:true`，不是失败）；`diag:on` 强制跑（千面件极慢）；带缓存（同件二调 `cached:true`）；`features:false` 省 2.2 s；`timing` 三段定位慢在哪。千面件别逐步 `inspect`，用每刀 `removed_mm3` 求和验账。
- stdout 只许 JSON（调试打 `file=sys.stderr`）。
