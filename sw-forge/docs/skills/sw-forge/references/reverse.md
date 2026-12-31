# 逆向分析与通用参考核验（离线工具）

适用：拿到实物/3MF/STL/OBJ/PLY/OFF/GLB/glTF/三视图/工程图/截图等参考，需要先量化核对再建模或收尾验收。全部离线运行，不需要 SolidWorks 打开文件。

## 工具一览

| 工具 / op | 用途 |
|---|---|
| `sw_mesh_components` / `mesh_components` | 拆 STL / 3MF（含 Bambu/Orca production 扩展的多 `.model` 与矩阵变换，读取 `model_settings.config` 对象名）以及 OBJ / PLY / OFF / GLB / glTF 组件并统计：三角面、顶点、包围盒、尺寸、面积、体积、水密。单文件 STL 内多个不连通壳体自动按连通壳体拆成 `index:0..N` 组件（名称 `<文件名>_shellN`）；多组件用 `component` 按索引或名称片段选件。单 STL 要质心/边界边/非流形边/壳体数/Euler 特征/genus 深拓扑统计时改走 `measure kind=part`（共用 `mesh_geom.part_stats` 内核）。 |
| `sw_mesh_slice` / `mesh_slice` | 轴对齐 X/Y/Z 平面切片：`axis` + `values:[mm...]`，多值批量、多组件/多格式（经 `load_mesh_components`），返回闭合轮廓环、环数、面积、周长、UV 包围盒；`outPng` 输出轮廓拼图。用于多格式/多组件批量切片。任意平面单截面、孔分类/孔心孔距/SVG 用 `measure kind=section`；两者共用 `mesh_geom.section_mesh` 内核。`sw_forge_measure_mesh` 的 `part / section / closest / gap / thickness / angle(probe)` 同样支持单 STL 多连通壳选件：A 侧用 `component`（别名 `componentA`），B 侧用 `componentB`，同一 STL 可分别测两个壳体（无需先拆件导出）。 |
| `sw_mesh_views` / `mesh_views` | 三视图（`top` / `front` / `right`）轮廓栅格出图到 PNG，返回各视图面积与范围；用于人工/视觉模型对照。不是带光照材质渲染。 |
| `sw_mesh_tooth_profile` / `mesh_tooth_profile` | 离线齿形/齿廓参数识别：在齿宽中部（或 `sliceZMm` / `zRatio` / `value` 指定位置）切垂直轴线截面，取闭合环按质心转极坐标 `r(θ)`；FFT 求齿数 `N` 与角周期，扇区中位数取齿顶/齿根直径，`r(θ)` 中位数（齿厚角宽=齿槽角宽）反推分度圆与模数候选；按 14.5°/20°/25° 候选拟合渐开线，输出最小残差压力角、拟合误差与候选表；再沿轴向扫齿段、用 5 层截面 FFT 相位解缠反算螺旋角（直齿 0°，不可测为 `null` 不猜）。非齿轮/非渐开线返回 `recognized:false` 与原因、不抛错、不硬给结果。 |
| `sw_mesh_shape_compare` / `mesh_shape_compare` | 目标网格 vs 参考网格：三视图轮廓 IoU、缺失/多余面积、高度场差值（平均/P95/最大/超 `heightTolMm` 面积）、包围盒三轴尺寸差；`outPng` 输出每视图三联差异图（红=参考有目标缺，蓝=目标多出，绿=重合）。参考是多组件 3MF 时自动逐组件打分选最佳；可指定 `referenceComponent`。 |
| `sw_mesh_convert` / `mesh_convert` | 离线多格式转换：STL / 3MF / OBJ / PLY / OFF / GLB / glTF → `.stl`（合并网格）或 `.3mf`（保留对象名/多组件，mm）。写后自动回读校验面数与包围盒，返回 `receipt`（bytes / sha256）和 `readback`；目标已存在默认拒绝，需 `overwrite:true`。 |
| `sw_cad_to_mesh` / `cad_to_mesh` | SolidWorks 外来 CAD 中转：STEP / STP / IGS / IGES → `.stl`（mm）。走 `GetImportFileData + LoadFile4` 导入临时零件（OpenDoc6 对外来 CAD 返回 2097152），导出后立即关闭不改源文件；STL 写后离线回读校验面数/包围盒并返回回执。STEP 已实机验证，IGES 同路径待样本。 |
| `sw_import_step` / `import_step` | STEP / STP / IGS / IGES 可编辑导入：经 SolidWorks `GetImportFileData + LoadFile4`，临时关闭 3D Interconnect、多实体作零件数据导入（`finally` 恢复原偏好），校验导入文档是零件且 `solidBodies>0`（可用 `expectSolids` 严格校验，不符报 `CAD_IMPORT_COUNT_MISMATCH` 且不保存），另存为新 `.sldprt`（默认不覆盖，需 `overwrite:true`）并返回实体/曲面体/特征树/体积快照与 bytes/sha256 回执。`keepOpen:true` 保留导入文档继续建模，默认关闭临时文档。实机验收待补验。 |
| `sw_mesh_repair` / `mesh_repair` | 离线网格修复（3D 打印前处理）：顶点焊接去重、删重复/退化三角面、法线统一朝外（闭合实体的奇嵌套内腔壳自动反向，保持“外壳体积减内腔”）、按边界最大边数补洞（小洞直接补面，n≥4 用中心扇形）、流形内部边折叠减面；输出 `.stl` 合并或 `.3mf` 保留组件，写后回读校验面数与包围盒，回包给 `before`/`after`（facets/points/watertight/boundaryEdges/nonManifoldEdges/shells/genus/volumeMm3/surfaceAreaMm2/bbox）和 `changes`（重复面/退化面/法线翻转/补洞/减面）。不依赖 SolidWorks。 |
| `sw_blender_convert` / `blender_convert` | 可选 Blender 适配器：`BLEND / FBX / DAE / USD / USDZ / GLB / glTF / OBJ / PLY / STL` 与 `.blend/.fbx/.glb/.gltf/.obj/.ply/.stl` 互转。用本机 Blender 后台执行（`SW_FORGE_BLENDER` / `BLENDER_EXE` 可指定可执行文件），可选 `unitScale` 导出前整体缩放；输出为 STL/OBJ/PLY/GLB/glTF 时自动离线回读校验；未安装 Blender 报 `BLENDER_NOT_FOUND`。 |
| `sw_reference_check` / `reference_check` | 通用参考核验：`target`（任意已支持网格）+ `references` 任意参考集合，按后缀识别 `mesh / image / drawing / document / cad`。 |
| `template_reverse`（op only，走 `sw_op` / HTTP `/op`） | 模板逆向与重建：只读提取 SLDPRT/SLDPRTDOT 的特征树、父子关系、草图段（直线/圆弧/圆+构造线，mm；圆弧带 `rotationDir` 转向、`mid_mm` 过点、`sweepDeg` 带符号扫掠角、`isCircle`）、驱动尺寸（D1..D 与值）、基准面变换及实体/曲面体统计，回 `sw_forge.reverse_manifest/v1`；`mode:"rebuild"` 用断链接派生把源特征树与实体实例化到独立 `.SLDPRT`，删除临时源副本后重开目标件，逐项核验实体/曲面数、包围盒、体积、面积、面/边数与结构摘要，并写 `.manifest.json` 报告。当前是几何级派生重建（保留原特征树与尺寸，不是从零逐特征重画），详见下方说明。 |

