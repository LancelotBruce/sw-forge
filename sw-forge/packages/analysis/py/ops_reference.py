# -*- coding: utf-8 -*-
"""
通用参考核验 reference_check（纯离线分析 op，不依赖 SolidWorks COM）。

设计口径（与经验记录一致）：
  - 输入是“目标 + 参考集合”，参考不是写死某一种文件：网格（STL/3MF）、
    图片/截图、工程图/PDF/DXF、CAD 文件、文档都可放进 references。
  - 网格参考 → 自动量化：三视图轮廓 IoU、高度场差值、包围盒尺寸差，
    并输出差异三联图（参考 / 当前 / 差异）。
  - 图片、图纸、文档、CAD 原生文件 → 不假装自动判定，登记为 unverified
    并写明复核方式（visual_review / drawing_review / manual 等），
    由人/视觉模型补完。
  - 规则保持软配置：默认只出量化证据（status=info），不阻断；只有调用方
    在 policy.thresholds 中显式给出阈值时才判 pass/fail，blocking 也只是
    报告字段，不在这里擅自中断建模流程。
  - 对象信息（零件名、槽数、材料等）全部来自输入，代码里不写死。
"""

import datetime
import hashlib
import json
import os
import re
import time

import sw_com
from sw_forge_runtime import _abs_path, _need, log
import paths
import ref_analysis as ra
import reference_check_impl


_KIND_BY_EXT = {
    ".stl": "mesh", ".stla": "mesh", ".stlb": "mesh", ".3mf": "mesh",
    ".obj": "mesh", ".ply": "mesh", ".off": "mesh", ".glb": "mesh", ".gltf": "mesh",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".bmp": "image", ".gif": "image",
    ".pdf": "drawing", ".dxf": "drawing", ".dwg": "drawing", ".svg": "drawing",
    ".md": "document", ".txt": "document", ".json": "document", ".csv": "document", ".docx": "document", ".xlsx": "document",
    ".sldprt": "cad", ".sldasm": "cad", ".slddrw": "cad",
    ".step": "cad", ".stp": "cad", ".igs": "cad", ".iges": "cad", ".x_t": "cad", ".x_b": "cad",
}


def _raise(exc):
    msg = str(exc)
    if "不存在" in msg or "打不开" in msg:
        raise sw_com.SwError("FILE_NOT_FOUND：%s" % msg)
    raise sw_com.SwError("BAD_REQUEST：%s" % msg)


