# sw-forge 参考：入口、桥、COM 行为与底层雷区

> 何时读：连接 MCP/HTTP 桥、reload/重启桥、COM 批量刷新、win_frame、版本门禁，或怀疑 SW API 静默空转/假阳性时。
> 主入口与硬约束见 ../SKILL.md；本文件保留迁出的完整参数与坑位，不删细节。

## 入口与桥的完整说明
## 入口

### 首选：豆包自定义连接器（MCP）

`forge_mcp.py` 默认把全部 **142 个 op** 包成 **3 个 `sw_*` 工具**（3 个发现网关入口，工具列表更短；旧 8 个入口仍可直接 `tools/call` 直呼，`SW_FORGE_MCP_DISCOVERY=full` 可回退旧 8 工具直出）。客户端托管 STDIO，不用端口、不用自启。
配置：命令填本机 Python 绝对路径，参数填 `$SW_FORGE_HOME\packages\core\py\forge_mcp.py`，或直接填安装器生成的 `sw-forge-mcp.cmd`；日志 `$SW_FORGE_WORK\logs\forge_mcp.log`（按需查询）。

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
| `sw_build` | 建模主入口：`steps[]` 只认 sketch/plane/extrude/cut/revolve/loft/sweep；extrude/cut 可带 `thin`；`atomic=true` 失败回滚；两步提交先 `plan:true` 预检拿 `plan_digest`，再原样带 `plan_digest` 提交 |
| `sw_feat` | `op=fillet/chamfer/shell/mirror/pattern/helix/hole/hole_wizard/draft/edit/project_curve/pick/split_line/sweep_cut/axis/flex/suppress/unsuppress`；其余特征走 `sw_op` |
| `sw_param` | `action=dimension/list/set/equation/config/check` |
| `sw_view` | `action=view`（看板）/ `capture`（单视角抓拍，可带 `zoom_features`）/ `section`（剖面是显示态不是特征）；`view`/`capture` 的 `args.section` 可选 true/`"auto"`/基准面名/对象（`"auto"` 取包围盒最短轴过中点自动剖切），自动开剖面→拍照→关闭剖面→恢复调用前视角/平移/缩放；`args.tint` 可选 true/`"faces"`/`"bodies"`/对象，拍前临时特征着色、拍完自动恢复原正式外观，回包 `section`/`tint` 给出 applied/restored |
| `sw_measure` | `action=props/inspect/census`；验证顺序：实体数 → 体积 → bbox → 画面 |
| `sw_op` | 兜底：任意 op 名 + 参数，142 个全覆盖；写 op 同样认 `plan`/`plan_digest` 两步提交 |

- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 连接器页「重新启动」，别再开一个；仍报就清掉 `%TEMP%\sw_forge_mcp.lock` 里遗留的 `python forge_mcp.py` 再重启。
- 连接器页按钮点了不刷新、红标「运行失败」是客户端行为：请求其实已发出，点「重新启动」即恢复。

### 兜底：本地 HTTP 桥

地址 `http://127.0.0.1:<端口>`（仅回环，默认 47901，实际端口见 `$SW_FORGE_HOME\tools\sw-forge-bridge\.bridge-port`）；能力代码 `$SW_FORGE_HOME\packages\core\py`；桥本体 `$SW_FORGE_HOME\tools\sw-forge-bridge\swd.py`；CLI `sw`（`%SW_FORGE_WORK%\bin\sw.cmd`，或 `& pwsh -NoProfile -File "$env:SW_FORGE_HOME\tools\sw-forge-bridge\sw.ps1" -Up`；`sw health` / `sw ops` / `sw reload`）。**别**用 `pwsh -File sw.ps1 <op>` 做连续调用（每进程多 1.5 s）。

```powershell
function SW {
  param([string]$Op, [string]$ArgsJson = '{}')
  $bytes = [Text.Encoding]::UTF8.GetBytes((@{ op = $Op; args = ($ArgsJson | ConvertFrom-Json) } | ConvertTo-Json -Depth 20 -Compress))
  Invoke-RestMethod -Uri 'http://127.0.0.1:47901/op' -Method Post -Body $bytes -ContentType 'application/json; charset=utf-8'
}
SW 'census'
SW 'view' '{"views":["front","top","right","iso"],"path":"C:\\Temp\\v.png"}'
```

