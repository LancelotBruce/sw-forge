/**
 * sw-forge —— SolidWorks for DeepSeek Harness，核心包。
 *
 * 八个包共用一个 SolidWorks 实例和一条 Python 通道（本包是核心包）：
 *
 *   sw-forge            核心：文档与 IO、建模、检查、装配、材料、参考图与开发闸
 *   sw-forge-feature    特征：选择层、圆角/倒角/抽壳/阵列/孔/螺纹/特征编辑
 *   sw-forge-surface    曲面：旋转面、扫描面、放样面、填充面、缝合、加厚
 *   sw-forge-mesh       网格与逆向：STL 导入、网格体识别、比对
 *   sw-forge-param      参数与配置：尺寸读写、配置管理、方程式、设计自查
 *   sw-forge-drawing    工程图：视图、标注、剖视、明细表、国标查表
 *   sw-forge-sheetmetal 钣金：基体法兰、褶边、展平与折回
 *   sw-forge-analysis   分析：DFM 工艺自检与校验
 *
 * 为什么通道只由这个包起：SolidWorks 单实例，"当前选中的面/边"是全局状态。
 * 多个进程各连一次，一个包刚选好的面会被另一个包的选择覆盖。功能包只发 op 名进来。
 * 桥的单例挂在 globalThis 上（`lib/bridge-singleton.js`），功能包认 Symbol 就行。
 *
 * 两半，一条协议：
 *   py/forge_server.py  跑在 SolidWorks 那台机器上，拿着 pywin32 和 sw_com.py
 *   本插件              把 sw_forge_* 注册进 dsh，请求转成一行 JSON 送过去
 */

import z from '@deepseek-ai/schemastery'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { readFileSync } from 'node:fs'
import { openBridge, bridgeConfig } from './lib/bridge-singleton.js'
import { allTools } from './lib/registry.js'
import { makeStatusTool } from './lib/tools/status.js'
import { makeDocumentTools } from './lib/tools/document.js'
import { makeBuildTool } from './lib/tools/build.js'
import { makeSketchTool, makePlaneTool } from './lib/tools/sketch.js'
import { makeDimensionTool } from './lib/tools/dimension.js'
import { makeInspectTool, makeDeliverTools } from './lib/tools/inspect.js'
import { makeGateTools } from './lib/tools/gate.js'
import { makeLogTools } from './lib/tools/log.js'
import { makeAssemblyTools } from './lib/tools/assembly.js'
import { makePropsTools } from './lib/tools/props.js'
import { makeCaptureTools } from './lib/tools/capture.js'
import { makeSketchExtraTools } from './lib/tools/sketch_extra.js'
import { makeMaterialTools } from './lib/tools/material.js'
import { makeDevTools } from './lib/tools/dev.js'
import { makeGeomTools } from './lib/tools/geom.js'
import { makeLookupTool } from './lib/tools/lookup.js'
import { makeMeasureTool } from './lib/tools/measure.js'
import { makeLibraryTool } from './lib/tools/library.js'
import { makeFileIndexTool, makeFileRenameTool, makeFileFolderTool } from './lib/tools/files.js'
import { makeUndoTool, makeRedoTool } from './lib/tools/history.js'
import { makeDeliveryAuditTool } from './lib/tools/audit.js'
import { makeBugReportTool } from './lib/tools/bug.js'

export const name = 'sw-forge'

const HERE = dirname(fileURLToPath(import.meta.url))

/**
 * 建模规范（AGENTS.md）——每轮随 system prompt 进入上下文，模型不必主动读文件。
 * 宿主启动时读一次，静态不变（跟着状态变会让 provider 的 prompt 缓存失效）。
 * 单一来源就是那个 md 文件；读不到才退回下面的内置摘要。
 */
