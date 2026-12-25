# -*- coding: utf-8 -*-
"""
实体螺纹（自研螺旋扫掠切除，不依赖 Toolbox / 螺纹特征向导）。

────────────────────────────────────────────────────────────
为什么自己扫掠
────────────────────────────────────────────────────────────
本机 Toolbox 未注册（GetFastenerTypes 全 False），异型孔向导拿不到螺纹档位；
SolidWorks 自带的「螺纹线」特征在破解版上也不稳。改用已验证的几何等效路径：
毛坯圆柱/底孔 → 螺旋线 → 过起点垂直基准面 → 60° 截顶牙型 → 扫掠切除。

M10×1.5 外螺纹实测：切除 276.539 mm³，解析 280.058 mm³，偏差 -1.26%（剩余体积 +0.27%）。

────────────────────────────────────────────────────────────
四条实机纪律（2026-12-11 踩实，别改）
────────────────────────────────────────────────────────────
1. **牙型方向不能画反**。外螺纹的「槽」是大径处宽、向里收窄：
   槽口 = P − 牙顶宽(P/8) = 0.875P，槽底 = P − 牙底宽 = 0.25P。
   写反就切出一条尖 V 槽，体积偏小 11%、牙顶成尖脊、等效牙深反解 +0.26 mm。
   内螺纹正好相反：牙在孔壁上（牙顶宽 P/8），槽是向外收窄的。
2. **CreateLine 拒绝 <1 mm 线段**（0.6 mm→None，1.0 mm→OK）。真牙型只有
   1.25×0.92 mm，所以先 10× 作图再用 SketchModifyScale(0.1) 缩回真尺寸。
3. **轮廓面必须过螺旋线起点且垂直于曲线**（plane_on_curve）。不垂直时 SW
   把轮廓正交投影到法平面，体积按 cosθ 缩水。
4. **牙型在大径以上要留竖直延伸**（不是顺牙侧角外延），否则相邻两圈槽在
   体外合并成一条连续环槽。延伸 0.6 mm、槽口 0.875P < P 即安全。

扭转控制锁 TwistCtrlOption=0（随路径 Follow Path）；实测 0/1 × align 四组
组合切除体积完全相同，此场景不敏感，按纪律锁 0。

────────────────────────────────────────────────────────────
配合间隙 fit_clearance（3D 打印口径）
────────────────────────────────────────────────────────────
牙型整体沿径向偏移 ±clearance/2，两件配合时牙侧/牙顶各留 clearance/2，总间隙 = clearance。
  外螺纹：毛坯 Ø(d − cl)，螺旋线也建在 Ø(d − cl) 上，牙型不动 → 牙型整体向内退 cl/2
          （牙顶 = (d−cl)/2，牙底 = d3/2 − cl/2，公称时 cl=0 自动退化）
  内螺纹：底孔 Ø(d1 + cl)，螺旋线建在底孔上，槽从孔壁向外切 (d − d1 − cl)/2
          （牙顶 = (d1+cl)/2，牙根 = d/2，cl=0 时即公称内螺纹）

状态：0.5.1-alpha，2 个 op（thread / thread_table），实机待验收。
"""

import math
import re

import sw_com
from sw_forge_runtime import _sw, _target_doc, log

MM = 0.001          # 米→毫米
TAN30 = math.tan(math.radians(30))
EXT_OUT = 0.6       # 牙型在体外/孔内腔的竖直延伸
TWIST = 0           # 0=随路径 Follow Path
SCALE = 10.0        # 作图放大倍数（规避 1 mm 线段下限）

