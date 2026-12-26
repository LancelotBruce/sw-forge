# 版本记录

> **版本口径（2026-12-20 核对）**：本包随五包统一 **`0.2.3`**（`packages/param/package.json` 与根 workspace、`forge_server.VERSION` 同步）；此前的 `0.2.2` / `0.1.5` 口径与 `0.4.0` / `0.2.0` 过程号只作历史。

## [未发布] 2026-12-26（P2：装配上下文尺寸读写，`component` 维度）

### 新增
- `sw_param_list` / `sw_param_set` 支持 `component`：`doc`（或活动文档）按装配体解析，组件可按 Name2 全名、零件名前缀、文件名 basename、完整路径匹配；同分多命中报 `COMPONENT_AMBIGUOUS` 拒绝猜，顶层未命中再查 `GetComponents(False)` 扁平清单（含子装配内组件）。
- 组件定位到 `IComponent2.GetModelDoc2` 的目标零件：压缩组件报 `COMPONENT_SUPPRESSED`，轻化/未加载先尝试 `SetSuppression2(2/3)`，仍取不到报 `COMPONENT_NOT_RESOLVED`，子装配体报 `WRONG_COMPONENT`。
- 组件模式按组件引用的 `ReferencedConfiguration` 读取和写入尺寸（不是零件文档碰巧激活的配置）：`param_list` 按该配置回读 `valueMm` 并返回 `component{name,path,configuration}` / `assembly{title,path}` / `configuration`；`param_set` 默认 `scope=current` 也落到该配置，其他配置不动。
- `sw_param_set` 新增 `save`（默认 false）：写入+重建+逐配置回读全部通过后原地保存目标文档，组件模式下保存目标零件（不保存装配体）；保存失败整批回滚、返回 `save{requested,ok,path,error}` + `rolledBack`；无保存路径/只读文档在写入前就报 `SAVE_AS_REQUIRED` / `READ_ONLY_DOC`，不碰模型。
- 组件操作期间临时激活目标零件，结束后（含异常和回滚）切回装配体；不带 `component` 的单文档路径保持旧行为。`param_set` 回包新增 `doc` / `docPath`（组件模式另带 `component` / `assembly`），失败回包新增 `stage`（write/rebuild/save）。

### 修复
- `param_list` 的特征显示尺寸遍历从 `DisplayDimension.GetNext3` 改为 `IFeature.GetNextDisplayDimension` 链（`sw_com.iter_display_dimensions`），避免 SW2024 上每个特征只读到第一个尺寸；组件列尺寸同样受益。

### 离线回归
- `python scripts/regression_param_component_p2.py` PASS：单文档旧路径、Name2/前缀/文件名/路径匹配、子装配扁平清单兜底、歧义/找不到/非装配/未加载/压缩拒绝、按引用配置读值、组件模式默认配置写入且不动活动配置、`save=true` 保存目标零件、保存失败回滚、无路径写前拒绝、单文档 `save`。

### 实机验收
- **未验收**（截至 2026-12-26）：离线回归 `regression_param_component_p2.py` 与 `py_compile` / `node --check` 通过；实机写入与 `save=true` 保存待 SolidWorks 空闲后补验（开发时 SW 活动文档正被另一会话占用，未抢占）。

## [未发布] 2026-12-22（Q13：`param_set` 多配置逐配置写入/回读 + 失败整批回滚）

### 修复
- `param_set` 不再用 `SET_ALL_CONFIGS=2`（SW2024 SP0.1 写非活动配置会读回 0），也不再用活动配置的 `SystemValue` 判断写入结果。
- `scope=all` 枚举全部配置，`scope=<配置名>` 只写指定配置，`scope=current` 只写活动配置；写前逐配置 `GetSystemValue2(配置名)` 记录米制旧值，逐配置 `SetSystemValue3(..., SET_SPECIFIC_CONFIG=3, [cfg])` 写入并立即 `GetSystemValue2(cfg)` 回读；全部写完后 `EditRebuild3` 再逐配置复核一次。
- 任一配置写入异常/回读不一致/重建后漂移：整批已写配置按各自旧值逐配置恢复、重建并回读校验；回包 `ok=false`、`changed=0`、`rolledBack`、`rollbackFailed[]`、`failure{name,config,error}`。失败明细 `results[].perConfig` 带 `{config,beforeMm,afterMm,ok,error}`（回滚后附 `restoredMm`/`restoreOk`）。
- 正常回包新增 `activeConfiguration` / `configsAffected` / `touchesActive` / `results[].perConfig`；只写非活动配置时 `touchesActive=false`，`boxBeforeMm`/`boxAfterMm` 为 null（不做活动配置 bbox 对比）。原有顶层 `beforeMm/afterMm/targetMm/error` 保留（取活动配置或首个目标配置）。
- 底层 helper 抽到 `packages/core/py/sw_com.py`：`doc_configs` / `config_variant` / `read_dim_config_si` / `write_dim_config_si`，与 `ops_feature.py`（Q9）共用。
- JS `sw_param_set` 在多配置时显示逐配置明细，`data.ok=false` 时显示失败原因与回滚结果。

### 实机验收（SW2024 SP0.1）
- 临时件 `测试_Q13_MultiConfig_01`（40×30×10，三配置 默认/Cfg2/Cfg3，旧值 10/20/30）：`scope=all` 写 15 → 三配置回读均 15，活动 Cfg3 bbox 40×30×30→40×15×30、体积 18000；非活动配置读回非 0。
- 失败回滚：加方程式 `"D1@凸台-拉伸1"=25` 令 Cfg3 重建后回读 25 → Cfg2/默认 已写 18 回滚到 15，Cfg3 回滚到 25，`rolledBack=true`、`rollbackFailed=[]`；删除方程式后 `scope=all` 写 16，逐配置切换 Cfg2/Cfg3/默认 体积均 19200、bbox 40×16×30。
- 离线 stub 单测 5 组（all 成功 / 回读失败回滚 / 写异常回滚 / 指定非活动 / current）PASS；Q9 `feat_edit` scope=all/specific 回归通过；测试件与开工卡已删；golden 六链 PASS、`contract.py --check` OK（96 工具 / 108 op / 3 MCP / 12 只有 op）、语法 114/114。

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