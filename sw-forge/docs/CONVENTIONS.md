# 工程纪律（本仓自己给自己立的规矩）

> 这里的规矩来自 SW Forge 自身迭代中的经验与事故复盘：
> 单体文件膨胀、事故只活在聊天里、提交不可回溯，这三件事最容易反复咬项目。
> 规矩不写"应该"，写可判定的门槛。

## 1. 单文件 3000 行红线

**红线：单个源码文件超过 3000 行即拆，不再往上加。**

历史反例数据：

| 文件 | 行数 | 体积 | 被改次数 |
| --- | --- | --- | --- |
| 单体脚本 | 16 902 | 923 KB | — |
| 桥文件 | 8 941 | 489 KB | 29 |
| 门禁文件 | 8 701 | — | 24 |

桥文件 + 门禁文件占了全仓 38 MB 的 3.8%，却是改动最集中的两个文件：
每次重构都在这两个文件里动刀，动刀又制造新的耦合。**膨胀不是"代码多"，是"改动半径失控"。**

本仓现状（2026-12-26 更新，`diff-installed.ps1` 同批数据）：

| 文件 | 行数 | 判定 |
| --- | --- | --- |
| `packages/core/py/sw_com.py` | 521 | 安全（兼容门面，详见 1.2） |
| `packages/core/py/sw_sketch.py` | 2,300 | 安全（本次拆分最大模块） |
| `packages/feature/py/ops_feature.py` | 1,223 | 安全 |
| `packages/core/py/dfm/dfm_review.py` | 1,066 | 安全 |

拆分判据（满足任一条就拆，不必凑满三条）：

1. 一个文件里同时出现"COM 调用"和"业务判定"——两者生命周期不同，混在一起就没法单测；
2. 同一文件被两类不相关 op 引用（如草图 / 工程图）；
3. 一次改动要在文件里跳 4 个以上不相邻区段。

`sw_com.py` 已按职责拆为 10 个模块 + 兼容门面，`sw_com.py` 只做兼容导出与 monkeypatch 代理，`sw_core.py` 承担连接、错误码与 COM 底座。详见 1.2。
**拆分前先补齐该段的行为快照**（同类 op 的入参/出参各跑一遍存 JSON），否则拆完没法证明行为没变。

### 1.1 core 拆分执行约定（2026-12-26 定稿，阶段 A 已完成）

**基线口径**：**99 工具**（core 30）/ **137 op** / **3 MCP** / **38 opOnly**；8 个包（core / feature / surface / mesh / param / drawing / sheetmetal / analysis）。core 共 **60 op**，其中 core 自身 opOnly **29 个**。`drawing` op 由 core 的 `ops_document.py` 提供、被 drawing 包 `sw_dwg_view` 调用，必须保留在 core 加载链路，不得下放或改名。

**前置治理（已完成，不重复混入下一步）**：

- 第一批命名消歧（commit `d94b611`）：`sw_forge_measure` → `sw_forge_measure_mesh`；孔工具改名 `sw_feat_hole_simple` / `sw_feat_hole_wizard` / `sw_feat_hole_wizard_table`。旧 JS 名不留别名，MCP op 名不变。
- 第二批入口瘦身（commit `aee9a9a`）：15 个低频开发/日志/文件/运维 JS 工具下沉为 opOnly；工具 114 → 99（core 45 → 30，opOnly 23 → 38），op 137 不变；按约定本地提交、未 push。

**阶段 A：core 内部模块拆分（2026-12-26 已落地）**

- **范围铁律**：只拆 core 内部模块，不改包边界、工具名、op 名、参数、MCP/桥接口，不改“只装 core 就能跑”的承诺。`sw_com.py`、`forge_server.py`、`forge_mcp.py`、`recorder.py`、`doc_guard.py`、`plan_gate.py`、`work_card.py`、`paths.py`、`support_levels.py` 等公共底座留在 core。
- **原 `ops_doc.py`（1,906 行 / 24 op）拆为**：
  - `doc_helpers.py`：文档类 op 共享辅助（参数白名单、文档名、tests 目录与测试件命名、附件命名、hash/回执、保存前关闭、`make_op_registry()`），不带 `@op`；
  - `ops_document.py`（11 个 op）：`status` / `new` / `open` / `close` / `census` / `build` / `doc_tree` / `inspect` / `save` / `export` / `drawing`；
  - `ops_props.py`（4 个 op）：`get_props` / `set_props` / `material` / `materials`；
  - `ops_view.py`（3 个 op）：`view` / `section` / `capture`；
  - `ops_sketch_datum.py`（6 个 op）：`dimension` / `plane` / `axis` / `sketch_face` / `ref_geometry` / `sketch_lengths`。
