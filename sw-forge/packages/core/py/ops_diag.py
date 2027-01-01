# -*- coding: utf-8 -*-
"""
诊断着色：diag_tint / diag_clear（建模规范条 13）。

  diag_tint   给面/体临时上色做分面识读与结构核对（固定高对比调色板）。
              只用于校验，颜色是临时诊断态，交付前必须 diag_clear 并重新取图。
  diag_clear  扫描文档内全部分面/体，清掉所有临时材质覆盖并回读确认干净。

调用形态：
  diag_tint {scope:"faces"}                    给当前可见的全部面依次上色，返回面清单
  diag_tint {scope:"bodies"}                   给当前可见的全部体依次上色
  diag_tint {targets:[
     {"kind":"face", "index":3, "color":"#E53935", "label":"下环外腰"},
     {"kind":"face", "point_mm":[44.67,22.92,0], "color":"blue"},
     {"kind":"body", "name":"边界-曲面8", "label":"右补片"}
  ]}
  diag_clear {}                                清掉全部临时颜色/材质覆盖并回读校验

face index 是 diag_tint 枚举清单里的稳定序号（按体名排序、体内按面积/中心排序）；
更稳的选面方式是给 point_mm（模型空间 mm，落在面上或容差内）。body 可用名字或序号。
本文件同时导出 active_tint()/scan_overrides() 供后续交付闸门复用。
"""

from __future__ import annotations

import json
import math
import os
import sys
import time

import paths
import sw_com
from sw_forge_runtime import _sw, _target_doc, log

OPS = {}
MM = sw_com.MM

# 逐面材质覆盖扫描上限：GetFaces/GetMaterialPropertyValues2 都是逐面 COM 调用，
# 实测 1749 面仅 GetFaces 就要 29–45 秒；十几万面的 STL 导入件会把 capture/view
# 前的诊断着色门禁直接拖过 300 秒预算。超过上限时只查体级覆盖 + sidecar 诊断登记，
# 并如实回报 faceScanSkipped，不冒充做过逐面扫描。
try:
    DIAG_MAX_FACE_SCAN = int(os.environ.get("SW_FORGE_DIAG_MAX_FACE_SCAN", "2000"))
except (TypeError, ValueError):
    DIAG_MAX_FACE_SCAN = 2000


