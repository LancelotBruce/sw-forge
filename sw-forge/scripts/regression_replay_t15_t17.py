# -*- coding: utf-8 -*-
"""T15 replay_compare + T17 replay_sync 离线回归（不需要 SolidWorks）。"""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from replay_compare import build_replay_report, compare_facts, write_report  # noqa: E402
from replay_sync import ReplayCheckpoint, ReplaySyncError, rebuild_sync  # noqa: E402


def _load(name):
    p = SCRIPTS / "replay_fixtures" / name
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _by_id(report, cid):
    for c in report["checks"]:
        if c["id"] == cid:
            return c
    raise AssertionError("missing check %s" % cid)


def test_t15_anchor_fixture():
    t = _load("anchor_template_facts.json")
    r = _load("anchor_replay_t16t18_facts.json")
    rep = compare_facts(t, r)
    _assert(rep["verdict"]["L1"] == "PASS", "双钩船锚应 L1 PASS，实际 %s" % rep["verdict"])
    _assert(rep["verdict"]["L2"] == "FAIL", "双钩船锚应 L2 FAIL，实际 %s" % rep["verdict"])
    _assert(rep["verdict"]["overall"] == "FAIL", "overall 应 FAIL")
    _assert(_by_id(rep, "faces_equal")["status"] == "fail", "面数差应 FAIL")
    _assert(_by_id(rep, "edges_equal")["status"] == "fail", "边数差应 FAIL")
    _assert(_by_id(rep, "sketch_count")["status"] == "fail", "草图数差应 FAIL")
    _assert(_by_id(rep, "intermediate_overshoot_mm")["status"] == "fail", "外鼓应 FAIL")
    _assert(_by_id(rep, "max_face_deviation_mm")["status"] == "unverified", "缺面偏差应 unverified")
    _assert(rep["deltas"]["faces_delta"] == 1, "面数差应 +1")
    _assert(rep["deltas"]["edges_delta"] == -4, "边数差应 -4")
    _assert(rep["deltas"]["sketches_delta"] == 2, "草图差应 +2")
    return "anchor: L1=PASS L2=FAIL overall=FAIL (faces +1, edges -4, sketches +2)"


def test_t15_tamper_volume_fails_l1():
    t = _load("anchor_template_facts.json")
    r = _load("anchor_replay_t16t18_facts.json")
    bad = copy.deepcopy(r)
    bad["doc"]["volume_mm3"] = round(bad["doc"]["volume_mm3"] * 1.05, 3)
    rep = compare_facts(t, bad)
    _assert(rep["verdict"]["L1"] == "FAIL", "改坏体积应 L1 FAIL")
    c = _by_id(rep, "volume_pct")
    _assert(c["status"] == "fail" and c["actual"] > 2.0, "volume_pct 应 >2%% 且 fail: %s" % c)
    return "tamper volume +5%%: L1=FAIL volume_pct=%.4f%%" % c["actual"]


def test_t15_tamper_face_fails_l2():
    t = _load("anchor_template_facts.json")
    r = _load("anchor_replay_t16t18_facts.json")
    bad = copy.deepcopy(r)
    bad["doc"]["faces"] = bad["doc"]["faces"] + 1
    rep = compare_facts(t, bad)
    _assert(rep["verdict"]["L1"] == "PASS", "只改错面数不应影响 L1")
    _assert(rep["verdict"]["L2"] == "FAIL", "改错面数应 L2 FAIL")
    faces = _by_id(rep, "faces_equal")
    _assert(faces["status"] == "fail" and faces["actual"] == 23 and faces["expected"] == 21,
            "面数应为 23 / 模板 21，实际 %s" % faces)
    _assert(rep["deltas"]["faces_delta"] == 2, "篡改后面数差应 +2")
    return "tamper face +1: L1=PASS L2=FAIL faces=%s/%s delta=%s" % (
        faces["actual"], faces["expected"], rep["deltas"]["faces_delta"])


def test_t15_bad_folder_fails_l1():
    t = _load("anchor_template_facts.json")
    r = _load("anchor_replay_t16t18_facts.json")
    bad = copy.deepcopy(r)
    bad["doc"]["bad_folders"] = ["文件夹6"]
    rep = compare_facts(t, bad)
    _assert(rep["verdict"]["L1"] == "FAIL", "残余文件夹应 L1 FAIL")
    _assert(rep["verdict"]["L2"] == "FAIL", "船锚夹具 L2 仍应按基线 FAIL")
    _assert(_by_id(rep, "no_bad_folders")["status"] == "fail", "bad_folders 应 fail")
    return "tamper bad folder: L1=FAIL no_bad_folders=fail"