# ------------------------------------------------------------ 规格表
# GB/T 197 公制螺纹基本尺寸（d 大径 / d2 中径 / d1 小径 / d3 底径）
THREAD_SPECS = {
    (3.0, 0.5):   {"d": 3.0,  "d2": 2.675,  "d1": 2.459,  "d3": 2.387},
    (4.0, 0.7):   {"d": 4.0,  "d2": 3.545,  "d1": 3.242,  "d3": 3.141},
    (5.0, 0.8):   {"d": 5.0,  "d2": 4.480,  "d1": 4.134,  "d3": 4.019},
    (6.0, 1.0):   {"d": 6.0,  "d2": 5.350,  "d1": 4.917,  "d3": 4.773},
    (8.0, 1.25):  {"d": 8.0,  "d2": 7.188,  "d1": 6.647,  "d3": 6.466},
    (8.0, 1.0):   {"d": 8.0,  "d2": 7.350,  "d1": 6.917,  "d3": 6.773},
    (10.0, 1.5):  {"d": 10.0, "d2": 9.026,  "d1": 8.376,  "d3": 8.160},
    (10.0, 1.25): {"d": 10.0, "d2": 9.188,  "d1": 8.647,  "d3": 8.466},
    (12.0, 1.75): {"d": 12.0, "d2": 10.863, "d1": 10.106, "d3": 9.853},
    (12.0, 1.25): {"d": 12.0, "d2": 11.188, "d1": 10.647, "d3": 10.466},
}
COARSE = {3.0: 0.5, 4.0: 0.7, 5.0: 0.8, 6.0: 1.0, 8.0: 1.25, 10.0: 1.5, 12.0: 1.75}
MODES = ("external", "internal")
DEFAULT_CLEARANCE = 0.15


def _fmt(key):
    d, p = key
    return "M%gx%g" % (d, p)


def _parse(spec):
    """'M10x1.5' / 'M10×1.5' / 'M10' → ((10.0, 1.5), 规格dict)。"""
    s = str(spec or "").strip().upper().replace("×", "X").replace("*", "X").replace(" ", "")
    m = re.match(r"^M(\d+(?:\.\d+)?)(?:X(\d+(?:\.\d+)?))?$", s)
    if not m:
        raise sw_com.SwError("BAD_REQUEST：规格写成 M10x1.5 或 M10，收到 %r" % (spec,))
    d = float(m.group(1))
    p = float(m.group(2)) if m.group(2) else COARSE.get(d)
    if p is None:
        raise sw_com.SwError(
            "BAD_REQUEST：M%g 没有内置粗牙，请写明螺距（可用 %s）"
            % (d, ", ".join(_fmt(k) for k in sorted(THREAD_SPECS))))
    key = (round(d, 3), round(p, 3))
    spec_row = THREAD_SPECS.get(key)
    if spec_row is None:
        raise sw_com.SwError(
            "BAD_REQUEST：没有 %s 的尺寸（可用 %s）" % (_fmt(key), ", ".join(
                _fmt(k) for k in sorted(THREAD_SPECS))))
    return key, spec_row


def specs_table():
    return {_fmt(k): dict(v, P=k[1]) for k, v in sorted(THREAD_SPECS.items())}


# ------------------------------------------------------------ 牙型几何
def _geom(key, cl):
    d, p = key
    row = THREAD_SPECS[key]
    h_ext = (d - row["d3"]) / 2.0                 # 公称牙深 0.6134P
    w_top = 0.875 * p                             # 槽口（大径侧 / 内螺纹孔壁侧）
    w_bot_ext = w_top - 2 * h_ext * TAN30         # 外螺纹槽底（小径侧）
    d_blank = d - cl                              # 外螺纹毛坯直径
    d_bore = row["d1"] + cl                       # 内螺纹底孔直径
    # 内螺纹牙深由底孔决定 —— 这不是妥协，是 GB/T 197 的口径：
    # 内螺纹大径 D 就等于公称 d（牙根停在 r=d/2），小径被底孔放大到 d1+cl，
    # 牙自然变浅（M10×1.5 + 0.15 时 0.737，比外螺纹浅 0.18）。
    # 曾试过"牙型整体径向平移 cl/2"把牙深做成恒等 0.92，结果扫掠直接返回 None：
    # 消融显示病根是槽底宽（0.92 深时 = 0.2501），不是深度 ——
    # h0.737/w0.4615 成功、h0.920/w0.4615 也成功、h0.920/w0.2501 与 h0.850/w0.3302 全失败。
    # 槽底一旦窄过约 0.35 mm，InsertCutSwept4 就拒切（见 tests/scripts/dbg/dbg12.py）。
    h_int = (d - d_bore) / 2.0
    w_bot_int = w_top - 2 * h_int * TAN30
    return {
        "d": d, "p": p, "d2": row["d2"], "d1": row["d1"], "d3": row["d3"],
        "h_ext": h_ext, "w_top": w_top, "w_bot_ext": w_bot_ext,
        "d_blank": d_blank, "d_bore": d_bore, "h_int": h_int, "w_bot_int": w_bot_int,
        "d_root_int": d_bore + 2 * h_int,          # 内螺纹牙根直径 = d（公称大径）
        "clearance": cl,
    }