def _diag_phase(name, started=None, extra=""):
    """输出阶段到 stderr，刷新桥的 progress_age_sec/lastSignal，避免长扫描被误判卡死。"""
    try:
        dt = ""
        if started is not None:
            dt = " elapsed=%.1fs" % max(0.0, time.perf_counter() - started)
        print("[diag_color] phase=%s%s%s" % (name, dt, (" " + extra) if extra else ""),
              file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001
        pass

# 固定高对比调色板：红/蓝/绿/黄/紫/青/橙/品红/靛/黄绿/棕/蓝灰/灰。
# 不随调用变化，保证“同色同名”在多次校验里含义一致。
PALETTE = [
    ("red", "#E53935"),
    ("blue", "#1E88E5"),
    ("green", "#43A047"),
    ("yellow", "#FDD835"),
    ("purple", "#8E24AA"),
    ("cyan", "#00ACC1"),
    ("orange", "#FB8C00"),
    ("magenta", "#D81B60"),
    ("indigo", "#3949AB"),
    ("lime", "#7CB342"),
    ("brown", "#6D4C41"),
    ("bluegrey", "#546E7A"),
    ("gray", "#757575"),
]
_PALETTE_BY_NAME = {name: (name, hexv) for name, hexv in PALETTE}
_PALETTE_BY_HEX = {hexv.upper(): name for name, hexv in PALETTE}
_ALIASES = {"pink": "magenta", "grey": "gray", "bluegray": "bluegrey",
            "blue_grey": "bluegrey", "blue_gray": "bluegrey"}


def op(func):
    OPS[func.__name__] = func
    return func


def _bad(message):
    raise sw_com.SwError("BAD_REQUEST：" + message)


def _state_file():
    """诊断状态 sidecar（落 work\\logs，子进程 reload 后仍可读）。"""
    return os.path.join(paths.logs_dir(), "diag-tint-state.json")


def _doc_key(doc):
    """文档键：优先规范化的绝对路径，其次标题。同时返回展示用标题/路径。"""
    title = ""
    try:
        title = sw_com.doc_title(doc) or ""
    except Exception:  # noqa: BLE001
        pass
    path = ""
    try:
        path = sw_com.doc_path(doc) or ""
    except Exception:  # noqa: BLE001
        pass
    if path:
        try:
            norm = os.path.normcase(os.path.abspath(path))
        except Exception:  # noqa: BLE001
            norm = path.lower()
        return "path:" + norm, title, path
    return "title:" + title, title, path


def _load_state():
    path = _state_file()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            docs = data.get("docs")
            if isinstance(docs, dict):
                return docs
    except Exception:  # noqa: BLE001
        pass
    return {}


def _save_state(docs):
    path = _state_file()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"schema": "sw-forge-diag-tint/1",
                   "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "docs": docs}, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def active_tint(doc):
    """当前文档是否有登记在案的诊断着色（供 capture/交付闸门查询）。"""
    key, _title, _path = _doc_key(doc)
    entry = _load_state().get(key)
    if isinstance(entry, dict) and entry.get("active"):
        return entry
    return None


# ---------------------------------------------------------------- 颜色

def _resolve_color(value, fallback_index):
    """解析颜色：None 取调色板第 fallback_index 色；支持色名或 #RRGGBB。"""
    if value is None or value == "":
        name, hexv = PALETTE[fallback_index % len(PALETTE)]
        return {"color": hexv.upper(), "colorName": name}
    if not isinstance(value, str):
        _bad("color 必须是 #RRGGBB 或调色板色名，收到 %r" % (value,))
    s = value.strip()
    low = s.lower()
    low = _ALIASES.get(low, low)
    if low in _PALETTE_BY_NAME:
        name, hexv = _PALETTE_BY_NAME[low]
        return {"color": hexv.upper(), "colorName": name}
    if s.startswith("#") and len(s) == 7:
        try:
            int(s[1:], 16)
        except ValueError:
            _bad("color=%r 不是合法十六进制颜色（要 #RRGGBB）" % s)
        hexv = s.upper()
        return {"color": hexv, "colorName": _PALETTE_BY_HEX.get(hexv, "custom")}
    names = "/".join(n for n, _ in PALETTE)
    _bad("无法识别 color=%r（可选 #RRGGBB 或色名：%s）" % (s, names))


def _hex_to_rgb(hexv):
    return [round(int(hexv[i:i + 2], 16) / 255.0, 6) for i in (1, 3, 5)]


def _mat_tuple(rgb):
    """SolidWorks MaterialPropertyValues 九元组：[R,G,B,Amb,Diff,Spec,Shin,Trans,Emission]。"""
    r, g, b = [float(v) for v in rgb[:3]]
    return (r, g, b, 1.0, 1.0, 0.25, 0.25, 0.0, 0.15)


def _variant_doubles(vals):
    return sw_com.com_array(vals, "r8")


# ---------------------------------------------------------------- 枚举与回读

def _enumerate_bodies(doc, include_hidden=False):
    """枚举实体/曲面体与面，返回按名字+几何排序后的稳定清单。

    每一项：{body, type, name, faces:[{face, index, face_in_body,
    area_mm2, center_mm, box_mm}]}。
    """
    visible_only = not include_hidden
    raw = []
    for btype, label in ((0, "solid"), (1, "surface")):
        try:
            bodies = sw_com._value(doc, "GetBodies2", btype, visible_only) or []
        except Exception as exc:  # noqa: BLE001
            log("diag 枚举 GetBodies2(%d) 失败: %s" % (btype, exc))
            bodies = []
        for order, body in enumerate(bodies):
            try:
                name = str(sw_com._value(body, "Name") or "")
            except Exception:  # noqa: BLE001
                name = ""
            try:
                face_objs = sw_com._value(body, "GetFaces") or []
            except Exception:  # noqa: BLE001
                face_objs = []
            faces = []
            for fi, face in enumerate(face_objs):
                rec = {"face": face, "origOrder": fi, "area_mm2": None,
                       "center_mm": None, "box_mm": None}
                try:
                    box = [float(v) / MM for v in
                           list(sw_com._value(face, "GetBox") or [])[:6]]
                    if len(box) >= 6:
                        rec["box_mm"] = [round(v, 3) for v in box]
                        rec["center_mm"] = [round((box[i] + box[i + 3]) / 2.0, 3)
                                            for i in range(3)]
                except Exception:  # noqa: BLE001
                    pass
                try:
                    area = float(sw_com._value(face, "GetArea"))
                    rec["area_mm2"] = round(area / (MM * MM), 3)
                except Exception:  # noqa: BLE001
                    pass
                faces.append(rec)
            faces.sort(key=lambda r: (
                round(r.get("area_mm2") or 0.0, 3),
                *[round(v, 2) for v in (r.get("center_mm") or [0.0, 0.0, 0.0])],
                r.get("origOrder", 0)))
            raw.append({"body": body, "type": label, "name": name,
                        "order": order, "faces": faces})
    raw.sort(key=lambda r: (0 if r["type"] == "solid" else 1, r["name"], r["order"]))
    out = []
    gidx = 0
    for bi, br in enumerate(raw):
        f_out = []
        for fi, fr in enumerate(br["faces"]):
            item = dict(fr)
            item["index"] = gidx
            item["face_in_body"] = fi
            item["body_index"] = bi
            item["body_name"] = br["name"]
            item["body_type"] = br["type"]
            f_out.append(item)
            gidx += 1
        out.append({"body": br["body"], "type": br["type"], "name": br["name"],
                    "body_index": bi, "faces": f_out})
    return out


def _face_read(face):
    """读面级材质覆盖：返回 (values|None, hasOverride)。默认哨兵为 [-1]*9。"""
    try:
        raw = sw_com._value(face, "GetMaterialPropertyValues2", 1)
    except Exception:  # noqa: BLE001
        return None, False
    if raw is None:
        return None, False
    try:
        vals = [float(v) for v in raw]
    except Exception:  # noqa: BLE001
        return None, False
    has = len(vals) >= 3 and not all(abs(v + 1.0) < 0.05 for v in vals[:3])
    return vals, has


def _body_read(body):
    """读体级材质覆盖：默认 None；返回 (values|None, hasOverride)。"""
    try:
        raw = sw_com._value(body, "MaterialPropertyValues2")
    except Exception:  # noqa: BLE001
        return None, False
    if raw is None:
        return None, False
    try:
        vals = [float(v) for v in raw]
    except Exception:  # noqa: BLE001
        return None, False
    has = len(vals) >= 3 and not all(abs(v + 1.0) < 0.05 for v in vals[:3])
    return vals, has


def _rgb_close(vals, rgb, tol=0.03):
    if not vals or len(vals) < 3:
        return False
    return all(abs(float(vals[i]) - float(rgb[i])) <= tol for i in range(3))


def _rgb_hex(vals):
    """RGB 0..1 → #RRGGBB 与保留四位小数的 rgb；读不到返回 (None, None)。"""
    if not vals or len(vals) < 3:
        return None, None
    try:
        rgb = [max(0.0, min(1.0, float(vals[i]))) for i in range(3)]
    except (TypeError, ValueError):
        return None, None
    hexv = "#" + "".join("%02X" % int(round(v * 255.0)) for v in rgb)
    return hexv, [round(v, 4) for v in rgb]


def _diagnostic_palette_name(vals):
    """若覆盖颜色落在 diag_tint 固定调色板内，返回调色板色名；否则 None。"""
    for name, hexv in PALETTE:
        if _rgb_close(vals, _hex_to_rgb(hexv), tol=0.03):
            return name
    return None


def _classify_override_detail(detail, tint_active):
    """给一个面/体覆盖明细标注来源：diagnostic（诊断临时色）或 formal（正式外观）。

    判定顺序：
      1) 文档诊断状态 sidecar 仍 active → diagnostic；
      2) 覆盖 RGB 命中 diag_tint 固定调色板 → diagnostic（防止状态文件丢失后漏判）；
      3) 其余（如 Hole Wizard 白色孔壁、用户正式配色）→ formal。
    """
    out = dict(detail or {})
    vals = out.pop("rgbRaw", None) or out.get("rgb") or []
    color, rgb = _rgb_hex(vals)
    palette_name = _diagnostic_palette_name(vals)
    if tint_active:
        source = "diagnostic"
        reason = "诊断状态 sidecar 仍为 active"
    elif palette_name:
        source = "diagnostic"
        reason = "颜色命中 diag_tint 固定调色板(%s)" % palette_name
    else:
        source = "formal"
        reason = "非诊断调色板覆盖（特征/模型自带正式外观，如 Hole Wizard 白色孔壁）"
    out.update({
        "color": color,
        "rgb": rgb,
        "source": source,
        "diagnostic": source == "diagnostic",
        "sourceReason": reason,
    })
    if source == "diagnostic" and palette_name:
        out["paletteName"] = palette_name
    if source == "formal" and rgb and min(rgb) >= 0.82 and (max(rgb) - min(rgb)) <= 0.12:
        # Hole Wizard / 装饰螺纹等特征自带孔壁外观常为浅灰白（实测 #E5EAED，
        # RGB 0.898/0.918/0.929）；不能只认 >=0.98 的纯白，否则会丢掉该提示。
        out["likelyFeatureAppearance"] = True
        out["appearanceHint"] = "白色面覆盖（常见于 Hole Wizard 等特征自带外观）"
    return out


def _classify_override_details(details, tint_active):
    return [_classify_override_detail(d, tint_active) for d in (details or [])]


def _format_override_details(details, limit=6):
    parts = []
    for d in (details or [])[:limit]:
        kind = d.get("kind")
        if kind == "body":
            label = "体 %s" % (d.get("bodyName") or "?")
        else:
            label = "面#%s@%s" % (d.get("faceIndex"), d.get("bodyName") or "?")
        c = d.get("color") or "?"
        center = d.get("centerMm")
        area = d.get("areaMm2")
        extra = []
        if center:
            extra.append("中心%s" % (center,))
        if area is not None:
            extra.append("面积%smm²" % area)
        extra.append("来源=%s(%s)" % (d.get("source"), d.get("sourceReason")))
        parts.append("%s 颜色=%s %s" % (label, c, " ".join(extra)))
    if len(details or []) > limit:
        parts.append("…(+%d)" % (len(details) - limit))
    return "；".join(parts) if parts else "无明细"


def _face_public(rec):
    out = {"kind": "face", "index": rec["index"], "body_index": rec["body_index"],
           "body_name": rec["body_name"], "body_type": rec["body_type"],
           "face_in_body": rec["face_in_body"]}
    for key in ("area_mm2", "center_mm", "box_mm"):
        if rec.get(key) is not None:
            out[key] = rec[key]
    return out


def _body_public(br):
    return {"kind": "body", "body_index": br["body_index"],
            "body_name": br["name"], "body_type": br["type"],
            "face_count": len(br["faces"])}


# ---------------------------------------------------------------- 选面/选体

def _as_points(value):
    """解析单个点 [x,y,z] 或点列表 [[x,y,z], ...]（mm）。"""
    if not isinstance(value, (list, tuple)) or len(value) == 0:
        _bad("point_mm/points 必须是 [x,y,z] 或 [[x,y,z], ...]（mm）")
    nums = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)
    if nums and len(value) >= 3:
        return [[float(value[0]), float(value[1]), float(value[2])]]
    pts = []
    for item in value:
        if (not isinstance(item, (list, tuple)) or len(item) < 3 or
                not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                        for v in item[:3])):
            _bad("points 每项必须是 [x,y,z] 三个数字（mm），收到 %r" % (item,))
        pts.append([float(item[0]), float(item[1]), float(item[2])])
    return pts


