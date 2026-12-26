/**
 * 国标两件（都是纯查表 / 纯文本，不碰 SolidWorks，SW 没开也能用）。
 *
 *   gb_lookup   公差带极限偏差 + 平键键槽剖面
 *   drawing_check 标注文本核查（乱码/缺字、材料与工艺矛盾、旧标准号、剖视配对与基准重名、GD&T 未声明基准、键槽不符）
 *
 * 两条纪律：查不到就回 ok=false 并说明，不猜；判不了的（文字压线、线宽、粗糙度朝向）
 * 一律不判——那些在导出的 PDF 上误报率太高。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

export function makeGbTools({ call }) {
  return [
    defineTool({
      name: 'sw_gb_lookup',
      description:
        '查国标表：公差带极限偏差（给 zone+d，如 H11 / 18）与平键键槽剖面（给 keywayD）。' +
        '纯查表，不需要打开 SolidWorks。查不到的组合会明确说范围，不猜。',
      parameters: {
        type: 'object',
        properties: {
          zone: { type: 'string', description: '公差带，如 H11 / h11 / js7 / f8 / k6。' },
          d: { type: 'number', description: '公称尺寸 mm（查公差带时必给）。' },
          keyway_d: { type: 'number', description: '轴径 mm，查 GB/T 1095-2003 平键键槽（b/h/t1/t2）。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 30_000,
      async execute(args, exec) {
        try {
          const payload = { zone: args.zone, d: args.d, keywayD: args.keyway_d }
          const d = await call('gb_lookup', payload, exec)
          if (d.ok === false) return { text: `${d.code}: ${d.message}` }

          const lines = []
          const tol = d.iso_tol
          if (tol) {
            lines.push(
              `Φ${num(tol.d_mm)} ${tol.zone}：上偏差 ${tol.upper_str}，下偏差 ${tol.lower_str}` +
                `（IT${gradeOf(tol)} = ${num(tol.it_um)} μm）`,
            )
            lines.push(
              `标准 ${tol.std}` + (tol.symmetric ? '（JS/js 对称带，上下相等）' : ''),
            )
          }
          const key = d.keyway
          if (key) {
            lines.push(
              `轴径 Φ${num(key.d_mm)} 平键：b=${num(key.b)}，h=${num(key.h)}，` +
                `t1=${num(key.t1)}（+${num(key.t1_tol)}/0），t2=${num(key.t2)}`,
            )
            lines.push(`标准 ${key.std}；毂槽宽按 JS9，槽底至对面 = d - t1 = ${num(key.d_mm - key.t1)}`)
          }
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_dwg_check',
      description:
        '按国标核查图纸：纯文本模式判标注乱码/旧标准号/螺纹孔写法/公差配合/材料与硬度矛盾/' +
        '剖切与剖视配对/基准重名/GD&T 未声明基准/键槽不符；也可传 file 对导出的 PDF/DXF/' +
        '扫描件/位图做离线整体审图（覆盖 64 类国标审图规则，不碰 SW）。',
      parameters: {
        type: 'object',
        properties: {
          file: {
            type: 'string',
            description: '离线图纸文件路径（.pdf/.dxf/.png/.jpg/.jpeg/.bmp/.tif/.tiff/.webp）；与 texts/keyway 二选一。',
          },
          tilesDir: {
            type: 'string',
            description: '可选，位图/扫描件审图切图输出目录。',
          },
          texts: {
            type: 'array',
            items: { type: 'string' },
            description: '标注文本，一条一个标注，如 "Φ18H11(+0.110/0)"、"M10-6H"。',
          },
          material: { type: 'string', description: '标题栏材料牌号，如 "45钢" / "HT200"。' },
          keyway: {
            type: 'array',
            items: { type: 'object' },
            description: '键槽标注值数组，每项 {d,b,t1,h}（mm），与 GB/T 1095-2003 对照。',
          },
          sections: {
            type: 'array',
            items: { type: 'string' },
            description: '剖切符号字母，["A","B"]（兼容 ["A—A"]）。',
          },
          sectionViews: {
            type: 'array',
            items: { type: 'string' },
            description: '剖视图标题，["A—A"]；明确传入时与 sections 双向配对检查。',
          },
          datums: {
            type: 'array',
            items: { type: 'string' },
            description: '图面基准字母，["A","B"]。与剖切/剖视字母重名会报；配合 gdtRefs 校验未声明基准。',
          },
          gdtRefs: {
            type: 'array',
            items: { type: 'string' },
            description: '形位公差框格内的基准引用，["A"] 或 ["A-B"]；与 datums 同时给时校验引用是否已声明。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('drawing_check', args, exec)
          if (d.ok === false) return { text: `${d.code}: ${d.message}` }
          const s = d.summary ?? {}
          if (d.file_type) {
            const pages = s.pages ? `${s.pages} 页` : ''
            const meta = [String(d.file_type).toUpperCase(), pages, d.sheet_format, d.page_size_mm
              ? `${d.page_size_mm.width_mm ?? d.page_size_mm[0]}×${d.page_size_mm.height_mm ?? d.page_size_mm[1]} mm`
              : ''].filter(Boolean).join(' / ')
            const head = s.passed
              ? `通过：离线审图未查出硬错${s.warnings ? `（${s.warnings} 条提醒）` : ''}${s.infos ? `（${s.infos} 条提示）` : ''}`
              : `不合格：${s.errors} 条错误、${s.warnings} 条提醒、${s.infos} 条提示`
            const lines = [`${head}（${meta}）`]
            if (d.file) lines.push(`文件：${d.file}`)
            for (const issue of (d.issues ?? []).slice(0, 15)) {
              const pos = Array.isArray(issue.bbox_mm) ? ` @[${issue.bbox_mm.map(num).join(',')}]` : ''
              lines.push(
                `- [${issue.severity}] ${issue.code}：${issue.message}${pos}` +
                  (issue.suggestion ? ` → ${issue.suggestion}` : ''),
              )
            }
            if ((d.issues?.length ?? 0) > 15) lines.push(`…共 ${d.issues.length} 条，只列前 15 条`)
            return { text: lines.join('\n') }
          }
          const head = s.passed
            ? `通过：${s.checked_texts} 条标注没查出硬错` +
              (s.warnings ? `（${s.warnings} 条提醒）` : '')
            : `不合格：${s.errors} 条错误、${s.warnings} 条提醒（${s.checked_texts} 条标注）`
          const lines = [head]
          for (const issue of (d.issues ?? []).slice(0, 12)) {
            lines.push(
              `- [${issue.severity}] ${issue.code}：${issue.message}` +
                (issue.text ? `（原文 ${issue.text}）` : '') +
                (issue.suggestion ? ` → ${issue.suggestion}` : ''),
            )
          }
          if ((d.issues?.length ?? 0) > 12) lines.push(`…共 ${d.issues.length} 条，只列前 12 条`)
          if (Array.isArray(d.rules) && d.rules.length) lines.push(`跑过的规则：${d.rules.join(', ')}`)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}

function num(n) {
  const v = Number(n)
  if (!Number.isFinite(v)) return n
  return Number.isInteger(v) ? String(v) : String(Math.round(v * 1000) / 1000)
}

/** IT 等级不在回包里，从 it_um 反推没意义——有 zone 就直接截数字。 */
function gradeOf(tol) {
  const m = String(tol.zone ?? '').match(/(\d+)$/)
  return m ? m[1] : '?'
}
