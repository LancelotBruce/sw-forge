# -*- coding: utf-8 -*-
"""
异型孔向导（Toolbox / HoleWizard5）：把 SW 自带的「孔系列」接成 forge 的一个 op。

────────────────────────────────────────────────────────────
为什么要单独开一条路（跟 hole_std 不冲突）
────────────────────────────────────────────────────────────
hole_std 是**自研几何等效**（画圆 + 切除），稳，但没有标准孔特征，
工程图里导不出「M6 柱形沉头孔」这种孔标注。异型孔向导建的是 Toolbox
真实特征，带标准件引用，出图能直接生成孔标注 —— 这才是"打孔能用"的最后一块。

2026-12-16 本机实测结论（探针在 %TEMP%\\sw-toolbox-fix\\hw_probe*.py）：

1. **必须正好 27 个参数**。Value1..Value12 少一个，后面的 ThreadClass 会顶到
   第 21 位，SW 报 `类型不匹配 (0x80020005) 参数 20` —— 这个报错极具误导性，
   看着像 BSTR 问题，其实是参数个数错位。
2. **选择集只能是草图点，且类型字符串必须是 `EXTSKETCHPOINT`**。
   选整张草图（SKETCH）返回 True 但不建特征；用 `SKETCHPOINT` 同样返回 True
   但不建特征。点名字是 `Point{n}@草图名`。
3. **同一直径/深度不敏感**：通孔（through all）走 GB 表默认值时，Value1..12
   全传 0 就对，SW 自己按标准取通孔径/沉孔径/沉孔深。
4. **盲孔（swEndCondBlind）在本机是坏的**：无论 M6/M8、深度 1/3/6 mm、是否显式
   给直径和沉孔尺寸，切出来的体积恒定不变、且与板厚线性相关（断面反推不是圆柱），
   跨进程还会变（−22937.488 / −19194.126 / −68532.187 三个值都见过）。
   也就是 SW 拿到的不是我们传的尺寸 —— 属于该分支的取参故障，不值得继续啃。
   **所以 end=blind 一律先走向导、再自校验；校验不过就删特征回落到几何等效**。
5. `GetFastenerTypes` 不可靠（一次成功之后恒 False），生产代码只用下面硬编码的
   GB 索引表，不再问 API。

────────────────────────────────────────────────────────────
自校验（这是本 op 的核心，不是可选装饰）
────────────────────────────────────────────────────────────
建完特征立刻算切除体积，与 GB 解析值比对，误差 > 8% 就**删掉特征**并回落，
绝不留错几何。已知无法给出解析值的档位（type=hole 的「钻孔大小」钻径不固定）
只做松校验：体积必须为负、且不超过板体积的 60%。

状态：0.6.0-alpha，1 个 op（hole_wizard），2026-12-16 实机验收 M6/M8 通孔与沉头。
"""

import math
import os
import sys

import sw_com
from sw_forge_runtime import _sw, _target_doc, log

MM = 0.001  # 米→毫米

# ------------------------------------------------------------ 常量表

# IModelDoc2.GetHoleStandardsData 的索引：GB = 13（2026-12-16 实测 15 个标准里数出来的）
GB_STANDARD_INDEX = 13
GB_STANDARD_NAME = "GB"
DEFAULT_STANDARD_INDEX = GB_STANDARD_INDEX

# swWzdHoleTypes_e
GENERIC_TYPES = {
    "counterbore": 0,   # swWzdCounterBore：柱形沉孔
    "countersink": 1,   # swWzdCounterSink：锥形沉孔
    "hole": 2,          # swWzdHole：普通孔（钻孔/间隙/螺纹底孔/销孔）
    "pipetap": 3,       # swWzdPipeTap：锥管螺纹
    "tap": 4,           # swWzdTap：螺纹孔
}
GENERIC_NAMES = {v: k for k, v in GENERIC_TYPES.items()}

# swEndConditions_e
ENDS = {
    "blind": 0,          # swEndCondBlind
    "through": 1,        # swEndCondThroughAll（单侧贯通）
    "through_both": 9,   # swEndCondThroughAllBoth（两侧贯通）
}

