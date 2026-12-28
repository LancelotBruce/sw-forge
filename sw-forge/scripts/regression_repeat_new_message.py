# -*- coding: utf-8 -*-
"""离线回归：DOC_BUDGET_REPEAT_NEW 文案不得把当前活动文档误称为“上一步新建”。"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server as fs  # noqa: E402
import sw_com  # noqa: E402


def _patch(obj, **changes):
    saved = {}
    for key, value in changes.items():
        saved[key] = getattr(obj, key)
        setattr(obj, key, value)
    return saved


def _restore(obj, saved):
    for key, value in saved.items():
        setattr(obj, key, value)


def _census(active="行星齿轮箱_v1.SLDASM", total=2, blanks=0):
    return {"active": active, "total": total, "blanks": blanks,
            "documents": [], "memoryMb": 0}


def test_repeat_new_message_does_not_call_active_last_created():
    saved_seq = dict(fs.REPEAT_NEW_SEQ)
    fs.REPEAT_NEW_SEQ["count"] = 3
    saved = _patch(fs,
                   _sw=lambda args: object(),
                   _doc_census=lambda sw: _census(),
                   _reclaim=lambda sw, why="": {"closed": [], "saved": []},
                   _env_budget=lambda name: 3 if name == "blank" else 25)
    try:
        try:
            fs._guard_new({"maxNewDocs": 2})
        except sw_com.SwError as exc:
            msg = str(exc)
            assert msg.startswith("DOC_BUDGET_REPEAT_NEW"), msg
            assert "连续新建 3 次（上限 2）" in msg, msg
            assert "本次未创建新文档" in msg, msg
            assert "当前活动文档是「行星齿轮箱_v1.SLDASM」" in msg, msg
            assert "当前共打开 2 个文档" in msg, msg
            assert "open/save 成功后复位" in msg, msg
            assert "上一步新建的文档" not in msg, msg
        else:
            raise AssertionError("连续新建超限应被拦下")
    finally:
        _patch(fs, **saved)
        fs.REPEAT_NEW_SEQ.clear()
        fs.REPEAT_NEW_SEQ.update(saved_seq)


def test_repeat_new_message_reclaimed_and_no_active():
    saved_seq = dict(fs.REPEAT_NEW_SEQ)
    fs.REPEAT_NEW_SEQ["count"] = 2
    saved = _patch(fs,
                   _sw=lambda args: object(),
                   _doc_census=lambda sw: _census(active="", total=1),
                   _reclaim=lambda sw, why="": {"closed": ["零件21"], "saved": []},
                   _env_budget=lambda name: 3 if name == "blank" else 25)
    try:
        try:
            fs._guard_new({})
        except sw_com.SwError as exc:
            msg = str(exc)
            assert "当前没有活动文档" in msg, msg
            assert "已自动收回 1 个本桥建的未保存文档" in msg, msg
            assert "（上限 2）" in msg, msg
        else:
            raise AssertionError("连续新建超限应被拦下")
    finally:
        _patch(fs, **saved)
        fs.REPEAT_NEW_SEQ.clear()
        fs.REPEAT_NEW_SEQ.update(saved_seq)


def test_max_new_docs_raises_limit_without_false_reject():
    saved_seq = dict(fs.REPEAT_NEW_SEQ)
    fs.REPEAT_NEW_SEQ["count"] = 4
    saved = _patch(fs,
                   _sw=lambda args: object(),
                   _doc_census=lambda sw: _census(active="A.SLDPRT", total=1),
                   _reclaim=lambda sw, why="": {"closed": [], "saved": []},
                   _env_budget=lambda name: 3 if name == "blank" else 25)
    try:
        assert fs._guard_new({"maxNewDocs": 5}) is None, "上限 5 时 count=4 应放行"
    finally:
        _patch(fs, **saved)
        fs.REPEAT_NEW_SEQ.clear()
        fs.REPEAT_NEW_SEQ.update(saved_seq)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()
