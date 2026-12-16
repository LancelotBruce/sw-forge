# -*- coding: utf-8 -*-
"""镜像：草图实体镜像 + 实体镜像。

────────────────────────────────────────────────────────────
本机 SW2024 SP0.1 实测事实（2026-12-12，全部为实机验证，不是文档抄的）
────────────────────────────────────────────────────────────
1. 草图镜像不在 ISketchManager 上。探测过 SketchManager 的全部成员，没有
   Mirror* / MirrorEntities。真正能用的是 IModelDoc2::SketchMirror()，**零参数**，
   完全靠当前选择集：先选中要镜像的草图实体，再选中一条中心线（构造线）。
   实测草图实体 2 → 3、3 → 4；选择顺序无所谓（线先选也成立）。
   传参数会直接报「无效的参数数目」。

2. 特征镜像（FeatureManager.InsertMirrorFeature2 的 BMirrorBody=False）**能用**，
   但对"镜像面"的要求比实体镜像严：
     · 传基准面特征（RefPlane，即使 SelectByID2 用 "PLANE" + mark=2 选中）→
       返回 True、树里建出「镜向N」，但 GeometryPattern=False、GetMirrorFaceCount=0，
       几何一条都不长，是空壳特征。这一条踩了六轮。
     · 传**实体上的真实平面 face**（SelectByID2("", "FACE", 面上一点, mark=2)）→
       立刻正确：实体 1 块、体积 24000 → 48000，镜像合进同一实体（这正是"镜像特征"
       应有的结果，实体数不变、体积翻倍）。
   => 方向由那张平面给，所以基准面不行、必须落到实体平面上。
   特征仍然用 SelectByID2(特征名, "BODYFEATURE", mark=1) 选。
   多个镜像面依次试会累加（每调一次加一块），生产用只调一次。

3. 实体镜像（BMirrorBody=True）能用，**前提是 BMerge=False**。
   BMerge=True 时"合并到已有实体"这一步在单实体零件上必然失败，方法返回 False。
   这就是最初六轮一直失败的原因，不是选择集问题。
   ScopeOptions：0 只镜像选中的那个实体（干净的单次结果）；
   1（SelectedBodiesWithAutoSelect）/2 会把文档里别的实体也卷进来，重复调用会翻倍。
   选中实体用 SelectByID2(实体名, "SOLIDBODY", ..., append=True, mark=256)，
   实体名就是那条基体特征名（IBody2.Name 实测等于「凸台-拉伸1」）。

4. 选择集必须带 mark 才能被镜像命令识别：
   镜像面 mark=2、特征 mark=1、实体 mark=256。mark 用 SelectByID2 的第 7 参传入，
   SelectData.Mark 也行（两者实测等价）。
"""

import sw_com
from sw_forge_runtime import _sw, _target_doc, log

MARK_PLANE = 2
MARK_FEATURE = 1
MARK_BODY = 256

# 中文模板下基准面叫「前视/上视/右视基准面」，英文名静默找不到
PLANE_ALIAS = {
    "front": ("前视", "front"),
    "top": ("上视", "top", "俯视"),
    "right": ("右视", "right"),
    "back": ("后视", "back"),
}


def _ref_planes(doc):
    return [(name, feat) for name, kind, feat in sw_com.tree_items(doc)
            if kind == "RefPlane"]


def _pick_plane(doc, about):
    """按别名 or 真名挑镜像面，返回 (name, feat)。"""
    key = str(about or "right").strip()
    planes = _ref_planes(doc)
    if not planes:
        raise sw_com.SwError("NO_PLANE：这个文档里一个基准面都没有")
    alias = PLANE_ALIAS.get(key.lower())
    if alias:
        for name, feat in planes:
            if any(a in name.lower() for a in alias):
                return name, feat
    for name, feat in planes:
        if name == key:
            return name, feat
    for name, feat in planes:
        if key in name:
            return name, feat
    raise sw_com.SwError(
        "NO_PLANE：找不到镜像面 %r，现有：%s" % (key, [n for n, _f in planes]))


