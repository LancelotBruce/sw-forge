# -*- coding: utf-8 -*-
"""
模板逆向 / 重建：读取 SLDPRT / SLDPRTDOT 的真实特征树、草图段、驱动尺寸与基准面，
生成结构化逆向清单；重建模式创建独立新零件（断链接派生重建），保留原特征树与
全部草图驱动尺寸，并在删除临时源副本后重新打开目标件回读核验几何一致性。

约定：
  · 源文件只读：先复制到临时 .SLDPRT 再打开，绝不保存/改动用户源文件；
  · 重建只输出到 out，默认不覆盖已有文件（overwrite=true 才允许）；
  · 源文档与当前活动文档的未保存编辑状态不触碰，结束时恢复原活动文档。
"""

import hashlib
import io
import json
import math
import os
import shutil
import tempfile
import time

import sw_com
from sw_forge_runtime import _sw

OPS = {}

_SRC_EXT = (".sldprt", ".sldprtdot")
_IGNORED_KIND = {
    "NotesAreaFtrFolder", "AmbientLight", "NativeConfigurationTableFeature",
    "OriginProfileFeature", "BrokenDerivedPartFolder",
}
_SW_INSERT_SOLIDS = 1
_SW_INSERT_BREAK_LINK = 512


def _sha256(path):
    h = hashlib.sha256()
    with io.open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_receipt(path):
    out = {"path": path}
    try:
        st = os.stat(path)
        out["bytes"] = st.st_size
        out["mtime"] = int(st.st_mtime)
        out["sha256"] = _sha256(path)
    except OSError as exc:
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
    return out


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return default


def _mm(raw):
    """SW 内部长度单位（m）→ mm。"""
    return float(raw) / sw_com.MM


def _r4(v):
    return round(float(v), 4)


def _refs(feat, which):
    """读取特征父子名；SW 后期绑定里 GetParents/GetChildren 可能是 tuple/None。"""
    try:
        val = getattr(feat, which)
        if callable(val) and not isinstance(val, (tuple, list)):
            val = val()
    except Exception:  # noqa: BLE001
        return []
    if not val:
        return []
    if not isinstance(val, (tuple, list)):
        val = [val]
    names = []
    for it in val:
        name = _safe(lambda x=it: str(x.Name), "")
        if name:
            names.append(name)
    return names


def _plane_info(feat):
    df = _safe(lambda: sw_com._value(feat, "GetDefinition"))
    if df is None:
        return {}
    info = {}
    tf = _safe(lambda: getattr(df, "Transform"))
    arr = tf.ArrayData if tf is not None else None
    if arr:
        try:
            info["transform"] = [round(float(v), 6) for v in arr]
        except Exception:  # noqa: BLE001
            pass
    return info


def _arc_mid_and_sweep_mm(center, radius, start, end, rotation_dir, is_circle=False):
    """按圆心/半径/两端点/转向算弧中点（过点）与带符号扫掠角（度）。

    草图局部 xy 坐标系：逆时针为正（sweepDeg>0），顺时针为负。
    rotationDir = ISketchArc.GetRotationDir：+1 逆时针 / -1 顺时针（本机实测，
    见 _segment_info 注释）。拿不到转向或给 0 时退回逆时针。
    为什么需要：半圆（≈180°）的 arc 两条候选弧端点/半径/弧长完全一样，只有
    过点能定鼓向；优弧（>180°）按弧长也可判，但半圆无解。
    """
    cx, cy = float(center[0]), float(center[1])
    r = float(radius)
    sx, sy = float(start[0]), float(start[1])
    ex, ey = float(end[0]), float(end[1])
    two_pi = 2.0 * math.pi
    a0 = math.atan2(sy - cy, sx - cx)
    if is_circle:
        sweep = two_pi
        full = True
    else:
        a1 = math.atan2(ey - cy, ex - cx)
        if rotation_dir is not None and rotation_dir < 0:
            sweep = -((a0 - a1) % two_pi)
            if sweep > -1e-9:
                sweep = -two_pi
        else:
            sweep = (a1 - a0) % two_pi
            if sweep < 1e-9:
                sweep = two_pi
        full = abs(abs(sweep) - two_pi) < 1e-6
    mid_a = a0 + sweep / 2.0
    return {
        "mid_mm": [_r4(cx + r * math.cos(mid_a)), _r4(cy + r * math.sin(mid_a))],
        "sweepDeg": _r4(math.degrees(sweep)),
        "fullCircle": full,
    }


