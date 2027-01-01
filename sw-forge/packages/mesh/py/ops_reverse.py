# -*- coding: utf-8 -*-
"""
网格逆向分析工具（纯离线，不依赖 SolidWorks COM）：
  - mesh_components：STL / 3MF（含 Bambu production 扩展多文件）拆件与统计；单 STL 多连通壳体自动拆件
  - mesh_slice：轴对齐 X/Y/Z 平面批量切片 → 闭合轮廓环、面积、包围盒（与 measure section 共用 mesh_geom.section_mesh 内核）
  - mesh_tooth_profile：单截面周期性齿形识别（齿数、齿顶/齿根直径、估算模数与分度圆，支持内外齿）
  - mesh_views：三视图轮廓出图（人工/视觉核对用）
  - mesh_shape_compare：两件网格三视图轮廓 IoU + 高度场对比，输出差异图

这些工具把逆向建模时反复临时写的脚本沉淀为通用 op；不写死零件、尺寸、
槽数、文件顺序或固定阈值。
"""

import hashlib
import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.append(_HERE)

import numpy as np

import sw_com
from sw_forge_runtime import _abs_path, _need, log, _sw
import ref_analysis as ra
import mesh_geom as mg
import mesh_io_extra as mio
import blender_mesh_io as bmio
import mesh_repair as mrp


def _raise(exc):
    msg = str(exc)
    if "不存在" in msg or "打不开" in msg:
        raise sw_com.SwError("FILE_NOT_FOUND：%s" % msg)
    raise sw_com.SwError("BAD_REQUEST：%s" % msg)


def _component_or_combine(loaded, selector, allow_combine=True):
    comps = ra.select_components(loaded, selector)
    if len(comps) == 1:
        return comps[0]["triangles"], comps
    if selector is None:
        # 多组件且未指定：默认只接受显式选择，避免拿错零件
        names = "; ".join("%d:%s" % (c["index"], c["name"]) for c in loaded["components"])
        raise sw_com.SwError("BAD_REQUEST：文件含 %d 个组件，请用 component 指定（可选：%s）" %
                             (len(loaded["components"]), names))
    raise sw_com.SwError("BAD_REQUEST：component 选择器应命中 1 个组件，实际 %d 个" % len(comps))


def mesh_components(args):
    path = _abs_path(_need(args, "path"))
    try:
        loaded = ra.load_mesh_components(path)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    selector = args.get("component")
    comps = loaded["components"]
    out = {
        "ok": True,
        "path": loaded["path"],
        "format": loaded["format"],
        "unit": loaded["unit"],
        "componentCount": len(comps),
        "components": [],
    }
    for c in comps:
        st = ra.mesh_stats(c["triangles"])
        st.update({
            "index": c["index"],
            "name": c["name"],
            "objectId": c.get("object_id"),
        })
        out["components"].append(st)
    if selector not in (None, "", "all"):
        try:
            picked = ra.select_components(loaded, selector)
        except Exception as exc:  # noqa: BLE001
            _raise(exc)
        out["selected"] = [{"index": c["index"], "name": c["name"]} for c in picked]
    if len(comps) > 1:
        all_tris = [c["triangles"] for c in comps]
        import numpy as np
        try:
            out["total"] = ra.mesh_stats(np.concatenate(all_tris, axis=0))
        except Exception as exc:  # noqa: BLE001
            log("mesh_components total stats skipped: %s" % exc)
    return out


def _draw_contour_sheet(slices, out_png, title=""):
    """把多个切片轮廓环画到一张图上（只画线框，标注面积/值）。"""
    from PIL import Image, ImageDraw
    try:
        font = None
        from PIL import ImageFont
        for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
            if os.path.isfile(p):
                font = ImageFont.truetype(p, 16)
                break
        if font is None:
            font = ImageFont.load_default()
    except Exception:  # noqa: BLE001
        font = None
    n = max(1, len(slices))
    cols = min(n, 3)
    rows = int(math.ceil(n / cols))
    cell = 360
    head = 50
    sheet = Image.new("RGB", (cols * cell, rows * (cell + head) + 36), "white")
    dr = ImageDraw.Draw(sheet)
    dr.text((8, 8), title or "Mesh slices", fill=(30, 30, 30), font=font)
    for i, sl in enumerate(slices):
        r, c = divmod(i, cols)
        ox = c * cell
        oy = 36 + r * (cell + head)
        # 标签分两行，避免相邻格长文本互相覆盖（value/area/loops 单行在 360px 格宽里会溢出）
        dr.text((ox + 6, oy + 2), "axis=%s value=%.2f mm" % (sl["axis"], sl["valueMm"]),
                fill=(30, 30, 30), font=font)
        dr.text((ox + 6, oy + 24), "area=%.2f mm2  loops=%d" % (sl["areaMm2"], len(sl.get("loops") or [])),
                fill=(30, 30, 30), font=font)
        loops = sl.get("loops") or []
        if not loops:
            dr.rectangle([ox + 8, oy + head, ox + cell - 8, oy + head + cell - 6], outline=(220, 220, 220))
            continue
        pts_all = [p for lp in loops for p in lp["points"]]
        nps = __import__("numpy").asarray(pts_all, dtype=float)
        mn = nps.min(axis=0)
        mx = nps.max(axis=0)
        span = max(mx[0] - mn[0], mx[1] - mn[1], 1e-6)
        pad = 18
        sc = (cell - 2 * pad) / span
        cx = ox + cell / 2.0
        cy = oy + head + cell / 2.0
        midx = (mn[0] + mx[0]) / 2.0
        midy = (mn[1] + mx[1]) / 2.0

        def mp(p):
            return (cx + (p[0] - midx) * sc, cy - (p[1] - midy) * sc)

        def _point_in_loop(pt, poly):
            x, y = float(pt[0]), float(pt[1])
            xs = poly[:, 0]
            ys = poly[:, 1]
            x2 = np.roll(xs, -1)
            y2 = np.roll(ys, -1)
            cross = (ys > y) != (y2 > y)
            if not np.any(cross):
                return False
            denom = y2 - ys
            with np.errstate(divide="ignore", invalid="ignore"):
                x_hit = (x2 - xs) * (y - ys) / denom + xs
            return bool(np.sum(cross & (x < x_hit)) % 2 == 1)

        # 按包含深度奇偶着色：偶数层为实体浅色，奇数层为孔白底；
        # 不能用“按面积排序后交替填色”，否则 3 个独立销/凸台会被误画成孔。
        loop_pts = []
        for lp in loops:
            pts = np.asarray(lp["points"], dtype=float)
            bbox = (pts[:, 0].min(), pts[:, 0].max(), pts[:, 1].min(), pts[:, 1].max())
            loop_pts.append((lp, pts, bbox))
        ordered = []
        for lp, pts, box in loop_pts:
            probe = pts[0]
            depth = 0
            for olp, opts, obox in loop_pts:
                if olp is lp or olp.get("areaMm2", 0) <= lp.get("areaMm2", 0):
                    continue
                if probe[0] < obox[0] or probe[0] > obox[1] or probe[1] < obox[2] or probe[1] > obox[3]:
                    continue
                if _point_in_loop(probe, opts):
                    depth += 1
            ordered.append((depth, lp))
        for depth, lp in sorted(ordered, key=lambda item: -item[1].get("areaMm2", 0)):
            poly = [mp(p) for p in lp["points"]]
            if len(poly) >= 3:
                fill = (225, 235, 245) if depth % 2 == 0 else (255, 255, 255)
                dr.polygon(poly, fill=fill, outline=(30, 70, 130))

    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    sheet.save(out_png)
    return out_png


def mesh_slice(args):
    path = _abs_path(_need(args, "path"))
    try:
        loaded = ra.load_mesh_components(path)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    tris, picked = _component_or_combine(loaded, args.get("component"))
    axis = str(args.get("axis") or "z").strip().lower()
    values = args.get("values")
    if values is None and args.get("value") is not None:
        values = [args.get("value")]
    if not values:
        raise sw_com.SwError("BAD_REQUEST：mesh_slice 需要 values 数组（如 [1, 2, 4]）或 value")
    merge_tol = args.get("mergeTolMm")
    try:
        slices = []
        for v in values:
            slices.append(ra.slice_triangles(tris, axis, float(v), merge_tol=merge_tol))
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    out = {
        "ok": True,
        "path": os.path.abspath(path),
        "component": {"index": picked[0]["index"], "name": picked[0]["name"]},
        "axis": axis,
        "slices": slices,
        "artifacts": [],
    }
    out_png = args.get("outPng")
    if out_png:
        out_png = _abs_path(out_png)
        _draw_contour_sheet(slices, out_png, title="%s slices (%s)" %
                            (os.path.basename(path), picked[0]["name"]))
        out["artifacts"].append(out_png)
    return out


def mesh_views(args):
    path = _abs_path(_need(args, "path"))
    try:
        loaded = ra.load_mesh_components(path)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    selector = args.get("component")
    if selector in (None, "", "all") and len(loaded["components"]) == 1:
        comp = loaded["components"][0]
        tris = comp["triangles"]
        cname = comp["name"]
    else:
        comps = ra.select_components(loaded, selector)
        import numpy as np
        tris = np.concatenate([c["triangles"] for c in comps], axis=0)
        cname = "+".join(c["name"] for c in comps) if len(comps) > 1 else comps[0]["name"]
    views = args.get("views") or ["top", "front", "right"]
    step = args.get("stepMm")
    out_dir = args.get("outDir")
    if out_dir:
        out_dir = _abs_path(out_dir)
        os.makedirs(out_dir, exist_ok=True)
    prefix = args.get("prefix") or os.path.splitext(os.path.basename(path))[0]
    try:
        res = ra.render_views(tris, views=views, step_mm=step, out_dir=out_dir, prefix=prefix)
        st = ra.mesh_stats(tris)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    return {
        "ok": True,
        "path": os.path.abspath(path),
        "component": cname,
        "views": res["views"],
        "stats": st,
        "artifacts": res["artifacts"],
    }


def _as_target_components(path, selector):
    try:
        loaded = ra.load_mesh_components(path)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    if selector in (None, "", "all") and len(loaded["components"]) == 1:
        c = loaded["components"][0]
        return loaded, c["triangles"], [c["index"]], "single"
    if selector in (None, "", "all") and len(loaded["components"]) > 1:
        names = "; ".join("%d:%s" % (c["index"], c["name"]) for c in loaded["components"])
        raise sw_com.SwError("BAD_REQUEST：目标文件含 %d 个组件，请用 targetComponent 指定（可选：%s）" %
                             (len(loaded["components"]), names))
    try:
        comps = ra.select_components(loaded, selector)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    return loaded, comps[0]["triangles"], [comps[0]["index"]], "single"


