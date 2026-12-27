# sw-forge

SolidWorks 工具包（Node 工具 + Python 桥 op）。**系列里的核心包**。

八个包共用一条 Python 通道、一个 SolidWorks 实例：

```
sw-forge            核心：文档 / 建模 / 检查 / 装配 / 材料 / 测量            30 个工具   ← 本包，通道归它管
sw-forge-feature    圆角 / 倒角 / 抽壳 / 拔模 / 阵列 / 孔 / 螺纹    25 个工具
sw-forge-surface    曲面                        8 个工具
sw-forge-mesh       网格与逆向                   12 个工具（+1 封存）
sw-forge-param      参数 / 配置 / 方程式          5 个工具
sw-forge-drawing    工程图 / 明细表 / 国标        18 个工具
sw-forge-sheetmetal 钣金                          1 个工具
sw-forge-analysis   DFM 工艺自检与分析校验        3 个工具
```

**本包必须先装。** 它起 Python 进程、持有唯一的桥；另外七个包只发 op 名进来，不自起进程——
因为"当前选中了什么面、什么边"在 SolidWorks 里是全局状态，多进程互踩会让圆角加到错的边上。

0.1.0 做的是**基础闭环**：从新建一个零件，到画出几何、核对尺寸、落盘、导出、截图。0.1.4 起再加上参数化（改尺寸/方程式联动）、装配、干涉与 BOM。