def _resolve_about(doc, about):
    """镜像参考：基准面（别名/真名/子串）或实体平面（dict：face_point_mm:[x,y,z]）。

    返回 {"kind": "plane", "name":…, "feat":…} 或 {"kind": "face", "label":…, "point_mm":[…]}
    实体平面这一档给"不在基准面上"的镜像面用（界面上直接点一张平面）。
    """
    if isinstance(about, dict):
        pt = about.get("face_point_mm") or about.get("point_mm")
        if pt is not None and len(pt) == 3:
            p = [float(v) for v in pt]
            return {"kind": "face",
                    "label": "实体面@(%.2f, %.2f, %.2f)" % (p[0], p[1], p[2]),
                    "point_mm": p}
        raise sw_com.SwError(
            "BAD_REQUEST：about 传对象时给 face_point_mm:[x,y,z]（mm，落在实体平面上的点）")
    name, feat = _pick_plane(doc, about)
    return {"kind": "plane", "name": name, "feat": feat}


def _plane_distance_to_point_mm(feat, pt_mm):
    """基准面到点的距离（mm）。读不到面几何（ref_plane_axes 为 None）返回 None。"""
    ax = sw_com.ref_plane_axes(feat)
    if not ax:
        return None
    n = ax.get("n")
    o = ax.get("origin_mm")
    if not n or not o:
        return None
    return abs(n[0] * (pt_mm[0] - o[0]) + n[1] * (pt_mm[1] - o[1]) + n[2] * (pt_mm[2] - o[2]))


def _check_plane_through_centroid(doc, ref, args, center=None):
    """镜像面预检（2026-12-16 加）：镜像面要过质心——回转件就是过主轴。

    滚花螺母实测：种子沟在 +X 侧时只有 右视基准面(x=0) 镜像才落到对侧成为交叉沟；
    上视基准面(y=0) 离质心 9.x mm，镜像是把特征上下翻/重叠。
    读不到质心或面几何就跳过（不挡活）；确要绕偏置面镜像传 force:true 跳过。
    center：已读好的质心（mm），省一次 mass_properties（千面体读一次要 ~10 s）。
    """
    if bool(args.get("force", False)):
        return None
    if center is None:
        try:
            center = (sw_com.mass_properties(doc) or {}).get("center_mm")
        except Exception as exc:  # noqa: BLE001
            log("镜像面预检：读不到质心，跳过（%s）" % exc)
            return None
    if not center:
        return None
    tol_given = args.get("centroid_tol_mm")
    if tol_given in (None, ""):
        # 默认容差：0.05 mm 与外廓 1% 取大。单个偏心小切除会把质心带偏一点
        # （Ø20 试件挖一个 r1.5 偏心孔 → 质心偏 0.115 mm），不能按死 0.05 卡。
        tol = 0.05
        try:
            box = sw_com.part_box_mm(doc)
            if box:
                tol = max(tol, 0.01 * max(box["size_mm"]))
        except Exception:  # noqa: BLE001
            pass
    else:
        tol = float(tol_given)
    dist = _plane_distance_to_point_mm(ref["feat"], center)
    if dist is None or dist <= tol:
        return None
    candidates = []
    for nm, ft in _ref_planes(doc):
        dd = _plane_distance_to_point_mm(ft, center)
        if dd is not None and dd <= tol:
            candidates.append(nm)
    raise sw_com.SwError(
        "SUSPECT_PLANE：镜像面「%s」离质心 %.2f mm（质心 (%.2f, %.2f, %.2f)），"
        "这个面不过零件轴线/质心，镜像会把特征翻到另一侧或与本体重叠。"
        "过质心的基准面：%s。确要绕这张面镜像请加 force:true"
        % (ref["name"], dist, center[0], center[1], center[2],
           "、".join(candidates) or "（无）"))


def _bodies(doc):
    try:
        return list(sw_com._value(doc, "GetBodies2", 0, True) or [])
    except Exception as exc:  # noqa: BLE001
        log("GetBodies2 失败：%s" % exc)
        return []


def _body_name(body):
    for attr in ("Name",):
        try:
            return str(sw_com._value(body, attr) or "")
        except Exception:  # noqa: BLE001
            continue
    return ""


