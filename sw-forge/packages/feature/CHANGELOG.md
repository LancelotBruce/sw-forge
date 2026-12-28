# sw-forge-feature CHANGELOG

> **版本口径（2026-12-20 核对）**：本包随五包统一 **`0.2.3`**（`packages/feature/package.json` 与根 workspace、`forge_server.VERSION` 同步）；此前的 `0.2.2` / `0.1.5` 口径与 `0.4.0` / `0.2.0` 过程号只作历史。以下 `[未发布]` 段已全部归并入 `0.2.2` / `0.2.3`。

## [未发布] 2026-12-28（P10：feat_delete 支持按实体名/编号删除实体）
- `ops_feature.py` 的 `feat_delete` 新增实体删除模式：`body_indices`（1 基编号）与 `bodies`/`body_names`/`body`（实体 `Name` 精确匹配；`bodies`/`body` 兼容编号）；与特征 `names` 二选一，混用报 `BAD_REQUEST`。走参考项目验证过的 `IBody2.Select2`/`Select` 选择 + `FeatureManager.InsertDeleteBody2(False)` 建 DeleteBody 特征，提交后清选择并重建；回读实体数必须等于操作前减选中数（否则 `DELETE_BODY_FAILED`），全选拒绝 `ALL_BODIES_SELECTED`，全缺失报 `NOT_FOUND`；支持 `dry_run`，回 `removedBodies`/`missingBodies`/`bodyCountBefore|After`/`bodyNamesAfter`/`feature`/`featureCountBefore|After`/体积前后。
- 删除实体纯解析与 fake COM 回归并入 `scripts/regression_p10_delivery_cleanup.py`（选择解析/混用/越界/全选拒绝/部分缺失/dryRun/实际删除与回读）；`contract.py --check` OK（103 工具 / 143 op 不变，`feat_delete` 仍为 opOnly）。**实机验收：未验收**（`InsertDeleteBody2` 删除实体路径待 SW 窗口空档验证）。

## [未发布] 2026-12-28（feat_fillet / feat_chamfer 选边防误命中：长度/曲线类型/邻面筛选写前阻断）
- 现场：壳体_v2 的 y=100 射线误命中长 65mm 相贯线（期望约 10mm 边），旧写前预检只查漏选/重复，仍生成 +742 mm³ 的错误圆角。
- `_edge_pick_info` 命中边回执补 `curve_type`（line/circle/other）、圆/弧 `radius_mm`/`diameter_mm`/`center_mm` 与直边 `direction_mm`，`feat_pick` / 失败诊断看到的命中边信息更全，便于调用方核对是否打偏。
- `feat_fillet` / `feat_chamfer` 的 `edges[]` 每项新增可选筛选：`min_len_mm` / `max_len_mm`（容差 0.05mm）、`expect_curve_type`（字符串或列表）、`forbid_adjacent_surface_types`（如 `["torus"]`）。`_preflight_edge_ray_selection` 在调用 `FeatureFillet3`/`InsertFeatureChamfer` 之前校验，命中边不符合抛 `EDGE_SELECTION_UNEXPECTED`（零改动、清选择集，`data.expectationFailures[]` 带射线号、命中边长度/类型/方向/邻面与具体不符合项）；非法筛选参数写前 `BAD_REQUEST` 并清选择集。
- 离线回归：`scripts/regression_fillet_edge_preflight.py` 扩到 11 项（长度超限阻断且零特征、长度/类型匹配放行、torus 邻面禁选、line/circle 类型不符、倒角共用与坏参清理）ALL PASS；`regression_fillet_ray_tolerance.py` PASS；未改工具/op 数量。**实机验收：通过（2026-12-28，SW2025 SP5.0，100×20×100 方块，测试件关后丢弃）**——对 20mm 竖直棱：`min_len_mm=30` 在建特征前被 `EDGE_SELECTION_UNEXPECTED` 阻断、不生成错误圆角；同一条射线改 `min_len_mm=15/max_len_mm=25/expect_curve_type="line"` 放行并生成 R4 圆角。

## [未发布] 2026-12-28（hole_wizard 面法向别名兼容 + 面上草图平面过滤）

- 根因：壳体_v2 打孔连续 4 次 `WIZARD_VERIFY_FAILED / COM_ERROR：草图没开始（面可能没选中）`，调用方把 `face_normal` 写成 `face_normal_mm`，旧代码只读 `face_normal` 且静默忽略多余键，法向变空后按点找面可能选中非平面/错误面，`InsertSketch` 不进入草图但错误含糊。
- `ops_hole_wizard._resolve_face_normal` 新增 `face_normal_mm` 兼容别名（同时给且不一致报 `BAD_REQUEST`），使用别名时 `notes` 提示改用标准 `face_normal`；`hole_wizard` 写入前先校验法向三元组。
- `sw_core._sketch_face_core` 复用 `_face_planarity`（GetSurface/IsPlane/Identity 兼容写法）过滤非平面面；匹配到的全是非平面时直接 `NO_FACE：...都不是平面...请检查 face_point_mm / face_normal`。`sw_sketch.sketch_on_face` 在 `InsertSketch` 后核 `ActiveSketch`，失败时给出选中面中心与可能原因。
- 新增离线回归 `scripts/regression_hole_wizard_face.py`（别名/冲突/平面过滤/仅非平面报错）PASS；`regression_build_preflight_rollback.py` PASS、`contract.py --check` OK。同步 `docs/skills/sw-forge/references/feature-edit.md`；未改工具/op 数量。**实机验收：通过（2026-12-28，SW2025 SP5.0）**——旧别名 `face_normal_mm` 被接受并在 `notes` 提示改用标准 `face_normal`；标准 `face_normal` 在 20mm 方块上打 M4 通孔走 `toolbox-wizard`，实测体积 -318.086mm³、解析 318.086mm³、ratio=1.0。

## [未发布] 2026-12-27（T47：`feat_pattern` 圆周阵列支持未合并独立实体按实体阵列，`ecf2fcc`）

- 根因：3D18-H04 的第一只眼环为偏移面上单独拉伸、未合并的独立实体；旧圆周分支按母特征 `mark=4` 调 `FeatureCircularPattern4`，SW 建出 `CirPattern` 但 `Axis=None`/`PatternBodyArray=None`、体积 ΔV=0（0 实例空阵列），`geometry_pattern=true` 直接返回空（3 次共 139 ms）。正确口径为按实体阵列：参考轴 `mark=1` + 母实体 `mark=256`。
- 新增 `_unmerged_bodies_for_feature(doc, seed_name)`：遍历 `GetBodies2(0,False)`，用 `IBody2.GetFeatures()` 判断实体参与的建模特征只有 `seed_name`（及草图），避免把合并凸台所在基体整体阵列。
- `feat_pattern` 圆周分支新增 `body_pattern`（默认 `"auto"`；`true`/`false` 可强制）：auto 仅在找到独立母实体时走实体阵列，合并凸台/切除/圆角仍走特征阵列；`body_pattern=true` 找不到独立实体报 `PATTERN_BODY_NOT_FOUND`；`_sel_bodies_and_axis()` 先 `SelectByID2(axis,"AXIS",...,False,1)` 再按实体名 `SelectByID2(bodyName,"SOLIDBODY",...,True,256)`；回包新增 `bodyPattern`/`bodySeeds`，message 标注“按实体阵列/按特征阵列”。
- 验证：最小复现件 4×360° 眼环成功（体积 37573.448→63585.835，delta 26012.387 mm³，实体 5）；D 运行副本 `golden-regression.ps1` 6 步全 PASS；正式件 `3D18-H04_v2` 眼环/ V 腹板/对角梁三组 `阵列(圆周)1/2/3` 全部 `bodyPattern:true` 一次成功，终态单实体 128 面、19 建模特征、体积 85873.260 mm³，`verify_delivery(reopen:true)` pass。同步 `docs/skills/sw-forge/references/feature-edit.md`；未改工具/op 数量。

## [未发布] 2026-12-26（T24：feat_fillet / feat_chamfer 选边写前预检与切向边诊断）

对照工具缺口清单：`solidworks-automation-skill` 的 `solidworks_fillet` / `solidworks_chamfer` 采用 B-Rep 几何筛选 + `dry_run` 预览 + 空选择不创建特征，避免静默继续；但其 `references/edge-selection.md` 也明确“曲面间相切边（例如已有圆角产生的切边）会被当普通边返回，连续倒圆角可能选中前一组切边”，未自动解决多射线重复命中/切向边误选。按本地现场补齐：

- `feat_fillet` / `feat_chamfer` 的 `edges[]` 在调用特征 API 前做写前预检：核对每条射线均有新增边且选择集边数不少于射线数。重复命中同一边/漏选不再生成半成功特征，直接 `EDGE_SELECTION_INCOMPLETE`（零改动、清选择集，错误 `data` 带 `edgeSelections`/`candidates`/`raysWithoutNewEdge`）；保留单条射线显式大容差选中多条边（`selected > rays`）的旧行为与 warning。
- 命中边信息新增 `adjacentSurfaceTypes`（两侧面类型）与 `suspectedFilletTangentEdge`（邻接 `torus` 圆角面时标记疑似切向边）；`FeatureFillet3` / `InsertFeatureChamfer` 返回空时错误附命中边中点/长度/邻面、疑似切向边与改用 `feat_pick` 斜向选边提示，清空选择集，`data` 回传 `edgeSelections`/`suspectedTangentEdges`/`featureCountBefore`/`featureCountAfter`。
- 新增离线回归 `scripts/regression_fillet_edge_preflight.py`（6 例 PASS：同边重复阻断、双射线成功、漏选候选提示、倒角同预检、torus 切向边失败诊断、前后特征数）；`scripts/regression_fillet_ray_tolerance.py` PASS；`scripts/contract.py --check` OK。未改参数/契约/版本；实机复核待 SW 空闲。
- 2026-12-26 圆盘提手座_v2 实机复核补充：`FeatureFillet3` 成功后 SW 选择集可能被消费到只剩 1 个对象，旧回包再次读取 `_selected_edge_count` 会把 2 条成功圆角误报成 `edgesSelected=1` + “2 个射线点最终只选中 1 条边” warning。`feat_fillet` / `feat_chamfer` 回包改为沿用写前 `_preflight_edge_ray_selection` 的选中边数，不在建特征后重读选择集；`regression_fillet_edge_preflight.py` 新增“成功后选择集被消费为 1，仍回 edgesSelected=2 且无 warning”用例（7 例 PASS）。

## [未发布] 2026-12-26（feat_fillet 射线容差不再继承圆角半径 + 命中/候选回执）

- `feat_fillet` 多边模式每条射线的选边容差默认 `0.3mm`，优先读 `edges[i].ray_radius_mm`/`tolerance_mm`（旧字段 `radius_mm` 按射线容差解释），其次顶层显式 `ray_radius_mm`/`tolerance_mm`；**顶层 `radius_mm`（成品圆角半径）不再作为回退容差**（2026-12-26 圆盘提手座_v1 实测 R16 圆角因回退到 radius_mm 把 4mm 外的棱边一起抓进来）。
- `feat_fillet` / `feat_chamfer` / `feat_pick` 多边回执新增 `edgeSelections[]`：每条射线 `rayRadiusMm`、命中边（`mid_mm`/`len_mm`，端点读不到用 `hit_mm` 最近点兜底）与 `candidates[]`（`edgeIndex`/`hit_mm`/`len_mm`/`originDistMm`/`withinRay`）；全未命中 `NO_EDGE` 附带每条射线最近候选提示。`feat_chamfer`/`feat_pick` 统一支持 `ray_radius_mm`/`tolerance_mm`（倒角/选边的旧顶层 `radius_mm` 仍按射线容差别名保留）；非法容差（≤0/非数字）在调用 COM 前 `BAD_REQUEST`。
- JS schema `sw_feat_pick`/`sw_feat_fillet`/`sw_feat_chamfer` 同步新参数与回执展示；同步 `docs/skills/sw-forge/references/feature-edit.md`。
- 离线伪 COM 回归 `scripts/regression_fillet_ray_tolerance.py` PASS（默认 0.3 不继承 16、4mm 外边不误抓、逐条/顶层覆盖、非法容差零 COM、未命中候选提示、倒角同步）。实机验收：未验收（待空闲在圆盘提手座 / 临时件复验）。

## [未发布] 2026-12-26（P5：新增全量边/面枚举 `list_edges` / `sw_feat_list_edges`）

- 新增只读 op `list_edges`（`packages/feature/py/ops_feature.py`）与 JS 工具 `sw_feat_list_edges`（`packages/feature/lib/tools/feature.js`）：全量枚举模型边线（`kind=edges`，默认）/面（`faces`）/两者（`both`，也认 `include_faces`/`faces` 布尔别名）；边复用现有 `_enrich_edge_info` 返回长度、曲线类型、圆/弧半径直径、圆心、起终点/中点、直线方向、所属特征；面复用 `_enrich_face_info` 返回类型、法向、面积、中心/包围盒、曲面几何、所属特征；支持 `body_index` 与 `limit`（只截断输出列表，`edgeCount`/`faceCount` 总数与 `truncated` 完整返回）。不改选择集、不改模型；实体缺失/读取失败写入 `note`/`errors`，不抛假成功。
- 同步 `support_levels.py`、`contract.json`、`TOOLS.md`、`docs/PACKAGES.md`、`docs/skills/sw-forge/SKILL.md`、`packages/feature/README.md`；feature 工具 24→25。
- 离线伪 COM 回归并入 `scripts/regression_measure_p5.py` PASS（边/面字段、body_index、limit、非法 kind 拒绝）；实机验收：未验收（待空闲补验）。

## [未发布] 2026-12-26（第一批工具治理：孔工具命名消歧）

- JS 工具改名（op 名、参数、功能不变，feature 仍为 24 个工具）：原 `sw_feat_hole_wizard`（仅 front 平面简单圆孔）→ **`sw_feat_hole_simple`**；原 `sw_feat_hole_toolbox`（Toolbox 异型孔向导）→ **`sw_feat_hole_wizard`**；原 `sw_feat_hole_toolbox_table`（GB 紧固件索引表）→ **`sw_feat_hole_wizard_table`**。`sw_feat_hole_std`（自研参数化标准孔）/ `sw_feat_hole_table` 不变。
- 同步 `feature.js` 说明、`feature/index.js` 指南、`packages/feature/README.md`、`support_levels.py`、ForgeDock 技能树、`TOOLS.md`、`NOTES-internals.md` 与 `scripts/smoke-hole-toolbox.mjs`；旧 JS 工具名不保留兼容别名，MCP 侧继续走 op 名 `feat_hole` / `hole_wizard` / `hole_wizard_table`。

## [未发布] 2026-12-25（T31：独立只读 `probe` / `sw_feat_probe` + `feat_pick` 点选面优化）

- 新增只读 op `probe`（`feature/py/ops_feature.py`）与 JS 工具 `sw_feat_probe`（`feature/lib/tools/feature.js`）：按模型空间 `point_mm` 查所在/最近面、边、顶点；`IFace2/IEdge/IVertex.GetClosestPointOn` 计算最近点和距离（平面面 `GetClosestPointOn` 失败时退化为平面投影），面返回 `surface_type`/`normal`/`area_mm2`（圆柱/圆锥另给 `axis_origin_mm`/`axis_dir`/`radius_mm`/`diameter_mm`，球/环给曲面中心与半径），边返回 `curve_type`/`length_mm`/`radius_mm`/`center_mm`/`start_mm`/`end_mm`，顶点返回 `point_mm`；特征归属：面 `GetFeature`，边/顶点经 coedge→loop→face 回溯相邻面特征并去重；`kind=auto/face/edge/vertex`、`tolerance_mm`（默认 0.5）；`hit=false` 时返回 `nearest` 最近候选；不调用 `ClearSelection2`/`Select*`，不改选择集与模型（op 名不带 `feat_` 前缀，也不触发写操作文档守卫）。
- `feat_pick` 点选面：`_find_face` 从“法向过滤 + 面中心到点距离”改为 `GetClosestPointOn` 求点到面最近距离，点须落在面内或 `distance ≤ tolerance_mm`（默认 0.5；可用 `tolerance_mm`/`faces[].tolerance_mm` 传入）；未命中报 `NO_FACE_AT_POINT` 并列出最近 3 张候选（距离/类型/面积/法向/特征），成功回包 `face`/`faces[]` 新增 `distance_mm`/`closest_point_mm`/`surface_type`/`in_tolerance`/`candidates`；只给 `normal` 的旧选面路径保持原样，下游 `_find_face` 调用兼容。
- 同步 `support_levels.py`、`contract.json`、`TOOLS.md`、`docs/PACKAGES.md`、`docs/skills/sw-forge/SKILL.md`、`packages/feature/README.md`；`feature/index.js` GUIDE 补 `sw_feat_probe` 与 `sw_feat_pick` 新口径。离线伪 COM 几何回归（面/边/顶点/圆柱/容差/候选/多面/法向过滤/只读不清理选择集）全部通过；实机复核待做。无版本号变更。

## [未发布] 2026-12-24（工具完善第 2 步：`sketch_info` 扩展状态/几何关系/尺寸清单）

