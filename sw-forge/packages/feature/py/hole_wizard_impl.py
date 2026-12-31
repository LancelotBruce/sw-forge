# -*- coding: utf-8 -*-
"""hole_wizard 编排实现（从 ops_hole_wizard.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        DEFAULT_STANDARD_INDEX, GB_FASTENERS, GB_STANDARD_NAME, VERIFY_RATIO,
        _expected_volume_mm3, _geometry_fallback, _hole_thicknesses_mm,
        _nearest_face_planarity_mm, _parse_positions, _pt3, _resolve, _resolve_face_normal,
        _sw, _target_doc, _wizard_attempt, log, sw_com,):
    """hole_wizard 主体；依赖由 ops_hole_wizard.py 入口注入以保持测试接缝。"""
    doc = _target_doc(_sw(args), args)
    cfg = _resolve(args)

    raw = args.get("positions")
    positions = _parse_positions(raw)
    count = len(positions)

    face_point = args.get("face_point_mm")
    if face_point is None:
        face_point = [sum(p[i] for p in positions) / count for i in range(3)]
    face_point = _pt3(face_point, "face_point_mm")
    normal, normal_alias = _resolve_face_normal(args)
    # 2026-12-28：非平面面写前预检，直接给出可执行的替代路线，不等到 InsertSketch 含糊失败。
    # 先按真实最近点判断（圆柱内壁点 + 同法向端平面共存时，_sketch_face_core 会误挑端平面）。
    nearest = _nearest_face_planarity_mm(doc, face_point)
    if nearest and nearest.get("planar") is False and nearest.get("distanceMm", 1e9) <= 0.5:
        cp = nearest.get("closestPointMm") or face_point
        raise sw_com.SwError(
            "NON_PLANAR_FACE：hole_wizard 当前仅支持平面面，不能用圆柱/圆角等非平面面直接打孔；"
            "最近面不是平面（距点 %.3g mm，最近点 [%.3g, %.3g, %.3g] mm）。"
            "可改用辅助面（plane：parallel_to + through_mm 或实体面偏移）加圆草图，"
            "再用 cut 切除（仅普通孔/沉孔可等效，tap/pipetap 螺纹仍需平面面）。"
            % (nearest.get("distanceMm", 0.0), cp[0], cp[1], cp[2]))
    try:
        core = getattr(sw_com, "_sketch_face_core", None)
        if callable(core):
            core(doc, face_point, normal)
    except Exception as exc:  # noqa: BLE001
        _msg = str(exc)
        if "都不是平面" in _msg:
            raise sw_com.SwError(
                "NON_PLANAR_FACE：hole_wizard 当前仅支持平面面，不能用圆柱/圆角等非平面面直接打孔；"
                "可改用辅助面（plane：parallel_to + through_mm 或实体面偏移）加圆草图，"
                "再用 cut 切除（仅普通孔/沉孔可等效，tap/pipetap 螺纹仍需平面面）。"
                "原始提示：%s" % _msg) from exc

    allow_fallback = bool(args.get("fallback", cfg["kind"] not in ("tap", "pipetap")))
    force_geometry = bool(args.get("force_geometry", False))
    if force_geometry and cfg["kind"] in ("tap", "pipetap"):
        raise sw_com.SwError(
            "BAD_REQUEST：type=%s 只能走 Toolbox 螺纹孔特征，不支持 force_geometry 普通切除"
            % cfg["kind"])

    notes = []
    if normal_alias:
        notes.append("face_normal_mm 已按兼容别名处理；请改用标准字段 face_normal")
    thicknesses = _hole_thicknesses_mm(doc, positions, face_point, normal)
    thickness = max([t for t in thicknesses if t is not None], default=None)
    # 通孔螺纹：HoleWizard5 顶层 Depth 传料厚（或调用方 depth_mm）；盲孔用底孔深度。
    cfg["call_depth_mm"] = (cfg["depth_mm"] if cfg["depth_mm"] > 0
                            else (thickness if thickness else 0.0))
    if cfg["kind"] in ("tap", "pipetap") and cfg.get("thread_depth_auto"):
        if cfg["end"] == "through":
            if cfg["call_depth_mm"] > 0:
                cfg["thread_depth_mm"] = cfg["call_depth_mm"]
                notes.append("thread_depth_mm 未给/为 0，已按 depth_mm（%g mm）处理"
                             % cfg["thread_depth_mm"])
            else:
                raise sw_com.SwError(
                    "BAD_REQUEST：end=through 的 %s 未给 thread_depth_mm，且 depth_mm=0、"
                    "实测料厚也读不到；请显式给 depth_mm 或 thread_depth_mm（mm）"
                    % cfg["kind"])
    if thicknesses:
        expected = 0.0
        why_not = None
        for t_mm in thicknesses:
            part, why = _expected_volume_mm3(cfg, t_mm, 1)
            if part is None:
                expected, why_not = None, why
                break
            expected += part
    else:
        expected, why_not = _expected_volume_mm3(cfg, None, count)

    engine = "toolbox-wizard"
    feature = None
    dV = None
    thread_props = {}
    sk_name = None
    verify = {"ok": None, "expectedMm3": expected, "reason": why_not,
              "thicknessMm": thicknesses, "ratioBand": list(VERIFY_RATIO)}

    def _judge(delta):
        if delta is None:
            return False, "读不到体积增量"
        if expected:
            ratio = abs(delta) / expected
            verify["ratio"] = round(ratio, 3)
            ok = VERIFY_RATIO[0] <= ratio <= VERIFY_RATIO[1]
            return ok, ("实测 %.1f mm³ ÷ 解析 %.1f mm³ = %.2f 倍（可接受 %.1f–%.1f 倍）"
                        % (abs(delta), expected, ratio, VERIFY_RATIO[0], VERIFY_RATIO[1]))
        # 松校验：必须真切掉材料，且不能吃掉大半个零件
        box = sw_com.part_box_mm(doc) or {}
        size = box.get("size_mm") or [0, 0, 0]
        plate_vol = size[0] * size[1] * size[2] if all(size) else None
        if delta >= 0:
            return False, "体积没减少（没切到材料）"
        if plate_vol and abs(delta) > 0.6 * plate_vol:
            return False, "切掉了零件 %.0f%%，明显失控" % (abs(delta) / plate_vol * 100.0)
        return True, "松校验通过（无解析值，只查了方向与量级）"

    cuts = []
    # 2026-12-22：五类孔的全部端条件都走真向导（盲孔/两侧贯通靠 _hole_values 的 118° 钻尖角）；
    # 校验不过仍按 fallback 回落几何等效。
    if force_geometry:
        engine = "geometry-forced"
        res = _geometry_fallback(doc, cfg, positions, face_point, normal)
        cuts = res["cuts"]
        dV = res["dV"]
        notes.append("force_geometry=true：没碰 Toolbox，直接几何等效")
    else:
        created = []
        feat_name = None
        sk_name = None
        try:
            feat_name, dV, thread_props, sk_name = _wizard_attempt(
                doc, cfg, positions, face_point, normal, created)
            verify["ok"], verify["message"] = _judge(dV)
        except Exception as exc:  # noqa: BLE001
            verify["ok"] = False
            verify["message"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
            log("hole_wizard 向导尝试失败：%s" % verify["message"])

        if verify["ok"]:
            cuts = [{"role": "wizard", "name": feat_name}]
        else:
            # 向导不可信：把这次建的东西删干净，别在树里留错几何
            if created:
                removed = sw_com.rollback(doc, created)
                notes.append("已撤销向导半成品：%s"
                             % ("、".join(removed) if removed else "（回读确认没删掉，需人工检查）"))
            if not allow_fallback:
                raise sw_com.SwError(
                    "WIZARD_VERIFY_FAILED：向导建出的几何与 GB 解析值不符（%s），"
                    "fallback=false 所以没有回落。建议改用 sw_feat_hole_std。"
                    % verify["message"])
            engine = "geometry-fallback"
            res = _geometry_fallback(doc, cfg, positions, face_point, normal)
            cuts = res["cuts"]
            dV = res["dV"]
            notes.append("向导结果未通过自校验（%s），已回落几何等效" % verify["message"])

    feature = cuts[0]["name"] if cuts else None

    verify["finalVolumeDeltaMm3"] = dV
    if expected and dV is not None:
        if engine == "toolbox-wizard":
            # 向导用 Toolbox 自己的 GB 表，和本表不是一套数，只报倍数不报"误差"
            verify["finalRatio"] = round(abs(dV) / expected, 3)
        else:
            verify["finalErrorPct"] = round(abs(dV + expected) / expected * 100.0, 2)

    size_txt = cfg["size"] or "自定"
    return {
        "ok": True,
        "op": "hole_wizard",
        "engine": engine,
        "type": cfg["kind"],
        "size": size_txt,
        "fit": cfg["fit"],
        "standard": "%s（索引 %d）" % (GB_STANDARD_NAME, DEFAULT_STANDARD_INDEX),
        "fastener": cfg["fastener"],
        "fastenerName": (GB_FASTENERS.get(cfg["kind"]) or {}).get(cfg["fastener"], "未登记"),
        "end": cfg["end"],
        "depthMm": cfg["depth_mm"] if cfg["end"] == "blind" else None,
        "threadDepthMm": cfg["thread_depth_mm"] if cfg["kind"] in ("tap", "pipetap") else None,
        "tapDrillDiaMm": (cfg["through_d"] if cfg["kind"] in ("tap", "pipetap") else None),
        "threadProps": thread_props or None,
        "count": count,
        "positions": positions,
        "feature": feature,
        "features": cuts,
        "sketch": sk_name,
        "created": [x for x in (sk_name, feature) if x],
        "throughDiaMm": cfg["through_d"],
        "cbDiaMm": cfg["cb_d"] if cfg["kind"] in ("counterbore", "countersink") else None,
        "cbDepthMm": cfg["cb_h"] if cfg["kind"] in ("counterbore", "countersink") else None,
        "csAngleDeg": cfg["cs_angle"] if cfg["kind"] == "countersink" else None,
        "volumeDeltaMm3": round(dV, 3) if dV is not None else None,
        "verify": verify,
        "notes": notes,
        "message": "%s %s：%d 个孔，引擎=%s，切除 %s mm³"
                   % ("异型孔向导" if engine == "toolbox-wizard" else "几何等效回落",
                      size_txt, count, engine,
                      ("%.1f" % dV) if dV is not None else "?"),
    }
