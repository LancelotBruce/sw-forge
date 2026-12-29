# -*- coding: utf-8 -*-
"""T11 COM 双接口 / 底层差异对照与回归探针（静态核对，可 --live 实机跑）。

默认离线：扫描 packages/**.py，对照 `docs/skills/sw-forge/references/com-interfaces.md`
里登记的 6 组差异，逐条判「已覆盖 / 不适用 / 补探针 / 待实测」并输出证据（文件:行）。

  python scripts/regression_com_interfaces.py                # 静态核对，打印表格
  python scripts/regression_com_interfaces.py --out report.json
  python scripts/regression_com_interfaces.py --live         # 需要 SolidWorks 窗口

设计口径（对齐 T11 实施步骤 1）：把 `com-interfaces.md` 里的 6 组差异说法
当「待实测假设」，用本仓代码现状给它落结论；不改 `sw_com` 的默认
动态派发路线，不引入 makepy 早绑定默认路线。
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

SCHEMA = "sw-forge.com-interfaces-report.v1"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PACKAGES = ROOT / "packages"
LIVE_CACHE = ROOT.parents[1] / "work" / "logs" / "com_interfaces_report.json"
LIVE_DATA = HERE / "data" / "com_interfaces_live.json"   # 实机结论入库（跟脚本一起走 git，D/装机件都能读到）


def _claim(cid, group, title, symbol, requires, window=40, live=False, na_reason="",
           strict=False):
    """strict=True 只认同窗口内同时出现的组合用法（如 A 取到对象后立刻 B）。"""
    return {
        "id": cid, "group": group, "title": title, "symbol": symbol,
        "requires": requires, "window": window, "live": live, "na_reason": na_reason,
        "strict": strict,
    }


CLAIMS = [
    _claim("arc_signature", "create_arc",
           "CreateArc 用 10 参签名，CreateArc2 在动态派发里不存在",
           r"\.CreateArc\(", [r"CreateArc2", r"10 参|10 个参数|十参"]),
    _claim("arc_add_to_db", "create_arc",
           "AddToDB 关掉推理后端点不再被自动吸附",
           r"\bAddToDB\b", [r"推理"]),
    _claim("extrusion_t0_offset", "extrusion_params",
           "FeatureExtrusion2 的 T0/偏移参数（本仓未暴露则记不适用）",
           r"\bFeatureExtrusion2\b", [r"T0|偏移"],
           na_reason="本仓拉伸走 InsertProtrusion* 系列，未暴露 FeatureExtrusion2"),
    _claim("add_component_units", "add_component",
           "AddComponent5 的 X/Y/Z 是米，不是毫米",
           r"\.AddComponent5\(", [r"米"]),
    _claim("add_component_preload", "add_component",
           "AddComponent5 只对本次会话已加载的文件生效，插入前要静默预载",
           r"\.AddComponent5\(", [r"已加载|_ensure_loaded|先静默载入|先 open"]),
    _claim("add_component_anchor", "add_component",
           "AddComponent5 会按质心自动对齐，anchor=origin 要显式改回请求坐标",
           r"\.AddComponent5\(", [r"质心"]),
    _claim("compose_transform_direction", "add_component",
           "ComposeTransform 行/列向量注释矛盾（本仓若不使用则记不适用）",
           r"\bComposeTransform\b", [r"行向量|列向量"],
           na_reason="本仓旋转走 spatial.Frame / SetTransform，未使用 IMathTransform.ComposeTransform"),
    _claim("feature_by_name_select2", "select_paths",
           "FeatureByName 取到对象后立刻 Select2（注解类特征顶层链看不到时要用）",
           r"\bFeatureByName\(", [r"\.Select2\(|SelectByID2\("], window=12, strict=True),
    _claim("get_part_box_units", "part_box",
           "GetPartBox(True) 返回米，且布局是 min/max 三元组",
           r"GetPartBox\(", [r"GetPartBox\(True\)", r"/ MM|MM", r"min_mm|min/max|minX"]),
    _claim("named_view_names", "view_and_shot",
           "ShowNamedView2 的 Name 要官方名（*Top / *Isometric），ID 与名称可能相反",
           r"ShowNamedView2", [r"\*Top|\*Front|\*Isometric"]),
    _claim("view_scale_reset", "view_and_shot",
           "每次 ShowNamedView2 会把 Scale2 复位，顺序必须「先切视角再设比例」",
           r"Scale2", [r"复位|重置|1\.0"]),
    _claim("annotation_select2_delete", "view_and_shot",
           "导入的显示尺寸选不中：走 IAnnotation.Select2(True,0) + EditDelete",
           r"EditDelete\(", [r"Select2\(", r"Annotation|显示尺寸"]),
]

_STATUS_ORDER = ["补探针", "待实测", "已覆盖", "不适用"]


def _iter_sources():
    for path in sorted(PACKAGES.rglob("*.py")):
        try:
            yield path, path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue


def _window(lines, idx, window):
    lo = max(0, idx - window)
    hi = min(len(lines), idx + window + 1)
    return "\n".join(lines[lo:hi])


def _audit_claim(claim, sources):
    sym = re.compile(claim["symbol"])
    evidence = []
    hit_windows = []
    for path, lines in sources:
        for i, line in enumerate(lines):
            if sym.search(line):
                rel = str(path.relative_to(ROOT)).replace("\\", "/")
                evidence.append({"file": rel, "line": i + 1, "snippet": line.strip()[:160]})
                hit_windows.append(_window(lines, i, claim["window"]))
    if not evidence:
        status = "不适用"
        missing = []
        reason = claim["na_reason"] or "本仓未出现 %s，无需对照" % claim["symbol"]
    else:
        missing = [pat for pat in claim["requires"]
                   if not any(re.search(pat, w) for w in hit_windows)]
        if not missing:
            status = "已覆盖"
            reason = "调用点附近已有对应处理/注释"
        elif not claim["strict"]:
            # 退一步按「同文件旁注」判：注释体量大、常写在函数头或另一调用点上
            file_level = []
            for hit in evidence:
                path = ROOT / hit["file"]
                try:
                    file_level.append(path.read_text(encoding="utf-8", errors="ignore"))
                except OSError:
                    continue
            missing = [pat for pat in claim["requires"]
                       if not any(re.search(pat, text) for text in file_level)]
            if not missing:
                status = "已覆盖"
                reason = "同文件其他位置已有对应处理/注释（非紧邻调用点）"
            else:
                status = "补探针"
                reason = "缺：%s" % "、".join(missing)
        elif claim["live"]:
            status = "待实测"
            reason = "代码未体现，需实机确认"
        else:
            status = "补探针"
            reason = "窗口内没有该组合用法，缺：%s" % "、".join(missing)
    return {
        "id": claim["id"], "group": claim["group"], "title": claim["title"],
        "status": status, "reason": reason, "missing": missing,
        "live": claim["live"], "evidence": evidence[:6],
    }


def build_report():
    sources = list(_iter_sources())
    checks = [_audit_claim(claim, sources) for claim in CLAIMS]
    counts = {key: sum(1 for row in checks if row["status"] == key) for key in _STATUS_ORDER}
    groups = []
    for claim in CLAIMS:
        if claim["group"] not in groups:
            groups.append(claim["group"])
    return {
        "schema_version": SCHEMA,
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "static",
        "packages": str(PACKAGES),
        "fileCount": len(sources),
        "groups": groups,
        "counts": counts,
        "checks": checks,
        "notes": [
            "静态核对只证明代码里有对应处理，不替代实机语义确认",
            "--live 需 SolidWorks 窗口，本轮离线不占用",
            "结论回填 docs/skills/sw-forge/references/com-interfaces.md",
        ],
    }


def print_report(report):
    print("T11 COM 差异对照（静态）：%d 个源文件 / %d 组 / %d 项" % (
        report["fileCount"], len(report["groups"]), len(report["checks"])))
    for group in report["groups"]:
        print("· %s" % group)
        for row in report["checks"]:
            if row["group"] != group:
                continue
            loc = row["evidence"][0]["file"] + ":" + str(row["evidence"][0]["line"]) if row["evidence"] else "—"
            print("   [%s] %s · %s（%s）" % (row["status"], row["id"], row["title"], loc))
            if row["status"] in ("补探针", "待实测"):
                print("        → %s" % row["reason"])
    print("统计：" + " · ".join("%s %d" % (k, v) for k, v in report["counts"].items()))
    if any(row["status"] in ("补探针", "待实测") for row in report["checks"]):
        print("结论：存在未闭环项（补探针/待实测），需补代码或实机确认；已覆盖项无需改动")


BRIDGE = os.environ.get("SW_FORGE_BRIDGE", "http://127.0.0.1:47901")
LIVE_PURPOSE = "T11 探针：注解文件夹里的装饰螺纹线能否 FeatureByName+Select2 选中"


def _bridge(op, args=None, timeout=180):
    """调桥上的一个 op，自动处理 pending（按 jobId 轮询）。"""
    import urllib.request

    body = json.dumps({"op": op, "args": args or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BRIDGE + "/op", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        rep = json.loads(fh.read().decode("utf-8"))
    data = rep.get("data") or {}
    if data.get("busy") and not rep.get("ok"):
        raise RuntimeError("INSTANCE_BUSY：桥上有 op 在跑（jobId=%s）" % data.get("jobId"))
    if data.get("pending"):
        job = data.get("jobId")
        waited = 0
        while waited < timeout:
            url = "%s/job?jobId=%s&wait=10" % (BRIDGE, job)
            with urllib.request.urlopen(url, timeout=timeout) as fh:
                j = json.loads(fh.read().decode("utf-8")).get("data") or {}
            waited += 10
            if j.get("done"):
                rep = j.get("result") or {"ok": False, "code": "JOB_NO_RESULT"}
                break
        else:
            raise RuntimeError("JOB_TIMEOUT：%s 未在 %ss 内完成" % (job, timeout))
    return rep


def _com_get(obj, name):
    """动态派发下无参方法在取值时就已完成调用（GetTitle/FirstFeature/GetNextFeature/
    GetTypeName2/Name 都是这样），再补一次 () 会撞「找不到成员」。这里只取值、不调用。"""
    return getattr(obj, name)


def _live_selection_probe(title, feature_name):
    """独立进程直连 COM，只做读/选中动作：FeatureByName → Select2 → 数选择集 → 清空。

    这一步必须落在 COM 层，走 op 看不到 Select2 的返回值语义。
    """
    try:
        import win32com.client
    except ImportError as exc:  # pragma: no cover
        return {"ok": False, "code": "PYWIN32_MISSING", "message": str(exc)}

    sw = win32com.client.GetActiveObject("SldWorks.Application")
    model = sw.ActiveDoc
    if model is None:
        return {"ok": False, "code": "NO_ACTIVE_DOC", "message": "SolidWorks 没有活动文档"}
    cur_title = str(_com_get(model, "GetTitle") or "")
    out = {"ok": True, "activeTitle": cur_title,
           "titleMatches": cur_title.split(".")[0].lower() == str(title).split(".")[0].lower()}
    if not out["titleMatches"]:
        out["ok"] = False
        out["code"] = "ACTIVE_DOC_MISMATCH"
        out["message"] = "活动文档不是预期零件，先切到该文档再探针"
        return out

    # 1) 顶层 FirstFeature → GetNextFeature 链里有没有它（预期：看不到）
    top = []
    feat = _com_get(model, "FirstFeature")
    guard = 0
    while feat is not None and guard < 600:
        guard += 1
        try:
            nm = str(_com_get(feat, "Name") or "")
            tp = str(_com_get(feat, "GetTypeName2") or "")
        except Exception as exc:  # noqa: BLE001
            nm, tp = "", "ERR:%s" % exc
        top.append({"name": nm, "type": tp})
        feat = _com_get(feat, "GetNextFeature")
    out["topChainCount"] = len(top)
    out["topChainHasTarget"] = any(row["name"] == feature_name for row in top)

    # 2) FeatureByName 能不能取到对象
    target = model.FeatureByName(feature_name)
    out["featureByNameFound"] = target is not None
    if target is None:
        out["conclusion"] = "FeatureByName 取不到该注解特征"
        model.ClearSelection2(True)
        return out
    try:
        out["targetType"] = str(_com_get(target, "GetTypeName2") or "")
    except Exception as exc:  # noqa: BLE001
        out["targetType"] = "ERR:%s" % exc

    # 3) Select2 选中 + 选择集计数（type=swSelNOTHING/append=False）
    model.ClearSelection2(True)
    try:
        out["select2Ret"] = bool(target.Select2(False, 0))
    except Exception as exc:  # noqa: BLE001
        out["select2Ret"] = None
        out["select2Error"] = str(exc)
    try:
        mgr = model.SelectionManager
        out["selectionCountAfterSelect2"] = int(mgr.GetSelectedObjectCount2(-1))
    except Exception as exc:  # noqa: BLE001
        out["selectionCountAfterSelect2"] = None
        out["selectionCountError"] = str(exc)

    # 4) 清空后应为 0，不留选中态
    try:
        model.ClearSelection2(True)
        out["selectionCountAfterClear"] = int(model.SelectionManager.GetSelectedObjectCount2(-1))
    except Exception as exc:  # noqa: BLE001
        out["selectionCountAfterClear"] = None
        out["clearError"] = str(exc)
    return out


def run_live(feature_name="装饰螺纹线1"):
    """实机探针：临时件上造一个装饰螺纹线，再验 FeatureByName + Select2 的语义。

    临时件走 dev_new（受试验预算闸），工作目录由桥决定；结束一律 close，断言无残留。
    """
    live = {"status": "running", "purpose": LIVE_PURPOSE, "doc": None, "steps": []}
    doc = None
    try:
        _bridge("journal_mark", {"note": "T11 --live 探针开工"})
        rep = _bridge("dev_new", {"name": "COM注解选中", "purpose": LIVE_PURPOSE})
        live["steps"].append({"op": "dev_new", "ok": rep.get("ok"), "data": rep.get("data")})
        if not rep.get("ok"):
            live.update(status="failed", code=rep.get("code"), message=rep.get("message"))
            return live
        _dev = rep.get("data") or {}
        doc = _dev.get("title") or _dev.get("name")
        live["doc"] = doc
        live["docName"] = _dev.get("name")
        live["docPath"] = _dev.get("path")
        if not doc:
            live.update(status="failed", code="NO_DOC_NAME",
                        message="dev_new 没回文档名，无法继续")
            return live

        steps = [
            {"op": "sketch", "on": "front",
             "entities": [{"type": "circle", "center": [0, 0], "radius": 6}]},
            {"op": "extrude", "depth": 20},
        ]
        rep = _bridge("build", {"doc": doc, "steps": steps, "atomic": True})
        live["steps"].append({"op": "build", "ok": rep.get("ok"), "code": rep.get("code"),
                              "data": (rep.get("data") or {})})
        if not rep.get("ok"):
            live.update(status="failed", code=rep.get("code"), message=rep.get("message"))
            return live

        # Ø12 圆柱顶面边（r=6, z=20）上加 M12 装饰螺纹线
        rep = _bridge("cosmetic_thread", {"doc": doc, "edge_point_mm": [6, 0, 20],
                                          "size": "M12x1.75", "standard": "GB",
                                          "end_type": "through"})
        live["steps"].append({"op": "cosmetic_thread", "ok": rep.get("ok"),
                              "code": rep.get("code"), "data": (rep.get("data") or {})})
        if not rep.get("ok"):
            live.update(status="failed", code=rep.get("code"), message=rep.get("message"),
                        hint="造不出装饰螺纹线，探针无对象可测")
            return live
        created = (rep.get("data") or {}).get("name") or feature_name
        live["feature"] = created

        probe = _live_selection_probe(doc, created)
        live["probe"] = probe
        live["steps"].append({"op": "inspect",
                              "ok": True,
                              "data": _bridge("inspect", {"doc": doc, "features": True}
                                              ).get("data")})
        live["status"] = "done" if probe.get("ok") else "failed"
        if not probe.get("ok"):
            live["code"] = probe.get("code")
            live["message"] = probe.get("message")
        return live
    except Exception as exc:  # noqa: BLE001
        import traceback
        live.update(status="failed", code="LIVE_EXCEPTION", message=str(exc),
                    traceback=traceback.format_exc()[-1500:])
        return live
    finally:
        if doc:
            try:
                close_rep = _bridge("close", {"doc": doc, "save": False})
                live["close"] = {"ok": close_rep.get("ok"), "code": close_rep.get("code")}
            except Exception as exc:  # noqa: BLE001
                live["close"] = {"ok": False, "code": "CLOSE_EXCEPTION", "message": str(exc)}
        try:
            _bridge("journal_mark", {"note": "T11 --live 探针收尾：%s" % live.get("status")})
        except Exception:  # noqa: BLE001
            pass


def verdict_from_live(live):
    """把探针结果翻成这一项的结论（只按实测说，不推测）。"""
    probe = live.get("probe") or {}
    if live.get("status") != "done" or not probe.get("ok"):
        return None
    found = probe.get("featureByNameFound")
    select_ret = probe.get("select2Ret")
    cnt = probe.get("selectionCountAfterSelect2")
    cleared = probe.get("selectionCountAfterClear")
    in_top = probe.get("topChainHasTarget")
    if found and select_ret and cnt == 1 and cleared == 0:
        head = "FeatureByName 取到「%s」后 Select2 回 True，选择集 1→0 可清" % live.get("feature")
        tail = ("；顶层链确不含该注解特征（%s 项里找不到）" % probe.get("topChainCount")
                if not in_top else "；但顶层链里也出现了同名项")
        return {"status": "已覆盖", "summary": head + tail,
                "advice": "注解特征可以按名取出并选中，需要「树里选中」的场景直接用 FeatureByName+Select2"}
    if found and not select_ret:
        return {"status": "补探针",
                "summary": "FeatureByName 能取到，但 Select2 回 False/None，选中路径不通",
                "advice": "改用 SelectByID2 或先激活文档窗口再选"}
    return {"status": "补探针", "summary": "探针未得到可用结论，见 probe/close 字段"}


def _load_live_verdict():
    """找上次 --live 的实机结论：先读脚本旁的 data 文件（随 git / 运行副本走），再回落到 work\\logs 报告。"""
    for src in (LIVE_DATA, LIVE_CACHE):
        if not src.exists():
            continue
        try:
            cached = json.loads(src.read_text(encoding="utf-8"))
        except Exception:
            continue
        verdict = cached.get("liveVerdict") or cached.get("verdict")
        if verdict and verdict.get("status") == "已覆盖":
            return verdict, src
    return None, None


def apply_cached_live(report):
    """静态模式：若历史上跑过 --live，把它的实机结论并进来，避免静态跑与文档口径打架。"""
    verdict, src = _load_live_verdict()
    if not verdict:
        return None
    hit = None
    for row in report["checks"]:
        if row["id"] == "feature_by_name_select2":
            row["status"] = "已覆盖"
            row["reason"] = "实机 --live（缓存 %s）：%s" % (verdict.get("at") or "?", verdict.get("summary"))
            row["live"] = True
            hit = row
    if not hit:
        return None
    report["counts"] = {key: sum(1 for row in report["checks"] if row["status"] == key)
                        for key in _STATUS_ORDER}
    report["liveCache"] = {"path": str(src), "at": verdict.get("at"),
                           "summary": verdict.get("summary")}
    return "已合并历史 --live 结论（%s，来源 %s）：select_paths → 已覆盖" % (
        verdict.get("at") or "?", src.name)


def main(argv=None):
    ap = argparse.ArgumentParser(description="T11 COM 差异对照（静态核对 / --live 实机）")
    ap.add_argument("--live", action="store_true", help="实机探针：临时件造装饰螺纹线再验 FeatureByName+Select2")
    ap.add_argument("--out", help="把报告写到指定 JSON 路径")
    args = ap.parse_args(argv)

    report = build_report()
    if args.live:
        report["mode"] = "live"
        live = run_live()
        report["live"] = live
        verdict = verdict_from_live(live)
        if verdict:
            verdict["at"] = time.strftime("%Y-%m-%d %H:%M")
            report["liveVerdict"] = verdict
            for row in report["checks"]:
                if row["id"] == "feature_by_name_select2":
                    row["status"] = verdict["status"]
                    row["reason"] = "实机 %s：%s" % (time.strftime("%Y-%m-%d"), verdict["summary"])
                    row["live"] = True
            counts = {key: sum(1 for row in report["checks"] if row["status"] == key)
                      for key in _STATUS_ORDER}
            report["counts"] = counts
            try:
                LIVE_DATA.parent.mkdir(parents=True, exist_ok=True)
                probe = (live.get("probe") or {})
                LIVE_DATA.write_text(json.dumps({
                    "schema": "sw-forge.com-interfaces-live.v1",
                    "claim": "feature_by_name_select2",
                    "at": verdict["at"],
                    "verdict": verdict,
                    "probe": {k: probe.get(k) for k in (
                        "topChainCount", "topChainHasTarget", "featureByNameFound",
                        "targetType", "select2Ret", "selectionCountAfterSelect2",
                        "selectionCountAfterClear")},
                    "feature": live.get("feature"),
                    "docName": live.get("docName"),
                    "solidworks": live.get("version") or "",
                }, ensure_ascii=False, indent=2), encoding="utf-8")
                print("实机结论已写入：%s" % LIVE_DATA)
            except Exception as exc:
                print("实机结论写盘失败（不影响本次结论）：%s" % exc)
            print("LIVE 探针：%s" % verdict["summary"])
            print("改写对照项 select_paths → %s" % verdict["status"])
        else:
            print("LIVE 未闭环：status=%s code=%s %s" % (
                live.get("status"), live.get("code"), live.get("message")))
    else:
        merged = apply_cached_live(report)
        if merged:
            print(merged)
    print_report(report)

    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("报告已写入：%s" % target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
