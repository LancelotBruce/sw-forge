# 逆向分析与通用参考核验（离线工具）

适用：拿到实物/3MF/STL/OBJ/PLY/OFF/GLB/glTF/三视图/工程图/截图等参考，需要先量化核对再建模或收尾验收。全部离线运行，不需要 SolidWorks 打开文件。

## 工具一览

| 工具 / op | 用途 |
|---|---|
| `sw_mesh_components` / `mesh_components` | 拆 STL / 3MF（含 Bambu/Orca production 扩展的多 `.model` 与矩阵变换，读取 `model_settings.config` 对象名）以及 OBJ / PLY / OFF / GLB / glTF 组件并统计：三角面、顶点、包围盒、尺寸、面积、体积、水密。多组件用 `component` 按索引或名称片段选件。 |
| `sw_mesh_slice` / `mesh_slice` | 轴对齐 X/Y/Z 平面切片：`axis` + `values:[mm...]`，返回闭合轮廓环、环数、面积、周长、UV 包围盒；`outPng` 输出轮廓拼图。用于量零件某层截面（如板厚、孔洞位置、槽形）。 |
| `sw_mesh_views` / `mesh_views` | 三视图（`top` / `front` / `right`）轮廓栅格出图到 PNG，返回各视图面积与范围；用于人工/视觉模型对照。不是带光照材质渲染。 |
| `sw_mesh_shape_compare` / `mesh_shape_compare` | 目标网格 vs 参考网格：三视图轮廓 IoU、缺失/多余面积、高度场差值（平均/P95/最大/超 `heightTolMm` 面积）、包围盒三轴尺寸差；`outPng` 输出每视图三联差异图（红=参考有目标缺，蓝=目标多出，绿=重合）。参考是多组件 3MF 时自动逐组件打分选最佳；可指定 `referenceComponent`。 |
| `sw_mesh_convert` / `mesh_convert` | 离线多格式转换：STL / 3MF / OBJ / PLY / OFF / GLB / glTF → `.stl`（合并网格）或 `.3mf`（保留对象名/多组件，mm）。写后自动回读校验面数与包围盒，返回 `receipt`（bytes / sha256）和 `readback`；目标已存在默认拒绝，需 `overwrite:true`。 |
| `sw_cad_to_mesh` / `cad_to_mesh` | SolidWorks 外来 CAD 中转：STEP / STP / IGS / IGES → `.stl`（mm）。走 `GetImportFileData + LoadFile4` 导入临时零件（OpenDoc6 对外来 CAD 返回 2097152），导出后立即关闭不改源文件；STL 写后离线回读校验面数/包围盒并返回回执。STEP 已实机验证，IGES 同路径待样本。 |
| `sw_blender_convert` / `blender_convert` | 可选 Blender 适配器：`BLEND / FBX / DAE / USD / USDZ / GLB / glTF / OBJ / PLY / STL` 与 `.blend/.fbx/.glb/.gltf/.obj/.ply/.stl` 互转。用本机 Blender 后台执行（`SW_FORGE_BLENDER` / `BLENDER_EXE` 可指定可执行文件），可选 `unitScale` 导出前整体缩放；输出为 STL/OBJ/PLY/GLB/glTF 时自动离线回读校验；未安装 Blender 报 `BLENDER_NOT_FOUND`。 |
| `sw_reference_check` / `reference_check` | 通用参考核验：`target`（任意已支持网格）+ `references` 任意参考集合，按后缀识别 `mesh / image / drawing / document / cad`。 |

## 格式与单位口径

