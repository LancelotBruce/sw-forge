---
name: sw-forge
description: 通过本地 MCP 连接器或本地 HTTP 桥驱动 SolidWorks 2024（建模、草图（含转换实体引用/等距）、特征、倒角、圆角、滚花、阵列、镜像、特征树核验、曲面、钣金、参数化、工程图、装配与配合、BOM、干涉、DFM、STL/STEP/PDF/DXF·DWG 导出、四视图看板、参考图对比）。用户要求实际用 SolidWorks 建模/出图/修改模型/检查模型，或查看 SW 当前文档状态时使用。首选 MCP 的 sw_* 工具；连接器没装才走 HTTP 桥。不含 DSH 插件安装与 SW 软件安装破解。
---

# sw-forge（豆包侧）

> **开工先读**：任何 SW 建模、修改、保存前先遵守铁律第 11 条（特征语义规范）：标准特征必须用对应工具生成，禁止用旋转切除/扫描切除等冒充倒角、圆角等标准特征。

> 改实现/查 COM API 内幕（参数个数、dispid、实测数字、设计取舍）看仓库 `docs/skills/sw-forge/NOTES-internals.md`（旧版 SKILL 全文归档，不在豆包装机件里）。目录约定：`SW_FORGE_HOME` = 本仓库 sw-forge 目录，`SW_FORGE_WORK` = 数据目录（默认 `%LOCALAPPDATA%\sw-forge`），两者都可写进配置文件 `%APPDATA%\sw-forge\config.json`（见根 README「通用化设置」）。

## 入口

### 首选：豆包自定义连接器（MCP）

`forge_mcp.py` 把全部 **100 个 op** 包成 **8 个 `sw_*` 工具**；客户端托管 STDIO 进程，不用端口/自启。
配置（换机/重建时）：命令填本机 Python（如 `python` 的绝对路径），参数填 `$SW_FORGE_HOME\packages\core\py\forge_mcp.py`，或直接填安装器生成的 `sw-forge-mcp.cmd`；日志 `$SW_FORGE_WORK\logs\forge_mcp.log`。`scripts\install.ps1` 会写好配置和启动器。

| 工具 | 干什么 |
|---|---|
| `sw_status` | 开工第一调：SW 在不在、pid、开着哪些文档、预算余量 |
| `sw_doc` | `action=list/new/open/close/save/export/inspect`（new 只建空白零件） |
| `sw_build` | 建模主入口：`steps[]` 只认 sketch/plane/extrude/cut/revolve/loft/sweep；extrude/cut 可带 `thin`；`atomic=true` 失败回滚 |
| `sw_feat` | `op=fillet/chamfer/shell/mirror/pattern/helix/hole/hole_wizard/draft/edit/project_curve/pick/split_line/sweep_cut/axis/flex/suppress/unsuppress`；`suppress`/`unsuppress` 走 `feat_suppress`/`feat_unsuppress`（参数 `names` 一个或多个、`scope`=current/all/配置名/配置名数组、`dry_run`；`doc` 必填）；其余特征（dome、hole_std、thread、cosmetic_thread、feat_mirror 等）走 `sw_op` |
| `sw_param` | `action=dimension/list/set/equation/config/check` |
| `sw_view` | `action=view`（看板）/ `capture`（单视角抓拍，可带 `zoom_features` 特写）/ `section`（剖面是显示态不是特征） |
| `sw_measure` | `action=props/inspect/census`；验证顺序：实体数 → 体积 → bbox → 画面 |
| `sw_op` | 兜底：任意 op 名 + 参数，100 个全覆盖（含 `win_frame`、`ref_trace`/`ref_overlay`、`feat_suppress`/`feat_unsuppress`、`dev_*` 等没注册 JS 工具的） |

- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 连接器页「重新启动」，别再开一个；仍报就清掉 `%TEMP%\sw_forge_mcp.lock` 里遗留的 `python forge_mcp.py` 再重启。
- 连接器页按钮点了不刷新、红标「运行失败」是客户端怪癖：请求其实已发出；红标点「重新启动」即恢复。

### 兜底：本地 HTTP 桥

地址 `http://127.0.0.1:<端口>`（仅回环；默认 47901，实际端口见 `$SW_FORGE_HOME\tools\sw-forge-bridge\.bridge-port`）；能力代码 `$SW_FORGE_HOME\packages\core\py`；桥本体 `$SW_FORGE_HOME\tools\sw-forge-bridge\swd.py`；CLI `sw`（安装器生成的 `%SW_FORGE_WORK%\bin\sw.cmd`，或直接 `& pwsh -NoProfile -File "$env:SW_FORGE_HOME\tools\sw-forge-bridge\sw.ps1" -Up`；`sw health` / `sw ops` / `sw reload`）。**别**用 `pwsh -File sw.ps1 <op>` 做连续调用（每进程多 1.5 s）。

```powershell
function SW {
  param([string]$Op, [string]$ArgsJson = '{}')
  $bytes = [Text.Encoding]::UTF8.GetBytes((@{ op = $Op; args = ($ArgsJson | ConvertFrom-Json) } | ConvertTo-Json -Depth 20 -Compress))
  Invoke-RestMethod -Uri 'http://127.0.0.1:47901/op' -Method Post -Body $bytes -ContentType 'application/json; charset=utf-8'
}
SW 'census'
SW 'view' '{"views":["front","top","right","iso"],"path":"E:\\Temp\\v.png"}'
```

- 进度看 `GET /health` 的 `op` 块（`name/reqId/elapsedSec/progress_age_sec/signalCount/progress_stalled`），别轮询 `/op` 猜。`progress_stalled=true` **只是报告**（默认 180 s 无输出，`SW_BRIDGE_NO_PROGRESS_SEC` 可调），不杀不超时；「保存+出图」静默 5–10 分钟正常，先看 `signalCount` 涨没涨。
- **长 op 的 `/op` 回包是受理包**：`{"ok":true,"pending":true,"jobId":"…","data":null}`（千面件 `inspect` 25 s+ 必现）→ `GET /job?jobId=…&wait=N` 取 `data.result`。调用方封装先判 `pending` 再判 `ok`，否则会把"受理"误当"完成"。
- 超时默认 900 s；长任务（`study`、装配重建）请求体加 `"timeout": 1800`。

## 铁律（硬性）

