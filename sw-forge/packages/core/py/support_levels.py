# -*- coding: utf-8 -*-
"""工具 / op 支持等级单表（S2）。

- 唯一维护源：每个已注册 JS 工具和桥 op 恰好一条；新增工具/op 后跑
  `python scripts/contract.py --sync` 会被强制要求在此登记。
- 正式等级：stable / experimental / planned / deprecated；`beta` 只保留兼容值，
  禁止在本表手工登记。Beta 由 ForgeDock 扫描工具按累计成功使用不足 10 次生成，
  不改变正式支持等级，也不产生调用 warning。
- 非 stable 必填 reason；deprecated 必填 since 且 replacement 必须指向表内现存项。
- 导入时校验表结构；`contract.py --check` 再校验与代码注册表全覆盖/无多余。
- 运行时：`forge_server.run_op` 对 experimental/deprecated 成功回包非破坏性追加
  `warning`，`forge_mcp.py` 在统一调用回包里保留该字段；不改变 ok/data 主结构。
"""

LEVELS = ("stable", "beta", "experimental", "planned", "deprecated")

SUPPORT = {
    'assembly': {"level": 'stable'},
    'axis': {"level": 'stable'},
    'bom': {"level": 'stable'},
    'build': {"level": 'stable'},
    'bug_report': {"level": 'stable'},
    'capture': {"level": 'stable'},
    'census': {"level": 'stable'},
    'check_retention': {"level": 'stable'},
    'close': {"level": 'stable'},
    'combine': {"level": 'stable'},
    'cosmetic_thread': {"level": 'stable'},
    'delivery_audit': {"level": 'stable'},
    'dev_close': {"level": 'stable'},
    'dev_gate': {"level": 'stable'},
    'dev_list': {"level": 'stable'},
    'dev_new': {"level": 'stable'},
    'doc_delete': {"level": 'stable'},
    'diag_clear': {"level": 'stable'},
    'diag_tint': {"level": 'stable'},
    'dfm_profiles': {"level": 'stable'},
    'dfm_review': {"level": 'stable'},
    'doc_tree': {"level": 'stable'},
    'dimension': {"level": 'stable'},
    'drawing': {"level": 'stable'},
    'drawing_annotate': {"level": 'stable'},
    'drawing_check': {"level": 'stable'},
    'drawing_dimension': {"level": 'stable'},
    'drawing_dimensions': {"level": 'stable'},
    'drawing_export': {"level": 'stable'},
    'drawing_pick': {"level": 'stable'},
    'drawing_review': {"level": 'stable'},
    'drawing_section': {"level": 'stable'},
    'drawing_tech_requirements': {"level": 'stable'},
    'drawing_title': {"level": 'stable'},
    'drawing_tolerance': {"level": 'stable'},
    'drawing_roughness': {"level": 'stable'},
    'drawing_datum': {"level": 'stable'},
    'drawing_gtol': {"level": 'stable'},
    'dwg_bom': {"level": 'stable'},
    'dwg_balloon': {"level": 'stable'},
    'dwg_detail_view': {"level": 'stable'},
    'dwg_read_bom': {"level": 'stable'},
    'dwg_sheet': {"level": 'stable'},
    'export': {"level": 'stable'},
    'feat_chamfer': {"level": 'stable'},
    'feat_delete': {"level": 'stable'},
    'feat_dome': {"level": 'stable'},
    'feat_draft': {"level": 'stable'},
    'feat_edit': {"level": 'stable'},
    'feat_fillet': {"level": 'stable'},
    'feat_flex': {"level": 'stable'},
    'feat_move_body': {"level": 'stable'},
    'feat_helix': {"level": 'stable'},
    'feat_hole': {"level": 'stable'},
    'feat_mirror': {"level": 'stable'},
    'feat_pattern': {"level": 'stable'},
    'feat_pick': {"level": 'stable'},
    'feat_project_curve': {"level": 'stable'},
    'feat_rename': {"level": 'stable'},
    'feat_rib': {"level": 'stable'},
    'feat_shell': {"level": 'stable'},
    'feat_split_line': {"level": 'stable'},
    'feat_suppress': {"level": 'stable'},
    'feat_sweep_cut': {"level": 'stable'},
    'feat_unsuppress': {"level": 'stable'},
    'file_index': {"level": 'stable'},
    'file_rename': {"level": 'stable'},
    'file_folder': {"level": 'stable'},
    'final_rebuild': {"level": 'stable'},
    'gb_lookup': {"level": 'stable'},
    'get_props': {"level": 'stable'},
    'health_check': {"level": 'stable'},
    'hole_std': {"level": 'stable'},
    'hole_table': {"level": 'stable'},
    'hole_wizard': {"level": 'stable'},
    'hole_wizard_table': {"level": 'stable'},
    'inspect': {"level": 'stable'},
    'list_edges': {"level": 'stable'},
    'interference': {"level": 'stable'},
    'journal': {"level": 'stable'},
    'journal_mark': {"level": 'stable'},
    'library_part': {"level": 'stable'},
    'lookup_api': {"level": 'stable'},
    'material': {"level": 'stable'},
    'materials': {"level": 'stable'},
    'measure': {"level": 'stable'},
    'mesh_compare': {"level": 'stable'},
    'mesh_components': {"level": 'stable'},
    'mesh_convert': {"level": 'stable'},
    'blender_convert': {"level": 'stable'},
    'cad_to_mesh': {"level": 'stable'},
    'import_step': {"level": 'stable'},
    'mesh_repair': {"level": 'stable'},
    'mesh_import': {"level": 'stable'},
    'mesh_info': {"level": 'stable'},
    'body_isolate': {"level": 'stable'},
    'probe_fit': {"level": 'stable'},
    'ray_fit': {"level": 'stable'},
    'fit_audit': {"level": 'stable'},
    'reverse_compare': {"level": 'stable'},
    'clearance_scan': {"level": 'stable'},
    'mesh_shape_compare': {"level": 'stable'},
    'mesh_slice': {"level": 'stable'},
    'mesh_views': {"level": 'stable'},
    'mesh_tooth_profile': {"level": 'stable'},
    'mesh_to_surface': {"level": 'experimental', "reason": '版本不适配：SW2024 SurfaceFromMesh 恒失败，需 SW2022 及以下；未注册 JS 工具，仅保留 op 入口', "since": '0.2.3'},
    'motion': {"level": 'stable'},
    'new': {"level": 'stable'},
    'open': {"level": 'stable'},
    'param_check': {"level": 'stable'},
    'param_config': {"level": 'stable'},
    'param_equation': {"level": 'stable'},
    'param_list': {"level": 'stable'},
    'param_set': {"level": 'stable'},
    'plane': {"level": 'stable'},
    'probe': {"level": 'stable'},
    'recover': {"level": 'stable'},
    'redo': {"level": 'stable'},
    'ref_geometry': {"level": 'stable'},
    'ref_overlay': {"level": 'stable'},
    'ref_trace': {"level": 'stable'},
    'reference_check': {"level": 'stable'},
    'save': {"level": 'stable'},
    'section': {"level": 'stable'},
    'selftest': {"level": 'stable'},
    'set_props': {"level": 'stable'},
    'sheet_metal': {"level": 'stable'},
    'sketch_cleanup': {"level": 'stable'},
    'sketch_convert': {"level": 'stable'},
    'sketch_face': {"level": 'stable'},
    'sketch_info': {"level": 'stable'},
    'sketch_lengths': {"level": 'stable'},
    'sketch_mirror': {"level": 'stable'},
    'sketch_offset': {"level": 'stable'},
    'status': {"level": 'stable'},
    'study': {"level": 'stable'},
    'surf_extrude': {"level": 'stable'},
    'surf_fill': {"level": 'stable'},
    'surf_loft': {"level": 'stable'},
    'surf_net_blend': {"level": 'stable'},
    'surf_planar': {"level": 'stable'},
    'surf_revolve': {"level": 'stable'},
    'surf_stitch': {"level": 'stable'},
    'surf_sweep': {"level": 'stable'},
    'surf_thicken': {"level": 'stable'},
    'surf_trim': {"level": 'stable'},
    'sw_doc_get_props': {"level": 'stable'},
    'sw_doc_material': {"level": 'stable'},
    'sw_doc_materials': {"level": 'stable'},
    'sw_doc_set_props': {"level": 'stable'},
    'sw_doc_units': {"level": 'stable'},
    'sw_dwg_annotate': {"level": 'stable'},
    'sw_dwg_bom': {"level": 'stable'},
    'sw_dwg_balloon': {"level": 'stable'},
    'sw_dwg_check': {"level": 'stable'},
    'sw_dwg_detail_view': {"level": 'stable'},
    'sw_dwg_dimension': {"level": 'stable'},
    'sw_dwg_dimensions': {"level": 'stable'},
    'sw_dwg_export': {"level": 'stable'},
    'sw_dwg_pick': {"level": 'stable'},
    'sw_dwg_read_bom': {"level": 'stable'},
    'sw_dwg_review': {"level": 'stable'},
    'sw_dwg_section': {"level": 'stable'},
    'sw_dwg_tech_requirements': {"level": 'stable'},
    'sw_dwg_sheet': {"level": 'stable'},
    'sw_dwg_title': {"level": 'stable'},
    'sw_dwg_tolerance': {"level": 'stable'},
    'sw_dwg_roughness': {"level": 'stable'},
    'sw_dwg_datum': {"level": 'stable'},
    'sw_dwg_gtol': {"level": 'stable'},
    'sw_dwg_view': {"level": 'stable'},
    'sw_feat_chamfer': {"level": 'stable'},
    'sw_feat_cosmetic_thread': {"level": 'stable'},
    'sw_feat_dome': {"level": 'stable'},
    'sw_feat_draft': {"level": 'stable'},
    'sw_feat_edit_feature': {"level": 'stable'},
    'sw_feat_fillet': {"level": 'stable'},
    'sw_feat_flex': {"level": 'stable'},
    'sw_feat_move_body': {"level": 'stable'},
    'sw_feat_helix': {"level": 'stable'},
    'sw_feat_hole_std': {"level": 'stable'},
    'sw_feat_hole_table': {"level": 'stable'},
    'sw_feat_hole_wizard': {"level": 'stable'},
    'sw_feat_hole_wizard_table': {"level": 'stable'},
    'sw_feat_hole_simple': {"level": 'stable'},
    'sw_feat_list_edges': {"level": 'stable'},
    'sw_feat_mirror': {"level": 'stable'},
    'sw_feat_pattern': {"level": 'stable'},
    'sw_feat_pick': {"level": 'stable'},
    'sw_feat_probe': {"level": 'stable'},
    'sw_feat_project_curve': {"level": 'stable'},
    'sw_feat_shell': {"level": 'stable'},
    'sw_feat_split_line': {"level": 'stable'},
    'sw_feat_sweep_cut': {"level": 'stable'},
    'sw_feat_thread': {"level": 'stable'},
    'sw_feat_thread_table': {"level": 'stable'},
    'sw_forge_assembly': {"level": 'stable'},
    'sw_forge_axis': {"level": 'stable'},
    'sw_forge_bill_of_materials': {"level": 'stable'},
    'sw_forge_build': {"level": 'stable'},
    'sw_forge_capture': {"level": 'stable'},
    'sw_forge_close': {"level": 'stable'},
    'sw_forge_delivery_audit': {"level": 'stable'},
    'sw_forge_dfm_profiles': {"level": 'stable'},
    'sw_forge_dfm_review': {"level": 'stable'},
    'sw_forge_dimension': {"level": 'stable'},
    'sw_forge_export': {"level": 'stable'},
    'sw_forge_interference_detection': {"level": 'stable'},
    'sw_forge_library_part': {"level": 'stable'},
    'sw_forge_mass_properties': {"level": 'stable'},
    'sw_forge_measure_mesh': {"level": 'stable'},
    'sw_forge_motion': {"level": 'stable'},
    'sw_forge_new': {"level": 'stable'},
    'sw_forge_open': {"level": 'stable'},
    'sw_forge_redo': {"level": 'stable'},
    'sw_forge_ref_plane': {"level": 'stable'},
    'sw_forge_save': {"level": 'stable'},
    'sw_forge_section': {"level": 'stable'},
    'sw_forge_sheet_metal': {"level": 'stable'},
    'sw_forge_sketch_convert': {"level": 'stable'},
    'sw_forge_sketch_face': {"level": 'stable'},
    'sw_forge_sketch_mirror': {"level": 'stable'},
    'sw_forge_sketch_offset': {"level": 'stable'},
    'sw_forge_status': {"level": 'stable'},
    'sw_forge_undo': {"level": 'stable'},
    'sw_forge_view': {"level": 'stable'},
    'sw_gb_lookup': {"level": 'stable'},
    'sw_mesh_compare': {"level": 'stable'},
    'sw_mesh_components': {"level": 'stable'},
    'sw_mesh_convert': {"level": 'stable'},
    'sw_blender_convert': {"level": 'stable'},
    'sw_cad_to_mesh': {"level": 'stable'},
    'sw_import_step': {"level": 'stable'},
    'sw_mesh_repair': {"level": 'stable'},
    'sw_mesh_import': {"level": 'stable'},
    'sw_mesh_info': {"level": 'stable'},
    'sw_mesh_shape_compare': {"level": 'stable'},
    'sw_mesh_slice': {"level": 'stable'},
    'sw_mesh_tooth_profile': {"level": 'stable'},
    'sw_mesh_views': {"level": 'stable'},
    'sw_param_check': {"level": 'stable'},
    'sw_param_config': {"level": 'stable'},
    'sw_param_equation': {"level": 'stable'},
    'sw_param_list': {"level": 'stable'},
    'sw_param_set': {"level": 'stable'},
    'sw_reference_check': {"level": 'stable'},
    'sw_surf_fill': {"level": 'stable'},
    'sw_surf_knit': {"level": 'stable'},
    'sw_surf_loft': {"level": 'stable'},
    'sw_surf_net_blend': {"level": 'stable'},
    'sw_surf_revolve': {"level": 'stable'},
    'sw_surf_sweep': {"level": 'stable'},
    'sw_surf_thicken': {"level": 'stable'},
    'sw_surf_trim': {"level": 'stable'},
    'template_reverse': {"level": 'stable'},
    'thread': {"level": 'stable'},
    'thread_table': {"level": 'stable'},
    'undo': {"level": 'stable'},
    'units': {"level": 'stable'},
    'verify_delivery': {"level": 'stable'},
    'view': {"level": 'stable'},
    'win_frame': {"level": 'stable'},
}