> 需要把探索性草稿**瘦身成定稿**（按最终几何重识别特征、不继承原草稿特征树）时走 `final_rebuild`，见 [final-rebuild.md](final-rebuild.md)；`template_reverse` 的 rebuild 是保留原树的派生重建，不承担瘦身。

## 格式与单位口径

- **离线直接读取**：STL / 3MF / OBJ / PLY（ASCII、binary LE/BE）/ OFF / GLB / glTF 2.0（静态三角网格）。`ref_analysis.load_mesh_components` 会自动识别这些格式，供 `mesh_*` 与 `reference_check` 直接使用。
- **单位**：STL/3MF 按文件单位换算 mm；glTF 规范默认米→mm（×1000），可用 `glbUnit` 或 `unitScale` 覆盖；OBJ/PLY/OFF 无统一单位，默认按 mm，可用 `unitScale` 覆盖。GLB/glTF 不自动旋转 Y-up/Z-up，材质/动画/蒙皮/非三角图元忽略（非三角给 warning，Draco/meshopt 压缩扩展明确拒绝并提示外部转换）。
- **不上离线硬解的格式（明确路由）**：STEP/STP/IGS/IGES → `cad_to_mesh` 经 SolidWorks 导入并导出 STL（只读参考/对比）；要接续建模/编辑则走 `sw_import_step` 另存可编辑 `.sldprt`；SLDPRT/SLDASM/Parasolid/X_T/SAT 等其余 CAD 实体 → SolidWorks 原生打开并导出 STL/3MF 后再回到 `mesh_convert` / `reference_check`。BLEND/FBX/DAE/USD/USDZ 等重格式 → `blender_convert` 经 Blender 转 OBJ/GLB/STL，或直接经 Blender 导出需要的格式；PDF/DXF/DWG/SVG/图片 → 保持图纸/图像参考登记。

## 逆向开工闸门（先判定，再建模）

逆向建模/重建开工前，先把以下三项写入工作记录或开工卡，再执行导入和建模：

