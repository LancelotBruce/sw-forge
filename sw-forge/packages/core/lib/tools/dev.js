/**
 * 开发期草稿文档工具（sw_forge_dev_*）。
 *
 * 专给"写探针 / 调试脚本 / 临时试建模"用：建出来的临时测试件会被登记在
 * 草稿账本里（%TEMP%\sw-forge-scratch\open.json），同时最多留 SW_FORGE_SCRATCH_LIMIT
 * 个（默认 2，超限自动把本进程最老的关掉），dev_close / dev_sweep 一键收尾。
 *
 * 和 sw_forge_new 的分工：
 *   sw_forge_new  正式建模，进文档预算（总数/空壳预算），产出要留着
 *   dev_new       一次性草稿，用完就关、改动丢弃，不占正式预算
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

export function makeDevTools({ call }) {
  return [
    defineTool({
      name: 'sw_forge_dev_new',
      description:
        '开发/调试用：建一个临时草稿零件（像探针板一样用完就丢）。会被登记进草稿账本并受草稿上限约束（默认同时 2 个，超了自动关最老的）。用完请 sw_forge_dev_close 关掉（all=true 清空全部草稿）。',
      parameters: {
        type: 'object',
        properties: {
          type: {
            type: 'string',
            enum: ['part', 'assembly', 'drawing'],
            description: '草稿文档类型，默认 part。',
          },
          template: {
            type: 'string',
            description: '模板全路径（.prtdot 等）。省略用 SolidWorks 默认模板。',
          },
          launch: {
            type: 'boolean',
            description: 'SolidWorks 没开着时是否由本工具启动它，默认 false。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 150_000,
      async execute(args, exec) {
        try {
          const d = await call('dev_new', args, exec)
          return {
            text: `已建草稿零件：${d.title}（草稿 ${d.scratchOpen}/${d.scratchLimit}，未落盘）\n${d.note ?? ''}`.trim(),
          }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_dev_list',
      description: '开发/调试用：看草稿账本现状——哪些草稿还开着、谁建的（pid）、有没有未保存改动，以及当前还开着的未命名文档。',
      parameters: {
        type: 'object',
        properties: {},
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 60_000,
      async execute(args, exec) {
        try {
          const d = await call('dev_list', {}, exec)
          const rows = d.scratch ?? []
          const lines = [`草稿账本：${d.scratchCount ?? rows.length}/${d.scratchLimit ?? '?'} 个`]
          for (const r of rows) {
            lines.push(`  ${r.title} — pid ${r.pid ?? '?'}${r.dirty ? '（有未保存改动）' : ''}`)
          }
          if (rows.length === 0) lines.push('  （空）')
          const untitled = d.untitledOpen ?? []
          if (untitled.length) lines.push(`还开着的未命名文档：${untitled.join('、')}`)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_dev_close',
      description:
        '开发/调试用：关闭草稿文档（丢弃未保存改动）。给 doc 关指定那一个（必须在草稿账本里），all=true 或省略 doc 则清空账本里全部草稿。',
      parameters: {
        type: 'object',
        properties: {
          doc: { type: 'string', description: '要关的草稿标题（如 零件63）。省略等于 all。' },
          all: { type: 'boolean', description: '清空账本里全部草稿，默认 false（但省略 doc 时自动按 true 处理）。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('dev_close', args, exec)
          const closed = d.closed ?? []
          const failed = d.failed ?? []
          const lines = []
          if (closed.length) lines.push(`已关闭草稿 ${closed.length} 个（丢改动）：${closed.join('、')}`)
          else lines.push(d.note ?? '没有需要关闭的草稿。')
          for (const f of failed) lines.push(`  没关掉：${f.title ?? '?'} — ${f.error}`)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}