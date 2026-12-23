# 版本记录

> **版本口径（2026-12-20 核对）**：本包随五包统一 **`0.2.3`**（`packages/mesh/package.json` 与根 workspace、`forge_server.VERSION` 同步）；此前的 `0.2.2` / `0.1.5` 口径与 `0.4.0` / `0.2.0` 过程号只作历史。

## [未发布] 2026-12-23

- `mesh_import` 成功回包新增 `importForm`（SW2024 常为 `MacroFeature`）与 `meshPostProcessAvailable`，明确“导入成功但 GetBodies2 枚举不到网格体，别继续调 mesh 后处理”；`LoadFile4` 错误码 1 补“同一 STL 可能已打开，先关原导入文档”的提示。`LoadFile4(path,"r",None,0)` 绑定修复保持。实机验证返回 `importForm=MacroFeature / meshPostProcessAvailable=false`。

## [0.2.3] 2026-12-20（版本对齐）

随五包统一 `0.2.2` → **`0.2.3`**，无独立功能变更；工具仍是 3 个（`mesh_import` / `mesh_info` / `mesh_compare`），`mesh_to_surface` 继续封存未注册。

## [0.2.2] 2026-12-17（版本对齐）

仅版本号随五包统一抬到 `0.2.2`，无独立功能变更；工具仍是 3 个（`mesh_import` / `mesh_info` / `mesh_compare`），`mesh_to_surface` 继续封存未注册。

## [0.2.0] - 2026-12-06

SW2024 实机验收后的大改：两个工具从"依赖 SW 导入行为"改成"纯 Python 解 STL 文件"，
一个工具封存。

### 变更

- `sw_mesh_info` / `sw_mesh_compare` 改成**直接解析 STL 文件**（二进制 84+50×N 字节 +
  ASCII 逐行 token），返回面数、顶点数、包围盒。网格盒不再从 SW 的 body 取——
  SW2024 导入的 MacroFeature 拿不到 body，但文件本身什么版本都能解。依赖从
  "SW 版本行为"换成"文件格式"，2023/2024/以后都不会变。`sw_mesh_compare` 的
  实体盒仍从活动文档的实体体取，两边一比。
- `sw_mesh_to_surface` **封存**：`SurfaceFromMesh` 在本机 SW2024 所有参数组合
  （导入体 / `ConvertToMeshBody` 造出的网格体 / 球体网格，auto 与具体类型，
  tol 0.2~0.05，extend 0~1）全部返回 -1。这条路径需要 **SW2022 及以下版本**。
  不再尝试调用，直接报 `SURFACE_SEALED` 版本限制。
- `sw_mesh_import` 保留：导入成功但枚举不到网格体是事实不是错误——SW2024 把
  STL 导入表示成 MacroFeature，`meshBodies` 恒为 0。返回里写明这一点。
- 不做 `ConvertToMeshBody` 路线：转换出的网格和原实体比必然相等，测出来的
  "通过"是假的。

### 验证

- 23 个 op 五级实机验收（L0~L5）：`sw_mesh_info` / `sw_mesh_compare` 走文件解析
  复活；`sw_mesh_to_surface` 报 `SURFACE_SEALED`；`sw_mesh_import` 打开 STL ok、
  `meshBodies=0`（自洽）。

### 决策记录

**2026-12-06 为什么 `sw_mesh_info` / `sw_mesh_compare` 改成解文件而不是修导入。**
SW2024 的导入行为（MacroFeature 不可枚举）是版本行为，修不了也不该修——网格
本来就是文件格式，解析它不需要 SW 参与。这样两个工具在任何 SW 版本上都成立。

**2026-12-06 为什么 `sw_mesh_to_surface` 封存而不是标"待修"。**
`SurfaceFromMesh` 返回 -1 不是参数没调对，是这条 API 在 SW2024 上不可用
（需 SW2022 及以下）。标"待修"会让人反复试；标版本限制，一次说清。

## [0.1.1] - 2026-12-06

SW2024 实机联调：四个网格工具各跑一轮。

### 修复

- `ops_mesh.py`：`LoadFile4` 的选项参数改传 `VARIANT`，原字典直传被拒
- `ops_mesh.py`：`EditRebuild3` 零参调用改取 `_value`

