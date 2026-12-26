/**
 * 参数与配置的五个工具。
 *
 * 为什么单独成包：这套东西不造几何，改的是"已经存在的模型"。
 * 用它的典型场合是同一张图改尺寸出系列件、切配置对比方案、或者交付前自查。
 * 和建模、曲面、网格的接口簇完全不重叠，混在一起只会让模型选错工具。
 *
 * 单位：Node 侧一律是 mm，Python 侧转米再交给 SW（SystemValue 是米）。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure, round } from './common.js'

export function makeParamTools({ call }) {
  const tools = []

  const componentParam = {
    type: 'string',
    description: '装配体中的目标组件：Name2 全名、零件名前缀、文件名或完整路径；留空时操作 doc/当前活动文档',
  }
  const targetLine = (d) => (d.component
    ? `目标: 装配体 ${d.assembly?.title ?? '?'} → 组件 ${d.component.name}${d.component.configuration ? `（配置 ${d.component.configuration}）` : ''} → 零件 ${d.doc ?? '?'}`
    : null)

  tools.push(defineTool({
    name: 'sw_param_list',
    description: '列出尺寸、配置和方程式；装配体可用 component 指定组件，读取该组件零件的尺寸。',
    parameters: {
      type: 'object',
      properties: {
        limit: { type: 'integer', description: '最多列多少个尺寸，默认 200' },
        component: componentParam,
        doc: { type: 'string', description: '目标文档名或路径（带 component 时写装配体），留空用当前活动文档' },
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('param_list', args, exec)
        const lines = []
        const target = targetLine(d)
        if (target) lines.push(target)
        lines.push(`文档: ${d.doc ?? '?'}`)
        lines.push(`配置: ${(d.configurations ?? []).join(', ') || '(无)'}　当前: ${d.activeConfiguration ?? '?'}`)
        if (d.component?.configuration) {
          lines.push(`组件引用配置: ${d.component.configuration}（尺寸按此配置读取）`)
        }
        if (d.equations?.length) {
          lines.push(`方程式 ${d.equations.length} 条:`)
          for (const eq of d.equations) lines.push(`  [${eq.index}] ${eq.text}`)
        }
        if (d.dimensions?.length) {
          lines.push(`尺寸 ${d.dimensions.length} 个:`)
          for (const dim of d.dimensions) {
            lines.push(`  ${dim.name} = ${round(dim.valueMm)} mm${dim.feature ? `　(${dim.feature})` : ''}`)
          }
        } else {
          lines.push('没读到尺寸。模型可能是空零件，或者尺寸都在草图里没显示。')
        }
        if (d.error) lines.push(`注意: ${d.error}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_param_set',
    description: '按名字批量改尺寸值；装配体可用 component 指定组件，save=true 保存目标零件。',
    parameters: {
      type: 'object',
      properties: {
        values: {
          type: 'array',
          description: '要改的尺寸列表',
          items: {
            type: 'object',
            properties: {
              name: { type: 'string', description: '尺寸名，例如 D1@Sketch1' },
              value: { type: 'number', description: '新值，mm' },
            },
            required: ['name', 'value'],
            additionalProperties: false,
          },
        },
        scope: { type: 'string', description: 'current / all / 具体配置名，默认 current；组件模式下 current 指组件引用的配置' },
        component: componentParam,
        save: { type: 'boolean', description: '改完并校验成功后原地保存目标文档；组件模式下保存目标零件（不保存装配体），默认 false' },
        doc: { type: 'string', description: '目标文档名或路径（带 component 时写装配体），留空用当前活动文档' },
      },
      required: ['values'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('param_set', args, exec)
        const perCfgLines = (item) => (item.perConfig ?? []).map((p) => {
          const status = p.ok ? '✓' : `✗ ${p.error ?? ''}`
          const restored = p.restoreOk ? `（已恢复 ${round(p.restoredMm)} mm）` : ''
          return `    ${p.config || '(活动配置)'}: ${round(p.beforeMm)} → ${p.afterMm == null ? '-' : round(p.afterMm)} mm ${status}${restored}`
        })
        const target = targetLine(d)
        const saveLines = () => {
          if (!d.save?.requested) return []
          if (d.save.ok) {
            return [`已保存: ${d.save.path ?? '?'}${d.save.bytes == null ? '' : `（${d.save.bytes} 字节）`}`]
          }
          return [`保存失败: ${d.save.error ?? '未知错误'}`]
        }
        if (d.ok === false) {
          const lines = []
          if (target) lines.push(target)
          lines.push(`改尺寸失败（范围 ${d.scope ?? 'current'}）：${d.failure?.error ?? '未知错误'}`)
          for (const item of d.results ?? []) {
            if (!item.ok) lines.push(`  ${item.name || '(空)'}: ${item.error ?? ''}`)
            if (item.perConfig?.length) lines.push(...perCfgLines(item))
          }
          if (d.rolledBack) {
            lines.push('本次已写配置全部回滚，模型保持原值。')
          } else {
            const failed = (d.rollbackFailed ?? []).map((x) => `${x.name || '文档'}[${x.config || '-'}]: ${x.error}`)
            lines.push(`回滚未完全成功，请检查模型：${failed.join('；') || '未知原因'}`)
          }
          lines.push(...saveLines())
          return { text: lines.join('\n') }
        }
        const lines = []
        if (target) lines.push(target)
        lines.push(`改了 ${d.changed ?? 0} 个尺寸（范围 ${d.scope ?? 'current'}）:`)
        for (const item of d.results ?? []) {
          if (item.ok) {
            lines.push(`  ${item.name}: ${round(item.beforeMm)} → ${round(item.afterMm)} mm`)
          } else {
            lines.push(`  ${item.name}: 失败 ${item.error ?? ''}`)
          }
          if ((item.perConfig?.length ?? 0) > 1) lines.push(...perCfgLines(item))
        }
        if (d.rebuildErrors !== undefined) {
          lines.push(d.rebuildErrors === 0 ? '重建无错误' : `重建错误 ${d.rebuildErrors} 处，检查刚才的值`)
        }
        const sz = (v) => (Array.isArray(v) ? v.map((x) => round(x)).join(' × ') + ' mm' : null)
        if (sz(d.boxBeforeMm) && sz(d.boxAfterMm)) {
          lines.push(`包围盒: ${sz(d.boxBeforeMm)} → ${sz(d.boxAfterMm)}`)
        }
        lines.push(...saveLines())
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_param_config',
    description: '列出、切换或新建配置。',
    parameters: {
      type: 'object',
      properties: {
        action: { type: 'string', enum: ['list', 'activate', 'add'], description: '要做什么' },
        name: { type: 'string', description: 'activate / add 时的配置名' },
        comment: { type: 'string', description: 'add 时的备注' },
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      required: ['action'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('param_config', args, exec)
        if (d.action === 'list') {
          return {
            text: `配置 ${d.configurations.length} 个: ${d.configurations.join(', ')}\n当前: ${d.active ?? '?'}`,
          }
        }
        return { text: `${d.action === 'add' ? '已新建' : '已切换'}配置: ${d.active}` }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_param_equation',
    description: '列出、新增或删除方程式。',
    parameters: {
      type: 'object',
      properties: {
        action: { type: 'string', enum: ['list', 'add', 'delete'], description: '要做什么' },
        equation: { type: 'string', description: 'add 时的方程，形如 "厚度 = 8" 或 "D2@Sketch1 = 厚度*2"' },
        index: { type: 'integer', description: 'delete 时的序号，从 0 开始' },
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      required: ['action'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('param_equation', args, exec)
        if (d.action === 'list') {
          if (!d.equations.length) return { text: '这个模型里没有方程式。' }
          return { text: d.equations.map((e) => `[${e.index}] ${e.text}`).join('\n') }
        }
        return { text: d.message ?? '完成' }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_param_check',
    description: '重建并报出错误数、欠定义草图和特征统计。',
    parameters: {
      type: 'object',
      properties: {
        doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('param_check', args, exec)
        const lines = [
          `特征 ${d.featureCount ?? 0} 个，重建${d.rebuildErrors ? `错误 ${d.rebuildErrors} 处` : '无错误'}`,
        ]
        if (d.underDefined?.length) {
          lines.push(`欠定义草图 ${d.underDefined.length} 个: ${d.underDefined.join(', ')}`)
        } else {
          lines.push('没有欠定义的草图。')
        }
        if (d.notes) lines.push(d.notes)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  return tools
}