"""SW COM 连接、错误码、批处理与公共选择/几何底座（sw_com 拆分模块）。"""
from __future__ import annotations

import atexit
import contextlib
import difflib
import json
import math
import os
import paths
import re
import spatial
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

try:  # pywin32 缺失时留给 _require_win32com 报可读的错
    import pythoncom
    import win32com.client
    from win32com.client import VARIANT
except Exception:  # noqa: BLE001
    pythoncom = None  # type: ignore[assignment]
    VARIANT = None  # type: ignore[assignment]

SW_DOC_PART = 1


SW_DOC_ASSEMBLY = 2


SW_DOC_DRAWING = 3


DOC_TYPE_NAMES = {SW_DOC_PART: "零件", SW_DOC_ASSEMBLY: "装配体", SW_DOC_DRAWING: "工程图"}

# ---- COM 枚举码表（单一来源放底座，业务模块一律从这里取，避免各文件各记一份）----
# swConstraintType_e：17 fixed / 70 blockFixedLock / 74 fixedSlot
FIX_RELATION_TYPE_CODES = frozenset({17, 70, 74})
FULLY_CONSTRAINED_CODE = 3        # swConstrainedStatus_e.swConstrainedStatusFullyConstrained
DRIVING_DRIVEN_STATE_CODE = 2     # swDimensionDrivenState_e.swDimensionDriven


PROGID = paths.sw_progid()


DEFAULT_MATERIAL_DB = "solidworks materials.sldmat"


class SwError(RuntimeError):
    """可预期的 SW 侧错误（未运行、无文档、API 不适用）。"""


def arg(args, key: str, default=None):
    """读参数，兼容 camelCase 与 snake_case 两种写法（readOnly / read_only）。

    本插件的几何参数是 snake_case（point_mm、radius_mm），文档级参数却是
    camelCase（readOnly、outDir），调用方混写时会被 schema 或本层静默丢掉、
    回落到默认值——2026-12-10 复测就撞上 read_only 被吃掉、强制只读。
    """
    if not isinstance(args, dict):
        return default
    if args.get(key) is not None:
        return args[key]
    snake = "".join(("_" + ch.lower()) if ch.isupper() else ch for ch in key)
    if snake != key and args.get(snake) is not None:
        return args[snake]
    return default


@dataclass
class SwStatus:
    running: bool
    document: dict[str, Any] | None = None
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _require_win32com():
    try:
        import win32com.client  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"缺少 pywin32（{exc}）；请用装了 pywin32 的 Python 运行") from exc
    return win32com.client


# ---------------------------------------------------------------- COM 值类型 / 派发帮手
#
# L2 一律经由这几个入口碰 COM，不再自己 `import pythoncom / win32com.client`。
# 立此门的原因（2026-12-30 实测）：ops_* 里有 23 处直连，全是因为底座没提供
# ①VARIANT 构造 ②裸 IDispatch 按 dispid 调用 ③typelib 预绑 这三类能力，
# 各域于是自己下场。收敛到这里之后，L2 只需要认识"数组 / 空值 / 按 dispid 调"。

def _vt(name: str, default: int) -> int:
    """VT_* 取 pythoncom 的真值；没装 pywin32 时回落到 COM 规范值。"""
    if pythoncom is None:
        return default
    return int(getattr(pythoncom, name, default))


COM_VT_ARRAY = _vt("VT_ARRAY", 0x2000)
COM_VT_R8 = _vt("VT_R8", 5)
COM_VT_BSTR = _vt("VT_BSTR", 8)
COM_VT_DISPATCH = _vt("VT_DISPATCH", 9)
COM_VT_VARIANT = _vt("VT_VARIANT", 12)
COM_VT_BYREF = _vt("VT_BYREF", 0x4000)
COM_DISPATCH_METHOD = _vt("DISPATCH_METHOD", 1)
COM_DISPATCH_PROPERTYGET = _vt("DISPATCH_PROPERTYGET", 2)

_COM_ARRAY_KINDS = {
    "r8": COM_VT_R8,
    "bstr": COM_VT_BSTR,
    "dispatch": COM_VT_DISPATCH,
    "variant": COM_VT_VARIANT,
}


def _require_variant():
    if VARIANT is None:
        raise SwError("COM_ERROR：缺 pywin32 的 win32com.client.VARIANT")
    return VARIANT


def com_array(values, kind: str = "r8"):
    """构造 SAFEARRAY 型 VARIANT：r8 / bstr / dispatch / variant。"""
    vt = _COM_ARRAY_KINDS.get(kind)
    if vt is None:
        raise SwError("BAD_REQUEST：未知的 VARIANT 数组类型 %r（r8/bstr/dispatch/variant）" % (kind,))
    if kind == "r8":
        payload = tuple(float(v) for v in values)
    elif kind == "bstr":
        payload = [str(v) for v in values]
    else:
        payload = list(values)
    return _require_variant()(COM_VT_ARRAY | vt, payload)


def com_available() -> bool:
    """本机有没有可用的 pythoncom + win32com.client（只探测，不抛）。"""
    if pythoncom is None:
        return False
    try:
        import win32com.client  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def com_type_code(name: str, default: int) -> int:
    """取 pythoncom 的 VT_*/枚举码；没装 pywin32 时用 COM 规范里的默认值。"""
    if pythoncom is None:
        return default
    return int(getattr(pythoncom, name, default))


def _ole_of(obj):
    ole = getattr(obj, "_oleobj_", None)
    if ole is None and type(obj).__name__ == "PyIDispatch":
        ole = obj
    return ole


def com_unwrap_dispatch(obj):
    """IDispatch::Invoke 返回裸 PyIDispatch，包回 CDispatch 才能按名字调。"""
    if type(obj).__name__ == "PyIDispatch":
        try:
            return _require_win32com().Dispatch(obj)
        except Exception:  # noqa: BLE001
            return obj
    return obj