def _check(g, mode):
    if g["clearance"] < 0:
        raise sw_com.SwError("BAD_REQUEST：fit_clearance_mm 不能为负")
    if mode == "external":
        if g["d_blank"] <= g["d3"]:
            raise sw_com.SwError(
                "BAD_REQUEST：间隙 %.2f 过大，毛坯 Ø%.3f 已小于公称底径 Ø%.3f"
                % (g["clearance"], g["d_blank"], g["d3"]))
        if g["w_bot_ext"] <= 0:
            raise sw_com.SwError("BAD_REQUEST：牙型槽底宽 %.4f ≤ 0，规格或间隙不合理"
                                 % g["w_bot_ext"])
    else:
        if g["d_bore"] >= g["d"]:
            raise sw_com.SwError(
                "BAD_REQUEST：间隙 %.2f 过大，底孔 Ø%.3f 已达到公称大径 Ø%.3f"
                % (g["clearance"], g["d_bore"], g["d"]))
        if g["w_bot_int"] <= 0:
            raise sw_com.SwError(
                "BAD_REQUEST：内螺纹槽底宽 %.4f ≤ 0（间隙 %.2f 偏大）"
                % (g["w_bot_int"], g["clearance"]))


def _analytic(key, cl, turns, mode):
    """一阶解析切除体积：V = ∫ w(a)·n_turns·sqrt((2πr)²+P²) da。

    把牙槽当沿螺旋线法向扫出的窗口，r 随深度变，故不能直接用 面积×长度。
    忽略端部不完整圈与 2.7° 螺旋角法向收缩，验收口径 ≤1.5%。
    """
    g = _geom(key, cl)
    p = g["p"]
    if mode == "external":
        # 槽从毛坯表面往里切：r 随深度减小
        r0, depth, sign = g["d_blank"] / 2.0, g["h_ext"], -1.0
    else:
        # 槽从孔壁往外切：r 随深度增大
        r0, depth, sign = g["d_bore"] / 2.0, g["h_int"], 1.0
    steps = 4000
    da = depth / steps
    total = 0.0
    for i in range(steps):
        a = (i + 0.5) * da
        w = g["w_top"] - 2 * a * TAN30
        r = r0 + sign * a
        total += w * turns * math.sqrt((2 * math.pi * r) ** 2 + p ** 2) * da
    return total


# ------------------------------------------------------------ 底层动作
def _select_sketch(doc, name):
    return bool(sw_com.select_by_id2(doc, name, "SKETCH", append=False))


def _feat_helix(doc, sketch_name, height_mm, pitch_mm):
    """自己建螺旋线（不 import ops_feature —— 见文件头的 sys.path 纪律）。

    `IModelDoc2.InsertHelix(Reversed, Clockwise, TaperOutward, TaperInward,
    HeightType, Height, Pitch, Revolutions, StartAngle, TaperAngle)` 十参全 double，
    长度用米、角度用弧度；返 None，特征名只能从树差集里找。
    坑：选中草图后读特征树会阻塞，所以 before 必须在选中前取、调用后先清选择集。
    返回 (特征名, 圈数)。
    """
    rev = float(height_mm) / float(pitch_mm)
    before = set(n for n, _k, _f in sw_com.tree_items(doc))
    sw_com._clear_selection(doc)
    if not _select_sketch(doc, sketch_name):
        raise sw_com.SwError("SELECT_FAILED：选不上螺旋线草图 %s" % sketch_name)
    doc.InsertHelix(False, False, False, False, 0,
                    float(height_mm) * MM, float(pitch_mm) * MM, rev, 0.0, 0.0)
    sw_com._clear_selection(doc)
    for n, _k, _f in sw_com.tree_items(doc):
        if n in before:
            continue
        if "螺旋线" in n or "helix" in (n or "").lower():
            return n, rev
    raise sw_com.SwError("HELIX_FAILED：InsertHelix 之后特征树里没有螺旋线")


def _plane_on_curve(doc, curve, point_mm):
    """过曲线上某点、垂直于曲线的基准面（sw_com 里已有，直接用）。"""
    got = sw_com.plane_on_curve(doc, curve=curve, point_mm=point_mm)
    return got["name"] if isinstance(got, dict) else str(got)


