# sw-forge-analysis CHANGELOG

## [0.2.3] 2026-12-21

从 `sw-forge`（core）拆出独立分析包，承接 DFM 两个工具与对应 Python 引擎，为后续干涉、壁厚、拔模等分析工具预留扩展位置。

- JS：`lib/tools/dfm.js`。
- Python：`ops_dfm.py` + `dfm/`（工艺档位与检查引擎）。
- 包内自举：`ops_dfm.py` 启动时把所在 `py/` 目录插入 `sys.path`，保证 `from dfm import ...` 脱离 core 也能加载。
- 依赖：`sw-forge` 核心包提供唯一桥通道。
- 包名：`sw-forge-analysis`，随全包统一版本 `0.2.3`。