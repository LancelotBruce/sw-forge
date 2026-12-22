/**
 * sw_forge_file_index —— D6 只读文档 / 模型组织。
 *
 * 不连 SolidWorks、不占实机窗口：list/search 实时扫目录，refresh 原子写 JSON 索引，
 * index 读缓存的索引按 query/extensions 过滤。只读，不改名不移动源文件。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

const KIND_LABEL = {
  part: '零件',
  assembly: '装配',
  drawing: '工程图',
  exchange: '交换格式',
  mesh: '网格',
  cad2d: '2D图',
  directory: '目录',
  other: '其他',
}

const fmtSize = (n) => {
  const v = Number(n)
  if (!Number.isFinite(v) || v < 0) return '—'
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / (1024 * 1024)).toFixed(1)} MB`
}

const kindSummary = (counts) => {
  const rows = Object.entries(counts ?? {})
  if (!rows.length) return '—'
  return rows.map(([k, v]) => `${KIND_LABEL[k] ?? k}×${v}`).join('，')
}

export function makeFileIndexTool({ call }) {
  return defineTool({
    name: 'sw_forge_file_index',
    description:
      '只读文档/模型组织（D6，不连 SolidWorks、不占实机窗口）：按目录列出/检索 SolidWorks 零件、装配、' +
      '工程图与 STEP/STL/IGES/3MF/DXF/DWG 等文件；action=list 实时列出，search 按 query 过滤，' +
      'refresh 扫描并原子写入 JSON 索引（默认 $SW_FORGE_WORK/doc-index.json），index 读取已有索引筛选。' +
      '只读不改名不移动源文件；不启动/不连接 SolidWorks。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['list', 'search', 'refresh', 'index'],
          description: 'list 实时列出（默认）| search 实时检索 | refresh 重建索引 | index 查已有索引。',
        },
        root: { type: 'string', description: '扫描根目录；省略用 $SW_FORGE_WORK，可给绝对路径。' },
        query: { type: 'string', description: '文件名/相对路径子串，大小写不敏感；search 必填。' },
        extensions: {
          type: 'array',
          items: { type: 'string' },
          description: '后缀过滤，如 ["sldprt","sldasm"]；传 ["*"] 扫全部文件；省略用常用 CAD 后缀。',
        },
        limit: { type: 'integer', minimum: 1, maximum: 5000, description: '返回/索引条数上限；list/search/index 默认 200。' },
        recursive: { type: 'boolean', description: '是否递归子目录，默认 true。' },
        includeHidden: { type: 'boolean', description: '是否包含点开头隐藏目录/文件，默认 false。' },
        includeDirs: { type: 'boolean', description: '结果中是否包含目录条目，默认 false。' },
        indexFile: { type: 'string', description: '索引文件路径；省略用 SW_FORGE_DOC_INDEX 或 $SW_FORGE_WORK/doc-index.json。' },
        show: { type: 'integer', minimum: 1, maximum: 1000, description: 'refresh 回显条目上限，默认 200。' },
      },
      required: ['action'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('file_index', args, exec)
        const lines = []
        const action = d.action ?? args.action
        if (action === 'refresh') {
          lines.push(
            `文件索引已${d.count ? '建立' : '刷新（空）'}：${d.count ?? d.indexed ?? 0} 条 · 根 ${d.root}`,
          )
          lines.push(`  索引文件：${d.indexFile}${d.generatedAt ? ` · ${d.generatedAt}` : ''}`)
          lines.push(`  分类：${kindSummary(d.byKind)}${d.truncated ? ' · 结果已截断' : ''}`)
        } else if (action === 'index' && d.exists === false) {
          lines.push(`索引不存在：${d.indexFile}`)
          lines.push('  先调用 action=refresh 建立只读索引。')
        } else {
          lines.push(
            `文件${action === 'index' ? '索引查询' : action === 'search' ? '检索' : '列出'}：` +
              `匹配 ${d.total ?? 0}，显示 ${d.shown ?? 0} · 根 ${d.root}`,
          )
          lines.push(
            `  分类：${kindSummary(d.byKind)} · 已扫描 ${d.scanned ?? d.storedCount ?? '—'}` +
              `${d.truncated ? ' · 结果已截断' : ''}`,
          )
          if (action === 'index' && d.generatedAt) lines.push(`  索引时间：${d.generatedAt} · ${d.indexFile}`)
        }
        for (const row of d.entries ?? []) {
          const kind = KIND_LABEL[row.kind] ?? row.kind ?? '文件'
          const bits = [row.ext || '—', fmtSize(row.size), row.mtime || '—']
          lines.push(`- [${kind}] ${row.rel ?? row.path}（${bits.join(' · ')}）`)
        }
        if (!(d.entries ?? []).length && action !== 'refresh' && !(action === 'index' && d.exists === false)) {
          lines.push('  没有匹配的文件。')
        }
        if (d.note) lines.push(`说明：${d.note}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

export function makeFileRenameTool({ call }) {
  return defineTool({
    name: 'sw_forge_file_rename',
    description:
      'D6 文件级重命名/同卷移动（纯离线，不连 SolidWorks、不占实机窗口）：给 source + target 改到新路径，' +
      '或 source + newName 在同目录改名；默认不覆盖已有目标（确认覆盖才传 overwrite:true），' +
      '支持 dryRun 预检；返回改名前后的路径/大小/时间与 renamed 状态。只改文件系统名字，不改文件内容；' +
      '若文件仍被 SolidWorks 打开会报 FILE_LOCKED，关闭后再试。',
    parameters: {
      type: 'object',
      properties: {
        source: { type: 'string', description: '源文件绝对/相对路径（也兼容 path/src/from）。' },
        target: { type: 'string', description: '目标文件路径（可换目录/改名，同卷）；与 newName 二选一。' },
        newName: { type: 'string', description: '同目录下的新文件名（不能带路径分隔符）；与 target 二选一。' },
        overwrite: { type: 'boolean', description: '目标已存在时是否允许覆盖，默认 false（拒绝）。' },
        dryRun: { type: 'boolean', description: '只做校验并返回计划，不改动磁盘，默认 false。' },
      },
      required: ['source'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 30_000,
    async execute(args, exec) {
      try {
        const d = await call('file_rename', args, exec)
        const lines = []
        if (d.dryRun) {
          lines.push(`文件重命名预检通过（未改动磁盘）：${d.source} → ${d.target}`)
        } else if (d.renamed) {
          lines.push(`文件已重命名：${d.source} → ${d.target}`)
        } else {
          lines.push(`文件重命名未执行：${d.source} → ${d.target}`)
        }
        const after = d.after
        if (after) {
          lines.push(`  文件：${after.name} · ${fmtSize(after.sizeBytes)} · ${after.mtime || '—'}`)
          lines.push(`  内容大小不变：${d.contentUnchanged ? '是' : '否'} · 旧路径仍存在：${d.sourceStillExists ? '是' : '否'}`)
        }
        if (d.caseOnly) lines.push('  类型：仅大小写改名')
        if (d.overwrite) lines.push('  覆盖模式：overwrite=true')
        if (d.note) lines.push(`说明：${d.note}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}

export function makeFileFolderTool({ call }) {
  return defineTool({
    name: 'sw_forge_file_folder',
    description:
      'D6 本地文件夹组织（纯离线，不连 SolidWorks、不占实机窗口）：按真实目录管理模型文件夹。' +
      'action=list 统计各文件夹直接/含子目录的 CAD 文件数，create 创建真实目录（可多级），' +
      'rename 在 root 内改名/移动目录，delete 只删空目录（非空拒绝）；' +
      'root 默认 $SW_FORGE_WORK，path/to 是 root 下相对路径（反斜杠自动转 /），不能越出 root。' +
      '目录内文件内容不动；移动具体模型文件请用 sw_forge_file_rename。',
    parameters: {
      type: 'object',
      properties: {
        action: { type: 'string', enum: ['list', 'create', 'rename', 'delete'], description: 'list 列文件夹 | create 新建 | rename 改名/移动 | delete 删空目录。' },
        root: { type: 'string', description: '根目录，省略用 $SW_FORGE_WORK；path/to 都相对它解析。' },
        path: { type: 'string', description: 'root 下相对文件夹路径，如 "设计/零件"；list 时省略=root，也可指定子目录。' },
        to: { type: 'string', description: 'rename 的目标相对路径（父目录需已存在）；与 path 不同。' },
        dryRun: { type: 'boolean', description: 'create/rename/delete 只预检，不改动磁盘，默认 false。' },
        extensions: {
          type: 'array',
          items: { type: 'string' },
          description: 'list 计数的后缀过滤，默认常用 CAD 后缀；["*"] 统计全部文件。',
        },
        includeHidden: { type: 'boolean', description: 'list 是否包含隐藏目录/文件，默认 false。' },
        limit: { type: 'integer', minimum: 1, maximum: 5000, description: 'list 返回文件夹条数上限，默认 200。' },
      },
      required: ['action'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 60_000,
    async execute(args, exec) {
      try {
        const d = await call('file_folder', args, exec)
        const lines = []
        if (d.action === 'list') {
          lines.push(
            `文件夹列表：根 ${d.root} · 文件夹 ${d.folderCount ?? 0} · CAD 文件 ${d.totalFiles ?? 0}` +
              `${d.truncated ? ' · 列表已截断' : ''}`,
          )
          const rr = d.rootRow
          if (rr) lines.push(`- /（根目录）：直接 ${rr.directFiles ?? 0} · 含子目录 ${rr.totalFiles ?? 0}`)
          for (const row of d.folders ?? []) {
            lines.push(`- ${row.path}/：直接 ${row.directFiles ?? 0} · 含子目录 ${row.totalFiles ?? 0}`)
          }
          if (!(d.folders ?? []).length) lines.push('  （当前根下没有子文件夹；可直接用 create 新建。）')
        } else if (d.action === 'create') {
          lines.push(
            d.dryRun
              ? `文件夹创建预检通过（未改动磁盘）：${d.path}`
              : d.created
                ? `文件夹已创建：${d.path}`
                : `文件夹已存在：${d.path}`,
          )
          lines.push(`  实际路径：${d.absPath}`)
        } else if (d.action === 'rename') {
          lines.push(
            d.dryRun
              ? `文件夹改名预检通过（未改动磁盘）：${d.from} → ${d.to}`
              : `文件夹已改名/移动：${d.from} → ${d.to}`,
          )
          lines.push(`  实际路径：${d.absFrom} → ${d.absTo}`)
          if (d.caseOnly) lines.push('  类型：仅大小写改名')
        } else if (d.action === 'delete') {
          lines.push(
            d.dryRun
              ? `文件夹删除预检通过（未改动磁盘）：${d.path}`
              : `空文件夹已删除：${d.path}`,
          )
        }
        if (d.note) lines.push(`说明：${d.note}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}