1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局；并发会让圆角加错边）。**这个 SW 不是只有你在用**：面板、宿主、别的会话都会自己发 `status`/`capture`，它们会改活动文档，也会让你排到 `BUSY`（实测 10 分钟窗口里 busy 拒绝 19 次、别人一次 `capture` 独占 36.9 s）。另有窗口/COM 客户端占着 SW 时重操作会明显变慢，先看 `health.op` 与占用，不是桥故障。
2. **写操作一律显式带 `doc`（2026-12-20 起代码强制）**：`NewDocument` 出来的不一定是 `ActiveDoc`，而且**别的会话发一次 `status`/`capture` 就能把活动文档切走**——2026-12-20 因此把一刀凸台 + 一张草图建到了用户正在改的 `阐释者-v8` 上（删特征后按日志里上次的 1050367.1 对账，回读 1050367.125、实体 20 才确认复原）。`sketch_face`/`build`/`feat_*`/`hole_*`/`thread`/`surf_*`/`section`/`dimension`/`plane`/`axis`/`material`/`set_props`/`sheet_metal`/`assembly`/`param_set`/`param_equation`/`param_config`/`combine`/`save` 全部给 `doc`（标题或路径），永远别假设"活动文档是我那件"。
   - 三道闸（`packages/core/py/doc_guard.py`，在派发点执行，一处在全部 op 生效）：
     - 不带 `doc` → `DOC_REQUIRED`，不再落到活动文档；
     - 裸名同时匹配多个已打开文档 → `DOC_AMBIGUOUS`，要全路径（别猜）；
     - 目标是 `SW_FORGE_WORK`（out/tests）之外的件、且盘上指纹（size+mtime）与上次确认不同 → `USER_DOC_UNCONFIRMED`，回包点名路径；确认就是这一件再加 `own_user_doc:true` 重发，之后指纹没变就不再打扰（自己 `save` 成功会自动刷新指纹）。
   - 排查期可用 `SW_FORGE_DOC_GUARD=off` 关掉；账本 `$SW_FORGE_WORK\doc-acks.json`（`SW_FORGE_DOC_ACKS` 可改）。