def _sha256(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:  # noqa: BLE001
        return None


def _detect_kind(path, explicit=None):
    if explicit:
        return str(explicit).strip().lower()
    return _KIND_BY_EXT.get(os.path.splitext(path)[1].lower(), "unknown")


def _safe_id(text):
    s = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", str(text or "")).strip("_")
    return s[:60] or "ref"


def _infer_component(loaded, selector):
    """选目标组件：只有 1 个组件时不要求 selector；多组件未指定则报错并列出候选。"""
    comps = loaded["components"]
    if selector in (None, "", "all"):
        if len(comps) == 1:
            return comps[0]
        names = "; ".join("%d:%s" % (c["index"], c["name"]) for c in comps)
        raise sw_com.SwError("BAD_REQUEST：目标文件含 %d 个组件，请用 target.component 指定（可选：%s）" %
                             (len(comps), names))
    picked = ra.select_components(loaded, selector)
    if len(picked) != 1:
        raise sw_com.SwError("BAD_REQUEST：target.component 应命中 1 个组件，实际 %d 个" % len(picked))
    return picked[0]


# ------------------------------------------------------------ 参考项处理

def _check_ref_mesh(ref_entry, target_tris, opts, policy, out_dir, idx):
    path = ref_entry["path"]
    loaded = ra.load_mesh_components(path)
    thresholds = policy.get("thresholds") or {}
    iou_min = thresholds.get("iouMin", thresholds.get("iou_min"))
    h_max = thresholds.get("heightP95MaxMm", thresholds.get("height_p95_max_mm"))
    bbox_max = thresholds.get("bboxDeltaMaxMm", thresholds.get("bbox_delta_max_mm"))
    views = ref_entry.get("views") or opts.get("views") or ["top", "front", "right"]
    checks = ref_entry.get("checks") or opts.get("checks") or ["silhouette", "height", "bbox"]
    diff_png = os.path.join(out_dir, "ref_%s_diff.png" % _safe_id(ref_entry["id"])) if out_dir else None
    res = ra.compare_target_to_components(
        target_tris, loaded, selector=ref_entry.get("component"),
        views=views, checks=checks,
        step_mm=ref_entry.get("stepMm", opts.get("stepMm")),
        align=ref_entry.get("align") or opts.get("align") or "bbox_center",
        height_view=ref_entry.get("heightView") or opts.get("heightView") or "top",
        height_tol_mm=float(ref_entry.get("heightTolMm", opts.get("heightTolMm", 0.3))),
        out_png=diff_png, max_components=int(opts.get("maxComponents") or 16))
    metrics = res["metrics"]
    check_items = []
    sil_keys = [k for k in metrics if k.startswith("silhouette_")]
    if "silhouette" in checks:
        for k in sil_keys:
            met = metrics[k]
            value = met["iou"]
            status = "info"
            if iou_min is not None:
                status = "pass" if value >= float(iou_min) else "fail"
            check_items.append({
                "id": k, "category": "silhouette", "method": "offline_projection_raster_iou",
                "metric": "iou", "value": value, "threshold": iou_min,
                "higherIsBetter": True, "status": status,
                "detail": {
                    "view": met["view"], "missingAreaMm2": met["missingAreaMm2"],
                    "extraAreaMm2": met["extraAreaMm2"], "refAreaMm2": met["refAreaMm2"],
                    "targetAreaMm2": met["targetAreaMm2"],
                },
                "evidence": diff_png,
            })
    h_keys = [k for k in metrics if k.startswith("height_")]
    if "height" in checks:
        for k in h_keys:
            met = metrics[k]
            value = met.get("p95AbsDzMm")
            status = "info"
            if h_max is not None and value is not None:
                status = "pass" if value <= float(h_max) else "fail"
            check_items.append({
                "id": k, "category": "height", "method": "offline_projection_heightfield",
                "metric": "p95AbsDzMm", "value": value, "threshold": h_max,
                "higherIsBetter": False, "status": status,
                "detail": met, "evidence": diff_png,
            })
    if "bbox" in checks:
        met = metrics["bbox"]
        value = met["maxDeltaSizeMm"]
        status = "info"
        if bbox_max is not None:
            status = "pass" if value <= float(bbox_max) else "fail"
        check_items.append({
            "id": "bbox", "category": "bbox", "method": "mesh_bbox",
            "metric": "maxDeltaSizeMm", "value": value, "threshold": bbox_max,
            "higherIsBetter": False, "status": status, "detail": met, "evidence": None,
        })
    statuses = [c["status"] for c in check_items]
    if "fail" in statuses:
        status = "fail"
    elif "pass" in statuses:
        status = "pass"
    else:
        status = "info"
    return {
        "method": "offline_mesh_compare",
        "status": status,
        "quantitative": True,
        "bestComponent": {"index": res["bestIndex"], "name": res["bestName"], "score": res["bestScore"]},
        "components": res["components"],
        "metrics": metrics,
        "checks": check_items,
        "artifacts": res["artifacts"],
        "unverified": [],
    }


def _check_ref_visual(ref_entry):
    path = ref_entry["path"]
    info = {"method": "visual_review", "status": "unverified", "quantitative": False,
            "checks": [], "artifacts": [], "unverified": []}
    try:
        from PIL import Image
        with Image.open(path) as im:
            info["evidence"] = {"width": im.width, "height": im.height, "format": im.format}
    except Exception as exc:  # noqa: BLE001
        info["evidence"] = {"error": str(exc)}
    info["unverified"].append({
        "method": "visual_review",
        "reason": "图片/截图参考不做伪量化结论；需用同视角标准渲染图（可先用 mesh_views 渲染目标）并排对照或交视觉模型复核。",
        "path": path,
        "options": ref_entry.get("options") or {},
    })
    return info


def _check_ref_static(ref_entry, kind):
    path = ref_entry["path"]
    reasons = {
        "drawing": "工程图/矢量图纸需先抽取尺寸、三视图或转为可比较的参考视图，当前工具只登记参考并提醒人工复核。",
        "document": "文档/需求类参考需逐条映射为检查项，当前工具不做自动判定，列为待人工核验。",
        "cad": "CAD 原生/STEP/IGES 文件未在离线几何内核中解析；可先在 SolidWorks 中导出 STL（或截图/三视图）后再交给本工具自动对比。",
        "unknown": "未知文件类型，仅登记为参考，未自动核验。",
    }
    method = {"drawing": "drawing_review", "document": "manual_requirement_mapping",
              "cad": "export_then_compare", "unknown": "manual_review"}.get(kind, "manual_review")
    return {
        "method": method,
        "status": "unverified",
        "quantitative": False,
        "checks": [],
        "artifacts": [],
        "unverified": [{
            "method": method,
            "reason": reasons.get(kind, reasons["unknown"]),
            "path": path,
            "sizeBytes": os.path.getsize(path) if os.path.isfile(path) else None,
        }],
    }


# ------------------------------------------------------------ op

def reference_check(args):
    """通用参考核验：目标（网格）× 参考集（网格/图片/图纸/文档/CAD）→ 报告。"""
    return reference_check_impl.run(
        args,
        _abs_path=_abs_path,
        _check_ref_mesh=_check_ref_mesh,
        _check_ref_static=_check_ref_static,
        _check_ref_visual=_check_ref_visual,
        _detect_kind=_detect_kind,
        _infer_component=_infer_component,
        _need=_need,
        _raise=_raise,
        _safe_id=_safe_id,
        _sha256=_sha256,
        datetime=datetime,
        json=json,
        log=log,
        os=os,
        paths=paths,
        ra=ra,
        sw_com=sw_com,
    )
    # 2027-01-01 已进行优化 fp=3cb69dc8 impl=packages/analysis/py/reference_check_impl.py=d5ede05d deps=fa5e30ab


OPS = {
    "reference_check": reference_check,
}