/**
 * 看：质量属性、包围盒、特征树、截图。
 *
 * 三验里的两验在这里落地——体积面积算不算得对（inspect），形状是不是你要的（view）。
 * 少任何一个都可能出现「体积一样但形状不一样」的假成功。
 */

import { readFileSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { basename, join } from 'node:path'
import { defineTool } from '../registry.js'
import { textOnly, withImage, failure, verifyBlock } from './common.js'

export function makeInspectTool({ call }) {
  return defineTool({
    name: 'sw_forge_mass_properties',
    description:
      '读文档的体积、质量、质心、惯性张量（3×3，kg·mm²）、包围盒、特征清单和异型孔巡检（孔型/规格/深度/螺纹深度/沉孔/孔位）；可选拓扑/回转体自检（默认 auto：面数 ≤150 或命中缓存才跑，结果按模型签名缓存）。',
    parameters: {
      type: 'object',
      properties: {
        features: { type: 'boolean', description: '是否列特征树，默认 true。' },
        sketches: {
          type: 'boolean',
          description:
            '是否单列全部顶层草图的占用范围与孤草图（未被子特征链/HoleWzd 消耗），默认 true；返回 sketchBounds。',
        },
        holes: {
          type: 'boolean',
          description:
            '是否回读异型孔特征清单（HoleWzd 的孔型/规格/深度/螺纹深度/沉孔/孔位），默认 true；返回 holes、holeCount、holePositionCount。',
        },
        diag: {
          type: 'string',
          enum: ['auto', 'on', 'off'],
          description:
            '拓扑自检 diag：auto（默认，面数≤150 或已有缓存时跑）、on（强制跑，复杂件可能要几十秒到几分钟，期间会刷进度）、off（跳过）。',
        },
        doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 300_000,
    async execute(args, exec) {
      try {
        const d = await call('inspect', args, exec)
        const lines = [`${d.type}：${d.doc}`]
        if (d.path) lines.push(`路径 ${d.path}`)
        const meta = []
        if (d.configuration) {
          const cfgCount = Array.isArray(d.configurations) ? d.configurations.length : 0
          meta.push(`配置 ${d.configuration}${cfgCount > 1 ? `（共 ${cfgCount} 个）` : ''}`)
        }
        if (d.units?.summary) meta.push(`单位 ${d.units.summary}（${d.units.detail ?? '线性/角度'}）`)
        const mat = materialName(d.material)
        meta.push(`材质 ${mat || '未指定'}`)
        if (d.dirty === true) meta.push('有未保存改动')
        else if (d.dirty === false) meta.push('已保存')
        if (d.fileMtime) meta.push(`更新 ${d.fileMtime}`)
        if (d.updateStamp !== undefined) meta.push(`updateStamp ${d.updateStamp}`)
        if (meta.length) lines.push(`摘要：${meta.join(' · ')}`)
        if (d.unitsError) lines.push(`单位读取失败：${d.unitsError}`)
        if (d.materialError) lines.push(`材质读取失败：${d.materialError}`)
        const tail = verifyBlock(d)
        if (tail) lines.push(tail)
        // 包围盒范围与重心单独两行：体积对不代表位置对，装夹与出图都要看这两组数。
        const box = d.bbox
        if (isTriple(box?.min_mm) && isTriple(box?.max_mm)) {
          const src = d.bboxSource || box.source || '未知'
          const trust = d.bboxTrust || box.trust || '未知'
          const method = box.method === 'extreme_points'
            ? '极值点紧盒'
            : box.method === 'envelope_fallback' ? 'GetBodyBox 包络（圆角可能虚胖）' : ''
          lines.push(`包围盒范围 min=${vec(box.min_mm)} max=${vec(box.max_mm)} mm（来源 ${src}${method ? `，${method}` : ''}，可信度 ${trust}）`)
          if (box.envelopeInflated) {
            const env = box.envelopeMm
            lines.push(`提示：GetBodyBox 包络虚显${Array.isArray(box.envelopeOverhangMm?.max) ? `（两侧外扩 min=${vec(box.envelopeOverhangMm.min)} max=${vec(box.envelopeOverhangMm.max)} mm）` : ''}，已按实体极值点收紧为紧包围盒${env && isTriple(env.size_mm) ? `（包络尺寸 ${vec(env.size_mm)} mm）` : ''}；验收尺寸以紧包围盒为准`)
          }
          if (box.warning) lines.push(`包围盒告警：${box.warning}`)
        }
        if (isTriple(d.partBoxLegacyMm?.min_mm) && isTriple(d.partBoxLegacyMm?.max_mm)
            && d.bboxSource === 'solid_bodies') {
          const lb = d.partBoxLegacyMm
          lines.push(`诊断留档：partBoxLegacyMm（已废弃，含草图/基准面，不参与验收）min=${vec(lb.min_mm)} max=${vec(lb.max_mm)} mm`)
        }
        if (isTriple(d.center_mm)) lines.push(`重心 ${vec(d.center_mm)} mm`)
        if (Array.isArray(d.moment_of_inertia_kg_mm2)) {
          lines.push('惯性张量 kg·mm²（3×3）：')
          for (const row of d.moment_of_inertia_kg_mm2) lines.push(`  [${row.map((v) => Number(v).toFixed(3)).join(', ')}]`)
        } else if (d.inertia_warning) {
          lines.push(`惯性张量读取失败：${d.inertia_warning}`)
        }
        if (d.solidCount === 0) lines.push('提示：当前零件实体数为 0（空壳文档）')
        const geoError = d.massError ?? d.geometryError
        if (geoError) lines.push(`几何读取失败：${geoError}`)
        if (d.bboxError) lines.push(`包围盒读取失败：${d.bboxError}`)
        if (d.sketchBounds) {
          const sb = d.sketchBounds
          if (!sb.readable) {
            lines.push(`草图范围读取失败：${sb.error ?? '不可读'}`)
          } else if (!sb.count) {
            lines.push('顶层草图：无')
          } else {
            lines.push(`顶层草图（${sb.count} 个，${sb.orphanSketches?.length ?? 0} 个孤草图）：`)
            for (const s of sb.sketches.slice(0, 12)) {
              const tag = s.orphan ? '孤草图·未消耗' : '已消耗'
              const range = isTriple(s.min_mm) && isTriple(s.max_mm)
                ? `min=${vec(s.min_mm)} max=${vec(s.max_mm)} mm` : '范围不可读'
              lines.push(`  ${s.name}（${s.type}，${tag}）：${range}`)
            }
            if (sb.sketches.length > 12) lines.push(`  ……另有 ${sb.sketches.length - 12} 个草图`)
            if (sb.orphanSketchBounds?.length) {
              const lo = [0, 1, 2].map((i) => Math.min(...sb.orphanSketchBounds
                .filter((s) => isTriple(s.min_mm)).map((s) => s.min_mm[i])))
              const hi = [0, 1, 2].map((i) => Math.max(...sb.orphanSketchBounds
                .filter((s) => isTriple(s.max_mm)).map((s) => s.max_mm[i])))
              if (lo.every(Number.isFinite) && hi.every(Number.isFinite)) {
                lines.push(`孤草图合计占用范围 min=${vec(lo)} max=${vec(hi)} mm（不计入 bbox）`)
              }
            }
          }
        }
        if (d.treeHygiene) {
          const h = d.treeHygiene
          if (h.error) {
            lines.push(`特征树整洁度读取失败：${h.error}`)
          } else {
            const head = h.status === 'warn' ? '需注意' : '良好'
            const orphan = h.orphanSketchCount == null ? '未知' : h.orphanSketchCount
            lines.push(`特征树整洁度：${head}｜基准面 ${h.planeCount ?? 0}（默认 ${h.defaultPlaneCount ?? 0} / 自定义 ${h.customPlaneCount ?? 0}），基准轴 ${h.axisCount ?? 0}，草图 ${h.sketchCount ?? 0}（孤儿 ${orphan}），未引用参考几何 ${h.unusedReferenceGeometry?.length ?? 0}`)
            if (h.customPlaneReuseRate != null) {
              lines.push(`自定义基准面复用率 ${(h.customPlaneReuseRate * 100).toFixed(0)}%（${h.customPlaneReferencedCount}/${h.customPlaneUsageCheckedCount} 已被下游引用）`)
            }
            for (const w of h.warnings || []) lines.push(`整洁度提示：${w}`)
          }
        }
        // 拓扑/回转体自检：无视觉模型时，靠这几行判断"是不是弯钩/有没有被做成回转体"。
        if (d.geometry_diag?.ok && Array.isArray(d.geometry_diag.summary)) {
          lines.push(...d.geometry_diag.summary)
          if (d.geometry_diag.cached) lines.push('（拓扑自检：缓存命中）')
        } else if (d.geometry_diag?.skipped) {
          lines.push(`拓扑自检已跳过：${d.geometry_diag.reason ?? 'skipped'}`)
        }
        if (Array.isArray(d.features) && d.features.length) {
          lines.push(`特征（${d.features.length}）：${d.features.map((f) => f.name ?? f).join(', ')}`)
        }
        if (d.holesError) lines.push(`孔特征读取失败：${d.holesError}`)
        if (Array.isArray(d.holes)) {
          if (!d.holes.length) {
            lines.push('异型孔：无')
          } else {
            lines.push(`异型孔（${d.holes.length} 个特征，${d.holePositionCount ?? 0} 个孔位）：`)
            for (const h of d.holes.slice(0, 12)) {
              const bits = [h.type ?? 'unknown']
              if (h.size) bits.push(h.size)
              if (h.standard) bits.push(h.standard)
              if (h.diameterMm != null) bits.push(`主孔Ø${fmtMm(h.diameterMm)}mm`)
              if (h.through) bits.push('贯通')
              else if (h.depthMm != null) bits.push(`深${fmtMm(h.depthMm)}mm`)
              if (h.threadDepthMm != null) bits.push(`螺纹深${fmtMm(h.threadDepthMm)}mm`)
              if (h.counterbore) {
                bits.push(`柱沉孔Ø${fmtMm(h.counterbore.diameterMm)}×${fmtMm(h.counterbore.depthMm)}mm`)
              }
              if (h.countersink) {
                bits.push(`锥沉孔Ø${fmtMm(h.countersink.diameterMm)}×${fmtMm(h.countersink.angleDeg)}°`)
              }
              const pos = Array.isArray(h.positions) ? h.positions : []
              if (pos.length) {
                const sample = pos.slice(0, 6).map((p) => `[${p.map((v) => fmtMm(v)).join(', ')}]`)
                const more = pos.length > 6 ? ` 等${pos.length}处` : ''
                const space = h.positionSpace === 'sketch-local' ? '（草图局部）' : ''
                bits.push(`位置${space} ${sample.join(' ')}${more}`)
              }
              if (h.sketch) bits.push(`草图 ${h.sketch}`)
              if (h.suppressed) bits.push('已压缩')
              if (h.error) bits.push(`读取失败 ${h.error}`)
              lines.push(`  ${h.name}：${bits.join(' / ')}`)
            }
            if (d.holes.length > 12) lines.push(`  ……另有 ${d.holes.length - 12} 个孔特征`)
          }
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

export function makeDeliverTools({ call, ctx, getAttachments }) {
  return [
    defineTool({
      name: 'sw_forge_export',
      description:
        '导出单个文档（STL、STEP、IGES、Parasolid、ACIS、PDF、DXF、DWG、eDrawings、图片、原生副本）、批量导出多个文件/多配置，或用 pack_and_go 打包当前模型及依赖。',
      parameters: {
        type: 'object',
        properties: {
          mode: {
            type: 'string',
            enum: ['single', 'batch', 'pack_and_go'],
            description:
              'single（默认，单文件）；batch（按 sources/formats/output_dir 批量导出，可配合 configurations 多配置）；pack_and_go（打包当前已保存模型及依赖）。',
          },
          path: { type: 'string', description: '单文件导出的目标全路径。扩展名决定格式。' },
          overwrite: { type: 'boolean', description: '目标已存在时是否覆盖，默认 false。' },
          doc: { type: 'string', description: '目标文档（single/pack_and_go）。省略时用当前活动文档。' },
          quality: {
            type: 'string',
            enum: ['coarse', 'fine'],
            description: 'STL 精度（仅 .stl 导出生效，导出后恢复原文档设置）。',
          },
          sheets: {
            type: 'string',
            enum: ['all', 'active'],
            description: '工程图 PDF 导出图纸范围：all 全部图纸 / active 当前图纸；省略按 SW 默认。',
          },
          sources: {
            type: 'array',
            items: { type: 'string' },
            description: 'batch 模式源文件全路径数组（.sldprt/.sldasm/.slddrw，最多 200 个）。',
          },
          formats: {
            type: 'array',
            items: { type: 'string' },
            description:
              'batch 模式导出格式数组（如 ["step","igs","stl"]，默认 ["step"]）；按声明支持的原生扩展名校验。',
          },
          output_dir: { type: 'string', description: 'batch / pack_and_go 输出目录。' },
          close_documents: {
            type: 'boolean',
            description: 'batch 模式导出后关闭本轮新打开的源文档，默认 true；已打开的文档不关闭。',
          },
          configurations: {
            anyOf: [
              { type: 'boolean' },
              { type: 'string' },
              { type: 'array', items: { type: 'string' } },
            ],
            description:
              'batch 模式多配置导出：true 或 "all" 导出全部配置，也可给配置名数组；输出名为 <stem>__<配置>.<ext>。',
          },
          include_drawings: { type: 'boolean', description: 'pack_and_go：包含关联工程图，默认 true。' },
          include_simulation_results: { type: 'boolean', description: 'pack_and_go：包含仿真结果，默认 false。' },
          include_toolbox_components: { type: 'boolean', description: 'pack_and_go：包含 Toolbox 件，默认 true。' },
          include_suppressed: { type: 'boolean', description: 'pack_and_go：包含压缩件，默认 false。' },
          flatten: { type: 'boolean', description: 'pack_and_go：全部平铺到输出目录，默认 false。' },
          fallback_policy: {
            type: 'string',
            enum: ['stage_dependencies', 'blocked'],
            description: 'pack_and_go：原生接口不可用或漏包时，依赖暂存（默认）或严格失败。',
          },
          hash: { type: 'boolean', description: '是否强制计算/跳过产物 sha256；省略按文件大小自动决定。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 300_000,
      async execute(args, exec) {
        try {
          const d = await call('export', args, exec)
          const mode = d.mode || 'single'
          if (mode === 'pack_and_go') {
            const backend = d.backend === 'native' ? '原生 Pack and Go' : '依赖暂存（非原生，需复核）'
            const lines = [
              `Pack&Go 完成（${backend}）：${d.producedCount ?? d.outputs?.length ?? 0} 个文件 → ${d.output_dir}`,
            ]
            if (d.fallbackReason) lines.push(`原生接口回退原因：${d.fallbackReason}`)
            for (const w of d.warnings || []) lines.push(`注意：${w}`)
            return { text: lines.join('\n') }
          }
          if (mode === 'batch') {
            const s = d.summary || {}
            const lines = [
              `批量导出：成功 ${s.succeeded ?? 0}/${s.outputs ?? 0} 个输出（文档 ${s.documents ?? 0} 个）→ ${d.output_dir}`,
            ]
            const failed = []
            for (const doc of d.documents || []) {
              if (doc.error) failed.push(`${basename(doc.source || '')}：${doc.error}`)
              for (const out of doc.outputs || []) {
                if (!out.success) failed.push(`${out.path || out.format || basename(doc.source || '')}：${out.error || '失败'}`)
              }
            }
            for (const line of failed.slice(0, 8)) lines.push(`失败：${line}`)
            if (failed.length > 8) lines.push(`……另有 ${failed.length - 8} 个失败输出`)
            return { text: lines.join('\n') }
          }
          return { text: `已导出 ${String(d.format || '').toUpperCase()}：${d.path}（${fmtBytes(d.bytes)}）` }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_view',
      description: '按四个标准视角出图，拼成一张看板。',
      parameters: {
        type: 'object',
        properties: {
          views: {
            type: 'array',
            items: { type: 'string' },
            description:
              '视角清单，默认 iso/front/top/right。可选 iso、front、back、left、right、top、bottom、trimetric、dimetric。',
          },
          path: { type: 'string', description: '看板保存路径（.png / .jpg）。省略时落到 shots 目录并带时间戳。' },
          width: { type: 'number', description: '整张看板的像素宽，默认 1400。' },
          cols: { type: 'number', description: '每行几格，默认 2。' },
          annotate: { type: 'boolean', description: '是否把体积/包围盒写在图下方，默认 true。' },
          quality: {
            anyOf: [
              { type: 'integer', minimum: 60, maximum: 95 },
              { type: 'string', enum: ['low', 'medium', 'high'] },
            ],
            description: 'JPEG 质量：60~95 的整数或 low/medium/high 预设，默认 88（PNG 忽略）。',
          },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: withImage,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const target = args.path || defaultShotPath()
          const d = await call('view', { ...args, path: target }, exec)

          const lines = [`看图：${d.path}（${d.width}×${d.height}，${fmtBytes(d.bytes)}）`]
          lines.push(`视角：${(d.views || []).map((v) => v.view).join(' / ')}`)
          if (d.facts) lines.push(d.facts)
          if (d.geometry_diag?.ok && Array.isArray(d.geometry_diag.summary)) {
            lines.push(...d.geometry_diag.summary)
          }
          if (Array.isArray(d.failed) && d.failed.length) {
            lines.push(`没截出来的视角：${d.failed.map((f) => `${f.view}（${f.error}）`).join('；')}`)
          }
          if (Array.isArray(d.notes) && d.notes.length) lines.push(`注意：${d.notes.join('；')}`)
          lines.push(
            `图在对话里，自己看；要给用户或留成文字结论再调 vision_describe(paths: ["${d.path}"], question: "这个零件形状是什么？与预期是否一致？")`,
          )
          const text = lines.join('\n')

          // 有 attachments 服务就把图直接送给模型看；没有就只给路径，不编造图片。
          // 这里的取值必须容错：框架的 ctx 代理在未 inject 时读属性会直接抛
          // 「cannot get property "attachments" without inject」，会把整条回包打成失败。
          const att = resolveAttachments(getAttachments, ctx)
          if (!att?.saveImage) return { text }

          try {
            const bytes = await readFile(d.path)
            const lower = d.path.toLowerCase()
            const mediaType = lower.endsWith('.jpg') || lower.endsWith('.jpeg') ? 'image/jpeg' : 'image/png'
            const ref = await att.saveImage({
              data: bytes,
              mediaType,
              name: basename(d.path),
            })
            return {
              text,
              images: [
                {
                  attachmentId: String(ref.attachmentId),
                  mediaType: ref.mediaType || mediaType,
                  bytes: Number(ref.bytes) || bytes.length,
                  width: Number(ref.width) || d.width,
                  height: Number(ref.height) || d.height,
                  name: ref.name ?? basename(d.path),
                },
              ],
            }
          } catch (error) {
            return { text: `${text}\n（图已落盘，但没能送进对话：${error.message}）` }
          }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}

function resolveAttachments(getAttachments, ctx) {
  try {
    const live = getAttachments?.()
    if (live?.saveImage) return live
  } catch {
    // 注入还没发生，继续往下探
  }
  try {
    return ctx?.attachments ?? null
  } catch {
    // 未 inject 的代理会抛错，当作"没有这个服务"
    return null
  }
}

function materialName(material) {
  if (!material) return ''
  if (typeof material === 'string') return material
  return String(material.material || material.materialId || '').trim()
}

/** 长度 3 的数值数组（坐标 / 尺寸）。其余形态一律当没给。 */
function isTriple(value) {
  return Array.isArray(value) && value.length === 3
}

/** `[1.234, 2, 3.5]` → `[1.23, 2.00, 3.50]`，让模型不用自己补位。 */
function vec(value) {
  return `[${value.map((v) => (Number(v) || 0).toFixed(2)).join(', ')}]`
}

function readForgeConfig() {
  try {
    const explicit = (process.env.SW_FORGE_CONFIG || '').trim()
    let file = explicit
    if (!file) {
      const base =
        process.platform === 'win32'
          ? process.env.APPDATA || join(homedir(), 'AppData', 'Roaming')
          : process.env.XDG_CONFIG_HOME || join(homedir(), '.config')
      file = join(base, 'sw-forge', 'config.json')
    }
    const data = JSON.parse(readFileSync(file, 'utf8'))
    return data && typeof data === 'object' ? data : {}
  } catch {
    return {}
  }
}

/** 截图目录：SW_FORGE_SHOTS_DIR > 配置 shots > $SW_FORGE_WORK/shots > 平台默认。 */
function defaultShotsDir() {
  const env = (process.env.SW_FORGE_SHOTS_DIR || '').trim()
  if (env) return env
  const cfg = readForgeConfig()
  if (cfg.shots) return String(cfg.shots)
  let work = (process.env.SW_FORGE_WORK || '').trim() || (cfg.work ? String(cfg.work) : '')
  if (!work) {
    work =
      process.platform === 'win32'
        ? join(process.env.LOCALAPPDATA || join(homedir(), 'AppData', 'Local'), 'sw-forge')
        : join(process.env.XDG_DATA_HOME || join(homedir(), '.local', 'share'), 'sw-forge')
  }
  return join(work, 'shots')
}

function defaultShotPath() {
  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
  return join(defaultShotsDir(), `look-${stamp}.png`)
}

function fmtMm(n) {
  const v = Number(n)
  if (!Number.isFinite(v)) return String(n ?? '?')
  return String(Math.round(v * 1000) / 1000)
}

function fmtBytes(n) {
  const v = Number(n) || 0
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / 1024 / 1024).toFixed(1)} MB`
}