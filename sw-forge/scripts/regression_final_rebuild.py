# -*- coding: utf-8 -*-
"""离线回归：T58 定稿重建 final_rebuild 草稿 v2。

覆盖：容差/必需指标、标量+惯性+拓扑签名+元数据+树质量校验、方案摘要/校验、
对图冻结（图纸/尺寸账本/下游确认）、注入诊断限制、源件/候选件/图纸绑定、
apply 交易日志+备份+原子替换、回滚与目标后改拒绝、备份重名/待处理交易、cleanup 收口清理。
运行：
  python scripts/regression_final_rebuild.py
"""

import copy
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE_PY = os.path.join(ROOT, "packages", "core", "py")
if CORE_PY not in sys.path:
    sys.path.insert(0, CORE_PY)

import forge_server  # noqa: E402,F401
import ops_final_rebuild as fr  # noqa: E402
import sw_com  # noqa: E402

PASS = 0


def check(name, cond, detail=""):
    global PASS
    if not cond:
        raise AssertionError("%s 失败：%s" % (name, detail))
    PASS += 1
    print("  PASS  %s" % name)


def expect_error(code, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except sw_com.SwError as exc:
        if code not in str(exc):
            raise AssertionError("期望错误码 %s，实际：%s" % (code, exc))
        return str(exc)
    raise AssertionError("期望抛 %s，实际成功" % code)


def write_file(path, data):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def make_topology():
    return {
        "ok": True,
        "body_count": 1,
        "face_count": 10,
        "edge_count": 24,
        "vertex_count": 16,
        "face_types": {"plane": 8, "cylinder": 2, "cone": 0, "sphere": 0, "torus": 0, "freeform": 0},
        "area_mm2": {"plane": 500.0, "cylinder": 100.0, "cone": 0.0, "sphere": 0.0,
                     "torus": 0.0, "freeform": 0.0},
        "cylinder_radii_mm": [2.5],
        "cone_radii_mm": [],
        "torus_major_radii_mm": [],
        "torus_minor_radii_mm": [],
        "inner_loops": 2,
        "all_inner_loops": 2,
        "outer_loops": 8,
        "axis_groups": [{
            "direction": [0.0, 0.0, 1.0],
            "origin_mm": [5.0, 10.0, 0.0],
            "count": 1,
            "radii_mm": [2.5],
        }],
    }


def make_metadata():
    meta = {
        "configuration": "默认",
        "configurations": ["默认"],
        "units": {"linear": "mm", "decimals": 2},
        "material": {"material": "普通碳钢", "materialId": "plain carbon steel", "assigned": True},
        "customProperties": {
            "global": [{"name": "材料", "type": 30, "value": "Q235"}],
            "perConfig": {"默认": [{"name": "图号", "type": 30, "value": "T58-01"}]},
        },
        "semanticFeatures": {"holeWizard": 1, "cosmeticThread": 0, "thread": 0},
        "equationCount": 0,
        "errors": [],
    }
    meta["digest"] = fr.metadata_digest(meta)
    return meta


def make_tree_quality(clean=False):
    if clean:
        return {
            "featureCount": 10,
            "sketchCount": 4,
            "customPlaneCount": 1,
            "orphanSketchCount": 0,
            "unusedReferenceGeometryCount": 0,
            "blockingIssueCount": 0,
            "structuralIssueCount": 0,
            "hygieneStatus": "ok",
            "rebuildRequired": False,
            "rebuildErrors": 0,
            "needsRebuild": False,
        }
    return {
        "featureCount": 20,
        "sketchCount": 8,
        "customPlaneCount": 4,
        "orphanSketchCount": 3,
        "unusedReferenceGeometryCount": 2,
        "blockingIssueCount": 2,
        "structuralIssueCount": 2,
        "hygieneStatus": "warn",
        "rebuildRequired": True,
        "rebuildErrors": 0,
        "needsRebuild": False,
    }


def make_baseline():
    return {
        "solidCount": 1,
        "volumeMm3": 1000.0,
        "surfaceAreaMm2": 600.0,
        "massKg": 0.0027,
        "centerMm": [5.0, 10.0, 15.0],
        "bboxMm": {"min_mm": [0.0, 0.0, 0.0], "max_mm": [10.0, 20.0, 30.0],
                   "size_mm": [10.0, 20.0, 30.0]},
        "faceCount": 10,
        "edgeCount": 24,
        "inertiaKgMm2": [[2.25, 0.0, 0.0], [0.0, 5.25, 0.0], [0.0, 0.0, 6.75]],
        "topologySignature": fr.topology_signature(make_topology()),
        "metadata": make_metadata(),
        "treeQuality": make_tree_quality(clean=False),
    }


def clean_candidate():
    metrics = copy.deepcopy(make_baseline())
    metrics["treeQuality"] = make_tree_quality(clean=True)
    return metrics


def refresh_meta_digest(metrics):
    metrics["metadata"]["digest"] = fr.metadata_digest(metrics["metadata"])
    return metrics


def make_plan(source_path, dependencies=None):
    plan = {
        "schema": fr.SCHEMA_PLAN,
        "draft": True,
        "source": {
            "doc": os.path.basename(source_path),
            "path": source_path,
            "file": fr._file_receipt(source_path),
        },
        "baseline": make_baseline(),
        "scope": ["extrude", "cut", "hole"],
        "tolerances": fr.DEFAULT_TOLERANCES,
        "referenceOnly": {},
        "treeHygiene": {},
        "dependencies": dependencies or {
            "externalReferences": [],
            "dependencies": [],
            "potentialDependents": [],
            "scanErrors": [],
            "externalRefsAckRequired": False,
            "ackRequired": False,
        },
        "recognition": {"status": "not_implemented", "recognizedFeatures": []},
    }
    plan["planDigest"] = fr.compute_plan_digest(plan)
    plan["drawingGate"] = {
        "status": "pending", "confirmed": False, "drawing": None,
        "dimensionLedger": [], "ledgerDigest": None,
        "downstreamAckRequired": bool((plan.get("dependencies") or {}).get("ackRequired")),
        "externalRefsAckRequired": bool((plan.get("dependencies") or {}).get("externalRefsAckRequired")),
    }
    return plan


def ledger():
    return [{
        "name": "总长", "nominalMm": 30.0, "toleranceMm": 0.05, "measuredMm": 30.0,
    }]


def freeze_plan(plan, drawing_path, out_path, **extra):
    args = {
        "action": "freeze",
        "plan": plan,
        "confirmed": True,
        "confirmedBy": "离线回归",
        "drawingPath": drawing_path,
        "dimensionLedger": ledger(),
        "out": out_path,
    }
    args.update(extra)
    return fr.final_rebuild(args)


def make_live_report(plan, source_path, candidate_path, candidate_metrics=None):
    metrics = candidate_metrics or clean_candidate()
    cmeta = {
        "doc": os.path.basename(candidate_path),
        "path": candidate_path,
        "file": fr._file_receipt(candidate_path),
        "dirty": False,
        "injected": False,
        "sourceOpenInSw": False,
    }
    smeta = {
        "doc": len(os.path.basename(source_path)),
        "path": source_path,
        "file": fr._file_receipt(source_path),
        "expectedSha256": plan["source"]["file"]["sha256"],
    }
    return fr.build_verification_report(
        plan, metrics, cmeta, source_meta=smeta, evidence_mode="live_document")


def setup_case(tmp, name, dependencies=None):
    folder = os.path.join(tmp, name)
    os.makedirs(folder, exist_ok=True)
    source = os.path.join(folder, "草稿.SLDPRT")
    candidate = os.path.join(folder, "定稿.SLDPRT")
    drawing = os.path.join(folder, "工程图.SLDDRW")
    write_file(source, b"draft-v1")
    write_file(candidate, b"final-v1")
    write_file(drawing, b"drawing-v1")
    plan = make_plan(source, dependencies=dependencies)
    frozen_res = freeze_plan(plan, drawing, os.path.join(folder, "plan.json"))
    frozen = frozen_res["plan"]
    report = make_live_report(frozen, source, candidate)
    return {
        "folder": folder, "source": source, "candidate": candidate,
        "drawing": drawing, "plan": frozen, "report": report,
        "plan_path": os.path.join(folder, "plan.json"),
    }


def main():
    tmp = tempfile.mkdtemp(prefix="final_rebuild_reg_")
    try:
        # 1. 容差
        tol = fr.normalize_tolerances()
        check("默认容差", tol["volumePct"] == 0.1 and tol["bboxMm"] == 0.05
              and tol["inertiaPct"] == 0.5 and tol["massPct"] == 0.1)
        tol2 = fr.normalize_tolerances({"volumePct": 0.5, "centerMm": 0})
        check("容差覆盖", tol2["volumePct"] == 0.5 and tol2["centerMm"] == 0.0)
        expect_error("BAD_REQUEST", fr.normalize_tolerances, {"volumePct": -1})

        # 2. 比较：标量 / 惯性 / 拓扑签名 / 元数据 / 树质量
        src = fr.metrics_from_snapshot(make_baseline())
        cand = clean_candidate()
        same = fr.compare_metrics(src, cand, fr.DEFAULT_TOLERANCES)
        check("完整指标通过", same["passed"] and not same["failed"], str(same["failed"]))
        names = {c["name"] for c in same["checks"]}
        check("新增检查项存在", {"inertiaKgMm2", "faceTypes", "axisGroups", "metadata.material",
                                "metadata.customProperties", "treeHealth", "treeLean"} <= names)

        changed = copy.deepcopy(cand)
        changed["volumeMm3"] = 1000.0 * 1.01
        bad = fr.compare_metrics(src, changed, fr.DEFAULT_TOLERANCES)
        check("体积超差失败", not bad["passed"] and "volumeMm3" in bad["failed"], str(bad["failed"]))

        missing = copy.deepcopy(cand)
        missing["solidCount"] = None
        miss = fr.compare_metrics(src, missing, fr.DEFAULT_TOLERANCES)
        check("缺实体数失败", not miss["passed"] and "solidCount" in miss["failed"])

        miss_topo = copy.deepcopy(cand)
        miss_topo["faceCount"] = None
        miss_topo_res = fr.compare_metrics(src, miss_topo, fr.DEFAULT_TOLERANCES)
        check("缺拓扑计数不再放过", not miss_topo_res["passed"] and "faceCount" in miss_topo_res["failed"])

        inertia_bad = copy.deepcopy(cand)
        inertia_bad["inertiaKgMm2"][0][0] *= 1.05
        inertia_res = fr.compare_metrics(src, inertia_bad, fr.DEFAULT_TOLERANCES)
        check("惯性张量变化失败", not inertia_res["passed"] and "inertiaKgMm2" in inertia_res["failed"],
              str(inertia_res["failed"]))

        # 标量不变，只把孔轴向 Y 移 5mm：轴组签名必须抓住。
        hole_moved = copy.deepcopy(cand)
        hole_moved["topologySignature"]["axisGroups"][0]["origin_mm"] = [5.0, 15.0, 0.0]
        hole_res = fr.compare_metrics(src, hole_moved, fr.DEFAULT_TOLERANCES)
        check("孔位偏移（标量不变）失败",
              not hole_res["passed"] and "axisGroups" in hole_res["failed"], str(hole_res["failed"]))

        radii_bad = copy.deepcopy(cand)
        radii_bad["topologySignature"]["cylinderRadiiMm"] = [3.0]
        radii_res = fr.compare_metrics(src, radii_bad, fr.DEFAULT_TOLERANCES)
        check("孔径变化失败", not radii_res["passed"] and "cylinderRadiiMm" in radii_res["failed"],
              str(radii_res["failed"]))

        meta_link_src = copy.deepcopy(src)
        meta_link_cand = copy.deepcopy(cand)
        meta_link_src["metadata"]["customProperties"] = {
            "global": [
                {"name": "材料", "type": 30, "value": "Q235"},
                {"name": "Weight", "type": 30, "value": "\"SW-Mass@source.SLDPRT\""},
                {"name": "备注", "type": 30, "value": " "},
            ],
            "perConfig": {"默认": [{"name": "图号", "type": 30, "value": "T58-01"}]},
        }
        meta_link_cand["metadata"]["customProperties"] = {
            "global": [
                {"name": "材料", "type": 30, "value": "Q235"},
                {"name": "Weight", "type": 30, "value": "\"SW-Mass@candidate.SLDPRT\""},
                {"name": "备注", "type": 30, "value": ""},
            ],
            "perConfig": {"默认": [{"name": "图号", "type": 30, "value": "T58-01"}]},
        }
        refresh_meta_digest(meta_link_src)
        refresh_meta_digest(meta_link_cand)
        meta_link_res = fr.compare_metrics(meta_link_src, meta_link_cand, fr.DEFAULT_TOLERANCES)
        check("自定义属性文件名链接与空白占位差异不误报",
              meta_link_res["passed"], str(meta_link_res["failed"]))

        meta_cfg_bad = copy.deepcopy(meta_link_cand)
        meta_cfg_bad["metadata"]["customProperties"]["perConfig"]["默认"][0]["value"] = "T58-02"
        refresh_meta_digest(meta_cfg_bad)
        meta_cfg_res = fr.compare_metrics(meta_link_src, meta_cfg_bad, fr.DEFAULT_TOLERANCES)
        check("配置级自定义属性值变化失败",
              not meta_cfg_res["passed"] and "metadata.customProperties" in meta_cfg_res["failed"],
              str(meta_cfg_res["failed"]))

        meta_bad = copy.deepcopy(cand)
        meta_bad["metadata"]["customProperties"]["global"][0]["value"] = "45钢"
        refresh_meta_digest(meta_bad)
        meta_res = fr.compare_metrics(src, meta_bad, fr.DEFAULT_TOLERANCES)
        check("自定义属性变化失败",
              not meta_res["passed"] and "metadata.customProperties" in meta_res["failed"],
              str(meta_res["failed"]))

        mat_bad = copy.deepcopy(cand)
        mat_bad["metadata"]["material"]["material"] = "铝合金"
        mat_bad["metadata"]["material"]["materialId"] = "aluminum"
        refresh_meta_digest(mat_bad)
        mat_res = fr.compare_metrics(src, mat_bad, fr.DEFAULT_TOLERANCES)
        check("材质变化失败", not mat_res["passed"] and "metadata.material" in mat_res["failed"],
              str(mat_res["failed"]))

        sem_bad = copy.deepcopy(cand)
        sem_bad["metadata"]["semanticFeatures"]["holeWizard"] = 0
        refresh_meta_digest(sem_bad)
        sem_res = fr.compare_metrics(src, sem_bad, fr.DEFAULT_TOLERANCES)
        check("异型孔语义丢失失败",
              not sem_res["passed"] and "metadata.semanticFeatures" in sem_res["failed"],
              str(sem_res["failed"]))

        meta_tamper = copy.deepcopy(cand)
        meta_tamper["metadata"]["customProperties"]["global"][0]["value"] = "45钢"
        meta_tamper_res = fr.compare_metrics(src, meta_tamper, fr.DEFAULT_TOLERANCES)
        check("元数据摘要不一致失败",
              not meta_tamper_res["passed"] and "metadata.digest" in meta_tamper_res["failed"],
              str(meta_tamper_res["failed"]))

        tree_bad = copy.deepcopy(cand)
        tree_bad["treeQuality"]["rebuildErrors"] = 1
        tree_res = fr.compare_metrics(src, tree_bad, fr.DEFAULT_TOLERANCES)
        check("候选重建错误失败", not tree_res["passed"] and "treeHealth" in tree_res["failed"],
              str(tree_res["failed"]))

        tree_fat = copy.deepcopy(cand)
        tree_fat["treeQuality"]["featureCount"] = 25
        tree_fat_res = fr.compare_metrics(src, tree_fat, fr.DEFAULT_TOLERANCES)
        check("候选特征变多失败", not tree_fat_res["passed"] and "treeLean" in tree_fat_res["failed"],
              str(tree_fat_res["failed"]))

        tree_orphan = copy.deepcopy(cand)
        tree_orphan["treeQuality"]["orphanSketchCount"] = 2
        tree_orphan_res = fr.compare_metrics(src, tree_orphan, fr.DEFAULT_TOLERANCES)
        check("候选孤儿草图失败",
              not tree_orphan_res["passed"] and "treeHealth" in tree_orphan_res["failed"],
              str(tree_orphan_res["failed"]))

        # 3. 方案校验与摘要
        source_path = os.path.join(tmp, "草稿.SLDPRT")
        write_file(source_path, b"draft-v1")
        plan = make_plan(source_path)
        fr.validate_plan(plan)
        expect_error("PLAN_SCHEMA_MISMATCH", fr.validate_plan, {"schema": "sw-forge.final-rebuild-plan.v1"})
        missing_base = copy.deepcopy(plan)
        missing_base["baseline"]["inertiaKgMm2"] = None
        missing_base["planDigest"] = fr.compute_plan_digest(missing_base)
        expect_error("PLAN_INVALID", fr.validate_plan, missing_base)
        tampered = copy.deepcopy(plan)
        tampered["baseline"]["volumeMm3"] = 2000.0
        expect_error("PLAN_DIGEST_MISMATCH", fr.validate_plan, tampered)
        expect_error("DRAWING_NOT_FROZEN", fr.validate_plan, plan, True)

        # 4. 对图冻结门槛
        drawing = os.path.join(tmp, "工程图.SLDDRW")
        write_file(drawing, b"drawing-v1")
        frozen_out = os.path.join(tmp, "plan-frozen.json")
        expect_error("CONFIRM_REQUIRED", fr.final_rebuild, {
            "action": "freeze", "plan": plan, "drawingPath": drawing,
            "dimensionLedger": ledger(), "out": frozen_out,
        })
        expect_error("DRAWING_REQUIRED", fr.final_rebuild, {
            "action": "freeze", "plan": plan, "confirmed": True,
            "dimensionLedger": ledger(), "out": frozen_out,
        })
        expect_error("DIMENSION_LEDGER_REQUIRED", fr.final_rebuild, {
            "action": "freeze", "plan": plan, "confirmed": True,
            "drawingPath": drawing, "out": frozen_out,
        })
        expect_error("DRAWING_DIMENSION_MISMATCH", fr.final_rebuild, {
            "action": "freeze", "plan": plan, "confirmed": True,
            "drawingPath": drawing, "out": frozen_out,
            "dimensionLedger": [{"name": "总长", "nominalMm": 30.0, "toleranceMm": 0.05,
                                 "measuredMm": 30.2}],
        })
        frozen_res = freeze_plan(plan, drawing, frozen_out)
        frozen = frozen_res["plan"]
        check("冻结写入文件", os.path.isfile(frozen_out) and frozen_res["freezeDigest"])
        fr.validate_plan(frozen, require_frozen=True)
        check("冻结后方案校验通过",
              frozen["drawingGate"]["status"] == "frozen"
              and frozen["drawingGate"]["confirmed"] is True)
        expect_error("PLAN_ALREADY_FROZEN", freeze_plan, frozen, drawing,
                     os.path.join(tmp, "plan-frozen2.json"))

        freeze_tamper = copy.deepcopy(frozen)
        freeze_tamper["drawingGate"]["dimensionLedger"][0]["nominalMm"] = 99.0
        expect_error("FREEZE_DIGEST_MISMATCH", fr.validate_plan, freeze_tamper, True)

        dep_plan = make_plan(source_path, dependencies={
            "externalReferences": [], "dependencies": ["C:\\Temp\\other\\part.SLDPRT"],
            "potentialDependents": ["C:\\Temp\\other\\drawing.SLDDRW"], "scanErrors": [],
            "externalRefsAckRequired": False, "ackRequired": True,
        })
        expect_error("DOWNSTREAM_ACK_REQUIRED", freeze_plan, dep_plan, drawing,
                     os.path.join(tmp, "plan-dep.json"))
        dep_frozen = freeze_plan(dep_plan, drawing, os.path.join(tmp, "plan-dep.json"),
                                 downstreamAck=True)["plan"]
        check("下游确认后冻结", dep_frozen["drawingGate"]["downstreamAck"] is True)

        ext_plan = make_plan(source_path, dependencies={
            "externalReferences": [{"path": "C:\\Temp\\other\\ref.SLDPRT", "name": "派生参考"}],
            "dependencies": [], "potentialDependents": [], "scanErrors": [],
            "externalRefsAckRequired": True, "ackRequired": False,
        })
        expect_error("EXTERNAL_REFS_ACK_REQUIRED", freeze_plan, ext_plan, drawing,
                     os.path.join(tmp, "plan-ext.json"))
        ext_frozen = freeze_plan(ext_plan, drawing, os.path.join(tmp, "plan-ext.json"),
                                 externalRefsAck=True)["plan"]
        check("外部引用确认后冻结", ext_frozen["drawingGate"]["externalRefsAck"] is True)

        # 5. rebuild：识别未就绪必须拒绝，且 out 不能等于源
        out_rebuilt = os.path.join(tmp, "定稿.SLDPRT")
        msg = expect_error("UNSUPPORTED_FEATURE", fr.final_rebuild,
                           {"action": "rebuild", "plan": frozen, "out": out_rebuilt})
        check("rebuild 识别未就绪拒绝", "规则识别未就绪" in msg)
        expect_error("BAD_REQUEST", fr.final_rebuild,
                     {"action": "rebuild", "plan": frozen, "out": source_path})
        check("rebuild 未写文件", not os.path.exists(out_rebuilt))

        # 6. verify：冻结门槛 / 注入仅诊断 / 源件、图纸绑定
        injected = fr.final_rebuild({
            "action": "verify", "plan": frozen,
            "candidateMetrics": clean_candidate(), "candidate": "离线候选",
        })
        check("离线 verify 诊断通过",
              injected["passed"] and injected["diagnosticOnly"] is True
              and injected["report"]["evidenceMode"] == "offline_injected")
        check("verify 报告绑定摘要",
              injected["report"]["planDigest"] == frozen["planDigest"]
              and injected["report"]["freezeDigest"] == frozen["drawingGate"]["freezeDigest"]
              and bool(injected["report"]["reportDigest"]))

        expect_error("VERIFY_INJECTED_NOT_ALLOWED", fr.final_rebuild, {
            "action": "apply", "plan": frozen, "verification": injected["report"],
            "confirm": True,
        })
        expect_error("PLAN_INVALID", fr.final_rebuild, {
            "action": "verify", "plan": frozen,
            "candidateMetrics": clean_candidate(),
            "tolerances": {"volumePct": 0.5},
        })
        incomplete_candidate = clean_candidate()
        incomplete_candidate["metadata"] = None
        expect_error("GEOMETRY_INCOMPLETE", fr.final_rebuild, {
            "action": "verify", "plan": frozen,
            "candidateMetrics": incomplete_candidate,
        })

        changed_source = frozen["source"]["path"]
        write_file(changed_source, b"draft-v2")
        src_changed_res = fr.final_rebuild({
            "action": "verify", "plan": frozen,
            "candidateMetrics": clean_candidate(),
        })
        check("源草稿后改 verify 失败",
              not src_changed_res["passed"]
              and "sourceBinding" in src_changed_res["report"]["failed"],
              str(src_changed_res["report"]["failed"]))
        write_file(changed_source, b"draft-v1")

        write_file(drawing, b"drawing-v2")
        drawing_changed_res = fr.final_rebuild({
            "action": "verify", "plan": frozen,
            "candidateMetrics": clean_candidate(),
        })
        check("工程图后改 verify 失败",
              not drawing_changed_res["passed"]
              and "drawingBinding" in drawing_changed_res["report"]["failed"],
              str(drawing_changed_res["report"]["failed"]))
        write_file(drawing, b"drawing-v1")

        passed_again = fr.final_rebuild({
            "action": "verify", "plan": frozen,
            "candidateMetrics": clean_candidate(),
        })
        check("图纸恢复后 verify 通过", passed_again["passed"])

        # 7. apply 成功：交易日志 + 备份 + 原子替换 + 回执
        case = setup_case(tmp, "apply_ok")
        check("live report 通过", case["report"]["passed"], str(case["report"]["failed"]))
        check("live report 关键检查存在",
              {"sourceBinding", "candidateBinding", "drawingBinding", "sourceClosed"} <= {
                  c["name"] for c in case["report"]["checks"]})
        applied = fr.final_rebuild({
            "action": "apply", "plan": case["plan"], "verification": case["report"],
            "confirm": True,
        })
        with open(case["source"], "rb") as fh:
            check("apply 目标已替换", fh.read() == b"final-v1")
        with open(applied["backup"], "rb") as fh:
            check("apply 备份内容为草稿", fh.read() == b"draft-v1")
        check("apply 回执 sha",
              applied["receipt"]["target"]["sha256"] == applied["receipt"]["rebuilt"]["sha256"])
        check("apply 写交易日志",
              os.path.isfile(applied["transactionPath"])
              and fr._read_json(applied["transactionPath"])["status"] == "committed")
        check("apply 提示后置验收",
              applied["postApply"]["suggestedOp"] == "verify_delivery")

        # 回滚成功 + 幂等
        rolled = fr.final_rebuild({
            "action": "rollback", "source": case["source"], "confirm": True,
        })
        with open(case["source"], "rb") as fh:
            check("rollback 恢复草稿", fh.read() == b"draft-v1")
        check("rollback 日志状态",
              fr._read_json(rolled["transactionPath"])["status"] == "rolled_back")
        rolled_again = fr.final_rebuild({
            "action": "rollback", "source": case["source"], "confirm": True,
        })
        check("rollback 二次幂等", rolled_again.get("alreadyRolledBack") is True)

        # 再次 apply 生成不重名备份
        applied2 = fr.final_rebuild({
            "action": "apply", "plan": case["plan"], "verification": case["report"],
            "confirm": True,
        })
        check("备份不重名", applied2["backup"] != applied["backup"]
              and os.path.isfile(applied["backup"]) and os.path.isfile(applied2["backup"]))

        # 模拟崩溃：日志停在 staged -> 新 apply 必须被拦，rollback 可恢复
        txn_path = applied2["transactionPath"]
        txn = fr._read_json(txn_path)
        txn["status"] = "staged"
        fr._write_json(txn_path, txn)
        expect_error("TRANSACTION_PENDING", fr.final_rebuild, {
            "action": "apply", "plan": case["plan"], "verification": case["report"],
            "confirm": True,
        })
        fr.final_rebuild({"action": "rollback", "source": case["source"], "confirm": True})
        with open(case["source"], "rb") as fh:
            check("staged 交易可回滚", fh.read() == b"draft-v1")

        # 8. apply 拒绝路径
        expect_error("CONFIRM_REQUIRED", fr.final_rebuild, {
            "action": "apply", "plan": case["plan"], "verification": case["report"],
        })
        bad_report = copy.deepcopy(case["report"])
        bad_report["passed"] = False
        expect_error("VERIFY_REQUIRED", fr.final_rebuild, {
            "action": "apply", "plan": case["plan"], "verification": bad_report, "confirm": True,
        })
        expect_error("VERIFY_REQUIRED", fr.final_rebuild, {
            "action": "apply", "plan": case["plan"],
            "verification": {"passed": True, "source": {"path": case["source"]}},
            "confirm": True,
        })
        tamper_report = copy.deepcopy(case["report"])
        tamper_report["verifiedAt"] = "changed-after-report"
        expect_error("VERIFY_REPORT_TAMPERED", fr.final_rebuild, {
            "action": "apply", "plan": case["plan"], "verification": tamper_report, "confirm": True,
        })
        case_dry = setup_case(tmp, "apply_dry_run")
        dry = fr.final_rebuild({
            "action": "apply", "plan": case_dry["plan"], "verification": case_dry["report"],
            "confirm": True, "dryRun": True,
        })
        check("dryRun 不落盘",
              dry["dryRun"] and not os.path.isfile(dry["transactionPath"])
              and not os.path.isfile(dry["backup"]))
        with open(case_dry["source"], "rb") as fh:
            check("dryRun 源文件未动", fh.read() == b"draft-v1")

        # 源件/候选件在报告后被改
        case_src = setup_case(tmp, "apply_src_changed")
        write_file(case_src["source"], b"draft-v2")
        expect_error("SOURCE_CHANGED", fr.final_rebuild, {
            "action": "apply", "plan": case_src["plan"], "verification": case_src["report"],
            "confirm": True,
        })
        case_cand = setup_case(tmp, "apply_cand_changed")
        write_file(case_cand["candidate"], b"final-v2")
        expect_error("CANDIDATE_CHANGED", fr.final_rebuild, {
            "action": "apply", "plan": case_cand["plan"], "verification": case_cand["report"],
            "confirm": True,
        })
        case_path = setup_case(tmp, "apply_bad_path")
        other_file = os.path.join(case_path["folder"], "另一个.SLDPRT")
        write_file(other_file, b"final-v1")
        expect_error("CANDIDATE_MISMATCH", fr.final_rebuild, {
            "action": "apply", "plan": case_path["plan"], "verification": case_path["report"],
            "rebuilt": other_file, "confirm": True,
        })
        other_target = os.path.join(case_path["folder"], "另一个目标.SLDPRT")
        expect_error("BAD_REQUEST", fr.final_rebuild, {
            "action": "apply", "plan": case_path["plan"], "verification": case_path["report"],
            "target": other_target, "confirm": True,
        })

        # 指定已存在备份拒绝覆盖
        case_bak = setup_case(tmp, "apply_backup_exists")
        existing_bak = os.path.join(case_bak["folder"], "已有备份.bak")
        write_file(existing_bak, b"old-backup")
        expect_error("BACKUP_EXISTS", fr.final_rebuild, {
            "action": "apply", "plan": case_bak["plan"], "verification": case_bak["report"],
            "backup": existing_bak, "confirm": True,
        })
        with open(existing_bak, "rb") as fh:
            check("已存在备份未被覆盖", fh.read() == b"old-backup")

        # 替换后目标又被改：rollback 默认拒绝覆盖新改动
        case_late = setup_case(tmp, "rollback_target_changed")
        fr.final_rebuild({
            "action": "apply", "plan": case_late["plan"], "verification": case_late["report"],
            "confirm": True,
        })
        write_file(case_late["source"], b"user-later-edit")
        expect_error("TARGET_CHANGED", fr.final_rebuild, {
            "action": "rollback", "source": case_late["source"], "confirm": True,
        })

        # 9. cleanup 收口：必须带通过且绑定的 verify_delivery 回执；默认删备份+日志
        case_clean = setup_case(tmp, "cleanup_ok")
        applied_clean = fr.final_rebuild({
            "action": "apply", "plan": case_clean["plan"],
            "verification": case_clean["report"], "confirm": True,
        })
        target_sha = fr._sha256(case_clean["source"])
        delivery = {
            "ok": True, "verdict": "pass", "path": case_clean["source"],
            "sha256": target_sha, "verifiedAt": "2026-12-29 12:00:00",
            "checks": [{"id": "sha256_match", "ok": True}],
        }
        expect_error("CONFIRM_REQUIRED", fr.final_rebuild, {
            "action": "cleanup", "source": case_clean["source"], "delivery": delivery,
        })
        expect_error("DELIVERY_REQUIRED", fr.final_rebuild, {
            "action": "cleanup", "source": case_clean["source"], "confirm": True,
        })
        bad_delivery = copy.deepcopy(delivery)
        bad_delivery["sha256"] = "0" * 64
        expect_error("DELIVERY_MISMATCH", fr.final_rebuild, {
            "action": "cleanup", "source": case_clean["source"],
            "delivery": bad_delivery, "confirm": True,
        })
        bad_delivery2 = copy.deepcopy(delivery)
        bad_delivery2["verdict"] = "fail"
        bad_delivery2["ok"] = False
        expect_error("DELIVERY_NOT_PASSED", fr.final_rebuild, {
            "action": "cleanup", "source": case_clean["source"],
            "delivery": bad_delivery2, "confirm": True,
        })
        check("cleanup 失败保留备份与日志",
              os.path.isfile(applied_clean["backup"])
              and os.path.isfile(applied_clean["transactionPath"]))

        clean_dry = fr.final_rebuild({
            "action": "cleanup", "source": case_clean["source"],
            "delivery": delivery, "confirm": True, "dryRun": True,
        })
        check("cleanup dryRun 不删除",
              clean_dry["dryRun"] and os.path.isfile(applied_clean["backup"])
              and os.path.isfile(applied_clean["transactionPath"]))

        cleaned = fr.final_rebuild({
            "action": "cleanup", "source": case_clean["source"],
            "delivery": delivery, "confirm": True,
        })
        with open(case_clean["source"], "rb") as fh:
            final_bytes = fh.read()
        check("cleanup 只留定稿且删备份和日志",
              cleaned.get("cleaned") is True and final_bytes == b"final-v1"
              and not os.path.exists(applied_clean["backup"])
              and not os.path.exists(applied_clean["transactionPath"]))
        expect_error("TXN_NOT_FOUND", fr.final_rebuild, {
            "action": "cleanup", "source": case_clean["source"],
            "delivery": delivery, "confirm": True,
        })

        # cleanup 归档模式：备份与日志移到 archiveDir，目录里也不留辅助文件
        case_arch = setup_case(tmp, "cleanup_archive")
        applied_arch = fr.final_rebuild({
            "action": "apply", "plan": case_arch["plan"],
            "verification": case_arch["report"], "confirm": True,
        })
        arch_dir = os.path.join(tmp, "archive")
        delivery_arch = {
            "ok": True, "verdict": "warn", "path": case_arch["source"],
            "sha256": fr._sha256(case_arch["source"]),
            "checks": [{"id": "reopen_warnings", "ok": True, "status": "warn"}],
        }
        archived = fr.final_rebuild({
            "action": "cleanup", "source": case_arch["source"],
            "delivery": delivery_arch, "archiveDir": arch_dir, "confirm": True,
        })
        moved_to = [m["to"] for m in archived.get("moved") or []]
        check("cleanup 归档备份和日志",
              len(moved_to) == 2 and all(os.path.isfile(p) for p in moved_to)
              and not os.path.exists(applied_arch["backup"])
              and not os.path.exists(applied_arch["transactionPath"]))

        # 10. verify 报告文件读回
        case_file = setup_case(tmp, "apply_report_file")
        report_path = os.path.join(case_file["folder"], "verify-report.json")
        fr._write_json(report_path, case_file["report"])
        applied_file = fr.final_rebuild({
            "action": "apply", "planPath": case_file["plan_path"],
            "verificationPath": report_path, "confirm": True,
        })
        check("apply 读冻结方案和报告文件",
              os.path.isfile(applied_file["target"])
              and os.path.isfile(applied_file["transactionPath"]))

        print("PASS: T58 final_rebuild 草稿 v2（%d 项离线回归）" % PASS)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()