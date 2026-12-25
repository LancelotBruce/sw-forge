# 逐特征重放的同步、检查点与对比报告（T15 + T17）

> 定位：测试 / 工作区侧夹具与助手，**不接入默认 op**，不改生产 `build` 白名单，也不提前实现条件项 T20 的正式 `feature_replay`。

## 1. 三块脚本各管什么

| 脚本 | 职责 | 主要入口 |
| --- | --- | --- |
| `scripts/replay_sync.py` | 单步重建同步、只读事实采集、轻量检查点 | `rebuild_sync`、`probe_doc_facts`、`ReplayCheckpoint`、`ReplaySyncError` |
| `scripts/replay_compare.py` | T15 L1/L2 对比门，以及 T15 + T17 联合报告 | `compare_facts`、`build_replay_report`、`write_report` |
| `scripts/replay_anchor_t16_t18.py` | 双钩船锚实机逐特征重放夹具（测试样本，不是通用建模器） | 直接运行，支持 `REPLAY_WAIT_MODE=sync\|legacy` |
| `scripts/regression_replay_t15_t17.py` | 离线回归（不启动 SolidWorks） | `--only T17` 或全跑 |

## 2. 实际重放流程怎么接线

每一步只做四件事，不再到处写死 `time.sleep` + 全树扫描：

1. 操作前记录 `before_tree = sw_com.tree_items(doc)`；
2. 调用对应建模 op，拿到新特征名（能拿到就作为 `expect_name` 传给同步助手）；
3. 调用 `rebuild_sync(doc, before_tree, expect_type, step_id=..., expect_name=...)`：
   - 内部先 `ForceRebuild3`，再从重建返回后开始算超时；
   - 快速路径只看 `FeatureByName`（已知名称）或 `GetLastFeatureAdded`（未知名称），实测约 20–40 ms；
   - 只有最后特征不是目标（如派生草图）才回退扫一次 `tree_items`；
   - 稳定后返回 `elapsed_ms / wait_ms / polls / new_features / matched_features / tree_scanned`；
4. 关键步骤调用 `probe_doc_facts` 或轻量快照，再用 `ReplayCheckpoint.record(...)` 复制一份 SLDPRT 并原子更新 `index.json`。

最小骨架：

```python
from replay_sync import ReplayCheckpoint, ReplaySyncError, probe_doc_facts, rebuild_sync

ckpt = ReplayCheckpoint(r"<work>\replay_checkpoints", "anchor_t16_t18")
before = sw.tree_items(doc)
# ... 调用建模 op ...
try:
    sync = rebuild_sync(doc, before_tree=before, expect_type="FillRefSurface",
                        step_id="root_cap", expect_name=feat_name, timeout_s=1.2)
except ReplaySyncError as exc:
    ckpt.fail(exc.step_id, str(exc), elapsed_ms=exc.elapsed_ms)
    raise
ckpt.record("root_cap", feat_name, "FillRefSurface", snapshot,
            saved_doc_path=str(out_path), sync_result=sync)
```

## 3. 与 T15 报告怎么组合

`replay_compare.py` 的 `build_replay_report(template, replay, sync_events=..., checkpoint=..., elapsed_s=..., wait_mode=...)` 直接在 T15 `compare_facts` 报告上追加 `execution` 段，**不改变 L1/L2 判定逻辑**：

- `verdict` / `checks` / `deltas`：仍由 T15 对比门给出；
- `execution.sync_count` / `sync_total_ms` / `sync_wait_ms` / `poll_total`；
- `execution.tree_scans`：走了回退全树扫描的步骤数；
- `execution.slowest_step`：最慢步骤及耗时，便于定位拖慢点；
- `execution.steps`：逐步 `step_id / expected_type / elapsed_ms / wait_ms / polls / tree_scanned`；
- `execution.checkpoint`：`ReplayCheckpoint.resume_info()`，含最近检查点、已完成步骤与最近失败；
- `execution.elapsed_s` / `wait_mode`：整轮耗时与等待模式。

实机重放结束时的接线（`replay_anchor_t16_t18.py` 已内置）：

```python
facts = probe_doc_facts(doc, app=app, name=out_path.stem, source_path=str(out_path))
report = build_replay_report(template_facts, facts, sync_events=RESULT["sync"],
                             checkpoint=ckpt.resume_info(),
                             elapsed_s=RESULT["elapsed_s"], wait_mode=WAIT_MODE)
write_report(report_path, report)
```

离线也可以把已有日志合成报告：

```powershell
python scripts\replay_compare.py --template template_facts.json --replay replay_facts.json `
  --sync-log replay_result.json --checkpoint checkpoint_index.json --wait-mode sync `
  --elapsed-s 180.0 --out replay_report.json
```

