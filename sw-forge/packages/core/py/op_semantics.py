# -*- coding: utf-8 -*-
"""op 语义单表（契约第三段）——每个 op 的入参/回包/前置/副作用/回滚/幂等，唯一来源。

口径
----
- **这是"给调用方看的合同"，不是实现说明**：只写调用方能依赖、而且被 `scripts/contract.py`
  校验得到的东西，不写内部步骤。
- **切片推进，不追补全量**：``OPS`` 只放已经核对过源码的条目；没覆盖的 op 记在
  ``scripts/data/op_semantics_baseline.json`` 的 ``knownOps`` 里待补，缺口只会缩不会扩
  （新增 op 必须带条目，见下面第 3 条）。
- **字段名必须能在实现里找到**：每条 ``params``/``returns`` 里的名字，必须在该 op 的
  ``ops_*.py`` 或同包目录里以字符串字面量出现过（跳过 docstring），否则契约门报
  "实现里找不到该字段"——这是唯一能自动和代码对齐的一维，防止文档写不存在的参数。
- **长度单位**：凡长度参数一律写明 ``mm``（字段名带 ``_mm``/``Mm`` 的按实现原样登记，
  三别名同时存在时逐个列，别合成一个）。
"""

SCHEMA_VERSION = "sw-forge.op-semantics/1"

ENTRY_FIELDS = (
    "summary",       # 一句话：这个 op 干什么（给模型/调用方看，不是实现说明）
    "params",        # 入参清单：[{name, type, unit, required, notes}]
    "returns",       # 调用方可依赖的回包字段名（没登记过就留空，不猜）
    "preconditions", # 调之前必须成立的事实（违反会报什么错写在文案里）
    "sideEffects",   # 会改模型/写盘/改显示状态的副作用
    "rollback",      # op（自己撤）/ manual（要人工收拾）/ none（无可撤）
    "idempotent",    # yes（同参数重复=等价）/ no / conditional（看参数，见 summary/notes）
)

PARAM_FIELDS = ("name", "type", "unit", "required", "notes")

ROLLBACK_VALUES = ("op", "manual", "none")
IDEMPOTENT_VALUES = ("yes", "no", "conditional")

