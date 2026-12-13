/**
 * 材料两件：指派材料、材料诊断。
 *
 * 一个必须先记住的事实：SW2024 没有「加载外部材料库」的 API
 * （ISldWorks.LoadMaterialDatabase 在 tlb 里就不存在），所以 database 只能指到
 * 已被 SW 加载的库；外部 .sldmat 要先放进 选项 > 文件位置 > 材料数据库，重启 SW 才认。
 * materials 会在回包里带上这条说明，免得把「找不到材料」当成桥的 bug。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

export function makeMaterialTools({ call }) {
  return [
    defineTool({
      name: 'sw_doc_material',
      description:
        '给零件指派材料（SetMaterialPropertyName2）。回包带 before/after 与是否真的变了——' +
        '"changed=false" 说明这个名字在库里不存在，此时 materials 会给出相近候选。',
      parameters: {
        type: 'object',
        properties: {
          name: { type: 'string', description: '材料名，如 "45钢" / "普通碳钢" / "HT200"。' },
          database: {
            type: 'string',
            description: '材料库路径或库名。省略走默认 solidworks materials.sldmat。',
          },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        required: ['name'],
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 60_000,
      async execute(args, exec) {
        try {
          const d = await call('material', args, exec)
          const lines = [
            `材料：${d.before || '（未指定）'} → ${d.after || '（仍为空）'}` +
              (d.changed ? '（已变更）' : '（没变）'),
          ]
          if (d.config) lines.push(`配置 ${d.config}`)
          if (!d.changed) {
            lines.push(
              `材料名「${d.requested}」在这套库里没写进去：确认名字拼法与库名，` +
                `或先用 sw_doc_materials 查候选。`,
            )
            if (d.load?.suggestions?.length) {
              lines.push(`相近候选：${d.load.suggestions.slice(0, 6).join('、')}`)
            }
          }
          if (d.load?.nameInDb === false) lines.push('该名字不在指定 .sldmat 的清单里')
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_doc_materials',
      description:
        '材料诊断：当前材料、解析 .sldmat 里的材料名（默认只回前 30 个）、' +
        '按 requested 给相近候选。用来排查"材料名写对了却没生效"。',
      parameters: {
        type: 'object',
        properties: {
          database: {
            type: 'string',
            description: '.sldmat 绝对路径（要解析清单就必给）；省略只回当前材料与默认库名。',
          },
          requested: { type: 'string', description: '目标牌号，用来判在不在库、并给相近候选。' },
          list_all: { type: 'boolean', description: 'true 回全部材料名（库常有几百条，默认 false）。' },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 60_000,
      async execute(args, exec) {
        try {
          const d = await call('materials', args, exec)
          const cur = d.current ?? {}
          const lines = [
            `当前材料：${cur.material || '（未指定）'}` +
              (cur.materialId ? `（id ${cur.materialId}）` : '') +
              (cur.config ? `，配置 ${cur.config}` : ''),
            `库：${d.database || '（默认）'}`,
          ]
          if (d.databaseError) lines.push(`库文件问题：${d.databaseError}`)
          if (d.parseError) lines.push(`库解析失败：${d.parseError}`)
          if (d.materialCount !== undefined) {
            lines.push(`库里共 ${d.materialCount} 条材料` + (d.namesTruncated ? '（只列前 30）' : ''))
            if (Array.isArray(d.names) && d.names.length) {
              lines.push(`材料名：${d.names.slice(0, 30).join('、')}`)
            }
          }
          if (d.requested) {
            lines.push(`「${d.requested}」在库里：${d.nameInDb ? '是' : '否'}`)
            if (Array.isArray(d.suggestions) && d.suggestions.length) {
              lines.push(`相近候选：${d.suggestions.slice(0, 6).join('、')}`)
            }
          }
          if (d.loadNote) lines.push(`注意：${d.loadNote}`)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}
