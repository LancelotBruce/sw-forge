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


def surf_loft(args):
    """放样曲面（真正的曲面特征 InsertLoftRefSurface2，不是实体凸台放样）。

    2026-12-24 实机（SOLIDWORKS 2024）：两张圆草图各 SELECT mark=1 后调
    `InsertLoftRefSurface2(False, True, True, 1.0, 0, 0)` 生成「曲面-放样1」/
    BlendRefSurface；方法返回 None，必须用 GetLastFeatureAdded 回读。
    旧实现误用 InsertProtrusionBlend2（实体凸台/合并），会生成实体而不是曲面。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    profiles = [str(p) for p in (args.get("profiles") or [])]
    if len(profiles) < 2:
        raise sw_com.SwError("BAD_REQUEST：profiles 至少要两个草图")
    closed = bool(args.get("closed", False))
    keep_tangency = bool(args.get("keepTangency", True))
    force_non_rational = bool(args.get("forceNonRational", True))
    tess = float(args.get("tessToleranceFactor", 1.0) or 1.0)

    ext = doc.Extension
    sw_com._clear_selection(doc)

    # 真机配方：放样轮廓全部 mark=1（不是 1,2,3…）。
    for index, name in enumerate(profiles):
        ok, _ = _select_first(ext, name, ["SKETCH"], 1, append=index > 0, doc=doc)
        if not ok:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中第 %d 张轮廓 %s。放样要求每张轮廓都是独立草图"
                % (index + 1, name)
            )

    guides = [str(g) for g in (args.get("guides") or []) if str(g).strip()]
    for name in guides:
        ok, _ = _select_first(ext, name, ["SKETCH", "EDGE"], 4, append=True, doc=doc)
        if not ok:
            log("引导线 %s 没选上，继续" % name)

    before_count = _feature_count(doc)
    before_name = _feat_name(_last_feature(doc))
    before_names = _feature_names(doc)
    # (Closed, KeepTangency, ForceNonRational, TessToleranceFactor, StartMatchingType, EndMatchingType)
    # 注意是 IModelDoc2.InsertLoftRefSurface2（doc 上），不是 FeatureManager 上；
    # 写 fm.InsertLoftRefSurface2 会报 AttributeError: <unknown>.InsertLoftRefSurface2。
    doc.InsertLoftRefSurface2(closed, keep_tangency, force_non_rational, tess, 0, 0)
    detail = "轮廓 %s（全部 mark1）" % "、".join(profiles)
    feat = _new_feature_or_fail(doc, before_count, before_name, "放样曲面", detail,
                                before_names=before_names)
    return _report(doc, feat)


def surf_fill(args):
    """填充曲面。闭合边界补面。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    names = [str(n) for n in (args.get("boundaries") or []) if str(n).strip()]
    resolution = int(args.get("resolution") or 32)

    ext = doc.Extension
    if names:
        sw_com._clear_selection(doc)
        for index, name in enumerate(names):
            ok, _ = _select_first(ext, name, ["EDGE", "SKETCH", "REFERENCE"], 1, append=index > 0, doc=doc)
            if not ok:
                log("边界 %s 没选上，继续" % name)

    try:
        import pythoncom
        from win32com.client import VARIANT
        empty = VARIANT(pythoncom.VT_EMPTY, None)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：缺 pywin32（%s）" % exc)

    fm = doc.FeatureManager
    # (Resolutions, Options, VPatchBoundaries, VCurvatureControlType, VFaces, VConstraintCurves)
    feat = fm.InsertFillSurface2(resolution, 0, empty, empty, empty, empty)
    detail = "边界 %s" % ("、".join(names) if names else "沿用当前选择集")
    _fail_feature(feat, "填充曲面", detail)
    return _report(doc, feat)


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
    "surf_stitch": surf_stitch,
    "surf_thicken": surf_thicken,
    "surf_planar": surf_planar,
    "surf_extrude": surf_extrude,
}