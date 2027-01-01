# -*- coding: utf-8 -*-
"""ref_overlay 编排实现（从 ops_ref.py 拆出，保持入口与行为不变）。"""


def _resolve_overlay_paths(args, _as_path):
    model_path = _as_path(args.get("model"), "model")
    ref_path = _as_path(args.get("ref"), "ref")
    out_path = _as_path(args.get("out"), "out", must_exist=False)
    report_path = None
    if args.get("report_out") not in (None, ""):
        report_path = _as_path(args.get("report_out"), "report_out", must_exist=False)
    return model_path, ref_path, out_path, report_path


def _load_overlay_pair(args, model_path, ref_path, _load_rgb, _crop_box,
                       _fit_down, _int):
    model_im, model_src, _ = _load_rgb(
        model_path, _crop_box(args.get("model_crop")),
        args.get("model_rotate", 0), args.get("model_flip", "none"))
    ref_im, ref_src, _ = _load_rgb(
        ref_path, _crop_box(args.get("ref_crop")),
        args.get("ref_rotate", 0), args.get("ref_flip", "none"))
    model_im = _fit_down(model_im, _int(args.get("model_max_side", 900), 900, "model_max_side"))
    ref_im = _fit_down(ref_im, _int(args.get("ref_max_side", 900), 900, "ref_max_side"))
    return model_im, model_src, ref_im, ref_src


def _build_overlay_masks(args, model_im, ref_im, _build_mask):
    bg_tol_default = args.get("bg_tol", 10)
    thr_default = args.get("threshold", 180)
    pol_default = args.get("polarity", "dark")
    model_mask = _build_mask(
        model_im,
        mode=args.get("model_mode", "threshold"),
        threshold=args.get("model_threshold", thr_default),
        polarity=args.get("model_polarity", pol_default),
        bg_tol=args.get("model_bg_tol", bg_tol_default),
        bg_color=args.get("model_bg_color"))
    ref_mask = _build_mask(
        ref_im,
        mode=args.get("ref_mode", "threshold"),
        threshold=args.get("ref_threshold", thr_default),
        polarity=args.get("ref_polarity", pol_default),
        bg_tol=args.get("ref_bg_tol", bg_tol_default),
        bg_color=args.get("ref_bg_color"))
    return model_mask, ref_mask


def _union_component_mask(comps, size, ImageChops, _comp_mask):
    m = _comp_mask(comps[0], size)
    for extra in comps[1:]:
        m = ImageChops.lighter(m, _comp_mask(extra, size))
    return m


def _align_model_to_ref(args, model_crop_mask, ref_size, rx0, ry0, rw, rh,
                        mw, mh, Image, _fail):
    fit = str(args.get("fit", "stretch")).strip().lower()
    aligned = Image.new("L", ref_size, 0)
    if fit in ("stretch", "bbox"):
        resized = model_crop_mask.resize((rw, rh), Image.Resampling.NEAREST)
        aligned.paste(resized, (rx0, ry0))
        scale_x, scale_y = float(rw) / mw, float(rh) / mh
    elif fit in ("contain", "cover"):
        sx, sy = float(rw) / mw, float(rh) / mh
        s = min(sx, sy) if fit == "contain" else max(sx, sy)
        nw, nh = max(1, int(round(mw * s))), max(1, int(round(mh * s)))
        resized = model_crop_mask.resize((nw, nh), Image.Resampling.NEAREST)
        px = rx0 + (rw - nw) // 2
        py = ry0 + (rh - nh) // 2
        aligned.paste(resized, (px, py))
        scale_x = scale_y = s
    else:
        _fail("BAD_REQUEST", "fit 只能是 stretch / contain / cover，收到 %r" % (fit,))
    return aligned, scale_x, scale_y, fit


