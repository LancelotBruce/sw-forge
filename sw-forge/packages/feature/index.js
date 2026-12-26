/**
 * sw-forge-feature —— 特征（选择层 + 圆角 / 倒角 / 抽壳 / 阵列 / 孔 / 特征编辑）。
 *
 * 特征工具集（选择层、圆角/倒角/抽壳阵列孔、实体变换、特征编辑等）。
 * 完整工具清单见 lib/tools/feature.js 与 contract.json。
 * Python 那半边在 py/ops_feature.py，由核心包的 forge_server 加载。
 *
 * 依赖：sw-forge 核心包必须先装并启用——它起 Python 进程、按住那条通道。
 * 只装本包的话，工具会出现但一调用就返回 BRIDGE_MISSING。
 */

import z from '@deepseek-ai/schemastery'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { allTools } from './lib/registry.js'
import { addOpsDir, makeCall } from './lib/link.js'
import { makeFeatureTools } from './lib/tools/feature.js'

export const name = 'sw-forge-feature'

const HERE = dirname(fileURLToPath(import.meta.url))

export const Config = z.object({
  /** 单次调用最久等多久（秒）。特征计算一般较快，给 3 分钟。 */
  timeoutSec: z.natural().min(10).max(900).default(180),
})

const GUIDE = [
  'SOLIDWORKS 选择与特征（sw_feat_*）。',
  '工具功能：sw_feat_probe 只读空间点探针（按模型点 [x,y,z] mm 查所在/最近的面、边、顶点，返回最近点/距离/面类型/法向/面积/圆柱轴与直径/边长度与圆心/所属特征，不改选择集）；sw_feat_pick 选面或选边（选面按点是否落在面内或到面最近距离 ≤ tolerance_mm，未命中列最近候选；选边射线容差默认 0.5mm，支持 ray_radius_mm/tolerance_mm，未命中列最近候选边）；sw_feat_fillet 加圆角（多边射线容差默认 0.3mm、不继承顶层圆角 radius_mm；可用 edges[].ray_radius_mm/tolerance_mm，回执列命中边与最近候选）；sw_feat_chamfer 加倒角（同样支持射线容差与命中/候选回执）；sw_feat_shell 抽壳；sw_feat_pattern 线性或圆周阵列；sw_feat_hole_simple 打简单圆孔（仅 front 平面）；sw_feat_hole_wizard 异型孔向导（柱/锥沉孔、普通孔、M 螺纹孔 tap、Rc 锥管螺纹 pipetap，带体积自校验；tap/pipetap 走真 HoleWzd 装饰螺纹）；sw_feat_hole_wizard_table 查 GB 紧固件索引；sw_feat_hole_std 参数化标准孔（沉头/锥沉）；sw_feat_hole_table 查孔规格表；sw_feat_thread 实体内外螺纹；sw_feat_thread_table 查螺纹表；sw_feat_helix 螺旋线；sw_feat_mirror 绕基准面镜像实体或曲面体（body_type=auto/solid/surface）；sw_feat_project_curve 投影曲线（两草图求交 / 草图投到面）；sw_feat_split_line 分割线（草图轮廓投到面上切面）；sw_feat_flex Flex 弯曲/扭曲/锥削/伸展（type=bend/twist/taper/stretch，angle_deg，bend_axis/twist_axis/pivot_mm/left_trim_mm/right_trim_mm）；sw_feat_move_body 零件级移动/复制实体（body_indices 省略=全部实体，action=move/copy，copies，translate_mm=[dx,dy,dz] 与 angle_deg+axis+pivot_mm 二选一，SW 单特征不能同时平移+旋转）；sw_feat_edit_feature 统一编辑已有特征（圆角 radius、倒角 width、拉伸/切除 depth、抽壳 thickness、旋转 angle/angle_deg 度，范围 (0,360]；拔模 angle/angle_deg 度，范围 (0,90)，仅角度；圆顶 height/height_mm mm，仅高度；钣金基体法兰 SMBaseFlange thickness/thickness_mm mm，仅 scope=current；旋转曲面 RevolvRefSurf angle/angle_deg 度，范围 (0,360]，仅 scope=current；螺旋线 height/pitch mm、revolutions 圈（涡状线无高度只改 pitch/revolutions，仅 scope=current）；异型孔向导 HoleWzd size 规格字符串（走 ChangeStandard）、diameter/diameter_mm 主孔径、depth/depth_mm 盲孔深、thread_depth/thread_depth_mm 螺纹深、counterbore_diameter/counterbore_depth 柱沉孔、countersink_diameter/countersink_angle_deg 锥沉孔，仅 scope=current（通孔无 depth、非螺纹无 thread_depth）；线性阵列 count/instances 与 spacing_mm/spacing；圆周阵列 count/instances 与 total_angle_deg/angle_deg/angle 度，(0,360]；也收 *_mm 别名；scope/dry_run；写后回读校验、失败恢复旧值）。',
].join('\n')

/**
 * @param {import('@deepseek-ai/cordis').Context} ctx
 * @param {ReturnType<typeof Config>} config
 */
export async function apply(ctx, config) {
  const logger = ctx.logger

  // 先登记 py 目录：核心包可能是先起的，也可能是后起的，
  // 两边都用 sys.modules 的同一个数组，谁先谁后都不会丢。
  const opDir = join(HERE, 'py')
  addOpsDir(opDir)

  const call = makeCall(config.timeoutSec)
  const tools = makeFeatureTools({ call })

  ctx.inject(['tools'], (toolCtx) => {
    for (const tool of tools) {
      toolCtx.effect(() => toolCtx.tools.register(tool), `sw-forge-feature: ${tool.name}`)
    }
    logger.info(`sw-forge-feature 已注册 ${allTools().length} 个工具: ${allTools().map((t) => t.name).join(', ')}`)
  })

  ctx.inject(['systemPrompt'], (promptCtx) => {
    promptCtx.systemPrompt.section({
      name: 'sw-forge-feature',
      order: promptCtx.systemPrompt.getSectionOrder('MCP_SERVERS'),
      interpolate: false,
      text: GUIDE,
    })
  })
}
