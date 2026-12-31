# -*- coding: utf-8 -*-
"""view/capture 文档脏标记提示离线回归（不连 SolidWorks）。

覆盖：
  - 干净进、脏出 -> documentDirty/needsSave/dirtyNotice 都给出；
  - 本来干净且出图后仍干净 -> 不报脏提示；
  - 本来就脏 -> needsSave=True 但不再重复怪 view/capture；
  - 读不到前态、后态为脏 -> needsSave=True，不带 dirtyNotice；
  - 源码接线：ops_view.view / shot.capture_single 调用 dirty_state_fields，
    ops_delivery.verify_delivery 的脏文档报错带 view/capture 提示。

    python.exe scripts\\regression_view_dirty_notice.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import shot  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def main():
    f = shot.dirty_state_fields(False, True, "view")
    expect(f["documentDirty"] is True, f)
    expect(f["dirtyBefore"] is False and f["dirtyAfter"] is True, f)
    expect(f["needsSave"] is True, f)
    expect("先 save 再 verify_delivery" in f["dirtyNotice"], f)
    expect("view" in f["dirtyNotice"], f)

    c = shot.dirty_state_fields(False, True, "capture")
    expect("capture" in c["dirtyNotice"], c)

    clean = shot.dirty_state_fields(False, False, "view")
    expect(clean["documentDirty"] is False and clean["needsSave"] is False, clean)
    expect("dirtyNotice" not in clean, clean)

    already = shot.dirty_state_fields(True, True, "view")
    expect(already["needsSave"] is True and already["documentDirty"] is True, already)
    expect("dirtyNotice" not in already, already)

    unknown = shot.dirty_state_fields(None, True, "view")
    expect(unknown["needsSave"] is True and unknown["documentDirty"] is True, unknown)
    expect("dirtyNotice" not in unknown, unknown)

    expect(shot.dirty_state_fields(None, None, "view")["needsSave"] is False, "none")

    src_view = (ROOT / "packages/core/py/ops_view.py").read_text(encoding="utf-8")
    src_view += (ROOT / "packages/core/py/view_impl.py").read_text(encoding="utf-8")
    expect("shot.dirty_state_fields(dirty_before, dirty_after, \"view\")" in src_view,
           "ops_view.view 未接 dirty_state_fields")
    src_shot = (ROOT / "packages/core/py/shot.py").read_text(encoding="utf-8")
    expect("dirty_state_fields(dirty_before, dirty_after, \"capture\")" in src_shot,
           "capture_single 未接 dirty_state_fields")
    src_del = (ROOT / "packages/core/py/ops_delivery.py").read_text(encoding="utf-8")
    src_del += (ROOT / "packages/core/py/delivery_verify_impl.py").read_text(encoding="utf-8")
    expect("view/capture 出图不应再把文档置脏" in src_del,
           "verify_delivery 脏文档报错未带 view/capture 提示")
    print("PASS regression_view_dirty_notice (6 cases + 3 wiring checks)")


if __name__ == "__main__":
    main()
