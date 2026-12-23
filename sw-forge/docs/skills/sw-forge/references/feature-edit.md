# sw-forge 参考：特征编辑、阵列、孔与其它建模

> 何时读：调用 feat_edit/阵列/镜像/孔/螺纹/压缩/曲面/网格/参数编辑，或遇到失败回滚、语义违规、空结果前。
> 主入口与硬约束见 ../SKILL.md；本文件保留迁出的完整参数与坑位，不删细节。

## op 参数速查
**只读体检（core，1）**
- `check_retention` — 设计约束保留检查（D8，只有 op 走 `sw_op`，只读不重建不保存）：`doc` 可选（省略取活动文档）；`baseline` 可选，传上次 `check_retention` 返回（整包或 `snapshot`）、引用名列表或整数；`limit` 可选（默认 1000，1–5000 特征上限）。返回 `data.ok`（无失效配合/断链/错误特征才 true）、`beforeCount` / `afterCount` / `deltaCount`、`counts`、`brokenMates[]`、`brokenRefs[]`、`errorFeatures[]`、`newBrokenMates[]`、`newBrokenRefs[]`、`snapshot`；改参或 `feat_edit` 前先调一次留 `snapshot`，改后再传 `baseline` 可看新增失效项。正常零件不误报；外部参考按状态 Broken/OutOfContext/Dangling 或文件缺失判断链，配合按 `GetMates` 错误码/配合实体丢失 + `GetWhatsWrong` 兜底判失效。

**布尔运算（core，1）**
- `combine` — 实体布尔运算（D4，只有 op 走 `sw_op`，必带 `doc`，仅零件）：`operation`=add 合并 / subtract 差 / common 交（也认中文别名）；`main` 主实体（实体名或 1 起始序号，缺省取体积最大）、`tools` 工具体数组（缺省取其余全部实体）、`name` 可选改名。实机要点：`InsertCombineFeature` 首参吃 `swBodyOperationType_e`（Add=15903 / Subtract=15902 / Common=15901）；Add/Common 的 `MainBody` 须传空 DISPATCH、所有参与实体都放 `ToolVar`，Subtract 主实体走 `MainBody`、`ToolVar` 只放工具体。**坑**：Subtract 工具体与主实体完全不相交时 SW 仍建特征并把工具体吃掉但不减主实体 → op 按结果实体体积检测并回滚抛 `COMBINE_EMPTY`；Common 空交不建特征抛 `COMBINE_FAILED`（均无残留）。回包含前后实体数/体积、`bodiesAfter` 与 `geom` 断言。

