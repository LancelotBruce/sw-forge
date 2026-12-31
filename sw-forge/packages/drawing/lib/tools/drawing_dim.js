/**
 * 工程图尺寸与标注工具：拾取实体、建一条尺寸、管一张尺寸清单、写/读公差与配合，
 * 以及表面粗糙度符号（sw_dwg_roughness）、基准标签（sw_dwg_datum）与形位公差框（sw_dwg_gtol）。
 *
 * 顺序是死的：先 pick 拿到 {"type":"EDGE","index":N}，再喂给 dimension 的 a/b，
 * 最后用 dimensions 看清单/挪位置，或喂给 tolerance 的 name 写公差。
 * 跳过 pick 直接猜 index，选中态会静默失败。
 *
 * 建尺寸前桥会把「创建时弹数值框」关掉（swInputDimValOnCreate=10），
 * 不关的话调用会挂在模态框上——这个闸门在 Python 侧，别在 JS 再关一遍。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const PICK_TYPES = ['EDGE', 'VERTEX', 'FACE', 'SKETCHSEG']
const DIM_KINDS = ['auto', 'horizontal', 'vertical', 'diameter', 'radius']

export function makeDrawingDimTools({ call }) {
  return [
    defineTool({
      name: 'sw_dwg_pick',
      description:
        '拾取工程图视图里的可标注实体（边/顶点/面/草图段），解析出图纸坐标、长度、方向，' +
        '给 nearMm 时按距离排序。拾到的 {"type","index"} 直接喂 sw_dwg_dimension；' +
        '同径整圆/多孔（整圆无端点）用 {"pointMm":[圆心x,圆心y],"radiusMm":半径} 选中，圆心/半径取回包 centerMm/radiusMm。',
      parameters: {
        type: 'object',
        properties: {
          view: { type: 'string', description: '视图名。省略 = 图纸里第一个模型视图。' },
          types: {
            type: 'array',
            items: { type: 'string' },
            description: `要拾的类型，默认 ["EDGE"]。可选 ${PICK_TYPES.join(' / ')}。`,
          },
          resolve: {
            type: 'string',
            description: 'none / lazy（默认，只解前 resolveLimit 条）/ all。',
          },
          resolveLimit: { type: 'number', description: 'lazy 模式的解析上限，默认 48。' },
          nearMm: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
            description: '图纸 [x,y] mm，按"点到线段距离"就近排序（会自动升级成 resolve=all）。',
          },
          tolMm: { type: 'number', description: 'nearMm 的命中容差，默认 2.0 mm。' },
          direction: { type: 'string', description: 'any（默认）/ h 水平 / v 竖直，按图纸方向过滤。' },
          minLengthMm: { type: 'number', description: '按图纸长度过滤：最短。' },
          maxLengthMm: { type: 'number', description: '按图纸长度过滤：最长。' },
          doc: { type: 'string', description: '工程图文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('drawing_pick', args, exec)
          if (d.ok === false) return { text: `${d.code ?? 'NO_VIEW'}: ${d.message ?? '拾取失败'}` }
          const types = Object.entries(d.types ?? {}).map(([k, n]) => `${k} ${n}`)
          const lines = [
            `视图「${d.view}」：${d.count} 条可标注实体（${types.join(' / ')}），已解析 ${d.resolved}`,
          ]
          if (d.resolveUpgraded) lines.push('（筛选用到了坐标，已自动升级成 resolve=all）')
          if (d.insideOutline) lines.push(`在视图轮廓内：${d.insideOutline}`)

          const ents = (d.entities ?? []).slice(0, 12)
          for (const e of ents) {
            const bits = [`${e.type}#${e.index}`]
            if (e.lengthMm !== undefined) bits.push(`长 ${round(e.lengthMm)}`)
            if (e.dir) bits.push(`向 ${e.dir}`)
            if (e.radiusMm !== undefined) bits.push(`R${round(e.radiusMm)}`)
            if (Array.isArray(e.centerMm) && e.centerMm.length >= 2) {
              bits.push(`圆心 ${round(e.centerMm[0])},${round(e.centerMm[1])}`)
            }
            if (e.nearDistMm !== undefined) bits.push(`距 ${round(e.nearDistMm)}`)
            lines.push(`- ${bits.join('，')}`)
          }
          if ((d.entities?.length ?? 0) > ents.length) {
            lines.push(`…共 ${d.entities.length} 条，只列前 ${ents.length} 条`)
          }
          lines.push('下一步：把 {"type":"EDGE","index":N} 喂给 sw_dwg_dimension 的 a（或 b）；' +
            '同径整圆/多孔用 {"pointMm":[圆心x,圆心y],"radiusMm":R} 精确选中（radiusMm 容差 0.15 mm）')
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_dwg_dimension',
      description:
        '在工程图视图上建真驱动尺寸：单条传 a（+b），或传 items[] 批量建（整批复用视图/几何缓存与尺寸快照，' +
        '只切换一次输入弹窗开关，明显快于逐条调用）。给 expectMm 会回读自检，超差自动删掉刚建这条，' +
        '图面不留污染。两条实体必须同源（都是视图边线或都是草图段）。',
      parameters: {
        type: 'object',
        properties: {
          items: {
            type: 'array',
            description: '批量模式：每项 {view?,a,b?,kind?,textMm?,offsetMm?,expectMm?,tolMm?,prefix?,suffix?,text?,fontName?}；顶层 view/kind/tolMm/fontName 作为默认值。',
            items: {
              type: 'object',
              properties: {
                view: { type: 'string', description: '目标模型视图名。' },
                a: { type: 'object', description: '第一条实体：{"type":"EDGE","index":N}、{"pointMm":[x,y],"radiusMm":R}，或显式 {"circle":{"centerMm":[x,y],"radiusMm":R}} / {"edge":{"index":N}} / {"edge":{"pointMm":[x,y]}}。' },
                b: { type: 'object', description: '第二条实体（diameter/radius 不需要）。' },
                kind: { type: 'string', description: 'auto / horizontal / vertical / diameter / radius。' },
                textMm: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 2 },
                offsetMm: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 2 },
                expectMm: { type: 'number' },
                tolMm: { type: 'number' },
                prefix: { type: 'string' },
                suffix: { type: 'string' },
                text: { type: 'string' },
                fontName: { type: 'string' },
              },
              required: ['a'],
              additionalProperties: false,
            },
          },
          stopOnError: { type: 'boolean', description: '批量模式遇错即停，默认 false（继续并汇总失败项）。' },
          view: { type: 'string', description: '目标模型视图名。省略 = 第一个模型视图。' },
          a: {
            type: 'object',
            description: '第一条实体：{"type":"EDGE","index":N} 或 {"pointMm":[x,y]}（图纸 mm）；同径整圆/多孔加 radiusMm:R 过滤（容差 0.15 mm），也可用显式 circle/edge 选择器。',
          },
          b: {
            type: 'object',
            description: '第二条实体（diameter/radius 不需要）。',
          },
          kind: {
            type: 'string',
            description: `auto（默认）/ ${DIM_KINDS.slice(1).join(' / ')}。`,
          },
          textMm: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
            description: '文字落点 [x,y] 图纸 mm。省略取所选几何中点。',
          },
          offsetMm: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
            description: '在默认落点上再叠的偏移 [dx,dy]。',
          },
          expectMm: { type: 'number', description: '期望值 mm。给了就自检，超差回滚。' },
          tolMm: { type: 'number', description: '期望容差，默认 0.05 mm。' },
          prefix: { type: 'string', description: '可选前缀（与 text 互斥）；自动归一 MOD token/TRUE R/ØM。' },
          suffix: { type: 'string', description: '可选后缀（与 text 互斥）；计数×+螺纹规格会改整条覆盖。' },
          text: {
            type: 'string',
            description: '可选整条文字覆写（与 prefix/suffix 互斥）；字面 Ø/Φ/⌀ 与 ° 自动转为中文“直径/度”，避免 SW 原生 PDF 导出失败。',
          },
          doc: { type: 'string', description: '工程图文档。省略时用当前活动文档。' },
        },
        required: [],
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 300_000,
      async execute(args, exec) {
        try {
          const d = await call('drawing_dimension', args, exec)
          if (d.batch) {
            const lines = [
              `批量建尺寸：成功 ${d.createdCount}/${d.count}，失败 ${d.failedCount}` +
              `（总 ${d.timings?.totalMs ?? '?'} ms：快照 ${d.timings?.snapshotMs ?? '?'} / 建尺寸 ${d.timings?.itemsMs ?? '?'} / 回读 ${d.timings?.readbackMs ?? '?'}）`,
            ]
            const created = d.created ?? []
            if (created.length) {
              lines.push('成功：' + created.map((x) => `${x.name}=${round(x.valueMm)}`).join('，'))
            }
            for (const f of (d.failed ?? []).slice(0, 8)) {
              lines.push(`- 第${f.index + 1}项 ${f.code}: ${f.message}${f.rolledBack ? '（已回滚）' : ''}`)
              if (Array.isArray(f.candidates) && f.candidates.length) {
                lines.push('  最近候选：' + f.candidates.slice(0, 3).map((c) => {
                  const r = c.radiusMm != null ? ` r=${round(c.radiusMm)}` : ''
                  const ctr = Array.isArray(c.centerMm) ? ` 圆心(${c.centerMm[0]},${c.centerMm[1]})` : ''
                  return `index=${c.entityIndex} dist=${round(c.distMm)}mm${r}${ctr}`
                }).join('；'))
                lines.push('  可改用 {"circle":{"centerMm":[x,y],"radiusMm":R}} 或 {"edge":{"index":N}} 精确选择')
              }
              if (f.valueMm != null && f.expectMm != null) {
                lines.push(`  实测 ${round(f.valueMm)} mm，期望 ${round(f.expectMm)} mm，差 ${round(f.deltaMm)} mm`)
              }
            }
            if ((d.failed ?? []).length > 8) lines.push(`…共 ${d.failed.length} 项失败，只列前 8 项`)
            if (d.stoppedEarly) lines.push('因 stopOnError 提前停止')
            return { text: lines.join('\n') }
          }
          if (d.ok === false) {
            return {
              text:
                `${d.code ?? 'DIM_FAILED'}: ${d.message ?? '尺寸没建成'}` +
                (d.rolledBack ? '（已删掉这条，图面干净）' : ''),
            }
          }
          const bits = [`尺寸 ${d.name} = ${round(d.valueMm)} mm`]
          bits.push(`(${d.kind}${d.view ? `，视图 ${d.view}` : ''})`)
          if (d.expectMm !== null && d.expectMm !== undefined) {
            bits.push(`期望 ${round(d.expectMm)}，Δ${round(d.deltaMm)}`)
          }
          return { text: bits.join(' ') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_dwg_dimensions',
      description:
        '工程图尺寸清单：list 列全部尺寸（含图纸视图上的草图尺寸）/ delete 删 / move 挪单条文字落点 / ' +
        'arrange 自动避让摆位（纯规则算标注文字框重叠、越界、压标题栏，按最小位移挪开；' +
        'dryRun 可先看方案）。',
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', description: 'list（默认）/ delete / move / arrange。' },
          view: { type: 'string', description: '只处理这个视图里的尺寸。省略 = 全图。' },
          name: { type: 'string', description: 'delete/move 的目标尺寸全名（FullName，如 "D1@图纸1"）。' },
          names: {
            type: 'array',
            items: { type: 'string' },
            description: '批量目标尺寸全名，与 name 合并使用。',
          },
          positionMm: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
            description: 'move 的新文字落点 [x,y] 图纸 mm。',
          },
          includeSheet: { type: 'boolean', description: '是否算上图纸视图（草图尺寸），默认 true。' },
          withPosition: { type: 'boolean', description: 'list 时是否回读文字落点，默认 true。' },
          dryRun: { type: 'boolean', description: 'arrange 时只返回摆位方案，不改图纸，默认 false。' },
          fontHeightMm: { type: 'number', description: 'arrange 估算文字框用字高（mm），默认 3.5。' },
          spacingMm: { type: 'number', description: 'arrange 标注间最小留白（mm），默认 1.5。' },
          marginMm: { type: 'number', description: 'arrange 纸边留白（mm），默认 5。' },
          avoidTitleBlock: { type: 'boolean', description: 'arrange 时避开右下标题栏预留区，默认 true。' },
          doc: { type: 'string', description: '工程图文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('drawing_dimensions', args, exec)
          if (d.ok === false) return { text: `${d.code ?? 'DIM_LIST_FAILED'}: ${d.message ?? '失败'}` }
          const action = d.action ?? args.action ?? 'list'

          if (action === 'list') {
            const dims = d.dims ?? []
            if (!dims.length) return { text: '这张工程图上没有尺寸' }
            const lines = [`共 ${dims.length} 条尺寸`]
            for (const dim of dims.slice(0, 20)) {
              const bits = [`${dim.view} ${dim.dimType ?? ''}`.trim(), `= ${round(dim.valueMm)} mm`]
              if (Array.isArray(dim.textMm)) bits.push(`文字 ${dim.textMm.map((v) => Math.round(v)).join(',')}`)
              lines.push(`- ${bits.join('，')}`)
            }
            if (dims.length > 20) lines.push(`…共 ${dims.length} 条，只列前 20 条`)
            return { text: lines.join('\n') }
          }
          if (action === 'delete') {
            const deleted = d.deleted ?? []
            const missing = d.missing ?? []
            const lines = [`已删 ${deleted.length} 条${deleted.length ? `：${deleted.join(', ')}` : ''}`]
            if (missing.length) lines.push(`没找到：${missing.join(', ')}`)
            if (Array.isArray(d.stillPresent) && d.stillPresent.length) {
              lines.push(`删了但还在（可能被视图引用）：${d.stillPresent.join(', ')}`)
            }
            if (d.before !== undefined) lines.push(`尺寸数 ${d.before} → ${d.after}`)
            return { text: lines.join('\n') }
          }
          if (action === 'arrange') {
            const s = d.summary ?? {}
            const lines = [
              `${d.dryRun ? '摆位方案（未改图）' : '自动摆位完成'}：` +
              `标注 ${s.count ?? 0} 条，重叠 ${s.conflictCountBefore ?? 0} → ${s.conflictCountAfter ?? 0}，` +
              `移动 ${(d.moved ?? []).length} 条，未解决 ${(d.unresolved ?? []).length} 条`,
            ]
            const byName = new Map((d.placements ?? []).map((p) => [p.name, p]))
            for (const nm of (d.moved ?? [])) {
              const p = byName.get(nm)
              if (p) {
                lines.push(`- ${nm}：${p.beforeMm.map((v) => Math.round(v)).join(',')} → ` +
                  `${p.afterMm.map((v) => Math.round(v)).join(',')}（移 ${round(p.displacementMm)} mm）`)
              }
            }
            if ((d.unresolved ?? []).length) {
              lines.push(`未解决（保留原位）：${d.unresolved.join(', ')}`)
            }
            for (const f of (d.failed ?? [])) {
              lines.push(`失败：${f.name}（${f.reason}）`)
            }
            return { text: lines.join('\n') }
          }
          const moved = d.moved ?? []
          const lines = [`已挪 ${moved.length} 条${moved.length ? `：${moved.join(', ')}` : ''}`]
          const after = d.beforeAfter ?? {}
          for (const [name, rec] of Object.entries(after)) {
            if (Array.isArray(rec?.afterMm)) {
              lines.push(`- ${name} → ${rec.afterMm.map((v) => Math.round(v)).join(',')}`)
            }
          }
          if ((d.missing ?? []).length) lines.push(`没找到：${d.missing.join(', ')}`)
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_dwg_tolerance',
      description:
        '给工程图上已有的真实尺寸写/读尺寸公差或配合代号（Ø30H7/g6、Ø20±0.05）。' +
        '先用 sw_dwg_dimensions action=list 拿 FullName；支持对称/上下偏差/极限/配合代号，' +
        '单孔可直接传 fitOnly="H8"（或只给 hole="H8" 不给 shaft），按 GB/T 1800.2 查表写等效双边偏差；' +
        '写后强制回读校验，配合代号可附 GB/T 1800.2 极限偏差。',
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', description: 'set（默认）/ get / clear。' },
          name: { type: 'string', description: '目标尺寸 FullName（如 "D1@工程图视图1"）。' },
          kind: {
            type: 'string',
            description: 'set 时的公差类型：symmetric（±value）/ bilateral / limit / fit / basic / clear。',
          },
          value: { type: 'number', description: 'symmetric 的 ± 值（mm），如 0.05。' },
          upper: { type: 'number', description: 'bilateral/limit 的上偏差（mm，带符号），如 +0.05。' },
          lower: { type: 'number', description: 'bilateral/limit 的下偏差（mm，带符号），如 -0.05。' },
          hole: { type: 'string', description: 'fit 的孔公差带，如 H7；只给 hole 不给 shaft 时按单孔等效（如 H8）。' },
          shaft: { type: 'string', description: 'fit 的轴公差带，如 g6。' },
          fit: { type: 'string', description: '也可合并写 fit="H7/g6"（替代 hole/shaft）；写单代号如 "H8" 走单孔等效。' },
          fitOnly: {
            type: 'string',
            description: '单孔公差带（如 "H8"）；按 GB/T 1800.2 查表转等效双边上下偏差写入，回包 equivalent/gb 说明等效关系。',
          },
          fitMode: {
            type: 'string',
            description:
              'fit 显示方式：withTol（默认，swTolType=8 Fit with tolerance）/ ' +
              'symbolOnly（swTolType=7 Fit，仅配合代号）。',
          },
          nominalMm: {
            type: 'number',
            description: 'fit 查 GB/T 1800.2 表用的名义尺寸；省略取该尺寸当前值。',
          },
          doc: { type: 'string', description: '工程图文档。省略时用当前活动文档。' },
        },
        required: ['name'],
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('drawing_tolerance', args, exec)
          if (d.ok === false) return { text: `${d.code ?? 'TOL_FAILED'}: ${d.message ?? '失败'}` }
          const t = d.tolerance ?? d.after ?? {}
          const lines = []
          if (d.action === 'get') {
            lines.push(`尺寸 ${d.name}：${describeTol(t)}`)
          } else if (d.action === 'clear') {
            lines.push(`已清除尺寸 ${d.name} 的公差（当前：${describeTol(t)}）`)
          } else {
            lines.push(`已写入尺寸 ${d.name} 公差：${describeTol(t)}`)
            lines.push('回读校验：' + (d.readbackVerified === false ? '未完整核验（见下）' : '通过'))
          }
          if (d.dimValueMm !== null && d.dimValueMm !== undefined) {
            lines.push(`公称值 ${round(d.dimValueMm)} mm`)
          }
          if (d.equivalent?.requestedFit) {
            lines.push(
              `等效写法：单孔 ${d.equivalent.requestedFit} 无原生单代号，按 GB 查表写双边偏差` +
              `（上 ${signed(d.equivalent.upperMm)} / 下 ${signed(d.equivalent.lowerMm)} mm）`,
            )
          }
          if (t.readbackWarning) lines.push(`注意：${t.readbackWarning}`)
          if (d.gb) lines.push(formatGb(d.gb))
          return { text: lines.join('\n') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
    defineTool({
      name: 'sw_dwg_roughness',
      description:
        '创建/读取/删除工程图表面粗糙度符号（SolidWorks 原生 ISFSymbol，不是盖文字）。' +
        '给 target 时挂到视图边并带引线，不给 target 时建独立符号（必须给 positionMm）。' +
        '写后强制回读文本/符号类型/挂接状态/位置，不一致自动回滚。',
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', description: 'add（默认）/ list / delete。' },
          ra: {
            type: ['number', 'string'],
            description: '粗糙度值（μm），如 3.2 会写成 "Ra 3.2"；也可直接写 "Ra 1.6"。',
          },
          text: { type: 'string', description: '直接指定粗糙度文本（如 "Ra 3.2"），优先于 ra。' },
          symbolType: {
            type: 'string',
            description: 'basic / machining（默认）/ no_machining。',
          },
          target: {
            type: 'object',
            description: '要挂接的视图实体 {"type":"EDGE","index":N}（先用 sw_dwg_pick）。',
          },
          view: { type: 'string', description: '目标视图名；省略 = 第一个模型视图/列表不过滤。' },
          positionMm: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
            description: '符号标注位置 [x,y] 图纸 mm；挂接时省略默认在边中点右上 12mm。',
          },
          offsetMm: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
            description: '挂接时在边中点上的偏移 [dx,dy]（给了 positionMm 就不用它）。',
          },
          name: { type: 'string', description: 'delete 的目标标注名（如 "DetailItem32"）。' },
          names: {
            type: 'array',
            items: { type: 'string' },
            description: 'delete 的批量目标标注名。',
          },
          doc: { type: 'string', description: '工程图文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('drawing_roughness', args, exec)
          if (d.ok === false) return { text: `${d.code ?? 'ROUGHNESS_FAILED'}: ${d.message ?? '失败'}` }
          if (d.action === 'list') return { text: formatSymbolList(d, '粗糙度符号') }
          if (d.action === 'delete') return { text: formatSymbolDelete(d) }
          const it = d.item ?? {}
          const bits = [
            `已创建粗糙度符号 ${d.name}（${d.view ?? it.view ?? '?'}）：${it.text ?? d.requestedText ?? '?'}`,
            it.attached ? '已挂接到边' : '独立符号',
          ]
          if (Array.isArray(it.positionMm)) bits.push(`位置 ${it.positionMm.map((v) => round(v)).join(', ')} mm`)
          if (it.texts && Object.keys(it.texts).length > 1) {
            const others = Object.entries(it.texts)
              .filter(([k]) => k !== 'maxRoughness')
              .map(([k, v]) => `${k}=${v}`)
            if (others.length) bits.push(`其他文本 ${others.join('，')}`)
          }
          bits.push('回读校验通过')
          return { text: bits.join('；') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_dwg_datum',
      description:
        '创建/读取/删除工程图基准标签（SolidWorks 原生 IDatumTag，基准 A/B/C）。' +
        'add 必须给 target（先用 sw_dwg_pick 选视图边）；可选 displayStyle 指定方框/国标圆圈；写后回读标签与挂接状态，不一致自动回滚。',
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', description: 'add（默认）/ list / delete。' },
          label: { type: 'string', description: '基准标签（默认 A；如 A/B/C，1-4 位字母数字）。' },
          target: {
            type: 'object',
            description: '要挂接的视图实体 {"type":"EDGE","index":N}（add 必填，先用 sw_dwg_pick）。',
          },
          view: { type: 'string', description: '目标视图名；省略 = 第一个模型视图/列表不过滤。' },
          positionMm: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
            description: '可选标注位置 [x,y] 图纸 mm；挂接标签受边约束，落点以回读为准。',
          },
          displayStyle: {
            type: 'string',
            description: '可选显示样式：square（方框+实心三角）或 round_gb（国标圆圈）；省略保持默认。',
          },
          name: { type: 'string', description: 'delete 的目标标注名（如 "DetailItem35"）。' },
          names: {
            type: 'array',
            items: { type: 'string' },
            description: 'delete 的批量目标标注名。',
          },
          doc: { type: 'string', description: '工程图文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 90_000,
      async execute(args, exec) {
        try {
          const d = await call('drawing_datum', args, exec)
          if (d.ok === false) return { text: `${d.code ?? 'DATUM_FAILED'}: ${d.message ?? '失败'}` }
          if (d.action === 'list') return { text: formatSymbolList(d, '基准标签', true) }
          if (d.action === 'delete') return { text: formatSymbolDelete(d) }
          const it = d.item ?? {}
          const bits = [
            `已创建基准标签 ${d.name}（${d.view ?? it.view ?? '?'}）：基准 ${it.label ?? d.requestedLabel ?? '?'}`,
            it.attached ? '已挂接到边' : '未挂接',
          ]
          if (it.displayStyleName) bits.push(`样式 ${it.displayStyleName}`)
          if (Array.isArray(it.positionMm)) bits.push(`位置 ${it.positionMm.map((v) => round(v)).join(', ')} mm`)
          bits.push('回读校验通过')
          return { text: bits.join('；') }
        } catch (error) {
          return failure(error)
        }
      },
    }),

    defineTool({
      name: 'sw_dwg_gtol',
      description:
        '创建/读取/删除工程图形位公差框（SolidWorks 原生 IGtol，T27）。' +
        'add 必须给 target（先用 sw_dwg_pick 选视图边）与 positionMm；支持特性、公差、基准、圆柱公差带与材料条件。' +
        '写后回读 GtolFrame XML、附着对象与位置，不一致自动回滚；需要 SolidWorks 2022+ 原生 ConvertFormat。',
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', description: 'add（默认）/ list / delete。' },
          characteristic: {
            type: 'string',
            description: '形位公差特性：flatness / perpendicularity / parallelism / position / concentricity / symmetry / straightness / circularity / cylindricity / line_profile / surface_profile / angularity / circular_runout / total_runout，或对应中文名。',
          },
          tolerance: {
            type: ['number', 'string'],
            description: '公差值（大于 0，如 0.015 或 "0.015"）；add 必填。',
          },
          diameter: { type: 'boolean', description: '是否圆柱公差带（前缀 Ø，默认 false）。' },
          datums: {
            type: 'array',
            items: { type: 'string' },
            description: '顺序基准字母（最多 3 个，如 ["A"]）；形状公差不能给。',
          },
          materialCondition: {
            type: 'string',
            description: '可选 M / L / S；仅带直径的位置度/轴线直线度支持。',
          },
          target: {
            type: 'object',
            description: '要挂接的视图边 {"type":"EDGE","index":N}（add 必填，先用 sw_dwg_pick）。',
          },
          view: { type: 'string', description: '目标视图名；省略 = 第一个模型视图/列表不过滤。' },
          positionMm: {
            type: 'array',
            items: { type: 'number' },
            minItems: 2,
            maxItems: 2,
            description: '标注位置 [x,y] 图纸 mm（add 挂边必填）。',
          },
          name: { type: 'string', description: 'delete 的目标标注名。' },
          names: {
            type: 'array',
            items: { type: 'string' },
            description: 'delete 的批量目标标注名。',
          },
          doc: { type: 'string', description: '工程图文档。省略时用当前活动文档。' },
        },
        additionalProperties: false,
      },
      output: textOnly,
      timeoutMs: 120_000,
      async execute(args, exec) {
        try {
          const d = await call('drawing_gtol', args, exec)
          if (d.ok === false) return { text: `${d.code ?? 'GTOL_FAILED'}: ${d.message ?? '失败'}` }
          if (d.action === 'list') return { text: formatSymbolList(d, '形位公差框') }
          if (d.action === 'delete') return { text: formatSymbolDelete(d) }
          const it = d.item ?? {}
          const bits = [
            `已创建形位公差框 ${d.name}（${d.view ?? it.view ?? '?'}）：${it.text ?? '?'}`,
            it.attached ? '已挂接到边' : '未挂接',
          ]
          if (Array.isArray(it.positionMm)) bits.push(`位置 ${it.positionMm.map((v) => round(v)).join(', ')} mm`)
          bits.push('回读校验通过')
          return { text: bits.join('；') }
        } catch (error) {
          return failure(error)
        }
      },
    }),
  ]
}

function round(n) {
  const v = Number(n)
  return Number.isFinite(v) ? Math.round(v * 100) / 100 : n
}

function signed(n) {
  const v = Number(n)
  if (!Number.isFinite(v)) return '—'
  return `${v > 0 ? '+' : ''}${Math.round(v * 1000) / 1000}`
}

function describeTol(t) {
  const type = Number(t?.type)
  if (type === 0) return '无公差'
  if (type === 1) return '基本尺寸（无上下偏差）'
  if (type === 4) {
    const v = t.maxMm ?? (t.minMm !== null && t.minMm !== undefined ? Math.abs(t.minMm) : null)
    return `对称 ±${v ?? '?'} mm（上 ${signed(t.maxMm)} / 下 ${signed(t.minMm)} mm）`
  }
  if (type === 2) return `双向公差 上 ${signed(t.maxMm)} / 下 ${signed(t.minMm)} mm`
  if (type === 3) return `极限公差 上 ${signed(t.maxMm)} / 下 ${signed(t.minMm)} mm（相对公称值）`
  if (type === 7 || type === 8 || type === 9) {
    const code = t.fit ?? [t.hole, t.shaft].filter(Boolean).join('/')
    const mode = type === 8 ? '带公差配合' : type === 7 ? '仅配合代号' : '仅配合公差数值'
    const vals =
      t.minMm !== null && t.minMm !== undefined
        ? `，SolidWorks 回读下 ${signed(t.minMm)} / 上 ${signed(t.maxMm)} mm`
        : ''
    return `配合 ${code || '?'}（${mode}${vals}）`
  }
  return `${t?.typeName ?? '未知公差'}（type=${t?.type ?? '?'}）`
}

function formatGb(gb) {
  if (!gb || gb.status !== 'ok') {
    return `GB 查表：${gb?.message ?? '未执行'}`
  }
  const h = gb.hole ?? {}
  if (gb.singleZone || !gb.shaft) {
    return (
      `${gb.std} Φ${round(gb.nominalMm)}：单孔 ${h.zone ?? gb.zone ?? '?'} ` +
      `上 ${h.upper_str ?? signed(h.upper_mm)} / 下 ${h.lower_str ?? signed(h.lower_mm)}（等效双边偏差）`
    )
  }
  const s = gb.shaft ?? {}
  const cls = { clearance: '间隙配合', interference: '过盈配合', transition: '过渡配合' }[gb.fitClass] ?? gb.fitClass
  return (
    `${gb.std} Φ${round(gb.nominalMm)}：${h.zone} 上 ${h.upper_str} / 下 ${h.lower_str}，` +
    `${s.zone} 上 ${s.upper_str} / 下 ${s.lower_str}；${cls}，间隙 ${signed(gb.clearanceMinMm)} ~ ${signed(gb.clearanceMaxMm)} mm`
  )
}

function formatSymbolList(d, title, datum = false) {
  const items = d.items ?? []
  if (!items.length) return `这张工程图上没有${title}`
  const lines = [`共 ${items.length} 个${title}`]
  for (const it of items.slice(0, 30)) {
    const bits = [it.name ?? '?', `[${it.view ?? '?'}]`]
    if (datum) bits.push(`基准 ${it.label ?? '?'}`)
    else bits.push(it.text ?? '?')
    bits.push(it.attached ? '挂边' : '独立')
    if (Array.isArray(it.positionMm)) bits.push(`(${it.positionMm.map((v) => round(v)).join(',')})`)
    lines.push(`- ${bits.join('，')}`)
  }
  if (items.length > 30) lines.push(`…共 ${items.length} 个，只列前 30 个`)
  return lines.join('\n')
}

function formatSymbolDelete(d) {
  const deleted = d.deleted ?? []
  const lines = [`已删 ${deleted.length} 个${deleted.length ? `：${deleted.join(', ')}` : ''}`]
  if ((d.missing ?? []).length) lines.push(`没找到：${d.missing.join(', ')}`)
  if ((d.failed ?? []).length) lines.push(`删除失败：${d.failed.join(', ')}`)
  if ((d.stillPresent ?? []).length) lines.push(`删了但还在：${d.stillPresent.join(', ')}`)
  if (d.before !== undefined) lines.push(`数量 ${d.before} → ${d.after}`)
  return lines.join('\n')
}