const RULES_FALLBACK = [
  '# SW 建模规范（内置摘要）',
  '1 开工前先写验收判据：特征树名称与顺序、实体数、体积理论值与容差、包围盒、关键几何。',
  '2 一次只改一类参数、只修一个故障，写明理由与预期。',
  '3 标准特征只用对应工具：倒角 feat_chamfer、圆角 feat_fillet、阵列 feat_pattern、镜像 feat_mirror；不得用拉伸/旋转/扫描切除冒充。',
  '4 一切特征出自草图，尺寸与位置由草图驱动；不得用多次试切、曲面拼接、实体移动绕弯子凑形状。',
  '5 已有零件的实体面上画草图用 sketch_face，不为试探或读轴向批量建基准面。',
  '6 一步一保存：每完成一个特征或一次尺寸修改立即 save。',
  '7 每步 save 后回读四项：特征树、实体数、体积、包围盒；不符即视为该步失败，回滚到上次已验证态再重来。',
  '8 要求单实体的零件，每步布尔/扫描/放样后核实体数；出现多实体立即回滚。',
  '9 工具回包不作为结果依据，只认文档回读；失败调用后必须回读确认参数未被改动。',
  '10 卡死即停：同一处连续两次修不掉、桥或 COM 报错绕不过、几何明显错误且无手段纠正，立即终止本轮。',
  '11 停手后不再试第三条路、不换参数硬凑、不留半成品文档；保留最近一次已验证的保存态。',
  '12 零件建模结束就写报告（成功、勉强可用、中途终止都算）：做到了什么 / 停在哪一步 / 根因判断 / 定论性做法 / 涉及工具与参数，存 docs\\关于<零件名>的经验总结报告.md。',
].join('\n')

export function loadRules(config) {
  const candidates = [
    config.rulesFile,
    join(HERE, '..', '..', '..', '..', 'AGENTS.md'),
    'D:\\DSH-MODELING\\AGENTS.md',
  ].filter(Boolean)
  for (const file of candidates) {
    try {
      const text = readFileSync(file, 'utf8').trim()
      if (text) return { text, file }
    } catch {
      // 换下一个候选
    }
  }
  return { text: RULES_FALLBACK, file: 'builtin' }
}

export const Config = z.object({
  /** Python 解释器。默认 py -3；绝对路径也行。 */
  python: z.string().default('py'),
  /** 解释器前置参数。py 启动器要 -3，裸 python.exe 留空数组。 */
  pythonArgs: z.array(String).default(['-3']),
  /** forge_server.py 的路径，留空用插件自带的那份。 */
  script: z.string().default(''),
  /** 单次调用最久等多久（秒）。建模偶尔慢，给宽一点。 */
  timeoutSec: z.natural().min(10).max(900).default(180),
  /** 目标文档路径。留空跟随 SolidWorks 当前活动文档。 */
  document: z.string().default(''),
  /** 规范文件（AGENTS.md）路径。留空按内置候选路径查找；找不到用内置摘要。 */
  rulesFile: z.string().default(''),
})

const GUIDE = [
  'SOLIDWORKS 文档与实体建模（sw_forge_*、sw_gate_census）。',
  '工具功能：sw_forge_status 查连接状态；sw_forge_new 新建空文档；sw_forge_open 打开文档；sw_forge_save 保存或另存；sw_forge_close 保存并关闭；sw_forge_build 画草图并拉伸或切除；sw_forge_sketch_face 在实体面画草图；sw_forge_dimension 标注草图基准尺寸；sw_forge_mass_properties 读体积、质量、包围盒、特征与拓扑/回转体自检；sw_forge_view 四视角看板图（附拓扑诊断与回转体告警）；sw_forge_export 导出 STL、STEP、PDF；sw_gate_census 清点打开的文档；sw_forge_log 读操作流水账；sw_forge_log_mark 写日志标记（每轮任务开工和收尾各打一条 note，如“开始做X”“X已完成/放弃”，便于之后回看流水账）；sw_forge_assembly 列或插入装配组件；sw_forge_interference_detection 查装配干涉；sw_forge_bill_of_materials 统计物料明细；sw_forge_design_study 批量试算尺寸变体。',
  '自定义属性：sw_doc_get_props 批量读（可穿透工程图读参考模型、可看 SW 公式求值）；sw_doc_set_props 批量写/删（逐条回执，SW- 公式自动补引号）。',
  '离线/审计：sw_forge_file_index 只读列出/检索/索引文档与模型文件（不连 SW）；sw_forge_file_rename 文件级重命名/同卷移动（不连 SW，默认不覆盖）；sw_forge_file_folder 按本地真实目录管理模型文件夹（list/create/rename/delete，只删空目录，不连 SW）；sw_forge_undo / sw_forge_redo 撤销/重做建模步骤（EditUndo2/EditRedo2，必须给 doc，返回 changed 与前后快照）；sw_forge_delivery_audit 读录制流水账做交付审计与证据新鲜度检查（不连 SW）；sw_forge_bug_report 生成可邮件发送的本地 bug 报告包（脱敏日志 + 固定收件人 .eml，不自动发信、不连 SW）；sw_forge_library_part 查/取/导入标准件实体。',
  '工程图/明细表/钣金/DFM 分别在 sw-forge-drawing、sw-forge-sheetmetal、sw-forge-analysis 包。',
  '开发草稿：sw_forge_dev_new 建临时探针件（登记进草稿账本，同时最多 2 个，超限自动关最老的）；sw_forge_dev_list 看账本；sw_forge_dev_close 关草稿（丢改动；all=true 清空）。探针测试件一律走这里，别用 sw_forge_new。',
].join('\n')

