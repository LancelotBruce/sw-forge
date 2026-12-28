/**
 * sw-forge-mesh —— 网格与逆向。
 *
 * 四个工具：STL 导入、网格统计、网格拟合曲面、偏差核对。
 * Python 那半边在 py/ops_mesh.py，由核心包的 forge_server 加载。
 *
 * 依赖：sw-forge 核心包必须先装并启用。
 */

import z from '@deepseek-ai/schemastery'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { allTools } from './lib/registry.js'
import { addOpsDir, makeCall } from './lib/link.js'
import { makeMeshTools } from './lib/tools/mesh.js'
import { makeReverseTools } from './lib/tools/reverse.js'

export const name = 'sw-forge-mesh'

const HERE = dirname(fileURLToPath(import.meta.url))

export const Config = z.object({
  /** 网格拟合慢，默认给到 5 分钟。 */
  timeoutSec: z.natural().min(10).max(900).default(300),
})

const GUIDE = [
  'SOLIDWORKS 网格与 STL（sw_mesh_*）。',
  '工具功能：sw_mesh_import 导入 STL；sw_mesh_info 读 STL 统计与包围盒；sw_mesh_compare 比对 STL 与实体包围盒。',
  '逆向分析（纯离线）：sw_mesh_components 拆件统计；sw_mesh_slice 任意平面切片；sw_mesh_tooth_profile 切片齿形参数识别（内外齿/FFT齿数/齿顶齿根/节圆模数/渐开线压力角/双截面螺旋角）；sw_mesh_views 三视图出图；sw_mesh_shape_compare 三视图轮廓 IoU + 高度场差异对比；sw_mesh_convert 多格式网格转 STL/3MF（支持 OBJ/PLY/OFF/GLB/glTF，写后回读校验）。',
].join('\n')

/**
 * @param {import('@deepseek-ai/cordis').Context} ctx
 * @param {ReturnType<typeof Config>} config
 */
export async function apply(ctx, config) {
  const logger = ctx.logger
  addOpsDir(join(HERE, 'py'))

  const call = makeCall(config.timeoutSec)
  const tools = [...makeMeshTools({ call }), ...makeReverseTools({ call })]

  ctx.inject(['tools'], (toolCtx) => {
    for (const tool of tools) {
      toolCtx.effect(() => toolCtx.tools.register(tool), `sw-forge-mesh: ${tool.name}`)
    }
    logger.info(`sw-forge-mesh 已注册 ${allTools().length} 个工具: ${allTools().map((t) => t.name).join(', ')}`)
  })

  ctx.inject(['systemPrompt'], (promptCtx) => {
    promptCtx.systemPrompt.section({
      name: 'sw-forge-mesh',
      order: promptCtx.systemPrompt.getSectionOrder('MCP_SERVERS'),
      interpolate: false,
      text: GUIDE,
    })
  })
}