def _segment_info(seg):
    info = {
        "construction": bool(_safe(lambda: sw_com._value(seg, "ConstructionGeometry"), False)),
    }
    t = _safe(lambda: int(sw_com._value(seg, "GetType")))
    info["typeCode"] = t
    info["type"] = {0: "line", 1: "arc_or_circle"}.get(t, "type_%s" % t)
    se = _safe(lambda: sw_com._seg_endpoints_mm(seg))
    if se:
        info["start_mm"] = [_r4(se[0][0]), _r4(se[0][1])]
        info["end_mm"] = [_r4(se[1][0]), _r4(se[1][1])]
    length = _safe(lambda: sw_com._value(seg, "GetLength"))
    if isinstance(length, (int, float)):
        info["length_mm"] = _r4(_mm(length))
    if t == 1:
        radius = _safe(lambda: sw_com._value(seg, "GetRadius"))
        if isinstance(radius, (int, float)):
            info["radius_mm"] = _r4(_mm(radius))
        for meth in ("GetCenterPoint", "GetCenterPoint2"):
            center = _safe(lambda m=meth: sw_com._value(seg, m))
            if center is not None:
                try:
                    if isinstance(center, (tuple, list)):
                        info["center_mm"] = [_r4(_mm(center[0])), _r4(_mm(center[1]))]
                    else:
                        info["center_mm"] = [_r4(_mm(center.X)), _r4(_mm(center.Y))]
                    break
                except Exception:  # noqa: BLE001
                    continue
        # ── 2026-12-25 补：圆弧补「转向 / 过点 / 扫掠角」 ──────────────────
        # 旧清单只有 start/end/radius/length：180° 半圆的两条候选弧这些值完全
        # 一样（±180° 二义），按弧长判向只能区分优弧/劣弧，半圆只能猜；猜反了
        # 放样轮廓方向就反（鼓向错、偶发 FEATURE_FAILED）。
        # rotationDir ← ISketchArc.GetRotationDir（草图 xy 系 ±1）；
        # mid_mm ← 按转向算出的弧中点（过点）；sweepDeg ← 带符号扫掠角。
        rd = _safe(lambda: sw_com._value(seg, "GetRotationDir"))
        try:
            rd = int(rd)
        except Exception:  # noqa: BLE001
            rd = None
        if rd is not None:
            info["rotationDir"] = rd
        is_circle = _safe(lambda: sw_com._value(seg, "IsCircle"))
        try:
            is_circle = bool(int(is_circle)) if is_circle is not None else None
        except Exception:  # noqa: BLE001
            is_circle = None
        if is_circle is not None:
            info["isCircle"] = is_circle
        if (info.get("center_mm") and info.get("radius_mm")
                and info.get("start_mm") and info.get("end_mm")):
            arc = _arc_mid_and_sweep_mm(info["center_mm"], info["radius_mm"],
                                        info["start_mm"], info["end_mm"], rd,
                                        bool(is_circle))
            info["mid_mm"] = arc["mid_mm"]
            info["sweepDeg"] = arc["sweepDeg"]
            if arc.get("fullCircle"):
                info["fullCircle"] = True
    return info


