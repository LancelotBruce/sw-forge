# sw-forge

![version](https://img.shields.io/badge/version-0.2.2-blue) ![platform](https://img.shields.io/badge/SolidWorks-2024-orange) ![license](https://img.shields.io/badge/license-MIT-green)

给 [DeepSeek Harness](https://github.com/deepseek-ai/DeepSeek-Harness) 用的 SolidWorks 自动化插件套件。五个包、**88 个注册工具 / 桥 91 个 op**，共用一条 Python COM 通道和同一个 SolidWorks 实例。逐项工具清单见 [`sw-forge/TOOLS.md`](sw-forge/TOOLS.md)，逐版变更见各包 `CHANGELOG.md`。

## 包一览

| 包 | 工具 | 前缀 | 能力 | 依赖 |
| --- | --- | --- | --- | --- |
| `sw-forge` | 52 | `sw_forge_*` / `sw_gate_*` / `sw_doc_*` / `sw_dwg_*` / `sw_gb_*` | 文档生命周期（新建/打开/保存/关文档回收）、建模（草图、拉伸/切除含薄壁、旋转、放样、扫掠）、草图工具（转换实体引用、等距、镜像、面上草图、基准面/基准轴）、尺寸标注与参数化、质量属性与拓扑自检、装配（组件账/插入/固定/浮动/配合/干涉/BOM）、钣金（基体法兰/褶边/展平）+ DFM 工艺自检、工程图（四视图/剖视/标题栏/孔径标注/DXF·DWG）+ 国标文本核查、抓拍看板、录制回放、参数扫描 | 必装，通道归它 |
| `sw-forge-feature` | 22 | `sw_feat_*` | 选面选边、圆角、倒角、抽壳、拔模、阵列、标准孔/异型孔向导、实体螺纹与装饰螺纹、扫掠切除、圆顶、投影曲线、分割线、镜像、Flex、改特征（受限） | core |
| `sw-forge-surface` | 6 | `sw_surf_*` | 曲面：旋转、扫掠、放样、补面、缝合、加厚 | core |
| `sw-forge-mesh` | 3（+1 封存） | `sw_mesh_*` | 网格与 STL：导入、三角面统计、bbox 对比 | core |
| `sw-forge-param` | 5 | `sw_param_*` | 尺寸、配置、方程式 | core |

合计 88 个注册工具（feature 包 `feat_edit` 受限；`mesh_to_surface` 封存未注册）。桥侧另有 2 个纯图像 op（`ref_trace` / `ref_overlay`）不注册 JS 工具，走 `sw_op` 调用。功能包不装就不出现对应工具，不占上下文。

## 为什么拆成五个包

- **按需装包**：功能域分开，没装的域不会把工具塞进上下文。
- **接口簇不同**：曲面几乎全走 `I*FeatureData` 两步式（`GetDefinition` → 改 → `ModifyDefinition`），实体特征走 `IFeatureManager.Feature*`，网格走 `IMeshBody`，参数走 `IDimension` / `IEquationMgr`。四套失败模式，混在一个包里共享代码反而更少。

## 通道只由核心包起

SolidWorks 是单实例，而"当前选中了什么面、什么边"是全局状态。如果每个包各起一个 Python 进程，一个包刚选好的面会被另一个包覆盖——圆角加到错的边上，返回值还看不出来。所以：

- `sw-forge` 独占 Python 进程，持有唯一的桥
- 功能包只发 op 名进来，不 import 核心包代码，只认三个 `Symbol.for` 键
- 桥的单例挂在 `globalThis` 上，两个包被装成两份 `node_modules` 也共享同一个对象
- Python 侧自动发现：核心包扫自己目录 + `SW_FORGE_OP_PATH` 里各目录的 `ops_*.py`

加一个新包只需要：写 `py/ops_<域>.py` 导出 `OPS` 字典 → 在自己 `index.js` 里 `addOpsDir()`。主循环一行不用改。

## 安装

核心包先装，功能包按需（DSH profile 的 `package.json` 用 `file:` 指向本仓 `sw-forge/packages/<包>`）：

```powershell
cd <DSH profile 目录>

npm install <本仓库路径>\sw-forge\packages\core
npm install <本仓库路径>\sw-forge\packages\feature
npm install <本仓库路径>\sw-forge\packages\surface
npm install <本仓库路径>\sw-forge\packages\mesh
npm install <本仓库路径>\sw-forge\packages\param
```

装完重启 DSH。改 `lib/` 或 `index.js` 要重启；改 `py/` 只需重载 Python 端（桥 `sw reload`，或调一次 `sw_forge_status` 会重起进程）。

**改完代码、重载之前**先对一遍仓库与已安装副本的差异——`node_modules` 里放的是实副本，不同步就会出现"改了、重载了、没生效"：

```powershell
pwsh -NoProfile -File sw-forge\scripts\diff-installed.ps1          # 逐文件 sha256 差异表
pwsh -NoProfile -File sw-forge\scripts\diff-installed.ps1 -Apply   # 只增改、不删除
```

前置条件：SolidWorks 2024 已手动打开；Python 用 `py -3`（实测 3.12）并装好 `pywin32`。桥的部署检查单见 [`sw-forge/tools/sw-forge-bridge/README.md`](sw-forge/tools/sw-forge-bridge/README.md)。

## 一次完整的活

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

- 写操作显式传 `doc`（标题或路径），避免宿主切换活动文档时误改别的零件。
- 开发期临时零件只走 `sw_forge_dev_*`（带预算闸），不裸用 `new`。
- 基准面节制：优先在实体面上建草图（`face_point_mm`）；必须建面时用 `sw_forge_ref_plane`，废面及时删。
- 改外形尺寸固定两步：`sw_forge_dimension` 标出驱动尺寸 → `sw_param_set` 改值并核对包围盒。
- 每一步都回读体积/包围盒：体积对不上就是画错了，别接着往下做。

## 状态（2026-12-20）

- **版本**：五包统一 `0.2.2`（`package.json` 与 `forge_server.VERSION` 同号）。逐版变更只在各包 `CHANGELOG.md` 里记，README 不再按版本号罗列。
- **规模**：88 个注册工具（core 52 / feature 22 / surface 6 / mesh 3 / param 5）/ 桥 91 个 op；`sw-forge\scripts\count-tools.ps1` 可一键复核，与文档不一致会直接告警。
- **验收**：真机 SolidWorks 2024；金样本 28 条（G01–G28）；草图补缺（转换实体引用/等距实体）、基准轴、剖面视图、圆顶、扫掠切除、装饰螺纹等已实机验收，明细见 `sw-forge/TOOLS.md`。
- **近期能力面（0.2.x）**：装配配合（基准面/实体面，含限位角度）、钣金（基体法兰/褶边/展平）+ DFM 工艺自检、工程图（四视图/剖视/标题栏/孔径标注/DXF·DWG）、参数化闭环（标注→改值→方程式）、参考图工具链（`ref_trace` / `ref_overlay`）、草图图元补齐（椭圆等）。
- **未竟**：Simulation（静力/流动/运动）未接；部分异型孔向导孔型降级几何等效；`feat_edit_feature` 受限；草图步骤偶发阻塞未复现。完整清单见 `sw-forge/TOOLS.md` 的「未竟目标」。

## 仓库结构

```
sw-forge/                   工程包根
├─ docs/                      SW2024 API 地基（api-index.json / SW2024-API-MAP.md）、CONVENTIONS.md、skills/sw-forge/SKILL.md
├─ scripts/                   count-tools / diff-installed / check-syntax / install-skill / dump-sw-api
├─ tools/sw-forge-bridge/     Python 桥与启停脚本（swd.py / sw.ps1）
├─ packages/
│  ├─ core/                   sw-forge           52 工具
│  ├─ feature/                sw-forge-feature   22 工具
│  ├─ surface/                sw-forge-surface    6 工具
│  ├─ mesh/                   sw-forge-mesh       3 工具（+1 封存）
│  └─ param/                  sw-forge-param      5 工具
├─ TOOLS.md                   88 个工具逐项说明与验收状态
└─ README.md                  工程包根说明
lessons/                      API 地基构建与链路冒烟复盘
design/                       方案与设计稿
```

每个包自包含：`package.json` + `cordis.patch.yml` + `index.js` + `lib/` + `py/`。功能包 `lib/` 里那几个壳文件是刻意复制的，不走跨包 import——几十行，复制成本低于依赖解析失败时的排查成本。

## 与其它插件分工

| 能力 | `dsh-sw-drawing` | `@dshworks/dsh-solidworks` | 本套 |
| --- | --- | --- | --- |
| 草图 / 拉伸 / 切除 | ✅ | ✅ | ✅ core |
| 圆角 / 倒角 / 抽壳 / 阵列 | ✅ | ✅ | ✅ feature |
| 草图尺寸标注 | ❌ | ❌ | ✅ core（可按草图名指定，两个方向常能一次标出，缺的需界面补） |
| 曲面 | ❌ | ❌ | ✅ surface |
| 网格 / STL 逆向 | ❌ | ❌ | ✅ mesh |
| 参数 / 配置 / 方程式 | ❌ | ❌ | ✅ param |
| 装配 / 干涉 / BOM | ❌ | ✅ | ✅ core（组件账/插入/固定/浮动/配合（基准面与实体面，含限位角度）/干涉/BOM） |
| GB 图框 / 三视图 | ✅ | ❌ | ❌ |
| 关文档回收内存 | ❌ | ✅ | ✅ core |

工具名前缀各不相同（`sw_forge_` / `sw_feat_` / `sw_surf_` / `sw_mesh_` / `sw_param_`），五套可以同时装。

## 许可

MIT，见 [LICENSE](LICENSE)。