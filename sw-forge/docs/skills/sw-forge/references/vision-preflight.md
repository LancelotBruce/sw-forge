# 识图预检与纯文本诚实降级（T14）

适用：任务输入含图片 / 截图 / PDF，或当前运行时不能直接看图。目标是不让纯文本模型凭文件名、图注或印象猜几何；纯文本模型仍可通过离线视觉工具拿到文字化的识图结果再建模。

## 能力声明 `capabilities`

所有 op（含写 op 与 `plan:true` 预检）都可带可选控制字段 `capabilities`；写 op 也可把它放进开工卡。字段只作声明，不进 handler / `plan_digest`，缺省完全兼容老调用。

```json
{
  "capabilities": {
    "vision": "yes | no | delegated",
    "sw_bridge": true,
    "shell": true,
    "reviewer": "看图的 reviewer 或工具名（delegated 建议给）"
  }
}
```

- `vision`：`yes` 能直接看图 / PDF；`no` 纯文本，不能直接看图；`delegated` 显式委托 reviewer 或 `ref_trace` 等视觉工具。
- `sw_bridge` / `shell`：可选布尔值，记录本机执行能力。
- `reviewer`：`delegated` 时建议写清谁看图；不写会附 `warning`，但不阻断。
- 只认这四个键；其他键或非法 `vision` 回 `BAD_REQUEST`。不传 `capabilities` 时老任务行为不变。

## 预检结果 `visionPreflight`

- 任何被识别的调用会把 `data.visionPreflight` 挂在成功回包上（只要声明了 `capabilities` 或输入含图片 / PDF）；写 op 被拦时错误回包带 `code:"NEEDS_VISION"`、`blocked:true`、`retryable:false`、`data.visionPreflight`。
- 关键字段：`declared`、`vision`、`reviewer`、`imageRefs`、`status`、`allowed`、`message`、`warning`。
- `status`：`not_applicable`（无图，老任务正常）、`ready`（多模态，放行）、`delegated`（委托可行，放行）、`needs_vision`（`vision=no` 且要建模看图，拦住）、`unknown`（有图但没声明，放行并提醒补声明）。

| 场景 | 结果 |
|---|---|
| 无图任务（不传 `capabilities`） | 正常执行，预检不介入 |
| 有图 + `vision=yes` | 放行（`ready`） |
| 有图 + `vision=delegated`（带 `reviewer`） | 放行（`delegated`） |
| 有图 + 建模写 op + `vision=no` | **`NEEDS_VISION` 拦截**，不进入 handler |
| 有图但未声明 `capabilities` | 放行 + `unknown` 提醒（不阻塞老任务） |
| `ref_trace` / `ref_overlay` / `reference_check` + 图片 + `vision=no` | 放行（`delegated`，离线视觉工具代看；消费其文本结果） |

纯文本模型收到“看这张图建模”时的标准停手话术：

> 当前运行时声明 vision=no，不能直接看图。请停在识图步骤：① 向用户索要尺寸表 / 关键尺寸 / 特征清单；② 由能看图的 reviewer 先给出结构化识图结果；③ 调用 `ref_trace` 生成 plan / 尺寸账本，再把文本结果交给建模。不要按文件名、图注或猜测输出几何。

## T6 plan 的尺寸账本与 marker-only

`ref_trace` 的 `data.plan`（`sw-forge.ref-plan.v1`）新增三个字段，不另起 schema：

- `dimension_ledger`：逐条尺寸，每条带 `classification`：
  - `exact`：图纸 / 调用方显式给定（标定 `scale`/`span`/`quad`、`bore_mm` 等）；
  - `inferred`：从参考图像素拟合或假定比例推得，必须复核；
  - `designer-choice`：未给定而由设计选择补全（如 `patterns=true` 的孔组布局采用）；
  - `unsupported`：参考图不能确定（厚度、背面、孔深、槽深、材料等），不得猜值。
- `dimension_ledger_summary`：四类条数汇总（`exact / inferred / designer-choice / unsupported`）。
- `marker_only`：未执行 / 未识别的项列表，均带 `status:"marker_only"`、`executed:false`；未执行的切除、倒角、槽等只能登记为 marker，交付和验收不得写成已完成。

## 调用示例

纯文本模型用离线视觉工具代看：