**特征（feature，23）**
- `feat_pick` — 选面/边（`faces`[{point_mm,normal}] / `edges`[{origin_mm,direction_mm,radius_mm}]）
- `feat_fillet` / `feat_chamfer` — 倒圆/倒角（可直接吃 `edges[]`）；`feat_shell` `feat_draft`
- `feat_edit` — 编辑已有特征（`feature` + 至少一个：圆角 `radius`、倒角 `width`、拉伸/切除 `depth`、抽壳 `thickness`、旋转 `angle`；拔模 `angle`/`angle_deg`，单位度，范围 (0,90)，仅改拔模角，方向/中性面/拔模面需重建；圆顶 `height`/`height_mm`，单位 mm，仅改圆顶高度，反向/椭圆/目标面需重建；钣金基体法兰（`SMBaseFlange`）`thickness`/`thickness_mm`，单位 mm，仅改基体法兰特征本身厚度（外层 `SheetMetal` 文件夹特征拒绝），仅 `scope=current`，走 `IBaseFlangeFeatureData`+`ModifyDefinition`；旋转曲面（`RevolvRefSurf`）`angle`/`angle_deg`，单位度，范围 `(0,360]`，仅 `scope=current`，走 `ISurfRevolveFeatureData`+`ModifyDefinition`，其他曲面特征拒绝；螺旋线/涡状线 `height`/`height_mm`、`pitch`/`pitch_mm`（mm）、`revolutions`/`revolution`/`rev`/`turns`（圈，>0），走 HelixFeatureData+ModifyDefinition，涡状线无高度只改 pitch/revolutions，仅支持 scope=current，单改派生量会切定义方式并保留一个既有量）；线性阵列 `count`/`instances`（整数≥2）+ `spacing_mm`/`spacing`；圆周阵列 `count`/`instances`（整数≥2）+ `total_angle_deg`/`angle_deg`/`angle`（度，(0,360]；等分模式下为总角度；方向/轴/翻转/等分/几何图案需重建）；异型孔向导 `HoleWzd` `size`（规格，走 ChangeStandard）/`diameter`/`depth`/`thread_depth`/`counterbore_diameter`/`counterbore_depth`/`countersink_diameter`/`countersink_angle`（及 `*_mm`/`_deg` 别名），走 `IWizardHoleFeatureData2`+`ModifyDefinition`，仅支持 `scope=current`，规格变更可能重命名特征并回 `featureAfter`，SW 可能限制 `thread_depth` 上限、回读不一致会回滚报 `EDIT_FAILED`）；`scope`=current/all/配置名（螺旋线、异型孔向导、钣金基体法兰与旋转曲面仅 current）、`dry_run`；写后回读+重建校验，失败恢复旧值；未接入类型报 `EDIT_NOT_SUPPORTED`；回包 `geometryChanged` 普通特征按体积/包围盒/质心，螺旋线另看参数变化，仅改螺纹深度等不改变实体孔形时另带 `definitionChanged:true`；基体法兰/旋转曲面另带 `definitionBefore`/`definitionAfter`，旋转曲面用曲面体包围盒/面数/面积签名（`geometrySignatureBefore`/`geometrySignatureAfter`）判断 `geometryChanged`（体积可不变）；扫描/扫描切除 `Sweep`/`SweepCut` 支持 `diameter`/`diameter_mm`/`circular_diameter_mm`/`circular_diameter`（仅圆形轮廓 `CircularProfile=True` 的扫描切除）与 `twist_angle`/`twist_angle_deg`/`twist_deg`/`twist`（度，非 0 切 `TwistControlType=8`，归 0 清回 0），走 `ISweepFeatureData`+`ModifyDefinition`，仅 scope=current，草图轮廓改直径会明确拒绝；放样（本机类型 `Blend`）等非标量特征明确返回 `EDIT_NOT_SUPPORTED` + “非标量定义特征，请删除原特征后按新定义重建”，`ILoftFeatureData` 标量字段实测不改变简单放样几何；弯曲（本机类型 `Bending`）同样走该删除重建指引（`GetDefinition`/`GetSpecificFeature2`/`GetChildren` 均为空，`D1@弯曲N`/`D2@弯曲N` 写入回读但不改变几何），删除后用 `feat_flex` 重建）
- `feat_mirror` — 镜像（`about`：别名/面名/{face_point_mm}，带预检）；`feat_pattern` — 线性/圆周（`feature` `features` `axis`…）
- `feat_helix`；`feat_sweep_cut` — 扫掠切除；`feat_dome` — 圆顶（`face_point_mm` `face_normal` `height_mm` `reverse` `elliptic`）
- `feat_flex` — 弯曲/锥削/扭曲/伸展（`type` `angle_deg` `bend_axis` `twist_axis` `pivot_mm` `left_trim_mm` `right_trim_mm`）
- `feat_move_body` — 零件级移动/复制实体（`body_indices` 1 起、省略=全部实体；`action=move/copy`、`copies` 1–100；`translate_mm` 与 `angle_deg`+`axis`+`pivot_mm` 二选一）；`MoveCopyBody` 特征 `feat_edit` 不支持，需删除后用本工具重建
- `feat_project_curve`（`sketch`+`sketch2` 求交 / `face_point_mm`+`normal` 投面）；`feat_split_line`（`sketch` `faces`）
- 孔：`feat_hole`（`positions` `diameter_mm` `end` `depth_mm`）、`hole_std`（`type` `size` `fit` `positions`）、`hole_table`、`hole_wizard`（`type` `size` `end` `positions`）、`hole_wizard_table`
- 螺纹：`thread` / `thread_table` / `cosmetic_thread`（`edge_point_mm` `size` `standard` `standard_type` `end_type` `depth_mm` `note`）
- 清理/回读/改名：`feat_delete`（`names` `dry_run`；回 `removed`/`blocked`/`missing` 与前后特征数体积）；`feat_rename`（`renames:[{from,to}]`，名字不能含 `/ \ : ? * " < > |`；HoleWzd 顶层孔位草图也能改）；`sketch_cleanup`（清孤儿草图，`dry_run` 先看；HoleWzd 孔位草图已识别为被消耗）；`sketch_info`（只读回读草图图元：`sketch` → 每段 `from`/`to`/`lengthMm`/`construction`/`kind`/`radiusMm`/`centerMm` + `centerlines`/`bboxMm`，草图局部 mm）
- 压缩/解除：`feat_suppress` / `feat_unsuppress`（`names`/`name`、`scope` 默认 current 也支持 all/配置名/数组、`dry_run`；`doc` 必填；写后 `IsSuppressed2` 逐配置回读；文件夹/原点拒绝；失败按配置恢复 `before` 并回 `rolledBack`）；`inspect features:true` 每项带 `suppressed`，顶层带 `suppressedCount`