def _point_face_distance(rec, pt_mm):
    face = rec["face"]
    try:
        raw = sw_com._value(face, "GetClosestPointOn",
                            pt_mm[0] * MM, pt_mm[1] * MM, pt_mm[2] * MM)
        if raw is not None:
            got = sw_com._xyz_mm(raw)
            return math.sqrt(sum((float(got[i]) - float(pt_mm[i])) ** 2 for i in range(3)))
    except Exception:  # noqa: BLE001
        pass
    box = rec.get("box_mm")
    if box and len(box) >= 6:
        d2 = 0.0
        for i in range(3):
            lo, hi = float(box[i]), float(box[i + 3])
            v = float(pt_mm[i])
            if v < lo:
                d2 += (lo - v) ** 2
            elif v > hi:
                d2 += (v - hi) ** 2
        return math.sqrt(d2)
    return float("inf")


def _match_point_to_face(face_recs, pt_mm, tol):
    scored = []
    for rec in face_recs:
        d = _point_face_distance(rec, pt_mm)
        if math.isfinite(d):
            scored.append((d, -float(rec.get("area_mm2") or 0.0), rec))
    if not scored:
        raise sw_com.SwError("NO_FACE_AT_POINT：模型里没有可计算距离的面（点 %s）"
                             % ", ".join("%g" % v for v in pt_mm))
    scored.sort(key=lambda t: (t[0], t[1]))
    best_d, _negarea, best = scored[0]
    if best_d > tol + 1e-6:
        near = scored[0][2]
        raise sw_com.SwError(
            "NO_FACE_AT_POINT：点 (%s) 在容差 %.3f mm 内没有面；最近是面 #%d（%.3f mm 外）"
            % (", ".join("%g" % v for v in pt_mm), tol, near["index"], best_d))
    return best, best_d