def _select_seg(seg, append):
    """草图实体选中。SketchSegment 的 Select4 不一定存在，逐级退。"""
    for meth, args in (("Select4", (bool(append), sw_com.empty_dispatch())),
                       ("Select2", (bool(append), 0)),
                       ("Select", (bool(append),))):
        try:
            return bool(getattr(seg, meth)(*args))
        except Exception:  # noqa: BLE001
            continue
    return False


def _is_construction(seg):
    try:
        return bool(sw_com._value(seg, "ConstructionGeometry"))
    except Exception:  # noqa: BLE001
        return False


def _seg_name(seg):
    """草图实体没有 GetName（实测抛 AttributeError），逐级退。取不到就空串。"""
    for attr in ("GetName", "Name", "GetID"):
        try:
            v = sw_com._value(seg, attr)
            if v:
                return str(v)
        except Exception:  # noqa: BLE001
            continue
    return ""


def _sketch_name(sk, args):
    for attr in ("GetName", "Name"):
        try:
            v = sw_com._value(sk, attr)
            if v:
                return str(v)
        except Exception:  # noqa: BLE001
            continue
    return str(args.get("sketch") or "活动草图")


def _segments(sk):
    try:
        return list(sw_com._value(sk, "GetSketchSegments") or [])
    except Exception as exc:  # noqa: BLE001
        log("GetSketchSegments 失败：%s" % exc)
        return []