def _build_comparison_panels(ref_obj, aligned, fit, Image, ImageChops):
    """生成三栏（参考 / 模型 / 叠图）所需的 RGB 面板。"""
    size = ref_obj.size
    ref_only = ImageChops.multiply(ref_obj, ImageChops.invert(aligned)).point(
        lambda v: 255 if v > 127 else 0)
    model_only = ImageChops.multiply(aligned, ImageChops.invert(ref_obj)).point(
        lambda v: 255 if v > 127 else 0)
    both = ImageChops.multiply(ref_obj, aligned).point(lambda v: 255 if v > 127 else 0)

    panel_ref = Image.merge("RGB", (ref_obj, ref_obj, ref_obj))
    panel_model = Image.merge("RGB", (aligned, aligned, aligned))

    def chan(mask, val):
        return mask.point(lambda v: val if v > 127 else 0)

    def base_color(extra=18):
        return Image.new("L", size, extra)

    r_ch = ImageChops.add(base_color(18), chan(both, 240))
    r_ch = ImageChops.lighter(r_ch, chan(ref_only, 225))
    r_ch = ImageChops.lighter(r_ch, chan(model_only, 55))
    g_ch = ImageChops.add(base_color(18), chan(both, 220))
    g_ch = ImageChops.lighter(g_ch, chan(ref_only, 60))
    g_ch = ImageChops.lighter(g_ch, chan(model_only, 200))
    b_ch = ImageChops.add(base_color(22), chan(both, 60))
    b_ch = ImageChops.lighter(b_ch, chan(ref_only, 60))
    b_ch = ImageChops.lighter(b_ch, chan(model_only, 110))
    panel_overlay = Image.merge("RGB", (r_ch, g_ch, b_ch))
    return [
        (panel_ref, "参考轮廓 ref"),
        (panel_model, "模型对齐 model（fit=%s）" % fit),
        (panel_overlay, "叠图：黄=重合  红=仅参考  绿=仅模型"),
    ]


def _overlay_title(args, metrics, aspect_diff_pct):
    iou_txt = "%.4f" % metrics["iou"] if metrics["iou"] is not None else "n/a"
    dice_txt = "%.4f" % metrics["dice"] if metrics["dice"] is not None else "n/a"
    prefix = str(args.get("title") or "").strip()
    return "%sref_overlay · IoU %s · Dice %s · 比例差 %.2f%%" % (
        (prefix + " · ") if prefix else "", iou_txt, dice_txt,
        aspect_diff_pct if aspect_diff_pct is not None else 0.0)


def _overlay_footer(metrics, mw, mh, rw, rh, aspect_model, aspect_ref,
                    scale_x, scale_y):
    return ("model bbox %dx%d  aspect %.3f  |  ref bbox %dx%d  aspect %.3f  |  "
            "precision %s  recall %s  |  scale %.3fx/%.3fy") % (
        mw, mh, aspect_model, rw, rh, aspect_ref,
        ("%.4f" % metrics["precision"]) if metrics["precision"] is not None else "n/a",
        ("%.4f" % metrics["recall"]) if metrics["recall"] is not None else "n/a",
        scale_x, scale_y)


def _draw_comparison_board(args, panels, metrics, mw, mh, rw, rh,
                           aspect_model, aspect_ref, aspect_diff_pct,
                           scale_x, scale_y, out_path, Image, ImageDraw, _font):
    cell_w, cell_h, gap = 520, 540, 18
    top, bottom, margin = 56, 44, 18
    W = margin * 2 + cell_w * 3 + gap * 2
    H = top + cell_h + bottom
    board = Image.new("RGB", (W, H), (13, 15, 20))
    draw = ImageDraw.Draw(board)
    f_title = _font(22, bold=True)
    f_sub = _font(15)
    f_small = _font(13)
    title = _overlay_title(args, metrics, aspect_diff_pct)
    if f_title:
        draw.text((margin, 14), title, font=f_title, fill=(240, 244, 250))
    for i, (im, label) in enumerate(panels):
        x = margin + i * (cell_w + gap)
        y = top
        draw.rectangle([x, y, x + cell_w, y + cell_h],
                       fill=(24, 27, 34), outline=(56, 62, 74), width=1)
        if f_sub:
            draw.text((x + 10, y + 8), label, font=f_sub, fill=(185, 194, 210))
        thumb = im.copy()
        thumb.thumbnail((cell_w - 16, cell_h - 54), Image.Resampling.LANCZOS)
        px = x + (cell_w - thumb.width) // 2
        py = y + 38 + (cell_h - 46 - thumb.height) // 2
        board.paste(thumb, (px, py))
        draw.rectangle([px, py, px + thumb.width, py + thumb.height],
                       outline=(70, 78, 92), width=1)
    foot = _overlay_footer(
        metrics, mw, mh, rw, rh, aspect_model, aspect_ref, scale_x, scale_y)
    if f_small:
        draw.text((margin, top + cell_h + 14), foot, font=f_small, fill=(135, 145, 162))
    board.save(out_path, "PNG")