def _draw_groove(doc, plane_name, start_mm, corners_a_y, label):
    """在过起点的垂直基准面上画六点牙型（10× 作图 + 缩放回真尺寸）。

    corners_a_y 是 [(轴向 a, 径向 y), ...]（毫米，真尺寸），
    a 沿螺旋轴向、y 沿径向（从起点向外为正）。
    """
    sp = [float(v) for v in start_mm]
    r0 = math.hypot(sp[0], sp[1]) or 1.0
    radial = [sp[0] / r0, sp[1] / r0, 0.0]
    axial = [0.0, 0.0, 1.0]

    pts = []
    for a, y in corners_a_y:
        pts.append([sp[i] + (a * axial[i] + y * radial[i]) * SCALE for i in range(3)])

    sw_com._clear_selection(doc)
    plf = sw_com.find_feature(doc, plane_name)
    if plf is None or not sw_com._select(plf):
        raise sw_com.SwError("SELECT_FAILED：选不中轮廓基准面 %s" % plane_name)
    sm = doc.SketchManager
    sm.InsertSketch(True)
    mat16 = sw_com._sketch_matrix(sm)
    local = sw_com._model_to_sketch_local(mat16, pts)
    for i in range(len(local)):
        a, b = local[i], local[(i + 1) % len(local)]
        if sm.CreateLine(a[0] * MM, a[1] * MM, 0, b[0] * MM, b[1] * MM, 0) is None:
            raise sw_com.SwError(
                "COM_ERROR：%s 第 %d 条线画不出（长 %.3f mm，本机下限 1 mm）"
                % (label, i + 1, math.dist(a[:2], b[:2])))
    sm.InsertSketch(True)
    feat = sw_com._value(doc.Extension, "GetLastFeatureAdded")
    sk_name = str(sw_com._value(feat, "Name"))
    if not doc.SketchModifyScale(1.0 / SCALE):
        raise sw_com.SwError("COM_ERROR：%s 的 SketchModifyScale 返回 False" % label)
    return sk_name


def _sweep_cut(doc, profile_name, path_name, label):
    sw_com._clear_selection(doc)
    if not sw_com.select_by_id2(doc, profile_name, "SKETCH", append=False):
        raise sw_com.SwError("SELECT_FAILED：选不中轮廓 %s" % profile_name)
    hit = ""
    for kind in ("REFERENCECURVES", "SKETCH"):
        if sw_com.select_by_id2(doc, path_name, kind, append=True):
            hit = kind
            break
    if not hit:
        raise sw_com.SwError("SELECT_FAILED：选不中螺旋路径 %s" % path_name)
    cut = sw_com._value(
        doc.FeatureManager, "InsertCutSwept4",
        True, False, TWIST, False, False, 0, 0, False,
        0.0, 0.0, 0, 0, True, True, 0.0, False, False, False, False)
    if cut is None:
        raise sw_com.SwError(
            "COM_ERROR：%s 扫掠切除返回 None（轮廓未闭合 / 病理自交 / 路径不连续）" % label)
    return str(sw_com._value(cut, "Name")), hit


def _rename(doc, feat_name, new_name):
    if not new_name or not feat_name or new_name == feat_name:
        return feat_name
    try:
        feat = sw_com.find_feature(doc, feat_name)
        if feat is None:
            return feat_name
        feat.Name = new_name
        return new_name
    except Exception as exc:  # noqa: BLE001
        log("thread 改名失败 %s -> %s：%s" % (feat_name, new_name, exc))
        return feat_name