def mesh_shape_compare(args):
    target_path = _abs_path(_need(args, "targetPath"))
    ref_path = _abs_path(_need(args, "referencePath"))
    t_loaded, tgt_tris, _, _ = _as_target_components(target_path, args.get("targetComponent"))
    try:
        r_loaded = ra.load_mesh_components(ref_path)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    views = args.get("views") or ["top", "front", "right"]
    checks = args.get("checks") or ["silhouette", "height", "bbox"]
    out_png = args.get("outPng")
    if out_png:
        out_png = _abs_path(out_png)
    try:
        res = ra.compare_target_to_components(
            tgt_tris, r_loaded, selector=args.get("referenceComponent"),
            views=views, checks=checks, step_mm=args.get("stepMm"),
            align=args.get("align") or "bbox_center",
            height_view=args.get("heightView") or "top",
            height_tol_mm=float(args.get("heightTolMm") if args.get("heightTolMm") is not None else 0.3),
            out_png=out_png, max_components=int(args.get("maxComponents") or 16))
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    return {
        "ok": True,
        "targetPath": os.path.abspath(target_path),
        "referencePath": os.path.abspath(ref_path),
        "referenceComponentCount": len(r_loaded["components"]),
        "result": res,
    }


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _all_triangles(components):
    parts = [np.asarray(c["triangles"], dtype=np.float64).reshape(-1, 3, 3) for c in components]
    parts = [p for p in parts if len(p)]
    if not parts:
        return np.zeros((0, 3, 3), dtype=np.float64)
    return np.concatenate(parts, axis=0)


def _bbox_summary(tris):
    if not len(tris):
        return None, None
    pts = tris.reshape(-1, 3)
    mn = [float(v) for v in pts.min(axis=0)]
    mx = [float(v) for v in pts.max(axis=0)]
    return mn, mx


def mesh_convert(args):
    """离线多格式网格转换：任意已支持网格 -> STL / 3MF（mm），写后回读校验。

    输入可读：STL / 3MF / OBJ / PLY / OFF / GLB / glTF。输出仅 .stl（合并网格）
    或 .3mf（保留对象名/多组件），均写为 mm。CAD 实体（STEP/IGES/SLDPRT 等）
    和 Blender 重格式不走这里，按报错提示分别走 SolidWorks / Blender 适配器。
    """
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    ext = os.path.splitext(dst)[1].lower()
    if ext not in mio.WRITE_FORMATS:
        raise sw_com.SwError("BAD_REQUEST：mesh_convert 只支持写出 .stl / .3mf，收到 %s" % ext)
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    unit_scale = args.get("unitScale")
    if unit_scale is not None:
        try:
            unit_scale = float(unit_scale)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：unitScale 必须是正数")
        if unit_scale <= 0:
            raise sw_com.SwError("BAD_REQUEST：unitScale 必须大于 0")
    glb_unit = str(args.get("glbUnit") or "m").strip().lower()
    src_ext = os.path.splitext(src)[1].lower()
    try:
        if src_ext in mio.EXTRA_MESH_EXTENSIONS:
            loaded = mio.load_any_components(src, unit_scale=unit_scale, glb_unit=glb_unit)
        else:
            loaded = ra.load_mesh_components(src)
            if unit_scale is not None and unit_scale != 1.0:
                for c in loaded["components"]:
                    c["triangles"] = np.asarray(c["triangles"], dtype=np.float64) * unit_scale
    except Exception as exc:  # noqa: BLE001
        _raise(exc)

    comps = loaded["components"]
    all_tris = _all_triangles(comps)
    if not len(all_tris):
        raise sw_com.SwError("BAD_REQUEST：源文件没有可转换的三角面")
    expected_tris = int(len(all_tris))
    exp_min, exp_max = _bbox_summary(all_tris)

    try:
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        if ext == ".stl":
            written = mio.write_stl(comps, dst)
        else:
            written = mio.write_3mf(comps, dst)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)

    # 写后回读校验（同行 export check 思路）：文件存在、面数一致、包围盒一致
    try:
        rb = ra.load_mesh_components(dst)
        rb_tris = _all_triangles(rb["components"])
        rb_min, rb_max = _bbox_summary(rb_tris)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    bbox_ok = (
        exp_min is not None and rb_min is not None
        and all(abs(exp_min[i] - rb_min[i]) <= 1e-3 for i in range(3))
        and all(abs(exp_max[i] - rb_max[i]) <= 1e-3 for i in range(3))
    )
    readback_ok = int(len(rb_tris)) == expected_tris and bbox_ok
    readback = {
        "ok": readback_ok,
        "format": rb.get("format"),
        "components": len(rb["components"]),
        "triangles": int(len(rb_tris)),
        "bboxMinMm": rb_min,
        "bboxMaxMm": rb_max,
        "sizeMm": [round(rb_max[i] - rb_min[i], 6) for i in range(3)] if rb_min else None,
    }
    if not readback_ok:
        raise sw_com.SwError(
            "EXPORT_VERIFY_FAILED：写出后回读不一致（期望 %d 面 / bbox %s~%s，回读 %d 面 / %s~%s）" %
            (expected_tris, exp_min, exp_max, len(rb_tris), rb_min, rb_max))

    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": loaded.get("format"),
        "outFormat": ext.lstrip("."),
        "unit": loaded.get("unit"),
        "unitScale": loaded.get("unit_scale", unit_scale if unit_scale is not None else 1.0),
        "components": [
            {"index": c.get("index", i), "name": c.get("name"), "triangles": int(len(c["triangles"]))}
            for i, c in enumerate(comps)
        ],
        "triangleTotal": expected_tris,
        "bboxMinMm": [round(v, 6) for v in exp_min],
        "bboxMaxMm": [round(v, 6) for v in exp_max],
        "sizeMm": [round(exp_max[i] - exp_min[i], 6) for i in range(3)],
        "warnings": list(loaded.get("warnings") or []),
        "receipt": {
            "path": os.path.abspath(dst),
            "bytes": os.path.getsize(dst),
            "sha256": _sha256_file(dst),
        },
        "readback": readback,
    }
    # 2027-01-01 已进行优化 fp=0d89ca2d


def blender_convert(args):
    """可选 Blender 适配器：经本机 Blender 后台导入/导出 FBX / BLEND / glTF / OBJ / STL / PLY。

    用于 `.blend/.fbx/.dae/.usd` 等重格式与本项目通用网格互转；输出若为
    STL / OBJ / PLY / GLB / glTF，会顺带做一次离线回读校验并给回执。
    未安装 Blender 时明确报 BLENDER_NOT_FOUND，不影响离线工具。
    """
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    s_ext = os.path.splitext(src)[1].lower()
    o_ext = os.path.splitext(dst)[1].lower()
    if s_ext not in bmio.BLENDER_IMPORT_FORMATS:
        raise sw_com.SwError(
            "BAD_REQUEST：blender_convert 不支持导入 %s（支持：%s）" %
            (s_ext, ", ".join(sorted(bmio.BLENDER_IMPORT_FORMATS))))
    if o_ext not in bmio.BLENDER_EXPORT_FORMATS:
        raise sw_com.SwError(
            "BAD_REQUEST：blender_convert 不支持导出 %s（支持：%s）" %
            (o_ext, ", ".join(sorted(bmio.BLENDER_EXPORT_FORMATS))))
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    timeout = args.get("timeoutSec", 300)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：timeoutSec 必须是正数")
    if timeout <= 0:
        raise sw_com.SwError("BAD_REQUEST：timeoutSec 必须大于 0")
    unit_scale = args.get("unitScale", 1.0)
    try:
        unit_scale = float(unit_scale)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：unitScale 必须是正数")
    if unit_scale <= 0:
        raise sw_com.SwError("BAD_REQUEST：unitScale 必须大于 0")
    try:
        rep = bmio.convert_with_blender(src, dst, timeout_s=timeout, unit_scale=unit_scale)
    except bmio.BlenderNotFoundError as exc:
        raise sw_com.SwError("BLENDER_NOT_FOUND：%s" % exc)
    except bmio.BlenderAdapterError as exc:
        raise sw_com.SwError("BLENDER_FAILED：%s" % exc)

    readback = None
    note = None
    if o_ext in bmio.OFFLINE_READBACK_FORMATS:
        try:
            rb_loaded = ra.load_mesh_components(dst)
            rb_comps = rb_loaded.get("components") or []
            rb_tris = _all_triangles(rb_comps)
            rb_min, rb_max = _bbox_summary(rb_tris)
            readback = {
                "ok": len(rb_tris) > 0,
                "format": rb_loaded.get("format"),
                "components": len(rb_comps),
                "triangles": int(len(rb_tris)),
                "bboxMinMm": rb_min,
                "bboxMaxMm": rb_max,
                "sizeMm": [round(rb_max[i] - rb_min[i], 6) for i in range(3)] if rb_min else None,
            }
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("EXPORT_VERIFY_FAILED：Blender 已导出但离线回读失败：%s" % exc)
        if not readback["ok"]:
            raise sw_com.SwError("EXPORT_VERIFY_FAILED：Blender 导出文件回读没有三角面")
    else:
        note = ("%s 不是离线网格格式，未做离线回读；需要比对时请再用 blender_convert "
                "转到 .glb/.obj/.stl/.ply 或走 reference_check 的 Blender 路由" % o_ext)

    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": s_ext.lstrip("."),
        "outFormat": o_ext.lstrip("."),
        "blenderVersion": rep.get("blenderVersion"),
        "blenderExe": rep.get("blenderExe"),
        "unitScale": rep.get("unitScale", unit_scale),
        "objectCount": rep.get("objectCount"),
        "objectNames": rep.get("objectNames") or [],
        "vertices": rep.get("vertices"),
        "polygons": rep.get("polygons"),
        "receipt": {
            "path": os.path.abspath(dst),
            "bytes": os.path.getsize(dst),
            "sha256": _sha256_file(dst),
        },
        "readback": readback,
        "note": note,
    }
    # 2027-01-01 已进行优化 fp=2fdcc863


_CAD_IMPORT_EXTENSIONS = {".step", ".stp", ".igs", ".iges"}