**钣金（1）**
- `sheet_metal` — `action`：`info` / `base_flange`（`sketch?` + `thickness_mm` 必填 + `radius_mm?` 默认=板厚，`reverse`，草图须封闭轮廓）/ `hem`（`hem_type` open/closed/teardrop/rolled/double、`position` inside/outside、`length_mm` `gap_mm` `angle_deg` `radius_mm` `miter_gap_mm`，选边用 `edge_point_mm` 或 `edge_index`）/ `flatten` / `fold`。铰链节豁口用普通 `cut`
- 曲面 6：`surf_revolve` `surf_sweep` `surf_loft` `surf_fill` `surf_stitch` `surf_thicken`
- 网格 4：`mesh_import` `mesh_info` `mesh_compare` `mesh_to_surface`（封存不可用）
- 参数 5：`param_list` `param_set` `param_config` `param_equation` `param_check`（`param_set` 的 `scope=all`/配置名逐配置写入+回读，失败整批回滚；回包看 `results[].perConfig`、`rolledBack`、`rollbackFailed`）

### 特征 / 阵列 / 镜像
- `feat_dome`：**选面必须 mark=1**，mark=0 静默空转（不报错、体积不变）；返回恒 Void，靠特征树前后差 + `Dome` 类型自证。圆顶会替代原平面，后续在其上切槽要画在独立基准面。
- `feat_flex`：枚举 0=bend 1=taper 2=twist 3=stretch（文档写反），`Angle` 弧度（参数收度）；`bend_axis`/`twist_axis` 须正交；先 `body.Select(False,1)`；`left/right_trim_mm` 是修剪面到 pivot 的精确距离（缺省用 `GetExtremePoint`），bend 360° 对 trim 极敏感，差 0.001 就出体积 0 的坏壳（`warning` 非空）；`GetPartBox` 虚胖不能算 trim。Flex 没有改参数 API；`feat_edit` 对 `Bending` 明确返回 `EDIT_NOT_SUPPORTED` + 删除重建指引（`GetDefinition`/`GetSpecificFeature2`/`GetChildren` 为空，`D1@弯曲N`/`D2@弯曲N` 可写回读但不驱动几何），要改参数只能删了用 `feat_flex` 重建。
- `feat_move_body`：SW「移动/复制实体」`MoveCopyBody`。`body_indices` 1 起、省略=全部实体；`action=move`（默认）/`copy`，`copies` 为新增副本数（1–100，默认 1，副本按变换整数倍累积）；`translate_mm` 与旋转 `angle_deg`+`axis`（默认 Z 轴）+`pivot_mm`（省略=所选实体包围盒中心）二选一（SW 单特征不能同时平移+旋转）。**SW2024 实测** `InsertMoveCopyBody2` 的 `RotAngleX/Y/Z` 实际分别绕 +Z/+Y/+X 右手旋转，合成 `Rx(c)·Ry(b)·Rz(a)`，任意轴已用 Rodrigues 分解验证；平移/旋转中心单位米、角度弧度，需先 `body.Select(append, mark=1)`。`feat_edit` 对 `MoveCopyBody` 返回删除重建指引。
- 薄壁：`extrude`/`cut` 步加 `thin:true` `thickness` `thickness2` `thin_type`（one_direction/opposite/mid_plane/two_direction）`cap_ends`。**切除首参 `Sd` 必须 True**（one_direction）；改完类型要回读。壁长在哪侧由轮廓走向决定。
- `cut` 盲切默认**双向**：要单向必须 `one_way:true` 且自己给方向（cut 默认朝 −Z，与拉伸相反，要 +Z 加 `reverse:true`）。面上草图法向朝外，穿壁孔一律 `end:"through_all_both"`。键槽内边别与孔壁相切（让进 0.01 mm）。
- `feat_pattern`：线性方向给 `axis`（`x`/`y`/`z` 或三分量向量，默认 x）；圆周 `axis` 传参考轴名，留空自动建 Z 轴（Z 轴可被特征消耗，先查树）；`direction_name` 已废弃（仅兼容保留，不再传给 SW）；带修饰特征要写 `features:[…]`。圆周会从干净选择集重试（`attempts` 默认 3，回包 `patternAttempts`）：第 2/3 次才成 → 上一步留了脏选择集；次次 3 s+ 才空 → 几何自相交；母特征已阵过一次 → 三次全空但每次仅 120–180 ms。
  - `PATTERN_PRECONDITION`：按 `π·外接圆直径/count` 算每份弧长，`count≥8` 且弧长 < 0.3 mm 直接拒 → **参数本身不成立**，降 count、缩窄截面或改线性/镜像，别重试。
  - 母特征名打错回 `NOT_FOUND` 并列出可用实体特征，照清单抄名字。
