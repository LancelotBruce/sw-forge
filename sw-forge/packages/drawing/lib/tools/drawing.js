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
      '出工程图：把已存盘的零件/装配投影成标准视图（前/上/右/等轴测等），放进一张 A4/A3/A2 等新图纸。'
      + '模型没存盘会报 MODEL_NOT_SAVED，先 save 再出图。'
      + '出完是脏文档：要留就传 save 给路径，不要就 close({"doc":"...","save":false})。'
      + '默认按视图真实轮廓自动排版并避让右下标题栏；传 layout 则按手动坐标落位。'
      + '可顺带传 name/code/material 写标题栏（gb 模板 $PRPSHEET 注释直接改写并回读验证）；'
      + 'autoAnnotate=true 可顺带导入模型尺寸（默认关）。',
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
          description: '覆盖自动落位，{"front":[x_mm,y_mm], ...}；不传默认自动排版',
        },
        autoLayout: {
          type: 'boolean',
          description: '未传 layout 时是否自动排版，默认 true；false 退回旧默认落位+越界推回',
        },
        layoutMarginMm: { type: 'number', description: '自动布局离纸边安全边 mm，默认 10' },
        gapMm: { type: 'number', description: '自动布局视图间距 mm，默认 12' },
        autoAnnotate: {
          type: 'boolean',
          description: '出图后导入模型尺寸（模型项目），默认 false；开启时默认先补 MarkedForDrawing',
        },
        annotateTypes: { type: 'integer', description: '自动标注类型位掩码，默认 32768（仅已标记）；8=全部尺寸' },
        markModel: { type: 'boolean', description: 'autoAnnotate 时先补 MarkedForDrawing，默认 true' },
        eliminateDuplicates: { type: 'boolean', description: '自动标注去重，默认 true' },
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
    timeoutMs: 300_000,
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
        if (d.autoLayout && d.autoLayout.mode && d.autoLayout.mode !== 'skipped') {
          const al = d.autoLayout
          lines.push(`自动布局：${al.mode}，移动 ${al.movedCount ?? 0} 个视图，间距 ${al.gapMm ?? '?'} mm`
            + (al.overflow ? '（幅面偏紧/有溢出）' : '')
            + ((al.overlapsTitleBlock || []).length ? `，与标题栏重叠：${al.overlapsTitleBlock.join('、')}` : ''))
          for (const w of al.warnings || []) lines.push(`  [WARN] ${w}`)
        }
        if (d.titleLinks?.notes) {
          const n = d.titleLinks.notes
          lines.push(`标题栏图面回读：${n.verified ? '已生效' : `未完全生效（未匹配：${(n.unresolvedFields || []).join('、') || '?'}）`}`)
        }
        if (d.titleLinks?.drawing && Object.keys(d.titleLinks.drawing).length) {
          lines.push(`标题栏属性：${Object.entries(d.titleLinks.drawing).map(([k, v]) => `${k}=${v}`).join('，')}`)
        }
        if (d.annotate) {
          if (d.annotate.error) lines.push(`自动标注失败：${d.annotate.error}`)
          else {
            lines.push(`自动标注：导入 ${d.annotate.inserted ?? 0} 个`
              + (d.annotate.diameterSymbols?.count ? `，Ø 规范化 ${d.annotate.diameterSymbols.count} 个` : ''))
          }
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
      + 'gb_a2/gb_a4 标题栏实际是 $PRPSHEET 链接注释：本工具会直接改写对应 INote '
      + '并重建回读确认（titleApplied/notes.verified），不再只写属性就返回成功；'
      + '模型已打开时仍同步模型级属性。',
    parameters: {
      type: 'object',
      properties: {
        name: { type: 'string', description: '标题栏名称（零件名）' },
        code: { type: 'string', description: '标题栏代号（图号）' },
        material: { type: 'string', description: '标题栏材料，如 Q235' },
        scale: { type: 'number', description: '图纸比例，默认 1；传 null 跳过比例复位' },
        model: { type: 'string', description: '模型路径（可选，用于模型级属性双写）' },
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
          lines.push(`标题栏属性 ${Object.entries(t).map(([k, v]) => `${k}=${v}`).join('，')}`)
        }
        const n = r.titleLinks?.notes
        if (n) {
          lines.push(`标题栏图面回读：${n.verified ? '已生效' : `未完全生效（未匹配：${(n.unresolvedFields || []).join('、') || '?'}）`}`)
          for (const c of n.changed || []) {
            lines.push(`  ${c.field}：${c.before} → ${c.after}（${c.ok ? 'OK' : '未回读'}）`)
          }
        }
        if (r.titleLinks?.modelOpen) lines.push('模型级属性已同步（$PRPSHEET）')
        if (r.titleWarning) lines.push(`[WARN] ${r.titleWarning}`)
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
      '在父视图上画剖切线并生成剖视图；action=list 列现有剖视，action=delete 按 label/viewName 删除。'
      + 'line 是父视图模型坐标（前视即 XY，单位 mm），place 是剖视图中心的图纸坐标（mm）。'
      + 'depthMm 必须大于模型沿剖切方向的尺寸（默认 200），传 0 会得到无剖面线的空剖；'
      + 'notAligned=true（默认）才能自由放到 place，false 会被强制对齐吸附到父视图投影位置。'
      + 'reverse=true 翻转剖切方向。同 label 已存在时默认报 SECTION_LABEL_EXISTS，'
      + 'replaceExisting=true 先删旧剖视再重建（幂等）；autoHatch=true 时回读 hatch=0 '
      + '默认自动删除新剖视并报 SECTION_NO_HATCH（allowEmptyHatch=true 才保留并告警）。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['create', 'list', 'delete'],
          description: 'create（默认）/ list / delete',
        },
        viewName: { type: 'string', description: 'delete 时直接指定要删的剖视图名' },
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
        replaceExisting: {
          type: 'boolean',
          description: '同 label 已存在时先删除旧剖视再重建，默认 false（报 SECTION_LABEL_EXISTS）',
        },
        allowEmptyHatch: {
          type: 'boolean',
          description: 'autoHatch=true 却回读 hatch=0 时是否保留，默认 false（自动回滚并报 SECTION_NO_HATCH）',
        },
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
      },
      required: [],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const r = await call('drawing_section', args, exec)
        if (r.action === 'list') {
          const rows = Array.isArray(r.sections) ? r.sections : []
          if (!rows.length) return { text: '当前图纸没有剖视图' }
          const lines = [`当前剖视图 ${r.count ?? rows.length} 个：`]
          for (const s of rows) {
            lines.push(`  ${s.name}（label ${s.label || '?'}，父 ${s.parentName || '?'}，剖面线 ${s.hatchCount ?? '?'}，可见边 ${s.visibleEdges ?? '?'}）`)
          }
          return { text: lines.join('\n') }
        }
        if (r.action === 'delete') {
          const removed = r.removed || []
          return { text: removed.length ? `已删除剖视图：${removed.join('、')}` : '没有匹配的剖视图需要删除' }
        }
        const lines = [
          `剖视图 ${r.name}（标签 ${r.label}，depth=${r.depthMm}mm，options=${r.options}）`,
        ]
        if (r.positionMm) lines.push(`  中心 ${mm(r.positionMm)} mm`)
        if (r.outlineMm) lines.push(`  外框 ${mm(r.outlineMm)} mm`)
        if (Array.isArray(r.replaced) && r.replaced.length) lines.push(`  已替换旧剖视：${r.replaced.join('、')}`)
        const v = r.verify || {}
        const h = (v.checks || {}).hatch
        if (h) lines.push(`  回读校验：${v.ok ? '通过' : '有失败'}；剖面线 ${h.detail ?? (h.ok ? 'ok' : 'fail')}`)
        if (r.emptyHatchAccepted && r.warning) lines.push(`  警告：${r.warning}`)
        return { text: lines.join('\n') }
      } catch (error) {
        const base = failure(error)
        const d = error?.data
        const diag = d?.sectionDiagnosis
        if (diag && Array.isArray(diag.likelyCauses)) {
          return { text: [base.text, '可能原因：', ...diag.likelyCauses.map((x) => `  - ${x}`)].join('\n') }
        }
        return base
      }
    },
  })
}

