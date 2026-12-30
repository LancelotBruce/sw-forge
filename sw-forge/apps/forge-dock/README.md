# ForgeDock · 锻坞（MVP）

SW Forge 的桌面旁路辅助工具：**只负责监听、更新检查与 Bug 上报**，不是建模必选组件；建模能力在 SW Forge skill / 整合包 / 桥里，Dock 不开也不影响建模。

> 工作站首次安装教程见 [`docs/workstation-guides/`](../../docs/workstation-guides/README.md)：当前已完成 [豆包工作站](../../docs/workstation-guides/doubao.md)，其余工作站后续补充。

## 启动

```powershell
# 直接启动（保留控制台日志）
python.exe C:\Temp\internal\repo\sw-forge\apps\forge-dock\main.py

# 桌面快捷方式启动（无黑框，走 pythonw）
# 已创建：C:\Temp\ForgeDock.lnk
```

依赖：`PySide6-Essentials>=6.8`（已装在本机 `python`）：

```powershell
python.exe -m pip install -r requirements.txt
```

### GitHub 身份登录配置

首次使用 GitHub 登录前，需要准备一个 GitHub OAuth App（只需公开的 Client ID）：

1. 打开 GitHub `Settings → Developer settings → OAuth Apps → New OAuth App`。
2. Application name 填 `ForgeDock`；Homepage URL 可填项目仓库地址；Authorization callback URL 填 `http://127.0.0.1/`。
3. 勾选 `Enable Device Flow`，创建后复制 Client ID。
4. 在 ForgeDock「设置与关于 → GitHub 身份登录」点「配置 Client ID」粘贴；也可以设置环境变量 `SW_FORGE_GITHUB_CLIENT_ID`，或在 `config.json` 写入 `github_client_id`。

登录状态保存在工作目录的 `forge-dock-github.json`，其中 token 使用 Windows DPAPI 加密，不保存 GitHub 密码；`client_secret` 不进入客户端。

完整登录流程、异常状态与边界见 [ForgeDock GitHub 身份登录流程（Device Flow）](../../docs/FORGEDOCK-GITHUB-LOGIN.md)。

## 当前功能