def test_t15_all_pass_case():
    t = _load("anchor_template_facts.json")
    r = copy.deepcopy(_load("anchor_replay_t16t18_facts.json"))
    r["doc"].update({
        "solids": 1, "surface_bodies": 0, "faces": t["doc"]["faces"],
        "edges": t["doc"]["edges"], "bbox_mm": copy.deepcopy(t["doc"]["bbox_mm"]),
        "volume_mm3": t["doc"]["volume_mm3"], "area_mm2": t["doc"]["area_mm2"],
        "bad_folders": [], "extra_docs": [], "rebuild_ok": True,
    })
    r["structure"]["sketch_count"] = t["structure"]["sketch_count"]
    r["l2"].update({"constraint_count": 12, "driven_dimension_count": 5,
                    "max_face_deviation_mm": 0.08, "intermediate_overshoot_mm": 0.0,
                    "key_dimensions": {"R": 135.0}})
    t = copy.deepcopy(t)
    t["l2"].update({"constraint_count": 12, "driven_dimension_count": 5,
                    "key_dimensions": {"R": 135.0}})
    rep = compare_facts(t, r)
    _assert(rep["verdict"]["overall"] == "PASS", "全匹配应 PASS: %s" % rep["verdict"])
    return "all-pass synthetic: L1=PASS L2=PASS"


def test_t15_cli_gate_and_report():
    import subprocess
    tmp = Path(tempfile.mkdtemp(prefix="replay_gate_t15_"))
    try:
        out = tmp / "report.json"
        base = [
            sys.executable, str(SCRIPTS / "replay_compare.py"),
            "--template", str(SCRIPTS / "replay_fixtures" / "anchor_template_facts.json"),
            "--replay", str(SCRIPTS / "replay_fixtures" / "anchor_replay_t16t18_facts.json"),
            "--out", str(out),
        ]
        p_l1 = subprocess.run(base, capture_output=True)
        _assert(p_l1.returncode == 0, "默认只卡 L1，应返回 0，实际 %s" % p_l1.returncode)
        rep = json.loads(out.read_text(encoding="utf-8"))
        _assert(rep["verdict"] == {"L1": "PASS", "L2": "FAIL", "overall": "FAIL"},
                "CLI 报告 verdict 不符: %s" % rep["verdict"])
        _assert(not Path(str(out) + ".tmp").exists(), "CLI 输出不应残留 .tmp")
        p_l2 = subprocess.run(base + ["--require-l2"], capture_output=True)
        _assert(p_l2.returncode == 1, "--require-l2 应返回 1，实际 %s" % p_l2.returncode)
        return "cli gate: default rc=0, --require-l2 rc=1, report L1=PASS L2=FAIL"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class _Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, dt):
        self.t += dt


class _FakeDoc:
    def __init__(self, raise_exc=False):
        self.calls = 0
        self.raise_exc = raise_exc

    def ForceRebuild3(self, flag):
        self.calls += 1
        if self.raise_exc:
            raise RuntimeError("boom")
        return True


def test_t17_sync_waits_until_stable():
    clk = _Clock()
    doc = _FakeDoc()
    before = [("旧草图", "ProfileFeature"), ("旧面", "Blend")]
    calls = {"n": 0}

    def tree_fn(_doc):
        calls["n"] += 1
        if calls["n"] == 1:
            return list(before)
        items = list(before)
        if doc.calls >= 1:
            items.append(("新填充", "FillRefSurface"))
        return items

    res = rebuild_sync(doc, before_tree=before, expect_type="FillRefSurface",
                       step_id="fill_plus", tree_fn=tree_fn,
                       last_feature_fn=lambda _d: ("新填充", "FillRefSurface"),
                       sleep_fn=clk.sleep, clock_fn=clk.now, timeout_s=1.0,
                       poll_s=0.04, settle_s=0.04)
    _assert(res["ok"] and res["stable"], "同步应成功稳定")
    _assert(len(res["matched_features"]) == 1 and res["matched_features"][0]["name"] == "新填充", "应匹配新填充")
    _assert(res["elapsed_ms"] == 40, "假时钟应 40ms，实际 %s" % res["elapsed_ms"])
    _assert(res["polls"] == 1 and res.get("tree_scanned") is False, "快速路径应 polls=1 不扫树")
    return "sync success: %s elapsed=%dms polls=%d (fixed sleep was 500ms)" % (
        res["matched_features"][0]["name"], res["elapsed_ms"], res["polls"])


