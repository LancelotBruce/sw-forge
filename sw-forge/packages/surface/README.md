# sw-forge-surface

SolidWorks 曲面，给 DeepSeek Harness 用。系列里的第二包。

六个工具，覆盖"从草图造面 → 缝起来 → 加厚成实体"这条主干。

| 工具 | 用途 |
| --- | --- |
| `sw_surf_revolve` | 草图绕轴转出曲面 |
| `sw_surf_sweep` | 轮廓沿路径扫出曲面（支持圆形轮廓） |
| `sw_surf_loft` | 多轮廓放样 |
| `sw_surf_fill` | 闭合边界补面 |
| `sw_surf_knit` | 缝合，可缝成实体 |
| `sw_surf_thicken` | 曲面加厚成实体 |

---

## 依赖核心包

**必须先装并启用 `sw-forge`。** 它起 Python 进程、按住那条唯一的通道。

只装本包的话，工具会出现，但一调用就返回 `BRIDGE_MISSING`。

为什么不能自己起进程：SolidWorks 单实例，"选中了什么面"是全局状态。多个 Python 进程各连一次，一个包刚选好的面会被另一个包覆盖，圆角加到错的边上，而且返回值看不出来。

```powershell
cd E:\DevTools\dsh\profiles\desktop
npm install D:\DSH-MODELING\repo\sw-forge\packages\core
npm install D:\DSH-MODELING\repo\sw-forge\packages\surface
```

---

## 用法

这些工具只认**草图名**，不认坐标。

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

0.1.0 的六个工具**全部未在真机 SolidWorks 上跑过**。实机验证时重点看两件事：mark 惯例对不对、`InsertRevolvedRefSurface` 是否接受"草图 + 轴"这种选法。

详细取舍和已知问题见 `CHANGELOG.md`。