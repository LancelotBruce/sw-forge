# -*- coding: utf-8 -*-
"""inspect / sw_forge_mass_properties 的分节只读采集。

对外仍由 ops_document.inspect 汇总返回；每个采集器保留原有字段名和
降级口径（单项失败写 *Error，不中断其余只读检查）。
"""
from __future__ import annotations

import time

import sketch_gate
import sw_com


def _err(exc):
    return "%s: %s" % (type(exc).__name__, exc)


def collect_body_manifest(doc, doc_type, data):
    """零件实体清单与重叠对；失败降级为 bodiesError。"""
    if doc_type != sw_com.SW_DOC_PART:
        return
    try:
        import body_probe
        manifest = body_probe.body_manifest(doc)
        data["bodies"] = manifest.get("bodies") or []
        data["bodyCount"] = manifest.get("bodyCount")
        data["bodyOverlapPairs"] = manifest.get("overlapPairs") or []
    except Exception as exc:  # noqa: BLE001
        data["bodies"] = []
        data["bodyCount"] = None
        data["bodiesError"] = _err(exc)


def collect_metadata(doc, data):
    """P1 摘要：单位/材质/配置/路径/更新信息；单项失败降级成 *Error。"""
    try:
        meta = sw_com.doc_summary(doc)
        for key in ("configuration", "configurations", "updateStamp", "dirty", "readOnly",
                    "fileMtime", "fileSize", "units", "material"):
            if key in meta:
                data[key] = meta[key]
        for key in ("titleError", "pathError", "configurationError", "configurationsError",
                    "updateStampError", "dirtyError", "readOnlyError", "fileInfoError",
                    "unitsError", "materialError"):
            if key in meta:
                data[key] = meta[key]
    except Exception as exc:  # noqa: BLE001
        data["metadataError"] = _err(exc)


def collect_geometry_snapshot(doc, data, timing, log):
    try:
        t_snap = time.perf_counter()
        data.update(sw_com.geometry_snapshot(doc, include_inertia=True))
        timing["snapshotMs"] = round((time.perf_counter() - t_snap) * 1000, 1)
    except Exception as exc:  # noqa: BLE001
        log("geometry_snapshot 失败: %s" % exc)
        data["geometryError"] = str(exc)


