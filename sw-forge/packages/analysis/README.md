# sw-forge-analysis

SOLIDWORKS 可制造性分析与设计校验包：DFM 工艺自检与内置工艺档位。
需要 `sw-forge` 核心包提供 Python 桥通道。当前 2 个工具，后续分析/校验类工具优先落到这里。

## 工具（2 个）

| 工具 | 作用 |
|---|---|
| `sw_forge_dfm_review` | 给壁厚、成型空间、悬垂角、孔径、折弯、割缝等阈值，返回 pass/warning/fail 清单；内置 fdm-bambu-x1c / fdm-generic / sla-generic / cnc-3axis 四档 |
| `sw_forge_dfm_profiles` | 列出内置工艺档位及其阈值指纹，不碰 SolidWorks |

## 后续扩展位

- 装配干涉与间隙检查（目前 `sw_forge_interference_detection` 仍在 core，待迁）
- 质量属性/体积对账与几何校验
- 拔模分析、壁厚分析、底切检查
- 自定义检验规则与报告汇总