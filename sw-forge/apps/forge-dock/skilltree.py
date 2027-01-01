# -*- coding: utf-8 -*-
"""SW Forge 开发进度 · 内嵌技能树。

数据默认实时扫描仓库源码（也支持回退读 contract.json）；本模块负责：
  1. 把能力包 → 功能分叉 → 技能叶/op-only 技能整理成树；
  2. 用 PySide6 自绘一张可折叠、可搜索、可悬停查看详情的流程树。
ForgeDock 只是旁路展示，不执行任何建模 op，也不修改 contract.json。
"""
from __future__ import annotations

import importlib.util
import json
import re
import time
from pathlib import Path

from PySide6.QtCore import Qt, QRectF, QPointF, Signal
from PySide6.QtGui import (QColor, QCursor, QFont, QFontMetrics, QPainter, QPainterPath, QPen,
                           QLinearGradient, QPolygonF)
from PySide6.QtWidgets import QWidget, QToolTip

import theme
import slim_marks

# 主干（能力包）→ 枝干（功能域）。叶节点顺序沿用人工整理后的阅读顺序；
# 每个分支为 (中文名, 一句话说明, 技能名列表)；若 contract.json 以后新增技能，
# 会落到对应包的「未归类」分支，不会崩。
PACKAGES = [
    {
        "key": "core", "title": "核心基础", "label": "核心基础", "tech": "sw-forge", "badge": "核心包",
        "desc": "文档读写、草图与建模、装配检查、材料、视图交付与开发诊断",
        "color": "#3B82F6",
        "branches": [
            ("文件与文档", "新建、打开、保存、导出、属性与文件组织", [
                "sw_forge_new", "sw_forge_open", "sw_forge_save", "sw_forge_close",
                "sw_forge_status", "sw_forge_export",
                "sw_doc_get_props", "sw_doc_set_props", "sw_doc_units",
                "file_index", "file_rename", "file_folder",
            ]),
            ("草图与建模", "草图绘制、尺寸、转换/偏移/镜像与拉伸建模", [
                "sw_forge_build", "sw_forge_dimension", "sw_forge_sketch_face",
                "sw_forge_sketch_convert", "sw_forge_sketch_offset",
                "sw_forge_sketch_mirror", "sketch_lengths",
            ]),
            ("参考几何", "基准面、基准轴与参考几何", [
                "sw_forge_ref_plane", "sw_forge_axis", "ref_geometry",
            ]),
            ("编辑与撤销", "撤销与重做", [
                "sw_forge_undo", "sw_forge_redo",
            ]),
            ("装配、运动与实体", "装配、干涉检查、BOM、运动算例与实体布尔。行星齿轮系：4 gear 足够（勿强求 6 gear、勿给行星架加限位防支路）；reverse 以实际驱动方向为准；运动副保存用 Save2(1)（save rebuild:false）；干涉后重开并 rebind_doc:true", [
                "sw_forge_assembly", "sw_forge_interference_detection",
                "sw_forge_bill_of_materials", "sw_forge_motion", "combine",
            ]),
            ("测量与分析", "质量属性、离线网格测量、设计研究与特征树回读", [
                "sw_forge_mass_properties", "sw_forge_measure_mesh",
                "study", "doc_tree",
            ]),
            ("交付核验", "交付审计、保留检查、闸门统计与交付证据核验", [
                "sw_forge_delivery_audit", "census", "check_retention", "verify_delivery",
            ]),
            ("视图、截图与参考图", "视图、截图、剖面、参考图描线与叠加、窗口控制", [
                "sw_forge_view", "sw_forge_capture", "sw_forge_section",
                "ref_trace", "ref_overlay", "win_frame",
            ]),
            ("材料与资料库", "材料读写、标准件库与离线 API 查证", [
                "sw_doc_material", "sw_doc_materials", "sw_forge_library_part",
                "lookup_api",
            ]),
            ("模板逆向", "模板特征树/草图/尺寸提取与派生重建", [
                "template_reverse",
            ]),
            ("开发与日志", "开发闸会话、日志标记与 Bug 上报（opOnly）", [
                "dev_new", "dev_list", "dev_close", "dev_gate",
                "journal", "journal_mark", "bug_report",
            ]),
            ("诊断与恢复", "环境健康检查、模态框恢复、端到端自检与诊断着色", [
                "health_check", "recover", "selftest", "diag_tint", "diag_clear",
            ]),
        ],
    },
    {
        "key": "feature", "title": "特征建模", "label": "特征建模", "tech": "sw-forge-feature", "badge": "特征包",
        "desc": "圆角、倒角、抽壳、拔模、阵列、孔、螺纹、曲线与特征编辑",
        "color": "#F59E0B",
        "branches": [
            ("特征树与草图维护", "重命名/删除/压缩特征，清理与回读草图", [
                "sw_feat_edit_feature", "feat_delete", "feat_rename",
                "feat_suppress", "feat_unsuppress", "sketch_cleanup", "sketch_info",
            ]),
            ("修饰特征", "圆角、倒角、抽壳、拔模、穹顶与筋", [
                "sw_feat_fillet", "sw_feat_chamfer", "sw_feat_shell",
                "sw_feat_draft", "sw_feat_dome", "feat_rib",
            ]),
            ("变形与阵列", "自由形变、移动实体、镜像与阵列", [
                "sw_feat_flex", "sw_feat_move_body", "sw_feat_mirror", "sw_feat_pattern",
            ]),
            ("孔与螺纹", "异形孔、标准孔、孔表、螺纹与装饰螺纹", [
                "sw_feat_hole_std", "sw_feat_hole_simple", "sw_feat_hole_wizard",
                "sw_feat_hole_table", "sw_feat_hole_wizard_table",
                "sw_feat_thread", "sw_feat_thread_table", "sw_feat_cosmetic_thread",
            ]),
            ("曲线与扫掠", "螺旋线、投影曲线、分割线与扫掠切除", [
                "sw_feat_helix", "sw_feat_project_curve", "sw_feat_split_line",
                "sw_feat_sweep_cut",
            ]),
            ("选择与探针", "按条件选取面、边或实体，全量边枚举与模型空间点探针", [
                "sw_feat_pick", "sw_feat_probe", "sw_feat_list_edges",
            ]),
        ],
    },
    {
        "key": "surface", "title": "曲面建模", "label": "曲面建模", "tech": "sw-forge-surface", "badge": "曲面包",
        "desc": "旋转、扫掠、放样、补面、缝合、剪裁与加厚",
        "color": "#06B6D4",
        "branches": [
            ("曲面生成", "旋转、扫掠、放样、填充、边界曲面、平面区域与曲面拉伸", [
                "sw_surf_revolve", "sw_surf_sweep", "sw_surf_loft", "sw_surf_fill",
                "sw_surf_net_blend", "surf_planar", "surf_extrude",
            ]),
            ("曲面处理", "缝合、剪裁与加厚成实体", [
                "sw_surf_knit", "sw_surf_trim", "sw_surf_thicken",
            ]),
        ],
    },
    {
        "key": "mesh", "title": "网格与转换", "label": "网格与转换", "tech": "sw-forge-mesh", "badge": "网格包",
        "desc": "STL/多格式网格导入、转换、拆件、切片与比对",
        "color": "#8B5CF6",
        "branches": [
            ("导入与转换", "多格式网格导入、STEP/IGES 可编辑导入、CAD/Blender 转换与格式转换", [
                "sw_mesh_import", "sw_import_step", "sw_blender_convert",
                "sw_cad_to_mesh", "sw_mesh_convert",
            ]),
            ("信息、拆件与切片", "网格信息、连通分量、切片与齿形参数识别；任意平面截面/孔心孔径用测量分析的 sw_forge_measure_mesh(kind=section)，参考对比用工艺分析的 sw_reference_check", [
                "sw_mesh_info", "sw_mesh_components", "sw_mesh_slice", "sw_mesh_tooth_profile",
            ]),
            ("网格修复", "去重、法线统一、补洞与减面，修复前后统计与写后回读", [
                "sw_mesh_repair",
            ]),
            ("比对与视图", "网格比对、外形比对与多视图", [
                "sw_mesh_compare", "sw_mesh_shape_compare", "sw_mesh_views",
            ]),
            ("网格转曲面", "网格拟合成曲面；当前版本不适配，入口保留", [
                "mesh_to_surface",
            ]),
        ],
    },
    {
        "key": "param", "title": "参数与配置", "label": "参数与配置", "tech": "sw-forge-param", "badge": "参数包",
        "desc": "尺寸读写、配置切换与方程式",
        "color": "#10B981",
        "branches": [
            ("尺寸读写", "列出、检查与设置模型尺寸", [
                "sw_param_list", "sw_param_check", "sw_param_set",
            ]),
            ("配置与方程式", "配置切换与方程式读写", [
                "sw_param_config", "sw_param_equation",
            ]),
        ],
    },
    {
        "key": "drawing", "title": "工程图", "label": "工程图", "tech": "sw-forge-drawing", "badge": "工程图包",
        "desc": "视图、标题栏、尺寸公差、粗糙度/基准、明细表、国标查表与 DXF/DWG 导出",
        "color": "#EC4899",
        "branches": [
            ("图纸与视图", "新建图纸、投影视图、剖视与局部视图", [
                "sw_dwg_view", "sw_dwg_sheet", "sw_dwg_section", "sw_dwg_detail_view",
            ]),
            ("尺寸与公差", "拾取视图实体、尺寸标注、尺寸清单与公差/配合", [
                "sw_dwg_pick", "sw_dwg_dimension", "sw_dwg_dimensions", "sw_dwg_tolerance",
            ]),
            ("标题与注释", "标题栏、模型尺寸导入、表面粗糙度与基准标签", [
                "sw_dwg_title", "sw_dwg_annotate", "sw_dwg_roughness", "sw_dwg_datum",
            ]),
            ("明细表", "插入与读取 BOM 明细表", [
                "sw_dwg_bom", "sw_dwg_read_bom",
            ]),
            ("国标与审核", "GB 查表、图纸检查与只读审核", [
                "sw_gb_lookup", "sw_dwg_check", "sw_dwg_review",
            ]),
            ("导出", "导出 DXF/DWG 图纸", [
                "sw_dwg_export",
            ]),
        ],
    },
    {
        "key": "sheetmetal", "title": "钣金", "label": "钣金", "tech": "sw-forge-sheetmetal", "badge": "钣金包",
        "desc": "基体法兰、褶边、展平与折回",
        "color": "#84CC16",
        "branches": [
            ("钣金成形与展开", "基体法兰、褶边、展平与折回的钣金总入口", [
                "sw_forge_sheet_metal",
            ]),
        ],
    },
    {
        "key": "analysis", "title": "工艺分析", "label": "工艺分析", "tech": "sw-forge-analysis", "badge": "分析包",
        "desc": "可制造性（DFM）工艺自检、内置工艺档位与参考核验",
        "color": "#EF4444",
        "branches": [
            ("工艺自检", "内置工艺档位（DFM）与可制造性复核", [
                "sw_forge_dfm_profiles", "sw_forge_dfm_review",
            ]),
            ("参考核验", "参考图/尺寸与建模结果对照核验", [
                "sw_reference_check",
            ]),
        ],
    },
]

LEAF_STYLES = {
    "stable": {"bg": "#0F261F", "border": "#245340", "text": "#B7ECD2", "dot": "#42D392"},
    "beta": {"bg": "#2A1D10", "border": "#7A4B1E", "text": "#FFD2A6", "dot": "#FF9E3D"},
    "op": {"bg": "#10213A", "border": "#264B7D", "text": "#B8D4FF", "dot": "#5AA7FF"},
    "opbeta": {"bg": "#2A1D10", "border": "#A96624", "text": "#FFD2A6", "dot": "#FF9E3D", "dash": True},
    "exp": {"bg": "#161D29", "border": "#46566D", "text": "#A8B6CA", "dot": "#8EA3C2", "dash": True},
    # 架构分层视图：层内模块 / COM 接口 / 契约段用中性色，避免和工具等级混淆。
    "module": {"bg": "#131E31", "border": "#2B3E5E", "text": "#C7D6EC", "dot": "#7C93B5"},
    "com": {"bg": "#1B1430", "border": "#453466", "text": "#D3C2FF", "dot": "#A78BFA"},
    "segment": {"bg": "#111A2A", "border": "#31445F", "text": "#B9C8DF", "dot": "#8EA3C2", "dash": True},
}

# ---------------------------------------------------------------- 架构分层视图
# 与「能力包视图」共用同一套绘制/布局/筛选引擎：层 = 主干，分组 = 枝干，模块/工具 = 技能叶。
# 数据全部现场扫仓库得出（层规模、SH 分类、能力域归属、契约段计数），不手抄数字。
ARCH_LAYERS = (
    {"key": "L0", "title": "L0 · 原生 COM 接口", "badge": "L0", "color": "#A78BFA",
     "desc": "SolidWorks 对象模型经 win32com 动态派发；这一层只许说“有什么接口/什么坑”，不含任何业务"},
    {"key": "L1", "title": "L1 · 底座封装 sw_*", "badge": "L1", "color": "#3B82F6",
     "desc": "收拢派发、单位、选择集、事务；不得回头依赖 L2/GW，不得含业务语义"},
    {"key": "SH", "title": "SH · 共享工具层", "badge": "SH", "color": "#14B8A6",
     "desc": "通用件 / 业务件 / 数据表 / 包初始化四类定性；业务件只许减少"},
    {"key": "L2", "title": "L2 · 语义层 ops_*", "badge": "L2", "color": "#F59E0B",
     "desc": "一个 op = 一个可被网关卡校验的动作：参数校验、护栏、回包 schema、失败回滚"},
    {"key": "L3", "title": "L3 · 网关与契约", "badge": "L3", "color": "#EC4899",
     "desc": "HTTP+JSON 唯一入口、MCP 发现入口、离线替身；契约六段写在同一份 contract.json"},
    {"key": "L4", "title": "L4 · 消费端与细分工具", "badge": "L4", "color": "#22C55E",
     "desc": "只跟 L3 说话：MCP 工具、面板、Agent 技能、CLI；叶节点就是每个工具"},
)

# L0 的叶子只收「代码里确实点名出现的 COM 名字」，按组呈现；计数是提及次数（含注释/字符串），
# 属于“点名密度”而不是调用次数，避免把注释也算成调用。
COM_GROUPS = (
    ("派发与包壳", "win32com 派发、VARIANT 出参、类型库与 dumb dispatch", [
        "win32com", "VARIANT", "VT_BYREF", "VT_DISPATCH", "VT_ARRAY", "VT_VARIANT", "VT_R8",
        "VT_I4", "VT_BSTR", "VT_EMPTY", "VT_NULL", "VT_BOOL",
        "InvokeTypes", "gencache", "Dispatch(", "DumbDispatch", "SldWorks.Application",
    ]),
    ("文档与对象模型面", "应用、文档、部件/装配/图纸与 IDispatch 直取", [
        "ISldWorks", "IModelDoc2", "IModelDocExtension", "IPartDoc", "IAssemblyDoc",
        "IComponent2", "IDrawingDoc", "IDispatch", "IUnknown",
    ]),
    ("特征与草图", "特征管理器、草图管理器、草图几何与特征数据对象", [
        "IFeatureManager", "IFeature", "ISketchManager", "ISketch", "ISketchLine", "ISketchArc",
        "IExtrudeFeatureData2", "IRevolveFeatureData2", "IWizardHoleFeatureData2", "IRefPlane",
    ]),
    ("工程图对象", "视图、显示尺寸、注释、公差、明细与国标符号", [
        "IView", "IModelViewManager", "IDisplayDimension", "IGetDisplayDimensions", "IAnnotation",
        "INote", "IDimensionTolerance", "IDimension", "ISheet", "IDatumTag", "ISFSymbol",
        "IGetSFSymbols", "IGTOL", "IGtol",
    ]),
    ("实体、曲面与测量", "实体/边/面/环/曲线句柄与质量属性", [
        "IEntity", "IEdge", "IFace2", "ISurface", "ICurve", "ILoop2", "IBody2", "IMassProperty",
    ]),
)

# 未登记分组的兜底：代码里出现、但 COM_GROUPS 里没写的 COM 名字候选。
# 只认两种形态——接口名（I + 大写 + 小写起头）与 VARIANT 类型码（VT_*），避免把普通单词算进来。
COM_NAME_PATTERNS = (r"\bI[A-Z][a-z]\w*\b", r"\bVT_[A-Z0-9_]+\b")

L1_BRANCHES = (
    ("派发与核心", "COM 连接、单位换算、选择集、事务与刷新", ["sw_com", "sw_core"]),
    ("文档与读取", "文档生命周期、属性、删除/改名与只读回读、模态框守护",
     ["sw_document", "sw_read", "sw_modal_watch"]),
    ("草图·基准·尺寸", "草图创建与清理、基准面/轴、尺寸标注、重建与特征树",
     ["sw_sketch", "sw_datum", "sw_dimension", "sw_rebuild"]),
    ("特征", "修饰特征、阵列、孔与螺纹、改特征", ["sw_feature"]),
    ("工程图", "视图/标注/公差/明细，国标字段与版面", ["sw_drawing", "sw_drawing_anno"]),
    ("视图", "视图切换、剖切与截图前的显示态", ["sw_view"]),
)