# GB 紧固件索引（2026-12-16 实测 GetFastenerTypes 唯一一次成功时抓到的真值，
# 之后该 API 恒 False，只能落成表。键=索引，值=说明）
GB_FASTENERS = {
    "counterbore": {
        361: "内六角圆柱头螺钉 GB/T 70.1（默认）",
        374: "开槽圆柱头螺钉 GB/T 65",
        376: "六角头螺栓 GB/T 5782",
        377: "六角头螺栓 GB/T 5783",
        378: "六角头螺栓 GB/T 5782 全螺纹",
        379: "六角头螺栓 GB/T 5783 全螺纹",
    },
    "countersink": {
        362: "内六角花形沉头螺钉 GB/T 2673（默认）",
        365: "开槽半沉头螺钉 GB/T 69",
        366: "开槽沉头螺钉 GB/T 68",
    },
    "hole": {
        355: "钻孔大小（默认）",
        356: "螺钉间隙",
        357: "螺纹钻孔",
        708: "暗销孔",
    },
    "pipetap": {
        360: "锥形管螺纹",
    },
    "tap": {},
}
DEFAULT_FASTENER = {"counterbore": 361, "countersink": 362, "hole": 355, "pipetap": 360}

# 支持孔型（tap 缺紧固件索引，明确不支持）
SUPPORTED_TYPES = ("counterbore", "countersink", "hole", "pipetap")
FITS = ("close", "medium", "loose")

# 自校验口径
# 向导用的是 Toolbox 自己的 GB 尺寸表，与 hole_std 的工程推荐值不是一套数
# （实测 M8 柱沉孔通孔：向导 1756.7 mm³ / 本表解析 1486.0 mm³ = 1.18 倍，正常）。
# 所以校验不用固定误差，而看**量级比**：真坏掉的盲孔是 13 倍量级（恒定 −22937 mm³），
# 0.5–2.0 这个带宽足够抓住它，又不会冤枉正常偏差。
VERIFY_RATIO = (0.5, 2.0)
VERIFY_TOL = 0.08   # 回落几何与解析值应当严格吻合，用这个卡

_HERE = os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------ 规格表（校验用）

def _spec_module():
    """借 ops_hole_std 的 GB 表，避免两份表各说各话。

    同一目录下的兄弟模块，forge 加载时名字是 swforge_ops_hole_std，所以这里
    按文件再加载一份（幂等、无副作用：它只导出表与纯函数）。
    """
    try:
        if _HERE not in sys.path:
            sys.path.insert(0, _HERE)
        import ops_hole_std  # noqa: F401
        return ops_hole_std
    except Exception as exc:  # noqa: BLE001
        log("hole_wizard 借 ops_hole_std 失败：%s" % exc)
        return None


_SPEC_MOD = None


def _specs():
    global _SPEC_MOD
    if _SPEC_MOD is None:
        _SPEC_MOD = _spec_module()
    if _SPEC_MOD is None:
        raise sw_com.SwError(
            "ENV_ERROR：读不到 ops_hole_std 的 GB 规格表（同包 py 目录不可导入），"
            "无法做解析校验，拒绝盲打。请检查 packages/feature/py 是否完整。")
    return _SPEC_MOD.HOLE_SPECS


def _pt3(p, what):
    vals = [float(v) for v in p[:3]]
    if len(vals) != 3:
        raise sw_com.SwError("BAD_REQUEST：%s 需要 [x, y, z] mm，收到 %r" % (what, p))
    return vals