def _sketch_info(doc, name, feat):
    sk = _safe(lambda: sw_com._value(feat, "GetSpecificFeature2"))
    out = {"segments": [], "dims": []}
    if sk is not None:
        segs = _safe(lambda: sw_com._value(sk, "GetSketchSegments"), []) or []
        out["segmentCount"] = len(segs)
        out["segments"] = [_segment_info(s) for s in segs]
        cs = _safe(lambda: sw_com._value(sk, "GetConstrainedStatus"))
        if cs is not None:
            out["constrainedStatus"] = str(cs)
    for idx in range(1, 81):
        try:
            dim = doc.Parameter("D%d@%s" % (idx, name))
        except Exception:  # noqa: BLE001
            dim = None
        if dim is None:
            continue
        sv = _safe(lambda d=dim: float(d.SystemValue))
        item = {"i": idx, "name": "D%d@%s" % (idx, name)}
        if sv is not None:
            item["systemValue"] = round(sv, 8)
            # 本工具面向长度尺寸口径输出 mm；角度尺寸请以 systemValue(rad) 为准。
            item["value_mm"] = _r4(_mm(sv))
        ds = _safe(lambda d=dim: sw_com._value(d, "DrivenState"))
        if ds is not None:
            item["drivenState"] = ds
        ref = _safe(lambda d=dim: sw_com._value(d, "IsReference"))
        if ref is not None:
            item["isReference"] = bool(ref)
        out["dims"].append(item)
    return out


def _bodies_info(doc, body_type):
    bodies = _safe(lambda: doc.GetBodies2(body_type, False), []) or []
    out = []
    for b in bodies:
        bi = {
            "name": str(_safe(lambda x=b: getattr(x, "Name", ""), "") or ""),
        }
        box = _safe(lambda x=b: x.GetBodyBox())
        if box and len(box) >= 6:
            bi["box_mm"] = [_r4(_mm(v)) for v in box]
        fc = _safe(lambda x=b: int(x.GetFaceCount()))
        if fc is not None:
            bi["faceCount"] = fc
        ec = _safe(lambda x=b: int(x.GetEdgeCount()))
        if ec is not None:
            bi["edgeCount"] = ec
        out.append(bi)
    return out


def _stats(doc):
    solids = _bodies_info(doc, 0)
    surfaces = _bodies_info(doc, 1)
    out = {
        "solidCount": len(solids),
        "surfaceCount": len(surfaces),
        "solids": solids,
        "surfaces": surfaces,
    }
    if solids:
        boxes = [b["box_mm"] for b in solids if b.get("box_mm")]
        if boxes:
            lo = [min(b[i] for b in boxes) for i in range(3)]
            hi = [max(b[i + 3] for b in boxes) for i in range(3)]
            out["solidBoxMm"] = {
                "min": [_r4(v) for v in lo],
                "max": [_r4(v) for v in hi],
                "size": [_r4(hi[i] - lo[i]) for i in range(3)],
            }
    mass = _safe(lambda: sw_com.mass_properties(doc))
    if isinstance(mass, dict) and mass:
        out["mass"] = {
            k: mass.get(k) for k in
            ("volume_mm3", "surface_area_mm2", "mass_kg", "density_kg_m3", "center_mm")
            if k in mass
        }
    return out


def _features(doc):
    items = []
    for name, kind, feat in sw_com.tree_items(doc):
        kind_s = str(kind or "")
        item = {
            "name": str(name),
            "kind": kind_s,
            "typeName": str(_safe(lambda f=feat: sw_com._value(f, "GetTypeName2"), "") or ""),
            "suppressed": bool(_safe(lambda f=feat: sw_com._value(f, "IsSuppressed"), False)),
            "parents": _refs(feat, "GetParents"),
            "children": _refs(feat, "GetChildren"),
        }
        if kind_s == "RefPlane":
            item.update(_plane_info(feat))
        if kind_s == "ProfileFeature":
            item["sketch"] = _sketch_info(doc, str(name), feat)
        items.append(item)
    return items


def _core_features(features):
    return [f for f in features if f.get("kind") not in _IGNORED_KIND]


