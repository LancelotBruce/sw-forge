# 定稿重建（`final_rebuild`，T58 v2 + M2 重建脚手架）

> 状态：**M1 事务骨架 + M2 首版规则重建已落代码**（2026-12-29）。`plan` / `freeze` / `facts` / `rebuild` / `verify` / `apply` / `rollback` / `cleanup` 可用；`rebuild` 已从占位替换为临时零件发射器（棱柱单段拉伸 + 简单圆孔、同轴台阶回转体），自由曲面/多实体/沉孔/台阶体等一律明确报 `UNSUPPORTED_*`，不得静默覆盖。只注册为 opOnly，走 `sw_op` / HTTP `/op`。
>
> **实机状态（2026-12-31）**：规则通孔板（30×20×6 + 中心 Ø6 通孔）已走通 `plan → freeze → rebuild → verify → apply → verify_delivery(reopen) → cleanup` 全流程；T58 记为**部分实机验证**（M2 仅覆盖棱柱+简单圆孔/台阶回转规则件，复杂件未覆盖、不计验证样本）。
>
> **开工与验收口径**：逆向/重建开工前先按 `references/reverse.md`「逆向开工闸门」判定是否走本流程并留档；`final_rebuild` 已有 `plan`/`freeze`/`facts`/`rebuild`/`verify`/`apply`/`rollback`/`cleanup` 代码能力，但只覆盖上述规则件，未覆盖的件不得静默降级。逆向测量/几何还原样本（T60）与本流程的定稿重建样本（T58）分开记状态；没有实际走完本流程的件不计 T58 验证样本。

## 什么时候用

照工程图完成第一版探索性草稿后，用本工具把草稿收口成定稿：

- 草稿只是探索过程，特征树臃肿、编号跳跃、基准面散落、特征数不一定正确，**不是重建输入**；
- 定稿重建以**最终几何**为唯一依据，重新识别特征并生成干净参数化树；
- 流程固定：`plan（含 M2 规则识别）→ freeze（对图确认并冻结方案）→ rebuild（临时零件发射）→ verify（容差+拓扑+元数据+面覆盖率校验）→ apply（写交易日志、备份、原子替换）→ verify_delivery（重开核验）→ cleanup（清理备份与日志，只留定稿）`，失败可用 `rollback` 恢复备份；
- `facts` 为只读调试入口，可单独导出当前文档 B-Rep 几何事实检查面/环/边；不参与写模型；
- 任何一步不支持或校验失败都必须停手，**不能静默覆盖草稿**。

## 八种动作

