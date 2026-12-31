# -*- coding: utf-8 -*-
"""reference_check 编排实现（从 ops_reference.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _abs_path, _check_ref_mesh, _check_ref_static, _check_ref_visual, _detect_kind,
        _infer_component, _need, _raise, _safe_id, _sha256, datetime, json, log, os, paths,
        ra, sw_com,):
    """reference_check 主体；依赖由 ops_reference.py 入口注入以保持测试接缝。"""
    raw_target = _need(args, "target")
    if isinstance(raw_target, str):
        raw_target = {"path": raw_target}
    if not isinstance(raw_target, dict) or not raw_target.get("path"):
        raise sw_com.SwError("BAD_REQUEST：target 必须是文件路径或 {path: ...}")
    target_path = _abs_path(raw_target["path"])
    try:
        t_loaded = ra.load_mesh_components(target_path)
    except Exception as exc:  # noqa: BLE001
        _raise(exc)
    target_comp = _infer_component(t_loaded, raw_target.get("component"))
    tgt_tris = target_comp["triangles"]

    raw_refs = args.get("references")
    if raw_refs is None:
        raw_refs = args.get("reference")
    if raw_refs is None:
        raise sw_com.SwError("BAD_REQUEST：reference_check 需要 references（参考文件路径或对象数组）")
    if isinstance(raw_refs, (str, dict)):
        raw_refs = [raw_refs]
    if not isinstance(raw_refs, list) or not raw_refs:
        raise sw_com.SwError("BAD_REQUEST：references 不能为空")

    opts = dict(args.get("options") or {})
    if args.get("stepMm") is not None:
        opts["stepMm"] = args.get("stepMm")
    if args.get("views"):
        opts["views"] = args.get("views")
    if args.get("checks"):
        opts["checks"] = args.get("checks")
    policy = dict(args.get("policy") or {})
    thresholds = policy.get("thresholds") or {}
    if not isinstance(thresholds, dict):
        raise sw_com.SwError("BAD_REQUEST：policy.thresholds 必须是对象（软配置，可省略）")
    policy["thresholds"] = thresholds
    policy["blocking"] = bool(policy.get("blocking", False))

    now = datetime.datetime.now()
    out_dir = args.get("outDir")
    if out_dir:
        out_dir = _abs_path(out_dir)
    elif args.get("writeReport", True):
        out_dir = os.path.join(paths.work_dir(), "ref_check", now.strftime("%Y%m%d-%H%M%S"))
    else:
        out_dir = None
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    report_refs = []
    overall_unverified = []
    for i, raw in enumerate(raw_refs):
        if isinstance(raw, str):
            ref = {"path": raw}
        elif isinstance(raw, dict):
            ref = dict(raw)
        else:
            raise sw_com.SwError("BAD_REQUEST：references[%d] 必须是路径字符串或对象" % i)
        if not ref.get("path"):
            raise sw_com.SwError("BAD_REQUEST：references[%d] 缺少 path" % i)
        ref_path = _abs_path(ref["path"])
        kind = _detect_kind(ref_path, ref.get("kind"))
        ref_id = _safe_id(ref.get("id") or ("r%d_%s" % (i, os.path.splitext(os.path.basename(ref_path))[0])))
        entry = {
            "id": ref_id,
            "kind": kind,
            "path": ref_path,
            "role": ref.get("role") or ("geometry_reference" if kind == "mesh" else "reference"),
            "sha256": _sha256(ref_path) if os.path.isfile(ref_path) else None,
        }
        base = {
            "method": "missing_file", "status": "fail", "quantitative": False,
            "checks": [], "artifacts": [],
            "unverified": [{"method": "input_check", "reason": "参考文件不存在，无法核验", "path": ref_path}],
        }
        if not os.path.isfile(ref_path):
            res = base
        else:
            try:
                if kind == "mesh":
                    ref_for_opts = dict(ref.get("options") or {})
                    ref_for_opts.update(ref)
                    ref_for_opts["id"] = ref_id
                    ref_for_opts.setdefault("views", opts.get("views"))
                    res = _check_ref_mesh(ref_for_opts, tgt_tris, opts, policy, out_dir, i)
                elif kind == "image":
                    res = _check_ref_visual(ref)
                else:
                    res = _check_ref_static(ref, kind)
            except sw_com.SwError:
                raise
            except Exception as exc:  # noqa: BLE001
                log("reference_check ref %s failed: %s" % (ref_id, exc))
                res = {
                    "method": "error", "status": "fail", "quantitative": False,
                    "checks": [], "artifacts": [],
                    "unverified": [{"method": "adapter_error", "reason": "参考项自动处理失败：%s" % exc,
                                    "path": ref_path}],
                }
        entry.update(res)
        for u in entry.get("unverified") or []:
            overall_unverified.append({"referenceId": ref_id, **u})
        report_refs.append(entry)

    all_checks = [c for r in report_refs for c in (r.get("checks") or [])]
    statuses = [c["status"] for c in all_checks]
    ref_statuses = [r["status"] for r in report_refs]
    if "fail" in ref_statuses or "fail" in statuses:
        overall = "fail"
    elif overall_unverified and "pass" in statuses:
        overall = "warn"
    elif overall_unverified and not all_checks:
        overall = "unverified"
    elif "pass" in statuses:
        overall = "pass"
    else:
        overall = "info"
    if overall == "fail" and overall_unverified and policy.get("strict"):
        overall = "fail"

    report = {
        "generatedAt": now.isoformat(timespec="seconds"),
        "tool": "reference_check",
        "target": {
            "path": target_path,
            "format": t_loaded["format"],
            "component": {"index": target_comp["index"], "name": target_comp["name"]},
            "stats": ra.mesh_stats(tgt_tris),
        },
        "references": report_refs,
        "overallStatus": overall,
        "blocking": bool(policy.get("blocking", False)),
        "blocked": bool(policy.get("blocking", False) and overall == "fail"),
        "policy": policy,
        "unverified": overall_unverified,
        "limitations": [
            "网格参考的量化是三角网格投影轮廓/高度场/包围盒对比，不等于 CAD 拓扑或尺寸公差真值；",
            "图片、图纸、文档、CAD 原生参考列为 unverified，需另走视觉/图纸/人工复核；",
            "阈值全部由 policy.thresholds 软配置，未配置时只输出量化证据，不做合格判定。",
        ],
    }

    report_path = None
    if out_dir and args.get("writeReport", True):
        report_path = os.path.join(out_dir, "reference_check.json")
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)

    return {
        "ok": True,
        "outDir": out_dir,
        "reportPath": report_path,
        "overallStatus": overall,
        "blocking": report["blocking"],
        "blocked": report["blocked"],
        "report": report,
    }
