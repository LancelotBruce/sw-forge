# sw-forge 参考：草图、基准与参考图

> 何时读：画/改草图、选草图面、建基准面/轴、参考图描轮廓，或使用 sketch_convert / sketch_offset / sketch_mirror 前。
> 主入口与硬约束见 ../SKILL.md；本文件保留迁出的完整参数与坑位，不删细节。

## op 参数速查
- `dimension` — 草图驱动尺寸（`sketch` `annotate` `expect_mm`）
- 草图 `dimensions[]`（`sketch`/`sketch_face`/`build` 的 sketch 步）每条可带 `arc_end_condition`：`{"index":1,"condition":"min"}`（index 1=起点端/2=终点端，也认 start/end；condition=`none`/`center`/`min`/`max` 或 `0..3`），用于把水平/竖直/距离尺寸量到圆弧端点；回包 `items[].arcEndCondition` 带 Set/Get 回读结果
- 草图 `constraints[]` 点级引用：`a`/`b` 除实体下标或 `{"index":i,"seg":j}` 外，可用 `{"point":i}`（`GetSketchPoints2` 下标 0 起）、`{"point":[x,y]}`（草图局部 mm，容差 `tolerance_mm`/`tol` 默认 0.05）、`{"center_of":实体引用}`、`{"endpoint_of":实体引用,"which":"start"|"end"}`；支持 `coincident`（两点/点线重合）、`fix`（固定实体或点）、`midpoint`（`a` 线段 + `b` 点引用）。回包 `constraints.items[].targets` 注明解析到的点索引/坐标，`constraints.editState` 记录是否自动重进草图。`symmetric` 需三对象暂未开放
- 草图编辑态保护：`sketch`/`sketch_face` 的约束/尺寸以及 `sketch_convert`/`sketch_offset`/`sketch_mirror` 会在关键步骤检查 `ActiveSketch`；编辑态丢失时自动重进已知草图并在回包 `editState`/`editGuard` 标记 `recovered:true`，无法重进直接抛 `SKETCH_NOT_ACTIVE`，不会静默当成功
- `capture` 验收界面状态：`scope=window` 抓 SolidWorks 主窗整窗，`scope=statusbar` 抓窗口底部状态栏（`status_height` 默认 140）；不自动进/退草图编辑态，验收“完全定义”需先进入草图编辑态
- `plane` — 基准面（`on` `distance_mm` `axis` `angle_deg` `flip` `mid` `parallel_to` `tangent_to` `through_mm` `at_mm` `curve` `point`）
- `axis` — 基准轴（`refs`）；`sketch_face` — 面上开草图（`face_point_mm` `face_normal` `entities` `constraints` `dimensions`）。**NO_FACE 诊断（2026-12-30 实机）**：`err.data` 带 `faceTypeCounts`、`nonPlanarCandidates`、`nonPlanarCandidatesNormalMismatch`、`planarCandidatesNearPoint`、`planarCandidatesNormalMismatch` 与 `recommendedOffsetPlane`（`{op:"plane",parallel_to:{on:"top"},through_mm:[...],thenUse}`）；法向不匹配/点在圆柱等非平面上时列出圆柱候选并建议偏移基准面。**注意选择仍按平面 bbox 距离+法向，若点靠近圆角/圆柱但法向命中某斜平面，可能选中远处平面；实机验证非平面时传不匹配任何平面的法向并核对 `face_center_mm`。**
- `sketch_lengths` — 草图段长求和 mm（`name`）
- `ref_geometry` — 参考几何显示开关（`action`:status/hide/show/set、`kinds`…）
**纯图像参考（2，不碰 COM，依赖 Pillow）**
> 识图能力预检 `capabilities`、纯文本看图停手话术、`plan.dimension_ledger` / `marker_only` 见 `vision-preflight.md`。
- `ref_trace` — 参考图→轮廓 mm 点（`image` `crop` `mode` `threshold` `polarity` `bg_tol` `component` `seed_px` `min_area` `connectivity` `scale` `origin_px` `flip_y` `offset_mm` `mirror_x` `smooth` `smooth_passes` `max_points` `out` `preview_out`）；`out` 单轮廓写 `[[x,y],…]` 可直接喂 `build`
- `ref_overlay` — 渲染图 vs 参考图三栏叠图 + 指标（`model` `ref` `out` `report_out`，各自 `*_crop`/`*_flip`/`*_rotate`/`*_mode`，`fit`:stretch/contain/cover；回 `iou` `dice` `precision` `recall` `aspect_diff_pct` `scale_aniso_pct`）
**草图补缺（core，3）**
- `sketch_convert` — 转换实体引用（`faces` 面点 / `edges` 边点、`loops`:outer/inner/all、起头 `sketch`|`plane`|`face_point_mm`(+`face_normal`)、`edit`）；`sketch_offset` — 等距实体（`sketch` `distance` `flip` `both` `chain` `cap` `make_construction` `add_dimensions` `segments` `edit`）；`sketch_mirror` — 草图实体镜像（`about` `entities` `edit`）