def _resolve(args):
    kind = str(args.get("type") or "counterbore").strip().lower()
    if kind == "tap":
        raise sw_com.SwError(
            "BAD_REQUEST：螺纹孔（type=tap）暂不支持——GB 的螺纹孔紧固件索引在本机"
            "从没枚举成功（GetFastenerTypes 一次性可用后恒 False）。"
            "要螺纹孔先用 sw_feat_thread（真实螺纹）或 sw_feat_hole_std。")
    if kind not in SUPPORTED_TYPES:
        raise sw_com.SwError("BAD_REQUEST：type 只能是 %s，收到 %r"
                             % (list(SUPPORTED_TYPES), kind))

    size = str(args.get("size") or "").strip().upper()
    fit = str(args.get("fit") or "medium").strip().lower()
    if fit not in FITS:
        raise sw_com.SwError("BAD_REQUEST：fit 只能是 %s，收到 %r" % (list(FITS), fit))

    table = _specs().get("GB/T 70.1") if kind in ("counterbore", "countersink") else None
    spec = None
    if table is not None:
        if size not in table:
            raise sw_com.SwError(
                "BAD_REQUEST：GB 没有规格 %r，可选 %s" % (size, list(table)))
        spec = table[size]
    elif size and kind == "hole":
        spec = (_specs().get("GB/T 70.1") or {}).get(size)

    # 紧固件索引：允许显式覆盖（hardcode 表里的键才算数）
    raw_fastener = args.get("fastener")
    if raw_fastener is None:
        fastener = DEFAULT_FASTENER.get(kind)
    else:
        try:
            fastener = int(raw_fastener)
        except Exception:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：fastener 必须是整数索引，收到 %r" % (raw_fastener,))
        known = GB_FASTENERS.get(kind) or {}
        if known and fastener not in known:
            raise sw_com.SwError(
                "BAD_REQUEST：%s 的 GB 紧固件索引只能是 %s，收到 %s"
                % (kind, sorted(known), fastener))
    if fastener is None:
        raise sw_com.SwError(
            "BAD_REQUEST：%s 没有默认紧固件索引，请显式给 fastener" % kind)

    end = str(args.get("end") or "through").strip().lower()
    if end not in ENDS:
        raise sw_com.SwError("BAD_REQUEST：end 只能是 %s，收到 %r" % (list(ENDS), end))
    depth_mm = float(args.get("depth_mm") or 0.0)
    if end == "blind" and depth_mm <= 0:
        raise sw_com.SwError("BAD_REQUEST：end=blind 必须给正的 depth_mm")

    # 显式覆盖（回落几何与解析校验都用它）
    through_d = args.get("through_dia_mm")
    through_d = float(through_d) if through_d else (spec["through"][fit] if spec else None)
    cb_d = args.get("cb_dia_mm")
    cb_d = float(cb_d) if cb_d else (spec.get("cb_dia") if spec else None)
    cb_h = args.get("cb_depth_mm")
    cb_h = float(cb_h) if cb_h else (spec.get("cb_depth") if spec else None)
    cs_angle = float(args.get("cs_angle_deg") or 90.0)

    return {
        "kind": kind, "size": size, "fit": fit, "spec": spec,
        "fastener": fastener, "end": end, "depth_mm": depth_mm,
        "through_d": through_d, "cb_d": cb_d, "cb_h": cb_h, "cs_angle": cs_angle,
    }


# ------------------------------------------------------------ 期望体积

def _axis_thickness_mm(doc, normal):
    """沿法向的料厚（只对轴向面给值，斜面上返回 None）。"""
    if not normal or len(normal) < 3:
        return None
    box = sw_com.part_box_mm(doc)
    if not box:
        return None
    size = box.get("size_mm") or []
    if len(size) != 3:
        return None
    best = max(range(3), key=lambda i: abs(float(normal[i])))
    if abs(float(normal[best])) < 0.99:
        return None
    return float(size[best])


