/**
 * 运动算例（Motion Study）工具 —— 暂时归在 core 装配域，不单开 motion 包。
 *
 * 对应 Python op：packages/core/py/ops_motion.py（action 同名透传）。
 * 实机口径（SolidWorks 2025 SP5.0）：
 *   - 动画要留在 SOLIDWORKS 自己的运动算例里，不用外部 GIF 代替。
 *   - rotary_motor 的 DirectionReference / Location / LoadReferences 都取转子
 *     自身圆柱面；rpm 由 op 换算成 rad/s 写入 ConstantSpeedMotor。
 *   - set_config 改时长 / 帧率 / 播放模式（normal|loop|reciprocate）/ 算例名，写后回读校验。
 *   - linear_motor 可给 profile_csv / profile_points 走 InterpolatedMotor + LoadSplineData；
 *     results / validate 支持 all_components、components、moving_components、stationary_components 多组件采样。
 *   - play 可带 calculate=true + from_start=true：重开文档后先重算再归零播放。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure } from './common.js'

function round(n, digits = 2) {
  const v = Number(n)
  if (!Number.isFinite(v)) return n
  return Number(v.toFixed(digits))
}

function fmtStudy(row) {
  if (!row) return '算例信息缺失'
  const parts = [
    `时长 ${row.durationSeconds ?? '?'} s`,
    `帧率 ${row.frameRate == null ? '?' : round(row.frameRate)} fps`,
    `播放模式 ${row.playModeName || (row.playMode ?? '?')}${row.playMode != null ? `(${row.playMode})` : ''}`,
    `马达 ${row.motorCount ?? 0}`,
    `当前时间 ${row.time ?? 0} s`,
  ]
  if (row.resultsOutOfDate === true) parts.push('结果已过期')
  if (row.resultsOutOfDate === false) parts.push('结果最新')
  return parts.join('，')
}

export function makeMotionTools({ call }) {
  const motion = defineTool({
    name: 'sw_forge_motion',
    description:
      'SOLIDWORKS 运动算例（Motion Study/装配动画）：列算例、新建算例、配置时长/帧率/循环/改名（set_config）、加旋转/恒速或插值线性/旋转马达、修改已有马达方向/转速/名称（set_motor）、计算、单/多组件采样结果（含带符号 rotationVectorDeg）、校验、播放/停止、导出 AVI。插值马达（线性/旋转）均支持 profile_csv/profile_points 数据点驱动与回转往复；动画留在 SOLIDWORKS 运动算例内，不用外部 GIF。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: {
          type: 'string',
          enum: [
            'list', 'create', 'set_config', 'rotary_motor', 'linear_motor', 'set_motor',
            'calculate', 'results', 'validate', 'play', 'stop', 'export_avi',
          ],
          description: '动作，默认 list：list=列出算例；create=新建；set_config=改时长/帧率/播放模式；rotary_motor/linear_motor=加马达；set_motor=修改已有马达方向/转速/名称（reverse/rpm/velocity/new_name）；calculate=计算；results=读结果与位姿采样（rotationVectorDeg 为带符号旋转向量）；validate=校验；play/stop=播放/停止；export_avi=导出视频',
        },
        doc: { type: 'string', description: '目标装配体文档标题或路径；必须显式提供' },
        study: { type: 'string', description: '目标运动算例名；省略取第一个/活动算例' },
        name: { type: 'string', description: 'create 时新算例名' },
        duration: { type: 'number', description: 'create/set_config 的算例时长（秒）' },
        duration_seconds: { type: 'number', description: 'duration 的别名（秒）' },
        frame_rate: { type: 'number', description: 'set_config：帧率 fps（1~10000 整数）' },
        fps: { type: 'number', description: 'frame_rate 的别名' },
        play_mode: {
          type: 'string',
          enum: ['normal', 'loop', 'reciprocate'],
          description: 'set_config：播放模式。normal=播一次（1），loop=循环播放（2），reciprocate=往复播放（3）',
        },
        loop: { type: 'boolean', description: 'set_config：true 等价 play_mode=loop，false 等价 normal' },
        new_name: { type: 'string', description: 'set_config：同时重命名算例；set_motor：重命名目标马达（写后回读校验）' },
        rename_to: { type: 'string', description: 'new_name 的别名' },
        motor_name: { type: 'string', description: 'rotary_motor/linear_motor/set_motor：马达特征名；set_motor 有多个马达时必填' },
        reset_time: { type: 'boolean', description: 'set_motor：修改后是否把算例当前时间归零，默认 true（避免中途姿态保存触发 SAVE_STATE_CHANGED）' },
        rotor_component: { type: 'string', description: 'rotary_motor：转子组件名（Name2 或零件名前缀）' },
        rotor_face: { type: 'object', description: 'rotary_motor：转子圆柱面选择谓词，默认 {kind:"cylinder",pick:"max_radius"}' },
        rotor_radius_mm: { type: 'number', description: 'rotary_motor：转子圆柱面半径（mm），与 rotor_face 二选一' },
        relative_component: { type: 'string', description: 'rotary_motor：可选相对参考件（仅作 RelativeComponent；方向/承载面仍取转子自身圆柱面）' },
        rpm: { type: 'number', description: 'rotary_motor：转速（rpm）；op 内部换算为 rad/s 写入 ConstantSpeedMotor；若给 profile_csv/profile_points 则忽略，改走插值马达' },
        reverse: { type: 'boolean', description: 'rotary_motor/linear_motor：反向，默认 false' },
        moving_component: { type: 'string', description: 'linear_motor：运动组件名' },
        direction_component: { type: 'string', description: 'linear_motor：方向参考组件名，默认同运动组件' },
        direction_face: { type: 'object', description: 'linear_motor：方向参考面谓词' },
        direction_radius_mm: { type: 'number', description: 'linear_motor：方向参考面半径（mm）' },
        load_face: { type: 'object', description: 'linear_motor：运动件载荷面谓词' },
        load_radius_mm: { type: 'number', description: 'linear_motor：运动件载荷面半径（mm）' },
        velocity: { type: 'number', description: 'linear_motor：恒速马达速度；若给 profile_csv/profile_points 则忽略，改走插值马达' },
        profile_csv: { type: 'string', description: 'linear_motor/rotary_motor：CSV 路径（两列：时间 s、线性位移 m 或角度 rad；可用 profile_csv_units 指定 mm/deg 并自动换算）' },
        profile_points: {
          type: 'array',
          description: 'linear_motor/rotary_motor：数据点数组 [[时间s, 位移或角度], ...]；线性默认 mm，旋转默认 deg（由 profile_units 指定）',
          items: { type: 'array', items: { type: 'number' }, minItems: 2, maxItems: 2 },
        },
        profile_units: { type: 'string', enum: ['mm', 'm', 'deg', 'rad'], description: 'profile_points 的单位（线性默认 mm，旋转默认 deg）；profile_csv 未给 profile_csv_units 时也用作回退单位' },
        profile_csv_units: { type: 'string', enum: ['m', 'mm', 'rad', 'deg'], description: 'profile_csv 的单位（线性默认 m，旋转默认 rad）' },
        drive_type: { type: 'string', enum: ['displacement', 'velocity', 'acceleration'], description: 'linear_motor/rotary_motor 插值马达驱动类型，默认 displacement' },
        interpolation: { type: 'string', enum: ['akima', 'cubic'], description: 'linear_motor/rotary_motor 插值方式，默认 akima' },
        component: { type: 'string', description: 'results/validate：要采样的单个组件名' },
        components: { type: 'array', items: { type: 'string' }, description: 'results/validate：要采样的组件名列表' },
        all_components: { type: 'boolean', description: 'results/validate：采样全部顶层组件（用于刚性组同步/固定件校验）' },
        moving_components: { type: 'array', items: { type: 'string' }, description: 'validate：要求全部观察到运动的组件列表' },
        stationary_components: { type: 'array', items: { type: 'string' }, description: 'validate：要求保持静止的组件列表' },
        stationary_tolerance_mm: { type: 'number', description: 'validate：静止组件允许的最大位移，默认 0.01 mm' },
        stationary_tolerance_deg: { type: 'number', description: 'validate：静止组件允许的最大转角，默认 0.05°' },
        times: { type: 'array', items: { type: 'number' }, description: 'results：采样时刻列表（秒）' },
        sample_times: { type: 'array', items: { type: 'number' }, description: 'times 的别名' },
        include_vectors: { type: 'boolean', description: 'results：附带 GetAngularVelocity/GetEulerAngles 等向量（本机常为 0，仅参考）' },
        include_matrix: { type: 'boolean', description: 'results：采样行附带完整变换矩阵' },
        play: { type: 'boolean', description: 'calculate：计算完是否接着播放，默认 false' },
        from_start: { type: 'boolean', description: 'play：是否先 SetTime(0) 再播放，默认 false' },
        calculate: { type: 'boolean', description: 'play：播放前先 Calculate 一次，默认 false（重开文档后建议 true）' },
        expected_study_type: { type: 'integer', description: 'validate：期望的 StudyType（1=Animation）' },
        min_duration_seconds: { type: 'number', description: 'validate：最短时长要求（秒）' },
        min_motors: { type: 'integer', description: 'validate：最少马达数' },
        require_results: { type: 'boolean', description: 'validate：要求计算结果存在且未过期' },
        require_motion: { type: 'boolean', description: 'validate：配合 component / moving_components 要求采样到实际运动' },
        output: { type: 'string', description: 'export_avi：输出文件路径' },
        overwrite: { type: 'boolean', description: 'export_avi：是否覆盖已有文件' },
      },
    },
    output: textOnly,
    timeoutMs: 240_000,
    async execute(args, exec) {
      try {
        const d = await call('motion', args, exec)
        if (d.action === 'list') {
          const lines = [`装配体 ${d.assembly}: ${d.studyCount} 个运动算例`]
          for (const s of d.studies ?? []) {
            lines.push(s.available
              ? `  - ${s.name}：${fmtStudy(s)}${s.active ? '（活动）' : ''}`
              : `  - ${s.name}：不可用（${s.error || '未知原因'}）`)
          }
          if (!d.studyCount) lines.push('  还没有运动算例：先用 action=create 新建')
          if (d.motionTypeLibraryError) lines.push(`类型库：${d.motionTypeLibraryError}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'create') {
          return {
            text: [
              `已新建运动算例 ${d.newStudy}（共 ${(d.studiesAfter ?? []).length} 个）`,
              `  ${fmtStudy(d.study)}`,
            ].join('\n'),
          }
        }
        if (d.action === 'set_config') {
          const a = d.applied ?? {}
          const bits = []
          if (a.durationSeconds != null) bits.push(`时长 ${a.durationSeconds} s`)
          if (a.frameRate != null) bits.push(`帧率 ${a.frameRate} fps`)
          if (a.playMode != null) bits.push(`播放模式 ${a.playModeName}(${a.playMode})`)
          if (a.name) bits.push(`名称 ${a.name}`)
          return {
            text: [
              `运动算例 ${d.study?.name || args.study || ''} 配置已更新并回读一致：${bits.join('，')}`,
              `  当前状态：${fmtStudy(d.study)}`,
            ].join('\n'),
          }
        }
        if (d.action === 'rotary_motor' || d.action === 'linear_motor') {
          const lines = [
            `已创建${d.action === 'rotary_motor' ? '旋转' : '线性'}马达：${d.motorName || '(未命名)'}（${d.motorTypeName || '?'}）`,
          ]
          if (d.action === 'rotary_motor') {
            if (d.driveMode === 'interpolated') {
              lines.push(`  转子 ${d.rotorComponent || '?'}，插值旋转驱动 ${d.driveTypeName || '?'}/${d.interpolation || '?'}，数据点 ${d.profilePointCount ?? '?'} 个，时间范围 ${(d.profileTimeRangeSeconds ?? []).join('~')} s，单位 ${d.profileUnits || '?'}${d.reverse ? '，反向' : ''}`)
              if (d.profileEndpointsDeg?.length) lines.push(`  首末角度：${d.profileEndpointsDeg.map((p) => `${p[0]}s→${p[1]}°`).join('，')}`)
              if (d.profileCsv) lines.push(`  样条 CSV：${d.profileCsv}`)
              if (d.suggestedDurationSeconds != null) lines.push(`  建议算例时长：${d.suggestedDurationSeconds} s（请用 set_config 写入后再 calculate）`)
            } else {
              lines.push(`  转子 ${d.rotorComponent || '?'}，转速 ${d.rpm} rpm（写入 ${d.speedRadPerSec} rad/s）${d.reverse ? '，反向' : ''}`)
            }
            if (d.shaftComponent) lines.push(`  相对参考件 ${d.shaftComponent}`)
            if (d.note) lines.push(`  ${d.note}`)
          } else if (d.driveMode === 'interpolated') {
            lines.push(`  运动件 ${d.movingComponent || '?'}，参考 ${d.directionComponent || '?'}，插值驱动 ${d.driveTypeName || '?'}/${d.interpolation || '?'}，数据点 ${d.profilePointCount ?? '?'} 个，时间范围 ${(d.profileTimeRangeSeconds ?? []).join('~')} s${d.reverse ? '，反向' : ''}`)
            if (d.profileCsv) lines.push(`  样条 CSV：${d.profileCsv}`)
            if (d.suggestedDurationSeconds != null) lines.push(`  建议算例时长：${d.suggestedDurationSeconds} s（请用 set_config 写入后再 calculate）`)
            if (d.note) lines.push(`  ${d.note}`)
          } else {
            lines.push(`  运动件 ${d.movingComponent || '?'}，参考 ${d.directionComponent || '?'}，速度 ${d.velocity}${d.reverse ? '，反向' : ''}`)
            if (d.note) lines.push(`  ${d.note}`)
          }
          lines.push(`  算例 ${d.study?.name || ''}：${fmtStudy(d.study)}`)
          if (d.locationError) lines.push(`  Location 写入警告：${d.locationError}`)
          if (d.renameError) lines.push(`  改名警告：${d.renameError}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'set_motor') {
          const b = d.before ?? {}
          const a = d.after ?? {}
          const bits = []
          if (d.fieldsChanged?.includes('reverse')) bits.push(`反向 ${b.reverse ? 'true' : 'false'} → ${a.reverse ? 'true' : 'false'}`)
          if (d.fieldsChanged?.includes('velocity')) {
            bits.push(d.isRotary
              ? `转速 ${b.rpm ?? '?'} → ${a.rpm ?? '?'} rpm（${a.velocity ?? '?'} rad/s）`
              : `速度 ${b.velocity ?? '?'} → ${a.velocity ?? '?'}`)
          }
          if (d.fieldsChanged?.includes('name')) bits.push(`改名 ${d.previousName || '?'} → ${d.motorName || '?'}`)
          const lines = [
            `马达 ${d.motorName || '(未命名)'} 已更新并回读一致：${bits.join('，') || '无变化'}`,
            `  当前反向=${a.reverse}，速度=${a.velocity}${d.isRotary ? ` rad/s（${a.rpm} rpm）` : ''}，时间=${d.timeAfter ?? '?'} s`,
            `  ${fmtStudy(d.study)}`,
          ]
          if (d.note) lines.push(`  ${d.note}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'calculate') {
          return {
            text: [
              `运动算例 ${d.study?.name || ''} 计算完成（${d.elapsedSeconds ?? '?'} s）${d.playing ? '，正在播放' : ''}`,
              `  ${fmtStudy(d.study)}`,
            ].join('\n'),
          }
        }
        if (d.action === 'results') {
          const lines = [`运动算例 ${d.study?.name || ''}：${fmtStudy(d.study)}`]
          const ev = d.evidence
          if (d.componentsEvidence?.length) {
            lines.push(`多组件采样：${ev?.componentCount ?? d.componentsEvidence.length} 个组件，运动 ${ev?.movedComponents?.length ?? 0} 个，静止 ${ev?.stationaryComponents?.length ?? 0} 个`)
            for (const item of d.componentsEvidence) {
              const vec = item.maxRotationVectorDeg?.length ? `，旋转向量 [${item.maxRotationVectorDeg.join(', ')}]°` : ''
              lines.push(`  - ${item.component}：最大转角 ${item.maxRotationDeg ?? '?'}°${vec}，最大位移 ${item.maxTranslationMm ?? '?'} mm，${item.moved ? '有运动' : '未观察到运动'}`)
            }
          } else if (ev) {
            lines.push(`组件 ${ev.component || d.component || '?'}：最大转角 ${ev.maxRotationDeg ?? '?'}°，最大位移 ${ev.maxTranslationMm ?? '?'} mm，${ev.moved ? '观察到运动' : '未观察到运动'}`)
            for (const s of ev.samples ?? []) {
              const vec = s.rotationVectorDeg?.length ? `，旋转向量 [${s.rotationVectorDeg.join(', ')}]°` : ''
              lines.push(`  t=${s.time} s：转角 ${s.rotationFromStartDeg}°${vec}，位移 ${s.translationFromStartMm} mm`)
            }
          }
          if (d.vectorNote) lines.push(d.vectorNote)
          return { text: lines.join('\n') }
        }
        if (d.action === 'validate') {
          const lines = [`运动算例校验：${d.status === 'pass' ? '通过' : '未通过'}（匹配 ${(d.matchedStudies ?? []).join('、') || '无'}）`]
          for (const c of d.checks ?? []) {
            lines.push(`  - [${c.passed ? 'OK' : 'NG'}] ${c.id || 'check'}：${c.message || ''}`)
          }
          if ((d.issues ?? []).length) lines.push(`问题：${d.issues.join('；')}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'play') {
          return {
            text: `运动算例 ${d.study} 播放状态：${d.playing ? '正在播放' : '未播放'}` +
              `${d.fromStart ? '（已先归零到 0 s）' : ''}` +
              `${d.recalculated === true ? '（播放前已重算）' : ''}` +
              `${d.recalculated === false ? '（播放前重算失败）' : ''}`,
          }
        }
        if (d.action === 'stop') {
          return { text: `运动算例 ${d.study} 已停止（playing=${d.playing}）` }
        }
        if (d.action === 'export_avi') {
          const lines = [
            `导出 AVI：${d.saved && d.exists ? '成功' : '未产出'}（${d.path || '?'}，${d.size ?? 0} bytes，耗时 ${d.elapsedSeconds ?? '?'} s）`,
          ]
          if (d.message) lines.push(d.message)
          return { text: lines.join('\n') }
        }
        return { text: JSON.stringify(d) }
      } catch (error) {
        return failure(error)
      }
    },
  })

  return [motion]
}