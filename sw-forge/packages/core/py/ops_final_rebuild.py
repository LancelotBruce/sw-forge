# -*- coding: utf-8 -*-
"""T58 定稿重建（final_rebuild）草稿 v2。

把第一版探索性草稿瘦身为定稿：草稿只提供最终几何，不继承原特征树；
流程固定为 plan -> freeze（对图冻结）-> rebuild（临时文档）-> verify -> apply，
失败时用 rollback 恢复草稿备份。当前仍是草稿实现：

  plan    可用：只读读取最终几何基线、拓扑签名、元数据/下游引用与树质量，
          输出带摘要和文件 sha256 绑定的方案 JSON；要求源草稿已保存且干净；
          M2 同时在 plan.recognition 里产出规则识别结果（棱柱/同轴台阶回转体）；
  freeze  可用：记录工程图引用、关键尺寸账本和人工对图确认，冻结方案；
          存在外部引用/潜在下游文件时必须显式确认；
  facts   可用：只读导出当前文档 B-Rep 几何事实（面/环/有序边/邻接），
          用于离线检查轮廓与调试识别，不建特征、不改模型；
  rebuild 可用（M2 首版）：校验冻结方案与输出路径，按冻结方案的识别结果在
          临时零件文档发射草图/拉伸/切除/旋转，另存到 out 临时路径；识别未就绪
          或源草稿变化时拒绝，不伪造“重建成功”；复杂面型/多实体/沉孔等明确报
          UNSUPPORTED_*；
  verify  可用：按冻结方案容差做标量 + 拓扑签名 + 惯性 + 元数据 + 树质量校验，
          对识别就绪的方案追加 B-Rep 面覆盖率双向检查，报告绑定 planDigest/
          freezeDigest/候选取样文件 sha256；离线注入仅作诊断；
  apply   可用：校验报告摘要、方案/图纸/源件/候选件绑定后，写交易日志、备份源件、
          原子替换并保留回执；有待处理交易时拒绝叠加覆盖；
  rollback 可用：按交易日志把备份原子恢复回目标，默认拒绝覆盖替换后的新改动；
  cleanup 可用：apply 后对目标跑 verify_delivery 通过，带匹配的回执收口，
          删除或归档草稿备份与交易日志，工作目录只留定稿一份。

设计约束（详见 docs/skills/sw-forge/references/final-rebuild.md）：
  · 不把草稿特征树当作重建输入，参考特征只作对照；
  · 草稿未对图确认、基线不完整、源件/图纸/候选被改动、校验不通过时拒绝 apply；
  · 首版只面向规则零件，复杂曲面/放样/扫描后续再做。
"""

import hashlib
import io
import json
import os
import re
import shutil
import time

import sw_com
from doc_helpers import _solid_count, make_op_registry
from sw_forge_runtime import _sw, _target_doc

OPS, op = make_op_registry()

SCHEMA_PLAN = "sw-forge.final-rebuild-plan.v2"
SCHEMA_VERIFY = "sw-forge.final-rebuild-verify.v2"
SCHEMA_APPLY = "sw-forge.final-rebuild-apply.v2"
SCHEMA_FREEZE = "sw-forge.final-rebuild-freeze.v1"
SCHEMA_TXN = "sw-forge.final-rebuild-txn.v1"
SCHEMA_ROLLBACK = "sw-forge.final-rebuild-rollback.v1"
SCHEMA_CLEANUP = "sw-forge.final-rebuild-cleanup.v1"

DEFAULT_SCOPE = [
    "extrude", "revolve", "cut", "hole", "fillet", "chamfer",
    "shell", "draft", "pattern", "mirror",
]
DEFAULT_TOLERANCES = {
    "volumePct": 0.1,
    "surfaceAreaPct": 0.1,
    "massPct": 0.1,
    "bboxMm": 0.05,
    "centerMm": 0.05,
    "inertiaPct": 0.5,
    "radiiMm": 0.05,
    "axisGroupMm": 0.5,
    "axisAngleDeg": 0.5,
}
REQUIRED_METRICS = (
    "solidCount", "volumeMm3", "surfaceAreaMm2", "massKg",
    "bboxMm", "centerMm", "faceCount", "edgeCount",
    "inertiaKgMm2", "topologySignature", "metadata", "treeQuality",
)
_ALLOWED_EXT = (".sldprt",)
_BACKUP_SUFFIX = ".before-final-rebuild.bak"
_TXN_SUFFIX = ".final-rebuild-txn.json"


def _fail(code, message):
    raise sw_com.SwError("%s：%s" % (code, message))


def _get(args, *keys, default=None):
    for key in keys:
        if key in args and args.get(key) is not None:
            return args.get(key)
    return default


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n", ""):
        return False
    return default


def _as_number(value, default, name, minimum=None):
    if value in (None, ""):
        return float(default)
    try:
        num = float(value)
    except (TypeError, ValueError):
        _fail("BAD_REQUEST", "%s 必须是数字，收到 %r" % (name, value))
    if num != num or num in (float("inf"), float("-inf")):
        _fail("BAD_REQUEST", "%s 必须是有限数字" % name)
    if minimum is not None and num < minimum:
        _fail("BAD_REQUEST", "%s 不能小于 %s，收到 %s" % (name, minimum, num))
    return num


def _normalize_scope(raw):
    if raw in (None, ""):
        items = list(DEFAULT_SCOPE)
    elif isinstance(raw, str):
        items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(part).strip().lower() for part in raw if str(part).strip()]
    else:
        _fail("BAD_REQUEST", "featureScope 必须是字符串数组或逗号分隔字符串")
    if not items:
        _fail("BAD_REQUEST", "featureScope 不能为空")
    seen = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


def normalize_tolerances(raw=None):
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, default in DEFAULT_TOLERANCES.items():
        out[key] = _as_number(raw.get(key), default, "tolerances.%s" % key, minimum=0.0)
    return out


def _sha256(path):
    h = hashlib.sha256()
    with io.open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_receipt(path):
    out = {"path": os.path.abspath(path)}
    try:
        st = os.stat(path)
        out["bytes"] = st.st_size
        out["mtime"] = int(st.st_mtime)
        out["sha256"] = _sha256(path)
    except OSError as exc:
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
    return out


