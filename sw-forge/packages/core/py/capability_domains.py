# -*- coding: utf-8 -*-
"""能力域 → 后端实现 的唯一来源（给 scripts/contract.py 读，勿在别处另抄一份）。

口径说明
--------
- **能力域**是干活的人（和模型）眼里的能力分组，回答"我要干这件事该找哪些 op"。
- **后端**不是手写的，由能力域点名的 op 反查出来：op 属于哪个包、落在哪个 `ops_*.py`，
  `contract.py` 生成 `contract.json` 的 `domains` 段时一并算出，避免两份口径。
- **每个 op 必须且只能属于一个能力域**：漏一个，契约门报"未归属能力域"；写重复，
  报"重复归属"。这样新增 op 时忘了归域会当场红，不会悄悄沉底。
- 归域原则是"谁负责把这件事做成"，不是"谁碰了这份数据"：
  例如 `clearance_scan` / `fit_audit` / `probe_fit` / `ray_fit` 落在 mesh 包，
  但它们的活是量间隙、判配合，所以归「测量与校核」而不是「逆向重建」。
"""

DOMAIN_ORDER = (
    "文档与生命周期",
    "草图与基准",
    "特征建模",
    "曲面建模",
    "钣金",
    "装配与运动",
    "工程图",
    "逆向与网格",
    "测量与校核",
    "参数与表格",
    "分析校核",
    "交付与审计",
    "视图与视觉",
    "诊断与开发",
)

DOMAINS = {
    "文档与生命周期": {
        "desc": "新建/打开/保存/关闭、文档树与文件操作、单位与材质、撤销重做与恢复",
        "ops": [
            "close", "doc_delete", "doc_tree", "file_folder", "file_index", "file_rename",
            "get_props", "library_part", "material", "materials", "new", "open", "recover",
            "redo", "save", "set_props", "status", "undo", "units",
        ],
    },
    "草图与基准": {
        "desc": "基准面/轴/尺寸，草图创建转换镜像偏移，草图清理与信息",
        "ops": [
            "axis", "dimension", "plane", "sketch_convert", "sketch_face", "sketch_lengths",
            "sketch_mirror", "sketch_offset", "sketch_cleanup", "sketch_info",
        ],
    },
    "特征建模": {
        "desc": "拉伸/旋转/扫掠/放样/切除/圆角/倒角/筋/抽壳/拔模/阵列/镜像/孔/螺纹与特征编辑",
        "ops": [
            "build", "combine",
            "cosmetic_thread", "feat_chamfer", "feat_delete", "feat_dome", "feat_draft",
            "feat_edit", "feat_fillet", "feat_flex", "feat_helix", "feat_hole", "feat_mirror",
            "feat_move_body", "feat_pattern", "feat_pick", "feat_project_curve", "feat_rename",
            "feat_rib", "feat_shell", "feat_split_line", "feat_suppress", "feat_sweep_cut",
            "feat_unsuppress", "hole_std", "hole_table", "hole_wizard", "hole_wizard_table",
            "list_edges", "probe", "thread", "thread_table",
        ],
    },
    "曲面建模": {
        "desc": "曲面拉伸/旋转/扫掠/放样/填充/网格面/拼接/裁剪/加厚",
        "ops": [
            "surf_extrude", "surf_fill", "surf_loft", "surf_net_blend", "surf_planar",
            "surf_revolve", "surf_stitch", "surf_sweep", "surf_thicken", "surf_trim",
        ],
    },
    "钣金": {
        "desc": "钣金件建模与展开",
        "ops": ["sheet_metal"],
    },
    "装配与运动": {
        "desc": "装配体组织、配合、运动算例与干涉",
        "ops": ["assembly", "motion", "study"],
    },
    "工程图": {
        "desc": "工程图视图/标注/公差/粗糙度/明细表/图框标题栏/评审与导出",
        "ops": [
            "drawing",
            "drawing_annotate", "drawing_check", "drawing_datum", "drawing_dimension",
            "drawing_dimensions", "drawing_export", "drawing_gtol", "drawing_pick",
            "drawing_review", "drawing_roughness", "drawing_section", "drawing_tech_requirements", "drawing_title",
            "drawing_tolerance", "dwg_balloon", "dwg_bom", "dwg_detail_view", "dwg_read_bom",
            "dwg_sheet", "gb_lookup",
        ],
    },
    "逆向与网格": {
        "desc": "网格导入/修复/转换/切片/分件，参考几何与参考叠图，模板逆向与定稿重建",
        "ops": [
            "final_rebuild", "ref_geometry", "ref_overlay", "ref_trace", "template_reverse",
            "blender_convert", "body_isolate", "cad_to_mesh", "import_step", "mesh_compare",
            "mesh_components", "mesh_convert", "mesh_import", "mesh_info", "mesh_repair",
            "mesh_shape_compare", "mesh_slice", "mesh_to_surface", "mesh_tooth_profile",
            "mesh_views", "reverse_compare",
        ],
    },
    "测量与校核": {
        "desc": "尺寸/包围盒/干涉普查，间隙扫描与配合审计，射线拟合与探针拟合",
        "ops": [
            "census", "inspect", "interference", "measure",
            "clearance_scan", "fit_audit", "probe_fit", "ray_fit",
        ],
    },
    "参数与表格": {
        "desc": "参数表读写、方程与配置",
        "ops": ["param_check", "param_config", "param_equation", "param_list", "param_set"],
    },
    "分析校核": {
        "desc": "可制造性（DFM）评审与参考件检查",
        "ops": ["dfm_profiles", "dfm_review", "reference_check"],
    },
    "交付与审计": {
        "desc": "导出落地、交付复核、交付审计、BOM 与保留策略",
        "ops": ["bom", "check_retention", "delivery_audit", "export", "verify_delivery"],
    },
    "视图与视觉": {
        "desc": "视图切换与剖切、截图抓图、窗框，以及着色/样式状态机（diag_tint 一套）",
        "ops": ["capture", "diag_clear", "diag_tint", "section", "view", "win_frame"],
    },
    "诊断与开发": {
        "desc": "健康自检、自我测试、接口查询、记事与问题上报、开发期开关与实例管理",
        "ops": [
            "bug_report", "dev_close", "dev_gate", "dev_list", "dev_new", "health_check",
            "journal", "journal_mark", "lookup_api", "selftest",
        ],
    },
}
