/**
 * sw_forge_lookup_api —— D7 离线 API 查证工具。
 *
 * 面向写 op / 排障时查「这个接口到底有没有这个方法、参数是什么、枚举值是多少」。
 * 只读 docs/api-index.json 与本机 SolidWorks *.tlb，不连 SolidWorks、不联网；
 * 多个候选时明确列出不猜；类型的「有定义」不等于「本机已实机验证」。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

function signature(row, interfaceName = '') {
  if (row.kind === 'constant') {
    const owner = interfaceName || row.interface
    return `${owner ? `${owner}.` : ''}${row.name ?? row.member} = ${JSON.stringify(row.value)}`
  }
  const iface = row.interface ?? interfaceName
  const name = row.name ?? row.member
  const params = (row.params ?? []).join(', ')
  const ret = row.returns || 'Void'
  return `${ret} ${iface ? `${iface}.` : ''}${name}(${params})`
}

function appendNotes(lines, notes) {
  for (const note of notes ?? []) {
    if (note) lines.push(`说明: ${note}`)
  }
}

export function makeLookupTool({ call }) {
  return defineTool({
    name: 'sw_forge_lookup_api',
    description:
      '离线查证 SolidWorks API：interface+member 查方法签名/枚举常量（含本机 swmotionstudy.tlb、swconst.tlb），' +
      '或 query 用英文关键词/中文任务描述搜候选接口。只读离线索引与类型库，不启动/不连接 SolidWorks、不联网。',
    parameters: {
      type: 'object',
      properties: {
        interface: {
          type: 'string',
          description: '接口或枚举名，如 IFeatureManager、IMotionStudyManager、swEndConditions_e。',
        },
        member: {
          type: 'string',
          description: '成员/常量名，如 InsertCombineFeature、CreateMotionStudy、swEndCondBlind。单独给 member 可跨接口查同名成员。',
        },
        query: {
          type: 'string',
          description: '任务关键词或中文描述，如「合并实体」「运动算例」「export step」。候选不唯一时会列出并提示，不猜。',
        },
        limit: {
          type: 'integer',
          minimum: 1,
          maximum: 20,
          description: '列表/候选最多返回条数，默认 10，最大 20。',
        },
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 30_000,
    async execute(args, exec) {
      try {
        const d = await call('lookup_api', args, exec)
        const lines = []
        const source = d.source ? `（来源 ${d.source}）` : ''

        if (d.mode === 'exact') {
          if (d.found) {
            lines.push(`离线 API 查证：${d.interface}.${d.member}${source}`)
            for (const row of d.declarations ?? []) {
              lines.push(`  ${signature(row, d.interface)}`)
            }
            if ((d.declarations ?? []).length > 1) {
              lines.push(`共 ${d.declarations.length} 条声明/常量`)
            }
          } else {
            lines.push(`离线 API 查证：未找到 ${d.interface}.${d.member}`)
            if (!d.interface_found) lines.push(`  接口 ${d.interface} 不在离线索引/本机类型库中`)
            else lines.push(`  接口 ${d.interface} 存在，但没有成员 ${d.member}`)
          }
          if (d.member_suggestions?.length) {
            lines.push(`  该接口中相近成员: ${d.member_suggestions.join(', ')}`)
          }
          if (d.interface_suggestions?.length) {
            lines.push(`  相近接口: ${d.interface_suggestions.join(', ')}`)
          }
        } else if (d.mode === 'interface') {
          if (d.found) {
            lines.push(`接口 ${d.interface}：共 ${d.total} 个成员，显示前 ${(d.declarations ?? []).length} 个${source}`)
            for (const row of d.declarations ?? []) {
              lines.push(`  - ${signature(row, d.interface)}`)
            }
            if (d.truncated) lines.push('  （已截断；加大 limit 或用 interface+member 精确查）')
          } else {
            lines.push(`接口 ${d.interface} 不在离线索引/本机类型库中`)
            if (d.interface_suggestions?.length) lines.push(`  相近接口: ${d.interface_suggestions.join(', ')}`)
          }
        } else if (d.mode === 'member') {
          lines.push(`成员 ${d.member}：${d.total} 个接口命中${source}`)
          if (d.ambiguous && d.found) lines.push('  命中不唯一，请用 interface+member 精确查。')
          for (const row of d.candidates ?? []) {
            lines.push(`  - ${signature(row)}`)
          }
        } else {
          // search（含 interface+query 限定）
          const tokens = (d.tokens ?? []).length ? `，展开词: ${d.tokens.join(', ')}` : ''
          lines.push(`离线 API 查证「${d.query ?? ''}」：${d.total ?? 0} 个候选（显示 ${(d.candidates ?? []).length} 个）${tokens}${source}`)
          if (d.ambiguous && d.found) lines.push('  候选不唯一，请用 interface+member 精确查；不要靠猜。')
          ;(d.candidates ?? []).forEach((row, i) => {
            lines.push(`  ${i + 1}. ${signature(row)}`)
          })
          if (d.found) {
            const src = [...new Set((d.candidates ?? []).map((row) => row.source).filter(Boolean))]
            if (src.length) lines.push(`  候选来源: ${src.join(', ')}`)
          }
        }

        if (!d.found && (d.mode === 'search' || d.mode === 'member')) {
          lines.push('  未找到：不会联网查询，也不会编造签名；可换英文关键词或指定 interface。')
        }
        appendNotes(lines, d.notes)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}