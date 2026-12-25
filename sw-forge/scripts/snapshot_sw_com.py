# -*- coding: utf-8 -*-
"""sw_com.py 拆分前的 API 静态快照 + 分段行为快照。

两种模式：
  --static  离线核对 sw_com 对外暴露的函数/类签名和常量（不启动 SolidWorks）。
  --live    通过桥 /op 跑固定配方，记录/核对 sw_com 各职责段的行为摘要。

默认只核对；加 --record 才会写基线 JSON。live 模式要求 SolidWorks 已连接。
live 使用 dev_new 创建测试件并在 finally 里 dev_close 清理，不动用户文档。
"""
from __future__ import annotations

import argparse
import ast
import inspect
import json
import math
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE_PY = os.path.join(ROOT, "packages", "core", "py")
DEFAULT_BASELINE = os.path.join(ROOT, "scripts", "sw_com_snapshot_baseline.json")

# 这些常量值受机器/运行期影响，只核对名字/类型，不把值写进基线
_UNSTABLE_CONSTANTS = {
    "SW_EXE", "PROGID", "_com_batch_thread", "_LAST_SELECT_ERROR",
    "_DIAG_CACHE", "_PROCESS_QUERY_LIMITED_INFORMATION",
    "_PROCESS_VM_READ",
}
_SIMPLE_TYPES = (str, int, float, bool, tuple, list, dict, set, type(None))


def _load_sw_com():
    if CORE_PY not in sys.path:
        sys.path.insert(0, CORE_PY)
    import sw_com  # noqa: PLC0415
    return sw_com


