# sw-forge-surface

SolidWorks 曲面工具包（Node 工具 + Python 桥 op）。系列里的第二包。

七个工具，覆盖"从草图造面 → 放样/填充/边界 → 缝起来 → 加厚成实体"这条主干。

| 工具 | 用途 |
| --- | --- |
| `sw_surf_revolve` | 草图绕轴转出曲面 |
| `sw_surf_sweep` | 轮廓沿路径扫出曲面（支持圆形轮廓） |
| `sw_surf_loft` | 多轮廓/子轮廓/草图段/SelectionManager 选择组放样 |
| `sw_surf_fill` | 闭合边界补面（T18：开放分辨率 1–3、Options 位掩码、曲率控制边界与约束曲线） |
| `sw_surf_net_blend` | 边界曲面 NetBlend（T18：曲面体/边/面，官方方向 mark 与曲线/方向数据） |
| `sw_surf_knit` | 缝合，可缝成实体 |
| `sw_surf_thicken` | 曲面加厚成实体 |

另有只走 `sw_op`、未注册 JS 工具的 `surf_planar`（闭合平面草图补成平面曲面）与 `surf_extrude`（曲面拉伸，可选封盖成实体）。

---

## 依赖核心包

**必须先装并启用 `sw-forge`。** 它起 Python 进程、按住那条唯一的通道。

只装本包的话，工具会出现，但一调用就返回 `BRIDGE_MISSING`。

为什么不能自己起进程：SolidWorks 单实例，"选中了什么面"是全局状态。多个 Python 进程各连一次，一个包刚选好的面会被另一个包覆盖，圆角加到错的边上，而且返回值看不出来。

```powershell
# 在宿主工程目录里（<本仓库路径> 换成本机克隆路径）
npm install <本仓库路径>\sw-forge\packages\core
npm install <本仓库路径>\sw-forge\packages\surface
```

---

## 用法

这些工具以**草图/特征/曲面体/边/面名字或语义选择器**为主，不靠射线猜面。T16 起 `sw_surf_loft` 支持同一草图内的子轮廓/草图段/选择组：

```jsonc
// 先有草图（core 的 sw_forge_build 画，或打开已有件）
sw_surf_revolve({ "sketch": "Sketch2", "angle": 180 })

// 面出来了，缝一下再给厚度
sw_surf_knit({ "formSolid": false })
sw_surf_thicken({ "thickness": 2 })

// 加厚后体积 ≈ 面积 × 厚度，核对一下
sw_forge_mass_properties({})
```

角度传**度**。SW 的内部单位是弧度，转接在 Python 侧做掉了。

---

## 一条必须知道的约束

这些 `Insert*` API 不吃参数，吃的是**调用前的选择集和选择 mark**：

| 对象 | mark |
| --- | --- |
| 轮廓 / 首轮廓 | 1 |
| 第 2、3…轮廓 | 2、3、… |
| 路径 | 4 |
| 引导线 | 4 |

这套惯例不在 DLL 里，反射查不到，只能实机试。所以每个工具失败时都会把"选了什么、mark 几"写进错误信息。

---

## 状态

0.1.0 的六个工具已在后续版本逐项实机验证；2026-12-24 T16/T18 实机（SW2024 SP0.1）：
`surf_loft` 子轮廓/选择组放样、`surf_fill` 参数化、`surf_net_blend` 两块平面曲面体（曲面/实体）全部通过。
`surf_net_blend` 的草图曲线路径在整圆测试时曾触发 SW 崩溃，当前入口只开放 `surface_body`/`edge`/`face`。
详细取舍和已知问题见 `CHANGELOG.md`。