- `packages/feature/py/ops_aux.py`：`sketch_info` 保持只读并兼容原有字段，新增：
  - `constrainedStatus`（`ISketch.GetConstrainedStatus` 原值）+ `constrainedStatusName` + `constrainedStatusLabel`（中文）+ `fullyConstrained`（仅 `3=完全定义` 为 true）；附 `statusNote` 说明是内存实时回读、未保存/重开。
  - `relationCount` / `relations[]` / `relationSummary`：逐条列几何关系 `type` / `typeName` / `entityCount` / `entityTypes` / `entityTypeNames` / `entities[]`（点给 `pointMm`，线和圆弧给 `from`/`to`/`lengthMm`/`construction`，圆弧另给 `radiusMm`/`centerMm`），以及 `suppressed`。
  - `dimensionCount` / `dimensions[]` / `dimensionSummary`：通过 `sw_com.iter_display_dimensions(feat)` 遍历本草图显示尺寸，逐条给 `name`（如 `D1@草图1`）/ `fullName` / `valueMm` / `dimensionType` / `dimensionTypeName` / `isReference` / `drivenState` / `driving`，弧端尺寸另给 `arcEndConditions` 与 `arcEndConditionNames`。
- 实机验证（SW2024 SP0.1，E 仓库代码直连）：`钩形草图_完全定义.SLDPRT / 草图1` → `constrainedStatus=3`、`fullyConstrained=true`、22 条关系（tangent×5、coincident×2、equal×1、fixed×3、vertical×1、horizontal×1、distance×5、radius×4）、9 个尺寸（linear×5、radial×4，D2 带 `min` 弧端条件）；欠定义反例 `零件15.SLDPRT / 草图1` → `constrainedStatus=2` 欠定义、19 条关系、8 个尺寸。两例均未保存或修改文档。

## [未发布] 2026-12-23（P0 后续：钣金基体法兰厚度 / 旋转曲面角度接入 `feat_edit`）

`ops_feature.py` 新增统一编辑策略 `base_flange`（exact `SMBaseFlange`，字段 `thickness`/`thickness_mm`，mm，positive，custom `base_flange_data`）与 `surface_revolve`（exact `RevolvRefSurf`，字段 `angle`/`angle_deg`，度，positive，max 360，custom `surface_revolve_data`）；`_edit_match_strategy` 改为先遍历全部 exact 再匹配 contains，避免 `RevolvRefSurf` 被 `revolve` 的 `contains=("revolv",)` 抢走。新增通用定义对象编辑链 `_feat_edit_single_def`：仅支持 `scope=current`，支持 `dry_run`，写前读旧定义 → `AccessSelections(doc, feat)` → 改字段 → `ModifyDefinition(def, doc, empty_dispatch())` → `ReleaseSelectionAccess` → `EditRebuild3` → fresh `GetDefinition` 回读 → whatsWrong/特征错误码检查；失败按原定义回滚并回读确认。响应含 `definitionBefore`/`definitionAfter`/`definitionChanged`/`geometryChanged`，曲面另附 `geometrySignatureBefore/After`。

- **实机验收（SW2024 SP0.1）**：`测试_钣金编辑验证_01.SLDPRT`（100×60 草图→`sheet_metal base_flange thickness_mm=2`，V=12000、bbox 100×60×2）：`feat_edit 基体-法兰1 thickness_mm=3` → `strategy=base_flange`、V 12000→18000、bbox Z 2→3、`definitionAfter.thicknessMm=3`、`geometryChanged=true`；`thickness=2.5` → V=15000、bbox Z=2.5；对 `钣金6`（`SheetMetal`）传 `thickness_mm=4` 返回 `EDIT_NOT_SUPPORTED`（仅基体法兰厚度已接入；其他钣金特征编辑策略未接入）。`测试_曲面编辑验证_01.SLDPRT`（40×40×10 方块 V=16000 + 前视草图矩形/中心线 `surf_revolve angle=300` → `曲面-旋转1`）：`feat_edit 曲面-旋转1 angle_deg=180` → `featureType=RevolvRefSurf`、`strategy=surface_revolve`、`definitionBefore.angleDeg=300`→`definitionAfter.angleDeg=180`、体积保持 16000 但 `geometryChanged=true`（曲面签名 area 6283.1853→3769.9112、box 顶面 z 20→0 mm）；`angle=300` 恢复签名 6283.1853、bbox 回 40×40×40。离线新增 `scripts/regression_sheetmetal_surface_edit.py` PASS（策略匹配/拒绝/scope/未知字段/dry_run/成功与回滚）。`support_levels.py` 的 `feat_edit`/`sw_feat_edit_feature` 提示及 `feature-edit.md`、`NOTES-internals.md`、`TOOLS.md`、`packages/feature/README.md` 同步；`/reload` 后 golden 六链 PASS；`contract.py --check` 同步后 OK（99 工具 / 116 op / 3 MCP / 17 op-only）。无版本号变更。

## [未发布] 2026-12-23（cad_transform：新增零件级 `feat_move_body` / `sw_feat_move_body`）

补工具缺口清单里的 `cad_transform`（Ansatz 实体变换语义，按 SW「移动/复制实体」本地适配）：`ops_feature.py` 新增 `feat_move_body`，`feature.js` 新增 `sw_feat_move_body`，`support_levels.py` 登记 stable。支持 `body_indices`（1 起，省略=全部实体）、`action=move/copy`、`copies`（1–100；副本按变换整数倍累积）、`translate_mm=[dx,dy,dz]` 与旋转 `angle_deg` + `axis`（默认 `[0,0,1]`）+ `pivot_mm`（省略=所选实体 `GetBodyBox` 并集包围盒中心）二选一；SW 单个 `MoveCopyBody` 特征不能同时平移+旋转，给出两者直接 `BAD_REQUEST` 要求分两次调用。

- **SW2024 SP0.1 实机 API 结论**：`IFeatureManager.InsertMoveCopyBody2` 需先 `body.Select(append, mark=1)` 选实体；平移参数 `TransX/Y/Z` 单位米；旋转 `RotPointX/Y/Z` 单位米、角度参数单位弧度。类型库参数名虽为 `RotAngleX/Y/Z`，实测分别绕 **+Z / +Y / +X** 右手旋转，合成顺序 `R = Rx(c)·Ry(b)·Rz(a)`；任意轴角先转 Rodrigues 矩阵再按该约定分解（含万向锁兜底）。返回特征 `GetTypeName2=MoveCopyBody`；`BCopy=True, NumCopies=N` 保留原件并新增 N 份副本（每份按变换量整数倍累积偏移/旋转）。
- **实机验收（临时件 `测试_实体变换_01.SLDPRT`，20×5×10 方块 V=1000 mm³）**：平移 `[10,20,30]` → 质心 `(10,2.5,5)→(20,22.5,35)`，体积保持 1000；绕 Z 90°（缺省 pivot=实体中心）→ bbox `20×5×10→5×20×10`、质心不变；任意轴 `[1,1,0]` 90° 绕原点 → 质心 `(9.78553,2.71447,-5.30330)`，与 Rodrigues 解析值一致；`action=copy, copies=2, translate=[30,0,0]` → 实体数 1→3、体积 3000、bbox `20×5×10→80×5×10`；回包 `geom` 同步核对。离线新增 `scripts/regression_move_body_cad_transform.py`（参数校验 / 轴角→欧拉角 / 伪 COM 调用映射 / `feat_edit` 不支持指引）PASS；`/reload` 后 golden 六链 PASS；`contract.py --check` OK（98 工具 / 115 op / 3 MCP / 17 只有 op）、`check-syntax.mjs` 120/120。临时件、开工卡与探针已清。无版本号变更。

## [未发布] 2026-12-22（F7：弯曲 `Flex`/`Bending` 编辑终态，显式删除重建）

`ops_feature.py` 的 `_EDIT_UNSUPPORTED` 中 `flex` 项 `contains` 补上 `"bending"` 并标 `rebuild: True`：本机 SW2024 SP0.1 实测 Flex 特征 `GetTypeName2()` 为 **`Bending`**（此前只匹配 `flex`，`Bending` 会落到“类型未登记编辑策略”）；现在 `feat_edit` 统一返回 `EDIT_NOT_SUPPORTED：特征 弯曲3（Bending，弯曲）非标量定义特征，请删除重建：…请删除原特征后用 feat_flex 按新定义重建`（带额外 `angle_deg=30`/`depth=10` 仍先被不支持分支拦截，几何不变）。实机探测 80×5×1000 直条上的 `弯曲3`（`angle_deg=30, bend_axis=[1,0,0], twist_axis=[0,0,1], hard_edges=false`，V=400008.4412，bbox 80×91.6571×989.91）：`IFeature.GetDefinition`/`GetSpecificFeature2`/`GetChildren`/`GetFirstSubFeature` 均为空，`GetFirstDisplayDimension` 报“找不到成员”，`docs/api-index.json` 无 `IFlexFeatureData`；`doc.Parameter("D1@弯曲3")`/`"D2@弯曲3"` 虽可用 `SetSystemValue3(0.5, 1, None)` 写入并回读 0.5，但 `EditRebuild3` 后 bbox/体积不变（写回 0.0 返回 2，值仍 0.5），不驱动几何，不能作为编辑入口。`support_levels.py` 的 `feat_edit`/`sw_feat_edit_feature` 提示明确“弯曲（Bending）返回删除重建指引”，`feat_flex`/`sw_feat_flex` 提示更新为“D1/D2 不驱动几何，改参数请删除后用 feat_flex 重建”。离线新增 `scripts/regression_flex_edit_f7.py` PASS；`regression_loft_edit_f4.py` 与 `regression_feature_edit_unsupported.py` 的非 rebuild 对照从 Flex 改为 Thread（螺纹）后 PASS，`regression_sweep_edit_f5.py` PASS；实机 `feat_edit` 验证通过（`EDIT_NOT_SUPPORTED`，体积保持 400008.4412 mm³，bbox 保持 80×91.6571×989.91）；`/reload` 后 golden 六链 PASS；`contract.py --check` OK（96 工具 / 113 op / 3 MCP / 17 op-only）、`check-syntax.mjs` 119/119。同步 `docs/skills/sw-forge/references/feature-edit.md`、`NOTES-internals.md`、`TOOLS.md`、`packages/feature/README.md`；临时件/开工卡/探针已清。无版本号变更。

## [未发布] 2026-12-22（F5：扫描/扫描切除 `Sweep`/`SweepCut` 接入 `feat_edit`）

`ops_feature.py` 新增统一编辑策略 `sweep`（exact `Sweep`/`SweepCut`，custom `sweep_data`）：本机 SW2024 SP0.1 实测 `扫描1.GetTypeName2()=Sweep`、`切除-扫描1.GetTypeName2()=SweepCut`，`GetDefinition()` 均返回 `ISweepFeatureData`（81 成员）。支持字段：`diameter`/`diameter_mm`/`circular_diameter_mm`/`circular_diameter`（圆形轮廓直径，仅 `CircularProfile=True` 的圆形轮廓，如 `profile_type=circular` 的扫描切除；草图轮廓改直径抛 `EDIT_NOT_SUPPORTED`）、`twist_angle`/`twist_angle_deg`/`twist_deg`/`twist`（扭转角，度；非 0 自动 `TwistControlType=8` ConstantTwistAlongPath + `SetTwistAngle(rad)`，归 0 清回 `TwistControlType=0`）；走 `ISweepFeatureData` + `ModifyDefinition`，仅 `scope=current`，写后重建/回读字段/错误码/体积检查，失败 `_sweep_rollback` 恢复旧值。实机：`切除-扫描1` Ø4→Ø6 + 扭转 0→45°：V 71528.761→70586.509（Δ=-942.253，`geometryChanged=true`，`definitionChanged=true`），`扫描1` 扭转 0→30°：V 70586.509→70586.568（Δ=+0.06），扭转归 0 回读 type 0；`切除-扫描1` Ø200 触发 `ModifyDefinition=False` → `EDIT_FAILED…已恢复旧值=是`，回读仍 Ø6/45°/type 8；草图轮廓 `扫描1` 改直径被拒绝。`support_levels.py` 的 `feat_edit`/`sw_feat_edit_feature` 提示移除“扫描未接入”并列出已接入项；`_EDIT_UNSUPPORTED` 的 sweep 项改为“其他扫描”（曲面/其他变体）。离线新增 `scripts/regression_sweep_edit_f5.py` PASS，`regression_loft_edit_f4.py`/`regression_feature_edit_unsupported.py` 改用 Flex 作非 rebuild 对照 PASS；`/reload` 后 golden 六链 PASS；`contract.py --check` OK（96 工具 / 113 op / 3 MCP / 17 op-only）、`check-syntax.mjs` 119/119。无版本号变更。

## [未发布] 2026-12-22（F4：放样编辑终态，真实类型 `Blend` 显式删除重建）

`ops_feature.py` 的 `_EDIT_UNSUPPORTED` 中 `loft` 项 `contains` 补上 `"blend"` 并标 `rebuild: True`：本机 SW2024 SP0.1 实测放样特征 `GetTypeName2()` 为 **`Blend`**（不是 `Loft`），此前会落到“类型 Blend 未登记编辑策略”；现在 `feat_edit` 统一返回 `EDIT_NOT_SUPPORTED：特征 放样1（Blend，放样）非标量定义特征，请删除重建：…请删除原特征后按新定义重建`。实机探测 `GetDefinition()` 为 `ILoftFeatureData`（76 成员）：`Profiles/GuideCurves/Centerline/PickPoints` 是对象数组，`Merge/AdvancedSmoothing/StartTangentLength/StartConstraintDraftAngle` 等标量字段对简单圆-圆放样可 `ModifyDefinition` 并回读一致但体积/bbox 均不变（无切向/引导引用时只是辅助开关），截面/引导/起止约束无独立主控标量，故不接入标量编辑。离线新增 `scripts/regression_loft_edit_f4.py` PASS；实机 `feat_edit` 验证通过（带额外 `depth=10` 也被不支持分支拦截，几何不变 19896.0477 mm³ / 1 实体）；`contract.py --check` OK（96 工具 / 113 op / 3 MCP / 17 op-only）、`check-syntax.mjs` 119/119，`/reload` 后 golden 六链 PASS。同步 `docs/skills/sw-forge/references/feature-edit.md`、`NOTES-internals.md`、`TOOLS.md`、`packages/feature/README.md`。无版本号变更。

## [未发布] 2026-12-22（F10–F12 收口：镜像/分割线/投影曲线编辑不支持项明确删除重建）

`ops_feature.py` 的 `_EDIT_UNSUPPORTED` 中 `mirror`、`split_line`、`project_curve` 三项标记 `rebuild: True`，reason 统一为“非标量定义特征，无独立标量尺寸，请删除原特征后按新定义重建”；新增 `_edit_unsupported_is_rebuild(kind)`，`feat_edit` 不支持分支返回 `EDIT_NOT_SUPPORTED：…非标量定义特征，请删除重建：…` 文案，不再让调用方误以为可通过普通尺寸编辑处理。`support_levels.py` 原有 beta reason 已覆盖这三类，无需改动。离线回归：`scripts/regression_feature_edit_unsupported.py` PASS（helper + `feat_edit` 分支，覆盖 MirrorFeature/SplitLine/ProjectionCurve 等类型名，不连接 COM）；`contract.py --check` OK，`check-syntax.mjs` 118/118。无版本号变更。

## [未发布] 2026-12-22（Q13：多配置尺寸读写改走 `sw_com` 共用 helper）

`feat_edit` 的配置枚举/读取/写入/回滚改为复用 `sw_com.doc_configs` / `config_variant` / `read_dim_config_si` / `write_dim_config_si`（与 Q13 `param_set` 共用，行为不变）：`scope=all` / 指定配置仍逐配置 `SET_SPECIFIC_CONFIG=3` 写并用 `GetSystemValue2(配置名)` 回读，回滚按各配置旧值恢复。实机回归：同一多配置测试件（默认/Cfg2/Cfg3）`feat_edit` `scope=all` depth 16→18 三配置回读 18、体积 19200→21600；`scope=Cfg2` depth 18→19 只改 Cfg2，Cfg2 体积 22800、bbox 40×19×30；golden 六链 PASS、契约 OK（96 / 108 / 3 / 12）。

## [未发布] 2026-12-22（`hole_wizard` 真向导补齐：普通孔 / 柱锥沉盲孔 / 两侧贯通，Q3）

`hole_wizard`（工具 `sw_feat_hole_toolbox`）剩余三类不再跳过向导：`type=hole`、柱/锥沉 `end=blind`、沉孔/普通孔 `end=through_both` 现全部走真 `HoleWzd` 特征（`engine=toolbox-wizard`）；仅 `force_geometry:true` 或自校验不通过且 `fallback` 放行时才回落几何等效（`engine=geometry-forced`）。