- **自动发现约定**：每个 `ops_*.py` 通过 `OPS, op = make_op_registry()` 各自导出独立 `OPS` 字典，不允许跨文件共用或重复注册 op 名；`ops_doc.py` 拆空后删除。`ops_dev.py` 改引 `doc_helpers`，`ops_delivery.py` 与 `scripts/regression_verify_surface.py` 改引 `ops_document`。
- **验收门禁**（以后继续拆 core 同样适用）：`python scripts/contract.py --check`；`node scripts/check-syntax.mjs`；`node scripts/smoke-hole-toolbox.mjs`；`python scripts/regression_bug_report.py`；`python scripts/regression_verify_surface.py`；核对 core 60 op 名字集合与参数零变化、计数保持 99 / 137 / 3 / 38、`drawing` op 仍可加载、ForgeDock 技能树 `classificationIssues=0`；同步运行副本 `C:\Temp\sw-forge` 后 `POST 127.0.0.1:47901/reload` 返回 `ready:true, opCount:137` 并重启 ForgeDock；本地 commit，不主动 push。

**阶段 B（暂缓，未经重新确认不执行）**

- 现阶段不新增 `sw-forge-assembly` 等独立包：`ops_assembly.py` 原设计明确只操作当前活动文档，拆包会增加 bundles 配置与宿主重启成本，并破坏“只装 core 就能跑”的承诺。
- 只有同时满足以下条件才重新评估：阶段 A 后 core 仍明显过大或职责混杂；用户明确接受安装形态变化；新增包在宿主 bundles、ForgeDock 技能树、安装脚本与发布流程中的成本可接受。候选顺序可先看 assembly（`assembly.js` 3 工具 + `ops_assembly.py` 4 op + `ops_motion.py` 1 op），但必须单独确认，不能自动执行。

**变更记录**

- 2026-12-26：初版定稿；阶段 A 落地并归档到本节，原独立方案记录删除。后续方案变更只在本条下追加日期、原因和确认人，不静默改口径。

### 1.2 `sw_com.py` 拆分（2026-12-26 已落地）

**边界**：只拆 core 内部模块，不改包边界、工具名、op 名、参数、MCP/桥接口；`sw_com` 对外导出面（含私有 helper）保持不变，既有 166 处 `sw_com.<attr>` 调用与回归脚本 monkeypatch 不改。基线仍为 **99 工具 / 137 op / 3 MCP / 38 opOnly**，core 60 op 参数零变化；阶段 B「新增 `sw-forge-assembly` 独立包」继续暂缓。

**模块划分（全部低于 3000 行）**：

| 模块 | 行数 | 职责 |
| --- | --- | --- |
| `sw_core.py` | 784 | 连接/错误码/常量/COM 批处理；`_value`、`_byref_*`、`select_by_id2`、`_doc_type`、`_require_part*`、`_select`、`_point`、`_xy`、`_sketch_face_core`、生效版 `_selection_count`、`sw_process_id` |
| `sw_document.py` | 1,137 | 文档生命周期：active/config、open/focus/save/close、scratch、memory/pid、`new_document`、`get_status`、`needs_rebuild` |
| `sw_read.py` | 1,142 | features、特征树、mass/bbox、`part_summary`、`geometry_snapshot/diag`、`rollback`、材料与自定义属性 |
| `sw_datum.py` | 951 | 基准面/轴、`select_plane`、`ref_plane*`、`plane_on_curve`、`face_view_candidates` |
| `sw_sketch.py` | 2,300 | 草图 2D 几何/投影/实体绘制/约束/尺寸应用、`sketch`、`sketch_on_face`、共享段辅助 |
| `sw_dimension.py` | 534 | `dimension`、自动标注、`iter_display_dimensions`、`_activate_doc` |
| `sw_feature.py` | 2,197 | extrude/revolve/loft/sweep、`build`、`rebuild`、hole/pattern/fillet/chamfer/shell |
| `sw_view.py` | 567 | 参考几何显示、`view_display_toggle`、`section_view` 及剖面辅助 |
| `sw_drawing.py` | 2,029 | 工程图模板/视图/布局/`drawing_from_model`/标题栏/尺寸导入、视图底层辅助 |
| `sw_drawing_anno.py` | 1,851 | 工程图 2D 拾取/尺寸/公差/粗糙度/基准，单向依赖 `sw_drawing` |
| `sw_com.py` | 521 | 兼容门面：显式 re-export 全部 335 函数 / 2 类 / 86 常量；`__setattr__` 把 `sw_com.X = fake` 同步到持有同名全局的各子模块（无同名时广播到全部子模块，兼容运行期注入 `log`） |

