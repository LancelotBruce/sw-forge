# sw-forge-feature

SOLIDWORKS 特征包：选择层 + 圆角 / 倒角 / 抽壳 / 拔模 / 阵列 / 孔 / 螺纹 / 螺旋线 / 投影曲线 / 分割线 / 特征编辑。
需要 `sw-forge` 核心包提供 Python 桥通道。0.4.0 已真机 SW2024 验收，标准孔与实体螺纹 2026-12-11 补入，投影曲线与分割线 2026-12-13 补入（并入 0.1.5，待用户验收）。

## 工具（全部可用；数量以根目录 `contract.json` 为准）

| 工具 | 作用 | 状态 |
|---|---|---|
| `sw_feat_probe` | **只读空间点探针**：按 `point_mm` 查所在/最近的面、边、顶点，返回最近点、距离、面类型/法向/面积/圆柱轴与直径、边类型/长度/圆心、所属特征与最近候选；`kind`（auto/face/edge/vertex）+ `tolerance_mm`（默认 0.5）；不改选择集和模型 | ✅ 离线伪 COM 回归通过（待实机复核） |
| `sw_feat_list_edges` | **只读全量边/面枚举**：`kind=edges`（默认）/`faces`/`both`，返回全部边的长度/曲线类型/半径直径/圆心/起终点/中点/直线方向/所属特征，面返回类型/法向/面积/中心/包围盒/曲面几何/所属特征；支持 `body_index`、`limit`；不改选择集和模型 | ✅ P5 离线伪 COM 回归通过（待实机复核） |
| `sw_feat_pick` | 选面（point_mm / normal）或选边（origin_mm + direction_mm 射线）；**2026-12-25 T31**：点选面按“点落在面内/到面最近距离 ≤ `tolerance_mm`（默认 0.5）”判定，`point_mm` 不再只比面中心距离；未命中报最近候选，成功回包带 `distance_mm`/`closest_point_mm`/`candidates` | ✅ 已验证（T31 待实机复核） |
| `sw_feat_fillet` | 圆角（radius_mm），Options=2（SW2024 实测必填） | ✅ 已验证 |
| `sw_feat_chamfer` | 倒角（width_mm × angle_deg），ChamferType=1（SW2024 实测必填） | ✅ 已验证 |
| `sw_feat_shell` | 抽壳（thickness_mm × outward），IModelDoc2.InsertFeatureShell | ✅ 已验证 |
| `sw_feat_draft` | 拔模（angle_deg × neutral × faces），InsertMultiFaceDraft 双 mark 选择 | ✅ 已验证 |
| `sw_feat_pattern` | 线性 / 圆周阵列（方向/轴自动推导，`feature` 指定母特征） | ✅ 已验证 |
| `sw_feat_hole_simple` | 在 front 平面打简单圆孔（草图圆 + 切除，非标准件特征；异型孔用 `sw_feat_hole_wizard`） | ✅ 已验证 |
| `sw_feat_hole_std` | 参数化标准孔：GB/T 70.1 柱形沉孔 `counterbore` / GB/T 70.3 锥形沉孔 `countersink`（默认 90°，`cs_angle_deg`/`cs_dia_mm`/`cs_depth_mm`）/ 光通孔 `through`，M3–M12，`fit` 三档，`positions` 多点批处理；默认 `autoDimension=true` 给孔草图补直径驱动尺寸，工程图可直接导入 Ø | ✅ 已验证（G13/G14/G19） |
| `sw_feat_hole_table` | 查内置孔规格表（纯数据） | ✅ |
| `sw_feat_thread` | 实体内外螺纹：`external` 自带毛坯切牙槽 / `internal` 打底孔再切，`fit_clearance_mm` 默认 0.15 | ✅ 已验证（G15/G16） |
| `sw_feat_thread_table` | 查内置实体螺纹表（GB/T 197，纯数据） | ✅ |
| `sw_feat_helix` | 螺旋线/涡状线（曲线件）：`diameter_mm`+`plane` 自动画圆，或给 `sketch`；高/螺距/圈数按 `height_type` 取两个；回包 `startPointMm` 可直接喂 `sw_forge_ref_plane` 取垂直轮廓面 | ✅ op 级已验证（包围盒 Z 向吻合；起点回读 (10,0,0)） |
| `sw_feat_edit_feature` | 统一编辑已有特征（按类型分派）：圆角 radius / 倒角 width / 拉伸切除 depth / 抽壳 thickness（mm，接受 *_mm 别名）、旋转 angle/angle_deg（度，(0,360]）、拔模 angle/angle_deg（度，(0,90)，仅改拔模角，方向/中性面需重建）、圆顶 height/height_mm（mm，仅改圆顶高度，反向/椭圆/目标面需重建）、钣金基体法兰 SMBaseFlange `thickness`/`thickness_mm`（mm，仅 scope=current，走 `IBaseFlangeFeatureData`+`ModifyDefinition`）、旋转曲面 RevolvRefSurf `angle`/`angle_deg`（度，(0,360]，仅 scope=current，走 `ISurfRevolveFeatureData`+`ModifyDefinition`）、螺旋线 height/pitch（mm）与 revolutions（圈，涡状线无高度、只改 pitch/revolutions，仅 scope=current）、线性阵列 count/instances（整数≥2）与 spacing_mm/spacing（mm）、圆周阵列 count/instances（整数≥2）与 total_angle_deg/angle_deg/angle（度，(0,360]）、异型孔向导 size（规格 ChangeStandard）/diameter(_mm)/depth(_mm)/thread_depth(_mm)/counterbore_diameter(_mm)/counterbore_depth(_mm)/countersink_diameter(_mm)/countersink_angle(_deg)（仅 scope=current，走 `IWizardHoleFeatureData2`+`ModifyDefinition`）、scope、dry_run；写后回读+重建校验，失败自动恢复 | ✅ 已验证 |
| `sw_feat_project_curve` | 投影曲线：两草图求交（`sketch` + `sketch2`）或草图投到面（`sketch` + `face_point_mm`）；特征类型 `RefCurve` | ✅ 草图求交已实测（曲线1，RefCurve） |
| `sw_feat_split_line` | 分割线（投影型）：`sketch`（Mark 4）+ `faces`（Mark 1），把草图轮廓投到面上切面 | ✅ 已验证（箱体顶面 6→7 面，体积不变） |
| `sw_feat_flex` | Flex 弯曲 / 扭曲 / 锥削 / 伸展（`type` bend/twist/taper/stretch，`angle_deg`，`bend_axis`/`twist_axis`/`pivot_mm`/`left_trim_mm`/`right_trim_mm`）；缺省 trim 取 `GetExtremePoint(±tan)` 的精确极值；建成后的 `Bending` 无 `GetDefinition`/专用数据对象，`D1/D2` 不驱动几何，`feat_edit` 返回 `EDIT_NOT_SUPPORTED` + 删除后用本工具重建指引 | ✅ 已验证（twist 180° → bend 360° 复刻莫比乌斯模板：V 405453.66，bbox 363.12×80.85×383.03） |
| `sw_feat_move_body` | 零件级移动/复制实体（SW「移动/复制实体」`MoveCopyBody`）：`body_indices`（1 起，省略=全部实体）、`action=move/copy`、`copies`（1–100）、`translate_mm` 与 `angle_deg`+`axis`（默认 Z 轴）+`pivot_mm`（省略=所选实体包围盒中心）二选一；任意轴旋转内部按 SW2024 实测映射（RotAngleX/Y/Z 实为绕 Z/Y/X，合成 Rx·Ry·Rz）分解；SW 单特征不能同时平移+旋转，需分两次调用；`feat_edit` 对 `MoveCopyBody` 返回删除重建指引 | ✅ 已验证（1→3 实体、平移/旋转/任意轴旋转/复制均实机核对） |

