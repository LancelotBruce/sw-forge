/**
 * 网格逆向分析工具（纯离线，不依赖 SolidWorks COM）。
 *
 * 这些 op 把逆向建模时反复临时写的脚本变成可复用工具：
 *   sw_mesh_components     拆 3MF/STL 组件并统计体积/面积/水密
 *   sw_mesh_slice          任意 X/Y/Z 平面切片 → 轮廓环/面积
 *   sw_mesh_views          三视图轮廓渲染出图
 *   sw_mesh_shape_compare  两件网格三视图 IoU + 高度场对比（出差异图）
 */

import { defineTool } from '../registry.js'
import { textOnly, failure, round } from './common.js'

function fmtVec(v) {
  return Array.isArray(v) ? v.map((x) => round(x, 3)).join(', ') : String(v)
}

function fmtStats(s) {
  const lines = [
    `三角面 ${s.triangles} / 顶点 ${s.vertices} / 水密 ${s.watertight}`,
    `包围盒 X ${round(s.bboxMin[0], 3)}~${round(s.bboxMax[0], 3)}  Y ${round(s.bboxMin[1], 3)}~${round(s.bboxMax[1], 3)}  Z ${round(s.bboxMin[2], 3)}~${round(s.bboxMax[2], 3)}`,
    `尺寸 ${fmtVec(s.bboxSize)} mm，面积 ${round(s.areaMm2, 2)} mm²，体积 ${round(s.volumeMm3, 2)} mm³`,
  ]
  return lines.join('\n')
}

