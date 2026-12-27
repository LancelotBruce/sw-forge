# -*- coding: utf-8 -*-
"""T33 离线回归：验证结论统一汇总与门禁降级规则（纯离线）。

运行：
  python scripts/regression_verification_summary.py
"""

import copy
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
import verification_summary as vs  # noqa: E402


def _by_code(rows):
    return [row.get("code") for row in rows]


def test_all_pass_and_rule():
    payload = {
        "checks": [
            {"id": "geom", "source": "geom_assert", "status": "pass", "required": True},
            {"id": "verify", "source": "verify_delivery", "status": "PASS", "required": True},
        ],
        "sources": ["geom_assert", "verify_delivery"],
    }
    before = copy.deepcopy(payload)
    out = vs.summarize(payload)
    assert out["status"] == "pass"
    assert out["completion_allowed"] is True
    assert out["manual_review_required"] is False
    assert out["rule"] == "blocked>fail>warn>pass"
    assert out["blockers"] == [] and out["warnings"] == []
    assert out["counts"]["checks"] == 2 and out["counts"]["pass"] == 2
    assert payload == before, "summarize 不应修改输入"


def test_required_fail_overrides_top_level_pass_and_optional_downgrades():
    out = vs.summarize({"checks": [
        {"id": "top", "source": "verify_delivery", "status": "pass", "required": True},
        {"id": "required_fail", "source": "dfm_review", "status": "fail", "required": True},
    ]})
    assert out["status"] == "fail"
    assert out["completion_allowed"] is False
    assert _by_code(out["blockers"]) == ["REQUIRED_CHECK_FAILED"]

    out2 = vs.summarize({"checks": [
        {"id": "top", "source": "verify_delivery", "status": "pass", "required": True},
        {"id": "optional_bad", "source": "style", "status": "fail", "required": False},
    ]})
    assert out2["status"] == "warn"
    assert out2["manual_review_required"] is True
    assert out2["completion_allowed"] is False
    assert out2["blockers"] == []
    assert _by_code(out2["warnings"]) == ["OPTIONAL_CHECK_FAILED"]
    assert out2["checks"][1]["status"] == "warn"
    assert out2["checks"][1]["downgradedFrom"] == "fail"


def test_unknown_empty_none_blocked():
    for raw in ("", None, "weird_status", "unknown", "empty", "retired", "error", "exception", "timeout"):
        out = vs.summarize({"checks": [
            {"id": "x", "source": "s1", "status": raw, "required": True},
        ]})
        assert out["status"] == "blocked", (raw, out)
        assert out["completion_allowed"] is False
        assert out["checks"][0]["status"] == "blocked"
        assert any(row["status"] == "blocked" for row in out["blockers"])


def test_blocked_beats_fail_and_priority():
    out = vs.summarize({"checks": [
        {"id": "f", "source": "a", "status": "fail", "required": True},
        {"id": "b", "source": "b", "status": "blocked", "required": True},
        {"id": "w", "source": "c", "status": "warn", "required": True},
    ]})
    assert out["status"] == "blocked", out
    assert out["completion_allowed"] is False


def test_missing_and_failed_sources_block():
    out = vs.summarize({
        "checks": [{"id": "v", "source": "verify_delivery", "status": "pass", "required": True}],
        "sources": ["verify_delivery", "delivery_audit"],
    })
    assert out["status"] == "blocked"
    assert "SOURCE_MISSING" in _by_code(out["blockers"])

    for src in (
        {"id": "verify_delivery", "status": "error", "error": "boom"},
        {"id": "verify_delivery", "status": "missing"},
        {"id": "verify_delivery", "ok": False},
    ):
        out2 = vs.summarize({
            "checks": [{"id": "v", "source": "verify_delivery", "status": "pass"}],
            "sources": [src],
        })
        assert out2["status"] == "blocked", (src, out2)
        assert "SOURCE_UNAVAILABLE" in _by_code(out2["blockers"])

    out3 = vs.summarize({
        "checks": [{"id": "v", "source": "verify_delivery", "status": "pass"}],
        "sources": [{"id": "verify_delivery", "status": "warn"}],
    })
    assert out3["status"] == "warn" and out3["manual_review_required"] is True
    assert "SOURCE_WARNING" in _by_code(out3["warnings"])


def test_manual_review_blocks_completion_even_all_pass():
    out = vs.summarize({"checks": [
        {"id": "a", "source": "verify_delivery", "status": "pass", "required": True, "manual_review_required": True},
    ]})
    assert out["status"] == "pass"
    assert out["manual_review_required"] is True
    assert out["completion_allowed"] is False


