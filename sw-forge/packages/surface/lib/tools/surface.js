/**
 * 曲面的六个工具。
 *
 * 共同前提（都写进 description，模型不用猜）：
 *   1. SolidWorks 已经开着，并且活动文档是一个零件。
 *   2. 草图已经存在，名字要精确（Sketch1、Sketch2……）。
 *   3. 只传名字，不传坐标——这些特征都是"先选中再调用"，
 *      按名字选比按射线找面稳得多，因为草图有确定名字，面没有。
 *
 * 角度单位一律 mm / 度；但传给 SW 的角度参数在 Python 侧转成弧度，
 * 模型只需要给度数（圆周阵列 Spacing 那个"其实是弧度"的坑在这里已经包住了）。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure, round } from './common.js'

function describe(d) {
  const lines = []
  if (d.feature) lines.push(`特征: ${d.feature}`)
  if (d.bodyType) lines.push(`实体类型: ${d.bodyType}`)
  if (d.bodies !== undefined) lines.push(`曲面体: ${d.bodies} 个`)
  if (d.volumeMm3 !== undefined) lines.push(`体积: ${round(d.volumeMm3)} mm³`)
  if (d.areaMm2 !== undefined) lines.push(`面积: ${round(d.areaMm2)} mm²`)
  if (d.faces !== undefined) lines.push(`面数: ${d.faces}`)
  if (d.note) lines.push(d.note)
  return lines.join('\n') || '完成'
}

const docProp = {
  doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
}

export function makeSurfaceTools({ call }) {
  const tools = []

  tools.push(defineTool({
    name: 'sw_surf_revolve',
    description: '轮廓绕轴旋转成曲面。',
    parameters: {
      type: 'object',
      properties: {
        sketch: { type: 'string', description: '轮廓草图名，例如 Sketch2' },
        angle: { type: 'number', description: '旋转角度，度。默认 360' },
        axis: { type: 'string', description: '回转轴的名字（轴或直边）。留空则用草图中心线' },
        reverse: { type: 'boolean', description: '反向旋转' },
        revType: {
          type: 'string',
          enum: ['one', 'mid', 'two'],
          description: 'one=单向（默认），mid=两侧对称（角度按单边算），two=双向',
        },
        ...docProp,
      },
      required: ['sketch'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_revolve', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_sweep',
    description: '轮廓沿路径扫出曲面。',
    parameters: {
      type: 'object',
      properties: {
        profile: { type: 'string', description: '轮廓草图名' },
        path: { type: 'string', description: '路径草图名' },
        twist: { type: 'number', description: '扭转角度，度。默认 0' },
        circularProfile: { type: 'boolean', description: '用圆形轮廓（不需要轮廓草图），默认 false' },
        diameter: { type: 'number', description: 'circularProfile=true 时的直径，mm' },
        ...docProp,
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_sweep', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_loft',
    description: '多张轮廓依次放样成曲面。',
    parameters: {
      type: 'object',
      properties: {
        profiles: {
          type: 'array',
          items: { type: 'string' },
          minItems: 2,
          description: '轮廓草图名，按放样顺序',
        },
        guides: {
          type: 'array',
          items: { type: 'string' },
          description: '引导线草图名，可选',
        },
        closed: { type: 'boolean', description: '首尾相接成闭环放样' },
        ...docProp,
      },
      required: ['profiles'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_loft', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_fill',
    description: '用闭合边界补成一张曲面。',
    parameters: {
      type: 'object',
      properties: {
        boundaries: {
          type: 'array',
          items: { type: 'string' },
          description: '构成闭合边界的边或曲线名，可选',
        },
        resolution: { type: 'integer', description: '曲面分辨率，默认 32' },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_fill', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_knit',
    description: '把多张曲面缝合成一张或缝成实体。',
    parameters: {
      type: 'object',
      properties: {
        bodies: {
          type: 'array',
          items: { type: 'string' },
          description: '要缝的曲面体名，可选；留空表示全部曲面体',
        },
        formSolid: { type: 'boolean', description: '是否尝试形成实体，默认 true' },
        tolerance: { type: 'number', description: '缝合公差 mm，默认 0.01' },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_stitch', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_thicken',
    description: '给曲面加厚成实体。',
    parameters: {
      type: 'object',
      properties: {
        thickness: { type: 'number', description: '厚度 mm，必须为正' },
        direction: {
          type: 'string',
          enum: ['side1', 'side2', 'both'],
          description: 'side1=沿法向一侧（默认），side2=反向，both=两侧各一半',
        },
        bodies: {
          type: 'array',
          items: { type: 'string' },
          description: '要加厚的曲面体名；留空用当前选择集',
        },
        merge: { type: 'boolean', description: '与已有实体合并，默认 false' },
        ...docProp,
      },
      required: ['thickness'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_thicken', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  return tools
}