```json
{"op": "ref_trace", "args": {
  "image": "plate.png", "scale": {"mm_per_px": 0.5},
  "capabilities": {"vision": "no", "sw_bridge": true, "shell": true}
}}
```

回包 `data.visionPreflight.status="delegated"`，随后读 `data.plan.dimension_ledger` 与 `data.plan.marker_only`，按 `exact` 与复核过的 `inferred` 建模；`unsupported` 不得臆造。

纯文本模型直接对参考图建模（未委托）会被拦：

```json
{"op": "build", "args": {
  "doc": "零件1", "plan": true, "steps": [...],
  "capabilities": {"vision": "no"}
}}
```

开工卡可写 `"capabilities": {"vision": "no"}` 与 `"references": ["plate.png"]`；写操作预检同样会回 `NEEDS_VISION` 与 `data.visionPreflight`。

## 看图建模的约束账本（T46，主文件迁出细节）

看图难在二维↔三维对应，不在“字看不清”；截图只能给思路，定形必须靠数值回测。

- 动手前先落四条约束账本：参数/关键截面、参考体积与表面积、颜色面对应关系、待验证假设与不确定项；猜测与已知分开写。
- **二维投影 ≠ 三维截面**：角梁按顶视投影画成等长矩形块会做胖（实测单梁 5829 mm³ vs 教程轮廓 3719 mm³，高估 57%），斜置/被截断的构件必须按真实截断关系（如眼环外圆柱截断）建模。
- **建完强制回测**：`view` 四视图 + `mass_properties`/bbox/关键面面积回读，同视角与参考图对照。只看外形与总表面积会漏内壁/内腔（内壁凸起实测体积只差 9.2 mm³ 却是另一处 2.5 L 级差异的干扰项）。
- **对照手段并用**：背景/`inspection` 解决轮廓、遮挡、高光反差；`diag_tint` 面/体分色区分特征、分面、内腔；两者不二选一、不分先后。内腔/壁厚/内部台阶用 `view`/`capture` 的 `section`（先试 `"auto"`，再按需给基准面名）出剖视图，工具自动开、拍、关并恢复视角；特征/内腔对照用 `tint:true`（或 `"faces"`/`"bodies"`/targets 对象）临时上色并拍后自动恢复。
- 工程图不靠肉眼：`drawing_review`（含 `checks.missingDims`）+ PDF/文字回读 + `drawing_check file`，先出报告再判。
- 不先上通用视觉模型：先用 3–5 道题量返工次数/漏看尺寸/体积偏差是否真下降，再决定是否投入。

### T46 高清图判读约束账本模板（2026-12-28 固化）

> 适用范围：从高清工程图/装配图判读关键孔位、台阶、轮廓尺寸并据此建模。开工前先填表，表中无一行“来源=标注”或“已回测”的尺寸不得直接用于定形。

**逐项账本字段（每个关键孔位/特征一行）**

| 字段 | 填写要求 |
| --- | --- |
| `id` / `feature` | 账本行号、特征名（如 `隔板-M6组`、`端盖-M12中心孔`） |
| `qty` × `spec` | 数量×规格（如 `4×M6-6H`、`1×Ø14深6/Ø9通`）；规格与孔型写清沉孔/螺纹/通孔 |
| `locating_dimensions` | 定位基准与尺寸链，写清从哪个基准/中心/边起算（如 `上凸台圆心 PCD50，十字 0°/90°/180°/270°`；`x=0，z=-150（距左端面）`） |
| `drawing_view` | 图纸/视图名（主视、俯视、C向、B-B、A-A 局部放大等） |
| `view_scale` | 该视图比例（如 `1:1`、`2:1`；工程图标题栏与视图标注分别记） |
| `px_per_mm` | 图像像素标定值：取该视图已知长度两点像素距离 ÷ 图纸标注 mm，至少两点复核；未标定写 `null` |
| `drawing_value` | 图上直接标注的尺寸原文（如 `PCD50`、`4×Ø14 深6`、`4×Ø9 通`） |
| `pixel_measured_mm` | 由像素标定换算的 mm（仅作交叉核对，不当主依据） |
| `final_mm` | 采用值（mm），写清是中心距/半径/直径/深度 |
| `source` | `标注`（直接读到尺寸文字，最高优先）> `换算-同视图比例` > `估算-inferred`（像素量取/比例推算）；`inferred` 必须回测 |
| `confidence` | `high` / `medium` / `low`，并写理由（如“低清图误读，高清图纠偏”） |
| `cross_check` | 四视图/数值回测结果：四视图轮廓对照、体积/bbox/孔位坐标回读、剖面/孔壁检查结果；未做写 `pending` |
| `status` | `confirmed`（标注+回测）/ `provisional`（仅标注未回测）/ `rejected`（被高清图或回测推翻） |

