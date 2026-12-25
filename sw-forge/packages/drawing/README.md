# sw-forge-drawing

SOLIDWORKS 工程图包：标准视图、标题栏、模型尺寸导入、2D 标注、剖视图、局部放大、图纸管理、GB 明细表/BOM、公差与国标文本核查、只读图面自检。
需要 `sw-forge` 核心包提供 Python 桥通道。本包从 core 拆出，共 15 个工具；工程图基础 `drawing` op 仍由核心包提供。

## 工具（15 个）

| 工具 | 作用 |
|---|---|
| `sw_dwg_view` | 把已存盘零件/装配投影成标准视图放进新图纸 |
| `sw_dwg_title` | 写标题栏并复位图纸比例 |
| `sw_dwg_annotate` | 导入模型尺寸，可合并同径孔 |
| `sw_dwg_section` | 建剖视图 |
| `sw_dwg_export` | 导出工程图 DXF / DWG |
| `sw_dwg_pick` | 在视图内拾取可标注实体 |
| `sw_dwg_dimension` | 建一条驱动尺寸并自检 |
| `sw_dwg_dimensions` | 列出 / 删除 / 移动已有尺寸 |
| `sw_dwg_tolerance` | 给已有尺寸写/读/清除公差或配合代号（Ø30H7/g6、Ø20±0.05），附 GB 查表 |
| `sw_dwg_roughness` | 创建 / 读取 / 删除原生表面粗糙度符号（独立或挂边带引线） |
| `sw_dwg_datum` | 创建 / 读取 / 删除原生基准标签 A/B/C |
| `sw_dwg_bom` | 在装配体工程图插入 GB 明细表 |
| `sw_dwg_read_bom` | 按特征树读回明细表 |
| `sw_dwg_sheet` | 列出 / 新建 / 切换图纸 |
| `sw_dwg_detail_view` | 在父视图上创建局部放大视图 |
| `sw_gb_lookup` | 查公差带极限偏差与平键键槽尺寸 |
| `sw_dwg_check` | 标注文本国标核查（只判文字层） |
| `sw_dwg_review` | 只读图面自检（视图比例 / 越界 / 原始 token / 模型尺寸导入状态） |

## 后续扩展位

- 工程图尺寸链 / 公差标注
- 视图样式与隐藏线设置
- 导出 PDF 批量任务
- 其他 GB 查表与明细表模板