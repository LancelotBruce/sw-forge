# 工程纪律（本仓自己给自己立的规矩）

> 来源：对上游 `fyjgtddco/DSH-SW-and-CAD` 的 59 提交历史对照（2026-08-19 → 2026-12-11）。
> 那套代码能力很强，但三件事反复咬它：单体文件膨胀、事故只活在聊天里、提交不可回溯。
> 这里逐条反着立。规矩不写"应该"，写可判定的门槛。

## 1. 单文件 3000 行红线

**红线：单个源码文件超过 3000 行即拆，不再往上加。**

反例数据（上游实测，同一仓库）：

| 文件 | 行数 | 体积 | 被改次数 |
| --- | --- | --- | --- |
| `swapi.py` | 16 902 | 923 KB | — |
| `sw_bridge.py` | 8 941 | 489 KB | 29 |
| `mode_gate.py` | 8 701 | — | 24 |

`sw_bridge.py` + `mode_gate.py` 占了全仓 38 MB 的 3.8%，却是改动最集中的两个文件：
每次重构都在这两个文件里动刀，动刀又制造新的耦合。**膨胀不是"代码多"，是"改动半径失控"。**

本仓现状（2026-12-26 更新，`diff-installed.ps1` 同批数据）：

| 文件 | 行数 | 判定 |
| --- | --- | --- |
| `packages/core/py/sw_com.py` | 13 221 / 571 KB | **已越线 4.4 倍，待拆** |
| `packages/feature/py/ops_feature.py` | 1 223 | 安全 |
| `packages/core/py/dfm/dfm_review.py` | 1 066 | 安全 |

拆分判据（满足任一条就拆，不必凑满三条）：

1. 一个文件里同时出现"COM 调用"和"业务判定"——两者生命周期不同，混在一起就没法单测；
2. 同一文件被两类不相关 op 引用（如草图 / 工程图）；
3. 一次改动要在文件里跳 4 个以上不相邻区段。

`sw_com.py` 的建议切法：按 `草图 / 特征 / 装配 / 工程图 / 读数` 五段拆，`sw_com.py` 只留连接与错误码翻译。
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
- **验收门禁**（以后继续拆 core 同样适用）：`python scripts/contract.py --check`；`node scripts/check-syntax.mjs`；`node scripts/smoke-hole-toolbox.mjs`；`python scripts/regression_bug_report.py`；`python scripts/regression_verify_surface.py`；核对 core 60 op 名字集合与参数零变化、计数保持 99 / 137 / 3 / 38、`drawing` op 仍可加载、ForgeDock 技能树 `classificationIssues=0`；同步运行副本 `D:\Forge Dock\sw-forge` 后 `POST 127.0.0.1:47901/reload` 返回 `ready:true, opCount:137` 并重启 ForgeDock；本地 commit，不主动 push。

**阶段 B（暂缓，未经重新确认不执行）**

- 现阶段不新增 `sw-forge-assembly` 等独立包：`ops_assembly.py` 原设计明确只操作当前活动文档，拆包会增加 bundles 配置与 DSH 重启成本，并破坏“只装 core 就能跑”的承诺。
- 只有同时满足以下条件才重新评估：阶段 A 后 core 仍明显过大或职责混杂；用户明确接受安装形态变化；新增包在 DSH bundles、ForgeDock 技能树、安装脚本与发布流程中的成本可接受。候选顺序可先看 assembly（`assembly.js` 3 工具 + `ops_assembly.py` 4 op + `ops_motion.py` 1 op），但必须单独确认，不能自动执行。

**变更记录**

- 2026-12-26：初版定稿；阶段 A 落地并归档到本节，原独立方案记录删除。后续方案变更只在本条下追加日期、原因和确认人，不静默改口径。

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
- 禁止整目录"上传覆盖"式提交（上游 8 月有 6 次 `Add files via upload` / `Delete ...`，
  其中 `9447c18` 覆盖掉 4 处改动，次日才 `restore` 回来）。覆盖事故一律用 `git` 正常提交，不用网页上传。
- 格式：`type(scope): 一句结论` + 正文列"改了什么 / 为什么 / 验收怎么做的"。
  允许攒批推送，但**每批内部必须是可分的小提交**（`git commit` 可以细，`push` 可以粗）。

## 4. 编码与换行

| 类型 | 编码 | 原因 |
| --- | --- | --- |
| `.py` `.js` `.mjs` `.json` `.md` | UTF-8 **无 BOM** | 带 BOM 的 JSON 直接解析失败 |
| `profiles/*/package.json` | UTF-8 **无 BOM** | 带 BOM 会让 DSH host 启动即崩 |
| `.ps1`（含中文） | UTF-8 **带 BOM** | Windows PowerShell 5.1 用 ANSI 解无 BOM 的 UTF-8 → 中文字符串被切坏 → **解析报错**（实测 `字符串缺少终止符`）。新装 Win10/11 默认只有 5.1 |
| `.cmd` | ASCII | 避免代码页问题 |

换行：仓库 `core.autocrlf=true`，blob 存 LF。**不要**用脚本批量改写已有大文件的换行——
会把 8000 行的文件变成全量 diff（本仓踩过，靠 `hash-object -w --no-filters` 才救回来）。

## 5. 改完必做的两步

1. `scripts\diff-installed.ps1` —— 看仓库与 DSH 已安装副本（`node_modules` 里的**实副本**）逐文件 sha256 差异。
   跳过这步的典型症状是"改了、重载了、没生效"，然后开始怀疑人生。
2. 重载。插件目录是**整目录 sha256 指纹**：改完任何文件（含 README/CHANGELOG）都要最后再热重载，
   重载后不得再写该目录，否则钩子异常累计到阈值会被熔断摘除。

## 6. 同一件事只写一处

反例：上游同时维护 `install.ps1`（0.1.x）与 `install-0.2.0.ps1`（0.2.x），
两个都活、名字差三个字符、没有任何一处说明"当前该用哪个"。跑错脚本比不装更糟。

本仓对应约束：部署步骤只写在 `tools/sw-forge-bridge/README.md` 的"部署检查单"，
其它文档只做链接，不复述步骤。

工具 / op / MCP 工具的账本同理：唯一同源是根目录 `contract.json`（`scripts\contract.py` 从代码扫描生成），
README / TOOLS / SKILL 里的计数只许用 `python scripts\contract.py --sync` 改，不手改；`--check` 是门禁。

## 7. 版本号与发版收口

平时改动只写 CHANGELOG 的 `[未发布]` 段，**不抬任何版本号**；发版时再按 `docs/RELEASE.md` 统一修改根 `package.json`、8 个子包 `package.json`、`forge_server.VERSION`，并同步装机副本与豆包 skill。发版步骤与检查清单只维护在 `docs/RELEASE.md`，其他文档不复述。
