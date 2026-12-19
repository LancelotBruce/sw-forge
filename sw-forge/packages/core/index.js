/**
 * sw-forge —— SolidWorks for DeepSeek Harness，核心包。
 *
 * 系列里四个包共用一个 SolidWorks 实例和一条 Python 通道：
 *
 *   sw-forge            文档与 IO：状态、新建、打开、建模、查质量、保存、导出、截图
 *   sw-forge-surface    曲面：旋转面、扫描面、放样面、填充面、缝合、加厚
 *   sw-forge-mesh       网格与逆向：STL 导入、网格体识别、拟合曲面、离散
 *   sw-forge-param      参数与配置：尺寸读写、配置管理、方程式、设计自查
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
import { openBridge, bridgeConfig } from './lib/bridge-singleton.js'
import { allTools } from './lib/registry.js'
import { makeStatusTool } from './lib/tools/status.js'
import { makeDocumentTools } from './lib/tools/document.js'
import { makeBuildTool } from './lib/tools/build.js'
import { makeSketchTool, makePlaneTool } from './lib/tools/sketch.js'
import { makeDrawingTool, makeDrawingEnhanceTools } from './lib/tools/drawing.js'
import { makeDimensionTool } from './lib/tools/dimension.js'
import { makeInspectTool, makeDeliverTools } from './lib/tools/inspect.js'
import { makeGateTools } from './lib/tools/gate.js'
import { makeLogTools } from './lib/tools/log.js'
import { makeAssemblyTools } from './lib/tools/assembly.js'
import { makeSheetMetalTools } from './lib/tools/sheet_metal.js'
import { makeDfmTools } from './lib/tools/dfm.js'
import { makePropsTools } from './lib/tools/props.js'
import { makeBomTools } from './lib/tools/bom.js'
import { makeSheetTools } from './lib/tools/dwg_sheet.js'
import { makeDetailTools } from './lib/tools/dwg_detail.js'
import { makeCaptureTools } from './lib/tools/capture.js'
import { makeSketchExtraTools } from './lib/tools/sketch_extra.js'
import { makeDrawingDimTools } from './lib/tools/drawing_dim.js'
import { makeGbTools } from './lib/tools/gb.js'
import { makeMaterialTools } from './lib/tools/material.js'
import { makeDevTools } from './lib/tools/dev.js'
import { makeGeomTools } from './lib/tools/geom.js'

export const name = 'sw-forge'

const HERE = dirname(fileURLToPath(import.meta.url))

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
})

const GUIDE = [
  'SOLIDWORKS 文档与实体建模（sw_forge_*、sw_gate_census）。',
  '工具功能：sw_forge_status 查连接状态；sw_forge_new 新建空文档；sw_forge_open 打开文档；sw_forge_save 保存或另存；sw_forge_close 保存并关闭；sw_forge_build 画草图并拉伸或切除；sw_forge_sketch_face 在实体面画草图；sw_forge_dimension 标注草图基准尺寸；sw_forge_mass_properties 读体积、质量、包围盒、特征与拓扑/回转体自检；sw_forge_view 四视角看板图（附拓扑诊断与回转体告警）；sw_forge_export 导出 STL、STEP、PDF；sw_forge_dfm_review 工艺自检（壁厚、成型空间、悬垂、孔径）；sw_forge_dfm_profiles 列内置工艺档位；sw_gate_census 清点打开的文档；sw_forge_log 读操作流水账；sw_forge_log_mark 写日志标记（每轮任务开工和收尾各打一条 note，如“开始做X”“X已完成/放弃”，便于之后回看流水账）；sw_forge_assembly 列或插入装配组件；sw_forge_interference_detection 查装配干涉；sw_forge_sheet_metal 钣金（基体法兰/褶边/展平/折回/读参数）；sw_forge_bill_of_materials 统计物料明细；sw_forge_design_study 批量试算尺寸变体。',
  '自定义属性：sw_doc_get_props 批量读（可穿透工程图读参考模型、可看 SW 公式求值）；sw_doc_set_props 批量写/删（逐条回执，SW- 公式自动补引号）。',
  '明细表：sw_dwg_bom 在装配体工程图视图上插 GB 明细表（默认仅零件 + 图纸锚点落标题栏上方，可 sheet 指定图纸、可顺手 autoBalloon）；sw_dwg_read_bom 按特征树读回表头与全部行（表头在底行也能正序读出，可 sheet 只读某张图纸）。',
  '图纸与局部放大：sw_dwg_sheet 列/新建/切换图纸（paper=a0–a4，新建即把图纸比例压到你要的值）；sw_dwg_detail_view 在父视图上画放大圆生成局部放大图（label 省略自动 A、B、C，跳过 I/O）。',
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
    ...makeDocumentTools({ call }),
    makeBuildTool({ call }),
    makeSketchTool({ call }),
    makePlaneTool({ call }),
    makeDrawingTool({ call }),
    ...makeDrawingEnhanceTools({ call }),
    makeDimensionTool({ call }),
    makeInspectTool({ call }),
    ...makeDeliverTools({ call, ctx, getAttachments: () => attachmentsService }),
    ...makeGateTools({ call }),
    ...makeLogTools({ call }),
    ...makeAssemblyTools({ call }),
  ...makeSheetMetalTools({ call }),
    ...makeDfmTools({ call }),
    ...makePropsTools({ call }),
    ...makeBomTools({ call }),
    ...makeSheetTools({ call }),
    ...makeDetailTools({ call }),
    // 2026-12-14 补注：这五个文件把原先"只有 op、没有工具"的入口挂上来
    ...makeCaptureTools({ call, ctx, getAttachments: () => attachmentsService }),
    ...makeSketchExtraTools({ call }),
    ...makeDrawingDimTools({ call }),
    ...makeGbTools({ call }),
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
  })
}