- **根因（SW2024 SP0.1 实机探针）**：`HoleWizard5` 的 `Value1..Value12` 中钻尖角未传导致坏分支——柱/锥沉是 **Value5**、普通孔是 **Value2**；`end=blind` 与 `end=through_both` 必须显式传 `math.radians(118.0)`，`end=through` 该位保持 0。原实现全 0 会切出与尺寸无关的大块（如 M8 盲孔 −59799 mm³），因此把正常路径误判成坏分支。另：普通孔 `fastener=355` 是直径规格表，原默认 355 + `size=M6` 让 `HoleWizard5` 返回 None。
- **参数/映射**：`fit` 现真正传进向导（`close/medium/loose = 0/1/2`，写 Value4（柱/锥沉）或 Value1（普通孔））；柱沉 V1=沉孔径(m)/V2=沉孔深(m)，锥沉 V1=锥孔径(m)/V2=锥角(rad)，未显式覆盖传 0 由 Toolbox 按 GB 标准表取值；显式 `cb_dia_mm`/`cb_depth_mm`/`cs_angle_deg` 时传对应米/弧度值。顶层 `Depth` 对非螺纹 `through/through_both` 传 0 或料厚体积一致（实测）。
- **普通孔默认紧固件改为 356（螺钉间隙，`size=M6`）**；`355`（钻孔大小）/ `708`（暗销孔）只认 `Øx.x`，新增 `_norm_drill_size` 把 `6.6` / `Ø6.60` / `Ø 6.6` 归一为 `Ø6.6`，给 `M6` 报 `BAD_REQUEST` 并提示省略 `fastener` 用默认 356；`357`（螺纹钻孔）仍用 `M6`（底孔 Ø5.0）；`355/708` 输出由 `Ø` 规格推导 `throughDiaMm`。旧「空 `size` + `through_dia_mm` + `force_geometry`」回落用法保留。
- **实机验收（SW2024 SP0.1，临时件 120×80×20 方块 192000 mm³，桥 `/op`）**：13 个 `type×end` 组合全部 `ok=true`、`engine=toolbox-wizard`，最终 `HoleWzd=13`、`solidCount=1`、体积 177311.078 mm³；柱沉 M8 through/blind15/through_both dV −2290.221 / −2029.472 / −2290.221 mm³（解析量级比 1.148 / 1.210 / 1.148）；锥沉 M8 −1617.001 / −1356.252 / −1617.001（1.006 / 1.052 / 1.006）；`hole` 默认 356 M6 −684.239 / −433.156 / −684.239（1.000 / 1.055 / 1.000）；`hole` 357 M6 −392.699 / −245.451（1.000 / 1.042）；`hole` 355 输入 `size=6.6` through 归一 `Ø6.6` dV −684.239（1.000），输入 `Ø6.60` blind10 dV −364.732（1.066），特征名 `Ø6.6 (6.6) 直径孔N`。覆盖/配合用例：柱沉 `cb_dia_mm=13/cb_depth_mm=7/fit=close` dV −1419.085（1.034）；锥沉 `cb_dia_mm=18/cs_angle_deg=82/fit=loose` dV −1622.967（0.894）；`hole M6 through` 默认 medium `throughDiaMm=6.6`（dV −684.239）、`fit=loose` `throughDiaMm=7.0`（dV −769.690）；`hole M6 fastener=355` 报 `BAD_REQUEST`；`hole size="" force_geometry=true through_dia_mm=5.5` 走 `engine=geometry-forced`（dV −475.166）。新增实机回归脚本 `scripts/regression_hole_wizard_q3.py`（18 次调用：13 基础组合 + 4 覆盖/配合 + 1 `force_geometry`，17 个 HoleWzd + 1 个几何回落，最终体积 172339.930 mm³）PASS，收尾自动 `dev_close` 删临时件与开工卡；`/reload` 后 golden 六链 PASS、`contract.py --check` OK（114/114 语法）。未新增工具/op，契约计数不变（96 工具 / 108 op / 3 MCP / 12 只有 op）。
- 同步：`packages/feature/py/ops_hole_wizard.py`、`packages/feature/lib/tools/feature.js`、`docs/skills/sw-forge/SKILL.md`、`NOTES-internals.md`、`TOOLS.md`、`packages/feature/CHANGELOG.md`、`packages/core/CHANGELOG.md` 与优化清单 / 专项分析报告。

## [未发布] 2026-12-21（`feat_edit` 接入异型孔向导 HoleWzd，F9）

统一编辑入口新增 `hole_wizard`（`HoleWzd`）策略：支持 `size`（规格，走 `ChangeStandard(standard2, fastenerType2, size)`）、`diameter`/`diameter_mm`（按孔类型映射 `ThruTapDrillDiameter`/`TapDrillDiameter`/`ThruHoleDiameter`/`HoleDiameter`）、`depth`/`depth_mm`（盲孔底孔深）、`thread_depth`/`thread_depth_mm`、`counterbore_diameter`/`counterbore_depth`、`countersink_diameter`/`countersink_angle`（度，内部转弧度），仅支持 `scope=current`。`HoleWzd` 没有可走 `IDimension.SetSystemValue3` 的建模尺寸（`GetDefinition()` 返回 `IWizardHoleFeatureData2`），走 `AccessSelections(doc, empty_dispatch())` → 设字段 → `ModifyDefinition(def, doc, empty_dispatch())` → `ReleaseSelectionAccess` → `EditRebuild3` + fresh 回读校验；失败回滚旧规格与旧字段。预检禁止通孔改 depth、非螺纹改 thread_depth、非对应沉头字段、盲孔 `thread_depth >= depth`、柱/锥沉直径不大于主孔、柱沉深不小于盲孔深、锥角越界等。未新增工具/op，契约计数不变（96 工具 / 108 op / 3 MCP / 12 只有 op）。

- **实机 API 结论（SW2024 SP0.1）**：螺纹通孔 M6（Type 48）、螺纹盲孔 M6（Type 46）、柱形沉头通孔 M8（Type 14）、锥形沉头通孔 M8（Type 44）字段映射见上；`ModifyDefinition` 第三参必须传空 DISPATCH。`ChangeStandard` 改规格会自动衍生底孔直径等标准尺寸（M6→M8 底孔 Ø5→6.8），并可能**改变特征名**（如 `M6 螺纹孔9`→`M8 螺纹孔7`）；响应现回 `featureAfter` 并在 message 提示，失败回滚后若名字变化，错误信息附「当前特征名=…」。SW 对 `ThreadDepth` 有可写上限（实测 depth20 时写 12 被截断为 9/10），写后回读不一致按失败回滚报 `EDIT_FAILED`（不静默接受截断）；仅改螺纹深度不改变实体孔形时 `geometryChanged=false`、`definitionChanged=true` + warning。设置属性后同一 definition 对象立即回读可能滞后，校验以 `ModifyDefinition` 后 fresh `GetDefinition()` 为准；不要显式设 `ThreadDiameter`。
- **实机验收（SW2024 SP0.1，临时件 `测试_HoleWzd编辑探针_01`）**：`dry_run` 只预演；柱沉孔 `diameter=9/counterbore_diameter=16/counterbore_depth=7` → V 9006.98→9078.65（+71.669 mm³，`geometryChanged:true`，回读一致）；锥沉孔 `diameter=9.5/countersink_diameter=19/countersink_angle=100°` → V 9078.65→8973.54（−105.112 mm³，回读一致）；盲螺纹孔 `size=M8+depth=20+thread_depth=8` → V 8799.267 mm³，底孔 `derivedChanges` 5→6.8 mm，`featureAfter=M8 螺纹孔7` 并在 message 提示；仅改螺纹深 `6→5`（另一螺纹盲孔）`geometryChanged:false` + `definitionChanged:true` + warning；约束拒绝均 `BAD_REQUEST` 且不改几何（通孔改 depth、光孔改 thread_depth、锥沉孔给柱沉参数、`scope=all`、`thread_depth>=depth`、未知规格 `M99`）；超限 `thread_depth=12` → `EDIT_FAILED … 回读 10mm；已恢复旧值=是`，回滚后 V 与字段恢复 8799.267；改规格 M8→M6 同时超限失败 → 回滚旧规格，错误信息回报「当前特征名=M8 螺纹孔8」。临时件与开工卡已删除；重载后 golden 六链 PASS、`contract.py --check` OK（96 工具 / 108 op / 3 MCP / 12 只有 op）、`check-syntax.mjs` 113/113 通过。
- 同步：`ops_feature.py`（策略/字段解析/回滚/校验/改名回报）、`feature.js` schema/描述、`index.js` GUIDE、`forge_mcp.py` `sw_feat` 描述、TOOLS/SKILL/NOTES/README/CHANGELOG/优化清单。

## [未发布] 2026-12-21（`feat_edit` 接入螺旋线/涡状线，F8）

统一编辑入口新增 `helix`（`Helix`）策略：`height`/`height_mm`（mm）、`pitch`/`pitch_mm`（mm）、`revolutions`/`revolution`/`rev`/`turns`（圈，>0，可小数）。Helix 没有高度/螺距/圈数 D 显示尺寸（仅一个起始角类 D7），不能走 `IDimension.SetSystemValue3`，改走 `IFeature.GetDefinition()` → `IHelixFeatureData`（DefinedBy 0/1/2/3，Height/Pitch 米，Revolution 圈）→ `ModifyDefinition(def, doc, empty_dispatch())` 自定义分支 `helix_data`；仅支持 `scope=current`，涡状线（DefinedBy=3）无高度、只改 pitch/revolutions。单改当前模式派生量会切换定义方式并保留一个既有量（0→2 改高度保螺距、1→0 改螺距保圈数、2→0 改圈数保螺距），多字段按所给量定模式，三量同时给必须满足 高=螺距×圈数。曲线件无体积/质心，`geometryChanged` 除包围盒外另计参数是否变化；失败回滚 `_helix_rollback` 用旧 DefinedBy+三量重写并回读校验。未新增工具/op，契约计数不变（96 工具 / 108 op / 3 MCP / 12 只有 op）。

- **实机 API 结论（SW2024 SP0.1）**：`Helix` 的 `GetFirstDisplayDimension` 仅返回 `D7@螺旋线/涡状线N`（GetType=1，SystemValue=0，起始角类）；`GetDefinition()` 返回 `IHelixFeatureData`，`Height/Pitch/Revolution` 实测为米/米/圈；`ModifyDefinition` 第三参必须传空 DISPATCH，传 None 报“类型不匹配”。DefinedBy=2 改 Height 0.06→0.08 自动把 Revolution 3→4，bbox Z 60→80；DefinedBy=0 改 Height 被忽略、改 Pitch 联动 Height；DefinedBy=3 涡状线 Height 恒 0、改 Pitch/Rev 生效。
- **实机验收（临时件 `测试_测试_螺旋线编辑_01_01`：曲线螺旋线 + 涡状线）**：`dry_run height=80` 只预演不改；`height_mm=80`（mode 2）回读高 80 / 螺距 20 / 4 圈，bbox Z 60→80，`geometryChanged:true`、rebuildErrors 0。`revolutions=6`（mode 2 派生量）→切 mode 0 保螺距 20，高 80→120、圈 4→6；`height=60`（mode 0 派生量）→切 mode 2 保螺距 20，圈 3、bbox Z 60；`pitch_mm=15`（mode 2 驱动量）→高 60 不变、圈 4，包围盒尺寸未变但 `geometryChanged:true`（参数已变）；`height=40 + rev=5` → mode 1 螺距 8；`pitch=10`（mode 1 派生）→ mode 0 保圈 5、高 50；`pitch=12 + rev=4` → mode 0 高 48；同值 `rev=3` 不切模式、`geometryChanged:false` + warning。涡状线 `pitch_mm=8 + revolutions=4` → DefinedBy=3 保持、height 0、bbox 随径向增大；涡状线 `height=20` → `BAD_REQUEST`；三量不一致 / `scope=all` / 未知参数 `diameter_mm` 均 `BAD_REQUEST` 且不改几何。**回滚**：直接调用 `_helix_rollback` 实测把 mode 0（高48/螺距16/3圈）改到 mode 2（72/24/3）后恢复 `ROLLBACK_OK=True`、三量与 bbox 逐项还原。临时件与开工卡已删除。
- 同步：JS schema/描述、MCP `sw_feat` 描述、TOOLS/SKILL/NOTES/README/CHANGELOG/优化清单。

## [未发布] 2026-12-21（`feat_edit` 接入圆顶高度，F6）

统一编辑入口新增 `dome`（`Dome`）策略：圆顶特征可改 `height`（别名 `height_mm`），单位 mm，写 `D1@圆顶名`；反向/椭圆/目标面不在 D 尺寸里，传 `reverse`/`elliptic`/`face_point_mm`/`face_normal`/`face` 会明确 `BAD_REQUEST` 并提示需重建特征。未新增工具/op，契约计数不变（93 工具 / 105 op / 3 MCP / 12 只有 op）。

- **实机 API 结论（SW2024 SP0.1）**：`InsertDome` 建出 `Dome`，仅 `D1@圆顶1` 一个尺寸：高度（`GetType()=0`、`GetSystemValue2=0.005 m = 5 mm`），`D2`–`D5` 均为 None，`GetDefinition()` 无定义对象；直接 `IDimension.SetSystemValue3` + `EditRebuild3` 可写并生效（5→8 mm：V 58666.694→65066.854，bbox 高 18.889→24.222；8→3 mm：V 54400.037，bbox 高 15.333）。
- **实机验收（SW2024 SP0.1，临时件 60×80×10 方块 + 顶面圆顶高 5 mm）**：创建后 V 48000→58666.694 mm³，bbox 60×18.889×80，特征 `Dome`。`feat_edit`：`dry_run height=8` 只预演（V 保持 58666.694）；`height=8` → V 65066.854（Δ+6400.160，bbox 60×24.222×80，`geometryChanged:true`，rebuildErrors 0）；`height_mm=3` 别名 → V 54400.037（Δ−10666.818，bbox 60×15.333×80）；`height=5` 恢复 → V 58666.694、bbox 60×18.889×80，`param_list` 回读 5.0 mm。`height=0`、`height_mm=-1`、`reverse=true` 均 `BAD_REQUEST` 且不改几何。失败回滚沿用通用 `_edit_rollback` 链路，本轮未单独构造运行期失败。
- 临时件 `测试_圆顶编辑_01.SLDPRT` 与开工卡已删除；重载后 golden 六链 PASS（S1–S6 基线一致），`contract.py --check` OK，`check-syntax.mjs` 111/111 通过。

## [未发布] 2026-12-21（`feat_edit` 接入线性/圆周阵列，F2）

统一编辑入口新增 `linear_pattern`（`LPattern`）与 `circular_pattern`（`CirPattern`）策略：线性阵列可改 `count`/`instances`（D1，整数 ≥ 2）与 `spacing_mm`/`spacing`（D3，mm）；圆周阵列可改 `count`/`instances`（D1，整数 ≥ 2）与 `total_angle_deg`/`angle_deg`/`angle`（D3，度，(0, 360]，等分模式下为总角度）。阵列方向/轴/翻转/等分/几何图案/母特征需重建，传 `axis`/`flip`/`equal_spacing`/`geometry_pattern`/`features` 会明确 `BAD_REQUEST`。

- **策略与校验**：`_EDIT_STRATEGIES` 新增两策略；入参校验新增 `integer`（必须整数）与 `min`（份数下限 2）；`count` 尺寸校验 `IDimension.GetType()` 允许 None/2（本机实测 D1=2）。同时保留通用 `pattern` 未支持兜底（其他阵列形态返回 `EDIT_NOT_SUPPORTED` 并说明需重建）。未新增工具/op，契约计数不变（93 工具 / 105 op / 3 MCP / 12 只有 op）。
- **实机 API 结论（SW2024 SP0.1）**：`FeatureLinearPattern4` 建出 `LPattern`，`D1@阵列(线性)N`=份数（GetType=2，SystemValue=3.0），`D3@阵列(线性)N`=第一方向间距（GetType=0，SystemValue=0.02 m = 20 mm）；`FeatureCircularPattern4` 建出 `CirPattern`，`D1@阵列(圆周)N`=份数（GetType=2，SystemValue=4.0），`D3@阵列(圆周)N`=角度（GetType=1，SystemValue=2π rad = 360°）。两者 `GetDefinition()` / `GetFirstDisplayDimension` 均不可用（“找不到成员”），但 `IDimension.SetSystemValue3` + `EditRebuild3` 直接生效。
- **角度语义实测**：圆周阵列 D3 在 `equal_spacing=True` 时为总角度；同一 4 孔件把 D3 改为 180°/90°/270° 后仍为 4 个独立孔、体积不变而质心移动，确认实例在总角度内重新均布（非每份间隔）；`equal_spacing=False` 时同一尺寸代表每份间隔（由新建参数语义决定，编辑层直接写 D3）。
- **实机验收（SW2024 SP0.1，三件临时件）**：
  - 线性（80×160×10 板 + Ø16 通孔，初始 3 份/20 mm，V 121968.142）：`dry_run count=4 spacing_mm=25` 只预演；`count=4` → V 119957.523（Δ-2010.619）、`geometryChanged:true`；`spacing=25` 别名 → V 120218.498；`instances=3`+`spacing_mm=20` 双字段恢复 → V 121968.142。`count=1/0/2.5`、`spacing_mm=-1`、`axis`/`flip`/`total_angle_deg` 均 `BAD_REQUEST` 且不改几何。
  - 圆周（前端面 Ø60×10 圆盘 + Ø6 通孔，初始 4 份/360°，V 27143.361）：`dry_run count=6 total_angle_deg=120` 只预演；`count=5` → V 26860.617（Δ-282.743）；`total_angle_deg=180` / `angle_deg=90` → 回读 180°/90°、体积不变、质心变化、`geometryChanged:true`；`instances=4`+`angle=360` 恢复 → V 27143.361。`count=1/1.5`、`angle=0/361/-10`、`axis`/`equal_spacing`/`spacing_mm` 错配均 `BAD_REQUEST` 且不改几何。
  - `feat_edit` 的 `geometryChanged` 对比新增质心项（`centerBeforeMm`/`centerAfterMm`）：体积/bbox 不变但实例重排时不再误报；三者都未变才给 warning。失败回滚沿用 F1 已验证的通用 `_edit_rollback` 链路；本轮未单独构造运行期失败。
  - 临时件 `测试_阵列编辑_01.SLDPRT` / `测试_阵列圆周_02.SLDPRT` / `测试_阵列圆周_03.SLDPRT` 与开工卡均已删除；重载后 golden 六链 PASS，`contract.py --check` OK，`check-syntax.mjs` 111/111 通过。

## [未发布] 2026-12-21（`feat_edit` 接入拔模角度，F1）

统一编辑入口新增拔模策略，`sw_feat_edit_feature` / `sw_feat op=edit` / 桥 `feat_edit` 对 `Draft` 特征可改 `angle`（别名 `angle_deg`），单位度，范围 (0, 90)，写 `D1@拔模名`。仅支持角度；中性面/方向/拔模面需重建特征。

