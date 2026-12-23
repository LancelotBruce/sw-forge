# 联轴 / Coupling · sw-forge

SolidWorks 2024 自动化技能套件 / 建模桥：模块化工具包（Node JS 工具 + Python 桥 op），共用一条 Python 通道、一个 SolidWorks 实例，默认经 MCP 发现网关或本地 HTTP 桥调用。覆盖草图与特征建模、特征编辑、曲面、钣金、装配与运动算例、工程图 / BOM、参数配置及 DFM 自检，内置计划预检、文档身份绑定、版本门禁、几何回滚与交付审计。

| 包 | 域 | 前缀 | 工具 |
| --- | --- | --- | --- |
| sw-forge | 核心：文档、建模、检查、装配、材料、参考图与开发闸 | `sw_forge_` / `sw_gate_` / `sw_doc_` | 45 |
| sw-forge-feature | 圆角、倒角、抽壳、拔模、阵列、孔、螺纹 | `sw_feat_` | 23 |
| sw-forge-surface | 曲面 | `sw_surf_` | 6 |
| sw-forge-mesh | STL 导入与比对 | `sw_mesh_` | 3 |
| sw-forge-param | 尺寸、配置、方程式 | `sw_param_` | 5 |
| sw-forge-drawing | 工程图、明细表、国标查表 | `sw_dwg_` / `sw_gb_` | 15 |
| sw-forge-sheetmetal | 钣金（基体法兰、褶边、展平） | `sw_forge_sheet_metal` | 1 |
| sw-forge-analysis | DFM 工艺自检与分析校验 | `sw_forge_dfm_` | 2 |

共 **100 个注册工具 / 桥 117 个 op**（口径按 2026-12-22 代码实读 + 桥 `/health` 的 `opCount`；草图补缺 `sketch_convert` / `sketch_offset`、`win_frame` 与压缩/解除压缩 `feat_suppress` / `feat_unsuppress`、离线队列 D6 `file_index` / `file_rename`、D5 `undo` / `redo`、G5 `delivery_audit`、S4 `verify_delivery` 已计入）。离线队列同时落地：M1 MCP 发现网关（默认 `tools/list` 3 入口：`sw_search_tools`/`sw_describe_tool`/`sw_call_tool`，`SW_FORGE_MCP_DISCOVERY=full` 回退旧 8 工具）、M6 `capabilities.py` 版本门禁（默认只放行 SW2024 major 32，未验证回 `SW_HOST_VERSION_UNVERIFIED` + `blocked:true`/`retryable:false`）、M5 `lookup_api` 文档收口；M2 计划预检 + `plan_digest` 两步提交最小版（`packages/core/py/plan_gate.py` 写 op 统一闸门：`plan:true` 预检不改模型/不保存，原样带 `plan_digest` 提交，改参报 `PLAN_DIGEST_MISMATCH`；`sw_forge_build` / MCP `sw_build` 已带字段，其余写 op 走 `/op` / `sw_op`；SW2024 SP0.1 实机验收 + golden PASS）、M3 文档目标身份绑定（`doc_guard.py` 写前核对 PID / configuration / `update_stamp`，变化报 `SW_INSTANCE_MISMATCH`，确认当前目标加 `rebind_doc:true`；`status` 回 PID/配置/更新戳；SW2024 SP0.1 实机验收 + golden PASS）、M4 COM 批量标志与写时暂停刷新（`sw_com.command_batch`：op 内 `ISldWorks.CommandInProgress=True` 合并连续 COM 刷新，写 op 暂停 `IModelView.EnableGraphicsUpdate` 并在结束恢复重绘；异常/超时强杀后的陈旧标志由下一次连接自动恢复并回读；`SW_FORGE_COM_BATCH=0` / `SW_FORGE_COM_PAUSE_GRAPHICS=0` 可关；SW2024 SP0.1 A/B：`param_set` 2.44s→1.81s（1.35×）、`inspect` 4.65s→0.52s（8.92×），golden PASS）。
17 个 op 只有 op、没注册 JS 工具：`ref_trace` / `ref_overlay`（纯图像，故意不注册，走 `sw_op`）+ `check_retention`（D8 设计约束保留检查：只读遍历特征树/装配配合/外部参考，统计有效引用计数并列出失效配合、断链参考与错误特征，12-22 加，走 `sw_op`）+ `mesh_to_surface`（封存未注册）+ `win_frame`（隐藏/恢复 SW 主框架，K5，走 `sw_op`）+ `feat_delete` / `feat_rename` / `sketch_cleanup` / `sketch_info`（特征/草图清理、改名与草图回读）+ `feat_suppress` / `feat_unsuppress`（特征/草图压缩与解除压缩，12-21 加，走 `sw_op` / `sw_feat` 的 `suppress` / `unsuppress`）+ `motion`（Motion Study 运动算例：list/create/rotary_motor/linear_motor/calculate/results/validate/play/stop/export_avi，12-21 加，走 `sw_op`）+ `combine`（实体布尔运算：add 合并 / subtract 差 / common 交，D4，12-21 加，走 `sw_op`）+ `verify_delivery`（交付证据链：比对 save/export 回执并在 `reopen:true` 时关闭重开 `.sldprt` 核对哈希/体积/bbox/特征错误，S4，12-22 加，走 `sw_op`）+ `selftest` / `health_check` / `recover`（D7 端到端自检、G3 只读诊断与安全无损恢复：清遗留 CommandInProgress / 恢复图形刷新 / 关 SW 模态错误框，12-22 加，走 `sw_op` 或 HTTP `/op`；配套 `scripts\doctor.py` 只读体检 S5）。只装 core 就能跑；功能包按需装，没装的前缀不会出现在工具列表里。