| action | 说明 | 是否写模型/文件 |
| --- | --- | --- |
| `facts` | 只读导出当前零件的 `sw-forge.rebuild-facts.v1` 几何事实：实体数、面（类型/参数/法向/面积/包围盒/环）、环内有向边（类型/长度/端点/中点/圆心半径/采样）、全局边邻接面与 `factsDigest`；面数超过 `factsMaxFaces`（默认 600）报 `FACTS_FACE_LIMIT`；可 `out` 写 JSON | 不写模型；`out` 只写 JSON |
| `plan` | 只读当前零件最终几何，输出基线（实体数、体积、表面积、质心、包围盒、面/边计数、惯性、拓扑签名、元数据快照、树质量）、参考特征清单、重建范围、复用 `inspect` 口径的 `treeHygiene`、同目录下游/外部引用扫描，并绑定源草稿 sha256；生成 `planDigest`。M2 同时调用 `sw_rebuild.extract_facts` + `recognize` 写入 `plan.recognition`（`status=ready/unsupported`、`features`、`unsupported`、`factsDigest`、`sourceFaceSignatures`）；识别失败只降级报警告，不阻断 `plan`；复杂件超出 M2 规则件范围时 `plan.recognition.manualEquivalentRequired=true` 且动作回包顶层 `manualEquivalentRequired=true`/`capabilityBoundary`，警告提示改走手工等价三步重建、不计入 T58 自动重建样本；要求源草稿已保存、非脏、非只读，且 `geometry_diag` 完整（需 `diag:true`）；可 `out` 写方案 JSON | 不写模型；`out` 只写 JSON |
| `freeze` | 对图确认并冻结方案：要求 `confirm:true`、工程图路径或引用、非空关键尺寸账本；超差尺寸拒绝；若存在下游/外部引用需 `downstreamAck` / `externalRefsAck`（或 `downstreamAck:true` / `externalRefsAck:true`）；写 `drawingGate`、`ledgerDigest`、`freezeDigest` 并回写方案 JSON | 只写方案 JSON |
| `rebuild` | 在临时零件文档按冻结方案的 `recognition.features` 发射重建并另存到独立临时输出 `out`；校验 `plan.recognition.status == ready`、`out` 不等于源草稿、冻结后源草稿 sha256 未变；发射顺序为 `scratch_part → sketch/sketch_on_face → extrude/cut/revolve → save_as`；返回 `sw-forge.final-rebuild-rebuild.v2` 回执、记录、候选文件 sha256、`planDigest/freezeDigest` | 只写临时候选文件；不覆盖源草稿 |
| `verify` | 只能基于冻结方案，使用方案内固定容差（不可临时覆盖）；对比方案基线与候选（候选文档或离线注入 `candidateMetrics`，后者仅 `diagnosticOnly`），按容差输出逐项报告并绑定 `planDigest` / `freezeDigest` / 源件与候选 sha256 / 图纸绑定，生成 `reportDigest`；对 `recognition.status == ready` 且 `evidence_mode == live_document` 的方案，追加 `faceCoverage` 检查（源/候选 B-Rep 面签名双向面积加权覆盖率 ≥0.995）；可 `reportPath` 写报告。`metadata.customProperties` 比对忽略系统链接值里源/候选文件名差异（如 `SW-Mass@*.SLDPRT`）与空白模板占位属性，仍严格校验非空属性名、类型与值。实测 `verify` 要求源草稿先保存并关闭（否则 `sourceClosed` 失败） | 不写模型；只写报告 |
| `apply` | 要求冻结方案、真实 `live_document` 报告、`reportDigest` 校验通过、全部检查项通过、源/候选路径与 sha256 当前未变、`confirm:true`；拒绝注入/诊断报告。先写交易日志 `<source>.final-rebuild-txn.json`（`staged`），备份源草稿（默认 `.before-final-rebuild.bak`，重名自动加时间戳）并校验 sha256，复制临时文件校验后 `os.replace`，回读目标 sha256，日志置 `committed` | 写文件 |
| `rollback` | 读取交易日志，要求 `confirm:true`，校验备份 sha256；目标仍等于日志记录的替换后哈希时恢复备份，目标已被改则报 `TARGET_CHANGED` 不覆盖新改动；已回滚幂等返回 `alreadyRolledBack:true` | 写文件 |
| `cleanup` | 收口清理：要求交易状态为 `committed`、`confirm:true`，并带 `verify_delivery` 通过回执（`ok:true`、`verdict` 为 `pass`/`warn`、目标路径和当前文件 sha256 一致）；默认删除草稿备份和交易日志，传 `archiveDir` 则移动到归档目录；校验备份哈希，目标被改或回执不匹配时拒绝 | 删/移动备份与日志 |

## 参数速查