3. **建件即命名**：`new {name:"滚花螺母_v5"}` / `dev_new {name:"圆周阵列", purpose:"…"}` 当场 SaveAs 落盘——测试件落 `$SW_FORGE_WORK\tests\测试_<方向>_<NN>.SLDPRT`（`index` 可钉号），正式件 `名字_v<N>.SLDPRT` 落 `$SW_FORGE_WORK\out\`；重名回 `FILE_EXISTS`，要新件换号。
4. **关件必须点名**：`close` 只认 `doc`（标题或路径）；不点名且没 `all:true` → `NEED_TARGET`；白名单外参数名（如 `title`）→ `BAD_REQUEST`（曾一次误关 3 个文档）。`delete:true` 只删 `$SW_FORGE_WORK\tests` 里的，别处 `NOT_TEST`。
5. **开发期临时零件只走 `dev_*`**，不许裸 `new`。`dev_new` 进门过「试验预算闸」：

   | op | JS 工具 | 干什么 |
   |---|---|---|
   | `dev_new` | `sw_forge_dev_new` | 新建测试件 `{name, purpose, index?, force?, why?}`（受闸） |
   | `dev_list` | `sw_forge_dev_list` | 测试件/草稿/空壳/预算余量 |
   | `dev_close` | `sw_forge_dev_close` | `{doc, delete?, stale?, all?}`；`stale:true` 清掉 tests 里没开着的 `测试_*.SLDPRT` |
   | `dev_gate` | `sw_forge_dev_gate` | 看闸（`allowNext`/`blockers`）；`{reset:true, note}` 开新窗 |

   - `purpose` 必填（≤160 字）；每窗口默认 **4** 件（`SW_FORGE_TEST_BUDGET`），超了 `TEST_BUDGET`；`force:true` 必附 `why`，每窗 2 次（`TEST_FORCE_CAP`）；开着 ≥4 件 `TEST_OPEN_PILE`；tests 目录遗留 ≥12 件 `TEST_PILE`；窗口 30 分钟闲置自动重开；账本 `$SW_FORGE_WORK\tests\_ledger.json`。
   - 调参扫值：先量后算 → 同一件改参数 → 增开新件才记账；被 `TEST_BUDGET` 拦时按回包提示 `dev_gate {reset:true, note:"这一窗验什么"}`。
   - Python 探针：`with sw_com.scratch_part(sw) as doc:`（进程级上限 `SW_FORGE_SCRATCH_LIMIT`=2，账本 `%TEMP%\sw-forge-scratch\open.json`；硬杀遗留由 `dev_list`/`sweep_scratch_docs` 清）。
6. **参数不确定就查源码**：`Grep` 该 op 函数里的 `args.get("…")`（op 名 = 函数名）。`capture` 的 `out_width/out_height/hide_refs/ref_kinds`、`materials.list_all` 只认 snake_case（驼峰静默丢）。`build` 的步骤键是 `op` 不是 `step`。
7. **结果判读**：回包 `{ok,data,ms}` 或 `{ok:false,code,message,ms}`；`build` 步骤级失败外层仍 `ok:true`，看 `data.ok`/`created`。出错先看 `code` 再 `message`，别原样重试（`TIMEOUT` 后先 `census` 看现状）。扫描/阵列成功但体积没变会带 `warning` 或抛错（`SWEEP_CUT_EMPTY`、`PATTERN_FAILED`、`MIRROR_EMPTY`、`NO_EDGE`）。`check` 类 op 已有自检的别关掉（如 `drawing_dimension` 的 `expect_mm`）。
   - **`TIMEOUT` 别再当"失败"重发（2026-12-20 起按 op 定预算，K3）**：每个 op 有自己的预算（`status` 60 s、`build` 180 s、`inspect`/`feat_chamfer` 300 s、`save`/`assembly` 600 s，见 `GET /budgets?op=<op>`）。预算到点会**杀子进程**，下次请求自动重启（SW 里文档和实体不会丢，实测过）。回包带 `budget_s`/`budget_source`/`elapsed_s`/`progress_age_sec` 和该 op 的实测 `p95,max`：`progress_age_sec` 很小（最后 30 秒内还有输出）说明它还在干活，确认件本来就大就带 `args.budget_s=600` 重发；`progress_age_sec` 很大说明真卡，先 `GET /log?n=50` 再决定 `/reload`。别在 `TIMEOUT` 后立刻发同一个 op——先 `status` 看文档还在不在。
   - **交付要有回执（2026-12-20 加，K4）**：`save`/`export` 回包带 `receipt = {local_copy, size, mtime, sha256}`。交付文件给用户时，从回执里抄 `sha256` 一起报（"这份就是这次写出来的那一份"），别只说路径。`hash=false` 可关；超 512 MB 自动跳过并标 `sha256_skipped`。
   - **`FILE_LOCKED` 不是可重试错误（R6）**：另存/导出到"被别的进程占着"的文件（常见是 SW 或预览器打开过、句柄没释放）会立刻回 `FILE_LOCKED`，别再带 `overwrite:true` 反复试——SaveAs 在这个状态下只回「错误 None」，以前会白等 404 s。换文件名，或先关掉占用它的程序。`DOC_NOT_OPEN` 现在会附「当前打开 N 个：…」，照那个清单改 `doc`。
   - **`view` 的 `views` 只有 10 个合法值（R6 收尾，2026-12-20）**：`iso/front/back/left/right/top/bottom/trimetric/dimetric`（中英文别名都认）。传 `section`/`剖面`/`detail` 之类会回 `BAD_REQUEST` 并点名「剖面用 op `section`，局部放大用 `drawing` 的视图落位」——别把它们塞进 `views`。
   - **SW 窗口碍事就 `win_frame`（K5，2026-12-21 加，只走 op、无 JS 工具）**：`win_frame {action:"hide"}` 把 SW 主框架藏起来（后台建模不弹窗/不抢焦点，`hide` 是粘住的——`dev_new` 之后会自动再藏）；`{action:"show"}` 按原状态放回（默认不激活），`{action:"status"}` 查现状。`view`/`capture` 走 SaveBMP，不受隐藏影响。用户要看 SW 界面就别 hide，或先 show。
   - **掉线别慌（R5，2026-12-21）**：`SW_NOT_RUNNING` / `CHILD_DEAD` 回包带 `retryable:true` 和 `retry_hint`——前者把 SW 重新打开、后者直接**原样重发**（下一条请求会自动重拉子进程，SW 里文档和实体不丢），都不用重启桥、不用改参数。`GET /health` 顶层有 `pendingCount`/`busyCount`（累计：真回过 pending / 真拒过 BUSY 的次数，与 `jobs.counters` 同源）；要看"现在有没有在跑"看 `jobs.active`。
   - **写 op 回包带 `data.geom`（2026-12-20 加，K6）**：`{features:[前,后], solids:[前,后], delta:{features,solids}, ok, ms, probe_ms}`。`ok:false` 表示"这个 op 说成功，但特征树/实体数没按预期变"，同时会带 `data.warning` 文本。典型案例：`feat_shell` 壁厚大于板厚时照样回 `ok:true`，`geom` 直接指出「特征数没增（21→21）」。看到 `geom.ok:false` 就别信 op 自己的 ok，去 `inspect` 看特征树；别只因为 `warning` 就重试。快照开销约 30–60 ms/op（`probe_ms`），`SW_FORGE_GEOM_ASSERT=off` 可关。
8. **改代码后**：改 `packages\core\py\*.py` → `POST http://127.0.0.1:47901/reload`（或 `sw.ps1 -Reload`）→ 下一次 op 自动重建子进程。**改 `tools\sw-forge-bridge\swd.py`（桥 daemon 本身）不归 `reload` 管**：必须 `sw.ps1 -Down` 再 `-Up`，否则改的东西一行都不生效（2026-12-20 实测踩过）。**reload 前先看 `health.op.name`**：有人（面板/别的会话）的 job 在跑时 `/reload` 回 409，不要 force、不要连发，等它跑完再 reload（reload 会重建子进程，正在跑的那单会被打断）。reload 完先跑 `pwsh -NoProfile -File scripts\golden-regression.ps1`（`build`/`cut`/`pattern`/`fillet`/`mirror`/`section` 六链，约 25 s，体积逐项对理论值），PASS 再往下做别的。stderr 落 `$SW_FORGE_WORK\logs\sw-bridge-stderr.log`（`GET /log?n=60`）。桥层事件（busy/pending/stalled/reload/child_spawn/child_exit）查 `journal source=bridge`（落 `$SW_FORGE_WORK\logs\bridge-events-YYYYMMDD.jsonl`）。新加 op 往 `ops_*.py` 加 `@op` 函数即可，`/ops` 自动扫出；加完在仓库根跑 `python scripts\contract.py --sync` 同步 `contract.json` 与 README/TOOLS/SKILL 里的计数（`--check` 应回 OK；新 op 没 JS 工具还要在本文件「op 速查」补一行名字）。
9. 每轮任务开工/收尾各打一条 `journal_mark {note:"…"}`。
10. **基准面节制（硬性）**：在已有零件的实体面上建草图优先用 `sketch_face`（给 `face_point_mm`+`face_normal`，直接建面上草图、不新增基准面）；孔位/凹槽/凸台等能落在现有平面或端面上的，一律不要在基准面上重画。只有确实需要悬空/特定角度平面时才用 `plane`，并复用已有基准面；禁止为试探、读轴向、调试观察批量建面，工作件不得残留无用基准面。
11. **特征语义规范（硬性）**：标准特征必须用对应工具生成——倒角用 `feat_chamfer`，圆角用 `feat_fillet`，阵列/镜像用 `feat_pattern`/`feat_mirror`；禁止用旋转切除、扫描切除、放样等冒充标准特征。简单通孔允许圆草图拉伸切除，标准孔/螺纹孔优先孔工具。非标准修形切除须单独命名并注明用途，不得占用“倒角/圆角”等标准特征名称。交付前核对特征树类型并附“特征工具声明”。

## op 速查（100 个）