## 使用顺序

1. `sw_feat_pick` 选中面或边
2. 调用对应的特征工具（fillet/chamfer/shell/pattern/hole）
3. `sw_forge_mass_properties` 核对体积与特征树

投影类工具不需要先 pick，按名字/坐标直接给参：

- 3D 曲线（扫掠路径）：`sw_feat_project_curve` + `sketch` + `sketch2`
- 曲面分区域：`sw_feat_split_line` + `sketch` + `faces:[{point_mm, normal}]`

## 约束与已知限制

- 圆角 / 倒角 / 抽壳 / 阵列 / 孔 全依赖 "先选中再调用"：不先 pick，这些工具都会失败。
- `sw_feat_pattern` 可选 `feature` 参数指定种子特征；线性方向取实体 +x 向直边，圆周轴取圆柱面自动建的基准轴；这两个参数当前被忽略，保留只为兼容。
- `sw_feat_hole_simple` 0.4.0 先只在 front 平面（z=0）上建草图 + 切除；实体面草图留到 0.4.1。
- **`sw_feat_edit_feature` 统一入口**：对外只保留一个编辑工具/op/MCP 枚举，内部按 `GetTypeName2` 分派到 `_EDIT_STRATEGIES`；已接入圆角/倒角/拉伸切除/抽壳的标量尺寸，旋转（`Revolution`，`angle`/`angle_deg`，度，D1）、拔模（`Draft`，`angle`/`angle_deg`，度，(0,90)，D1；仅角度，方向/中性面/拔模面需重建）、圆顶（`Dome`，`height`/`height_mm`，mm，D1；仅高度，反向/椭圆/目标面需重建）、螺旋线/涡状线（`Helix`，`height`/`pitch`/`revolutions`，走 `IHelixFeatureData` + `ModifyDefinition`，涡状线无高度，仅 scope=current，单改派生量切定义方式并保留一个既有量）、线性阵列（`LPattern`，`count`/`instances` 写 D1，`spacing_mm`/`spacing` 写 D3，mm）、圆周阵列（`CirPattern`，`count`/`instances` 写 D1，`total_angle_deg`/`angle_deg`/`angle` 写 D3，度，(0,360]；等分模式下为总角度；方向/轴/翻转/等分/几何图案需重建）和异型孔向导（`HoleWzd`，`IWizardHoleFeatureData2` + `ModifyDefinition`，支持 `size`/`diameter`/`depth`/`thread_depth`/`counterbore_*`/`countersink_*`，仅 scope=current；规格变更走 `ChangeStandard`，特征可能被 SW 重命名，回包带 `featureAfter` 与改名提示；SW 可能限制 `thread_depth` 可写上限，回读不一致会回滚报 `EDIT_FAILED`）、扫描/扫描切除（`Sweep`/`SweepCut`，`ISweepFeatureData` + `ModifyDefinition`，支持 `diameter`/`diameter_mm`（仅 `CircularProfile=True` 的圆形轮廓；草图轮廓拒绝）与 `twist_angle`/`twist_angle_deg`（度；非 0 切 `TwistControlType=8`，归 0 清回 0），仅 scope=current）、钣金基体法兰（`SMBaseFlange`，`IBaseFlangeFeatureData` + `ModifyDefinition`，支持 `thickness`/`thickness_mm`，mm，仅 scope=current；只支持基体法兰特征本身，外层 `SheetMetal` 文件夹特征会拒绝）和旋转曲面（`RevolvRefSurf`，`ISurfRevolveFeatureData` + `ModifyDefinition`，支持 `angle`/`angle_deg`，度，(0,360]，仅 scope=current；用曲面体包围盒/面数/面积签名判断 `geometryChanged`，体积可不变）。普通特征走 `IDimension.SetSystemValue3` + `EditRebuild3` + 回读校验（不再走不生效的 FeatureData 直接赋值），螺旋线与异型孔走 `ModifyDefinition` + 回读；失败自动恢复旧值。回包带 `geometryChanged`，普通特征按体积/包围盒/质心，螺旋线另计参数是否变化；基体法兰/旋转曲面另带 `definitionBefore`/`definitionAfter`/`definitionChanged`，旋转曲面附 `geometrySignatureBefore/After`；未变时带 `warning`（如双向切除 D1 朝外，仅改螺纹深度不改变实体孔形时 `definitionChanged:true`）。其余特征类型（其他曲面/钣金等）已在代码登记但暂未接入，会返回 `EDIT_NOT_SUPPORTED`；需要直接改原始尺寸可用 `sw_param_set`。放样（本机实测类型 `Blend`，F4）与弯曲（本机实测类型 `Bending`，F7）走 `rebuild:True` 的显式删除重建指引：`ILoftFeatureData` 的截面/引导/中心线为对象数组，`Merge/AdvancedSmoothing/StartTangentLength/StartConstraintDraftAngle` 等标量字段对简单放样可写回读但几何/体积不变，无独立主控标量尺寸；`Bending` 的 `GetDefinition`/`GetSpecificFeature2`/`GetChildren` 均为空，无 `IFlexFeatureData`，`D1@弯曲N`/`D2@弯曲N` 可写回读但包围盒/体积不变，变形参数需删除后用 `feat_flex` 重建。
- 单位一律 mm / 度。
- **投影曲线会占用草图**：同一张草图只能投影一次，第二次再传会报 `SELECT_FAILED`（树里仍看得见，容易误判没建上）；要新建草图。
- **分割线的目标面只能按点选**：`face.Select2(True, 1)` 在箱体顶面返回 False，工具内部会自动退回 `Extension.SelectByRay(..., mark=1)`，所以 `point_mm` 必须真落在目标面上，可带 `normal` 提高命中率。
- 投影曲线的特征类型是 `RefCurve`（不是 `ProjectedCurve`），分割线是 `PLine`，按类型判断是否成功要用这两个值。
