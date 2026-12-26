/**
 * sw_forge_status —— 其它所有 forge 工具的前置检查。
 *
 * 先问它，再动手。它回答三件事：Python 桥活没活、SolidWorks 连没连上、
 * 当前文档是谁。这三件事任一不成立，后面调任何建模工具都是白跑。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

function materialName(material) {
  if (!material) return ''
  if (typeof material === 'string') return material
  return String(material.material || material.materialId || '').trim()
}

export function makeStatusTool({ call }) {
  return defineTool({
    name: 'sw_forge_status',
    description: '查 SolidWorks 连接状态和当前打开的文档数。',
    parameters: {
      type: 'object',
      properties: {},
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 30_000,
    async execute(_args, exec) {
      try {
        const d = await call('status', {}, exec)
        const lines = [
          `桥: ${d.bridge ?? 'ok'}（Python ${d.python ?? '?'}）`,
          `SolidWorks: ${d.sw ?? '未知'}`,
        ]
        if (d.document) {
          const doc = d.document
          if (typeof doc === 'string') lines.push(`当前文档: ${doc}`)
          else {
            const meta = []
            if (doc.configuration) meta.push(`配置 ${doc.configuration}`)
            if (doc.units?.summary) meta.push(`单位 ${doc.units.summary}`)
            const mat = materialName(doc.material)
            if (mat) meta.push(`材质 ${mat}`)
            if (doc.fileMtime) meta.push(`更新 ${doc.fileMtime}`)
            if (doc.dirty === true) meta.push('有未保存改动')
            const tail = meta.length ? ` · ${meta.join(' · ')}` : ''
            lines.push(`当前文档: ${doc.title ?? '?'}（${doc.type ?? '?'}）${doc.path ? ` ${doc.path}` : ''}${tail}`)
          }
        }
        // 文档账：只增不减是内存爆掉的主因（一个零件约 1.6 GB），
        // 所以这行必须在每次开工第一眼就能看见，不能靠 agent 想起来调 census。
        const count = Number(d.docCount ?? 0)
        if (count > 0) {
          const mine = Number(d.mine ?? 0)
          const mem = typeof d.memoryMb === 'number' ? `，SolidWorks 占 ${d.memoryMb} MB` : ''
          lines.push(`打开文档: ${count} 个（本插件建的 ${mine} 个）${mem}`)
          for (const item of d.documents ?? []) {
            const flags = [
              item.mine ? `本插件${item.op ? `/${item.op}` : ''}` : '非本插件',
              item.dirty ? '有未保存改动' : '',
              item.path ? '' : '未落盘',
              Number(item.solids) === 0 ? '无实体' : `${item.solids} 个实体`,
              item.configuration ? `配置 ${item.configuration}` : '',
              item.units?.summary ? `单位 ${item.units.summary}` : '',
              materialName(item.material) ? `材质 ${materialName(item.material)}` : '',
            ].filter(Boolean)
            lines.push(`  - ${item.title}（${item.type}）${flags.join('，')}`)
          }
          if (count >= 8) lines.push('文档偏多了：建完就 sw_forge_save 落盘再 sw_forge_close，不要攒着。')
        }
        if (d.notes) lines.push(`备注: ${d.notes}`)
        if (d.censusError) lines.push(`文档清点失败: ${d.censusError}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}