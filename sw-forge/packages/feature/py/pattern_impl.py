# -*- coding: utf-8 -*-
"""feat_pattern 线性/圆周阵列编排（从 ops_feature 拆出，保持 op 入口与行为不变）。"""

import math
import time

MM = 0.001  # 米→毫米换算（与 ops_feature 保持一致）


def _find_seed(doc, seed_name, *, sw_com, find_feature, seed_not_found):
    """解析种子特征；优先用最后添加特征快速路径，失败再回退全树查找。"""
    seed = None
    if not seed_name:
        return seed
    # 快速路径：种子就是最后一个特征时别读树（`_find_feature` 读树实测 81 s，
    # 是"刚建完特征就阵列"的典型场景）。读失败再退回全树查找。
    try:
        last = sw_com._value(doc.Extension, "GetLastFeatureAdded")
        if last is not None and str(sw_com._value(last, "Name")) == seed_name:
            seed = last
    except Exception:  # noqa: BLE001
        seed = None
    if seed is None:
        seed = find_feature(doc, seed_name)
    if seed is None:
        raise seed_not_found(doc, seed_name)
    return seed


def _linear_axis_index(args):
    """把 axis（x/y/z 或三分量向量）折成主轴索引 0/1/2。"""
    axis_arg = args.get("axis", "x")
    if isinstance(axis_arg, (list, tuple)) and len(axis_arg) == 3:
        comps = [abs(float(v)) for v in axis_arg]
        return comps.index(max(comps))
    return {"x": 0, "y": 1, "z": 2}.get(str(axis_arg).strip().lower(), 0)


def _find_linear_direction_edge(doc, axis_idx, *, sw_com, sw_error):
    """按主轴方向从实体边里找跨度 >5 mm 的直边，优先靠近原点且端点正向的边。"""
    others = [i for i in (0, 1, 2) if i != axis_idx]
    candidates = []
    bodies = sw_com._value(doc, "GetBodies2", 0, False) or []
    for body in bodies:
        for edge in (sw_com._value(body, "GetEdges") or []):
            try:
                a = list(sw_com._value(sw_com._value(edge, "GetStartVertex"), "GetPoint") or [])
                b = list(sw_com._value(sw_com._value(edge, "GetEndVertex"), "GetPoint") or [])
                if len(a) < 3 or len(b) < 3:
                    continue
                a = [v / MM for v in a[:3]]
                b = [v / MM for v in b[:3]]
                if (abs(a[others[0]] - b[others[0]]) < 0.01
                        and abs(a[others[1]] - b[others[1]]) < 0.01
                        and abs(a[axis_idx] - b[axis_idx]) > 5):
                    candidates.append((edge, min(a[axis_idx], b[axis_idx]),
                                       max(a[axis_idx], b[axis_idx])))
            except Exception:  # noqa: BLE001
                continue
    # 优先选起点最靠近原点的一条边，让默认阵列落在实体内。
    candidates.sort(key=lambda item: item[1])
    direction_edge = None
    for edge, _low, _high in candidates:
        # 边的顶点顺序决定方向；若两条端点顺序反了，flip 交给调用方控制。
        a = list(sw_com._value(sw_com._value(edge, "GetStartVertex"), "GetPoint") or [])
        b = list(sw_com._value(sw_com._value(edge, "GetEndVertex"), "GetPoint") or [])
        if len(a) >= 3 and len(b) >= 3 and a[axis_idx] <= b[axis_idx]:  # 正方向
            direction_edge = edge
            break
    if direction_edge is None and candidates:
        direction_edge = candidates[0][0]  # 退而求其次，用 flip 控制方向
    if direction_edge is None:
        raise sw_error(
            "PATTERN_FAILED：找不到沿 %s 方向、跨度 >5 mm 的直边；"
            "换 axis，或先在件上留一条该方向的直边" % "xyz"[axis_idx]
        )
    return direction_edge