- `feat_mirror`：`about` 不过质心抛 `SUSPECT_PLANE` 并给候选（`force:true` 或 `centroid_tol_mm`）；体积没变自动回滚抛 `MIRROR_EMPTY`；回包带 `volumeBeforeMm3/AfterMm3/DeltaMm3`、`newMirrors`。
- 多边：`feat_fillet`/`feat_chamfer` 吃 `edges:[{origin_mm,direction_mm,radius_mm}]`，一轮只出一个特征；没中抛 `NO_EDGE`。**射线必须从零件外朝内打**（从边中点沿 +z 会穿过整件命中对侧同一条边）。`feat_shell` 回 ok 恒真，判成功看 `inspect` 有无 `Shell`。`feat_draft` 的 `neutral` 可点选 `{point_mm,normal}`；`NO_FACE` 列最大 6 张面。

### 扫掠切除 / 螺旋 / 扭转
- `feat_sweep_cut`：`profile`（草图名）或 `profile_type:"circular"`+`circular_diameter_mm`；`path` 给草图或 `螺旋线/涡状线N`（含「螺旋线」自动走 `REFERENCECURVES`）；可选 `thin`+`thickness_mm`/`thin_type`、`merge_smooth`、`start_matching`/`end_matching`、`guides`（mark=8）、`twist`+`twist_angle_deg`。回包 `removed_mm3`（≤0 抛 `SWEEP_CUT_EMPTY`）。mark：(1,4) 失败退回 (0,0)；轮廓 mark=1、路径 mark=4。建成后的扫描/扫描切除（`Sweep`/`SweepCut`）统一用 `feat_edit` 编辑：`diameter`/`diameter_mm`（仅圆形轮廓 `CircularProfile=True`，如 `profile_type:"circular"`）与 `twist_angle`/`twist_angle_deg`（度；非 0 切 ConstantTwistAlongPath=8，归 0 清回 0），走 `ISweepFeatureData` + `ModifyDefinition`，仅 scope=current；草图轮廓没有可改直径，传了会报 `EDIT_NOT_SUPPORTED`。
- **实体轮廓本机不可用**（`InsertCutSwept5` 不建特征）→ 进 COM 之前就抛 `SWEEP_CUT_NO_SOLID_PROFILE`。改用草图轮廓：把实体截面边用 `sketch_convert` 投到草图再当 `profile`。
- `SWEEP_CUT_FAILED` 会列候选与三因（轮廓没闭合 / 轮廓不在路径起点或平面不垂直 / 路径断开或穿轮廓自相交）。失败会在件里留空草图，反复试会让特征树变乱。
- 扭转：路径草图必须**过主轴**（画在右视基准面上的竖线）；偏轴切线怎么扭都是直槽。判据：两端模型坐标落在主轴线上。`build` 的 `sweep` 步与 `feat_sweep_cut` 共用同一套扭转归一化：`twist=true`→档位 8、`false`→0，只给非 0 角度自动走 8；负数/非数字/NaN 在创建前报 `BAD_REQUEST`。`sweep` 凸台走 `IFeatureManager.InsertProtrusionSwept4` 20 参重载（仅无扭转且失败时回退旧 11 参），创建后回读 `TwistControlType` 与 `GetTwistAngle`，请求扭转但回读不符会自动删新特征报 `SWEEP_FAILED`；回包带 `twist`/`twistAngleDeg`/`twistReadback` 与 `selectionMarks`。
- 扫掠失败 `GetLastFeatureAdded` 会给旧特征（假阳性）→ 核对 `created[0].name` 是新名。`feat_helix` 的 `startPointMm` 不认 `start_angle_deg`，起点恒在 0°。

