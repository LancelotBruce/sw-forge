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
4. **Value1..Value12 的钻尖角必须显式给 118°**：柱/锥沉孔是 Value5、普通孔是 Value2。
   盲孔（swEndCondBlind）与两侧贯通（swEndCondThroughAllBoth）不给时切出与尺寸无关的
   恒定大块（M8 盲孔 −59799 mm³ / 两侧贯通同量级）；通孔（ThroughAll）该位固定传 0。
   2026-12-22 补齐后，counterbore / countersink / hole 的 blind / through / through_both
   全部走真 HoleWzd 特征；`fit` 写入 Value4（柱/锥沉）或 Value1（普通孔）。
5. `GetFastenerTypes` 不可靠（一次成功之后恒 False），生产代码只用下面硬编码的
   GB 索引表，不再问 API。

2026-12-21 新通的两条真螺纹孔路径（探针 probe_tap_wizard*.py，前端盖 V2.2 实机验收）：
- GB 螺纹孔 fastener=359（螺纹孔）/358（短底孔）；锥管螺纹 fastener=360，size 只能传
  "3/8"（"Rc3/8" 返回 None）。
- Value1=ThreadDepth（螺纹深度，米），Value6=盲孔钻尖角（螺纹盲孔要 118° 弧度），
  Value7=CosmeticThreadType（1=带标注装饰螺纹，特征 Type 直接落 46/48/37/39）。
- GB 螺纹孔创建瞬间底孔直径为 0，会先切出灾难性大洞；必须在同一 op 内取
  IWizardHoleFeatureData2 → AccessSelections(doc, empty_dispatch()) →
  设 TapDrillDiameter/ThruTapDrillDiameter → ModifyDefinition(d, doc, empty_dispatch())
  → ReleaseSelectionAccess → ForceRebuild3(False)。不要显式设 ThreadDiameter。
- 盲孔 top-level Depth（底孔深）必须 **大于** thread_depth_mm；两者相等时 SW2024
  锥度计算坏掉（Rc3/8 盲孔切出 Ø43.688、dV=-71994.83）。本 op 在参数层直接拒绝。
- 锥管螺纹盲孔（Rc3/8，depth=15 / thread=14）创建即正确，无需 ModifyDefinition。
- 自校验：按底孔直径×底孔深度算解析体积，0.5–2.0 倍量级比；不过就回滚，tap/pipetap
  默认不回落到普通切除（fallback=false），避免用无螺纹的假孔顶替。

────────────────────────────────────────────────────────────
自校验（这是本 op 的核心，不是可选装饰）
────────────────────────────────────────────────────────────
建完特征立刻算切除体积，与解析值比对，量级比不在 0.5–2.0 就**删掉特征**；
tap/pipetap 直接报 WIZARD_VERIFY_FAILED。已知无法给出解析值的档位只做松校验：
体积必须为负、且不超过板体积的 60%。

2026-12-22：`type=hole` 默认紧固件改为 356（螺钉间隙，size=M6）；355（钻孔大小）只认
`Ø6.6` 这类直径规格（会自动归一 `6.6`→`Ø6.6`），357（螺纹钻孔）自动借 TAP_DRILL_MM。

