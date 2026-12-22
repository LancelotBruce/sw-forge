/**
 * 工程图工具：出四视图 + 标题栏联动 + 模型尺寸自动导入 + 剖视图。
 *
 * 实机结论（SW2024 SP0.1 中文版，2026-12-11）：
 *   1. CreateDrawViewFromModelView3 只认本地化视图名（*前视/*上视/*右视/*等轴测）。
 *   2. 模板图纸比例默认 2:1，视图要先 UseSheetScale=false 再写 ScaleDecimal；
 *      建完四视图后图纸比例也会被带到 2:1，必须 sheet.SetScale(1,1,False,False)
 *      复位，标题栏比例格链接的是图纸比例。
 *   3. gb_a4 标题栏真实链接字段是「名称/代号/材料」（"图样名称/图样代号/图号"
 *      不被引用），图纸级 + 模型级 $PRPSHEET 双写最稳。
 *   4. 自动标注 InsertModelAnnotations4(0,32768,AllViews,DuplicateDims,...)：
 *      32768=仅已标记工程图尺寸；DuplicateDims=true 在 2024 表示消除重复。
 *      MarkedForDrawing 在 IDisplayDimension 上，markModel=true 可先批量补标记。
 *   5. 剖视图：激活父视图→CreateLine（模型坐标/米）→Select2→
 *      CreateSectionViewAt5(x,y,0,label,options,None,depth)。depth 必须非零贯穿；
 *      options=1(NotAligned) 才能自由落位，0 会被吸附到父视图投影位置造成重叠。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

function mm(v) {
  return Array.isArray(v) ? v.map((x) => `${Number(x).toFixed(1)}`).join(',') : v
}

export function makeDrawingTool({ call }) {
  return defineTool({
    name: 'sw_dwg_view',
    description:
      '出工程图：把已存盘的零件/装配投影成标准视图（前/上/右/等轴测等），放进一张 A4/A3 新图纸。'
      + '模型没存盘会报 MODEL_NOT_SAVED，先 save 再出图。'
      + '出完是脏文档：要留就传 save 给路径，不要就 close({"doc":"...","save":false})。'
      + '视图名只认中文 `*前视` 这类本地化名，英文名静默失败——这条已在 py 侧做成候选链。'
      + '可顺带传 name/code/material 写标题栏（gb_a4 真实字段名），并自动把图纸比例复位到 1:1。',
    parameters: {
      type: 'object',
      properties: {
        model: {
          type: 'string',
          description: '模型文件全路径（.sldprt/.sldasm）；留空则取目标文档自己的磁盘路径',
        },
        views: {
          type: 'array',
          items: {
            type: 'string',
            enum: ['front', 'back', 'left', 'right', 'top', 'bottom', 'iso', 'dimetric', 'trimetric', 'current'],
          },
          description: '要哪些视图，默认 ["front","top","right","iso"]',
        },
        paper: {
          type: 'string',
          description: '图纸幅面：a4（默认）/a4p/a3/a2/a1/a0，或 .drwdot 模板全路径',
        },
        scale: {
          type: 'number',
          description: '视图与图纸比例，默认 1（1:1）。模板默认 2:1，件大时会顶到图框边',
        },
        layout: {
          type: 'object',
          description: '覆盖落位，{"front":[x_mm,y_mm], ...}；不给就用内置 A4/A3 布局',
        },
        name: { type: 'string', description: '标题栏「名称」（零件名），可选' },
        code: { type: 'string', description: '标题栏「代号」（图号），可选' },
        material: { type: 'string', description: '标题栏「材料」，如 Q235，可选' },
        save: { type: 'string', description: '图纸另存路径（.SLDDRW），不给就只留在内存里' },
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      required: [],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('drawing', args, exec)
        const lines = []
        lines.push(`工程图 ${d.drawing}（${d.template}，${d.paperMm?.[0]}×${d.paperMm?.[1]} mm）`)
        for (const v of d.views || []) {
          const s = v.scale ?? '?'
          lines.push(`  ${v.kind}：${v.view}（${v.usedName}，比例 ${s}:1，落位 ${v.xMm},${v.yMm} mm，${v.ms} ms）`)
        }
        if (d.sheetScale) {
          lines.push(`图纸比例：${d.sheetScale.scale ?? '?'}:1${d.sheetScale.error ? `（复位失败：${d.sheetScale.error}）` : ''}`)
        }
        if (d.titleLinks?.drawing && Object.keys(d.titleLinks.drawing).length) {
          lines.push(`标题栏：${Object.entries(d.titleLinks.drawing).map(([k, v]) => `${k}=${v}`).join('，')}`)
        }
        lines.push(`模型 ${d.model}`)
        if (d.saved) lines.push(`已存 ${d.saved}`)
        else lines.push('未存盘：要保留请再调 save，或 close({"doc":"' + d.drawing + '","save":false}) 丢掉')
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

/** 标题栏联动 + 图纸比例复位（对已存在的图纸补写）。 */
function makeTitleTool({ call }) {
  return defineTool({
    name: 'sw_dwg_title',
    description:
      '对当前工程图复位图纸比例并写标题栏「名称/代号/材料」。'
      + 'gb_a4 模板真实链接字段就是这三个（"图样名称/图样代号/图号"不被引用）；'
      + '模型已打开时会同时写模型级 $PRPSHEET。写完自动重建刷新。',
    parameters: {
      type: 'object',
      properties: {
        name: { type: 'string', description: '标题栏名称（零件名）' },
        code: { type: 'string', description: '标题栏代号（图号）' },
        material: { type: 'string', description: '标题栏材料，如 Q235' },
        scale: { type: 'number', description: '图纸比例，默认 1；传 null 跳过比例复位' },
        model: { type: 'string', description: '模型路径（可选，用于模型级双写）' },
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
      },
      required: [],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const r = await call('drawing_title', args, exec)
        const lines = [`图纸 ${r.drawing}`]
        if (r.sheetScale) lines.push(`比例 ${r.sheetScale.scale}:1`)
        const t = r.titleLinks?.drawing || {}
        if (Object.keys(t).length) {
          lines.push(`标题栏 ${Object.entries(t).map(([k, v]) => `${k}=${v}`).join('，')}`)
        }
        if (r.titleLinks?.modelOpen) lines.push('模型级属性已同步（$PRPSHEET）')
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

/** 模型尺寸自动导入（模型项目）。 */
function makeAnnotateTool({ call }) {
  return defineTool({
    name: 'sw_dwg_annotate',
    description:
      '把模型尺寸导入当前工程图（对应界面「模型项目」）。默认导入已标记为工程图的尺寸'
      + '（types=32768），全视图、消除重复。返回插入注解数与各视图尺寸数。'
      + '若尺寸未标记导致导入为空，传 markModel=true 先批量置 MarkedForDrawing（需模型已打开）。'
      + '本机圆直径常被存成字面前缀 <MOD-DIAM>（PDF/界面不解析），默认 fixDiameterSymbols=true 替换成真实 Ø（局部 Arial）。',
    parameters: {
      type: 'object',
      properties: {
        view: { type: 'string', description: '入口视图名，如「工程图视图1」；AllViews=true 时仍需先激活一个视图' },
        allViews: { type: 'boolean', description: '是否导入全部视图，默认 true' },
        types: { type: 'integer', description: '标注位掩码，默认 32768（仅已标记尺寸）；8=全部尺寸' },
        eliminateDuplicates: { type: 'boolean', description: 'SW2024 中 true=消除重复，默认 true' },
        markModel: { type: 'boolean', description: '导入前先把模型尺寸批量标记为用于工程图，默认 false' },
        model: { type: 'string', description: '模型路径（markModel=true 时定位模型）' },
        fixDiameterSymbols: { type: 'boolean', description: '把字面 <MOD-DIAM> 前缀替换为真实 Ø，默认 true' },
        diameterFont: { type: 'string', description: '直径符号局部字体，默认 Arial' },
        mergeSameDia: { type: 'boolean', description: '同视图同径孔合并成一条 N×Øx 标注，默认 false（保持既有行为）' },
        diaToleranceMm: { type: 'number', description: '合并判为同径的容差 mm，默认 0.01' },
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
      },
      required: [],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const r = await call('drawing_annotate', args, exec)
        const lines = [
          `导入尺寸注解 ${r.inserted} 个（types=${r.types}，全视图=${r.allViews}，去重=${r.duplicatesEliminated}）`,
        ]
        for (const v of r.perView || []) {
          lines.push(`  ${v.name}：${v.dimensions ?? '?'} 个尺寸`)
        }
        if (r.markModel) {
          lines.push(`标记兜底：扫描 ${r.markModel.scanned}，新标记 ${r.markModel.marked}，原本已标记 ${r.markModel.already}`)
        }
        if (r.diameterSymbols && r.diameterSymbols.count) {
          lines.push(`直径符号规范化：${r.diameterSymbols.count} 个尺寸前缀替换为 Ø（${r.diameterSymbols.font}）`)
        }
        if (r.inserted === 0) {
          lines.push('提示：返回 0 多因尺寸未标记或草图无驱动尺寸；可传 markModel=true，或先用 sw_forge_dimension 补标注。')
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

/** 剖视图。 */
function makeSectionTool({ call }) {
  return defineTool({
    name: 'sw_dwg_section',
    description:
      '在父视图上画剖切线并生成剖视图。line 是父视图模型坐标（前视即 XY，单位 mm），'
      + 'place 是剖视图中心的图纸坐标（mm）。depthMm 必须大于模型沿剖切方向的尺寸（默认 200），'
      + '传 0 会得到无剖面线的空剖；notAligned=true（默认）才能自由放到 place，'
      + 'false 会被强制对齐吸附到父视图投影位置。reverse=true 翻转剖切方向。',
    parameters: {
      type: 'object',
      properties: {
        parentView: { type: 'string', description: '父视图名，如「工程图视图1」' },
        line: {
          type: 'array',
          description: '剖切线两端 [[x1,y1],[x2,y2]]（父视图模型坐标 mm）',
          items: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
          },
          minItems: 2,
          maxItems: 2,
        },
        place: {
          type: 'array',
          description: '剖视图中心图纸坐标 [x,y] mm',
          items: { type: 'number' },
          minItems: 2,
          maxItems: 2,
        },
        label: { type: 'string', description: '剖视标签，默认 A（生成「剖面视图 A-A」）' },
        depthMm: { type: 'number', description: '沿剖切方向贯穿深度 mm，默认 200' },
        notAligned: { type: 'boolean', description: '自由放置（默认 true）；false=与父视图投影对齐' },
        reverse: { type: 'boolean', description: '翻转剖切方向，默认 false' },
        autoHatch: { type: 'boolean', description: '自动剖面线，默认 true' },
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
      },
      required: ['parentView', 'line', 'place'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const r = await call('drawing_section', args, exec)
        const lines = [
          `剖视图 ${r.name}（标签 ${r.label}，depth=${r.depthMm}mm，options=${r.options}）`,
        ]
        if (r.positionMm) lines.push(`  中心 ${mm(r.positionMm)} mm`)
        if (r.outlineMm) lines.push(`  外框 ${mm(r.outlineMm)} mm`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

/** 导出 DXF/DWG/PDF（外协下料）。 */
function makeExportTool({ call }) {
  return defineTool({
    name: 'sw_dwg_export',
    description:
      '把当前工程图导出为 DXF/DWG（激光切割、线切割外协直接下料）或 PDF。'
      + 'path 扩展名决定格式（.dxf/.dwg/.pdf），也可用 format 显式指定。'
      + 'DXF 会回传 LINE/CIRCLE/ARC/DIMENSION 等图元计数，确认导出的是带几何的图纸。',
    parameters: {
      type: 'object',
      properties: {
        path: {
          type: 'string',
          description: '导出全路径，如 D:\\out\\plate.dxf（.dxf/.dwg/.pdf）',
        },
        format: {
          type: 'string',
          enum: ['dxf', 'dwg', 'pdf'],
          description: '可选，默认按 path 扩展名推断',
        },
        overwrite: { type: 'boolean', description: '默认 true，覆盖已存在文件' },
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const r = await call('drawing_export', args, exec)
        const lines = [
          `已导出 ${String(r.format).toUpperCase()}：${r.path}（${r.bytes} B）`,
        ]
        const e = r.entities
        if (e) {
          lines.push(
            `图元：LINE ${e.line ?? 0} / CIRCLE ${e.circle ?? 0} / ARC ${e.arc ?? 0}`
            + ` / DIMENSION ${e.dimension ?? 0}（共 ${e.total ?? 0}）`,
          )
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

/** 图面自检报告（只读、无弹窗）。 */
function makeReviewTool({ call }) {
  return defineTool({
    name: 'sw_dwg_review',
    description:
      '工程图图面自检报告（只读、无弹窗、不改图不保存）：检查视图比例是否一致、'
      + '视图是否超出图框/纸张、尺寸标注是否残留 <MOD-DIAM>/<MOD-RADIUS> 等原始 token、'
      + '模型已标记尺寸是否已导入当前图纸。返回分项 checks 与问题清单；'
      + '只做确定性规则，复杂 GD&T / DrawingSpec 不在本期范围。',
    parameters: {
      type: 'object',
      properties: {
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
        marginMm: { type: 'number', description: '视图离纸边的安全边 mm，默认 4' },
        includeModelDims: {
          type: 'boolean',
          description: '是否只读扫描参考模型尺寸标记并对照导入状态，默认 true',
        },
        scaleTol: { type: 'number', description: '视图比例一致性容差，默认 0.0001' },
        limit: { type: 'integer', description: '问题清单里列出的尺寸名上限，默认 30' },
      },
      required: [],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 90_000,
    async execute(args, exec) {
      try {
        const r = await call('drawing_review', args, exec)
        if (r.ok === false) return { text: `${r.code ?? 'REVIEW_FAILED'}: ${r.message ?? '自检失败'}` }
        const s = r.summary ?? {}
        const d = r.drawing ?? {}
        const lines = []
        const status = s.status === 'fail' ? '不合格' : (s.status === 'warn' ? '有提醒' : '通过')
        lines.push(`图面自检${status}：${s.errors ?? 0} 错误 / ${s.warnings ?? 0} 提醒 / ${s.infos ?? 0} 提示（${d.sheet ?? '当前图纸'}）`)
        const size = Array.isArray(d.sheetSizeMm) ? `${d.sheetSizeMm[0]}×${d.sheetSizeMm[1]} mm` : '幅面未知'
        lines.push(`  图纸 ${d.title ?? '?'}：${size}，图纸比例 ${d.sheetScale ?? '?'}:1，视图 ${s.views ?? 0} 个，尺寸 ${s.dimensions ?? 0} 条`)

        const checks = r.checks ?? {}
        const vs = checks.viewScale
        if (vs) {
          lines.push(`- 视图比例：${checkLabel(vs.status)}${vs.distinctScales?.length ? `（${vs.distinctScales.join(':1 / ')}:1）` : ''}`)
        }
        const vb = checks.viewBounds
        if (vb) {
          lines.push(`- 视图越界：${checkLabel(vb.status)}（安全边 ${vb.marginMm} mm）`)
        }
        const dt = checks.dimensionText
        if (dt) {
          lines.push(`- 标注文本：${checkLabel(dt.status)}（扫描 ${dt.scanned ?? 0} 条）`)
        }
        const md = checks.modelDimensions
        if (md) {
          if (md.status === 'unavailable' || md.status === 'skipped') {
            lines.push(`- 模型尺寸：跳过（${md.note ?? md.status}）`)
          } else {
            lines.push(`- 模型尺寸：${checkLabel(md.status)}（已标记 ${md.marked ?? 0}，已导入 ${md.imported ?? 0}，未标记 ${md.unmarked ?? 0}）`)
            if ((md.missingMarked ?? []).length) {
              lines.push(`  未导入：${md.missingMarked.slice(0, 8).join('、')}${(md.missingMarkedCount ?? 0) > 8 ? ` 等 ${md.missingMarkedCount} 条` : ''}`)
            }
          }
        }

        const issues = r.issues ?? []
        for (const issue of issues.slice(0, 20)) {
          lines.push(`  [${issue.severity}] ${issue.code}：${issue.message}`)
        }
        if (issues.length > 20) lines.push(`…共 ${issues.length} 条问题，只列前 20 条`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

function checkLabel(status) {
  if (status === 'pass') return '通过'
  if (status === 'warn') return '有提醒'
  if (status === 'fail') return '不合格'
  return status === 'skipped' ? '跳过' : (status ?? '未知')
}

export function makeDrawingEnhanceTools({ call }) {
  return [
    makeTitleTool({ call }),
    makeAnnotateTool({ call }),
    makeSectionTool({ call }),
    makeExportTool({ call }),
    makeReviewTool({ call }),
  ]
}
