# -*- coding: utf-8 -*-
"""回归：保存时「Component documents must be saved」模态框识别与 Save All 选按钮。

离线只验纯逻辑；实机触发见回归记录（组件脏标 + 保存引用它的工程图）。
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "packages", "core", "py"))

import sw_modal_watch as mw


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + detail) if detail else ""))
    if not cond:
        raise SystemExit(1)


# 1) 英文原版提示
controls = [
    {"hwnd": 10, "class": "Static", "text": "Component documents must be saved"},
    {"hwnd": 11, "class": "Static",
     "text": "One or more components used in this document have been modified."},
    {"hwnd": 12, "class": "Button", "text": "&Save All"},
    {"hwnd": 13, "class": "Button", "text": "Cancel"},
]
texts = ["SolidWorks"] + [c["text"] for c in controls]
check("english_prompt", mw._is_prompt_texts(texts))
btn = mw._pick_save_all_button(controls)
check("english_save_all", bool(btn) and btn["hwnd"] == 12, str(btn))

# 2) 中文提示 / 中文按钮
controls_cn = [
    {"hwnd": 20, "class": "Static", "text": "一个或多个零部件已修改，零部件文档必须保存"},
    {"hwnd": 21, "class": "Button", "text": "全部保存(&A)"},
    {"hwnd": 22, "class": "Button", "text": "取消"},
]
check("chinese_prompt", mw._is_prompt_texts([c["text"] for c in controls_cn]))
btn_cn = mw._pick_save_all_button(controls_cn)
check("chinese_save_all", bool(btn_cn) and btn_cn["hwnd"] == 21, str(btn_cn))

# 2b) DirectUI 正文取不到时：SOLIDWORKS 顶层标题 + Save All 按钮
check("directui_prompt",
      mw._is_directui_save_prompt("SOLIDWORKS", {"hwnd": 40, "class": "Button", "text": "&Save All"}))
check("directui_requires_button",
      not mw._is_directui_save_prompt("SOLIDWORKS", None))
check("directui_other_title",
      not mw._is_directui_save_prompt("其他窗口", {"hwnd": 41, "class": "Button", "text": "&Save All"}))

# 3) 不能误点普通错误框/另存为框
check("not_error_dialog", not mw._is_prompt_texts(["错误", "重建失败", "确定"]))
check("not_save_as_dialog", not mw._is_prompt_texts(["另存为", "文件名", "保存", "取消"]))
check("not_single_save_button", mw._pick_save_all_button([
    {"hwnd": 30, "class": "Button", "text": "保存"},
    {"hwnd": 31, "class": "Button", "text": "取消"},
]) is None)

# 4) 空/异常输入不崩
check("empty_texts", not mw._is_prompt_texts([]))
check("empty_controls", mw._pick_save_all_button([]) is None)

print("ALL PASS")