SH_CATEGORY_ORDER = (
    ("generic", "通用件", "与业务无关的工具：路径、空间、网格几何、文档助手、录制、抓拍…"),
    ("business", "业务件 · 候选归位 L2", "图纸/国标/DFM/建模步骤/校验规则；只许减少，不许借 SH 藏业务"),
    ("data", "数据表", "纯常量表：能力域、op 语义、不变量、支持等级、公差档、本表"),
    ("pkgInit", "包初始化", "子包 __init__，只做导出"),
)

L3_FILES = (
    ("forge_server.py", "网关入口", "HTTP+JSON：/health /ops /op /job /jobs /reload /log，白名单 + 统一形状 + 审计"),
    ("forge_mcp.py", "MCP 发现入口", "把全部 op 包成 3 个发现工具；客户端托管 STDIO，不用端口"),
    ("forge_fakes.py", "离线替身", "只替换 L1/L2 边界的严格替身：L2 以上一行不改就能离线跑"),
    ("forge_fakes_pytest.py", "替身测试适配", "把替身接进 pytest 门，供回归套件调用"),
)

L4_EXTRA_BRANCHES = (
    ("MCP 发现入口", "客户端只看到 3 个工具：搜索 / 说明 / 统一调用", "@mcp"),
    ("面板页面", "旁路展示：本能力视图、日志监控、用量计数、更新检查、Bug 上报", "@dock"),
    ("开发者工具", "本地开发与诊断工具：扫描、统计、归档与监控", "@docktools"),
    ("Agent 技能与 CLI", "docs/skills/sw-forge 技能文档、sw CLI 与桥", "@skill"),
)

DOCK_PAGES = (
    ("开发进度 · 架构视图（本页）", "能力树与架构分层视图：实时只读查看层结构、工具/op 与频次热力"),
    ("日志监控", "实时查看桥与 SW 日志、错误弹窗与健康告警"),
    ("用量统计", "查看工具调用次数、失败拦截与使用热力"),
    ("更新检查", "检查本地版本与 GitHub Releases 更新"),
    ("接入检查", "检查 Agent/MCP 接入、配置与桥连接状态"),
)
DOCK_TOOLS = (
    ("devscan", "开发者工具：本地/云端工具与 op 扫描对比，标出未上传、有本地改动、已上传、云端独有项"),
    ("usagestats", "开发者工具：统计工具成功调用次数与失败/拦截次数"),
    ("slimscan", "开发者工具：只读扫描函数末尾日期注释与 AST 指纹，返回已优化与失效函数，并按累计成功使用不足 10 次标记 Beta"),
    ("regression", "开发者工具：把失败动作归档成可复放的回归用例"),
    ("monitor", "开发者工具：实时日志监控与健康告警"),
)
SKILL_SURFACES = ("sw-forge SKILL.md", "references/*.md", "sw CLI", "sw-forge-bridge")