1. **是否走 `final_rebuild`**：写“走 / 不走”；不走的写明原因（例如本次只做测量/对比、不是定稿重建），不静默省略。
2. **依据**：若计划走，先确认当前零件是否落在 `references/final-rebuild.md` 的已支持范围；规则件进入 `plan` 只读预检，复杂件/不支持项按 `UNSUPPORTED_FEATURE`/`UNSUPPORTED_*` 如实记录，不猜不近似。若工具尚未实现或当前不可执行，明确写“不可执行/未执行”，不能只做完装配交付就写收口。
3. **状态口径**：逆向测量/几何还原样本（T60）与定稿重建（T58）分开记状态；没有实际走 `final_rebuild`（`plan → 临时重建 → 几何校验 → 备份/原子替换`）的件，不能算 T58 验证样本，也不能事后用“复杂/超出首版范围”解释漏做。

> 范围判定在开工时做并留痕；交付时按开工口径核对，缺哪一步写哪一步“未执行”，不追记成已完成。

## 逆向预检：先工具后脚本（T55）

拿到实物/网格/图纸作参考时，先按工具链拿可复核回执，再决定是否写脚本；不许跳过现成工具直接写脚本拟合或重建：

1. **拆件**：`sw_mesh_components` 拆组件/连通壳体，拿包围盒、尺寸、体积、水密与组件名。
2. **切片/截面**：轴对齐多切片用 `sw_mesh_slice`（带 `outPng`）；任意平面单截面、孔心/孔径/孔距用 `sw_forge_measure_mesh {kind:"section"}`（或 `sw_op measure`）；齿轮齿数/顶根分度圆/压力角/螺旋角用 `sw_mesh_tooth_profile`。
3. **测量与校核**：尺寸、间隙、壁厚、角度用 `sw_forge_measure_mesh`（`part/section/closest/gap/thickness/angle`）；参考一致性用 `sw_reference_check` / `sw_mesh_shape_compare`；模板特征树/尺寸用 `template_reverse`。
4. **脚本只补未覆盖环节**：只有现成工具未覆盖且必须写脚本的环节（如自定义算法实验）才写脚本，并必须引用/对照上述工具回执（输入文件、参数、关键数值、图件）；不得用脚本结果替代工具预检，更不能跳过工具直接拟合出数。

## 多实体/一体成型 STL：先隔离测量，再做配合审计（T60）

原文件是多零件但按“一体成型/就位”导出时，配合空隙可能只有 0.2 mm 级、局部还有 0.5 mm 级过盈；只看 `solids=3` 或把导入体当并列零件，会把已插合的轴当孔壁测。2026-12-29 平板支架实测复盘后新增以下 op（2026-12-30 SW2025 实机已验证 `body_isolate`/`probe_fit`/`ray_fit`；`probe_fit` 输出 `sanity` 量级自检与 `qualityWarnings`，拟合用 RANSAC 圆并统计 `insidePointCount/outlierPointCount/outlierMaxResidualMm`；`mesh_import/status` 字段、`fit_audit`、`reverse_compare`、`clearance_scan` 仍待完整实机样本）：

- **`mesh_import` 回包带 `bodyCount` / `bodies[]` / `overlapPairs[]` / `bodySummaryHint`**：导入 `MacroFeature` 图形参考体时也可能已有实体 Body；看到 `overlapPairs` 非空先怀疑已插合/一体成型。`status` 会顺带返回活动文档的 `bodies`、`overlapPairs`、`bodySummaryHint`（失败时降级为 `bodyManifestError`，不阻断 status）。
- **`body_isolate`**：`{doc, action:"only"|"hide"|"show"|"all"|"list", bodies|bodyFilter}` 按索引或名称片段只显示/隐藏/恢复 Body；用于人工观察或者 `probe_fit` 前的隔离。
- **`probe_fit`（别名 `ray_fit`）**：`SelectByRay` + `GetTessTriangles(False)` 采样后拟合。径向模式 `{doc, bodyFilter, mode:"hole"|"shaft", axisPointMm, axis, samples, axialOffsets?, startRadiusMm?, flatTolMm?}` 自动隔离其它 Body，按射线交点拟合圆/圆弧+平边/平面，回包 `fit.circle.diameterMm/centerMm/maxResidualMm/confidence`、`fit.flats[]`（距心、对边总高、弦长、残差）与 `hitRate`；轴向/单射线模式 `{mode:"axial"|"ray", originMm, direction|axis, bothDirections?}` 用于量孔深/端面位置。**必须给 `bodyFilter`，否则会命中其它实体**。
- **`fit_audit`**：`{features:[{id, kind:"hole"|"shaft", body?, centerMm, axis, diameterMm, rangeMm|startMm/endMm|depthMm, maxDiameterMm?, flatHeightMm?}], axisTolDeg?, offsetTolMm?, allowInterference?, maxInterferenceMm?, requireInsertion?}`。纯离线同轴配对，回包 `pairs[]` 含 `radialClearanceMm`、`diametralClearanceMm`、`insertionMm`、`holeBottomRemainMm`、`ribInterferenceMm`、`flatClearanceMm`、`interferenceRegions` 与 `status`（`clearance` / `interference` / `allowed_interference` / `coaxial_no_insertion`）。同一轴线上串多个孔时，`requireInsertion:true` 只保留有插入量的配合对，不把共线未插入孔算配对。
- **`reverse_compare`**：`{source, target, sourceComponent?, targetComponent?, sections?, features?, volumeTolPct?, bboxTolMm?, sectionTolMm?, sectionAreaTolPct?, featureTolMm?, featureTolPct?}`。`source`/`target` 可以是网格文件、JSON 清单（含 `volumeMm3`/`bboxMm` 或 `bboxMinMm`/`bboxMaxMm`）或带 `path` 的对象；网格-网格且未给 `sections` 时默认比 z 中位截面。输出 `passed`/`verdict`/`checks[]`/`failedChecks[]`，失败以 `passed:false` 返回不抛异常。用于“定稿重建后自动对比源 Body 和目标零件”的体积、bbox、关键截面、孔轴特征门禁。
- **`clearance_scan`**：`{path|paths|parts:[{name, path, component?}], allowedInterference:[{a,b,maxInterferenceMm,reason?}], motions:[{part, against?, axisPointMm, axis, startDeg, endDeg, stepDeg|steps}]}`。单 STL 多壳自动拆成多个 part；静态对输出 `status`（`clearance` / `contact` / `unexpected_interference` / `allowed_interference`）与 `minClearanceMm`/`penetrationApproxMm`；旋转扫掠输出每个角度最小间隙、首次碰撞角、碰撞对与 `collisionZones`，顶层 `needsFilletZones` 按网格聚出需要倒圆/倒角或调整折叠姿态的区域。**注意**：`point_in_mesh` 会过滤贴面边界点，共面接触判 `contact` 不算干涉；网格采样判定是近似碰撞，只作工程提示，最终仍需实机/切片复核。