def com_invoke(obj, dispid: int, *args, propget: bool = False):
    """按 dispid 直呼，绕开 pywin32 的成员解析；返回首个结果值。"""
    ole = _ole_of(obj)
    if ole is None:
        raise SwError("COM_NULL：%s 没有 IDispatch，无法按 dispid 调用" % type(obj).__name__)
    flag = COM_DISPATCH_PROPERTYGET if propget else COM_DISPATCH_METHOD
    got = ole.Invoke(dispid, 0, flag, True, *args)
    return got[0] if isinstance(got, tuple) and got else got


def com_invoke_dispatch(obj, dispid: int, *args, propget: bool = False):
    """同 com_invoke，但把返回的裸 PyIDispatch 包回 CDispatch。"""
    return com_unwrap_dispatch(com_invoke(obj, dispid, *args, propget=propget))


def com_get_active_object(progid: str):
    """只 attach 已运行的实例，不启动新进程。"""
    return _require_win32com().GetActiveObject(progid)


def com_co_initialize():
    """进入 COM 单元（等价 pythoncom.CoInitialize）。"""
    mod = pythoncom
    if mod is None:
        try:
            import pythoncom as mod  # type: ignore[no-redef]
        except Exception as exc:  # noqa: BLE001
            raise SwError("缺少 pywin32（%s）" % exc) from exc
    mod.CoInitialize()
    return mod


def com_co_uninitialize():
    """退出 COM 单元；失败不抛（线程收尾路径）。"""
    try:
        if pythoncom is not None:
            pythoncom.CoUninitialize()
        else:  # pragma: no cover - 没装 pywin32 时没有可退的单元
            import pythoncom as _pc
            _pc.CoUninitialize()
    except Exception:  # noqa: BLE001
        pass


def com_load_typelib(path):
    """按文件加载类型库（读枚举/成员名用）。"""
    mod = pythoncom
    if mod is None:
        raise SwError("缺少 pywin32：无法 LoadTypeLib")
    return mod.LoadTypeLib(str(path))


def com_byref_dispatch():
    """VT_BYREF|VT_DISPATCH 空值——`GetPackAndGo` / `SaveAs` 这类出参口只认这种形状。"""
    return _require_variant()(COM_VT_BYREF | COM_VT_DISPATCH, None)


def com_coerce_dispatch(value):
    """把拿到的裸 COM 值包成 CDispatch；包不动就原样返回。"""
    if value is None:
        return None
    try:
        return _require_win32com().Dispatch(value)
    except Exception:  # noqa: BLE001
        return value


def com_invoke_types(obj, dispid: int, ret_vt=None, arg_vts=(), *args):
    """InvokeTypes 版按 dispid 直呼：显式声明返回类型与各参数 VT，绕开 lazy binding。"""
    ole = _ole_of(obj)
    if ole is None:
        raise SwError("COM_NULL：%s 没有 IDispatch，无法 InvokeTypes" % type(obj).__name__)
    ret = (COM_VT_DISPATCH if ret_vt is None else ret_vt, 0)
    return ole.InvokeTypes(dispid, 0, COM_DISPATCH_METHOD, ret, tuple(arg_vts), *args)


def com_dumb_dispatch(ole, progid=None):
    """延迟绑定包装：不查类型库，按名字碰运气调（typelib 不可用时的兜底路径）。"""
    _require_win32com()
    from win32com.client import dynamic
    return dynamic.DumbDispatch(ole, progid or PROGID)


def com_ensure_typelib_module(guid, lcid: int, major: int, minor: int):
    """按类型库生成/加载预绑模块（等价 win32com.client.gencache.EnsureModule）。"""
    from win32com.client import gencache
    return gencache.EnsureModule(guid, lcid, major, minor)


def _value(obj, name: str, *args):
    """属性式/方法式兼容访问。

    本机 SW 的零参方法多被暴露成属性；而属性返回的 COM 对象（CDispatch）本身
    又可调用，所以不能用 callable() 判断——按类型名区分：`method` 才是方法。
    """
    attr = getattr(obj, name)
    is_method = type(attr).__name__ in ("method", "builtin_function_or_method")
    if is_method:
        return attr(*args)
    if args:
        raise SwError(f"{name} 是属性，不接受参数")
    return attr


def _find_sw_exe() -> str:
    """找 SLDWORKS.exe：环境变量 → 注册表 App Paths → 常见安装位置。

    不写死单个路径：SW 可以装在任何盘符/目录（如
    <SolidWorks 安装目录>\\SOLIDWORKS\\），写死会让 launch=true 永远报"找不到"。
    """
    override = os.environ.get("SW_EXE")
    if override and os.path.isfile(override):
        return override

    candidates: list[str] = []
    try:
        import winreg

        for root, sub in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\SLDWORKS.exe"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\SLDWORKS.exe"),
        ):
            try:
                with winreg.OpenKey(root, sub) as key:
                    value, _ = winreg.QueryValueEx(key, None)
                    if value:
                        candidates.append(str(value).strip('"'))
            except OSError:
                pass
        # SLDWORKS.exe 记录其自身路径的版本键
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in (r"SOFTWARE\SolidWorks", r"SOFTWARE\WOW6432Node\SolidWorks"):
                try:
                    with winreg.OpenKey(root, sub) as key:
                        for i in range(winreg.QueryInfoKey(key)[0]):
                            name = winreg.EnumKey(key, i)
                            try:
                                with winreg.OpenKey(key, name + r"\Setup") as setup:
                                    value, _ = winreg.QueryValueEx(setup, "SolidWorks Folder")
                                    if value:
                                        candidates.append(os.path.join(str(value), "SLDWORKS.exe"))
                            except OSError:
                                pass
                except OSError:
                    pass
    except Exception:  # noqa: BLE001
        pass

    for drive in ("C:", "D:", "E:", "F:"):
        for base in (
            rf"{drive}\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe",
            rf"{drive}\SolidWorks\SOLIDWORKS\SLDWORKS.exe",
        ):
            candidates.append(base)

    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return override or ""


