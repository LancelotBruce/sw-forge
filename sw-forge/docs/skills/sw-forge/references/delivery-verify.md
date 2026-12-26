# sw-forge 参考：交付证据链、回执与离线核验

> 何时读：保存/导出、交付审计、verify_delivery 重开核验、开工卡、离线 measure/library/index 与版本门禁前。
> 主入口与硬约束见 ../SKILL.md；本文件保留迁出的完整参数与坑位，不删细节。

## op 参数速查
- `measure` — 离线 STL 网格测量四合一（工具 `sw_forge_measure_mesh`，不连 SW、不占实机窗口；不是 SolidWorks 质量属性）：`kind=angle`（`aDir`/`bDir`、`aPoints`/`bPoints` 或 `aProbe`/`bProbe` + `meshA`/`meshB` 最近面法向，返回 angleDeg/acuteDeg/supplementDeg/直线距离/公法线/交点）；`kind=gap`（`meshA`+`meshB` 两网格最近距离与 pointA/pointB）；`kind=thickness`（`from`+`direction` + 1~2 个网格，返回材质段/间隙/最薄壁厚，25 探针投票）；`kind=closest`（`mesh`+`point`/`points` 点到网格最近点）。SolidWorks 文档先 `sw_forge_export` 出 STL；不水密网格会带 warnings
**测量（ops_measure，1）**
- `library_part` — 本地标准件实体库 99 规格/14 族（工具 `sw_forge_library_part`）：`op=list` 按 family/query 检索；`op=get` 看参数/datums/bbox/双 LOD 路径；`op=import` 校验 SHA-256 后复制 STEP/STL 到工作目录（默认 `$SW_FORGE_WORK/library_imports`，可给 `outDir`/`part`/`format=step|stl`/`lod=fit|visual`），不连 SW、不占实机窗口
**离线文档索引 / 文件重命名 / 文件夹组织 / 交付审计（core，4）**
- `file_index` — 只读文档/模型组织（op `file_index`，D6；opOnly）：`action=list/search/refresh/index`，`root`、`query`、`extensions`（`["*"]` 全扫）、`limit`、`recursive`、`includeHidden`、`includeDirs`、`indexFile`；`refresh` 原子写默认 `$SW_FORGE_WORK/doc-index.json`，不改名不移动源文件，不连 SW
- `file_rename` — 文件级重命名/同卷移动（op `file_rename`，D6，纯离线；opOnly）：`source` + `target` 或 `source` + `newName`；`overwrite` 默认 false（不静默覆盖），`dryRun` 只预检；返回改名前后路径/大小/`renamed`/`contentUnchanged`/`sourceStillExists`。文件被 SW 占用时报 `FILE_LOCKED`，关闭后再试；目标已存在报 `FILE_EXISTS`
- `file_folder` — 本地真实文件夹组织（op `file_folder`，D6，纯离线；opOnly）：`action=list/create/rename/delete`；`root` 默认 `$SW_FORGE_WORK`，`path`/`to` 为 root 下相对路径（反斜杠自动转 `/`，拒绝绝对路径、`..` 与 Windows 非法字符）；`list` 统计各目录直接/含子目录 CAD 文件数与总数（可 `path` 限定子目录、`extensions`/`includeHidden`/`limit`）；`create` 建多级真实目录；`rename` 在 root 内改名/移动，支持 Windows 仅大小写改名；`delete` 只删空目录，非空报 `DIR_NOT_EMPTY`；`create`/`rename`/`delete` 均支持 `dryRun`；不写 `.folders.json`，不改目录内文件内容，移动具体文件用 `file_rename`
- `delivery_audit` — 交付审计 / 证据新鲜度（工具 `sw_forge_delivery_audit`，G5）：`action=audit/affected/retire/unretire`、`run`、`reason`（retire 必填）；纯读录制流水账，检查最后一次几何变更后的 save/export/inspect/view 是否新鲜、近期失败 op 与 verdict、诊断着色是否已 `diag_clear`（未清阻断 `DIAG_TINT_ACTIVE`；带色看图证据不计干净 view 并告警 `VIEW_IS_DIAGNOSTIC`），**S4 起含 `fresh_verify`**（最后几何/导出之后须有成功 `verify_delivery`，且盘上 size/sha256 与核验回执一致，否则 `DELIVERY_STALE`）；退役元数据写日志目录 `retired-runs.json`（不删除原 run），不连 SW

