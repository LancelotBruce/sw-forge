# -*- coding: utf-8 -*-
"""
辅助/清理类 op：孤儿草图清扫 + 草图回读（2026-12-21 新增，补工具）。

背景（前端盖 ZXZSB-002 建模复盘）：
  · `sketch_face` 成功、后续 `build` 失败后，草图留在树里成孤儿
    （草图17 / 草图19），树里越积越多还占编号；
  · 排查回转失败 / 刀体失败时，没法回读草图的中心线位置、轮廓端点，
    `inspect` 只给名字和类型。

本模块只新增 op，不改任何既有 op 的行为：
  sketch_cleanup  清掉未被任何特征消耗的孤儿草图（dry_run 可先看）
  sketch_info     只读：列草图图元 + 约束状态 + 几何关系 + 尺寸清单

（按名删单个特征/草图的 `feat_delete` 已由另一路并行修工具加在
 ops_feature.py，这里不重复定义。）

docs 口径：
  · sketch_cleanup 不在 doc_guard 的写名单里，所以**自己**强制要求 doc；
  · sketch_info 是只读，`doc` 可省（落到活动文档）。
"""

import hashlib
import math
import time

import sw_com
from sw_forge_runtime import _sw, _target_doc, _need, log


OPS = {}


def op(func):
    OPS[func.__name__] = func
    return func


SKETCH_TYPES = ("ProfileFeature", "3DProfileFeature")
_CLEANUP_BUDGET_DEFAULT_S = 90.0
_CLEANUP_BUDGET_MAX_S = 130.0


def _cleanup_time_budget(args) -> float:
    raw = args.get("time_budget_s", args.get("time_budget"))
    if raw is None and ("budgetMs" in args or "budget_ms" in args):
        raw_ms = args.get("budgetMs", args.get("budget_ms"))
        if isinstance(raw_ms, bool):
            raise sw_com.SwError("BAD_REQUEST：budgetMs 必须是正数（毫秒），不能是布尔值")
        try:
            ms = float(raw_ms)
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("BAD_REQUEST：budgetMs 必须是数字（毫秒），收到 %r" % (raw_ms,)) from exc
        if not math.isfinite(ms) or ms <= 0:
            raise sw_com.SwError("BAD_REQUEST：budgetMs 必须大于 0 毫秒（收到 %r）" % (raw_ms,))
        if ms > _CLEANUP_BUDGET_MAX_S * 1000.0:
            raise sw_com.SwError(
                "BAD_REQUEST：budgetMs=%.0f 超过安全上限 %.0f 毫秒（桥 op 总超时 180s，"
                "需留时间回读并回包）；请拆成多次调用或减小预算"
                % (ms, _CLEANUP_BUDGET_MAX_S * 1000.0))
        return ms / 1000.0
    if raw is None:
        return _CLEANUP_BUDGET_DEFAULT_S
    if isinstance(raw, bool):
        raise sw_com.SwError("BAD_REQUEST：time_budget_s 必须是正数（秒），不能是布尔值")
    try:
        val = float(raw)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：time_budget_s 必须是数字（秒），收到 %r" % (raw,)) from exc
    if not math.isfinite(val) or val <= 0:
        raise sw_com.SwError("BAD_REQUEST：time_budget_s 必须大于 0 秒（收到 %r）" % (raw,))
    if val > _CLEANUP_BUDGET_MAX_S:
        raise sw_com.SwError(
            "BAD_REQUEST：time_budget_s=%.1f 超过安全上限 %.0f 秒（桥 op 总超时 180s，"
            "需留时间回读并回包）；请拆成多次调用或减小预算"
            % (val, _CLEANUP_BUDGET_MAX_S))
    return val


def _cleanup_batch_size(args) -> int:
    raw = args.get("batch_size", args.get("batchSize", 1))
    if raw is None:
        return 1
    if isinstance(raw, bool):
        raise sw_com.SwError("BAD_REQUEST：batchSize 必须是整数 1 或 2（不能是布尔值）")
    try:
        val_f = float(raw)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：batchSize 必须是整数 1 或 2，收到 %r" % (raw,)) from exc
    if not math.isfinite(val_f) or val_f != int(val_f):
        raise sw_com.SwError("BAD_REQUEST：batchSize 必须是整数 1 或 2，收到 %r" % (raw,))
    val = int(val_f)
    if val not in (1, 2):
        raise sw_com.SwError(
            "BAD_REQUEST：batchSize 只支持 1 或 2（短批上限 2，避免单次 rollback 超时；收到 %r）" % (raw,))
    return val