- **开始**：状态驱动的第一页，第一次使用先完成部署。顶部一句话显示整体状态（待部署 / 待接入 / 待连接 / 已就绪）；「部署仓库内容」卡片显示保存路径并设置下载路径（默认 `Dock 安装目录\downloads`），「下载仓库内容」从 GitHub 下载 `main` 分支源码 ZIP，界面显示下载/自动解压进度条，完成后自动解压到 `<下载路径>\sw-forge`（不保留压缩包），并读取 `package.json` 在「仓库内容」卡片显示版本号（如 `v0.2.3`）；下方展示仓库内容、Agent 接入、本地桥、SolidWorks 四项就绪检查；仓库已下载后展开最近失败 op 与实时日志流（只读状态，不提供启动/重载桥或执行 op；安全门禁拦截不计入「最近失败 op」）
- **日志监控**：每 1 秒增量读取 `bridge-events-*.jsonl`、`run-*.jsonl`、`sw-bridge-stderr.log`、`forge_mcp.log`，并只读扫描 SolidWorks 错误/警告弹窗、来源进程为 `SLDWORKS.exe` 的系统提示音与 Windows 事件日志中的崩溃/卡死记录（来源「SW 弹窗」）；有可见弹窗时提示音自动去重，未检测到弹窗的提示音记为警告；新增「监控自身」来源，日志目录不存在、来源丢失/读取失败、弹窗/提示音/崩溃扫描失败、连续轮询失败时主动告警并在恢复后记录恢复信息；新增「Dock 存活」来源：Dock 每 5 秒把 pid、启动时间、最后存活时间、日志同步轮次/新增事件/来源健康与桥/SW 状态原子写入工作目录 `forge-dock-alive.json`，每 60 秒向 `forgedock-dock-life.jsonl` 追加一条存活+日志同步摘要，启动、正常退出及检测到上次非正常退出时也会各记一条（正常心跳为信息级，异常退出提醒为警告级但不弹托盘）；弹窗与监控事件追加到 ForgeDock 自有 `forgedock-monitor-events.jsonl`，重启后可回查，启动时仍挂着的报错弹窗会补记但不告警；按来源/级别筛选、搜索、查看原始行、复制（「只看异常」默认勾选，正常桥事件与 op 明细仍完整写入日志，取消勾选即可查看）；右侧动作区顶部显示错误/告警数量，支持勾选「只看错误/告警」筛选失败、已拦截、回滚/警告及伴随提示音/弹窗的动作，并用红色/黄色底色和标记高亮；动作行只保留时间、工具、调用的特征、短状态与用时，其余摘要、文档、说明、告警和原始记录在下方「动作详情」中查看；右侧动作流只显示当前活动零件的最近一段动作，切换零件后自动刷新，旧零件记录不在这里显示（原始日志仍保留）；「动作详情」右上角提供「存为失败用例」按钮：仅失败/拦截/回滚动作可用，把 op、args、错误码与原始日志写入工作目录 `regression-cases/CASE-*.json` 供后续回归，只归档、不自动重放；打开「多选」后可勾选多条日志，合并成一份 Bug 报告；新产生的错误/警告触发托盘通知，顶部导航「日志监控」显示红色未读点，同一错误 60 秒内去重；连续重复的同一错误/提示音不再新增行或重复托盘提示，而是合并回首次告警行，保留原 warn/error 级别与 alert 标记，并在行文本和详情中显示「连续 N 次（最近 HH:MM:SS）」；`sw-bridge-stderr.log` 明确错误行、构建步骤未落特征树、MCP 明确异常都会标为错误/警告并告警；新 run 文件出现时先补读旧文件尾行再切换；安全门禁拦截（`DOC_REQUIRED` / `DOC_AMBIGUOUS` / `USER_DOC_UNCONFIRMED` / `SW_INSTANCE_MISMATCH` / `SW_DOCUMENT_STATE_UNAVAILABLE`）单独显示为「已拦截」，不触发托盘告警与未读红点；点击日志行即标为已读，支持「全部已读」与「清除已读」（已清除日志会记录在本机 `forge-dock-log-state.json`，重启后不再显示）
- **Agent 切换**：检测已接入的 SW Forge MCP，显示当前占用、进程 PID、探针来源并支持切换/关闭连接；页面下方内嵌「工作站安装教程」卡片，通过下拉框在豆包、WorkBuddy 等工作站教程之间切换，教程源文件在 `docs/workstation-guides/`（新增 `<工作站>.md` 后自动显示）
- **开发进度**：内嵌 SW Forge 技能树可视化，实时只读扫描当前工作区源码构建（不依赖 `contract.json` 是否同步）；工具栏下拉可在两种视图间切换——**能力包视图**按 `能力包（中文一级）→ 中文用途分组（二级）→ 技能叶` 展示当前注册工具与 op-only 技能；**架构分层视图**把六层排成一排层柱：一层一列，从左到右依次是 `L0 原生 COM → L1 底座 sw_* → SH 共享工具层 → L2 语义 ops_* → L3 网关与契约 → L4 消费端与细分工具`（层与层之间画流向箭头）；每列默认收纳成窄柱，只显示层名与一层规模，点层头在该列里纵向展开 `层内分组 → 模块 / 接口 / 工具`，再点一次收回；展开的列会变宽，画布总宽超过视口时由横向拖动条滚动；层头标规模（COM 名字数 / 模块数与行数 / SH 四类件数 / op 数与能力域数 / 网关文件与契约段 / 工具数与 MCP 数），点模块或 op 叶在详情条追加该文件的**跨层 import 出边**（COM / L1 / L2 / GW / SH / 同层 / 外部，含主要依赖与边界命中，按 `layer_boundary_baseline.json` 扣除登记例外；COM 名字、契约段、JS 工具如实标不适用），架构视图下不显示等级筛选（`beta` / `op-only` 对有等级语义的叶不适用）、图例换成 COM 名字 / 模块文件 / op / 工具 / beta 工具 / 契约段；分组表（L0 COM 五组、L1 六组、L4 工具包）带**映射覆盖门**——代码里出现但没登记的对象会落进「未登记」分支并记账，空选中时详情条直接给结论（全 0 报绿，有缺口报黄并列出对象），构建期测试对同一份 `archIssues`/`coverage` 双向断言；层徽标与叶角标的数字全部当场现算（点名密度、逐行文件行数、op 与工具/能力域计数），只有 op 语义 / 不变量 / SH 登记几段条数来自 `contract.json` 快照，快照落后于源码时详情条会标黄并写明快照时间与更新的源文件数；频次热力在架构视图同样可用，但只覆盖 op 叶与工具叶（工具按它暴露的全部 op 求和），COM 名字 / 模块文件 / 契约段标为无频次、保持原色且不进「已用 X/Y」分母；工具栏「横向铺开」只作用于能力包视图：勾选后画布宽度改由内容决定（每个分组一行排开、叶不再换行）并启用横向滚动条，可横向拖动查看长分组，取消勾选即复位为按视口宽度换行且高度回到原值；架构视图本身按列铺开，进入该视图时此开关自动隐藏；两种视图共用同一套画布与检索/折叠/筛选（启动参数 `--tree-view arch` 可直接落到架构视图），进入页面或源码变化后自动刷新并保留筛选/折叠状态；支持搜索、按能力包筛选、只看 beta / op-only / 版本不适配、单包折叠与全部展开/折叠，悬停分组看用途说明，悬停或点击技能叶查看 op、形态、等级与说明；开发者模式下热力支持「成功频次 / 失败次数」切换（失败模式使用橙红分档与 `!N` 角标，悬停同时显示成功与失败/拦截统计及最近错误）
- **Bug 上报**：默认只显示标题、现象、反馈人邮箱三个字段，op/错误码/复现步骤/日志行数等收在「高级选项」里；表单/日志告警预填后生成 `report.md/json`、`bundle.zip`、`bug_report.eml`（离线 ops_bug 独立进程读取最新本机配置），历史报告双击打开所在目录；勾选隐私确认并填写反馈人邮箱后可点「发送报告」，由 ForgeDock 经 FlowForm 表单中转一键发送到固定收件人；不需要邮箱授权码或本机邮件软件，报告正文直接写入邮件（不随邮件发送附件，`bundle.zip` 保留在本机报告目录）
- **设置与关于**：路径/配置展示（含 Bug 报告收件人）、Agent 接入检查与 MCP/skill 配置查看、版本信息、GitHub Releases 更新检查与发布页入口；仓库内容下载与保存路径在「开始」页操作；顶部可勾选「开发者模式」
- **GitHub 身份登录**：设置页提供「GitHub 身份登录」卡片，使用 GitHub OAuth Device Flow 登录（客户端只保存公开的 `client_id`，不内置 `client_secret`，不接触 GitHub 密码）；登录后把 GitHub 用户信息与 token 用 Windows DPAPI 加密缓存在本机，启动时直接读取缓存、不主动联网，网络波动不会导致反复掉线；支持手动「校验登录」与「退出登录」。当前阶段只接入身份登录，开发者模式门禁后续再接入
- **开发者模式（设置页勾选）**：开启后顶部导航显示「开发者」页。本地实时扫描 `packages/**` 与 `scripts/contract.py`（不依赖 `contract.json` 是否同步），统计工具/op 数量；点「刷新本地 + 云端」或右上角「刷新状态」时先 `git fetch`，再只读扫描 `origin/main` 的代码，对比出「未上传」「有本地改动」「已上传」「云端独有」项；支持只看待处理项、复制未上传清单；新增「工具使用次数」卡片：只统计 `run-*.jsonl` 中 `kind=op` 且 `ok=true` 的成功调用（`build` 子 step、失败/拦截/回滚及 Dock 内部 `doc_tree` 不计），每次成功返回 +1，按工具汇总并显示最近成功时间与暴露类型（按当前契约标注为「正式工具 / op-only / 网关辅助 / 未登记」）；历史状态里的旧 op 别名（如 `units`）会自动归并到规范工具名，同一批重复记录去重，保证总次数与各工具分项合计一致；另从 `forge_mcp.log` 单独统计发现类调用（`sw_search_tools` / `sw_describe_tool` 的成功返回，不混入工具总次数，`sw_call_tool` 对应的实际 op 不重复计）；新增「失败 / 拦截统计」卡片：单独统计 `ok!=true` 的调用，按工具和错误码汇总次数、最近错误码、最近失败时间及说明，不影响成功次数；计数保存在工作目录的 `forge-dock-usage.json`，可手动清零并从当前日志末尾重新统计；开发者模式下技能树页额外显示「频次热力」开关：勾选后按成功调用次数分 5 档给技能叶着色、底部热度条与 `×N` 角标，并在分支/能力包显示已用数与累计次数；旁边「近7天 / 近30天 / 累计」下拉框切换热力时间范围（默认近7天，近7天成功档位为 0 / 1–4 / 5–19 / 20–49 / 50+，近30天与累计为 0 / 1–9 / 10–39 / 40–99 / 100+；累计总账始终保留，详情同时显示当前窗口与累计次数）；旁边的指标下拉框可切到「失败次数」（0 / 1–2 / 3–9 / 10–29 / 30+，橙红分档与 `!N` 角标，包/分支显示失败数与合计），悬停提示和底部详情同步显示成功次数、最近成功时间、失败/拦截次数、最近错误码与最近失败时间；关闭开发者模式自动隐藏并清空热力显示
- **托盘**：关闭窗口收到托盘，右键可显示 / 查看日志与告警 / 生成 Bug 报告 / 退出；有未读告警时顶部导航与托盘提示显示数量