def _resolve_targets(targets, bodies, default_tol):
    """把显式 targets 解析成待着色作业清单（先全量校验，不先动颜色）。"""
    if not isinstance(targets, list) or not targets:
        _bad("targets 必须是非空数组")
    face_by_index = {}
    all_faces = []
    for br in bodies:
        for fr in br["faces"]:
            face_by_index[fr["index"]] = fr
            all_faces.append(fr)
    body_by_index = {br["body_index"]: br for br in bodies}
    body_by_name = {}
    for br in bodies:
        body_by_name.setdefault(br["name"], []).append(br)

    jobs = []
    used = set()
    palette_seq = 0

    def add_face(rec, color_spec, label, matched_by, extra=None):
        key = ("face", rec["index"])
        if key in used:
            _bad("同一面被多个 target 重复选中：#%d（%s）" % (rec["index"], rec["body_name"]))
        used.add(key)
        job = {"kind": "face", "rec": rec, "color": color_spec,
               "label": label, "matchedBy": matched_by}
        if extra:
            job.update(extra)
        jobs.append(job)

    def add_body(br, color_spec, label, matched_by):
        key = ("body", br["body_index"])
        if key in used:
            _bad("同一个体被多个 target 重复选中：#%d（%s）" % (br["body_index"], br["name"]))
        used.add(key)
        jobs.append({"kind": "body", "rec": br, "color": color_spec,
                     "label": label, "matchedBy": matched_by})

    for ti, tgt in enumerate(targets):
        if not isinstance(tgt, dict):
            _bad("targets[%d] 必须是对象" % ti)
        kind = str(tgt.get("kind") or tgt.get("type") or "").strip().lower()
        if kind in ("face", "faces"):
            kind = "face"
        elif kind in ("body", "bodies"):
            kind = "body"
        elif not kind:
            face_keys = ("face_index", "index", "face", "face_indices", "indices",
                         "point_mm", "points", "point", "face_point_mm")
            kind = "face" if any(k in tgt for k in face_keys) else "body"
        else:
            _bad("targets[%d].kind 只支持 face/body，收到 %r" % (ti, kind))
        color_spec = _resolve_color(tgt.get("color"), palette_seq)
        palette_seq += 1
        label = str(tgt.get("label") or tgt.get("group") or tgt.get("note") or "")
        tol = tgt.get("tolerance_mm", default_tol)
        try:
            tol = float(tol)
        except (TypeError, ValueError):
            _bad("targets[%d].tolerance_mm 必须是数字" % ti)

        if kind == "face":
            found = False
            idx_vals = []
            if tgt.get("face_indices") is not None:
                idx_vals.extend(tgt["face_indices"] if isinstance(tgt["face_indices"], list)
                                else [tgt["face_indices"]])
            elif tgt.get("indices") is not None:
                idx_vals.extend(tgt["indices"] if isinstance(tgt["indices"], list)
                                else [tgt["indices"]])
            if tgt.get("face_index") is not None:
                idx_vals.extend(tgt["face_index"] if isinstance(tgt["face_index"], list)
                                else [tgt["face_index"]])
            elif tgt.get("index") is not None:
                idx_vals.extend(tgt["index"] if isinstance(tgt["index"], list)
                                else [tgt["index"]])
            elif tgt.get("face") is not None and not isinstance(tgt.get("face"), str):
                idx_vals.extend(tgt["face"] if isinstance(tgt["face"], list)
                                else [tgt["face"]])
            for raw_idx in idx_vals:
                try:
                    idx = int(raw_idx)
                except (TypeError, ValueError):
                    _bad("targets[%d] 的 face 序号不是整数：%r" % (ti, raw_idx))
                if idx not in face_by_index:
                    _bad("targets[%d] 的 face 序号 %d 不存在（当前共 %d 个面，序号 0..%d）"
                         % (ti, idx, len(all_faces), len(all_faces) - 1))
                add_face(face_by_index[idx], color_spec, label, "index")
                found = True
            pts_raw = None
            for key in ("point_mm", "points", "point", "face_point_mm"):
                if tgt.get(key) is not None:
                    pts_raw = tgt[key]
                    break
            if pts_raw is not None:
                for pt in _as_points(pts_raw):
                    rec, dist = _match_point_to_face(all_faces, pt, tol)
                    add_face(rec, color_spec, label, "point",
                             {"distance_mm": round(dist, 4), "point_mm": pt})
                    found = True
            if not found:
                _bad("targets[%d] 是 face，但没有给 face_index/index 或 point_mm" % ti)
        else:
            found = False
            b_idx_vals = []
            if tgt.get("body_indices") is not None:
                b_idx_vals.extend(tgt["body_indices"] if isinstance(tgt["body_indices"], list)
                                  else [tgt["body_indices"]])
            elif tgt.get("indices") is not None:
                b_idx_vals.extend(tgt["indices"] if isinstance(tgt["indices"], list)
                                  else [tgt["indices"]])
            for key in ("body_index", "index"):
                if tgt.get(key) is not None:
                    b_idx_vals.extend(tgt[key] if isinstance(tgt[key], list) else [tgt[key]])
            if tgt.get("body") is not None and isinstance(tgt["body"], (int, list)):
                b_idx_vals.extend(tgt["body"] if isinstance(tgt["body"], list) else [tgt["body"]])
            for raw_idx in b_idx_vals:
                try:
                    idx = int(raw_idx)
                except (TypeError, ValueError):
                    _bad("targets[%d] 的 body 序号不是整数：%r" % (ti, raw_idx))
                if idx not in body_by_index:
                    _bad("targets[%d] 的 body 序号 %d 不存在（当前共 %d 个体，序号 0..%d）"
                         % (ti, idx, len(bodies), len(bodies) - 1))
                add_body(body_by_index[idx], color_spec, label, "index")
                found = True
            b_names = []
            if tgt.get("body_names") is not None:
                b_names.extend(tgt["body_names"] if isinstance(tgt["body_names"], list)
                               else [tgt["body_names"]])
            for key in ("body_name", "name"):
                if tgt.get(key) is not None:
                    b_names.extend(tgt[key] if isinstance(tgt[key], list) else [tgt[key]])
            if tgt.get("body") is not None and isinstance(tgt["body"], str):
                b_names.append(tgt["body"])
            for raw_name in b_names:
                name = str(raw_name)
                cands = body_by_name.get(name) or []
                if not cands:
                    # 宽松匹配：同名去首尾空白后唯一命中
                    cands = [br for br in bodies if br["name"].strip() == name.strip()]
                if len(cands) != 1:
                    names = ", ".join("%d:%s" % (b["body_index"], b["name"]) for b in bodies[:12])
                    _bad("targets[%d] 的 body 名 %r %s（当前体：%s）"
                         % (ti, name, "不存在" if not cands else "不唯一", names))
                add_body(cands[0], color_spec, label, "name")
                found = True
            if not found:
                _bad("targets[%d] 是 body，但没有给 body_name/name/body_index" % ti)
    return jobs


# ---------------------------------------------------------------- 清理

def _remove_body_override(body):
    for name in ("RemoveMaterialProperty", "RemoveMaterialProperty2"):
        fn = getattr(body, name, None)
        if callable(fn):
            try:
                fn(1)
                return True, None
            except Exception as exc:  # noqa: BLE001
                return False, "%s: %s" % (name, exc)
    return False, "IBody2 没有 RemoveMaterialProperty"


def _remove_face_override(face):
    for name in ("RemoveMaterialProperty2", "RemoveMaterialProperty"):
        fn = getattr(face, name, None)
        if callable(fn):
            try:
                fn(1)
                return True, None
            except Exception as exc:  # noqa: BLE001
                return False, "%s: %s" % (name, exc)
    return False, "IFace2 没有 RemoveMaterialProperty2"


def _body_summary(doc, include_hidden=True):
    """只做便宜的体级枚举与 GetFaceCount 计数，不取 GetFaces/逐面属性。"""
    visible_only = not include_hidden
    entries = []
    for btype, label in ((0, "solid"), (1, "surface")):
        try:
            bodies = sw_com._value(doc, "GetBodies2", btype, visible_only) or []
        except Exception as exc:  # noqa: BLE001
            log("diag 枚举 GetBodies2(%d) 失败: %s" % (btype, exc))
            bodies = []
        for order, body in enumerate(bodies):
            try:
                name = str(sw_com._value(body, "Name") or "")
            except Exception:  # noqa: BLE001
                name = ""
            bvals, has_b = _body_read(body)
            face_count = None
            try:
                raw_fc = sw_com._value(body, "GetFaceCount")
                if raw_fc is not None:
                    face_count = max(0, int(raw_fc))
            except Exception:  # noqa: BLE001
                face_count = None
            entries.append({
                "body": body, "type": label, "name": name, "order": order,
                "hasBody": has_b, "bvals": bvals, "face_count": face_count,
            })
    return entries


def _body_only_scan(entries, total_faces, reason):
    """大网格/计数不可用时的降级扫描：只读体级覆盖，不做逐面 GetFaces。"""
    bodies_over = []
    body_details = []
    for bi, e in enumerate(entries):
        if not e.get("hasBody"):
            continue
        bodies_over.append(e["name"])
        body_details.append({
            "kind": "body",
            "bodyIndex": bi,
            "bodyName": e["name"],
            "bodyType": e["type"],
            "rgbRaw": [round(float(v), 4) for v in (e.get("bvals") or [])[:3]],
        })
    return {
        "bodies": len(entries),
        "faces": total_faces,
        "faceOverrides": [],
        "bodyOverrides": bodies_over,
        "faceOverrideDetails": [],
        "bodyOverrideDetails": body_details,
        "overrideCount": len(bodies_over),
        "faceScanSkipped": True,
        "faceScanSkipReason": reason,
        "faceScanLimit": DIAG_MAX_FACE_SCAN,
    }


