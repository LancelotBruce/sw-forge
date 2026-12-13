# sw-forge

![version](https://img.shields.io/badge/version-0.1.5-blue) ![platform](https://img.shields.io/badge/SolidWorks-2024-orange) ![license](https://img.shields.io/badge/license-MIT-green)

给 [DeepSeek Harness](https://github.com/deepseek-ai/DeepSeek-Harness) 用的 SolidWorks 自动化插件套件。五个包、53 个注册工具，共用一条 Python COM 通道和同一个 SolidWorks 实例。

## 包一览

| 包 | 工具 | 前缀 | 能力 | 依赖 |
| --- | --- | --- | --- | --- |
| `sw-forge` | 26 | `sw_forge_*` / `sw_gate_*` | 文档、草图、拉伸/切除、**尺寸标注（可按草图名指定）**、检查、保存、**关文档**、导出、工程图（视图/标题栏/剖视/孔径标注/DXF·DWG）、四视角看板、录制回放、面上草图、清点、装配/干涉/BOM/参数扫描 | 必装，通道归它 |
| `sw-forge-feature` | 13 | `sw_feat_*` | 选面选边、圆角、倒角、抽壳、线性/圆周阵列、标准孔（柱沉/锥沉/通孔，自动直径标注）、实体螺纹、改特征（受限） | core |
| `sw-forge-surface` | 6 | `sw_surf_*` | 曲面：旋转、扫掠、放样、补面、缝合、加厚 | core |
| `sw-forge-mesh` | 3（+1 封存） | `sw_mesh_*` | 网格与 STL：导入、三角面统计、bbox 对比 | core |
| `sw-forge-param` | 5 | `sw_param_*` | 尺寸、配置、方程式 | core |

合计 53 个注册工具（feature 包 `feat_edit` 受限；`mesh_to_surface` 封存未注册）。功能包不装就不出现对应工具，不占上下文。

## 为什么拆成五个包

- **工具数量有上限**：单包 4~8 个时模型选择最稳，超过 12 个开始选错工具。
- **接口簇不同**：曲面几乎全走 `I*FeatureData` 两步式（`GetDefinition` → 改 → `ModifyDefinition`），实体特征走 `IFeatureManager.Feature*`，网格走 `IMeshBody`，参数走 `IDimension` / `IEquationMgr`。四套失败模式，混在一个包里共享代码反而更少。

## 通道只由核心包起

SolidWorks 是单实例，而"当前选中了什么面、什么边"是全局状态。如果每个包各起一个 Python 进程，一个包刚选好的面会被另一个包覆盖——圆角加到错的边上，返回值还看不出来。所以：

- `sw-forge` 独占 Python 进程，持有唯一的桥
- 功能包只发 op 名进来，不 import 核心包代码，只认三个 `Symbol.for` 键
- 桥的单例挂在 `globalThis` 上，两个包被装成两份 `node_modules` 也共享同一个对象
- Python 侧自动发现：核心包扫自己目录 + `SW_FORGE_OP_PATH` 里各目录的 `ops_*.py`

加一个新包只需要：写 `py/ops_<域>.py` 导出 `OPS` 字典 → 在自己 `index.js` 里 `addOpsDir()`。主循环一行不用改。

## 安装

核心包先装，功能包按需：

```powershell
cd <DSH profile 目录>

npm install <本仓库路径>\sw-forge\packages\core
npm install <本仓库路径>\sw-forge\packages\feature
npm install <本仓库路径>\sw-forge\packages\surface
npm install <本仓库路径>\sw-forge\packages\mesh
npm install <本仓库路径>\sw-forge\packages\param
```

装完重启 DSH。改 `lib/` 或 `index.js` 要重启；改 `py/` 只需重启 Python 端（调一次 `sw_forge_status` 会重起进程）。

前置条件：SolidWorks 已手动打开；Python 用 `py -3`（实测 3.12.10）并装好 `pywin32`。

## 一次完整的活

```jsonc
sw_forge_status()                          // 先看链路通不通
sw_forge_new({ "type": "part" })
sw_forge_build({ "steps": [
  { "op": "sketch", "on": "top", "entities": [
      { "type": "rectangle", "corner": [0,0,0], "opposite": [60,0,40] } ] },
  { "op": "extrude", "sketch": "Sketch1", "depth": 8 }
]})
sw_forge_mass_properties({})               // 体积对不上就是画错了，别往下做
sw_forge_dimension({                       // 自动生成一个基准尺寸 + 核对净间距
  "seg_a": [[0,0,0],[0,0,40]],             // 竖线 → 水平基准
  "seg_b": [[0,0,0],[60,0,0]],             // 横线 → 垂直基准
  "expect_mm": 60 })
sw_forge_save({ "path": "out.sldprt" })
sw_forge_export({ "path": "out.step" })
sw_forge_close({})                         // 不关就一直占内存，一个零件约 1.6 GB
```

## 状态

**版本口径（2026-12-11）**：五个包统一发布 `0.1.5`；此前过程号 0.1.1 / 0.3.0（core）、0.4.0（feature）、0.2.0（surface / mesh / param）只作历史，见各包 `CHANGELOG.md`。0.1.4 之后的修复与新增（`readOnly` 别名、`dimension.sketch`、`param_set` 包围盒回包、`feat_pick` 边明细、装配实体面、工程图四件、孔径标注闭环、GB/T 70.3 锥沉孔、DXF/DWG 导出）全部并入 0.1.5。

**0.1.5（2026-12-11）** 在 0.1.4 基础上修掉三处真机缺陷，并补齐工程图孔径标注、锥形沉孔与 DXF/DWG 导出：

- **`feat_pick` 选边重写**。旧实现给 edges 列表里每条边都打一次同一条射线、把 `SelectByRay` 的 True 累加，结果等于"文档有多少条边"（底壳实测 92），表现为同一射线时而 0 条时而几十条。现在只打一次、从 `SelectionManager` 数真正的选中边，并回传每条边的中点与长度。实测对 92 条边的底壳，对着边中点打 72 条垂直射线 72 发 72 中。
- **参数写法兼容**。几何参数是 snake_case（`point_mm`）、文档级参数是 camelCase（`readOnly` / `outDir` / `saveAs`），调用方写成 `read_only` 会被 schema 静默丢弃、回落到默认值（就是"强制只读"那次）。现在五份 `registry.js` 自动补 snake 别名并在 execute 前折算，py 侧 `sw_com.arg()` 也两种都认。
- **`param_set` 回包带包围盒前后值**，改尺寸后几何到底动没动、动了多少，一次就能看出来。

0.1.1 在 SolidWorks 2024 上完成首轮实机联调：当时的 23 个工具跑过一遍，修复 7 类真机问题——COM 调用参数（`VARIANT` / 零参属性取 `_value`）、模型空间草图点投影到草图局部 2D、`OpenDoc6` 缺 `Configuration`、保存到当前文档时 `WinError 32`、选择上下文（`Select2` 显式文档、body 经 feature 选）、放样 `mark`、`Callout` 参数。

0.3.0 补**文档生命周期闭环**：`sw_forge_close` + 归属簿 `OWNED` + 守卫触线时 `_reclaim()` 自动回收 + status/census 文档面板与 SW 内存读数。起因是工具链里根本没有"关文档"这个动作，`save` 只起名不释放，文档只增不减。三条实测约束：只能用 `ISldWorks.CloseDoc(title)`（`IModelDoc2.Close()` 会打死 SW）、标题必须现读（`SaveAs` 后旧标题是静默空操作）、`swDoNotPromptSaveDoc` 在本机 SW2024 不存在。实测一次回收 235 MB。

close 同时改成**先保存再关闭**：存完确认脏标记清了才关，存不上就不关；守卫的自动回收同样先落盘。顺带修掉 `Save2` 返回值被当布尔（`0` 才是成功，原来每次原地保存都误报失败）。

**0.1.4（2026-12-10）** 是参数化闭环版：

- **改尺寸真的能改了**。`param_set` 改 `D1@草图1` 120→140，读回 140，包围盒 130→145，回包直接给 `boxBeforeMm` / `boxAfterMm`。`param_equation` 转正（`Add2(-1, '"D1@草图2" = "D1@草图1" + 10', True)`），从动尺寸跟着走。
- **`dimension` 支持 `sketch` 参数**：多草图零件可以逐张标，否则永远只标第一张。
- **`open(read_only=false)` 真的不是只读了**：`readOnly` / `read_only` / `doc` / `doc_name` 这些 snake 写法以前被 schema 静默丢弃，现在自动折算。
- **只读文档的 `save` 不再卡桥 120 秒**：前置 `is_read_only` 守卫，直接回 `READ_ONLY_DOC`，不进 SW。

配合这套工具，`assets\gear\仪表盒底壳.SLDPRT` 完成参数化：`草图1`(120×80) + `草图2`(130×90) + 方程 `"D1@草图2" = "D1@草图1" + 10`，改 120→140 后包围盒 150×90×45。

**0.1.2（2026-12-09）** 做三件事：

- **草图尺寸能真标了**。`sw_forge_dimension` 用 `ISketch.AutoDimension2` 的基准线法：先给竖线打 `mark=2`（水平基准）、横线打 `mark=4`（垂直基准），再 `AutoDimension2(1,1,-1,1,-1)`，`rv=0` 即成功（实测 0.03–0.1 s 生成 `D1@草图1=40`）。死锁的真正原因是**没选基准线**——`AddDimension2` / `AddAlongXDimension` / 不带 mark 的 `AutoDimension` 依旧会卡死主线程，本套一律不用。（当时以为"一次只能出 1 个尺寸"，12-10 在干净矩形上被推翻：两个方向一次都出，取决于基准线选得全不全。）
- **桥超时自愈**：`request` 超时不再只 reject，而是杀掉子进程、把在途请求全按 `BRIDGE_RESET` 拒掉，下一请求自动起新桥，避免一次卡死拖死整条通道。
- **重复 op 收口**：`hole / pattern / fillet / chamfer / shell` 五个 op 从 core 摘除注册，对外统一走 `sw_feat_*`（feature 包），core op 17→12。

真机验收走完 60×40×8 板（体积 19,200 mm³ 回读自洽）与 40×30×10 板（12,000 mm³ → save 67846 bytes → close）；尺寸链路直连 2.92 s / 桥 2.59 s，体积 8000、bbox 40×20×10。这是真机跑通，不等于全场景验收；逐包的已知限制见各包 `CHANGELOG.md`。

## 仓库结构

```
sw-forge/                 工程根
├─ docs/                      SW2024 API 地基
│  ├─ api-index.json          1012 接口 / 16,319 方法签名
│  └─ SW2024-API-MAP.md       命名规律、能力分域、曲面专节
├─ scripts/                   dump-sw-api.ps1 / check-syntax.mjs
└─ packages/
   ├─ core/                   sw-forge           26 工具
   ├─ feature/                sw-forge-feature    13 工具
   ├─ surface/                sw-forge-surface    6 工具
   ├─ mesh/                   sw-forge-mesh       3 工具（+1 封存）
   └─ param/                  sw-forge-param      5 工具
lessons/                      API 地基构建与链路冒烟复盘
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
| 装配 / 干涉 / BOM | ❌ | ✅ | ✅ core（组件账/干涉/BOM；无 mate，精确摆位需回 SW） |
| GB 图框 / 三视图 | ✅ | ❌ | ❌ |
| 关文档回收内存 | ❌ | ✅ | ✅ core |

工具名前缀各不相同（`sw_forge_` / `sw_feat_` / `sw_surf_` / `sw_mesh_` / `sw_param_`），五套可以同时装。

## 许可

MIT，见 [LICENSE](LICENSE)。