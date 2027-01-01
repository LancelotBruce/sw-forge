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

import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.append(_HERE)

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


_MIRROR_TYPE_NAMES = ("MirrorPattern", "MirrorSolidBody", "MirrorPartFeature")


def mirror_of_mirror_report(items):
    """二次镜像预检的纯规则部分（零 COM，离线可测）。

    items: ``[{"name": 特征名, "typeName": GetTypeName2 读到的类型}]``。
    SW2025 实测镜像特征的 ``GetTypeName2`` 是 ``MirrorPattern``（TOOLS.md 记过），
    名字也常以「镜向」开头；两个线索任一命中即认为"目标是镜像特征"。
    返回 ``{checked, mirrorTargets, isMirrorOfMirror}``。
    """
    checked = 0
    hits = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        checked += 1
        name = str(item.get("name") or "")
        type_name = str(item.get("typeName") or "")
        matched = (type_name in _MIRROR_TYPE_NAMES
                   or "Mirror" in type_name
                   or "镜向" in name
                   or name.startswith("Mirror"))
        if matched:
            hits.append({"name": name, "typeName": type_name})
    return {"checked": checked, "mirrorTargets": hits,
            "isMirrorOfMirror": bool(hits)}


def _mirror_target_items(doc, feats):
    """读每个目标特征的类型名（读不到给空串，按名字兜底判断）。"""
    items = []
    for name in feats:
        type_name = ""
        try:
            type_name = str(sw_com._value(doc.FeatureByName(name), "GetTypeName2") or "")
        except Exception:  # noqa: BLE001
            type_name = ""
        items.append({"name": str(name), "typeName": type_name})
    return items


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


_BODY_KINDS = {
    0: {"label": "solid", "select": "SOLIDBODY", "cn": "实体"},
    1: {"label": "surface", "select": "SURFACEBODY", "cn": "曲面体"},
}


def _bodies(doc, body_type=0):
    """body_type：0=实体、1=曲面体（GetBodies2 的 swBodyType_e）。"""
    try:
        return list(sw_com._value(doc, "GetBodies2", int(body_type), True) or [])
    except Exception as exc:  # noqa: BLE001
        log("GetBodies2(%s) 失败：%s" % (body_type, exc))
        return []


def _body_name(body):
    for attr in ("Name",):
        try:
            return str(sw_com._value(body, attr) or "")
        except Exception:  # noqa: BLE001
            continue
    return ""


def _body_area_mm2(body):
    """一个体所有面的面积和（mm²）；读不到回 None。曲面体镜像前后回读用。"""
    try:
        faces = list(sw_com._value(body, "GetFaces") or [])
    except Exception:  # noqa: BLE001
        return None
    total = 0.0
    ok = False
    for face in faces:
        try:
            a = sw_com._value(face, "GetArea")
        except Exception:  # noqa: BLE001
            continue
        if isinstance(a, (int, float)):
            total += float(a) * 1e6
            ok = True
    return total if ok else None