def _json_safe(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return str(value)


def _canonical_json(value):
    return json.dumps(_json_safe(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _digest_obj(value):
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _write_json(path, payload):
    path = os.path.abspath(os.path.expanduser(str(path)))
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(_json_safe(payload), fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    return path


def _read_json(path):
    with io.open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def compute_plan_digest(plan):
    """方案内容摘要：排除 planDigest 和可追加的 drawingGate，冻结后保持稳定。"""
    payload = {k: v for k, v in (plan or {}).items()
               if k not in ("planDigest", "drawingGate")}
    return _digest_obj(payload)


def compute_freeze_digest(freeze):
    payload = {k: v for k, v in (freeze or {}).items() if k != "freezeDigest"}
    return _digest_obj(payload)


def metadata_digest(metadata):
    core = {k: v for k, v in (metadata or {}).items() if k != "digest"}
    return _digest_obj(core)


def _bbox_from_snapshot(snapshot):
    if not isinstance(snapshot, dict):
        return None
    box = snapshot.get("tightBboxMm") or snapshot.get("bbox")
    if not isinstance(box, dict):
        return None
    out = {}
    for key in ("min_mm", "max_mm", "size_mm"):
        val = box.get(key)
        if isinstance(val, (list, tuple)) and len(val) == 3:
            try:
                out[key] = [float(v) for v in val]
            except (TypeError, ValueError):
                pass
    if not out:
        for key in ("xmin", "ymin", "zmin", "xmax", "ymax", "zmax"):
            if key in box:
                out[key] = box[key]
    if "min_mm" in out and "max_mm" in out and "size_mm" not in out:
        out["size_mm"] = [out["max_mm"][i] - out["min_mm"][i] for i in range(3)]
    elif "min_mm" in out and "size_mm" in out and "max_mm" not in out:
        out["max_mm"] = [out["min_mm"][i] + out["size_mm"][i] for i in range(3)]
    return out or None


def _first(mapping, *keys):
    for key in keys:
        if key in mapping and mapping.get(key) is not None:
            return mapping.get(key)
    return None


def _num_or_none(value):
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def _int_or_none(value):
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _vec3_or_none(value):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        out = [float(v) for v in value]
    except (TypeError, ValueError):
        return None
    if any(v != v or v in (float("inf"), float("-inf")) for v in out):
        return None
    return out


def _matrix3_or_none(value):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    rows = []
    for row in value:
        vec = _vec3_or_none(row)
        if vec is None:
            return None
        rows.append(vec)
    return rows


def _max_abs_delta(a, b):
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return None
    if len(a) != 3 or len(b) != 3:
        return None
    try:
        return max(abs(float(a[i]) - float(b[i])) for i in range(3))
    except (TypeError, ValueError):
        return None


def _vec_distance(a, b):
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return None
    if len(a) != 3 or len(b) != 3:
        return None
    try:
        return sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)) ** 0.5
    except (TypeError, ValueError):
        return None


def _pct_delta(source, candidate):
    if source is None or candidate is None:
        return None
    if abs(source) < 1e-12:
        return 0.0 if abs(candidate) < 1e-12 else None
    return abs(candidate - source) / abs(source) * 100.0


def _bbox_max_delta(a, b):
    if not isinstance(a, dict) or not isinstance(b, dict):
        return None
    deltas = []
    for key in ("min_mm", "max_mm", "size_mm"):
        d = _max_abs_delta(a.get(key), b.get(key))
        if d is not None:
            deltas.append(d)
    if not deltas:
        return None
    return max(deltas)


def _check_item(name, ok, detail, source=None, candidate=None, delta=None, limit=None):
    return {
        "name": name,
        "ok": bool(ok),
        "detail": detail,
        "source": source,
        "candidate": candidate,
        "delta": delta,
        "limit": limit,
    }


def _canonical_dir(vec):
    """轴方向规范化：首个非零分量取正，避免同一根轴因方向翻转被判不一致。"""
    vals = [round(float(v), 4) for v in vec]
    for v in vals:
        if abs(v) > 1e-9:
            if v < 0:
                vals = [-x for x in vals]
            break
    return [0.0 if abs(v) < 1e-12 else v for v in vals]


def _round_num_list(values, digits=3):
    out = []
    if not isinstance(values, (list, tuple)):
        return out
    for value in values:
        num = _num_or_none(value)
        if num is not None:
            out.append(round(num, digits) + 0.0)
    return sorted(out)


def topology_signature(topology):
    """把 geometry_diag 结果收敛成可容差比较的拓扑/孔轴签名。

    仅作为几何验证的补充，不替代 volume/area/bbox；缺 diag 返回 None，
    调用方必须判失败，不能把未扫描当通过。
    """
    if not isinstance(topology, dict) or topology.get("ok") is not True:
        return None
    kinds = ("plane", "cylinder", "cone", "sphere", "torus", "freeform")
    raw_types = topology.get("face_types") if isinstance(topology.get("face_types"), dict) else {}
    raw_areas = topology.get("area_mm2") if isinstance(topology.get("area_mm2"), dict) else {}
    face_types = {}
    area_by_type = {}
    for kind in kinds:
        face_types[kind] = int(_int_or_none(raw_types.get(kind)) or 0)
        area_by_type[kind] = round(_num_or_none(raw_areas.get(kind)) or 0.0, 3)
    axis_groups = []
    raw_groups = topology.get("axis_groups")
    if isinstance(raw_groups, list):
        for group in raw_groups:
            if not isinstance(group, dict):
                continue
            direction = _vec3_or_none(group.get("direction"))
            origin = _vec3_or_none(group.get("origin_mm"))
            if direction is None or origin is None:
                continue
            axis_groups.append({
                "direction": _canonical_dir(direction),
                "origin_mm": [round(v, 3) + 0.0 for v in origin],
                "count": int(_int_or_none(group.get("count")) or 0),
                "radii_mm": _round_num_list(group.get("radii_mm"), 3),
            })
    axis_groups.sort(key=lambda g: _canonical_json(g))
    return {
        "faceTypes": face_types,
        "areaByTypeMm2": area_by_type,
        "cylinderRadiiMm": _round_num_list(topology.get("cylinder_radii_mm"), 3),
        "coneRadiiMm": _round_num_list(topology.get("cone_radii_mm"), 3),
        "torusMajorRadiiMm": _round_num_list(topology.get("torus_major_radii_mm"), 3),
        "torusMinorRadiiMm": _round_num_list(topology.get("torus_minor_radii_mm"), 3),
        "vertexCount": _int_or_none(topology.get("vertex_count")),
        "innerLoops": _int_or_none(topology.get("inner_loops")),
        "outerLoops": _int_or_none(topology.get("outer_loops")),
        "axisGroups": axis_groups,
    }


def metrics_from_snapshot(snapshot, solid_count=None, topology=None,
                          metadata=None, tree_quality=None):
    """把 SW 几何/元数据快照收敛成定稿重建比较口径。缺项保持 None，不猜数。"""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    topo = topology if isinstance(topology, dict) else {}
    solid = solid_count if solid_count is not None else snapshot.get("solidCount")
    if solid is None:
        solid = snapshot.get("solid_count")
    sig = snapshot.get("topologySignature") if isinstance(snapshot.get("topologySignature"), dict) else None
    if sig is None:
        sig = topology_signature(topo)
    meta = metadata if isinstance(metadata, dict) else snapshot.get("metadata")
    treeq = tree_quality if isinstance(tree_quality, dict) else snapshot.get("treeQuality")
    inertia = snapshot.get("inertiaKgMm2")
    if inertia is None:
        inertia = snapshot.get("moment_of_inertia_kg_mm2")
    return {
        "solidCount": _int_or_none(solid),
        "volumeMm3": _num_or_none(_first(snapshot, "volumeMm3", "volume_mm3")),
        "surfaceAreaMm2": _num_or_none(_first(snapshot, "surfaceAreaMm2", "surface_area_mm2")),
        "massKg": _num_or_none(_first(snapshot, "massKg", "mass_kg")),
        "centerMm": _vec3_or_none(_first(snapshot, "centerMm", "center_mm")),
        "bboxMm": snapshot.get("bboxMm") if isinstance(snapshot.get("bboxMm"), dict)
        else _bbox_from_snapshot(snapshot),
        "faceCount": _int_or_none(topo.get("face_count", snapshot.get("faceCount"))),
        "edgeCount": _int_or_none(topo.get("edge_count", snapshot.get("edgeCount"))),
        "inertiaKgMm2": _matrix3_or_none(inertia),
        "topologySignature": sig,
        "metadata": meta if isinstance(meta, dict) else None,
        "treeQuality": treeq if isinstance(treeq, dict) else None,
    }


def required_metrics_missing(metrics):
    metrics = metrics if isinstance(metrics, dict) else {}
    missing = []
    for key in REQUIRED_METRICS:
        val = metrics.get(key)
        if key == "solidCount":
            ok = _int_or_none(val) is not None
        elif key in ("volumeMm3", "surfaceAreaMm2", "massKg"):
            ok = _num_or_none(val) is not None
        elif key == "centerMm":
            ok = _vec3_or_none(val) is not None
        elif key == "bboxMm":
            box = val if isinstance(val, dict) else {}
            ok = all(
                isinstance(box.get(k), (list, tuple)) and len(box.get(k)) == 3
                for k in ("min_mm", "max_mm", "size_mm")
            )
        elif key in ("faceCount", "edgeCount"):
            ok = _int_or_none(val) is not None
        elif key == "inertiaKgMm2":
            ok = _matrix3_or_none(val) is not None
        elif key == "topologySignature":
            ok = isinstance(val, dict) and bool(val.get("faceTypes")) \
                and val.get("vertexCount") is not None
        elif key == "metadata":
            ok = isinstance(val, dict) and bool(val.get("digest")) \
                and not val.get("errors")
        elif key == "treeQuality":
            ok = isinstance(val, dict) and _int_or_none(val.get("featureCount")) is not None
        else:
            ok = val is not None
        if not ok:
            missing.append(key)
    return missing


def _semantic_feature_counts(features):
    counts = {"holeWizard": 0, "cosmeticThread": 0, "thread": 0}
    for item in features if isinstance(features, list) else []:
        if not isinstance(item, dict):
            continue
        tp = str(item.get("type") or item.get("typeName") or "").lower()
        if "holewzd" in tp or "holewizard" in tp or ("hole" in tp and "wizard" in tp):
            counts["holeWizard"] += 1
        elif "cosmeticthread" in tp:
            counts["cosmeticThread"] += 1
        elif "thread" in tp and "cosmetic" not in tp:
            counts["thread"] += 1
    return counts


def _read_equation_count(doc):
    errors = []
    try:
        raw = sw_com._value(doc, "GetEquations")
        if raw is not None:
            if isinstance(raw, str):
                return (1 if raw.strip() else 0), None
            return len(list(raw)), None
    except Exception as exc:  # noqa: BLE001
        errors.append("GetEquations: %s: %s" % (type(exc).__name__, exc))
    try:
        mgr = sw_com._value(doc, "GetEquationMgr")
        if mgr is not None:
            try:
                count = sw_com._value(mgr, "GetCount")
            except Exception:  # noqa: BLE001
                count = sw_com._value(mgr, "Count")
            if count is not None:
                return int(count), None
    except Exception as exc:  # noqa: BLE001
        errors.append("GetEquationMgr: %s: %s" % (type(exc).__name__, exc))
    return None, "；".join(errors[:2]) or "方程式计数接口不可用"


def _read_custom_properties(doc, configurations):
    errors = []
    out = {"global": [], "perConfig": {}}

    def _read_one(config):
        cpm = sw_com.custom_props_manager(doc, config)
        rows = sw_com.custom_props_list(cpm) or []
        norm = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "")
            if not name:
                continue
            norm.append({
                "name": name,
                "type": _int_or_none(row.get("type")),
                "value": str(row.get("value") if row.get("value") is not None else ""),
            })
        norm.sort(key=lambda item: (item["name"], item["value"]))
        return norm

    try:
        out["global"] = _read_one("")
    except Exception as exc:  # noqa: BLE001
        errors.append("全局自定义属性: %s: %s" % (type(exc).__name__, exc))
    for cfg in configurations:
        try:
            out["perConfig"][str(cfg)] = _read_one(str(cfg))
        except Exception as exc:  # noqa: BLE001
            errors.append("配置 %s 自定义属性: %s: %s" % (cfg, type(exc).__name__, exc))
    return out, errors


def metadata_snapshot(doc, summary=None, features=None):
    """记录与几何无关但定稿必须保留的元数据：配置/单位/材质/自定义属性/语义特征。"""
    summary = summary if isinstance(summary, dict) else (_safe_call(lambda: sw_com.doc_summary(doc), {}) or {})
    features = features if isinstance(features, list) else (_safe_call(lambda: sw_com.list_features(doc), []) or [])
    errors = []
    configurations = summary.get("configurations")
    if isinstance(configurations, (list, tuple)):
        configurations = sorted(str(x) for x in configurations if str(x))
    else:
        configurations = []
        errors.append("读不到配置列表")
    material = summary.get("material")
    material_norm = None
    if isinstance(material, dict):
        material_norm = {
            "material": str(material.get("material") or ""),
            "materialId": str(material.get("materialId") or ""),
            "assigned": bool(material.get("assigned")),
        }
    else:
        errors.append("读不到材料信息")
    units = summary.get("units")
    if not isinstance(units, dict) or not units:
        errors.append("读不到文档单位")
        units = units if units is not None else None
    props, prop_errors = _read_custom_properties(doc, configurations)
    errors.extend(prop_errors)
    eq_count, eq_note = _read_equation_count(doc)
    out = {
        "configuration": summary.get("configuration"),
        "configurations": configurations,
        "units": _json_safe(units),
        "material": material_norm,
        "customProperties": props,
        "semanticFeatures": _semantic_feature_counts(features),
        "equationCount": eq_count,
        "errors": errors,
    }
    if eq_note:
        out["equationNote"] = eq_note
    out["digest"] = metadata_digest(out)
    return out


def tree_quality_snapshot(features, hygiene, rebuild_errors=None, needs_rebuild=None):
    hygiene = hygiene if isinstance(hygiene, dict) else {}
    return {
        "featureCount": len(features) if isinstance(features, list) else None,
        "sketchCount": _int_or_none(hygiene.get("sketchCount")),
        "customPlaneCount": _int_or_none(hygiene.get("customPlaneCount")),
        "orphanSketchCount": _int_or_none(hygiene.get("orphanSketchCount")),
        "unusedReferenceGeometryCount": _int_or_none(hygiene.get("unusedReferenceGeometryCount")),
        "blockingIssueCount": _int_or_none(hygiene.get("blockingIssueCount")),
        "structuralIssueCount": _int_or_none(hygiene.get("structuralIssueCount")),
        "hygieneStatus": hygiene.get("status"),
        "rebuildRequired": bool((hygiene.get("rebuildList") or {}).get("required"))
        if isinstance(hygiene.get("rebuildList"), dict) else None,
        "rebuildErrors": _int_or_none(rebuild_errors),
        "needsRebuild": needs_rebuild if isinstance(needs_rebuild, bool) else None,
    }


def _read_rebuild_errors(doc):
    ext = _safe_call(lambda: doc.Extension)
    val = _safe_call(lambda: sw_com._value(ext, "GetWhatsWrongCount"))
    return _int_or_none(val)


def _compare_radii(name, source_vals, candidate_vals, limit, label):
    s_vals = _round_num_list(source_vals, 3)
    c_vals = _round_num_list(candidate_vals, 3)
    if not s_vals and not c_vals:
        return _check_item(name, True, "%s列表均为空" % label, s_vals, c_vals, 0.0, limit)
    if len(s_vals) != len(c_vals):
        return _check_item(name, False, "%s数量不一致" % label, s_vals, c_vals, None, limit)
    delta = max((abs(a - b) for a, b in zip(s_vals, c_vals)), default=0.0)
    return _check_item(name, delta <= limit, "%s最大偏差不能超过 %s mm" % (label, limit),
                       s_vals, c_vals, delta, limit)


def compare_topology_signature(source_sig, candidate_sig, tolerances=None):
    tol = normalize_tolerances(tolerances)
    checks = []
    if not isinstance(source_sig, dict) or not isinstance(candidate_sig, dict):
        return [_check_item("topologySignature", False, "缺少拓扑签名，不能确认孔位/轴组/面型分布",
                            bool(source_sig), bool(candidate_sig), None, None)]
    s_types = source_sig.get("faceTypes") if isinstance(source_sig.get("faceTypes"), dict) else {}
    c_types = candidate_sig.get("faceTypes") if isinstance(candidate_sig.get("faceTypes"), dict) else {}
    type_bad = []
    for kind in sorted(set(s_types) | set(c_types)):
        if int(_int_or_none(s_types.get(kind)) or 0) != int(_int_or_none(c_types.get(kind)) or 0):
            type_bad.append("%s:%s→%s" % (kind, s_types.get(kind), c_types.get(kind)))
    checks.append(_check_item(
        "faceTypes", not type_bad,
        "平面/柱面/锥面/球面/环面/自由曲面计数必须一致",
        s_types, c_types, len(type_bad),
        0,
    ))
    s_areas = source_sig.get("areaByTypeMm2") if isinstance(source_sig.get("areaByTypeMm2"), dict) else {}
    c_areas = candidate_sig.get("areaByTypeMm2") if isinstance(candidate_sig.get("areaByTypeMm2"), dict) else {}
    area_bad = []
    worst_area = 0.0
    for kind in sorted(set(s_areas) | set(c_areas)):
        s_val = _num_or_none(s_areas.get(kind)) or 0.0
        c_val = _num_or_none(c_areas.get(kind)) or 0.0
        abs_delta = abs(c_val - s_val)
        if abs_delta <= 0.01:
            continue
        pct = _pct_delta(s_val, c_val)
        if pct is None:
            area_bad.append("%s:%s→%s" % (kind, s_val, c_val))
            worst_area = 100.0
        else:
            worst_area = max(worst_area, pct)
            if pct > tol["surfaceAreaPct"]:
                area_bad.append("%s:%.3g%%" % (kind, pct))
    checks.append(_check_item(
        "areaByTypeMm2", not area_bad,
        "各面型面积相对偏差不能超过 %s%%" % tol["surfaceAreaPct"],
        s_areas, c_areas, round(worst_area, 6), tol["surfaceAreaPct"],
    ))
    for key, label in (
        ("cylinderRadiiMm", "柱面半径"),
        ("coneRadiiMm", "锥面半径"),
        ("torusMajorRadiiMm", "环面主半径"),
        ("torusMinorRadiiMm", "环面次半径"),
    ):
        checks.append(_compare_radii(key, source_sig.get(key), candidate_sig.get(key),
                                     tol["radiiMm"], label))
    # 顶点/环数属于结构计数，缺失直接判失败。
    for key, label in (("vertexCount", "顶点数"), ("innerLoops", "平面内环/孔口数"),
                       ("outerLoops", "外环数")):
        s_val = _int_or_none(source_sig.get(key))
        c_val = _int_or_none(candidate_sig.get(key))
        checks.append(_check_item(
            key, s_val is not None and c_val is not None and s_val == c_val,
            "%s必须一致（缺指标判失败）" % label, s_val, c_val,
            None if s_val is None or c_val is None else abs(c_val - s_val), 0,
        ))
    s_groups = source_sig.get("axisGroups") if isinstance(source_sig.get("axisGroups"), list) else []
    c_groups = candidate_sig.get("axisGroups") if isinstance(candidate_sig.get("axisGroups"), list) else []
    group_bad = []
    if len(s_groups) != len(c_groups):
        group_bad.append("轴组数量 %d→%d" % (len(s_groups), len(c_groups)))
    else:
        for idx, (sg, cg) in enumerate(zip(s_groups, c_groups)):
            if not isinstance(sg, dict) or not isinstance(cg, dict):
                group_bad.append("#%d 非对象" % idx)
                continue
            if _int_or_none(sg.get("count")) != _int_or_none(cg.get("count")):
                group_bad.append("#%d 面数 %s→%s" % (idx, sg.get("count"), cg.get("count")))
            origin_delta = _vec_distance(sg.get("origin_mm"), cg.get("origin_mm"))
            if origin_delta is None or origin_delta > tol["axisGroupMm"]:
                group_bad.append("#%d 轴位置偏移 %s mm" % (idx, origin_delta))
            sd = _vec3_or_none(sg.get("direction"))
            cd = _vec3_or_none(cg.get("direction"))
            angle = None
            if sd is not None and cd is not None:
                s_norm = sum(v * v for v in sd) ** 0.5
                c_norm = sum(v * v for v in cd) ** 0.5
                if s_norm > 1e-9 and c_norm > 1e-9:
                    dot = sum(sd[i] * cd[i] for i in range(3)) / (s_norm * c_norm)
                    dot = max(-1.0, min(1.0, dot))
                    import math
                    angle = math.degrees(math.acos(dot))
            if angle is None or angle > tol["axisAngleDeg"]:
                group_bad.append("#%d 轴方向夹角 %s°" % (idx, angle))
            radii = _compare_radii("#%d-radii" % idx, sg.get("radii_mm"), cg.get("radii_mm"),
                                   tol["radiiMm"], "轴组半径")
            if not radii["ok"]:
                group_bad.append("#%d 半径不一致" % idx)
    checks.append(_check_item(
        "axisGroups", not group_bad,
        "柱/锥面共轴分组、轴位置/方向/半径必须一致（孔位翻转/偏移会在此失败）",
        s_groups, c_groups, len(group_bad), 0,
    ))
    return checks


_MODEL_LINK_PROP_RE = re.compile(
    r'^"?(SW-[A-Za-z0-9_]+)@.*\.(?:SLDPRT|SLDASM|SLDDRW)"?$', re.IGNORECASE)


def _normalize_custom_property_value(value):
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    match = _MODEL_LINK_PROP_RE.match(text)
    if match:
        # 质量/材料等系统链接值会嵌入源/候选各自文件名；定稿比对应看链接语义而非文件名。
        return '"%s@<model>"' % match.group(1).lower()
    return text


def _normalize_custom_property_rows(rows):
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        value = _normalize_custom_property_value(row.get("value"))
        if not name or not value:
            # 模板自带空白占位属性（""/" "）不是语义属性，允许源/候选读取差异。
            continue
        out.append({"name": name, "type": _int_or_none(row.get("type")), "value": value})
    out.sort(key=lambda item: (item["name"], str(item.get("type")), item["value"]))
    return out


def normalize_custom_properties(props):
    if not isinstance(props, dict):
        return None
    per_cfg = {}
    raw_per = props.get("perConfig") if isinstance(props.get("perConfig"), dict) else {}
    for cfg, rows in raw_per.items():
        normalized = _normalize_custom_property_rows(rows)
        if normalized:
            per_cfg[str(cfg)] = normalized
    return {
        "global": _normalize_custom_property_rows(props.get("global")),
        "perConfig": per_cfg,
    }


def compare_metadata(source_meta, candidate_meta):
    checks = []
    if not isinstance(source_meta, dict) or not isinstance(candidate_meta, dict):
        return [_check_item("metadata", False, "缺少元数据快照，定稿不能确认材质/配置/属性保留",
                            bool(source_meta), bool(candidate_meta), None, None)]
    digest_bad = []
    for label, meta in (("source", source_meta), ("candidate", candidate_meta)):
        expected = meta.get("digest")
        if expected and metadata_digest(meta) != expected:
            digest_bad.append(label)
    checks.append(_check_item(
        "metadata.digest", not digest_bad,
        "元数据快照摘要必须与内容一致（防注入/改动）",
        source_meta.get("digest"), candidate_meta.get("digest"),
        digest_bad, None,
    ))
    if source_meta.get("errors") or candidate_meta.get("errors"):
        checks.append(_check_item(
            "metadataScan", False, "元数据扫描有错误，不能放行",
            source_meta.get("errors"), candidate_meta.get("errors"),
            None, None,
        ))
    checks.append(_check_item(
        "metadata.configuration",
        source_meta.get("configuration") == candidate_meta.get("configuration")
        and source_meta.get("configuration") not in (None, ""),
        "活动配置必须一致且可读",
        source_meta.get("configuration"), candidate_meta.get("configuration"),
        None, None,
    ))
    checks.append(_check_item(
        "metadata.configurations",
        sorted(source_meta.get("configurations") or []) == sorted(candidate_meta.get("configurations") or [])
        and bool(source_meta.get("configurations")),
        "配置清单必须一致",
        source_meta.get("configurations"), candidate_meta.get("configurations"),
        None, None,
    ))
    s_units = source_meta.get("units")
    c_units = candidate_meta.get("units")
    units_ok = isinstance(s_units, dict) and isinstance(c_units, dict) \
        and _digest_obj(s_units) == _digest_obj(c_units)
    checks.append(_check_item(
        "metadata.units", units_ok, "单位设置必须一致",
        s_units, c_units, None, None,
    ))
    s_mat = source_meta.get("material") if isinstance(source_meta.get("material"), dict) else {}
    c_mat = candidate_meta.get("material") if isinstance(candidate_meta.get("material"), dict) else {}
    mat_ok = bool(s_mat) and bool(c_mat) \
        and str(s_mat.get("materialId") or s_mat.get("material") or "") \
        == str(c_mat.get("materialId") or c_mat.get("material") or "") \
        and str(s_mat.get("material") or "") == str(c_mat.get("material") or "")
    checks.append(_check_item(
        "metadata.material", mat_ok, "材料必须保留（材质变化会导致质量/密度/工程图标注漂移）",
        s_mat, c_mat, None, None,
    ))
    s_props = source_meta.get("customProperties")
    c_props = candidate_meta.get("customProperties")
    s_props_norm = normalize_custom_properties(s_props) if isinstance(s_props, dict) else None
    c_props_norm = normalize_custom_properties(c_props) if isinstance(c_props, dict) else None
    props_ok = s_props_norm is not None and c_props_norm is not None \
        and _digest_obj(s_props_norm) == _digest_obj(c_props_norm)
    checks.append(_check_item(
        "metadata.customProperties", props_ok,
        "全局/配置自定义属性名称、类型与值必须一致（忽略文件名链接值差异与空白模板占位）",
        _digest_obj(s_props_norm) if s_props_norm is not None else None,
        _digest_obj(c_props_norm) if c_props_norm is not None else None,
        None, None,
    ))
    s_sem = source_meta.get("semanticFeatures") if isinstance(source_meta.get("semanticFeatures"), dict) else {}
    c_sem = candidate_meta.get("semanticFeatures") if isinstance(candidate_meta.get("semanticFeatures"), dict) else {}
    sem_bad = []
    for key in ("holeWizard", "cosmeticThread", "thread"):
        s_val = int(_int_or_none(s_sem.get(key)) or 0)
        c_val = int(_int_or_none(c_sem.get(key)) or 0)
        if c_val < s_val:
            sem_bad.append("%s:%d→%d" % (key, s_val, c_val))
    checks.append(_check_item(
        "metadata.semanticFeatures", not sem_bad,
        "异型孔/装饰螺纹/螺纹等语义特征不能少于草稿",
        s_sem, c_sem, sem_bad, None,
    ))
    s_eq = _int_or_none(source_meta.get("equationCount"))
    c_eq = _int_or_none(candidate_meta.get("equationCount"))
    if s_eq is None and c_eq is None:
        eq_ok = True
        eq_detail = "双方均未读到方程式计数（仅记录）"
    else:
        eq_ok = s_eq is not None and c_eq is not None and s_eq == c_eq
        eq_detail = "方程式数量必须一致"
    checks.append(_check_item(
        "metadata.equationCount", eq_ok, eq_detail, s_eq, c_eq,
        None if s_eq is None or c_eq is None else abs(c_eq - s_eq), 0,
    ))
    return checks


def compare_tree_quality(source_tq, candidate_tq):
    checks = []
    if not isinstance(source_tq, dict) or not isinstance(candidate_tq, dict):
        return [_check_item("treeQuality", False, "缺少树质量统计，不能确认定稿干净可编辑",
                            bool(source_tq), bool(candidate_tq), None, None)]
    rebuild_errors = _int_or_none(candidate_tq.get("rebuildErrors"))
    needs_rebuild = candidate_tq.get("needsRebuild")
    orphan = _int_or_none(candidate_tq.get("orphanSketchCount"))
    unused = _int_or_none(candidate_tq.get("unusedReferenceGeometryCount"))
    blocking = _int_or_none(candidate_tq.get("blockingIssueCount"))
    health_bad = []
    if rebuild_errors is None:
        health_bad.append("缺 rebuildErrors")
    elif rebuild_errors != 0:
        health_bad.append("rebuildErrors=%d" % rebuild_errors)
    if needs_rebuild is not False:
        health_bad.append("needsRebuild=%s" % needs_rebuild)
    if orphan is None:
        health_bad.append("缺 orphanSketchCount")
    elif orphan != 0:
        health_bad.append("orphanSketchCount=%d" % orphan)
    if unused is None:
        health_bad.append("缺 unusedReferenceGeometryCount")
    elif unused != 0:
        health_bad.append("unusedReferenceGeometryCount=%d" % unused)
    if blocking is None:
        health_bad.append("缺 blockingIssueCount")
    elif blocking != 0:
        health_bad.append("blockingIssueCount=%d" % blocking)
    if candidate_tq.get("hygieneStatus") == "error":
        health_bad.append("treeHygiene.status=error")
    checks.append(_check_item(
        "treeHealth", not health_bad,
        "定稿必须重建无错误、无待重建、无孤儿草图、无未引用参考几何、无阻塞树问题",
        None, candidate_tq, health_bad, None,
    ))
    lean_bad = []
    for key, label in (("featureCount", "特征总数"), ("sketchCount", "草图数"),
                       ("customPlaneCount", "自定义基准面数")):
        s_val = _int_or_none(source_tq.get(key))
        c_val = _int_or_none(candidate_tq.get(key))
        if s_val is None or c_val is None:
            lean_bad.append("%s 缺统计" % label)
        elif c_val > s_val:
            lean_bad.append("%s %d→%d" % (label, s_val, c_val))
    checks.append(_check_item(
        "treeLean", not lean_bad,
        "定稿特征/草图/自定义基准面数量不得多于草稿（瘦身重建）",
        {k: source_tq.get(k) for k in ("featureCount", "sketchCount", "customPlaneCount")},
        {k: candidate_tq.get(k) for k in ("featureCount", "sketchCount", "customPlaneCount")},
        lean_bad, None,
    ))
    return checks


def compare_metrics(source, candidate, tolerances=None):
    """比较重建基线与候选：标量 + 惯性 + 拓扑签名 + 元数据 + 树质量；缺指标判失败。"""
    source = source if isinstance(source, dict) else {}
    candidate = candidate if isinstance(candidate, dict) else {}
    tol = normalize_tolerances(tolerances)
    checks = []

    s_solid = _int_or_none(source.get("solidCount"))
    c_solid = _int_or_none(candidate.get("solidCount"))
    checks.append(_check_item(
        "solidCount",
        s_solid is not None and c_solid is not None and s_solid == c_solid,
        "实体数必须一致（缺指标判失败）",
        s_solid, c_solid,
        None if s_solid is None or c_solid is None else abs(c_solid - s_solid),
        0,
    ))

    for metric, tol_key, label in (
        ("volumeMm3", "volumePct", "体积"),
        ("surfaceAreaMm2", "surfaceAreaPct", "表面积"),
        ("massKg", "massPct", "质量"),
    ):
        s_val = _num_or_none(source.get(metric))
        c_val = _num_or_none(candidate.get(metric))
        delta = _pct_delta(s_val, c_val)
        limit = tol[tol_key]
        ok = delta is not None and delta <= limit
        checks.append(_check_item(
            metric, ok, "%s相对偏差不能超过 %s%%（缺指标判失败）" % (label, limit),
            s_val, c_val, delta, limit,
        ))

    s_box = source.get("bboxMm")
    c_box = candidate.get("bboxMm")
    box_delta = _bbox_max_delta(s_box, c_box)
    box_limit = tol["bboxMm"]
    checks.append(_check_item(
        "bboxMm", box_delta is not None and box_delta <= box_limit,
        "包围盒 min/max/size 最大偏差不能超过 %s mm" % box_limit,
        s_box, c_box, box_delta, box_limit,
    ))

    s_center = source.get("centerMm")
    c_center = candidate.get("centerMm")
    center_delta = _max_abs_delta(s_center, c_center)
    center_limit = tol["centerMm"]
    checks.append(_check_item(
        "centerMm", center_delta is not None and center_delta <= center_limit,
        "质心最大偏差不能超过 %s mm" % center_limit,
        s_center, c_center, center_delta, center_limit,
    ))

    s_inertia = _matrix3_or_none(source.get("inertiaKgMm2"))
    c_inertia = _matrix3_or_none(candidate.get("inertiaKgMm2"))
    if s_inertia is None or c_inertia is None:
        checks.append(_check_item(
            "inertiaKgMm2", False, "惯性张量缺失，不能放行",
            bool(s_inertia), bool(c_inertia), None, tol["inertiaPct"],
        ))
    else:
        scale = max(abs(v) for row in s_inertia for v in row)
        max_delta = max(abs(s_inertia[r][c] - c_inertia[r][c])
                        for r in range(3) for c in range(3))
        if scale <= 1e-9:
            delta_pct = 0.0 if max_delta <= 1e-6 else 100.0
        else:
            delta_pct = max_delta / scale * 100.0
        checks.append(_check_item(
            "inertiaKgMm2", delta_pct <= tol["inertiaPct"],
            "惯性张量最大元素偏差（相对最大主量）不能超过 %s%%" % tol["inertiaPct"],
            s_inertia, c_inertia, round(delta_pct, 6), tol["inertiaPct"],
        ))

    # 拓扑计数和签名均改为必需项：不再把“未扫描”当通过。
    for metric in ("faceCount", "edgeCount"):
        s_val = _int_or_none(source.get(metric))
        c_val = _int_or_none(candidate.get(metric))
        checks.append(_check_item(
            metric, s_val is not None and c_val is not None and s_val == c_val,
            "重建前后拓扑计数必须一致（缺拓扑统计判失败）",
            s_val, c_val,
            None if s_val is None or c_val is None else abs(c_val - s_val), 0,
        ))

    checks.extend(compare_topology_signature(
        source.get("topologySignature"), candidate.get("topologySignature"), tol))
    checks.extend(compare_metadata(source.get("metadata"), candidate.get("metadata")))
    checks.extend(compare_tree_quality(source.get("treeQuality"), candidate.get("treeQuality")))

    return {
        "schema": SCHEMA_VERIFY,
        "draft": True,
        "passed": all(item["ok"] for item in checks),
        "tolerances": tol,
        "checks": checks,
        "failed": [item["name"] for item in checks if not item["ok"]],
    }


def validate_plan(plan, require_frozen=False):
    """校验方案结构、摘要、必需基线指标与（可选）对图冻结状态。"""
    if not isinstance(plan, dict):
        _fail("PLAN_REQUIRED", "缺少重建方案（plan 对象或 planPath）")
    if plan.get("schema") != SCHEMA_PLAN:
        _fail("PLAN_SCHEMA_MISMATCH", "重建方案 schema 必须是 %s" % SCHEMA_PLAN)
    expected = compute_plan_digest(plan)
    if not plan.get("planDigest") or plan.get("planDigest") != expected:
        _fail("PLAN_DIGEST_MISMATCH",
              "重建方案摘要不匹配（方案 JSON 被改过或缺少 planDigest）；请重新 plan")
    baseline = plan.get("baseline")
    if not isinstance(baseline, dict):
        _fail("PLAN_INVALID", "重建方案缺少 baseline 几何基线")
    missing = required_metrics_missing(baseline)
    if missing:
        _fail("PLAN_INVALID", "重建方案 baseline 缺少必需指标：%s" % ", ".join(missing))
    source = plan.get("source")
    if not isinstance(source, dict) or not source.get("path") \
            or not isinstance(source.get("file"), dict) or not source["file"].get("sha256"):
        _fail("PLAN_INVALID", "重建方案缺少源文件路径/sha256 绑定")
    scope = plan.get("scope")
    if not isinstance(scope, list) or not scope:
        _fail("PLAN_INVALID", "重建方案缺少有效的 featureScope")
    gate = plan.get("drawingGate")
    if not isinstance(gate, dict) or not gate.get("status"):
        _fail("PLAN_INVALID", "重建方案缺少 drawingGate 状态")
    if require_frozen:
        if gate.get("status") != "frozen" or gate.get("confirmed") is not True:
            _fail("DRAWING_NOT_FROZEN",
                  "方案尚未对图冻结；先完成人工对图确认并执行 action=freeze（confirmed:true）")
        if gate.get("planDigest") != plan.get("planDigest"):
            _fail("FREEZE_PLAN_MISMATCH", "对图冻结记录与当前方案摘要不一致")
        if gate.get("freezeDigest") != compute_freeze_digest(gate):
            _fail("FREEZE_DIGEST_MISMATCH", "对图冻结记录摘要不匹配，可能被改过")
        drawing = gate.get("drawing")
        if not isinstance(drawing, dict) or not (drawing.get("path") or drawing.get("reference")):
            _fail("PLAN_INVALID", "对图冻结缺少工程图引用")
        ledger = gate.get("dimensionLedger")
        if not isinstance(ledger, list) or not ledger:
            _fail("PLAN_INVALID", "对图冻结缺少关键尺寸账本")
        if gate.get("ledgerDigest") != _digest_obj(ledger):
            _fail("FREEZE_DIGEST_MISMATCH", "关键尺寸账本摘要不匹配")
        deps = plan.get("dependencies") if isinstance(plan.get("dependencies"), dict) else {}
        if deps.get("ackRequired") and gate.get("downstreamAck") is not True:
            _fail("DOWNSTREAM_ACK_REQUIRED", "存在下游/依赖风险，冻结时必须显式 downstreamAck:true")
        if deps.get("externalRefsAckRequired") and gate.get("externalRefsAck") is not True:
            _fail("EXTERNAL_REFS_ACK_REQUIRED", "存在外部引用，冻结时必须显式 externalRefsAck:true")
    return plan


def _load_plan(args, require_frozen=False, return_path=False):
    raw = _get(args, "plan", "finalPlan", "final_plan")
    path = _get(args, "planPath", "plan_path", "planFile", "plan_file")
    used = None
    if raw is None and path:
        used = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(used):
            _fail("FILE_NOT_FOUND", "planPath 不存在：%s" % used)
        raw = _read_json(used)
        if isinstance(raw, dict) and isinstance(raw.get("plan"), dict) and "schema" not in raw:
            raw = raw["plan"]
    if raw is None:
        _fail("PLAN_REQUIRED", "缺少 plan 对象或 planPath")
    plan = validate_plan(raw, require_frozen=require_frozen)
    return (plan, used) if return_path else plan


def _safe_call(fn, default=None):
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return default


def _compact_features(features):
    items = features if isinstance(features, list) else []
    types = {}
    names = []
    for item in items:
        if not isinstance(item, dict):
            continue
        typ = str(item.get("type") or item.get("typeName") or "unknown")
        types[typ] = types.get(typ, 0) + 1
        name = str(item.get("name") or "")
        if name and len(names) < 200:
            names.append(name)
    return {
        "note": "仅作对照，不作为重建来源；定稿按最终几何重新识别特征",
        "treeNodeCount": len(items),
        "sketchCount": sum(1 for item in items
                           if isinstance(item, dict) and item.get("type") == "ProfileFeature"),
        "featureTypes": types,
        "featureNames": names,
    }


def _tree_hygiene_for_plan(doc, features):
    """复用 inspect 的树整洁统计，不另写第二套基准面/草图计数口径。"""
    try:
        import ops_document
        bounds = sw_com.sketch_bounds(doc)
        return ops_document._tree_hygiene(doc, features, bounds)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "error": "%s: %s" % (type(exc).__name__, exc)}


