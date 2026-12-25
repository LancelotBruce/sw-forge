/**
 * 曲面的八个工具。
 *
 * 共同前提（都写进 description，模型不用猜）：
 *   1. SolidWorks 已经开着，并且活动文档是一个零件。
 *   2. 草图已经存在，名字要精确（Sketch1、Sketch2……）。
 *   3. 只传名字/语义选择器，不传坐标——这些特征都是"先选中再调用"，
 *      按名字选比按射线找面稳得多，因为草图有确定名字，面没有。
 *
 * 角度单位一律 mm / 度；但传给 SW 的角度参数在 Python 侧转成弧度，
 * 模型只需要给度数（圆周阵列 Spacing 那个"其实是弧度"的坑在这里已经包住了）。
 */

import { defineTool } from '../registry.js'
import { textOnly, failure, round } from './common.js'

const CURVE_SELECTOR = {
  oneOf: [
    {
      type: 'string',
      description: '旧写法：特征/整草图名，或分段名@草图名（如“直线1@草图1”）',
    },
    {
      type: 'object',
      description:
        '统一语义选择器（T16）：' +
        '{"kind":"sketch_segment","sketch":"草图1","name":"直线1"} / ' +
        '{"kind":"sketch_contour","sketch":"草图1","index":1} / ' +
        '{"kind":"sketch_group","sketch":"草图1","segments":["直线1","直线2"],"name":"打开组<1>"} / ' +
        '{"kind":"surface_body","name":"曲面-放样1"} / ' +
        '{"kind":"edge"|"face","name":"...","point":[x,y,z]}',
      properties: {
        kind: {
          type: 'string',
          enum: [
            'sketch', 'sketch_segment', 'sketch_contour', 'sketch_group',
            'surface_body', 'edge', 'face',
          ],
          description: '选择器类型；sketch_group 等价于 SelectionManager 的“选择组”',
        },
        name: { type: 'string', description: '特征/草图的整名，或草图段短名' },
        sketch: { type: 'string', description: '草图特征名，例如“草图1”' },
        index: { type: 'integer', minimum: 1, description: 'sketch_contour 的 1 基轮廓序号' },
        segments: {
          type: 'array',
          items: { type: 'string' },
          description: 'sketch_group 的成员段名（同一草图内）',
        },
        point: {
          type: 'array',
          items: { type: 'number' },
          minItems: 2,
          maxItems: 3,
          description: '草图内定位点 [x,y(,z)] mm，或 edge/face 的模型点 mm',
        },
        mark: { type: 'integer', description: '高级：显式覆盖选择 mark（默认按官方规则）' },
        tangentType: { type: 'integer', description: '仅边界曲面：0=none 相切控制，默认 0' },
        draftAngle: { type: 'number', description: '仅边界曲面：拔模角，度，默认 0' },
        tangentLength: { type: 'number', description: '仅边界曲面：相切长度，默认 1' },
        tangentLengthApplyAll: { type: 'boolean', description: '仅边界曲面：相切长度应用全部，默认 true' },
      },
      required: ['kind'],
      additionalProperties: false,
    },
  ],
}

function describe(d) {
  const lines = []
  if (d.feature) lines.push(`特征: ${d.feature}`)
  if (d.bodyType) lines.push(`实体类型: ${d.bodyType}`)
  if (d.bodies !== undefined) lines.push(`曲面体: ${d.bodies} 个`)
  if (d.volumeMm3 !== undefined) lines.push(`体积: ${round(d.volumeMm3)} mm³`)
  if (d.areaMm2 !== undefined) lines.push(`面积: ${round(d.areaMm2)} mm²`)
  if (d.faces !== undefined) lines.push(`面数: ${d.faces}`)
  if (d.note) lines.push(d.note)
  return lines.join('\n') || '完成'
}

const docProp = {
  doc: { type: 'string', description: '目标文档名或路径，留空用当前活动文档' },
}

const NET_BLEND_SELECTOR = {
  oneOf: [
    {
      type: 'string',
      description: '曲面体名，例如“曲面-放样1”/“曲面-基准面1”',
    },
    {
      type: 'object',
      description:
        '边界曲面几何选择器（T18）：{"kind":"surface_body","name":"曲面-放样1"} / ' +
        '{"kind":"edge","point":[x,y,z]} / {"kind":"face","point":[x,y,z]}；' +
        '当前版本只开放曲面体/边/面，草图曲线路径实机曾触发崩溃暂未开放',
      properties: {
        kind: {
          type: 'string',
          enum: ['surface_body', 'edge', 'face'],
          description: '几何类型：surface_body 曲面体、edge 边、face 面',
        },
        name: { type: 'string', description: '曲面体名；边/面可留空按点选' },
        point: {
          type: 'array',
          items: { type: 'number' },
          minItems: 2,
          maxItems: 3,
          description: '模型坐标点 [x,y,z] mm，用于选中边/面或曲面体',
        },
        mark: { type: 'integer', description: '高级：显式覆盖选择 mark（默认按官方方向规则）' },
        tangentType: { type: 'integer', description: '0=none 相切控制，默认 0' },
        draftAngle: { type: 'number', description: '拔模角，度，默认 0' },
        tangentLength: { type: 'number', description: '相切长度，默认 1' },
        tangentLengthApplyAll: { type: 'boolean', description: '相切长度应用全部，默认 true' },
      },
      required: ['kind'],
      additionalProperties: false,
    },
  ],
}