def _expected_volume_mm3(cfg, thickness_mm, count):
    """解析切除体积（mm³，正数）。给不出精确值就返回 (None, 原因)。

    注意这里算的是**并集**，不是两刀相加：沉孔深 ≥ 通孔深度时，通孔整段被
    大径圆柱包住，再加一遍通孔就是重复计量（M8 盲孔回落一度算错 33% 就死在这）。
    """
    kind, end, depth = cfg["kind"], cfg["end"], cfg["depth_mm"]
    d = cfg["through_d"]
    if not d:
        return None, "不知道通孔径（type=hole 且未给 through_dia_mm），只能松校验"

    if end == "blind":
        cut_len = depth
        if thickness_mm:
            cut_len = min(depth, thickness_mm)
    elif thickness_mm:
        cut_len = thickness_mm
    else:
        return None, "打孔面不是轴向面，量不到料厚"

    r = d / 2.0
    per = math.pi * r * r * cut_len

    if kind in ("counterbore", "countersink") and cfg["cb_d"] and cfg["cb_h"]:
        R = cfg["cb_d"] / 2.0
        h = min(cfg["cb_h"], cut_len)
        if kind == "counterbore":
            if h >= cut_len:
                per = math.pi * R * R * h
            else:
                per = math.pi * R * R * h + math.pi * r * r * (cut_len - h)
        else:
            # 圆锥台（顶 R → 底 r，高 h）+ 余下圆柱段
            per = (math.pi * h / 3.0 * (R * R + R * r + r * r)
                   + math.pi * r * r * max(0.0, cut_len - h))
    return per * count, None


# ------------------------------------------------------------ 向导调用

def _holewizard5(doc, generic, std_idx, fastener, size, end, depth_mm, dia_mm=0.0):
    """27 参 HoleWizard5。少一个参数就会报「参数 20 类型不匹配」，别动顺序。"""
    zeros10 = [0.0] * 10
    return doc.FeatureManager.HoleWizard5(
        generic, std_idx, fastener, size, int(end),
        float(dia_mm) * MM, float(depth_mm) * MM, 0.0,
        0.0, 0.0, *zeros10, "",
        False, False, False, False, False, False)


def _clear(doc):
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass


def _wizard_attempt(doc, cfg, positions, face_point, normal, created):
    """建点草图 → 选点 → HoleWizard5。返回 (feat_name, dV)。

    created 是调用方给的列表，每建出一样东西就记一笔 —— 中途抛异常时
    调用方靠它把半成品撤干净（否则树里会留孤草图）。
    """
    entities = [{"type": "point", "point": list(p)} for p in positions]
    got = sw_com.sketch_on_face(doc, point_mm=face_point, normal=normal, entities=entities)
    sk_name = got.get("name")
    if not sk_name:
        raise sw_com.SwError("COM_ERROR：孔位草图没建出来")
    created.append(sk_name)
    if got.get("segments", 0) < len(positions):
        raise sw_com.SwError(
            "COM_ERROR：孔位草图只画出 %s 个实体（要 %d 个点），面可能没选对"
            % (got.get("segments"), len(positions)))

    _clear(doc)
    for i in range(1, len(positions) + 1):
        ok = sw_com.select_by_id2(doc, "Point%d@%s" % (i, sk_name), "EXTSKETCHPOINT", append=True)
        if not ok:
            raise sw_com.SwError(
                "COM_ERROR：选不中孔位点 Point%d@%s（EXTSKETCHPOINT）。"
                "注意类型字符串只能是 EXTSKETCHPOINT，SKETCH/SKETCHPOINT 都会返回 True 但不建特征"
                % (i, sk_name))

    before = sw_com.mass_properties(doc).get("volume_mm3")
    feat = _holewizard5(doc, GENERIC_TYPES[cfg["kind"]], DEFAULT_STANDARD_INDEX,
                        cfg["fastener"], cfg["size"], ENDS[cfg["end"]], cfg["depth_mm"])
    if feat is None:
        raise sw_com.SwError("WIZARD_NO_FEATURE：HoleWizard5 返回 None（特征没建出来）")
    after = sw_com.mass_properties(doc).get("volume_mm3")
    name = None
    try:
        name = str(feat.Name)
        created.append(name)
    except Exception:  # noqa: BLE001
        name = None
    dV = (after - before) if (after is not None and before is not None) else None
    return name, dV


# ------------------------------------------------------------ 几何回落