def _scan_dependencies(doc, source_path, args):
    """扫描外部引用/依赖/潜在下游文件；有风险时冻结必须显式确认。"""
    errors = []
    external_refs = []
    try:
        import ops_retention
        scan = _safe_call(lambda: ops_retention._scan_external_refs(doc), {}) or {}
        for item in (scan.get("entries") or [])[:100]:
            if not isinstance(item, dict):
                continue
            external_refs.append({
                "path": item.get("path") or "",
                "name": item.get("name") or item.get("feature") or "",
                "type": item.get("type") or "",
                "statusName": item.get("statusName") or "",
                "broken": bool(item.get("broken")),
                "reason": item.get("reason") or "",
            })
        errors.extend(str(x) for x in (scan.get("errors") or [])[:8])
    except Exception as exc:  # noqa: BLE001
        errors.append("外部引用扫描失败：%s: %s" % (type(exc).__name__, exc))

    dependencies = []
    raw_deps = _safe_call(
        lambda: sw_com._value(doc, "GetDependencies2", False, True, False), []
    ) or []
    if isinstance(raw_deps, str):
        raw_deps = [raw_deps]
    source_key = os.path.normcase(os.path.abspath(source_path)) if source_path else ""
    for item in list(raw_deps)[:200]:
        text = str(item or "").strip().strip('"')
        if not text:
            continue
        low = text.lower()
        if not (low.endswith(".sldprt") or low.endswith(".sldasm") or low.endswith(".slddrw")):
            continue
        if not (os.path.isabs(text) or "\\" in text or "/" in text):
            continue
        path = os.path.abspath(text)
        if source_key and os.path.normcase(path) == source_key:
            continue
        if path not in dependencies:
            dependencies.append(path)

    potential = []
    if source_path:
        folder = os.path.dirname(os.path.abspath(source_path))
        stem = os.path.splitext(os.path.basename(source_path))[0].casefold()
        for ext in (".slddrw", ".sldasm"):
            try:
                candidates = [
                    os.path.abspath(os.path.join(folder, name))
                    for name in os.listdir(folder)
                    if os.path.splitext(name)[0].casefold() == stem
                    and os.path.splitext(name)[1].casefold() == ext
                    and os.path.isfile(os.path.join(folder, name))
                ]
            except OSError:
                candidates = []
            for item in candidates:
                if item not in potential:
                    potential.append(item)
    extra = _get(args, "dependentDocs", "dependent_docs", "dependents")
    if isinstance(extra, str):
        extra = [part.strip() for part in extra.split(",") if part.strip()]
    if isinstance(extra, (list, tuple)):
        for item in extra:
            text = str(item or "").strip()
            if text:
                path = os.path.abspath(os.path.expanduser(text))
                if path not in potential:
                    potential.append(path)

    return {
        "externalReferences": external_refs,
        "dependencies": dependencies,
        "potentialDependents": potential,
        "scanErrors": errors,
        "externalRefsAckRequired": bool(external_refs),
        "ackRequired": bool(dependencies or potential),
    }


