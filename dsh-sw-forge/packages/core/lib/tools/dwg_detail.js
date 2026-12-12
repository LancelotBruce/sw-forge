/**
 * 工程图局部放大视图：sw_dwg_detail_view。
 *
 * 口径来自 2026-12-13 联合探针（work\probe_dwg_detail.py / probe_dwg_final.py）：
 *   - CreateDetailViewAt4 是 **12 参**：X,Y,Z,Style,Scale1,Scale2,LabelIn,Showtype,
 *     FullOutline,JaggedOutline,NoOutline,ShapeIntensity。
 *   - 放大圆必须先画在父视图上并选中：ActivateView(父视图) →
 *     SketchManager.CreateCircleByRadius(0,0,0,r)（父视图模型坐标，m）→ seg.Select2。
 *   - X/Y 是新视图中心在图纸上的坐标，实测误差 ≤0.5 mm。
 *   - LabelIn 传空串 **不会**自动编号，这里自己扫已有标签挑下一个字母（跳过 I/O）。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const DOC = {
  type: 'string',
  description: '工程图文档的标题或路径。省略时用当前活动文档（必须是 .SLDDRW）。',
}

export function makeDetailTools({ call }) {
  return [
    defineTool({
      name: 'sw_dwg_detail_view',
      description:
        '在工程图父视图上画放大圆并生成局部放大视图（国标「局部放大图」）。'
        + '圆心/半径是父视图的模型坐标（mm），落点 placeMm 是图纸坐标（mm），可指定比例与标签。'
        + 'label 省略时自动取下一个没用过的字母（A、B、C…，跳过 I/O）。'
        + '返回新视图名（形如「局部视图 A (2 : 1)」）、实际比例、落点误差。',
      parameters: {
        type: 'object',
        properties: {
          doc: DOC,
          sheet: {
            type: 'string',
            description: '在哪张图纸上做。省略 = 当前图纸。',
          },
          view: {
            type: 'string',
            description: '父视图名（要放大的那个模型视图）。省略 = 当前图纸第一个模型视图。',
          },
          centerMm: {
            type: 'array',
            items: { type: 'number' },
            description: '放大圆圆心，父视图模型坐标 [x, y]（mm），默认 [0, 0]。',
          },
          radiusMm: {
            type: 'number',
            description: '放大圆半径（mm），默认 10。',
          },
          placeMm: {
            type: 'array',
            items: { type: 'number' },
            description: '新视图中心在图纸上的位置 [x, y]（mm）。省略 = 摆在父视图右侧。',
          },
          scale: {
            type: 'number',
            description: '放大比例，默认 2（即 2:1）。',
          },
          label: {
            type: 'string',
            description: '视图标签字母。省略 = 自动下一个未用字母（A、B、C…，跳过 I/O）。',
          },
          style: {
            type: 'string',
            enum: ['standard', 'broken', 'leader', 'noleader', 'connected'],
            description: '局部视图样式，默认 standard（0）。',
          },
          fullOutline: {
            type: 'boolean',
            description: '是否完整轮廓，默认 true。',
          },
          jagged: {
            type: 'boolean',
            description: '锯齿轮廓（断裂线），默认 false。',
          },
          noOutline: {
            type: 'boolean',
            description: '不要边框，默认 false。',
          },
          shapeIntensity: {
            type: 'number',
            description: '锯齿轮廓强度，默认 1。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('dwg_detail_view', args, exec)
          const v = d.view ?? {}
          const ratio = v.scaleRatio ? `${v.scaleRatio[0]}:${v.scaleRatio[1]}` : `${v.scale ?? '?'}:1`
          const pos = v.positionMm ? `(${v.positionMm[0]}, ${v.positionMm[1]})` : '?'
          const err = v.positionErrorMm
          const lines = [
            `已生成局部放大视图：${v.name ?? d.newViews?.[0] ?? '?'}`,
            `  图纸 ${d.sheet} / 父视图 ${d.parentView} / 标签 ${d.label}${d.labelAuto ? '（自动）' : ''} / 比例 ${ratio}`,
            `  放大圆 圆心 (${d.circle.centerMm[0]}, ${d.circle.centerMm[1]}) mm，半径 ${d.circle.radiusMm} mm`,
            `  落点 ${pos} mm${err ? `（偏差 ${err[0]}, ${err[1]} mm）` : ''}`,
          ]
          if (v.typeNote) lines.push(`  注意：${v.typeNote}`)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}
