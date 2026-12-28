/**
 * 钣金（sheet metal）工具 —— 2026-12-17 从合页钣金模板拆解落地。
 *
 * sw_forge_sheet_metal 的 action：
 *   info        读钣金参数（默认；不建任何东西）
 *   base_flange 由封闭草图生成基体法兰（板厚 / 折弯半径 / 加厚方向）
 *   hem         选一条边建褶边：open / closed / teardrop / rolled / double
 *               （合页铰链节就是 rolled 卷边；边用 edge_point_mm 边中点坐标最稳）
 *   flatten     展平（SetBendState 2）；传 exportDxf 同时导出 2D 展开 DXF
 *   fold        折回（SetBendState 3）
 *
 * 切除铰链节等后续加工仍用 sw_forge_extrude（cut:true），对钣金件有效。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

function round(n, digits = 2) {
  const v = Number(n)
  if (!Number.isFinite(v)) return n
  return Number(v.toFixed(digits))
}

export function makeSheetMetalTools({ call }) {
  const sheetMetal = defineTool({
    name: 'sw_forge_sheet_metal',
    description: '钣金：从草图建基体法兰、沿边建褶边（开口/闭合/泪滴/卷边/双折）、展平或折回钣金，以及读取钣金参数；flatten 可同时导出 2D 展开 DXF。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: {
          type: 'string',
          enum: ['info', 'base_flange', 'hem', 'flatten', 'fold'],
          description: '要做什么，默认 info；base_flange=基体法兰；hem=褶边；flatten=展平；fold=折回',
        },
        doc: { type: 'string', description: '目标零件文档；留空用当前活动文档' },
        sketch: { type: 'string', description: 'base_flange 用的草图名；留空取特征树最后一个草图' },
        thickness_mm: { type: 'number', description: 'base_flange 必填：板厚（mm）' },
        radius_mm: {
          type: 'number',
          description: 'base_flange=折弯半径（mm，默认=板厚）；hem=卷边/褶边内半径（mm，默认=板厚）',
        },
        reverse: {
          type: 'boolean',
          description: 'base_flange：加厚方向反向（默认 false）；hem：卷边方向反向（默认 false）',
        },
        hem_type: {
          type: 'string',
          enum: ['open', 'closed', 'teardrop', 'rolled', 'double'],
          description: 'hem 类型：open=开口，closed=闭合，teardrop=泪滴，rolled=卷边（合页用），double=双折',
        },
        position: {
          type: 'string',
          enum: ['inside', 'outside'],
          description: 'hem 位置：inside（默认，卷在板内）或 outside（卷在板外）',
        },
        length_mm: { type: 'number', description: 'hem 褶边长（mm），默认 10' },
        gap_mm: { type: 'number', description: 'hem 间隙（mm，rolled 卷边常与 length_mm 同值），默认 10' },
        angle_deg: { type: 'number', description: 'hem 角度（度）：rolled 默认 300，其他默认 180' },
        miter_gap_mm: { type: 'number', description: 'hem 斜接间隙（mm），默认 1' },
        edge_point_mm: {
          type: 'array',
          items: { type: 'number' },
          description: 'hem 选边：边线上一点（模型坐标 mm，取边中点最稳）[x,y,z]',
        },
        edge_index: {
          type: 'integer',
          description: 'hem 选边：没有 edge_point_mm 时按实体边线序号选（0 起，GetEdges 顺序）',
        },
        exportDxf: {
          type: 'string',
          description: 'flatten 可选：展平后导出 2D 展开 DXF 的全路径（如 C:\\\\Temp\\\\out\\\\flat.dxf；零件须已保存）',
        },
        overwrite: { type: 'boolean', description: 'exportDxf 目标已存在时是否覆盖，默认 true' },
        includeBendLines: { type: 'boolean', description: '展开 DXF 是否输出折弯线，默认 true' },
        includeSketches: { type: 'boolean', description: '展开 DXF 是否输出草图，默认 false' },
        includeHiddenEdges: { type: 'boolean', description: '展开 DXF 是否输出隐藏边，默认 false' },
        mergeCoplanarFaces: { type: 'boolean', description: '展开 DXF 是否合并共面，默认 false' },
        includeBoundingBox: { type: 'boolean', description: '展开 DXF 是否输出外包围框，默认 false' },
        alignment: {
          type: 'array',
          items: { type: 'number' },
          description: '展开 DXF 的 12 个对齐参数（默认全 0）',
        },
      },
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('sheet_metal', args, exec)
        if (d.action === 'base_flange') {
          const box = d.bbox?.size_mm ? d.bbox.size_mm.map((v) => round(v)).join(' × ') : '未知'
          return {
            text: `已生成基体法兰 ${d.feature}（草图 ${d.sketch}，板厚 ${round(d.thicknessMm)} mm，折弯半径 ${round(d.radiusMm)} mm）\n` +
              `包围盒 ${box} mm；体积 ${d.volume_mm3 != null ? round(d.volume_mm3, 1) : '未知'} mm³；` +
              `新特征：${(d.newFeatures ?? []).map((f) => `${f.name}(${f.type})`).join(', ') || '无'}`,
          }
        }
        if (d.action === 'hem') {
          const e = d.edge ?? {}
          const how = e.mode === 'point_mm' ? `边点 ${e.point_mm.map((v) => round(v)).join(', ')}` : `边 #${e.edge_index}`
          const def = d.definition ?? {}
          return {
            text: `已生成褶边 ${d.feature}：${d.typeName || d.type}（${d.position}），` +
              `长 ${round(d.lengthMm)} mm / 角度 ${round(d.angleDeg)}° / 半径 ${round(d.radiusMm)} mm / 间隙 ${round(d.gapMm)} mm\n` +
              `选边：${how}；回读角 ${def.AngleDeg != null ? round(def.AngleDeg) : '?'}°、半径 ${def.Radius != null ? round(def.Radius) : '?'} mm；` +
              `体积 ${d.volume_mm3 != null ? round(d.volume_mm3, 1) : '未知'} mm³`,
          }
        }
        if (d.action === 'flatten' || d.action === 'fold') {
          const label = d.action === 'flatten' ? '展平' : '折回'
          const lines = [
            `${label}完成：bendState ${d.bendStateBefore ?? '?'} → ${d.bendStateAfter ?? '?'}` +
              `（当前${d.flattened ? '展平' : '折叠'}态；SetBendState 返回 ${d.returnCode}）`,
          ]
          if (d.dxf?.ok) {
            const x = d.dxf
            const e = x.entities ?? {}
            lines.push(`已导出 2D 展开 DXF：${x.path}（${x.bytes} B）`)
            lines.push(`  导出选项：折弯线 ${x.includeBendLines ? '开' : '关'} / 草图 ${x.includeSketches ? '开' : '关'}` +
              ` / 隐藏边 ${x.includeHiddenEdges ? '开' : '关'} / 合并共面 ${x.mergeCoplanarFaces ? '开' : '关'}` +
              ` / 外框 ${x.includeBoundingBox ? '开' : '关'}（options=${x.options}）`)
            lines.push(`  图元：LINE ${e.line ?? 0} / CIRCLE ${e.circle ?? 0} / ARC ${e.arc ?? 0}` +
              ` / LWPOLYLINE ${e.lwpolyline ?? 0}（共 ${e.total ?? 0}）`)
          }
          return { text: lines.join('\n') }
        }
        const sm = d.sheetMetal
        if (!sm) return { text: '当前零件不是钣金件（没有 SheetMetal 特征）。' }
        const p = sm.params ?? {}
        const lines = [
          `钣金件：SheetMetal=${sm.name}，板厚 ${p.Thickness != null ? round(p.Thickness) : '?'} mm，` +
            `折弯半径 ${p.BendRadius != null ? round(p.BendRadius) : '?'} mm，K=${p.KFactor ?? '?'}`,
          `基体法兰 ${(d.baseFlanges ?? []).length} 个；褶边 ${(d.hems ?? []).length} 个；平板型式 ${(d.flatPatterns ?? []).length} 个；` +
            `bendState=${d.bendState ?? '?'}（${d.bendState === 2 ? '展平' : '折叠'}）`,
        ]
        for (const h of d.hems ?? []) {
          const hp = h.params ?? {}
          lines.push(`· ${h.name}：Type=${hp.Type ?? '?'}，长 ${hp.Length ?? '?'} mm，角 ${hp.AngleDeg ?? '?'}°，半径 ${hp.Radius ?? '?'} mm，间隙 ${hp.GapDistance ?? '?'} mm`)
        }
        if (d.volume_mm3 != null) lines.push(`体积 ${round(d.volume_mm3, 1)} mm³`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })

  return [sheetMetal]
}