- **策略**：`_EDIT_STRATEGIES` 新增 `draft`：`exact=(draft, multifacedraft)`、`contains=(draft,)`，`dim="D1"`、`unit="deg"`、`positive=True`、`max=90.0`、`max_exclusive=True`；从 `_EDIT_UNSUPPORTED` 移除拔模；feat_edit 入参校验新增 `max_exclusive`（开区间上限）；JS/GUIDE/MCP/文档同步，契约计数不变（93 工具 / 105 op / 3 MCP / 12 只有 op）。
- **实机 API 结论（SW2024 SP0.1）**：`InsertMultiFaceDraft` 产出的 `Draft` 特征 `D1@拔模1` 可经 `IDimension.SetSystemValue3` 修改并重建，`IDimension.GetType()` 返回 `1`（与 Revolution 同类，deg 校验放行 1/3/None）；`IFeature.GetDefinition()` 返回“找不到成员”，`GetSpecificFeature2` 也为 None，因此中性面/方向和拔模面没有可改写的定义对象；入参传 `neutral`/`flip`/`faces`/`prop_type` 时明确 `BAD_REQUEST` 并说明需重建。90° 在 SW 端不生效（回读仍是旧值），策略以开区间 (0, 90) 在前置校验拒绝。
- **实机验收（临时件 60×40×10 板 + 底面中性 vertical 拔模 10°）**：初始 `拔模1` 4 面，V 25804.725 mm³、bbox 63.527×43.527×10；`dry_run angle=15` 只返回预演；`angle=15` → 回读 15°、V 26775.221（Δ+970.496）、bbox 65.359×45.359×10、rebuildErrors 0、`geometryChanged:true`；`angle_deg=10` 改回 V 25804.725。`angle=0` / `angle=90` / `angle=95`、`neutral`/`flip` 均 `BAD_REQUEST` 且不改几何。**回滚**：90° 在加前置开区间校验前实测触发 `EDIT_FAILED：angle[默认] 写入 90°，回读 15°；已恢复旧值=是`，随后 `inspect` 仍为 15° / 26775.221。测试件与开工卡已关闭删除；重载后 golden 六链 PASS，`contract.py --check` OK。

## [未发布] 2026-12-21（Q9 多配置 `feat_edit` 修复 + Q4 阵列参数收口 + F4 放样登记）

`feat_edit` 的 `scope=配置名` / `scope=all` 首次真机验收暴露两个多配置写入缺陷，已修并复验；同批把 `feat_pattern` 的 `axis`/`direction_name` 说明收口，`_EDIT_UNSUPPORTED` 补登记 Loft。

- **Q9 缺陷 1（指定配置写成功被误判失败）**：旧实现写完一律读活动配置的 `dim.SystemValue`。活动配置为「默认」时写 `scope=V`，回读拿的是「默认」的 15 mm，误报 `depth 写入 8mm，回读 15mm` 并回滚。现改为按目标配置逐个 `IDimension.GetSystemValue2(配置名)` 回读，不切活动配置；回包 `results[].perConfig` 列出每个配置的写后值，顶层带 `configsEdited`/`activeConfig`。
- **Q9 缺陷 2（`scope=all` 写后非活动配置读回 0）**：本机 SW2024 SP0.1 上 `SetSystemValue3(值, SET_ALL_CONFIGS=2, None)` 后 `GetSystemValue2(非活动配置)` 返回 0；改为 `scope=all` 时逐配置按 `SET_SPECIFIC_CONFIG(3)` 写入，回读稳定。回滚也按配置各自恢复旧值（不同配置旧值不同时不互相覆盖）。
- **非活动配置的几何口径**：只写非活动配置时，活动配置体积/bbox 本就不变，不再据此判 `geometryChanged:false` 或给 warning；回包 `geometryChanged:null`、体积字段 null，`message` 注明「仅写入配置 X；活动配置 Y 未变，未做体积对比」。
- **Q4 `feat_pattern` 参数收口**：`axis` 线性为方向轴 `x/y/z`/向量、圆周为参考轴名（均生效）；`direction_name` 已废弃，仅兼容旧调用不报错，不再传给 `FeatureLinearPattern4`；JS schema/桥 docstring 同步。
- **F4 放样登记**：`_EDIT_UNSUPPORTED` 补 `loft` 项，`feat_edit` 对放样返回 `EDIT_NOT_SUPPORTED` 并说明「截面/引导/起止约束不是单一标量尺寸」，不再落「未登记编辑策略」。
- **实机验收（SW2024 SP0.1，临时件 `测试_测试_多配置编辑_01_01`：20×20×10 方块 + 配置 V）**：`scope=V depth=8`（活动=默认）→ `perConfig:[{V,afterMm:8,ok:true}]`，默认仍 15/体积 6000；切到 V 体积 3200；`scope=all depth=12` → perConfig V/默认 均 12、活动体积 6000→4800；切 V 体积 4800；`scope=不存在配置` / `depth=0` → `BAD_REQUEST` 不改值。**回滚实测**：修复中途 `scope=all` 触发 `depth[V] 写入 12mm，回读 0mm`，逐配置回滚后 V 仍 8 mm（3200）、默认仍 15 mm（6000），与写前逐配置值一致；测试件已关闭删除。

## [未发布] 2026-12-21（`feat_edit` 接入旋转角度，F3）

统一编辑入口新增旋转策略，`sw_feat_edit_feature` / `sw_feat op=edit` / 桥 `feat_edit` 对旋转特征可改 `angle`（别名 `angle_deg`），单位度，范围 (0, 360]，写 `D1@旋转名`。

- **策略**：`_EDIT_STRATEGIES` 新增 `revolve`：`exact=(revolution, revolve, revolved, revolve_thin, revolve-cut)`、`contains=(revolv, revolution)`，`dim="D1"`、`unit="deg"`、`positive=True`、`max=360.0`；从 `_EDIT_UNSUPPORTED` 移除旋转项；feat_edit 入参校验增加 `max` 越界检查；JS/GUIDE/MCP 描述补 `angle`/`angle_deg`，契约计数不变。
- **实机坑**：`GetTypeName2` 实测为 `Revolution`（不是 `Revolve`）；本机 SW2024 SP0.1 上 `D1@旋转1` 的 `IDimension.GetType()` 返回 `1`（`swOrdinateDimension`），不是 `swAngularDimension=3`，角度类型校验放行 `1/3/None`，错误文案保留 `GetType=` 便于诊断。
- **实机验收（SW2024 SP0.1，临时件 `测试_旋转编辑验收_01`）**：前视中心线 + 10×20 离轴矩形旋转 270° → 体积 56548.668 mm³、bbox 50×40×50；`dry_run angle=180` 只预演不改；`angle_deg=180` → 体积 37699.112、bbox 50×40×25、rebuildErrors 0、`geometryChanged:true`；`angle=90` → 体积 18849.556、bbox 25×40×25；`param_list` 回读 `D1@旋转1` 对应 90°（1570.796）。`angle=0` / `angle=361` → `BAD_REQUEST`；传 `depth` → `BAD_REQUEST` 并列出可改字段 `angle/angle_deg`；测试件已关闭删除。

## [未发布] 2026-12-21（R6：`feat_fillet` / `feat_chamfer` 边数回执）

圆角/倒角按**边**算，不按射线点算：两个 `edges` 点打在同一条边上只会倒一条边，旧回包 `edgesSelected` 记的是"射线命中条数"（含重复），看不出"以为倒了 4 条其实 3 条"。

- 新增 `_selected_edge_count(doc)`：直接读 SW 选择集 `SelectionManager.GetSelectedObjectCount2(-1)`（同一实体重复选中不会翻倍），作为去重口径。`_edge_span_mm` 对闭合边（圆）按设计返回 `None`，拿不到边身份，故不用中点做去重键。
- `feat_fillet` / `feat_chamfer` 回包：`edgePoints`（传入射线点数）、`edgesSelected`（SW 实际选中边数，改成去重口径）、`edgesPicked`（射线命中条数），`edgesSelected < edgePoints` 时给 `warning` 让人核对 `origin_mm/direction_mm`；`message` 的边数也改成去重后的数。
- 实机验收（Ø20×20 圆柱，两条**完全相同**的射线）：`edgePoints:2`、`edgesSelected:1`、`edgesPicked:2`、`warning` 命中"2 个射线点最终只选中 1 条边"，`message`「圆角 1.0 mm 一次应用到 1 条边」；六链金样本 S4（四条竖边 R3）仍 PASS、体积 121890.89 不变。

## [未发布] 2026-12-21（`feat_edit` 升级为统一特征编辑入口）

把旧 `feat_edit`（只认圆角 radius / 倒角 width）升级为按特征类型分派的统一编辑入口：对外仍只有一个 `sw_feat_edit_feature` / `sw_feat op=edit` / 桥 `feat_edit`，不按类型复制独立编辑工具；新建入口保持 `sw_feat_<type>` 不变。以后新增特征工具的完成标准 = 新建 + 在 `_EDIT_STRATEGIES` 登记编辑策略 + 实机验证 + 文档/契约同步。

- **已接入策略（单位 mm，接受 `*_mm` 别名）**：圆角 `radius`（D1）、倒角 `width`（D1）、拉伸/切除 `depth`（D1）、抽壳 `thickness`（D1）；公共参数 `scope`（current 默认 / all / 配置名）、`dry_run`（只预演不写入，回预演结果）。
- **公共执行链**：`_edit_dim` 先 `feat.Parameter(Dn)` 再退回 `doc.Parameter(Dn@特征名)` → `IDimension.SetSystemValue3`（当前配置 `1`，全配置 `2`，指定配置 `VARIANT(VT_ARRAY|VT_BSTR,[name])`）→ `EditRebuild3` → 回读 `SystemValue` 容差比对（`max(1e-4, |target|*1e-6)` mm）+ `Extension.GetWhatsWrongCount`（零参方法按属性读）+ 体积/包围盒前后对比；任一步失败把已写入尺寸恢复旧值并重建，回 `EDIT_FAILED` 带 `已恢复旧值=是/否`，不谎报成功。`GetWhatsWrongCount` 用 `sw_com._value(doc.Extension, ...)`，旧实现直接加括号在 pywin32 属性式访问下恒得 None。
- **未接入类型明确拒绝**：在 `_EDIT_UNSUPPORTED` 登记草图/拔模/阵列/旋转/孔/螺旋线/扫描/圆顶/Flex/螺纹/镜像/分割线/投影曲线/曲面/钣金及原因，返回 `EDIT_NOT_SUPPORTED` 并列出已接入类型，不冒充成功；原始尺寸仍可用 `sw_param_set`。未知字段、非正数、别名冲突在写前 `BAD_REQUEST`。
- **实机验收（SW2024 SP0.1，桥 `/op`，临时件 `测试_edit_unified_01` / `测试_edit_rollback2_01`）**：
  - 60×40×12 板：拉伸 `凸台-拉伸1` depth 10→12 → 体积 24000→28800、bbox 60×10×40→60×12×40、rebuildErrors 0；圆角 `圆角1` radius 2→3（dry_run 不改，真改体积 28789.699→28776.823）；倒角 `倒角1` width 1.5→2.5（体积 28763.323→28739.323）；抽壳 `抽壳1` thickness 1.5→2（体积 6613.694→8590.293 / 第二次件 6637.393→8618.969）。
  - 失败回滚：对 `抽壳1` 写 thickness=500 → SolidWorks `GetWhatsWrongCount` 0→1，返回 `EDIT_FAILED：重建报错数增加（0 -> 1）；已恢复旧值=是`，随后 `param_list` 回读 `抽壳1` 仍为 2.0；圆角半径 50 在 60×40×12 板上 SW 仍判合法（体积 8618.969→7247.264，rebuildErrors 0），不误报失败。
  - 校验路径：圆角传 `depth` → `BAD_REQUEST` 并列出可改字段；`radius=-1` → `BAD_REQUEST`；对 `草图1`（ProfileFeature）→ `EDIT_NOT_SUPPORTED`。
  - 切除复测：单向切除（`build` cut `one_way:true`）`切除-拉伸2` depth 5→8 → 体积 28407.301→28171.681（Δ−235.619 = π·5²·3）、rebuildErrors 0、`geometryChanged:true`；双向盲切（默认 `one_way:false`）的 `D1` 朝草图外侧时尺寸回读 8 但体积/bbox 不变（D1 改了朝外方向，材料在内侧由另一方向控制），回包新增 `geometryChanged:false` 与 `warning` 明确提示，不冒充几何已变。
- **JS / MCP / 文档**：`sw_feat_edit_feature` schema 增加 depth / thickness 及 `*_mm` 别名、scope、dry_run，输出带体积变化、`geometryChanged` 与 `warning`；`forge_mcp.py` `sw_feat` 描述同步；`README.md` / `TOOLS.md` / `packages/feature/README.md` / `docs/skills/sw-forge/SKILL.md` 清理“受限/写入不持久”旧口径；契约计数不变（88 工具 / 98 op / 8 MCP / 只有 op 10），`contract.py --check` OK。

## [未发布] 2026-12-21（新增 `feat_suppress` / `feat_unsuppress`：特征/草图压缩与解除压缩）

新增 `feat_suppress` / `feat_unsuppress` 两个 op（`packages/feature/py/ops_feature.py`，桥 op 96 → **98**；只走 Python 桥，MCP 经 `sw_feat op=suppress/unsuppress` 或 `sw_op`，不注册 JS 工具）。用于非破坏、可逆地隔离失败特征、切换简化模型配置或测试配置变体。

- 参数：`doc`（必填，`feat_` 前缀走 doc_guard）、`names` 或 `name`（字符串或数组，去重、最多 50）、`scope`（默认 `current`，也支持 `all`、配置名字符串或配置名数组，兼容参数名 `configuration`）、`dry_run`。
- 写入用 `Feature.SetSuppression2`：`state=0` 压缩 / `1` 解除；`cfgOpt=1` 仅活动配置、`2` 全部配置、`3` 指定配置（`ConfigNames` 必须传 `VARIANT(VT_ARRAY|VT_BSTR, [names])`，普通 list/tuple 或 `VT_VARIANT` 会返回 True 但静默无效）。写入后用 `IsSuppressed2(2, None)` 按 `GetConfigurationNames` 顺序逐配置回读；`IsSuppressed` 是 bool 属性（不能加括号调用）。
- 系统节点保护：文件夹/原点不在 `tree_items`，改用 `list_features` 建索引识别；命中 `SolidBodyFolder` / `OriginProfileFeature` 等直接 `BAD_REQUEST`。
- 回包：`ok` / `op`（suppress/unsuppress）/ `dryRun` / `scope` / `configurations` / `activeConfiguration` / `results`（requested/name/type/before/after/already/changed/ok/error）/ `changed` / `already` / `failed` / `missing` / `rolledBack` / `rollbackFailed` / `featureCountBefore|After` / `volumeBeforeMm3` / `volumeMm3` / `volumeDeltaMm3` / `solidCountBefore|solidCount` / `rebuildErrorsBefore|rebuildErrors` / `message`。任一目标实际修改失败时按配置恢复 `before` 并回 `rolledBack`。
- 实机验收（SW2024 SP0.1，桥 `/op`，临时件 `零件124`，配置 `SuppCfg` / `默认`，体积 22000 mm³）：压缩 `凸台-拉伸3` → 体积 19200（Δ−2800），`inspect` 显示 `suppressedCount:1`；解除恢复 22000 / `suppressedCount:0`；`scope:"all"` 两配置同时压缩、`scope:"默认"` 仅解除单配置（活动配置仍压缩时体积不变）、`scope:["默认"]` 数组可用；`dry_run` 不改件；已处于目标状态记入 `already`；混合不存在名字时合法项处理并列出 `missing`；`实体` / `原点` 被 `BAD_REQUEST` 拒绝；不带 `doc` → `DOC_REQUIRED`。失败回滚路径已于 12-22 实机验证（临时件 `测试_测试_Q10_Suppress_Rollback_01_01`，80×60×10 方块 + Ø10 通孔，V=47214.6018 mm³、特征 22 / 实体 1）：`feat_suppress {names:["切除-拉伸1","前视基准面"],scope:"current"}` 中 `前视基准面(RefPlane)` 失败进入回滚，回包 `data.ok=false`、`failed=[前视基准面]`、`rolledBack=["切除-拉伸1"]`、`rollbackFailed=[]`；回滚后 `inspect` 体积 47214.6018（Δ0）、特征 22、实体 1、`suppressedCount=0`，`切除-拉伸1`/`前视基准面` 均 `suppressed=false`；测试件与开工卡已删。
- 文档/契约：`README.md` / `TOOLS.md` / `docs/skills/sw-forge/SKILL.md` 与 `contract.json` 同步为 88 工具 / 98 op / 只有 op 10；`inspect features:true` 增加 `suppressed` 与顶层 `suppressedCount`（见 core CHANGELOG）。

## [未发布] 2026-12-21（`hole_wizard` 接通真螺纹孔/锥管螺纹 + `sketch_cleanup` 不再误报 HoleWzd 孔位草图）