def _load_py(path: Path, alias: str):
    spec = importlib.util.spec_from_file_location(alias, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 %s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _line_count(path: Path) -> int:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def _first_doc_line(path: Path) -> str:
    """取模块 docstring 首行当职责说明；没有就留空，不编。"""
    try:
        import ast
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        doc = ast.get_docstring(tree) or ""
    except Exception:  # noqa: BLE001
        return ""
    for line in doc.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _arch_leaf(name: str, kind: str, doc: str = "", tag: str = "", status: str = "module",
               package: str = "", extra: dict | None = None) -> dict:
    leaf = {
        "name": name, "op": "", "registered": True, "level": "", "status": status,
        "tag": tag, "package": package, "doc": doc, "kind": kind,
    }
    if extra:
        leaf.update(extra)
    return leaf


def _leaf_judgement(leaf: dict) -> str:
    """全局判定：正式 experimental 优先，其次扫描 Beta（不足 10 次），其余为 stable。"""
    status = str(leaf.get("status") or "").strip().lower()
    level = str(leaf.get("level") or "").strip().lower()
    if status == "exp" or level == "experimental":
        return "experimental"
    if leaf.get("beta") or status in ("beta", "opbeta"):
        return "beta"
    if status in ("stable", "op"):
        return "stable"
    return ""


def _group_counts(leaves) -> dict:
    counts = {"total": len(leaves), "registered": 0, "opOnly": 0,
              "stable": 0, "beta": 0, "experimental": 0}
    for lf in leaves:
        state = _leaf_judgement(lf)
        if state:
            counts[state] += 1
        if lf.get("registered") is False:
            counts["opOnly"] += 1
    counts["registered"] = counts["total"] - counts["opOnly"]
    return counts


def summarize_judged(packages_data: list) -> dict:
    """按全局规则重算包/层 counts 与工具/op/op-only 判定汇总（Beta 为低频观察，experimental 优先）。"""
    leaves = []
    for pkg in packages_data or []:
        pkg_leaves = [lf for br in pkg.get("branches") or [] for lf in br.get("leaves") or []]
        pkg["counts"] = _group_counts(pkg_leaves)
        leaves.extend(pkg_leaves)
    overall = {"stable": 0, "beta": 0, "experimental": 0}
    tool = {"stable": 0, "beta": 0, "experimental": 0}
    ops = {"stable": 0, "beta": 0, "experimental": 0}
    op_only = {"stable": 0, "beta": 0, "experimental": 0}
    has_op_layer = any(str(lf.get("kind") or "") == "op" for lf in leaves)
    for lf in leaves:
        state = _leaf_judgement(lf)
        if state:
            overall[state] += 1
        kind = str(lf.get("kind") or "")
        op = str(lf.get("op") or "").strip()
        registered = lf.get("registered")
        if (kind == "tool" or (kind == "" and registered is True)) and op:
            if state:
                tool[state] += 1
            if not has_op_layer:
                for op_name in (lf.get("toolOps") or lf.get("ops") or [op]):
                    op_name = str(op_name or "").strip()
                    if op_name and state:
                        ops[state] += 1
        if kind == "op" or (kind == "" and registered is False and op):
            if state:
                ops[state] += 1
            if registered is False and state:
                op_only[state] += 1
    return {
        "leaves": len(leaves),
        "stable": overall["stable"],
        "beta": overall["beta"],
        "experimental": overall["experimental"],
        "toolStable": tool["stable"],
        "toolBeta": tool["beta"],
        "opStable": ops["stable"],
        "opBeta": ops["beta"],
        "opExp": ops["experimental"],
        "opOnlyStable": op_only["stable"],
        "opOnlyBeta": op_only["beta"],
        "opOnlyExp": op_only["experimental"],
    }


_TOP_IMPORT_RE = re.compile(r"^(?:import\s+(.+)$|from\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s+import\b)")


def _module_level_imports(path: Path) -> set[str]:
    """取模块顶部、首个顶层 def/class 之前的 import（含顶层 try 里的护栏 import）。

    架构归因是旁路展示，按行扫描比逐文件 ast.parse 快一个数量级；函数内的
    懒加载都写在顶层 def 之后，不会被算成整模块依赖。
    """
    found: set[str] = set()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return found
    for raw in text.splitlines():
        if raw.startswith(("def ", "class ", "async def ")):
            break
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _TOP_IMPORT_RE.match(line)
        if not match:
            continue
        if match.group(2):
            found.add(match.group(2).split(".")[0])
            continue
        for part in match.group(1).split(","):
            token = part.strip().split()
            if token:
                found.add(token[0].split(".")[0])
    return found


def _apply_arch_heat_attribution(repo: Path, packages_data, ops: dict,
                                 file_of_stem: dict, layer_of: dict,
                                 l0_leaves: list) -> None:
    """把每个成功 op 归因到它经过的架构层：L4 工具、L3 网关、L2 op、
    L1/SH 模块和 L0 COM 名字。

    L1/SH 模块与 L0 COM 名字用模块顶层 import 闭包做静态归因（不跟函数内局部 import，
    避免同文件里别的 op 的懒加载把整文件依赖都算进来）；只给叶补 heatOps，实际次数
    仍由 usage_for_leaf 从实时 usage/failure 快照按 op 求和，不复制计数。
    """
    # 只沿 L2 → L1/SH 和 L1/SH → L1/SH 走；不跨同层 ops_*.py（同层 import 多是共享工具，
    # 文件级跟进去会把别的 op 才用到的模块算到当前 op 头上）。
    internal = {stem for stem in file_of_stem
                if layer_of.get(stem) in ("L1", "SH")}
    adjacency: dict[str, set[str]] = {}
    for stem in file_of_stem:
        if stem not in internal and layer_of.get(stem) != "L2":
            continue
        adjacency[stem] = {mod for mod in _module_level_imports(file_of_stem[stem])
                           if mod in internal and mod != stem}
        # sw_com 是重导出整个 L1 的兼容门面，展开它会把全部 sw_* 都算到每个 op 头上。
        if stem == "sw_com":
            adjacency[stem] = set()

    com_names = [str(lf.get("name") or "") for lf in l0_leaves if lf.get("name")]
    l1_com: dict[str, set[str]] = {}
    for stem in internal:
        if layer_of.get(stem) != "L1":
            continue
        try:
            text = file_of_stem[stem].read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        l1_com[stem] = {name for name in com_names if name and name in text}

    module_ops: dict[str, set[str]] = {}
    com_ops: dict[str, set[str]] = {}
    all_ops = sorted(str(name) for name in ops)
    # usagestats 落盘键是规范工具名（new -> sw_forge_new），不是原始 op 名；
    # 归因清单统一存规范工具名，历史 usage 快照无需迁移即可直接汇总。
    try:
        import actions as dock_actions
        canonical_tool = dock_actions.tool_name_for_op
    except Exception:  # noqa: BLE001
        canonical_tool = lambda op: str(op or "").strip().lower()
    op_tool = {op_name: (canonical_tool(op_name) or op_name).strip().lower()
               for op_name in all_ops}
    all_tools = sorted(set(op_tool.values()))
    op_file_index = _op_file_index(repo)
    for op_name in all_ops:
        tool_key = op_tool[op_name]
        spec = ops.get(op_name) or {}
        rel = str(spec.get("file") or op_file_index.get(op_name) or "")
        start = Path(rel).stem if rel else ""
        if layer_of.get(start) != "L2":
            continue
        seen: set[str] = set()
        stack = [start]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            cur_layer = layer_of.get(cur)
            if cur_layer in ("L1", "SH"):
                module_ops.setdefault(cur, set()).add(tool_key)
            if cur_layer == "L1":
                for name in l1_com.get(cur, ()):
                    com_ops.setdefault(name, set()).add(tool_key)
            for nxt in adjacency.get(cur, ()):
                if nxt not in seen:
                    stack.append(nxt)

    gateway_files = {"forge_server.py", "forge_mcp.py"}
    for pkg in packages_data:
        for branch in pkg.get("branches") or []:
            for leaf in branch.get("leaves") or []:
                kind = leaf.get("kind")
                pkg_key = leaf.get("package")
                leaf_name = str(leaf.get("name") or "")
                if kind == "com":
                    leaf["heat"] = True
                    leaf["heatOps"] = sorted(com_ops.get(leaf_name, ()))
                elif kind == "module" and pkg_key in ("L1", "SH"):
                    leaf["heat"] = True
                    leaf["heatOps"] = sorted(module_ops.get(leaf_name, ()))
                elif kind == "module" and pkg_key == "L3" and leaf_name in gateway_files:
                    leaf["heat"] = True
                    leaf["heatOps"] = list(all_tools)
                elif kind == "op":
                    leaf["heat"] = True
                    # op 叶也按规范工具名取历史计数，否则原始 op 名在 usage 里查不到。
                    leaf["heatOps"] = [op_tool.get(leaf_name.lower(), leaf_name.lower())]
                elif kind == "tool":
                    leaf["heat"] = True
                    if leaf_name == "sw_call_tool":
                        # MCP 统一调用入口：每次成功 op 都经过它，归因全部工具次数。
                        leaf["heatOps"] = list(all_tools)
                    else:
                        leaf_ops = leaf.get("ops") if isinstance(leaf.get("ops"), list) else []
                        tools = sorted({op_tool.get(str(op).lower(), str(op).lower())
                                        for op in leaf_ops})
                        if tools:
                            leaf["heatOps"] = tools
                        else:
                            leaf.pop("heatOps", None)
                else:
                    # 契约段、Dock/技能/CLI 等旁路模块、离线替身不进入调用链频次。
                    leaf["heat"] = False
                    leaf.pop("heatOps", None)


def _short_layer_label(i: int) -> str:
    """层标题去掉 "L0 · " 前缀，给下拉框用。"""
    return ARCH_LAYERS[i]["title"].split("· ")[-1]


def build_arch_data(repo: str | Path, contract: dict | None = None, usage=None) -> dict:
    """按 L0→L1→SH→L2→L3→L4 的层次构建架构树数据（与技能树同构，可直接喂画布）。"""
    repo = Path(repo)
    contract_mod = _load_contract_module(repo)
    if contract is None:
        result = contract_mod.build_contract(str(repo))
        contract = result[0] if isinstance(result, tuple) else result
        try:
            support = contract_mod.load_support_module(str(repo), [])
            if support is not None:
                contract_mod.attach_support(contract, support.SUPPORT)
        except Exception:  # noqa: BLE001
            pass
    # build_contract 只算「工具/op/能力域」；契约第三段（op 语义、不变量、SH 登记）
    # 由 contract.py 主流程加载，这里从同步过的 contract.json 补读，缺就不显示，不编数字。
    disk_path = repo / "contract.json"
    disk_used: list[str] = []
    contract_mtime = None
    if disk_path.is_file():
        try:
            disk = json.loads(disk_path.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            disk = {}
        try:
            contract_mtime = disk_path.stat().st_mtime
        except OSError:
            contract_mtime = None
        for key in ("domains", "opSemantics", "invariants", "shLayer"):
            if not contract.get(key) and disk.get(key):
                contract[key] = disk[key]
                disk_used.append(key)

    tools = {t["name"]: t for t in contract.get("tools") or [] if isinstance(t, dict) and t.get("name")}
    ops = {o["name"]: o for o in contract.get("ops") or [] if isinstance(o, dict) and o.get("name")}
    op_only = set(contract.get("opOnly") or [])
    mcp_tools = [str(x) for x in (contract.get("mcpTools") or [])]

    _, layer_of = contract_mod.scan_layers(str(repo))
    py_files = []
    for base in ("packages", "scripts"):
        root = repo / base
        if not root.is_dir():
            continue
        for p in root.rglob("*.py"):
            if "__pycache__" in p.parts:
                continue
            py_files.append(p)
    file_of_stem = {}
    for p in py_files:
        file_of_stem.setdefault(p.stem, p)

    packages_data = []
    layer_index = {spec["key"]: i for i, spec in enumerate(ARCH_LAYERS)}
    arch_issues: list[str] = []

    def layer_desc(key: str, extra: str = "") -> str:
        spec = ARCH_LAYERS[layer_index[key]]
        return (extra + "　" if extra else "") + spec["desc"]

    # ---- L0 ----
    l1_paths = [p for p in py_files if layer_of.get(p.stem) == "L1"]
    l1_text = ""
    for p in l1_paths:
        l1_text += p.read_text(encoding="utf-8", errors="replace")
    branches = []
    known_com = {nm for _, _, names in COM_GROUPS for nm in names}
    for bname, bdesc, names in COM_GROUPS:
        leaves = []
        for nm in names:
            count = l1_text.count(nm)
            if not count:
                continue
            leaves.append(_arch_leaf(nm, "com", doc="在 L1（sw_*.py）里提及 %d 处；计的是点名密度，注释也算" % count,
                                     tag="×%d" % count, status="com", package="L0"))
        if leaves:
            branches.append({"name": bname, "desc": bdesc, "leaves": leaves})
    # 兜底桶：代码里出现但 COM_GROUPS 没登记的接口名 / VARIANT 类型码。
    # 有东西落进来就说明分组表落后于代码——既显示出来，也写进 archIssues 让测试兜住。
    com_others: dict[str, int] = {}
    for pattern in COM_NAME_PATTERNS:
        for hit in re.finditer(pattern, l1_text):
            name = hit.group(0)
            if name in known_com:
                continue
            com_others[name] = com_others.get(name, 0) + 1
    if com_others:
        leaves = [_arch_leaf(nm, "com", doc="代码里出现 %d 处，但 COM_GROUPS 未登记分组" % n,
                             tag="×%d" % n, status="com", package="L0")
                  for nm, n in sorted(com_others.items(), key=lambda kv: (-kv[1], kv[0]))]
        branches.append({"name": "其他 COM 名字（未登记分组）",
                         "desc": "代码里出现、但分组表没写的接口名/VARIANT 类型码；要么登记，要么确认误报",
                         "leaves": leaves})
        arch_issues.append("L0：%d 个 COM 名字未登记分组（%s）" % (
            len(com_others), "、".join(list(sorted(com_others))[:6])))
    l0_leaves = [lf for b in branches for lf in b["leaves"]]
    packages_data.append({
        "key": "L0", "title": ARCH_LAYERS[0]["title"], "label": _short_layer_label(0),
        "tech": "win32com", "badge": "L0", "color": ARCH_LAYERS[0]["color"],
        "desc": layer_desc("L0"), "branches": branches, "counts": _group_counts(l0_leaves),
        "meta": "%d 个 COM 名字" % len(l0_leaves),
        "meta2": "点名密度，非调用次数",
    })

    # ---- L1 ----
    branches = []
    used = set()
    for bname, bdesc, stems in L1_BRANCHES:
        leaves = []
        for stem in stems:
            p = file_of_stem.get(stem)
            if p is None or layer_of.get(stem) != "L1":
                continue
            leaves.append(_arch_leaf(stem, "module", doc=_first_doc_line(p),
                                     tag="%d 行" % _line_count(p), status="module", package="L1",
                                     extra={"path": str(p.relative_to(repo)).replace("\\", "/")}))
            used.add(stem)
        if leaves:
            branches.append({"name": bname, "desc": bdesc, "leaves": leaves})
    l1_unmapped = sorted(s for s, lay in layer_of.items() if lay == "L1" and s not in used)
    for stem in l1_unmapped:
        p = file_of_stem.get(stem)
        if p is None:
            continue
        leaf = _arch_leaf(stem, "module", doc=_first_doc_line(p), tag="%d 行" % _line_count(p),
                          status="module", package="L1",
                          extra={"path": str(p.relative_to(repo)).replace("\\", "/")})
        for b in branches:
            if b["name"] == "未归类":
                b["leaves"].append(leaf)
                break
        else:
            branches.append({"name": "未归类", "desc": "尚未登记到二级分组的底座模块", "leaves": [leaf]})
    if l1_unmapped:
        arch_issues.append("L1：%d 个模块未登记二级分组（%s）" % (
            len(l1_unmapped), "、".join(l1_unmapped[:6])))
    l1_leaves = [lf for b in branches for lf in b["leaves"]]
    l1_lines = sum(_line_count(file_of_stem[s]) for s in (s for s, lay in layer_of.items() if lay == "L1")
                   if s in file_of_stem)
    packages_data.append({
        "key": "L1", "title": ARCH_LAYERS[1]["title"], "label": _short_layer_label(1),
        "tech": "sw_*", "badge": "L1", "color": ARCH_LAYERS[1]["color"],
        "desc": layer_desc("L1"), "branches": branches, "counts": _group_counts(l1_leaves),
        "meta": "%d 个模块 · %s 行" % (len(l1_leaves), format_count(l1_lines)),
        "meta2": "不得回头依赖 L2/GW",
    })

    # ---- SH ----
    sh_map = None
    sh_path = repo / "packages" / "core" / "py" / "sh_layer_map.py"
    if sh_path.is_file():
        sh_map = _load_py(sh_path, "forge_dock_arch_shmap")
    branches = []
    if sh_map is not None:
        table = getattr(sh_map, "SH_MODULES", {}) or {}
        for cat, cname, cdesc in SH_CATEGORY_ORDER:
            leaves = []
            for name in sorted(table):
                entry = table[name] or {}
                if entry.get("category") != cat:
                    continue
                p = file_of_stem.get(name)
                extra = {"path": str(p.relative_to(repo)).replace("\\", "/")} if p else {}
                leaves.append(_arch_leaf(name, "module", doc=str(entry.get("note") or ""),
                                         tag="%d 行" % _line_count(p) if p else "",
                                         status="module", package="SH", extra=extra))
            if leaves:
                branches.append({"name": cname, "desc": cdesc, "leaves": leaves})
    sh_leaves = [lf for b in branches for lf in b["leaves"]]
    base = int(getattr(sh_map, "BUSINESS_BASELINE", 0) or 0) if sh_map is not None else 0
    business = sum(1 for name, e in ((getattr(sh_map, "SH_MODULES", {}) or {}).items() if sh_map else ())
                   if (e or {}).get("category") == "business")
    packages_data.append({
        "key": "SH", "title": ARCH_LAYERS[2]["title"], "label": _short_layer_label(2),
        "tech": "共享件", "badge": "SH", "color": ARCH_LAYERS[2]["color"],
        "desc": layer_desc("SH"), "branches": branches, "counts": _group_counts(sh_leaves),
        "meta": "%d 个模块 · 业务 %d/%d" % (len(sh_leaves), business, base),
        "meta2": "四类定性由 INV-06 守",
    })

    # ---- L2 ----
    domains = None
    dom_path = repo / "packages" / "core" / "py" / "capability_domains.py"
    if dom_path.is_file():
        domains = _load_py(dom_path, "forge_dock_arch_domains")
    branches = []
    mapped_ops = set()
    if domains is not None:
        order = tuple(getattr(domains, "DOMAIN_ORDER", ()) or ())
        table = getattr(domains, "DOMAINS", {}) or {}
        for dname in order:
            spec = table.get(dname) or {}
            leaves = []
            for op_name in spec.get("ops") or []:
                op = ops.get(op_name)
                if not op:
                    continue
                level = str((op.get("support") or {}).get("level") or "stable")
                status = "op" if op_name in op_only else _status(True, level)
                leaves.append(_arch_leaf(op_name, "op", doc=str(op.get("doc") or ""),
                                         tag="op-only" if op_name in op_only else "",
                                         status=status, package="L2",
                                         extra={"level": level, "registered": op_name not in op_only}))
                mapped_ops.add(op_name)
            if leaves:
                branches.append({"name": dname, "desc": str(spec.get("desc") or ""), "leaves": leaves})
    rest = [n for n in sorted(ops) if n not in mapped_ops]
    if rest:
        leaves = []
        for op_name in rest:
            op = ops[op_name]
            level = str((op.get("support") or {}).get("level") or "stable")
            leaves.append(_arch_leaf(op_name, "op", doc=str(op.get("doc") or ""),
                                     tag="未归属能力域", status=_status(op_name not in op_only, level),
                                     package="L2", extra={"level": level, "registered": op_name not in op_only}))
        branches.append({"name": "未归属能力域", "desc": "契约门会当场报红", "leaves": leaves})
    l2_leaves = [lf for b in branches for lf in b["leaves"]]
    packages_data.append({
        "key": "L2", "title": ARCH_LAYERS[3]["title"], "label": _short_layer_label(3),
        "tech": "ops_*", "badge": "L2", "color": ARCH_LAYERS[3]["color"],
        "desc": layer_desc("L2"), "branches": branches, "counts": _group_counts(l2_leaves),
        "meta": "%d 个 op · %d 个能力域" % (len(l2_leaves), len(branches)),
        "meta2": "op 语义 %d 条 · 不变量 %d 条" % (
            len(contract.get("opSemantics", {}).get("items") or []),
            len(contract.get("invariants", {}).get("items") or [])),
    })

    # ---- L3 ----
    branches = []
    for fname, bname, bdesc in L3_FILES:
        p = file_of_stem.get(fname.replace(".py", ""))
        if p is None:
            continue
        leaf = _arch_leaf(fname, "module", doc=bdesc, tag="%d 行" % _line_count(p),
                          status="module", package="L3",
                          extra={"path": str(p.relative_to(repo)).replace("\\", "/")})
        for b in branches:
            if b["name"] == "组成文件":
                b["leaves"].append(leaf)
                break
        else:
            branches.append({"name": "组成文件", "desc": "网关入口、MCP 入口、离线替身与替身测试",
                             "leaves": [leaf]})
    seg = []
    c = contract.get("counts") or {}
    sem_counts = contract.get("opSemantics", {}).get("counts") or {}
    inv_counts = contract.get("invariants", {}).get("counts") or {}
    sh_counts = contract.get("shLayer", {}).get("counts") or {}
    dom_counts = contract.get("domains", {}).get("counts") or {}
    seg_specs = [
        ("counts", "计数：工具 %d / op %d / MCP %d / 只有 op %d" % (
            c.get("tools", 0), c.get("ops", 0), c.get("mcpTools", 0), c.get("opOnly", 0))),
        ("opOnly", "只允许 op 调、不暴露成工具的 %d 个" % len(op_only)),
        ("support", "支持等级：工具与 op 各自的 stable / beta / experimental"),
        ("domains", "能力域 → 后端：%d 个域 · 覆盖 %d/%d 个 op" % (
            dom_counts.get("domains", 0), dom_counts.get("opsCovered", 0), dom_counts.get("opsTotal", 0))),
        ("opSemantics", "op 语义：%d 条（参数/回包/前置/副作用/回滚/幂等）" % sem_counts.get("covered", 0)),
        ("invariants", "领域不变量：%d 条，全部可离线证伪" % inv_counts.get("total", 0)),
        ("shLayer", "SH 分层登记：%d 个模块逐条定性（业务 %d / 上限 %d）" % (
            len(contract.get("shLayer", {}).get("items") or []),
            sh_counts.get("business", 0), sh_counts.get("businessBaseline", 0))),
    ]
    for name, desc in seg_specs:
        seg.append(_arch_leaf(name, "segment", doc=desc, status="segment", package="L3"))
    branches.append({"name": "契约段（同一份 contract.json）", "desc": "不新开文件，全部段落写在一起",
                     "leaves": seg})
    l3_leaves = [lf for b in branches for lf in b["leaves"]]
    packages_data.append({
        "key": "L3", "title": ARCH_LAYERS[4]["title"], "label": _short_layer_label(4),
        "tech": "forge_* + contract.json", "badge": "L3", "color": ARCH_LAYERS[4]["color"],
        "desc": layer_desc("L3"), "branches": branches, "counts": _group_counts(l3_leaves),
        "meta": "%d 个组成文件 + %d 段契约" % (len(l3_leaves) - len(seg), len(seg)),
        "meta2": "白名单 + 统一形状 + 审计",
    })

    # ---- L4 ----
    branches = []
    by_pkg: dict[str, list] = {}
    for name, tool in tools.items():
        by_pkg.setdefault(str(tool.get("package") or "core"), []).append(name)
    pkg_titles = {p["key"]: (p.get("title"), p.get("badge")) for p in PACKAGES}
    for pkey in [p["key"] for p in PACKAGES] + sorted(k for k in by_pkg if k not in pkg_titles):
        names = by_pkg.get(pkey) or []
        if not names:
            continue
        leaves = []
        for name in names:
            tool = tools[name]
            op_names = tool.get("ops") or []
            op_name = op_names[0] if op_names else ""
            level = str((tool.get("support") or {}).get("level") or "stable")
            leaves.append(_arch_leaf(name, "tool", doc=str((ops.get(op_name) or {}).get("doc") or ""),
                                     tag="" if level == "stable" else level,
                                     status=_status(True, level), package="L4",
                                     extra={"op": op_name, "ops": list(op_names), "level": level}))
        title, badge = pkg_titles.get(pkey, ("其他包 · %s" % pkey, pkey))
        branches.append({"name": title or pkey, "desc": "包 %s 的已注册工具" % (badge or pkey),
                         "leaves": leaves})
    l4_unknown_pkgs = sorted(k for k in by_pkg if k not in pkg_titles)
    if l4_unknown_pkgs:
        arch_issues.append("L4：%d 个工具包未在 PACKAGES 登记（%s）" % (
            len(l4_unknown_pkgs), "、".join(l4_unknown_pkgs[:6])))
    for bname, bdesc, token in L4_EXTRA_BRANCHES:
        if token == "@mcp":
            bdesc = "客户端只看到 %d 个工具：搜索 / 说明 / 统一调用" % len(mcp_tools)
            leaves = [_arch_leaf(n, "tool", doc="MCP 发现工具", status="stable", package="L4")
                      for n in mcp_tools]
        elif token == "@dock":
            leaves = [_arch_leaf(n, "module", doc=doc, status="module", package="L4")
                      for n, doc in DOCK_PAGES]
        elif token == "@docktools":
            leaves = [_arch_leaf(n, "module", doc=doc, status="module", package="L4")
                      for n, doc in DOCK_TOOLS]
        else:
            leaves = [_arch_leaf(n, "module", doc="不进生产链路，只给人和模型看", status="module",
                                 package="L4") for n in SKILL_SURFACES]
        if leaves:
            branches.append({"name": bname, "desc": bdesc, "leaves": leaves})
    l4_leaves = [lf for b in branches for lf in b["leaves"]]
    packages_data.append({
        "key": "L4", "title": ARCH_LAYERS[5]["title"], "label": _short_layer_label(5),
        "tech": "MCP / Dock / skill / CLI", "badge": "L4", "color": ARCH_LAYERS[5]["color"],
        "desc": layer_desc("L4"), "branches": branches, "counts": _group_counts(l4_leaves),
        "meta": "%d 个工具 + %d MCP" % (len(tools), len(mcp_tools)),
        "meta2": "只跟 L3 说话",
    })

    for pdata in packages_data:
        for br in pdata["branches"]:
            for leaf in br["leaves"]:
                leaf["branch"] = br["name"]

    all_leaves = [lf for p in packages_data for b in p["branches"] for lf in b["leaves"]]
    # 频次语义：一次成功 op 调用沿着「L4 工具 → L3 网关 → L2 op → L1/SH 模块 → L0 COM」
    # 逐层归因；L1/SH 模块与 L0 COM 名字用静态依赖闭包挂 heatOps，实际次数仍实时取自
    # usage/failure 快照。契约段、旁路模块与离线替身不参与。
    _apply_arch_heat_attribution(repo, packages_data, ops, file_of_stem, layer_of, l0_leaves)
    slim_marks.apply_tree_marks(packages_data, repo, ops, usage=usage)
    judged = summarize_judged(packages_data)
    all_leaves = [lf for p in packages_data for b in p["branches"] for lf in b["leaves"]]

    # 契约快照新鲜度：工具/op/能力域是这次现场扫源码算的，但 op 语义、不变量、SH 登记三段的
    # 条数只有 contract.json 里有（build_contract 不算它们）。源码比快照新时，这几段的数字可能过期。
    newer = 0
    if contract_mtime:
        for p in py_files:
            try:
                if p.stat().st_mtime > contract_mtime + 1:
                    newer += 1
            except OSError:
                continue
    snapshot = {
        "file": "contract.json",
        "mtime": (time.strftime("%Y-%m-%d %H:%M", time.localtime(contract_mtime))
                  if contract_mtime else ""),
        "diskSegments": sorted(disk_used),
        "segCounts": {
            "opSemantics": len(contract.get("opSemantics", {}).get("items") or []),
            "invariants": len(contract.get("invariants", {}).get("items") or []),
            "shLayer": len(contract.get("shLayer", {}).get("items") or []),
        },
        "newerSources": newer,
        "stale": bool(newer),
    }
    return {
        "mode": "arch",
        "version": "arch",
        "updated": time.strftime("%Y-%m-%d %H:%M"),
        "rootTitle": "SW Forge 架构分层",
        "rootSub": "L0 COM → L1 底座 → SH 共享 → L2 语义 → L3 网关 → L4 消费端 · %d 个节点" % len(all_leaves),
        "filterAllLabel": "全部层",
        "leafUnit": "个节点",
        "counts": {
            "packages": len(packages_data),
            "tools": len(tools), "ops": len(ops), "leaves": len(all_leaves),
            "opOnly": len(op_only), "mcp": len(mcp_tools),
            "toolStable": judged["toolStable"], "toolBeta": judged["toolBeta"],
            "opStable": judged["opStable"], "opBeta": judged["opBeta"], "opExp": judged["opExp"],
            "opOnlyStable": judged["opOnlyStable"], "opOnlyBeta": judged["opOnlyBeta"],
            "opOnlyExp": judged["opOnlyExp"],
            "stable": judged["stable"], "beta": judged["beta"], "experimental": judged["experimental"],
            "unclassified": 0,
        },
        "packages": packages_data,
        "mcpTools": [],
        "classificationIssues": [],
        # 映射覆盖门：分组表落后于代码时，这里非空（测试里断言必须为空）。
        "archIssues": arch_issues,
        "coverage": {
            "l0Others": len(com_others),
            "l1Unmapped": len(l1_unmapped),
            "l4UnknownPkgs": len(l4_unknown_pkgs),
        },
        # 数字来源声明：哪些是本次源码现算、哪些读的是契约快照
        "numberSources": {
            "live": ["L0 点名密度", "L1 模块与行数", "SH 模块与行数", "L2 op 与能力域", "L3 计数段", "L4 工具与 MCP"],
            "snapshot": snapshot["diskSegments"],
        },
        "contractSnapshot": snapshot,
    }


def load_arch_data(repo: str | Path, usage=None) -> dict:
    return build_arch_data(repo, usage=usage)


# ---------------------------------------------------------------- 跨层边（详情条）
# 与 scripts/contract.py 的边界段同一口径：同一套 COM 模块名、业务 SH 清单、按文件归层规则，
# 但按**单个文件**现算，只服务于 Dock 详情条；不参与契约判定，也不写进 contract.json。
_EDGE_SCOPE: dict = {}

EDGE_ORDER = ("COM", "L1", "L2", "GW", "SH", "同层", "外部")

EDGE_CAT_LABELS = {
    "l2ToCom": "L2 直取 COM",
    "shToCom": "SH 直取 COM",
    "shToL2": "SH 依赖 L2",
    "l1ToBusinessSh": "L1 依赖业务 SH",
    "l1DomainBusinessSh": "L1 域依赖业务 SH",
    "l2SameLayer": "L2 跨文件同层",
    "gwCrossLayer": "GW 越层",
    "gwToSh": "GW 依赖 SH",
}


def _edge_scope(repo: Path):
    """(contract 模块, {stem: 层}, {stem: 相对路径})，按仓库缓存。"""
    key = str(repo)
    hit = _EDGE_SCOPE.get(key)
    if hit is not None:
        return hit
    contract_mod = _load_contract_module(repo)
    files, layer_of = contract_mod.scan_layers(str(repo))
    stem_file = {}
    for path in files:
        stem = Path(path).stem
        if stem in stem_file:
            continue
        try:
            rel = str(Path(path).relative_to(repo)).replace("\\", "/")
        except ValueError:
            rel = Path(path).name
        stem_file[stem] = rel
    hit = (contract_mod, layer_of, stem_file)
    _EDGE_SCOPE[key] = hit
    return hit


def _op_file_index(repo: Path) -> dict:
    """op 名 → 源文件相对路径，取自已同步的 contract.json。"""
    key = str(repo) + "|ops"
    hit = _EDGE_SCOPE.get(key)
    if hit is not None:
        return hit
    index = {}
    try:
        data = json.loads((repo / "contract.json").read_text(encoding="utf-8"))
        for op in data.get("ops") or []:
            name = str(op.get("name") or "")
            file = str(op.get("file") or "")
            if name and file and name not in index:
                index[name] = file
    except (OSError, ValueError):
        index = {}
    _EDGE_SCOPE[key] = index
    return index


def _boundary_whitelist(repo: Path) -> set:
    """登记过的边界例外，键形如 "rel:行号 模块" 或 "rel:行号"。"""
    key = str(repo) + "|wl"
    hit = _EDGE_SCOPE.get(key)
    if hit is not None:
        return hit
    keys = set()
    try:
        data = json.loads(
            (repo / "scripts" / "data" / "layer_boundary_baseline.json").read_text(encoding="utf-8"))
        for item in data.get("whitelist") or []:
            site = str(item.get("site") or "").strip()
            mod = str(item.get("mod") or "").strip()
            if site and mod:
                keys.add("%s %s" % (site, mod))
            elif site:
                keys.add(site)
    except (OSError, ValueError):
        keys = set()
    _EDGE_SCOPE[key] = keys
    return keys


def _boundary_base(repo: Path) -> dict:
    """边界基线计数（scripts/data/layer_boundary_baseline.json 的 counts）。"""
    key = str(repo) + "|base"
    hit = _EDGE_SCOPE.get(key)
    if hit is not None:
        return hit
    base = {}
    try:
        data = json.loads(
            (repo / "scripts" / "data" / "layer_boundary_baseline.json").read_text(encoding="utf-8"))
        base = {k: int(v) for k, v in (data.get("counts") or {}).items() if isinstance(v, int)}
    except (OSError, ValueError):
        base = {}
    _EDGE_SCOPE[key] = base
    return base


def _edge_cat(contract_mod, src: str, tgt, mod: str, stem: str) -> str:
    """把一条 import 归到契约的八类边界；空串表示不属边界。"""
    com = getattr(contract_mod, "COM_MODULES", set())
    business = getattr(contract_mod, "BUSINESS_SH", set())
    domain_files = getattr(contract_mod, "L1_DOMAIN_FILES", set())
    if src == "L2" and mod in com:
        return "l2ToCom"
    if src == "SH" and mod in com:
        return "shToCom"
    if src == "L1" and mod in business:
        return "l1DomainBusinessSh" if stem in domain_files else "l1ToBusinessSh"
    if src == "SH" and tgt == "L2":
        return "shToL2"
    if src == "L2" and tgt == "L2":
        return "l2SameLayer"
    if src == "GW" and tgt in ("L1", "L2"):
        return "gwCrossLayer"
    if src == "GW" and tgt == "SH":
        return "gwToSh"
    return ""


def layer_edges_of(repo, leaf) -> dict:
    """算一个叶所属 Python 文件的跨层 import 出边；非 py 叶返回 ok=False + 原因。

    只读：不写契约、不改基线。`violations` 是**去掉登记例外后**剩下的边界穿透点。
    """
    repo = Path(repo)
    info = {"ok": False, "reason": "", "file": "", "layer": "", "out": {},
            "targets": [], "violations": [], "whitelisted": 0}
    kind = str(leaf.get("kind") or "")
    rel = str(leaf.get("path") or "")
    if kind == "tool":
        info["reason"] = "JS 工具，跨层 import 边不适用"
        return info
    if kind in ("com", "segment"):
        info["reason"] = "这一层是接口名 / 契约段，没有 Python 源文件"
        return info
    if not rel:
        rel = _op_file_index(repo).get(str(leaf.get("op") or leaf.get("name") or ""), "")
    if not rel or not rel.endswith(".py"):
        info["reason"] = "找不到对应 Python 源文件"
        return info
    path = repo / rel
    if not path.is_file():
        info["reason"] = "源文件不在当前工作区：%s" % rel
        return info

    contract_mod, layer_of, _ = _edge_scope(repo)
    stem = Path(rel).stem
    src = layer_of.get(stem, "SH")
    whitelist = _boundary_whitelist(repo)
    out, mods, cats, cats_open, violations = {}, {}, {}, {}, []
    for lineno, mod in contract_mod._import_sites(str(path)):
        tgt = layer_of.get(mod)
        if mod in getattr(contract_mod, "COM_MODULES", set()):
            key = "COM"
        elif tgt == src:
            key = "同层"
        elif tgt in ("L1", "L2", "GW", "SH"):
            key = tgt
        else:
            key = "外部"
        out[key] = out.get(key, 0) + 1
        if key != "外部":
            mods[mod] = mods.get(mod, 0) + 1
        cat = _edge_cat(contract_mod, src, tgt, mod, stem)
        if not cat:
            continue
        cats[cat] = cats.get(cat, 0) + 1
        site = "%s:%d" % (rel, lineno)
        if site in whitelist or ("%s %s" % (site, mod)) in whitelist:
            info["whitelisted"] += 1
        else:
            cats_open[cat] = cats_open.get(cat, 0) + 1
            violations.append({"cat": cat, "site": site, "mod": mod})
    info.update({
        "ok": True, "file": rel, "layer": src,
        "out": {k: v for k, v in out.items() if v},
        "targets": sorted(mods.items(), key=lambda kv: (-kv[1], kv[0]))[:5],
        "cats": cats,
        "catsOpen": cats_open,
        "violations": violations,
        "base": _boundary_base(repo),
    })
    return info


# 频次热力档位（成功调用次数）：默认累计 0 / 1–9 / 10–39 / 40–99 / 100+；
# 时间窗按近7天改用更细的 0 / 1–4 / 5–19 / 20–49 / 50+，避免累计饱和。
# 使用紫红系热度，避免和 stable 绿、beta 橙、op-only 蓝的状态圆点混淆。
HEAT_RANGE_LABELS = {"7": "近7天", "30": "近30天", "all": "累计"}
HEAT_SUCCESS_BINS = {
    "7": ("0", "1–4", "5–19", "20–49", "50+"),
    "30": ("0", "1–9", "10–39", "40–99", "100+"),
    "all": ("0", "1–9", "10–39", "40–99", "100+"),
}
FAIL_HEAT_BINS = {
    "7": ("0", "1–2", "3–9", "10–29", "30+"),
    "30": ("0", "1–2", "3–9", "10–29", "30+"),
    "all": ("0", "1–2", "3–9", "10–29", "30+"),
}
HEAT_THRESHOLDS = {
    "7": (1, 5, 20, 50),
    "30": (1, 10, 40, 100),
    "all": (1, 10, 40, 100),
}
FAIL_HEAT_THRESHOLDS = {
    "7": (1, 3, 10, 30),
    "30": (1, 3, 10, 30),
    "all": (1, 3, 10, 30),
}
HEAT_STYLES = (
    {"label": "0", "bg": "#0F1726", "border": "#22324C", "bar": "#3E5370",
     "badge": "#8EA3C2", "badgeBg": "#162033"},
    {"label": "1-9", "bg": "#13243F", "border": "#31547F", "bar": "#5B8DEF",
     "badge": "#BFD9FF", "badgeBg": "#1A3358"},
    {"label": "10-39", "bg": "#1B2350", "border": "#494B96", "bar": "#8B7BFF",
     "badge": "#D9D1FF", "badgeBg": "#282B68"},
    {"label": "40-99", "bg": "#2A2153", "border": "#6A4BA3", "bar": "#C77BFF",
     "badge": "#F0D9FF", "badgeBg": "#3A2A6E"},
    {"label": "100+", "bg": "#3A1D3F", "border": "#8E3A67", "bar": "#FF6B9D",
     "badge": "#FFD2E1", "badgeBg": "#551F4C"},
)

# 失败/拦截热力档位：0 / 1–2 / 3–9 / 10–29 / 30+。
FAIL_HEAT_STYLES = (
    {"label": "0", "bg": "#0F1726", "border": "#22324C", "bar": "#3E5370",
     "badge": "#8EA3C2", "badgeBg": "#162033"},
    {"label": "1-2", "bg": "#2B1C1B", "border": "#5E3A35", "bar": "#D97757",
     "badge": "#FFD0C2", "badgeBg": "#3A2421"},
    {"label": "3-9", "bg": "#381D1B", "border": "#8A4539", "bar": "#FF7A5C",
     "badge": "#FFDAD0", "badgeBg": "#4A2420"},
    {"label": "10-29", "bg": "#451A20", "border": "#AD4550", "bar": "#FF5C7A",
     "badge": "#FFD6DE", "badgeBg": "#561E2B"},
    {"label": "30+", "bg": "#50151F", "border": "#D44562", "bar": "#FF3B6B",
     "badge": "#FFE0E7", "badgeBg": "#641A2A"},
)


def normalize_heat_range(range_key) -> str:
    key = str(range_key or "").strip().lower()
    return key if key in HEAT_RANGE_LABELS else "all"


def heat_bin_labels(mode: str, range_key: str = "all") -> tuple[str, ...]:
    """返回由低到高的 5 个档位文案。"""
    key = normalize_heat_range(range_key)
    if str(mode or "").strip().lower().startswith("fail"):
        return FAIL_HEAT_BINS[key]
    return HEAT_SUCCESS_BINS[key]


def _level_from_thresholds(count, thresholds) -> int:
    n = max(0, int(count or 0))
    t1, t2, t3, t4 = thresholds
    if n >= t4:
        return 4
    if n >= t3:
        return 3
    if n >= t2:
        return 2
    if n >= t1:
        return 1
    return 0


def heat_level(count: int, range_key: str = "all") -> int:
    """成功调用次数映射到热度档位 0–4；默认累计口径，可按时间窗缩放。"""
    return _level_from_thresholds(count, HEAT_THRESHOLDS[normalize_heat_range(range_key)])


def failure_heat_level(count: int, range_key: str = "all") -> int:
    """失败/拦截次数映射到热度档位 0–4。"""
    return _level_from_thresholds(count, FAIL_HEAT_THRESHOLDS[normalize_heat_range(range_key)])


def format_count(count: int) -> str:
    return f"{max(0, int(count or 0)):,}"


def normalize_failures(usage) -> dict:
    """把 usage 快照或 {name: row} 统一成小写名字 -> {count,last,code,msg} 映射。"""
    out: dict[str, dict] = {}
    if not isinstance(usage, dict):
        return out
    rows = usage.get("failures") if isinstance(usage.get("failures"), list) else None
    source = rows if rows is not None else usage
    if isinstance(source, list):
        pairs = ((row.get("name"), row) for row in source if isinstance(row, dict))
    elif isinstance(source, dict):
        pairs = ((name, row) for name, row in source.items()
                 if name not in ("tools", "failures", "errorCodes") and isinstance(row, dict))
    else:
        return out
    for name, row in pairs:
        if not isinstance(name, str) or not name.strip():
            continue
        try:
            count = max(0, int(row.get("count") or 0))
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue
        out[name.strip().lower()] = {
            "count": count,
            "last": str(row.get("last") or "").strip(),
            "code": str(row.get("code") or "").strip(),
            "msg": str(row.get("msg") or "").strip(),
        }
    return out


def normalize_usage(usage) -> dict:
    """把 usage 快照或 {name: row} 统一成小写名字 -> {count,last} 映射。"""
    out: dict[str, dict] = {}
    if not isinstance(usage, dict):
        return out
    tools_field = usage.get("tools")
    rows_field = usage.get("tools") if isinstance(usage.get("tools"), list) else None

    def add(name, row):
        if not isinstance(name, str) or not name.strip():
            return
        last = ""
        if isinstance(row, dict):
            try:
                count = max(0, int(row.get("count") or 0))
            except (TypeError, ValueError):
                count = 0
            last = str(row.get("last") or "").strip()
        elif isinstance(row, (int, float)):
            count = max(0, int(row))
        else:
            return
        if count <= 0:
            return
        out[name.strip().lower()] = {"count": count, "last": last}

    if rows_field is not None:
        for row in rows_field:
            if isinstance(row, dict):
                add(row.get("name"), row)
    elif isinstance(tools_field, dict):
        for name, row in tools_field.items():
            add(name, row)
    else:
        for name, row in usage.items():
            if name == "tools":
                continue
            add(name, row)
    return out


def usage_for_leaf(usage_map, leaf: dict) -> dict | None:
    """按叶取频次：工具叶把该工具暴露的所有 op 次数相加（工具可暴露多个 op），
    架构叶（模块 / COM 名字）把归因到它的 op 次数相加，op 叶按叶名/op 名匹配。"""
    if not isinstance(usage_map, dict) or not isinstance(leaf, dict):
        return None
    # 显式空 heatOps 表示“该模块没有归因到任何 op”，不要回退到同名 op 造成误匹配。
    ops = leaf.get("heatOps")
    if ops is None:
        ops = leaf.get("ops")
    if isinstance(ops, list):
        total = 0
        last = ""
        for op in ops:
            row = usage_map.get(str(op or "").strip().lower())
            if not isinstance(row, dict):
                continue
            try:
                total += max(0, int(row.get("count") or 0))
            except (TypeError, ValueError):
                continue
            stamp = str(row.get("last") or "")
            if stamp > last:
                last = stamp
        if total > 0:
            return {"count": total, "last": last, "opCount": len(ops)}
        return None
    for key in (leaf.get("name"), leaf.get("op")):
        k = str(key or "").strip().lower()
        if k and k in usage_map:
            return usage_map[k]
    return None


def classification_issues(contract: dict) -> list[str]:
    """检查 PACKAGES 与 contract 的映射一致性：漏分、错包、重复。

    返回中文问题列表；空列表表示分类与当前 contract 完全对齐。
    新增工具若还没登记到 PACKAGES，会作为「未归类」出现在树里，同时在这里被列出。
    """
    tools = {t["name"]: t for t in contract.get("tools") or [] if isinstance(t, dict) and t.get("name")}
    ops = {o["name"]: o for o in contract.get("ops") or [] if isinstance(o, dict) and o.get("name")}
    op_only = set(contract.get("opOnly") or [])
    valid = set(tools) | op_only
    issues: list[str] = []
    seen: dict[str, str] = {}
    for pkg in PACKAGES:
        pkey = pkg["key"]
        for spec in pkg["branches"]:
            bname = spec[0]
            keys = spec[2] if len(spec) >= 3 else spec[1]
            for key in keys:
                where = f"{pkey}/{bname}"
                if key not in valid:
                    issues.append(f"{where}: 未知条目 {key}")
                    continue
                actual = tools[key].get("package") if key in tools else (ops.get(key) or {}).get("package")
                if actual and actual != pkey:
                    issues.append(f"{where}: {key} 属于 {actual} 包，不应挂在 {pkey} 包")
                if key in seen:
                    issues.append(f"{key} 重复归类：{seen[key]} 与 {where}")
                else:
                    seen[key] = where
    for key in sorted(valid - set(seen)):
        actual = tools[key].get("package") if key in tools else (ops.get(key) or {}).get("package")
        issues.append(f"{actual or '?'}: 工具未归类 {key}")
    return issues


def _status(registered: bool, level: str) -> str:
    if registered:
        return "beta" if level == "beta" else "stable"
    if level == "experimental":
        return "exp"
    if level == "beta":
        return "opbeta"
    return "op"


def _tag(registered: bool, level: str) -> str:
    if registered:
        return "beta" if level != "stable" else ""
    if level == "experimental":
        return "版本不适配"
    if level == "beta":
        return "op-only·beta"
    return "op-only"


def _resolve_leaf(key: str, tools: dict, ops: dict, op_only: set) -> dict | None:
    if key in tools:
        tool = tools[key]
        op_names = tool.get("ops") or []
        op = op_names[0] if op_names else ""
        level = str((tool.get("support") or {}).get("level") or "stable")
        return {
            "name": key,
            "op": op,
            "toolOps": list(op_names),
            "registered": True,
            "level": level,
            "status": _status(True, level),
            "tag": _tag(True, level),
            "package": tool.get("package") or "",
            "doc": str((ops.get(op) or {}).get("doc") or ""),
        }
    if key in op_only:
        op = ops.get(key) or {}
        level = str((op.get("support") or {}).get("level") or "stable")
        return {
            "name": key,
            "op": key,
            "registered": False,
            "level": level,
            "status": _status(False, level),
            "tag": _tag(False, level),
            "package": op.get("package") or "",
            "doc": str(op.get("doc") or ""),
        }
    return None


def build_tree_data(contract: dict, version: str = "unknown", updated: str = "",
                    repo: str | Path | None = None, usage=None) -> dict:
    """Build a stable tree model from contract.json.

    Unknown/new contract entries are appended to their package's 未归类 branch.
    Mapping entries no longer present in contract.json are skipped gracefully.
    """
    tools = {t["name"]: t for t in contract.get("tools") or [] if isinstance(t, dict) and t.get("name")}
    ops = {o["name"]: o for o in contract.get("ops") or [] if isinstance(o, dict) and o.get("name")}
    op_only = set(contract.get("opOnly") or [])
    mcp_tools = list(contract.get("mcpTools") or [])

    mapped: dict[str, set] = {}
    packages_data = []
    for pkg in PACKAGES:
        pkey = pkg["key"]
        used: set[str] = set()
        branches = []
        for branch_spec in pkg["branches"]:
            if len(branch_spec) >= 3:
                bname, bdesc, keys = branch_spec[0], branch_spec[1], branch_spec[2]
            else:
                bname, bdesc, keys = branch_spec[0], "", branch_spec[1]
            leaves = []
            for key in keys:
                leaf = _resolve_leaf(key, tools, ops, op_only)
                if leaf is None:
                    continue
                if leaf["package"] != pkey:
                    continue
                leaf["branch"] = bname
                leaves.append(leaf)
                used.add(key)
            if leaves:
                branches.append({"name": bname, "desc": bdesc, "leaves": leaves})
        mapped[pkey] = used
        packages_data.append({
            "key": pkey, "title": pkg["title"], "label": pkg["label"],
            "tech": pkg.get("tech", ""), "badge": pkg["badge"],
            "desc": pkg["desc"], "color": pkg["color"],
            "branches": branches,
        })

    # 回填 contract 中新增但人工分支未覆盖的条目（不影响既有映射）。
    for pkey, pdata in zip(mapped, packages_data):
        extras = []
        for key in tools:
            if tools[key].get("package") == pkey and key not in mapped[pkey]:
                leaf = _resolve_leaf(key, tools, ops, op_only)
                if leaf:
                    leaf["branch"] = "未归类"
                    extras.append(leaf)
        for key in sorted(op_only):
            if key in mapped[pkey]:
                continue
            leaf = _resolve_leaf(key, tools, ops, op_only)
            if leaf and leaf["package"] == pkey:
                leaf["branch"] = "未归类"
                extras.append(leaf)
        if extras:
            pdata["branches"].append({
                "name": "未归类", "desc": "尚未登记到二级分组的工具", "leaves": extras,
            })

    slim_marks.apply_tree_marks(packages_data, repo, ops, usage=usage)
    judged = summarize_judged(packages_data)

    total_registered = total_op_only = 0
    for pdata in packages_data:
        leaves = [lf for b in pdata["branches"] for lf in b["leaves"]]
        registered = sum(1 for lf in leaves if lf.get("registered") is not False)
        only = len(leaves) - registered
        total_registered += registered
        total_op_only += only

    unclassified = sum(
        len(b["leaves"]) for p in packages_data for b in p["branches"] if b["name"] == "未归类"
    )
    return {
        "version": str(version or "unknown"),
        "updated": updated,
        "counts": {
            "packages": len(packages_data),
            "tools": total_registered,
            "ops": len(ops),
            "leaves": total_registered + total_op_only,
            "opOnly": total_op_only,
            "toolStable": judged["toolStable"],
            "toolBeta": judged["toolBeta"],
            "opStable": judged["opStable"],
            "opBeta": judged["opBeta"],
            "opExp": judged["opExp"],
            "opOnlyStable": judged["opOnlyStable"],
            "opOnlyBeta": judged["opOnlyBeta"],
            "opOnlyExp": judged["opOnlyExp"],
            "mcp": len(mcp_tools),
            "stable": judged["stable"],
            "beta": judged["beta"],
            "experimental": judged["experimental"],
            "unclassified": unclassified,
        },
        "packages": packages_data,
        "mcpTools": mcp_tools,
        "classificationIssues": classification_issues(contract),
    }


def load_tree_data(contract_path: str | Path, package_json_path: str | Path | None = None,
                   usage=None) -> dict:
    contract_path = Path(contract_path)
    with open(contract_path, "r", encoding="utf-8-sig") as fh:
        contract = json.load(fh)
    version = "unknown"
    if package_json_path:
        try:
            with open(Path(package_json_path), "r", encoding="utf-8-sig") as fh:
                version = str(json.load(fh).get("version") or "unknown")
        except Exception:  # noqa: BLE001
            pass
    updated = time.strftime("%Y-%m-%d", time.localtime(contract_path.stat().st_mtime))
    return build_tree_data(contract, version=version, updated=updated,
                           repo=contract_path.parent, usage=usage)


def _load_contract_module(repo: Path):
    path = repo / "scripts" / "contract.py"
    if not path.is_file():
        raise FileNotFoundError("找不到 scripts/contract.py：%s" % path)
    spec = importlib.util.spec_from_file_location("forge_dock_skilltree_contract", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 contract.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_tree_data_live(repo: str | Path, package_json_path: str | Path | None = None,
                        usage=None) -> dict:
    """直接扫描当前工作区代码构建技能树，不依赖 contract.json 是否同步。"""
    repo = Path(repo)
    contract_mod = _load_contract_module(repo)
    result = contract_mod.build_contract(str(repo))
    contract = result[0] if isinstance(result, tuple) else result
    problems: list[str] = []
    try:
        support = contract_mod.load_support_module(str(repo), problems)
        if support is not None:
            contract_mod.attach_support(contract, support.SUPPORT)
    except Exception:  # noqa: BLE001
        pass
    version = "unknown"
    pkg_path = Path(package_json_path) if package_json_path else (repo / "package.json")
    try:
        with open(pkg_path, "r", encoding="utf-8-sig") as fh:
            version = str(json.load(fh).get("version") or "unknown")
    except Exception:  # noqa: BLE001
        pass
    return build_tree_data(contract, version=version, updated=time.strftime("%Y-%m-%d"),
                           repo=repo, usage=usage)


def _font(px: int, weight=QFont.Normal, mono: bool = False) -> QFont:
    # 树节点名称含中文，等宽西文字体（Cascadia Mono）缺中文字形会触发 Windows 字体回退扫描，
    # 首次绘制可卡数秒；统一用界面中文字体，mono 参数保留兼容旧调用。
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(px)
    f.setWeight(weight)
    return f


class SkillTreeCanvas(QWidget):
    """Self-painted collapsible skill tree; fits viewport width and scrolls vertically."""

    detailChanged = Signal(object)

    C = theme.COLORS

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._data: dict | None = None
        self._query = ""
        self._only_risk = False
        self._pkg_filter = "all"
        self._collapsed: set[str] = set()
        self._hover_leaf: dict | None = None
        self._selected_leaf: dict | None = None
        self._layout: dict = {}
        self._hits: list[tuple[str, object, QRectF]] = []
        self._leaf_rects: dict[str, QRectF] = {}
        self._layout_width = -1
        self._usage: dict[str, dict] = {}
        self._failures: dict[str, dict] = {}
        self._heatmap = False
        self._heat_mode = "success"
        self._heat_range = "all"
        # 横向铺开：叶子不按视口宽换行，画布按内容自然变宽，由外层滚动区出横向拖动条。
        self._wide = False
        self._content_w = 0
        # 架构视图导图式布局：层节点在左侧对齐上下排列，展开后向右长出分组列与叶列；层与分组默认收纳。
        self._columns = False
        self._mode = ""
        # 架构视图里已展开的分组（键为「层::分组」）；空集＝分组默认收纳，点分组节点才长叶列。
        self._expanded_groups: set[str] = set()
        # 右侧子树独立向上平移的锚点与当前位移；左侧层链固定不动。
        self._pan_request: tuple[str, str] | None = None
        self._right_pan_y = 0.0
        self._pan_range = (0.0, 0.0)

        self._f_root_title = _font(17, QFont.Bold)
        self._f_root_sub = _font(10)
        self._f_pkg = _font(13, QFont.DemiBold)
        self._f_badge = _font(9, QFont.DemiBold)
        self._f_desc = _font(10)
        self._f_meta = _font(10, QFont.DemiBold)
        self._f_meta_small = _font(9)
        self._f_branch = _font(10, QFont.DemiBold)
        self._f_branch_cnt = _font(9)
        self._f_leaf = _font(10, QFont.Normal, mono=True)
        self._f_tag = _font(8, QFont.DemiBold)
        self._f_slim = _font(10, QFont.Bold)
        self._f_beta = _font(9, QFont.Bold)
        self._f_heat = _font(8, QFont.DemiBold)
        self._f_mcp = _font(10, QFont.DemiBold, mono=True)
        self._f_empty = _font(12)

    # ---------------------------------------------------------------- data / filter API
    def set_data(self, data: dict | None):
        mode = str((data or {}).get("mode") or "")
        columns = mode == "arch"
        if columns != self._columns or mode != self._mode:
            self._columns = columns
            if columns and data:
                # 进架构视图默认全部收纳：六层先对齐左侧上下排成一列，要看哪层点哪层。
                self._collapsed = {p["key"] for p in data.get("packages") or []}
                self._expanded_groups = set()
                self._pan_request = None
                self._right_pan_y = 0.0
        self._mode = mode
        self._data = data
        self._hover_leaf = None
        self._selected_leaf = None
        self.relayout(force=True)

    def apply_heat_state(self, *, usage=None, failures=None, mode=None, heatmap=None,
                         range_key=None):
        """批量更新热力数据/模式/时间范围/开关，只触发一次 relayout。"""
        old_heatmap = self._heatmap
        old_mode = self._heat_mode
        old_range = self._heat_range
        data_changed = False
        if usage is not None:
            clean = normalize_usage(usage)
            if clean != self._usage:
                self._usage = clean
                data_changed = True
        if failures is not None:
            clean = normalize_failures(failures)
            if clean != self._failures:
                self._failures = clean
                data_changed = True
        if mode is not None:
            clean_mode = "failure" if str(mode or "").strip().lower().startswith("fail") else "success"
            if clean_mode != self._heat_mode:
                self._heat_mode = clean_mode
        if range_key is not None:
            clean_range = normalize_heat_range(range_key)
            if clean_range != self._heat_range:
                self._heat_range = clean_range
        if heatmap is not None:
            self._heatmap = bool(heatmap)
        mode_changed = self._heat_mode != old_mode
        range_changed = self._heat_range != old_range
        heatmap_changed = self._heatmap != old_heatmap
        if heatmap_changed or (self._heatmap and (data_changed or mode_changed or range_changed)):
            self.relayout(force=True)
        elif data_changed or mode_changed or range_changed:
            self.update()

    def set_usage(self, usage):
        """更新成功调用频次；传 usage 快照或 {工具名: {count,last}}。"""
        self.apply_heat_state(usage=usage)

    def set_failures(self, failures):
        """更新失败/拦截统计；传 usage 快照或 {工具名: {count,last,code,msg}}。"""
        self.apply_heat_state(failures=failures)

    def set_heat_mode(self, mode: str):
        """切换热力指标：success=成功调用次数，failure=失败/拦截次数。"""
        self.apply_heat_state(mode=mode)

    def heat_mode(self) -> str:
        return self._heat_mode

    def set_heatmap(self, enabled: bool):
        """开发者模式专用：开关技能叶频次热力视图（保留状态圆点/标签）。"""
        self.apply_heat_state(heatmap=bool(enabled))

    def set_heat_range(self, range_key: str):
        """切换热力时间范围：7 / 30 / all。"""
        self.apply_heat_state(range_key=range_key)

    def heat_range(self) -> str:
        return self._heat_range

    def leaf_usage(self, leaf: dict) -> dict | None:
        return usage_for_leaf(self._usage, leaf)

    def leaf_failure(self, leaf: dict) -> dict | None:
        return usage_for_leaf(self._failures, leaf)

    def _heat_row(self, leaf: dict) -> dict | None:
        if self._heat_mode == "failure":
            return self.leaf_failure(leaf)
        return self.leaf_usage(leaf)

    def _heat_count(self, leaf: dict) -> int:
        row = self._heat_row(leaf) or {}
        return max(0, int(row.get("count") or 0))

    def set_wide(self, enabled: bool):
        """横向铺开：叶子不换行，画布按内容自然变宽；关闭时回到按视口宽换行。"""
        enabled = bool(enabled)
        if enabled == self._wide:
            return
        self._wide = enabled
        self._content_w = 0
        if not enabled:
            self.setMinimumWidth(0)
        self.relayout(force=True)

    def wide(self) -> bool:
        return self._wide

    def content_width(self) -> int:
        return int(self._content_w or 0)

    def set_query(self, text: str):
        q = (text or "").strip().lower()
        if q != self._query:
            self._query = q
            if q:
                self._collapsed.clear()
                self._expanded_groups.clear()
                self._pan_request = None
            self.relayout(force=True)

    def set_only_risk(self, checked: bool):
        checked = bool(checked)
        if checked != self._only_risk:
            self._only_risk = checked
            if checked:
                self._collapsed.clear()
                self._expanded_groups.clear()
                self._pan_request = None
            self.relayout(force=True)

    def set_package_filter(self, key: str):
        key = key or "all"
        if key != self._pkg_filter:
            self._pkg_filter = key
            if key != "all":
                self._collapsed.discard(key)
            self.relayout(force=True)

    def set_collapsed_all(self, collapsed: bool):
        if not self._data:
            return
        if collapsed:
            self._collapsed = {p["key"] for p in self._data["packages"]}
            self._expanded_groups = set()
        else:
            self._collapsed.clear()
            self._expanded_groups = {
                "%s::%s" % (p["key"], br["name"])
                for p in self._data["packages"] for br in p.get("branches") or []
            }
        self._pan_request = None
        self._right_pan_y = 0.0
        self.relayout(force=True)

    # ---------------------------------------------------------------- filtering helpers
    def _leaf_matches(self, leaf: dict, pkg: dict, branch_name: str) -> bool:
        if self._only_risk and leaf["status"] not in ("beta", "opbeta", "op", "exp"):
            return False
        if not self._query:
            return True
        hay = " ".join([
            leaf["name"], leaf["op"], leaf["level"], leaf["status"], leaf["tag"],
            leaf["doc"], pkg["title"], pkg["badge"], branch_name,
        ]).lower()
        return self._query in hay

    def _filtered_packages(self) -> list[dict]:
        if not self._data:
            return []
        out = []
        for pkg in self._data["packages"]:
            if self._pkg_filter != "all" and pkg["key"] != self._pkg_filter:
                continue
            branches = []
            matched = 0
            for br in pkg["branches"]:
                leaves = [lf for lf in br["leaves"] if self._leaf_matches(lf, pkg, br["name"])]
                if leaves:
                    branches.append({
                        "name": br["name"], "desc": br.get("desc", ""),
                        "leaves": leaves, "total": len(br["leaves"]),
                        "allLeaves": br["leaves"],
                    })
                    matched += len(leaves)
            if (self._query or self._only_risk) and matched == 0:
                continue
            out.append({"pkg": pkg, "branches": branches, "matched": matched})
        return out

    # ---------------------------------------------------------------- layout（架构视图：左侧层链、右侧长子树）
    # 一级＝层节点，六个层节点在左侧对齐、从上到下排成链；点层节点在右侧长出分组列，点分组再向右长出叶列。
    # 联络线走圆角折线（父节点右缘 → 竖向主干 → 子节点左缘），就是思维导图那种长法。
    MAP_GAP_LAYER = 18.0      # 上下相邻两层之间的间距（收紧凑，六层收纳态能一屏放下）
    MAP_GAP_BRANCH = 26.0     # 层节点右缘 → 分组列
    MAP_GAP_LEAF = 24.0       # 分组节点右缘 → 叶列
    MAP_BRANCH_GAP = 10.0     # 分组节点之间的竖向间距
    NODE_LAYER_W = 168.0
    COL_HEAD_H = 66.0
    NODE_BRANCH_W = 152.0
    NODE_BRANCH_H = 34.0
    LEAF_H = 24.0
    LEAF_ROW_GAP = 5.0
    LEAF_COL_GAP = 10.0
    LEAF_MAX_W = 208.0

    def _group_key(self, layer_key: str, branch: str) -> str:
        """分组折叠状态的键：层::分组，避免同名分组在不同层互相干扰。"""
        return "%s::%s" % (layer_key, branch)

    def _viewport_height(self) -> int:
        parent = self.parentWidget()
        if parent is not None:
            try:
                h = int(parent.height())
                if h >= 120:
                    return h
            except Exception:  # noqa: BLE001
                pass
        return 0

    def _leaf_grid_columns(self, count: int) -> int:
        """展开分组时按视口高度选 2 或 3 列：优先 2 列，叶子多到一屏放不下再上 3 列。"""
        if count <= 1:
            return max(1, count)
        view_h = self._viewport_height()
        if view_h < 300:
            try:
                view_h = int(self.height())
            except Exception:  # noqa: BLE001
                view_h = 0
        if view_h < 300:
            view_h = 900
        rows_fit = max(4, int((view_h - 40) / (self.LEAF_H + self.LEAF_ROW_GAP)))
        if count <= rows_fit * 2:
            return 2
        return 3

    def _link(self, p: QPainter, x1: float, y1: float, x2: float, y2: float,
              color: QColor, alpha: int = 90, r: float = 7.0):
        """父节点右缘到子节点左缘的圆角折线：先横、再竖、再横。"""
        if x2 <= x1 + 2:
            return
        mid = x1 + max(12.0, (x2 - x1) * 0.45)
        dy = y2 - y1
        path = QPainterPath(QPointF(x1, y1))
        if abs(dy) < 2:
            path.lineTo(x2, y2)
        else:
            rr = min(r, abs(dy) / 2.0)
            sign = 1.0 if dy > 0 else -1.0
            path.lineTo(mid - rr, y1)
            path.quadTo(mid, y1, mid, y1 + sign * rr)
            path.lineTo(mid, y2 - sign * rr)
            path.quadTo(mid, y2, mid + rr, y2)
            path.lineTo(x2, y2)
        p.setPen(QPen(QColor(color.red(), color.green(), color.blue(), alpha), 1.3))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

    def _relayout_columns(self, width: int):
        pad = 20.0
        root = QRectF(pad, pad, 0.0, 0.0)
        top = pad
        view_h = self._viewport_height()
        filtered = self._filtered_packages()

        # 第一遍：每层量出自己的右侧子树（坐标先按层节点左缘/顶边为原点）。
        items = []
        max_w = 0.0
        for item in filtered:
            pkg = item["pkg"]
            expanded = pkg["key"] not in self._collapsed
            branches_layout = []
            tree_w = self.NODE_LAYER_W
            if expanded and item["branches"]:
                gy = 0.0
                gx = self.NODE_LAYER_W + self.MAP_GAP_BRANCH
                for br in item["branches"]:
                    gkey = self._group_key(pkg["key"], br["name"])
                    grp_open = gkey in self._expanded_groups
                    leaves = []
                    leaf_right = 0.0
                    cols = 0
                    rows = 0
                    if grp_open and br["leaves"]:
                        cols = self._leaf_grid_columns(len(br["leaves"]))
                        rows = (len(br["leaves"]) + cols - 1) // cols
                        lx = gx + self.NODE_BRANCH_W + self.MAP_GAP_LEAF
                        avail_w = width - lx - pad
                        if avail_w < 180:
                            avail_w = 180
                        col_w = min(
                            self.LEAF_MAX_W,
                            max(112.0, (avail_w - self.LEAF_COL_GAP * (cols - 1)) / cols))
                        for i, leaf in enumerate(br["leaves"]):
                            cidx = i // rows
                            ridx = i % rows
                            r = QRectF(
                                lx + cidx * (col_w + self.LEAF_COL_GAP),
                                gy + ridx * (self.LEAF_H + self.LEAF_ROW_GAP),
                                col_w, self.LEAF_H)
                            leaves.append((leaf, r))
                            leaf_right = max(leaf_right, r.right())
                        tree_w = max(tree_w, leaf_right)
                    block_h = max(
                        self.NODE_BRANCH_H,
                        (rows * (self.LEAF_H + self.LEAF_ROW_GAP) - self.LEAF_ROW_GAP)
                        if leaves else 0.0)
                    b_used, b_total, b_sum = self._usage_summary(br.get("allLeaves") or br["leaves"])
                    branches_layout.append({
                        "branch": br["name"], "desc": br.get("desc", ""), "groupKey": gkey,
                        "total": br["total"], "visible": len(br["leaves"]),
                        "usageUsed": b_used, "usageTotal": b_total, "usageSum": b_sum,
                        "chip": QRectF(gx, gy, self.NODE_BRANCH_W, self.NODE_BRANCH_H),
                        "leaves": leaves, "leafCols": cols, "leafRows": rows,
                        "height": block_h, "open": grp_open,
                    })
                    gy += block_h + self.MAP_BRANCH_GAP
                tree_w = max(tree_w, gx + self.NODE_BRANCH_W)
            items.append({"pkg": pkg, "expanded": expanded, "branches": branches_layout,
                          "width": tree_w})
            max_w = max(max_w, tree_w)

        n = len(items)
        needed_w = (pad * 2 + max_w) if n else 0.0
        self._content_w = int(round(needed_w)) if n else 0
        if self._content_w > width + 1:
            self.setMinimumWidth(self._content_w + 1)
        else:
            self.setMinimumWidth(0)

        # 第二遍：左侧六层固定不动（不因右侧展开而下移）；右侧子树独立纵向排布。
        layer_step = self.COL_HEAD_H + self.MAP_GAP_LAYER
        base_cols = []
        right_cursor = top
        for idx, item in enumerate(items):
            pkg = item["pkg"]
            layer_y = top + idx * layer_step
            layer_rect = QRectF(pad, layer_y, self.NODE_LAYER_W, self.COL_HEAD_H)
            branches_abs = []
            if item["branches"]:
                right_y = max(layer_y, right_cursor)
                for bl in item["branches"]:
                    chip = bl["chip"].translated(pad, right_y)
                    leaves = [(leaf, r.translated(pad, right_y)) for leaf, r in bl["leaves"]]
                    branches_abs.append(dict(bl, chip=chip, leaves=leaves))
                right_bottom = max(
                    [b["chip"].bottom() for b in branches_abs]
                    + [r.bottom() for b in branches_abs for _lf, r in b["leaves"]])
                right_cursor = right_bottom + self.MAP_BRANCH_GAP
            base_cols.append({
                "pkg": pkg, "rect": layer_rect, "header": layer_rect,
                "collapsed": not item["expanded"], "branches": branches_abs,
                "visible_total": sum(b["visible"] for b in branches_abs),
            })

        # 右侧内容基准范围（未平移前），用于限制上下滚动边界。
        base_tops = []
        base_bottoms = []
        for c in base_cols:
            for bl in c["branches"]:
                base_tops.append(bl["chip"].top())
                base_bottoms.append(bl["chip"].bottom())
                for _lf, r in bl["leaves"]:
                    base_bottoms.append(r.bottom())

        # 右侧独立平移：左侧层链固定不动；点开层/分组时只做最小幅度平移，
        # 刚好把目标块放进视口，尽量保留上方已展开的上下文，不把上面的内容顶没。
        view_h_layout = self._viewport_height() or 900
        margin = 8.0
        current_pan = float(getattr(self, "_right_pan_y", 0.0))
        if base_tops:
            base_min = min(base_tops)
            base_max = max(base_bottoms)
            pan_a = margin - base_min
            pan_b = (view_h_layout - margin) - base_max
            pan_low, pan_high = min(pan_a, pan_b), max(pan_a, pan_b)
            desired = current_pan
            req = getattr(self, "_pan_request", None)
            if req:
                kind, key = req
                block_top = None
                block_bottom = None
                if kind == "branch":
                    for c in base_cols:
                        for bl in c["branches"]:
                            if bl.get("groupKey") == key:
                                block_top = bl["chip"].top()
                                block_bottom = max(
                                    [bl["chip"].bottom()]
                                    + [r.bottom() for _lf, r in bl["leaves"]])
                                break
                        if block_top is not None:
                            break
                elif kind == "layer":
                    c = next((c for c in base_cols if c["pkg"]["key"] == key), None)
                    if c is not None and c["branches"]:
                        block_top = min(b["chip"].top() for b in c["branches"])
                        block_bottom = max(
                            [b["chip"].bottom() for b in c["branches"]]
                            + [r.bottom() for b in c["branches"] for _lf, r in b["leaves"]])
                if block_top is not None:
                    if (block_bottom - block_top) > view_h_layout - 2 * margin:
                        desired = margin - block_top
                    else:
                        d_top = block_top + desired
                        d_bottom = block_bottom + desired
                        if d_bottom > view_h_layout - margin:
                            desired -= d_bottom - (view_h_layout - margin)
                        if block_top + desired < margin:
                            desired += margin - (block_top + desired)
            dy = max(pan_low, min(pan_high, desired))
            self._pan_range = (float(pan_low), float(pan_high))
            self._pan_request = None
        else:
            dy = 0.0
            self._pan_range = (0.0, 0.0)
            self._pan_request = None
        self._right_pan_y = float(dy)

        cols = []
        for col in base_cols:
            branches_abs = []
            for bl in col["branches"]:
                chip = bl["chip"].translated(0, dy)
                leaves = [(leaf, r.translated(0, dy)) for leaf, r in bl["leaves"]]
                branches_abs.append(dict(bl, chip=chip, leaves=leaves))
            cols.append(dict(col, branches=branches_abs))

        for col in cols:
            pkg = col["pkg"]
            layer_rect = col["rect"]
            self._hits.append(("pkg", pkg["key"], layer_rect))
            for bl in col["branches"]:
                self._hits.append(("branch", {
                    "pkg": pkg, "branch": bl["branch"], "desc": bl.get("desc", ""),
                    "groupKey": bl.get("groupKey"), "open": bl.get("open", True),
                    "total": bl["total"], "usageUsed": bl.get("usageUsed", 0),
                    "usageTotal": bl.get("usageTotal", 0), "usageSum": bl.get("usageSum", 0),
                }, bl["chip"]))
                for leaf, lrect in bl["leaves"]:
                    self._hits.append(("leaf", leaf, lrect))
                    self._leaf_rects[leaf["name"]] = lrect

        # 左侧层链固定高度；右侧内容在固定视口内独立上下平移，不再把画布撑高。
        left_bottom = (top + (n - 1) * layer_step + self.COL_HEAD_H) if n else top
        fixed_h = left_bottom + 12.0
        total_h = max(200, int(round(max(fixed_h, float(view_h)))))
        self._layout = {
            "mode": "columns",
            "height": total_h,
            "root": root,
            "spine_x": pad,
            "columns": cols,
            "packages": [],
            "mcp": QRectF(),
            "mcp_tools": [],
            "rightPanY": float(dy),
            "rightPanRange": self._pan_range,
            "empty": "" if cols else "没有匹配的对象，换个关键词或筛选条件试试。",
        }
        self.setFixedHeight(total_h)
        self.update()

    def _wrap_cjk(self, text: str, font: QFont, width: float, max_lines: int = 2) -> list[str]:
        """按宽度逐字折行（中文没有空格，靠 QFontMetrics 量宽度），最多 max_lines 行。"""
        fm = QFontMetrics(font)
        lines: list[str] = []
        cur = ""
        for ch in str(text or ""):
            if cur and fm.horizontalAdvance(cur + ch) > width:
                lines.append(cur)
                cur = ch
                if len(lines) >= max_lines:
                    break
            else:
                cur += ch
        if cur and len(lines) < max_lines:
            lines.append(cur)
        if lines and len(lines) == max_lines and fm.horizontalAdvance("".join(lines)) < fm.horizontalAdvance(str(text or "")):
            last = lines[-1]
            while last and fm.horizontalAdvance(last + "…") > width:
                last = last[:-1]
            lines[-1] = (last + "…") if last else "…"
        return lines

    # ---------------------------------------------------------------- layout（纵向树：能力包视图）
    def relayout(self, force: bool = False):
        width = self.width()
        if width < 200:
            return
        if not force and width == self._layout_width:
            return
        self._layout_width = width
        self._hits = []
        self._leaf_rects = {}
        if not self._data:
            self._layout = {"height": 200, "empty": "正在读取 contract.json…"}
            self.setFixedHeight(200)
            self.update()
            return

        if self._columns:
            self._relayout_columns(width)
            return

        pad = 20
        root_w, root_h = 360, 72
        root = QRectF(pad, pad, root_w, root_h)
        spine_x = pad + 24
        card_x = spine_x + 30
        card_w = max(600, width - card_x - pad)
        y = root.bottom() + 28

        pkgs_layout = []
        filtered = self._filtered_packages()
        if self._wide:
            # 横向铺开时宽度只由内容决定，不看视口：先量一遍最宽的一行需要多宽，
            # 再把画布的 minimumWidth 提到这个值，滚动区自然出现横向拖动条。
            need = 600.0
            for item in filtered:
                for br in item["branches"]:
                    n = len(br["leaves"])
                    if not n:
                        continue
                    row_need = sum(self._leaf_width(lf, 1e6) for lf in br["leaves"]) + 7.0 * (n - 1)
                    need = max(need, 24 + 148 + 16 + row_need + 14)
            card_w = need
            content_w = card_x + card_w + pad
        else:
            card_w = max(600, width - card_x - pad)
            content_w = width
        self._content_w = content_w
        if self._wide:
            self.setMinimumWidth(int(content_w + 1))
        for item in filtered:
            pkg = item["pkg"]
            branches = item["branches"]
            collapsed = pkg["key"] in self._collapsed
            counts = pkg["counts"]
            pkg_all_leaves = [lf for br in pkg["branches"] for lf in br["leaves"]]
            pkg_usage_used, pkg_usage_total, pkg_usage_sum = self._usage_summary(pkg_all_leaves)
            header_h = 64
            body_pad_top = 12
            body_pad_bottom = 14
            branch_w = 148
            leaf_x_off = 24 + branch_w + 16
            leaf_area_w = max(240, card_w - leaf_x_off - 14) if not self._wide else 1e6
            branch_gap = 12
            chip_h = 24
            row_gap = 5
            col_gap = 7

            branch_layouts = []
            body_h = 0
            if not collapsed and branches:
                body_y = y + header_h
                by = body_y + body_pad_top
                for br in branches:
                    # flow leaves into rows
                    rows: list[list[tuple[dict, float, float]]] = []
                    row: list[tuple[dict, float, float]] = []
                    row_w = 0.0
                    for leaf in br["leaves"]:
                        lw = self._leaf_width(leaf, leaf_area_w)
                        if row and row_w + lw > leaf_area_w + 1:
                            rows.append(row)
                            row = []
                            row_w = 0.0
                        row.append((leaf, lw, 0.0))
                        row_w += lw + col_gap
                    if row:
                        rows.append(row)
                    # assign x positions
                    row_items = []
                    for ri, r in enumerate(rows):
                        x = card_x + leaf_x_off
                        ry = by + ri * (chip_h + row_gap)
                        for leaf, lw, _ in r:
                            row_items.append((leaf, QRectF(x, ry, lw, chip_h)))
                            x += lw + col_gap
                    leaf_rows_h = len(rows) * chip_h + max(0, len(rows) - 1) * row_gap
                    branch_h = max(40, leaf_rows_h)
                    chip_rect = QRectF(card_x + 24, by, branch_w, 40)
                    b_used, b_total, b_sum = self._usage_summary(br.get("allLeaves") or br["leaves"])
                    branch_layouts.append({
                        "branch": br["name"], "desc": br.get("desc", ""),
                        "total": br["total"], "visible": len(br["leaves"]),
                        "usageUsed": b_used, "usageTotal": b_total, "usageSum": b_sum,
                        "chip": chip_rect, "leaves": row_items, "height": branch_h,
                    })
                    by += branch_h + branch_gap
                if branch_layouts:
                    body_h = (by - branch_gap) - body_y + body_pad_bottom
            card_h = header_h + body_h
            card_rect = QRectF(card_x, y, card_w, card_h)
            header_rect = QRectF(card_x, y, card_w, header_h)
            pkgs_layout.append({
                "pkg": pkg, "rect": card_rect, "header": header_rect,
                "collapsed": collapsed, "branches": branch_layouts,
                "matched": item["matched"], "visible_total": sum(b["visible"] for b in branch_layouts),
                "usageUsed": pkg_usage_used, "usageTotal": pkg_usage_total, "usageSum": pkg_usage_sum,
            })
            self._hits.append(("pkg", pkg["key"], header_rect))
            for bl in branch_layouts:
                self._hits.append(("branch", {
                    "pkg": pkg, "branch": bl["branch"],
                    "desc": bl.get("desc", ""), "total": bl["total"],
                    "usageUsed": bl.get("usageUsed", 0), "usageTotal": bl.get("usageTotal", 0),
                    "usageSum": bl.get("usageSum", 0),
                }, bl["chip"]))
                for leaf, lrect in bl["leaves"]:
                    self._hits.append(("leaf", leaf, lrect))
                    self._leaf_rects[leaf["name"]] = lrect
            y = card_rect.bottom() + 14

        # MCP box at the bottom (not counted as leaves)
        mcp_tools = self._data.get("mcpTools") or []
        mcp_h = 50 if mcp_tools else 0
        mcp_rect = QRectF(card_x, y, card_w, mcp_h) if mcp_tools else QRectF()
        if mcp_tools:
            y += mcp_h + 14

        empty_text = ""
        if not pkgs_layout:
            empty_text = "没有匹配的技能，换个关键词或筛选条件试试。"
            y += 60

        total_h = max(200, int(y - 14 + pad))
        self._layout = {
            "height": total_h,
            "root": root,
            "spine_x": spine_x,
            "packages": pkgs_layout,
            "mcp": mcp_rect,
            "mcp_tools": mcp_tools,
            "empty": empty_text,
            "root_center": QPointF(spine_x, root.bottom()),
            "last_spine_y": (mcp_rect.center().y() if mcp_tools else
                             (pkgs_layout[-1]["header"].center().y() if pkgs_layout else root.bottom())),
        }
        self.setFixedHeight(total_h)
        self.update()

    def _usage_summary(self, leaves) -> tuple[int, int, int]:
        used = 0
        total = 0
        total_count = 0
        for leaf in leaves or []:
            if not leaf.get("heat", True):
                continue  # COM 名字 / 模块 / 契约段不进频次分母
            total += 1
            row = self._heat_row(leaf) or {}
            count = max(0, int(row.get("count") or 0))
            if count > 0:
                used += 1
            total_count += count
        return used, total, total_count

    def _heat_badge_text(self, count: int) -> str:
        text = "!%s" if self._heat_mode == "failure" else "x%s"
        return text % format_count(count)

    def _heat_badge_width(self, count: int) -> float:
        return float(QFontMetrics(self._f_heat).horizontalAdvance(self._heat_badge_text(count)) + 12)

    def _leaf_width(self, leaf: dict, max_w: float) -> float:
        fm = QFontMetrics(self._f_leaf)
        tw = fm.horizontalAdvance(leaf["name"])
        tag_w = 0.0
        if leaf["tag"]:
            tag_w = QFontMetrics(self._f_tag).horizontalAdvance(leaf["tag"]) + 6
        badge_w = 0.0
        if self._heatmap:
            count = self._heat_count(leaf)
            if count > 0:
                badge_w = self._heat_badge_width(count) + 4
        slim_w = 0.0
        if leaf.get("slim"):
            slim_w = QFontMetrics(self._f_slim).horizontalAdvance(slim_marks.SLIM_SYMBOL) + 12
        beta_w = 0.0
        if leaf.get("beta"):
            beta_w = QFontMetrics(self._f_beta).horizontalAdvance(slim_marks.BETA_LABEL) + 10
        return float(min(max_w, 22 + tw + tag_w + badge_w + slim_w + beta_w + 9))

    # ---------------------------------------------------------------- paint helpers
    def _rounded(self, p: QPainter, rect: QRectF, radius: float, bg: str | QColor | None,
                 border: str | QColor | None = None, width: float = 1.0, dash: bool = False):
        path = QPainterPath()
        path.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        if bg is not None:
            p.fillPath(path, QColor(bg))
        if border is not None:
            pen = QPen(QColor(border), width)
            if dash:
                pen.setStyle(Qt.DashLine)
                pen.setDashPattern([4, 3])
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)

    def _text(self, p: QPainter, rect: QRectF, text: str, font: QFont, color: str,
              align=Qt.AlignVCenter | Qt.AlignLeft):
        p.setFont(font)
        p.setPen(QColor(color))
        p.drawText(rect, align, text)

    def _elide(self, text: str, font: QFont, width: float) -> str:
        return QFontMetrics(font).elidedText(text, Qt.ElideRight, max(10, int(width)))

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.fillRect(self.rect(), QColor("#0B1220"))
        clip = QRectF(event.rect()).adjusted(-2, -2, 2, 2)
        L = self._layout
        if not L:
            p.end()
            return
        if not self._data:
            self._text(p, QRectF(0, 60, self.width(), 40), L.get("empty", ""),
                       self._f_empty, self.C["muted"], Qt.AlignHCenter | Qt.AlignVCenter)
            p.end()
            return

        if L.get("mode") == "columns":
            self._paint_columns(p, clip)
            p.end()
            return

        root = L["root"]
        spine_x = L["spine_x"]
        # Root card
        grad = QLinearGradient(root.topLeft(), root.bottomRight())
        grad.setColorAt(0.0, QColor("#1A3158"))
        grad.setColorAt(0.55, QColor("#13233F"))
        grad.setColorAt(1.0, QColor("#0F1A2F"))
        rpath = QPainterPath()
        rpath.addRoundedRect(root.adjusted(0.5, 0.5, -0.5, -0.5), 15, 15)
        p.fillPath(rpath, grad)
        p.setPen(QPen(QColor("#31507C"), 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(rpath)
        # Root accent dot
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.C["accent"]))
        p.drawEllipse(QPointF(root.left() + 20, root.top() + 24), 4.5, 4.5)
        self._text(p, QRectF(root.left() + 32, root.top() + 12, root.width() - 44, 24),
                   self._data.get("rootTitle") or "SW Forge 能力视图", self._f_root_title, "#FFFFFF")
        c = self._data["counts"]
        sub = self._data.get("rootSub") or "v%s · %d 能力包 · %d 注册工具 · %d op-only · %d MCP" % (
            self._data.get("version", "unknown"), c["packages"], c["tools"], c["opOnly"], c["mcp"])
        self._text(p, QRectF(root.left() + 20, root.top() + 39, root.width() - 34, 20),
                   sub, self._f_root_sub, "#C5D4EA")

        # Trunk spine
        if L["packages"] or L["mcp_tools"]:
            p.setPen(QPen(QColor("#2A3C5A"), 2.0))
            p.drawLine(QPointF(spine_x, root.bottom()), QPointF(spine_x, L["last_spine_y"]))
            p.setBrush(QColor("#2A3C5A"))
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(spine_x, root.bottom()), 3.0, 3.0)

        # Packages
        for pl in L["packages"]:
            pkg = pl["pkg"]
            card = pl["rect"]
            if not clip.intersects(card):
                continue
            header = pl["header"]
            accent = QColor(pkg["color"])
            # connector to package
            mid_y = header.center().y()
            p.setPen(QPen(QColor("#2A3C5A"), 1.6))
            p.drawLine(QPointF(spine_x, mid_y), QPointF(card.left(), mid_y))
            p.setPen(Qt.NoPen)
            p.setBrush(accent)
            p.drawEllipse(QPointF(spine_x, mid_y), 3.6, 3.6)

            # card body + border
            self._rounded(p, card, 13, "#111B2E", "#23324D", 1.0)
            # accent bar
            p.setPen(Qt.NoPen)
            p.setBrush(accent)
            p.drawRoundedRect(QRectF(card.left() + 12, card.top() + 12, 4, 40), 2, 2)

            # title + badge
            title_x = card.left() + 26
            title_rect = QRectF(title_x, header.top() + 8, card.width() - 280, 22)
            title = self._elide(pkg["title"], self._f_pkg, title_rect.width())
            self._text(p, title_rect, title, self._f_pkg, "#FFFFFF")
            tw = QFontMetrics(self._f_pkg).horizontalAdvance(title)
            badge = pkg.get("badge") or ""
            if badge:
                bw = QFontMetrics(self._f_badge).horizontalAdvance(badge) + 14
                badge_rect = QRectF(title_x + tw + 9, header.top() + 10, bw, 18)
                self._rounded(p, badge_rect, 9, QColor(accent.red(), accent.green(), accent.blue(), 30),
                              QColor(accent.red(), accent.green(), accent.blue(), 130), 1.0)
                self._text(p, badge_rect, badge, self._f_badge, "#DCE7F7", Qt.AlignCenter)

            desc_rect = QRectF(title_x, header.top() + 32, card.width() - 280, 20)
            self._text(p, desc_rect, self._elide(pkg["desc"], self._f_desc, desc_rect.width()),
                       self._f_desc, self.C["muted"])

            # right meta
            counts = pkg["counts"]
            rm_w = 236
            meta_rect = QRectF(card.right() - rm_w - 26, header.top() + 10, rm_w, 20)
            meta = pkg.get("meta") or "%d 工具 + %d op-only" % (counts["registered"], counts["opOnly"])
            self._text(p, meta_rect, meta, self._f_meta, "#D7E3F5", Qt.AlignVCenter | Qt.AlignRight)
            meta2_rect = QRectF(card.right() - rm_w - 26, header.top() + 32, rm_w, 18)
            if self._heatmap and pl.get("usageTotal", 0) > 0:
                if self._heat_mode == "failure":
                    meta2 = "失败 %d/%d · 合计 %s" % (
                        pl.get("usageUsed", 0), pl.get("usageTotal", 0), format_count(pl.get("usageSum", 0)))
                else:
                    meta2 = "已用 %d/%d · 累计 %s" % (
                        pl.get("usageUsed", 0), pl.get("usageTotal", 0), format_count(pl.get("usageSum", 0)))
            elif self._heatmap:
                # 这一层没有吃频次的对象（例如 L0 全是 COM 名字），别显示「已用 0/0」误导成“从没被用过”。
                meta2 = "无频次对象 · %d 个" % pl["visible_total"]
            elif pkg.get("meta2") and not (self._query or self._only_risk):
                meta2 = pkg["meta2"]
            elif self._query or self._only_risk:
                meta2 = "匹配 %d / 总 %d · stable %d" % (pl["visible_total"], counts["total"], counts["stable"])
            else:
                parts = ["stable %d" % counts["stable"]]
                if counts["beta"]:
                    parts.append("beta %d" % counts["beta"])
                if counts["experimental"]:
                    parts.append("exp %d" % counts["experimental"])
                meta2 = " · ".join(parts)
            if pl["collapsed"]:
                meta2 += " · 已折叠"
            self._text(p, meta2_rect, self._elide(meta2, self._f_meta_small, meta2_rect.width()),
                       self._f_meta_small, self.C["muted"], Qt.AlignVCenter | Qt.AlignRight)
            chevron = ">" if pl["collapsed"] else "v"
            self._text(p, QRectF(card.right() - 22, header.top() + 20, 16, 20), chevron,
                       self._f_meta, self.C["muted"], Qt.AlignCenter)

            if not pl["collapsed"] and pl["branches"]:
                # separator
                p.setPen(QPen(QColor("#1D2B45"), 1.0))
                p.drawLine(QPointF(card.left() + 1, header.bottom()), QPointF(card.right() - 1, header.bottom()))
                # branch stem
                stem_x = card.left() + 12
                first_cy = pl["branches"][0]["chip"].center().y()
                last_cy = pl["branches"][-1]["chip"].center().y()
                p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 110), 1.4))
                p.drawLine(QPointF(stem_x, first_cy), QPointF(stem_x, last_cy))
                for bl in pl["branches"]:
                    chip = bl["chip"]
                    branch_rect = QRectF(card.left(), chip.top() - 2, card.width(),
                                         max(float(bl.get("height") or 40), 40) + 4)
                    if not clip.intersects(branch_rect):
                        continue
                    cy = chip.center().y()
                    p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 110), 1.3))
                    p.drawLine(QPointF(stem_x, cy), QPointF(chip.left(), cy))
                    self._rounded(p, chip, 8, "#16243A", "#2A3C5A", 1.0)
                    title_w = chip.width() - 16
                    self._text(p, QRectF(chip.left() + 8, chip.top() + 4, title_w, 17),
                               self._elide(bl["branch"], self._f_branch, title_w),
                               self._f_branch, "#DDE8F6")
                    if self._heatmap and bl.get("usageTotal", 0) > 0:
                        if self._heat_mode == "failure":
                            cnt_text = "失败 %d/%d · 合计 %s" % (
                                bl.get("usageUsed", 0), bl.get("usageTotal", 0),
                                format_count(bl.get("usageSum", 0)))
                        else:
                            cnt_text = "已用 %d/%d · 累计 %s" % (
                                bl.get("usageUsed", 0), bl.get("usageTotal", 0),
                                format_count(bl.get("usageSum", 0)))
                    elif self._heatmap:
                        # 分组里没有吃频次的对象（COM 名字 / 模块 / 契约段），退回节点数，别报「已用 0/0」。
                        cnt_text = "%d %s · 无频次" % (bl["total"], self._data.get("leafUnit") or "个节点")
                    elif self._query or self._only_risk:
                        cnt_text = "匹配 %d / 总 %d" % (bl["visible"], bl["total"])
                    else:
                        cnt_text = "%d %s" % (bl["total"], self._data.get("leafUnit") or "个技能")
                    self._text(p, QRectF(chip.left() + 8, chip.top() + 20, title_w, 15),
                               self._elide(cnt_text, self._f_branch_cnt, title_w),
                               self._f_branch_cnt, self.C["muted"])
                    for leaf, lrect in bl["leaves"]:
                        if clip.intersects(lrect):
                            self._paint_leaf(p, leaf, lrect)

        # MCP box
        mcp = L.get("mcp")
        if mcp and not mcp.isEmpty() and clip.intersects(mcp):
            mid_y = mcp.center().y()
            p.setPen(QPen(QColor("#2A3C5A"), 1.6))
            p.drawLine(QPointF(spine_x, mid_y), QPointF(mcp.left(), mid_y))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#A78BFA"))
            p.drawEllipse(QPointF(spine_x, mid_y), 3.6, 3.6)
            self._rounded(p, mcp, 12, "#17172E", "#6E58B8", 1.2, dash=True)
            x = mcp.left() + 16
            self._text(p, QRectF(x, mcp.top() + 15, 150, 20),
                       "MCP 发现入口 · %d" % len(L["mcp_tools"]), self._f_meta, "#C9B8FF")
            x += 148
            p.setFont(self._f_mcp)
            fm = QFontMetrics(self._f_mcp)
            for name in L["mcp_tools"]:
                tw = fm.horizontalAdvance(name) + 18
                if x + tw > mcp.right() - 12:
                    break
                cr = QRectF(x, mcp.center().y() - 11, tw, 22)
                self._rounded(p, cr, 6, "#241E45", "#7B63CB", 1.0)
                self._text(p, cr, name, self._f_mcp, "#D9CEFF", Qt.AlignCenter)
                x += tw + 8
            hint = "默认 tools/list 暴露，不计入能力项"
            self._text(p, QRectF(mcp.right() - 230, mcp.top() + 15, 218, 20), hint,
                       self._f_meta_small, self.C["muted"], Qt.AlignVCenter | Qt.AlignRight)

        if L.get("empty"):
            self._text(p, QRectF(0, root.bottom() + 26, self.width(), 36), L["empty"],
                       self._f_empty, self.C["muted"], Qt.AlignHCenter | Qt.AlignVCenter)
        p.end()

    def _col_heat_text(self, pkg: dict, hot: bool) -> str:
        leaves = [lf for br in pkg["branches"] for lf in br["leaves"]]
        used, total, total_sum = self._usage_summary(leaves)
        if not hot:
            return ""
        if not total:
            return "无频次对象 · %d 个" % len(leaves)
        if self._heat_mode == "failure":
            return "失败 %d/%d · 合计 %s" % (used, total, format_count(total_sum))
        return "已用 %d/%d · 累计 %s" % (used, total, format_count(total_sum))

    def _paint_node(self, p: QPainter, rect: QRectF, accent: QColor, hovered: bool,
                    badge: str, title: str, meta: str, chevron: str, compact: bool):
        """一个导图节点：层节点（大）与分组节点（小）共用同一套画法。"""
        self._rounded(p, rect, 10 if not compact else 8,
                      "#14243C" if hovered else "#111B2E",
                      QColor(accent.red(), accent.green(), accent.blue(), 170 if hovered else 95),
                      1.2)
        p.setPen(Qt.NoPen)
        p.setBrush(accent)
        p.drawRoundedRect(QRectF(rect.left() + 10, rect.top() + 9, 4, rect.height() - 18), 2, 2)
        x0 = rect.left() + 22
        text_w = rect.width() - 34
        if badge:
            bw = QFontMetrics(self._f_badge).horizontalAdvance(badge) + 14
            badge_rect = QRectF(x0, rect.top() + 8, bw, 17)
            self._rounded(p, badge_rect, 8, QColor(accent.red(), accent.green(), accent.blue(), 40),
                          QColor(accent.red(), accent.green(), accent.blue(), 150), 1.0)
            self._text(p, badge_rect, badge, self._f_badge, "#E4EDFA", Qt.AlignCenter)
            ty = rect.top() + 28
        else:
            ty = rect.top() + 4
        self._text(p, QRectF(x0, ty, text_w, 18),
                   self._elide(title, self._f_pkg if not compact else self._f_branch, text_w),
                   self._f_pkg if not compact else self._f_branch, "#FFFFFF")
        if meta:
            self._text(p, QRectF(x0, ty + 18, text_w, 14),
                       self._elide(meta, self._f_meta_small, text_w), self._f_meta_small,
                       "#9FB2CC")
        if chevron:
            self._text(p, QRectF(rect.right() - 20, rect.top() + 8, 14, 16), chevron,
                       self._f_meta, "#8FA3BF", Qt.AlignCenter)

    def _paint_layer_chain(self, p: QPainter, cols: list[dict]):
        """把左侧层节点从上到下串成链：父节点下缘垂直出线，箭头进入下一层上缘。"""
        if len(cols) < 2:
            return
        color = QColor(self.C.get("muted", "#8EA3C2"))
        color.setAlpha(135)
        for upper, lower in zip(cols, cols[1:]):
            ra, rb = upper["rect"], lower["rect"]
            x = ra.center().x()
            y1 = ra.bottom()
            y2 = rb.top()
            p.setPen(QPen(color, 1.4))
            p.drawLine(QPointF(x, y1), QPointF(x, y2 - 7.0))
            arrow = QPolygonF([
                QPointF(x, y2 - 1.0),
                QPointF(x - 4.0, y2 - 8.0),
                QPointF(x + 4.0, y2 - 8.0),
            ])
            p.setBrush(color)
            p.setPen(Qt.NoPen)
            p.drawPolygon(arrow)

    def _paint_columns(self, p: QPainter, clip: QRectF):
        """导图式绘制：层节点左对齐上下排，点开的层在右侧长出分组列，点开的分组再向右长出叶列。"""
        L = self._layout
        cols = L.get("columns") or []
        if L.get("empty"):
            self._text(p, QRectF(0, L["root"].bottom() + 26, self.width(), 36), L["empty"],
                       self._f_empty, self.C["muted"], Qt.AlignHCenter | Qt.AlignVCenter)
            return
        leaf_unit = self._data.get("leafUnit") or "个节点"
        hot = self._heatmap
        cursor = QPointF(self.mapFromGlobal(QCursor.pos()))
        self._paint_layer_chain(p, cols)
        for col in cols:
            pkg = col["pkg"]
            node = col["rect"]
            accent = QColor(pkg["color"])
            # 层节点 → 分组列
            if col["branches"]:
                y0 = node.center().y()
                for bl in col["branches"]:
                    self._link(p, node.right(), y0, bl["chip"].left(), bl["chip"].center().y(),
                               accent, alpha=110)
            hovered = node.contains(cursor)
            meta = self._col_heat_text(pkg, hot) if hot else ""
            if not meta:
                meta = pkg.get("meta") if not col["collapsed"] else "%d %s" % (
                    pkg["counts"]["total"], leaf_unit)
            self._paint_node(p, node, accent, hovered, pkg.get("badge") or "",
                             pkg["title"], meta, "v" if not col["collapsed"] else ">",
                             compact=False)
            for bl in col["branches"]:
                chip = bl["chip"]
                # 可见性判定必须覆盖整块子树（分组 + 右侧叶列）：只按分组宽度判定时，
                # 悬停/选中叶触发的局部重绘会被整块跳过，叶节点背景被擦掉后“隐身”。
                block_rect = QRectF(chip.left(), chip.top(), chip.width(), bl["height"] + 4)
                for _leaf, lr in bl["leaves"]:
                    block_rect = block_rect.united(lr)
                if not clip.intersects(block_rect):
                    continue
                # 分组节点 → 叶列：第一列由分组节点扇出，第二/三列由同一行左侧叶水平接出来
                if bl["leaves"]:
                    rows = int(bl.get("leafRows") or len(bl["leaves"]))
                    y1 = chip.center().y()
                    for idx, (_leaf, lr) in enumerate(bl["leaves"]):
                        if rows and idx >= rows:
                            prev = bl["leaves"][idx - rows][1]
                            self._link(p, prev.right(), prev.center().y(),
                                       lr.left(), lr.center().y(), accent, alpha=70)
                        else:
                            self._link(p, chip.right(), y1, lr.left(), lr.center().y(),
                                       accent, alpha=75)
                if hot and bl.get("usageTotal", 0) > 0:
                    if self._heat_mode == "failure":
                        cnt_text = "失败 %d/%d · 合计 %s" % (
                            bl.get("usageUsed", 0), bl.get("usageTotal", 0),
                            format_count(bl.get("usageSum", 0)))
                    else:
                        cnt_text = "已用 %d/%d · 累计 %s" % (
                            bl.get("usageUsed", 0), bl.get("usageTotal", 0),
                            format_count(bl.get("usageSum", 0)))
                elif hot:
                    cnt_text = "%d %s · 无频次" % (bl["total"], leaf_unit)
                elif self._query or self._only_risk:
                    cnt_text = "匹配 %d / 总 %d" % (bl["visible"], bl["total"])
                else:
                    cnt_text = "%d %s" % (bl["total"], leaf_unit)
                self._paint_node(p, chip, accent, chip.contains(cursor), "",
                                 bl["branch"], cnt_text, "v" if bl.get("open", True) else ">",
                                 compact=True)
                for leaf, lrect in bl["leaves"]:
                    if clip.intersects(lrect):
                        self._paint_leaf(p, leaf, lrect)

    def _paint_leaf(self, p: QPainter, leaf: dict, rect: QRectF):
        st = LEAF_STYLES.get(leaf["status"], LEAF_STYLES["stable"])
        is_hover = self._hover_leaf is not None and self._hover_leaf["name"] == leaf["name"]
        is_selected = self._selected_leaf is not None and self._selected_leaf["name"] == leaf["name"]
        heat_row = self._heat_row(leaf) or {}
        count = max(0, int(heat_row.get("count") or 0))
        failure_mode = self._heat_mode == "failure"
        level = (failure_heat_level(count, self._heat_range) if failure_mode
                 else heat_level(count, self._heat_range))
        hs = (FAIL_HEAT_STYLES if failure_mode else HEAT_STYLES)[level]
        heat_on = self._heatmap and bool(leaf.get("heat", True))
        if heat_on:
            bg = QColor(hs["bg"])
            border = QColor(hs["border"])
            name_color = "#F2F7FF" if count > 0 else "#7F91AD"
        else:
            bg = QColor(st["bg"])
            border = QColor(st["border"])
            name_color = st["text"]
        if is_hover or is_selected:
            bg = bg.lighter(125)
            border = QColor("#FFFFFF") if is_hover else QColor(self.C["accent"])
        pen_w = 1.5 if (is_selected or is_hover) else 1.0
        self._rounded(p, rect, 6, bg, border, pen_w, dash=bool(st.get("dash")))

        # 热力模式：叶底一条细热度条，长度随档位递增，不改变技能叶宽度。
        if heat_on and count > 0:
            frac = {1: 0.25, 2: 0.5, 3: 0.75, 4: 1.0}.get(level, 0.25)
            bar_w = max(4.0, (rect.width() - 14) * frac)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(hs["bar"]))
            p.drawRoundedRect(QRectF(rect.left() + 7, rect.bottom() - 4.5, bar_w, 2.0), 1.0, 1.0)

        cy = rect.center().y()
        p.setPen(Qt.NoPen)
        dot_color = QColor(st["dot"])
        if heat_on and count <= 0:
            dot_color.setAlpha(160)
        p.setBrush(dot_color)
        p.drawEllipse(QPointF(rect.left() + 10, cy), 3.0, 3.0)

        name_left = rect.left() + 18
        right = rect.right() - 8.0
        if heat_on and count > 0:
            badge_w = self._heat_badge_width(count)
            badge_rect = QRectF(right - badge_w, rect.top() + 4, badge_w, rect.height() - 8)
            self._rounded(p, badge_rect, 7, hs["badgeBg"], hs["border"], 0.8)
            self._text(p, badge_rect, self._heat_badge_text(count), self._f_heat, hs["badge"], Qt.AlignCenter)
            right = badge_rect.left() - 4
        if leaf["tag"]:
            fm_t = QFontMetrics(self._f_tag)
            tag_w = fm_t.horizontalAdvance(leaf["tag"]) + 6
            tag_rect = QRectF(right - tag_w, rect.top() + 2, tag_w, rect.height() - 4)
            tag_color = st["dot"] if not (heat_on and count <= 0) else "#8EA3C2"
            self._text(p, tag_rect, leaf["tag"], self._f_tag, tag_color, Qt.AlignVCenter | Qt.AlignRight)
            right = tag_rect.left() - 2
        if leaf.get("slim"):
            slim_w = QFontMetrics(self._f_slim).horizontalAdvance(slim_marks.SLIM_SYMBOL) + 12
            slim_rect = QRectF(right - slim_w, rect.top() + 4, slim_w, rect.height() - 8)
            self._rounded(p, slim_rect, 4, "#3A2E10", QColor("#FFD166"), 1.0)
            self._text(p, slim_rect, slim_marks.SLIM_SYMBOL, self._f_slim, "#FFD166", Qt.AlignCenter)
            right = slim_rect.left() - 3
        if leaf.get("beta"):
            beta_w = QFontMetrics(self._f_beta).horizontalAdvance(slim_marks.BETA_LABEL) + 10
            beta_rect = QRectF(right - beta_w, rect.top() + 4, beta_w, rect.height() - 8)
            self._rounded(p, beta_rect, 4, "#3A2410", QColor("#FF9E3D"), 1.0)
            self._text(p, beta_rect, slim_marks.BETA_LABEL, self._f_beta, "#FFB86B", Qt.AlignCenter)
            right = beta_rect.left() - 3
        name_rect = QRectF(name_left, rect.top() + 2, max(20.0, right - name_left), rect.height() - 4)
        name = self._elide(leaf["name"], self._f_leaf, name_rect.width())
        self._text(p, name_rect, name, self._f_leaf, "#FFFFFF" if is_hover else name_color)

    # ---------------------------------------------------------------- mouse / tooltip
    def _update_leaf_rects(self, *leaves):
        updated = False
        for leaf in leaves:
            if not isinstance(leaf, dict):
                continue
            rect = self._leaf_rects.get(str(leaf.get("name") or ""))
            if rect is None:
                continue
            self.update(rect.toAlignedRect().adjusted(-3, -3, 3, 3))
            updated = True
        if not updated:
            self.update()

    def _hit_at(self, pos: QPointF):
        for kind, obj, rect in reversed(self._hits):
            if rect.adjusted(-2, -2, 2, 2).contains(pos):
                return kind, obj, rect
        return None

    def mouseMoveEvent(self, event):  # noqa: N802
        pos = event.position()
        hit = self._hit_at(pos)
        leaf = hit[1] if hit and hit[0] == "leaf" else None
        if hit:
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        if leaf is not self._hover_leaf:
            old_leaf = self._hover_leaf
            self._hover_leaf = leaf
            self.detailChanged.emit(leaf if leaf is not None else self._selected_leaf)
            self._update_leaf_rects(old_leaf, leaf)
        if leaf is not None:
            pkg_badge = leaf.get("package", "")
            pkg_title = ""
            for p in (self._data or {}).get("packages") or []:
                if p.get("key") == leaf.get("package"):
                    pkg_badge = p.get("badge") or pkg_badge
                    pkg_title = p.get("title") or ""
                    break
            tip_lines = [
                leaf["name"],
                "op: %s" % leaf["op"],
                "形态: %s" % ("注册工具" if leaf["registered"] else "op-only"),
                "等级: %s" % leaf["level"],
            ]
            if leaf.get("slim"):
                tip_lines.append("优化: %s %s" % (
                    slim_marks.SLIM_SYMBOL, slim_marks.SLIM_LABEL))
            if leaf.get("beta"):
                tip_lines.append("Beta: 累计成功使用不足 %d 次（当前 %d 次）" % (
                    slim_marks.BETA_USAGE_THRESHOLD, int(leaf.get("betaCount") or 0)))
            tip_lines += [
                "分类: %s / %s" % (pkg_badge, leaf.get("branch", "")),
                ("说明: " + leaf["doc"]) if leaf["doc"] else "说明: —",
            ]
            if self._heatmap:
                row = self.leaf_usage(leaf) or {}
                count = max(0, int(row.get("count") or 0))
                last = str(row.get("last") or "").strip()
                tip_lines.append("成功调用: %d 次%s" % (count, "" if count > 0 else "（尚无成功记录）"))
                if last:
                    tip_lines.append("最近成功: " + last)
                fail = self.leaf_failure(leaf) or {}
                fail_count = max(0, int(fail.get("count") or 0))
                if fail_count:
                    tip_lines.append("失败/拦截: %d 次" % fail_count)
                    if fail.get("code"):
                        tip_lines.append("最近错误码: " + str(fail.get("code")))
                    if fail.get("last"):
                        tip_lines.append("最近失败: " + str(fail.get("last")))
                    if fail.get("msg"):
                        tip_lines.append("说明: " + str(fail.get("msg")))
                else:
                    tip_lines.append("失败/拦截: 0 次")
            tip = "\n".join(tip_lines)
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        elif hit and hit[0] == "branch":
            br = hit[1]
            pkg = br.get("pkg") or {}
            tip_lines = [
                "%s / %s" % (pkg.get("badge", ""), br.get("branch", "")),
            ]
            if br.get("desc"):
                tip_lines.append(br["desc"])
            tip_lines.append("包含 %s 个技能" % br.get("total", 0))
            if self._heatmap:
                if self._heat_mode == "failure":
                    tip_lines.append("失败工具 %s/%s · 合计 %s 次" % (
                        br.get("usageUsed", 0), br.get("usageTotal", 0),
                        format_count(br.get("usageSum", 0))))
                else:
                    tip_lines.append("已用 %s/%s · 累计 %s 次" % (
                        br.get("usageUsed", 0), br.get("usageTotal", 0),
                        format_count(br.get("usageSum", 0))))
            QToolTip.showText(event.globalPosition().toPoint(), "\n".join(tip_lines), self)
        elif hit and hit[0] == "pkg":
            pkg_key = hit[1]
            pkg = next((p for p in (self._data or {}).get("packages") or []
                        if p.get("key") == pkg_key), None)
            collapsed = pkg_key in self._collapsed
            tip_lines = ["%s · %s" % (pkg.get("badge", ""), pkg.get("title", "")) if pkg else pkg_key]
            if pkg and pkg.get("desc"):
                tip_lines.append(pkg["desc"])
            if pkg and pkg.get("tech"):
                tip_lines.append("包：%s" % pkg["tech"])
            tip_lines.append("点击%s" % ("展开" if collapsed else "折叠"))
            QToolTip.showText(event.globalPosition().toPoint(), "\n".join(tip_lines), self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        if self._hover_leaf is not None:
            old_leaf = self._hover_leaf
            self._hover_leaf = None
            self.detailChanged.emit(self._selected_leaf)
            self._update_leaf_rects(old_leaf)
        QToolTip.hideText()
        super().leaveEvent(event)

    def wheelEvent(self, event):  # noqa: N802
        """架构视图：滚轮只上下平移右侧子树，左侧层链保持不动。"""
        if self._columns and any(c["branches"] for c in self._layout.get("columns") or []):
            delta = event.angleDelta().y()
            if delta:
                self._pan_request = None
                self._right_pan_y += (float(delta) / 120.0) * 60.0
                self.relayout(force=True)
                event.accept()
                return
        super().wheelEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            hit = self._hit_at(event.position())
            if hit:
                kind, obj, _ = hit
                if kind == "pkg":
                    expanding = obj in self._collapsed
                    if expanding:
                        self._collapsed.discard(obj)
                        self._pan_request = ("layer", obj)
                    else:
                        self._collapsed.add(obj)
                        self._pan_request = None
                    self._hover_leaf = None
                    self.relayout(force=True)
                    self.detailChanged.emit(self._selected_leaf)
                    return
                if kind == "branch":
                    # 架构视图里点分组节点＝展开/收纳该组的叶列；能力包视图的分支节点没有这个键，点了不响应。
                    gkey = obj.get("groupKey") if isinstance(obj, dict) else None
                    if gkey:
                        expanding = gkey not in self._expanded_groups
                        if expanding:
                            self._expanded_groups.add(gkey)
                            self._pan_request = ("branch", gkey)
                        else:
                            self._expanded_groups.discard(gkey)
                            self._pan_request = None
                        self._hover_leaf = None
                        self.relayout(force=True)
                        self.detailChanged.emit(self._selected_leaf)
                        return
                if kind == "leaf":
                    old_leaf = self._selected_leaf
                    self._selected_leaf = obj
                    self.detailChanged.emit(obj)
                    self._update_leaf_rects(old_leaf, obj)
                    return
        super().mousePressEvent(event)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if abs(self.width() - self._layout_width) > 2:
            self.relayout(force=True)