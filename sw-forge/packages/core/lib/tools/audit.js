/**
 * sw_forge_delivery_audit —— G5 交付审计 / 证据新鲜度（离线读流水账，不连 SW）。
 *
 * audit/affected 根据最近一次几何变更判断其后的 save/export/inspect/view 是否新鲜；
 * retire/unretire 只写日志目录 sidecar 元数据，不删除 run 原文件。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const VERDICT_LABEL = {
  pass: '通过',
  warn: '需注意',
  fail: '未通过',
  retired: '已退役',
  empty: '无流水账',
}

const checkIcon = (row) => (row.ok ? '✓' : '✗')
const checkStatus = (row) => {
  if (row.status === 'fresh') return '新鲜'
  if (row.status === 'stale') return '过期'
  if (row.status === 'missing') return '缺失'
  return row.status || '—'
}
const briefLine = (label, row) => {
  if (!row) return `  ${label}：无`
  const bits = [`seq=${row.seq}`, row.op || '—', row.t || '—']
  if (row.code) bits.push(row.code)
  if (row.path) bits.push(row.path)
  return `  ${label}：${row.op || '—'} (${bits.join(' · ')})`
}

export function makeDeliveryAuditTool({ call }) {
  return defineTool({
    name: 'sw_forge_delivery_audit',
    description:
      '交付审计 / 交付门控（G5/P10，纯离线读录制流水账与盘上文件，不连 SolidWorks）：' +
      'action=audit 审计最近或指定 run，检查其后的保存/导出/回读/看图及 verify_delivery（fresh_verify：哈希仍与盘上一致）证据是否新鲜、最近是否有失败 op，给出 verdict；' +
      'action=affected 只返回需刷新的检查项；action=status 查看当前文档修订的门控状态（presented/deferred/ready/blocked）；' +
      'action=present 仅当审计 verdict=pass/warn 且无 blockers 时写交付回执（绑定 path/sha256/size 与审计 run）；' +
      'action=defer 必须给 reason，声明当前修订暂不交付（文件改动生成新修订即失效，不标记已交付）；' +
      'retire 需给 reason，把某 run 标为已退役（不删除原文件）；unretire 可撤销退役。审计本身只读，可用于交付前确认证据链闭环。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['audit', 'affected', 'retire', 'unretire', 'status', 'present', 'defer'],
          description: 'audit 完整审计（默认）| affected 只看受影响检查项 | status 门控状态 | present 通过门禁并写回执 | defer 暂不交付 | retire 标记退役 | unretire 撤销退役。',
        },
        doc: { type: 'string', description: '目标文档标题或完整路径；status/present/defer 必填（或改传 path）。' },
        path: { type: 'string', description: '目标文件绝对路径（可选，优先于按 doc 查 verify 回执）。' },
        run: { type: 'string', description: 'run 标识或子串；省略=最近一个 run。retire/unretire 必填。' },
        reason: { type: 'string', description: 'defer/retire 必填：暂不交付或退役/不纳入交付的原因。' },
        note: { type: 'string', description: 'present 可选：写进回执的交付说明。' },
        summary: { type: 'boolean', description: 'audit/affected 可选：附带统一四态聚合与 completion_allowed。' },
        artifactsBaseline: { type: 'object', description: 'audit/affected 可选：交付物目录基线（artifact_ledger.snapshot() 原样回包）；给了才判文件级本轮新鲜度。' },
        artifactsBaselinePath: { type: 'string', description: 'audit/affected 可选：基线 JSON 路径（与 artifactsBaseline 二选一）。' },
        expectedArtifacts: { type: 'array', items: { type: 'string' }, description: 'audit/affected 可选：期望交付物路径列表；false 阻断 ARTIFACT_STALE，null 需人工复核。' },
      },
      required: ['action'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 30_000,
    async execute(args, exec) {
      try {
        const d = await call('delivery_audit', args, exec)
        const lines = []
        const action = d.action ?? args.action
        if (action === 'status') {
          lines.push(`交付门控状态：${d.state}（${d.doc || d.path || '—'}）`)
          lines.push(`  修订：${d.revisionShort || d.revision || '—'} · 审计 verdict=${d.gateVerdict ?? '—'}`)
          if (d.path) lines.push(`  文件：${d.path}${d.file?.exists ? `（${d.file.size} bytes · sha256 ${String(d.file.sha256 || '').slice(0, 16)}…）` : '（未落盘）'}`)
          if (d.receipt) lines.push(`  回执：${d.receiptCurrent ? '当前有效' : '已过期（文件修订已变化）'} · ${d.receipt.presentedAt || ''}`)
          if (d.defer) lines.push(`  defer：${d.deferCurrent ? '当前有效' : '已过期（文件修订已变化）'} · ${d.defer.reason || ''}`)
          for (const row of d.blockers ?? []) lines.push(`  阻断 [${row.code}] ${row.message}`)
          for (const row of d.warnings ?? []) lines.push(`  提醒 [${row.code}] ${row.message}`)
          return { text: lines.join('\n') }
        }
        if (action === 'present') {
          lines.push(`已交付：${d.doc}（${d.alreadyPresented ? '当前修订已有回执' : '写入新回执'}）`)
          lines.push(`  文件：${d.path}`)
          lines.push(`  修订：${d.revisionShort} · 审计 verdict=${d.gateVerdict}`)
          lines.push(`  回执：${d.gateFile}`)
          for (const row of d.warnings ?? []) lines.push(`  提醒 [${row.code}] ${row.message}`)
          return { text: lines.join('\n') }
        }
        if (action === 'defer') {
          lines.push(`已声明暂不交付：${d.doc} · 修订 ${d.revisionShort}`)
          lines.push(`  原因：${d.reason}`)
          return { text: lines.join('\n') }
        }
        if (action === 'retire') {
          lines.push(`run 已退役：${d.run}`)
          lines.push(`  原因：${d.reason}`)
          lines.push(`  元数据：${d.retiredFile}（原 run 文件保留，可 unretire 恢复）`)
          return { text: lines.join('\n') }
        }
        if (action === 'unretire') {
          lines.push(`run ${d.run}：${d.removed ? '已撤销退役标记' : '本来没有退役标记'}`)
          return { text: lines.join('\n') }
        }

        if (d.verdict === 'empty') {
          lines.push(`交付审计：无流水账 ${d.note ? `（${d.note}）` : ''}`)
          return { text: lines.join('\n') }
        }
        const label = VERDICT_LABEL[d.verdict] ?? d.verdict
        lines.push(
          `交付审计 run=${d.run} · verdict=${d.verdict}（${label}）` +
            `${d.retired ? ' · 已退役' : ''}`,
        )
        if (d.retired && d.retiredInfo) {
          lines.push(`  退役原因：${d.retiredInfo.reason} · ${d.retiredInfo.retiredAt || ''}`)
        }
        const ev = d.evidence ?? {}
        lines.push(
          `  规模：ops ${d.counts?.ops ?? 0}（失败 ${d.counts?.failedOps ?? 0}）` +
            ` · steps ${d.counts?.steps ?? 0} · records ${d.counts?.records ?? 0}` +
            `${ev.sessionVersion ? ` · version ${ev.sessionVersion}` : ''}`,
        )
        lines.push(briefLine('最后几何', ev.lastGeom))
        lines.push(briefLine('最后保存', ev.lastSave))
        lines.push(briefLine('最后导出', ev.lastExport))
        lines.push(briefLine('最后回读', ev.lastInspect))
        lines.push(briefLine('最后看图', ev.lastView))
        lines.push(briefLine('最后核验', ev.lastVerify))
        if (ev.lastFailed) lines.push(briefLine('最后失败', ev.lastFailed))

        if (action === 'affected' || !(d.checks ?? []).length) {
          const affected = d.affectedChecks ?? []
          lines.push(`受影响检查项：${affected.length ? '' : '无'}`)
          for (const row of affected) {
            lines.push(
              `- ${row.id} · ${row.label}（${row.status}）` +
                `${row.detail ? ` · ${row.detail}` : ''} → ${row.refreshHint}`,
            )
          }
          if (d.retired) lines.push('（已退役 run 不计入受影响检查）')
        } else if ((d.checks ?? []).length) {
          lines.push('检查项：')
          for (const row of d.checks) {
            lines.push(
              `  ${checkIcon(row)} ${row.id} · ${checkStatus(row)} · ${row.label}` +
                `${row.detail ? ` · ${row.detail}` : ''}`,
            )
          }
        }

        for (const row of d.blockers ?? []) {
          lines.push(`阻断 [${row.code}] ${row.message}${row.refresh ? ` → ${row.refresh}` : ''}`)
        }
        for (const row of d.warnings ?? []) {
          lines.push(`提醒 [${row.code}] ${row.message}${row.refresh ? ` → ${row.refresh}` : ''}`)
        }
        if (d.note) lines.push(`说明：${d.note}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}