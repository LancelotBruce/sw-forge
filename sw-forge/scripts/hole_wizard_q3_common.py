# -*- coding: utf-8 -*-
"""hole_wizard Q3 回归的共用夹具（桥调用、临时方块、打孔、收尾校验）。

拆分动机（2026-12-31 实测）：原单脚本 regression_hole_wizard_q3.py 一轮跑 18 次
`hole_wizard`（17 个 HoleWzd + 1 个几何回落），无争用空档里 903.8s 仍未跑完。
按 SW2024 SP0.1 实测口径，单次 HoleWzd（工具箱向导建特征）约 50s，脚本一次跑满
17 个必然超窗。处置不是抬超时额度，而是按竖列拆段，各段自己拿读数：

  regression_hole_wizard_q3_cbcs.py     柱沉/锥沉 M8 x 3 端条件（6 个 HoleWzd）
  regression_hole_wizard_q3_356.py      普通孔 356/357/355（7 个 HoleWzd）
  regression_hole_wizard_q3_override.py 覆盖 / 配合用例（4 个 HoleWzd）
  regression_hole_wizard_q3_guard.py    非法组合 + force_geometry 几何回落

各段独立建临时件、独立 dev_close 删件，互不依赖；段内体积门用
`192000 + 本段 dV 之和` 自洽，不跨段累加。
"""

import json
import os
import time
import traceback
import urllib.request

BASE = "http://127.0.0.1:47901"
WORK = os.environ.get("SW_FORGE_WORK", r"C:\Temp\internal\work")

BLOCK_VOLUME_MM3 = 192000.0
BLOCK_SIZE_MM = [120, 80, 20]
BLOCK_DEPTH_MM = 20.0


def call(op, args, timeout=300):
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


class Fixture(object):
    """一段 Q3 回归的临时件夹具：建 120x80x20 方块，按序打孔，收尾校验后删件。"""

    def __init__(self, name, purpose, tag):
        self.name = name
        self.purpose = purpose
        self.tag = tag
        self.doc = None
        self.card_path = None
        self.z = BLOCK_DEPTH_MM
        self.face = [0, 0, BLOCK_DEPTH_MM]
        self.normal = [0, 0, 1]
        self.dvs = []
        self._x, self._y, self._i = -48.0, -30.0, 0

    # -- 生命周期 -------------------------------------------------------
    def __enter__(self):
        st = require_ok("status", {}, "status")
        check(str(st.get("sw") or "") not in ("", "未连接"), "status: SolidWorks 未连接")
        print("[0] bridge/SW status OK", flush=True)

        made = require_ok("dev_new", {"name": self.name, "purpose": self.purpose}, "dev_new")
        self.doc = str(made.get("title") or made.get("path") or made.get("doc") or "")
        check(bool(self.doc), "dev_new: 没拿到文档名: %s" % json.dumps(made, ensure_ascii=False)[:400])
        self.card_path = os.path.join(WORK, "cards", self.doc + ".json")
        os.makedirs(os.path.dirname(self.card_path), exist_ok=True)
        card = {"version": 1, "part": self.doc, "solidCount": 1, "features": ["基体", "HoleWzd"],
                "volumeMm3": 0, "volumeTolPct": 5, "bboxMm": BLOCK_SIZE_MM,
                "note": self.purpose}
        with open(self.card_path, "w", encoding="utf-8") as f:
            json.dump(card, f, ensure_ascii=False, indent=2)
        print("[1] temp doc = %s" % self.doc, flush=True)

        b = require_ok("build", {"doc": self.doc, "atomic": True, "steps": [
            {"op": "sketch", "on": "front",
             "entities": [{"type": "rectangle", "corner": [-60, -40, 0],
                           "opposite": [60, 40, 0]}]},
            {"op": "extrude", "sketch": "草图1", "depth": int(BLOCK_DEPTH_MM)},
        ]}, "build block")
        close_enough(b.get("volume_mm3"), BLOCK_VOLUME_MM3, 1.0, "block volume")
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.doc:
            try:
                r = call("dev_close", {"doc": self.doc, "delete": True})
                print("[cleanup] dev_close ok=%s code=%s" % (r.get("ok"), r.get("code")), flush=True)
            except Exception:  # noqa: BLE001
                print("[cleanup] dev_close failed:\n" + traceback.format_exc(), flush=True)
        if self.card_path and os.path.exists(self.card_path):
            try:
                os.remove(self.card_path)
                print("[cleanup] card removed", flush=True)
            except Exception:  # noqa: BLE001
                print("[cleanup] card remove failed:\n" + traceback.format_exc(), flush=True)
        return False

    # -- 打孔 -----------------------------------------------------------
    def next_pos(self):
        if self._i and self._i % 5 == 0:
            self._x, self._y = -48.0, self._y + 20.0
        p = [self._x, self._y, self.z]
        self._x += 24.0
        self._i += 1
        return [p]

    def hole(self, label, args, expect_engine="toolbox-wizard", expect_dv=None, tol=None,
             pos=None):
        a = {"doc": self.doc, "positions": pos if pos is not None else self.next_pos(),
             "face_point_mm": self.face, "face_normal": self.normal, "fallback": False}
        a.update(args)
        d = require_ok("hole_wizard", a, label, timeout=900)
        check(d.get("engine") == expect_engine,
              "%s: engine=%s（期望 %s）" % (label, d.get("engine"), expect_engine))
        dV = d.get("volumeDeltaMm3")
        check(isinstance(dV, (int, float)) and dV < 0, "%s: volumeDeltaMm3=%r" % (label, dV))
        if expect_dv is not None:
            close_enough(dV, expect_dv, tol or 80.0, label + " dV")
        if expect_engine == "toolbox-wizard":
            v = d.get("verify") or {}
            check(v.get("ok") is True, "%s: 自校验未通过: %s" % (label, v))
            ratio = v.get("ratio")
            check(isinstance(ratio, (int, float)) and 0.5 <= ratio <= 2.0,
                  "%s: ratio=%r 超出 0.5–2.0" % (label, ratio))
            check(bool(d.get("feature")) and bool(d.get("sketch")),
                  "%s: 缺 feature/sketch 名" % label)
        self.dvs.append(float(dV))
        print("  %-18s engine=%s dV=%.3f throughDiaMm=%s" % (
            label, d.get("engine"), dV, d.get("throughDiaMm")), flush=True)
        return d

    # -- 收尾 -----------------------------------------------------------
    def inspect(self, label):
        return require_ok("inspect", {"doc": self.doc, "features": True, "diag": "off"}, label)

    def finish(self, expect_holewzd):
        print("[%d] 最终几何校验" % (len(self.dvs) + 2), flush=True)
        ins = self.inspect("final inspect")
        check(ins.get("solidCount") == 1, "final solidCount=%s" % ins.get("solidCount"))
        feats = ins.get("features") or []
        hw_count = sum(1 for f in feats if isinstance(f, dict) and f.get("type") == "HoleWzd")
        check(hw_count == expect_holewzd,
              "HoleWzd 数量=%s（期望 %s）" % (hw_count, expect_holewzd))
        expected_vol = BLOCK_VOLUME_MM3 + sum(self.dvs)
        close_enough(ins.get("volume_mm3"), expected_vol, 2.0, "final volume")
        print("REGRESSION HOLE WIZARD Q3 %s: PASS (vol=%.3f HoleWzd=%d)" % (
            self.tag, ins.get("volume_mm3"), hw_count), flush=True)
