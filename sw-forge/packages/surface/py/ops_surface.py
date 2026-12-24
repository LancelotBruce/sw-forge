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
            import win32com.client as _wc
            doc = _wc.GetActiveObject("SldWorks.Application").ActiveDocument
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
    """扫描曲面。轮廓沿路径扫。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    path = str(_need(args, "path"))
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

    ok, _ = _select_first(ext, path, ["SKETCH"], 4, append=bool(profile), doc=doc)
    if not ok:
        raise sw_com.SwError("SELECT_FAILED：选不中路径草图 %s" % path)

    fm = doc.FeatureManager
    # (Propagate, TwistCtrlOption, KeepTangency, BAdvancedSmoothing,
    #  StartMatchingType, EndMatchingType, PathAlign, UseFeatScope, UseAutoSelect,
    #  TwistAngle, BMergeSmoothFaces, CircularProfile, CircularProfileDiameter, Direction)
    # 2026-12-16 实机：TwistCtrlOption 写死 0 时 twist 不生效（bbox 仍 120.8 而非 130.4）；
    # 有 twist 时切到 swTwistControlConstantTwistAlongPath = 8（同 feat_sweep_cut 的档位）。
    feat = fm.InsertSweepSurface3(
        True, (8 if twist else 0), True, True,
        0, 0, 0, False, False,
        math.radians(twist), False, circular, diameter, 0,
    )
    detail = "轮廓 %s mark1，路径 %s mark4" % (profile or "圆形", path)
    _fail_feature(feat, "扫描曲面", detail)
    return _report(doc, feat)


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
        import pythoncom
        from win32com.client import VARIANT
        empty = VARIANT(pythoncom.VT_EMPTY, None)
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


def surf_net_blend(args):
    """边界曲面（NetBlend，T18）。

    InsertNetBlend2 的曲线选择 mark 严格按 SOLIDWORKS 官方文档：
      * 草图曲线 / 面：方向1 8193/16385/24577，方向2 8194/16386/24578
      * 3D 草图选择组 SELOBJGROUP：方向1 12289/24577，方向2 16386/28674
    每个方向最多 3 条曲线；默认 CreateSolid=False（Type=2 曲面）。
    调用前先完成全部选择并设置曲线/方向数据，任一选择失败直接抛错，不进入 SW API。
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

    sw_com._clear_selection(doc)
    selected = {1: [], 2: []}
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
            try:
                info = semantic_select.select(
                    doc, sel, mark=mark, append=True,
                    default_kind="sketch_segment", allow_group_fallback=False,
                    allow_id_fallback=True, allow_seg_fallback=False)
            except sw_com.SwError as exc:
                raise sw_com.SwError(
                    "SELECT_FAILED：方向%d第%d条边界曲线 %s 没选上（mark=%s；%s）"
                    % (direction, index + 1, semantic_select.label_of(sel), mark, exc)) from exc
            selected[direction].append({
                "selector": sel,
                "info": info,
                "mark": mark,
                "tangentType": int(sel.get("tangentType", 0)),
                "draftAngle": float(sel.get("draftAngle", 0.0) or 0.0),
                "tangentLength": float(sel.get("tangentLength", 1.0) or 1.0),
                "tangentLengthApplyAll": bool(sel.get("tangentLengthApplyAll", True)),
            })

    n1 = len(selected[1])
    n2 = len(selected[2])
    fm = doc.FeatureManager
    for direction in (1, 2):
        for idx, item in enumerate(selected[direction]):
            sel = item["selector"]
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

    before_count = _feature_count(doc)
    before_name = _feat_name(_last_feature(doc))
    before_names = _feature_names(doc)
    # 参数顺序按官方 InsertNetBlend2：
    # (Type, NCurvesDir1, NCurvesDir2, HasCenterline, TessTolFactor, WantsSolid,
    #  MergeBody, FeatureScope, AutoSelect, Thin, Thickness1, Thickness2,
    #  ReverseThickness, ThinSolidType, UseSharedThickness, CapEnds, EndThickness,
    #  AutoFillet, FilletRadius, ForceNonRational, CreateSolid)
    fm.InsertNetBlend2(
        2, n1, n2, False, tess, False, merge, feature_scope, auto_select,
        False, -1.0, -1.0, False, -1, False, False, -1.0, False, -1.0,
        force_non_rational, create_solid)
    labels1 = [x["info"].get("label") or semantic_select.label_of(x["selector"])
               for x in selected[1]]
    labels2 = [x["info"].get("label") or semantic_select.label_of(x["selector"])
               for x in selected[2]]
    detail = "方向1 %s；方向2 %s；createSolid=%s" % (
        "、".join(labels1) or "（空）", "、".join(labels2) or "（空）", create_solid)
    feat = _new_feature_or_fail(doc, before_count, before_name, "边界曲面", detail,
                                before_names=before_names)
    return _report(doc, feat, note="边界曲面（NetBlend）：%s" % detail)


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
    note = "缝成实体" if form_solid else "仍为曲面"
    return _report(doc, feat, note=note)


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
      - 对称：Sd=False，D1=D2=d/2 → 两侧各 d/2（总深度 depth）；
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
}