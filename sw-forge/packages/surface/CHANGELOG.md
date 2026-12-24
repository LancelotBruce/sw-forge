# 版本记录

> **版本口径（2026-12-20 核对）**：本包随五包统一 **`0.2.3`**（`packages/surface/package.json` 与根 workspace、`forge_server.VERSION` 同步）；此前的 `0.2.2` / `0.1.5` 口径与 `0.4.0` / `0.2.0` 过程号只作历史。

## [未发布] 2026-12-24（T16/T18：统一语义选择器 + 填充参数 + 边界曲面）

- 新增 `packages/core/py/semantic_select.py`（T16 基础层）：统一语义选择器，支持整特征/整草图、`sketch_segment`（`EXTSKETCHSEGMENT`，按 `段名@草图名` + 点选）、`sketch_contour`（`SKETCHCONTOUR`，按 1 基轮廓序号 + `ModelToSketchTransform` 反变换模型点，开放轮廓可退化选择组）、`sketch_group`（逐段 `Select2` 后 `SelectByID2("Unknown","SELOBJGROUP",...,mark,...)`）、`surface_body`/`edge`/`face`（按名或模型点 mm）；失败报 `SELECT_FAILED` 并附候选特征/草图段/轮廓。
- `surf_loft`（T16）：`profiles`/`guides` 接受字符串或语义选择器，不再要求每张轮廓是独立整草图；回包 `note` 列实际选中的段/轮廓/选择组。实机 SW2024 SP0.1 通过：偏移面两张草图各选子轮廓放样成功；选择组＋整草图放样成功；`sketch_segment` 选择选中 `EXTSKETCHSEGMENT`。
- `surf_fill`（T18）：`resolution` 开放 1–3（旧 32 兼容为 3，其他值拒绝）；`options` 位掩码或 `optimizeSurface`/`tryToFormSolid`/`mergeResult`/`reverseDirection`/`reverseSurface` 布尔开关；`curvature=contact/tangent` 边界 mark 257/513；`constraintCurves` mark 4；边界支持语义选择器。实机通过轮廓边界 + options=1 + res=2，旧字符串边界 + 32 兼容通过。
- 新增 `surf_net_blend`（T18，JS 工具 `sw_surf_net_blend`）：封装 `InsertNetBlend2` + `SetNetBlendCurveData` + `SetNetBlendDirectionData`；方向1 mark 8193/16385/24577、方向2 8194/16386/24578；`createSolid` 默认 false；回包走 `_report`。实机官方示例（两块平面曲面体）通过：`createSolid=false` 生成 `边界-曲面1` 曲面体，`createSolid=true` 生成 1 实体（体积约 1,090,928.6 mm³）。
- **已知限制（稳定性优先）**：SW2024 SP0.1 用两块草图整圆作边界曲线直接调 `InsertNetBlend2` 曾两次触发 SolidWorks 崩溃（`服务器出现意外情况` / RPC 不可用）。当前 `surf_net_blend` 在入口拒绝 `sketch_segment`/`sketch_contour`/`sketch_group`，只开放 `surface_body`/`edge`/`face`；实机 `edge` 选择器按点选中放样曲面边（选择类型 51，与模板 `边界-曲面1` 的 D1 参考边一致）。
- 工具数 6 → **7**（surface），新增离线回归 `scripts/regression_surface_t16_t18.py`（语义选择器/填充参数/边界曲面参数与拒绝路径）；`support_levels.py` 补登记 `surf_net_blend`/`sw_surf_net_blend` 及既有 `surf_extrude`/`surf_planar`；`contract.json`/文档已同步。

## [0.2.3] 2026-12-20（版本对齐）

随五包统一 `0.2.2` → **`0.2.3`**，无独立功能变更。

## [0.2.2] 2026-12-17（曲面补强 + 版本对齐）

- `surf_sweep`：有 twist 时 `TwistCtrlOption=8`（传 0 会让扭转静默不生效）。
- `surf_stitch`：改按特征树计数前后对比判定是否真缝合，未新增特征抛 `SEW_NO_BODY`（旧实现看回包 ok 会误报）。
- 工具数不变，6 个（`surf_revolve` / `surf_sweep` / `surf_loft` / `surf_fill` / `surf_knit` / `surf_thicken`）。

## [0.1.5] - 2026-12-10 夜（surface 加厚修复，随 0.1.5 发布）