def _build_overlay_report(out_path, metrics, mb, rb, mw, mh, rw, rh,
                          aspect_model, aspect_ref, aspect_diff_pct,
                          scale_x, scale_y, fit, model_im, ref_im,
                          model_src, ref_src, _round4):
    return {
        "out": out_path,
        "iou": _round4(metrics["iou"]),
        "dice": _round4(metrics["dice"]),
        "precision": _round4(metrics["precision"]),
        "recall": _round4(metrics["recall"]),
        "area_ref_px": metrics["area_ref"],
        "area_model_px": metrics["area_model"],
        "intersection_px": metrics["inter"],
        "union_px": metrics["union"],
        "area_ratio": _round4(metrics["area_ratio"]),
        "model_bbox_px": [int(v) for v in mb],
        "ref_bbox_px": [int(v) for v in rb],
        "model_bbox_size_px": [int(mw), int(mh)],
        "ref_bbox_size_px": [int(rw), int(rh)],
        "aspect_model": round(aspect_model, 4),
        "aspect_ref": round(aspect_ref, 4),
        "aspect_diff_pct": _round4(aspect_diff_pct),
        "scale_x": round(scale_x, 4),
        "scale_y": round(scale_y, 4),
        "scale_aniso_pct": round(abs(scale_x / scale_y - 1.0) * 100.0, 3) if scale_y else None,
        "fit": fit,
        "model_size": list(model_im.size),
        "ref_size": list(ref_im.size),
        "model_source_size": model_src,
        "ref_source_size": ref_src,
    }


def _write_overlay_report(report, report_path):
    if not report_path:
        return report
    import json
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    report["report_out"] = report_path
    return report


def run(args, *,
        _as_path, _build_mask, _clip_iou, _comp_mask, _crop_box, _fail, _fit_down, _font,
        _int, _load_rgb, _pil, _round4, _select_components,):
    """ref_overlay 主体；依赖由 ops_ref.py 入口注入以保持测试接缝。"""
    Image, ImageChops, ImageDraw, _, _ = _pil()
    model_path, ref_path, out_path, report_path = _resolve_overlay_paths(args, _as_path)
    model_im, model_src, ref_im, ref_src = _load_overlay_pair(
        args, model_path, ref_path, _load_rgb, _crop_box, _fit_down, _int)
    model_mask, ref_mask = _build_overlay_masks(args, model_im, ref_im, _build_mask)

    min_area = max(1, _int(args.get("min_area", 64), 64, "min_area"))
    conn = _int(args.get("connectivity", 4), 4, "connectivity")
    model_keep = args.get("model_keep", args.get("keep", "largest"))
    ref_keep = args.get("ref_keep", args.get("keep", "largest"))

    model_comps = _select_components(model_mask, keep=model_keep, min_area=min_area,
                                     connectivity=conn)
    ref_comps = _select_components(ref_mask, keep=ref_keep, min_area=min_area,
                                   connectivity=conn)
    model_obj = _union_component_mask(model_comps, model_mask.size, ImageChops, _comp_mask)
    ref_obj = _union_component_mask(ref_comps, ref_mask.size, ImageChops, _comp_mask)

    mb = model_obj.getbbox()
    rb = ref_obj.getbbox()
    if not mb or not rb:
        _fail("NO_FOREGROUND", "模型或参考图没有可用轮廓，检查阈值/背景容忍度")
    mx0, my0, mx1, my1 = mb
    rx0, ry0, rx1, ry1 = rb
    mw, mh = mx1 - mx0, my1 - my0
    rw, rh = rx1 - rx0, ry1 - ry0
    model_crop_mask = model_obj.crop((mx0, my0, mx1, my1))
    aligned, scale_x, scale_y, fit = _align_model_to_ref(
        args, model_crop_mask, ref_obj.size, rx0, ry0, rw, rh, mw, mh, Image, _fail)

    metrics = _clip_iou(ref_obj, aligned)
    aspect_ref = float(rw) / float(rh)
    aspect_model = float(mw) / float(mh)
    aspect_diff_pct = abs(aspect_model - aspect_ref) / aspect_ref * 100.0 if aspect_ref > 0 else None

    # ---- 三栏对照板 ----
    panels = _build_comparison_panels(ref_obj, aligned, fit, Image, ImageChops)
    _draw_comparison_board(
        args, panels, metrics, mw, mh, rw, rh,
        aspect_model, aspect_ref, aspect_diff_pct, scale_x, scale_y,
        out_path, Image, ImageDraw, _font)

    report = _build_overlay_report(
        out_path, metrics, mb, rb, mw, mh, rw, rh,
        aspect_model, aspect_ref, aspect_diff_pct, scale_x, scale_y, fit,
        model_im, ref_im, model_src, ref_src, _round4)
    return _write_overlay_report(report, report_path)
