/**
 * 截图与参考几何显示。
 *
 * 两个原来只活在 op 层的入口，补成工具：
 *   capture      单视角宽幅截图（长件、工程图用；view 是 2×2 看板，这个是单张）
 *   ref_geometry 参考几何显示开关（基准面/草图/原点/轴/曲线），截图前后自己恢复
 *
 * capture 会把基准面/草图/原点/轴临时藏掉再拍，结束后还原——所以别在
 * 等待截图的中途手动改显示设置，否则还原值会被你改的值顶掉。
 */

import { readFile } from 'node:fs/promises'
import { basename } from 'node:path'
import { defineTool } from '../registry.js'
import { textOnly, withImage, failure } from './common.js'

const REF_KEYS = ['planes', 'sketches', 'origins', 'axes', 'curves', 'temp_axes']

export function makeCaptureTools({ call, ctx, getAttachments }) {
  return [
    defineTool({
      name: 'sw_forge_capture',
      description:
        '单视角截图到 PNG。可控制 SW 渲染尺寸、画布尺寸、退档留边、按轮廓裁剪，' +
        '并临时隐藏参考几何（基准面/草图/原点/轴），拍完自动还原。' +
        'scope=window 可抓 SolidWorks 主窗整窗，scope=statusbar 抓底部状态栏（验收“完全定义”）。',
      parameters: {
        type: 'object',
        properties: {
          scope: {
            type: 'string',
            enum: ['viewport', 'window', 'statusbar'],
            description:
              'viewport（默认）渲染视图抓拍；window 抓整个 SolidWorks 主窗；' +
              'statusbar 只抓窗口底部状态栏（需先在草图编辑态）。',
          },
          status_height: {
            type: 'number',
            description: 'scope=statusbar 时底部裁剪高度（像素），默认 140。',
          },
          settle_ms: {
            type: 'number',
            description: 'scope=window/statusbar 置前后的等待毫秒，默认 300。',
          },
          view: {
            type: 'string',
            description: '视角：iso/front/back/left/right/top/bottom/trimetric/dimetric，默认 front。',
          },
          path: { type: 'string', description: '输出 PNG 全路径。' },
          width: { type: 'number', description: 'SW 渲染像素宽，默认 2400。' },
          height: { type: 'number', description: 'SW 渲染像素高，默认 1000。' },
          out_width: { type: 'number', description: '最终画布宽，默认跟 width 一致。' },
          out_height: { type: 'number', description: '最终画布高，默认跟 height 一致。' },
          zoom_out: { type: 'number', description: 'ZoomToFit 后固定再退几档留边，默认 2。' },
          margin_rounds: { type: 'number', description: '贴边时自动补退的上限，默认 4。' },
          crop: { type: 'boolean', description: '按轮廓裁剪并等比居中，默认 true。' },
          hide_refs: { type: 'boolean', description: '临时隐藏参考几何，默认 true。' },
          ref_kinds: {
            type: 'string',
            description: '要隐藏的类别，逗号分隔，默认 planes,sketches,origins,axes。',
          },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        required: ['path'],
        additionalProperties: false,
      },
      output: withImage,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('capture', args, exec)
          const scope = d.scope ?? args.scope ?? 'viewport'
          const label = scope === 'viewport' ? (d.view ?? args.view ?? 'front') : scope
          const lines = [
            `截图 ${label}：${d.path}（${d.width}×${d.height}，${fmtBytes(d.bytes)}）`,
          ]
          if (d.window) {
            lines.push(
              `窗口：${d.window.title}${d.window.titleMatched ? '' : '（标题未匹配目标文档）'}`,
            )
          }
          if (d.zoomRounds !== undefined) lines.push(`留边：退档 ${d.zoomRounds} 次`)
          if (d.clipped) lines.push('注意：退到上限仍贴边（clipped=true），放宽 width/height 或加 zoom_out')
          if (Array.isArray(d.box)) lines.push(`主体框 ${d.box.join(' / ')}`)
          if (Array.isArray(d.notes) && d.notes.length) lines.push(`附注：${d.notes.join('；')}`)

          const att = resolveAttachments(getAttachments, ctx)
          if (!att?.saveImage) return { text: lines.join('\n') }
          try {
            const bytes = await readFile(d.path)
            const lower = String(d.path).toLowerCase()
            const mediaType = lower.endsWith('.jpg') || lower.endsWith('.jpeg') ? 'image/jpeg' : 'image/png'
            const ref = await att.saveImage({ data: bytes, mediaType, name: basename(d.path) })
            return {
              text: lines.join('\n'),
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
            return { text: `${lines.join('\n')}\n（图已落盘，但没能送进对话：${error.message}）` }
          }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_forge_ref_geometry',
      description:
        '查或改参考几何的显示开关（基准面/草图/原点/轴/曲线/临时轴）。' +
        '截图被异常中断后显示没还原时，用 action=show 一次性恢复。',
      parameters: {
        type: 'object',
        properties: {
          action: {
            type: 'string',
            description: 'status（默认，只读）/ hide / show / set（set 时用下面的布尔键显式给值）。',
          },
          kinds: {
            type: 'array',
            items: { type: 'string' },
            description: `要处理的类别，默认全部：${REF_KEYS.join(' / ')}。`,
          },
          planes: { type: 'boolean', description: 'action=set 时：基准面是否显示。' },
          sketches: { type: 'boolean', description: 'action=set 时：草图是否显示。' },
          origins: { type: 'boolean', description: 'action=set 时：原点是否显示。' },
          axes: { type: 'boolean', description: 'action=set 时：基准轴是否显示。' },
          curves: { type: 'boolean', description: 'action=set 时：曲线是否显示。' },
          temp_axes: { type: 'boolean', description: 'action=set 时：临时轴是否显示。' },
          doc: { type: 'string', description: '目标文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 60_000,
      async execute(args, exec) {
        try {
          const d = await call('ref_geometry', args, exec)
          const toggles = d.toggles ?? {}
          if (d.action === 'status') {
            const shown = Object.entries(toggles).filter(([, v]) => v === true).map(([k]) => k)
            const hidden = Object.entries(toggles).filter(([, v]) => v !== true).map(([k]) => k)
            return {
              text: `参考几何：显示 ${shown.length ? shown.join('/') : '（无）'}；隐藏 ${
                hidden.length ? hidden.join('/') : '（无）'
              }`,
            }
          }
          const changed = Object.entries(d.changed ?? {})
          return {
            text:
              `参考几何已 ${d.action}：` +
              (changed.length
                ? changed
                    .map(([k, v]) => `${k} ${v?.before}→${v?.after}`)
                    .join('，')
                : '没有可改的类别（kinds 全不认识）'),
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
    // 注入未发生，继续往下探
  }
  try {
    return ctx?.attachments ?? null
  } catch {
    return null
  }
}

function fmtBytes(n) {
  const v = Number(n) || 0
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / 1024 / 1024).toFixed(1)} MB`
}
