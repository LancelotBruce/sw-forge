# sw-forge 开发内幕归档（从 2026-12-17 的 SKILL.md 瘦身时整篇搬出，供改实现/查 API 用；豆包装机件不含本文件）

> 下面是搬出前的 SKILL.md 原文（592 行）。操作口径以 SKILL.md 为准，这里是内幕细节（COM API 参数个数、dispid、实测数字、设计取舍）。

> **2026-12-21 追加：撤销/重做 + 文件级重命名（D5/D6）内幕**
> - `IModelDoc2.EditUndo2(Int32 Steps) -> Void` / `EditRedo2(Int32 Steps) -> Void` 晚绑定可直调，成功也返回 `None`；**空栈/超栈深不抛异常、静默返回 None、文档不变**，所以 op 只能靠前后快照判 `changed`，返回 `NO_CHANGE` warning。`ClearUndoList` 存在但别动用户历史。
> - 撤销按 SolidWorks 事务步进：40×30×10 凸台 + Ø10 深 4 切除共 22 特征、11685.84 mm³；undo 1 去掉切除剩 21 特征、12000 mm³（草图2仍在）；undo 2 连带撤掉凸台与依赖草图，余 19 特征、0 实体；redo 1 恢复凸台+草图2（12000），redo 2 恢复切除（11685.84）。steps 传 5 而栈仅 2 时只恢复到栈底，不报错。
> - `file_rename` 纯 `os.rename`/`os.replace`：SolidWorks 正开着文件时 Windows 返回 winerror 32 → 映射 `FILE_LOCKED`；同目录大小写改名经同目录临时名两步走并失败回滚。改名不触碰 SW 内存文档，SW 里旧标题仍在，需关闭后按新路径重开；`doc-index.json` 若已缓存需重新 refresh。测试件改名后 `dev_close delete:true` 按新标题匹配不到旧账本 stem，需手工把该条 `deleted` 置 true（或改名前后同步账本）。
> - `file_folder`（D6 本地适配，不照搬 dsh-cad-studio）：参考源码在 flat JSON 模型上维护 `.folders.json` 元数据，但 sw-forge 的模型/导出件本来就是真实磁盘文件，因此本 op 直接操作真实目录，不写任何元数据文件。`root` 默认 `$SW_FORGE_WORK`；`path`/`to` 只接受 root 下相对路径，`_folder_norm` 统一 `/` 并拒绝绝对路径/盘符/`.`/`..`/Windows 非法字符/尾点/单段超 80 字/总长超 240 字，`_folder_under` 用 `commonpath` 兜底不越界。`list` 用 `os.walk` 深度 12 跳过 `_SKIP_DIRS`，统计每个目录直接 CAD 文件数与递归总数；`create` 真实多级 mkdir；`rename` 支持 Windows 仅大小写改名（经临时名两步走并失败回滚），拒绝移入自身子路径/目标已存在；`delete` 只删空目录。移动具体模型文件仍走 `file_rename`，不把参考实现的 `doc action=move` 照搬过来。

> **2026-12-17 追加：限位角度配合（MateLimitPlanarAngleDim）内幕**
> - 类型：`assembly {action:"mate", type:"limit_angle", min_angle_deg, max_angle_deg, angle_deg?, flip?, align?}`；合页实参 `a=页板B/right, b=页板A/right, min 0, max 180, flip:true`（等价 align=anti）→ `D1@LimitAngle` 0° 全开 180° 闭合（页板 B 自 −180° 转回 0°），越界值被 SW 静默夹在 [min,max]。
> - 路线：`AddMate5` 建不出限位；必须 `doc.CreateMateData(6)` → `md.EntitiesToMate = VARIANT(pythoncom.VT_ARRAY|pythoncom.VT_DISPATCH, [obj1._oleobj_, obj2._oleobj_])`（Python list/tuple 静默无效，CreateMate 得到空/失败）→ `md.MinimumAngle/MaximumAngle/Angle`（弧度）/`FlipDimension`/`MateAlignment`（closest=2/aligned=0/anti=1）→ `doc.CreateMate(md)` 返回 mate，类型 `MateLimitPlanarAngleDim`，Interface `IAngleMateFeatureData`。
> - 选中对象取 `SelectionManager.GetSelectedObject6(1/-1, 2/-1)`；`CreateMate` 忽略传入的 `md.Angle`（建完 D1 解成 0），要初始角必须事后写 `doc.Parameter("D1@"+mate.Name).SystemValue=弧度` 再 `ForceRebuild3/rebuild`；驱动尺寸只有 D1，没有 D2–D4。`GetDefinition()` 可回读 `MinimumAngle/MaximumAngle/Angle/FlipDimension/MateAlignment`（用于验证）。
> - 测试后别忘 `ClearSelection2(True)` 与 `_drop_face_cache()`；批量删 mate 的 `EditDelete` 实测有时返回 True 但不生效，改配合清单优先重开文档/先备份。

---

---
name: sw-forge
description: 通过本地 MCP 连接器或本地 HTTP 桥驱动 SolidWorks 2024（建模、草图、工程图、装配、BOM、干涉、DFM、STL/STEP/PDF 导出、四视图看板）。当用户要求实际操作用 SolidWorks 建模/出图/检查模型，或需要查看 SW 当前文档状态时使用。首选「自定义连接器（MCP）」的 sw_* 工具；连接器没装时才走 HTTP 桥。本 skill 不含 DSH 插件安装、不含 SW 软件本身的安装与破解。
---

# sw-forge（豆包侧）

## 首选：豆包自定义连接器（MCP，2026-12-13 起）

`forge_mcp.py` 把全部 **84 个 op** 包成 **8 个 MCP 工具**（serverInfo 版本 0.1.7）。客户端托管进程，不用端口、不用开机自启、不依赖 DSH 宿主。工具已注册时直接调，别再手拼 HTTP。

| 工具 | 干什么 |
|---|---|
| `sw_status` | 开工第一调：SW 在不在、pid、开着哪些文档、预算余量 |
| `sw_doc` | `action=list/new/open/close/save/export/inspect` |
| `sw_build` | 建模主入口，`steps[]` 只认 sketch / plane / extrude / cut / revolve / loft / sweep；`extrude` 与 `cut` 都可带 `thin` 出薄壁；M2 两步提交 `plan` / `plan_digest` |
| `sw_feat` | `fillet/chamfer/shell/mirror/pattern/helix/hole/hole_std/hole_table/thread/cosmetic_thread/draft/edit/project_curve/pick/split_line/sweep_cut/axis` |
| `sw_param` | `dimension/list/set/equation/config/check` |
| `sw_view` | 出图（视角只是候选，见下方视角坑） |
| `sw_measure` | `props / inspect / census` |
| `sw_op` | 兜底：任意 op 名 + 参数，84 个全覆盖 |

`sw_feat` 里 `sweep_cut` = 扫掠切除，参数照「切除-扫描」面板：`profile`（草图名）或 `profile_type=circular` + `circular_diameter_mm`，`path` 给草图或「螺旋线/涡状线N」，另可 `thin/thickness_mm`、`merge_smooth`、`start_matching/end_matching`、`guides`、`twist`；回包含 `removed_mm3`。`axis` = 建基准轴（`refs:["top","right"]` → `基准轴1`），配合 `plane` 角度模式定位任意角度的下刀面。

**已装好的连接器（2026-12-13 落地）**

- 名字 `SolidWorks`，传输 **STDIO**：命令 `D:\Python\python.exe`，参数 `D:\DSH-MODELING\repo\sw-forge\packages\core\py\forge_mcp.py`，环境变量留空
- 客户端自己管进程：不用端口、不用 token、不用开机自启、不用手动敲命令
- 详情页「包含的操作」就是 `tools/list` 的结果，正常是 8 条 `sw_*`；日志 `D:\DSH-MODELING\work\logs\forge_mcp.log`
- 要重建（换机器/重装客户端）：豆包 → 设置 → 插件·技能·连接器 → + 添加 → 新建自定义连接器，按上面三行填

**这台机器连接器页的三个怪癖（会误判成“卡死”）**

1. 保存 / 删除 / 开关点下去界面不刷新，按钮像失灵——请求其实已经发出，隔几秒或关掉设置窗重开就生效。别重复点。
2. 子进程被杀或代码更新后，卡片显示红标「运行失败」+「没有可查看的操作详情」，点右下角「重新启动」即恢复。
3. 单实例锁在 `%TEMP%\sw_forge_mcp.lock`。如果重启完还报 `INSTANCE_BUSY`，先查有没有第二个连接器或终端里遗留的 `python forge_mcp.py` 占着锁，删锁再重启。

**单实例**：同时只许一个实例碰 SW。第二个实例照常应答 `tools/list`，但工具调用回 `INSTANCE_BUSY`——那不是故障，去连接器页“重新启动”而不是再开一个。

## 兜底：本地 HTTP 桥（DSH 那套）

SolidWorks 是真 COM 单实例。桥是一个常驻 daemon，养着 `forge_server.py` 子进程，一行 JSON 进、一行 JSON 出。

- 地址：`http://127.0.0.1:47901`（仅回环）
- 代码：`D:\DSH-MODELING\repo\sw-forge\packages\core\py`（改这里就是改能力）
- 桥本体：`D:\DSH-MODELING\tools\sw-forge-bridge\swd.py`
- 命令行入口：`D:\DSH-MODELING\tools\sw-forge-bridge\sw.ps1`（`sw health` / `sw ops` / `sw reload`）

## 调用方式

在**当前 PowerShell 会话**里直接发 HTTP。实测 op 本身 30–80ms，桥开销约 15ms。

```powershell
function SW {
  param([string]$Op, [string]$ArgsJson = '{}')
  $bytes = [Text.Encoding]::UTF8.GetBytes((@{ op = $Op; args = ($ArgsJson | ConvertFrom-Json) } | ConvertTo-Json -Depth 20 -Compress))
  Invoke-RestMethod -Uri 'http://127.0.0.1:47901/op' -Method Post -Body $bytes -ContentType 'application/json; charset=utf-8'
}
SW 'census'
SW 'view' '{"views":["front","top","right","iso"],"path":"E:\\Temp\\v.png"}'
```

桥没起来时：

```powershell
& pwsh -NoProfile -File 'D:\DSH-MODELING\tools\sw-forge-bridge\sw.ps1' -Up
```

**不要**用 `pwsh -File sw.ps1 <op>` 来做连续调用——每开一个 pwsh 进程多付 1.5 秒，比 op 本身还贵。那是给人手敲用的。

看进度看 `GET /health` 的 `op` 块，不要靠轮询 `/op` 猜：`name` / `reqId` / `elapsedSec` 是当前在跑谁、跑了多久，`progress_age_sec` 是距上一次子进程输出多少秒，`signalCount` 是本次 op 收到的输出行数，`progress_stalled` 只在 `progress_age_sec > no_progress_sec`（默认 180s，`SW_BRIDGE_NO_PROGRESS_SEC` 可调）时为 true。

**`progress_stalled=true` 只是报告，不是判决**：桥不会杀进程、不会超时、不会改返回值，op 照常跑完。真实建模里「保存 + 出图」这一段落本来就是静默的，5~10 分钟不输出属正常，看到 true 先看 `signalCount` 有没有在涨、`pid` 有没有换，别急着断定卡死。

## 常用 op（全桥实际 84 个 op；core 26 + 特征 22 + 曲面 6 + 网格 4 + 参数 5 + 其它，功能包的另见下节）

**2026-12-14 起，原先只有 op 的入口都有工具名了**（dsh 侧优先用工具，op 直连只在脚本/调试时用）：

| op | 工具 | op | 工具 |
|---|---|---|---|
| `capture` | `sw_forge_capture` | `drawing_pick` | `sw_dwg_pick` |
| `ref_geometry` | opOnly（原 `sw_forge_ref_geometry` 已下沉） | `drawing_dimension` | `sw_dwg_dimension` |
| `sketch_lengths` | opOnly（原 `sw_forge_sketch_lengths` 已下沉） | `drawing_dimensions` | `sw_dwg_dimensions` |
| `sketch_mirror` | `sw_forge_sketch_mirror` | `gb_lookup` | `sw_gb_lookup` |
| `material` | `sw_doc_material` | `drawing_check` | `sw_dwg_check` |
| `materials` | `sw_doc_materials` | `feat_mirror` | `sw_feat_mirror` |

工具 61 → 73，与 74 op 只差封存的 `mesh_to_surface`。`capture` 的 `out_width`/`out_height`/`hide_refs`/`ref_kinds` 与 `materials` 的 `list_all` 按 **snake_case** 传（op 侧只认这套名字，驼峰会被静默丢掉）。

| op | 干什么 | 主要参数 |
|---|---|---|
| `status` | SW 在不在、当前文档、开着几个 | — |
| `census` | 只读清点：文档数、空壳、未保存、按类型分布 | — |
| `new` | 新建零件/装配/工程图；**给 `name` 就当场命名落盘**（见下"建件即命名"） | `type` `template` `name` `dir` `force` |
| `open` | 打开已有文件 | `path` `lightweight` |
| `close` | 先存再关，回收内存。**必须点名 `doc`，或显式 `all:true`**；参数名写错直接报错 | `doc` `all` `untitled` `save` `force` |
| `build` | 草图+拉伸+切除，一次调用多步 | `steps` `atomic`；统一写 op 闸门另认 `plan` / `plan_digest` |
| `inspect` | 质量属性、包围盒、特征树、拓扑自检（默认 auto：面数≤150 或命中缓存才跑） | `features` `diag`(auto/on/off)；回包带 `timing`（分段耗时） |
| `save` | 原地存；给路径就另存 | `path` `overwrite` |
| `export` | 单文件/批量/多配置导出与 Pack&Go（STL/STEP/IGES/Parasolid/ACIS/PDF/DXF/DWG/eDrawings/图片/原生副本） | `path` `quality` `sheets` `overwrite`；batch：`sources` `formats` `output_dir` `configurations` `close_documents`；pack：`output_dir` `include_*` `flatten` `fallback_policy` |
| `view` | 四标准视角拼成一张 PNG/JPG 看板（**带剖切**，剖面靠 `section` 设） | `views` `path` `width` `quality` `annotate` `title` `cols` |
| `section` | **剖面视图**：任意基准面 / 任意实体平面 + 偏移 + 双轴旋转，看内部（见下节） | `on` `face_point_mm` `offset_mm` `rot_x_deg` `rot_y_deg` `reverse` `cap` `cap_color` `graphics_only` `zonal` `transparent` `clear` `remove` `second` `third` |
| `dimension` | 草图驱动尺寸 | `sketch` `annotate` `expect_mm` |
| `plane` | 建基准面（偏移 / **绕轴角度** / 垂直曲线 / **中点面·两侧对称** / **平行过点·相切**） | `on` `point` `curve` `distance_mm` `axis` `angle_deg` `flip` `mid` `parallel_to` `tangent_to` `through_mm` `at_mm` `refs` |
| `sketch_face` | 在指定面上开草图并画图元 | `face_point_mm` `face_normal` `entities` `constraints` `dimensions` |
| `sketch_lengths` | 草图各段长度求和（mm），扫掠路径展开长自检 | `name`（可选，只算这一张） |
| `material` | 给零件指派材料（改的是密度/质量属性） | `name` `database` `config` |
| `materials` | 材料诊断：当前材料 + 库内材料名 + 按牌号给相近建议 | `database` `requested` |
| `capture` | 宽幅单视角截图，长件/工程图用（比 `view` 干净） | `view` `path`（可省，自动落 outDir 并回 `autoPath`） `width` `height` `out_width` `out_height` |
| `ref_geometry` | 参考几何显示开关（基准面/草图/原点/轴/曲线） | `action`(status/hide/show/set) `kinds` `planes` `sketches`… |
| `drawing` | 从模型出工程图 | `model` `paper`(a4/a4p/a3/a2/a1/a0) `layout` `views` `scale` `save` |
| `drawing_title` | 填标题栏 | `name` `code` `material` `scale` |
| `drawing_annotate` | 批量标尺寸 | `types` `view` `allViews` `mergeSameDia` `diaToleranceMm` `markModel` |
| `drawing_section` | 剖视图 | `view` `depthMm` `label` `reverse` `autoHatch` `notAligned` |
| `drawing_export` | 工程图出 PDF/DWG | `format` `path` `overwrite` |
| `drawing_pick` | 2D 拾取：视图内可见边/顶点/草图段 + 图纸坐标 | `view` `boxMm` `stepMm` `types` `resolve`(none/all) `doc` |
| `drawing_dimension` | 同源双实体建驱动尺寸 + 值自检回滚 | `view` `a` `b` `kind`(auto/horizontal/vertical/diameter/radius) `textMm` `expect_mm` `tol_mm` `doc` |
| `drawing_dimensions` | 列 / 删 / 移视图内已有尺寸（含图纸视图） | `action`(list/delete/move) `view` `name` `positionMm` `doc` |
| `gb_lookup` | 查国标表：公差带极限偏差、平键键槽剖面（零依赖，不碰 SW） | `zone`+`d` 或 `keywayD` |
| `drawing_check` | 国标审图（不碰 SW）：文本模式 20 类零依赖规则；`file` 模式离线审图覆盖 64 类（PDF/DXF/位图，依赖 PyMuPDF/Pillow+numpy 可选，DXF 有纯标准库兜底） | `texts` `material` `keyway` `sections` `sectionViews` `datums` `gdtRefs`；文件模式 `file` `tilesDir` |
| `drawing_review` | 只读图面自检：视图比例/越界/原始 token/模型尺寸导入状态 | `marginMm` `includeModelDims` `scaleTol` `limit` `doc` |
| `dfm_review` | 可制造性检查（JSON 规则包引擎，不碰 COM 也能跑；`dfm/rules/*.json` 内置，`rule_packs` 可覆盖） | `process` `profiles` `rule_packs` |
| `dfm_profiles` | 列可用工艺档与内置规则包摘要 | `profiles` / `rulePacks` `rulesDir` |
| `journal` | 流水账：本次跑了什么、几毫秒；`source:"bridge"` 读桥层事件（BUSY 拒绝 / pending / 子进程生死 / reload / 看门狗）；`source:"faults"` 只读故障诊断（近期失败/拦截按 op 与错误码汇总、最近失败样本、构建步骤失败、桥异常、提示音/弹窗告警，并带 ForgeDock 失败快照） | `run` `since` `tail` `only` / `source` `kind` / `hours` `op` `code` `runs` |
| `journal_mark` | 在流水账里打标记（参数是 `note`）。**建议每轮任务开工/收尾各打一条**，回看时能直接看到每段在做什么 | `note` |
| `assembly` | 装配：加零件、定位、配合 | `action` `components` `x` `y` `z` `top` `config` |
| `interference` | 干涉检查 | `coincident` `limit` |
| `bom` | 物料清单：`mode`(top/parts)、过滤、自定义属性、CSV 导出 | `mode` `group_by` `properties` `csv` `overwrite` `limit` `includeSuppressed` `includeEnvelope` `includeExcluded` |
| `get_props` | 读自定义属性（名称/代号/材料/备注…） | `doc` `props` |
| `set_props` | 写自定义属性（**必须存在盘前写**，否则装配/BOM 读到模板默认值） | `doc` `props` |
| `dwg_bom` | 装配工程图插 GB 明细表 | `doc` `sheet` `view` `bomType`(parts/top) `useAnchorPoint` `anchor` `xMm` `yMm` `template` `autoBalloon` |
| `dwg_read_bom` | 读明细表成 `headers/rows/items`（可按图纸过滤） | `doc` `sheet` `feature` |
| `dwg_sheet` | 多图纸：列 / 新建 / 切换 | `action`(list/new/activate) `name` `paper` `scale` |
| `dwg_detail_view` | 局部放大视图（自动编号 A、B…） | `sheet` `view` `centerMm` `radiusMm` `placeMm` `scale` `style` `label` |
| `study` | 参数扫描（改参数→重建→量体积） | `variants` `restore` |

