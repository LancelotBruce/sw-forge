# sw-forge-mesh

SolidWorks 网格与逆向，给 DeepSeek Harness 用。系列里的第三包。

四个工具，回答一个问题：**STL 导进 SW 之后，能不能逆向成可加工的 B-Rep？**

| 工具 | 用途 | 状态 |
| --- | --- | --- |
| `sw_mesh_import` | 导入 STL，指定模型类型与单位 | 可用（导入体不可枚举是事实） |
| `sw_mesh_info` | 解 STL 文件：面数、顶点数、包围盒 | 可用（纯 Python 解文件） |
| `sw_mesh_to_surface` | 网格拟合曲面（`SurfaceFromMesh`） | **封存**（SW2024 不支持） |
| `sw_mesh_compare` | STL 包围盒 vs 实体包围盒，逆向验收 | 可用（纯 Python 解文件） |

---

## 结论先摆出来（2026-12-06 实机验收后修订）

**逆向这条路在本机 SW2024 走不通，但量它这条路通了。**

实机确认的两条硬事实：

1. **SW2024 把 STL 导入表示成 MacroFeature**——`GetBodies2` 拿不到 body（试过
   graphics/solid 两种导入偏好、`EditRebuild3`、`SelectByID2`、`Select2`，导入文档里
   枚举不到任何网格体）。凡是"导入后再从 SW 里取网格体"的路径在本机都不可用。
2. **`SurfaceFromMesh` 在本机 SW2024 所有参数组合返回 -1**（导入体、`ConvertToMeshBody`
   造出的网格体、球体网格均实测）。这条路径需要 **SW2022 及以下版本**——
   `sw_mesh_to_surface` 因此封存，不是待修。

所以这个包改了活法：**网格本来就是文件格式**。`sw_mesh_info` / `sw_mesh_compare`
改成**纯 Python 直接解 STL 文件**（二进制 84+50×N 字节，ASCII 逐行 token）——
包围盒、三角面数、顶点数全都能算出来。SW 那边只负责给目标实体的包围盒，
两边一比就完事。好处是把依赖从"SW 版本行为"换成"文件格式"：
2023、2024、以后任何版本都不会变。

逆向闭环（拟合曲面 → 缝合 → 加厚）在 SW2022 及以下还能走：

```
sw_mesh_import → sw_mesh_info（量基准）
              → sw_mesh_to_surface（拟合曲面，需 SW2022 及以下）
              → sw_surf_knit（缝合）
              → sw_surf_thicken（加厚）
              → sw_mesh_compare（验收）
```

后两步在 `sw-forge-surface` 里。

---

## 依赖

必须先装并启用 `sw-forge`（核心包）。逆向完整闭环还需要 `sw-forge-surface`。

```powershell
cd E:\DevTools\dsh\profiles\desktop
npm install D:\DSH-MODELING\repo\sw-forge\packages\core
npm install D:\DSH-MODELING\repo\sw-forge\packages\mesh
npm install D:\DSH-MODELING\repo\sw-forge\packages\surface   # 想走完整闭环才需要
```

---

## 单位是最容易出错的地方

STL 文件里不含单位信息。`sw_mesh_info` / `sw_mesh_compare` 按毫米解；导入时
`unit` 传错，整个模型会差 1000 倍，而且 SW 不会提醒。

```jsonc
sw_mesh_import({ "path": "D:\\件.stl", "modelType": "solid", "unit": "mm" })
```

---

## 状态

0.2.0，23 个 op 实机验收：mesh 两工具走文件解析复活，`sw_mesh_to_surface` 封存。

详细取舍见 `CHANGELOG.md`。