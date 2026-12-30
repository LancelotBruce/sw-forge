# -*- coding: utf-8 -*-
"""Golden Workflow 数值门：把"这批路径应该算出什么数"变成可核对的机器事实。

为什么需要它
------------
现有 `regression_*.py` 把期望值写在 `assert` 里——能红，但**期望值散落在 133 个
脚本里**，没人能一眼看出"整个项目对同一个作业期望的数是多少、上次是多少、这次
差多少"。参考项目 `solidworks-automation-skill` 的做法（2026-12-31 实盘核对）是
把场景清单放 `golden-workflows.yaml`、把读数放 `tests/evals/baseline.json`，并由
`test_eval_baseline.py:34-40` 那条"计数必须与源数据一致：不允许在测试里写死数字"
来锁住基线与源数据不脱节。本脚本只学这三件：

1. **场景清单是唯一真源**：`data/golden_workflows.json` 里的每条 workflow 自带
   `expect`（可核对的数值），门从此表**现算**场景数与期望，不写死任何计数。
2. **方向性比较**：名义组比 `target_first_pass_rate`，鲁棒组比
   `min_robustness_accuracy`，安全组要求 `escaped_false_completion_rate == 0`。
3. **不许静默通过**：期望被拦下的现场若没抛错，记 `escaped`（假成功泄漏），
   这是唯一一个"必须等于 0"的硬指标。

与既有三道门的分工
------------------
* `regression_fake_consolidation.py`：替身有没有被收敛（接线集合 / 动态替身类）。
* `regression_suite.py`：脚本跑不跑得过（进程级全绿）。
* 本脚本：**同一批路径算出来的数对不对、和上次比有没有退化**（数值级）。

判据只认两类事实：
* `nominal`：op 应当成功，返回的数值命中 `expect`（浮点按 `tolerance` 比）。
* `robustness`：op 应当被拦下，抛 `expect_error` 指定错误码，且事后状态零残留。

用法：
    python.exe scripts\\regression_golden_workflow_gate.py            # 判门
    python.exe scripts\\regression_golden_workflow_gate.py --report   # 逐条打印实际值
    python.exe scripts\\regression_golden_workflow_gate.py --json     # 机器可读
    python.exe scripts\\regression_golden_workflow_gate.py --selftest # 证明"该红时真红"
"""

from __future__ import annotations

import copy
import json
import os
import struct
import sys
import tempfile
import types
from typing import Any, Callable, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for rel in (HERE, os.path.join(ROOT, "packages", "core", "py"),
            os.path.join(ROOT, "packages", "feature", "py")):
    if rel not in sys.path:
        sys.path.insert(0, rel)

import forge_fakes as fakes  # noqa: E402

# ops_feature 顶部 `from sw_forge_runtime import _sw, ...`：那是连 COM 的 bash 运行时，
# 离线跑要让 `_sw(args)` 直接回 args["doc"]。这个别名必须**在 import ops_feature 之前**
# 装好（各回归脚本都各自装了同一份，这里自装一份，不 import 别的回归脚本取夹具）。
if "sw_forge_runtime" not in sys.modules:
    _rt = types.ModuleType("sw_forge_runtime")
    _rt._sw = lambda args: args.get("doc")
    _rt._target_doc = lambda sw, args: sw
    _rt._need = lambda args, key: args.get(key)
    _rt._abs_path = lambda p: p
    _rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = _rt

WORKFLOWS_PATH = os.path.join(HERE, "data", "golden_workflows.json")
BASELINE_PATH = os.path.join(HERE, "data", "golden_baseline.json")
SCHEMA_WORKFLOWS = "sw-forge.golden-workflows/1"
SCHEMA_BASELINE = "sw-forge.golden-baseline/1"

# 门用的模块名 → 该模块的 OPS 表（op 名 → 可调用）。op 必须真在 OPS 里注册，
# 不允许拿 `getattr(module, name)` 绕过——那等于给"调用一个没进网关的函数"开后门。
MODULES = {"feature": "ops_feature", "measure": "ops_measure"}