/**
 * @param {import('@deepseek-ai/cordis').Context} ctx
 * @param {ReturnType<typeof Config>} config
 */
export async function apply(ctx, config) {
  const logger = ctx.logger
  const script = config.script || join(HERE, 'py', 'forge_server.py')

  const bridge = openBridge({
    python: config.python,
    pythonArgs: config.pythonArgs,
    script,
    logger,
    timeoutSec: config.timeoutSec,
    document: config.document,
  })
  ctx.effect(() => () => bridge.close(), 'sw-forge.bridge')

  const { timeoutMs } = bridgeConfig()

  /** 所有工具共用的出口：把 op 送过去，超时和取消由桥负责。 */
  const call = (op, args, exec) => {
    const payload = config.document ? { ...args, doc: args?.doc || config.document } : args
    return bridge.request(op, payload, exec?.signal, timeoutMs)
  }

  // 截图要直接送进对话，得有 attachments 服务的 saveImage。
  // 未 inject 时读 ctx.attachments，框架代理会抛
  // 「cannot get property "attachments" without inject」整条工具回包都失败。
  let attachmentsService = null
  try {
    ctx.inject(['attachments'], (attCtx) => {
      attachmentsService = attCtx?.attachments ?? attCtx ?? null
    })
  } catch (error) {
    logger.warn(`sw-forge: attachments 服务不可用（${error.message}），view 只回路径`)
  }

  const tools = [
    makeStatusTool({ call }),
    makeLookupTool({ call }),
    makeMeasureTool({ call }),
    makeLibraryTool({ call }),
    makeFileIndexTool({ call }),
    makeFileRenameTool({ call }),
    makeFileFolderTool({ call }),
    makeUndoTool({ call }),
    makeRedoTool({ call }),
    makeDeliveryAuditTool({ call }),
    makeBugReportTool({ call }),
    ...makeDocumentTools({ call }),
    makeBuildTool({ call }),
    makeSketchTool({ call }),
    makePlaneTool({ call }),
    makeDimensionTool({ call }),
    makeInspectTool({ call }),
    ...makeDeliverTools({ call, ctx, getAttachments: () => attachmentsService }),
    ...makeGateTools({ call }),
    ...makeLogTools({ call }),
    ...makeAssemblyTools({ call }),
    ...makePropsTools({ call }),
    // 2026-12-14 补注：这些文件把原先"只有 op、没有工具"的入口挂上来
    ...makeCaptureTools({ call, ctx, getAttachments: () => attachmentsService }),
    ...makeSketchExtraTools({ call }),
    ...makeMaterialTools({ call }),
    ...makeDevTools({ call }),
    ...makeGeomTools({ call }),
  ]

  ctx.inject(['tools'], (toolCtx) => {
    for (const tool of tools) {
      toolCtx.effect(() => toolCtx.tools.register(tool), `sw-forge: ${tool.name}`)
    }
    logger.info(`sw-forge 已注册 ${allTools().length} 个工具: ${allTools().map((t) => t.name).join(', ')}`)
  })

  // 静态段落：跟着连接状态变会让 provider 的 prompt 缓存失效，
  // 连接问题一律走工具返回值报给模型。
  ctx.inject(['systemPrompt'], (promptCtx) => {
    promptCtx.systemPrompt.section({
      name: 'sw-forge',
      order: promptCtx.systemPrompt.getSectionOrder('MCP_SERVERS'),
      interpolate: false,
      text: GUIDE,
    })
    const rules = loadRules(config)
    promptCtx.systemPrompt.section({
      name: 'sw-forge-rules',
      order: promptCtx.systemPrompt.getSectionOrder('MCP_SERVERS'),
      interpolate: false,
      text: rules.text,
    })
    logger.info(`sw-forge 规范段已注入：${rules.file}`)
  })
}