- `action`：`facts` / `plan` / `freeze` / `rebuild` / `verify` / `apply` / `rollback` / `cleanup`，默认 `plan`。
- `doc`：目标草稿（缺省当前活动文档）。`plan` / `facts` 只接受零件 `.sldprt`。
- `facts`：`factsMaxFaces`（默认 600）；`out` 写事实 JSON。
- `featureScope`：逗号分隔或数组；默认 `extrude, revolve, cut, hole, fillet, chamfer, shell, draft, pattern, mirror`。
- `tolerances`（仅在 `plan` 固化到方案，`verify` 不可改写）：`volumePct`（0.1）、`surfaceAreaPct`（0.1）、`massPct`（0.1）、`bboxMm`（0.05）、`centerMm`（0.05）、`inertiaPct`（0.5）、`radiiMm`（0.05）、`axisGroupMm`（0.5）、`axisAngleDeg`（0.5）。
- `plan`：`out` 写方案 JSON；`diag:true` 用于读取完整几何诊断。
- `freeze`：`plan` 或 `planPath`；`drawing`（工程图路径或引用）；`dimensionLedger`（`[{name, nominalMm, toleranceMm, measuredMm}]`，任一 `ok:false` 拒绝）；`confirmed:true`；`downstreamAck` / `externalRefsAck`。
- `rebuild`：`out` 独立临时输出路径（不能等于源草稿路径）；`overwrite:true` 允许覆盖已有临时输出（默认拒绝，`OUT_EXISTS`）。
- `verify`：`plan` 或 `planPath`（必须已冻结）；候选二选一——`candidate`（候选文档，须已保存且非脏）或 `candidateMetrics`（仅离线诊断，`apply` 拒绝）；`reportPath` 写报告。
- `apply`：`plan` 或 `planPath`（必填，冻结方案）、`source`（草稿路径）、`rebuilt`（定稿路径）、`verification` 或 `verificationPath`、`confirm:true`；可选 `backup`、`dryRun`。目标只能等于 `source`（直接覆盖源草稿）；若存在未完成交易（`staged/replaced/failed`）报 `TRANSACTION_PENDING`。`apply` 是文件级覆盖，不会替目标生成新的 save 回执；收口时先 `open` 目标并 `save hash:true`，再跑 `verify_delivery {reopen:true}`，最后把该回执交给 `cleanup`。
- `rollback`：`source` / `target`（目标文件路径，自动找同目录交易日志）或 `journalPath` / `transactionPath`，`confirm:true`。
- `cleanup`：`source` / `target` 或 `journalPath` / `transactionPath`；`delivery`（`verify_delivery` 回执）或 `deliveryPath`；`confirm:true`；可选 `archiveDir`、`dryRun:true`。

## 返回与错误码

- 统一带 `schema`：`sw-forge.rebuild-facts.v1` / `sw-forge.rebuild-m2-plan.v1` / `sw-forge.rebuild-face-coverage.v1` / `sw-forge.final-rebuild-plan.v2` / `sw-forge.final-rebuild-freeze.v1` / `sw-forge.final-rebuild-rebuild.v2` / `sw-forge.final-rebuild-verify.v2` / `sw-forge.final-rebuild-apply.v2` / `sw-forge.final-rebuild-txn.v1` / `sw-forge.final-rebuild-rollback.v1` / `sw-forge.final-rebuild-cleanup.v1`，并标 `draft:true`（M2 子结构 schema 见 `sw_rebuild.py`）。
- 必需指标：`solidCount`、`volumeMm3`、`surfaceAreaMm2`、`massKg`、`bboxMm`、`centerMm`、`faceCount`、`edgeCount`、`inertiaKgMm2`、`topologySignature`、`metadata`、`treeQuality`，缺项判失败，不再只验标量。
- 拓扑/元数据/树质量检查：拓扑签名比对（面类型面积、柱/锥/环半径、顶点/内外环、轴组方向与孔位/孔径）；元数据快照（配置、单位、材料、自定义属性、孔/螺纹语义特征不能减少、方程式数量）；`treeHealth` 要求候选无重建错误/无需重建/无孤儿草图/无未引用参考几何/无阻断问题且整体不是 error；`treeLean` 要求候选特征总数、草图数、自定义基准面数不多于草稿。
- 错误码：`PLAN_REQUIRED`、`PLAN_SCHEMA_MISMATCH`、`PLAN_INVALID`、`SOURCE_NOT_SAVED`、`SOURCE_DIRTY`、`SOURCE_READ_ONLY`、`SOURCE_FILE_UNREADABLE`、`GEOMETRY_DIAG_REQUIRED`、`GEOMETRY_INCOMPLETE`、`METADATA_INCOMPLETE`、`TREE_HYGIENE_UNAVAILABLE`、`PLAN_DIGEST_MISMATCH`、`DRAWING_REQUIRED`、`CONFIRM_REQUIRED`、`DIMENSION_LEDGER_REQUIRED`、`DRAWING_DIMENSION_MISMATCH`、`DOWNSTREAM_ACK_REQUIRED`、`EXTERNAL_REFS_ACK_REQUIRED`、`PLAN_ALREADY_FROZEN`、`DRAWING_NOT_FROZEN`、`FREEZE_DIGEST_MISMATCH`、`FREEZE_PLAN_MISMATCH`、`CANDIDATE_NOT_SAVED`、`VERIFY_INJECTED_NOT_ALLOWED`、`VERIFY_REPORT_TAMPERED`、`SOURCE_MISMATCH`、`CANDIDATE_MISMATCH`、`SOURCE_CHANGED`、`CANDIDATE_CHANGED`、`TRANSACTION_PENDING`、`BACKUP_EXISTS`、`BACKUP_CHANGED`、`BACKUP_NOT_FOUND`、`BACKUP_VERIFY_FAILED`、`APPLY_VERIFY_FAILED`、`COPY_VERIFY_FAILED`、`TXN_NOT_FOUND`、`TXN_INVALID`、`TXN_NOT_COMMITTED`、`TARGET_CHANGED`、`TARGET_MISMATCH`、`ROLLBACK_FAILED`、`DELIVERY_REQUIRED`、`DELIVERY_NOT_PASSED`、`DELIVERY_MISMATCH`、`UNSUPPORTED_FEATURE`、`LOW_CONFIDENCE`、`OUT_EXISTS`、`UNSUPPORTED_PROFILE`、`UNSUPPORTED_PROFILE_CURVE`、`UNSUPPORTED_SURFACE`、`UNSUPPORTED_HOLE_PROFILE`、`UNSUPPORTED_HOLE_TOPOLOGY`、`UNSUPPORTED_BLIND_HOLE`、`UNSUPPORTED_STEPPED_BODY`、`REBUILD_EMPTY`、`REBUILD_FACTS_INVALID`、`REBUILD_NO_AXIS`、`REBUILD_NO_BOUNDS`、`REBUILD_NO_PLANE`、`REBUILD_CAP_MISSING`、`REBUILD_CAP_PROFILE_MISMATCH`、`MULTI_BODY_UNSUPPORTED`、`FACTS_FACE_LIMIT`、`FACTS_BODY_UNREADABLE`、`SKETCH_EMIT_FAILED`、`CANDIDATE_SAVE_FAILED`、`FILE_NOT_FOUND`、`BAD_REQUEST`、`UNSUPPORTED_FILE_TYPE`。
- `apply` 成功后返回 `postApply` 提示（`suggestedOp="verify_delivery"`、`args={"doc": target, "reopen": True, "keep_open": True}`），需重新打开目标跑交付核验；核验通过后传回执给 `action=cleanup` 清理备份和交易日志，工作目录只留定稿一份。

