/**
 * Bug 上报（sw_forge_bug_report）—— 离线收集问题、脱敏日志并生成邮件草稿。
 *
 * 不发信、不连 SolidWorks、不在客户端保存 SMTP 凭据：生成 report.md/json、
 * bundle.zip 和 bug_report.eml（X-Unsent:1），由使用者用本机邮件客户端打开后发送。
 * 收件人写死在服务端（配置项 bug_mail_to 可覆盖），工具入参不能改收件人。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const fmtSize = (n) => {
  const v = Number(n)
  if (!Number.isFinite(v) || v < 0) return '—'
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / (1024 * 1024)).toFixed(1)} MB`
}

export function makeBugReportTool({ call }) {
  return defineTool({
    name: 'sw_forge_bug_report',
    description:
      '生成可邮件发送的 SW Forge bug 报告包（纯离线，不连 SolidWorks）：action=create 收集问题描述、' +
      '环境、桥 health、最近失败 op 与脱敏日志，生成 report.md/report.json/bundle.zip 与带固定收件人的 ' +
      'bug_report.eml（X-Unsent:1，用本机邮件客户端打开确认后发送，不自动发信）；' +
      'list 列出本地报告；show 查看报告；email 按已有报告重新生成 .eml（可补填反馈人邮箱）。' +
      '收件人固定，不能通过参数修改。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['create', 'list', 'show', 'email'],
          description: 'create 新建报告（默认）| list 列表 | show 查看 | email 重出邮件草稿。',
        },
        bugId: { type: 'string', description: 'show/email 必填：报告编号，如 BUG-20261223-190500-ab12。' },
        title: { type: 'string', description: 'create：问题标题。' },
        description: { type: 'string', description: 'create：现象描述。' },
        steps: {
          type: 'array',
          items: { type: 'string' },
          description: 'create：复现步骤，每项一步。',
        },
        expected: { type: 'string', description: 'create：预期结果。' },
        actual: { type: 'string', description: 'create：实际结果。' },
        severity: {
          type: 'string',
          enum: ['low', 'normal', 'high', 'critical'],
          description: 'create：严重级别，默认 normal。',
        },
        component: { type: 'string', description: 'create：所属包/组件，默认 core。' },
        op: { type: 'string', description: 'create：出问题的 op 名，如 feat_edit。' },
        errorCode: { type: 'string', description: 'create：错误码，如 EDIT_NOT_SUPPORTED。' },
        errorMessage: { type: 'string', description: 'create：错误信息。' },
        reporterEmail: {
          type: 'string',
          description: '反馈人邮箱（可选）；留空时报告正文留一行让使用者自己填。',
        },
        includeLogs: { type: 'boolean', description: 'create：是否收集最近日志，默认 true。' },
        logLines: { type: 'integer', minimum: 0, maximum: 500, description: '每个日志文件保留的脱敏尾部行数，默认 80；0 表示不收集。' },
        includeHealth: { type: 'boolean', description: 'create：是否探测本机桥 /health（1 秒超时），默认 true。' },
        openMail: { type: 'boolean', description: '是否用系统默认邮件客户端打开生成的 .eml，默认 false。' },
        limit: { type: 'integer', minimum: 1, maximum: 200, description: 'list：最多返回多少条，默认 20。' },
        includeReport: { type: 'boolean', description: 'show：是否返回完整 report 对象，默认 true。' },
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 30_000,
    async execute(args, exec) {
      try {
        const d = await call('bug_report', args, exec)
        const action = d.action ?? args.action ?? 'create'
        if (action === 'list') return { text: renderList(d) }
        if (action === 'show') return { text: renderShow(d) }
        return { text: renderWritten(d, action) }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

function renderWritten(d, action) {
  const lines = []
  if (action === 'email') {
    lines.push(`已生成邮件草稿：${d.emlPath}`)
  } else {
    lines.push(`已生成 bug 报告：${d.bugId}${d.dir ? ` · ${d.dir}` : ''}`)
    const files = d.files ?? {}
    for (const [label, p] of [
      ['report.md', files.reportMd],
      ['report.json', files.reportJson],
      ['bundle.zip', files.bundleZip],
      ['bug_report.eml', files.eml],
    ]) {
      if (p) lines.push(`  ${label}：${p}`)
    }
  }
  const mail = d.mail ?? {}
  if (mail.to) lines.push(`收件人（固定）：${mail.to}`)
  if (mail.subject) lines.push(`主题：${mail.subject}`)
  if (mail.reporterEmail) lines.push(`反馈人邮箱：${mail.reporterEmail}`)
  else lines.push('反馈人邮箱：未填（草稿正文已留填写位置，发送前自行补上即可）')
  if (mail.attachmentIncluded === false) lines.push('附件：bundle.zip 未内嵌（超过 15 MB），发送时请手动附上')
  else if (mail.attachmentBytes != null) lines.push(`附件：bundle.zip（${fmtSize(mail.attachmentBytes)}，已脱敏）`)
  lines.push('发送方式：用本机邮件客户端打开 .eml，确认收件人和内容后由客户端发出（本工具不直接发信）。')
  if (d.openNote) lines.push(`打开状态：${d.openNote}`)
  return lines.join('\n')
}

function renderList(d) {
  const bugs = d.bugs ?? []
  const lines = [`本地 bug 报告：共 ${d.total ?? bugs.length} 份，显示 ${d.shown ?? bugs.length} 份 · ${d.bugsDir ?? '?'}`]
  for (const b of bugs) {
    const bits = [b.severity || 'normal', b.createdAt || '?']
    if (b.op) bits.push(`op=${b.op}`)
    if (b.errorCode) bits.push(b.errorCode)
    lines.push(`- ${b.bugId}  ${b.title || '（无标题）'}（${bits.join(' · ')}）`)
    lines.push(`  ${b.dir}`)
  }
  if (!bugs.length) lines.push('  （还没有报告，先用 action=create 生成一份）')
  return lines.join('\n')
}

function renderShow(d) {
  const r = d.report ?? {}
  const lines = [`Bug 报告 ${d.bugId} · ${d.dir ?? ''}`]
  if (Object.keys(r).length) {
    lines.push(`标题：${r.title || '（无标题）'}`)
    lines.push(`级别：${r.severity || 'normal'} · 组件：${r.component || '-'}${r.op ? ` / ${r.op}` : ''}`)
    if (r.errorCode || r.errorMessage) lines.push(`错误：${r.errorCode || '-'} ${r.errorMessage || ''}`)
    if (r.description) lines.push(`现象：${r.description}`)
    if ((r.stepsToReproduce ?? []).length) {
      lines.push('复现步骤：')
      r.stepsToReproduce.forEach((s, i) => lines.push(`  ${i + 1}. ${s}`))
    }
    if (r.expected) lines.push(`预期：${r.expected}`)
    if (r.actual) lines.push(`实际：${r.actual}`)
    lines.push(`反馈人邮箱：${r.reporterEmail || '未填'}`)
  }
  const files = d.files ?? {}
  for (const [k, f] of Object.entries(files)) {
    if (f?.path) lines.push(`  ${k}：${f.path}${f.bytes != null ? `（${fmtSize(f.bytes)}）` : ''}`)
  }
  const mail = d.mail ?? {}
  if (mail.to) lines.push(`邮件收件人：${mail.to}`)
  return lines.join('\n')
}