def _recognition_for_plan(doc, args):
    """M2：只读提取重建事实并跑规则识别；失败降级为 unsupported，不阻断 M1 plan。"""
    try:
        import sw_rebuild
        max_faces = int(_get(args, "factsMaxFaces", "facts_max_faces", default=600) or 600)
        facts = sw_rebuild.extract_facts(doc, max_faces=max_faces)
        recognition = sw_rebuild.recognize(facts)
        recognition["factsDigest"] = facts.get("factsDigest")
        recognition["factsFaceCount"] = facts.get("faceCount")
        recognition["factsEdgeCount"] = facts.get("edgeCount")
        recognition["sourceFaceSignatures"] = sw_rebuild.compact_face_signatures(facts)
        return recognition
    except Exception as exc:  # noqa: BLE001
        code = "REBUILD_FACTS_FAILED"
        text = str(exc)
        if isinstance(exc, sw_com.SwError) and "：" in text:
            code = text.split("：", 1)[0]
        return {
            "schema": "sw-forge.rebuild-m2-plan.v1",
            "status": "unsupported",
            "features": [],
            "series": [],
            "unsupported": [{"code": code, "message": text}],
            "sourceFaceSignatures": [],
        }


def _plan_payload(sw, doc, args):
    doc_type = sw_com._doc_type(doc)
    if doc_type != sw_com.SW_DOC_PART:
        _fail("BAD_REQUEST", "定稿重建草稿目前只支持零件文档（.sldprt）")
    summary = _safe_call(lambda: sw_com.doc_summary(doc), {}) or {}
    path = _safe_call(lambda: sw_com.doc_path(doc), "") or ""
    if not path or not os.path.isfile(path):
        _fail("SOURCE_NOT_SAVED", "源草稿尚未保存到盘上，无法建立文件 sha256 绑定；先 save 再 plan")
    if summary.get("dirty") is not False:
        _fail("SOURCE_DIRTY", "源草稿有未保存改动（dirty=%r）；先保存再 plan" % (summary.get("dirty"),))
    if summary.get("readOnly") is True:
        _fail("SOURCE_READ_ONLY", "源草稿是只读文件，不能作为定稿覆盖目标")
    source_file = _file_receipt(path)
    if source_file.get("error") or not source_file.get("sha256"):
        _fail("SOURCE_FILE_UNREADABLE", "源草稿文件读不到 sha256：%s" % source_file.get("error"))

    snap = _safe_call(lambda: sw_com.geometry_snapshot(doc, include_inertia=True), {}) or {}
    features = _safe_call(lambda: sw_com.list_features(doc), []) or []
    topology = _safe_call(
        lambda: sw_com.geometry_diag(
            doc, force=bool(args.get("diag", False)),
            volume_mm3=snap.get("volume_mm3"), features=features,
        ),
        {},
    ) or {}
    if not isinstance(topology, dict) or topology.get("skipped") is True or topology.get("ok") is not True:
        reason = topology.get("reason") if isinstance(topology, dict) else "geometry_diag 不可用"
        _fail("GEOMETRY_DIAG_REQUIRED",
              "定稿重建要求完整拓扑扫描（面/边/孔轴签名），不能跳过：%s；"
              "复杂件请显式传 diag:true 后重跑 plan" % (reason or "unknown"))
    tree_hygiene = _tree_hygiene_for_plan(doc, features)
    if not isinstance(tree_hygiene, dict) or tree_hygiene.get("status") == "error":
        _fail("TREE_HYGIENE_UNAVAILABLE",
              "树整洁统计读取失败：%s" % ((tree_hygiene or {}).get("error") if isinstance(tree_hygiene, dict) else tree_hygiene))
    rebuild_errors = _read_rebuild_errors(doc)
    needs_rebuild = _safe_call(lambda: sw_com.needs_rebuild(doc))
    tree_quality = tree_quality_snapshot(features, tree_hygiene, rebuild_errors, needs_rebuild)
    metadata = metadata_snapshot(doc, summary=summary, features=features)
    if metadata.get("errors"):
        _fail("METADATA_INCOMPLETE",
              "定稿重建要求元数据可核验（配置/单位/材质/自定义属性）：%s"
              % "；".join(str(x) for x in metadata["errors"][:8]))
    dependencies = _scan_dependencies(doc, path, args)

    baseline = metrics_from_snapshot(
        snap, solid_count=_solid_count(doc), topology=topology,
        metadata=metadata, tree_quality=tree_quality,
    )
    missing = required_metrics_missing(baseline)
    if missing:
        _fail("GEOMETRY_INCOMPLETE", "读不到定稿重建必需指标：%s" % ", ".join(missing))

    recognition = _recognition_for_plan(doc, args)

    source = {
        "doc": _safe_call(lambda: sw_com.doc_title(doc), "") or "",
        "path": os.path.abspath(path),
        "type": sw_com.DOC_TYPE_NAMES.get(doc_type, "零件"),
        "configuration": summary.get("configuration"),
        "dirty": summary.get("dirty"),
        "readOnly": summary.get("readOnly"),
        "file": source_file,
    }
    scope = _normalize_scope(_get(args, "featureScope", "feature_scope", "scope"))
    unsupported = [item for item in scope if item not in DEFAULT_SCOPE]
    warnings = []
    if unsupported:
        warnings.append("首版草稿未登记的特征类型：%s（后续按切片扩展）" % ", ".join(unsupported))
    if isinstance(tree_hygiene, dict):
        warnings.extend(str(x) for x in (tree_hygiene.get("warnings") or [])[:8])
    if dependencies.get("ackRequired"):
        warnings.append("存在下游/依赖文件（%d 个依赖、%d 个潜在下游），对图冻结时必须显式 downstreamAck:true"
                        % (len(dependencies.get("dependencies") or []),
                           len(dependencies.get("potentialDependents") or [])))
    if dependencies.get("externalRefsAckRequired"):
        warnings.append("存在外部文件引用 %d 条；重建会丢弃这些引用，冻结时必须 externalRefsAck:true"
                        % len(dependencies.get("externalReferences") or []))
    if dependencies.get("scanErrors"):
        warnings.append("依赖扫描有错误：%s" % "；".join(dependencies["scanErrors"][:4]))
    if recognition.get("status") != "ready":
        reasons = [str(x.get("code") or "") for x in (recognition.get("unsupported") or [])[:4]]
        warnings.append("M2 规则识别未就绪（%s）；该方案可做 plan/冻结，但 rebuild 会拒绝发射"
                        % (", ".join(reasons) or "UNSUPPORTED_FEATURE"))
        if recognition.get("manualEquivalentRequired"):
            warnings.append("复杂件超出 M2 规则件范围：请改走手工等价三步重建"
                            "（草稿→重建→几何回读），不计入 T58 自动重建样本"
                            "（manualEquivalentRequired=true）")

    plan = {
        "schema": SCHEMA_PLAN,
        "draft": True,
        "createdAt": _now_iso(),
        "source": source,
        "baseline": baseline,
        "scope": scope,
        "referenceOnly": _compact_features(features),
        "treeHygiene": tree_hygiene,
        "dependencies": dependencies,
        "recognition": recognition,
        "tolerances": normalize_tolerances(_get(args, "tolerances", "tolerance")),
    }
    plan["planDigest"] = compute_plan_digest(plan)
    plan["drawingGate"] = {
        "status": "pending",
        "confirmed": False,
        "drawing": None,
        "dimensionLedger": [],
        "ledgerDigest": None,
        "downstreamAckRequired": bool(dependencies.get("ackRequired")),
        "externalRefsAckRequired": bool(dependencies.get("externalRefsAckRequired")),
    }
    return plan, warnings