### 草图
- 实体 12 种：`line` `centerline` `rectangle` `circle` `arc` `ellipse` `polyline` `point` + `spline`（过点，`simulate_natural_ends`）、`spline_eq`（y=f(x)）、`spline_eq3`（首尾重合不算闭合轮廓，要补弦或拆两段）、`spline3`（只配 `on:"3d"`）。`ellipse` 写法 `{"type":"ellipse","center":[x,y],"major_radius":a,"minor_radius":b,"rotation_deg":θ}` 或 `center`+`major_point`+`minor_point`（SW2024 走 9 参 `CreateEllipse`）。
- 按参考图重建外形禁止用高密度 `polyline` 拟合：直边用 `line`、圆弧用 `arc`/`circle`、自由曲线用低控制点 `spline`、椭圆用 `ellipse`。样条会过冲，bbox 大千分之几。
- `build` 的显式草图名有写前预检（2026-12-26）：extrude/cut/revolve/loft 的 `sketch`/`profiles` 与 sweep 的 `profile`/`path` 在写入前核对；首步前有缺失直接拦下（不写不回滚），回包 `precheck:true`、`modelUntouched:true`、`availableSketches`、`suggestedSketches`，错误码 `SKETCH_NOT_FOUND` 并提示最接近名称（如传 `草图4` 实际 `草图5`）；同一批前面有 sketch 步时等生成真实名后在下一步前核对；省略 `sketch` 仍用最新草图。
- `sketch` 已统一关推理（`AddToDB`），弧走 10 参 `CreateArc`。`build` 的 `sketch` 步同样支持 `on`/`coords`；已有零件的实体面上画草图一律优先 `sketch_face`；仅悬空自定义基准面才用 `sketch {on:"基准面N"}`，读不到变换报 `SKETCH_TRANSFORM_FAILED`。
- **草图点坐标语义 `coords`（2026-12-26）**：`sketch` 步/`build` 的 sketch 步支持 `coords: "auto"|"local"|"model"`（默认 `auto`）。
  - `local`：二维 `[u,v]` 或 `[u,v,0]` 一律按草图局部坐标落点，不做模型投影（3 元第三分量必须 ≈0，否则 `BAD_REQUEST`）。
  - `model`：只收 3 元模型坐标 `[x,y,z]` mm；自定义基准面按 `RefPlane.Transform` 的平面方程（容差 0.05mm）写前校验，不在面上报 `POINT_OFF_PLANE` 并附 `spatialFrame`。
  - `auto`：兼容旧行为（2 元当局部 `(u,v)`、3 元当模型坐标）；自定义基准面上的 3 元点也会先做平面方程预检，防止把局部 `[a,b,0]` 误当模型点投飞（旧坑表现是轮廓塌缩/`COM_NULL`）。
  - 回包带 `coordsMode`（显式模式，或 auto 下实际 `local`/`model`/`mixed`）、`coordsRequested`、`coordsPointCounts`。所有坐标校验在选基准面/进草图之前完成，不把 SW 留在草图模式。