def _run_linear(args, doc, seed, seed_name, *, sw_com, need, clear_selection,
                reacquire_direction_edge, read_pattern_instances):
    """执行线性阵列并组装回执。"""
    count1 = int(need(args, "count"))
    spacing1 = float(need(args, "spacing_mm")) * MM
    flip1 = bool(args.get("flip", False))
    geometry_pattern = bool(args.get("geometry_pattern", False))
    # Q4（2026-12-21）：direction_name 已废弃，仅兼容旧调用不报错；
    # 线性方向只认 axis（x/y/z/向量），不再把该参数传给 FeatureLinearPattern4。
    dname1 = ""
    if seed is None:
        raise sw_com.SwError("PATTERN_FAILED：线性阵列需要 feature 指定种子特征")
    # 本机 SW2024 实测（2026-12-08）：线性阵列必须同时选中
    #   母特征（mark=4）+ 一条直边当方向（mark=1，append=True），
    #   只选母特征 FeatureLinearPattern4 返回 None。
    #   方向由 edge.Select2(True,1) 几何选择，无需 CreateSelectData
    #   （本机 SelectionManager.CreateSelectData 报 -2147352573 找不到成员）。
    #
    # 顺序很重要（2026-12-10 金样本 G11 逼出来的）：**先枚举边，再选种子**。
    # 反过来（先 Select2 选种子，再 GetBodies2/GetEdges）会命中"选完对象再读树"
    # 的阻塞，实测 3 孔阵列一路拖到 288 s；调换后枚举 14 条边 0.18 s、阵列调用 0.24 s。
    axis_idx = _linear_axis_index(args)
    direction_edge = _find_linear_direction_edge(
        doc, axis_idx, sw_com=sw_com, sw_error=sw_com.SwError)
    # 边枚举已完成，现在才动选择集（见上面的顺序说明）。
    clear_selection(doc)
    if not bool(seed.Select2(False, 4)):
        raise sw_com.SwError("SELECT_FAILED：选不中种子特征 %s" % seed_name)
    # T59（2026-12-29）：T13 夹具全量跑实测——选完种子后，先前枚举缓存的
    # IEdge 偶发失效，`Select2` 回 False 就抛 SELECT_FAILED（同一几何单独跑却
    # 通过）。故首次失败不直接报错，先按持久引用/端点坐标重取真实边再选。
    edge_source = "cached"
    if not bool(direction_edge.Select2(True, 1)):  # mark=1, append
        fresh, source = reacquire_direction_edge(doc, direction_edge)
        if fresh is None or source is None:
            raise sw_com.SwError(
                "SELECT_FAILED：选不中方向直边（缓存边、持久引用重取、端点坐标重枚举三条路都失败）"
            )
        direction_edge, edge_source = fresh, source
    # FeatureLinearPattern4(20 参)
    result = doc.FeatureManager.FeatureLinearPattern4(
        count1, spacing1,
        1, 0.0,          # Num2, Spacing2（单向阵列不设第二方向）
        flip1, False,    # FlipDir1, FlipDir2
        dname1, "",      # DName1, DName2
        geometry_pattern, False,  # GeometryPattern, VaryInstance
        False, False,    # HasOffset1, HasOffset2
        False, False,    # CtrlByNum1, CtrlByNum2
        False, False,    # FromCentroid1, FromCentroid2
        0.0, 0.0,        # RevOffset1, RevOffset2
        0.0, 0.0,        # Offset1, Offset2
    )
    if result is None:
        raise sw_com.SwError("PATTERN_FAILED：FeatureLinearPattern4 返回空")
    inst_info = read_pattern_instances(result, count1)
    return {
        "ok": True,
        "op": "pattern_linear",
        "count": count1,
        "spacing_mm": spacing1 / MM,
        # T59：cached=一次选中；persist/reenum=缓存边失效后重取成功（可观测证据）
        "directionEdgeSource": edge_source,
        "instances": inst_info.get("instances"),
        "instancesVerified": bool(inst_info.get("instancesVerified")),
        "instancesSource": inst_info.get("instancesSource"),
        "instancesReadback": inst_info.get("instancesReadback"),
        "instancesReadErrors": inst_info.get("instancesReadErrors"),
        "message": "线性阵列 %d 份，间距 %s mm%s" % (
            count1, spacing1 / MM,
            "（已回读实例数）" if inst_info.get("instancesVerified") else "（份数未实测）"),
    }


