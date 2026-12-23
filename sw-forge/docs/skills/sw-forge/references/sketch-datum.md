# sw-forge 参考：草图、基准与参考图

> 何时读：画/改草图、选草图面、建基准面/轴、参考图描轮廓，或使用 sketch_convert / sketch_offset / sketch_mirror 前。
> 主入口与硬约束见 ../SKILL.md；本文件保留迁出的完整参数与坑位，不删细节。

## op 参数速查
- `dimension` — 草图驱动尺寸（`sketch` `annotate` `expect_mm`）
- `plane` — 基准面（`on` `distance_mm` `axis` `angle_deg` `flip` `mid` `parallel_to` `tangent_to` `through_mm` `at_mm` `curve` `point`）
- `axis` — 基准轴（`refs`）；`sketch_face` — 面上开草图（`face_point_mm` `face_normal` `entities` `constraints` `dimensions`）
- `sketch_lengths` — 草图段长求和 mm（`name`）
- `ref_geometry` — 参考几何显示开关（`action`:status/hide/show/set、`kinds`…）
**纯图像参考（2，不碰 COM，依赖 Pillow）**
- `ref_trace` — 参考图→轮廓 mm 点（`image` `crop` `mode` `threshold` `polarity` `bg_tol` `component` `seed_px` `min_area` `connectivity` `scale` `origin_px` `flip_y` `offset_mm` `mirror_x` `smooth` `smooth_passes` `max_points` `out` `preview_out`）；`out` 单轮廓写 `[[x,y],…]` 可直接喂 `build`
- `ref_overlay` — 渲染图 vs 参考图三栏叠图 + 指标（`model` `ref` `out` `report_out`，各自 `*_crop`/`*_flip`/`*_rotate`/`*_mode`，`fit`:stretch/contain/cover；回 `iou` `dice` `precision` `recall` `aspect_diff_pct` `scale_aniso_pct`）
**草图补缺（core，3）**
- `sketch_convert` — 转换实体引用（`faces` 面点 / `edges` 边点、`loops`:outer/inner/all、起头 `sketch`|`plane`|`face_point_mm`(+`face_normal`)、`edit`）；`sketch_offset` — 等距实体（`sketch` `distance` `flip` `both` `chain` `cap` `make_construction` `add_dimensions` `segments` `edit`）；`sketch_mirror` — 草图实体镜像（`about` `entities` `edit`）

### 草图
- 实体 12 种：`line` `centerline` `rectangle` `circle` `arc` `ellipse` `polyline` `point` + `spline`（过点，`simulate_natural_ends`）、`spline_eq`（y=f(x)）、`spline_eq3`（首尾重合不算闭合轮廓，要补弦或拆两段）、`spline3`（只配 `on:"3d"`）。`ellipse` 写法 `{"type":"ellipse","center":[x,y],"major_radius":a,"minor_radius":b,"rotation_deg":θ}` 或 `center`+`major_point`+`minor_point`（SW2024 走 9 参 `CreateEllipse`）。
- 按参考图重建外形禁止用高密度 `polyline` 拟合：直边用 `line`、圆弧用 `arc`/`circle`、自由曲线用低控制点 `spline`、椭圆用 `ellipse`。样条会过冲，bbox 大千分之几。
- `sketch` 已统一关推理（`AddToDB`），弧走 10 参 `CreateArc`。`build` 的 `sketch` 步只认 front/top/right；已有零件的实体面上画草图一律优先 `sketch_face`；仅悬空自定义基准面才用 `sketch {on:"基准面N"}`，读不到报 `SKETCH_TRANSFORM_FAILED`。
- 别在草图里转图形（带实体件里会改形）：斜的靠 `plane` 建角度面再画轴对齐图形；`angle_deg=0` 会被拒，用 0.5。
- 草图阵列：`sketch` 步加 `pattern`，线性 `{"type":"linear","count_x":4,"spacing_x":20,"seeds":[2]}`，圆周 `{"type":"circular","count":4,"angle":360,"center":[0,0,0]}`；段数没涨抛 `SKETCH_PATTERN_FAILED`。
- 两个轮廓别放一张草图（`cut` 切不动，拆两张）。`FeatBox`/`Face2.GetBox` 对螺旋扫掠体虚胖，核对用 `GetTessTriangles`。
- **转换实体引用 / 等距**：`ISketchManager.ConvertEntities()` 本机空转，走 `sketch_convert`（内部 `SketchUseEdge3`）。`loops:"outer"` 默认外环、`"inner"` 只转内环、`"all"` 外+内（两次调用）；**没选中也返回 True，判成功只看 `added>0`**。草图态里 `SelectByID2 FACE` 只对与草图面平行/正对的面有效，垂直面改给 `edges`。等距：闭合环正数=外扩、负数内缩；`cap` 0 不封口/1 圆弧帽/2 直线帽；`make_construction` 是把源图元变构造线；新段插在列表前面，别按序号认新旧。

### 基准面 / 基准轴
- `axis {refs:["top","right"]}` → `基准轴1`（+Z），`nameVerified` 实读；`plane(axis=…)` 必须用真名。
- `plane` 回包带 `axes {u,v,n,origin_mm}`（`RefPlane.Transform` 实读）；`sketch` / `build` 的 sketch 回包带 `axes`：局部 `(a,b)` 落模型 = `origin_mm + a*u + b*v`，并标明 `input2d`（标准 front/top/right 的 2D 输入按模型平面坐标解释；自定义/偏移基准面的 2D 输入按草图局部 `u,v` 直落）。**偏移后 top/right 的局部轴常常反向**（实测上视偏移 v→−Z、右视偏移 u→−Z），在偏移面上画 2D 轮廓前先看 `axes`，否则轮廓会镜像到反侧。
- `plane` 常用组合：`mid:[{on:"top"},{face_point_mm:[0,0,0]}]` 中面；`parallel_to`+`through_mm` 过点平行；`tangent_to`+`at_mm` 相切；两参考不平行报 `NOT_PARALLEL`。**负偏移必须给 `flip:true`**，否则面贴原地。
- 绕轴转的轴必须落在基准面内：上视+Z 轴 90° 可成（n=(1,0,0)）；前视+Z 轴 90°/89° 一律 `REF_PLANE_FAILED`。
- `plane(curve, point)` 建的是 3D 草图面：`sketch`/`sweep` 能吃，`extrude`/`cut` 不认（改走角度面或 `feat_sweep_cut`）。
