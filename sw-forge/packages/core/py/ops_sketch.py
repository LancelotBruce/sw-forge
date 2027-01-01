# -*- coding: utf-8 -*-
"""草图补缺：转换实体引用（sketch_convert）+ 等距实体（sketch_offset）。

────────────────────────────────────────────────────────────
本机 SW2024 SP0.1 实测事实（2026-12-20，探针 work\\tmp\\sketch_probe\\probe_convert*.py / probe_offset*.py）
────────────────────────────────────────────────────────────
1. `ISketchManager.ConvertEntities()` **空转**：返回 None、选择集不变、草图 0 段（选面/选边都试过，
   api-index 里它挂在 ISketchManager 上但无参无效果）。真正干活的是
   `SketchUseEdge2(Chain)` / `SketchUseEdge3(Chain, InnerLoops)`。
   **返回值只说明调用没报错**：什么都没选中时 SketchUseEdge2/3 也返回 True、段数 0 → 判成功必须看
   草图段数增量，不是看返回值。

2. `SketchUseEdge3(False, False)`：
     · 面（Extension.SelectByID2("", "FACE", x,y,z) 点选）→ 只转该面的**外边界**（带 Ø12 孔的前视面
       出 4 段 line：30/60/30/60，矩形外环）；
     · 边（Extension.SelectByRay 射线点选，type=1）→ 逐条转成 line（[30,0,5] → 30 mm 竖边）；
     · 面 + 边混选也行（5 段 line = 1 条边 + 面外环 4 段）。
   `SketchUseEdge3(False, True)`：面 → **只转内环**（同一张前视面只出 1 段 ARC，长 37.7 = 2π·6），
   与 API 文档说的"外环+内环一起"不符，别信文档。
   外环 + 内环都要 = 先 (False, False)，**重新选面**再 (False, True)（转换成功后 SW 自己清空选择集）。

3. 进/出草图：
     · 已有草图（包括被「凸台-拉伸」消耗的草图1/草图2）→ 选草图特征（Select4）+ `doc.EditSketch()`；
       实测 ActiveSketch.GetName 回「草图2」，退出后草图段数/长度不变。
     · 新建：先选基准面（select_plane）或实体面（Face.Select4）再 `InsertSketch(True)`；
       **非草图态且没有有效选择时调 InsertSketch(True) 会误建「基准面1」**（probe4 踩过）→ 调用前必须
       确认平面/面已选中，本模块只在 select 成功后才调。
     · 退出：`InsertSketch(True)`；空草图退出会被 SW 自动丢弃（GetLastFeatureAdded 仍是上一个特征）。

4. 草图编辑态里点选面的坑：`_select_face_at`（SelectByID2 FACE）对**与草图面平行/正对**的面成功；
   垂直于草图面的顶面（三点 [25,15,0]/[10,15,3]/[0,15,-3]）全返回 False。所以投影非平行面请改给 edges 逐边选。

5. 等距实体：`ISketchManager.SketchOffset2(Offset, BothDirections, Chain, CapEnds, MakeConstruction,
   AddDimensions)`，单位米；**先选中源草图段**（Segment.Select4(True, dispatch)，选中类型 10）。
   空选时返回 False 且不建段。实测（前视面上 40×20 矩形，中心在原点）：
     · +2 mm → 外扩成 44×24（4 段新 line）；−2 mm → 内缩 36×16。闭合环正数=外扩；方向反了用负距离/flip。
     · both=True（1.5 mm）→ 内外各一圈：43×23 与 37×17（+8 段）。
     · Chain=True 只选 1 条边 → 自动带整条连通环（+4 段）；Chain=False 只偏那一条（+1 段，40 mm）。
     · CapEnds 只对开放链生效：0 不封口（端点延长相接）；1 → 每端一段 ARC 圆弧帽（弧长 = π·d/2：
       d=2 → 3.14，d=3 → 4.71）；2 → 每端一段 LINE 直线帽（长 = d：d=2 → 2.0）。
     · MakeConstruction=1：**源图元变构造线**（原 4 段 ctor=true），等距产物是普通线（ctor=false）——
       不是"把产物变构造"。
     · 被转换出来的引用边可直接当源：选 ARC（r6 的 Ø12 圆，长 37.7）+1 → 长 43.98（r7）；−1 缩回 37.7。
     · 多个闭合环同时选（矩形 40×20 + 转换来的 60×30 矩形）各自等距（40×20→44×24，60×30→64×34）。
     · 新段插在 GetSketchSegments 列表**前面**（不是末尾）→ 不要按序号认新旧，只认段数/总长增量。

状态：0.2.3，3 个 op（sketch_convert / sketch_offset / sketch_mirror），2026-12-20 实机验收。
归属：2026-12-20 从 feature 包迁回 core（对应 JS 工具 sw_forge_sketch_* 在 core，只装 core 才不会缺 op）。
"""

