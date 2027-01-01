# -*- coding: utf-8 -*-
"""T11：view/capture 视角统一校验 + 不再抛 NameError: Any（离线回归）。"""
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import capture_impl  # noqa: E402
import ops_view  # noqa: E402
import shot  # noqa: E402
import sw_com  # noqa: E402


def _expect_bad(fn):
    try:
        fn()
    except sw_com.SwError as exc:
        text = str(exc)
        assert "BAD_REQUEST" in text, text
        assert "iso" in text and "front" in text, text
        assert "可选" in text or "只能是这" in text, text
        return text
    raise AssertionError("应当抛 BAD_REQUEST")


def test_normalize_view_accepts_aliases_and_default():
    assert shot.normalize_view("iso") == "iso"
    assert shot.normalize_view(" 俯视 ") == "top"
    assert shot.normalize_view("等轴测") == "iso"
    assert shot.normalize_view(None) == "front"
    assert shot.normalize_view("") == "front"
    assert shot.normalize_view(["right"]) == "right"


def test_normalize_view_rejects_illegal_with_allowed_list():
    _expect_bad(lambda: shot.normalize_view("isometric"))
    _expect_bad(lambda: shot.normalize_view("front,top"))
    _expect_bad(lambda: shot.normalize_view(["front", "top"]))
    text = _expect_bad(lambda: shot.parse_views("isometric"))
    assert "BAD_REQUEST" in text and "isometric" in text, text


def test_capture_single_rejects_illegal_view_without_com():
    text = _expect_bad(lambda: shot.capture_single(object(), "isometric", "x.png"))
    assert "isometric" in text, text


def test_capture_impl_rejects_illegal_view_early():
    class Decoy(object):
        def __getattr__(self, name):
            raise AssertionError("非法 view 不应走到 %s" % name)
    fake_shot = types.SimpleNamespace(normalize_view=shot.normalize_view)
    fake_guard = types.SimpleNamespace(SelectionGuard=lambda doc: None)
    text = _expect_bad(lambda: capture_impl.run(
        {"view": "isometric"}, _TransientSection=Decoy, _TransientTint=Decoy,
        _abs_path=lambda p: p, _append_note=lambda *a, **k: None,
        _as_int=lambda *a, **k: 0, _attach_transient_fields=lambda *a, **k: None,
        _capture_phase=lambda *a, **k: None,
        _diag_color_gate=lambda *a, **k: (_ for _ in ()).throw(AssertionError("gate")),
        _finalize_view_data=lambda *a, **k: {}, _out_dir=lambda *a, **k: ".",
        _safe_stem=lambda s: s, _section_spec=lambda *a, **k: None,
        _solid_face_total=lambda *a, **k: 0, _sw=lambda args: object(),
        _target_doc=lambda sw, args: object(), _tint_spec=lambda *a, **k: None,
        contextlib=types.SimpleNamespace(nullcontext=lambda: types.SimpleNamespace(
            __enter__=lambda self: None, __exit__=lambda *a: False)),
        os=os, selection_guard=fake_guard, shot=fake_shot,
        sw_com=sw_com, time=types.SimpleNamespace(perf_counter=lambda: 0.0)))
    assert "isometric" in text, text


def main():
    tests = [
        test_normalize_view_accepts_aliases_and_default,
        test_normalize_view_rejects_illegal_with_allowed_list,
        test_capture_single_rejects_illegal_view_without_com,
        test_capture_impl_rejects_illegal_view_early,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("ALL PASS %d" % len(tests))


if __name__ == "__main__":
    main()