参数不确定时，直接看源码：`Grep` 该 op 函数里的 `args.get("...")`。op 名就是函数名，分散在 `ops_document.py` / `ops_props.py` / `ops_view.py` / `ops_sketch_datum.py` / `ops_drawing.py` / `ops_assembly.py` / `ops_bom.py` / `ops_sheet.py` / `ops_detail.py` / `ops_dfm.py` / `ops_log.py`。

## 投影（2026-12-13 实机验收，feature 包）

| op | 干什么 | 参数 |
|---|---|---|
| `feat_project_curve` | 两草图求交出 3D 曲线，或草图投到面 | `sketch` `sketch2`（求交）/ `face_point_mm`+`normal`（投面） `reverse` `doc` |
| `feat_split_line` | 草图轮廓投到面上，把面切开 | `sketch` `faces:[{point_mm,normal}]` `directional` `flip` `doc` |

- 投影曲线特征类型是 **`RefCurve`**（名字「曲线1」），分割线是 `PLine`；按 `ProjectedCurve` 判会误报失败。
- **一张草图只能投影一次**，第二次会 `SELECT_FAILED`（树里还看得见）。
- 分割线的面 `face.Select2(True,1)` 选不上，必须 `Extension.SelectByRay(..., mark=1)`；op 内已自动退回。
- 同一个桥上的所有 op 共用 SW 活动文档：**调用前先确认 `status` 的活动文档是自己那件**，或用 `doc` 显式指定，否则会写进用户正在改的文件。

## 圆顶 feat_dome（2026-12-16 实机验收，feature 包）

| op | 干什么 | 主要参数 |
|---|---|---|
| `feat_dome` | 在指定面上鼓一个球冠 / 椭球冠（插入→特征→圆顶） | `face_point_mm` `face_normal` `height_mm`（必填） `reverse` `elliptic` `doc` |

- **选面必须 mark=1**：`IModelDoc2.InsertDome(Height, ReverseDir, DoEllipticSurface)` 只认 `SelectByID2("", "FACE", x, y, z, False, 1, callout, 0)` 选出来的面（官方 API 示例同款）。mark=0（`face.Select4`、`_select_face_at` 默认 mark、SelectByRay）时函数**静默空转**：不抛异常、不返 False、特征树不增、体积不变——实测三种 mark=0 选面全是这德行，容易误判成「API 没实现」。
- 返回值恒 Void → op 内用「特征树前后差 + 最后特征 `GetTypeName2 == "Dome"`」自证成功，不成立抛 `DOME_FAILED`。
- 实测量级：Ø36 圆柱平顶 h=1.5 → 新特征「圆顶N」type `Dome`，ΔV≈+765.0（球冠理论 πh(3a²+h²)/6=765.17）；百岁山瓶 v2 瓶盖同参数 ΔV≈+763.7。
- 面用 `_find_face` 定位（`face_point_mm`+`face_normal`，同 feat_pick 口径），op 内部拿该面的 `center_mm` 去 `SelectByID2(..., mark=1)`。
- 圆顶会替代原平面成为新面；后续要在这个面上切槽/打孔的草图，应画在独立基准面（如 `plane` 偏移面）上，别画在圆顶面上。

## Flex 弯曲/扭曲/锥削/伸展 feat_flex（2026-12-17 实机验收，feature 包）

| op | 工具 | 干什么 | 主要参数 |
|---|---|---|---|
| `feat_flex` | `sw_feat_flex` | Flex 特征（插入→特征→弯曲）：实体沿三重轴做 折弯 / 扭曲 / 锥削 / 伸展 | `type` `angle_deg`（必填） `bend_axis` `twist_axis` `pivot_mm` `left_trim_mm` `right_trim_mm` `hard_edges` `doc` |

- **轴语义**（面板三重轴）：`bend_axis`（红 X，弯曲轴，默认 [1,0,0]）、`twist_axis`（蓝 Z，扭转轴 = 修剪面法向，默认 [0,0,1]）、第三轴 = cross(bend, twist) 自动算。两轴必须正交、不能平行。方向/符号原样透传——`bend` 轴反号（[0,1,0] 换成 [0,-1,0]）可能出体积 0 的坏壳。
- **Type 枚举（与 API 文档不一致）**：0 = 折弯 `bend`、1 = 锥削 `taper`、2 = 扭曲 `twist`、3 = 伸展 `stretch`（文档把 1/2 写反了）。`Angle` 单位是**弧度**（op 参数是度，内部换算）。
- `pivot_mm` 缺省 = 包围盒中心。`left_trim_mm / right_trim_mm` 是**修剪面到三重轴原点的距离（mm，正数）**，不是「内收量」；0 / 负数 SW 返回 None。缺省 = 实体沿 `twist_axis` 两侧到 pivot 的**精确**距离（`IBody2.GetExtremePoint(±tan)`，米→mm）。
- **bend 360° 对 trim 极敏感（实测）**：80×5×1000 直条 twist 180° 后 bend 360°：
  - trim = 500（精确）→ V **405453.66**，bbox **363.12 × 80.85 × 383.03**（= `莫比乌斯模板.SLDPRT` 最终环，逐位一致）
  - trim = 499.9999 / 500.001 → 6 面仍在（面积 172241 mm²）但质量属性全 **0** 的坏壳
  - trim = 500.01 → 0；trim = 499.5 → V 404628.7 且 bbox 偏（362.8 × 80.88 × 385.8）
  - `GetPartBox` 的 bbox 虚胖（扭曲后 1000 → 1000.0002），**不能拿它算 trim**（500.0001 还能出体积但 bbox 变 363.63×81.81×383.68）；要用 GetExtremePoint。
  - 回包 `warning` 非空 = 变形后体积 0，提示核对 trim / pivot（ok 仍是 true）。
- **必须先把实体选上**（`body.Select(False, 1)`）再调 `FeatureManager.InsertFlexFeature(...)`（17 参）；没选 → 返回 None。
- **莫比乌斯环配方**：前视草图 矩形 center[0,0] corner[40,2.5] → 拉伸 depth 1000 `end:"mid_plane"` → `feat_flex {type:"twist", angle_deg:180}` → `feat_flex {type:"bend", angle_deg:360, bend_axis:[0,-1,0]}`。两次都不传 trim（自动取精确极值）。
- 没有「改已有 Flex 参数」的 API：SW 录制器只录到 `SelectByID2(...,"BODYFEATURE")` + `ActivateSelectedFeature`，面板里改值不进宏；要改参数只能删了重建。

## 薄壁拉伸 / 薄壁切除（2026-12-13 实机验收，G27/G28）

`build` 的 `extrude` 步和 `cut` 步都认这五个键：`thin:true`、`thickness`、`thickness2`、`thin_type`、`cap_ends`（`draft` 共用）。`thin_type` 四档：

| 档位 | 含义 | 60×40 深 20 拉伸 | 60×40×20 顶面 30×20 切深 10 |
|---|---|---|---|
| `one_direction`(0) | 壁厚长在草图一侧，向外扩 | 8320 mm³ | 切 2160，剩 45840 |
| `opposite`(1) | 反向，向内缩 | 7680 | 切 1840，剩 46160 |
| `mid_plane`(2) | 中面，总厚度均分 | 8000 | 切 2000，剩 46000 |
| `two_direction`(3) | 双向，`thickness` 朝前 + `thickness2` 朝后 | 12240（2+1） | 切 3120，剩 44880 |

- 拉伸走 `FeatureExtrusionThin2`（**30 参**），切除走 `FeatureCutThin2`（**29 参**），两者唯一结构差异是切除**没有 `Merge`**。
- **切除的首参 `Sd` 必须是 True（单向）**。传 False 等于两侧都切，而 T2=blind 且 D2=0，SW 直接返回 `None`，四档全灭——看着像"薄壁切除不支持"，其实是参数非法。
- 两处老坑在老地方：`AccessSelections(doc, Component)` 与 `ModifyDefinition(defn, doc, Component)` 的 Component **必须传空 DISPATCH**（`sw_com.empty_dispatch()`），传 None 直接 `DISP_E_TYPEMISMATCH`；`SetWallThickness(False, 0)` 是空操作（0=不改），非双向档第二侧回读会是默认 1.0，别当失败。
- 提交链路固定：建一件单向薄壁 → `GetDefinition` → 改 `ThinWallType` + `SetWallThickness` → `ModifyDefinition` → 回读类型/壁厚，不符抛 `THIN_APPLY_FAILED`。**改完类型必须回读**，否则拿到的是单向件却当双向用。
- 薄壁四档的语义与方向在拉伸、切除上完全一致（向外扩 / 向内缩 / 居中 / 两侧），可以互相套用直觉。

## 工程图明细表 / 多图纸 / 局部放大（2026-12-13 实机验收，G25/G26）

- `InsertBomTable4` **10 参**、`NewSheet4` **16 参**、`CreateDetailViewAt4` **12 参**——少一个就是「非选择性的参数」，不是参数类型错。
- BOM 归属哪张图纸只有一条活路：`IFeature.GetSpecificFeature2().GetAnnotation().Owner`（`OwnerType==1` 即 ISheet）→`GetName()`。`Sheet.GetBomTable()` 是死 CDispatch，`View.GetTableAnnotations()` 不含 BOM，`BomFeat` 的 `GetOwnerFeature()` 为空。
- `NewSheet4` 的 `Scale1/Scale2` **不落到图纸比例**，建完必须再 `Sheet.SetScale(scale, 1.0, False, False)`；`BomType=TopLevelOnly(2)` 在本机出空表（RowCount=1），工具直接拒绝。
- `CreateDetailViewAt4` 的原生落点会随放大圆位置漂 16–36 mm；工具建完用 `View.Position = VARIANT(VT_ARRAY|VT_R8, (x,y,0))` 回压（直接赋 tuple 会被错位解读成 `(0, py)`）。
- GB 模板表头在**最后一行**、数据自下而上，`dwg_read_bom` 已按序号升序翻正；「材料」列底层绑英文 `Material`，回包里 `材料`/`material` 双键都给。
- 锚点随图纸格式：`gb_a2` 落 (584.0, 66.0) mm（标题栏正上方）；新建图纸的「图纸格式2」只有一个定位点，A3 会落 (10, 287) mm，工具回 `anchorNote` 提示改用 `useAnchorPoint=false` + `xMm/yMm`。
- 多图纸后工程图标题变「文件名 - 图纸N」，`doc` 传路径最稳；`focus_doc` 有裸名容错，但裸名与同名 `.SLDASM` 撞车时第一轮精确匹配优先。

## 工程图 2D 标注：拾取 → 建尺寸 → 自检 → 清单（2026-12-13 实机验收，G29）

`drawing_pick` → `drawing_dimension` → `drawing_dimensions` 是工程图侧对标建模端 `feat_pick` + 特征树自检的闭环，单位一律 **mm**（沉在 `_xyz_mm` 里换算）。

- **`a`/`b` 传什么**：`drawing_pick` 回包里的行，或 `{"index":3}` / `{"type":"EDGE","index":3}`。`kind="radius"`/`"diameter"` 只给 `a`。
- **`swInputDimValOnCreate` 真值是 10**（`swXTAssemSaveFormat` 才是 12，写成 12 会改装配保存格式）。`drawing_dimension` 内部自己 `SetUserPreferenceToggle(10,False)` 并在 finally 恢复，别在外面重复设。
- **`expect_mm` 一定要给**：建完立刻回读 `GetDimension2(0).SystemValue*1000`，偏差超 `tol_mm` 就删掉刚建这条并抛 `DIM_VALUE_MISMATCH`（回包文字里带 `rolledBack=True`）。不给就只能信 SW。
- **两条尺寸的实体必须同源**：同为视图边线（`EDGE`）或同为草图段（`SKETCHSEGMENT`），混用报 `MIXED_ENTITY_SOURCE`。同一条边选两次会「True 但不进选择集」（计数 1→1）——垂直尺寸拿底边对底边就是这种死法，表现为 `AddVerticalDimension2` 返回 None。
- **`drawing_dimensions` 的 `list` 含 `GetFirstView()` 那张图纸视图本身**（`viewKind="sheet"`），图纸草图上的尺寸只挂在那里。`GetFirstDisplayDimension`/`GetNext3/4/5`/`Annotation.GetNext3` 本机全 MISSING，只能用 `GetDisplayDimensions()` 的 tuple。
- **坐标变换是列主序 3×4 + 比例**：`ArrayData` `[0..2]`=x轴、`[3..5]`=y轴、`[6..8]`=z轴、`[9..11]`=平移(米)、`[12]`=比例。按行主序 4×4 读，60 mm 的边会读成 20 mm。
- **别用网格 `SelectByID2` 盲扫**：≈11 ms/点、大半不中。`GetVisibleEntities2` 首参必须 `VARIANT(VT_DISPATCH, None)`（传 `None` 直接 `DISP_E_TYPEMISMATCH`），返回**模型空间**坐标，靠 `ModelToViewTransform` 投影到图纸。端点解析 ≈121 ms/条，所以默认 `resolve="none"` 只给句柄，要几何才 `"all"`。
- **`ActiveSketch` 恒非 None，不能当草图态判据**；可标注门是「`Select4` 真把边选进选择集」+ 计数对得上。

## 回包

```json
{"ok": true,  "data": {...}, "ms": 61}
{"ok": false, "code": "SW_ERROR", "message": "中文说明", "ms": 12}
```

常见 `code`：`SW_ERROR`（SwError，消息自带 `CODE：说明` 前缀，已拆开）、`PY_ERROR`（Python 异常）、`TIMEOUT`（超时已杀子进程，下次自动重启）、`CHILD_DEAD`、`NO_TEMPLATE`（工程图模板缺失）、`BAD_REQUEST`。

出错时先看 `code` 再看 `message`，不要重试同一个请求——TIMEOUT 之后子进程是新的，COM 状态可能已经脏了，先 `census` 看现状。

## 改代码后的开发流程

1. 改 `packages\core\py\*.py`
2. `& pwsh -NoProfile -File ...\sw.ps1 -Reload`（或 `Invoke-RestMethod -Method Post http://127.0.0.1:47901/reload`）
3. 下一次 op 请求自动重建子进程，新代码生效
4. 子进程 stderr 落在 `D:\DSH-MODELING\work\logs\sw-bridge-stderr.log`，也可以 `GET /log?n=60`

**桥自己的事查事件流水**（op `journal source=bridge`，opOnly；原 `sw_forge_log` 已下沉，落盘 `logs\bridge-events-YYYYMMDD.jsonl`，重启不丢、留 30 天）：提交/结束（ok、code、耗时）、`busy`（被谁挡住、挡了多久）、`pending`（窗口到点）、`stalled`（看门狗判无输出）、`reload` / `reload_denied`、`child_spawn` / `child_ready`（几个 op、启动多久）/ `child_exit`（返回码、预期原因还是 `died` 意外、末几行 stderr）。「刚才那步怎么没跑 / 为什么被拒 / 子进程怎么死的」先看这里，别先怀疑 trim 了 SW。命令行等价物：`sw events`。

**开发期临时零件走 SW Forge 的「开发草稿」工具（`dev_*` op / `sw_forge_dev_*`），不许裸 `sw.NewDocument` / `sw_forge_new`**（2026-12-16 定，之前探针堆了 16 个「零件N」没关被用户点名）：

