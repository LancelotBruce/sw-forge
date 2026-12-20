/**
 * 工程图图纸：sw_dwg_sheet（list / new / activate）。
 *
 * 口径来自 2026-12-13 联合探针（work\probe_dwg_sheet.py / probe_dwg_final.py）：
 *   - NewSheet4 是 **16 参**，少传一个就是"非选择性的参数"（此前 3/5/6 参全失败的原因）。
 *   - PaperSize / TemplateIn 用同一套号：a4=6 / a4p=7 / a3=8 / a2=9 / a1=10 / a0=11。
 *   - **Scale1/Scale2 不落到图纸比例**：A2 新图纸出来仍是模板默认 2:1，
 *     得建完再 SetScale(scale, 1, False, False) 才真的变。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const DOC = {
  type: 'string',
  description: '工程图文档的标题或路径。省略时用当前活动文档（必须是 .SLDDRW）。',
}

export function makeSheetTools({ call }) {
  return [
    defineTool({
      name: 'sw_dwg_sheet',
      description:
        '工程图的图纸管理：action=list 列全部图纸（图幅/比例/尺寸/视图数）、'
        + 'action=new 新建一张（可指定 name / paper / scale）、action=activate 切换当前图纸。'
        + '新建后会自动把图纸比例压到你要的值（SW 的 NewSheet4 不会应用 Scale 参数），并自动切到新图纸。'
        + '同名图纸已存在时直接报 SHEET_EXISTS，不会静默失败。',
      parameters: {
        type: 'object',
        properties: {
          doc: DOC,
          action: {
            type: 'string',
            enum: ['list', 'new', 'activate'],
            description: 'list 列图纸（默认）/ new 新建 / activate 切到某张图纸。',
          },
          name: {
            type: 'string',
            description: '图纸名。new 时省略 = 自动「图纸N」；activate 时必填。',
          },
          paper: {
            type: 'string',
            enum: ['a4', 'a4p', 'a3', 'a2', 'a1', 'a0'],
            description: 'new 时的图幅，省略 = 沿用第一张图纸的图幅。',
          },
          scale: {
            type: 'number',
            description: 'new 时的图纸比例（默认 1.0；0.5 就是 1:2）。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('dwg_sheet', args, exec)
          const lines = []
          if (d.action === 'list') {
            lines.push(`${d.drawing}：${d.count} 张图纸（当前 ${d.current}）`)
          } else if (d.action === 'new') {
            const s = d.sheet ?? {}
            lines.push(`已新建图纸 ${s.name}（当前 ${d.current}），共 ${d.count} 张`)
            lines.push(
              `  图幅 ${s.paper ?? '?'} ${s.sizeMm ? `${s.sizeMm[0]}×${s.sizeMm[1]} mm` : ''}`
                + `，比例 ${s.scale ?? '?'}，视图 ${s.viewCount ?? 0} 个`,
            )
            if (s.scaleNote) lines.push(`  注意：${s.scaleNote}`)
            if (s.scaleError) lines.push(`  比例没设上：${s.scaleError}`)
          } else {
            lines.push(`已切到图纸 ${d.current}`)
          }
          for (const s of d.sheets ?? []) {
            if (d.action !== 'list' && s.name === (d.sheet?.name ?? d.current)) {
              lines.push(`  * ${s.name}（当前）`)
              continue
            }
            const size = s.sizeMm ? `${s.sizeMm[0]}×${s.sizeMm[1]}` : '?'
            lines.push(`  ${s.name === d.current ? '*' : '-'} ${s.name}：${s.paper ?? '?'} ${size} mm，比例 ${s.scale ?? '?'}，视图 ${s.viewCount ?? 0}`)
          }
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}