**文档 / 视图 / 材料（ops_doc，23）**
- `status` / `census` — 状态 / 只读清点（文档数、空壳、未保存、分布）
- `new` — 新建（`type` `template` `name` `dir` `force`）；`open` — `path` `lightweight` `readOnly`（默认可写）
- `close` — `doc` `all` `untitled` `save` `force`；`save` — `doc` `path` `overwrite`；`export` — STL/STEP/PDF
- `build` — 多步建模（`steps` `atomic`）；`inspect` — 质量属性/bbox/特征树/拓扑自检（`features` `diag`:auto/on/off，带 `timing`）
- `view` — 四标准视角拼看板（`views` `path` `width` `quality` `annotate` `title` `cols`，带剖切）
- `section` — 剖面视图（`on`/`face_point_mm` `offset_mm` `rot_x_deg` `rot_y_deg` `reverse` `cap` `graphics_only` `zonal` `clear` `remove` `second` `third`）
- `capture` — 宽幅单视角截图（`view` `path` 可省→`autoPath`、`width` `out_width` `out_height` `hide_refs` `ref_kinds`）；**特写抓拍**加 `zoom_features`（一个或多个特征名，列表或逗号分隔，如 `["徽章黑座"]` / `"左翼银底,右翼银底"`）：切完视角选中这些特征→`ViewZoomToSelection` 拉近→清选择集消高亮→再固定退 `zoom_out` 档留白并裁切；`zoom_features` 模式 `zoom_out` 缺省 3、不跑贴边自动退档（周边零件伸出画面边缘属正常），未命中自动退回 `ViewZoomtofit2` 并在 `notes` 报 `zoomMissing`。**检查外观**：`bg`=`dark|mid|light|#RRGGBB` 临时切纯色背景（dark=#343C49），`inspection:true` 把亮色实体（银/白色 RGB 均>0.85）临时换成低 emission 中灰检查银（emission 0.12），未显式给 `bg` 时默认 dark；拍完 finally 自动还原，回包看 `bgApplied/inspection/inspectedBodies`
- `dimension` — 草图驱动尺寸（`sketch` `annotate` `expect_mm`）
- `plane` — 基准面（`on` `distance_mm` `axis` `angle_deg` `flip` `mid` `parallel_to` `tangent_to` `through_mm` `at_mm` `curve` `point`）
- `axis` — 基准轴（`refs`）；`sketch_face` — 面上开草图（`face_point_mm` `face_normal` `entities` `constraints` `dimensions`）
- `sketch_lengths` — 草图段长求和 mm（`name`）
- `material` — 指派材料（`name` `database` `config`）；`materials` — 材料诊断（`database` `requested` `list_all`）
- `ref_geometry` — 参考几何显示开关（`action`:status/hide/show/set、`kinds`…）
- `get_props` / `set_props` — 读/写自定义属性（`doc` `props`；**存盘前写**）
- `drawing` — 出工程图（`model` `paper` `layout` `views` `scale` `save`）

**纯图像参考（2，不碰 COM，依赖 Pillow）**
- `ref_trace` — 参考图→轮廓 mm 点（`image` `crop` `mode`:threshold|bg、`threshold` `polarity` `bg_tol` `component`:largest|seed|all、`seed_px` `min_area` `connectivity` `scale` 数字/{mm_per_px}/{p1_px,p2_px,length_mm}、`origin_px` `flip_y` `offset_mm` `mirror_x` `smooth` `smooth_passes` `max_points` `out` `preview_out`）；`out` 单轮廓写 `[[x,y],...]` 可直接喂 `build`
- `ref_overlay` — 渲染图 vs 参考图三栏叠图 + 指标（`model` `ref` `out` `report_out`；各自 `*_crop` `*_flip`:none|x|y|xy `*_rotate` `*_mode`:threshold|bg `threshold` `polarity` `bg_tol`；`fit`:stretch|contain|cover；回 `iou` `dice` `precision` `recall` `aspect_diff_pct` `scale_aniso_pct`）

**窗口（1，Win32 `ShowWindow`，不碰 COM；没注册 JS 工具，走 `sw_op` / `sw win_frame '…'`）**
- `win_frame` — 隐藏/恢复 SOLIDWORKS 主框架，后台建模不弹窗不抢焦点。`action`：`status`（默认，看可见/最小化/标题/矩形）| `hide` | `show`；`show` 可带 `activate:true`（默认不抢前台）。`hide` 后是**粘住**的：之后每个 op 收尾若 SW 又把主框架显示回来（实测 `dev_new` 会）会自动再按回去；`show` 按隐藏前状态放回（原最小化仍最小化）。隐藏期间 `build`/`inspect`/`view` 截图/`dev_gate`/`dev_new`/`dev_close` 照常（实机验过，golden 六链隐藏中 PASS）。状态文件 `%TEMP%\sw-forge-frame-state.json`

**工程图 / 国标（13）**
- `drawing_title`（`name` `code` `material` `scale`）；`drawing_annotate`（`types` `view` `allViews` `mergeSameDia` `diaToleranceMm` `markModel`）
- `drawing_section`（`view` `depthMm` `label` `reverse` `autoHatch` `notAligned`）；`drawing_export`（`format` `path` `overwrite`）
- 2D 标注链：`drawing_pick`（`view` `boxMm` `stepMm` `types` `resolve`）→ `drawing_dimension`（`a` `b` `kind` `expect_mm` `tol_mm`）→ `drawing_dimensions`（`action`:list/delete/move）
- `dwg_bom` / `dwg_read_bom` / `dwg_sheet`（`action`:list/new/activate）/ `dwg_detail_view`（`sheet` `view` `centerMm` `radiusMm` `placeMm` `scale` `label`）
- `gb_lookup`（`zone`+`d` 或 `keywayD`）/ `drawing_check`（`texts` `material` `keyway` `sections` `datums`）——零依赖不碰 SW；只判文字层

**草图补缺（core，3）**
- `sketch_convert` — 转换实体引用（`faces` 面点 / `edges` 边点、`loops`:outer|inner|all、起头 `sketch`|`plane`|`face_point_mm`(+`face_normal`)、`edit` 缺省还原编辑态）；`sketch_offset` — 等距实体（`sketch` `distance` `flip` `both` `chain` `cap` `make_construction` `add_dimensions` `segments` `edit`）；`sketch_mirror` — 草图实体镜像（`about` 镜像线、`entities` 图元、`edit` 留在编辑态）

**布尔运算（core，1）**
- `combine` — 实体布尔运算（D4，只有 op 走 `sw_op`，必带 `doc`，仅零件）：`operation`=add 合并 / subtract 差 / common 交（也认中文别名）；`main` 主实体（实体名或 1 起始序号，缺省取体积最大）、`tools` 工具体数组（缺省取其余全部实体）、`name` 可选改名。实机要点：`InsertCombineFeature` 首参吃 `swBodyOperationType_e`（Add=15903 / Subtract=15902 / Common=15901）；Add/Common 的 `MainBody` 须传空 DISPATCH、所有参与实体都放 `ToolVar`，Subtract 主实体走 `MainBody`、`ToolVar` 只放工具体。**坑**：Subtract 工具体与主实体完全不相交时 SW 仍建特征并把工具体吃掉但不减主实体 → op 按结果实体体积检测并回滚抛 `COMBINE_EMPTY`；Common 空交不建特征抛 `COMBINE_FAILED`（均无残留）。回包含前后实体数/体积、`bodiesAfter` 与 `geom` 断言。