### T60 平板支架示例参数（来源：源 STL 在 SW2025 重导入实测）

- 主体框架下位左右孔：`centerMm` y=53,z=4，x=64.8/84.8，Ø4.0，`rangeMm:[0,5]`。
- 滑动托板左右轴：Ø3.6，y=53,z=4，x=66.3/84.3，`rangeMm:[0,4]`，防脱筋 `maxDiameterMm:5.0`（对 Ø4 孔单边名义过盈 0.5 mm，待确认是设计过盈还是加圆角让位）。
- 主体框架中位左右孔：y=94,z=4，x=29.3/119.3，Ø5.0，`rangeMm:[0,6]`。
- 后支撑轴头：Ø4.6 被 z=0/z=4 两平面削平至 `flatHeightMm:4.0`，中心 x=176.6,z=2.0，装 Ø5 孔单边圆间隙 0.2 mm、削平面处 0.5 mm；先 `probe_fit` 核 `flats[]`，再填进 `fit_audit`。
- 典型顺序：`mesh_import`（看 `bodies`/`overlapPairs`）→ `body_isolate {action:"only", bodies:1}`（或直接 `probe_fit` 带 `bodyFilter`）→ `probe_fit {mode:"hole"/"shaft", ...}` 量孔径/轴径/削平 → 把实测填 `features` 跑 `fit_audit` → 重建后用 `reverse_compare` 做体积/bbox/截面/孔轴门禁 → 装配后 `clearance_scan` 查折叠扫掠与需要圆润避让的区域。

## reference_check 的通用规则

- **参考不是固定文件类型**：`references` 每项可以是路径字符串，或 `{path, id?, kind?, role?, component?, views?, checks?, options?}`；`kind` 默认按后缀自动识别，也可显式指定。
- **能自动算的才自动判定**：`stl` / `3mf` 等网格参考自动做投影轮廓（IoU、缺失/多余面积）、高度场与包围盒量化；参考 3MF 多组件自动选最佳。
- **不能自动算的诚实列入 `unverified`**：图片/截图 → `visual_review`（先渲染同视角再人工/视觉复核）；PDF/DXF/DWG/SVG 图纸 → `drawing_review`；文档 → `manual_requirement_mapping`；SLDPRT/STEP/IGES 等 CAD 原生 → `export_then_compare`（先导出 STL 或截图再回来对比）。缺失文件按项记 `fail`。
- **规则软配置，默认不阻断**：`policy.thresholds` 可给 `iouMin` / `heightP95MaxMm` / `bboxDeltaMaxMm`；不给阈值时每项 `status="info"` 只输出量化证据；给了阈值才判 `pass/fail`。`policy.blocking:true` 只写报告的 `blocking/blocked` 字段，工具仍返回完整报告，不代替执行者停手决定（执行者仍按建模规范条 10/11 判断）。
- **输出物**：默认写 `$SW_FORGE_WORK/ref_check/<时间戳>/reference_check.json` 与每个网格参考的 `ref_<id>_diff.png`；可用 `outDir` 指定目录，`writeReport:false` 只回 JSON 不落盘。

