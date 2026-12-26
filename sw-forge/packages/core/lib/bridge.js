/**
 * Python 桥：一行 JSON 进，一行 JSON 出。
 *
 * 为什么是 Python 而不是纯 Node：几何那套东西（面/边选择、SW COM 调用）
 * 已经在 dsh-sw-drawing 的 py/ 里跑通并踩平了 34 个坑，直接在 Node 里重写
 * 等于把那些坑再踩一遍。这边只负责"把请求送过去、把结果拿回来"。
 *
 * 协议极简，故意不用完整 JSON-RPC：
 *   写：{"id":1,"op":"status","args":{}}
 *   读：{"id":1,"ok":true,"data":{...}}  或  {"id":1,"ok":false,"code":"...","message":"..."}
 * 一行一条，UTF-8，读端按行切。Python 那边任何异常都必须转成 ok:false，
 * 绝不能让栈回溯混进 stdout——那条通道只许走 JSON。
 */

import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { delimiter } from 'node:path'
import { createInterface } from 'node:readline'

export class PyBridge {
  /**
   * @param {object} options
   * @param {string} options.python - 解释器，默认 py -3
   * @param {string[]} options.args - 解释器前置参数
   * @param {string} options.script - forge_server.py 绝对路径
   * @param {object} [options.logger]
   * @param {(text: string) => void} [options.onStderr] - Python 的 stderr 逐行回调，进日志不进结果
   * @param {() => string[]} [options.opPathProvider] - 每次启动时现取一次扩展 op 目录。
   *   做成回调而不是构造参数，是因为功能包可能在核心包之后才 apply，
   *   甚至是核心包已经跑过一次之后才装上——那时候才该带上它的 py 目录。
   */
  constructor({ python = 'py', args = ['-3'], script, logger, onStderr, opPathProvider }) {
    this.python = python
    this.args = args
    this.script = script
    this.logger = logger
    this.onStderr = onStderr
    this.opPathProvider = opPathProvider
    this.child = null
    this.pending = new Map()
    this.seq = 0
  }