/** 导出 DXF/DWG/PDF/SVG（外协下料/预览）。 */
function makeExportTool({ call }) {
  return defineTool({
    name: 'sw_dwg_export',
    description:
      '把当前工程图导出为 DXF/DWG（激光切割、线切割外协直接下料）、PDF 或 SVG（矢量预览）。'
      + 'path 扩展名决定格式（.dxf/.dwg/.pdf/.svg），也可用 format 显式指定；SVG 先导出 DXF 再离线转矢量。'
      + 'DXF 会回传 LINE/CIRCLE/ARC/DIMENSION 等图元计数，确认导出的是带几何的图纸。'
      + '导出后回传 dirtyAfterExport/needsSave；saveAfterExport=true 时导出成功后立刻保存源图。',
    parameters: {
      type: 'object',
      properties: {
        path: {
          type: 'string',
          description: '导出全路径，如 C:\\Temp\\out\\plate.dxf（.dxf/.dwg/.pdf/.svg）',
        },
        format: {
          type: 'string',
          enum: ['dxf', 'dwg', 'pdf', 'svg'],
          description: '可选，默认按 path 扩展名推断',
        },
        overwrite: { type: 'boolean', description: '默认 true，覆盖已存在文件' },
        saveAfterExport: {
          type: 'boolean',
          description: '导出成功后立刻保存源图纸，默认 false（仅回 dirtyAfterExport/needsSave 提示）',
        },
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      const failureText = (obj) => {
        const base = `${obj?.code ?? 'EXPORT_FAILED'}: ${obj?.message ?? '导出失败'}`
        const d = obj?.data
        if (!d) return base
        const tail = []
        if (d.dirty !== undefined) tail.push(`dirty: ${d.dirty}` + (d.needsSave ? '（需再执行 save）' : ''))
        if (d.hint) tail.push(d.hint)
        if (Array.isArray(d.suspectedText) && d.suspectedText.length) {
          tail.push('疑似标注：' + d.suspectedText.map((x) => `${x.name}[${x.field}]`).join('；'))
        }
        return tail.length ? `${base}\n${tail.join('\n')}` : base
      }
      try {
        const r = await call('drawing_export', args, exec)
        if (r?.ok === false) return { text: failureText(r) }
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
        if (r.format === 'svg') {
          lines.push(`SVG 图元：${r.svg?.primitives ?? 0}（源 DXF 图元 ${r.svg?.sourceTotal ?? 0}）`)
        }
        if (r.dirtyAfterExport !== null && r.dirtyAfterExport !== undefined) {
          lines.push(`导出后源图 dirty=${r.dirtyAfterExport}，needsSave=${r.needsSave}`)
        }
        if (r.savedAfterExport) lines.push('已自动保存源图（saveAfterExport=true）')
        if (r.hint) lines.push(r.hint)
        return { text: lines.join('\n') }
      } catch (error) {
        return { text: failureText({ code: error?.code, message: error?.message ?? String(error), data: error?.data }) }
      }
    },
  })
}

/** 图面自检报告（只读、无弹窗）。 */
function makeReviewTool({ call }) {
  return defineTool({
    name: 'sw_dwg_review',
    description:
      '工程图图面自检报告（只读、无弹窗、不改图不保存）：检查视图数量/名称完整性、'
      + '视图比例是否一致、视图是否超出图框/纸张、尺寸标注是否残留 <MOD-DIAM>/<MOD-RADIUS> 等原始 token、'
      + '模型已标记尺寸是否已导入当前图纸，以及标题栏占位文字（图样名称/图样代号/<未指定>）'
      + '和期望标题字段是否生效。同时返回每视图清单（name/type/positionMm/scale/annotationCount/dimCount）。'
      + '可传 expectedViewCount/expectedViews/expectTitle 做验收；'
      + '图大时模型对照较慢：可传 budgetMs（默认 80000）超预算自动跳过慢阶段并标 partial，'
      + '或 includeModelDims:false 只做快检。',
    parameters: {
      type: 'object',
      properties: {
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
        marginMm: { type: 'number', description: '视图离纸边的安全边 mm，默认 4' },
        includeModelDims: {
          type: 'boolean',
          description: '是否只读扫描参考模型尺寸标记并对照导入状态，默认 true',
        },
        expectedViewCount: { type: 'integer', description: '期望模型视图数量，如四视图传 4' },
        expectedViews: {
          type: 'array',
          items: { type: 'string' },
          description: '期望视图名称列表（如 ["工程图视图1","工程图视图2"]），缺项报 VIEW_MISSING',
        },
        expectTitle: {
          type: 'object',
          description: '期望标题栏字段，{"name":"...","code":"...","material":"..."}（也接受中文键 名称/代号/材料）',
        },
        scaleTol: { type: 'number', description: '视图比例一致性容差，默认 0.0001' },
        limit: { type: 'integer', description: '问题清单里列出的尺寸名上限，默认 30' },
        budgetMs: {
          type: 'number',
          description: '总耗时预算 ms，默认 80000；超预算跳过 modelDims/titleBlock 并在 timing 标 partial；0=不限',
        },
      },
      required: [],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 360_000,
    async execute(args, exec) {
      try {
        const r = await call('drawing_review', args, exec)
        if (r.ok === false) return { text: `${r.code ?? 'REVIEW_FAILED'}: ${r.message ?? '自检失败'}` }
        const s = r.summary ?? {}
        const d = r.drawing ?? {}
        const lines = []
        const status = s.status === 'fail' ? '不合格' : (s.status === 'warn' ? '有提醒' : '通过')
        lines.push(`图面自检${status}：${s.errors ?? 0} 错误 / ${s.warnings ?? 0} 提醒 / ${s.infos ?? 0} 提示（${d.sheet ?? '当前图纸'}）`)
        if (s.partial) {
          lines.push(`注意：本次为部分自检，已跳过 ${(s.skippedPhases || []).join('、') || '慢阶段'}（可 includeModelDims:false 快检或增大 budgetMs）`)
        }
        if (r.timing?.elapsedMs !== undefined) {
          lines.push(`耗时 ${Math.round(r.timing.elapsedMs)} ms（预算 ${r.timing.budgetMs ?? '不限'} ms）`)
        }
        const size = Array.isArray(d.sheetSizeMm) ? `${d.sheetSizeMm[0]}×${d.sheetSizeMm[1]} mm` : '幅面未知'
        lines.push(`  图纸 ${d.title ?? '?'}：${size}，图纸比例 ${d.sheetScale ?? '?'}:1，模型视图 ${s.views ?? 0} 个${s.viewsIncludesSheet ? `（清单共 ${s.totalViews ?? '?'} 项，含图纸）` : ''}，尺寸 ${s.dimensions ?? 0} 条`)

        const vlist = Array.isArray(r.views) ? r.views : []
        if (vlist.length) {
          lines.push(`- 视图清单（${vlist.length} 个，含图纸）：`)
          for (const v of vlist.slice(0, 16)) {
            const pos = Array.isArray(v.positionMm) && v.positionMm.length >= 2
              ? `(${v.positionMm[0] ?? '?'}, ${v.positionMm[1] ?? '?'})`
              : '?'
            const kind = v.kind === 'sheet' ? '/图纸' : ''
            lines.push(`  ${v.name} [${v.typeName ?? v.type ?? 'view'}${kind}] 位置 ${pos} mm，比例 ${v.scale ?? '?'}:1，注解 ${v.annotationCount ?? '?'}，尺寸 ${v.dimCount ?? '?'}`)
          }
          if (vlist.length > 16) lines.push(`  …共 ${vlist.length} 个视图`)
        }

        const checks = r.checks ?? {}
        const vc = checks.viewCompleteness
        if (vc && vc.status !== 'skipped') {
          lines.push(`- 视图完整性：${checkLabel(vc.status)}（实际 ${vc.actualCount ?? 0} 个${vc.expectedCount != null ? `，期望 ${vc.expectedCount} 个` : ''}）`)
          if ((vc.missingNames || []).length) lines.push(`  缺少：${vc.missingNames.join('、')}`)
        }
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
        const tb = checks.titleBlock
        if (tb) {
          if (tb.status === 'skipped') {
            lines.push(`- 标题栏：跳过（${tb.note ?? '未读取' }）`)
          } else {
            lines.push(`- 标题栏：${checkLabel(tb.status)}（检查 ${tb.scannedNotes ?? 0} 条相关注释，占位 ${(tb.placeholders || []).length} 处，未解析链接 ${(tb.unresolvedLinks || []).length} 处）`)
            if ((tb.missingFields || []).length) lines.push(`  缺少字段：${tb.missingFields.join('、')}`)
            for (const p of tb.placeholders || []) lines.push(`  占位：${p.text}（${p.note ?? '?'}）`)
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

/** 技术要求（T29 模板）：render/write/check/list/delete。 */
function makeTechRequirementsTool({ call }) {
  return defineTool({
    name: 'sw_dwg_tech_requirements',
    description:
      '工程图技术要求块（T29 模板）：按 template/字段渲染编号文本，write 用 InsertNote 写入并逐行回读闭环，'
      + 'check 对照回读（缺行/多行/顺序），list/delete 管理图面注释。'
      + 'template 支持 general / machining（加工模板默认未注公差 GB/T 1804-m、Ra 12.5、C1、R2~R3，可被字段覆盖）；'
      + 'write 默认 required=[generalTolerance,roughness]，缺项报 TECH_REQ_TEMPLATE_INVALID（allowIncomplete=true 可放行）。'
      + '已有含“技术要求”的注释时默认报 TECH_NOTE_EXISTS，replaceExisting=true 先删旧再写（幂等）。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['render', 'write', 'check', 'list', 'delete'],
          description: 'write（默认）/ render / check / list / delete',
        },
        template: { type: 'string', description: '技术要求模板：general（默认）/ machining' },
        generalTolerance: { type: 'string', description: '未注公差说明，如 GB/T 1804-m' },
        roughness: { type: 'string', description: '未注表面粗糙度，如 Ra 12.5' },
        edges: { type: 'string', description: '未注倒角/圆角合并说明（优先于 chamfer/fillet）' },
        chamfer: { type: 'string', description: '未注倒角，如 C1' },
        fillet: { type: 'string', description: '未注圆角，如 R2~R3' },
        heatTreatment: { type: 'string', description: '热处理说明' },
        surfaceTreatment: { type: 'string', description: '表面处理说明' },
        hardness: { type: 'string', description: '硬度要求，如 45~50 HRC' },
        material: { type: 'string', description: '材料说明' },
        custom: {
          type: 'array',
          items: { type: 'string' },
          description: '自定义技术要求条目数组',
        },
        required: {
          type: 'array',
          items: { type: 'string' },
          description: '必填字段数组，默认 ["generalTolerance","roughness"]',
        },
        numbering: { type: 'boolean', description: '是否自动编号，默认 true' },
        start: { type: 'integer', description: '编号起始值，默认 1' },
        spec: { type: 'object', description: '也可整体传 spec 对象（同上述字段）' },
        positionMm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 2,
          maxItems: 2,
          description: 'write 文本块落点 [x,y]（图纸 mm，必填）',
        },
        charHeightMm: { type: 'number', description: 'write 注释字高 mm，默认 3.0' },
        view: { type: 'string', description: 'write 激活的模型视图名，省略取第一个模型视图' },
        noteName: { type: 'string', description: '指定注释名（write 查旧/delete 精确删）' },
        replaceExisting: {
          type: 'boolean',
          description: 'write 时已有含“技术要求”的注释则先删旧再写，默认 false',
        },
        allowIncomplete: { type: 'boolean', description: '模板 required 校验失败仍写入，默认 false' },
        allowEmpty: { type: 'boolean', description: '模板为空仍写入，默认 false' },
        notes: { description: 'check 时直接给文本（字符串或字符串数组）；省略从工程图回读' },
        expected: { description: 'check 时显式期望文本；省略用 spec 渲染结果' },
        doc: { type: 'string', description: '目标图纸名或路径，留空用当前活动文档' },
      },
      required: [],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const r = await call('drawing_tech_requirements', args, exec)
        if (r.action === 'render') {
          const t = r.technicalRequirements || {}
          return { text: [`模板 ${t.template || 'general'}（${t.status || '?'}）`, t.text || ''].join('\n') }
        }
        if (r.action === 'list') {
          const rows = r.notes || []
          if (!rows.length) return { text: '当前图纸没有注释' }
          const lines = [`图面注释 ${rows.length} 条（技术要求 ${r.technicalCount ?? 0} 条）：`]
          for (const n of rows.slice(0, 16)) {
            const first = String(n.text || '').split(/\r?\n/)[0]
            lines.push(`  ${n.name} [${n.view || '?'}] ${first.slice(0, 60)}`)
          }
          return { text: lines.join('\n') }
        }
        if (r.action === 'delete') {
          const removed = r.removed || []
          return { text: removed.length ? `已删除注释：${removed.join('、')}` : '没有匹配的技术要求注释' }
        }
        if (r.action === 'check') {
          const rb = r.readback
          const ck = r.technicalRequirementsCheck || {}
          const lines = [`技术要求检查：${r.status || ck.status || '?'}`]
          if (rb) {
            lines.push(`  回读逐行比对：${rb.matched ? '一致' : '不一致'}（缺 ${(rb.missing || []).length} / 多 ${(rb.extra || []).length}）`)
            for (const m of (rb.missing || []).slice(0, 5)) lines.push(`  缺：${m}`)
            for (const x of (rb.extra || []).slice(0, 5)) lines.push(`  多：${x}`)
          }
          lines.push(`  必填项：${Object.entries(ck.checks || {}).map(([k, v]) => `${k}=${v ? '有' : '缺'}`).join('，') || '无'}`)
          return { text: lines.join('\n') }
        }
        const lines = [
          `技术要求已写入 ${r.name}（视图 ${r.view || '?'}，${r.expectedLines?.length ?? 0} 行，字高 ${r.charHeightMm ?? '?'} mm）`,
          `  回读逐行比对：${r.matched ? '一致' : '不一致'}（模板 ${r.template || 'general'}/${r.templateStatus || '?'}）`,
        ]
        if (Array.isArray(r.replaced) && r.replaced.length) lines.push(`  已替换旧注释：${r.replaced.join('、')}`)
        for (const i of (r.issues || []).slice(0, 5)) lines.push(`  提醒：${i.message || i.code}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

export function makeDrawingEnhanceTools({ call }) {
  return [
    makeTitleTool({ call }),
    makeAnnotateTool({ call }),
    makeSectionTool({ call }),
    makeExportTool({ call }),
    makeTechRequirementsTool({ call }),
    makeReviewTool({ call }),
  ]
}