## 典型用法

1. 逆向/改模前：`sw_reference_check {target: 当前STL, references: [源3MF, 三视图.png, 图纸.pdf], options:{stepMm:0.4}}`，先看网格参考各视图 IoU 与差异图，再按 `unverified` 清单逐项人工/视觉复核。
2. 找细节：`sw_mesh_slice {path, component, axis:"z", values:[1, 2, 4], outPng:"..."}` 看多层轮廓/面积与源件差多少；只切一个任意平面、需要孔心/孔径/孔距或 SVG 时用 `sw_op measure {kind:"section", mesh, planePoint, planeNormal, includeSvg:true}`。
3. 快速对比两个版本：`sw_mesh_shape_compare {targetPath:"v2.stl", referencePath:"源.3mf", referenceComponent:"Medium", outPng:"..."}`。
4. 外来 CAD / Blender 文件做参考：`sw_cad_to_mesh {path:"参考.step", out:"参考.stl"}` 或 `sw_blender_convert {path:"参考.fbx", out:"参考.glb"}`，把结果加进 `references`；3MF 交付格式再走 `sw_mesh_convert`。
5. 建模收尾：把 `reference_check.json` / 差异图与 `verify_delivery`、`delivery_audit` 证据一起作为验收依据；`unverified` 项不得在报告里写成“已核验”。
6. 模板逆向/重建：`sw_op template_reverse {source:"C:\\Temp\\...模板.SLDPRTDOT", out:"C:\\Temp\\...重建.SLDPRT", mode:"rebuild", manifestOut:"C:\\Temp\\...manifest.json"}`。只要特征树/草图段/尺寸清单用 `mode:"extract"`；`overwrite:true` 才允许覆盖已存在的 `out`，源文件只读不改。
7. 外部 STEP/IGES 接续建模：`sw_import_step {path:"来件.step", out:"来件_可编辑.sldprt", expectSolids:1}`，导入后得到可编辑实体（可再用 `sw_forge_build`/`sw_feat_*` 修改）；只要网格参考走 `sw_cad_to_mesh`。
8. 3D 打印前网格处理：`sw_mesh_repair {path:"脏.stl", out:"clean.stl", fillHoles:16, targetFacets:20000}`；补洞上限、减面目标与修复前后报告都在回包中，减面未达到目标会如实写 `decimateTargetReached:false` 并告警，不静默替换目标。
9. 齿轮逆向先识别齿廓：`sw_mesh_tooth_profile {path:"gear.stl", component:0, axis:"z"}`（默认取齿宽中点，也可 `sliceZMm:11` / `zRatio:0.5`）取齿数、内外齿、齿顶/齿根/分度圆直径、模数、压力角候选与螺旋角，再用 `outPng` 切片图 / `measure kind=section` 核对。

## mesh_repair 口径

- **去重/退化**：按 `weldTolMm`（默认 `1e-5` mm）把重合顶点焊接成索引网格；删除顶点索引重复、零面积/共线退化面；`dedupe` 默认 `true` 再按无向顶点三元组去重复三角面（含反向重复面）。STL 原始顶点本来逐面重复，回包 `duplicateVertexRefsMerged` 是焊接回退的引用数，不是异常。
- **法线**：先按共享边把相邻面朝向统一（非流形/不可定向边冲突如实写 `orientationConflicts` 并告警）；每个闭合壳先按有向体积朝外；若有闭合壳嵌套在另一闭合壳内部（奇嵌套，即内腔），再把内腔壳翻成反向，使 `volumeMm3` 保持“外壳体积减内腔体积”，不会把内腔当实心加进去。
- **补洞**：`fillHoles` 是可补边界环的最大边数（整数，0=跳过，默认 0；不要传布尔值）。边界边分叉/不能闭环的链跳过并写 `warnings`；3 边洞直接补 1 面，n≥4 洞加 1 个中心点用 n 片扇形补，新增点/面数计入 `changes`。超过上限的洞不补、`holesSkipped` 计数。
- **减面**：`targetFacets`（别名 `targetSize`）是目标三角面数（0=不减面，最小 4）。只折叠流形内部边并做 link condition + 面法线不翻转检查，避免破面/翻面；可能达不到目标（可折叠边用尽）时回包 `decimateTargetReached:false`、实际面数与告警，不假报达标。减面会改变体积/包围盒，务必看 `before`/`after` 的 `volumeMm3`/`bbox`。
- **报告与回读**：`before`/`after` 均按 `mesh_geom.part_stats` 口径（facets/points/watertight/boundaryEdges/nonManifoldEdges/shells/genus/volumeMm3/surfaceAreaMm2/signedVolumeMm3/bbox）。写盘后自动回读校验面数与包围盒，返回 `receipt`（bytes/sha256）；回读不一致报 `EXPORT_VERIFY_FAILED`。多组件逐个修复并在 `components[]` 给出逐组件报告，`changes` 为合计。
- **边界**：`mesh_repair` 是离线网格文件修复，不修改 SolidWorks 实体/特征；要修 SW 原生实体用 `sw_forge_build`/特征编辑。法线修复和减面是离线三角网格几何操作，交付前仍建议在切片软件里目视复核。

