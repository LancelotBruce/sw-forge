/**
 * sw_feat_hole_toolbox / _table 工具层冒烟（不连 SolidWorks）。
 * node scripts/smoke-hole-toolbox.mjs
 *
 * 防回归点：
 *   - schema 暴露 tap / pipetap 与 thread_depth_mm；
 *   - tap 输出走螺纹分支（底孔/螺纹深/底孔深、threadProps 毫米换算）；
 *   - table 枚举接受 tap / pipetap；
 *   - 参数原样透传给 hole_wizard（尤其 thread_depth_mm 不被 additionalProperties 丢掉）。
 */
import assert from 'node:assert/strict'
import { makeFeatureTools } from '../packages/feature/lib/tools/feature.js'

const calls = []
const fakeCall = async (op, args) => {
  calls.push([op, args])
  if (op === 'hole_wizard_table') {
    return {
      standardIndex: 13,
      standard: 'GB',
      types: { tap: 4, pipetap: 3 },
      fasteners: {
        tap: [{ index: 359, name: '螺纹孔（装饰螺纹线，默认）' }],
        pipetap: [{ index: 360, name: '锥形管螺纹' }],
      },
    }
  }
  assert.equal(op, 'hole_wizard')
  return {
    ok: true,
    op: 'hole_wizard',
    engine: 'toolbox-wizard',
    type: 'tap',
    size: 'M6',
    fit: 'medium',
    standard: 'GB（索引 13）',
    fastener: 359,
    fastenerName: '螺纹孔（装饰螺纹线，默认）',
    end: 'blind',
    depthMm: 15,
    threadDepthMm: 12,
    tapDrillDiaMm: 5.0,
    threadProps: {
      Type: 46,
      TapDrillDiameter: 0.005,
      TapDrillDepth: 0.015,
      ThreadDepth: 0.012,
      ThreadDiameter: 0.006,
      CosmeticThreadType: 1,
    },
    feature: 'M6 螺纹孔1',
    sketch: 'M6 孔位草图1',
    features: [{ role: 'wizard', name: 'M6 螺纹孔1' }],
    volumeDeltaMm3: -304.356,
    verify: { ok: true, message: '实测 304.4 mm³ ÷ 解析 294.5 mm³ = 1.03 倍（可接受 0.5–2.0 倍）', finalRatio: 1.033 },
    notes: [],
    message: '异型孔向导 M6：1 个孔，引擎=toolbox-wizard，切除 -304.4 mm³',
  }
}

const tools = makeFeatureTools({ call: fakeCall })
const byName = new Map(tools.map((t) => [t.name, t]))

const hw = byName.get('sw_feat_hole_toolbox')
assert.ok(hw, '缺 sw_feat_hole_toolbox')
assert.deepEqual(hw.parameters.properties.type.enum,
  ['counterbore', 'countersink', 'hole', 'tap', 'pipetap'])
assert.ok(hw.parameters.properties.thread_depth_mm, '缺 thread_depth_mm 参数')
assert.ok(hw.parameters.properties.thread_depth_mm.description.includes('必须小于 depth_mm'))
assert.ok(hw.description.includes('thread_depth_mm'))
assert.ok(hw.description.includes('pipetap'))

const table = byName.get('sw_feat_hole_toolbox_table')
assert.ok(table, '缺 sw_feat_hole_toolbox_table')
assert.deepEqual(table.parameters.properties.type.enum,
  ['counterbore', 'countersink', 'hole', 'tap', 'pipetap'])

const args = {
  doc: 'x.SLDPRT',
  type: 'tap',
  size: 'M6',
  end: 'blind',
  depth_mm: 15,
  thread_depth_mm: 12,
  positions: [[0, 0, 30]],
  face_point_mm: [0, 0, 30],
  face_normal: [0, 0, 1],
  fallback: false,
}
const out = await hw.execute(args, {})
assert.equal(calls[0][0], 'hole_wizard')
assert.equal(calls[0][1].thread_depth_mm, 12, 'thread_depth_mm 没透传到 hole_wizard')
assert.match(out.text, /孔型：tap M6/)
assert.match(out.text, /螺纹：底孔 Ø5 mm，螺纹深 12 mm，底孔深 15 mm/)
assert.match(out.text, /孔位草图：M6 孔位草图1/)
assert.match(out.text, /螺纹属性：Type=46，TapDrillDiameter=5 mm，TapDrillDepth=15 mm，ThreadDepth=12 mm，ThreadDiameter=6 mm，CosmeticThreadType=1/)
assert.match(out.text, /自校验：通过/)

const tabOut = await table.execute({ type: 'tap' }, {})
assert.equal(calls[1][0], 'hole_wizard_table')
assert.match(tabOut.text, /tap（generic=4）/)
assert.match(tabOut.text, /359 = 螺纹孔/)

console.log('smoke-hole-toolbox: PASS')