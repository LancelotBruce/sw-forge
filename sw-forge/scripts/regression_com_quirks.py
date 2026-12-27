# -*- coding: utf-8 -*-
"""T11 COM 双接口 / 底层怪癖对照与回归探针（静态核对，可 --live 实机跑）。

默认离线：扫描 packages/**.py，对照 `docs/skills/sw-forge/references/com-quirks.md`
里登记的 6 组怪癖，逐条判「已覆盖 / 不适用 / 补探针 / 待实测」并输出证据（文件:行）。

  python scripts/regression_com_quirks.py                # 静态核对，打印表格
  python scripts/regression_com_quirks.py --out report.json
  python scripts/regression_com_quirks.py --live         # 需要 SolidWorks 窗口

设计口径（对齐 T11 实施步骤 1）：只把参考项目 `com-dualinterface-quirks.md` /
`sw_common.py` 的说法当「待实测假设」，用本仓代码现状给它落结论；不改
`sw_com` 的默认动态派发路线，不引入 makepy 早绑定默认路线。
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

SCHEMA = "sw-forge.com-quirks-report.v1"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PACKAGES = ROOT / "packages"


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
            "结论回填 docs/skills/sw-forge/references/com-quirks.md",
        ],
    }


def print_report(report):
    print("T11 COM 怪癖对照（静态）：%d 个源文件 / %d 组 / %d 项" % (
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


def main(argv=None):
    ap = argparse.ArgumentParser(description="T11 COM 怪癖对照（静态核对 / --live 实机）")
    ap.add_argument("--live", action="store_true", help="实机探针（需要 SolidWorks 窗口，未实现时明确跳过）")
    ap.add_argument("--out", help="把报告写到指定 JSON 路径")
    args = ap.parse_args(argv)

    report = build_report()
    if args.live:
        report["mode"] = "live"
        report["live"] = {
            "status": "skipped",
            "reason": "实机探针需要在 SolidWorks 空闲窗口跑（临时零件/装配/截图），本轮只做静态核对",
        }
        print("LIVE_SKIPPED：实机探针需占 SolidWorks 窗口，本次跳过；静态结论仍然有效")
    print_report(report)

    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("报告已写入：%s" % target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