**最小 JSON 账本（可贴进开工卡/实操记录）**

```json
{
  "drawing": "壳体_v3-工程图-20261228",
  "image": {"path": "壳体高清.png", "size_px": [3200, 1940]},
  "views": [
    {"name": "俯视", "scale": "1:1", "px_per_mm": 6.42, "calibration_points": ["Ø40 外圆", "65×65 方台"]}
  ],
  "entries": [
    {
      "id": "H01", "feature": "隔板-M6组", "qty": 4, "spec": "M6-6H 深10",
      "locating_dimensions": "Ø40 凸台圆心，PCD50，0°/90°/180°/270° 十字",
      "drawing_view": "俯视局部放大", "view_scale": "1:1", "px_per_mm": 6.42,
      "drawing_value": "M6 深10 均布于 PCD50", "pixel_measured_mm": 50.1,
      "final_mm": {"pcd": 50.0, "angle_deg": 0},
      "source": "标注", "confidence": "high",
      "cross_check": "view 俯视 + 孔位坐标回读，pending 实机",
      "status": "provisional"
    }
  ]
}
```

**判读与冲突处理规则**

1. 直接标注 > 同视图比例+像素标定 > 跨视图像素估算；标注与像素换算冲突时以标注为准并记入 `cross_check`。
2. 所有 `估算-inferred` 项必须进回测清单：至少 `view` 四视图对照 + `mass_properties`/bbox/孔位坐标回读；未回测不得升为 `confirmed`。
3. 低清图/缩略图只允许产生假设行（`status=provisional`/`rejected`），高清图到达后逐行复核并写明改判原因，不把旧值默默沿用。
4. 每个视图单独标定 `px_per_mm`，不得拿主视图比例套到局部放大图；图纸标注了局部放大比例的，以该视图标题为准。
5. 孔组必须写清定位基准与角度分布（十字/圆周均布/偏角），不能只写“均布”；尺寸链不闭合时先补基准再建模。
6. 图纸冲突与未建项单列（T46，2027-01-01）：账本 JSON 可写 `conflicts[]`（字段 `item`/`drawingValue`/`pixelMeasuredMm`/`diffMm`/`note`）；逐项账本同时有 `drawingValue` 与 `pixelMeasuredMm` 且差值超过 `conflictToleranceMm`（默认 0.5 mm）会自动进 `conflicts[]`，统计报告单列“图纸冲突（标注值 vs 像素换算值）”。未建项写 `unbuiltItems[]`（或 `pendingReview[]`），报告单列“未建项（单列待复核）”，不混进已完成账本项；开工卡同步填 `drawingNominalMm`（图纸名义尺寸）和 `unbuiltItems`，由 `work_card` 独立核对图纸名义尺寸 vs 模型 bbox。

**已有实例（供填表参照）**

- `3D18-H04_v3` 隔板 M6 孔组：旧读图误记为 PCD60/45°，高清图 `orig_boss_zoom.png` 核对为 **PCD50 十字（0°/90°/180°/270°）**，属 `source=标注`、`confidence=high` 的纠偏行。
- `3D18-H04_v3` M12 孔：定位 `x=0、z≈-150 mm`，由俯视图像素标定复核；B-B 局部放大读到 **`4×Ø14 深6` 沉孔 + `4×Ø9 通孔`**，按同视图标注记账，不把沉孔径当通孔径。
- `壳体_v3`：低清图曾误读顶面凸台与孔位，高清图到达后以标注尺寸重写账本并把旧值行标 `rejected`；终态四视图与体积/bbox 回测后才标 `confirmed`。

## 验收口径

- 纯文本模型收到图片任务时明确停住并索要尺寸表 / 视觉结果，不输出臆测几何；
- 多模态或显式委托 reviewer 可正常进入建模；
- 无图任务与老 `plan_gate` 调用保持兼容；
- `ref_trace` plan 与技能文档体现四类账本与 marker-only；交付前仍需导出截图对照原图，不能只看特征数或保存成功。