def _resolve_mirror_target(doc, body_arg, bt_arg):
    """挑要镜像的体（实体 or 曲面体），返回 {body, name, body_type, pool}。

    bt_arg: "solid" / "surface" / "auto"（默认 auto）。auto 口径：body 给了名字
    且只在曲面体里命中 → 曲面体；否则有实体走实体，没实体只有曲面体走曲面体。
    旧调用只传 body 不带 body_type 时行为与以前一致（实体优先）。
    """
    key = str(bt_arg or "auto").strip().lower()
    alias = {"": None, "auto": None, "solid": 0, "solids": 0, "实体": 0,
             "surface": 1, "surfaces": 1, "曲面": 1, "曲面体": 1}
    if key not in alias:
        raise sw_com.SwError(
            "BAD_REQUEST：body_type 只支持 solid / surface / auto，收到 %r" % bt_arg)
    want = alias[key]
    solids = _bodies(doc, 0)
    surfaces = _bodies(doc, 1) if want in (None, 1) else []
    named = body_arg not in (None, "") and not (
        isinstance(body_arg, int) or (isinstance(body_arg, str) and str(body_arg).isdigit()))
    if want == 0:
        if not solids:
            raise sw_com.SwError("NO_BODY：文档里没有实体，没什么可镜像的")
        pool, bt = solids, 0
    elif want == 1:
        if not surfaces:
            raise sw_com.SwError("NO_BODY：文档里没有曲面体，没什么可镜像的")
        pool, bt = surfaces, 1
    elif named and any(_body_name(b) == str(body_arg) for b in surfaces) \
            and not any(_body_name(b) == str(body_arg) for b in solids):
        pool, bt = surfaces, 1
    elif solids:
        pool, bt = solids, 0
    elif surfaces:
        pool, bt = surfaces, 1
    else:
        raise sw_com.SwError("NO_BODY：文档里既没有实体也没有曲面体，没什么可镜像的")

    if body_arg in (None, ""):
        target = pool[0]
        name = _body_name(target)
    elif isinstance(body_arg, int) or (isinstance(body_arg, str) and str(body_arg).isdigit()):
        idx = int(body_arg) - 1
        if idx < 0 or idx >= len(pool):
            raise sw_com.SwError("BAD_REQUEST：body 序号 %s 超出%s范围 1..%d"
                                 % (body_arg, _BODY_KINDS[bt]["cn"], len(pool)))
        target = pool[idx]
        name = _body_name(target)
    else:
        wanted = str(body_arg)
        target = None
        for b in pool:
            if _body_name(b) == wanted:
                target = b
                break
        if target is None:
            other = _BODY_KINDS[1 - bt]
            others = _bodies(doc, 1 - bt)
            hint = ""
            if others:
                hint = "；%s里有：%s（要镜像它请传 body_type:\"%s\"）" % (
                    other["cn"], [_body_name(b) for b in others], other["label"])
            raise sw_com.SwError("NO_BODY：在%s里找不到 %r，现有：%s%s"
                                 % (_BODY_KINDS[bt]["cn"], wanted,
                                    [_body_name(b) for b in pool], hint))
        name = wanted
    return {"body": target, "name": name, "body_type": bt, "pool": pool}


def _select_mirror_body(doc, target):
    """选中要镜像的体（append=True, mark=256）。先按名字 SelectByID2（实体走
    SOLIDBODY / 曲面体走 SURFACEBODY），名字选不中退回 IBody2.Select(append, mark)。"""
    bt = target["body_type"]
    name = target["name"]
    if name:
        try:
            if sw_com.select_by_id2(doc, name, _BODY_KINDS[bt]["select"], True, MARK_BODY):
                return True
        except Exception:  # noqa: BLE001
            pass
    try:
        return bool(target["body"].Select(True, MARK_BODY))
    except Exception as exc:  # noqa: BLE001
        log("IBody2.Select 选%s失败：%s" % (_BODY_KINDS[bt]["cn"], exc))
        return False