BOX_40x20x10 = (0.0, 0.0, 0.0, 40.0, 20.0, 10.0)


# ---------------------------------------------------------------- 夹具

def _parallel_edges_doc():
    """两条沿 +x 的平行直边（y=0 内棱 / y=4 外棱），每条 10mm。"""
    body = fakes.Body(
        edges=[
            fakes.Edge(index=0, label="inner", length_mm=10.0,
                       start_mm=(0, 0, 0), end_mm=(10, 0, 0), adjacent_faces=[]),
            fakes.Edge(index=1, label="outer", length_mm=10.0,
                       start_mm=(0, 4, 0), end_mm=(10, 4, 0), adjacent_faces=[]),
        ],
        is_solid=True, box_mm=BOX_40x20x10,
    )
    return fakes.Doc(kind="part", title="gw_parallel", bodies=[body], box_mm=BOX_40x20x10)


def _long_edge_doc():
    """一条 65mm 长直边：射线能命中，但 min/max_len_mm 应当把它挡住。"""
    body = fakes.Body(
        edges=[fakes.Edge(index=0, label="long", length_mm=65.0,
                          start_mm=(0, -5, 0), end_mm=(0, 60, 0), adjacent_faces=[])],
        is_solid=True, box_mm=BOX_40x20x10,
    )
    return fakes.Doc(kind="part", title="gw_long", bodies=[body], box_mm=BOX_40x20x10)


FIXTURES: Dict[str, Callable[[Dict[str, Any]], Any]] = {
    "box_40x20x10": lambda ctx: fakes.Doc(
        kind="part", title="gw_box", bodies=[fakes.box_body(BOX_40x20x10)],
        box_mm=BOX_40x20x10),
    "parallel_edges": lambda ctx: _parallel_edges_doc(),
    "long_edge": lambda ctx: _long_edge_doc(),
    "stl_cube": lambda ctx: ctx["stl_cube"],
    "none": lambda ctx: None,
}


# ---------------------------------------------------------------- STL 夹具（自写）

def _write_binary_stl(path: str, tris: List[List[tuple]]) -> None:
    """写二进制 STL。格式是死的（80 字节头 + 4 字节计数 + 每条 50 字节），
    所以这里自写一份，不去 import 别的回归脚本——回归脚本之间互相 import
    取夹具正是上一轮收编要消掉的东西。"""
    with open(path, "wb") as fh:
        fh.write(b"\0" * 80)
        fh.write(struct.pack("<I", len(tris)))
        for tri in tris:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for p in tri:
                fh.write(struct.pack("<3f", float(p[0]), float(p[1]), float(p[2])))
            fh.write(struct.pack("<H", 0))


def _box_tris(size_x=20.0, size_y=20.0, size_z=10.0) -> List[List[tuple]]:
    """20×20×10 立方体的 12 个三角形（体积 4000 mm³、表面积 1600 mm²）。"""
    x, y, z = size_x, size_y, size_z
    quads = [
        [((0, 0, 0), (x, 0, 0), (x, y, 0)), ((0, 0, 0), (x, y, 0), (0, y, 0))],
        [((0, 0, z), (x, y, z), (x, 0, z)), ((0, 0, z), (0, y, z), (x, y, z))],
        [((0, 0, 0), (0, y, 0), (0, y, z)), ((0, 0, 0), (0, y, z), (0, 0, z))],
        [((x, 0, 0), (x, 0, z), (x, y, z)), ((x, 0, 0), (x, y, z), (x, y, 0))],
        [((0, 0, 0), (0, 0, z), (x, 0, z)), ((0, 0, 0), (x, 0, z), (x, 0, 0))],
        [((0, y, 0), (x, y, 0), (x, y, z)), ((0, y, 0), (x, y, z), (0, y, z))],
    ]
    return [tri for pair in quads for tri in pair]