## template_reverse 口径

- 模板只读：先复制到临时 `.SLDPRT` 打开提取，源文件字节/哈希不变；结束后恢复原来的活动文档（不改其未保存状态）。
- 回包与清单：`summary.featureCount/coreFeatureCount/sketchCount/dimensionCount/structureDigest` 与完整 `features[]`（每张草图的 `segments[]`、`dims[]`）都会落盘到 `manifestOut`（rebuild 默认 `<out>.manifest.json`），含源/重建两份清单与 `compare.checks[]`。
- 草图段口径（圆弧方向，2026-12-25 补）：`rotationDir` = `ISketchArc.GetRotationDir`（+1 逆时针 / -1 顺时针，草图局部 xy 系）；`mid_mm` = 按转向算的弧中点（过点，草图 mm）；`sweepDeg` = 带符号扫掠角（逆时针为正）；整圆带 `isCircle:true` / `fullCircle:true`、`sweepDeg=360`。半圆（≈180°）只靠 start/end/radius/length 有二义（两条候选弧弧长半径完全一样），优弧按弧长能判但半圆不能——重建一律按 `mid_mm` 定鼓向，别再按弧长猜。
- 重建方式：`IPartDoc.InsertPart2(source_copy, 1|512)`（导入实体 + 断链接），生成独立 `.SLDPRT`；随后删除临时源副本再重开目标件 `ForceRebuild3`，比较实体/曲面数、实体包围盒、体积、面积、总面数、总边数与结构摘要（草图段+尺寸）。`solidBoxMm` 只比实体体，不拿含草图的 `partBox` 比。
- **纯实体导入合并刚体（FloW 2026-12-31）**：只需实体几何、不想继承源特征树/断链派生时用 `InsertPart2(path, 1)`（`swInsertPartImportSolids`），生成的是 `Stock` 纯实体特征（无草图/基准面/`BrokenDerivedPartFolder`），保留原始弯曲/扭转几何；再 `combine add` 合并。不要用 `1|512` 去合并带 Bend 等不可重建特征的轴段：会生成断链派生文件夹、`ForceRebuild3` 失败并在保存时弹重建错误确认框；纯实体导入仍带外部引用，交付前按需做断外部依赖/重开验证。
- 限制：当前是**几何级派生重建**，保留原特征树（输出树比源件多 `BrokenDerivedPartFolder` 包裹项，故 `featureCount` +2，但 `coreFeatureCount` 与 `structureDigest` 一致）和全部草图尺寸；不是从零逐特征重画，也不保证把复杂曲面链改写成另一套独立参数化特征序列。目标格式只支持 `.SLDPRT`（SW2024 直接另存 `.SLDPRTDOT` 会被拒绝）。
- 已知实测：双钩船锚模板（7 草图 / 25 驱动尺寸 / 12 个实体+曲面特征 / 旋转1），重建件体积与面积差 0 mm³/mm²、实体包围盒差 0 mm、总面 21、总边 45，全部 checks 通过。

## 行星齿轮系运动副示例（T57）

适用：太阳轮 + 3 行星轮 + 内齿圈 + 行星架。先从 `premate` 干净基线搭静态几何（6 同心 + 5 重合，仅齿圈固定），再补运动副并驱动验证；不要从已保存的异常干涉态直接 `rebuild`/`float`/`fix` 修，相位会被改坏。