def _scan_overrides(doc, include_hidden=True):
    """扫描面/体的材质覆盖状态（只读）。返回计数、索引与颜色/位置明细。

    大网格（总面数 > DIAG_MAX_FACE_SCAN）只扫体级覆盖并标记 faceScanSkipped；
    避免逐面 COM 调用把 capture/view/verify 拖过操作预算。
    """
    started = time.perf_counter()
    entries = _body_summary(doc, include_hidden=include_hidden)
    counts = [e.get("face_count") for e in entries]
    count_unknown = any(c is None for c in counts)
    total_faces = sum(c for c in counts if c is not None)
    if count_unknown:
        _diag_phase("skip_large_mesh", started,
                    "reason=face_count_unavailable bodies=%d knownFaces=%d limit=%d"
                    % (len(entries), total_faces, DIAG_MAX_FACE_SCAN))
        return _body_only_scan(entries, None,
                               "部分实体 GetFaceCount 不可用，无法确认面数，跳过逐面扫描")
    if total_faces > DIAG_MAX_FACE_SCAN:
        _diag_phase("skip_large_mesh", started,
                    "bodies=%d faces=%d limit=%d" % (len(entries), total_faces, DIAG_MAX_FACE_SCAN))
        return _body_only_scan(
            entries, total_faces,
            "总面数 %d 超过逐面扫描上限 %d" % (total_faces, DIAG_MAX_FACE_SCAN))

    _diag_phase("face_scan_start", started, "bodies=%d faces=%d" % (len(entries), total_faces))
    has_override = any(e.get("hasBody") for e in entries)
    if not has_override:
        for e in entries:
            try:
                face_objs = sw_com._value(e["body"], "GetFaces") or []
            except Exception:  # noqa: BLE001
                face_objs = []
            for face in face_objs:
                _fvals, has_f = _face_read(face)
                if has_f:
                    has_override = True
                    break
            if has_override:
                break
    if not has_override:
        return {
            "bodies": len(entries),
            "faces": total_faces,
            "faceOverrides": [],
            "bodyOverrides": [],
            "faceOverrideDetails": [],
            "bodyOverrideDetails": [],
            "overrideCount": 0,
            "faceScanSkipped": False,
        }
    _diag_phase("override_details", started, "bodies=%d faces=%d" % (len(entries), total_faces))
    bodies = _enumerate_bodies(doc, include_hidden=include_hidden)
    faces_over = []
    bodies_over = []
    face_details = []
    body_details = []
    for bi, br in enumerate(bodies):
        bvals, has_b = _body_read(br["body"])
        if has_b:
            bodies_over.append(br["name"])
            body_details.append({
                "kind": "body",
                "bodyIndex": bi,
                "bodyName": br["name"],
                "bodyType": br["type"],
                "rgbRaw": [round(float(v), 4) for v in (bvals or [])[:3]],
            })
        for fr in br["faces"]:
            fvals, has_f = _face_read(fr["face"])
            if has_f:
                faces_over.append(fr["index"])
                face_details.append({
                    "kind": "face",
                    "faceIndex": fr["index"],
                    "faceInBody": fr.get("face_in_body"),
                    "bodyIndex": fr.get("body_index", bi),
                    "bodyName": fr.get("body_name") or br["name"],
                    "bodyType": fr.get("body_type") or br["type"],
                    "centerMm": fr.get("center_mm"),
                    "areaMm2": fr.get("area_mm2"),
                    "rgbRaw": [round(float(v), 4) for v in (fvals or [])[:3]],
                })
    return {
        "bodies": len(bodies),
        "faces": sum(len(br["faces"]) for br in bodies),
        "faceOverrides": faces_over,
        "bodyOverrides": bodies_over,
        "faceOverrideDetails": face_details,
        "bodyOverrideDetails": body_details,
        "overrideCount": len(faces_over) + len(bodies_over),
        "faceScanSkipped": False,
    }


def _probe_overrides(doc, include_hidden=True):
    """兼容旧调用：返回 (body_count, face_count, has_override)。"""
    scan = _scan_overrides(doc, include_hidden=include_hidden)
    return scan.get("bodies"), scan.get("faces"), bool(scan.get("overrideCount"))


def scan_overrides(doc, include_hidden=True):
    """公开给交付闸门：扫描文档是否仍有临时/任意材质覆盖。"""
    return _scan_overrides(doc, include_hidden=include_hidden)


def color_state(doc):
    """只读汇总当前文档的诊断着色状态（状态 sidecar + 实际面/体材质覆盖）。

    供 capture/view/verify_delivery/交付审计复用：既看登记在案的诊断态，也全量扫描
    实际材质覆盖，避免手动改色或旧版本残留绕过状态文件。图纸类文档跳过。
    """
    dtype = sw_com._doc_type(doc)
    state_entry = active_tint(doc)
    if dtype == sw_com.SW_DOC_DRAWING:
        return {
            "skipped": True,
            "reason": "工程图不参与诊断着色门禁",
            "docType": sw_com.DOC_TYPE_NAMES.get(dtype, "工程图"),
            "enforced": False,
            "tintActive": False,
            "tintState": None,
            "overrideCount": 0,
            "faceOverrides": [],
            "bodyOverrides": [],
            "faceOverrideDetails": [],
            "bodyOverrideDetails": [],
            "overrideDetails": [],
            "diagnosticCount": 0,
            "diagnosticOverrideCount": 0,
            "formalCount": 0,
            "formalOverrideCount": 0,
            "bodies": 0,
            "faces": 0,
            "scanError": None,
            "clean": True,
        }
    enforced = dtype in (0, sw_com.SW_DOC_PART)
    scan = None
    scan_error = None
    if enforced:
        try:
            scan = _scan_overrides(doc, include_hidden=True)
        except Exception as exc:  # noqa: BLE001
            scan_error = "%s: %s" % (type(exc).__name__, exc)
    tint_active = bool(state_entry)
    override_count = int((scan or {}).get("overrideCount") or 0)
    face_details = _classify_override_details(
        (scan or {}).get("faceOverrideDetails"), tint_active)
    body_details = _classify_override_details(
        (scan or {}).get("bodyOverrideDetails"), tint_active)
    override_details = face_details + body_details
    diagnostic_details = [d for d in override_details if d.get("diagnostic")]
    formal_details = [d for d in override_details if not d.get("diagnostic")]
    clean = (not tint_active) and override_count == 0 and not scan_error
    return {
        "skipped": False,
        "docType": sw_com.DOC_TYPE_NAMES.get(dtype, "未知(%s)" % dtype),
        "enforced": enforced,
        "tintActive": tint_active,
        "tintState": state_entry,
        "overrideCount": override_count,
        "faceOverrides": list((scan or {}).get("faceOverrides") or []),
        "bodyOverrides": list((scan or {}).get("bodyOverrides") or []),
        "faceOverrideDetails": face_details,
        "bodyOverrideDetails": body_details,
        "overrideDetails": override_details,
        "diagnosticCount": len(diagnostic_details),
        "diagnosticOverrideCount": len(diagnostic_details),
        "formalCount": len(formal_details),
        "formalOverrideCount": len(formal_details),
        "bodies": (scan or {}).get("bodies"),
        "faces": (scan or {}).get("faces"),
        "faceScanSkipped": bool((scan or {}).get("faceScanSkipped")),
        "faceScanSkipReason": (scan or {}).get("faceScanSkipReason"),
        "faceScanLimit": (scan or {}).get("faceScanLimit"),
        "scanError": scan_error,
        "clean": bool(clean),
    }


