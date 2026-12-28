/**
 * sw_forge_sketch_face：在实体面上画草图（补齐清单 2.1）。
 *
 * 与 sw_forge_build 的 sketch 步骤的区别：那个只能画在 front/top/right 基准面上，
 * 这个能画在任意实体面上（顶面、孔壁面、回转面……），孔位/筋位/异形定位都靠它。
 *
 * 坐标：entities 里的点由 coords 显式指定语义（2026-12-28）：
 *   auto（默认）2 元点按草图局部 [u,v]，3 元点按模型 [x,y,z] mm；
 *   local 一律草图局部 [u,v]/[u,v,0]；model 一律 3 元模型坐标。
 * Python 侧用 ModelToSketchTransform 换算，回包同时给模型 mm 与草图局部 mm。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const SKETCH_ENTITY_REF = {
  oneOf: [
    { type: 'integer', minimum: 0 },
    {
      type: 'object',
      properties: {
        index: { type: 'integer', minimum: 0 },
        seg: { type: 'integer', minimum: 0 },
      },
      required: ['index'],
      additionalProperties: false,
    },
  ],
}

// 约束引用：实体（整数/{index,seg}）或点级引用（point/center_of/endpoint_of）。
const SKETCH_CONSTRAINT_REF = {
  description:
    '实体引用（整数或 {"index":i,"seg":j}），或点引用：' +
    '{"point":i}（GetSketchPoints2 下标，0 起）、{"point":[x,y]}（草图局部 mm）、' +
    '{"center_of":实体引用}、{"endpoint_of":实体引用,"which":"start"|"end"}',
  oneOf: [
    ...SKETCH_ENTITY_REF.oneOf,
    {
      type: 'object',
      properties: {
        point: { type: 'integer', minimum: 0 },
      },
      required: ['point'],
      additionalProperties: false,
    },
    {
      type: 'object',
      properties: {
        point: {
          type: 'array',
          items: { type: 'number' },
          minItems: 2,
          maxItems: 3,
        },
        tolerance_mm: { type: 'number', minimum: 0 },
        tol: { type: 'number', minimum: 0 },
      },
      required: ['point'],
      additionalProperties: false,
    },
    {
      type: 'object',
      properties: {
        center_of: SKETCH_ENTITY_REF,
      },
      required: ['center_of'],
      additionalProperties: false,
    },
    {
      type: 'object',
      properties: {
        endpoint_of: SKETCH_ENTITY_REF,
        which: { type: 'string', enum: ['start', 'end'] },
      },
      required: ['endpoint_of'],
      additionalProperties: false,
    },
  ],
}

export function makeSketchTool({ call }) {
  return defineTool({
    name: 'sw_forge_sketch_face',
    description: '在实体面的平面上画草图。',
    parameters: {
      type: 'object',
      properties: {
        face_point_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '模型空间 [x,y,z] mm，选面时用（距面最近的点胜出）',
        },
        face_normal: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '法向量，选面时用（与面法向点积 > 0.98 的面胜出）',
        },
        entities: {
          type: 'array',
          description: '草图图元，至少一个；点坐标语义由 coords 决定（默认 auto：2 元=草图局部，3 元=模型 mm）',
          items: {
            type: 'object',
            properties: {
              type: {
                type: 'string',
                enum: ['line', 'centerline', 'rectangle', 'circle', 'arc', 'polyline', 'point'],
              },
              from: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 3 },
              to: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 3 },
              length: {
                type: 'number',
                minimum: 0,
                description: '极坐标式直线长度 mm；与 angle_deg 一起用，此时不要给 to',
              },
              angle_deg: {
                type: 'number',
                description: '极坐标式直线方向角（度），相对草图 +X 逆时针为正；与 length 一起用',
              },
              through: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 3 },
              corner: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 3 },
              opposite: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 3 },
              center: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 3 },
              diameter: { type: 'number', description: '圆直径 mm' },
              radius: { type: 'number', description: '圆半径 mm（与 diameter 二选一）' },
              points: {
                type: 'array',
                items: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 3 },
                description: 'polyline 折点（按顺序）；circle 三点圆给 3 点；rectangle 三点矩形给 3 点（前两点为边，第三点定宽）',
              },
              closed: { type: 'boolean', description: 'polyline 是否自动闭合，默认 true' },
            },
            required: ['type'],
          },
        },
        constraints: {
          type: 'array',
          description:
            '几何关系（退出草图前施加）。a/b 为 entities 下标或点级引用（point/center_of/endpoint_of）；' +
            'tangent/concentric/collinear/parallel/perpendicular/equal/coincident/midpoint 需要两个对象，' +
            'horizontal/vertical/fix 只给 a。多段实体可用 {"index":i,"seg":j} 指定段。' +
            '端点坐标相同会自动重合，无需显式声明。',
          items: {
            type: 'object',
            properties: {
              type: {
                type: 'string',
                enum: [
                  'tangent', 'concentric', 'collinear', 'horizontal', 'vertical',
                  'parallel', 'perpendicular', 'equal', 'coincident', 'midpoint', 'fix',
                ],
              },
              a: SKETCH_CONSTRAINT_REF,
              b: SKETCH_CONSTRAINT_REF,
            },
            required: ['type', 'a'],
            additionalProperties: false,
          },
        },
        dimensions: {
          type: 'array',
          description:
            '驱动尺寸（退出草图前施加）。radius/diameter/length 只给 a；' +
            'horizontal/vertical/distance/angle 给 a+b。value 为目标值（mm，角度为度），' +
            '省略只建不改；text 为文字落点 [x,y] mm，省略自动。' +
            'arc_end_condition 可选，控制尺寸量到圆弧哪一端：{"index":1,"condition":"min"}。',
          items: {
            type: 'object',
            properties: {
              type: {
                type: 'string',
                enum: ['radius', 'diameter', 'length', 'horizontal', 'vertical', 'distance', 'angle'],
              },
              a: {
                description: '第一个实体：整数下标，或 {"index":i,"seg":j}',
                oneOf: [
                  { type: 'integer', minimum: 0 },
                  {
                    type: 'object',
                    properties: {
                      index: { type: 'integer', minimum: 0 },
                      seg: { type: 'integer', minimum: 0 },
                    },
                    required: ['index'],
                    additionalProperties: false,
                  },
                ],
              },
              b: {
                description: '第二个实体（radius/diameter/length 省略）',
                oneOf: [
                  { type: 'integer', minimum: 0 },
                  {
                    type: 'object',
                    properties: {
                      index: { type: 'integer', minimum: 0 },
                      seg: { type: 'integer', minimum: 0 },
                    },
                    required: ['index'],
                    additionalProperties: false,
                  },
                ],
              },
              value: { type: 'number', description: '目标值：mm（角度为度）' },
              text: {
                type: 'array',
                items: { type: 'number' },
                minItems: 2,
                maxItems: 2,
              },
              arc_end_condition: {
                type: 'object',
                description:
                  '圆弧尺寸端点条件：index 为 1(起点端)/2(终点端) 或 start/end，' +
                  'condition 为 none/center/min/max 或 0..3。',
                properties: {
                  index: {
                    oneOf: [
                      { type: 'integer', enum: [1, 2] },
                      { type: 'string', enum: ['start', 'end', 'first', 'second'] },
                    ],
                  },
                  condition: {
                    oneOf: [
                      { type: 'string', enum: ['none', 'center', 'min', 'max'] },
                      { type: 'integer', enum: [0, 1, 2, 3] },
                    ],
                  },
                },
                required: ['index', 'condition'],
                additionalProperties: false,
              },
            },
            required: ['type', 'a'],
            additionalProperties: false,
          },
        },
        coords: {
          type: 'string',
          enum: ['auto', 'local', 'model'],
          description:
            '点坐标语义，默认 auto：2 元点按草图局部 [u,v]，3 元点按模型 [x,y,z] mm 并校平面；' +
            'local 全部按草图局部（3 元须 z≈0）；model 全部必须是 3 元模型坐标。' +
            '回包 coordinate_map 同时给 input / sketch_local_mm / model_mm；' +
            'spatialFrame.origin_mm 是实际草图原点（不一定是面心），面心见 face_center_mm/face_frame。',
        },
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      additionalProperties: false,
      anyOf: [
        { required: ['face_point_mm'] },
        { required: ['face_normal'] },
      ],
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('sketch_face', args, exec)
        const lines = [
          `面上草图: ${d.name}`,
          `面中心: (${d.face_center_mm.map((v) => Math.round(v * 100) / 100).join(', ')})`,
          `面法向: (${d.face_normal.map((v) => Math.round(v * 100) / 100).join(', ')})`,
          `图元: ${JSON.stringify(d.entities)}`,
        ]
        if (d.coords_mode) {
          const c = d.coords_counts ?? {}
          lines.push(
            `坐标模式: 请求 ${d.coords_requested} → 生效 ${d.coords_mode}` +
            `（2元点 ${c['2d'] ?? 0} / 3元点 ${c['3d'] ?? 0}）`
          )
          if (Array.isArray(d.coordinate_map) && d.coordinate_map.length) {
            const sample = d.coordinate_map.slice(0, 6).map((p) => {
              const fmt = (a) => `[${(a || []).map((v) => Math.round(v * 1000) / 1000).join(', ')}]`
              return `#${p.entity}.${p.field} ${p.input_kind}输入${fmt(p.input)} → 局部${fmt(p.sketch_local_mm)} / 模型${fmt(p.model_mm)} mm`
            })
            lines.push(`坐标回读: ${sample.join('；')}${d.coordinate_map.length > 6 ? ` 等 ${d.coordinate_map.length} 点` : ''}`)
          }
        }
        if (d.sketch_origin_mm || d.spatialFrame?.origin_mm) {
          const so = d.sketch_origin_mm || d.spatialFrame.origin_mm
          lines.push(`草图坐标系原点（实际）: (${so.map((v) => Math.round(v * 1000) / 1000).join(', ')}) mm — 由变换矩阵解出，通常≠面心`)
        }
        if (d.face_frame?.origin_mm) {
          const ff = d.face_frame.origin_mm
          lines.push(`面心参考帧原点: (${ff.map((v) => Math.round(v * 1000) / 1000).join(', ')}) mm`)
        }
        if (d.constraints) {
          const c = d.constraints
          lines.push(
            `约束: 请求 ${c.requested} / 接受 ${c.applied} / 失败 ${c.failed}` +
            (c.relationCount != null ? `，草图关系总数 ${c.relationCount}` : '')
          )
          for (const it of c.items || []) {
            if (it.status !== 'accepted') {
              lines.push(`  ✗ [${it.index}] ${it.type}: ${it.status} ${it.error || ''}`)
            }
          }
        }
        if (d.dimensions) {
          const dm = d.dimensions
          lines.push(`尺寸: 请求 ${dm.requested} / 建成 ${dm.created} / 失败 ${dm.failed}`)
          for (const it of dm.items || []) {
            if (it.status === 'created') {
              const val = it.unit === 'deg' ? `${it.after}°` : `${it.after} mm`
              lines.push(`  ✓ [${it.index}] ${it.type} ${it.name || ''} = ${val}`)
              if (it.arcEndCondition) {
                const ae = it.arcEndCondition
                lines.push(
                  `    ↳ 弧端条件 index=${ae.index} ${ae.requested} ` +
                    `${ae.ok ? '已生效' : '未确认'}${Array.isArray(ae.readback) ? `（回读 ${ae.readback.join('/')}）` : ''}`,
                )
              }
            } else {
              lines.push(`  ✗ [${it.index}] ${it.type}: ${it.status} ${it.error || ''}`)
            }
          }
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

export function makePlaneTool({ call }) {
  return defineTool({
    name: 'sw_forge_ref_plane',
    description:
      '建基准面，两种模式：① 偏移（on + distance_mm）在标准基准面前后开出平行面，给放样第二轮廓或任意高度开草图；'
      + '② 垂直曲线（curve + point）过曲线上一点且垂直于该曲线，弹簧/螺纹的轮廓面就靠它——'
      + '扫掠吃曲线时轮廓面不垂直，SW 会把轮廓投影到法平面，体积按 cos 缩水。',
    parameters: {
      type: 'object',
      properties: {
        on: {
          type: 'string',
          enum: ['front', 'top', 'right'],
          description: '① 偏移模式：基准面，默认 front',
        },
        distance_mm: {
          type: 'number',
          description: '① 偏移模式：偏移距离 mm，方向按基准面法向，负数反向；不能为 0',
        },
        flip: { type: 'boolean', description: '① 偏移模式：等价于取反 distance_mm，默认 false' },
        curve: {
          type: 'string',
          description: '② 垂直曲线模式：曲线特征名（如 螺旋线/涡状线1）',
        },
        point: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '② 垂直曲线模式：曲线上的点 [x,y,z] mm（螺旋线起点可用 sw_feat_helix 回的 startPointMm）',
        },
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      required: [],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      const curve = String(args.curve || '').trim()
      try {
        if (curve) {
          if (!Array.isArray(args.point) || args.point.length !== 3) {
            return failure(new Error('垂直曲线模式要给 point（曲线上的点 [x,y,z] mm）'))
          }
          const d = await call('plane', args, exec)
          const [x, y, z] = d.pointMm || []
          return { text: `垂直基准面: ${d.name}（过 [${x}, ${y}, ${z}] mm，垂直于 ${d.base}）` }
        }
        if (args.distance_mm === undefined) {
          return failure(new Error('要么给 on + distance_mm（偏移），要么给 curve + point（垂直曲线）'))
        }
        const d = await call('plane', args, exec)
        const sign = d.distanceMm >= 0 ? '+' : ''
        return { text: `偏移基准面: ${d.name}（基于 ${d.base}，${sign}${d.distanceMm} mm）` }
      } catch (error) {
        return failure(error)
      }
    },
  })
}