**断环与去重**：依赖方向为 `sw_core → sw_document → sw_read → sw_datum → sw_sketch → sw_dimension → sw_feature`，并有 `sw_datum → sw_view`、`sw_dimension → sw_drawing → sw_drawing_anno`，无反向循环。`sw_process_id` 移入 core；`needs_rebuild` 移入 document；`_point`/`_xy`/`_sketch_face_core` 移入 core；`rollback` 归 read；原 10742–10936 视图辅助归 drawing。同名重复定义的 `_selection_count` 只保留实际生效的 11277 版本（`int | None`）并移入 core，6954 死定义删除。模块源码 AST 与原 `sw_com.py` 对应节点逐项比对一致（唯一删除项为死函数）。

**行为快照与验收**：

- `scripts/snapshot_sw_com.py`：`--static` 对比 API 形状与常量（335 / 2 / 86）；`--live` 通过桥 `/op` 跑 17 条固定配方（特征主链、草图/基准/读数、参考几何、剖面 on/off、属性、保存、工程图、最终 inspect），测试件 `dev_new` 创建并在 finally `dev_close delete=true` 清理。基线在 `scripts/sw_com_snapshot_baseline.json`。
- 2026-12-26 实机（SW2025）验收：拆分前录制并复核 live 基线 PASS；拆分后 `--static` PASS、`--live` PASS（17 条一致）、`contract.py --check` OK（99 / 137 / 3 / 38）、`check-syntax.mjs` 148/148、`smoke-hole-toolbox.mjs` PASS；`regression_bug_report`、`regression_verify_surface`、`regression_annotation_t26`、`regression_tolerance_t25`、`regression_loft_q5`、`regression_spatial_t30`、`regression_sweep_twist_t2`、`regression_feature_edit_unsupported`、`regression_flex_edit_f7`、`regression_loft_edit_f4`、`regression_sweep_edit_f5`、`regression_sheetmetal_surface_edit`、`regression_check_retention`、`regression_replay_t15_t17` 等 monkeypatch/离线回归均 PASS；ForgeDock 技能树计数 99 / 137 / 3 / 38、`unclassified=0`、`classificationIssues=[]`；同步运行副本后 `POST 127.0.0.1:47901/reload` 返回 `ready:true, opCount:137`，重载后 live 快照与 `regression_hole_wizard` 实机 PASS。

**变更记录**：

- 2026-12-26：`sw_com.py` 拆分落地并归档到本节，原独立草案文件删除。以后只追加日期、原因和确认人，不静默改口径。

## 2. 事故写进代码注释，带日期 / 时长 / 根因

不要写在 issue、聊天或日报里。半年后只有代码还在。

```
# 实测（2026-10-30 四工位转台，15h）：wave2 总装房 06:03 之后 2 小时 03 分零产物，
#   心跳一直是活的 → 看板报"正在跑"，主代理做了 8 轮逐字相同的轮询，烧掉 5 小时 40 分。
# 根因：只测存活、不测进展。修复：progress_stalled 字段，只翻 safe_to_restart，不改 state。
```

本仓已按此写的有：`swd.py` 的 `NO_PROGRESS_SEC`（O3）、`WINDOW_SEC`（O1）、
`BridgeServer.allow_reuse_address`（SO_REUSEADDR 假绑定）。

**事故 → 次日落地字段**。不留"以后再说"：过一夜就想不起来当时看到的是什么了。

## 3. 提交信息必须能回溯

- 禁止："小更新，不用管"、"修复了一些已知bug"、"update"。
- 禁止整目录"上传覆盖"式提交（历史上出现过批量上传覆盖改动、次日才恢复的事故）。
  覆盖事故一律用 `git` 正常提交，不用网页上传。
- 格式：`type(scope): 一句结论` + 正文列"改了什么 / 为什么 / 验收怎么做的"。
  允许攒批推送，但**每批内部必须是可分的小提交**（`git commit` 可以细，`push` 可以粗）。

## 4. 编码与换行

