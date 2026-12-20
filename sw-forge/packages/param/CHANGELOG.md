# 版本记录

> **版本口径（2026-12-20 核对）**：本包随五包统一 **`0.2.3`**（`packages/param/package.json` 与根 workspace、`forge_server.VERSION` 同步）；此前的 `0.2.2` / `0.1.5` 口径与 `0.4.0` / `0.2.0` 过程号只作历史。

## [0.2.3] 2026-12-20（版本对齐）

随五包统一 `0.2.2` → **`0.2.3`**，无独立功能变更；工具仍是 5 个（`sw_param_list` / `sw_param_check` / `sw_param_set` / `sw_param_config` / `sw_param_equation`）。

## [0.2.2] 2026-12-17（版本对齐）

仅版本号随五包统一抬到 `0.2.2`，无独立功能变更；工具仍是 5 个（`sw_param_list` / `sw_param_check` / `sw_param_set` / `sw_param_config` / `sw_param_equation`）。

## [0.1.5] - 2026-12-10（回包带上几何变化）

### 新增
- `param_set` 回包新增 `boxBeforeMm` / `boxAfterMm`（实体包围盒尺寸 mm）。改尺寸看不出效果时，
  这两项直接回答"几何到底动没动、动了多少"，工具输出打成 `包围盒: 130 × 90 × 45 mm → 145 × 90 × 45 mm`。

### 实测
- 仪表盒底壳副本：D1@草图1 120→140，包围盒 130×90×45 → 145×90×45（草图单侧锚定、法兰独立草图，
  与工具无关）。

## [0.1.5] 续 · 2026-12-09（直连实机跑过，待会话内复测）

起因：仪表盒底壳考题的验收 5/6「改长度 120→140」四条通道全挂，当时定性成
"forge 的参数通道看不到草图尺寸"。真机复核后发现两件事都不对：**模型草图里根本没有
驱动尺寸**（坐标直画，没人标过），而"标注"这一步 `sw_forge_dimension` 早就能做。
枚举侧也确实有坑，一并修了。

### 修复

- **`sw_param_list` 补草图尺寸探测**：`ProfileFeature` 特征额外探测 `D1..D30@{草图名}`
  （`doc.Parameter`，连续 3 个探空即停），`source` 标 `feature` / `sketch` 以示来源。
  实机：标注后 `D2@草图1 = 80` 只走探测才看得见，显示尺寸链给不出来。
- **同名尺寸去重**：显示链返回 `D1@草图1@零件.Part`、探测用 `D1@草图1`，不归一化会把
  同一尺寸列两遍。统一按 `D1@草图1` 这个短键去重。
- **只列本文档的尺寸**：SW 在进/出草图期间会把活动文档切走，`GetFirstDisplayDimension`
  会吐**别的零件**的尺寸（FullName 后缀写着人家名字）。现在按后缀认领，认不上的丢掉。

### 实测（2026-12-09 23:39，直连 `param_sketch_retest.py`）

| 步骤 | 结果 |
| --- | --- |
| 改前 `param_list` | 9 个尺寸，全是特征级，草图 0 个 |
| `sw_forge_dimension`（草图1，竖+横基准线） | `mark.ok=true rv=0`，created 两个：`D1@草图1=120`、`D2@草图1=80` |
| `param_set D1@草图1=140` | `ok=true`，120.000 → 140.000，重建无错 |
| 包围盒 | 130×90×45 → **145**×90×45（不是 150，见下） |

### 已知问题

- **改宽只往一边长**：草图矩形没有对称/中点约束，尺寸锚在左侧竖线上，改大只把右边推出去；
  法兰是独立草图（130×90 写死），不跟。要拿到 150×90 必须让草图以原点对称、法兰由基准驱动
  （等距实体或方程式）。这是建模质量问题，不是参数通道问题。

## [0.2.0] - 2026-12-06

SW2024 实机验收：五个参数工具全过（`param_list` 94 个尺寸、`param_set` 改后回读核对、
`param_config` 列配置、`param_check` ok）。一条待对齐的语法记录在案。

### 已知限制（不是失败）

- `sw_param_equation` 的 `Add2` 拒绝方程式语法——更像是我们传的字符串不合 SW 的
  语法约定（`=` 或引号规则），而不是 SW 不支持。**语法待对齐**：下次先在一张
  已知能加方程式的文档上试对语法，再回来改这个工具。别当 bug 查。

## [0.1.1] - 2026-12-06