# ------------------------------------------------------------ 两种模式
def _build_external(doc, key, g, length_mm):
    """毛坯 Ø(d−cl) × L 圆柱 + 螺旋牙槽扫掠切除（1 圆柱 + 1 切除）。"""
    sk = sw_com.sketch(doc, on="front", entities=[
        {"type": "circle", "center": [0, 0], "radius": g["d_blank"] / 2.0}])["name"]
    sw_com.extrude(doc, sketch_name=sk, depth_mm=length_mm, end="blind")

    hname, turns = _feat_helix(doc, sk, length_mm, g["p"])
    # 螺旋线从草图圆的 X 轴顶点长起；front 平面上草图局部坐标 = 模型坐标（z=0）。
    sp = [g["d_blank"] / 2.0, 0.0, 0.0]
    plname = _plane_on_curve(doc, hname, sp)
    half_top, half_bot = g["w_top"] / 2.0, g["w_bot_ext"] / 2.0
    corners = [(-half_top, EXT_OUT), (half_top, EXT_OUT),
               (half_top, 0.0), (half_bot, -g["h_ext"]),
               (-half_bot, -g["h_ext"]), (-half_top, 0.0)]
    sk_name = _draw_groove(doc, plname, sp, corners, "外螺纹牙型")
    cut_name, path_kind = _sweep_cut(doc, sk_name, hname, "外螺纹扫掠")
    cut_name = _rename(doc, cut_name, "%s外螺纹" % _fmt(key))
    return {"feature": cut_name, "sketch": sk_name, "helix": hname, "plane": plname,
            "pathKind": path_kind, "turns": turns, "startPointMm": sp}


def _build_internal(doc, key, g, depth_mm, positions):
    """底孔 Ø(d1+cl) 贯通 + 逐孔螺旋牙槽扫掠切除（1 底孔 + 每孔 1 切除）。"""
    bore_entities = [{"type": "circle", "center": [p[0], p[1]], "radius": g["d_bore"] / 2.0}
                     for p in positions]
    sk0 = sw_com.sketch(doc, on="front", entities=bore_entities)["name"]
    bore = sw_com.extrude(doc, sketch_name=sk0, depth_mm=depth_mm, end="through_all", cut=True)
    bore_name = _rename(doc, bore.get("name"), "Ø%g底孔-%s" % (g["d_bore"], _fmt(key)))

    half_top, half_bot = g["w_top"] / 2.0, g["w_bot_int"] / 2.0
    corners = [(-half_top, -EXT_OUT), (half_top, -EXT_OUT),
               (half_top, 0.0), (half_bot, g["h_int"]),
               (-half_bot, g["h_int"]), (-half_top, 0.0)]

    holes, feats = [], [{"role": "bore", "name": bore_name, "sketch": sk0,
                         "diameter_mm": g["d_bore"], "end": "through_all"}]
    for i, p in enumerate(positions):
        # 单孔小圆草图 → 螺旋线（靠这张草图定位，不会跑回全局原点）
        rr = g["d_bore"] / 2.0
        skc = sw_com.sketch(doc, on="front", entities=[
            {"type": "circle", "center": [p[0], p[1]], "radius": rr}])
        # 螺旋线起点 = 草图圆的 X 轴顶点（front 平面局部坐标 = 模型坐标）
        local_start = [[p[0] + rr, p[1], 0.0]]
        if skc.get("transform"):
            try:
                sp = sw_com._sketch_to_model(skc["transform"], local_start)[0]
            except Exception:  # noqa: BLE001
                sp = list(local_start[0])
        else:
            sp = list(local_start[0])
        hname, turns = _feat_helix(doc, skc["name"], depth_mm, g["p"])
        plname = _plane_on_curve(doc, hname, sp)
        sk_name = _draw_groove(doc, plname, sp, corners, "内螺纹牙型%d" % (i + 1))
        cut_name, path_kind = _sweep_cut(doc, sk_name, hname, "内螺纹扫掠%d" % (i + 1))
        cut_name = _rename(doc, cut_name, "%s内螺纹-%d" % (_fmt(key), i + 1))
        feats.append({"role": "thread", "name": cut_name, "sketch": sk_name,
                      "helix": hname, "plane": plname, "pathKind": path_kind,
                      "turns": round(turns, 4), "hole": "H%d" % (i + 1)})
        holes.append({"id": "H%d" % (i + 1), "position_mm": p,
                      "minor_dia_mm": g["d_bore"], "depth_mm": depth_mm,
                      "major_dia_mm": g["d"], "pitch_mm": g["p"]})
    return bore_name, feats, holes