- 进度看 `GET /health` 的 `op` 块（`name/reqId/elapsedSec/progress_age_sec/signalCount/progress_stalled`），别轮询 `/op` 猜。`progress_stalled=true` 只是报告（默认 180 s 无输出，`SW_BRIDGE_NO_PROGRESS_SEC` 可调），不杀不超时。
- **长 op 的 `/op` 回包是受理包** `{"ok":true,"pending":true,"jobId":"…","data":null}` → `GET /job?jobId=…&wait=N` 取 `data.result`。调用方先判 `pending` 再判 `ok`，否则会把"受理"当"完成"。2026-12-31 FloW 实测长任务 `save` 约 34–37s 才完成，期间不要重复提交；`health_checks` 的 `BRIDGE_JOB_PENDING` 用于提示仍在等待。
- 超时默认 900 s；长任务（`study`、装配重建）请求体加 `"timeout":1800`。
- **Python 脚本/自动化同步调用（2027-01-01 封装，2027-01-01 补补丁）**：`python scripts\sw_call.py --op <op> --args '<json>'`，或 `--file <json>`（单个 `{op,args[,allow_fail]}` / 数组 / stdin；批量默认首项失败即停，`allow_fail:true` 或 `--continue-on-error` 继续），也可 `from sw_call import call_op`。自动按 `--base-url`/`SW_FORGE_BRIDGE_URL`/`.bridge-port` 解析地址，`pending+jobId` 轮询 `/job` 取 `data.result`，遇 `BUSY`/`INSTANCE_BUSY` 按 `retryAfterSec`（缺省 5 s）在 `--max-wait` 内等待重试；等待超时分别回 `CLIENT_BUSY_TIMEOUT`/`CLIENT_WAIT_TIMEOUT`（后者带 `jobId`），均**不重复提交**原 op。支持请求体级 `--op-timeout`（`call_op(..., op_timeout=N)`，作为顶层 `timeout` 覆盖 op 表默认预算；桥当前若同时收到 `args.budget_s` 会优先取 `budget_s`）与桥短时预约 `--lease-holder`/`--lease-ttl`/`--lease-wait`（模块提供 `lease()` 上下文、`lease_acquire`/`lease_release`，批次全程携带 `leaseToken` 并在结束释放）。`scripts\hole_wizard_q3_common.py`、`regression_motion_linear_avi.py`、`regression_com_interfaces.py`、`regression_feat_rib_live.py`、`regression_hole_wizard.py`、`regression_save_precheck_live.py` 已统一改走该客户端，不再各自手写轮询。仅客户端封装、不新增 op；离线回归 `scripts\regression_sw_call_client.py`（12 项，假桥覆盖 pending/BUSY/超时/CLI/timeout/lease）。
- **超时不可盲重试；先回读实际效果（T11/T53，2026-12-28 V4 实机固化）**：`TIMEOUT`/`OPERATION_TIMEOUT`（`retryable:false`、`outcome:"UNKNOWN_OR_RUNNING"`、`requires_outcome_check:true`）只说明结果未知，**不等于未执行**（V4 `sketch_cleanup` 60s 超时实际已清 8 张；`feat_delete` 批量 8 名 180s 超时实际未删）。固定顺序：① `status` 看桥与文档/`updateStamp`/`progress_age_sec`；② **回读实际效果**：建模/清理类先 `inspect.treeHygiene`（孤儿草图、基准面、未引用参考几何），单特征/几何类用 `inspect`/`list_edges` 等，批量看回包 `batchId`/`results[]`（逐项 `status`=`deleted/failed/skipped/pending`、`skipReason`）/`completed[]`/`partial`/`stoppedEarly`/`remaining[]`/`pending` 并按结果续跑；`sketch_cleanup`/`feat_delete` 已短批化（`batchSize` 1–2、`budgetMs`/`time_budget_s`），续跑只传 `remaining`/`pending`，不重发整批；③ 若外部 COM/重启使目标身份变化，确认仍是同一件后带 `rebind_doc:true` **只续跑剩余项**，禁止盲重发整批或原请求；④ 清理收尾必须回读 `orphanSketches=[]`（`inspect.treeHygiene` 孤儿 0），未清干净不写完成。
- **保存前验证**：`save` 可带 `precheck:true`（或 `strict:true`）：保存前重建并检查特征错误/实体/曲面体/体积，不通过回 `SAVE_PRECHECK_FAILED` 且不写盘；默认关闭。
- 完整 PowerShell 示例、桥异常处理、reload/重启与 COM 批量细节见本文件后文。

