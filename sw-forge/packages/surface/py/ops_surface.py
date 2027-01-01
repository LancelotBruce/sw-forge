# -*- coding: utf-8 -*-
"""
曲面操作：旋转面、扫描面、放样面、填充面、缝合、加厚。

由核心包的 forge_server.py 通过 SW_FORGE_OP_PATH 发现并合并进操作表。

────────────────────────────────────────────────────────────
三个必须说清楚的地方
────────────────────────────────────────────────────────────

1) 角度全部是弧度。
   SW 的 API 里凡是角度参数都是弧度，只有 UI 上显示成度。Node 侧收的是"度"，
   在这里统一 radians() 一次，别在别处再转。

2) 靠选择 mark 区分"谁是轮廓、谁是路径"。
   SolidWorks 这些 Insert* 方法不吃参数，吃的是**调用前选择集里的对象和 mark**。
   本文件按 SW 官方示例的惯例：
       轮廓 / 首轮廓        mark = 1
       路径                 mark = 4
       放样的第 2、3…轮廓   mark = 2, 3, …
       引导线               mark = 4
   这套 mark 惯例没法靠反射验证（它不在 DLL 里），必须在真机上过一遍。
   所以每个 op 失败时都会把"选了什么、mark 几"写进错误信息，方便对照排查。

3) 选名字，不选坐标。
   草图有确定名字（Sketch1…），面没有。所有工具都按 SelectByID2 用名字选，
   比射线找面稳得多——这是曲面反而比圆角好做的原因。

状态：0.1.0 全部为**未实机验证**（写的时候 SW 没启动）。逐个跑过再改成"已验证"。
"""

import math
import os
import sys
import time

# 桥运行态只把 packages/core/py 放上 sys.path；本包拆出的 impl 模块需显式补本目录。
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import semantic_select
import sw_com
from sw_forge_runtime import _sw, _target_doc, _need, log


# ------------------------------------------------------------ 选择辅助

def _select(ext, name, kind, mark, append):
    """SelectByID2 的一层薄包装，失败时返回 False（不抛）。

    Callout 必须是**空 DISPATCH**：`VT_EMPTY` 与 `None` 在本机 pywin32 上都会被
    marshal 成错误类型，整个调用抛 -2147352571「类型不匹配」（subcode 8）。
    （2026-12-10 逐形状消融：None/Empty/VT_EMPTY/VT_NULL 全失败，只 VT_DISPATCH 通。）
    统一走 `sw_com.empty_dispatch()`，与 core 包共用一个缓存 VARIANT。
    """
    try:
        ok = bool(ext.SelectByID2(name, kind, 0.0, 0.0, 0.0, bool(append),
                                  int(mark), sw_com.empty_dispatch(), 0))
    except Exception:  # noqa: BLE001
        ok = False
    return ok


def _select_first(ext, name, kinds, mark, append=False, doc=None):
    """选中名为 name 的草图/轴/边，返回 (成功, 用了哪个类型)。

    优先用 Feature.Select2：本机 pywin32 下 SelectByID2 一旦有第二个文档打开
    就抛 -2147352571（参数 8，即 Callout），而 Feature.Select2 稳定可用。
    doc 必须由调用方显式传入（用 ActiveDocument 兜底会选错文档）。
    """
    if doc is None:
        try:
            doc = sw_com.com_get_active_object(sw_com.PROGID).ActiveDocument
        except Exception:  # noqa: BLE001
            doc = None
    if doc is not None:
        feat = sw_com.find_feature(doc, name)
        if feat is not None:
            try:
                ok = bool(feat.Select2(bool(append), int(mark)))
                if ok:
                    return True, "FEATURE"
            except Exception:  # noqa: BLE001
                pass
    # 回退：仍试 SelectByID2（单文档环境下可用；上面用缓存 VARIANT）
    for kind in kinds:
        if _select(ext, name, kind, mark, append):
            return True, kind
    return False, ""


def _sheet_bodies(doc):
    """零件里的曲面体。GetBodies2(1, True) 是可用路径（2026-12-10 二次实测：返回 1 个
    body，Name 就是曲面特征名）；拿不到时退回特征树枚举曲面特征。"""
    try:
        got = doc.GetBodies2(1, True)  # swSheetBody = 1
        if got:
            return list(got)
    except Exception as exc:  # noqa: BLE001
        log("GetBodies2 失败: %s" % exc)
    out = []
    try:
        feat = sw_com._value(doc, "FirstFeature")
        while feat is not None:
            try:
                kind = str(sw_com._value(feat, "GetTypeName2") or "")
            except Exception:  # noqa: BLE001
                kind = ""
            if "Surface" in kind:
                out.append(feat)
            feat = sw_com._value(feat, "GetNextFeature")
    except Exception as exc:  # noqa: BLE001
        log("曲面特征枚举失败: %s" % exc)
    return out


def _solid_count(doc):
    """文档里的实体体数量；读不到返回 -1（不猜、不抛）。"""
    for getter in (
        lambda: doc.GetBodies2(0, False),
        lambda: doc.Extension.GetBodies2(0, False),
        lambda: doc.GetBodies2(0, True),
    ):
        try:
            got = getter()
            return 0 if got is None else len(list(got))
        except Exception:  # noqa: BLE001
            continue
    return -1


def _stitch_formed_solid(before, after):
    """formSolid=true 是否真的新增了实体。

    两次都读得到时要求实体数严格增加（避免“原有 1 个实体、缝完仍是 1 个”的假成功）；
    只有操作后读数且大于 0 也认；读数不可用返回 None（保留旧行为，不误杀）。
    """
    if after < 0:
        return None
    if before >= 0:
        return after > before
    return after > 0


def _body_name(body):
    try:
        return str(body.Name or "")
    except Exception:  # noqa: BLE001
        return ""


def _doc_key(doc):
    try:
        return str(sw_com._value(doc, "GetTitle") or "")
    except Exception:  # noqa: BLE001
        return ""


# 本机拿不到曲面体句柄（见 _select_bodies），只能靠名字选。
# 名字的唯一可靠来源是"刚建它的那个 op"的返回值，所以在这里按文档记一次。
_LAST_SURFACE = {}


def _remember_surface(doc, feat):
    name = ""
    try:
        name = str(sw_com._value(feat, "Name") or "") if feat is not None else ""
    except Exception:  # noqa: BLE001
        name = ""
    if name:
        _LAST_SURFACE[_doc_key(doc)] = name
    return name


