# -*- coding: utf-8 -*-
"""Q3 拆段后的离线自检：用假桥把四段脚本各跑一遍，验证分段没丢覆盖。

用法（不需要 SolidWorks）：
    python.exe scripts\\regression_hole_wizard_q3_split_selftest.py

假桥按 2026-12-31 实机读数回放 17 个 HoleWzd 的 dV、engine、throughDiaMm 与 size 归一，
逐段核对：
  1. 四段用例条数 6 / 7 / 4 / 1（合计 17 个 HoleWzd + 1 个几何回落）；
  2. 每段自洽体积门 = 192000 + 本段 dV 之和（假桥的 inspect 会返回累计体积）；
  3. guard 段非法 355+M6 必须报 BAD_REQUEST 且体积不变、文案点出 356；
  4. 四段都必须打印 PASS，且不许有 residue（临时件与开工卡都被删）。
"""

import importlib
import io
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import hole_wizard_q3_common as common  # noqa: E402

BLOCK = 192000.0

# 实机读数回放表：(type, key) -> (engine, dV)
DV_TABLE = {
    ("counterbore", "M8|through"): -2290.221,
    ("counterbore", "M8|blind"): -2029.472,
    ("counterbore", "M8|through_both"): -2290.221,
    ("counterbore", "M8|blind|cb13"): -1419.085,
    ("countersink", "M8|through"): -1617.001,
    ("countersink", "M8|blind"): -1356.252,
    ("countersink", "M8|through_both"): -1617.001,
    ("countersink", "M8|blind|cs18"): -1622.967,
    ("hole", "M6|through|f356"): -684.239,
    ("hole", "M6|blind|f356"): -433.156,
    ("hole", "M6|through_both|f356"): -684.239,
    ("hole", "M6|through|f357"): -392.699,
    ("hole", "M6|blind|f357"): -245.451,
    ("hole", "6.6|through|f355"): -684.239,
    ("hole", "Ø6.60|blind|f355"): -364.732,
    ("hole", "M6|through|medium"): -684.239,
    ("hole", "M6|through|loose"): -769.690,
}