## 串行与连接
1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局，并发会让圆角加错边）。这个 SW 不只你在用：面板、宿主、别的会话都会发 `status`/`capture`，会改活动文档、也会让你排到 `BUSY`，不是桥故障。

## 窗口、COM 批量与改代码后的重载
   - **SW 窗口碍事就 `win_frame`**（只走 op）：`{action:"hide"}` 藏主框架（粘住，`dev_new` 后会再藏）、`{action:"show"}` 按原状态放回、`{action:"status"}` 查现状。`view`/`capture` 用 SaveBMP，不受隐藏影响。
   - **COM 批量刷新（M4，自动）**：`run_op` 在 handler 内自动置 `ISldWorks.CommandInProgress=True` 合并刷新，写 op 同时暂停 `IModelView.EnableGraphicsUpdate` 并在退出恢复重绘；无需调用方加参数。外部已占用标志/已暂停视图时不抢。正常/异常退出自动恢复并回读；`SW_COM_RESTORE_FAILED` / `SW_COM_BATCH_FAILED` 不可重试。桥超时强杀子进程后标志可能遗留 True，下一个子进程 `connect()` 会按 `$SW_FORGE_WORK\logs\com-batch-active.json`（`SW_FORGE_COM_BATCH_FILE` 可改）自动恢复并回读，`status` 即可触发；排查开关 `SW_FORGE_COM_BATCH=0` / `SW_FORGE_COM_PAUSE_GRAPHICS=0`。文件生命周期/视口/运动/工程图 op 不进批量。
8. **改代码后**：改 `packages\core\py\*.py` → `POST /reload`（或 `sw.ps1 -Reload`），下一次 op 自动重建子进程。**改桥本体 `tools\sw-forge-bridge\swd.py` 不归 reload 管**，必须 `sw.ps1 -Down` 再 `-Up`。`reload` 前看 `health.op.name`：有 job 在跑会回 409，不要 force、不要连发。reload 后先跑 `pwsh -NoProfile -File scripts\golden-regression.ps1`（六条链约 25 s），PASS 再继续。stderr 落 `$SW_FORGE_WORK\logs\sw-bridge-stderr.log`；桥层事件 `journal source=bridge`。新 op 往 `ops_*.py` 加 `@op` 函数，`/ops` 自动扫出；加完跑 `python scripts\contract.py --sync` 同步计数（`--check` 应回 OK）。

**窗口（1，Win32，不碰 COM）**
- `win_frame` — 隐藏/恢复 SW 主框架（`action`:status/hide/show，`show` 可带 `activate`）；状态文件 `%TEMP%\sw-forge-frame-state.json`

