# -*- coding: utf-8 -*-
"""ForgeDock 技能树本地 HTTP 网页服务离线回归。

覆盖：
1. 架构分层 / 能力包视图都能构建页面数据，层/包、分叉、叶齐全；
2. 热力在服务端按成功 / 失败、近7天 / 近30天 / 累计正确着色，口径与 skilltree 一致；
3. 架构视图里 COM 名字 / 模块 / 契约段叶默认不参与热力（applicable=False）；
4. 本地 HTTP 只绑 127.0.0.1，能返回 HTML 页面和 /api/tree JSON。
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
REPO = ROOT
APPS = ROOT / "apps" / "forge-dock"
if str(APPS) not in sys.path:
    sys.path.insert(0, str(APPS))

import skilltree  # noqa: E402
import web_tree  # noqa: E402


def all_leaves(payload):
    out = []
    for pkg in payload.get("packages") or []:
        for br in pkg.get("branches") or []:
            for lf in br.get("leaves") or []:
                out.append((pkg, br, lf))
    return out


def find_leaf(payload, name):
    for pkg, br, lf in all_leaves(payload):
        if lf.get("name") == name:
            return pkg, br, lf
    return None


def fake_snapshot(leaf, success=12, failure=4, range_key="7"):
    names = []
    for key in ("name", "op"):
        val = leaf.get(key)
        if isinstance(val, str) and val.strip():
            names.append(val.strip())
    for val in leaf.get("ops") or []:
        if isinstance(val, str) and val.strip():
            names.append(val.strip())
    names = list(dict.fromkeys(names))
    view = {
        "tools": [{"name": n, "count": success} for n in names],
        "failures": [{"name": n, "count": failure} for n in names],
    }
    return {"updatedAt": "2026-12-31 12:00:00", "windows": {range_key: view}}


def check_payloads():
    for view in ("arch", "packages"):
        payload = web_tree.build_tree_payload(REPO, view=view, heat=False)
        assert payload["ok"] is True
        assert payload["view"] == view
        pkgs = payload["packages"]
        assert len(pkgs) >= 6, (view, len(pkgs))
        leaves = all_leaves(payload)
        assert leaves, view
        assert payload["totalLeaves"] == len(leaves)
        for pkg, br, lf in leaves:
            h = lf.get("_heat")
            assert isinstance(h, dict), lf.get("name")
            assert h["active"] is False and h["level"] is None

    # 架构视图：没有调用频次语义的叶（如契约段、旁路模块）必须标记不适用
    arch = web_tree.build_tree_payload(REPO, view="arch", heat=True, mode="success",
                                       range_key="7", usage_snapshot={})
    not_applicable = [lf for _pkg, _br, lf in all_leaves(arch)
                      if lf.get("_heat", {}).get("applicable") is False]
    assert not_applicable, "应有不参与热力的叶类型"
    for lf in not_applicable:
        assert lf["_heat"]["level"] is None, lf.get("name")
        assert lf.get("kind") in ("segment", "module"), (lf.get("kind"), lf.get("name"))

    # 工具箱叶：成功 12 次 -> 近7天档位 2（5-19）；失败 4 次 -> 档位 2（3-9）
    pkg_tree = web_tree.build_tree_payload(REPO, view="packages", heat=False)
    target = find_leaf(pkg_tree, "sw_forge_new")
    assert target is not None
    leaf = target[2]
    snap = fake_snapshot(leaf, success=12, failure=4)
    ok = web_tree.build_tree_payload(REPO, view="packages", heat=True, mode="success",
                                     range_key="7", usage_snapshot=snap)
    got = find_leaf(ok, "sw_forge_new")[2]["_heat"]
    assert got["applicable"] is True and got["active"] is True
    assert got["count"] == 12, got
    assert got["level"] == skilltree.heat_level(12, "7") == 2, got
    assert got["style"] == skilltree.HEAT_STYLES[2]

    fail = web_tree.build_tree_payload(REPO, view="packages", heat=True, mode="failure",
                                       range_key="7", usage_snapshot=snap)
    got_f = find_leaf(fail, "sw_forge_new")[2]["_heat"]
    assert got_f["count"] == 4, got_f
    assert got_f["level"] == skilltree.failure_heat_level(4, "7") == 2, got_f
    assert got_f["style"] == skilltree.FAIL_HEAT_STYLES[2]

    # 时间窗按近7天/近30天/累计分别取不同数据
    snap_multi = {
        "windows": {
            "7": {"tools": [{"name": "sw_forge_new", "count": 2}], "failures": []},
            "30": {"tools": [{"name": "sw_forge_new", "count": 20}], "failures": []},
            "all": {"tools": [{"name": "sw_forge_new", "count": 120}], "failures": []},
        },
    }
    for rng, expected_count, expected_level in (("7", 2, 1), ("30", 20, 2), ("all", 120, 4)):
        p = web_tree.build_tree_payload(REPO, view="packages", heat=True, mode="success",
                                        range_key=rng, usage_snapshot=snap_multi)
        h = find_leaf(p, "sw_forge_new")[2]["_heat"]
        assert h["count"] == expected_count, (rng, h)
        assert h["level"] == expected_level, (rng, h)
        assert p["usage"]["rangeLabel"] == skilltree.HEAT_RANGE_LABELS[rng]


def check_overview():
    arch = web_tree.build_tree_payload(REPO, view="arch", heat=False)
    pkg = web_tree.build_tree_payload(REPO, view="packages", heat=False)
    snap = {"windows": {"7": {
        "tools": [{"name": "sw_forge_new", "count": 9}, {"name": "extrude", "count": 3}],
        "failures": [{"name": "bad_op", "count": 2}],
    }}}
    ov = web_tree.build_tree_payload(REPO, view="overview", heat=True, mode="success",
                                     range_key="7", usage_snapshot=snap)
    assert ov["ok"] is True and ov["view"] == "overview"
    assert len(ov["layers"]) == len(arch["packages"]) == 6
    assert len(ov["packages"]) == len(pkg["packages"]) == 8
    assert ov["totalLeaves"] == arch["totalLeaves"] == len(all_leaves(arch))
    assert arch["totalLeaves"] >= 408
    assert ov["counts"]["layers"] == 6 and ov["counts"]["packages"] == 8
    for layer in ov["layers"]:
        ui = layer.get("_ui") or {}
        assert ui.get("branches"), layer.get("key")
        assert len(ui.get("topBranches") or []) <= 4
    usage = ov["usage"]
    assert usage["heatmap"] is True
    assert usage["successTotal"] == 12 and usage["failureTotal"] == 2
    assert [row["name"] for row in usage["successTop"][:2]] == ["sw_forge_new", "extrude"]
    assert usage["failureTop"][0]["name"] == "bad_op"

    # 全局概览与能力包视图的汇总计数必须按同一 Beta 规则判定（<10 次为 Beta，10 次解除）
    snap_zero = {"windows": {
        "7": {"tools": [], "failures": []},
        "all": {"tools": [], "failures": []},
    }}
    ov0 = web_tree.build_tree_payload(REPO, view="overview", heat=False, usage_snapshot=snap_zero)
    p0 = web_tree.build_tree_payload(REPO, view="packages", heat=False, usage_snapshot=snap_zero)
    for data in (ov0, p0):
        c = data["counts"]
        assert c["toolBeta"] == c["tools"] and c["toolStable"] == 0, c
        assert c["opBeta"] == c["ops"] - 1 and c["opExp"] == 1 and c["opStable"] == 0, c
    assert ov0["counts"]["opBeta"] == p0["counts"]["opBeta"] == 153
    snap10 = {"windows": {
        "7": {"tools": [{"name": "sw_forge_new", "count": 10}], "failures": []},
        "all": {"tools": [{"name": "sw_forge_new", "count": 10}], "failures": []},
    }}
    ov10 = web_tree.build_tree_payload(REPO, view="overview", heat=False, usage_snapshot=snap10)
    p10 = web_tree.build_tree_payload(REPO, view="packages", heat=False, usage_snapshot=snap10)
    for data in (ov10, p10):
        c = data["counts"]
        assert c["toolStable"] == 1 and c["toolBeta"] == c["tools"] - 1, c
        assert c["opStable"] == 1 and c["opBeta"] == c["ops"] - 2 and c["opExp"] == 1, c
    # 没有 usage 快照时不把任何工具标成 Beta
    nov = web_tree.build_tree_payload(REPO, view="overview", heat=False)
    assert nov["counts"]["toolBeta"] == 0 and nov["counts"]["toolStable"] == nov["counts"]["tools"]

    # overview 支持别名
    alias = web_tree.build_tree_payload(REPO, view="home", heat=False)
    assert alias["view"] == "overview"


def http_get(url):
    with urllib.request.urlopen(url, timeout=10) as resp:
        return resp.status, resp.headers.get("Content-Type", ""), resp.read()


def check_http():
    snap = {"windows": {"7": {"tools": [{"name": "sw_forge_new", "count": 5}], "failures": []}}}
    server = web_tree.TreeWebServer(REPO, usage_provider=lambda: snap)
    url = server.start()
    try:
        assert url.startswith("http://127.0.0.1:"), url
        status, ctype, body = http_get(url)
        assert status == 200 and "text/html" in ctype
        html = body.decode("utf-8")
        assert "SW Forge · 技能树" in html and "/api/tree" in html
        status, ctype, body = http_get(url + "api/health")
        assert status == 200 and json.loads(body.decode("utf-8"))["ok"] is True
        status, ctype, body = http_get(url + "api/tree?view=arch&heat=1&mode=success&range=7")
        assert status == 200 and "application/json" in ctype
        payload = json.loads(body.decode("utf-8"))
        assert payload["ok"] is True and payload["view"] == "arch"
        assert payload["usage"]["heatmap"] is True
        assert len(all_leaves(payload)) == payload["totalLeaves"]
        status, ctype, body = http_get(url + "api/tree?view=packages&heat=1&mode=failure&range=30")
        payload = json.loads(body.decode("utf-8"))
        assert payload["usage"]["mode"] == "failure"
        assert payload["usage"]["rangeLabel"] == skilltree.HEAT_RANGE_LABELS["30"]
        status, ctype, body = http_get(url + "api/tree?view=overview&heat=1&mode=success&range=7")
        payload = json.loads(body.decode("utf-8"))
        assert payload["ok"] is True and payload["view"] == "overview"
        assert len(payload["layers"]) == 6 and len(payload["packages"]) == 8
        assert payload["usage"]["successTotal"] == 5
        assert "全局概览" in html and "全量清单" in html
    finally:
        server.stop()


def main():
    check_payloads()
    check_overview()
    check_http()
    print("PASS test_skill_tree_web")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