def feat_mirror(args):
    """镜像体：绕镜像面把实体或曲面体镜像出一份（等价于「镜像实体」的几何结果）。

    args:
      about:      镜像面。front/top/right 或基准面真名（如 "基准面1"），默认 right
      body:       要镜像的体。给名字（实体通常就是基体特征名，如「凸台-拉伸1」；
                  曲面体用曲面特征名）或 1 起的序号；不给就取第一个
      bodies:     多个体一次镜像（同一类型；列表或逗号分隔串）。给了它就忽略 body
      body_type:  要镜像的体类型："solid" / "surface" / "auto"，默认 auto（body
                  名字只在曲面体里命中、或文档只有曲面体时走曲面体，其余走实体）
      scope:      0=只镜像选中的体（默认，干净结果）；1/2 会把其它体卷进来，一般别用
      knit:       曲面体镜像时 InsertMirrorFeature2 的 BKnit 参数，默认 false

    为什么不用 BMirrorBody=False 的"特征镜像"：见文件头第 2 条，本机建出来是空壳。
    想要"镜像后合成一个实体"，镜像完再调 sw_forge_assembly 的合并，或直接用
    feature 包的抽取/缝合；这里不替调用方决定。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    ref = _resolve_about(doc, args.get("about"))
    plane_name = ref.get("name") or ref.get("label")

    bt_arg = args.get("body_type", args.get("bodyType"))
    # 2026-12-25：支持 bodies 一次镜像多个体（源件「镜向1」就是一个特征同时镜像了
    # 放样曲面 + D 形盖面两个曲面体；之前只接受单 body，只能拆成两次调用）。
    bodies_arg = args.get("bodies")
    multi = None
    if isinstance(bodies_arg, (list, tuple)):
        multi = [str(b) for b in bodies_arg if str(b).strip()]
    elif isinstance(bodies_arg, str) and bodies_arg.strip():
        multi = [seg.strip() for seg in bodies_arg.split(",") if seg.strip()]
    if multi:
        first = _resolve_mirror_target(doc, multi[0], bt_arg)
        bt = first["body_type"]
        pool = first["pool"]
        targets = [first]
        for nm in multi[1:]:
            targets.append(_resolve_mirror_target(doc, nm, "surface" if bt == 1 else "solid"))
    else:
        targets = [_resolve_mirror_target(doc, args.get("body"), bt_arg)]
        bt = targets[0]["body_type"]
        pool = targets[0]["pool"]
    body_names = [t["name"] for t in targets]
    body_name = "、".join(body_names)
    kind_cn = _BODY_KINDS[bt]["cn"]

    scope = int(args.get("scope", 0))
    knit = bool(args.get("knit", False))
    before_bodies = len(pool)
    before_area = None
    if bt == 1:
        before_area = sum((_body_area_mm2(b) or 0.0) for b in pool)

    doc.ClearSelection2(True)
    if ref["kind"] == "plane":
        _check_plane_through_centroid(doc, ref, args)
        picked_ref = sw_com.select_by_id2(doc, plane_name, "PLANE", False, MARK_PLANE)
    else:
        picked_ref, _ref_view = sw_com.select_face_with_view_retry(
            doc, ref["point_mm"], append=False, mark=MARK_PLANE)
    if not picked_ref:
        raise sw_com.SwError("SELECT_FAILED：镜像面 %r 选不中" % plane_name)
    for target in targets:
        if not _select_mirror_body(doc, target):
            raise sw_com.SwError(
                "SELECT_FAILED：%s %r 选不中（实体名用基体特征名，曲面体用曲面特征名）"
                % (kind_cn, target["name"]))

    # BMerge 必须 False：单实体上合并必失败（文件头第 3 条）；曲面体同理，BKnit 默认不勾
    feat = doc.FeatureManager.InsertMirrorFeature2(True, False, False, knit, scope)
    sw_com.rebuild(doc)

    after = _bodies(doc, bt)
    added = len(after) - before_bodies
    if added <= 0:
        raise sw_com.SwError(
            "MIRROR_FAILED：镜像没产生新%s（期望 +%d，实际 +%d；BMerge 必须是 False；"
            "scope 用 0；镜像面与被镜像体重叠；bodies 多体时每个体都必须选中）"
            % (kind_cn, len(targets), added))

    result = {
        "bodyType": _BODY_KINDS[bt]["label"],
        "mirrored": added,
        "plane": plane_name,
        "source": body_name,
        "sources": body_names,
        "scope": scope,
        "bodiesBefore": before_bodies,
        "bodiesAfter": len(after),
        "bodies": [_body_name(b) for b in after],
    }
    if bt == 1:
        after_area = sum((_body_area_mm2(b) or 0.0) for b in after)
        result["knit"] = knit
        result["surfaceAreaBeforeMm2"] = round(before_area, 1)
        result["surfaceAreaAfterMm2"] = round(after_area, 1)
    try:
        result["feature"] = str(sw_com._value(feat, "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    if bt == 0:
        try:
            props = sw_com.mass_properties(doc)
            result["volumeMm3"] = round(props.get("volume_mm3") or 0, 1)
        except Exception as exc:  # noqa: BLE001
            log("镜像后质量属性读取失败：%s" % exc)
    return result
    # 2027-01-01 已进行优化 fp=4695d84d


def feat_mirror_feature(args):
    """镜像**特征**（教程里的「镜像特征」+「几何体阵列」）：把指定特征以基准面镜像一份、
    合并进同一个实体 —— 与 `feat_mirror`（镜像出独立实体）是两码事。

    args:
      about:        镜像面，front/top/right 或基准面真名，默认 right；
                    也可给实体平面：{"face_point_mm":[x,y,z]}（mm，落在平面上的点）
      feature:      要镜像的特征名（单个，如「切除-扫描1」）
      features:     同上，列表（多选时按 mark=1 依次累加）
      geom_pattern: 勾「几何体阵列」。省略时自动：含圆顶/放样/边界/扫描类特征 → False
                    （几何体阵列会把镜像的圆顶/放样重解走样），其余 → True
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

    # T30 第三批切片（2026-12-28）：二次镜像预检。
    # 目标是「镜向N」特征本身时，SW 多半静默不建或把已有镜像副本再镜像一遍
    # （4 份重叠），要白等一次 InsertMirrorFeature2 再走空壳回滚。写前挡掉；
    # force:true 放行（与 SUSPECT_PLANE 同一开关，老调用不受影响）。
    mirror_targets = mirror_of_mirror_report(_mirror_target_items(doc, feats))
    if mirror_targets["isMirrorOfMirror"] and not bool(args.get("force", False)):
        err = sw_com.SwError(
            "MIRROR_OF_MIRROR：要镜像的特征里已经包含镜像特征 %s。对「镜向N」再镜像"
            "会得到空壳或把同一特征镜像成 4 份重叠。请镜像原创特征（切除-拉伸/凸台等），"
            "或改用另一张过质心的面做第二次镜像；确要照做请加 force:true"
            % "、".join("%s(%s)" % (h["name"], h["typeName"] or "类型未知")
                        for h in mirror_targets["mirrorTargets"]))
        err.data = {
            "precheck": "MIRROR_OF_MIRROR",
            "mirrorTargets": mirror_targets["mirrorTargets"],
            "targetPrecheck": mirror_targets,
        }
        raise err

    geom_arg = args.get("geom_pattern")
    geom_auto = False
    if geom_arg is None:
        # 2026-12-25（零件15 镜向2 实测）：放样/圆顶这类曲面特征，勾「几何体阵列」镜像后
        # 形状会走样（镜像圆顶 5580.13、y 只到 213.29），不勾才与源件逐位一致（5270.73、
        # y 到 225.64）。未显式给 geom_pattern 时：含 Dome/Blend/Boundary/Sweep 自动 False。
        kinds = []
        for nm in feats:
            try:
                kinds.append(str(sw_com._value(doc.FeatureByName(nm), "GetTypeName2") or ""))
            except Exception:  # noqa: BLE001
                kinds.append("")
        sensitive = any(("Dome" in k or "Blend" in k or "Boundary" in k or "Sweep" in k
                         or any(w in nm for w in ("圆顶", "放样", "边界", "扫描")))
                        for k, nm in zip(kinds, feats))
        geom = not sensitive
        geom_auto = True
    else:
        geom = bool(geom_arg)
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
        picked_ref, _ref_view = sw_com.select_face_with_view_retry(
            doc, ref["point_mm"], append=False, mark=MARK_PLANE)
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
        "geomPatternAuto": geom_auto,
        "targetPrecheck": mirror_targets,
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
    # 2027-01-01 已进行优化 fp=51152a0d


def feat_mirror_dispatch(args):
    """一个入口两档：给了 feature/features → 特征镜像（合并进同一实体）；
    没给 → 老行为，镜像出独立实体。"""
    if args.get("feature") or args.get("features"):
        return feat_mirror_feature(args)
    return feat_mirror(args)


OPS = {
    "feat_mirror": feat_mirror_dispatch,
}