| 类型 | 编码 | 原因 |
| --- | --- | --- |
| `.py` `.js` `.mjs` `.json` `.md` | UTF-8 **无 BOM** | 带 BOM 的 JSON 直接解析失败 |
| `profiles/*/package.json` | UTF-8 **无 BOM** | 带 BOM 会让宿主启动即崩 |
| `.ps1`（含中文） | UTF-8 **带 BOM** | Windows PowerShell 5.1 用 ANSI 解无 BOM 的 UTF-8 → 中文字符串被切坏 → **解析报错**（实测 `字符串缺少终止符`）。新装 Win10/11 默认只有 5.1 |
| `.cmd` | ASCII | 避免代码页问题 |

换行：仓库 `core.autocrlf=true`，blob 存 LF。**不要**用脚本批量改写已有大文件的换行——
会把 8000 行的文件变成全量 diff（本仓踩过，靠 `hash-object -w --no-filters` 才救回来）。

## 5. 改完必做的两步

1. `scripts\diff-installed.ps1` —— 看仓库与已安装副本（`node_modules` 里的**实副本**）逐文件 sha256 差异。
   跳过这步的典型症状是"改了、重载了、没生效"，然后开始怀疑人生。
2. 重载。插件目录是**整目录 sha256 指纹**：改完任何文件（含 README/CHANGELOG）都要最后再热重载，
   重载后不得再写该目录，否则钩子异常累计到阈值会被熔断摘除。

## 6. 同一件事只写一处

反例：历史上曾同时维护两个版本号后缀不同的安装脚本，
两个都活、名字很接近、没有任何一处说明"当前该用哪个"。跑错脚本比不装更糟。

本仓对应约束：部署步骤只写在 `tools/sw-forge-bridge/README.md` 的"部署检查单"，
其它文档只做链接，不复述步骤。

工具 / op / MCP 工具的账本同理：唯一同源是根目录 `contract.json`（`scripts\contract.py` 从代码扫描生成），
README / TOOLS / SKILL 里的计数只许用 `python scripts\contract.py --sync` 改，不手改；`--check` 是门禁。

## 7. 版本号与发版收口

平时改动只写 CHANGELOG 的 `[未发布]` 段，**不抬任何版本号**；发版时再按 `docs/RELEASE.md` 统一修改根 `package.json`、8 个子包 `package.json`、`forge_server.VERSION`，并同步装机副本与豆包 skill。发版步骤与检查清单只维护在 `docs/RELEASE.md`，其他文档不复述。

## 8. 改动只有一个入口：E 源仓

**所有改动先进 `C:\Temp\sw-forge`（git 仓），再覆盖到 `C:\Temp\sw-forge`（运行副本）。** D 的 git 历史独立、不对外推送，只当运行环境用。

- **禁止在 D 上直接改代码**。SW 占用、桥跑着不舒服都不是理由——真在 D 上临时改了，必须当天回同步到 E 并提交，否则下次 E→D 全量覆盖会把它抹掉。
- 覆盖后必须逐文件 sha256 对账，三态都要为 0：`only-in-D=0`、`only-in-E=0`、`differs=0`。
- 覆盖范围排除运行态目录：`.git`、`__pycache__`、`node_modules`、`out`、`tests`、`logs`、`dist`、`build`。
- 覆盖完重启桥（`sw.ps1 down` → `up` → 发一个 `status` 触发子进程懒启动），再核 `/health` 的 `child=running`、`ready=true`、`opCount` 与契约一致。
- 回同步判方向只认证据：内容为准，`LastWriteTime` 只做辅助；两侧都有改动时以"包含关系"判断谁是真超集（例如 D 的 ForgeDock 计数功能是 E 的超集，就整块搬回 E，而不是拿旧文件盖新的）。

## 9. 工具代码优化口径

目标：**提高可读性，减少繁琐和干扰**。回归、编译、reload、标记扫描只能证明"没坏"，不能证明"变好"。

### 9.1 改动边界

1. 一次只处理一个工具或同一工具的一组直接逻辑，不动并行改动。
2. 行为不变：op 名、参数、默认值、装饰器、报错码、回包字段、执行顺序和副作用都不变。
3. 工具主体直接放在对应 `ops_*.py` 的 `@op` 函数里，按 action/阶段顺序直读。不保留或新增只为转发而存在的 `*_impl.py`，也不通过参数列表注入 `_bad`、`_bool`、`_first`、`json`、`os`、`time` 等依赖来搬运函数。
4. 只有跨工具复用或本身是独立算法时才保留独立模块/helper；只有一个调用点的 helper 不新增。
5. 同一工具被多个重构提交叠过时（例如先拆 `*_impl.py` 再拆 helper），先用 `git log --oneline -- <相关文件>` 查全：只回退最近一个提交只能记"该提交已回退"，工具本身不算完成；必须追到优化前基线或整理到干净后才能打勾。

