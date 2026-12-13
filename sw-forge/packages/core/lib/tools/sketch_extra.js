/**
 * 草图两件：段长清点、草图镜像。
 *
 * sketch_lengths 的价值不在"总长是多少"，而在 segDetail——逐段端点能把
 * "轮廓被 SW 自动推理改形"照出来（60° 矩形被改成 4.596/4.98/5.329/7.093 就是靠它发现的）。
 * sketch_mirror 是零参 SketchMirror 的封装：全靠选择集，必须先选图元再选中心线。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

export function makeSketchExtraTools({ call }) {
  return [
    defineTool({
      name: 'sw_forge_sketch_lengths',
      description:
        '枚举草图逐段长度并求和（mm），可选回逐段端点。用来核对扫描路径展开长度，' +
        '以及抓"轮廓被 SW 改形"（总长看着对、逐段全变）。',
      parameters: {
        type: 'object',
        properties: {
          name: { type: 'string', description: '只看这一个草图（给草图名）。' },
          detail: { type: 'boolean', description: '是否列逐段长度与端点，默认 true。' },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 60_000,
      async execute(args, exec) {
        try {
          const want = args.detail ?? true
          const d = await call(
            'sketch_lengths',
            { name: args.name, doc: args.doc },
            exec,
          )
          const sketches = d.sketches ?? []
          if (!sketches.length) {
            return {
              text: args.name
                ? `没找到草图「${args.name}」（只认顶层 2D/3D 草图）`
                : '这个文档里没有草图',
            }
          }
          const lines = [`${sketches.length} 张草图，合计 ${round(d.total_mm)} mm`]
          for (const s of sketches) {
            if (s.error) {
              lines.push(`- ${s.name}：读取失败（${s.error}）`)
              continue
            }
            lines.push(
              `- ${s.name}：${s.segments} 段 / ${round(s.length_mm)} mm` +
                (s.type === '3DProfileFeature' ? '（3D 草图）' : ''),
            )
            const segs = s.segDetail ?? []
            if (want && segs.length) {
              const shown = segs.length <= 8 ? segs : segs.slice(0, 8)
              const row = shown
                .map((g, i) => `${i + 1}.${round(g.len)}${g.from ? ` ${pt(g.from)}` : ''}`)
                .join('  ')
              lines.push(
                `  段：${row}` + (segs.length > shown.length ? ` …共 ${segs.length} 段` : ''),
              )
              if (segs.length > shown.length) {
                lines.push('  段数多，改用 name 只查这一张，或看 segDetail 全量')
              }
            }
          }
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_sketch_mirror',
      description:
        '镜像草图里的图元（绕一条构造线/中心线），零参 SketchMirror 的封装——' +
        '别名参数全靠选择集，所以必须已经有构造线。默认镜像完留在草图编辑态。',
      parameters: {
        type: 'object',
        properties: {
          sketch: {
            type: 'string',
            description: '草图名。已在编辑态时可省略；不在编辑态必须给。',
          },
          about: {
            type: 'string',
            description:
              '当镜像线的草图实体：1 起的序号写成字符串（"1"）或实体名（如 Line3）。省略取第一条构造线。',
          },
          entities: {
            type: 'array',
            items: { type: 'string' },
            description: '要镜像的图元（序号字符串或名）。省略 = 全部非构造线图元。',
          },
          edit: { type: 'boolean', description: '镜像完是否留在草图编辑态，默认 true。' },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('sketch_mirror', args, exec)
          return {
            text:
              `镜像完成：草图「${d.sketch}」，绕 ${d.mirrorAbout}，` +
              `镜像 ${d.mirroredEntities} 条；图元 ${d.segmentsBefore} → ${d.segmentsAfter}` +
              `（+${d.added}）` +
              (d.stillEditing ? '，仍在草图编辑态' : '，已退出草图'),
          }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}

function round(n) {
  const v = Number(n)
  return Number.isFinite(v) ? Math.round(v * 100) / 100 : n
}

function pt(p) {
  return `(${p.map((v) => Math.round(Number(v) * 10) / 10).join(',')})`
}