注意：T15 的 `no_extra_docs` 是 L1 硬门。验收时 SolidWorks 里应只打开本轮重放文档；如果用户自己的工程图/零件仍开着，报告会如实把 `no_extra_docs` 记为 FAIL，但不应为了跑绿去关闭用户文档。此时只需看 `execution` 与其余检查项，待空闲会话再做完整 L1 验收。

## 4. 失败定位与续跑

- `ReplaySyncError` 带 `step_id`、`expected_type`、`elapsed_ms`、`new_features`、`checkpoint_hint`，消息格式 `REPLAY_SYNC_FAILED[step]：...`；
- `ReplayCheckpoint.fail(step_id, error)` 保留所有已成功检查点，只记录 `failed`；
- `ReplayCheckpoint.resume_info()` 返回 `next_step_index`、`completed_steps`、`latest`、`last_failure`；
- 最近检查点文件被删或缺失时自动回退到上一个可用检查点；
- 检查点目录和索引采用临时文件 + `os.replace` 原子写，不留下半截 `index.json`。

## 5. 双钩船锚实机 A/B 记录

同一仓库脚本、同一台 SolidWorks 2024 SP0.1、同一会话（用户原有 2 个文档保持打开），只切换 `REPLAY_WAIT_MODE`；两次均 `ok=True`、`report_ok=True`，结束后自动关闭本夹具新建的临时零件，用户文档的打开状态与修改时间保持不变，模板 SHA-256 前后一致（`5d0aa6fe...97097d6`）。

| 指标 | legacy（固定 sleep + 全树扫描） | sync（T17） | 变化 |
| --- | --- | --- | --- |
| 整轮耗时 `elapsed_s` | 599.37 s | 545.58 s | −53.78 s（−9.0%） |
| 同步等待合计 `sync_total_ms` | 80 447 ms | 28 413 ms | −52 034 ms（−64.7%） |
| 全树扫描步骤数 `tree_scans` | 5 | 0 | 全部走快速路径 |
| 最慢单步 `slowest_step` | revolve 16 411 ms（含全树扫描） | sketch_shaft_profile 2 546 ms | 16.4 s → 2.5 s |
| 同步 poll 次数 `poll_total` | 0（固定 sleep） | 20（每步 1 次） | 有稳定确认 |
| 检查点 | 6 个关键步骤 | 6 个关键步骤 | A/B 夹具共用检查点接线 |
| 联合报告 | `report.json` | `report.json` | T15 判定 + T17 执行段 |

说明：

- 本轮 A/B 为了只比较等待策略，legacy 模式也复用了检查点与报告接线；旧手写脚本没有这两项。
- 本轮验收时用户自己的船锚零件与工程图仍打开，因此 T15 联合报告中的 `no_extra_docs` 如实为 FAIL；除此之外 L1 其余 9 项全部 PASS（体积偏差 0.0228%、面积偏差 0.0113%、bbox 最大偏差 0.5304 mm、模板未变、无坏文件夹）。T18 收敛后的新夹具基线为面 `+1`、边 `-4`、草图 `+2`，L2 按预期 FAIL（另有中间外鼓与未采集项）。
- 同步结果文件：`%LOCALAPPDATA%\sw-forge\tests\t17_ab\sync\report.json`；legacy 对照：`%LOCALAPPDATA%\sw-forge\tests\t17_ab\legacy\report.json`。

复跑命令（输出与检查点都落在 `%LOCALAPPDATA%\sw-forge\tests\`，不会写用户桌面文件）：

```powershell
$env:REPLAY_WAIT_MODE = "sync"
python scripts\replay_anchor_t16_t18.py
```

夹具只读模板与旧重放基线：`scripts/replay_fixtures/anchor_template_facts.json`、`anchor_replay_t16t18_facts.json`、`anchor_curves_model.json`。脚本只新建自己的临时零件并按自身输出路径回收，不按标题关键字关闭任何用户文档。

## 6. 验证命令

```powershell
# 全量离线回归（T15 对比门 6 项 + T17 同步/检查点 5 项，共 11 项）
python scripts\regression_replay_t15_t17.py

# T17 专项离线回归（5 项）
python scripts\regression_replay_t15_t17.py --only T17

# 语法与契约
python -m py_compile scripts\replay_sync.py scripts\replay_compare.py scripts\replay_anchor_t16_t18.py
python scripts\contract.py --check
```

> T15 已于 2026-12-25 收口：船锚夹具期望更新到 T18 收敛后的基线（面 +1 / 边 -4 / 草图 +2），并补齐面数篡改、残余文件夹、CLI 退出码与全匹配用例；全量离线回归 11/11 PASS。`replay_compare.py` 仍是测试/夹具侧独立脚本，不被生产 op 导入。