def _stable_batch_id(prefix: str, doc_label: str, names) -> str:
    ordered = [str(n) for n in (names or [])]
    payload = "\n".join([str(prefix), str(doc_label or ""), *ordered])
    return "%s-%s" % (prefix, hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12])


def _unused_reference_geometry(doc, rows=None, orphan_names=None):
    """按 inspect.treeHygiene 同口径数未引用参考几何；读不到回 (None, [])。

    口径：前 3 个 RefPlane 视为 SW 默认基准面；其余 RefPlane / RefAxis /
    RefPoint|RefCurve|RefSurface 用 FeatureByName→GetChildren 判断，子特征为 0
    才算未引用；读不到该节点时跳过（不拿 0 冒充未引用）。
    """
    try:
        if rows is None:
            rows = _top_features(doc)
        planes, refs = [], []
        for r in rows:
            tp = r.get("type")
            nm = r.get("name")
            if not nm or tp == "?":
                continue
            if tp == "RefPlane":
                planes.append(nm)
            elif tp in ("RefAxis", "RefPoint", "RefCurve", "RefSurface"):
                refs.append(nm)
        custom = planes[3:]
        fn = getattr(doc, "FeatureByName", None)
        if not callable(fn):
            return (0, []) if not (custom or refs) else (None, [])
        unused = []
        for nm in custom + refs:
            try:
                feat = fn(nm)
            except Exception:  # noqa: BLE001
                continue
            if feat is None:
                continue
            try:
                raw = sw_com._value(feat, "GetChildren")
            except Exception:  # noqa: BLE001
                continue
            if raw is None:
                cnt = 0
            elif isinstance(raw, (list, tuple)):
                cnt = sum(1 for x in raw if x is not None)
            else:
                try:
                    cnt = len(list(raw))
                except TypeError:
                    cnt = 1
            if cnt == 0:
                unused.append(str(nm))
        return len(unused), unused
    except Exception:  # noqa: BLE001
        return None, []

# ------------------------------------------------------------ 内部

def _value(doc, name, *args):
    try:
        return sw_com._value(doc, name, *args)
    except Exception:  # noqa: BLE001
        return None