- `hole_wizard` 新增 `type=tap`（GB 螺纹孔 fastener 359/358）与 `type=pipetap` 盲孔真向导路径，参数为 `size`、`end=blind/through`、`depth_mm`（底孔深度）、`thread_depth_mm`（螺纹深度）、`positions`/`face_point_mm`/`face_normal`、`fallback`（tap/pipetap 默认 false）。
  - HoleWizard5 传参：`Value1=ThreadDepth`、`Value6=118°`（螺纹盲孔钻尖角）、`Value7=1`（带标注装饰螺纹，特征 Type 自动落 46/48/37/39）。
  - GB 螺纹孔创建瞬间底孔径为 0，必须同 op 内 `GetDefinition` → `AccessSelections(doc, empty_dispatch())` → 设 `TapDrillDiameter/ThruTapDrillDiameter` → `ModifyDefinition(d, doc, empty_dispatch())` → `ReleaseSelectionAccess` → `ForceRebuild3(False)`；不要显式设 `ThreadDiameter`。
  - 盲孔 `depth_mm` 必须大于 `thread_depth_mm`（两者相等会触发 SW2024 锥度坏分支：Rc3/8 切出 Ø43.688、dV=-71994.83）；参数层直接拒绝。
  - 实机验收（SW2024 SP0.1，走桥）：80×40×30 方块 M6 blind depth15/thread12 → `Type=46`、dV=-304.356、verify ratio 1.033；Rc3/8 blind depth15/thread14 → 名称 `3/8 Rc 螺纹孔1`、`Type=37`、dV=-3043.666、ratio 1.263。前端盖 V2.2：4×M6（depth21/thread12）dV=-1688.662、上下 Rc3/8 各 -3043.666；最终 1 实体 / 168062.751 mm³ / 44452.706 mm² / bbox 79×86×67 / treeNode 46 / 3 个 HoleWzd。
- `sketch_cleanup` 修复：SolidWorks 的 HoleWzd 顶孔子特征链只有 3D草图/剖面草/孔螺蚊线，不含孔位草图；孔位草图是紧挨在 HoleWzd 前的顶层 ProfileFeature。`_consumed_names` 现将 HoleWzd 前一张顶层草图记为已消耗，`sketch_cleanup{doc:"前端盖_v2.2",dry_run:true}` → `sketchCount:14 consumedCount:14 orphans:[]`。
- **JS 工具层同步（`sw_feat_hole_toolbox` / `_table`）**：`type` 枚举补 `tap` / `pipetap`，schema 新增 `thread_depth_mm` 并写清 `depth_mm`（底孔深）与盲孔必须 `depth_mm > thread_depth_mm`、`fallback` 对螺纹默认 false、`force_geometry` 对螺纹不支持；输出改走螺纹分支（底孔/螺纹深/底孔深、`孔位草图`、`threadProps` 从米换算 mm），自校验行改用 `verify.message`，修掉旧 `errorPct` 死字段。`sw_feat_hole_toolbox_table` 枚举补 `tap`；`packages/feature/index.js` 指南补该工具说明。
- **`feat_rename` 报错增强**：目标名含非法字符时在 `BAD_REQUEST` 文案里追加可直接照抄的安全名（如 `Rc3/8` → `建议→Rc3-8`）；所有目标名在写盘前整单预检，不会“合法那条先改、非法那条后炸”。
- **回归与前置校验**：
  - 新增 `scripts/smoke-hole-toolbox.mjs`（不连 SW，校验 schema / `thread_depth_mm` 透传 / 螺纹输出渲染 / table 枚举），并接入 `package.json` 的 `check`。
  - 新增 `scripts/regression_hole_wizard.py`（实机：80×40×30 方块 → M6 blind 15/12 `dV=-304.356` → Rc3/8 blind 15/14 `dV=-3043.666` → 等深保护 `BAD_REQUEST` 且几何不动 → 混合非法改名整单拒绝并带建议 → 合法改名 4 项 → `sketch_cleanup` `sketchCount=3 consumedCount=3 orphans=[]` → 终检 1 实体 / `92651.978 mm³` / 2 个 HoleWzd；临时件不保存关闭）。
  - 前端盖 V2.2 构建脚本 `build_front_cover_v22.py` 开头加 `preflight_names()`（28 个目标名一次性预检非法字符/重名），收尾 `sketch_cleanup` 由“放行 3 张 HoleWzd 孔位草图误报”收紧为“必须零孤儿”。
  - 实机验证（2026-12-21，桥 reload 后）：`smoke-hole-toolbox.mjs` PASS、`regression_hole_wizard.py` PASS、`golden-regression.ps1` 六步 PASS、`contract.py --check` OK。

## [未发布] 2026-12-21（补工具：`sketch_cleanup` 孤儿草图清扫 + `sketch_info` 草图回读）

新增 `packages/feature/py/ops_aux.py`（2 个 op，均只有 op、无 JS 工具，走 `sw_op`；桥 op 93 → **95**）。与另一路并行修的 `feat_delete`（在 `ops_feature.py`）互补，不重复定义。

- `sketch_cleanup {doc, dry_run?}`：清掉**未被任何特征消耗**的孤儿草图（`sketch_face` 成功、后续 `build` 失败留下的那类）。`doc` 必填（本 op 不在 doc_guard 写名单里，自己拦）。判据：`FeatureManager.GetFeatures(True)` 列顶层，顶层草图名不在任何顶层特征的子特征链（`GetFirstSubFeature` → `GetNextSubFeature`，60 步护栏）里即孤儿；删除走 `sw_com.rollback`（内部回读树校验），回 `orphans` / `deleted` / `remaining` / `volumeBeforeMm3` / `volumeAfterMm3` / `volumeDeltaMm3`。只支持零件（`GetType()!=1` 拒）。
- `sketch_info {sketch, doc?}`（只读）：回读一张草图的图元清单，排障用（回转跨轴 / 轮廓漂移 / 中心线位置）。每段 `from`/`to`（草图局部 mm，`_seg_endpoints_mm` 同源）、`lengthMm`、`construction`（`ConstructionGeometry`）、`rawType`（`GetType`）、`kind`（circle/arc/line/other，靠 `GetRadius`+`IsCircle` 推断，圆退化用弧长≈2πR 兜底）、`radiusMm`、`centerMm`（`GetCenterPoint2`）；整体回 `segmentCount` / `constructionCount` / `lengthMm` / `centerlines` / `bboxMm`（圆弧按 圆心±R 补全，避免整圆起=终缩水）。坐标是草图局部 mm，**没做** ModelToSketch 反变换（反变换要进编辑态拿 ActiveSketch，只读 op 不碰编辑态）。
- `feat_delete`（`ops_feature.py`，同日补的真删验收）：40×20×10 板 + 一张没人消耗的圆草图（`tree=21 sketch=2 modeling=5 vol=8000`）→ `feat_delete{names:["草图2"]}` 回 `removed:["草图2"] / blocked:[] / missing:[] / featureCountDelta:-1 / volumeDeltaMm3:0 / geom.ok:true`，再 inspect 得 `tree=20 sketch=1 modeling=5`、体积仍 8000；名字全不存在 → `NOT_FOUND`；不带 `doc` → `DOC_REQUIRED`（`feat_` 前缀走 doc_guard）。
- 实机验收（2026-12-21，SW2024 SP0.1，走桥 `/op`）：
  - `sketch_info{sketch:"草图13"}`（前端盖主孔回转草图）→ 11 段、constructionCount=1，centerline `[0,5]→[0,-70]` 认出；整圆段 `草图20` → `kind:"circle"`, `radiusMm:7.5`, `centerMm:[0,-49]`，bbox 由 圆心±R 补全为 `[-7.5,-56.5,7.5,-41.5]`；
  - `sketch_cleanup{doc:"前端盖_v1.SLDPRT", dry_run:true}` → `sketchCount:24, consumedCount:24, orphans:[]`（清理后的正式件全部被消耗，无孤儿）；
  - 写路径（dev 件 `测试_孤儿清扫测试_01`：40×20×8 板 = 6400 mm³ + 一张多余顶面草图）→ dry_run `orphans:["草图2"]` → 真删 `deleted:["草图2"]`，体积 6400 → 6400（Δ0），再调幂等 `orphans:[]`；`dev_close delete:true` 已清；
  - 错误路径：不带 doc → `BAD_REQUEST`（文案说明可加 dry_run:true）；`sketch_info` 指向实体特征 → `BAD_REQUEST：…不是草图（类型 ICE）`；不存在的草图 → `NOT_FOUND` 并列出可选草图名。
- 文档：`scripts/contract.py --sync` 后手补 README / TOOLS 的「只有 op」句与 SKILL.md op 速查（feat_delete / sketch_cleanup / sketch_info），`contract.py --check` → OK（88 工具 / 95 op / 只有 op 7）。

## [0.2.3] 2026-12-20（版本对齐 + 草图 op 迁回 core）

随五包统一 `0.2.2` → **`0.2.3`**。`ops_sketch.py`（`sketch_convert` / `sketch_offset`）与 `sketch_mirror` 已迁回 core `packages/core/py/ops_sketch.py`（JS 工具都在 core，op 留在本包会导致只装 core 缺 op）；本包 op 25 → **22**（`ops_mirror.py` 仅保留 `feat_mirror`），JS 工具仍 22 个。无其它功能变更。

## [0.2.2] 2026-12-20（草图补缺：`sketch_convert` 转换实体引用 + `sketch_offset` 等距实体）

新增 `packages/feature/py/ops_sketch.py`（2 个 op，桥 op 89 → **91**）。JS 工具 `sw_forge_sketch_convert` / `sw_forge_sketch_offset` 挂在 core 的 `lib/tools/sketch_extra.js`（与 `sketch_mirror` 同先例），对外注册工具 86 → 88（core 50 → 52）。

> 2026-12-20 后续归属修复：`ops_sketch.py`（`sketch_convert` / `sketch_offset`）与 `sketch_mirror` 已整体迁回 core `packages/core/py/ops_sketch.py`——三个 JS 工具都在 core，op 留在 feature 会导致只装 core 时缺 op。本包 op 25 → **22**（`ops_mirror.py` 只保留 `feat_mirror`），总数仍 91。