## 首版边界（M1–M4）

- **M1（已完成）**：命令骨架、只读 `plan`、冻结门槛（对图/尺寸账本/下游确认）、`verify` 全指标校验、`apply` 交易日志+备份+原子替换、`rollback`、`cleanup` 收口清理、下游/外部引用扫描、离线回归。
- **M2（首版脚手架已完成，后续扩展）**：`sw_rebuild.py` 提供事实层（`extract_facts`）、规则识别（`recognize`）、临时文档发射（`emit_rebuild_plan`）和双向 B-Rep 面覆盖率（`face_coverage`）；已接入 `plan.recognition`、`facts`、`rebuild`、`verify.faceCoverage`。当前支持范围：
  - **棱柱单段拉伸体**：单实体、世界轴对齐；端面外轮廓支持线段/圆弧/闭合圆，两端轮廓二维包围盒一致；侧壁只允许平行轴平面、垂直轴平面、平行轴圆柱面；支持简单圆孔（通孔/盲孔，盲孔必须有匹配洞底平面），通孔在两端面共用圆柱面只切一刀；未解释的圆柱/台阶面拒为 `UNSUPPORTED_STEPPED_BODY`。
  - **同轴台阶回转体**：仅平面+圆柱面、圆柱轴共轴且过原点（≤0.05 mm）、所有平面法向平行轴；由圆柱轴向区间构造径向台阶序列与闭合半剖轮廓+中心线；当前只支持实心台阶轴，端面内环/环面/内孔/偏轴拒绝。
  - **不支持项**：自由曲面、放样、扫描、多实体、沉孔/阶梯孔、通槽、多段拉伸、锥面/球面/环面、偏轴回转体等统一返回 `status=unsupported` + `unsupported[]`，不猜不近似，`rebuild` 报 `UNSUPPORTED_FEATURE`。