def validate_table(table=None):
    """表内结构校验；有问题抛 ValueError，返回规范化后的表。"""
    table = SUPPORT if table is None else table
    if not isinstance(table, dict) or not table:
        raise ValueError("support_levels 表必须是非空 dict")
    problems = []
    for name, entry in table.items():
        if not isinstance(name, str) or not name:
            problems.append("非法键 %r" % (name,))
            continue
        if not isinstance(entry, dict):
            problems.append("%s：值必须是对象" % name)
            continue
        level = entry.get("level")
        if level not in LEVELS:
            problems.append("%s：level=%r 不在 %s" % (name, level, "/".join(LEVELS)))
            continue
        reason = str(entry.get("reason") or "").strip()
        if level != "stable" and not reason:
            problems.append("%s：%s 必填 reason" % (name, level))
        if level == "deprecated":
            if not str(entry.get("since") or "").strip():
                problems.append("%s：deprecated 必填 since" % name)
            repl = str(entry.get("replacement") or "").strip()
            if not repl:
                problems.append("%s：deprecated 必填 replacement" % name)
            elif repl == name:
                problems.append("%s：replacement 不能指向自己" % name)
            elif repl not in table:
                problems.append("%s：replacement=%s 不在表内" % (name, repl))
    if problems:
        raise ValueError("support_levels 校验失败：" + "；".join(problems[:8]))
    return table


