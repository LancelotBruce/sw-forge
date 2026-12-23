/**
 * sw-forge-analysis —— 可制造性分析与设计校验工具包。
 *
 * 当前承载：sw_forge_dfm_review / sw_forge_dfm_profiles（工艺自检与内置档位）。
 * 后续干涉、质量/体积核对、拔模/壁厚检查、校验规则等分析类工具优先落在这里。
 * Python 那半边在 py/ops_dfm.py + py/dfm/，由核心包的 forge_server 加载。
 *
 * 依赖：sw-forge 核心包必须先装并启用——它起 Python 进程、按住那条通道。
 */

import z from '@deepseek-ai/schemastery'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { allTools } from './lib/registry.js'
import { addOpsDir, makeCall } from './lib/link.js'
import { makeDfmTools } from './lib/tools/dfm.js'
import { makeReferenceTools } from './lib/tools/reference.js'

export const name = 'sw-forge-analysis'

const HERE = dirname(fileURLToPath(import.meta.url))

export const Config = z.object({
  /** 单次调用最久等多久（秒）。DFM 复查偶尔慢，给 3 分钟。 */
  timeoutSec: z.natural().min(10).max(900).default(180),
})

const GUIDE = [
  'SW 可制造性分析与设计校验（sw_forge_dfm_*）。',
  '工具功能：sw_forge_dfm_review 按工艺档位检查壁厚、成型空间、悬垂角、孔径等阈值，返回 pass/warning/fail 清单；sw_forge_dfm_profiles 列出内置工艺档位。',
  'sw_reference_check 是通用参考核验：目标网格 × 任意参考集合（STL/3MF 自动量化三视图投影/高度场/包围盒；图片、图纸、文档、CAD 原生登记 unverified），阈值软配置、默认不阻断。',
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
  const tools = [...makeDfmTools({ call }), ...makeReferenceTools({ call })]

  ctx.inject(['tools'], (toolCtx) => {
    for (const tool of tools) {
      toolCtx.effect(() => toolCtx.tools.register(tool), `sw-forge-analysis: ${tool.name}`)
    }
    logger.info(`sw-forge-analysis 已注册 ${allTools().length} 个工具: ${allTools().map((t) => t.name).join(', ')}`)
  })

  ctx.inject(['systemPrompt'], (promptCtx) => {
    promptCtx.systemPrompt.section({
      name: 'sw-forge-analysis',
      order: promptCtx.systemPrompt.getSectionOrder('MCP_SERVERS'),
      interpolate: false,
      text: GUIDE,
    })
  })
}