SW2024 实机联调：五个参数工具各跑一轮。

### 修复

- `ops_param.py`：零参 COM 属性改取 `_value`，原按方法调用返回 `None`

## [0.1.0] - 2026-12-06

第一个版本。参数与配置，五个工具。

这套东西不造几何，改的是"已经存在的模型"：同一张图改尺寸出系列件、切配置对比方案、
交付前自查。接口簇和建模、曲面、网格完全不重叠，所以单独成包。

### 新增

| 工具 | 干什么 | 底层 API |
| --- | --- | --- |
| `sw_param_list` | 列尺寸（名字/值/所属特征）、配置名、方程式 | 遍历 `IFeature.GetFirstDisplayDimension` → `IDisplayDimension.GetDimension2` |
| `sw_param_set` | 按名字批量改尺寸，改完回读核对 | `IModelDoc2.Parameter(name)` → `IDimension.SetSystemValue3` |
| `sw_param_config` | 列配置 / 切配置 / 新建配置 | `GetConfigurationNames` / `ShowConfiguration2` / `AddConfiguration3` |
| `sw_param_equation` | 方程式的列 / 加 / 删 | `IEquationMgr.GetCount/Equation/Add2/Delete` |
| `sw_param_check` | 重建 + 欠定义草图 + 特征统计 | `EditRebuild3` / `Extension.GetWhatsWrongCount` / `ISketch.GetConstrainedStatus` |

### 两个写死的地方，都是踩过才知道的

**配置范围不是从 0 开始的连续值。**
`swSetValueInConfiguration_e` 实测值：

| 常量 | 值 |
| --- | --- |
| `swSetValue_NoConfiguration` | -1 |
| `swSetValue_UseCurrentSetting` | 0 |
| `swSetValue_InThisConfiguration` | **1** |
| `swSetValue_InAllConfigurations` | **2** |
| `swSetValue_InSpecificConfigurations` | **3** |

常识会以为"当前配置"是 0，实际是 1。改错范围会把整个系列的配置一起改掉，
而且 SW 不会报错。所以这里显式写死这几个数，不做加减推算。

**草图约束状态也是这套逻辑。**
`swConstrainedStatus_e` 里 `swUnderConstrained = 2`、`swFullyConstrained = 3`，
不是 0/1。同样写死。

**单位链：mm → 米。**
Node 侧一律 mm，Python 侧 `/1000` 再交给 `SystemValue`（米）。漏转一次就是 1000 倍误差，
所以 `sw_param_set` 写完之后**立刻回读**，跟目标值比，对不上直接报"写进去 X，读回来 Y"。

### 验证

- 5 个 JS 文件 `node --check` 通过；`ops_param.py` 能 `py_compile`。
- 核心包带 `SW_FORGE_OP_PATH` 启动时，本包 5 个 op 被正确发现，总数 8 → 13。
- **五个工具全部未在真机 SolidWorks 上跑过。**

### 已知问题

- `sw_param_list` 只能列"显示尺寸"（`GetFirstDisplayDimension` 链）。草图里没显示的尺寸、被抑制特征的尺寸会漏。
- `sw_param_set` 只改尺寸值，不能改尺寸的驱动关系（比如把"由零件驱动"改成"由草图驱动"）。
- `sw_param_check` 的欠定义判断依赖 `IFeature.GetSpecificFeature2()` 返回 `ISketch`，某些 SW 版本上草图特征走的不是这条路，会静默跳过（只记 stderr）。
- 没有"改完自动导出对比"的能力。系列件批量改造还得自己循环调 `sw_forge_export`。

## [0.3.0] - 计划中

- `sw_param_batch`：读一张表（JSON 或 CSV）批量生成配置 + 导出，做系列件
- `sw_param_table_driven`：设计表（Design Table）的读写
- `sw_param_interference`：批量改尺寸后自动跑干涉检查，抓"改大了一点点就撞上"的情况

---

## 决策记录

**2026-12-06 为什么 `sw_param_set` 不返回 `SetSystemValue3` 的返回码就完事。**
返回码 0 不代表值生效了——配置范围写错、尺寸被子配置锁定，都可能返回成功但实际没变。
回读一遍是唯一能证明的，成本几乎为零。

**2026-12-06 为什么配置管理和尺寸修改分成两个工具。**
改尺寸是高频（一个系列几十次），切配置是低频且危险（会改变当前模型形状）。
合在一起，模型容易在"只想改个尺寸"的时候顺手切了配置。