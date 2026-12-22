# sw-forge-analysis CHANGELOG

## [未发布] 2026-12-22（G2：DFM 可插拔 JSON 规则包）

DFM 阈值检查从 `dfm_review.py` 硬编码抽成可插拔 JSON 规则包：新增 `py/dfm/dfm_rules.py`（schema `cadstudio.dfm-rules` 1.0，严格校验字段/类型/状态/消息模板，1 MiB 大小上限，路径越界拒绝）与 `py/dfm/rules/` 内置包。

- 内置 `cnc`（machining：最小壁厚/最小钻径/内角半径）、`printability`（3d_printing：FDM/SLA 壁厚、成型空间、悬垂角）、`sheet2d`（sheet_metal 与 laser_cutting 规则按 `processes` 分流）为 `active`；`edm`、`turning` 为 `reserved` 空包。
- 合并规则：内置包 + 自定义 `rule_packs`；同 id 整包替换内置，同 id 规则后加载覆盖。`dfm_review` / `dfm_profiles` op 支持 `rule_packs`（兼容 `rulePacks` / `rules`）；报告新增 `rulePacks`、`effectiveRules`，包装 CLI 新增 `--rules`；非法包返回 `blocked` + `dfm_invalid_rule_pack`，无 active 包返回 `blocked` + `dfm_missing_rule_pack`。顶层 `status` 仍只为 `review_required` / `blocked`。
- JS `sw_forge_dfm_review` 新增 `rule_packs` 入参并在文本输出中显示生效规则包；`sw_forge_dfm_profiles` 输出补充内置规则包与目录。
- 离线回归：`scripts/regression_dfm_rules.py` PASS（内置包/四类工艺检查 ID 与边界/自定义覆盖/非法包/dfm_profiles）；`contract.py --check` OK（96 工具 / 112 op / 3 MCP / 16 只有 op），`check-syntax.mjs` 118/118。无版本号变更。

## [0.2.3] 2026-12-21

从 `sw-forge`（core）拆出独立分析包，承接 DFM 两个工具与对应 Python 引擎，为后续干涉、壁厚、拔模等分析工具预留扩展位置。

- JS：`lib/tools/dfm.js`。
- Python：`ops_dfm.py` + `dfm/`（工艺档位与检查引擎）。
- 包内自举：`ops_dfm.py` 启动时把所在 `py/` 目录插入 `sys.path`，保证 `from dfm import ...` 脱离 core 也能加载。
- 依赖：`sw-forge` 核心包提供唯一桥通道。
- 包名：`sw-forge-analysis`，随全包统一版本 `0.2.3`。