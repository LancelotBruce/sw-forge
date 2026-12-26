# -*- coding: utf-8 -*-
"""T24 feat_rib 多情形真机回归（需要 SolidWorks 已打开、sw-forge 桥在线）。

覆盖：右手/左手筋、reverse_material、整草图/单段/全段选择、单双侧、
reverse_thickness、拔模、非法 selection，以及失败/拒绝不留下特征或改体积。
每个用例新建空白临时件，结束丢弃关闭；不触碰用户已打开文档。

用法：
    D:\\Python\\python.exe scripts\\regression_feat_rib_live.py
"""
from __future__ import annotations

import json
import time
import urllib.request

BASE = "http://127.0.0.1:47901"
EXPECT_DELTA_TWO_SIDED = 2028.9420422731
TOL = 1e-3


def call(op, args=None, timeout=240):
    body = json.dumps({"op": op, "args": args or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + "/op", data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.loads(r.read().decode("utf-8"))
    if isinstance(resp, dict) and resp.get("pending"):
        jid = resp.get("jobId")
        t0 = time.time()
        while time.time() - t0 < timeout:
            with urllib.request.urlopen(BASE + "/job?jobId=%s&wait=120" % jid, timeout=timeout + 60) as r:
                j = json.loads(r.read().decode("utf-8"))
            d = j.get("data") if isinstance(j, dict) else None
            if not isinstance(d, dict):
                d = {}
            if d.get("result") is not None:
                return d["result"]
            state = d.get("state") or d.get("status")
            if state in ("done", "error", "failed") or (isinstance(j, dict) and j.get("ok") is False):
                return d.get("result") or j
        return {"ok": False, "code": "TIMEOUT", "message": "job poll timeout"}
    return resp


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def doc_snapshot(title):
    t = call("doc_tree", {"doc": title})
    expect(t.get("ok") is True, f"doc_tree 失败: {t}")
    nodes = (t.get("data") or {}).get("nodes") or []
    names = [(n.get("name"), n.get("kind"), n.get("type")) for n in nodes]
    ins = call("inspect", {"doc": title, "features": True})
    expect(ins.get("ok") is True, f"inspect 失败: {ins}")
    vol = (ins.get("data") or {}).get("volume_mm3")
    return names, nodes, vol


def make_part(line):
    made = call("new", {"type": "part", "force": True})
    title = (made.get("data") or {}).get("title")
    expect(made.get("ok") is True and title, f"new 失败: {made}")
    r = call("build", {"doc": title, "atomic": True, "steps": [
        {"op": "sketch", "on": "top",
         "entities": [{"type": "rectangle", "center": [0, 0], "corner": [50, 25]}]},
        {"op": "extrude", "depth": 12},
    ]})
    expect(r.get("ok") is True, f"底板 build 失败: {r}")
    sf = call("sketch_face", {
        "doc": title, "face_point_mm": [0, 12, 0], "face_normal": [0, 1, 0],
        "entities": [{"type": "circle", "center": [0, 0], "radius": 15}],
    })
    expect(sf.get("ok") is True, f"sketch_face 失败: {sf}")
    r = call("build", {"doc": title, "atomic": True, "steps": [{"op": "extrude", "depth": 33}]})
    expect(r.get("ok") is True, f"凸台 build 失败: {r}")
    r = call("build", {"doc": title, "atomic": True, "steps": [
        {"op": "sketch", "on": "front",
         "entities": [{"type": "line", "from": line[0], "to": line[1]}]},
    ]})
    expect(r.get("ok") is True, f"筋草图 build 失败: {r}")
    sk = ((r.get("data") or {}).get("created") or [{}])[-1].get("name")
    expect(sk, f"未拿到筋草图名: {r}")
    return title, sk


def run_case(name, line, extra, expect_ok=True, expect_code=None, expect_delta=None):
    title, sk = make_part(line)
    try:
        before_names, _, before_vol = doc_snapshot(title)
        args = {"doc": title, "sketch": sk, "thickness_mm": 8}
        args.update(extra)
        r = call("feat_rib", args)
        after_names, after_nodes, after_vol = doc_snapshot(title)
        if expect_ok:
            expect(r.get("ok") is True, f"[{name}] 期望成功，实际 {r}")
            d = r.get("data") or {}
            expect(d.get("featureType") == "Rib", f"[{name}] featureType 非 Rib: {d}")
            expect(d.get("selection"), f"[{name}] 缺 selection: {d}")
            delta = d.get("volumeDeltaMm3")
            expect(isinstance(delta, (int, float)) and delta > 0,
                   f"[{name}] 体积增量非正: {d}")
            if expect_delta is not None:
                expect(abs(delta - expect_delta) <= TOL,
                       f"[{name}] 体积增量 {delta} 与期望 {expect_delta} 不符")
            rib = d.get("feature")
            rib_nodes = [n for n in after_nodes if n.get("name") == rib and n.get("type") == "Rib"]
            expect(len(rib_nodes) == 1, f"[{name}] 树中找不到新增 Rib {rib}: {after_names}")
            child_names = [c.get("name") for c in (rib_nodes[0].get("children") or [])]
            expect(sk in child_names,
                   f"[{name}] 筋子树中未见草图 {sk}: {child_names}")
            expect(abs(after_vol - before_vol - delta) <= 0.05,
                   f"[{name}] 回读体积与 delta 不符: {before_vol} + {delta} vs {after_vol}")
            print(f"  ok {name}: rib={rib} via={d.get('selection')} delta={delta:.4f}")
            return d
        expect(r.get("ok") is False, f"[{name}] 期望失败，实际 {r}")
        if expect_code:
            expect(r.get("code") == expect_code,
                   f"[{name}] 期望 code={expect_code}，实际 {r.get('code')}: {r.get('message')}")
        expect(before_names == after_names,
               f"[{name}] 失败/拒绝后特征树变化: {before_names} -> {after_names}")
        expect(abs(after_vol - before_vol) <= 1e-6,
               f"[{name}] 失败/拒绝后体积变化: {before_vol} -> {after_vol}")
        print(f"  ok {name}: {r.get('code')} 未留下特征/体积变化")
        return r
    finally:
        c = call("close", {"doc": title, "save": False})
        expect(c.get("ok") is True, f"[{name}] 临时件关闭失败: {c}")


def main():
    st0 = call("status")
    expect(st0.get("ok") is True, f"桥不可用: {st0}")
    docs0 = sorted(d.get("title") for d in (st0.get("data") or {}).get("documents") or [])
    active0 = ((st0.get("data") or {}).get("document") or {}).get("title")

    right = [[15, 32], [40, 12]]
    left = [[-15, 32], [-40, 12]]

    run_case("right_default_sketch", right, {}, expect_delta=EXPECT_DELTA_TWO_SIDED)
    run_case("left_default_fails_cleanly", left, {}, expect_ok=False, expect_code="RIB_NOT_CREATED")
    run_case("left_reverse_material", left, {"reverse_material": True},
             expect_delta=EXPECT_DELTA_TWO_SIDED)
    run_case("right_single_sided", right, {"is_2sided": False})
    run_case("right_single_reverse_thickness", right,
             {"is_2sided": False, "reverse_thickness": True})
    run_case("right_draft", right,
             {"draft": True, "draft_angle_deg": 1.0, "draft_outward": True})
    run_case("right_segment1", right, {"selection": "segment", "reference_edge_index": 1},
             expect_delta=EXPECT_DELTA_TWO_SIDED)
    run_case("right_segments", right, {"selection": "segments"},
             expect_delta=EXPECT_DELTA_TWO_SIDED)
    run_case("invalid_selection_rejected", right, {"selection": "edge"},
             expect_ok=False, expect_code="BAD_REQUEST")

    st1 = call("status")
    docs1 = sorted(d.get("title") for d in (st1.get("data") or {}).get("documents") or [])
    active1 = ((st1.get("data") or {}).get("document") or {}).get("title")
    expect(docs1 == docs0, f"测试后文档集合变化: {docs0} -> {docs1}")
    expect(active1 == active0, f"测试后活动文档变化: {active0} -> {active1}")
    print("PASS regression_feat_rib_live (9 cases; 用户文档与活动文档已恢复)")


if __name__ == "__main__":
    main()