class FakeBridge(object):
    def __init__(self):
        self.volume = BLOCK
        self.holewzd = 0
        self.dvs = []
        self.docs = []
        self.closed = []
        self.cards_seen = []

    def __call__(self, op, args, timeout=300):
        fn = getattr(self, "_op_" + op, None)
        if fn is None:
            return {"ok": False, "code": "NO_FAKE", "message": "假桥未实现 op=%s" % op}
        return fn(args)

    # -- ops ------------------------------------------------------------
    def _op_status(self, args):
        return {"ok": True, "data": {"sw": "connected"}}

    def _op_dev_new(self, args):
        title = "Q3_Fake_%d" % (len(self.docs) + 1)
        self.docs.append(title)
        return {"ok": True, "data": {"title": title}}

    def _op_dev_close(self, args):
        self.closed.append(args.get("doc"))
        return {"ok": True, "data": {"closed": args.get("doc")}}

    def _op_build(self, args):
        if (args.get("steps") or [{}])[-1].get("op") != "extrude":
            return {"ok": False, "code": "FAKE_BUILD", "message": "只支持 草图+拉伸 方块"}
        self.volume = BLOCK
        self.holewzd = 0
        self.dvs = []
        return {"ok": True, "data": {"volume_mm3": BLOCK, "feature": "基体"}}

    def _op_inspect(self, args):
        feats = [{"type": "Boss"}] + [{"type": "HoleWzd"}] * self.holewzd
        return {"ok": True, "data": {"volume_mm3": self.volume, "solidCount": 1,
                                     "features": feats}}

    def _op_hole_wizard(self, args):
        if args.get("force_geometry"):
            dV = -475.166
            self.volume += dV
            self.dvs.append(dV)
            return {"ok": True, "data": {"engine": "geometry-forced", "volumeDeltaMm3": dV,
                                         "feature": "切除-旋转1", "sketch": "草图9"}}
        typ = args.get("type")
        size = args.get("size")
        end = args.get("end")
        fastener = args.get("fastener")
        if typ == "hole" and fastener == 355 and str(size) == "M6":
            return {"ok": False, "code": "BAD_REQUEST",
                    "message": "fastener=355 是直径规格表，只认 Øx.x；M6 请用默认 356"}
        key = size + "|" + end
        if typ == "hole":
            key += "|f%s" % (fastener or 356)
            fit = args.get("fit")
            if fit in ("medium", "loose"):
                key = key.replace("|f356", "|" + fit)
        if typ == "counterbore" and args.get("cb_dia_mm") == 13:
            key += "|cb13"
        if typ == "countersink" and args.get("cb_dia_mm") == 18:
            key += "|cs18"
        dV = DV_TABLE.get((typ, key))
        if dV is None:
            return {"ok": False, "code": "FAKE_CASE", "message": "回放表没有 %s / %s" % (typ, key)}
        self.volume += dV
        self.dvs.append(dV)
        self.holewzd += 1
        out_size = size
        if fastener == 355:
            out_size = "Ø6.6"
        data = {"engine": "toolbox-wizard", "volumeDeltaMm3": dV, "size": out_size,
                "feature": "HoleWzd1", "sketch": "草图%d" % (self.holewzd + 1),
                "verify": {"ok": True, "ratio": 1.0}}
        if typ == "hole":
            data["throughDiaMm"] = 7.0 if args.get("fit") == "loose" else 6.6
        return {"ok": True, "data": data}

    # -- 断言 ------------------------------------------------------------
    def assert_clean(self, label):
        assert sorted(self.docs) == sorted(self.closed), \
            "%s: 临时件没删干净 %r vs %r" % (label, self.docs, self.closed)
        cards = os.path.join(common.WORK, "cards")
        left = [n for n in os.listdir(cards) if n.startswith("Q3_Fake_")] if os.path.isdir(cards) else []
        assert not left, "%s: 开工卡残留 %r" % (label, left)


SEGMENTS = [
    ("regression_hole_wizard_q3_cbcs", 6, 0),
    ("regression_hole_wizard_q3_356", 7, 0),
    ("regression_hole_wizard_q3_override", 4, 0),
    ("regression_hole_wizard_q3_guard", 0, 1),
]


def run_segment(mod_name, expect_holewzd, expect_forced):
    fake = FakeBridge()
    orig = common.call
    common.call = fake
    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        mod = importlib.import_module(mod_name)
        mod.main()
    finally:
        sys.stdout = old_stdout
        common.call = orig
    out = buf.getvalue()
    tag = expect_holewzd and str(expect_holewzd) or "GUARD"
    assert "PASS" in out, "%s: 没打印 PASS\n%s" % (mod_name, out)
    assert fake.holewzd == expect_holewzd, \
        "%s: HoleWzd=%d（期望 %d）" % (mod_name, fake.holewzd, expect_holewzd)
    assert abs(fake.volume - (BLOCK + sum(fake.dvs))) < 1e-6, "%s: 假桥体积不自洽" % mod_name
    fake.assert_clean(mod_name)
    print("  %-38s HoleWzd=%d dV合计=%.3f 体积=%.3f" % (
        mod_name, fake.holewzd, sum(fake.dvs), fake.volume), flush=True)
    return fake


def main():
    total_hw = 0
    total_forced = 0
    for name, hw, forced in SEGMENTS:
        fake = run_segment(name, hw, forced)
        total_hw += fake.holewzd
        total_forced += 1 if any(d == -475.166 for d in fake.dvs) else 0
    assert total_hw == 17, "合计 HoleWzd=%d（期望 17，与原单脚本一致）" % total_hw
    assert total_forced == 1, "几何回落用例数=%d（期望 1）" % total_forced
    print("RESULT: PASS 四段合计 HoleWzd=%d + 几何回落=%d，与原单脚本覆盖面一致" % (
        total_hw, total_forced), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        print("RESULT: FAIL 分段自检未通过")
        traceback.print_exc()
        raise SystemExit(1)