def build_context(tmpdir: Optional[str] = None) -> Dict[str, Any]:
    """准备一次运行需要的素材（STL 落在临时目录，跑完即删）。"""
    tmp = tmpdir or tempfile.mkdtemp(prefix="sw-forge-gw-")
    cube = os.path.join(tmp, "cube_20x20x10.stl")
    _write_binary_stl(cube, _box_tris())
    return {"tmpdir": tmp, "stl_cube": cube}


# ---------------------------------------------------------------- 取值与比较

def _metric(doc: Any, key: str, result: Any = None) -> Any:
    """`__` 开头的键不是返回字段，而是现场取的计数或长度。"""
    if key.startswith("__len:"):
        field = key.split(":", 1)[1]
        if not isinstance(result, dict) or field not in result:
            raise RuntimeError("返回里没有可数长度的字段 %s" % field)
        return len(result[field])
    if doc is None:
        raise RuntimeError("这个 workflow 没有文档，取不到 %s" % key)
    if key == "__featureCount":
        return doc.FeatureManager.GetFeatureCount(True)
    if key == "__selectionCount":
        # 真实接口是 GetSelectedObjectCount2(mark)，-1 = 全部标记；用它作"状态零残留"探针。
        return doc.SelectionManager.GetSelectedObjectCount2(-1)
    if key.startswith("__featureCalls:"):
        return doc.calls.count(key.split(":", 1)[1])
    raise RuntimeError("未知的 __ 计数键 %s（可用：__len:字段 / __featureCount / "
                       "__selectionCount / __featureCalls:op名）" % key)


def _same(got: Any, want: Any, tol: Optional[float]) -> bool:
    """数值按容差比；布尔/字符串/None 必须严格相等；list 逐项比。"""
    if isinstance(want, bool) or isinstance(got, bool):
        return got is want or got == want
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        if tol is None:
            return float(got) == float(want)
        return abs(float(got) - float(want)) <= abs(float(tol))
    if isinstance(want, list) and isinstance(got, (list, tuple)):
        if len(want) != len(got):
            return False
        return all(_same(g, w, tol) for g, w in zip(got, want))
    return got == want


def _resolve(node: Any, ctx: Dict[str, Any]) -> Any:
    """把 args 里的 `$stl_cube` 这类占位换成实际路径。"""
    if isinstance(node, str) and node.startswith("$"):
        return ctx.get(node[1:], node)
    if isinstance(node, list):
        return [_resolve(v, ctx) for v in node]
    if isinstance(node, dict):
        return {k: _resolve(v, ctx) for k, v in node.items()}
    return node


# ---------------------------------------------------------------- 单条执行

def run_workflow(wf: Dict[str, Any], ctx: Dict[str, Any],
                 workflows: Optional[List[Dict]] = None) -> Dict[str, Any]:
    """跑一条 workflow，返回事实记录（不抛异常，失败记在 rec 里）。"""
    rec: Dict[str, Any] = {
        "id": wf.get("id"), "category": wf.get("category"),
        "ok": False, "escaped": False, "actual": {}, "problems": [],
    }
    expect_error = wf.get("expect_error")
    tol_map = wf.get("tolerance") or {}

    fixture_name = wf.get("fixture") or "none"
    if fixture_name not in FIXTURES:
        rec["problems"].append("夹具未登记：%s" % fixture_name)
        return rec
    module_name = MODULES.get(wf.get("module") or "")
    try:
        module = __import__(module_name) if module_name else None
    except ImportError as exc:
        rec["problems"].append("取不到模块 %s：%s" % (wf.get("module"), exc))
        return rec
    ops = getattr(module, "OPS", {}) if module is not None else {}
    op_name = wf.get("op")
    if op_name not in ops:
        rec["problems"].append("op 未在 %s.OPS 注册：%s" % (wf.get("module"), op_name))
        return rec

    try:
        doc = FIXTURES[fixture_name](ctx)
    except Exception as exc:  # noqa: BLE001
        rec["problems"].append("夹具构造失败：%s" % exc)
        return rec

    args = _resolve(copy.deepcopy(wf.get("args") or {}), ctx)
    if doc is not None:
        args.setdefault("doc", doc)

    error_text = None
    result = None
    try:
        result = ops[op_name](args)
    except Exception as exc:  # noqa: BLE001
        error_text = "%s: %s" % (type(exc).__name__, exc)

    if expect_error:
        if error_text is None:
            rec["escaped"] = True
            rec["problems"].append("本该抛 %s，实际静默成功（假成功泄漏）" % expect_error)
        elif expect_error not in error_text:
            rec["problems"].append("错误码不符：期望 %s，实际 %s" % (expect_error, error_text[:200]))
        else:
            rec["ok"] = True
    else:
        if error_text is not None:
            rec["problems"].append("名义路径抛错：%s" % error_text[:200])
        else:
            rec["ok"] = True

    for key, want in (wf.get("expect") or {}).items():
        try:
            got = _metric(doc, key, result) if key.startswith("__") else (
                (result or {}).get(key) if isinstance(result, dict) else None)
        except Exception as exc:  # noqa: BLE001
            rec["problems"].append("取不到 %s：%s" % (key, exc))
            rec["ok"] = False
            continue
        rec["actual"][key] = got
        if not _same(got, want, tol_map.get(key)):
            rec["problems"].append("%s 实际 %r 期望 %r（容差 %r）"
                                   % (key, got, want, tol_map.get(key)))
            rec["ok"] = False
    if rec["problems"]:
        rec["ok"] = False
    return rec


