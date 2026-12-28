/**
 * sw_forge_measure_mesh —— D3 测量补全：角度 / 间隙 / 壁厚 / 最近点 / 两点距离 / 整体统计 / 截面（离线 STL 网格测量）。
 *
 * 一个工具按 kind 分七类，全部只读 STL、不连 SolidWorks、不占实机窗口：
 *   angle     两方向/两直线/探针最近面法向之间的角度、直线距离、公法线、交点
 *   gap       两 STL 实体的最近距离与最近点对（每侧最多 2 万顶点，AABB 剪枝）
 *   thickness 一条射线穿过 1~2 个实体的全部材质段、段间间隙、最薄壁厚（25 探针投票）
 *   closest   点到 STL 网格表面的精确最近点（批量 ≤5000 点；也可给两网格）
 *   distance  两点距离、分量差与中点
 *   part      整体网格真值：体积/表面积/质心/包围盒/水密/genus/壳体数/Euler 特征
 *   section   平面截面闭合环/孔心/孔距/面积/周长，可选 SVG
 *
 * SolidWorks 文档先 `sw_forge_export` 导出 STL 再测；STEP/零件文档不直接解析。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const point = (p) => (Array.isArray(p) ? `[${p.map((v) => Number(v).toFixed(3).replace(/\.?0+$/, '')).join(', ')}]` : '—')
const isTriple = (v) => Array.isArray(v) && v.length === 3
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
      '（25 探针投票避开接缝漏交）；kind=closest 测点到 STL 表面的精确最近点；kind=distance 测两点距离与分量差；' +
      'kind=part 测网格体积/表面积/质心/包围盒/水密/genus；kind=section 测平面截面闭合环/孔心/孔距/面积/周长（可选 SVG）；' +
      '单文件多连通壳 STL 用 component（A 侧）与 componentB（B 侧）按索引或名称片段选件，或先经 sw_mesh_components 拆件。' +
      'SolidWorks 文档先 sw_forge_export 导出 STL；结果带 watertight 与 warnings，别忽略不水密告警。',
    parameters: {
      type: 'object',
      properties: {
        kind: {
          type: 'string',
          enum: ['angle', 'gap', 'thickness', 'closest', 'distance', 'part', 'section'],
          description: '测量类型。',
        },
        mesh: { type: 'string', description: '单网格路径（closest/part/section；也可用 meshA/meshes[0]）。' },
        meshA: { type: 'string', description: 'STL 路径 A（gap/thickness；angle probe 的 A 侧）。' },
        meshB: { type: 'string', description: 'STL 路径 B（gap/thickness 第二件；angle probe 的 B 侧）。' },
        component: {
          anyOf: [{ type: 'string' }, { type: 'integer' }],
          description: '单网格/A 侧组件选择器（索引整数、数字串或名称片段，如 5 / "shell5"）；单 STL 多连通壳时按壳体选件。与 componentA 同义。',
        },
        componentA: {
          anyOf: [{ type: 'string' }, { type: 'integer' }],
          description: '两侧测量 A 侧组件选择器（gap/thickness/angle probe），优先于 component。',
        },
        componentB: {
          anyOf: [{ type: 'string' }, { type: 'integer' }],
          description: '两侧测量 B 侧组件选择器（gap/thickness/angle probe；B 侧独立于 component）。',
        },
        meshes: {
          type: 'array',
          items: { type: 'string' },
          description: '路径数组：gap 用 [a,b]；thickness 用 [a] 或 [a,b]；angle probe 用 [meshA,meshB]。',
        },
        point: vecSchema('closest 单个查询点 [x,y,z] mm。'),
        pointA: vecSchema('distance 起点 A [x,y,z] mm。'),
        pointB: vecSchema('distance 终点 B [x,y,z] mm。'),
        planePoint: vecSchema('section 截面平面经过的点 [x,y,z] mm（默认 [0,0,0]）。'),
        planeNormal: vecSchema('section 截面平面法向 [x,y,z]（非零向量）。'),
        includeSvg: { type: 'boolean', description: 'section 是否额外返回 SVG 字符串，默认 false。' },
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
        } else if (d.kind === 'distance') {
          lines.push(`两点距离：${num(d.distanceMm, 4)} mm`)
          lines.push(`  A ${point(d.pointA)} → B ${point(d.pointB)}`)
          lines.push(`  分量差 ${point(d.deltaMm)} mm（绝对值 ${point(d.absoluteDeltaMm)}）· 中点 ${point(d.midpointMm)} mm`)
        } else if (d.kind === 'part') {
          lines.push(
            `网格整体：体积 ${num(d.volumeMm3)} mm³ · 表面积 ${num(d.surfaceAreaMm2)} mm² · ` +
              `质心 ${point(d.centroidMm)} mm`,
          )
          lines.push(
            `  水密=${d.watertight ? '是' : '否'} · genus=${d.genus === null || d.genus === undefined ? '不可定义' : d.genus} · ` +
              `壳体 ${d.shellCount} · Euler ${d.eulerCharacteristic} · 边界边 ${d.boundaryEdgeCount} · 非流形边 ${d.nonManifoldEdgeCount}`,
          )
          lines.push(`  顶点 ${d.vertexCount} · 三角面 ${d.triangleCount}`)
          if (isTriple(d.bbox?.minMm) && isTriple(d.bbox?.maxMm)) {
            lines.push(`  包围盒 min=${point(d.bbox.minMm)} max=${point(d.bbox.maxMm)} mm`)
          }
          if (d.mesh) lines.push(`  网格：${d.mesh}`)
        } else if (d.kind === 'section') {
          lines.push(
            `截面：闭合环 ${d.closedLoopCount ?? 0}（外 ${d.outerCount ?? 0} / 孔 ${d.holeCount ?? 0}）` +
              ` · 开放链 ${d.openChainCount ?? 0} · 净面积 ${num(d.netAreaMm2)} mm²` +
              `（外 ${num(d.outerAreaMm2)} − 孔 ${num(d.holeAreaMm2)}）· 总周长 ${num(d.totalPerimeterMm)} mm`,
          )
          lines.push(`  平面过点 ${point(d.planePointMm)} · 法向 ${point(d.planeNormal)} · 水密=${d.watertight ? '是' : '否'}`)
          for (const loop of (d.loops ?? []).slice(0, 40)) {
            const tag = loop.kind === 'outer' ? '外环' : loop.kind === 'hole' ? '孔' : '开放链'
            lines.push(
              `  #${loop.id} ${tag}：${loop.areaMm2 === null || loop.areaMm2 === undefined ? '面积 —' : `面积 ${num(loop.areaMm2)} mm²`}` +
                ` · 周长 ${num(loop.perimeterMm)} mm · 中心 ${point(loop.centerMm)}` +
                `${loop.pointCount !== undefined ? ` · ${loop.pointCount} 点` : ''}`,
            )
          }
          if ((d.loops ?? []).length > 40) lines.push(`  …… 其余 ${d.loops.length - 40} 条环省略`)
          for (const hole of (d.holes ?? []).slice(0, 40)) {
            lines.push(
              `  孔 #${hole.loopId}：中心 ${point(hole.centerMm)} · 面积 ${num(hole.areaMm2)} mm² · ` +
                `等效直径 ${num(hole.equivalentDiameterMm)} mm`,
            )
          }
          for (const hd of (d.holeDistancesMm ?? []).slice(0, 40)) {
            lines.push(`  孔距 #${hd.a}–#${hd.b}：${num(hd.distanceMm)} mm`)
          }
          if ((d.holeDistancesMm ?? []).length > 40) lines.push(`  …… 其余 ${d.holeDistancesMm.length - 40} 条孔距省略`)
          if (typeof d.svg === 'string' && d.svg) lines.push(`  SVG：${d.svg.length} 字符（已放在回包 svg 字段）`)
          if (d.mesh) lines.push(`  网格：${d.mesh}`)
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