def test_t17_sync_timeout_reports_step_and_checkpoint():
    clk = _Clock()
    doc = _FakeDoc()
    before = [("旧特征", "Blend")]

    def tree_fn(_doc):
        return before + [("错特征", "Dome")]

    try:
        rebuild_sync(doc, before_tree=before, expect_type="FillRefSurface",
                     step_id="fill_minus", tree_fn=tree_fn, sleep_fn=clk.sleep,
                     clock_fn=clk.now, timeout_s=0.12, poll_s=0.04,
                     checkpoint_hint="step=01_root_cap")
        raise AssertionError("应当超时")
    except ReplaySyncError as exc:
        msg = str(exc)
        _assert(exc.step_id == "fill_minus" and exc.expected_type == "FillRefSurface", "错误应带 step/type")
        _assert("step=01_root_cap" in msg, "错误应带检查点提示: %s" % msg)
        _assert("超时" in msg and "Dome" in msg, "错误应说明超时与看到的新特征: %s" % msg)
        _assert(exc.elapsed_ms >= 120, "elapsed_ms 应 >=120，实际 %s" % exc.elapsed_ms)
        return "sync timeout: step=fill_minus elapsed=%dms hint=step=01_root_cap" % exc.elapsed_ms


def test_t17_sync_rebuild_exception():
    doc = _FakeDoc(raise_exc=True)
    try:
        rebuild_sync(doc, before_tree=[], expect_type="Dome", step_id="dome",
                     timeout_s=0.1, poll_s=0.01)
        raise AssertionError("应抛异常")
    except ReplaySyncError as exc:
        _assert("ForceRebuild3 异常" in str(exc) and exc.step_id == "dome", "异常信息不完整: %s" % exc)
        return "sync rebuild exception wrapped: step=dome"


