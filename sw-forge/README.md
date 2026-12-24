# 联轴 / Coupling · sw-forge

sw-forge 是一套面向 SolidWorks 2024 的自动化技能套件与本地建模桥。它把常用的 SolidWorks 建模、编辑、装配、出图与检查操作封装成工具，由 AI Agent 通过 MCP（STDIO）或本地 HTTP 桥调用，直接作用于本机已打开的 SolidWorks 实例，完成从草图、特征建模到装配、出图与交付核验的完整流程。

每次写操作返回时会回读模型状态（实体数、体积、包围盒、特征树），结果不符时给出错误码并支持回滚；保存与导出返回带 SHA-256 的回执，交付前可重开核验。

> **仓库分为两部分**：**完整工具包 SW Forge**（主产品、必需）负责桥、能力包、技能与建模全流程；**ForgeDock · 锻坞**（`apps/forge-dock/`，可选辅助）只负责更新检查、接入检查、只读日志监控、开发进度展示与 Bug 上报，不承担建模，不安装也不影响工具包使用。

> 项目仍在持续更新，部分功能尚未完成实机验证，接口与文档可能随版本调整。

## 能做什么

- **零件建模与编辑**：草图与草图面、基准面/轴、拉伸、旋转、放样、扫掠、圆角、倒角、抽壳、拔模、阵列、镜像、异形孔向导、螺纹、布尔运算、特征压缩与解除、撤销/重做。
- **曲面与钣金**：旋转/扫掠/放样/填充曲面、缝合与加厚；钣金基体法兰、褶边、展平。
- **装配与运动**：组件移动/旋转/替换/删除、配合（含角度、限位、齿轮）、干涉检查、爆炸视图、运动算例与结果采样。
- **工程图与 BOM**：工程视图、标注与尺寸整理、剖视与局部放大、明细表、国标标准件查表、出图审核、PDF/DXF/DWG 输出。
- **参数化与配置**：尺寸读写、多配置切换、方程式、逐配置回读与整批回滚。
- **校验与交付**：体积/包围盒/特征树核对、几何变更判定、失效配合与断链参考检查、DFM 规则自检、保存/导出回执、交付前重开核验与审计。
- **视图与证据**：多视角看板、单视角截图与特征特写、剖面、参考图描轮廓与叠图比对。
- **导出**：STL、STEP、PDF、DXF/DWG。

## 前置条件

| 项 | 要求 |
|---|---|
| 操作系统 | Windows 10/11（x64） |
| SolidWorks | 本机已安装并能手动打开零件的 SolidWorks 2024（当前在 2024 SP0.1 上完成实机验证；其他主版本默认被版本门禁拦截，需显式放行） |
| Python | 3.9 及以上，安装 `pywin32`（`python -m pip install pywin32`，`import win32com.client` 通过） |
| SolidWorks 数据 | Toolbox 标准件库可用（异形孔向导与标准件查表依赖） |
| 权限 | 当前用户可写安装目录与数据目录（默认 `%APPDATA%\sw-forge`、`%LOCALAPPDATA%\sw-forge`） |
| Agent 侧 | 支持 MCP（STDIO）的客户端，或能访问 `http://127.0.0.1:47901` 的本地工具；不需要公网端口或额外服务 |

## 部署

1. 获取代码：`git clone https://github.com/LancelotBruce/sw-forge.git`，或下载 Release 压缩包并解压。
2. 安装并自检（PowerShell）：

   ```powershell
   # 从 GitHub 一键安装
   irm https://raw.githubusercontent.com/LancelotBruce/sw-forge/main/install.ps1 | iex

   # 或从本地源码/已解压目录安装
   pwsh -NoProfile -File scripts\install.ps1
   ```

   安装器会定位仓库与 Python、写入 `%APPDATA%\sw-forge\config.json`、生成启动器，并启动本地桥做健康自检。
3. 接入 Agent：
   - **MCP**：在客户端添加 STDIO 服务器，命令填本机 Python，参数填 `packages\core\py\forge_mcp.py`（安装器会生成 `sw-forge-mcp.cmd` 快捷入口）；对 Agent 暴露的是检索、查看参数与调用三个发现入口。
   - **本地 HTTP 桥**：向 `http://127.0.0.1:47901/op` 提交 `{"op":"<名称>","args":{...}}`；命令行入口为 `sw <op> '<json>'`。