- **M3（待做）**：复杂特征（多实体、切除阵列、筋、壳、沉孔等）与失败停止条件；不支持的模型置 `UNSUPPORTED_FEATURE` / `LOW_CONFIDENCE`，不得静默覆盖。
- **M4（待做）**：实机 A/B 与回滚演练；`apply` 后自动串 `verify_delivery`（目前只提示）。

## 离线回归

```powershell
& "python.exe" "C:\Temp\sw-forge\scripts\regression_final_rebuild.py"
& "python.exe" "C:\Temp\sw-forge\scripts\regression_final_rebuild_m2.py"
```

- `regression_final_rebuild.py`（48 项）：默认/覆盖容差、完整指标与缺项、体积/实体数/拓扑计数/惯性/孔位偏移（标量不变）/孔径/属性/材质/语义孔/元数据/树质量失败项、方案摘要篡改、冻结门槛（确认/图纸/账本/下游/外部引用）、`rebuild` 识别未就绪拒绝且不落文件、离线验证仅诊断、源件/图纸/候选后改拒绝、`apply` 成功与回执/交易日志/备份/后置提示、`rollback` 幂等、`staged` 交易拦截与恢复、`dryRun` 不落盘且源文件未动、已有备份不覆盖、`cleanup` 门槛/删除/归档、报告文件读回。不连接 SolidWorks，不碰正式模型。
- `regression_final_rebuild_m2.py`（20 项）：通孔板/盲孔板规则识别与参数、台阶轴回转识别与中心线、自由曲面/多实体拒绝、乱序/反向轮廓边串链、同件/改半径面覆盖率、假模块发射器调用顺序与落盘。另有实机探针（30×20×6 带 Φ6 通孔板）已跑通 `extract_facts → recognize → emit_rebuild_plan → 重新打开候选 → face_coverage`，源/候选面数 7/7、双向覆盖率 1.0；实机验证不写入正式模型。

## 与现有工具边界（2026-12-29 深扫）

| 现有能力 | 关系 | 结论 |
| --- | --- | --- |
| `template_reverse` | 用 `InsertPart2(断链接派生)` 保留原特征树另存重建件，不覆盖源文件；`final_rebuild` 丢弃原树、按最终几何重画并支持校验后覆盖源草稿 | 不是重复，保持独立；不要合并 |
| `verify_delivery` / `delivery_audit` | 前者做交付回执/关开重开一致性 + 树整洁门禁，后者做证据新鲜度门控；`verify` 做候选几何与草稿基线对比 | 互补；`apply` 后应接 `verify_delivery` 收口 |
| `inspect` / `sw_forge_mass_properties` / `measure_mesh` | 只读几何、特征树、`treeHygiene` 与测量；`plan` 已复用 `geometry_snapshot`/`geometry_diag`/`list_features`/`_tree_hygiene` | 复用，不另写第二套测量/整洁口径 |
| `ops_save_guard` / `save_as` | 保存失败回滚用临时备份（成功即删），`apply` 要保留草稿备份并原子覆盖 | 生命周期不同；文件备份/原子替换实现可后续抽公共 helper |
| `geom_fingerprint` / `ops_template._compare` / `ops_delivery._compare_snapshots` | 都有体积/面积/包围盒/实体数等数值对比；`final_rebuild.compare_metrics` 是带容差配置的同类逻辑 | 语义不重复但代码可复用；M2 前优先把纯数值对比收敛到共享模块 |
| `import_step` / `cad_to_mesh` / `mesh_to_surface` / `mesh_repair` | 输入是 STEP/IGES/网格或修网格，不是“草稿最终几何→干净原生特征树” | 不重复；`mesh_to_surface` 在 SW2024 不适配 |

## 相关

- 现有逆向工具（`sw_mesh_slice`、`sw_reference_check`、`template_reverse` 等）负责测量/核对/模板提取；`template_reverse` 的 rebuild 是保留原特征树的几何派生，不用于瘦身。详见 [reverse.md](reverse.md)。
- 规划条目：内部优化清单 T58、`优化清单-规划明细与规范.md` §3.3。