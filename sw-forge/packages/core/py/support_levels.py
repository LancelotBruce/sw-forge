# -*- coding: utf-8 -*-
"""工具 / op 支持等级单表（S2）。

- 唯一维护源：每个已注册 JS 工具和桥 op 恰好一条；新增工具/op 后跑
  `python scripts/contract.py --sync` 会被强制要求在此登记。
- 五级：stable / beta / experimental / planned / deprecated。
- 非 stable 必填 reason；deprecated 必填 since 且 replacement 必须指向表内现存项。
- 导入时校验表结构；`contract.py --check` 再校验与代码注册表全覆盖/无多余。
- 运行时：`forge_server.run_op` 对 beta/experimental/deprecated 成功回包非破坏性追加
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
    'doc_delete': {"level": 'beta', "reason": 'P10 永久删文档：confirm=true 门控，仅删已保存且已关闭（或 close=true 关闭并回读）的 .sldprt/.sldasm/.slddrw，拒绝脏文档/文件锁/非原生类型；离线回归通过，SolidWorks 打开文档关闭路径实机待验收', "since": '0.2.7'},
    'diag_clear': {"level": 'beta', "reason": '新增诊断清色：扫描面/体清材质覆盖并回读，当前仅在 SW2025 曲面件实测', "since": '0.2.4'},
    'diag_tint': {"level": 'beta', "reason": '新增诊断着色：面/体临时上色用于分面校验，当前仅在 SW2025 曲面件实测', "since": '0.2.4'},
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
    'drawing_tech_requirements': {"level": 'beta', "reason": '2026-12-31 新增技术要求块：T29 模板渲染 + InsertNote 写入 + 逐行回读闭环，离线回归通过，实机待验证', "since": '0.2.6'},
    'drawing_title': {"level": 'stable'},
    'drawing_tolerance': {"level": 'stable'},
    'drawing_roughness': {"level": 'stable'},
    'drawing_datum': {"level": 'stable'},
    'drawing_gtol': {"level": 'stable'},
    'dwg_bom': {"level": 'stable'},
    'dwg_balloon': {"level": 'beta', "reason": '2026-12-29 新增手工补球标，行星齿轮箱总装实机验证'},
    'dwg_detail_view': {"level": 'stable'},
    'dwg_read_bom': {"level": 'stable'},
    'dwg_sheet': {"level": 'stable'},
    'export': {"level": 'stable'},
    'feat_chamfer': {"level": 'stable'},
    'feat_delete': {"level": 'stable'},
    'feat_dome': {"level": 'stable'},
    'feat_draft': {"level": 'stable'},
    'feat_edit': {"level": 'beta', "reason": '统一编辑仅支持已接入的标量策略；圆角/倒角/拉伸/旋转/拔模/阵列/圆顶/螺旋线/异型孔/扫描/扫描切除/钣金基体法兰厚度/旋转曲面角度等已接入，镜像/分割线/投影曲线/放样/弯曲（Bending）等非标量特征返回删除重建指引，其他钣金/曲面特征明确拒绝', "since": '0.2.3'},
    'feat_fillet': {"level": 'stable'},
    'feat_flex': {"level": 'beta', "reason": '仅验证基础弯曲创建；Bending 无 GetDefinition/专用数据对象，D1/D2 不驱动几何，改变形参数请删除后用 feat_flex 重建', "since": '0.2.3'},
    'feat_move_body': {"level": 'stable'},
    'feat_helix': {"level": 'stable'},
    'feat_hole': {"level": 'stable'},
    'feat_mirror': {"level": 'stable'},
    'feat_pattern': {"level": 'stable'},
    'feat_pick': {"level": 'stable'},
    'feat_project_curve': {"level": 'stable'},
    'feat_rename': {"level": 'stable'},
    'feat_rib': {"level": 'beta', "reason": '新增筋特征（InsertRib）；支持整草图/草图段选择、单双侧与拔模参数，已按支座练习件实机建模验证', "since": '0.2.5'},
    'feat_shell': {"level": 'stable'},
    'feat_split_line': {"level": 'stable'},
    'feat_suppress': {"level": 'stable'},
    'feat_sweep_cut': {"level": 'beta', "reason": '实体轮廓本机不可用（SWEEP_CUT_NO_SOLID_PROFILE）；仅空心/圆截面+路径场景已验证', "since": '0.2.3'},
    'feat_unsuppress': {"level": 'stable'},
    'file_index': {"level": 'stable'},
    'file_rename': {"level": 'stable'},
    'file_folder': {"level": 'stable'},
    'final_rebuild': {"level": 'beta', "reason": 'T58 定稿重建：plan 只读方案、verify 容差校验、apply 备份原子替换可用；M2 首版规则重建（facts/棱柱拉伸+简单圆孔/同轴台阶回转体/面覆盖率）已接入，复杂特征待后续切片', "since": '0.2.7'},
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
    'mesh_components': {"level": 'beta', "reason": '离线 STL/3MF/OBJ/PLY/OFF/GLB/glTF 拆件统计；几何口径已合成测试与 PhoneStands 三档 3MF 实测，更多 CAD 导出器格式待覆盖', "since": '0.2.3'},
    'mesh_convert': {"level": 'beta', "reason": '离线多格式网格转 STL/3MF（OBJ/PLY/OFF/GLB/glTF + 既有 STL/3MF），写后回读校验面数与包围盒；CAD 实体与 Blender 重格式走原生/外部适配器', "since": '0.2.4'},
    'blender_convert': {"level": 'beta', "reason": '可选 Blender 适配器：BLEND/FBX/DAE/USD 等与通用网格互转；依赖本机 Blender，已在 Blender 5.3.1 实机验证 OBJ/FBX/BLEND/GLB/STL/PLY', "since": '0.2.4'},
    'cad_to_mesh': {"level": 'beta', "reason": 'SolidWorks 经 GetImportFileData+LoadFile4 导入 STEP/IGES 并导出 STL，写后回读校验；STEP 已实机验证，IGES 同路径待样本', "since": '0.2.4'},
    'import_step': {"level": 'beta', "reason": 'SolidWorks 将 STEP/IGES 导入为可编辑零件并另存 .sldprt（关 3D Interconnect、多实体作零件数据），校验零件类型/实体数并回读；STEP/IGES 实机待验收', "since": '0.2.5'},
    'mesh_repair': {"level": 'beta', "reason": '离线网格修复：焊接去重/法线朝外（内腔反向）/补洞/流形边折叠减面，写后回读并报告前后统计；离线回归通过，SolidWorks 与真实打印切片器实机待验收', "since": '0.2.5'},
    'mesh_import': {"level": 'stable'},
    'mesh_info': {"level": 'stable'},
    'body_isolate': {"level": 'beta', "reason": 'T60 离线封装：按 Body 索引/名称只显示、隐藏、恢复实体，供隔离观察；实机验收待验证', "since": '0.2.6'},
    'probe_fit': {"level": 'beta', "reason": 'T60 离线封装：SelectByRay + GetTessTriangles 径向采样并拟合圆/圆弧+平边/平面，输出中心/直径/残差/置信度；SW2025 实机待验证', "since": '0.2.6'},
    'ray_fit': {"level": 'beta', "reason": 'T60 离线封装：probe_fit 的别名，单射线/轴向/径向拟合测量；SW2025 实机待验证', "since": '0.2.6'},
    'fit_audit': {"level": 'beta', "reason": 'T60 离线封装：同轴轴-孔配对审计，输出径向间隙/插入量/孔底余量/过盈区域；纯离线回归通过，实机待验证', "since": '0.2.6'},
    'reverse_compare': {"level": 'beta', "reason": 'T60 离线封装：源 Body/网格与目标件的体积/bbox/关键截面/孔轴特征门禁；离线回归通过，实机待验证', "since": '0.2.6'},
    'clearance_scan': {"level": 'beta', "reason": 'T60 离线封装：静态间隙/干涉与设计允许过盈区分、旋转扫掠碰撞与倒圆/倒角区域提示；离线回归通过，实机待验证', "since": '0.2.6'},
    'mesh_shape_compare': {"level": 'beta', "reason": '离线三视图轮廓 IoU + 高度场 + 包围盒对比，仅投影形状证据，非 CAD 拓扑真值；已用 PhoneStands 数据验证', "since": '0.2.3'},
    'mesh_slice': {"level": 'beta', "reason": '离线轴对齐平面切片与闭合轮廓/面积计算；已用合成几何与 PhoneStands 实测，复杂自交/共面孔未全场景验证', "since": '0.2.3'},
    'mesh_views': {"level": 'beta', "reason": '离线三视图轮廓栅格出图，供人工/视觉复核；不是带材质光照的完整渲染', "since": '0.2.3'},
    'mesh_tooth_profile': {"level": 'beta', "reason": '离线齿形/齿廓参数识别：轴向截面闭合环按质心转极坐标 r(θ)，FFT 求齿数 N 与角周期，扇区中位数取齿顶/齿根，r(θ) 中位数反推分度圆与模数候选，按 14.5°/20°/25° 拟合渐开线输出最小残差压力角与拟合误差，沿轴向多截面相位解缠反算螺旋角；非齿轮返回 recognized:false；不测变位系数/齿距累积误差', "since": '0.2.6'},
    'mesh_to_surface': {"level": 'experimental', "reason": '版本不适配：SW2024 SurfaceFromMesh 恒失败，需 SW2022 及以下；未注册 JS 工具，仅保留 op 入口', "since": '0.2.3'},
    'motion': {"level": 'beta', "reason": '仅作用于装配体；本机 SaveToAVI 恒回 false，动画导出路径受限', "since": '0.2.3'},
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
    'ref_overlay': {"level": 'beta', "reason": '离线图像启发式轮廓叠图，IoU 受渲染与参考图质量影响，非几何真值', "since": '0.2.3'},
    'ref_trace': {"level": 'beta', "reason": '离线图像启发式描边，依赖参考图质量，输出仅作轮廓参考', "since": '0.2.3'},
    'reference_check': {"level": 'beta', "reason": '通用参考核验：网格参考自动量化，图片/图纸/文档/CAD 原生列为 unverified；阈值软配置默认不阻断，已离线实测', "since": '0.2.3'},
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
    'sw_dwg_balloon': {"level": 'beta', "reason": '2026-12-29 新增手工补球标，行星齿轮箱总装实机验证'},
    'sw_dwg_check': {"level": 'stable'},
    'sw_dwg_detail_view': {"level": 'stable'},
    'sw_dwg_dimension': {"level": 'stable'},
    'sw_dwg_dimensions': {"level": 'stable'},
    'sw_dwg_export': {"level": 'stable'},
    'sw_dwg_pick': {"level": 'stable'},
    'sw_dwg_read_bom': {"level": 'stable'},
    'sw_dwg_review': {"level": 'stable'},
    'sw_dwg_section': {"level": 'stable'},
    'sw_dwg_tech_requirements': {"level": 'beta', "reason": '2026-12-31 新增技术要求块工具（T29 模板），离线回归通过，实机待验证', "since": '0.2.6'},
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
    'sw_feat_edit_feature': {"level": 'beta', "reason": '统一编辑仅支持已接入的标量策略；圆角/倒角/拉伸/旋转/拔模/阵列/圆顶/螺旋线/异型孔/扫描/扫描切除/钣金基体法兰厚度/旋转曲面角度等已接入，镜像/分割线/投影曲线/放样/弯曲（Bending）等非标量特征返回删除重建指引，其他钣金/曲面特征明确拒绝', "since": '0.2.3'},
    'sw_feat_fillet': {"level": 'stable'},
    'sw_feat_flex': {"level": 'beta', "reason": '仅验证基础弯曲创建；Bending 无 GetDefinition/专用数据对象，D1/D2 不驱动几何，改变形参数请删除后用 feat_flex 重建', "since": '0.2.3'},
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
    'sw_feat_sweep_cut': {"level": 'beta', "reason": '实体轮廓本机不可用（SWEEP_CUT_NO_SOLID_PROFILE）；仅空心/圆截面+路径场景已验证', "since": '0.2.3'},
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
    'sw_forge_motion': {"level": 'beta', "reason": '对应 core 装配域 motion op：运动算例列表/配置/马达/计算/播放/结果采样；行星齿轮箱实机验证时长/帧率/循环与旋转马达，线性马达与 AVI 导出未全量验收', "since": '0.2.6'},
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
    'sw_mesh_components': {"level": 'beta', "reason": '对应离线 mesh_components：STL/3MF/OBJ/PLY/OFF/GLB/glTF 拆件统计；已离线合成与 PhoneStands 实测', "since": '0.2.3'},
    'sw_mesh_convert': {"level": 'beta', "reason": '对应离线 mesh_convert：多格式网格转 STL/3MF 并写后回读校验；已离线合成与真实 GLB 样本实测', "since": '0.2.4'},
    'sw_blender_convert': {"level": 'beta', "reason": '对应 Blender 适配器：BLEND/FBX/DAE/USD 等与通用网格互转；依赖本机 Blender，Blender 5.3.1 实测通过', "since": '0.2.4'},
    'sw_cad_to_mesh': {"level": 'beta', "reason": '对应 SolidWorks 外来 CAD 导入：STEP/IGES → STL 并写后回读校验；STEP 已实机验证', "since": '0.2.4'},
    'sw_import_step': {"level": 'beta', "reason": '对应 import_step：STEP/IGES 可编辑导入并另存 .sldprt、校验实体数；实机待验收', "since": '0.2.5'},
    'sw_mesh_repair': {"level": 'beta', "reason": '对应离线 mesh_repair：去重/法线/补洞/减面与修复前后报告；离线回归通过，实机待验收', "since": '0.2.5'},
    'sw_mesh_import': {"level": 'stable'},
    'sw_mesh_info': {"level": 'stable'},
    'sw_mesh_shape_compare': {"level": 'beta', "reason": '对应离线 mesh_shape_compare：三视图 IoU/高度场/包围盒对比与差异图；非拓扑真值', "since": '0.2.3'},
    'sw_mesh_slice': {"level": 'beta', "reason": '对应离线 mesh_slice：任意轴向平面切片轮廓与面积；复杂自交/共面孔待扩展验证', "since": '0.2.3'},
    'sw_mesh_tooth_profile': {"level": 'beta', "reason": '对应离线 mesh_tooth_profile：极坐标重采样+FFT 齿数、齿顶/齿根/分度圆/模数、渐开线候选压力角与残差、多截面相位解缠螺旋角；非齿形返回 recognized:false（不抛错），不测变位系数', "since": '0.2.6'},
    'sw_mesh_views': {"level": 'beta', "reason": '对应离线 mesh_views：三视图轮廓 PNG，仅作视觉/人工复核证据', "since": '0.2.3'},
    'sw_param_check': {"level": 'stable'},
    'sw_param_config': {"level": 'stable'},
    'sw_param_equation': {"level": 'stable'},
    'sw_param_list': {"level": 'stable'},
    'sw_param_set': {"level": 'stable'},
    'sw_reference_check': {"level": 'beta', "reason": '对应 reference_check：通用参考集合核验；网格自动量化，图片/图纸/文档/CAD 列 unverified，阈值软配置', "since": '0.2.3'},
    'sw_surf_fill': {"level": 'stable'},
    'sw_surf_knit': {"level": 'stable'},
    'sw_surf_loft': {"level": 'stable'},
    'sw_surf_net_blend': {"level": 'stable'},
    'sw_surf_revolve': {"level": 'stable'},
    'sw_surf_sweep': {"level": 'stable'},
    'sw_surf_thicken': {"level": 'stable'},
    'sw_surf_trim': {"level": 'stable'},
    'template_reverse': {"level": 'beta', "reason": '待装转正：模板逆向清单（特征树/草图段含弧转向与过点/驱动尺寸/基准面）+ 断链接派生重建；重建是几何级派生等价，不是逐特征重画', "since": '0.2.4'},
    'thread': {"level": 'stable'},
    'thread_table': {"level": 'stable'},
    'undo': {"level": 'stable'},
    'units': {"level": 'stable'},
    'verify_delivery': {"level": 'stable'},
    'view': {"level": 'stable'},
    'win_frame': {"level": 'beta', "reason": '依赖 Win32 ShowWindow 隐藏主框架，粘滞 UI 状态需 sticky_rehide 兜底', "since": '0.2.3'},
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
