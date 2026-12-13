/**
 * 工具注册表。
 *
 * 存在的理由：dsh-sw-drawing 的 mcp_sw_server.py 里 call_tool 是一个
 * 从 755 行铺到 1210 行的 if/elif 巨兽，21 个工具已经难找，加到 30 个就该打架了。
 * 这里换成「自己声明、自动收集」：每个工具在自己的文件里 defineTool()，
 * index.js 只管遍历，不用记住谁是谁。
 *
 * 名字冲突在启动时就炸，不会拖到运行时才发现。
 */

const registry = new Map()

const SNAKE = (key) => key.replace(/[A-Z]/g, (c) => `_${c.toLowerCase()}`)

/**
 * 兼容写法：schema 里是 camelCase（readOnly / outDir / saveAs），
 * 调用方常按本插件的几何参数习惯写成 snake_case（read_only），
 * 而 additionalProperties:false 会把未知键直接丢掉——参数静默失效、回落到默认值。
 * 这里给每个 camelCase 键补一个 snake 别名，并在 execute 前折算回原名。
 */
function withAliases(tool) {
  const props = tool.parameters?.properties
  if (!props) return tool
  const aliases = []
  for (const key of Object.keys(props)) {
    if (!/[A-Z]/.test(key)) continue
    const alias = SNAKE(key)
    if (props[alias] !== undefined) continue
    props[alias] = {
      ...props[key],
      description: `${props[key].description ?? ''}（同 ${key}，兼容写法）`,
    }
    aliases.push([alias, key])
  }
  if (aliases.length === 0) return tool
  const inner = tool.execute
  tool.execute = (args, exec) => {
    if (!args || typeof args !== 'object') return inner(args, exec)
    const next = { ...args }
    for (const [alias, key] of aliases) {
      if (next[alias] !== undefined && next[key] === undefined) next[key] = next[alias]
      delete next[alias]
    }
    return inner(next, exec)
  }
  return tool
}

/**
 * @param {object} tool - dsh 工具定义：name / description / parameters / output / execute
 * @returns {object} 同一个对象，方便链式写
 */
export function defineTool(tool) {
  if (!tool || typeof tool.name !== 'string' || tool.name.length === 0) {
    throw new Error('defineTool: tool.name 必填')
  }
  if (typeof tool.execute !== 'function') {
    throw new Error(`defineTool(${tool.name}): tool.execute 必填`)
  }
  if (registry.has(tool.name)) {
    throw new Error(`defineTool: 工具名重复 ${tool.name}`)
  }
  registry.set(tool.name, withAliases(tool))
  return tool
}

/** 全部工具，按登记顺序。 */
export function allTools() {
  return [...registry.values()]
}

/** 按名取，测试用。 */
export function getTool(name) {
  return registry.get(name)
}

/** 工具名清单，写日志和自检用。 */
export function toolNames() {
  return [...registry.keys()]
}