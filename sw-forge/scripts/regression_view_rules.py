# -*- coding: utf-8 -*-
"""工程图派生视图写前校验离线回归（T28，2026-12-29）。

覆盖（不连 SolidWorks，纯函数 + 伪 COM 打桩）：
1. view_rules.normalize_mode：默认值、别名、布尔、非法值；
2. check_detail_scale：放大/相等/缩小、父比例读不到、请求比例非法、off 关闭；
3. check_section_inside：框内通过、外延 3 mm 容差内通过、越界 warn/fail、
   outline/scale 读不到、端点格式非法、扁平数组格式；
4. op 层接线：dwg_detail_view 比例不过直接抛 DETAIL_SCALE_NOT_GREATER、
   父比例读不到不硬拦；drawing_section 越界在 fail 下抛
   SECTION_OUTSIDE_PARENT_VIEW、在 warn 下降级告警放行并回 outlineGate。

运行：
  python.exe scripts/regression_view_rules.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = str(ROOT / "packages" / "core" / "py")
DRAWING = str(ROOT / "packages" / "drawing" / "py")
for _p in (DRAWING, CORE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import forge_server  # noqa: E402,F401
import ops_detail  # noqa: E402
import ops_drawing  # noqa: E402
import sw_com  # noqa: E402
import view_rules  # noqa: E402

PASS = 0


def ok(name):
    global PASS
    PASS += 1
    print("  PASS", name)


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_raises(fn, needle):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        text = "%s: %s" % (type(exc).__name__, exc)
        expect(needle in text, "异常文本里没有 %r：%s" % (needle, text))
        return exc
    raise AssertionError("应当抛错但没有：%r" % (needle,))


# ---------------------------------------------------------------- 1. normalize_mode

def case_modes():
    expect(view_rules.normalize_mode(None, default="fail") == "fail", "None 应取 default")
    expect(view_rules.normalize_mode("", default="warn") == "warn", "空串应取 default")
    ok("normalize_mode：None/空串取默认值")

    pairs = [("warning", "warn"), ("strict", "fail"), ("error", "fail"),
             ("false", "off"), ("0", "off"), ("skip", "off"),
             ("true", "warn"), ("1", "warn"), ("on", "fail"), ("AUTO", "warn")]
    for raw, want in pairs:
        got = view_rules.normalize_mode(raw, default="warn")
        expect(got == want, "别名 %r 应为 %r，实得 %r" % (raw, want, got))
    ok("normalize_mode：warning/strict/error/false/true 等别名")

    expect(view_rules.normalize_mode(True, "off") == "warn", "True 应为 warn")
    expect(view_rules.normalize_mode(False, "warn") == "off", "False 应为 off")
    ok("normalize_mode：布尔值映射")

    expect_raises(lambda: view_rules.normalize_mode("maybe", "warn"), "ValueError")
    ok("normalize_mode：非法值抛 ValueError")


# ---------------------------------------------------------------- 2. check_detail_scale

def case_detail_scale():
    r = view_rules.check_detail_scale(2.0, 1.0, "fail")
    expect(r["status"] == "pass" and r["ok"], "2.0 > 1.0 应 pass：%s" % r)
    expect(r["ratio"] == 2.0, "ratio 应为 2.0，实得 %r" % r.get("ratio"))
    ok("detail_scale：2:1 对 1:1 通过")

    r = view_rules.check_detail_scale(1.0, 1.0, "fail")
    expect(r["status"] == "fail", "1.0 == 1.0 应 fail：%s" % r)
    expect(r["code"] == view_rules.DETAIL_SCALE_NOT_GREATER, "失败码不对：%s" % r["code"])
    ok("detail_scale：比例相等判 DETAIL_SCALE_NOT_GREATER")

    r = view_rules.check_detail_scale(0.5, 1.0, "fail")
    expect(r["status"] == "fail" and r["code"] == view_rules.DETAIL_SCALE_NOT_GREATER,
           "0.5 < 1.0 应 fail：%s" % r)
    ok("detail_scale：缩小比例判失败")

    r = view_rules.check_detail_scale(4.0, None, "fail")
    expect(r["status"] == "unknown", "父比例读不到应 unknown：%s" % r)
    expect(r["code"] == view_rules.DETAIL_SCALE_UNREADABLE, "code 不对：%s" % r["code"])
    ok("detail_scale：父比例读不到判 unknown（不冒充通过）")

    r = view_rules.check_detail_scale(0, 1.0, "fail")
    expect(r["status"] == "fail" and r["code"] == "BAD_REQUEST", "请求比例 0 应 BAD_REQUEST：%s" % r)
    ok("detail_scale：请求比例非法判 BAD_REQUEST")

    r = view_rules.check_detail_scale(1.0, 1.0, "off")
    expect(r["status"] == "pass", "off 应直接 pass：%s" % r)
    ok("detail_scale：off 关闭校验")


# ---------------------------------------------------------------- 3. check_section_inside

VIEW_CENTER = (0.0, 0.0, 0.0)  # 与 VIEW 一致：模型 bbox 中心在原点
VIEW = {"name": "工程图视图1", "outlineMm": [0.0, 0.0, 100.0, 80.0],
        "positionMm": [50.0, 40.0, 0.0], "scale": 1.0}


def case_section():
    r = view_rules.check_section_inside([[0, 0], [50, 0]], VIEW, "warn", model_center_mm=VIEW_CENTER)
    expect(r["status"] == "pass", "两端都在框内应 pass：%s" % r)
    expect(r["paperMm"] == [[50.0, 40.0], [100.0, 40.0]], "换算结果不对：%s" % r["paperMm"])
    ok("section：端点落在父视图内通过")

    r = view_rules.check_section_inside([[0, 0], [53, 0]], VIEW, "warn", model_center_mm=VIEW_CENTER)
    expect(r["status"] == "pass", "外延 3 mm 应仍在容差内：%s" % r)
    expect(r["maxOverMm"] == 3.0, "越界量应为 3.0：%r" % r.get("maxOverMm"))
    ok("section：外延 3 mm（≤4 mm 容差）通过")

    r = view_rules.check_section_inside([[0, 0], [70, 0]], VIEW, "warn", model_center_mm=VIEW_CENTER)
    expect(r["status"] == "warn", "越界 20 mm 在 warn 模式应只告警：%s" % r)
    expect(r["code"] == view_rules.SECTION_OUTSIDE, "code 不对：%s" % r["code"])
    expect(r["ok"] is False, "warn 不应 ok")
    ok("section：越界在 warn 模式降级告警")

    r = view_rules.check_section_inside([[0, 0], [70, 0]], VIEW, "fail", model_center_mm=VIEW_CENTER)
    expect(r["status"] == "fail", "越界在 fail 模式应失败：%s" % r)
    ok("section：越界在 fail 模式判失败")

    bad = {"name": "V", "outlineMm": None, "positionMm": [0, 0], "scale": 1.0}
    r = view_rules.check_section_inside([[0, 0], [1, 1]], bad, "warn")
    expect(r["status"] == "unknown" and r["code"] == view_rules.SECTION_UNREADABLE,
           "缺 outline 应 unknown：%s" % r)
    ok("section：outline 读不到判 unknown")

    no_scale = {"name": "V", "outlineMm": [0, 0, 10, 10], "positionMm": [0, 0], "scale": None}
    r = view_rules.check_section_inside([[0, 0], [1, 1]], no_scale, "warn")
    expect(r["status"] == "unknown" and r["code"] == view_rules.SECTION_UNREADABLE,
           "缺 scale 应 unknown：%s" % r)
    ok("section：视图比例读不到判 unknown")

    r = view_rules.check_section_inside("oops", VIEW, "warn", model_center_mm=VIEW_CENTER)
    expect(r["status"] == "fail" and r["code"] == "BAD_REQUEST",
           "端点格式非法应 BAD_REQUEST：%s" % r)
    ok("section：端点格式非法判 BAD_REQUEST")

    r = view_rules.check_section_inside([0, 0, 10, 0], VIEW, "warn", model_center_mm=VIEW_CENTER)
    expect(r["status"] == "pass", "扁平 [x1,y1,x2,y2] 应可用：%s" % r)
    ok("section：扁平数组格式兼容")

    # 精确换算靠 model_center_mm：实机验证视图 Position 就是模型 bbox 中心的图纸落点
    # （outline 中心 == Position）。近似式拿 Position 当模型原点会误判（实测 5.10 mm）；
    # ModelToSketchTransform 也不通（平移量是 −Position，映射到草图局部系）。
    offset_view = {"name": "V", "outlineMm": [40.0, 30.0, 190.0, 410.0],
                   "positionMm": [113.8368, 317.9], "scale": 1.0}
    center = [55.0, 58.5, 51.5]
    r = view_rules.check_section_inside([[55, 58.5], [60, 58.5]], offset_view, "warn",
                                        model_center_mm=center)
    expect(r["status"] == "pass", "带中心应精确通过：%s" % r)
    expect(r["method"] == "model_center", "应走中心换算：%s" % r.get("method"))
    expect(abs(r["paperMm"][0][0] - 113.8368) < 1e-3 and abs(r["paperMm"][0][1] - 317.9) < 1e-3,
           "bbox 中心应落在视图 Position 上：%s" % r["paperMm"])
    ok("section：model_center_mm 精确换算（中心落在 Position）")

    r = view_rules.check_section_inside([[255, 58.5], [255, 80]], offset_view, "warn",
                                        model_center_mm=center)
    expect(r["status"] == "warn" and r["code"] == view_rules.SECTION_OUTSIDE,
           "带中心时越界仍应告警：%s" % r)
    ok("section：model_center_mm 下仍能抓越界")

    r = view_rules.check_section_inside([[0, 0], [50, 0]], offset_view, "warn")
    expect(r["status"] == "unknown" and r["code"] == view_rules.SECTION_GATE_APPROX,
           "缺中心应跳过判定：%s" % r)
    expect(r["paperMm"] is not None, "缺中心也要给近似落点供人看：%s" % r)
    ok("section：缺 model_center_mm 跳过判定、不误报越界")


# ---------------------------------------------------------------- 4. op 层接线

def _detail_fake_drw(parent_scale):
    class V(object):
        def Name(self):
            return "工程图视图1"

        def Type(self):
            return 1

        def GetType(self):
            return 1

        def GetReferencedModelName(self):
            return "m.SLDPRT"

        def GetOutline(self):
            return (0.0, 0.0, 0.1, 0.08)

        def Position(self):
            return (0.05, 0.04, 0.0)

        def ScaleDecimal(self):
            return parent_scale

        def GetNextView(self):
            return None

        def GetDetail(self):
            return None

    class D(object):
        def GetFirstView(self):
            return V()

        def GetCurrentSheet(self):
            return None

    return D()


def case_detail_op():
    saved = (ops_detail._sw, ops_detail._drawing_doc, sw_com._clear_selection)
    try:
        drw = _detail_fake_drw(2.0)
        ops_detail._sw = lambda args: None
        ops_detail._drawing_doc = lambda sw, args: drw
        sw_com._clear_selection = lambda *a, **k: None

        args = {"centerMm": [0, 0], "radiusMm": 10, "scale": 1.0}
        expect_raises(lambda: ops_detail.dwg_detail_view(args), "DETAIL_SCALE_NOT_GREATER")
        ok("dwg_detail_view：比例 1.0 对父 2.0 直接抛 DETAIL_SCALE_NOT_GREATER")

        args_bad_mode = {"centerMm": [0, 0], "radiusMm": 10, "scale": 4.0, "scaleGate": "maybe"}
        expect_raises(lambda: ops_detail.dwg_detail_view(args_bad_mode), "BAD_REQUEST")
        ok("dwg_detail_view：非法 scaleGate 抛 BAD_REQUEST")

        drw2 = _detail_fake_drw(None)
        ops_detail._drawing_doc = lambda sw, args: drw2
        args_unknown = {"centerMm": [0, 0], "radiusMm": 10, "scale": 4.0}
        expect_raises(lambda: ops_detail.dwg_detail_view(args_unknown), "ACTIVATE_FAILED")
        ok("dwg_detail_view：父比例读不到不硬拦（继续走到后续步骤）")
    finally:
        ops_detail._sw, ops_detail._drawing_doc, sw_com._clear_selection = saved


VIEW_ROW = {"name": "工程图视图1", "outlineMm": [0.0, 0.0, 100.0, 80.0],
            "positionMm": [50.0, 40.0, 0.0], "scale": 1.0}


def case_section_op():
    saved = (ops_drawing._sw, ops_drawing._target_doc, sw_com._drawing_views,
             sw_com.drawing_create_section, sw_com.doc_title)
    created = {}

    def fake_create(drw, **kw):
        created.update(kw)
        return {"name": "剖面视图 A-A", "label": kw.get("label") or "A"}

    try:
        ops_drawing._sw = lambda args: object()
        ops_drawing._target_doc = lambda sw, args: object()
        sw_com._drawing_views = lambda drw, include_sheet=True: [dict(VIEW_ROW)]
        sw_com.drawing_create_section = fake_create
        sw_com.doc_title = lambda drw: "t.SLDDRW"

        base = {"parentView": "工程图视图1", "line": [[0, 0], [70, 0]], "place": [200, 100],
            "modelCenterMm": [0, 0, 0]}
        expect_raises(lambda: ops_drawing.drawing_section(dict(base, outlineGate="fail")),
                      "SECTION_OUTSIDE_PARENT_VIEW")
        expect(not created, "fail 时不应真的建剖视图")
        ok("drawing_section：越界在 outlineGate=fail 下抛 SECTION_OUTSIDE_PARENT_VIEW")

        res = ops_drawing.drawing_section(dict(base, outlineGate="warn"))
        expect(created.get("parent_view") == "工程图视图1", "warn 时应继续建剖视图：%s" % created)
        gate = res.get("outlineGate") or {}
        expect(gate.get("status") == "warn", "回包 outlineGate.status 应为 warn：%s" % gate)
        expect(gate.get("code") == view_rules.SECTION_OUTSIDE, "回包 code 不对：%s" % gate)
        ok("drawing_section：越界在 outlineGate=warn 下降级放行并回 outlineGate")
    finally:
        (ops_drawing._sw, ops_drawing._target_doc, sw_com._drawing_views,
         sw_com.drawing_create_section, sw_com.doc_title) = saved


def main():
    print("工程图派生视图写前校验回归（T28）")
    case_modes()
    case_detail_scale()
    case_section()
    case_detail_op()
    case_section_op()
    print("视图写前校验回归：%d 项 PASS" % PASS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