def cad_to_mesh(args):
    """经 SolidWorks 导入外来 CAD 文件（STEP/IGES）并导出为 STL（mm），只做中转不改源文件。

    OpenDoc6 对 STEP/STP/IGS/IGES 不可用（返回 2097152）；走
    `GetImportFileData + LoadFile4` 导入为临时零件，导出 STL 后立即关闭。
    写后回读 STL 面数/包围盒并返回回执；IGES 走同一路径，当前 STEP 已实机验证。
    """
    sw = _sw(args)
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    s_ext = os.path.splitext(src)[1].lower()
    o_ext = os.path.splitext(dst)[1].lower()
    if s_ext not in _CAD_IMPORT_EXTENSIONS:
        raise sw_com.SwError(
            "BAD_REQUEST：cad_to_mesh 目前只支持外来 CAD 导入格式 %s，收到 %s"
            "（.sldprt/.sldasm 原生文档请走 doc_open + doc_export；"
            ".x_t/.x_b/.sat 可先另存 STEP 或用原生 SW 打开）" %
            ("/".join(sorted(_CAD_IMPORT_EXTENSIONS)), s_ext))
    if o_ext != ".stl":
        raise sw_com.SwError("BAD_REQUEST：cad_to_mesh 目前只输出 .stl（需要 3MF 请再走 mesh_convert），收到 %s" % o_ext)
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)

    doc = None
    err_val = None
    snapshot = {}
    try:
        doc, err_val = sw_com.import_foreign_document(sw, src)
        try:
            snap = sw_com.geometry_snapshot(doc) or {}
            for key in ("volume_mm3", "surface_area_mm2", "bbox"):
                if key in snap:
                    snapshot[key] = snap[key]
        except Exception as exc:  # noqa: BLE001
            log("cad_to_mesh snapshot skipped: %s" % exc)
        res = sw_com.save_as(doc, dst)
        if not res.get("ok"):
            raise sw_com.SwError(
                "EXPORT_FAILED：STEP/IGES 导入成功但导出 STL 失败（错误 %s / 警告 %s）"
                % (res.get("errors"), res.get("warnings")))
    finally:
        if doc is not None:
            try:
                sw_com.close_document(sw, doc, discard=True)
            except Exception as exc:  # noqa: BLE001
                log("cad_to_mesh close skipped: %s" % exc)

    try:
        rb = ra.load_mesh_components(dst)
        rb_tris = _all_triangles(rb.get("components") or [])
        rb_stats = ra.mesh_stats(rb_tris)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EXPORT_VERIFY_FAILED：CAD 已导入并导出，但 STL 离线回读失败：%s" % exc)
    if not len(rb_tris):
        raise sw_com.SwError("EXPORT_VERIFY_FAILED：导出的 STL 没有三角面：%s" % dst)

    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": s_ext.lstrip("."),
        "outFormat": "stl",
        "unit": "mm",
        "importErrors": err_val,
        "snapshot": snapshot,
        "triangleTotal": int(len(rb_tris)),
        "bboxMinMm": rb_stats["bboxMin"],
        "bboxMaxMm": rb_stats["bboxMax"],
        "sizeMm": rb_stats["bboxSize"],
        "receipt": {
            "path": os.path.abspath(dst),
            "bytes": os.path.getsize(dst),
            "sha256": _sha256_file(dst),
        },
        "readback": {
            "ok": True,
            "format": rb.get("format"),
            "components": len(rb.get("components") or []),
            "triangles": int(len(rb_tris)),
            "bboxMinMm": rb_stats["bboxMin"],
            "bboxMaxMm": rb_stats["bboxMax"],
            "sizeMm": rb_stats["bboxSize"],
        },
    }
    # 2027-01-01 已进行优化 fp=829d846a


def mesh_repair(args):
    """离线网格修复：去重 / 法线统一朝外 / 补洞 / 减面，写后回读校验并报告修复前后统计。

    支持输入 STL / 3MF / OBJ / PLY / OFF / GLB / glTF，输出 .stl 或 .3mf（mm）。
    不依赖 SolidWorks；修复前后统一走 mesh_geom.part_stats 口径（facets/points/
    watertight/boundaryEdges/nonManifoldEdges/shells/volume/area/bbox）。
    """
    src = _abs_path(_need(args, "path"))
    dst = _abs_path(_need(args, "out"))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    out_ext = os.path.splitext(dst)[1].lower()
    if out_ext not in mio.WRITE_FORMATS:
        raise sw_com.SwError("BAD_REQUEST：mesh_repair 只支持写出 .stl / .3mf，收到 %s" % out_ext)
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)

    def _bool_opt(primary, *aliases, default=True):
        for key in (primary,) + aliases:
            if key in args and args.get(key) is not None:
                val = args.get(key)
                if isinstance(val, str):
                    return val.strip().lower() not in ("false", "0", "no", "off")
                return bool(val)
        return default

    dedupe = _bool_opt("dedupe", default=True)
    fix_normals = _bool_opt("fixNormals", "fix_normals", default=True)

    weld_raw = args.get("weldTolMm", args.get("weld_tol_mm", mrp.DEFAULT_WELD_TOL_MM))
    try:
        weld_tol = float(weld_raw)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：weldTolMm 必须是正数")
    if not np.isfinite(weld_tol) or weld_tol <= 0:
        raise sw_com.SwError("BAD_REQUEST：weldTolMm 必须是正数")

    fill_raw = args.get("fillHoles", args.get("fill_holes", 0))
    if fill_raw is None:
        fill_raw = 0
    if isinstance(fill_raw, bool):
        raise sw_com.SwError("BAD_REQUEST：fillHoles 是整数（可补洞的最大边界边数，0=跳过），不是布尔值")
    try:
        fill_holes = int(fill_raw)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：fillHoles 必须是整数")
    if fill_holes < 0:
        raise sw_com.SwError("BAD_REQUEST：fillHoles 不能为负")

    target_raw = args.get("targetFacets", args.get("targetSize", args.get("target_facets")))
    target_facets = 0
    if target_raw is not None:
        if isinstance(target_raw, bool):
            raise sw_com.SwError("BAD_REQUEST：targetFacets 必须是整数")
        try:
            target_facets = int(target_raw)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：targetFacets 必须是整数")
        if target_facets < 0:
            raise sw_com.SwError("BAD_REQUEST：targetFacets 不能为负")
        if 0 < target_facets < 4:
            raise sw_com.SwError("BAD_REQUEST：targetFacets 至少为 4（闭合三角网格最小面数）")

    unit_scale = args.get("unitScale")
    if unit_scale is not None:
        try:
            unit_scale = float(unit_scale)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：unitScale 必须是正数")
        if unit_scale <= 0:
            raise sw_com.SwError("BAD_REQUEST：unitScale 必须大于 0")
    glb_unit = str(args.get("glbUnit") or "m").strip().lower()

    src_ext = os.path.splitext(src)[1].lower()
    try:
        if src_ext in mio.EXTRA_MESH_EXTENSIONS:
            loaded = mio.load_any_components(src, unit_scale=unit_scale, glb_unit=glb_unit)
        else:
            loaded = ra.load_mesh_components(src)
            if unit_scale is not None and unit_scale != 1.0:
                for c in loaded["components"]:
                    c["triangles"] = np.asarray(c["triangles"], dtype=np.float64) * unit_scale
    except Exception as exc:  # noqa: BLE001
        _raise(exc)

    comps = loaded.get("components") or []
    if not comps:
        raise sw_com.SwError("BAD_REQUEST：源文件没有可修复的组件")
    all_before = _all_triangles(comps)
    if not len(all_before):
        raise sw_com.SwError("BAD_REQUEST：源文件没有可修复的三角面")

    repaired_components = []
    comp_reports = []
    warnings = []
    agg_changes = {
        "inputFacets": 0,
        "degenerateFacetsRemoved": 0,
        "duplicateFacetsRemoved": 0,
        "normalsFlipped": 0,
        "orientationConflicts": 0,
        "nestedShellsReversed": 0,
        "holesFound": 0,
        "holesFilled": 0,
        "holesSkipped": 0,
        "trianglesAddedByFill": 0,
        "verticesAddedByFill": 0,
        "collapsedEdges": 0,
        "facetsRemovedByDecimate": 0,
        "verticesRemovedByDecimate": 0,
        "duplicateVertexRefsMerged": 0,
        "inputVertexRefs": 0,
        "weldedPoints": 0,
    }
    for i, c in enumerate(comps):
        name = c.get("name") or ("component_%d" % i)
        before = mrp.summarize_mesh(c["triangles"], weld_tol=weld_tol)
        try:
            rep = mrp.repair_triangles(
                c["triangles"], weld_tol_mm=weld_tol, dedupe=dedupe,
                fix_normals=fix_normals, fill_holes=fill_holes,
                target_facets=target_facets)
        except mrp.MeshRepairError as exc:
            raise sw_com.SwError("BAD_REQUEST：%s（组件 %s）" % (exc, name))
        after = mrp.summarize_mesh(rep["triangles"], weld_tol=weld_tol)
        repaired_components.append({
            "index": c.get("index", i),
            "name": name,
            "triangles": rep["triangles"],
        })
        for key in agg_changes:
            if key in rep["changes"]:
                try:
                    agg_changes[key] += int(rep["changes"][key])
                except (TypeError, ValueError):
                    pass
        comp_warnings = list(rep.get("warnings") or [])
        for w in comp_warnings:
            warnings.append("[%s] %s" % (name, w))
        comp_reports.append({
            "index": c.get("index", i),
            "name": name,
            "before": before,
            "after": after,
            "changes": rep["changes"],
            "warnings": comp_warnings,
        })

    all_after = _all_triangles(repaired_components)
    before_total = mrp.summarize_mesh(all_before, weld_tol=weld_tol)
    after_total = mrp.summarize_mesh(all_after, weld_tol=weld_tol)
    agg_changes["componentsRepaired"] = len(comps)
    agg_changes["decimateTargetFacets"] = int(target_facets)
    agg_changes["decimateTargetReached"] = all(
        bool(r["changes"].get("decimateTargetReached", True)) for r in comp_reports)

    try:
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        if out_ext == ".stl":
            written = mio.write_stl(repaired_components, dst)
        else:
            written = mio.write_3mf(repaired_components, dst)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)

    expected_tris = int(len(all_after))
    try:
        rb = ra.load_mesh_components(dst)
        rb_tris = _all_triangles(rb.get("components") or [])
        rb_stats = ra.mesh_stats(rb_tris)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EXPORT_VERIFY_FAILED：修复结果已写出，但离线回读失败：%s" % exc)
    rb_bbox_ok = True
    if after_total.get("bboxMinMm") and after_total.get("bboxMaxMm"):
        rmin = rb_stats.get("bboxMin")
        rmax = rb_stats.get("bboxMax")
        if rmin is None or rmax is None:
            rb_bbox_ok = False
        else:
            for axis in range(3):
                if abs(rmin[axis] - after_total["bboxMinMm"][axis]) > 1e-2:
                    rb_bbox_ok = False
                if abs(rmax[axis] - after_total["bboxMaxMm"][axis]) > 1e-2:
                    rb_bbox_ok = False
    readback_ok = bool(int(len(rb_tris)) == expected_tris and rb_bbox_ok)
    readback = {
        "ok": readback_ok,
        "format": rb.get("format"),
        "components": len(rb.get("components") or []),
        "facets": int(len(rb_tris)),
        "bboxMinMm": rb_stats.get("bboxMin"),
        "bboxMaxMm": rb_stats.get("bboxMax"),
        "sizeMm": rb_stats.get("bboxSize"),
        "watertight": rb_stats.get("watertight"),
    }
    if not readback_ok:
        raise sw_com.SwError(
            "EXPORT_VERIFY_FAILED：修复结果写出后回读不一致（期望 %d 面 / bbox %s~%s，回读 %d 面 / %s~%s）" %
            (expected_tris, after_total.get("bboxMinMm"), after_total.get("bboxMaxMm"),
             len(rb_tris), rb_stats.get("bboxMin"), rb_stats.get("bboxMax")))

    return {
        "ok": True,
        "path": os.path.abspath(src),
        "outPath": os.path.abspath(dst),
        "format": loaded.get("format"),
        "outFormat": out_ext.lstrip("."),
        "unit": loaded.get("unit"),
        "unitScale": loaded.get("unit_scale", unit_scale if unit_scale is not None else 1.0),
        "options": {
            "weldTolMm": weld_tol,
            "dedupe": dedupe,
            "fixNormals": fix_normals,
            "fillHoles": fill_holes,
            "targetFacets": target_facets,
        },
        "before": before_total,
        "after": after_total,
        "changes": agg_changes,
        "components": comp_reports,
        "written": written,
        "receipt": {
            "path": os.path.abspath(dst),
            "bytes": os.path.getsize(dst),
            "sha256": _sha256_file(dst),
        },
        "readback": readback,
        "warnings": warnings,
    }
    # 2027-01-01 已进行优化 fp=775eb444