def _top_features(doc):
    """顶层特征表：[{name,type,feat}]，保持树序。

    用 FeatureManager.GetFeatures(True)（与 sw_com.sketch_lengths 同源）：
    只列顶层，不含文件夹里的子特征，顺序稳定。
    """
    fm = _value(doc, "FeatureManager")
    feats = _value(fm, "GetFeatures", True) or []
    out = []
    for f in feats:
        try:
            name = str(sw_com._value(f, "Name"))
        except Exception:  # noqa: BLE001
            continue
        try:
            ftype = str(sw_com._value(f, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            ftype = "?"
        out.append({"name": name, "type": ftype, "feat": f})
    return out


def _consumed_names(doc):
    """被别的特征当子特征吸进去的草图名集合（= 已消耗）。

    2026-12-21 实测（前端盖_v1，66 个顶层节点）：`凸台-拉伸1` 的
    `GetFirstSubFeature` → `草图1`；沿途 `GetNextSubFeature` 无回指。
    仍加个 60 步护栏防异常链。
    """
    used = set()
    rows = _top_features(doc)
    for idx, row in enumerate(rows):
        try:
            sub = sw_com._value(row["feat"], "GetFirstSubFeature")
        except Exception:  # noqa: BLE001
            sub = None
        guard = 0
        while sub is not None and guard < 60:
            guard += 1
            try:
                sub_name = str(sw_com._value(sub, "Name"))
                sub_type = str(sw_com._value(sub, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                break
            if sub_type in SKETCH_TYPES:
                used.add(sub_name)
            try:
                sub = sw_com._value(sub, "GetNextSubFeature")
            except Exception:  # noqa: BLE001
                break
        # 2026-12-21：HoleWzd 的“孔位草图”在树里是独立顶层 ProfileFeature（不在
        # GetFirstSubFeature 链里；链里只有 3D草图/剖面草/孔螺蚊线）。HoleWzd 依赖它
        # 定位，不能当孤儿删。HoleWizard5 建特征时选中的点草图紧接着排在 HoleWzd 前面。
        if str(row.get("type")) == "HoleWzd":
            for j in range(idx - 1, -1, -1):
                if rows[j].get("type") in SKETCH_TYPES:
                    used.add(rows[j]["name"])
                    break
                if rows[j].get("type") not in ("HoleWzd",):
                    break
    return used


def _volume_mm3(doc):
    try:
        return float(sw_com.mass_properties(doc).get("volume_mm3"))
    except Exception:  # noqa: BLE001
        return None


def _feature_count(doc):
    try:
        return int(sw_com._value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        return None


def _doc_title(doc):
    try:
        return sw_com.doc_title(doc)
    except Exception:  # noqa: BLE001
        return ""


def _point_mm(p):
    """把 COM 点对象（IMathPoint / tuple）换成 [x,y] mm（草图局部）。"""
    if p is None:
        return None
    vals = None
    if isinstance(p, (tuple, list)) and len(p) >= 2:
        vals = (p[0], p[1])
    else:
        for a, b in (("X", "Y"), ("x", "y")):
            try:
                vals = (float(getattr(p, a)), float(getattr(p, b)))
                break
            except Exception:  # noqa: BLE001
                vals = None
        if vals is None:
            try:
                arr = tuple(p.ArrayData)
                vals = (arr[0], arr[1])
            except Exception:  # noqa: BLE001
                vals = None
    if vals is None:
        return None
    try:
        return [round(float(vals[0]) * 1000.0, 3), round(float(vals[1]) * 1000.0, 3)]
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------ 内部：草图状态/关系/尺寸回读

def _relation_type_name(code):
    return sw_com.SKETCH_RELATION_TYPE_NAMES.get(code, "type_%d" % code)


def _relation_entity_type_name(code):
    return sw_com.SKETCH_RELATION_ENTITY_TYPE_NAMES.get(code, "type_%d" % code)


def _relation_entity_info(ent, typ):
    """把几何关系里的一个实体转成可读几何描述（不承诺内部段序号）。"""
    code = int(typ)
    item = {
        "entityType": code,
        "entityTypeName": _relation_entity_type_name(code),
    }
    if ent is None:
        return item
    if code == 2:  # point
        pt = _point_mm(ent)
        if pt is not None:
            item["pointMm"] = pt
        return item
    # line / arc 等段实体都支持端点、长度、构造标志
    try:
        start, end = sw_com._seg_endpoints_mm(ent)
        item["from"] = [round(start[0], 3), round(start[1], 3)]
        item["to"] = [round(end[0], 3), round(end[1], 3)]
    except Exception:  # noqa: BLE001
        pass
    try:
        item["lengthMm"] = round(float(sw_com._value(ent, "GetLength")) * 1000.0, 4)
    except Exception:  # noqa: BLE001
        pass
    try:
        construction = sw_com._value(ent, "ConstructionGeometry")
        if construction is not None:
            item["construction"] = bool(construction)
    except Exception:  # noqa: BLE001
        pass
    if code == 4:  # arc
        try:
            item["radiusMm"] = round(float(sw_com._value(ent, "GetRadius")) * 1000.0, 4)
        except Exception:  # noqa: BLE001
            pass
        try:
            cm = _point_mm(sw_com._value(ent, "GetCenterPoint2"))
            if cm is not None:
                item["centerMm"] = cm
        except Exception:  # noqa: BLE001
            pass
    return item


def _sketch_status_info(sketch):
    raw = _value(sketch, "GetConstrainedStatus")
    if raw is None:
        return {
            "constrainedStatus": None,
            "constrainedStatusName": None,
            "constrainedStatusLabel": None,
            "fullyConstrained": None,
        }
    try:
        code = int(raw)
    except Exception:  # noqa: BLE001
        return {
            "constrainedStatus": None,
            "constrainedStatusName": None,
            "constrainedStatusLabel": None,
            "fullyConstrained": None,
        }
    return {
        "constrainedStatus": code,
        "constrainedStatusName": sw_com.SKETCH_CONSTRAINED_STATUS_NAMES.get(code, "status_%d" % code),
        "constrainedStatusLabel": sw_com.SKETCH_CONSTRAINED_STATUS_LABELS.get(code, "未知状态"),
        "fullyConstrained": code == 3,
    }


def _sketch_relations_info(sketch):
    try:
        rm = sw_com._value(sketch, "RelationManager")
        rels = list(sw_com._value(rm, "GetRelations", 0) or [])
    except Exception:  # noqa: BLE001
        return {"relationCount": None, "relations": [], "relationSummary": {}}

    relations = []
    summary = {}
    for idx, rel in enumerate(rels):
        try:
            code = int(sw_com._value(rel, "GetRelationType"))
        except Exception:  # noqa: BLE001
            continue
        name = _relation_type_name(code)
        summary[name] = summary.get(name, 0) + 1
        try:
            raw_types = list(sw_com._value(rel, "GetEntitiesType") or [])
            types = [int(t) for t in raw_types]
        except Exception:  # noqa: BLE001
            types = []
        try:
            raw_ents = list(sw_com._value(rel, "GetEntities") or [])
        except Exception:  # noqa: BLE001
            raw_ents = []
        entities = []
        for j, typ in enumerate(types):
            ent = raw_ents[j] if j < len(raw_ents) else None
            entities.append(_relation_entity_info(ent, typ))
        try:
            count_raw = sw_com._value(rel, "GetEntitiesCount")
            entity_count = int(count_raw) if count_raw is not None else len(entities)
        except Exception:  # noqa: BLE001
            entity_count = len(entities)
        item = {
            "index": idx,
            "type": code,
            "typeName": name,
            "entityCount": entity_count,
            "entityTypes": types,
            "entityTypeNames": [_relation_entity_type_name(t) for t in types],
            "entities": entities,
        }
        try:
            suppressed = sw_com._value(rel, "Suppressed")
            if suppressed is not None:
                item["suppressed"] = bool(suppressed)
        except Exception:  # noqa: BLE001
            pass
        relations.append(item)

    return {
        "relationCount": len(relations),
        "relations": relations,
        "relationSummary": summary,
    }


def _sketch_dimensions_info(feat):
    dims = []
    summary = {}
    for dd in sw_com.iter_display_dimensions(feat):
        try:
            dim = sw_com._value(dd, "GetDimension2", 0)
        except Exception:  # noqa: BLE001
            dim = None
        if dim is None:
            continue
        try:
            value_mm = round(float(sw_com._value(dim, "SystemValue")) * 1000.0, 4)
        except Exception:  # noqa: BLE001
            value_mm = None
        try:
            selection_name = str(sw_com._value(dd, "GetNameForSelection") or "")
        except Exception:  # noqa: BLE001
            selection_name = ""
        try:
            full_name = str(sw_com._value(dim, "FullName") or "")
        except Exception:  # noqa: BLE001
            full_name = ""
        dd_type = _value(dd, "GetType")
        if dd_type is None:
            dd_type = _value(dim, "GetType")
        try:
            type_code = int(dd_type) if dd_type is not None else None
        except Exception:  # noqa: BLE001
            type_code = None
        type_name = (sw_com.SKETCH_DIMENSION_TYPE_NAMES.get(type_code, "type_%d" % type_code)
                     if type_code is not None else "unknown")
        summary[type_name] = summary.get(type_name, 0) + 1
        short_from_full = full_name.split("@", 2)[0] if full_name else ""
        item = {
            "name": selection_name or short_from_full,
            "fullName": full_name,
            "valueMm": value_mm,
            "dimensionType": type_code,
            "dimensionTypeName": type_name,
        }
        is_ref = _value(dim, "IsReference")
        if is_ref is not None:
            item["isReference"] = bool(is_ref)
        try:
            driven_raw = sw_com._value(dim, "DrivenState")
            if driven_raw is not None:
                driven_code = int(driven_raw)
                item["drivenState"] = sw_com.DIMENSION_DRIVEN_STATE_NAMES.get(
                    driven_code, "state_%d" % driven_code)
                item["driving"] = driven_code == 2
        except Exception:  # noqa: BLE001
            pass
        # 弧长/弧端尺寸的端点条件（SetArcEndCondition 的回读）：[起点, 终点]
        conds = []
        for cond_idx in (1, 2):
            try:
                conds.append(int(sw_com._value(dim, "GetArcEndCondition", cond_idx)))
            except Exception:  # noqa: BLE001
                conds.append(0)
        if any(conds):
            item["arcEndConditions"] = conds
            item["arcEndConditionNames"] = [
                sw_com.SKETCH_ARC_END_CONDITIONS.get(c, "state_%d" % c) for c in conds
            ]
        dims.append(item)

    return {
        "dimensionCount": len(dims),
        "dimensions": dims,
        "dimensionSummary": summary,
    }


# ------------------------------------------------------------ op：孤儿草图清扫

@op
def sketch_cleanup(args):
    """清理未被任何特征消耗的孤儿草图（sketch_face 成功但 build 失败留下的那类）。

    args:
      doc      必填（本 op 不在 doc_guard 写名单里，自己强制）
      dry_run  true 只列出孤儿，不动模型
      time_budget_s  本次清理的软预算（秒，默认 90，上限 130；默认留出总回读余量）
      budgetMs 软预算的毫秒别名（与 time_budget_s 二选一，上限 130000）
      batchSize     短批大小（1 或 2，默认 1；逐张/两张一调用 rollback，批间查预算）
      batch_size    batchSize 的 snake_case 别名
      rebind_doc   由桥/运行时处理（绑定失配时在回读确认同一文档后使用）

    判据：顶层草图特征（ProfileFeature / 3DProfileFeature）的名字不出现在
    任何顶层特征的子特征链（GetFirstSubFeature → GetNextSubFeature）里。
    每张删除前复查实时孤儿身份：被引用的草图 skipped/referenced，不删；
    已消失 skipped/alreadyMissing；不在草图类型 skipped/notOrphan。
    预算到边界安全停止，回 partial/completed/remaining/pending，供续跑。
    """
    doc_arg = str(args.get("doc") or "").strip()
    if not doc_arg:
        raise sw_com.SwError(
            "BAD_REQUEST：sketch_cleanup 会删草图，必须显式给 doc（文档标题或全路径）；"
            "只想看有哪些孤儿草图请照样带 doc 再加 dry_run:true。")
    doc = _target_doc(_sw(args), args)
    if _value(doc, "GetType") not in (1, None):  # swDocPART = 1
        raise sw_com.SwError("BAD_REQUEST：sketch_cleanup 只支持零件文档")
    dry = bool(args.get("dry_run", False))
    time_budget_s = _cleanup_time_budget(args)
    batch_size = _cleanup_batch_size(args)

    table = _top_features(doc)
    consumed = _consumed_names(doc)
    sketches = [row["name"] for row in table if row["type"] in SKETCH_TYPES]
    orphans = [n for n in sketches if n not in consumed]
    doc_label = _doc_title(doc)
    batch_id = _stable_batch_id("skclean", doc_label, orphans)
    target_digest = hashlib.sha1("\n".join(orphans).encode("utf-8")).hexdigest()[:12]
    result = {
        "doc": doc_label,
        "sketchCount": len(sketches),
        "consumedCount": len(sketches) - len(orphans),
        "orphans": list(orphans),
        "orphanSketches": list(orphans),
        "dryRun": dry,
        "deleted": [],
        "deletedThisCall": 0,
        "batchCount": 0,
        "remaining": list(orphans),
        "shortBatch": True,
        "batchSize": batch_size,
        "batchId": batch_id,
        "targetDigest": target_digest,
        "targetSummary": {"kind": "orphanSketch", "count": len(orphans), "targets": list(orphans)},
        "results": [],
        "pending": [],
        "completed": [],
        "completedCount": 0,
        "partial": False,
        "stoppedEarly": False,
        "stopReason": None,
        "timeBudgetSec": time_budget_s,
    }
    if dry or not orphans:
        unused_n, unused_names = _unused_reference_geometry(doc, table, orphans)
        result["orphanCount"] = len(orphans)
        result["unusedReferenceGeometry"] = unused_names
        result["unusedReferenceGeometryCount"] = unused_n
        return result

    vol_before = _volume_mm3(doc)
    started = time.monotonic()
    results = []
    raw_removed_all = []
    pending = []
    stop_reason = None
    stopped_early = False
    batch_count = 0

    for start in range(0, len(orphans), batch_size):
        chunk = orphans[start:start + batch_size]
        if time.monotonic() - started >= time_budget_s:
            pending = list(orphans[start:])
            stop_reason = "time_budget"
            stopped_early = True
            break
        batch_count += 1

        # 短批写前复查：每批只看一次实时树/消耗集合，再决定这一批里谁可删。
        live_rows = _top_features(doc)
        live_names = {row["name"] for row in live_rows}
        live_sketch_names = {row["name"] for row in live_rows if row["type"] in SKETCH_TYPES}
        live_consumed = _consumed_names(doc)
        active = []
        for name in chunk:
            t_skip = time.monotonic()
            if name not in live_names:
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": False,
                    "status": "skipped", "skipReason": "alreadyMissing",
                    "code": "ALREADY_MISSING", "error": None,
                    "message": "目标已不在树里（幂等跳过）",
                    "elapsed": 0.0, "elapsedMs": 0.0,
                })
                continue
            if name not in live_sketch_names:
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": False,
                    "status": "skipped", "skipReason": "notOrphan",
                    "code": "NOT_SKETCH", "error": None,
                    "message": "目标不是草图类型，不按孤儿草图删除",
                    "elapsed": round(max(0.0, time.monotonic() - t_skip), 3),
                    "elapsedMs": round(max(0.0, time.monotonic() - t_skip) * 1000.0, 1),
                })
                continue
            if name in live_consumed:
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": False,
                    "status": "skipped", "skipReason": "referenced",
                    "code": "REFERENCED_SKETCH", "error": None,
                    "message": "草图已被特征消耗/引用，不删",
                    "elapsed": round(max(0.0, time.monotonic() - t_skip), 3),
                    "elapsedMs": round(max(0.0, time.monotonic() - t_skip) * 1000.0, 1),
                })
                continue
            active.append(name)
        if not active:
            continue

        t0 = time.monotonic()
        raw_removed = []
        exc = None
        try:
            raw_removed = sw_com.rollback(doc, active) or []
            raw_removed_all.extend(raw_removed)
        except Exception as e:  # noqa: BLE001
            exc = e
        elapsed = max(0.0, time.monotonic() - t0)
        names_now = {row["name"] for row in _top_features(doc)}
        for name in active:
            removed = name not in names_now
            if removed:
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": True,
                    "status": "deleted", "skipReason": None,
                    "code": None, "error": None, "message": None,
                    "elapsed": round(elapsed, 3), "elapsedMs": round(elapsed * 1000.0, 1),
                })
            else:
                code = "COM_ERROR" if exc is not None else "NOT_REMOVED"
                err = ("%s: %s" % (type(exc).__name__, str(exc)[:300])
                       if exc is not None else
                       "仍留在树里（被引用/压缩/选不中或删除未生效）")
                results.append({
                    "name": name, "kind": "orphanSketch", "removed": False,
                    "status": "failed", "skipReason": None,
                    "code": code, "error": err, "message": err,
                    "elapsed": round(elapsed, 3), "elapsedMs": round(elapsed * 1000.0, 1),
                })
        if exc is not None:
            pending.extend(orphans[start + batch_size:])
            stop_reason = "error"
            stopped_early = True
            break

    table2 = _top_features(doc)
    consumed2 = _consumed_names(doc)
    sketches2 = [row["name"] for row in table2 if row["type"] in SKETCH_TYPES]
    orphans_after = [n for n in sketches2 if n not in consumed2]
    result["deleted"] = [r["name"] for r in results if r.get("status") == "deleted"]
    result["deletedThisCall"] = len(result["deleted"])
    result["batchCount"] = batch_count
    result["remaining"] = list(orphans_after)
    result["orphanSketches"] = list(orphans_after)
    result["results"] = results
    result["pending"] = pending
    result["completed"] = [r["name"] for r in results
                           if r.get("status") in ("deleted", "skipped")]
    result["completedCount"] = len(result["completed"])
    result["orphanCount"] = len(orphans_after)
    result["stoppedEarly"] = stopped_early
    result["stopReason"] = stop_reason
    result["partial"] = bool(stopped_early or orphans_after or any(
        r.get("status") == "failed" for r in results))
    result["elapsedSec"] = round(max(0.0, time.monotonic() - started), 3)
    result["volumeBeforeMm3"] = vol_before
    result["volumeAfterMm3"] = _volume_mm3(doc)
    if vol_before is not None and result["volumeAfterMm3"] is not None:
        result["volumeDeltaMm3"] = round(result["volumeAfterMm3"] - vol_before, 4)
    result["removedRaw"] = raw_removed_all
    unused_n, unused_names = _unused_reference_geometry(doc, table2, orphans_after)
    result["unusedReferenceGeometry"] = unused_names
    result["unusedReferenceGeometryCount"] = unused_n
    if stopped_early:
        result["message"] = (
            "达到时间预算/异常，已安全停止（%s），已删 %d 张，未处理 %d 张：%s；"
            "先 inspect.treeHygiene/status 回读，确认同一文档后带 rebind_doc:true 只续跑 remaining"
            % (stop_reason or "stopped", len(result["deleted"]), len(pending),
               "、".join(pending) or "无"))
        return result
    if result["remaining"]:
        raise sw_com.SwError(
            "CLEANUP_FAILED：%s 没删掉（已删 %s）" % (", ".join(result["remaining"]),
                                                   ", ".join(result["deleted"]) or "-"))
    result["message"] = "已清理 %d 张孤儿草图，剩余 0 张" % len(result["deleted"])
    return result