随时可复核（改完代码跑一下，文档对不上会直接告警）：`python scripts\contract.py --check`——唯一同源账本是根目录 `contract.json`（从代码扫描生成：工具→op 映射、op 摘要与所在文件、MCP 工具、只有 op 名单、支持等级），同时核对本表、下文「只有 op」句和 TOOLS.md / SKILL.md 的计数、清单覆盖与支持等级摘要；`python scripts\coverage_report.py` 输出只读覆盖度报表（支持等级分布 + 分包统计 + COM 引用文本近似，非类型库精确覆盖率）。新增 op 只改 `ops_*.py` 一处，并在 `packages/core/py/support_levels.py` 登记等级，再跑 `python scripts\contract.py --sync` 重写契约并把三份文档计数改对。旧的 `pwsh -NoProfile -File scripts\count-tools.ps1`（加 `-Json` 出机器可读结果）仍在，按代码实读 + 桥 `/ops` 现场对账。异形孔向导改动另跑 `node scripts\smoke-hole-toolbox.mjs`（工具层，不连 SW）和 `python scripts\regression_hole_wizard.py`（实机：M6/Rc3/8 真向导、等深保护、改名预检、`sketch_cleanup` 不误报孔位草图）。


<!-- support-levels:start -->
> **支持等级（自动生成，源 `packages/core/py/support_levels.py`）**：工具 stable 97 / beta 3 / experimental 0 / deprecated 0 · op stable 109 / beta 7 / experimental 1 / deprecated 0 · 合计 stable 206 / beta 10 / experimental 1 / deprecated 0；非 stable 项调用成功回包追加 `warning`（不改变 `ok`/`data` 主结构）。
> 非 stable：`feat_edit`(beta)、`feat_flex`(beta)、`feat_sweep_cut`(beta)、`mesh_to_surface`(experimental)、`motion`(beta)、`ref_overlay`(beta)、`ref_trace`(beta)、`sw_feat_edit_feature`(beta)、`sw_feat_flex`(beta)、`sw_feat_sweep_cut`(beta)、`win_frame`(beta)。
<!-- support-levels:end -->

## 安装

推荐直接用通用安装器（写配置 + 生成启动器 + 同步技能 + 起桥自检）。外部用户可直接在 PowerShell 一键安装（下载最新 Release 后调用本安装器，见根 README「一键安装」）：

```powershell
irm https://raw.githubusercontent.com/LancelotBruce/sw-forge/main/install.ps1 | iex
```

从源码或已解压的安装包安装：

```powershell
pwsh -NoProfile -File scripts\install.ps1
```

宿主里用 JS 工具包时，用 `file:` 依赖或本地路径指向本仓（不是 npm 注册表）：

```powershell
# 在宿主工程目录里
npm install <本仓库路径>\sw-forge\packages\core
npm install <本仓库路径>\sw-forge\packages\feature   # surface / mesh / param 同理
```

装完重启宿主。改 `lib/` 或 `index.js` 要重启；改 `py/` 走桥的 `sw reload`（有 op 在跑会被拒，`-Force` 才中断）。

**改完之后、重载之前**先对一遍仓库与已安装副本的差异——`node_modules` 里放的是**实副本**，
不同步就会出现"改了、重载了、没生效"：

```powershell
pwsh -NoProfile -File scripts\diff-installed.ps1 -InstallRoot <宿主 node_modules>
pwsh -NoProfile -File scripts\diff-installed.ps1 -InstallRoot <宿主 node_modules> -Apply   # 只增改、不删除
```

前置：Windows、SolidWorks 2024 已手动打开、Python 3.9+ 并装了 `pywin32`。
桥的部署检查单在 `tools\sw-forge-bridge\README.md`（换机器只照那一份走）。

## 工程纪律

