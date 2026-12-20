/**
 * 草图四件：段长清点、草图镜像、转换实体引用、等距实体。
 *
 * sketch_lengths 的价值不在"总长是多少"，而在 segDetail——逐段端点能把
 * "轮廓被 SW 自动推理改形"照出来（60° 矩形被改成 4.596/4.98/5.329/7.093 就是靠它发现的）。
 * sketch_mirror 是零参 SketchMirror 的封装：全靠选择集，必须先选图元再选中心线。
 * sketch_convert 是 SketchUseEdge3 的封装（ConvertEntities 空转）：面→边界/内环、边→射线点选；
 * sketch_offset 是 SketchOffset2 的封装：先选源草图段再等距，方向/双向/Chain/端帽见 op 文档。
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

    defineTool({
      name: 'sw_forge_sketch_convert',
      description:
        '转换实体引用（SketchUseEdge3；ConvertEntities 在本机空转）：把实体边/面边界投影成草图图元。' +
        'faces=[面上一点 mm] 转面边界，edges=[边附近一点 mm] 射线选边逐条转；' +
        'loops=outer(默认 外边界/所选边) / inner(只内环) / all(外环+内环，两次调用)。' +
        '不在草图编辑态时用 sketch(已有草图名) 或 plane(front/top/right/基准面名) 或 face_point_mm+' +
        '可选 face_normal 在实体面上开新草图；edit 缺省还原调用前编辑态（原先不在编辑就退出、草图留树）。' +
        '判成功看 added>0（没选中时 SketchUseEdge3 也返回 True）。',
      parameters: {
        type: 'object',
        properties: {
          faces: {
            type: 'array',
            items: { type: 'array', items: { type: 'number' } },
            description: '落在实体面上的点 [x,y,z]（mm），转该面的边界（只对与草图面平行/正对的面实测有效）。',
          },
          edges: {
            type: 'array',
            items: { type: 'array', items: { type: 'number' } },
            description: '落在实体边附近/边上的点 [x,y,z]（mm），射线选边逐条转。',
          },
          loops: {
            type: 'string',
            enum: ['outer', 'inner', 'all'],
            description: '面边界档位：outer 外边界（默认）/ inner 只内环 / all 外环+内环。',
          },
          sketch: { type: 'string', description: '已有草图名（含被拉伸消耗的草图）。' },
          plane: { type: 'string', description: '新草图所在基准面：front/top/right 或基准面真名。' },
          face_point_mm: {
            type: 'array',
            items: { type: 'number' },
            description: '新草图直接开在实体面上：给面上一点 [x,y,z]（mm）。',
          },
          face_normal: {
            type: 'array',
            items: { type: 'number' },
            description: '与 face_point_mm 搭配的面法向（可选，消歧用）。',
          },
          edit: { type: 'boolean', description: '完事后是否留在草图编辑态；缺省还原调用前状态。' },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档（写操作建议显式给）。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('sketch_convert', args, exec)
          const missed = (d.missedFaces?.length ?? 0) + (d.missedEdges?.length ?? 0)
          return {
            text:
              `转换实体引用完成：草图「${d.sketch}」（loops=${d.loops}），` +
              `选中面 ${d.facesPicked} / 边 ${d.edgesPicked}` +
              (missed ? `，未命中点 ${missed} 个` : '') +
              `；图元 ${d.segmentsBefore} → ${d.segmentsAfter}（+${d.added}）` +
              (d.createdSketch ? `，新建于 ${d.createdOn}` : '') +
              (d.stillEditing ? '，仍在草图编辑态' : '，已退出草图'),
          }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_sketch_offset',
      description:
        '等距实体（SketchOffset2）：把草图里选中的图元等距偏移出一圈新图元。' +
        'distance 距离 mm（闭合环正数=外扩，方向反了取负或 flip:true）；both 双向；' +
        'chain 默认 true（选一段带整条连通环）；cap 0 不封口/1 圆弧帽/2 直线帽（仅开放链）；' +
        'make_construction 把源图元变构造线；segments 给 1 起序号（缺省全部非构造线）。' +
        '可用 sketch 指定草图（不在编辑态时按名进入）；edit 缺省还原调用前编辑态。判成功看 added>0。',
      parameters: {
        type: 'object',
        properties: {
          sketch: { type: 'string', description: '目标草图名；已在草图编辑态时可省略。' },
          distance: { type: 'number', description: '等距距离 mm（可为负；闭合环正数=外扩）。' },
          flip: { type: 'boolean', description: '反向（等价于把 distance 取负）。' },
          both: { type: 'boolean', description: '双向等距，默认 false。' },
          chain: { type: 'boolean', description: '选一段自动带整条连通环，默认 true。' },
          cap: { type: 'number', description: '开放链端帽：0 不封口（默认）/1 圆弧帽/2 直线帽。' },
          make_construction: { type: 'boolean', description: 'true 把源图元转成构造线，默认 false。' },
          add_dimensions: { type: 'boolean', description: '是否加等距驱动尺寸，默认 false。' },
          segments: {
            type: 'array',
            items: { type: 'number' },
            description: '要等距的图元序号（1 起）；省略 = 全部非构造线图元。',
          },
          edit: { type: 'boolean', description: '完事后是否留在草图编辑态；缺省还原调用前状态。' },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档（写操作建议显式给）。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('sketch_offset', args, exec)
          return {
            text:
              `等距完成：草图「${d.sketch}」，${d.distance} mm` +
              (d.both ? '（双向）' : '') +
              `，源图元 ${d.sourceSegments} 条；图元 ${d.segmentsBefore} → ${d.segmentsAfter}` +
              `（+${d.added}），总长 ${round(d.lengthBeforeMm)} → ${round(d.lengthAfterMm)} mm` +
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
