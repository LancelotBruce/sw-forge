/**
 * 装配、干涉、BOM、参数扫描 —— 核心包补齐的四格。
 *
 * sw_forge_assembly 的 action：
 *   list / insert / fix / float —— 组件账
 *   mate —— 装配配合（2026-12-10 落地基准面；2026-12-11 补实体面；2026-12-17 补限位角度；2026-12-23 补齿轮运动配合）
 *   gear_check —— 齿轮相位驱动 + 传动比/新增干涉检查（2026-12-23 T1）
 *   move / rotate / explode / replace / remove —— 装配位姿（2026-12-21 D1）
 *
 * mate 的两个对象可各写 plane（组件内基准面：前视/上视/右视）或 face
 * （实体面：按 kind/radiusMm/horizontal/pick 这些几何谓词筛）。同轴心配圆柱面，
 * 面重合配水平端面。别在同一次调用里把基准面和实体面混着用——两条选择路径
 * 分别走 SelectByID2 和 face.Select2，混用容易只选中一个。
 *
 * move/rotate 默认只动浮动组件，不会偷偷改固定约束；固定件先 action=float。
 * explode 默认自动生成并显示爆炸视图（已有视图时复用最后一个）。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

function round(n, digits = 2) {
  const v = Number(n)
  if (!Number.isFinite(v)) return n
  return Number(v.toFixed(digits))
}

export function makeAssemblyTools({ call }) {
  const assembly = defineTool({
    name: 'sw_forge_assembly',
    description: '装配体组件账与位姿：列组件、插零件/子装配、固定浮动、建配合（mate，含 limit_angle 限位角度与 gear 齿轮运动配合）、齿轮相位干涉检查（gear_check）、驱动角度配合（drive_angle，越界返回 clamped/rejected）、移动（move）、旋转（rotate）、爆炸视图（explode）、替换组件（replace）、移除组件（remove）。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: {
          type: 'string',
          enum: ['list', 'insert', 'fix', 'float', 'mate', 'gear_check', 'drive_angle', 'move', 'rotate', 'explode', 'replace', 'remove'],
          description: '要做什么，默认 list；mate=建配合（含 gear）；gear_check=驱动相位角度并检查齿轮传动比与新增干涉；drive_angle=驱动限位角度配合的 D1（越界默认钳制并返回 clamped）；move/rotate=移动/旋转组件（需先浮动）；explode=创建/显示爆炸视图；replace=替换组件；remove=移除组件',
        },
        own_user_doc: { type: 'boolean', description: '确认这是用户自己开的文档（收到 USER_DOC_UNCONFIRMED 后放行），默认 false' },
        rebind_doc: { type: 'boolean', description: '确认要写当前目标（收到 SW_INSTANCE_MISMATCH 后重新绑定），默认 false' },
        plan: { type: 'boolean', description: '两步提交预检：只检查不执行，返回 plan_digest' },
        plan_digest: { type: 'string', description: '两步提交：同参数预检后带 digest 正式提交' },
        path: { type: 'string', description: 'insert 时必填：零件/子装配的绝对路径；replace 时必填：替换后的新零件/子装配绝对路径' },
        x: { type: 'number', description: 'insert 的期望 X（mm）；anchor=origin（默认）按零件原点定位；move 的绝对目标 X（mm，给了 x/y/z 就按绝对坐标，只给哪个改哪个）' },
        y: { type: 'number', description: 'insert 的期望 Y（mm）；anchor=origin（默认）按零件原点定位；move 的绝对目标 Y（mm）' },
        z: { type: 'number', description: 'insert 的期望 Z（mm）；anchor=origin（默认）按零件原点定位；move 的绝对目标 Z（mm）' },
        anchor: {
          type: 'string',
          enum: ['origin', 'centroid'],
          description: 'insert 定位锚点：origin=零件原点落在 x/y/z（默认，会校正 SW AddComponent5 的质心自动对齐）；centroid=保留 SW 旧版质心对齐行为',
        },
        dx: { type: 'number', description: 'move 的相对位移 ΔX（mm）；与 x/y/z 二选一' },
        dy: { type: 'number', description: 'move 的相对位移 ΔY（mm）' },
        dz: { type: 'number', description: 'move 的相对位移 ΔZ（mm）' },
        config: { type: 'string', description: 'insert 时使用的配置名；replace 时替换件使用的配置名；留空用默认' },
        component: { type: 'string', description: 'move/rotate/replace/remove/fix/float 的目标组件名（Name2 全名或零件名前缀）；fix/float 的单数别名，避免只传 component 时误作用到全部组件' },
        components: {
          type: 'array',
          items: { type: 'string' },
          description: 'fix/float/remove 的目标组件名（Name2 全名或零件名前缀），fix/float 空=全部；也接受单数 component',
        },
        axis: {
          type: 'string',
          enum: ['x', 'y', 'z', '-x', '-y', '-z'],
          description: 'rotate 的旋转轴（装配坐标系，右手法则逆时针为正），默认 z',
        },
        show: { type: 'boolean', description: 'explode 时是否显示爆炸视图，默认 true；false 即收拢' },
        collapse: { type: 'boolean', description: 'explode 时 true 等于 show=false（收拢爆炸视图）' },
        view: { type: 'string', description: 'explode 时指定要显示/收拢的爆炸视图名；省略用最后一个' },
        new_view: { type: 'boolean', description: 'explode 时即使已有爆炸视图也强制新建一个，默认 false（已有则复用）' },
        auto: { type: 'boolean', description: 'explode 时优先用 AutoExplode 自动生成步骤，默认 true（失败自动退 CreateExplodedView）' },
        replace_all: { type: 'boolean', description: 'replace 时是否替换全部同文件实例，默认 false' },
        reattach_mates: { type: 'boolean', description: 'replace 时尽量重新挂接配合，默认 true' },
        top: { type: 'boolean', description: '只看顶层组件，默认 true' },
        mate_type: {
          type: 'string',
          enum: ['coincident', 'concentric', 'perpendicular', 'parallel', 'tangent', 'distance', 'angle', 'limit_angle', 'gear', 'lock', 'symmetric'],
          description: 'mate 时的配合类型，默认 coincident（重合）；limit_angle=限位角度配合（需 min_angle_deg/max_angle_deg，a/b 顺序与 flip 决定角度从哪侧张开）；gear=齿轮运动配合（a/b 必须是圆柱面，需 driver_teeth/driven_teeth；reverse 控制同/反向）；lock=刚性组锁定（本机 AddMate5(kind=7) 不可用，改为 front/top/right 三向基准面重合等价实现，按基准面对齐、不保留任意初始相对位姿）',
        },
        lock_planes: {
          type: 'array',
          items: { type: 'string' },
          description: 'mate_type=lock：用于刚性组的三向默认基准面，默认且必须是 ["front","top","right"]（三向重合才能全锁死）',
        },
        lock_align: {
          type: 'string',
          enum: ['aligned', 'anti', 'closest'],
          description: 'mate_type=lock：三向基准面重合的对齐方式，默认 aligned',
        },
        a: {
          type: 'object',
          additionalProperties: false,
          description: 'mate 的第一个对象。plane 走基准面，face 走实体面（二选一）',
          properties: {
            component: { type: 'string', description: '组件名（Name2 全名或零件名前缀）' },
            plane: {
              type: 'string',
              description: '该组件内的基准面：front/top/right，或中文全名 前视基准面/上视基准面/右视基准面',
            },
            face: {
              type: 'object',
              additionalProperties: false,
              description:
                '该组件内的实体面，按几何谓词筛；谓词全部用组件局部坐标（mm），组件被翻转/旋转后需按局部坐标换算。同轴心配圆柱面（kind=cylinder, radiusMm），面重合配端面（kind=plane, horizontal=true, pick=min_z/max_z）',
              properties: {
                kind: { type: 'string', enum: ['cylinder', 'plane'], description: '面类型' },
                radiusMm: { type: 'number', description: '圆柱半径（mm），容差 0.05' },
                axis: {
                  type: 'array', items: { type: 'number' },
                  description: '圆柱轴向 [x,y,z]（组件局部坐标），可省略；默认允许反向',
                },
                normal: {
                  type: 'array', items: { type: 'number' },
                  description: '平面法向 [x,y,z]（组件局部坐标），可省略；默认允许反向',
                },
                pointMm: {
                  type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
                  description: '圆柱轴线上的点 / 平面上的点 [x,y,z]（组件局部坐标，mm；到轴线或平面距离 ≤0.1），用于区分同半径/同法向的多个面（如行星架 r=3.0 销取局部 z=12）',
                },
                centerMm: {
                  type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
                  description: '球/环面中心 [x,y,z]（组件局部坐标，mm；容差 0.1）',
                },
                allowAnti: {
                  type: 'boolean',
                  description: '轴/法向是否允许反向，默认 true；false 时只接受同向（用于区分翻转前后的面）',
                },
                horizontal: {
                  type: 'boolean',
                  description: '只要水平面（|nz|≈1）。找端面时必须给，否则侧面会混进来',
                },
                pick: {
                  type: 'string',
                  enum: ['first', 'min_z', 'max_z', 'min_radius', 'max_radius'],
                  description: '命中多个面时取哪个，默认 first；候选命中多个时回包 faceMatches.candidates 会列出候选面',
                },
              },
              required: ['kind'],
            },
          },
          required: ['component'],
        },
        b: {
          type: 'object',
          additionalProperties: false,
          description: 'mate 的第二个对象，字段同 a',
          properties: {
            component: { type: 'string', description: '组件名（Name2 全名或零件名前缀）' },
            plane: { type: 'string', description: '该组件内的基准面：front/top/right' },
            face: {
              type: 'object',
              additionalProperties: false,
              description: '该组件内的实体面，写法同 a.face；谓词同样用组件局部坐标（mm）',
              properties: {
                kind: { type: 'string', enum: ['cylinder', 'plane'], description: '面类型' },
                radiusMm: { type: 'number', description: '圆柱半径（mm），容差 0.05' },
                axis: { type: 'array', items: { type: 'number' }, description: '圆柱轴向 [x,y,z]（组件局部坐标）' },
                normal: { type: 'array', items: { type: 'number' }, description: '平面法向 [x,y,z]（组件局部坐标）' },
                pointMm: {
                  type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
                  description: '圆柱轴线上的点 / 平面上的点 [x,y,z]（组件局部坐标，mm；到轴线或平面距离 ≤0.1）',
                },
                centerMm: {
                  type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3,
                  description: '球/环面中心 [x,y,z]（组件局部坐标，mm；容差 0.1）',
                },
                allowAnti: {
                  type: 'boolean',
                  description: '轴/法向是否允许反向，默认 true；false 只接受同向',
                },
                horizontal: { type: 'boolean', description: '只要水平面（|nz|≈1）' },
                pick: {
                  type: 'string',
                  enum: ['first', 'min_z', 'max_z', 'min_radius', 'max_radius'],
                  description: '命中多个面时取哪个，默认 first；候选命中多个时回包 faceMatches.candidates 会列出候选面',
                },
              },
              required: ['kind'],
            },
          },
          required: ['component'],
        },
        distance_mm: { type: 'number', description: 'mate_type=distance 时的间距（mm）' },
        angle_deg: { type: 'number', description: 'mate_type=angle 时的夹角（度）；mate_type=limit_angle 时可给初始驱动角（度），越界会被钳在限位区间内；drive_angle 时为目标角度（度）' },
        min_angle_deg: { type: 'number', description: 'mate_type=limit_angle 时下限（度），必填（如 0）' },
        max_angle_deg: { type: 'number', description: 'mate_type=limit_angle 时上限（度），必填（如 180）' },
        flip: { type: 'boolean', description: '翻转配合方向（等 alignment 取 anti）；limit_angle 下即面板「翻转尺寸」FlipDimension；gear 下等价 reverse（写入 IGearMateFeatureData.Reverse）' },
        align: {
          type: 'string',
          enum: ['closest', 'aligned', 'anti'],
          description: '对齐方式：closest=SW 自己选（默认）/ aligned=同向 / anti=反向',
        },
        driver_teeth: { type: 'integer', minimum: 1, description: 'mate_type=gear 时驱动轮齿数（必填，或改用 teeth_a）' },
        driven_teeth: { type: 'integer', minimum: 1, description: 'mate_type=gear 时从动轮齿数（必填，或改用 teeth_b）' },
        teeth_a: { type: 'integer', minimum: 1, description: 'driver_teeth 的别名（a 面所在齿轮的齿数）' },
        teeth_b: { type: 'integer', minimum: 1, description: 'driven_teeth 的别名（b 面所在齿轮的齿数）' },
        reverse: { type: 'boolean', description: 'mate_type=gear 时反转齿轮方向（等价 AddMate5 Flip / IGearMateFeatureData.Reverse，默认 false）' },
        gear_mate: { type: 'string', description: 'gear_check 时的齿轮配合特征名（如 齿轮配合1）；留空且只有一个 MateGearDim 时自动取它' },
        phase_mate: { type: 'string', description: 'gear_check 时驱动用的角度配合特征名（如 角度1）；会写它的 D1@<name> 驱动尺寸，必填' },
        mate: { type: 'string', description: 'drive_angle 时的角度/限位角度配合特征名（如 LimitAngle1，或 D1@LimitAngle1）' },
        clamp: { type: 'boolean', description: 'drive_angle 请求超出限位区间时是否钳到边界，默认 true；false 时直接报 OUT_OF_RANGE、不写入' },
        phases_deg: {
          type: 'array', items: { type: 'number' },
          description: 'gear_check 时要驱动的绝对相位角列表（度，最多 24 个），例如 [0, 15, 30, 45]；留空按 step_deg/samples 生成',
        },
        step_deg: { type: 'number', description: 'gear_check 未给 phases_deg 时的相位步长（度），默认 15；不能为 0' },
        samples: { type: 'integer', minimum: 1, maximum: 20, description: 'gear_check 未给 phases_deg 时的采样步数，默认 4；相位为 0 + step*i (i=1..samples)' },
        driver_component: { type: 'string', description: 'gear_check 时驱动齿轮组件名；留空取齿轮配合的第 1 个引用组件（entity0）' },
        driven_component: { type: 'string', description: 'gear_check 时从动齿轮组件名；留空取齿轮配合中另一个引用组件' },
        ratio_tolerance: { type: 'number', description: 'gear_check 传动比相对容差，默认 0.01（1%）' },
        restore: { type: 'boolean', description: 'gear_check 结束后是否恢复初始相位与位姿，默认 true' },
        coincident: { type: 'boolean', description: 'gear_check 干涉检查时是否把贴合也算干涉，默认 false' },
        limit: { type: 'integer', description: 'gear_check 每个相位干涉对返回上限，默认 200' },
        doc: { type: 'string', description: '目标装配文档；留空用当前活动文档' },
      },
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('assembly', args, exec)
        if (d.action === 'list') {
          const lines = [`装配体 ${d.assembly}: ${d.count} 个组件（固定 ${d.fixed}，压缩 ${d.suppressed}）`]
          for (const c of d.components ?? []) {
            const flags = [
              c.fixed ? '固定' : '浮动',
              c.suppressed ? '压缩' : '',
              c.path ? '' : '未落盘',
              c.note ? c.note : '',
            ].filter(Boolean)
            lines.push(`  - ${c.name}（${c.config || '?'}）${flags.join('/')}${c.path ? ` ${c.path}` : ''}`)
          }
          if (!d.count) lines.push('  空装配：先用 action=insert 插零件')
          return { text: lines.join('\n') }
        }
        if (d.action === 'insert') {
          const at = d.component?.atMm
          const want = d.component?.requestedMm ?? []
          const anchor = d.anchor || d.component?.anchor || 'origin'
          const lines = [
            `已插入 ${d.component?.name}（${d.component?.config || '?'}，anchor=${anchor}）`,
            `文件 ${d.component?.path || '(未落盘)'}`,
            at ? `实际位置 ${at.map((v) => round(v)).join(', ')} mm` : d.component?.positionNote || '位置读不到',
            anchor === 'origin'
              ? `（请求位置 ${want.map((v) => round(v)).join(', ')} mm，按零件原点放置）`
              : `（请求位置 ${want.map((v) => round(v)).join(', ')} mm，centroid 模式以 SW 质心对齐后的实际位置为准）`,
            `现在共 ${d.count} 个组件`,
          ]
          return { text: lines.join('\n') }
        }
        if (d.action === 'mate') {
          const pos = d.componentsAfterMm ?? {}
          const fmt = (p) => (p ? p.map((v) => round(v)).join(', ') : '未知')
          const lines = [
            `建了 ${d.type} 配合：${d.mate}（对齐 ${d.align}${d.flip ? '，翻转' : ''}）`,
            `选中 ${d.selectedCount} 个对象：${(d.selection ?? []).join(' × ') || '无'}`,
          ]
          if (d.type === 'lock' && d.rigidGroup) {
            const rg = d.rigidGroup
            lines.push(`刚性组：${rg.planes?.join('/') || '?'} 三向基准面重合，共 ${rg.mateCount ?? rg.mates?.length ?? '?'} 个配合（对齐 ${rg.align || d.align}）`)
            if (rg.mates?.length) lines.push(`  配合明细：${rg.mates.map((m) => `${m.plane}→${m.mate}`).join('；')}`)
            if (rg.note) lines.push(`  ${rg.note}`)
          } else if (d.type === 'gear') {
            const def = d.definition ?? {}
            lines.push(`齿数 驱动 ${round(d.driver_teeth)} / 从动 ${round(d.driven_teeth)}（请求比 ${round(d.requestedTeethRatio, 6)}）`)
            lines.push(`回读 num/den=${round(def.gearRatioNumerator, 4)}/${round(def.gearRatioDenominator, 4)}（serializedRatio ${round(def.serializedRatio, 6)}），Reverse=${def.reverse}`)
            lines.push(`引用组件：${(def.entities ?? []).join(' / ') || '未知'}；entity0→entity1 期望传动比 ${round(d.expectedDrivenOverDriver, 6)}（反向为负）`)
          } else if (d.type === 'limit_angle') {
            lines.push(`限位角度 ${round(d.min_angle_deg)}° ~ ${round(d.max_angle_deg)}°（驱动尺寸 ${d.driving?.param || 'D1@' + d.mate}）`)
            if (d.driving?.angleDeg != null) {
              const st = d.driving.status || (d.driving.clamped ? 'clamped' : 'applied')
              const suffix = st === 'clamped'
                ? `（请求 ${round(d.driving.requestedDeg)}°，被限位钳制）`
                : st === 'rejected' ? `（请求 ${round(d.driving.requestedDeg)}°，未接受）` : ''
              lines.push(`当前驱动角 ${round(d.driving.angleDeg)}° ${st}${suffix}`)
            }
          } else if (d.angle_deg) lines.push(`夹角 ${round(d.angle_deg)} °`)
          lines.push(`配合后位置：a=${fmt(pos.a)}；b=${fmt(pos.b)} mm`)
          if (d.matesBefore != null || d.matesAfter != null) {
            lines.push(`配合数 ${d.matesBefore ?? '?'} → ${d.matesAfter ?? '?'}`)
          } else {
            lines.push('（配合数读不到：装配文档上 GetMates 在本机不可见）')
          }
          return { text: lines.join('\n') }
        }
        if (d.action === 'gear_check') {
          const gd = d.gearDefinition ?? {}
          const lines = [
            `齿轮相位检查：${d.passed ? '通过' : '未通过'}（${d.verdict}）`,
            `齿轮配合 ${d.gearMate}：回读 num/den=${round(gd.numerator, 4)}/${round(gd.denominator, 4)}，Reverse=${gd.reverse}，引用 ${(gd.entities ?? []).join(' / ') || '未知'}`,
            `相位驱动 ${d.phaseMate}：${d.driverComponent}(entity${d.driverEntityIndex}) → ${d.drivenComponent}(entity${d.drivenEntityIndex})，期望传动比 ${round(d.expectedRatio, 6)}（容差 ${round(d.ratioTolerance * 100, 2)}%）`,
            `基线相位 ${round(d.baseline?.phaseDeg, 3)}°，基线干涉 ${d.baseline?.interferenceCount ?? '?'} 对`,
          ]
          for (const s of d.samples ?? []) {
            const newPairs = (s.newPairs ?? []).map((p) => p.join('×')).join('; ')
            const ratioText = s.ratio == null ? '—' : round(s.ratio, 6)
            const ratioState = s.ratioOk === true ? 'OK' : s.ratioOk === false ? '超差' : '基线'
            lines.push(
              `  - 相位 ${round(s.phaseDeg, 2)}°（D1=${s.paramDeg == null ? '?' : round(s.paramDeg, 3)}°）：` +
              `驱动 ${round(s.driverTurnDeg, 3)}°，从动 ${round(s.drivenTurnDeg, 3)}°，比值 ${ratioText} ${ratioState}；` +
              `干涉 ${s.interferenceCount ?? '?'} 对${newPairs ? `（新增 ${newPairs}）` : ''}`
            )
          }
          const r = d.restored ?? {}
          lines.push(r.skipped
            ? '恢复初始相位：已跳过（restore=false）'
            : `恢复初始相位：${r.ok ? '是' : '否'}（回读 ${r.readbackPhaseDeg == null ? '?' : round(r.readbackPhaseDeg, 3)}°，位姿漂移 driver=${r.driverPoseDrift ?? '?'} / driven=${r.drivenPoseDrift ?? '?'}）`)
          if ((d.issues ?? []).length) lines.push(`问题：${d.issues.join('；')}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'drive_angle') {
          const range = d.minDeg != null && d.maxDeg != null
            ? `，限位 ${round(d.minDeg)}° ~ ${round(d.maxDeg)}°`
            : '（未读到限位定义）'
          const lines = [
            `驱动 ${d.mate}（${d.param}）：${d.status}${range}`,
            `请求 ${round(d.requestedDeg)}° → 目标 ${round(d.targetDeg)}° → 回读 ${round(d.appliedDeg)}°` +
              (d.previousDeg != null ? `（原 ${round(d.previousDeg)}°）` : ''),
          ]
          if (d.note) lines.push(d.note)
          return { text: lines.join('\n') }
        }
        if (d.action === 'move') {
          const fmt = (p) => (p ? p.map((v) => round(v)).join(', ') : '未知')
          const lines = [
            `移动 ${d.component?.name}：${d.mode === 'absolute' ? '绝对定位' : '相对位移'}`,
            `位置 ${fmt(d.previousMm)} → ${fmt(d.atMm)} mm（目标 ${fmt(d.requestedMm)} mm）`,
          ]
          if ((d.residualMm ?? []).some((v) => Math.abs(v) > 1e-6)) {
            lines.push(`回读残差 ${d.residualMm.map((v) => round(v, 4)).join(', ')} mm`)
          }
          return { text: lines.join('\n') }
        }
        if (d.action === 'rotate') {
          const lines = [
            `旋转 ${d.component?.name}：绕 [${(d.axis ?? []).map((v) => round(v, 3)).join(', ')}] ${round(d.requestedDeg)}°`,
            `回读 ${round(d.actualDeg)}°（残差 ${round(d.residualDeg, 3)}°），位置 ${(d.atMm ?? []).map((v) => round(v)).join(', ')} mm`,
          ]
          if (d.repositionedBySolver) {
            lines.push(`带配合求解器重算平移 ${(d.translationAdjustedMm ?? []).map((v) => round(v, 3)).join(', ')} mm（旋转已生效）`)
          }
          return { text: lines.join('\n') }
        }
        if (d.action === 'explode') {
          const lines = [
            `爆炸视图${d.created ? `已创建（${d.method}）` : d.reused ? '复用已有' : '已定位'}：${d.view || '(无名)'}`,
            `视图数 ${d.countBefore ?? '?'} → ${d.countAfter ?? '?'}；当前爆炸状态 ${d.isExploded == null ? '读不到' : d.isExploded ? '已爆炸' : '未爆炸'}`,
          ]
          if (d.created || d.shown) lines.push(`显示：${d.shown ? '已显示' : '未显示'}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'replace') {
          const oldName = d.oldComponent?.name
          const names = (d.newComponents ?? []).map((c) => c.name).join(', ')
          const lines = [
            `已替换 ${oldName} → ${names}`,
            `位置保持 ${d.positionPreserved ? '是' : '否'}（位移偏差 ${d.positionDriftMm ?? '?'} mm，旋转偏差 ${d.rotationDriftDeg ?? '?'}°）`,
            `组件数 ${d.countBefore} → ${d.countAfter}`,
          ]
          if (d.callError) lines.push(`ReplaceComponents2 调用异常：${d.callError}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'remove') {
          const lines = [`移除了 ${d.removed?.length ?? 0} 个组件：${(d.removed ?? []).join(', ') || '无'}`]
          if ((d.failed ?? []).length) {
            lines.push(`失败：${d.failed.map((f) => `${f.name}(${f.why})`).join(', ')}`)
          }
          lines.push(`组件数 ${d.countBefore} → ${d.countAfter}`)
          return { text: lines.join('\n') }
        }
        const skipped = (d.skipped ?? []).map((s) => `${s.name}(${s.why})`)
        return {
          text: `${d.action === 'fix' ? '固定' : '浮动'}了 ${d.changed?.length ?? 0} 个组件：${(d.changed ?? []).join(', ') || '无'}` +
            (skipped.length ? `\n跳过：${skipped.join(', ')}` : ''),
        }
      } catch (error) {
        return failure(error)
      }
    },
  })

  const interference = defineTool({
    name: 'sw_forge_interference_detection',
    description: '检查装配体干涉并给出重叠体积。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        coincident: { type: 'boolean', description: '把面贴合也算干涉（默认 false，贴合不算）' },
        limit: { type: 'integer', description: '最多返回多少对，默认 200' },
        doc: { type: 'string', description: '目标装配文档；留空用当前活动文档' },
      },
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        const d = await call('interference', args, exec)
        const lines = [`${d.assembly}：${d.verdict}（${d.seconds} s）`]
        if (d.count) {
          lines.push(`重叠总体积 ${round(d.totalVolumeMm3, 3)} mm³`)
          for (const pair of d.pairs ?? []) {
            const who = (pair.components ?? []).join(' × ') || '(组件名取不到)'
            lines.push(`  - ${who}：${round(pair.volumeMm3, 3)} mm³`)
          }
        }
        if ((d.optionsIgnored ?? []).length) lines.push(`（本版不支持的选项：${d.optionsIgnored.join(', ')}）`)
        const pr = d.poseRestore
        if (pr && ((pr.componentsRestored ?? []).length || (pr.limitAnglesRestored ?? []).length)) {
          lines.push(`检查前已恢复位姿（组件 ${pr.componentsRestored?.join(', ') || '无'}；限位角 ${pr.limitAnglesRestored?.join(', ') || '无'}）`)
        }
        if (d.warning) lines.push(`注意：${d.warning}`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })

  const bom = defineTool({
    name: 'sw_forge_bill_of_materials',
    description: '统计装配体物料明细：支持顶层/展开零件、排除压缩/包络/从BOM排除件、自定义属性与 CSV 导出。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        mode: { type: 'string', enum: ['top', 'parts'], description: 'top=只数顶层组件（默认）；parts=递归展开子装配，只计零件' },
        top: { type: 'boolean', description: '兼容旧参数：未给 mode 时，true=top、false=parts；已给 mode 时忽略' },
        group_by: { type: 'string', enum: ['file', 'config'], description: 'file=按文件聚合，config=文件+配置分别算，默认 file' },
        properties: {
          type: 'array',
          items: { type: 'string' },
          description: '要读的组件自定义属性名；不传则收集所有非空属性（配置特定值覆盖文件全局值）',
        },
        csv: { type: 'string', description: '导出 CSV 的路径（必须 .csv；写全量行，不受 limit 截断）' },
        overwrite: { type: 'boolean', description: 'CSV 已存在时是否覆盖，默认 false' },
        limit: { type: 'integer', description: '回包最多返回多少项（CSV 仍写全量），默认 1000，范围 1~5000' },
        includeExcluded: { type: 'boolean', description: '包含 ExcludeFromBOM 组件（默认 false 排除）' },
        includeSuppressed: { type: 'boolean', description: '包含压缩组件（默认 false 排除）' },
        includeEnvelope: { type: 'boolean', description: '包含包络组件（默认 false 排除）' },
        doc: { type: 'string', description: '目标装配文档；留空用当前活动文档' },
      },
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        const d = await call('bom', args, exec)
        const lines = [`${d.assembly}：${d.returnedCount ?? d.itemCount} / ${d.itemCount} 项 / ${d.instanceCount} 件（mode=${d.mode ?? 'top'}）`]
        if (d.leftOut) {
          const f = d.filters ?? {}
          const parts = []
          if (f.suppressed) parts.push(`压缩 ${f.suppressed}`)
          if (f.envelope) parts.push(`包络 ${f.envelope}`)
          if (f.excluded) parts.push(`排除 ${f.excluded}`)
          lines.push(`  已跳过 ${d.leftOut} 项：${parts.join('、') || d.leftOut}`)
        }
        for (const item of d.items ?? []) {
          let line = `  ${item.qty} × ${item.file}（${item.config || '?'}）`
          if (item.fixed) line += ` 固定 ${item.fixed}`
          const props = item.properties ?? {}
          const keys = Object.keys(props)
          if (keys.length) line += `；${keys.map((k) => `${k}=${props[k]}`).join('，')}`
          lines.push(line)
          if (item.propertiesNote) lines.push(`    （属性：${item.propertiesNote}）`)
        }
        if (!d.itemCount) lines.push('  空装配，没有可统计的组件')
        if (d.truncated) lines.push(`（只返回前 ${d.returnedCount} 项；传 limit 或看 CSV 全量）`)
        if (d.csv) lines.push(`CSV：${d.csv.path}（${d.csv.rows} 行，${d.csv.bytes} bytes）`)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })

  return [assembly, interference, bom]
}
