/** 工具共用的外壳：返回格式、错误口径。和其他三个包保持一致。 */

export const textOnly = {
  schema: {
    type: 'object',
    additionalProperties: false,
    properties: { text: { type: 'string' } },
  },
  render: (_args, value) => [{ type: 'text', text: value.text }],
}

export function failure(error) {
  const code = error?.code ?? 'INTERNAL'
  const message = error?.message ?? String(error)
  return { text: `${code}: ${message}` }
}

/** 数字截两位，写结果时用。 */
export function round(n) {
  return Math.round(Number(n) * 100) / 100
}
