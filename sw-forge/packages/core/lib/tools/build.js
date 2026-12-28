/**
 * 建模：草图 + 拉伸 / 切除 / 旋转 / 放样 / 扫掠，一次调用跑多步。
 *
 * 拉伸切除是地基，社区里三个主力插件都能做；但没有一个会把「体积对不对」
 * 当结果的一部分返回——所以「体积一样形状不同」这种假成功才会反复出现。
 * 这里每步建完都把体积、包围盒、新特征名一起带回，模型自己就能对上账。
 *
 * 旋转/放样/扫掠是 2026-12-10 补的：之前只有曲面包有这三种（只出曲面），
 * 实体版按 pan-318 的 FeatureRevolve2 / InsertProtrusionBlend2 /
 * InsertProtrusionSwept4 参数形状实现，旋转已用圆柱体积验收（误差 0.0000%）。
 *
 * 坐标约定：模型空间，mm，Y 向上。front 面是 z=0，top 面是 y=0，right 面是 x=0。
 * 也就是说「在 top 面上画的一切，长出来的高度是 Y 方向」。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure, verifyBlock } from './common.js'

const POINT = {
  type: 'array',
  items: { type: 'number' },
  minItems: 3,
  maxItems: 3,
  description: '模型空间坐标 [x, y, z]，单位 mm。',
}

const ENTITY = {
  type: 'object',
  description:
    '草图图元。type 取 line / centerline / rectangle / circle / arc / polyline / point。',
  properties: {
    type: {
      type: 'string',
      enum: ['line', 'centerline', 'rectangle', 'circle', 'arc', 'polyline', 'point'],
      description:
        'line/centerline 用 from/to 两点式，或 from+length+angle_deg 极坐标式；' +
        'rectangle 用 corner/opposite（两角点）、center+corner（中心矩形）或 points 三点（三点矩形，可旋转）；' +
        'circle 用 center+diameter/radius、center+through（圆周点）或 points 三点（三点圆）；' +
        'arc 用 from/to/through；polyline 用 points；point 用 point（异型孔的定位点靠它）。',
    },
    from: POINT,
    to: POINT,
    length: {
      type: 'number',
      minimum: 0,
      description: '极坐标式直线长度，mm；与 angle_deg 一起用，此时不要给 to。',
    },
    angle_deg: {
      type: 'number',
      description: '极坐标式直线方向角，度，相对草图 +X 轴逆时针为正；与 length 一起用。',
    },
    through: POINT,
    corner: POINT,
    opposite: POINT,
    center: POINT,
    point: POINT,
    points: {
      type: 'array',
      items: POINT,
      description: 'polyline 折点（按顺序）；circle 三点圆给 3 点；rectangle 三点矩形给 3 点（前两点为边，第三点定宽）。',
    },
    closed: { type: 'boolean', description: 'polyline 是否自动闭合，默认 true。' },
    diameter: { type: 'number', description: '圆直径，mm。' },
    radius: { type: 'number', description: '圆半径，mm（与 diameter 二选一）。' },
  },
  required: ['type'],
  additionalProperties: false,
}

// 实体引用：整数下标（默认第 0 段），或 {index, seg} 指定 rectangle/polyline 的某一段。
const ENTITY_REF = {
  oneOf: [
    { type: 'integer', minimum: 0 },
    {
      type: 'object',
      properties: {
        index: { type: 'integer', minimum: 0, description: 'entities 下标' },
        seg: { type: 'integer', minimum: 0, description: '该实体内的段序号（rectangle=0..3，polyline=0..N-1），默认 0' },
      },
      required: ['index'],
      additionalProperties: false,
    },
  ],
}

const POINT_REF = {
  oneOf: [
    {
      type: 'object',
      properties: {
        point: { type: 'integer', minimum: 0, description: 'GetSketchPoints2 下标（0 起）' },
      },
      required: ['point'],
      additionalProperties: false,
    },
    {
      type: 'object',
      properties: {
        point: {
          type: 'array',
          items: { type: 'number' },
          minItems: 2,
          maxItems: 3,
          description: '草图局部坐标 [x,y] mm，按容差匹配最近的 SketchPoint',
        },
        tolerance_mm: { type: 'number', minimum: 0, description: '坐标匹配容差 mm，默认 0.05' },
        tol: { type: 'number', minimum: 0, description: 'tolerance_mm 的别名' },
      },
      required: ['point'],
      additionalProperties: false,
    },
    {
      type: 'object',
      properties: {
        center_of: {
          oneOf: [
            { type: 'integer', minimum: 0 },
            {
              type: 'object',
              properties: {
                index: { type: 'integer', minimum: 0 },
                seg: { type: 'integer', minimum: 0 },
              },
              required: ['index'],
              additionalProperties: false,
            },
          ],
          description: '取该圆/圆弧的圆心点',
        },
      },
      required: ['center_of'],
      additionalProperties: false,
    },
    {
      type: 'object',
      properties: {
        endpoint_of: {
          oneOf: [
            { type: 'integer', minimum: 0 },
            {
              type: 'object',
              properties: {
                index: { type: 'integer', minimum: 0 },
                seg: { type: 'integer', minimum: 0 },
              },
              required: ['index'],
              additionalProperties: false,
            },
          ],
          description: '取该段的起点或终点',
        },
        which: { type: 'string', enum: ['start', 'end'], description: '默认 start' },
      },
      required: ['endpoint_of'],
      additionalProperties: false,
    },
  ],
}

// 约束引用：实体（整数/{index,seg}）或点级引用（point/center_of/endpoint_of）。
const CONSTRAINT_REF = {
  description:
    '实体引用（整数或 {"index":i,"seg":j}），或点引用：' +
    '{"point":i}（0 起点下标）、{"point":[x,y]}（草图局部 mm）、' +
    '{"center_of":实体引用}、{"endpoint_of":实体引用,"which":"start"|"end"}',
  oneOf: [...ENTITY_REF.oneOf, ...POINT_REF.oneOf],
}

const CONSTRAINT = {
  type: 'object',
  description:
    '草图几何关系（退出草图前施加）。a/b 可以是实体下标，也可以是点级引用（用于 coincident/midpoint/fix 到点）；' +
    'tangent/concentric/collinear/parallel/perpendicular/equal/coincident/midpoint 需要两个对象，' +
    'horizontal/vertical/fix 只给 a。端点重合在坐标完全相同时由 SW 自动推断，无需显式声明。',
  properties: {
    type: {
      type: 'string',
      enum: [
        'tangent', 'concentric', 'collinear', 'horizontal', 'vertical',
        'parallel', 'perpendicular', 'equal', 'coincident', 'midpoint', 'fix',
      ],
      description:
        'tangent=相切（直线-圆弧/圆弧-圆弧）；concentric=同心（两圆/弧）；' +
        'collinear=共线；horizontal/vertical=水平/竖直；parallel/perpendicular=平行/垂直；' +
        'equal=等半径/等长；coincident=重合（两个点，或点与线）；' +
        'midpoint=中点（a=线段，b=点引用）；fix=固定（可给实体或点引用，仅用于明确锚点，勿批量伪造完全定义）。' +
        '对称（symmetric）需要三个对象，暂未开放。',
    },
    a: CONSTRAINT_REF,
    b: CONSTRAINT_REF,
  },
  required: ['type', 'a'],
  additionalProperties: false,
}

const ARC_END_CONDITION = {
  type: 'object',
  description:
    '圆弧尺寸端点条件：index 为 1(起点端)/2(终点端) 或 start/end，' +
    'condition 为 none/center/min/max 或 0..3。',
  properties: {
    index: {
      oneOf: [
        { type: 'integer', enum: [1, 2] },
        { type: 'string', enum: ['start', 'end', 'first', 'second'] },
      ],
    },
    condition: {
      oneOf: [
        { type: 'string', enum: ['none', 'center', 'min', 'max'] },
        { type: 'integer', enum: [0, 1, 2, 3] },
      ],
    },
  },
  required: ['index', 'condition'],
  additionalProperties: false,
}

const DIMENSION = {
  type: 'object',
  description:
    '草图驱动尺寸（退出草图前施加）。radius/diameter/length 只给 a；' +
    'horizontal/vertical/distance/angle 给 a+b。value 为目标值（线性/半径 mm，' +
    '角度为度），省略则只创建尺寸不改值；text 为文字落点 [x,y] mm，省略自动。' +
    '注意：同一自由度不要既 fix 又给驱动尺寸，会过定义。',
  properties: {
    type: {
      type: 'string',
      enum: ['radius', 'diameter', 'length', 'horizontal', 'vertical', 'distance', 'angle'],
      description:
        'radius=半径（圆/弧）；diameter=直径；length=单段长度；' +
        'horizontal/vertical=两实体水平/竖直间距；distance=对齐/垂直距离；angle=两线夹角。',
    },
    a: ENTITY_REF,
    b: ENTITY_REF,
    value: { type: 'number', description: '目标值：mm（角度为度）。省略=只建不改。' },
    text: {
      type: 'array',
      items: { type: 'number' },
      minItems: 2,
      maxItems: 2,
      description: '尺寸文字位置 [x,y] mm（草图坐标），省略自动摆放。',
    },
    arc_end_condition: ARC_END_CONDITION,
  },
  required: ['type', 'a'],
  additionalProperties: false,
}

const STEP = {
  type: 'object',
  properties: {
    op: {
      type: 'string',
      enum: ['sketch', 'plane', 'extrude', 'cut', 'revolve', 'loft', 'sweep'],
      description:
        'sketch 画草图并退出；plane 建基准面（平移 / 曲线上某点）；extrude 拉伸成实体；cut 切除已有实体；' +
        'revolve 绕中心线转成实体（草图里必须有 centerline，闭合轮廓在轴的一侧）；' +
        'loft 多轮廓放样（轮廓要在不同平面上）；sweep 轮廓沿路径扫掠（路径要连续且从轮廓平面出发）。',
    },
    on: {
      type: 'string',
      description:
        'sketch 专用：画在哪个面；plane 专用：从哪个面偏移。front / top / right，或某个平面特征的名字。默认 front。',
    },
    coords: {
      type: 'string',
      enum: ['auto', 'local', 'model'],
      description:
        'sketch 专用：点坐标语义。auto（默认，旧兼容）二维点当草图局部 [u,v]、三维点当模型 [x,y,z] mm；' +
        'local 把二维 [u,v] 或 [u,v,0] 一律当草图局部坐标；model 要求三维模型坐标 [x,y,z] mm。' +
        '自定义基准面上的三维点会在写草图前按基准面方程校验，不在平面上报 POINT_OFF_PLANE 并附 spatialFrame。',
    },
    entities: {
      type: 'array',
      items: ENTITY,
      description: 'sketch 专用：草图图元列表，至少一个。点坐标语义由 coords 指定（默认 auto）。',
    },
    constraints: {
      type: 'array',
      items: CONSTRAINT,
      description:
        'sketch 专用：几何关系列表（相切/同心/共线/水平/重合/中点等），在退出草图前施加。' +
        'a/b 用 entities 下标或点级引用（point/center_of/endpoint_of）；约束失败不会中断草图，但会在返回的 constraints 里列出。',
    },
    dimensions: {
      type: 'array',
      items: DIMENSION,
      description:
        'sketch 专用：驱动尺寸列表（半径/直径/长度/水平/竖直/距离/角度），退出草图前施加。' +
        'a/b 用 entities 下标引用，可选 arc_end_condition 控制圆弧尺寸端点；单条失败不中断草图，在返回的 dimensions 里列出。',
    },
    sketch: {
      type: 'string',
      description:
        'extrude / cut / revolve 专用：用哪个草图，省略时用刚画的那张（推荐省略）。' +
        '非要写名字的话注意中文模板下草图叫「草图1」不是「Sketch1」——名字猜错会报 NO_ACTIVE_DOC。',
    },
    depth: { type: 'number', description: 'extrude / cut 的深度，mm。默认 10。' },
    distance: { type: 'number', description: 'plane 专用：相对 on 面的偏移距离 mm（不能为 0）。默认 50。' },
    curve: { type: 'string', description: 'plane 专用：建在曲线上某点的基准面；需同时给 point=[x,y,z]。' },
    point: {
      type: 'array',
      items: { type: 'number' },
      minItems: 3,
      maxItems: 3,
      description: 'plane + curve 专用：曲线上点的模型坐标 [x,y,z]（mm）。',
    },
    pattern: { type: 'object', description: 'sketch 专用：草图图元阵列配置对象（可选）。' },
    rotate_deg: { type: 'number', description: 'sketch 专用：画完后绕草图原点旋转的角度（度）。' },
    rotateDeg: { type: 'number', description: 'rotate_deg 的别名。' },
    end: {
      type: 'string',
      enum: [
        'blind', 'through_all', 'mid_plane', 'through_all_both',
        'up_to_next', 'up_to_face', 'up_to_body',
      ],
      description:
        '终止条件，默认 blind（给定深度）。through_all 会忽略 depth。' +
        'up_to_next=成形到下一面（自动找下一面，不需要 end_ref）；' +
        'up_to_face=成形到面（配 end_ref，面点坐标或基准面名）；' +
        'up_to_body=成形到体（配 end_ref，实体名或序号）。',
    },
    end_condition: {
      type: 'string',
      enum: [
        'blind', 'through_all', 'mid_plane', 'through_all_both',
        'up_to_next', 'up_to_face', 'up_to_body',
      ],
      description: 'end 的别名；与 end 同时给且冲突会报 BAD_REQUEST。',
    },
    end_ref: {
      anyOf: [
        { type: 'string' },
        { type: 'object' },
      ],
      description:
        'up_to_face / up_to_body 的终止参考：' +
        'up_to_face 给基准面名，或 {point_mm:[x,y,z],normal:[nx,ny,nz]} / {plane:"基准面1"}；' +
        'up_to_body 给实体名，或 {body|body_name:"实体名"} / {index|body_index:1}。' +
        'up_to_next 不需要。',
    },
    up_to: {
      anyOf: [
        { type: 'string' },
        { type: 'object' },
      ],
      description: 'end_ref 的别名。',
    },
    both_ends: {
      type: 'boolean',
      description: 'up_to_next 专用：两侧都成形到下一面（方向1/方向2 各到下一面，Sd=false）。默认 false。',
    },
    reverse: { type: 'boolean', description: '反向拉伸/切除（FeatureCut4 的 Dir：沿法向换深度方向）。' },
    flip_side: {
      type: 'boolean',
      description:
        'cut 专用：反侧切除/保留侧切换，映射 FeatureCut4 第 2 参数 Flip（回读 FlipSideToCut）。' +
        '默认 false 切轮廓内侧；true 切轮廓外侧、保留轮廓内侧（如切出两圆柱公共部分）。' +
        '与 reverse 不同：reverse 换深度方向，flip_side 换切除侧。cut 步也接受 flip 作为别名。',
    },
    direction: {
      anyOf: [
        { type: 'string' },
        { type: 'array', items: { type: 'number' }, minItems: 3, maxItems: 3 },
      ],
      description:
        'T30 统一方向：+n/-n/+u/-u/+v/-v（相对草图参考系）或 +x/-x/+y/-y/+z/-z（世界轴），' +
        '也可传三元矢量 [x,y,z]。给了 direction 优先于 reverse；与草图法向垂直会报错。',
    },
    merge: { type: 'boolean', description: '是否与已有实体合并，默认 true。切除时忽略。' },
    draft: { type: 'number', description: '拔模角，度。默认 0。' },
    draft_deg: { type: 'number', description: 'draft 的别名。' },
    flipSide: { type: 'boolean', description: 'flip_side 的别名。' },
    one_way: { type: 'boolean', description: 'cut 专用：只朝一侧切（默认双向盲切）。' },
    skip_cut_precheck: {
      type: 'boolean',
      description: 'cut 专用：跳过朝料采样预检与整圈贯穿/整面换向风险预检（只跳过提示/风险拦截，不跳过切除后的体积复核/零去料回滚）。默认 false；朝料预检本身只提示不阻断，仅削边角/薄残留的合法切除可保留默认值；确需整圈贯穿或整面切除时显式设 true。',
    },
    cut: { type: 'boolean', description: 'extrude / revolve 专用：作为切除执行（等价于 cut 步）。' },
    thin: {
      type: 'boolean',
      description:
        'extrude / cut 通用：薄壁（extrude 长成壳；cut 沿轮廓切出一圈等宽槽），' +
        '配合 thickness / thin_type 用。',
    },
    thickness: { type: 'number', description: '薄壁厚度，mm，默认 2。thin=true 时生效。' },
    thickness2: {
      type: 'number',
      description: '薄壁第二侧厚度，mm，仅 thin_type=two_direction 需要（默认 0）。',
    },
    thin_type: {
      type: 'string',
      enum: ['one_direction', 'opposite', 'mid_plane', 'two_direction'],
      description:
        '薄壁四档，默认 one_direction：one_direction 壁厚在草图一侧（向外扩）；' +
        'opposite 反向（向内缩）；mid_plane 中面（总厚度居中均分）；' +
        'two_direction 双向（thickness 朝前 + thickness2 朝后）。',
    },
    cap_ends: { type: 'boolean', description: '薄壁是否封端（开放轮廓薄壁才有意义），默认 false。' },
    angle: { type: 'number', description: 'revolve 专用：旋转角度，度，(0, 360]，默认 360。' },
    flip: {
      type: 'boolean',
      description:
        'revolve 专用：反向起转，工具会自动正反各试一次。' +
        'cut 步也可把它当 flip_side 的别名（反侧切除），新代码建议明确写 flip_side。',
    },
    profiles: {
      type: 'array',
      items: { type: 'string' },
      description: 'loft 专用：参与放样的草图名，至少两个；省略时取最后两张草图。',
    },
    planes: {
      type: 'array',
      items: { type: 'string' },
      description:
        'loft 专用：按基准面选轮廓（front/top/right 或「基准面1」这类全名），顺序即放样顺序。' +
        '每面自动取落在这面上的草图，比"最后两张草图"更抗插队；与 profiles 同时给时 profiles 优先。',
    },
    guides: {
      type: 'array',
      items: { type: 'string' },
      description:
        'loft 专用：引导线草图名（mark=2）。每条引导线必须是单独一张草图、且两端都落在首尾轮廓上；' +
        '一张草图里塞多条引导链 SW 会直接拒（回 None），要按链拆开。给了 guides 默认 keep_tangency=true，' +
        '否则带引导放样会碎成大量小面。',
    },
    keep_tangency: {
      type: 'boolean',
      description: 'loft 专用：引导线切向保持（InsertProtrusionBlend2 第 2 参）。省略时=给了 guides 就 true，否则 false。',
    },
    guide_influence: {
      type: 'integer',
      enum: [0, 1, 2],
      description: 'loft 专用：引导线影响（GuideCurveInfluence）。0（默认）与 1 体积一致，2 明显变瘦。',
    },
    profile: { type: 'string', description: 'sweep 专用：轮廓草图名；省略时取最后一张草图。' },
    path: { type: 'string', description: 'sweep 专用：路径草图名；省略时取倒数第二张草图。' },
    twist: {
      anyOf: [{ type: 'boolean' }, { type: 'integer' }],
      description:
        'sweep 专用：沿路径扭转。true 等价于控制档 8（ConstantTwistAlongPath）；' +
        '也可直接给整数（0 无扭转，8 沿路径恒定扭转）。省略时若 twist_angle_deg 非 0 自动切 8。',
    },
    twist_angle_deg: {
      type: 'number',
      description: 'sweep 专用：扭转总角度（度）。配合 twist=8 或单独给（自动切 8）。',
    },
    twist_angle: { type: 'number', description: 'twist_angle_deg 的别名。' },
    twist_deg: { type: 'number', description: 'twist_angle_deg 的别名。' },
  },
  required: ['op'],
  additionalProperties: false,
}

export function makeBuildTool({ call }) {
  return defineTool({
    name: 'sw_forge_build',
    description:
      '按图元列表画草图，再拉伸、切除、旋转、放样或扫掠成实体。' +
      '两步提交：先 plan=true 只预检拿 plan_digest（不改模型/不保存），再原样带 plan_digest 提交。',
    parameters: {
      type: 'object',
      properties: {
        steps: { type: 'array', items: STEP, minItems: 1, description: '按顺序执行的步骤。' },
        atomic: {
          type: 'boolean',
          description: '失败时是否回滚本次已建特征。默认 true。设 false 可以保留失败前的半成品排查。',
        },
        doc: { type: 'string', description: '目标文档（写操作必须显式给标题或全路径）。' },
        plan: {
          type: 'boolean',
          description: 'true=只预检：做文档/参数静态校验并返回 plan_digest，不改模型、不保存。',
        },
        plan_digest: {
          type: 'string',
          description: '预检拿到的摘要。带它提交时参数、顺序、目标文档必须与预检完全一致，否则 PLAN_DIGEST_MISMATCH。',
        },
      },
      required: ['steps'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 240_000,
    async execute(args, exec) {
      try {
        const d = await call('build', args, exec)
        if (!d.ok) {
          const rolled = d.rolled_back?.length ? `\n已回滚：${d.rolled_back.join(', ')}` : ''
          return { text: `建模失败：${d.error}${rolled}` }
        }
        if (d.plan) {
          const digest = d.plan_digest || d.planDigest || ''
          const summary = d.summary || {}
          const lines = [
            `预检通过（未改模型/未保存）：${d.op} → ${d.doc || ''}`,
            `plan_digest：${digest}`,
            `步骤数：${summary.steps ?? d.steps ?? '?'}`,
          ]
          if (Array.isArray(summary.stepOps) && summary.stepOps.length) {
            lines.push(`步骤类型：${summary.stepOps.join(' → ')}`)
          }
          lines.push('提交时用相同 steps/doc/atomic，另加 plan_digest 并去掉 plan:true。')
          return { text: lines.join('\n') }
        }
        const lines = [`${d.doc}：建了 ${d.created.length} 个特征（${d.duration_ms} ms）`]
        const created = d.created.map((c) => `${c.step}. ${c.name ?? c.type ?? '?'}`)
        lines.push(...created)
        for (const c of d.created || []) {
          const con = c && c.constraints
          if (con && con.failed) {
            lines.push(`⚠ 草图 ${c.name || ''}：${con.failed} 条几何约束未生效（请求 ${con.requested}）`)
            for (const it of con.items || []) {
              if (it.status !== 'accepted') {
                lines.push(`  ✗ [${it.index}] ${it.type}: ${it.status} ${it.error || ''}`)
              }
            }
          }
          const dim = c && c.dimensions
          if (dim && dim.failed) {
            lines.push(`⚠ 草图 ${c.name || ''}：${dim.failed} 条尺寸未建成（请求 ${dim.requested}）`)
            for (const it of dim.items || []) {
              if (it.status !== 'created') {
                lines.push(`  ✗ [${it.index}] ${it.type}: ${it.status} ${it.error || ''}`)
              }
            }
          }
          if (c && c.directionFlipped) {
            const req = c.direction?.requested?.request || (c.reverse ? '-n' : '+n')
            const act = c.direction?.actual?.request || (c.actualReverse ? '-n' : '+n')
            lines.push(`⚠ ${c.step}. ${c.name || c.type || '?'}：方向被 SW 兜底换向（请求 ${req} → 实际 ${act}）`)
          }
          if (c && c.warning) {
            lines.push(`⚠ ${c.step}. ${c.name || c.type || '?'}：${c.warning}`)
          }
        }
        const tail = verifyBlock(d)
        if (tail) lines.push(tail)
        return { text: lines.join('\n') }
      } catch (error) {
        return failure(error)
      }
    },
  })
}