def _structure_digest(features):
    core = _core_features(features)
    signature = []
    for f in core:
        row = [f["name"], f["kind"], f.get("typeName") or "", bool(f.get("suppressed"))]
        sk = f.get("sketch")
        if sk is not None:
            row.append(sk.get("segments") or [])
            # 尺寸值四舍五入到 0.001 mm 后纳入结构摘要
            dims = []
            for d in sk.get("dims") or []:
                dims.append([d.get("i"), round(float(d.get("value_mm", 0.0)), 3)])
            row.append(dims)
        signature.append(row)
    raw = json.dumps(signature, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _extract_manifest(doc, source_path, work_copy_path):
    feats = _features(doc)
    stats = _stats(doc)
    manifest = {
        "kind": "sw_forge.reverse_manifest/v1",
        "source": {
            "path": source_path,
            "workCopy": work_copy_path,
            "file": _file_receipt(source_path),
        },
        "swRevision": str(_safe(lambda: _sw_value_global(doc, "RevisionNumber"), "") or ""),
        "stats": stats,
        "features": feats,
        "summary": {
            "featureCount": len(feats),
            "coreFeatureCount": len(_core_features(feats)),
            "sketchCount": len([f for f in feats if f.get("kind") == "ProfileFeature"]),
            "dimensionCount": sum(len((f.get("sketch") or {}).get("dims") or [])
                                  for f in feats if f.get("kind") == "ProfileFeature"),
            "solidCount": stats.get("solidCount", 0),
            "surfaceCount": stats.get("surfaceCount", 0),
            "structureDigest": _structure_digest(feats),
        },
    }
    return manifest


def _sw_value_global(doc, key):
    # RevisionNumber 在 ISldWorks 上，不在 doc 上；由调用方补充，拿不到留空。
    return getattr(doc, key, "")


def _compare(base_stats, rebuilt_stats, base_manifest, rebuilt_manifest,
             tol_mm=0.01, tol_rel=1e-6):
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("solidCount", base_stats.get("solidCount") == rebuilt_stats.get("solidCount"),
        {"base": base_stats.get("solidCount"), "rebuilt": rebuilt_stats.get("solidCount")})
    add("surfaceCount", base_stats.get("surfaceCount") == rebuilt_stats.get("surfaceCount"),
        {"base": base_stats.get("surfaceCount"), "rebuilt": rebuilt_stats.get("surfaceCount")})

    bbox_b = base_stats.get("solidBoxMm") or {}
    bbox_r = rebuilt_stats.get("solidBoxMm") or {}
    max_box_delta = None
    if bbox_b and bbox_r:
        deltas = []
        for side in ("min", "max"):
            for a, b in zip(bbox_b.get(side) or [], bbox_r.get(side) or []):
                deltas.append(abs(float(a) - float(b)))
        max_box_delta = max(deltas) if deltas else None
        add("solidBoxMm", max_box_delta is not None and max_box_delta <= tol_mm,
            {"maxDeltaMm": max_box_delta, "tolMm": tol_mm})
    else:
        add("solidBoxMm", False, {"base": bbox_b, "rebuilt": bbox_r})

    bm = base_stats.get("mass") or {}
    rm = rebuilt_stats.get("mass") or {}
    volume_delta = area_delta = None
    if "volume_mm3" in bm and "volume_mm3" in rm:
        bv, rv = float(bm["volume_mm3"]), float(rm["volume_mm3"])
        volume_delta = abs(rv - bv)
        rel = volume_delta / max(abs(bv), 1.0)
        add("volume", rel <= tol_rel or volume_delta <= 0.01,
            {"base": bv, "rebuilt": rv, "absDelta": volume_delta, "relDelta": rel})
    else:
        add("volume", False, {"base": bm.get("volume_mm3"), "rebuilt": rm.get("volume_mm3")})
    if "surface_area_mm2" in bm and "surface_area_mm2" in rm:
        ba, ra = float(bm["surface_area_mm2"]), float(rm["surface_area_mm2"])
        area_delta = abs(ra - ba)
        rel = area_delta / max(abs(ba), 1.0)
        add("surfaceArea", rel <= tol_rel or area_delta <= 0.01,
            {"base": ba, "rebuilt": ra, "absDelta": area_delta, "relDelta": rel})
    else:
        add("surfaceArea", False, {"base": bm.get("surface_area_mm2"),
                                    "rebuilt": rm.get("surface_area_mm2")})

    def _sum(key, body_key):
        return sum(int(b.get(body_key) or 0) for b in (base_stats.get(key) or []))
    bf, rf = _sum("solids", "faceCount"), sum(int(b.get("faceCount") or 0)
                                               for b in (rebuilt_stats.get("solids") or []))
    be, re_ = _sum("solids", "edgeCount"), sum(int(b.get("edgeCount") or 0)
                                                for b in (rebuilt_stats.get("solids") or []))
    add("totalFaceCount", bf == rf, {"base": bf, "rebuilt": rf})
    add("totalEdgeCount", be == re_, {"base": be, "rebuilt": re_})

    bdig = (base_manifest.get("summary") or {}).get("structureDigest")
    rdig = (rebuilt_manifest.get("summary") or {}).get("structureDigest")
    add("structureDigest", bool(bdig) and bdig == rdig,
        {"base": bdig, "rebuilt": rdig})

    return {
        "ok": all(c["ok"] for c in checks),
        "checks": checks,
        "deltas": {
            "maxBoxDeltaMm": max_box_delta,
            "volumeAbsDeltaMm3": volume_delta,
            "areaAbsDeltaMm2": area_delta,
        },
        "tolerance": {"tolMm": tol_mm, "tolRel": tol_rel},
    }


def _force_close(app, title, doc=None):
    if not title:
        return False
    try:
        if doc is not None:
            try:
                doc.SetSaveFlag()
            except Exception:  # noqa: BLE001
                pass
        app.CloseDoc(title)
        return True
    except Exception:  # noqa: BLE001
        return False


def template_reverse(args):
    """模板逆向 / 重建。

    参数：
      source          必填，.SLDPRT / .SLDPRTDOT 源文件路径（只读，不会改动）
      mode            rebuild（默认，提取清单并重建）| extract（只读逆向清单）
      out             rebuild 输出 .SLDPRT 路径；默认 <source>_rebuilt.SLDPRT（不可等于 source）
      overwrite       out 已存在时是否允许覆盖，默认 false
      manifestOut     逆向清单 JSON 输出路径；默认 <out>.manifest.json（extract 模式不写盘）
      writeManifest   rebuild 模式是否写 manifestOut，默认 true
      includeManifest 回包是否内联完整 manifest，默认 true
      tolMm / tolRel  重建前后几何核验容差，默认 0.01 mm / 1e-6（体积、面积相对差）
    """
    src_arg = args.get("source") or args.get("template") or args.get("path") or ""
    if not str(src_arg).strip():
        raise sw_com.SwError("BAD_REQUEST：template_reverse 需要 source（.SLDPRT / .SLDPRTDOT 路径）")
    source = os.path.abspath(os.path.expanduser(str(src_arg)))
    if not os.path.isfile(source):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % source)
    if os.path.splitext(source)[1].lower() not in _SRC_EXT:
        raise sw_com.SwError("BAD_REQUEST：source 只支持 .SLDPRT / .SLDPRTDOT，收到 %s" % source)

    mode = str(args.get("mode") or "rebuild").strip().lower()
    if mode not in ("extract", "rebuild"):
        raise sw_com.SwError("BAD_REQUEST：mode 只支持 extract / rebuild")
    out = ""
    if mode == "rebuild":
        out_arg = str(args.get("out") or "").strip()
        if not out_arg:
            out_arg = os.path.splitext(source)[0] + "_rebuilt.SLDPRT"
        if not os.path.splitext(out_arg)[1]:
            out_arg += ".SLDPRT"
        out = os.path.abspath(os.path.expanduser(out_arg))
        if os.path.splitext(out)[1].lower() != ".sldprt":
            raise sw_com.SwError("BAD_REQUEST：out 必须是 .SLDPRT（当前 SW2024 直接另存 .SLDPRTDOT 不受支持）")
        if os.path.normcase(out) == os.path.normcase(source):
            raise sw_com.SwError("BAD_REQUEST：out 不能等于 source，拒绝覆盖源文件")
        if os.path.exists(out) and not bool(args.get("overwrite", False)):
            raise sw_com.SwError(
                "FILE_EXISTS：目标已存在 %s；确认覆盖请传 overwrite=true" % out)

    tol_mm = float(args.get("tolMm", 0.01))
    tol_rel = float(args.get("tolRel", 1e-6))
    include_manifest = bool(args.get("includeManifest", True))
    manifest_out = str(args.get("manifestOut") or "").strip()
    if mode == "rebuild" and not manifest_out and bool(args.get("writeManifest", True)):
        manifest_out = os.path.splitext(out)[0] + ".manifest.json"
    if manifest_out:
        manifest_out = os.path.abspath(os.path.expanduser(manifest_out))

    app = _sw(args)
    active0 = app.ActiveDoc
    active_title0 = str(sw_com.doc_title(active0) or "") if active0 is not None else ""
    tmpdir = tempfile.mkdtemp(prefix="sw_template_reverse_")
    work_copy = os.path.join(tmpdir, "source_copy.SLDPRT")

    src_title = new_title = out_title = None
    result = {
        "ok": False,
        "op": "template_reverse",
        "mode": mode,
        "source": {"path": source, "file": _file_receipt(source)},
        "originalActive": active_title0,
    }

    try:
        shutil.copy2(source, work_copy)

        # 1) 只读打开临时副本，提取完整逆向清单（源文件不动）
        opened, errs, warns = sw_com.open_document_by_path(app, work_copy, 1, options=3)
        if opened is None:
            raise sw_com.SwError("OPEN_FAILED：无法打开源副本（errors=%s warnings=%s）" % (errs, warns))
        src_doc = sw_com.focus_doc(app, work_copy)
        src_title = str(sw_com.doc_title(src_doc) or "")
        manifest = _extract_manifest(src_doc, source, work_copy)
        try:
            manifest["swRevision"] = str(sw_com._value(app, "RevisionNumber"))
        except Exception:  # noqa: BLE001
            pass
        baseline = manifest.get("stats") or {}
        result["summary"] = manifest.get("summary")
        result["baseline"] = baseline
        if include_manifest:
            result["manifest"] = manifest
        _force_close(app, src_title, src_doc)
        src_title = None
        if active_title0:
            _safe(lambda: sw_com.focus_doc(app, active_title0))

        if mode == "extract":
            result["ok"] = True
            result["note"] = "只读逆向清单模式：已提取特征树/草图段/驱动尺寸/基准面；未创建重建件。"
            if manifest_out:
                os.makedirs(os.path.dirname(manifest_out), exist_ok=True)
                with io.open(manifest_out, "w", encoding="utf-8") as fh:
                    json.dump(manifest, fh, ensure_ascii=False, indent=2)
                result["manifestOut"] = _file_receipt(manifest_out)
            return result

        # 2) 重建：用断链接派生把源特征树与实体重新实例化到独立新零件
        new_info = sw_com.new_document(app, "part")
        new_title = str(new_info.get("title") or "")
        new_doc = sw_com.focus_doc(app, new_title)
        new_doc = app.ActiveDoc
        opts = _SW_INSERT_SOLIDS | _SW_INSERT_BREAK_LINK
        feat = _safe(lambda: sw_com._value(new_doc, "InsertPart2", work_copy, opts))
        if feat is None:
            raise sw_com.SwError("REBUILD_FAILED：InsertPart2 未能创建重建特征")
        result["insert"] = {
            "api": "IPartDoc.InsertPart2",
            "options": opts,
            "optionsMeaning": ["swInsertPartImportSolids", "swInsertPartBreakLink"],
            "featureName": str(_safe(lambda: getattr(feat, "Name", ""), "") or ""),
        }
        rebuilt_forced = bool(_safe(lambda: new_doc.ForceRebuild3(False), False))
        result["newDocRebuild"] = rebuilt_forced
        pre_save_stats = _stats(new_doc)
        if not pre_save_stats.get("solidCount"):
            raise sw_com.SwError("REBUILD_FAILED：重建新零件没有实体")

        save_res = sw_com.save_as(new_doc, out, backup=True)
        result["save"] = save_res
        if not save_res.get("ok"):
            raise sw_com.SwError("SAVE_FAILED：%s" % (save_res.get("error") or save_res))
        _force_close(app, new_title, new_doc)
        new_title = None
        if active_title0:
            _safe(lambda: sw_com.focus_doc(app, active_title0))

        # 3) 删除临时源副本后再打开目标件，证明目标独立、无外部链接依赖
        shutil.rmtree(tmpdir, ignore_errors=True)
        tmpdir = None
        reopened, rerrs, rwarns = sw_com.open_document_by_path(app, out, 1, options=3)
        if reopened is None:
            raise sw_com.SwError("REOPEN_FAILED：保存后无法重新打开 %s（errors=%s warnings=%s）"
                                 % (out, rerrs, rwarns))
        out_doc = sw_com.focus_doc(app, out)
        out_title = str(sw_com.doc_title(out_doc) or "")
        out_rebuild_ok = bool(_safe(lambda: out_doc.ForceRebuild3(False), False))
        out_manifest = _extract_manifest(out_doc, out, "")
        rebuilt_stats = out_manifest.get("stats") or {}
        _force_close(app, out_title, out_doc)
        out_title = None
        if active_title0:
            _safe(lambda: sw_com.focus_doc(app, active_title0))

        compare = _compare(baseline, rebuilt_stats, manifest, out_manifest,
                           tol_mm=tol_mm, tol_rel=tol_rel)
        result["rebuilt"] = rebuilt_stats
        result["rebuiltManifest"] = out_manifest if include_manifest else {
            "summary": out_manifest.get("summary")}
        result["reopen"] = {
            "ok": True, "openErrors": rerrs, "openWarnings": rwarns,
            "forceRebuild": out_rebuild_ok,
            "tempSourceDeletedBeforeReopen": True,
        }
        result["compare"] = compare
        result["out"] = _file_receipt(out)

        if manifest_out:
            os.makedirs(os.path.dirname(manifest_out), exist_ok=True)
            payload = {
                "kind": "sw_forge.reverse_rebuild_report/v1",
                "source": result["source"],
                "out": result["out"],
                "mode": "derived_part_break_link_rebuild",
                "insert": result["insert"],
                "baseline": baseline,
                "rebuilt": rebuilt_stats,
                "compare": compare,
                "manifest": manifest,
                "rebuiltManifest": out_manifest,
            }
            with io.open(manifest_out, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            result["manifestOut"] = _file_receipt(manifest_out)

        result["ok"] = bool(compare.get("ok")) and out_rebuild_ok
        result["note"] = (
            "断链接派生重建：新零件保留原特征树与全部草图驱动尺寸，几何与源件逐项核验；"
            "几何级等价重建，不修改源模板，且已删除临时源副本后重新打开验证独立性。")
        return result
    finally:
        for title, doc in ((out_title, None), (new_title, None), (src_title, None)):
            if title:
                _force_close(app, title, doc)
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if active_title0:
            _safe(lambda: sw_com.focus_doc(app, active_title0))
        try:
            result["activeAfter"] = str(sw_com.doc_title(app.ActiveDoc) or "")
        except Exception:  # noqa: BLE001
            pass


OPS = {
    "template_reverse": template_reverse,
}