# ------------------------------------------------------------ op：草图回读

@op
def sketch_info(args):
    """只读：回读一张草图的图元清单 + 约束状态 + 几何关系 + 尺寸清单。

    args:
      sketch  草图名（必填；也认 name）
      doc     可选，缺省落活动文档

    坐标是**草图局部 mm**（GetSketchSegments 的原始口径，未做 ModelToSketch
    反变换——反变换要先进草图态拿 ActiveSketch，只读 op 不碰编辑态）。
    每段：from/to（端点 mm）、lengthMm、construction（是否构造线/中心线）、
    kind（circle/arc/line/other，靠 GetRadius+IsCircle 推断）、radiusMm、centerMm。

    2026-12-24 扩展（工具完善第 2 步）：
      · constrainedStatus / constrainedStatusName / constrainedStatusLabel /
        fullyConstrained：直接读 ISketch.GetConstrainedStatus（3=完全定义）；
      · relationCount / relations / relationSummary：逐条列几何关系的类型码、
        友好名、实体类型及几何描述（端点/半径/圆心，点给 pointMm）；
      · dimensionCount / dimensions / dimensionSummary：逐条列草图显示尺寸的
        名称、当前值 mm、类型、驱动/从动状态，以及弧端条件；
      · statusNote：说明状态是当前内存实时回读，未做保存/重开复核（保持只读，
        不保存也不关闭文档）。
    """
    doc = _target_doc(_sw(args), args)
    name = str(_need(args, "sketch") or args.get("name")).strip()
    table = _top_features(doc)
    row = next((r for r in table if r["name"] == name), None)
    if row is None:
        row = next((r for r in table if r["name"].lower() == name.lower()), None)
    if row is None and sw_com.find_feature(doc, name) is not None:
        return {"name": name, "note": "找到同名特征但不是顶层条目（可能是被消耗草图的子节点）"}
    if row is None:
        avail = [r["name"] for r in table if r["type"] in SKETCH_TYPES]
        raise sw_com.SwError("NOT_FOUND：找不到草图 %s（顶层草图：%s）"
                             % (name, ", ".join(avail[:40]) or "无"))
    if row["type"] not in SKETCH_TYPES:
        raise sw_com.SwError("BAD_REQUEST：%s 不是草图（类型 %s）" % (row["name"], row["type"]))
    try:
        sketch = sw_com._value(row["feat"], "GetSpecificFeature2")
        segs = list(sw_com._value(sketch, "GetSketchSegments") or [])
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("COM_NULL：读不到草图图元（%s: %s）" % (type(exc).__name__, exc)) from exc

    out_segs = []
    xs, ys = [], []
    total = 0.0
    n_construction = 0
    for seg in segs:
        item = {}
        try:
            s, e = sw_com._seg_endpoints_mm(seg)
            item["from"] = [round(s[0], 3), round(s[1], 3)]
            item["to"] = [round(e[0], 3), round(e[1], 3)]
            xs += [s[0], e[0]]
            ys += [s[1], e[1]]
        except Exception:  # noqa: BLE001
            pass
        try:
            ln = float(sw_com._value(seg, "GetLength")) * 1000.0
            item["lengthMm"] = round(ln, 4)
            total += ln
        except Exception:  # noqa: BLE001
            pass
        try:
            item["construction"] = bool(sw_com._value(seg, "ConstructionGeometry"))
        except Exception:  # noqa: BLE001
            item["construction"] = None
        if item.get("construction"):
            n_construction += 1
        try:
            item["rawType"] = int(sw_com._value(seg, "GetType"))
        except Exception:  # noqa: BLE001
            pass
        radius = None
        try:
            radius = float(sw_com._value(seg, "GetRadius")) * 1000.0
        except Exception:  # noqa: BLE001
            radius = None
        if radius is not None:
            is_circle = None
            try:
                is_circle = bool(sw_com._value(seg, "IsCircle"))
            except Exception:  # noqa: BLE001
                is_circle = None
            # 整圆的起/终点重合、弧不重合：用弧长≈2πR 再兜一层
            ln = item.get("lengthMm")
            if is_circle is None and ln is not None:
                is_circle = abs(ln - 2 * 3.141592653589793 * radius) < 0.05
            item["kind"] = "circle" if is_circle else "arc"
            item["radiusMm"] = round(radius, 4)
            try:
                item["centerMm"] = _point_mm(sw_com._value(seg, "GetCenterPoint2"))
            except Exception:  # noqa: BLE001
                item["centerMm"] = None
            # 圆弧只按端点算 bbox 会缩水（整圆起=终），用 圆心±R 补全
            cm = item.get("centerMm")
            if cm:
                xs += [cm[0] - radius, cm[0] + radius]
                ys += [cm[1] - radius, cm[1] + radius]
        else:
            item["kind"] = "line" if "rawType" in item else "other"
        out_segs.append(item)

    result = {
        "name": row["name"],
        "type": row["type"],
        "segmentCount": len(out_segs),
        "constructionCount": n_construction,
        "lengthMm": round(total, 4),
        "coordNote": "坐标是草图局部 mm（未做 ModelToSketch 反变换）",
        "segments": out_segs,
    }
    # 2026-12-24：约束状态 / 几何关系 / 尺寸清单（只读回读）
    result.update(_sketch_status_info(sketch))
    result.update(_sketch_relations_info(sketch))
    result.update(_sketch_dimensions_info(row["feat"]))
    result["statusNote"] = (
        "constrainedStatus 为当前内存中草图的实时回读，未保存也未重开文档；"
        "如需落盘复核，请先保存并重新打开后再调用 sketch_info。"
    )
    if xs:
        result["bboxMm"] = [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)]
    cl = [s for s in out_segs if s.get("construction")]
    if cl:
        result["centerlines"] = [{"from": s.get("from"), "to": s.get("to")} for s in cl]
    return result