**特征（feature，22）**
- `feat_pick` — 选面/边（`faces`[{point_mm,normal}] / `edges`[{origin_mm,direction_mm,radius_mm}]）
- `feat_fillet` / `feat_chamfer` — 倒圆/倒角（可直接吃 `edges[]`）；`feat_shell` `feat_draft`
- `feat_edit` — 统一编辑已有特征（`feature` 必填 + 以下至少一个）：圆角 `radius`、倒角 `width`、拉伸/切除 `depth`、抽壳 `thickness`（mm，也接受 `*_mm` 别名）、旋转 `angle`（`angle_deg`，度，范围 (0, 360]，写 `D1@旋转名`）；`scope`=current/all/配置名、`dry_run` 可预演；写后回读+重建校验，失败恢复旧值；未接入的类型明确报 `EDIT_NOT_SUPPORTED`；回包 `geometryChanged`，体积/bbox 未变时带 `warning`（双向切除 D1 朝外时不冒充几何已变）
- `feat_mirror` — 镜像（`about`：别名/面名/{face_point_mm}，带预检）；`feat_pattern` — 线性/圆周（`feature` `features` `axis`…）；
- `feat_helix`；`feat_sweep_cut` — 扫掠切除（见下）；`feat_dome` — 圆顶（`face_point_mm` `face_normal` `height_mm` `reverse` `elliptic`）
- `feat_flex` — 弯曲/锥削/扭曲/伸展（`type` `angle_deg` `bend_axis` `twist_axis` `pivot_mm` `left_trim_mm` `right_trim_mm`）
- `feat_project_curve`（`sketch`+`sketch2` 求交 / `face_point_mm`+`normal` 投面）；`feat_split_line`（`sketch` `faces`）
- 孔：`feat_hole`（`positions` `diameter_mm` `end` `depth_mm`）、`hole_std`（`type` `size` `fit` `positions`）、`hole_table`、`hole_wizard`（`type` `size` `end` `positions`）、`hole_wizard_table`
- 螺纹：`thread` / `thread_table` / `cosmetic_thread`（`edge_point_mm` `size` `standard` `standard_type` `end_type` `depth_mm` `note`）
- 清理/回读/改名（12-21 加，只有 op，`doc` 必填的写 op 见各条）：`feat_delete`（按名删特征/草图：`names` 列表或单个、`dry_run` 只查不删；回读树校验，回 `removed`/`blocked`/`missing`/特征数与体积前后对比）；`feat_rename`（`renames:[{from,to}]` 批量改特征/草图名，名字不能含 `/ \ : ? * " < > |`；回 `renamed`/`failed`/特征数与体积前后对比，HoleWzd 的顶层孔位草图也能改）；`sketch_cleanup`（清掉未被任何特征消耗的孤儿草图：`doc` 必填、`dry_run` 先看；回 `orphans`/`deleted`/体积对比；HoleWzd 的顶层孔位草图已识别为被消耗，不再误报）；`sketch_info`（只读回读草图图元：`sketch` 名 → 每段 `from`/`to`/`lengthMm`/`construction`/`kind`/`radiusMm`/`centerMm` + `centerlines`/`bboxMm`，坐标为草图局部 mm）
- 压缩/解除压缩（12-21 加，只有 op；`sw_feat op=suppress/unsuppress` 或 `sw_op`）：`feat_suppress` / `feat_unsuppress`（`names`/`name` 一个或多个、`scope` 默认 `current` 也支持 `all`/配置名/配置名数组、`dry_run`；`doc` 必填；写入后用 `IsSuppressed2` 逐配置回读；文件夹/原点拒绝；失败按配置恢复 `before` 并回 `rolledBack`；回 `results`/`changed`/`already`/`failed`/`missing`/`volumeBeforeMm3`/`volumeMm3`/`volumeDeltaMm3`/`rebuildErrors`）；`inspect features:true` 特征项带 `suppressed`、顶层带 `suppressedCount`

**钣金（1）**
- `sheet_metal` — `action`: `info`（回读板厚/折弯半径/K/基体法兰/褶边/展平态）/ `base_flange`（选草图 `sketch?` + `thickness_mm` 必填 + `radius_mm?` 默认=板厚，`reverse` 反向加厚，走 `InsertSheetMetalBaseFlange` 旧 9 参；草图须为封闭轮廓）/ `hem`（褶边：`hem_type` open/closed/teardrop/rolled/double，`position` inside/outside，`length_mm` `gap_mm` `angle_deg` `radius_mm` `miter_gap_mm`，选边用 `edge_point_mm:[x,y,z]` 边中点模型坐标或 `edge_index`；合页卷边配方 `hem_type:"rolled", position:"inside", length_mm:10, gap_mm:10, angle_deg:300, radius_mm:6, miter_gap_mm:1`）/ `flatten` / `fold`（SetBendState 2/3）。铰链节豁口用普通 `build` 的 `cut` 即可

**其它**
- 装配/BOM/日志：`assembly` `interference` `bom` `study`；`motion`（运动算例：`action`=list/create/rotary_motor/linear_motor/calculate/results/validate/play/stop/export_avi，必带 `doc`）；`journal`（`run` `since` `tail` `only` / `source` `kind`）`journal_mark`；`dfm_review` `dfm_profiles`
  - `assembly action=mate`：对象 `{component,plane|face}`；`type` 含 `angle` 与 **`limit_angle`**（限位角度，需 `min_angle_deg`/`max_angle_deg`，可选 `angle_deg` 写 `D1@<mate>`，`flip`=翻转尺寸；合页配方：`a=页板B/right, b=页板A/right, 0..180, flip:true`）
- 曲面 6：`surf_revolve` `surf_sweep` `surf_loft` `surf_fill` `surf_stitch` `surf_thicken`
- 网格 4：`mesh_import` `mesh_info` `mesh_compare` `mesh_to_surface`（封存不可用）
- 参数 5：`param_list` `param_set` `param_config` `param_equation` `param_check`
- 开发闸 4：`dev_new` `dev_list` `dev_close` `dev_gate`（用法见「铁律 5」）

## 主题速查与坑

