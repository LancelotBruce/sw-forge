/**
 * 回放：流水账（sw_forge_log）与打标记（sw_forge_log_mark）。
 *
 * 录制的活儿在 Python 侧的派发点上做（py/recorder.py），这里只负责把 JSONL
 * 读成人能看的两种样子：
 *   · 时间线——"刚才这几步怎么来的"，一条 op 一行，build 的每一步单独缩进；
 *   · 段落——"这一轮建了几个件、几步、体积多少、存哪了、关了没"，按 new/open 分段。
 * 断点调试和写汇报都要这两种，缺一个就得让模型自己去拼。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

export function makeLogTools({ call }) {
  return [
    defineTool({
      name: 'sw_forge_log',
      description:
        '读操作流水账。默认看本轮 run 的 op/建模步骤；source=bridge 看桥层事件（提交、BUSY 拒绝、pending 回执、子进程启停/意外退出、看门狗 stalled、reload、超时）。排查"为什么刚才那步没跑/被拒/卡住"时先看 bridge。',
      parameters: {
        type: 'object',
        properties: {
          source: {
            type: 'string',
            enum: ['run', 'bridge'],
            description: 'run（默认）=本轮 op/步骤流水账；bridge=桥守护进程自己的事件流水（重启后仍在）。',
          },
          view: {
            type: 'string',
            enum: ['timeline', 'summary'],
            description: '仅 source=run：timeline 逐步时间线（默认）；summary 分段汇总。',
          },
          tail: { type: 'number', description: '只取最后 N 条，默认 40；0 = 全给。' },
          since: { type: 'number', description: '仅 source=run：只看 seq 大于这个数的记录，用于"接着上次往下看"。' },
          only: { type: 'string', description: '仅 source=run：只看某个 op 的记录，比如 build / save / close。' },
          run: { type: 'string', description: '仅 source=run：run 标识（支持子串）。省略时用最近的这个。' },
          kind: {
            type: 'string',
            description: '仅 source=bridge：只看某几类事件（逗号分隔）：busy,pending,job_submit,job_end,child_spawn,child_ready,child_exit,stalled,reload,reload_denied,daemon_start,daemon_error。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 20_000,
      async execute(args, exec) {
        try {
          if (args.source === 'bridge') {
            const d = await call('journal', {
              source: 'bridge',
              tail: args.tail ?? 40,
              kind: args.kind ?? '',
            }, exec)
            return { text: renderBridge(d) }
          }
          const d = await call(
            'journal',
            { tail: args.tail ?? 40, since: args.since ?? 0, only: args.only ?? '', run: args.run ?? '' },
            exec,
          )
          const text = args.view === 'summary' ? renderSummary(d) : renderTimeline(d)
          return { text }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_log_mark',
      description: '在流水账里写一条标记。建议每轮任务开工和收尾各打一条（如"开始做X""X完成/放弃"），之后回看流水账时能直接看出每段在干什么。',
      parameters: {
        type: 'object',
        properties: {
          note: { type: 'string', description: '这条标记写什么，一句话。' },
        },
        required: ['note'],
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 20_000,
      async execute(args, exec) {
        try {
          const d = await call('journal_mark', { note: args.note }, exec)
          if (d.enabled === false) return { text: (d.notes ?? ['没记上']).join('；') }
          if (d.ok === false) return { text: `标记没写上：${d.error ?? (d.notes ?? ['写入失败']).join('；')}` }
          return { text: `已记下标记（run ${d.run} #${d.seq}）：${args.note}` }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}

function renderBridge(d) {
  const lines = []
  if (!d.records?.length) {
    lines.push(`桥层事件是空的（${d.dir || '?'}）：${(d.notes ?? []).join('；') || '没有匹配的事件'}`)
    return lines.join('\n')
  }
  lines.push(
    `桥层事件　显示 ${d.records.length}/${d.matched} 条${d.matched !== d.total ? `（全部 ${d.total} 条）` : ''}　${d.dir}`,
  )
  for (const r of d.records) {
    const seq = `#${String(r.seq ?? '').padStart(3, ' ')}`
    const time = (r.t ?? '').slice(11, 23)
    lines.push(`${seq} ${time}  ${String(r.kind ?? '').padEnd(13, ' ')} ${bridgeDetail(r)}`)
  }
  return lines.join('\n')
}

function bridgeDetail(r) {
  switch (r.kind) {
    case 'daemon_start':
      return `桥守护进程启动 pid=${r.daemonPid ?? '?'} 端口 ${r.port ?? '?'}　看门狗默认 ${r.noProgressSec ?? '?'}s　窗口 ${r.windowSec ?? '?'}s`
    case 'daemon_stop':
      return `桥守护进程退出（${r.reason ?? '?'}）`
    case 'child_spawn':
      return `子进程 pid=${r.childPid ?? '?'} 启动`
    case 'child_ready':
      return `子进程 pid=${r.childPid ?? '?'} 就绪：${r.opCount ?? '?'} 个 op，耗时 ${r.ms ?? '?'} ms`
    case 'child_exit': {
      const tail = (r.tail ?? []).slice(-1)[0]
      return `子进程 pid=${r.childPid ?? '?'} 退出 rc=${r.returncode ?? '?'}（${r.expected ? `预期内：${r.reason}` : '意外死亡'}）${tail ? `　末行：${trim(tail, 120)}` : ''}`
    }
    case 'job_submit':
      return `提交 job ${r.job} ${r.op}（timeout ${r.timeout ?? '?'}s${r.window != null ? `，窗口 ${r.window}s` : ''}）`
    case 'job_end':
      return `job ${r.job} ${r.op} 结束 ${r.ok ? 'ok' : 'FAIL'}${r.code ? ` ${r.code}` : ''}　${r.ms ?? '?'} ms${r.msg ? `　${trim(r.msg, 140)}` : ''}`
    case 'busy':
      return `${r.op} 被拒 BUSY：${r.activeOp}（job ${r.activeJob}）在跑，已 ${r.elapsedSec ?? '?'}s —— 正常拒绝，不是故障`
    case 'pending':
      return `job ${r.job} ${r.op} 窗口 ${r.windowSec ?? '?'}s 到点回 pending（已跑 ${r.elapsedSec ?? '?'}s，后台继续）`
    case 'stalled':
      return `看门狗：${r.op} 已 ${r.progressAgeSec ?? '?'}s 无输出（阈值 ${r.limitSec ?? '?'}s，已跑 ${r.elapsedSec ?? '?'}s）`
    case 'reload':
      return `reload${r.force ? '（force 强杀）' : ''}${r.op ? `：打断 ${r.op} job ${r.job}` : ''} → 新子进程 pid=${r.childPid ?? '?'} ready=${r.ready}　等待 ${r.waitedMs ?? '?'} ms　${r.opCount ?? '?'} 个 op`
    case 'reload_denied':
      return `reload 被拒：${r.op}（job ${r.job}）在跑 ${r.elapsedSec ?? '?'}s`
    case 'bad_request':
      return `${r.method ?? ''} ${r.route ?? ''} 请求不合法：${trim(r.message, 140)}`
    case 'daemon_error':
      return `${r.method ?? ''} ${r.route ?? ''} 处理异常：${trim(r.message, 160)}`
    default: {
      const { t, ts, kind, seq, ...rest } = r
      const s = JSON.stringify(rest)
      return s && s !== '{}' ? trim(s, 200) : ''
    }
  }
}

function renderTimeline(d) {
  const lines = []
  if (!d.records?.length) {
    lines.push(`流水账是空的（run ${d.run || '无'}）：${(d.notes ?? []).join('；') || d.logDir}`)
    return lines.join('\n')
  }
  lines.push(
    `run ${d.run}　${d.total} 条${d.matched != null && d.matched !== d.total ? `（筛后 ${d.matched} 条）` : ''}　${fmtBytes(d.bytes)}　${d.path}${d.parts > 1 ? `（分片 ${d.parts} 个）` : ''}`,
    '（build 的每一步单独缩进；seq 是回看时的锚点）',
  )
  for (const r of d.records) {
    lines.push(formatRecord(r))
  }
  lines.push(...runsTail(d.runs, d.run))
  return lines.join('\n')
}

function formatRecord(r) {
  const seq = `#${String(r.seq ?? '').padStart(3, ' ')}`
  const time = (r.t ?? '').slice(11, 23)
  if (r.kind === 'session') {
    return `${seq} ${time}  ● 桥启动 v${r.version ?? '?'}（Python ${r.python ?? '?'}，${r.ops ?? '?'} 个 op）`
  }
  if (r.kind === 'mark') {
    const doc = r.doc?.title ? `　[${r.doc.title}]` : ''
    return `${seq} ${time}  ★ ${r.note}${doc}`
  }
  if (r.kind === 'step') {
    const s = r.step ?? {}
    const what =
      s.op === 'sketch'
        ? `草图 ${s.on || '?'}　${s.n ?? 0} 个图元${s.shapes?.length ? `（${s.shapes.join('/')}）` : ''}`
        : `${s.op} 深 ${fmtNum(s.depth)}${s.end && s.end !== 'blind' ? ` ${s.end}` : ''}` +
          `${s.draft ? ` 拔模 ${fmtNum(s.draft)}°` : ''}${s.reverse ? ' 反向' : ''}`
    const feat = r.feature ? ` → ${r.feature}` : r.ok === false ? ' → 未生成' : ''
    return `      └ ${String(r.i ?? '').padStart(2, ' ')}. ${what}${feat}`
  }

  // op 行
  const head = `${seq} ${time}  ${(r.op ?? '').padEnd(8, ' ')} ${fmtMs(r.ms)}  ${r.ok ? 'ok  ' : 'FAIL'}`
  const bits = []
  if (!r.ok) bits.push(`${r.code || 'ERROR'}：${trim(r.msg, 90)}`)
  const res = r.res ?? {}
  if (res.volume != null) bits.push(`体积 ${fmtNum(res.volume)} mm³`)
  if (res.bbox) bits.push(`bbox ${res.bbox.map((v) => fmtNum(v)).join('×')}`)
  if (res.features?.length) bits.push(`特征 ${res.features.join('/')}`)
  if (res.title) bits.push(`文档 ${res.title}`)
  if (res.path) bits.push(res.path)
  if (res.closed) bits.push(`已关闭 ${Array.isArray(res.closed) ? res.closed.join('/') : res.closed}`)
  if (res.saved && res.saved !== true) bits.push(`存 ${res.saved}`)
  if (res.rolledBack) bits.push(`回滚 ${res.rolledBack}`)
  if (res.diag) bits.push(`diag ${res.diag}${res.faces != null ? `(${res.faces}面)` : ''}`)

  const doc = r.doc
  if (doc?.title) {
    const flags = [
      doc.solids === 0 ? '空壳' : `${doc.solids ?? '?'} 实体`,
      doc.dirty ? '未保存' : '已保存',
      doc.path ? '' : '未落盘',
    ].filter(Boolean)
    bits.push(`[${doc.title}｜${flags.join('，')}]`)
  } else if (doc?.open !== undefined) {
    bits.push(`（还开着 ${doc.open} 个文档）`)
  }
  if (r.note) bits.push(r.note)
  if (r.mem) bits.push(`内存 ${r.mem} MB`)
  return `${head}  ${bits.join('　')}`
}

function renderSummary(d) {
  const lines = []
  const segs = d.summary?.segments ?? []
  lines.push(`run ${d.run}　共 ${d.total} 条记录　${fmtBytes(d.bytes)}`)
  if (!segs.length) {
    lines.push('（还没有分段：这个 run 里没有 new/open 过）')
    return lines.join('\n')
  }
  segs.forEach((s, i) => {
    const ms = s.memFirst && s.memLast && s.memLast !== s.memFirst ? `　内存 ${s.memFirst}→${s.memLast} MB` : ''
    lines.push(
      `${i + 1}) ${s.title || '（无标题）'}　从 ${s.started?.slice(11, 19) ?? '?'} 的 ${s.startOp ?? '?'} 起` +
        `　${s.ops} 个 op / ${s.steps} 步`,
    )
    const facts = []
    if (s.volume != null) facts.push(`体积 ${fmtNum(s.volume)} mm³`)
    if (s.saved) facts.push(`存 ${s.saved}`)
    else facts.push('未落盘')
    if (s.closed) facts.push('已关闭')
    else facts.push('仍开着')
    lines.push(`   ${facts.join('　')}${ms}`)
    if (s.errors?.length) lines.push(`   出错：${s.errors.join('；')}`)
  })
  const runs = d.runs ?? []
  if (runs.length > 1) {
    lines.push('最近几个 run：')
    for (const r of runs) lines.push(`  - ${r.run}　${r.mtime}　${fmtBytes(r.bytes)}`)
  }
  return lines.join('\n')
}

function runsTail(runs, current) {
  const others = (runs ?? []).filter((r) => r.run !== current)
  if (!others.length) return []
  return ['', `更早的 run（想看就传 run=）：${others.map((r) => r.run).join('、')}`]
}

function fmtMs(ms) {
  const v = Number(ms) || 0
  if (v < 1000) return `${v} ms`.padEnd(7, ' ')
  return `${(v / 1000).toFixed(1)} s`.padEnd(7, ' ')
}

function fmtNum(n) {
  const v = Number(n)
  if (!Number.isFinite(v)) return '?'
  return Math.abs(v) >= 100 ? v.toFixed(1) : v.toFixed(2).replace(/\.?0+$/, '')
}

function fmtBytes(n) {
  const v = Number(n) || 0
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / 1024 / 1024).toFixed(1)} MB`
}

function trim(text, n) {
  const s = String(text ?? '')
  return s.length > n ? `${s.slice(0, n)}…` : s
}