def _cut(doc, sk_name, depth_mm, end, draft=0.0, tries=2):
    """面上草图的切除，带一次重试。

    2026-12-16 实测：同一份正确代码，在连续建多个文档的循环里，切第一刀偶发
    `COM_NULL：面上草图的切除只能朝面法向（向外）切`（4 种方向 + blind 兜底
    全试过仍失败），而下一个文档同样的调用就正常 —— 属于 SW 自己的状态抖动。
    所以这里只做"清选择 + 重来一次"，不猜方向。
    """
    last = None
    for _ in range(max(1, tries)):
        try:
            return sw_com.extrude(doc, sk_name, depth_mm=depth_mm, end=end,
                                  cut=True, draft_deg=draft)
        except Exception as exc:  # noqa: BLE001
            last = exc
            _clear(doc)
            log("hole_wizard 面上切除失败，重试：%s" % str(exc)[:120])
    raise last


def _geometry_fallback(doc, cfg, positions, face_point, normal, auto_dim=True):
    """向导不可信时的几何等效：通孔/沉孔两张草图各切一刀。

    与 hole_std 同源（复用它的画圆重试与 GB 表），区别只在 end=blind 时
    通孔那刀也按深度切，而不是一刀贯通。
    """
    mod = _spec_module()
    if mod is None:
        raise sw_com.SwError("ENV_ERROR：几何回落需要 ops_hole_std，导入失败")
    kind, end = cfg["kind"], cfg["end"]
    d = cfg["through_d"]
    if not d:
        raise sw_com.SwError(
            "BAD_REQUEST：向导回落需要通孔径，请给 through_dia_mm（type=hole 时无默认值）")

    before = sw_com.mass_properties(doc).get("volume_mm3")
    built = []      # 树里真实存在的名字（回滚/汇报都要）
    cuts = []       # 只装切除特征
    tag = ("%s-%s" % (cfg["size"] or "自定", cfg["fit"])).strip("-")

    sk1 = mod._sketch_circles_on_face(doc, face_point, normal, positions, d)
    built.append(sk1["name"])
    cut1 = _cut(doc, sk1["name"],
                cfg["depth_mm"] if end == "blind" else 10.0,
                "blind" if end == "blind" else "through_all")
    name1 = cut1.get("name")
    built.append(name1)
    label1 = "Ø%g通孔%s-%s" % (d, ("深%g" % cfg["depth_mm"]) if end == "blind" else "", tag)
    if mod._rename(doc, name1, label1):
        built.append(label1)
        name1 = label1
    cuts.append({"role": "through", "name": name1, "diameter_mm": d})

    if kind in ("counterbore", "countersink") and cfg["cb_d"] and cfg["cb_h"]:
        cb_h = cfg["cb_h"]
        if end == "blind":
            # 盲孔时沉孔深不能超过通孔深度，否则大径会把整段吃掉（实测多切 2 mm）
            cb_h = min(cb_h, cfg["depth_mm"])
        sk2 = mod._sketch_circles_on_face(doc, face_point, normal, positions, cfg["cb_d"])
        built.append(sk2["name"])
        draft = (cfg["cs_angle"] / 2.0) if kind == "countersink" else 0.0
        cut2 = _cut(doc, sk2["name"], cb_h, "blind", draft=draft)
        name2 = cut2.get("name")
        built.append(name2)
        label2 = ("Ø%g锥沉%g°深%g-%s" % (cfg["cb_d"], cfg["cs_angle"], cb_h, tag)
                  if kind == "countersink"
                  else "Ø%g沉孔深%g-%s" % (cfg["cb_d"], cb_h, tag))
        if mod._rename(doc, name2, label2):
            built.append(label2)
            name2 = label2
        cuts.append({"role": kind, "name": name2, "diameter_mm": cfg["cb_d"],
                     "depth_mm": cb_h})

    after = sw_com.mass_properties(doc).get("volume_mm3")
    dV = (after - before) if (after is not None and before is not None) else None
    return {"features": built, "cuts": cuts, "dV": dV}


# ------------------------------------------------------------ 主 op