# 每个域先打样一条主路径 op（2026-12-30 首版）。顺序与 capability_domains.DOMAIN_ORDER 无关，
# 门禁按 op 反查域，不靠这张表的排列。
OPS = {
    # ---------------------------------------------------------------- 工程图技术要求
    "drawing_tech_requirements": {
        "summary": "工程图技术要求块：T29 模板渲染（general/machining）、InsertNote 写入并逐行回读闭环，支持 check/list/delete。",
        "params": [
            {"name": "action", "type": "string", "unit": "-", "required": False,
             "notes": "write（默认）/ render / check / list / delete"},
            {"name": "template", "type": "string", "unit": "-", "required": False,
             "notes": "技术要求模板：general / machining"},
            {"name": "spec", "type": "object", "unit": "-", "required": False,
             "notes": "技术要求对象（也可把 generalTolerance/roughness/edges/chamfer/fillet 等放顶层）"},
            {"name": "generalTolerance", "type": "string", "unit": "-", "required": False,
             "notes": "未注公差说明（machining 默认必填）"},
            {"name": "roughness", "type": "string", "unit": "-", "required": False,
             "notes": "未注表面粗糙度（machining 默认必填）"},
            {"name": "positionMm", "type": "array[2]", "unit": "mm", "required": False,
             "notes": "write 文本块落点 [x,y]（图纸 mm，write 必填）"},
            {"name": "charHeightMm", "type": "number", "unit": "mm", "required": False,
             "notes": "write 注释字高，默认 3.0"},
            {"name": "view", "type": "string", "unit": "-", "required": False,
             "notes": "write 激活的模型视图名，省略取第一个模型视图"},
            {"name": "noteName", "type": "string", "unit": "-", "required": False,
             "notes": "指定注释名（write 查旧 / delete 精确删）"},
            {"name": "replaceExisting", "type": "boolean", "unit": "-", "required": False,
             "notes": "write 时已有同块先删旧再写，默认 false"},
            {"name": "allowIncomplete", "type": "boolean", "unit": "-", "required": False,
             "notes": "模板 required 校验失败仍写入，默认 false"},
            {"name": "allowEmpty", "type": "boolean", "unit": "-", "required": False,
             "notes": "模板为空仍写入，默认 false"},
            {"name": "notes", "type": "string|array", "unit": "-", "required": False,
             "notes": "check 时直接给文本；省略则从工程图回读"},
            {"name": "expected", "type": "string|array", "unit": "-", "required": False,
             "notes": "check 时显式期望文本；省略用 spec 渲染结果"},
            {"name": "required", "type": "array", "unit": "-", "required": False,
             "notes": "check 时必填字段数组，默认 generalTolerance/roughness"},
        ],
        "returns": ["ok", "action", "name", "view", "expectedLines", "readback", "matched",
                    "template", "templateStatus", "issues", "replaced", "removed", "technicalCount"],
        "preconditions": ["write/check/list/delete 需打开工程图文档（write/delete 需模型视图或指定 noteName）",
                          "write 需 positionMm（图纸 mm），已有含“技术要求”的注释默认报 TECH_NOTE_EXISTS"],
        "sideEffects": ["write 用 InsertNote 新增注释并设字高/位置后 EditRebuild3",
                        "replaceExisting=true 会先删旧技术要求注释；回读不一致时自动删除新建注释"],
        "rollback": "op",
        "idempotent": "conditional",
    },
    # ---------------------------------------------------------------- 文档与生命周期
    "doc_tree": {
        "summary": "只读当前文档的真实特征树（走特征链，不做几何/拓扑诊断），给 ForgeDock 左侧树用。",
        "params": [],
        "returns": ["ok", "title", "docType", "active", "path", "count", "nodes", "truncated", "readAt"],
        "preconditions": ["有活动文档", "特征树能读到（读不到树不等于空树，会明确报读取失败）"],
        "sideEffects": ["无写操作，纯只读"],
        "rollback": "none",
        "idempotent": "yes",
    },
    # ---------------------------------------------------------------- 草图与基准
    "sketch_face": {
        "summary": "在任意实体面上开草图：用面心 + 法向定位，点坐标可给草图局部 [u,v] 或模型 [x,y,z] mm。",
        "params": [
            {"name": "face_point_mm", "type": "array[3]", "unit": "mm", "required": False,
             "notes": "模型坐标的面上一点，与 face_normal 一起定位目标面"},
            {"name": "face_normal", "type": "array[3]", "unit": "无量纲", "required": False,
             "notes": "面法向单位向量（兼容别名 face_normal_mm）"},
            {"name": "coords", "type": "string", "unit": "-", "required": False,
             "notes": "auto（默认，2 元按草图局部、3 元按模型）/ local / model"},
            {"name": "entities", "type": "array", "unit": "-", "required": False,
             "notes": "草图形体（点/线/圆/弧等），坐标口径由 coords 决定"},
            {"name": "constraints", "type": "array", "unit": "-", "required": False,
             "notes": "几何约束"},
            {"name": "dimensions", "type": "array", "unit": "mm", "required": False,
             "notes": "草图尺寸"},
        ],
        "returns": [],
        "preconditions": ["目标文档含实体面", "点/法向能匹配到一个平面面（只匹配到曲面会报 NO_FACE）"],
        "sideEffects": ["新增一个草图特征", "切换到草图编辑态"],
        "rollback": "op",
        "idempotent": "no",
    },
    # ---------------------------------------------------------------- 特征建模
    "build": {
        "summary": "按步骤清单顺序建模（sketch/plane/extrude/cut/revolve/loft/sweep/孔/阵列…），可整批原子提交。",
        "params": [
            {"name": "steps", "type": "array", "unit": "-", "required": True,
             "notes": "步骤清单，每步 op + 自己的参数；首步通常是 sketch"},
            {"name": "atomic", "type": "boolean", "unit": "-", "required": False,
             "notes": "true 时整批失败即回滚已建特征"},
        ],
        "returns": [],
        "preconditions": ["目标文档是零件", "显式引用的草图名在树里存在（写前预检；读不到树时跳过预检交给各 op 报错）"],
        "sideEffects": ["按步骤新增特征", "按 atomic 决定失败时是否回滚已建设特征"],
        "rollback": "op",
        "idempotent": "no",
    },
    # ---------------------------------------------------------------- 曲面建模
    "surf_extrude": {
        "summary": "曲面拉伸（FeatureExtruRefSurface3）；both 是绕草图平面两侧对称，不是单向全跨。",
        "params": [
            {"name": "depth", "type": "number", "unit": "mm", "required": True,
             "notes": "总深度；别名 depth_mm / depthMm"},
            {"name": "direction", "type": "string", "unit": "-", "required": False,
             "notes": "one（单向）/ symmetric（两侧各一半）"},
            {"name": "reverse", "type": "boolean", "unit": "-", "required": False,
             "notes": "反向拉伸"},
            {"name": "both", "type": "boolean", "unit": "-", "required": False,
             "notes": "两侧对称开关（与 direction 同义时的另一种写法）"},
            {"name": "cap", "type": "boolean", "unit": "-", "required": False,
             "notes": "两端封盖，闭合草图直接成实体"},
        ],
        "returns": [],
        "preconditions": ["有可用的草图轮廓", "草图不处于编辑态"],
        "sideEffects": ["新增曲面特征（cap=true 时同时得到实体）"],
        "rollback": "op",
        "idempotent": "no",
    },
    # ---------------------------------------------------------------- 钣金
    "sheet_metal": {
        "summary": "钣金总入口：info / base_flange / hem / flatten / fold 等动作。",
        "params": [
            {"name": "action", "type": "string", "unit": "-", "required": True,
             "notes": "info（默认读参数）/ base_flange / hem / flatten / fold"},
        ],
        "returns": [],
        "preconditions": ["base_flange 需要可用的草图；flatten/fold 需要已有钣金特征"],
        "sideEffects": ["新增钣金特征或切换展开状态", "flatten 传 exportDxf 时写盘 DXF"],
        "rollback": "manual",
        "idempotent": "no",
    },
    # ---------------------------------------------------------------- 装配与运动
    "assembly": {
        "summary": "装配体组件账与位姿：list/insert/fix/float/mate/gear_check/drive_angle/move/rotate/explode/replace/remove。",
        "params": [
            {"name": "action", "type": "string", "unit": "-", "required": True,
             "notes": "动作名，见 summary"},
            {"name": "components", "type": "array", "unit": "-", "required": False,
             "notes": "目标组件清单（insert/replace/remove 等按动作解释）"},
            {"name": "config", "type": "string", "unit": "-", "required": False,
             "notes": "组件引用配置"},
            {"name": "top", "type": "boolean", "unit": "-", "required": False,
             "notes": "顶层装配限定"},
            {"name": "anchor", "type": "string", "unit": "-", "required": False,
             "notes": "配合/定位锚点组件"},
            {"name": "x", "type": "number", "unit": "mm", "required": False, "notes": "位移 X"},
            {"name": "y", "type": "number", "unit": "mm", "required": False, "notes": "位移 Y"},
            {"name": "z", "type": "number", "unit": "mm", "required": False, "notes": "位移 Z"},
        ],
        "returns": ["action", "component", "count", "changed", "skipped", "anchor"],
        "preconditions": ["目标文档是装配体（.SLDASM）"],
        "sideEffects": ["增删组件、改位姿或配合", "可能改动组件引用配置"],
        "rollback": "manual",
        "idempotent": "no",
    },
    # ---------------------------------------------------------------- 工程图
    "drawing_dimension": {
        "summary": "在工程图视图上建一条真驱动尺寸（不是只读注释），可给期望值自检。",
        "params": [
            {"name": "view", "type": "string", "unit": "-", "required": False,
             "notes": "目标模型视图名，不给取第一个模型视图"},
            {"name": "a", "type": "object", "unit": "-", "required": True,
             "notes": "第一个实体选择器：{type:EDGE,index:N} 或 {pointMm:[x,y]}"},
            {"name": "b", "type": "object", "unit": "-", "required": False,
             "notes": "第二个实体选择器（diameter/radius 不需要）"},
            {"name": "kind", "type": "string", "unit": "-", "required": False,
             "notes": "auto（默认）/ horizontal / vertical / diameter / radius"},
            {"name": "textMm", "type": "array[2]", "unit": "mm", "required": False,
             "notes": "文字落点（图纸坐标），不给取所选几何中点"},
            {"name": "offsetMm", "type": "array[2]", "unit": "mm", "required": False,
             "notes": "在默认落点上再叠的偏移"},
            {"name": "expectMm", "type": "number", "unit": "mm", "required": False,
             "notes": "期望值；给了就回读自检，超差删掉刚建的尺寸并报 DIM_VALUE_MISMATCH"},
            {"name": "tolMm", "type": "number", "unit": "mm", "required": False,
             "notes": "期望容差，默认 0.05"},
            {"name": "prefix", "type": "string", "unit": "-", "required": False, "notes": "前缀文字，如 3×"},
            {"name": "suffix", "type": "string", "unit": "-", "required": False, "notes": "后缀文字，如 M8"},
            {"name": "text", "type": "string", "unit": "-", "required": False,
             "notes": "整条显示文字覆盖，不能与 prefix/suffix 同时给"},
            {"name": "fontName", "type": "string", "unit": "-", "required": False,
             "notes": "含 Ø/R 时的局部字体，默认 Arial"},
            {"name": "items", "type": "array", "unit": "-", "required": False,
             "notes": "批量模式，每项字段同单条；存在时忽略顶层 a/b"},
            {"name": "stopOnError", "type": "boolean", "unit": "-", "required": False,
             "notes": "批量模式遇错即停，默认单项失败继续"},
        ],
        "returns": [],
        "preconditions": ["目标文档是工程图且存在模型视图", "所选实体在当前视图可见"],
        "sideEffects": ["新增一条驱动尺寸", "expectMm 超差时自动删掉刚建的那条再抛错"],
        "rollback": "op",
        "idempotent": "no",
    },
    # ---------------------------------------------------------------- 逆向与网格
    "template_reverse": {
        "summary": "模板逆向/重建：从 .SLDPRT/.SLDPRTDOT 提取清单，可选按清单重建并做几何核验。",
        "params": [
            {"name": "source", "type": "string", "unit": "-", "required": True,
             "notes": "源文件路径，只读不改"},
            {"name": "mode", "type": "string", "unit": "-", "required": False,
             "notes": "rebuild（默认）| extract（只读清单）"},
            {"name": "out", "type": "string", "unit": "-", "required": False,
             "notes": "重建输出路径，默认 <source>_rebuilt.SLDPRT，不可等于 source"},
            {"name": "overwrite", "type": "boolean", "unit": "-", "required": False,
             "notes": "out 已存在时是否覆盖，默认 false"},
            {"name": "manifestOut", "type": "string", "unit": "-", "required": False,
             "notes": "清单 JSON 路径，默认 <out>.manifest.json"},
            {"name": "writeManifest", "type": "boolean", "unit": "-", "required": False,
             "notes": "rebuild 模式是否写清单，默认 true"},
            {"name": "includeManifest", "type": "boolean", "unit": "-", "required": False,
             "notes": "回包是否内联完整清单，默认 true"},
            {"name": "tolMm", "type": "number", "unit": "mm", "required": False,
             "notes": "重建前后几何容差，默认 0.01"},
            {"name": "tolRel", "type": "number", "unit": "无量纲", "required": False,
             "notes": "体积/面积相对差容差，默认 1e-6"},
        ],
        "returns": [],
        "preconditions": ["source 可读且后缀是 .SLDPRT/.SLDPRTDOT", "out 不等于 source"],
        "sideEffects": ["写盘重建零件与清单 JSON", "overwrite=false 且目标已存在时拒绝执行"],
        "rollback": "manual",
        "idempotent": "no",
    },
    # ---------------------------------------------------------------- 测量与校核
    "measure": {
        "summary": "统一测量入口（离线只读 STL）：angle / gap / thickness / closest / distance / part / section。",
        "params": [
            {"name": "kind", "type": "string", "unit": "-", "required": True,
             "notes": "angle / gap / thickness / closest / distance / part / section"},
            {"name": "action", "type": "string", "unit": "-", "required": False,
             "notes": "动作别名（与 kind 二选一的口径，按实现解释）"},
            {"name": "meshA", "type": "string", "unit": "-", "required": False, "notes": "第一个网格文件"},
            {"name": "meshB", "type": "string", "unit": "-", "required": False, "notes": "第二个网格文件"},
            {"name": "meshes", "type": "array", "unit": "-", "required": False, "notes": "多个网格文件"},
            {"name": "pointA", "type": "array[3]", "unit": "mm", "required": False, "notes": "点 A"},
            {"name": "pointB", "type": "array[3]", "unit": "mm", "required": False, "notes": "点 B"},
            {"name": "points", "type": "array", "unit": "mm", "required": False, "notes": "多点批量"},
            {"name": "planePoint", "type": "array[3]", "unit": "mm", "required": False, "notes": "截面/平面原点"},
            {"name": "sectionPoint", "type": "array[3]", "unit": "mm", "required": False, "notes": "截面点（别名）"},
            {"name": "normal", "type": "array[3]", "unit": "无量纲", "required": False, "notes": "平面/截面法向"},
            {"name": "includeSvg", "type": "boolean", "unit": "-", "required": False, "notes": "section 时同时导出 SVG"},
        ],
        "returns": [],
        "preconditions": ["STL 网格文件可读（离线，不连 SolidWorks）"],
        "sideEffects": ["只读测量", "includeSvg 时额外写 SVG 文件"],
        "rollback": "none",
        "idempotent": "yes",
    },
    # ---------------------------------------------------------------- 参数与表格
    "param_set": {
        "summary": "批量改尺寸：逐配置写入、立即按配置回读，失败整批回滚；带 component 时目标是装配里的零件。",
        "params": [
            {"name": "values", "type": "array", "unit": "mm", "required": True,
             "notes": "要写的尺寸项（名称 + 值）"},
            {"name": "scope", "type": "string", "unit": "-", "required": False,
             "notes": "active（默认）/ all / 指定配置名；all 与指定配置一律逐配置写"},
            {"name": "save", "type": "boolean", "unit": "-", "required": False,
             "notes": "改完校验成功后原地保存目标零件（不保存装配体）"},
        ],
        "returns": [],
        "preconditions": ["目标文档含可改尺寸或配置", "带 component 时 doc 是装配体"],
        "sideEffects": ["改模型尺寸", "save=true 时重写目标零件文件", "失败整批回滚"],
        "rollback": "op",
        "idempotent": "conditional",
    },
    # ---------------------------------------------------------------- 分析校核
    "dfm_review": {
        "summary": "对当前零件做 DFM 复核：声明参数，几何由 SolidWorks 实测补。",
        "params": [
            {"name": "process", "type": "string", "unit": "-", "required": False,
             "notes": "工艺口径（如注塑/机加），决定规则集"},
            {"name": "profile", "type": "string", "unit": "-", "required": False, "notes": "规则配置名"},
            {"name": "profiles", "type": "array", "unit": "-", "required": False, "notes": "多规则配置"},
            {"name": "rulePacks", "type": "array", "unit": "-", "required": False, "notes": "规则包（别名 rule_packs）"},
            {"name": "rules", "type": "array", "unit": "-", "required": False, "notes": "单条规则覆盖"},
        ],
        "returns": ["ok", "data"],
        "preconditions": ["当前零件模型几何可读"],
        "sideEffects": ["只读复核，不改模型"],
        "rollback": "none",
        "idempotent": "yes",
    },
    # ---------------------------------------------------------------- 交付与审计
    "export": {
        "summary": "导出单个/批量文件与 Pack&Go：STL/STEP/IGES/Parasolid/ACIS/PDF/DXF/DWG/eDrawings/图片/原生副本。",
        "params": [
            {"name": "overwrite", "type": "boolean", "unit": "-", "required": False,
             "notes": "目标已存在时是否覆盖，默认 false"},
            {"name": "sheets", "type": "array", "unit": "-", "required": False,
             "notes": "工程图导出时的图纸范围"},
            {"name": "path", "type": "string", "unit": "-", "required": False,
             "notes": "输出路径；多格式/批量时按实现解释"},
        ],
        "returns": [],
        "preconditions": ["文档已落到磁盘（原生副本/PDF 需要落盘路径）", "输出目录可写"],
        "sideEffects": ["写盘导出文件"],
        "rollback": "none",
        "idempotent": "conditional",
    },
    # ---------------------------------------------------------------- 视图与视觉
    "capture": {
        "summary": "宽幅可控单视角截图（长件/工程图用），支持特写抓拍、裁剪、检查用临时显示。",
        "params": [
            {"name": "view", "type": "string", "unit": "-", "required": False,
             "notes": "iso / front / top / right"},
            {"name": "path", "type": "string", "unit": "-", "required": False,
             "notes": "输出 .png；不给则自动落到 outDir，回包带 autoPath"},
            {"name": "scope", "type": "string", "unit": "-", "required": False,
             "notes": "viewport（默认）/ window（整窗）/ statusbar（底部状态栏）"},
            {"name": "capture_scope", "type": "string", "unit": "-", "required": False,
             "notes": "scope 的别名口径"},
            {"name": "crop", "type": "boolean", "unit": "-", "required": False,
             "notes": "按轮廓裁剪并等比居中"},
            {"name": "hide_refs", "type": "boolean", "unit": "-", "required": False,
             "notes": "临时隐藏基准面/草图/原点/轴，结束后还原"},
            {"name": "bg", "type": "string", "unit": "-", "required": False,
             "notes": "dark / mid / light / #RRGGBB"},
            {"name": "inspection", "type": "boolean", "unit": "-", "required": False,
             "notes": "检查用临时显示（纯色背景 + 亮色实体换低发射中灰），拍完还原"},
            {"name": "zoom_features", "type": "array", "unit": "-", "required": False,
             "notes": "特写抓拍的特征名（别名 zoom_feature，支持逗号分隔）"},
            {"name": "ref_kinds", "type": "array", "unit": "-", "required": False,
             "notes": "hide_refs 隐藏的参考几何种类"},
        ],
        "returns": [],
        "preconditions": ["SolidWorks 在运行且有活动文档", "不是诊断着色态/模态错误框（会被诊断门禁拒拍）"],
        "sideEffects": ["写盘 PNG", "临时改显示设置并在结束后还原"],
        "rollback": "op",
        "idempotent": "conditional",
    },
    # ---------------------------------------------------------------- 诊断与开发
    "health_check": {
        "summary": "只读诊断：离线环境 + SW 连接/版本/COM 标志/M4 marker/图形刷新/模态错误框。",
        "params": [],
        "returns": ["ok", "passed", "checks", "diagnostics", "summary", "elapsedMs", "note"],
        "preconditions": [],
        "sideEffects": ["只读诊断，不改模型"],
        "rollback": "none",
        "idempotent": "yes",
    },
}
