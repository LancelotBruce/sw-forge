# sw-forge

![version](https://img.shields.io/badge/version-0.2.6-blue) ![platform](https://img.shields.io/badge/SolidWorks-2025-orange) ![python](https://img.shields.io/badge/Python-3.9%2B-green) ![license](https://img.shields.io/badge/license-MIT-green)

**基于 SolidWorks 2025 的自动化技能套件与本地建模桥**：让 AI Agent 直接驱动本机 SolidWorks 完成建模、编辑、装配、出图与校验。

当前版本：`0.2.6`（108 个 MCP 工具 / 154 个后端操作，8 个能力包；ForgeDock 0.1.4）。

仓库分为两部分：**完整的 SW Forge 工具包**（主产品，负责建模、编辑、装配、出图与校验）和**可选的 ForgeDock · 锻坞**（旁路辅助，只负责更新检查、接入检查、日志监控、开发进度展示与 Bug 上报，不承担建模）。

## 架构简图

```text
AI Agent / MCP 客户端 / 命令行
            ↓  MCP（STDIO） / 本地 HTTP 桥（127.0.0.1:47901） / sw 命令
        sw-forge 能力包
            ↓  统一桥串行调用
     SolidWorks 2025（COM）
            ↓  回读实体数 / 体积 / 包围盒 / 特征树
        校验结果 / 失败回滚
```

核心思路：**让 AI 直接调用后端建模能力完成特征，不模拟鼠标键盘点界面。**

## 现在支持哪些功能

- **零件建模与编辑**：草图、草图面、基准面/基准轴、拉伸（支持到下一面/指定面/实体等终止条件）、旋转、放样、扫掠、圆角、倒角、抽壳、拔模、筋、阵列（含独立实体按实体圆周阵列）、镜像、异形孔向导、螺纹、布尔运算、曲面裁剪、特征压缩/解除、撤销/重做。
- **曲面与钣金**：旋转/扫掠/放样/填充曲面、缝合、加厚与裁剪；钣金基体法兰、褶边、展平。
- **装配与运动**：组件插入/移动/旋转/替换/删除、配合（含角度、限位、齿轮）、干涉检查、爆炸视图、运动算例与结果采样。
- **工程图与 BOM**：工程视图、尺寸与公差标注、表面粗糙度与基准标注、剖视与局部放大、标题栏与图纸管理、GB 明细表、国标查表与审图、出图审核（含缺标候选）、自动切幅/比例适配、PDF/DXF/DWG 输出。
- **参数化与配置**：尺寸读写、多配置切换、方程式、逐配置回读与整批回滚；文档单位读写与摘要信息。
- **校验与交付**：体积/包围盒/特征树核对、几何变更判定、失效配合与断链参考检查、DFM 规则自检、保存/导出回执、交付前重开核验、写前预检与失败回滚。
- **视图与证据**：多视角看板、单视角截图、剖面、参考图描轮廓与叠图比对。
- **导出**：STL、STEP、PDF、DXF/DWG。

## 有哪些特色

- **直接走后端能力**：把 SolidWorks 建模操作封装成工具，AI 直接调用完成特征，不靠模拟鼠标键盘点界面。
- **写操作回读核验**：每次写操作返回时回读实体数、体积、包围盒、特征树，结果不符给出错误码并支持回滚。
- **交付可追溯**：保存与导出返回带 SHA-256 的回执，交付前可重开核验。
- **单实例串行安全**：SolidWorks 是单实例，选中面/边是全局状态；所有调用统一由桥串行处理，避免抢选择集。
- **按域拆包**：core / feature / surface / mesh / param / drawing / sheetmetal / analysis 各管一域，按需安装，不装就不出现对应工具。
- **接入方式灵活**：支持 MCP（STDIO）、本地 HTTP 桥与命令行 `sw <op> '<json>'`。
- **轻依赖**：桥零第三方依赖；COM 侧只用 `pywin32`，纯图像操作只用 Pillow。

## 前置条件

| 项 | 要求 |
|---|---|
| 操作系统 | Windows 10/11（x64） |
| SolidWorks | 本机已安装并能手动打开零件的 SolidWorks 2025 |
| Python | 3.9 及以上，安装 `pywin32`（`python -m pip install pywin32`） |
| SolidWorks 数据 | Toolbox 标准件库可用（异形孔向导与标准件查表依赖） |
| 权限 | 当前用户可写安装目录与数据目录（默认 `%APPDATA%\sw-forge`、`%LOCALAPPDATA%\sw-forge`） |
| Agent 侧 | 支持 MCP（STDIO）的客户端，或能访问 `http://127.0.0.1:47901` 的本地工具 |

## 如何部署

1. 获取代码：`git clone https://github.com/LancelotBruce/sw-forge.git`，或下载 Release 压缩包并解压。
2. 安装并自检（PowerShell）：

   ```powershell
   # 从 GitHub 一键安装
   irm https://raw.githubusercontent.com/LancelotBruce/sw-forge/main/install.ps1 | iex

   # 或从本地源码/已解压目录安装
   pwsh -NoProfile -File sw-forge\scripts\install.ps1
   ```

   安装器会定位仓库与 Python、写入 `%APPDATA%\sw-forge\config.json`、生成启动器，并启动本地桥做健康自检。
3. 接入 Agent：
   - **MCP**：在客户端添加 STDIO 服务器，命令填本机 Python，参数填 `sw-forge\packages\core\py\forge_mcp.py`（安装器会生成 `sw-forge-mcp.cmd` 快捷入口）。
   - **本地 HTTP 桥**：向 `http://127.0.0.1:47901/op` 提交 `{"op":"<名称>","args":{...}}`；命令行入口为 `sw <op> '<json>'`。
4. 验证：`sw health` 查看桥状态，`sw status '{}'` 确认已连上运行中的 SolidWorks。

## 快速开始

先在桌面手动打开 SolidWorks 2025，再执行一次最小建模流程：

```powershell
sw new '{"type":"part"}'
sw build '{"steps":[{"op":"sketch","on":"top","entities":[{"type":"rectangle","corner":[0,0,0],"opposite":[60,0,40]}]},{"op":"extrude","sketch":"草图1","depth":8}]}'
sw inspect '{}'        # 体积应为 19,200 mm³
sw save '{"path":"out.sldprt"}'
sw export '{"path":"out.step"}'
sw close '{}'
```

也可以直接把需求交给已接入的 AI Agent，例如：**“建一个 60×40×8 的板并导出 STEP”**，由 Agent 调用 sw-forge 技能完成建模、回读校验与导出。

## ForgeDock · 锻坞（可选）

ForgeDock 是 sw-forge 旁边的桌面辅助工具，**不装也不影响建模**：

- 左侧显示 SolidWorks 真实特征树（支持折叠与展开），右侧显示 AI 执行的动作流，顶部横向导航切换功能页，方便看懂 AI 每一步做了什么。
- 只读日志监控与 SolidWorks 弹窗/提示音告警，支持把告警归因到触发它的工具动作；Dock 存活与日志同步记录可回看，开发者模式可统计工具使用次数。
- Agent 接入检查、开发进度（能力包视图 / 架构分层视图 / 优化扫描与 Beta 判定）、12 小时资源监测、GitHub Release 更新检查与 Bug 上报。

启动方式（需先安装 `PySide6-Essentials`）：

```powershell
python sw-forge\apps\forge-dock\main.py
```

ForgeDock 不承担建模、不执行 op、不管理 SolidWorks。

## 仓库结构

- `install.ps1`：根目录一键安装器。
- `sw-forge/packages/`：能力包（core、feature、surface、mesh、param、drawing、sheetmetal、analysis）。
- `sw-forge/tools/sw-forge-bridge/`：本地常驻 HTTP 桥与命令行入口。
- `sw-forge/apps/forge-dock/`：**ForgeDock · 锻坞**，可选的桌面旁路辅助工具（更新检查、接入检查、只读日志监控、开发进度展示、Bug 上报）。
- `sw-forge/docs/skills/sw-forge/`：Agent 技能文档（SKILL.md 与 references）。
- `sw-forge/scripts/`：安装、契约检查、回归、体检与打包脚本。

## 配置

- `SW_FORGE_HOME`：代码根，默认按脚本位置反推
- `SW_FORGE_WORK`：数据根，默认 `%LOCALAPPDATA%\sw-forge`
- 配置文件：`%APPDATA%\sw-forge\config.json`（`SW_FORGE_CONFIG` 可覆盖）
- 单项环境变量：`SW_FORGE_OUT_DIR`、`SW_FORGE_SHOTS_DIR`、`SW_FORGE_LOG_DIR`、`SW_FORGE_TEST_DIR`、`SW_FORGE_PYTHON`、`SW_EXE`、`SW_BRIDGE_PORT`

## 常见问题

- **桥连不上 / `sw status` 显示未连接**：先手动打开 SolidWorks 2025，再执行 `sw health`；需要时用 `sw up` 拉起桥。
- **端口 47901 被占用**：安装时传 `-Port <端口>`，或改 `config.json` 的 `bridge_port` / 环境变量 `SW_BRIDGE_PORT`。
- **MCP 客户端里看不到工具**：确认命令填本机 Python、参数填 `sw-forge\packages\core\py\forge_mcp.py`，或直接填安装器生成的 `sw-forge-mcp.cmd`。
- **改了桥的 Python 代码不生效**：执行 `sw reload` 重载桥，不用重启 Agent 宿主。
- **版本不匹配**：当前只适配并放行 SolidWorks 2025；SolidWorks 版本不对会被版本门禁拦截。
- **想看日志或排障**：日志与运行数据默认在 `%LOCALAPPDATA%\sw-forge` 下。

## 作者寄语

本来打算做成通用宿主插件，但豆包的免费额度实在太诱人了，最终还是在豆包上完成了部署和开发。

## 参与开发

- 契约与计数：`python sw-forge\scripts\contract.py --check`
- 工具清单见 [sw-forge/TOOLS.md](sw-forge/TOOLS.md)，开发约定见 [sw-forge/docs/CONVENTIONS.md](sw-forge/docs/CONVENTIONS.md)。

还在开发中，会有海量 bug，敬请期待。