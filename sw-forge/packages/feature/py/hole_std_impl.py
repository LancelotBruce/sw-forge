# -*- coding: utf-8 -*-
"""hole_std 编排实现（从 ops_hole_std.py 拆出，保持入口与行为不变）。"""


def _hole_positions(args, _pt3, sw_com):
    """归一化孔位点列表；未给 face_point_mm 时取孔位形心。"""
    raw_positions = args.get("positions") or []
    if isinstance(raw_positions, (list, tuple)) and raw_positions and \
            not isinstance(raw_positions[0], (list, tuple)):
        raw_positions = [raw_positions]
    if not raw_positions:
        raise sw_com.SwError("BAD_REQUEST：positions 至少给 1 个点 [x, y, z] mm")
    positions = [_pt3(p, "positions[%d]" % i) for i, p in enumerate(raw_positions)]
    face_point = args.get("face_point_mm")
    if face_point is None:
        # 没给就打 positions 的形心所在的那张面（通常就是孔所在平面）
        face_point = [
            sum(p[0] for p in positions) / len(positions),
            sum(p[1] for p in positions) / len(positions),
            sum(p[2] for p in positions) / len(positions),
        ]
    return positions, _pt3(face_point, "face_point_mm"), args.get("face_normal") or None


def _counterbore_cut(doc, face_point, normal, positions, kind, standard, size,
                     cb_d, cb_h, cs_angle, auto_dim, *, _auto_dim_circles,
                     _rename, _sketch_circles_on_face, sw_com):
    """切沉孔/锥沉孔并返回 (特征回执, 是否锥沉, 直径标注, 特征名, 草图名)。"""
    is_cs = kind == "countersink"
    sk2 = _sketch_circles_on_face(doc, face_point, normal, positions, cb_d)
    std_tag = standard.replace("/", "")
    if is_cs:
        cut2_label = "Ø%g锥沉%g°深%g-%s-%s" % (cb_d, cs_angle, cb_h, std_tag, size)
    else:
        cut2_label = "Ø%g沉孔深%g-%s-%s" % (cb_d, cb_h, std_tag, size)
    # 锥形沉孔：拔模角=总锥角的一半（90°→45°），顶面大圆向下收窄到通孔。
    draft = (cs_angle / 2.0) if is_cs else 0.0
    cut2 = sw_com.extrude(doc, sk2["name"], depth_mm=cb_h, end="blind",
                          cut=True, draft_deg=draft)
    renamed2 = _rename(doc, cut2.get("name"), cut2_label)
    cut2_name = cut2_label if renamed2 else cut2.get("name")
    sk2_name = sk2["name"]
    dim2 = _auto_dim_circles(doc, sk2_name, cb_d, kind) if auto_dim else None
    feat2 = {"role": kind, "name": cut2_name, "sketch": sk2_name,
             "diameter_mm": cb_d, "depth_mm": cb_h, "end": "blind",
             "draft_deg": draft, "dimension": dim2}
    if is_cs:
        feat2["angle_deg"] = cs_angle
    return feat2, is_cs, dim2, cut2_name, sk2_name


def _counterbore_ring(kind, cb_d, through_d, cb_h, math):
    """沉孔相对通孔的单孔额外切除体积（柱形=圆环柱；锥形=锥台减圆柱）。"""
    if kind == "countersink":
        R, r = cb_d / 2.0, through_d / 2.0
        return (math.pi * cb_h / 3.0 * (R * R + R * r + r * r)
                - math.pi * r * r * cb_h)
    if kind == "counterbore":
        return math.pi * ((cb_d / 2.0) ** 2 - (through_d / 2.0) ** 2) * cb_h
    return 0.0


