# 真机验收证据包（T35）

> 适用：任何要在 SolidWorks 实机上跑、且事后要能复核的验收（T13 指纹夹具、T30 位姿、装配/工程图、修 bug 后回归）。
> 骨架自动出：`python.exe scripts\\evidence_pack.py --run-log latest`，输出 `work\\reports\\ACC-*.md` + 同名 `.json`。
> 判断类字段（验收人、预期/实际、结论）脚本一律留 `TODO`，不许由脚本代猜。

## 1. 状态三口径（不得互相冒充）

| 字段 | 取值 | 含义 |
|---|---|---|
| `task_status` | `completed` / `blocked` / `failed` / `cancelled` | 任务本身的执行状态；人工复核未清 → `blocked`，**不得**写 `completed` |
| `acceptance_status` | `passed` / `failed` / `partial` / `not_run` | 证据是否齐全、是否满足验收标准；唯一阻塞是待人工复核时可 `passed`，须在备注写明 |
| `manual_review_required` | `true` / `false` | 为 `true` 时不得宣称任务完成 |

**待人工/图纸复核项（2026-12-29）**：图纸歧义/简化项（如 Ø50 孔深白区、未注小孔口倒角 C1 未建）一律在 `verify_delivery {pendingReviews:[...]}` 挂账，回执 `pendingReviews.items` 逐项保持 `pending_manual_review`，验收/交付汇报必须单列“待人工/图纸复核”，不得混进“已完成”；`verify_delivery` 回执 `verdict=warn` 且 `summary.manual_review_required=true` 时 `acceptance_status` 不能记 `passed` 了事、`task_status` 必须 `blocked`，直到人工/图纸确认或明确关闭该项。`verify_delivery` 的 `pending_reviews` warn 行已对应 `manual_review_required=true`、`completion_allowed=false`。

## 2. 必须留的证据（缺一项就是 `partial`）

1. **环境**：SolidWorks 版本/SP、Python、E 仓提交哈希、运行副本版本与是否 reload、桥 pid；
2. **前置**：执行前 SW 进程快照、输出目录执行前不存在、本轮自有文档清单、明确不动哪些既有文档；
3. **每轮**：run 日志路径、`save`/`export` 回执的 `sha256`、`verify_delivery {doc, reopen:true}` 结果、导出回读（STEP/PDF）、看图或规则检查、Artifact Ledger 三态；
4. **清理**：只关本轮登记文档、无 `CloseAll`、不猜进程所有权、清理后残留检查；
5. **失败轮**：同样留档（日志、回执、截图/导出件、错误原文），不许只留成功轮。

## 3. 脚本自动填的部分（零 COM）

| 章节 | 自动来源 |
|---|---|
| §1 时间/提交/契约版本 | run jsonl `session` 头 + `git -C C:\Temp\sw-forge\repo rev-parse --short HEAD` |
| §2 Python/桥 pid/opDir | `session` 头（`python` / `pid` / `cwd` / `version` / `ops`） |
| §3 文档清单 | 日志中每条 op 的 `doc.title/path/dirty/solids`，取末态 |
| §4 轮次表 + 失败明细 | `journal_mark` 切轮；按 `ok:false` 列 `code` 与 `msg` 摘要；失败码直方图 |
| §8 汇总 | `verify_delivery` 次数与末次 `ok`/`code`（缺了要补跑，不得用旧回执冒充） |
| §9 证据索引 | 每个文档最后一次成功 `save`/`export` 的 `res.receipt.sha256`，并**重算盘上 sha256** 比对 |

比对结论四种：`MATCH` / `SHA_MISMATCH`（save 之后文件又被改，交付必须重新验）/ `FILE_MISSING`（导出件没落盘，直接判失败；**测试件按验收流程已删时也会是这一态，须在备注写明"删除前 sha 与回执一致"**）/ `NO_RECEIPT_SHA`（回执没带 sha，补跑）。

> **一次验收 ≠ 一个 run 文件**（2026-12-28 实测）：同一次验收的 op 会被桥切进多个 `run-*.jsonl`（当天散在 `204951-4784` / `210201-15996` / `210257-35448` 三个文件）。只用 `--run-log latest` 会只统计到最后一段（3 op / 0 失败），把 20 op / 5 失败的真实情况丢掉。**默认按多文件 + 时间窗取证据。**

> **并发会话会污染同窗口的日志**：别的会话在自己的 run 文件里写 `journal_mark`、甚至 `SW_INSTANCE_MISMATCH` 的 op，合并后可能落进同一时间窗。脚本不猜来源，只做时间窗过滤；**填表时要把非本次的轮次（mark 内容明显不属于本项）在 §4 结论列标注"并发会话，不计入本次"**，并在 §3 文档清单里划掉不属于本轮的文档。

## 4. 用法

```powershell
# 最新 run 自动出骨架（只适合单人干净环境）
python.exe scripts\evidence_pack.py --run-log latest --item T13 --sw-version "SW2025 SP5.0"

# 推荐：多文件（recent:N / glob 也行）+ 时间窗，把并发 op 剔掉
python.exe scripts\evidence_pack.py --run-log "recent:4" `
  --since "2026-12-28 20:55:32" --until "2026-12-28 21:03:20" `
  --record-id ACC-20261228-01 --item T35 --sw-version "SW2025 SP5.0" --runtime "<副本>（已同步 reload）" --out-dir "<本轮新建输出目录>"

# 直接点名多个文件（分号或逗号分隔）
python.exe scripts\evidence_pack.py --run-log "<a.jsonl>;<b.jsonl>"

# 离线自检（4 夹具：全成功 / 含失败+坏行+sha 不符 / 渲染留 TODO / 跨 run 合并+时间窗），不连 SW
python.exe scripts\evidence_pack.py --check
```

## 5. 与 T35 评测口径的接口

证据包 `.json` 只描述一次实机验收；要进指标统计，另按 §4 表格补用例进 `scripts\regression_eval_summary.py` 的输入清单：

- `kind` = `nominal` | `fault_injection` | `boundary` | `safety`；
- `expected_terminal` = `pass` | `warn` | `fail` | `blocked` | `manual_review`；
- 注入故障与安全用例**只进** robustness/safety，不进 `nominal` 分母；
- `handler_claimed_success=true` 但 `actual_geometry_ok`/`evidence_ok` 为 false → 计假成功，目标逃逸率 0。

## 6. 常见错法

- 用 `status` 的“开着且干净”当验收证据 —— 不算，必须有 `verify_delivery` 回执；
- 拿旧 run 的 sha256 写新回执 —— 脚本 §9 会因 `SHA_MISMATCH` 暴露；
- 失败轮删掉只留成功轮 —— 漏看率与 robustness 都会失真；
- 只用 `--run-log latest` 就下结论 —— 桥会把一次验收切成多个 run，漏段即漏失败；
- 不设 `--since/--until` 就合并多文件 —— 并发会话的 op 会被算成本次证据；
- 把离线 deterministic 通过率写成生产 SLA —— 不是一回事。