import time

import sw_com
from sw_forge_runtime import _sw, _target_doc, log

MM = 0.001  # 米→毫米


# ------------------------------------------------------------ 通用小工具

def _pt(v, name):
    try:
        vals = [float(x) for x in v]
    except Exception:
        raise sw_com.SwError("BAD_REQUEST：%s 每个点要 [x,y,z]（mm）" % name)
    if len(vals) != 3:
        raise sw_com.SwError("BAD_REQUEST：%s 每个点要 [x,y,z]（mm）" % name)
    return vals


def _points(raw, name):
    """[[x,y,z], ...] 或单个 [x,y,z] → 点列表（mm）。"""
    if raw in (None, ""):
        return []
    if not isinstance(raw, (list, tuple)):
        raise sw_com.SwError("BAD_REQUEST：%s 要给 [x,y,z] 点列表（mm）" % name)
    if len(raw) == 3 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in raw):
        return [_pt(raw, name)]
    out = []
    for item in raw:
        out.append(_pt(item, name))
    return out


def _select_seg(seg, append):
    """草图段选中（与 ops_mirror._select_seg 同款逐级退：Select4 → Select2 → Select）。"""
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


def _segments(sk):
    try:
        return list(sw_com._value(sk, "GetSketchSegments") or [])
    except Exception as exc:  # noqa: BLE001
        log("GetSketchSegments 失败：%s" % exc)
        return []


def _total_length_mm(segs):
    total = 0.0
    for s in segs:
        try:
            total += float(sw_com._value(s, "GetLength")) * 1000.0
        except Exception:  # noqa: BLE001
            pass
    return round(total, 3)


def _active_sketch(sm):
    try:
        return sw_com._value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        return None


def _sketch_name(sk, fallback=""):
    for attr in ("GetName", "Name"):
        try:
            v = sw_com._value(sk, attr)
            if v:
                return str(v)
        except Exception:  # noqa: BLE001
            continue
    return str(fallback or "")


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