SW_EXE = _find_sw_exe()


def _start_sw_process() -> None:
    """起一个**真实的** SOLIDWORKS 进程。

    不能用 `win32com.client.Dispatch(PROGID)`：本机实测它起的实例不登记到 ROT，
    于是同一进程里再调 `GetActiveObject` 也看不到，MCP 子进程更看不到 ——
    表现出来就是「SW 明明在跑，却一直报 SW_NOT_RUNNING」，而且这种幽灵实例
    退出时会带走许可证、看起来像崩溃。
    """
    import subprocess

    exe = SW_EXE or _find_sw_exe()
    if not exe or not os.path.isfile(exe):
        raise SwError(
            f"找不到 SOLIDWORKS 可执行文件（已试过注册表和常见安装路径：{exe or '无'}）。"
            "请手动打开 SOLIDWORKS，或用 SW_EXE 环境变量指定 SLDWORKS.exe 全路径。"
        )
    subprocess.Popen([exe], close_fds=True)


def _finish_connect(sw):
    """连接后收口：先处理上次异常中断留下的批量标志，再按需开启本次 op 的批量。"""
    recover_stale_batch(sw)
    _maybe_start_pending_batch(sw)
    return sw


def connect(launch: bool = False):
    win32com = _require_win32com()
    sw = None
    if launch:
        try:
            sw = win32com.GetActiveObject(PROGID)
        except Exception:  # noqa: BLE001
            _start_sw_process()
        if sw is None:
            deadline = time.time() + 120
            last = None
            while time.time() < deadline:
                try:
                    sw = win32com.GetActiveObject(PROGID)
                    break
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    time.sleep(2.0)
            if sw is None:
                raise SwError(f"启动 SolidWorks 超时（120s）：{last}")
    else:
        try:
            sw = win32com.GetActiveObject(PROGID)
        except Exception as exc:  # noqa: BLE001
            raise SwError(
                "SW_NOT_RUNNING：SolidWorks 没有运行（或与本次会话不在同一用户/完整性级别）。"
                f"请先手动打开目标版本的 SOLIDWORKS（当前 ProgID：{PROGID}）并打开一个零件，再重试。"
                f"（底层错误：{type(exc).__name__}: {exc}）"
            ) from exc
    return _finish_connect(sw)


_com_batch_thread = threading.local()


_COM_BATCH_OFF = {"0", "off", "false", "no"}


_COM_BATCH_SKIP = {
    # 纯离线 / 不碰 COM（或由别的路径碰 COM，不需要批量标志）
    "delivery_audit", "verify_delivery", "dev_gate", "dev_list", "dfm_profiles", "file_index",
    "file_rename", "gb_lookup", "journal", "journal_mark", "library_part",
    "lookup_api", "measure", "mesh_compare", "mesh_info", "mesh_to_surface",
    "mesh_convert", "blender_convert", "cad_to_mesh",
    "ref_overlay", "ref_trace", "win_frame",
    # D7/G3：自检与健康恢复自己管理 COM 状态，不能被 M4 批量包裹（否则 recover 改不了/自相矛盾）
    "selftest", "health_check", "recover",
    # 文件生命周期 / 启动 / 切换实例，单独处理
    "new", "open", "close", "dev_new", "dev_close", "save", "export", "mesh_import", "doc_delete",
    # 视口 / 显示 / 运动播放：不压刷新
    "view", "capture", "section", "ref_geometry", "motion",
    # 工程图一族先不批量（模板/图框/导出涉及 UI 与文件生命周期），后续再评估
    "drawing", "drawing_export",
}


_COM_BATCH_SKIP_PREFIX = ("drawing", "dwg_")


def com_batch_enabled() -> bool:
    raw = str(os.environ.get("SW_FORGE_COM_BATCH", "")).strip().lower()
    return raw not in _COM_BATCH_OFF


def com_pause_graphics_enabled() -> bool:
    raw = str(os.environ.get("SW_FORGE_COM_PAUSE_GRAPHICS", "")).strip().lower()
    return raw not in _COM_BATCH_OFF


def batch_applicable(op: str) -> bool:
    name = str(op or "")
    if not name or name in _COM_BATCH_SKIP:
        return False
    return not any(name.startswith(p) for p in _COM_BATCH_SKIP_PREFIX)