  /** 起进程。已在跑就直接返回。 */
  start() {
    if (this.child && !this.child.killed) return this
    const env = { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' }
    // 功能包的 py/ 目录走这个变量传进去，Python 侧据此加载 ops_*.py。
    const extra = this.opPathProvider ? this.opPathProvider() : []
    if (extra.length > 0) env.SW_FORGE_OP_PATH = extra.join(delimiter)

    const child = spawn(this.python, [...this.args, this.script], {
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      env,
    })
    this.child = child

    createInterface({ input: child.stdout }).on('line', (line) => this.#onLine(line))
    createInterface({ input: child.stderr }).on('line', (line) => {
      this.logger?.debug?.(`[forge:py] ${line}`)
      this.onStderr?.(line)
    })

    child.on('exit', (code) => {
      for (const { reject, timer } of this.pending.values()) {
        clearTimeout(timer)
        reject(Object.assign(new Error(`forge_server 退出，代码 ${code}`), { code: 'PY_EXIT' }))
      }
      this.pending.clear()
      this.child = null
    })

    return this
  }

  #onLine(line) {
    const text = line.trim()
    if (text.length === 0) return
    let msg
    try {
      msg = JSON.parse(text)
    } catch {
      // Python 那边有人 print() 了调试信息。不当致命错误，记下来继续。
      this.logger?.warn?.(`[forge:py] 非 JSON 输出，已忽略: ${text.slice(0, 200)}`)
      return
    }
    const slot = this.pending.get(msg.id)
    if (!slot) return
    this.pending.delete(msg.id)
    clearTimeout(slot.timer)
    if (msg.ok) {
      const metaKeys = ['request_id', 'idempotent_replay', 'warning']
      if (msg.data && typeof msg.data === 'object' && !Array.isArray(msg.data)
        && metaKeys.some((key) => msg[key] !== undefined)) {
        const enriched = { ...msg.data }
        for (const key of metaKeys) {
          if (msg[key] !== undefined && enriched[key] === undefined) enriched[key] = msg[key]
        }
        slot.resolve(enriched)
      } else {
        slot.resolve(msg.data)
      }
    } else {
      const error = Object.assign(new Error(msg.message ?? '未知错误'), { code: msg.code ?? 'PY_ERROR' })
      // 结构化字段原样挂回 Error：request_id / outcome / requires_outcome_check 不能丢，
      // 否则调高一层只看到 code/message，超时后不知道该拿哪个 ID 去查状态。
      for (const key of ['retryable', 'retry_hint', 'blocked', 'request_id', 'outcome',
        'requires_outcome_check', 'data', 'legacy_code']) {
        if (msg[key] !== undefined) error[key] = msg[key]
      }
      error.payload = msg
      slot.reject(error)
    }
  }

  /**
   * 发一条请求，等它回来。
   * @param {string} op
   * @param {object} args
   * @param {AbortSignal} [signal]
   * @param {number} [timeoutMs]
   */
  request(op, args = {}, signal, timeoutMs = 180_000) {
    this.start()
    const id = ++this.seq
    // 桥层先保证每次请求都有 request_id：子进程被超时杀掉时，超时错误也能
    // 告诉调用方拿哪个 ID 去 status 查账本。调用方显式传的优先（才能跨重试复用）。
    const rawRid = args?.request_id
    const requestId = (typeof rawRid === 'string' && rawRid.trim())
      ? rawRid.trim()
      : (rawRid !== undefined && rawRid !== null && String(rawRid).trim())
        ? String(rawRid).trim()
        : `req-${randomUUID()}`
    const requestArgs = args && typeof args === 'object' && !Array.isArray(args)
      ? { ...args, request_id: requestId }
      : args
    return new Promise((resolve, reject) => {
      if (signal?.aborted) {
        reject(Object.assign(new Error('已取消'), { code: 'ABORTED' }))
        return
      }
      const timer = setTimeout(() => {
        this.pending.delete(id)
        // 只 reject 不杀进程的话，这个 op 还堵在 COM 里，Python 主循环不会再读
        // stdin，后续请求全滞在管道里——桥等于永久报废，直到 DSH 重启。
        // 所以超时即重置：杀进程，下一次 request 自动起新桥。
        // 注意：超时只代表结果未知/仍在运行，不代表没执行，不能自动重发。
        reject(Object.assign(
          new Error(`${op} 超时（${timeoutMs} ms），结果未知或仍在运行（request_id=${requestId}）`),
          {
            code: 'OPERATION_TIMEOUT',
            legacyCode: 'TIMEOUT',
            requestId,
            request_id: requestId,
            outcome: 'UNKNOWN_OR_RUNNING',
            requiresOutcomeCheck: true,
            requires_outcome_check: true,
            retryable: false,
          }))
        this.close()
      }, timeoutMs)

      const onAbort = () => {
        this.pending.delete(id)
        clearTimeout(timer)
        reject(Object.assign(new Error('已取消'), { code: 'ABORTED' }))
      }
      signal?.addEventListener('abort', onAbort, { once: true })

      this.pending.set(id, {
        resolve: (data) => {
          signal?.removeEventListener('abort', onAbort)
          resolve(data)
        },
        reject: (error) => {
          signal?.removeEventListener('abort', onAbort)
          reject(error)
        },
        timer,
      })

      this.child.stdin.write(JSON.stringify({ id, op, args: requestArgs }) + '\n')
    })
  }

  close() {
    // 先同步把在途请求全部拒掉，再杀进程——等 exit 事件回来才清理的话，
    // 调用方会先吃到一次 TIMEOUT 才拿到结果，日志里难分辨。
    const pend = [...this.pending.values()]
    this.pending.clear()
    for (const slot of pend) {
      clearTimeout(slot.timer)
      slot.reject(Object.assign(new Error('桥已重置（上一个请求超时或插件卸载）'), { code: 'BRIDGE_RESET' }))
    }
    this.child?.kill()
    this.child = null
  }
}