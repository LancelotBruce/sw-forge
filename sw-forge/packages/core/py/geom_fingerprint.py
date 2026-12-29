"""T13 空间几何指纹内核（纯计算，不碰 COM）。

拆成三层，各自回答不同问题，禁止混成一个 hash：
  1. 形状身份（shapeHash）：体积 / 表面积 / 实体数 + 面、边内禀描述子的
     无序多重集。只收与刚体位移无关、与面/边枚举顺序无关的字段；中心、
     法向、轴向、特征名、Face1/Edge1 等全部剥掉。
  2. 空间位姿（poseHash）：原点 + 正交三轴 u/v/n，复用 T30 的 Frame 语义。
     位姿变化不会污染形状身份，形状不变只挪位置时 shapeHash 不变、poseHash 变。
  3. 容错匹配（match_entities）：旧/新实体描述子按“位置 + 朝向 + 尺寸”做
     一对一最优指派（Hungarian），显式返回未匹配与歧义；不做贪心最近匹配。

本模块只接受普通 Python 数据（dict/list），不读 SolidWorks；测试夹具
`scripts/regression_deep_fingerprint.py` 负责从 COM 文档取事实喂进来。
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

SCHEMA = "t13.v1"
DEFAULT_PRECISION = 6
HASH_LEN = 24

_KIND_ALIASES = {
    "freeform": "other",
    "nurbs": "other",
    "bspline": "other",
    "b-spline": "other",
    "line segment": "line",
    "line": "line",
    "arc": "circle",
    "circle": "circle",
}

_FACE_KEYS = (
    "area_mm2", "radius_mm", "major_radius_mm", "minor_radius_mm",
    "half_angle_deg", "height_mm", "loop_count", "edge_count",
)
_EDGE_KEYS = ("length_mm", "radius_mm", "arc_angle_deg")


class FingerprintError(ValueError):
    """指纹输入不合法；由调用方转成明确的错误码。"""

    def __init__(self, code: str, message: str):
        super().__init__("%s：%s" % (code, message))
        self.code = code
        self.message = message


def _finite(value: Any, name: str) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise FingerprintError("BAD_NUMBER", "%s 不是数字：%r" % (name, value)) from exc
    if math.isnan(num) or math.isinf(num):
        raise FingerprintError("BAD_NUMBER", "%s 含 NaN/Inf" % name)
    return num


def _round_num(value: Any, precision: int, name: str = "number") -> float:
    num = round(_finite(value, name), precision)
    return 0.0 if num == 0.0 else num


def _vec3(raw: Any, name: str, *, unit: bool = False,
          precision: int = DEFAULT_PRECISION) -> list[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        raise FingerprintError("BAD_VECTOR", "%s 需要 3 个数字，收到 %r" % (name, raw))
    vals = [_finite(raw[i], "%s[%d]" % (name, i)) for i in range(3)]
    if unit:
        norm = math.sqrt(sum(v * v for v in vals))
        if norm < 1e-12:
            raise FingerprintError("ZERO_VECTOR", "%s 不能是零向量" % name)
        vals = [v / norm for v in vals]
    return [_round_num(v, precision, name) for v in vals]


def _normalize_value(value: Any, precision: int = DEFAULT_PRECISION) -> Any:
    """递归规范化：浮点统一精度，去 -0.0，字典键按字符串排序。"""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return _round_num(value, precision)
    if isinstance(value, dict):
        return {
            str(k): _normalize_value(value[k], precision)
            for k in sorted(value, key=lambda x: str(x))
        }
    if isinstance(value, (list, tuple)):
        return [_normalize_value(v, precision) for v in value]
    raise FingerprintError("BAD_VALUE", "不支持的指纹字段类型：%s" % type(value).__name__)


def canonical_json(value: Any, precision: int = DEFAULT_PRECISION) -> str:
    normalized = _normalize_value(value, precision)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def stable_hash(value: Any, precision: int = DEFAULT_PRECISION,
                length: int = HASH_LEN) -> str:
    text = canonical_json(value, precision)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def normalize_pose(raw: Any, *, transform_kind: str = "transform2",
                   precision: int = DEFAULT_PRECISION) -> dict[str, Any] | None:
    """把 Frame / SW 变换矩阵规范成只含 origin_mm + u/v/n 的位姿。

    支持：
      * None → None
      * {"origin_mm": [...], "u": [...], "v": [...], "n": [...]}
      * {"transform16": [...]} / {"transform": [...]}（按 transform_kind 解释）
      * 直接传 12/16 元变换列表
    transform_kind:
      * "transform2"      SW IComponent2.Transform2 / 行主序 R + t（装配世界位姿）
      * "sketch"          SW ModelToSketchTransform 的旧约定（见 spatial.frame_from_transform）
      * "model_to_sketch" 模型→草图矩阵（见 spatial.frame_from_model_to_sketch）
    """
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        raw = {"transform16": list(raw)}
    if not isinstance(raw, dict):
        raise FingerprintError("BAD_POSE", "pose 需要 dict 或变换列表，收到 %r" % (raw,))
    if "frame" in raw and isinstance(raw["frame"], dict):
        raw = raw["frame"]

    if "transform16" in raw or "transform" in raw:
        import spatial  # 同包纯计算模块；延迟导入避免循环依赖

        mat = raw.get("transform16", raw.get("transform"))
        try:
            if transform_kind == "transform2":
                frame = spatial.pose_from_transform2(mat)
            elif transform_kind == "sketch":
                frame = spatial.frame_from_transform(mat)
            elif transform_kind == "model_to_sketch":
                frame = spatial.frame_from_model_to_sketch(mat)
            else:
                raise FingerprintError("BAD_TRANSFORM_KIND",
                                       "未知 transform_kind：%s" % transform_kind)
        except spatial.SpatialError as exc:
            raise FingerprintError(exc.code, exc.message) from exc
        raw = frame

    origin = raw.get("origin_mm", raw.get("translation_mm"))
    u = raw.get("u", raw.get("x"))
    v = raw.get("v", raw.get("y"))
    n = raw.get("n", raw.get("z"))
    if origin is None or u is None or v is None or n is None:
        raise FingerprintError("BAD_POSE",
                               "pose 需要 origin_mm 与 u/v/n（或 transform16）")
    try:
        import spatial

        frame = spatial.make_frame(origin, u, v, n, source="geom_fingerprint")
    except spatial.SpatialError as exc:
        raise FingerprintError(exc.code, exc.message) from exc
    return {
        "origin_mm": _vec3(frame["origin_mm"], "origin_mm", precision=precision),
        "u": _vec3(frame["u"], "u", unit=True, precision=precision),
        "v": _vec3(frame["v"], "v", unit=True, precision=precision),
        "n": _vec3(frame["n"], "n", unit=True, precision=precision),
    }


def _normalize_kind(raw: Any, default: str = "other") -> str:
    text = str(raw or default).strip().lower()
    return _KIND_ALIASES.get(text, text or default)


def _normalize_face(raw: Any, precision: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FingerprintError("BAD_FACE", "面描述需要 dict，收到 %r" % (raw,))
    out: dict[str, Any] = {"kind": _normalize_kind(
        raw.get("kind", raw.get("surface", raw.get("type"))), "other")}
    for key in _FACE_KEYS:
        alt = {"area_mm2": "area"}.get(key, key[:-3] if key.endswith("_mm") else None)
        val = raw.get(key, raw.get(alt) if alt else None)
        if val is None:
            continue
        if key in ("loop_count", "edge_count"):
            out[key] = int(val)
        else:
            out[key] = _round_num(val, precision, key)
    return out


def _normalize_edge(raw: Any, precision: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FingerprintError("BAD_EDGE", "边描述需要 dict，收到 %r" % (raw,))
    out: dict[str, Any] = {"kind": _normalize_kind(
        raw.get("kind", raw.get("curve", raw.get("type"))), "other")}
    for key in _EDGE_KEYS:
        alt = key[:-3] if key.endswith("_mm") else None
        val = raw.get(key, raw.get(alt) if alt else None)
        if val is not None:
            out[key] = _round_num(val, precision, key)
    return out


def _sum_optional(a: float | None, b: float | None) -> float | None:
    if a is None:
        return b
    if b is None:
        return a
    return a + b


def _aggregate_facts(facts: dict[str, Any], precision: int) -> dict[str, Any]:
    """把“单实体平铺 facts”或“bodies 列表”统一成扁平字段。"""
    raw_faces: list[Any] = []
    raw_edges: list[Any] = []
    volume: float | None = None
    area: float | None = None
    body_count: int | None = None

    bodies = facts.get("bodies")
    if bodies is not None:
        if not isinstance(bodies, list):
            raise FingerprintError("BAD_BODIES", "bodies 必须是列表")
        body_count = len(bodies)
        for body in bodies:
            if not isinstance(body, dict):
                continue
            raw_faces.extend(body.get("faces") or [])
            raw_edges.extend(body.get("edges") or [])
            if body.get("volume_mm3") is not None:
                volume = _sum_optional(volume, _finite(body["volume_mm3"], "volume_mm3"))
            if body.get("surface_area_mm2") is not None:
                area = _sum_optional(area, _finite(body["surface_area_mm2"], "surface_area_mm2"))
    else:
        raw_faces.extend(facts.get("faces") or [])
        raw_edges.extend(facts.get("edges") or [])

    if facts.get("volume_mm3") is not None:
        volume = _finite(facts["volume_mm3"], "volume_mm3")
    if facts.get("surface_area_mm2") is not None:
        area = _finite(facts["surface_area_mm2"], "surface_area_mm2")

    for key in ("body_count", "solid_count"):
        if facts.get(key) is not None:
            try:
                body_count = int(facts[key])
            except (TypeError, ValueError) as exc:
                raise FingerprintError("BAD_COUNT", "%s 必须是整数" % key) from exc
            break
    if body_count is None or body_count < 0:
        body_count = len(bodies) if isinstance(bodies, list) else (
            1 if (raw_faces or raw_edges or volume is not None) else 0
        )

    faces = sorted((_normalize_face(f, precision) for f in raw_faces),
                   key=lambda x: canonical_json(x, precision))
    edges = sorted((_normalize_edge(e, precision) for e in raw_edges),
                   key=lambda x: canonical_json(x, precision))
    return {
        "volume_mm3": None if volume is None else _round_num(volume, precision, "volume_mm3"),
        "surface_area_mm2": None if area is None else _round_num(area, precision, "surface_area_mm2"),
        "body_count": body_count,
        "faces": faces,
        "edges": edges,
    }


def _bbox_size_mm(facts: dict[str, Any], precision: int) -> list[float] | None:
    raw = facts.get("bbox_size_mm")
    if raw is None:
        box = facts.get("bbox")
        if isinstance(box, dict):
            if isinstance(box.get("size_mm"), (list, tuple)):
                raw = box.get("size_mm")
            elif isinstance(box.get("min_mm"), (list, tuple)) and isinstance(box.get("max_mm"), (list, tuple)):
                raw = [float(box["max_mm"][i]) - float(box["min_mm"][i]) for i in range(3)]
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        return None
    vals = sorted((abs(_finite(raw[i], "bbox_size_mm[%d]" % i)) for i in range(3)), reverse=True)
    return [_round_num(v, precision) for v in vals]


def build_fingerprint(facts: dict[str, Any], *,
                      pose: Any = None,
                      transform_kind: str = "transform2",
                      precision: int = DEFAULT_PRECISION) -> dict[str, Any]:
    """从几何事实生成三层指纹。

    facts 字段（可平铺，也可放 bodies 列表）：
      volume_mm3, surface_area_mm2, body_count/solid_count,
      faces: [{kind, area_mm2, radius_mm, ...}],
      edges: [{kind, length_mm, radius_mm, ...}],
      bbox: {size_mm:[dx,dy,dz]} / bbox_size_mm,
      feature_count, last_feature, pose / transform16。
    面/边里的中心、法向、轴向等位姿字段会被主动忽略，不要拿来污染 shapeHash。
    """
    if not isinstance(facts, dict):
        raise FingerprintError("BAD_FACTS", "facts 必须是 dict")
    shape = _aggregate_facts(facts, precision)
    if (shape["volume_mm3"] is None and shape["surface_area_mm2"] is None
            and not shape["faces"] and not shape["edges"]):
        raise FingerprintError("EMPTY_FACTS",
                               "没有可指纹化的几何事实（至少给体积/面积或面/边描述）")

    topology_core = {"body_count": shape["body_count"],
                     "faces": shape["faces"], "edges": shape["edges"]}
    metrics_core = {"volume_mm3": shape["volume_mm3"],
                    "surface_area_mm2": shape["surface_area_mm2"]}
    shape_core = {"topology": topology_core, "metrics": metrics_core}

    raw_pose = pose
    if raw_pose is None:
        raw_pose = facts.get("pose", facts.get("transform16", facts.get("transform")))
    norm_pose = normalize_pose(raw_pose, transform_kind=transform_kind, precision=precision)

    face_kinds: dict[str, int] = {}
    for face in shape["faces"]:
        face_kinds[face["kind"]] = face_kinds.get(face["kind"], 0) + 1
    edge_kinds: dict[str, int] = {}
    for edge in shape["edges"]:
        edge_kinds[edge["kind"]] = edge_kinds.get(edge["kind"], 0) + 1

    metrics = {
        "volume_mm3": shape["volume_mm3"],
        "surface_area_mm2": shape["surface_area_mm2"],
        "body_count": shape["body_count"],
        "face_count": len(shape["faces"]),
        "edge_count": len(shape["edges"]),
        "faceKinds": {k: face_kinds[k] for k in sorted(face_kinds)},
        "edgeKinds": {k: edge_kinds[k] for k in sorted(edge_kinds)},
    }
    meta: dict[str, Any] = {}
    for key in ("feature_count", "last_feature"):
        if facts.get(key) is not None:
            meta[key] = facts[key]
    if "feature_count" not in meta and isinstance(facts.get("features"), int):
        meta["feature_count"] = facts["features"]
    if "solids" in facts and "solid_count" not in meta:
        try:
            meta["solid_count"] = int(facts["solids"])
        except (TypeError, ValueError):
            pass

    return {
        "schema": SCHEMA,
        "shapeHash": stable_hash(shape_core, precision),
        "topologyHash": stable_hash(topology_core, precision),
        "metricsHash": stable_hash(metrics_core, precision),
        "poseHash": None if norm_pose is None else stable_hash(norm_pose, precision),
        "hasPose": norm_pose is not None,
        "metrics": metrics,
        "envelope": {"bboxSizeSortedMm": _bbox_size_mm(facts, precision)},
        "pose": norm_pose,
        "meta": meta,
    }


def _axis_angle_deg(a: list[float], b: list[float]) -> float:
    dot = sum(float(a[i]) * float(b[i]) for i in range(3))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    if norm < 1e-12:
        return 0.0
    c = max(-1.0, min(1.0, dot / norm))
    return math.degrees(math.acos(c))


def pose_delta(before: dict[str, Any] | None,
               after: dict[str, Any] | None) -> dict[str, Any] | None:
    """两个 Frame 的平移/旋转差；旋转差取三轴夹角最大值（度）。"""
    if not before or not after:
        return None
    oa = before.get("origin_mm") or [0.0, 0.0, 0.0]
    ob = after.get("origin_mm") or [0.0, 0.0, 0.0]
    delta = [float(ob[i]) - float(oa[i]) for i in range(3)]
    trans = math.sqrt(sum(x * x for x in delta))
    angles = {
        axis: _axis_angle_deg(before.get(axis) or [0, 0, 0],
                              after.get(axis) or [0, 0, 0])
        for axis in ("u", "v", "n")
    }
    return {
        "originDeltaMm": [round(x, 6) + 0.0 for x in delta],
        "translationMm": round(trans, 6),
        "axisAngleDeg": {k: round(v, 6) for k, v in angles.items()},
        "maxAxisAngleDeg": round(max(angles.values()), 6),
    }


def _delta(a: Any, b: Any) -> float | None:
    if a is None or b is None:
        return None
    try:
        return round(float(b) - float(a), 6) + 0.0
    except (TypeError, ValueError):
        return None


def diff_fingerprints(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """对比两次指纹，给哈希变化 + 可读数值差；不把容差判断藏在里面。"""
    for name, fp in (("before", before), ("after", after)):
        if not isinstance(fp, dict) or fp.get("schema") != SCHEMA:
            raise FingerprintError("BAD_FINGERPRINT", "%s 不是 %s 指纹" % (name, SCHEMA))
    bm = before.get("metrics") or {}
    am = after.get("metrics") or {}
    deltas = {
        "volume_mm3": _delta(bm.get("volume_mm3"), am.get("volume_mm3")),
        "surface_area_mm2": _delta(bm.get("surface_area_mm2"), am.get("surface_area_mm2")),
        "body_count": _delta(bm.get("body_count"), am.get("body_count")),
        "face_count": _delta(bm.get("face_count"), am.get("face_count")),
        "edge_count": _delta(bm.get("edge_count"), am.get("edge_count")),
    }
    be = (before.get("envelope") or {}).get("bboxSizeSortedMm")
    ae = (after.get("envelope") or {}).get("bboxSizeSortedMm")
    if isinstance(be, list) and isinstance(ae, list) and len(be) == len(ae):
        deltas["bboxSizeSortedMm"] = [round(float(ae[i]) - float(be[i]), 6) + 0.0
                                      for i in range(len(be))]

    topo_changed = before.get("topologyHash") != after.get("topologyHash")
    metrics_changed = before.get("metricsHash") != after.get("metricsHash")
    shape_changed = before.get("shapeHash") != after.get("shapeHash")
    pose_changed = before.get("poseHash") != after.get("poseHash")
    return {
        "schema": SCHEMA,
        "changed": shape_changed or pose_changed,
        "shapeChanged": shape_changed,
        "topologyChanged": topo_changed,
        "metricsChanged": metrics_changed,
        "poseChanged": pose_changed,
        "hashes": {
            "shapeHash": [before.get("shapeHash"), after.get("shapeHash")],
            "topologyHash": [before.get("topologyHash"), after.get("topologyHash")],
            "metricsHash": [before.get("metricsHash"), after.get("metricsHash")],
            "poseHash": [before.get("poseHash"), after.get("poseHash")],
        },
        "deltas": deltas,
        "poseDelta": pose_delta(before.get("pose"), after.get("pose")),
    }


def _entity(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FingerprintError("BAD_ENTITY", "实体描述需要 dict，收到 %r" % (raw,))
    center = raw.get("center_mm", raw.get("center", raw.get("point_mm", raw.get("origin_mm"))))
    direction = raw.get("normal", raw.get("axis", raw.get("dir", raw.get("direction"))))
    return {
        "id": raw.get("id", raw.get("name", index)),
        "kind": _normalize_kind(raw.get("kind", raw.get("surface", raw.get("type"))), ""),
        "center": None if center is None else [float(center[i]) for i in range(3)],
        "direction": None if direction is None else [float(direction[i]) for i in range(3)],
        "area": None if raw.get("area_mm2", raw.get("area")) is None else _finite(
            raw.get("area_mm2", raw.get("area")), "area"),
        "length": None if raw.get("length_mm", raw.get("length")) is None else _finite(
            raw.get("length_mm", raw.get("length")), "length"),
        "radius": None if raw.get("radius_mm", raw.get("radius")) is None else _finite(
            raw.get("radius_mm", raw.get("radius")), "radius"),
    }


def _pair_score(a: dict[str, Any], b: dict[str, Any], *,
                max_distance_mm: float, max_angle_deg: float,
                max_size_rel_diff: float, max_radius_mm: float,
                position_weight: float, angle_weight: float,
                area_weight: float, length_weight: float,
                radius_weight: float, directed: bool) -> dict[str, Any] | None:
    if a["kind"] and b["kind"] and a["kind"] != b["kind"]:
        return None
    info: dict[str, Any] = {"distance_mm": None, "angle_deg": None,
                            "areaRelativeDiff": None, "lengthRelativeDiff": None,
                            "radiusDeltaMm": None}
    total = 0.0

    if (a["center"] is None) != (b["center"] is None):
        return None
    if a["center"] is not None:
        dist = math.sqrt(sum((a["center"][i] - b["center"][i]) ** 2 for i in range(3)))
        if dist > max_distance_mm:
            return None
        info["distance_mm"] = round(dist, 6)
        total += position_weight * dist

    if (a["direction"] is None) != (b["direction"] is None):
        return None
    if a["direction"] is not None:
        na = math.sqrt(sum(v * v for v in a["direction"]))
        nb = math.sqrt(sum(v * v for v in b["direction"]))
        if na < 1e-12 or nb < 1e-12:
            return None
        dot = sum(a["direction"][i] * b["direction"][i] for i in range(3)) / (na * nb)
        c = max(-1.0, min(1.0, dot if directed else abs(dot)))
        angle = math.degrees(math.acos(c))
        if angle > max_angle_deg:
            return None
        info["angle_deg"] = round(angle, 6)
        total += angle_weight * angle

    for key, weight, info_key, is_radius in (
        ("area", area_weight, "areaRelativeDiff", False),
        ("length", length_weight, "lengthRelativeDiff", False),
    ):
        if (a[key] is None) != (b[key] is None):
            return None
        if a[key] is not None:
            denom = max(1e-9, abs(a[key]), abs(b[key]))
            rel = abs(a[key] - b[key]) / denom
            if rel > max_size_rel_diff:
                return None
            info[info_key] = round(rel, 6)
            total += weight * rel

    if (a["radius"] is None) != (b["radius"] is None):
        return None
    if a["radius"] is not None:
        diff = abs(a["radius"] - b["radius"])
        if diff > max_radius_mm:
            return None
        info["radiusDeltaMm"] = round(diff, 6)
        total += radius_weight * diff

    info["score"] = round(total, 6)
    return info


def _hungarian(cost: list[list[float]]) -> list[int]:
    """方/宽矩阵最小代价指派（行数 <= 列数），返回每行被指派的列号。"""
    n = len(cost)
    if n == 0:
        return []
    m = len(cost[0])
    if m < n:
        raise FingerprintError("BAD_MATRIX", "Hungarian 需要列数 >= 行数")
    inf = float("inf")
    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                if cur < minv[j]:
                    minv[j] = cur
                    way[j] = j0
                if minv[j] < delta:
                    delta = minv[j]
                    j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    assignment = [-1] * n
    for j in range(1, m + 1):
        if p[j] != 0:
            assignment[p[j] - 1] = j - 1
    return assignment


def match_entities(old: list[dict[str, Any]], new: list[dict[str, Any]], *,
                   max_distance_mm: float = 0.5,
                   max_angle_deg: float = 15.0,
                   max_size_rel_diff: float = 0.15,
                   max_radius_mm: float = 0.5,
                   ambiguity_margin_mm: float = 0.1,
                   position_weight: float = 1.0,
                   angle_weight: float = 0.02,
                   area_weight: float = 1.0,
                   length_weight: float = 1.0,
                   radius_weight: float = 2.0,
                   directed: bool = False,
                   unmatched_cost_mm: float | None = None) -> dict[str, Any]:
    """旧/新实体一对一指派，带硬门槛、未匹配与歧义报告。

    score 单位近似 mm：位置距离 + 朝向/尺寸惩罚。所有门槛内才算候选；
    每行可指派到“未匹配”虚拟列（代价 unmatched_cost_mm），因此宁可留空
    也不硬配。匹配后若同一旧实体存在分数差 <= ambiguity_margin_mm 的
    第二候选，记入 ambiguous，不假装唯一。
    """
    old_items = [_entity(item, i) for i, item in enumerate(old or [])]
    new_items = [_entity(item, i) for i, item in enumerate(new or [])]
    n_old, n_new = len(old_items), len(new_items)
    if n_old == 0 or n_new == 0:
        return {
            "schema": SCHEMA,
            "matched": [],
            "unmatchedOld": [x["id"] for x in old_items],
            "unmatchedNew": [x["id"] for x in new_items],
            "ambiguous": [],
            "hasAmbiguity": False,
            "counts": {"old": n_old, "new": n_new, "matched": 0,
                       "unmatchedOld": n_old, "unmatchedNew": n_new, "ambiguous": 0},
        }

    if unmatched_cost_mm is None:
        unmatched_cost_mm = (
            position_weight * max_distance_mm
            + angle_weight * max_angle_deg
            + max(area_weight, length_weight) * max_size_rel_diff
            + radius_weight * max_radius_mm
            + 1e-6
        )
    info = [[None] * n_new for _ in range(n_old)]
    for i, a in enumerate(old_items):
        for j, b in enumerate(new_items):
            info[i][j] = _pair_score(
                a, b,
                max_distance_mm=max_distance_mm, max_angle_deg=max_angle_deg,
                max_size_rel_diff=max_size_rel_diff, max_radius_mm=max_radius_mm,
                position_weight=position_weight, angle_weight=angle_weight,
                area_weight=area_weight, length_weight=length_weight,
                radius_weight=radius_weight, directed=directed,
            )

    disallowed_cost = max(unmatched_cost_mm * 4.0, 1e6)
    cols = n_new + n_old  # 后 n_old 列是未匹配虚拟列
    cost = []
    for i in range(n_old):
        row = []
        for j in range(n_new):
            row.append(info[i][j]["score"] if info[i][j] is not None else disallowed_cost)
        row.extend([unmatched_cost_mm] * n_old)
        cost.append(row)
    assignment = _hungarian(cost)

    matched: list[dict[str, Any]] = []
    unmatched_old: list[Any] = []
    ambiguous: list[dict[str, Any]] = []
    row_to_col: dict[int, int] = {}
    col_to_row: dict[int, int] = {}
    for i, col in enumerate(assignment):
        if col < 0 or col >= n_new or info[i][col] is None:
            unmatched_old.append(old_items[i]["id"])
            continue
        row_to_col[i] = col
        col_to_row[col] = i

    for i, col in sorted(row_to_col.items()):
        pair = info[i][col]
        matched.append({
            "oldId": old_items[i]["id"],
            "newId": new_items[col]["id"],
            "kind": old_items[i]["kind"] or new_items[col]["kind"],
            "score": pair["score"],
            "distance_mm": pair["distance_mm"],
            "angle_deg": pair["angle_deg"],
            "areaRelativeDiff": pair["areaRelativeDiff"],
            "lengthRelativeDiff": pair["lengthRelativeDiff"],
            "radiusDeltaMm": pair["radiusDeltaMm"],
        })
        # 歧义只在“换一个候选仍然可行”时报告：候选未匹配，或候选当前
        # 配到的旧实体也能接收当前这个新实体（可交换）。否则像 A->X、B->Y
        # 这种虽然 B 到 X 也很近，但 A 接不了 Y，全局解仍唯一。
        for k in range(n_new):
            if k == col or info[i][k] is None:
                continue
            p = col_to_row.get(k)
            if p is None:
                margin = round(info[i][k]["score"] - pair["score"], 6)
            else:
                if p == i or info[p][col] is None:
                    continue
                alt_cost = info[i][k]["score"] + info[p][col]["score"]
                cur_cost = pair["score"] + info[p][k]["score"]
                margin = round(alt_cost - cur_cost, 6)
            if margin <= ambiguity_margin_mm:
                ambiguous.append({
                    "oldId": old_items[i]["id"],
                    "matchedId": new_items[col]["id"],
                    "alternativeId": new_items[k]["id"],
                    "scoreMarginMm": margin,
                })
    unmatched_new = [new_items[j]["id"] for j in range(n_new) if j not in col_to_row]
    return {
        "schema": SCHEMA,
        "matched": matched,
        "unmatchedOld": unmatched_old,
        "unmatchedNew": unmatched_new,
        "ambiguous": ambiguous,
        "hasAmbiguity": bool(ambiguous),
        "counts": {
            "old": n_old, "new": n_new, "matched": len(matched),
            "unmatchedOld": len(unmatched_old), "unmatchedNew": len(unmatched_new),
            "ambiguous": len(ambiguous),
        },
    }