_CAD_IMPORT_EXTENSIONS = {".step", ".stp", ".igs", ".iges"}


def _import_body_info(doc):
    raw = None
    for getter in (
        lambda: doc.GetBodies2(-1, False),
        lambda: sw_com._value(doc, "GetBodies2", -1, False),
    ):
        try:
            raw = getter()
            break
        except Exception:  # noqa: BLE001
            continue
    items = list(raw) if isinstance(raw, (list, tuple)) else ([raw] if raw is not None else [])
    solid = 0
    surface = 0
    names = []
    for body in items:
        try:
            typ = int(sw_com._value(body, "GetType"))
        except Exception:  # noqa: BLE001
            typ = None
        if typ == 0:
            solid += 1
        elif typ == 1:
            surface += 1
        try:
            names.append(str(sw_com._value(body, "Name") or ""))
        except Exception:  # noqa: BLE001
            names.append("")
    return {"bodyCount": len(items), "solidBodies": solid, "surfaceBodies": surface,
            "bodyNames": names}


def import_step(args):
    """经 SolidWorks 将 STEP/IGES 导入为可编辑零件并另存 .sldprt。

    按已验证的 STEP/IGES 导入 SolidWorks 口径：
    GetImportFileData + LoadFile4（临时关闭 3D Interconnect、多实体作零件数据导入），
    校验导入文档类型/实体数后保存为新 .sldprt（不保留链接，不覆盖已有文件除非
    overwrite=true），保存后回读实体数；默认关闭导入文档，keepOpen=true 可保留继续建模。
    """
    src = _abs_path(_need(args, "path"))
    out_raw = args.get("out") if args.get("out") not in (None, "") else args.get("output")
    if out_raw in (None, ""):
        raise sw_com.SwError("BAD_REQUEST：import_step 需要 out（输出 .sldprt 绝对路径）")
    dst = _abs_path(out_raw)
    src_ext = os.path.splitext(src)[1].lower()
    if src_ext not in _CAD_IMPORT_EXTENSIONS:
        raise sw_com.SwError(
            "BAD_REQUEST：import_step 只支持 %s，收到 %s" %
            ("/".join(sorted(_CAD_IMPORT_EXTENSIONS)), src_ext))
    if not os.path.isfile(src):
        raise sw_com.SwError("FILE_NOT_FOUND：源文件不存在 %s" % src)
    if os.path.splitext(dst)[1].lower() != ".sldprt":
        raise sw_com.SwError("BAD_REQUEST：import_step 的 out 必须是 .sldprt，收到 %s" % os.path.splitext(dst)[1])
    if os.path.exists(dst) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % dst)
    if not os.path.isdir(os.path.dirname(dst) or "."):
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)

    expected_solids = args.get("expectSolids", args.get("expect_solids"))
    if expected_solids is not None:
        if isinstance(expected_solids, bool):
            raise sw_com.SwError("BAD_REQUEST：expectSolids 必须是正整数")
        try:
            expected_solids = int(expected_solids)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：expectSolids 必须是正整数")
        if expected_solids <= 0:
            raise sw_com.SwError("BAD_REQUEST：expectSolids 必须是正整数")

    keep_open = bool(args.get("keepOpen", args.get("keep_open", False)))
    sw = _sw(args)
    doc = None
    result = None
    saved_ok = False
    warnings = []
    try:
        doc, err_val = sw_com.import_foreign_document(sw, src, editable=True)
        if err_val not in (0, None):
            raise sw_com.SwError("CAD_IMPORT_FAILED：LoadFile4 返回错误码 %s：%s" % (err_val, src))
        if sw_com._doc_type(doc) != sw_com.SW_DOC_PART:
            raise sw_com.SwError(
                "CAD_IMPORT_FAILED：导入结果不是零件（docType=%s）：%s" %
                (sw_com._doc_type(doc), src))
        body_info = _import_body_info(doc)
        if body_info["solidBodies"] <= 0:
            raise sw_com.SwError(
                "CAD_IMPORT_FAILED：导入后没有可编辑实体（solidBodies=0，bodyCount=%d）：%s" %
                (body_info["bodyCount"], src))
        if expected_solids is not None and body_info["solidBodies"] != expected_solids:
            raise sw_com.SwError(
                "CAD_IMPORT_COUNT_MISMATCH：期望实体数 %d，实际 solidBodies=%d（%s）" %
                (expected_solids, body_info["solidBodies"], src))
        snapshot = {}
        try:
            snap = sw_com.geometry_snapshot(doc) or {}
            for key in ("volume_mm3", "surface_area_mm2", "bbox", "mass_kg"):
                if key in snap:
                    snapshot[key] = snap[key]
        except Exception as exc:  # noqa: BLE001
            log("import_step snapshot skipped: %s" % exc)
        features = []
        try:
            features = sw_com.list_features(doc) or []
        except Exception as exc:  # noqa: BLE001
            log("import_step list_features skipped: %s" % exc)
            warnings.append("导入成功但特征树读取失败：%s" % exc)

        imported_title = sw_com.doc_title(doc)
        save_res = sw_com.save_as(doc, dst)
        if not save_res.get("ok"):
            raise sw_com.SwError(
                "EXPORT_FAILED：STEP/IGES 已导入但保存 SLDPRT 失败（%s）" %
                (save_res.get("error") or "unknown"))
        saved_ok = True
        saved_path = sw_com.doc_path(doc)
        if not saved_path or os.path.normcase(os.path.abspath(saved_path)) != os.path.normcase(os.path.abspath(dst)):
            raise sw_com.SwError(
                "EXPORT_VERIFY_FAILED：保存后文档路径不符（期望 %s，实际 %s）" % (dst, saved_path))
        result = {
            "ok": True,
            "path": os.path.abspath(src),
            "outPath": os.path.abspath(dst),
            "format": src_ext.lstrip("."),
            "outputFormat": "sldprt",
            "importMode": "editable",
            "editable": True,
            "keepOpen": keep_open,
            "importedTitle": imported_title,
            "documentPath": os.path.abspath(dst),
            "importErrors": err_val,
            "bodyCount": body_info["bodyCount"],
            "solidBodies": body_info["solidBodies"],
            "surfaceBodies": body_info["surfaceBodies"],
            "bodyNames": body_info["bodyNames"],
            "featureCount": len(features),
            "features": features,
            "expectedSolids": expected_solids,
            "solidCountMatched": None if expected_solids is None else (body_info["solidBodies"] == expected_solids),
            "snapshot": snapshot,
            "receipt": {
                "path": os.path.abspath(dst),
                "bytes": os.path.getsize(dst),
                "sha256": _sha256_file(dst),
            },
            "warnings": warnings,
            "documentClosed": False,
        }
    finally:
        if doc is not None and not keep_open:
            try:
                close_res = sw_com.close_document(sw, doc, discard=not saved_ok)
                if not close_res.get("closed") and saved_ok:
                    # 文件已成功落盘；常规关闭被脏标记/状态挡住时强制关临时文档，避免遗留窗口
                    close2 = sw_com.close_document(sw, doc, discard=True)
                    if close2.get("closed"):
                        close_res = dict(close2)
                        if result is not None:
                            result["warnings"].append("临时文档常规关闭失败，已按已保存文件强制关闭")
                if result is not None:
                    result["documentClosed"] = bool(close_res.get("closed"))
                    if not close_res.get("closed"):
                        result["warnings"].append("导入保存成功但关闭临时文档失败：%s" % close_res.get("error"))
            except Exception as exc:  # noqa: BLE001
                log("import_step close skipped: %s" % exc)
                if result is not None:
                    result["warnings"].append("导入保存成功但关闭临时文档异常：%s" % exc)
    return result
    # 2027-01-01 已进行优化 fp=e1b9d351


_STANDARD_MODULES = (
    0.1, 0.12, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8,
    1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 2.75, 3.0, 3.5,
    4.0, 4.5, 5.0, 5.5, 6.0, 7.0, 8.0, 9.0, 10.0, 12.0,
    14.0, 16.0, 18.0, 20.0, 25.0, 32.0, 40.0, 50.0,
)


def _tooth_axis_frame(axis):
    """轴对齐截面坐标架：返回 (投影函数, 3D 中心重建函数, 单位法向)。

    三个轴的 (u, v, n) 均保持右手系，保证极角/相位差方向一致：
      x: (u=y, v=z, n=x), y: (u=z, v=x, n=y), z: (u=x, v=y, n=z)。
    """
    if axis == "x":
        return (lambda p: p[:, [1, 2]], lambda cu, cv, w: [w, cu, cv], [1.0, 0.0, 0.0])
    if axis == "y":
        return (lambda p: p[:, [2, 0]], lambda cu, cv, w: [cv, w, cu], [0.0, 1.0, 0.0])
    return (lambda p: p[:, [0, 1]], lambda cu, cv, w: [cu, cv, w], [0.0, 0.0, 1.0])


def _tooth_plane_point(axis, value):
    if axis == "x":
        return [value, 0.0, 0.0]
    if axis == "y":
        return [0.0, value, 0.0]
    return [0.0, 0.0, value]