export function makeReverseTools({ call }) {
  const tools = []

  tools.push(defineTool({
    name: 'sw_mesh_components',
    description: '拆 STL / 3MF 的组件并统计：三角面、包围盒、尺寸、面积、体积、水密。纯离线解析，不需要打开 SolidWorks。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: 'STL / 3MF 绝对路径' },
        component: {
          type: ['string', 'integer'],
          description: '可选：按索引或名称片段选组件（多组件 3MF 必须指定才能确定单个件）',
        },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_components', args, exec)
        const lines = [`文件: ${d.path}（${d.format}，单位 ${d.unit}，组件 ${d.componentCount} 个）`]
        for (const c of d.components || []) {
          lines.push(`\n[${c.index}] ${c.name}\n${fmtStats(c)}`)
        }
        if (d.total) lines.push(`\n合计:\n${fmtStats(d.total)}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_mesh_slice',
    description: '用 X/Y/Z 平面切 STL / 3MF 组件，返回闭合轮廓环、面积、包围盒；可输出切片轮廓图供核对。纯离线。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: 'STL / 3MF 绝对路径' },
        component: { type: ['string', 'integer'], description: '3MF 多组件时指定组件索引或名称片段' },
        axis: { type: 'string', enum: ['x', 'y', 'z'], description: '切片法向轴，默认 z' },
        values: {
          type: 'array',
          items: { type: 'number' },
          description: '切片位置数组（mm），如 [1, 2, 4]',
        },
        mergeTolMm: { type: 'number', description: '端点合并容差 mm，默认自动' },
        outPng: { type: 'string', description: '可选：切片轮廓拼图输出路径' },
      },
      required: ['path', 'values'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_slice', args, exec)
        const lines = [`切片 ${d.path}（${d.component.name}，轴 ${d.axis}，${d.slices.length} 层）`]
        for (const sl of d.slices) {
          lines.push(
            `\n${sl.axis}=${round(sl.valueMm, 3)} mm：面积 ${round(sl.areaMm2, 3)} mm²，闭环 ${sl.closedLoopCount ?? 0} 个，环 ${sl.loopCount ?? (sl.loops || []).length} 个` +
            (sl.bboxUvMm ? `，范围 [${fmtVec(sl.bboxUvMm)}]` : '')
          )
        }
        if (d.artifacts && d.artifacts.length) lines.push(`\n输出图: ${d.artifacts.join(' ; ')}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_mesh_views',
    description: '把 STL / 3MF 的三视图（top/front/right）轮廓渲染成 PNG 并返回各视图面积与范围，用于人工或视觉模型核对。纯离线。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: 'STL / 3MF 绝对路径' },
        component: { type: ['string', 'integer'], description: '可选：组件索引或名称片段；不填时单组件自动取唯一组件，多组件合并' },
        views: { type: 'array', items: { type: 'string', enum: ['top', 'front', 'right'] }, description: '默认 top/front/right' },
        stepMm: { type: 'number', description: '栅格步长 mm，默认自动（最长边约 360 像素）' },
        outDir: { type: 'string', description: '输出 PNG 目录' },
        prefix: { type: 'string', description: '输出文件名前缀，默认取文件名' },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_views', args, exec)
        const lines = [`视图渲染 ${d.path}（${d.component}）`]
        for (const [v, m] of Object.entries(d.views || {})) {
          lines.push(`${v}: 面积 ${round(m.areaMm2, 3)} mm²，范围 [${fmtVec(m.bboxUvMm)}]，栅格 ${m.grid.width}x${m.grid.height}（步长 ${round(m.grid.stepMm, 4)} mm）`)
        }
        if (d.artifacts && d.artifacts.length) lines.push(`输出图: ${d.artifacts.join(' ; ')}`)
        lines.push(`\n${fmtStats(d.stats)}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_mesh_shape_compare',
    description: '对比目标网格与参考网格（STL / 3MF）的三视图轮廓 IoU、高度场差值、包围盒尺寸差，并输出差异三联图。参考为多组件 3MF 时自动逐个比对选最佳组件。纯离线。',
    parameters: {
      type: 'object',
      properties: {
        targetPath: { type: 'string', description: '目标件 STL / 3MF 绝对路径' },
        referencePath: { type: 'string', description: '参考件 STL / 3MF 绝对路径' },
        targetComponent: { type: ['string', 'integer'], description: '目标多组件时指定组件' },
        referenceComponent: { type: ['string', 'integer'], description: '参考多组件时指定组件；不填则全部比对取最佳' },
        views: { type: 'array', items: { type: 'string', enum: ['top', 'front', 'right'] }, description: '默认 top/front/right' },
        checks: { type: 'array', items: { type: 'string', enum: ['silhouette', 'height', 'bbox'] }, description: '默认三项全算' },
        stepMm: { type: 'number', description: '栅格步长 mm，默认自动' },
        align: { type: 'string', enum: ['bbox_center', 'none'], description: '目标与参考的投影对齐方式，默认 bbox_center（只平移不缩放）' },
        heightView: { type: 'string', enum: ['top', 'front', 'right'], description: '高度场对比视图，默认 top' },
        heightTolMm: { type: 'number', description: '高度差超限面积统计阈值 mm，默认 0.3' },
        outPng: { type: 'string', description: '可选：差异三联图输出路径' },
        maxComponents: { type: 'integer', description: '多组件参考最多比对数量，默认 16' },
      },
      required: ['targetPath', 'referencePath'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_shape_compare', args, exec)
        const r = d.result
        const m = r.metrics
        const lines = [
          `目标: ${d.targetPath}`,
          `参考: ${d.referencePath}（${d.referenceComponentCount} 个组件；最佳组件 [${r.bestIndex}] ${r.bestName}，综合分 ${round(r.bestScore, 4)}）`,
        ]
        for (const [k, v] of Object.entries(m)) {
          if (k.startsWith('silhouette_')) {
            lines.push(`${v.view}: IoU ${round(v.iou, 4)}，缺失 ${round(v.missingAreaMm2, 2)} mm²，多余 ${round(v.extraAreaMm2, 2)} mm²（参考 ${round(v.refAreaMm2, 2)} / 当前 ${round(v.targetAreaMm2, 2)} mm²）`)
          } else if (k.startsWith('height_')) {
            lines.push(`高度场(${v.heightView ?? k.replace('height_', '')}): |Δz| 平均 ${v.meanAbsDzMm} mm，P95 ${v.p95AbsDzMm} mm，最大 ${v.maxAbsDzMm} mm，超 ${v.tolMm} mm 面积 ${v.areaDzGtTolMm2} mm²`)
          } else if (k === 'bbox') {
            lines.push(`包围盒尺寸差: Δ ${fmtVec(v.deltaSizeMm)} mm（最大 ${v.maxDeltaSizeMm} mm）`)
          }
        }
        if (r.components && r.components.length > 1) {
          lines.push('\n参考各组件候选：')
          for (const c of r.components) {
            const iou = Object.entries(c.silhouetteIoU || {}).map(([v, x]) => `${v}=${round(x, 3)}`).join(' ')
            lines.push(`[${c.index}] ${c.name}: 分 ${round(c.score, 3)} ${iou}`)
          }
        }
        if (r.artifacts && r.artifacts.length) lines.push(`\n差异图: ${r.artifacts.join(' ; ')}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_mesh_convert',
    description: '离线多格式网格转换：STL / 3MF / OBJ / PLY / OFF / GLB / glTF → STL 或 3MF（mm）。写后自动回读校验面数与包围盒，返回输出路径、字节数与 SHA-256。CAD 实体/Blender 重格式不走这里（按提示走原生适配）。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '源网格文件绝对路径（STL/3MF/OBJ/PLY/OFF/GLB/glTF）' },
        out: { type: 'string', description: '输出文件绝对路径，扩展名 .stl（合并网格）或 .3mf（保留对象名/多组件）' },
        unitScale: { type: 'number', description: '可选：源单位换算到 mm 的倍数（覆盖默认；glTF 默认米→mm ×1000）' },
        glbUnit: { type: 'string', enum: ['m', 'cm', 'mm', 'in', 'ft'], description: 'GLB/glTF 源单位，默认 m（规范默认米→mm ×1000）' },
        overwrite: { type: 'boolean', description: '目标已存在时是否覆盖，默认 false' },
      },
      required: ['path', 'out'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_convert', args, exec)
        const lines = [
          `已转换: ${d.path}（${d.format}，单位 ${d.unit ?? 'unitless'}，换算 ×${d.unitScale}）`,
          `输出: ${d.outPath}（${d.outFormat}，${d.receipt?.bytes ?? '?'} 字节，SHA-256 ${d.receipt?.sha256 ?? '?'}）`,
          `组件 ${d.components?.length ?? 0} 个 / 三角面 ${d.triangleTotal}；尺寸 ${fmtVec(d.sizeMm)} mm`,
          `写后回读: ${d.readback?.ok ? '通过' : '未通过'}（${d.readback?.format}，${d.readback?.triangles} 面，${d.readback?.components} 组件）`,
        ]
        if (d.warnings && d.warnings.length) lines.push(`提示: ${d.warnings.join('；')}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_cad_to_mesh',
    description: '经 SolidWorks 导入外来 CAD 文件（STEP/STP/IGS/IGES）并导出为 STL（mm），自动回读校验面数与包围盒并返回回执；导入用临时文档，导出后立即关闭，不改源文件。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '源 CAD 文件绝对路径（.step/.stp/.igs/.iges）' },
        out: { type: 'string', description: '输出 STL 绝对路径（.stl）' },
        overwrite: { type: 'boolean', description: '目标已存在时是否覆盖，默认 false' },
      },
      required: ['path', 'out'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('cad_to_mesh', args, exec)
        const lines = [
          `已导入 ${d.path}（${d.format}）并导出: ${d.outPath}（${d.outFormat}）`,
          `三角面 ${d.triangleTotal}；尺寸 ${fmtVec(d.sizeMm)} mm`,
          `回执: ${d.receipt?.bytes} 字节，SHA-256 ${d.receipt?.sha256}`,
          `写后回读: ${d.readback?.ok ? '通过' : '未通过'}（${d.readback?.format}，${d.readback?.triangles} 面）`,
        ]
        if (d.snapshot && d.snapshot.volume_mm3 != null) lines.push(`SolidWorks 实体体积: ${round(d.snapshot.volume_mm3, 3)} mm³`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

tools.push(defineTool({
    name: 'sw_blender_convert',
    description: '可选 Blender 适配器：用本机 Blender 后台导入导出 BLEND / FBX / DAE / USD / GLB / glTF / OBJ / PLY / STL。用于 .blend/.fbx 等重格式与通用网格互转；导出为 STL/OBJ/PLY/GLB 时自动离线回读校验。未安装 Blender 会明确报 BLENDER_NOT_FOUND。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '源文件绝对路径（.blend/.fbx/.dae/.usd/.usdz/.glb/.gltf/.obj/.ply/.stl）' },
        out: { type: 'string', description: '输出文件绝对路径（.blend/.fbx/.glb/.gltf/.obj/.ply/.stl）' },
        overwrite: { type: 'boolean', description: '目标已存在时是否覆盖，默认 false' },
        timeoutSec: { type: 'number', description: 'Blender 后台执行超时秒数，默认 300' },
        unitScale: { type: 'number', description: '可选：导出前整体缩放倍数（默认 1）；源数值按 mm 而 Blender/glTF 按米解释时可传 0.001' },
      },
      required: ['path', 'out'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 360_000,
    async execute(args, exec) {
      try {
        const d = await call('blender_convert', args, exec)
        const lines = [
          `已转换: ${d.path}（${d.format}）→ ${d.outPath}（${d.outFormat}）`,
          `Blender: ${d.blenderVersion || '未知版本'}（${d.blenderExe || '?'}）`,
          `对象 ${d.objectCount} 个 / 顶点 ${d.vertices} / 多边形 ${d.polygons}；缩放 ×${d.unitScale ?? 1}；回执 ${d.receipt?.bytes} 字节，SHA-256 ${d.receipt?.sha256}`,
        ]
        if (d.readback) {
          lines.push(`离线回读: ${d.readback.ok ? '通过' : '未通过'}（${d.readback.format}，${d.readback.triangles} 面，${d.readback.components} 组件，尺寸 ${fmtVec(d.readback.sizeMm)} mm）`)
        }
        if (d.note) lines.push(`说明: ${d.note}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  return tools
}