**交付证据链（core，1）**
- `verify_delivery` — 交付证据核验（S4，只有 op 走 `sw_op`，写 op 必带 `doc`，仅零件）：`path`（省略=当前文档，须在最近 run 找到该路径 save/export 回执）、`reopen`（默认 false；true 时关闭并重开 `.sldprt`）、`keep_open`（默认 true）、`rel_tol`、`bbox_tol_mm`、`diag`、`allow_color_override`（默认 false；模型本身需要正式外观配色时显式放行材质覆盖，回执检查标 warn）。先比对盘上 size/mtime/sha256 与回执（不符 `DELIVERY_STALE`，无回执 `DELIVERY_RECEIPT_MISSING`）；随后在 reopen 前后各扫一次诊断着色/面体材质覆盖（带诊断态拒 `DIAG_TINT_ACTIVE`，有覆盖拒 `DIAG_COLOR_RESIDUE`，扫描失败 `DIAG_COLOR_SCAN_FAILED`）；重开时文档脏会拒绝，重开后比对体积/bbox/实体数/曲面体数/建模特征数/特征总数/待重建/特征错误/geometry_diag，不符 `DELIVERY_GEOMETRY_MISMATCH`，并写 `$SW_FORGE_WORK/logs/verify-receipts.json`。纯曲面件（实体数 0、曲面体数 >0）没有实体体积，体积判据标「不适用（纯曲面件）」并改查曲面体数一致且 >0；空件（0 实体 0 曲面）仍失败。纯曲面件快照带 `bodyBBox`（GetBodyBox 并集）：若重开前后 `GetPartBox` 偏差超 `bbox_tol_mm`、但 `bodyBBox` 在容差内一致，`bbox_match` 按一致通过并在 detail 注明 GetPartBox 口径漂移。实机重开约 26–27 s，超 25 s 窗口会回 `pending`，按 jobId 轮询 `/job` 取结果，不要重复提交
- `close` — `doc` `all` `untitled` `save` `force`；`save` — `doc` `path` `overwrite`；`export` — STL/STEP/PDF
- `material` — 指派材料（`name` `database` `config`）；`materials` — 材料诊断（`database` `requested` `list_all`）
- `units`（工具 `sw_doc_units`，core，P1）— 文档单位读写：只传 `doc` 或不传为只读查询；写入参数 `linear`（mm/cm/m/in/ft/ft-in/angstrom/nm/micron/mil/uin，也接受全称、um、in_micro）、`angular`（deg/deg_min/deg_min_sec/rad）、`decimals`（线性小数位 0–8）、`angularDecimals`（角度小数位 0–8）、`linearFormat`（decimal/fraction）、`fractionDenominator`（1–256）、`roundToFraction`；回包 `before`/`after`/`units`（线性+角度单位、显示格式、小数位、原始元组）与 `changed`/`dirty`/`needsSave`。写成功置脏，`save` 后持久化；走文档级 `IModelDoc2` 接口，不改 SolidWorks 系统全局单位设置
- `ref_geometry` — 参考几何显示开关（`action`:status/hide/show/set、`kinds`…）
- `get_props` / `set_props` — 读写自定义属性（`doc` `props`；存盘前写）

## 交付回执与开工卡
   - **交付要有回执**：`save`/`export` 回包带 `receipt={local_copy,size,mtime,sha256}`，交付时把 `sha256` 一起报。`hash=false` 可关；>512 MB 跳过并标 `sha256_skipped`。
   - **开工卡回执**：每次几何写 op / save 的回包带 `data.card`（`mode`/`card`/`part`/`expectSolids`/`actualSolids`/`softMissing`）。`mode=warn` 只是提醒，缺卡也照常执行；`mode=on` 时缺卡回 `NO_WORK_CARD`、实体数与卡不符回 `MULTI_SOLID_VIOLATION`（save 在写盘前就拒）。卡文件 `$SW_FORGE_WORK\cards\<文档名>.json`，必填 `part`/`solidCount`/`features`；开关 `SW_FORGE_CARD_GATE`（off/warn/on，默 warn）。持久设置写 `%APPDATA%\sw-forge\config.json` 的 `card_gate`（swd 起子进程时转成该环境变量，环境变量已设时优先）；当前 `card_gate=on`。装配体无 Part 的实体口径（`geom.solids=-1`）不参与实体数比对。