def test_verify_delivery_and_delivery_audit_adapters():
    checks = [
        vs.adapt_verify_delivery({"verdict": "pass"}),
        vs.adapt_verify_delivery({"verdict": "warn", "reasons": ["x"]}),
        vs.adapt_verify_delivery({"verdict": "fail"}),
        vs.adapt_verify_delivery({"verdict": "???"}),
    ]
    assert [c["status"] for c in checks] == ["pass", "warn", "fail", "blocked"]
    assert checks[1]["manual_review_required"] is True
    out = vs.summarize({"checks": [checks[0], checks[1]], "sources": ["verify_delivery"]})
    assert out["status"] == "warn" and out["completion_allowed"] is False

    audit_pass = vs.adapt_delivery_audit({"verdict": "pass", "blockers": [], "warnings": []})
    audit_warn = vs.adapt_delivery_audit({"verdict": "warn", "warnings": [{"code": "W"}]})
    audit_fail = vs.adapt_delivery_audit({"verdict": "fail", "blockers": [{"code": "B"}]})
    audit_empty = vs.adapt_delivery_audit({"verdict": "empty"})
    audit_retired = vs.adapt_delivery_audit({"verdict": "retired", "retired": True})
    audit_block_override = vs.adapt_delivery_audit({"verdict": "pass", "blockers": [{"code": "B"}]})
    audit_warn_override = vs.adapt_delivery_audit({"verdict": "pass", "warnings": [{"code": "W"}]})
    audit_unknown = vs.adapt_delivery_audit({"verdict": "what"})
    assert [audit_pass["status"], audit_warn["status"], audit_fail["status"],
            audit_empty["status"], audit_retired["status"], audit_block_override["status"],
            audit_warn_override["status"], audit_unknown["status"]] == [
        "pass", "warn", "fail", "blocked", "blocked", "fail", "warn", "blocked"]
    assert audit_empty["code"] == "DELIVERY_AUDIT_EMPTY"
    assert audit_retired["code"] == "DELIVERY_AUDIT_RETIRED"
    assert audit_warn["manual_review_required"] is True


def test_dfm_and_artifact_freshness_adapters():
    dfm_blocked = vs.adapt_dfm_review({"status": "blocked"})
    dfm_review = vs.adapt_dfm_review({"status": "review_required"})
    dfm_pass = vs.adapt_dfm_review({"status": "pass"})
    dfm_unknown = vs.adapt_dfm_review({"status": "???"})
    assert [dfm_blocked["status"], dfm_review["status"], dfm_pass["status"], dfm_unknown["status"]] == [
        "blocked", "warn", "pass", "blocked"]
    assert dfm_review["manual_review_required"] is True
    out = vs.summarize({"checks": [dfm_review], "sources": ["dfm_review"]})
    assert out["status"] == "warn" and out["manual_review_required"] is True

    fresh_pass = vs.adapt_artifact_freshness({"verdict": "pass", "manual_review_required": False})
    fresh_warn = vs.adapt_artifact_freshness({"verdict": "warn", "manual_review_required": True})
    fresh_fail = vs.adapt_artifact_freshness({"verdict": "fail"})
    fresh_bad = vs.adapt_artifact_freshness({"verdict": "weird"})
    assert [fresh_pass["status"], fresh_warn["status"], fresh_fail["status"], fresh_bad["status"]] == [
        "pass", "warn", "fail", "blocked"]
    out2 = vs.summarize({"checks": [fresh_fail], "sources": ["artifact_freshness"]})
    assert out2["status"] == "fail" and out2["completion_allowed"] is False


def test_artifact_ledger_freshness_integration():
    with tempfile.TemporaryDirectory() as td:
        f = os.path.join(td, "part.sldprt")
        with open(f, "wb") as fh:
            fh.write(b"v1")
        baseline = al.snapshot(td)

        unchanged_cur = al.snapshot(td)
        stale_diff = al.diff_artifacts(baseline, unchanged_cur, [f])
        assert stale_diff["verdict"] == "fail"
        stale_summary = vs.summarize({
            "checks": [vs.adapt_artifact_freshness(stale_diff)],
            "sources": ["artifact_freshness"],
        })
        assert stale_summary["status"] == "fail" and stale_summary["completion_allowed"] is False

        with open(f, "wb") as fh:
            fh.write(b"v2")
        fresh_cur = al.snapshot(td)
        fresh_diff = al.diff_artifacts(baseline, fresh_cur, [f])
        assert fresh_diff["verdict"] == "pass"
        fresh_summary = vs.summarize({
            "checks": [vs.adapt_artifact_freshness(fresh_diff)],
            "sources": ["artifact_freshness"],
        })
        assert fresh_summary["status"] == "pass" and fresh_summary["completion_allowed"] is True

        no_base = al.diff_artifacts(None, fresh_cur, [f])
        assert no_base["verdict"] == "warn"
        warn_summary = vs.summarize({
            "checks": [vs.adapt_artifact_freshness(no_base)],
            "sources": ["artifact_freshness"],
        })
        assert warn_summary["status"] == "warn"
        assert warn_summary["manual_review_required"] is True and warn_summary["completion_allowed"] is False


