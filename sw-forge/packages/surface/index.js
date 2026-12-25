/**
 * sw-forge-surface —— 曲面。
 *
 * 八个工具：旋转面、扫描面、放样面、填充面、边界曲面、缝合、加厚、剪裁。
 * Python 那半边不在这里，在 py/ops_surface.py，由核心包的 forge_server 加载。
 *
 * 依赖：sw-forge 核心包必须先装并启用——它起 Python 进程、按住那条通道。
 * 只装本包的话，工具会出现但一调用就返回 BRIDGE_MISSING。
 */

import z from '@deepseek-ai/schemastery'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { allTools } from './lib/registry.js'
import { addOpsDir, makeCall } from './lib/link.js'
import { makeSurfaceTools } from './lib/tools/surface.js'

export const name = 'sw-forge-surface'

const HERE = dirname(fileURLToPath(import.meta.url))

export const Config = z.object({
  /** 单次调用最久等多久（秒）。曲面计算比拉伸慢，给宽一点。 */
  timeoutSec: z.natural().min(10).max(900).default(180),
})

const GUIDE = [
  'SOLIDWORKS 曲面（sw_surf_*）。',
  '工具功能：sw_surf_revolve 旋转曲面；sw_surf_sweep 扫描曲面；sw_surf_loft 放样曲面（支持语义选择器/选择组）；sw_surf_fill 填充曲面（支持 Options/分辨率/曲率控制）；sw_surf_net_blend 边界曲面；sw_surf_knit 缝合曲面；sw_surf_thicken 曲面加厚成实体；sw_surf_trim 曲面剪裁（支持自动交叉曲线、Remove/Keep selections 点坐标选片、Split all + Natural）。',
].join('\n')

/**
 * @param {import('@deepseek-ai/cordis').Context} ctx
 * @param {ReturnType<typeof Config>} config
 */
export async function apply(ctx, config) {
  const logger = ctx.logger

  // 先登记 py 目录：核心包可能是先起的，也可能是后起的，
  // 两边都用 sys.modules 的同一个数组，谁先谁后都不会丢。
  const opDir = join(HERE, 'py')
  addOpsDir(opDir)

  const call = makeCall(config.timeoutSec)
  const tools = makeSurfaceTools({ call })

  ctx.inject(['tools'], (toolCtx) => {
    for (const tool of tools) {
      toolCtx.effect(() => toolCtx.tools.register(tool), `sw-forge-surface: ${tool.name}`)
    }
    logger.info(`sw-forge-surface 已注册 ${allTools().length} 个工具: ${allTools().map((t) => t.name).join(', ')}`)
  })

  ctx.inject(['systemPrompt'], (promptCtx) => {
    promptCtx.systemPrompt.section({
      name: 'sw-forge-surface',
      order: promptCtx.systemPrompt.getSectionOrder('MCP_SERVERS'),
      interpolate: false,
      text: GUIDE,
    })
  })
}