# -*- coding: utf-8 -*-
"""SH（共享工具层）分层登记表——回答"这一层到底装什么、有哪些不许再加"。

背景
----
实测 SH 有 54 个模块 / 31,125 行，里面混着四种东西：通用件（路径、空间、网格、
录制、截图）、业务件（图纸/国标/DFM/建模步骤/草图校验）、纯数据表、包初始化。
混装是穿透的共同来源（§10.5 缺口 3）。本轮先"定名与定性"，不动文件位置；拆分
（业务件归 L2、通用件留 SH）属第十节 10.6 第 4 步的设计选择。

约定
----
- ``SH_MODULES`` 必须与实测归层结果一一对应：代码里有而表里没有 → 报"未登记分类"
  （新增共享件必须先定性）；表里有而代码里没有 → 报"幽灵条目"。
- ``business`` 类是唯一受数量约束的：上限 ``BUSINESS_BASELINE``，**只许减少**。
  想新增业务件，正确做法是放 L2（``ops_*``），不是往 SH 里塞。
- ``data`` 是纯表（能力清单/能力域/op 语义/不变量/支持等级/公差/本表本身），不含动作。
- ``generic`` 是跨域通用能力，可以同时被 L1/L2/GW 依赖。

字段：``category``（四类之一）+ ``note``（一句话说清它是什么）。
"""

SCHEMA_VERSION = "sw-forge.sh-layer-map/1"

CATEGORIES = ("generic", "business", "data", "pkgInit")

# 业务件上限：只许减少。减少后请把它调小，跑 --sync 会提示。
BUSINESS_BASELINE = 22