# ------------------------------------------------------------ op 入口
def thread(args):
    """实体螺纹：external（螺栓轴）/ internal（螺母孔）。单位 mm。"""
    doc = _target_doc(_sw(args), args)
    key, _row = _parse(args.get("spec"))
    mode = str(args.get("mode") or "external").strip().lower()
    if mode not in MODES:
        raise sw_com.SwError("BAD_REQUEST：mode 只能是 %s，收到 %r" % (list(MODES), mode))
    cl = args.get("fit_clearance_mm")
    cl = DEFAULT_CLEARANCE if cl is None else float(cl)
    length = float(args.get("length_mm") or 20.0)
    if length <= 0:
        raise sw_com.SwError("BAD_REQUEST：length_mm 必须为正")

    g = _geom(key, cl)
    _check(g, mode)

    if mode == "external":
        info = _build_external(doc, key, g, length)
        v_cyl = math.pi * (g["d_blank"] / 2.0) ** 2 * length
        removed = _analytic(key, cl, info["turns"], "external")
        return {
            "ok": True, "op": "thread", "mode": mode, "spec": _fmt(key),
            "clearanceMm": cl, "lengthMm": length,
            "geometry": _geom_out(g), "features": [
                {"role": "blank", "diameter_mm": g["d_blank"], "length_mm": length},
                {"role": "thread", "name": info["feature"], "sketch": info["sketch"],
                 "helix": info["helix"], "plane": info["plane"],
                 "pathKind": info["pathKind"], "turns": round(info["turns"], 4)},
            ],
            "cutFeatureCount": 1,
            "blankVolumeMm3": round(v_cyl, 6),
            "threadCutMm3": round(removed, 3),
            "analyticVolumeMm3": round(v_cyl - removed, 3),
            "dfmHoles": [],
            "message": "%s 外螺纹：毛坯 Ø%.2f × %.1f，%d 圈，间隙 %.2f mm"
                       % (_fmt(key), g["d_blank"], length, round(info["turns"]), cl),
        }

    raw = args.get("positions") or []
    if isinstance(raw, (list, tuple)) and raw and not isinstance(raw[0], (list, tuple)):
        raw = [raw]
    if not raw:
        raise sw_com.SwError("BAD_REQUEST：internal 模式要给 positions:[[x, y, z], ...]")
    positions = []
    for i, p in enumerate(raw):
        vals = [float(v) for v in p[:3]]
        if len(vals) != 3:
            raise sw_com.SwError("BAD_REQUEST：positions[%d] 要 [x, y, z] mm" % i)
        positions.append(vals)

    bore_name, feats, holes = _build_internal(doc, key, g, length, positions)
    removed_each = _analytic(key, cl, length / g["p"], "internal")
    return {
        "ok": True, "op": "thread", "mode": mode, "spec": _fmt(key),
        "clearanceMm": cl, "lengthMm": length,
        "geometry": _geom_out(g),
        "boreFeature": bore_name,
        "features": feats,
        "cutFeatureCount": len(feats),
        "count": len(positions),
        "threadCutMm3Each": round(removed_each, 3),
        "threadCutMm3Total": round(removed_each * len(positions), 3),
        "holes": holes,
        "dfmHoles": [{"id": h["id"], "diameter_mm": h["minor_dia_mm"],
                      "depth_mm": h["depth_mm"]} for h in holes],
        "message": "%s 内螺纹：底孔 Ø%.2f × %.1f，%d 个孔，间隙 %.2f mm"
                   % (_fmt(key), g["d_bore"], length, len(positions), cl),
    }


def _geom_out(g):
    return {
        "d_mm": g["d"], "p_mm": g["p"], "d2_mm": g["d2"],
        "d1_mm": g["d1"], "d3_mm": g["d3"],
        "dBlankMm": round(g["d_blank"], 4), "dBoreMm": round(g["d_bore"], 4),
        "dRootIntMm": round(g["d_root_int"], 4),
        "hExtMm": round(g["h_ext"], 4), "hIntMm": round(g["h_int"], 4),
        "grooveTopMm": round(g["w_top"], 4),
        "grooveBotExtMm": round(g["w_bot_ext"], 4),
        "grooveBotIntMm": round(g["w_bot_int"], 4),
        "crestMm": round(g["p"] - g["w_top"], 4),
        "radialGapMm": round((g["d_bore"] - g["d_blank"]) / 2.0, 4),
        "twist": TWIST, "draftScale": SCALE,
    }


def table(args):
    """吐内置螺纹规格表（前端 / 文档 / DFM 联动用）。"""
    specs = specs_table()
    return {"ok": True, "op": "thread_table",
            "standard": "GB/T 197", "specs": specs,
            "message": "GB/T 197 内置 %d 档：%s" % (len(specs), ", ".join(specs))}


OPS = {
    "thread": thread,
    "thread_table": table,
}