def run(args, *,
        _auto_dim_circles, _pt3, _rename, _resolve, _sketch_circles_on_face, _sw,
        _target_doc, log, math, sw_com,
    ):
    """hole_std 主体；依赖由 ops_hole_std.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    kind, standard, size, fit, through_d, cb_d, cb_h, spec, cs_angle = _resolve(args)
    # 孔草图默认补直径驱动尺寸（工程图可直接导入 Ø）；autoDimension=false 关闭。
    auto_dim = bool(args.get("autoDimension", True))
    positions, face_point, normal = _hole_positions(args, _pt3, sw_com)

    # ---- 第一步：所有通孔圆同一张草图，一次 through_all
    sk1 = _sketch_circles_on_face(doc, face_point, normal, positions, through_d)
    cut1_label = "Ø%g通孔-%s-%s" % (through_d, standard.replace("/", ""), size)
    cut1 = sw_com.extrude(doc, sk1["name"], depth_mm=10.0, end="through_all", cut=True)
    renamed1 = _rename(doc, cut1.get("name"), cut1_label)
    cut1_name = cut1_label if renamed1 else cut1.get("name")
    dim1 = _auto_dim_circles(doc, sk1["name"], through_d, "through") if auto_dim else None
    log("hole_std 通孔：%s 个 Ø%.2f，特征 %s，直径标注 %s"
        % (len(positions), through_d, cut1_name,
           "ok" if (dim1 and dim1.get("ok")) else "skip/fail"))

    features = [{"role": "through", "name": cut1_name, "sketch": sk1["name"],
                 "diameter_mm": through_d, "end": "through_all",
                 "dimension": dim1}]
    holes = [{
        "id": "H%d" % (i + 1),
        "position_mm": p,
        "diameter_mm": through_d,
        "depth_mm": None,          # through_all：深度由板厚决定
        "end": "through_all",
    } for i, p in enumerate(positions)]

    # ---- 第二步：沉孔圆单独一张草图，一次定深（counterbore 直壁 / countersink 锥壁）
    dim2 = None
    if kind in ("counterbore", "countersink"):
        feat2, is_cs, dim2, cut2_name, _sk2_name = _counterbore_cut(
            doc, face_point, normal, positions, kind, standard, size,
            cb_d, cb_h, cs_angle, auto_dim,
            _auto_dim_circles=_auto_dim_circles,
            _rename=_rename,
            _sketch_circles_on_face=_sketch_circles_on_face,
            sw_com=sw_com,
        )
        features.append(feat2)
        for h in holes:
            h["cb_diameter_mm"] = cb_d
            h["cb_depth_mm"] = cb_h
            if is_cs:
                h["cs_angle_deg"] = cs_angle
        log("hole_std %s：%s 个 Ø%.2f 深 %.2f%s，特征 %s"
            % ("锥沉孔" if is_cs else "沉孔", len(positions), cb_d, cb_h,
               (" 锥角%g°" % cs_angle) if is_cs else "", cut2_name))

    ring = _counterbore_ring(kind, cb_d, through_d, cb_h, math)
    return {
        "ok": True,
        "op": "hole_std",
        "type": kind,
        "standard": standard,
        "size": size,
        "fit": fit,
        "throughDiaMm": through_d,
        "cbDiaMm": cb_d if kind in ("counterbore", "countersink") else None,
        "cbDepthMm": cb_h if kind in ("counterbore", "countersink") else None,
        "csAngleDeg": cs_angle,
        "head": {"dk_mm": spec.get("dk", spec.get("dk_theory")), "k_mm": spec.get("k")},
        "count": len(positions),
        "features": features,
        "dimensions": [d for d in (dim1, dim2) if d],
        "autoDimension": auto_dim,
        "cutFeatureCount": len(features),
        "holes": holes,
        # 可直接塞给 dfm_review 的 holes 入参（补 holesAuto 的短板）
        "dfmHoles": [{"id": h["id"], "diameter_mm": h["diameter_mm"],
                      "depth_mm": h["depth_mm"]} for h in holes],
        # 沉孔相对通孔的单孔额外切除体积（柱形=圆环柱；锥形=锥台减圆柱）
        "counterboreRingMm3Each": ring,
        "countersinkConeMm3Each": ring if kind == "countersink" else 0.0,
        "message": "%s %s(%s)：%d 个孔，通孔 Ø%.2f%s，切除特征 %d 个"
                   % (standard, size, fit, len(positions), through_d,
                      ("，沉孔 Ø%.2f 深 %.2f" % (cb_d, cb_h)) if kind == "counterbore"
                      else (("，锥沉孔 Ø%.2f %g° 深 %.2f" % (cb_d, cs_angle, cb_h))
                            if kind == "countersink" else ""),
                      len(features)),
    }
