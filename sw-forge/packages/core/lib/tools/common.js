/**
 * 工具共用的外壳：返回格式、错误口径。
 *
 * 错误口径统一成 "CODE: 一句话"，和 dsh-solidworks、dsh-sw-drawing 一致，
 * 模型读起来不用猜是哪种失败。
 */

/** 只要文本结果的工具用这个 output。 */
export const textOnly = {
  schema: {
    type: 'object',
    additionalProperties: false,
    properties: { text: { type: 'string' } },
  },
  render: (_args, value) => [{ type: 'text', text: value.text }],
}

/**
 * 带图片的结果。schema 和 render 的形态照 @deepseek-ai/dsh 的约定：
 * render 把 attachment 转成 { type: 'image', attachment }，模型才真能看见。
 */
const IMAGE = {
  type: 'object',
  additionalProperties: false,
  properties: {
    attachmentId: { type: 'string' },
    mediaType: { type: 'string' },
    bytes: { type: 'integer' },
    width: { type: 'integer' },
    height: { type: 'integer' },
    name: { type: 'string' },
  },
}

export const withImage = {
  schema: {
    type: 'object',
    additionalProperties: false,
    properties: {
      text: { type: 'string' },
      images: { type: 'array', items: IMAGE },
    },
  },
  render: (_args, value) => [
    { type: 'text', text: value.text },
    ...(value.images ?? []).map((image) => ({ type: 'image', attachment: image })),
  ],
}

/** 把桥抛回来的错误转成模型能读懂的一句话。 */
export function failure(error) {
  const code = error?.code ?? 'INTERNAL'
  const message = error?.message ?? String(error)
  return { text: `${code}: ${message}` }
}

/**
 * 三验：体积、面积、特征树都得回读。
 * 不写这个，就会出现"体积对得上但形状不一样"那种假成功。
 */
export function verifyBlock(data) {
  const rows = []
  // 桥回的是 snake_case（volume_mm3 / surface_area_mm2 / mass_kg），早期调用方
  // 攒的是 camelCase。两种都认，否则几何数据会被静默吞掉、只剩特征树。
  const vol = data.volumeMm3 ?? data.volume_mm3
  const area = data.areaMm2 ?? data.surface_area_mm2
  const mass = data.massKg ?? data.mass_kg
  const size =
    Array.isArray(data.bbox?.size_mm) && data.bbox.size_mm.length === 3 ? data.bbox.size_mm : null
  if (hasNum(vol)) rows.push(`体积 ${round(vol)} mm³`)
  if (hasNum(area)) rows.push(`面积 ${round(area)} mm²`)
  if (hasNum(mass)) rows.push(`质量 ${round4(mass)} kg`)
  if (size) rows.push(`包围盒 ${size.map((v) => round(v)).join('×')} mm`)
  if (data.featureName) rows.push(`特征 ${data.featureName}`)
  if (data.bodyType) rows.push(`实体类型 ${data.bodyType}`)
  if (data.rebuildErrors !== undefined) {
    rows.push(data.rebuildErrors === 0 ? '重建无错误' : `重建错误 ${data.rebuildErrors} 处`)
  }
  return rows.join('，')
}

/**
 * 是不是一个可以报出来的数。
 *
 * 不能只写 `Number.isFinite(Number(v))`：`Number(null)` 和 `Number('')` 都是 0，
 * 上游给个 null 占位就会印出「体积 0 mm³」——把"没读到"伪装成"体积是零"。
 * 布尔也要挡掉（Number(false) === 0）。
 */
function hasNum(v) {
  if (v === undefined || v === null || v === '') return false
  if (typeof v === 'boolean') return false
  return Number.isFinite(Number(v))
}

function round(n) {
  return Math.round(Number(n) * 100) / 100
}

function round4(n) {
  return Math.round(Number(n) * 10000) / 10000
}