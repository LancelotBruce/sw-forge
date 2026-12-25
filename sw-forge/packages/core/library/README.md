# sw-forge 本地标准件库（v0）

本目录随 `sw-forge` core 包分发，供 `sw_forge_library_part`（op `library_part`）离线检索与导入：

- **99 规格 / 14 族**，每规格含 `fit`（装配/契约 LOD）与 `visual`（显示 LOD，部分为 alias-fit）两档；
- 文件：`catalog.json`、`catalog.schema.json`、`parts/<specId>/part.json` 与 `fit|visual/model.{step,stl}`；
- 无 CAD 内核依赖，STEP/STL 可离线读取/复制/校验；`import` 只复制文件，不连接 SolidWorks。

| 族 | 规格数 | 族 | 规格数 |
|---|---:|---|---:|
| `iso4014` 六角头螺栓 | 16 | `iso15` 深沟球轴承 | 6 |
| `iso4762` 内六角圆柱头螺钉 | 7 | `iso3601` O 形圈 | 10 |
| `iso4026` 紧定螺钉 | 5 | `din471` 轴用弹性挡圈 | 8 |
| `iso4032` 六角螺母 | 8 | `din6885` 平键 | 7 |
| `iso7040` 锁紧螺母 | 1 | `iso2338` 圆柱销 | 5 |
| `iso7089` 平垫圈 | 8 | `din2098` 压缩弹簧 | 6 |
| `din127` 弹簧垫圈 | 7 | `shaft-collar` 轴环 | 5 |

## 口径

- `fit` 用于装配、测量、间隙检查；`visual` 仅用于显示（螺纹/滚珠/真实弹簧圈等装饰细节）。
- 尺寸为标称表（`dimensionSource` 写在各自的 `part.json` 中），不是合规认证证书。
- 导入前会校验目录记录的 SHA-256，不匹配即拒绝复制。
- STEP 可交给 `sw_forge_open` / `sw_forge_assembly` 导入 SolidWorks；STL 可直接喂 `sw_forge_measure_mesh` 或 `mesh_import`。

## 来源与许可

几何与元数据取自 `dsh-cad-harness` 的 `library/`（营造 Yingzao，Apache License 2.0）。
许可与 NOTICE 见 `licenses/dsh-cad-harness-LICENSE.txt`、`licenses/dsh-cad-harness-NOTICE.txt`。
本目录未附带 CadQuery 生成器（运行期不需要）；如需重生成请回原项目。