def _selection_count(doc):
    try:
        return int(sw_com._value(doc.SelectionManager, "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _surface_names(doc, given):
    """要选哪些曲面：显式给的优先，否则用同文档里刚建的那个。

    注意：save 另存会改文档标题，按标题记的记忆会失效（2026-12-10 踩过：
    revolve → save → thicken 直接报 NO_SURFACE_BODY）。所以记忆查不到时退回
    现场枚举曲面体名，只要文档里只有一个曲面就自动用它。
    """
    names = [str(n) for n in (given or []) if str(n).strip()]
    if names:
        return names
    last = _LAST_SURFACE.get(_doc_key(doc))
    if last:
        return [last]
    fallback = []
    for body in _sheet_bodies(doc) or []:
        name = _body_name(body)
        if name:
            fallback.append(name)
    if len(fallback) == 1:
        return fallback
    return []


def _select_bodies(doc, names, mark=1):
    """按名字选曲面体；返回真正选中的个数。

    2026-12-10 真机实测矩阵（这台的 pywin32 晚绑定 + SW2024）：
      GetBodies2(1, True)                      → 返回 1 个 body，Name = 曲面特征名
      SelectByID2(name, "SURFACEBODY")         → ret=True、count=1、type=75  ← 正确路径
      SelectByID2(name, "SURFACEBODYFEATURE")  → ret=False，但 count=1、type=25（只选到特征）
      其余 SOLIDBODY / BODYFEATURE / REFERENCECURVES → 选不上
    旧结论「SURFACEBODY 全 False、count 0」是 Callout 没传空 DISPATCH 造成的假阴性，
    已由 sw_com.empty_dispatch() 修掉。成败仍看选择集计数，不看返回值。
    """
    targets = _surface_names(doc, names)
    if not targets:
        raise sw_com.SwError(
            "NO_SURFACE_BODY：不知道该选哪个曲面。先在一次会话里用 surf_revolve/surf_sweep/"
            "surf_loft/surf_fill 建出曲面，再传 bodies=[曲面特征名]"
        )
    ext = doc.Extension
    count = 0
    for name in targets:
        before = _selection_count(doc)
        # 2026-12-10 二轮实测：SURFACEBODY 才是"选中曲面体"的正确类型
        # （ret=True、count=1、type=75）；旧写法只用 SURFACEBODYFEATURE，选中的是特征
        # 而不是体，FeatureBossThicken 拿不到可加厚对象。
        picked = False
        for kind in ("SURFACEBODY", "SURFACEBODYFEATURE"):
            _select(ext, name, kind, mark, append=count > 0)
            if _selection_count(doc) > before:
                picked = True
                break
        if picked:
            count += 1
        else:
            log("曲面 %s 没选上（选择集计数没变）" % name)
    if count == 0:
        raise sw_com.SwError(
            "SELECT_FAILED：这些名字都不是曲面：%s。曲面特征名见 surf_* 的返回值"
            % "、".join(targets)
        )
    return count


# ------------------------------------------------------------ 结果回报

def _report(doc, feat, note=""):
    """任何曲面特征做完都走这里：回读特征名、实体类型、面积、体积。"""
    data = {"ok": True}
    if feat is not None:
        data["feature"] = _remember_surface(doc, feat) or "?"
    try:
        sw_com._value(doc, "EditRebuild3")
    except Exception:  # noqa: BLE001
        pass
    try:
        snap = sw_com.geometry_snapshot(doc)
        # 桥给的是 snake_case（volume_mm3 / surface_area_mm2），曲面侧前端读的
        # 是 camelCase。之前这里直接按 camelCase 查 snap，键永远不存在，
        # 于是所有曲面工具的体积面积被静默吞掉——必须显式映射一次。
        for src, dst in (
            ("volume_mm3", "volumeMm3"),
            ("surface_area_mm2", "areaMm2"),
            ("volumeMm3", "volumeMm3"),      # 兼容将来桥改成 camelCase
            ("areaMm2", "areaMm2"),
            ("massError", "massError"),
            ("bodyType", "bodyType"),
            ("rebuildErrors", "rebuildErrors"),
        ):
            if src in snap and dst not in data:
                data[dst] = snap[src]
    except Exception as exc:  # noqa: BLE001
        log("geometry_snapshot 失败: %s" % exc)
    # 曲面特征真的进文档了吗？SW 把曲面体挂在「曲面实体」文件夹的子链上，
    # FirstFeature / GetFirstSubFeature 都遍历不到它（实测树里 19 项没有它），
    # GetBodies2 又恒 None，所以只有两个可信判据：GetFeatureCount 和按名字能不能选中。
    try:
        data["featureCount"] = int(sw_com._value(doc, "GetFeatureCount") or 0)
    except Exception:  # noqa: BLE001
        pass
    name = data.get("feature") or ""
    if name and name != "?":
        try:
            sw_com._clear_selection(doc)
            _select(doc.Extension, name, "SURFACEBODYFEATURE", 0, False)
            data["bodies"] = 1 if _selection_count(doc) > 0 else 0
            sw_com._clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass
    if note:
        data["note"] = note
    return data


def _feat_name(feat):
    try:
        return str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        return ""


def _feat_type(feat):
    try:
        return str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        return ""


def _last_feature(doc):
    """取刚新增的最后一个特征。曲面 API 很多返回 None，只认这个回读。"""
    try:
        return sw_com._value(doc.Extension, "GetLastFeatureAdded")
    except Exception:  # noqa: BLE001
        return None


def _feature_count(doc):
    try:
        return int(sw_com._value(doc, "GetFeatureCount") or 0)
    except Exception:  # noqa: BLE001
        return -1


def _feature_names(doc):
    """顶层特征名列表（按树顺序）。用来对比 op 前后真正新增了哪个特征。"""
    out = []
    try:
        f = sw_com._value(doc, "FirstFeature")
        while f is not None:
            try:
                out.append(str(sw_com._value(f, "Name") or ""))
            except Exception:  # noqa: BLE001
                pass
            f = sw_com._value(f, "GetNextFeature")
    except Exception:  # noqa: BLE001
        pass
    return out


def _new_feature_or_fail(doc, before_count, before_name, what, detail,
                         before_names=None):
    after_names = _feature_names(doc)
    added = [n for n in after_names if n not in (before_names or [])]
    feat = None
    # 优先取顶特征树里真正新增的特征；GetLastFeatureAdded 在部分曲面操作后
    # 会指向临时草图（实测 surf_extrude 返回「草图1<2>」而树里是「曲面-拉伸1」）。
    for n in reversed(added):
        try:
            cand = doc.FeatureByName(n)
        except Exception:  # noqa: BLE001
            cand = None
        if cand is not None:
            feat = cand
            break
    if feat is None:
        feat = _last_feature(doc)
    name = _feat_name(feat)
    after = _feature_count(doc)
    if feat is None or not name or (before_count >= 0 and after >= 0 and after <= before_count) \
            or name == before_name:
        raise sw_com.SwError(
            "FEATURE_FAILED：%s 没生成（%s；特征树 %s → %s，最后特征 %r，新增 %r）。"
            "多半是选择集/草图不闭合或截面不兼容"
            % (what, detail, before_count, after, name, added)
        )
    return feat


def _fail_feature(feat, what, detail):
    if feat is None:
        raise sw_com.SwError("FEATURE_FAILED：%s 没生成（%s）。多半是选择集不对，先用 sw_forge_mass_properties 看特征树" % (what, detail))
    return feat


# ------------------------------------------------------------ 八个操作

def surf_revolve(args):
    """旋转曲面。草图绕轴转。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    sketch = str(_need(args, "sketch"))
    angle = float(args.get("angle") or 360.0)
    if angle <= 0:
        raise sw_com.SwError("BAD_REQUEST：angle 必须大于 0")

    ext = doc.Extension
    sw_com._clear_selection(doc)

    ok, used = _select_first(ext, sketch, ["SKETCH"], 4, doc=doc)
    if not ok:
        raise sw_com.SwError(
            "SELECT_FAILED：选不中草图 %s。特征树里的确切名字要用 sw_forge_mass_properties 查，别凭记忆"
            % sketch
        )

    axis = str(args.get("axis") or "").strip()
    axis_kind = ""
    if axis:
        ok, axis_kind = _select_first(ext, axis, ["AXIS", "EDGE", "SKETCH"], 1, append=True, doc=doc)
        if not ok:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中回转轴 %s（试过 AXIS / EDGE / SKETCH 三种类型）。"
                "也可以不给 axis，改在草图里画一条中心线" % axis
            )

    rev_type = {"one": 0, "mid": 1, "two": 2}.get(str(sw_com.arg(args, "revType") or "one"), 0)
    fm = doc.FeatureManager
    feat = fm.InsertRevolvedRefSurface(
        math.radians(angle),
        bool(args.get("reverse", False)),
        0.0,
        rev_type,
    )
    detail = "草图 %s mark4%s" % (sketch, "，轴 %s(%s) mark1" % (axis, axis_kind) if axis else "，无轴")
    _fail_feature(feat, "旋转曲面", detail)
    return _report(doc, feat)


def surf_sweep(args):
    """扫描曲面。轮廓沿路径扫。

    2026-12-25 实机（SW2025）：圆形轮廓扫描（circularProfile=true, diameter 单位 mm）
    内部按米传给 CircularProfileDiameter；UseFeatScope/UseAutoSelect/BMergeSmoothFaces
    跟官方示例取 True。路径只选草图的一部分时用 `sketch_contour`（闭合轮廓）或
    `sketch_group`；其中 **圆形轮廓扫描的路径底层必须是 SELOBJGROUP 选择组
    （界面「闭合组」，type=155）**。多轮廓草图里 `sketch_contour` 走 IContour
    type=96 时，SW2025 的 InsertSweepSurface3 会静默把路径当第一个轮廓（选下方
    Arc2 却生成上方 Ø90 环）；现在 circularProfile 下自动把 `sketch_contour`
    的段名转成 `sketch_group` 再按 mark4 成组，两个闭合轮廓都能落到各自位置。
    直接选单段 EXTSKETCHSEGMENT mark4（不成组）仍不稳定。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    raw_path = args.get("path")
    profile = str(args.get("profile") or "").strip()
    circular = bool(sw_com.arg(args, "circularProfile", False))
    diameter = float(args.get("diameter") or 10.0)
    twist = float(args.get("twist") or 0.0)

    if not profile and not circular:
        raise sw_com.SwError("BAD_REQUEST：要么给 profile（轮廓草图），要么 circularProfile=true")

    ext = doc.Extension
    sw_com._clear_selection(doc)

    if profile:
        ok, _ = _select_first(ext, profile, ["SKETCH"], 1, doc=doc)
        if not ok:
            raise sw_com.SwError("SELECT_FAILED：选不中轮廓草图 %s" % profile)

    if isinstance(raw_path, dict):
        # 支持只选整张草图的一部分：sketch_contour（闭合轮廓）/ sketch_segment / sketch_group
        path_sel = raw_path
        path_kind = str(raw_path.get("kind") or "sketch_contour").strip().lower()
        if circular and path_kind in ("sketch_contour", "sketchcontour", "contour"):
            # SW2025 实机：圆形轮廓扫描路径必须用选择组（界面「闭合组」）；
            # IContour(type=96) 在多轮廓草图里会被 InsertSweepSurface3 当第一个轮廓。
            sketch_name = str(raw_path.get("sketch") or "").strip()
            if not sketch_name:
                raise sw_com.SwError("BAD_REQUEST：sketch_contour 路径需要 sketch 名")
            seg_names = semantic_select.contour_segment_names(
                doc, sketch_name, raw_path.get("index", raw_path.get("contour", 1)))
            path_sel = {"kind": "sketch_group", "sketch": sketch_name,
                        "segments": seg_names}
        try:
            pinfo = semantic_select.select(
                doc, path_sel, mark=4, append=bool(profile),
                default_kind="sketch_contour", allow_group_fallback=True)
        except sw_com.SwError as exc:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中路径 %s（%s）"
                % (semantic_select.label_of(raw_path), exc)) from exc
        path_label = pinfo.get("label") or semantic_select.label_of(raw_path)
    else:
        path = str(_need(args, "path"))
        ok, _ = _select_first(ext, path, ["SKETCH"], 4, append=bool(profile), doc=doc)
        if not ok:
            raise sw_com.SwError("SELECT_FAILED：选不中路径草图 %s" % path)
        path_label = path

    fm = doc.FeatureManager
    # (Propagate, TwistCtrlOption, KeepTangency, BAdvancedSmoothing,
    #  StartMatchingType, EndMatchingType, PathAlign, UseFeatScope, UseAutoSelect,
    #  TwistAngle, BMergeSmoothFaces, CircularProfile, CircularProfileDiameter, Direction)
    # 2026-12-16 实机：TwistCtrlOption 写死 0 时 twist 不生效（bbox 仍 120.8 而非 130.4）；
    # 有 twist 时切到 swTwistControlConstantTwistAlongPath = 8（同 feat_sweep_cut 的档位）。
    if circular:
        # 圆形轮廓扫描：API 直径是米；官方示例 UseFeatScope/UseAutoSelect/BMergeSmoothFaces=True
        feat = fm.InsertSweepSurface3(
            False, (8 if twist else 0), True, True,
            0, 0, 0, True, True,
            math.radians(twist), True, True, diameter * sw_com.MM, 0,
        )
    else:
        feat = fm.InsertSweepSurface3(
            True, (8 if twist else 0), True, True,
            0, 0, 0, False, False,
            math.radians(twist), False, False, 0, 0,
        )
    detail = "轮廓 %s，路径 %s mark4" % (
        profile or ("圆形轮廓 Ø%gmm" % diameter), path_label)
    if feat is None:
        detail += "；当时选择集=%s" % (semantic_select.describe_selection(doc),)
    _fail_feature(feat, "扫描曲面", detail)
    return _report(doc, feat)
    # 2027-01-01 已进行优化 fp=f62d210d


def _selector_list(raw):
    """把 profiles / boundaries 这类列表统一成 list（单个字符串/对象也接受）。"""
    if raw is None:
        return []
    if isinstance(raw, (str, dict)):
        raw = [raw]
    out = []
    for item in raw:
        if isinstance(item, str):
            if item.strip():
                out.append(item.strip())
        elif isinstance(item, dict):
            out.append(item)
    return out


def surf_loft(args):
    """放样曲面（真正的曲面特征 InsertLoftRefSurface2，不是实体凸台放样）。

    2026-12-24 实机（SOLIDWORKS 2024）：两张圆草图各 SELECT mark=1 后调
    `InsertLoftRefSurface2(False, True, True, 1.0, 0, 0)` 生成「曲面-放样1」/
    BlendRefSurface；方法返回 None，必须用 GetLastFeatureAdded 回读。
    旧实现误用 InsertProtrusionBlend2（实体凸台/合并），会生成实体而不是曲面。

    T16（2026-12-24）：profiles / guides 支持统一语义选择器：
      * 字符串保持旧语义（整特征/整草图）
      * {"kind":"sketch_segment","sketch":"草图1","name":"直线1"}
      * {"kind":"sketch_contour","sketch":"草图1","index":1}
      * {"kind":"sketch_group","sketch":"草图1","segments":["直线1","直线2"]}
    选择组可直接作为放样轮廓（实机：SELOBJGROUP 后 InsertLoftRefSurface2 成功）。
    引导线使用 mark=2（2026-12-25 实机：mark=4 会得到多个 D 形面，mark=2 才与模板
    引导放样面积一致）；引导线选择失败会直接抛 SELECT_FAILED，不再静默降级。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    profiles = _selector_list(args.get("profiles"))
    if len(profiles) < 2:
        raise sw_com.SwError("BAD_REQUEST：profiles 至少要两个轮廓（草图或语义选择器）")
    closed = bool(args.get("closed", False))
    keep_tangency = bool(args.get("keepTangency", True))
    force_non_rational = bool(args.get("forceNonRational", True))
    tess = float(args.get("tessToleranceFactor", 1.0) or 1.0)

    sw_com._clear_selection(doc)
    profile_labels = []
    # 真机配方：放样轮廓全部 mark=1（不是 1,2,3…）。
    for index, selector in enumerate(profiles):
        try:
            info = semantic_select.select(
                doc, selector, mark=1, append=index > 0,
                default_kind="sketch", allow_group_fallback=True)
        except sw_com.SwError as exc:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中第 %d 个放样轮廓 %s（%s）"
                % (index + 1, semantic_select.label_of(selector), exc)) from exc
        profile_labels.append(info.get("label") or semantic_select.label_of(selector))

    guide_labels = []
    for selector in _selector_list(args.get("guides")):
        try:
            # 实机（2026-12-25）：曲面放样 InsertLoftRefSurface2 的引导线 mark=2。
            # mark=4 会把引导链拆成多个 D 形面；mark=8/不加引导则退化成无引导曲面。
            info = semantic_select.select(
                doc, selector, mark=2, append=True,
                default_kind="sketch", allow_group_fallback=True)
            guide_labels.append(info.get("label") or semantic_select.label_of(selector))
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "SELECT_FAILED：选不中引导线 %s（%s）"
                % (semantic_select.label_of(selector), exc)) from exc

    before_count = _feature_count(doc)
    before_name = _feat_name(_last_feature(doc))
    before_names = _feature_names(doc)
    # (Closed, KeepTangency, ForceNonRational, TessToleranceFactor, StartMatchingType, EndMatchingType)
    # 注意是 IModelDoc2.InsertLoftRefSurface2（doc 上），不是 FeatureManager 上；
    # 写 fm.InsertLoftRefSurface2 会报 AttributeError: <unknown>.InsertLoftRefSurface2。
    doc.InsertLoftRefSurface2(closed, keep_tangency, force_non_rational, tess, 0, 0)
    detail = "轮廓 %s（全部 mark1）" % "、".join(profile_labels)
    if guide_labels:
        detail += "；引导线 %s（mark2）" % "、".join(guide_labels)
    feat = _new_feature_or_fail(doc, before_count, before_name, "放样曲面", detail,
                                before_names=before_names)
    return _report(doc, feat)


def surf_fill(args):
    """填充曲面。闭合边界补面。

    T18（2026-12-24）开放 InsertFillSurface2 参数：
      * resolution 1/2/3（旧 32 兼容为 3）
      * options 位掩码 或 optimizeSurface/tryToFormSolid/mergeResult/
        reverseDirection/reverseSurface 布尔开关
      * boundaries 支持语义选择器与字符串；curvature=contact/tangent
        时边界 mark 用 257/513（按 SW 官方文档）
      * constraintCurves 用 mark=4 选择（语义选择器或字符串）
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    boundaries = _selector_list(args.get("boundaries"))
    raw_res = args.get("resolution")
    if raw_res is None:
        resolution = 3
    else:
        try:
            resolution = int(raw_res)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：resolution 必须是整数 1/2/3") from exc
        if resolution == 32:
            resolution = 3  # 旧默认 32 不是官方档位，按旧意图取最高档
        if resolution not in (1, 2, 3):
            raise sw_com.SwError(
                "BAD_REQUEST：resolution 只能是 1/2/3（曲面填充分辨率；旧值 32 兼容为 3），收到 %s"
                % raw_res)

    curvature = str(args.get("curvature") or "").strip().lower()
    if curvature in ("contact", "swcontact", "0", "接触"):
        boundary_mark = 257
    elif curvature in ("tangent", "swtangent", "1", "相切"):
        boundary_mark = 513
    elif curvature in ("", "none", "free", "default"):
        boundary_mark = 1
    else:
        raise sw_com.SwError(
            "BAD_REQUEST：curvature 只能为空、contact 或 tangent（收到 %r）" % curvature)

    raw_options = args.get("options")
    if raw_options is None:
        options = 0
        if bool(args.get("optimizeSurface", args.get("optimize", False))):
            options |= 1
        if bool(args.get("tryToFormSolid", args.get("formSolid", False))):
            options |= 2
        if bool(args.get("mergeResult", args.get("merge", False))):
            options |= 4
        if bool(args.get("reverseDirection", False)):
            options |= 8
        if bool(args.get("reverseSurface", False)):
            options |= 16
    else:
        try:
            options = int(raw_options)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：options 必须是整数位掩码") from exc
        if options < 0:
            raise sw_com.SwError("BAD_REQUEST：options 不能为负（收到 %s）" % options)

    constraints = _selector_list(args.get("constraintCurves"))

    ext = doc.Extension
    if boundaries or constraints:
        sw_com._clear_selection(doc)
    picked_boundaries = 0
    boundary_labels = []
    for selector in boundaries:
        if isinstance(selector, dict):
            mark = int(selector.get("mark") or boundary_mark)
            try:
                info = semantic_select.select(
                    doc, selector, mark=mark, append=picked_boundaries > 0,
                    default_kind="sketch_segment", allow_group_fallback=False)
                boundary_labels.append(info.get("label") or semantic_select.label_of(selector))
                picked_boundaries += 1
            except sw_com.SwError as exc:
                log("边界 %s 没选上，继续（%s）" % (semantic_select.label_of(selector), exc))
        else:
            ok, _ = _select_first(ext, selector, ["EDGE", "SKETCH", "REFERENCE"],
                                  boundary_mark, append=picked_boundaries > 0, doc=doc)
            if ok:
                boundary_labels.append(selector)
                picked_boundaries += 1
            else:
                log("边界 %s 没选上，继续" % selector)

    if boundaries and picked_boundaries < len(boundaries):
        raise sw_com.SwError(
            "SELECT_FAILED：填充边界只选上 %d/%d（%s）"
            % (picked_boundaries, len(boundaries), "、".join(boundary_labels) or "无"))

    # sketch_contour 选中后是 IContour（SW 选择类型 96），InsertFillSurface2 仅在
    # 显式把该对象作为 VPatchBoundaries 传入时才认（官方 Insert Fill-surface 示例）；
    # 只放选择集/传 EMPTY 会返回空特征，2026-12-25 实机确认。
    contour_sel_obj = None
    for selector in boundaries:
        if isinstance(selector, dict):
            skind = str(selector.get("kind") or selector.get("type") or "sketch_segment").lower()
            if skind in ("sketch_contour", "sketchcontour", "contour"):
                try:
                    contour_sel_obj = doc.SelectionManager.GetSelectedObject6(1, boundary_mark)
                except Exception:  # noqa: BLE001
                    contour_sel_obj = None
                break

    constraint_labels = []
    for selector in constraints:
        if isinstance(selector, dict):
            try:
                info = semantic_select.select(
                    doc, selector, mark=4, append=True,
                    default_kind="sketch_segment", allow_group_fallback=False)
                constraint_labels.append(info.get("label") or semantic_select.label_of(selector))
            except sw_com.SwError as exc:
                raise sw_com.SwError(
                    "SELECT_FAILED：约束曲线 %s 没选上（%s）"
                    % (semantic_select.label_of(selector), exc)) from exc
        else:
            ok, _ = _select_first(ext, selector, ["EDGE", "SKETCH", "REFERENCE"],
                                  4, append=True, doc=doc)
            if not ok:
                raise sw_com.SwError("SELECT_FAILED：约束曲线 %s 没选上" % selector)
            constraint_labels.append(selector)

    try:
        empty = sw_com.empty_dispatch()
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：缺 pywin32（%s）" % exc)

    fm = doc.FeatureManager
    # (Resolutions, Options, VPatchBoundaries, VCurvatureControlType, VFaces, VConstraintCurves)
    if contour_sel_obj is not None:
        feat = fm.InsertFillSurface2(resolution, options, contour_sel_obj,
                                     0 if boundary_mark != 513 else 1, empty, empty)
    else:
        feat = fm.InsertFillSurface2(resolution, options, empty, empty, empty, empty)
    detail = "边界 %s（mark%s）" % (
        "、".join(boundary_labels) if boundary_labels else "沿用当前选择集", boundary_mark)
    detail += "，resolution=%s，options=%s" % (resolution, options)
    if constraint_labels:
        detail += "，约束曲线 %s（mark4）" % "、".join(constraint_labels)
    _fail_feature(feat, "填充曲面", detail)
    return _report(doc, feat)
    # 2027-01-01 已进行优化 fp=98817eee


_NETBLEND_CURVE_MARKS = {
    1: ([8193, 16385, 24577], [12289, 24577]),
    2: ([8194, 16386, 24578], [16386, 28674]),
}


def _netblend_selector(doc, selector):
    """边界曲面的曲线选择器归一化：字符串可给 段名@草图名 / 单段草图名 / 曲面体名。"""
    if isinstance(selector, dict):
        return selector
    text = str(selector or "").strip()
    if not text:
        raise sw_com.SwError("BAD_REQUEST：边界曲线选择器不能为空")
    if "@" in text:
        raise sw_com.SwError(
            "BAD_REQUEST：surf_net_blend 不接受草图段名 %s；当前只开放曲面体/边/面选择器"
            % text)
    feat = sw_com.find_feature(doc, text)
    if feat is not None:
        kind = semantic_select._feature_type(feat)
        raise sw_com.SwError(
            "BAD_REQUEST：%s 是特征（%s），不是曲面体/边/面；surf_net_blend 当前只开放 "
            "surface_body / edge / face 选择器，草图请改用 surf_loft"
            % (text, kind or "未知类型"))
    return {"kind": "surface_body", "name": text}


_NETBLEND_RETRY_SLEEP = 0.18


def _netblend_prepare(doc, raw_d1, raw_d2):
    """校验并规范化边界曲线；在尝试重试之前只做一次，避免参数错被当成抖动重试。"""
    prepared = {1: [], 2: []}
    for direction, raw_items in ((1, raw_d1), (2, raw_d2)):
        normal_marks, group_marks = _NETBLEND_CURVE_MARKS[direction]
        for index, raw_sel in enumerate(raw_items):
            sel = _netblend_selector(doc, raw_sel)
            kind = str(sel.get("kind") or sel.get("type") or "").strip().lower()
            kind = semantic_select._KIND_ALIASES.get(kind, kind)
            # 2026-12-24 实机：草图整圆作为边界曲线直接调 InsertNetBlend2 会让
            # SW2024 SP0.1 崩溃（服务器出现意外情况）。在找到安全配方前，边界曲面
            # 只开放曲面体/边/面三类几何选择器；T16 的草图段/轮廓/选择组仍用于放样/填充。
            if kind not in ("surface_body", "edge", "face"):
                raise sw_com.SwError(
                    "BAD_REQUEST：surf_net_blend 当前只开放 surface_body / edge / face 选择器"
                    "（收到 %s）。草图曲线/选择组路径在 SW2024 SP0.1 实机曾触发崩溃，"
                    "暂未开放；可先用 surf_planar / surf_extrude / surf_loft 生成曲面，"
                    "再按曲面体或边选择，或改用 surf_loft 选草图轮廓。" % (kind or "空"))
            if kind == "sketch_group":
                if index >= len(group_marks):
                    raise sw_com.SwError(
                        "BAD_REQUEST：方向%d的选择组最多 %d 组（官方 mark 档位）"
                        % (direction, len(group_marks)))
                mark = int(sel.get("mark") or group_marks[index])
            else:
                if index >= len(normal_marks):
                    raise sw_com.SwError(
                        "BAD_REQUEST：方向%d最多 %d 条曲线（官方 mark 档位）"
                        % (direction, len(normal_marks)))
                mark = int(sel.get("mark") or normal_marks[index])
            prepared[direction].append((sel, kind, mark))
    return prepared


def _netblend_select_curves(doc, prepared):
    """按方向/顺序选中全部曲线，并在调用 SW API 前核对数量与 mark。"""
    sw_com._clear_selection(doc)
    selected = {1: [], 2: []}
    expected_marks = []
    for direction in (1, 2):
        for index, (sel, _kind, mark) in enumerate(prepared[direction]):
            try:
                info = semantic_select.select(
                    doc, sel, mark=mark, append=True,
                    default_kind="sketch_segment", allow_group_fallback=False,
                    allow_id_fallback=True, allow_seg_fallback=False)
            except sw_com.SwError as exc:
                raise sw_com.SwError(
                    "SELECT_FAILED：方向%d第%d条边界曲线 %s 没选上（mark=%s；%s）"
                    % (direction, index + 1, semantic_select.label_of(sel), mark, exc)) from exc
            expected_marks.append(mark)
            selected[direction].append({
                "selector": sel,
                "info": info,
                "mark": mark,
                "tangentType": int(sel.get("tangentType", 0)),
                "draftAngle": float(sel.get("draftAngle", 0.0) or 0.0),
                "tangentLength": float(sel.get("tangentLength", 1.0) or 1.0),
                "tangentLengthApplyAll": bool(sel.get("tangentLengthApplyAll", True)),
            })
    got = _selection_count(doc)
    if got != len(expected_marks):
        raise sw_com.SwError(
            "SELECT_FAILED：边界曲线选择集数量不对（期望 %d，实际 %d；mark=%s）"
            % (len(expected_marks), got, expected_marks))
    actual_marks = [
        semantic_select._selection_mark(doc, i)
        for i in range(1, len(expected_marks) + 1)
    ]
    # 某些早期绑定下 GetSelectedObjectMark 读不到会统一 -1；读得到时必须逐项吻合，
    # 否则 SetNetBlendCurveData 即使写入，InsertNetBlend2 也会静默不生成特征。
    if any(m >= 0 for m in actual_marks) and sorted(actual_marks) != sorted(expected_marks):
        raise sw_com.SwError(
            "SELECT_FAILED：边界曲线选择 mark 不一致（期望 %s，实际 %s）"
            % (expected_marks, actual_marks))
    return selected


def _surf_net_blend_once(doc, prepared, *, create_solid, merge, feature_scope,
                         auto_select, tess, force_non_rational,
                         influence1, influence2, trim1, trim2, closed1, closed2,
                         ctx=None):
    selected = _netblend_select_curves(doc, prepared)
    n1 = len(selected[1])
    n2 = len(selected[2])
    fm = doc.FeatureManager
    for direction in (1, 2):
        for idx, item in enumerate(selected[direction]):
            draft_rad = math.radians(item["draftAngle"])
            try:
                fm.SetNetBlendCurveData(
                    direction - 1, idx, item["tangentType"], draft_rad,
                    item["tangentLength"], item["tangentLengthApplyAll"])
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError(
                    "COM_ERROR：SetNetBlendCurveData 方向%d曲线%d 设置失败（%s）"
                    % (direction, idx, exc)) from exc
        try:
            fm.SetNetBlendDirectionData(
                direction - 1,
                influence1 if direction == 1 else influence2,
                1 if (trim1 if direction == 1 else trim2) else 0,
                closed1 if direction == 1 else closed2,
                False)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "COM_ERROR：SetNetBlendDirectionData 方向%d 设置失败（%s）"
                % (direction, exc)) from exc

    labels1 = [x["info"].get("label") or semantic_select.label_of(x["selector"])
               for x in selected[1]]
    labels2 = [x["info"].get("label") or semantic_select.label_of(x["selector"])
               for x in selected[2]]
    detail = "方向1 %s；方向2 %s；createSolid=%s；marks=%s" % (
        "、".join(labels1) or "（空）", "、".join(labels2) or "（空）",
        create_solid, [item["mark"] for d in (1, 2) for item in selected[d]])
    before_count = _feature_count(doc)
    before_name = _feat_name(_last_feature(doc))
    before_names = _feature_names(doc)
    if ctx is not None:
        ctx.update({
            "ready": True,
            "before_count": before_count,
            "before_name": before_name,
            "before_names": before_names,
            "detail": detail,
        })
    # 参数顺序按官方 InsertNetBlend2：
    # (Type, NCurvesDir1, NCurvesDir2, HasCenterline, TessTolFactor, WantsSolid,
    #  MergeBody, FeatureScope, AutoSelect, Thin, Thickness1, Thickness2,
    #  ReverseThickness, ThinSolidType, UseSharedThickness, CapEnds, EndThickness,
    #  AutoFillet, FilletRadius, ForceNonRational, CreateSolid)
    fm.InsertNetBlend2(
        2, n1, n2, False, tess, False, merge, feature_scope, auto_select,
        False, -1.0, -1.0, False, -1, False, False, -1.0, False, -1.0,
        force_non_rational, create_solid)
    feat = _new_feature_or_fail(doc, before_count, before_name, "边界曲面", detail,
                                before_names=before_names)
    return _report(doc, feat, note="边界曲面（NetBlend）：%s" % detail)