def _circular_angles(args, *, need):
    """解析圆周阵列份数、等分与总角度/每份角度。"""
    count = int(need(args, "count"))
    equal_spacing = bool(args.get("equal_spacing", True))
    # 2026-12-09 修（齿轮阵列静默失败）：FeatureCircularPattern4 的 Angle 参数是
    # **总角度**，不是每份角度。40 份传 9° 会让 40 个实例全挤在 9° 扇形里，
    # 而 SW 认为这合法（rebuild 无错、特征树无错），只在体积上露馅。
    # 现在口径分开：
    #   total_angle_deg 给了 → 按总角度原样用；
    #   没给 → spacing_mm 当"每份角度"，总角度 = 每份 × count；
    #   equal_spacing=false（不等分）→ 传的就是每份角度，不再乘。
    if args.get("total_angle_deg") is not None:
        total_angle = float(args["total_angle_deg"])
        angle_deg = total_angle / float(count)
    else:
        angle_deg = float(need(args, "spacing_mm"))  # 复用 spacing_mm 作为每份角度
        total_angle = angle_deg * float(count)
    pass_angle = angle_deg if not equal_spacing else total_angle
    return count, equal_spacing, angle_deg, total_angle, pass_angle


def _precheck_circular_arc(doc, count, *, sw_com, log):
    """R2 参数预检：拦截每份弧长 <0.3 mm 的必败圆周阵列。"""
    # ── R2 参数预检（2026-12-20）──────────────────────────────────────
    # 失败样本 19 次里 15 次是 Pattern 返回空。其中最贵的一档是 count 与零件
    # 尺寸根本不匹配：每份弧长不足 0.3 mm 时单份截面宽度一定超过弧长，
    # 圆周阵列必然自相交，SW 只会白跑（流水里单次 0.4–61 s）再回空。
    # 只拦这一档"必然不可能"，宁可漏报也不误杀：阈值定在 0.3 mm 且 count ≥ 8。
    try:
        _box = sw_com.part_box_mm(doc)
        if _box and count >= 8:
            _a, _b = sorted(_box["size_mm"])[:2]
            _d = float(max(_a, _b))
            if _d > 0:
                _arc = math.pi * _d / float(count)
                if _arc < 0.3:
                    _maxn = int(math.floor(math.pi * _d / 0.3))
                    raise sw_com.SwError(
                        "PATTERN_PRECONDITION：count=%d 在 Ø%.1f mm 的件上每份弧长只有 "
                        "%.3f mm（< 0.3 mm）。单份截面宽度一定大于弧长，圆周阵列会自相交，"
                        "SW 建不出来。count 建议 ≤ %d（把每份弧长放到 0.3 mm 以上），"
                        "或者改用线性阵列/镜像；要更密的纹路就缩窄单份截面再试。"
                        % (count, _d, _arc, _maxn))
    except sw_com.SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        log("圆周阵列参数预检跳过：%s" % exc)


def _parse_body_pattern_mode(args):
    """解析 body_pattern 开关：True/False/None(auto)。"""
    body_pattern_arg = args.get("body_pattern", "auto")
    if isinstance(body_pattern_arg, str):
        _bm = body_pattern_arg.strip().lower()
        if _bm in ("false", "0", "no", "off", "feature"):
            return False
        if _bm in ("true", "1", "yes", "on", "body"):
            return True
        return None  # auto
    if body_pattern_arg is None:
        return None
    return bool(body_pattern_arg)


def _select_circular_seeds(args, doc, seed, *, sw_com, find_feature, seed_not_found):
    """收集圆周阵列母特征：主 feature + features 列表。"""
    # 2026-12-14：一次阵列多个特征（`features:[名字…]`）。
    # 为什么需要：拔模这类"依附在拉伸面上的修饰特征"单独阵列出不来，
    # 只阵列拉伸母特征又会把拔模留在第 1 份上——实测 3×120° 只加了
    # 2 根未拔模的辐条（体积差正是 2×一个梯形辐条）。SW 侧的做法是把
    # 母特征和它的拔模一起进选择集（都用 mark=4），这里补上这条路。
    seeds = []
    if seed is not None:
        seeds.append(seed)
    for extra in (args.get("features") or []):
        extra = str(extra).strip()
        if not extra:
            continue
        extra_feat = find_feature(doc, extra)
        if extra_feat is None:
            raise seed_not_found(doc, extra)
        seeds.append(extra_feat)
    if not seeds:
        raise sw_com.SwError("PATTERN_FAILED：圆周阵列需要 feature 或 features 指定母特征")
    return seeds