## 底层 API 显式雷区索引
- `GetLastFeatureAdded()` 扫掠失败可能给旧特征（核对 `created[0].name`）；`FeatBox`/`GetPartBox` 对螺旋/弯曲体虚胖（用 `GetTessTriangles`）。
- `GetFirstPlaneParameters()` 一次即崩 SW，禁止调用；`GetAddInObject` 查 Toolbox 是假阴性。
- `GetAngularVelocity`/`GetEulerAngles`/`GetCMPosition` 本机 SP0.1 常全 0，运动证据以 `Transform2` 为准；`SaveToAVI` 恒回 false（2026-12-31 FloW 在 SW2025 SP5.0 再次复证），`export_avi` 会回 `saved:false` + message，不要当导出失败反复重试，改用 `play/stop` + `results` 留运动证据。
- cut/extrude 的 `reverse`/`FlipSideToCut` 标签可能和实际材料侧相反（V4 基准面6/11 标签 `+n` 实际朝 `-n`）：以 `geometryEvidence`（前后体积+质心，`actualDirectionSource:"geometry_volume"`）及 `volumeRemovedMm3`/`volumeAddedMm3`+边/剖面回读为准；`labelVsGeometry:"conflict"`/`labelReliable:false` 时不要只信 `direction.actual` 标签，`directionSemantics` 写明各字段口径。
- `view` 视角名只是候选、`*Top` 可能颠倒、`*Isometric` 可能不自洽；拿 bbox 核对。
- `feat_dome` 选面必须 mark=1；`feat_shell` 回 ok 恒真，查 `Shell`；`feat_flex` 枚举 0/1/2/3 与文档相反。

### COM 批量标志与写时暂停刷新（M4）

- 同步 op 自动用 `ISldWorks.CommandInProgress` 合并连续 COM 更新；写 op 期间暂停 `IModelView.EnableGraphicsUpdate`，结束/异常恢复并 `GraphicsRedraw2` 重绘。调用方无需传参，也没有新增工具/op。
- 排除清单：离线/文件生命周期/视口截图/剖面/运动/工程图等（如 `new`、`open`、`close`、`save`、`export`、`view`、`capture`、`motion`、`drawing*`、`dwg_*`）不批量；`status`、`inspect`、`census`、`param_*`、`build`、`feat_*` 等走批量。
- 超时遗留：桥硬杀子进程未走 `finally` 时，`$SW_FORGE_WORK\logs\com-batch-active.json` 保留；下一次子进程连接（任何 op，如 `status`）若写入 pid 已死，会把 `CommandInProgress` 复位为 False 并删 marker。若写入进程还活着则不碰。
- 排障开关：`SW_FORGE_COM_BATCH=0` 关批量、`SW_FORGE_COM_PAUSE_GRAPHICS=0` 只关写时暂停图形、`SW_FORGE_COM_BATCH_FILE` 改 marker 路径；恢复失败 `SW_COM_RESTORE_FAILED` / 进入失败 `SW_COM_BATCH_FAILED`，不自动重试。
- **只读 COM 批量规则（2026-12-29 固化）**：凡在 `_COM_BATCH_SKIP` / `drawing*`、`dwg_*` 排除清单内，或绕过 `run_op` 直接连调大量只读 COM 的代码，都必须显式 `with sw_com.command_batch(sw, op="...", status=状态dict):`；`close/open/save` 等文档生命周期与 UI/对话框动作留在批量外。`command_batch` 的 `status` 回执 `{entered, mode, reason, occupied}`：`mode=acquired/nested`；跳过时 `reason` 为 `no_sw/disabled/already_in_batch/flag_unreadable/com_in_progress/marker_write_failed`（`occupied=True` 表示标志被别的命令/对话框占用，此时原样退回慢路径且不改状态）。`verify_delivery` 回执顶层 `commandBatch` 汇总 `attempted/entered/nested/fallback/skipped[]`；被跳过时 stderr 打 `[verify_delivery] batch=fallback phase=... reason=...`。实测 112 面件不包批量 `GetFaces` 7.68s、`memoryDiag` 15–17s，包后 <1s；若 verify 耗时突然回到 15s 级，先看 `commandBatch.fallback`/`skipped[].reason` 是否 `com_in_progress`。
- **桥层短时预约 lease（2026-12-29）**：`POST /lease {holder,ttlSec,waitSec}` 在桥空闲（无活动 job/别人的 lease）时拿短时独占 token；lease 生效期间其他 `/op`（不带匹配 `leaseToken`）回 `{ok:false,code:"BUSY",busy:true,lease:true,leaseHolder,retryAfterSec}`，不创建 job/不落子进程；`POST /lease/release {token}` 释放，过期（默认 120s、上限 600s）自动失效；`/health.lease` 只露 `active/holder/remainingSec` 不露 token。改 `swd.py` 属桥本体，必须 `sw.ps1 -Down` 再 `-Up`（不归 `/reload` 管）。`golden-regression.ps1` 设 `-BusyWaitSec`（默认 120）自动等空闲并拿 lease，`status` 遇 BUSY 报“桥被占用（含 leaseHolder/activeOp）”并退出 2，不再误报“SW 未连接”；所有 BUSY 按 `retryAfterSec` 重试到 `-BusyWaitSec` 上限。离线静态检查 `scripts/regression_readonly_batch_policy.py` 扫非批量 op 是否未包批量直调只读重扫描（`view` 因视口刷新列例外），并校验 verify 5 阶段仍走 `_run_readonly`。
- 实机 A/B（SW2024 SP0.1）：`param_set` 改 4 个尺寸中位 2.44→1.81 s（1.35×），`inspect{features:true}` 4.65→0.52 s（8.92×）；异常与 5 s 超时强杀后均自动恢复并回读 `CommandInProgress=False`。

