# -*- coding: utf-8 -*-
"""T32 离线回归：交付物文件级新鲜度基线（纯离线，不连 SolidWorks）。

运行：
  python scripts/regression_artifact_ledger.py

覆盖：
  - 快照 schema / 排序 / 只读不改文件 / 隐藏项过滤
  - 三态 producedThisRun：旧文件未变 false、内容变化 true、完整基线覆盖的新文件 true
  - 全部新鲜才 pass；旧文件复用 fail；无法确认 warn + 人工复核；缺失 fail
  - 无基线 / legacy / 不完整 / 截断 / 超大跳过哈希 -> null（不猜）
  - 当前快照截断或根目录缺失 -> 不误判
  - 未被基线 roots/extensions 覆盖 -> null
  - 参数校验与 JSON 可序列化
"""

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import artifact_ledger as al  # noqa: E402


def _write(path, data=b"hello"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def test_snapshot_schema_order_and_readonly():
    with tempfile.TemporaryDirectory() as td:
        b = os.path.join(td, "b.sldprt")
        a = os.path.join(td, "a.sldprt")
        other = os.path.join(td, "ignore.txt")
        hidden = os.path.join(td, ".hidden.sldprt")
        _write(b, b"bbb")
        _write(a, b"aaa")
        _write(other, b"txt")
        _write(hidden, b"hidden")
        before = {p: (_read(p), os.stat(p).st_mtime_ns) for p in (a, b, other, hidden)}

        snap = al.snapshot(td)
        assert snap["schema_version"] == al.SCHEMA
        assert snap["legacy"] is False and snap["complete"] is True
        assert snap["truncated"] is False and snap["errors"] == []
        names = [row["name"] for row in snap["entries"]]
        assert names == ["a.sldprt", "b.sldprt"], names
        assert snap["counts"]["files"] == 2 and snap["counts"]["hashed"] == 2
        assert len(snap["entries"][0]["sha256"]) == 64

        # 只读：文件内容与 mtime 均不变
        for p, (data, mtime) in before.items():
            assert _read(p) == data
            assert os.stat(p).st_mtime_ns == mtime

        # include_hidden 才收隐藏项
        snap_h = al.snapshot(td, include_hidden=True)
        assert [row["name"] for row in snap_h["entries"]] == [".hidden.sldprt", "a.sldprt", "b.sldprt"]

        # 扩展名既可点号也可不写点号
        snap_ext = al.snapshot(td, extensions="txt")
        assert [row["name"] for row in snap_ext["entries"]] == ["ignore.txt"]
        json.dumps(snap, ensure_ascii=False)


def test_freshness_tristate_and_gate():
    with tempfile.TemporaryDirectory() as td:
        old = os.path.join(td, "old.sldprt")
        changed = os.path.join(td, "changed.sldprt")
        new = os.path.join(td, "new.sldprt")
        _write(old, b"v1")
        _write(changed, b"v1")
        baseline = al.snapshot(td)
        assert baseline["complete"] is True

        _write(changed, b"v2")
        _write(new, b"new")
        current = al.snapshot(td)
        out = al.diff_artifacts(baseline, current, [old, changed, new])
        by_name = {os.path.basename(row["path"]): row for row in out["artifacts"]}
        assert by_name["old.sldprt"]["producedThisRun"] is False
        assert by_name["old.sldprt"]["reason"] == "UNCHANGED"
        assert by_name["changed.sldprt"]["producedThisRun"] is True
        assert by_name["changed.sldprt"]["reason"] == "HASH_CHANGED"
        assert by_name["new.sldprt"]["producedThisRun"] is True
        assert by_name["new.sldprt"]["reason"] == "NEW_FILE"
        assert out["verdict"] == "fail"
        assert out["manual_review_required"] is True and out["completion_allowed"] is False
        codes = [b["code"] for b in out["blockers"]]
        assert codes == ["ARTIFACT_STALE"], codes
        assert out["counts"] == {"expected": 3, "current": 2, "stale": 1, "unknown": 0, "missing": 0}

        # 只期望本轮新增/改动的交付物时 pass
        out2 = al.diff_artifacts(baseline, current, [{"path": changed, "kind": "part"}, new])
        assert out2["verdict"] == "pass"
        assert out2["manual_review_required"] is False and out2["completion_allowed"] is True
        assert out2["artifacts"][0]["kind"] == "part"
        json.dumps(out2, ensure_ascii=False)


def test_no_baseline_is_null_warn():
    with tempfile.TemporaryDirectory() as td:
        f = os.path.join(td, "part.sldprt")
        _write(f)
        current = al.snapshot(td)
        out = al.diff_artifacts(None, current, [f])
        row = out["artifacts"][0]
        assert row["producedThisRun"] is None and row["status"] == "unknown"
        assert row["reason"] == "NO_BASELINE"
        assert out["verdict"] == "warn"
        assert out["manual_review_required"] is True and out["completion_allowed"] is False
        assert out["blockers"] == []
        assert [w["code"] for w in out["warnings"]] == ["ARTIFACT_FRESHNESS_UNKNOWN"]


def test_legacy_and_incomplete_baseline_null():
    with tempfile.TemporaryDirectory() as td:
        f = os.path.join(td, "part.sldprt")
        _write(f)
        base = al.snapshot(td)
        _write(f, b"changed")
        cur = al.snapshot(td)

        legacy = dict(base, schema_version="sw-forge.artifact-ledger.v0")
        out = al.diff_artifacts(legacy, cur, [f])
        assert out["baseline_state"] == "legacy"
        assert out["artifacts"][0]["producedThisRun"] is None
        assert out["artifacts"][0]["reason"] == "LEGACY_BASELINE"

        legacy2 = dict(base, legacy=True)
        out2 = al.diff_artifacts(legacy2, cur, [f])
        assert out2["artifacts"][0]["reason"] == "LEGACY_BASELINE"

        incomplete = dict(base, complete=False)
        out3 = al.diff_artifacts(incomplete, cur, [f])
        assert out3["baseline_state"] == "incomplete"
        assert out3["artifacts"][0]["producedThisRun"] is None
        assert out3["artifacts"][0]["reason"] == "BASELINE_INCOMPLETE"

        truncated = dict(base, truncated=True)
        out4 = al.diff_artifacts(truncated, cur, [f])
        assert out4["artifacts"][0]["reason"] == "BASELINE_INCOMPLETE"

        with_errors = dict(base, errors=[{"code": "STAT_FAILED", "path": f, "message": "x"}])
        out5 = al.diff_artifacts(with_errors, cur, [f])
        assert out5["artifacts"][0]["reason"] == "BASELINE_INCOMPLETE"
        # 即使哈希变了，基线不可信也不能判 true
        assert all(o["artifacts"][0]["producedThisRun"] is None for o in (out, out2, out3, out4, out5))


def test_truncated_current_and_missing():
    with tempfile.TemporaryDirectory() as td:
        files = [os.path.join(td, "f%d.sldprt" % i) for i in range(4)]
        for i, p in enumerate(files):
            _write(p, ("v%d" % i).encode())
        base = al.snapshot(td, limit=10)
        # 当前快照只允许 1 个，后续文件被截断 -> 期望中未出现的文件不能判 missing/fail
        cur = al.snapshot(td, limit=1)
        assert cur["truncated"] is True and cur["complete"] is False
        missing_path = files[-1]
        out = al.diff_artifacts(base, cur, [missing_path])
        row = out["artifacts"][0]
        assert row["exists"] is False
        assert row["producedThisRun"] is None and row["reason"] == "CURRENT_INCOMPLETE"
        assert out["verdict"] == "warn" and not out["blockers"]

        full_cur = al.snapshot(td, limit=10)
        missing = os.path.join(td, "not-there.sldprt")
        out2 = al.diff_artifacts(base, full_cur, [missing])
        row2 = out2["artifacts"][0]
        assert row2["status"] == "missing" and row2["producedThisRun"] is None
        assert out2["verdict"] == "fail"
        assert [b["code"] for b in out2["blockers"]] == ["ARTIFACT_MISSING"]


def test_hash_skipped_large_file_is_null():
    with tempfile.TemporaryDirectory() as td:
        big = os.path.join(td, "big.sldprt")
        _write(big, b"x" * 100)
        snap = al.snapshot(td, max_hash_bytes=16)
        row = snap["entries"][0]
        assert row["sha256"] is None and row["hash_skipped"] is True
        assert row["hash_skip_reason"] == "FILE_TOO_LARGE"
        assert snap["complete"] is True and snap["counts"]["unhashed"] == 1

        # 基线为超大跳过，当前可哈希 -> 基线无 hash，不能判断变化 -> null
        cur = al.snapshot(td, max_hash_bytes=None)
        out = al.diff_artifacts(snap, cur, [big])
        assert out["artifacts"][0]["producedThisRun"] is None
        assert out["artifacts"][0]["reason"] == "BASELINE_HASH_UNAVAILABLE"

        # 当前文件跳过哈希 -> null
        out2 = al.diff_artifacts(cur, snap, [big])
        assert out2["artifacts"][0]["producedThisRun"] is None
        assert out2["artifacts"][0]["reason"] == "CURRENT_HASH_UNAVAILABLE"
        assert out2["verdict"] == "warn"


def test_not_covered_baseline_and_new_subdir():
    with tempfile.TemporaryDirectory() as td:
        root_a = os.path.join(td, "a")
        root_b = os.path.join(td, "b")
        _write(os.path.join(root_a, "old.sldprt"), b"old")
        base = al.snapshot(root_a)
        f_b = os.path.join(root_b, "new.sldprt")
        _write(f_b, b"new")
        cur = al.snapshot(root_b)
        out = al.diff_artifacts(base, cur, [f_b])
        row = out["artifacts"][0]
        assert row["producedThisRun"] is None and row["reason"] == "NOT_COVERED_BY_BASELINE"

        # 基线不覆盖的扩展名：不能判 new
        base_txt = al.snapshot(root_a, extensions="txt")
        cur2 = al.snapshot(root_a)
        f_a = os.path.join(root_a, "old.sldprt")
        _write(f_a, b"changed")
        cur3 = al.snapshot(root_a)
        out2 = al.diff_artifacts(base_txt, cur3, [f_a])
        assert out2["artifacts"][0]["producedThisRun"] is None
        assert out2["artifacts"][0]["reason"] == "NOT_COVERED_BY_BASELINE"

        # "*" 扩展名覆盖目录下新增的任意交付物
        base_all = al.snapshot(root_a, extensions="*")
        extra = os.path.join(root_a, "sub", "extra.pdf")
        _write(extra, b"pdf")
        cur4 = al.snapshot(root_a)
        out3 = al.diff_artifacts(base_all, cur4, [extra])
        assert out3["artifacts"][0]["producedThisRun"] is True
        assert out3["artifacts"][0]["reason"] == "NEW_FILE"


def test_root_errors_and_empty_expected():
    with tempfile.TemporaryDirectory() as td:
        missing_root = os.path.join(td, "nope")
        snap = al.snapshot(missing_root)
        assert snap["complete"] is False and snap["errors"][0]["code"] == "ROOT_MISSING"

        as_file = os.path.join(td, "file.sldprt")
        _write(as_file)
        snap2 = al.snapshot(as_file)
        assert snap2["complete"] is False and snap2["errors"][0]["code"] == "ROOT_NOT_DIR"

        snap3 = al.snapshot(td)
        out = al.diff_artifacts(snap3, snap3, [])
        assert out["verdict"] == "warn"
        assert [w["code"] for w in out["warnings"]] == ["NO_EXPECTED_ARTIFACTS"]
        assert out["manual_review_required"] is True and out["completion_allowed"] is False

        try:
            al.diff_artifacts(snap3, {"entries": "bad"}, [])
            raise AssertionError("should raise")
        except al.ArtifactLedgerError as exc:
            assert exc.code == "BAD_CURRENT"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_artifact_ledger")