## 边界

- Dock 是可选辅助工具，不是 skill / 整合包的必需依赖；不承担建模、执行 op、管理 SolidWorks
- 本地桥默认只监听状态；提供用户主动点击的「一键启动本地桥」按钮（调用 `sw.ps1 -Up`），不做静默自动拉起，也不提供执行 op
- 不直接调用 SolidWorks COM，全部经 `swd.py` HTTP 桥
- 开发进度页只读扫描当前工作区源码做可视化展示，不修改契约、不新增/执行 op；技能树视图属于辅助信息，不是建模能力入口
- 日志监控只读本地日志文件、SolidWorks 可见弹窗文本、来源进程为 `SLDWORKS.exe` 的 Windows 系统提示音事件与 Windows Application 事件日志：不录音、不写 SW/桥/Agent 原日志、不发送窗口消息、不自动重启桥/重载/操作 SolidWorks；仅向自有派生事件文件 `forgedock-monitor-events.jsonl` 追加弹窗/提示音与监控自身事件，并写 Dock 自有存活状态 `forge-dock-alive.json` 与存活/同步日志 `forgedock-dock-life.jsonl`；告警只提示，处置动作仍由用户点击
- 日志监控覆盖 SW Forge 自身日志、`forge_mcp.log`、SolidWorks 错误/警告弹窗、提示音与 `SLDWORKS.exe` 崩溃/卡死事件、Dock 自身存活与日志同步记录，以及监控来源自身健康；不读取豆包宿主/其他应用日志
- 开发者模式对仓库只读：不自动 push、不运行 `contract.py --sync`、不 checkout 或修改工作区；云端扫描通过 `git fetch` + `git archive` 读取远端提交，fetch 失败时回退到上次同步的远端引用并明确提示；工具使用次数与失败/拦截统计只读取本机 `run-*.jsonl` 和 `forge_mcp.log` 增量追加到 Dock 自有 `forge-dock-usage.json`（同时保存每日分桶供时间窗聚合；v1 状态首次加载时按现有日志回填，缺失旧日志归到统计起点日期，累计总数不变），不修改 SW Forge 工具包、契约、桥日志或 Agent 日志；「存为失败用例」仅在用户点击时向工作目录 `regression-cases/` 写入用例 JSON，不执行任何工具或写回 SW 文档
- GitHub 身份登录当前只负责确认 GitHub 账号身份，不替代开发者模式口令/白名单门禁；本地 Python 程序仍可能被修改代码绕过，不能当作强 DRM
- 不内嵌 AI 对话（仅 MCP / skill 接入入口）
- 更新源固定为仓库 GitHub Releases（`LancelotBruce/sw-forge`）：检查更新只读取最新 Release 标签，下载按钮打开 Release 页面，不在程序内覆盖安装
- 发送前需勾选隐私免责提示；点击「发送报告」由使用者主动触发，ForgeDock 经第三方表单中转（FlowForm）发送，报告内容会经过该服务；收件人固定走 `bug_report` 配置/常量，不回退到外部邮件客户端

## 自检

```powershell
python.exe main.py --selftest
```
