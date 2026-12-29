// 轻量配置 schema 占位：只覆盖插件配置使用的 object/string/array/natural 与 min/max/default。
function node(type, meta = {}) {
  return {
    type,
    ...meta,
    default(value) { this._default = value; return this },
    min(value) { this._min = value; return this },
    max(value) { this._max = value; return this },
    parse(value) { return value === undefined ? this._default : value },
  }
}

export default {
  object(shape) { return node('object', { shape }) },
  string() { return node('string') },
  array(inner) { return node('array', { inner }) },
  natural() { return node('natural') },
}
