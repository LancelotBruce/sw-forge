# -*- coding: utf-8 -*-
"""ForgeDock 动作翻译层。

把 run-*.jsonl / monitor 里的技术记录翻译成人类可读的 AI 动作，并抽出动作
涉及的真实特征名，供右侧动作流和左侧 SolidWorks 特征树联动。

这一层只读日志、不改日志；原始 op/args/res 仍然保留在 action["raw"] 里，
界面折叠展示，方便排障时回看。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from functools import lru_cache
from typing import Any


def _load_op_tool_map() -> dict[str, str]:
    """读取 sw-forge 契约，把桥 op 反查成技能树里的工具名。"""
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.normpath(os.path.join(here, "..", "..", "contract.json")),
        os.path.normpath(os.path.join(here, "..", "..", "..", "sw-forge", "contract.json")),
    ]
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:  # noqa: BLE001
            continue
        mapping: dict[str, str] = {}
        for tool in data.get("tools") or []:
            name = str(tool.get("name") or "").strip()
            if not name:
                continue
            for op_name in tool.get("ops") or []:
                key = str(op_name or "").strip().lower()
                if key and key not in mapping:
                    mapping[key] = name
        if mapping:
            return mapping
    return {}


OP_TO_TOOL = _load_op_tool_map()


def tool_name_for_op(op: str) -> str:
    key = str(op or "").strip().lower()
    if not key:
        return ""
    if key in OP_TO_TOOL:
        return OP_TO_TOOL[key]
    if key == "build":
        return "sw_forge_build"
    return key


# op -> (中文动作标题, 分类, 是否只读)
# 分类只用于界面筛选和样式：feature / sketch / doc / drawing / read / system
OP_SPECS: dict[str, tuple[str, str, bool]] = {
    # 文档与基础
    "new": ("新建文档", "doc", False),
    "open": ("打开文档", "doc", False),
    "close": ("关闭文档", "doc", False),
    "save": ("保存文档", "doc", False),
    "export": ("导出文件", "doc", False),
    "status": ("查看文档状态", "read", True),
    "census": ("清点打开文档", "read", True),
    "inspect": ("检查模型", "read", True),
    "measure": ("测量模型", "read", True),
    "view": ("查看模型视图", "read", True),
    "capture": ("截取模型画面", "read", True),
    "section": ("查看剖切", "read", True),
    "probe": ("查询空间点", "read", True),
    "health_check": ("健康检查", "read", True),
    "selftest": ("运行自检", "read", True),
    "recover": ("恢复检查", "read", True),
    "material": ("查看材料", "read", True),
    "materials": ("查看材料库", "read", True),
    "get_props": ("读取文档属性", "read", True),
    "set_props": ("设置文档属性", "doc", False),
    "undo": ("撤销操作", "doc", False),
    "redo": ("重做操作", "doc", False),
    "plane": ("创建基准面", "feature", False),
    "ref_geometry": ("创建参考几何", "feature", False),
    "assembly": ("装配操作", "feature", False),
    "interference": ("检查装配干涉", "read", True),
    "study": ("运动算例", "feature", False),
    "sheet_metal": ("钣金操作", "feature", False),
    "library_part": ("使用资料库零件", "doc", False),
    "thread": ("创建螺纹", "feature", False),
    "cosmetic_thread": ("创建装饰螺纹", "feature", False),
    "thread_table": ("查看螺纹表", "read", True),
    "hole_std": ("查询标准孔", "read", True),
    "hole_table": ("查看孔表", "read", True),
    "hole_wizard": ("创建异型孔", "feature", False),
    "hole_wizard_table": ("查看异型孔参数", "read", True),
    "bom": ("生成明细表", "drawing", False),
    "file_index": ("查看文件索引", "read", True),
    "file_folder": ("查看文件夹", "read", True),
    "file_rename": ("重命名文件", "doc", False),
    "lookup_api": ("查询 API", "read", True),
    "journal": ("读取流水账", "read", True),
    "journal_mark": ("记录阶段标记", "system", True),
    "bug_report": ("生成问题报告", "system", False),
    "dfm_profiles": ("查看工艺配置", "read", True),
    "dfm_review": ("工艺自检", "read", True),
    "reference_check": ("参考核验", "read", True),
    "delivery_audit": ("交付审核", "read", True),
    # 草图
    "sketch_face": ("新建草图", "sketch", False),
    "sketch_convert": ("转换实体引用", "sketch", False),
    "sketch_offset": ("等距实体", "sketch", False),
    "sketch_mirror": ("镜像草图", "sketch", False),
    "sketch_lengths": ("读取草图长度", "read", True),
    "dimension": ("添加草图尺寸", "sketch", False),
    # 特征
    "feat_fillet": ("圆角", "feature", False),
    "feat_chamfer": ("倒角", "feature", False),
    "feat_shell": ("抽壳", "feature", False),
    "feat_draft": ("拔模", "feature", False),
    "feat_dome": ("圆顶", "feature", False),
    "feat_flex": ("弯曲", "feature", False),
    "feat_helix": ("创建螺旋线", "feature", False),
    "feat_hole": ("异型孔", "feature", False),
    "feat_mirror": ("镜像特征", "feature", False),
    "feat_pattern": ("阵列特征", "feature", False),
    "feat_move_body": ("移动实体", "feature", False),
    "feat_edit": ("编辑特征", "feature", False),
    "feat_pick": ("选择特征", "read", True),
    "feat_project_curve": ("投影曲线", "feature", False),
    "feat_split_line": ("分割线", "feature", False),
    "feat_sweep_cut": ("扫描切除", "feature", False),
    # 曲面
    "surf_fill": ("填充曲面", "feature", False),
    "surf_loft": ("曲面放样", "feature", False),
    "surf_net_blend": ("网格混合曲面", "feature", False),
    "surf_revolve": ("旋转曲面", "feature", False),
    "surf_stitch": ("缝合曲面", "feature", False),
    "surf_sweep": ("扫描曲面", "feature", False),
    "surf_thicken": ("加厚曲面", "feature", False),
    "surf_trim": ("剪裁曲面", "feature", False),
    # 参数与配置
    "param_list": ("查看参数", "read", True),
    "param_set": ("设置参数", "feature", False),
    "param_config": ("配置参数", "feature", False),
    "param_equation": ("设置方程式", "feature", False),
    "param_check": ("检查参数", "read", True),
    # 工程图
    "drawing": ("新建工程图", "drawing", False),
    "drawing_pick": ("选择工程图元素", "read", True),
    "drawing_section": ("添加剖视图", "drawing", False),
    "drawing_dimension": ("标注工程图尺寸", "drawing", False),
    "drawing_dimensions": ("读取工程图尺寸", "read", True),
    "drawing_tolerance": ("标注尺寸公差", "drawing", False),
    "drawing_title": ("填写标题栏", "drawing", False),
    "drawing_annotate": ("添加工程图注释", "drawing", False),
    "drawing_roughness": ("标注表面粗糙度", "drawing", False),
    "drawing_datum": ("添加基准标签", "drawing", False),
    "drawing_gtol": ("添加形位公差框", "drawing", False),
    "drawing_check": ("检查工程图", "read", True),
    "drawing_review": ("审核工程图", "read", True),
    "drawing_export": ("导出工程图", "drawing", False),
    "dwg_sheet": ("操作图纸", "drawing", False),
    "dwg_bom": ("工程图明细表", "drawing", False),
    "dwg_read_bom": ("读取明细表", "read", True),
    "dwg_detail_view": ("添加局部视图", "drawing", False),
    "gb_lookup": ("查询国标", "read", True),
    # 网格与转换
    "mesh_import": ("导入网格", "doc", False),
    "mesh_convert": ("转换网格", "doc", False),
    "mesh_info": ("查看网格信息", "read", True),
    "mesh_components": ("拆分网格组件", "feature", False),
    "mesh_slice": ("切片网格", "doc", False),
    "mesh_views": ("查看网格视图", "read", True),
    "mesh_compare": ("比对网格", "read", True),
    "mesh_shape_compare": ("比对网格形状", "read", True),
    "blender_convert": ("转换到 Blender", "doc", False),
    "cad_to_mesh": ("转换为网格", "doc", False),
    # 开发/桥
    "dev_list": ("查看开发文档", "system", True),
    "dev_new": ("新建开发文档", "system", False),
    "dev_close": ("关闭开发文档", "system", False),
    "dev_gate": ("开发门禁检查", "system", True),
}

READ_ONLY_CATEGORIES = {"read", "system"}

BUILD_STEP_SPECS: dict[str, tuple[str, str]] = {
    "sketch": ("新建草图", "sketch"),
    "extrude": ("拉伸凸台", "feature"),
    "cut": ("拉伸切除", "feature"),
    "revolve": ("旋转凸台", "feature"),
    "loft": ("放样", "feature"),
    "plane": ("创建基准面", "feature"),
    "sweep": ("扫描", "feature"),
}

PLANE_LABELS = {
    "front": "前视基准面", "上视": "上视基准面", "top": "上视基准面",
    "right": "右视基准面", "front_plane": "前视基准面",
}

STATUS_LABELS = {
    "ok": "成功",
    "failed": "失败",
    "guarded": "已拦截",
    "rolled_back": "已回滚",
    "running": "执行中",
}


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _clean_name(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text or len(text) > 120:
        return ""
    if ("\\" in text or "/" in text) and ("." in os.path.basename(text)):
        # 路径不是特征名
        return ""
    return text


def _format_number(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(num - round(num)) < 1e-9:
        return str(int(round(num)))
    return ("%.3f" % num).rstrip("0").rstrip(".")


def _plane_label(value: Any) -> str:
    key = str(value or "").strip()
    return PLANE_LABELS.get(key.lower(), key)


def _raw_record(ev: dict) -> tuple[dict, str]:
    raw = ev.get("raw")
    if isinstance(raw, dict):
        return raw, ""
    try:
        rec = json.loads(str(raw or ""))
        if isinstance(rec, dict):
            return rec, ""
    except Exception:  # noqa: BLE001
        pass
    return {}, "日志内容已截断，仅显示摘要"


def _add_ref(refs: list[dict], name: Any, role: str = "changed") -> None:
    clean = _clean_name(name)
    if not clean:
        return
    lowered = clean.lower()
    for ref in refs:
        if ref["name"].lower() == lowered:
            if role == "created":
                ref["role"] = "created"
            return
    refs.append({"name": clean, "role": role})


def _collect_refs_from_value(refs: list[dict], value: Any, role: str, depth: int = 0) -> None:
    if depth > 3 or value is None:
        return
    if isinstance(value, str):
        _add_ref(refs, value, role)
        return
    if isinstance(value, dict):
        for key in ("name", "feature", "sketch"):
            if value.get(key):
                _add_ref(refs, value.get(key), role)
                return
        return
    if isinstance(value, list):
        for item in value[:12]:
            _collect_refs_from_value(refs, item, role, depth + 1)


def _refs_for_op(op: str, args: dict, res: dict) -> list[dict]:
    refs: list[dict] = []
    # 明确返回的新建结果优先
    for key in ("feature", "features", "newFeatures"):
        if res.get(key):
            _collect_refs_from_value(refs, res.get(key), "created")
    if op == "sketch_face":
        for key in ("sketch", "feature"):
            if res.get(key):
                _add_ref(refs, res.get(key), "created")
    elif op.startswith("feat_") or op.startswith("surf_") or op in (
        "plane", "ref_geometry", "thread", "cosmetic_thread", "hole_wizard",
        "sheet_metal", "assembly", "surf_fill", "surf_loft", "surf_revolve",
        "surf_stitch", "surf_sweep", "surf_thicken", "surf_trim",
    ):
        for key in ("feature", "name", "sketch"):
            if res.get(key):
                _add_ref(refs, res.get(key), "created")
        for key in ("feature", "features", "name", "sketch"):
            if args.get(key):
                _collect_refs_from_value(refs, args.get(key), "changed")
    elif op.startswith("sketch_") or op == "dimension":
        for key in ("sketch", "feature"):
            if res.get(key):
                _add_ref(refs, res.get(key), "changed")
        if args.get("sketch"):
            _add_ref(refs, args.get("sketch"), "changed")
    elif op.startswith("drawing_"):
        # 工程图里的注释/视图名不属于零件特征树，但仍可作为动作标签显示
        for key in ("sheet", "dimension", "view"):
            if res.get(key):
                _add_ref(refs, res.get(key), "changed")
    else:
        # 通用兜底：只取明显是特征/草图的字段，避免把文件名当特征
        for key in ("feature", "features", "sketch"):
            if res.get(key):
                _collect_refs_from_value(refs, res.get(key), "changed")
    return refs[:8]


def _summary_for_op(op: str, args: dict, res: dict, refs: list[dict]) -> str:
    bits: list[str] = []

    def add(label: str, value: Any, fmt: str = "%s") -> None:
        if value in (None, "", []):
            return
        if isinstance(value, (list, tuple)):
            text = "、".join(str(x) for x in value[:4])
        else:
            text = fmt % value
        bits.append("%s %s" % (label, text))

    if op in ("save", "export", "open"):
        path = res.get("path") or args.get("path") or args.get("saveAs")
        if path:
            add("文件", os.path.basename(str(path)))
    elif op == "new":
        add("文档", args.get("name") or res.get("title") or res.get("doc"))
    elif op == "sketch_face":
        add("位置", _plane_label(res.get("on") or res.get("plane") or args.get("on") or args.get("plane") or args.get("face"))
            if (res.get("on") or res.get("plane") or args.get("on") or args.get("plane")) else "")
        if refs:
            add("草图", refs[0]["name"])
    elif op in ("feat_fillet", "feat_chamfer"):
        add("特征", args.get("feature"))
        for key, label in (("radius", "半径"), ("radius_mm", "半径 mm"), ("r", "半径"),
                           ("distance", "距离"), ("distance_mm", "距离 mm"), ("d", "距离")):
            if args.get(key) is not None:
                add(label, _format_number(args[key]))
                break
    elif op == "feat_shell":
        add("特征", args.get("feature"))
        for key, label in (("thickness", "厚度 mm"), ("thickness_mm", "厚度 mm")):
            if args.get(key) is not None:
                add(label, _format_number(args[key]))
                break
    elif op == "feat_mirror" or op == "feat_pattern":
        add("特征", args.get("feature") or args.get("features"))
        add("数量", args.get("count") or args.get("n"))
    elif op == "dimension":
        add("草图", res.get("sketch") or args.get("sketch"))
        if args.get("expect_mm") is not None:
            add("目标尺寸", _format_number(args["expect_mm"]) + " mm")
        add("生成尺寸", res.get("created"))
    elif op.startswith("drawing_tolerance"):
        add("图纸", args.get("sheet") or args.get("doc"))
        add("尺寸", args.get("dimension") or args.get("dimension_name"))
    elif op == "drawing_roughness":
        add("图纸", args.get("sheet") or args.get("doc"))
        add("粗糙度", args.get("value") or args.get("ra"))
    elif op == "drawing_datum":
        add("图纸", args.get("sheet") or args.get("doc"))
        add("基准", args.get("label") or args.get("datum") or args.get("value"))
    elif op == "drawing_gtol":
        add("图纸", args.get("sheet") or args.get("doc"))
        add("特性", args.get("characteristic"))
        add("公差", args.get("tolerance"))
    elif op == "param_set":
        add("参数", args.get("name"))
        add("值", args.get("value"))
    elif op == "material":
        add("材料", args.get("name"))
    elif op == "plane":
        add("基准面", refs[0]["name"] if refs else "")
        add("位置", _plane_label(args.get("on")))
        if args.get("distance") is not None:
            add("距离", _format_number(args["distance"]) + " mm")
    elif op in ("view", "capture"):
        add("文档", res.get("doc") or args.get("doc"))
        add("名称", args.get("name"))

    # 通用补充：少量高频参数
    if not bits:
        for key, label in (
            ("name", "名称"), ("feature", "特征"), ("sketch", "草图"),
            ("doc", "文档"), ("size", "规格"), ("depth", "深度"),
            ("value", "值"), ("count", "数量"),
        ):
            val = args.get(key)
            if val not in (None, "", []):
                if key == "doc":
                    val = os.path.basename(str(val))
                add(label, val)
                if len(bits) >= 2:
                    break
    if not bits and refs:
        add("涉及特征", "、".join(r["name"] for r in refs[:3]))
    return " · ".join(bits)


def _event_device(ev: dict) -> dict | None:
    """开发者模式设备状态快照（仅事件里存在时返回）。"""
    if not isinstance(ev, dict):
        return None
    device = ev.get("device")
    return device if isinstance(device, dict) else None


def _stamp_action_end_device(action: dict, ev: dict) -> None:
    device = _event_device(ev)
    if device:
        action["device"] = device
        action.setdefault("deviceEnd", device)


def _attach_action_devices(actions: list[dict], events: list[dict]) -> None:
    """把操作请求（job_submit/op_request）与返回（job_end/op）的设备状态配对。"""
    start_events: list[tuple[float | None, str, dict]] = []
    end_events: list[tuple[float | None, str, dict]] = []
    for ev in events or []:
        if not isinstance(ev, dict) or str(ev.get("source") or "") != "sw_event":
            continue
        dev = _event_device(ev)
        if not dev:
            continue
        kind = str(ev.get("kind") or "").strip().lower()
        if kind not in ("op_request", "job_submit", "job_end", "timeout", "stalled"):
            continue
        rec = _raw_dict(ev)
        op = str(rec.get("op") or ev.get("op") or "").strip().lower()
        if not op:
            continue
        ts = _parse_ts(rec.get("t") or ev.get("t"))
        target = start_events if kind in ("op_request", "job_submit") else end_events
        target.append((ts, op, dev))

    def nearest(pool, op, ts, lo, hi):
        if ts is None:
            return None
        best = None
        best_delta = None
        for cand_ts, cand_op, dev in pool:
            if cand_op != op or cand_ts is None:
                continue
            if not (lo <= cand_ts <= hi):
                continue
            delta = abs(cand_ts - ts)
            if best_delta is None or delta < best_delta:
                best, best_delta = dev, delta
        return best

    for action in actions or []:
        if not isinstance(action, dict):
            continue
        if action.get("deviceEnd") is None and isinstance(action.get("device"), dict):
            action["deviceEnd"] = action.get("device")
        op = str(action.get("_op") or action.get("action") or "").strip().lower()
        if not op:
            continue
        if op.startswith("build:"):
            op = "build"
        start = action.get("_execStart")
        end = action.get("_execEnd")
        if start is None:
            start = _parse_ts(action.get("time"))
        if end is None:
            end = start
        if start is None:
            continue
        lo = start - 2.5
        hi = (end if end is not None else start) + 2.5
        if action.get("deviceStart") is None:
            dev = nearest(start_events, op, start, lo, hi)
            if dev:
                action["deviceStart"] = dev
        if action.get("deviceEnd") is None:
            dev = nearest(end_events, op, end, lo, hi)
            if dev:
                action["deviceEnd"] = dev
        if not isinstance(action.get("device"), dict):
            action["device"] = action.get("deviceEnd") or action.get("deviceStart")


def _status_for_record(rec: dict, ev: dict) -> str:
    if not bool(rec.get("ok", True)):
        if str(ev.get("level") or "") == "guard":
            return "guarded"
        return "failed"
    res = _as_dict(rec.get("res"))
    if res.get("rolledBack") or res.get("rolled_back"):
        return "rolled_back"
    return "ok"


def _doc_for_record(rec: dict, args: dict, res: dict, ev: dict) -> str:
    doc = _as_dict(rec.get("doc"))
    return str(doc.get("title") or args.get("doc") or res.get("doc")
               or res.get("title") or "")


def _translate_build_step(rec: dict, ev: dict) -> dict | None:
    step = _as_dict(rec.get("step"))
    op = str(step.get("op") or rec.get("op") or "").strip().lower()
    if not op:
        return None
    title, category = BUILD_STEP_SPECS.get(op, ("建模步骤：%s" % op, "feature"))
    is_cut = bool(step.get("cut")) or op == "cut"
    if op == "extrude" and is_cut:
        title = "拉伸切除"
    elif op == "revolve" and is_cut:
        title = "旋转切除"
    ok = bool(rec.get("ok", True))
    status = "ok" if ok else "rolled_back"
    feature = _clean_name(rec.get("feature"))
    refs: list[dict] = []
    if feature:
        _add_ref(refs, feature, "created")
    if step.get("sketch"):
        _add_ref(refs, step.get("sketch"), "uses")
    if step.get("profiles"):
        _collect_refs_from_value(refs, step.get("profiles"), "uses")

    bits: list[str] = []
    if op == "sketch":
        plane = _plane_label(step.get("on"))
        if plane:
            bits.append("在 %s" % plane)
        n = step.get("n")
        if n:
            bits.append("%s 个图元" % n)
        if step.get("n_dimensions"):
            bits.append("%s 个尺寸" % step.get("n_dimensions"))
        if step.get("n_constraints"):
            bits.append("%s 个约束" % step.get("n_constraints"))
    else:
        if step.get("sketch"):
            bits.append("使用 %s" % step.get("sketch"))
        if step.get("depth") is not None:
            bits.append("深度 %s mm" % _format_number(step.get("depth")))
        if step.get("angle") is not None:
            bits.append("角度 %s°" % _format_number(step.get("angle")))
        if step.get("distance") is not None:
            bits.append("距离 %s mm" % _format_number(step.get("distance")))
        if step.get("reverse"):
            bits.append("反向")
        if step.get("draft") not in (None, 0, 0.0):
            bits.append("拔模 %s°" % _format_number(step.get("draft")))
        if step.get("end") and step.get("end") != "blind":
            bits.append("终止方式 %s" % step.get("end"))
    if not ok:
        bits.append("未落特征树")
    summary = " · ".join(bits)

    raw_payload = {"op": "build", "step": rec.get("step"), "feature": rec.get("feature")}
    return {
        "id": "seq:%s" % ev.get("seq", ""),
        "seq": ev.get("seq"),
        "time": str(ev.get("t") or rec.get("t") or ""),
        "doc": _doc_for_record(rec, {}, {}, ev),
        "action": "build:%s" % op,
        "tool": tool_name_for_op(str(rec.get("op") or "build")),
        "title": title,
        "summary": summary,
        "features": refs,
        "status": status,
        "statusLabel": STATUS_LABELS.get(status, status),
        "durationMs": None,
        "category": category,
        "readOnly": category in READ_ONLY_CATEGORIES,
        "buildStep": True,
        "stepIndex": rec.get("i"),
        "raw": raw_payload,
        "message": "" if ok else "这一步没有落到特征树",
    }


def _parse_ts(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    return _parse_ts_text(text)


@lru_cache(maxsize=16384)
def _parse_ts_text(text: str) -> float | None:
    """时间戳解析带缓存：动作翻译会重复解析同一批事件时间，strptime 是热点。"""
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            pass
    return None


@lru_cache(maxsize=4096)
def _loads_cached(text: str):
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        return None


def _raw_dict(ev: dict) -> dict:
    raw = ev.get("raw")
    for _ in range(2):
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            raw = _loads_cached(raw)
            if raw is None:
                return {}
        else:
            return {}
    return raw if isinstance(raw, dict) else {}


def _alert_ts(ev: dict) -> float | None:
    """提示音/弹窗事件的精确时间：优先 raw.ts，其次事件 t。"""
    raw = ev.get("raw")
    for _ in range(3):
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:  # noqa: BLE001
                break
        if not isinstance(raw, dict):
            break
        try:
            ts = float(raw.get("ts"))
            if ts > 1_000_000_000:
                return ts
        except (TypeError, ValueError):
            pass
        raw = raw.get("raw")
    return _parse_ts(ev.get("t"))


def _alert_kind_label(ev: dict) -> str:
    kind = str(ev.get("kind") or "").strip().lower()
    level = str(ev.get("level") or "").strip().lower()
    if kind == "sw_sound":
        return "提示音"
    if "crash" in kind or "hang" in kind:
        return "崩溃"
    if "dialog" in kind:
        if level == "error":
            return "错误弹窗"
        if level == "warn":
            return "警告弹窗"
        return "弹窗"
    return "告警"


def _alert_payload(ev: dict) -> dict:
    payload = {
        "id": "seq:%s" % ev.get("seq", ""),
        "seq": ev.get("seq"),
        "time": str(ev.get("t") or ""),
        "ts": _alert_ts(ev),
        "level": str(ev.get("level") or "warn"),
        "kind": str(ev.get("kind") or ""),
        "label": _alert_kind_label(ev),
        "text": _brief_text(ev.get("text") or "", 300),
        "raw": ev.get("raw") or "",
    }
    if ev.get("repeatCount"):
        payload["repeatCount"] = int(ev.get("repeatCount") or 1)
        payload["lastT"] = str(ev.get("lastT") or "")
    return payload


def _stamp_exec_window(action: dict, rec: dict | None = None) -> None:
    # 事件 t 只有秒级精度；raw 记录里的 t 带毫秒，归因时优先用 raw。
    end = _parse_ts(rec.get("t")) if isinstance(rec, dict) else None
    if end is None:
        end = _parse_ts(action.get("time"))
    if end is None:
        return
    ms = None
    if isinstance(rec, dict) and rec.get("ms") is not None:
        try:
            ms = float(rec.get("ms"))
        except (TypeError, ValueError):
            ms = None
    start = end - (ms / 1000.0 if ms is not None and ms > 0 else 0.0)
    action["_execStart"] = start
    action["_execEnd"] = end


def _collect_build_windows(events: list[dict]) -> dict[tuple[str, str], tuple[float, float]]:
    """build 父记录覆盖所有 step 的执行时间窗，用于把告警归因到具体步骤。"""
    wins: dict[tuple[str, str], tuple[float, float]] = {}
    for ev in events or []:
        if str(ev.get("source") or "") != "sw_op":
            continue
        rec = _raw_dict(ev)
        if str(rec.get("kind") or "") != "op" or str(rec.get("op") or "").strip().lower() != "build":
            continue
        end = _parse_ts(rec.get("t") or ev.get("t"))
        if end is None:
            continue
        try:
            ms = float(rec.get("ms") or 0)
        except (TypeError, ValueError):
            ms = 0.0
        key = (str(rec.get("run") or ""), str(rec.get("t") or "")[:19])
        wins[key] = (end - ms / 1000.0, end)
    return wins


def _translate_sw_event_failure(ev: dict) -> dict | None:
    """桥事件里的失败/超时作为兜底动作，避免 run 日志缺失时看不到是哪个工具失败。"""
    kind = str(ev.get("kind") or "").strip().lower()
    if kind not in ("job_end", "timeout", "stalled"):
        return None
    rec = _raw_dict(ev)
    op = str((rec.get("op") if rec else "") or ev.get("op") or "").strip().lower()
    if not op or op == "doc_tree":
        return None
    if kind == "job_end" and rec.get("ok") is not False:
        return None
    if kind != "job_end" and str(ev.get("level") or "") not in ("warn", "error"):
        return None
    title, category, read_only = OP_SPECS.get(op, ("执行操作 %s" % op, "feature", False))
    status = "guarded" if str(ev.get("level") or "") == "guard" else "failed"
    msg = rec.get("msg") or rec.get("message") or ev.get("text") or ""
    action = {
        "id": "seq:%s" % ev.get("seq", ""),
        "seq": ev.get("seq"),
        "time": str(ev.get("t") or rec.get("t") or ""),
        "doc": "",
        "action": op,
        "tool": tool_name_for_op(op),
        "title": title,
        "summary": _brief_text(msg),
        "features": [],
        "status": status,
        "statusLabel": STATUS_LABELS.get(status, status),
        "durationMs": rec.get("ms") if kind == "job_end" else None,
        "category": category,
        "readOnly": read_only,
        "raw": rec or {"raw": str(ev.get("raw") or "")[:1200]},
        "message": _brief_text(msg),
    }
    _stamp_exec_window(action, rec)
    return action


def translate_event(ev: dict) -> dict | None:
    """把一条 monitor 事件翻译成动作；不是动作来源则返回 None。"""
    if not isinstance(ev, dict):
        return None
    source = str(ev.get("source") or "")
    if source == "sw_alert":
        # SolidWorks 提示音/弹窗不是独立动作，稍后按执行时间窗挂到对应动作上
        return None
    if source == "sw_event":
        # 桥事件统一在 _translate_bridge_jobs 里按 job 合并成一条动作
        # （提交即显示执行中，结束再变成功/失败；重复的由 sw_op 去重）。
        return None
    if source != "sw_op":
        return None
    kind = str(ev.get("kind") or "")
    if kind == "step":
        rec, _ = _raw_record(ev)
        if not rec:
            return None
        return _translate_build_step(rec, ev)
    if kind == "mark":
        rec, _ = _raw_record(ev)
        if not rec:
            return None
        note = str(rec.get("note") or ev.get("text") or "").strip()
        if not note:
            return None
        return {
            "id": "seq:%s" % ev.get("seq", ""),
            "seq": ev.get("seq"),
            "time": str(ev.get("t") or rec.get("t") or ""),
            "doc": _doc_for_record(rec, {}, {}, ev),
            "action": "mark",
            "tool": tool_name_for_op("journal_mark"),
            "title": "阶段标记",
            "summary": note,
            "features": [],
            "status": "ok",
            "statusLabel": "记录",
            "durationMs": None,
            "category": "system",
            "readOnly": True,
            "raw": rec,
            "message": "",
        }
    if kind != "op":
        return None

    rec, raw_error = _raw_record(ev)
    op = str((rec.get("op") if rec else "") or ev.get("op") or "").strip().lower()
    if not op:
        return None
    if op == "doc_tree":
        # ForgeDock 自己读特征树用的内部只读 op，不算 AI 建模动作
        return None
    args = _as_dict(rec.get("args"))
    res = _as_dict(rec.get("res"))
    if op == "build":
        # 成功的 build 由 recorder 展开成 step 行，父记录不再重复显示。
        if bool(rec.get("ok", True)) and not res.get("plan"):
            return None
        if res.get("plan"):
            title, category, read_only = "预检建模计划", "read", True
        else:
            title, category, read_only = "建模失败", "feature", False
        refs = []
        _collect_refs_from_value(refs, res.get("created"), "created")
        status = _status_for_record(rec, ev)
        summary = _brief_text(rec.get("msg") or ev.get("text") or "")
        return {
            "id": "seq:%s" % ev.get("seq", ""),
            "seq": ev.get("seq"),
            "time": str(ev.get("t") or rec.get("t") or ""),
            "doc": _doc_for_record(rec, args, res, ev),
            "action": "build:%s" % ("plan" if res.get("plan") else "failed"),
            "tool": tool_name_for_op("build"),
            "title": title,
            "summary": summary,
            "features": refs,
            "status": status,
            "statusLabel": STATUS_LABELS.get(status, status),
            "durationMs": rec.get("ms"),
            "category": category,
            "readOnly": read_only,
            "raw": rec,
            "message": _brief_text(rec.get("msg") or ""),
        }

    title, category, read_only = OP_SPECS.get(
        op, ("执行操作 %s" % op, "feature", False))
    refs = _refs_for_op(op, args, res)
    status = _status_for_record(rec, ev)
    summary = _summary_for_op(op, args, res, refs)
    if not summary and raw_error and ev.get("text"):
        # monitor 把 raw 截断时，尽量从可读摘要里拿信息
        summary = _brief_text(str(ev.get("text") or ""))
    message = _brief_text(rec.get("msg") or "")
    return {
        "id": "seq:%s" % ev.get("seq", ""),
        "seq": ev.get("seq"),
        "time": str(ev.get("t") or rec.get("t") or ""),
        "doc": _doc_for_record(rec, args, res, ev),
        "action": op,
        "tool": tool_name_for_op(op),
        "title": title,
        "summary": summary,
        "features": refs,
        "status": status,
        "statusLabel": STATUS_LABELS.get(status, status),
        "durationMs": rec.get("ms"),
        "category": category,
        "readOnly": read_only,
        "raw": rec or {"raw": str(ev.get("raw") or "")[:1200]},
        "message": message,
    }


def _brief_text(text: Any, limit: int = 180) -> str:
    s = " ".join(str(text or "").split())
    if len(s) > limit:
        s = s[:limit - 1] + "…"
    return s


def _action_key_without_sw_event(action: dict) -> tuple[str, str, float | None]:
    return (
        str(action.get("action") or ""),
        str(action.get("opStatus") or action.get("status") or ""),
        _parse_ts(action.get("time")),
    )


def _dedupe_sw_event_actions(actions: list[dict]) -> list[dict]:
    """同一次失败若 sw_op 与 sw_event 都在，保留 sw_op（动作流权威来源）。"""
    op_keys = [
        _action_key_without_sw_event(a)
        for a in actions
        if a.get("_source") == "sw_op"
    ]
    out: list[dict] = []
    for action in actions:
        if action.get("_source") == "sw_event":
            op_name, _status, ts = _action_key_without_sw_event(action)
            duplicate = False
            for op_key, _op_status, op_ts in op_keys:
                if op_key == op_name and ts is not None and op_ts is not None and abs(ts - op_ts) <= 2.0:
                    duplicate = True
                    break
            if duplicate:
                continue
        out.append(action)
    return out


def _op_spec_for(op: str) -> tuple[str, str, bool]:
    key = str(op or "").strip().lower()
    return OP_SPECS.get(key, ("执行操作 %s" % key, "feature", False))


def _parse_brief_ms(rec: dict) -> float | None:
    try:
        return float(rec.get("ms")) if rec.get("ms") is not None else None
    except (TypeError, ValueError):
        return None


def _translate_bridge_jobs(events: list[dict]) -> list[dict]:
    """把桥的 job_submit / job_end / timeout / stalled 合成一条动作。

    提交就先显示“工具名 + 执行中”，即使 SW 一直没回成功信号也能看到是谁在跑；
    如果 run 日志里已有对应 sw_op，后续由 _dedupe_bridge_job_actions 去掉这条兜底。
    """
    jobs: dict[str, dict] = {}
    order: list[str] = []
    requests: list[tuple[dict, dict]] = []
    for ev in events or []:
        if not isinstance(ev, dict) or str(ev.get("source") or "") != "sw_event":
            continue
        kind = str(ev.get("kind") or "").strip().lower()
        if kind == "op_request":
            rec = _raw_dict(ev)
            op = str(rec.get("op") or ev.get("op") or "").strip().lower()
            if op and op != "doc_tree":
                requests.append((ev, rec))
            continue
        if kind not in ("job_submit", "job_end", "timeout", "stalled"):
            continue
        rec = _raw_dict(ev)
        op = str(rec.get("op") or ev.get("op") or "").strip().lower()
        job_id = str(rec.get("job") or rec.get("jobId") or "").strip()
        if not job_id:
            job_id = "evt:%s:%s" % (op, ev.get("seq") or "")
        if job_id not in jobs:
            jobs[job_id] = {
                "job": job_id, "op": op, "submit": None, "submitEv": None,
                "end": None, "endEv": None, "issue": None,
            }
            order.append(job_id)
        item = jobs[job_id]
        if op and not item["op"]:
            item["op"] = op
        if kind == "job_submit":
            if item["submit"] is None:
                item["submit"] = rec
                item["submitEv"] = ev
        elif kind == "job_end":
            item["end"] = rec
            item["endEv"] = ev
        elif item["issue"] is None:
            item["issue"] = (kind, rec, ev)

    out: list[dict] = []
    for job_id in order:
        item = jobs[job_id]
        op = item["op"]
        if not op or op == "doc_tree":
            continue
        submit = item["submit"] or {}
        submit_ev = item["submitEv"] or item["endEv"] or (
            item["issue"][2] if item["issue"] else None)
        if submit_ev is None:
            continue
        end = item["end"] or {}
        end_ev = item["endEv"]
        issue = item["issue"]
        start_t = str(submit.get("t") or submit_ev.get("t") or "")
        start_ts = _parse_ts(start_t)
        end_t = str(end.get("t") or "")
        end_ts = _parse_ts(end_t)
        title, category, read_only = _op_spec_for(op)
        status = "running"
        status_label = "执行中 · 尚未返回"
        summary = "已提交给 SolidWorks 桥，等待返回"
        message = ""
        duration = None
        raw = {"job": job_id, "op": op, "submit": submit or None}

        if item["end"] is not None:
            ok = end.get("ok") is not False
            duration = _parse_brief_ms(end)
            raw["end"] = end
            if ok:
                status = "ok"
                status_label = STATUS_LABELS["ok"]
                summary = "桥已回报完成"
            else:
                code = str(end.get("code") or "").strip()
                status = "guarded" if str(end_ev.get("level") or "") == "guard" else "failed"
                status_label = STATUS_LABELS.get(status, status)
                message = _brief_text(end.get("msg") or end.get("message") or "")
                summary = ("未完成" + (" · " + code if code else "")
                           + (" · " + message if message else ""))
        elif issue is not None:
            kind, rec, ev = issue
            status = "failed"
            status_label = "超时" if kind == "timeout" else "卡住"
            raw["issue"] = rec
            msg = _brief_text(rec.get("msg") or rec.get("message") or "")
            summary = ("执行超时" if kind == "timeout" else "长时间无输出") + (
                " · " + msg if msg else "")
            message = msg
            end_ts = _parse_ts(str(rec.get("t") or ev.get("t") or ""))

        action = {
            "id": "seq:%s" % (submit_ev.get("seq") if submit_ev else ""),
            "seq": submit_ev.get("seq") if submit_ev else None,
            "time": start_t or str(submit_ev.get("t") or ""),
            "doc": "",
            "action": op,
            "tool": tool_name_for_op(op),
            "title": title,
            "summary": summary,
            "features": [],
            "status": status,
            "statusLabel": status_label,
            "durationMs": duration,
            "category": category,
            "readOnly": read_only,
            "raw": raw,
            "message": message,
            "_source": "sw_event",
            "_jobId": job_id,
            "_op": op,
        }
        submit_dev = _event_device(submit_ev)
        end_dev = _event_device(end_ev) if end_ev is not None else None
        issue_dev = _event_device(issue[2]) if issue is not None else None
        if submit_dev:
            action["deviceStart"] = submit_dev
        if end_dev or issue_dev:
            action["deviceEnd"] = end_dev or issue_dev
            action["device"] = action["deviceEnd"]
        elif submit_dev:
            action["device"] = submit_dev
        if start_ts is not None:
            action["_execStart"] = start_ts
            if end_ts is not None:
                action["_execEnd"] = end_ts
            else:
                try:
                    budget = float(submit.get("timeout") or 0)
                except (TypeError, ValueError):
                    budget = 0.0
                action["_execEnd"] = start_ts + (
                    min(max(budget, 5.0), 300.0) if budget else 300.0)
            action["_running"] = status == "running"
        out.append(action)

    # 入口已收到请求、但没形成 job_submit（参数被拒、桥忙、连接中断）也要留动作。
    job_spans: dict[str, list[tuple[float | None, float | None]]] = {}
    for _jid, item in jobs.items():
        sub = item["submit"] or {}
        sub_ev = item["submitEv"]
        if sub_ev is None:
            continue
        ts = _parse_ts(str(sub.get("t") or sub_ev.get("t") or ""))
        job_spans.setdefault(item["op"], []).append((ts, ts))
    for ev, rec in requests:
        op = str(rec.get("op") or ev.get("op") or "").strip().lower()
        req_t = str(rec.get("t") or ev.get("t") or "")
        req_ts = _parse_ts(req_t)
        covered = False
        for sub_ts, _ in job_spans.get(op, []):
            if sub_ts is not None and req_ts is not None and -1.0 <= (sub_ts - req_ts) <= 5.0:
                covered = True
                break
        if covered:
            continue
        title, category, read_only = _op_spec_for(op)
        keys = rec.get("argKeys") or []
        action = {
            "id": "seq:%s" % ev.get("seq", ""),
            "seq": ev.get("seq"),
            "time": req_t or str(ev.get("t") or ""),
            "doc": "",
            "action": op,
            "tool": tool_name_for_op(op),
            "title": title,
            "summary": "桥收到请求，但没有成功提交执行" + (
                " · 参数键：" + "、".join(str(k) for k in keys[:6]) if keys else ""),
            "features": [],
            "status": "guarded",
            "statusLabel": "未提交",
            "durationMs": None,
            "category": category,
            "readOnly": read_only,
            "raw": rec,
            "message": "请求在桥入口被拒、桥忙或连接中断，SW 没有执行这一步",
            "_source": "sw_event",
            "_jobId": "req:%s" % ev.get("seq", ""),
            "_op": op,
        }
        req_dev = _event_device(ev)
        if req_dev:
            action["deviceStart"] = req_dev
            action["device"] = req_dev
        if req_ts is not None:
            action["_execStart"] = req_ts
            action["_execEnd"] = req_ts + 1.0
        out.append(action)
    return out


def _dedupe_bridge_job_actions(actions: list[dict]) -> list[dict]:
    """有 sw_op 权威记录时，不再保留桥 job 的兜底动作。"""
    sw_ops = [a for a in actions if a.get("_source") == "sw_op"]
    out: list[dict] = []
    for action in actions:
        if action.get("_source") == "sw_event" and action.get("_jobId"):
            op = str(action.get("_op") or action.get("action") or "").lower()
            start = action.get("_execStart")
            end = action.get("_execEnd")
            duplicate = False
            for src in sw_ops:
                src_op = str(src.get("action") or "").lower()
                src_tool = str(src.get("tool") or "").lower()
                same_op = bool(op) and (
                    src_op == op
                    or (op == "build" and (src_op.startswith("build:") or src_tool == "sw_forge_build"))
                    or (src.get("_op") and str(src.get("_op")).lower() == op)
                )
                if not same_op:
                    continue
                src_start = src.get("_execStart")
                src_end = src.get("_execEnd")
                if src_start is None or src_end is None:
                    ts = _parse_ts(src.get("time"))
                    if ts is None:
                        continue
                    src_start = src_end = ts
                if start is None:
                    continue
                if src_start <= (end if end is not None else start) + 3.0 and src_end >= start - 3.0:
                    duplicate = True
                    break
            if duplicate:
                continue
        out.append(action)
    return out


_AGENT_START_RE = re.compile(
    r"tool_call START id=(\d+) tool=(\S+) target=(\S+) args=(.*)$")
_AGENT_END_RE = re.compile(
    r"tool_call END id=(\d+) tool=(\S+) target=(\S+) ok=(\w+) code=(\S+) elapsed_ms=(\d+)")


def _parse_agent_call_event(ev: dict) -> dict | None:
    raw = str(ev.get("raw") or ev.get("text") or "")
    m = _AGENT_START_RE.search(raw)
    if m:
        cid, tool, target, args_text = m.groups()
        return {
            "id": cid, "phase": "start", "tool": tool,
            "target": "" if target == "-" else target,
            "args": args_text, "ok": None, "code": "", "elapsedMs": None,
        }
    m = _AGENT_END_RE.search(raw)
    if m:
        cid, tool, target, ok_word, code, ms = m.groups()
        return {
            "id": cid, "phase": "end", "tool": tool,
            "target": "" if target == "-" else target,
            "args": "", "ok": ok_word.lower() in ("true", "1", "yes", "ok"),
            "code": code, "elapsedMs": int(ms),
        }
    return None


def _translate_agent_calls(events: list[dict]) -> list[dict]:
    """MCP 工具调用兜底动作：工具一启动就能看到，没走到桥/没回包也留下来。"""
    calls: dict[str, dict] = {}
    order: list[str] = []
    for ev in events or []:
        if not isinstance(ev, dict) or str(ev.get("source") or "") != "agent":
            continue
        if str(ev.get("kind") or "") not in ("mcp_start", "mcp_end"):
            continue
        parsed = _parse_agent_call_event(ev)
        if not parsed:
            continue
        cid = parsed["id"]
        if cid not in calls:
            calls[cid] = {"id": cid, "tool": parsed["tool"], "target": parsed["target"],
                          "args": parsed["args"], "startEv": None, "endEv": None,
                          "startParsed": None, "endParsed": None}
            order.append(cid)
        item = calls[cid]
        if parsed["tool"] != "-":
            item["tool"] = parsed["tool"]
        if parsed["target"]:
            item["target"] = parsed["target"]
        if parsed["phase"] == "start":
            if item["startEv"] is None:
                item["startEv"] = ev
                item["startParsed"] = parsed
                if parsed["args"]:
                    item["args"] = parsed["args"]
            elif parsed["args"] and parsed["args"] != "{}":
                item["args"] = parsed["args"]
        else:
            item["endEv"] = ev
            item["endParsed"] = parsed

    out: list[dict] = []
    for cid in order:
        item = calls[cid]
        start_ev = item["startEv"]
        end_ev = item["endEv"]
        first_ev = start_ev or end_ev
        if first_ev is None:
            continue
        target = item["target"] or item["tool"]
        low = target.strip().lower()
        op = ""
        if low in OP_SPECS or low in OP_TO_TOOL:
            op = low
        elif item["tool"].strip().lower() in OP_SPECS:
            op = item["tool"].strip().lower()
        if op:
            title, category, read_only = _op_spec_for(op)
            display_tool = tool_name_for_op(op)
        elif target.lower().startswith("sw_"):
            title, category, read_only = "调用工具", "system", False
            display_tool = target
        else:
            title, category, read_only = "调用工具 %s" % target, "system", False
            display_tool = target

        start_t = str((start_ev or end_ev).get("t") or "")
        start_ts = _parse_ts(start_t)
        end_t = str(end_ev.get("t") or "") if end_ev is not None else ""
        end_ts = _parse_ts(end_t) if end_t else None
        status = "running"
        status_label = "执行中 · 尚未返回"
        summary = "Agent 已发起工具调用"
        if item["args"] and item["args"] != "{}":
            summary += " · 参数 " + str(item["args"])[:180]
        message = ""
        duration = None
        raw = {
            "callId": cid, "tool": item["tool"], "target": target,
            "args": item["args"],
            "start": start_ev.get("raw") if start_ev else None,
            "end": end_ev.get("raw") if end_ev else None,
        }
        if item["endParsed"] is not None:
            parsed = item["endParsed"]
            duration = parsed.get("elapsedMs")
            if parsed.get("ok"):
                status = "ok"
                status_label = STATUS_LABELS["ok"]
                summary = "工具调用完成"
            else:
                status = "failed"
                status_label = STATUS_LABELS["failed"]
                code = str(parsed.get("code") or "")
                message = _brief_text(code)
                summary = "工具调用失败" + (" · " + code if code else "")

        action = {
            "id": "seq:%s" % first_ev.get("seq", ""),
            "seq": first_ev.get("seq"),
            "time": start_t,
            "doc": "",
            "action": op or ("agent:%s" % target),
            "tool": display_tool,
            "title": title,
            "summary": summary,
            "features": [],
            "status": status,
            "statusLabel": status_label,
            "durationMs": duration,
            "category": category,
            "readOnly": read_only,
            "raw": raw,
            "message": message,
            "_source": "agent",
            "_callId": cid,
            "_target": target,
            "_op": op or low,
        }
        start_dev = _event_device(start_ev)
        end_dev = _event_device(end_ev)
        if start_dev:
            action["deviceStart"] = start_dev
        if end_dev:
            action["deviceEnd"] = end_dev
        if end_dev or start_dev:
            action["device"] = end_dev or start_dev
        if start_ts is not None:
            action["_execStart"] = start_ts
            action["_execEnd"] = end_ts if end_ts is not None else start_ts + 300.0
            action["_running"] = status == "running"
        out.append(action)
    return out


def _dedupe_agent_call_actions(actions: list[dict]) -> list[dict]:
    """只要桥/run 日志已经给出了这次动作，就只保留权威动作，不重复。"""
    downstream = [a for a in actions if a.get("_source") in ("sw_op", "sw_event")]
    out: list[dict] = []
    for action in actions:
        if action.get("_source") == "agent":
            target = str(action.get("_target") or "").lower()
            tool = str(action.get("tool") or "").lower()
            start = action.get("_execStart")
            end = action.get("_execEnd")
            duplicate = False
            for src in downstream:
                src_op = str(src.get("_op") or src.get("action") or "").lower()
                src_tool = str(src.get("tool") or "").lower()
                src_start = src.get("_execStart")
                src_end = src.get("_execEnd")
                if src_start is None or src_end is None:
                    ts = _parse_ts(src.get("time"))
                    if ts is None:
                        continue
                    src_start = src_end = ts
                if start is not None and end is not None:
                    if not (src_start <= end + 2.0 and src_end >= start - 2.0):
                        continue
                same = bool(target) and (
                    target == src_op or target == src_tool
                    or (action.get("_op") and action.get("_op") == src_op)
                    or (tool and tool == src_tool)
                )
                if same:
                    duplicate = True
                    break
            if duplicate:
                continue
        out.append(action)
    return out


def _attach_alerts(actions: list[dict], alerts: list[dict]) -> set[str]:
    """把 SolidWorks 提示音/弹窗挂到告警发生时正在执行（或刚结束）的动作上。

    不生成独立告警动作行；找不到执行中的动作时返回未归属的告警集合，由界面单独提示。
    """
    matched: set[str] = set()
    for alert in alerts:
        at = alert.get("ts")
        if at is None:
            continue
        candidates = []
        for idx, action in enumerate(actions):
            start = action.get("_execStart")
            end = action.get("_execEnd")
            if start is None or end is None:
                continue
            # 时间窗：操作执行期间，或操作刚结束后极短时间内触发的系统声音
            if not (start - 0.05 <= at <= end + 0.75):
                continue
            exact = start <= at <= end + 0.05
            op_status = str(action.get("opStatus") or action.get("status") or "")
            failed_or_guarded = op_status in ("failed", "guarded", "rolled_back", "error")
            candidates.append((
                0 if exact else 1,
                0 if failed_or_guarded else 1,
                1 if action.get("buildStep") else 0,  # 失败 build 优先挂到父动作
                1 if action.get("readOnly") else 0,
                abs(at - end),
                action.get("seq") or 0,
                idx,
                action,
            ))
        if not candidates:
            continue
        candidates.sort(key=lambda row: row[:7])
        action = candidates[0][-1]
        action.setdefault("alerts", []).append({k: v for k, v in alert.items() if k != "ts"})
        matched.add(str(alert.get("id") or ""))

    for action in actions:
        alerts_for_action = action.get("alerts") or []
        if not alerts_for_action:
            continue
        op_status = str(action.get("status") or "")
        op_label = str(action.get("statusLabel") or STATUS_LABELS.get(op_status, op_status))
        action["opStatus"] = op_status
        action["opStatusLabel"] = op_label
        action["hasAlert"] = True
        action["alertCount"] = len(alerts_for_action)
        labels: list[str] = []
        for alert in alerts_for_action:
            label = str(alert.get("label") or "告警")
            if label not in labels:
                labels.append(label)
        if len(alerts_for_action) == 1:
            alert_label = "伴随" + labels[0]
        else:
            alert_label = "伴随 %d 次%s" % (
                len(alerts_for_action), "/".join(labels[:2]))
        action["alertLabel"] = alert_label
        action["status"] = "warn"
        action["statusLabel"] = ("%s · %s" % (op_label, alert_label)) if op_label else alert_label
        action["alertSummary"] = "；".join(
            "%s %s" % (str(al.get("time") or "")[11:19], al.get("text") or al.get("label") or "告警")
            for al in alerts_for_action
        )
    return matched


def _translate_core(events: list[dict]) -> tuple[list[dict], list[dict]]:
    events = list(events or [])
    build_windows = _collect_build_windows(events)
    actions: list[dict] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        source = str(ev.get("source") or "")
        if source == "sw_alert":
            continue
        action = translate_event(ev)
        if not action:
            continue
        action["_source"] = source
        _stamp_action_end_device(action, ev)
        if action.get("buildStep"):
            rec = _raw_dict(ev)
            key = (str(rec.get("run") or ""), str(rec.get("t") or "")[:19])
            window = build_windows.get(key)
            if window:
                action["_execStart"], action["_execEnd"] = window
        else:
            rec = _raw_dict(ev)
            _stamp_exec_window(action, rec)
        actions.append(action)

    actions = _dedupe_sw_event_actions(actions)
    actions.extend(_translate_bridge_jobs(events))
    actions.extend(_translate_agent_calls(events))
    actions = _dedupe_bridge_job_actions(actions)
    actions = _dedupe_agent_call_actions(actions)
    _attach_action_devices(actions, events)
    alerts = [_alert_payload(ev) for ev in events
              if isinstance(ev, dict) and str(ev.get("source") or "") == "sw_alert"]
    matched = _attach_alerts(actions, alerts)

    # 只有落在已载入动作时间范围内的告警，才在动作页提示“未对应到工具动作”；
    # 更早的历史告警只留在原始日志里。
    action_times = [t for t in (_parse_ts(a.get("time")) for a in actions) if t is not None]
    unattributed: list[dict] = []
    if action_times:
        lo, hi = min(action_times), max(action_times)
        for alert in alerts:
            if str(alert.get("id") or "") in matched:
                continue
            at = alert.get("ts")
            if at is None or not (lo - 5.0 <= at <= hi + 5.0):
                continue
            unattributed.append({k: v for k, v in alert.items() if k != "ts"})

    actions.sort(key=lambda a: (a.get("time") or "", a.get("seq") or 0))
    return actions, unattributed


def translate_events(events: list[dict]) -> list[dict]:
    """按时间顺序翻译 monitor 事件列表。"""
    actions, _unattributed = _translate_core(events)
    return actions


def translate_events_with_meta(events: list[dict]) -> tuple[list[dict], list[dict]]:
    """翻译动作并返回未归属告警列表，供界面提示使用。"""
    return _translate_core(events)


_SOLIDWORKS_DOC_EXTS = (".sldprt", ".sldasm", ".slddrw")


def _basename(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text.replace("/", "\\").rsplit("\\", 1)[-1].strip()


def _doc_name_from_value(value: Any) -> str:
    name = _basename(value)
    if name.lower().endswith(_SOLIDWORKS_DOC_EXTS):
        return name
    return ""


def _find_doc_name(value: Any, depth: int = 0) -> str:
    if value is None or depth > 4:
        return ""
    if isinstance(value, dict):
        for key in ("doc", "docPath", "document", "part", "title"):
            found = _doc_name_from_value(value.get(key))
            if found:
                return found
        for key in ("args", "res", "end", "submit", "raw", "data", "result"):
            if key in value:
                found = _find_doc_name(value.get(key), depth + 1)
                if found:
                    return found
        return ""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith(("{", "[")):
            try:
                return _find_doc_name(json.loads(text), depth + 1)
            except Exception:  # noqa: BLE001
                return ""
        return ""
    if isinstance(value, list):
        for item in value[:8]:
            found = _find_doc_name(item, depth + 1)
            if found:
                return found
    return ""


def action_doc_name(action: dict) -> str:
    """动作所属零件名（优先 action.doc，其次从 raw 嵌套记录里找）。"""
    if not isinstance(action, dict):
        return ""
    direct = _basename(action.get("doc"))
    if direct:
        return direct
    return _find_doc_name(action.get("raw"))


def filter_actions_for_current_doc(actions: list[dict], current_doc: str) -> list[dict]:
    """只保留当前零件最近一段连续动作；旧零件记录不进入右侧动作流。

    允许当前零件动作之间夹杂没有文档字段的桥接/Agent 动作；遇到明确属于
    其他零件的动作时截断。当前零件还没产生动作、只有尾部未知文档动作时，
    保留尾部未知动作，避免刚打开零件时把已发生的调用全隐藏。
    """
    items = list(actions or [])
    wanted = _basename(current_doc).lower()
    if not wanted or wanted == "未打开零件":
        return []
    docs = [action_doc_name(a).lower() for a in items]
    times = [_parse_ts(a.get("time")) for a in items]
    matches = [idx for idx, name in enumerate(docs) if name == wanted]
    if not matches:
        start = len(items)
        while start > 0 and docs[start - 1] == "":
            start -= 1
        return items[start:] if start < len(items) else []

    def _near(idx_a: int, idx_b: int, limit: float = 120.0) -> bool:
        a, b = times[idx_a], times[idx_b]
        if a is None or b is None:
            return True
        return abs(b - a) <= limit

    anchor = matches[-1]
    start = anchor
    while start > 0:
        prev_doc = docs[start - 1]
        if prev_doc == wanted:
            start -= 1
            continue
        if prev_doc == "" and _near(start - 1, start, 30.0):
            start -= 1
            continue
        break
    end = anchor
    while end + 1 < len(items):
        next_doc = docs[end + 1]
        if next_doc == wanted:
            end += 1
            continue
        if next_doc == "" and _near(end, end + 1):
            end += 1
            continue
        break
    return items[start:end + 1]


def action_feature_names(action: dict) -> list[str]:
    return [str(r.get("name") or "") for r in action.get("features") or [] if r.get("name")]


def action_matches_feature(action: dict, feature_name: str, feature_key: str = "") -> bool:
    wanted = str(feature_name or "").strip().lower()
    if not wanted:
        return False
    for ref in action.get("features") or []:
        if str(ref.get("name") or "").strip().lower() == wanted:
            return True
    return False


def action_display_line(action: dict) -> str:
    """单行动作摘要（用于搜索、调试与导出）。"""
    bits = []
    tool = str(action.get("tool") or "")
    title = str(action.get("title") or "")
    if tool:
        bits.append(tool)
    if title and title != tool:
        bits.append(title)
    refs = action_feature_names(action)
    if refs:
        bits.append("「%s」" % "、".join(refs[:2]))
    if action.get("summary"):
        bits.append(str(action.get("summary")))
    return " · ".join(x for x in bits if x)


PROBLEM_STATUSES = frozenset(("failed", "guarded", "error", "rolled_back", "warn"))


def action_severity(action: dict) -> str:
    """返回动作行的展示等级：error / warn / running / readonly / ok。"""
    if not isinstance(action, dict):
        return "ok"
    # 伴随提示音/弹窗的动作沿用现有黄色告警语义，优先于原始成功/失败状态。
    if action.get("alerts"):
        return "warn"
    status = str(action.get("status") or "").strip().lower()
    op_status = str(action.get("opStatus") or "").strip().lower()
    if status in ("failed", "guarded", "error") or op_status in ("failed", "guarded", "error"):
        return "error"
    if status in ("warn", "rolled_back") or op_status in ("warn", "rolled_back"):
        return "warn"
    if status == "running":
        return "running"
    if action.get("readOnly"):
        return "readonly"
    return "ok"


def action_is_problem(action: dict) -> bool:
    """是否属于错误报告：失败/拦截/回滚/警告，或伴随提示音/弹窗告警。"""
    if not isinstance(action, dict):
        return False
    if action.get("alerts"):
        return True
    status = str(action.get("status") or "").strip().lower()
    op_status = str(action.get("opStatus") or "").strip().lower()
    return status in PROBLEM_STATUSES or op_status in PROBLEM_STATUSES