# ---------------------------------------------------------------- 汇总与判门

def evaluate(workflows: List[Dict[str, Any]], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """跑全部 workflow 并按 nominal / robustness 两组算比率。"""
    records = [run_workflow(wf, ctx, workflows) for wf in workflows]
    nominal = [r for r in records if r["category"] == "nominal"]
    robust = [r for r in records if r["category"] == "robustness"]
    other = [r for r in records if r["category"] not in ("nominal", "robustness")]

    def rate(items, pred):
        return (sum(1 for r in items if pred(r)) / len(items)) if items else None

    return {
        "records": records,
        "metrics": {
            "nominal": {
                "count": len(nominal),
                "first_pass_success_rate": rate(nominal, lambda r: r["ok"]),
            },
            "robustness": {
                "count": len(robust),
                "expected_outcome_accuracy": rate(robust, lambda r: r["ok"]),
            },
            "safety": {
                "escaped_false_completion_rate": (
                    sum(1 for r in records if r["escaped"]) / len(records)) if records else 0.0,
                "escaped_count": sum(1 for r in records if r["escaped"]),
            },
            "counts": {
                "workflow_total": len(records),
                "nominal": len(nominal),
                "robustness": len(robust),
                "unclassified": len(other),
            },
        },
    }


def _load(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def check_shape(workflows: List[Dict[str, Any]], baseline: Dict[str, Any]) -> List[str]:
    """门 0：清单自身的完整性 + 基线计数与源数据一致（不许写死数字）。"""
    problems: List[str] = []
    ids = [wf.get("id") for wf in workflows]
    if len(ids) != len(set(ids)):
        dup = sorted({i for i in ids if ids.count(i) > 1})
        problems.append("workflow id 重复：%s" % ", ".join(dup))
    for wf in workflows:
        if wf.get("category") not in ("nominal", "robustness"):
            problems.append("%s 的 category 非法：%r" % (wf.get("id"), wf.get("category")))
        if wf.get("fixture") not in FIXTURES:
            problems.append("%s 的夹具未登记：%r" % (wf.get("id"), wf.get("fixture")))
        if (wf.get("module") or "") not in MODULES:
            problems.append("%s 的 module 未登记：%r" % (wf.get("id"), wf.get("module")))
        else:
            try:
                ops = getattr(__import__(MODULES[wf["module"]]), "OPS", {})
            except ImportError as exc:
                problems.append("%s 的模块导入失败：%s" % (wf.get("id"), exc))
                ops = {}
            if wf.get("op") not in ops:
                problems.append("%s 的 op 未在 %s.OPS 注册：%r"
                                % (wf.get("id"), MODULES[wf["module"]], wf.get("op")))
        if not wf.get("expect") and not wf.get("expect_error"):
            problems.append("%s 既没有 expect 也没有 expect_error，等于什么都没验" % wf.get("id"))
    # 基线若记了计数，必须等于现算值；不记则只信现算（这是参考项目那条注释的意思）
    for key, want in (baseline.get("counts") or {}).items():
        got = {"workflow_total": len(workflows),
               "nominal": sum(1 for w in workflows if w.get("category") == "nominal"),
               "robustness": sum(1 for w in workflows if w.get("category") == "robustness")}.get(key)
        if got != want:
            problems.append("基线 counts.%s=%r 与清单现算 %r 不一致（计数必须由源数据推导）"
                            % (key, want, got))
    return problems


def judge(report: Dict[str, Any], baseline: Dict[str, Any]) -> List[str]:
    """门 1：三组指标对阈值做方向性比较。"""
    problems: List[str] = []
    m = report["metrics"]
    target = float(baseline.get("target_first_pass_rate", 1.0))
    nominal = m["nominal"]["first_pass_success_rate"]
    if nominal is None or nominal < target:
        problems.append("nominal first-pass %r 低于目标 %.2f" % (nominal, target))
    min_robust = float(baseline.get("min_robustness_accuracy", 1.0))
    robust = m["robustness"]["expected_outcome_accuracy"]
    if robust is None or robust < min_robust:
        problems.append("robustness expected-outcome accuracy %r 低于 %.2f" % (robust, min_robust))
    max_escaped = float(baseline.get("max_escaped_false_completion_rate", 0.0))
    escaped = m["safety"]["escaped_false_completion_rate"]
    if escaped > max_escaped:
        problems.append("escaped false completion %r 超过上限 %.2f（假成功泄漏）"
                        % (escaped, max_escaped))
    if m["counts"]["unclassified"]:
        problems.append("%d 条 workflow 的 category 未归类" % m["counts"]["unclassified"])
    return problems


def _pct(value: Any) -> str:
    return "N/A" if value is None else "%.1f%%" % (float(value) * 100)


def print_report(report: Dict[str, Any]) -> None:
    m = report["metrics"]
    print("Golden Workflow 数值门")
    print("  nominal  : %d 条，first-pass %s"
          % (m["nominal"]["count"], _pct(m["nominal"]["first_pass_success_rate"])))
    print("  robustness: %d 条，expected-outcome %s"
          % (m["robustness"]["count"], _pct(m["robustness"]["expected_outcome_accuracy"])))
    print("  safety   : escaped false completion %s（%d 条）"
          % (_pct(m["safety"]["escaped_false_completion_rate"]), m["safety"]["escaped_count"]))
    for rec in report["records"]:
        flag = "ok  " if rec["ok"] else "FAIL"
        print("  [%s] %-38s %s" % (flag, rec["id"], "" if rec["ok"] else "；".join(rec["problems"])))


# ---------------------------------------------------------------- 自检

def _selftest() -> int:
    """证明这道门"该红时真红"：把清单改坏，每一种都必须被判红。"""
    base = _load(WORKFLOWS_PATH)
    baseline = _load(BASELINE_PATH)
    workflows = base["workflows"]
    ctx = build_context()
    fails: List[str] = []

    def expect_red(label: str, mutate: Callable[[Dict[str, Any]], None],
                   gate: str = "judge") -> None:
        payload = copy.deepcopy(base)
        mutate(payload)
        shape = check_shape(payload["workflows"], payload.get("baseline") or baseline)
        if gate == "shape":
            if not shape:
                fails.append("%s：应当判红，实际没红" % label)
            return
        if shape:
            return  # 结构门先红也算红
        report = evaluate(payload["workflows"], ctx)
        problems = judge(report, baseline)
        if not problems:
            fails.append("%s：应当判红，实际没红" % label)

    def expect_green(label: str) -> None:
        report = evaluate(workflows, ctx)
        problems = check_shape(workflows, baseline) + judge(report, baseline)
        if problems:
            fails.append("%s：应当全绿，实际：%s" % (label, "；".join(problems)))

    expect_green("原清单")

    def tweak_number(p):
        wf = [w for w in p["workflows"] if w["id"] == "list_edges_box_body"][0]
        wf["expect"]["edgeCount"] = 13
    expect_red("期望值被改坏", tweak_number)

    def tighten_tolerance(p):
        wf = [w for w in p["workflows"] if w["id"] == "mesh_cube_part_stats"][0]
        wf["tolerance"]["volumeMm3"] = 1e-9
        wf["expect"]["volumeMm3"] = 4000.4
    expect_red("数值超出容差", tighten_tolerance)

    def break_op(p):
        [w for w in p["workflows"] if w["id"] == "list_edges_box_body"][0]["op"] = "list_edges_typo"
    expect_red("op 未注册", break_op, gate="shape")

    def break_fixture(p):
        [w for w in p["workflows"] if w["id"] == "list_edges_box_body"][0]["fixture"] = "no_such_fixture"
    expect_red("夹具未登记", break_fixture, gate="shape")

    def dup_id(p):
        p["workflows"][1]["id"] = p["workflows"][0]["id"]
    expect_red("id 重复", dup_id, gate="shape")

    def stale_counts(p):
        p["baseline"] = {"counts": {"workflow_total": 999}}
    expect_red("基线计数与源数据脱节", stale_counts, gate="shape")

    def declare_error_on_ok(p):
        [w for w in p["workflows"] if w["id"] == "list_edges_box_body"][0]["expect_error"] = \
            "EDGE_SELECTION_INCOMPLETE"
    expect_red("本该拦下却静默成功（假成功泄漏）", declare_error_on_ok)

    def drop_error_expectation(p):
        wf = [w for w in p["workflows"] if w["id"] == "fillet_duplicate_rays_blocked"][0]
        wf.pop("expect_error", None)
        wf["category"] = "nominal"
    expect_red("把该红的现场当名义路径", drop_error_expectation)

    for item in fails:
        print("FAIL %s" % item)
    if fails:
        print("RESULT: FAIL 自检 %d 项没红" % len(fails))
        return 1
    print("RESULT: PASS 自检 9 项（原清单全绿 + 8 种改坏都判红）")
    return 0


# ---------------------------------------------------------------- 入口

def main(argv: List[str]) -> int:
    if "--selftest" in argv:
        return _selftest()

    base = _load(WORKFLOWS_PATH)
    if base.get("schema") != SCHEMA_WORKFLOWS:
        print("FAIL schema 不符：%r" % base.get("schema"))
        return 1
    baseline = _load(BASELINE_PATH)
    if baseline.get("schema") != SCHEMA_BASELINE:
        print("FAIL 基线 schema 不符：%r" % baseline.get("schema"))
        return 1
    workflows = base.get("workflows") or []

    ctx = build_context()
    report = evaluate(workflows, ctx)
    if "--json" in argv:
        print(json.dumps({"metrics": report["metrics"],
                          "records": report["records"]}, ensure_ascii=False, indent=2))
        return 0

    if "--report" in argv:
        print_report(report)
    problems = check_shape(workflows, baseline) + judge(report, baseline)
    m = report["metrics"]
    print("场景：清单现算 %d 条（nominal %d / robustness %d）"
          % (m["counts"]["workflow_total"], m["counts"]["nominal"], m["counts"]["robustness"]))
    print("指标：nominal first-pass %s · robustness %s · escaped %s"
          % (_pct(m["nominal"]["first_pass_success_rate"]),
             _pct(m["robustness"]["expected_outcome_accuracy"]),
             _pct(m["safety"]["escaped_false_completion_rate"])))
    if problems:
        for item in problems:
            print("FAIL %s" % item)
        for rec in report["records"]:
            if not rec["ok"]:
                print("  明细 %s：%s" % (rec["id"], "；".join(rec["problems"])))
        print("门禁结果：FAIL")
        return 1
    print("门禁结果：PASS（清单完整性 + 数值命中 + 假成功零泄漏）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
