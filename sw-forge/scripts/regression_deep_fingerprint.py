# -*- coding: utf-8 -*-
"""T13 深度/空间几何指纹实机夹具（10 个代表写操作 opt-in）。

设计边界（与 T13 条目一致）：
  * 只在**夹具**里开深度指纹，`geom_assert` 的默认轻量快照（特征数/实体数）
    一个字节都不改，日常 `sw_op` 不被拖慢；
  * 深度快照 = `geom_fingerprint.build_fingerprint` 的三层（shapeHash /
    poseHash / match_entities），事实来源全部是只读 COM 读；
  * 每个案例都在**基体零件的一份副本**上跑，改完 `discard=True` 关掉，
    基体文件不被污染，案例之间互不影响；不保存、不动用户已打开的文档。

用法（需要正在运行的 SolidWorks + 带 pywin32 的解释器）：
    python scripts/regression_deep_fingerprint.py            # 实机跑全部 10 个案例
    python scripts/regression_deep_fingerprint.py --case C05 # 只跑一个
    python scripts/regression_deep_fingerprint.py --check    # 零 COM，自检评估层
    python scripts/regression_deep_fingerprint.py --keep     # 保留副本与基体文件
    python scripts/regression_deep_fingerprint.py --impact   # 每案附 T36 变更影响包
    python scripts/regression_deep_fingerprint.py --probe-t59  # 只跑 T59 重取方向边探针

报告写到 `work/out/t13_deep_fingerprint_<ts>.json`（schema `t13.deep.v1`）。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))


def _default_work_root() -> Path:
    env = os.environ.get("SW_FORGE_WORK")
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "sw-forge" / "work"
    return ROOT.parent / "work"


WORK_ROOT = _default_work_root()
WORK_DIR = WORK_ROOT / "tests" / "t13_deep"
OUT_DIR = WORK_ROOT / "out"

# 基体尺寸（mm）；基体 = 100×60×20 板 + Ø8 通孔
BASE_W, BASE_H, BASE_T = 100.0, 60.0, 20.0
HOLE8_MM = 8.0
VOL_PLATE = BASE_W * BASE_H * BASE_T
VOL_HOLE8 = 3.141592653589793 * (HOLE8_MM / 2.0) ** 2 * BASE_T


# ------------------------------------------------------------------ 运行环境

def _bootstrap_ops():
    """按包的 py 目录拼 SW_FORGE_OP_PATH，加载桥的 op 表（与宿主同一张表）。"""
    import os

    dirs = []
    for pkg in sorted((ROOT / "packages").iterdir()):
        py = pkg / "py"
        if py.is_dir():
            dirs.append(str(py))
    os.environ["SW_FORGE_OP_PATH"] = os.pathsep.join(dirs)

    import forge_server  # noqa: E402  设置 sw_forge_runtime 后才可 import ops_*

    ops, sources = forge_server.load_ops()
    return ops, sources


class Harness:
    """持有 ops 表 + SW 连接 + 临时目录。"""

    def __init__(self, keep: bool = False):
        import sw_com  # noqa: E402

        self.sw_com = sw_com
        self.ops, self.sources = _bootstrap_ops()
        self.keep = keep
        self.sw = None
        self.base_path = None
        self.base_title = ""
        self.geo = {}
        self.cases_run = []

    # -- COM 生命周期 ------------------------------------------------

    def connect(self):
        self.sw = self.sw_com.connect()
        return self.sw

    def new_part(self):
        return self.sw_com.new_scratch_part(self.sw)

    def open_part(self, path: Path):
        doc, errs, warns = self.sw_com.open_document_by_path(
            self.sw, str(path), self.sw_com.SW_DOC_PART)
        if doc is None:
            raise RuntimeError("OPEN_FAILED：%s errors=%s" % (path, errs))
        return doc

    def close(self, doc):
        try:
            self.sw_com.close_document(self.sw, doc, discard=True)
        except Exception:  # noqa: BLE001
            pass

    # -- 写 op 调用（与 run_op 同一种 handler 语义，只是不带守卫）------

    def call(self, op, args, doc=None):
        t0 = time.perf_counter()
        handler = self.ops.get(op)
        if handler is None:
            raise RuntimeError("UNKNOWN_OP：%s" % op)
        batched = False
        try:
            try:
                self.sw_com.begin_op_batch(op, doc=doc, pause_graphics=True)
                batched = True
            except Exception:  # noqa: BLE001  批量只是加速，失败照跑
                batched = False
            try:
                data = handler(args)
            finally:
                if batched:
                    try:
                        self.sw_com.end_op_batch()
                    except Exception:  # noqa: BLE001
                        pass
            return {"ok": True, "data": data,
                    "ms": int((time.perf_counter() - t0) * 1000)}
        except self.sw_com.SwError as exc:
            text = str(exc)
            code, _, message = text.partition("：")
            return {"ok": False, "code": code or "SW_ERROR",
                    "message": message or text,
                    "ms": int((time.perf_counter() - t0) * 1000)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "code": "PY_ERROR",
                    "message": "%s: %s" % (type(exc).__name__, exc),
                    "ms": int((time.perf_counter() - t0) * 1000)}


# ------------------------------------------------------------------ 深度快照

CONCAVE_DOT = 0.5   # 均值点积超过这个量级才敢判凹凸；介于之间算"未知"


def _face_tess_norms(sw_com, face):
    """面片法向数组。

    SW2025 实测：`GetTessNorms` 在 pywin32 上表现为**属性**（直接给 tuple），
    `face.GetTessNorms` 一切正常但**不能加括号调用**（加了报 tuple not callable）；
    老版本若当方法暴露，退回按方法取。取不到返回 None。
    """
    raw = None
    try:
        raw = face.GetTessNorms
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None or not hasattr(raw, "__len__"):
        try:
            raw = sw_com._value(face, "GetTessNorms")
        except Exception:  # noqa: BLE001
            return None
    if callable(raw):
        try:
            raw = raw()
        except Exception:  # noqa: BLE001
            return None
    try:
        return [float(v) for v in list(raw or [])]
    except Exception:  # noqa: BLE001
        return None


def _cylinder_concave(sw_com, face, origin, axis):
    """圆柱面凹凸判定（给 T36 分"孔"和"圆角/凸台"用）。

    口径：取面片法向（`GetTessNorms`）与"从轴线指向该点"的径向做点积、算均值。
    实测内凹孔面 ≈ -1.0、外凸圆角圆柱面 ≈ +1.0，故均值 ≤ -0.5 判内凹、≥ +0.5 判
    外凸，中间算"未知"。读不到返回 None，由调用方决定"未知就不硬报孔"。

    两个实机坑（都踩过）：
      * `GetTessTriangles` 必须传 **False**（模型单位 mm、0.0001 mm 精度）；传 True
        返回米且只有 0.1 mm 粒度，方向会被量化噪声吃掉（实测均值 -0.03）；
      * 顶点数组是**每三角形 9 个浮点**（3 顶点 × XYZ），**不含法向**；按 12 或 6
        步长读会错位，算出来的点积是无意义的小数。
    """
    try:
        tess = [float(v) for v in list(sw_com._value(face, "GetTessTriangles", False) or [])]
    except Exception:  # noqa: BLE001
        return None
    norms = _face_tess_norms(sw_com, face)
    if norms is None or origin is None or axis is None:
        return None
    if len(tess) < 9 or len(norms) < 9:
        return None
    ax = [float(a) for a in axis[:3]]
    norm = math.sqrt(sum(c * c for c in ax))
    if norm <= 0.0:
        return None
    ax = [c / norm for c in ax]
    o = [float(v) for v in origin[:3]]
    total, count = 0.0, 0
    limit = min(len(tess), len(norms))
    for i in range(0, limit - 2, 3):
        p = tess[i:i + 3]
        n = norms[i:i + 3]
        v = (p[0] - o[0], p[1] - o[1], p[2] - o[2])
        t = v[0] * ax[0] + v[1] * ax[1] + v[2] * ax[2]
        r = (v[0] - t * ax[0], v[1] - t * ax[1], v[2] - t * ax[2])
        rn = math.sqrt(r[0] ** 2 + r[1] ** 2 + r[2] ** 2)
        if rn <= 1e-9:
            continue
        nl = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
        if nl <= 1e-12:
            continue
        total += (n[0] * r[0] + n[1] * r[1] + n[2] * r[2]) / (rn * nl)
        count += 1
    if not count:
        return None
    mean = total / count
    if mean <= -CONCAVE_DOT:
        return True
    if mean >= CONCAVE_DOT:
        return False
    return None


def _faces_facts(sw_com, sw_read, doc):
    """面级事实：kind / 面积 / 半径 / 面箱中心（中心只给匹配用，不进 shapeHash）。"""
    faces = []
    idx = 0
    for body in _solid_bodies(sw_com, doc):
        try:
            raw = list(sw_com._value(body, "GetFaces") or [])
        except Exception:  # noqa: BLE001
            raw = []
        for face in raw:
            kind, origin, axis, radius, _fname = sw_read._t54_surface_meta(
                face, with_feature=False)
            area = None
            try:
                area = float(sw_com._value(face, "GetArea")) / (sw_com.MM * sw_com.MM)
            except Exception:  # noqa: BLE001
                area = None
            center = None
            try:
                box = [float(v) for v in list(sw_com._value(face, "GetBox") or [])[:6]]
                if len(box) >= 6:
                    center = [round((box[i] + box[i + 3]) / 2.0 / sw_com.MM, 4)
                              for i in range(3)]
            except Exception:  # noqa: BLE001
                center = None
            faces.append({
                "id": "f%d" % idx,
                "kind": kind,
                "area_mm2": None if area is None else round(area, 4),
                "radius_mm": radius,
                "center_mm": center,
                # T36 用：圆柱面是内凹（孔）还是外凸（圆角/凸台）；其他面种不判。
                "concave": (_cylinder_concave(sw_com, face, origin, axis)
                            if kind == "cylinder" else None),
            })
            idx += 1
    return faces


def _edge_facts_one(sw_com, edge):
    """一条边的轻量事实（不含相邻面：夹具只要形状身份，不要特征归属）。

    口径与 `sw_read._t54_edge_detail` 一致，但省掉圆边的相邻面查询——
    那是 T54 孔位验收要的上下文，这里每多一次 GetSurface 都在拖慢深快照。
    """
    mm = sw_com.MM
    lo = hi = None
    try:
        cpd = sw_com._value(edge, "GetCurveParams3")
        if cpd is not None:
            lo = float(sw_com._value(cpd, "UMinValue"))
            hi = float(sw_com._value(cpd, "UMaxValue"))
    except Exception:  # noqa: BLE001
        pass
    curve = None
    try:
        curve = sw_com._value(edge, "GetCurve")
    except Exception:  # noqa: BLE001
        curve = None
    if curve is None:
        return {"kind": "other", "length_mm": None, "radius_mm": None,
                "center_mm": None}
    is_line = is_circle = False
    try:
        is_line = bool(sw_com._value(curve, "IsLine"))
    except Exception:  # noqa: BLE001
        pass
    try:
        is_circle = bool(sw_com._value(curve, "IsCircle"))
    except Exception:  # noqa: BLE001
        pass
    kind = "circle" if is_circle else ("line" if is_line else "other")
    length = None
    if lo is not None and hi is not None:
        try:
            length = round(abs(float(sw_com._value(curve, "GetLength", lo, hi))) / mm, 4)
        except Exception:  # noqa: BLE001
            length = None
    center = None
    if lo is not None and hi is not None:
        try:
            q = sw_com._value(curve, "Evaluate2", (lo + hi) / 2.0, 0)
            if q is not None and len(list(q)) >= 3:
                vals = list(q)
                center = [round(float(vals[0]) / mm, 4), round(float(vals[1]) / mm, 4),
                          round(float(vals[2]) / mm, 4)]
        except Exception:  # noqa: BLE001
            center = None
    radius = None
    if is_circle:
        try:
            vals = [float(v) for v in list(sw_com._value(curve, "CircleParams"))]
            if len(vals) >= 7:
                center = [round(vals[0] / mm, 4), round(vals[1] / mm, 4),
                          round(vals[2] / mm, 4)]
                radius = round(vals[6] / mm, 4)
        except Exception:  # noqa: BLE001
            radius = None
    return {"kind": kind, "length_mm": length, "radius_mm": radius,
            "center_mm": center}


def _edges_facts(sw_com, doc):
    """边级事实：曲线类型 / 长度 / 圆半径 / 中点。"""
    edges = []
    idx = 0
    for body in _solid_bodies(sw_com, doc):
        try:
            raw = list(sw_com._value(body, "GetEdges") or [])
        except Exception:  # noqa: BLE001
            raw = []
        for edge in raw:
            try:
                rec = _edge_facts_one(sw_com, edge)
            except Exception:  # noqa: BLE001
                continue
            rec["id"] = "e%d" % idx
            edges.append(rec)
            idx += 1
    return edges


def _solid_bodies(sw_com, doc):
    for visible in (False, True):
        try:
            bodies = list(sw_com._value(doc, "GetBodies2", 0, visible) or [])
        except Exception:  # noqa: BLE001
            bodies = []
        if bodies:
            return bodies
    return []


def shallow_snapshot(sw_com, doc) -> dict:
    """与 geom_assert._snapshot 同口径的两个便宜读数（opt-in 成本对照用）。"""
    t0 = time.perf_counter()
    feats = -1
    try:
        feats = int(sw_com._value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        feats = -1
    solids = len(_solid_bodies(sw_com, doc))
    return {"features": feats, "solids": solids,
            "ms": round((time.perf_counter() - t0) * 1000.0, 2), "kind": "shallow"}


def deep_snapshot(sw_com, sw_read, gf, doc) -> dict:
    """完整几何事实 → t13.v1 三层指纹。空文档给零指纹（不是错误）。"""
    t0 = time.perf_counter()
    facts = {}
    bodies_now = _solid_bodies(sw_com, doc)
    try:
        mp = sw_read.mass_properties(doc)
        facts["volume_mm3"] = mp.get("volume_mm3")
        facts["surface_area_mm2"] = mp.get("surface_area_mm2")
    except Exception as exc:  # noqa: BLE001
        if bodies_now:
            return {"error": "MASS_FAILED：%s" % exc}
        facts["volume_mm3"] = 0.0
        facts["surface_area_mm2"] = 0.0
    box = sw_read.solid_box_mm(doc)
    if box is not None:
        facts["bbox"] = {"min_mm": box["min_mm"], "max_mm": box["max_mm"],
                         "size_mm": box["size_mm"]}
    bodies = _solid_bodies(sw_com, doc)
    facts["body_count"] = len(bodies)
    faces = _faces_facts(sw_com, sw_read, doc)
    edges = _edges_facts(sw_com, doc)
    facts["faces"] = faces
    facts["edges"] = edges
    try:
        facts["feature_count"] = int(sw_com._value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        pass

    # 零件位姿 = 实体包围盒中心 + 全局三轴；shapeHash 不含中心，故刚体位移只动 poseHash。
    pose = None
    if box is not None:
        pose = {
            "origin_mm": [round((box["min_mm"][i] + box["max_mm"][i]) / 2.0, 4)
                          for i in range(3)],
            "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0], "n": [0.0, 0.0, 1.0],
        }
    fp = gf.build_fingerprint(facts, pose=pose)
    fp["emptyDoc"] = (not faces and not edges)
    return {
        "fingerprint": fp,
        "facts": {k: facts[k] for k in ("volume_mm3", "surface_area_mm2",
                                        "body_count", "feature_count") if k in facts},
        "bbox": box,
        "faces": faces,
        "edges": edges,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "kind": "deep",
    }


# ------------------------------------------------------------------ T36 影响分析

WANT_IMPACT = False


def _impact_facts(snap):
    """把 deep_snapshot 的拆开字段拼回 change_impact 需要的 facts 形状。"""
    facts = dict(snap.get("facts") or {})
    box = snap.get("bbox")
    if box:
        facts["bbox"] = {"min_mm": box["min_mm"], "max_mm": box["max_mm"],
                         "size_mm": box["size_mm"]}
    facts["faces"] = [dict(x) for x in (snap.get("faces") or [])]
    facts["edges"] = [dict(x) for x in (snap.get("edges") or [])]
    return facts


def _impact_pose(snap):
    """零件位姿 = 实体包围盒中心 + 全局三轴（与 deep_snapshot 同口径）。"""
    box = snap.get("bbox")
    if not box:
        return None
    return {
        "origin_mm": [round((box["min_mm"][i] + box["max_mm"][i]) / 2.0, 4) for i in range(3)],
        "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0], "n": [0.0, 0.0, 1.0],
    }


def build_impact(before, after) -> dict:
    import change_impact as ci
    return ci.analyze(_impact_facts(before), _impact_facts(after),
                      before_pose=_impact_pose(before), after_pose=_impact_pose(after))


# ------------------------------------------------------------------ 断言层

def near(a, b, rel=0.01, abs_mm3=1.0) -> bool:
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= max(abs_mm3, abs(float(b)) * rel)


def _fv(ctx, key):
    return (ctx["after"]["fingerprint"]["metrics"] or {}).get(key)


def check_volume(ctx, expect, tol_rel=0.02):
    """expect<0 表示"应该少这么多"，>0 表示"应该多这么多"，=0 表示"应完全不变"。"""
    d = (ctx["diff"]["deltas"] or {}).get("volume_mm3")
    if d is None:
        return False, "体积差读不到"
    if expect == 0:
        return abs(d) <= max(1e-6, abs(float(
            (ctx["before"]["fingerprint"]["metrics"] or {}).get("volume_mm3") or 0.0)) * tol_rel), \
            "体积 Δ=%.3f（要求不变）" % d
    if expect < 0 and not (d < 0 and abs(d - expect) <= abs(expect) * tol_rel + 1.0):
        return False, "体积应降约 %.1f，实际 Δ=%.3f" % (expect, d)
    if expect > 0 and not (d > 0 and abs(d - expect) <= abs(expect) * tol_rel + 1.0):
        return False, "体积应升约 %.1f，实际 Δ=%.3f" % (expect, d)
    return True, "体积 Δ=%.3f（目标 %.1f）" % (d, expect)


def check_volume_sign(ctx, sign):
    d = (ctx["diff"]["deltas"] or {}).get("volume_mm3")
    if d is None:
        return False, "体积差读不到"
    ok = (d < 0) if sign < 0 else (d > 0)
    return ok, "体积 Δ=%.3f（要求%s）" % (d, "下降" if sign < 0 else "上升")


def check_shape(ctx, changed):
    got = bool(ctx["diff"]["shapeChanged"])
    return got == bool(changed), "shapeChanged=%s（要求 %s）" % (got, changed)


def check_pose(ctx, changed):
    got = bool(ctx["diff"]["poseChanged"])
    return got == bool(changed), "poseChanged=%s（要求 %s）" % (got, changed)


def check_face_kind_delta(ctx, kind, delta):
    b = (ctx["before"]["fingerprint"]["metrics"].get("faceKinds") or {}).get(kind, 0)
    a = (ctx["after"]["fingerprint"]["metrics"].get("faceKinds") or {}).get(kind, 0)
    return (a - b) == delta, "%s 面数 %d→%d（要求 %+d）" % (kind, b, a, delta)


def check_faces(ctx, expect):
    a = _fv(ctx, "face_count")
    return a == expect, "面数=%s（要求 %s）" % (a, expect)


def check_edges(ctx, expect):
    a = _fv(ctx, "edge_count")
    return a == expect, "边数=%s（要求 %s）" % (a, expect)


def check_bodies(ctx, expect):
    a = _fv(ctx, "body_count")
    return a == expect, "实体数=%s（要求 %s）" % (a, expect)


def check_features(ctx, delta_sign=None):
    b = (ctx["before"]["fingerprint"]["meta"] or {}).get("feature_count")
    a = (ctx["after"]["fingerprint"]["meta"] or {}).get("feature_count")
    if b is None or a is None:
        return False, "特征数读不到"
    if delta_sign is None:
        return True, "特征数 %s→%s" % (b, a)
    d = a - b
    ok = d < 0 if delta_sign < 0 else d > 0
    return ok, "特征数 %s→%s（要求%s）" % (b, a, "减少" if delta_sign < 0 else "增加")


def check_bbox_axis(ctx, axis, delta_mm, tol=0.5):
    b = ctx["before"]["bbox"]
    a = ctx["after"]["bbox"]
    if not b or not a:
        return False, "包围盒读不到"
    got = a["size_mm"][axis] - b["size_mm"][axis]
    return abs(got - delta_mm) <= tol, "包围盒[%d] 变化 %.3f（要求 %+.1f）" % (
        axis, got, delta_mm)


def check_match_min(ctx, kind, minimum):
    """匹配层：同类实体 matched 对数 ≥ minimum，且未匹配/歧义都诚实报出。"""
    matched = ctx["match"].get("matched") or []
    same = [m for m in matched if not kind or m.get("kind") == kind]
    counts = ctx["match"]["counts"]
    ok = len(same) >= minimum
    return ok, "%s 类 matched=%d（要求 ≥%d），总 matched=%d unmatchedNew=%d ambiguous=%d" % (
        kind or "全部", len(same), minimum, counts.get("matched", 0),
        counts.get("unmatchedNew", 0), counts.get("ambiguous", 0))


def evaluate(before, after, case, reply=None) -> dict:
    """跑 diff + match + 该案例的全部断言，返回结构化结果。"""
    import geom_fingerprint as gf

    failures = []
    lines = []
    diff = None
    match = None
    try:
        diff = gf.diff_fingerprints(before["fingerprint"], after["fingerprint"])
        match = gf.match_entities(before["faces"], after["faces"])
    except Exception as exc:  # noqa: BLE001
        failures.append("指纹/匹配失败：%s" % exc)
    ctx = {"before": before, "after": after, "diff": diff or {},
           "match": match or {"counts": {}, "matched": []},
           "reply": reply or {}, "geo": case.get("geo") or {}}
    for item in case.get("checks") or []:
        label, fn = item[0], item[1]
        try:
            ok, detail = fn(ctx)
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, "断言异常：%s" % exc
        lines.append("%s %s：%s" % ("PASS" if ok else "FAIL", label, detail))
        if not ok:
            failures.append("%s：%s" % (label, detail))
    return {
        "id": case["id"], "op": case["op"],
        "pass": not failures, "failures": failures, "checks": lines,
        "diff": diff, "match": {
            "counts": (match or {}).get("counts"),
            "ambiguous": len((match or {}).get("ambiguous") or []),
        },
        "timing": {"beforeMs": before.get("ms"), "afterMs": after.get("ms")},
        "replyMs": (reply or {}).get("ms"),
        "ok": (reply or {}).get("ok"),
        "code": (reply or {}).get("code"),
        "message": (reply or {}).get("message"),
    }


# ------------------------------------------------------------------ 基体与案例

def build_base(h: Harness) -> dict:
    """建基体：100×60×20 板 + Ø8 通孔，存盘作为案例副本源。"""
    doc = h.new_part()
    title = h.sw_com.doc_title(doc)
    r = h.call("build", {
        "doc": title,
        "steps": [
            {"op": "sketch", "on": "front", "entities": [
                {"type": "rectangle", "center": [0, 0], "corner": [BASE_W / 2, BASE_H / 2]}]},
            {"op": "extrude", "depth": BASE_T},
        ],
        "atomic": True,
    }, doc=doc)
    if not r.get("ok"):
        raise RuntimeError("BASE_BUILD_FAILED：%s" % r.get("message"))

    box = h.sw_com.solid_box_mm(doc)
    if box is None:
        raise RuntimeError("BASE_NO_BBOX：基体没有实体")
    # 通孔落在实体 z 端面上（拉伸方向可能是 +z 也可能是 -z，按包围盒判）
    top_z = box["max_mm"][2] if abs(box["max_mm"][2]) >= abs(box["min_mm"][2]) \
        else box["min_mm"][2]
    hole_x = box["min_mm"][0] + 20.0
    hole_y = (box["min_mm"][1] + box["max_mm"][1]) / 2.0
    r2 = h.call("feat_hole", {
        "doc": title, "points": [[hole_x, hole_y, top_z]],
        "diameter_mm": HOLE8_MM, "end": "through_all",
    }, doc=doc)
    names = h.sw_com.feature_names(doc)
    cut_name = ""
    for name in names:
        if "切除" in name:
            cut_name = name
    extrude_name = ""
    for name in names:
        if "凸台" in name or "拉伸" in name:
            extrude_name = name
            break
    if not cut_name:
        # 回读兜底：孔后最后一个特征基本就是切除
        cut_name = names[-1] if names else ""

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    base_path = WORK_DIR / "t13_base.SLDPRT"
    saved = h.sw_com.save_as(doc, str(base_path))
    if not saved or saved.get("ok") is False:
        raise RuntimeError("BASE_SAVE_FAILED：%s" % (saved,))

    geo = {
        "w": BASE_W, "h": BASE_H, "t": BASE_T,
        "min_mm": box["min_mm"], "max_mm": box["max_mm"],
        "top_z": top_z, "hole_x": hole_x, "hole_y": hole_y,
        "cut_name": cut_name, "extrude_name": extrude_name,
        "feature_names": names,
    }
    h.close(doc)
    h.base_path = base_path
    h.base_title = title
    h.geo = geo
    return geo


def _edge_ray(origin, direction=(0.0, 0.0, 1.0)):
    return {"origin_mm": list(origin), "direction_mm": list(direction)}


def make_cases(geo, base_vol):
    """10 个代表写操作；每条对照"几何应该怎么变"。"""
    w, t = geo["w"], geo["t"]
    minx, miny, minz = geo["min_mm"]
    maxx, maxy, maxz = geo["max_mm"]
    corner_a = [minx, miny, minz - 10.0]     # 竖向棱边射线起点（沿 +Z 打）
    corner_b = [maxx, miny, minz - 10.0]
    hole_pt = [maxx - 20.0, geo["hole_y"], geo["top_z"]]
    hole10 = 3.141592653589793 * 25.0 * t

    cases = [
        {
            "id": "C01", "op": "build", "fresh": "empty",
            "args": {"steps": [
                {"op": "sketch", "on": "front", "entities": [
                    {"type": "rectangle", "center": [0, 0],
                     "corner": [BASE_W / 2, BASE_H / 2]}]},
                {"op": "extrude", "depth": BASE_T}]},
            "checks": [
                ("建出单一实体", lambda c: check_bodies(c, 1)),
                ("体积=板体积", lambda c: check_volume(c, VOL_PLATE)),
                ("6 面 12 边", lambda c: check_faces(c, 6)),
                ("12 条边", lambda c: check_edges(c, 12)),
                ("形状相对空文档改变", lambda c: check_shape(c, True)),
            ],
        },
        {
            "id": "C02", "op": "feat_fillet", "fresh": "base",
            "args": {"radius_mm": 5.0,
                     "edges": [_edge_ray(corner_a), _edge_ray(corner_b)]},
            "checks": [
                ("体积下降", lambda c: check_volume_sign(c, -1)),
                ("面数增加", lambda c: check_faces(
                    c, c["before"]["fingerprint"]["metrics"]["face_count"] + 2)),
                ("形状改变", lambda c: check_shape(c, True)),
            ],
        },
        {
            "id": "C03", "op": "feat_chamfer", "fresh": "base",
            "args": {"width_mm": 3.0, "angle_deg": 45,
                     "edges": [_edge_ray(corner_a)]},
            "checks": [
                ("体积下降", lambda c: check_volume_sign(c, -1)),
                ("形状改变", lambda c: check_shape(c, True)),
                ("全等平面仍成对匹配", lambda c: check_match_min(c, "plane", 4)),
            ],
        },
        {
            "id": "C04", "op": "feat_hole", "fresh": "base",
            "args": {"points": [hole_pt], "diameter_mm": 10.0,
                     "end": "through_all"},
            "checks": [
                ("体积降≈Ø10 孔", lambda c: check_volume(c, -hole10, tol_rel=0.06)),
                ("圆柱面 +1", lambda c: check_face_kind_delta(c, "cylinder", 1)),
                ("形状改变", lambda c: check_shape(c, True)),
            ],
        },
        {
            "id": "C05", "op": "feat_pattern", "fresh": "base",
            "args": {"kind": "linear", "count": 3, "spacing_mm": 25.0,
                     "axis": "x", "feature": geo["cut_name"]},
            "checks": [
                ("体积再降≈2×Ø8", lambda c: check_volume(c, -2.0 * VOL_HOLE8, tol_rel=0.08)),
                ("圆柱面 +2", lambda c: check_face_kind_delta(c, "cylinder", 2)),
                ("形状改变", lambda c: check_shape(c, True)),
            ],
        },
        {
            "id": "C06", "op": "feat_mirror", "fresh": "base",
            # 前视基准面离质心 10mm，mirror 会报 SUSPECT_PLANE；夹具明确要绕它镜像，
            # 故带 force:true 让 op 照做（镜像结果落在 z<0 一侧，成为第二个实体）。
            "args": {"about": "front", "scope": 0, "force": True},
            "checks": [
                ("实体数 2", lambda c: check_bodies(c, 2)),
                ("体积翻倍", lambda c: check_volume(
                    c, c["before"]["fingerprint"]["metrics"]["volume_mm3"])),
                ("形状改变", lambda c: check_shape(c, True)),
            ],
        },
        {
            "id": "C07", "op": "feat_edit", "fresh": "base",
            "args": {"feature": geo["extrude_name"], "depth": BASE_T + 10.0},
            "checks": [
                ("体积升≈板面积×10", lambda c: check_volume(
                    c, (BASE_W * BASE_H) * 10.0, tol_rel=0.02)),
                ("包围盒沿拉伸轴 +10", lambda c: check_bbox_axis(c, _extrude_axis(geo), 10.0)),
                ("面数不变", lambda c: check_faces(
                    c, c["before"]["fingerprint"]["metrics"]["face_count"])),
            ],
        },
        {
            "id": "C08", "op": "feat_suppress", "fresh": "base",
            "args": {"names": [geo["cut_name"]], "scope": "current"},
            "checks": [
                ("体积回升≈Ø8 孔", lambda c: check_volume(c, VOL_HOLE8, tol_rel=0.05)),
                ("圆柱面 -1", lambda c: check_face_kind_delta(c, "cylinder", -1)),
                ("形状改变", lambda c: check_shape(c, True)),
            ],
        },
        {
            "id": "C09", "op": "feat_delete", "fresh": "base",
            "args": {"names": [geo["cut_name"]], "with_sketch": True},
            "checks": [
                ("体积回升≈Ø8 孔", lambda c: check_volume(c, VOL_HOLE8, tol_rel=0.05)),
                ("特征数减少", lambda c: check_features(c, -1)),
                ("形状改变", lambda c: check_shape(c, True)),
            ],
        },
        {
            "id": "C10", "op": "feat_move_body", "fresh": "base",
            "args": {"action": "move", "translate_mm": [25.0, 0.0, 0.0]},
            "checks": [
                ("shapeHash 不变（刚体位移不污染形状身份）",
                 lambda c: (c["before"]["fingerprint"]["shapeHash"]
                            == c["after"]["fingerprint"]["shapeHash"],
                            "shapeHash %s → %s" % (
                                c["before"]["fingerprint"]["shapeHash"][:8],
                                c["after"]["fingerprint"]["shapeHash"][:8]))),
                ("poseHash 改变", lambda c: check_pose(c, True)),
                ("体积不变", lambda c: check_volume(c, 0.0, tol_rel=0.0)),
                ("包围盒 X 中心右移 25",
                 lambda c: check_bbox_center_axis(c, 0, 25.0)),
            ],
        },
    ]
    return cases


def _extrude_axis(geo):
    """拉伸轴 = 包围盒里最短的那根（板厚方向）。"""
    size = [geo["max_mm"][i] - geo["min_mm"][i] for i in range(3)]
    return size.index(min(size))


def check_bbox_center_axis(ctx, axis, delta_mm, tol=0.5):
    b, a = ctx["before"]["bbox"], ctx["after"]["bbox"]
    if not b or not a:
        return False, "包围盒读不到"
    cb = (b["min_mm"][axis] + b["max_mm"][axis]) / 2.0
    ca = (a["min_mm"][axis] + a["max_mm"][axis]) / 2.0
    return abs((ca - cb) - delta_mm) <= tol, "中心 %+.3f（要求 %+.1f）" % (ca - cb, delta_mm)


# ------------------------------------------------------------------ 实机跑批

# 只有这些码属于"写前失败"（异常抛在创建特征之前，件上什么都没发生），
# 且必须先实测体积没变才允许重试一次——绝不按"失败就重发"处理。
_PREWRITE_RETRY_CODES = {"SELECT_FAILED"}
_MAX_ATTEMPTS = 3


def _volume_mm3(sw_com, sw_read, doc):
    try:
        return round(float(sw_read.mass_properties(doc).get("volume_mm3") or 0.0), 6)
    except Exception:  # noqa: BLE001
        return None


def run_case(h: Harness, case, gf, deep_mods) -> dict:
    sw_com, sw_read = deep_mods
    doc = None
    copy_path = None
    try:
        if case.get("fresh") == "empty":
            doc = h.new_part()
        else:
            WORK_DIR.mkdir(parents=True, exist_ok=True)
            copy_path = WORK_DIR / ("t13_%s.SLDPRT" % case["id"])
            shutil.copyfile(str(h.base_path), str(copy_path))
            doc = h.open_part(copy_path)
        title = sw_com.doc_title(doc)
        shallow = shallow_snapshot(sw_com, doc)
        before = deep_snapshot(sw_com, sw_read, gf, doc)
        if "error" in before:
            return {"id": case["id"], "op": case["op"], "pass": False,
                    "failures": [before["error"]], "checks": []}
        args = dict(case["args"])
        args["doc"] = title
        vol0 = (before["fingerprint"]["metrics"] or {}).get("volume_mm3")

        attempts = []
        reply = h.call(case["op"], args, doc=doc)
        attempts.append(reply)
        # 有限重试：码属写前失败 + 实测体积没变（证明确实没写进去）才重发一次。
        while (not reply.get("ok")
               and reply.get("code") in _PREWRITE_RETRY_CODES
               and len(attempts) < _MAX_ATTEMPTS):
            vol_now = _volume_mm3(sw_com, sw_read, doc)
            if vol_now is None or vol0 is None or abs(vol_now - vol0) > 1e-6:
                break
            print("  重试：%s（体积未变 %.3f mm3，判定写前失败）"
                  % (reply.get("code"), vol_now))
            reply = h.call(case["op"], args, doc=doc)
            attempts.append(reply)

        after = deep_snapshot(sw_com, sw_read, gf, doc)
        if "error" in after:
            return {"id": case["id"], "op": case["op"], "pass": False,
                    "failures": [after["error"]], "checks": [], "reply": reply}
        result = evaluate(before, after, case, reply)
        result["attempts"] = len(attempts)
        result["failedCodes"] = [a.get("code") for a in attempts if not a.get("ok")]
        if isinstance(reply.get("data"), dict) and "directionEdgeSource" in reply["data"]:
            result["directionEdgeSource"] = reply["data"]["directionEdgeSource"]
        if WANT_IMPACT:
            # T36：同一对快照顺手出变更影响与人工复核包（opt-in，不参与 pass 判定）。
            try:
                result["impact"] = build_impact(before, after)
            except Exception as exc:  # noqa: BLE001
                result["impact"] = {"error": "%s: %s" % (type(exc).__name__, exc)}
        result["shallow"] = shallow
        result["timing"]["shallowMs"] = shallow["ms"]
        result["timing"]["deepBeforeMs"] = before["ms"]
        result["timing"]["deepAfterMs"] = after["ms"]
        return result
    except Exception as exc:  # noqa: BLE001
        return {"id": case["id"], "op": case["op"], "pass": False,
                "failures": ["HARNESS：%s: %s" % (type(exc).__name__, exc)],
                "checks": [], "trace": traceback.format_exc()}
    finally:
        if doc is not None:
            h.close(doc)
        if copy_path is not None and not h.keep:
            try:
                copy_path.unlink()
            except Exception:  # noqa: BLE001
                pass


def _pts_close(a, b, tol_mm=1e-3):
    if a is None or b is None:
        return False
    for i in range(3):
        if abs(float(a[0][i]) - float(b[0][i])) * 1000.0 > tol_mm:
            return False
        if abs(float(a[1][i]) - float(b[1][i])) * 1000.0 > tol_mm:
            return False
    return True


def probe_t59(h) -> int:
    """T59 实机探针：重建打断缓存边后，看 `_reacquire_direction_edge` 两条兜底路能否取回。

    真实触发条件是"选完种子后缓存 IEdge 偶发失效"，不可控；这里用更狠的
    `EditRebuild3` 强制换掉拓扑，让缓存边必然失效，再走生产兜底函数看结果。
    """
    import sw_com

    # load_ops 把 ops_*.py 以 swforge_ops_* 之名注册进 sys.modules；直接用那份，不重导入。
    of = sys.modules.get("swforge_ops_feature")
    if of is None:
        sys.path.insert(0, str(ROOT / "packages" / "feature" / "py"))
        import ops_feature as of  # noqa: F811

    print("\n=== T59 实机探针（重建后重取方向边）===")
    geo = build_base(h)
    doc = h.open_part(h.base_path)
    try:
        bodies = list(sw_com._value(doc, "GetBodies2", 0, False) or [])
        if not bodies:
            print("  取不到实体")
            return 1
        target = None
        for edge in list(sw_com._value(bodies[0], "GetEdges") or []):
            pts = of._edge_endpoints_m(edge)
            if pts is None:
                continue
            if max(abs(pts[1][i] - pts[0][i]) for i in range(3)) > 1e-3:
                target = edge
                break
        if target is None:
            print("  取不到方向直边")
            return 1
        before_pts = of._edge_endpoints_m(target)
        print("  缓存边端点(mm)：%s" % [[round(v * 1000.0, 3) for v in p] for p in before_pts])
        sw_com._value(doc, "EditRebuild3")
        cached_ok = False
        try:
            cached_ok = bool(target.Select2(True, 1))
        except Exception as exc:  # noqa: BLE001
            print("  重建后直接选缓存边：异常 %s" % exc)
        print("  重建后直接选缓存边：%s" % ("仍可选中" if cached_ok else "失败（需兜底）"))
        sw_com._clear_selection(doc)
        # 先单独把"路 1 持久引用"拆开跑一遍，好定位是取引用失败还是回取失败。
        # 实机口径：`GetPersistReference3(obj)` 单参数返回值形态（旧 byref 写法报
        # DISP_E_BADPARAMCOUNT -2147352562，见 T59 记录）。
        try:
            ext = sw_com._value(doc, "Extension")
            ref = sw_com._value(ext, "GetPersistReference3", target)
            print("  持久引用：取到 %s 字节"
                  % (len(ref) if hasattr(ref, "__len__") else ref))
            if ref:
                err = sw_com._byref_int(0)
                fresh = sw_com._value(ext, "GetObjectByPersistReference3", ref, err)
                print("  持久引用回取：obj=%s err=%s" % (fresh is not None, getattr(err, "value", err)))
                if fresh is not None:
                    print("  持久引用回取后再选：%s"
                          % bool(sw_com._value(fresh, "Select2", True, 1)))
                    sw_com._clear_selection(doc)
        except Exception as exc:  # noqa: BLE001
            print("  持久引用探针异常：%s: %s" % (type(exc).__name__, exc))
        edge, source = of._reacquire_direction_edge(doc, target)
        ok = edge is not None
        print("  兜底结果：source=%s 取回=%s" % (source, ok))
        if ok:
            after_pts = of._edge_endpoints_m(edge)
            print("  取回边端点(mm)：%s"
                  % [[round(v * 1000.0, 3) for v in p] for p in after_pts])
            print("  端点与缓存边一致：%s" % _pts_close(after_pts, before_pts))
        print("  %s T59 兜底至少一路可用" % ("PASS" if ok else "FAIL"))
        return 0 if ok else 1
    finally:
        if doc is not None:
            h.close(doc)


def live_main(args) -> int:
    import geom_fingerprint as gf
    import sw_com
    import sw_read

    h = Harness(keep=args.keep)
    h.connect()
    print("已连接 SolidWorks；活动文档：%s" % (sw_com.doc_title(h.sw.ActiveDoc) or "(无)"))
    if args.probe_t59:
        return probe_t59(h)
    geo = build_base(h)
    base_vol = VOL_PLATE - VOL_HOLE8
    print("基体：%s  尺寸 %.1f×%.1f×%.1f  孔特征=%s 拉伸特征=%s"
          % (h.base_path.name, geo["w"], geo["h"], geo["t"],
             geo["cut_name"], geo["extrude_name"]))
    print("基体包围盒：%s ~ %s" % (geo["min_mm"], geo["max_mm"]))

    cases = make_cases(geo, base_vol)
    if args.case:
        wanted = {x.strip().upper() for x in args.case.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in wanted]

    results = []
    for case in cases:
        print("\n=== %s %s ===" % (case["id"], case["op"]))
        res = run_case(h, case, gf, (sw_com, sw_read))
        results.append(res)
        for line in res.get("checks") or []:
            print("  " + line)
        if res.get("failures"):
            for f in res["failures"]:
                print("  ! " + f)
        tm = res.get("timing") or {}
        print("  耗时：op=%sms shallow=%sms deep=%sms/%sms"
              % (res.get("replyMs"), tm.get("shallowMs"),
                 tm.get("deepBeforeMs"), tm.get("deepAfterMs")))
        if res.get("code"):
            print("  回包：%s %s" % (res.get("code"), res.get("message")))

    passed = sum(1 for r in results if r.get("pass"))
    print("\n=== T13 夹具汇总：%d/%d PASS ===" % (passed, len(results)))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    report = OUT_DIR / ("t13_deep_fingerprint_%s.json" % stamp)
    report.write_text(json.dumps({
        "schema": "t13.deep.v1", "when": stamp, "base": {
            "path": str(h.base_path), "geo": geo, "volumeMm3": base_vol},
        "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("报告：%s" % report)
    if not h.keep:
        try:
            h.base_path.unlink()
        except Exception:  # noqa: BLE001
            pass
    return 0 if passed == len(results) else 1


# ------------------------------------------------------------------ 零 COM 自检

def offline_check() -> int:
    """用合成事实把评估层跑一遍：正确案例必须 PASS，反例必须 FAIL。"""
    import geom_fingerprint as gf

    def facts(vol, area, faces, edges, features=3):
        return {"volume_mm3": vol, "surface_area_mm2": area,
                "body_count": 1, "faces": faces, "edges": edges,
                "bbox": {"size_mm": [60.0, 100.0, 20.0]},
                "feature_count": features}

    plate_faces = [{"kind": "plane", "area_mm2": 6000.0, "center_mm": [0, 0, 10]},
                   {"kind": "plane", "area_mm2": 6000.0, "center_mm": [0, 0, -10]},
                   {"kind": "cylinder", "area_mm2": 502.65, "radius_mm": 4.0,
                    "center_mm": [-30, 0, 0]}]
    plate_edges = [{"kind": "line", "length_mm": 100.0, "center_mm": [0, 0, 10]},
                   {"kind": "circle", "length_mm": 25.13, "radius_mm": 4.0,
                    "center_mm": [-30, 0, 10]}]
    pose_a = {"origin_mm": [0, 0, 0], "u": [1, 0, 0], "v": [0, 1, 0], "n": [0, 0, 1]}
    pose_b = {"origin_mm": [25, 0, 0], "u": [1, 0, 0], "v": [0, 1, 0], "n": [0, 0, 1]}

    before = {"fingerprint": gf.build_fingerprint(
        facts(119497.35, 18400.0, plate_faces, plate_edges), pose=pose_a),
        "faces": plate_faces, "edges": plate_edges, "ms": 0}
    holey_faces = [dict(f) for f in plate_faces] + [
        {"kind": "cylinder", "area_mm2": 628.32, "radius_mm": 5.0,
         "center_mm": [20, 0, 0]}]
    holey_edges = [dict(e) for e in plate_edges] + [
        {"kind": "circle", "length_mm": 31.42, "radius_mm": 5.0,
         "center_mm": [20, 0, 10]}]
    after = {"fingerprint": gf.build_fingerprint(
        facts(116926.53, 18930.0, holey_faces, holey_edges), pose=pose_a),
        "faces": holey_faces, "edges": holey_edges, "ms": 0}

    hole_vol = 3.141592653589793 * 25.0 * 20.0
    good = {"id": "OFF1", "op": "feat_hole", "checks": [
        ("体积下降", lambda c: check_volume_sign(c, -1)),
        ("圆柱面 +1", lambda c: check_face_kind_delta(c, "cylinder", 1)),
        ("形状改变", lambda c: check_shape(c, True)),
        ("匹配层认出同名面", lambda c: check_match_min(c, "plane", 2)),
    ]}
    bad = {"id": "OFF2", "op": "feat_hole", "checks": [
        ("体积应该上升（故意反着写）", lambda c: check_volume_sign(c, 1)),
    ]}

    moved = {"fingerprint": gf.build_fingerprint(
        facts(119497.35, 18400.0, plate_faces, plate_edges), pose=pose_b),
        "faces": plate_faces, "edges": plate_edges, "ms": 0}
    rigid = {"id": "OFF3", "op": "feat_move_body", "checks": [
        ("shapeHash 不变",
         lambda c: (c["before"]["fingerprint"]["shapeHash"]
                    == c["after"]["fingerprint"]["shapeHash"], "shapeHash 相等")),
        ("poseHash 改变", lambda c: check_pose(c, True)),
        ("体积不变", lambda c: check_volume(c, 0.0, tol_rel=0.0)),
    ]}

    r1 = evaluate(before, after, good)
    r2 = evaluate(before, after, bad)
    r3 = evaluate(before, moved, rigid)

    # 同位置只改半径：匹配层必须给出 radiusDeltaMm=1.0（而不是当成新增面）
    grew = gf.match_entities(
        [{"id": "f0", "kind": "cylinder", "area_mm2": 502.65, "radius_mm": 4.0,
          "center_mm": [0, 0, 0]}],
        [{"id": "f0", "kind": "cylinder", "area_mm2": 785.4, "radius_mm": 5.0,
          "center_mm": [0, 0, 0]}],
        max_radius_mm=2.0, max_size_rel_diff=0.5)

    checks = [
        ("正例全部 PASS", r1["pass"] is True, r1["failures"]),
        ("反例被抓住", r2["pass"] is False, "应失败却通过"),
        ("刚体位移 shape/pose 分层正确", r3["pass"] is True, r3["failures"]),
        ("匹配层报出半径变化",
         len(grew["matched"]) == 1
         and abs((grew["matched"][0].get("radiusDeltaMm") or 0) - 1.0) < 1e-6,
         "应匹配 1 对且半径差 1.0mm，实际 %s" % (grew["matched"],)),
    ]
    ok_all = True
    for label, ok, detail in checks:
        print("%s %s%s" % ("PASS" if ok else "FAIL", label,
                           "" if ok else "：%s" % (detail,)))
        ok_all = ok_all and ok
    print("ALL PASS offline_check" if ok_all else "OFFLINE CHECK FAILED")
    return 0 if ok_all else 1


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="T13 深度几何指纹实机夹具")
    ap.add_argument("--check", action="store_true", help="零 COM 自检评估层")
    ap.add_argument("--case", default="", help="只跑指定案例（逗号分隔，如 C04,C10）")
    ap.add_argument("--keep", action="store_true", help="保留基体与副本文件")
    ap.add_argument("--impact", action="store_true",
                    help="每案附 T36 变更影响与复核包（不参与 pass 判定）")
    ap.add_argument("--probe-t59", action="store_true",
                    help="只跑 T59 实机探针：重建打断缓存边后看兜底重取方向边")
    args = ap.parse_args(argv)
    global WANT_IMPACT
    WANT_IMPACT = bool(args.impact)
    if args.check:
        return offline_check()
    return live_main(args)


if __name__ == "__main__":
    sys.exit(main())