| op | JS 工具 | 干什么 |
|---|---|---|
| `dev_new` | opOnly | **建件即命名**：`{name:"圆周阵列", purpose:"这一件验什么"}` → `work\tests\测试_圆周阵列_01.SLDPRT`（编号自动往下排，`index` 可指定）。不给 `name` 或 `purpose` 直接报错。**受试验预算闸约束**（见下） |
| `dev_list` | opOnly | 看现状：测试件有哪些（标题/路径/脏）、草稿账本还挂着什么、有没有没名字的空壳、本窗口预算余量 |
| `dev_close` | opOnly | 关指定测试件（`doc`，标题或路径都认）；`delete:true` 连文件一起删——**只删 `work\tests` 里的**，别处一律 `NOT_TEST`；`stale:true`（不配 doc）一次删掉 tests 目录里当前没开着的全部 `测试_*.SLDPRT`；`all:true` 才清草稿账本 |
| `dev_gate` | opOnly | **试验预算闸**：看本窗口已建几个 / 还剩几个 / 卡在哪（`allowNext`、`blockers`）；`reset:true` + `note` 手动开新窗口 |

**试验预算闸（2026-12-17 定，dev_new 必过）**：原先的文档预算守卫只拦 `new/open`，`dev_new` 全绕过；而且它数「当前开着的文档数」——「建一件→测完关掉→再建一件」的循环永远不触发（实撞：8 字形莫比乌斯环调参一晚 dev_new 连开 26 件）。现在 `dev_new` 进门就过闸：
- `purpose` 必填（一句话说清这一件验什么，≤160 字），不写清直接 `BAD_REQUEST`；
- 每窗口默认最多新建 **4** 件（`SW_FORGE_TEST_BUDGET`），超了回 `TEST_BUDGET` 并列出本窗口已建清单 + 三条出路：同一件退特征/改参数复验、先量数值再定参数、实在要新窗就 `dev_gate {reset:true, note:"新窗口要验什么"}`；
- `force:true` 可越过预算但必须附 `why`，每窗口最多 force **2** 次（`SW_FORGE_TEST_FORCE`），超了 `TEST_FORCE_CAP`；
- 还开着的测试件 ≥ **4** 个 → `TEST_OPEN_PILE`（先 `dev_close {doc:…, delete:true}`）；tests 目录遗留文件 ≥ **12** 个 → `TEST_PILE`（先 `dev_close {stale:true}`）；
- 窗口 30 分钟无动作自动开新窗（`SW_FORGE_TEST_IDLE_MIN`）；账本 `work\tests\_ledger.json`。
- 调参扫值时优先：**先量后算 → 同一件里改 → 增开新件才过闸记账**；扫值第一件定下来后，第二件起基本都会被 `TEST_BUDGET` 拦，被拦时按回包提示走 reset（带 note 说清这一窗要扫什么）。

- 直接写 Python 探针脚本时走同一份账本的上下文管理器：
```python
with sw_com.scratch_part(sw) as doc:   # 退出/异常自动 close_document(discard=True)
    ...建板、测孔、量体积...
```
- 上限按**进程**计（默认 2，`SW_FORGE_SCRATCH_LIMIT` 可改）：桥的常驻进程和探针进程互不影响；
- 每次新建/关闭记在 `%TEMP%\sw-forge-scratch\open.json`，进程退出 atexit 只收本进程登记的草稿；
- 进程被硬杀没跑到 atexit：下一次 `dev_list` / `dev_new` / `dev_close` 或任何脚本调 `sw_com.sweep_scratch_docs(sw)` 会按账本把不在现场的条目划掉、还开着的旧草稿收掉；
- 守卫只认 `scratch_part` / `new_scratch_part` / `dev_new` 建出来的文档，**不碰**用户自己开的件（如实测时开着的 `百岁山瓶.SLDPRT`）。

## 建件即命名（2026-12-16 定，硬性）

文档列表里全叫「零件N」时就认不出谁是谁，关错一次就找不回来：当天一次 `close {title:"零件6"}`
（正名是 `doc`）把 `title` 静默忽略，等于"没点名"→ 一次关掉 3 个文档，含别人正在测的活件。两条一起落：