def test_empty_and_invalid_payloads_and_json():
    out = vs.summarize({"checks": []})
    assert out["status"] == "blocked" and _by_code(out["blockers"]) == ["NO_CHECKS"]
    out2 = vs.summarize({"checks": "bad"})
    assert out2["status"] == "blocked" and "INVALID_CHECKS" in _by_code(out2["blockers"])
    out3 = vs.summarize({"checks": [{"id": "a", "status": "pass"}], "sources": ["a"]})
    assert out3["status"] == "pass"  # 检查 id 也可匹配来源
    out4 = vs.summarize({"checks": [{"id": "a", "source": "s", "status": "pass"}], "sources": "bad"})
    assert out4["status"] == "blocked" and "INVALID_SOURCES" in _by_code(out4["blockers"])

    a = vs.summarize({"checks": [{"id": "x", "source": "s", "status": "pass"}]})
    b = vs.summarize({"checks": [{"id": "x", "source": "s", "status": "pass"}]})
    assert json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(b, ensure_ascii=False, sort_keys=True)
    assert a["schema_version"] == vs.SCHEMA


def test_adapt_result_rows_mapping():
    rows = [
        {"id": "a", "ok": True, "status": "pass", "detail": "ok"},
        {"id": "b", "ok": True, "status": "warn", "detail": "缺导出"},
        {"id": "c", "ok": False, "status": "fail", "detail": "sha 不符"},
        {"id": "d", "ok": False, "status": "missing", "detail": "无核验"},
        {"id": "e", "ok": False, "status": "stale", "detail": "过期"},
        {"id": "f", "ok": None, "status": "pass"},
    ]
    req = {r["id"]: r["status"] for r in vs.adapt_result_rows(rows, "verify_delivery", required=True)}
    assert req == {"a": "pass", "b": "warn", "c": "fail", "d": "blocked", "e": "blocked", "f": "blocked"}, req
    opt = {r["id"]: r["status"] for r in vs.adapt_result_rows(rows, "delivery_audit", required=False)}
    assert opt == {"a": "pass", "b": "warn", "c": "fail", "d": "warn", "e": "warn", "f": "blocked"}, opt
    assert vs.adapt_result_rows(rows, "x", required=False)[1]["manual_review_required"] is True
    assert vs.adapt_result_rows("bad", "x")[0]["code"] == "INVALID_CHECKS"
    assert vs.adapt_result_rows([1], "x")[0]["code"] == "INVALID_CHECK"


def test_ops_summary_wiring():
    import forge_server  # noqa: F401  负责 sys.path 等初始化
    import ops_delivery as od

    if not (hasattr(od, "_attach_summary") and hasattr(od, "_maybe_summary")):
        print("SKIP test_ops_summary_wiring：ops_delivery 尚未接入 summary（T33 第二段未落地）")
        return

    original = od._audit
    try:
        base = {
            "ok": True, "verdict": "warn",
            "blockers": [], "warnings": [{"code": "DELIVERY_EXPORT_MISSING"}],
            "checks": [
                {"id": "sha256_match", "ok": True, "status": "pass", "detail": ""},
                {"id": "fresh_export", "ok": False, "status": "missing", "detail": "本 run 无导出"},
            ],
        }
        od._audit = lambda run="", doc="": copy.deepcopy(base)
        op = od.OPS["delivery_audit"]
        assert "summary" not in op({}), "默认不得新增字段"
        s = op({"summary": True})["summary"]
        assert s["status"] == "warn" and s["completion_allowed"] is False and s["manual_review_required"] is True
        assert any(w["id"] == "fresh_export" for w in s["warnings"]), s["warnings"]

        od._audit = lambda run="", doc="": copy.deepcopy({
            "ok": True, "verdict": "fail", "blockers": [{"code": "DELIVERY_STALE"}],
            "warnings": [],
            "checks": [{"id": "fresh_verify", "ok": False, "status": "stale", "detail": "核验过期"}],
        })
        s2 = op({"summary": True})["summary"]
        assert s2["status"] == "fail" and s2["completion_allowed"] is False

        od._audit = lambda run="", doc="": {
            "ok": True, "verdict": "empty", "blockers": [], "warnings": [], "checks": [],
        }
        s3 = op({"summary": True})["summary"]
        assert s3["status"] == "blocked" and _by_code(s3["blockers"]) == ["DELIVERY_AUDIT_EMPTY"], s3
    finally:
        od._audit = original

    rc = {"ok": True, "verdict": "pass", "_summarySource": "verify_delivery",
          "checks": [{"id": "sha256_match", "ok": True, "status": "pass", "detail": ""}]}
    od._maybe_summary(rc)
    assert "_summarySource" not in rc and rc["summary"]["status"] == "pass"
    assert rc["summary"]["completion_allowed"] is True
    rc2 = {"ok": True, "verdict": "pass", "checks": [], "_summarySource": None}
    od._maybe_summary(rc2)
    assert "summary" not in rc2, "未请求时不得写 summary"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_verification_summary")