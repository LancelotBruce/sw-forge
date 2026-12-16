/**
 * 装配、干涉、BOM、参数扫描 —— 核心包补齐的四格。
 *
 * sw_forge_assembly 的 action：
 *   list / insert / fix / float —— 组件账
 *   mate —— 装配配合（2026-12-10 落地基准面；2026-12-11 补实体面；2026-12-17 补限位角度）
 *
 * mate 的两个对象可各写 plane（组件内基准面：前视/上视/右视）或 face
 * （实体面：按 kind/radiusMm/horizontal/pick 这些几何谓词筛）。同轴心配圆柱面，
 * 面重合配水平端面。别在同一次调用里把基准面和实体面混着用——两条选择路径
 * 分别走 SelectByID2 和 face.Select2，混用容易只选中一个。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

function round(n, digits = 2) {
  const v = Number(n)
  if (!Number.isFinite(v)) return n
  return Number(v.toFixed(digits))
}

export function makeAssemblyTools({ call }) {
  const assembly = defineTool({
    name: 'sw_forge_assembly',
    description: '列装配体组件，插入已有零件/子装配，固定或浮动组件，或在两个组件之间建配合（mate）。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: {
          type: 'string',
          enum: ['list', 'insert', 'fix', 'float', 'mate'],
          description: '要做什么，默认 list；mate=建配合（对象支持基准面或实体面）',
        },
        path: { type: 'string', description: 'insert 时必填：零件/子装配的绝对路径' },
        x: { type: 'number', description: 'insert 的期望 X（mm）' },
        y: { type: 'number', description: 'insert 的期望 Y（mm）' },
        z: { type: 'number', description: 'insert 的期望 Z（mm）' },
        config: { type: 'string', description: 'insert 时使用的配置名，留空用默认' },
        components: {
          type: 'array',
          items: { type: 'string' },
          description: 'fix/float 的目标组件名（Name2 全名或零件名前缀），空=全部',
        },
        top: { type: 'boolean', description: '只看顶层组件，默认 true' },
        mate_type: {
          type: 'string',
          enum: ['coincident', 'concentric', 'perpendicular', 'parallel', 'tangent', 'distance', 'angle', 'limit_angle', 'lock', 'symmetric'],
          description: 'mate 时的配合类型，默认 coincident（重合）；limit_angle=限位角度配合（需 min_angle_deg/max_angle_deg，a/b 顺序与 flip 决定角度从哪侧张开）',
        },
        a: {
          type: 'object',
          additionalProperties: false,
          description: 'mate 的第一个对象。plane 走基准面，face 走实体面（二选一）',
          properties: {
            component: { type: 'string', description: '组件名（Name2 全名或零件名前缀）' },
            plane: {
              type: 'string',
              description: '该组件内的基准面：front/top/right，或中文全名 前视基准面/上视基准面/右视基准面',
            },
            face: {
              type: 'object',
              additionalProperties: false,
              description:
                '该组件内的实体面，按几何谓词筛。同轴心配圆柱面（kind=cylinder, radiusMm），面重合配端面（kind=plane, horizontal=true, pick=min_z/max_z）',
              properties: {
                kind: { type: 'string', enum: ['cylinder', 'plane'], description: '面类型' },
                radiusMm: { type: 'number', description: '圆柱半径（mm），容差 0.05' },
                axis: {
                  type: 'array', items: { type: 'number' },
                  description: '圆柱轴向 [x,y,z]，可省略；允许反向',
                },
                normal: {
                  type: 'array', items: { type: 'number' },
                  description: '平面法向 [x,y,z]，可省略；允许反向',
                },
                horizontal: {
                  type: 'boolean',
                  description: '只要水平面（|nz|≈1）。找端面时必须给，否则侧面会混进来',
                },
                pick: {
                  type: 'string',
                  enum: ['first', 'min_z', 'max_z', 'min_radius', 'max_radius'],
                  description: '命中多个面时取哪个，默认 first',
                },
              },
              required: ['kind'],
            },
          },
          required: ['component'],
        },
        b: {
          type: 'object',
          additionalProperties: false,
          description: 'mate 的第二个对象，字段同 a',
          properties: {
            component: { type: 'string', description: '组件名（Name2 全名或零件名前缀）' },
            plane: { type: 'string', description: '该组件内的基准面：front/top/right' },
            face: {
              type: 'object',
              additionalProperties: false,
              description: '该组件内的实体面，写法同 a.face',
              properties: {
                kind: { type: 'string', enum: ['cylinder', 'plane'], description: '面类型' },
                radiusMm: { type: 'number', description: '圆柱半径（mm），容差 0.05' },
                axis: { type: 'array', items: { type: 'number' }, description: '圆柱轴向 [x,y,z]' },
                normal: { type: 'array', items: { type: 'number' }, description: '平面法向 [x,y,z]' },
                horizontal: { type: 'boolean', description: '只要水平面（|nz|≈1）' },
                pick: {
                  type: 'string',
                  enum: ['first', 'min_z', 'max_z', 'min_radius', 'max_radius'],
                  description: '命中多个面时取哪个，默认 first',
                },
              },
              required: ['kind'],
            },
          },
          required: ['component'],
        },
        distance_mm: { type: 'number', description: 'mate_type=distance 时的间距（mm）' },
        angle_deg: { type: 'number', description: 'mate_type=angle 时的夹角（度）；mate_type=limit_angle 时可给初始驱动角（度），越界会被钳在限位区间内' },
        min_angle_deg: { type: 'number', description: 'mate_type=limit_angle 时下限（度），必填（如 0）' },
        max_angle_deg: { type: 'number', description: 'mate_type=limit_angle 时上限（度），必填（如 180）' },
        flip: { type: 'boolean', description: '翻转配合方向（等 alignment 取 anti）；limit_angle 下即面板「翻转尺寸」FlipDimension' },
        align: {
          type: 'string',
          enum: ['closest', 'aligned', 'anti'],
          description: '对齐方式：closest=SW 自己选（默认）/ aligned=同向 / anti=反向',
        },
        doc: { type: 'string', description: '目标装配文档；留空用当前活动文档' },
      },
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('assembly', args, exec)
        if (d.action === 'list') {
          const lines = [`装配体 ${d.assembly}: ${d.count} 个组件（固定 ${d.fixed}，压缩 ${d.suppressed}）`]
          for (const c of d.components ?? []) {
            const flags = [
              c.fixed ? '固定' : '浮动',
              c.suppressed ? '压缩' : '',
              c.path ? '' : '未落盘',
              c.note ? c.note : '',
            ].filter(Boolean)
            lines.push(`  - ${c.name}（${c.config || '?'}）${flags.join('/')}${c.path ? ` ${c.path}` : ''}`)
          }
          if (!d.count) lines.push('  空装配：先用 action=insert 插零件')
          return { text: lines.join('\n') }
        }
        if (d.action === 'insert') {
          const at = d.component?.atMm
          const want = d.component?.requestedMm ?? []
          const lines = [
            `已插入 ${d.component?.name}（${d.component?.config || '?'}）`,
            `文件 ${d.component?.path || '(未落盘)'}`,
            at ? `实际位置 ${at.map((v) => round(v)).join(', ')} mm` : d.component?.positionNote || '位置读不到',
            `（请求位置 ${want.map((v) => round(v)).join(', ')} mm，SW 会自动对齐，以实际位置为准）`,
            `现在共 ${d.count} 个组件`,
          ]
          return { text: lines.join('\n') }
        }
        if (d.action === 'mate') {
          const pos = d.componentsAfterMm ?? {}
          const fmt = (p) => (p ? p.map((v) => round(v)).join(', ') : '未知')
          const lines = [
            `建了 ${d.type} 配合：${d.mate}（对齐 ${d.align}${d.flip ? '，翻转' : ''}）`,
            `选中 ${d.selectedCount} 个对象：${(d.selection ?? []).join(' × ') || '无'}`,
          ]
          if (d.distance_mm) lines.push(`间距 ${round(d.distance_mm)} mm`)
          if (d.type === 'limit_angle') {
            lines.push(`限位角度 ${round(d.min_angle_deg)}° ~ ${round(d.max_angle_deg)}°（驱动尺寸 ${d.driving?.param || 'D1@' + d.mate}）`)
            if (d.driving?.angleDeg != null) {
              lines.push(`当前驱动角 ${round(d.driving.angleDeg)}°` +
                (d.driving.clamped ? `（请求 ${round(d.driving.requestedDeg)}°，被限位钳制）` : ''))
            }
          } else if (d.angle_deg) lines.push(`夹角 ${round(d.angle_deg)} °`)
          lines.push(`配合后位置：a=${fmt(pos.a)}；b=${fmt(pos.b)} mm`)
          if (d.matesBefore != null || d.matesAfter != null) {
            lines.push(`配合数 ${d.matesBefore ?? '?'} → ${d.matesAfter ?? '?'}`)
          } else {
            lines.push('（配合数读不到：装配文档上 GetMates 在本机不可见）')
          }
          return { text: lines.join('\n') }
        }
        const skipped = (d.skipped ?? []).map((s) => `${s.name}(${s.why})`)
        return {
          text: `${d.action === 'fix' ? '固定' : '浮动'}了 ${d.changed?.length ?? 0} 个组件：${(d.changed ?? []).join(', ') || '无'}` +
            (skipped.length ? `\n跳过：${skipped.join(', ')}` : ''),
        }
      } catch (error) {
        return failure(error)
      }
    },
  })

  const interference = defineTool({
    name: 'sw_forge_interference_detection',
    description: '检查装配体干涉并给出重叠体积。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        coincident: { type: 'boolean', description: '把面贴合也算干涉（默认 false，贴合不算）' },
        limit: { type: 'integer', description: '最多返回多少对，默认 200' },
        doc: { type: 'string', description: '目标装配文档；留空用当前活动文档' },
      },
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('interference', args, exec)
        const lines = [`${d.assembly}：${d.verdict}（${d.seconds} s）`]
        if (d.count) {
          lines.push(`重叠总体积 ${round(d.totalVolumeMm3, 3)} mm³`)
          for (const pair of d.pairs ?? []) {
            const who = (pair.components ?? []).join(' × ') || '(组件名取不到)'
            lines.push(`  - ${who}：${round(pair.volumeMm3, 3)} mm³`)
          }
        }
        if ((d.optionsIgnored ?? []).length) lines.push(`（本版不支持的选项：${d.optionsIgnored.join(', ')}）`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })

  const bom = defineTool({
    name: 'sw_forge_bill_of_materials',
    description: '统计装配体物料明细。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        group_by: { type: 'string', enum: ['file', 'config'], description: 'file=按文件聚合，config=文件+配置分别算，默认 file' },
        top: { type: 'boolean', description: '只看顶层组件，默认 true' },
        doc: { type: 'string', description: '目标装配文档；留空用当前活动文档' },
      },
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('bom', args, exec)
        const lines = [`${d.assembly}：${d.itemCount} 项 / ${d.instanceCount} 件`]
        for (const item of d.items ?? []) {
          lines.push(`  ${item.qty} × ${item.file}（${item.config || '?'}）${item.fixed ? ` 固定 ${item.fixed}` : ''}`)
        }
        if (!d.itemCount) lines.push('  空装配，没有可统计的组件')
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })

  const study = defineTool({
    name: 'sw_forge_design_study',
    description: '批量试算尺寸变体，输出体积、质量和包围盒。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        variants: {
          type: 'array',
          description: '变体列表，最多 50 个',
          items: {
            type: 'object',
            additionalProperties: false,
            properties: {
              label: { type: 'string', description: '这个变体的名字，如 "t=10"' },
              dims: {
                type: 'object',
                additionalProperties: { type: 'number' },
                description: '尺寸全名 → mm 值',
              },
            },
            required: ['dims'],
          },
        },
        restore: { type: 'boolean', description: '结束后恢复原值，默认 true；只在明确要保留最后一次结果时才传 false' },
        doc: { type: 'string', description: '目标文档；留空用当前活动文档' },
      },
      required: ['variants'],
    },
    output: textOnly,
    timeoutMs: 600_000,
    async execute(args, exec) {
      try {
        const d = await call('study', args, exec)
        const lines = [`${d.document}：${d.count} 个变体，共 ${d.seconds} s`]
        for (const row of d.variants ?? []) {
          const dims = Object.entries(row.dims ?? {}).map(([k, v]) => `${k}=${v}`).join(' ')
          lines.push(
            `  ${row.label}: ${dims} → 体积 ${round(row.volumeMm3, 1)} mm³` +
              (row.bboxMm ? `，包围盒 ${row.bboxMm.map((v) => round(v)).join('×')}` : '') +
              `，重建 ${row.rebuild ? 'OK' : '有错'}，${row.seconds} s`,
          )
        }
        if (d.restored) lines.push(`恢复后体积 ${round(d.restored.volumeMm3, 1)} mm³（应等于扫描前）`)
        else lines.push('未恢复：尺寸停在最后一个变体（restore=false）')
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })

  return [assembly, interference, bom, study]
}