`docs\CONVENTIONS.md`：单文件 3000 行红线（当前 `sw_com.py` 7 417 行已越线，待拆）、事故写进代码注释、
提交信息可回溯、`.ps1` 必须 UTF-8 带 BOM（PowerShell 5.1 否则解析失败）。

## 豆包侧技能（sw-forge）

`docs\skills\sw-forge\` 是豆包用户技能的唯一源：主 `SKILL.md`（约 15 KB，只放入口/铁律/工作流/路由/op 索引/高频坑）+ `references\` 6 个主题文件（`sketch-datum` / `feature-edit` / `drawing` / `delivery-verify` / `troubleshooting` / `com-quirks`，按需读，完整参数与旧坑位 1:1 迁入）；`NOTES-internals.md` 只在仓库、不装进豆包。
仓库只留这一份最新版，不存历史版本——要回旧版用 git。装进豆包（主文件与 references 一并同步并校验哈希）：

```powershell
pwsh -NoProfile -File scripts\install-skill.ps1          # 装/更新（内容一致就不动）
pwsh -NoProfile -File scripts\install-skill.ps1 -DryRun  # 只看差在哪
```

落到 `%USERPROFILE%\Doubao\skills\sw-forge\SKILL.md` 与 `references\*.md`，豆包下次新开会话即生效。

## 目录与配置

所有运行期目录由两根基推出（代码/文档不写死盘符）：

- `SW_FORGE_HOME`：代码根（仓库的 `sw-forge/`），默认按脚本位置反推
- `SW_FORGE_WORK`：数据根，默认 `%LOCALAPPDATA%\sw-forge`（含 `out` / `shots` / `logs` / `tests`）
- 配置文件 `%APPDATA%\sw-forge\config.json`（`SW_FORGE_CONFIG` 可覆盖），键：`home` `work` `python` `sw_exe` `bridge_port` 及单项目录覆盖
- 单项环境变量（优先级最高）：`SW_FORGE_OUT_DIR` `SW_FORGE_SHOTS_DIR` `SW_FORGE_LOG_DIR` `SW_FORGE_TEST_DIR` `SW_FORGE_RECLAIM_DIR` `SW_FORGE_PYTHON` `SW_EXE` `SW_BRIDGE_PORT`
- SolidWorks 模板目录：`SW_FORGE_BOM_TEMPLATE_DIR` / `SW_FORGE_DRAWING_TEMPLATE_DIR`（不设则按安装目录自动找）

## 通道约束

SolidWorks 单实例，"当前选中了哪个面、哪条边"是全局状态。只有 core 起 Python 进程并持有唯一桥；功能包只发 op 名，不 import 核心代码，靠三个 `Symbol.for` 键共享同一个单例。

新增一个域：写 `py/ops_<域>.py` 导出 `OPS`，在包的 `index.js` 里 `addOpsDir(join(HERE, 'py'))`，主循环不用改。

## 已知限制

- Simulation：`cosworks.dll` 是纯 C++ 接口，需 `ISldWorks::LoadAddIn` 传 DLL 路径，不能靠 AddIn 自动加载
- 只读文档跳过 `Save2`，否则模态框会卡死 SolidWorks 主线程（现在前置 `is_read_only` 守卫，直接回 `READ_ONLY_DOC`）
- 草图步骤偶发阻塞（未复现，不加重试）
- `sw_feat_edit_feature` 统一编辑已有特征：圆角/倒角/拉伸切除/抽壳/旋转/拔模/圆顶/螺旋线/线性阵列/圆周阵列/异型孔向导已接入（旋转改 `angle`/`angle_deg`，度，(0,360]；拔模改 `angle`/`angle_deg`，度，(0,90)，仅改拔模角，方向/中性面需重建；圆顶改 `height`/`height_mm`，mm，仅改圆顶高度，反向/椭圆/目标面需重建；线性阵列改 `count`/`instances`、`spacing_mm`/`spacing`；圆周阵列改 `count`/`instances`、`total_angle_deg`/`angle_deg`/`angle`，度，(0,360]；阵列方向/轴/翻转/等分/几何图案需重建；异型孔向导 `HoleWzd` 改 `size`/`diameter`/`depth`/`thread_depth`/`counterbore_*`/`countersink_*`，仅 scope=current，走 `IWizardHoleFeatureData2`+`ModifyDefinition`，规格变更可能重命名并回 `featureAfter`；写后回读+重建校验，失败自动恢复旧值）；其余特征类型暂未接入，原始尺寸可用 `sw_param_set` 或重建
- 参数命名历史包袱：几何参数 snake_case、文档级参数 camelCase；两种写法都收（`readOnly` / `read_only`），新工具建议统一 snake_case

## 仓库

本仓只含插件包根，不含 lessons 与实验记录。研究仓见 `LancelotBruce/sw-forge`。
