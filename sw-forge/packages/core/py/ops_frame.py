# -*- coding: utf-8 -*-
"""
win_frame — 隐藏 / 恢复 SOLIDWORKS 主框架窗口（K5，纯体验项，Win32 不走 COM）。

  win_frame {action:"status"}                 看主框架现在什么样（可见 / 最小化 / 标题 / 矩形）
  win_frame {action:"hide"}                   ShowWindow(SW_HIDE) 把 SW 主框架藏起来
  win_frame {action:"show", activate?:false}  按隐藏前的状态放回去（原来最小化就仍是最小化，
                                              默认不抢前台；activate:true 才拉到前台）

为什么要它（K5）：建模时 SW 主框架偶尔弹到前台抢焦点，打断用户在别的窗口里干活。
藏起来之后 SW 照常算（COM 不依赖窗口可见）；`view`/`capture` 走的是 SW 自己的 SaveBMP
（shot.py 文档里有结论：不需要窗口可见、不挑前后台），截图不受影响。

与 dev_new 的试验预算闸（gate.window）的关系：闸记的是 `work\\tests\\_ledger.json`
加 COM 文档列表，**不依赖任何窗口句柄**；隐藏后 dev_gate / dev_new / dev_close 照常可用
（实机验过，见 TOOLS.md 验收状态 R5 下一段 K5）。

怎么认主框架：顶层窗口、进程映像是 SLDWORKS.EXE、类名以 "Afx:" 开头、还原后矩形 ≥ 600×400。
SW 自己还有一堆 Afx 小工具窗（hotWnd、托盘提示）和隐藏的 Internet Explorer_Hidden，都按尺寸/类名滤掉。
隐藏状态记在 %TEMP%\\sw-forge-frame-state.json：
  {"sticky": true, "frames": {"<hwnd>": {"wasIconic": bool, "wasMax": bool}}}
`hide` 会把 sticky 置真（「粘住」）：实测 `dev_new` 新建文档时 SW 会把隐藏的主框架重新
显示成最小化，所以 `forge_server.run_op` 收尾调 `sticky_rehide()` —— 仍处隐藏档且主框架
又可见了就再按回去；`show` 清掉 sticky 并按隐藏前状态放回（原来最小化就仍最小化，
默认不抢前台；activate:true 才拉到前台/最大化）。
"""

import ctypes
import json
import os
import tempfile
from ctypes import wintypes

import sw_com
from sw_com import SwError

try:  # pywin32 只在桥用的解释器里（python）；缺了给可读的错，不让模块 import 就炸
    import win32con
    import win32gui
    import win32process
except Exception:  # noqa: BLE001
    win32con = None  # type: ignore[assignment]
    win32gui = None  # type: ignore[assignment]
    win32process = None  # type: ignore[assignment]

OPS = {}

SW_EXE = "sldworks.exe"
STATE_NAME = "sw-forge-frame-state.json"
MIN_W, MIN_H = 600, 400


def op(func):
    """注册装饰器（与文档类 op 同款：函数名原样做 op 名）。"""
    OPS[func.__name__] = func
    return func


def _need_win32():
    if win32gui is None:
        raise SwError("WIN32_UNAVAILABLE：当前 Python 解释器没装 pywin32（win32gui），win_frame 不可用")


def _exe_of(hwnd: int) -> str:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            ok = ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
            return buf.value if ok else ""
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return ""


def _normal_rect(hwnd: int):
    """还原后的矩形（最小化时 GetWindowRect 是 -32000），用 GetWindowPlacement 的 rcNormalPosition。"""
    try:
        rc = win32gui.GetWindowPlacement(hwnd)[4]  # (left, top, right, bottom)
        return [int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3])]
    except Exception:  # noqa: BLE001
        return [int(v) for v in win32gui.GetWindowRect(hwnd)]


def _desc(hwnd: int) -> dict:
    rc = _normal_rect(hwnd)
    try:
        show_cmd = int(win32gui.GetWindowPlacement(hwnd)[1])
    except Exception:  # noqa: BLE001
        show_cmd = None
    return {
        "hwnd": int(hwnd),
        "title": win32gui.GetWindowText(hwnd),
        "className": win32gui.GetClassName(hwnd),
        "visible": bool(win32gui.IsWindowVisible(hwnd)),
        "iconic": bool(win32gui.IsIconic(hwnd)),
        "normalRect": rc,
        "showCmd": show_cmd,
    }


def _main_frames() -> list:
    """SLDWORKS.EXE 的主框架窗口（0 个 = SW 没开；正常 1 个）。"""
    found = []

    def _cb(h, _):
        try:
            if _exe_of(h).lower().endswith(SW_EXE):
                cls = win32gui.GetClassName(h)
                if cls.startswith("Afx:"):
                    rc = _normal_rect(h)
                    if (rc[2] - rc[0]) >= MIN_W and (rc[3] - rc[1]) >= MIN_H:
                        found.append(h)
        except Exception:  # noqa: BLE001
            pass
        return True

    win32gui.EnumWindows(_cb, None)
    return found