def _wrap_period(angle, period):
    """把角度差折到 [-period/2, period/2)。"""
    return ((angle + 0.5 * period) % period) - 0.5 * period


def _tooth_poly_centroid(poly):
    """多边形（2D）面积质心；退化时退回顶点均值。返回 (centroid[2], 面积绝对值)。"""
    pts = np.asarray(poly, dtype=float)
    if len(pts) > 1 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    if len(pts) < 3:
        return None, 0.0
    x = pts[:, 0]
    y = pts[:, 1]
    x2 = np.roll(x, -1)
    y2 = np.roll(y, -1)
    cross = x * y2 - x2 * y
    area = 0.5 * float(np.sum(cross))
    if abs(area) < 1e-12:
        return [float(pts[:, 0].mean()), float(pts[:, 1].mean())], 0.0
    cx = float(np.sum((x + x2) * cross) / (6.0 * area))
    cy = float(np.sum((y + y2) * cross) / (6.0 * area))
    return [cx, cy], abs(float(area))


def _radial_profile_from_poly(poly, center, internal, sample_count=4096):
    """从闭合多边形按等角度射线求交，得到精确 r(theta)。

    圆柱齿轮/内齿圈相对中心是星形区域：每条射线与轮廓通常只有一个正交点。
    外齿取最外交点，内齿（孔边界）取最内正交点；极少数落在顶点/共线边的射线
    用相邻角度的结果周期插值补齐。
    """
    pts = np.asarray(poly, dtype=float)
    if len(pts) > 1 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    if len(pts) < 3 or sample_count < 64:
        return None
    cen = np.asarray(center, dtype=float)
    p1 = np.roll(pts, -1, axis=0)
    edges = p1 - pts
    rel = pts - cen
    cross_ae = rel[:, 0] * edges[:, 1] - rel[:, 1] * edges[:, 0]
    theta = np.linspace(0.0, 2.0 * math.pi, sample_count, endpoint=False)
    dirs = np.stack([np.cos(theta), np.sin(theta)], axis=1)
    out = []
    for start in range(0, sample_count, 512):
        block = dirs[start:start + 512]
        # d x e 与 rel x d；t=rel×d/(d×e)，s=rel×e/(d×e)
        denom = block[:, None, 0] * edges[None, :, 1] - block[:, None, 1] * edges[None, :, 0]
        with np.errstate(divide="ignore", invalid="ignore"):
            s = cross_ae[None, :] / denom
            t = (rel[None, :, 0] * block[:, None, 1] - rel[None, :, 1] * block[:, None, 0]) / denom
        ok = (np.abs(denom) > 1e-12) & (t >= -1e-9) & (t <= 1.0 + 1e-9) & (s > 0.0)
        s = np.where(ok, s, np.nan)
        out.append(np.nanmin(s, axis=1) if internal else np.nanmax(s, axis=1))
    prof = np.concatenate(out)
    good = np.isfinite(prof)
    if not np.any(good):
        return None
    if not np.all(good):
        idx = np.arange(sample_count)
        prof = np.interp(idx, idx[good], prof[good], period=sample_count)
    if not np.all(np.isfinite(prof)) or float(np.min(prof)) <= 0.0:
        return None
    return theta, prof


def _harmonic_fit_r2(mag, teeth, max_harmonics=8):
    """周期轮廓用 k*N 谐波解释的能量占比（0~1）。"""
    total = float(np.sum(mag[1:] ** 2))
    if total <= 1e-18:
        return 0.0
    e = 0.0
    for k in range(1, max_harmonics + 1):
        idx = k * teeth
        if idx < len(mag):
            e += float(mag[idx] ** 2)
    return float(min(1.0, e / total))


