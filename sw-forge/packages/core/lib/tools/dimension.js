/**
 * sw_forge_dimension：草图尺寸标注 + 核对（补齐清单 2.2，2026-12-09 可标注版）。
 *
 * 能写了：社区 skill（solidworks-automation-skill/scripts/sw_part.py
 * auto_dimension_sketch）的基准线法在本机验证成立——垂直线 mark=2、水平线 mark=4，
 * 再调 ISketch.AutoDimension2(1,1,-1,1,-1)，rv=0、~0.1 s 生成 D1@草图1。
 * 死锁的根因是"没选基准线"：不带 mark 直接 AutoDimension / AddDimension2 仍会卡死，
 * 本工具绝不走那两条路径。
 * 限制：一次调用只出 1 个基准尺寸（第二方向 SW 判已完成不新增），需手工补。
 *
 * seg_a / seg_b 都是模型空间 [x,y,z] mm 的两个端点，用来指定基准线（方向不符自动交换）。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const SEG = {
  type: 'array',
  minItems: 2,
  maxItems: 2,
  description: '两个端点 [x,y,z]（模型空间 mm）',
  items: {
    type: 'array',
    items: { type: 'number' },
    minItems: 3,
    maxItems: 3,
  },
}

const mm = (v) => (Number.isFinite(Number(v)) ? Number(v).toFixed(3) : String(v))

export function makeDimensionTool({ call }) {
  return defineTool({
    name: 'sw_forge_dimension',
    description: '在草图上标注基准尺寸并读回尺寸值。',
    parameters: {
      type: 'object',
      properties: {
        seg_a: SEG,
        seg_b: SEG,
        expect_mm: { type: 'number', description: '期望尺寸值（mm），与段长或净间隙之一相符即通过' },
        annotate: { type: 'boolean', description: '是否执行自动标注，默认 true；false 则只读核对' },
        sketch: { type: 'string', description: '要标注的草图名（可写部分名字），留空用零件里的第一张草图' },
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      required: ['seg_a', 'seg_b'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('dimension', args, exec)
        const m = d.measured || {}
        const lines = [`草图「${d.sketch}」尺寸`]

        const mark = d.mark || {}
        const created = d.created || []
        if (mark.attempted) {
          if (mark.ok && created.length) {
            lines.push(`  自动标注成功（AutoDimension2 rv=0），新增 ${created.length} 个尺寸：`)
            for (const it of created) lines.push(`    ${it.name} = ${mm(it.value_mm)} mm`)
          } else if (mark.ok) {
            lines.push('  自动标注 rv=0，但没有新增尺寸（该草图已标注过）')
          } else {
            lines.push(`  自动标注未成功：${mark.code || '未知原因'}${mark.return_code != null ? `（rv=${mark.return_code}）` : ''}`)
          }
        }

        lines.push(`  seg_a 长 ${mm(m.a_len_mm)} mm ／ seg_b 长 ${mm(m.b_len_mm)} mm`)
        lines.push(`  X 净间隙 ${mm(m.x_gap_mm)} mm ／ Y 净间隙 ${mm(m.y_gap_mm)} mm`)
        if (d.expect_mm != null) {
          lines.push(
            d.pass
              ? `  期望 ${mm(d.expect_mm)} mm → 通过（命中 ${d.matched}）`
              : `  期望 ${mm(d.expect_mm)} mm → 不通过`,
          )
        }

        const dims = d.dims || []
        if (dims.length) {
          lines.push(`  模型里共 ${dims.length} 个尺寸：`)
          for (const it of dims.slice(0, 6)) lines.push(`    ${it.name} = ${mm(it.value_mm)} mm`)
        } else {
          lines.push('  模型里暂无尺寸')
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}