export function makeSurfaceTools({ call }) {
  const tools = []

  tools.push(defineTool({
    name: 'sw_surf_revolve',
    description: '轮廓绕轴旋转成曲面。',
    parameters: {
      type: 'object',
      properties: {
        sketch: { type: 'string', description: '轮廓草图名，例如 Sketch2' },
        angle: { type: 'number', description: '旋转角度，度。默认 360' },
        axis: { type: 'string', description: '回转轴的名字（轴或直边）。留空则用草图中心线' },
        reverse: { type: 'boolean', description: '反向旋转' },
        revType: {
          type: 'string',
          enum: ['one', 'mid', 'two'],
          description: 'one=单向（默认），mid=两侧对称（角度按单边算），two=双向',
        },
        ...docProp,
      },
      required: ['sketch'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_revolve', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_sweep',
    description: '轮廓沿路径扫出曲面。',
    parameters: {
      type: 'object',
      properties: {
        profile: { type: 'string', description: '轮廓草图名' },
        path: { type: 'string', description: '路径草图名' },
        twist: { type: 'number', description: '扭转角度，度。默认 0' },
        circularProfile: { type: 'boolean', description: '用圆形轮廓（不需要轮廓草图），默认 false' },
        diameter: { type: 'number', description: 'circularProfile=true 时的直径，mm' },
        ...docProp,
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 120_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_sweep', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_loft',
    description:
      '多张轮廓/子轮廓/选择组依次放样成曲面。profiles 支持整草图字符串，' +
      '也支持 {kind:"sketch_contour"|"sketch_segment"|"sketch_group", ...} 选同一草图内的子轮廓或 SelectionManager 选择组。',
    parameters: {
      type: 'object',
      properties: {
        profiles: {
          type: 'array',
          items: CURVE_SELECTOR,
          minItems: 2,
          description: '轮廓：草图名或统一语义选择器（整草图/子轮廓/草图段/选择组），按放样顺序',
        },
        guides: {
          type: 'array',
          items: CURVE_SELECTOR,
          description: '引导线：草图名或语义选择器，可选',
        },
        closed: { type: 'boolean', description: '首尾相接成闭环放样' },
        ...docProp,
      },
      required: ['profiles'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_loft', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_fill',
    description:
      '用闭合边界补成一张曲面。边界支持边/草图名字或语义选择器；' +
      '可选分辨率 1–3、Options 位掩码/布尔开关、contact/tangent 曲率控制边界与约束曲线。',
    parameters: {
      type: 'object',
      properties: {
        boundaries: {
          type: 'array',
          items: CURVE_SELECTOR,
          description: '构成闭合边界的边/草图/选择器，可选（留空沿用当前选择集）',
        },
        resolution: {
          type: 'integer',
          description: '曲面分辨率 1–3（越高越精细，默认 3；旧值 32 兼容为 3）',
        },
        options: {
          type: 'integer',
          description: 'FillSurface Options 位掩码：1 优化曲面、2 尝试成实体、4 合并实体、8 反向方向、16 反向曲面',
        },
        optimizeSurface: { type: 'boolean', description: 'Options 位 1：优化曲面' },
        tryToFormSolid: { type: 'boolean', description: 'Options 位 2：尝试形成实体' },
        mergeResult: { type: 'boolean', description: 'Options 位 4：合并结果' },
        reverseDirection: { type: 'boolean', description: 'Options 位 8：反向' },
        reverseSurface: { type: 'boolean', description: 'Options 位 16：反向曲面' },
        curvature: {
          type: 'string',
          enum: ['contact', 'tangent'],
          description: '边界曲率控制（可选）：contact 边界 mark=257，tangent 边界 mark=513',
        },
        constraintCurves: {
          type: 'array',
          items: CURVE_SELECTOR,
          description: '约束曲线/内部曲线（mark=4），可选',
        },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_fill', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_net_blend',
    description:
      '边界曲面（NetBlend）。按两个方向的曲面体/边/面生成边界曲面；' +
      '默认生成曲面，createSolid=true 尝试生成实体。每方向最多 3 条（官方 mark 档位）；' +
      '选边/特征回读偶发抖动时默认自动重试 1 次（retries 0–2）。',
    parameters: {
      type: 'object',
      properties: {
        direction1: {
          type: 'array',
          items: NET_BLEND_SELECTOR,
          maxItems: 3,
          description: '方向1 几何（曲面体/边/面，最多 3 条/组）',
        },
        direction2: {
          type: 'array',
          items: NET_BLEND_SELECTOR,
          maxItems: 3,
          description: '方向2 几何（可选，最多 3 条/组）',
        },
        createSolid: { type: 'boolean', description: '是否创建实体（Type=2 的 CreateSolid），默认 false' },
        merge: { type: 'boolean', description: 'MergeBody，默认 false' },
        featureScope: { type: 'boolean', description: 'FeatureScope，默认 false' },
        autoSelect: { type: 'boolean', description: 'AutoSelect，默认 true' },
        tessToleranceFactor: { type: 'number', description: 'TessTolFactor，默认 0.0001' },
        forceNonRational: { type: 'boolean', description: 'ForceNonRational，默认 true' },
        influence1: { type: 'integer', description: '方向1 影响类型，默认 32（官方示例值）' },
        influence2: { type: 'integer', description: '方向2 影响类型，默认 32（官方示例值）' },
        trim1: { type: 'boolean', description: '方向1 TrimCurves，默认 false' },
        trim2: { type: 'boolean', description: '方向2 TrimCurves，默认 false' },
        closed1: { type: 'boolean', description: '方向1 BlendClosed，默认 false' },
        closed2: { type: 'boolean', description: '方向2 BlendClosed，默认 false' },
        retries: {
          type: 'integer', minimum: 0, maximum: 2,
          description: '仅在 SELECT_FAILED / FEATURE_FAILED 时整轮重试次数，默认 1（0=不重试）',
        },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_net_blend', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_knit',
    description: '把多张曲面缝合成一张或缝成实体。',
    parameters: {
      type: 'object',
      properties: {
        bodies: {
          type: 'array',
          items: { type: 'string' },
          description: '要缝的曲面体名，可选；留空表示全部曲面体',
        },
        formSolid: {
          type: 'boolean',
          description: '是否尝试形成实体，默认 true；为 true 但实体数没增加会报 SEW_NO_SOLID，只要曲面请传 false',
        },
        tolerance: { type: 'number', description: '缝合公差 mm，默认 0.01' },
        ...docProp,
      },
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_stitch', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_thicken',
    description: '给曲面加厚成实体。',
    parameters: {
      type: 'object',
      properties: {
        thickness: { type: 'number', description: '厚度 mm，必须为正' },
        direction: {
          type: 'string',
          enum: ['side1', 'side2', 'both'],
          description: 'side1=沿法向一侧（默认），side2=反向，both=两侧各一半',
        },
        bodies: {
          type: 'array',
          items: { type: 'string' },
          description: '要加厚的曲面体名；留空用当前选择集',
        },
        merge: { type: 'boolean', description: '与已有实体合并，默认 false' },
        ...docProp,
      },
      required: ['thickness'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_thicken', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  tools.push(defineTool({
    name: 'sw_surf_trim',
    description:
      '剪裁曲面（标准剪裁）。可传剪裁工具名，或省略 tool 只传两个相交曲面体 bodies 自动生成 3D 交叉曲线；' +
      '默认 Surface Split Options = Split all + Natural、Remove selections。' +
      'Remove/Keep selections 需用 points 传落在要选中剪裁片上的模型坐标点 [x,y,z] mm（Remove 模式选待移除片，Keep 模式选保留片）。',
    parameters: {
      type: 'object',
      properties: {
        tool: {
          type: 'string',
          description: '剪裁工具名（草图/3D草图/平面/曲线/曲面体）；和 intersections=true 二选一',
        },
        toolKind: {
          type: 'string',
          enum: ['sketch', 'plane', 'curve', 'surface'],
          description: '可选：强制剪裁工具的选择类型，默认按 SKETCH→PLANE→CURVE→SURFACEBODY 自动试',
        },
        bodies: {
          type: 'array',
          items: { type: 'string' },
          description: '相交曲面体名列表（至少 2 个）；省略 tool 时自动用它们生成 3D 交叉曲线再剪裁',
        },
        intersections: {
          type: 'boolean',
          description: 'true=由 bodies 自动生成 3D 交叉曲线作剪裁工具；不传 tool 时默认 true',
        },
        splitAll: {
          type: 'boolean',
          description: 'Surface Split Options → Split all，默认 true（底层 BSplitSystemIn 取反）',
        },
        splitType: {
          type: 'string',
          enum: ['natural', 'linear'],
          description: 'Surface Split Options → Natural（默认）或 Linear',
        },
        removePicked: {
          type: 'boolean',
          description: 'true=Remove selections（默认），false=Keep selections',
        },
        points: {
          type: 'array',
          items: {
            type: 'array',
            items: { type: 'number' },
            minItems: 3,
            maxItems: 3,
          },
          description:
            '剪裁片参考点 [x,y,z]（模型坐标，mm），每个点落在要选中的剪裁片上：' +
            'removePicked=true 时为 Pieces to Remove，false 时为 Pieces to Keep；' +
            'Remove/Keep selections 必须提供。例：[[0,2,6],[0,8,6]]',
        },
        sew: {
          type: 'boolean',
          description: '是否缝合剪裁结果，默认 false',
        },
        ...docProp,
      },
      required: ['doc'],
      additionalProperties: false,
    },
    output: textOnly,
    timeoutMs: 180_000,
    async execute(args, exec) {
      try {
        return { text: describe(await call('surf_trim', args, exec)) }
      } catch (error) {
        return failure(error)
      }
    },
  }))

  return tools
}