def _short_list(values, limit=8):
    values = list(values or [])
    text = ", ".join(str(v) for v in values[:limit])
    if len(values) > limit:
        text += "…(+%d)" % (len(values) - limit)
    return text


def _clear_doc_state(doc):
    """清掉文档在诊断状态 sidecar 里的登记；返回清理前后的状态文件信息。"""
    key, title, path = _doc_key(doc)
    state_docs = _load_state()
    had_state = False
    if key in state_docs:
        had_state = bool(state_docs[key].get("active"))
        state_docs.pop(key, None)
    state_path = None
    state_error = None
    try:
        state_path = _save_state(state_docs)
    except Exception as exc:  # noqa: BLE001
        state_error = str(exc)
    return {
        "key": key,
        "title": title,
        "path": path,
        "stateCleared": had_state,
        "stateFile": state_path,
        "stateError": state_error,
    }


def clear_doc_tint(doc):
    """全量清掉当前文档的面/体材质覆盖并移除诊断状态登记（供 diag_clear 与门禁复用）。"""
    res = _clear_all_overrides(doc)
    state = _clear_doc_state(doc)
    res.update(state)
    return res


def snapshot_style_state(doc):
    """记录全部面/体材质覆盖与诊断 sidecar 登记，供临时着色后原样恢复。

    仅用于同进程临时显示态（view/capture 的 tint 参数），返回里的对象句柄
    只能在当前文档拓扑未变、进程存活期间使用。
    """
    bodies = _enumerate_bodies(doc, include_hidden=True)
    faces_snap = []
    bodies_snap = []
    for br in bodies:
        bvals, has_b = _body_read(br["body"])
        if has_b and bvals:
            bodies_snap.append((br["body"], list(bvals)))
        for fr in br["faces"]:
            fvals, has_f = _face_read(fr["face"])
            if has_f and fvals:
                faces_snap.append((fr["face"], list(fvals)))
    key, _title, _path = _doc_key(doc)
    state_docs = _load_state()
    prev_state = state_docs.get(key)
    return {
        "faces": faces_snap,
        "bodies": bodies_snap,
        "stateKey": key,
        "statePrev": prev_state,
    }


def restore_style_state(doc, snapshot):
    """把材质覆盖、诊断 sidecar 恢复到 snapshot_style_state 时的状态并回读。

    先清掉临时着色，再把调用前已有的正式/诊断覆盖逐个写回；最后按覆盖总数
    与写回结果判断 restored，不把“清干净了但丢了正式颜色”误报成恢复成功。
    """
    snapshot = snapshot or {}
    errors = []
    try:
        cleared = _clear_all_overrides(doc)
        if not cleared.get("clean"):
            errors.append("清临时材质覆盖未完全干净（remaining=%s）"
                          % cleared.get("remainingOverrideCount"))
    except Exception as exc:  # noqa: BLE001
        errors.append("清临时材质覆盖失败: %s" % exc)

    restored_faces = 0
    restored_bodies = 0
    for face, vals in snapshot.get("faces") or []:
        try:
            face.SetMaterialPropertyValues2(_variant_doubles(vals), 1)
            restored_faces += 1
        except Exception as exc:  # noqa: BLE001
            errors.append("恢复面颜色失败: %s" % exc)
    for body, vals in snapshot.get("bodies") or []:
        try:
            setattr(body, "MaterialPropertyValues2", _variant_doubles(vals))
            restored_bodies += 1
        except Exception as exc:  # noqa: BLE001
            errors.append("恢复体颜色失败: %s" % exc)

    state_key = snapshot.get("stateKey")
    state_error = None
    if state_key:
        try:
            state_docs = _load_state()
            prev = snapshot.get("statePrev")
            if prev is None:
                state_docs.pop(state_key, None)
            else:
                state_docs[state_key] = prev
            _save_state(state_docs)
        except Exception as exc:  # noqa: BLE001
            state_error = str(exc)
            errors.append("恢复诊断状态登记失败: %s" % exc)

    try:
        sw_com._value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    try:
        after = _scan_overrides(doc, include_hidden=True)
        remaining = int(after.get("overrideCount") or 0)
        scan_error = None
    except Exception as exc:  # noqa: BLE001
        remaining = None
        scan_error = str(exc)
        errors.append("回读材质覆盖失败: %s" % exc)
    expected = len(snapshot.get("faces") or []) + len(snapshot.get("bodies") or [])
    restored = (not errors) and (remaining == expected)
    return {
        "restored": bool(restored),
        "expectedOverrideCount": expected,
        "remainingOverrideCount": remaining,
        "restoredFaces": restored_faces,
        "restoredBodies": restored_bodies,
        "scanError": scan_error,
        "stateError": state_error,
        "errors": errors,
    }