## [0.1.0] - 2026-12-06

第一个版本。网格与逆向，四个工具。

这个包存在的唯一理由是回答一个问题：**STL 导进 SW 之后，能不能逆向成 B-Rep？**
答案是"能，但不能直接来"——必须先拟合成曲面。整个包就围绕这条路径组织。

### 新增

| 工具 | 干什么 | 底层 API |
| --- | --- | --- |
| `sw_mesh_import` | 导入 STL，指定模型类型和单位 | `ISldWorks.LoadFile4` + 偏好 208/210 |
| `sw_mesh_info` | 网格体数量、三角面数、包围盒 | `IBody2.IsMeshBody` / `IMeshBody.GetFacetCount` / `GetBodyBox` |
| `sw_mesh_to_surface` | 网格拟合曲面 | `IMeshBody.SurfaceFromMesh(Type, Tol, Extend, ErrorCode&)` |
| `sw_mesh_compare` | 网格包围盒 vs 实体包围盒，逆向验收 | `IBody2.GetBodyBox` + `GetType` |

### 这个包建立在一个已经确认的事实上

STL 导入后是 **MeshBody**，`swBodyType_e` 里 `swMeshBody = 6`，**是 SW 认可的一等 Body 类型**，
不是"认不出来的垃圾"。但它**没有 Face / Edge 拓扑**：`GetFaces()` / `GetEdges()` 返回空。

由此推出一串硬结论，全部写进了工具 description 里，免得模型反复试：

- 面/边选择、圆角、打孔、抽壳，对网格体全部无效
- 导出 STEP 也不行（STEP 要 B-Rep）
- `swImportStlVrmlModelType = Solid` 只是打个"实心"的分类标签，**不是**把它变成 B-Rep

能走通的路只有一条：

```
sw_mesh_import → sw_mesh_info（量基准）→ sw_mesh_to_surface（拟合）
              → sw_surf_stitch（缝合）→ sw_surf_thicken（加厚）
              → sw_mesh_compare（验收）
```

### 验证

- 4 个 JS 文件 `node --check` 通过；`ops_mesh.py` 能 `py_compile`。
- 核心包带 `SW_FORGE_OP_PATH` 启动时，本包 4 个 op 被正确发现，总数 8 → 12。
- **四个工具全部未在真机 SolidWorks 上跑过。**

### 已知问题

- `sw_mesh_to_surface` 的 `auto`（`-1`）不是官方文档里的值，是把"让 SW 自己判断"硬凑出来的。实机如果报错，必须改成 `plane` / `cylinder` / `bsurf` 具体类型。
- `SurfaceFromMesh` 返回的是 Object（可能是曲面体数组，也可能是 None），本版**不解析返回值**，只读 `ErrorCode` 和事后统计曲面体数量。真实成功与否靠"曲面体数量变了没有"判断，不够硬。
- `sw_mesh_import` 会**改掉用户的全局 STL 导入偏好**（208/210）且不还原。如果用户平时习惯用别的设置，这一条会烦人。
- `sw_mesh_compare` 只比包围盒，不比形状。体积一样、形状不同的情况它看不出来。

## [0.3.0] - 计划中

- `sw_mesh_volume`：网格体的体积和表面积（`IMeshBody.GetFacets` 自己算，或走质量属性）
- `sw_mesh_decimate`：网格抽稀，几十万面的 STL 拟合前先减面
- `sw_mesh_section`：沿指定平面切一刀，看截面轮廓对不对
- `sw_mesh_to_surface` 留在封存状态：只有在 SW2022 及以下的机器上才值得重新启用

---

## 决策记录

**2026-12-06 为什么导出 STL 不放在这个包。**
核心包的 `sw_forge_export` 已经能导 STL，`SaveAs` 一步就够。这里再放一个只会撞车。

**2026-12-06 为什么 `sw_mesh_compare` 只比包围盒。**
比形状要么做点云最近距离（需要自己读 facets，几十万点太慢），要么靠 SW 的 Deviation Analysis（`IModelDocExtension` 里没有稳定的封装）。0.1.0 先用包围盒兜住"尺寸建歪了"这个最常见的错误，形状偏差留给 0.2.0。