def surf_net_blend(args):
    """边界曲面（NetBlend，T18）。

    InsertNetBlend2 的曲线选择 mark 严格按 SOLIDWORKS 官方文档：
      * 草图曲线 / 面：方向1 8193/16385/24577，方向2 8194/16386/24578
      * 3D 草图选择组 SELOBJGROUP：方向1 12289/24577，方向2 16386/28674
    每个方向最多 3 条曲线；默认 CreateSolid=False（Type=2 曲面）。
    调用前先完成全部选择并设置曲线/方向数据，任一选择失败直接抛错，不进入 SW API。
    `retries` 默认 1：仅在 SELECT_FAILED / FEATURE_FAILED 时清选择集、重新激活文档
    后整轮重试一次，用来吸收复杂曲面件上偶发的选边/特征回读抖动。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    raw_d1 = _selector_list(args.get("direction1", args.get("curves1")))
    raw_d2 = _selector_list(args.get("direction2", args.get("curves2")))
    if not raw_d1 and not raw_d2:
        raise sw_com.SwError("BAD_REQUEST：surf_net_blend 需要 direction1 或 direction2 曲线")
    if len(raw_d1) > 3 or len(raw_d2) > 3:
        raise sw_com.SwError(
            "BAD_REQUEST：每个方向最多 3 条曲线（官方 mark 档位限制），"
            "direction1=%d，direction2=%d" % (len(raw_d1), len(raw_d2)))

    create_solid = bool(args.get("createSolid", args.get("solid", False)))
    merge = bool(args.get("merge", args.get("mergeBody", False)))
    feature_scope = bool(args.get("featureScope", False))
    auto_select = bool(args.get("autoSelect", True))
    tess = float(args.get("tessToleranceFactor", 0.0001) or 0.0001)
    force_non_rational = bool(args.get("forceNonRational", True))
    influence1 = int(args.get("influence1", 32))
    influence2 = int(args.get("influence2", 32))
    trim1 = bool(args.get("trim1", False))
    trim2 = bool(args.get("trim2", False))
    closed1 = bool(args.get("closed1", False))
    closed2 = bool(args.get("closed2", False))

    raw_retries = sw_com.arg(args, "retries", 1)
    try:
        retries = int(raw_retries)
    except (TypeError, ValueError) as exc:
        raise sw_com.SwError("BAD_REQUEST：retries 必须是 0–2 的整数") from exc
    if retries < 0 or retries > 2:
        raise sw_com.SwError("BAD_REQUEST：retries 只能是 0–2（默认 1）")

    prepared = _netblend_prepare(doc, raw_d1, raw_d2)
    max_attempts = retries + 1
    for attempt in range(1, max_attempts + 1):
        ctx = {}
        try:
            out = _surf_net_blend_once(
                doc, prepared,
                create_solid=create_solid, merge=merge, feature_scope=feature_scope,
                auto_select=auto_select, tess=tess, force_non_rational=force_non_rational,
                influence1=influence1, influence2=influence2,
                trim1=trim1, trim2=trim2, closed1=closed1, closed2=closed2,
                ctx=ctx)
            out["attempts"] = attempt
            out["retriesUsed"] = attempt - 1
            if attempt > 1 and out.get("note"):
                out["note"] += "（第 %d 次尝试成功）" % attempt
            return out
        except sw_com.SwError as exc:
            try:
                sw_com._clear_selection(doc)
            except Exception:  # noqa: BLE001
                pass
            msg = str(exc)
            # 特征可能其实已经落地、只是 GetLastFeatureAdded/特征树回读慢一拍：
            # 重试前先隔一会儿只复查特征树，查到就按成功返回，避免重复插入；
            # 确认不到才清选择集重新整轮选择+插入。
            if msg.startswith("FEATURE_FAILED") and ctx.get("ready"):
                try:
                    sw_com._activate_doc(doc)
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(_NETBLEND_RETRY_SLEEP)
                try:
                    feat = _new_feature_or_fail(
                        doc, ctx["before_count"], ctx["before_name"], "边界曲面",
                        ctx["detail"], before_names=ctx["before_names"])
                except sw_com.SwError as recheck_exc:
                    exc = recheck_exc
                    msg = str(exc)
                else:
                    out = _report(doc, feat,
                                  note="边界曲面（NetBlend）：%s（延迟回读确认成功）"
                                  % ctx["detail"])
                    out["attempts"] = attempt
                    out["retriesUsed"] = attempt - 1
                    if attempt > 1 and out.get("note"):
                        out["note"] += "（第 %d 次尝试成功）" % attempt
                    return out
            retryable = msg.startswith(("SELECT_FAILED", "FEATURE_FAILED"))
            if attempt >= max_attempts or not retryable:
                if attempt > 1:
                    raise sw_com.SwError(
                        "%s（边界曲面共尝试 %d 次仍失败）" % (msg, attempt)) from exc
                raise
            try:
                sw_com._activate_doc(doc)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(_NETBLEND_RETRY_SLEEP)
    # 2027-01-01 已进行优化 fp=ed6ca250


def surf_stitch(args):
    """缝合曲面，可尝试形成实体。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    names = [str(n) for n in (args.get("bodies") or []) if str(n).strip()]
    form_solid = bool(sw_com.arg(args, "formSolid", True))
    tol = float(args.get("tolerance") or 0.01)
    if tol <= 0:
        raise sw_com.SwError("BAD_REQUEST：tolerance 必须大于 0")

    sw_com._clear_selection(doc)
    count = _select_bodies(doc, names, mark=1)

    fm = doc.FeatureManager
    # 特征树计数做前后对比：实测 formSolid=true 缝不动时 InsertSewRefSurface 仍会回一个
    # 名字的对象，但特征不进树（featureCount 不变）——光判 `feat is None` 会假成功。
    try:
        before = int(sw_com._value(doc, "GetFeatureCount") or 0)
    except Exception:  # noqa: BLE001
        before = -1
    solid_before = _solid_count(doc)
    # (UseGapFilters, TryToFormSolid, MergeEntities, KnitTolerance, MaxValueForGapRange)
    feat = fm.InsertSewRefSurface(True, form_solid, True, tol, max(tol * 10.0, tol + 0.01))
    try:
        after = int(sw_com._value(doc, "GetFeatureCount") or 0)
    except Exception:  # noqa: BLE001
        after = before
    if feat is None or (before >= 0 and after <= before):
        raise sw_com.SwError(
            "SEW_NO_BODY：选中了 %d 个曲面（mark1，公差 %s mm，formSolid=%s），SW 仍拒绝缝合"
            "（特征树 %s → %s，没新增 SewRefSurface）。先确认各曲面确实共边/间隙在公差内；"
            "已缝过的曲面再缝会撞名失效。" % (count, tol, form_solid, before, after)
        )
    if form_solid:
        # TryToFormSolid=True 在曲面仍有开口/缝隙超公差时不会失败，而是静默降级成曲面缝合；
        # 只看特征数增长会把这种情况当成功返回。这里按实体数增加与否再判一次。
        try:
            sw_com._value(doc, "EditRebuild3")
        except Exception:  # noqa: BLE001
            pass
        solid_after = _solid_count(doc)
        formed = _stitch_formed_solid(solid_before, solid_after)
        if formed is False:
            feat_name = _feat_name(feat) or _feat_name(_last_feature(doc)) or "?"
            raise sw_com.SwError(
                "SEW_NO_SOLID：已生成缝合特征 %s，但 formSolid=true 后实体数没有增加"
                "（%s → %s；公差 %s mm），所选曲面没有闭合成实体（仍有开口、间隙超过公差或曲面方向不一致）。"
                "如果只是要把曲面缝在一起，请显式传 formSolid=false；这次不能按实体成功返回。"
                % (feat_name, solid_before, solid_after, tol)
            )
        note = "缝成实体"
        if solid_after >= 0:
            note += "（实体 %s → %s）" % (solid_before if solid_before >= 0 else "?", solid_after)
    else:
        solid_after = solid_before
        note = "仍为曲面"
    data = _report(doc, feat, note=note)
    if form_solid:
        data["solidCountBefore"] = solid_before
        data["solidCount"] = solid_after
    return data


