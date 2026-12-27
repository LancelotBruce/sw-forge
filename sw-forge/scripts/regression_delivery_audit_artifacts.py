# -*- coding: utf-8 -*-
"""T32 集成回归：delivery_audit 可选 artifactsBaseline 的文件级本轮新鲜度（纯离线）。

运行：
  python scripts/regression_delivery_audit_artifacts.py
"""

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import artifact_ledger as al  # noqa: E402
import forge_server  # noqa: F401,E402  负责 sw_forge_runtime 等路径初始化
import ops_delivery as od  # noqa: E402

OP = od.OPS["delivery_audit"]


def _tmp_dir():
    return tempfile.mkdtemp(prefix="t32-audit-")


def _write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def test_no_baseline_keeps_old_fields():
    """不传基线时回包不新增 artifacts / artifacts_freshness，行为与旧版一致。"""
    result = OP({"action": "audit"})
    assert "artifacts" not in result
    ids = [row.get("id") for row in result.get("checks") or []]
    assert "artifacts_freshness" not in ids


def test_stale_and_missing_block():
    """旧文件复用 → ARTIFACT_STALE 阻断；期望文件不存在 → ARTIFACT_MISSING 阻断。"""
    tmp = _tmp_dir()
    try:
        old = os.path.join(tmp, "old.SLDPRT")
        _write(old, b"A" * 100)
        base = al.snapshot([tmp], extensions=["sldprt"])
        got = OP({"action": "audit", "artifactsBaseline": base, "expectedArtifacts": [old]})
        assert got["artifacts"]["verdict"] == "fail"
        assert got["artifacts"]["counts"]["stale"] == 1
        assert "ARTIFACT_STALE" in [row.get("code") for row in got["blockers"]]
        assert got["verdict"] == "fail"

        missing = os.path.join(tmp, "never.SLDPRT")
        got2 = OP({"action": "audit", "artifactsBaseline": base, "expectedArtifacts": [missing]})
        assert got2["artifacts"]["verdict"] == "fail"
        assert "ARTIFACT_MISSING" in [row.get("code") for row in got2["blockers"]]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_new_and_changed_artifact_pass():
    """基线后新增/内容变化 → producedThisRun=true，合计 pass。"""
    tmp = _tmp_dir()
    try:
        old = os.path.join(tmp, "old.SLDPRT")
        _write(old, b"A" * 100)
        base = al.snapshot([tmp], extensions=["sldprt"])
        new = os.path.join(tmp, "new.SLDPRT")
        _write(new, b"B" * 120)
        got = OP({"action": "audit", "artifactsBaseline": base, "expectedArtifacts": [new]})
        assert got["artifacts"]["verdict"] == "pass"
        assert got["artifacts"]["counts"]["current"] == 1
        assert [row["reason"] for row in got["artifacts"]["items"]] == ["NEW_FILE"]

        _write(old, b"C" * 130)
        got2 = OP({"action": "audit", "artifactsBaseline": base, "expectedArtifacts": [old]})
        assert got2["artifacts"]["verdict"] == "pass"
        assert got2["artifacts"]["items"][0]["reason"] == "HASH_CHANGED"
        assert got2["artifacts"]["items"][0]["baselineSha256"] != got2["artifacts"]["items"][0]["sha256"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_unknown_baseline_warns_not_blocks():
    """基线不完整 → null → warn + 人工复核，不改 verdict 为 fail。"""
    tmp = _tmp_dir()
    try:
        cur = os.path.join(tmp, "part.SLDPRT")
        _write(cur, b"A" * 64)
        base = al.snapshot([tmp], extensions=["sldprt"])
        base["complete"] = False
        got = OP({"action": "audit", "artifactsBaseline": base, "expectedArtifacts": [cur]})
        assert got["artifacts"]["verdict"] == "warn"
        assert got["artifacts"]["items"][0]["reason"] == "BASELINE_INCOMPLETE"
        assert "ARTIFACT_FRESHNESS_UNKNOWN" in [row.get("code") for row in got["artifacts"]["warnings"]]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_baseline_path_and_no_expected():
    """基线可传 JSON 路径；不给 expectedArtifacts 只提醒 NO_EXPECTED_ARTIFACTS。"""
    tmp = _tmp_dir()
    try:
        path = os.path.join(tmp, "part.SLDPRT")
        _write(path, b"A" * 32)
        base = al.snapshot([tmp], extensions=["sldprt"])
        bpath = os.path.join(tmp, "baseline.json")
        with open(bpath, "w", encoding="utf-8") as fh:
            json.dump(base, fh)
        got = OP({"action": "audit", "artifactsBaselinePath": bpath})
        assert got["artifacts"]["verdict"] == "warn"
        assert [row.get("code") for row in got["artifacts"]["warnings"]] == ["NO_EXPECTED_ARTIFACTS"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_bad_baseline_rejected():
    """非法基线/期望清单必须报 BAD_REQUEST，不静默当成没传。"""
    for payload in ({"artifactsBaseline": "not-a-snapshot"},
                    {"artifactsBaseline": {"entries": []}, "expectedArtifacts": 5},
                    {"artifactsBaselinePath": os.path.join(tempfile.gettempdir(), "no-such-baseline.json")}):
        args = {"action": "audit"}
        args.update(payload)
        try:
            OP(args)
        except Exception as exc:  # noqa: BLE001
            assert "BAD_REQUEST" in str(exc), (payload, exc)
        else:
            raise AssertionError("应当报 BAD_REQUEST：%r" % (payload,))


def test_summary_sees_artifacts_row():
    """T33 summary 能看到 artifacts_freshness 行，且阻断项让 completion_allowed=false。"""
    tmp = _tmp_dir()
    try:
        cur = os.path.join(tmp, "part.SLDPRT")
        _write(cur, b"A" * 40)
        base = al.snapshot([tmp], extensions=["sldprt"])
        got = OP({"action": "audit", "artifactsBaseline": base,
                  "expectedArtifacts": [cur], "summary": True})
        summary = got["summary"]
        assert summary["completion_allowed"] is False
        assert summary["status"] in ("fail", "warn", "blocked")
        ids = [row.get("id") for row in summary["blockers"] + summary["warnings"]]
        assert "artifacts_freshness" in ids, ids
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_delivery_audit_artifacts")