def collect_part_details(doc, doc_type, args, data, timing, bool_arg):
    """零件的 bbox 旧口径留档与草图包围盒。"""
    if doc_type != sw_com.SW_DOC_PART:
        return
    # 2026-12-28：bbox 来源标注（solid_bodies 优先，GetPartBox 兜底）；旧口径单独留档。
    # 旧口径 GetPartBox 会把草图/基准面算进来（壳体_v4 被 16 张孤草图撑到 z=-87.5），
    # 只作诊断留档并显式标废弃，禁止参与交付验收尺寸。
    try:
        legacy_box = sw_com.part_box_mm(doc)
        if legacy_box is not None:
            legacy_box["deprecated"] = True
            legacy_box["useForAcceptance"] = False
            legacy_box["reason"] = "GetPartBox 含草图/基准面，仅诊断留档，不参与交付验收尺寸"
            data["partBoxLegacyMm"] = legacy_box
    except Exception as exc:  # noqa: BLE001
        data["partBoxLegacyError"] = str(exc)
    if bool_arg(args, "sketches", True):
        try:
            t_sk = time.perf_counter()
            data["sketchBounds"] = sw_com.sketch_bounds(doc)
            timing["sketchBoundsMs"] = round((time.perf_counter() - t_sk) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            data["sketchBounds"] = {"readable": False, "count": 0, "sketches": [],
                                    "orphanSketches": [], "orphanSketchBounds": [],
                                    "error": _err(exc)}


def collect_features(doc, args, data, timing):
    """特征链与三类计数口径（含文件夹/原点，不能拿数组长度当特征数）。"""
    if not args.get("features", True):
        return
    try:
        t_feat = time.perf_counter()
        feats = sw_com.list_features(doc)
        data["features"] = feats
        # 2026-12-21：features 是顶层链，文件夹/Origin/实体文件夹都在里面；
        # 三个口径分开给，别再靠数数组长度下结论。
        data["treeNodeCount"] = len(feats)
        data["sketchCount"] = sum(1 for f in feats if f.get("type") == "ProfileFeature")
        # 文件夹的 TypeName2 是 FavoriteFolder / SolidBodyFolder / MaterialFolder…，
        # 没有统一的 "FtrFolder"，只能按后缀认。
        data["folderCount"] = sum(1 for f in feats
                                  if str(f.get("type") or "").endswith("Folder"))
        data["originCount"] = sum(1 for f in feats
                                  if f.get("type") in ("OriginProfileFeature", "Origin")
                                  or f.get("name") == "原点")
        data["suppressedCount"] = sum(1 for f in feats if f.get("suppressed") is True)
        data["modelingFeatureCount"] = (len(feats) - data["sketchCount"]
                                        - data["folderCount"] - data["originCount"])
        timing["featuresMs"] = round((time.perf_counter() - t_feat) * 1000, 1)
    except Exception as exc:  # noqa: BLE001
        data["featuresError"] = str(exc)


def collect_tree_hygiene(doc, doc_type, data, timing, tree_hygiene_fn):
    if doc_type != sw_com.SW_DOC_PART or not isinstance(data.get("features"), list):
        return
    try:
        t_hyg = time.perf_counter()
        data["treeHygiene"] = tree_hygiene_fn(doc, data["features"],
                                              data.get("sketchBounds"))
        timing["treeHygieneMs"] = round((time.perf_counter() - t_hyg) * 1000, 1)
    except Exception as exc:  # noqa: BLE001
        data["treeHygiene"] = {"status": "error", "warnings": [],
                               "error": _err(exc)}


def collect_holes(doc, doc_type, args, data, timing, bool_arg, log):
    """P6：异型孔巡检只读 HoleWzd 定义与孔位草图点；失败降级 holesError。"""
    if doc_type != sw_com.SW_DOC_PART or not bool_arg(args, "holes", True):
        return
    try:
        t_holes = time.perf_counter()
        holes = sw_com.hole_features(doc)
        data["holes"] = holes
        data["holeCount"] = len(holes)
        data["holePositionCount"] = sum(len(h.get("positions") or []) for h in holes)
        timing["holesMs"] = round((time.perf_counter() - t_holes) * 1000, 1)
    except Exception as exc:  # noqa: BLE001
        log("hole_features 失败: %s" % exc)
        data["holesError"] = str(exc)


def collect_hole_acceptance(doc, doc_type, args, data, timing, log):
    """T54：显式给期望孔清单时做孔位/相贯验收（只读；不给则保持旧回包不变）。"""
    hole_expect_raw = None
    hole_expect_key = None
    for key in ("holeExpectations", "hole_expectations", "expectedHoles", "expected_holes"):
        if key in args and args.get(key) not in (None, False, ""):
            hole_expect_raw = args.get(key)
            hole_expect_key = key
            break
    if doc_type != sw_com.SW_DOC_PART or hole_expect_raw is None:
        return
    try:
        import hole_acceptance
        t_ha = time.perf_counter()
        specs = hole_acceptance.normalize_specs(hole_expect_raw)
        obs = sw_com.hole_observations(doc, specs=specs)
        data["holeAcceptance"] = hole_acceptance.evaluate(specs, obs)
        timing["holeAcceptanceMs"] = round((time.perf_counter() - t_ha) * 1000.0, 1)
    except ValueError as exc:
        raise sw_com.SwError("BAD_REQUEST：%s 非法：%s" % (hole_expect_key, exc))
    except sw_com.SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        log("hole_acceptance 失败: %s" % exc)
        data["holeAcceptance"] = {
            "schema": "sw-forge.hole-acceptance.v1",
            "ok": False, "pass": False, "total": 0, "accepted": 0,
            "holes": [], "warnings": [],
            "error": _err(exc),
        }


def collect_geometry_diag(doc, doc_type, args, data, timing, log):
    """拓扑/回转体自检：auto / counts / fast / force / false 多种口径。"""
    diag_arg = args.get("diag", "auto")
    diag_on = False
    diag_off = False
    diag_fast = False
    diag_counts = False
    if isinstance(diag_arg, bool):
        diag_on, diag_off = diag_arg, not diag_arg
    else:
        text = str(diag_arg or "auto").strip().lower()
        diag_on = text in ("1", "true", "yes", "on", "force")
        diag_off = text in ("0", "false", "no", "off", "none", "skip")
        diag_fast = text in ("fast", "quick", "budget")
        diag_counts = text in ("counts", "count", "topology", "topology_counts", "topocount")
    diag_budget = args.get("diagBudgetMs", args.get("diag_budget_ms"))
    if doc_type == sw_com.SW_DOC_PART and not diag_off:
        try:
            t_diag = time.perf_counter()
            data["geometry_diag"] = sw_com.geometry_diag(
                doc,
                force=diag_on,
                volume_mm3=data.get("volume_mm3"),
                features=data.get("features"),
                time_budget_ms=diag_budget,
                fast=diag_fast,
                count_only=diag_counts,
            )
            timing["diagMs"] = round((time.perf_counter() - t_diag) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            log("geometry_diag 失败: %s" % exc)
            data["geometryDiagError"] = str(exc)
    elif diag_off:
        data["geometry_diag"] = {"ok": False, "skipped": True,
                                 "reason": "diag=false（调用方跳过拓扑自检）"}


def collect_sketch_gate(doc, doc_type, args, data, timing, log):
    """T19 切片 A：草图门禁三判据；不给参数保持旧回包、不加字段。"""
    if doc_type != sw_com.SW_DOC_PART:
        return
    raw_gate = args.get("sketchGate", args.get("sketch_gate"))
    if raw_gate is None:
        raw_gate = args.get("sketchGateMode", args.get("sketch_gate_mode"))
    try:
        gate_mode = sketch_gate.normalize_mode(raw_gate, default="off")
    except ValueError as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s" % exc)
    if gate_mode != "off":
        try:
            t_gate = time.perf_counter()
            health = sw_com.sketch_health(doc)
            data["sketchHealth"] = health
            data["sketchGate"] = sketch_gate.evaluate(health.get("sketches"), gate_mode)
            timing["sketchGateMs"] = round((time.perf_counter() - t_gate) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            log("sketch_gate 失败: %s" % exc)
            data["sketchGate"] = {"mode": gate_mode, "status": "error", "fail": False,
                                  "error": _err(exc)}


def collect_sections(doc, doc_type, args, data, timing, *,
                     bool_arg, tree_hygiene_fn, log):
    """按 inspect 原有顺序汇总各节；各节内部自行处理降级。"""
    collect_body_manifest(doc, doc_type, data)
    collect_metadata(doc, data)
    collect_geometry_snapshot(doc, data, timing, log)
    collect_part_details(doc, doc_type, args, data, timing, bool_arg)
    collect_features(doc, args, data, timing)
    collect_tree_hygiene(doc, doc_type, data, timing, tree_hygiene_fn)
    collect_holes(doc, doc_type, args, data, timing, bool_arg, log)
    collect_hole_acceptance(doc, doc_type, args, data, timing, log)
    collect_geometry_diag(doc, doc_type, args, data, timing, log)
    collect_sketch_gate(doc, doc_type, args, data, timing, log)
