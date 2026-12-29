/**
 * BOM 明细表：sw_dwg_bom（插表）/ sw_dwg_read_bom（读表）。
 *
 * 口径来自 2026-12-13 实机探针（work\probe_bom_api.py + probe_bom_fix*.py）：
 *   - InsertBomTable4 是 10 参，少传即"非选择性的参数"；返回 BomTableAnnotation。
 *   - BomType：PartsOnly=1 / TopLevelOnly=2 / Indented=3；**2 在本机出空表**，故 top 直接拒绝。
 *   - GB 模板 8 列，其中「材料」列底层绑的是英文 Material。
 *   - 表头在最后一行，数据自下而上、序号 1 贴着表头上方 —— 读的时候要按序号正过来。
 *   - gb_a2 图纸格式自带 BOM 锚点，落在 (584,66) mm 标题栏正上方。
 *   - 自动球标要求该图纸只有一张 BOM，否则只给一个 `*`。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const DOC = {
  type: 'string',
  description: '工程图文档的标题或路径。省略时用当前活动文档（必须是 .SLDDRW）。',
}

function where(d) {
  const at = d.useAnchorPoint
    ? `锚点 ${d.anchor}`
    : `坐标 ${d.atMm?.[0]},${d.atMm?.[1]} mm`
  const sheet = d.sheet ? `图纸 ${d.sheet} / ` : ''
  return `${d.drawing} / ${sheet}视图 ${d.view} / ${d.bomTypeName} / ${at}`
}

export function makeBomTools({ call }) {
  return [
    defineTool({
      name: 'sw_dwg_bom',
      description:
        '在工程图视图上插入 BOM 明细表（默认 GB 模板 gb-bom-material，默认仅零件、右下角锚点）。'
        + '锚点落点由图纸格式决定（gb_a2 在标题栏正上方），不用算坐标；要手动摆就 useAnchorPoint=false 给 xMm/yMm：实测 xMm 是表格**右边界**、yMm 是**底边**，表格向左上方展开（不是左下角；A3 下 xMm≈220 可让表停在图框内）。'
        + 'TopLevelOnly(2) 在本机只会产出空表，传 top 会直接报错而不是插一张空表。'
        + 'autoBalloon=true 可顺手生成零件序号，但该图纸必须只有一张 BOM 表。',
      parameters: {
        type: 'object',
        properties: {
          doc: DOC,
          view: {
            type: 'string',
            description: '把表挂到哪个视图（视图名）。省略 = 图纸里第一个模型视图。',
          },
          sheet: {
            type: 'string',
            description: '插到哪张图纸（名字，如「图纸2」）。省略 = 当前图纸；会给这张图纸先 ActivateSheet。',
          },
          bomType: {
            type: 'string',
            enum: ['parts', 'top', 'indented'],
            description: 'parts=仅零件(1，默认) / indented=缩进(3) / top=仅顶层(2，本机出空表，会被拒绝)。',
          },
          template: {
            type: 'string',
            description: 'BOM 表模板（.sldbomtbt）全路径。省略 = SolidWorks 安装目录 lang\\chinese-simplified\\gb-bom-material.sldbomtbt（SW_FORGE_BOM_TEMPLATE_DIR 可覆盖）',
          },
          useAnchorPoint: {
            type: 'boolean',
            description: '是否用图纸格式自带的 BOM 锚点定位。默认 true（gb_a2 落在标题栏正上方）。',
          },
          anchor: {
            type: 'string',
            enum: ['top_left', 'top_right', 'bottom_left', 'bottom_right'],
            description: '锚点类型，默认 bottom_right。注意：gb_a2 图纸格式只定义了一个锚点，四种值落点相同。',
          },
          xMm: { type: 'number', description: 'useAnchorPoint=false 时的表格右边界 X（mm）；表格向左展开。' },
          yMm: { type: 'number', description: 'useAnchorPoint=false 时的表格底边 Y（mm）；表格向上展开。' },
          anchorCorner: {
            type: 'string',
            enum: ['rightBottom', 'leftBottom'],
            description: 'xMm 的锚定语义：rightBottom（默认）=xMm 是右边界；leftBottom=xMm 是左边界，工具自动量列宽并按右边界重插。',
          },
          autoBalloon: {
            type: 'boolean',
            description: '插完是否自动生成零件序号。默认 false；该图纸已有别的 BOM 表时会拒绝。',
          },
          balloonLayout: {
            type: 'number',
            description: '球标布局：1 方框(默认) / 2 圆 / 3 上 / 4 下 / 5 右 / 6 左。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('dwg_bom', args, exec)
          const lines = [
            `明细表已插入：${where(d)}`,
            ...(d.anchorCorner ? ['  坐标口径：xMm=右边界 / yMm=底边（向左上方展开）'] : []),
            ...(d.tableWidthMm != null ? [`  表宽 ${d.tableWidthMm} mm（xMm 口径=${d.anchorCorner || 'anchor'}）`] : []),
            `  ${d.rowCount} 行 × ${d.columnCount} 列，组件 ${d.components ?? '?'} 个`
              + `${d.positionMm ? `，落点 (${d.positionMm[0]}, ${d.positionMm[1]}) mm` : ''}`,
            `  列：${(d.headers ?? []).join(' / ')}`,
          ]
          const bound = (d.columns ?? []).filter((c) => c.customProp)
          if (bound.length > 0) {
            lines.push(`  列绑定属性：${bound.map((c) => `${c.header}→${c.customProp}`).join('、')}`)
          }
          if (d.balloons) {
            lines.push(`  零件序号：${d.balloons.count} 个（${(d.balloons.texts ?? []).join(', ')}）`)
          }
          if (d.anchorNote) lines.push(`  注意：${d.anchorNote}`)
          lines.push('表头在最后一行（GB 版式），数据行按序号正序可用 sw_dwg_read_bom 读取。')
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_dwg_read_bom',
      description:
        '读工程图里已有的 BOM 表，返回 headers / rows / items。'
        + '走特征树枚举，所以不依赖插表时的返回对象：关掉工程图再打开也照样读得到。'
        + '会自动判断表头在顶行还是底行（GB 模板在底行），并把数据行按序号正序排好。'
        + '每张表都带 sheet 字段（靠表注解的 Owner 认图纸）；传 sheet 就只返回那张图纸上的表。',
      parameters: {
        type: 'object',
        properties: {
          doc: DOC,
          feature: {
            type: 'string',
            description: '只读某张表（特征名，如「材料明细表1」，支持部分匹配）。省略 = 读全部。',
          },
          sheet: {
            type: 'string',
            description: '只读哪张图纸上的表（如「图纸2」）。省略 = 全部图纸的表都读。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('dwg_read_bom', args, exec)
          const tables = d.tables ?? []
          const scope = d.sheetFilter ? `图纸 ${d.sheetFilter}` : '全部图纸'
          const lines = [`${d.drawing}：${scope} 共 ${tables.length} 张明细表`]
          for (const t of tables) {
            const at = t.positionMm ? ` @(${t.positionMm[0]},${t.positionMm[1]})` : ''
            lines.push(
              `  ${t.featureName}（${t.sheet ?? '?'}）：${(t.items ?? []).length} 行数据 × ${t.columnCount} 列`
                + `，表头在${t.headerRow === 'top' ? '顶行' : '底行'}${at}`,
            )
            for (const it of t.items ?? []) {
              const parts = []
              for (const [k, v] of Object.entries(it)) {
                if (k === 'material') continue
                parts.push(`${k}=${v}`)
              }
              lines.push(`    ${parts.join('  ')}`)
            }
          }
          if ((d.skipped ?? []).length > 0) {
            lines.push(`  已按 sheet 过滤掉 ${d.skipped.length} 张别的图纸的表`)
          }
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_dwg_balloon',
      description:
        '手工补一个 BOM 零件序号球标（AutoBalloon5 漏项时用）。需要给实体选择器 target：'
        + '{"index":n} / {"entityId":i} / {"pointMm":[圆心x,圆心y],"radiusMm":r}；posMm 可指定球标落点。'
        + '建后回读球标文本与位置。',
      parameters: {
        type: 'object',
        properties: {
          doc: DOC,
          view: { type: 'string', description: '目标视图名；省略 = 第一个模型视图（建议选能看到该零件的视图）。' },
          target: {
            type: 'object',
            description: '实体选择器，字段同 sw_dwg_dimension 的 a/b：index/entityId/pointMm/radiusMm/type/tolMm。',
          },
          posMm: { type: 'array', items: { type: 'number' }, description: '可选球标落点 [x,y]（图纸 mm）。' },
          style: { type: 'number', description: '球标样式，默认 1。' },
          size: { type: 'number', description: '球标大小，默认 1。' },
        },
        required: ['target'],
        additionalProperties: true,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('dwg_balloon', args, exec)
          return { text: `已补球标：视图 ${d.view}，文本 ${d.text ?? '?'}，位置 ${(d.positionMm ?? []).join(',')} mm` }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}