def _com_batch_marker_file() -> str:
    raw = os.environ.get("SW_FORGE_COM_BATCH_FILE", "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    try:
        import paths
        base = paths.logs_dir()
    except Exception:  # noqa: BLE001
        base = os.path.join(tempfile.gettempdir(), "sw-forge")
    return os.path.join(base, "com-batch-active.json")


def _marker_write(sw, op: str) -> bool:
    path = _com_batch_marker_file()
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {
            "version": 1,
            "childPid": os.getpid(),
            "swPid": sw_process_id(sw),
            "op": str(op or ""),
            "started": time.time(),
        }
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:  # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:  # noqa: BLE001
            pass
        return False


def _marker_clear() -> None:
    try:
        os.remove(_com_batch_marker_file())
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001
        pass


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except Exception:  # noqa: BLE001
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except Exception:  # noqa: BLE001
        return False


def _read_command_flag(sw):
    """返回 (值, 是否可读)。读不到时值是 None，绝不把未知当作 False。"""
    try:
        return bool(_value(sw, "CommandInProgress")), True
    except Exception:  # noqa: BLE001
        return None, False


def _set_command_flag(sw, value, attempts: int = 4):
    """置 CommandInProgress 并回读；SW 偶发首读滞后（G3 实测），给短暂重试+回读。"""
    want = bool(value)
    cur, ok = _read_command_flag(sw)
    for _ in range(max(1, attempts)):
        sw.CommandInProgress = want
        cur, ok = _read_command_flag(sw)
        if ok and cur is want:
            return cur, ok
        time.sleep(0.1)
        cur, ok = _read_command_flag(sw)
        if ok and cur is want:
            return cur, ok
    return cur, ok


def recover_stale_batch(sw) -> dict | None:
    """处理上次进程被强杀/超时留下的 CommandInProgress=True 标记。

    只在能证明标记是本桥旧子进程写下（或当前线程不在批量中且标记已在）
    时才恢复；若写入进程仍活着，保持原状态不碰。恢复后回读确认 False。
    """
    if getattr(_com_batch_thread, "batch_application", None) is not None:
        return None
    path = _com_batch_marker_file()
    if not os.path.isfile(path):
        return None
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            data = raw
    except Exception:  # noqa: BLE001
        data = {}
    owner = data.get("childPid")
    try:
        owner_pid = int(owner) if owner is not None else None
    except Exception:  # noqa: BLE001
        owner_pid = None
    if owner_pid is not None and owner_pid != os.getpid() and _pid_alive(owner_pid):
        return None
    try:
        cur, ok = _read_command_flag(sw)
        recovered = False
        if ok and cur is True:
            after, ok2 = _set_command_flag(sw, False)
            if not ok2 or after is not False:
                raise RuntimeError(
                    "CommandInProgress 回读仍为 %r（期望 False）" % (after,))
            recovered = True
        elif not ok:
            raise RuntimeError("读不到 CommandInProgress")
        _marker_clear()
        return {"recovered": recovered, "was": cur, "op": data.get("op", "")}
    except Exception as exc:  # noqa: BLE001
        raise SwError("SW_COM_RESTORE_FAILED：上次中断的 CommandInProgress 批量标志恢复失败：%s"
                      % exc) from exc


def _pause_graphics(doc):
    """暂停 doc 活动视图刷新；返回 (prior, view)。不支持时返回 (None, None)。"""
    try:
        view = _value(doc, "ActiveView")
        if view is None:
            return None, None
        try:
            prior = bool(_value(view, "EnableGraphicsUpdate"))
        except Exception:  # noqa: BLE001
            return None, None
        if prior is False:
            # 别把别的调用方已经暂停的刷新误当成自己的，退出时不替它恢复。
            return None, None
        view.EnableGraphicsUpdate = False
        after = bool(_value(view, "EnableGraphicsUpdate"))
        if after is not False:
            try:
                view.EnableGraphicsUpdate = prior
            except Exception:  # noqa: BLE001
                pass
            return None, None
        return prior, view
    except Exception:  # noqa: BLE001
        return None, None


def _restore_graphics(doc, view, prior) -> None:
    err = None
    try:
        view.EnableGraphicsUpdate = prior
        after = bool(_value(view, "EnableGraphicsUpdate"))
        if after is not bool(prior):
            raise RuntimeError("EnableGraphicsUpdate 回读 %r（期望 %r）" % (after, prior))
    except Exception as exc:  # noqa: BLE001
        err = exc
    try:
        if doc is not None:
            attr = getattr(doc, "GraphicsRedraw2")
            if type(attr).__name__ in ("method", "builtin_function_or_method"):
                attr()
            else:
                attr
    except Exception:  # noqa: BLE001
        pass
    if err is not None:
        raise err


def _batch_status(state, **fields) -> None:
    """把本次 command_batch 是否真正进入批量写进可选诊断 dict，失败不影响主流程。"""
    if not isinstance(state, dict):
        return
    try:
        state.update(fields)
    except Exception:  # noqa: BLE001
        pass


@contextlib.contextmanager
def command_batch(sw, doc=None, pause_graphics: bool = False, op: str = "", status=None):
    """在已连接的 SW 代理上集中执行一段同步 COM 调用（M4）。

    - 外层已有 CommandInProgress=True（别的命令/对话框）时不碰，原样 yield。
    - 嵌套批量共用外层标志；`SW_FORGE_COM_BATCH=0` 可整段关闭。
    - 退出（含异常）恢复 CommandInProgress=False 并回读；失败抛
      `SW_COM_RESTORE_FAILED`，不自动重试。
    - `pause_graphics=True` 且给了 doc 时，只在写 op 期间暂停活动视图刷新，
      退出恢复并重绘；失败同样报恢复错误。
    - `status`（可选 dict）回写 `{entered, mode, reason, occupied}`：真正进批量
      （或被外层批量嵌套）时 `entered=True`，`mode=acquired/nested`；被跳过时
      `entered=False`，`reason` 为 `no_sw/disabled/already_in_batch/flag_unreadable/
      com_in_progress/marker_write_failed`（`occupied=True` 表示标志被外部占用）。
      只做诊断，不改变任何跳过/恢复语义。
    """
    _batch_status(status, entered=False, mode="", reason="", occupied=False)
    if sw is None:
        _batch_status(status, reason="no_sw")
        yield
        return
    if not com_batch_enabled():
        _batch_status(status, reason="disabled")
        yield
        return
    if getattr(_com_batch_thread, "batch_application", None) is not None:
        _batch_status(status, entered=True, mode="nested", reason="already_in_batch")
        yield
        return
    prior, ok = _read_command_flag(sw)
    if not ok:
        _batch_status(status, reason="flag_unreadable")
        yield
        return
    if prior is not False:
        # 读不到或已有别的命令在跑：保持原状态，不抢标志。
        _batch_status(status, reason="com_in_progress", occupied=True)
        yield
        return
    if not _marker_write(sw, op):
        # 落不下恢复标记就不设标志，避免子进程被超时杀掉后留下无法追踪的 True。
        _batch_status(status, reason="marker_write_failed")
        yield
        return
    _batch_status(status, entered=True, mode="acquired", reason="")
    _com_batch_thread.batch_application = sw
    view = None
    prior_gfx = None
    body_exc = None
    try:
        try:
            cur, ok = _set_command_flag(sw, True)
            if not ok or cur is not True:
                raise RuntimeError("设置后回读 %r（期望 True）" % (cur,))
        except Exception as exc:  # noqa: BLE001
            raise SwError("SW_COM_BATCH_FAILED：无法开启 CommandInProgress 批量标志：%s"
                          % exc) from exc
        if pause_graphics and doc is not None and com_pause_graphics_enabled():
            prior_gfx, view = _pause_graphics(doc)
        try:
            yield
        except BaseException as exc:
            body_exc = exc
            raise
    finally:
        _com_batch_thread.batch_application = None
        restore_errors = []
        if view is not None and prior_gfx is not None:
            try:
                _restore_graphics(doc, view, prior_gfx)
            except Exception as exc:  # noqa: BLE001
                restore_errors.append("EnableGraphicsUpdate: %s" % exc)
        try:
            after, ok = _set_command_flag(sw, False)
            if not ok or after is not False:
                raise RuntimeError("回读 %r（期望 False）" % (after,))
        except Exception as exc:  # noqa: BLE001
            restore_errors.append("CommandInProgress: %s" % exc)
        if restore_errors:
            restore_text = "；".join(restore_errors)
            if body_exc is not None:
                # 业务 op 已经先失败时，恢复失败只补充到原错误上，不能覆盖根因与
                # 当前步骤信息（原 SW_COM_RESTORE_FAILED 会吞掉真正失败原因）。
                try:
                    data = getattr(body_exc, "data", None)
                    if isinstance(data, dict):
                        data["batchRestoreErrors"] = list(restore_errors)
                    else:
                        setattr(body_exc, "batchRestoreErrors", list(restore_errors))
                except Exception:  # noqa: BLE001
                    pass
                try:
                    base = str(body_exc)
                    if "批量状态恢复失败" not in base:
                        body_exc.args = (
                            base + "（同时批量状态恢复失败：%s）" % restore_text,
                        ) + tuple(body_exc.args[1:])
                except Exception:  # noqa: BLE001
                    pass
            else:
                # 保留标记，让下一次连接/调用还能尝试恢复。
                raise SwError("SW_COM_RESTORE_FAILED：恢复批量状态失败：%s"
                              % restore_text)
        else:
            _marker_clear()


def begin_op_batch(op: str, doc=None, pause_graphics: bool = False) -> None:
    """run_op 在调用 handler 前登记；handler 首次 connect() 时自动进入 command_batch。"""
    _com_batch_thread.pending_batch = None
    if not batch_applicable(op) or not com_batch_enabled():
        return
    _com_batch_thread.pending_batch = {
        "op": str(op), "doc": doc, "pause_graphics": bool(pause_graphics), "started": False,
    }


def _maybe_start_pending_batch(sw) -> None:
    pending = getattr(_com_batch_thread, "pending_batch", None)
    if not pending or pending.get("started"):
        return
    if getattr(_com_batch_thread, "batch_application", None) is not None:
        return
    cm = command_batch(sw, doc=pending.get("doc"),
                       pause_graphics=bool(pending.get("pause_graphics")), op=pending.get("op", ""))
    cm.__enter__()
    pending["started"] = True
    _com_batch_thread.active_batch_cm = cm


def end_op_batch() -> None:
    """handler 返回/抛错后收口：退出批量、恢复刷新并回读标志。"""
    _com_batch_thread.pending_batch = None
    cm = getattr(_com_batch_thread, "active_batch_cm", None)
    if cm is not None:
        _com_batch_thread.active_batch_cm = None
        # 把当前正在传播的业务异常传给 contextmanager，恢复失败时才不会
        # 用一个新的 SW_COM_RESTORE_FAILED 把原始失败原因和步骤信息顶掉。
        cm.__exit__(*sys.exc_info())


def sw_process_id(sw) -> int | None:
    """当前 COM 连接对应的 SLDWORKS.exe 进程 PID（ISldWorks.GetProcessID）。

    和按进程名抓第一个的 `_sldworks_pid()` 不同：这里问的是 COM 实际连上的那个
    实例，多开 SolidWorks 时不会把别的实例 PID 当成自己。读不到返回 None。
    """
    try:
        return int(_value(sw, "GetProcessID"))
    except Exception:  # noqa: BLE001
        return None


def to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


MM = 0.001


END_BLIND = 0


END_THROUGH_ALL = 1


END_UP_TO_SURFACE = 4


END_MID_PLANE = 6


END_UP_TO_BODY = 7


END_THROUGH_ALL_BOTH = 9


END_UP_TO_NEXT = 11


# T44：extrude/build 拉伸终止条件。up_to_* 对应 SolidWorks swEndConditions_e：
# UpToSurface=4（成形到面）、UpToBody=7（成形到体）、UpToNext=11（成形到下一面）。
END_CONDITIONS = {
    "blind": END_BLIND,
    "through_all": END_THROUGH_ALL,
    "through_all_both": END_THROUGH_ALL_BOTH,
    "mid_plane": END_MID_PLANE,
    "up_to_next": END_UP_TO_NEXT,
    "up_to_face": END_UP_TO_SURFACE,
    "up_to_body": END_UP_TO_BODY,
}


# swEndConditions_e 全量名称（写后回读 GetEndCondition 用，不参与入参枚举）。
END_CONDITION_NAMES = {
    0: "blind",
    1: "through_all",
    2: "through_next",
    3: "up_to_vertex",
    4: "up_to_face",
    5: "offset_from_surface",
    6: "mid_plane",
    7: "up_to_body",
    9: "through_all_both",
    10: "up_to_selection",
    11: "up_to_next",
}


PREF_DEFAULT_TEMPLATE = {"part": 8, "assembly": 9, "drawing": 10}


TEMPLATE_NAMES = {
    "part": ("gb_part.prtdot", "part.prtdot"),
    "assembly": ("gb_assembly.asmdot", "assembly.asmdot"),
    "drawing": ("gb.drwdot", "drawing.drwdot"),
}


TREE_SKIP_TYPES = {
    "FavoriteFolder", "HistoryFolder", "SelectionSetFolder", "SensorFolder",
    "DocsFolder", "DetailCabinet", "InkMarkupFolder", "EnvFolder",
    "SolidBodyFolder", "SurfaceBodyFolder", "MaterialFolder", "CommentsFolder",
    "CommentFolder", "ScenesFolder", "LightsFolder", "CamerasFolder",
    "EqnFolder", "ConfigTableFolder", "Tables",
}


def _byref_int(value: int = 0):
    """给 COM 的 byref 出参用（传普通 int 会 DISP_E_TYPEMISMATCH）。"""
    _require_win32com()
    return VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, int(value))


