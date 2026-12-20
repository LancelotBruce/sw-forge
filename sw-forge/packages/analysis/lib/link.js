/**
 * 连回核心包的通道。
 *
 * 不 import 核心包的代码，只认三个 Symbol.for 键——这样即使两个包被装成
 * 两份独立的 node_modules，拿到的仍是同一个桥对象。
 *
 * 通道为什么不在这个包里起：SolidWorks 单实例，"当前选中的面/边"是全局状态。
 * 本包选好一个面，如果别的包另起一个 Python 进程，那个选择会被它覆盖。
 * 所以 Python 进程只由 sw-forge 起，本包只发 op 名过去。
 */

const BRIDGE_KEY = Symbol.for('sw-forge.bridge')
const OPDIR_KEY = Symbol.for('sw-forge.opDirs')
const CONFIG_KEY = Symbol.for('sw-forge.config')

/** 桥在不在。核心包没启用时返回 null。 */
export function getBridge() {
  return globalThis[BRIDGE_KEY] ?? null
}

/** 把本包的 py/ 目录登记给核心包，Python 侧据此加载 ops_feature.py。 */
export function addOpsDir(dir) {
  if (!Array.isArray(globalThis[OPDIR_KEY])) globalThis[OPDIR_KEY] = []
  const list = globalThis[OPDIR_KEY]
  if (!list.includes(dir)) list.push(dir)
  return list
}

/** 核心包的默认超时和目标文档。 */
export function bridgeConfig() {
  return globalThis[CONFIG_KEY] ?? { timeoutMs: 180_000, document: '' }
}

/**
 * 造一个 call(op, args, exec)。核心包没装上时不会在启动阶段炸，
 * 而是等真正调用工具时返回 BRIDGE_MISSING，用户能看懂是缺哪个包。
 */
export function makeCall(fallbackTimeoutSec = 180) {
  return async function call(op, args = {}, exec) {
    const bridge = getBridge()
    if (!bridge) {
      throw Object.assign(
        new Error('核心包 sw-forge 没有启用，这个工具拿不到 SolidWorks 通道。装好并启用 sw-forge 再试。'),
        { code: 'BRIDGE_MISSING' },
      )
    }
    const cfg = bridgeConfig()
    const timeoutMs = cfg.timeoutMs || fallbackTimeoutSec * 1000
    const payload = cfg.document ? { ...args, doc: args?.doc || cfg.document } : args
    return bridge.request(op, payload, exec?.signal, timeoutMs)
  }
}