def surf_thicken(args):
    """曲面加厚成实体。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    thickness = float(_need(args, "thickness"))
    if thickness <= 0:
        raise sw_com.SwError("BAD_REQUEST：thickness 必须大于 0")

    names = [str(n) for n in (args.get("bodies") or []) if str(n).strip()]
    direction = {"side1": 0, "side2": 1, "both": 2}.get(str(args.get("direction") or "side1"), 0)

    sw_com._clear_selection(doc)
    existing = 0
    try:
        existing = int(doc.SelectionManager.GetSelectedObjectCount2(-1) or 0)
    except Exception:  # noqa: BLE001
        existing = 0
    if names or existing == 0:
        _select_bodies(doc, names, mark=1)

    fm = doc.FeatureManager
    # (Thickness, Direction, FaceIndex, FillVolume, Merge, UseFeatScope, UseAutoSelect)
    # 2026-12-10 逐项消融到底：
    #   ① Thickness 必须给**米**（3 mm → 0.003）；给 3.0 会被当成 3 米，SW 静默返 None；
    #   ② FillVolume 必须 False；True 时同样静默返 None（哪怕厚度单位给对）。
    # 两个条件缺一不可，且签名本身（7 参）从 sldworks.tlb 核对过，参数个数没问题。
    feat = fm.FeatureBossThicken(
        thickness * sw_com.MM, direction, 0,
        False,
        bool(args.get("merge", False)),
        False, True,
    )
    if feat is None:
        raise sw_com.SwError(
            "THICKEN_NO_BODY：选中了曲面 %s，SW 仍拒绝加厚（厚度 %s mm，方向 %s）。"
            "已确认「选中曲面体 + 厚度给米 + FillVolume=False」这条配方在本机可用，"
            "再失败就说明该曲面的几何不接受这个厚度（自交、闭合壳体、面组不连续）。"
            % (args.get("bodies") or "（同上一步）", thickness, args.get("direction") or "side1")
        )
    return _report(doc, feat)


def surf_planar(args):
    """平面区域：把一张闭合的平面草图直接补成一张平面曲面。

    2026-12-24 实机：选中闭合草图（Sketch, mark0）后，动态 COM 上
    `doc.InsertPlanarRefSurface` 是布尔属性（不是方法），直接调用会报
    `'bool' object is not callable`；用 sw_com._value 读属性即可。成功生成
    「曲面-基准面N」/ PlanarSurface，无返回值，靠 GetLastFeatureAdded 回读。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    sketch = str(_need(args, "sketch"))
    ext = doc.Extension
    sw_com._clear_selection(doc)
    ok = _select(ext, sketch, "SKETCH", 0, False)
    if not ok:
        ok, _ = _select_first(ext, sketch, ["SKETCH"], 0, doc=doc)
    if not ok:
        raise sw_com.SwError(
            "SELECT_FAILED：选不中闭合草图 %s（平面区域要求草图闭合且共面）" % sketch)

    before_count = _feature_count(doc)
    before_name = _feat_name(_last_feature(doc))
    before_names = _feature_names(doc)
    made = bool(sw_com._value(doc, "InsertPlanarRefSurface"))
    feat = _new_feature_or_fail(doc, before_count, before_name, "平面区域",
                                "草图 %s，SW 返回 %s" % (sketch, made),
                                before_names=before_names)
    return _report(doc, feat, note="平面区域（草图 %s）" % sketch)


