# sw-forge

![version](https://img.shields.io/badge/version-0.2.2-blue) ![platform](https://img.shields.io/badge/SolidWorks-2024-orange) ![python](https://img.shields.io/badge/Python-3.9%2B-green) ![license](https://img.shields.io/badge/license-MIT-green)

**SolidWorks 自动化技能套件**：五个工具包、88 个工具 / 91 个底层操作（op），通过一条本地 Python COM 桥驱动 SolidWorks 2024 实例。给 AI 助手接上它，就能用一句话完成建模、改特征、调参数、装配检查、出工程图和导出图纸；也可以直接当命令行 / HTTP / MCP 接口用脚本调。

真机 SW2024 验收；逐项工具清单见 [`sw-forge/TOOLS.md`](sw-forge/TOOLS.md)，逐版变更见各包 `CHANGELOG.md`。

## 能做什么

| 包 | 工具 | 能力 |
| --- | --- | --- |
| `sw-forge`（core，必装） | 52 | 文档生命周期（新建/打开/保存/关文档回收）、建模（草图、拉伸/切除含薄壁、旋转、放样、扫掠）、草图工具（转换实体引用、等距、镜像、面上草图、基准面/基准轴）、尺寸标注与参数化、质量属性与拓扑自检、装配（组件账/插入/固定/浮动/配合/干涉/BOM）、钣金（基体法兰/褶边/展平）+ DFM 工艺自检、工程图（四视图/剖视/标题栏/孔径标注/DXF·DWG）+ 国标文本核查、抓拍看板、录制回放、参数扫描 |
| `sw-forge-feature` | 22 | 选面选边、圆角、倒角、抽壳、拔模、阵列、标准孔/异型孔向导、实体螺纹与装饰螺纹、扫掠切除、圆顶、投影曲线、分割线、镜像、Flex、改特征（受限） |
| `sw-forge-surface` | 6 | 曲面：旋转、扫掠、放样、补面、缝合、加厚 |
| `sw-forge-mesh` | 3（+1 封存） | 网格与 STL：导入、三角面统计、bbox 对比 |
| `sw-forge-param` | 5 | 尺寸、配置、方程式 |

常见任务举例：

- **从零建一个零件**：画草图 → 拉伸/切除/旋转/放样/扫掠，支持薄壁、面上草图、基准面偏移/角度/中点/相切。
- **改已有零件**：标驱动尺寸 → 改值 → 方程式联动；圆角/倒角/抽壳/拔模/阵列/孔/螺纹/扫掠切除/Flex 等特征。
- **装配**：插零件、固定/浮动、重合/同心/平行/垂直/相切/距离/角度/限位角度/锁定/对称配合（基准面或实体面）、干涉检查、BOM。
- **出图交付**：四视图/剖视/标题栏/孔径标注/国标文本核查，导出 STL / STEP / PDF / DXF / DWG。
- **对照参考图建模**：从参考图提取轮廓点（`ref_trace`）、渲染图与参考图三栏叠图算 IoU（`ref_overlay`）、抓拍看板四视角比对。

功能包不装就不出现对应工具，不占上下文。另有 2 个纯图像 op（`ref_trace` / `ref_overlay`）不注册为工具，走 `sw_op` 调用；`mesh_to_surface` 封存未注册（SW2024 的 `SurfaceFromMesh` 恒失败）。

## 有哪些特点

- **真机验收、数据自证**：每一步回读体积、面积、包围盒、重心，体积对不上就是画错了；金样本 28 条（G01–G28）回归通过。
- **失败可回滚**：多步建模原子回滚；参数改值回包带改动前后的包围盒；关键特征（异型孔、扫掠切除、镜像等）带体积自校验，不达标自动回滚并报错。
- **单实例安全**：SolidWorks 是单实例，"当前选中了什么面/边"是全局状态——只由 core 持有一条 Python 通道串行处理，功能包只发 op 名，不抢选择集。
- **按域拆包**：core / feature / surface / mesh / param 五个包各管一域，接口簇不同（`IFeatureManager.Feature*` / `I*FeatureData` 两步式 / `IMeshBody` / `IDimension`），按需装。
- **文档生命周期管理**：`close` 先保存再关闭，自动回收内存；归属簿只关本桥动过的文档。
- **可观测**：操作流水账、录制回放、桥健康检查与看门狗（只告警不杀进程）。
- **三种接法**：HTTP 桥（`127.0.0.1:47901` 起自动让端口）、MCP（`python forge_mcp.py` stdio 或 `--http`）、命令行 `sw.cmd <op> '<json>'`。
- **纯 Python + Node，无重量级依赖**：桥零第三方依赖；COM 侧只用 `pywin32`；纯图像 op 只用 Pillow。

## 前置条件

1. **Windows**，**SolidWorks 2024**（或 2025）已安装并能手动打开零件——桥不负责启动 SolidWorks。
2. **Python 3.9+**（实测 3.12），并安装 `pywin32`：
   ```powershell
   python -m pip install pywin32
   python -c "import win32com.client; print('ok')"   # 应打印 ok
   ```
3. **Node.js**（仅在宿主里装 JS 工具包时需要；纯命令行 / HTTP / MCP 调用不需要）。

## 快速开始

```powershell
# 1) 起桥并自检（先在桌面手动打开 SolidWorks）
sw-forge\tools\sw-forge-bridge\sw.cmd up
sw-forge\tools\sw-forge-bridge\sw.cmd health     # 核对 paths，child=down 正常，按需拉起
sw-forge\tools\sw-forge-bridge\sw.cmd status '{}' # data.sw 应为「运行中」

# 2) 直接干一次活（命令行）
sw-forge\tools\sw-forge-bridge\sw.cmd new '{"type":"part"}'
sw-forge\tools\sw-forge-bridge\sw.cmd build '{"steps":[{"op":"sketch","on":"top","entities":[{"type":"rectangle","corner":[0,0,0],"opposite":[60,0,40]}]},{"op":"extrude","sketch":"草图1","depth":8}]}'
sw-forge\tools\sw-forge-bridge\sw.cmd inspect '{}'  # 体积应为 19,200 mm³
sw-forge\tools\sw-forge-bridge\sw.cmd close '{}'
```

接到 AI 助手 / Agent 宿主有两种方式：

- **工具包（JS）**：把 `sw-forge\packages\core`（必装）拉进宿主，其余四包按需：
  ```powershell
  npm install <本仓库路径>\sw-forge\packages\core
  npm install <本仓库路径>\sw-forge\packages\feature   # surface / mesh / param 同理
  ```
- **MCP**：`python sw-forge\packages\core\py\forge_mcp.py`（stdio，首选）或 `python forge_mcp.py --http 47910 --token XXX`。

改 `py/` 后重载桥，不用重启宿主：

```powershell
sw-forge\tools\sw-forge-bridge\sw.cmd reload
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

## 状态（2026-12-20）

- **版本**：五包统一 `0.2.2`（`package.json` 与 `forge_server.VERSION` 同号）。逐版变更只在各包 `CHANGELOG.md` 里记，README 不再按版本号罗列。
- **规模**：88 个注册工具（core 52 / feature 22 / surface 6 / mesh 3 / param 5）/ 桥 91 个 op；`sw-forge\scripts\count-tools.ps1` 可一键复核，与文档不一致会直接告警。
- **验收**：真机 SolidWorks 2024；金样本 28 条（G01–G28）；草图补缺（转换实体引用/等距实体）、基准轴、剖面视图、圆顶、扫掠切除、装饰螺纹等已实机验收，明细见 `sw-forge/TOOLS.md`。
- **未竟**：Simulation（静力/流动/运动）未接；部分异型孔向导孔型降级几何等效；`feat_edit_feature` 受限；草图步骤偶发阻塞未复现。完整清单见 `sw-forge/TOOLS.md` 的「未竟目标」。

## 仓库结构

```
sw-forge/                   工具包根
├─ docs/                      SW2024 API 地基（api-index.json / SW2024-API-MAP.md）、CONVENTIONS.md、skills/sw-forge/SKILL.md
├─ scripts/                   count-tools / diff-installed / check-syntax / install-skill / dump-sw-api
├─ tools/sw-forge-bridge/     Python 桥与启停脚本（swd.py / sw.ps1）
├─ packages/
│  ├─ core/                   sw-forge           52 工具（通道归它）
│  ├─ feature/                sw-forge-feature   22 工具
│  ├─ surface/                sw-forge-surface    6 工具
│  ├─ mesh/                   sw-forge-mesh       3 工具（+1 封存）
│  └─ param/                  sw-forge-param      5 工具
├─ TOOLS.md                   88 个工具逐项说明与验收状态
└─ README.md                  本文件
lessons/                      API 地基构建与链路冒烟复盘
design/                       方案与设计稿
```

每个包自包含：`package.json` + `index.js` + `lib/` + `py/`。功能包 `lib/` 里那几个壳文件是刻意复制的，不走跨包 import——几十行，复制成本低于依赖解析失败时的排查成本。

加一个新域只需要：写 `py/ops_<域>.py` 导出 `OPS` 字典 → 在 `index.js` 里 `addOpsDir()`，主循环一行不用改。

## 许可

MIT，见 [LICENSE](LICENSE)。