### 孔
- `hole` / `hole_std`（国标沉孔 `counterbore` GB/T 70.1、`countersink` GB/T 70.3 90°、`through`；`size=M3–M12`、`fit`）：多 `positions` 时通孔一张草图、沉孔一张草图，共 2 个切除特征。
- `hole_wizard`：五类孔（`counterbore` / `countersink` / `hole` / `tap` / `pipetap`）的 `through` / `through_both` / `blind` **全部走真 HoleWzd 向导**（`engine=toolbox-wizard`）；`through_both` 仅沉孔/普孔支持，`tap`/`pipetap` 仍只支持 `blind/through`。`type=hole` 默认紧固件 **356**（螺钉间隙，`size=M6`）；`355`（钻孔大小）/ `708`（暗销孔）的 `size` 必须 `Øx.x`（`6.6` / `Ø6.60` 自动归一为 `Ø6.6`，给 `M6` 报 `BAD_REQUEST`），`357`（螺纹钻孔）用 `M6`。柱/锥沉/普通孔可用 `fit`（`close/medium/loose`）以及显式 `cb_dia_mm`/`cb_depth_mm`/`cs_angle_deg` 覆盖标准值。`fallback` 默认 `true`，校验不过或建坏才回落几何等效（`engine=geometry-forced`）。`type=tap`（GB 螺纹孔）与 `pipetap`（锥管螺纹）支持 `end=blind/through` 真向导：`size`（M6 或 `Rc3/8`）、`depth_mm`、`thread_depth_mm`、`positions`/`face_point_mm`/`face_normal`、`fallback:false`；**盲孔底孔深必须 > 螺纹深**（相等触发 SW2024 坏分支）。回包看 `engine=toolbox-wizard`、`threadProps`、`feature`/`sketch` 名（均可用 `feat_rename` 改中文名）。**底层坑：柱/锥沉的钻尖角在 `HoleWizard5` Value5、普通孔在 Value2；`blind`/`through_both` 必须传 118°（弧度），`through` 保持 0，否则会切出与尺寸无关的恒定大块；`fit` 写 Value4（柱/锥沉）或 Value1（普通孔）。**建成后的 `HoleWzd` 统一用 `feat_edit` 编辑（`size`/`diameter`/`depth`/`thread_depth`/沉头字段，仅 `scope=current`；走 `IWizardHoleFeatureData2`+`ModifyDefinition`；改规格可能被重命名，回包带 `featureAfter`）。
- Toolbox 在不在：`(Get-Process SLDWORKS).Modules | ? ModuleName -match 'swtoolbox|swbrowser'`；`sw.GetAddInObject` 假阴性不可信；SW 启动 60–150 s。
- `cosmetic_thread`：`{"op":"cosmetic_thread","edge_point_mm":[6.1,20,0],"size":"M12x1.75"}` → 装饰螺纹线，体积/表面积不变。
