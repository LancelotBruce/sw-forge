/**
 * 网格逆向分析工具（纯离线，不依赖 SolidWorks COM）。
 *
 * 这些 op 把逆向建模时反复临时写的脚本变成可复用工具：
 *   sw_mesh_components     拆 3MF/STL 组件并统计体积/面积/水密
 *   sw_mesh_slice          任意 X/Y/Z 平面切片 → 轮廓环/面积
 *   sw_mesh_tooth_profile  切片齿形参数识别（内外齿/FFT齿数/齿顶齿根/节圆模数/渐开线压力角/双截面螺旋角）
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
    description: '拆 STL / 3MF 的组件并统计：三角面、包围盒、尺寸、面积、体积、水密。单文件 STL 内多个不连通壳体自动按连通壳体拆件（命名 <文件名>_shellN）。纯离线解析，不需要打开 SolidWorks。',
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
    name: 'sw_mesh_tooth_profile',
    description: '通用齿形/齿廓参数识别（纯离线，不依赖 SolidWorks）：在齿宽中部（或指定轴向位置）用垂直轴线平面切 STL/3MF/OBJ/PLY/OFF/GLB/glTF 网格，取闭合轮廓环按质心转极坐标 r(θ)，FFT 齿频求齿数 N 与角周期，按扇区中位数提取齿顶/齿根直径，以 r(θ) 中位数（齿厚角宽=齿槽角宽）反推分度圆与模数候选；按 14.5°/20°/25° 候选拟合渐开线，输出残差最小的压力角与拟合误差；再沿轴向扫齿段、用 5 层截面 FFT 相位解缠反算螺旋角（直齿为 0°，不可测为 null 不猜）。输出 teethCount/tipDiameterMm/rootDiameterMm/pitchDiameterMm/moduleMm/pressureAngleDeg/helixAngleDeg/fitError/confidence 等；非齿轮/非渐开线返回 recognized:false 与原因，不硬给结果。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '网格文件绝对路径（STL/3MF/OBJ/PLY/OFF/GLB/glTF）' },
        component: { type: ['string', 'integer'], description: '单文件多组件/多连通壳时按索引或名称片段选件' },
        axis: { type: 'string', enum: ['x', 'y', 'z'], description: '齿轮轴线/截面法向轴，默认 z' },
        sliceZMm: { type: 'number', description: '截面沿 axis 的坐标 mm；省略时取包围盒中点 50%' },
        zRatio: { type: 'number', description: '截面沿 axis 的相对位置 0~1（备选，与 sliceZMm/value 互斥）' },
        value: { type: 'number', description: 'sliceZMm 的兼容旧名（与 sliceZMm/zRatio/z 互斥）' },
        z: { type: 'number', description: 'value 的兼容旧名（仅 axis=z 习惯写法）' },
        profile: { type: 'string', enum: ['auto', 'external', 'internal'], description: '轮廓类型，默认 auto（外轮廓/孔轮廓均扫描取置信度最高）' },
        toothCountHint: { type: 'integer', description: '可选齿数提示（3~1000）：提示须有主导齿频和谐波能量才采用，否则按频谱并告警' },
        moduleHint: { type: 'number', description: '可选模数提示 mm（仅用于对照/告警，不替代轮廓实测分度圆）' },
        samples: { type: 'integer', description: '极坐标重采样点数，默认 4096（1024~16384）' },
        minTeeth: { type: 'integer', description: '最小齿数搜索下限，默认 3' },
        maxTeeth: { type: 'integer', description: '最大齿数搜索上限，默认 300（上限 500）' },
        minFitR2: { type: 'number', description: '周期齿形谐波拟合 R² 下限，默认 0.60' },
        minHeightRatio: { type: 'number', description: '径向起伏比下限（(齿顶-齿根)/平均半径），默认 0.02' },
        maxHeightRatio: { type: 'number', description: '径向起伏比上限，默认 0.90' },
        outPng: { type: 'string', description: '可选：输出切片轮廓核对图 PNG 路径' },
        unitScale: { type: 'number', description: '可选：网格坐标统一乘的缩放系数（如 25.4）' },
        glbUnit: { type: 'string', enum: ['m', 'mm', 'cm'], description: 'GLB/glTF 单位，默认 m' },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_tooth_profile', args, exec)
        if (!d.recognized) {
          const rej = (d.rejections || []).slice(0, 4).map((r) =>
            `  loop#${r.loopId}(${r.loopKind}/${r.profile})：${r.reason}`)
          const lines = [
            `未识别为渐开线齿形: ${d.component} · ${d.axis}=${round(d.sliceZMm ?? d.valueMm, 3)} mm`,
            `原因: ${d.reason || '未知'}`,
          ]
          if (rej.length) lines.push(`扫描结果:\n${rej.join('\n')}`)
          if (d.warnings && d.warnings.length) lines.push(`提示: ${d.warnings.join('；')}`)
          if (d.artifacts && d.artifacts.length) lines.push(`输出图: ${d.artifacts.join(' ; ')}`)
          return { text: lines.join('\n') }
        }
        const typeLabel = d.profile === 'internal' ? '内齿' : '外齿'
        const paCands = (d.pressureAngleCandidates || []).map((c) =>
          `${c.angleDeg}°=${c.fitError == null ? c.status : round(c.fitError, 5) + ' mm'}`).join(' / ')
        const helix = d.helixAngleDeg == null
          ? '未测得（不猜）'
          : (Math.abs(d.helixAngleDeg) < 0.05 ? '0°（直齿）' : `${round(d.helixAngleDeg, 2)}°`)
        const lines = [
          `齿形截面: ${d.component} · ${d.axis}=${round(d.sliceZMm ?? d.valueMm, 3)} mm（${d.sliceSource || 'midpoint'}）· ${typeLabel}，齿数 ${d.teethCount}`,
          `齿顶 Ø${round(d.tipDiameterMm, 3)} mm · 齿根 Ø${round(d.rootDiameterMm, 3)} mm · 齿高 ${round(d.toothHeightMm, 3)} mm`,
          `分度圆 Ø${round(d.pitchDiameterMm, 3)} mm（r(θ)中位数=齿厚齿槽等宽）· 模数 ${round(d.moduleMm, 4)} mm · 周节 ${round(d.circularPitchMm, 3)} mm` +
            (d.moduleStandardMm != null ? ` · 最近标准模数 ${d.moduleStandardMm} mm（候选 ${fmtVec(d.moduleCandidatesMm)}）` : ''),
          `压力角 ${d.pressureAngleDeg}°（候选拟合残差 ${paCands}）· 螺旋角 ${helix}`,
          `中心 ${fmtVec(d.centerMm)} mm · 拟合 R²=${round(d.fitR2, 4)} · 径向起伏比 ${round(d.heightRatio, 4)} · 拟合误差 ${round(d.fitError, 5)} mm · 置信度 ${d.confidence}`,
        ]
        if (d.warnings && d.warnings.length) lines.push(`提示: ${d.warnings.join('；')}`)
        if (d.artifacts && d.artifacts.length) lines.push(`输出图: ${d.artifacts.join(' ; ')}`)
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
    name: 'sw_import_step',
    description: '经 SolidWorks 将 STEP/IGES 导入为可编辑零件并另存 .sldprt（不保留 3D Interconnect 链接）。导入用临时文档，校验零件类型与实体数（可用 expectSolids 严格校验）后保存并回读；默认关闭临时文档，可传 keepOpen=true 保留继续建模。不用于转 STL（转网格用 sw_cad_to_mesh）。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '源 CAD 文件绝对路径（.step/.stp/.igs/.iges）' },
        out: { type: 'string', description: '输出可编辑零件绝对路径（.sldprt，新的或 overwrite=true 覆盖）' },
        overwrite: { type: 'boolean', description: '目标 .sldprt 已存在时是否覆盖，默认 false' },
        expectSolids: { type: 'integer', description: '可选：期望导入的实体（SolidBody）数量，不符则报 CAD_IMPORT_COUNT_MISMATCH 且不保存' },
        keepOpen: { type: 'boolean', description: '保存后是否保留导入文档打开继续建模，默认 false（关闭临时文档）' },
      },
      required: ['path', 'out'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 240_000,
    async execute(args, exec) {
      try {
        const d = await call('import_step', args, exec)
        const lines = [
          `可编辑导入: ${d.path}（${d.format}）→ ${d.outPath}（${d.outputFormat}）`,
          `实体: ${d.solidBodies} 个（总 body ${d.bodyCount}，曲面体 ${d.surfaceBodies}）；特征 ${d.featureCount} 个；导入返回码 ${d.importErrors}`,
          `回执: ${d.receipt?.bytes} 字节，SHA-256 ${d.receipt?.sha256}`,
        ]
        if (d.snapshot && d.snapshot.volume_mm3 != null) lines.push(`SolidWorks 实体体积: ${round(d.snapshot.volume_mm3, 3)} mm³；表面积 ${round(d.snapshot.surface_area_mm2, 3)} mm²`)
        lines.push(`导入临时文档: ${d.keepOpen ? `保留打开（${d.importedTitle}）` : (d.documentClosed ? '已关闭' : '未关闭')}`)
        if (d.warnings && d.warnings.length) lines.push(`提示: ${d.warnings.join('；')}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_mesh_repair',
    description: '离线网格修复（3D 打印前处理）：顶点焊接去重、删除重复/退化三角面、法线统一朝外（保留内腔壳反向）、按最大边数补洞、流形边折叠减面；输出 .stl 或 .3mf 并回读校验，报告修复前后 facets/points/水密/边界边/非流形边/壳体/体积/面积/包围盒及各项变更。不依赖 SolidWorks。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '源网格文件绝对路径（STL/3MF/OBJ/PLY/OFF/GLB/glTF）' },
        out: { type: 'string', description: '输出文件绝对路径（.stl 合并网格或 .3mf 保留对象名/多组件）' },
        overwrite: { type: 'boolean', description: '目标已存在时是否覆盖，默认 false' },
        dedupe: { type: 'boolean', description: '是否去除重复三角面（按无向顶点三元组），默认 true' },
        fixNormals: { type: 'boolean', description: '是否统一法线朝向（壳体朝外、嵌套内腔壳反向），默认 true' },
        fillHoles: { type: 'integer', description: '补洞：允许补的边界环最大边数（0=跳过，默认 0）；超过限制的洞跳过并在 warnings 说明' },
        targetFacets: { type: 'integer', description: '减面目标三角面数（可选，0=不减面；只折叠流形内部边，保持流形与朝向）' },
        weldTolMm: { type: 'number', description: '顶点焊接容差 mm，默认 0.00001（1e-5 mm）' },
        unitScale: { type: 'number', description: '可选：源单位换算到 mm 的倍数（覆盖默认；glTF 默认米→mm ×1000）' },
        glbUnit: { type: 'string', enum: ['m', 'cm', 'mm', 'in', 'ft'], description: 'GLB/glTF 源单位，默认 m' },
      },
      required: ['path', 'out'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 300_000,
    async execute(args, exec) {
      try {
        const d = await call('mesh_repair', args, exec)
        const b = d.before || {}
        const a = d.after || {}
        const c = d.changes || {}
        const lines = [
          `已修复: ${d.path}（${d.format}）→ ${d.outPath}（${d.outFormat}）`,
          `三角面: ${b.facets} → ${a.facets}；顶点: ${b.points} → ${a.points}；尺寸 ${fmtVec(a.sizeMm)} mm`,
          `修复前: 水密 ${b.watertight ? '是' : '否'}，边界边 ${b.boundaryEdges}，非流形边 ${b.nonManifoldEdges}，壳体 ${b.shells}，体积 ${round(b.volumeMm3, 3)} mm³`,
          `修复后: 水密 ${a.watertight ? '是' : '否'}，边界边 ${a.boundaryEdges}，非流形边 ${a.nonManifoldEdges}，壳体 ${a.shells}，体积 ${round(a.volumeMm3, 3)} mm³`,
          `变更: 退化面删除 ${c.degenerateFacetsRemoved ?? 0}，重复面删除 ${c.duplicateFacetsRemoved ?? 0}，法线翻转 ${c.normalsFlipped ?? 0}，补洞 ${c.holesFilled ?? 0}/${c.holesFound ?? 0}（跳过 ${c.holesSkipped ?? 0}），减面 ${c.facetsRemovedByDecimate ?? 0}`,
          `写后回读: ${d.readback?.ok ? '通过' : '未通过'}（${d.readback?.format}，${d.readback?.facets} 面，${d.readback?.components} 组件）；回执 ${d.receipt?.bytes} 字节，SHA-256 ${d.receipt?.sha256}`,
        ]
        if (c.decimateTargetFacets > 0) lines.push(`减面目标 ${c.decimateTargetFacets}: ${c.decimateTargetReached ? '已达到' : '未达到'}（实际 ${a.facets} 面）`)
        if (d.warnings && d.warnings.length) lines.push(`提示: ${d.warnings.join('；')}`)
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