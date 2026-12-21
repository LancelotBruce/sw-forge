/**
 * sw_forge_undo / sw_forge_redo —— D5 撤销/重做（SW2024 EditUndo2 / EditRedo2）。
 *
 * 写操作，必须显式带 doc；返回前后快照对比，changed=false 表示 SOLIDWORKS
 * 静默无动作（空栈或非建模操作），不会假装成功。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const fmtNum = (n, unit = '') => {
  const v = Number(n)
  if (!Number.isFinite(v)) return '—'
  return `${Number(v.toFixed(3))}${unit}`
}

const fmtSnap = (s) => {
  if (!s) return '—'
  const bits = [
    `特征 ${s.featureCount ?? '—'}`,
    `实体 ${s.solidCount ?? '—'}`,
    `体积 ${fmtNum(s.volumeMm3, ' mm³')}`,
  ]
  if (Array.isArray(s.bboxSizeMm)) {
    bits.push(`包围盒 ${s.bboxSizeMm.map((x) => Number(x).toFixed(2)).join('×')} mm`)
  }
  return bits.join(' · ')
}

const formatHistory = (d) => {
  const verb = d.action === 'redo' ? '重做' : '撤销'
  const lines = []
  lines.push(
    `已${verb} ${d.steps} 步${d.changed ? '' : '（未检测到变化）'}：${d.doc || '—'}`,
  )
  lines.push(`  执行前：${fmtSnap(d.before)}`)
  lines.push(`  执行后：${fmtSnap(d.after)}`)
  if (d.delta) {
    lines.push(
      `  增量：特征 ${d.delta.featureCount ?? '—'}，实体 ${d.delta.solidCount ?? '—'}，体积 ${fmtNum(d.delta.volumeMm3, ' mm³')}`,
    )
  }
  if (Array.isArray(d.after?.recentFeatures) && d.after.recentFeatures.length) {
    lines.push(`  末端特征：${d.after.recentFeatures.join(' / ')}`)
  }
  if (d.warning) lines.push(`警告：${d.warning}`)
  lines.push(`  API：IModelDoc2.${d.api}(${d.steps}) · changed=${d.changed ? 'true' : 'false'}`)
  return lines.join('\n')
}

const historyParams = () => ({
  type: 'object',
  properties: {
    doc: { type: 'string', description: '目标文档标题或全路径；写操作必填，不会落到当前活动文档。' },
    steps: { type: 'integer', minimum: 1, maximum: 50, description: '要撤销/重做的步数，默认 1。' },
  },
  required: ['doc'],
  additionalProperties: false,
})

export function makeUndoTool({ call }) {
  return defineTool({
    name: 'sw_forge_undo',
    description:
      'D5 撤销（SolidWorks EditUndo2）：必须显式给 doc，按 steps 撤销最近 1..50 步建模操作；' +
      '返回执行前后快照（特征数/实体数/体积/包围盒/末端特征）与 changed。SolidWorks 对空栈会静默返回，' +
      '此时 changed=false 并在 warning 说明，不会假装成功。适合撤销上一步误操作或回退参数/特征。',
    parameters: historyParams(),
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('undo', args, exec)
        return { text: formatHistory(d) }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

export function makeRedoTool({ call }) {
  return defineTool({
    name: 'sw_forge_redo',
    description:
      'D5 重做（SolidWorks EditRedo2）：必须显式给 doc，按 steps 重做最近被撤销的 1..50 步操作；' +
      '返回执行前后快照与 changed。重做栈为空或超过栈深时 SolidWorks 静默无动作，changed=false 并给 warning。',
    parameters: historyParams(),
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('redo', args, exec)
        return { text: formatHistory(d) }
      } catch (error) {
        return failure(error)
      }
    },
  })
}