def _resolve_circular_axis(args, doc, *, ensure_ref_axis, sw_com):
    """确定参考轴；没显式轴名时自动创建。"""
    axis_name = args.get("axis") or ""
    axis_created = False
    if not axis_name:
        axis_name, axis_created = ensure_ref_axis(doc)
    if not axis_name:
        raise sw_com.SwError("PATTERN_FAILED：找不到/建不出参考轴，请用 axis 传轴名")
    return axis_name, axis_created


def _circular_body_pattern(args, doc, seed_name, seeds, *, sw_com,
                           unmerged_bodies_for_feature):
    """决定是否按独立实体阵列，返回 (use_body_pattern, body_names)。"""
    _body_mode = _parse_body_pattern_mode(args)
    body_seeds = []
    if len(seeds) == 1 and seed_name and _body_mode is not False:
        body_seeds = unmerged_bodies_for_feature(doc, seed_name)
    if _body_mode is True and not body_seeds:
        raise sw_com.SwError(
            "PATTERN_BODY_NOT_FOUND：body_pattern=true 但没找到只属于 %s 的独立实体；"
            "合并凸台/切除/圆角请改用特征阵列（body_pattern=false 或不传）"
            % seed_name)
    use_body_pattern = bool(body_seeds) if _body_mode is None else bool(_body_mode and body_seeds)
    body_names = []
    if use_body_pattern:
        body_names = [str(sw_com._value(b, "Name") or "") for b in body_seeds]
    return use_body_pattern, body_names


def _cleanup_auto_axis(doc, axis_created, axis_name, *, sw_com, find_feature):
    """本轮自动建的参考轴在阵列失败时回滚，避免遗留 基准轴N。"""
    if not axis_created or not axis_name:
        return {"attempted": False, "removed": False}
    info = {"attempted": True, "removed": False, "axis": axis_name}
    try:
        raw_removed = sw_com.rollback(doc, [axis_name])
        info["rollbackReturned"] = raw_removed
        info["removed"] = find_feature(doc, axis_name) is None
    except Exception as exc:  # noqa: BLE001
        info["error"] = "%s: %s" % (type(exc).__name__, exc)
    return info


