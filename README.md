# sw-forge

![version](https://img.shields.io/badge/version-0.2.3-blue) ![platform](https://img.shields.io/badge/SolidWorks-2024-orange) ![python](https://img.shields.io/badge/Python-3.9%2B-green) ![license](https://img.shields.io/badge/license-MIT-green)

**面向 SolidWorks 2024 的自动化技能套件**：仓库分为两部分——**完整的 SW Forge 工具包**（主产品，负责建模、编辑、装配、出图与校验）和**可选的 ForgeDock 辅助 Dock**（旁路辅助，只负责更新检查、接入检查、日志监控、开发进度展示与 Bug 上报）。

SW Forge 通过一条本地 Python COM 桥驱动 SolidWorks 2024 实例。给 AI 助手接上它，就能用一句话完成建模、改特征、调参数、装配检查、出工程图和导出图纸；也可以直接当命令行 / HTTP / MCP 接口用脚本调。

> **持续更新中，工具还未实测。** 部分能力的真机 SW2024 验证记录与逐项工具清单见 [`sw-forge/TOOLS.md`](sw-forge/TOOLS.md)，逐版变更见各包 `CHANGELOG.md`。

## 两部分组成

| 部分 | 定位 | 负责什么 | 是否必需 |
| --- | --- | --- | --- |
| **SW Forge 完整工具包** | 主产品 / 建模核心 | 本地桥、MCP / HTTP / CLI、八个能力包、Agent 技能与安装脚本；完成建模、编辑、装配、出图、校验与导出 | **必需**（建模能力都在这里） |
| **ForgeDock · 锻坞** | 可选旁路辅助 Dock | GitHub Release 更新检查与下载入口、Agent 接入状态检查、只读实时日志监控与告警、开发进度技能树可视化、Bug 上报 | **可选**（不安装、不启动都不影响建模） |

ForgeDock 不是建模控制台，不负责执行建模 op、启停或重载桥，也不管理 SolidWorks。它只是工具包旁边的监听、更新与上报助手；只使用 SW Forge 完整工具包即可完成全部建模工作。

## 能做什么

| 包 | 能力 |
| --- | --- |
| `sw-forge`（core，必装） | 文档生命周期（新建/打开/保存/关文档回收）、建模（草图、拉伸/切除含薄壁、旋转、放样、扫掠）、草图工具（转换实体引用、等距、镜像、面上草图、基准面/基准轴）、尺寸标注与参数化、质量属性与拓扑自检、装配（组件账/插入/固定/浮动/配合/干涉/BOM）、材料、抓拍看板、录制回放、参数扫描、开发闸 |
| `sw-forge-feature` | 选面选边、圆角、倒角、抽壳、拔模、阵列、标准孔/异型孔向导、实体螺纹与装饰螺纹、扫掠切除、圆顶、投影曲线、分割线、镜像、Flex、改特征（受限） |
| `sw-forge-surface` | 曲面：旋转、扫掠、放样、补面、缝合、加厚 |
| `sw-forge-mesh` | 网格与 STL：导入、三角面统计、bbox 对比 |
| `sw-forge-param` | 尺寸、配置、方程式 |
| `sw-forge-drawing` | 工程图：四视图、标题栏、模型尺寸导入、2D 标注、剖视、局部放大、图纸管理、GB 明细表/BOM、DXF·DWG 导出、国标查表与文本核查 |
| `sw-forge-sheetmetal` | 钣金：基体法兰、褶边、展平与折回 |
| `sw-forge-analysis` | DFM 工艺自检与内置工艺档位 |

常见任务举例：

- **从零建一个零件**：画草图 → 拉伸/切除/旋转/放样/扫掠，支持薄壁、面上草图、基准面偏移/角度/中点/相切。
- **改已有零件**：标驱动尺寸 → 改值 → 方程式联动；圆角/倒角/抽壳/拔模/阵列/孔/螺纹/扫掠切除/Flex 等特征。
- **装配**：插零件、固定/浮动、重合/同心/平行/垂直/相切/距离/角度/限位角度/锁定/对称配合（基准面或实体面）、干涉检查、BOM。
- **出图交付**：四视图/剖视/标题栏/孔径标注/国标文本核查，导出 STL / STEP / PDF / DXF / DWG。
- **对照参考图建模**：从参考图提取轮廓点（`ref_trace`）、渲染图与参考图三栏叠图算 IoU（`ref_overlay`）、抓拍看板四视角比对。

功能包不装就不出现对应工具，不占上下文。另有纯图像 op（`ref_trace` / `ref_overlay`）不注册为工具，走 `sw_op` 调用；`mesh_to_surface` 封存未注册（SW2024 的 `SurfaceFromMesh` 恒失败）。

## 有哪些特点

- **真机验收、数据自证**：每一步回读体积、面积、包围盒、重心，体积对不上就是画错了；金样本回归通过。
- **失败可回滚**：多步建模原子回滚；参数改值回包带改动前后的包围盒；关键特征（异型孔、扫掠切除、镜像等）带体积自校验，不达标自动回滚并报错。
- **单实例安全**：SolidWorks 是单实例，"当前选中了什么面/边"是全局状态——只由 core 持有一条 Python 通道串行处理，功能包只发 op 名，不抢选择集。
- **按域拆包**：core / feature / surface / mesh / param / drawing / sheetmetal / analysis 八个包各管一域，接口簇不同（`IFeatureManager.Feature*` / `I*FeatureData` 两步式 / `IMeshBody` / `IDimension`），按需装。
- **文档生命周期管理**：`close` 先保存再关闭，自动回收内存；归属簿只关本桥动过的文档。
- **可观测**：操作流水账、录制回放、桥健康检查与看门狗（只告警不杀进程）。
- **三种接法**：HTTP 桥（`127.0.0.1:47901` 起自动让端口）、MCP（`python forge_mcp.py` stdio 或 `--http`）、命令行 `sw <op> '<json>'`；目录全走配置/环境变量，换机只跑一次安装器。
- **纯 Python + Node，无重量级依赖**：桥零第三方依赖；COM 侧只用 `pywin32`；纯图像 op 只用 Pillow。

## 前置条件

1. **Windows**，**SolidWorks 2024**（或 2025）已安装并能手动打开零件——桥不负责启动 SolidWorks。
2. **Python 3.9+**（实测 3.12），并安装 `pywin32`：
   ```powershell
   python -m pip install pywin32
   python -c "import win32com.client; print('ok')"   # 应打印 ok
   ```
3. **Node.js**（仅在宿主里装 JS 工具包时需要；纯命令行 / HTTP / MCP 调用不需要）。

## 安装与通用化设置（换机不改代码）

### 一键安装（推荐）

在 PowerShell 中运行：

```powershell
irm https://raw.githubusercontent.com/LancelotBruce/sw-forge/main/install.ps1 | iex
```

安装器会下载最新 Release 的 `sw-forge-bundle.zip`，解压到 `%LOCALAPPDATA%\sw-forge\app`，然后自动执行内置安装器（写配置、生成启动器、同步技能、起桥自检）。也可以先下载脚本再传参数：

```powershell
pwsh -NoProfile -File install.ps1 -NoStart -NoSkill
```

### 从源码安装

代码和文档里不写死盘符：所有目录都从两个根变量推出来。

| 变量 | 含义 | 默认值 |
| --- | --- | --- |
| `SW_FORGE_HOME` | 代码根（仓库的 `sw-forge/` 目录） | 按脚本 / 模块自身位置反推 |
| `SW_FORGE_WORK` | 数据根：`out` `shots` `logs` `tests` `reclaim` 都在它下面 | Windows `%LOCALAPPDATA%\sw-forge`；其他平台 `~/.local/share/sw-forge` |

一次装好（写配置 + 生成启动器 + 同步技能 + 起桥自检）：

```powershell
pwsh -NoProfile -File sw-forge\scripts\install.ps1
# 常用参数：
#   -WorkDir <数据目录>   -Python <python.exe>   -SwExe <SLDWORKS.exe>   -Port <端口>
#   -SetEnv（写用户环境变量并把 bin 加进 PATH）  -NoSkill  -NoStart  -DryRun（只打印计划）
```

安装器会：

- 写配置文件 `%APPDATA%\sw-forge\config.json`（`SW_FORGE_CONFIG` 可改路径）；
- 生成 `%SW_FORGE_WORK%\bin\sw.cmd`（命令行入口）和 `sw-forge-mcp.cmd`（MCP 入口，客户端直接填它）；
- 校验 `pywin32`、可选同步 SKILL.md、启动桥并做 `/health` 自检。

配置文件键（除路径外都可省，缺省走自动探测）：

```json
{
  "home": "<sw-forge 仓库目录>",
  "work": "<数据目录>",
  "python": "<python.exe>",
  "sw_exe": "<SLDWORKS.exe，可省；省了走注册表/常见目录探测>",
  "bridge_port": 47901,
  "out": "...", "shots": "...", "logs": "...", "tests": "...", "reclaim": "..."
}
```

优先级：**单项环境变量 > config.json > `SW_FORGE_WORK` 派生 > 平台默认**。
常用单项变量：`SW_FORGE_OUT_DIR` `SW_FORGE_SHOTS_DIR` `SW_FORGE_LOG_DIR` `SW_FORGE_TEST_DIR` `SW_FORGE_RECLAIM_DIR` `SW_FORGE_PYTHON` `SW_EXE` `SW_BRIDGE_PORT`；SolidWorks 模板目录可用 `SW_FORGE_BOM_TEMPLATE_DIR` / `SW_FORGE_DRAWING_TEMPLATE_DIR` 覆盖。

## 快速开始

```powershell
# 1) 安装（写配置 + 生成 sw / sw-forge-mcp 启动器）
pwsh -NoProfile -File sw-forge\scripts\install.ps1
# 若没加 -SetEnv，命令行用 $env:SW_FORGE_WORK\bin\sw.cmd（默认 %LOCALAPPDATA%\sw-forge\bin\sw.cmd）

# 2) 起桥并自检（先在桌面手动打开 SolidWorks）
sw up
sw health     # 核对 paths；child=down 正常，按需拉起
sw status '{}' # data.sw 应为「运行中」

# 3) 直接干一次活（命令行）
sw new '{"type":"part"}'
sw build '{"steps":[{"op":"sketch","on":"top","entities":[{"type":"rectangle","corner":[0,0,0],"opposite":[60,0,40]}]},{"op":"extrude","sketch":"草图1","depth":8}]}'
sw inspect '{}'  # 体积应为 19,200 mm³
sw close '{}'
```

也可以不装启动器，直接用仓库里的 `sw-forge\tools\sw-forge-bridge\sw.cmd`（同样认配置与环境变量）。

接到 AI 助手 / Agent 宿主有两种方式：

- **工具包（JS）**：把 `sw-forge\packages\core`（必装）拉进宿主，其余功能包按需：
  ```powershell
  npm install <本仓库路径>\sw-forge\packages\core
  npm install <本仓库路径>\sw-forge\packages\feature   # surface / mesh / param / drawing / sheetmetal / analysis 同理
  ```
- **MCP**：`<python> sw-forge\packages\core\py\forge_mcp.py`（stdio，首选）或 `python forge_mcp.py --http 47910 --token XXX`；装了启动器可直接填 `sw-forge-mcp.cmd`。

改 `py/` 后重载桥，不用重启宿主：

```powershell
sw reload
```

桥、环境变量、HTTP 接口与排障见 [`sw-forge/tools/sw-forge-bridge/README.md`](sw-forge/tools/sw-forge-bridge/README.md)；给 AI 助手看的技能说明见 [`sw-forge/docs/skills/sw-forge/SKILL.md`](sw-forge/docs/skills/sw-forge/SKILL.md)。

## 一次建模长什么样

```jsonc
sw_forge_status()                          // 先看链路通不通
sw_forge_new({ "type": "part" })
sw_forge_build({ "steps": [
  { "op": "sketch", "on": "top", "entities": [
      { "type": "rectangle", "corner": [0,0,0], "opposite": [60,0,40] } ] },
  { "op": "extrude", "sketch": "草图1", "depth": 8 }
]})
sw_forge_mass_properties()                 // 60×40×8 = 19,200 mm³，对不上就是画错了，别往下做
sw_forge_save({ "path": "out.sldprt" })
sw_forge_export({ "path": "out.step" })
sw_forge_close({})                         // 先存再关；不关就一直占内存
```

几条实机踩出来的约定：

- 写操作显式传 `doc`（标题或路径），避免活动文档被切走后误改别的零件。
- 开发期临时零件走 `sw_forge_dev_*`（带预算闸），不裸用 `new`。
- 基准面节制：优先在实体面上建草图（`face_point_mm`）；必须建面时用 `sw_forge_ref_plane`，废面及时删。
- 改外形尺寸固定两步：`sw_forge_dimension` 标出驱动尺寸 → `sw_param_set` 改值并核对包围盒。

## 能力与边界

- **版本与清单**：各包版本、工具清单与逐项验收状态统一看 `package.json`、`sw-forge/TOOLS.md` 和各包 `CHANGELOG.md`，README 只介绍内容与功能，不再重复登记精确计数。
- **验收**：真机 SolidWorks 2024；草图补缺（转换实体引用/等距实体）、基准轴、剖面视图、圆顶、扫掠切除、装饰螺纹等已实机验收。
- **未竟**：Simulation（静力/流动/运动）未接；部分异型孔向导孔型降级几何等效；`feat_edit_feature` 受限；草图步骤偶发阻塞未复现。完整清单见 `sw-forge/TOOLS.md` 的「未竟目标」。

## 仓库结构

```
install.ps1                  一键安装器（下载最新 Release → 解压 → 调用内置安装脚本）
scripts/                     build-release / release-notes-template（本仓发布工具）
.github/workflows/release.yml 手动触发：按 tag 校验、构建并发布 Release 资产
sw-forge/                    工具包根
├─ docs/                      SW2024 API 地基（api-index.json / SW2024-API-MAP.md）、CONVENTIONS.md、skills/sw-forge/SKILL.md
├─ scripts/                   count-tools / diff-installed / check-syntax / install-skill / install / dump-sw-api
├─ tools/sw-forge-bridge/     Python 桥与启停脚本（swd.py / sw.ps1）；路径解析在 packages/core/py/paths.py
├─ apps/forge-dock/           ForgeDock 锻坞（可选旁路辅助：更新检查、接入检查、日志监控、开发进度、Bug 上报）
├─ packages/
│  ├─ core/                   sw-forge           核心：文档、建模、装配、检查与通道
│  ├─ feature/                sw-forge-feature   特征与特征编辑
│  ├─ surface/                sw-forge-surface   曲面
│  ├─ mesh/                   sw-forge-mesh      网格与 STL
│  ├─ param/                  sw-forge-param     参数、配置与方程式
│  ├─ drawing/                sw-forge-drawing   工程图与国标明细表
│  ├─ sheetmetal/             sw-forge-sheetmetal 钣金
│  └─ analysis/               sw-forge-analysis  DFM 工艺自检
├─ TOOLS.md                   工具逐项说明与验收状态
└─ README.md                  包内说明
lessons/                      API 地基构建与链路冒烟复盘
```

## 发行与发布

每个版本在 GitHub Releases 提供以下资产：

- `sw-forge-vX.Y.Z.zip`：完整安装包（解压后顶层目录为 `sw-forge/`）
- `sw-forge-bundle.zip`：最新稳定安装包别名，供根目录 `install.ps1` 一键安装使用
- `sw-forge-*.tgz`：八个 npm 包（`sw-forge` / `sw-forge-feature` / `sw-forge-surface` / `sw-forge-mesh` / `sw-forge-param` / `sw-forge-drawing` / `sw-forge-sheetmetal` / `sw-forge-analysis`）
- `SHA256SUMS.txt`：全部文件的 SHA-256 校验和

发布流程在 `.github/workflows/release.yml`：在 Actions 中手动运行 `Release`，输入已有 tag，流水线会检出该 tag 的源码 → 跑语法/编译/工具计数校验 → 构建上述资产 → 上传到对应 Release。本地也可以直接构建：

```powershell
pwsh -NoProfile -File scripts\build-release.ps1 -SourceRepo . -Tag v0.2.3 -OutDir dist
```

每个包自包含：`package.json` + `index.js` + `lib/` + `py/`。功能包 `lib/` 里那几个壳文件是刻意复制的，不走跨包 import——几十行，复制成本低于依赖解析失败时的排查成本。

加一个新域只需要：写 `py/ops_<域>.py` 导出 `OPS` 字典 → 在 `index.js` 里 `addOpsDir()`，主循环一行不用改。

## 许可

MIT，见 [LICENSE](LICENSE)。