状态：2026-12-22，hole_wizard 全部五类（counterbore/countersink/hole/tap/pipetap）
的盲孔/单侧贯通/两侧贯通均走真 Toolbox 向导（带自校验与回落）。
"""

import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.append(_HERE)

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
        355: "钻孔大小（size 需 Øx.x，如 Ø6.6）",
        356: "螺钉间隙（默认，size 如 M6）",
        357: "螺纹钻孔（size 如 M6）",
        708: "暗销孔（size 如 Ø6.0）",
    },
    "tap": {
        359: "螺纹孔（装饰螺纹线，默认）",
        358: "螺纹孔（短底孔/柱端）",
    },
    "pipetap": {
        360: "锥形管螺纹",
    },
}
# 普通孔默认 356（螺钉间隙，规格 M6）——355 是钻孔大小表，只认 Øx.x。
# 2026-12-22 实测：generic=2 + 355 + size=M6 会返回 None（规格不在该紧固件表里）。
DEFAULT_FASTENER = {"counterbore": 361, "countersink": 362, "hole": 356,
                    "pipetap": 360, "tap": 359}

# 支持孔型（2026-12-21 起 tap / pipetap 盲孔通向导，见文件尾 2026-12-21 实测）
SUPPORTED_TYPES = ("counterbore", "countersink", "hole", "pipetap", "tap")
FITS = ("close", "medium", "loose")

# 螺纹孔/锥管螺纹的底孔（钻削）直径：创建 HoleWizard5 时 SW 初始底孔径为 0，
# 必须在同一 op 内用 IWizardHoleFeatureData2 修正，否则会切坏零件。
# 键是大写规格（tap 形如 M6；pipetap 去掉 Rc 前缀，形如 3/8）。
TAP_DRILL_MM = {
    "M3": 2.5, "M4": 3.3, "M5": 4.2, "M6": 5.0, "M8": 6.8,
    "M10": 8.5, "M12": 10.2, "M14": 12.0, "M16": 14.0, "M20": 17.5,
}
PIPE_TAP_DRILL_MM = {
    "1/8": 8.4, "1/4": 11.2, "3/8": 14.3, "1/2": 18.0,
    "3/4": 23.0, "1": 29.0,
}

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


_PT3_EXPECTED = ("positions 期望一个点 [x, y, z]（数字，单位 mm），或点的数组 "
                 "[[x1, y1, z1], [x2, y2, z2], ...]；例如 positions:[[0,0,10],[20,0,10]]；"
                 "单点也可简写为 [0,0,10]")


def _pt3(p, what):
    """三维点解析：类型错误回显期望结构与错误位置，不把 str/dict/None 拆成字符/键报 float 错。"""
    if isinstance(p, (str, bytes)) or not isinstance(p, (list, tuple)):
        raise sw_com.SwError(
            "BAD_REQUEST：%s 类型错误（收到 %s: %r）。%s"
            % (what, type(p).__name__, p, _PT3_EXPECTED))
    if len(p) < 3:
        raise sw_com.SwError(
            "BAD_REQUEST：%s 需要 3 个数字，收到 %d 个 %r。%s"
            % (what, len(p), p, _PT3_EXPECTED))
    try:
        vals = [float(v) for v in p[:3]]
    except (TypeError, ValueError):
        raise sw_com.SwError(
            "BAD_REQUEST：%s 含非数字元素 %r。%s" % (what, p, _PT3_EXPECTED))
    return vals


def _parse_positions(raw):
    """解析 positions：单点 [x,y,z]、点数组 [[x,y,z],...]；dict/str/数字顶层直接报类型错。"""
    if raw is None or raw == [] or raw == ():
        raise sw_com.SwError("BAD_REQUEST：positions 至少给 1 个点 [x, y, z] mm")
    if not isinstance(raw, (list, tuple)):
        raise sw_com.SwError(
            "BAD_REQUEST：positions 类型错误（收到 %s: %r）。%s"
            % (type(raw).__name__, raw, _PT3_EXPECTED))
    if raw and not isinstance(raw[0], (list, tuple)):
        raw = [raw]
    return [_pt3(p, "positions[%d]" % i) for i, p in enumerate(raw)]


def _resolve_face_normal(args):
    """认标准 face_normal，并兼容历史误写的 face_normal_mm。

    返回 (normal, used_alias)。两键同时给且方向不一致时直接 BAD_REQUEST，
    避免静默采用其中一个导致打错面。
    """
    main = args.get("face_normal")
    alias = args.get("face_normal_mm")
    if main is None and alias is None:
        return None, False
    if main is None:
        return _pt3(alias, "face_normal_mm"), True
    normal = _pt3(main, "face_normal")
    if alias is not None:
        other = _pt3(alias, "face_normal_mm")
        if any(abs(a - b) > 1e-6 for a, b in zip(normal, other)):
            raise sw_com.SwError(
                "BAD_REQUEST：face_normal 与 face_normal_mm 同时给出且不一致；"
                "请只保留标准字段 face_normal")
    return normal, False


def _norm_drill_size(raw):
    """把 6.6 / Ø 6.6 / Ø6.60 归一成 GB 钻孔大小表里的 Ø6.6。"""
    s = str(raw or "").strip().replace(" ", "")
    for ch in ("Ø", "ø", "Φ", "φ"):
        if s.startswith(ch):
            s = s[len(ch):]
            break
    try:
        v = float(s)
    except Exception:  # noqa: BLE001
        return str(raw or "").strip()
    txt = ("%.3f" % v).rstrip("0")
    if txt.endswith("."):
        txt += "0"
    return "Ø" + txt


def _resolve(args):
    kind = str(args.get("type") or "counterbore").strip().lower()
    if kind not in SUPPORTED_TYPES:
        raise sw_com.SwError("BAD_REQUEST：type 只能是 %s，收到 %r"
                             % (list(SUPPORTED_TYPES), kind))

    raw_size = str(args.get("size") or "").strip()
    size = raw_size.upper()
    if kind == "pipetap":
        # HoleWizard5 只认 "3/8"；"Rc3/8" / "RC3/8" 都返回 None（2026-12-21 实测）
        for prefix in ("RC", "RP", "R"):
            if size.startswith(prefix) and len(size) > len(prefix) and size[len(prefix)] != "/":
                size = size[len(prefix):].strip()
                break
    elif kind == "tap":
        size = size.replace(" ", "")
        if not size:
            raise sw_com.SwError("BAD_REQUEST：type=tap 必须给 size（如 M6）")
    fit = str(args.get("fit") or "medium").strip().lower()
    if fit not in FITS:
        raise sw_com.SwError("BAD_REQUEST：fit 只能是 %s，收到 %r" % (list(FITS), fit))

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

    # 普通孔：355/708 是直径规格表（必须 Øx.x），356/357 是 M 规格。
    if kind == "hole":
        if fastener in (355, 708):
            if size:
                size = _norm_drill_size(size)
                if not size.startswith("Ø") or len(size) < 3:
                    raise sw_com.SwError(
                        "BAD_REQUEST：type=hole + fastener=%s 是直径规格表，size 需形如 Ø6.6"
                        "（已自动归一 6.6/Ø6.60）；要按 M6 打螺钉间隙孔请省略 fastener（默认 356）"
                        % fastener)
            elif not args.get("force_geometry"):
                raise sw_com.SwError(
                    "BAD_REQUEST：type=hole + fastener=%s 必须给直径规格 size（如 Ø6.6）" % fastener)
        elif not size and not args.get("force_geometry"):
            raise sw_com.SwError(
                "BAD_REQUEST：type=hole 必须给 size（如 M6；钻孔大小 355 用 Ø6.6）")

    table = None
    spec = None
    if kind in ("counterbore", "countersink"):
        table = _specs().get("GB/T 70.1")
        if table is not None:
            if size not in table:
                raise sw_com.SwError(
                    "BAD_REQUEST：GB 没有规格 %r，可选 %s" % (size, list(table)))
            spec = table[size]
    elif kind == "hole" and size and not size.startswith("Ø"):
        spec = (_specs().get("GB/T 70.1") or {}).get(size)

    end = str(args.get("end") or "through").strip().lower()
    if end not in ENDS:
        raise sw_com.SwError("BAD_REQUEST：end 只能是 %s，收到 %r" % (list(ENDS), end))
    depth_mm = float(args.get("depth_mm") or 0.0)
    if end == "blind" and depth_mm <= 0:
        raise sw_com.SwError("BAD_REQUEST：end=blind 必须给正的 depth_mm")

    thread_depth_mm = 0.0
    thread_depth_auto = False
    if kind in ("tap", "pipetap"):
        if not size:
            raise sw_com.SwError("BAD_REQUEST：type=%s 必须给 size（如 M6 或 3/8）" % kind)
        if end not in ("blind", "through"):
            raise sw_com.SwError(
                "BAD_REQUEST：type=%s 目前只支持 end=blind/through（两侧贯通请从一侧打）" % kind)
        td_raw = args.get("thread_depth_mm")
        try:
            thread_depth_mm = float(td_raw or 0.0)
        except (TypeError, ValueError):
            raise sw_com.SwError(
                "BAD_REQUEST：thread_depth_mm 必须是数字 mm（收到 %r）" % (td_raw,))
        if thread_depth_mm < 0:
            raise sw_com.SwError(
                "BAD_REQUEST：thread_depth_mm 不能为负（收到 %r）" % (td_raw,))
        if end == "through":
            # 2026-12-28：单侧贯通螺纹允许省 thread_depth_mm 或给 0：
            # 已给 depth_mm 就按 depth_mm；没给就等实测料厚后按 call_depth 补。
            if thread_depth_mm <= 0:
                thread_depth_auto = True
                thread_depth_mm = depth_mm
        else:
            if thread_depth_mm <= 0:
                raise sw_com.SwError(
                    "BAD_REQUEST：end=blind 的 type=%s 仍必须给正的 thread_depth_mm（螺纹深度）；"
                    "仅 end=through 允许省略或给 0 按 depth_mm 处理" % kind)
            if depth_mm <= thread_depth_mm + 1e-6:
                # 2026-12-21 实测：底孔深度 == 螺纹深度时 SW2024 内部锥度计算坏掉
                # （Rc3/8 盲孔切出 Ø43.688 大洞、dV=-71994.83）；底孔必须比螺纹深。
                raise sw_com.SwError(
                    "BAD_REQUEST：end=blind 的 depth_mm（底孔深度 %.2f）必须大于 "
                    "thread_depth_mm（螺纹深度 %.2f）；两者相等会触发 SW2024 异形孔向导坏分支"
                    % (depth_mm, thread_depth_mm))

    # 显式覆盖（回落几何与解析校验都用它）
    through_raw = args.get("through_dia_mm")
    through_d = float(through_raw) if through_raw else None
    if not through_d:
        if kind == "hole":
            if fastener in (355, 708) and size.startswith("Ø"):
                try:
                    through_d = float(size[1:])
                except Exception:  # noqa: BLE001
                    through_d = None
            elif fastener == 357:
                through_d = TAP_DRILL_MM.get(size)
            elif spec:
                through_d = spec["through"][fit]
        elif kind == "tap":
            through_d = TAP_DRILL_MM.get(size)
            if not through_d:
                raise sw_com.SwError(
                    "BAD_REQUEST：不知道 %s 的底孔直径，请给 through_dia_mm（已登记：%s）"
                    % (size, sorted(TAP_DRILL_MM)))
        elif kind == "pipetap":
            through_d = PIPE_TAP_DRILL_MM.get(size)
            if not through_d:
                raise sw_com.SwError(
                    "BAD_REQUEST：不知道 %s 的底孔直径，请给 through_dia_mm（已登记：%s）"
                    % (size, sorted(PIPE_TAP_DRILL_MM)))
        elif spec:
            through_d = spec["through"][fit]

    cb_d_raw = args.get("cb_dia_mm")
    cb_d = float(cb_d_raw) if cb_d_raw else (spec.get("cb_dia") if spec else None)
    cb_h_raw = args.get("cb_depth_mm")
    cb_h = float(cb_h_raw) if cb_h_raw else (spec.get("cb_depth") if spec else None)
    cs_raw = args.get("cs_angle_deg")
    cs_angle = float(cs_raw) if cs_raw else 90.0

    return {
        "kind": kind, "size": size, "fit": fit, "spec": spec,
        "fastener": fastener, "end": end, "depth_mm": depth_mm,
        "thread_depth_mm": thread_depth_mm,
        "thread_depth_auto": thread_depth_auto,
        "through_d": through_d, "cb_d": cb_d, "cb_h": cb_h, "cs_angle": cs_angle,
        "cb_d_explicit": bool(cb_d_raw), "cb_h_explicit": bool(cb_h_raw),
        "cs_angle_explicit": bool(cs_raw),
    }


# ------------------------------------------------------------ 期望体积

def _axis_thickness_mm(doc, normal):
    """沿法向的整件包围盒尺寸（只作局部测厚失败时的粗回退，不等同局部料厚）。"""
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


def _face_closest_point_mm(face, point_mm):
    try:
        raw = sw_com._value(face, "GetClosestPointOn",
                            float(point_mm[0]) * MM,
                            float(point_mm[1]) * MM,
                            float(point_mm[2]) * MM)
    except Exception:  # noqa: BLE001
        return None
    if raw is None:
        return None
    try:
        got = sw_com._xyz_mm(raw)
        return [float(got[0]), float(got[1]), float(got[2])]
    except Exception:  # noqa: BLE001
        return None


def _nearest_face_planarity_mm(doc, point_mm, tol_mm=0.05):
    """按真实最近点找离 face_point 最近的面，判断它是否为平面。

    只看法向/包围盒会被“同法向的其它平面面”骗过（圆柱内壁点配 -X 法向时，
    会命中 x=-30 的端平面）；GetClosestPointOn 对圆柱/圆角也返回真实最近点，
    最近面不是平面时 hole_wizard 应在写前直接报 NON_PLANAR_FACE。
    最近距离相同（点在棱边/相切处）时优先认平面，避免误伤合法平面孔位。
    """
    if not point_mm or len(point_mm) < 3:
        return None
    try:
        p = [float(point_mm[i]) for i in range(3)]
        bodies = sw_com._value(doc, "GetBodies2", 0, True) or []
    except Exception:  # noqa: BLE001
        return None
    best = None  # (distance, planar, cp)
    for body in bodies:
        try:
            faces = sw_com._value(body, "GetFaces") or []
        except Exception:  # noqa: BLE001
            continue
        for face in faces:
            cp = _face_closest_point_mm(face, p)
            if cp is None:
                continue
            d = math.sqrt(sum((p[i] - cp[i]) ** 2 for i in range(3)))
            try:
                planar = sw_com._face_plane(face) is not None
            except Exception:  # noqa: BLE001
                planar = False
            if best is None or d < best[0] - tol_mm:
                best = (d, planar, cp)
            elif abs(d - best[0]) <= tol_mm and planar and not best[1]:
                best = (best[0], True, cp)
    if best is None:
        return None
    return {
        "distanceMm": round(best[0], 4),
        "planar": bool(best[1]),
        "closestPointMm": [round(best[2][i], 4) for i in range(3)],
        "tolMm": tol_mm,
    }


def _local_thickness_mm(doc, point_mm, normal):
    """从孔位面点沿内法向（-normal）量最近平面面的距离，得局部料厚。

    2026-12-26：整件 bbox 在法向的尺寸会把模型其他部位的凸起/提手算进料厚
    （圆盘提手座 z bbox 93.8，孔位盘体实际只有 15），导致通孔/沉孔解析体积虚高、
    自校验误判后回落几何等效。这里按每个孔位点做局部求交，不拿整件 bbox 代替。
    """
    if not normal or len(normal) < 3 or not point_mm or len(point_mm) < 3:
        return None
    try:
        nv = [float(normal[i]) for i in range(3)]
        p = [float(point_mm[i]) for i in range(3)]
    except Exception:  # noqa: BLE001
        return None
    ln = math.sqrt(sum(v * v for v in nv))
    if ln < 1e-9:
        return None
    nv = [v / ln for v in nv]
    pm = [v * MM for v in p]
    try:
        bodies = sw_com._value(doc, "GetBodies2", 0, True) or []
    except Exception:  # noqa: BLE001
        bodies = []
    if not bodies:
        return None
    # 面法向通常朝外；调用方若传反，先试进材料方向，再试另一向。
    for direction in ([-v for v in nv], nv):
        best = None
        for body in bodies:
            try:
                faces = sw_com._value(body, "GetFaces") or []
            except Exception:  # noqa: BLE001
                continue
            for face in faces:
                plane = sw_com._face_plane(face)
                if not plane:
                    continue
                fn, p0_m, _area = plane
                denom = sum(direction[i] * float(fn[i]) for i in range(3))
                if abs(denom) < 1e-6:
                    continue
                t_m = sum((float(p0_m[i]) - pm[i]) * float(fn[i]) for i in range(3)) / denom
                t = t_m / MM
                if t <= 0.05:
                    continue
                if best is not None and t >= best:
                    continue
                q = [p[i] + direction[i] * t for i in range(3)]
                try:
                    raw_box = list(sw_com._value(face, "GetBox") or [])
                    if len(raw_box) >= 6:
                        box = [float(v) / MM for v in raw_box[:6]]
                        if not (box[0] - 0.1 <= q[0] <= box[3] + 0.1
                                and box[1] - 0.1 <= q[1] <= box[4] + 0.1
                                and box[2] - 0.1 <= q[2] <= box[5] + 0.1):
                            continue
                except Exception:  # noqa: BLE001
                    pass
                cp = _face_closest_point_mm(face, q)
                if cp is None:
                    continue
                if math.sqrt(sum((q[i] - cp[i]) ** 2 for i in range(3))) > 0.1:
                    continue
                best = t
        if best is not None:
            return round(best, 4)
    return None


def _hole_thicknesses_mm(doc, positions, face_point, normal):
    """每个孔位各自的局部料厚；个别点测不到时回退到整件 bbox 粗值。"""
    fallback = _axis_thickness_mm(doc, normal)
    out = []
    for p in positions:
        t = _local_thickness_mm(doc, p, normal)
        if t is None and face_point is not None:
            t = _local_thickness_mm(doc, face_point, normal)
        out.append(t if t is not None else fallback)
    if all(t is None for t in out):
        return []
    return out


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

def _holewizard5(doc, generic, std_idx, fastener, size, end, depth_mm, dia_mm=0.0,
                 values=None):
    """27 参 HoleWizard5。少一个参数就会报「参数 20 类型不匹配」，别动顺序。

    values 是 Value1..Value12（12 个 double）；不给就全 0（柱/锥沉孔通孔走默认表）。
    螺纹孔/锥管螺纹的映射（2026-12-21 实测）：
      Value1 = ThreadDepth（螺纹深度）
      Value6 = 钻尖角（螺纹盲孔要 118° 弧度，锥管螺纹留 -1 自动）
      Value7 = CosmeticThreadType（1=带标注装饰螺纹，Type 直接落 46/48/37/39）
    """
    vals = list(values) if values is not None else [0.0] * 12
    if len(vals) != 12:
        raise sw_com.SwError("COM_ERROR：HoleWizard5 values 必须正好 12 个，收到 %d" % len(vals))
    return doc.FeatureManager.HoleWizard5(
        generic, std_idx, fastener, size, int(end),
        float(dia_mm) * MM, float(depth_mm) * MM, 0.0,
        *[float(v) for v in vals], "",
        False, False, False, False, False, False)


def _thread_values(cfg):
    """螺纹孔 / 锥管螺纹的 Value1..Value12。"""
    vals = [cfg["thread_depth_mm"] * MM, -1.0, -1.0, -1.0, -1.0, -1.0, 1.0, 0.0, -1.0, -1.0, -1.0, -1.0]
    if cfg["kind"] == "tap" and cfg["end"] == "blind":
        vals[5] = math.radians(118.0)   # Value6：盲孔钻尖角，不给会走坏分支
    if cfg["kind"] == "pipetap":
        vals[7] = -1.0                  # Value8 对锥管螺纹不用显式给
    return vals


def _hole_values(cfg):
    """柱/锥沉孔与普通孔的 Value1..Value12（长度单位 m，角度弧度）。

    2026-12-22 实机探针（SW2024 SP0.1）：
    - 柱沉孔：V1 沉孔径、V2 沉孔深、V3 头部间隙、V4 配合、V5 钻尖角。
    - 锥沉孔：V1 锥孔径、V2 锥角、V3 头部间隙、V4 配合、V5 钻尖角。
    - 普通孔：V1 配合、V2 钻尖角、V3..V7 近/远锥沉与偏移。
    - 盲孔 / 两侧贯通必须给 118° 钻尖角，否则切出恒定大块；
      单侧贯通该位要留 0（这些位置传 -1 会让 HoleWizard5 返回 None）。
    - 未显式覆盖的沉头尺寸传 0，让 Toolbox 按 GB 标准表自己取。
    """
    v = [0.0] * 12
    fit_idx = {"close": 0, "medium": 1, "loose": 2}[cfg["fit"]]
    kind, end = cfg["kind"], cfg["end"]
    need_angle = end != "through"
    if kind == "counterbore":
        if cfg.get("cb_d_explicit") and cfg.get("cb_d"):
            v[0] = cfg["cb_d"] * MM
        if cfg.get("cb_h_explicit") and cfg.get("cb_h"):
            v[1] = cfg["cb_h"] * MM
        v[3] = float(fit_idx)
        if need_angle:
            v[4] = math.radians(118.0)
    elif kind == "countersink":
        if cfg.get("cb_d_explicit") and cfg.get("cb_d"):
            v[0] = cfg["cb_d"] * MM
        v[1] = math.radians(cfg["cs_angle"])
        v[3] = float(fit_idx)
        if need_angle:
            v[4] = math.radians(118.0)
    elif kind == "hole":
        v[0] = float(fit_idx)
        if need_angle:
            v[1] = math.radians(118.0)
    return v


def _fix_tap_definition(doc, feat, cfg):
    """修正 GB 螺纹孔创建瞬间为 0 的底孔直径（否则会切出灾难性大孔）。

    2026-12-21 实测（SW2024 SP0.1）：
    - AccessSelections 第二参数必须传 empty_dispatch()，传 None 报类型不匹配。
    - 只设底孔直径（TapDrillDiameter / ThruTapDrillDiameter）；不要显式设
      ThreadDiameter，SW 会按 底孔+螺距 自动推导（M6→6.0）；设了反而整体 +1mm。
    - ModifyDefinition 后 ReleaseSelectionAccess + ForceRebuild3，几何才真正恢复。
    """
    dd = sw_com.empty_dispatch()
    d = sw_com._value(feat, "GetDefinition")
    if d is None:
        raise sw_com.SwError("COM_ERROR：拿不到 IWizardHoleFeatureData2（GetDefinition 返回 None）")
    d.AccessSelections(doc, dd)
    try:
        if cfg["end"] == "blind":
            d.TapDrillDiameter = cfg["through_d"] * MM
        else:
            d.ThruTapDrillDiameter = cfg["through_d"] * MM
            if cfg["depth_mm"] > 0:
                d.ThruTapDrillDepth = cfg["depth_mm"] * MM
            d.ThreadDepth = cfg["thread_depth_mm"] * MM
        ok = feat.ModifyDefinition(d, doc, dd)
        if ok is False:
            raise sw_com.SwError("COM_ERROR：ModifyDefinition 修正螺纹孔返回 False")
    finally:
        try:
            d.ReleaseSelectionAccess()
        except Exception:  # noqa: BLE001
            pass
    doc.ForceRebuild3(False)


def _thread_props(feat):
    """回读螺纹孔定义，给回包留证据。"""
    out = {}
    try:
        d = sw_com._value(feat, "GetDefinition")
        for k in ("Type", "EndCondition", "TapDrillDiameter", "TapDrillDepth",
                  "ThruTapDrillDiameter", "ThruTapDrillDepth", "ThreadDepth",
                  "ThreadDiameter", "DrillAngle", "CosmeticThreadType"):
            try:
                out[k] = sw_com._value(d, k)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return out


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
    is_thread = cfg["kind"] in ("tap", "pipetap")
    call_depth = cfg.get("call_depth_mm", cfg["depth_mm"])
    values = _thread_values(cfg) if is_thread else _hole_values(cfg)
    feat = _holewizard5(doc, GENERIC_TYPES[cfg["kind"]], DEFAULT_STANDARD_INDEX,
                        cfg["fastener"], cfg["size"], ENDS[cfg["end"]], call_depth,
                        values=values)
    if feat is None:
        raise sw_com.SwError("WIZARD_NO_FEATURE：HoleWizard5 返回 None（特征没建出来）")
    name = None
    try:
        name = str(feat.Name)
        created.append(name)
    except Exception:  # noqa: BLE001
        name = None
    if is_thread:
        if cfg["kind"] == "tap":
            # GB 螺纹孔创建瞬间底孔径为 0，会先切出大洞；必须在同一 op 内修正并重建。
            _fix_tap_definition(doc, feat, cfg)
        props = _thread_props(feat)
    else:
        props = {}
    after = sw_com.mass_properties(doc).get("volume_mm3")
    dV = (after - before) if (after is not None and before is not None) else None
    return name, dV, props, sk_name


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

    raw = args.get("positions")
    positions = _parse_positions(raw)
    count = len(positions)

    face_point = args.get("face_point_mm")
    if face_point is None:
        face_point = [sum(p[i] for p in positions) / count for i in range(3)]
    face_point = _pt3(face_point, "face_point_mm")
    normal, normal_alias = _resolve_face_normal(args)
    # 2026-12-28：非平面面写前预检，直接给出可执行的替代路线，不等到 InsertSketch 含糊失败。
    # 先按真实最近点判断（圆柱内壁点 + 同法向端平面共存时，_sketch_face_core 会误挑端平面）。
    nearest = _nearest_face_planarity_mm(doc, face_point)
    if nearest and nearest.get("planar") is False and nearest.get("distanceMm", 1e9) <= 0.5:
        cp = nearest.get("closestPointMm") or face_point
        raise sw_com.SwError(
            "NON_PLANAR_FACE：hole_wizard 当前仅支持平面面，不能用圆柱/圆角等非平面面直接打孔；"
            "最近面不是平面（距点 %.3g mm，最近点 [%.3g, %.3g, %.3g] mm）。"
            "可改用辅助面（plane：parallel_to + through_mm 或实体面偏移）加圆草图，"
            "再用 cut 切除（仅普通孔/沉孔可等效，tap/pipetap 螺纹仍需平面面）。"
            % (nearest.get("distanceMm", 0.0), cp[0], cp[1], cp[2]))
    try:
        core = getattr(sw_com, "_sketch_face_core", None)
        if callable(core):
            core(doc, face_point, normal)
    except Exception as exc:  # noqa: BLE001
        _msg = str(exc)
        if "都不是平面" in _msg:
            raise sw_com.SwError(
                "NON_PLANAR_FACE：hole_wizard 当前仅支持平面面，不能用圆柱/圆角等非平面面直接打孔；"
                "可改用辅助面（plane：parallel_to + through_mm 或实体面偏移）加圆草图，"
                "再用 cut 切除（仅普通孔/沉孔可等效，tap/pipetap 螺纹仍需平面面）。"
                "原始提示：%s" % _msg) from exc

    allow_fallback = bool(args.get("fallback", cfg["kind"] not in ("tap", "pipetap")))
    force_geometry = bool(args.get("force_geometry", False))
    if force_geometry and cfg["kind"] in ("tap", "pipetap"):
        raise sw_com.SwError(
            "BAD_REQUEST：type=%s 只能走 Toolbox 螺纹孔特征，不支持 force_geometry 普通切除"
            % cfg["kind"])

    notes = []
    if normal_alias:
        notes.append("face_normal_mm 已按兼容别名处理；请改用标准字段 face_normal")
    thicknesses = _hole_thicknesses_mm(doc, positions, face_point, normal)
    thickness = max([t for t in thicknesses if t is not None], default=None)
    # 通孔螺纹：HoleWizard5 顶层 Depth 传料厚（或调用方 depth_mm）；盲孔用底孔深度。
    cfg["call_depth_mm"] = (cfg["depth_mm"] if cfg["depth_mm"] > 0
                            else (thickness if thickness else 0.0))
    if cfg["kind"] in ("tap", "pipetap") and cfg.get("thread_depth_auto"):
        if cfg["end"] == "through":
            if cfg["call_depth_mm"] > 0:
                cfg["thread_depth_mm"] = cfg["call_depth_mm"]
                notes.append("thread_depth_mm 未给/为 0，已按 depth_mm（%g mm）处理"
                             % cfg["thread_depth_mm"])
            else:
                raise sw_com.SwError(
                    "BAD_REQUEST：end=through 的 %s 未给 thread_depth_mm，且 depth_mm=0、"
                    "实测料厚也读不到；请显式给 depth_mm 或 thread_depth_mm（mm）"
                    % cfg["kind"])
    if thicknesses:
        expected = 0.0
        why_not = None
        for t_mm in thicknesses:
            part, why = _expected_volume_mm3(cfg, t_mm, 1)
            if part is None:
                expected, why_not = None, why
                break
            expected += part
    else:
        expected, why_not = _expected_volume_mm3(cfg, None, count)

    engine = "toolbox-wizard"
    feature = None
    dV = None
    thread_props = {}
    sk_name = None
    verify = {"ok": None, "expectedMm3": expected, "reason": why_not,
              "thicknessMm": thicknesses, "ratioBand": list(VERIFY_RATIO)}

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
    # 2026-12-22：五类孔的全部端条件都走真向导（盲孔/两侧贯通靠 _hole_values 的 118° 钻尖角）；
    # 校验不过仍按 fallback 回落几何等效。
    if force_geometry:
        engine = "geometry-forced"
        res = _geometry_fallback(doc, cfg, positions, face_point, normal)
        cuts = res["cuts"]
        dV = res["dV"]
        notes.append("force_geometry=true：没碰 Toolbox，直接几何等效")
    else:
        created = []
        feat_name = None
        sk_name = None
        try:
            feat_name, dV, thread_props, sk_name = _wizard_attempt(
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
        "threadDepthMm": cfg["thread_depth_mm"] if cfg["kind"] in ("tap", "pipetap") else None,
        "tapDrillDiaMm": (cfg["through_d"] if cfg["kind"] in ("tap", "pipetap") else None),
        "threadProps": thread_props or None,
        "count": count,
        "positions": positions,
        "feature": feature,
        "features": cuts,
        "sketch": sk_name,
        "created": [x for x in (sk_name, feature) if x],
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
    # 2027-01-01 已进行优化 fp=997b3fd6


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