def surf_extrude(args):
    """曲面拉伸（FeatureExtruRefSurface3），可选两端封盖直接成实体。

    2026-12-24 实机配方（SOLIDWORKS 2024）：
      - 单向：Sd=True，D1=D2=d → 从草图平面向法向拉伸 d；
      - 对称：Sd=False，D1=D2=d/2 → 两侧各 d/2（总深度 depth）；注意 both 是**绕草图平面
        两侧对称**，不是从草图向单侧全跨：要从 x=225 伸到 x=-225（全跨 450）得用
        direction:"one", reverse:true, depth:450（2026-12-25 零件15 实测踩过）；
      - CapEnd1/CapEnd2=True 时，闭合草图直接生成封闭实体（返回仍为 None，
        特征类型 ExtruRefSurface，但 GetBodies2(0) 得到 1 个实体）。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    sketch = str(_need(args, "sketch"))
    raw_depth = args.get("depth")
    if raw_depth is None:
        raw_depth = args.get("depthMm", args.get("depth_mm"))
    if raw_depth is None:
        raise sw_com.SwError("BAD_REQUEST：surf_extrude 需要 depth（mm，总深度 > 0）")
    depth = float(raw_depth)
    if depth <= 0:
        raise sw_com.SwError("BAD_REQUEST：depth 必须大于 0")

    direction = str(args.get("direction") or ("both" if args.get("both") else "one")).strip().lower()
    if direction in ("both", "symmetric", "sym", "mid", "two", "两侧对称"):
        symmetric = True
    elif direction in ("one", "single", "oneway", "单向"):
        symmetric = False
    else:
        raise sw_com.SwError("BAD_REQUEST：direction 只能是 one（单向）或 both（两侧对称）")
    cap = bool(args.get("cap", False))
    reverse = bool(args.get("reverse", False))
    if cap and not symmetric:
        raise sw_com.SwError(
            "BAD_REQUEST：surf_extrude 的 cap=true 目前只支持 direction=both（两侧对称）。"
            "2026-12-24 实测单向 Sd=True + CapEnd1/CapEnd2=True 仍只生成曲面不封盖；"
            "要实体请改 direction=both，或拉伸后用 surf_stitch/平面区域封盖")

    ext = doc.Extension
    sw_com._clear_selection(doc)
    ok = _select(ext, sketch, "SKETCH", 0, False)
    if not ok:
        ok, _ = _select_first(ext, sketch, ["SKETCH"], 0, doc=doc)
    if not ok:
        raise sw_com.SwError("SELECT_FAILED：选不中草图 %s" % sketch)

    d = (depth * 0.5 if symmetric else depth) * sw_com.MM
    fm = doc.FeatureManager
    before_count = _feature_count(doc)
    before_name = _feat_name(_last_feature(doc))
    before_names = _feature_names(doc)
    # (Sd, Dir, StartCond, OffsetVal, T1, T2, D1, D2, Dchk1, Dchk2,
    #  Ddir1, Ddir2, Dang1, Dang2, OffsetReverse1, OffsetReverse2,
    #  TranslateSurface1, TranslateSurface2, CapEnd1, CapEnd2,
    #  DeleteOriginalFace, KnitResult)
    fm.FeatureExtruRefSurface3(
        not symmetric, reverse, 0, 0.0, 0, 0, d, d,
        False, False, False, False, 0.0, 0.0,
        False, False, False, False,
        cap, cap, False, False,
    )
    detail = "草图 %s，%s深度 %s mm%s" % (
        sketch, "两侧对称" if symmetric else "单向", depth, "，封盖成实体" if cap else "")
    feat = _new_feature_or_fail(doc, before_count, before_name, "曲面拉伸", detail,
                                before_names=before_names)
    return _report(doc, feat, note="曲面拉伸：%s" % detail)


def _trim_tool_candidates(kind_hint):
    """剪裁工具候选选择类型。sketch / plane / curve / surface 优先，其余按常用顺序兜底。"""
    hint = str(kind_hint or "").strip().lower()
    table = {
        "sketch": ["SKETCH"],
        "2d": ["SKETCH"],
        "3d": ["SKETCH"],
        "sketch3d": ["SKETCH"],
        "平面": ["PLANE"],
        "plane": ["PLANE"],
        "curve": ["REFERENCECURVES", "CURVE", "SKETCH"],
        "曲线": ["REFERENCECURVES", "CURVE", "SKETCH"],
        "surface": ["SURFACEBODY", "SURFACEBODYFEATURE"],
        "surface_body": ["SURFACEBODY", "SURFACEBODYFEATURE"],
        "曲面": ["SURFACEBODY", "SURFACEBODYFEATURE"],
    }
    if hint in table:
        return table[hint]
    return ["SKETCH", "PLANE", "REFERENCECURVES", "CURVE", "SURFACEBODY"]


def _select_trim_tool(doc, name, kind_hint=""):
    """选中剪裁工具特征/实体，返回实际使用的选择类型。

    2026-12-25 SW2025 实测要点：标准剪裁 + Split all + Remove selections 时，
    必须**先选中剪裁工具，再调用 PreTrimSurface**。PreTrimSurface 会清掉界面
    选择集，但内部已记住剪裁工具；随后直接 PostTrimSurface 即可生成 `曲面-剪裁1`。
    如果先调用 PreTrimSurface 再选工具，PostTrimSurface 会返回 None。
    """
    ext = doc.Extension
    for kind in _trim_tool_candidates(kind_hint):
        sw_com._clear_selection(doc)
        try:
            _select(ext, name, kind, 0, False)
        except Exception:  # noqa: BLE001
            pass
        if _selection_count(doc) > 0:
            return kind
    # Feature.Select2 兜底（多文档下 SelectByID2 的 Callout 偶发不稳）
    sw_com._clear_selection(doc)
    ok, used = _select_first(ext, name, ["SKETCH", "PLANE", "REFERENCECURVES",
                                         "CURVE", "SURFACEBODY"], 0, append=False, doc=doc)
    if ok and _selection_count(doc) > 0:
        return used or "FEATURE"
    sw_com._clear_selection(doc)
    return ""


def _create_intersection_sketch(doc, body_names):
    """选两个/多个相交曲面体，调用 Sketch3DIntersections 生成 3D 草图，返回新草图名。"""
    before = _feature_names(doc)
    count = _select_bodies(doc, body_names, mark=0)
    if count < 2:
        sw_com._clear_selection(doc)
        raise sw_com.SwError(
            "SELECT_FAILED：自动交叉曲线至少要在两个相交曲面体上做（实际选中 %d 个：%s）"
            % (count, "、".join(body_names)))
    try:
        doc.Sketch3DIntersections()
    except Exception as exc:  # noqa: BLE001
        sw_com._clear_selection(doc)
        raise sw_com.SwError("FEATURE_FAILED：Sketch3DIntersections 调用失败（%s）" % exc) from exc
    after = _feature_names(doc)
    added = [n for n in after if n not in before]
    picked = ""
    for n in reversed(added):
        f = sw_com.find_feature(doc, n)
        if f is not None and "3DProfile" in _feat_type(f):
            picked = n
            break
    if not picked and added:
        picked = added[-1]
    sw_com._clear_selection(doc)
    if not picked:
        raise sw_com.SwError(
            "FEATURE_FAILED：两个曲面没有生成交叉曲线（Sketch3DIntersections 未新增特征）。"
            "请确认所选曲面体确实相交，且 names 都是曲面体名")
    return picked


def _read_trim_definition(feat):
    """回读 TrimRefSurface 的公开定义信息（剪裁类型/工具数/保留片数）。

    注：SolidWorks API 的 ISurfaceTrimFeatureData 不暴露 Surface Split Options
    （Split all / Natural）的 getter；这两个选项靠 PreTrimSurface 入参落上，
    这里只能回读特征定义中公开的字段 + 外部几何校验。
    """
    info = {}
    try:
        if hasattr(feat, "_FlagAsMethod"):
            feat._FlagAsMethod("GetDefinition")
        fdef = feat.GetDefinition()
        if fdef is None:
            return info
        for key, method, cast in (
            ("trimType", "GetType", int),
            ("trimToolCount", "GetTrimToolsCount", int),
            ("piecesToKeepCount", "GetPiecesToKeepCount", int),
        ):
            try:
                info[key] = cast(sw_com._value(fdef, method))
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return info


def _parse_trim_piece_points(raw, label):
    """解析剪裁片参考点（模型坐标 mm）为 [[x,y,z], ...]。

    支持三种写法：[x,y,z]、{"point_mm":[x,y,z]}、{"point":[x,y,z]}。
    """
    if raw is None:
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise sw_com.SwError(
            "BAD_REQUEST：%s 必须是点列表，例如 [[0,2,6],[0,8,6]]（模型坐标 mm）" % label)
    pts = []
    for idx, item in enumerate(raw, 1):
        val = item
        if isinstance(item, dict):
            val = item.get("point_mm", item.get("point"))
        if not isinstance(val, (list, tuple)) or len(val) != 3:
            raise sw_com.SwError(
                "BAD_REQUEST：%s 第 %d 个点必须是 [x,y,z]（模型坐标 mm）" % (label, idx))
        try:
            xyz = [float(val[0]), float(val[1]), float(val[2])]
        except (TypeError, ValueError) as exc:
            raise sw_com.SwError(
                "BAD_REQUEST：%s 第 %d 个点必须是数字" % (label, idx)) from exc
        if any(math.isnan(v) or math.isinf(v) for v in xyz):
            raise sw_com.SwError(
                "BAD_REQUEST：%s 第 %d 个点含 NaN/Inf" % (label, idx))
        pts.append(xyz)
    return pts


def _select_trim_pieces(doc, points):
    """按模型坐标点选剪裁片（Remove/Keep 由 PreTrimSurface 的 remove_picked 决定）。

    2026-12-25 SW2025 实测：PreTrimSurface 之后，Trim PropertyManager 只认带模型坐标的
    `SelectByID2("", "SURFACEBODY", x, y, z, True, 0, empty_dispatch(), 0)` 写进内部
    Pieces 列表；即便返回 False、SelectionManager 不显示，PostTrimSurface 仍会按这些点
    精确选中对应小片。`SelectByRay` 选整个 body 不被剪裁面板接收（曾导致 Post 返回 None）。
    点坐标是模型坐标 mm，即使被另一曲面体遮挡也能命中对应片。
    """
    ext = doc.Extension
    callout = sw_com.empty_dispatch()
    picked = []
    for idx, pt in enumerate(points, 1):
        try:
            ext.SelectByID2(
                "", "SURFACEBODY",
                float(pt[0]) * sw_com.MM,
                float(pt[1]) * sw_com.MM,
                float(pt[2]) * sw_com.MM,
                True, 0, callout, 0)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError(
                "SELECT_FAILED：选剪裁片点 #%d %s 调用异常（%s）" % (idx, pt, exc)) from exc
        picked.append(pt)
    return picked


def surf_trim(args):
    """曲面剪裁（标准剪裁；支持自动交叉曲线 + Surface Split Options）。

    两种入口：
      1) 自动交叉曲线（推荐，对应「八字环曲面」第 4 步）：
         `bodies=["曲面-扫描1","曲面-扫描2"]`，不传 tool；内部先用
         Sketch3DIntersections 生成 3D 草图，再拿它作剪裁工具。
      2) 显式剪裁工具：`tool="草图23"`（或平面/曲线/曲面体名），
         `toolKind` 可选 sketch/plane/curve/surface 强制类型。

    选片点（Remove/Keep selections 必须）：
      - `points` 或 `removePoints`（Remove 模式）：落在要移除片上的模型坐标 [x,y,z] mm。
      - `points` 或 `keepPoints`（Keep 模式）：落在要保留片上的模型坐标 [x,y,z] mm。
      示例：八字环第 4 步 Remove 两个重叠小片 → `points=[[0,2,6],[0,8,6]]`。

    关键 API 实机校准（SW2025，2026-12-25）：
      - `PreTrimSurface(BMutualTrimIn, BSplitSystemIn, BSplitLinearIn, BRemovePickedIn)`
        中 **BSplitSystemIn 语义与界面 Split all 相反**：
        docs: True=让 SW 决定哪些曲面被剪；False=剪所有可能曲面（= 界面勾选 Split all）。
        本 op 的 `splitAll` 默认 True，因此传给 API 的是 `not splitAll`（=False）。
      - `splitType="natural"`（默认）→ BSplitLinearIn=False；`"linear"` → True。
      - `removePicked=True`（默认）→ Remove selections；False → Keep selections。
      - 剪裁工具必须先选中再调 PreTrimSurface；PreTrimSurface 会清空选择集，
        但内部保留工具状态；随后用 SelectByID2 点坐标选片，再 PostTrimSurface(sew)。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    raw_bodies = args.get("bodies") or []
    if isinstance(raw_bodies, str):
        raw_bodies = [raw_bodies]
    bodies = [str(x).strip() for x in raw_bodies if str(x).strip()]
    tool = str(args.get("tool") or args.get("trimTool") or args.get("trim_tool") or "").strip()
    kind_hint = str(sw_com.arg(args, "toolKind", "") or "").strip().lower()
    intersections = sw_com.arg(args, "intersections", None)
    if intersections is None:
        intersections = sw_com.arg(args, "createIntersection", None)
    if intersections is None:
        intersections = not bool(tool)
    intersections = bool(intersections)
    if tool and intersections:
        raise sw_com.SwError("BAD_REQUEST：tool 与 intersections/createIntersection 只能二选一")
    if not tool and not intersections:
        raise sw_com.SwError("BAD_REQUEST：需要 tool（剪裁工具名）或 bodies（≥2 个相交曲面，自动生成交叉曲线）")
    if intersections and len(bodies) < 2:
        raise sw_com.SwError("BAD_REQUEST：自动交叉曲线需要 bodies 至少 2 个相交曲面体名")

    split_all = bool(sw_com.arg(args, "splitAll", True))
    split_type_raw = sw_com.arg(args, "splitType", "natural")
    split_type = str(split_type_raw or "natural").strip().lower()
    if split_type in ("natural", "自然", "0", "false"):
        linear = False
    elif split_type in ("linear", "line", "线性", "1", "true"):
        linear = True
    else:
        raise sw_com.SwError("BAD_REQUEST：splitType 只能是 natural（默认）或 linear")
    remove_picked = bool(sw_com.arg(args, "removePicked", True))
    sew = bool(sw_com.arg(args, "sew", False))

    # 选片点：Remove/Keep 模式由 PreTrimSurface 决定语义，点在目标片模型坐标（mm）上。
    # 兼容通用 points / piecePoints 与显式 removePoints / keepPoints。
    generic_raw = sw_com.arg(args, "points", None)
    if generic_raw is None:
        generic_raw = sw_com.arg(args, "piecePoints", None)
    if remove_picked:
        wrong_raw = sw_com.arg(args, "keepPoints", None)
        if wrong_raw:
            raise sw_com.SwError(
                "BAD_REQUEST：removePicked=true 时选片点用 points/removePoints，不要传 keepPoints")
        specific_raw = sw_com.arg(args, "removePoints", None)
        specific_label = "removePoints"
    else:
        wrong_raw = sw_com.arg(args, "removePoints", None)
        if wrong_raw:
            raise sw_com.SwError(
                "BAD_REQUEST：removePicked=false 时选片点用 points/keepPoints，不要传 removePoints")
        specific_raw = sw_com.arg(args, "keepPoints", None)
        specific_label = "keepPoints"
    piece_points = _parse_trim_piece_points(specific_raw, specific_label)
    generic_points = _parse_trim_piece_points(generic_raw, "points")
    if piece_points and generic_points and piece_points != generic_points:
        raise sw_com.SwError(
            "BAD_REQUEST：同时传了 %s 与 points/piecePoints 且内容不同，请只留一组" % specific_label)
    if not piece_points:
        piece_points = generic_points

    created_sketch = ""
    if intersections:
        created_sketch = _create_intersection_sketch(doc, bodies)
        tool = created_sketch

    def _cleanup_intersection():
        if created_sketch:
            try:
                sw_com.rollback(doc, [created_sketch])
            except Exception:  # noqa: BLE001
                pass
            sw_com._clear_selection(doc)

    used_kind = _select_trim_tool(doc, tool, kind_hint)
    if not used_kind:
        _cleanup_intersection()
        raise sw_com.SwError(
            "SELECT_FAILED：选不中剪裁工具 %s（试过 SKETCH/PLANE/REFERENCECURVES/CURVE/SURFACEBODY；"
            "可传 toolKind 指定 sketch/plane/curve/surface）" % tool)

    before_trim = _feature_names(doc)
    fm = doc.FeatureManager
    # API 参数顺序与语义见 docstring；BSplitSystemIn 与界面 Split all 相反。
    pre_ok = bool(fm.PreTrimSurface(False, not split_all, linear, remove_picked))
    if not pre_ok:
        sw_com._clear_selection(doc)
        _cleanup_intersection()
        raise sw_com.SwError("PRETRIM_FAILED：PreTrimSurface 返回 False（剪裁工具 %s）" % tool)

    picked_points = []
    if piece_points:
        try:
            picked_points = _select_trim_pieces(doc, piece_points)
        except Exception:
            sw_com._clear_selection(doc)
            _cleanup_intersection()
            raise
    try:
        feat = fm.PostTrimSurface(sew)
    except Exception as exc:  # noqa: BLE001
        sw_com._clear_selection(doc)
        _cleanup_intersection()
        raise sw_com.SwError("POSTTRIM_FAILED：PostTrimSurface 异常（%s）" % exc) from exc

    after_trim = _feature_names(doc)
    added = [n for n in after_trim if n not in before_trim]
    if feat is None:
        for n in reversed(added):
            f = sw_com.find_feature(doc, n)
            if f is not None and "Trim" in _feat_type(f):
                feat = f
                break
    if feat is None:
        _cleanup_intersection()
        raise sw_com.SwError(
            "FEATURE_FAILED：PostTrimSurface 没生成剪裁特征（工具 %s；新增特征 %r）。"
            "常见原因：剪裁工具没有切到任何曲面、或不闭合/歧义导致无法决定保留哪片；"
            "Remove/Keep selections 还需要用 points（或 removePoints/keepPoints）给出落在"
            "每片要选剪裁片上的模型坐标点（mm）；"
            "用相交曲面自动交叉曲线（省略 tool + 传 bodies）时最稳" % (tool, added))

    mode_note = "Remove selections" if remove_picked else "Keep selections"
    if picked_points:
        mode_note += "（点选 %d 片）" % len(picked_points)
    note = "曲面剪裁：工具 %s%s；Split all=%s，%s，%s" % (
        tool,
        "（自动交叉曲线）" if created_sketch else "",
        "开" if split_all else "关",
        "Natural" if not linear else "Linear",
        mode_note,
    )
    data = _report(doc, feat, note=note)
    data["trimTool"] = tool
    data["trimToolKind"] = used_kind
    if created_sketch:
        data["intersectionSketch"] = created_sketch
    data["piecePointsMm"] = [[round(float(v), 6) for v in p] for p in picked_points]
    data["piecePointCount"] = len(picked_points)
    data["options"] = {
        "splitAll": split_all,
        "splitType": "natural" if not linear else "linear",
        "removePicked": remove_picked,
        "sew": sew,
    }
    info = _read_trim_definition(feat)
    if info:
        data["trimDefinition"] = info
    try:
        data["surfaceBodyCount"] = len(doc.GetBodies2(1, True) or [])
    except Exception:  # noqa: BLE001
        pass
    return data
    # 2027-01-01 已进行优化 fp=ef358c63


OPS = {
    "surf_revolve": surf_revolve,
    "surf_sweep": surf_sweep,
    "surf_loft": surf_loft,
    "surf_fill": surf_fill,
    "surf_net_blend": surf_net_blend,
    "surf_stitch": surf_stitch,
    "surf_thicken": surf_thicken,
    "surf_planar": surf_planar,
    "surf_extrude": surf_extrude,
    "surf_trim": surf_trim,
}
