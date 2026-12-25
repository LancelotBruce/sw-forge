/**
 * sw_forge_library_part —— D9 本地标准件实体库（99 规格 / 14 族）。
 *
 * 不连 SolidWorks、不占实机窗口：list 检索规格，get 看参数/datums/双 LOD 路径，
 * import 校验 SHA-256 后把 STEP 或 STL 复制到 $SW_FORGE_WORK/library_imports（或 outDir）。
 * fit 是装配/契约 LOD；visual 仅作显示（可能 alias-fit）。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const fmt = (v, digits = 3) => {
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v)
  return String(Math.round(n * 10 ** digits) / 10 ** digits)
}

const vec = (p) => (Array.isArray(p) ? `[${p.map((v) => fmt(v, 3)).join(', ')}]` : '—')

export function makeLibraryTool({ call }) {
  return defineTool({
    name: 'sw_forge_library_part',
    description:
      '本地标准件实体库（99 规格 / 14 族：ISO/DIN 螺栓、螺钉、螺母、垫圈、挡圈、键、销、' +
      '轴承、O 型圈、压缩弹簧、轴环等；随包附带 STEP/STL 实体与 part.json）。' +
      'op=list 按 family/package/query/lod 检索；op=get 看参数、datums、bbox/体积、fit/visual 路径与哈希；' +
      'op=import 校验 SHA-256 后把 STEP/STL 复制到工作目录并返回 libraryRef（不连 SolidWorks，不占实机窗口）。' +
      'fit 用于装配/检查，visual 仅显示；import 后用 sw_forge_open / sw_forge_assembly 导入 STEP，STL 可直接给 sw_forge_measure_mesh。',
    parameters: {
      type: 'object',
      properties: {
        op: {
          type: 'string',
          enum: ['list', 'get', 'import'],
          description: 'list 检索 | get 取单个规格详情 | import 复制并校验文件。',
        },
        specId: { type: 'string', description: '规格 id，如 "iso4762.M5x16"；get/import 必填，可先 list 查。' },
        lod: { type: 'string', enum: ['fit', 'visual'], description: 'LOD：fit（默认，装配/契约）或 visual（仅显示）。' },
        format: { type: 'string', enum: ['step', 'stl'], description: 'import 输出格式，默认 step。' },
        package: { type: 'string', description: 'list 过滤：包名（当前只有 core）。' },
        family: { type: 'string', description: 'list 过滤：族 id，如 iso4762、iso4014、din471。' },
        query: { type: 'string', description: 'list 过滤：id/规格/标准/中文族名/标签/参数关键词，如 "内六角 M5"。' },
        limit: { type: 'integer', minimum: 1, maximum: 100, description: 'list 返回条数，默认 30，最大 100。' },
        part: { type: 'string', description: 'import 输出文件名（不含扩展名），默认 <specId>_<lod>。' },
        outDir: { type: 'string', description: 'import 输出目录；省略用 $SW_FORGE_WORK/library_imports。' },
      },
      required: ['op'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('library_part', args, exec)
        const lines = []
        if (d.op === 'list') {
          lines.push(
            `标准件库 ${d.catalogVersion ?? '?'}：共 ${d.total ?? '?'} 规格，匹配 ${d.matched ?? '?'}，显示 ${d.shown ?? '?'}`,
          )
          const fams = (d.families ?? []).map((f) => `${f.name || f.id}(${f.id})×${f.count}`)
          if (fams.length) lines.push(`族系：${fams.join('；')}`)
          for (const row of d.specs ?? []) {
            const lods = (row.lods ?? []).join('/') || '—'
            const datums = (row.datums ?? []).join(',') || '—'
            lines.push(
              `- ${row.id} | ${row.spec ?? ''} | ${row.familyName || row.family} | ${row.standard ?? ''} | ` +
                `LOD ${lods} | datums ${datums} | pkg ${row.package ?? ''}`,
            )
          }
          if (d.note) lines.push(`说明：${d.note}`)
        } else if (d.op === 'get') {
          const fam = d.familyName ? `${d.familyName}（${d.family}）` : d.family
          lines.push(`规格 ${d.specId} · ${fam} · ${d.standard || ''}`)
          lines.push(`  包 ${d.package} · 状态 ${d.status} · 目录版本 ${d.catalogVersion}`)
          if (d.params && Object.keys(d.params).length) {
            lines.push(`  参数：${Object.entries(d.params).map(([k, v]) => `${k}=${v}`).join('，')}`)
          }
          const datumNames = d.datumsNamed ?? Object.keys(d.datums ?? {})
          if (datumNames.length) lines.push(`  datums：${datumNames.join('、')}`)
          if (d.bboxMm?.size) lines.push(`  包围盒：${vec(d.bboxMm.size)} mm · 体积 ${fmt(d.volumeMm3, 3)} mm³`)
          if (d.dimensionSource) lines.push(`  尺寸来源：${d.dimensionSource}`)
          for (const lod of ['fit', 'visual']) {
            const entry = d.lods?.[lod]
            if (!entry) continue
            const bits = []
            if (entry.mode) bits.push(`mode=${entry.mode}`)
            if (entry.triangles !== undefined) bits.push(`triangles=${entry.triangles}`)
            lines.push(`  ${lod}${entry.role && entry.role !== lod ? `(${entry.role})` : ''}：${bits.join('，') || '—'}`)
            if (entry.stepPath) lines.push(`    STEP：${entry.stepPath}${entry.stepExists ? '' : '（缺失）'}`)
            if (entry.stlPath) lines.push(`    STL ：${entry.stlPath}${entry.stlExists ? '' : '（缺失）'}`)
            if (entry.stepSha256) lines.push(`    step sha256 ${entry.stepSha256}`)
            if (entry.stlSha256) lines.push(`    stl  sha256 ${entry.stlSha256}`)
          }
          if (d.partJsonPath) lines.push(`  part.json：${d.partJsonPath}`)
        } else if (d.op === 'import') {
          lines.push(`标准件已复制：${d.path}`)
          lines.push(
            `  ${d.specId} · ${d.lod}/${d.format}${d.mode ? `（${d.mode}）` : ''} · ${d.sizeBytes} 字节 · ` +
              `SHA-256 校验=${d.verified ? '通过' : '未通过'}${d.reused ? ' · 复用已有相同文件' : ''}`,
          )
          lines.push(`  sha256 ${d.sha256}`)
          if (d.bboxMm?.size) lines.push(`  包围盒 ${vec(d.bboxMm.size)} mm · 体积 ${fmt(d.volumeMm3, 3)} mm³`)
          if (d.libraryRef) lines.push(`  libraryRef ${JSON.stringify(d.libraryRef)}`)
          if (d.note) lines.push(`说明：${d.note}`)
        } else {
          lines.push(JSON.stringify(d, null, 2))
        }
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}