`surf_thicken` 真机打通（漏斗接管附加题驱动）。此前三次 `SELECT_FAILED` 的根因有三层，逐层剥掉：

### 修复

- `_select_bodies`：选曲面体要用 `SelectByID2(name, "SURFACEBODY")`（ret=True / count=1 / type=75）。
  旧代码只用 `SURFACEBODYFEATURE`（只选到特征，count=1 / type=25），`FeatureBossThicken` 拿不到可加厚对象。
  旧结论"SURFACEBODY 全 False、count 0"是 Callout 没传空 DISPATCH 造成的假阴性。
- 厚度单位：`FeatureBossThicken` 收**米**，`thickness × sw_com.MM`。给 3.0 等于 3 米，SW 静默返 None。
- `FillVolume` 必须 `False`；`True` 时同样静默返 None（哪怕单位对）。两个条件缺一不可。
- `_surface_names`：`save` 另存会改文档标题，按标题记的曲面名记忆会失效（revolve → save → thicken 报 `NO_SURFACE_BODY`）。
  现在查不到记忆就现场用 `GetBodies2(1, True)` 枚举，只有单个曲面时自动采用。
- `_sheet_bodies` 注释修正：`GetBodies2(1, True)` 在本机可用（返回 1 个 body，`Name` = 曲面特征名），旧注释"恒 None"作废。

### 验证

- 标定：R10×45 圆柱曲面加厚 3 mm → 7,209.96 mm³（解析值 π(10²−7²)·45 = 7,209.6，误差 0.005%），
  证明 `side1` = 向内、厚度按毫米换算无误。
- 交付：漏斗接管（顶 Ø60×20 + R10 过渡 + 底 Ø20×15，总高 45，壁厚 3）曲面旋转 → 落盘 → 加厚 →
  1 实体 0 曲面体、bbox 60×45×60、体积 20,551.35 mm³、特征树 `草图1 → 曲面-旋转1 → 加厚1`。

## [0.2.0] - 2026-12-06

全量验收（真机 SW2024）六个曲面工具全部跑通，验收中修了三处。

### 修复

- `sw_com.py`：回转轴必须是中心线——普通 line 做轴时 `InsertRevolvedRefSurface`
  返回特征但挂不进特征树、`GetBodies2` 恒 None。画轴改用 `CreateCenterLine`
- `ops_surface.py` 的 `_sheet_bodies`：`GetBodies2` 在本机动态分发下拿不到体
  集合（返回 None），退到特征树枚举（`FirstFeature` + `GetTypeName2` 含
  "Surface"），`surf_stitch` / `surf_thicken` 才有体可选
- `sw_com.py`：矩形草图改四条 `CreateLine`（与 core 包同源修复）

### 验证

- L3 五级验收：revolve → fill → stitch → thicken → revolve → loft（圆轮廓）→
  sweep（circularProfile）→ fill 全部通过；stitch 后 thicken 成功、无零厚度错误

### 已知限制

- 放样轮廓用圆最稳：垂直面上投影后的矩形（proper 模型坐标）loft 失败，
  退化矩形反而成功——投影坐标与 loft 选择语义的交互未完全摸清，圆轮廓绕开

## [0.1.1] - 2026-12-06

SW2024 实机联调：六个曲面工具各跑一轮。

### 修复

- `ops_surface.py`：`Feature.Select2` 补显式文档参数，跨文档时选择集为空
- `ops_surface.py`：改 body 前先经 feature 选取，直接选 body 在部分版本失效
- `ops_surface.py`：放样轮廓点 `mark` 修正为 1，原标记错位导致放样方向反
- `ops_surface.py`：`Callout` 构造参数按 `VARIANT` 传递

## [0.1.0] - 2026-12-06

第一个版本。曲面从"零"到"能造六种"，工具数压在 6 个。

为什么单独成包而不是塞进核心包：曲面那 473 个方法全走 `I*FeatureData` 两步式
（`GetDefinition` → 改 → `ModifyDefinition`），和拉伸/切除的接口簇几乎不重叠，
失败模式也不同（多数是选择集不对，不是参数不对）。混在一个包里，模型会更频繁地选错工具。

### 新增