- **版本门禁（M6）**：`forge_server._sw()` 连上后读 `RevisionNumber` 主版本，默认只放行已验收 `32`（SW2024 SP0.1）；其他版本回 `SW_HOST_VERSION_UNVERIFIED`（`blocked:true`、`retryable:false`、带 `retry_hint`）。确认兼容可临时设 `SW_FORGE_ALLOW_UNVERIFIED_SW=1`，长期支持改 `capabilities.py` 白名单或 `SW_FORGE_VERIFIED_SW_MAJORS`。

### 绑定失配（SW_INSTANCE_MISMATCH）与外部修改

- 独立进程执行 `sw_com.rollback` / `sw_com.save` 等改了同一文档后，桥侧身份绑定里的 `updateStamp`（update_stamp）会变化；下一次桥写 op 报 `SW_INSTANCE_MISMATCH` 是保护，不是故障。核对目标无误后，在调用参数里加 `rebind_doc:true` 重发即可（写成功后自动刷新绑定，不需要每次带）。**强杀/重启 SolidWorks 后重开同件也会因 PID 变化触发同一错误**，报错会直接提示“进程 PID 已变化/重启后重开目标”，确认是同一件再加 `rebind_doc:true` 即可，不要用关闭 `SW_FORGE_DOC_GUARD` 绕过。**超时（`OPERATION_TIMEOUT`/`TIMEOUT`）后的绑定恢复**：先按上节 `status` + `inspect.treeHygiene`/`inspect` 回读实际效果，确认已部分执行或目标身份确实变化后，才带 `rebind_doc:true` 只续跑剩余项，不把超时的整批/原请求盲重发。

## T11 双接口 / 底层差异静态对照（2026-12-28）

脚本：`scripts/regression_com_interfaces.py`（默认静态核对；`--live` 需 SolidWorks 窗口，本轮跳过）。报告：`work/logs/com_interfaces_report.json`（schema `sw-forge.com-interfaces-report.v1`）。口径：6 组差异说法只当“待实测假设”，结论以本仓代码现状为准。

