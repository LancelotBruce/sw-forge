/**
 * 几何两件：基准轴、剖面视图。
 *
 * 这两个 op 早就在跑（键槽楔切靠 axis、G18 剖视靠 section），一直没注册成
 * JS 工具，只能走 sw_op 裸调、参数全靠猜。这里补上，参数名与 op 一一对齐。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

/** 保留两位小数，非数字原样返回（core 的 common.js 没有 round 导出）。 */
function round(v) {
  const n = Number(v)
  return Number.isFinite(n) ? Math.round(n * 100) / 100 : String(v)
}

export function makeGeomTools({ call }) {
  return [
    defineTool({
      name: 'sw_forge_axis',
      description:
        '建基准轴：两个基准面求交（默认 上视 × 右视 → 沿 +Z 的「基准轴1」）。' +
        '配套 sw_forge_ref_plane 的角度模式用（on="top" + axis="基准轴1" + angle_deg）。' +
        '别走"垂直于曲线的基准面"那条路——它建出来的是 3D 草图，cut/extrude 不接受。',
      parameters: {
        type: 'object',
        properties: {
          refs: {
            type: 'array',
            items: { type: 'string' },
            description: '两个参考基准面名（front/top/right 或 基准面N），默认 ["top","right"]。',
          },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 60_000,
      async execute(args, exec) {
        try {
          const payload = { doc: args.doc }
          if (args.refs) payload.refs = args.refs
          const d = await call('axis', payload, exec)
          const refs = Array.isArray(d.refs) ? d.refs.join(' × ') : '上视 × 右视'
          return {
            text:
              `基准轴「${d.name}」已建（参考 ${refs}）` +
              (d.nameVerified ? '，名字实读已校验' : '，⚠ 名字未校验，用时先确认'),
          }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_section',
      description:
        '剖面视图：任意基准面或实体平面 + 法向偏移 + 绕面内双轴旋转，看零件内部。' +
        '剖面是**显示状态不是特征**——体积/面数/包围盒都不变，判对错只能靠 sw_forge_view 出图。' +
        'reverse=false 切掉的是法向那一侧，常常看起来"一片空白"，所以要 reverse:true。',
      parameters: {
        type: 'object',
        properties: {
          on: {
            type: 'string',
            description: '剖切基准面：front/top/right 或 基准面N，默认 front。',
          },
          face_point_mm: {
            type: 'array',
            items: { type: 'number' },
            description: '直接拿实体上的平面剖：[x,y,z] mm，优先于 on（曲面报 NOT_PLANAR）。',
          },
          offset_mm: { type: 'number', description: '沿法向偏移（mm），默认 0。' },
          rot_x_deg: { type: 'number', description: '绕面内 X 轴转（度），默认 0。' },
          rot_y_deg: { type: 'number', description: '绕面内 Y 轴转（度），默认 0。' },
          reverse: { type: 'boolean', description: '反向：切掉法向所指的那一侧。' },
          cap: { type: 'boolean', description: '显示剖面盖，默认 true。' },
          cap_color: { type: 'string', description: '盖色，如 "#CCCCCC"。' },
          keep_cap_color: { type: 'boolean', description: '保留顶盖颜色。' },
          graphics_only: { type: 'boolean', description: '仅限图形的剖面。' },
          zonal: { type: 'boolean', description: '分区剖（不是单平面剖）。' },
          transparent: { type: 'boolean', description: '剖切剩余部分半透明。' },
          transparency: { type: 'number', description: '透明度 0~1，配合 transparent。' },
          clear: {
            type: 'boolean',
            description: '先删已有剖面再建（默认 true，等同"改一个而不是叠一个"）。',
          },
          remove: { type: 'boolean', description: '只删不建（收尾用，清掉脏显示态）。' },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const keys = [
            'on',
            'face_point_mm',
            'offset_mm',
            'rot_x_deg',
            'rot_y_deg',
            'reverse',
            'cap',
            'cap_color',
            'keep_cap_color',
            'graphics_only',
            'zonal',
            'transparent',
            'transparency',
            'clear',
            'remove',
          ]
          const payload = {}
          for (const k of keys) if (args[k] !== undefined) payload[k] = args[k]
          if (args.doc) payload.doc = args.doc

          const d = await call('section', payload, exec)
          if (args.remove || d.created === false) {
            return {
              text: d.removed
                ? '已删除剖面视图（本来没有也算正常，removed=false 不是失败）'
                : '当前文档没有剖面视图',
            }
          }
          const plane =
            typeof d.plane === 'string'
              ? d.plane
              : d.plane && typeof d.plane === 'object'
                ? JSON.stringify(d.plane)
                : String(d.plane ?? '?')
          const lines = [
            `剖面已建：${plane}` +
              (numberOrNull(d.offsetMm) !== null ? `，偏移 ${round(d.offsetMm)} mm` : '') +
              (numberOrNull(d.rotXDeg) !== null ? `，rotX ${round(d.rotXDeg)}°` : '') +
              (numberOrNull(d.rotYDeg) !== null ? `，rotY ${round(d.rotYDeg)}°` : '') +
              (d.reverse ? '，反向' : '') +
              (d.cap === false ? '，无剖面盖' : ''),
            '⚠ 剖面是显示状态不是特征：体积/面数/bbox 都不变，要证据就调 sw_forge_view 出图。',
          ]
          if (d.dirty) lines.push('文档已变脏：只看图就 section{remove:true} 再关件。')
          if (d.note) lines.push(d.note)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}

function numberOrNull(v) {
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}