- 别在草图里转图形（带实体件里会改形）：斜的靠 `plane` 建角度面再画轴对齐图形；`angle_deg=0` 会被拒，用 0.5。
- 草图阵列：`sketch` 步加 `pattern`，线性 `{"type":"linear","count_x":4,"spacing_x":20,"seeds":[2]}`，圆周 `{"type":"circular","count":4,"angle":360,"center":[0,0,0]}`；段数没涨抛 `SKETCH_PATTERN_FAILED`。
- 两个轮廓别放一张草图（`cut` 切不动，拆两张）。`FeatBox`/`Face2.GetBox` 对螺旋扫掠体虚胖，核对用 `GetTessTriangles`。
- **转换实体引用 / 等距**：`ISketchManager.ConvertEntities()` 本机空转，走 `sketch_convert`（内部 `SketchUseEdge3`）。`loops:"outer"` 默认外环、`"inner"` 只转内环、`"all"` 外+内（两次调用）；**没选中也返回 True，判成功只看 `added>0`**。草图态里 `SelectByID2 FACE` 只对与草图面平行/正对的面有效，垂直面改给 `edges`。等距：闭合环正数=外扩、负数内缩；`cap` 0 不封口/1 圆弧帽/2 直线帽；`make_construction` 是把源图元变构造线；新段插在列表前面，别按序号认新旧。

### 基准面 / 基准轴
- `axis {refs:["top","right"]}` → `基准轴1`（+Z），`nameVerified` 实读；`plane(axis=…)` 必须用真名。
- `plane` 回包带 `axes {u,v,n,origin_mm}`（`RefPlane.Transform` 实读）；建偏移面后会核对新原点沿基面法向的实际位移是否等于请求距离，明显不符则回滚删除新面并报 `REF_PLANE_OFFSET_MISMATCH`（`data` 带 `expectedAbsMm`/`actualAbsMm`/`deltaMm`/`baseOriginMm`/`newOriginMm`），此时改用 `parallel_to`+`through_mm` 或核对 `flip`/方向，不要假设建面成功；`sketch` / `build` 的 sketch 回包带 `axes`：局部 `(a,b)` 落模型 = `origin_mm + a*u + b*v`，并标明 `input2d`（标准 front/top/right 的 2D 输入按模型平面坐标解释；自定义/偏移基准面的 2D 输入按草图局部 `u,v` 直落）。**偏移后 top/right 的局部轴常常反向**（实测上视偏移 v→−Z、右视偏移 u→−Z），在偏移面上画 2D 轮廓前先看 `axes`，否则轮廓会镜像到反侧。
- `plane` 常用组合：`mid:[{on:"top"},{face_point_mm:[0,0,0]}]` 中面；`parallel_to`+`through_mm` 过点平行；`tangent_to`+`at_mm` 相切；两参考不平行报 `NOT_PARALLEL`。**负偏移必须给 `flip:true`**；若 `on`+`distance_mm` 建面后实测原点没移动会被新自检拦下（`REF_PLANE_OFFSET_MISMATCH`），改用 `parallel_to`+`through_mm` 更稳。
- **基准面防重复（2026-12-28）**：`plane` 建完会比对顶层已有基准面坐标系（原点距离 ≤0.05mm 且 u/v/n 同向）；若与已有面重合，自动回滚刚建的新面并复用已有面，回包 `reused:true`、`name` 为已有面名、`newFeatures:[]`、`rolledBack` 为刚删的新面名、`requested` 留原请求（`base`/`distanceMm`）。回滚新面未确认删除时保留新面并给 `reuseWarning`。建模前仍先看 `inspect.treeHygiene.customPlanes` 能否复用，别靠重复建面凑。
- 绕轴转的轴必须落在基准面内：上视+Z 轴 90° 可成（n=(1,0,0)）；前视+Z 轴 90°/89° 一律 `REF_PLANE_FAILED`。
- `plane(curve, point)` 建的是 3D 草图面：`sketch`/`sweep` 能吃，`extrude`/`cut` 不认（改走角度面或 `feat_sweep_cut`）。
