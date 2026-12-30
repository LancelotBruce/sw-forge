/**
 * 特征工具的十一个 op。
 *
 * 共同前提（都写进 description，模型不用猜）：
 *   1. SolidWorks 已经开着，并且活动文档是一个零件。
 *   2. 圆角 / 倒角 / 抽壳 / 阵列 / 孔 全依赖 "先选中再调用"：
 *      必须先用 sw_feat_pick 把面或边选上，再调对应特征。
 *   3. 孔目前在 front 平面（z=0）上建草图 + 切除，实体面草图留到 0.4.1。
 *
 * 单位一律 mm / 度；Python 侧把毫米换成米、角度换成弧度后再传 SW。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure, round } from './common.js'

const docProp = {
  doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
}

function fmtPt(p) {
  return `(${p.map((v) => Math.round(v * 100) / 100).join(', ')})`
}

const SURFACE_LABEL = {
  plane: '平面', cylinder: '圆柱面', cone: '圆锥面',
  sphere: '球面', torus: '环面', freeform: '自由曲面',
}
const CURVE_LABEL = { line: '直线', circle: '圆/圆弧', other: '其他曲线' }

function fmtFeature(feature) {
  if (!feature?.name) return ''
  return feature.type ? `${feature.name}（${feature.type}）` : feature.name
}

function fmtCandidate(c) {
  const bits = []
  if (c.surface_type) bits.push(SURFACE_LABEL[c.surface_type] ?? c.surface_type)
  if (c.curve_type) bits.push(CURVE_LABEL[c.curve_type] ?? c.curve_type)
  if (c.area_mm2 !== undefined) bits.push(`面积 ${Math.round(c.area_mm2)} mm²`)
  if (c.length_mm !== undefined) bits.push(`长 ${c.length_mm} mm`)
  if (Array.isArray(c.normal)) bits.push(`法向 ${fmtPt(c.normal)}`)
  if (c.feature?.name) bits.push(`特征 ${c.feature.name}`)
  const tail = bits.length > 0 ? `，${bits.join('，')}` : ''
  return `距 ${c.distance_mm} mm${tail}`
}

function fmtProbeEntity(e) {
  if (!e) return []
  const lines = []
  if (e.kind === 'face') {
    if (e.surface_type) lines.push(`面类型: ${SURFACE_LABEL[e.surface_type] ?? e.surface_type}`)
    if (e.normal) lines.push(`法向: ${fmtPt(e.normal)}`)
    if (e.area_mm2 !== undefined) lines.push(`面积: ${Math.round(e.area_mm2 * 100) / 100} mm²`)
    if (e.diameter_mm !== undefined) lines.push(`直径: ${e.diameter_mm} mm（半径 ${e.radius_mm} mm）`)
    else if (e.radius_mm !== undefined) lines.push(`半径: ${e.radius_mm} mm`)
    if (e.half_angle_deg !== undefined) lines.push(`半锥角: ${e.half_angle_deg}°`)
    if (e.axis_origin_mm) {
      lines.push(`轴线过点: ${fmtPt(e.axis_origin_mm)}，方向: ${fmtPt(e.axis_dir)}`)
    }
    if (e.shape_center_mm) lines.push(`曲面中心: ${fmtPt(e.shape_center_mm)}`)
    if (e.major_radius_mm !== undefined) lines.push(`环面主半径: ${e.major_radius_mm} mm，次半径: ${e.minor_radius_mm} mm`)
  } else if (e.kind === 'edge') {
    if (e.curve_type) lines.push(`边类型: ${CURVE_LABEL[e.curve_type] ?? e.curve_type}`)
    if (e.length_mm !== undefined) lines.push(`长度: ${e.length_mm} mm`)
    if (e.radius_mm !== undefined) lines.push(`半径: ${e.radius_mm} mm（直径 ${e.diameter_mm} mm）`)
    if (e.center_mm) lines.push(`圆心: ${fmtPt(e.center_mm)}`)
    if (e.start_mm) lines.push(`起点: ${fmtPt(e.start_mm)}，终点: ${fmtPt(e.end_mm)}`)
  } else if (e.kind === 'vertex') {
    lines.push(`顶点: ${fmtPt(e.point_mm ?? e.closest_point_mm)}`)
  }
  const feat = fmtFeature(e.feature)
  if (feat) lines.push(`所属特征: ${feat}`)
  return lines
}

function fmtCandidates(cands) {
  const lines = []
  for (const [i, c] of (cands ?? []).entries()) {
    lines.push(`  候选${i + 1}: ${fmtCandidate(c)}`)
  }
  return lines
}

export function makeFeatureTools({ call }) {
  const tools = []

  // ------------------------------------------------------------- probe（只读）
  tools.push(defineTool({
    name: 'sw_feat_probe',
    description: '只读探测：按模型空间一点 [x,y,z] mm 查询附近/落在点上的面、边、顶点，返回最近点、距离、面类型/法向/面积或圆柱轴/直径、边类型/长度/圆心、所属特征。不改选择集和模型；坐标不确定、想知道某点是哪张面/哪条边/哪个孔时先用它。',
    parameters: {
      type: 'object',
      properties: {
        point_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '要探测的模型空间点 [x,y,z]（mm）',
        },
        kind: {
          type: 'string',
          enum: ['auto', 'face', 'edge', 'vertex'],
          description: '只查某类实体：auto（默认，面/边/顶点一起比，距离相同优先顶点→边→面）/ face / edge / vertex',
        },
        tolerance_mm: { type: 'number', description: '命中容差，毫米，默认 0.5；距离大于容差返回 hit=false 并列出最近候选' },
        ...docProp,
      },
      required: ['point_mm'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('probe', args, exec)
        const lines = [`probe: ${d.message}`]
        lines.push(`探测点: ${fmtPt(d.point_mm)}，容差: ${d.tolerance_mm} mm`)
        if (d.hit && d.entity) {
          lines.push(`最近点: ${fmtPt(d.entity.closest_point_mm)}，距离: ${d.distance_mm} mm`)
          lines.push(...fmtProbeEntity(d.entity))
        }
        if (!d.hit && Array.isArray(d.nearest) && d.nearest.length > 0) {
          lines.push('最近候选（按距离）:')
          lines.push(...fmtCandidates(d.nearest.slice(0, 5)))
        }
        lines.push(`实体数: 面 ${d.counts?.faces ?? 0} / 边 ${d.counts?.edges ?? 0} / 顶点 ${d.counts?.vertices ?? 0}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- list_edges（全量枚举，只读）
  tools.push(defineTool({
    name: 'sw_feat_list_edges',
    description: '全量枚举模型边线（可选同时枚举面），返回每条边的长度、曲线类型、直径/圆心、起终点/中点、方向、所属特征；面返回类型、法向、面积、中心/包围盒与所属特征。只读，不改选择集和模型；做圆角/倒角/拔模前先用它查看可用边线，不要靠猜坐标。',
    parameters: {
      type: 'object',
      properties: {
        kind: {
          type: 'string',
          enum: ['edges', 'faces', 'both'],
          description: '枚举对象：edges 只列边线（默认）；faces 只列面；both 边和面都列。',
        },
        include_faces: { type: 'boolean', description: '兼容别名：true 追加面枚举。' },
        limit: { type: 'integer', description: '可选：仅返回前 N 条（边/面分别截断）；省略或 0 返回全部。' },
        body_index: { type: 'integer', description: '可选：只枚举指定实体序号（从 0 开始）。' },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('list_edges', args, exec)
        const lines = [`枚举：边 ${d.edgeCount ?? 0} 条 · 面 ${d.faceCount ?? 0} 张 · 实体 ${d.bodyCount ?? 0} 个`]
        for (const e of d.edges ?? []) {
          const bits = []
          if (e.curve_type) bits.push(CURVE_LABEL[e.curve_type] ?? e.curve_type)
          if (e.length_mm !== undefined) bits.push(`长 ${e.length_mm} mm`)
          if (e.diameter_mm !== undefined) bits.push(`Ø${e.diameter_mm}`)
          else if (e.radius_mm !== undefined) bits.push(`R${e.radius_mm}`)
          if (e.center_mm) bits.push(`圆心 ${fmtPt(e.center_mm)}`)
          if (e.start_mm && e.end_mm) bits.push(`${fmtPt(e.start_mm)}→${fmtPt(e.end_mm)}`)
          if (e.direction) bits.push(`方向 ${fmtPt(e.direction)}`)
          const feat = fmtFeature(e.feature)
          if (feat) bits.push(`特征 ${feat}`)
          lines.push(`  边#${e.index} [体${e.body_index}/边${e.edge_index}] ${bits.join(' · ') || '（无几何）'}`)
        }
        for (const f of d.faces ?? []) {
          const bits = []
          if (f.surface_type) bits.push(SURFACE_LABEL[f.surface_type] ?? f.surface_type)
          if (f.area_mm2 !== undefined) bits.push(`面积 ${Math.round(f.area_mm2 * 100) / 100} mm²`)
          if (f.normal) bits.push(`法向 ${fmtPt(f.normal)}`)
          if (f.diameter_mm !== undefined) bits.push(`Ø${f.diameter_mm}`)
          else if (f.radius_mm !== undefined) bits.push(`R${f.radius_mm}`)
          if (f.center_mm) bits.push(`中心 ${fmtPt(f.center_mm)}`)
          const feat = fmtFeature(f.feature)
          if (feat) bits.push(`特征 ${feat}`)
          lines.push(`  面#${f.index} [体${f.body_index}/面${f.face_index}] ${bits.join(' · ') || '（无几何）'}`)
        }
        if (d.truncated) lines.push('（已按 limit 截断；省略 limit 或设 0 查看全部）')
        if (d.note) lines.push(`说明：${d.note}`)
        for (const err of d.errors ?? []) lines.push(`⚠ ${err}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- pick
  tools.push(defineTool({
    name: 'sw_feat_pick',
    description: '按点或法向选中一张/多张面，或按射线选中边。选面按“点是否落在面内/到面最近距离 ≤ tolerance_mm（默认 0.5）”判定，不再只按面中心距离；未命中会报最近候选。只查几何不选中对象请用 sw_feat_probe。',
    parameters: {
      type: 'object',
      properties: {
        point_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '模型空间 [x,y,z] mm，选面时用：点须落在面内或距面 ≤ tolerance_mm',
        },
        normal: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '法向量，选面时用（与面法向点积 > 0.98 的面胜出）',
        },
        tolerance_mm: {
          type: 'number',
          description: '点选面的容差（mm），默认 0.5：点到面的最近距离超过容差就不选，并返回最近候选提示',
        },
        origin_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '射线起点，模型空间 [x,y,z] mm，选边时用',
        },
        direction_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '射线方向，选边时用',
        },
        radius_mm: { type: 'number', description: '选边射线半径，毫米，默认 0.5（旧字段；推荐 ray_radius_mm，逐条用 edges[].tolerance_mm）' },
        ray_radius_mm: { type: 'number', description: '选边射线半径，毫米，默认 0.5' },
        edges: {
          type: 'array',
          description: '一次选多条边：[{origin_mm,direction_mm,ray_radius_mm?}, ...]；每条射线默认容差 0.5mm，支持 tolerance_mm / 旧字段 radius_mm。未命中时返回最近候选边。',
          items: {
            type: 'object',
            properties: {
              origin_mm: { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
              direction_mm: { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
              ray_radius_mm: { type: 'number', description: '本条射线容差，毫米，默认 0.5' },
              tolerance_mm: { type: 'number', description: '同上，ray_radius_mm 的别名' },
              radius_mm: { type: 'number', description: '旧字段，按射线容差解释；建议改用 ray_radius_mm' },
            },
            required: ['origin_mm', 'direction_mm'],
            additionalProperties: false,
          },
        },
        faces: {
          type: 'array',
          description: '一次选多张面：[{point_mm,normal,tolerance_mm}, ...]',
          items: {
            type: 'object',
            properties: {
              point_mm: { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
              normal: { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
              tolerance_mm: { type: 'number' },
            },
            required: ['point_mm'],
            additionalProperties: false,
          },
        },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_pick', args, exec)
        const lines = [`pick: ${d.op}，${d.message}`]
        const renderFace = (f) => {
          const out = []
          if (f.center_mm) out.push(`中心: ${fmtPt(f.center_mm)}`)
          if (f.normal) out.push(`法向: ${fmtPt(f.normal)}`)
          if (f.area_mm2 !== undefined && f.area_mm2 !== null) out.push(`面积: ${Math.round(f.area_mm2)} mm²`)
          if (f.surface_type) out.push(`面类型: ${SURFACE_LABEL[f.surface_type] ?? f.surface_type}`)
          if (f.distance_mm !== undefined && f.distance_mm !== null) {
            out.push(`距给定点: ${f.distance_mm} mm${f.closest_point_mm ? `，最近点 ${fmtPt(f.closest_point_mm)}` : ''}`)
          }
          if (Array.isArray(f.candidates) && f.candidates.length > 1) {
            out.push('候选（按距点排序）:')
            out.push(...fmtCandidates(f.candidates))
          }
          return out
        }
        if (d.face) {
          lines.push(...renderFace(d.face))
        }
        for (const [i, f] of (d.faces ?? []).entries()) {
          lines.push(`面 ${i + 1}:`)
          lines.push(...renderFace(f).map((s) => `  ${s}`))
        }
        if (d.selected !== undefined) lines.push(`选中边: ${d.selected} 条`)
        for (const e of (d.edges ?? []).slice(0, 8)) {
          if (e.mid_mm) lines.push(`  边中点 ${fmtPt(e.mid_mm)}，长 ${e.len_mm} mm`)
          else if (e.hit_mm) lines.push(`  边最近点 ${fmtPt(e.hit_mm)}，长 ${e.len_mm ?? '?'} mm（距起点 ${e.originDistMm ?? '?'} mm）`)
          else lines.push('  边（闭合曲线，无端点中点）')
        }
        for (const [i, s] of (d.edgeSelections ?? []).entries()) {
          const cands = (s.candidates ?? []).slice(0, 3).map((c) => `边#${c.edgeIndex} 距起点${c.originDistMm}mm${c.withinRay ? '（射线内）' : ''}`).join('；')
          lines.push(`  射线 ${s.index ?? i + 1}: 容差 ${s.rayRadiusMm}mm，命中 ${s.selectedCount} 条${s.selectedCount ? '' : (cands ? `；最近候选: ${cands}` : '')}`)
        }
        if (Array.isArray(d.candidates) && d.candidates.length && !d.selected) {
          const cands = d.candidates.slice(0, 3).map((c) => `边#${c.edgeIndex} 距起点${c.originDistMm}mm 长${c.len_mm ?? '?'}mm`).join('；')
          lines.push(`  最近候选: ${cands}`)
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- fillet
  tools.push(defineTool({
    name: 'sw_feat_fillet',
    description: '给选中的边加圆角；edges 可一次给多条棱边，只生成一个圆角特征。顶层 radius_mm 只当圆角半径；每条边选边射线的容差默认 0.3mm，不继承圆角半径（可用 edges[].ray_radius_mm / tolerance_mm 指定），回执返回命中边与最近候选边。',
    parameters: {
      type: 'object',
      properties: {
        radius_mm: { type: 'number', description: '成品圆角半径，毫米（不是选边射线容差）' },
        ray_radius_mm: { type: 'number', description: '所有边默认选边射线容差，毫米，默认 0.3；可用 edges[].ray_radius_mm 逐条覆盖' },
        tolerance_mm: { type: 'number', description: 'ray_radius_mm 的别名' },
        edges: {
          type: 'array',
          description: '一次圆多条边：[{origin_mm,direction_mm,ray_radius_mm?}, ...]；给了就内部选边，只建一个圆角特征。每条射线容差默认 0.3mm（不继承 radius_mm），可用 ray_radius_mm / tolerance_mm / 旧字段 radius_mm 指定。',
          items: {
            type: 'object',
            properties: {
              origin_mm: { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
              direction_mm: { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
              ray_radius_mm: { type: 'number', description: '本条射线容差，毫米，默认 0.3' },
              tolerance_mm: { type: 'number', description: '同上，ray_radius_mm 的别名' },
              radius_mm: { type: 'number', description: '旧字段，按选边射线容差解释（不是圆角半径）；建议改用 ray_radius_mm' },
            },
            required: ['origin_mm', 'direction_mm'],
            additionalProperties: false,
          },
        },
        ...docProp,
      },
      required: ['radius_mm'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_fillet', args, exec)
        const lines = [`圆角已做：半径 ${d.radius_mm} mm${d.edgesSelected ? `，一次覆盖 ${d.edgesSelected} 条边` : ''}；${d.message}`]
        if (d.warning) lines.push(`注意：${d.warning}`)
        for (const s of d.edgeSelections ?? []) {
          const cands = (s.candidates ?? []).slice(0, 3).map((c) => `边#${c.edgeIndex} 距起点${c.originDistMm}mm 长${c.len_mm ?? '?'}mm`).join('；')
          lines.push(`射线 ${s.index}: 容差 ${s.rayRadiusMm}mm，命中 ${s.selectedCount} 条${cands ? `；最近候选: ${cands}` : ''}`)
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- chamfer
  tools.push(defineTool({
    name: 'sw_feat_chamfer',
    description: '给选中的边加倒角；edges 可一次给多条棱边，只生成一个倒角特征。',
    parameters: {
      type: 'object',
      properties: {
        width_mm: { type: 'number', description: '倒角宽度，毫米' },
        angle_deg: { type: 'number', description: '倒角角度，度，默认 45' },
        edges: {
          type: 'array',
          description: '一次倒多条边：[{origin_mm,direction_mm,ray_radius_mm?}, ...]；给了就内部选边，只建一个「倒角1」。每条射线默认容差 0.3mm，可用 ray_radius_mm / tolerance_mm / 旧字段 radius_mm 指定。',
          items: {
            type: 'object',
            properties: {
              origin_mm: { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
              direction_mm: { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
              ray_radius_mm: { type: 'number', description: '本条射线容差，毫米，默认 0.3' },
              tolerance_mm: { type: 'number', description: '同上，ray_radius_mm 的别名' },
              radius_mm: { type: 'number', description: '旧字段，按射线容差解释；建议改用 ray_radius_mm' },
            },
            required: ['origin_mm', 'direction_mm'],
            additionalProperties: false,
          },
        },
        radius_mm: { type: 'number', description: '选边射线半径，毫米，默认 0.3（旧字段；推荐 ray_radius_mm / tolerance_mm）' },
        ray_radius_mm: { type: 'number', description: '所有边默认选边射线容差，毫米，默认 0.3' },
        tolerance_mm: { type: 'number', description: 'ray_radius_mm 的别名' },
        ...docProp,
      },
      required: ['width_mm'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_chamfer', args, exec)
        const lines = [`倒角已做：宽度 ${d.width_mm} mm × ${d.angle_deg}°${d.edgesSelected ? `，一次覆盖 ${d.edgesSelected} 条边` : ''}；${d.message}`]
        if (d.warning) lines.push(`注意：${d.warning}`)
        for (const s of d.edgeSelections ?? []) {
          const cands = (s.candidates ?? []).slice(0, 3).map((c) => `边#${c.edgeIndex} 距起点${c.originDistMm}mm 长${c.len_mm ?? '?'}mm`).join('；')
          lines.push(`射线 ${s.index}: 容差 ${s.rayRadiusMm}mm，命中 ${s.selectedCount} 条${cands ? `；最近候选: ${cands}` : ''}`)
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- shell
  tools.push(defineTool({
    name: 'sw_feat_shell',
    description: '按选中的面抽壳。',
    parameters: {
      type: 'object',
      properties: {
        thickness_mm: { type: 'number', description: '壁厚，毫米' },
        outward: { type: 'boolean', description: '向外加厚 true / 向里挖壳 false，默认 false' },
        ...docProp,
      },
      required: ['thickness_mm'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_shell', args, exec)
        return { text: `抽壳已做：${d.thickness_mm} mm（${d.outward ? '向外' : '向里'}）；${d.message}` }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- draft
  tools.push(defineTool({
    name: 'sw_feat_draft',
    description: '拔模：给一组面一个角度，把侧面做成斜面（中性面不动）。',
    parameters: {
      type: 'object',
      properties: {
        angle_deg: { type: 'number', description: '拔模角，度' },
        neutral: {
          type: 'string',
          enum: ['bottom', 'top', 'front', 'back', 'left', 'right'],
          description: '中性面（不动的基准面），默认 bottom',
        },
        faces: {
          type: 'string',
          description: '要拔模的面：vertical（默认，所有竖直侧面）/ all / 方向别名 bottom|top|front|back|left|right',
        },
        flip: { type: 'boolean', description: '翻转拔模方向，默认 false' },
        prop_type: { type: 'number', description: 'swDraftPropertyType_e，默认 1（中性面拔模）' },
        ...docProp,
      },
      required: ['angle_deg'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 90_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_draft', args, exec)
        const box = d.bboxMm
        const dims = box && Array.isArray(box.size_mm)
          ? `，包围盒 ${box.size_mm.map((n) => Number(n).toFixed(2)).join(' × ')} mm`
          : ''
        const vol = typeof d.volumeMm3 === 'number' ? `，体积 ${d.volumeMm3.toFixed(2)} mm³` : ''
        return {
          text: `拔模 ${d.angleDeg}°：特征「${d.feature}」（${d.featureType}），${d.facesDrafted} 张面，中性面 ${d.neutral}${vol}${dims}`,
        }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- pattern
  tools.push(defineTool({
    name: 'sw_feat_pattern',
    description: '把特征做线性或圆周阵列。',
    parameters: {
      type: 'object',
      properties: {
        kind: {
          type: 'string',
          enum: ['linear', 'circular'],
          description: 'linear=线性阵列，circular=圆周阵列，默认 linear',
        },
        count: { type: 'number', description: '份数（整数）' },
        spacing_mm: {
          type: 'number',
          description: '线性：间距（毫米）；圆周：每份角度（度）。齿轮这类"40 份 9°"直接传 9。',
        },
        total_angle_deg: {
          type: 'number',
          description: '圆周：总角度（度）。给了它就不看 spacing_mm（齿轮整圈传 360）。',
        },
        equal_spacing: {
          type: 'boolean',
          description: '圆周：true=把 total angle 平分，false=每份间隔，默认 true',
        },
        flip: { type: 'boolean', description: '翻转方向，默认 false' },
        flip2: { type: 'boolean', description: '第二方向翻转，默认 false' },
        geometry_pattern: { type: 'boolean', description: '几何图案阵列，默认 false' },
        feature: { type: 'string', description: '种子特征名（特征树里的准确名字，例如 切除-拉伸1）' },
        axis: { type: 'string', description: '线性：方向轴 x/y/z 或 [x,y,z] 向量（默认 x）；圆周：参考轴名，留空自动建 Z 轴' },
        direction_name: { type: 'string', description: '已废弃，仅兼容保留（不再传给 SW）；线性方向请改用 axis' },
        ...docProp,
      },
      required: ['count'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_pattern', args, exec)
        if (d.op === 'pattern_linear') {
          return { text: `线性阵列已做：${d.count} 份，间距 ${d.spacing_mm} mm；${d.message}` }
        }
        const total = d.totalAngleDeg
        const per = d.angle_deg
        return {
          text:
            `圆周阵列已做：${d.count} 份，每份 ${per}°，总角度 ${total}°（轴 ${d.axis || 'Z'}）；` +
            `份数未实测（GetInstancesCount 本机不可用），必须用体积增量或包围盒复核；${d.message}`,
        }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- hole
  tools.push(defineTool({
    name: 'sw_feat_hole_simple',
    description:
      '在给定点打简单圆孔（草图圆 + 切除；仅支持 front 平面，非异型孔向导）。' +
      '要 Toolbox 异型孔/标准件孔用 sw_feat_hole_wizard；要自研参数化沉孔用 sw_feat_hole_std。',
    parameters: {
      type: 'object',
      properties: {
        points: {
          type: 'array',
          items: {
            type: 'array',
            items: { type: 'number' },
            minItems: 3,
            maxItems: 3,
          },
          description: '孔位点，模型空间 [x,y,z] mm，至少 1 个',
        },
        diameter_mm: { type: 'number', description: '孔直径，毫米' },
        end: {
          type: 'string',
          enum: ['through_all', 'blind'],
          description: 'through_all=贯通，blind=盲孔，默认 through_all',
        },
        depth_mm: { type: 'number', description: '盲孔深度，毫米（blind 时必填）' },
        ...docProp,
      },
      required: ['points', 'diameter_mm'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_hole', args, exec)
        return { text: `孔已做：${d.holes} 个，直径 ${d.diameter_mm} mm，${d.end === 'through_all' ? '贯通' : '盲孔' + (d.depth_mm ? ' 深度 ' + d.depth_mm + ' mm' : '')}；${d.message}` }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- helix
  tools.push(defineTool({
    name: 'sw_feat_helix',
    description:
      '建螺旋线/涡状线（曲线特征，不是实体）。弹簧、螺纹的骨架先用它。' +
      '给 diameter_mm 会自动在基准面上画圆再建；已有圆草图就直接给 sketch。',
    parameters: {
      type: 'object',
      properties: {
        sketch: { type: 'string', description: '已有草图名（草图里要有一条圆或圆弧）' },
        diameter_mm: { type: 'number', description: '自动画圆时的直径，毫米（给了就不用 sketch）' },
        plane: {
          type: 'string',
          enum: ['front', 'top', 'right'],
          description: '自动画圆用的基准面，默认 front',
        },
        height_mm: { type: 'number', description: '高度，毫米' },
        pitch_mm: { type: 'number', description: '螺距，毫米' },
        revolutions: { type: 'number', description: '圈数' },
        height_type: {
          type: 'number',
          enum: [0, 1, 2, 3],
          description:
            '0=螺距+圈数（默认）/ 1=高度+圈数 / 2=高度+螺距 / 3=涡状线（平面螺旋，用螺距+圈数）',
        },
        clockwise: { type: 'boolean', description: 'true=左旋，默认 false（右旋）' },
        reversed: { type: 'boolean', description: '从草图反向长，默认 false' },
        taper_angle_deg: { type: 'number', description: '锥度角，度，默认 0（圆柱螺旋）' },
        taper_outward: { type: 'boolean', description: '锥度朝外，默认 false' },
        taper_inward: { type: 'boolean', description: '锥度朝内（taper_outward 的相反写法），默认 false' },
        start_angle_deg: { type: 'number', description: '起始角，度，默认 0（涡状线做左右对称常用 180）' },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_helix', args, exec)
        const box = d.partBoxMm?.size_mm
        const dims = Array.isArray(box)
          ? `，包围盒 ${box.map((n) => Number(n).toFixed(2)).join(' × ')} mm`
          : ''
        const sp = Array.isArray(d.startPointMm)
          ? `；起点 [${d.startPointMm.map((n) => Number(n).toFixed(2)).join(', ')}] mm` +
            '（下一步 sw_forge_ref_plane(curve=特征名, point=起点) 拿垂直轮廓面）'
          : ''
        return {
          text:
            `螺旋线「${d.feature}」（${d.featureType}）：高 ${d.heightMm} mm，` +
            `螺距 ${d.pitchMm} mm，${d.revolutions} 圈，${d.clockwise ? '左旋' : '右旋'}${dims}${sp}`,
        }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- edit
  tools.push(defineTool({
    name: 'sw_feat_edit_feature',
    description:
      '统一编辑已有特征（按特征类型分派编辑策略）：圆角 radius、倒角 width、' +
      '拉伸/切除 depth、抽壳 thickness（单位 mm，也接受 radius_mm / width_mm / ' +
      'depth_mm / thickness_mm 别名）、旋转 angle / angle_deg（单位度，范围 (0, 360]）、' +
      '拔模 angle / angle_deg（单位度，范围 (0, 90)，仅改拔模角，方向/中性面需重建）、' +
      '圆顶 height / height_mm（单位 mm，仅改圆顶高度，反向/椭圆/目标面需重建）、' +
      '钣金基体法兰 SMBaseFlange thickness / thickness_mm（单位 mm，走 IBaseFlangeFeatureData，仅 scope=current）、' +
      '旋转曲面 RevolvRefSurf angle / angle_deg（单位度，范围 (0, 360]，走 ISurfRevolveFeatureData，仅 scope=current）、' +
      '螺旋线 height / height_mm（高度 mm）、pitch / pitch_mm（螺距 mm）、' +
      'revolutions / revolution / rev（圈数 >0，可小数；涡状线不含高度，仅 pitch/revolutions；' +
      '仅 scope=current，单改派生量会按规则切换定义方式）、' +
      '异型孔向导 HoleWzd size（规格字符串如 M6 / M8 / 3/8，走 ChangeStandard，未显式指定的标准派生尺寸会按新规格默认值重算）、' +
      'diameter / diameter_mm（主孔径/底孔 mm）、depth / depth_mm（盲孔深度 mm）、' +
      'thread_depth / thread_depth_mm（螺纹深度 mm）、' +
      'counterbore_diameter / counterbore_diameter_mm 与 counterbore_depth / counterbore_depth_mm（柱形沉孔，mm）、' +
      'countersink_diameter / countersink_diameter_mm（锥形沉孔直径 mm）与 countersink_angle / countersink_angle_deg（锥形沉孔总角度，度，(0,180)）；' +
      '仅 scope=current；通孔不支持 depth，非螺纹不支持 thread_depth，非对应沉孔不支持沉头字段；' +
      '线性阵列 count / instances (整数 >= 2) 与 spacing_mm / spacing (mm)、' +
      '圆周阵列 count / instances (整数 >= 2) 与 total_angle_deg / angle_deg / angle (度，范围 (0, 360])；' +
      '阵列的方向/轴/翻转/等分/几何图案需重建，不支持直接改。' +
      '至少给一个字段；dry_run=true 只预演不写入；不支持的特征类型会明确报错并列出已接入类型。',
    parameters: {
      type: 'object',
      properties: {
        feature: { type: 'string', description: '特征名（特征树里的准确名字，如「圆角1」）' },
        radius: { type: 'number', description: '圆角半径，毫米（圆角特征）' },
        radius_mm: { type: 'number', description: 'radius 的别名，毫米' },
        width: { type: 'number', description: '倒角宽度，毫米（倒角特征）' },
        width_mm: { type: 'number', description: 'width 的别名，毫米' },
        depth: { type: 'number', description: '拉伸/切除深度，毫米（拉伸/切除特征）；异型孔盲孔深度，毫米' },
        depth_mm: { type: 'number', description: 'depth 的别名，毫米' },
        size: { type: 'string', description: '异型孔向导规格/螺纹规格，如 "M6" / "M8" / "3/8"（HoleWzd 特征）' },
        diameter: { type: 'number', description: '异型孔向导主孔径/底孔径，毫米（HoleWzd 特征）' },
        diameter_mm: { type: 'number', description: 'diameter 的别名，毫米' },
        thread_depth: { type: 'number', description: '异型孔向导螺纹深度，毫米（仅螺纹孔 HoleWzd）' },
        thread_depth_mm: { type: 'number', description: 'thread_depth 的别名，毫米' },
        counterbore_diameter: { type: 'number', description: '柱形沉孔直径，毫米（仅柱沉孔 HoleWzd）' },
        counterbore_diameter_mm: { type: 'number', description: 'counterbore_diameter 的别名，毫米' },
        counterbore_depth: { type: 'number', description: '柱形沉孔深度，毫米（仅柱沉孔 HoleWzd）' },
        counterbore_depth_mm: { type: 'number', description: 'counterbore_depth 的别名，毫米' },
        countersink_diameter: { type: 'number', description: '锥形沉孔直径，毫米（仅锥沉孔 HoleWzd）' },
        countersink_diameter_mm: { type: 'number', description: 'countersink_diameter 的别名，毫米' },
        countersink_angle: { type: 'number', description: '锥形沉孔总角度，度，(0,180)（仅锥沉孔 HoleWzd）' },
        countersink_angle_deg: { type: 'number', description: 'countersink_angle 的别名，度' },
        thickness: { type: 'number', description: '抽壳厚度 / 钣金基体法兰厚度，毫米（抽壳、基体法兰特征）' },
        thickness_mm: { type: 'number', description: 'thickness 的别名，毫米' },
        angle: {
          type: 'number',
          description: '旋转 / 旋转曲面 / 拔模 / 圆周阵列角度，度（旋转与旋转曲面 (0,360]；拔模 (0,90)；圆周阵列 (0,360]）',
        },
        angle_deg: { type: 'number', description: 'angle 的别名，度' },
        total_angle_deg: { type: 'number', description: '圆周阵列总角度/角度，度，(0,360]' },
        count: { type: 'number', description: '线性/圆周阵列份数，整数且 >= 2' },
        instances: { type: 'number', description: 'count 的别名，整数且 >= 2' },
        spacing_mm: { type: 'number', description: '线性阵列间距，毫米' },
        spacing: { type: 'number', description: 'spacing_mm 的别名，毫米' },
        height: { type: 'number', description: '圆顶高度 / 螺旋线高度，毫米（圆顶、螺旋线特征）' },
        height_mm: { type: 'number', description: 'height 的别名，毫米' },
        pitch: { type: 'number', description: '螺旋线/涡状线螺距，毫米' },
        pitch_mm: { type: 'number', description: 'pitch 的别名，毫米' },
        revolutions: { type: 'number', description: '螺旋线/涡状线圈数，>0（可小数）' },
        revolution: { type: 'number', description: 'revolutions 的别名，圈' },
        rev: { type: 'number', description: 'revolutions 的别名，圈' },
        scope: { type: 'string', description: '写哪个配置：current（默认）/all/配置名；螺旋线、异型孔向导、钣金基体法兰与旋转曲面仅支持 current' },
        dry_run: { type: 'boolean', description: 'true 只预演目标尺寸，不写入' },
        ...docProp,
      },
      required: ['feature'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_edit', args, exec)
        if (d.dryRun) return { text: d.message || `预演：特征 "${d.feature}" 未写入` }
        const vol =
          d.volumeDeltaMm3 !== undefined && d.volumeDeltaMm3 !== null
            ? `；体积 ${round(d.volumeBeforeMm3)} → ${round(d.volumeAfterMm3)} mm³（Δ ${round(d.volumeDeltaMm3)}）`
            : ''
        const changed = Array.isArray(d.changed) ? d.changed.join('，') : ''
        return { text: `特征 "${d.feature}" 已改：${changed}${vol}；${d.message}` }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- 标准孔（路线 B）
  tools.push(defineTool({
    name: 'sw_feat_hole_std',
    description:
      '按国家标准做标准孔（自研参数化，不依赖 Toolbox / 异型孔向导）。' +
      'type=counterbore 为柱形沉孔（内六角圆柱头螺钉 GB/T 70.1），' +
      'type=countersink 为锥形沉孔（内六角沉头螺钉 GB/T 70.3，默认 90°），type=through 为光面通孔。' +
      'positions 一次传多个点时，所有通孔圆画在同一张草图一次贯通切除、所有沉孔圆画在第二张草图一次定深切除，' +
      '所以 1 个孔和 10 个孔特征树都只多 2 个切除特征。单位 mm。' +
      '档位：M3/M4/M5/M6/M8/M10/M12；配合 fit=close/medium/loose 决定通孔径（GB/T 5277）。',
    parameters: {
      type: 'object',
      properties: {
        type: {
          type: 'string',
          enum: ['counterbore', 'countersink', 'through'],
          description: 'counterbore=柱形沉孔（GB/T 70.1，默认）；countersink=90°锥形沉孔（GB/T 70.3）；through=只打通孔',
        },
        standard: { type: 'string', description: '标准号，默认 GB/T 70.1' },
        size: {
          type: 'string',
          enum: ['M3', 'M4', 'M5', 'M6', 'M8', 'M10', 'M12'],
          description: '螺纹规格，决定通孔径与沉孔径',
        },
        fit: {
          type: 'string',
          enum: ['close', 'medium', 'loose'],
          description: '配合等级，默认 medium（精/中/粗装配）',
        },
        positions: {
          type: 'array',
          minItems: 1,
          items: {
            type: 'array',
            items: { type: 'number' },
            minItems: 3,
            maxItems: 3,
          },
          description: '孔位点，模型空间 [x, y, z] mm，都在同一张面上',
        },
        face_point_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '打孔面上的锚点，缺省取 positions 形心',
        },
        face_normal: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '打孔面法向（可选，多个同法向面时用来消歧）',
        },
        through_dia_mm: { type: 'number', description: '覆盖通孔径（毫米）' },
        cb_dia_mm: { type: 'number', description: '覆盖沉孔径（毫米）' },
        cb_depth_mm: { type: 'number', description: '覆盖柱形沉孔深（毫米）；countersink 时也可作锥深覆盖' },
        cs_dia_mm: {
          type: 'number',
          description: '锥形沉孔大径 D（毫米）；type=countersink 且 standard=GB/T 70.3 时默认取头部理论大径 dk',
        },
        cs_angle_deg: {
          type: 'number',
          description: '锥形沉孔总锥角（度），默认 90（GB/T 70.3）；建模拔模角取其一半',
        },
        cs_depth_mm: {
          type: 'number',
          description: '锥形沉孔深度（毫米）；不给则按 (D-d)/2/tan(angle/2) 自动使锥底收至通孔径',
        },
        autoDimension: {
          type: 'boolean',
          description: '默认 true：给孔草图圆补直径驱动尺寸（AutoDimension2），工程图可直接导入 Ø；false 关闭',
        },
        ...docProp,
      },
      required: ['size', 'positions'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('hole_std', args, exec)
        const lines = [
          `${d.message}`,
          `通孔径 Ø${d.throughDiaMm} mm（${d.fit}），切除特征 ${d.cutFeatureCount} 个`,
        ]
        if (d.type === 'countersink' && d.cbDiaMm) {
          lines.push(`锥沉孔 Ø${d.cbDiaMm} ${d.csAngleDeg}° × 深 ${d.cbDepthMm} mm`)
        } else if (d.cbDiaMm) {
          lines.push(`沉孔 Ø${d.cbDiaMm} × 深 ${d.cbDepthMm} mm`)
        }
        for (const f of d.features ?? []) {
          lines.push(`  ${f.role === 'through' ? '通孔' : '沉孔'}：${f.name}（草图 ${f.sketch}）`)
          const dm = f.dimension
          if (dm) {
            lines.push(dm.ok
              ? `    直径驱动尺寸 Ø${dm.diameter_mm}：就绪（新增 ${dm.created?.length ?? 0} / 已有 ${dm.existing?.length ?? 0}）`
              : `    直径驱动尺寸 Ø${dm.diameter_mm}：失败 ${dm.error || '未知原因'}`)
          }
        }
        lines.push(`孔位：${(d.holes ?? []).map((h) => `${h.id}${fmtPt(h.position_mm)}`).join('  ')}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- 异型孔向导（Toolbox）
  tools.push(defineTool({
    name: 'sw_feat_hole_wizard',
    description:
      '用 SolidWorks 自带的**异型孔向导（Toolbox 标准孔特征）**打孔 —— 出图能直接标「M6 柱形沉头孔」「M6 螺纹孔」「3/8 Rc 螺纹孔」。' +
      'type=counterbore 柱形沉孔（GB/T 70.1）/ countersink 锥形沉孔（90°）/ hole 普通孔 / tap 螺纹孔（GB 螺纹孔，装饰螺纹）/ pipetap 锥管螺纹（Rc，装饰螺纹）。' +
      'end=through 单侧贯通 / through_both 两侧贯通（仅沉孔/普孔）/ blind 盲孔（需 depth_mm；tap/pipetap 另需 thread_depth_mm，且盲孔 depth_mm 必须大于 thread_depth_mm）。' +
      'tap/pipetap 走真 HoleWzd 特征（size 如 M6 或 Rc3/8，后者自动归一为 3/8），默认 fallback=false，校验不过直接报错、不会用普通切除顶替；也不支持 force_geometry。' +
      'counterbore/countersink/hole 全部端条件（through/through_both/blind）也走真 HoleWzd 特征，带解析自校验与失败回落；' +
      '普通孔默认紧固件 356（螺钉间隙，size 如 M6）；钻孔大小 355 / 暗销孔 708 的 size 用 Øx.x（6.6 会自动归一为 Ø6.6）。' +
      '回包带 feature / sketch（HoleWzd 特征与顶层孔位草图，可用 feat_rename 改成中文名）及 threadProps。' +
      'HoleWzd 建成后可用 sw_feat_edit_feature 改 size / diameter / depth / thread_depth / 沉头字段（仅 scope=current）。单位 mm。',
    parameters: {
      type: 'object',
      properties: {
        type: {
          type: 'string',
          enum: ['counterbore', 'countersink', 'hole', 'tap', 'pipetap'],
          description: 'counterbore=柱形沉孔（默认，紧固件 361）；countersink=锥形沉孔（362）；hole=普通孔（默认 356 螺钉间隙；355=Ø 钻孔大小 / 357=螺纹钻孔 / 708=暗销孔）；tap=M 螺纹孔（359，装饰螺纹）；pipetap=Rc 锥管螺纹（360，装饰螺纹）',
        },
        size: { type: 'string', description: '规格：柱/锥沉孔与普通孔（356/357）如 M6 / M8；普通孔 355/708 用 Øx.x 如 Ø6.6 / Ø6.0（6.6/Ø6.60 自动归一）；tap 如 M6 / M8；pipetap 如 Rc3/8（也接受 3/8，内部归一）' },
        fit: {
          type: 'string',
          enum: ['close', 'medium', 'loose'],
          description: '配合等级，默认 medium（GB/T 5277 精/中/粗装配）',
        },
        fastener: {
          type: 'number',
          description: 'GB 紧固件索引，默认按 type 取（柱沉孔 361 / 锥沉孔 362 / 普通孔 356 / tap 359 / pipetap 360）；普通孔另可选 355 钻孔大小(Øx.x)/357 螺纹钻孔(Mx)/708 暗销孔(Øx.x)；查表用 sw_feat_hole_wizard_table',
        },
        end: {
          type: 'string',
          enum: ['through', 'through_both', 'blind'],
          description: 'through=单侧贯通（默认）/ through_both=两侧贯通（tap/pipetap 不支持）/ blind=盲孔',
        },
        depth_mm: {
          type: 'number',
          description: '盲孔深度 mm（end=blind 必填）。沉孔/普孔是孔深；tap/pipetap 是底孔深，必须大于 thread_depth_mm',
        },
        thread_depth_mm: {
          type: 'number',
          description: '螺纹深度 mm（装饰螺纹长度）。type=tap/pipetap 时：盲孔必填且必须小于 depth_mm（两者相等会触发 SW2024 坏分支）；单侧贯通（end=through）可省略或传 0，默认按 depth_mm 处理（depth_mm 也未给时按实测料厚）',
        },
        positions: {
          type: 'array',
          minItems: 1,
          items: {
            type: 'array',
            items: { type: 'number' },
            minItems: 3,
            maxItems: 3,
          },
          description: '孔位点，模型空间 [x, y, z] mm，都在同一张平面面上；多点一次调用只多 1 个向导特征。期望结构：单点 [x,y,z] 或点数组 [[x,y,z],[x,y,z],...]（不要传字符串/对象）；类型错误回显期望结构与出错元素。非平面面会直接报 NON_PLANAR_FACE 并提示改用辅助面+圆草图+cut',
        },
        face_point_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '打孔面上的锚点，缺省取 positions 形心',
        },
        face_normal: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '打孔面法向（多点同法向面时用来消歧，也给自校验算料厚）',
        },
        through_dia_mm: { type: 'number', description: '覆盖通孔径/底孔径（type=hole 回落必须给；tap/pipetap 缺省按内置钻头表）' },
        cb_dia_mm: { type: 'number', description: '覆盖沉孔径' },
        cb_depth_mm: { type: 'number', description: '覆盖沉孔深' },
        cs_angle_deg: { type: 'number', description: '锥形沉孔总锥角，默认 90' },
        fallback: {
          type: 'boolean',
          description: '默认：counterbore/countersink/hole 为 true（校验不过自动回落几何等效）；tap/pipetap 为 false（校验不过直接报错，不用普通切除顶替）',
        },
        force_geometry: {
          type: 'boolean',
          description: '默认 false：跳过向导，直接走几何等效（想避开 Toolbox 特征时用）；tap/pipetap 不支持',
        },
        ...docProp,
      },
      required: ['positions'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 240_000,
    async execute(args, exec) {
      try {
        const d = await call('hole_wizard', args, exec)
        const v = d.verify ?? {}
        const isThread = d.type === 'tap' || d.type === 'pipetap'
        const fmtMm = (x) => (typeof x === 'number' ? `${round(x * 1000)} mm` : '—')
        const lines = [
          `${d.message}`,
          `孔型：${d.type} ${d.size}（${d.fit}，GB 索引 ${d.standard}，紧固件 ${d.fastener}=${d.fastenerName}）`,
        ]
        if (isThread) {
          const bore = d.tapDrillDiaMm ?? d.throughDiaMm
          lines.push(
            `螺纹：底孔 Ø${bore ?? '?'} mm，螺纹深 ${d.threadDepthMm ?? '?'} mm，` +
            (d.end === 'blind' ? `底孔深 ${d.depthMm ?? '?'} mm` : '单侧贯通'))
        } else {
          lines.push(
            `通孔径 Ø${d.throughDiaMm ?? '?'} mm` +
            (d.cbDiaMm ? `，沉孔 Ø${d.cbDiaMm} × 深 ${d.cbDepthMm} mm` : ''))
        }
        for (const f of d.features ?? []) lines.push(`  特征：${f.name}`)
        if (d.sketch) lines.push(`孔位草图：${d.sketch}`)
        if (d.threadProps) {
          const tp = d.threadProps
          lines.push(
            `螺纹属性：Type=${tp.Type ?? '?'}，TapDrillDiameter=${fmtMm(tp.TapDrillDiameter)}，` +
            `TapDrillDepth=${fmtMm(tp.TapDrillDepth)}，ThreadDepth=${fmtMm(tp.ThreadDepth)}，` +
            `ThreadDiameter=${fmtMm(tp.ThreadDiameter)}，CosmeticThreadType=${tp.CosmeticThreadType ?? '?'}`)
        }
        if (v.ok === true) {
          const detail = v.message ||
            `体积校验通过${v.finalRatio != null ? `，量级比 ${v.finalRatio} 倍` : v.finalErrorPct != null ? `，误差 ${v.finalErrorPct}%` : ''}`
          lines.push(`自校验：通过（${detail}）`)
        } else if (v.ok === false) {
          lines.push(`自校验：未通过（${v.message || v.reason || '体积不符'}）`)
        } else {
          lines.push('自校验：未执行')
        }
        for (const n of d.notes ?? []) lines.push(`注意：${n}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_feat_hole_wizard_table',
    description: '查 GB 紧固件索引表（异型孔向导用的 fastener 号：柱沉孔 361 内六角圆柱头 / 锥沉孔 362 / 普通孔默认 356 螺钉间隙，可选 355 钻孔大小(Øx.x)/357 螺纹钻孔/708 暗销孔 / tap 359 螺纹孔 / pipetap 360 锥管螺纹等）。',
    parameters: {
      type: 'object',
      properties: {
        type: {
          type: 'string',
          enum: ['counterbore', 'countersink', 'hole', 'tap', 'pipetap'],
          description: '只看某一类，省略则全列',
        },
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 30_000,
    async execute(args, exec) {
      try {
        const d = await call('hole_wizard_table', args, exec)
        const lines = [`GB（标准索引 ${d.standardIndex}）`]
        for (const [k, list] of Object.entries(d.fasteners ?? {})) {
          lines.push(`  ${k}（generic=${d.types?.[k]}）：`)
          for (const f of list) lines.push(`    ${f.index} = ${f.name}`)
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_feat_hole_table',
    description: '查内置标准孔规格表（GB/T 70.1 的 M3–M12：三档通孔径 d、沉孔径 D、沉孔深 h）。',
    parameters: {
      type: 'object',
      properties: {
        standard: { type: 'string', description: '标准号，默认 GB/T 70.1' },
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 30_000,
    async execute(args, exec) {
      try {
        const d = await call('hole_table', args, exec)
        const lines = [`${d.standard}（${d.fits.join(' / ')}）`]
        for (const [size, s] of Object.entries(d.specs ?? {})) {
          lines.push(
            `  ${size}：通孔 ${s.through.close}/${s.through.medium}/${s.through.loose}，` +
            `沉孔 Ø${s.cb_dia} 深 ${s.cb_depth}（头 dk${s.dk} k${s.k}）`)
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- 实体螺纹
  tools.push(defineTool({
    name: 'sw_feat_thread',
    description:
      '做真实三维螺纹（自研螺旋扫掠切除，不依赖 Toolbox / 螺纹特征向导）。' +
      'mode=external 自带毛坯圆柱再切螺旋牙槽（螺栓、丝杆）；' +
      'mode=internal 在已有实体上先打底孔再切螺旋牙槽（螺母、螺纹孔），positions 给每个孔心 [x, y, z] mm。' +
      'fit_clearance_mm 是配合间隙（默认 0.15，面向 3D 打印）：外螺纹毛坯缩到 d−cl、内螺纹底孔放大到 d1+cl，两件配合总间隙 = cl。' +
      'spec 写 M10x1.5，只写 M10 则按粗牙。M10×1.5 实测：外螺纹体积偏差 +0.26%、内螺纹 +0.02%。',
    parameters: {
      type: 'object',
      properties: {
        spec: { type: 'string', description: '螺纹规格，如 M10x1.5（省略螺距按粗牙）' },
        mode: {
          type: 'string',
          enum: ['external', 'internal'],
          description: 'external=外螺纹（默认），internal=内螺纹孔',
        },
        length_mm: { type: 'number', description: '螺纹长度 / 孔深，毫米，默认 20' },
        fit_clearance_mm: {
          type: 'number',
          description: '配合间隙，毫米，默认 0.15；给 0 即公称紧配',
        },
        positions: {
          type: 'array',
          minItems: 1,
          items: {
            type: 'array',
            items: { type: 'number' },
            minItems: 3,
            maxItems: 3,
          },
          description: 'internal 必填：孔心 [x, y, z] mm（孔轴沿 +Z，从该面往里打穿）',
        },
        ...docProp,
      },
      required: ['spec'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 240_000,
    async execute(args, exec) {
      try {
        const d = await call('thread', args, exec)
        const g = d.geometry ?? {}
        const lines = [`${d.message}`]
        lines.push(
          `牙型：槽口 ${g.grooveTopMm} mm（${(g.grooveTopMm / g.p_mm).toFixed(3)}P）、` +
          `牙顶 ${g.crestMm} mm（${(g.crestMm / g.p_mm).toFixed(3)}P）、` +
          `牙深 外 ${g.hExtMm} / 内 ${g.hIntMm} mm，扭转=随路径（锁定）`)
        if (d.mode === 'external') {
          lines.push(`毛坯 Ø${g.dBlankMm} × ${d.lengthMm} mm，切除特征 ${d.cutFeatureCount} 个`)
          lines.push(`解析体积 ${d.analyticVolumeMm3} mm³（切除 ${d.threadCutMm3} mm³）`)
        } else {
          lines.push(
            `底孔 Ø${g.dBoreMm} × ${d.lengthMm} mm（${d.boreFeature}），` +
            `${d.count} 个孔，切除特征 ${d.cutFeatureCount} 个`)
          lines.push(`每孔螺纹切除 ${d.threadCutMm3Each} mm³`)
        }
        for (const f of d.features ?? []) {
          if (f.name) lines.push(`  ${f.role}：${f.name}`)
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_feat_thread_table',
    description: '查内置实体螺纹规格表（GB/T 197 公制螺纹：大径 d、中径 d2、小径 d1、底径 d3、螺距 P）。',
    parameters: {
      type: 'object',
      properties: {},
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 30_000,
    async execute(args, exec) {
      try {
        const d = await call('thread_table', args, exec)
        const lines = [`${d.standard}（${d.message}）`]
        for (const [name, s] of Object.entries(d.specs ?? {})) {
          lines.push(
            `  ${name}：d${s.d} / d2 ${s.d2} / d1 ${s.d1} / d3 ${s.d3}，牙深 ${((s.d - s.d3) / 2).toFixed(4)}`)
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- 投影曲线
  tools.push(defineTool({
    name: 'sw_feat_project_curve',
    description:
      '投影曲线：两张草图求交生成 3D 空间曲线（扫掠路径常用），或把草图投影到面上。' +
      '草图必须是特征树里的顶层草图，轮廓要真的相交/压在面上。',
    parameters: {
      type: 'object',
      properties: {
        sketch: { type: 'string', description: '源草图名，例如 草图1' },
        sketch2: { type: 'string', description: '目标草图名：给了就是草图到草图（两草图求交）' },
        face_point_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '目标面上的一点 [x,y,z] mm：给了就是草图到面',
        },
        normal: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '目标面法向（选面用，可省）',
        },
        reverse: { type: 'boolean', description: '反转投影方向（只对草图到面有意义），默认 false' },
        ...docProp,
      },
      required: ['sketch'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 90_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_project_curve', args, exec)
        const vol = typeof d.volumeMm3 === 'number' ? `，体积未变 ${d.volumeMm3.toFixed(2)} mm³` : ''
        return {
          text:
            `投影曲线已生成：特征「${d.feature}」（${d.featureType || '?'}），` +
            `${d.mode === 'sketch2sketch' ? `草图 ${d.sketch} × ${d.sketch2} 求交` : `草图 ${d.sketch} 投到面`}` +
            `${vol}；${d.message}`,
        }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- 分割线
  tools.push(defineTool({
    name: 'sw_feat_split_line',
    description:
      '分割线（投影型）：把草图轮廓投到面上，把一张面切成几块。需要零件已有实体，' +
      '草图轮廓要压在目标面上。',
    parameters: {
      type: 'object',
      properties: {
        sketch: { type: 'string', description: '草图名，例如 草图3' },
        faces: {
          type: 'array',
          description: '目标面列表，每项 {point_mm:[x,y,z], normal?:[x,y,z]}',
          items: {
            type: 'object',
            properties: {
              point_mm: {
                type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
                description: '面上一点，毫米',
              },
              normal: {
                type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
                description: '面法向，可省',
              },
            },
            required: ['point_mm'],
            additionalProperties: false,
          },
          minItems: 1,
        },
        directional: { type: 'boolean', description: 'true=单向投影，false=双向（默认 false）' },
        flip: { type: 'boolean', description: '单向时的反方向，默认 false' },
        includeConstruction: {
          type: 'boolean',
          description: 'true=投影前把草图里的普通构造几何（圆弧/直线，不含中心线）转为普通几何并回写；默认 false（遵循 SolidWorks 忽略构造几何）',
        },
        ...docProp,
      },
      required: ['sketch', 'faces'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 90_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_split_line', args, exec)
        return {
          text:
            `分割线已生成：特征「${d.feature}」，${d.faces} 张面参与，` +
            `面数 ${d.facesBefore} → ${d.facesAfter}；${d.message}`,
        }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- mirror
  tools.push(defineTool({
    name: 'sw_feat_mirror',
    description:
      '两档：① 不传 feature/features = 体镜像：绕基准面把实体或曲面体镜像出独立的一份（体数 +1，合成一个实体要另外合并）。' +
      '可一次镜像多个同类型体：bodies（列表或逗号串），给了就忽略 body。' +
      '镜像面给基准面（front/top/right 或真名）——给实体面请用对象或 op 的 about face_point_mm。' +
      '② 传 feature/features = 特征镜像（合并进同一实体，等价源件里的「镜向N」）：geom_pattern 控制几何体阵列，' +
      '省略时自动（含圆顶/放样/边界/扫描 → false，其余 → true；圆顶/放样勾了几何体阵列会重解走样），merge 默认 true。' +
      'body_type 默认 auto：有实体走实体；body 名字只命中曲面体、或文档只有曲面体时走曲面体（也可显式 solid / surface）。',
    parameters: {
      type: 'object',
      properties: {
        about: { type: 'string', description: '镜像面：front/top/right 或基准面真名（如「基准面1」），默认 right' },
        body: {
          type: 'string',
          description: '要镜像的体名（实体通常就是基体特征名，如「凸台-拉伸1」；曲面体用曲面特征名）或 1 起序号。省略取第一个。',
        },
        bodies: {
          type: 'array',
          items: { type: 'string' },
          description: '体镜像：一次镜像多个同类型体（曲面体给曲面特征名）。给了它就忽略 body。',
        },
        feature: { type: 'string', description: '特征镜像：要镜像的单个特征名（给了就走特征镜像档）' },
        features: {
          type: 'array',
          items: { type: 'string' },
          description: '特征镜像：要镜像的多个特征名（如 ["放样18","圆顶1"]）',
        },
        geom_pattern: {
          type: 'boolean',
          description: '特征镜像：几何体阵列。省略时自动：含圆顶/放样/边界/扫描 → false，其余 → true',
        },
        merge: { type: 'boolean', description: '特征镜像：合并实体，默认 true' },
        force: { type: 'boolean', description: '特征镜像：跳过「镜像面不过质心」预检，默认 false' },
        centroid_tol_mm: { type: 'number', description: '特征镜像：质心预检容差 mm' },
        body_type: {
          type: 'string',
          enum: ['auto', 'solid', 'surface'],
          description: '要镜像的体类型：auto（默认）/ solid / surface。',
        },
        scope: {
          type: 'number',
          description: '0=只镜像选中体（默认，干净结果）；1/2 会把其它体卷进来，一般别用。',
        },
        knit: {
          type: 'boolean',
          description: '曲面体镜像时 InsertMirrorFeature2 的 BKnit 参数，默认 false。',
        },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_mirror', args, exec)
        if (d.mode === 'feature') {
          const lines = [
            `特征镜像完成：绕「${d.plane}」，特征 [${(d.features || []).join('、')}] → 新建「${d.feature || (d.newMirrors || []).join('、') || '镜向'}」`,
            `几何体阵列=${d.geomPattern}${d.geomPatternAuto ? '（自动）' : ''}，合并=${d.merge}，体积 ${d.volumeBeforeMm3} → ${d.volumeAfterMm3} mm³（Δ${d.volumeDeltaMm3}）`,
          ]
          return { text: lines.join('\n') }
        }
        const isSurface = d.bodyType === 'surface'
        const lines = [
          `镜像完成：绕「${d.plane}」，${isSurface ? '曲面体' : '实体'}「${d.source}」→ ${d.bodiesAfter} 个${isSurface ? '曲面体' : '实体'}（+${d.mirrored}）`,
        ]
        if (d.feature) lines.push(`特征「${d.feature}」`)
        if (isSurface && d.surfaceAreaBeforeMm2 != null) {
          lines.push(`曲面面积 ${d.surfaceAreaBeforeMm2} → ${d.surfaceAreaAfterMm2} mm²`)
        }
        if (d.volumeMm3) lines.push(`当前体积 ${Math.round(d.volumeMm3 * 100) / 100} mm³`)
        lines.push('两份体是分开的：要合成一个得再合并，镜像不会自动合并')
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- Flex 自由变形
  tools.push(defineTool({
    name: 'sw_feat_flex',
    description:
      'Flex 自由变形（插入 → 特征 → 弯曲）：对整个实体做 bend 折弯 / twist 扭曲 / taper 锥削 / stretch 伸展。' +
      'angle_deg 单位是度（必须非零；正向/反向决定变形方向）。' +
      'bend_axis 是弯曲轴（面板红 X，默认 [1,0,0]）；twist_axis 是扭转轴 / 修剪面法向（面板蓝 Z，默认 [0,0,1]），两者要正交。' +
      'left_trim_mm / right_trim_mm 是两修剪面到三重轴原点的距离（正数 mm；省略 = 按实体沿 twist_axis 的精确极值自动取整件参与——bend 360° 对 trim 极敏感，务必用省略/自动或精确值）。' +
      '例：80×5×1000 直条先 twist angle_deg 180（整件）扭成 180° 扭带，再 bend（bend_axis [0,-1,0]）angle_deg 360 弯成环 = 莫比乌斯环。' +
      '默认只作用 bodies[0]；多实体一起变形传 all_bodies:true 或 body_indices:[0,1,...]，回包 affectedBodies 标明实际参与实体。',
    parameters: {
      type: 'object',
      properties: {
        type: {
          type: 'string',
          enum: ['bend', 'twist', 'taper', 'stretch'],
          description: '变形类型：bend 折弯（默认）/ twist 扭曲 / taper 锥削 / stretch 伸展',
        },
        angle_deg: { type: 'number', description: '变形量，度（折弯/扭曲常用 180、360），必须非零' },
        bend_axis: {
          type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
          description: '弯曲轴方向 [x,y,z]（红 X），默认 [1,0,0]',
        },
        twist_axis: {
          type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
          description: '扭转轴 / 修剪面法向 [x,y,z]（蓝 Z），默认 [0,0,1]',
        },
        pivot_mm: {
          type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
          description: '三重轴原点（绝对坐标 mm），省略 = 包围盒中心',
        },
        left_trim_mm: { type: 'number', description: '左修剪面到原点的距离 mm（正数）；省略 = 自动（实体精确极值）' },
        right_trim_mm: { type: 'number', description: '右修剪面到原点的距离 mm（正数）；省略 = 自动（实体精确极值）' },
        hard_edges: { type: 'boolean', description: '粗硬边线（默认 true）' },
        body_indices: {
          type: 'array', items: { type: 'integer' }, minItems: 1,
          description: '要变形的实体索引列表（0 起，GetBodies2 顺序）；默认 [0]',
        },
        all_bodies: { type: 'boolean', description: 'true = 选中全部实体一起变形（单特征多实体）' },
        ...docProp,
      },
      required: ['angle_deg'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 90_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_flex', args, exec)
        const before = Array.isArray(d.bboxBeforeMm) ? d.bboxBeforeMm.map((v) => round(v)).join(' × ') : '?'
        const after = Array.isArray(d.bboxAfterMm) ? d.bboxAfterMm.map((v) => round(v)).join(' × ') : '?'
        const lines = [
          `${d.message}`,
          `类型 ${d.flexType}（${d.flexLabel}） ${d.angleDeg}°，轴 弯曲[${d.axes?.bend?.join(', ')}] 扭转[${d.axes?.twist?.join(', ')}]`,
          `修剪面 mm：左 ${d.trimMm?.left} / 右 ${d.trimMm?.right}，三重轴原点 (${(d.pivotMm ?? []).join(', ')}) mm`,
          `包围盒 mm：${before} → ${after}`,
          `体积 mm³：${round(d.volumeBeforeMm3)} → ${round(d.volumeMm3)}`,
        ]
        if (d.warning) lines.push(`⚠ ${d.warning}`)
        if (Array.isArray(d.affectedBodies)) {
          lines.push(`参与实体：${d.affectedBodies.join(', ')} / 共 ${d.bodyCount ?? '?'} 个${d.multiBody ? '（多实体单特征）' : ''}`)
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- dome
  tools.push(defineTool({
    name: 'sw_feat_dome',
    description:
      '圆顶（插入 → 特征 → 圆顶）：把一张平面鼓成球面或椭圆面。' +
      '选面必须给 face_point_mm（+可选 face_normal）；mark=0 会静默空转（不报错、体积不变），' +
      '本工具已按 mark=1 选，但仍要看回包的体积/特征数变化确认真的建出来了。',
    parameters: {
      type: 'object',
      properties: {
        face_point_mm: {
          type: 'array',
          items: { type: 'number' },
          description: '目标面中心点 [x,y,z] mm（给面中心最稳，如顶面 [0,218,0]）。',
        },
        face_normal: {
          type: 'array',
          items: { type: 'number' },
          description: '目标面法向 [nx,ny,nz]，可选；同方向有多张面时用来定唯一。',
        },
        height_mm: { type: 'number', description: '圆顶高度（mm，必须 > 0）。' },
        reverse: { type: 'boolean', description: '反向鼓（默认 false）。' },
        elliptic: { type: 'boolean', description: '椭圆圆顶（默认 false，标准球面）。' },
        ...docProp,
      },
      required: ['height_mm'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_dome', args, exec)
        const lines = [
          `圆顶「${d.feature ?? '?'}」（${d.featureType ?? 'Dome'}，高 ${round(d.height_mm)} mm` +
            `${d.elliptic ? '，椭圆' : ''}${d.reverse ? '，反向' : ''}）`,
          `体积 ${round(d.volumeBeforeMm3)} → ${round(d.volumeMm3)} mm³；` +
            `特征 ${d.featureCountBefore} → ${d.featureCountAfter}`,
        ]
        if (d.message) lines.push(d.message)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- sweep cut
  tools.push(defineTool({
    name: 'sw_feat_sweep_cut',
    description:
      '扫掠切除（「切除-扫描」面板）：轮廓沿路径切掉材料，路径可以是草图或螺旋线。' +
      '轮廓 mark=1、路径 mark=4（失败自动退回旧槽位）。' +
      '实体轮廓（SOLIDBODY）本机不可用，会抛 SWEEP_CUT_NO_SOLID_PROFILE；' +
      '空切抛 SWEEP_CUT_EMPTY。扭转时路径草图必须过主轴，否则怎么扭都是直槽。',
    parameters: {
      type: 'object',
      properties: {
        profile: { type: 'string', description: '轮廓草图名（默认取现成草图）。' },
        profile_type: {
          type: 'string',
          description: '给 "circular" 表示用圆形轮廓（省掉 profile）。',
        },
        circular_diameter_mm: { type: 'number', description: '圆形轮廓直径 mm（配 profile_type=circular）。' },
        path: {
          type: 'string',
          description: '路径：草图名或「螺旋线/涡状线N」（名字含「螺旋线」会自动走 REFERENCECURVES）。',
        },
        thin: { type: 'boolean', description: '薄壁扫掠切除。' },
        thickness_mm: { type: 'number', description: '薄壁厚度 mm。' },
        thin_type: {
          type: 'string',
          description: 'one_direction / opposite / mid_plane / two_direction。',
        },
        merge_smooth: { type: 'boolean', description: '合并平滑面。' },
        start_matching: { type: 'boolean', description: '起点对齐。' },
        end_matching: { type: 'boolean', description: '终点对齐。' },
        guides: {
          type: 'array',
          items: { type: 'string' },
          description: '引导线草图名（mark=8）。',
        },
        twist: { type: 'boolean', description: '沿路径扭转。' },
        twist_angle_deg: { type: 'number', description: '扭转总角度（度）。' },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_sweep_cut', args, exec)
        const created = Array.isArray(d.created)
          ? d.created.map((c) => c?.name ?? c).filter(Boolean).join('、')
          : ''
        const lines = [
          `扫掠切除完成${created ? `：「${created}」` : ''}` +
            (d.removed_mm3 !== undefined ? `，切掉 ${round(d.removed_mm3)} mm³` : ''),
        ]
        if (Array.isArray(d.selectionMarks) && d.selectionMarks.length) {
          lines.push(`选择槽位：${d.selectionMarks.join(' / ')}`)
        }
        if (d.warning) lines.push(`⚠ ${d.warning}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- cosmetic thread
  tools.push(defineTool({
    name: 'sw_feat_cosmetic_thread',
    description:
      '装饰螺纹线（注解，不是实体）：体积/表面积都不变，只给工程图一段螺纹标注。' +
      '要能被加工的真螺纹用 sw_feat_thread。' +
      'edge_point_mm 给边中点模型坐标，size 写 "M12x1.75" 这种规格。',
    parameters: {
      type: 'object',
      properties: {
        edge_point_mm: {
          type: 'array',
          items: { type: 'number' },
          description: '螺纹所在圆边的中点 [x,y,z] mm（必填）。',
        },
        size: { type: 'string', description: '规格，如 "M12x1.75"（必填）。' },
        standard: { type: 'string', description: '标准，如 "GB"。' },
        standard_type: { type: 'string', description: '标准类型，如 "Machined" / "Die"。' },
        end_type: { type: 'string', description: '终止条件（through / blind 等，按 SW 枚举名给）。' },
        depth_mm: { type: 'number', description: '盲孔螺纹深度 mm。' },
        diameter_mm: { type: 'number', description: '自定义公称直径 mm（不给按 size 解析）。' },
        note: { type: 'string', description: '螺纹标注文字（默认按 size 生成）。' },
        ...docProp,
      },
      required: ['edge_point_mm', 'size'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('cosmetic_thread', args, exec)
        const lines = [
          `装饰螺纹「${d.name}」已建（${d.featureType ?? 'CosmeticThread'}）：${d.size}` +
            (d.diameterMm !== undefined ? `，公称 Ø${round(d.diameterMm)}` : '') +
            (d.endType ? `，${d.endType}` : '') +
            (d.depthMm !== undefined ? `，深 ${round(d.depthMm)} mm` : ''),
          '体积/表面积不变是正常的（注解不是几何）；判定看特征树里多了一条「装饰螺纹线」。',
        ]
        if (d.note) lines.push(`标注文字：${d.note}`)
        if (d.message) lines.push(d.message)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  // ------------------------------------------------------------- move / copy body
  tools.push(defineTool({
    name: 'sw_feat_move_body',
    description:
      '移动/复制实体（零件级实体变换，对应 SW「移动/复制实体」特征）：按实体选择做平移或旋转，可复制多份。' +
      'SW 单个移动/复制实体特征不能同时平移+旋转，需要分两次调用。' +
      '平移给 translate_mm=[dx,dy,dz]（mm）；旋转给 angle_deg + axis（默认 Z 轴）+ pivot_mm（省略取所选实体包围盒中心）。' +
      'body_indices 省略=全部实体（1 起编号）；action=copy 时 copies 为新增副本数（副本按变换的整数倍累积偏移/旋转）。',
    parameters: {
      type: 'object',
      properties: {
        body_indices: {
          type: 'array',
          items: { type: 'integer', minimum: 1 },
          description: '要变换的实体编号（1 起，按 GetBodies2 顺序）；省略=全部实体。',
        },
        action: {
          type: 'string',
          enum: ['move', 'copy'],
          description: 'move=移动（默认）；copy=复制并保留原实体。',
        },
        copies: {
          type: 'integer',
          minimum: 1,
          maximum: 100,
          description: 'action=copy 时新增的副本数量（默认 1）；move 只能用默认值。',
        },
        translate_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '平移向量 [dx,dy,dz] mm（非零）；与 angle_deg 二选一。',
        },
        axis: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '旋转轴方向 [x,y,z]（默认 [0,0,1]）；仅旋转用。',
        },
        angle_deg: {
          type: 'number',
          description: '绕 axis 的右手旋转角度（度，可负，非零）；与 translate_mm 二选一。',
        },
        pivot_mm: {
          type: 'array',
          items: { type: 'number' },
          minItems: 3,
          maxItems: 3,
          description: '旋转中心 [x,y,z] mm；省略取所选实体包围盒中心。',
        },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('feat_move_body', args, exec)
        const isCopy = d.action === 'copy'
        const lines = [d.message]
        const bbox = Array.isArray(d.bboxAfterMm)
          ? d.bboxAfterMm.map((v) => round(v)).join(' × ')
          : ''
        if (bbox) lines.push(`包围盒：${bbox} mm`)
        if (d.bodyCountAfter !== undefined) {
          lines.push(isCopy
            ? `实体数 ${d.bodyCountBefore} → ${d.bodyCountAfter}（新增 ${d.copies} 份副本）`
            : `实体数 ${d.bodyCountAfter}`)
        }
        if (d.warning) lines.push(`⚠ ${d.warning}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  return tools
}