### 离线测量 `measure` / 标准件库 `library_part` / 文件索引 `file_index` / 交付审计 `delivery_audit`
- 这些工具**只读文件/流水账、不连 SW、不占实机窗口**：`sw_forge_measure_mesh` 只吃 STL（SW 文档先 `sw_forge_export` 导 STL），`sw_forge_library_part` 只读随包标准件库；op `file_index`（opOnly）只读扫描目录/索引；`sw_forge_delivery_audit` 只读 `$SW_FORGE_WORK\logs` 的 run 流水账。
- `measure`：`kind=angle` 支持 `aDir`/`bDir`、`aPoints`/`bPoints`、`aProbe`/`bProbe`（+`meshA`/`meshB` 取最近三角面法向）；只给方向不给 origin 时直线锚在原点，回包 `anchoredAtOrigin`/warnings 会提醒。`kind=gap` 给 `meshA`+`meshB`（可选 `poseA`/`poseB` 四元数位姿）；`kind=thickness` 给 `from`+`direction`（`"+x"`/`"-x"`/向量）+ 1~2 网格，射线落在接缝/顶点时 25 探针投票会把命中线挪到微米级偏移并报 `nudgedMm`/`probeAgreement`；`kind=closest` 给 `mesh`+`points`（≤5000 点）或两网格。别忽视 `watertight=false` 与 warnings。
- `library_part`：99 规格/14 族 ISO/DIN 常用件。`op=list`（`family`/`query`/`limit`）→ `op=get`（看 `params`/`datums`/`bboxMm`/`volumeMm3`/`lods`）→ `op=import`（`specId`、`lod=fit|visual`、`format=step|stl`、可选 `part`/`outDir`；校验 SHA-256 后复制到 `$SW_FORGE_WORK/library_imports` 并回 `path`/`libraryRef`）。import 不自动开 SW：STEP 交给 `sw_forge_open`/`sw_forge_assembly`，STL 可直接给 `sw_forge_measure_mesh` 或 `mesh_import`。装配/检查默认用 `fit`，`visual` 只做显示（可能 `mode=alias-fit`）。
- `file_index`：默认扫 `$SW_FORGE_WORK` 与常用 CAD 后缀；`list/search` 实时只读扫描，`refresh` 把索引原子写到 `$SW_FORGE_WORK\doc-index.json`（可 `indexFile` / `SW_FORGE_DOC_INDEX`），`index` 查缓存索引。`extensions:["*"]` 可扫全部文件；隐藏目录默认跳过，`includeHidden:true` 才进；不修改/改名/移动源文件。**cad_docs 边界**：`file_index` 替代原 `cad_docs` 的文档库清单角色，但只做文件系统级索引（路径/后缀/类型/大小/mtime），不连 SW、不解析 SLDPRT/SLDASM/SLDDRW 内部计量；文档内的单位/材质/配置/路径/更新摘要走 `status` / `inspect` / `units`（需文档已打开），回包 `metadataScope:"filesystem"` 与 `metadataBoundary` 明示该边界。
- `delivery_audit`：交付前跑 `action=audit`（默认最近 run，或给 `run` 子串）：以最后一次几何变更 op 为基准，检查其后 `save`（缺失/过期会阻断 `GEOMETRY_UNSAVED`）、`export`、`inspect`、`view` 是否新鲜、近期失败 op（`FAILED_OP_AFTER_GEOMETRY`）；诊断着色流水（最后 `diag_tint` 未 `diag_clear` → 阻断 `DIAG_TINT_ACTIVE`；带色 `capture`/`view` 不算干净看图证据 → `VIEW_IS_DIAGNOSTIC`）；S4 起 `fresh_verify` 以 `max(最后几何 seq, 最后导出 seq)` 为锚点，要求之后有成功且 verdict 为 pass/warn 的 `verify_delivery`，且盘上文件仍存在、size 一致、sha256 与核验回执一致，缺失/过早/哈希不符追加 `DELIVERY_STALE` blocker 并给 `verify_delivery` refreshHint；`affected` 只回需刷新的检查项与 `refreshHint`；`retire` 必须给 `reason`，只写 sidecar 元数据不删原文件，`unretire` 可恢复。
- `verify_delivery`：交付前生成可复核证据。`save hash=true`（或 export）拿回执后调用：`verify_delivery {doc, reopen:true}` 会关闭重开 `.sldprt`，比对待重建/特征错误/体积/bbox/实体数/曲面体数与特征数，纯曲面件按曲面体数校验（不再因体积缺失/实体数 0 误判），结果写入 `$SW_FORGE_WORK/logs/verify-receipts.json`；`reopen:false` 只核盘上文件与回执，不关文档。文档有未保存修改时拒绝关闭重开（先 `save`）。 **`view`/`capture` 的显示副作用**：出图时会临时切换文档级显示设置（参考几何/地表落影等），SolidWorks 会把文档标脏且无法单独清标记；回包会带 `documentDirty`/`needsSave`/`dirtyNotice`（干净进、脏出时提示）。交付流程固定为 **`view` → `save` → `verify_delivery`**；撞到 `DELIVERY_STALE` 且 `saved_state` 失败时，先补 `save` 再重验，不是几何错误。
- **版本门禁（M6）**：`forge_server._sw()` 连上后读 `RevisionNumber` 主版本，默认只放行已验收 `32`（SW2024 SP0.1）；其他版本回 `SW_HOST_VERSION_UNVERIFIED`（`blocked:true`、`retryable:false`、带 `retry_hint`）。确认兼容可临时设 `SW_FORGE_ALLOW_UNVERIFIED_SW=1`，长期支持改 `capabilities.py` 白名单或 `SW_FORGE_VERIFIED_SW_MAJORS`。

