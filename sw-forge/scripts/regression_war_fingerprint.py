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
    python scripts\\regression_war_fingerprint.py            # 实机跑全部 10 个案例
    python scripts\\regression_war_fingerprint.py --case C05 # 只跑一个
    python scripts\\regression_war_fingerprint.py --check    # 零 COM，自检评估层
    python scripts\\regression_war_fingerprint.py --keep     # 保留副本与基体文件

报告写到 `work/out/t13_war_fingerprint_<ts>.json`。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

WORK_DIR = Path(r"E:\SW Forge\work\tests\t13_war")
OUT_DIR = Path(r"E:\SW Forge\work\out")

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
            kind, _origin, _axis, radius, _fname = sw_read._t54_surface_meta(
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


def live_main(args) -> int:
    import geom_fingerprint as gf
    import sw_com
    import sw_read

    h = Harness(keep=args.keep)
    h.connect()
    print("已连接 SolidWorks；活动文档：%s" % (sw_com.doc_title(h.sw.ActiveDoc) or "(无)"))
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
    report = OUT_DIR / ("t13_war_fingerprint_%s.json" % stamp)
    report.write_text(json.dumps({
        "schema": "t13.war.v1", "when": stamp, "base": {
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
    args = ap.parse_args(argv)
    if args.check:
        return offline_check()
    return live_main(args)


if __name__ == "__main__":
    sys.exit(main())