- **4 个 gear 足够，不要强求 6 个**：3 个太阳轮-行星轮外啮合（10:20，`reverse:false`）+ 1 个齿圈-行星轮1 内啮合（50:20，`reverse:false`）已能确定运动，正式总装共 17 配合（11 静态 + 4 gear + `LimitAngle1` 驱动 + `Distance1` 轴向定位）。再给行星轮2/3 补齿圈 gear 会形成冗余约束并触发 `DRIVE_REJECTED`；也不要给行星架加 `LimitAngle2`（±60° 或 120~240°）防支路，同样会被拒。
- **reverse 以实际驱动方向为准**：`gear` 的 `Reverse` 受两圆柱轴向影响，SW 会自动翻转；请求值与回读值不一致不能按“建错配合”删掉或判错，应看 `gear_check` 实测带符号转角/传动比与实际驱动方向是否一致（本轮齿圈-行星轮1 同向 -z 下 `reverse:false` 实测驱动正确）。`reverse` 不一致只记录 `reverseRequested/reverseNotes`，不硬删配合。
- **运动副保存用 `Save2(1)`**：稳定运动副总装不要走会先 `EditRebuild3` 的默认保存——会把 `LimitAngle1` 的 D1 从 0° 重解到支路（实测 75.8277°，行星架跳到 +240°），0° 干涉从 2 处/0.206 mm³ 恶化到 6 处/4.146 mm³。用受控免重建保存 `sw_forge_save {doc, rebuild:false}`（跳过 `EditRebuild3`，原地 `doc.Save2(1)` 静默保存；与 `precheck:true` 不兼容），或等价 COM 直调 `doc.Save2(1)`；保存后确认 `GetSaveFlag` 清除，再关闭重开核对 17 配合、相位与驱动正常。
- **干涉/gear_check 后关闭重开并 `rebind_doc:true`**：`interference`/`gear_check` 会污染同文档选择集与驱动状态，之后继续驱动/建配合容易 `DRIVE_REJECTED`/`SELECT_FAILED`。先关闭装配体（脏文档显式 `save:false` 丢弃中间态，或按上条免重建保存），再重开；重开后首个写 op 带 `rebind_doc:true` 重新绑定（如 `gear_check`/`drive_angle`/`save`），不要在同一文档里接着加配合。外部脚本回测无此参数会报 `SW_INSTANCE_MISMATCH`。
- **驱动验收口径**：太阳轮 +6/+12/+30/+60/+90/+180° → 行星架同向 +1/+2/+5/+10/+15/+30°（传动比恒 1/6），三个行星轮相对太阳轮 -0.25 倍、齿圈始终 0°、行星架 z=-6 mm 不漂移；回 0° 后相位恢复。0° 允许齿面圆弧/相位残差微小干涉（制造需留啮合间隙），不要写成零干涉。
- **最小顺序**：
  1. 静态：`sw_forge_assembly {doc, action:"mate", mate_type:"coincident"/"concentric", ...}` 搭 6 同心 + 5 重合并只 `fix` 齿圈；建 `LimitAngle1`（太阳轮 right ↔ 齿圈 right，-360~360，`angle_deg:0`）和 `Distance1`（行星架 z=5 ↔ 齿圈 z=22，`distance_mm:1.0`）。
  2. 运动副：`mate_type:"gear"`，a/b 各给圆柱面 `{face:{kind:"cylinder",...}}`；太阳轮对行星轮1/2/3 各建 1 个外啮合（`driver_teeth:10, driven_teeth:20, reverse:false`），齿圈对行星轮1 建 1 个内啮合（`driver_teeth:50, driven_teeth:20, reverse:false`）；到此为止，不补第 5/6 个。
  3. 验证：必要时先关闭重开；`sw_forge_assembly {doc, action:"gear_check", phase_mate:"LimitAngle1", gear_mate:"<实际齿轮配合名>", phases_deg:[0,6,12,30,60], rebind_doc:true}`（`gear_mate` 可先 `action:"list"` 从 `mates[]` 查，默认名 `齿轮配合N` 也可自动探测）；总传动比用 `action:"drive_angle"` 扫 `LimitAngle1` + `action:"list"` 读组件 `positionMm`/相位核对。保存用上条 `rebuild:false`。

## mesh_tooth_profile 口径