4. 验证：`sw health` 查看桥状态，`sw status '{}'` 确认已连上运行中的 SolidWorks。

## 仓库结构

- `packages/`：能力包（core 及 feature、surface、mesh、param、drawing、sheetmetal、analysis），各自包含 JS 工具层与 Python op 实现。
- `tools/sw-forge-bridge/`：本地常驻 HTTP 桥（`swd.py`、`sw.ps1`），零第三方依赖，负责拉起并托管 Python 子进程。
- `apps/forge-dock/`：**ForgeDock · 锻坞**，可选的桌面旁路辅助工具，只负责 GitHub Release 更新检查与下载入口、Agent 接入检查、只读实时日志监控、开发进度技能树展示、Bug 上报；不承担建模、执行 op 或启停/重载桥，不安装也不影响 MCP、HTTP 桥与技能使用。
- `docs/skills/sw-forge/`：Agent 技能文档（SKILL.md 与 references）。
- `scripts/`：安装、契约检查、回归、体检与打包脚本。

## 配置

运行期目录由两根基推出（代码与文档不写死盘符）：

- `SW_FORGE_HOME`：代码根（仓库的 `sw-forge/`），默认按脚本位置反推
- `SW_FORGE_WORK`：数据根，默认 `%LOCALAPPDATA%\sw-forge`（含 `out` / `shots` / `logs` / `tests`）
- 配置文件 `%APPDATA%\sw-forge\config.json`（`SW_FORGE_CONFIG` 可覆盖），键：`home` `work` `python` `sw_exe` `bridge_port` 及单项目录覆盖
- 单项环境变量（优先级最高）：`SW_FORGE_OUT_DIR` `SW_FORGE_SHOTS_DIR` `SW_FORGE_LOG_DIR` `SW_FORGE_TEST_DIR` `SW_FORGE_RECLAIM_DIR` `SW_FORGE_PYTHON` `SW_EXE` `SW_BRIDGE_PORT`
- SolidWorks 模板目录：`SW_FORGE_BOM_TEMPLATE_DIR` / `SW_FORGE_DRAWING_TEMPLATE_DIR`（不设则按安装目录自动查找）

## 通道约束

SolidWorks 单实例，"当前选中了哪个面、哪条边" 是全局状态，因此所有调用全局串行。只有 core 包启动 Python 进程并持有唯一桥；功能包只发 op 名，不 import 核心代码，通过共享单例与同一桥通信。

## 已知限制

- Simulation：`cosworks.dll` 是纯 C++ 接口，需 `ISldWorks::LoadAddIn` 传 DLL 路径，不能靠 AddIn 自动加载
- 只读文档跳过 `Save2`，否则模态框会卡死 SolidWorks 主线程（现由 `is_read_only` 守卫直接返回 `READ_ONLY_DOC`）
- 草图步骤偶发阻塞（未复现，暂不加重试）
- `feat_edit` 覆盖圆角、倒角、拉伸切除、抽壳、旋转、拔模、圆顶、螺旋线、线性/圆周阵列与异型孔向导等可标量编辑的特征；放样、弯曲等特征暂不支持原地改参数，会返回 `EDIT_NOT_SUPPORTED` 并提示删除后重建
- 参数命名历史包袱：几何参数 snake_case、文档级参数 camelCase；两种写法都收，新工具建议统一 snake_case

## 开发与校验

- 契约与计数：`python scripts\contract.py --check`（`--sync` 可自动校正 `contract.json` 与文档计数）；各包工具数量、只有 op 清单与支持等级见 [docs/PACKAGES.md](docs/PACKAGES.md)。
- 开发约定见 `docs/CONVENTIONS.md`，发版与版本号纪律见 `docs/RELEASE.md`。
- 技能文档唯一源为 `docs\skills\sw-forge\`；`scripts\install-skill.ps1` 负责同步到本机 Agent 技能目录，`scripts\build-public-skill.py` 用于生成对外分发的脱敏技能包。
- 回归与体检：`scripts\golden-regression.ps1`、`scripts\doctor.py`、`scripts\coverage_report.py`。
- 逐特征重放的同步、检查点与 T15/T17 联合报告接线见 [docs/replay-sync.md](docs/replay-sync.md)；船锚实机夹具为 `scripts\replay_anchor_t16_t18.py`。