def _action_plan(args):
    sw = _sw(args)
    doc = _target_doc(sw, args)
    plan, warnings = _plan_payload(sw, doc, args)
    out = _get(args, "out", "planPath", "plan_path", "planOut", "plan_out")
    plan_path = None
    if out:
        plan_path = _write_json(out, plan)
    recognition = plan.get("recognition") if isinstance(plan.get("recognition"), dict) else {}
    manual_required = bool(recognition.get("manualEquivalentRequired"))
    return {
        "schema": SCHEMA_PLAN,
        "action": "plan",
        "draft": True,
        "planDigest": plan["planDigest"],
        "drawingGate": plan["drawingGate"],
        "manualEquivalentRequired": manual_required,
        "capabilityBoundary": recognition.get("capabilityBoundary"),
        "plan": plan,
        "planPath": plan_path,
        "warnings": warnings,
    }


def _normalize_drawing(args):
    raw = _get(args, "drawing", "drawingPath", "drawing_path", "drawingRef", "drawing_ref")
    if raw in (None, ""):
        _fail("DRAWING_REQUIRED", "对图冻结必须给 drawing/drawingPath（工程图文件或引用）")
    if isinstance(raw, str):
        if os.path.isfile(os.path.expanduser(raw)):
            raw = {"path": raw}
        else:
            raw = {"reference": raw}
    if not isinstance(raw, dict):
        _fail("DRAWING_REQUIRED", "drawing 必须是工程图路径或 {path/reference, ...} 对象")
    path = _get(raw, "path", "file", "drawingPath", "drawing_path")
    reference = _get(raw, "reference", "title", "name", "doc")
    version = _get(raw, "version", "revision", "rev")
    title = _get(raw, "title", "name")
    if path:
        path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(path):
            _fail("FILE_NOT_FOUND", "工程图文件不存在：%s" % path)
        receipt = _file_receipt(path)
        if receipt.get("error") or not receipt.get("sha256"):
            _fail("DRAWING_REQUIRED", "工程图文件读不到 sha256：%s" % receipt.get("error"))
        return {
            "path": path,
            "title": str(title or os.path.basename(path)),
            "reference": str(reference or os.path.basename(path)),
            "version": "" if version is None else str(version),
            "file": receipt,
        }
    if reference:
        out = {
            "reference": str(reference),
            "title": str(title or reference),
            "version": "" if version is None else str(version),
        }
        sha = _get(raw, "sha256", "drawingSha256")
        if sha:
            out["sha256"] = str(sha)
        return out
    _fail("DRAWING_REQUIRED", "对图冻结缺少工程图路径或引用")


def _normalize_ledger(args):
    raw = _get(args, "dimensionLedger", "dimension_ledger",
               "criticalDimensions", "critical_dimensions", "dimensions")
    if raw in (None, "", [], {}):
        _fail("DIMENSION_LEDGER_REQUIRED",
              "对图冻结必须提供 dimensionLedger/criticalDimensions（关键尺寸账本），不能只口头确认")
    items = []
    if isinstance(raw, dict):
        if isinstance(raw.get("items"), list):
            items = raw["items"]
        else:
            for name, spec in raw.items():
                if isinstance(spec, dict):
                    item = dict(spec)
                    item.setdefault("name", name)
                    items.append(item)
                else:
                    items.append({"name": name, "nominalMm": spec})
    elif isinstance(raw, list):
        items = raw
    else:
        _fail("BAD_REQUEST", "dimensionLedger 必须是数组或 {名称: 值/对象}")
    if not items:
        _fail("DIMENSION_LEDGER_REQUIRED", "关键尺寸账本不能为空")
    out = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            _fail("BAD_REQUEST", "dimensionLedger 每项必须是对象")
        name = str(item.get("name") or item.get("id") or "").strip()
        if not name:
            _fail("BAD_REQUEST", "dimensionLedger 每项必须有 name")
        if name in seen:
            _fail("BAD_REQUEST", "dimensionLedger 名称重复：%s" % name)
        seen.add(name)
        nominal = _num_or_none(_first(item, "nominalMm", "nominal_mm", "nominal", "drawingMm", "value"))
        if nominal is None:
            _fail("BAD_REQUEST", "dimensionLedger 项 %s 缺少 nominalMm" % name)
        tol = _as_number(_get(item, "toleranceMm", "tolerance_mm", "tolMm", "tol"),
                         0.05, "dimensionLedger.%s.toleranceMm" % name, minimum=0.0)
        measured = _num_or_none(_first(item, "measuredMm", "measured_mm", "measured", "actualMm"))
        ok = item.get("ok") if isinstance(item.get("ok"), bool) else None
        if ok is None and measured is not None:
            ok = abs(measured - nominal) <= tol + 1e-12
        row = {
            "name": name,
            "nominalMm": nominal,
            "toleranceMm": tol,
            "measuredMm": measured,
            "ok": ok,
        }
        note = _get(item, "note", "feature")
        if note:
            row["note"] = str(note)
        out.append(row)
    out.sort(key=lambda x: x["name"])
    if any(row.get("ok") is False for row in out):
        _fail("DRAWING_DIMENSION_MISMATCH",
              "关键尺寸账本中有超差项：%s"
              % ", ".join(row["name"] for row in out if row.get("ok") is False))
    return out


def _action_freeze(args):
    plan, plan_path = _load_plan(args, require_frozen=False, return_path=True)
    gate = plan.get("drawingGate") if isinstance(plan.get("drawingGate"), dict) else {}
    if gate.get("status") == "frozen" and not _as_bool(_get(args, "refreeze", "reFreeze"), False):
        _fail("PLAN_ALREADY_FROZEN", "方案已冻结；确需重做对图确认请显式传 refreeze:true")
    if not _as_bool(_get(args, "confirmed", "drawingConfirmed", "drawing_confirmed", "freezeConfirm")):
        _fail("CONFIRM_REQUIRED",
              "对图冻结必须显式 confirmed:true（确认草稿最终几何已对照工程图/关键尺寸核过）")
    deps = plan.get("dependencies") if isinstance(plan.get("dependencies"), dict) else {}
    if deps.get("ackRequired") and not _as_bool(_get(args, "downstreamAck", "downstream_ack")):
        _fail("DOWNSTREAM_ACK_REQUIRED",
              "存在依赖/潜在下游文件（工程图/装配），重建可能改特征名/面边引用；"
              "确认接受风险后再传 downstreamAck:true")
    if deps.get("externalRefsAckRequired") and not _as_bool(_get(args, "externalRefsAck", "external_refs_ack")):
        _fail("EXTERNAL_REFS_ACK_REQUIRED",
              "存在外部文件引用，定稿重建不会继承这些引用；确认接受后再传 externalRefsAck:true")
    drawing = _normalize_drawing(args)
    ledger = _normalize_ledger(args)
    freeze = {
        "schema": SCHEMA_FREEZE,
        "status": "frozen",
        "frozenAt": _now_iso(),
        "confirmed": True,
        "confirmedBy": str(_get(args, "confirmedBy", "confirmed_by", default="") or ""),
        "planDigest": plan.get("planDigest"),
        "drawing": drawing,
        "dimensionLedger": ledger,
        "ledgerDigest": _digest_obj(ledger),
        "downstreamAck": bool(_as_bool(_get(args, "downstreamAck", "downstream_ack"))),
        "externalRefsAck": bool(_as_bool(_get(args, "externalRefsAck", "external_refs_ack"))),
        "downstreamSummary": {
            "dependencyCount": len(deps.get("dependencies") or []),
            "potentialDependentCount": len(deps.get("potentialDependents") or []),
            "externalReferenceCount": len(deps.get("externalReferences") or []),
        },
    }
    freeze["freezeDigest"] = compute_freeze_digest(freeze)
    plan["drawingGate"] = freeze
    out = _get(args, "out", "frozenPlanPath", "frozen_plan_path", "planOut", "plan_out") or plan_path
    written = _write_json(out, plan) if out else None
    return {
        "schema": SCHEMA_FREEZE,
        "action": "freeze",
        "draft": True,
        "planDigest": plan.get("planDigest"),
        "freezeDigest": freeze["freezeDigest"],
        "drawingGate": freeze,
        "plan": plan,
        "planPath": written,
    }