def _top_level_names(path):
    """从源码 AST 取顶层定义/赋值名字（只用于 record 时识别原始 sw_com 对外面）。"""
    src = open(path, "r", encoding="utf-8").read()
    tree = ast.parse(src, filename=path)
    funcs, classes, consts = [], [], []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            funcs.append(node.name)
        elif isinstance(node, ast.ClassDef):
            classes.append(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    consts.append(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            consts.append(node.target.id)
    return funcs, classes, consts


def _signature_text(obj):
    try:
        return str(inspect.signature(obj))
    except (TypeError, ValueError):
        return "?"


def _stable_value(value):
    """把 set / dict 规范成顺序稳定的可 JSON 结构（跨进程 repr(set) 顺序不稳）。"""
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda kv: repr(kv[0]))
        return {"__type__": "dict",
                "items": [[_stable_value(k), _stable_value(v)] for k, v in items]}
    if isinstance(value, (set, frozenset)):
        return {"__type__": "set",
                "items": sorted((_stable_value(x) for x in value), key=repr)}
    if isinstance(value, (list, tuple)):
        return {"__type__": type(value).__name__,
                "items": [_stable_value(x) for x in value]}
    return value


def _const_repr(value):
    if isinstance(value, _SIMPLE_TYPES) and len(repr(value)) < 6000 and "0x" not in repr(value):
        try:
            return json.dumps(_stable_value(value), ensure_ascii=False, sort_keys=True)
        except TypeError:
            return None
    return None


def collect_static(sw_com):
    source = getattr(sw_com, "__file__", "") or ""
    # record 时 sw_com.py 还是原始单文件；拆分后核对时只用基线里的名字
    funcs, classes, consts = _top_level_names(source)
    out_funcs = {}
    for name in sorted(dict.fromkeys(funcs)):
        obj = getattr(sw_com, name, None)
        if obj is None:
            raise SystemExit("sw_com 缺少函数：%s" % name)
        out_funcs[name] = {"signature": _signature_text(obj)}
    out_classes = {}
    for name in sorted(dict.fromkeys(classes)):
        obj = getattr(sw_com, name, None)
        if obj is None:
            raise SystemExit("sw_com 缺少类：%s" % name)
        item = {"signature": _signature_text(obj)}
        try:
            item["dataclassFields"] = [
                f.name for f in __import__("dataclasses").fields(obj)
            ]
        except TypeError:
            pass
        out_classes[name] = item
    out_consts = {}
    for name in sorted(dict.fromkeys(consts)):
        if name in out_funcs or name in out_classes:
            continue
        obj = getattr(sw_com, name, None)
        item = {"type": type(obj).__name__}
        if name not in _UNSTABLE_CONSTANTS:
            text = _const_repr(obj)
            if text is not None:
                item["repr"] = text
            else:
                item["stableValue"] = False
        out_consts[name] = item
    return {
        "functionCount": len(out_funcs),
        "classCount": len(out_classes),
        "constantCount": len(out_consts),
        "functions": out_funcs,
        "classes": out_classes,
        "constants": out_consts,
    }


def verify_static(sw_com, base):
    errs = []
    for name, rec in (base.get("functions") or {}).items():
        obj = getattr(sw_com, name, None)
        if obj is None or not callable(obj):
            errs.append("缺少函数 %s" % name)
            continue
        got, want = _signature_text(obj), rec.get("signature")
        if got != want:
            errs.append("%s 签名变了：%s -> %s" % (name, want, got))
    for name, rec in (base.get("classes") or {}).items():
        obj = getattr(sw_com, name, None)
        if obj is None or not isinstance(obj, type):
            errs.append("缺少类 %s" % name)
            continue
        got, want = _signature_text(obj), rec.get("signature")
        if got != want:
            errs.append("%s 类签名变了：%s -> %s" % (name, want, got))
        want_fields = rec.get("dataclassFields")
        if want_fields is not None:
            try:
                got_fields = [f.name for f in __import__("dataclasses").fields(obj)]
            except TypeError:
                got_fields = None
            if got_fields != want_fields:
                errs.append("%s 字段变了：%s -> %s" % (name, want_fields, got_fields))
    for name, rec in (base.get("constants") or {}).items():
        if not hasattr(sw_com, name):
            errs.append("缺少常量 %s" % name)
            continue
        obj = getattr(sw_com, name)
        if type(obj).__name__ != rec.get("type"):
            errs.append("%s 类型变了：%s -> %s" % (name, rec.get("type"), type(obj).__name__))
            continue
        if "repr" in rec and _const_repr(obj) != rec["repr"]:
            errs.append("%s 值变了：%s -> %s" % (name, rec["repr"], _const_repr(obj)))
    return errs


# ---------------------------------------------------------------- live 快照

def invoke_op(port, op, args=None, timeout=900):
    url = "http://127.0.0.1:%d/op" % port
    body = json.dumps({"op": op, "args": args or {}}, ensure_ascii=False).encode("utf-8")
    for _attempt in range(3):
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("pending"):
            job_id = data.get("jobId")
            jurl = "http://127.0.0.1:%d/job?jobId=%s&wait=120" % (port, job_id)
            for _ in range(30):
                with urllib.request.urlopen(jurl, timeout=timeout + 60) as resp:
                    job = json.loads(resp.read().decode("utf-8"))
                inner = job.get("data") or {}
                if inner.get("result"):
                    return inner["result"]
                if inner.get("state") == "error":
                    return job
                time.sleep(1.0)
            return job
        if data.get("ok"):
            return data
        if "BUSY" in str(data.get("code") or ""):
            time.sleep(3.0)
            continue
        return data
    return data


def _round(value, digits=4):
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return str(value)
        return round(value, digits)
    if isinstance(value, list):
        return [_round(v, digits) for v in value]
    if isinstance(value, dict):
        return {k: _round(v, digits) for k, v in value.items()}
    return value


def _measure(port, doc):
    r = invoke_op(port, "inspect", {"doc": doc, "features": True})
    if not r.get("ok"):
        return {"ok": False, "code": r.get("code"), "message": r.get("message")}
    data = r.get("data") or {}
    diag = data.get("geometry_diag") or {}
    feats = data.get("features") or []
    return _round({
        "ok": True,
        "volume_mm3": data.get("volume_mm3"),
        "bbox_size_mm": (data.get("bbox") or {}).get("size_mm"),
        "solidCount": data.get("solidCount"),
        "treeNodeCount": data.get("treeNodeCount"),
        "sketchCount": data.get("sketchCount"),
        "modelingFeatureCount": data.get("modelingFeatureCount"),
        "tail": ["%s[%s]" % (f.get("name"), f.get("type")) for f in feats[-3:]],
        "diag": {
            "ok": diag.get("ok"),
            "body_count": diag.get("body_count"),
            "face_count": diag.get("face_count"),
            "edge_count": diag.get("edge_count"),
            "vertex_count": diag.get("vertex_count"),
            "axisymmetric_likely": diag.get("axisymmetric_likely"),
            "bent_likely": diag.get("bent_likely"),
        },
    })


def run_live(port, force=False):
    st = invoke_op(port, "status", {})
    if not st.get("ok") or (st.get("data") or {}).get("sw") in (None, "未连接"):
        raise SystemExit("SW 未连接，先打开 SolidWorks 再跑 --live。")
    new_args = {"name": "sw_com快照", "purpose": "sw_com 拆分前后分段行为快照"}
    if force:
        new_args.update({"force": True, "why": "sw_com 分段行为快照录制"})
    made = invoke_op(port, "dev_new", new_args)
    if not made.get("ok"):
        raise SystemExit("dev_new 失败：%s %s" % (made.get("code"), made.get("message")))
    doc = made["data"]["path"]
    title = made["data"]["title"]
    card_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(doc))), "cards", title + ".json")
    try:
        os.makedirs(os.path.dirname(card_path), exist_ok=True)
        with open(card_path, "w", encoding="utf-8") as fh:
            json.dump({
                "version": 1,
                "part": os.path.splitext(title)[0],
                "solidCount": 1,
                "features": ["凸台-拉伸1", "切除-拉伸1", "阵列(线性)1", "圆角1", "镜向1"],
                "volumeMm3": 243781.77,
                "volumeTolPct": 2,
                "note": "sw_com 分段行为快照（脚本自动生成，收尾删除）",
            }, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass

    cases = []
    drawing_title = None
    try:
        edge_specs = [
            {"origin_mm": [0, 5, -85], "direction_mm": [0, 0, 1]},
            {"origin_mm": [0, 5, 85], "direction_mm": [0, 0, -1]},
            {"origin_mm": [80, 5, -85], "direction_mm": [0, 0, 1]},
            {"origin_mm": [80, 5, 85], "direction_mm": [0, 0, -1]},
        ]
        steps = [
            ("S1_base", "build", {
                "atomic": True, "steps": [
                    {"op": "sketch", "on": "top", "entities": [
                        {"type": "rectangle", "center": [40, 0], "corner": [80, 80]}]},
                    {"op": "extrude", "depth": 10},
                ]}),
            ("S2_hole", "build", {
                "atomic": True, "steps": [
                    {"op": "sketch", "on": "top", "entities": [
                        {"type": "circle", "center": [40, 0], "radius": 8}]},
                    {"op": "cut", "end": "through_all"},
                ]}),
            ("S3_pattern", "feat_pattern", {
                "kind": "linear", "feature": "切除-拉伸1", "count": 3,
                "spacing_mm": 20, "axis": "z"}),
            ("S4_fillet", "feat_fillet", {"radius_mm": 3, "edges": edge_specs}),
            ("S5_mirror", "feat_mirror", {"about": "right", "force": True}),
        ]
        for cid, op, extra in steps:
            args = dict(extra)
            args["doc"] = doc
            r = invoke_op(port, op, args)
            entry = {"id": cid, "ok": bool(r.get("ok"))}
            if not r.get("ok"):
                entry.update({"code": r.get("code"), "message": r.get("message")})
            entry["measure"] = _measure(port, doc)
            cases.append(entry)
            if not r.get("ok"):
                raise RuntimeError("live 快照步骤失败：%s -> %s" % (cid, entry))

        # 基准/草图读数段：只读或参考几何，不改实体体积
        for cid, op, extra in [
            ("D1_plane", "plane", {"doc": doc, "on": "top", "distance_mm": 20}),
            ("D2_axis", "axis", {"doc": doc}),
            ("D3_sketch_lengths", "sketch_lengths", {"doc": doc}),
            ("R1_ref_geometry", "ref_geometry", {"doc": doc, "action": "status"}),
            ("V1_section_on", "section", {"doc": doc, "on": "front", "reverse": True, "cap": True}),
        ]:
            r = invoke_op(port, op, extra)
            data = r.get("data") or {}
            if cid == "D1_plane":
                summary = {"ok": r.get("ok"), "name": data.get("name"),
                           "axes": _round(data.get("axes"))}
            elif cid == "D2_axis":
                summary = {"ok": r.get("ok"), "name": data.get("name")}
            elif cid == "D3_sketch_lengths":
                summary = {"ok": r.get("ok"), "total_mm": _round(data.get("total_mm")),
                           "sketchCount": len(data.get("sketches") or [])}
            elif cid == "R1_ref_geometry":
                summary = {"ok": r.get("ok"), "toggles": data.get("toggles")}
            else:
                summary = {"ok": r.get("ok")}
            cases.append({"id": cid, "data": summary})
        cases.append({"id": "V1_section_off",
                      "data": {"ok": bool(invoke_op(port, "section",
                                                    {"doc": doc, "remove": True}).get("ok"))}})

        # 属性段
        r = invoke_op(port, "set_props",
                      {"doc": doc, "props": {"sw_com_snapshot": "core-split"}})
        cases.append({"id": "P1_set_props",
                      "data": {"ok": r.get("ok"), "summary": (r.get("data") or {}).get("summary")}})
        r = invoke_op(port, "get_props", {"doc": doc, "names": ["sw_com_snapshot"]})
        props = (r.get("data") or {}).get("props") or []
        cases.append({"id": "P2_get_props",
                      "data": {"ok": r.get("ok"), "count": len(props),
                               "value": props[0].get("value") if props else None}})
        r = invoke_op(port, "set_props", {"doc": doc, "delete": ["sw_com_snapshot"]})
        cases.append({"id": "P3_del_props",
                      "data": {"ok": r.get("ok"), "summary": (r.get("data") or {}).get("summary")}})

        # 工程图段：需要模型先落盘
        r = invoke_op(port, "save", {"doc": doc})
        cases.append({"id": "F1_save", "data": {"ok": r.get("ok")}})
        r = invoke_op(port, "drawing", {
            "model": doc, "views": ["front", "top", "right", "iso"],
            "paper": "a4", "scale": 1.0, "autoAnnotate": False})
        if r.get("ok"):
            data = r.get("data") or {}
            drawing_title = data.get("drawing")
            cases.append({"id": "F2_drawing", "data": _round({
                "ok": True,
                "paperMm": data.get("paperMm"),
                "sheetScale": data.get("sheetScale"),
                "viewCount": len(data.get("views") or []),
                "viewNames": sorted(str(v.get("view") or "") for v in (data.get("views") or [])),
                "viewObjects": sorted(
                    "%s:%s" % (v.get("kind"), v.get("name"))
                    for v in (data.get("viewObjects") or [])),
            })})
        else:
            cases.append({"id": "F2_drawing", "data": {
                "ok": False, "code": r.get("code"), "message": r.get("message")}})

        # 最终读数
        cases.append({"id": "Z_final_measure", "data": _measure(port, doc)})
    finally:
        if drawing_title:
            invoke_op(port, "dev_close", {"doc": drawing_title})
        invoke_op(port, "dev_close", {"doc": doc, "delete": True})
        try:
            os.remove(card_path)
        except OSError:
            pass

    bad = [c for c in cases if not (c.get("data", c).get("ok"))]
    if bad:
        raise SystemExit("live 快照有失败项：" + ", ".join(c.get("id", "?") for c in bad))
    return {"cases": cases}


def compare_live(recorded, current):
    errs = []
    rec_map = {c["id"]: c for c in recorded.get("cases", [])}
    cur_map = {c["id"]: c for c in current.get("cases", [])}
    if set(rec_map) != set(cur_map):
        errs.append("live 用例集合不同：缺 %s / 多 %s" %
                    (sorted(set(rec_map) - set(cur_map)), sorted(set(cur_map) - set(rec_map))))
    for cid in sorted(set(rec_map) & set(cur_map)):
        a, b = rec_map[cid], cur_map[cid]
        diff = _diff(a.get("data"), b.get("data"), "data")
        if diff:
            errs.append("%s: %s" % (cid, "; ".join(diff[:8])))
    return errs


def _diff(a, b, path, tol=0.05):
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            out.append("%s 键不同：%s vs %s" % (path, sorted(set(a) - set(b)), sorted(set(b) - set(a))))
        for k in sorted(set(a) & set(b)):
            out.extend(_diff(a[k], b[k], "%s.%s" % (path, k), tol))
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return ["%s 长度 %d vs %d" % (path, len(a), len(b))]
        for i, (x, y) in enumerate(zip(a, b)):
            out.extend(_diff(x, y, "%s[%d]" % (path, i), tol))
        return out
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        limit = max(tol, abs(float(a)) * 1e-6)
        if abs(float(a) - float(b)) > limit:
            out.append("%s 数值 %s vs %s" % (path, a, b))
        return out
    if a != b:
        out.append("%s 不同：%r vs %r" % (path, a, b))
    return out


def main():
    ap = argparse.ArgumentParser(description="sw_com 拆分 API/行为快照")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--static", action="store_true", help="离线 API 签名/常量快照")
    mode.add_argument("--live", action="store_true", help="通过桥跑分段行为快照")
    ap.add_argument("--record", action="store_true", help="写基线（默认只核对）")
    ap.add_argument("--baseline", default=DEFAULT_BASELINE)
    ap.add_argument("--port", type=int, default=47901)
    ap.add_argument("--force", action="store_true", help="live 建测试件时跳过试验窗口预算")
    args = ap.parse_args()

    baseline = {}
    if os.path.isfile(args.baseline):
        with open(args.baseline, "r", encoding="utf-8") as fh:
            baseline = json.load(fh) or {}

    if args.static:
        sw_com = _load_sw_com()
        current = collect_static(sw_com)
        if args.record:
            baseline.update({"schema": 1, "static": current,
                             "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S")})
            with open(args.baseline, "w", encoding="utf-8") as fh:
                json.dump(baseline, fh, ensure_ascii=False, indent=2)
            print("static 基线已写入 %s（%d 函数 / %d 类 / %d 常量）" % (
                args.baseline, current["functionCount"], current["classCount"],
                current["constantCount"]))
            return 0
        base = baseline.get("static")
        if not base:
            print("基线里没有 static 段，先跑 --static --record", file=sys.stderr)
            return 2
        errs = verify_static(sw_com, base)
        if errs:
            print("FAIL static：%d 项" % len(errs), file=sys.stderr)
            for e in errs[:30]:
                print("  " + e, file=sys.stderr)
            return 1
        print("PASS static：%d 函数 / %d 类 / %d 常量与基线一致" % (
            base.get("functionCount"), base.get("classCount"), base.get("constantCount")))
        return 0

    current = run_live(args.port, force=args.force)
    if args.record:
        baseline.update({"schema": 1, "live": current,
                         "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S")})
        with open(args.baseline, "w", encoding="utf-8") as fh:
            json.dump(baseline, fh, ensure_ascii=False, indent=2)
        print("live 基线已写入 %s（%d 条用例）" % (args.baseline, len(current["cases"])))
        return 0
    base = baseline.get("live")
    if not base:
        print("基线里没有 live 段，先连 SW 跑 --live --record", file=sys.stderr)
        return 2
    errs = compare_live(base, current)
    if errs:
        print("FAIL live：%d 项" % len(errs), file=sys.stderr)
        for e in errs[:30]:
            print("  " + e, file=sys.stderr)
        return 1
    print("PASS live：%d 条分段行为快照与基线一致" % len(current["cases"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())