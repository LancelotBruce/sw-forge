/**
 * 文档三件套：新建、打开、保存。
 *
 * 三个社区主力插件都有这三样，而且都踩过同样的坑：
 *   - 打开默认只读，改东西要显式说
 *   - 保存默认不覆盖源文件，要覆盖得自己开口
 *   - 新建出来的文档没有名字，不给路径就存不了
 * 这里把这三条写进默认值里，不留给模型去猜。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const DOC = {
  type: 'string',
  description: '目标文档的标题或路径。省略时用当前活动文档。',
}

export function makeDocumentTools({ call }) {
  return [
    defineTool({
      name: 'sw_forge_new',
      description: '新建空文档（零件、装配或工程图）。',
      parameters: {
        type: 'object',
        properties: {
          type: {
            type: 'string',
            enum: ['part', 'assembly', 'drawing'],
            description: '文档类型，默认 part。0.1.0 只有 part 能继续建模。',
          },
          template: {
            type: 'string',
            description: '模板全路径（.prtdot / .asmdot / .drwdot）。省略时用 SW 里设置的默认模板。',
          },
          launch: {
            type: 'boolean',
            description: 'SolidWorks 没开着时是否由本工具启动它。默认 false——先自己开好再调。',
          },
          force: {
            type: 'boolean',
            description: '跳过文档预算守卫，强制新建。默认 false——循环里反复 new 会被守卫拒绝。',
          },
          maxNewDocs: {
            type: 'integer',
            description: '本次会话允许连续新建的文档数上限，默认 2（第 3 次起被拒 DOC_BUDGET_REPEAT_NEW）。打开或保存一次后重新计数。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 150_000,
      async execute(args, exec) {
        try {
          const d = await call('new', { ...args, force: args.force ?? false, maxNewDocs: args.maxNewDocs ?? 2 }, exec)
          return { text: `已新建${d.type}：${d.title}${d.untitled ? '（未命名，还没落盘）' : ''}` }
        } catch (error) {
          return guardFailure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_open',
      description: '打开指定路径的文档。',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: '文件绝对路径，支持 .sldprt / .sldasm / .slddrw。' },
          readOnly: {
            type: 'boolean',
            description: '只读打开，默认 true。要建模改尺寸必须传 false。',
          },
          launch: {
            type: 'boolean',
            description: 'SolidWorks 没开着时是否启动它。默认 false。',
          },
          lightweight: {
            type: 'boolean',
            description:
              '装配体以轻化形式载入子件，不占独立文档窗口。默认 false——需要改子件尺寸时先还原轻化文档。',
          },
          force: {
            type: 'boolean',
            description: '跳过文档预算守卫（总数上限）。默认 false。',
          },
        },
        required: ['path'],
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 150_000,
      async execute(args, exec) {
        try {
          const d = await call('open', { ...args, force: args.force ?? false }, exec)
          return {
            text: `已打开${d.type}：${d.title}${d.readOnly ? '（只读）' : '（可编辑）'}${d.lightweight ? '（轻化）' : ''}\n${d.path}`,
          }
        } catch (error) {
          return guardFailure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_close',
      description: '关闭文档，释放内存；脏文档必须显式传 save:true（保存后关）或 save:false（丢弃改动直接关），不再静默落盘。',
      parameters: {
        type: 'object',
        properties: {
          doc: {
            type: 'string',
            description: '要关的文档标题或路径。省略则按 all / untitled 批量处理。',
          },
          all: {
            type: 'boolean',
            description: '关掉本插件建的全部文档（含已落盘的）。默认 true——save 完直接 close({}) 就会释放。',
          },
          untitled: {
            type: 'boolean',
            description: '只关还没落盘的。传 true 才启用这个保守姿势；默认 false。',
          },
          save: {
            type: 'boolean',
            description: '必须显式指定：true=有改动先保存再关；false=丢弃未保存改动直接关。脏文档不传 save 会报 SAVE_REQUIRED，不再默认自动落盘。',
          },
          saveAs: {
            type: 'string',
            description: '未命名文档的落盘路径。省略则自动存到 outDir（文件名带时间戳）。',
          },
          outDir: {
            type: 'string',
            description: '自动落盘目录，默认 $SW_FORGE_WORK\\out；可用 SW_FORGE_OUT_DIR 或配置文件覆盖。',
          },
          force: {
            type: 'boolean',
            description:
              '强制关闭不是本插件建的文档。默认 false——保护用户自己开着的件，除非用户明确要求别传。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 180_000,
      async execute(args, exec) {
        try {
          const d = await call('close', args, exec)
          const closed = d.closed ?? []
          if (closed.length === 0) {
            const head = d.failed?.length ? `没有文档被关闭：\n${d.failed.map((f) => `  ${f.title ?? '?'} — ${f.error}`).join('\n')}` : null
            if (head) return { text: head }
            return { text: d.note ?? '没有需要关闭的文档。' }
          }
          const lines = [`已关闭 ${closed.length} 个文档：`]
          for (const c of closed) {
            const tag = c.savedPath || c.path || '未落盘'
            const note = c.saved ? '（已保存）' : c.dirty ? '（有未保存改动）' : ''
            lines.push(`  ${c.title} — ${tag}${note}`)
          }
          if (d.remaining?.length) lines.push(`仍打开：${d.remaining.join('、')}`)
          const m = d.memoryMb ?? {}
          if (typeof m.freed === 'number' && m.freed > 0) {
            lines.push(`SolidWorks 内存 ${m.before} MB → ${m.after} MB（回收 ${m.freed} MB）`)
          } else if (typeof m.after === 'number') {
            lines.push(`SolidWorks 内存 ${m.after} MB`)
          }
          if (d.failed?.length) {
            lines.push(`有 ${d.failed.length} 个没关掉：`)
            for (const f of d.failed) lines.push(`  ${f.title ?? '?'} — ${f.error}`)
          }
          return { text: lines.join('\n') }
        } catch (error) {
          if (error?.code === 'NOT_MINE') {
            return { text: `没关：${error.message}` }
          }
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_save',
      description: '保存文档，或另存到新路径。装配体默认做保存前后状态对账，防止保存前重建让齿轮配合/限位角度跳支路；稳定装配体可传 rebuild:false 受控免重建。',
      parameters: {
        type: 'object',
        properties: {
          path: {
            type: 'string',
            description: '另存的目标路径。省略则原地保存。目录不存在会自动建。',
          },
          overwrite: {
            type: 'boolean',
            description: '另存目标已存在时是否覆盖，默认 false（拒绝覆盖，保护原文件）。',
          },
          hash: {
            type: 'boolean',
            description: '保存后回读文件 sha256 回执，默认 true；交付时把 sha256 一起报。',
          },
          rebuild: {
            type: 'boolean',
            description: '保存前是否重建，默认 true。false=受控免重建（跳过 EditRebuild3，原地用 Save2(1) 静默保存），用于保存前重建会跳支路的稳定装配体；与 precheck=true 不兼容。',
          },
          verify: {
            type: 'boolean',
            description: '保存前后装配状态对账，默认 true：核对配合数/名称/类型/引用、角度配合 D1、组件位姿；任一变化报 SAVE_STATE_CHANGED 并中止/回滚。非装配体自动跳过。',
          },
          verify_interference: {
            type: 'boolean',
            description: '附加干涉基线对比（默认 false，较慢）：保存前抓干涉基线，保存后复测；干涉对数量变化或总体积比基线增加超过容差则失败回滚。',
          },
          interference_tol_mm3: {
            type: 'number',
            description: 'verify_interference 的干涉总体积容差（mm³），默认 0.01。',
          },
          rebind_doc: {
            type: 'boolean',
            description: '确认要写当前目标（收到 SW_INSTANCE_MISMATCH 后重新绑定），默认 false；SW 重启后重开目标也会 PID 变化，确认是同一件再加 true。',
          },
          own_user_doc: {
            type: 'boolean',
            description: '确认这是用户自己开的文档（收到 USER_DOC_UNCONFIRMED 后放行），默认 false。',
          },
          plan: {
            type: 'boolean',
            description: '两步提交预检：只检查不执行，返回 plan_digest。',
          },
          plan_digest: {
            type: 'string',
            description: '两步提交：同参数预检后带 digest 正式提交。',
          },
          doc: DOC,
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('save', args, exec)
          const parts = [`已保存：${d.path}（${fmtBytes(d.bytes)}）`]
          if (d.rebuildSkipped) parts.push('免重建')
          if (d.guard?.checked) {
            const angleCount = Object.keys(d.guard.angleParams || {}).length
            parts.push(`状态校验通过：${d.guard.mateCount} 配合 / ${angleCount} 角度参数 / ${d.guard.componentCount} 组件`)
            if (d.guard.interference?.count !== undefined) {
              parts.push(`干涉基线 ${d.guard.interference.count} 处 / ${d.guard.interference.totalVolumeMm3} mm³`)
            }
          }
          if (d.warning) parts.push(d.warning)
          return { text: parts.join('；') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}

/**
 * 文档预算守卫的拒绝消息：错误码能直接看出是"空壳超限"还是"总数超限"。
 * 其余错误原样透传。
 */
function guardFailure(error) {
  const code = error?.code
  if (code === 'DOC_BUDGET_BLANK' || code === 'DOC_BUDGET_TOTAL' || code === 'DOC_BUDGET_REPEAT_NEW') {
    return { text: `文档预算守卫：${error.message ?? String(error)}` }
  }
  return failure(error)
}

function fmtBytes(n) {
  const v = Number(n) || 0
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / 1024 / 1024).toFixed(1)} MB`
}