| 工具 | 干什么 | 底层 API |
| --- | --- | --- |
| `sw_surf_revolve` | 草图绕轴转出曲面 | `IFeatureManager.InsertRevolvedRefSurface(Angle, Reverse, Angle2, RevType)` |
| `sw_surf_sweep` | 轮廓沿路径扫出曲面 | `InsertSweepSurface3`（14 参，支持圆形轮廓） |
| `sw_surf_loft` | 多轮廓放样 | `InsertProtrusionBlend2`（18 参） |
| `sw_surf_fill` | 闭合边界补面 | `InsertFillSurface2(Resolutions, Options, ...)` |
| `sw_surf_stitch` | 缝合曲面，可缝成实体 | `InsertSewRefSurface(UseGapFilters, TryToFormSolid, MergeEntities, KnitTolerance, MaxGap)` |
| `sw_surf_thicken` | 曲面加厚成实体 | `FeatureBossThicken(Thickness, Direction, FaceIndex, FillVolume, Merge, FeatScope, AutoSelect)` |

六个工具全部**先选后调**：先把对象选进选择集、带上 mark，再调 `Insert*`。
参数里没有一个是坐标——传的是草图名。

### 三个必须记下来的技术约定

**角度是弧度。**
SW 的 API 里凡是角度参数都是弧度，UI 上才显示成度。Node 侧收"度"，在 `ops_surface.py`
里 `math.radians()` 一次，别在别处再转。这条和圆周阵列 `Spacing` 那个老坑同源。

**靠选择 mark 区分"谁是轮廓、谁是路径"。**
这些 `Insert*` 方法不吃参数，吃的是调用前选择集里的对象和 mark。本版按 SW 官方示例惯例：

| 对象 | mark |
| --- | --- |
| 轮廓 / 首轮廓 | 1 |
| 第 2、3…轮廓 | 2、3、… |
| 路径 | 4 |
| 引导线 | 4 |

这套 mark 惯例**不在 DLL 里**，反射查不到，只能实机试。所以每个 op 失败时都会把
"选了什么、mark 几"写进错误信息，方便对照排查。

**选名字，不选坐标。**
草图有确定名字（`Sketch1`…），面没有。按 `SelectByID2` 用名字选，比射线反查边稳得多——
这也是"曲面反而比圆角好做"的原因：曲面的输入是草图，草图有名。

### 验证

- 6 个 JS 文件 `node --check` 通过；`ops_surface.py` 能 `py_compile`。
- 核心包带 `SW_FORGE_OP_PATH` 启动时，本包 6 个 op 被正确发现，总数 8 → 14。
- **六个工具全部未在真机 SolidWorks 上跑过**（写代码时 SW 没启动）。
  实机验证时重点看两件事：mark 惯例对不对、`InsertRevolvedRefSurface` 是否接受"草图+轴"这种选法。

### 已知问题

- `sw_surf_fill` 的边界选择会依次试 `EDGE` / `SKETCH` / `REFERENCE` 三种类型，命中看 SW 心情；找不到时只记日志不报错，可能补出一张空面。
- `sw_surf_loft` 没有做"轮廓起点对齐"的处理。放样扭曲时用户得自己在草图里调起点。
- 缝合的 `MaxValueForGapRange` 目前取 `tolerance×10`，是个经验值，没有理论依据。
- 加厚方向 `side1/side2/both` 映射到 `0/1/2`，**未验证**——如果加厚方向反了，就是这里。
  （2026-12-10 夜已标定：`side1` = 向内，见本文件顶部 0.1.4-修复 段）

## [0.3.0] - 计划中

- `sw_surf_trim`：曲面剪裁（`InsertCutSurface`）
- `sw_surf_extend`：延伸（`InsertUntrimSurface`）
- `sw_surf_ruled`：直纹面（`InsertRuledSurfaceFromEdge`）
- 把 mark 惯例实机校准后写进 README，不再标"待验证"

---

## 决策记录

**2026-12-06 为什么 0.1.0 只做六个，不做剪裁和延伸。**
剪裁和延伸的失败模式更隐蔽（面被剪没了但特征树显示成功），在没有实机验证过基础六个之前
不该往上叠。先把"能造面 + 能缝 + 能加厚"这条主干闭合。

**2026-12-06 为什么曲面不给 `sw_surf_status`。**
`sw_forge_status` 已经查了桥、SW、当前文档三件事，再开一个只会让模型多调一次。