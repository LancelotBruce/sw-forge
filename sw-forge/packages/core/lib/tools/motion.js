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
    `负载 ${row.loadFeatureCount ?? 0}`,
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
      'SOLIDWORKS 运动算例（Motion Study/装配动画）：列算例、新建算例、切换 Animation/Basic Motion/Motion Analysis（set_study_type 或 create.analysis=true）、配置时长/帧率/循环/改名（set_config）、加运动负载（gravity 重力、force 恒力、torque 恒扭矩、spring 线性弹簧、damper 线性阻尼、contact 三维接触、loads 列表；均要求 Motion Analysis StudyType=4）、修改/删除已有负载（set_load/delete_load：按 load_name 指定，set_load 只写传入字段并支持 new_name 改名；弹簧/阻尼改端点需同时给 component+component2，接触改组件需给完整 components 或 component+component2；delete_load 用 Select2+EditDelete 并回读确认消失）、加旋转/线性马达（motion_mode=constant 恒速、distance 距离、oscillating 振荡、interpolated 插值数据曲线）、修改已有马达方向/转速/名称/距离与振荡参数及模式切换（set_motor）、计算、单/多组件采样结果、校验、播放/停止、导出 AVI、结果矩阵回放抓帧（capture_frames）、H.264 MP4 导出（export_video）、由分段轨迹生成同步双马达数据曲线（build_profiles，无需 SW）。重力：gravity_axis 支持 +x/-x/+y/-y/+z/-z（默认 -z），strength 单位 m/s² 默认 9.80665，reverse 翻转方向；force/torque：component + load_face/load_radius_mm，force_n 单位 N、torque_nm 单位 N·m，负值或 reverse 翻转；线性弹簧：component + component2 两端组件，默认端点面 plane/max_z 与 plane/min_z，spring_constant_n_per_m 单位 N/m，free_length_mm/coil_diameter_mm/wire_diameter_mm 单位 mm，number_of_coils 正整数，可选 has_damper + damping_ns_per_m；线性阻尼：component + component2，damping_ns_per_m 单位 N·s/m，exponent 默认 1；三维接触：components 组件名数组（或 contact_components/component+component2），friction_option 默认 full（off/full/dynamic），static_friction/dynamic_friction 默认 0.3/0.25，static_friction_velocity/dynamic_friction_velocity 默认 0.001，restitution（0~1，提供即启用恢复系数），可选 specify_material=false + stiffness/penetration/max_damping/contact_exponent 自定义接触材料参数；负载列表按 typeName 分类（GetNumOfExternalForces 在 SW2025 对负载恒为 0）。set_load 仅修改传入字段并做写后回读：gravity 支持 strength/gravity_axis/reverse；force/torque 支持 force_n|torque_nm、component/load_face、direction_*/reverse；spring 支持刚度/自由长度/线圈/圈数/内阻尼/端点；damper 支持阻尼/指数/端点；contact 支持组件/摩擦/恢复/材料参数；改端点或组件需提供完整定义。距离/振荡马达支持旋转与线性：旋转位移用 displacement_deg（内部换算 rad），线性位移用 displacement_mm（内部换算 m）；SW2025 实测 DistanceMotor/OscillatingMotor 原生按 rad/m 生效，振荡波形为 0→位移→0 且无相位 API。set_motor 修改 distance 参数需显式重传 位移+start_time+move_duration，修改 oscillating 需显式重传 位移+frequency_hz（定义对象不能可靠回读旧数值）；可用 motion_mode=constant/distance/oscillating 切换，interpolated 仅支持创建。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: {
          type: 'string',
          enum: [
            'list', 'create', 'set_study_type', 'set_config', 'gravity', 'force', 'torque', 'spring', 'damper', 'contact', 'set_load', 'delete_load', 'loads',
            'rotary_motor', 'linear_motor', 'set_motor',
            'calculate', 'results', 'validate', 'play', 'stop', 'export_avi',
            'capture_frames', 'export_video', 'build_profiles',
          ],
          description: '动作，默认 list：list=列出算例；create=新建；set_study_type=切换算例类型；set_config=改时长/帧率/播放模式；gravity=加重力；force=加恒力；torque=加恒扭矩；spring=加线性弹簧；damper=加线性阻尼；contact=加三维接触（AEM3DContact，需 Motion Analysis）；set_load=修改已有运动负载（只改传入字段，可 new_name 改名）；delete_load=删除已有运动负载（Select2+EditDelete，回读确认）；loads=按 typeName 列出各算例负载；rotary_motor/linear_motor=加马达；set_motor=修改已有马达（reverse/rpm/velocity/new_name，或 motion_mode+位移/时间/频率参数，可切换 constant/distance/oscillating）；calculate=计算；results=读结果与位姿采样；validate=校验；play/stop=播放/停止；export_avi=原生 AVI（本机恒失败）；capture_frames=按结果矩阵回放并固定相机抓帧；export_video=抓帧/复用帧并编码 H.264 MP4；build_profiles=按分段 z/theta 轨迹生成同步旋转+线性两列 CSV 与 expected.json',
        },
        doc: { type: 'string', description: '目标装配体文档标题或路径；除 build_profiles 外必须显式提供' },
        study: { type: 'string', description: '目标运动算例名；省略取第一个/活动算例' },
        name: { type: 'string', description: 'create 时新算例名' },
        duration: { type: 'number', description: 'create/set_config 的算例时长（秒）；rotary_motor/linear_motor distance 模式未给 move_duration 时也作为位移持续时长回退；set_motor 修改 distance 时可作为 move_duration 的显式别名' },
        duration_seconds: { type: 'number', description: 'duration 的别名（秒）' },
        analysis: { type: 'boolean', description: 'create：true 等价 study_type=motion_analysis（先显式 LoadAddIn cmotionsw.dll 再写 StudyType=4）' },
        motion_analysis: { type: 'boolean', description: 'analysis 的别名' },
        basic_motion: { type: 'boolean', description: 'create：true 等价 study_type=basic_motion（StudyType=2）' },
        study_type: { type: 'string', enum: ['animation', 'basic_motion', 'motion_analysis', '1', '2', '4'], description: 'create/set_study_type：目标算例类型' },
        motion_addin_path: { type: 'string', description: 'list/loads/create/gravity/force/torque/spring/damper/contact/set_load/delete_load/set_study_type：cmotionsw.dll 显式路径（可选）；list/loads 会自动确保 Motion 插件已加载' },
        gravity_axis: { type: 'string', enum: ['x', 'y', 'z', '+x', '-x', '+y', '-y', '+z', '-z'], description: 'gravity：重力轴，默认 -z（标准 -Z 重力）；裸 x/y/z 表示正向，带 +/- 表示方向；reverse=true 再翻转一次' },
        strength: { type: 'number', description: 'gravity：重力加速度（m/s²），默认 9.80665，必须 > 0' },
        gravity_strength: { type: 'number', description: 'strength 的别名（m/s²）' },
        force_n: { type: 'number', description: 'force：恒力大小（N），不能为 0；负值等价于取绝对值并反向' },
        torque_nm: { type: 'number', description: 'torque：恒扭矩大小（N·m），不能为 0；负值等价于取绝对值并反向' },
        load_name: { type: 'string', description: 'gravity/force/torque/spring/damper/contact：创建时的负载特征名（写后回读；也可用 feature_name/name）；set_load/delete_load：要修改/删除的已有负载名（多个负载时必填；可用 target_load/target_name）' },
        load_kind: { type: 'string', enum: ['gravity', 'force', 'torque', 'spring', 'damper', 'contact'], description: 'set_load/delete_load：可选负载类型校验；与实际 typeName 不符会报 LOAD_KIND_MISMATCH' },
        spring_constant_n_per_m: { type: 'number', description: 'spring：弹簧刚度 k（N/m），必须 > 0；也可用 spring_constant（同 N/m）' },
        spring_constant: { type: 'number', description: 'spring：spring_constant_n_per_m 的别名（N/m）' },
        free_length_mm: { type: 'number', description: 'spring：自由长度（mm），默认 0；小于端点初始间距时产生拉力' },
        coil_diameter_mm: { type: 'number', description: 'spring：线圈直径（mm），默认 10；仅影响弹簧几何显示与合法性，不影响刚度' },
        wire_diameter_mm: { type: 'number', description: 'spring：钢丝直径（mm），默认 1，必须小于 coil_diameter_mm' },
        number_of_coils: { type: 'integer', description: 'spring：线圈圈数（正整数，默认 5）' },
        has_damper: { type: 'boolean', description: 'spring：是否启用弹簧内置阻尼，默认 false；省略时若给了 damping_ns_per_m 则自动 true' },
        damping_ns_per_m: { type: 'number', description: 'damper：阻尼系数 b（N·s/m），必须 > 0；spring：has_damper=true 时的内置阻尼（N·s/m）' },
        damping_constant: { type: 'number', description: 'damping_ns_per_m 的别名（N·s/m）' },
        exponent: { type: 'integer', description: 'damper：阻尼力指数，默认 1（线性阻尼）；必须为正整数（SW2025 只接受整数，写入 1.5 回读为 2）' },
        component2: { type: 'string', description: 'spring/damper：端点2组件名（与 component 组成两端；也可用 end2_component）' },
        end2_component: { type: 'string', description: 'component2 的别名；spring/damper 端点2组件名' },
        end1_face: { type: 'object', description: 'spring/damper：端点1参考面谓词，默认 {kind:"plane",pick:"max_z"}；也可用 face1/load_face' },
        end2_face: { type: 'object', description: 'spring/damper：端点2参考面谓词，默认 {kind:"plane",pick:"min_z"}；也可用 face2' },
        end1_radius_mm: { type: 'number', description: 'spring/damper：端点1参考面半径（mm），与 end1_face 二选一' },
        end2_radius_mm: { type: 'number', description: 'spring/damper：端点2参考面半径（mm），与 end2_face 二选一' },
        contact_components: { type: 'array', items: { type: 'string' }, description: 'contact：参与三维接触的组件名数组（>=1，通常 >=2；也可用 components，或 component+component2 简写）' },
        friction_option: { type: 'string', enum: ['off', 'full', 'dynamic', '0', '1', '2'], description: 'contact：摩擦模式，默认 full（full=静/动摩擦，dynamic=仅动摩擦，off=关闭摩擦；对应 FrictionOption 0/1/2）' },
        static_friction: { type: 'number', description: 'contact：静摩擦系数，默认 0.3，不能为负' },
        dynamic_friction: { type: 'number', description: 'contact：动摩擦系数，默认 0.25，不能为负' },
        static_friction_velocity: { type: 'number', description: 'contact：静摩擦临界速度，默认 0.001，不能为负' },
        dynamic_friction_velocity: { type: 'number', description: 'contact：动摩擦临界速度，默认 0.001，不能为负' },
        use_restitution: { type: 'boolean', description: 'contact：是否启用恢复系数，默认 false；省略时若给了 restitution 则自动 true' },
        restitution: { type: 'number', description: 'contact：恢复系数（0~1，默认 0.5），提供时自动启用 use_restitution' },
        specify_material: { type: 'boolean', description: 'contact：是否使用 SolidWorks 接触材料默认参数，默认 true；提供 stiffness/penetration/max_damping/contact_exponent 时自动 false' },
        stiffness: { type: 'number', description: 'contact：自定义接触刚度（API 原生单位，需 specify_material=false），不能为负' },
        penetration: { type: 'number', description: 'contact：自定义允许穿透量（API 原生单位，需 specify_material=false），不能为负' },
        max_damping: { type: 'number', description: 'contact：自定义最大接触阻尼（API 原生单位，需 specify_material=false），不能为负' },
        contact_exponent: { type: 'number', description: 'contact：自定义接触力指数（需 specify_material=false），必须 > 0' },
        reverse: { type: 'boolean', description: 'gravity/force/torque/spring/rotary_motor/linear_motor：反向，默认 false；gravity 与 gravity_axis 的符号叠加翻转，force/torque 与负值输入叠加翻转，spring 写入 ReverseDirection；set_load：只给 reverse（无 gravity_axis/force_n 时）写入最终 ReverseDirection（true=沿轴反方向）' },
        frame_rate: { type: 'number', description: 'set_config：帧率 fps（1~10000 整数；Motion Analysis 不支持 SetFrameRate，可改用 duration/play_mode）' },
        fps: { type: 'number', description: 'frame_rate 的别名；capture_frames/export_video 的采样与编码帧率（默认 25）' },
        play_mode: {
          type: 'string',
          enum: ['normal', 'loop', 'reciprocate'],
          description: 'set_config：播放模式。normal=播一次（1），loop=循环播放（2），reciprocate=往复播放（3）',
        },
        loop: { type: 'boolean', description: 'set_config：true 等价 play_mode=loop，false 等价 normal' },
        new_name: { type: 'string', description: 'set_config：同时重命名算例；set_motor：重命名目标马达（写后回读校验）；set_load：重命名目标负载（写后回读校验）' },
        rename_to: { type: 'string', description: 'new_name 的别名' },
        motor_name: { type: 'string', description: 'rotary_motor/linear_motor/set_motor：马达特征名；set_motor 有多个马达时必填' },
        reset_time: { type: 'boolean', description: 'set_motor/set_load/gravity/force/torque/spring/damper/contact：修改或创建后是否把算例当前时间归零，默认 true（避免中途姿态保存触发 SAVE_STATE_CHANGED）' },
        rotor_component: { type: 'string', description: 'rotary_motor：转子组件名（Name2 或零件名前缀）' },
        rotor_face: { type: 'object', description: 'rotary_motor：转子圆柱面选择谓词，默认 {kind:"cylinder",pick:"max_radius"}' },
        rotor_radius_mm: { type: 'number', description: 'rotary_motor：转子圆柱面半径（mm），与 rotor_face 二选一' },
        relative_component: { type: 'string', description: 'rotary_motor：可选相对参考件（仅作 RelativeComponent；方向/承载面仍取转子自身圆柱面）' },
        rpm: { type: 'number', description: 'rotary_motor：恒速模式转速（rpm）；op 内部换算为 rad/s 写入 ConstantSpeedMotor；motion_mode=distance/oscillating 时忽略；set_motor：修改/切换旋转恒速转速（切换 constant 时必填）' },
        moving_component: { type: 'string', description: 'linear_motor：运动组件名；force/torque：受力组件名（component 的别名）；spring/damper：端点1组件名别名' },
        direction_component: { type: 'string', description: 'linear_motor：方向参考组件名，默认同运动组件；force：可选方向参考组件名，默认同受力组件' },
        direction_face: { type: 'object', description: 'linear_motor：方向参考面谓词；force：可选方向参考面谓词' },
        direction_radius_mm: { type: 'number', description: 'linear_motor：方向参考面半径（mm）；force：可选方向参考面半径（mm）' },
        load_face: { type: 'object', description: 'linear_motor：运动件载荷面谓词（默认圆柱 max_radius）；force：受力作用面谓词（默认平面 max_z）；torque：扭矩作用面谓词（默认圆柱 max_radius）' },
        load_radius_mm: { type: 'number', description: 'linear_motor：运动件载荷面半径（mm）；force/torque：载荷面半径（mm）' },
        velocity: { type: 'number', description: 'linear_motor：恒速模式速度；若给 profile_csv/profile_points 或 motion_mode=distance/oscillating 则忽略；set_motor：修改/切换线性恒速速度（切换 constant 时必填）' },
        motion_mode: { type: 'string', enum: ['constant', 'distance', 'oscillating', 'interpolated'], description: 'rotary_motor/linear_motor/set_motor 驱动模式：constant=恒速（默认），distance=DistanceMotor 定距（需位移/start_time/时长），oscillating=OscillatingMotor 振荡（需位移/frequency_hz），interpolated=数据点插值（需 profile_csv/profile_points，仅创建支持）。set_motor 中可省略以沿用当前 distance/oscillating 模式，也可显式传目标模式做切换；修改或切换 distance/oscillating 必须显式重传该模式完整参数' },
        displacement_deg: { type: 'number', description: 'rotary_motor/set_motor：distance/oscillating 位移（度）；op 内部换算为 rad 写入原生 API（SW2025 实测 API 按 rad 生效）；set_motor 修改/切换时必填' },
        displacement_mm: { type: 'number', description: 'linear_motor/set_motor：distance/oscillating 位移（mm）；op 内部换算为 m 写入原生 API（SW2025 实测 API 按 m 生效，0.05 m = 50 mm）；set_motor 修改/切换时必填' },
        move_duration: { type: 'number', description: 'rotary_motor/linear_motor distance 模式：位移持续时长（秒，>0）；创建省略时回退到 duration，或“算例时长 - start_time”；set_motor 修改 distance 时必填' },
        frequency_hz: { type: 'number', description: 'rotary_motor/linear_motor oscillating 模式：振荡频率 Hz，默认 1.0；波形 0→位移→0，周期 1/f；set_motor 修改/切换 oscillating 时必填' },
        phase_shift_deg: { type: 'number', description: 'oscillating 相位（度）；SW2025 原生 OscillatingMotor 无相位 API，仅接受省略或 0，非 0 会明确报错（错相请用 profile 插值曲线）；set_motor 同样适用' },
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
        component: { type: 'string', description: 'results/validate/capture_frames/export_video：采样或回放的目标组件名（承载刚性组运动的主件/子装配）；force/torque：受力/受扭矩组件名；spring/damper：端点1组件名；contact：组件1（与 component2 简写；推荐用 components/contact_components）' },
        components: { type: 'array', items: { type: 'string' }, description: 'results/validate：要采样的组件名列表；contact：参与三维接触的组件名数组（>=1，通常 >=2，优先于 contact_components）' },
        all_components: { type: 'boolean', description: 'results/validate：采样全部顶层组件（用于刚性组同步/固定件校验）' },
        moving_components: { type: 'array', items: { type: 'string' }, description: 'validate：要求全部观察到运动的组件列表' },
        stationary_components: { type: 'array', items: { type: 'string' }, description: 'validate：要求保持静止的组件列表' },
        stationary_tolerance_mm: { type: 'number', description: 'validate：静止组件允许的最大位移，默认 0.01 mm' },
        stationary_tolerance_deg: { type: 'number', description: 'validate：静止组件允许的最大转角，默认 0.05°' },
        times: { type: 'array', items: { type: 'number' }, description: 'results：采样时刻列表（秒）' },
        sample_times: { type: 'array', items: { type: 'number' }, description: 'times 的别名' },
        include_vectors: { type: 'boolean', description: 'results：附带 GetAngularVelocity/GetEulerAngles 等向量（本机常为 0，仅参考）' },
        include_matrix: { type: 'boolean', description: 'results：采样行附带完整变换矩阵' },
        out_dir: { type: 'string', description: 'capture_frames/export_video/build_profiles：帧输出目录或 profile 输出目录' },
        frames_dir: { type: 'string', description: 'capture_frames/export_video：帧序列目录（export_video 省略时取 <输出名>_frames）' },
        pattern: { type: 'string', description: 'capture_frames/export_video：帧文件名模板，默认 frame_%04d.png（支持 png/bmp/jpg）' },
        view: { type: 'string', description: 'capture_frames：固定视角，默认 iso（可用 iso/front/back/left/right/top/bottom/trimetric/dimetric 或 *Isometric）' },
        zoom: { type: 'number', description: 'capture_frames：ViewZoomtofit2 后统一缩放系数，默认 1.0' },
        fit: { type: 'boolean', description: 'capture_frames：是否先 ViewZoomtofit2，默认 true' },
        aim_time: { type: 'number', description: 'capture_frames：取景中心时刻（秒），默认取采样中位帧' },
        start_time: { type: 'number', description: 'capture_frames：起始时间（秒），默认 0；rotary_motor/linear_motor/set_motor distance 模式：位移开始时间（秒），创建默认 0，set_motor 修改时必填' },
        end_time: { type: 'number', description: 'capture_frames：结束时间，默认算例时长' },
        width: { type: 'integer', description: 'capture_frames：抓帧宽度，默认 1600' },
        height: { type: 'integer', description: 'capture_frames：抓帧高度，默认 900' },
        settle_sec: { type: 'number', description: 'capture_frames：每帧位姿写入后等待秒数，默认 0.035' },
        ffmpeg: { type: 'string', description: 'export_video：ffmpeg 可执行文件路径（也可用环境变量 SW_FORGE_FFMPEG）' },
        crf: { type: 'number', description: 'export_video：libx264 CRF，默认 18' },
        preset: { type: 'string', description: 'export_video：libx264 preset，默认 slow' },
        recapture: { type: 'boolean', description: 'export_video：已有帧也重新抓帧，默认 false（已有帧默认直接复用）' },
        start_number: { type: 'integer', description: 'export_video：帧序列起始编号，默认 0' },
        encode_timeout: { type: 'number', description: 'export_video：ffmpeg 超时秒数，默认 600' },
        segments: {
          type: 'array',
          description: 'build_profiles：分段轨迹 [{name,zStartMm,zEndMm,thetaStartDeg,thetaEndDeg,radiusMm}]，按顺序以弧长为权重（含半径与转角时按螺旋弧长）',
          items: { type: 'object' },
        },
        radius_mm: { type: 'number', description: 'build_profiles：未在 segment 内给 radiusMm 时的默认半径（mm）' },
        duration_s: { type: 'number', description: 'build_profiles：总时长（秒）' },
        dt_s: { type: 'number', description: 'build_profiles：时间步长（秒），默认 0.025' },
        up_s: { type: 'number', description: 'build_profiles：去程/上升时长（秒）' },
        hold_end_s: { type: 'number', description: 'build_profiles：到终点后停顿（秒）' },
        down_s: { type: 'number', description: 'build_profiles：回程/下降时长（秒）' },
        hold_start_s: { type: 'number', description: 'build_profiles：回起点后停顿（秒）' },
        one_way: { type: 'boolean', description: 'build_profiles：true=单程，false（默认）=平滑往返' },
        rotary_csv: { type: 'string', description: 'build_profiles：旋转曲线输出 CSV（两列 时间s+角度rad）' },
        linear_csv: { type: 'string', description: 'build_profiles：线性曲线输出 CSV（两列 时间s+位移m）' },
        expected_json: { type: 'string', description: 'build_profiles：期望值/元数据 JSON 输出路径' },
        check_times: { type: 'array', items: { type: 'number' }, description: 'build_profiles：校验采样时刻列表（秒）' },
        play: { type: 'boolean', description: 'calculate：计算完是否接着播放，默认 false' },
        from_start: { type: 'boolean', description: 'play：是否先 SetTime(0) 再播放，默认 false' },
        calculate: { type: 'boolean', description: 'play：播放前先 Calculate 一次，默认 false（重开文档后建议 true）' },
        expected_study_type: { type: 'integer', description: 'validate：期望的 StudyType（1=Animation / 2=Basic Motion / 4=Motion Analysis）' },
        min_duration_seconds: { type: 'number', description: 'validate：最短时长要求（秒）' },
        min_motors: { type: 'integer', description: 'validate：最少马达数' },
        require_results: { type: 'boolean', description: 'validate：要求计算结果存在且未过期' },
        require_motion: { type: 'boolean', description: 'validate：配合 component / moving_components 要求采样到实际运动' },
        output: { type: 'string', description: 'export_avi/export_video：输出文件路径（export_video 为 .mp4）' },
        overwrite: { type: 'boolean', description: 'export_avi/export_video/capture_frames/build_profiles：是否覆盖已有文件' },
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
          if (d.motionAddin && d.motionAddinLoaded === false) lines.push(`Motion 插件：${d.motionAddin.error || ('LoadAddIn 返回 ' + d.motionAddin.returnCode)}`)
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
        if (d.action === 'set_study_type') {
          return {
            text: [
              `运动算例 ${d.studyName || d.study?.name || ''} 类型已切换：${d.requestedStudyTypeName}（${d.requestedStudyType}），回读 StudyType=${d.study?.studyType ?? d.studyTypeAfter ?? '?'}`,
              `  ${fmtStudy(d.study)}`,
            ].join('\n'),
          }
        }
        if (d.action === 'build_profiles') {
          const lines = [
            `双马达曲线已生成：${d.points} 点，时长 ${d.durationS} s，dt=${d.dtS} s，总弧长 ${d.totalArcLengthMm} mm`,
            `  旋转 CSV（time_s, angle_rad）：${d.rotaryCsv}`,
            `  线性 CSV（time_s, z_m）：${d.linearCsv}`,
            `  期望值 JSON：${d.expectedJson}`,
            `  z 范围 ${(d.zRangeMm ?? []).join(' ~ ')} mm；角度范围 ${(d.thetaRangeDeg ?? []).join(' ~ ')}°`,
          ]
          if ((d.checks ?? []).length) {
            lines.push(`  检查点：${d.checks.map((c) => `t=${c.time}s→z=${c.zMm}mm,θ=${c.thetaDeg}°`).join('；')}`)
          }
          return { text: lines.join('\n') }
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
        if (d.action === 'gravity') {
          const lines = [
            `已创建重力负载：${d.loadName || '(未命名)'}（${d.loadTypeName || '?'}）`,
            `  方向 ${d.gravityAxis || '?'}（Axis=${d.axisIndex ?? '?'}，ReverseDirection=${d.reverse ? 'true' : 'false'}），强度 ${d.strength ?? '?'} m/s²`,
            `  算例 ${d.study?.name || ''}：${fmtStudy(d.study)}`,
          ]
          if (d.renameError) lines.push(`  改名警告：${d.renameError}`)
          if (d.createReturnedMismatch) lines.push('  注意：CreateFeature 返回值与新增特征不一致，已按特征差集接管新特征')
          return { text: lines.join('\n') }
        }
        if (d.action === 'force' || d.action === 'torque') {
          const isForce = d.action === 'force'
          const magnitude = isForce ? d.forceN : d.torqueNm
          const unit = isForce ? 'N' : 'N·m'
          const lines = [
            `已创建${isForce ? '恒力' : '恒扭矩'}负载：${d.loadName || '(未命名)'}（${d.loadTypeName || '?'}）`,
            `  组件 ${d.component || '?'}，${isForce ? '受力面' : '作用面'} ${JSON.stringify(d.loadFace || {})}，数值 ${magnitude ?? '?'} ${unit}${d.reverse ? '（反向）' : ''}`,
            `  算例 ${d.study?.name || ''}：${fmtStudy(d.study)}`,
          ]
          if (d.renameError) lines.push(`  改名警告：${d.renameError}`)
          if (d.createReturnedMismatch) lines.push('  注意：CreateFeature 返回值与新增特征不一致，已按特征差集接管新特征')
          return { text: lines.join('\n') }
        }
        if (d.action === 'spring' || d.action === 'damper') {
          const isSpring = d.action === 'spring'
          const lines = [
            `已创建${isSpring ? '线性弹簧' : '线性阻尼'}负载：${d.loadName || '(未命名)'}（${d.loadTypeName || '?'}）`,
            `  组件 ${d.component1 || '?'} ↔ ${d.component2 || '?'}，端点面 ${JSON.stringify(d.end1Face || {})} / ${JSON.stringify(d.end2Face || {})}`,
          ]
          if (isSpring) {
            lines.push(`  刚度 ${d.springConstantNPerM ?? '?'} N/m，自由长度 ${d.freeLengthMm ?? '?'} mm，线圈 Ø${d.coilDiameterMm ?? '?'} mm / 线径 ${d.wireDiameterMm ?? '?'} mm / ${d.numberOfCoils ?? '?'} 圈${d.reverse ? '，反向' : ''}`)
            if (d.hasDamper) lines.push(`  内置阻尼：${d.dampingNsPerM ?? '?'} N·s/m`)
          } else {
            lines.push(`  阻尼系数 ${d.dampingNsPerM ?? '?'} N·s/m，指数 ${d.exponent ?? 1}`)
          }
          lines.push(`  算例 ${d.study?.name || ''}：${fmtStudy(d.study)}`)
          if (d.renameError) lines.push(`  改名警告：${d.renameError}`)
          if (d.createReturnedMismatch) lines.push('  注意：CreateFeature 返回值与新增特征不一致，已按特征差集接管新特征')
          return { text: lines.join('\n') }
        }
        if (d.action === 'contact') {
          const modeName = d.frictionOptionName || ({ 0: 'off', 1: 'full', 2: 'dynamic' }[d.frictionOption] ?? d.frictionOption)
          const lines = [
            `已创建三维接触负载：${d.loadName || '(未命名)'}（${d.loadTypeName || 'AEM3DContact'}）`,
            `  组件 ${d.contactComponentCount ?? (d.components?.length || '?')} 个：${(d.components || []).join('、') || '?'}`,
            `  摩擦 ${modeName}（FrictionOption=${d.frictionOption}）：静 ${d.staticFrictionCoefficient ?? '?'} / 动 ${d.dynamicFrictionCoefficient ?? '?'}，临界速度 ${d.staticFrictionVelocity ?? '?'} / ${d.dynamicFrictionVelocity ?? '?'}`,
            `  恢复系数：${d.useRestitutionCoefficient ? `启用，e=${d.restitutionCoefficient ?? '?'}` : '关闭'}；材料：${d.specifyMaterial ? '使用默认接触材料参数' : `自定义 ${JSON.stringify(d.customMaterial || {})}`}`,
            `  算例 ${d.study?.name || ''}：${fmtStudy(d.study)}`,
          ]
          if (d.renameError) lines.push(`  改名警告：${d.renameError}`)
          if (d.createReturnedMismatch) lines.push('  注意：CreateFeature 返回值与新增特征不一致，已按特征差集接管新特征')
          return { text: lines.join('\n') }
        }
        if (d.action === 'set_load') {
          const lines = [
            `已修改运动负载：${d.loadName || '(未命名)'}（${d.loadKind || '?'}/${d.loadTypeName || '?'}）`,
            `  修改字段：${(d.fieldsChanged || []).join('、') || '无'}`,
          ]
          if (d.previousName && d.previousName !== d.loadName) lines.push(`  原名：${d.previousName}`)
          lines.push(`  修改前：${JSON.stringify(d.before || {})}`)
          lines.push(`  修改后：${JSON.stringify(d.after || d.definitionReadbackAfterUpdate || {})}`)
          if (d.study) lines.push(`  算例 ${d.study.name || ''}：${fmtStudy(d.study)}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'delete_load') {
          const after = d.loadCountsAfter || {}
          const bits = Object.entries(after).filter(([, n]) => Number(n) > 0).map(([k, n]) => `${k} ${n}`)
          const lines = [
            `已删除运动负载：${d.loadName || '(未命名)'}（${d.loadKind || '?'}/${d.loadTypeName || '?'}）`,
            `  特征数 ${d.featureCountBefore ?? '?'} → ${d.featureCountAfter ?? '?'}，剩余负载：${bits.length ? bits.join('，') : '无'}`,
          ]
          if (d.study) lines.push(`  算例 ${d.study.name || ''}：${fmtStudy(d.study)}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'loads') {
          const lines = [
            `装配体 ${d.assembly}: ${d.studyCount} 个运动算例，共 ${d.totalLoadFeatureCount ?? 0} 个运动负载`,
          ]
          const totals = d.totalLoadCounts || {}
          const totalBits = Object.entries(totals).filter(([, n]) => Number(n) > 0).map(([k, n]) => `${k} ${n}`)
          if (totalBits.length) lines.push(`  负载汇总：${totalBits.join('，')}`)
          for (const s of d.studies ?? []) {
            if (!s.available) {
              lines.push(`  - ${s.name}：不可用（${s.error || '未知原因'}）`)
              continue
            }
            const bits = Object.entries(s.loadCounts || {}).filter(([, n]) => Number(n) > 0).map(([k, n]) => `${k} ${n}`)
            lines.push(`  - ${s.name}：负载 ${s.loadFeatureCount ?? 0}${bits.length ? `（${bits.join('，')}）` : ''}，马达 ${s.motorCount ?? 0}${s.active ? '（活动）' : ''}`)
            for (const load of s.loads ?? []) {
              const def = load.definition || {}
              let extra = ''
              if (load.kind === 'gravity' && def.Strength != null) {
                extra = `，Axis=${def.Axis}，ReverseDirection=${def.ReverseDirection}，Strength=${def.Strength} m/s²`
              } else if ((load.kind === 'force' || load.kind === 'torque') && def.FunctionConstantValue != null) {
                extra = `，常数=${def.FunctionConstantValue}${load.kind === 'force' ? ' N' : ' N·m'}，ReverseDirection=${def.ReverseDirection}`
              } else if (load.kind === 'spring' && def.SpringConstant != null) {
                extra = `，k=${def.SpringConstant} N/m，FreeLength=${def.FreeLength} m，HasDamper=${def.HasDamper ?? '?'}${def.DampingConstant != null ? `，DampingConstant=${def.DampingConstant}` : ''}`
              } else if (load.kind === 'damper' && def.DampingConstant != null) {
                extra = `，b=${def.DampingConstant} N·s/m，Exponent=${def.ExponentOfDamperForceExpression ?? 1}`
              } else if (load.kind === 'contact' && def.FrictionOption != null) {
                const fname = { 0: 'off', 1: 'full', 2: 'dynamic' }[def.FrictionOption] ?? def.FrictionOption
                extra = `，组件 ${def.contactComponentCount ?? '?'} 个，摩擦 ${fname}（静 ${def.StaticFrictionCoefficient ?? '?'} / 动 ${def.DynamicFrictionCoefficient ?? '?'}），恢复 ${def.UseRestitutionCoefficient ? `e=${def.RestitutionCoefficient ?? '?'}` : '关闭'}，材料 ${def.SpecifyMaterial ? '默认' : `自定义(Stiffness=${def.Stiffness}，Penetration=${def.Penetration}，MaxDamping=${def.MaxDamping}，Exponent=${def.Exponent})`}`
              }
              lines.push(`      · ${load.name}（${load.typeName}${load.kind ? `/${load.kind}` : ''}）${extra}`)
            }
          }
          if (d.motionAddin && d.motionAddinLoaded === false) lines.push(`  Motion 插件：${d.motionAddin.error || ('LoadAddIn 返回 ' + d.motionAddin.returnCode)}`)
          if (!d.studyCount) lines.push('  还没有运动算例：先用 action=create 新建')
          if (d.motionTypeLibraryError) lines.push(`  类型库：${d.motionTypeLibraryError}`)
          return { text: lines.join('\n') }
        }
        if (d.action === 'rotary_motor' || d.action === 'linear_motor') {
          const lines = [
            `已创建${d.action === 'rotary_motor' ? '旋转' : '线性'}马达：${d.motorName || '(未命名)'}（${d.motorTypeName || '?'}）`,
          ]
          const who = d.action === 'rotary_motor'
            ? `转子 ${d.rotorComponent || '?'}`
            : `运动件 ${d.movingComponent || '?'}，参考 ${d.directionComponent || '?'}`
          if (d.driveMode === 'interpolated') {
            lines.push(`  ${who}，插值${d.action === 'rotary_motor' ? '旋转' : '线性'}驱动 ${d.driveTypeName || '?'}/${d.interpolation || '?'}，数据点 ${d.profilePointCount ?? '?'} 个，时间范围 ${(d.profileTimeRangeSeconds ?? []).join('~')} s，单位 ${d.profileUnits || '?'}${d.reverse ? '，反向' : ''}`)
            if (d.action === 'rotary_motor' && d.profileEndpointsDeg?.length) lines.push(`  首末角度：${d.profileEndpointsDeg.map((p) => `${p[0]}s→${p[1]}°`).join('，')}`)
            if (d.profileCsv) lines.push(`  样条 CSV：${d.profileCsv}`)
            if (d.suggestedDurationSeconds != null) lines.push(`  建议算例时长：${d.suggestedDurationSeconds} s（请用 set_config 写入后再 calculate）`)
          } else if (d.driveMode === 'distance') {
            const disp = d.action === 'rotary_motor'
              ? `${d.displacementDeg}°（内部 ${d.displacementRad} rad）`
              : `${d.displacementMm} mm（内部 ${d.displacementM} m）`
            lines.push(`  ${who}，距离马达位移 ${disp}，开始 ${d.startTimeSeconds ?? 0} s，持续 ${d.durationSeconds ?? '?'} s${d.reverse ? '，反向' : ''}`)
          } else if (d.driveMode === 'oscillating') {
            const disp = d.action === 'rotary_motor'
              ? `${d.displacementDeg}°（内部 ${d.displacementRad} rad）`
              : `${d.displacementMm} mm（内部 ${d.displacementM} m）`
            lines.push(`  ${who}，振荡位移 ${disp}，频率 ${d.frequencyHz} Hz（波形 0→位移→0，周期 ${(1 / d.frequencyHz).toFixed(4)} s；无相位 API）${d.reverse ? '，反向' : ''}`)
          } else if (d.action === 'rotary_motor') {
            lines.push(`  ${who}，转速 ${d.rpm} rpm（写入 ${d.speedRadPerSec} rad/s）${d.reverse ? '，反向' : ''}`)
          } else {
            lines.push(`  ${who}，速度 ${d.velocity}${d.reverse ? '，反向' : ''}`)
          }
          if (d.action === 'rotary_motor' && d.shaftComponent) lines.push(`  相对参考件 ${d.shaftComponent}`)
          if (d.note) lines.push(`  ${d.note}`)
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
          if (d.fieldsChanged?.includes('drive')) {
            const mode = d.driveMode || a.driveMode || '?'
            if (mode === 'distance') {
              const disp = d.isRotary
                ? `${d.displacementDeg}°（${d.displacementRad} rad）`
                : `${d.displacementMm} mm（${d.displacementM} m）`
              bits.push(`驱动=${mode}，位移 ${disp}，开始 ${d.startTimeSeconds ?? '?'} s，持续 ${d.durationSeconds ?? '?'} s`)
            } else if (mode === 'oscillating') {
              const disp = d.isRotary
                ? `${d.displacementDeg}°（${d.displacementRad} rad）`
                : `${d.displacementMm} mm（${d.displacementM} m）`
              bits.push(`驱动=${mode}，位移 ${disp}，频率 ${d.frequencyHz} Hz（波形 0→位移→0）`)
            } else {
              bits.push(`驱动=${mode}`)
            }
          }
          if (d.fieldsChanged?.includes('name')) bits.push(`改名 ${d.previousName || '?'} → ${d.motorName || '?'}`)
          const lines = [
            `马达 ${d.motorName || '(未命名)'} 已更新并回读：${bits.join('，') || '无变化'}`,
            `  当前驱动=${d.driveMode || a.driveMode || '?'}，反向=${a.reverse}，速度=${a.velocity}${d.isRotary ? ` rad/s（${a.rpm} rpm）` : ''}，时间=${d.timeAfter ?? '?'} s`,
            `  ${fmtStudy(d.study)}`,
          ]
          if (d.note) lines.push(`  ${d.note}`)
          if (d.driveParamReadbackSupported === false && d.driveParamReadbackNote) lines.push(`  ${d.driveParamReadbackNote}`)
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
        if (d.action === 'capture_frames') {
          return {
            text: [
              `结果矩阵回放抓帧完成：${d.frames} 帧（${d.width}×${d.height}，${d.fps} fps，${d.durationSeconds} s）`,
              `  目录：${d.framesDir}（${d.pattern}，首帧 ${d.firstFrame}）`,
              `  固定视角：${d.view}（id=${d.viewId}），zoom=${d.zoom}，取景中心 t=${d.cameraAimTime} s（第 ${d.cameraAimIndex} 帧）`,
              `  元数据：${d.metaPath}；耗时 ${d.elapsedSeconds} s`,
            ].join('\n'),
          }
        }
        if (d.action === 'export_video') {
          const lines = [
            `已导出 MP4：${d.output}（${d.sizeBytes} bytes，${d.frameCount} 帧，${d.fps} fps，耗时 ${d.elapsedSeconds} s）`,
            `  帧目录：${d.framesDir}（${d.pattern}），本次${d.captured ? '重新抓帧' : '复用已有帧'}；编码 CRF=${d.crf} / preset=${d.preset}`,
          ]
          if (d.capture) {
            lines.push(`  抓帧：${d.capture.frames} 帧，视角 ${d.capture.view}，zoom=${d.capture.zoom}，取景中心 t=${d.capture.cameraAimTime} s`)
          }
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