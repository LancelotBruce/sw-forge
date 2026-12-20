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
        '开发/调试用：在 $SW_FORGE_WORK\\tests 建一个命名测试件 测试_<name>_<NN>.SLDPRT。受「试验预算闸」约束：purpose 必填；每窗口默认最多新建 4 件（SW_FORGE_TEST_BUDGET），同时开着 ≥4 个或目录遗留 ≥12 个文件会被拒；确实必须新建才传 force:true + why。用完 dev_close {doc, delete:true} 连文件一起清。',
      parameters: {
        type: 'object',
        properties: {
          name: { type: 'string', description: '测试方向（如"圆周阵列"）→ 测试_圆周阵列_01.SLDPRT' },
          purpose: { type: 'string', description: '必填：一句话说清这一件验什么' },
          index: { type: 'number', description: '指定编号（复现/补测用），省略自动续号' },
          type: {
            type: 'string',
            enum: ['part', 'assembly', 'drawing'],
            description: '草稿文档类型，默认 part。',
          },
          template: {
            type: 'string',
            description: '模板全路径（.prtdot 等）。省略用 SolidWorks 默认模板。',
          },
          force: { type: 'boolean', description: '越过本窗口预算（需同时给 why；每窗口默认最多 2 次）' },
          why: { type: 'string', description: 'force 时必填：为什么旧件不能复用、非新建不可' },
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
          doc: { type: 'string', description: '要关的测试件标题或路径。省略等于 all。' },
          all: { type: 'boolean', description: '清空草稿账本里全部草稿，默认 false（但省略 doc 时自动按 true 处理）。' },
          delete: { type: 'boolean', description: '关掉后连 $SW_FORGE_WORK\\tests 里的文件一起删（只删测试目录）' },
          stale: { type: 'boolean', description: '不配 doc：一次删掉 tests 目录里当前没开着的全部 测试_*.SLDPRT' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('dev_close', args, exec)
          const closed = d.closed ?? []
          const deleted = d.deleted ?? []
          const failed = d.failed ?? []
          const lines = []
          if (Array.isArray(deleted)) {
            if (deleted.length) lines.push(`已删测试件文件 ${deleted.length} 个：${deleted.join('、')}`)
            else lines.push(d.note ?? '没有可删的测试件文件。')
          } else {
            if (closed.length) lines.push(`已关闭 ${closed.length} 个（丢改动）：${closed.join('、')}`)
            else lines.push(d.note ?? '没有需要关闭的。')
            if (deleted) lines.push(`并删除文件：${deleted}`)
          }
          for (const f of failed) lines.push(`  没关掉：${f.title ?? '?'} — ${f.error}`)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_dev_gate',
      description:
        '试验预算闸：看本窗口已建几个测试件 / 还剩几个名额 / 卡在哪（allowNext、blockers）；reset:true + note 手动开新窗口。',
      parameters: {
        type: 'object',
        properties: {
          reset: { type: 'boolean', description: '开一个新的试验窗口（预算清零）' },
          note: { type: 'string', description: 'reset 时必填：新窗口要验什么，一句话' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 60_000,
      async execute(args, exec) {
        try {
          const d = await call('dev_gate', args, exec)
          const w = d.window ?? {}
          const lines = [
            `试验窗口 ${w.id ?? '?'}：已用 ${w.used ?? 0}/${w.budget ?? '?'}（剩 ${w.remain ?? '?'}），force 剩 ${w.forceLeft ?? '?'}`,
            `还能再建：${d.allowNext ? '可以' : '不行'}`,
          ]
          for (const b of d.blockers ?? []) lines.push(`  ✗ ${b}`)
          if ((d.windowParts ?? []).length) {
            lines.push('本窗口已建：')
            for (const p of d.windowParts) lines.push(`  - ${p.stem}（${p.purpose ?? ''}）${p.deleted ? ' 已删' : ''}`)
          }
          lines.push(`还开着的测试件 ${ (d.openTests ?? []).length }/${d.openLimit ?? '?'}；目录遗留文件 ${d.diskCount ?? 0}/${d.pileLimit ?? '?'}`)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}