def test_t17_checkpoint_resume_and_failure():
    tmp = Path(tempfile.mkdtemp(prefix="replay_sync_t17_"))
    try:
        src1 = tmp / "saved1.SLDPRT"
        src2 = tmp / "saved2.SLDPRT"
        src1.write_bytes(b"FAKE-SLDPRT-1")
        src2.write_bytes(b"FAKE-SLDPRT-2")
        ck = ReplayCheckpoint(tmp / "ck", "anchor_test")
        e1 = ck.record("saddle", "曲面-放样1", "BlendRefSurface",
                       {"volume_mm3": 100.0, "bbox_mm": [1, 2, 3]},
                       saved_doc_path=str(src1), sync_result={"elapsed_ms": 45})
        e2 = ck.record("root_cap", "曲面填充1", "FillRefSurface",
                       {"volume_mm3": 110.0}, saved_doc_path=str(src2))
        _assert(Path(e1["checkpoint_file"]).read_bytes() == b"FAKE-SLDPRT-1", "检查点 1 内容不符")
        _assert(Path(e2["checkpoint_file"]).read_bytes() == b"FAKE-SLDPRT-2", "检查点 2 内容不符")
        ck.fail("net_blend", "等待新特征超时", elapsed_ms=3000)
        info = ck.resume_info()
        _assert(info["next_step_index"] == 3, "下一步应为 3，实际 %s" % info["next_step_index"])
        _assert(info["latest"]["step_id"] == "root_cap", "最近检查点应为 root_cap")
        _assert(info["last_failure"]["step_id"] == "net_blend", "失败记录应保留 net_blend")
        _assert(not (ck.dir / "index.json.tmp").exists(), "原子写临时文件不应残留")
        # 重载后仍能恢复
        ck2 = ReplayCheckpoint(tmp / "ck", "anchor_test")
        info2 = ck2.resume_info()
        _assert(info2["latest"]["step_id"] == "root_cap", "重载后检查点丢失")
        # 删掉最新检查点文件应回退到上一可用检查点
        Path(e2["checkpoint_file"]).unlink()
        info3 = ck2.resume_info()
        _assert(info3["latest"]["step_id"] == "saddle", "应回退到 saddle，实际 %s" % info3["latest"])
        _assert(info3["next_step_index"] == 2, "回退后 next_step_index 应为 2，实际 %s" % info3["next_step_index"])
        return "checkpoint: saved/copied, atomic index, resume=root_cap, fallback=saddle, failure=net_blend"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_t17_report_combines_t15_and_timing():
    t = _load("anchor_template_facts.json")
    r = _load("anchor_replay_t16t18_facts.json")
    sync = [
        {"step_id": "saddle_loft", "expected_type": "BlendRefSurface",
         "elapsed_ms": 296, "wait_ms": 203, "polls": 1, "tree_scanned": False},
        {"step_id": "root_cap", "expected_type": "FillRefSurface",
         "elapsed_ms": 504, "wait_ms": 300, "polls": 2, "tree_scanned": True},
    ]
    ckpt = {"run_name": "anchor_test", "next_step_index": 3,
            "latest": {"step_id": "root_cap"}, "last_failure": None}
    rep = build_replay_report(t, r, sync_events=sync, checkpoint=ckpt,
                              elapsed_s=123.45, wait_mode="sync")
    _assert(rep["verdict"] == {"L1": "PASS", "L2": "FAIL", "overall": "FAIL"},
            "联合报告应沿用 T15 结论: %s" % rep["verdict"])
    ex = rep["execution"]
    _assert(ex["sync_count"] == 2 and ex["sync_total_ms"] == 800, "同步汇总错误: %s" % ex)
    _assert(ex["sync_wait_ms"] == 503 and ex["poll_total"] == 3, "等待/poll 汇总错误: %s" % ex)
    _assert(ex["tree_scans"] == 1, "树扫描次数应为 1: %s" % ex)
    _assert(ex["slowest_step"] == {"step_id": "root_cap", "elapsed_ms": 504},
            "最慢步骤识别错误: %s" % ex["slowest_step"])
    _assert(ex["elapsed_s"] == 123.45 and ex["wait_mode"] == "sync", "耗时/模式缺失: %s" % ex)
    _assert(ex["checkpoint"]["next_step_index"] == 3, "检查点信息缺失: %s" % ex["checkpoint"])
    tmp = Path(tempfile.mkdtemp(prefix="replay_report_t17_"))
    try:
        out = write_report(tmp / "out" / "report.json", rep)
        back = json.loads(Path(out).read_text(encoding="utf-8"))
        _assert(back["execution"]["sync_total_ms"] == 800, "落盘报告内容不符")
        _assert(not Path(out + ".tmp").exists(), "原子写临时文件不应残留")
        return "report: L1=PASS L2=FAIL sync_total=800ms slowest=root_cap/504ms checkpoint=ok"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    only = ""
    if "--only" in argv:
        idx = argv.index("--only")
        only = argv[idx + 1].lower() if idx + 1 < len(argv) else ""
    tests = [
        ("T15 anchor fixture", test_t15_anchor_fixture),
        ("T15 tamper volume", test_t15_tamper_volume_fails_l1),
        ("T15 tamper face", test_t15_tamper_face_fails_l2),
        ("T15 bad folder", test_t15_bad_folder_fails_l1),
        ("T15 all-pass", test_t15_all_pass_case),
        ("T15 cli gate", test_t15_cli_gate_and_report),
        ("T17 sync stable", test_t17_sync_waits_until_stable),
        ("T17 sync timeout", test_t17_sync_timeout_reports_step_and_checkpoint),
        ("T17 sync exception", test_t17_sync_rebuild_exception),
        ("T17 checkpoint", test_t17_checkpoint_resume_and_failure),
        ("T17 report combine", test_t17_report_combines_t15_and_timing),
    ]
    if only:
        tests = [t for t in tests if only in t[0].lower()]
    passed = 0
    for name, fn in tests:
        try:
            msg = fn()
            print("PASS  %-24s %s" % (name, msg))
            passed += 1
        except Exception as exc:  # noqa: BLE001
            print("FAIL  %-24s %r" % (name, exc))
    print("RESULT %d/%d PASS" % (passed, len(tests)))
    return 0 if passed == len(tests) else 1


if __name__ == "__main__":
    raise SystemExit(main())