def sketch_mirror(args):
    """草图实体镜像：选中要镜像的图元 + 一条中心线，调 SketchMirror。

    args:
      sketch: 草图名。不给就用当前正在编辑的草图；不在编辑态且没给名字直接报错
      about: 当镜像线的草图实体。可给序号（1 起）或 "1"/"Line3"；
             不给就取草图里第一条构造线（中心线）——这是最常见的用法
      entities: 要镜像的图元序号数组，不给就镜像全部非构造线
      edit: 镜像完是否留在草图编辑态，默认 True（方便接着画）

    注意：镜像产生的新实体是 SW 自己加的，本函数不返回它们的坐标；
    要核对数量就对比 entities 前后。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)

    sk = sw_com._value(doc.SketchManager, "ActiveSketch")
    entered = False
    if sk is None:
        name = str(args.get("sketch") or "").strip()
        if not name:
            raise sw_com.SwError(
                "NO_SKETCH：当前不在草图编辑状态，给 sketch 参数指定草图名")
        feat = None
        for n, _k, f in sw_com.tree_items(doc):
            if n == name:
                feat = f
                break
        if feat is None:
            raise sw_com.SwError("NO_SKETCH：找不到草图 %r" % name)
        try:
            feat.Select4(False, sw_com.empty_dispatch())
        except Exception:  # noqa: BLE001
            pass
        doc.EditSketch()
        sk = sw_com._value(doc.SketchManager, "ActiveSketch")
        if sk is None:
            raise sw_com.SwError("NO_SKETCH：进不了草图 %r 的编辑态" % name)
        entered = True

    segs = _segments(sk)
    if not segs:
        raise sw_com.SwError("NO_SKETCH：草图里没有图元")

    constructions = [s for s in segs if _is_construction(s)]
    if not constructions:
        raise sw_com.SwError(
            "NO_MIRROR_LINE：草图里没有构造线/中心线，镜像需要一条轴线")

    # 镜像线
    about = args.get("about")
    if about in (None, ""):
        line = constructions[0]
        line_tag = "第 %d 条构造线（默认）" % (segs.index(line) + 1)
    else:
        if isinstance(about, int) or (isinstance(about, str) and about.isdigit()):
            idx = int(about) - 1
            if idx < 0 or idx >= len(segs):
                raise sw_com.SwError("BAD_REQUEST：about 序号 %s 超出草图实体范围 1..%d"
                                     % (about, len(segs)))
            line = segs[idx]
            line_tag = "第 %s 条" % about
        else:
            picked = [s for s in segs if str(_seg_name(s)) == str(about)]
            if not picked:
                raise sw_com.SwError("NO_MIRROR_LINE：找不到名为 %r 的草图实体" % about)
            line = picked[0]
            line_tag = str(about)

    # 要镜像的图元
    wanted = args.get("entities")
    if wanted:
        targets = []
        for item in list(wanted):
            if isinstance(item, int) or (isinstance(item, str) and item.isdigit()):
                idx = int(item) - 1
                if 0 <= idx < len(segs):
                    targets.append(segs[idx])
            else:
                for s in segs:
                    if str(_seg_name(s)) == str(item):
                        targets.append(s)
                        break
        if not targets:
            raise sw_com.SwError("BAD_REQUEST：entities 一个都没匹配上草图实体")
    else:
        targets = [s for s in segs if not _is_construction(s)]

    if not targets:
        raise sw_com.SwError("NO_ENTITY：草图里只有构造线，没有可镜像的图元")

    doc.ClearSelection2(True)
    picked = sum(1 for s in targets if _select_seg(s, True))
    line_sel = _select_seg(line, True)
    if not line_sel:
        raise sw_com.SwError("SELECT_FAILED：镜像线没选中（%s）" % line_tag)
    if picked <= 0:
        raise sw_com.SwError("SELECT_FAILED：要镜像的图元一个都没选中")

    before = len(segs)
    doc.SketchMirror()  # 零参数，靠选择集
    after = len(_segments(sw_com._value(doc.SketchManager, "ActiveSketch")))

    if not bool(args.get("edit", True)):
        doc.SketchManager.InsertSketch(True)  # 退出草图
        entered = entered  # 只是显式记录，退出与否都算完

    return {
        "sketch": _sketch_name(sk, args),
        "mirrorAbout": line_tag,
        "mirroredEntities": picked,
        "segmentsBefore": before,
        "segmentsAfter": after,
        "added": after - before,
        "enteredSketch": entered,
        "stillEditing": bool(sw_com._value(doc.SketchManager, "ActiveSketch")),
    }


def feat_mirror(args):
    """实体镜像：绕基准面把实体镜像出一份（等价于「镜像特征」的几何结果）。

    args:
      about: 镜像面。front/top/right 或基准面真名（如 "基准面1"），默认 right
      body:  要镜像的实体。给名字（通常就是基体特征名，如「凸台-拉伸1」）或 1 起的序号；
             不给就取第一个实体
      scope: 0=只镜像选中的实体（默认，干净结果）；1/2 会把其它实体卷进来，一般别用

    为什么不用 BMirrorBody=False 的"特征镜像"：见文件头第 2 条，本机建出来是空壳。
    想要"镜像后合成一个实体"，镜像完再调 sw_forge_assembly 的合并，或直接用
    feature 包的抽取/缝合；这里不替调用方决定。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    ref = _resolve_about(doc, args.get("about"))
    plane_name = ref.get("name") or ref.get("label")

    bodies = _bodies(doc)
    if not bodies:
        raise sw_com.SwError("NO_BODY：文档里没有实体，没什么可镜像的")

    body_arg = args.get("body")
    if body_arg in (None, ""):
        target = bodies[0]
        body_name = _body_name(target)
    elif isinstance(body_arg, int) or (isinstance(body_arg, str) and str(body_arg).isdigit()):
        idx = int(body_arg) - 1
        if idx < 0 or idx >= len(bodies):
            raise sw_com.SwError("BAD_REQUEST：body 序号 %s 超出实体范围 1..%d"
                                 % (body_arg, len(bodies)))
        target = bodies[idx]
        body_name = _body_name(target)
    else:
        wanted = str(body_arg)
        target = None
        body_name = wanted
        for b in bodies:
            if _body_name(b) == wanted:
                target = b
                break
        if target is None:
            raise sw_com.SwError(
                "NO_BODY：找不到实体 %r，现有：%s" % (wanted, [_body_name(b) for b in bodies]))

    scope = int(args.get("scope", 0))
    before_bodies = len(bodies)

    doc.ClearSelection2(True)
    if ref["kind"] == "plane":
        _check_plane_through_centroid(doc, ref, args)
        picked_ref = sw_com.select_by_id2(doc, plane_name, "PLANE", False, MARK_PLANE)
    else:
        picked_ref = sw_com._select_face_at(doc, ref["point_mm"], append=False, mark=MARK_PLANE)
    if not picked_ref:
        raise sw_com.SwError("SELECT_FAILED：镜像面 %r 选不中" % plane_name)
    if not sw_com.select_by_id2(doc, body_name, "SOLIDBODY", True, MARK_BODY):
        raise sw_com.SwError("SELECT_FAILED：实体 %r 选不中（名字要用基体特征名）" % body_name)

    # BMerge 必须 False：单实体上合并必失败（文件头第 3 条）
    feat = doc.FeatureManager.InsertMirrorFeature2(True, False, False, False, scope)
    sw_com.rebuild(doc)

    after = _bodies(doc)
    added = len(after) - before_bodies
    if added <= 0:
        raise sw_com.SwError(
            "MIRROR_FAILED：镜像没产生新实体（BMerge 必须是 False；"
            "scope 用 0；镜像面与实体别共面重叠）")

    result = {
        "mirrored": added,
        "plane": plane_name,
        "source": body_name,
        "scope": scope,
        "bodiesBefore": before_bodies,
        "bodiesAfter": len(after),
        "bodies": [_body_name(b) for b in after],
    }
    try:
        result["feature"] = str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    try:
        props = sw_com.mass_properties(doc)
        result["volumeMm3"] = round(props.get("volume_mm3") or 0, 1)
    except Exception as exc:  # noqa: BLE001
        log("镜像后质量属性读取失败：%s" % exc)
    return result