## 诊断着色与交付清理（建模规范条 13）

- **工具**：`diag_tint {scope:"faces"|"bodies"}` 按固定调色板自动全量上色；或 `diag_tint {targets:[...]}` 显式指定——面用 `index`（枚举清单序号）或 `point_mm`（落在面上或在 `tolerance_mm` 内），体用 `body_name`/`body_index`，可带 `color`（`#RRGGBB` 或色名）与 `label`。`diag_clear {}` 扫描全部面/体清掉所有材质覆盖并回读，返回 `clean`/`remainingOverrideCount`。
- **允许的用途**：特征不明显、分不清是哪块面/哪条边时，可临时给面/边/体上色做区分，用于分面识别、结构核对、过程截图对照。
- **临时态**：诊断颜色/材质覆盖只是过程状态，不属于模型外观；带色截图只作内部对照，不得作为成品预览交付。
- **交付前必须清理**：交付前扫描模型所有面/体，清掉全部临时颜色/材质覆盖（如面级 `RemoveMaterialProperty2(1)`），恢复默认外观；不要只清"记得改过的"对象。
- **清理后重新取图**：先清理 → 再重新抓最终预览图/四视图 → 确认画面无残留诊断色 → 才连同零件一起交付。
- **禁止直接交带色件**：不得把带诊断色的零件文件、预览图、看板图直接交付；如模型本身需要配色，应使用正式材料/外观，并与诊断临时色分开管理。
- **出图门禁（capture / view）**：拍照前先查诊断状态 sidecar + 全量扫描面/体材质覆盖；发现诊断态或覆盖默认拒绝出图（分别回 `DIAG_TINT_ACTIVE` / `DIAG_COLOR_RESIDUE`），不生成图片文件。内部校验要拍带色图必须显式传 `allow_diag_color:true`，回包带 `diagnosticColor:true` 和 `colorGateWarning`，这张图只能内部对照、不得交付，也不能算干净成品图证据；确认只是诊断临时色时传 `auto_clear_diag:true`，会先全量清色回读干净再抓（回包 `diagCleared`）；模型正式配色传 `allow_color_override:true`（回包 `formalColors:true`），默认仍拦。
- **交付门禁（verify_delivery）**：哈希/回执检查之后、`reopen` 前后各扫一次（sidecar + 全量面/体覆盖）；诊断态未清回 `DIAG_TINT_ACTIVE`，有材质覆盖回 `DIAG_COLOR_RESIDUE`，扫描失败回 `DIAG_COLOR_SCAN_FAILED`。正式配色需传 `allow_color_override:true`，回执 `diag_color_clean` 检查记 `warn`。门禁不自动改模型；先 `diag_clear` → `save` → `verify_delivery`。
- **离线审计（delivery_audit）**：录制流水里最后一次成功 `diag_tint` 之后没有成功 `diag_clear`（且 `clean` 不为 false）时追加 blocker `DIAG_TINT_ACTIVE`；带诊断色标记的 `capture`/`view` 不计入干净看图证据，最近看图是带色图时追加 `VIEW_IS_DIAGNOSTIC` 警告。`diag_tint`/`diag_clear` 的结果字段（`active`/`clean`/`remainingOverrideCount` 等）由 recorder 精简入账。