### 9.2 具体判定

- **合格（瘦身）**：涉及文件合计 `git diff --numstat` 净下降，且减少的是重复分支、重复回包字典、重复文件写入、死代码或多余委托/依赖之一。
- **合格（结构整理）**：行数不增或略增，但能具体列出减少的重复路径、嵌套层级、跳转次数或散落状态；说不出具体项就不算。
- **不合格**：函数变短但涉及文件总行数或 `def` 数量增加；新增包装/转接/参数注入；只把代码搬进 helper 或新文件；单调用点 helper；把多行压成一行；删有效注释或空行；缩短有意义的命名。

### 9.3 自检清单（逐项核对）

1. 打开目标 `ops_*.py`，不跳去别的模块就能看懂该工具主流程。
2. 该工具没有残留的 `*_impl.py` 转发层和无用依赖注入。
3. 本次没有新增只被调用一次的 helper/包装。
4. 重复的文件写入、回包字典、报告读取或错误分支已合并，或写明为什么不能合。
5. 看完 diff，作为之后接手改这个工具的人，找定义更少、跳转更少、重复代码更少。
6. 任一项为"否"：继续返工，不打勾、不标"已优化"。

### 9.4 标记与收尾

1. 完成自检后才在工具函数末尾写 `# YYYY-MM-DD 已进行优化 fp=xxxxxxxx`；直接内联且无委托模块时不写 `impl=`/`deps=`，仍有残留委托层的不标。
2. 跑对应 `scripts/regression_*.py` 并在 `slim_marks.dev_optimized(repo)` 核对无新增 invalid。
3. 同步运行副本 `D:\Forge Dock\sw-forge`；若删除了 `*_impl.py`，运行副本里的同名文件也要删掉。
4. POST `/reload` 核对 `opCount` 不变（遇 `JOB_RUNNING` 等待重试，不 force）。
5. 只暂存并本地提交本任务文件，不推远端。
6. 汇报必须写：`git diff --numstat` 净增删、清掉了哪些旧层、具体合并了哪些重复/繁琐点、归类（瘦身/结构整理）、回归结果和提交号。

### 9.5 扫描工具判定规则

1. **优化标记**：函数末尾写 `# YYYY-MM-DD 已进行优化 fp=xxxxxxxx`；改动函数后 AST 指纹变化即判定失效，必须重算。有委托模块时按 `impl=` / `deps=` 一并校验。
2. **稳定观察**：同一函数连续 3 次跨天全量扫描无改动且全部检查通过，记为 `stable`；稳定后不按时间自动过期，超过 7 天未复核只作复核提醒，不撤销稳定状态。
3. **Beta（低频观察）**：只由扫描工具按累计成功使用次数判定：
   - 累计成功使用次数 `< 10` → ForgeDock 显示 `Beta` 角标；达到 10 次自动取消。
   - 按工具统计；op 叶继承所属工具的累计次数；只有 op 的工具按 op 自身累计次数。
   - 没有 usage 快照时不标记 Beta（`available=false`），不批量默认标 Beta。
   - 全局概览、能力包视图和架构视图的汇总 Beta 计数统一按此规则从叶重算，不读 `support_levels.py` 的正式等级；正式 `experimental` 优先于 Beta，同一叶不重复计数。
   - 架构视图的 op 叶按所属工具用量继承判定；op-only 按自身用量判定。
   - 界面提示写明“累计成功使用不足 10 次”，只表示低频观察，不表示工具不稳定。
   - Beta 不写入 `support_levels.py`、不改变正式支持等级、不产生调用 `warning`，也不允许用手工名单覆盖或自动解除后回写。

### 9.6 正式支持等级与 Beta 边界

1. `support_levels.py` 只登记正式支持等级：`stable` / `experimental` / `planned` / `deprecated`；`beta` 不再手工登记，`contract.py --check` 发现手工 `beta` 直接报错。
2. `stable` 表示功能可用、接口稳定；`experimental` 表示功能受限、平台/版本不适配或尚未验证，人工解除并保留回包 `warning`。
3. 功能受限或未验证必须归 `experimental`，不能借扫描 Beta 代替；扫描 Beta 只表示使用频次低，两者互不改写。
4. 新工具或使用不足 10 次显示 Beta 属正常流程，不需要手工清标；用满 10 次后自动消失。

