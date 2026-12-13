/**
 * 桥的单例。
 *
 * 拆包之后，四个包都要连同一个 SolidWorks，但**只能有一条通道**：
 * SolidWorks 是单实例，而"当前选中了什么面、什么边"是全局状态。
 * 各包各起一个 Python 进程，一个包刚选好的面就会被另一个包的选择覆盖，
 * 圆角加到错的边上——这类错误还很难从返回值看出来。
 *
 * 所以：核心包独占进程，功能包只把 op 名发进来。单例挂在 globalThis 上，
 * 键用 Symbol.for（跨模块全局注册表），即使功能包的代码被复制了两份也共享同一个桥。
 *
 * 功能包那边不需要 import 这个文件，认同一组 Symbol 就行，
 * 见各包的 lib/link.js。
 */

import { PyBridge } from './bridge.js'

const BRIDGE_KEY = Symbol.for('sw-forge.bridge')
const OPDIR_KEY = Symbol.for('sw-forge.opDirs')
const CONFIG_KEY = Symbol.for('sw-forge.config')

/** 功能包登记自己的 py/ 目录，Python 侧据此加载 ops_*.py。 */
export function addOpsDir(dir) {
  const list = listOpsDirs()
  if (!list.includes(dir)) list.push(dir)
  return list
}

/** 已登记的 op 目录（同一个数组引用，桥每次启动时现取）。 */
export function listOpsDirs() {
  if (!Array.isArray(globalThis[OPDIR_KEY])) globalThis[OPDIR_KEY] = []
  return globalThis[OPDIR_KEY]
}

/** 功能包侧用：桥在不在。 */
export function getBridge() {
  return globalThis[BRIDGE_KEY] ?? null
}

/**
 * 起桥。已经有就直接复用（功能包先 apply、核心包后 apply 的情况也走这里）。
 * @returns {PyBridge}
 */
export function openBridge({ python, pythonArgs, script, logger, timeoutSec, document }) {
  const existing = globalThis[BRIDGE_KEY]
  if (existing) return existing

  const bridge = new PyBridge({
    python,
    args: pythonArgs,
    script,
    logger,
    opPathProvider: listOpsDirs,
  })

  globalThis[BRIDGE_KEY] = bridge
  globalThis[CONFIG_KEY] = {
    // 建模偶尔慢，给宽一点。功能包沿用同一份超时。
    timeoutMs: Math.max(10, Number(timeoutSec) || 180) * 1000,
    document: String(document || ''),
  }
  return bridge
}

/** 功能包读这个拿默认文档和超时。核心包没启用时返回保守默认值。 */
export function bridgeConfig() {
  return globalThis[CONFIG_KEY] ?? { timeoutMs: 180_000, document: '' }
}