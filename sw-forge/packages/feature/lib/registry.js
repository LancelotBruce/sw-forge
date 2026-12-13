/**
 * 工具注册表（每个包各一份，互不干扰）。
 *
 * 重名在这里就炸，不拖到运行时。跨包重名由前缀区分（sw_feat_ / sw_surf_ / sw_mesh_ / sw_param_）。
 */

const registry = new Map()

const SNAKE = (key) => key.replace(/[A-Z]/g, (c) => `_${c.toLowerCase()}`)

// 兼容写法：schema 里是 camelCase（readOnly / outDir / saveAs），调用方常按本插件
// 几何参数的习惯写成 snake_case（read_only），而 additionalProperties:false 会把
// 未知键直接丢掉——参数静默失效。这里补一个 snake 别名，execute 前折算回原名。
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

export function allTools() {
  return [...registry.values()]
}