- **输入**：`path`（STL/3MF/OBJ/PLY/OFF/GLB/glTF；OBJ/PLY/OFF 默认 mm，可用 `unitScale`；GLB/glTF 可用 `glbUnit`）、`component`（多组件/多壳选件）、`axis`（默认 `z`）。截面位置三选一（互斥）：`sliceZMm`（沿轴坐标 mm）、`zRatio`（0~1 相对位置）、`value`（兼容旧名，别名 `z`）；都省略时取包围盒中点 50%。`profile` 默认 `auto`（同时扫外轮廓与孔轮廓取置信度最高），可强制 `external`/`internal`；`toothCountHint` 仅在提示齿自身有主导齿频和谐波能量时采用，否则回退频谱并告警；`moduleHint` 仅作对照告警，不改实测值。`minTeeth/maxTeeth` 默认 `3..300`，`minFitR2` 默认 `0.60`，`minHeightRatio/maxHeightRatio` 默认 `0.02..0.90`，`samples` 默认 4096（1024~16384）。
- **算法顺序**：`mesh_geom.section_mesh` 取齿宽中部垂直轴线截面闭合环 → 外轮廓/内齿圈对应孔轮廓各取面积最大前 3 条逐条分析 → 按轮廓质心做等角射线求交得极坐标 `r(θ)`（外齿取最外交点 `nanmax`，内齿取最近交点 `nanmin`）→ `r(θ)` 去均值做 rFFT，在齿数范围找最强齿频峰得 `N` 与角周期，并用 `k·N` 谐波能量占比算 `fitR2`/`peakPurity` → 按齿距分 N 扇区取每齿最大/最小半径的中位数作齿顶/齿根直径（外齿 tip=max、root=min；内齿相反）→ 取 `r(θ)` 中位数作分度圆半径（等价于齿厚角宽=齿槽角宽位置），`m=2·r_pitch/N` 并给最近标准模数候选 → 按 14.5°/20°/25° 三候选拟合渐开线 `ψ=π/(2N)±inv(α)∓inv(α_r)`，取残差最小候选作压力角并输出 `pressureAngleCandidates` 候选表 → 沿轴扫 8%~92% 11 层找与主截面同齿数/同节圆半径的连续齿段，段内 5 层 FFT 基频相位解缠，`helixAngleDeg=atan2(Δθ·r_pitch, Δz)`（沿 axis 正方向观察齿中心逆时针相位增大取正；直齿归 0；相位接近半齿距混叠时告警；轴向厚度为 0 或不可测时 `null` 不猜）。
- **输出（必填字段）**：`recognized`、`teethCount`、`tipDiameterMm`、`rootDiameterMm`、`pitchDiameterMm`、`moduleMm`、`pressureAngleDeg`、`helixAngleDeg`、`fitError`、`confidence`（0~1 数值）。另含兼容别名 `teeth`/`toothType`、`profile`、`sliceZMm`/`valueMm`/`zRatio`/`sliceSource`、`centerMm`、`tipRadiusMm/rootRadiusMm/pitchRadiusMm`、`toothHeightMm`、`moduleCandidatesMm`/`moduleStandardMm`、`circularPitchMm`、`pressureAngleCandidates`（各候选残差/样本数/状态）、`fitR2`/`heightRatio`/`peakPurity`/`fitErrorRelDepth`、`helixMeta`（齿段范围/相位切片/解缠角/符号约定/混叠标志）、`warnings`、`rejections`、`artifacts`、`loopId/loopKind/loopsScanned`。
- **非齿轮/非渐开线**：不抛错、不硬给结果，返回 `ok:true` 数据但 `recognized:false`，`teethCount/tipDiameterMm/rootDiameterMm/pitchDiameterMm/moduleMm/pressureAngleDeg/helixAngleDeg/fitError` 均为 `null`、`confidence:0.0`，带 `reason` 和逐环 `rejections`。径向起伏比过大/过小（圆柱、凸台）、谐波 R² 不足（非等距重复齿形）、渐开线残差占齿高 >20%（花键/摆线/低质量网格）均会被拒绝；残差占齿高 >3% 或第二候选残差 ≤1.30×最优时写 `warnings`，压力角仅供筛选参考。
- **参数与边界**：`toothCountHint`/`moduleHint`/`sliceZMm`/`zRatio`/`profile`/`outPng`/`samples`/`unitScale`/`glbUnit` 均已进 MCP schema（`additionalProperties:false`）。只处理轴对齐截面；不测变位系数、齿距累积误差、齿向修形/鼓形；螺旋角按上下多截面相位法测得，斜齿极短齿宽或强修形时可能给 `null`/告警；节圆/模数取 `r(θ)` 中位数而非标准全齿高硬套，非标变位齿形不要当设计真值。截面落在腹板/台阶/轴段时可能没有周期齿形，返回 `recognized:false`，换到齿段中部位置重试；齿数/直径/压力角最终应结合 `outPng` 切片图与 `measure kind=section` 复核。

## 口径限制

- 网格量化是三角网格投影形状、高度与包围盒证据，不是 CAD 拓扑、尺寸公差或配合间隙真值；高度场对比默认各自以包围盒沿视轴最低点为 0 对齐，只比较相对高度与形状。
- 投影对齐默认 `align:"bbox_center"`（仅平移不缩放），因此尺寸错误会保留在 `bbox.deltaSizeMm` 与 IoU 中，不会被缩放掩盖。
- `mesh_slice` 当前只支持轴对齐 X/Y/Z 平面（多值/多组件/多格式）；任意平面精细截面走 `measure kind=section`（共用 `mesh_geom.section_mesh` 内核）。复杂自交/共面重叠面片可能产生多余短段。
- 图片、图纸、文档、CAD 原生参考需另行复核；本工具不生成伪量化结论。
- **变更影响判据的未验证项（逆向/定稿重建时必查）**：`change_impact.from_rebuild_facts` 桥接 `final_rebuild` 的 facts 时有三条只有离线证据、无实机验证——①`concave` 采集口径（真件上孔面法向均值应 ≤−0.5、圆角/凸台 ≥+0.5，中间带须报“未知”并按孔计入）当前**没有生产来源**，圆角会被算成孔；②多向孔件必须按 `only_axis` 分组各调一次，否则侧孔会被当成假孔（不给 `only_axis` 时应看到“多个孔轴向”告警）；③`extract_facts` 默认 `max_faces=600`，高面数件可能被截断。遇到带孔、圆角或多面孔的件，先确认这三条有没有被触发，结论里写明是否已验证。