def color_gate(doc, allow_diag_color=False, allow_color_override=False,
               auto_clear=False, phase="capture"):
    """出图/交付前的诊断着色门禁（建模规范条 13）。

    默认：发现诊断着色登记或诊断来源的面/体材质覆盖就拒绝出图/交付，给出处理提示。
    非诊断调色板覆盖（如 Hole Wizard 白色孔壁、模型正式配色）归为 formal：不阻断，
    自动放行并附告警与逐面明细（颜色/中心/面积/来源）；需要显式豁免调色板同色覆盖时：
      allow_diag_color=true    内部校验用的带色图，回包标 diagnosticColor=true；
                               交付前仍须 diag_clear 并重新取干净图。
      allow_color_override=true 调色板同色但确属正式配色时显式确认为正式外观放行。
      auto_clear=true          先全量 diag_clear 再继续（仅适合确认是诊断临时色）。
    """
    st = color_state(doc)
    if st.get("skipped"):
        return {
            "applied": False,
            "status": "skipped",
            "clean": True,
            "diagnosticColor": False,
            "formalColors": False,
            "warnings": [],
            "state": st,
        }
    if st.get("scanError"):
        raise sw_com.SwError(
            "DIAG_COLOR_SCAN_FAILED：扫描面/体材质覆盖失败，无法确认是否干净（%s）"
            % st["scanError"])

    if auto_clear and (st.get("tintActive") or st.get("overrideCount")):
        cleared = clear_doc_tint(doc)
        after = color_state(doc)
        if not after.get("clean"):
            raise sw_com.SwError(
                "DIAG_CLEAR_FAILED：自动清色后仍不干净（剩余材质覆盖 %d，状态=%s）"
                % (after.get("overrideCount") or 0,
                   "active" if after.get("tintActive") else "clear"))
        return {
            "applied": True,
            "status": "auto_cleared",
            "clean": True,
            "diagnosticColor": False,
            "formalColors": False,
            "cleared": {
                "facesWithOverrideBefore": cleared.get("facesWithOverrideBefore"),
                "bodiesWithOverrideBefore": cleared.get("bodiesWithOverrideBefore"),
                "remainingOverrideCount": cleared.get("remainingOverrideCount"),
                "stateCleared": cleared.get("stateCleared"),
                "clean": cleared.get("clean"),
            },
            "warnings": ["已按 auto_clear_diag 清掉全部面/体材质覆盖并回读干净；重新抓图即默认外观。"],
            "state": after,
        }

    diag_n = int(st.get("diagnosticCount") or 0)
    formal_n = int(st.get("formalCount") or 0)
    details_text = _format_override_details(st.get("overrideDetails") or [], limit=6)
    scan_skipped = bool(st.get("faceScanSkipped"))
    skip_warning = ""
    if scan_skipped:
        skip_warning = (
            "大网格跳过逐面材质覆盖扫描（%s；总面数=%s，上限=%s）：仅校验体级覆盖与诊断着色登记，"
            "不冒充逐面检查结果" % (
                st.get("faceScanSkipReason") or "面数超限",
                st.get("faces"), st.get("faceScanLimit") or DIAG_MAX_FACE_SCAN))
    if st.get("tintActive"):
        if allow_diag_color and phase != "verify":
            return {
                "applied": True,
                "status": "bypass_diagnostic",
                "clean": False,
                "diagnosticColor": True,
                "formalColors": False,
                "warnings": ["当前带诊断着色（已传 allow_diag_color=true）：这张图只能作内部校验，"
                             "不得当成品图交付；交付前必须先 diag_clear 再重新取干净图。"],
                "state": st,
            }
        detail = "面覆盖 %s；体覆盖 %s；明细：%s" % (
            _short_list(st.get("faceOverrides")),
            _short_list(st.get("bodyOverrides")),
            details_text)
        raise sw_com.SwError(
            "DIAG_TINT_ACTIVE：当前文档处于诊断着色状态（%d 个面/体带材质覆盖；%s）。"
            "交付前必须先 diag_clear 清色并重新取图；若只是内部校验要拍带色图，显式传 "
            "allow_diag_color:true（该图不得交付）；若确认是诊断临时色，也可传 "
            "auto_clear_diag:true 先自动清色再抓图。"
            % (st.get("overrideCount") or 0, detail))
    if st.get("overrideCount"):
        if diag_n > 0:
            if allow_diag_color and phase != "verify":
                return {
                    "applied": True,
                    "status": "bypass_diagnostic",
                    "clean": False,
                    "diagnosticColor": True,
                    "formalColors": False,
                    "warnings": ["当前有诊断调色板/诊断状态材质覆盖（已传 allow_diag_color=true 放行）："
                                 "该图只能作内部校验，不得当成品图交付。%s" % details_text],
                    "state": st,
                }
            if allow_color_override:
                return {
                    "applied": True,
                    "status": "bypass_formal",
                    "clean": False,
                    "diagnosticColor": False,
                    "formalColors": True,
                    "warnings": ["检测到 %d 个诊断状态/诊断调色板覆盖，已按 allow_color_override=true "
                                 "显式确认为正式外观放行；请核对不是诊断临时色：%s"
                                 % (diag_n, details_text)],
                    "state": st,
                }
            detail = ("面覆盖 %s；体覆盖 %s；明细：%s" % (
                _short_list(st.get("faceOverrides")),
                _short_list(st.get("bodyOverrides")),
                details_text))
            raise sw_com.SwError(
                "DIAG_COLOR_RESIDUE：当前文档仍有 %d 个面/体带材质覆盖，其中诊断来源 %d 个、"
                "非诊断正式外观 %d 个（%s）。诊断临时色请先 diag_clear 清理并回读干净；"
                "非调色板颜色（如 Hole Wizard 白色孔壁）会自动按正式外观告警放行，"
                "只有确认调色板同色覆盖确属正式配色时才传 allow_color_override:true。"
                % (st.get("overrideCount") or 0, diag_n, formal_n, detail))
        if formal_n > 0 or int(st.get("overrideCount") or 0) > 0:
            warnings = [
                "检测到 %d 个非诊断外观覆盖（正式外观，如 Hole Wizard 白色孔壁），"
                "已自动放行并保留告警；无需 allow_color_override，也不要用 diag_clear "
                "反复清这类正式外观。明细：%s" % (formal_n or st.get("overrideCount") or 0, details_text)
            ]
            if allow_color_override:
                warnings.append("已同时收到 allow_color_override=true（显式确认正式外观）。")
            if skip_warning:
                warnings.append(skip_warning)
            return {
                "applied": True,
                "status": "bypass_formal",
                "clean": False,
                "diagnosticColor": False,
                "formalColors": True,
                "faceScanSkipped": scan_skipped,
                "warnings": warnings,
                "state": st,
            }
    return {
        "applied": True,
        "status": "clean",
        "clean": True,
        "diagnosticColor": False,
        "formalColors": False,
        "faceScanSkipped": scan_skipped,
        "warnings": [skip_warning] if skip_warning else [],
        "state": st,
    }


def _clear_all_overrides(doc):
    """扫描所有面/体并清掉全部材质覆盖；返回前后计数与回读校验结果。"""
    bodies = _enumerate_bodies(doc, include_hidden=True)
    errors = []
    faces_before = 0
    bodies_before = 0
    faces_total = 0
    bodies_total = 0
    for br in bodies:
        bodies_total += 1
        _bv, has_b = _body_read(br["body"])
        if has_b:
            bodies_before += 1
        ok, err = _remove_body_override(br["body"])
        if not ok:
            errors.append("body %s: %s" % (br["name"], err))
        for fr in br["faces"]:
            faces_total += 1
            _fv, has_f = _face_read(fr["face"])
            if has_f:
                faces_before += 1
            ok, err = _remove_face_override(fr["face"])
            if not ok:
                errors.append("face #%d(%s): %s" % (fr["index"], br["name"], err))
    try:
        sw_com._value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    after = _scan_overrides(doc, include_hidden=True)
    clean = after["overrideCount"] == 0 and not errors
    return {
        "facesTotal": faces_total,
        "bodiesTotal": bodies_total,
        "facesWithOverrideBefore": faces_before,
        "bodiesWithOverrideBefore": bodies_before,
        "remainingFaces": after["faceOverrides"],
        "remainingBodies": after["bodyOverrides"],
        "remainingOverrideCount": after["overrideCount"],
        "clean": clean,
        "errors": errors,
    }


# ---------------------------------------------------------------- ops