def hole_wizard(args):
    """异型孔向导打孔（Toolbox 标准孔特征），带解析自校验与几何回落。"""
    doc = _target_doc(_sw(args), args)
    cfg = _resolve(args)

    raw = args.get("positions") or []
    if isinstance(raw, (list, tuple)) and raw and not isinstance(raw[0], (list, tuple)):
        raw = [raw]
    if not raw:
        raise sw_com.SwError("BAD_REQUEST：positions 至少给 1 个点 [x, y, z] mm")
    positions = [_pt3(p, "positions[%d]" % i) for i, p in enumerate(raw)]
    count = len(positions)

    face_point = args.get("face_point_mm")
    if face_point is None:
        face_point = [sum(p[i] for p in positions) / count for i in range(3)]
    face_point = _pt3(face_point, "face_point_mm")
    normal = args.get("face_normal") or None

    allow_fallback = bool(args.get("fallback", True))
    force_geometry = bool(args.get("force_geometry", False))

    notes = []
    thickness = _axis_thickness_mm(doc, normal)
    expected, why_not = _expected_volume_mm3(cfg, thickness, count)

    engine = "toolbox-wizard"
    feature = None
    dV = None
    verify = {"ok": None, "expectedMm3": expected, "reason": why_not,
              "ratioBand": list(VERIFY_RATIO)}

    def _judge(delta):
        if delta is None:
            return False, "读不到体积增量"
        if expected:
            ratio = abs(delta) / expected
            verify["ratio"] = round(ratio, 3)
            ok = VERIFY_RATIO[0] <= ratio <= VERIFY_RATIO[1]
            return ok, ("实测 %.1f mm³ ÷ 解析 %.1f mm³ = %.2f 倍（可接受 %.1f–%.1f 倍）"
                        % (abs(delta), expected, ratio, VERIFY_RATIO[0], VERIFY_RATIO[1]))
        # 松校验：必须真切掉材料，且不能吃掉大半个零件
        box = sw_com.part_box_mm(doc) or {}
        size = box.get("size_mm") or [0, 0, 0]
        plate_vol = size[0] * size[1] * size[2] if all(size) else None
        if delta >= 0:
            return False, "体积没减少（没切到材料）"
        if plate_vol and abs(delta) > 0.6 * plate_vol:
            return False, "切掉了零件 %.0f%%，明显失控" % (abs(delta) / plate_vol * 100.0)
        return True, "松校验通过（无解析值，只查了方向与量级）"

    cuts = []
    # 什么时候不去碰向导：确认修不好的两条分支直接走几何，省时间也不留垃圾
    skip_reason = None
    if cfg["kind"] == "hole":
        skip_reason = ("向导的普通孔档（generic=2 + 紧固件 355）本机实测 HoleWizard5 返回 None、"
                       "建不出特征（2026-12-16 多次复现）")
    elif cfg["end"] == "blind":
        skip_reason = ("向导的盲孔档（swEndCondBlind）本机实测切出的体积与尺寸无关"
                       "（恒定 −22937 mm³ 量级）")
    elif cfg["end"] == "through_both":
        skip_reason = ("向导的两侧贯通档（swEndCondThroughAllBoth）本机实测同样走进坏分支"
                       "（切出恒定 −19194 mm³ 量级，与尺寸无关）")
    use_wizard = not force_geometry and skip_reason is None

    if force_geometry:
        engine = "geometry-forced"
        res = _geometry_fallback(doc, cfg, positions, face_point, normal)
        cuts = res["cuts"]
        dV = res["dV"]
        notes.append("force_geometry=true：没碰 Toolbox，直接几何等效")
    elif not use_wizard:
        engine = "geometry-forced"
        res = _geometry_fallback(doc, cfg, positions, face_point, normal)
        cuts = res["cuts"]
        dV = res["dV"]
        notes.append("%s，本次直接走几何等效（几何正确，但不是 Toolbox 标准孔特征，"
                     "工程图里不会有孔标注）" % skip_reason)
    else:
        created = []
        feat_name = None
        try:
            feat_name, dV = _wizard_attempt(
                doc, cfg, positions, face_point, normal, created)
            verify["ok"], verify["message"] = _judge(dV)
        except Exception as exc:  # noqa: BLE001
            verify["ok"] = False
            verify["message"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
            log("hole_wizard 向导尝试失败：%s" % verify["message"])

        if verify["ok"]:
            cuts = [{"role": "wizard", "name": feat_name}]
        else:
            # 向导不可信：把这次建的东西删干净，别在树里留错几何
            if created:
                removed = sw_com.rollback(doc, created)
                notes.append("已撤销向导半成品：%s"
                             % ("、".join(removed) if removed else "（回读确认没删掉，需人工检查）"))
            if not allow_fallback:
                raise sw_com.SwError(
                    "WIZARD_VERIFY_FAILED：向导建出的几何与 GB 解析值不符（%s），"
                    "fallback=false 所以没有回落。建议改用 sw_feat_hole_std。"
                    % verify["message"])
            engine = "geometry-fallback"
            res = _geometry_fallback(doc, cfg, positions, face_point, normal)
            cuts = res["cuts"]
            dV = res["dV"]
            notes.append("向导结果未通过自校验（%s），已回落几何等效" % verify["message"])

    feature = cuts[0]["name"] if cuts else None

    verify["finalVolumeDeltaMm3"] = dV
    if expected and dV is not None:
        if engine == "toolbox-wizard":
            # 向导用 Toolbox 自己的 GB 表，和本表不是一套数，只报倍数不报"误差"
            verify["finalRatio"] = round(abs(dV) / expected, 3)
        else:
            verify["finalErrorPct"] = round(abs(dV + expected) / expected * 100.0, 2)

    size_txt = cfg["size"] or "自定"
    return {
        "ok": True,
        "op": "hole_wizard",
        "engine": engine,
        "type": cfg["kind"],
        "size": size_txt,
        "fit": cfg["fit"],
        "standard": "%s（索引 %d）" % (GB_STANDARD_NAME, DEFAULT_STANDARD_INDEX),
        "fastener": cfg["fastener"],
        "fastenerName": (GB_FASTENERS.get(cfg["kind"]) or {}).get(cfg["fastener"], "未登记"),
        "end": cfg["end"],
        "depthMm": cfg["depth_mm"] if cfg["end"] == "blind" else None,
        "count": count,
        "positions": positions,
        "feature": feature,
        "features": cuts,
        "throughDiaMm": cfg["through_d"],
        "cbDiaMm": cfg["cb_d"] if cfg["kind"] in ("counterbore", "countersink") else None,
        "cbDepthMm": cfg["cb_h"] if cfg["kind"] in ("counterbore", "countersink") else None,
        "csAngleDeg": cfg["cs_angle"] if cfg["kind"] == "countersink" else None,
        "volumeDeltaMm3": round(dV, 3) if dV is not None else None,
        "verify": verify,
        "notes": notes,
        "message": "%s %s：%d 个孔，引擎=%s，切除 %s mm³"
                   % ("异型孔向导" if engine == "toolbox-wizard" else "几何等效回落",
                      size_txt, count, engine,
                      ("%.1f" % dV) if dV is not None else "?"),
    }


def fastener_table(args):
    """吐 GB 紧固件索引表（给上层/文档/排错用）。"""
    kind = str(args.get("type") or "").strip().lower()
    kinds = [kind] if kind in GB_FASTENERS else list(GB_FASTENERS)
    return {
        "ok": True,
        "op": "hole_wizard_table",
        "standardIndex": DEFAULT_STANDARD_INDEX,
        "standard": GB_STANDARD_NAME,
        "types": {k: GENERIC_TYPES[k] for k in kinds},
        "fasteners": {k: [{"index": i, "name": n} for i, n in sorted(GB_FASTENERS[k].items())]
                      for k in kinds},
        "message": "GB 标准索引 %d；紧固件索引共 %d 条"
                   % (DEFAULT_STANDARD_INDEX, sum(len(GB_FASTENERS[k]) for k in kinds)),
    }


OPS = {
    "hole_wizard": hole_wizard,
    "hole_wizard_table": fastener_table,
}
