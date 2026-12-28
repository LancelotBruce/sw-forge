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

    按参考项目 solidworks-automation-skill 的 solidworks_import_step_part 口径：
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


def _tooth_axis_plane(axis, value):
    """轴对齐截面：返回 (平面点, 法向, 二维投影函数, 三维中心重建函数)。"""
    if axis == "x":
        return [value, 0.0, 0.0], [1.0, 0.0, 0.0], lambda p: p[:, [1, 2]], lambda cu, cv: [value, cu, cv]
    if axis == "y":
        return [0.0, value, 0.0], [0.0, 1.0, 0.0], lambda p: p[:, [0, 2]], lambda cu, cv: [cu, value, cv]
    return [0.0, 0.0, value], [0.0, 0.0, 1.0], lambda p: p[:, [0, 1]], lambda cu, cv: [cu, cv, value]


def _radial_tooth_metrics(pts2, min_teeth, max_teeth, sample_count=4096):
    """对单条闭合环做径向重采样 + FFT 找主导齿频，返回齿数/拟合度/径向范围。"""
    pts = np.asarray(pts2, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 6:
        return None
    center = (pts.min(axis=0) + pts.max(axis=0)) / 2.0
    dx = pts[:, 0] - center[0]
    dy = pts[:, 1] - center[1]
    ang = np.arctan2(dy, dx)
    rad = np.hypot(dx, dy)
    live = rad > 1e-9
    if int(np.count_nonzero(live)) < 6:
        return None
    ang, rad = ang[live], rad[live]
    order = np.argsort(ang)
    ang, rad = ang[order], rad[order]
    grid = np.linspace(-math.pi, math.pi, sample_count, endpoint=False)
    ang_ext = np.concatenate([ang, [ang[0] + 2.0 * math.pi]])
    rad_ext = np.concatenate([rad, [rad[0]]])
    prof = np.interp(grid, ang_ext, rad_ext)
    mean_r = float(prof.mean())
    if mean_r <= 1e-9:
        return None
    fft = np.fft.rfft(prof - mean_r)
    amp = np.abs(fft)
    amp[0] = 0.0
    hi = int(min(max_teeth, len(amp) - 2, sample_count // 4))
    lo = int(max(2, min_teeth))
    if hi < lo:
        return None
    teeth = int(np.argmax(amp[lo:hi + 1]) + lo)
    # 用 k、2k、3k 谐波拟合周期轮廓，R² 衡量“等距重复齿形”的可靠程度
    idx = np.arange(sample_count, dtype=float)
    cols = []
    for h in (1, 2, 3):
        kk = teeth * h
        if kk < len(amp):
            theta = 2.0 * math.pi * kk * idx / sample_count
            cols.append(np.cos(theta))
            cols.append(np.sin(theta))
    if not cols:
        return None
    design = np.column_stack(cols)
    coef, _res, _rank, _sv = np.linalg.lstsq(design, prof - mean_r, rcond=None)
    fit = design @ coef + mean_r
    ss_tot = float(np.sum((prof - mean_r) ** 2))
    fit_r2 = 1.0 - float(np.sum((prof - fit) ** 2)) / ss_tot if ss_tot > 1e-12 else 0.0
    p_low, p_high = np.percentile(prof, [1.0, 99.0])
    r_root = float(p_low)
    r_tip = float(p_high)
    height_ratio = (r_tip - r_root) / mean_r
    amp_ratio = float(amp[teeth] / (np.sqrt(np.sum(amp ** 2)) + 1e-12))
    return {
        "center2": [float(center[0]), float(center[1])],
        "teeth": teeth,
        "rMin": float(prof.min()),
        "rMax": float(prof.max()),
        "rLow": r_root,
        "rHigh": r_tip,
        "meanR": mean_r,
        "fitR2": float(fit_r2),
        "heightRatio": float(height_ratio),
        "ampRatio": amp_ratio,
    }


def mesh_tooth_profile(args):
    """通用单截面齿形识别：扫描闭合环，找周期性径向齿形并估算齿顶/齿根/分度圆/模数。"""
    path = _abs_path(_need(args, "path"))
    try:
        loaded = ra.load_mesh_components(path)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    try:
        tris, picked = _component_or_combine(loaded, args.get("component"))
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, sw_com.SwError):
            raise
        _raise(exc)
    flat = np.asarray(tris, dtype=float).reshape(-1, 3)
    axis = str(args.get("axis") or "z").strip().lower()
    if axis not in ("x", "y", "z"):
        raise sw_com.SwError("BAD_REQUEST：axis 只支持 x / y / z（收到 %r）" % (args.get("axis"),))
    axis_index = {"x": 0, "y": 1, "z": 2}[axis]
    raw_value = args.get("value")
    if raw_value in (None, ""):
        raw_value = args.get("z")
    if raw_value in (None, ""):
        value = float((flat[:, axis_index].min() + flat[:, axis_index].max()) / 2.0)
    else:
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：value/z 必须是数字（截面坐标 mm）")
    if not math.isfinite(value):
        raise sw_com.SwError("BAD_REQUEST：value/z 必须是有限数字")
    try:
        min_teeth = int(args.get("minTeeth") if args.get("minTeeth") not in (None, "") else 5)
        max_teeth = int(args.get("maxTeeth") if args.get("maxTeeth") not in (None, "") else 200)
        min_fit = float(args.get("minFitR2") if args.get("minFitR2") not in (None, "") else 0.75)
        min_height = float(args.get("minHeightRatio") if args.get("minHeightRatio") not in (None, "") else 0.025)
        max_height = float(args.get("maxHeightRatio") if args.get("maxHeightRatio") not in (None, "") else 0.9)
    except (TypeError, ValueError):
        raise sw_com.SwError("BAD_REQUEST：minTeeth/maxTeeth/minFitR2/minHeightRatio/maxHeightRatio 参数类型不对")
    if min_teeth < 3 or max_teeth <= min_teeth:
        raise sw_com.SwError("BAD_REQUEST：齿数范围无效（要求 3 ≤ minTeeth < maxTeeth ≤ 1000）")
    max_teeth = min(max_teeth, 1000)

    plane_point, plane_normal, project2d, center3d = _tooth_axis_plane(axis, value)
    mesh = mg.Mesh(tris, path)
    try:
        section = mg.section_mesh(mesh, plane_point, plane_normal, include_svg=False)
    except mg.MeshError as exc:
        raise sw_com.SwError("BAD_REQUEST：截面计算失败：%s" % exc)
    warnings = list(section.get("warnings") or [])
    candidates = []
    best_rejected = None
    for loop in section.get("loops") or []:
        if not loop.get("closed") or not loop.get("pointsMm"):
            continue
        pts2 = project2d(np.asarray(loop["pointsMm"], dtype=float))
        metrics = _radial_tooth_metrics(pts2, min_teeth, max_teeth)
        if not metrics:
            continue
        kind = loop.get("kind")
        # 外轮廓对应的周期齿为外齿；孔轮廓上的周期齿为内齿
        tooth_type = "internal" if kind == "hole" else "external"
        valid = (
            metrics["fitR2"] >= min_fit
            and min_height <= metrics["heightRatio"] <= max_height
        )
        row = {
            "loopId": loop.get("id"),
            "loopKind": kind,
            "toothType": tooth_type,
            "valid": bool(valid),
            **metrics,
        }
        if valid:
            row["score"] = metrics["fitR2"] * min(1.0, metrics["heightRatio"] / 0.05)
            candidates.append((row, loop))
        else:
            if best_rejected is None or metrics["fitR2"] > best_rejected["fitR2"]:
                best_rejected = row
    if not candidates:
        detail = ""
        if best_rejected:
            detail = "；最佳候选 loop#%s(%s)：齿数≈%d，拟合R²=%.3f，径向起伏比=%.3f" % (
                best_rejected.get("loopId"), best_rejected.get("loopKind"),
                best_rejected["teeth"], best_rejected["fitR2"], best_rejected["heightRatio"])
        raise sw_com.SwError(
            "NO_TOOTH_PROFILE：%s 截面 %s=%.3f mm 未识别到周期性齿形（扫描闭合环 %d 条%s；阈值 R²≥%.2f，径向起伏比 %.3f~%.3f）" %
            (picked[0]["name"], axis, value, int(section.get("closedLoopCount") or 0), detail,
             min_fit, min_height, max_height))
    candidates.sort(key=lambda item: item[0]["score"], reverse=True)
    best, loop = candidates[0]
    tooth_type = best["toothType"]
    teeth = best["teeth"]
    r_low, r_high = best["rLow"], best["rHigh"]
    if tooth_type == "external":
        r_tip, r_root = r_high, r_low
    else:
        r_tip, r_root = r_low, r_high
    tip_d, root_d = 2.0 * r_tip, 2.0 * r_root
    if tooth_type == "external":
        m_tip = tip_d / (teeth + 2.0)
        m_root = root_d / (teeth - 2.5) if teeth > 2.5 else None
    else:
        m_tip = tip_d / (teeth - 2.0) if teeth > 2.0 else None
        m_root = root_d / (teeth + 2.5)
    module_terms = [v for v in (m_tip, m_root) if v is not None and math.isfinite(v) and v > 0]
    module_mm = float(sum(module_terms) / len(module_terms)) if module_terms else 0.0
    spread = 0.0
    if len(module_terms) == 2 and module_mm > 0:
        spread = abs(module_terms[0] - module_terms[1]) / module_mm
        if spread > 0.15:
            warnings.append(
                "齿顶/齿根按标准全齿高反算的模数相差 %.1f%%（%.3f / %.3f mm），齿高可能非标或存在变位；"
                "分度圆直径与模数仅供参考" % (spread * 100.0, module_terms[0], module_terms[1]))
    fit_r2 = best["fitR2"]
    confidence = "high" if fit_r2 >= 0.90 and spread <= 0.15 else ("medium" if fit_r2 >= 0.80 else "low")
    if confidence == "low":
        warnings.append("齿形周期拟合 R²=%.3f 偏低，齿数/齿顶齿根直径需用切片图或测量工具复核" % fit_r2)
    center_mm = center3d(best["center2"][0], best["center2"][1])
    out = {
        "ok": True,
        "path": os.path.abspath(path),
        "component": picked[0]["name"],
        "componentIndex": picked[0]["index"],
        "axis": axis,
        "valueMm": float(round(value, 4)),
        "planePointMm": [float(round(v, 4)) for v in plane_point],
        "planeNormal": plane_normal,
        "loopId": best["loopId"],
        "loopKind": best["loopKind"],
        "toothType": tooth_type,
        "teeth": int(teeth),
        "centerMm": [float(round(v, 4)) for v in center_mm],
        "tipRadiusMm": float(round(r_tip, 4)),
        "rootRadiusMm": float(round(r_root, 4)),
        "tipDiameterMm": float(round(tip_d, 4)),
        "rootDiameterMm": float(round(root_d, 4)),
        "toothHeightMm": float(round(r_tip - r_root, 4)),
        "meanRadiusMm": float(round(best["meanR"], 4)),
        "moduleMm": float(round(module_mm, 4)),
        "pitchDiameterMm": float(round(module_mm * teeth, 4)),
        "circularPitchMm": float(round(math.pi * module_mm, 4)),
        "moduleBasis": "standard full-depth assumption（外齿 ha*=1, c*=0.25；内齿反向）",
        "fitR2": float(round(fit_r2, 4)),
        "heightRatio": float(round(best["heightRatio"], 4)),
        "confidence": confidence,
        "loopsScanned": int(section.get("closedLoopCount") or 0),
        "warnings": warnings,
    }
    return out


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