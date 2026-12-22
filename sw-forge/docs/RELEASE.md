# 发版与版本号收口纪律（Q7）

> 状态：纪律文档；**平时不抬版本号**。正式发版时按本清单执行，Q7 在发版节点关闭。
> 适用仓库：`dsh-sw-forge` / `sw-forge` 工作区（根目录 + 8 个包）。

## 1. 平时开发（非发版）

1. 所有改动记录到对应包 `CHANGELOG.md` 的 **`## [未发布] YYYY-MM-DD（摘要）`** 段；跨包改动在 `packages/core/CHANGELOG.md` 顶部汇总，同时在受影响包写本包条目。
2. **不得**为了单次改动修改以下版本源：
   - 根 `sw-forge/package.json`；
   - 8 个包的 `package.json`：`core`（包名 `sw-forge`）、`feature`、`surface`、`mesh`、`param`、`drawing`、`sheetmetal`、`analysis`；
   - `packages/core/py/forge_server.py` 的 `VERSION`。
3. 本地提交即可，**不逐次 push**；攒批或发版时按授权统一推送。
4. 如果只是文档/纪律补齐（如本条 Q7 文档），不改变 `contract.json` 计数，不触发版本抬号。

## 2. 发版前检查

- [ ] `git status` 干净，确认没有他人仍在编辑的并发文件。
- [ ] `python scripts\contract.py --check` 通过，工具/op 计数与 `contract.json`、README、TOOLS、SKILL 一致。
- [ ] 所有待发布改动都在 `[未发布]` 段；没有未归档的临时脚本/测试件说明。
- [ ] 明确本次版本号（语义化 `x.y.z`）与发布日期，并得到发版授权。

## 3. 发版时统一抬号（只在这一步做）

1. 把根 `package.json`、8 个包 `package.json` 的 `version` 全部改为同一版本号。
2. 把 `packages/core/py/forge_server.py` 的 `VERSION` 改为同一版本号。
3. 将本次 `[未发布]` 条目归档为 `## [x.y.z] YYYY-MM-DD`（可保留多条历史条目，随后续发版归并）。
4. 如契约或支持等级有变化，运行 `python scripts\contract.py --sync`，再跑 `--check`。
5. 同步装机副本：`scripts\diff-installed.ps1 -Apply`（先 dry-run 核对文件清单）。
6. 同步豆包侧 skill：`scripts\install-skill.ps1`，确认主文件与 `references\` 哈希一致。
7. 重载桥（`POST /reload` 或 `sw.ps1 -Reload`；发布环境按实际桥状态执行），再跑 `scripts\golden-regression.ps1`（无 SW 时记录未执行原因，发版验收前补跑）。
8. 需要时运行 `scripts\doctor.py --live --json`，留存环境体检结果。

## 4. 发版后收口

- 本地打 tag / 提交发版 commit；**push 与发布需明确授权**。
- 更新优化清单与专项分析报告中的版本口径（只改版本相关字段，不改历史正文）。
- 在验证记录中写明：版本号、commit、golden/契约/实机验收结果、装机副本与 skill 同步状态。

## 5. 禁止事项

- 禁止平时顺手抬版本号导致 8 包 + 根 + `VERSION` 错位。
- 禁止只改某个包版本号。
- 禁止在未跑契约检查与验收记录的情况下发布。
- 禁止把本地未验证草稿写进 `[x.y.z]` 正式段。