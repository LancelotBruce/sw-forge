# -*- coding: utf-8 -*-
"""
网格逆向分析工具（纯离线，不依赖 SolidWorks COM）：
  - mesh_components：STL / 3MF（含 Bambu production 扩展多文件）拆件与统计
  - mesh_slice：任意 X/Y/Z 平面切片 → 闭合轮廓环、面积、包围盒
  - mesh_views：三视图轮廓出图（人工/视觉核对用）
  - mesh_shape_compare：两件网格三视图轮廓 IoU + 高度场对比，输出差异图

这些工具把逆向建模时反复临时写的脚本沉淀为通用 op；不写死零件、尺寸、
槽数、文件顺序或固定阈值。
"""

import math
import os

import sw_com
from sw_forge_runtime import _abs_path, _need, log
import ref_analysis as ra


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
    sheet = Image.new("RGB", (cols * cell, rows * (cell + 28) + 34), "white")
    dr = ImageDraw.Draw(sheet)
    dr.text((8, 8), title or "Mesh slices", fill=(30, 30, 30), font=font)
    for i, sl in enumerate(slices):
        r, c = divmod(i, cols)
        ox = c * cell
        oy = 34 + r * (cell + 28)
        dr.text((ox + 6, oy + 2), "axis=%s value=%.2f mm  area=%.2f mm2  loops=%d" %
                (sl["axis"], sl["valueMm"], sl["areaMm2"], len(sl.get("loops") or [])),
                fill=(30, 30, 30), font=font)
        loops = sl.get("loops") or []
        if not loops:
            dr.rectangle([ox + 8, oy + 28, ox + cell - 8, oy + cell + 22], outline=(220, 220, 220))
            continue
        pts_all = [p for lp in loops for p in lp["points"]]
        nps = __import__("numpy").asarray(pts_all, dtype=float)
        mn = nps.min(axis=0)
        mx = nps.max(axis=0)
        span = max(mx[0] - mn[0], mx[1] - mn[1], 1e-6)
        pad = 24
        sc = (cell - 2 * pad) / span
        cx = ox + cell / 2.0
        cy = oy + 28 + (cell - 28) / 2.0
        midx = (mn[0] + mx[0]) / 2.0
        midy = (mn[1] + mx[1]) / 2.0

        def mp(p):
            return (cx + (p[0] - midx) * sc, cy - (p[1] - midy) * sc)

        # 先按面积从大到小画：大环浅色填充，小环白填充模拟孔
        for j, lp in enumerate(sorted(loops, key=lambda x: -x.get("areaMm2", 0))):
            poly = [mp(p) for p in lp["points"]]
            if len(poly) >= 3:
                fill = (225, 235, 245) if j % 2 == 0 else (255, 255, 255)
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


OPS = {
    "mesh_components": mesh_components,
    "mesh_slice": mesh_slice,
    "mesh_views": mesh_views,
    "mesh_shape_compare": mesh_shape_compare,
}