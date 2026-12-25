/**
 * sw_forge_measure_mesh —— D3 测量补全：角度 / 间隙 / 壁厚 / 最近点（离线 STL 网格测量）。
 *
 * 一个工具按 kind 分四类，全部只读 STL、不连 SolidWorks、不占实机窗口：
 *   angle     两方向/两直线/探针最近面法向之间的角度、直线距离、公法线、交点
 *   gap       两 STL 实体的最近距离与最近点对（每侧最多 2 万顶点，AABB 剪枝）
 *   thickness 一条射线穿过 1~2 个实体的全部材质段、段间间隙、最薄壁厚（25 探针投票）
 *   closest   点到 STL 网格表面的精确最近点（批量 ≤5000 点；也可给两网格）
 *
 * SolidWorks 文档先 `sw_forge_export` 导出 STL 再测；STEP/零件文档不直接解析。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const point = (p) => (Array.isArray(p) ? `[${p.map((v) => Number(v).toFixed(3).replace(/\.?0+$/, '')).join(', ')}]` : '—')
const num = (v, digits = 3) => {
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v)
  return String(Math.round(n * 10 ** digits) / 10 ** digits)
}

function vecSchema(description) {
  return {
    type: 'array',
    items: { type: 'number' },
    minItems: 3,
    maxItems: 3,
    description,
  }
}

function poseSchema(description) {
  return {
    type: 'object',
    description,
    properties: {
      translationMm: vecSchema('平移 [x,y,z] mm'),
      rotation: {
        type: 'array',
        items: { type: 'number' },
        minItems: 4,
        maxItems: 4,
        description: '四元数 [x,y,z,w]（默认 [0,0,0,1]）',
      },
    },
    additionalProperties: false,
  }
}

export function makeMeasureTool({ call }) {
  return defineTool({
    name: 'sw_forge_measure_mesh',
    description:
      '离线 STL 网格测量（只读 STL，不连 SolidWorks；不是 SolidWorks 质量属性，质量和体积用 sw_forge_mass_properties）：kind=angle 测角度/直线距离/公法线/交点；' +
      'kind=gap 测两 STL 实体最近间隙与最近点；kind=thickness 测一条射线穿过 1~2 个实体的材质段/间隙/最薄壁厚 ' +
      '（25 探针投票避开接缝漏交）；kind=closest 测点到 STL 表面的精确最近点。' +
      'SolidWorks 文档先 sw_forge_export 导出 STL；结果带 watertight 与 warnings，别忽略不水密告警。',
    parameters: {
      type: 'object',
      properties: {
        kind: {
          type: 'string',
          enum: ['angle', 'gap', 'thickness', 'closest'],
          description: '测量类型。',
        },
        mesh: { type: 'string', description: 'closest 用的单个 STL 路径（也可用 meshA/meshes[0]）。' },
        meshA: { type: 'string', description: 'STL 路径 A（gap/thickness；angle probe 的 A 侧）。' },
        meshB: { type: 'string', description: 'STL 路径 B（gap/thickness 第二件；angle probe 的 B 侧）。' },
        meshes: {
          type: 'array',
          items: { type: 'string' },
          description: '路径数组：gap 用 [a,b]；thickness 用 [a] 或 [a,b]；angle probe 用 [meshA,meshB]。',
        },
        point: vecSchema('closest 单个查询点 [x,y,z] mm。'),
        points: {
          type: 'array',
          items: vecSchema('查询点 [x,y,z] mm'),
          description: 'closest 查询点数组（≤5000 点）；也可直接传单个 [x,y,z]。',
        },
        aDir: vecSchema('angle A 侧方向向量 [x,y,z]。'),
        bDir: vecSchema('angle B 侧方向向量 [x,y,z]。'),
        aOrigin: vecSchema('angle A 侧直线经过的点 [x,y,z] mm。'),
        bOrigin: vecSchema('angle B 侧直线经过的点 [x,y,z] mm。'),
        aProbe: vecSchema('angle A 侧探针点 [x,y,z] mm；取网格上最近三角面的法向作为方向（需 meshA/meshes[0]）。'),
        bProbe: vecSchema('angle B 侧探针点 [x,y,z] mm；取网格上最近三角面的法向作为方向（需 meshB/meshes[1]）。'),
        aPoints: {
          type: 'array',
          items: vecSchema('点 [x,y,z] mm'),
          minItems: 2,
          maxItems: 2,
          description: 'angle A 侧用两点确定方向 [p0,p1]。',
        },
        bPoints: {
          type: 'array',
          items: vecSchema('点 [x,y,z] mm'),
          minItems: 2,
          maxItems: 2,
          description: 'angle B 侧用两点确定方向 [p0,p1]。',
        },
        parallelToleranceDeg: { type: 'number', description: 'angle 判断平行/垂直的容差（度），默认 0.5。' },
        from: vecSchema('thickness 射线起点 [x,y,z] mm。'),
        direction: {
          anyOf: [
            { type: 'string' },
            { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
          ],
          description: 'thickness 射线方向："+x"/"-x"/"y"/… 或 [x,y,z] 向量。',
        },
        toleranceMm: { type: 'number', description: 'thickness 交叉聚类容差 mm，默认 1e-6。' },
        maxSpanMm: { type: 'number', description: 'thickness 只保留 enterMm≤该值的材质段（超过的截断）。' },
        poseA: poseSchema('gap 可选的 A 网格世界位姿（平移 + 四元数）。'),
        poseB: poseSchema('gap 可选的 B 网格世界位姿（平移 + 四元数）。'),
        maxPoints: { type: 'integer', description: 'gap 每侧最多采样顶点数，默认 20000，上限 20000。' },
      },
      required: ['kind'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('measure', { ...args }, exec)
        const lines = []
        const warnings = Array.isArray(d.warnings) ? d.warnings : []

        if (d.kind === 'angle') {
          lines.push(
            `角度：${num(d.angleDeg)}°（锐角 ${num(d.acuteDeg)}°，补角 ${num(d.supplementDeg)}°）` +
              ` · 平行=${d.parallel ? '是' : '否'} 垂直=${d.perpendicular ? '是' : '否'} 共面=${d.coplanar ? '是' : '否'}`,
          )
          lines.push(`  A 方向 ${point(d.aDir)} · 过点 ${point(d.aOriginMm)} · 来源 ${d.aSource}`)
          lines.push(`  B 方向 ${point(d.bDir)} · 过点 ${point(d.bOriginMm)} · 来源 ${d.bSource}`)
          lines.push(`  直线距离 ${num(d.lineDistanceMm)} mm · 公法线 ${point(d.commonNormalMm)}`)
          if (d.crossingPointMm) lines.push(`  交点 ${point(d.crossingPointMm)} mm`)
          if (d.convention) lines.push(`  口径：${d.convention}`)
        } else if (d.kind === 'gap') {
          lines.push(`间隙：${num(d.distanceMm)} mm（方法 ${d.method}，查询 ${d.queries} 点）`)
          lines.push(`  A 最近点 ${point(d.pointA)}`)
          lines.push(`  B 最近点 ${point(d.pointB)}`)
          lines.push(`  水密：A=${d.watertightA ? '是' : '否'}，B=${d.watertightB ? '是' : '否'}${d.contact ? '，表面接触/相交' : ''}`)
          if (d.meshA) lines.push(`  A 文件：${d.meshA}`)
          if (d.meshB) lines.push(`  B 文件：${d.meshB}`)
        } else if (d.kind === 'thickness') {
          lines.push(
            `壁厚：起点 ${point(d.from)} 方向 ${point(d.direction)} · 材质段 ${(d.spans ?? []).length} 段 · ` +
              `最薄 ${num(d.thinnestSpanMm)} mm${d.fromInsideSolid ? ' · 起点在实体内' : ''}`,
          )
          for (const span of d.spans ?? []) {
            lines.push(
              `  [${span.part}] t=${num(span.enterMm)}→${num(span.exitMm)} mm · 厚 ${num(span.thicknessMm)} mm` +
                ` · 中点 ${num(span.atMm)} mm · 入点 ${point(span.entryPoint)} → 出点 ${point(span.exitPoint)}` +
                (span.clipped ? '（已按 maxSpanMm 截断）' : ''),
            )
          }
          for (const gap of d.gaps ?? []) {
            lines.push(`  间隙 [${gap.between}] ${num(gap.afterMm)}→${num(gap.beforeMm)} mm = ${num(gap.gapMm)} mm`)
          }
          lines.push(
            `  探针一致率 ${num((d.probeAgreement ?? 0) * 100, 1)}% · 偏移 ${num(d.nudgedMm)} mm · ` +
              `水密：A=${d.watertightA ? '是' : '否'}${d.watertightB === null || d.watertightB === undefined ? '' : `，B=${d.watertightB ? '是' : '否'}`}`,
          )
        } else if (d.mode === 'mesh-mesh' || (d.distanceMm !== undefined && d.kind === 'closest')) {
          lines.push(`两网格最近点：${num(d.distanceMm, 4)} mm（方法 ${d.method}，查询 ${d.queries} 点）`)
          lines.push(`  A 最近点 ${point(d.pointA)}`)
          lines.push(`  B 最近点 ${point(d.pointB)}`)
          lines.push(`  水密：A=${d.watertightA ? '是' : '否'}，B=${d.watertightB ? '是' : '否'}`)
        } else {
          lines.push(
            `最近点：${d.count} 个查询点，最小距离 ${num(d.minDistanceMm, 4)} mm，` +
              `网格水密=${d.watertight ? '是' : '否'}`,
          )
          const rows = d.results ?? []
          for (const row of rows.slice(0, 50)) {
            lines.push(
              `  ${point(row.point)} → ${point(row.closestPoint)}，距离 ${num(row.distanceMm, 4)} mm，面 #${row.faceId}`,
            )
          }
          if (rows.length > 50) lines.push(`  …… 其余 ${rows.length - 50} 条省略（请减少单次 points 数量）`)
          if (d.mesh) lines.push(`  网格：${d.mesh}`)
        }

        for (const warning of warnings) lines.push(`⚠ ${warning}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}