def _state_path() -> str:
    return os.path.join(tempfile.gettempdir(), STATE_NAME)


def _load_state() -> dict:
    try:
        with open(_state_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_state(data: dict) -> None:
    try:
        with open(_state_path(), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
    except Exception:  # noqa: BLE001
        pass


@op
def win_frame(args):
    """隐藏/恢复 SOLIDWORKS 主框架窗口（Win32 ShowWindow，不碰 COM）。

    action: "status"（默认）| "hide" | "show"
    show 可选 activate:true（默认不抢前台）。
    返回 {ok, action, changed, frame, frames, notes}；frame 为 null 表示没找到 SW 主框架（SW 没开）。
    """
    args = args or {}
    unknown = set(args) - {"action", "activate"}
    if unknown:
        raise SwError("BAD_REQUEST：win_frame 不认识这些参数 %s（只认 action / activate）" % sorted(unknown))
    _need_win32()
    action = str(args.get("action") or "status").strip().lower()
    if action not in ("status", "hide", "show"):
        raise SwError('BAD_REQUEST：win_frame 的 action 只认 "status" / "hide" / "show"，收到 %r' % action)

    hwnds = _main_frames()
    state = _load_state()
    notes = []
    if not hwnds:
        notes.append("没找到 SLDWORKS.EXE 的主框架窗口（SW 没开？）")
        return {"ok": True, "action": action, "changed": False, "frame": None, "frames": [], "notes": notes}

    changed = False
    frames_state = state.get("frames") if isinstance(state.get("frames"), dict) else {}
    if action == "hide":
        state["sticky"] = True
        for h in hwnds:
            d = _desc(h)
            if d["visible"]:
                # 记「藏之前是不是最小化」：SW 常驻托盘最小化，恢复时要还原成最小化而不是弹回窗口
                frames_state[str(h)] = {"wasIconic": d["iconic"], "wasMax": d["showCmd"] == win32con.SW_SHOWMAXIMIZED}
                win32gui.ShowWindow(h, win32con.SW_HIDE)
                changed = True
    elif action == "show":
        activate = bool(args.get("activate", False))
        for h in hwnds:
            d = _desc(h)
            if d["visible"]:
                continue  # 已可见（SW 自己又显示回来了）就不用再动
            saved = frames_state.get(str(h)) or {}
            if saved.get("wasIconic") and not activate:
                win32gui.ShowWindow(h, win32con.SW_SHOWMINNOACTIVE)  # 只回托盘/任务栏，不弹窗口
            elif activate:
                win32gui.ShowWindow(h, win32con.SW_SHOW if not saved.get("wasMax") else win32con.SW_SHOWMAXIMIZED)
                try:
                    win32gui.SetForegroundWindow(h)
                except Exception:  # noqa: BLE001
                    pass
            else:
                win32gui.ShowWindow(h, win32con.SW_SHOWNA)  # 原地显示，不激活
            changed = True
        if state.get("sticky") or frames_state:
            changed = True  # 清掉「粘住」标记也算一次动作
        state["sticky"] = False
        frames_state = {}
    if action in ("hide", "show"):
        state["frames"] = frames_state
        _save_state(state)
        if not changed:
            notes.append("主框架本来就是隐藏的（没动）" if action == "hide"
                         else "主框架本来就可见（没动）")

    frames = [_desc(h) for h in hwnds]
    frame = frames[0]
    if action == "hide" and frame["visible"]:
        notes.append("隐藏没生效：主框架仍可见")
    if action == "show" and not frame["visible"]:
        notes.append("恢复没生效：主框架仍隐藏")
    return {"ok": True, "action": action, "changed": changed, "frame": frame, "frames": frames, "notes": notes}
    # 2027-01-01 已进行优化 fp=e86e119d


def sticky_rehide() -> bool:
    """run_op 收尾钩子（forge_server.run_op 调）：hide 之后是「粘住」的——
    实测 `dev_new`（SW NewDocument）会把隐藏的主框架重新显示成最小化，
    所以每个 op 收尾时若仍是隐藏档、且主框架又可见了，就再按回去。
    没开隐藏时只读一个小 json；任何异常都被调用方吞掉，绝不影响主流程。"""
    if win32gui is None:
        return False
    state = _load_state()
    if not state.get("sticky"):
        return False
    hwnds = _main_frames()
    if not hwnds:
        return False
    frames_state = state.get("frames") if isinstance(state.get("frames"), dict) else {}
    changed = False
    for h in hwnds:
        d = _desc(h)
        if d["visible"]:
            frames_state.setdefault(str(h), {"wasIconic": d["iconic"], "wasMax": d["showCmd"] == win32con.SW_SHOWMAXIMIZED})
            win32gui.ShowWindow(h, win32con.SW_HIDE)
            changed = True
    if changed:
        state["frames"] = frames_state
        _save_state(state)
    return changed