def _run_circular(args, doc, seed, seed_name, *, sw_com, need, log,
                  clear_selection, ensure_ref_axis, unmerged_bodies_for_feature,
                  read_pattern_instances, ref_axis_geometry_info,
                  circular_pattern_hint, null_dispatch, find_feature,
                  seed_not_found):
    """执行圆周阵列：预检、选择集、失败重试/回滚与回执组装。"""
    count, equal_spacing, angle_deg, total_angle, pass_angle = _circular_angles(
        args, need=need)
    _precheck_circular_arc(doc, count, sw_com=sw_com, log=log)
    flip = bool(args.get("flip", False))
    geometry_pattern = bool(args.get("geometry_pattern", False))
    # 本机 SW2024 实测（2026-12-08）：圆周阵列必须同时选中
    #   母特征（mark=4）+ 参考轴（mark=1，append），否则 Pattern* 返回 None。
    #   已验证的调用形状：
    #   FeatureCircularPattern4(count, angle_rad, False, "", False, equal_spacing, False)
    # 没显式轴名时从圆柱面 InsertAxis2 造一根参考轴。
    # 顺序：先造轴（_ensure_ref_axis 会清选择集）→ 选母特征 mark=4 → 选轴 mark=1(append)。
    seeds = _select_circular_seeds(
        args, doc, seed, sw_com=sw_com, find_feature=find_feature,
        seed_not_found=seed_not_found)
    axis_name, axis_created = _resolve_circular_axis(
        args, doc, ensure_ref_axis=ensure_ref_axis, sw_com=sw_com)
    # 2026-12-27：独立实体凸台（如 3D18-H04 的眼环）必须走“按实体阵列”
    # （axis mark=1 + body mark=256）；按母特征 mark=4 会建出 0 实例空阵列。
    # body_pattern 默认 auto：只在确实找到只属于 seed 的独立实体时切实体阵列；
    # 合并凸台/切除/圆角等仍走原特征阵列，避免把基体一起复制。
    use_body_pattern, body_names = _circular_body_pattern(
        args, doc, seed_name, seeds, sw_com=sw_com,
        unmerged_bodies_for_feature=unmerged_bodies_for_feature)

    # 2026-12-16（按流水失败率改）：同一组参数"这轮空、下一轮成"在流水里很密——
    # 01:04 与 01:09 两次 count=60 完全同参，一次空一次成；01:11 又空 814 ms。
    # 根因是失败时原本直接 raise、**没清选择集**，下一次带着半套选择进来更容易再空。
    # 现在改成"每次都从干净选择集重来"，失败自动重试 attempts 次（默认 3，
    # args.attempts 可改，夹在 1..5），并把每次耗时写进回包：
    #   秒回（合计 < 6 s）多半是状态/选择集问题；
    #   每次都算几秒才空，更像几何自相交（该减 count / 缩窄截面）。
    def _sel_seeds_and_axis():
        """选母特征(mark=4) + 参考轴(mark=1, append)。返回 (ok, 失败原因)。"""
        clear_selection(doc)
        for idx, one in enumerate(seeds):
            # 第 1 个不追加、其余 append；mark 一律 4（母特征槽位）
            if not bool(one.Select2(idx > 0, 4)):
                return False, ("SELECT_FAILED：选不中母特征 %s"
                               % (seed_name if idx == 0 and seed_name
                                  else str(sw_com._value(one, "Name"))))
        try:
            axis_ok = bool(doc.Extension.SelectByID2(
                axis_name, "AXIS", 0, 0, 0, True, 1, null_dispatch(), 0))  # mark=1, append
        except Exception:  # noqa: BLE001
            axis_ok = False
            axis_feat = find_feature(doc, axis_name)
            if axis_feat is not None:
                axis_ok = bool(axis_feat.Select2(False, 1))
        if not axis_ok:
            return False, "PATTERN_FAILED：选不中参考轴 %s" % axis_name
        return True, ""

    def _sel_bodies_and_axis():
        """选参考轴(mark=1) + 独立母实体(mark=256, append)。

        实体阵列顺序按 ICircularPatternFeatureData 文档：先选轴，再按
        SOLIDBODY 名称选实体（本机 SW2025 实测 axis 先 / body 后最稳；
        IBody2.Select2 要 ISelectData 不能直接传 mark，故走 Extension）。
        """
        clear_selection(doc)
        try:
            axis_ok = bool(doc.Extension.SelectByID2(
                axis_name, "AXIS", 0, 0, 0, False, 1, null_dispatch(), 0))
        except Exception:  # noqa: BLE001
            axis_ok = False
        if not axis_ok:
            axis_feat = find_feature(doc, axis_name)
            if axis_feat is not None:
                axis_ok = bool(axis_feat.Select2(False, 1))
        if not axis_ok:
            return False, "PATTERN_FAILED：选不中参考轴 %s" % axis_name
        for idx, body_name in enumerate(body_names):
            try:
                ok = bool(doc.Extension.SelectByID2(
                    body_name, "SOLIDBODY", 0, 0, 0, True, 256,
                    null_dispatch(), 0))
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                return False, ("SELECT_FAILED：选不中母实体 %s" % body_name)
        return True, ""

    # FeatureCircularPattern4(7 参) —— 本机验证可用；Angle 传总角度（等分时）
    try:
        vol_before = (sw_com.mass_properties(doc) or {}).get("volume_mm3")
    except Exception:  # noqa: BLE001
        vol_before = None

    raw_attempts = args.get("attempts")
    try:
        attempts = max(1, min(5, int(raw_attempts))) if raw_attempts not in (None, "") else 3
    except Exception:  # noqa: BLE001
        attempts = 3

    def _cleanup():
        return _cleanup_auto_axis(
            doc, axis_created, axis_name, sw_com=sw_com, find_feature=find_feature)

    result = None
    tries = []
    try:
        for i in range(attempts):
            sel_ok, why = (_sel_bodies_and_axis() if use_body_pattern
                           else _sel_seeds_and_axis())
            if not sel_ok:
                raise sw_com.SwError(why)  # 选不中就是硬失败，重试没意义
            started_i = time.perf_counter()
            result = doc.FeatureManager.FeatureCircularPattern4(
                count, math.radians(pass_angle), flip, "",
                geometry_pattern, equal_spacing, False,
            )
            tries.append({
                "attempt": i + 1,
                "ms": int((time.perf_counter() - started_i) * 1000),
                "ok": result is not None,
            })
            if result is not None:
                break
            clear_selection(doc)
            # R2（2026-12-20）：首次就算了几秒才回空，说明是几何问题（自相交），
            # 再试同样的参数只是重复白耗（流水里单次 0.4–61 s）。
            # 只在"秒回"（状态/选择集问题）时才值得重试。
            if tries[-1]["ms"] >= 3000:
                break
            time.sleep(0.2)
    except sw_com.SwError as exc:
        cleanup = _cleanup()
        if cleanup.get("removed"):
            raise sw_com.SwError(
                "%s；已回滚并清理本次自动创建的临时基准轴 %s"
                % (exc, axis_name)) from exc
        raise
    finally:
        # 成没成都别把选择集留给下一个 op（这正是连续失败的来源）
        try:
            clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass
    if result is None:
        cleanup = _cleanup()
        axis_note = ""
        if cleanup.get("attempted"):
            if cleanup.get("removed"):
                axis_note = "；已回滚并清理本次自动创建的临时基准轴 %s" % axis_name
            else:
                axis_note = "；临时基准轴 %s 自动清理失败（%s）" % (
                    axis_name, cleanup.get("error") or "回读仍在特征树")
        total_ms = sum(t["ms"] for t in tries)
        if total_ms < 6000:
            shape = ("%d 次合计只花了 %d ms，更像状态问题（不是几何）：① 母特征是不是已经被别的"
                     "阵列占用了（inspect 看特征树里有没有同母特征的另一条阵列，2026-12-16 实测"
                     "Ø30 圆柱、母特征已被占时三次全空、每次仅 120–180 ms）；② 前一步是否留下了"
                     "编辑中的草图/特征" % (len(tries), total_ms))
        else:
            shape = ("%d 次合计 %d ms 才算完，更像几何自相交：减 count 或缩窄单份截面"
                     % (len(tries), total_ms))
        raise sw_com.SwError(
            "PATTERN_FAILED：FeatureCircularPattern4 返回空（count=%d，轴 %s，试了 %d 次：%s）。%s；%s%s"
            % (count, axis_name, len(tries),
               "、".join("%d次%dms%s" % (t["attempt"], t["ms"], "" if t["ok"] else "空")
                         for t in tries),
               circular_pattern_hint(doc, count), shape, axis_note))
    try:
        clear_selection(doc)
    except Exception:  # noqa: BLE001
        pass
    vol_delta = None
    try:
        vol_after = (sw_com.mass_properties(doc) or {}).get("volume_mm3")
        if vol_before is not None and vol_after is not None:
            vol_delta = vol_after - vol_before
    except Exception:  # noqa: BLE001
        vol_after = None
    inst_info = read_pattern_instances(result, count)
    axis_info = ref_axis_geometry_info(doc, axis_name)
    out = {
        "ok": True,
        "op": "pattern_circular",
        "count": count,
        "angle_deg": angle_deg,
        "totalAngleDeg": total_angle,
        "anglePassedDeg": pass_angle,
        "axis": axis_name,
        "axis_created": bool(axis_created),
        "axisOriginMm": axis_info.get("originMm"),
        "axisDirection": axis_info.get("direction"),
        "axisGeometryVerified": bool(axis_info.get("verified")),
        "axisGeometry": axis_info,
        "bodyPattern": bool(use_body_pattern),
        "bodySeeds": body_names,
        "volumeBeforeMm3": round(vol_before, 3) if vol_before is not None else None,
        "volumeAfterMm3": round(vol_after, 3) if vol_after is not None else None,
        "volumeDeltaMm3": round(vol_delta, 3) if vol_delta is not None else None,
        "instances": inst_info.get("instances"),
        "instancesVerified": bool(inst_info.get("instancesVerified")),
        "instancesSource": inst_info.get("instancesSource"),
        "instancesReadback": inst_info.get("instancesReadback"),
        "instancesConsistent": inst_info.get("instancesConsistent"),
        "instancesMatchRequested": inst_info.get("instancesMatchRequested"),
        "instancesReadErrors": inst_info.get("instancesReadErrors"),
        # 每次尝试的耗时：第 1 次就成说明本来就没问题，第 2/3 次才成 =
        # 典型的"选择集残留"（流水里这类占多数），值得事后查前一步做了什么。
        "patternAttempts": tries,
        "message": "圆周阵列 %d 份，每份 %s°，总角度 %s°（轴 %s%s，%s）；%s" % (
            count, round(angle_deg, 4), round(total_angle, 4), axis_name,
            "，自动创建" if axis_created else "",
            "按实体阵列" if use_body_pattern else "按特征阵列",
            ("实例数已回读核验" if inst_info.get("instancesVerified")
             else "份数未实测，请用体积/包围盒复核")),
    }
    if vol_delta is not None and abs(vol_delta) < 1e-6:
        # 特征建出来了但体积一点没变：实例没生成 / 全与本体重叠
        out["warning"] = ("体积没变（ΔV=0）：阵列特征建出来了但没长出几何，"
                          "实例可能全与本体重叠或没生成。" + circular_pattern_hint(doc, count))
    if inst_info.get("instances") is not None and not inst_info.get("instancesVerified"):
        note = ("实例数回读不一致：请求 %d，回读 %r（来源 %s，读数 %s）"
                % (count, inst_info.get("instances"), inst_info.get("instancesSource"),
                   inst_info.get("instancesReadback")))
        out["warning"] = (str(out.get("warning") or "") + "；" + note).strip("；")
    return out