def entry(name):
    return SUPPORT.get(str(name or ""))


def level(name):
    item = entry(name)
    return item.get("level") if item else None


def details(name):
    item = entry(name)
    return dict(item) if item else None


def warning_for(name):
    """非 stable 项的一段提示；stable/未登记返回空串。"""
    item = entry(name)
    if not item:
        return ""
    lv = item.get("level")
    if lv == "stable":
        return ""
    bits = ["%s 支持等级 %s" % (name, lv)]
    if item.get("since"):
        bits.append("since %s" % item["since"])
    if item.get("reason"):
        bits.append(str(item["reason"]))
    if item.get("replacement"):
        bits.append("请改用 %s" % item["replacement"])
    return "；".join(bits)


def _append_text(existing, extra):
    existing = str(existing or "").strip()
    if not extra:
        return existing
    if not existing:
        return extra
    if extra in existing:
        return existing
    return existing + "；" + extra


def merge_warning(body, name):
    """把支持等级 warning 非破坏性合并进 data 对象（dict）并返回；非 dict 原样返回。"""
    extra = warning_for(name)
    if not extra or not isinstance(body, dict):
        return body
    body["warning"] = _append_text(body.get("warning"), extra)
    return body


def apply_warning(reply, name):
    """成功回包非破坏性追加 support warning：顶层 + data(dict) 都保留。"""
    if not isinstance(reply, dict) or not reply.get("ok"):
        return reply
    extra = warning_for(name)
    if not extra:
        return reply
    reply["warning"] = _append_text(reply.get("warning"), extra)
    if isinstance(reply.get("data"), dict):
        merge_warning(reply["data"], name)
    return reply


# 导入时校验表结构：单表写错直接让导入失败，不把坏元数据带进运行期。
validate_table()

if __name__ == "__main__":
    from collections import Counter
    counts = Counter(v.get("level") for v in SUPPORT.values())
    print("支持等级表：%d 项 %s" % (len(SUPPORT), dict(sorted(counts.items()))))
    for k, v in SUPPORT.items():
        if v.get("level") != "stable":
            print("  [%s] %s：%s" % (v["level"], k, v.get("reason", "")))
