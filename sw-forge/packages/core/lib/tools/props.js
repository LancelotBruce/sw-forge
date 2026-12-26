/**
 * 自定义属性读写：sw_doc_get_props / sw_doc_set_props。
 *
 * 拆两个工具的理由：读是探测（幂等、可反复调、要能穿透工程图读模型），
 * 写是变更（要逐条回执、要区分"被拒"和"已存在"）。塞一个工具里
 * 参数会膨胀到模型记不住默认值。
 *
 * 口径来自 2026-12-13 实机探针（work\probe_props_api*.py）：
 *   - Add3 返回 0 成功 / 1 值型被拒 / 2 已存在且 overwrite=false，全程不抛异常
 *   - SW 公式必须带双引号才会求值，裸 `SW-Mass@x.SLDPRT` 读出来还是它自己
 *   - 零件模板自带 24 个 GB 标题栏预置键，大半是空格子，默认滤掉
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const DOC = {
  type: 'string',
  description: '目标文档的标题或路径。省略时用当前活动文档。',
}

const CONFIG = {
  type: 'string',
  description: '配置名。省略或空串 = 全局（自定义）属性；给配置名读写的只有该配置特有的属性，互不覆盖。',
}

export function makePropsTools({ call }) {
  return [
    defineTool({
      name: 'sw_doc_get_props',
      description:
        '读文档自定义属性（批量）。可只取指定字段、可穿透工程图读视图参考模型的属性、可看 SW 公式的实时求值结果。',
      parameters: {
        type: 'object',
        properties: {
          doc: DOC,
          names: {
            type: 'array',
            items: { type: 'string' },
            description: '只取这些字段名（如 ["名称","代号","材料"]）。省略 = 全部。',
          },
          model: {
            type: 'string',
            enum: ['self', 'drawing'],
            description:
              'self 读目标文档自身；drawing 读工程图视图的参考模型（活动文档停在图纸上即可，不用切零件窗口）。默认 self。',
          },
          config: CONFIG,
          resolved: {
            type: 'boolean',
            description: '是否对每条再取一次求值结果（resolvedValue）。默认 true——SW-Mass/SW-Material 这类链接不取就只是字符串。',
          },
          includeEmpty: {
            type: 'boolean',
            description: '是否连空值一起返回。默认 false：零件模板自带 24 个空的 GB 标题栏预置键，滤掉才看得清。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('get_props', args, exec)
          const props = d.props ?? []
          if (props.length === 0) {
            return { text: `没有匹配的属性（该文档共 ${d.totalAll ?? 0} 条${d.config ? `，配置 ${d.config}` : ''}）。` }
          }
          const where = d.via === 'drawing'
            ? `工程图 ${d.doc} 的视图 ${d.view} → 模型 ${d.path || '?'}`
            : `${d.doc}${d.config ? `（配置 ${d.config}）` : '（全局）'}`
          const lines = [`${where}：${props.length} 条属性（全文档 ${d.totalAll ?? '?'} 条）`]
          for (const p of props) {
            if (p.missing) {
              lines.push(`  ${p.name} — 不存在`)
              continue
            }
            const tag = p.isLink ? '（链接）' : ''
            const shown = p.isLink ? `${p.value} → ${p.resolvedValue}` : p.value
            lines.push(`  ${p.name} = ${shown}${tag}`)
          }
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_doc_set_props',
      description:
        '写或删文档自定义属性（批量，逐条回执）。字符串默认按文本写；整数/小数/布尔自动选类型；以 SW- 开头的公式会自动补双引号。',
      parameters: {
        type: 'object',
        properties: {
          doc: DOC,
          props: {
            type: 'object',
            description:
              '要写的属性，{字段: 值}。字符串→文本；整数→数字；小数→双精度；布尔→是/否；"SW-Mass@x.SLDPRT" 这类公式自动补引号。',
            additionalProperties: true,
          },
          propsTyped: {
            type: 'array',
            description: '强类型入口，逐项 {name, value, type}。type 可写 text / number / double / date / yesno 或 30 / 3 / 5 / 64 / 11。',
            items: {
              type: 'object',
              properties: {
                name: { type: 'string' },
                value: { description: '属性值，按 type 解释。' },
                type: { description: 'text / number / double / date / yesno，或 30 / 3 / 5 / 64 / 11。' },
              },
              required: ['name', 'value'],
              additionalProperties: false,
            },
          },
          delete: {
            type: 'array',
            items: { type: 'string' },
            description: '要删的字段名。',
          },
          config: CONFIG,
          overwrite: {
            type: 'boolean',
            description: '同名属性是否覆盖。默认 true（走 Add3 的 ReplaceValue=1）；false 时已存在的键会回 code=2 且原值不动。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('set_props', args, exec)
          const rows = d.results ?? []
          const s = d.summary ?? {}
          const scope = d.config ? `配置 ${d.config}` : '全局'
          const lines = [
            `${d.doc}（${scope}）：${s.total ?? rows.length} 条操作，成功 ${s.done ?? '?'} / 失败 ${s.failed ?? '?'}`,
          ]
          for (const r of rows) {
            const what = r.action === 'delete' ? '删除' : '写入'
            const flag = r.ok ? '✓' : '✗'
            lines.push(`  ${flag} ${what} ${r.name}${r.ok ? '' : ` — ${r.error ?? `code=${r.code}`}`}`)
            if (r.note) lines.push(`     ${r.note}`)
          }
          if (!d.ok) lines.push('有失败项，逐条原因见上（Add3 静默失败不抛异常，务必看 code）。')
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_doc_units',
      description:
        '读取或修改文档单位（线性 + 角度），可调小数位与分数显示；只传 doc 或不传参数为只读查询。修改后置脏，需 sw_forge_save 落盘持久化。',
      parameters: {
        type: 'object',
        properties: {
          doc: DOC,
          linear: {
            type: 'string',
            description: '线性单位：mm/cm/m/in/ft/ft-in/angstrom/nm/micron/mil/uin（也接受全称、um、in_micro）。',
          },
          angular: {
            type: 'string',
            enum: ['deg', 'deg_min', 'deg_min_sec', 'rad'],
            description: '角度单位：deg / deg_min / deg_min_sec / rad。',
          },
          decimals: {
            type: 'integer',
            minimum: 0,
            maximum: 8,
            description: '线性单位显示小数位（0–8）。',
          },
          angularDecimals: {
            type: 'integer',
            minimum: 0,
            maximum: 8,
            description: '角度单位显示小数位（0–8）。',
          },
          linearFormat: {
            type: 'string',
            enum: ['decimal', 'fraction'],
            description: '线性显示格式：decimal 小数或 fraction 分数。',
          },
          fractionDenominator: {
            type: 'integer',
            minimum: 1,
            maximum: 256,
            description: '分数显示的分母（1–256，常用 8/16/32/64）。',
          },
          roundToFraction: {
            type: 'boolean',
            description: '是否把尺寸舍入到最接近的分数。',
          },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 30_000,
      async execute(args, exec) {
        try {
          const d = await call('units', args, exec)
          const u = d.after ?? d.units ?? {}
          const lines = [`${d.doc}：单位 ${u.summary ?? '?'}`]
          const linFmt = u.linearFormat === 'fraction'
            ? `，分数分母 ${u.fractionDenominator}${u.roundToFraction ? '，舍入到分数' : ''}`
            : ''
          lines.push(`线性：${u.linearUnit}（${u.linearFormat}，${u.linearDecimals} 位小数${linFmt}）`)
          lines.push(`角度：${u.angularUnit}（${u.angularFormat}，${u.angularDecimals} 位小数）`)
          if (d.configuration) lines.push(`配置：${d.configuration}`)
          if (d.readOnly) {
            lines.push('（只读；传入 linear / angular / decimals 等字段即可修改）')
          } else if (d.changed) {
            const b = d.before ?? {}
            lines.push(`已修改：${b.summary ?? '?'} → ${u.summary ?? '?'}；已置脏，调用 sw_forge_save 保存后持久化。`)
          } else {
            lines.push('无变化（请求值与当前单位一致）。')
          }
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}
