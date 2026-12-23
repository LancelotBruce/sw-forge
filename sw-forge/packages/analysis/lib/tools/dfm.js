/**
 * sw_forge_dfm_review —— 工艺自检（3D 打印 / CNC / 钣金 / 激光 / 注塑）。
 *
 * 这一层不做几何测量，只做"声明式规则复核"：你在 SolidWorks 里画出来的件，
 * 把材料、壁厚、成型空间这类工艺参数报上来，工具拿内置或自定义的工艺档位去卡
 * 阈值，回一份带 check id 的清单。包络和文件指纹由 SolidWorks 实测补，不靠猜。
 *
 * 为什么要它：画完就直接导 STL 去打，是体验馆场景里最容易翻车的一步——
 * 壁厚 0.6 的薄片、超出成型空间的壳体，切片软件不拦，打印机替你拦。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const PROCESS_ENUM = ['3d_printing', 'machining', 'sheet_metal', 'laser_cutting', 'injection_molding', 'edm', 'turning']

// Schema 定稿（2026-12-10 夜，四条拍板，改之前先读这段）：
//   1. material 升为必填 —— 材料是 DFM 工艺校验的基线前提，Schema 层直接拦，比让引擎进 blocked 省一轮交互；
//   2. holes 保持可选数组 —— 自动特征名解析覆盖不了普通拉伸切除，显式入口是当前唯一的补洞手段；
//      HoleWizard5 落地后再逐步提高 holesAuto 占比，不提前把契约收紧；
//   3. profiles 不设默认值 —— 强制显式传参，杜绝隐式绑定某台具体设备造成无声误判；
//      不传就是"只走基础规则"，引擎侧 _resolve_profiles([]) 返回空列表，不会偷偷加载档位；
//   4. 不加 strict —— 保持"工具正常返回结构化文本、风险项进报告清单"的契约，
//      调用方要能完整读到 reviewFindings 与证据字段，不能被一个开关截断成异常。
// 内置 4 个工艺档的阈值作为通用下界暂不改；遇到具体产线/耗材再传自定义 .json 或加档位。

const SOLID_INPUTS = {
  process: {
    type: 'string',
    enum: PROCESS_ENUM,
    description:
      '制造工艺。3d_printing 走壁厚/成型空间/悬垂；machining 走壁厚/最小钻径/内角半径；' +
      'sheet_metal 要 bendRadius 与 kFactor；laser_cutting 要 kerf；edm 走壁厚/孔槽/内角/割缝；turning 走壁厚/孔槽/内角/深径比。',
  },
  material: {
    type: 'string',
    description: '材料名（必填），必须和档位 allowedMaterials 对得上（例如 PLA、铝合金6061）。材料是工艺校验的基线前提，缺了整份复核没有意义。',
  },
  wallThickness: {
    type: 'number',
    description: '零件最小壁厚（mm）。所有工艺都必填——这是 DFM 判断的基准，读不到就得你声明。',
  },
  buildVolume: {
    type: 'array',
    items: { type: 'number' },
    minItems: 3,
    maxItems: 3,
    description: '成型/行程空间 [X,Y,Z]（mm）。3d_printing 必填，不填引擎会 blocked。',
  },
  maxUnsupportedOverhangDeg: {
    type: 'number',
    description: '最大免支撑悬垂角（度）。不给只能给 warning，因为不知道你的打印方向。',
  },
  subProcess: {
    type: 'string',
    enum: ['fdm', 'sla'],
    description: '3D 打印子工艺。只影响"没给档位时"的推荐壁厚默认值：fdm 1.2、sla 0.8。',
  },
  profiles: {
    type: 'array',
    items: { type: 'string' },
    description:
      '工艺档位，可写别名（fdm / x1c / sla / cnc / edm / turning / sheet / laser / injection）或 .json 绝对路径。' +
      '**没有默认档位**：不传就只走基础规则，不隐式绑定任何具体设备。' +
      '多个档位按"能力交集"合并：最小要求取严、最大能力取小，后加载的不能放宽先前约束。',
  },
  rule_packs: {
    type: 'array',
    description:
      '可选自定义 DFM JSON 规则包（路径或对象，schema=cadstudio.dfm-rules 1.0）。同 id 覆盖内置包；' +
      '省略时使用内置规则包（cnc / printability / sheet2d / edm / turning 均为 active）。',
    items: { oneOf: [{ type: 'string' }, { type: 'object' }] },
  },
  holes: {
    type: 'array',
    description:
      '显式声明的孔（可选）。自动识别只认特征名里带 Φ 的孔，普通拉伸切除识别不到，读不准时用它补齐，' +
      '否则孔径类检查会少算。等 HoleWizard5 落地后再逐步减少手填依赖。',
    items: {
      type: 'object',
      additionalProperties: false,
      properties: {
        diameter: { type: 'number', description: '孔径（mm）。' },
        depth: { type: 'number', description: '孔深（mm），用于深径比检查。' },
        x: { type: 'number', description: '孔心 X（mm）。' },
        y: { type: 'number', description: '孔心 Y（mm）。' },
        id: { type: 'string', description: '标签，报告里用它指认这个孔。' },
      },
      required: ['diameter'],
    },
  },
  minimumDrillDiameter: { type: 'number', description: '供应商最小钻径（mm），machining 用。' },
  internalCornerRadius: { type: 'number', description: '内角半径/刀尖圆角/电极丝半径（mm），machining / edm / turning 用。' },
  bendRadius: { type: 'number', description: '折弯内半径（mm），sheet_metal 用。' },
  kFactor: { type: 'number', description: 'K 因子（0.2~0.55），sheet_metal 用。' },
  kerf: { type: 'number', description: '割缝（mm），laser_cutting / edm 用。' },
  doc: { type: 'string', description: '目标文档标题；不给用当前活动文档。' },
}

const SEVERITY_RANK = { critical: 0, high: 1, medium: 2, low: 3 }

function fmt(n) {
  if (n === null || n === undefined || n === '') return '-'
  const value = Number(n)
  if (!Number.isFinite(value)) return String(n)
  return String(Math.round(value * 1000) / 1000)
}

function extras(check) {
  const skip = new Set(['id', 'status', 'severity', 'message'])
  const parts = []
  for (const [key, value] of Object.entries(check)) {
    if (skip.has(key) || value === null || value === undefined) continue
    let text = typeof value === 'object' ? JSON.stringify(value) : String(value)
    if (text.length > 160) text = text.slice(0, 157) + '...'
    parts.push(`${key}=${text}`)
  }
  return parts.length ? ` [${parts.join(' ')}]` : ''
}

function renderReport(data) {
  const report = data?.report ?? {}
  const collect = data?.collect ?? {}
  const checks = Array.isArray(report.checks) ? [...report.checks] : []
  const fail = checks.filter((c) => c.status === 'fail')
  const warn = checks.filter((c) => c.status === 'warning')
  const pass = checks.filter((c) => c.status === 'pass')
  const rank = (c) => SEVERITY_RANK[c.severity] ?? 9
  fail.sort((a, b) => rank(a) - rank(b))
  warn.sort((a, b) => rank(a) - rank(b))

  const process = report.process || collect.processHint || '(未指定)'
  const lines = [
    `DFM 复核 · ${process} · 结论 ${report.status ?? '?'}` +
      `（通过 ${pass.length} / 警告 ${warn.length} / 不通过 ${fail.length}）`,
  ]

  const profileIds = (report.profiles ?? []).filter((p) => p.applicable).map((p) => p.id)
  if (profileIds.length) {
    const volume = report.effectiveProfileLimits?.buildVolume || report.effectiveProfileLimits?.workEnvelope
    const wall = report.effectiveProfileLimits?.minimumWallThickness
    const bits = [
      volume ? `${volume.map(fmt).join('×')}` : '',
      wall !== undefined ? `壁厚下限 ${fmt(wall)}` : '',
    ].filter(Boolean)
    lines.push(`档位 ${profileIds.join(' + ')}${bits.length ? `（${bits.join('，')}）` : ''}`)
  } else if ((report.profiles ?? []).length) {
    lines.push('档位：全部不适用于当前工艺，已忽略')
  }
  const packIds = (report.rulePacks ?? []).filter((p) => p.applicable).map((p) => p.id)
  if (packIds.length) lines.push(`规则包 ${packIds.join(' + ')}（${Object.keys(report.effectiveRules ?? {}).length} 条规则）`)

  if (fail.length) {
    lines.push('不通过：')
    for (const c of fail) {
      lines.push(`  ✗ ${c.id}（${c.severity}）${c.message}${extras(c)}`)
    }
  }
  if (warn.length) {
    lines.push('警告：')
    for (const c of warn) {
      lines.push(`  ! ${c.id}（${c.severity}）${c.message}${extras(c)}`)
    }
  }
  if (pass.length) {
    lines.push(`通过：${pass.map((c) => c.id).join('、')}`)
  }
  if ((report.missingInputs ?? []).length) {
    lines.push(`缺少关键输入：${report.missingInputs.join('、')}`)
  }
  if (report.error_code) lines.push(`错误码：${report.error_code}`)

  const envelope = collect.envelopeSource ? `包络来源 ${collect.envelopeSource}` : ''
  const holes = `孔 ${collect.holesUsed ?? 0} 个（声明 ${collect.holesDeclared ?? 0}、自动 ${collect.holesAuto ?? 0}）`
  lines.push(
    `采集：${[envelope, holes].filter(Boolean).join('；')}，特征 ${collect.featureCount ?? 0} 项` +
      (collect.brepEvidence ? '，B-Rep 指纹已绑定' : '，未绑定 B-Rep'),
  )
  if (collect.brepNote) lines.push(`说明：${collect.brepNote}`)
  if (collect.volumeMm3 !== undefined) {
    lines.push(`实测：体积 ${fmt(collect.volumeMm3)} mm³，表面积 ${fmt(collect.surfaceAreaMm2)} mm²`)
  }
  const artifact = (report.artifacts ?? [])[0]?.path || report.reportPath
  if (artifact) lines.push(`报告：${artifact}`)
  const limits = report.limitations ?? []
  if (limits.length) lines.push(`限制：${limits.join(' / ')}`)
  lines.push(`耗时 ${collect.elapsedMs ?? '?'} ms`)
  return lines.join('\n')
}

export function makeDfmTools({ call }) {
  return [
    defineTool({
      name: 'sw_forge_dfm_review',
      description:
        '对当前零件做 DFM 工艺自检（壁厚、成型空间、悬垂、最小孔径、折弯与割缝）。' +
        '返回带 check id 的清单，顶层结论固定为 review_required 或 blocked——它给的是风险清单，不是制造认证。',
      parameters: {
        type: 'object',
        properties: SOLID_INPUTS,
        required: ['process', 'material', 'wallThickness'],
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const data = await call('dfm_review', args, exec)
          return { text: renderReport(data) }
        } catch (error) {
          return failure(error)
        }
      },
    }),
    defineTool({
      name: 'sw_forge_dfm_profiles',
      description: '列出内置工艺档位（id、适用工艺、阈值、指纹）与内置 DFM 规则包（active/reserved），不碰 SolidWorks。',
      parameters: { type: 'object', properties: {}, additionalProperties: false },
      output: textOnly,
      timeoutMs: 30_000,
      async execute(_args, exec) {
        try {
          const data = await call('dfm_profiles', {}, exec)
          const profiles = data.profiles ?? []
          const lines = [`内置档位 ${profiles.length} 个（${data.dir}）`]
          for (const item of profiles) {
            if (item.error) {
              lines.push(`  ✗ ${item.file}：${item.error}`)
              continue
            }
            lines.push(`  · ${item.id}（${item.processes.join('/')}）${item.description || ''}`)
            const limits = Object.entries(item.limits ?? {}).map(([key, value]) => {
              const text = Array.isArray(value)
                ? value.map(fmt).join('/')
                : typeof value === 'object'
                  ? JSON.stringify(value)
                  : typeof value === 'boolean'
                    ? String(value)
                    : fmt(value)
              return `${key}=${text}`
            })
            lines.push(`      ${limits.join('  ')}`)
          }
          const packs = data.rulePacks ?? []
          lines.push(`内置规则包 ${packs.length} 个（${data.rulesDir ?? ''}）`)
          for (const item of packs) {
            if (item.error) {
              lines.push(`  ✗ ${item.file}：${item.error}`)
              continue
            }
            lines.push(`  · ${item.id}（${item.state}/${item.processes.join('/')}）规则 ${(item.ruleIds ?? []).length} 条`)
          }
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}