def feat_mirror_feature(args):
    """镜像**特征**（教程里的「镜像特征」+「几何体阵列」）：把指定特征以基准面镜像一份、
    合并进同一个实体 —— 与 `feat_mirror`（镜像出独立实体）是两码事。

    args:
      about:        镜像面，front/top/right 或基准面真名，默认 right；
                    也可给实体平面：{"face_point_mm":[x,y,z]}（mm，落在平面上的点）
      feature:      要镜像的特征名（单个，如「切除-扫描1」）
      features:     同上，列表（多选时按 mark=1 依次累加）
      geom_pattern: 勾「几何体阵列」，默认 True（教程就勾了这个）
      merge:        合并实体，默认 True（特征镜像的常态）
      force:        True=跳过"镜像面不过质心"的预检（绕偏置面镜像时才用）
      centroid_tol_mm: 预检容差（mm），默认 max(0.05, 外廓尺寸×1%)

    为什么单独写：文件头第 2 条记过「传基准面 → 树里建出空壳」。2026-12-16 复测发现，
    那次失败是**把 BMirrorBody 传成了 True**（走成实体镜像了）。特征镜像这一档
    传 (False, geom, merge, False, 0) 是能出真几何的 —— 但 InsertMirrorFeature2 仍常回
    None，且失败也照样在树里建「镜向N」，所以**判成功必须是体积变了**，不是看返回值。

    ── 2026-12-16 优化（滚花螺母复盘）──────────────────────────────────
    ① 镜像面预检 `SUSPECT_PLANE`：基准面不过质心就拒绝（上视基准面离质心 9.x mm，
       镜像把沟翻到下面/重叠；右视基准面 x=0 过质心才是教程选的那张）。
    ② 失败不留空壳：体积没变 → 删掉这次建的「镜向N」并抛 `MIRROR_EMPTY`
       （外层 ok:false，不再出现"外层 ok、data.ok=false"的双口径）。
    ③ about 可传实体平面 {"face_point_mm":[...]}（界面点选平面那一档）。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    ref = _resolve_about(doc, args.get("about"))
    plane_name = ref.get("name") or ref.get("label")

    feats = args.get("features") or []
    if isinstance(feats, str):
        feats = [feats]
    if args.get("feature"):
        feats = [args["feature"]] + list(feats or [])
    feats = [str(f) for f in feats if str(f).strip()]
    if not feats:
        raise sw_com.SwError("BAD_REQUEST：要镜像哪个特征？给 feature 或 features")

    geom = bool(args.get("geom_pattern", True))
    merge = bool(args.get("merge", True))
    center0 = None
    try:
        mp0 = sw_com.mass_properties(doc) or {}
        v0 = mp0.get("volume_mm3")
        center0 = mp0.get("center_mm")
    except Exception:  # noqa: BLE001
        v0 = None
    mirrors_before = {n for n, _k, _f in sw_com.tree_items(doc)
                      if ("镜向" in str(n) or "Mirror" in str(n))}

    doc.ClearSelection2(True)
    if ref["kind"] == "plane":
        _check_plane_through_centroid(doc, ref, args, center0)
        picked_ref = sw_com.select_by_id2(doc, plane_name, "PLANE", False, MARK_PLANE)
    else:
        picked_ref = sw_com._select_face_at(doc, ref["point_mm"], append=False, mark=MARK_PLANE)
    if not picked_ref:
        raise sw_com.SwError("SELECT_FAILED：镜像面 %r 选不中" % plane_name)
    picked = []
    for name in feats:
        if sw_com.select_by_id2(doc, name, "BODYFEATURE", True, MARK_FEATURE):
            picked.append(name)
    if not picked:
        raise sw_com.SwError("SELECT_FAILED：特征 %r 一个都没选中" % feats)

    feat = doc.FeatureManager.InsertMirrorFeature2(False, geom, merge, False, 0)
    sw_com.rebuild(doc)

    try:
        v1 = (sw_com.mass_properties(doc) or {}).get("volume_mm3")
    except Exception:  # noqa: BLE001
        v1 = None
    tree = sw_com.tree_items(doc)
    mirrors = [n for n, _k, _f in tree if ("镜向" in str(n) or "Mirror" in str(n))]
    new_mirrors = [n for n in mirrors if n not in mirrors_before]
    delta = (v1 - v0) if (v0 is not None and v1 is not None) else None
    failed = (delta is None) or abs(delta) < 1e-6
    result = {
        "mode": "feature",
        "plane": plane_name,
        "features": picked,
        "geomPattern": geom,
        "merge": merge,
        "mirrorFeatures": mirrors,
        "newMirrors": new_mirrors,
        "volumeBeforeMm3": round(v0, 3) if v0 else None,
        "volumeAfterMm3": round(v1, 3) if v1 is not None else None,
        "volumeDeltaMm3": round(delta, 3) if delta is not None else None,
        "ok": not failed,
    }
    try:
        result["feature"] = str(sw_com._value(feat, "Name") or "") or (new_mirrors[-1] if new_mirrors else "")
    except Exception:  # noqa: BLE001
        result["feature"] = new_mirrors[-1] if new_mirrors else ""
    if failed:
        # 失败不留空壳：把这次建出的「镜向N」删掉
        rolled = []
        if new_mirrors:
            try:
                rolled = sw_com.rollback(doc, new_mirrors)
            except Exception as exc:  # noqa: BLE001
                log("镜像空壳清理失败：%s" % exc)
        if new_mirrors:
            hint = ("树里新建了 %s 但体积没变（ΔV=%s）：这次镜像是空壳，已回滚 %s。"
                    "常见原因：镜像面选错（过质心的另一张面，或特征与该面平行/就在面上）。"
                    % (new_mirrors, result["volumeDeltaMm3"], rolled or "无"))
        else:
            hint = ("树里没建出新的镜向特征、体积也没变（ΔV=%s）：SW 没接受这次镜像。"
                    "常见原因：镜像面选错、特征与镜像面平行/重合，或这个镜像已经存在（重复镜像）。"
                    % result["volumeDeltaMm3"])
        hint += "滚花螺母这种 60 份交叉沟的教程口径是 about:\"right\" + geom_pattern:true + merge:true"
        log("特征镜像没出几何：%s → %s" % (picked, hint))
        raise sw_com.SwError("MIRROR_EMPTY：" + hint)
    return result


def feat_mirror_dispatch(args):
    """一个入口两档：给了 feature/features → 特征镜像（合并进同一实体）；
    没给 → 老行为，镜像出独立实体。"""
    if args.get("feature") or args.get("features"):
        return feat_mirror_feature(args)
    return feat_mirror(args)


OPS = {
    "sketch_mirror": sketch_mirror,
    "feat_mirror": feat_mirror_dispatch,
}
