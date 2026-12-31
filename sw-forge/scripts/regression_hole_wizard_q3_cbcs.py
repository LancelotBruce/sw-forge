# -*- coding: utf-8 -*-
"""Q3 回归（第 1 段）：柱沉 / 锥沉 M8 的 through / blind15 / through_both 走真 HoleWzd。

用法（需要 SolidWorks 已打开、sw-forge 桥在线）：
    python.exe scripts\\regression_hole_wizard_q3_cbcs.py

6 个 HoleWzd，实机约 5–6 分钟。原单脚本 17 个 HoleWzd 一轮 903.8s 仍未完（单次
HoleWzd 约 50s），故按竖列拆段。本段体积门 = 192000 + 6 次 dV 之和。
"""

import traceback

from hole_wizard_q3_common import Fixture

CASES = [
    ("cb_thru", {"type": "counterbore", "size": "M8", "end": "through"}, -2290.221, 60),
    ("cb_blind", {"type": "counterbore", "size": "M8", "end": "blind", "depth_mm": 15},
     -2029.472, 60),
    ("cb_both", {"type": "counterbore", "size": "M8", "end": "through_both"}, -2290.221, 60),
    ("cs_thru", {"type": "countersink", "size": "M8", "end": "through"}, -1617.001, 50),
    ("cs_blind", {"type": "countersink", "size": "M8", "end": "blind", "depth_mm": 15},
     -1356.252, 50),
    ("cs_both", {"type": "countersink", "size": "M8", "end": "through_both"}, -1617.001, 50),
]


def main():
    with Fixture("Q3_HoleWizard_CbCs", "Q3 hole_wizard 柱沉/锥沉端条件回归", "CBCS") as fx:
        print("[2] 柱沉/锥沉 M8 x 3 端条件（%d 个）" % len(CASES), flush=True)
        for label, args, dv, tol in CASES:
            fx.hole(label, dict(args), expect_dv=dv, tol=tol)
        fx.finish(expect_holewzd=len(CASES))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        print("REGRESSION HOLE WIZARD Q3 CBCS: FAIL")
        traceback.print_exc()
        raise SystemExit(1)