def _last_feature_name(doc):
    try:
        f = sw_com._value(doc.Extension, "GetLastFeatureAdded")
        if f is not None:
            return str(sw_com._value(f, "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    return ""


def _leave_if_editing(sm):
    """只在草图编辑态才退出（InsertSketch 是开关，非编辑态乱调会误建草图/基准面）。"""
    if _active_sketch(sm) is None:
        return
    try:
        sm.InsertSketch(True)
    except Exception as exc:  # noqa: BLE001
        log("退出草图失败：%s" % exc)


def _discard_new(doc, last_before):
    """新建草图为空/失败：退出后树里真多出特征就删掉（空草图 SW 退出时已自动丢弃）。"""
    name = _last_feature_name(doc)
    if name and name != last_before:
        try:
            sw_com.rollback(doc, [name])
        except Exception as exc:  # noqa: BLE001
            log("清理新建草图失败：%s" % exc)


def _enter_existing(doc, sm, name):
    """进入已有草图的编辑态（含被特征消耗的草图，走 Select4 + EditSketch）。"""
    feat = None
    kind_found = ""
    for n, kind, f in sw_com.tree_items(doc):
        if n == name:
            feat = f
            kind_found = kind
            break
    if feat is None:
        raise sw_com.SwError("NO_SKETCH：找不到草图 %r" % name)
    if kind_found not in ("ProfileFeature", "3DProfileFeature"):
        raise sw_com.SwError("NO_SKETCH：%r 不是草图（类型 %s）" % (name, kind_found))
    doc.ClearSelection2(True)
    try:
        feat.Select4(False, sw_com.empty_dispatch())
    except Exception:  # noqa: BLE001
        pass
    try:
        doc.EditSketch()
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：进不了草图 %r 的编辑态（%s）" % (name, exc))
    sk = _active_sketch(sm)
    if sk is None:
        raise sw_com.SwError("NO_SKETCH：进不了草图 %r 的编辑态（ActiveSketch 为空）" % name)
    return sk


def _ensure_editing(doc, sm, sketch=None, what="sketch op"):
    """确保仍在草图编辑态；中途被命令踢出时按已知草图名重进，重不进就报错。

    返回 (sketch, info)；info = {what, recovered, sketch, via?}。
    绝不把"ActiveSketch 为空"当成成功继续跑。
    """
    cur = _active_sketch(sm)
    if cur is not None:
        return cur, {"what": what, "recovered": False,
                     "sketch": _sketch_name(cur, _sketch_name(sketch) if sketch is not None else "")}
    name = _sketch_name(sketch) if sketch is not None else ""
    if not name:
        raise sw_com.SwError(
            "SKETCH_NOT_ACTIVE：%s 前 ActiveSketch 为空，且没有已知草图名可用于重新进入" % what)
    sk2 = _enter_existing(doc, sm, name)
    log("%s：草图编辑态丢失，已重新进入 %s（tree）" % (what, name))
    return sk2, {"what": what, "recovered": True, "sketch": name, "via": "tree"}


def _new_edit_guard(what):
    return {"what": what, "recovered": False, "recoveredAt": [], "sketch": ""}


def _guard_editing(doc, sm, sketch, guard, stage):
    """_ensure_editing 的带记录包装：重进成功则回填 guard，失败直接抛错。"""
    sk, info = _ensure_editing(doc, sm, sketch, "%s:%s" % (guard["what"], stage))
    if info.get("sketch"):
        guard["sketch"] = info["sketch"]
    if info.get("recovered"):
        guard["recovered"] = True
        guard["recoveredAt"].append(stage)
    return sk


def _start_new_on_plane(doc, sm, plane):
    """在基准面上开新草图（front/top/right/基准面真名）。"""
    pn, pf = sw_com._pick_plane(doc, plane)
    doc.ClearSelection2(True)
    if not sw_com.select_plane(doc, pn, pf):
        raise sw_com.SwError("SELECT_FAILED：选不中基准面 %r" % pn)
    try:
        sm.InsertSketch(True)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：进不了草图（%s）" % exc)
    sk = _active_sketch(sm)
    if sk is None:
        raise sw_com.SwError("COM_ERROR：草图没开始（基准面 %r 可能没选中）" % pn)
    return sk, pn


def _start_new_on_face(doc, sm, point_mm, normal=None):
    """在实体面上开新草图（同 sketch_on_face 的入门路径：Face.Select4 → InsertSketch(True)）。"""
    try:
        found, _err = sw_com._sketch_face_core(doc, point_mm, normal)
    except sw_com.SwError:
        raise
    if found is None:
        raise sw_com.SwError("NO_FACE：按 face_point_mm 找不到面")
    face = found["face"]
    doc.ClearSelection2(True)
    picked = False
    try:
        picked = bool(face.Select4(False, sw_com.empty_dispatch()))
    except Exception:  # noqa: BLE001
        picked = False
    if not picked:
        try:
            picked = bool(face.Select2(False, 0))
        except Exception:  # noqa: BLE001
            picked = False
    if not picked:
        raise sw_com.SwError("SELECT_FAILED：选不中 face_point_mm 落在的面")
    try:
        sm.InsertSketch(True)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_ERROR：进不了面上草图（%s）" % exc)
    sk = _active_sketch(sm)
    if sk is None:
        raise sw_com.SwError("COM_ERROR：面上草图没开始（面可能没选中）")
    return sk


# ------------------------------------------------------------ 选择辅助

def _pick_faces(doc, pts):
    """逐点 SelectByID2('', 'FACE', …) 选面，append 累积。返回 (命中数, 未命中点)。"""
    picked = 0
    missed = []
    for p in pts:
        ok = sw_com._select_face_at(doc, p, append=(picked > 0), mark=0)
        if ok:
            picked += 1
        else:
            missed.append(p)
    return picked, missed


def _pick_edges(doc, pts, start_appended=False):
    """逐点射线选边（SelectByRay type=1），append 累积。返回 (命中数, 未命中点)。"""
    picked = 0
    missed = []
    for p in pts:
        ok = sw_com._pick_by_ray(doc, p, type_wanted=1, append=(start_appended or picked > 0), mark=0)
        if ok:
            picked += 1
        else:
            missed.append(p)
    return picked, missed


def _use_edge(sm, chain, inner):
    """SketchUseEdge3(Chain, InnerLoops)；无 InnerLoops 参数时外环档退 SketchUseEdge2。"""
    try:
        return bool(sm.SketchUseEdge3(bool(chain), bool(inner)))
    except Exception as exc:  # noqa: BLE001
        if not inner:
            try:
                return bool(sm.SketchUseEdge2(bool(chain)))
            except Exception:  # noqa: BLE001
                pass
        raise sw_com.SwError("COM_ERROR：SketchUseEdge3 调用失败（%s）" % exc)


# ------------------------------------------------------------ op: sketch_convert

def sketch_convert(args):
    """转换实体引用：把实体边（或面边界）投影成当前草图里的图元。

    args:
      doc: 目标文档（写操作必须显式给）
      faces: [[x,y,z], ...] 落在实体面上的点（mm）——转这张面的边界
      edges: [[x,y,z], ...] 落在实体边附近（或边上）的点（mm）——射线选边，逐条转
      loops: outer（默认，面→外边界；边→所选边）/ inner（面→只转内环）/ all（先外环后内环，两次调用）
      sketch: 已有草图名（含被拉伸消耗的草图）；不给就按下面两项开新草图
      plane: 新草图画在哪个基准面（front/top/right/基准面真名）
      face_point_mm: 新草图画在实体面上（给面上一点 mm；可选 face_normal 消歧）
      edit: 完事后是否留在草图编辑态；缺省 = 还原调用前状态（原先不在编辑就退出，草图留在特征树）

    判成功看 segmentsAfter - segmentsBefore > 0（SketchUseEdge3 没选中也返回 True）。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    sm = doc.SketchManager
    faces = _points(args.get("faces"), "faces")
    edges = _points(args.get("edges"), "edges")
    loops = str(args.get("loops") or "outer").strip().lower()
    if loops not in ("outer", "inner", "all"):
        raise sw_com.SwError("BAD_REQUEST：loops 只认 outer / inner / all")
    if not faces and not edges:
        raise sw_com.SwError("BAD_REQUEST：faces 或 edges 至少给一个（[x,y,z] mm 点列表）")
    if loops == "inner" and not faces:
        raise sw_com.SwError("BAD_REQUEST：loops=inner 要配合 faces（边没有内外环之分）")

    active = _active_sketch(sm)
    was_editing = active is not None
    sketched = active
    entered = created = False
    created_on = ""
    last_before = _last_feature_name(doc)
    guard = _new_edit_guard("sketch_convert")

    try:
        if not was_editing:
            sketch_arg = str(args.get("sketch") or "").strip()
            face_pt = args.get("face_point_mm")
            plane_arg = str(args.get("plane") or "").strip()
            if sketch_arg:
                sketched = _enter_existing(doc, sm, sketch_arg)
                entered = True
            elif face_pt not in (None, ""):
                pt = _pt(face_pt, "face_point_mm")
                sketched = _start_new_on_face(doc, sm, pt, args.get("face_normal"))
                created = True
                created_on = "face@(%.2f, %.2f, %.2f)" % (pt[0], pt[1], pt[2])
            elif plane_arg:
                sketched, pn = _start_new_on_plane(doc, sm, plane_arg)
                created = True
                created_on = pn
            else:
                raise sw_com.SwError(
                    "NO_TARGET：当前不在草图编辑态。给 sketch（已有草图名）/ plane（front/top/right/基准面名）/ "
                    "face_point_mm（实体面上开草图）之一起头")

        sketched = _guard_editing(doc, sm, sketched, guard, "start")
        before = len(_segments(sketched))
        calls = []

        if loops in ("outer", "all"):
            sketched = _guard_editing(doc, sm, sketched, guard, "outer:select")
            doc.ClearSelection2(True)
            pf, mf = _pick_faces(doc, faces)
            pe, me = _pick_edges(doc, edges, start_appended=bool(pf))
            if not pf and not pe:
                raise sw_com.SwError(
                    "SELECT_FAILED：faces/edges 一个点都没选中（面点要落在实体面上、边点要落在边附近；"
                    "草图编辑态下面点选只对与草图面平行/正对的面实测有效，垂直于草图面的面请改给 edges 逐边选）")
            rv = _use_edge(sm, False, False)
            calls.append({"innerLoops": False, "rv": rv, "faces": pf, "edges": pe,
                          "missedFaces": mf, "missedEdges": me})

        if loops in ("inner", "all") and faces:
            # 只转内环：实测 InnerLoops=True 只出内环（外环要在上一趟已转），必须重新选面
            sketched = _guard_editing(doc, sm, sketched, guard, "inner:select")
            doc.ClearSelection2(True)
            pf, mf = _pick_faces(doc, faces)
            if pf:
                rv = _use_edge(sm, False, True)
                calls.append({"innerLoops": True, "rv": rv, "faces": pf, "missedFaces": mf})
            elif loops == "inner":
                raise sw_com.SwError(
                    "SELECT_FAILED：faces 一个点都没选中（面点要落在实体面上；草图编辑态下只对与草图面平行/正对的面实测有效）")

        sketched = _guard_editing(doc, sm, sketched, guard, "afterUseEdge")
        after_segs = _segments(sketched)
        after = len(after_segs)
        added = after - before
        if added <= 0:
            raise sw_com.SwError(
                "CONVERT_EMPTY：SketchUseEdge3 返回 %s 但草图段数没变（%d）。常见原因：面/边点选偏了、"
                "loops=inner 但该面没有内环、或面与草图面不平行（草图态下点选不到）。"
                % ([c.get("rv") for c in calls], before))

        sk_name = _sketch_name(sketched, args.get("sketch"))
        keep_editing = was_editing if args.get("edit") is None else bool(args.get("edit"))
        if not keep_editing:
            _leave_if_editing(sm)
            if created:
                got = _last_feature_name(doc)
                if got and got != last_before:
                    sk_name = got

        first = calls[0] if calls else {}
        still = _active_sketch(sm) is not None
        return {
            "op": "sketch_convert",
            "sketch": sk_name,
            "loops": loops,
            "facesPicked": first.get("faces", 0),
            "edgesPicked": first.get("edges", 0),
            "missedFaces": first.get("missedFaces", []),
            "missedEdges": first.get("missedEdges", []),
            "calls": calls,
            "segmentsBefore": before,
            "segmentsAfter": after,
            "added": added,
            "lengthAfterMm": _total_length_mm(after_segs),
            "enteredSketch": entered,
            "createdSketch": created,
            "createdOn": created_on,
            "stillEditing": still,
            "editGuard": guard,
        }
    except Exception:
        if not was_editing:
            _leave_if_editing(sm)
            if created:
                _discard_new(doc, last_before)
        raise
    # 2027-01-01 已进行优化 fp=2aee36bc


# ------------------------------------------------------------ op: sketch_offset

def sketch_offset(args):
    """等距实体：把选中的草图图元等距偏移（ISketchManager.SketchOffset2）。

    args:
      doc: 目标文档（写操作必须显式给）
      sketch: 目标草图名；不给就用当前编辑态的草图（不在编辑态必须给）
      distance: 等距距离 mm（可正可负；闭合环正数=向外扩，方向反了取负或 flip:true）
      flip: 反向（等价于把 distance 取负）
      both: 双向等距，默认 False
      chain: 选一段自动带整条连通链/环，默认 True
      cap: 开放链端帽 0 不封口（默认）/ 1 圆弧帽 / 2 直线帽
      make_construction: True 把**源图元**转成构造线（等距产物仍是普通线），默认 False
      add_dimensions: 是否加等距驱动尺寸，默认 False
      segments: 指定要等距的图元序号（1 起，对应进入草图时 GetSketchSegments 的顺序）；
                省略 = 全部非构造线图元
      edit: 完事后是否留在草图编辑态；缺省 = 还原调用前状态（原先不在编辑就退出）

    判成功看 added > 0（空选时 SketchOffset2 返回 False 且不建段）。
    新段插在 GetSketchSegments 列表前面，别按序号认新旧。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    sm = doc.SketchManager

    dist_raw = args.get("distance", args.get("distance_mm"))
    if dist_raw in (None, ""):
        raise sw_com.SwError("BAD_REQUEST：缺少 distance（等距距离 mm）")
    try:
        distance = float(dist_raw)
    except Exception:
        raise sw_com.SwError("BAD_REQUEST：distance 要是数字（mm）")
    if abs(distance) < 1e-9:
        raise sw_com.SwError("BAD_REQUEST：distance 不能为 0")
    if bool(args.get("flip", False)):
        distance = -distance
    both = bool(args.get("both", False))
    chain = bool(args.get("chain", True))
    try:
        cap = int(args.get("cap", 0))
    except Exception:
        raise sw_com.SwError("BAD_REQUEST：cap 只认 0（不封口）/ 1（圆弧帽）/ 2（直线帽）")
    if cap not in (0, 1, 2):
        raise sw_com.SwError("BAD_REQUEST：cap 只认 0（不封口）/ 1（圆弧帽）/ 2（直线帽）")
    make_const = bool(args.get("make_construction", False))
    add_dims = bool(args.get("add_dimensions", False))

    active = _active_sketch(sm)
    was_editing = active is not None
    sketched = active
    entered = False
    last_before = _last_feature_name(doc)
    guard = _new_edit_guard("sketch_offset")

    try:
        if not was_editing:
            name = str(args.get("sketch") or "").strip()
            if not name:
                raise sw_com.SwError("NO_TARGET：当前不在草图编辑态，给 sketch（草图名）")
            sketched = _enter_existing(doc, sm, name)
            entered = True

        sketched = _guard_editing(doc, sm, sketched, guard, "start")
        segs = _segments(sketched)
        if not segs:
            raise sw_com.SwError("NO_SKETCH：草图里没有图元，没东西可等距")

        wanted = args.get("segments")
        if wanted:
            if not isinstance(wanted, (list, tuple)):
                raise sw_com.SwError("BAD_REQUEST：segments 要给 1 起的序号数组")
            idxs = []
            for item in wanted:
                if isinstance(item, int) or (isinstance(item, str) and item.strip().isdigit()):
                    i = int(item)
                    if 1 <= i <= len(segs):
                        idxs.append(i)
                    else:
                        raise sw_com.SwError("BAD_REQUEST：segments 序号 %s 超出 1..%d" % (item, len(segs)))
                else:
                    raise sw_com.SwError("BAD_REQUEST：segments 只认 1 起的序号（草图段没有稳定名字）")
            if not idxs:
                raise sw_com.SwError("BAD_REQUEST：segments 是空的")
            targets = [segs[i - 1] for i in idxs]
        else:
            targets = [s for s in segs if not _is_construction(s)]
        if not targets:
            raise sw_com.SwError("NO_ENTITY：草图里只有构造线，没有可等距的图元（用 segments 指定序号）")

        sketched = _guard_editing(doc, sm, sketched, guard, "beforeSelect")
        doc.ClearSelection2(True)
        picked = sum(1 for s in targets if _select_seg(s, True))
        if picked <= 0:
            raise sw_com.SwError("SELECT_FAILED：要等距的图元一个都没选中")

        before = len(segs)
        len_before = _total_length_mm(segs)
        try:
            rv = bool(sm.SketchOffset2(distance * MM, both, chain, cap, int(make_const), add_dims))
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("COM_ERROR：SketchOffset2 调用失败（%s）" % exc)
        time.sleep(0.15)
        sketched = _guard_editing(doc, sm, sketched, guard, "afterOffset")
        after_segs = _segments(sketched)
        after = len(after_segs)
        added = after - before
        if added <= 0:
            raise sw_com.SwError(
                "OFFSET_EMPTY：SketchOffset2 返回 %s 但草图段数没变（%d）。%s"
                % (rv, before,
                   "可能距离过大导致退化/自交，或方向不对" if rv
                   else "SW 没接受这次选择集（空选时它也返回 False）"))

        sk_name = _sketch_name(sketched, args.get("sketch"))
        len_after = _total_length_mm(after_segs)
        keep_editing = was_editing if args.get("edit") is None else bool(args.get("edit"))
        if not keep_editing:
            _leave_if_editing(sm)
        still = _active_sketch(sm) is not None
        return {
            "op": "sketch_offset",
            "sketch": sk_name,
            "distance": round(distance, 4),
            "both": both,
            "chain": chain,
            "cap": cap,
            "makeConstruction": make_const,
            "addDimensions": add_dims,
            "sourceSegments": picked,
            "segmentsBefore": before,
            "segmentsAfter": after,
            "added": added,
            "lengthBeforeMm": len_before,
            "lengthAfterMm": len_after,
            "enteredSketch": entered,
            "stillEditing": still,
            "editGuard": guard,
        }
    except Exception:
        if not was_editing:
            _leave_if_editing(sm)
        raise
    # 2027-01-01 已进行优化 fp=2e0d41d5


# ------------------------------------------------------------ op: sketch_mirror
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

    sm = doc.SketchManager
    sk = _active_sketch(sm)
    sketch_name = str(args.get("sketch") or "").strip()
    entered = False
    if sk is None:
        if not sketch_name:
            raise sw_com.SwError(
                "NO_SKETCH：当前不在草图编辑状态，给 sketch 参数指定草图名")
        sk = _enter_existing(doc, sm, sketch_name)
        entered = True
    guard = _new_edit_guard("sketch_mirror")
    sk = _guard_editing(doc, sm, sk, guard, "start")
    sketch_name = _sketch_name(sk, sketch_name)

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

    sk = _guard_editing(doc, sm, sk, guard, "beforeMirror")
    doc.ClearSelection2(True)
    picked = sum(1 for s in targets if _select_seg(s, True))
    line_sel = _select_seg(line, True)
    if not line_sel:
        raise sw_com.SwError("SELECT_FAILED：镜像线没选中（%s）" % line_tag)
    if picked <= 0:
        raise sw_com.SwError("SELECT_FAILED：要镜像的图元一个都没选中")

    before = len(segs)
    doc.SketchMirror()  # 零参数，靠选择集
    sk = _guard_editing(doc, sm, sk, guard, "afterMirror")
    after = len(_segments(sk))

    if not bool(args.get("edit", True)):
        doc.SketchManager.InsertSketch(True)  # 退出草图
        entered = entered  # 只是显式记录，退出与否都算完

    return {
        "sketch": _sketch_name(sk, sketch_name or "活动草图"),
        "mirrorAbout": line_tag,
        "mirroredEntities": picked,
        "segmentsBefore": before,
        "segmentsAfter": after,
        "added": after - before,
        "enteredSketch": entered,
        "stillEditing": bool(sw_com._value(doc.SketchManager, "ActiveSketch")),
        "editGuard": guard,
    }
    # 2027-01-01 已进行优化 fp=c9cc8ef8


OPS = {
    "sketch_convert": sketch_convert,
    "sketch_offset": sketch_offset,
    "sketch_mirror": sketch_mirror,
}
