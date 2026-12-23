# sw-forge-analysis

SOLIDWORKS 可制造性分析与设计校验包：DFM 工艺自检与内置工艺档位。
需要 `sw-forge` 核心包提供 Python 桥通道。当前 2 个工具，后续分析/校验类工具优先落到这里。

## 工具（2 个）

| 工具 | 作用 |
|---|---|
| `sw_forge_dfm_review` | 给壁厚、成型空间、悬垂角、孔径、折弯、割缝等阈值，返回 pass/warning/fail 清单；内置 fdm-bambu-x1c / fdm-generic / sla-generic / cnc-3axis / edm-generic / turning-generic / sheet-metal-generic / laser-cutting-generic / injection-molding-generic 九档；支持 machining / sheet_metal / laser_cutting / 3d_printing / injection_molding / edm / turning；阈值检查由可插拔 JSON 规则包驱动（`py/dfm/rules/`），可用 `rule_packs` 传自定义包（同 id 覆盖内置） |
| `sw_forge_dfm_profiles` | 列出内置工艺档位及阈值指纹，并返回内置规则包摘要与规则目录，不碰 SolidWorks |

## DFM 规则包

- 规则引擎：`py/dfm/dfm_rules.py`（schema `cadstudio.dfm-rules` 1.0，严格字段/类型校验、1 MiB 上限、相对路径不逃逸数据目录）。
- 内置包：`cnc`（machining：最小壁厚/钻径/内角半径）、`printability`（3d_printing：FDM/SLA 壁厚、成型空间、悬垂角）、`sheet2d`（sheet_metal / laser_cutting 按规则级 `processes` 分流）、`edm`（电火花/线切割：壁厚、最小孔槽、内角、割缝）、`turning`（车削：壁厚、最小孔槽、刀尖圆角），五者均为 `active`。
- 合并顺序：内置包 → 自定义包；同 id 整包替换，不同 id 追加并按规则 id 覆盖。顶层 `status` 仍只允许 `review_required` / `blocked`，全 pass 也不构成制造认证。
- 离线回归：`scripts/regression_dfm_rules.py`（无需 SolidWorks）。

## 后续扩展位

- 装配干涉与间隙检查（目前 `sw_forge_interference_detection` 仍在 core，待迁）
- 质量属性/体积对账与几何校验
- 拔模分析、壁厚分析、底切检查
- 更多自定义检验规则与报告汇总（EDM / 车削 / 钣金 / 激光 / 注塑通用档已补齐，待按具体供应商能力细化）