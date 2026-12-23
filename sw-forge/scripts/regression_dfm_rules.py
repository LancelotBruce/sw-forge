# -*- coding: utf-8 -*-
"""G2 离线回归：DFM JSON 规则包加载、合并、覆盖与非法输入拦截。

用法（不需要 SolidWorks）：
    D:\\Python\\python.exe scripts\\regression_dfm_rules.py
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "analysis" / "py"))

from dfm import dfm_review  # noqa: E402
from dfm.dfm_rules import (  # noqa: E402
    MAX_RULE_PACK_BYTES,
    DfmRuleError,
    combine_rule_packs,
    list_builtin_rule_packs,
    load_builtin_rule_packs,
    load_rule_packs,
    merge_rule_packs,
    validate_rule_pack,
)


def make_doc(process: str, manufacturing: dict, features: list | None = None) -> dict:
    meta = {
        "manufacturing": dict(
            {"process": process, "material": "6061-T6"},
            **manufacturing,
        )
    }
    if features is None:
        features = [
            {"id": "base", "type": "box", "parameters": {"length": 20, "width": 10, "height": 2}}
        ]
    return {
        "documentId": f"reg-{process}",
        "units": "mm",
        "metadata": meta,
        "features": features,
    }


def run_report(tmp: Path, doc: dict, name: str, **kwargs) -> dict:
    path = tmp / f"{name}.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return dfm_review.build_dfm_report(path, **kwargs)


def check_map(report: dict) -> dict:
    return {item["id"]: item for item in report["checks"]}


def rule_ids(report: dict) -> set:
    return set(report.get("effectiveRules") or {})


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_builtin_packs() -> None:
    packs = load_builtin_rule_packs()
    by_id = {pack["id"]: pack for pack in packs}
    expect(set(by_id) == {"cnc", "printability", "sheet2d", "edm", "turning"}, f"内置包集合不符: {sorted(by_id)}")
    for pack_id in ("cnc", "printability", "sheet2d", "edm", "turning"):
        expect(by_id[pack_id]["state"] == "active", f"{pack_id} 应为 active")
        expect(bool(by_id[pack_id]["rules"]), f"{pack_id} 活跃包不应为空")
    listed = list_builtin_rule_packs()
    expect({item["id"] for item in listed} == set(by_id), "list_builtin_rule_packs 与加载结果不一致")
    effective, records = merge_rule_packs(packs, "machining")
    expect(set(effective) == {"machining_min_wall", "machining_min_drill", "machining_internal_corner_radius"}, "machining 规则集合不符")
    expect({record["id"] for record in records if record["applicable"]} == {"cnc"}, "machining 只应命中 cnc 包")
    effective, records = merge_rule_packs(packs, "sheet_metal")
    expect({r["id"] for r in records if r["applicable"]} == {"sheet2d"}, "sheet_metal 不应命中其它包")
    expect(set(effective) == {"sheet_bend_radius", "sheet_k_factor", "sheet_hole_vs_thickness"}, "sheet_metal 规则集合不符")
    effective, records = merge_rule_packs(packs, "laser_cutting")
    expect({r["id"] for r in records if r["applicable"]} == {"sheet2d"}, "laser_cutting 不应命中其它包")
    expect(set(effective) == {"laser_kerf_declared", "laser_kerf_ratio", "laser_min_hole_slot"}, "laser_cutting 规则集合不符")
    effective, records = merge_rule_packs(packs, "3d_printing")
    expect({r["id"] for r in records if r["applicable"]} == {"printability"}, "3d_printing 不应命中其它包")
    expect(set(effective) == {"printing_min_wall", "printing_build_volume", "printing_overhang"}, "3d_printing 规则集合不符")
    effective, records = merge_rule_packs(packs, "edm")
    expect({r["id"] for r in records if r["applicable"]} == {"edm"}, "edm 只应命中 edm 包")
    expect(set(effective) == {
        "edm_min_wall", "edm_min_feature", "edm_internal_corner_radius", "edm_kerf_declared"
    }, "edm 规则集合不符")
    effective, records = merge_rule_packs(packs, "turning")
    expect({r["id"] for r in records if r["applicable"]} == {"turning"}, "turning 只应命中 turning 包")
    expect(set(effective) == {
        "turning_min_wall", "turning_min_feature", "turning_internal_corner_radius"
    }, "turning 规则集合不符")


def test_process_reports(tmp: Path) -> None:
    # machining：壁厚不足 fail、小孔 warning、缺内角半径 warning
    doc = make_doc(
        "machining",
        {"wallThickness": 1.2},
        [
            {"id": "base", "type": "box", "parameters": {"length": 20, "width": 10, "height": 2}},
            {"id": "h1", "type": "hole", "parameters": {"diameter": 1.0}},
        ],
    )
    report = run_report(tmp, doc, "machining")
    checks = check_map(report)
    expect(report["status"] == "review_required", f"machining 顶层状态应为 review_required，实际 {report['status']}")
    expect(rule_ids(report) == {"machining_min_wall", "machining_min_drill", "machining_internal_corner_radius"}, "machining 有效规则不符")
    expect(checks["machining_min_wall"]["status"] == "fail", "machining 壁厚 1.2 应 fail")
    expect(checks["machining_min_drill"]["status"] == "warning", "孔径 1.0 应 warning")
    expect(checks["machining_internal_corner_radius"]["status"] == "warning", "缺内角半径应 warning")
    expect(not any(k.startswith(("sheet_", "laser_", "printing_")) for k in checks), "machining 不应出现其它工艺检查")

    # sheet_metal：折弯半径 warning、K 因子 fail、孔径 warning；不得混入 laser 检查
    doc = make_doc(
        "sheet_metal",
        {"wallThickness": 2.0, "bendRadius": 1.0, "kFactor": 0.6},
        [
            {"id": "base", "type": "box", "parameters": {"length": 20, "width": 10, "height": 2}},
            {"id": "h1", "type": "hole", "parameters": {"diameter": 1.5}},
        ],
    )
    report = run_report(tmp, doc, "sheet")
    checks = check_map(report)
    expect(report["status"] == "review_required", "sheet_metal 顶层状态应为 review_required")
    expect(rule_ids(report) == {"sheet_bend_radius", "sheet_k_factor", "sheet_hole_vs_thickness"}, "sheet_metal 有效规则不符")
    expect(checks["sheet_bend_radius"]["status"] == "warning", "折弯半径不足应 warning")
    expect(checks["sheet_k_factor"]["status"] == "fail", "K 因子 0.6 应 fail")
    expect(checks["sheet_hole_vs_thickness"]["status"] == "warning", "1.5 孔对应 2.0 板厚应 warning")
    expect(not any(k.startswith(("laser_", "machining_", "printing_")) for k in checks), "sheet_metal 混入其它工艺检查")

    # laser_cutting：割缝未声明 fail；声明后比例 warning；孔槽 warning；不得混入 sheet 折弯检查
    doc = make_doc("laser_cutting", {"wallThickness": 2.0})
    report = run_report(tmp, doc, "laser-missing-kerf")
    checks = check_map(report)
    expect(report["status"] == "blocked", "缺 kerf 应被关键输入拦截为 blocked")
    expect(rule_ids(report) == {"laser_kerf_declared", "laser_kerf_ratio", "laser_min_hole_slot"}, "laser_cutting 有效规则不符")
    expect(not any(k.startswith(("sheet_", "machining_", "printing_")) for k in checks), "laser_cutting 混入其它工艺检查")

    doc = make_doc(
        "laser_cutting",
        {"wallThickness": 2.0, "kerf": 0.8},
        [
            {"id": "base", "type": "box", "parameters": {"length": 20, "width": 10, "height": 2}},
            {"id": "h1", "type": "hole", "parameters": {"diameter": 1.5}},
        ],
    )
    report = run_report(tmp, doc, "laser")
    checks = check_map(report)
    expect(checks["laser_kerf_declared"]["status"] == "pass", "已声明 kerf 应 pass")
    expect(checks["laser_kerf_ratio"]["status"] == "warning", "kerf 0.8/板厚 2.0 应 warning")
    expect(checks["laser_min_hole_slot"]["status"] == "warning", "laser 小孔应 warning")
    expect(not any(k.startswith("sheet_") for k in checks), "laser 报告不应出现 sheet_ 检查")

    # 3d_printing：FDM 1.0 warning；SLA 1.0 pass；成型空间 fail；悬垂 warning
    doc = make_doc(
        "3d_printing",
        {"wallThickness": 1.0, "buildVolume": [10, 10, 10], "maxUnsupportedOverhangDeg": 60},
    )
    report = run_report(tmp, doc, "printing-fdm")
    checks = check_map(report)
    expect(checks["printing_min_wall"]["status"] == "warning", "FDM 壁厚 1.0 应 warning")
    expect(checks["printing_build_volume"]["status"] == "fail", "包络超出成型空间应 fail")
    expect(checks["printing_overhang"]["status"] == "warning", "悬垂 60° 应 warning")

    doc = make_doc("3d_printing", {"subProcess": "sla", "wallThickness": 1.0, "buildVolume": [50, 50, 50]})
    report = run_report(tmp, doc, "printing-sla")
    checks = check_map(report)
    expect(checks["printing_min_wall"]["status"] == "pass", "SLA 壁厚 1.0 应 pass")
    expect(checks["printing_build_volume"]["status"] == "pass", "包络在成型空间内应 pass")

    # edm：壁厚/孔槽/内角/割缝规则；加载 Profile 后阈值收紧并产出 Profile 检查
    profiles_dir = ROOT / "packages" / "analysis" / "py" / "dfm" / "profiles"
    doc = make_doc(
        "edm",
        {"material": "铝合金6061", "wallThickness": 0.6, "kerf": 0.2, "micro": 1},
        [
            {"id": "base", "type": "box", "parameters": {"length": 20, "width": 10, "height": 2}},
            {"id": "h1", "type": "hole", "parameters": {"diameter": 0.4}},
        ],
    )
    report = run_report(tmp, doc, "edm", profiles=[str(profiles_dir / "edm-generic.json")])
    checks = check_map(report)
    expect(report["status"] == "review_required", f"edm 顶层状态应为 review_required，实际 {report['status']}")
    expect(rule_ids(report) == {
        "edm_min_wall", "edm_min_feature", "edm_internal_corner_radius", "edm_kerf_declared"
    }, "edm 有效规则不符")
    expect(checks["edm_min_wall"]["status"] == "fail", "EDM 壁厚 0.6 应 fail")
    expect(checks["edm_min_feature"]["status"] == "warning", "EDM 孔径 0.4 应 warning")
    expect(checks["edm_internal_corner_radius"]["status"] == "warning", "缺内角半径应 warning")
    expect(checks["edm_kerf_declared"]["status"] == "pass", "已声明 kerf 应 pass")
    expect(checks["profile_edm_minimum_feature"]["status"] == "fail", "EDM Profile 最小孔槽应 fail")
    expect(checks["profile_edm_kerf"]["status"] == "pass", "EDM Profile kerf 0.2 应 pass")
    expect(not any(k.startswith(("sheet_", "laser_", "machining_", "turning_", "printing_")) for k in checks),
           "edm 混入其它工艺检查")

    # turning：壁厚/孔槽/内角规则；Profile 的深径比与深孔检查生效
    doc = make_doc(
        "turning",
        {"material": "铝合金6061", "wallThickness": 1.2, "internalCornerRadius": 0.5},
        [
            {"id": "base", "type": "box", "parameters": {"length": 60, "width": 30, "height": 30}},
            {"id": "h1", "type": "hole", "parameters": {"diameter": 6.0, "depth": 36.0}},
        ],
    )
    report = run_report(tmp, doc, "turning", profiles=[str(profiles_dir / "turning-generic.json")])
    checks = check_map(report)
    expect(report["status"] == "review_required", f"turning 顶层状态应为 review_required，实际 {report['status']}")
    expect(rule_ids(report) == {
        "turning_min_wall", "turning_min_feature", "turning_internal_corner_radius"
    }, "turning 有效规则不符")
    expect(checks["turning_min_wall"]["status"] == "pass", "turning 壁厚 1.2 应 pass")
    expect(checks["turning_min_feature"]["status"] == "pass", "turning 孔径 6.0 应 pass")
    expect(checks["turning_internal_corner_radius"]["status"] == "pass", "已声明内角半径应 pass")
    expect(checks["profile_turning_hole_depth_ratio"]["status"] == "fail", "深径比 6 > 5 应 fail")
    expect(checks["profile_turning_internal_corner"]["status"] == "pass", "内角半径 0.5 >= 0.4 应 pass")
    expect(not any(k.startswith(("sheet_", "laser_", "machining_", "edm_", "printing_")) for k in checks),
           "turning 混入其它工艺检查")

    # sheet_metal / laser_cutting / injection_molding：新增 Profile 均可加载并产生对应检查
    doc = make_doc(
        "sheet_metal",
        {"material": "冷轧钢板", "wallThickness": 2.0, "bendRadius": 1.8, "kFactor": 0.4},
    )
    report = run_report(tmp, doc, "sheet-profile", profiles=[str(profiles_dir / "sheet-metal-generic.json")])
    checks = check_map(report)
    expect(checks["profile_material_capability"]["status"] == "pass", "钣金材料应匹配 Profile")
    expect(checks["profile_bending_capability"]["status"] == "pass", "钣金折弯半径 1.8 应 pass")

    doc = make_doc("laser_cutting", {"material": "冷轧钢板", "wallThickness": 2.0, "kerf": 0.2})
    report = run_report(tmp, doc, "laser-profile", profiles=[str(profiles_dir / "laser-cutting-generic.json")])
    checks = check_map(report)
    expect(checks["profile_laser_kerf"]["status"] == "pass", "激光 kerf 0.2 应 pass")
    expect(checks["profile_equipment_envelope"]["status"] == "pass", "激光包络应 pass")

    doc = make_doc(
        "injection_molding",
        {
            "material": "ABS", "wallThickness": 1.5, "draftAngleDeg": 1.5, "ribThickness": 0.8,
            "maxWallThickness": 1.8, "ejectorWaterClearance": 25.0, "undercutCount": 0,
            "gateOnCosmeticFace": False,
        },
    )
    report = run_report(tmp, doc, "injection-profile", profiles=[str(profiles_dir / "injection-molding-generic.json")])
    checks = check_map(report)
    expect(checks["profile_material_capability"]["status"] == "pass", "注塑材料 ABS 应匹配 Profile")
    expect(checks["injection_draft_angle"]["status"] == "pass", "注塑拔模角 1.5 >= 1 应 pass")
    expect(checks["injection_rib_wall_ratio"]["status"] == "pass", "筋厚/壁厚 0.533 <= 0.6 应 pass")


def test_custom_pack_override(tmp: Path) -> None:
    custom = {
        "schema": "cadstudio.dfm-rules",
        "version": "1.0",
        "id": "cnc",
        "source": {"type": "custom", "name": "测试自定义 CNC"},
        "processes": ["machining"],
        "state": "active",
        "rules": {
            "machining_min_wall": {
                "type": "min_value",
                "field": "wallThickness",
                "threshold": 0.5,
                "severity": "high",
                "passStatus": "pass",
                "failStatus": "fail",
                "missingStatus": "fail",
                "passMessage": "自定义通过：{value:g} >= {threshold:g}",
                "failMessage": "自定义失败：低于 {threshold:g}",
                "missingMessage": "自定义缺失",
            }
        },
    }
    validation = validate_rule_pack(copy.deepcopy(custom))
    expect(validation["id"] == "cnc" and validation["sha256"], "自定义规则包校验失败")
    doc = make_doc(
        "machining",
        {"wallThickness": 1.2},
        [
            {"id": "base", "type": "box", "parameters": {"length": 20, "width": 10, "height": 2}},
            {"id": "h1", "type": "hole", "parameters": {"diameter": 1.0}},
        ],
    )
    # 同 id 自定义包替换整个内置 cnc 包：只保留自定义包里的规则
    report = run_report(tmp, doc, "machining-custom", rule_packs=[custom])
    checks = check_map(report)
    expect(rule_ids(report) == {"machining_min_wall"}, "同 id 包覆盖后应只剩自定义包规则")
    expect(checks["machining_min_wall"]["status"] == "pass", "自定义阈值 0.5 下壁厚 1.2 应 pass")
    expect("自定义通过" in checks["machining_min_wall"]["message"], "自定义文案未生效")
    expect(report["effectiveRules"]["machining_min_wall"]["threshold"] == 0.5, "effectiveRules 未反映覆盖阈值")

    # 不同 id 追加包：同 id 规则覆盖阈值，其它内置规则保留
    additive = copy.deepcopy(custom)
    additive["id"] = "custom-cnc"
    report = run_report(tmp, doc, "machining-additive", rule_packs=[additive])
    checks = check_map(report)
    expect(rule_ids(report) == {"machining_min_wall", "machining_min_drill", "machining_internal_corner_radius"}, "追加包不应挤掉其它默认规则")
    expect(checks["machining_min_wall"]["status"] == "pass", "追加包覆盖阈值 0.5 未生效")
    expect(checks["machining_min_drill"]["status"] == "warning", "追加包下默认小孔规则应保留")
    expect(checks["machining_min_drill"]["rulePack"] == "cnc", "默认小孔规则仍应归属 cnc 包")
    expect(checks["machining_min_wall"]["rulePack"] == "custom-cnc", "被覆盖规则应归属 custom-cnc 包")

    # 文件型自定义包
    pack_path = tmp / "cnc-custom.json"
    pack_path.write_text(json.dumps(additive, ensure_ascii=False), encoding="utf-8")
    report = run_report(tmp, doc, "machining-custom-file", rule_packs=[str(pack_path)])
    expect(check_map(report)["machining_min_wall"]["status"] == "pass", "文件型覆盖包未生效")


def test_invalid_packs(tmp: Path) -> None:
    valid = {
        "schema": "cadstudio.dfm-rules",
        "version": "1.0",
        "id": "custom-x",
        "source": {"type": "custom", "name": "bad"},
        "processes": ["machining"],
        "state": "active",
        "rules": {
            "x": {
                "type": "min_value",
                "field": "wallThickness",
                "threshold": 1.0,
                "severity": "high",
            }
        },
    }
    bad_cases = []
    bad_schema = copy.deepcopy(valid); bad_schema["schema"] = "unknown"
    bad_cases.append(("错误 schema", bad_schema))
    bad_unknown = copy.deepcopy(valid); bad_unknown["unexpected"] = 1
    bad_cases.append(("未知顶层字段", bad_unknown))
    bad_state = copy.deepcopy(valid); bad_state["state"] = "draft"
    bad_cases.append(("非法 state", bad_state))
    bad_empty = copy.deepcopy(valid); bad_empty["rules"] = {}
    bad_cases.append(("active 空规则", bad_empty))
    bad_threshold = copy.deepcopy(valid); bad_threshold["rules"]["x"]["threshold"] = "abc"
    bad_cases.append(("阈值非数字", bad_threshold))
    bad_rule_type = copy.deepcopy(valid); bad_rule_type["rules"]["x"]["type"] = "magic"
    bad_cases.append(("非法规则类型", bad_rule_type))
    for label, payload in bad_cases:
        try:
            validate_rule_pack(payload)
        except DfmRuleError:
            pass
        else:
            raise AssertionError(f"应拒绝非法规则包：{label}")

    try:
        load_rule_packs([valid, copy.deepcopy(valid)])
    except DfmRuleError:
        pass
    else:
        raise AssertionError("同批重复 id 应被拒绝")

    try:
        load_rule_pack_missing = tmp / "missing.json"
        load_rule_packs([str(load_rule_pack_missing)])
    except DfmRuleError:
        pass
    else:
        raise AssertionError("不存在的规则包路径应被拒绝")

    huge = tmp / "huge.json"
    huge.write_bytes(b"{" + b" " * (MAX_RULE_PACK_BYTES + 1) + b"}")
    try:
        load_rule_packs([str(huge)])
    except DfmRuleError:
        pass
    else:
        raise AssertionError("超过 1 MiB 的规则包应被拒绝")

    doc = make_doc("machining", {"wallThickness": 1.2})
    report = run_report(tmp, doc, "machining-invalid", rule_packs=[bad_schema])
    expect(report["status"] == "blocked", "非法规则包应使报告 blocked")
    expect(report["error_code"] == "dfm_invalid_rule_pack", f"错误码不符: {report.get('error_code')}")
    expect(check_map(report)["dfm_rule_pack_validation"]["status"] == "fail", "非法规则包应记录校验失败")

    # 仅含 reserved 包时找不到 active 规则包
    report = run_report(tmp, doc, "machining-no-active", rule_packs=[{
        "schema": "cadstudio.dfm-rules",
        "version": "1.0",
        "id": "cnc",
        "source": {"type": "custom", "name": "占位"},
        "processes": ["machining"],
        "state": "reserved",
        "rules": {},
    }])
    expect(report["status"] == "blocked", "active 包被 reserved 覆盖后应 blocked")
    expect(report["error_code"] == "dfm_missing_rule_pack", f"错误码不符: {report.get('error_code')}")


def test_profiles_op() -> None:
    core_py = ROOT / "packages" / "core" / "py"
    analysis_py = ROOT / "packages" / "analysis" / "py"
    for path in (str(core_py), str(analysis_py)):
        if path not in sys.path:
            sys.path.insert(0, path)
    import forge_server  # noqa: F401  # 安装 sw_forge_runtime 别名
    import ops_dfm

    result = ops_dfm.dfm_profiles({})
    expect(result.get("ok") is True, "dfm_profiles 应返回 ok")
    expect(any(item.get("id") == "cnc" for item in result.get("rulePacks", [])), "dfm_profiles 未返回 rulePacks")
    expect(str(result.get("rulesDir", "")).endswith("dfm\\rules") or str(result.get("rulesDir", "")).endswith("dfm/rules"), "dfm_profiles rulesDir 不符")
    profile_ids = {item.get("id") for item in result.get("profiles", [])}
    for expected_id in ("edm-generic", "turning-generic", "sheet-metal-generic",
                        "laser-cutting-generic", "injection-molding-generic"):
        expect(expected_id in profile_ids, f"dfm_profiles 缺少档位 {expected_id}")
    pack_states = {item.get("id"): item.get("state") for item in result.get("rulePacks", [])}
    expect(pack_states.get("edm") == "active" and pack_states.get("turning") == "active",
           "edm/turning 规则包应为 active")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="sw-forge-dfm-reg-") as raw:
        tmp = Path(raw)
        test_builtin_packs()
        test_process_reports(tmp)
        test_custom_pack_override(tmp)
        test_invalid_packs(tmp)
        test_profiles_op()
    print("OK: DFM rule pack regression passed (builtin/override/invalid/process reports/dfm_profiles)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())