# -*- coding: utf-8 -*-
"""镜像：实体镜像（feat_mirror）。草图镜像 sketch_mirror 已迁到 core/py/ops_sketch.py。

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

import time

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


def _top_features(doc, limit: int = 600):
    """只走**顶层**特征链（不递归子特征）：基准面、镜向、拉伸、草图都在顶层。

    为什么不用 sw_com.tree_items：那个要递归子特征链，在只有 5 个特征的试件上
    一次就要 1.8–2.6 s（2026-12-21 实测）；feat_mirror 一次要读三趟（挑基准面
    一趟、镜像前后各一趟），空镜像 13–20 s 里大半耗在这。顶层链只读
    FirstFeature→GetNextFeature，几十到百毫秒级。
    """
    out = []
    try:
        feat = sw_com._value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while feat is not None and guard < limit:
        guard += 1
        try:
            name = str(sw_com._value(feat, "Name") or "")
            kind = str(sw_com._value(feat, "GetTypeName2") or "")
        except Exception:  # noqa: BLE001
            break
        out.append((name, kind, feat))
        try:
            feat = sw_com._value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _ref_planes(doc):
    planes = [(name, feat) for name, kind, feat in _top_features(doc)
              if kind == "RefPlane"]
    if planes:
        return planes
    # 兜底：顶层一个都没读到就退回递归全树（慢但全）
    return [(name, feat) for name, kind, feat in sw_com.tree_items(doc)
            if kind == "RefPlane"]


def _last_feature(doc):
    """GetLastFeatureAdded 的 (名字, 类型, 特征对象)。读不到回 ("", "", None)。

    一次 COM 读 5–10 ms，用来替代"镜像前后各扫一趟树"来判建没建出特征。
    """
    try:
        ext = sw_com._value(doc, "Extension")
        feat = sw_com._value(ext, "GetLastFeatureAdded")
    except Exception:  # noqa: BLE001
        return "", "", None
    if feat is None:
        return "", "", None
    try:
        name = str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        name = ""
    try:
        kind = str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        kind = ""
    return name, kind, feat


def _delete_feature_fast(doc, name, feat=None):
    """删刚建的特征（Select2 → EditDelete），跳过扫树。

    跟 sw_com.rollback 的区别：那个用 find_feature（递归全树，实测 ~2 s/次，前后
    两次 ~4.3 s）。这里优先用调用方已拿到的特征对象（GetLastFeatureAdded 的返回，
    0 成本）；没给才走 _top_features 顶层链按名字找（一遍 ~0.9 s）。
    删没删掉用 GetFeatureCount 回读校验（旧实现靠回读特征名，同样慢）。
    返回 True=确认已删 / False=没删掉或找不到。
    """
    if not name:
        return False
    target = feat
    if target is None:
        for nm, _k, f in _top_features(doc):
            if nm == name:
                target = f
                break
    if target is None:
        return False
    try:
        before = int(sw_com._value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        before = None
    try:
        sw_com._clear_selection(doc)
        if not sw_com._select(target):
            return False
        sw_com._value(doc, "EditDelete")
        sw_com._clear_selection(doc)
    except Exception as exc:  # noqa: BLE001
        log("镜像空壳删除失败：%s" % exc)
        return False
    try:
        after = int(sw_com._value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        after = None
    if before is not None and after is not None:
        return after < before
    return all(nm != name for nm, _k, _f in _top_features(doc))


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

    ── 2026-12-21 优化（R3：空镜像快速回滚）──────────────────────────────
    ④ 不再扫树：顶层链遍历（FirstFeature→GetNextFeature，23 个顶层节点）在这台
       机一趟 0.9–1.0 s（tree_items 递归全树 1.8–2.6 s）。原来一次 feat_mirror
       要扫 3 趟树 + 回滚 sw_com.rollback 再 2 趟 → 空镜像白等 13–20 s。现在：
       · 挑基准面走 `_top_features` 顶层链（不递归子特征）；
       · 镜像前读 GetLastFeatureAdded 记下"最后一个特征"（5–20 ms），镜像后
         再读一次：名字变没变 = 建没建出镜向特征；
       · 体积差仍用 mass_properties 前后两次（空镜像判据不变）；
       · 空壳删除用 `_delete_feature_fast`：直接用 GetLastFeatureAdded 返回的
         特征对象 Select2→EditDelete，GetFeatureCount 前后回读校验，不再走
         sw_com.rollback（find_feature 要递归扫树）；
       · 失败路径不再为 mirrorFeatures 字段多扫一趟树（只在成功时才列）。
    实测（60×40×10 板+Ø8 孔试件，2026-12-21）：
       · 建了空壳→回滚：MIRROR_EMPTY 12367 ms → 1787 ms（内部判空 11 ms、
         回滚 104 ms，其余是顶层链挑基准面 ~0.35–0.7 s + 桥固定开销）；
       · 重复镜像（没建出特征）：6974–7402 ms → 729 ms。
    回包新增 `timing` 分项（resolveAboutMs/massMs/insertMs/lastMs/mass1Ms/
    verifyMs/topMs/rebuild…；失败时也写 stderr `MIRROR_EMPTY_TIMING`）。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    t_ref = time.perf_counter()
    ref = _resolve_about(doc, args.get("about"))
    resolve_ms = int((time.perf_counter() - t_ref) * 1000)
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

    # ── R3（2026-12-21）：空镜像快速回滚 ──────────────────────────────────
    # 流水里 4 次 MIRROR_EMPTY 每次要白等 13–20 s 才发现是空壳。拆开计时
    # （5 特征试件）发现贵的是**扫树**，不是镜像本身：
    #   sw_com.tree_items 一趟 1.8–2.6 s（递归子特征链）；一次 feat_mirror 原来
    #   扫三趟（挑基准面 _ref_planes 一趟、镜像前 mirrors_before 一趟、镜像后
    #   再一趟）；空壳回滚 sw_com.rollback 里的 find_feature 又递归扫两趟（~4.3 s）。
    #   而 InsertMirrorFeature2 ~0.1 s、rebuild ~0.15 s、mass_properties 1–20 ms。
    # 现在全换成便宜读数：
    #   · 挑基准面：_top_features 只走顶层链（基准面必在顶层，见该函数说明）
    #   · 镜像前后判"建没建出镜向特征"：GetLastFeatureAdded 名字变没变（一次 COM 读）
    #   · 空壳删除：_delete_feature_fast（顶层链找对象 + GetFeatureCount 回读）
    timing = {}
    timing["resolveAboutMs"] = resolve_ms
    t_all = time.perf_counter()
    last0 = _last_feature(doc)
    center0 = None
    t0 = time.perf_counter()
    try:
        mp0 = sw_com.mass_properties(doc) or {}
        v0 = mp0.get("volume_mm3")
        center0 = mp0.get("center_mm")
    except Exception:  # noqa: BLE001
        v0 = None
    timing["massMs"] = int((time.perf_counter() - t0) * 1000)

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

    t0 = time.perf_counter()
    feat = doc.FeatureManager.InsertMirrorFeature2(False, geom, merge, False, 0)
    sw_com.rebuild(doc)
    timing["insertMs"] = int((time.perf_counter() - t0) * 1000)

    t0 = time.perf_counter()
    last1 = _last_feature(doc)
    created = bool(last1[0]) and last1[0] != last0[0]
    new_mirrors = [last1[0]] if created else []
    t1 = time.perf_counter()
    try:
        v1 = (sw_com.mass_properties(doc) or {}).get("volume_mm3")
    except Exception:  # noqa: BLE001
        v1 = None
    delta = (v1 - v0) if (v0 is not None and v1 is not None) else None
    failed = (delta is None) or abs(delta) < 1e-6
    t2 = time.perf_counter()
    timing["lastMs"] = int((t1 - t0) * 1000)
    timing["mass1Ms"] = int((t2 - t1) * 1000)
    timing["verifyMs"] = int((t2 - t0) * 1000)
    # mirrorFeatures 字段只在成功回包里用；失败路径要马上回滚，不走这一趟顶层链
    mirrors = []
    if not failed:
        t2b = time.perf_counter()
        mirrors = [nm for nm, _k, _f in _top_features(doc)
                   if ("镜向" in str(nm) or "Mirror" in str(nm))]
        timing["topMs"] = int((time.perf_counter() - t2b) * 1000)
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
        # 失败不留空壳：立刻把这次建出的「镜向N」删掉。
        # 特征对象直接来自 GetLastFeatureAdded（new_feat），不再扫树找它。
        rolled = []
        t_rb = time.perf_counter()
        for name in new_mirrors:
            try:
                if _delete_feature_fast(doc, name, feat=last1[2]):
                    rolled.append(name)
            except Exception as exc:  # noqa: BLE001
                log("镜像空壳清理失败：%s" % exc)
        timing["rollbackMs"] = int((time.perf_counter() - t_rb) * 1000)
        timing["totalMs"] = int((time.perf_counter() - t_all) * 1000)
        log("MIRROR_EMPTY_TIMING %s created=%s rolled=%s" % (timing, new_mirrors, rolled))
        if new_mirrors:
            hint = ("树里新建了 %s 但体积没变（ΔV=%s）：这次镜像是空壳，已回滚 %s。"
                    "常见原因：镜像面选错（过质心的另一张面，或特征与该面平行/就在面上）。"
                    % (new_mirrors, result["volumeDeltaMm3"], rolled or "无（删除没生效）"))
        else:
            hint = ("树里没建出新的镜向特征、体积也没变（ΔV=%s）：SW 没接受这次镜像。"
                    "常见原因：镜像面选错、特征与镜像面平行/重合，或这个镜像已经存在（重复镜像）。"
                    % result["volumeDeltaMm3"])
        hint += ("滚花螺母这种 60 份交叉沟的教程口径是 about:\"right\" + geom_pattern:true + merge:true"
                 "（判空+回滚 %d ms）" % timing["totalMs"])
        log("特征镜像没出几何：%s → %s" % (picked, hint))
        raise sw_com.SwError("MIRROR_EMPTY：" + hint)
    timing["totalMs"] = int((time.perf_counter() - t_all) * 1000)
    result["timing"] = timing
    return result


def feat_mirror_dispatch(args):
    """一个入口两档：给了 feature/features → 特征镜像（合并进同一实体）；
    没给 → 老行为，镜像出独立实体。"""
    if args.get("feature") or args.get("features"):
        return feat_mirror_feature(args)
    return feat_mirror(args)


OPS = {
    "feat_mirror": feat_mirror_dispatch,
}
