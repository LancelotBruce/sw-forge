/**
 * sw-forge-drawing —— 工程图、国标查表与明细表/BOM。
 *
 * 工具：sw_dwg_view / sw_dwg_title / sw_dwg_annotate / sw_dwg_section /
 * sw_dwg_export / sw_dwg_pick / sw_dwg_dimension / sw_dwg_dimensions /
 * sw_dwg_tolerance / sw_dwg_roughness / sw_dwg_datum / sw_dwg_gtol / sw_dwg_bom / sw_dwg_read_bom / sw_dwg_sheet /
 * sw_dwg_detail_view / sw_gb_lookup / sw_dwg_check / sw_dwg_review。
 * Python 那半边在 py/ops_*.py，由核心包的 forge_server 加载。
 *
 * 依赖：sw-forge 核心包必须先装并启用——它起 Python 进程、按住那条通道。
 * 只装本包的话，工具会出现但一调用就返回 BRIDGE_MISSING。
 */

import z from './lib/schema.js'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { allTools } from './lib/registry.js'
import { addOpsDir, makeCall } from './lib/link.js'
import { makeDrawingTool, makeDrawingEnhanceTools } from './lib/tools/drawing.js'
import { makeBomTools } from './lib/tools/bom.js'
import { makeSheetTools } from './lib/tools/dwg_sheet.js'
import { makeDetailTools } from './lib/tools/dwg_detail.js'
import { makeDrawingDimTools } from './lib/tools/drawing_dim.js'
import { makeGbTools } from './lib/tools/gb.js'

export const name = 'sw-forge-drawing'

const HERE = dirname(fileURLToPath(import.meta.url))

export const Config = z.object({
  /** 单次调用最久等多久（秒）。工程图导出偶尔慢，给 3 分钟。 */
  timeoutSec: z.natural().min(10).max(900).default(180),
})

const GUIDE = [
  'SW 工程图、国标查表与明细表（sw_dwg_* / sw_gb_lookup）。',
  '工具功能：sw_dwg_view 把已存盘模型投影成标准视图；sw_dwg_title 写标题栏与图纸比例；sw_dwg_annotate 导入模型尺寸（可合并同径孔）；sw_dwg_section 建剖视图；sw_dwg_export 导出工程图 DXF/DWG；sw_dwg_pick 拾取视图内可标注实体；sw_dwg_dimension 建一条驱动尺寸；sw_dwg_dimensions 列/删/移已有尺寸；sw_dwg_tolerance 给已有尺寸写/读/清除尺寸公差或配合代号（Ø30H7/g6、Ø20±0.05，写后回读校验，fit 附 GB/T 1800.2 极限偏差）；sw_dwg_roughness 创建/读取/删除原生表面粗糙度符号（挂边或独立）；sw_dwg_datum 创建/读取/删除基准 A/B/C 标签（可选方框/国标圆圈样式）；sw_dwg_gtol 创建/读取/删除原生形位公差框（GtolFrame XML，挂边回读附着与位置）；sw_dwg_bom 在装配工程图插 GB 明细表；sw_dwg_read_bom 读回明细表；sw_dwg_balloon 手工补球标；sw_dwg_sheet 列/新建/切换图纸；sw_dwg_detail_view 建局部放大图；sw_gb_lookup 查公差带与键槽；sw_dwg_check 核查标注文本国标；sw_dwg_review 只读图面自检（比例/越界/原始 token/模型尺寸导入）。',
].join('\n')

/**
 * @param {object} ctx
 * @param {ReturnType<typeof Config>} config
 */
export async function apply(ctx, config) {
  const logger = ctx.logger

  const opDir = join(HERE, 'py')
  addOpsDir(opDir)

  const call = makeCall(config.timeoutSec)
  const tools = [
    makeDrawingTool({ call }),
    ...makeDrawingEnhanceTools({ call }),
    ...makeBomTools({ call }),
    ...makeSheetTools({ call }),
    ...makeDetailTools({ call }),
    ...makeDrawingDimTools({ call }),
    ...makeGbTools({ call }),
  ]

  ctx.inject(['tools'], (toolCtx) => {
    for (const tool of tools) {
      toolCtx.effect(() => toolCtx.tools.register(tool), `sw-forge-drawing: ${tool.name}`)
    }
    logger.info(`sw-forge-drawing 已注册 ${allTools().length} 个工具: ${allTools().map((t) => t.name).join(', ')}`)
  })

  ctx.inject(['systemPrompt'], (promptCtx) => {
    promptCtx.systemPrompt.section({
      name: 'sw-forge-drawing',
      order: promptCtx.systemPrompt.getSectionOrder('MCP_SERVERS'),
      interpolate: false,
      text: GUIDE,
    })
  })
}