# -*- coding: utf-8 -*-
"""异形孔向导（HoleWzd）回归：tap/pipetap 真向导 + 孔位草图清理 + 改名前置校验。

用法（需要 SolidWorks 已打开、sw-forge 桥在线）：
    D:\\Python\\python.exe scripts\\regression_hole_wizard.py

流程（临时空白件，结束不保存直接关件）：
  1. 80x40x30 方块（96000 mm^3）
  2. hole_wizard tap M6 blind depth15/thread12 -> 必须 toolbox-wizard
  3. hole_wizard pipetap Rc3/8 blind depth15/thread14 -> 必须 toolbox-wizard
  4. hole_wizard tap/pipetap 底孔深==螺纹深 -> 必须 BAD_REQUEST 且不改几何
  5. feat_rename 混合合法/非法目标名 -> 整单拒绝、附安全名建议、树不被改了一半
  6. feat_rename 合法改 HoleWzd 特征+孔位草图名 -> 体积不变
  7. sketch_cleanup dry_run -> 孔位草图不再误报，orphans=[]
  8. 最终实体/体积/HoleWzd 数量校验
"""
import json
import math
import time
import traceback
import urllib.request

BASE = "http://127.0.0.1:47901"


def call(op, args, timeout=900):
    body = json.dumps({"op": op, "args": args}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + "/op", data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.loads(r.read().decode("utf-8"))
    if isinstance(resp, dict) and resp.get("pending"):
        jid = resp.get("jobId")
        t0 = time.time()
        while time.time() - t0 < timeout:
            with urllib.request.urlopen(BASE + "/job?jobId=%s&wait=120" % jid,
                                        timeout=timeout + 60) as r:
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


def data_of(reply):
    return (reply or {}).get("data") if isinstance(reply, dict) else None


def require_ok(op, args, label, timeout=900):
    r = call(op, args, timeout=timeout)
    if not isinstance(r, dict) or r.get("ok") is not True:
        raise AssertionError("%s: op FAILED code=%s message=%s" % (
            label, (r or {}).get("code"), (r or {}).get("message")))
    d = data_of(r)
    if not isinstance(d, dict):
        raise AssertionError("%s: 回包没有 data: %r" % (label, r))
    return d


def require_err(op, args, code, label):
    r = call(op, args)
    if not isinstance(r, dict) or r.get("ok") is not False:
        raise AssertionError("%s: 期望失败 %s，实际 %r" % (label, code, (r or {}).get("ok")))
    if r.get("code") != code:
        raise AssertionError("%s: 期望 code=%s，实际 %s（%s）" % (
            label, code, r.get("code"), r.get("message")))
    return r


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def close_enough(actual, expected, tol, label):
    check(isinstance(actual, (int, float)), "%s: 非数值 %r" % (label, actual))
    check(abs(float(actual) - expected) <= tol,
          "%s: 实际 %.6f 与期望 %.6f 差超过 %.6f" % (label, actual, expected, tol))


def names_of(ins):
    return {str(f.get("name")) for f in (ins.get("features") or []) if isinstance(f, dict)}


def main():
    h = require_ok("status", {}, "status")
    check(str(h.get("sw") or "") not in ("", "未连接"), "status: SolidWorks 未连接")
    print("[0] bridge/SW status OK", flush=True)

    doc = None
    try:
        made = require_ok("new", {"type": "part", "force": True}, "new")
        doc = str(made.get("title") or made.get("path") or "")
        check(bool(doc), "new: 没拿到文档名: %s" % json.dumps(made, ensure_ascii=False)[:400])
        print("[1] temp doc = %s" % doc, flush=True)

        b = require_ok("build", {"doc": doc, "atomic": True, "steps": [
            {"op": "sketch", "on": "front",
             "entities": [{"type": "rectangle", "corner": [-40, -20, 0],
                           "opposite": [40, 20, 0]}]},
            {"op": "extrude", "sketch": "草图1", "depth": 30},
        ]}, "build block")
        close_enough(b.get("volume_mm3"), 96000.0, 1.0, "block volume")
        bb = b.get("bbox") or {}
        size = bb.get("size_mm") or []
        check(len(size) == 3 and abs(size[0] - 80) < 0.2 and abs(size[1] - 40) < 0.2
              and abs(size[2] - 30) < 0.2, "block bbox 不对: %s" % size)
        mn = bb.get("min_mm") or [-40, -20, 0]
        mx = bb.get("max_mm") or [40, 20, 30]
        cx, cy = (mn[0] + mx[0]) / 2.0, (mn[1] + mx[1]) / 2.0
        top_z = mx[2]
        p_m6 = [cx - 20.0, cy, top_z]
        p_rc = [cx + 15.0, cy, top_z]
        face_pt = [cx, cy, top_z]
        print("[2] block 80x40x30, top_z=%.3f, p_m6=%s p_rc=%s" % (top_z, p_m6, p_rc), flush=True)

        # 2) M6 tap blind 15/12
        hw1 = require_ok("hole_wizard", {
            "doc": doc, "type": "tap", "size": "M6", "end": "blind",
            "depth_mm": 15, "thread_depth_mm": 12,
            "positions": [p_m6], "face_point_mm": face_pt, "face_normal": [0, 0, 1],
            "fallback": False,
        }, "hole_wizard M6 tap", timeout=1200)
        check(hw1.get("engine") == "toolbox-wizard", "M6 未走真向导: %s" % hw1.get("engine"))
        check(hw1.get("type") == "tap" and hw1.get("end") == "blind", "M6 回包类型/端条件不对")
        check((hw1.get("verify") or {}).get("ok") is True, "M6 自校验未通过: %s" % hw1.get("verify"))
        check(bool(hw1.get("feature")) and bool(hw1.get("sketch")), "M6 缺 feature/sketch 名")
        dV1 = float(hw1.get("volumeDeltaMm3"))
        check(-340.0 <= dV1 <= -270.0, "M6 dV 超出预期范围: %.3f" % dV1)
        tp1 = hw1.get("threadProps") or {}
        check(tp1.get("Type") == 46, "M6 threadProps.Type=%s（期望 46）" % tp1.get("Type"))
        close_enough(tp1.get("TapDrillDiameter"), 0.005, 1e-4, "M6 TapDrillDiameter")
        close_enough(tp1.get("ThreadDepth"), 0.012, 1e-4, "M6 ThreadDepth")
        close_enough(tp1.get("ThreadDiameter"), 0.006, 1e-4, "M6 ThreadDiameter")
        check(tp1.get("CosmeticThreadType") == 1, "M6 CosmeticThreadType=%s" % tp1.get("CosmeticThreadType"))
        print("[3] M6 tap PASS: feature=%s sketch=%s dV=%.3f" % (
            hw1["feature"], hw1["sketch"], dV1), flush=True)

        # 3) Rc3/8 pipetap blind 15/14
        hw2 = require_ok("hole_wizard", {
            "doc": doc, "type": "pipetap", "size": "Rc3/8", "end": "blind",
            "depth_mm": 15, "thread_depth_mm": 14,
            "positions": [p_rc], "face_point_mm": face_pt, "face_normal": [0, 0, 1],
            "fallback": False,
        }, "hole_wizard Rc3/8 pipetap", timeout=1200)
        check(hw2.get("engine") == "toolbox-wizard", "Rc3/8 未走真向导: %s" % hw2.get("engine"))
        check(hw2.get("type") == "pipetap" and hw2.get("end") == "blind", "Rc3/8 回包类型/端条件不对")
        check((hw2.get("verify") or {}).get("ok") is True, "Rc3/8 自校验未通过: %s" % hw2.get("verify"))
        check(bool(hw2.get("feature")) and bool(hw2.get("sketch")), "Rc3/8 缺 feature/sketch 名")
        dV2 = float(hw2.get("volumeDeltaMm3"))
        check(-3250.0 <= dV2 <= -2850.0, "Rc3/8 dV 超出预期范围: %.3f" % dV2)
        tp2 = hw2.get("threadProps") or {}
        check(tp2.get("Type") == 37, "Rc3/8 threadProps.Type=%s（期望 37）" % tp2.get("Type"))
        close_enough(tp2.get("TapDrillDiameter"), 0.0143, 1e-4, "Rc3/8 TapDrillDiameter")
        close_enough(tp2.get("ThreadDepth"), 0.014, 1e-4, "Rc3/8 ThreadDepth")
        check(tp2.get("CosmeticThreadType") == 1, "Rc3/8 CosmeticThreadType=%s" % tp2.get("CosmeticThreadType"))
        print("[4] Rc3/8 pipetap PASS: feature=%s sketch=%s dV=%.3f" % (
            hw2["feature"], hw2["sketch"], dV2), flush=True)

        # 4) 底孔深 == 螺纹深：参数层拒绝，不改几何
        ins_pre = require_ok("inspect", {"doc": doc, "features": True, "diag": "off"}, "inspect pre guard")
        r_bad = require_err("hole_wizard", {
            "doc": doc, "type": "pipetap", "size": "Rc3/8", "end": "blind",
            "depth_mm": 14, "thread_depth_mm": 14,
            "positions": [[cx - 5.0, cy, top_z]], "face_point_mm": face_pt,
            "face_normal": [0, 0, 1], "fallback": False,
        }, "BAD_REQUEST", "equal depth guard")
        check("必须大于" in str(r_bad.get("message")), "equal-depth 报错文案缺提示: %s" % r_bad.get("message"))
        ins_post = require_ok("inspect", {"doc": doc, "features": True, "diag": "off"}, "inspect post guard")
        close_enough(ins_post.get("volume_mm3"), float(ins_pre.get("volume_mm3")), 1e-4, "guard volume unchanged")
        check(ins_post.get("treeNodeCount") == ins_pre.get("treeNodeCount"), "guard tree count changed")
        print("[5] equal-depth guard PASS (BAD_REQUEST, geometry untouched)", flush=True)

        # 5) 混合合法/非法改名：整单拒绝并给安全名建议，不允许改一半
        old_names = names_of(ins_post)
        f1, s1 = hw1["feature"], hw1["sketch"]
        r_rename_bad = require_err("feat_rename", {
            "doc": doc,
            "renames": [
                {"from": f1, "to": "T_M6_螺纹孔"},
                {"from": s1, "to": "坏/名字"},
            ],
        }, "BAD_REQUEST", "mixed invalid rename")
        msg = str(r_rename_bad.get("message"))
        check("建议→坏-名字" in msg, "非法改名报错缺安全名建议: %s" % msg)
        ins_after_bad = require_ok("inspect", {"doc": doc, "features": True, "diag": "off"},
                                   "inspect after bad rename")
        check(f1 in names_of(ins_after_bad), "混合非法改名把合法那条也改掉了（改了一半）")
        print("[6] mixed invalid rename PASS (atomic reject + suggestion)", flush=True)

        # 6) 合法改 HoleWzd 特征与顶层孔位草图名
        pairs = [
            {"from": hw1["sketch"], "to": "T_M6_孔位草图"},
            {"from": hw1["feature"], "to": "T_M6_螺纹孔"},
            {"from": hw2["sketch"], "to": "T_Rc3-8_孔位草图"},
            {"from": hw2["feature"], "to": "T_Rc3-8_螺纹孔"},
        ]
        rn = require_ok("feat_rename", {"doc": doc, "renames": pairs}, "valid rename")
        check(len(rn.get("renamed") or []) == 4 and not (rn.get("failed") or []),
              "合法改名条数不对: %s" % json.dumps(rn, ensure_ascii=False)[:500])
        close_enough(rn.get("volumeDeltaMm3") or 0.0, 0.0, 1e-4, "rename volumeDelta")

        # 7) sketch_cleanup：两张孔位草图必须算已消耗，不能误报孤儿
        sc = require_ok("sketch_cleanup", {"doc": doc, "dry_run": True}, "sketch_cleanup dry")
        check(sc.get("orphans") == [], "sketch_cleanup 仍报孤儿: %s" % sc.get("orphans"))
        check(sc.get("sketchCount") == sc.get("consumedCount"),
              "sketchCount=%s != consumedCount=%s" % (sc.get("sketchCount"), sc.get("consumedCount")))
        check(sc.get("sketchCount") == 3, "期望 3 张草图（基体+2 孔位），实际 %s" % sc.get("sketchCount"))
        print("[7] sketch_cleanup PASS: sketch=%s consumed=%s orphans=%s" % (
            sc.get("sketchCount"), sc.get("consumedCount"), sc.get("orphans")), flush=True)

        # 8) 最终几何 + HoleWzd 数量
        ins = require_ok("inspect", {"doc": doc, "features": True, "diag": "off"}, "final inspect")
        close_enough(ins.get("volume_mm3"), 96000.0 + dV1 + dV2, 1.0, "final volume")
        check(ins.get("solidCount") == 1, "final solidCount=%s" % ins.get("solidCount"))
        feats = ins.get("features") or []
        hw_count = sum(1 for f in feats if isinstance(f, dict) and f.get("type") == "HoleWzd")
        check(hw_count == 2, "HoleWzd 数量=%s（期望 2）" % hw_count)
        final_names = names_of(ins)
        for want in ("T_M6_螺纹孔", "T_M6_孔位草图", "T_Rc3-8_螺纹孔", "T_Rc3-8_孔位草图"):
            check(want in final_names, "改名后树里找不到 %s" % want)
        print("[8] final inspect PASS: vol=%.3f HoleWzd=%d" % (ins.get("volume_mm3"), hw_count), flush=True)

        print("REGRESSION HOLE WIZARD: PASS", flush=True)
    finally:
        if doc:
            try:
                call("close", {"doc": doc, "save": False, "force": True})
                print("[cleanup] closed %s (no save)" % doc, flush=True)
            except Exception:  # noqa: BLE001
                print("[cleanup] close failed:\n" + traceback.format_exc(), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print("REGRESSION HOLE WIZARD: FAIL")
        traceback.print_exc()
        raise SystemExit(1)