# ------------------------------------------------------------ op：特征/草图改名（备注）

_BAD_NAME_CHARS = set('/\\:?*"<>|')


def _safe_name_hint(name):
    """把非法字符换成 '-'，给 feat_rename 的报错附一个可直接抄的安全名。"""
    return "".join("-" if ch in _BAD_NAME_CHARS else ch for ch in name.strip()).strip("-")


@op
def feat_rename(args):
    """按名重命名顶层特征/草图（给特征树写可读备注名，如 `S02_拉伸_下段圆柱Ø51×19`）。

    args:
      doc      必填（feat_ 前缀走 doc_guard）
      renames  [{"from":"草图1","to":"S02_草_下段圆柱Ø51"}, ...] 或 {"草图1":"S02_..."}
      dry_run  true 只校验不写

    规则：
      · from 必须是顶层特征名（FeatureManager.GetFeatures(True)），找不到整单拒绝（NOT_FOUND）；
      · to 非空、不含 / \\ : ? * " < > |、不与其它顶层名或本单其它目标重名（BAD_REQUEST，并附安全名建议）；
      · 写 `Feature.Name = 新名` 后立刻回读核对；任何一条没改成 → RENAME_FAILED；
      · 只改名不动几何：返回 特征数 / 体积 前后对比。
    """
    doc = _target_doc(_sw(args), args)
    raw = args.get("renames")
    pairs = []
    if isinstance(raw, dict):
        pairs = [(str(k), str(v)) for k, v in raw.items()]
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                pairs.append((str(item.get("from") or ""), str(item.get("to") or "")))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                pairs.append((str(item[0]), str(item[1])))
    if not pairs:
        raise sw_com.SwError("BAD_REQUEST：feat_rename 需要 renames（[{from,to}] 或 {旧名:新名}）")
    dry = bool(args.get("dry_run", False))

    table = _top_features(doc)
    by_name = {row["name"]: row for row in table}
    existing = set(by_name)
    missing = [old for old, _ in pairs if old not in existing]
    if missing:
        raise sw_com.SwError("NOT_FOUND：顶层找不到 %s" % ", ".join(missing))
    bad = []
    targets = {}
    for old, new in pairs:
        new = new.strip()
        if not new or any(ch in _BAD_NAME_CHARS for ch in new):
            hint = _safe_name_hint(new)
            why = "空名或含非法字符 / \\ : ? * \" < > |"
            if hint and hint != new:
                why += "；建议→%s" % hint
            bad.append({"from": old, "to": new, "why": why})
            continue
        if new in targets.values():
            bad.append({"from": old, "to": new, "why": "本单内目标名重复"})
            continue
        if new != old and new in existing:
            bad.append({"from": old, "to": new, "why": "与现有特征重名"})
            continue
        targets[old] = new
    if bad:
        raise sw_com.SwError("BAD_REQUEST：改名参数不合法 %s"
                             % "; ".join("%s→%s(%s)" % (b["from"], b["to"], b["why"]) for b in bad))

    plan = [{"from": old, "to": new, "type": by_name[old]["type"]} for old, new in pairs if new != old]
    result = {"doc": _doc_title(doc), "dryRun": dry, "planned": plan,
              "renamed": [], "failed": [], "skipped": [old for old, new in pairs if new == old]}
    if dry or not plan:
        result["featureCountBefore"] = result["featureCountAfter"] = _feature_count(doc)
        return result

    cnt_before = _feature_count(doc)
    vol_before = _volume_mm3(doc)
    for item in plan:
        row = by_name[item["from"]]
        feat = row["feat"]
        err = None
        try:
            feat.Name = item["to"]
        except Exception as exc:  # noqa: BLE001
            err = "%s: %s" % (type(exc).__name__, exc)
        got = None
        try:
            got = str(sw_com._value(feat, "Name"))
        except Exception:  # noqa: BLE001
            pass
        if got != item["to"]:
            item["got"] = got
            item["error"] = err or "回读名不一致"
            result["failed"].append(item)
        else:
            result["renamed"].append(item)
    cnt_after = _feature_count(doc)
    vol_after = _volume_mm3(doc)
    result["featureCountBefore"] = cnt_before
    result["featureCountAfter"] = cnt_after
    result["volumeBeforeMm3"] = vol_before
    result["volumeAfterMm3"] = vol_after
    if vol_before is not None and vol_after is not None:
        result["volumeDeltaMm3"] = round(vol_after - vol_before, 4)
    if result["failed"]:
        raise sw_com.SwError(
            "RENAME_FAILED：%s" % "; ".join("%s→%s(%s)" % (f["from"], f["to"], f.get("error"))
                                             for f in result["failed"]))
    return result