### 草图
- 实体 12 种：`line` `centerline` `rectangle` `circle` `arc` `ellipse` `polyline` `point` + `spline`（过点/`simulate_natural_ends`，一参 CreateSpline 必炸）、`spline_eq`（y=f(x)）、`spline_eq3`（x,y,z(t)，首尾重合不算闭合轮廓，要补弦或拆两段）、`spline3`（**只配 `on:"3d"`**）。`ellipse` 写法：`{"type":"ellipse","center":[x,y],"major_radius":a,"minor_radius":b,"rotation_deg":θ}`，或 `center`+`major_point`+`minor_point`；SW2024 走 9 参 `CreateEllipse(中心,长轴端点,短轴端点)`（三参 `CreateEllipse2` 动态派发不存在，2026-12-19 实测通过）。曲线母线优先样条：波纹管 4 面/9 s vs 646 段 polyline 638 面/136 s；样条会过冲，bbox 大千分之几。**按参考图重建外形禁止用高密度 `polyline` 点列拟合；用 `line`/`circle`/`arc`/`spline`/`ellipse` 真实几何图元表达（直边=line，圆弧段=arc/circle，自由曲线=低控制点 spline，椭圆=ellipse）。**
- `sketch` 已统一关推理（`AddToDB`），弧走 10 参 `CreateArc`，回归 7 角度误差 ≤0.0005%；相切同圆多段弧事后会并面。`build` 的 `sketch` 步只认 front/top/right；**已有零件的实体面上画草图一律优先 `sketch_face`（按面中心点+法向选面，直接在面上建草图，不产生新基准面；平面/端面/回转面均可用）**；仅当草图必须位于悬空自定义基准面时才用单独 `sketch {on:"基准面N"}`——非标准面已按 ModelToSketchTransform 真换算，读不到报 `SKETCH_TRANSFORM_FAILED`（`sketch_lengths` 4 段变 2 段即退化）。
- **别在草图里转图形**（SW 在带实体件里会把旋转矩形改形 1.05°）：斜的靠 `plane` 建角度面（`{on:"top", axis:"基准轴1", angle_deg:30}`，`n` 即切向半径），再画轴对齐图形。`angle_deg=0` 会被拒（用 0.5）。
- 草图阵列（与特征阵列两回事）：`build` 的 `sketch` 步加 `pattern`：`{"type":"linear","count_x":4,"spacing_x":20,"seeds":[2]}`（spacing 单位 mm）；圆周 `{"type":"circular","count":4,"angle":360,"center":[0,0,0]}`。阵列后段数没涨抛 `SKETCH_PATTERN_FAILED`。
- 两个轮廓别放一张草图（`cut` 切不动，拆两张）；`FeatBox`/`Face2.GetBox` 对螺旋扫掠体虚胖，核对用 `GetTessTriangles`。
- **转换实体引用 / 等距实体（2026-12-20 补）**：`ISketchManager.ConvertEntities()` 本机空转，走 `sketch_convert`（内部 `SketchUseEdge3(Chain, InnerLoops)`）：`faces` 给面上一点 mm（转面边界）、`edges` 给边附近一点 mm（射线选边逐条转）；`loops:"outer"` 默认外环/所选边、`"inner"` **只转内环**、`"all"` 外环+内环（两次调用，转换后 SW 会清选择集）；**没选中也返回 True，判成功只看 `added>0`**。草图态里 `SelectByID2 FACE` 只对与草图面平行/正对的面实测有效，垂直于草图面的面改给 `edges`。不在编辑态起头：`sketch`（已有草图名，含被消耗的草图）/ `plane`（front/top/right/基准面真名）/ `face_point_mm`（直接落在实体面，不建基准面）；`edit` 缺省=还原调用前编辑态（原不在编辑就退出）。等距 `sketch_offset`（`SketchOffset2`）：闭合环 **正数=外扩**、负数内缩；`chain` 默认 true 选一段带整圈；`both` 双向；`cap` 0 不封口/1 圆弧帽/2 直线帽（开放链）；`make_construction:true` 是把**源图元**变构造线；转换出来的引用边（line/arc）可直接当等距源；新段插在 `GetSketchSegments` 列表前面，别按序号认新旧。

### 基准面 / 基准轴
- `axis {refs:["top","right"]}` → `基准轴1`（+Z），名字实读已校验（`nameVerified`）；`plane(axis=…)` 必须用真名。
- `plane` 自己算面再 `8=Distance` 偏移：`mid:[{on:"top"},{face_point_mm:[0,0,0]}]` 中面；`parallel_to`+`through_mm` 过点平行；`tangent_to`+`at_mm` 相切；两参考不平行报 `NOT_PARALLEL`。**负偏移必须给 `flip:true`（OptionFlip）**，否则面贴原地。
- 绕轴转的轴必须落在基准面内：上视+Z 轴 90° 成（n=(1,0,0)），前视+Z 轴 90°/89° 一律 `REF_PLANE_FAILED`。
- `plane(curve, point)` 建的是 3D 草图面：`sketch`/`sweep` 能吃，`extrude`/`cut` 不认（改走角度面或 `feat_sweep_cut`）。

### 特征 / 阵列 / 镜像
- `feat_dome`：**选面必须 mark=1**（`SelectByID2` 到面中心），mark=0 静默空转（不报错、体积不变）；返回恒 Void，靠特征树前后差 + `Dome` 类型自证。圆顶会替代原平面成为新面，后续在其上切槽要画在独立基准面（`plane` 偏移面）。
- `feat_flex`（莫比乌斯环那套）：枚举 0=bend 1=taper 2=twist 3=stretch（文档 1/2 写反），`Angle` 弧度（参数收度）。`bend_axis`/`twist_axis` 须正交；先 `body.Select(False,1)`。`left/right_trim_mm` 是修剪面到 pivot 的**精确距离**（缺省自动用 `GetExtremePoint`）——bend 360° 对 trim 极敏感，差 0.001 就出体积 0 的坏壳（回包 `warning` 非空=变形后体积 0）；`GetPartBox` 虚胖不能拿来算 trim。**配方**：前视矩形 center[0,0] corner[40,2.5] → 拉伸 depth 1000 `end:"mid_plane"` → `feat_flex {type:"twist", angle_deg:180}` → `feat_flex {type:"bend", angle_deg:360, bend_axis:[0,-1,0]}`，两次都不传 trim。Flex 没有改参数 API，要改只能删了重建。
- 薄壁：`extrude`/`cut` 步加 `thin:true` `thickness` `thickness2` `thin_type`（`one_direction`/`opposite`/`mid_plane`/`two_direction`）`cap_ends`（`revolve` 的 `thin` 同义）。**切除首参 `Sd` 必须 True**（`one_direction`）；改完类型要回读否则拿到单向件当双向用。壁长在哪侧由轮廓走向决定（厚度沿法向量）。
- `cut` 盲切默认**双向**：要单向必须 `one_way:true` 且方向自己给（cut 默认朝 −Z，与拉伸相反，要 +Z 加 `reverse:true`）。面上草图法向朝外，穿壁孔一律 `end:"through_all_both"`（单向只朝外切不到料）。键槽内边别与孔壁相切（让进 0.01 mm 就切得动，否则全 `COM_NULL`）。
- `feat_pattern`：线性方向给 `axis`（x/y/z 或向量；靠件上该方向的直边定方向，没有则成 X）；圆周绕 Z 轴或自动建 Z 轴。带修饰特征（拔模等）要写 `features:[…]` 才一起阵。圆周会从干净选择集重试 `attempts` 次（默认 3，回包 `patternAttempts`）：第 2/3 次才成 → 上一步留了脏选择集；次次 3 s+ 才空 → 几何自相交；母特征已被阵过一次再阵→三次全空但每次仅 120–180 ms（先 `inspect` 看特征树）。
  - **`PATTERN_PRECONDITION`（2026-12-20 加，R2）**：圆周阵列动 COM 之前先按 `π·外接圆直径/count` 算每份弧长，`count≥8` 且弧长 < 0.3 mm 直接拒（附"count 建议 ≤ N"）。看到这个码就是**参数本身不成立**，别减小 `attempts` 重试、也别原样重发：降 count、缩窄单份截面，或改线性/镜像。
  - **重试已自适应**：首次回空且耗时 ≥ 3 s（几何问题）不再重复试；只有"秒回"才重试到 `attempts` 次。
  - **母特征名打错**回 `NOT_FOUND` 并列出可当母特征的实体特征（`*Folder`/基准面/原点/草图已排除）——照清单抄名字，别 `inspect` 全树。
