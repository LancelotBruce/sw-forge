/**
 * sw-forge-sheetmetal —— 钣金工具包。
 *
 * 当前承载：sw_forge_sheet_metal（info / base_flange / hem / flatten / fold）。
 * 后续钣金展开、折弯表、切口/释放槽等工具优先落在这里，不再塞回 core。
 * Python 那半边在 py/ops_sheetmetal.py，由核心包的 forge_server 加载。
 *
 * 依赖：sw-forge 核心包必须先装并启用——它起 Python 进程、按住那条通道。
 */

import z from '@deepseek-ai/schemastery'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { allTools } from './lib/registry.js'
import { addOpsDir, makeCall } from './lib/link.js'
import { makeSheetMetalTools } from './lib/tools/sheet_metal.js'

export const name = 'sw-forge-sheetmetal'

const HERE = dirname(fileURLToPath(import.meta.url))

export const Config = z.object({
  /** 单次调用最久等多久（秒）。钣金展开偶尔慢，给 3 分钟。 */
  timeoutSec: z.natural().min(10).max(900).default(180),
})

const GUIDE = [
  'SW 钣金（sw_forge_sheet_metal）。',
  '工具功能：sw_forge_sheet_metal 读钣金参数（info）、从封闭草图建基体法兰（base_flange）、沿边建褶边（hem，open/closed/teardrop/rolled/double）、展开（flatten）与折回（fold）。',
].join('\n')

/**
 * @param {import('@deepseek-ai/cordis').Context} ctx
 * @param {ReturnType<typeof Config>} config
 */
export async function apply(ctx, config) {
  const logger = ctx.logger

  const opDir = join(HERE, 'py')
  addOpsDir(opDir)

  const call = makeCall(config.timeoutSec)
  const tools = makeSheetMetalTools({ call })

  ctx.inject(['tools'], (toolCtx) => {
    for (const tool of tools) {
      toolCtx.effect(() => toolCtx.tools.register(tool), `sw-forge-sheetmetal: ${tool.name}`)
    }
    logger.info(`sw-forge-sheetmetal 已注册 ${allTools().length} 个工具: ${allTools().map((t) => t.name).join(', ')}`)
  })

  ctx.inject(['systemPrompt'], (promptCtx) => {
    promptCtx.systemPrompt.section({
      name: 'sw-forge-sheetmetal',
      order: promptCtx.systemPrompt.getSectionOrder('MCP_SERVERS'),
      interpolate: false,
      text: GUIDE,
    })
  })
}