# -*- coding: utf-8 -*-
"""T30 三切片真机回归（需要 SolidWorks 已打开、sw-forge 桥在线且空闲）。

覆盖 ``优化清单-规划明细与规范.md`` §2.1 的 8 项待验：
1. rib 两侧有料 → ``sidesWithMaterial=both`` 且体积增量 > 0；
2. rib 两侧都空（合法筋）→ ``none`` + 反向建议，不因预检阻断；
3. 二次镜像写前拦截 → ``MIRROR_OF_MIRROR``，``data.mirrorTargets`` 命中，特征数不变；
4. 二次镜像 ``force:true`` 放行 → ``targetPrecheck.isMirrorOfMirror=true``，实际出几何；
5. revolve 开口无中心线 → 写前 ``CONTOUR_NOT_CLOSED``，带 ``contourGate.decision=block``；
6. revolve 开口有中心线 → 降级 warn ``CONTOUR_OPEN_AXIS_DEPENDENT`` 且能生成；
7. extrude_thin 开口 → 回包 ``contourGate.decision=warn`` / ``CONTOUR_OPEN_THIN`` 且照常生成；
8. 主链 golden 由 ``scripts\\golden-regression.ps1`` 另行执行对账（本脚本只测 1–7，
   ``--with-golden`` 可顺带拉起 golden，约 25s）。

所有临时件都只在内存中新建、测后 ``close save:false`` 丢弃，不触碰用户已打开文档。

用法：
    python.exe scripts\\regression_t30_three_slices_live.py
    python.exe scripts\\regression_t30_three_slices_live.py --with-golden
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:47901"
ROOT = Path(__file__).resolve().parents[1]


def _post_once(op, args, timeout):
    body = json.dumps({"op": op, "args": args or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + "/op", data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            raise


def call(op, args=None, timeout=240):
    # ForgeDock 的 doc_tree 轮询会抢桥，返回 BUSY 时本请求根本没执行（jobId 是别人的），
    # 等它空下来原样重发即可；不重发会改动用户文档的请求以外的东西。
    resp = None
    t_busy0 = time.time()
    while time.time() - t_busy0 < 120:
        resp = _post_once(op, args, timeout)
        if not is_busy(resp):
            break
        time.sleep(1.0)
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


def is_busy(resp):
    return isinstance(resp, dict) and (resp.get("code") == "BUSY" or resp.get("busy") is True)


def wait_idle(max_wait=120):
    """等桥空闲（别人可能在跑 op）；返回最终 health activeOp 或 None。"""
    t0 = time.time()
    while time.time() - t0 < max_wait:
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=10) as r:
                h = json.loads(r.read().decode("utf-8"))
            active = ((h.get("data") or {}).get("op") or {}).get("name")
            if not active:
                return None
            time.sleep(3)
        except Exception:  # noqa: BLE001
            time.sleep(2)
    return "timeout"


def new_part():
    r = call("new", {"type": "part", "force": True})
    expect(r.get("ok") is True, f"new 失败: {r}")
    title = (r.get("data") or {}).get("title")
    expect(bool(title), f"new 未回标题: {r}")
    return title


def close_part(title):
    c = call("close", {"doc": title, "save": False, "force": True})
    expect(c.get("ok") is True, f"临时件关闭失败 {title}: {c}")


def inspect_part(title):
    ins = call("inspect", {"doc": title, "features": True})
    expect(ins.get("ok") is True, f"inspect 失败: {ins}")
    d = ins.get("data") or {}
    feats = d.get("features") or []
    return d, len(feats), feats


def build_ok(title, steps, label):
    r = call("build", {"doc": title, "atomic": True, "steps": steps})
    expect(r.get("ok") is True, f"[{label}] build 失败: {json.dumps(r, ensure_ascii=False)[:800]}")
    return r


def snapshot_docs():
    st = call("status")
    expect(st.get("ok") is True, f"status 失败: {st}")
    d = st.get("data") or {}
    return (sorted(x.get("title") for x in d.get("documents") or []),
            (d.get("document") or {}).get("title"))


# ---------------------------------------------------------------- 1/2 rib
def build_rib_plate():
    """底板 100×50×12 + Ø30×33 凸台（与 regression_feat_rib_live 同构）。"""
    title = new_part()
    build_ok(title, [
        {"op": "sketch", "on": "top",
         "entities": [{"type": "rectangle", "center": [0, 0], "corner": [50, 25]}]},
        {"op": "extrude", "depth": 12},
    ], "rib_plate")
    sf = call("sketch_face", {
        "doc": title, "face_point_mm": [0, 12, 0], "face_normal": [0, 1, 0],
        "entities": [{"type": "circle", "center": [0, 0], "radius": 15}],
    })
    expect(sf.get("ok") is True, f"凸台草图失败: {sf}")
    build_ok(title, [{"op": "extrude", "depth": 33}], "rib_boss")
    return title


def make_rib_sketch(title, line):
    r = build_ok(title, [{"op": "sketch", "on": "front",
                          "entities": [{"type": "line", "from": line[0], "to": line[1]}]}],
                 "rib_sketch")
    sk = ((r.get("data") or {}).get("created") or [{}])[-1].get("name")
    expect(bool(sk), f"未拿到筋草图名: {r}")
    return sk


def test_rib_both_sides():
    """带凹槽实体：筋画在空槽里，±n 都打到槽壁 → both；实测体积增加。"""
    title = new_part()
    try:
        build_ok(title, [
            {"op": "sketch", "on": "top",
             "entities": [{"type": "rectangle", "center": [0, 0], "corner": [40, 20]}]},
            {"op": "extrude", "depth": 30},
        ], "rib_both_block")
        sf = call("sketch_face", {
            "doc": title, "face_point_mm": [0, 30, 0], "face_normal": [0, 1, 0],
            "entities": [{"type": "rectangle", "center": [0, 0], "corner": [30, 10]}],
        })
        expect(sf.get("ok") is True, f"槽草图失败: {sf}")
        build_ok(title, [{"op": "cut", "depth": 20}], "rib_both_pocket")
        sk = make_rib_sketch(title, [[-30, 15], [30, 15]])
        r = call("feat_rib", {"doc": title, "sketch": sk, "thickness_mm": 4})
        expect(r.get("ok") is True, f"rib both 失败: {json.dumps(r, ensure_ascii=False)[:900]}")
        d = r.get("data") or {}
        pre = d.get("ribMaterialPrecheck") or {}
        expect(pre.get("performed") is True, f"rib both 预检未执行: {pre}")
        expect(pre.get("sidesWithMaterial") == "both",
               f"rib both 材料侧应 both，实际 {pre.get('sidesWithMaterial')}: {pre}")
        expect(isinstance(d.get("volumeDeltaMm3"), (int, float)) and d["volumeDeltaMm3"] > 0,
               f"rib both 体积增量应 >0: {d.get('volumeDeltaMm3')}")
        print("  ok 1 rib 两侧有料: both, ΔV=%.3f" % d["volumeDeltaMm3"])
    finally:
        close_part(title)


def test_rib_none_legal():
    """合法筋：线段在空腔里、两端搭实体 → rays none，仅提示不阻断，照常生成。"""
    title = build_rib_plate()
    try:
        sk = make_rib_sketch(title, [[15, 32], [40, 12]])
        _, count0, _f0 = inspect_part(title)
        r = call("feat_rib", {"doc": title, "sketch": sk, "thickness_mm": 8})
        d = r.get("data") or {}
        pre = d.get("ribMaterialPrecheck") or {}
        expect(pre.get("performed") is True, f"rib none 预检未执行: {pre}")
        expect(pre.get("sidesWithMaterial") == "none",
               f"rib none 材料侧应 none，实际 {pre.get('sidesWithMaterial')}: {pre}")
        advice = " ".join(pre.get("advice") or [])
        expect("reverse_material" in advice and "reverse_thickness" in advice,
               f"rib none 建议缺反向提示: {advice}")
        if r.get("ok") is True:
            expect(isinstance(d.get("volumeDeltaMm3"), (int, float)) and d["volumeDeltaMm3"] > 0,
                   f"rib none 成功但体积增量非正: {d}")
            print("  ok 2 rib 两侧都空: none 仅提示、照常生成 ΔV=%.3f" % d["volumeDeltaMm3"])
        else:
            expect(r.get("code") == "RIB_NOT_CREATED",
                   f"rib none 失败码应 RIB_NOT_CREATED（不是预检阻断）: {r}")
            expect("none" in (r.get("message") or ""),
                   f"rib none 失败文案未带实测 none: {r.get('message')}")
            _, count1, _f1 = inspect_part(title)
            expect(count1 == count0, f"rib none 失败后特征数变化: {count0}->{count1}")
            print("  ok 2 rib 两侧都空: none 仅提示、失败为 RIB_NOT_CREATED 且文案带材料侧")
    finally:
        close_part(title)


# ---------------------------------------------------------------- 3/4 mirror
def build_mirror_part():
    title = new_part()
    try:
        build_ok(title, [
            {"op": "sketch", "on": "top",
             "entities": [{"type": "rectangle", "center": [0, 0], "corner": [40, 20]}]},
            {"op": "extrude", "depth": 12},
        ], "mirror_base")
        build_ok(title, [
            {"op": "sketch", "on": "top",
             "entities": [{"type": "rectangle", "center": [10, 4], "corner": [2, 2]}]},
            {"op": "cut", "depth": 4, "end": "blind"},
        ], "mirror_cut")
        m1 = call("feat_mirror", {"doc": title, "about": "right", "feature": "切除-拉伸1"})
        expect(m1.get("ok") is True, f"首次镜像失败: {json.dumps(m1, ensure_ascii=False)[:800]}")
        mirror_name = (m1.get("data") or {}).get("feature")
        expect(mirror_name == "镜向1", f"首次镜像名应为 镜向1，实际 {mirror_name}")
        return title, mirror_name
    except Exception:
        try:
            close_part(title)
        except Exception:  # noqa: BLE001
            pass
        raise


def test_mirror_of_mirror_precheck():
    title, mirror_name = build_mirror_part()
    try:
        _, count0, _f0 = inspect_part(title)
        r = call("feat_mirror", {"doc": title, "about": "front", "feature": mirror_name})
        _, count1, _f1 = inspect_part(title)
        expect(r.get("ok") is False and r.get("code") == "MIRROR_OF_MIRROR",
               f"二次镜像应被写前拦截: {json.dumps(r, ensure_ascii=False)[:700]}")
        data = r.get("data") or {}
        targets = data.get("mirrorTargets") or []
        expect(any(t.get("name") == mirror_name for t in targets if isinstance(t, dict)),
               f"data.mirrorTargets 未命中 {mirror_name}: {data}")
        expect(count1 == count0, f"被拦截后特征数应不变: {count0}->{count1}")
        print("  ok 3 二次镜像写前拦截: MIRROR_OF_MIRROR, mirrorTargets 命中, 特征数 %d" % count1)
    finally:
        close_part(title)


def test_mirror_of_mirror_force():
    title, mirror_name = build_mirror_part()
    try:
        _, count0, _f0 = inspect_part(title)
        r = call("feat_mirror", {"doc": title, "about": "front",
                                 "feature": mirror_name, "force": True})
        expect(r.get("ok") is True, f"二次镜像 force 未放行: {json.dumps(r, ensure_ascii=False)[:800]}")
        d = r.get("data") or {}
        pre = d.get("targetPrecheck") or {}
        expect(pre.get("isMirrorOfMirror") is True,
               f"force 回包 targetPrecheck.isMirrorOfMirror 应 true: {pre}")
        expect(isinstance(d.get("volumeDeltaMm3"), (int, float)) and abs(d["volumeDeltaMm3"]) > 1e-6,
               f"force 放行后应真出几何（体积变化非零）: {d}")
        _, count1, _f1 = inspect_part(title)
        expect(count1 == count0 + 1, f"force 放行后特征数应 +1: {count0}->{count1}")
        print("  ok 4 二次镜像 force 放行: targetPrecheck=true, 新镜像 %s, 特征数 %d"
              % (d.get("feature"), count1))
    finally:
        close_part(title)


# ---------------------------------------------------------------- 5/6 revolve
OPEN4 = [
    {"type": "line", "from": [10, 0], "to": [25, 0]},
    {"type": "line", "from": [25, 0], "to": [25, 10]},
    {"type": "line", "from": [25, 10], "to": [15, 10]},
    {"type": "line", "from": [15, 10], "to": [15, 5]},
]


def test_revolve_open_without_centerline():
    title = new_part()
    try:
        _, count0, _f0 = inspect_part(title)
        r = call("build", {"doc": title, "atomic": True, "steps": [
            {"op": "sketch", "on": "front", "entities": OPEN4},
            {"op": "revolve", "angle": 360},
        ]})
        expect(r.get("ok") is False and r.get("code") == "CONTOUR_NOT_CLOSED",
               f"revolve 无中心线开口应写前拦截，实际: {json.dumps(r, ensure_ascii=False)[:700]}")
        data = r.get("data") or {}
        err = data.get("errorData") or {}
        gate = err.get("contourGate") or {}
        expect(gate.get("decision") == "block" and gate.get("code") == "CONTOUR_NOT_CLOSED",
               f"contourGate 应 block/CONTOUR_NOT_CLOSED: {gate}")
        expect(gate.get("hasCenterline") is False, f"hasCenterline 应 False: {gate}")
        expect(gate.get("openEndpointCount") == 2,
               f"断口数应与 4 段开口折线一致（2 个开放端点），实际 {gate.get('openEndpointCount')}")
        _, count1, feats1 = inspect_part(title)
        expect(count1 == count0, f"被拦截后不应残留特征: {count0}->{count1}")
        names1 = [str(f.get("name") or "") for f in feats1 if isinstance(f, dict)]
        expect(not any("旋转" in n or "Revolve" in n for n in names1),
               f"被拦截后不应有旋转特征: {names1}")
        # 拦截必须发生在 COM 之前：created 只含草图、且草图已随 build 回滚
        expect([c.get("op") for c in (data.get("created") or [])] == ["sketch"],
               f"created 应只有 sketch: {data.get('created')}")
        print("  ok 5 revolve 无中心线开口: CONTOUR_NOT_CLOSED/block, 断口 2, 特征数不变 %d" % count1)
    finally:
        close_part(title)


def test_revolve_open_with_centerline():
    title = new_part()
    try:
        entities = [
            {"type": "line", "from": [0, 0], "to": [0, 10]},
            {"type": "line", "from": [0, 10], "to": [10, 10]},
            {"type": "line", "from": [10, 10], "to": [10, 5]},
            {"type": "line", "from": [10, 5], "to": [10, 0]},
            {"type": "centerline", "from": [-5, 0], "to": [20, 0]},
        ]
        r = call("build", {"doc": title, "atomic": True, "steps": [
            {"op": "sketch", "on": "front", "entities": entities},
            {"op": "revolve", "angle": 360},
        ]})
        expect(r.get("ok") is True, f"revolve 有中心线应放行生成: {json.dumps(r, ensure_ascii=False)[:900]}")
        created = (r.get("data") or {}).get("created") or []
        rev = created[-1] or {}
        gate = rev.get("contourGate") or {}
        expect(gate.get("decision") == "warn" and gate.get("code") == "CONTOUR_OPEN_AXIS_DEPENDENT",
               f"有了中心线应降级 CONTOUR_OPEN_AXIS_DEPENDENT: {gate}")
        expect(gate.get("hasCenterline") is True, f"hasCenterline 应 True: {gate}")
        ins, _, _feats = inspect_part(title)
        solids = ins.get("solidCount")
        vol = ins.get("volume_mm3")
        expect(solids == 1 and isinstance(vol, (int, float)) and vol > 0,
               f"revolve 应生成单实体正体积: solids={solids}, volume={vol}")
        print("  ok 6 revolve 有中心线降级: warn/CONTOUR_OPEN_AXIS_DEPENDENT, 生成实体 V=%.3f" % vol)
    finally:
        close_part(title)


# ---------------------------------------------------------------- 7 thin
def test_extrude_thin_open():
    title = new_part()
    try:
        r = call("build", {"doc": title, "atomic": True, "steps": [
            {"op": "sketch", "on": "front", "entities": [
                {"type": "line", "from": [0, 0], "to": [20, 0]},
                {"type": "line", "from": [20, 0], "to": [20, 10]},
                {"type": "line", "from": [20, 10], "to": [0, 10]},
            ]},
            {"op": "extrude", "thin": True, "thickness": 2, "depth": 10},
        ]})
        expect(r.get("ok") is True, f"extrude_thin 开口应照常生成: {json.dumps(r, ensure_ascii=False)[:900]}")
        created = (r.get("data") or {}).get("created") or []
        thin = created[-1] or {}
        gate = thin.get("contourGate") or {}
        expect(gate.get("decision") == "warn" and gate.get("code") == "CONTOUR_OPEN_THIN",
               f"薄壁开口应 warn/CONTOUR_OPEN_THIN: {gate}")
        ins, _, _feats = inspect_part(title)
        vol = ins.get("volume_mm3")
        expect(isinstance(vol, (int, float)) and vol > 0,
               f"薄壁开口应生成正体积实体: volume={vol}")
        print("  ok 7 extrude_thin 开口: warn/CONTOUR_OPEN_THIN, 生成 V=%.3f" % vol)
    finally:
        close_part(title)


def main():
    with_golden = "--with-golden" in sys.argv
    active = wait_idle(max_wait=30)
    if active:
        print("SKIP T30 live: bridge busy (%s)，等空闲后重跑" % active)
        return 2
    st = call("status")
    if not st.get("ok"):
        print("SKIP T30 live: 桥/status 不可用: %s" % json.dumps(st, ensure_ascii=False))
        return 2
    docs0, active0 = snapshot_docs()
    cases = [
        ("1 rib 两侧有料", test_rib_both_sides),
        ("2 rib 两侧都空", test_rib_none_legal),
        ("3 二次镜像拦截", test_mirror_of_mirror_precheck),
        ("4 二次镜像 force", test_mirror_of_mirror_force),
        ("5 revolve 开口无中心线", test_revolve_open_without_centerline),
        ("6 revolve 开口有中心线", test_revolve_open_with_centerline),
        ("7 extrude_thin 开口", test_extrude_thin_open),
    ]
    failed = 0
    for name, fn in cases:
        print("RUN", name)
        try:
            fn()
        except AssertionError as exc:
            failed += 1
            print("FAIL %s: %s" % (name, exc))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("ERROR %s: %s: %s" % (name, type(exc).__name__, exc))
    docs1, active1 = snapshot_docs()
    if docs1 == docs0 and active1 == active0:
        print("OK 用户文档与活动文档保持不变（%d 个）" % len(docs1))
    else:
        failed += 1
        print("FAIL 文档集合/活动文档变化: %s/%s -> %s/%s" % (docs0, active0, docs1, active1))
    if with_golden and failed == 0:
        print("RUN golden-regression.ps1")
        p = subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(ROOT / "scripts" / "golden-regression.ps1")],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        tail = "\n".join((p.stdout or "").splitlines()[-12:])
        print(tail)
        if p.returncode != 0 or "PASS：6 步" not in (p.stdout or ""):
            failed += 1
            print("FAIL 8 golden-regression.ps1 rc=%s stderr=%s" % (p.returncode, (p.stderr or "")[-300:]))
        else:
            print("  ok 8 golden-regression.ps1 6 步体积/bbox 全部与基线一致")
    total = len(cases) + (1 if with_golden else 0) + 1
    passed = total - failed
    print("T30 three slices live regression: %d/%d PASS%s"
          % (passed, total, "" if with_golden else "（golden 未跑，--with-golden 可带）"))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())