- `feat_mirror`：`about` 不过质心抛 `SUSPECT_PLANE` 并给候选（`force:true` 或 `centroid_tol_mm` 可改）；体积没变自动回滚抛 `MIRROR_EMPTY`（**2026-12-21 起判空+回滚不扫树**：空壳 1.8 s / 没建出特征 0.4–0.7 s 内回，文案与成功回包都带 `timing` 分项毫秒）；回包带 `volumeBeforeMm3/AfterMm3/DeltaMm3`、`newMirrors`（本次新建的镜向名；SW 没建出时为空列表）。
- 多边：`feat_fillet`/`feat_chamfer` 直接吃 `edges:[{origin_mm,direction_mm,radius_mm}]`，一轮只出一个「倒角1」；一条没中抛 `NO_EDGE`。**射线必须从零件外朝内打**：从边中点沿 +z 出发会穿过整个零件命中对侧同一条边（实测 4 条竖边只圆到 2 条、体积只减一半 38.63 vs 77.26）——把 `origin_mm` 放到体外（如 z=±85）再指向零件。`feat_shell` 回 ok 恒真，判成功看 `inspect` 特征树有没有 `Shell`。`feat_draft` 的 `neutral` 可点选 `{point_mm,normal}`；`NO_FACE` 会列最大 6 张面。

### 扫掠切除 / 螺旋 / 扭转
- `feat_sweep_cut`（「切除-扫描」面板）：`profile`（草图名）或 `profile_type:"circular"`+`circular_diameter_mm`；`path` 给草图或 `螺旋线/涡状线N`（含「螺旋线」/helix 自动走 `REFERENCECURVES`，否则先试 SKETCH 会命中父草图那条圆）；可选 `thin`+`thickness_mm`/`thin_type`、`merge_smooth`、`start_matching`/`end_matching`、`guides`（mark=8）、`twist`+`twist_angle_deg`。回包 `removed_mm3`（≤0 抛 `SWEEP_CUT_EMPTY`）。选择 mark：(1,4)→失败退回 (0,0)。轮廓 mark=1、路径 mark=4。
- **实体轮廓（SOLIDBODY）本机不可用**（选中类型 76 但 `InsertCutSwept5` 不建特征）→ **进 COM 之前就抛 `SWEEP_CUT_NO_SOLID_PROFILE`**（2026-12-20 起前置，668 ms 回，不再跑完整轮）。改用草图轮廓：把实体截面的边用 `sketch_convert` 投到一张草图里再当 `profile`。
- **`SWEEP_CUT_FAILED` 带候选（2026-12-20 加，R4）**：回包会写「当前件里可用的候选：草图 …；曲线 …」（同名副本 `草图1<2>` 只留一个）。消息里列三因：轮廓没闭合 / 轮廓不在路径起点或平面不垂直 / 路径断开或穿轮廓自相交。**注意失败会在件里留一张空草图**（`草图N<n>`），同一件上反复试扫掠会让特征树越来越乱，试之前先想清楚轮廓与路径的关系。
- **扭转**：路径草图必须**过主轴**（画在右视基准面的 (0,0,0)→(0,17,0) 竖线）；画在前视面上的偏轴切线怎么扭都是直槽。判据：两端模型坐标落主轴线上。
- `sweep` 沿螺旋线曾只出半圈（路径选中父草图圆，已修：路径名含「螺旋线」优先 REFERENCECURVES）。扫掠失败 `GetLastFeatureAdded` 会给旧特征（假阳性）→ 核对 `created[0].name` 是新名。
- `feat_helix` 的 `startPointMm` 不认 `start_angle_deg`：起点恒在 0°，轮廓面按 `(R cosφ, R sinφ, z)` 算。

### 孔
- `hole` / `hole_std`（国标沉孔：`counterbore` GB/T 70.1 / `countersink` GB/T 70.3 90° / `through`；`size=M3–M12`、`fit`）多 `positions` 时通孔一张草图、沉孔一张草图，共 2 个切除特征。
- `hole_wizard`（Toolbox 真异型孔向导，带体积自校验 + 回滚回落）：`type=counterbore/countersink` + `end=through` 可走真向导；普通孔/柱锥沉孔盲孔/两侧贯通走几何等效（`engine=geometry-forced`）。**2026-12-21 起 `type=tap`（GB 螺纹孔）与 `type=pipetap`（锥管螺纹）支持 `end=blind/through` 真向导**：参数 `size`（M6 或 `Rc3/8`，后者内部归一成 `3/8`）、`depth_mm`（底孔深）、`thread_depth_mm`（螺纹深）、`positions`/`face_point_mm`/`face_normal`、`fallback:false`（默认 false）；盲孔底孔深必须 > 螺纹深（相等会触发 SW2024 坏分支）。回包看 `engine=toolbox-wizard`、`threadProps`（Type/TapDrillDiameter/ThreadDepth/ThreadDiameter/CosmeticThreadType）与 `feature`/`sketch` 名（HoleWzd 特征 + 顶层孔位草图，均可用 feat_rename 改成中文名）。改造它前读 NOTES-internals。
- Toolbox 在不在：`(Get-Process SLDWORKS).Modules | ? ModuleName -match 'swtoolbox|swbrowser'`；`sw.GetAddInObject` 假阴性不可信；SW 启动 60–150 s。
- `cosmetic_thread`：`{"op":"cosmetic_thread","edge_point_mm":[6.1,20,0],"size":"M12x1.75"}` → 「装饰螺纹线N」，`CosmeticThread` 注解，体积/表面积不变。