def run(args, *, sw_com,
        _sw, _target_doc, _need, log,
        _find_feature, _seed_not_found, _clear_selection,
        _ensure_ref_axis, _unmerged_bodies_for_feature,
        _reacquire_direction_edge, _read_pattern_instances,
        _ref_axis_geometry_info, _circular_pattern_hint, _null_dispatch):
    """feat_pattern 主体：COM、特征查找与选择辅助均由 ops_feature 入口注入。"""
    doc = _target_doc(_sw(args), args)
    kind = str(args.get("kind") or "linear")
    seed_name = str(args.get("feature") or "").strip()
    seed = _find_seed(
        doc, seed_name, sw_com=sw_com, find_feature=_find_feature,
        seed_not_found=_seed_not_found)

    if kind == "linear":
        return _run_linear(
            args, doc, seed, seed_name, sw_com=sw_com, need=_need,
            clear_selection=_clear_selection,
            reacquire_direction_edge=_reacquire_direction_edge,
            read_pattern_instances=_read_pattern_instances)
    if kind == "circular":
        return _run_circular(
            args, doc, seed, seed_name, sw_com=sw_com, need=_need, log=log,
            clear_selection=_clear_selection, ensure_ref_axis=_ensure_ref_axis,
            unmerged_bodies_for_feature=_unmerged_bodies_for_feature,
            read_pattern_instances=_read_pattern_instances,
            ref_axis_geometry_info=_ref_axis_geometry_info,
            circular_pattern_hint=_circular_pattern_hint,
            null_dispatch=_null_dispatch, find_feature=_find_feature,
            seed_not_found=_seed_not_found)
    raise sw_com.SwError("BAD_REQUEST：kind 必须是 linear 或 circular，收到 %s" % kind)
