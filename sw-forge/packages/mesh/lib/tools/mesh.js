/**
 * 网格与逆向的四个工具。
 *
 * 这块的核心事实（写在 description 里，因为模型必须先知道才不会乱试）：
 *   SW2024 把 STL 导入表示成 MacroFeature，GetBodies2 拿不到 body——
 *   凡是"导入后再从 SW 里取网格体"的路径在本机都不可用。
 *   所以 sw_mesh_info / sw_mesh_compare 不靠 SW 取网格体，而是**纯 Python
 *   直接解 STL 文件**（面数、顶点数、包围盒）——依赖从"SW 版本行为"换成
 *   "文件格式"，任何 SW 版本都成立。SW 那边只负责给目标实体的包围盒。
 *
 *   sw_mesh_to_surface 已封存：SurfaceFromMesh 在 SW2024 所有参数组合
 *   返回 -1，这条路径需要 SW2022 及以下版本。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure, round } from './common.js'

function fmtBox(box) {
  if (!box) return ''
  return `X ${round(box[0])}~${round(box[3])} / Y ${round(box[1])}~${round(box[4])} / Z ${round(box[2])}~${round(box[5])}`
}

export function makeMeshTools({ call }) {
  const tools = []

  tools.push(defineTool({
    name: 'sw_mesh_import',
    description: '把 STL 导入成零件体。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: 'STL 文件绝对路径' },
        modelType: {
          type: 'string',
          enum: ['solid', 'surface', 'graphics'],
          description: '导入为哪种体，默认 solid',
        },
        unit: {
          type: 'string',
          enum: ['mm', 'cm', 'm', 'inch'],
          description: 'STL 里数字的单位，默认 mm。单位选错会导致模型放大或缩小 1000 倍',
        },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_import', args, exec)
        const lines = [
          `已导入: ${d.path}`,
          `文档: ${d.title ?? '?'}`,
          `网格体: ${d.meshBodies ?? 0} 个，三角面合计 ${d.facets ?? 0}`,
        ]
        if (d.box) lines.push(`包围盒: ${fmtBox(d.box)}`)
        if (d.note) lines.push(d.note)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_mesh_info',
    description: '读 STL 的格式、面数、顶点数和包围盒。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: 'STL 文件绝对路径' },
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_info', args, exec)
        const lines = [
          `STL: ${d.path}`,
          `格式: ${d.format}，三角面 ${d.facets}，顶点 ${d.vertices}`,
        ]
        if (d.box) lines.push(`包围盒: ${fmtBox(d.box)}`)
        if (d.solidBodies !== undefined) lines.push(`活动文档实体: ${d.solidBodies} 个`)
        if (d.solidBox) lines.push(`实体包围盒: ${fmtBox(d.solidBox)}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_mesh_compare',
    description: '比对 STL 与实体的包围盒偏差。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: 'STL 文件绝对路径' },
        tolerance: { type: 'number', description: '允许偏差 mm，默认 0.5' },
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_compare', args, exec)
        const lines = []
        if (d.meshBox) lines.push(`STL 包围盒: ${fmtBox(d.meshBox)}`)
        if (d.solidBox) lines.push(`实体包围盒: ${fmtBox(d.solidBox)}`)
        if (d.delta) {
          lines.push(`尺寸差: ΔX ${round(d.delta[0])} / ΔY ${round(d.delta[1])} / ΔZ ${round(d.delta[2])} mm`)
        }
        lines.push(d.withinTolerance ? '偏差在容差内。' : `偏差超过容差 ${d.tolerance} mm，模型尺寸对不上。`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  return tools
}