def empty_dispatch():
    """`SelectByID2` / `AddMate5` 这类接口要的"空 DISPATCH"入参。

    2026-12-10 实测矩阵（同一份文档上逐形状消融，subcode 全落在第 8 位 Callout）：
      None / pythoncom.Empty / VARIANT(VT_EMPTY) / VARIANT(VT_NULL)
        → -2147352571「类型不匹配」
      VARIANT(VT_DISPATCH, None) → True
    `surface` 包此前用 VT_EMPTY 的写法是无效配方，已改为调用本函数。
    """
    if not hasattr(empty_dispatch, "_v"):
        empty_dispatch._v = VARIANT(pythoncom.VT_DISPATCH, None)
    return empty_dispatch._v


_LAST_SELECT_ERROR = ""


def select_by_id2(doc, name, kind, append: bool = False, mark: int = 0) -> bool:
    """按名字选对象，True/False，不抛异常。

    本机 pywin32 下 `SelectByID2` 的 Callout 必须给空 DISPATCH（见 empty_dispatch），
    否则无论选什么名字都返回失败/抛类型不匹配。
    """
    global _LAST_SELECT_ERROR
    try:
        return bool(doc.Extension.SelectByID2(str(name), str(kind), 0.0, 0.0, 0.0,
                                             bool(append), int(mark), empty_dispatch(), 0))
    except Exception as exc:  # noqa: BLE001
        _LAST_SELECT_ERROR = "%s: %s" % (type(exc).__name__, exc)
        return False