- `sketch_convert`：`ISketchManager.ConvertEntities()` 本机实测空转（返回 None、选择集不变、0 段；选面/选边都试过），真正生效的是 `SketchUseEdge3(Chain, InnerLoops)`（旧版 `SketchUseEdge2(Chain)` 仅作无 InnerLoops 时兜底）。`faces`=[面上一点 mm] 走 `Extension.SelectByID2("", "FACE", …)`，`edges`=[边附近一点 mm] 走 `Extension.SelectByRay(…, TypeWanted=1)`；`loops`=outer（默认 `(False, False)`：面→外边界 / 边→逐条 line / 混选亦可，实测边+面 → 5 段）/ inner（`(False, True)`：**只出内环**——带 Ø12 孔的前视面只出 1 段 ARC 37.7，不是 API 文档说的外环+内环一起）/ all（先外后内两次调用；转换成功后 SW 自己清空选择集，第二次必须重新选面）。**没选中目标也返回 True** → 判成功只看草图段数增量，`added<=0` 抛 `CONVERT_EMPTY`。起头三档：`sketch`（已有草图，含被「凸台-拉伸」消耗的草图1/2：选草图特征 `Select4` + `doc.EditSketch()`，实测可进、`ActiveSketch.GetName` 回草图名）/ `plane`（front/top/right/基准面真名：`select_plane` + `InsertSketch(True)`）/ `face_point_mm`(+可选 `face_normal`：`_sketch_face_core` 找面 → `Face.Select4` → `InsertSketch(True)`，直接落在实体面不建基准面）；`edit` 缺省=还原调用前编辑态（原不在编辑就退出、草图留树）。失败自动退出编辑态并回滚本次新建空草图；非草图态且选择为空时绝不调 `InsertSketch(True)`（会误建「基准面1」）。草图编辑态里 `SelectByID2 FACE` 只对与草图面平行/正对的面实测有效（垂直于草图面的顶面 3 个点全 False）→ 报错文案引导改给 `edges` 逐边选。
- `sketch_offset`：`ISketchManager.SketchOffset2(Offset, BothDirections, Chain, CapEnds, MakeConstruction, AddDimensions)`（单位米；先选源草图段 `Select4(True, dispatch)`，选中类型 10；空选返回 False 且不建段）。参数 `distance`(mm，可负)/`flip`/`both`/`chain`(默认 true)/`cap`(0/1/2)/`make_construction`/`add_dimensions`/`segments`(1 起序号，缺省=全部非构造线)/`sketch`/`edit`。实测语义（前视面 40×20 矩形等）：闭合环正数=外扩（+2 → 44×24；−2 → 36×16）；`both=True`（+1.5 → 43×23 与 37×17）；`chain=True` 选 1 段带整圈（+4 段）、False 只偏该段（+1 段）；`cap` 仅开放链：0 不封口、1 每端 ARC 弧长 π·d/2（d=2→3.14，d=3→4.71）、2 每端 LINE 长 d（d=2→2.0）；`MakeConstruction=1` 把**源图元**变构造线（产物仍是普通线）；转换出来的引用边（line/arc）可直接当源（r6 圆 +1 → 43.98 = r7）；多个闭合环同选各自等距；新段插在 `GetSketchSegments` 列表**前面**，别按序号认新旧。`added<=0` 抛 `OFFSET_EMPTY`。
- 实机验收（2026-12-20，SW2024 SP0.1；测试件 `测试_测试_草图转换等距_01_01`：60×30×10 板 + Ø12 圆柱合并成一实体，前视面带 Ø12 内环，体积 18678.584 mm³；走桥 `/op` 入口 `swj.SW`；验收后 `dev_close delete:true` 已清理）：
  - `sketch_convert{face_point_mm:[20,0,5], faces:[[20,0,5]], loops:"all", edit:true}` → 一步新建面上草图 `草图33`（`createdSketch:true`, `createdOn:"face@(20.00, 0.00, 5.00)"`），0 → 5 段（4 line 30/60 + 1 ARC 37.699），`lengthAfterMm=217.699`，`stillEditing:true`；
  - `sketch_offset{distance:2.0, edit:false}`（承接编辑态）→ 5 → 10 段（+5：外环 64×34 长 196 + 圆 r8 长 50.265），总长 217.699 → 463.965，退出后体积不变 18678.584；
  - `sketch_offset{sketch:"草图33", distance:-1.0}`（按名 `EditSketch` 进入）→ 10 → 20 段（+10），总长 899.363（四条环各内缩 1：62×32、58×28、r7、r5）；
  - `sketch_convert{plane:"front", edges:[[30,0,5],[0,15,5]]}`（`edit` 缺省）→ 新建 `草图34`、2 段 90.0 mm、退出；`sketch_offset{sketch:"草图34", distance:1.5, both:true}` → 2 → 6 段 270.0（31.5/61.5 与 28.5/58.5）；`cap:1, chain:false, segments:[1]` → +3 段（2 ARC 4.71 + 1 line）；`make_construction:true` → 源段 `ConstructionGeometry=true`、产物普通线（逐段 flags 核对）；
  - 错误路径：`NO_TARGET`（无起头）、`NO_SKETCH`（草图不存在）、`SELECT_FAILED`（点不在实体上）、`BAD_REQUEST`（序号越界 / distance=0 / loops=inner 无 faces）均为顶层 `code`；每次失败后 `ActiveSketch=None`、基准面仍 3 张、体积恒 18678.584。
  - 文档：`TOOLS.md`（88 工具 / 91 op + 2026-12-20 补注表）、`README.md`（52 / 88 / 91）、`docs/skills/sw-forge/SKILL.md`（op 速查 91、特征 25、草图小节补一段）同步；`docs/skills/sw-forge/NOTES-internals.md` 未动。

## [0.2.2] 2026-12-20（`feat_dome` / `feat_sweep_cut` / `cosmetic_thread` 注册成 JS 工具）

三个 op 早就在跑，但一直没有 JS 工具、只能 `sw_op` 裸调。本次在 `lib/tools/feature.js` 末尾补齐，feature 工具 19 → 22（桥 op 数不变）。参数键按 op 源码逐一核对，不做猜测。

- `sw_feat_dome`：`face_point_mm`（+可选 `face_normal`）/`height_mm`（必填 >0）/`reverse`/`elliptic`。**选面 mark 必须 1**（op 内已处理），否则静默空转、不报错也不变体积；判成功只能看 `featureCountBefore/After` 与体积差。
- `sw_feat_sweep_cut`：`profile` 或 `profile_type:"circular"`+`circular_diameter_mm`；`path` 给草图或「螺旋线N」（名字含螺旋线自动走 `REFERENCECURVES`）；`thin`/`thickness_mm`/`thin_type`、`merge_smooth`、`start_matching`/`end_matching`、`guides`（mark=8）、`twist`/`twist_angle_deg`。实体轮廓本机不可用（`SWEEP_CUT_NO_SOLID_PROFILE`），`removed_mm3`≤0 抛 `SWEEP_CUT_EMPTY`。
- `sw_feat_cosmetic_thread`：`edge_point_mm` + `size`（如 `M12x1.75`）+ 可选 `standard`/`standard_type`/`end_type`/`depth_mm`/`diameter_mm`/`note`；纯注解，体积与表面积不变。
- 实机验收（2026-12-20，测试件 80×80×10 方块 + Ø16×8 凸台）：`dome` 顶面 4 mm → `圆顶1`/`Dome`，特征 23→24，体积 65608.495→66044.157（+435.66）；`cosmetic_thread` 根部圆边 → `装饰螺纹线1`/`CosmeticThread`，GB 13 / 机械螺纹 / M12x1.75，体积不变；`sweep_cut` 右视 Ø3 圆 + 上视 X 向直线 → `切除-扫描1`/`SweepCut`，`selectionMarks{profile:1,path:4}`，切掉 **141.372 mm³**（理论 π·1.5²·40/2=141.37）。工具层另有 stub `call` 冒烟，覆盖 6 组入参的 payload 映射。

## [0.2.2] 2026-12-17（`feat_flex` Flex 特征：弯曲 / 扭曲 / 锥削 / 伸展）

新增 op `feat_flex`（`packages/feature/py/ops_feature.py`，注册进 `OPS`）+ JS 工具 `sw_feat_flex`（`lib/tools/feature.js`）+ `forge_mcp.py` 的 `sw_feat` op 枚举（`flex`）/ `_FEAT_OP`。桥 op 84 → **85**。

- 走 `FeatureManager.InsertFlexFeature`（17 参），必须先把实体 `body.Select(False, 1)` 选上，否则返回 None。
- 参数：`type` = bend(0) 折弯 / taper(1) 锥削 / twist(2) 扭曲 / stretch(3) 伸展（**SW API 文档把 1/2 写反**，实测 2 才是扭曲）；`angle_deg` 度（API 是弧度，op 内换算）；`bend_axis`（红 X）、`twist_axis`（蓝 Z，兼修剪面法向）、第三轴 = cross 自动算，两轴须正交；`pivot_mm` 缺省 bbox 中心；`left_trim_mm`/`right_trim_mm` 是修剪面到三重轴原点的距离（正数，0 会让 SW 返回 None）；`hard_edges` 默认 True。
- **缺省 trim = 实体沿 twist_axis 两侧到 pivot 的精确距离**，取 `IBody2.GetExtremePoint(±tan)`（返回米 → 转 mm）。不能用 `GetPartBox` 的 bbox 算：bbox 虚胖 ~0.0002mm（扭曲后 1000 → 1000.0002），拿它算 trim=500.0001 仍能出体积但 bbox 变 363.63×81.81×383.68。
- **bend 360° 对 trim 极敏感**（80×5×1000 直条 twist 180° 后 bend 360°，bend_axis [0,-1,0]）：trim=500 → V 405453.66 / bbox 363.12×80.85×383.03（= `莫比乌斯模板.SLDPRT` 最终环，逐位一致）；499.9999 / 500.001 → 6 面仍在（面积 172241mm²）但质量属性全 0 的坏壳；500.01 → 0；499.5 → V 404628.7、bbox 偏（362.8×80.88×385.8）。扭曲对 trim 不敏感（500 / 499.95 / 500.01 都是 V 405442.22）。
- 回包新增 `warning`：变形前有体积、变形后体积 0 时给出提示（`ok` 仍为 true，`message` 里带 ⚠）。
- 实机验收（2026-12-17，SW2024 SP0.1）：全自动（不传 trim）twist 180° → trim 500/500、V 405442.22、bbox 109.34×93.16×1000；再 bend 360° → trim 500/500、V 405453.66、bbox 363.12×80.85×383.03 = 模板。taper 20° → V 404061.5；twist 90° → V 400621.8；stretch 10° → V 422222.2、bbox 80×5×1055.56。错误路径：缺 angle_deg / angle 0 / 两轴平行 / trim ≤ 0 / type 不认识均 BAD_REQUEST。
- 没有「改已有 Flex 参数」的 API：SW 录制器只录到 `SelectByID2(...,"BODYFEATURE")` + `ActivateSelectedFeature`，面板改值不进宏。

## [0.2.2] 2026-12-16（`feat_pattern` 圆周阵列：失败自动重试 + 每次都清选择集）

背景：流水里今天 `feat_pattern` 26 成 / 12 败（32% 失败），12 次全是 `PATTERN_FAILED`。逐条比对参数发现**同一组参数在不同时刻一次空、一次成**（01:04:49 空 5874 ms → 01:09:03 成 11564 ms，args 完全相同；01:11:10 又空 814 ms），且失败后紧接着的几次更容易连续失败。根因是失败时直接 `raise`、**没有清选择集**：半套选择留给下一次，越试越脏；几何本身没问题。

- 选择 + 调用抽成 `_sel_seeds_and_axis()`，每次尝试都 `_clear_selection` 后重选母特征（mark=4）+ 参考轴（mark=1，append）。
- 失败自动重试 `attempts` 次（默认 3，`args.attempts` 可改，夹 1..5）；`finally` 里无条件清选择集，成功/失败都不把脏选择留给下一个 op。
- 回包新增 `patternAttempts`：`[{attempt, ms, ok}...]`。判读口径——第 2/3 次才成 = 上一步留了脏选择集；每次 3 s 以上才空 = 真几何自相交。
- 三次全空时按合计耗时给两条不同建议（< 6 s → 先 inspect 查编辑态；> 6 s → 减 count / 缩窄截面），保留原有的外接圆/周长/弧长诊断。
- 母特征选不中仍立刻抛 `SELECT_FAILED`（重试没意义）。
- 隔离单测 13 项全过（抖动两次后成功、三次全空的分支文案、attempts=1、attempts 乱填回落、选不中不调 SW、失败后清选择集）。
- **实机验收（2026-12-16，SW2024 SP0.1，Ø30×10 圆柱 + 1.3 宽通槽 + 基准轴1）**：
  ① 正常路径 count=60 一次即成，回包 `patternAttempts=[{attempt:1,ms:3003,ok:true}]`，ΔV=−2292.298 mm³（与改前同参同值，可复现）；
  ② 母特征已被「阵列(圆周)1」占用后再阵：三次全空、每次仅 121/143/181 ms，落"状态问题"分支；
  ③ 失败后 `inspect` 复测：1 实体 / 62 面 / 4528.032 mm³，与失败前完全一致，文档没被弄脏；
  ④ 宽 2.6 的槽（超过周长/count=1.571）在本机仍能阵列成功（SW 容忍重叠），说明"自相交"只对 V 沟这类截面成立，别一律套用。

## [0.2.2] 2026-12-16（环境变更：本机 Toolbox 已接通，`hole_std` 不再是唯一出路）

### 环境（不是代码改动）
- 本机 SW2024 的 Toolbox **注册表缺口已补齐**：`HKLM\SOFTWARE\SolidWorks\AddInsStartup\{ED78333F-D5DB-11d4-BD5A-00C04F019809}` 与 `{ED783340-…}`（补 `(默认)=1`）、`HKLM\SOFTWARE\SolidWorks\AddIns\{同两个}`（补无名默认值 + `Title`）；`C:\ProgramData\SOLIDWORKS\lang\chinese-simplified\swbrowser.sldedb` 已补。
- 结果：SW 启动后进程内可见 `swtoolbox.dll` / `swbrowser.dll` / `HARDWAREU.dll`（32.0.1.0004），**界面里的异型孔向导可用，GB 库齐全**。
- 因此 2026-12-11 判定「异型孔向导环境缺件」的前提**已不成立**——当时的结论（`GetFastenerTypes` 全 False、`HoleWizard5` 快速返回 None）应重测。

### 新增（2026-12-16 下半场）：`hole_wizard` / `hole_wizard_table` op
- **`packages/feature/py/ops_hole_wizard.py`**：封装 `FeatureManager.HoleWizard5` 异型孔向导。
  - 工具：`sw_feat_hole_toolbox`（主）/ `sw_feat_hole_toolbox_table`（查 GB 紧固件索引），注册在 `lib/tools/feature.js`。
  - 参数：`type=counterbore/countersink/hole`、`size=M3–M12`、`fit`、`fastener`、`end=through/through_both/blind`、`depth_mm`、`positions`、`face_point_mm`、`face_normal`、`through_dia_mm`/`cb_dia_mm`/`cb_depth_mm`/`cs_angle_deg`、`fallback`（默认 true）、`force_geometry`。
  - **自校验**：建完立刻量切除体积，与 GB 解析值比（量级比 0.5–2.0 倍；向导用 Toolbox 自己的表，与 `hole_std` 推荐值差 ~18% 属正常），不过就回滚向导特征 + 回落几何等效；回落复用 `ops_hole_std` 的 GB 表和画圆重试。
  - 已知坏分支直接跳过向导走几何等效：`type=hole`（HoleWizard5 返回 None）、`end=blind`（切出恒定 −22937 mm³ 量级）、`end=through_both`（恒定 −19194 mm³ 量级）。
  - 硬约束（改前先读）：`HoleWizard5` **正好 27 参**（少一个报「参数 20 类型不匹配」）；选择集只认 `EXTSKETCHPOINT` + `Point{n}@草图名`；GB 标准索引 13；紧固件索引硬编码（柱沉孔 361、锥沉孔 362、普通孔 355），`GetFastenerTypes` 一次性可用后恒 False 不依赖。
  - 实测（`hw_run5.py`，板 120×80×12）：M8 柱沉孔贯通 −1756.7（1.18 倍）/ 双孔 −3513.4；M6 锥沉孔贯通 −523.3（0.91 倍）；M6 普通孔回落 −410.5（0.0%）；盲孔回落（钳制沉孔深 ≤ 通孔深后待复测）；through_both 待复测。
  - 尚未做：重启桥走工具入口实测、`hole_wizard_table` 实测、文档收口、本地 commit。

### 待办
- ~~`HoleWizard5`（27 参）的索引测绘~~ → 已完成，见上。
- `hole_std`（自研几何等效，N 孔只多 2 个切除特征）保留作兜底，两者不互相替代。
- 待复测：盲孔回落（`cb_h=min(cb_h,depth)` 钳制）、`through_both` 跳过向导、桥重启后的工具入口。

> ⚠️ 判定 Toolbox 加载与否只看进程模块（`swtoolbox.dll` / `swbrowser.dll`）。`sw.GetAddInObject` 在模块已加载时**仍会抛 `ELEMENTNOTFOUND`**（2026-12-16 实测假阴性），不能当判据。

## [0.2.2] 2026-12-16（`sweep_cut` 选择 mark 修正：轮廓 1 / 路径 4）

### 修复
- **`sw_com.sweep_cut` 按 mark 分槽选轮廓/路径**：轮廓 `mark=1`、路径 `mark=4`（引导线 `mark=8`）。
  实测（零件2，9 组 mark 组合枚举）：右视基准面上的竖线路径（**不经过轮廓**）只有 mark(1,4) 能建出
  `SweepCut`，其余 8 组 `InsertCutSwept5` 全部返回 None、`GetLastFeatureAdded` 停在草图上。
  旧实现 profile/path 都 `mark=0`，靠几何自动归类——路径正好穿过轮廓尖点时能成
  （v8 的前视面路径 x=14.3），路径在右视面（过主轴、不过轮廓）时一律静默失败。
  → 现在先试 (1,4)，没建出特征再退回旧的 (0,0) 兜底（保「螺旋线 + 圆形轮廓」老链路）。
  回包新增 `selectionMarks: {"profile":1,"path":4}`。
- 连带效果：`knurl_v9.py` 全流程一次过：旋转1 V=10240.964 → 倒角1 V=10114.672 →
  切除-扫描1 去料 4.697 → 镜向1 ΔV=−4.697 → 阵列 60 份 V=9665.952（v8 对账 9665.950）→ 黄铜 → 装饰螺纹线1 → 存盘。

## [0.2.1] 2026-12-16（镜像面预检 + 阵列诊断 + 装饰螺纹线 `cosmetic_thread`）

### 新增
- **`cosmetic_thread` 新 op**（`packages/feature/py/ops_cosmetic.py`）：给圆边加装饰螺纹线（牙线标注），
  走 `IFeatureManager::InsertCosmeticThread3(Standard, StandardType, Size, Diameter, EndType, Depth, Note)`。
  参数：`edge_point_mm`（圆边上一点，mm）/ `standard`（GB 默认=13、ISO=8 …）/ `standard_type`("机械螺纹") /
  `size`("M12x1.75") / `diameter_mm`（缺省从 size 解析）/ `end_type`(through=2 默认) / `depth_mm` / `note`。
  实测：`{"edge_point_mm":[6.1,20,0],"size":"M12x1.75"}` → `装饰螺纹线N`、`GetTypeName2=="CosmeticThread"`。
  注解特征：挂「注解」文件夹下、顶层 FirstFeature 链看不到（用 `FeatureByName` 找）；`GetDefinition()` 回读不了参数；
  体积/表面积不变。之前 `thread` op 只沿 Z，回转轴为 Y 的件无入口 → 本 op 补上缺口。
- **`feat_mirror`（特征镜像档）镜像面预检**：
  - `about` 增加实体平面写法 `{"face_point_mm":[x,y,z]}`（mm，面上一点，走 `_select_face_at`，mark=2）。
  - 基准面不过质心 → 抛 `SUSPECT_PLANE`（列过质心的候选；默认容差 `max(0.05 mm, 外廓×1%)`；
    `centroid_tol_mm` 可调；`force:true` 跳过）。滚花螺母实测：上视基准面离质心 8.38 mm 被拦，前视/右视过质心。
  - 体积没变 → **回滚**新建的「镜向N」（`sw_com.rollback`）并抛 `MIRROR_EMPTY`；外层 `ok:false`
    （旧实现回 `{"ok":false}` 在 data 里、外层仍 ok:true）。
  - 正常回包新增 `newMirrors`；`volumeDeltaMm3` 照旧（Ø20 圆柱+r1.5 偏心孔 绕右视镜像 ΔV=−141.372）。
  - `feat_mirror`（实体镜像档）同样收 face 写法 + 同一预检。
- **`feat_pattern`（circular）**：回包新增 `volumeBeforeMm3 / volumeAfterMm3 / volumeDeltaMm3`；
  `FeatureCircularPattern4` 返回空时抛 `PATTERN_FAILED` 带人话诊断（外接圆 Ø / 周长 / 每份弧长 + 自相交原因，
  附滚花螺母实测：Ø30 排 60 份，口宽 1.30 成、2.26 空，45/55 可成）；体积没变时回包带 `warning`。

### 更正（推翻旧结论）
- `feat_sweep_cut` 的 `twist` 不是"SW 忽略"：用户手工把路径草图从**前视基准面**改到**右视基准面**（过主轴的竖线）后，
  同一个 `twist=8, twist_angle_deg=30` 的切除-扫描立刻出真螺旋菱形滚花（V=9665.950）。
  之前"体积零变化 = twist 无效"是路径草图偏轴（x≈14.3 切线）造成的。

---
## [0.1.6] 2026-12-16（多边选择：倒角/圆角一次吃下多条棱边）

### 新增
- `_pick_edges_by_ray(..., append=)`：可选追加模式。`append=True` 时不清选择集、
  `SelectByRay` 传 `Append=True`，只统计**本次新增**的那几条边（`before+1 … total` 区间）。
- `feat_pick` 新增 `edges:[{origin_mm,direction_mm,radius_mm}, …]`：多条射线累成一份选择集，
  回包 `op=pick_edges` + 每条边的中点/长度。
- `feat_chamfer` / `feat_fillet` 新增 `edges:[…]`：**op 内部自己选边，再发一次
  `InsertFeatureChamfer` / `FeatureFillet3`**，特征树里只出一个「倒角1」而不是每个棱边一个。
  给了 `edges` 但一条边都没打中时直接抛 `NO_EDGE`，不再静默拿空选择集去倒角。
- JS 工具 `sw_feat_pick` / `sw_feat_chamfer` / `sw_feat_fillet` 的 schema 同步加 `edges`（+`radius_mm`）。

### 为什么需要
- 2026-12-16 用户指出滚花螺母的 4 条 1 mm 倒角被做成了 `倒角1..倒角4`，**特征树冗长、宽度没法统一改**。
  根因是工具侧没有"多条边一次选"的口：`_pick_edges_by_ray` 每次都 `ClearSelection2`，
  于是只能一条射线一个特征。

### 待实机验证
- 多边 `InsertFeatureChamfer`（外圆上下棱 + 孔口上下共 4 条圆边）是否一次成型、宽度是否一致；
- 圆边（闭合边）走 `_edge_span_mm` 拿不到中点（无端点顶点），回包 `edges[].mid_mm` 为 None，属已知表达缺口。

---

## [0.1.5] 续 · 2026-12-14（`feat_draft` 中性面可点选、NO_FACE 报候选面）

### 新增
- `feat_draft.neutral` 现在也收 `{"point_mm":[x,y,z], "normal":[nx,ny,nz]}`：走 `_find_face` 定点选面，
  `normal` 可省。以前只收六向别名（bottom/top/front/back/left/right）且内部按**面积最大**取一张，
  同一方向有多张面时只能靠面积蒙。
- `_face_by_dir` 的 `NO_FACE` 报错带上零件里最大的 6 张面（法向 + 面积），并提示"若目标是已被 union
  吃掉的端面，改用 faces 逐面选，或调特征顺序让它先存在"。

### 为什么需要
- #4 手轮踩过：辐条压进轮毂后根面被 union 吃掉，`feat_draft {neutral:"left"}` 直接报
  `NO_FACE`「没有法向朝 left 的面」，回包没有任何线索，只能靠猜该改哪个特征顺序。
- 同一方向可能同时存在轮毂端面（大）和辐条端面（小），按面积取最大会选到错的基准面，
  拔模数值看不出来（体积只差一点点），要事后量端面面积才发现。

### 实机验证（SW2024 SP0.1，2026-12-14）
| 用例 | 结果 |
|---|---|
| 40×40×10 方块，`neutral:{"point_mm":[0,0,0]}` + `faces:"vertical"` 5° | 特征 `拔模1`（Draft），4 张面，V 16 000 → **16 710.115**（解析 16 710.2，−0.0005%），bbox 41.7498×41.7498×10 |
| 同件再来一次 5°（底面为中性面） | `拔模2`，V → 18 171.168，bbox 43.4995×43.4995×10 |

---

## [0.1.5] 续 · 2026-12-14（`feat_pattern` 圆周阵列支持多特征）

### 新增
- 圆周阵列新增 `features:[名字…]`：除 `feature` 指定的母特征外，其余特征也以 `mark=4` 追加进选择集，
  一次阵列带走「拉伸 + 拔模」这类"修饰特征依附母特征"的组合。

### 为什么需要
- 只选母特征时会漏掉修饰特征：#4 手轮（轮缘/3 辐条/轮毂）实测，`凸台-拉伸1` 单特征 3×120° 阵列后
  体积 276 662.9 mm³，等于只多了 2 根**未拔模**的辐条（理论应为 3 根带拔模，差 2×一个梯形辐条）。
- 拔模也不能单独当种子：它不产生新的面，阵列它只会试图把同一组面再拧一次。
- 补 `features` 后同一件重跑：阵列后 220 243.5 mm³（rim 175 929.2 + 3×带拔模辐条），补轮毂后
  283 699.2 mm³（理论 283 121.1，+0.20%），实体 1，bbox 220×220×40。

### 实机验证（SW2024 SP0.1，2026-12-14）
| 用例 | 结果 |
|---|---|
| Ø220×14 轮缘 + 12×14×72 压入式辐条，3° 拔模，`features:["凸台-拉伸1","拔模1"]` 3×120° | 体积从 190 700.6 → 220 243.5（三根都带拔模），实体 1 |

---

## [0.1.5] 续 · 2026-12-14（`feat_pattern` 线性方向不再写死 X）

### 修复
- 线性阵列的方向以前是硬编码的：只枚举 `y/z` 相同、`x` 跨度 >5 mm 的直边。绕 Y 或 Z 排布的件无路可走
  （`direction_name` 也救不了，它只传名字，边还是要按 X 挑）。
- 新增 `axis`：`"x"`/`"y"`/`"z"`，或三分量向量（取绝对值最大的分量作主轴）。选边条件与"取正方向"都按该轴走，
  错误信息也改成报轴名。
- 圆周阵列的 `axis` 语义不变（参考轴名）；不给时仍优先自动建 Z 轴（右视 × 上视）。

### 实机验证（SW2024 SP0.1，2026-12-14）

| 用例 | 期望 | 实测 |
|---|---|---|
| 100×20×10 板，Ø6 通孔，线性 4×20 沿 X | 18 869.027 | **18 869.027**（+0.000%） |
| 40×40×10 板，Ø8×5 凸台，线性 3×10 沿 **Y** | 16 753.982 | **16 753.982**（+0.000%） |
| Ø80×10 盘，Ø8 通孔在 R25，圆周 4×90°（自动 Z 轴） | 48 254.863 | **48 254.863**（+0.000%） |

---

## [0.1.5] 续 · 2026-12-13（`feat_pick` 支持多面累加）

### 新增
- `feat_pick` 新增 `faces:[{point_mm,normal}, ...]`：第一张不追加、其余 `append=True`，
  回包 `op=pick_faces` / `selected` / `faces[]`。旧的单面调用（`point_mm` / `normal`）行为完全不变。
  用处：抽壳、拔模这类"要移除/作用多个面"的特征此前无路可走（原实现开头就 `clear_selection`）。

### 实机验证（SW2024 SP0.1，2026-12-13）
- 三通管三个端面一次选中：`selected=3`，每面 537.21 mm²（π(30²−27²)=537.21，正好 3 mm 环）。
- 60×40×20 方块选「顶面 + 右侧面」→ `feat_shell 3` 生成「抽壳1」（type=`Shell`），体积 48 000 → 15 054。
- **反面例子**：对已经挖空的 Ø60/Ø54 薄壁三通再抽壳，`feat_shell` 回 `ok:true` 但特征树里**没有** Shell 特征
  （薄壁再薄壁退化）。`feat_shell` 的 ok 恒真、不校验，判成功必须 `inspect` 看树，别信回包。

---

## [0.1.5] 续 · 2026-12-13（新增投影曲线与分割线，已实机验证、待用户验收）

### 新增
- `sw_feat_project_curve` → `feat_project_curve`：`IModelDoc2.InsertProjectedSketch2(Reverse)`。
  两种模式：`sketch`+`sketch2`（两草图求交）与 `sketch`+`face_point_mm`（草图投到面）。
- `sw_feat_split_line` → `feat_split_line`：`IModelDoc2.InsertSplitLineProject(IsDirectional, FlipDir)`，
  Mark 配方 草图=4 / 面=1。

### 实机结果（SW2024 SP0.1，零件8）
- 投影曲线：前视 100×40 矩形 × 右视 60×60 矩形 → 特征「曲线1」，类型 **`RefCurve`**，特征数 +1。
- 分割线：60×20 草图投到 z=40 顶面 → 「分割线1」，类型 `PLine`，**面数 6→7**，体积 160000 mm³ 不变（100×40×40）。

### 三个坑（都已修）
1. **按类型判成功会误报**：投影曲线在树里的类型是 `RefCurve`（名字叫「曲线1」），
   不是 `ProjectedCurve`。旧写法 `"Project" not in kind → 报错` 会在成功时抛 PROJECT_FAILED。
   现在只拦"返回草图/轮廓"这种没建成的情形，并用特征数增量二次确认。
2. **草图会被占用**：被投影曲线用过的草图，第二次再传进投影会 `SELECT_FAILED`
   （SW 把它标成已使用；树里仍可见，容易误判"没建上"）。要新的草图。
3. **Mark=1 的面选不上**：`face.Select2(True, 1)` 对箱体顶面返回 False。
   可用路径是 `doc.Extension.SelectByRay(x,y,z,dx,dy,dz,r,2,True,1,0)`——第 10 参就是 Mark。
   `sw_com._pick_by_ray` 已加 `mark` 参数（默认 0，向后兼容），op 内先试 Select2、失败退回射线。

### 修复（2026-12-13 二次复验，草图→面探针查出）
1. **`_find_face` 返回 dict，调用方当 `IFace2` 用**：`feat_project_curve` 与 `feat_split_line`
   都直接把返回值传给 `Select2/Select4`，触发 AttributeError 被 `except` 吞掉 →
   `feat_project_curve` 的草图→面**恒报 `SELECT_FAILED：选不中目标面`**；
   `feat_split_line` 也走不到真面，只因后面有 `_pick_by_ray` 兜底才"看起来能用"
   （回包 `methods` 恒为 `SelectByRay` 即此故）。现改为 `face = found["face"]`。
2. **`InsertProjectedSketch2` 返回值不可信**：曲线已建成时也出现过返回 None（旧逻辑据此
   误报 `PROJECT_FAILED：投影曲线没生成`）。成败改由特征树自证——特征数增量 ≥1 且末特征
   不是草图/轮廓（本机为 `曲线1`/`RefCurve`）；`reverse=true` 反向落空时增量 0，照常报错。

### 未验证
- 草图→面的**几何真值**（曲线是否精确落在目标面、Δ 数值）仍未取到：
  `RefCurve` 上 `GetBox` 报 com_error、`GetCurves`/`GetBodyBox` 不可用，STEP 导出不含参考曲线。
  待用「目标面建草图 + ConvertEntities 读圆心」或「分割线面数增量」补齐。
- `InsertProjectedSketch2` 在新版 API 文档里标为 Obsolete（替代为 `IProjectionCurveFeatureData`），
  本机 SW2024 COM 仍可调用；将来换版本要重新验。

### 计数
桥合并 op 56 → 58（`feat_project_curve` / `feat_split_line`），对外工具 53 → 55（`sketch_mirror`/`feat_mirror` 只有 op、没有 JS 工具，不计入）。

## [0.1.5] 续 · 2026-12-12（修 helix 三个 bug：定义枚举、参数错位、假删除）

### 怎么发现的
实机建「紧箍咒」（前视基准面上的平面涡状线 + 镜像）时，`feat_helix` 走不通：
传 `height_type=2` 想要"螺距+圈数"，结果被当成"高度+螺距"；锥度角被塞进起始角位；
涡状线（定义 3）根本没有入口。最后只能绕过插件、直接 `inserthelix` 手搓。

### 根因（三条，均已用 `SolidWorks.Interop.swconst.dll` 反射核对）
1. **`HELIX_HEIGHT_TYPES` 把 0 和 2 写反，且缺 3**。真值：
   `0=swHelixDefinedByPitchAndRevolution`、`1=HeightAndRevolution`、
   `2=HeightAndPitch`、`3=Spiral`。旧表 `0=height_pitch / 2=pitch_rev` 正好对调。
2. **`InsertHelix` 实参错位**。真实签名
   `(Reversed, Clockwised, Tapered, Outward, Helixdef, Height, Pitch, Revolution, TaperAngle, Startangle)`
   —— 第 3 参是"**是否带锥度**"不是"锥度朝外"，第 4 参才是"锥度朝外"，
   第 9 参是锥度角、第 10 参是**起始角**；旧代码把 `0.0` 放第 9、`radians(taper)` 放第 10，
   等于起始角恒 0、锥度角恒 0（且"朝内/朝外"两个开关被当成布尔位互相覆盖）。
3. **`sw_com.rollback()` 报删未删**。`EditDelete` 在"没真选中"时不抛异常、只弹
   「无任何一个所选的实体可被删除」并空跑，旧代码照样把名字记进 `removed`，
   于是回包说删了、树里还在（本次踩到 草图2 / 草图5 两次）。

### 修法
- `HELIX_HEIGHT_TYPES` 按真实枚举重排，补 `3: "spiral"`；`_helix_numbers()` 四个分支
  与报错文案同步（0 要 pitch+rev、1 要 height+rev、2 要 height+pitch、3 要 pitch
  [rev 缺省 1]），涡状线的 `height_mm` 只作回包可读量、不参与求解。
- `InsertHelix` 按真签名重排实参：`Tapered = bool(taper_angle_deg or taper_outward or taper_inward)`、
  `Outward = taper_outward`、第 9 参 `radians(taper_deg)`、第 10 参 `radians(start_deg)`。
- 新增入参 `start_angle_deg`（涡状线做左右对称常用 180），回包补 `heightTypeName` / `startAngleDeg`。
- `feature.js` 的 `sw_feat_helix` schema 同步：`height_type` 加 `enum [0,1,2,3]` 与正确描述，
  补 `start_angle_deg` / `taper_outward` / `taper_inward` 三个参数声明。
- `sw_com.rollback()` 改为**逐步回读特征树校验**，`find_feature(name) is None` 才记进 `removed`；
  删前 `_select` 失败直接跳过，删后 `_clear_selection`。

### 兼容性
`height_type` 默认值仍是 0，但 **0 的语义从"高度+螺距"变成"螺距+圈数"**——
这是修 bug 的必然结果，写死 `height_type=0` + `height_mm/pitch_mm` 的老调用会报
`BAD_REQUEST`（缺 `revolutions`）。`ops_thread.py` 里的 `_feat_helix()` 用
`InsertHelix(..., 0, ...)` 且同时给齐 height/pitch/rev，三者自洽，**无需改**，已回归确认。

### 实机验收（2026-12-12 19:51，本机 SW2024，跑的是 repo 新版而不是运行副本）
测试件建完即丢（不存盘），回读 `IHelixFeatureData` 真值：

| 用例 | 入参 | 回包 | 特征数据回读 |
|---|---|---|---|
| 涡状线 | `height_type=3, pitch=4, rev=4, start=180` | spiral / 螺距 4 | `DefinedBy=3, Pitch=4.0, Revolution=4.0, StartAngle=180°` |
| 螺距+圈数 | `height_type=0, pitch=5, rev=3, clockwise` | pitch_rev / 高 15 | `DefinedBy=0, Pitch=5.0, Revolution=3.0, Height=15.0, Clockwise=true` |
| 老写法 | `height_type=0, height=16, pitch=4` | 明确 `BAD_REQUEST`（不再悄悄算错） | — |
| `rollback` | 删一张草图 | `removed=['草图4']` 且树里真没了 | — |
| `rollback` 空跑 | 桩：EditDelete 无效果 | 返回 `[]`（旧的会报已删） | — |

另有离线单测 10/10 过（4 个分支的数值 + 3 类非法入参），`node scripts/check-syntax.mjs` 55/55 过。

### 未修（留给下一版，有实测证据）
- **曲线件不能走特征镜像**：`InsertMirrorFeature2` / `InsertMirrorFeature` 对
  helix/spiral 试过 15+ 次选法全部返回 None，且会让 SW 把该涡状线**静默重解成默认参数**
  （实测跳到 螺距 24 / 1 圈 / 270°）。要左右对称只能走草图路线——`sketch_mirror`
  （4611a2f 已提交）的「转换实体引用 + SketchMirror」就是这条；本次建模是等价的手搓脚本，
  属绕路不是缺口。仍建议把 `feat_mirror` 改成"没新特征就报错"，别静默 None。
- `IHelixFeatureData.StartingAngle` 经 `ModifyDefinition` **改不动**（回读仍是旧值），
  改起始角只能删掉重建；本版有了 `start_angle_deg` 入参，可直接建时给对。

## [0.1.5] - 2026-12-11（实体螺纹：`thread` / `thread_table`）

### 根因记录（牙型画反，别再犯）
首版把外螺纹「槽」的上下宽画反（0.1875 / 1.25），等于在 φ10 圆柱上切了一圈**上窄下宽的尖 V 槽**：
体积偏小 11%、牙顶成尖脊、等效牙深反解出 1.18 mm（设计 0.92）。正确关系是——
外螺纹槽**大径处宽、向里收窄**（槽口 = P − 牙顶宽 = 0.875P，槽底 = P − 牙底宽 = 0.25P），
内螺纹正好相反（牙在孔壁上，槽向外收窄）。

### 新增
- `thread`（对外工具 `sw_feat_thread`），`mode` 二选一：
  - `external`：毛坯 Ø(d−cl) × L 圆柱 + 螺旋牙槽扫掠切除，1 个切除特征；
  - `internal`：底孔 Ø(d1+cl) 贯通 + 逐孔螺旋牙槽切除，共 1+n 个切除特征。
- `thread_table`（对外工具 `sw_feat_thread_table`）：GB/T 197 内置 10 档（M3–M12 粗牙 + M8×1 / M10×1.25 / M12×1.25 细牙）。
- `fit_clearance_mm`（默认 0.15，面向 3D 打印）：牙型整体沿径向偏移 ±cl/2，
  外螺纹缩毛坯、内螺纹放大底孔，两件配合总间隙 = cl；给 0 即退化为公称紧配。
- 回包附 `geometry`（d/d2/d1/d3、毛坯/底孔径、牙深、槽口宽、牙顶宽）、`features`、`dfmHoles`。

### 实机验收（M10×1.5，L=20，cl=0.15）
| 件 | 实测体积 | 解析体积 | 偏差 | 切除特征 |
|---|---|---|---|---|
| 外螺纹轴 | 1251.694734 | 1248.487 | +0.257% | 1 |
| 30×30×20 板内螺纹孔 | 16610.948437 | 16607.385 | +0.022% | 2 |

外螺纹耗时 9.3 s / 内螺纹 8.8 s；金样本新增 G15 / G16，全量 **16/16 PASS，83.4 s**。

### 复用到的三条本机硬约束
1. `SketchManager.CreateLine` 拒绝 <1 mm 线段（0.6 mm→None）→ 牙型 10× 作图 + `SketchModifyScale(0.1)` 缩回；
2. `InsertCutSwept4` 必须给满 19 参（照 `InsertProtrusionSwept4` 的 11 参写法会抛「非选择性的参数」）；
3. 轮廓面必须过螺旋线起点且垂直曲线（`plane_on_curve`），且大径以上要留**竖直**延伸 0.6 mm，
   顺牙侧角外延会让相邻两圈槽在体外合并成一条连续环槽。
   另：`feat_helix` 在 `sketch` 模式下不回 `startPointMm`，起点需由草图变换自算。

### 第四条：内螺纹槽底不能窄过 ~0.35 mm（`dbg12.py`）
试过把内螺纹牙型整体径向平移 cl/2、牙深做成与外螺纹恒等 0.92，结果 `InsertCutSwept4` 返回 None。
消融（板 30×30×20 / 底孔 Ø8.526 / P1.5，只动深度与槽底宽）：

| 变体 | 牙深 | 槽底宽 | 结果 |
|---|---|---|---|
| V1 | 0.737 | 0.4615 | OK，切除 247.2 |
| V2 | 0.920 | 0.2501 | **FAIL** |
| V3 | 0.920 | 0.4615 | OK，切除 313.8 |
| V4 | 0.850 | 0.3302 | **FAIL** |

病根是**槽底宽**不是深度。所以内螺纹牙深必须由底孔决定（底孔 = d1+cl，
牙根自然停在公称大径 d 上，M10×1.5+0.15 时牙深 0.737，比外螺纹浅 0.18）——
这也正是 GB/T 197 的内螺纹口径，不是妥协。
配合后的径向间隙：牙顶/牙根 0.075（= cl/2，符合设计），牙底/牙顶 0.258（啮合高度 0.662，3D 打印够用）。

### 第五条：op 模块之间不能互相 import（装机才暴露）
`forge_server.load_ops` 用 `spec_from_file_location` 逐个加载 op 文件，**不把各包的 `py/` 目录
注册进 `sys.path`**（`SW_FORGE_OP_PATH` 只用于发现文件）。所以 `ops_thread.py` 里
`import ops_feature` / `import ops_doc` 在探针里能过（探针自己插了 sys.path），一装机就
`ModuleNotFoundError: No module named 'ops_feature'`，整个包 2 个 op 静默丢失。
现改为自包含：螺旋线用 `IModelDoc2.InsertHelix`（10 参全 double，米/弧度）自己建，
基准面直接调 `sw_com.plane_on_curve`。**新 op 一律只依赖 `sw_com` 与 `sw_forge_runtime`。**

## [0.1.5] 续 · 2026-12-11（标准孔路线 B：`hole_std` / `hole_table`）

### 背景（为什么不走 HoleWizard5）
本机 SW2024 的异型孔向导**环境缺件**，实测证据链：
- `GetHoleStandardsData` 能读出标准表，`GB` 的标准索引 = 13；
- `GetFastenerTypes` 对 GB / ANSI Inch / ANSI Metric / ISO / DIN **全部返回 False**；
- `GetFastenerTableTypes("GB", 0..3)` 全 False；
- `HoleWizard5`（27 参）在 6 个可用孔类型档位 × 2 种选择顺序下**全部返回 None，且只耗 0.1 s**（快速失败）；
- 选择集已排除嫌疑：草图点 True、面 True、`GetSelectedObjectCount2(-1)` = 2；
- 根因：Toolbox add-in 未注册（注册表 Addins 仅 5 项，无 Toolbox），但 `C:\ProgramData\SOLIDWORKS` 与 `SwToolbox.dll` 都在。

强挂注册表属高风险动作（破解版易状态漂移），改为**几何等效路径**，精度已在 M6 柱形沉孔验收：
解析切除 1049.1663 mm³ → 板 48000 实测 46950.8337，偏差 −0.0000%。

### 新增
- `hole_std`（对外工具 `sw_feat_hole_std`）：GB/T 70.1 柱形沉孔 / 光面通孔。
  - 规格表 M3–M12：通孔径三档（close/medium/loose，走 GB/T 5277），沉孔径 D 与沉孔深 h 按螺钉头 dk/k 加余量；`through_dia_mm` / `cb_dia_mm` / `cb_depth_mm` 可覆盖。
  - **多点批处理**：所有通孔圆同一张草图一次 `through_all`，所有沉孔圆第二张草图一次定深 h → 1 孔与 10 孔都只多 **2 个切除特征**。
  - 特征命名带标准与规格（`Ø6.6通孔-GBT 70.1-M6` / `Ø11沉孔深6-GBT 70.1-M6`），回包附 `dfmHoles`（id/直径/深度）可直接喂 `dfm_review`，补 `holesAuto=0` 的短板。
  - 沉孔草图锚点会自动沿 x/y 平移重试，避免面心落在刚切掉的通孔里导致选面失败。
- `hole_table`（对外工具 `sw_feat_hole_table`）：整表吐出规格，供前端/文档/校验。
- **孔草图直径标注下沉（2026-12-11，G13/G14/G18/G19）**：`hole_std` 新增 `autoDimension`（默认 `true`），通孔/沉孔草图切除后自动 `AutoDimension2` 补直径驱动尺寸并置 `MarkedForDrawing`，回包 `dimensions`（每条含 created/existing/error）；调用方无需再在外部补标。几何不变，G13/G14 体积与耗时无实质变化。
- **GB/T 70.3 锥形沉孔（2026-12-11，G19）**：`type=countersink`，默认 90° 锥角；顶面大圆 + 拔模切除（拔模角=总锥角一半，90°→45°），`cs_dia_mm`/`cs_angle_deg`/`cs_depth_mm` 可调。锥深缺省按 `h=(D-d)/2/tan(angle/2)` 使锥底恰好收至通孔；规格表补 GB/T 70.3 M3–M12 的头部理论大径 `dk_theory` 与头高 `k`。G19（M6：Ø6.6 通孔 / Ø13.44 90° / 深 3.42）实测 45457.836 mm³，与解析一致（0.0000%），切除特征仍为 2 个。

### 实测（2026-12-11）
- G13：60×40×20 板 + 3×M6 medium 柱形沉孔 → V=44852.501152（解析同值，Δ 0.0000%），切除特征 2 个，孔 tool-call 内耗时 4.7 s；
- G14：60×40×20 板 + 2×M8 loose 通孔（Ø10）→ V=44858.407（解析 48000−2·π·25·20），切除特征 1 个；
- 全量 G01–G14：**14/14 PASS，总耗时 64.8 s**，无遗留文档。
- 桥 op 总数：46 → **48**（core 22 / feature 11 / surface 6 / mesh 4 / param 5）。

## [0.1.5] 续 · 2026-12-10（螺旋线 feat_helix）

### 修复（线性阵列 `feat_pattern` 288 s → 0.73 s，2026-12-10）
金样本 G11 逼出来的两处顺序问题，改的都是"什么时候读/什么时候选"，语义不变：
- **先枚举边，再选种子**。原实现 `_clear_selection` → `seed.Select2(False,4)` → 才
  `GetBodies2()`/`GetEdges()` 找方向直边，正好踩中"选完对象再读树"的阻塞：
  3 孔阵列一路 288 s。调换后枚举 14 条边 0.18 s、阵列调用 0.24 s、整体 0.73 s。
- **种子就是最后一个特征时别读树**。`_find_feature` 读全树实测 81 s；先用
  `Extension.GetLastFeatureAdded` 取名字比对，命中就直接用，失败再退回全树查找
  （"刚建完特征就阵列"这个最常见的场景从此不进读树路径）。

实测：40×40×20 盒 + front 面 Φ10 通孔（-12,0）+ 阵列 3 份间距 12 →
V=27287.611020（理论 32000−3×π×25×20），误差 0.0000%。
注：这条例仍要 101 s，瓶颈是通孔切除本身（`FeatureCut4` through_all 约 100 s），不是阵列。

### 新增
- `feat_helix`（对外工具 `sw_feat_helix`）：螺旋线/涡状线曲线特征。
  - 入口两种：给 `diameter_mm`+`plane` 自动画圆草图，或直接给已有圆草图 `sketch`。
  - `height_mm` / `pitch_mm` / `revolutions` 三个量按 `height_type` 取两个：
    `0`=高度+螺距（默认）、`1`=高度+圈数、`2`=螺距+圈数，未参与的那个自己算出来回包。
  - 另有 `clockwise`（左旋）、`reversed`、`taper_angle_deg`。
- 新增 `_helix_numbers`（参数补齐）、`_select_sketch`（SelectByID2 空 Callout 选草图）、`_part_box_mm`（曲线件包围盒）。

### 实测（本机 SW2024）
- 直径 20 / 高 50 / 螺距 10 / `height_type=0` → `螺旋线/涡状线1`，类型 `Helix`，圈数算得 5。
- 直径 30 / 螺距 8 / 4 圈 / `height_type=2` → 高 32.0，包围盒 Z 向 32.000 mm 吻合。
- 单次调用 55–67 s；螺旋线之后再建草图原为 278 s，2026-12-10 修掉读树阻塞后降到 **0.05 s**。

### 补充（2026-12-10 晚）
- 回包新增 `startPointMm`：自建圆草图时用草图 `ModelToSketchTransform` 反算"起始角 0 那个点"的模型坐标。
  实测 Φ20 在上视面 → `[10.0, 0.0, 0.0]`，直接喂 `sw_forge_ref_plane(curve=…, point=startPointMm)`
  就能拿到垂直轮廓面（配合 `sweep` 即真弹簧/螺纹，V=2248.45 / 理论 2248.61）。
- `sw_com.sketch()` 回包同时带 `transform`（16 double）与 `originMm`。

### 坑（写进 docstring 了）
- **曲线件没有实体，`GetMassProperties2` 直接 `COM_NULL`**，别用 `geometry_snapshot` 验收，改用 `GetPartBox`。
- `GetPartBox` 返回 **min/max 三元组** `[minX,minY,minZ,maxX,maxY,maxZ]`，按交错读会算出怪尺寸（本包第一版就栽了）。
- `feat.GetDefinition()` 在后期绑定下报“找不到成员”，拿不到 HelixFeatureData，只能回自己算的参数。
- 选完草图再读特征树会阻塞，`before` 必须在选中之前取，调用后先 `ClearSelection2` 再读树。

## [0.1.5] 续 · 2026-12-10（pick 回包带边明细）

### 新增
- `feat_pick` 回包新增 `edges`：每条被选中边的中点 `mid_mm` 与长度 `len_mm`，闭合边（圆）给
  `mid_mm: null`。此前只回条数，选完不知道选中的是哪几条，接圆角/倒角全靠猜。
- 工具输出同步打印 `边中点 [x, y, z]，长 L mm`。

### 修复
- `_pick_edges_by_ray` 改为返回 `{count, edges}`；`GetSelectedObject6` 取边失败不再整体崩，降级成计数。

### 实测
- 92 条实体边的底壳：对着边中点打 72 条垂直射线，72 发 72 中，每条恰好 1 条，中点与几何一致。

### 修复（2026-12-10 第五次增补：面选择支持 append）
- `_select_face(face, append=False)`：旧实现把 `append` **写死成 `False`**，选第二张面会把第一张覆盖掉，
  多面特征（拔模这类一次作用于多面）在前置选择阶段就已经丢面。现改为透传 `append`（`Select4`/`Select2`
  两条回退路都带），默认值保持 `False`，既有调用点行为不变。
- `_null_dispatch()` 改为转发 `sw_com.empty_dispatch()`，与 core / assembly 共用一份配方。
- 实测（60×40×10 板，6 张面）：`append=False` → 选择计数 1；第二面 `append=True` → 计数 2；
  `ClearSelection2(True)` → 归 0。

### 负面实测（2026-12-10 深夜：`InsertMultiFaceDraft` 不能用这条配方）
- 目标：A 表 #4 拔模。做法：复制 60×40×10 板 → 枚举 6 面（法向/中心/面积都对）→ 选一张 +X 侧面
  （`n=[-1,0,0]`、`c=[0,20,5]`、400 mm²）→ 调
  `FeatureManager.InsertMultiFaceDraft(rad(10), False, False, prop, False, False)`，`prop` 依次试 0/1/2。
- 结果：**没有任何 prop 产出特征**。`draft_probe3.sldprt` 特征树始终只有 `草图1` / `凸台-拉伸1`，
  体积恒 24000 mm³；而 SW 进程 CPU 累计由 2081 s 涨到 4115 s，两次探针分别在 150 s / 330 s
  未返回（脚本被外部杀掉）。也就是**调用进去了、SW 在长时间自算、却不建特征**。
- 结论：不是参数个数不对（6 参与 API-MAP 一致），而是"只选要拔模的面"这条路不通——SW 的拔模还需要
  中性面/分型面参与选择，且本机 late-binding 下可能缺少 `swDraftPropertyType_e` 的正确取值。
  **拔模继续挂"未完成"**，下次要先解决"选两张面（要拔模面 + 中性面）再调"这条前置。
- **第二轮（双选）比第一轮更明确地否掉了这条路**：底面按 `mark=1` 选作中性面、4 个侧面按 `mark=2` 追加，
  选择计数 1→2→3→4→5 **全部成功**（顺带说明 `append` 修复是对的），但紧接着的**特征树遍历**
  （`tree_items`，纯只读）就卡住不返回，110 s 后被外部杀掉——日志停在 `before call count 5`，
  `InsertMultiFaceDraft` **一次都没有真正发出**。事后 `draft_b1.sldprt` 仍 `dirty=false`、体积 24000、
  树里没有新特征。也就是说：**选完多面之后，SW 进入某种等待状态，连只读遍历都阻塞**。
  下次若还要试，必须"选完面立刻调用、中间不做任何树读取"，否则测到的永远是"卡住"而不是"失败"。

### 新增（2026-12-10 拔模落地：`feat_draft` / `sw_feat_draft`）
- 本包 op 由 7 增至 **8**：新增 `feat_draft`，工具壳 `sw_feat_draft`
  （`angle_deg` 必填，`neutral` 六向默认 `bottom`，`faces` 默认 `vertical`，`flip`，`prop_type` 默认 1，支持 `doc` 选择目标文档）。
- 新增 `FACE_DIRS`（方向别名 → 法向）与 `_face_by_dir` / `_draft_faces`：`faces` 支持
  `vertical`（按中性面法向取全部竖直侧面）/ `all` / 单方向别名 / 显式 `[{point_mm, normal}]` 列表。
- **定案配方**：中性面 `Select2(False, mark=1)` + 侧面 `Select2(True, mark=2)` →
  `InsertMultiFaceDraft(rad(angle), flip, False, 1, False, False)`；`propType=1`（中性面拔模）。
  前两轮失败的真正原因不是 API 参数，而是**选择完多面后读特征树会阻塞**，把调用饿死。
- **实测（桥内 op 级，2026-12-10）**：复制 60×40×10 板 → `feat_draft{angle_deg:10, neutral:"bottom", faces:"vertical"}`
  → `ok:true`、`selected:5`、`facesDrafted:4`、`feature:"拔模1"`、`featureType:"Draft"`、
  `volumeMm3:25804.724745919`、bbox `63.5265×43.5265×10`；单边外扩 1.7632699 = 10·tan(10°)，吻合。
  随后 `inspect` 独立确认树中 `拔模1` 类型 `Draft`。
- 修一处回包瑕疵：`featureType` 原先走本包 `_tree_items` 按名查类型，拔模后取不到（回 `null`）；
  改用 core 的 `sw_com.tree_items` 并做 `strip` 比对，复验回 `"Draft"`。


## [0.1.3] - 2026-12-09（统一对外版本号）

五包统一到 `0.1.3`。本轮两处真机修复都在本包，验收件：m=4 / z=40 / α=20° / b=20 渐开线直齿轮。

### 修复
- **圆周阵列把"每份角度"当总角度传**：`feat_pattern` 的 circular 分支原先把 `spacing_mm`（每份角度）直接塞进 `FeatureCircularPattern4` 的总角度位，40 份 9° 被均布在 9° 扇形里；rebuild 与特征树全绿，只在体积/包围盒露馅。现口径：`total_angle_deg` 给了就原样用，否则 `总角度 = 每份 × count`，`equal_spacing=false` 时才原样传每份角度。回包给 `totalAngleDeg` / `anglePassedDeg`，`instances: null` + `instancesVerified: false`，不再把请求值当实测值。
- **`_ensure_ref_axis` 取到旧轴**：旧实现插完轴取 `axes[0]`（树里第一根 RefAxis），文档只要残留过上次试错的轴，阵列就绕它转——齿翻成"轮圈"、`ok:true` 却错形。现改为 before/after 名字差集**只认本次新建的那根**，并优先用"右视基准面 × 上视基准面"建 Z 轴（YZ ∩ XZ），"从第一个圆柱面造轴"降为回退。实测：空件无残留轴 → 自动建 `基准轴1`（Z），4×90° 后 bbox 150×150×30；预置一根 Y 轴残留再阵列 → 无视旧轴、新建 `基准轴2`（Z），bbox 仍 150×150×30。

### 已知未修
- 复杂齿廓作为**第二个**特征叠到已有实体时 `FeatureExtrusion3` 仍会静默回 `COM_NULL`（解法是换顺序：齿先做首特征 → 盘 merge → 阵列）。
- 无样条：`CreateSpline` 本机 late-binding 调不到，渐开线只能折线逼近。
- `sketch_on_face` 报"草图没开始（面可能没选中）"，暂时只能在基准面起草图。
## [0.4.0] - 2026-12-08（真机 SW2024 验收）

### 新增（6 个工具真机通过，1 个受限）
- `sw_feat_pick`：选择层，按法向/最近点选面，按射线选边（SelectByRay，TypeWanted=EDGE）——已验证
- `sw_feat_fillet`：圆角，FeatureFillet3 Options=2（传 0/1 返回空）——已验证，R5 后体积 79082.41736886602 mm³
- `sw_feat_chamfer`：倒角，InsertFeatureChamfer ChamferType=1（传 0 长特征不切料）——已验证，W2 后体积 79650.66666666669 mm³
- `sw_feat_shell`：抽壳，IModelDoc2.InsertFeatureShell(Thickness, Outward)——已验证，2 mm 壳后体积 21616.10543605146 mm³
- `sw_feat_pattern`：线性阵列 FeatureLinearPattern4（20 参）/ 圆周阵列 FeatureCircularPattern4（7 参）——均已验证
- `sw_feat_hole`：front 平面圆孔（草图圆 + extrude cut）——已验证（4 孔 Ø8 贯通）
- `sw_feat_edit`：**受限**，见下方「已知限制」（2026-12-21 已由统一编辑入口修复，见顶部条目）

### 关键实测结论
- 阵列必须「母特征 mark=4 + 方向/轴 mark=1 且 append=True」；append=False 会清掉已选母特征。本机 `SelectionManager.CreateSelectData()` 报 `找不到成员`，避开。
- 圆周阵列自动造基准轴：圆柱面 `InsertAxis2(True)`，无需用户预先建轴；测试件 4 份 360° 等分成功。
- 线性阵列自动选实体 +x 方向直边（顶点 `GetStartVertex`/`GetEndVertex` + `GetPoint`；直接 `edge.GetStartPoint` 枚举不到），无需用户预先画方向辅助草图。
- 贯通孔 `through_all` 时 depth=0 会导致 FeatureCut4 返回空；已加兜底 depth=10 mm，并改按返回对象判成功（成功返回没有 `ok` 键），失败抛 `HOLE_FAILED`。

### 依赖
- 需 `sw-forge` 核心包（Python 桥通道）
- 圆角 / 倒角 / 抽壳 / 阵列 / 孔 全依赖 `sw_feat_pick` 先选中对象

### 已知限制
- `sw_feat_edit` **无法在本桥可靠修改圆角半径/倒角宽度**：后期绑定 CDispatch 下 `IFilletFeatureData2.DefaultRadius` 读得到（米值），但 `setattr` 读回不变；`AccessSelections` 返回 true 仍不持久，`ModifyDefinition` 用空 `VT_DISPATCH` 第三参返回 true 但体积/读回都不变，返回 false 的情况也不少；索引半径 API（GetRadiusAtIndex / SetRadiusAtIndex）本机不存在；倒角定义对象仅 `Type` 可读，Width/Distance/Angle 全 AttributeError。参考实现改 mate 限位能生效是因为那是另一类特征数据。**不要声称 feat_edit 改成功**。（2026-12-21 已改用 `IDimension.SetSystemValue3` 正路并升级为统一编辑入口，本段为历史记录）
- `sw_feat_hole` 0.4.0 只在 front 平面（z=0），实体面草图留到 0.4.1
- `sw_feat_pattern` 的 `direction_name` / `axis` 参数在 0.4.0 实际被忽略（方向/轴自动推导），保留仅为参数兼容
