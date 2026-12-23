/**
 * 通用参考核验工具：sw_reference_check。
 *
 * 参考集不写死类型：网格（STL/3MF）自动做投影轮廓/高度场/包围盒量化；
 * 图片、工程图/PDF/DXF、CAD 原生、文档统一登记为 unverified 并写明复核方式。
 * 阈值走 policy.thresholds 软配置，默认只给量化证据不阻断。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure, round } from './common.js'

function fmtStatus(status) {
  const map = {
    pass: '通过', fail: '未通过', warn: '有未自动核验项 / 警告', info: '仅量化记录（未配置阈值）',
    unverified: '待人工/视觉复核',
  }
  return `${status}（${map[status] || status}）`
}

export function makeReferenceTools({ call }) {
  const tools = []

  tools.push(defineTool({
    name: 'sw_reference_check',
    description: '通用参考核验：把目标网格与参考集合（STL/3MF、图片、工程图/PDF/DXF、CAD 文件、文档等任意参考）逐项核对，输出量化证据、差异图与未自动核验清单。网格参考自动对比三视图轮廓 IoU、高度场差值、包围盒尺寸差；图片/图纸/文档/CAD 原生列为 unverified，不伪造自动结论。阈值全部软配置，默认只报告不阻断。纯离线，不需要打开 SolidWorks。',
    parameters: {
      type: 'object',
      properties: {
        target: {
          oneOf: [
            { type: 'string', description: '目标网格文件（STL / 3MF）绝对路径' },
            {
              type: 'object',
              properties: {
                path: { type: 'string', description: '目标网格文件绝对路径' },
                component: { type: ['string', 'integer'], description: '3MF 多组件时指定组件索引或名称片段' },
              },
              required: ['path'],
              additionalProperties: false,
            },
          ],
          description: '待核验目标（当前支持 STL / 3MF 网格；CAD 请先导出 STL）',
        },
        references: {
          type: 'array',
          description: '参考集合：路径字符串，或 {path, id?, kind?, role?, component?, views?, checks?, options?}。kind 可自动按后缀识别：mesh / image / drawing / document / cad',
          items: {
            oneOf: [
              { type: 'string' },
              {
                type: 'object',
                properties: {
                  path: { type: 'string' },
                  id: { type: 'string' },
                  kind: { type: 'string', enum: ['mesh', 'image', 'drawing', 'document', 'cad', 'unknown'] },
                  role: { type: 'string' },
                  component: { type: ['string', 'integer'] },
                  views: { type: 'array', items: { type: 'string' } },
                  checks: { type: 'array', items: { type: 'string' } },
                  options: { type: 'object' },
                },
                required: ['path'],
                additionalProperties: true,
              },
            ],
          },
        },
        views: {
          type: 'array',
          items: { type: 'string', enum: ['top', 'front', 'right'] },
          description: '网格参考对比视图，默认 top/front/right',
        },
        checks: {
          type: 'array',
          items: { type: 'string', enum: ['silhouette', 'height', 'bbox'] },
          description: '网格参考要计算的项，默认全算',
        },
        stepMm: { type: 'number', description: '投影栅格步长 mm，默认自动（最长边约 360 像素）' },
        options: { type: 'object', description: '通用选项：stepMm / align / heightView / heightTolMm / maxComponents' },
        policy: {
          type: 'object',
          description: '软策略：{thresholds:{iouMin?, heightP95MaxMm?, bboxDeltaMaxMm?}, blocking?:false, strict?:false}。不填 thresholds 时只输出量化证据，不做 pass/fail 判定。',
        },
        outDir: { type: 'string', description: '报告与差异图输出目录；默认 $SW_FORGE_WORK/ref_check/<时间戳>' },
        writeReport: { type: 'boolean', description: '是否写 JSON 报告与差异图，默认 true' },
      },
      required: ['target', 'references'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 240_000,
    async execute(args, exec) {
      try {
        const d = await call('reference_check', args, exec)
        const r = d.report
        const t = r.target
        const lines = [
          `参考核验：${t.path}（${t.format} / ${t.component.name}，${t.component.index}）`,
          `总体状态: ${fmtStatus(r.overallStatus)}${r.blocking ? '；policy.blocking=on' : '（软报告，不阻断）'}`,
          `参考项: ${r.references.length} 个，未自动核验 ${r.unverified.length} 项`,
        ]
        for (const ref of r.references) {
          lines.push(`\n[${ref.id}] ${ref.kind} / ${ref.method} / ${fmtStatus(ref.status)}`)
          lines.push(`  ${ref.path}`)
          if (ref.kind === 'mesh' && ref.bestComponent) {
            lines.push(`  最佳参考组件: [${ref.bestComponent.index}] ${ref.bestComponent.name}（综合分 ${round(ref.bestComponent.score, 4)}）`)
            if (ref.components && ref.components.length > 1) {
              for (const c of ref.components) {
                const iou = Object.entries(c.silhouetteIoU || {}).map(([v, x]) => `${v}=${round(x, 3)}`).join(' ')
                lines.push(`    候选 [${c.index}] ${c.name}: ${round(c.score, 3)} ${iou}`)
              }
            }
          }
          for (const c of ref.checks || []) {
            let val = c.value
            if (typeof val === 'number') val = round(val, 4)
            lines.push(`  - ${c.id}: ${c.metric}=${val}` + (c.threshold !== null && c.threshold !== undefined ? `（阈值 ${c.threshold}）` : '') + ` → ${c.status}`)
          }
          for (const u of ref.unverified || []) {
            lines.push(`  - 未自动核验 [${u.method}]: ${u.reason}`)
          }
          if (ref.artifacts && ref.artifacts.length) lines.push(`  证据图: ${ref.artifacts.join(' ; ')}`)
        }
        if (d.reportPath) lines.push(`\n报告: ${d.reportPath}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  return tools
}