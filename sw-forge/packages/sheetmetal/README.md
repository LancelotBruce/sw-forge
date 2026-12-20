# sw-forge-sheetmetal

SOLIDWORKS 钣金包：读钣金参数、基体法兰、褶边、展平与折回。
需要 `sw-forge` 核心包提供 Python 桥通道。当前 1 个工具，位置预留给后续钣金能力。

## 工具（1 个）

| 工具 | 作用 |
|---|---|
| `sw_forge_sheet_metal` | `info` 读板厚/折弯半径/K/基体法兰/褶边/展平态；`base_flange` 由封闭草图建基体法兰；`hem` 沿边建褶边（open/closed/teardrop/rolled/double）；`flatten` 展平；`fold` 折回 |

## 后续扩展位

- 钣金折弯表 / K 因子查询
- 切口与释放槽
- 展开图导出与折弯标注
- 焊接件/结构件预留（独立领域包，不混入钣金）