- **建件即命名**：`new {name:"滚花螺母_v5"}` / `dev_new {name:"圆周阵列"}` 立刻 SaveAs，文档列表里当场有身份：
  - 测试件 `测试_<方向>_<NN>.SLDPRT`，固定落 `D:\DSH-MODELING\work\tests`（`SW_FORGE_TEST_DIR` 可改），
    同一方向自动续号（`_01`、`_02`…），复现某次测试用 `index` 钉住编号；
  - 作品/正式件 `名字_v<N>.SLDPRT`（沿用现在的版本号习惯），落 `out\`；
  - 重名不覆盖：已存在直接 `FILE_EXISTS`，要新版本就换号。
- **关件必须点名**：`close` 只认 `doc`（标题或路径）；不点名且没 `all:true` 一律 `NEED_TARGET` 并列出当前文档；
  白名单外的参数名（如 `title`）直接 `BAD_REQUEST`，不再"听不懂就当没传"。

新加 op 不需要动桥：往对应 `ops_*.py` 里加函数 + `@op` 即可，`/ops` 端点会扫出来。

- **任意方位的草图要「先转面、再画轴对齐图形」**（2026-12-14 手轮键槽实测）。`plane` 补了角度模式：
  `{"op":"plane","on":"top","axis":"基准轴1","angle_deg":30}` → 回包 `axes.n` 就是新面法向（实测 `(0.5,0.866,0)`），
  在其上用 `polyline` 画**轴对齐**矩形（5×40 → 量回 5.0/40.0/5.0/40.0），再 `cut` 单向到位，一次成功。
  - 反面教训：**旋转过的矩形轮廓在 SW 里会被改形**——同一份 60° 矩形在空白件 `SketchModifyRotate` 转得对，
    在带实体的件里退化成 1.05°，切出 5.19×2.3 的歪槽；改用显式世界坐标的 4 条线（5/6.3 的矩形）也被改形，
    量回 4.596/4.98/5.329/7.093。关草图推理（`swSketchInference`=249 / `swSketchSnapsHVLines`=275 / `swSketchInferFromModel`=95）
    一样被改形，别再试。所以"斜的东西"一律靠基准面转，不靠草图转。
  - 另有一条：把等价矩形放到**垂直于槽轴的面**上（如 90° 键槽那版走 `top` 面 + 单向 10.3），也能切成功；
    但**同一矩形换个面就吃 `COM_NULL`**（前视面画 y=7.0..10.3 × x=±2.5 四方向全灭），所以选面时要试。

- **中点面 / 两侧对称、平行过点、相切（2026-12-14 补）**：SW 自带的 `128=MidPlane` 与 `2=Perpendicular`
  在 2024 上**建不出可用面**（≥15 组组合：要么退化成与第一参考重合，要么返回 None），
  所以桥改成"自己算平面 + `8=Distance` 从第一参考偏移"。
  - `{"op":"plane","mid":[{"on":"top"},{"face_point_mm":[0,0,0]}]}` → 中面；两参考不平行报 `NOT_PARALLEL`。
  - `{"op":"plane","parallel_to":"front","through_mm":[0,0,15]}` → 过点平行面；相切把 `parallel_to`
    换成 `tangent_to` + `at_mm`（点必须落在圆柱/圆面上，等于"平面到轴心距离 = 半径"）。
  - **负偏移必须 OR `256=OptionFlip`**：实体面上传负距离，面会贴在原地不动（实测）。
  - **轴要落在基准面内**：上视 + Z 轴 90° 成立（→ n=(1,0,0)），
    **前视 + Z 轴 90°/89° 一律 `REF_PLANE_FAILED`**（轴垂直于面，绕轴转等于面内自转，SW 判无变化）。

## 孔：标准孔与异型孔向导（2026-12-16 Toolbox 接通，feature 包）

本机 Toolbox 从"没注册"变成"已接通"：`HKLM\SOFTWARE\SolidWorks\AddInsStartup\{ED78333F…}` 与 `{ED783340…}` 补上了 `(默认)=1`，`HKLM\SOFTWARE\SolidWorks\AddIns\{同两个}` 补了无名默认值 + `Title`。SW 启动后进程里能看到 `swtoolbox.dll` / `swbrowser.dll` / `HARDWAREU.dll`（32.0.1.0004）。**异型孔向导在 SW 界面里现在能正常用，GB 库（`D:\SOLIDWORKS Data\browser\GB`）齐全**，中文库分支 `lang\chinese-simplified\swbrowser.sldedb` 已补。

forge 侧的三个孔入口（都挂在 `sw_feat`，走的是**几何等效**、不吃 Toolbox）：

| op | 干什么 | 参数要点 |
|---|---|---|
| `hole` | 给定点打直圆孔 | `positions`（mm）+ `diameter_mm` + `end=through_all/blind`（盲孔给 `depth_mm`） |
| `hole_std` | 国标沉孔：`counterbore`（GB/T 70.1 柱形）/`countersink`（GB/T 70.3，默认 90°）/`through` | `size=M3–M12`、`fit=close/medium/loose`、`positions`，可选 `through_dia_mm`/`cb_dia_mm`/`cb_depth_mm` 覆盖表值 |
| `hole_table` | 查内置规格表，不建模 | `size` 可选 |
| `hole_wizard` | **Toolbox 异型孔向导**（真标准孔特征，出图带孔标注），带自校验+回落 | `type=counterbore/countersink/hole`、`size=M…`、`end=through/through_both/blind`、`positions`，工具名 `sw_feat_hole_wizard` |
| `hole_wizard_table` | 查 GB 紧固件索引表 | `type` 可选 |

```powershell
SW 'hole_std' '{"type":"counterbore","size":"M6","fit":"medium","positions":[[10,10,0],[40,10,0]],"face_point_mm":[25,10,0]}'
```

一次传多个 `positions` 时，通孔圆画在同一张草图贯通切除、沉孔圆画在第二张草图定深切除——**10 个孔也只多 2 个切除特征**。

**异型孔向导（`HoleWizard5`）已于 2026-12-16 封装成 `hole_wizard` op（工具 `sw_feat_hole_wizard`，伴随 `hole_wizard_table` / `sw_feat_hole_wizard_table` 查 GB 紧固件索引）**。它自带解析自校验：建完立刻量切除体积与 GB 解析值比对（0.5–2.0 倍量级比），不过就回滚向导特征、自动回落几何等效。实测可用路径：柱沉孔/锥沉孔 `end=through`；**2026-12-22 补齐后柱/锥沉/普通孔的全部端条件（`through`/`through_both`/`blind`）都走真向导**（回包 `engine=toolbox-wizard`）——根因是 `HoleWizard5` 的 Value1..12 里钻尖角没传：柱/锥沉是 **Value5**、普通孔是 **Value2**，`blind` 与 `through_both` 必须显式传 `math.radians(118.0)`，`through` 该位保持 0（盲孔不给会切出与尺寸无关的恒定大块，曾把正常路径误判成坏分支）；`fit` 写 Value4（柱/锥沉）或 Value1（普通孔），`close/medium/loose=0/1/2`；未显式覆盖沉头尺寸时 Value 传 0 由 Toolbox 查 GB 表。`type=hole` 默认紧固件改为 **356**（螺钉间隙，size=M6）；355 是钻孔大小表、708 是暗销孔表，只认 `Øx.x`（代码把 `6.6`/`Ø6.60` 自动归一为 `Ø6.6`，给 M6 报 `BAD_REQUEST`）；357 螺纹钻孔仍用 M 规格。校验不过仍按 `fallback` 回落几何等效（`engine=geometry-forced`）。**2026-12-21 补：`type=tap`（GB fastener 359 螺纹孔 / 358 短底孔）与 `type=pipetap`（fastener 360，size 只认 `3/8`）的 blind/through 已走通真向导**——`Value1=ThreadDepth`、`Value6=118°`（螺纹盲孔钻尖角）、`Value7=1`（CosmeticThreadType 带标注）；GB 螺纹孔创建瞬间底孔径为 0，必须同 op 内 `GetDefinition` → `AccessSelections(doc, empty_dispatch())` → 设 `TapDrillDiameter/ThruTapDrillDiameter`（别设 ThreadDiameter）→ `ModifyDefinition(d, doc, empty_dispatch())` → `ReleaseSelectionAccess` → `ForceRebuild3(False)`；盲孔底孔深必须 > 螺纹深，两者相等会触发 SW2024 锥度坏分支（Rc3/8 切出 Ø43.688、dV=-71994.83），代码参数层直接拒。实测 M6 blind depth15/thread12 dV=-304.356、Rc3/8 blind depth15/thread14 dV=-3043.666。HoleWzd 的孔位草图在树里是独立顶层 ProfileFeature（不在子特征链里），`sketch_cleanup` 已按“紧挨 HoleWzd 前的顶层草图”识别为已消耗。

底层 `HoleWizard5` 的硬约束（再改这段代码前先读）：**必须正好 27 个参数**（少一个会报 `类型不匹配 (0x80020005) 参数 20`，极具误导性）；选择集类型串只能写 `EXTSKETCHPOINT` + 点名 `Point{n}@草图名`（`SKETCH`/`SKETCHPOINT` 返回 True 但不建特征）；GB 标准索引 = 13；`GetFastenerTypes` 一次性可用后恒 False，所以紧固件索引走硬编码表（柱沉孔 361、锥沉孔 362、普通孔默认 356（螺钉间隙；可选 355 钻孔大小/357 螺纹钻孔/708 暗销孔））。`GetFastenerTableTypes/GetFastenerTable` 可离线读出 GB 表核对合法 size：355 是 `Ø6.6` 这类直径规格、356 才是 `M6` 螺钉间隙——给 355 传 `M6` 会让 `HoleWizard5` 返回 None。

**判定 Toolbox 加载没加载，只看进程模块**：

```powershell
(Get-Process SLDWORKS).Modules | Where-Object ModuleName -match 'swtoolbox|swbrowser'
```

`sw.GetAddInObject("{ED78333F-D5DB-11d4-BD5A-00C04F019809}")` **在模块明明已加载时仍会抛 `ELEMENTNOTFOUND`**（2026-12-16 实测假阴性），别拿它当判据。另外 SW 启动要等 60–150 秒，splash 阶段只有 ~160 MB、稳态 560–800 MB，过早探测会看成"没加载"。

## 坑

- **放样取轮廓：别再靠"最后两张草图"**（2026-12-21 R6-2；2026-12-22 Q5 收口）。
  `loft` 支持 `planes:["front","基准面1"]` 按**基准面**选轮廓（`pickedBy="plane-match"`，
  回包 `planeMatches[{plane, sketch, normalDot, gapMm}]`），顺序由面给，中间插草图也不会错位；
  优先级 `profiles` > `planes` > 最后两张。判定用
  `ProfileFeature.GetSpecificFeature2 → ISketch.ModelToSketchTransform.ArrayData`（**不用进草图**）：
  法向点积 ≥ 0.9999 且草图原点沿法向偏移 ≤ 0.2 mm。
- **`ModelToSketchTransform` 方向已定死：模型→草图**（2026-12-22 实机复核）。前 9 个是列主序
  3×3 旋转 A，后 3 个是平移 t（米），草图原点在模型里 = `-Aᵀ·t`，模型法向 = A 的第三行。
  实测 front 偏移 30 / top 偏移 25 / right 偏移 20 与实体上视面 y=15 的草图，算出的原点/法向
  与 `RefPlane.Transform.ArrayData` / 实体面 `Normal` 全部一致（(0,0,30)/(0,25,0)/(20,0,0)/(0,15,0)）。
  旧实现同时返回“草图→模型”的假原点，会把偏移面草图误配到同方向的另一张基准面
  （如 y=15 的面草图 gap 0 误配成上视基准面 y=0），现已删掉假解释。
- **实体平面上的草图可以放样，但 `planes` 不按实体面索引**（2026-12-22）：
  `ISketch.GetReferenceEntity(byref)` 对实体面返回 LEntityType=2、`Normal` 可读、无 `GetTypeName2`；
  其 `ModelToSketchTransform` 仍可读，所以显式 `profiles` 直接能放样（实机 box 顶面 y=15 Ø12 →
  基准面1 y=25 Ø6：体积 36659.63 = 36000 + 659.73 理论，误差 0.015%）。`planes` 只认 RefPlane 名单，
  若同法向实体面草图偏移 > 0.2 mm 配不上，抛 `LOFT_PROFILE_ON_FACE_UNSUPPORTED`，
  提示改用 `profiles` 或建重合基准面（此前“PlanarFace 无 Transform”只指实体面没有
  `IRefPlane.Transform`，不是没有 `ISketch.ModelToSketchTransform`）。
- **放样雷区：多出来的草图建在“上视”面上就会失败**（2026-12-21 实测，反复复现）；
  **2026-12-22 起在 `loft` 入口前置检查**。轮廓两张在前视 + 基准面1（Ø20→Ø8，体积 4900.585）
  本身没问题；只要**轮廓之外最后建的那张草图落在上视面**，`InsertProtrusionBlend2` 就回 None——
  `profiles` 显式指定、压缩那张草图、`EditRebuild3` 后重试都不救；同一张草图建在**前视或右视**
  上则完全正常；把上视草图挪到轮廓**之前**建也正常。现在清选择/放样之前先扫顶层未压缩草图
  （不递归子特征，毫秒级），命中就直接抛 `LOFT_TRAILING_TOP_SKETCH` 并给修复提示
  （挪到轮廓前 / 改前视右视 / 只传 profiles 也绕不过），不再等 SW 静默回 None、不改文档。
- **混合轮廓放样实测**（2026-12-22）：前视 40×20 矩形 + 基准面1(z=40) Ø16 圆，
  `planes=["front","基准面1"]` → 单实体、`planeMatches` 两项 gap 0.0、体积 18780.88 mm³；
  垂直面矩形按面选交互通过。
- **全局串行**。桥用一把锁，不要并发提交——SW 单实例，"当前选中的面/边"是全局状态，并发会让圆角加到错的边上。
- **`build` 的 `sketch` 步只认 front / top / right**（`on="face"` 会报 `COM_ERROR：选不中基准面 'face'`）。要在实体面上画，先单独调 `sketch_face`，再把草图名交给 `extrude` / `cut` 步——2026-12-13 实测，面上盲切朝材料内可用。
- **批量自动跑脚本时先认领文档**。`NewDocument` 出来的文档不一定是 `ActiveDoc`（焦点可能还留在你正开着的那件上），这时按名字选基准面会落到别的文档上，症状是草图名对不上树（`SELECT_FAILED：选不中源草图 草图N`，单跑却必过）。跑之前显式激活并回读标题一致再开工。
- **守卫仍然生效**。`new` 有连续次数预算，超了会被拦；这不是 bug。
- **超时默认 900 秒**，长任务（`study` 扫描、装配重建）可以在请求体加 `"timeout": 1800`。
- **中文模板名**。工程图视图只认 `*前视` / `*上视` / `*右视` / `*等轴测`，英文名静默返回 None 且耗时 0.00 s。
- **px 侧 stdout 只许 JSON**。写调试用 `print(..., file=sys.stderr)`，往 stdout 打东西会被当成回包噪声。
- **`view` 出的是看板图**，BMP 视觉模型不收，走 PNG/JPG。
- **视角名只是候选**（2026-12-13 实测，环状件）：`*Top` 出来可能是“看脸”方向且上下颠倒，`*Front` 才是俯视，`*Isometric` 可能与 bbox 不自洽。拿到图用 bbox 主轴核对朝向，别把标签当结论。
- **`cut` 的盲切默认是双向的**（`FeatureCut4` 用 `Sd=False`、`D1=D2=depth`）。要单向开孔，`build` 的 `cut` 步加 **`one_way:true`**，并且**方向还得自己给**——cut 的默认方向与拉伸相反，同一张前视草图拉伸走 +Z、盲切走 −Z，要朝 +Z 就得 `reverse:true`。2026-12-13 三通管实测：不加 reverse 只切掉对面壁 8 260 mm³，体积从 77 186 掉到 153 851。
- **反侧切除（`flip_side`）**：`FeatureCut4` 第 2 参数 `Flip` 是“切轮廓外侧/保留轮廓内侧”，回读 `IExtrudeFeatureData2.FlipSideToCut`；与 `reverse`（第 3 参数 `Dir`，沿法向换深度方向）不是一回事。`extrude(cut=true, flip_side=true)` / `build` 的 `cut` 步 `flip_side:true`（兼容写 `flip`）会把它传进 `FeatureCut4`，回包新增 `flipSide/requestedFlipSide/actualFlipSide/readbackFlipSide/flipSideVerified/flipSideConsistent`；回读不一致或读不到时带 warning。非切除传 `flip_side` 写前报 `BAD_REQUEST`。典型用法：先拉伸实心圆柱，再在垂直基准面画同径圆 `cut` + `end:"through_all_both"` + `flip_side:true`，切掉圆外、留下公共部分（两圆柱相交 Steinmetz 体）。
- **`feat_pick` 支持多面**：`faces:[{point_mm,normal}, ...]` 一次选中多张面（抽壳/拔模用）。单面调用（`point_mm`/`normal`）照旧。`feat_shell` 回包 ok 恒真、不校验，判成功要去 `inspect` 看树里有没有 `Shell` 特征。
- **多边选择（2026-12-16，0.1.9）**：`feat_pick {"edges":[{origin_mm,direction_mm,radius_mm}, …]}` 多条射线累成一份选择集（`op=pick_edges`）；
  **`feat_chamfer` / `feat_fillet` 自己就能吃 `edges`**，内部先选齐再发**一次**特征 —— 特征树里只有 `倒角1` 一个，不再是每个棱边一条。
  实测：Ø30 滚花螺母的 4 条棱边（外圆上下 + 孔口上下）一次倒角 1×45°，去料 **126.292 mm³**（解析 126.3），V 与 4 个独立倒角逐位相同（9 465.817 / 9 465.819），特征树 12 → **9** 项。
  一条边都没打中时抛 `NO_EDGE`，不会拿空选择集静默倒角。圆边（闭合边）拿不到端点中点，回包 `edges[].mid_mm` 为 `null`。
- **`open` 默认可写**（2026-12-13 起 `readOnly` 默认 false）。要只读请显式 `readOnly:true`；老行为会让「另存→close→open」拿回只读文档，后续 build/save 静默失败。
- **草图实体只有 11 种**：`line` / `centerline` / `rectangle` / `circle` / `arc` / `polyline` / `point` + 4 种样条
  `spline`（过点）/ `spline_eq`（y=f(x)）/ `spline_eq3`（x(t),y(t),z(t)）/ `spline3`（3D/贴面）。
  - `spline` 走 `CreateSpline2(points, simulate_natural_ends)`——一参的 `CreateSpline` 在 pywin32 下必抛
    `TypeError: NoneType not callable`。第二参是「自然端条件」，不是闭合开关。
  - `spline3` **只能配 `on:"3d"`**（3D 草图，走 `Insert3DSketch`）；二维草图里调它不报错但什么都不生成。
    它的 Status 参必须是 `VARIANT(VT_BYREF|VT_VARIANT, VARIANT(VT_I4,0))`，别的一律「参数 5 类型不匹配」。
  - `spline_eq3` 单条首尾重合的参数样条**不算闭合轮廓**（该方法没有 closed 参数），要拉伸得补一条弦或拆两段。
  - 曲线类母线优先样条：波纹管 4 面 / `build` 9 s，vs 646 段 polyline 的 638 面 / 136 s。样条会过冲，`bbox` 常比名义大千分之几。
  - **`arc` 靠 10 参 `CreateArc` + 关推理**（2026-12-14 修，三层坑）：`Create3PointArc(from,to,through)` 的
    第三点会被丢，弦长 10、矢高 0.5/1/3 全建出同一个 90° 弧（弧长恒 弦长×1.1107）；正解是解外接圆心后调
    10 参 `CreateArc(XC,YC,ZC, XS,YS,ZS, XE,YE,ZE, Direction)`（1=CCW / −1=CW），类型库里那个 4 参
    `CreateArc(P1,P2,P3,Dir)` 是旧签名（塞点数组一律「类型不匹配」），`CreateArc2` 在 SW2024 动态派发里
    根本不存在。但光换 API 仍会错：**SW 草图推理会在退出草图时把弧终点吸附成「起点−90°」**（87.2° 弧被改成
    90°），必须 `SketchManager.AddToDB = True` 关推理（建完还原）。回归 60/80/87.2/90/100/120/150° 七个扫掠角
    误差全 ≤0.0005%、端点一个不动。
  - **相切同圆的多段弧会并成一张回转面**：波纹管 4 波 × 3 弧草图阵列，弧被改形（曲率不连续）时 30 面，
    弧修准（相邻两弧同圆心、G1）后 **24 面** —— 每个波谷处内外两对弧各并 1 张 torus，3 个谷省 6 面。
    但"少图元"仍是减面的唯一大杠杆：同形状一条样条 4 面。
- **`sketch` 全部图元已统一关推理（2026-12-15，`bbf34d5`）**：`_draw_entities` 内层设 `AddToDB=True`
    （拆 `_draw_entities_raw` + 薄包装，`finally` 还原）。贴着实体的坐标不再被吸：同一张上视面草图，
    远处 (40,0)→(50,0)、(−50,0)→(−40,0) 都精确 10.000，而贴着扫掠体的 (12,0)→(22,0) 曾是 **9.337** ——
    端切轮廓一贴上去就变形（段长 3.5/2.6/1.3/3.406 被改成 3.675/1.998/0.95/3.379），`FeatureCut4`
    四种组合全 `COM_NULL`。修后探针 10.000、轮廓段长全对解析。**两个附带坑**：① 一张草图里放两个
    轮廓切不动，拆成两张草图两刀才稳；② `build` 的步骤级 `ok` 与最外层 `ok` 不同源，`cut` 失败时
    外层仍 `ok:true`，要看 `data.ok`。**2026-12-28 已修正**：`ops_document.build` 把 `sw_feature.build` 的内层
    `ok:false` 转成 `SwError`，外层回 `ok:false` + `code/message`，`data` 保留 `failedStep/created/rolled_back/rollbackCheck`
    失败报告；`recorder` 的 step 行也按 `data.rolled_back` 把被回滚特征记 `ok:false`。
  - **`GetBodyBox` / `Face2.GetBox` 对螺旋扫掠体给虚胖包围盒**：弹簧垫圈同一件，三角化 5 316 个顶点
    半径恒 8.100~13.550、X/Y 均 ±13.550、按 30° 分箱最大半径全 13.55，而 `GetBodyBox` 报 Y ±14.252
    （+0.70）、X ±13.580（+0.03）。核对薄壁回转/螺旋件用 `Face2.GetTessTriangles` 交叉验，别只信 bbox。
- **`sweep` 沿螺旋线的路径选择（2026-12-14 修）**：路径先试 `SKETCH` 会命中螺旋线的**父草图（那条圆）**，
  于是"沿路径扫掠"实际沿圆走 —— 1.5 圈螺旋只出 0.5 圈（V 2 225.707 → 744.249，33.4%），bboxZ 从 8.0 涨到 13.7。
  现在路径名含「螺旋线」/`helix` 时优先 `REFERENCECURVES`。**判据：与螺距（p=4/6/8 都 33.6~34.2%）、旋向、
  `InsertProtrusionSwept4` 的 11 个参数全无关**，只与"路径选中的是哪条曲线"有关。
  另注：扫掠失败时 `GetLastFeatureAdded` 会返回**上一个**特征，旧实现因此假阳性（报 ok 并回带旧体积）——
  核对 `created[0].name` 是否为新名字。
- **线性阵列方向用 `axis`**：`"x"/"y"/"z"` 或三分量向量（2026-12-14 起不再写死 X）。它靠"枚举实体边、挑该轴向跨度 >5 mm 的直边"定方向，所以件上**必须有该方向的直边**；圆周阵列不够轴名时自动建 Z 轴（右视 × 上视）。**默认（不给 `axis`）仍是 X**，别指望它跟着件的长轴走。
- **圆周阵列带修饰特征要写 `features`**（2026-12-14）：`feat_pattern` 默认只把 `feature` 指定的母特征选进 mark=4，拔模这类修饰特征会留在第 1 份。手轮实测只阵 `凸台-拉伸1` → V=276 662.9（差 2 根未拔模辐条），补 `features:["拔模1"]` → 220 243.5（三根都带）。拔模自己也当不了种子（不产新面）。
- **草图阵列 = `build` 的 `sketch` 步加 `pattern`**（2026-12-14），跟 `feat_pattern` 的特征阵列两回事：
  前者在草图里复制图元（一个特征、一条轮廓，能做出连续无缝的一体件），后者复制已长出来的实体。
  - `{"type":"linear","count_x":4,"spacing_x":20,"seeds":[2]}` —— 间距**传米**（代码里 `* MM` 由你给 mm），
    `DeleteInstances` 是 **BSTR 不是布尔**。
  - 圆周**别用 `CreateCircularSketchStepAndRepeat`**：它的圆弧中心不由选择集决定，恒在「种子 + ArcRadius·(+X)」
    （Ø8 孔在 x=25 的件被绕到 x=50，孔全跑出实体）；内部已改走 `RotateOrCopy3DAboutVector`
    `{"type":"circular","count":4,"angle":360,"center":[0,0,0]}`。
  - 阵列后段数没涨会抛 `SKETCH_PATTERN_FAILED`。草图阵列的代价：N 段独立样条 → N 组面（波纹管 v1 一整条母线 4 面，v2 草图阵列 14 面）。
- **薄壁旋转（`revolve` 的 `thin`/`thickness`/`thin_type`）**：走 `FeatureRevolve2` 的 IsThin/ThinType/Thk1/Thk2，
  四档与拉伸同名同义。但要记住**壁长在哪侧由轮廓走向决定**：竖线 `(30,0)→(30,50)` 用 `opposite` 向内，
  沿 +Z 走的母线用 `one_direction` 才向内。厚度沿**法向**量，斜面径向厚度 = `t/cosθ`。
- **键槽切除别让槽边和孔壁相切**（2026-12-14）：Ø16 孔 + b=5/t2=2.3 键槽，矩形内边取在 x=8（正好等于孔半径）时轮廓与孔圆柱面相切，`cut` 四个方向全试仍是 `COM_NULL`；内边让进 0.01 mm（x=7.99..10.3，y=±2.5，深 40）立刻成功。多出来的体积约 1.7 mm³（461.79 vs 理论 460），在 ±1.5% 容差里。
- **`close` 的定位参数名是 `doc`**（标题或路径都行，带不带 `.sldprt` 都认），**不是 `title` / `path`**。传错名字不报错，直接掉进「只关本桥建的文档」分支、回一句「没有需要关的文档」，看着像已经关干净了，其实 docCount 没动。`all:true` 也只覆盖桥的归属簿。**2026-12-16 起归属簿落盘**（`logs\owned-docs.json`，跨子进程/`/reload` 都认得，含 `drawing` 建的工程图），正常不用再 `force:true`；只在"用户手开的件"或账本过期（14 天）时才需要点名 + `force:true`。

- **自定义基准面（`基准面1` 这类）可以直给 3D 模型坐标**（2026-12-14 修）：以前 `sketch` 的 3D 点投影只认 front/top/right，偏移面落到 front 分支取 (x,y)，四点 x 相同就塌成 2 条 12 mm 边（退出草图看着有轮廓，拉伸报 `COM_NULL`）。现在非标准面在 `InsertSketch` 后按 `ModelToSketchTransform` 真换算，读不到报 `SKETCH_TRANSFORM_FAILED`。判据：`sketch_lengths` 该是 4 段 / 周长对得上，只有 2 段就是又退化了。
- **`drawing` 建完自动回图框**（2026-12-14）：回包多 `viewFit:[{view,outlineMm,movedMm,…}]`，每个视图 `fitMm` 是平移量。1:1 下真放不进（Ø220 等轴测 A3 实测算不下）不硬塞，改居中并给 `oversize:true` + `suggestedScale`（实测 0.971）。**`View.Position` 单位是米**（传 mm 会把视图挪到 119.94 m，`GetOutline` 回读变成 119824 这种数）；移完立刻读 `GetOutline` 拿到的是位置本身，要 `EditRebuild3` 之后才准。
- **`save` 回包带 `ms`**（2026-12-14）：工程图首次存盘要整图重建，手轮实测 **212 706 ms**，期间 SW 主线程不响应任何 op（前台 120 s 超时别误判"还在跑"）；二次存同一份 374 ms。超 40 s 会附 `slow:true` + `hint`。
- **`drawing_dimension` 的 `expect_mm` / `tol_mm`**（2026-12-14 修）：以前代码只认 `expectMm`/`tolMm`，按文档传 snake_case 会被静默丢掉（回包 `expectMm:null`、`expectationApplied:false`）。现在两个写法都收，`expectationApplied:true` 才算自检真的跑了。
- **参考几何有全局 / 文档两级开关**（2026-12-14）：只关全局（`app.GetUserPreferenceToggle`）不够 —— 文档级常还是 True，`基准面1` 的橙框和 `基准轴1` 的名字照样进画面。`capture`/`view` 现在两级都关、两级都还原（`set_ref_geometry_doc`）。**副作用**：文档级改了又还原，SW 仍把文档标脏，且 `SetSaveFlag`/`ClearUndoList` 都清不掉；所以要出图就先拍完所有视角、最后 save 一次（零件 0.35 s）。
- **另存到「被 SW 占用过」的文件名会静默失败**：SW 关文档不释放句柄，`save` 传 `path` 会回 `SAVE_FAILED（错误 None / 警告 None）`，同一路径 `Remove-Item` 也报占用。绕法：关文档 → 杀 SLDWORKS → 重启 → 打开源件 → SaveAs 到该名 → 再建模。
- **`view` 出图前会清选择集并临时隐藏参考几何**（2026-12-14），截完按原值还原：`feat_pick` 刚选过的面不再带高亮框。
- **`feat_draft` 的中性面可以点选**（2026-12-14）：`neutral` 除六向别名外也收 `{"point_mm":[x,y,z],"normal":[nx,ny,nz]}`（`normal` 可省）；六向别名内部按**面积最大**取一张，同方向有多张面（轮毂端面 vs 辐条根面）时只能靠面积蒙。`NO_FACE` 报错会列出最大的 6 张面（法向 + 面积）。

## 只有 HTTP 时怎么跑

连接器的传输类型若只有 HTTP/SSE，就让 `forge_mcp.py` 常驻一份（客户端不做进程托管）：

```powershell
# 前台跑（调试用）
& D:\Python\python.exe D:\DSH-MODELING\repo\sw-forge\packages\core\py\forge_mcp.py --http 47910 --token 换成随机串
# 连接器里填：服务器 URL = http://127.0.0.1:47910/mcp，自定义 Headers: Authorization = Bearer 同一串
```

长期用就做成登录自启的计划任务（`schtasks /create /sc onlogon /tn sw-forge-mcp /tr "..."`），否则每次开机要手动拉一次——这正是要避免的事，所以**优先争取 stdio**。

## 基准轴与扫掠切除（2026-12-15 补）

- **`axis`**：`{"op":"axis","refs":["top","right"]}` → 建出 `基准轴1`（沿 +Z）。
  `InsertAxis2` 只回 bool，**名字按特征树实读**（0.1.8 起）：第一根 `基准轴1`、
  第二根 `基准轴2`，回包带 `nameVerified`。早先写死过 `基准轴1`，
  会让第二根轴上的 `plane(axis=…)` **静默绕错轴**（#5 镂空球就这样切空）。
- **`plane` 角度模式的角度是"半径方向"**：`{"on":"top","axis":"基准轴1","angle_deg":θ}`
  得到"含第 θ 度半径线和 Z 轴"的竖直面，`n` 是该角度的切向、`u`=Z、`v`=半径方向。
- **球面/曲面上打径向孔的做法（#5 镂空球验证）**：先在标准面上转一个面，再
  `plane {"on":"<那个面>","distance_mm":R}` 偏移出**切平面**（偏移面原点正是切点），
  在切平面上画圆 + `cut end=through_all_both` → 孔轴严格沿法向、孔口是正圆。
  直接在前视面上画圆沿 Z 切，孔会是斜椭圆（孔轴与球面法向差一个纬度角）。
  纬度 φ 的带：转面角 = `90° ± asin(y/R)`（`y` 是该带的 Y 坐标）。
  要法向对准 φ 的切向就写 φ。**`angle_deg=0` 会被拒**，用 0.5 代。
- **`feat_sweep_cut`**：`{"op":"feat_sweep_cut","profile":"草图N","path":"螺旋线/涡状线2"}`
  → `InsertCutSwept5`（22 参），特征类型 `SweepCut`。曲线路径自动走 `REFERENCECURVES`。
  参数与 SW「切除-扫描」面板一一对应：

  | 面板 | 参数 | 实测 |
  |---|---|---|
  | 轮廓：草图轮廓 | `profile`（草图名） | ✅ 3D 草图（`plane(curve,point)` 面）也行 |
  | 轮廓：圆形轮廓 | `profile_type:"circular"` + `circular_diameter_mm` | ✅ Ø3 沿螺旋出油槽 |
  | 轮廓：实体轮廓 | `profile_type:"solid"` + `profile`（实体名） | ❌ 恒失败，见下 |
  | 路径 | `path` | ✅ 螺旋走 `REFERENCECURVES`，直线走 `SKETCH` |
  | 引导线 | `guides:[...]`（mark=8，同批按 0.2.2 mark 修正） | ➖ 未验证 |
  | 薄壁特征 | `thin` + `thickness_mm`/`thickness2_mm`/`thin_type` | ✅ 特征名变 `切除-扫描-薄件1` |
  | 合并平滑的面 / 相切 / 对齐 / 传播 | `merge_smooth`/`start_matching`/`end_matching`/`alignment`/`path_align`/`propagate` | ➖ 透传成功，几何无可观测差异 |
  | 扭转控制 | `twist` + `twist_angle_deg`（度，内转弧度） | ✅ **能用，但路径草图必须过主轴**（见下条「扭转三件事」） |

  回包带 `removed_mm3`：成功但 `removed<=0` 会抛 `SWEEP_CUT_EMPTY`。
- **实体轮廓（SOLIDBODY）在本机不可用**：`SelectByID2(body,'SOLIDBODY')` 是成功的
  （选中类型 **76 = swSelSOLIDBODIES**），但 `InsertCutSwept5` 不建特征、体积不变。
  mark 0/1/4、`BODYFEATURE`、`UseFeatScope`/`UseAutoSelect` 四种组合、螺旋/草图两种路径
  全试过——一律失败。op 直接抛 `SWEEP_CUT_NO_SOLID_PROFILE`，别浪费时间调轮廓。
- **API 入口**：`InsertCutSwept5` 在 `IFeatureManager` 上，`doc.InsertCutSwept5`
  报 `AttributeError`；`InsertSweptCut` 这个名字根本不存在（tlb 里只有 InsertCutSwept / 2 / 3 / 4 / 5）。
- **`plane(curve, point)` 建的是 3D 草图面**：`sketch` 能画、`sweep` 能吃，
  **`extrude`/`cut` 不认**（`FeatureCut4` 全 `COM_NULL`）。这种面上要切除，
  改走 `axis` + 角度面，或 `feat_sweep_cut`。
- **`feat_helix` 的 `startPointMm` 不认 `start_angle_deg`**：回包起点恒在角度 0，
  轮廓面定位要自己按 `(R cosφ, R sinφ, z)` 算。
- **菱形滚花链路（2026-12-15 实机，Ø30 黄铜滚花螺母 V=9 465.817 / 1 749 面）**：
  `feat_helix`（plane=top，P=180，rev=0.0833=30° 扭转，右旋）→
  `feat_sweep_cut`（`profile_type:"circular"`，Ø1.2）→ `feat_pattern`（circular 60 / 6° / 绕基准轴）→
  再 `feat_helix`（`clockwise:true`）→ 同参扫掠切除 → 阵列 60。四条实测：
  ① **`clockwise` 真换手**（两条全新沟 9.418 / 9.134 mm³，出图见 X 交叉）；
  ② 第一手 60 沟在 Ø30 周长上间距 1.571、沟口宽 1.2，**已挖掉约 76% 表面**，第二手单沟只去 ~25%（2.307）是几何必然，不是阵列失效；
  ③ **倒角排在滚花之前**：光坯 6 面时 `feat_pick` 射线选边一次命中 1 条，滚花后 1 749 面就选不动；
  ④ 千面件不要用 `inspect` 逐步校验，用每刀 `removed_mm3` 求和验账（本件 −650.9 对体积账闭合 0.03%）。
  ∎ 教程那种「直线路径 + `twist` 30°」**能做**（2026-12-16 更正）：路径草图要画在**右视基准面**（过主轴的竖线），
    见本节末尾「扭转三件事」。之前判"做不出来"是因为路径草图建在了前视基准面（偏轴切线）。
- **长 op 的 `/op` 回包是"受理包"，不是结果**：`inspect` 在千面件上 25 s 以上会直接回
  `{"ok":true,"pending":true,"jobId":"…","data":null}`。必须 `GET /job?jobId=…&wait=N` 取
  `data.result`。**受理包本身也带 `ok:true`**，所以任何封装都要**先判 `pending`、再判 `ok`**
  —— `tools/swj.py` 2026-12-16 前就是顺序写反，长 op 读数恒为空，被误记成"`inspect` 回空包 / 体积 0"。
  手工 curl 同理：见到 `pending:true` 就转 `/job`，别把空 `data` 当"模型崩了"。
- **`inspect` 的拓扑自检（`diag`，2026-12-16 R1 优化）**：之前每次 `inspect` 都逐面走 COM 算
  `geometry_diag`，一次 20 s–130 s，千面件能把桥拖到 CHILD_DEAD。现在：
  - `diag:"auto"`（默认）：面数 ≤150 才跑；超过上限直接回 `geometry_diag:{ok:false,skipped:true,face_count,reason,hint:"diag=true"}`，**不是失败**，其余字段照常返回。
  - `diag:"on"` 强制跑（复杂件几十秒到几分钟，期间 stderr 每 ~2 秒刷 `inspect diag: 面 i/N`，桥把它计为进展信号）；`diag:"off"` 跳过。
  - 结果按「标题+路径+落盘 mtime/size+特征树+体积」签名缓存在子进程内（最多 12 条），同件二调直接命中，回包带 `cached:true`。实测百岁山瓶v2（223 面）：不跑 5–20 s（快照本身），强制 139.5 s，二调命中缓存 5.1 s。
  - JS 工具 `sw_forge_mass_properties` 的 `diag` 取 `auto|on|off`，超时已放宽到 300 s。
  - **`diag` 判"要不要跑"不再取面数组（2026-12-16 R2）**：原来为了数面先 `body.GetFaces`，
    而这**正是最贵的一步**——滚花螺母_v4（1749 面）实测 `GetFaces` 29–45 s，`GetFaceCount` 只 15.5 ms、
    `GetEdgeCount` 2.8 ms，边/顶点数组同理（4688 边/2940 顶点）。也就是说"决定跳过"这件事本身
    就把最贵的代价付了；流水里 `inspect` 90 次 >10 s 共 4498 s（占 86%）几乎全在这。
    现在：计数用 `GetFaceCount/GetEdgeCount/GetVertexCount`，**只有真要跑时才取面数组**。
    实测同一件：轻化冷开 → `inspect` 3.0 s（快照 54 ms / 特征树 2169 ms / diag 97 ms，其中数面 10 ms），
    改前同件 169 s。
  - **回包新增 `timing`**（`snapshotMs/featuresMs/diagMs`）与 `geometry_diag.timings`
    （`countMs/facesMs/scanMs`）：慢的时候先看这三段，别靠猜。62 面小件实测
    `countMs 14 / facesMs 2545 / scanMs 9865`（桥进程内），逐面约 160 ms —— 所以 >150 面才跳过这条线是合理的。
  - **特征树本身也要钱**：`features`（默认 true）在轻化件上 30 个特征约 2.2 s（≈72 ms/特征，逐个走 COM）。
    只想要体积/包围盒/面数时传 `features:false`，可省掉这段（`inspect {"features":false}`）。

## 扭转三件事 + 镜像预检 + 装饰螺纹线 + 阵列诊断 + 扫掠选择 mark（0.2.1/0.2.2，2026-12-16 滚花螺母实机）

- **`feat_sweep_cut` 的草图选择 mark（0.2.2 修）**：SW 认「轮廓 **mark=1**、路径 **mark=4**」这组分槽
  （引导线改 mark=8）。旧版两者都 mark=0 靠几何自动归类——路径正好穿过轮廓尖点时能成（v8 前视面路径），
  路径在**右视面/不过轮廓**时 `InsertCutSwept5` 静默失败（不建特征，`GetLastFeatureAdded` 停在草图上）。
  0.2.2 起先按 (1,4) 选，没成再退回 (0,0) 兜底（保螺旋线+圆形轮廓老链路）；回包多 `selectionMarks`。
  排查口径：直接在 COM 里枚举 9 组 (profile mark, path mark)，只有 (1,4) 返回特征对象。

- **「直线路径 + twist 30°」能做，之前做不出来不是 SW 忽略 twist，而是路径草图放错基准面**：
  - 路径草图必须**过主轴**：右视基准面上从 (0,0,0) 到 (0,17,0) 的竖线（模型 Y 轴）；
    画在前视基准面上的线是 x≈14.3 的**偏轴切线**，绕它扭转只是径向平移 → 切出来是直槽（体积不变，看着像 twist 无效）。
  - 实测：用户把 草图3 改到右视基准面后，同一个 `feat_sweep_cut(twist=8, twist_angle_deg=30)` 特征立刻出真螺旋菱形滚花（V=9665.950）。
  - 判据：扭转前先看路径草图两端的模型坐标是否落在主轴线上；偏轴就重画到右视面。
  - 等效备选仍是「螺旋线路径（P=180, rev=1/12）+ 普通扫掠切除」。
- **`feat_mirror`（特征镜像档）2026-12-16 起带预检**：
  - `about` 除别名/基准面名外，还收实体平面 `{"face_point_mm":[x,y,z]}`（mm，面上一点）。
  - 基准面**不过质心** → 抛 `SUSPECT_PLANE` 并列过质心的候选（默认容差 `max(0.05mm, 外廓×1%)`；
    确要绕偏置面镜像传 `force:true`；`centroid_tol_mm` 可调）。滚花螺母：上视基准面离质心 8.38 mm 被拦，
    过质心的是 前视基准面 / 右视基准面（教程口径 `about:"right"`）。
  - 体积没变（空壳）→ 自动回滚新建的「镜向N」并抛 `MIRROR_EMPTY`（外层 `ok:false`，不再外层 ok、data.ok=false 双口径）。
  - 正常回包：`volumeBeforeMm3 / volumeAfterMm3 / volumeDeltaMm3 / newMirrors / feature`。
    实测（Ø20 圆柱 + r1.5 偏心通孔，绕右视镜像）：ΔV = −141.372（= 孔体积），镜向1 成功。
- **`feat_pattern`（circular）**：回包新增 `volumeBeforeMm3/AfterMm3/DeltaMm3`；`FeatureCircularPattern4` 返回空时
  抛 `PATTERN_FAILED` 并带人话诊断（外接圆 Ø / 周长 / 每份弧长 + "口宽 > 周长/count 会自相交" 的实测：
  Ø30 排 60 份，口宽 1.30 能成、2.26 返回空，45/55 可成）。体积没变时回包带 `warning`。
- **圆周阵列会自动重试**（2026-12-16，按流水失败率改）：同参"这轮空、下轮成"是**选择集残留**，不是几何问题
  （流水里 01:04 空 / 01:09 成，两次 args 一模一样）。现在每次都从干净选择集重选母特征+轴再调，失败重试
  `attempts` 次（默认 3，夹 1..5），回包 `patternAttempts` 记每次耗时：
  `[{attempt:1,ms:814,ok:false},{attempt:2,ms:2530,ok:true}]`。**判读**：第 2/3 次才成 → 上一步留了脏选择集（查前一个 op）；
  每次 3 s 以上才空 → 真几何自相交（减 count / 缩窄截面）。三次全空时错误信息按"合计耗时 < 6 s 还是 > 6 s"给两条不同建议。
  **母特征只能被阵列用一次**：同一母特征已有「阵列(圆周)N」还再阵，会三次全空、每次仅 120–180 ms（实测 Ø30 圆柱）——
  这是状态问题不是几何，先 `inspect` 看特征树。反过来，"宽 2.6 的槽在 Ø30 上排 60 份"本机**能**成（SW 容忍重叠），
  所以"宽度 > 周长/count 必空"只对 V 沟这类截面成立，别一律套。
- **新 op `cosmetic_thread`（装饰螺纹线 / 牙线标注）**：
  `{"op":"cosmetic_thread","edge_point_mm":[6.1,20,0],"size":"M12x1.75"}`（`edge_point_mm` 是圆边上一点，mm）。
  参数：`standard`（GB 默认/ISO/ANSI Metric/… 或枚举，GB=13）、`standard_type`（"机械螺纹"）、`size`、`diameter_mm`
  （缺省从 size 解析：M12x1.75→12）、`end_type`（through 默认/blind/…）、`depth_mm`、`note`。
  走 `InsertCosmeticThread3(13,"机械螺纹","M12x1.75",0.012,2,0.0,"M12x1.75")`：先选圆边（Callout 必须空 VT_DISPATCH）。
  它是注解：挂「注解」文件夹下，顶层 FirstFeature 链看不到，用 `FeatureByName("装饰螺纹线N")`；
  `GetDefinition()` 回读不了参数；体积/表面积不变；判成功只看 Feature 名 + `GetTypeName2=="CosmeticThread"` + 截图。
  回包：`name / featureType / standard / diameterMm / endType / note`。
- **负例/护栏**：`about` 选错面、特征与面平行/重合、重复镜像 → 都落 `MIRROR_EMPTY`（或 `SUSPECT_PLANE`），不会静默 ok。

## 加试侧壁孔实机补坑（2026-12-16，仪表盒底壳 sketch_face+cut 验收）

- **`save`/另存必须显式 `doc`，别信全局 ActiveDoc**：SW 单实例的活动文档可能被 GUI 当前件抢走。
  实测另存副本时 ActiveDoc 是用户开着的「零件2」，不带 `doc` 的 `save path=副本` 把**零件2** 存成了副本（源件没存到）。
  绕法：`save`/`close` 一律带 `doc:"源件.SLDPRT"`；另存前先 `documents` 认领、回读标题一致。与 §高频坑「批量先认领文档」同源。
- **另存副本被 SW 占句柄时重存 `SAVE_FAILED`**：副本一旦在 SW 里开着，同路径再 `save` 报占用。
  先 `close doc=副本 save:false force:true` 释放句柄，再对源件 `save path=副本`。（与 §另存占用 同坑，补"先 close 副本"这一手。）
- **`build` 的步骤键是 `op` 不是 `step`**：`{"steps":[{"op":"cut",...}]}`；写 `step` 会被拒 `build.steps[0].op='' 不支持`。
- **面上草图（sketch_face）法向朝外，`cut4` 单向只朝外切、吃不到内侧壁**：在 +X 外表面画圆做侧壁孔，
  单向 `cut depth=2.5` 朝 +X（ outward）切不到料（体积不变）。**必须 `end:"through_all_both"` 双向贯穿**才切得到两侧壁。
  实测 ΔV=−251.328=2×π×4²×2.5（两 Ø8 孔各穿 2.5 壁）逐位吻合。判据：面上草图做穿壁孔一律 through_all_both。
- **并发调试会拖慢重操作（SW 单 STA 争用）**：另有窗口/COM 客户端同时在调 SW 时，冷开件、删特征重建、贯穿切除
  会明显变慢甚至排队（本轮 open 76.6s、删特征 >120s）。不是桥故障；跑重操作时尽量别并发多个 COM 客户端，
  慢先查 `health.op.progress_stalled` 与是否有别的会话在占 SW。

## 剖面视图 section（2026-12-15 实机验收）

对应 SW「视图 > 显示 > 剖面视图」面板，字段一一对得上：

| 面板 | 参数 | 实测 |
|---|---|---|
| 剖面方法：平面 / 分区 | `zonal`（默认 false=平面） | ✅ 透传 |
| 剖面选项：显示剖面盖 | `cap`（默认 true） | ✅ 盖是灰黑实心面 |
| 保留顶盖颜色 / 仅限图形的剖面 | `keep_cap_color` / `graphics_only` | ✅ 透传 |
| 剖面 1：基准面/面 | `on:"front|top|right|基准面N"` 或 `face_point_mm:[x,y,z]` | ✅ 两条都通 |
| 剖面 1：偏移 | `offset_mm`（内部转米） | ✅ |
| 剖面 1：旋转 X / Y | `rot_x_deg` / `rot_y_deg`（内部转弧度） | ✅ 30° 斜切实拍可见 |
| 剖面 1：反向 | `reverse` | ✅ 见下面方向语义 |
| 剖面 1：颜色 | `cap_color:"#RRGGBB"` 或 `[r,g,b]` | ⚠️ 透传，实际盖色未逐值核 |
| 剖面 2 / 3 | `second` / `third`（字段同上） | ⚠️ 只透传参数，未做多面实拍 |

- **它是显示状态，不是特征**：`inspect` 的体积/表面积/包围盒**一个都不变**
  （弹垫 v12 剖完仍报 1455.4 mm³ / 1290 mm² / 27.3×27.2×8.2）。
  判"切没切对"只有一条证据：出图。`view` / `capture` 的 SaveBMP **会带剖切**。
- **方向语义**：`reverse=false`（默认）切掉**基准面法向所指那一侧**。
  拿上视基准面剖 y∈[0,60] 的件，默认会把整件切光（图上一片空白，只剩原点）——
  这不是失败，是切的方向反了，加 `reverse:true`。
- **`on` 走基准面，`face_point_mm` 走实体平面**：后者按"点是否落在平面面上"离线判
  （面 Identity 4001 + `|n·(P-P0)|<=0.05mm` + 面包围盒），**与当前视角无关**。
  别用 `SelectByID2("", "FACE", x,y,z)` 选面色：那玩意按**屏幕投影**选，
  同一个点换个视角就选到别的面（实测点在上顶面，前视下选回来的是圆柱侧面）。
- **点选到曲面会明确报错**：`NOT_PLANAR`，提示换点或换 `on`。
- **会把这个文档标脏**：剖完 `dirty=true`，关件会问要不要保存。纯看图不想留痕，
  看完 `{"op":"section","args":{"remove":true}}` 再关（`removed=false` 表示本来就
  没有剖面，不是失败）。
- **别调 `ISectionViewData.GetFirstPlaneParameters()`**：本机调一次 SW 直接崩
  （RPC 失败、进程消失）。要读数就截图。
- **API 入口**：`doc.ModelViewManager` 返回的对象**没有类型信息**，按名字查成员
  一律「找不到成员」，只能按 dispid 调：23=`CreateSectionViewData`、
  21=`CreateSectionView`、22=`RemoveSectionView`。`ISectionViewData` 的属性也全按
  dispid 读写（见 `sw_com.py` 的 `_SECTION_DISPID`）。

## 钣金（2026-12-17）

- 旧 `IModelDoc2::InsertSheetMetalBaseFlange` 9 参可用且返回 Void；`IFeatureManager.InsertSheetMetalBaseFlange2` 的 PCBA 对象参数在 late binding 传 None 报「类型不匹配」。
- 基体法兰创建后特征树自动带 `SheetMetal` + `SMBaseFlange` + `FlatPattern`；`InsertSheetMetalHem` 前用 `SelectByID2("", "EDGE", x, y, z, False, 0, empty_dispatch(), 0)` 取边中点选边最稳。
- `GetPartBox(False)` 本机返回 mm（`sw_com.part_box_mm` 即按此）；`GetBodies2` 第一参必须是 0。
- 展平/折回：`SetBendState(2)` / `SetBendState(3)` 返回 0 成功，`GetBendState()` 2=展平、1/3=折叠态；GetPartBox 不随 bendState 变。

## 压缩/解除压缩 feat_suppress / feat_unsuppress（2026-12-21 实机验收）

- **API 语义（SW2024 SP0.1，pywin32 实测）**：
  - `Feature.IsSuppressed` 是 bool 属性，加括号调用会 `TypeError`。
  - `Feature.IsSuppressed2(2, None)` 返回 `tuple[bool]`，顺序与 `doc.GetConfigurationNames` 一致；`IsSuppressed2(1, ...)` 只反映活动配置，不按传入名字筛选。
  - `Feature.SetSuppression2(state, config_opt, config_names)`：`state=0` 压缩 / `1` 解除压缩；`config_opt=1` 仅活动配置（`Config_names` 忽略，None 可）、`2` 全部配置（忽略 names）、`3` 指定配置。`config_opt=3` 时 `Config_names` 必须是 `VARIANT(pythoncom.VT_ARRAY|pythoncom.VT_BSTR, [names])`；传普通 Python list/tuple 或 `VT_VARIANT` 数组会返回 True 但静默无效。
- **系统节点拒绝**：文件夹/原点不在 `sw_com.tree_items` 中，op 用 `sw_com.list_features` 建全量索引，命中 `TREE_SKIP_TYPES` / `TypeName2` 以 `Folder` 结尾 / `OriginProfileFeature` / `Origin` / 名"原点"时直接 `BAD_REQUEST`（实测 `实体(SolidBodyFolder)`、`原点(OriginProfileFeature)` 均被拒）。
- **回读与回滚**：写入后按配置回读 `IsSuppressed2(2, None)`，`before/after` 对不上才计入 `changed`；全部修改失败时按配置恢复 `before` 并回 `rolledBack`。
- **失败回滚实机验证（Q10，2026-12-22）**：临时件 `测试_测试_Q10_Suppress_Rollback_01_01`（80×60×10 方块 + Ø10 通孔，V=47214.6018 mm³、特征 22 / 实体 1），`feat_suppress {names:["切除-拉伸1","前视基准面"],scope:"current"}` → `data.ok=false`、`failed=[{name:"前视基准面",error:"回读状态未达到目标…"}]`、`rolledBack=["切除-拉伸1"]`、`rollbackFailed=[]`；回滚后 `inspect`：V=47214.6018（Δ0）、featureCount 22、solidCount 1、`suppressedCount=0`，`切除-拉伸1`/`前视基准面` 均 `suppressed=false`。注意顶层桥回包 `ok=true` 仅代表受理，操作失败看 `data.ok=false` 与 `failed[]`；`RefPlane` 节点未被系统节点过滤提前拒绝，可用来触发读写回读失败分支。
- **实机验收（临时件 `零件124`，配置 `["SuppCfg", "默认"]`，活动配置 `SuppCfg`，体积 22000 mm³）**：压缩 `凸台-拉伸3` 后 19200（Δ−2800），`inspect` 得 `suppressedCount:1`、目标 `suppressed:true`；解除恢复 22000 / `suppressedCount:0`。`scope:"all"` 两配置同时 true；`scope:"默认"` 只解除"默认"（活动配置仍 true，体积不变）；`scope:["默认"]` 数组指定可用。`dry_run` 只报 `wouldChange`；已处于目标状态记 `already`；混合不存在名字时合法项处理并列出 `missing`；不带 `doc` → `DOC_REQUIRED`。

## 统一特征编辑 feat_edit（2026-12-21 实机验收）

- **入口唯一**：新建仍是 `sw_feat_<type>`，编辑统一走 `sw_feat_edit_feature` / `sw_feat op=edit` / 桥 `feat_edit`；内部 `_EDIT_STRATEGIES` 按 `GetTypeName2` 分发，不按类型复制独立编辑工具。新增特征工具的完成标准：新建 + 编辑策略登记 + 实机验证 + 文档/契约同步。
- **已接入标量字段**：圆角 `radius`、倒角 `width`、拉伸/切除 `depth`、抽壳 `thickness`（均 mm，D1；也接受 `*_mm` 别名）；旋转 `angle` / `angle_deg`（度，D1，范围 (0,360]）；拔模角度；圆顶高度；线性/圆周阵列份数与间距/总角度；螺旋线/涡状线高度/螺距/圈数（F8，走 HelixFeatureData，仅 scope=current）；普通特征支持 `scope=current/all/配置名`、`dry_run`。
- **写入链**：`feat.Parameter("D1")`（退回 `doc.Parameter("D1@特征名")`）→ `IDimension.SetSystemValue3` → `EditRebuild3` → 回读容差比对 + `GetWhatsWrongCount` + 体积/bbox 前后对比；失败恢复旧值并重建。回读/回滚按目标配置走 `GetSystemValue2(配置名)`（**不能只读活动配置的 `SystemValue`**：活动=默认时写 `scope=V` 会读回默认旧值并误回滚，Q9 实测）；`scope=all` 在本机 SW2024 SP0.1 用 `SET_ALL_CONFIGS=2` 写后非活动配置读回 0，现改为逐配置按 `SET_SPECIFIC_CONFIG=3` 写；回滚同样逐配置恢复各自旧值。只写非活动配置时不做活动配置体积对比（`geometryChanged:null`）。回包带 `geometryChanged`（体积或 bbox 是否真变）；未变时带 `warning`（尺寸已改且回读一致，但可能该尺寸不是当前端条件/方向的控制尺寸），JS 输出也带告警，避免把“尺寸数值变了”误报成“几何变了”。
- **坑**：`doc.Extension.GetWhatsWrongCount` 在本机 pywin32 下按属性暴露，直接加括号会被 except 吞成 None；必须 `sw_com._value(doc.Extension, "GetWhatsWrongCount")` 才能拿到重建错误数（0→1 可检出抽壳厚度 500 的坏值并回滚）。`Feature.GetErrorCode2(False)` 的 byref 参数只做 best-effort，失败不影响主校验链。
- **切除深度方向**：单向切除（`build` cut `one_way:true`）D1=深度，5→8 体积 28407.301→28171.681；双向盲切（默认 `one_way:false`）草图在外侧面上时 D1 朝外、改了不影响实体，回包 `geometryChanged:false` + `warning`。要改有效深度优先用单向切除，或看重建后几何告警。
- **旋转角度（2026-12-21 实机）**：`GetTypeName2` 实测为 `Revolution`（不是 `Revolve`）；`D1@旋转1` 的 `SystemValue` 是弧度，270°→180°→90° 体积 56548.668→37699.112→18849.556、bbox 同步收缩。**坑**：该 D1 的 `IDimension.GetType()` 在本机 SW2024 SP0.1 返回 `1`（`swOrdinateDimension`），不是 `swAngularDimension=3`，角度校验放行 `1/3/None`。
- **螺旋线编辑（F8，2026-12-21 实机）**：`Helix` 的 `GetFirstDisplayDimension` 只有一个 `D7@螺旋线/涡状线N`（起始角类，GetType=1，SystemValue=0），高度/螺距/圈数不是 D 尺寸，不能走 `IDimension.SetSystemValue3`；改走 `feat.GetDefinition()` → `IHelixFeatureData`（`DefinedBy` 0 螺距+圈数 / 1 高度+圈数 / 2 高度+螺距 / 3 涡状线，`Height`/`Pitch` 米，`Revolution` 圈）→ `feat.ModifyDefinition(def, doc, empty_dispatch())`（第三参必须是空 DISPATCH，传 None 报“类型不匹配”），SW 按 `DefinedBy` 重算派生量（2 模式改 Pitch/Height 会改 Revolution；0 模式改 Height 被忽略；3 模式 Height 恒 0）。`feat_edit` 自定义 `helix_data` 分支：单改派生量自动切模式并保留一个既有量（0→2 改高保螺距、1→0 改螺距保圈数、2→0 改圈数保螺距），多字段按所给量定模式，三量同时给必须满足 高=螺距×圈数；涡状线拒 height；仅支持 scope=current。曲线件无体积/质心，`geometryChanged` 除包围盒外还看参数是否变化（保高度改螺距时包围盒不变但曲线真变了）。失败回滚 `_helix_rollback` 用旧 DefinedBy+三量重新 ModifyDefinition 并回读校验（已实机验证 0→2→0 恢复）。
- **异型孔向导编辑（F9，2026-12-21 实机）**：`HoleWzd` 的 `GetDefinition()` 返回 `IWizardHoleFeatureData2`，没有可走 `IDimension.SetSystemValue3` 的建模尺寸（`GetFirstDisplayDimension` 仅 `D2@孔螺蚊线N`，取不到名称/值）。自定义分支 `hole_wizard_data`：`AccessSelections(doc, empty_dispatch())` → 设字段 → `ModifyDefinition(def, doc, empty_dispatch())` → `ReleaseSelectionAccess` → `EditRebuild3`；仅支持 `scope=current`。字段映射：`size` 走 `ChangeStandard(Standard2, FastenerType2, size)`；`diameter` 按 threaded/through 映射 `ThruTapDrillDiameter`/`TapDrillDiameter`/`ThruHoleDiameter`/`HoleDiameter`；`depth` 映射 `TapDrillDepth`/`HoleDepth`（通孔拒绝）；`thread_depth`→`ThreadDepth`；柱沉头 `CounterBoreDiameter`/`CounterBoreDepth`；锥沉头 `CounterSinkDiameter`/`CounterSinkAngle`（用户给度、内部转弧度）。预检：盲孔螺纹 `thread_depth < depth`、柱/锥沉直径大于主孔、盲孔柱沉深小于盲孔深、锥角 `(0,180)`；写后回读比对 + 不变量 + whatsWrong 增量 + 体积非零检查，失败回滚旧 size（再次 `ChangeStandard`）+ 旧 activeProps 并回读。**实机坑**：① `ChangeStandard`/`ModifyDefinition` 可能改特征名（M6 螺纹孔N→M8 螺纹孔M），响应回 `featureAfter` 并在 message 提示；失败回滚后名字也可能变，错误信息附「当前特征名=…」。② 同次写入 `depth=20 / thread_depth=12` 时 SW 把 `ThreadDepth` 截断到 9 mm，二次单写仍只到 10 mm（`ThreadDepth` 受当前/底孔深度内部上限约束），工具按回读校验失败回滚报 `EDIT_FAILED`，不静默接受截断值；验收可用 `depth=20 / thread_depth=8`。③ 在 `ModifyDefinition` 前用同一 definition 对象回读属性可能滞后（旧值），校验必须以重建后 fresh `GetDefinition()` 为准；不要显式设 `ThreadDiameter`（实测会把公称径带偏）。④ 仅改螺纹深度时体积/bbox/质心不变，`geometryChanged:false` + `definitionChanged:true` + warning 属正常。⑤ `ChangeStandard` 后未显式指定的标准派生尺寸会按新规格默认值重算（实机 M6→M8 后底孔 Ø5→6.8），回包 `derivedChanges` 标出。`hole_wizard.js`/`ops_hole_wizard.py` 的 `_fix_tap_definition` 同用 `empty_dispatch()` 作为第二/第三参，不要传 None。
- **放样编辑（F4，2026-12-22 实机）**：本机放样特征 `GetTypeName2()` 实测为 **`Blend`**（不是 `Loft`），此前 `_EDIT_UNSUPPORTED` 只按 `loft` 匹配会落到“类型 Blend 未登记编辑策略”；现 `loft` 项 `contains=("loft","blend")` 且 `rebuild:True`，`feat_edit` 对 `放样1` 返回 `EDIT_NOT_SUPPORTED：特征 放样1（Blend，放样）非标量定义特征，请删除重建：…请删除原特征后按新定义重建`。`GetDefinition()` 返回 `ILoftFeatureData`（76 成员；本机 pywin32 `GetTypeInfo` 报无效索引，改按 API 索引逐属性探测）：`Profiles/GuideCurves/Centerline/PickPoints` 为对象数组（`GetProfileCount()=2`、`GetGuideCurvesCount()=0`），`Merge/Close/AdvancedSmoothing/AutoSelect/MaintainTangency/GuideCurveInfluence/ThinWallType/StartTangencyType/EndTangencyType/StartTangentLength/EndTangentLength/StartConstraintDraftAngle/EndConstraintDraftAngle/...` 为标量字段。实机在圆-圆放样（Ø10@z0→Ø15@z40，V=19896.0477 mm³、bbox 30×30×40）上逐一写入 `AdvancedSmoothing=True`、`Merge=False`、`StartTangentLength=0.05`、`StartConstraintDraftAngle=0.1` 后 `feat.ModifyDefinition(defn, doc, empty_dispatch())` 返回 True、重建成功、fresh `GetDefinition()` 回读一致，但体积/bbox **Δ=0**（无切向/引导引用时这些只是辅助开关）；截面/引导线/中心线为对象数组且切向/拔模/薄壁需配套引用，无独立主控标量。离线 `scripts/regression_loft_edit_f4.py` PASS；实机 `feat_edit` 带额外 `depth=10` 仍先被不支持分支拦截且几何不变；临时件/卡片/探针已清。
- **扫描编辑（F5，2026-12-22 实机）**：本机 `扫描1.GetTypeName2()=Sweep`、`切除-扫描1.GetTypeName2()=SweepCut`，`GetDefinition()` 均返回 `ISweepFeatureData`（API 索引 81 成员）：`CircularProfile`/`CircularProfileDiameter`（米，仅圆形轮廓有值）、`TwistControlType`/`GetTwistAngle`/`SetTwistAngle`（弧度）、`Profile/Path/GuideCurves/FeatureScopeBodies` 为对象引用，`Merge/MergeSmoothFaces/AdvancedSmoothing/MaintainTangency/Start/EndTangencyType/Direction/PathAlignmentType/FeatureScope/...` 为辅助开关。临时件 `测试_扫描编辑_01.SLDPRT`：Ø6 圆截面沿 +X 40mm 扫描成实体（V=1130.9734），中面拉伸 60×60×20 基体合并（V=72282.7433，单实体），再用 `feat_sweep_cut(profile_type=circular, circular_diameter_mm=4, path=草图4)` 切除 Ø4 通槽（去 753.982，V=71528.761）。实机 `ModifyDefinition` 回读：① `切除-扫描1.CircularProfileDiameter 0.004→0.006m` 成功，V=71528.761→70586.283（Δ=-942.478，理论 Ø6 通槽去 π×3²×60=1696.46 对得上），恢复 0.004 后回 V=71528.761；② `TwistControlType=8 + SetTwistAngle(0.5rad)` 在两特征上均 `modifyOk=True`、回读 8/0.5，`TwistControlType=0 + SetTwistAngle(0)` 可清回 0；③ `AdvancedSmoothing=True` 回读一致但 V/bbox Δ=0（辅助开关）。接入统一 `feat_edit` 策略 `sweep`（exact `Sweep`/`SweepCut`，custom `sweep_data`）：`diameter`/`diameter_mm`/`circular_diameter_mm`/`circular_diameter`（仅 `CircularProfile=True`，草图轮廓抛 `EDIT_NOT_SUPPORTED`）、`twist_angle`/`twist_angle_deg`/`twist_deg`/`twist`（度；非 0 自动切 `TwistControlType=8`，0 清回 0），仅 `scope=current`；写后重建/回读/错误码/体积检查，失败 `_sweep_rollback` 回滚。实机：`切除-扫描1` 直径 4→6mm + 扭转 0→45° → V 71528.761→70586.509（Δ=-942.253，`geometryChanged=true`，`definitionChanged=true`）；`扫描1` 扭转 0→30° → V 70586.509→70586.568（Δ=+0.06，bbox X 70→70.00125）；扭转归 0 回读 `TwistControlType=0`（Δ=-0.06）；草图轮廓 `扫描1` 传 `diameter_mm=5` 抛 `EDIT_NOT_SUPPORTED`；`切除-扫描1` 传 `diameter_mm=200` → `ModifyDefinition 返回 False` → `EDIT_FAILED…已恢复旧值=是`，回读仍为 Ø6/45°/type 8。离线 `scripts/regression_sweep_edit_f5.py` PASS（match/plan/dry_run/scope/未知字段）；`regression_loft_edit_f4.py` 与 `regression_feature_edit_unsupported.py` 改用 Flex 作非 rebuild 对照并 PASS；`/reload` 后 golden 六链 PASS；`contract.py --check` OK（96 工具 / 113 op / 3 MCP / 17 op-only）、`check-syntax.mjs` 119/119；临时件/开工卡/探针已清。
- **弯曲编辑（F7，2026-12-22 实机）**：本机 `弯曲3.GetTypeName2()=Bending`（此前 `_EDIT_UNSUPPORTED` 的 flex 项只匹配 `flex`，`Bending` 会落到“类型未登记”，现 `contains=("flex","bending")` 且 `rebuild:True`）。临时件 `测试_弯曲编辑_01.SLDPRT`：80×5×1000 直条（V=400000，bbox 80×5×1000）；`feat_flex(type=bend, angle_deg=90)` 建出 `弯曲1` 但 V=0 坏壳（`hard_edges=True`，warning）；换 `bend_axis=[0,-1,0]` 仍 V=0；删后用 `angle_deg=30, bend_axis=[1,0,0], twist_axis=[0,0,1], hard_edges=False` 得 `弯曲3`，V=400008.4412，bbox 80×91.6571×989.91（健康）。实机探测 `弯曲3`：`IFeature.GetDefinition` 取到 None（非可调用），`GetSpecificFeature2`/`GetChildren`/`GetFirstSubFeature` 均为 None，`GetFirstDisplayDimension` 报“找不到成员”，`GetDisplayDimension(0/1)` 为 None；`docs/api-index.json` 无 `IFlexFeatureData`，只有 `IFeatureManager.InsertFlexFeature`。`doc.Parameter("D1@弯曲3")`/`"D2@弯曲3"` 存在（GetType=0、SystemValue=0、ReadOnly=0、DrivenState=2、IsReference=False）；分别 `SetSystemValue3(0.5, 1, None)` 返回 0 且回读 0.5，但 `EditRebuild3` 后 bbox 仍为 80×91.6571×989.91（几何不变）；写回 0.0 返回 2 且值仍停 0.5——D1/D2 不驱动几何，不能作为标量编辑入口。结论：Bending 无定义对象/专用数据对象，变形类型/角度/轴/三重轴原点/修剪距离/粗硬边线均无法编辑；`feat_edit` 走 `EDIT_NOT_SUPPORTED：特征 弯曲3（Bending，弯曲）非标量定义特征，请删除重建：…请删除原特征后用 feat_flex 按新定义重建`（带额外 `angle_deg=30`/`depth=10` 仍先被拦且不写几何）。离线新增 `scripts/regression_flex_edit_f7.py` PASS（Bending/Flex/BendingFeature 匹配与 rebuild 指引 + feat_edit 分支）；F4 与 F10–F12 回归的非 rebuild 对照从 Flex 改为 Thread（螺纹）后 PASS，F5 回归 PASS。
- **非标量特征编辑可行性探针（P0，2026-12-23 实机）**：复测镜像/分割线/投影曲线，`GetDefinition()` 标量字段（镜像 `GeometryPattern`/`FeatureScope`/`PropagateVisualProperty`、分割线 `SingleDirection`/`ReverseDirection`、投影曲线 `Bidirectional`/`Reverse`）虽可部分 `ModifyDefinition` 回读成功，但体积/bbox/面数/特征树均不变或 `ModifyDefinition` 返回 False；放样 `Blend` 复核 `AdvancedSmoothing`/`Merge`/`StartTangentLength`/`StartConstraintDraftAngle` 回读成功但几何 Δ=0，`Close=True` 直接失败；弯曲 `Bending` 仍 `GetDefinition()=None`，维持删除重建指引。**新发现两条真正驱动物理的标量入口**：① 钣金基体法兰本机类型 `SMBaseFlange`，`GetDefinition()` 返回 `IBaseFlangeFeatureData`，须对**基体法兰特征**（不是外层 `SheetMetal` 文件夹特征，后者改 Thickness 几何不变）先 `defn.AccessSelections(doc, feat)`，改 `Thickness 0.002→0.003m` 后 `feat.ModifyDefinition(defn, doc, empty_dispatch())` 返回 True、体积 12000→18000 mm³、bbox Z 2→3 mm，恢复 0.002 回 12000/2 mm；② 旋转曲面本机类型 `RevolvRefSurf`，`GetDefinition()` 返回 `ISurfRevolveFeatureData`，`AccessSelections` 后 `SetRevolutionAngle(True, rad)`（300°→180°）再 `ModifyDefinition` 返回 True、曲面体包围盒顶面 0.02→0.0 m，恢复 300° 后复原；`ReverseDirection`/`Type` 也可读写。其它曲面/钣金特征尚未逐个探针。
- **基体法兰厚度 / 旋转曲面角度接入（2026-12-23 实机验收）**：新增策略 `base_flange`（exact `SMBaseFlange`，字段 `thickness`/`thickness_mm`，mm，positive，custom `base_flange_data`）与 `surface_revolve`（exact `RevolvRefSurf`，字段 `angle`/`angle_deg`，度，positive，max 360，custom `surface_revolve_data`）；`_edit_match_strategy` 改为先遍历全部 exact 再匹配 contains，避免 `RevolvRefSurf` 被 `revolve` 的 `contains=("revolv",)` 抢走。通用链 `_feat_edit_single_def` 仅支持 `scope=current`，支持 `dry_run`；写前读旧定义→`AccessSelections(doc, feat)`→改字段→`ModifyDefinition(def, doc, empty_dispatch())`→`ReleaseSelectionAccess`→`EditRebuild3`→fresh `GetDefinition` 回读→whatsWrong/特征错误码检查→失败按原定义回滚并回读确认；响应含 `definitionBefore`/`definitionAfter`/`definitionChanged`/`geometryChanged`，曲面另附 `geometrySignatureBefore/After`。实机 `测试_钣金编辑验证_01.SLDPRT`（100×60 草图→`sheet_metal base_flange thickness_mm=2`，V=12000、bbox 100×60×2）：`feat_edit 基体-法兰1 thickness_mm=3` → `strategy=base_flange`、V 12000→18000、bbox Z 2→3、`definitionAfter.thicknessMm=3`、`geometryChanged=true`；`thickness=2.5` → V=15000、bbox Z=2.5；对 `钣金6`（`SheetMetal`）传 `thickness_mm=4` 返回 `EDIT_NOT_SUPPORTED`（仅基体法兰厚度已接入；其他钣金特征未接入）。实机 `测试_曲面编辑验证_01.SLDPRT`（40×40×10 方块 V=16000 + 前视草图矩形/中心线 `surf_revolve angle=300` → `曲面-旋转1`）：`feat_edit 曲面-旋转1 angle_deg=180` → `featureType=RevolvRefSurf`、`strategy=surface_revolve`、`definitionBefore.angleDeg=300`→`definitionAfter.angleDeg=180`、体积不变但 `geometryChanged=true`（曲面签名 area 6283.1853→3769.9112、box 顶面 z 20→0 mm）；`angle=300` 恢复签名 6283.1853、bbox 回 40×40×40。离线 `scripts/regression_sheetmetal_surface_edit.py` PASS（策略匹配/拒绝/scope/未知字段/dry_run/成功与回滚）。测试件/卡片已清，`/reload` 后 golden 六链 PASS。
- **未接入**：螺纹/镜像/分割线/投影曲线/其他曲面或其他钣金特征/草图在 `_EDIT_UNSUPPORTED` 登记原因，返回 `EDIT_NOT_SUPPORTED`；放样（`Blend`，F4）、弯曲（`Bending`，F7）与镜像/分割线/投影曲线（F10–F12）走 `rebuild:True` 的“非标量定义特征，删除原特征后按新定义重建”指引；原始尺寸可走 `sw_param_set`。（异型孔、螺旋线、拔模、圆顶、线性/圆周阵列、扫描/扫描切除、钣金基体法兰厚度、旋转曲面角度已接入，见上方 `feat_edit` 说明。）
- **阵列参数（Q4，2026-12-21 收口）**：`feat_pattern` 的 `axis` 生效——线性是方向轴 `x/y/z` 或三分量向量（默认 x），圆周是参考轴名（留空自动建 Z 轴）；`direction_name` 已废弃，仅兼容旧调用保留，不再传给 `FeatureLinearPattern4`。

## 计划预检 + `plan_digest` 两步提交（M2 最小版，2026-12-21 实机验收）

- **落点**：新增 `packages/core/py/plan_gate.py`，在 `forge_server.run_op` 的写操作分支（`doc_guard.is_write(op)`）统一拦截，不逐个改 op。控制字段 `plan` / `plan_digest` 在 `doc_guard` 之后由 `plan_gate.split_args` 剥离，handler/work_card/geom_assert 只看到业务参数。
- **预检（`plan:true`）**：只做 doc_guard 文档解析、`work_card.begin` 预检（缺卡/卡不合规在 `on` 档与提交同口径提前拒）和静态参数校验（`build`：steps 非空、≤60 步、每步是对象且 op 属 sketch/plane/extrude/cut/revolve/loft/sweep，sketch entities 非空，extrude/cut/revolve 必带 sketch；另外要求显式 `doc`）；不调 handler、不保存、不跑 `geom_assert`、成功后跳 `doc_guard.after_op` 与归属簿认领。
- **digest**：sha256，输入 `{v:1, op, args, doc}`，其中 `args` 是去掉控制字段后的规范化 JSON（sort_keys），`doc=binder` 绑定 `ref`（doc 参数）、解析后的 `title`/`path`、盘上文件 `{size, mtime_ns}`（已保存件）与 M3 身份 `identity={processId, configuration, updateStamp}`；未命名件没有 file 字段。对象键序不影响摘要，但数值必须原样提交（`10` 与 `10.0` 会按不同 args 失配），任何值/步骤顺序/doc 变化都会失配。
- **提交（`plan_digest`）**：同一 op、同一 args（去掉 `plan`）加 `plan_digest`，重算比对；不一致抛 `PLAN_DIGEST_MISMATCH` 且不执行、不改模型。`plan` 与 `plan_digest` 同时给 → `BAD_REQUEST`；读 op 带这两个字段 → `BAD_REQUEST`；不带控制字段的老调用完全走原路径。op 自带 `dry_run`（如 `feat_edit`）与 `plan` 互不替代，最小版不混用校验。
- **录制**：`recorder.record_op` 对预检成功（`data.plan=true`）和计划闸门拒绝（失败且 args 带 plan/plan_digest）不展开 `build` 的 step 行；预检 op 摘要记 `plan:true` + `planDigest` 前 16 位；真正带 digest 提交成功仍正常展开 step 行。
- **实机验收（SW2024 SP0.1，临时件 `测试_测试_M2计划预检_01_01`）**：基线 solids=0 / modelingFeatureCount=4 / sketchCount=0 / 文件 41290 B；`plan:true` 返回 64 位 digest 且上述四项与文件 mtime 完全不变；原样提交成功 solids 0→1、modelingFeatureCount 4→5、sketchCount 0→1、文件 size/mtime 不变；预检 depth=20 后改 depth=21 提交被拒 `PLAN_DIGEST_MISMATCH`，体积保持 785.398 mm³；同 digest 按 depth=20 提交成功体积 1570.796 mm³（π·5²·20）；缺开工卡预检提前 `NO_WORK_CARD`；`feat_edit` 经统一闸门 `plan:true` 预检返回 digest、体积保持 1570.796 mm³。测试件与卡片已删；重载后 golden 六链 PASS、`contract.py --check` OK、语法 114/114。
- **边界（最小版）**：JS/MCP 工具层目前只给 `sw_forge_build` / `sw_build` 加 `plan`/`plan_digest`；其他写 op 已由 `run_op` 统一支持，但走 `/op` 或 MCP `sw_op` 传字段，JS 独立工具的 `additionalProperties:false` schema 尚未逐项开放。op 自带 `dry_run` 与 `plan` 的交互未做专门拒绝/组合语义；预检不做完整几何可行性检查（例如草图是否闭合、后续特征名是否已存在等仍由提交阶段 handler 判定）。

## 目标身份绑定（M3，2026-12-21 实机验收）

- **落点**：`packages/core/py/doc_guard.py` 在 K1 的 path+size/mtime 指纹与 `own_user_doc` 之外加第四道闸 `SW_INSTANCE_MISMATCH`，核对三层身份：`processId`（`sw_com.sw_process_id(sw)` = `ISldWorks.GetProcessID`，取 COM 实际连接实例，不是按进程名抓第一个）、`configuration`（`sw_com.doc_config(doc)` = `ConfigurationManager.ActiveConfiguration.Name`）、`updateStamp`（`sw_com.doc_update_stamp(doc)` = `IModelDoc2.GetUpdateStamp`）。新增辅助：`doc_guard.last_identity()`、`doc_guard.split_args()`、`doc_guard.forget()`。
- **绑定时机**：首次写某文档时在当前目标上建立绑定；已保存件按规范路径键写入 `$SW_FORGE_WORK\doc-bindings.json`（`SW_FORGE_DOC_BINDINGS` 可改，格式 `{version:1, docs:{key:{path,title,processId,configuration,updateStamp,at}}}`），未命名件按标题存进程内存。已有 K1 ack 的用户件若还没有身份绑定，会在通过 K1 时补绑，不额外要求确认。
- **写前核对**：`doc_guard.check` 解析 doc 后取当前三层身份，与绑定逐字段比对；任一变化抛 `SW_INSTANCE_MISMATCH`（`run_op` 映射 `blocked:true` / `retryable:false` 并附 `retry_hint`），不执行 handler、不改模型，也不自动改连前台或别的实例。读不到任一字段（PID None / configuration 空 / updateStamp None）抛 `SW_DOCUMENT_STATE_UNAVAILABLE`，不带无法验证的状态继续写。
- **显式重绑**：任何写 op 可加控制字段 `rebind_doc:true`（`doc_guard.split_args` 在写分支剥离，合法值 true/false/1/0/yes/no 等；非法值 `BAD_REQUEST`；不进 handler，也不进 plan args）。只读 op 带 `rebind_doc` 会在校验布尔格式后忽略（如 `export`），不再报 `BAD_REQUEST`；`plan`/`plan_digest` 仍只允许写 op。带它时允许当前身份覆盖绑定；若是用户件且指纹也不符，仍要走 `own_user_doc:true` 确认路径。
- **只读显示 op 的 update_stamp 例外**：`capture`/`view` 改视角/显示态会让 `IModelDoc2.GetUpdateStamp` +2（几何不变）。`doc_guard.begin_read_display/after_read_display` 仅在 op 前绑定仍与当前身份一致时，把绑定里的 `updateStamp` 刷成 op 后的新值；外部改动造成的失配保留。`assembly` 的 `list/status/gear_check` 视为只读，`sketch_cleanup` 默认算写（仅 `dry_run:true` 时只读）。
- **写后刷新**：`doc_guard.after_op` 在成功写后重新读取当前三层身份刷新绑定（包括 `update_stamp`；例如 `param_config activate` 切配置、`param_set`/`build` 改模后不会自己拦自己），并保留 `save` 成功后的用户件盘上指纹确认。失败回滚或外部改动导致 update_stamp 变化时不刷新，下次写前会要求显式 `rebind_doc:true`。
- **清理**：`dev_close` 关闭/删除测试件（含 `stale:true` 批量清）时调用 `doc_guard.forget(path)` 删除对应绑定，避免同名新测试件被旧账误拦；`golden-regression.ps1` 无需额外改账本即可重复跑。
- **status / 计划摘要联动**：`sw_com.get_status()` 的 document 增加 `processId`/`configuration`/`updateStamp`；无文档时 `status` 的 `instance.processId` 仍可见；`plan_gate.doc_binder(..., identity)` 把 `identity` 放进 digest，预检回包新增 `docIdentity`。预检后若目标模型被其它写操作更新，旧 digest 提交在 `plan_gate.verify` 失配报 `PLAN_DIGEST_MISMATCH`（若先撞绑定则报 `SW_INSTANCE_MISMATCH`，同样不执行）。
- **实机验收（SW2024 SP0.1，临时件 `测试_M3身份绑定_01`）**：`status` 回 processId=39504 / configuration=默认 / updateStamp=140；首次 `build` 成功并把绑定 updateStamp 刷到 142，之后 `param_config` 写操作不再误拦；外部 `win32com` `ShowConfiguration2("默认")` 从 Cfg2 切回默认后，下一次写 op 被 `SW_INSTANCE_MISMATCH` 拦截（`configuration 绑定=Cfg2 当前=默认`），加 `rebind_doc:true` 成功并重绑默认；外部直接改 `D1@凸台-拉伸1` 令 update_stamp 142→144 后，下一次写 op 被 `SW_INSTANCE_MISMATCH` 拦截（`update_stamp 绑定=142 当前=144`）；把账本 processId 改为 99999 并 `/reload` 清缓存后，写 op 被 `SW_INSTANCE_MISMATCH` 拦截（`PID 绑定=99999 当前=39504`），`rebind_doc:true` 恢复；`param_config plan:true` 预检 identity=updateStamp 146，桥内 `param_set` 改尺寸到 stamp 148 后提交旧 digest 报 `PLAN_DIGEST_MISMATCH`；读 op 带 `rebind_doc` / 非法值均 `BAD_REQUEST`。测试件与卡片已删；`/reload` 后 golden 六链 PASS、`contract.py --check` OK（96 工具 / 108 op / 3 MCP / 12 只有 op）、语法 114/114。

## COM 批量标志 + 写时暂停刷新（M4，2026-12-21 实机验收）

- **落点**：`packages/core/py/sw_com.py` 新增线程本地 `command_batch(sw, doc=None, pause_graphics=False, op="")`、`begin_op_batch` / `end_op_batch`、`batch_applicable`、`recover_stale_batch`，由 `forge_server.run_op` 在 handler 首次 `sw_com.connect()` 时自动进入（`_finish_connect` → `_maybe_start_pending_batch`），不新增工具/op 或参数。批量默认开启；`SW_FORGE_COM_BATCH=0`（off/false/no）可关，`SW_FORGE_COM_PAUSE_GRAPHICS=0` 可只关写时暂停。
- **批量范围**：排除离线/纯文本、文件生命周期、视口/显示/运动、工程图 op（`dev_gate` / `dev_list` / `file_index` / `file_rename` / `file_folder` / `gb_lookup` / `journal*` / `measure` / `lookup_api` / `library_part` / `dfm_profiles` / `mesh_*` / `ref_*` / `new` / `open` / `close` / `dev_new` / `dev_close` / `save` / `export` / `view` / `capture` / `section` / `ref_geometry` / `motion` / `win_frame` / `drawing*` / `dwg_*` 等，见 `_COM_BATCH_SKIP` 与前缀表）；其余核心 COM 读写 op（`status`、`inspect`、`census`、`param_*`、`build`、`feat_*` 等）进批量。写分支 `begin_op_batch(op, doc=_plan_doc, pause_graphics=True)`，读分支 `begin_op_batch(op, doc=None, pause_graphics=False)`，`finally: end_op_batch()`。
- **标志语义**：批内把 `sw.CommandInProgress = True` 合并宿主刷新；若进入前外部已为 True，则不抢标志、不覆盖（退出也不复位）。写时取 `doc.ActiveView`，仅当 `EnableGraphicsUpdate` 为 True 时置 False；退出恢复 True 并调用 `doc.GraphicsRedraw2()` 重绘；若进入前已是 False（别人暂停的）则不接管、不恢复。正常/异常退出均恢复并回读；恢复失败抛 `SW_COM_RESTORE_FAILED`，进入失败抛 `SW_COM_BATCH_FAILED`（`_NON_RETRYABLE_HINTS` 已列，不重试）。异常发生在 handler 内由 `finally` 恢复；若桥超时硬杀子进程来不及 `finally`，由下一进程恢复。
- **超时 marker**：进入批量前把 `{version, childPid, swPid, op, started}` 以临时文件+`os.replace` 原子写入 `$SW_FORGE_WORK\logs\com-batch-active.json`（`SW_FORGE_COM_BATCH_FILE` 可覆盖）；正常恢复删除，恢复失败保留。下一次 `connect()` 的 `_finish_connect` 调 `recover_stale_batch`：marker 写入进程 pid 已死才回读并把遗留 `CommandInProgress=True` 复位为 False 后删 marker；写入进程还活着则不碰；同一进程内当前不在批次的 marker 视为陈旧清掉。
- **开发坑**：会话里启动 SW 实例、切换实例、文件生命周期、图形播放等不要全局 `AddToDB` 或批量，仍单独处理（本次按白名单外的排除表处理）。建 `doc` 绑定时别在主进程外造未关闭测试件；A/B 测试用独立 `SW_FORGE_HOME`/`SW_FORGE_WORK`/`SW_FORGE_LOG=0`/`SW_FORGE_CARD_GATE=on` 与独立 `SW_FORGE_DOC_BINDINGS`/`SW_FORGE_DOC_ACKS`/`SW_FORGE_COM_BATCH_FILE`，并把各功能包 `py` 目录加入 `SW_FORGE_OP_PATH`。
- **离线 FakeSW 单测**：基本开关/回读、handler 抛异常恢复、外部已占 True 不抢、恢复失败抛 `SW_COM_RESTORE_FAILED` 且保留 marker、后续 `recover_stale_batch` 清掉、嵌套共享外层标志。
- **实机验收（SW2024 SP0.1 + Python 3.12）**：
  - 重载后 golden 六链 PASS（S1–S6 体积/bbox 与基线一致），golden 后外部读 `CommandInProgress=False`、无 marker。
  - 真实刷新探针：进批前 `view.EnableGraphicsUpdate=True / cmd=False`；批内 `view=False / cmd=True`；退出后 `view=True / cmd=False`，marker 删除。
  - 临时件 `测试_M4批量标志_01.SLDPRT`（80×60×5 底板 + 3×φ16 凸台，实体体积 27015.9289 / 35811.6812 mm³ 两尺寸档），同一 `forge_server.run_op` 交替 `SW_FORGE_COM_BATCH=0/1` 各 6 轮：`param_set`（4 个拉伸深度）关批量 `[2903.33, 2436.63, 2449.52, 2220.69, 2224.23, 2560.53]` ms 中位 2443.07，开 `[1896.62, 1805.87, 1770.67, 1818.78, 2031.75, 1601.36]` 中位 1812.32（1.35×）；`inspect{features:true}` 关 `[4716.43, 4816.98, 4706.85, 4013.82, 4598.8, 4260.51]` 中位 4652.83，开 `[739.31, 531.3, 589.86, 512.2, 502.22, 442.08]` 中位 521.75（8.92×）。每轮结束 `CommandInProgress=False`、marker 不存在。
  - 异常：`feat_edit` 不存在特征回 `NOT_FOUND`，结束后 `CommandInProgress=False`、无 marker。
  - 超时：24 组草图+拉伸 `build`（`atomic:false`, `timeout:5.0`）被强杀，返回 `TIMEOUT`（预算 5 秒用尽，子进程已杀）；期间及之后观测 `CommandInProgress=True`、marker 在；下一次 `status` 新子进程 pid 49792 `connect()` 自动恢复，之后 `CommandInProgress=False`、marker 不存在。
  - 清理：`dev_close delete:true` 成功；测试件、卡片、临时 A/B 脚本已删；`dev_list tests=[]`；`doc-bindings.json` 空；最终 SW `CommandInProgress=False`、`ActiveDoc` 空、marker 不存在。
- **显式 timeout 限制**：桥 `swd._resolve_budget` 只接受 `5.0 ≤ timeout ≤ 86400` 的显式值，传 1 秒会被忽略回落到 op 默认预算；测超时须给足步数且用 ≥5 秒预算。

## 参数多配置写入 param_set（Q13，2026-12-22 实机验收）

- **共用 helper**：`sw_com.py` 新增 `doc_configs` / `config_variant` / `read_dim_config_si` / `write_dim_config_si`；`ops_feature.py`（Q9）与 `ops_param.py`（Q13）统一走"按配置名 `SET_SPECIFIC_CONFIG=3` 写 + `GetSystemValue2(配置名)` 读"。本机 SW2024 SP0.1 用 `SET_ALL_CONFIGS=2` 写非活动配置会读回 0；只读活动配置的 `SystemValue` 会把写入误判成失败/成功。
- **param_set 语义**：`scope=current` 对活动配置；`scope=all` 枚举全部配置；`scope=<配置名>` 只写指定配置。写前逐配置读旧值（米），逐配置写入并立即回读；全部写完后 `EditRebuild3` 再逐配置复核一次。任一步写入异常/回读不一致/重建后漂移，整批已写配置按各自旧值恢复、重建并回读确认；回包 `ok=false`、`changed=0`、`rolledBack`、`rollbackFailed[]`、`failure{name,config,error}`，`results[].perConfig` 给 `{config,beforeMm,afterMm,ok,error}`（回滚后附 `restoredMm`/`restoreOk`）。无失败时 `ok=true`，`configsAffected` / `touchesActive` / `activeConfiguration` 同步返回；只写非活动配置时 `touchesActive=false`，`boxBeforeMm`/`boxAfterMm` 为 null，不做活动配置 bbox 对比。
- **JS 输出**：`packages/param/lib/tools/param.js` 的 `sw_param_set` 在多配置时逐条打印配置明细；`data.ok=false` 时打印失败原因与回滚结果，不再只显示"改了 0 个尺寸"。
- **实机验收（SW2024 SP0.1，临时件 `测试_Q13_MultiConfig_01` 40×30×10，三配置 默认/Cfg2/Cfg3）**：旧值 默认=10 / Cfg2=20 / Cfg3=30，`scope=all` 写 15 → perConfig 全 15（非活动配置不再为 0），活动 Cfg3 bbox 40×30×30→40×15×30、体积 18000；加方程式 `"D1@凸台-拉伸1"=25` 后 Cfg3 重建回读 25，触发整批回滚（Cfg2 18→15、默认 18→15、Cfg3 25→25，`rolledBack=true`、`rollbackFailed=[]`）；删方程式后 `scope=all` 写 16，切换 Cfg2/Cfg3/默认 体积均 19200、bbox 40×16×30。Q9 `feat_edit` scope=all 18mm / scope=Cfg2 19mm 回归通过（Cfg2 体积 22800）。离线 stub 单测 5 组（all 成功 / 回读失败回滚 / 写异常回滚 / 指定非活动 / current）PASS；测试件与开工卡已删；golden 六链 PASS、契约 OK（96 工具 / 108 op / 3 MCP / 12 只有 op）、语法 114/114。

## 设计约束保留检查 check_retention（D8，2026-12-22 实机验收）

- **落点**：新增 `packages/core/py/ops_retention.py`，只注册只有 op 的 `check_retention`（不改文档、不重建、不保存；`doc`/`baseline`/`limit` 为仅有的 3 个参数）。`support_levels.py` 登记 stable；`contract.py --sync` 后契约变为 96 工具 / 113 op / 3 MCP / 17 只有 op（core 54 op）。
- **有效引用计数**：遍历 `FirstFeature`→`GetNextFeature`，对未压缩特征读取 `GetParents`（去重 child→parent 边，跳过父/子任一方压缩的边）；加 `ListExternalFileReferences2` 返回的健康外部参考（7 列 byref：ModelPathName/ComponentPathName/Feature/DataType/Status/RefEntity/FeatComp）；加 `Component2.GetMates` 去重后未压缩且无错误的配合。总数 = featureRefs + externalRefs + mates。
- **外部参考断链**：`swExternalReferenceStatus_e`（SW2024）0=Broken、1=Locked、3=InContext、4=OutOfContext、5=Dangling；状态 0/4/5 或路径在盘上不存在即 `brokenRefs`，每条带 `kind:"external_ref"`、`name`（来源 Feature 列，空时为 `(外部引用)`）、`path`、`refEntity`、`status`/`statusName`、`exists`、`reason`。`ListExternalFileReferences(False)` 返回路径列表只作降级兜底（去重后按路径存在性判断）。
- **失效配合**：对装配每个 `Component2.GetMates` 配合读取 `GetErrorCode2(flag)`（`sw_com._feature_error_one`）与 `GetMateEntityCount`/`MateEntity(i)`，检查 `ReferenceComponent` 与 `Reference` 是否为 None；非压缩且错误码≠0 或实体缺失即进 `brokenMates`（含 `severity`、`warning`、`issues`、`entityCount`、`code`）。另用 `Extension.GetWhatsWrong`（3 个 byref：Features/Codes/Warnings）补齐 GetMates 漏掉的 `Mate*` 特征（`MateGroup` 不算配合），并把返回的 `GetErrorCode2`+`GetWhatsWrong`+配合错误按特征名合并为 `errorFeatures`（`codes` 保留多码，`severity` 误差优先）；`GetWhatsWrongCount>0` 但定位不到任何特征时写入 `warnings`。特征错误（非 mate 源）同时进 `brokenRefs`（`kind:"feature_ref"`）。
- **只读边界**：不调用 `EditRebuild3`、不写配置、不保存/关闭文档；`doc` 参数走 `_target_doc` 只切换/定位目标。`GetMates` 读取异常只记 `warnings`，不误伤正常件。
- **baseline**：`beforeCount` 取基线有效总数（支持上次整包 `{data:...}`、`data` 本身、`snapshot`、整数、列表长度），`afterCount` 取本次；`newBrokenMates`/`newBrokenRefs` 为本次相对基线名单新增项；无 baseline 时 before=after、delta=0。`data.ok` 仅在无 brokenMates/brokenRefs/errorFeatures 时为 true（顶层 op 仍 `ok:true` 表示检查已执行）。
- **实机验收（SW2024 SP0.1）**：正常零件 40×40 草图+12 拉伸（`测试_d8_part_01_01`）`ok=true / validTotal=4 / featureRefs=4 / brokenRefs=0 / brokenMates=0`；正常装配（两实例+重合1）`ok=true / validTotal=4 / featureRefs=3 / mates=1`；再加冲突距离50 `距离1` 后传 baseline：`ok=false / before=4 / after=3 / delta=-1 / mates=0 / brokenMates=[重合1(warn), 距离1(error)] / newBrokenMates=[重合1,距离1] / whatsWrong.reportedCount=3`；带外部引用零件 `测试_retention_ext_probe_01` 保存后删除源件再重开：`ok=false / externalRefTotal=1 / externalRefs=0 / brokenRefs=[{name:"测试_retention_probe_01", status:4, statusName:"OutOfContext", exists:false, reason:"外部文件缺失；外部引用状态 OutOfContext"}]`。测试件/卡片已清理；离线回归 `scripts/regression_check_retention.py` PASS；`contract.py --check` OK、`check-syntax.mjs` 118/118、`/reload` 后 golden 六链 PASS。
- **用法**：改参/特征编辑/删特征前后各调一次 `check_retention`，把第一次返回的 `snapshot`（或整个 `data`）作为第二次的 `baseline`；发现 `newBrokenMates`/`newBrokenRefs` 或 `deltaCount` 下降即回滚/重建参考。

## 零件级实体移动/复制 feat_move_body（cad_transform，2026-12-23 实机验收）

- **入口与选择**：`IFeatureManager.InsertMoveCopyBody2` 12 参 `TransX, TransY, TransZ, TransDist, RotPointX, RotPointY, RotPointZ, RotAngleX, RotAngleY, RotAngleZ, BCopy, NumCopies`；平移与旋转中心单位米，角度弧度。调用前先对每个目标实体 `body.Select(append, mark=1)`（`body_indices` 1 起，省略=全部实体）；返回特征 `GetTypeName2()=MoveCopyBody`（中文名 `实体-移动/复制N`）。单特征不能同时平移+旋转，两者同时给直接 `BAD_REQUEST`。
- **旋转参数名的真坑（实机探测）**：类型库参数名 `RotAngleX/Y/Z` 与真实轴不一致——`RotAngleX` 实际绕 **+Z** 右手旋转、`RotAngleY` 绕 **+Y**、`RotAngleZ` 绕 **+X**；合成顺序为 `R = Rx(c)·Ry(b)·Rz(a)`（`a=RotAngleX, b=RotAngleY, c=RotAngleZ`）。已用单轴 90°、X/Y 组合、X/Z 组合与任意轴 `[1,1,0]/√2` 90° 的预测包围盒逐项核对。实现用轴角→Rodrigues 矩阵→`Rx(c)Ry(b)Rz(a)` 分解求 `(a,b,c)`，`sin b=±1` 时按万向锁 `c=0, a=atan2(r10,r11)`。
- **复制语义**：`BCopy=True, NumCopies=N` 保留原件并新增 N 份，每份副本按同一变换的整数倍累积偏移/旋转；回读体数 1→N+1。默认 `pivot_mm` 取所选实体 `GetBodyBox()` 并集（米）中心，再转回 mm。
- **实机数据（临时件 20×5×10 方块 V=1000 mm³）**：平移 `[10,20,30]` → 质心 `(10,2.5,5)→(20,22.5,35)`、V=1000、体数 1→1；绕 Z 90°（缺省 pivot=体心）→ bbox `20×5×10→5×20×10`、体心不变；任意轴 `[1,1,0]` 90° 绕原点 → 质心 `(9.7855339, 2.7144661, -5.3033009)`、bbox `19.5711×19.5711×17.6777`、V=1000，与解析预测一致；`action=copy, copies=2, translate=[30,0,0]` → 体数 1→3、V=3000、bbox `20×5×10→80×5×10`、中心 `(40,2.5,5)`。`MoveCopyBody` 不可 `feat_edit`，返回删除后用 `feat_move_body` 重建的指引；离线回归 `scripts/regression_move_body_cad_transform.py` PASS；契约 98 工具 / 115 op / 3 MCP / 17 只有 op、语法 120/120、golden 六链 PASS。
- **注意**：`GetPartBox(False)` 偶发返回污染 bbox（曾见 170×40×20），判断几何优先用体积/质心与 `Body2.GetBodyBox()` 交叉核对；实机操作只走桥 `/op` 串行，避免另起 `win32com` 进程抢锁。