![status](https://img.shields.io/badge/version-0.2.6--beta.1-blue) ![status](https://img.shields.io/badge/实机验证-SW2024首轮联调-brightgreen)

---

## 核心工具（节选，完整 30 个见仓库 TOOLS.md；另有 15 个开发/日志/文件/运维 op 已下沉 opOnly）

| 工具 | 用途 |
| --- | --- |
| `sw_forge_status` | 桥、SolidWorks、当前文档与**已开文档清单**、SW 占用的内存，开工前必查 |
| `sw_forge_measure_mesh` | **离线 STL 网格测量（D3/P5）**：`kind=angle`（角度/两直线/探针面法向）、`gap`（两实体最近间隙）、`thickness`（射线材质段/最薄壁厚，25 探针投票）、`closest`（点到网格最近点）、`distance`（两点距离/分量差/中点）、`part`（体积/表面积/质心/包围盒/水密/genus/壳体/Euler）、`section`（平面截面闭合环/孔心/孔距/面积/周长，可选 SVG）；不连 SW，SW 文档先导出 STL；SW 质量/体积用 `sw_forge_mass_properties` |
| `sw_forge_library_part` | **本地标准件库（D9）**：99 规格 / 14 族 ISO/DIN 常用件，`op=list/get/import`；`import` 校验 SHA-256 后复制 STEP/STL 到工作目录并返回 `libraryRef`，不连 SW |
| `sw_forge_undo` / `sw_forge_redo` | **撤销/重做（D5）**：必带 `doc`，`steps` 1–50；调 `EditUndo2`/`EditRedo2`，回前后快照与 `changed`（空栈静默时 `changed=false` + warning） |
| `sw_forge_new` | 新建零件（用 SW 默认模板，不覆盖任何文件） |
| `sw_forge_open` | 打开已有文件，默认只读（`readOnly` / `read_only` 都认）；打开即激活 |
| `sw_forge_build` | 草图 + 拉伸 + 切除，一次调用最多 60 步 |
| `sw_forge_mass_properties` | 体积、面积、重心、惯性张量（3×3 kg·mm²，失败给 `inertia_warning`）、包围盒、特征树、异型孔巡检（`holes` 默认 true：孔型/规格/深度/螺纹深度/沉孔/孔位；`holes:false` 跳过） |
| `sw_forge_save` | 原地保存，或给路径另存；只读文档直接回 `READ_ONLY_DOC`，不卡桥 |
| `sw_forge_close` | **先保存再关，回收内存**：只关本桥动过的，`all` / `untitled` / `save` / `force` 控范围 |
| `sw_forge_export` | 单文件导出（STL/STEP/IGES/Parasolid/ACIS/PDF/DXF/DWG/eDrawings/图片/原生副本）、批量/多配置导出、轻量 Pack&Go；只写目标文件 |
| `sw_forge_view` | 四视角看板 PNG：藏实体拍纯背景做轮廓取景，2×2 拼板带体积/包围盒标注 |
| `sw_forge_dimension` | 自动打草图尺寸（AutoDimension2 基准线法），`sketch` 指定草图，失败回落只读核对 |
| `sw_forge_sketch_face` | 在实体面上建草图（2026-12-10 实机验收：顶面 Φ10 通孔 V=30429.204，比值 1.0000） |
| `sw_forge_assembly` | 装配：插零件/子装配、固定浮动、组件账、`mate` 建配合（基准面或**实体面**：圆柱/平面几何谓词）、位姿 `move`/`rotate`/`explode`/`replace`/`remove` |
| `sw_forge_interference_detection` | 干涉检测：重叠组件对与重叠体积 |
| `sw_forge_bill_of_materials` | BOM：`top`/`parts` 展开、过滤压缩/包络/排除件、自定义属性（配置覆盖全局）、CSV 导出（UTF-8 BOM + sha256） |

**一个零件的完整流程是 `new → build → inspect → save → close`。** 不 close 就一直占着内存，
一个零件约 1.6 GB。


---

## 文档预算守卫（"数零件"）

agent 循环里反复调 `new`，SolidWorks 里会堆出一排"零件 1、零件 2……"空壳（实测 9 → 41）；
`open` 装配又连带载入全部子件。守卫拦在 `new` / `open` 派发之前，无条件执行：

- 三个口径：`total`（全部文档数）、`blanks`（未保存且零实体的空壳）、`unsaved`（有实体未保存）
- `blanks ≥ 3` → `DOC_BUDGET_BLANK`；`total ≥ 25` → `DOC_BUDGET_TOTAL`；连续 `new` 成功 ≥2 次
  → `DOC_BUDGET_REPEAT_NEW`（第三档，0.3.0 补——两档拦不住"new+build 交替"模式：
  每轮都 build 出实体，空壳档永不触发，总数又凑不到 25，10 分钟能堆出 12 个文档）。
  `open` / `save` 成功即复位，`sw_forge_new` 的 `maxNewDocs` 可调（默认 2）
- 拒绝时消息里直接给当前实际数、上限和怎么办；`force: true` 单次豁免
- 阈值走环境变量：`SW_FORGE_DOC_BUDGET`（默认 25）、`SW_FORGE_BLANK_BUDGET`（默认 3）
- **触线时先自动回收再判定**：`_reclaim()` 收掉归属簿里认得且未落盘的，收完低于上限就放行。
  只收本桥建的东西——落盘的和用户手开的一律不碰
- 想看清现状用 op `census`（原 JS 工具已下沉 opOnly；只读，不阻断）

---

## 关文档（内存回收）

`sw_forge_close` 是 0.3.0 补的第 10 个工具。没有它之前，`save` 只给文档起了名、不释放内存，
文档只增不减，一个零件约 1.6 GB，堆到 25 个硬顶就只能停工等人关。

**0.3.0 里的 close 是"先保存、再关闭"。** 人的建模思路就是改完存、存了关；不存就关等于把刚做的活丢掉。
三步走，任何一步失败就放弃关闭并报错：

1. `GetSaveFlag()` 判有没有未保存改动
2. 已命名 → `Save2(0)` 原地存；未命名 → `Extension.SaveAs` 存到 `saveAs` / `outDir`（带时间戳）
3. 回读 `GetSaveFlag()` 确认已清，再 `CloseDoc(现读标题)`

存不上就不关——文档留在打开状态，`failed[]` 里写明原因。守卫的自动回收（`_reclaim`）同理：
有实体的先落盘再关，真正的空壳才直接清内存。

三条实现约束，都是实测得出的：

- **只能用 `ISldWorks.CloseDoc(title)`**。`IModelDoc2.Close()` 会打死 SLDWORKS 进程
- **标题必须现读**。`SaveAs` 之后标题会变，拿旧标题调 `CloseDoc` 是静默空操作——
  不报错，也不关，最难查的那种失败
- **`swDoNotPromptSaveDoc` 在本机 SW2024 不存在**。`swUserPreferenceToggle_e`(771) +
  `swUserPreferenceIntegerValue_e`(611) + `swUserPreferenceDoubleValue_e`(217) 逐项扫过，
  全无此项；`swconst.tlb` 里搜 DoNotPrompt / NoPrompt 也只命中三项无关项。
  所以"临时关掉弹框开关"这条路不通，只能自己先把内容存好

安全性靠**归属簿**而不是靠猜：`OWNED` 记录本桥 `new` / `open` / `drawing` / `save` / `build`
弄出来的文档，有路径用 `normcase(abspath)` 做键，无路径用 `untitled:<标题>`，`SaveAs` 后键跟着迁移。
登记方式是"派发前后对比打开的文档集合、谁新出现认领谁"——`drawing` 建完工程图会把焦点切回模型，
只认活动文档就会漏掉工程图（生产流水里 11 次 `NOT_MINE` 全是这种）。
账本**落盘**在 `$SW_FORGE_LOG_DIR\owned-docs.json`（`SW_FORGE_OWNED_FILE` 可改）：桥每个 job 都新起
子进程，内存态一死，自己建的件就变成"不是自己的"，垃圾件再也关不掉。条目带 `last`，14 天没再
出现的读盘时丢掉，条数上限 400。
不带参数时只关"本桥建的 + 未落盘"的；点名关别人的要 `force: true`，否则报 `NOT_MINE`。

单次关闭 292 ~ 356 ms；回读内存要 `sleep 1.5`，SW 有 1~2 秒释放延迟。实测一次回收 235 MB。


---

## 流水账（不用手动开录）

桥上的每一个 op 都自动落一行 JSONL，**录制钉在派发点上，不挂在某个工具上**——agent 忘了开录也照样有账。

```
$SW_FORGE_WORK\logs\run-20261208-162023-32436.jsonl     # SW_FORGE_LOG_DIR / 配置文件 logs 可改
```

- 一行一个 JSON：`t / run / seq / kind(session|op|step|mark) / op / args / ok / ms / code / msg / doc / mem / res`
- **`build` 展开成 1 条 op + N 条 step**：模型"做了几步"按 step 算，step 上带 SW 回读的特征名（`草图1` / `凸台-拉伸1`）
- **被守卫拦下的请求也留痕**：`DOC_BUDGET_REPEAT_NEW` / `SW_BUSY` 同样占一行，"为什么被拦"本身就是复盘材料
- 读回放：op `journal`（`view=timeline` 逐步 / `view=summary` 按段汇总），打标记：op `journal_mark`（原 JS 工具已下沉 opOnly）
- 关掉录制：env `SW_FORGE_LOG=0`；读流水账的两个 op 不记自己，免得"我读了 40 次"


---

## 一次完整建模长什么样

```jsonc
// 1. 先看链路通不通
sw_forge_status()

// 2. 新建零件
sw_forge_new({ "type": "part" })

// 3. 画一块 60×40、厚 8 的板，中间打个 d10 的孔
sw_forge_build({
  "steps": [
    {
      "op": "sketch",
      "on": "top",
      "entities": [
        { "type": "rectangle", "corner": [0, 0, 0], "opposite": [60, 0, 40] }
      ]
    },
    { "op": "extrude", "sketch": "Sketch1", "depth": 8 },

    {
      "op": "sketch",
      "on": "front",
      "entities": [
        { "type": "circle", "center": [30, 20, 0], "diameter": 10 }
      ]
    },
    { "op": "cut", "sketch": "Sketch2", "end": "through_all" }
  ]
})

// 4. 核对：体积该是 60×40×8 − π×5²×8 ≈ 18,571 mm³
sw_forge_mass_properties()

// 5. 落盘、导出、看一眼
sw_forge_save({ "path": "out\\示例板.sldprt" })
sw_forge_export({ "path": "out\\示例板.stl" })
sw_forge_view({})

// 6. 收尾——不 close 就一直占内存，一个零件约 1.6 GB
//    这里已经 save 过了，close 只做关闭；没 save 过的会先自动存再关
sw_forge_close({})
```

每一步都会回读体积和包围盒。**体积对不上就是画错了**，别接着往下做——这是这套工具的主动设计，不是副作用。

---

## 坐标约定

模型空间 `[x, y, z]`，单位 mm，**Y 向上**。

| 基准面 | 方程 | 在它上面画的东西 |
| --- | --- | --- |
| front | z = 0 | 长出来的方向是 ±Z |
| top | y = 0 | 长出来的方向是 ±Y |
| right | x = 0 | 长出来的方向是 ±X |

一块落在 top 面上的板，厚 8，顶面在 y = 8，不是 z = 8。这个约定和 `@dshworks/dsh-solidworks` 一致，两个插件同时装着也不会搞混。

---

## 结构

```
packages/core/
├─ package.json           dsh.bundle.patch → cordis.patch.yml
├─ cordis.patch.yml       注册插件
├─ index.js               Config + GUIDE + apply
├─ CHANGELOG.md           版本记录与决策记录
├─ lib/
│  ├─ bridge-singleton.js 桥的单例（挂 globalThis）+ 收集各包 py 目录
│  ├─ bridge.js           Node ↔ Python 一行 JSON 通道
│  ├─ registry.js         工具注册表（defineTool）
│  └─ tools/
│     ├─ common.js        返回格式、错误口径、三验
│     ├─ status.js        sw_forge_status（含文档面板与内存）
│     ├─ document.js      new / open / save / close
│     ├─ build.js         build
│     ├─ inspect.js       inspect / export / view
│     ├─ props.js / measure.js / geom.js / capture.js
│     ├─ dimension.js / sketch.js / sketch_extra.js
│     ├─ assembly.js / material.js / library.js
│     └─ history.js / audit.js
└─ py/
   ├─ forge_server.py     主循环 + op 自动发现 + 文档预算守卫 + 归属簿 + _reclaim
   ├─ doc_guard.py        写操作文档守卫（doc 必填 / 防重名 / 用户件指纹确认 / M3 PID+配置+update_stamp 身份绑定）
   ├─ plan_gate.py        M2 写 op 计划预检 + plan_digest 两步提交闸门
   ├─ doc_helpers.py      文档类 op 共享辅助（路径/命名/参数校验/回执/保存前关闭）
   ├─ ops_document.py     文档生命周期、检查、保存导出、工程图四视图（11 个 op）
   ├─ ops_props.py        自定义属性与材料（4 个 op）
   ├─ ops_view.py         看图、剖切与截图（3 个 op）
   ├─ ops_sketch_datum.py 尺寸、基准、草图面与参考几何（6 个 op）
   └─ sw_com.py           COM 层（取自 dsh-sw-drawing，已验证；M4 批量标志/写时暂停刷新/超时 marker 恢复）
```

仓库根还有 `docs/`（API 地基）和 `scripts/`（导出脚本），那是全系列共用的，不在本包内。

---

## API 地基

SW 2024 的 COM 面是 **1012 个接口、16,319 个方法**。这个量级不打包成工具，先登记成可查的目录：

```powershell
# 在仓库根跑（重跑即刷新，只读反射，不需要 SW 在运行）
pwsh -File .\scripts\dump-sw-api.ps1
```

| 文件 | 怎么用 |
| --- | --- |
| `docs/api-index.json` | 机器查。写新工具前，先在这里确认方法名和参数顺序 |
| `docs/SW2024-API-MAP.md` | 人查。命名规律、能力分域索引、曲面专节、11 个核心接口的几何方法全签名 |

这份目录替掉的是"猜 API"：`FeatureBossThicken` 要 7 个参数、`InsertSweepSurface` 现在到第 3 代、`IBody` 和 `IBody2` 该用哪个——都在文件里，不用去翻 SW 文档。

顺带一个例子：`swSetValueInConfiguration_e` 里"当前配置"是 **1** 不是 0，这个数是靠这份地基查出来的，不是推出来的。猜错会把整个系列的配置一起改掉。

注意脚本里带中文，得用 **pwsh 7** 跑；`powershell.exe` 5.1 会按 GBK 解码 UTF-8 无 BOM 文件，直接语法报错。

---

## 两个设计决定

**工具注册表，不是 if/elif。**
`dsh-sw-drawing` 的 `call_tool` 从 755 行铺到 1210 行，21 个工具已经难找。这里每个工具自己 `defineTool()`，重名在启动时就炸，不拖到运行时。

**复用 `sw_com.py`，不重写 COM。**
那份代码里有 34 条实机校准：`Save2` 而非 `Save3`、`HoleWizard5` 要选草图点、圆周阵列的 `Spacing` 其实是弧度、`_byref_int` 不传 `VARIANT` 就 `DISP_E_TYPEMISMATCH`。重写等于把这些坑再踩一遍。

---

## 五套插件的分工

| 能力 | dsh-sw-drawing | @dshworks | core | feature | surface | mesh | param |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 草图 / 拉伸 / 切除 | ✅ | ✅ | ✅ | | | | |
| 圆角 / 倒角 / 抽壳 / 阵列 | ✅ | ✅ | ❌ | ✅ | | | |
| 草图尺寸标注 | ❌ | ❌ | ✅ | | | | |
| 曲面 | ❌ | ❌ | | | ✅ | | |
| 网格 / STL 逆向 | ❌ | ❌ | | | | ✅ | |
| 参数 / 配置 / 方程式 | ❌ | ❌ | | | | | ✅ |
| 装配 / 干涉 / BOM | ❌ | ✅ | ✅（无 mate） | | | | |
| GB 图框、三视图 | ✅ | ❌ | ❌ | | | | |
| 关文档回收内存 | ❌ | ✅ | ✅ | | | | |

工具名前缀各不相同（`sw_` / `sw_forge_` / `sw_feat_` / `sw_surf_` / `sw_mesh_` / `sw_param_`），五套可以同时装。

---

## 安装

**本包必须先装**，另外四个功能包依赖它起通道。

```powershell
# 在宿主工程目录里（<本仓库路径> 换成本机克隆路径）
npm install <本仓库路径>\sw-forge\packages\core
```

要曲面/网格/参数时再依次加装 `packages\surface`、`packages\mesh`、`packages\param`。
也可以先跑一次 `pwsh -NoProfile -File scripts\install.ps1` 写好配置/启动器（见根 README）。

装完重启宿主。改 `lib/` 或 `index.js` 要重启宿主；改 `py/` 走 `sw reload` 即可。

---

## 状态

0.1.0 的 JS 侧和 Python 侧都过了一轮冒烟：24 个 JS 文件 `node --check`、6 个 Python 文件 `py_compile`、一行 JSON 往返、
带上功能包的 `py/` 目录时 op 会被自动发现，**12-13 全桥 58 个 op**（core 26：doc 14 + log 2 + dfm 2 + drawing 4 + assembly 4；feature 17：11 + mirror 2 + hole_std 2 + thread 2；surface 6；mesh 4；param 5）。其中 mirror 2 个只有 op、没有 JS 工具；12-11 发布 0.1.5 时是 54 个，12-13 补了 `feat_project_curve` / `feat_split_line`。

0.2.0 的守卫与清点：离线单测 21 项全过（假 SW 对象），真机拒绝路径也验证过——
`new` / `open` 在文档超标时返回结构化错误（`DOC_BUDGET_BLANK` / `DOC_BUDGET_TOTAL`），
不出弹窗、被拒后进程仍响应下一条请求。

0.3.0 补了两块：第三档 `DOC_BUDGET_REPEAT_NEW`（连续新建拦截）+ "改已有模型优先"引导层，
以及**文档生命周期闭环**（`sw_forge_close` + 归属簿 `OWNED` + `_reclaim` 自动回收 +
status/census 文档面板 + 内存口径）。起因见 `CHANGELOG.md` 抬头。

真机验收：新建闭环走过一整轮——60×40×8 板体积 **19,200 mm³** 回读自洽，STEP / BMP / PDF
生成，装配层级与 94 特征可读。生命周期闭环也走通了七步（见 `CHANGELOG.md` 的验证小节），
含"关闭后内存 3102 → 2867 MB"的实测回收。

在宿主里装好后：改 `lib/` 或 `index.js` 要重启宿主才生效，改 `py/` 只需 `sw reload` 重启 Python 端。