### 工程图
- `drawing`：视图只认中文 `*前视/*上视/*右视/*等轴测`（英文名静默 None 且 0 s）；建完自动回图框（`viewFit`、`oversize`+`suggestedScale`）；`View.Position` 单位**米**，移完 `EditRebuild3` 再读 `GetOutline`。`save` 工程图首次存盘可到 212 s（>40 s 带 `slow:true`），二次 374 ms。
- 明细表/多图纸/局部放大：`dwg_bom`（`TopLevelOnly(2)` 本机出空表已拒绝）；BOM 归属靠 `GetSpecificFeature2().GetAnnotation().Owner`，已封装；`dwg_sheet {action:new}` 建完会 `SetScale`；`dwg_detail_view` 自动回压位置。锚点：`gb_a2` 落 (584,66)；新建图纸格式只有 (10,287)，回包 `anchorNote` 提示改 `useAnchorPoint=false` + `xMm/yMm`。多图纸后标题变「文件名 - 图纸N」，`doc` 传路径最稳。
- 2D 标注：`a`/`b` 传 `drawing_pick` 的行或 `{"index":3}`/`{"type":"EDGE","index":3}`（`kind=radius/diameter` 只给 `a`）；`expect_mm` 一定给（超 `tol_mm` 删刚建尺寸并抛 `DIM_VALUE_MISMATCH`）；两实体必须同源（`MIXED_ENTITY_SOURCE`）；同一条边选两次成不了垂直尺寸。`drawing_dimensions list` 含 `viewKind:"sheet"` 的图纸视图本身。坐标是列主序 3×4 + 比例。

### 剖面视图 `section`
- 显示态不是特征：体积/表面积/bbox 不变，判对错只有出图（`view`/`capture` 会带剖切）。
- `reverse=false`（默认）切掉**基准面法向所指那一侧**（默认可能切光整件 → 加 `reverse:true`）。`on` 走基准面、`face_point_mm` 走实体平面（离线判，与视角无关）；点在曲面上报 `NOT_PLANAR`。
- 剖完文档变脏：只看图就 `{"op":"section","args":{"remove":true}}` 再关。**别调 `GetFirstPlaneParameters()`**（一次即崩 SW）。

### 运动算例 `motion`
- 只作用于装配体，必带 `doc`；`action`：`list`（巡检全部算例）/ `create`（`study`、`duration` 默认 4s）/ `rotary_motor`（`shaft_component`+`shaft_radius_mm` 或 `shaft_face`、`rotor_component`+`rotor_radius_mm` 或 `rotor_face` 默认最大圆柱、`rpm` 默认 60、`motor_name`）/ `linear_motor`（`moving_component`、`direction_component`、可选 `direction_face`/`load_face`、`velocity` 默认 10、`motor_name`）/ `calculate`（`play` 默认 false）/ `results`（可给 `component` + `times`，采样 Transform2 转角与位移）/ `validate`（`expected_study_type`、`min_duration_seconds`、`min_motors`、`require_results`、`require_motion`、`component`）/ `play` / `stop` / `export_avi`（`path`，本机 SP0.1 的 `SaveToAVI` 恒回 `saved:false`）。
- 本机实测：旋转马达 `AEMRotationalMotor`、线性马达 `AEMLinearMotor` 均可建并 `Calculate`；线性 `velocity=10` 实测位移 10000 mm/s（内部按 m/s 计）。结果采样以组件 `Transform2` 为准；`GetAngularVelocity`/`GetEulerAngles`/`GetCMPosition` 在本机 SP0.1 常全 0，不能单独当运动证据。未指定 `study` 时要求唯一或活动算例，多算例时必须点名。

### 显示 / 截图 / 保存
- **特写抓拍（2026-12-20 加）**：整剑图里护手全宽只占约 530 px（全剑 2.47 px/mm，徽章 Ø41 mm≈101 px、X 笔画 2.85 mm≈7 px），别拿整剑图判断毫米级细节。`capture` 传 `zoom_features` 可把局部放大到约 27 px/mm：例 `{"view":"front","zoom_features":["徽章黑座"],"width":2400,"height":2400,"path":"...png"}` 专拍徽章；拍整个护手把各部件特征名都列上（左/右横条+左右翼+徽章+蛇舌）。回包看 `zoomMode/zoomFeatures/zoomMissing/box`，出图后 SW 视角自动回到 ZoomToFit。检查用图可另拍一张降低银 emission 的版本，避免白底高光糊掉轮廓——直接给 `capture` 传 `inspection:true`（默认配 `bg:"dark"`）即可：后台临时把背景设成纯色并把亮色实体换成中灰检查银，拍完自动还原（改文档级显示也会把文档标脏，拍完再统一 save）。
- `view` 出的是看板图，用 PNG/JPG；视角名只是候选（`*Top` 可能上下颠倒、`*Isometric` 可能不自洽）→ 拿 bbox 主轴核对。`view`/`capture` 出图前清选择集、两级关参考几何（文档级改了会标脏，出图先拍完再 save）。
- 另存到「被 SW 占用过」的文件名静默 `SAVE_FAILED`（`save` 传 `path` 前先 `close doc=副本 save:false force:true` 再存；仍不行才关件杀 SW 重开）。
- `open` 默认可写（`readOnly:true` 才只读）。
- `inspect`：`diag:auto`（默认，面数 >150 跳过并说 `skipped:true` 不是失败）；`diag:on` 强制跑（千面件 139 s）；带缓存（同件二调 `cached:true`）；`features:false` 省 2.2 s；`timing` 三段定位慢在哪。千面件别逐步 `inspect`，用每刀 `removed_mm3` 求和验账。`features:true` 时每个特征带 `suppressed`（bool/None），顶层带 `suppressedCount`。
- stdout 只许 JSON（调试打 `file=sys.stderr`）。