SH_MODULES = {
    "build_spec": {"category": "business", "note": "建模步骤 schema 与校验"},
    "dfm_profiles": {"category": "business", "note": "DFM 判定档位"},
    "dfm_review": {"category": "business", "note": "DFM 审查主流程"},
    "dfm_rules": {"category": "business", "note": "DFM 规则集"},
    "drawing_delivery": {"category": "business", "note": "出图交付流程编排"},
    "drawing_dim_layout": {"category": "business", "note": "尺寸标注摆放位置计算"},
    "drawing_dim_text": {"category": "business", "note": "尺寸数值到标注文本的格式化"},
    "drawing_layout_fit": {"category": "business", "note": "视图间距与版面拟合"},
    "drawing_missing_dims": {"category": "business", "note": "漏标尺寸检查"},
    "drawing_params": {"category": "business", "note": "图纸比例与参数折算"},
    "drawing_review": {"category": "business", "note": "图纸审查规则"},
    "drawing_structure_diff": {"category": "business", "note": "图纸结构差异比对"},
    "drawing_tech_template": {"category": "data", "note": "技术要求模板/尺寸链纯离线规则（零 COM）"},
    "dxf_svg": {"category": "business", "note": "DXF 转矢量图"},
    "export_pack": {"category": "business", "note": "导出打包（PackAndGo 收口）"},
    "gb_check": {"category": "business", "note": "国标工程图检查"},
    "gb_common": {"category": "business", "note": "国标公共规则"},
    "gb_dxf_reader": {"category": "business", "note": "国标 DXF 读取"},
    "gb_image_audit": {"category": "business", "note": "国标图像审查"},
    "gb_vector_audit": {"category": "business", "note": "国标矢量审查"},
    "hole_acceptance": {"category": "business", "note": "孔特征验收判定"},
    "sketch_gate": {"category": "business", "note": "草图约束与固定关系校验"},
    "view_rules": {"category": "business", "note": "派生视图规则（放大比例/剖切越界）"},
    "capabilities": {"category": "data", "note": "能力清单表"},
    "capability_domains": {"category": "data", "note": "能力域表（14 域）"},
    "domain_invariants": {"category": "data", "note": "领域不变量表"},
    "op_semantics": {"category": "data", "note": "op 语义表（契约第三段）"},
    "sh_layer_map": {"category": "data", "note": "本表：SH 分层登记"},
    "support_levels": {"category": "data", "note": "支持等级表"},
    "template_cache": {"category": "generic", "note": "原生模板缓存键/清单/LRU 与槽位校验"},
    "display_names": {"category": "generic", "note": "稳定契约键与中文展示名分层映射"},
    "tolerance_spec": {"category": "data", "note": "国标公差表与查询"},
    "artifact_ledger": {"category": "generic", "note": "产物归属簿"},
    "blender_mesh_io": {"category": "generic", "note": "Blender 网格互通"},
    "body_probe": {"category": "generic", "note": "实体几何探针"},
    "change_impact": {"category": "generic", "note": "改动影响面分析"},
    "doc_guard": {"category": "generic", "note": "文档打开/关闭护栏"},
    "doc_helpers": {"category": "generic", "note": "文档枚举与类型工具"},
    "doc_inspect": {"category": "generic", "note": "inspect 只读采集辅助（按节拆分）"},
    "doc_save": {"category": "generic", "note": "save 编排与保存守卫辅助（按流程拆分）"},
    "eval_summary": {"category": "generic", "note": "评测结果汇总"},
    "geom_assert": {"category": "generic", "note": "几何断言"},
    "geom_fingerprint": {"category": "generic", "note": "几何指纹"},
    "health_checks": {"category": "generic", "note": "环境与底座自检"},
    "mesh_geom": {"category": "generic", "note": "网格几何计算"},
    "mesh_io_extra": {"category": "generic", "note": "网格读写补充格式"},
    "mesh_repair": {"category": "generic", "note": "网格修补"},
    "paths": {"category": "generic", "note": "路径与目录口径"},
    "plan_gate": {"category": "generic", "note": "计划门"},
    "recorder": {"category": "generic", "note": "事件录制"},
    "recovery_policy": {"category": "generic", "note": "失败恢复策略"},
    "ref_analysis": {"category": "generic", "note": "参考几何分析"},
    "selection_guard": {"category": "generic", "note": "选择集护栏"},
    "semantic_select": {"category": "generic", "note": "语义选择"},
    "shot": {"category": "generic", "note": "视图截图"},
    "delete_impl": {"category": "generic", "note": "feat_delete 删除编排（按流程拆分）"},
    "pattern_impl": {"category": "generic", "note": "feat_pattern 线性/圆周编排（按流程拆分）"},
    "combine_impl": {"category": "generic", "note": "combine 实体合并编排（按流程拆分）"},
    "delivery_verify_impl": {"category": "generic", "note": "verify_delivery 交付核验编排（按流程拆分）"},
    "feature_edit_impl": {"category": "generic", "note": "feat_edit 统一特征编辑编排（按流程拆分）"},
    "mesh_tooth_impl": {"category": "generic", "note": "mesh_tooth_profile 齿形提取编排（按流程拆分）"},
    "ref_trace_impl": {"category": "generic", "note": "ref_trace 参考图追踪编排（按流程拆分）"},
    "assembly_impl": {"category": "generic", "note": "assembly 装配编排（按流程拆分）"},
    "capture_impl": {"category": "generic", "note": "capture 截图编排（按流程拆分）"},
    "doc_open_impl": {"category": "generic", "note": "open 文档打开编排（按流程拆分）"},
    "mirror_feature_impl": {"category": "generic", "note": "feat_mirror_feature 特征镜像编排（按流程拆分）"},
    "rib_impl": {"category": "generic", "note": "feat_rib 筋特征编排（按流程拆分）"},
    "pick_impl": {"category": "generic", "note": "feat_pick 选择集编排（按流程拆分）"},
    "fillet_impl": {"category": "generic", "note": "feat_fillet 圆角编排（按流程拆分）"},
    "hole_wizard_impl": {"category": "generic", "note": "hole_wizard 异型孔向导编排（按流程拆分）"},
    "project_curve_impl": {"category": "generic", "note": "feat_project_curve 投影曲线编排（按流程拆分）"},
    "doc_close_impl": {"category": "generic", "note": "close 文档关闭编排（按流程拆分）"},
    "draft_impl": {"category": "generic", "note": "feat_draft 拔模编排（按流程拆分）"},
    "drawing_section_impl": {"category": "generic", "note": "drawing_section 剖视图编排（按流程拆分）"},
    "view_impl": {"category": "generic", "note": "view 单视角截图编排（按流程拆分）"},
    "split_line_impl": {"category": "generic", "note": "feat_split_line 分割线编排（按流程拆分）"},
    "mirror_impl": {"category": "generic", "note": "feat_mirror 实体镜像编排（按流程拆分）"},
    "build_impl": {"category": "generic", "note": "build 建模步骤编排（按流程拆分）"},
    "status_impl": {"category": "generic", "note": "status 链路与文档状态汇总编排（按流程拆分）"},
    "doc_new_impl": {"category": "generic", "note": "new 新建并命名落盘编排（按流程拆分）"},
    "sketch_info_impl": {"category": "generic", "note": "sketch_info 草图只读回读编排（按流程拆分）"},
    "motion_impl": {"category": "generic", "note": "motion 运动算例分发编排（按流程拆分）"},
    "dev_close_impl": {"category": "generic", "note": "dev_close 测试件关闭清理编排（按流程拆分）"},
    "dev_new_impl": {"category": "generic", "note": "dev_new 测试件新建与预算闸编排（按流程拆分）"},
    "section_impl": {"category": "generic", "note": "section 剖面视图编排（按流程拆分）"},
    "drawing_export_impl": {"category": "generic", "note": "drawing_export 工程图导出编排（按流程拆分）"},
    "sketch_face_impl": {"category": "generic", "note": "sketch_face 实体面草图编排（按流程拆分）"},
    "sketch_offset_impl": {"category": "generic", "note": "sketch_offset 等距实体编排（按流程拆分）"},
    "sketch_convert_impl": {"category": "generic", "note": "sketch_convert 转换实体引用编排（按流程拆分）"},
    "sketch_mirror_impl": {"category": "generic", "note": "sketch_mirror 草图实体镜像编排（按流程拆分）"},
    "bom_impl": {"category": "generic", "note": "bom 物料明细编排（按流程拆分）"},
    "import_step_impl": {"category": "generic", "note": "import_step STEP 导入编排（按流程拆分）"},
    "hole_std_impl": {"category": "generic", "note": "hole_std 标准孔编排（按流程拆分）"},
    "feat_helix_impl": {"category": "generic", "note": "feat_helix 螺旋线编排（按流程拆分）"},
    "list_edges_impl": {"category": "generic", "note": "list_edges 边列表查询编排（按流程拆分）"},
    "dwg_bom_impl": {"category": "generic", "note": "dwg_bom 工程图明细表编排（按流程拆分）"},
    "material_impl": {"category": "generic", "note": "material 材料查询编排（按流程拆分）"},
    "bug_report_impl": {"category": "generic", "note": "bug_report 本地 Bug 报告编排（按流程拆分）"},
    "cosmetic_thread_impl": {"category": "generic", "note": "feat_cosmetic_thread 装饰螺纹编排（按流程拆分）"},
    "diag_tint_impl": {"category": "generic", "note": "diag_tint 颜色诊断编排（按流程拆分）"},
    "doc_delete_impl": {"category": "generic", "note": "delete 文档删除编排（按流程拆分）"},
    "drawing_tech_requirements_impl": {"category": "generic", "note": "drawing_tech_requirements 技术要求块编排（按流程拆分）"},
    "dwg_detail_view_impl": {"category": "generic", "note": "drawing_detail_view 局部放大视图编排（按流程拆分）"},
    "feat_flex_impl": {"category": "generic", "note": "feat_flex 柔性特征编排（按流程拆分）"},
    "feat_move_body_impl": {"category": "generic", "note": "feat_move_body 实体移动编排（按流程拆分）"},
    "file_folder_impl": {"category": "generic", "note": "file_folder 文件目录编排（按流程拆分）"},
    "health_check_impl": {"category": "generic", "note": "health_check 健康检查编排（按流程拆分）"},
    "lookup_api_impl": {"category": "generic", "note": "lookup_api API 查询编排（按流程拆分）"},
    "mesh_repair_impl": {"category": "generic", "note": "mesh_repair 网格修复编排（按流程拆分）"},
    "recover_impl": {"category": "generic", "note": "recover 恢复编排（按流程拆分）"},
    "ref_overlay_impl": {"category": "generic", "note": "ref_overlay 参考图叠加编排（按流程拆分）"},
    "reference_check_impl": {"category": "generic", "note": "reference_check 参考检查编排（按流程拆分）"},
    "selftest_impl": {"category": "generic", "note": "selftest 自检编排（按流程拆分）"},
    "sketch_cleanup_impl": {"category": "generic", "note": "sketch_cleanup 草图清理编排（按流程拆分）"},
    "surf_fill_impl": {"category": "generic", "note": "surf_fill 曲面填充编排（按流程拆分）"},
    "surf_trim_impl": {"category": "generic", "note": "surf_trim 曲面裁剪编排（按流程拆分）"},
    "template_reverse_impl": {"category": "generic", "note": "template_reverse 模板逆向编排（按流程拆分）"},
    "spatial": {"category": "generic", "note": "空间/向量计算"},
    "verification_summary": {"category": "generic", "note": "验证证据汇总"},
    "vision_gate": {"category": "generic", "note": "视觉门"},
    "work_card": {"category": "generic", "note": "工作卡"},
    "__init__": {"category": "pkgInit", "note": "dfm 子包初始化占位"},
}