- **离线直接读取**：STL / 3MF / OBJ / PLY（ASCII、binary LE/BE）/ OFF / GLB / glTF 2.0（静态三角网格）。`ref_analysis.load_mesh_components` 会自动识别这些格式，供 `mesh_*` 与 `reference_check` 直接使用。
- **单位**：STL/3MF 按文件单位换算 mm；glTF 规范默认米→mm（×1000），可用 `glbUnit` 或 `unitScale` 覆盖；OBJ/PLY/OFF 无统一单位，默认按 mm，可用 `unitScale` 覆盖。GLB/glTF 不自动旋转 Y-up/Z-up，材质/动画/蒙皮/非三角图元忽略（非三角给 warning，Draco/meshopt 压缩扩展明确拒绝并提示外部转换）。
- **不上离线硬解的格式（明确路由）**：STEP/STP/IGS/IGES → `cad_to_mesh` 经 SolidWorks 导入并导出 STL；SLDPRT/SLDASM/Parasolid/X_T/SAT 等其余 CAD 实体 → SolidWorks 原生打开并导出 STL/3MF 后再回到 `mesh_convert` / `reference_check`。BLEND/FBX/DAE/USD/USDZ 等重格式 → `blender_convert` 经 Blender 转 OBJ/GLB/STL，或直接经 Blender 导出需要的格式；PDF/DXF/DWG/SVG/图片 → 保持图纸/图像参考登记。

## reference_check 的通用规则

- **参考不是固定文件类型**：`references` 每项可以是路径字符串，或 `{path, id?, kind?, role?, component?, views?, checks?, options?}`；`kind` 默认按后缀自动识别，也可显式指定。
- **能自动算的才自动判定**：`stl` / `3mf` 等网格参考自动做投影轮廓（IoU、缺失/多余面积）、高度场与包围盒量化；参考 3MF 多组件自动选最佳。
- **不能自动算的诚实列入 `unverified`**：图片/截图 → `visual_review`（先渲染同视角再人工/视觉复核）；PDF/DXF/DWG/SVG 图纸 → `drawing_review`；文档 → `manual_requirement_mapping`；SLDPRT/STEP/IGES 等 CAD 原生 → `export_then_compare`（先导出 STL 或截图再回来对比）。缺失文件按项记 `fail`。
- **规则软配置，默认不阻断**：`policy.thresholds` 可给 `iouMin` / `heightP95MaxMm` / `bboxDeltaMaxMm`；不给阈值时每项 `status="info"` 只输出量化证据；给了阈值才判 `pass/fail`。`policy.blocking:true` 只写报告的 `blocking/blocked` 字段，工具仍返回完整报告，不代替执行者停手决定（执行者仍按建模规范条 10/11 判断）。
- **输出物**：默认写 `$SW_FORGE_WORK/ref_check/<时间戳>/reference_check.json` 与每个网格参考的 `ref_<id>_diff.png`；可用 `outDir` 指定目录，`writeReport:false` 只回 JSON 不落盘。

## 典型用法

1. 逆向/改模前：`sw_reference_check {target: 当前STL, references: [源3MF, 三视图.png, 图纸.pdf], options:{stepMm:0.4}}`，先看网格参考各视图 IoU 与差异图，再按 `unverified` 清单逐项人工/视觉复核。
2. 找细节：`sw_mesh_slice {path, component, axis:"z", values:[1, 2, 4], outPng:"..."}` 看某层轮廓/面积与源件差多少。
3. 快速对比两个版本：`sw_mesh_shape_compare {targetPath:"v2.stl", referencePath:"源.3mf", referenceComponent:"Medium", outPng:"..."}`。
4. 外来 CAD / Blender 文件做参考：`sw_cad_to_mesh {path:"参考.step", out:"参考.stl"}` 或 `sw_blender_convert {path:"参考.fbx", out:"参考.glb"}`，把结果加进 `references`；3MF 交付格式再走 `sw_mesh_convert`。
5. 建模收尾：把 `reference_check.json` / 差异图与 `verify_delivery`、`delivery_audit` 证据一起作为验收依据；`unverified` 项不得在报告里写成“已核验”。

## 口径限制

- 网格量化是三角网格投影形状、高度与包围盒证据，不是 CAD 拓扑、尺寸公差或配合间隙真值；高度场对比默认各自以包围盒沿视轴最低点为 0 对齐，只比较相对高度与形状。
- 投影对齐默认 `align:"bbox_center"`（仅平移不缩放），因此尺寸错误会保留在 `bbox.deltaSizeMm` 与 IoU 中，不会被缩放掩盖。
- 切片当前只支持轴对齐 X/Y/Z 平面；复杂自交/共面重叠面片可能产生多余短段。
- 图片、图纸、文档、CAD 原生参考需另行复核；本工具不生成伪量化结论。