def _detect_teeth_fft(theta, prof, min_teeth, max_teeth, tooth_hint=None):
    """FFT 找主导齿频 -> 整数齿数 N、角周期与谐波拟合 R²。"""
    sample_count = int(len(prof))
    mean_r = float(np.mean(prof))
    if mean_r <= 1e-9 or sample_count < 64:
        return None
    fft = np.fft.rfft(prof - mean_r)
    mag = np.abs(fft)
    lo = max(3, int(min_teeth))
    hi = int(min(max_teeth, len(mag) - 2, sample_count // 8))
    if hi < lo:
        return None
    teeth_peak = int(np.argmax(mag[lo:hi + 1]) + lo)
    teeth = teeth_peak
    hint_used = False
    hint_warning = None
    if tooth_hint is not None and str(tooth_hint).strip() != "":
        try:
            hint = int(tooth_hint)
        except (TypeError, ValueError):
            hint = -1
        if hint < lo or hint > hi:
            hint_warning = "toothCountHint=%s 超出搜索范围 [%d, %d]，按频谱检测 %d 齿" % (hint, lo, hi, teeth_peak)
        elif hint == teeth_peak:
            teeth = hint
            hint_used = True
        else:
            amp_hint = float(mag[hint])
            amp_peak = float(mag[teeth_peak])
            r2_hint = _harmonic_fit_r2(mag, hint)
            r2_peak = _harmonic_fit_r2(mag, teeth_peak)
            # 提示齿数必须自身有主导基频能量，且谐波能解释接近峰值齿数的轮廓；
            # 不能仅因 hint=N/2（其 2 次谐波=真实齿频）就误收。
            if amp_peak > 0 and amp_hint >= 0.25 * amp_peak and r2_hint >= max(0.45, r2_peak - 0.20):
                teeth = hint
                hint_used = True
            else:
                hint_warning = (
                    "toothCountHint=%d 与频谱主导齿数 %d 不符（提示幅值 %.3g / 峰值 %.3g，R² %.3f / %.3f），按信号取 %d 齿"
                    % (hint, teeth_peak, amp_hint, amp_peak, r2_hint, r2_peak, teeth_peak))
    r2 = _harmonic_fit_r2(mag, teeth)
    denom_energy = float(np.sum(mag[lo:hi + 1]))
    purity = float(mag[teeth] / denom_energy) if denom_energy > 1e-18 else 0.0
    pitch = 2.0 * math.pi / teeth
    phase0 = -float(np.angle(fft[teeth])) / teeth
    return {
        "teeth": int(teeth),
        "angularPeriodDeg": float(math.degrees(pitch)),
        "fitR2": float(r2),
        "peakPurity": float(purity),
        "fundamentalPhaseRad": float(phase0),
        "fftMag": mag,
        "lo": lo,
        "hi": hi,
        "hintUsed": bool(hint_used),
        "hintWarning": hint_warning,
    }


def _involute(angle):
    return math.tan(angle) - angle


def _fit_pressure_angle(theta, prof, teeth, phase0, r_pitch, r_tip, r_root, internal):
    """按 14.5°/20°/25° 标准压力角候选拟合渐开线，返回最小残差项与候选表。

    齿廓在半径 r 处的半齿厚角：
      外齿 ψ(r)=π/(2N)+inv(α)-inv(α_r)
      内齿 ψ(r)=π/(2N)-inv(α)+inv(α_r)
    其中 α_r=acos(r_b/r), r_b=r_pitch*cos(α)。先按固定齿高区间取两侧齿廓点，
    用 signed 残差并扣掉常数相位偏移（等价于优化齿中心角），残差×r 即切向误差(mm)。
    """
    pitch = 2.0 * math.pi / teeth
    tooth_center = phase0 + (0.5 * pitch if internal else 0.0)
    delta = _wrap_period(theta - tooth_center, pitch)
    sign = np.sign(delta)
    active = np.abs(delta) > 1e-5
    depth = abs(r_tip - r_root)
    if depth <= 1e-9:
        return None, []
    psi_p = math.pi / (2.0 * teeth)
    candidates = []
    for alpha_deg in (14.5, 20.0, 25.0):
        alpha = math.radians(alpha_deg)
        rb = r_pitch * math.cos(alpha)
        if internal:
            r_lo = max(r_tip + 0.12 * depth, rb + 0.01 * depth)
            r_hi = r_root - 0.06 * depth
        else:
            r_lo = max(r_root + 0.25 * depth, rb + 0.01 * depth)
            r_hi = r_tip - 0.10 * depth
        if r_hi <= r_lo:
            candidates.append({"angleDeg": alpha_deg, "fitError": None, "sampleCount": 0, "status": "NO_FIT_RANGE"})
            continue
        sel = active & (prof >= r_lo) & (prof <= r_hi)
        n_sel = int(np.count_nonzero(sel))
        if n_sel < 12:
            candidates.append({"angleDeg": alpha_deg, "fitError": None, "sampleCount": n_sel, "status": "TOO_FEW_POINTS"})
            continue
        r_sel = prof[sel]
        dr = np.sign(delta[sel])
        alpha_r = np.arccos(np.clip(rb / r_sel, -1.0, 1.0))
        inv_a = _involute(alpha)
        inv_ar = np.tan(alpha_r) - alpha_r
        if internal:
            pred = psi_p - inv_a + inv_ar
        else:
            pred = psi_p + inv_a - inv_ar
        res_ang = delta[sel] - dr * pred
        center_shift = float(np.mean(res_ang))
        res_ang = res_ang - center_shift
        residual_mm = res_ang * r_sel
        rms = float(np.sqrt(np.mean(residual_mm ** 2)))
        candidates.append({
            "angleDeg": float(alpha_deg),
            "fitError": float(rms),
            "sampleCount": n_sel,
            "centerShiftDeg": float(math.degrees(center_shift)),
            "maxAbsErrorMm": float(np.max(np.abs(residual_mm))),
            "status": "OK",
        })
    valid = [c for c in candidates if c.get("fitError") is not None and math.isfinite(c["fitError"])]
    if not valid:
        return None, candidates
    valid.sort(key=lambda c: (c["fitError"], abs(c["angleDeg"] - 20.0)))
    best = valid[0]
    # 残差第二小项只用于置信/歧义提示，不改变“取最小残差”的选择口径。
    best["runnerUp"] = valid[1] if len(valid) > 1 else None
    return best, candidates


def _sector_extrema(prof, theta, teeth, phase0, internal):
    """按齿距把等角采样分成 N 个扇区，取每齿齿顶/齿根的中位数，抑制个别坏齿/毛刺。"""
    pitch = 2.0 * math.pi / teeth
    tooth_center = phase0 + (0.5 * pitch if internal else 0.0)
    bins = np.floor(np.mod(theta - tooth_center, 2.0 * math.pi) / pitch).astype(int) % teeth
    maxes = []
    mins = []
    for k in range(teeth):
        vals = prof[bins == k]
        if vals.size:
            maxes.append(float(np.max(vals)))
            mins.append(float(np.min(vals)))
    if not maxes:
        maxes = [float(np.max(prof))]
        mins = [float(np.min(prof))]
    r_max = float(np.median(maxes))
    r_min = float(np.median(mins))
    if internal:
        return r_min, r_max
    return r_max, r_min


def _standard_module_candidates(module_mm, count=3):
    if module_mm is None or not math.isfinite(module_mm) or module_mm <= 0:
        return [], None
    ordered = sorted(_STANDARD_MODULES, key=lambda m: abs(m - module_mm))
    return [float(m) for m in ordered[:count]], float(ordered[0])


def _analyze_tooth_loop(poly2d, internal, cfg, quick=False):
    """分析单条闭合环：极坐标重采样 → FFT 齿数 → 齿顶/齿根/节圆 → 渐开线拟合。"""
    center, area = _tooth_poly_centroid(poly2d)
    if center is None or area <= 1e-9:
        return {"recognized": False, "reason": "轮廓退化（面积/点数不足）"}
    sample_count = int(cfg["quickSamples"] if quick else cfg["samples"])
    radial = _radial_profile_from_poly(poly2d, center, internal, sample_count)
    if radial is None:
        return {"recognized": False, "reason": "等角射线无法求得稳定径向轮廓 r(θ)"}
    theta, prof = radial
    mean_r = float(np.mean(prof))
    if mean_r <= 1e-9:
        return {"recognized": False, "reason": "平均半径退化"}
    r_min = float(np.min(prof))
    r_max = float(np.max(prof))
    height_ratio = float((r_max - r_min) / mean_r)
    base = {
        "center2": center,
        "area": float(area),
        "profile": "internal" if internal else "external",
        "meanRadiusMm": mean_r,
        "radialRangeMm": [r_min, r_max],
        "heightRatio": height_ratio,
        "samples": sample_count,
    }
    if height_ratio < float(cfg["minHeightRatio"]):
        return {**base, "recognized": False,
                "reason": "径向起伏比 %.4f 低于下限 %.4f（轮廓近圆/非齿形）" % (height_ratio, cfg["minHeightRatio"])}
    if height_ratio > float(cfg["maxHeightRatio"]):
        return {**base, "recognized": False,
                "reason": "径向起伏比 %.4f 高于上限 %.4f（更像凸台/叶片，不像齿轮）" % (height_ratio, cfg["maxHeightRatio"])}
    det = _detect_teeth_fft(theta, prof, cfg["minTeeth"], cfg["maxTeeth"], cfg.get("toothCountHint"))
    if det is None:
        return {**base, "recognized": False, "reason": "FFT 齿频搜索范围无效或轮廓点数不足"}
    teeth = det["teeth"]
    base.update({
        "teethCount": teeth,
        "angularPeriodDeg": det["angularPeriodDeg"],
        "fitR2": det["fitR2"],
        "peakPurity": det["peakPurity"],
        "fundamentalPhaseRad": det["fundamentalPhaseRad"],
        "hintUsed": det["hintUsed"],
        "hintWarning": det["hintWarning"],
    })
    if det["fitR2"] < float(cfg["minFitR2"]):
        return {**base, "recognized": False,
                "reason": "周期齿形谐波拟合 R²=%.4f 低于下限 %.4f（非等距重复齿形/噪声过大）" % (
                    det["fitR2"], cfg["minFitR2"])}
    if quick:
        r_pitch = float(np.median(prof))
        base["pitchRadiusMm"] = r_pitch
        base["recognized"] = True
        return base
    phase0 = det["fundamentalPhaseRad"]
    r_tip, r_root = _sector_extrema(prof, theta, teeth, phase0, internal)
    # 用全轮廓中位数定义齿厚=齿槽宽处半径：外齿材料区 r(θ) >= ρ，内齿 r(θ) <= ρ；
    # 两者比例=0.5 均等价于 ρ 取 r(θ) 的中位数。
    r_pitch = float(np.median(prof))
    depth = abs(r_tip - r_root)
    if depth <= 1e-9 or r_pitch <= 1e-9:
        return {**base, "recognized": False, "reason": "齿高/节圆半径退化"}
    best_pa, pa_candidates = _fit_pressure_angle(theta, prof, teeth, phase0, r_pitch, r_tip, r_root, internal)
    if best_pa is None:
        return {**base, "recognized": False, "reason": "渐开线拟合无有效候选（齿廓点不足或基圆范围无效）"}
    residual_rel = float(best_pa["fitError"] / depth)
    warnings = []
    if det.get("hintWarning"):
        warnings.append(det["hintWarning"])
    else:
        # hint 若未在当前 loop 入口产生 warning，但分析器修正了齿数，仍要提示。
        hint = cfg.get("toothCountHint")
        if hint is not None and str(hint).strip() != "":
            try:
                if int(hint) != teeth and not det.get("hintUsed"):
                    warnings.append("toothCountHint=%s 与检测齿数 %d 不一致，已按频谱取 %d 齿" % (hint, teeth, teeth))
            except (TypeError, ValueError):
                pass
    if residual_rel > 0.20:
        return {**base, "recognized": False,
                "reason": "渐开线拟合残差过大（%.4f mm，占齿高 %.1f%% > 20%%），更像非渐开线齿形/花键/摆线或低质量网格" % (
                    best_pa["fitError"], residual_rel * 100.0),
                "fitError": float(best_pa["fitError"]),
                "pressureAngleDeg": best_pa["angleDeg"],
                "pressureAngleCandidates": pa_candidates,
                "rTip": r_tip, "rRoot": r_root, "rPitch": r_pitch}
    runner = best_pa.get("runnerUp")
    if runner is not None and runner.get("fitError") is not None:
        if runner["fitError"] <= best_pa["fitError"] * 1.30 + 1e-4:
            warnings.append(
                "压力角候选 %.1f°/%.1f° 残差接近（%.4f / %.4f mm），倾角判别把握低；候选表见 pressureAngleCandidates"
                % (best_pa["angleDeg"], runner["angleDeg"], best_pa["fitError"], runner["fitError"]))
    if residual_rel > 0.03:
        warnings.append(
            "渐开线拟合残差 %.4f mm 占齿高 %.1f%%（>3%%），齿形可能是圆弧近似/低面数/非标变位，压力角仅供筛选参考"
            % (best_pa["fitError"], residual_rel * 100.0))
    r_tip_d, r_root_d = 2.0 * r_tip, 2.0 * r_root
    r_pitch_d = 2.0 * r_pitch
    module_mm = 2.0 * r_pitch / teeth
    mod_score = min(1.0, max(0.0, (height_ratio - 0.01) / 0.10))
    r2_score = min(1.0, max(0.0, (det["fitR2"] - 0.50) / 0.45))
    fit_score = 1.0 / (1.0 + (residual_rel / 0.04) ** 2)
    purity_score = min(1.0, max(0.0, (det["peakPurity"] - 0.15) / 0.60))
    confidence = 0.15 * mod_score + 0.30 * r2_score + 0.35 * fit_score + 0.20 * purity_score
    confidence = float(min(0.99, max(0.02, confidence)))
    return {
        **base,
        "recognized": True,
        "center2": center,
        "teethCount": teeth,
        "rTip": float(r_tip),
        "rRoot": float(r_root),
        "rPitch": float(r_pitch),
        "depthMm": float(depth),
        "pressureAngleDeg": float(best_pa["angleDeg"]),
        "pressureAngleCandidates": pa_candidates,
        "fitError": float(best_pa["fitError"]),
        "fitErrorRelDepth": float(residual_rel),
        "confidence": confidence,
        "warnings": warnings,
    }


def _quick_section_metrics(mesh, axis, value, frame, internal, cfg, samples=1024):
    """单截面快速齿形指标（用于螺旋角扫轴向齿段/相位），不做渐开线拟合。"""
    project2d, _center3d, normal = frame
    try:
        sec = mg.section_mesh(mesh, _tooth_plane_point(axis, value), normal, include_svg=False)
    except mg.MeshError:
        return None
    loops = [lp for lp in (sec.get("loops") or [])
             if lp.get("closed") and lp.get("pointsMm") and len(lp["pointsMm"]) >= 6]
    if not loops:
        return None
    kind = "hole" if internal else "outer"
    chosen = [lp for lp in loops if lp.get("kind") == kind]
    if not chosen:
        return None
    chosen.sort(key=lambda lp: float(lp.get("areaMm2") or 0.0), reverse=True)
    loop = chosen[0]
    poly = project2d(np.asarray(loop["pointsMm"], dtype=float))
    qcfg = dict(cfg)
    qcfg["quickSamples"] = min(int(samples), int(cfg["samples"]))
    res = _analyze_tooth_loop(poly, internal, qcfg, quick=True)
    if res.get("recognized"):
        res["loopId"] = loop.get("id")
        res["loopKind"] = loop.get("kind")
        res["section"] = sec
    return res


def _measure_helix_angle(tris, mesh, axis, value_min, value_max, frame, internal, primary, cfg, warnings):
    """扫轴向齿段 + 多截面相位解缠，反算螺旋角。

    下/上截面为主，中间加 3 层用于把相邻相位差解缠（每步限制在 ±半齿距内），
    避免总扭转超过半个齿距时混叠。沿同一轴向，齿中心相位变化 Δθ 时
    tan(β)=Δθ*r_pitch/Δz；正号定义为沿 axis 正方向观察相位增大。
    """
    span = float(value_max - value_min)
    if span <= 1e-6:
        warnings.append("轴向厚度为 0，无法切上下两截面，helixAngleDeg 留空")
        return None, {"measured": False, "reason": "ZERO_AXIAL_EXTENT"}
    teeth_target = int(primary["teethCount"])
    r_pitch_target = float(primary["rPitch"])
    fractions = [0.08, 0.16, 0.24, 0.32, 0.40, 0.50, 0.60, 0.68, 0.76, 0.84, 0.92]
    zs = [value_min + span * f for f in fractions]
    zs.append(float(primary["valueMm"]))
    zs = sorted(set(round(z, 6) for z in zs))
    valid = []
    for z in zs:
        q = _quick_section_metrics(mesh, axis, z, frame, internal, cfg, samples=1024)
        if not q or not q.get("recognized"):
            continue
        if int(q.get("teethCount") or 0) != teeth_target:
            continue
        rp = float(q.get("pitchRadiusMm") or 0.0)
        if rp <= 0 or abs(rp - r_pitch_target) > max(0.05 * r_pitch_target, 0.15):
            continue
        valid.append((z, q))
    if len(valid) < 2:
        warnings.append("沿轴向未找到连续可识别齿段（有效截面 %d 个），螺旋角未测，helixAngleDeg 留空" % len(valid))
        return None, {"measured": False, "reason": "INSUFFICIENT_TOOTH_SECTIONS", "validSliceCount": len(valid)}
    # 按间距聚类，取包含主截面或最长的连续齿段
    gap_limit = max(0.14 * span, 0.75)
    clusters = []
    cur = [valid[0]]
    for item in valid[1:]:
        if item[0] - cur[-1][0] <= gap_limit:
            cur.append(item)
        else:
            clusters.append(cur)
            cur = [item]
    clusters.append(cur)
    def cluster_score(cl):
        z0, z1 = cl[0][0], cl[-1][0]
        contains = 1 if z0 - 1e-6 <= float(primary["valueMm"]) <= z1 + 1e-6 else 0
        return (contains, z1 - z0, len(cl))
    band = max(clusters, key=cluster_score)
    z_lo, z_hi = band[0][0], band[-1][0]
    band_width = z_hi - z_lo
    if band_width < 0.35:
        warnings.append("连续齿段仅 %.3f mm 宽，无法稳定切上下两截面，helixAngleDeg 留空" % band_width)
        return None, {"measured": False, "reason": "TOOTH_BAND_TOO_THIN",
                      "toothBandMm": [round(z_lo, 4), round(z_hi, 4)]}
    inner_lo = z_lo + 0.10 * band_width
    inner_hi = z_hi - 0.10 * band_width
    phase_fracs = [0.0, 0.25, 0.5, 0.75, 1.0]
    phase_zs = [inner_lo + (inner_hi - inner_lo) * f for f in phase_fracs]
    pitch = 2.0 * math.pi / teeth_target
    phase_items = []
    for z in phase_zs:
        q = _quick_section_metrics(mesh, axis, z, frame, internal, cfg, samples=2048)
        if not q or not q.get("recognized") or int(q.get("teethCount") or 0) != teeth_target:
            continue
        rp = float(q.get("pitchRadiusMm") or 0.0)
        if rp <= 0 or abs(rp - r_pitch_target) > max(0.05 * r_pitch_target, 0.15):
            continue
        # 内齿边界在齿中心处 r 最小，基频相位与齿中心相差半个齿距；相位差里常数会抵消。
        tooth_phase = float(q["fundamentalPhaseRad"]) + (0.5 * pitch if internal else 0.0)
        phase_items.append((float(z), tooth_phase, rp))
    if len(phase_items) < 2:
        warnings.append("上下截面相位可读的层数不足（%d 层），螺旋角未测，helixAngleDeg 留空" % len(phase_items))
        return None, {"measured": False, "reason": "INSUFFICIENT_PHASE_SLICES",
                      "toothBandMm": [round(z_lo, 4), round(z_hi, 4)],
                      "phaseSliceCount": len(phase_items)}
    total_shift = 0.0
    ambiguity = False
    for i in range(len(phase_items) - 1):
        d = _wrap_period(phase_items[i + 1][1] - phase_items[i][1], pitch)
        if abs(d) > 0.42 * pitch:
            ambiguity = True
        total_shift += d
    dz = phase_items[-1][0] - phase_items[0][0]
    if dz <= 1e-6:
        warnings.append("上下相位截面重合（Δz≤0），螺旋角未测")
        return None, {"measured": False, "reason": "ZERO_PHASE_SPAN"}
    angle_rad = math.atan2(total_shift * r_pitch_target, dz)
    helix_deg = math.degrees(angle_rad)
    if abs(helix_deg) < 0.05:
        helix_deg = 0.0
    if ambiguity:
        warnings.append("相邻截面相位差接近半齿距，螺旋角可能存在齿距混叠，建议用更密层数/更小齿宽段复核")
    meta = {
        "measured": True,
        "toothBandMm": [round(z_lo, 4), round(z_hi, 4)],
        "phaseSlicePositionsMm": [round(z, 4) for z, _p, _r in phase_items],
        "unwrappedPhaseDeg": float(round(math.degrees(total_shift), 4)),
        "phaseSpanMm": float(round(dz, 4)),
        "pitchRadiusUsedMm": float(round(r_pitch_target, 4)),
        "signConvention": "沿 axis 正方向观察，齿中心逆时针相位增大取正（tanβ=Δθ·r_pitch/Δz）",
        "ambiguity": bool(ambiguity),
    }
    return float(helix_deg), meta


def mesh_tooth_profile(args):
    """齿轮齿廓参数识别：极坐标 r(θ) → FFT 齿数 → 节圆/模数 → 渐开线压力角 → 双截面螺旋角。

    非齿轮/非渐开线轮廓返回 recognized:false 与原因，不硬造模数/压力角。
    """
    path = _abs_path(_need(args, "path"))
    ext = os.path.splitext(path)[1].lower()
    unit_scale = args.get("unitScale")
    if unit_scale is not None and str(unit_scale).strip() != "":
        try:
            unit_scale = float(unit_scale)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：unitScale 必须是正数")
        if not math.isfinite(unit_scale) or unit_scale <= 0:
            raise sw_com.SwError("BAD_REQUEST：unitScale 必须大于 0")
    else:
        unit_scale = None
    glb_unit = str(args.get("glbUnit") or "m").strip().lower()
    try:
        if ext in mio.EXTRA_MESH_EXTENSIONS:
            loaded = mio.load_any_components(path, unit_scale=unit_scale, glb_unit=glb_unit)
        else:
            loaded = ra.load_mesh_components(path)
            if unit_scale is not None and unit_scale != 1.0:
                for c in loaded["components"]:
                    c["triangles"] = np.asarray(c["triangles"], dtype=np.float64) * unit_scale
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    try:
        tris, picked = _component_or_combine(loaded, args.get("component"))
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, sw_com.SwError):
            raise
        _raise(exc)
    flat = np.asarray(tris, dtype=np.float64).reshape(-1, 3)
    axis = str(args.get("axis") or "z").strip().lower()
    if axis not in ("x", "y", "z"):
        raise sw_com.SwError("BAD_REQUEST：axis 只支持 x / y / z（收到 %r）" % (args.get("axis"),))
    axis_index = {"x": 0, "y": 1, "z": 2}[axis]
    a_min = float(np.min(flat[:, axis_index]))
    a_max = float(np.max(flat[:, axis_index]))
    span = a_max - a_min
    project2d, center3d, plane_normal = _tooth_axis_frame(axis)

    raw_slice = args.get("sliceZMm")
    raw_ratio = args.get("zRatio")
    raw_value = args.get("value")
    if raw_value in (None, ""):
        raw_value = args.get("z")
    given = [name for name, val in (("sliceZMm", raw_slice), ("zRatio", raw_ratio), ("value/z", raw_value))
             if val not in (None, "")]
    if len(given) > 1:
        raise sw_com.SwError("BAD_REQUEST：sliceZMm / zRatio / value(z) 只能给一个（收到 %s）" % ", ".join(given))
    ratio_resolved = None
    slice_source = "midpoint"
    if raw_slice not in (None, ""):
        try:
            value = float(raw_slice)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：sliceZMm 必须是数字（轴向坐标 mm）")
        slice_source = "sliceZMm"
        if not math.isfinite(value):
            raise sw_com.SwError("BAD_REQUEST：sliceZMm 必须是有限数字")
        if span > 1e-9:
            ratio_resolved = (value - a_min) / span
    elif raw_ratio not in (None, ""):
        try:
            ratio_resolved = float(raw_ratio)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：zRatio 必须是 0~1 的数字")
        if not math.isfinite(ratio_resolved) or ratio_resolved < 0.0 or ratio_resolved > 1.0:
            raise sw_com.SwError("BAD_REQUEST：zRatio 必须在 [0, 1] 内（收到 %r）" % (raw_ratio,))
        value = a_min + span * ratio_resolved
        slice_source = "zRatio"
    elif raw_value not in (None, ""):
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：value/z 必须是数字（截面坐标 mm）")
        if not math.isfinite(value):
            raise sw_com.SwError("BAD_REQUEST：value/z 必须是有限数字")
        slice_source = "value"
        if span > 1e-9:
            ratio_resolved = (value - a_min) / span
    else:
        ratio_resolved = 0.5
        value = a_min + span * 0.5
    if value < a_min - 1e-4 or value > a_max + 1e-4:
        raise sw_com.SwError(
            "BAD_REQUEST：截面 %s=%.3f mm 超出所选零件%s轴向范围 [%.3f, %.3f] mm" % (
                axis, value, {"x": "X", "y": "Y", "z": "Z"}[axis], a_min, a_max))
    value = float(min(max(value, a_min), a_max)) if span > 1e-9 else a_min

    profile_arg = str(args.get("profile") or "auto").strip().lower()
    if profile_arg not in ("auto", "external", "internal"):
        raise sw_com.SwError("BAD_REQUEST：profile 只支持 auto / external / internal（收到 %r）" % (args.get("profile"),))
    try:
        min_teeth = int(args.get("minTeeth") if args.get("minTeeth") not in (None, "") else 3)
        max_teeth = int(args.get("maxTeeth") if args.get("maxTeeth") not in (None, "") else 300)
        min_fit = float(args.get("minFitR2") if args.get("minFitR2") not in (None, "") else 0.60)
        min_height = float(args.get("minHeightRatio") if args.get("minHeightRatio") not in (None, "") else 0.02)
        max_height = float(args.get("maxHeightRatio") if args.get("maxHeightRatio") not in (None, "") else 0.90)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：minTeeth/maxTeeth/minFitR2/minHeightRatio/maxHeightRatio 参数类型不对")
    if min_teeth < 3 or max_teeth <= min_teeth:
        raise sw_com.SwError("BAD_REQUEST：齿数范围无效（要求 3 ≤ minTeeth < maxTeeth）")
    max_teeth = min(max_teeth, 500)
    if not (0.0 < min_height < max_height <= 1.0):
        raise sw_com.SwError("BAD_REQUEST：minHeightRatio/maxHeightRatio 范围无效")
    tooth_hint = args.get("toothCountHint")
    if tooth_hint not in (None, ""):
        try:
            tooth_hint = int(tooth_hint)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：toothCountHint 必须是整数")
        if tooth_hint < 3 or tooth_hint > 1000:
            raise sw_com.SwError("BAD_REQUEST：toothCountHint 需在 3~1000（收到 %r）" % (tooth_hint,))
    else:
        tooth_hint = None
    module_hint = args.get("moduleHint")
    if module_hint not in (None, ""):
        try:
            module_hint = float(module_hint)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：moduleHint 必须是正数")
        if not math.isfinite(module_hint) or module_hint <= 0:
            raise sw_com.SwError("BAD_REQUEST：moduleHint 必须是正数")
    else:
        module_hint = None
    try:
        samples = int(args.get("samples") if args.get("samples") not in (None, "") else 4096)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：samples 必须是整数")
    samples = int(min(16384, max(1024, samples)))

    mesh = mg.Mesh(tris, path)
    try:
        section = mg.section_mesh(mesh, _tooth_plane_point(axis, value), plane_normal, include_svg=False)
    except mg.MeshError as exc:
        raise sw_com.SwError("BAD_REQUEST：截面计算失败：%s" % exc)
    warnings = list(section.get("warnings") or [])
    closed_loops = [lp for lp in (section.get("loops") or [])
                    if lp.get("closed") and lp.get("pointsMm") and len(lp["pointsMm"]) >= 6]
    cfg = {
        "samples": samples,
        "quickSamples": min(samples, 1024),
        "minTeeth": min_teeth,
        "maxTeeth": min(max_teeth, samples // 8),
        "minFitR2": min_fit,
        "minHeightRatio": min_height,
        "maxHeightRatio": max_height,
        "toothCountHint": tooth_hint,
    }
    base = {
        "ok": True,
        "recognized": False,
        "path": os.path.abspath(path),
        "component": picked[0]["name"],
        "componentIndex": picked[0]["index"],
        "axis": axis,
        "sliceZMm": float(round(value, 4)),
        "valueMm": float(round(value, 4)),
        "zRatio": float(round(ratio_resolved, 6)) if ratio_resolved is not None else None,
        "sliceSource": slice_source,
        "planePointMm": [float(round(v, 4)) for v in _tooth_plane_point(axis, value)],
        "planeNormal": plane_normal,
        "profile": None,
        "toothType": None,
        "teethCount": None,
        "teeth": None,
        "tipRadiusMm": None,
        "rootRadiusMm": None,
        "pitchRadiusMm": None,
        "tipDiameterMm": None,
        "rootDiameterMm": None,
        "pitchDiameterMm": None,
        "toothHeightMm": None,
        "meanRadiusMm": None,
        "moduleMm": None,
        "moduleCandidatesMm": [],
        "moduleStandardMm": None,
        "circularPitchMm": None,
        "pressureAngleDeg": None,
        "pressureAngleCandidates": [],
        "helixAngleDeg": None,
        "helixMeta": None,
        "helixMeasured": False,
        "fitError": None,
        "fitErrorRelDepth": None,
        "fitR2": None,
        "heightRatio": None,
        "peakPurity": None,
        "hintUsed": False,
        "confidence": 0.0,
        "centerMm": None,
        "loopId": None,
        "loopKind": None,
        "loopsScanned": int(section.get("closedLoopCount") or 0),
        "warnings": warnings,
        "rejections": [],
        "artifacts": [],
    }
    if not closed_loops:
        base["reason"] = "截面 %s=%.3f mm 没有闭合轮廓（可能落在空段/零件外）" % (axis, value)
        if args.get("outPng"):
            try:
                out_png = _abs_path(args.get("outPng"))
                sl = ra.slice_triangles(tris, axis, value)
                _draw_contour_sheet([sl], out_png, title="%s tooth profile (%s=%s)" %
                                    (os.path.basename(path), axis, round(value, 3)))
                base["artifacts"].append(out_png)
            except Exception as exc:  # noqa: BLE001
                warnings.append("切片图输出失败：%s" % exc)
        return base

    candidates = []
    if profile_arg in ("auto", "external"):
        outer = sorted([lp for lp in closed_loops if lp.get("kind") == "outer"],
                       key=lambda lp: float(lp.get("areaMm2") or 0.0), reverse=True)[:3]
        candidates.extend(("external", lp) for lp in outer)
    if profile_arg in ("auto", "internal"):
        holes = sorted([lp for lp in closed_loops if lp.get("kind") == "hole"],
                       key=lambda lp: float(lp.get("areaMm2") or 0.0), reverse=True)[:3]
        candidates.extend(("internal", lp) for lp in holes)

    accepted = []
    rejections = []
    for tooth_type, loop in candidates:
        pts2 = project2d(np.asarray(loop["pointsMm"], dtype=float))
        res = _analyze_tooth_loop(pts2, tooth_type == "internal", cfg, quick=False)
        res["loopId"] = loop.get("id")
        res["loopKind"] = loop.get("kind")
        res["loopAreaMm2"] = loop.get("areaMm2")
        if res.get("recognized"):
            accepted.append(res)
        else:
            reject_row = {
                "loopId": loop.get("id"),
                "loopKind": loop.get("kind"),
                "profile": tooth_type,
                "areaMm2": float(round(float(loop.get("areaMm2") or 0.0), 4)),
                "reason": res.get("reason"),
            }
            if res.get("teethCount") is not None:
                reject_row.update({
                    "teethCount": res.get("teethCount"),
                    "fitR2": round(float(res["fitR2"]), 4) if res.get("fitR2") is not None else None,
                    "heightRatio": round(float(res["heightRatio"]), 4) if res.get("heightRatio") is not None else None,
                })
            rejections.append(reject_row)
    base["rejections"] = rejections
    if not accepted:
        best_rej = rejections[0] if rejections else None
        detail = ""
        if best_rej:
            detail = "；最近候选 loop#%s(%s/%s)：%s" % (
                best_rej.get("loopId"), best_rej.get("loopKind"), best_rej.get("profile"), best_rej.get("reason"))
        base["reason"] = "截面 %s=%.3f mm 未识别为渐开线齿轮/齿圈（扫描闭合环 %d 条%s）" % (
            axis, value, len(closed_loops), detail)
        if args.get("outPng"):
            try:
                out_png = _abs_path(args.get("outPng"))
                sl = ra.slice_triangles(tris, axis, value)
                _draw_contour_sheet([sl], out_png, title="%s tooth profile (%s=%s)" %
                                    (os.path.basename(path), axis, round(value, 3)))
                base["artifacts"].append(out_png)
            except Exception as exc:  # noqa: BLE001
                warnings.append("切片图输出失败：%s" % exc)
        return base

    accepted.sort(key=lambda r: float(r.get("confidence") or 0.0), reverse=True)
    best = accepted[0]
    internal = best["profile"] == "internal"
    teeth = int(best["teethCount"])
    r_tip = float(best["rTip"])
    r_root = float(best["rRoot"])
    r_pitch = float(best["rPitch"])
    tip_d, root_d, pitch_d = 2.0 * r_tip, 2.0 * r_root, 2.0 * r_pitch
    module_mm = 2.0 * r_pitch / teeth
    module_candidates, module_standard = _standard_module_candidates(module_mm, 3)
    if module_hint is not None:
        rel_m = abs(module_mm - module_hint) / max(module_hint, 1e-9)
        if rel_m > 0.10:
            warnings.append("moduleHint=%.4f 与实测模数 %.4f 相差 %.1f%%（>10%%），实测分度圆/模数仍按轮廓输出，请核对齿数或变位" % (
                module_hint, module_mm, rel_m * 100.0))
    warnings.extend(best.get("warnings") or [])

    helix_deg, helix_meta = _measure_helix_angle(
        tris, mesh, axis, a_min, a_max, (project2d, center3d, plane_normal), internal,
        {"teethCount": teeth, "rPitch": r_pitch, "valueMm": value}, cfg, warnings)

    center_mm = center3d(best["center2"][0], best["center2"][1], value)
    base.update({
        "recognized": True,
        "reason": None,
        "profile": best["profile"],
        "toothType": best["profile"],
        "teethCount": teeth,
        "teeth": teeth,
        "centerMm": [float(round(v, 4)) for v in center_mm],
        "center2Mm": [float(round(best["center2"][0], 4)), float(round(best["center2"][1], 4))],
        "loopId": best["loopId"],
        "loopKind": best["loopKind"],
        "tipRadiusMm": float(round(r_tip, 4)),
        "rootRadiusMm": float(round(r_root, 4)),
        "pitchRadiusMm": float(round(r_pitch, 4)),
        "tipDiameterMm": float(round(tip_d, 4)),
        "rootDiameterMm": float(round(root_d, 4)),
        "pitchDiameterMm": float(round(pitch_d, 4)),
        "toothHeightMm": float(round(r_tip - r_root if not internal else r_root - r_tip, 4)),
        "meanRadiusMm": float(round(best["meanRadiusMm"], 4)),
        "angularPeriodDeg": float(round(best["angularPeriodDeg"], 4)),
        "moduleMm": float(round(module_mm, 4)),
        "moduleCandidatesMm": [float(round(m, 4)) for m in module_candidates],
        "moduleStandardMm": float(round(module_standard, 4)) if module_standard is not None else None,
        "pitchDiameterBasis": "节圆半径取 r(θ) 中位数（齿厚角宽=齿槽角宽），m=2·r_pitch/N；未按标准齿高硬套",
        "moduleBasis": "pitch-thickness equality: m = 2*r_pitch/N",
        "circularPitchMm": float(round(math.pi * module_mm, 4)),
        "pressureAngleDeg": float(round(best["pressureAngleDeg"], 4)),
        "pressureAngleCandidates": [
            {
                "angleDeg": float(c["angleDeg"]),
                "fitError": float(round(c["fitError"], 5)) if c.get("fitError") is not None else None,
                "sampleCount": int(c.get("sampleCount") or 0),
                "status": c.get("status"),
            }
            for c in best.get("pressureAngleCandidates") or []
        ],
        "fitError": float(round(best["fitError"], 5)),
        "fitErrorRelDepth": float(round(best.get("fitErrorRelDepth") or 0.0, 5)),
        "fitR2": float(round(best["fitR2"], 4)),
        "heightRatio": float(round(best["heightRatio"], 4)),
        "peakPurity": float(round(best.get("peakPurity") or 0.0, 4)),
        "confidence": float(round(best["confidence"], 3)),
        "helixAngleDeg": float(round(helix_deg, 3)) if helix_deg is not None else None,
        "helixMeasured": bool(helix_deg is not None),
        "helixMeta": helix_meta,
        "hintUsed": bool(best.get("hintUsed")),
        "warnings": warnings,
    })
    if args.get("outPng"):
        try:
            out_png = _abs_path(args.get("outPng"))
            sl = ra.slice_triangles(tris, axis, value)
            _draw_contour_sheet([sl], out_png, title="%s tooth profile (%s=%s)" %
                                (os.path.basename(path), axis, round(value, 3)))
            base["artifacts"].append(out_png)
        except Exception as exc:  # noqa: BLE001
            warnings.append("切片图输出失败：%s" % exc)
    return base
    # 2027-01-01 已进行优化 fp=835a4e1d


OPS = {
    "mesh_components": mesh_components,
    "mesh_slice": mesh_slice,
    "mesh_tooth_profile": mesh_tooth_profile,
    "mesh_views": mesh_views,
    "mesh_shape_compare": mesh_shape_compare,
    "mesh_convert": mesh_convert,
    "mesh_repair": mesh_repair,
    "blender_convert": blender_convert,
    "cad_to_mesh": cad_to_mesh,
    "import_step": import_step,
}