@op
def diag_tint(args):
    """诊断着色（条 13）：给面/体临时上色辅助分面识读，返回颜色映射清单并登记诊断态。

    scope=faces|bodies 自动全量上色；或 targets=[{kind:"face"|"body", index/point_mm/
    body_name, color?, label?}] 显式指定（color 省略按调色板轮转）。
    默认先清掉已有临时颜色（clear_first=true）；只改显示材质、不改几何，不保存文档。
    交付前必须调用 diag_clear 清理并重新抓图。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_DOC：拿不到目标文档，无法诊断着色")
    include_hidden = bool(args.get("include_hidden"))
    bodies = _enumerate_bodies(doc, include_hidden=include_hidden)
    if not bodies:
        raise sw_com.SwError("NO_BODIES：当前文档没有%s实体/曲面体，无法诊断着色"
                             % ("隐藏或可见的" if include_hidden else "可见的"))

    default_tol = args.get("tolerance_mm", 0.5)
    try:
        default_tol = float(default_tol)
    except (TypeError, ValueError):
        _bad("tolerance_mm 必须是数字")

    targets_arg = args.get("targets")
    scope = ""
    jobs = []
    if targets_arg is not None:
        jobs = _resolve_targets(targets_arg, bodies, default_tol)
        mode = "explicit"
    else:
        scope = str(args.get("scope") or args.get("mode") or "").strip().lower()
        if scope in ("face", "faces"):
            scope = "faces"
            seq = 0
            for br in bodies:
                for fr in br["faces"]:
                    jobs.append({"kind": "face", "rec": fr,
                                 "color": _resolve_color(None, seq),
                                 "label": "", "matchedBy": "auto"})
                    seq += 1
            mode = "auto"
        elif scope in ("body", "bodies"):
            scope = "bodies"
            for seq, br in enumerate(bodies):
                jobs.append({"kind": "body", "rec": br,
                             "color": _resolve_color(None, seq),
                             "label": "", "matchedBy": "auto"})
            mode = "auto"
        else:
            _bad("需要 scope:\"faces\"|\"bodies\"，或给 targets:[...] 显式指定要着色的面/体")
    if not jobs:
        raise sw_com.SwError("NO_TARGETS：没有解析到任何要着色的面/体")

    clear_first = args.get("clear_first")
    clear_first = True if clear_first is None else bool(clear_first)
    cleared_before = None
    if clear_first:
        cleared_before = _clear_all_overrides(doc)

    # 先体后面：体色打底，面级覆盖再压上去。
    applied = []
    errors = []
    order_jobs = ([j for j in jobs if j["kind"] == "body"] +
                  [j for j in jobs if j["kind"] == "face"])
    for job in order_jobs:
        color_spec = job["color"]
        rgb = _hex_to_rgb(color_spec["color"])
        rec = job["rec"]
        entry = {}
        if job["kind"] == "face":
            rec = rec  # 面记录
            entry = _face_public(rec)
            try:
                rec["face"].SetMaterialPropertyValues2(_variant_doubles(_mat_tuple(rgb)), 1)
                vals, _has = _face_read(rec["face"])
                entry["verified"] = _rgb_close(vals, rgb)
            except Exception as exc:  # noqa: BLE001
                entry["verified"] = False
                errors.append("face #%d(%s): %s" % (rec["index"], rec["body_name"], exc))
        else:
            br = rec
            entry = _body_public(br)
            try:
                setattr(br["body"], "MaterialPropertyValues2",
                        _variant_doubles(_mat_tuple(rgb)))
                vals, _has = _body_read(br["body"])
                entry["verified"] = _rgb_close(vals, rgb)
            except Exception as exc:  # noqa: BLE001
                entry["verified"] = False
                errors.append("body #%d(%s): %s" % (br["body_index"], br["name"], exc))
        entry.update({
            "color": color_spec["color"],
            "colorName": color_spec["colorName"],
            "rgb": [round(v, 4) for v in rgb],
            "label": job.get("label") or "",
            "matchedBy": job.get("matchedBy") or "",
        })
        if job.get("point_mm") is not None:
            entry["point_mm"] = job["point_mm"]
        if job.get("distance_mm") is not None:
            entry["distance_mm"] = job["distance_mm"]
        applied.append(entry)

    try:
        sw_com._value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass

    key, title, path = _doc_key(doc)
    state_docs = _load_state()
    # 按应用顺序登记：与响应 targets 一致（体在前、面在后）
    state_docs[key] = {
        "doc": title,
        "path": path,
        "active": True,
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": mode,
        "scope": scope or None,
        "targets": applied,
    }
    try:
        state_path = _save_state(state_docs)
    except Exception as exc:  # noqa: BLE001
        state_path = None
        errors.append("state save: %s" % exc)

    unverified = [e for e in applied if not e.get("verified")]
    if errors and len(errors) >= len(applied):
        raise sw_com.SwError("DIAG_TINT_FAILED：着色未生效（%s）" % "；".join(errors[:4]))
    out = {
        "ok": True,
        "op": "diag_tint",
        "doc": title,
        "path": path,
        "mode": mode,
        "scope": scope or None,
        "applied": len(applied),
        "verifiedCount": len(applied) - len(unverified),
        "palette": [{"name": n, "hex": h} for n, h in PALETTE],
        "targets": applied,
        "clearedBefore": cleared_before,
        "active": True,
        "stateFile": state_path,
        "note": "诊断着色是临时显示态，只用于校验；交付前必须调用 diag_clear 清理并重新抓图。",
    }
    if unverified:
        out["warning"] = ("%d 个目标回读颜色与设定不一致，可能有残留或显示异常；"
                          "请用 diagnose/截图确认后再决定是否重试。" % len(unverified))
    if errors:
        out["errors"] = errors
    return out
    # 2027-01-01 已进行优化 fp=200bfa9a


@op
def diag_clear(args):
    """清除诊断着色（条 13）：扫描全部面/体清掉所有临时材质覆盖，回读确认 clean。

    幂等：没有颜色覆盖时也可调用，返回 clean=true。交付前必须调用本 op 并重新抓
    预览图确认；不要只清“记得改过的”对象。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_DOC：拿不到目标文档，无法清除诊断着色")
    res = clear_doc_tint(doc)
    title = res.get("title") or sw_com.doc_title(doc) or ""
    path = res.get("path") or sw_com.doc_path(doc) or ""
    had_state = bool(res.get("stateCleared"))
    state_path = res.get("stateFile")
    state_error = res.get("stateError")
    out = {
        "ok": True,
        "op": "diag_clear",
        "doc": title,
        "path": path,
        "clean": bool(res["clean"]),
        "cleared": bool(res["facesWithOverrideBefore"] or res["bodiesWithOverrideBefore"]),
        "facesTotal": res["facesTotal"],
        "bodiesTotal": res["bodiesTotal"],
        "facesWithOverrideBefore": res["facesWithOverrideBefore"],
        "bodiesWithOverrideBefore": res["bodiesWithOverrideBefore"],
        "remainingFaces": res["remainingFaces"],
        "remainingBodies": res["remainingBodies"],
        "remainingOverrideCount": res["remainingOverrideCount"],
        "stateCleared": had_state,
        "stateFile": state_path,
        "active": False,
        "persistenceNote": ("如果材质覆盖来自 Hole Wizard 等特征自带的正式外观（常见白色孔壁），"
                            "save 或重建后可能重新出现；它不是诊断临时色，verify_delivery 会按 "
                            "formal 来源告警放行，不要反复 diag_clear。"),
    }
    warnings = []
    if not res["clean"]:
        warnings.append("仍有 %d 个面/体带材质覆盖（剩余面 %s，剩余体 %s），请排查后重试"
                        % (res["remainingOverrideCount"], res["remainingFaces"],
                           res["remainingBodies"]))
    if res["errors"]:
        warnings.extend(res["errors"][:6])
    if state_error:
        warnings.append("状态文件写入失败：%s" % state_error)
    if warnings:
        out["warning"] = "；".join(warnings)
    return out