| 组 | 项 | 状态 | 证据（本仓） |
|---|---|---|---|
| create_arc | `CreateArc` 用 10 参签名，`CreateArc2` 动态派发不存在 | 已覆盖 | `packages/core/py/sw_sketch.py:811`（注释 793–795 记 4 参会类型不匹配） |
| create_arc | `AddToDB=True` 关推理后端点不再被吸附 | 已覆盖 | `sw_sketch.py:797,993` |
| extrusion_params | `FeatureExtrusion2` 的 T0/偏移 | 不适用 | 本仓拉伸走 `InsertProtrusion*` 系列，未暴露该接口 |
| add_component | `AddComponent5` 的 X/Y/Z 是米 | 已覆盖 | `ops_assembly.py:978`（按 mm 传会把组件扔到 50 km 外） |
| add_component | 只对本次会话已加载的文件生效，插入前要静默预载 | 已覆盖 | `ops_assembly.py:995-1000`（`_ensure_loaded` 后插入、插完拉回装配） |
| add_component | 会按质心自动对齐，`anchor=origin` 要改回请求坐标 | 已覆盖 | `ops_assembly.py:1027`、`1050`（位置以回读为准，不回显请求值） |
| add_component | `ComposeTransform` 行/列向量矛盾 | 不适用 | 旋转走 `spatial.Frame` / `SetTransform`，未用 `IMathTransform.ComposeTransform` |
| select_paths | `FeatureByName` 取到对象后立刻 `Select2` | **已覆盖（实机 2026-12-28）** | `scripts/regression_com_interfaces.py --live`（测试_COM注解选中_04，SW2025 SP5.0）：顶层链 20 项不含「装饰螺纹线1」；`FeatureByName` 取到 `CosmeticThread`；`Select2(False,0)` 回 True，选择集 1 → 清空后 0 |
| part_box | `GetPartBox(True)` 返回米、布局是 min/max 三元组 | 已覆盖 | `sw_read.py:1023`；`ops_feature.py:2746-2760`（`/ MM`、交错读会算出 0×10×40） |
| view_and_shot | `ShowNamedView2` 的 Name 要官方名（`*Top` / `*Isometric`），ID 与名称可能相反 | 已覆盖 | `shot.py:17,54,75`（返回成功不代表视角直观，出图后用 bbox 主轴复核） |
| view_and_shot | 每次 `ShowNamedView2` 会复位 `Scale2`，顺序要“先切视角再设比例” | 已覆盖 | `ops_view.py:262`、`shot.py:31` |
| view_and_shot | 导入的显示尺寸选不中：`IAnnotation.Select2(True,0)` + `EditDelete` | 已覆盖 | `sw_drawing_anno.py:901,928`、`sw_drawing.py:1845` |
| face_tess | `GetTessTriangles(True)` 返米且只有 0.1 mm 粒度，方向被量化噪声吃掉 | **已覆盖（实机 2026-12-29）** | `scripts/regression_deep_fingerprint.py` `_cylinder_concave`：传 True 时法向·径向均值 −0.03（判不出凹凸），传 **False** 得 mm、0.0001 mm 精度 |
| face_tess | 顶点数组每三角形 **9 个浮点（3 顶点 × XYZ）、不含法向**；法向另取 `Face.GetTessNorms` | **已覆盖（实机 2026-12-29）** | 同上；按 6/12 步长当"点+法向"读会错位（算出无意义小数）；`GetTessNorms` 在 SW2025 是**属性**（直接给 tuple），补括号报 `'tuple' object is not callable` |
| face_tess | `Surface.EvaluateAtPoint` 本机回空数组，不能当法向源 | **已覆盖（实机 2026-12-29）** | 同夹具探针：`GetSurface` 对象上 `EvaluateAtPoint(轴线点)` 返回空列表；`Surface.CylinderParams` 正常给轴线点/方向/半径 |

统计：已覆盖 13 · 不适用 2 · 补探针 0 · 待实测 0（2026-12-29 补 face_tess 三条实机结论后）。

**2026-12-28 实机闭环**：`FeatureByName` + `Select2` 这条已实测通过（临时件上造「装饰螺纹线1」，顶层链看不到、按名取到后 `Select2` 回 True 且选择集可清），不再算缺口；本仓仍以“按名取对象直接操作”为主，需要“树里选中”时用 `FeatureByName` + `Select2` 即可。

`--live` 实机探针（2026-12-28 已实装并通过）：桥内 `dev_new`→`build`→`cosmetic_thread` 造临时件，独立进程直连 COM 做 `FeatureByName`/`Select2`/选择集计数/清空，结束 `close save:false` + `doc_delete` 断言无残留。探针期间新发现一条动态派发差异：**无参方法在取属性时已自动调用**（`GetTitle`/`FirstFeature`/`GetNextFeature`/`GetTypeName2` 取到的就是值，再补 `()` 报 `-2147352573 找不到成员`），带参方法（`FeatureByName`/`Select2`/`ClearSelection2`/`GetSelectedObjectCount2`）才需要调用。；实机结论落 `scripts\data\com_interfaces_live.json`（随 git 与运行副本走），静态跑会读它把该项直接判为已覆盖，D 副本无 `work\logs` 也是 10/0/0。