def last_select_error() -> str:
    return _LAST_SELECT_ERROR


def _doc_type(doc) -> int:
    try:
        return int(_value(doc, "GetType"))
    except Exception:  # noqa: BLE001
        return 0


def _require_part(doc, what: str = "这个操作") -> None:
    doc_type = _doc_type(doc)
    if doc_type != SW_DOC_PART:
        raise SwError(
            f"WRONG_DOC_TYPE：{what}只适用于零件，当前文档是"
            f"{DOC_TYPE_NAMES.get(doc_type, f'未知({doc_type})')}"
        )


def _clear_selection(doc) -> None:
    try:
        _value(doc, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass


def _select(feat) -> bool:
    try:
        return bool(feat.Select2(False, 0))
    except Exception:  # noqa: BLE001
        return False


def _point(p) -> tuple[float, float, float]:
    if not isinstance(p, (list, tuple)) or len(p) < 2 or len(p) > 3:
        raise SwError(f"BAD_REQUEST：点要写成 [x, y] 或 [x, y, z]（mm），收到 {p!r}")
    vals = [float(v) for v in p] + [0.0] * (3 - len(p))
    return vals[0] * MM, vals[1] * MM, vals[2] * MM


def _xy(p) -> tuple[float, float, float]:
    """点转 mm 三元组（不乘 MM），供离线几何解算。"""
    if not isinstance(p, (list, tuple)) or len(p) < 2:
        raise SwError(f"BAD_REQUEST：点要写成 [x, y] 或 [x, y, z]（mm），收到 {p!r}")
    vals = [float(v) for v in p] + [0.0] * (3 - len(p))
    return vals[0], vals[1], vals[2]


def _face_planarity(face):
    """面是不是平面：True / False / None(读不出来)。

    与 sw_view._face_is_planar 同一套读法：本机 SW2024 的 CDispatch 上
    GetSurface / IsPlane / Identity 多为属性式，混用方法调用会报错。
    """
    surf = None
    try:
        surf = _value(face, "GetSurface")
    except Exception:  # noqa: BLE001
        surf = None
    if surf is None:
        return None
    try:
        v = _value(surf, "IsPlane")
        if isinstance(v, bool):
            return v
    except Exception:  # noqa: BLE001
        pass
    try:
        ident = _value(surf, "Identity")
        if ident is not None:
            return int(ident) == 4001
    except Exception:  # noqa: BLE001
        pass
    return None


_SURFACE_TYPE_LABELS = {
    4001: "plane", 4002: "cylinder", 4003: "cone", 4004: "sphere",
    4005: "torus", 4006: "bspline", 4007: "spun", 4008: "extruded",
    4009: "offset", 4010: "fillet", 4011: "loft", 4012: "swept",
}


def _face_surface_identity(face):
    """读面的曲面类型（Identity 数字码 + 可读名），读不到返回 (None, 'unknown')。"""
    try:
        surf = _value(face, "GetSurface")
    except Exception:  # noqa: BLE001
        surf = None
    if surf is None:
        return None, "unknown"
    ident = None
    try:
        v = _value(surf, "Identity")
        if isinstance(v, (int, float)):
            ident = int(v)
    except Exception:  # noqa: BLE001
        ident = None
    if ident is None:
        # 某些曲面对象把 Identity 暴露成方法
        try:
            v = surf.Identity()
            if isinstance(v, (int, float)):
                ident = int(v)
        except Exception:  # noqa: BLE001
            ident = None
    if ident is None:
        return None, "unknown"
    return ident, _SURFACE_TYPE_LABELS.get(ident, "type_%d" % ident)


def _recommend_offset_datum(point_mm, normal=None, nearest_planars=None):
    """NO_FACE 时给出可直接调用的偏移基准面建议（plane parallel_to + through_mm）。"""
    p = None
    if point_mm is not None:
        vals = [float(v) for v in point_mm] + [0.0] * max(0, 3 - len(point_mm))
        p = vals[:3]
    nvec = None
    if normal is not None:
        vals = [float(v) for v in normal] + [0.0] * max(0, 3 - len(normal))
        nvec = vals[:3]
    base = None
    if nvec is not None:
        absn = [abs(v) for v in nvec]
        idx = int(max(range(3), key=lambda k: absn[k]))
        if absn[idx] > 0.9:
            base = ("right" if idx == 0 else ("top" if idx == 1 else "front"))
    if base is None:
        # 法向没给/不贴标准轴：用最近平面候选的面法向（若有）
        if nearest_planars:
            fn = nearest_planars[0].get("normalMm") or []
            if len(fn) == 3:
                absn = [abs(float(v)) for v in fn]
                idx = int(max(range(3), key=lambda k: absn[k]))
                if absn[idx] > 0.9:
                    base = ("right" if idx == 0 else ("top" if idx == 1 else "front"))
        if base is None:
            base = "top"
    if p is None:
        if nearest_planars:
            p = nearest_planars[0].get("centerMm")
    if p is None:
        return None
    rec = {
        "op": "plane",
        "parallel_to": {"on": base},
        "through_mm": [round(float(v), 4) for v in p],
        "thenUse": "sketch(on=\"<回包里的新基准面名>\", ...)",
        "why": "按当前法向最接近的标准基准面（%s）建平行过点基准面，避开非平面/法向不匹配" % base,
    }
    return rec


def _face_brief(f):
    box = f.get("box_mm") or [0, 0, 0, 0, 0, 0]
    return {
        "surfaceType": f.get("surfaceType") or "unknown",
        "surfaceCode": f.get("surfaceCode"),
        "planar": f.get("planar"),
        "centerMm": [round(float(v), 3) for v in (f.get("center_mm") or [0, 0, 0])],
        "normalMm": [round(float(v), 4) for v in (f.get("normal") or [0, 0, 1])],
        "boxMinMm": [round(float(box[0]), 3), round(float(box[1]), 3), round(float(box[2]), 3)],
        "boxMaxMm": [round(float(box[3]), 3), round(float(box[4]), 3), round(float(box[5]), 3)],
    }


def _sketch_face_core(doc, point_mm=None, normal=None):
    """按法向/最近点在实体上找平面面，返回 (face, info)。找不到抛 SwError。

    面上草图只能画在平面面上；非平面（圆柱/圆角等）即使法向/包围盒匹配也必须
    跳过，否则选中后 InsertSketch 不生效，只会报含糊的“草图没开始”。
    NO_FACE 错误会带候选面类型/数量、最近平面/非平面清单和推荐的偏移基准面参数。
    """
    faces = []
    try:
        bodies = _value(doc, "GetBodies2", 0, True) or []
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：枚举实体失败（{exc}）") from exc
    for body in bodies:
        try:
            for face in _value(body, "GetFaces") or []:
                try:
                    box = list(_value(face, "GetBox") or [])
                    if len(box) < 6:
                        continue
                    center = [(box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2]
                    n = list(_value(face, "Normal") or [0.0, 0.0, 1.0])
                    code, label = _face_surface_identity(face)
                    faces.append({
                        "face": face,
                        "box_mm": [v / MM for v in box],
                        "center_mm": [v / MM for v in center],
                        # Face.Normal 本来就是单位向量（无长度单位），别再除 MM：
                        # 除过之后变成 ×1000，dot 恒远大于 0.98，法向核验等于失效。
                        "normal": list(n),
                        "surfaceCode": code,
                        "surfaceType": label,
                        "planar": _face_planarity(face),
                    })
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            continue
    if not faces:
        raise SwError("NO_FACE：活动文档里没有可枚举的面（先建实体再画面上草图）")

    if normal is None and point_mm is None:
        raise SwError("BAD_REQUEST：必须给 face_point_mm 或 face_normal 之一")

    def _pt(p):
        vals = [float(v) for v in p] + [0.0] * (3 - len(p))
        return vals[:3]

    def _dist_box(f, p):
        bx = f["box_mm"]
        dx = max(bx[0] - p[0], 0.0, p[0] - bx[3])
        dy = max(bx[1] - p[1], 0.0, p[1] - bx[4])
        dz = max(bx[2] - p[2], 0.0, p[2] - bx[5])
        return math.sqrt(dx * dx + dy * dy + dz * dz)

    scored = []
    skipped_nonplanar = []
    normal_mismatch_planar = []
    normal_mismatch_nonplanar = []
    for f in faces:
        planar = f.get("planar")
        score = 0.0
        if normal is not None:
            n = _pt(normal)
            fn = f["normal"]
            dot = abs(fn[0] * n[0] + fn[1] * n[1] + fn[2] * n[2])
            if dot < 0.98:
                if planar is True:
                    normal_mismatch_planar.append((dot, f))
                elif planar is False:
                    normal_mismatch_nonplanar.append((dot, f))
                continue
            score += dot
        if planar is False:
            skipped_nonplanar.append(f)
            continue
        if point_mm is not None:
            # 点到面的包围盒表面的距离（点在盒内/盒面上记 0），比"到面心距离"
            # 稳：给顶面中心 [0,10,0] 时，前视面（点恰在其边界上）不会抢在顶面前。
            bx = f["box_mm"]
            p = _pt(point_mm)
            dist = _dist_box(f, p)
            # 距离为主项（权重 1/mm），面积做平分时的次级项：大面优先
            area = max((bx[3] - bx[0]) * (bx[4] - bx[1]), 1e-9)
            score = score - dist + math.log(area) * 1e-3
        scored.append((score, f))

    if not scored:
        p = _pt(point_mm) if point_mm is not None else None
        type_counts = {}
        for f in faces:
            key = f.get("surfaceType") or "unknown"
            type_counts[key] = type_counts.get(key, 0) + 1
        planar_all = [f for f in faces if f.get("planar") is True]
        if p is not None and planar_all:
            planar_all.sort(key=lambda f: _dist_box(f, p))
        elif p is not None:
            planar_all.sort(key=lambda f: _dist_box(f, p))
        nearest_planars = [_face_brief(f) for f in planar_all[:5]]
        nonplanar_all = list(skipped_nonplanar)
        if not nonplanar_all:
            nonplanar_all = [f for f in faces if f.get("planar") is False]
        if p is not None:
            nonplanar_all.sort(key=lambda f: _dist_box(f, p))
        nearest_nonplanars = [_face_brief(f) for f in nonplanar_all[:5]]
        mismatch_nonplanars = [f for _dot, f in sorted(normal_mismatch_nonplanar, key=lambda t: -t[0])]
        nearest_mismatch_nonplanars = [_face_brief(f) for f in mismatch_nonplanars[:5]]
        mismatch_planars = [f for _dot, f in sorted(normal_mismatch_planar, key=lambda t: -t[0])]
        if p is not None:
            mismatch_planars.sort(key=lambda f: _dist_box(f, p))
        nearest_mismatch = [_face_brief(f) for f in mismatch_planars[:5]]
        rec = _recommend_offset_datum(
            point_mm,
            normal,
            nearest_planars or nearest_mismatch,
        )
        data = {
            "code": "NO_FACE",
            "requestedPointMm": [round(float(v), 3) for v in p] if p is not None else None,
            "requestedNormal": [round(float(v), 4) for v in _pt(normal)] if normal is not None else None,
            "faceTypeCounts": type_counts,
            "matchedNonPlanarCount": len(skipped_nonplanar),
            "nonPlanarCandidates": nearest_nonplanars,
            "nonPlanarCandidatesNormalMismatch": nearest_mismatch_nonplanars,
            "planarCandidatesNearPoint": nearest_planars,
            "planarCandidatesNormalMismatch": nearest_mismatch,
            "recommendedOffsetPlane": rec,
        }
        if skipped_nonplanar:
            nearest = nonplanar_all[0] if nonplanar_all else skipped_nonplanar[0]
            c = nearest.get("center_mm") or [0.0, 0.0, 0.0]
            st = nearest.get("surfaceType") or "nonplanar"
            msg = (
                "NO_FACE：按当前点/法向匹配到的 %d 个面都不是平面（类型：%s），不能在面上画草图；"
                "最近非平面面中心 [%.3g, %.3g, %.3g] mm。"
                "面清单：%s。请检查 face_point_mm / face_normal（兼容别名 face_normal_mm）是否指向平面壁，"
                "或先按 recommendedOffsetPlane 建偏移基准面再 sketch(on=...)（见回包 error.data）。推荐：%s"
                % (len(skipped_nonplanar), st, c[0], c[1], c[2],
                   json.dumps(nearest_nonplanars[:3], ensure_ascii=False),
                   json.dumps(rec, ensure_ascii=False))
            )
            err = SwError(msg)
            err.data = data
            raise err
        if normal_mismatch_planar:
            f0 = nearest_mismatch[0] if nearest_mismatch else _face_brief(normal_mismatch_planar[0][1])
            msg = (
                "NO_FACE：没有面的法向与给定法向一致（点积 > 0.98）。"
                "找到 %d 个平面但法向不匹配，最近候选：%s；若想在该位置画草图，"
                "可改用该平面的法向作为 face_normal，或按 recommendedOffsetPlane 建偏移基准面：%s"
                % (len(normal_mismatch_planar), json.dumps(f0, ensure_ascii=False),
                   json.dumps(rec, ensure_ascii=False))
            )
            err = SwError(msg)
            err.data = data
            raise err
        msg = (
            "NO_FACE：没有面的法向与给定法向一致（点积 > 0.98）；文档共 %d 个面，类型统计 %s。"
            % (len(faces), json.dumps(type_counts, ensure_ascii=False))
        )
        err = SwError(msg)
        err.data = data
        raise err
    scored.sort(key=lambda t: t[0], reverse=True)
    return scored[0][1], None


def _byref_variant():
    import pythoncom
    from win32com.client import VARIANT

    return VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)


def _byref_bstr():
    import pythoncom
    from win32com.client import VARIANT

    return VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, None)


def _byref_bool():
    import pythoncom
    from win32com.client import VARIANT

    return VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)


def _selection_count(doc) -> int | None:
    try:
        mgr = _value(doc, "SelectionManager")
        return int(_value(mgr, "GetSelectedObjectCount2", -1))
    except Exception:  # noqa: BLE001
        return None


def _require_part_or_assembly(doc):
    try:
        t = _doc_type(doc)
    except Exception:  # noqa: BLE001
        return
    if t == SW_DOC_PART:
        return
    raise SwError("BAD_REQUEST：剖面视图只支持零件/装配（工程图请用 drawing_section）")