def _action_facts(args):
    """只读导出 rebuild_facts（M2.0），不建特征、不改模型。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    import sw_rebuild
    max_faces = int(_get(args, "factsMaxFaces", "facts_max_faces", default=600) or 600)
    facts = sw_rebuild.extract_facts(doc, max_faces=max_faces)
    written = None
    out = _get(args, "out", "factsOut", "facts_out")
    if out:
        written = _write_json(out, facts)
    return {
        "schema": sw_rebuild.FACTS_SCHEMA,
        "action": "facts",
        "ok": True,
        "facts": facts,
        "out": written,
    }


def _action_rebuild(args):
    plan = _load_plan(args, require_frozen=True)
    out = _get(args, "out", "target", "rebuiltPath", "rebuilt_path")
    if not out:
        _fail("BAD_REQUEST", "rebuild 需要 out（临时重建输出路径）")
    out = os.path.abspath(os.path.expanduser(str(out)))
    source_path = ((plan.get("source") or {}).get("path") or "")
    if source_path:
        source_path = os.path.abspath(source_path)
        if os.path.normcase(out) == os.path.normcase(source_path):
            _fail("BAD_REQUEST", "rebuild 的 out 不能等于源草稿路径；定稿替换由 apply 负责")
    recognition = plan.get("recognition") or {}
    if recognition.get("status") != "ready" or not recognition.get("features"):
        reasons = recognition.get("unsupported") or []
        detail = "；".join(
            "%s: %s" % (x.get("code"), x.get("message")) for x in reasons[:4]
            if isinstance(x, dict)
        ) or "冻结方案里没有可发射的 M2 重建计划"
        _fail("UNSUPPORTED_FEATURE", "M2 规则识别未就绪，不能发射重建：%s" % detail)
    if source_path:
        expected = ((plan.get("source") or {}).get("file") or {}).get("sha256")
        current = _file_receipt(source_path) if os.path.isfile(source_path) else {}
        if not expected or current.get("sha256") != expected:
            _fail("SOURCE_CHANGED", "源草稿文件在冻结后已变化，不能按旧识别计划重建；请重新 plan + freeze")
    sw = _sw(args)
    import sw_rebuild
    result = sw_rebuild.emit_rebuild_plan(
        sw, recognition, out,
        overwrite=_as_bool(_get(args, "overwrite"), False),
    )
    return {
        "schema": "sw-forge.final-rebuild-rebuild.v2",
        "action": "rebuild",
        "ok": True,
        "draft": True,
        "out": out,
        "kind": result.get("kind"),
        "featureCount": result.get("featureCount"),
        "sketchCount": result.get("sketchCount"),
        "records": result.get("records") or [],
        "candidate": _file_receipt(out),
        "planDigest": plan.get("planDigest"),
        "freezeDigest": (plan.get("drawingGate") or {}).get("freezeDigest"),
    }


def _target_metrics_from_args(args, plan):
    injected = _get(args, "candidateMetrics", "candidate_metrics")
    if isinstance(injected, dict):
        metrics = metrics_from_snapshot(injected)
        missing = required_metrics_missing(metrics)
        if missing:
            _fail("GEOMETRY_INCOMPLETE", "注入的 candidateMetrics 缺少必需指标：%s" % ", ".join(missing))
        return metrics, str(_get(args, "candidate", default="injected")), {
            "doc": str(_get(args, "candidate", default="injected")),
            "path": None,
            "file": None,
            "dirty": None,
            "injected": True,
            "diagnosticOnly": True,
        }
    sw = _sw(args)
    cand_args = dict(args)
    candidate = _get(args, "candidate", "candidateDoc", "candidate_doc")
    if candidate:
        cand_args["doc"] = candidate
    doc = _target_doc(sw, cand_args)
    if sw_com._doc_type(doc) != sw_com.SW_DOC_PART:
        _fail("BAD_REQUEST", "候选文档必须是零件（.sldprt）")
    summary = _safe_call(lambda: sw_com.doc_summary(doc), {}) or {}
    cpath = _safe_call(lambda: sw_com.doc_path(doc), "") or ""
    if not cpath or not os.path.isfile(cpath):
        _fail("CANDIDATE_NOT_SAVED", "候选定稿尚未保存到盘上，无法建立 sha256 绑定；先 save 再 verify")
    if summary.get("dirty") is not False:
        _fail("CANDIDATE_NOT_SAVED",
              "候选定稿有未保存改动（dirty=%r）；先保存再 verify" % (summary.get("dirty"),))
    source_path = os.path.abspath((plan.get("source") or {}).get("path") or "")
    if source_path and os.path.normcase(os.path.abspath(cpath)) == os.path.normcase(source_path):
        _fail("BAD_REQUEST", "候选文件不能是源草稿本身；rebuild 应输出到独立临时文件")
    snap = sw_com.geometry_snapshot(doc, include_inertia=True)
    features = _safe_call(lambda: sw_com.list_features(doc), []) or []
    topo = _safe_call(
        lambda: sw_com.geometry_diag(
            doc, force=bool(_get(args, "diag", default=False)),
            volume_mm3=snap.get("volume_mm3"), features=features,
        ),
        {},
    ) or {}
    if not isinstance(topo, dict) or topo.get("skipped") is True or topo.get("ok") is not True:
        reason = topo.get("reason") if isinstance(topo, dict) else "geometry_diag 不可用"
        _fail("GEOMETRY_DIAG_REQUIRED",
              "候选定稿要求完整拓扑扫描（不能跳过）：%s；复杂件请传 diag:true" % (reason or "unknown"))
    hygiene = _tree_hygiene_for_plan(doc, features)
    if not isinstance(hygiene, dict) or hygiene.get("status") == "error":
        _fail("TREE_HYGIENE_UNAVAILABLE",
              "候选树整洁统计读取失败：%s" % ((hygiene or {}).get("error") if isinstance(hygiene, dict) else hygiene))
    tree_quality = tree_quality_snapshot(
        features, hygiene, _read_rebuild_errors(doc),
        _safe_call(lambda: sw_com.needs_rebuild(doc)),
    )
    metadata = metadata_snapshot(doc, summary=summary, features=features)
    if metadata.get("errors"):
        _fail("METADATA_INCOMPLETE",
              "候选元数据不可核验：%s" % "；".join(str(x) for x in metadata["errors"][:8]))
    metrics = metrics_from_snapshot(
        snap, solid_count=_solid_count(doc), topology=topo,
        metadata=metadata, tree_quality=tree_quality,
    )
    missing = required_metrics_missing(metrics)
    if missing:
        _fail("GEOMETRY_INCOMPLETE", "候选定稿缺少必需指标：%s" % ", ".join(missing))

    source_open = False
    try:
        for open_doc in sw_com.open_documents(sw) or []:
            opath = _safe_call(lambda d=open_doc: sw_com.doc_path(d), "") or ""
            if opath and source_path and os.path.normcase(os.path.abspath(opath)) == os.path.normcase(source_path):
                source_open = True
                break
    except Exception:  # noqa: BLE001
        source_open = None
    meta = {
        "doc": _safe_call(lambda: sw_com.doc_title(doc), "") or "",
        "path": os.path.abspath(cpath),
        "file": _file_receipt(cpath),
        "dirty": summary.get("dirty"),
        "configuration": summary.get("configuration"),
        "injected": False,
        "diagnosticOnly": False,
        "sourceOpenInSw": source_open,
    }
    return metrics, meta["doc"], meta


def _drawing_binding_status(freeze):
    drawing = freeze.get("drawing") if isinstance(freeze, dict) else None
    if not isinstance(drawing, dict):
        return False, "冻结记录缺少工程图引用"
    path = drawing.get("path")
    if path:
        if not os.path.isfile(path):
            return False, "工程图文件已不存在：%s" % path
        receipt = _file_receipt(path)
        expected = (drawing.get("file") or {}).get("sha256")
        if not expected or receipt.get("sha256") != expected:
            return False, "工程图文件在冻结后被改动（sha256 不一致）：%s" % path
        return True, "工程图文件 sha256 与冻结记录一致"
    reference = drawing.get("reference")
    if not reference:
        return False, "冻结记录缺少工程图引用"
    return True, "冻结记录为工程图引用（无本地文件哈希）：%s" % reference


def build_verification_report(plan, candidate_metrics, candidate_meta,
                              source_meta=None, tolerances=None,
                              evidence_mode="live_document", extra_checks=None):
    """构造带 plan/freeze/源件/候选件绑定的校验报告；供 verify 与离线回归共用。"""
    plan = validate_plan(plan, require_frozen=True)
    tol = normalize_tolerances(tolerances if tolerances is not None else plan.get("tolerances"))
    report = compare_metrics(plan.get("baseline"), candidate_metrics, tol)
    checks = list(report.get("checks") or [])
    source_path = os.path.abspath((plan.get("source") or {}).get("path") or "")
    expected_source_sha = ((plan.get("source") or {}).get("file") or {}).get("sha256")
    current_source = _file_receipt(source_path) if source_path and os.path.isfile(source_path) \
        else {"path": source_path, "error": "source file missing"}
    if not isinstance(source_meta, dict):
        source_meta = {}
    source_meta = dict(source_meta)
    source_meta.setdefault("doc", (plan.get("source") or {}).get("doc"))
    source_meta["path"] = source_path
    source_meta["expectedSha256"] = expected_source_sha
    source_meta["file"] = current_source
    source_ok = bool(expected_source_sha) and current_source.get("sha256") == expected_source_sha
    checks.append(_check_item(
        "sourceBinding", source_ok,
        "源草稿文件 sha256 必须与冻结方案记录的源文件一致",
        expected_source_sha, current_source.get("sha256"), None, None,
    ))
    drawing_ok, drawing_detail = _drawing_binding_status(plan.get("drawingGate"))
    checks.append(_check_item(
        "drawingBinding", drawing_ok, drawing_detail,
        ((plan.get("drawingGate") or {}).get("drawing") or {}).get("file", {}).get("sha256"),
        None, None, None,
    ))
    live = evidence_mode == "live_document"
    candidate_meta = dict(candidate_meta or {})
    if live:
        cpath = candidate_meta.get("path") or ""
        cf = candidate_meta.get("file") if isinstance(candidate_meta.get("file"), dict) else {}
        current_candidate = _file_receipt(cpath) if cpath and os.path.isfile(cpath) else {}
        cand_ok = bool(cpath) and os.path.isfile(cpath) \
            and bool(cf.get("sha256")) and current_candidate.get("sha256") == cf.get("sha256") \
            and candidate_meta.get("dirty") is False and candidate_meta.get("injected") is not True
        checks.append(_check_item(
            "candidateBinding", cand_ok,
            "候选定稿必须已保存、非注入且盘上 sha256 与取样一致",
            cf.get("sha256"), current_candidate.get("sha256"), None, None,
        ))
        if candidate_meta.get("sourceOpenInSw") is not None:
            checks.append(_check_item(
                "sourceClosed", candidate_meta.get("sourceOpenInSw") is False,
                "源草稿仍被 SolidWorks 打开时会与覆盖后的盘上文件脱节；先保存并关闭源草稿",
                False, candidate_meta.get("sourceOpenInSw"), None, None,
            ))
        candidate_meta["file"] = current_candidate
    if isinstance(extra_checks, list):
        checks.extend(extra_checks)
    report["schema"] = SCHEMA_VERIFY
    report["draft"] = True
    report["planDigest"] = plan.get("planDigest")
    report["freezeDigest"] = (plan.get("drawingGate") or {}).get("freezeDigest")
    report["evidenceMode"] = evidence_mode
    report["diagnosticOnly"] = not live
    report["tolerances"] = tol
    report["source"] = source_meta
    report["candidate"] = candidate_meta
    report["verifiedAt"] = _now_iso()
    report["checks"] = checks
    report["failed"] = [item.get("name") for item in checks if not item.get("ok")]
    report["passed"] = all(item.get("ok") for item in checks)
    report["reportDigest"] = _digest_obj(
        {k: v for k, v in report.items() if k != "reportDigest"}
    )
    return report


def _action_verify(args):
    plan = _load_plan(args, require_frozen=True)
    plan_tol = normalize_tolerances(plan.get("tolerances"))
    if _get(args, "tolerances", "tolerance") is not None:
        req_tol = normalize_tolerances(_get(args, "tolerances", "tolerance"))
        if req_tol != plan_tol:
            _fail("PLAN_INVALID", "verify 容差必须与已冻结方案一致；改容差需重新 plan + freeze")
    candidate_metrics, candidate_name, candidate_meta = _target_metrics_from_args(args, plan)
    evidence_mode = "offline_injected" if candidate_meta.get("injected") else "live_document"
    source_path = os.path.abspath((plan.get("source") or {}).get("path") or "")
    source_meta = {
        "doc": (plan.get("source") or {}).get("doc"),
        "path": source_path,
        "file": _file_receipt(source_path) if source_path and os.path.isfile(source_path)
        else {"path": source_path, "error": "source file missing"},
        "expectedSha256": ((plan.get("source") or {}).get("file") or {}).get("sha256"),
    }
    extra_checks = []
    recognition = plan.get("recognition") or {}
    if evidence_mode == "live_document" and recognition.get("status") == "ready" \
            and recognition.get("sourceFaceSignatures"):
        try:
            import sw_rebuild
            sw = _sw(args)
            cand_args = dict(args)
            candidate = _get(args, "candidate", "candidateDoc", "candidate_doc")
            if candidate:
                cand_args["doc"] = candidate
            cand_doc = _target_doc(sw, cand_args)
            max_faces = int(_get(args, "factsMaxFaces", "facts_max_faces", default=600) or 600)
            cand_facts = sw_rebuild.extract_facts(cand_doc, max_faces=max_faces)
            cov = sw_rebuild.face_coverage(
                recognition.get("sourceFaceSignatures") or [],
                sw_rebuild.compact_face_signatures(cand_facts),
            )
            extra_checks.append(_check_item(
                "faceCoverage", bool(cov.get("ok")),
                "M2 规则重建要求源/候选 B-Rep 面签名双向面积覆盖率 ≥ %.3f"
                % float(cov.get("minCoverage") or 0.995),
                None, cov, None, None,
            ))
        except Exception as exc:  # noqa: BLE001
            extra_checks.append(_check_item(
                "faceCoverage", False,
                "候选面覆盖率读取失败：%s" % exc, None, None, None, None,
            ))
    report = build_verification_report(
        plan, candidate_metrics, candidate_meta,
        source_meta=source_meta, tolerances=plan_tol,
        evidence_mode=evidence_mode, extra_checks=extra_checks,
    )
    report["candidate"]["doc"] = candidate_name
    report["reportDigest"] = _digest_obj(
        {k: v for k, v in report.items() if k != "reportDigest"}
    )
    report_path = _get(args, "reportPath", "report_path", "out", "reportOut", "report_out")
    written = None
    if report_path:
        written = _write_json(report_path, report)
    return {
        "schema": SCHEMA_VERIFY,
        "action": "verify",
        "draft": True,
        "passed": report["passed"],
        "diagnosticOnly": report.get("diagnosticOnly"),
        "reportDigest": report["reportDigest"],
        "report": report,
        "reportPath": written,
    }


def _txn_path_for(source_path):
    return os.path.abspath(os.path.expanduser(str(source_path))) + _TXN_SUFFIX


def _load_transaction(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        txn = _read_json(path)
    except Exception:  # noqa: BLE001
        return None
    return txn if isinstance(txn, dict) and txn.get("schema") == SCHEMA_TXN else None


def _pending_transaction(source_path):
    txn = _load_transaction(_txn_path_for(source_path))
    if isinstance(txn, dict) and txn.get("status") in ("staged", "replaced", "failed"):
        return txn
    return None


def _unique_backup_path(source_path):
    base = source_path + _BACKUP_SUFFIX
    if not os.path.exists(base):
        return base
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = source_path + ".before-final-rebuild-%s.bak" % stamp
    if not os.path.exists(candidate):
        return candidate
    counter = 1
    while True:
        candidate = source_path + ".before-final-rebuild-%s-%02d.bak" % (stamp, counter)
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def _mkstemp_near(target_path):
    import tempfile
    return tempfile.mkstemp(prefix=".final-rebuild-", suffix=os.path.splitext(target_path)[1],
                            dir=os.path.dirname(target_path) or ".")


def _atomic_copy_replace(src_path, target_path, expected_sha=None):
    """把 src_path 复制到 target 同目录临时文件、校验后 os.replace，并回读 sha256。"""
    target_dir = os.path.dirname(target_path) or "."
    os.makedirs(target_dir, exist_ok=True)
    tmp = None
    try:
        fd, tmp = _mkstemp_near(target_path)
        os.close(fd)
        shutil.copy2(src_path, tmp)
        tmp_sha = _sha256(tmp)
        if expected_sha and tmp_sha != expected_sha:
            _fail("COPY_VERIFY_FAILED", "临时文件 sha256 与期望不一致：%s" % tmp_sha)
        os.replace(tmp, target_path)
        tmp = None
        actual = _sha256(target_path)
        if expected_sha and actual != expected_sha:
            _fail("APPLY_VERIFY_FAILED", "替换后 sha256 不一致：%s" % actual)
        return actual
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def atomic_replace_with_backup(source_path, rebuilt_path, target_path=None,
                               backup_path=None, confirm=False,
                               expected_source_sha256=None, expected_rebuilt_sha256=None,
                               plan_digest=None, freeze_digest=None, verify_digest=None,
                               transaction_path=None):
    """写交易日志 -> 备份源件 -> 原子替换 -> 回读校验；失败时回滚并保留日志。"""
    if confirm is not True:
        _fail("CONFIRM_REQUIRED", "apply 必须显式 confirm:true")
    source_path = os.path.abspath(os.path.expanduser(str(source_path or "")))
    rebuilt_path = os.path.abspath(os.path.expanduser(str(rebuilt_path or "")))
    target_path = os.path.abspath(os.path.expanduser(str(target_path or source_path)))
    if not source_path or not os.path.isfile(source_path):
        _fail("FILE_NOT_FOUND", "源文件不存在：%s" % source_path)
    if not rebuilt_path or not os.path.isfile(rebuilt_path):
        _fail("FILE_NOT_FOUND", "重建候选文件不存在：%s" % rebuilt_path)
    if os.path.normcase(source_path) == os.path.normcase(rebuilt_path):
        _fail("BAD_REQUEST", "重建候选文件不能与源草稿相同")
    if not source_path.lower().endswith(_ALLOWED_EXT) or not target_path.lower().endswith(_ALLOWED_EXT):
        _fail("UNSUPPORTED_FILE_TYPE", "定稿重建首版只允许替换 .sldprt")
    if os.path.normcase(target_path) != os.path.normcase(source_path):
        _fail("BAD_REQUEST", "apply 首版只允许覆盖源草稿路径；跨路径另存请显式复制并自行备份草稿")

    source_sha = _sha256(source_path)
    rebuilt_sha = _sha256(rebuilt_path)
    if expected_source_sha256 and source_sha != expected_source_sha256:
        _fail("SOURCE_CHANGED", "源草稿在 plan/verify 后被改动（sha256 不一致），拒绝覆盖")
    if expected_rebuilt_sha256 and rebuilt_sha != expected_rebuilt_sha256:
        _fail("CANDIDATE_CHANGED", "定稿候选文件在校验后被改动（sha256 不一致），拒绝覆盖")

    txn_path = os.path.abspath(os.path.expanduser(str(transaction_path))) if transaction_path \
        else _txn_path_for(source_path)
    existing_pending = _pending_transaction(source_path) if not transaction_path else None
    if existing_pending:
        _fail("TRANSACTION_PENDING",
              "检测到未完成的定稿重建交易（%s，状态 %s）；先执行 action=rollback 恢复/收口"
              % (txn_path, existing_pending.get("status")))

    if backup_path:
        backup_path = os.path.abspath(os.path.expanduser(str(backup_path)))
        if os.path.exists(backup_path):
            _fail("BACKUP_EXISTS", "指定的备份文件已存在，拒绝覆盖：%s" % backup_path)
    else:
        backup_path = _unique_backup_path(source_path)
    parent = os.path.dirname(backup_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    shutil.copy2(source_path, backup_path)
    backup_sha = _sha256(backup_path)
    if backup_sha != source_sha:
        try:
            os.remove(backup_path)
        except OSError:
            pass
        _fail("BACKUP_VERIFY_FAILED", "草稿备份 sha256 与源文件不一致，已中止")

    txn = {
        "schema": SCHEMA_TXN,
        "status": "staged",
        "createdAt": _now_iso(),
        "source": {"path": source_path, "sha256": source_sha},
        "rebuilt": {"path": rebuilt_path, "sha256": rebuilt_sha},
        "target": {"path": target_path, "sha256": None},
        "backup": {"path": backup_path, "sha256": backup_sha},
        "planDigest": plan_digest,
        "freezeDigest": freeze_digest,
        "verifyDigest": verify_digest,
        "events": [{"at": _now_iso(), "event": "staged"}],
    }
    _write_json(txn_path, txn)
    replaced = False
    try:
        actual = _atomic_copy_replace(rebuilt_path, target_path, expected_sha=rebuilt_sha)
        replaced = True
        txn["status"] = "committed"
        txn["committedAt"] = _now_iso()
        txn["target"]["sha256"] = actual
        txn["events"].append({"at": _now_iso(), "event": "committed"})
        _write_json(txn_path, txn)
    except Exception as exc:  # noqa: BLE001
        restored = False
        try:
            if os.path.isfile(backup_path) and _sha256(backup_path) == source_sha:
                current = _sha256(target_path) if os.path.isfile(target_path) else None
                if current != source_sha:
                    _atomic_copy_replace(backup_path, target_path, expected_sha=source_sha)
                    restored = _sha256(target_path) == source_sha
                else:
                    restored = True
        except Exception:  # noqa: BLE001
            restored = False
        if restored:
            txn["status"] = "rolled_back" if replaced else "aborted"
        else:
            txn["status"] = "failed"
        txn["failedAt"] = _now_iso()
        txn["error"] = "%s: %s" % (type(exc).__name__, exc)
        txn["rolledBack"] = bool(restored)
        txn["events"].append({"at": _now_iso(), "event": txn["status"]})
        try:
            _write_json(txn_path, txn)
        except Exception:  # noqa: BLE001
            pass
        raise

    return {
        "schema": SCHEMA_APPLY,
        "target": target_path,
        "backup": backup_path,
        "rebuilt": rebuilt_path,
        "transactionPath": txn_path,
        "planDigest": plan_digest,
        "freezeDigest": freeze_digest,
        "verifyDigest": verify_digest,
        "receipt": {
            "target": _file_receipt(target_path),
            "backup": _file_receipt(backup_path),
            "rebuilt": _file_receipt(rebuilt_path),
            "transaction": txn_path,
        },
    }


def _load_verification(args):
    verification = _get(args, "verification", "verifyReport", "verify_report")
    vpath = _get(args, "verificationPath", "verification_path",
                 "verifyReportPath", "verify_report_path")
    if verification is None and vpath:
        vpath = os.path.abspath(os.path.expanduser(str(vpath)))
        if not os.path.isfile(vpath):
            _fail("FILE_NOT_FOUND", "verificationPath 不存在：%s" % vpath)
        verification = _read_json(vpath)
    if isinstance(verification, dict) and isinstance(verification.get("report"), dict) \
            and "passed" not in verification:
        verification = verification["report"]
    return verification


def _validate_verification_for_apply(args, plan, verification):
    if not isinstance(verification, dict) or verification.get("passed") is not True:
        _fail("VERIFY_REQUIRED", "apply 前必须提供 passed:true 的校验报告；未通过或缺失时拒绝覆盖")
    if verification.get("schema") != SCHEMA_VERIFY:
        _fail("VERIFY_REQUIRED", "校验报告 schema 必须是 %s（旧格式/伪造报告不接受）" % SCHEMA_VERIFY)
    expected_digest = _digest_obj(
        {k: v for k, v in verification.items() if k != "reportDigest"}
    )
    if not verification.get("reportDigest") or verification.get("reportDigest") != expected_digest:
        _fail("VERIFY_REPORT_TAMPERED", "校验报告摘要不匹配（内容被改过或缺少 reportDigest）")
    if verification.get("evidenceMode") != "live_document" or verification.get("diagnosticOnly"):
        _fail("VERIFY_INJECTED_NOT_ALLOWED",
              "离线注入/诊断报告只用于预检，不能作为 apply 依据；必须对真实候选文档跑 verify")
    if verification.get("failed"):
        _fail("VERIFY_REQUIRED", "校验报告仍有失败项：%s" % ", ".join(map(str, verification["failed"])))
    checks = verification.get("checks")
    if not isinstance(checks, list) or not checks or any(
            not isinstance(item, dict) or item.get("ok") is not True for item in checks):
        _fail("VERIFY_REQUIRED", "校验报告缺少完整通过项")
    if verification.get("planDigest") != plan.get("planDigest"):
        _fail("PLAN_DIGEST_MISMATCH", "校验报告绑定的 planDigest 与当前冻结方案不一致")
    freeze_digest = (plan.get("drawingGate") or {}).get("freezeDigest")
    if verification.get("freezeDigest") != freeze_digest:
        _fail("FREEZE_PLAN_MISMATCH", "校验报告绑定的 freezeDigest 与当前冻结方案不一致")
    source = verification.get("source") if isinstance(verification.get("source"), dict) else {}
    expected_source = ((plan.get("source") or {}).get("file") or {}).get("sha256")
    plan_source_path = os.path.abspath((plan.get("source") or {}).get("path") or "")
    if os.path.normcase(os.path.abspath(str(source.get("path") or ""))) != os.path.normcase(plan_source_path):
        _fail("SOURCE_MISMATCH", "校验报告里的源文件路径与冻结方案不一致")
    if not expected_source or source.get("expectedSha256") != expected_source:
        _fail("SOURCE_MISMATCH", "校验报告未绑定冻结方案的源文件 sha256")
    candidate = verification.get("candidate") if isinstance(verification.get("candidate"), dict) else {}
    cand_file = candidate.get("file") if isinstance(candidate.get("file"), dict) else {}
    if candidate.get("injected") is True or not candidate.get("path") or not cand_file.get("sha256"):
        _fail("VERIFY_REQUIRED", "校验报告缺少真实候选文件路径/sha256")
    return verification, source, candidate


def _action_apply(args):
    if not _as_bool(_get(args, "confirm")):
        _fail("CONFIRM_REQUIRED", "apply 必须显式 confirm:true")
    plan = _load_plan(args, require_frozen=True)
    verification = _load_verification(args)
    report, report_source, report_candidate = _validate_verification_for_apply(args, plan, verification)

    plan_source_path = os.path.abspath((plan.get("source") or {}).get("path") or "")
    source = _get(args, "source", "sourcePath", "source_path", default=plan_source_path)
    source = os.path.abspath(os.path.expanduser(str(source or "")))
    if os.path.normcase(source) != os.path.normcase(plan_source_path):
        _fail("SOURCE_MISMATCH", "apply 的 source 必须等于冻结方案里的源草稿路径")
    rebuilt = _get(args, "rebuilt", "rebuiltPath", "rebuilt_path",
                   default=report_candidate.get("path"))
    if not rebuilt:
        _fail("BAD_REQUEST", "apply 需要 rebuilt（候选定稿文件路径）")
    rebuilt = os.path.abspath(os.path.expanduser(str(rebuilt)))
    if os.path.normcase(rebuilt) != os.path.normcase(os.path.abspath(str(report_candidate.get("path") or ""))):
        _fail("CANDIDATE_MISMATCH", "apply 的 rebuilt 与校验报告绑定的候选文件路径不一致")
    target = _get(args, "target", "targetPath", "target_path", "out", default=source)
    target = os.path.abspath(os.path.expanduser(str(target or source)))
    if not os.path.isfile(source):
        _fail("FILE_NOT_FOUND", "源草稿不存在：%s" % source)
    if not os.path.isfile(rebuilt):
        _fail("FILE_NOT_FOUND", "候选定稿不存在：%s" % rebuilt)

    pending = _pending_transaction(source)
    if pending:
        _fail("TRANSACTION_PENDING",
              "检测到未完成的定稿重建交易（%s，状态 %s）；先执行 action=rollback 恢复/收口"
              % (_txn_path_for(source), pending.get("status")))

    expected_source = (plan.get("source") or {}).get("file", {}).get("sha256")
    expected_rebuilt = (report_candidate.get("file") or {}).get("sha256")
    current_source = _file_receipt(source)
    current_rebuilt = _file_receipt(rebuilt)
    if current_source.get("sha256") != expected_source:
        _fail("SOURCE_CHANGED", "源草稿在冻结/校验后被改动（sha256 不一致），拒绝覆盖")
    if current_rebuilt.get("sha256") != expected_rebuilt:
        _fail("CANDIDATE_CHANGED", "候选定稿在校验后被改动（sha256 不一致），拒绝覆盖")

    dry_run = _as_bool(_get(args, "dryRun", "dry_run"), False)
    if dry_run:
        return {
            "schema": SCHEMA_APPLY,
            "action": "apply",
            "draft": True,
            "dryRun": True,
            "source": source,
            "rebuilt": rebuilt,
            "target": target,
            "backup": _unique_backup_path(source),
            "transactionPath": _txn_path_for(source),
            "planDigest": plan.get("planDigest"),
            "freezeDigest": (plan.get("drawingGate") or {}).get("freezeDigest"),
            "reportDigest": report.get("reportDigest"),
            "receipt": {
                "source": current_source,
                "rebuilt": current_rebuilt,
            },
        }

    result = atomic_replace_with_backup(
        source, rebuilt, target_path=target,
        backup_path=_get(args, "backup", "backupPath", "backup_path"),
        confirm=True,
        expected_source_sha256=expected_source,
        expected_rebuilt_sha256=expected_rebuilt,
        plan_digest=plan.get("planDigest"),
        freeze_digest=(plan.get("drawingGate") or {}).get("freezeDigest"),
        verify_digest=report.get("reportDigest"),
    )
    result["action"] = "apply"
    result["draft"] = True
    result["postApply"] = {
        "required": True,
        "suggestedOp": "verify_delivery",
        "args": {"doc": target, "reopen": True, "keep_open": True},
        "note": "apply 是文件级覆盖；请重新打开目标并跑 verify_delivery 收口，"
                "失败时用 final_rebuild action=rollback 恢复草稿备份",
    }
    return result


def _action_rollback(args):
    if not _as_bool(_get(args, "confirm")):
        _fail("CONFIRM_REQUIRED", "rollback 必须显式 confirm:true")
    source = _get(args, "source", "sourcePath", "source_path",
                  "target", "targetPath", "target_path")
    journal_path = _get(args, "journalPath", "journal_path",
                        "transactionPath", "transaction_path")
    if journal_path:
        journal_path = os.path.abspath(os.path.expanduser(str(journal_path)))
    elif source:
        journal_path = _txn_path_for(source)
    else:
        _fail("BAD_REQUEST", "rollback 需要 journalPath 或 source/target 路径")
    if not os.path.isfile(journal_path):
        _fail("TXN_NOT_FOUND", "交易日志不存在：%s" % journal_path)
    txn = _load_transaction(journal_path)
    if not isinstance(txn, dict):
        _fail("TXN_INVALID", "交易日志格式无效：%s" % journal_path)
    target = _get(args, "target", "targetPath", "target_path",
                  default=(txn.get("target") or {}).get("path")
                  or (txn.get("source") or {}).get("path"))
    backup = _get(args, "backup", "backupPath", "backup_path",
                  default=(txn.get("backup") or {}).get("path"))
    if not target or not backup:
        _fail("TXN_INVALID", "交易日志缺少 target/backup 路径")
    target = os.path.abspath(os.path.expanduser(str(target)))
    backup = os.path.abspath(os.path.expanduser(str(backup)))
    if not os.path.isfile(backup):
        _fail("BACKUP_NOT_FOUND", "备份文件不存在：%s" % backup)
    backup_sha = _sha256(backup)
    expected_backup = (txn.get("backup") or {}).get("sha256")
    if expected_backup and backup_sha != expected_backup:
        _fail("BACKUP_CHANGED", "备份文件 sha256 与交易日志不一致，拒绝恢复")
    target_sha = _sha256(target) if os.path.isfile(target) else None
    expected_target = (txn.get("target") or {}).get("sha256")
    already = target_sha == backup_sha
    if not already:
        if expected_target is None:
            _fail("TARGET_CHANGED", "交易日志没有记录替换后的目标哈希，无法确认当前文件状态")
        if target_sha is not None and target_sha != expected_target:
            _fail("TARGET_CHANGED",
                  "目标文件在替换后又被改动（当前 sha256 与交易日志不一致）；"
                  "为避免覆盖新改动，回滚已拒绝；备份仍保留在 %s" % backup)
    if _as_bool(_get(args, "dryRun", "dry_run"), False):
        return {
            "schema": SCHEMA_ROLLBACK,
            "action": "rollback",
            "draft": True,
            "dryRun": True,
            "alreadyRolledBack": already,
            "target": target,
            "backup": backup,
            "transactionPath": journal_path,
        }
    if already:
        if txn.get("status") != "rolled_back":
            txn["status"] = "rolled_back"
            txn["rolledBackAt"] = _now_iso()
            txn["events"] = list(txn.get("events") or []) + [
                {"at": _now_iso(), "event": "rolled_back(existing)"}]
            _write_json(journal_path, txn)
        return {
            "schema": SCHEMA_ROLLBACK,
            "action": "rollback",
            "draft": True,
            "alreadyRolledBack": True,
            "target": target,
            "backup": backup,
            "transactionPath": journal_path,
            "receipt": {
                "target": _file_receipt(target),
                "backup": _file_receipt(backup),
            },
        }
    try:
        actual = _atomic_copy_replace(backup, target, expected_sha=backup_sha)
    except Exception as exc:  # noqa: BLE001
        txn["status"] = "failed"
        txn["rollbackError"] = "%s: %s" % (type(exc).__name__, exc)
        txn["events"] = list(txn.get("events") or []) + [
            {"at": _now_iso(), "event": "rollback_failed"}]
        try:
            _write_json(journal_path, txn)
        except Exception:  # noqa: BLE001
            pass
        _fail("ROLLBACK_FAILED", "回滚恢复失败：%s" % exc)
    txn["status"] = "rolled_back"
    txn["rolledBackAt"] = _now_iso()
    txn["events"] = list(txn.get("events") or []) + [
        {"at": _now_iso(), "event": "rolled_back"}]
    _write_json(journal_path, txn)
    return {
        "schema": SCHEMA_ROLLBACK,
        "action": "rollback",
        "draft": True,
        "target": target,
        "backup": backup,
        "transactionPath": journal_path,
        "receipt": {
            "target": _file_receipt(target),
            "backup": _file_receipt(backup),
        },
    }


def _load_delivery(args):
    raw = _get(args, "delivery", "deliveryReceipt", "delivery_receipt",
               "verifyDelivery", "verify_delivery")
    path = _get(args, "deliveryPath", "delivery_path", "verifyDeliveryPath", "verify_delivery_path")
    if raw is None and path:
        path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(path):
            _fail("FILE_NOT_FOUND", "deliveryPath 不存在：%s" % path)
        raw = _read_json(path)
    if isinstance(raw, dict) and isinstance(raw.get("receipt"), dict) and "ok" not in raw:
        raw = raw["receipt"]
    return raw


def _validate_cleanup_delivery(delivery, target, target_sha):
    if not isinstance(delivery, dict):
        _fail("DELIVERY_REQUIRED", "cleanup 前必须提供 verify_delivery 回执（delivery 或 deliveryPath）")
    if delivery.get("ok") is not True or delivery.get("verdict") not in ("pass", "warn"):
        _fail("DELIVERY_NOT_PASSED",
              "verify_delivery 未通过，不能清理草稿备份；先重新打开目标并跑 verify_delivery")
    checks = delivery.get("checks")
    if isinstance(checks, list) and any(
            not isinstance(row, dict) or row.get("ok") is not True for row in checks):
        _fail("DELIVERY_NOT_PASSED", "verify_delivery 回执中仍有未通过项，不能清理草稿备份")
    dpath = delivery.get("path") or delivery.get("docPath")
    if not dpath or os.path.normcase(os.path.abspath(str(dpath))) != os.path.normcase(target):
        _fail("DELIVERY_MISMATCH", "verify_delivery 回执的目标路径与清理目标不一致")
    dsha = str(delivery.get("sha256") or "").strip().lower()
    if not dsha or dsha != target_sha.lower():
        _fail("DELIVERY_MISMATCH",
              "verify_delivery 回执的文件 sha256 与当前目标不一致；目标可能又被改过，需重新核验")
    return dsha


def _archive_destination(directory, source_path):
    name = os.path.basename(source_path)
    dest = os.path.join(directory, name)
    if not os.path.exists(dest):
        return dest
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(directory, "%s.%s" % (name, stamp))
    counter = 1
    while os.path.exists(dest):
        dest = os.path.join(directory, "%s.%s-%02d" % (name, stamp, counter))
        counter += 1
    return dest


def _action_cleanup(args):
    if not _as_bool(_get(args, "confirm")):
        _fail("CONFIRM_REQUIRED", "cleanup 必须显式 confirm:true")
    source = _get(args, "source", "sourcePath", "source_path",
                  "target", "targetPath", "target_path")
    journal_path = _get(args, "journalPath", "journal_path",
                        "transactionPath", "transaction_path")
    if journal_path:
        journal_path = os.path.abspath(os.path.expanduser(str(journal_path)))
    elif source:
        journal_path = _txn_path_for(source)
    else:
        _fail("BAD_REQUEST", "cleanup 需要 journalPath 或 source/target 路径")
    if not os.path.isfile(journal_path):
        _fail("TXN_NOT_FOUND", "交易日志不存在：%s" % journal_path)
    txn = _load_transaction(journal_path)
    if not isinstance(txn, dict):
        _fail("TXN_INVALID", "交易日志格式无效：%s" % journal_path)
    if txn.get("status") != "committed":
        _fail("TXN_NOT_COMMITTED",
              "只有 committed 交易可清理备份；当前状态 %s，请先 rollback 或处理交易"
              % txn.get("status"))
    target = _get(args, "target", "targetPath", "target_path",
                  default=(txn.get("target") or {}).get("path")
                  or (txn.get("source") or {}).get("path"))
    if not target:
        _fail("TXN_INVALID", "交易日志缺少目标路径")
    target = os.path.abspath(os.path.expanduser(str(target)))
    if source and os.path.normcase(os.path.abspath(str(source))) != os.path.normcase(target):
        _fail("TARGET_MISMATCH", "cleanup 的 source/target 与交易日志记录的目标不一致")
    if not os.path.isfile(target):
        _fail("FILE_NOT_FOUND", "目标文件不存在：%s" % target)
    target_sha = _sha256(target)
    delivery = _load_delivery(args)
    delivery_sha = _validate_cleanup_delivery(delivery, target, target_sha)

    backup = (txn.get("backup") or {}).get("path")
    backup = os.path.abspath(os.path.expanduser(str(backup))) if backup else None
    backup_exists = bool(backup and os.path.isfile(backup))
    expected_backup = (txn.get("backup") or {}).get("sha256")
    if backup_exists and expected_backup and _sha256(backup) != expected_backup:
        _fail("BACKUP_CHANGED", "备份文件 sha256 与交易日志不一致，拒绝清理")

    archive_dir = _get(args, "archiveDir", "archive_dir", "backupDir", "backup_dir")
    if archive_dir:
        archive_dir = os.path.abspath(os.path.expanduser(str(archive_dir)))
    dry_run = _as_bool(_get(args, "dryRun", "dry_run"), False)
    if dry_run:
        return {
            "schema": SCHEMA_CLEANUP,
            "action": "cleanup",
            "draft": True,
            "dryRun": True,
            "target": target,
            "targetSha256": target_sha,
            "backup": backup,
            "backupExists": backup_exists,
            "transactionPath": journal_path,
            "archiveDir": archive_dir,
            "delivery": {
                "verdict": delivery.get("verdict"),
                "verifiedAt": delivery.get("verifiedAt"),
                "sha256": delivery_sha,
            },
        }

    removed = []
    moved = []
    if archive_dir:
        os.makedirs(archive_dir, exist_ok=True)
        if backup_exists:
            dest = _archive_destination(archive_dir, backup)
            shutil.move(backup, dest)
            moved.append({"from": backup, "to": dest})
        dest_txn = _archive_destination(archive_dir, journal_path)
        shutil.move(journal_path, dest_txn)
        moved.append({"from": journal_path, "to": dest_txn})
    else:
        if backup_exists:
            os.remove(backup)
            removed.append(backup)
        os.remove(journal_path)
        removed.append(journal_path)
    return {
        "schema": SCHEMA_CLEANUP,
        "action": "cleanup",
        "draft": True,
        "cleaned": True,
        "target": target,
        "targetSha256": target_sha,
        "backup": backup,
        "transactionPath": journal_path,
        "removed": removed,
        "moved": moved,
        "remainingFiles": sorted(
            name for name in os.listdir(os.path.dirname(target) or ".")
            if os.path.abspath(os.path.join(os.path.dirname(target) or ".", name)) == target
            or "final-rebuild" in name.lower()),
        "delivery": {
            "verdict": delivery.get("verdict"),
            "verifiedAt": delivery.get("verifiedAt"),
            "sha256": delivery_sha,
        },
        "receipt": {"target": _file_receipt(target)},
    }


@op
def final_rebuild(args):
    """T58 定稿重建：plan / freeze / rebuild / verify / apply / rollback / cleanup / facts。"""
    args = args if isinstance(args, dict) else {}
    action = str(_get(args, "action", default="plan")).strip().lower()
    if action == "facts":
        return _action_facts(args)
    if action == "plan":
        return _action_plan(args)
    if action == "freeze":
        return _action_freeze(args)
    if action == "rebuild":
        return _action_rebuild(args)
    if action == "verify":
        return _action_verify(args)
    if action == "apply":
        return _action_apply(args)
    if action == "rollback":
        return _action_rollback(args)
    if action == "cleanup":
        return _action_cleanup(args)
    _fail("BAD_REQUEST",
          "action 必须是 facts / plan / freeze / rebuild / verify / apply / rollback / cleanup，收到 %r" % action)